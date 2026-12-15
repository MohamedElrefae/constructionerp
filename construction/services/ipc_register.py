"""Phase 2 Slice 2D Read-Only IPC Register & Contract Financial Status Report Service (§20).

Enforces:
- Whole-IPC fail-closed §15 authorization via caller session (`frappe.get_list`,
  `frappe.has_permission`, `boq_permissions._scope_allows`, and
  `boq_permissions._has_whole_ipc_wbs_visibility`), plus `User Scope Context` containment.
- 100% pure `Decimal` arithmetic (zero `flt()` / `float()`).
- Frozen snapshot integrity for approved certificates with item snapshots (using frozen item
  and closing policy snapshots; only legacy/opening certificates without item snapshot rows fall
  back to `BOQ Header` contract totals).
- Immediate ERPNext `Sales Invoice` & live AR `outstanding_amount` reconciliation and
  mismatch detection without raw/unreviewed SQL queries.
"""

from __future__ import annotations

import json
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import cint

from construction.overrides import boq_permissions
from construction.services.ipc_engine import (
    HUNDRED,
    ONE,
    ZERO,
    compute_ipc_invoice_bridge_totals,
    dec_str,
    invoice_base_tax_adjustment_amount,
    round_currency,
    to_decimal,
    validate_sales_invoice_ipc_tieout,
    value_quantity_from_bands,
)
from construction.services.ipc_invoice_bridge import format_ipc_tieout_reasons
from construction.services.ipc_print import _resolve_print_policy_balances
from construction.services.ipc_service import (
    APPROVED_IPC_STATUSES,
    _enforce_authenticated_active_user,
)

SOURCE_IPC_CALCULATION = "IPC Calculation"
SOURCE_CONTRACT_CERTIFICATE = "IPC Contract Certificate"
TERMINAL_HISTORICAL_STATUSES = APPROVED_IPC_STATUSES | frozenset({"Superseded", "Rejected"})

SCOPE_TOP_LEVEL = "Top-Level Certificates"
SCOPE_CONTRACT_CERTS = "Contract Certificates Only"
SCOPE_STANDALONE_IPCS = "Standalone IPCs Only"
SCOPE_INCLUDE_MEMBERS = "Include Member IPCs"
VALID_CERTIFICATE_SCOPES = frozenset(
    {
        SCOPE_TOP_LEVEL,
        SCOPE_CONTRACT_CERTS,
        SCOPE_STANDALONE_IPCS,
        SCOPE_INCLUDE_MEMBERS,
    }
)


def _safe_json_load(raw, default):
    if raw is None or raw == "":
        return default
    if isinstance(raw, list | dict):
        return raw
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, type(default)) else default
    except (TypeError, ValueError):
        return default


def _normalize_filters(filters) -> frappe._dict:
    if filters is None:
        return frappe._dict()
    if isinstance(filters, str):
        text = filters.strip()
        if not text:
            return frappe._dict()
        parsed = json.loads(text)
        return frappe._dict(parsed if isinstance(parsed, dict) else {})
    if isinstance(filters, dict):
        return frappe._dict(filters)
    return frappe._dict()


def _date_str(value) -> str:
    if not value:
        return ""
    return str(value).strip()[:10]


def _resolve_scope_boundary(user: str, filters: frappe._dict) -> tuple[str | None, str | None, bool]:
    """Enforce active User Scope Context on report filters.

    Returns ``(scoped_company, scoped_project, has_access)``. Throws
    ``frappe.PermissionError`` if the caller explicitly requests a Company or
    Project outside their active scope. Returns ``has_access=False`` when
    ``enable_scope_context`` is enabled and an ordinary user has no active
    scope context assigned (fail-closed zero rows).
    """
    req_company = (filters.get("company") or "").strip() or None
    req_project = (filters.get("project") or "").strip() or None

    if user == "Administrator":
        return req_company, req_project, True
    try:
        if "System Manager" in (frappe.get_roles(user) or ()):
            return req_company, req_project, True
    except Exception:
        return req_company, req_project, False

    try:
        scope_enabled = cint(frappe.db.get_single_value("Construction Settings", "enable_scope_context")) == 1
    except Exception:
        return req_company, req_project, False

    if not scope_enabled:
        return req_company, req_project, True

    dims = boq_permissions._cached_scope_dims(user)
    if not dims:
        if req_company:
            frappe.throw(
                _("The selected scope does not permit this company."),
                frappe.PermissionError,
            )
        if req_project:
            frappe.throw(
                _("The selected scope does not permit this project."),
                frappe.PermissionError,
            )
        return None, None, False

    active_company = (dims.get("company") or "").strip() or None
    active_project = (dims.get("project") or "").strip() or None
    derived_company = (
        frappe.db.get_value("Project", active_project, "company")
        if not active_company and active_project
        else None
    )
    effective_company = active_company or derived_company

    if req_company and (not effective_company or req_company != effective_company):
        frappe.throw(
            _("The selected scope does not permit this company."),
            frappe.PermissionError,
        )
    if req_project and active_project and req_project != active_project:
        frappe.throw(
            _("The selected scope does not permit this project."),
            frappe.PermissionError,
        )
    if req_project and not active_project and effective_company:
        proj_company = frappe.db.get_value("Project", req_project, "company")
        if proj_company and proj_company != effective_company:
            frappe.throw(
                _("The selected scope does not permit this company."),
                frappe.PermissionError,
            )

    return req_company or effective_company, req_project or active_project, True


def _enforce_report_reader(user: str) -> None:
    if user == "Administrator":
        return
    if not frappe.has_permission(SOURCE_IPC_CALCULATION, "read", user=user) and not frappe.has_permission(
        SOURCE_CONTRACT_CERTIFICATE, "read", user=user
    ):
        frappe.throw(
            _("You do not have permission to view the IPC Register & Contract Financial Status report."),
            frappe.PermissionError,
        )


def _doc_is_whole_ipc_authorized(doctype: str, doc, member_docs: list, headers: list[str], user: str) -> bool:
    if not frappe.has_permission(doctype, "read", doc=doc, user=user):
        return False
    if doctype == SOURCE_CONTRACT_CERTIFICATE:
        for m_doc in member_docs:
            if not frappe.has_permission(SOURCE_IPC_CALCULATION, "read", doc=m_doc, user=user):
                return False
    if user == "Administrator":
        return True
    clean_headers = sorted({h for h in headers if h})
    if not clean_headers:
        return False
    if not boq_permissions._scope_allows(clean_headers, user):
        return False
    if not boq_permissions._has_whole_ipc_wbs_visibility(doc, clean_headers, user):
        return False
    return True


def _source_rate_map_for_doc(m_doc) -> dict[str, Decimal]:
    raw_snap = _safe_json_load(m_doc.get("source_response_snapshot"), {})
    out: dict[str, Decimal] = {}
    for entry in raw_snap.get("items") or ():
        if not isinstance(entry, dict):
            continue
        item_id = (entry.get("boq_item") or "").strip()
        if not item_id:
            continue
        raw_rate = entry.get("effective_unit_price")
        if raw_rate not in (None, ""):
            out[item_id] = to_decimal(raw_rate, label=f"{item_id} snapshot rate")
    return out


