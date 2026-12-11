"""Phase 2 Slice 2B Summary-Only Sales Invoice Bridge & Reconciliation Gate.

Enforces:
- Strict 1:1 cardinality (`DEC-01`): 1 active `Sales Invoice` <-> 1 approved `IPC Contract Certificate`
  or 1 standalone `IPC Calculation`, backed by nullable MariaDB `UNIQUE` `active_ipc_lock`.
- Summary-only child table (`DEC-02`) and zero construction detail on `Sales Invoice Item` (`DEC-04`).
- Option-1 regime-parameterized gross tax-invoice bridge (`DEC-03` / provisional `FD-07`, `FD-12`).
- Explicit Commercial Approval + SHA-256 snapshot verification + non-bypass Finance SoD (`DEC-10`).
- Zero automatic `Sales Invoice` creation (`DEC-10`) and deadlock-free single-direction locking
  (`tabSales Invoice -> tabIPC Contract Certificate / tabIPC Calculation` ONLY, never locking `tabBOQ Header`).
"""

from __future__ import annotations

from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from construction.services.boq_transactions import current_boq_sql
from construction.services.feature_flags import is_enabled
from construction.services.ipc_engine import (
    ZERO,
    compute_ipc_invoice_bridge_totals,
    dec_str,
    invoice_base_tax_adjustment_amount,
    round_currency,
    to_decimal,
    validate_sales_invoice_ipc_tieout,
)
from construction.services.ipc_service import (
    FINANCE_VERIFIER_ROLES,
    _contract_cert_invoicing_transition_context,
    _enforce_authenticated_active_user,
    _has_explicit_role,
    _ipc_invoicing_transition_context,
    _verify_approved_snapshot_hash,
)

SOURCE_CONTRACT_CERTIFICATE = "IPC Contract Certificate"
SOURCE_IPC_CALCULATION = "IPC Calculation"
VALID_SOURCE_TYPES = frozenset({SOURCE_CONTRACT_CERTIFICATE, SOURCE_IPC_CALCULATION})
LINKABLE_INVOICING_STATUSES = frozenset(
    {"Pending Invoice", "Draft Invoice Linked", "Invoice Cancelled — Re-issue Required"}
)


def _make_lock_key(source_type: str, target_name: str) -> str:
    return f"{source_type}::{target_name}"


def _parse_lock_key(lock_key: str | None) -> tuple[str, str] | tuple[None, None]:
    raw = (lock_key or "").strip()
    if "::" not in raw:
        return None, None
    source_type, target_name = raw.split("::", 1)
    if source_type in VALID_SOURCE_TYPES and target_name.strip():
        return source_type, target_name.strip()
    return None, None


def _is_ipc_invoice_doc(doc) -> bool:
    return bool(
        cint(doc.get("is_ipc_invoice")) == 1
        or (doc.get("ipc_summary") or ())
        or (doc.get("active_ipc_lock") or "").strip()
    )


def _enforce_no_construction_detail_on_items(doc) -> None:
    """DEC-04: forbid BOQ Item / Stage / Header / Structure / is_progress_billing on IPC SI items."""
    items = doc.get("items") or ()
    if not items:
        frappe.throw(
            _("IPC Sales Invoice requires at least one summary income item row."),
            frappe.ValidationError,
        )
    forbidden_fields = ("boq_item", "boq_item_stage", "boq_header", "boq_structure")
    for idx, row in enumerate(items, start=1):
        if cint(row.get("is_progress_billing")) == 1:
            frappe.throw(
                _(
                    "DEC-04 violation on row {0}: Progress Billing detail cannot be placed on an IPC Sales Invoice."
                ).format(idx),
                frappe.ValidationError,
            )
        for field in forbidden_fields:
            if (row.get(field) or "").strip() if isinstance(row.get(field), str) else row.get(field):
                frappe.throw(
                    _(
                        "DEC-04 violation on row {0}: construction field '{1}' is forbidden on an IPC Sales Invoice."
                    ).format(idx, field),
                    frappe.ValidationError,
                )


def _resolve_target_from_summary_row(srow) -> tuple[str, str]:
    src_type = (srow.get("source_certificate_type") or "").strip()
    cert_name = (srow.get("ipc_contract_certificate") or "").strip()
    ipc_name = (srow.get("ipc_calculation") or "").strip()

    if not src_type:
        if cert_name and not ipc_name:
            src_type = SOURCE_CONTRACT_CERTIFICATE
        elif ipc_name and not cert_name:
            src_type = SOURCE_IPC_CALCULATION

    if src_type not in VALID_SOURCE_TYPES:
        frappe.throw(
            _("IPC Summary Source Certificate Type must be '{0}' or '{1}'.").format(
                SOURCE_CONTRACT_CERTIFICATE, SOURCE_IPC_CALCULATION
            ),
            frappe.ValidationError,
        )
    if src_type == SOURCE_CONTRACT_CERTIFICATE:
        if not cert_name:
            frappe.throw(
                _(
                    "IPC Contract Certificate is required when Source Certificate Type is 'IPC Contract Certificate'."
                ),
                frappe.ValidationError,
            )
        if ipc_name:
            frappe.throw(
                _("Leave standalone IPC Calculation blank when linking an IPC Contract Certificate."),
                frappe.ValidationError,
            )
        return SOURCE_CONTRACT_CERTIFICATE, cert_name

    if not ipc_name:
        frappe.throw(
            _("IPC Calculation is required when Source Certificate Type is 'IPC Calculation'."),
            frappe.ValidationError,
        )
    if cert_name:
        frappe.throw(
            _("Leave IPC Contract Certificate blank when linking a standalone IPC Calculation."),
            frappe.ValidationError,
        )
    return SOURCE_IPC_CALCULATION, ipc_name


