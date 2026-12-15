"""Phase 2 Slice 2C Commercial Reconciliation Workbench Backend Service (Section 18 & D12).

Enforces:
- Whole-IPC fail-closed §15 authorization via caller session (``frappe.has_permission``).
- Exact ``Decimal`` KPIs, rate-band breakdowns, and Slice 2B immutable balance resolution
  (never reading mutable live policy records for approved historical certificates).
- Frozen ``IPC Measurement Snapshot`` drill-down with clickable ``Progress Measurement`` and
  ``BOQ Quantity Revision`` references plus private Owner Signed PDF metadata.
- Governed inline override reconciliation reusing authoritative server validators.
"""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import cint

from construction.services.feature_flags import is_enabled
from construction.services.ipc_engine import (
    FINANCIAL_COMPONENT_SPECS,
    ONE,
    ZERO,
    compute_ipc_invoice_bridge_totals,
    compute_period_movement,
    dec_str,
    invoice_base_tax_adjustment_amount,
    round_currency,
    to_decimal,
    value_quantity_from_bands,
)
from construction.services.ipc_print import UNAVAILABLE_BALANCE_DISPLAY, _resolve_print_policy_balances
from construction.services.ipc_service import (
    COMMERCIAL_APPROVER_ROLES,
    IPC_PREPARER_ROLES,
    _approved_chain,
    _assisted_deduction_context,
    _compute_finance_verification_hash,
    _contract_cert_transition_context,
    _contract_header_summaries_from_docs,
    _enforce_authenticated_active_user,
    _enforce_ipc_project_access,
    _enforce_standalone_ipc_not_contract_bound,
    _has_explicit_role,
    _ipc_transition_context,
    _is_assisted_deductions,
    _load_and_validate_contract_headers,
    _load_contract_policies_from_cert,
    _load_profile_and_policies,
    _lock_contract_certificate_chain,
    _lock_ipc_chain,
    _reconcile_ipc_items_from_overrides,
    _reconcile_summary_bridge_rows,
    _stamp_assisted_deduction_fields,
    _tolerance_policy_dict,
)

SOURCE_IPC_CALCULATION = "IPC Calculation"
SOURCE_CONTRACT_CERTIFICATE = "IPC Contract Certificate"
WORKBENCH_DOCTYPES = frozenset({SOURCE_IPC_CALCULATION, SOURCE_CONTRACT_CERTIFICATE})
EDITABLE_WORKBENCH_STATUSES = frozenset(
    {
        "Draft",
        "Returned",
        "Submitted for Certification",
        "Consultant Signed — Pending Commercial Approval",
        "Pending Reconciliation",
    }
)


def _deduction_map(raw):
    if isinstance(raw, dict):
        return raw
    return {
        str(row.get("rule_code")): row
        for row in (raw or ())
        if isinstance(row, dict) and row.get("rule_code")
    }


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


def _can_edit_workbench(doctype: str, doc, user: str) -> bool:
    if cint(doc.get("is_opening_baseline")) == 1:
        return False
    if doc.get("status") not in EDITABLE_WORKBENCH_STATUSES:
        return False
    if doctype == SOURCE_IPC_CALCULATION and (doc.get("contract_certificate") or "").strip():
        return False
    if user != "Administrator" and not _has_explicit_role(
        user, IPC_PREPARER_ROLES | COMMERCIAL_APPROVER_ROLES | frozenset({"System Manager"})
    ):
        return False
    return bool(frappe.has_permission(doctype, "write", doc=doc, user=user))


def _load_workbench_adjustments(doctype: str, docname: str, user: str) -> list[dict]:
    target_field = (
        "original_contract_certificate"
        if doctype == SOURCE_CONTRACT_CERTIFICATE
        else "original_ipc_calculation"
    )
    adj_names = frappe.get_all(
        "IPC Adjustment",
        filters={"source_certificate_type": doctype, target_field: docname},
        pluck="name",
        order_by="creation desc",
        ignore_permissions=True,
    )
    rows: list[dict] = []
    for adj_name in adj_names or ():
        adj = frappe.get_doc("IPC Adjustment", adj_name)
        if not frappe.has_permission("IPC Adjustment", "read", doc=adj, user=user):
            continue
        rows.append(
            {
                "name": adj.name,
                "adjustment_type": adj.adjustment_type,
                "financial_effect": adj.financial_effect,
                "status": adj.status,
                "gross_variance": dec_str(to_decimal(adj.get("gross_variance"))),
                "variance": dec_str(to_decimal(adj.get("variance"))),
                "reason": adj.get("reason") or "",
                "replacement_ipc_calculation": adj.get("replacement_ipc_calculation") or "",
                "replacement_contract_certificate": adj.get("replacement_contract_certificate") or "",
                "supporting_evidence": adj.get("supporting_evidence") or "",
                "supporting_evidence_hash": adj.get("supporting_evidence_hash") or "",
            }
        )
    return rows