def _compute_frozen_contract_totals(
    member_docs: list,
    headers: list[str],
    *,
    precision: int,
    rounding_mode: str,
) -> tuple[Decimal, Decimal]:
    """Compute Original and Revised Contract Value from frozen item snapshots.

    Legacy or opening certificates that carry no item snapshot rows fall back to the
    corresponding `BOQ Header` contract totals.
    """
    orig_total = ZERO
    rev_total = ZERO
    has_item_rows = False

    for m_doc in member_docs:
        rate_map = _source_rate_map_for_doc(m_doc)
        for row in m_doc.get("items") or ():
            has_item_rows = True
            factor = to_decimal(row.get("factor") if row.get("factor") not in (None, "") else ONE)
            rate_bands = _safe_json_load(row.get("rate_bands_snapshot"), [])
            app_rate = to_decimal(row.get("applicable_rate"))
            snap_rate = rate_map.get(row.get("boq_item") or "")

            band0_rate = None
            if rate_bands and isinstance(rate_bands[0], dict):
                raw_b0 = rate_bands[0].get("rate")
                if raw_b0 is None:
                    raw_b0 = rate_bands[0].get("unit_rate")
                if raw_b0 not in (None, ""):
                    band0_rate = to_decimal(raw_b0)

            orig_rate = (
                band0_rate if band0_rate is not None else (snap_rate if snap_rate is not None else app_rate)
            )
            orig_qty = to_decimal(row.get("original_qty"))
            orig_item_val = round_currency(
                orig_qty * orig_rate * factor,
                precision=precision,
                rounding_mode=rounding_mode,
            )

            rev_qty = to_decimal(row.get("contractual_total_qty"))
            stored_rev_val = row.get("contractual_total_value")
            if rate_bands and rev_qty >= ZERO:
                rev_item_val = value_quantity_from_bands(
                    rev_qty,
                    rate_bands=rate_bands,
                    contract_unit_price=snap_rate if snap_rate is not None else app_rate,
                    factor=factor,
                    precision=precision,
                    rounding_mode=rounding_mode,
                )["gross_value"]
            elif stored_rev_val not in (None, "") and (to_decimal(stored_rev_val) != ZERO or rev_qty == ZERO):
                rev_item_val = round_currency(
                    to_decimal(stored_rev_val),
                    precision=precision,
                    rounding_mode=rounding_mode,
                )
            else:
                rev_item_val = round_currency(
                    rev_qty * app_rate * factor,
                    precision=precision,
                    rounding_mode=rounding_mode,
                )

            orig_total = round_currency(
                orig_total + orig_item_val, precision=precision, rounding_mode=rounding_mode
            )
            rev_total = round_currency(
                rev_total + rev_item_val, precision=precision, rounding_mode=rounding_mode
            )

    if has_item_rows:
        return orig_total, rev_total

    for h_name in sorted({h for h in headers if h}):
        h_vals = frappe.db.get_value(
            "BOQ Header",
            h_name,
            ["total_contract_value", "total_revised_value"],
            as_dict=True,
        )
        if not h_vals:
            continue
        o_val = to_decimal(h_vals.get("total_contract_value"))
        r_raw = h_vals.get("total_revised_value")
        r_val = o_val if (r_raw in (None, "") or to_decimal(r_raw) == ZERO) else to_decimal(r_raw)
        orig_total = round_currency(orig_total + o_val, precision=precision, rounding_mode=rounding_mode)
        rev_total = round_currency(rev_total + r_val, precision=precision, rounding_mode=rounding_mode)

    return orig_total, rev_total