def _lock_target_for_invoicing(source_type: str, target_name: str) -> None:
    """Deadlock-free single-direction lock: never locks ``tabBOQ Header`` after ``tabSales Invoice``."""
    if source_type == SOURCE_CONTRACT_CERTIFICATE:
        rows = current_boq_sql(
            "SELECT name, status, invoicing_status FROM `tabIPC Contract Certificate` WHERE name = %s FOR UPDATE NOWAIT",
            target_name,
            as_dict=True,
        )
    else:
        rows = current_boq_sql(
            "SELECT name, status, invoicing_status FROM `tabIPC Calculation` WHERE name = %s FOR UPDATE NOWAIT",
            target_name,
            as_dict=True,
        )
    if not rows:
        frappe.throw(_("{0} {1} does not exist.").format(source_type, target_name), frappe.DoesNotExistError)


def _lock_contract_members_for_invoicing(cert_doc) -> list:
    member_names = sorted({m.ipc_calculation for m in (cert_doc.members or ()) if m.ipc_calculation})
    member_docs = []
    for m_name in member_names:
        current_boq_sql(
            "SELECT name, status, invoicing_status FROM `tabIPC Calculation` WHERE name = %s FOR UPDATE NOWAIT",
            m_name,
            as_dict=True,
        )
        member_docs.append(frappe.get_doc("IPC Calculation", m_name))
    return member_docs


def _load_target_and_profile(source_type: str, target_name: str) -> tuple:
    if not frappe.db.exists(source_type, target_name):
        frappe.throw(_("{0} {1} does not exist.").format(source_type, target_name), frappe.DoesNotExistError)
    target_doc = frappe.get_doc(source_type, target_name)
    if source_type == SOURCE_IPC_CALCULATION and (target_doc.get("contract_certificate") or "").strip():
        frappe.throw(
            _(
                "IPC Calculation '{0}' belongs to Contract Certificate '{1}'; link the Contract Certificate instead."
            ).format(target_doc.name, target_doc.contract_certificate),
            frappe.ValidationError,
        )
    prof_name = (
        target_doc.lead_commercial_profile
        if source_type == SOURCE_CONTRACT_CERTIFICATE
        else target_doc.commercial_profile
    )
    if not prof_name or not frappe.db.exists("Contract Commercial Profile", prof_name):
        frappe.throw(
            _("Contract Commercial Profile {0} does not exist.").format(prof_name or ""),
            frappe.DoesNotExistError,
        )
    profile = frappe.get_doc("Contract Commercial Profile", prof_name)
    return target_doc, profile


def _enforce_contract_member_integrity(target_doc, user: str) -> None:
    """Verify every contract-certificate member is approved and snapshot-consistent.

    The certificate hash covers only member summary rows, so a settlement must also prove that
    each linked member IPC still carries a valid approved snapshot and that the certificate row
    matches that member's frozen figures.  Without this a member could be changed after the
    certificate was approved and the parent hash would still verify.
    """
    from construction.services.ipc_engine import to_decimal

    for m_row in target_doc.members or ():
        member_name = (m_row.get("ipc_calculation") or "").strip()
        if not member_name:
            frappe.throw(
                _("Contract Certificate '{0}' has a member row without an IPC Calculation.").format(
                    target_doc.name
                ),
                frappe.ValidationError,
            )
        m_doc = frappe.get_doc("IPC Calculation", member_name)
        frappe.has_permission("IPC Calculation", "read", doc=m_doc, user=user, throw=True)
        if cint(m_doc.get("is_opening_baseline")) == 1:
            frappe.throw(
                _("Member IPC Calculation '{0}' is an opening baseline and cannot be invoiced.").format(
                    member_name
                ),
                frappe.ValidationError,
            )
        if m_doc.status != "Commercial Approved":
            frappe.throw(
                _("Member IPC Calculation '{0}' is not Commercial Approved.").format(member_name),
                frappe.ValidationError,
            )
        member_hash = _verify_approved_snapshot_hash(m_doc, is_contract_cert=False)
        if not member_hash:
            frappe.throw(
                _("Member IPC Calculation '{0}' approved snapshot verification failed.").format(
                    member_name
                ),
                frappe.ValidationError,
            )
        member_contract = (m_doc.get("contract_certificate") or "").strip()
        if member_contract and member_contract != target_doc.name:
            frappe.throw(
                _("Member IPC Calculation '{0}' belongs to another certificate.").format(member_name),
                frappe.ValidationError,
            )
        if (m_doc.get("boq_header") or "") != (m_row.get("boq_header") or ""):
            frappe.throw(
                _("Member IPC Calculation '{0}' BOQ Header does not match the certificate row.").format(
                    member_name
                ),
                frappe.ValidationError,
            )
        for field in ("cumulative_net_certified_work", "period_net_certified_work"):
            row_value = m_row.get(field)
            if row_value in (None, ""):
                continue
            if abs(to_decimal(m_doc.get(field)) - to_decimal(row_value)) > Decimal("0.005"):
                frappe.throw(
                    _("Member IPC Calculation '{0}' has stale '{1}' versus the certificate snapshot.").format(
                        member_name, field
                    ),
                    frappe.ValidationError,
                )