def get_ipc_workbench_data(doctype: str, docname: str) -> dict:
    """Return full caller-authorized Commercial Reconciliation Workbench payload (Section 18)."""
    user = _enforce_authenticated_active_user()
    if doctype not in WORKBENCH_DOCTYPES:
        frappe.throw(
            _("Workbench supports 'IPC Calculation' or 'IPC Contract Certificate' only."),
            frappe.ValidationError,
        )
    if not frappe.db.exists(doctype, docname):
        frappe.throw(_("{0} '{1}' does not exist.").format(doctype, docname), frappe.DoesNotExistError)

    doc = frappe.get_doc(doctype, docname)
    if not frappe.has_permission(doctype, "read", doc=doc, user=user):
        frappe.throw(_("Not permitted to view IPC workbench data."), frappe.PermissionError)
    is_cert = doctype == SOURCE_CONTRACT_CERTIFICATE

    if is_cert:
        member_docs = []
        for m_row in doc.get("members") or ():
            m_doc = frappe.get_doc("IPC Calculation", m_row.ipc_calculation)
            if not frappe.has_permission("IPC Calculation", "read", doc=m_doc, user=user):
                frappe.throw(_("Not permitted to view IPC workbench data."), frappe.PermissionError)
            member_docs.append(m_doc)
        prof_name = doc.lead_commercial_profile
        header_names = [m.boq_header for m in member_docs] or [doc.lead_boq_header]
        cert_number = doc.certificate_number
    else:
        member_docs = [doc]
        prof_name = doc.commercial_profile
        header_names = [doc.boq_header]
        cert_number = doc.ipc_number

    profile = (
        frappe.get_doc("Contract Commercial Profile", prof_name)
        if prof_name and frappe.db.exists("Contract Commercial Profile", prof_name)
        else None
    )
    precision = cint(
        doc.get("rounding_precision_snapshot") or (profile.get("rounding_precision") if profile else 2) or 2
    )
    rounding_mode = (
        doc.get("rounding_mode_snapshot")
        or (profile.get("rounding_mode") if profile else "ROUND_HALF_UP")
        or "ROUND_HALF_UP"
    )

    contract_revised_value = ZERO
    for h_name in sorted({h for h in header_names if h}):
        h_vals = frappe.db.get_value(
            "BOQ Header",
            h_name,
            ["total_revised_value", "total_contract_value"],
            as_dict=True,
        )
        if h_vals:
            val = h_vals.get("total_revised_value")
            if val in (None, "") or to_decimal(val) == ZERO:
                val = h_vals.get("total_contract_value")
            contract_revised_value = round_currency(
                contract_revised_value + to_decimal(val),
                precision=precision,
                rounding_mode=rounding_mode,
            )

    adv_rem, init_held, final_held = _resolve_print_policy_balances(
        doc,
        is_contract_cert=is_cert,
        profile=profile,
        precision=precision,
        rounding_mode=rounding_mode,
    )

    items_payload: list[dict] = []
    snapshots_by_item: dict[str, list[dict]] = {}
    cum_measured_val = ZERO
    system_gross_total = ZERO
    owner_gross_total = ZERO
    approved_gross_total = ZERO
    total_wip_qty = ZERO
    total_wip_value = ZERO
    negative_line_count = 0

    for m_doc in member_docs:
        for row in m_doc.get("items") or ():
            rate_bands = _safe_json_load(row.get("rate_bands_snapshot"), [])
            factor = to_decimal(row.get("factor") or ONE)
            unit_price = to_decimal(row.get("applicable_rate"))
            measured_cum = to_decimal(row.get("accepted_measured_cum_qty"))
            cert_cum = to_decimal(row.get("current_certified_cum_qty"))
            wip_qty = to_decimal(row.get("uncertified_wip_qty"))
            period_qty = to_decimal(row.get("period_certified_qty"))
            period_app_val = to_decimal(row.get("period_approved_value"))
            var_qty = to_decimal(row.get("variance_qty"))
            var_val = to_decimal(row.get("variance_value"))

            measured_gross = (
                value_quantity_from_bands(
                    measured_cum,
                    rate_bands=rate_bands,
                    contract_unit_price=unit_price,
                    factor=factor,
                    precision=precision,
                    rounding_mode=rounding_mode,
                )["gross_value"]
                if measured_cum >= ZERO
                else round_currency(
                    measured_cum * unit_price * factor,
                    precision=precision,
                    rounding_mode=rounding_mode,
                )
            )
            cert_gross = to_decimal(row.get("gross_certified_value"))
            item_wip_val = round_currency(
                max(ZERO, measured_gross - cert_gross),
                precision=precision,
                rounding_mode=rounding_mode,
            )
            cum_measured_val = round_currency(
                cum_measured_val + measured_gross, precision=precision, rounding_mode=rounding_mode
            )
            system_gross_total = round_currency(
                system_gross_total + to_decimal(row.get("system_calculated_value")),
                precision=precision,
                rounding_mode=rounding_mode,
            )
            owner_gross_total = round_currency(
                owner_gross_total + to_decimal(row.get("owner_certified_value")),
                precision=precision,
                rounding_mode=rounding_mode,
            )
            approved_gross_total = round_currency(
                approved_gross_total + to_decimal(row.get("approved_value")),
                precision=precision,
                rounding_mode=rounding_mode,
            )
            total_wip_qty = total_wip_qty + wip_qty
            total_wip_value = round_currency(
                total_wip_value + item_wip_val, precision=precision, rounding_mode=rounding_mode
            )

            neg_cls = (row.get("negative_classification") or "None").strip() or "None"
            is_negative_line = bool(period_qty < ZERO or period_app_val < ZERO or neg_cls != "None")
            if is_negative_line:
                negative_line_count += 1

            items_payload.append(
                {
                    "boq_item": row.boq_item,
                    "boq_header": m_doc.boq_header,
                    "member_ipc_calculation": m_doc.name,
                    "boq_structure": row.get("boq_structure") or "",
                    "uom": row.get("uom") or "",
                    "wbs_path_summary": row.get("planning_location_split_summary") or "",
                    "original_qty": dec_str(to_decimal(row.get("original_qty"))),
                    "contractual_total_qty": dec_str(to_decimal(row.get("contractual_total_qty"))),
                    "tolerance_reference_qty": dec_str(to_decimal(row.get("tolerance_reference_qty"))),
                    "tolerance_floor_qty": dec_str(to_decimal(row.get("tolerance_floor_qty"))),
                    "tolerance_ceiling_qty": dec_str(to_decimal(row.get("tolerance_ceiling_qty"))),
                    "accepted_measured_cum_qty": dec_str(measured_cum),
                    "prior_certified_cum_qty": dec_str(to_decimal(row.get("prior_certified_cum_qty"))),
                    "submitted_cum_qty": dec_str(to_decimal(row.get("submitted_cum_qty"))),
                    "current_certified_cum_qty": dec_str(cert_cum),
                    "system_calculated_qty": dec_str(to_decimal(row.get("system_calculated_qty"))),
                    "owner_certified_qty": dec_str(to_decimal(row.get("owner_certified_qty"))),
                    "approved_qty": dec_str(to_decimal(row.get("approved_qty"))),
                    "variance_owner_system_qty": dec_str(to_decimal(row.get("variance_owner_system_qty"))),
                    "variance_approved_system_qty": dec_str(
                        to_decimal(row.get("variance_approved_system_qty"))
                    ),
                    "period_certified_qty": dec_str(period_qty),
                    "uncertified_wip_qty": dec_str(wip_qty),
                    "uncertified_wip_value": dec_str(item_wip_val),
                    "within_tolerance_certifiable_qty": dec_str(
                        to_decimal(row.get("within_tolerance_certifiable_qty"))
                    ),
                    "beyond_tolerance_exposure_qty": dec_str(
                        to_decimal(row.get("beyond_tolerance_exposure_qty"))
                    ),
                    "vo_attention_required": cint(row.get("vo_attention_required")),
                    "vo_attention_status": row.get("vo_attention_status") or "None",
                    "applicable_rate": dec_str(unit_price),
                    "rate_basis_snapshot": row.get("rate_basis_snapshot") or "",
                    "rate_bands": rate_bands,
                    "gross_certified_value": dec_str(cert_gross),
                    "progress_retention_pct": dec_str(to_decimal(row.get("progress_retention_pct"))),
                    "deduction_value": dec_str(to_decimal(row.get("deduction_value"))),
                    "system_calculated_value": dec_str(to_decimal(row.get("system_calculated_value"))),
                    "owner_certified_value": dec_str(to_decimal(row.get("owner_certified_value"))),
                    "approved_value": dec_str(to_decimal(row.get("approved_value"))),
                    "period_approved_value": dec_str(period_app_val),
                    "variance_qty": dec_str(var_qty),
                    "variance_value": dec_str(var_val),
                    "override_reason_code": row.get("override_reason_code") or "",
                    "override_reason": row.get("override_reason") or "",
                    "committee_cap_qty": (
                        dec_str(to_decimal(row.get("committee_cap_qty")))
                        if row.get("committee_cap_qty") not in (None, "")
                        else None
                    ),
                    "committee_cap_applied": cint(row.get("committee_cap_applied")),
                    "negative_classification": neg_cls,
                    "measurement_book_no": row.get("measurement_book_no") or "",
                    "measurement_page": row.get("measurement_page") or "",
                    "owner_note_no": row.get("owner_note_no") or "",
                    "has_variance": bool(var_qty != ZERO or var_val != ZERO),
                    "has_wip": bool(wip_qty > ZERO),
                    "is_vo_attention": bool(cint(row.get("vo_attention_required"))),
                    "is_negative_line": is_negative_line,
                }
            )

        for snap in m_doc.get("measurement_snapshots") or ():
            pm_ids = _safe_json_load(snap.get("progress_measurement_ids"), [])
            line_ids = _safe_json_load(snap.get("measurement_line_ids"), [])
            m_dates = _safe_json_load(snap.get("measurement_dates"), [])
            qs_dates = _safe_json_load(snap.get("qs_acceptance_dates"), [])
            rev_ids = _safe_json_load(snap.get("revision_ids"), [])
            snapshots_by_item.setdefault(snap.boq_item, []).append(
                {
                    "boq_header": m_doc.boq_header,
                    "node_type": snap.get("node_type") or "BOQ Item",
                    "boq_item_stage": snap.get("boq_item_stage") or "",
                    "execution_breakdown_node_id": snap.get("execution_breakdown_node_id") or "",
                    "location_ref": snap.get("location_ref") or "",
                    "project_location": snap.get("project_location") or "",
                    "location_code_snapshot": snap.get("location_code_snapshot") or "",
                    "location_title_snapshot": snap.get("location_title_snapshot") or "",
                    "location_title_ar_snapshot": snap.get("location_title_ar_snapshot") or "",
                    "location_villa_no_snapshot": snap.get("location_villa_no_snapshot") or "",
                    "policy_version_snapshot": cint(snap.get("policy_version_snapshot")),
                    "measurement_mode_snapshot": snap.get("measurement_mode_snapshot") or "",
                    "unit_effective_planned_qty": dec_str(to_decimal(snap.get("unit_effective_planned_qty"))),
                    "wbs_path_snapshot": snap.get("wbs_path_snapshot") or "",
                    "stage_plan_status_snapshot": snap.get("stage_plan_status_snapshot") or "",
                    "planned_qty": dec_str(to_decimal(snap.get("planned_qty"))),
                    "cum_accepted_qty": dec_str(to_decimal(snap.get("cum_accepted_qty"))),
                    "opening_balance_qty": dec_str(to_decimal(snap.get("opening_balance_qty"))),
                    "late_accepted_qty": dec_str(to_decimal(snap.get("late_accepted_qty"))),
                    "percent_complete": dec_str(to_decimal(snap.get("percent_complete"))),
                    "percent_retention": dec_str(to_decimal(snap.get("percent_retention"))),
                    "node_net_value_b": dec_str(to_decimal(snap.get("node_net_value_b"))),
                    "cutoff_date": str(snap.get("cutoff_date") or ""),
                    "rate_band_version": snap.get("rate_band_version") or "",
                    "progress_measurement_ids": pm_ids,
                    "measurement_line_ids": line_ids,
                    "measurement_dates": m_dates,
                    "qs_acceptance_dates": qs_dates,
                    "revision_ids": rev_ids,
                }
            )

    summary_rows: list[dict] = []
    for sr in doc.get("financial_summary") or ():
        summary_rows.append(
            {
                "component_type": sr.component_type,
                "direction": sr.direction,
                "system_calculated_amount": dec_str(to_decimal(sr.get("system_calculated_amount"))),
                "owner_certified_amount": dec_str(to_decimal(sr.get("owner_certified_amount"))),
                "approved_amount": dec_str(to_decimal(sr.get("approved_amount"))),
                "variance_amount": dec_str(to_decimal(sr.get("variance_amount"))),
                "variance_reason_code": sr.get("variance_reason_code") or "",
                "variance_reason": sr.get("variance_reason") or "",
                "approval_status": sr.get("approval_status") or "",
                "cumulative_previous_amount": dec_str(to_decimal(sr.get("cumulative_previous_amount"))),
                "cumulative_current_amount": dec_str(to_decimal(sr.get("cumulative_current_amount"))),
            }
        )

    bridge_totals = compute_ipc_invoice_bridge_totals(
        doc.get("financial_summary") or (),
        precision=precision,
        rounding_mode=rounding_mode,
        d03_invoice_base_amount=invoice_base_tax_adjustment_amount(doc),
    )
    deduction_lines = []
    for line in doc.get("deduction_lines") or ():
        deduction_lines.append(
            {
                "rule_code": line.get("rule_code"),
                "sequence": cint(line.get("sequence")),
                "deduction_type": line.get("deduction_type") or "",
                "summary_bucket": line.get("summary_bucket") or "",
                "calculation_method": line.get("calculation_method") or "",
                "trigger_cadence": line.get("trigger_cadence") or "",
                "formula_mode": line.get("formula_mode") or "",
                "base_reference": line.get("base_reference") or "",
                "basis_amount_used": dec_str(to_decimal(line.get("basis_amount_used"))),
                "applied_rate_or_fixed": line.get("applied_rate_or_fixed") or "",
                "prior_approved_cum_amount": dec_str(to_decimal(line.get("prior_approved_cum_amount"))),
                "system_cum_amount": dec_str(to_decimal(line.get("system_cum_amount"))),
                "owner_cum_amount": dec_str(to_decimal(line.get("owner_cum_amount"))),
                "approved_cum_amount": dec_str(to_decimal(line.get("approved_cum_amount"))),
                "period_system_amount": dec_str(to_decimal(line.get("period_system_amount"))),
                "period_owner_amount": dec_str(to_decimal(line.get("period_owner_amount"))),
                "period_approved_amount": dec_str(to_decimal(line.get("period_approved_amount"))),
                "variance_amount": dec_str(to_decimal(line.get("variance_amount"))),
                "variance_reason_code": line.get("variance_reason_code") or "",
                "variance_reason": line.get("variance_reason") or "",
                "supporting_evidence": line.get("supporting_evidence") or "",
                "occurrence_key": line.get("occurrence_key") or "",
                "occurrence_state": line.get("occurrence_state") or "",
                "triggered": cint(line.get("triggered")),
                "trigger_reason": line.get("trigger_reason") or "",
                "override_policy": line.get("override_policy") or "",
                "audit_json": line.get("audit_json") or "",
            }
        )
    deduction_rules = []
    for rule in (profile.get("deduction_rules") if profile else ()) or ():
        plain = rule.as_dict() if callable(getattr(rule, "as_dict", None)) else dict(rule)
        deduction_rules.append(
            {
                "rule_code": plain.get("rule_code"),
                "sequence": cint(plain.get("sequence")),
                "deduction_type": plain.get("deduction_type") or "",
                "summary_bucket": plain.get("summary_bucket") or "",
                "calculation_method": plain.get("calculation_method") or "",
                "trigger_cadence": plain.get("trigger_cadence") or "",
                "formula_mode": plain.get("formula_mode") or "",
                "base_reference": plain.get("base_reference") or "",
                "rate_pct": dec_str(to_decimal(plain.get("rate_pct")))
                if plain.get("rate_pct") not in (None, "")
                else "",
                "fixed_amount": dec_str(to_decimal(plain.get("fixed_amount")))
                if plain.get("fixed_amount") not in (None, "")
                else "",
                "override_policy": plain.get("override_policy") or "",
                "affects_taxable_base": cint(plain.get("affects_taxable_base")),
                "effective_from": str(plain.get("effective_from") or ""),
                "effective_to": str(plain.get("effective_to") or ""),
            }
        )
    approved_net = to_decimal(doc.get("approved_net_payable"))
    neg_inv_enabled = cint(profile.get("negative_ipc_invoicing_enabled")) if profile else 0
    is_neg_net = approved_net < ZERO or bridge_totals["expected_invoice_grand_total"] < ZERO
    adjustments = _load_workbench_adjustments(doctype, doc.name, user)

    owner_doc_url = doc.get("owner_ipc_document") or ""
    kpis = {
        "currency": doc.get("currency") or "EGP",
        "rounding_precision": precision,
        "contract_revised_value": dec_str(contract_revised_value),
        "cumulative_accepted_measured_value": dec_str(cum_measured_val),
        "system_calculated_gross": dec_str(system_gross_total),
        "owner_certified_gross": dec_str(owner_gross_total),
        "approved_gross": dec_str(to_decimal(doc.get("cumulative_net_certified_work"))),
        "gross_override_variance": dec_str(
            round_currency(
                approved_gross_total - system_gross_total, precision=precision, rounding_mode=rounding_mode
            )
        ),
        "period_net_certified_work": dec_str(to_decimal(doc.get("period_net_certified_work"))),
        "system_calculated_net_payable": dec_str(to_decimal(doc.get("system_calculated_net_payable"))),
        "owner_certified_net_payable": dec_str(to_decimal(doc.get("owner_certified_net_payable"))),
        "approved_net_payable": dec_str(approved_net),
        "net_override_amount": dec_str(to_decimal(doc.get("net_override_amount"))),
        "expected_invoice_grand_total": dec_str(bridge_totals["expected_invoice_grand_total"]),
        "total_uncertified_wip_qty": dec_str(total_wip_qty),
        "total_uncertified_wip_value": dec_str(total_wip_value),
        "remaining_advance_balance": dec_str(adv_rem) if adv_rem is not None else UNAVAILABLE_BALANCE_DISPLAY,
        "remaining_advance_balance_available": adv_rem is not None,
        "initial_retention_held": dec_str(init_held)
        if init_held is not None
        else UNAVAILABLE_BALANCE_DISPLAY,
        "initial_retention_held_available": init_held is not None,
        "final_retention_held": dec_str(final_held)
        if final_held is not None
        else UNAVAILABLE_BALANCE_DISPLAY,
        "final_retention_held_available": final_held is not None,
    }

    return {
        "header": {
            "doctype": doctype,
            "name": doc.name,
            "certificate_number": cert_number,
            "project": doc.get("project") or "",
            "boq_header": doc.get("lead_boq_header") if is_cert else (doc.get("boq_header") or ""),
            "company": doc.get("company") or "",
            "customer": doc.get("customer") or "",
            "currency": doc.get("currency") or "EGP",
            "status": doc.get("status") or "",
            "invoicing_status": doc.get("invoicing_status") or "",
            "is_opening_baseline": cint(doc.get("is_opening_baseline")),
            "ipc_period_start": str(doc.get("ipc_period_start") or ""),
            "ipc_period_end": str(doc.get("ipc_period_end") or ""),
            "linked_sales_invoice": doc.get("linked_sales_invoice") or "",
            "supersedes": (doc.get("supersedes_certificate") if is_cert else doc.get("supersedes_ipc")) or "",
            "superseded_by": (
                doc.get("superseded_by_certificate") if is_cert else doc.get("superseded_by_ipc")
            )
            or "",
            "owner_ipc_reference": doc.get("owner_ipc_reference") or "",
            "owner_ipc_document": owner_doc_url,
            "owner_ipc_document_hash": doc.get("owner_ipc_document_hash") or "",
            "certification_basis": doc.get("certification_basis") or "",
            "external_certifier_name": doc.get("external_certifier_name") or "",
            "external_certifier_role": doc.get("external_certifier_role") or "",
            "external_certification_channel": doc.get("external_certification_channel") or "",
            "finance_verified_by": doc.get("finance_verified_by") or "",
            "finance_verified_on": str(doc.get("finance_verified_on") or ""),
            "finance_verification_hash": doc.get("finance_verification_hash") or "",
            "approved_snapshot_sha256": doc.get("approved_snapshot_sha256") or "",
            "can_edit_overrides": _can_edit_workbench(doctype, doc, user),
            "can_edit_deductions": _can_edit_workbench(doctype, doc, user)
            and bool(profile and (profile.get("deduction_rules") or ())),
            "deduction_calculation_mode": doc.get("deduction_calculation_mode_snapshot") or "",
        },
        "kpis": kpis,
        "items": items_payload,
        "financial_summary": summary_rows,
        "deduction_lines": deduction_lines,
        "deduction_rules": deduction_rules,
        "deduction_mode": doc.get("deduction_calculation_mode_snapshot") or "Manual Verified Summary",
        "deduction_schedule_hash": doc.get("deduction_schedule_hash") or "",
        "taxable_base_period_snapshot": doc.get("taxable_base_period_snapshot") or "",
        "taxable_base_period_effective_snapshot": doc.get("taxable_base_period_effective_snapshot") or "",
        "negative_supply": {
            "route": doc.get("negative_supply_route") or "None",
            "carry": doc.get("negative_supply_carry") or "",
            "applied_amount": doc.get("negative_supply_carry_amount_snapshot") or "0",
            "pending_amount": doc.get("negative_supply_base_snapshot") or "0",
        },
        "snapshots_by_item": snapshots_by_item,
        "adjustments": adjustments,
        "d12_summary": {
            "negative_line_count": negative_line_count,
            "is_negative_net": is_neg_net,
            "is_zero_net": approved_net == ZERO and not bridge_totals["requires_sales_invoice"],
            "requires_sales_invoice": bridge_totals["requires_sales_invoice"],
            "negative_ipc_invoicing_enabled": neg_inv_enabled,
            "fd06_invoicing_blocked": bool(is_neg_net and neg_inv_enabled != 1),
            "fd06_block_message": (
                _(
                    "FD-06 gate: Negative IPC invoicing is locked (negative_ipc_invoicing_enabled = 0) until Finance confirms Credit Note / ETA rules."
                )
                if is_neg_net and neg_inv_enabled != 1
                else ""
            ),
            "qs_reconciled_by": doc.get("qs_reconciled_by") or "",
            "commercial_approver": doc.get("commercial_approver") or "",
            "finance_verified_by": doc.get("finance_verified_by") or "",
            "adjustments_count": len(adjustments),
        },
    }