def _resolve_register_policy_balances(
    doc,
    *,
    is_contract_cert: bool,
    is_member_row: bool,
    profile,
    precision: int,
    rounding_mode: str,
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    """Resolve closing advance and retention balances without mutating historical snapshots."""
    if is_member_row:
        return None, None, None

    status = (doc.get("status") or "").strip()
    if cint(doc.get("closing_balances_snapshotted")) == 1 or status in APPROVED_IPC_STATUSES:
        return _resolve_print_policy_balances(
            doc,
            is_contract_cert=is_contract_cert,
            profile=profile,
            precision=precision,
            rounding_mode=rounding_mode,
        )

    if status in TERMINAL_HISTORICAL_STATUSES:
        # Terminal legacy un-snapshotted historical docs never fall back to mutable live policies.
        summary_by_comp = {
            str(sr.get("component_type")): sr
            for sr in (doc.get("financial_summary") or ())
            if sr.get("component_type")
        }
        init_held = (
            round_currency(
                to_decimal(summary_by_comp["Initial Retention"].get("cumulative_current_amount")),
                precision=precision,
                rounding_mode=rounding_mode,
            )
            if "Initial Retention" in summary_by_comp
            else None
        )
        final_held = (
            round_currency(
                to_decimal(summary_by_comp["Final Retention"].get("cumulative_current_amount")),
                precision=precision,
                rounding_mode=rounding_mode,
            )
            if "Final Retention" in summary_by_comp
            else None
        )
        return None, init_held, final_held

    return _resolve_print_policy_balances(
        doc,
        is_contract_cert=is_contract_cert,
        profile=profile,
        precision=precision,
        rounding_mode=rounding_mode,
    )


def _fetch_sales_invoice_snapshot(si_name: str | None, user: str | None = None) -> tuple[dict | None, bool]:
    if not si_name:
        return None, False
    active_user = user or frappe.session.user
    if active_user != "Administrator" and not frappe.has_permission(
        "Sales Invoice", "read", user=active_user
    ):
        return None, True
    fields = [
        "name",
        "docstatus",
        "posting_date",
        "company",
        "customer",
        "currency",
        "party_account_currency",
        "conversion_rate",
        "grand_total",
        "base_grand_total",
        "net_total",
        "total_taxes_and_charges",
        "disable_rounded_total",
        "outstanding_amount",
        "status",
        "is_return",
        "active_ipc_lock",
    ]
    res = frappe.db.get_value("Sales Invoice", si_name, fields, as_dict=True)
    if not (isinstance(res, dict) and res.get("name")):
        return None, False
    if active_user != "Administrator" and not frappe.has_permission(
        "Sales Invoice", "read", doc=si_name, user=active_user
    ):
        return None, True
    return dict(res), False


def _resolve_ar_invoice_total(
    si_row: dict,
    *,
    si_grand: Decimal,
    si_currency: str,
    ar_currency: str,
    linked_si_name: str,
    precision: int,
    rounding_mode: str,
) -> tuple[Decimal | None, str | None]:
    """Return Sales Invoice total expressed in ERPNext's AR receivable account currency."""
    if not ar_currency or ar_currency == si_currency:
        return si_grand, None

    si_company = (si_row.get("company") or "").strip()
    company_currency = (
        (frappe.db.get_value("Company", si_company, "default_currency") or "").strip() if si_company else ""
    )
    if company_currency and ar_currency != company_currency:
        return (
            None,
            _(
                "Receivable account currency '{0}' matches neither invoice currency '{1}' nor company currency '{2}'."
            ).format(ar_currency, si_currency, company_currency),
        )

    raw_base_grand = si_row.get("base_grand_total")
    if raw_base_grand not in (None, ""):
        base_grand = round_currency(
            to_decimal(raw_base_grand),
            precision=precision,
            rounding_mode=rounding_mode,
        )
        if base_grand != ZERO or si_grand == ZERO:
            return base_grand, None

    raw_conv_rate = si_row.get("conversion_rate")
    if raw_conv_rate not in (None, ""):
        conv_rate = to_decimal(raw_conv_rate)
        if conv_rate > ZERO:
            return (
                round_currency(
                    si_grand * conv_rate,
                    precision=precision,
                    rounding_mode=rounding_mode,
                ),
                None,
            )

    return (
        None,
        _(
            "Cannot reconcile ERPNext AR in '{0}' because Sales Invoice '{1}' has no base_grand_total or positive conversion_rate."
        ).format(ar_currency, linked_si_name),
    )


def _ar_result(
    *,
    linked_sales_invoice: str = "",
    invoice_docstatus: int | None = None,
    invoice_posting_date: str = "",
    invoice_grand_total: Decimal | None = None,
    ar_currency: str = "",
    ar_invoice_total: Decimal | None = None,
    paid_amount: Decimal | None = None,
    outstanding_amount: Decimal | None = None,
    invoice_variance: Decimal | None = None,
    ar_reconciliation_status: str = "",
    ar_reconciliation_code: str = "neutral",
    has_reconciliation_mismatch: int = 0,
    reconciliation_notes: str = "",
) -> dict:
    return {
        "linked_sales_invoice": linked_sales_invoice,
        "invoice_docstatus": invoice_docstatus,
        "invoice_posting_date": invoice_posting_date,
        "invoice_grand_total": invoice_grand_total,
        "ar_currency": ar_currency,
        "ar_invoice_total": ar_invoice_total,
        "paid_amount": paid_amount,
        "outstanding_amount": outstanding_amount,
        "invoice_variance": invoice_variance,
        "ar_reconciliation_status": ar_reconciliation_status,
        "ar_reconciliation_code": ar_reconciliation_code,
        "has_reconciliation_mismatch": has_reconciliation_mismatch,
        "reconciliation_notes": reconciliation_notes,
    }


def _reconcile_certificate_with_sales_invoice(
    doc,
    *,
    source_type: str,
    is_member_row: bool,
    profile,
    bridge_totals: dict,
    si_row: dict | None,
    orphan_lock_invoices: list[str],
    precision: int,
    rounding_mode: str,
    si_permission_denied: bool = False,
) -> dict:
    """Reconcile a certificate against its linked Sales Invoice and ERPNext AR balance."""
    linked_si_name = (doc.get("linked_sales_invoice") or "").strip()
    if is_member_row:
        return _ar_result(
            linked_sales_invoice=linked_si_name,
            ar_reconciliation_status=_("Aggregated on Contract Certificate"),
            ar_reconciliation_code="neutral",
        )

    if si_permission_denied and linked_si_name:
        return _ar_result(
            linked_sales_invoice=linked_si_name,
            ar_reconciliation_status=_("Permission Required"),
            ar_reconciliation_code="restricted",
            has_reconciliation_mismatch=0,
            reconciliation_notes=_("Not authorized"),
        )

    status = (doc.get("status") or "").strip()
    inv_status = (doc.get("invoicing_status") or "").strip()
    is_opening = cint(doc.get("is_opening_baseline")) == 1
    active_lock_invoice = (doc.get("active_invoice_lock") or "").strip()
    lock_key = f"{source_type}::{doc.name}"

    exp_grand = round_currency(
        bridge_totals["expected_invoice_grand_total"],
        precision=precision,
        rounding_mode=rounding_mode,
    )
    requires_si = bool(bridge_totals.get("requires_sales_invoice"))
    mismatch_reasons: list[str] = []

    other_active_locks = [name for name in orphan_lock_invoices if name and name != linked_si_name]
    if other_active_locks:
        mismatch_reasons.append(
            _("Conflicting active Sales Invoice lock(s): {0}.").format(", ".join(sorted(other_active_locks)))
        )

    si_grand: Decimal | None = None
    ar_invoice_total: Decimal | None = None
    ar_outstanding: Decimal | None = None
    paid_amount: Decimal | None = None
    inv_variance: Decimal | None = None
    si_posting_date = ""
    si_docstatus: int | None = None
    ar_currency = ""

    if si_row is not None:
        si_docstatus = cint(si_row.get("docstatus"))
        si_posting_date = _date_str(si_row.get("posting_date"))
        si_currency = (si_row.get("currency") or doc.get("currency") or "").strip()
        ar_currency = (si_row.get("party_account_currency") or "").strip() or si_currency
        si_grand = round_currency(
            to_decimal(si_row.get("grand_total")),
            precision=precision,
            rounding_mode=rounding_mode,
        )
        inv_variance = round_currency(
            si_grand - exp_grand,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        if si_docstatus == 1:
            ar_invoice_total, ar_currency_err = _resolve_ar_invoice_total(
                si_row,
                si_grand=si_grand,
                si_currency=si_currency,
                ar_currency=ar_currency,
                linked_si_name=linked_si_name,
                precision=precision,
                rounding_mode=rounding_mode,
            )
            ar_outstanding = round_currency(
                to_decimal(si_row.get("outstanding_amount")),
                precision=precision,
                rounding_mode=rounding_mode,
            )
            if ar_currency_err:
                mismatch_reasons.append(ar_currency_err)
            elif ar_invoice_total is not None:
                paid_amount = round_currency(
                    ar_invoice_total - ar_outstanding,
                    precision=precision,
                    rounding_mode=rounding_mode,
                )

    def _si_ar_result(**overrides) -> dict:
        base = {
            "linked_sales_invoice": linked_si_name,
            "invoice_docstatus": si_docstatus,
            "invoice_posting_date": si_posting_date,
            "invoice_grand_total": si_grand,
            "ar_currency": ar_currency,
            "ar_invoice_total": ar_invoice_total,
            "paid_amount": paid_amount,
            "outstanding_amount": ar_outstanding,
            "invoice_variance": inv_variance,
        }
        base.update(overrides)
        return _ar_result(**base)

    if is_opening:
        if linked_si_name or active_lock_invoice or orphan_lock_invoices:
            mismatch_reasons.append(_("Opening baseline IPC-000 cannot hold a Sales Invoice link or lock."))
        if inv_status != "Not Applicable (Opening)":
            mismatch_reasons.append(
                _("Opening baseline has unexpected invoicing status '{0}'.").format(inv_status)
            )
        if mismatch_reasons:
            return _si_ar_result(
                ar_reconciliation_status=_("Mismatch — Opening IPC Linked"),
                ar_reconciliation_code="mismatch",
                has_reconciliation_mismatch=1,
                reconciliation_notes="; ".join(mismatch_reasons),
            )
        return _ar_result(
            ar_reconciliation_status=_("Opening Baseline (Not Invoiced)"),
            ar_reconciliation_code="neutral",
        )

    if status not in APPROVED_IPC_STATUSES:
        active_si = bool(si_row is not None and cint(si_row.get("docstatus")) < 2)
        if active_si or active_lock_invoice or orphan_lock_invoices:
            mismatch_reasons.append(_("Non-approved certificate has an active Sales Invoice link or lock."))
            return _si_ar_result(
                ar_reconciliation_status=_("Mismatch — Active Invoice on Non-Approved IPC"),
                ar_reconciliation_code="mismatch",
                has_reconciliation_mismatch=1,
                reconciliation_notes="; ".join(mismatch_reasons),
            )
        if status == "Superseded":
            clean_status = _("Superseded (Historical)")
        elif status == "Rejected":
            clean_status = _("Rejected (No Invoice)")
        else:
            clean_status = _("Pending Commercial Approval")
        return _si_ar_result(
            ar_reconciliation_status=clean_status,
            ar_reconciliation_code="pending" if status not in ("Superseded", "Rejected") else "neutral",
        )

    # Approved regular certificate
    if inv_status == "Zero-Net Closed":
        if requires_si:
            mismatch_reasons.append(
                _("FD-12 mismatch: certificate with non-zero work/cash is Zero-Net Closed.")
            )
        if linked_si_name or active_lock_invoice or orphan_lock_invoices:
            mismatch_reasons.append(
                _("Zero-Net Closed certificate must not carry a Sales Invoice link or lock.")
            )
        if mismatch_reasons:
            return _si_ar_result(
                ar_reconciliation_status=_("Mismatch — Zero-Net Closed Conflict"),
                ar_reconciliation_code="mismatch",
                has_reconciliation_mismatch=1,
                reconciliation_notes="; ".join(mismatch_reasons),
            )
        return _ar_result(
            invoice_variance=ZERO,
            ar_reconciliation_status=_("Zero-Net Closed (Reconciled)"),
            ar_reconciliation_code="reconciled",
        )

    if inv_status in ("Pending Invoice", "Invoice Cancelled — Re-issue Required"):
        if linked_si_name or active_lock_invoice or orphan_lock_invoices:
            mismatch_reasons.append(
                _("Invoicing status '{0}' still retains a Sales Invoice link or active lock.").format(
                    inv_status
                )
            )
            return _si_ar_result(
                ar_reconciliation_status=_("Mismatch — Unexpected Invoice Lock"),
                ar_reconciliation_code="mismatch",
                has_reconciliation_mismatch=1,
                reconciliation_notes="; ".join(mismatch_reasons),
            )
        is_reissue = inv_status == "Invoice Cancelled — Re-issue Required"
        return _ar_result(
            ar_reconciliation_status=(
                _("Invoice Cancelled — Re-issue Required") if is_reissue else _("Pending Invoice")
            ),
            ar_reconciliation_code="reissue_required" if is_reissue else "pending",
        )

    if inv_status not in ("Draft Invoice Linked", "Invoiced"):
        mismatch_reasons.append(_("Unknown or invalid invoicing status '{0}'.").format(inv_status))
        return _si_ar_result(
            ar_reconciliation_status=_("Mismatch — Invalid Invoicing Status"),
            ar_reconciliation_code="mismatch",
            has_reconciliation_mismatch=1,
            reconciliation_notes="; ".join(mismatch_reasons),
        )

    # Draft Invoice Linked or Invoiced — verify 1:1 link, lock, totals, and AR
    if not linked_si_name or si_row is None:
        mismatch_reasons.append(
            _("Certificate '{0}' points to missing Sales Invoice '{1}'.").format(
                doc.name, linked_si_name or "—"
            )
        )
        return _ar_result(
            linked_sales_invoice=linked_si_name,
            ar_reconciliation_status=_("Mismatch — Missing Linked Sales Invoice"),
            ar_reconciliation_code="mismatch",
            has_reconciliation_mismatch=1,
            reconciliation_notes="; ".join(mismatch_reasons),
        )

    expected_docstatus = 0 if inv_status == "Draft Invoice Linked" else 1
    actual_docstatus = cint(si_row.get("docstatus"))
    if actual_docstatus != expected_docstatus:
        mismatch_reasons.append(
            _("Sales Invoice '{0}' docstatus is {1}, expected {2} for '{3}'.").format(
                linked_si_name, actual_docstatus, expected_docstatus, inv_status
            )
        )
    if (si_row.get("active_ipc_lock") or "").strip() != lock_key:
        mismatch_reasons.append(
            _("Sales Invoice '{0}' active_ipc_lock does not match '{1}'.").format(linked_si_name, lock_key)
        )
    if active_lock_invoice != linked_si_name:
        mismatch_reasons.append(
            _("Certificate active_invoice_lock '{0}' diverges from linked_sales_invoice '{1}'.").format(
                active_lock_invoice or "—", linked_si_name
            )
        )
    if (si_row.get("company") or "") != (doc.get("company") or ""):
        mismatch_reasons.append(_("Sales Invoice Company does not match certificate Company."))
    if (si_row.get("customer") or "") != (doc.get("customer") or ""):
        mismatch_reasons.append(_("Sales Invoice Customer does not match certificate Customer."))
    if (si_row.get("currency") or "") != (doc.get("currency") or ""):
        mismatch_reasons.append(_("Sales Invoice Currency does not match certificate Currency."))

    if (bridge_totals.get("approved_net_payable", ZERO) < ZERO or exp_grand < ZERO) and cint(
        profile.get("negative_ipc_invoicing_enabled") if profile else 0
    ) != 1:
        mismatch_reasons.append(
            _(
                "FD-06 gate: linked Sales Invoice exists while negative IPC invoicing is disabled on Contract Commercial Profile."
            )
        )

    prices_include_vat = bool(cint(doc.get("prices_include_vat_snapshot")))
    rounding_tolerance = to_decimal(profile.get("rounding_tolerance") if profile else ZERO)
    tieout = validate_sales_invoice_ipc_tieout(
        bridge_totals=bridge_totals,
        sales_invoice_grand_total=si_row.get("grand_total"),
        sales_invoice_net_total=si_row.get("net_total"),
        sales_invoice_taxes_total=si_row.get("total_taxes_and_charges"),
        disable_rounded_total=cint(si_row.get("disable_rounded_total")),
        prices_include_vat=prices_include_vat,
        rounding_tolerance=rounding_tolerance,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    if not tieout["is_reconciled"]:
        mismatch_reasons.extend(format_ipc_tieout_reasons(tieout))

    if actual_docstatus == 1 and ar_outstanding is not None and ar_invoice_total is not None:
        if cint(si_row.get("is_return")) == 0 and ar_invoice_total >= ZERO:
            if ar_outstanding < ZERO or ar_outstanding > ar_invoice_total:
                mismatch_reasons.append(
                    _("Live ERPNext AR outstanding_amount ({0}) is out of bounds [0, {1}] in {2}.").format(
                        dec_str(ar_outstanding), dec_str(ar_invoice_total), ar_currency
                    )
                )

    if mismatch_reasons:
        return _si_ar_result(
            ar_reconciliation_status=_("Mismatch — Invoice / AR Discrepancy"),
            ar_reconciliation_code="mismatch",
            has_reconciliation_mismatch=1,
            reconciliation_notes="; ".join(mismatch_reasons),
        )

    if inv_status == "Draft Invoice Linked":
        clean_ar_status = _("Draft Linked (Reconciled)")
    elif ar_outstanding is not None and ar_invoice_total is not None:
        if ar_outstanding == ZERO and ar_invoice_total != ZERO:
            clean_ar_status = _("Invoiced — Paid (Reconciled)")
        elif ZERO < ar_outstanding < ar_invoice_total:
            clean_ar_status = _("Invoiced — Partially Paid (Reconciled)")
        else:
            clean_ar_status = _("Invoiced — Unpaid (Reconciled)")
    else:
        clean_ar_status = _("Invoiced (Reconciled)")

    return _si_ar_result(
        ar_reconciliation_status=clean_ar_status,
        ar_reconciliation_code="reconciled",
    )


def _collect_candidate_entries(
    user: str,
    filters: frappe._dict,
    scoped_company: str | None,
    scoped_project: str | None,
) -> list[tuple[str, object, list, list[str], bool]]:
    """Fetch whole-IPC authorized certificate records matching scope & base filters."""
    cert_scope = (filters.get("certificate_scope") or SCOPE_TOP_LEVEL).strip() or SCOPE_TOP_LEVEL
    if cert_scope not in VALID_CERTIFICATE_SCOPES:
        frappe.throw(
            _("Invalid Certificate Scope filter '{0}'.").format(cert_scope),
            frappe.ValidationError,
        )

    base_filters: dict = {}
    if scoped_company:
        base_filters["company"] = scoped_company
    if scoped_project:
        base_filters["project"] = scoped_project
    if (filters.get("customer") or "").strip():
        base_filters["customer"] = filters["customer"].strip()
    if (filters.get("status") or "").strip():
        base_filters["status"] = filters["status"].strip()
    if (filters.get("invoicing_status") or "").strip():
        base_filters["invoicing_status"] = filters["invoicing_status"].strip()

    req_boq_header = (filters.get("boq_header") or "").strip() or None
    req_from_cutoff = _date_str(filters.get("from_cutoff_date"))
    req_to_cutoff = _date_str(filters.get("to_cutoff_date"))

    entries: list[tuple[str, object, list, list[str], bool]] = []

    if cert_scope in (SCOPE_TOP_LEVEL, SCOPE_CONTRACT_CERTS, SCOPE_INCLUDE_MEMBERS):
        cert_names = frappe.get_list(
            SOURCE_CONTRACT_CERTIFICATE,
            filters=dict(base_filters),
            pluck="name",
            order_by="sequence_no asc, creation asc",
        )
        for cert_name in cert_names or ():
            cert_doc = frappe.get_doc(SOURCE_CONTRACT_CERTIFICATE, cert_name)
            member_docs = [
                frappe.get_doc(SOURCE_IPC_CALCULATION, m_row.ipc_calculation)
                for m_row in (cert_doc.get("members") or ())
                if m_row.get("ipc_calculation")
            ]
            headers = list(
                dict.fromkeys(
                    h
                    for h in [
                        *(m.boq_header for m in member_docs if m.get("boq_header")),
                        cert_doc.get("lead_boq_header"),
                    ]
                    if h
                )
            )
            if not _doc_is_whole_ipc_authorized(
                SOURCE_CONTRACT_CERTIFICATE, cert_doc, member_docs, headers, user
            ):
                continue
            if req_boq_header and req_boq_header not in headers:
                continue
            eff_cutoff = _date_str(cert_doc.get("cutoff_date") or cert_doc.get("ipc_period_end"))
            if req_from_cutoff and (not eff_cutoff or eff_cutoff < req_from_cutoff):
                continue
            if req_to_cutoff and (not eff_cutoff or eff_cutoff > req_to_cutoff):
                continue
            entries.append((SOURCE_CONTRACT_CERTIFICATE, cert_doc, member_docs, headers, False))

    if cert_scope in (SCOPE_TOP_LEVEL, SCOPE_STANDALONE_IPCS, SCOPE_INCLUDE_MEMBERS):
        ipc_filters = dict(base_filters)
        if req_boq_header:
            ipc_filters["boq_header"] = req_boq_header
        ipc_names = frappe.get_list(
            SOURCE_IPC_CALCULATION,
            filters=ipc_filters,
            pluck="name",
            order_by="sequence_no asc, creation asc",
        )
        for ipc_name in ipc_names or ():
            ipc_doc = frappe.get_doc(SOURCE_IPC_CALCULATION, ipc_name)
            is_member = bool((ipc_doc.get("contract_certificate") or "").strip())
            if is_member and cert_scope != SCOPE_INCLUDE_MEMBERS:
                continue
            headers = [ipc_doc.get("boq_header")] if ipc_doc.get("boq_header") else []
            if not _doc_is_whole_ipc_authorized(SOURCE_IPC_CALCULATION, ipc_doc, [ipc_doc], headers, user):
                continue
            eff_cutoff = _date_str(ipc_doc.get("cutoff_date") or ipc_doc.get("ipc_period_end"))
            if req_from_cutoff and (not eff_cutoff or eff_cutoff < req_from_cutoff):
                continue
            if req_to_cutoff and (not eff_cutoff or eff_cutoff > req_to_cutoff):
                continue
            entries.append((SOURCE_IPC_CALCULATION, ipc_doc, [ipc_doc], headers, is_member))

    return entries


def _build_register_row(
    source_type: str,
    doc,
    member_docs: list,
    headers: list[str],
    is_member_row: bool,
    *,
    profile,
    si_row: dict | None,
    orphan_lock_invoices: list[str],
    si_permission_denied: bool = False,
) -> dict:
    is_cert = source_type == SOURCE_CONTRACT_CERTIFICATE
    precision = cint(
        doc.get("rounding_precision_snapshot") or (profile.get("rounding_precision") if profile else 2) or 2
    )
    rounding_mode = (
        doc.get("rounding_mode_snapshot")
        or (profile.get("rounding_mode") if profile else "ROUND_HALF_UP")
        or "ROUND_HALF_UP"
    )
    contract_ref = (
        (doc.get("contract_reference") or "").strip()
        if is_cert
        else ((profile.get("contract_reference") or "").strip() if profile else "")
        or (doc.get("boq_header") or "")
    )
    contract_type = (profile.get("contract_type") if profile else "") or ""

    orig_contract_val, rev_contract_val = _compute_frozen_contract_totals(
        member_docs,
        headers,
        precision=precision,
        rounding_mode=rounding_mode,
    )

    cum_measured_val = ZERO
    cum_sys_gross = ZERO
    uncertified_wip_val = ZERO
    override_var_total = ZERO

    for m_doc in member_docs:
        for row in m_doc.get("items") or ():
            factor = to_decimal(row.get("factor") if row.get("factor") not in (None, "") else ONE)
            rate_bands = _safe_json_load(row.get("rate_bands_snapshot"), [])
            app_rate = to_decimal(row.get("applicable_rate"))
            measured_cum = to_decimal(row.get("accepted_measured_cum_qty"))
            if measured_cum >= ZERO:
                measured_gross = value_quantity_from_bands(
                    measured_cum,
                    rate_bands=rate_bands,
                    contract_unit_price=app_rate,
                    factor=factor,
                    precision=precision,
                    rounding_mode=rounding_mode,
                )["gross_value"]
            else:
                measured_gross = round_currency(
                    measured_cum * app_rate * factor,
                    precision=precision,
                    rounding_mode=rounding_mode,
                )
            cert_gross = to_decimal(row.get("gross_certified_value"))
            item_wip = round_currency(
                max(ZERO, measured_gross - cert_gross),
                precision=precision,
                rounding_mode=rounding_mode,
            )
            cum_measured_val = round_currency(
                cum_measured_val + measured_gross,
                precision=precision,
                rounding_mode=rounding_mode,
            )
            cum_sys_gross = round_currency(
                cum_sys_gross + to_decimal(row.get("system_calculated_value")),
                precision=precision,
                rounding_mode=rounding_mode,
            )
            uncertified_wip_val = round_currency(
                uncertified_wip_val + item_wip,
                precision=precision,
                rounding_mode=rounding_mode,
            )
            override_var_total = round_currency(
                override_var_total + to_decimal(row.get("variance_value")),
                precision=precision,
                rounding_mode=rounding_mode,
            )

    cum_app_gross = round_currency(
        to_decimal(doc.get("cumulative_net_certified_work")),
        precision=precision,
        rounding_mode=rounding_mode,
    )
    pct_rev_contract = (
        round_currency(
            (cum_app_gross / rev_contract_val) * HUNDRED,
            precision=2,
            rounding_mode=rounding_mode,
        )
        if rev_contract_val > ZERO
        else ZERO
    )

    if is_member_row:
        bridge_totals = compute_ipc_invoice_bridge_totals(
            [], precision=precision, rounding_mode=rounding_mode
        )
        period_app_gross = round_currency(
            to_decimal(doc.get("period_net_certified_work")),
            precision=precision,
            rounding_mode=rounding_mode,
        )
        expected_si_total = None
        period_adv_rec = None
        period_init_ret = None
        period_final_ret = None
        period_other_tax = None
        app_net_payable = None
        net_override_amt = None
    else:
        summary_rows = doc.get("financial_summary") or ()
        bridge_totals = compute_ipc_invoice_bridge_totals(
            summary_rows,
            precision=precision,
            rounding_mode=rounding_mode,
            d03_invoice_base_amount=invoice_base_tax_adjustment_amount(doc),
        )
        period_app_gross = (
            bridge_totals["gross_certified_work"]
            if summary_rows
            else round_currency(
                to_decimal(doc.get("period_net_certified_work")),
                precision=precision,
                rounding_mode=rounding_mode,
            )
        )
        expected_si_total = bridge_totals["expected_invoice_grand_total"]
        period_adv_rec = bridge_totals["advance_recovery"]
        period_init_ret = bridge_totals["initial_retention"]
        period_final_ret = bridge_totals["final_retention"]
        period_other_tax = round_currency(
            (
                bridge_totals["stockpiled_materials_net"]
                + bridge_totals["materials_price_differences"]
                + bridge_totals["vat_added"]
            )
            - (
                bridge_totals["vat_withheld"]
                + bridge_totals["tax_withholding"]
                + bridge_totals["other_deductions_net"]
            ),
            precision=precision,
            rounding_mode=rounding_mode,
        )
        app_net_payable = round_currency(
            to_decimal(doc.get("approved_net_payable")),
            precision=precision,
            rounding_mode=rounding_mode,
        )
        net_override_amt = round_currency(
            to_decimal(doc.get("net_override_amount")),
            precision=precision,
            rounding_mode=rounding_mode,
        )

    adv_rem, init_ret_held, final_ret_held = _resolve_register_policy_balances(
        doc,
        is_contract_cert=is_cert,
        is_member_row=is_member_row,
        profile=profile,
        precision=precision,
        rounding_mode=rounding_mode,
    )

    reconcile = _reconcile_certificate_with_sales_invoice(
        doc,
        source_type=source_type,
        is_member_row=is_member_row,
        profile=profile,
        bridge_totals=bridge_totals,
        si_row=si_row,
        orphan_lock_invoices=orphan_lock_invoices,
        precision=precision,
        rounding_mode=rounding_mode,
        si_permission_denied=si_permission_denied,
    )

    row_kind = (
        _("IPC Calculation (Contract Member)")
        if is_member_row
        else (_("Contract Certificate") if is_cert else _("Standalone IPC"))
    )

    return {
        "certificate_type": source_type,
        "row_kind": row_kind,
        "is_member_row": 1 if is_member_row else 0,
        "is_opening_baseline": cint(doc.get("is_opening_baseline")),
        "certificate_name": doc.name,
        "contract_certificate": (doc.get("contract_certificate") or "") if not is_cert else doc.name,
        "ipc_number": doc.get("certificate_number") if is_cert else doc.get("ipc_number"),
        "sequence_no": cint(doc.get("sequence_no")),
        "company": doc.get("company") or "",
        "project": doc.get("project") or "",
        "contract_reference": contract_ref,
        "boq_header": ", ".join(headers),
        "contract_type": contract_type,
        "customer": doc.get("customer") or "",
        "currency": doc.get("currency") or "EGP",
        "original_contract_value": orig_contract_val,
        "revised_contract_value": rev_contract_val,
        "ipc_period_start": _date_str(doc.get("ipc_period_start")),
        "ipc_period_end": _date_str(doc.get("ipc_period_end")),
        "cutoff_date": _date_str(doc.get("cutoff_date") or doc.get("ipc_period_end")),
        "status": doc.get("status") or "",
        "invoicing_status": doc.get("invoicing_status") or "",
        "cum_accepted_measured_value": cum_measured_val,
        "cum_system_calculated_gross": cum_sys_gross,
        "cum_approved_gross": cum_app_gross,
        "pct_of_revised_contract": pct_rev_contract,
        "uncertified_wip_value": uncertified_wip_val,
        "override_variance_total": override_var_total,
        "net_override_amount": net_override_amt,
        "period_approved_gross": period_app_gross,
        "period_advance_recovery": period_adv_rec,
        "period_initial_retention": period_init_ret,
        "period_final_retention": period_final_ret,
        "period_other_tax_summary": period_other_tax,
        "expected_invoice_grand_total": expected_si_total,
        "approved_net_payable": app_net_payable,
        "remaining_advance_balance": adv_rem,
        "cumulative_initial_retention_held": init_ret_held,
        "cumulative_final_retention_held": final_ret_held,
        "linked_sales_invoice": reconcile["linked_sales_invoice"],
        "invoice_docstatus": reconcile["invoice_docstatus"],
        "invoice_posting_date": reconcile["invoice_posting_date"],
        "invoice_grand_total": reconcile["invoice_grand_total"],
        "ar_currency": reconcile["ar_currency"],
        "ar_invoice_total": reconcile["ar_invoice_total"],
        "paid_amount": reconcile["paid_amount"],
        "outstanding_amount": reconcile["outstanding_amount"],
        "invoice_variance": reconcile["invoice_variance"],
        "ar_reconciliation_status": reconcile["ar_reconciliation_status"],
        "ar_reconciliation_code": reconcile["ar_reconciliation_code"],
        "has_reconciliation_mismatch": reconcile["has_reconciliation_mismatch"],
        "reconciliation_notes": reconcile["reconciliation_notes"],
    }


def _build_report_summary(rows: list[dict]) -> list[dict]:
    active_rows = [
        r
        for r in rows
        if not cint(r.get("is_member_row"))
        and not cint(r.get("is_opening_baseline"))
        and r.get("status") in APPROVED_IPC_STATUSES
    ]
    mismatch_count = sum(cint(r.get("has_reconciliation_mismatch")) for r in rows)

    summary = [
        {
            "value": len(rows),
            "label": _("Certificates Shown"),
            "datatype": "Int",
            "indicator": "Blue",
        },
        {
            "value": len(active_rows),
            "label": _("Active Approved Certificates"),
            "datatype": "Int",
            "indicator": "Green",
        },
        {
            "value": mismatch_count,
            "label": _("Reconciliation Mismatches"),
            "datatype": "Int",
            "indicator": "Red" if mismatch_count > 0 else "Green",
        },
    ]

    currencies = sorted({(r.get("currency") or "").strip() for r in active_rows if r.get("currency")})
    if len(currencies) == 1:
        cur = currencies[0]
        total_period_gross = sum((to_decimal(r.get("period_approved_gross")) for r in active_rows), ZERO)
        total_net_payable = sum((to_decimal(r.get("approved_net_payable")) for r in active_rows), ZERO)
        submitted_invoiced_rows = [
            r
            for r in active_rows
            if r.get("invoice_docstatus") == 1 and r.get("invoice_grand_total") is not None
        ]
        total_invoiced = sum(
            (to_decimal(r.get("invoice_grand_total")) for r in submitted_invoiced_rows),
            ZERO,
        )
        submitted_ar_rows = [
            r
            for r in active_rows
            if r.get("invoice_docstatus") == 1 and r.get("outstanding_amount") is not None
        ]
        ar_currencies = sorted(
            {
                (r.get("ar_currency") or r.get("currency") or "").strip()
                for r in submitted_ar_rows
                if (r.get("ar_currency") or r.get("currency"))
            }
        )
        summary.extend(
            [
                {
                    "value": round_currency(total_period_gross, precision=2),
                    "label": _("Total Period Approved Gross"),
                    "datatype": "Currency",
                    "currency": cur,
                    "indicator": "Blue",
                },
                {
                    "value": round_currency(total_net_payable, precision=2),
                    "label": _("Total Approved Net Payable"),
                    "datatype": "Currency",
                    "currency": cur,
                    "indicator": "Green",
                },
                {
                    "value": round_currency(total_invoiced, precision=2),
                    "label": _("Total Invoiced Gross"),
                    "datatype": "Currency",
                    "currency": cur,
                    "indicator": "Blue",
                },
            ]
        )
        if len(ar_currencies) <= 1:
            total_ar = sum((to_decimal(r.get("outstanding_amount")) for r in submitted_ar_rows), ZERO)
            summary.append(
                {
                    "value": round_currency(total_ar, precision=2),
                    "label": _("Total Open AR Outstanding"),
                    "datatype": "Currency",
                    "currency": ar_currencies[0] if ar_currencies else cur,
                    "indicator": "Orange" if total_ar > ZERO else "Green",
                }
            )
        else:
            summary.append(
                {
                    "value": _("Mixed AR Currencies ({0})").format(", ".join(ar_currencies)),
                    "label": _("Total Open AR Outstanding"),
                    "datatype": "Data",
                    "indicator": "Orange",
                }
            )
    elif len(currencies) > 1:
        summary.append(
            {
                "value": _("Mixed Currencies ({0}) — Filter by Company or Currency").format(
                    ", ".join(currencies)
                ),
                "label": _("Currency Totals"),
                "datatype": "Data",
                "indicator": "Orange",
            }
        )

    return summary


def get_ipc_register_columns() -> list[dict]:
    """Return bilingual-ready Script Report columns for IPC Register & Contract Financial Status."""
    return [
        {
            "fieldname": "company",
            "label": _("Company"),
            "fieldtype": "Link",
            "options": "Company",
            "width": 130,
        },
        {
            "fieldname": "project",
            "label": _("Project"),
            "fieldtype": "Link",
            "options": "Project",
            "width": 130,
        },
        {
            "fieldname": "contract_reference",
            "label": _("Contract Reference"),
            "fieldtype": "Data",
            "width": 140,
        },
        {
            "fieldname": "boq_header",
            "label": _("BOQ Header(s)"),
            "fieldtype": "Data",
            "width": 160,
        },
        {
            "fieldname": "contract_type",
            "label": _("Contract Type"),
            "fieldtype": "Data",
            "width": 160,
        },
        {
            "fieldname": "customer",
            "label": _("Customer"),
            "fieldtype": "Link",
            "options": "Customer",
            "width": 150,
        },
        {
            "fieldname": "currency",
            "label": _("Currency"),
            "fieldtype": "Link",
            "options": "Currency",
            "width": 80,
        },
        {
            "fieldname": "original_contract_value",
            "label": _("Original Contract Value"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 145,
        },
        {
            "fieldname": "revised_contract_value",
            "label": _("Revised Contract Value"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 145,
        },
        {
            "fieldname": "row_kind",
            "label": _("Certificate Scope"),
            "fieldtype": "Data",
            "width": 135,
        },
        {
            "fieldname": "sequence_no",
            "label": _("Seq"),
            "fieldtype": "Int",
            "width": 65,
        },
        {
            "fieldname": "certificate_name",
            "label": _("Certificate Doc"),
            "fieldtype": "Dynamic Link",
            "options": "certificate_type",
            "width": 165,
        },
        {
            "fieldname": "ipc_number",
            "label": _("IPC Number"),
            "fieldtype": "Data",
            "width": 120,
        },
        {
            "fieldname": "ipc_period_start",
            "label": _("Period Start"),
            "fieldtype": "Date",
            "width": 100,
        },
        {
            "fieldname": "ipc_period_end",
            "label": _("Period End"),
            "fieldtype": "Date",
            "width": 100,
        },
        {
            "fieldname": "cutoff_date",
            "label": _("Cutoff Date"),
            "fieldtype": "Date",
            "width": 100,
        },
        {
            "fieldname": "status",
            "label": _("Workflow Status"),
            "fieldtype": "Data",
            "width": 165,
        },
        {
            "fieldname": "invoicing_status",
            "label": _("Invoicing Status"),
            "fieldtype": "Data",
            "width": 155,
        },
        {
            "fieldname": "cum_accepted_measured_value",
            "label": _("Cum. Accepted Measured Value"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 165,
        },
        {
            "fieldname": "cum_system_calculated_gross",
            "label": _("Cum. System Calculated Gross"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 165,
        },
        {
            "fieldname": "cum_approved_gross",
            "label": _("Cum. Approved Gross"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 150,
        },
        {
            "fieldname": "pct_of_revised_contract",
            "label": _("% of Revised Contract"),
            "fieldtype": "Percent",
            "width": 135,
        },
        {
            "fieldname": "uncertified_wip_value",
            "label": _("Uncertified WIP Value"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 145,
        },
        {
            "fieldname": "override_variance_total",
            "label": _("Override Variance Total"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 150,
        },
        {
            "fieldname": "period_approved_gross",
            "label": _("Period Approved Gross"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 150,
        },
        {
            "fieldname": "period_advance_recovery",
            "label": _("Period Advance Recovery"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 150,
        },
        {
            "fieldname": "period_initial_retention",
            "label": _("Period Initial Retention"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 150,
        },
        {
            "fieldname": "period_final_retention",
            "label": _("Period Final Retention"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 145,
        },
        {
            "fieldname": "period_other_tax_summary",
            "label": _("Period Other / Tax Summary"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 160,
        },
        {
            "fieldname": "approved_net_payable",
            "label": _("Approved Net Payable"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 150,
        },
        {
            "fieldname": "remaining_advance_balance",
            "label": _("Remaining Advance Balance"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 160,
        },
        {
            "fieldname": "cumulative_initial_retention_held",
            "label": _("Cum. Initial Retention Held"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 165,
        },
        {
            "fieldname": "cumulative_final_retention_held",
            "label": _("Cum. Final Retention Held"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 160,
        },
        {
            "fieldname": "linked_sales_invoice",
            "label": _("Linked Sales Invoice"),
            "fieldtype": "Link",
            "options": "Sales Invoice",
            "width": 150,
        },
        {
            "fieldname": "invoice_posting_date",
            "label": _("Invoice Posting Date"),
            "fieldtype": "Date",
            "width": 120,
        },
        {
            "fieldname": "expected_invoice_grand_total",
            "label": _("Expected Invoice Total"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 150,
        },
        {
            "fieldname": "invoice_grand_total",
            "label": _("Invoice Total"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 140,
        },
        {
            "fieldname": "invoice_variance",
            "label": _("Invoice Variance"),
            "fieldtype": "Currency",
            "options": "currency",
            "width": 135,
        },
        {
            "fieldname": "ar_currency",
            "label": _("AR Currency"),
            "fieldtype": "Link",
            "options": "Currency",
            "width": 95,
        },
        {
            "fieldname": "ar_invoice_total",
            "label": _("Invoice Total (AR Currency)"),
            "fieldtype": "Currency",
            "options": "ar_currency",
            "width": 165,
        },
        {
            "fieldname": "paid_amount",
            "label": _("Paid Amount (AR Currency)"),
            "fieldtype": "Currency",
            "options": "ar_currency",
            "width": 160,
        },
        {
            "fieldname": "outstanding_amount",
            "label": _("ERPNext AR Outstanding (AR Currency)"),
            "fieldtype": "Currency",
            "options": "ar_currency",
            "width": 185,
        },
        {
            "fieldname": "ar_reconciliation_status",
            "label": _("AR Reconciliation Status"),
            "fieldtype": "Data",
            "width": 210,
        },
        {
            "fieldname": "reconciliation_notes",
            "label": _("Reconciliation Notes"),
            "fieldtype": "Data",
            "width": 260,
        },
    ]


def execute_ipc_register_report(filters=None):
    """Execute the read-only IPC Register & Contract Financial Status Script Report."""
    user = _enforce_authenticated_active_user()
    _enforce_report_reader(user)

    clean_filters = _normalize_filters(filters)
    scoped_company, scoped_project, has_scope_access = _resolve_scope_boundary(user, clean_filters)
    columns = get_ipc_register_columns()

    if not has_scope_access:
        return columns, [], None, None, _build_report_summary([])

    candidates = _collect_candidate_entries(user, clean_filters, scoped_company, scoped_project)

    req_contract_type = (clean_filters.get("contract_type") or "").strip() or None
    profile_cache: dict[str, object] = {}

    def _get_profile(prof_name: str | None):
        if not prof_name:
            return None
        if prof_name not in profile_cache:
            profile_cache[prof_name] = (
                frappe.get_doc("Contract Commercial Profile", prof_name)
                if frappe.db.exists("Contract Commercial Profile", prof_name)
                else None
            )
        return profile_cache[prof_name]

    authorized_entries: list[tuple[str, object, list, list[str], bool, object]] = []
    lock_keys: list[str] = []

    for source_type, doc, member_docs, headers, is_member_row in candidates:
        prof_name = (
            doc.get("lead_commercial_profile")
            if source_type == SOURCE_CONTRACT_CERTIFICATE
            else doc.get("commercial_profile")
        )
        profile = _get_profile(prof_name)
        contract_type = (profile.get("contract_type") if profile else "") or ""
        if req_contract_type and contract_type != req_contract_type:
            continue
        authorized_entries.append((source_type, doc, member_docs, headers, is_member_row, profile))
        if not is_member_row:
            lock_keys.append(f"{source_type}::{doc.name}")

    can_read_sales_invoices = frappe.has_permission("Sales Invoice", "read", user=user)
    can_read_sales_invoices = user == "Administrator" or can_read_sales_invoices
    orphan_locks_by_key: dict[str, list[str]] = {}
    if lock_keys and can_read_sales_invoices:
        active_lock_rows = frappe.get_all(
            "Sales Invoice",
            filters={"active_ipc_lock": ["in", sorted(set(lock_keys))], "docstatus": ["<", 2]},
            fields=["name", "active_ipc_lock"],
            ignore_permissions=True,
        )
        for lr in active_lock_rows or ():
            lkey = (lr.get("active_ipc_lock") or "").strip()
            lname = (lr.get("name") or "").strip()
            if (
                lkey
                and lname
                and (
                    user == "Administrator"
                    or frappe.has_permission("Sales Invoice", "read", doc=lname, user=user)
                )
            ):
                orphan_locks_by_key.setdefault(lkey, []).append(lname)

    si_cache: dict[str, tuple[dict | None, bool]] = {}
    rows: list[dict] = []

    for source_type, doc, member_docs, headers, is_member_row, profile in authorized_entries:
        si_name = (doc.get("linked_sales_invoice") or "").strip()
        if si_name and si_name not in si_cache:
            si_cache[si_name] = _fetch_sales_invoice_snapshot(si_name, user=user)
        si_row, si_denied = si_cache.get(si_name, (None, False)) if si_name else (None, False)
        lock_key = f"{source_type}::{doc.name}"

        rows.append(
            _build_register_row(
                source_type,
                doc,
                member_docs,
                headers,
                is_member_row,
                profile=profile,
                si_row=si_row,
                orphan_lock_invoices=orphan_locks_by_key.get(lock_key, []),
                si_permission_denied=si_denied,
            )
        )

    rows.sort(
        key=lambda r: (
            r.get("company") or "",
            r.get("project") or "",
            r.get("contract_reference") or "",
            cint(r.get("sequence_no")),
            0
            if r.get("certificate_type") == SOURCE_CONTRACT_CERTIFICATE
            else (2 if r.get("is_member_row") else 1),
            r.get("certificate_name") or "",
        )
    )

    report_summary = _build_report_summary(rows)
    return columns, rows, None, None, report_summary


def get_ipc_register_report_payload(filters=None) -> dict:
    """Return exact-Decimal-string JSON-ready payload for API / programmatic callers."""
    clean_filters = _normalize_filters(filters)
    columns, rows, _, _, report_summary = execute_ipc_register_report(clean_filters)

    numeric_fields = {col["fieldname"] for col in columns if col.get("fieldtype") in ("Currency", "Percent")}
    serialized_rows = []
    for row in rows:
        out_row = {}
        for k, v in row.items():
            if k in numeric_fields or isinstance(v, Decimal):
                out_row[k] = dec_str(v) if v is not None else None
            else:
                out_row[k] = v
        serialized_rows.append(out_row)

    serialized_summary = []
    for card in report_summary:
        out_card = dict(card)
        if out_card.get("datatype") == "Currency" and out_card.get("value") is not None:
            out_card["value"] = dec_str(out_card["value"])
        serialized_summary.append(out_card)

    return {
        "columns": columns,
        "rows": serialized_rows,
        "report_summary": serialized_summary,
        "row_count": len(serialized_rows),
        "mismatch_count": sum(cint(r.get("has_reconciliation_mismatch")) for r in rows),
    }