def _enforce_target_approved_integrity(target_doc, source_type: str, user: str) -> str:
    """Common approved-certificate integrity used by invoicing and by settlement.

    Settlement must work for a normally submitted invoice whose certificate is already
    ``Invoiced``; the invoicing-only lifecycle-state check therefore belongs in
    ``_enforce_target_integrity_and_permissions`` rather than here.
    """
    frappe.has_permission(source_type, "read", doc=target_doc, user=user, throw=True)
    if cint(target_doc.is_opening_baseline) == 1:
        frappe.throw(
            _("DEC-11 violation: Opening baseline IPC-000 ('{0}') can never be invoiced.").format(
                target_doc.name
            ),
            frappe.ValidationError,
        )
    if target_doc.status != "Commercial Approved":
        frappe.throw(
            _(
                "DEC-10 violation: {0} '{1}' must be 'Commercial Approved' before invoicing (current: {2})."
            ).format(source_type, target_doc.name, target_doc.status),
            frappe.ValidationError,
        )
    expected_hash = _verify_approved_snapshot_hash(
        target_doc,
        is_contract_cert=(source_type == SOURCE_CONTRACT_CERTIFICATE),
    )
    if not expected_hash:
        frappe.throw(
            _("Approved snapshot SHA-256 verification failed for {0} '{1}'.").format(
                source_type, target_doc.name
            ),
            frappe.ValidationError,
        )
    if target_doc.invoicing_status == "Zero-Net Closed":
        frappe.throw(
            _(
                "Certificate '{0}' is 'Zero-Net Closed' with zero certified work and cannot be invoiced."
            ).format(target_doc.name),
            frappe.ValidationError,
        )
    if source_type == SOURCE_CONTRACT_CERTIFICATE:
        _enforce_contract_member_integrity(target_doc, user)
    return expected_hash


def _enforce_target_integrity_and_permissions(target_doc, source_type: str, user: str) -> str:
    expected_hash = _enforce_target_approved_integrity(target_doc, source_type, user)
    if target_doc.invoicing_status not in LINKABLE_INVOICING_STATUSES:
        frappe.throw(
            _("Certificate '{0}' has invalid invoicing status '{1}' for Sales Invoice linking.").format(
                target_doc.name, target_doc.invoicing_status
            ),
            frappe.ValidationError,
        )
    return expected_hash


def _enforce_single_active_invoice_for_target(doc, target_doc, source_type: str) -> str:
    lock_key = _make_lock_key(source_type, target_doc.name)
    si_filters: dict = {"active_ipc_lock": lock_key, "docstatus": ["<", 2]}
    if doc.get("name"):
        si_filters["name"] = ["!=", doc.name]
    if frappe.db.exists("Sales Invoice", si_filters):
        frappe.throw(
            _("DEC-01 violation: {0} '{1}' is already linked to another active Sales Invoice.").format(
                source_type, target_doc.name
            ),
            frappe.ValidationError,
        )
    existing_lock = (target_doc.get("active_invoice_lock") or "").strip()
    if existing_lock and existing_lock != (doc.get("name") or ""):
        frappe.throw(
            _("DEC-01 violation: {0} '{1}' is locked to active Sales Invoice '{2}'.").format(
                source_type, target_doc.name, existing_lock
            ),
            frappe.ValidationError,
        )
    return lock_key


def _enforce_master_data_match(doc, target_doc) -> None:
    if (doc.get("company") or "") != (target_doc.get("company") or ""):
        frappe.throw(
            _("Sales Invoice Company '{0}' must match certificate Company '{1}'.").format(
                doc.get("company"), target_doc.get("company")
            ),
            frappe.ValidationError,
        )
    if (doc.get("customer") or "") != (target_doc.get("customer") or ""):
        frappe.throw(
            _("Sales Invoice Customer '{0}' must match certificate Customer '{1}'.").format(
                doc.get("customer"), target_doc.get("customer")
            ),
            frappe.ValidationError,
        )
    if (doc.get("currency") or "") != (target_doc.get("currency") or ""):
        frappe.throw(
            _("Sales Invoice Currency '{0}' must match certificate Currency '{1}'.").format(
                doc.get("currency"), target_doc.get("currency")
            ),
            frappe.ValidationError,
        )
    if doc.get("project") and doc.get("project") != target_doc.get("project"):
        frappe.throw(
            _("Sales Invoice Project '{0}' must match certificate Project '{1}'.").format(
                doc.get("project"), target_doc.get("project")
            ),
            frappe.ValidationError,
        )
    if not doc.get("project"):
        doc.project = target_doc.get("project")


def _build_summary_row_values(
    target_doc, source_type: str, profile, bridge_totals: dict, expected_hash: str
) -> dict:
    is_cert = source_type == SOURCE_CONTRACT_CERTIFICATE
    precision = cint(target_doc.rounding_precision_snapshot or profile.rounding_precision or 2)
    rounding_mode = target_doc.rounding_mode_snapshot or profile.rounding_mode or "ROUND_HALF_UP"

    def _cur(val) -> str:
        return dec_str(round_currency(val, precision=precision, rounding_mode=rounding_mode))

    contract_ref = (
        target_doc.contract_reference
        if is_cert
        else ((profile.get("contract_reference") or "").strip() or target_doc.boq_header)
    )
    tax_ref_parts = [
        part
        for part in (
            (target_doc.get("vat_regime_snapshot") or profile.get("vat_regime") or "").strip(),
            (
                target_doc.get("vat_withholding_regime_snapshot")
                or profile.get("vat_withholding_regime")
                or ""
            ).strip(),
            (profile.get("tax_policy_reference") or "").strip(),
        )
        if part and part != "None"
    ]
    return {
        "source_certificate_type": source_type,
        "ipc_contract_certificate": target_doc.name if is_cert else None,
        "ipc_calculation": target_doc.name if not is_cert else None,
        "ipc_number": target_doc.certificate_number if is_cert else target_doc.ipc_number,
        "ipc_period_start": str(target_doc.ipc_period_start),
        "ipc_period_end": str(target_doc.ipc_period_end),
        "contract_reference": contract_ref,
        "boq_header": target_doc.lead_boq_header if is_cert else target_doc.boq_header,
        "project": target_doc.project,
        "gross_certified_value": _cur(bridge_totals["gross_certified_work"]),
        "vat_added_summary": _cur(bridge_totals["vat_added"]),
        "gross_due_incl_vat": _cur(bridge_totals["expected_invoice_grand_total"]),
        "vat_withheld_summary": _cur(bridge_totals["vat_withheld"]),
        "tax_withholding_summary": _cur(bridge_totals["tax_withholding"]),
        "advance_recovery_summary": _cur(bridge_totals["advance_recovery"]),
        "initial_retention_summary": _cur(bridge_totals["initial_retention"]),
        "final_retention_summary": _cur(bridge_totals["final_retention"]),
        "other_deductions_additions_summary": _cur(bridge_totals["other_deductions_net"]),
        "tax_treatment_reference": " | ".join(tax_ref_parts) or "Standard",
        "approved_net_payable": _cur(bridge_totals["approved_net_payable"]),
        "commercial_approval_status": target_doc.status,
        "commercial_approved_by": target_doc.commercial_approver,
        "approved_snapshot_sha256": expected_hash,
    }