def _sync_workbench_d12_state(target_doc, computed_net) -> None:
    """Invalidate stale D12 negative-reconciliation stamps on edit and keep status accurate."""
    if target_doc.status == "Pending Reconciliation":
        target_doc.qs_reconciled_by = None
        target_doc.qs_reconciled_on = None
        target_doc.finance_verified_by = None
        target_doc.finance_verified_on = None
        target_doc.finance_verification_hash = None
        target_doc.commercial_approver = None
        target_doc.commercial_approval_time = None
        if computed_net >= ZERO and (target_doc.get("consultant_recorded_by") or "").strip():
            target_doc.status = "Consultant Signed — Pending Commercial Approval"
    elif target_doc.status == "Consultant Signed — Pending Commercial Approval" and computed_net < ZERO:
        target_doc.status = "Pending Reconciliation"


def save_ipc_workbench_overrides(
    *,
    doctype: str,
    docname: str,
    item_overrides: list[dict] | dict | None = None,
    summary_overrides: list[dict] | None = None,
    net_override_reason_code: str | None = None,
    net_override_reason: str | None = None,
    deduction_inputs: list[dict] | dict | None = None,
    deduction_overrides: list[dict] | dict | None = None,
    enforced_exceptions: list[str] | None = None,
    vat_segments: list[dict] | None = None,
) -> dict:
    """Persist inline Workbench overrides on editable non-terminal IPCs via authoritative reconciliation."""
    user = _enforce_authenticated_active_user()
    if not is_enabled("enable_ipc_certification"):
        frappe.throw(
            _("Enable IPC Certification in Construction Settings before editing Workbench overrides."),
            frappe.ValidationError,
        )
    if enforced_exceptions:
        frappe.throw(
            _(
                "Policy Enforced exceptions must be recorded on the profile with distinct "
                "Commercial and Finance attestations; the Workbench cannot supply them."
            ),
            frappe.ValidationError,
        )
    if doctype not in WORKBENCH_DOCTYPES:
        frappe.throw(
            _("Workbench supports 'IPC Calculation' or 'IPC Contract Certificate' only."),
            frappe.ValidationError,
        )
    if not frappe.db.exists(doctype, docname):
        frappe.throw(_("{0} '{1}' does not exist.").format(doctype, docname), frappe.DoesNotExistError)

    doc = frappe.get_doc(doctype, docname)
    frappe.has_permission(doctype, "write", doc=doc, user=user, throw=True)
    if not _can_edit_workbench(doctype, doc, user):
        frappe.throw(
            _("Workbench overrides can only be saved on editable non-opening certificates before approval."),
            frappe.ValidationError,
        )

    if doctype == SOURCE_IPC_CALCULATION:
        _enforce_standalone_ipc_not_contract_bound(doc, "save_ipc_workbench_overrides")
        _enforce_ipc_project_access(user, doc.project, doc.boq_header)
        _lock_ipc_chain(doc.boq_header)
        doc = frappe.get_doc(SOURCE_IPC_CALCULATION, docname)
        profile, tol_policy, adv_policy, _init_ret, _final_ret = _load_profile_and_policies(doc.boq_header)
        precision = cint(doc.rounding_precision_snapshot or profile.rounding_precision or 2)
        rounding_mode = doc.rounding_mode_snapshot or profile.rounding_mode or "ROUND_HALF_UP"
        deduction_mode = doc.deduction_mode_snapshot or profile.deduction_mode or "none"
        tol_cfg = _tolerance_policy_dict(tol_policy)
        item_list = item_overrides if isinstance(item_overrides, list) else []

        rec = _reconcile_ipc_items_from_overrides(
            doc,
            item_overrides=item_list,
            tol_cfg=tol_cfg,
            precision=precision,
            rounding_mode=rounding_mode,
            deduction_mode=deduction_mode,
        )
        if _is_assisted_deductions(profile):
            if summary_overrides:
                frappe.throw(
                    _("Assisted certificates record rule-level overrides, not summary overrides."),
                    frappe.ValidationError,
                )
            base_rows = [
                row.as_dict() if callable(getattr(row, "as_dict", None)) else dict(row)
                for row in (doc.financial_summary or ())
            ]
            for brow in base_rows:
                if brow.get("component_type") == "Gross Certified Work (Original)":
                    brow["system_calculated_amount"] = dec_str(rec["orig_period_gross"])
                elif brow.get("component_type") == "Gross Certified Work (Variations)":
                    brow["system_calculated_amount"] = dec_str(rec["var_period_gross"])
                elif brow.get("component_type") == "Gross Certified Value (Total)":
                    brow["system_calculated_amount"] = dec_str(
                        round_currency(rec["orig_period_gross"] + rec["var_period_gross"])
                    )
            prev_doc = (
                frappe.get_doc("IPC Calculation", doc.previous_approved_ipc)
                if doc.previous_approved_ipc
                else None
            )
            prior_cum_net = to_decimal(doc.prior_cumulative_net_certified_work)
            ctx = _assisted_deduction_context(
                profile=profile,
                prev_doc=prev_doc,
                base_rows=base_rows,
                period_start=doc.ipc_period_start,
                period_end=doc.cutoff_date or doc.ipc_period_end,
                sequence_no=cint(doc.sequence_no),
                cum_work_total=rec["cum_net_after"],
                period_work_total=round_currency(rec["cum_net_after"] - prior_cum_net),
                prior_cum_work_total=prior_cum_net,
                boq_headers=[doc.boq_header],
                manual_inputs=_deduction_map(deduction_inputs),
                overrides=_deduction_map(deduction_overrides),
                vat_segments=vat_segments,
                precision=precision,
                rounding_mode=rounding_mode,
                document_name=doc.name,
            )
            with _ipc_transition_context(doc.name):
                doc.cumulative_gross_before_deductions = dec_str(rec["cum_gross_before"])
                doc.cumulative_progress_deductions = dec_str(rec["cum_progress_ded"])
                doc.cumulative_net_certified_work = dec_str(rec["cum_net_after"])
                doc.period_net_certified_work = dec_str(round_currency(rec["cum_net_after"] - prior_cum_net))
                doc.owner_certified_net_payable = dec_str(ctx["net_period"])
                doc.approved_net_payable = dec_str(ctx["net_period"])
                doc.cumulative_current_net_payable = dec_str(ctx["net_cum"])
                doc.net_override_amount = "0"
                doc.set("financial_summary", ctx["rows"])
                _stamp_assisted_deduction_fields(doc, ctx)
                _sync_workbench_d12_state(doc, ctx["net_period"])
                if (doc.finance_verification_hash or "").strip() and _compute_finance_verification_hash(
                    doc
                ) != doc.finance_verification_hash:
                    doc.finance_verified_by = None
                    doc.finance_verified_on = None
                    doc.finance_verification_hash = None
                doc.save()
            return get_ipc_workbench_data(SOURCE_IPC_CALCULATION, docname)

        adv_rem_before = to_decimal(adv_policy.remaining_advance_balance) if adv_policy else None
        bridge_res = _reconcile_summary_bridge_rows(
            doc.financial_summary,
            orig_period_gross=rec["orig_period_gross"],
            var_period_gross=rec["var_period_gross"],
            summary_overrides=summary_overrides,
            prices_include_vat=bool(cint(doc.prices_include_vat_snapshot)),
            vat_withholding_applies=bool(cint(doc.vat_withholding_applies_snapshot)),
            advance_remaining_before=adv_rem_before,
            prior_cum_net_payable=to_decimal(doc.cumulative_prior_net_payable),
            system_net_payable=to_decimal(doc.system_calculated_net_payable),
            net_override_reason_code=net_override_reason_code,
            net_override_reason=net_override_reason,
            doc_net_override_reason_code=doc.net_override_reason_code,
            doc_net_override_reason=doc.net_override_reason,
            has_item_reasons=rec["has_item_reasons"],
            precision=precision,
            rounding_mode=rounding_mode,
        )
        period_net_work = round_currency(
            rec["cum_net_after"] - to_decimal(doc.prior_cumulative_net_certified_work),
            precision=precision,
            rounding_mode=rounding_mode,
        )
        computed_net = bridge_res["computed_net"]
        with _ipc_transition_context(doc.name):
            doc.cumulative_gross_before_deductions = dec_str(rec["cum_gross_before"])
            doc.cumulative_progress_deductions = dec_str(rec["cum_progress_ded"])
            doc.cumulative_net_certified_work = dec_str(rec["cum_net_after"])
            doc.period_net_certified_work = dec_str(period_net_work)
            doc.owner_certified_net_payable = dec_str(bridge_res["owner_net"])
            doc.approved_net_payable = dec_str(computed_net)
            doc.cumulative_current_net_payable = dec_str(bridge_res["curr_cum_net_payable"])
            doc.net_override_amount = dec_str(bridge_res["net_override_amt"])
            if net_override_reason_code is not None:
                doc.net_override_reason_code = net_override_reason_code
            if net_override_reason is not None:
                doc.net_override_reason = net_override_reason
            doc.set("financial_summary", bridge_res["final_summary_rows"])
            _sync_workbench_d12_state(doc, computed_net)
            if (doc.finance_verification_hash or "").strip() and _compute_finance_verification_hash(
                doc
            ) != doc.finance_verification_hash:
                doc.finance_verified_by = None
                doc.finance_verified_on = None
                doc.finance_verification_hash = None
            doc.save()
        return get_ipc_workbench_data(SOURCE_IPC_CALCULATION, docname)

    member_headers = [m.boq_header for m in (doc.members or ())]
    ctx = _load_and_validate_contract_headers(
        member_headers,
        user=user,
        allowed_roles=IPC_PREPARER_ROLES | COMMERCIAL_APPROVER_ROLES | frozenset({"System Manager"}),
        lead_boq_header=doc.lead_boq_header,
        contract_reference=doc.contract_reference,
    )
    _lock_contract_certificate_chain(doc.project, doc.contract_reference, member_headers)
    cert_doc = frappe.get_doc(SOURCE_CONTRACT_CERTIFICATE, docname)
    precision = cint(cert_doc.rounding_precision_snapshot or 2)
    rounding_mode = cert_doc.rounding_mode_snapshot or "ROUND_HALF_UP"
    ov_by_hdr = item_overrides if isinstance(item_overrides, dict) else {}

    member_docs = []
    orig_period_sum = ZERO
    var_period_sum = ZERO
    has_any_item_reason = False

    for m_row in cert_doc.members or ():
        m_doc = frappe.get_doc("IPC Calculation", m_row.ipc_calculation)
        profile, tol_policy, _adv, _init, _final = ctx["profiles"][m_doc.boq_header]
        rec = _reconcile_ipc_items_from_overrides(
            m_doc,
            item_overrides=ov_by_hdr.get(m_doc.boq_header) or [],
            tol_cfg=_tolerance_policy_dict(tol_policy),
            precision=precision,
            rounding_mode=rounding_mode,
            deduction_mode=profile.deduction_mode or "none",
        )
        m_period_net = compute_period_movement(
            rec["cum_net_after"],
            to_decimal(m_doc.prior_cumulative_net_certified_work),
            precision=precision,
            rounding_mode=rounding_mode,
        )
        with _ipc_transition_context(m_doc.name):
            m_doc.cumulative_gross_before_deductions = dec_str(rec["cum_gross_before"])
            m_doc.cumulative_progress_deductions = dec_str(rec["cum_progress_ded"])
            m_doc.cumulative_net_certified_work = dec_str(rec["cum_net_after"])
            m_doc.period_net_certified_work = dec_str(m_period_net)
            m_doc.save()
        member_docs.append(m_doc)
        orig_period_sum = round_currency(
            orig_period_sum + rec["orig_period_gross"], precision=precision, rounding_mode=rounding_mode
        )
        var_period_sum = round_currency(
            var_period_sum + rec["var_period_gross"], precision=precision, rounding_mode=rounding_mode
        )
        has_any_item_reason = has_any_item_reason or rec["has_item_reasons"]

    adv_pol, _init_ret, _final_ret = _load_contract_policies_from_cert(cert_doc)
    adv_rem_before = to_decimal(adv_pol.remaining_advance_balance) if adv_pol else None
    lead_profile = ctx["profiles"][doc.lead_boq_header][0]
    member_cum_net = ZERO
    member_prior_net = ZERO
    base_rows = []
    if _is_assisted_deductions(lead_profile):
        if summary_overrides:
            frappe.throw(
                _("Assisted contract certificates record rule-level overrides, not summary overrides."),
                frappe.ValidationError,
            )
        for m_doc in member_docs:
            member_cum_net = round_currency(member_cum_net + to_decimal(m_doc.cumulative_net_certified_work))
            member_prior_net = round_currency(
                member_prior_net + to_decimal(m_doc.prior_cumulative_net_certified_work)
            )
        for comp, direction in FINANCIAL_COMPONENT_SPECS:
            prior_cum = ZERO
            for row in cert_doc.financial_summary or ():
                if row.component_type == comp:
                    prior_cum = to_decimal(row.cumulative_previous_amount)
                    break
            if comp == "Gross Certified Work (Original)":
                amt = orig_period_sum
            elif comp == "Gross Certified Work (Variations)":
                amt = var_period_sum
            elif comp == "Gross Certified Value (Total)":
                amt = round_currency(orig_period_sum + var_period_sum)
            else:
                amt = ZERO
            base_rows.append(
                {
                    "component_type": comp,
                    "direction": direction,
                    "system_calculated_amount": dec_str(amt),
                    "owner_certified_amount": dec_str(amt),
                    "approved_amount": dec_str(amt),
                    "variance_amount": "0",
                    "approval_status": "Pending",
                    "cumulative_previous_amount": dec_str(prior_cum),
                    "cumulative_current_amount": dec_str(round_currency(prior_cum + amt)),
                }
            )
        chain = _approved_chain(lead_profile)
        prev_doc = next(
            (c for c in reversed(chain) if c.name != cert_doc.name and c.get("members") is not None),
            None,
        )
        assisted_ctx = _assisted_deduction_context(
            profile=lead_profile,
            prev_doc=prev_doc,
            base_rows=base_rows,
            period_start=cert_doc.ipc_period_start,
            period_end=cert_doc.cutoff_date or cert_doc.ipc_period_end,
            sequence_no=cint(cert_doc.sequence_no),
            cum_work_total=member_cum_net,
            period_work_total=round_currency(member_cum_net - member_prior_net),
            prior_cum_work_total=member_prior_net,
            boq_headers=member_headers,
            manual_inputs=_deduction_map(deduction_inputs),
            overrides=_deduction_map(deduction_overrides),
            vat_segments=vat_segments,
            precision=precision,
            rounding_mode=rounding_mode,
            document_name=cert_doc.name,
        )
        member_gross_before = ZERO
        member_progress_ded = ZERO
        for m_doc in member_docs:
            member_gross_before = round_currency(
                member_gross_before + to_decimal(getattr(m_doc, "cumulative_gross_before_deductions", 0))
            )
            member_progress_ded = round_currency(
                member_progress_ded + to_decimal(getattr(m_doc, "cumulative_progress_deductions", 0))
            )
        with _contract_cert_transition_context(cert_doc.name):
            cert_doc.cumulative_gross_before_deductions = dec_str(member_gross_before)
            cert_doc.cumulative_progress_deductions = dec_str(member_progress_ded)
            cert_doc.cumulative_net_certified_work = dec_str(member_cum_net)
            cert_doc.prior_cumulative_net_certified_work = dec_str(member_prior_net)
            cert_doc.period_net_certified_work = dec_str(round_currency(member_cum_net - member_prior_net))
            cert_doc.system_calculated_net_payable = dec_str(assisted_ctx["net_period"])
            cert_doc.submitted_net_payable = dec_str(assisted_ctx["net_period"])
            cert_doc.owner_certified_net_payable = dec_str(assisted_ctx["net_period"])
            cert_doc.approved_net_payable = dec_str(assisted_ctx["net_period"])
            cert_doc.cumulative_current_net_payable = dec_str(assisted_ctx["net_cum"])
            cert_doc.net_override_amount = "0"
            cert_doc.set("financial_summary", assisted_ctx["rows"])
            _stamp_assisted_deduction_fields(cert_doc, assisted_ctx)
            _sync_workbench_d12_state(cert_doc, assisted_ctx["net_period"])
            if (cert_doc.finance_verification_hash or "").strip() and _compute_finance_verification_hash(
                cert_doc, is_contract_cert=True
            ) != cert_doc.finance_verification_hash:
                cert_doc.finance_verified_by = None
                cert_doc.finance_verified_on = None
                cert_doc.finance_verification_hash = None
            cert_doc.save()
        return get_ipc_workbench_data(SOURCE_CONTRACT_CERTIFICATE, docname)

    bridge_res = _reconcile_summary_bridge_rows(
        cert_doc.financial_summary,
        orig_period_gross=orig_period_sum,
        var_period_gross=var_period_sum,
        summary_overrides=summary_overrides,
        prices_include_vat=bool(cint(cert_doc.prices_include_vat_snapshot)),
        vat_withholding_applies=bool(cint(cert_doc.vat_withholding_applies_snapshot)),
        advance_remaining_before=adv_rem_before,
        prior_cum_net_payable=to_decimal(cert_doc.cumulative_prior_net_payable),
        system_net_payable=to_decimal(cert_doc.system_calculated_net_payable),
        net_override_reason_code=net_override_reason_code,
        net_override_reason=net_override_reason,
        doc_net_override_reason_code=cert_doc.net_override_reason_code,
        doc_net_override_reason=cert_doc.net_override_reason,
        has_item_reasons=has_any_item_reason,
        precision=precision,
        rounding_mode=rounding_mode,
        header_summaries=_contract_header_summaries_from_docs(member_docs, precision, rounding_mode),
    )
    agg = bridge_res["agg"]
    computed_net = bridge_res["computed_net"]
    with _contract_cert_transition_context(cert_doc.name):
        cert_doc.cumulative_gross_before_deductions = dec_str(agg["cumulative_gross_before_deductions"])
        cert_doc.cumulative_progress_deductions = dec_str(agg["cumulative_progress_deductions"])
        cert_doc.cumulative_net_certified_work = dec_str(agg["cumulative_net_certified_work"])
        cert_doc.prior_cumulative_net_certified_work = dec_str(agg["prior_cumulative_net_certified_work"])
        cert_doc.period_net_certified_work = dec_str(agg["period_net_certified_work"])
        cert_doc.owner_certified_net_payable = dec_str(bridge_res["owner_net"])
        cert_doc.approved_net_payable = dec_str(computed_net)
        cert_doc.cumulative_current_net_payable = dec_str(bridge_res["curr_cum_net_payable"])
        cert_doc.net_override_amount = dec_str(bridge_res["net_override_amt"])
        if net_override_reason_code is not None:
            cert_doc.net_override_reason_code = net_override_reason_code
        if net_override_reason is not None:
            cert_doc.net_override_reason = net_override_reason
        cert_doc.set("financial_summary", bridge_res["final_summary_rows"])
        _sync_workbench_d12_state(cert_doc, computed_net)
        if (cert_doc.finance_verification_hash or "").strip() and _compute_finance_verification_hash(
            cert_doc, is_contract_cert=True
        ) != cert_doc.finance_verification_hash:
            cert_doc.finance_verified_by = None
            cert_doc.finance_verified_on = None
            cert_doc.finance_verification_hash = None
        cert_doc.save()

    return get_ipc_workbench_data(SOURCE_CONTRACT_CERTIFICATE, docname)