def _sync_summary_row_fields(srow, summary_values: dict) -> None:
    for key, value in summary_values.items():
        if hasattr(srow, "set"):
            srow.set(key, value)
        else:
            srow[key] = value


def format_ipc_tieout_reasons(tieout: dict) -> list[str]:
    """Return translated Sales Invoice IPC tie-out mismatch messages when structured specs exist."""
    specs = tieout.get("reason_specs") or ()
    formatted: list[str] = []
    for spec in specs:
        code = spec.get("code")
        args = spec.get("args") or ()
        if code == "disable_rounded_total_required":
            formatted.append(
                _(
                    "IPC Sales Invoice must have disable_rounded_total = 1 so AR posts exact grand_total without rounding drift."
                )
            )
        elif code == "grand_total_divergence":
            formatted.append(
                _(
                    "Sales Invoice grand_total ({0}) diverges from approved IPC Gross Due incl. VAT ({1}) by {2} (tolerance {3})."
                ).format(*args)
            )
        elif code == "net_total_divergence":
            formatted.append(
                _(
                    "Sales Invoice net_total ({0}) diverges from ex-VAT certified work base ({1}) by {2} (tolerance {3})."
                ).format(*args)
            )
        elif code == "taxes_total_divergence":
            formatted.append(
                _(
                    "Sales Invoice taxes total ({0}) diverges from approved VAT Added ({1}) by {2} (tolerance {3})."
                ).format(*args)
            )
        elif code == "cash_due_divergence":
            formatted.append(
                _(
                    "Reconciled cash due ({0} = grand_total - settlement deductions {1}) diverges from Approved Net Payable ({2}) by {3}."
                ).format(*args)
            )
    if formatted:
        return formatted
    return list(tieout.get("reasons") or ())


def _format_tieout_reasons(tieout: dict) -> str:
    """Join translated Sales Invoice IPC tie-out mismatch messages for dialog/throw output."""
    return "; ".join(format_ipc_tieout_reasons(tieout))


def _validate_ipc_invoice_document(doc, *, user: str, sync_summary: bool, acquire_lock: bool) -> dict:
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(
            _("Only an explicit Accountant or Accounts Manager may link or post an IPC Sales Invoice."),
            frappe.PermissionError,
        )
    if not is_enabled("enable_ipc_certification"):
        frappe.throw(
            _("Enable IPC Certification in Construction Settings before invoicing IPC certificates."),
            frappe.ValidationError,
        )
    if cint(doc.get("is_ipc_invoice")) != 1:
        frappe.throw(
            _("Is IPC Invoice must be enabled when Sales Invoice IPC Summary rows are present."),
            frappe.ValidationError,
        )

    summary_rows = doc.get("ipc_summary") or ()
    if len(summary_rows) != 1:
        frappe.throw(
            _("DEC-01 violation: an IPC Sales Invoice must reference exactly 1 approved IPC certificate."),
            frappe.ValidationError,
        )
    _enforce_no_construction_detail_on_items(doc)

    srow = summary_rows[0]
    source_type, target_name = _resolve_target_from_summary_row(srow)
    if acquire_lock:
        _lock_target_for_invoicing(source_type, target_name)

    target_doc, profile = _load_target_and_profile(source_type, target_name)
    expected_hash = _enforce_target_integrity_and_permissions(target_doc, source_type, user)

    supplied_hash = (srow.get("approved_snapshot_sha256") or "").strip()
    if supplied_hash and supplied_hash != expected_hash:
        frappe.throw(
            _("IPC Summary snapshot hash does not match the approved certificate snapshot."),
            frappe.ValidationError,
        )

    lock_key = _enforce_single_active_invoice_for_target(doc, target_doc, source_type)
    _enforce_master_data_match(doc, target_doc)

    precision = cint(target_doc.rounding_precision_snapshot or profile.rounding_precision or 2)
    rounding_mode = target_doc.rounding_mode_snapshot or profile.rounding_mode or "ROUND_HALF_UP"
    prices_include_vat = bool(cint(target_doc.prices_include_vat_snapshot))
    rounding_tolerance = to_decimal(profile.get("rounding_tolerance"), label="Rounding tolerance")

    bridge_totals = compute_ipc_invoice_bridge_totals(
        target_doc.financial_summary or (),
        precision=precision,
        rounding_mode=rounding_mode,
        d03_invoice_base_amount=invoice_base_tax_adjustment_amount(target_doc),
    )
    if not bridge_totals["requires_sales_invoice"]:
        frappe.throw(
            _("FD-12 violation: zero-work / zero-cash certificate '{0}' cannot be invoiced.").format(
                target_doc.name
            ),
            frappe.ValidationError,
        )
    if (
        bridge_totals["approved_net_payable"] < ZERO or bridge_totals["expected_invoice_grand_total"] < ZERO
    ) and cint(profile.get("negative_ipc_invoicing_enabled")) != 1:
        frappe.throw(
            _(
                "DEC-09 / FD-06 gate: negative IPC invoicing is disabled until Finance confirms Credit Note treatment."
            ),
            frappe.ValidationError,
        )

    tieout = validate_sales_invoice_ipc_tieout(
        bridge_totals=bridge_totals,
        sales_invoice_grand_total=doc.get("grand_total"),
        sales_invoice_net_total=doc.get("net_total"),
        sales_invoice_taxes_total=doc.get("total_taxes_and_charges"),
        disable_rounded_total=cint(doc.get("disable_rounded_total")),
        prices_include_vat=prices_include_vat,
        rounding_tolerance=rounding_tolerance,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    if not tieout["is_reconciled"]:
        frappe.throw(
            _("Sales Invoice IPC tie-out failed: {0}").format(_format_tieout_reasons(tieout)),
            frappe.ValidationError,
        )

    summary_values = _build_summary_row_values(target_doc, source_type, profile, bridge_totals, expected_hash)
    if sync_summary:
        _sync_summary_row_fields(srow, summary_values)

    if cint(doc.get("docstatus")) < 2:
        doc.active_ipc_lock = lock_key
    else:
        doc.active_ipc_lock = None

    return {
        "source_type": source_type,
        "target_doc": target_doc,
        "profile": profile,
        "bridge_totals": bridge_totals,
        "tieout": tieout,
        "lock_key": lock_key,
        "summary_values": summary_values,
    }


def _transition_target_invoicing_state(
    *,
    source_type: str,
    target_name: str,
    next_invoicing_status: str,
    sales_invoice_name: str | None,
    active_lock_invoice: str | None,
    audit_event_type: str,
    actor: str,
    invoice_grand_total,
    approved_net_payable,
    reason: str = "",
    sales_invoice_ref: str,
) -> None:
    _lock_target_for_invoicing(source_type, target_name)
    target_doc = frappe.get_doc(source_type, target_name)
    frappe.has_permission(source_type, "read", doc=target_doc, user=actor, throw=True)
    member_docs = (
        _lock_contract_members_for_invoicing(target_doc) if source_type == SOURCE_CONTRACT_CERTIFICATE else []
    )
    for m_doc in member_docs:
        frappe.has_permission("IPC Calculation", "read", doc=m_doc, user=actor, throw=True)

    now_str = str(now_datetime())
    audit_payload = {
        "event_type": audit_event_type,
        "sales_invoice": sales_invoice_ref,
        "actor": actor,
        "event_timestamp": now_str,
        "invoice_grand_total": dec_str(to_decimal(invoice_grand_total)),
        "approved_net_payable": dec_str(to_decimal(approved_net_payable)),
        "reason": reason,
    }

    if source_type == SOURCE_CONTRACT_CERTIFICATE:
        with _contract_cert_invoicing_transition_context(target_doc.name):
            target_doc.invoicing_status = next_invoicing_status
            target_doc.linked_sales_invoice = sales_invoice_name
            target_doc.active_invoice_lock = active_lock_invoice
            target_doc.append("invoice_link_audit", audit_payload)
            target_doc.save(ignore_permissions=True)
        for m_doc in member_docs:
            with _ipc_invoicing_transition_context(m_doc.name):
                m_doc.invoicing_status = next_invoicing_status
                m_doc.linked_sales_invoice = sales_invoice_name
                m_doc.active_invoice_lock = None
                m_doc.append("invoice_link_audit", audit_payload)
                m_doc.save(ignore_permissions=True)
    else:
        with _ipc_invoicing_transition_context(target_doc.name):
            target_doc.invoicing_status = next_invoicing_status
            target_doc.linked_sales_invoice = sales_invoice_name
            target_doc.active_invoice_lock = active_lock_invoice
            target_doc.append("invoice_link_audit", audit_payload)
            target_doc.save(ignore_permissions=True)


def _unlink_draft_target(
    *,
    source_type: str,
    target_name: str,
    actor: str,
    sales_invoice_ref: str,
    invoice_grand_total,
) -> None:
    if not frappe.db.exists(source_type, target_name):
        return
    _lock_target_for_invoicing(source_type, target_name)
    target_doc = frappe.get_doc(source_type, target_name)
    if (target_doc.get("linked_sales_invoice") or "") != sales_invoice_ref:
        return
    prior_cancelled = any(
        (row.get("event_type") or "") == "Cancelled" for row in (target_doc.get("invoice_link_audit") or ())
    )
    reverted_status = "Invoice Cancelled — Re-issue Required" if prior_cancelled else "Pending Invoice"
    _transition_target_invoicing_state(
        source_type=source_type,
        target_name=target_name,
        next_invoicing_status=reverted_status,
        sales_invoice_name=None,
        active_lock_invoice=None,
        audit_event_type="Unlinked (Draft Deleted)",
        actor=actor,
        invoice_grand_total=invoice_grand_total,
        approved_net_payable=target_doc.get("approved_net_payable"),
        reason="Draft Sales Invoice unlinked or deleted before submission.",
        sales_invoice_ref=sales_invoice_ref,
    )


def validate_sales_invoice(doc, method=None):
    """Hook: enforce DEC-01..DEC-04 / DEC-10 / FD-07 / FD-12 on Draft & updating IPC Sales Invoices."""
    if not _is_ipc_invoice_doc(doc):
        doc.active_ipc_lock = None
        return
    if cint(doc.get("docstatus")) == 2:
        doc.active_ipc_lock = None
        return
    if cint(doc.get("docstatus")) == 1 and getattr(doc, "_action", "") == "update_after_submit":
        return
    user = _enforce_authenticated_active_user()
    _validate_ipc_invoice_document(doc, user=user, sync_summary=True, acquire_lock=False)


def on_update_sales_invoice(doc, method=None):
    """Hook: transition linked target certificate to ``Draft Invoice Linked`` on Draft save."""
    if cint(doc.get("docstatus")) != 0:
        return
    prev = doc.get_doc_before_save() if hasattr(doc, "get_doc_before_save") else None
    prev_lock = (prev.get("active_ipc_lock") or "").strip() if prev else ""
    curr_lock = (doc.get("active_ipc_lock") or "").strip()
    if not prev_lock and not curr_lock:
        return

    user = _enforce_authenticated_active_user()
    if prev_lock and prev_lock != curr_lock:
        prev_type, prev_name = _parse_lock_key(prev_lock)
        if prev_type and prev_name:
            _unlink_draft_target(
                source_type=prev_type,
                target_name=prev_name,
                actor=user,
                sales_invoice_ref=doc.name,
                invoice_grand_total=doc.get("grand_total"),
            )

    if not curr_lock:
        return

    curr_type, curr_name = _parse_lock_key(curr_lock)
    if not curr_type or not curr_name:
        return
    target_snap = frappe.db.get_value(
        curr_type,
        curr_name,
        ["invoicing_status", "linked_sales_invoice", "active_invoice_lock", "approved_net_payable"],
        as_dict=True,
    )
    if (
        target_snap
        and target_snap.invoicing_status == "Draft Invoice Linked"
        and target_snap.linked_sales_invoice == doc.name
        and target_snap.active_invoice_lock == doc.name
    ):
        return

    _transition_target_invoicing_state(
        source_type=curr_type,
        target_name=curr_name,
        next_invoicing_status="Draft Invoice Linked",
        sales_invoice_name=doc.name,
        active_lock_invoice=doc.name,
        audit_event_type="Draft Linked",
        actor=user,
        invoice_grand_total=doc.get("grand_total"),
        approved_net_payable=(target_snap or {}).get("approved_net_payable"),
        sales_invoice_ref=doc.name,
    )


def before_submit_sales_invoice(doc, method=None):
    """Hook: acquire ``FOR UPDATE NOWAIT`` lock and enforce DEC-01..DEC-11 + SoD before submit."""
    if not _is_ipc_invoice_doc(doc):
        return
    user = _enforce_authenticated_active_user()
    res = _validate_ipc_invoice_document(doc, user=user, sync_summary=True, acquire_lock=True)
    target_doc = res["target_doc"]
    if target_doc.get("commercial_approver") and target_doc.commercial_approver == user:
        frappe.throw(
            _(
                "Segregation of Duties violation: Commercial Approver cannot submit the Sales Invoice for their own IPC."
            ),
            frappe.PermissionError,
        )


def on_submit_sales_invoice(doc, method=None):
    """Hook: atomically mark linked certificate ``Invoiced`` and append ``Submitted`` audit row."""
    if not _is_ipc_invoice_doc(doc):
        return
    user = _enforce_authenticated_active_user()
    summary_rows = doc.get("ipc_summary") or ()
    if len(summary_rows) != 1:
        frappe.throw(
            _("DEC-01 violation: cannot submit an IPC Sales Invoice without exactly 1 IPC Summary row."),
            frappe.ValidationError,
        )
    source_type, target_name = _resolve_target_from_summary_row(summary_rows[0])
    target_snap = frappe.db.get_value(
        source_type,
        target_name,
        ["invoicing_status", "linked_sales_invoice", "active_invoice_lock", "approved_net_payable"],
        as_dict=True,
    )
    if (
        target_snap
        and target_snap.invoicing_status == "Invoiced"
        and target_snap.linked_sales_invoice == doc.name
        and target_snap.active_invoice_lock == doc.name
    ):
        return

    _transition_target_invoicing_state(
        source_type=source_type,
        target_name=target_name,
        next_invoicing_status="Invoiced",
        sales_invoice_name=doc.name,
        active_lock_invoice=doc.name,
        audit_event_type="Submitted",
        actor=user,
        invoice_grand_total=doc.get("grand_total"),
        approved_net_payable=(target_snap or {}).get("approved_net_payable"),
        sales_invoice_ref=doc.name,
    )


def on_cancel_sales_invoice(doc, method=None):
    """Hook: require explicit Finance role + reason, release lock, preserve ``Commercial Approved``."""
    if not _is_ipc_invoice_doc(doc):
        return
    user = _enforce_authenticated_active_user()
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(
            _("Only an explicit Accountant or Accounts Manager may cancel an IPC Sales Invoice."),
            frappe.PermissionError,
        )
    reason = (doc.get("ipc_cancellation_reason") or "").strip()
    if not reason:
        frappe.throw(
            _("IPC Cancellation Reason is required when cancelling an IPC Sales Invoice."),
            frappe.ValidationError,
        )

    summary_rows = doc.get("ipc_summary") or ()
    source_type, target_name = (
        _resolve_target_from_summary_row(summary_rows[0])
        if summary_rows
        else _parse_lock_key(doc.get("active_ipc_lock"))
    )
    doc.active_ipc_lock = None
    if doc.get("name") and frappe.db.exists("Sales Invoice", doc.name):
        frappe.db.set_value("Sales Invoice", doc.name, "active_ipc_lock", None, update_modified=False)

    if source_type and target_name and frappe.db.exists(source_type, target_name):
        target_snap = frappe.db.get_value(source_type, target_name, ["approved_net_payable"], as_dict=True)
        _transition_target_invoicing_state(
            source_type=source_type,
            target_name=target_name,
            next_invoicing_status="Invoice Cancelled — Re-issue Required",
            sales_invoice_name=None,
            active_lock_invoice=None,
            audit_event_type="Cancelled",
            actor=user,
            invoice_grand_total=doc.get("grand_total"),
            approved_net_payable=(target_snap or {}).get("approved_net_payable"),
            reason=reason,
            sales_invoice_ref=doc.name,
        )


def on_trash_sales_invoice(doc, method=None):
    """Hook: release target Draft lock back to Pending / Re-issue Required if Draft is deleted."""
    lock_key = (doc.get("active_ipc_lock") or "").strip()
    if not lock_key and doc.get("name") and frappe.db.exists("Sales Invoice", doc.name):
        lock_key = (frappe.db.get_value("Sales Invoice", doc.name, "active_ipc_lock") or "").strip()
    source_type, target_name = _parse_lock_key(lock_key)
    if not source_type or not target_name or not doc.get("name"):
        return
    user = _enforce_authenticated_active_user()
    if cint(doc.get("docstatus")) == 0:
        _unlink_draft_target(
            source_type=source_type,
            target_name=target_name,
            actor=user,
            sales_invoice_ref=doc.name,
            invoice_grand_total=doc.get("grand_total"),
        )


def get_invoiceable_ipc_certificates(
    *,
    company: str,
    project: str,
    customer: str,
    currency: str,
) -> list[dict]:
    """Return approved, uninvoiced Contract Certificates and standalone IPCs visible to caller."""
    user = _enforce_authenticated_active_user()
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(
            _("Only an explicit Accountant or Accounts Manager may query invoiceable IPC certificates."),
            frappe.PermissionError,
        )
    if not (company and project and customer and currency):
        frappe.throw(
            _("Company, Project, Customer, and Currency are required to list invoiceable IPC certificates."),
            frappe.ValidationError,
        )

    results: list[dict] = []
    allowed_statuses = sorted(LINKABLE_INVOICING_STATUSES)

    certs = frappe.get_all(
        "IPC Contract Certificate",
        filters={
            "company": company,
            "project": project,
            "customer": customer,
            "currency": currency,
            "status": "Commercial Approved",
            "is_opening_baseline": 0,
            "invoicing_status": ["in", allowed_statuses],
        },
        fields=["name", "certificate_number", "ipc_period_start", "ipc_period_end", "approved_net_payable"],
        order_by="sequence_no asc",
    )
    for row in certs:
        doc = frappe.get_doc("IPC Contract Certificate", row.name)
        if not frappe.has_permission("IPC Contract Certificate", "read", doc=doc, user=user):
            continue
        if doc.get("active_invoice_lock"):
            continue
        if not all(
            frappe.has_permission(
                "IPC Calculation", "read", doc=frappe.get_doc("IPC Calculation", m.ipc_calculation), user=user
            )
            for m in (doc.members or ())
        ):
            continue
        prof_name = doc.get("lead_commercial_profile")
        prof = (
            frappe.get_doc("Contract Commercial Profile", prof_name)
            if prof_name and frappe.db.exists("Contract Commercial Profile", prof_name)
            else None
        )
        precision = cint(
            doc.get("rounding_precision_snapshot") or (prof.get("rounding_precision") if prof else 2) or 2
        )
        rounding_mode = (
            doc.get("rounding_mode_snapshot")
            or (prof.get("rounding_mode") if prof else "ROUND_HALF_UP")
            or "ROUND_HALF_UP"
        )
        bridge_totals = compute_ipc_invoice_bridge_totals(
            doc.financial_summary or (),
            precision=precision,
            rounding_mode=rounding_mode,
            d03_invoice_base_amount=invoice_base_tax_adjustment_amount(doc),
        )
        neg_blocked = bool(
            (
                bridge_totals["approved_net_payable"] < ZERO
                or bridge_totals["expected_invoice_grand_total"] < ZERO
            )
            and cint(prof.get("negative_ipc_invoicing_enabled") if prof else 0) != 1
        )
        results.append(
            {
                "source_certificate_type": SOURCE_CONTRACT_CERTIFICATE,
                "name": doc.name,
                "ipc_number": doc.certificate_number,
                "ipc_period_start": str(doc.ipc_period_start),
                "ipc_period_end": str(doc.ipc_period_end),
                "contract_reference": doc.get("contract_reference") or doc.get("lead_boq_header") or "",
                "boq_header": doc.get("lead_boq_header") or "",
                "gross_due_incl_vat": dec_str(bridge_totals["expected_invoice_grand_total"]),
                "approved_net_payable": dec_str(to_decimal(doc.approved_net_payable)),
                "invoicing_status": doc.invoicing_status,
                "negative_invoicing_blocked": neg_blocked,
                "fd06_block_reason": (
                    _(
                        "DEC-09 / FD-06 gate: negative IPC invoicing is disabled until Finance confirms Credit Note treatment."
                    )
                    if neg_blocked
                    else ""
                ),
            }
        )

    standalone_ipcs = frappe.get_all(
        "IPC Calculation",
        filters={
            "company": company,
            "project": project,
            "customer": customer,
            "currency": currency,
            "status": "Commercial Approved",
            "is_opening_baseline": 0,
            "invoicing_status": ["in", allowed_statuses],
        },
        fields=[
            "name",
            "ipc_number",
            "ipc_period_start",
            "ipc_period_end",
            "approved_net_payable",
            "contract_certificate",
        ],
        order_by="sequence_no asc",
    )
    for row in standalone_ipcs:
        if (row.get("contract_certificate") or "").strip():
            continue
        doc = frappe.get_doc("IPC Calculation", row.name)
        if not frappe.has_permission("IPC Calculation", "read", doc=doc, user=user):
            continue
        if doc.get("active_invoice_lock"):
            continue
        prof_name = doc.get("commercial_profile")
        prof = (
            frappe.get_doc("Contract Commercial Profile", prof_name)
            if prof_name and frappe.db.exists("Contract Commercial Profile", prof_name)
            else None
        )
        precision = cint(
            doc.get("rounding_precision_snapshot") or (prof.get("rounding_precision") if prof else 2) or 2
        )
        rounding_mode = (
            doc.get("rounding_mode_snapshot")
            or (prof.get("rounding_mode") if prof else "ROUND_HALF_UP")
            or "ROUND_HALF_UP"
        )
        bridge_totals = compute_ipc_invoice_bridge_totals(
            doc.financial_summary or (),
            precision=precision,
            rounding_mode=rounding_mode,
            d03_invoice_base_amount=invoice_base_tax_adjustment_amount(doc),
        )
        neg_blocked = bool(
            (
                bridge_totals["approved_net_payable"] < ZERO
                or bridge_totals["expected_invoice_grand_total"] < ZERO
            )
            and cint(prof.get("negative_ipc_invoicing_enabled") if prof else 0) != 1
        )
        results.append(
            {
                "source_certificate_type": SOURCE_IPC_CALCULATION,
                "name": doc.name,
                "ipc_number": doc.ipc_number,
                "ipc_period_start": str(doc.ipc_period_start),
                "ipc_period_end": str(doc.ipc_period_end),
                "contract_reference": (prof.get("contract_reference") if prof else "")
                or doc.get("boq_header")
                or "",
                "boq_header": doc.get("boq_header") or "",
                "gross_due_incl_vat": dec_str(bridge_totals["expected_invoice_grand_total"]),
                "approved_net_payable": dec_str(to_decimal(doc.approved_net_payable)),
                "invoicing_status": doc.invoicing_status,
                "negative_invoicing_blocked": neg_blocked,
                "fd06_block_reason": (
                    _(
                        "DEC-09 / FD-06 gate: negative IPC invoicing is disabled until Finance confirms Credit Note treatment."
                    )
                    if neg_blocked
                    else ""
                ),
            }
        )
    return results


def build_ipc_invoice_summary_payload(source_certificate_type: str, certificate_name: str) -> dict:
    """Return read-only summary row + DEC-03 tie-out targets for manual Finance invoicing."""
    user = _enforce_authenticated_active_user()
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(
            _("Only an explicit Accountant or Accounts Manager may inspect IPC invoice summary payloads."),
            frappe.PermissionError,
        )
    if source_certificate_type not in VALID_SOURCE_TYPES:
        frappe.throw(
            _("Invalid Source Certificate Type '{0}'.").format(source_certificate_type),
            frappe.ValidationError,
        )
    target_doc, profile = _load_target_and_profile(source_certificate_type, certificate_name)
    expected_hash = _enforce_target_integrity_and_permissions(target_doc, source_certificate_type, user)
    precision = cint(target_doc.rounding_precision_snapshot or profile.rounding_precision or 2)
    rounding_mode = target_doc.rounding_mode_snapshot or profile.rounding_mode or "ROUND_HALF_UP"
    bridge_totals = compute_ipc_invoice_bridge_totals(
        target_doc.financial_summary or (),
        precision=precision,
        rounding_mode=rounding_mode,
        d03_invoice_base_amount=invoice_base_tax_adjustment_amount(target_doc),
    )
    if not bridge_totals["requires_sales_invoice"]:
        frappe.throw(
            _("Certificate '{0}' is 'Zero-Net Closed' and does not require a Sales Invoice.").format(
                target_doc.name
            ),
            frappe.ValidationError,
        )
    summary_row = _build_summary_row_values(
        target_doc, source_certificate_type, profile, bridge_totals, expected_hash
    )
    route_slug = (
        "ipc-contract-certificate"
        if source_certificate_type == SOURCE_CONTRACT_CERTIFICATE
        else "ipc-calculation"
    )
    return {
        "summary_row": summary_row,
        "expected_net_total": dec_str(bridge_totals["expected_invoice_net_before_vat"]),
        "expected_vat_added": dec_str(bridge_totals["vat_added"]),
        "expected_grand_total": dec_str(bridge_totals["expected_invoice_grand_total"]),
        "expected_approved_net_payable": dec_str(bridge_totals["approved_net_payable"]),
        "total_settlement_deductions": dec_str(bridge_totals["total_settlement_deductions"]),
        "requires_disable_rounded_total": 1,
        "rounding_tolerance": dec_str(to_decimal(profile.get("rounding_tolerance"))),
        "prices_include_vat": cint(target_doc.prices_include_vat_snapshot),
        "currency": target_doc.get("currency") or "EGP",
        "rounding_precision": precision,
        "certificate_route": f"/app/{route_slug}/{target_doc.name}",
        "owner_ipc_document": target_doc.get("owner_ipc_document") or "",
        "owner_ipc_document_hash": target_doc.get("owner_ipc_document_hash") or "",
        "negative_ipc_invoicing_enabled": cint(profile.get("negative_ipc_invoicing_enabled")),
    }
