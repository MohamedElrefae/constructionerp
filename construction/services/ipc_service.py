"""Phase 2 IPC Lifecycle, SoD, Canonical Locking & Rollup Service (Slice 2A).

Enforces:
- Strict caller-session handoff via ``ipc_handoff.get_ipc_handoff_snapshot``.
- Exact ``Decimal`` arithmetic (zero binary ``flt()`` / ``float()``).
- Canonical single-direction locking (``tabBOQ Header -> tabIPC Calculation -> tabBOQ Item``).
- Zero ``Administrator`` SoD bypass via explicit ``tabHas Role`` queries.
- Permanent terminal immutability, private PDF + SHA-256 gating, and legacy stage lockout.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import cint, get_datetime, getdate, now_datetime, nowdate

from construction.services.boq_transactions import current_boq_sql, lock_boq_header
from construction.services.feature_flags import is_enabled
from construction.services.ipc_engine import (
    FINANCIAL_COMPONENT_DIRECTIONS,
    FINANCIAL_COMPONENT_SPECS,
    HUNDRED,
    IPC_VALUATION_RULE_VERSION,
    ONE,
    ZERO,
    aggregate_contract_period_headers,
    apply_approved_adjustments_to_prior_state,
    compute_canonical_sha256,
    compute_ipc_invoice_bridge_totals,
    compute_period_movement,
    compute_three_engine_item_rollup,
    dec_str,
    evaluate_tolerance_ad04,
    round_currency,
    to_decimal,
    validate_financial_summary_bridge,
    value_quantity_from_bands,
)
from construction.services.ipc_handoff import get_ipc_handoff_snapshot
from construction.services.progress_measurement import _check_scope_context_for_user
from construction.services.quantity_revisions import (
    compute_file_sha256,
    validate_private_pdf_attachment,
)

_IPC_TRANSITION_GUARD: ContextVar[str | None] = ContextVar("ipc_transition_guard", default=None)
_IPC_ROLLUP_GUARD: ContextVar[str | None] = ContextVar("ipc_rollup_guard", default=None)
_PROFILE_TRANSITION_GUARD: ContextVar[str | None] = ContextVar("ipc_profile_transition_guard", default=None)
_CONTRACT_CERT_TRANSITION_GUARD: ContextVar[str | None] = ContextVar("ipc_contract_cert_guard", default=None)
_IPC_INVOICING_GUARD: ContextVar[str | None] = ContextVar("ipc_invoicing_guard", default=None)
_CONTRACT_CERT_INVOICING_GUARD: ContextVar[str | None] = ContextVar(
    "ipc_contract_cert_invoicing_guard", default=None
)

OPEN_IPC_STATUSES = frozenset(
    {
        "Draft",
        "Submitted for Certification",
        "Returned",
        "Consultant Signed — Pending Commercial Approval",
        "Pending Reconciliation",
    }
)
APPROVED_IPC_STATUSES = frozenset({"Commercial Approved", "Opening Locked"})
COMMERCIAL_APPROVER_ROLES = frozenset({"Contracts Manager", "Construction Owner"})
FINANCE_VERIFIER_ROLES = frozenset({"Accountant", "Accounts Manager"})
IPC_PREPARER_ROLES = frozenset({"QS Engineer", "Project Manager", "Contracts Manager", "Construction Owner"})
D12_NEGATIVE_CLASSIFICATIONS = frozenset({"Quantity Movement", "Value Movement", "Commercial Adjustment"})


@contextmanager
def _ipc_transition_context(ipc_name: str):
    token = _IPC_TRANSITION_GUARD.set(ipc_name)
    try:
        yield
    finally:
        _IPC_TRANSITION_GUARD.reset(token)


@contextmanager
def _ipc_rollup_context(boq_header: str):
    token = _IPC_ROLLUP_GUARD.set(boq_header)
    try:
        yield
    finally:
        _IPC_ROLLUP_GUARD.reset(token)


@contextmanager
def _profile_transition_context(profile_name: str):
    token = _PROFILE_TRANSITION_GUARD.set(profile_name)
    try:
        yield
    finally:
        _PROFILE_TRANSITION_GUARD.reset(token)


@contextmanager
def _contract_cert_transition_context(cert_name: str):
    token = _CONTRACT_CERT_TRANSITION_GUARD.set(cert_name)
    try:
        yield
    finally:
        _CONTRACT_CERT_TRANSITION_GUARD.reset(token)


@contextmanager
def _ipc_invoicing_transition_context(ipc_name: str):
    token = _IPC_INVOICING_GUARD.set(ipc_name)
    try:
        yield
    finally:
        _IPC_INVOICING_GUARD.reset(token)


@contextmanager
def _contract_cert_invoicing_transition_context(cert_name: str):
    token = _CONTRACT_CERT_INVOICING_GUARD.set(cert_name)
    try:
        yield
    finally:
        _CONTRACT_CERT_INVOICING_GUARD.reset(token)


def is_ipc_transition_guard(ipc_name: str | None) -> bool:
    return bool(ipc_name and _IPC_TRANSITION_GUARD.get() == ipc_name)


def is_ipc_rollup_guard(boq_header: str | None) -> bool:
    return bool(boq_header and _IPC_ROLLUP_GUARD.get() == boq_header)


def is_profile_transition_guard(profile_name: str | None) -> bool:
    return bool(profile_name and _PROFILE_TRANSITION_GUARD.get() == profile_name)


def is_contract_cert_transition_guard(cert_name: str | None) -> bool:
    return bool(cert_name and _CONTRACT_CERT_TRANSITION_GUARD.get() == cert_name)


def is_ipc_invoicing_guard(ipc_name: str | None) -> bool:
    return bool(ipc_name and _IPC_INVOICING_GUARD.get() == ipc_name)


def is_contract_cert_invoicing_guard(cert_name: str | None) -> bool:
    return bool(cert_name and _CONTRACT_CERT_INVOICING_GUARD.get() == cert_name)


def _assert_child_tables_unchanged(
    doc,
    prev_d: dict,
    curr_d: dict,
    *,
    child_tables: tuple[str, ...],
    meta_ignore_keys: frozenset[str],
    state_label: str,
) -> None:
    for key in child_tables:
        prev_list = prev_d.get(key) or []
        curr_list = curr_d.get(key) or []
        if len(prev_list) != len(curr_list):
            frappe.throw(
                _("{0} '{1}' is frozen in '{2}' state and cannot modify '{3}'.").format(
                    doc.doctype, doc.name, state_label, key
                ),
                frappe.ValidationError,
            )
        for p_row, c_row in zip(prev_list, curr_list, strict=True):
            for rk in set(p_row.keys()) | set(c_row.keys()):
                if rk in meta_ignore_keys:
                    continue
                if (p_row.get(rk) or None) != (c_row.get(rk) or None):
                    frappe.throw(
                        _("{0} '{1}' is frozen in '{2}' state and cannot modify '{3}'.").format(
                            doc.doctype, doc.name, state_label, key
                        ),
                        frappe.ValidationError,
                    )


def enforce_invoicing_only_update(doc, prev, *, child_tables: tuple[str, ...]) -> None:
    """Ensure orthogonal invoicing updates never mutate frozen Commercial Approved fields."""
    prev_d = prev.as_dict() if callable(getattr(prev, "as_dict", None)) else dict(prev)
    curr_d = doc.as_dict() if callable(getattr(doc, "as_dict", None)) else dict(doc)
    allowed_scalar_keys = frozenset(
        {"invoicing_status", "linked_sales_invoice", "active_invoice_lock", "modified", "modified_by"}
    )
    meta_ignore_keys = frozenset({"modified", "modified_by", "creation", "owner", "idx", "name"})
    audit_cols = (
        "event_type",
        "sales_invoice",
        "actor",
        "event_timestamp",
        "invoice_grand_total",
        "approved_net_payable",
        "reason",
    )
    child_table_set = frozenset(child_tables)

    _assert_child_tables_unchanged(
        doc,
        prev_d,
        curr_d,
        child_tables=child_tables,
        meta_ignore_keys=meta_ignore_keys,
        state_label="Commercial Approved",
    )

    for key in set(prev_d.keys()) | set(curr_d.keys()):
        if key in allowed_scalar_keys or key in child_table_set:
            continue
        if key == "invoice_link_audit":
            prev_rows = prev_d.get(key) or []
            curr_rows = curr_d.get(key) or []
            if len(curr_rows) < len(prev_rows):
                frappe.throw(
                    _("Cannot remove historical rows from Invoice Link Audit."),
                    frappe.ValidationError,
                )
            for p_row, c_row in zip(prev_rows, curr_rows[: len(prev_rows)], strict=True):
                for col in audit_cols:
                    if str(p_row.get(col) or "") != str(c_row.get(col) or ""):
                        frappe.throw(
                            _("Cannot modify historical rows in Invoice Link Audit."),
                            frappe.ValidationError,
                        )
            continue
        if (prev_d.get(key) or None) != (curr_d.get(key) or None):
            frappe.throw(
                _("{0} '{1}' field '{2}' is frozen in 'Commercial Approved' state.").format(
                    doc.doctype, doc.name, key
                ),
                frappe.ValidationError,
            )


def enforce_supersession_only_update(
    doc,
    prev,
    *,
    child_tables: tuple[str, ...],
    superseded_by_field: str,
) -> None:
    """Ensure Commercial Approved -> Superseded transition only marks status and replacement link."""
    prev_d = prev.as_dict() if callable(getattr(prev, "as_dict", None)) else dict(prev)
    curr_d = doc.as_dict() if callable(getattr(doc, "as_dict", None)) else dict(doc)
    allowed_scalar_keys = frozenset({"status", superseded_by_field, "modified", "modified_by"})
    meta_ignore_keys = frozenset({"modified", "modified_by", "creation", "owner", "idx", "name"})
    child_table_set = frozenset(child_tables)

    _assert_child_tables_unchanged(
        doc,
        prev_d,
        curr_d,
        child_tables=child_tables,
        meta_ignore_keys=meta_ignore_keys,
        state_label="Commercial Approved",
    )

    for key in set(prev_d.keys()) | set(curr_d.keys()):
        if key in allowed_scalar_keys or key in child_table_set:
            continue
        if (prev_d.get(key) or None) != (curr_d.get(key) or None):
            frappe.throw(
                _("{0} '{1}' field '{2}' cannot be altered during supersession.").format(
                    doc.doctype, doc.name, key
                ),
                frappe.ValidationError,
            )


def _profile_vat_snapshots(profile) -> dict:
    wht_applies = cint(profile.get("vat_withholding_applies"))
    wht_regime = (profile.get("vat_withholding_regime") or "").strip()
    if wht_applies == 0:
        wht_regime = "None"
    elif not wht_regime or wht_regime == "None":
        wht_regime = "Full Employer Withholding (100%)"
    return {
        "vat_regime_snapshot": (profile.get("vat_regime") or "").strip() or "Historical 5% Schedule Tax",
        "vat_withholding_regime_snapshot": wht_regime,
    }


def is_ipc_certification_locked(boq_header: str | None = None) -> bool:
    """Return True when IPC Certification is active or non-terminal IPC records exist."""
    if frappe.db.exists("DocType", "Construction Settings"):
        try:
            if is_enabled("enable_ipc_certification"):
                return True
        except Exception:
            pass
    if not frappe.db.exists("DocType", "IPC Calculation") or not frappe.db.table_exists("IPC Calculation"):
        return False
    filters: dict = {"status": ["not in", ["Rejected", "Superseded"]]}
    if boq_header:
        filters["boq_header"] = boq_header
    return bool(frappe.db.exists("IPC Calculation", filters))


def _has_explicit_role(user: str, roles: frozenset[str]) -> bool:
    """Check explicit ``tabHas Role`` rows so ``Administrator`` cannot bypass role SoD."""
    return bool(
        frappe.db.exists(
            "Has Role",
            {
                "parent": user,
                "parenttype": "User",
                "role": ["in", sorted(roles)],
            },
        )
    )


def _enforce_authenticated_active_user() -> str:
    user = frappe.session.user
    if not user or user == "Guest":
        frappe.throw(_("Authentication is required."), frappe.PermissionError)
    if user != "Administrator" and not frappe.db.get_value("User", user, "enabled"):
        frappe.throw(_("User account is disabled."), frappe.PermissionError)
    return user


def _enforce_ipc_project_access(user: str, project: str, boq_header: str) -> None:
    if user == "Administrator":
        return
    frappe.has_permission("Project", "read", doc=project, user=user, throw=True)
    frappe.has_permission("BOQ Header", "read", doc=boq_header, user=user, throw=True)
    _check_scope_context_for_user(user, project, allow_system_manager_bypass=True)


def _is_finance_only_actor(user: str) -> bool:
    return bool(
        user != "Administrator"
        and not _has_explicit_role(user, IPC_PREPARER_ROLES | frozenset({"System Manager"}))
        and _has_explicit_role(user, FINANCE_VERIFIER_ROLES)
    )


def _lock_ipc_chain(boq_header: str) -> list[dict]:
    """Acquire canonical lock order: ``tabBOQ Header`` -> ``tabIPC Calculation``."""
    lock_boq_header(boq_header)
    return current_boq_sql(
        """
        SELECT name, ipc_number, sequence_no, status, is_opening_baseline,
               ipc_period_start, ipc_period_end
        FROM `tabIPC Calculation`
        WHERE boq_header = %s
        ORDER BY sequence_no ASC, name ASC
        FOR UPDATE NOWAIT
        """,
        boq_header,
        as_dict=True,
    )


def _format_ipc_number(pattern: str | None, boq_header: str, seq: int) -> str:
    pat = (pattern or "").strip()
    if pat and "{###}" in pat:
        return pat.replace("{boq_header}", boq_header).replace("{###}", f"{seq:03d}")
    return f"IPC-{boq_header}-{seq:03d}"


def _load_profile_and_policies(boq_header: str) -> tuple:
    profile_name = frappe.db.get_value("Contract Commercial Profile", {"boq_header": boq_header}, "name")
    if not profile_name:
        frappe.throw(
            _("Contract Commercial Profile is required for BOQ Header '{0}'.").format(boq_header),
            frappe.ValidationError,
        )
    profile = frappe.get_doc("Contract Commercial Profile", profile_name)
    tol_policy = (
        frappe.get_doc("Contract Quantity Tolerance Policy", profile.quantity_tolerance_policy)
        if profile.quantity_tolerance_policy
        else None
    )
    adv_policy = (
        frappe.get_doc("Advance Recovery Policy", profile.advance_recovery_policy_reference)
        if profile.advance_recovery_policy_reference
        else None
    )
    init_ret_policy = (
        frappe.get_doc("Retention Policy", profile.initial_retention_policy_reference)
        if profile.initial_retention_policy_reference
        else None
    )
    final_ret_policy = (
        frappe.get_doc("Retention Policy", profile.final_retention_policy_reference)
        if profile.final_retention_policy_reference
        else None
    )
    return profile, tol_policy, adv_policy, init_ret_policy, final_ret_policy


def _tolerance_policy_dict(tol_policy) -> dict:
    if not tol_policy:
        return {
            "tolerance_reference_qty": "Original Tender Qty",
            "increase_tolerance_pct": "0",
            "decrease_tolerance_pct": "0",
            "vo_attention_threshold": "0",
            "rate_treatment_within_tolerance": "Contract Rate Unchanged",
            "rate_treatment_beyond_tolerance": "Require Approved Revised Rate / VO",
            "provisional_rate_authorization": 0,
            "provisional_rate_ceiling": "0",
        }
    return {
        "tolerance_reference_qty": tol_policy.tolerance_reference_qty,
        "increase_tolerance_pct": dec_str(to_decimal(tol_policy.increase_tolerance_pct)),
        "decrease_tolerance_pct": dec_str(to_decimal(tol_policy.decrease_tolerance_pct)),
        "vo_attention_threshold": dec_str(to_decimal(tol_policy.vo_attention_threshold)),
        "rate_treatment_within_tolerance": tol_policy.rate_treatment_within_tolerance,
        "rate_treatment_beyond_tolerance": tol_policy.rate_treatment_beyond_tolerance,
        "provisional_rate_authorization": cint(tol_policy.provisional_rate_authorization),
        "provisional_rate_ceiling": dec_str(to_decimal(tol_policy.provisional_rate_ceiling)),
    }


def _previous_approved_ipc_doc(boq_header: str) -> object | None:
    rows = frappe.db.sql(
        """
        SELECT name
        FROM `tabIPC Calculation`
        WHERE boq_header = %s
          AND status IN ('Opening Locked', 'Commercial Approved')
        ORDER BY sequence_no DESC, creation DESC
        LIMIT 1
        """,
        boq_header,
        as_dict=True,
    )
    if not rows:
        return None
    return frappe.get_doc("IPC Calculation", rows[0].name)


def _append_closing_balance_snapshot_payload(
    payload: dict, doc, *, include_closing_balances: bool | None = None
) -> None:
    use_v2 = (
        cint(doc.get("closing_balances_snapshotted")) == 1
        if include_closing_balances is None
        else bool(include_closing_balances)
    )
    if not use_v2:
        return
    payload["closing_balances_snapshotted"] = cint(doc.get("closing_balances_snapshotted"))
    payload["closing_advance_balance_snapshot"] = dec_str(
        to_decimal(doc.get("closing_advance_balance_snapshot"))
    )
    payload["closing_initial_retention_balance_snapshot"] = dec_str(
        to_decimal(doc.get("closing_initial_retention_balance_snapshot"))
    )
    payload["closing_final_retention_balance_snapshot"] = dec_str(
        to_decimal(doc.get("closing_final_retention_balance_snapshot"))
    )


def _compute_approved_snapshot_hash(ipc_doc, *, include_closing_balances: bool | None = None) -> str:
    payload = {
        "name": ipc_doc.name,
        "boq_header": ipc_doc.boq_header,
        "ipc_number": ipc_doc.ipc_number,
        "sequence_no": cint(ipc_doc.sequence_no),
        "is_opening_baseline": cint(ipc_doc.is_opening_baseline),
        "cutoff_date": str(ipc_doc.cutoff_date or ""),
        "source_response_hash": ipc_doc.source_response_hash or "",
        "evidence_manifest_hash": ipc_doc.evidence_manifest_hash or "",
        "owner_ipc_document_hash": ipc_doc.owner_ipc_document_hash or "",
        "approved_net_payable": dec_str(to_decimal(ipc_doc.approved_net_payable)),
        "items": [
            {
                "boq_item": row.boq_item,
                "current_certified_cum_qty": dec_str(to_decimal(row.current_certified_cum_qty)),
                "approved_value": dec_str(to_decimal(row.approved_value)),
                "progress_retention_pct": dec_str(to_decimal(row.progress_retention_pct)),
                "deduction_value": dec_str(to_decimal(row.deduction_value)),
                "net_value_after_deduction": dec_str(to_decimal(row.net_value_after_deduction)),
            }
            for row in (ipc_doc.items or ())
        ],
        "financial_summary": [
            {
                "component_type": row.component_type,
                "approved_amount": dec_str(to_decimal(row.approved_amount)),
                "cumulative_current_amount": dec_str(to_decimal(row.cumulative_current_amount)),
            }
            for row in (ipc_doc.financial_summary or ())
        ],
    }
    _append_closing_balance_snapshot_payload(
        payload, ipc_doc, include_closing_balances=include_closing_balances
    )
    return compute_canonical_sha256(payload)


def _build_engine_nodes_from_evidence(
    raw_nodes: list[dict],
    *,
    factor: Decimal,
    frozen_snapshot_rates: dict[tuple[str, str, str], str] | None = None,
    boq_item: str | None = None,
) -> list[dict]:
    """Assemble Engine B/C node dicts while preserving frozen per-node reference_rate."""
    nodes: list[dict] = []
    for n in raw_nodes:
        st_id = n.get("boq_item_stage")
        loc_ref = n.get("location_ref") or ""
        if "reference_rate_is_explicit" in n and not n["reference_rate_is_explicit"]:
            ref_rate = None
        else:
            ref_rate = n.get("reference_rate")
        if (
            (ref_rate is None or ref_rate == "")
            and frozen_snapshot_rates is not None
            and boq_item is not None
        ):
            ref_rate = frozen_snapshot_rates.get((boq_item, st_id or "", loc_ref))
        nodes.append(
            {
                "node_type": n.get("node_type") or "BOQ Item",
                "boq_item_stage": st_id,
                "execution_breakdown_node_id": n.get("execution_node"),
                "location_ref": loc_ref,
                "executed_qty": n.get("cum_accepted_measured_qty"),
                "planned_qty": n.get("planned_qty"),
                "percent_retention": n.get("percent_retention"),
                "reference_rate": ref_rate if ref_rate not in (None, "") else None,
                "factor": dec_str(factor),
            }
        )
    return nodes


def _compute_closing_policy_balances(
    *,
    adv_policy,
    init_ret_policy,
    final_ret_policy,
    summary_rows,
    precision: int,
    rounding_mode: str,
) -> dict[str, Decimal]:
    """Compute immutable closing Advance Remaining and Initial/Final Retention balances."""
    summary_by_comp: dict[str, object] = {}
    for row in summary_rows or ():
        comp = row.get("component_type") if hasattr(row, "get") else getattr(row, "component_type", None)
        if comp:
            summary_by_comp[str(comp)] = row

    def _cum_curr(comp_name: str) -> Decimal:
        row = summary_by_comp[comp_name]
        raw = (
            row.get("cumulative_current_amount")
            if hasattr(row, "get")
            else getattr(row, "cumulative_current_amount", ZERO)
        )
        return to_decimal(raw)

    if adv_policy and "Advance Recovery" in summary_by_comp:
        orig_adv = to_decimal(adv_policy.original_advance_amount, label="Original advance")
        opening_rec = to_decimal(adv_policy.opening_recovered_amount, label="Opening recovered")
        effective_cum_rec = max(opening_rec, _cum_curr("Advance Recovery"))
        closing_adv = round_currency(
            max(ZERO, orig_adv - effective_cum_rec),
            precision=precision,
            rounding_mode=rounding_mode,
        )
    elif adv_policy:
        closing_adv = round_currency(
            to_decimal(adv_policy.remaining_advance_balance),
            precision=precision,
            rounding_mode=rounding_mode,
        )
    else:
        closing_adv = ZERO

    if "Initial Retention" in summary_by_comp:
        closing_init = round_currency(
            _cum_curr("Initial Retention"),
            precision=precision,
            rounding_mode=rounding_mode,
        )
    elif init_ret_policy:
        closing_init = round_currency(
            to_decimal(init_ret_policy.cumulative_balance),
            precision=precision,
            rounding_mode=rounding_mode,
        )
    else:
        closing_init = ZERO

    if "Final Retention" in summary_by_comp:
        closing_final = round_currency(
            _cum_curr("Final Retention"),
            precision=precision,
            rounding_mode=rounding_mode,
        )
    elif final_ret_policy:
        closing_final = round_currency(
            to_decimal(final_ret_policy.cumulative_balance),
            precision=precision,
            rounding_mode=rounding_mode,
        )
    else:
        closing_final = ZERO

    return {
        "closing_advance_balance": closing_adv,
        "closing_initial_retention_balance": closing_init,
        "closing_final_retention_balance": closing_final,
    }


def _stamp_closing_policy_balances(doc, closing_balances: dict[str, Decimal]) -> None:
    """Persist immutable closing policy balance snapshots on the certificate/member IPC."""
    doc.closing_advance_balance_snapshot = dec_str(closing_balances["closing_advance_balance"])
    doc.closing_initial_retention_balance_snapshot = dec_str(
        closing_balances["closing_initial_retention_balance"]
    )
    doc.closing_final_retention_balance_snapshot = dec_str(
        closing_balances["closing_final_retention_balance"]
    )
    doc.closing_balances_snapshotted = 1


def _rollup_financial_policies(
    *,
    adv_policy,
    init_ret_policy,
    final_ret_policy,
    summary_rows,
    precision: int,
    rounding_mode: str,
) -> None:
    """Update Advance Recovery and separate Initial/Final Retention balances once per approval."""
    summary_by_comp = {
        (row.get("component_type") if hasattr(row, "get") else row.component_type)
        for row in (summary_rows or ())
    }
    closing = _compute_closing_policy_balances(
        adv_policy=adv_policy,
        init_ret_policy=init_ret_policy,
        final_ret_policy=final_ret_policy,
        summary_rows=summary_rows,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    if adv_policy and "Advance Recovery" in summary_by_comp:
        frappe.db.set_value(
            "Advance Recovery Policy",
            adv_policy.name,
            "remaining_advance_balance",
            dec_str(closing["closing_advance_balance"]),
            update_modified=False,
        )

    if init_ret_policy and "Initial Retention" in summary_by_comp:
        frappe.db.set_value(
            "Retention Policy",
            init_ret_policy.name,
            "cumulative_balance",
            dec_str(closing["closing_initial_retention_balance"]),
            update_modified=False,
        )

    if final_ret_policy and "Final Retention" in summary_by_comp:
        frappe.db.set_value(
            "Retention Policy",
            final_ret_policy.name,
            "cumulative_balance",
            dec_str(closing["closing_final_retention_balance"]),
            update_modified=False,
        )


def _rollup_approved_ipc_to_boq(ipc_doc, *, skip_contract_financial_policies: bool = False) -> None:
    """Update authoritative BOQ Item, BOQ Header, Advance & Retention balances under lock."""
    locked_items = current_boq_sql(
        """
        SELECT name, quantity_certified
        FROM `tabBOQ Item`
        WHERE boq_header = %s
        ORDER BY name ASC
        FOR UPDATE NOWAIT
        """,
        ipc_doc.boq_header,
        as_dict=True,
    )
    qty_by_item = {
        row.boq_item: to_decimal(row.current_certified_cum_qty, label="Current certified qty")
        for row in (ipc_doc.items or ())
    }
    profile, _tol, adv_policy, init_ret_policy, final_ret_policy = _load_profile_and_policies(
        ipc_doc.boq_header
    )
    precision = cint(profile.rounding_precision or 2)
    rounding_mode = profile.rounding_mode or "ROUND_HALF_UP"

    with _ipc_rollup_context(ipc_doc.boq_header):
        for item_row in locked_items:
            if item_row.name in qty_by_item:
                frappe.db.set_value(
                    "BOQ Item",
                    item_row.name,
                    "quantity_certified",
                    dec_str(qty_by_item[item_row.name]),
                    update_modified=False,
                )

        frappe.db.set_value(
            "BOQ Header",
            ipc_doc.boq_header,
            {
                "total_certified_value": dec_str(
                    round_currency(
                        ipc_doc.cumulative_net_certified_work,
                        precision=precision,
                        rounding_mode=rounding_mode,
                    )
                ),
                "last_approved_ipc": ipc_doc.name,
            },
            update_modified=False,
        )

        if not skip_contract_financial_policies and not ipc_doc.get("contract_certificate"):
            _rollup_financial_policies(
                adv_policy=adv_policy,
                init_ret_policy=init_ret_policy,
                final_ret_policy=final_ret_policy,
                summary_rows=ipc_doc.financial_summary,
                precision=precision,
                rounding_mode=rounding_mode,
            )


def activate_commercial_profile(profile_name: str, *, finance_review: bool = False):
    """Activate a Draft Contract Commercial Profile after SoD & completeness checks."""
    user = _enforce_authenticated_active_user()
    profile = frappe.get_doc("Contract Commercial Profile", profile_name)
    _enforce_ipc_project_access(user, profile.project, profile.boq_header)

    if not _has_explicit_role(
        user, COMMERCIAL_APPROVER_ROLES | frozenset({"Accounts Manager", "System Manager"})
    ):
        frappe.throw(
            _("Not permitted to activate Contract Commercial Profile."),
            frappe.PermissionError,
        )
    if profile.drafted_by and profile.drafted_by == user:
        frappe.throw(
            _("Segregation of Duties violation: profile drafter cannot activate the profile."),
            frappe.PermissionError,
        )
    if not (profile.customer or "").strip():
        frappe.throw(_("Customer is required before activating Contract Commercial Profile."))
    if not (profile.quantity_tolerance_policy or "").strip():
        frappe.throw(
            _("Contract Quantity Tolerance Policy is required before activating Contract Commercial Profile.")
        )

    lock_boq_header(profile.boq_header)
    now_str = str(now_datetime())
    with _profile_transition_context(profile.name):
        profile.approval_state = "Active"
        profile.activated_by = user
        profile.activated_on = now_str
        if finance_review or _has_explicit_role(user, frozenset({"Accounts Manager"})):
            profile.finance_reviewed_by = user
            profile.finance_reviewed_on = now_str
        profile.save()
    return profile


def create_opening_baseline_ipc(
    boq_header: str,
    opening_date: str,
    *,
    items_payload: list[dict] | None = None,
    financial_summary_payload: list[dict] | None = None,
    opening_reference: str | None = None,
):
    """Create ``IPC-000`` opening baseline (explicit zero or mid-stream historical opening)."""
    user = _enforce_authenticated_active_user()
    if not is_enabled("enable_ipc_certification"):
        frappe.throw(
            _("Enable IPC Certification in Construction Settings before creating IPCs."),
            frappe.ValidationError,
        )
    header = frappe.db.get_value("BOQ Header", boq_header, ["name", "project", "status"], as_dict=True)
    if not header:
        frappe.throw(_("BOQ Header {0} does not exist.").format(boq_header), frappe.DoesNotExistError)
    if header.status != "Locked":
        frappe.throw(_("BOQ Header must be Locked before creating IPC-000."), frappe.ValidationError)

    _enforce_ipc_project_access(user, header.project, header.name)
    if user != "Administrator" and not _has_explicit_role(
        user, IPC_PREPARER_ROLES | FINANCE_VERIFIER_ROLES | frozenset({"System Manager"})
    ):
        frappe.throw(_("Not permitted to create IPC-000 opening baseline."), frappe.PermissionError)

    existing_chain = _lock_ipc_chain(header.name)
    for row in existing_chain:
        if cint(row.is_opening_baseline) == 1 and row.status not in ("Rejected", "Superseded"):
            frappe.throw(
                _("An active Opening Baseline ({0}) already exists for BOQ Header '{1}'.").format(
                    row.name, header.name
                ),
                frappe.ValidationError,
            )

    return _create_opening_ipc_doc_internal(
        user=user,
        header=header,
        opening_date=opening_date,
        items_payload=items_payload,
        financial_summary_payload=financial_summary_payload,
        opening_reference=opening_reference,
    )


def _create_opening_ipc_doc_internal(
    *,
    user: str,
    header,
    opening_date: str,
    items_payload: list[dict] | None = None,
    financial_summary_payload: list[dict] | None = None,
    opening_reference: str | None = None,
    contract_certificate: str | None = None,
):
    """Build and insert an IPC-000 Draft document for one locked BOQ Header."""

    profile, tol_policy, adv_policy, init_ret_policy, final_ret_policy = _load_profile_and_policies(
        header.name
    )
    if profile.approval_state != "Active":
        frappe.throw(
            _("Contract Commercial Profile '{0}' must be Active before creating IPC-000.").format(
                profile.name
            ),
            frappe.ValidationError,
        )

    precision = cint(profile.rounding_precision or 2)
    rounding_mode = profile.rounding_mode or "ROUND_HALF_UP"
    tol_cfg = _tolerance_policy_dict(tol_policy)
    opening_dt = getdate(opening_date)
    override_by_item = {row["boq_item"]: row for row in (items_payload or ())}

    boq_items = frappe.db.sql(
        """
        SELECT name, structure, unit, quantity, original_qty,
               current_revised_qty, contract_unit_price, current_revised_unit_price,
               factor, current_rate_bands_json, is_variation_item
        FROM `tabBOQ Item`
        WHERE boq_header = %s
        ORDER BY name ASC
        """,
        header.name,
        as_dict=True,
    )

    ipc_items: list[dict] = []
    cum_gross_total = ZERO
    cum_ded_total = ZERO
    cum_net_total = ZERO
    orig_period_sum = ZERO
    var_period_sum = ZERO

    for item in boq_items:
        ov = override_by_item.get(item.name) or {}
        cert_qty = to_decimal(ov.get("current_certified_cum_qty"), label="Opening certified qty")
        if cert_qty < ZERO:
            frappe.throw(_("Opening certified quantity cannot be negative for {0}.").format(item.name))
        factor = to_decimal(item.factor or ONE, label="Factor")
        unit_price = to_decimal(
            item.current_revised_unit_price
            if item.current_revised_unit_price is not None
            else item.contract_unit_price,
            label="Unit price",
        )
        orig_qty = to_decimal(item.original_qty if item.original_qty is not None else item.quantity)
        rev_qty = to_decimal(item.current_revised_qty if item.current_revised_qty is not None else orig_qty)
        ret_pct = to_decimal(ov.get("progress_retention_pct"), label="Opening progress retention %")

        band_res = value_quantity_from_bands(
            cert_qty,
            rate_bands=item.current_rate_bands_json,
            contract_unit_price=unit_price,
            factor=factor,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        gross_l = band_res["gross_value"]
        ded_n = round_currency(
            gross_l * (ret_pct / HUNDRED),
            precision=precision,
            rounding_mode=rounding_mode,
        )
        net_p = round_currency(gross_l - ded_n, precision=precision, rounding_mode=rounding_mode)
        app_val = (
            round_currency(ov["approved_value"], precision=precision, rounding_mode=rounding_mode)
            if ov.get("approved_value") is not None
            else net_p
        )

        tol_res = evaluate_tolerance_ad04(
            original_qty=orig_qty,
            baseline_lock_qty=orig_qty,
            revised_approved_qty=rev_qty,
            accepted_measured_cum_qty=cert_qty,
            target_certified_cum_qty=cert_qty,
            rate_bands=item.current_rate_bands_json,
            contract_unit_price=unit_price,
            factor=factor,
            policy=tol_cfg,
            allow_owner_override=bool(cert_qty > ZERO),
            precision=precision,
            rounding_mode=rounding_mode,
        )

        cum_gross_total = round_currency(
            cum_gross_total + gross_l, precision=precision, rounding_mode=rounding_mode
        )
        cum_ded_total = round_currency(
            cum_ded_total + ded_n, precision=precision, rounding_mode=rounding_mode
        )
        cum_net_total = round_currency(
            cum_net_total + app_val, precision=precision, rounding_mode=rounding_mode
        )
        if cint(item.is_variation_item):
            var_period_sum = round_currency(
                var_period_sum + app_val, precision=precision, rounding_mode=rounding_mode
            )
        else:
            orig_period_sum = round_currency(
                orig_period_sum + app_val, precision=precision, rounding_mode=rounding_mode
            )

        ipc_items.append(
            {
                "boq_item": item.name,
                "boq_structure": item.structure,
                "uom": item.unit,
                "factor": dec_str(factor),
                "original_qty": dec_str(orig_qty),
                "drawing_revised_qty": dec_str(rev_qty),
                "unit_count": max(1, cint(profile.unit_count)),
                "contractual_total_qty": dec_str(rev_qty),
                "applicable_rate": dec_str(unit_price),
                "contractual_total_value": dec_str(
                    round_currency(
                        rev_qty * unit_price * factor, precision=precision, rounding_mode=rounding_mode
                    )
                ),
                "accepted_measured_cum_qty": dec_str(cert_qty),
                "submitted_cum_qty": dec_str(cert_qty),
                "prior_certified_cum_qty": "0",
                "period_certified_qty": dec_str(cert_qty),
                "current_certified_cum_qty": dec_str(cert_qty),
                "uncertified_wip_qty": "0",
                "over_under_qty": dec_str(cert_qty - rev_qty),
                "percent_complete": dec_str((cert_qty / rev_qty) * HUNDRED) if rev_qty > ZERO else "0",
                "tolerance_reference_qty": dec_str(tol_res["tolerance_reference_qty"]),
                "tolerance_floor_qty": dec_str(tol_res["tolerance_floor_qty"]),
                "tolerance_ceiling_qty": dec_str(tol_res["tolerance_ceiling_qty"]),
                "within_tolerance_certifiable_qty": dec_str(tol_res["within_tolerance_certifiable_qty"]),
                "beyond_tolerance_exposure_qty": dec_str(tol_res["beyond_tolerance_exposure_qty"]),
                "vo_attention_required": 1 if tol_res["vo_attention_required"] else 0,
                "vo_attention_status": tol_res["vo_attention_status"],
                "value_at_contract_rate": dec_str(tol_res["value_at_contract_rate"]),
                "value_requiring_commercial_decision": dec_str(
                    tol_res["value_requiring_commercial_decision"]
                ),
                "rate_basis_snapshot": "Opening Baseline",
                "rate_bands_snapshot": item.current_rate_bands_json or "[]",
                "prior_approved_cum_value": "0",
                "gross_certified_value": dec_str(gross_l),
                "progress_retention_pct": dec_str(ret_pct),
                "deduction_value": dec_str(ded_n),
                "net_value_after_deduction": dec_str(net_p),
                "system_calculated_value": dec_str(net_p),
                "submitted_value": dec_str(net_p),
                "owner_certified_value": dec_str(app_val),
                "approved_value": dec_str(app_val),
                "period_approved_value": dec_str(app_val),
                "uncapped_net_b": dec_str(net_p),
                "capped_net_b": dec_str(net_p),
                "cap_artifact": "0",
                "rate_mix_signal": "0",
                "total_variance": "0",
                "m_effective": dec_str(ret_pct) if gross_l > ZERO else None,
                "m_effective_undefined": 1 if gross_l == ZERO else 0,
                "m_effective_reference_basis": "capped_net_b",
                "variance_qty": "0",
                "variance_value": dec_str(
                    round_currency(app_val - net_p, precision=precision, rounding_mode=rounding_mode)
                ),
            }
        )

    fin_by_comp = {row["component_type"]: row for row in (financial_summary_payload or ())}
    opening_adv = (
        to_decimal(adv_policy.opening_recovered_amount)
        if adv_policy and "Advance Recovery" not in fin_by_comp
        else to_decimal((fin_by_comp.get("Advance Recovery") or {}).get("approved_amount"))
    )
    opening_init_ret = (
        to_decimal(init_ret_policy.cumulative_balance)
        if init_ret_policy and "Initial Retention" not in fin_by_comp
        else to_decimal((fin_by_comp.get("Initial Retention") or {}).get("approved_amount"))
    )
    opening_final_ret = (
        to_decimal(final_ret_policy.cumulative_balance)
        if final_ret_policy and "Final Retention" not in fin_by_comp
        else to_decimal((fin_by_comp.get("Final Retention") or {}).get("approved_amount"))
    )

    summary_rows: list[dict] = []
    for comp, direction in FINANCIAL_COMPONENT_SPECS:
        custom = fin_by_comp.get(comp) or {}
        if comp == "Gross Certified Work (Original)":
            amt = orig_period_sum
        elif comp == "Gross Certified Work (Variations)":
            amt = var_period_sum
        elif comp == "Gross Certified Value (Total)":
            amt = round_currency(
                orig_period_sum + var_period_sum, precision=precision, rounding_mode=rounding_mode
            )
        elif comp == "Advance Recovery":
            amt = opening_adv
        elif comp == "Initial Retention":
            amt = opening_init_ret
        elif comp == "Final Retention":
            amt = opening_final_ret
        elif comp == "Approved Net Payable":
            amt = ZERO
        else:
            amt = to_decimal(custom.get("approved_amount"))
        amt = round_currency(amt, precision=precision, rounding_mode=rounding_mode)
        summary_rows.append(
            {
                "component_type": comp,
                "direction": direction,
                "system_calculated_amount": dec_str(amt),
                "owner_certified_amount": dec_str(amt),
                "approved_amount": dec_str(amt),
                "variance_amount": "0",
                "approval_status": "Verified",
                "cumulative_previous_amount": "0",
                "cumulative_current_amount": dec_str(amt),
            }
        )

    bridge = validate_financial_summary_bridge(
        summary_rows,
        prices_include_vat=bool(cint(profile.prices_include_vat)),
        vat_withholding_applies=bool(cint(profile.vat_withholding_applies)),
        precision=precision,
        rounding_mode=rounding_mode,
    )
    net_val = bridge["computed_net_payable"]
    final_rows = []
    for r in bridge["rows"]:
        if r["component_type"] == "Approved Net Payable":
            r = {
                **r,
                "system_calculated_amount": dec_str(net_val),
                "owner_certified_amount": dec_str(net_val),
                "approved_amount": dec_str(net_val),
                "cumulative_current_amount": dec_str(net_val),
            }
        final_rows.append(
            {
                "component_type": r["component_type"],
                "direction": r["direction"],
                "system_calculated_amount": dec_str(to_decimal(r["system_calculated_amount"])),
                "owner_certified_amount": dec_str(to_decimal(r["owner_certified_amount"])),
                "approved_amount": dec_str(to_decimal(r["approved_amount"])),
                "variance_amount": dec_str(to_decimal(r["variance_amount"])),
                "approval_status": r.get("approval_status") or "Verified",
                "cumulative_previous_amount": "0",
                "cumulative_current_amount": dec_str(to_decimal(r["cumulative_current_amount"])),
            }
        )

    ipc_num = _format_ipc_number(profile.ipc_numbering_policy, header.name, 0)
    with _ipc_transition_context("__NEW_IPC__"):
        doc = frappe.get_doc(
            {
                "doctype": "IPC Calculation",
                "project": header.project,
                "boq_header": header.name,
                "commercial_profile": profile.name,
                "company": profile.company,
                "customer": profile.customer,
                "currency": profile.currency,
                "ipc_number": ipc_num,
                "sequence_no": 0,
                "is_opening_baseline": 1,
                "contract_certificate": contract_certificate,
                "ipc_period_start": opening_dt.isoformat(),
                "ipc_period_end": opening_dt.isoformat(),
                "cutoff_date": opening_dt.isoformat(),
                "status": "Draft",
                "invoicing_status": "Not Applicable (Opening)",
                "deduction_mode_snapshot": profile.deduction_mode or "none",
                "prices_include_vat_snapshot": cint(profile.prices_include_vat),
                "vat_rate_pct_snapshot": dec_str(to_decimal(profile.vat_rate_pct)),
                "vat_withholding_applies_snapshot": cint(profile.vat_withholding_applies),
                **_profile_vat_snapshots(profile),
                "rounding_precision_snapshot": precision,
                "rounding_mode_snapshot": rounding_mode,
                "owner_ipc_reference": opening_reference or "IPC-000 Opening Baseline",
                "cumulative_gross_before_deductions": dec_str(cum_gross_total),
                "cumulative_progress_deductions": dec_str(cum_ded_total),
                "cumulative_net_certified_work": dec_str(cum_net_total),
                "prior_cumulative_net_certified_work": "0",
                "period_net_certified_work": dec_str(cum_net_total),
                "system_calculated_net_payable": dec_str(net_val),
                "submitted_net_payable": dec_str(net_val),
                "owner_certified_net_payable": dec_str(net_val),
                "approved_net_payable": dec_str(net_val),
                "cumulative_prior_net_payable": "0",
                "cumulative_current_net_payable": dec_str(net_val),
                "prepared_by": user,
                "valuation_rule_version": IPC_VALUATION_RULE_VERSION,
                "items": ipc_items,
                "financial_summary": final_rows,
            }
        )
        is_finance_only = _is_finance_only_actor(user)
        if is_finance_only:
            frappe.has_permission("IPC Calculation", "read", doc=doc, user=user, throw=True)
        doc.insert(ignore_permissions=is_finance_only)
    return doc


def verify_opening_baseline_finance(ipc_name: str):
    """Finance stamps verification on Draft ``IPC-000`` before Commercial locks it."""
    user = _enforce_authenticated_active_user()
    doc = frappe.get_doc("IPC Calculation", ipc_name)
    _enforce_standalone_ipc_not_contract_bound(doc, "verify_opening_baseline_finance")
    _enforce_ipc_project_access(user, doc.project, doc.boq_header)
    if cint(doc.is_opening_baseline) != 1:
        frappe.throw(_("Only IPC-000 opening baseline uses Finance opening verification."))
    if doc.status != "Draft":
        frappe.throw(_("IPC-000 must be in Draft state for Finance verification."))
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(
            _("Only an explicit Accountant or Accounts Manager can verify IPC-000 balances."),
            frappe.PermissionError,
        )
    _lock_ipc_chain(doc.boq_header)
    doc = frappe.get_doc("IPC Calculation", ipc_name)
    frappe.has_permission("IPC Calculation", "read", doc=doc, user=user, throw=True)
    with _ipc_transition_context(doc.name):
        doc.finance_verified_by = user
        doc.finance_verified_on = str(now_datetime())
        doc.save(ignore_permissions=True)
    return doc


def lock_opening_baseline_ipc(ipc_name: str):
    """Commercial locks ``IPC-000`` (Opening Locked, never invoiced, SoD enforced)."""
    user = _enforce_authenticated_active_user()
    doc = frappe.get_doc("IPC Calculation", ipc_name)
    _enforce_standalone_ipc_not_contract_bound(doc, "lock_opening_baseline_ipc")
    _enforce_ipc_project_access(user, doc.project, doc.boq_header)
    if cint(doc.is_opening_baseline) != 1:
        frappe.throw(_("Only IPC-000 can transition to Opening Locked."))
    if not _has_explicit_role(user, COMMERCIAL_APPROVER_ROLES):
        frappe.throw(
            _("Only an explicit Contracts Manager or Construction Owner can lock IPC-000."),
            frappe.PermissionError,
        )

    _lock_ipc_chain(doc.boq_header)
    doc = frappe.get_doc("IPC Calculation", ipc_name)
    if doc.status == "Opening Locked":
        return doc
    if doc.status != "Draft":
        frappe.throw(_("IPC-000 must be Draft before locking."))
    if not doc.finance_verified_by:
        frappe.throw(_("Finance verification is required before locking IPC-000."), frappe.ValidationError)
    if doc.finance_verified_by == user:
        frappe.throw(
            _("Segregation of Duties violation: Finance verifier cannot also lock IPC-000."),
            frappe.PermissionError,
        )
    if doc.prepared_by and doc.prepared_by == user and len(doc.items or ()) > 0:
        # Allow a clean zero-opening prepared by same Commercial role ONLY if Finance verified separately?
        # Blueprint §4.2: enforce non-bypass SoD across prepared/verified/locked!
        if any(to_decimal(r.current_certified_cum_qty) > ZERO for r in (doc.items or ())):
            frappe.throw(
                _(
                    "Segregation of Duties violation: IPC-000 preparer cannot also lock non-zero opening balances."
                ),
                frappe.PermissionError,
            )

    profile, _tol, adv_policy, init_ret_policy, final_ret_policy = _load_profile_and_policies(doc.boq_header)
    closing_balances = _compute_closing_policy_balances(
        adv_policy=adv_policy,
        init_ret_policy=init_ret_policy,
        final_ret_policy=final_ret_policy,
        summary_rows=doc.financial_summary,
        precision=cint(doc.rounding_precision_snapshot or profile.rounding_precision or 2),
        rounding_mode=doc.rounding_mode_snapshot or profile.rounding_mode or "ROUND_HALF_UP",
    )

    with _ipc_transition_context(doc.name):
        doc.status = "Opening Locked"
        doc.invoicing_status = "Not Applicable (Opening)"
        doc.commercial_approver = user
        doc.commercial_approval_time = str(now_datetime())
        _stamp_closing_policy_balances(doc, closing_balances)
        doc.approved_snapshot_sha256 = _compute_approved_snapshot_hash(doc)
        doc.save()
    _rollup_approved_ipc_to_boq(doc)
    return doc


def _parse_applied_adjustment_names(raw) -> set[str]:
    if not raw:
        return set()
    if isinstance(raw, list | tuple | set):
        return {str(name).strip() for name in raw if name and str(name).strip()}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return set()
    if not isinstance(parsed, list):
        return set()
    return {str(name).strip() for name in parsed if name and str(name).strip()}


def _walk_approved_certificate_chain(source_type: str, latest_doc) -> tuple[list[str], set[str]]:
    """Collect active chain certificate names from latest_doc back to IPC-000 plus absorbed adjustments."""
    if not latest_doc:
        return [], set()
    prev_field = (
        "previous_approved_certificate"
        if source_type == "IPC Contract Certificate"
        else "previous_approved_ipc"
    )
    active_names: list[str] = []
    absorbed: set[str] = set()
    visited: set[str] = set()
    curr = latest_doc
    while curr and curr.name and curr.name not in visited:
        visited.add(curr.name)
        absorbed.update(_parse_applied_adjustment_names(curr.get("applied_adjustment_names_json")))
        if curr.get("status") in APPROVED_IPC_STATUSES:
            active_names.append(curr.name)
        prev_name = (curr.get(prev_field) or "").strip()
        curr = frappe.get_doc(source_type, prev_name) if prev_name else None
    return active_names, absorbed


def _load_approved_adjustments_for_certificate(source_type: str, cert_name: str) -> list[dict]:
    """Load approved non-supersession IPC Adjustment records targeting a single certificate."""
    if not cert_name:
        return []
    target_field = (
        "original_contract_certificate"
        if source_type == "IPC Contract Certificate"
        else "original_ipc_calculation"
    )
    adj_names = frappe.get_all(
        "IPC Adjustment",
        filters={
            "source_certificate_type": source_type,
            target_field: cert_name,
            "status": "Approved",
        },
        pluck="name",
        order_by="creation asc",
        ignore_permissions=True,
    )
    records = []
    for adj_name in adj_names or ():
        adj = frappe.get_doc("IPC Adjustment", adj_name)
        if (adj.get("adjustment_type") or "") == "Full Certificate Supersession":
            continue
        records.append(adj.as_dict() if callable(getattr(adj, "as_dict", None)) else dict(adj))
    return records


def _load_unapplied_approved_adjustments_for_certificate(source_type: str, latest_doc) -> list[dict]:
    """Load approved non-supersession adjustments across the active chain not yet carried forward."""
    active_names, absorbed_names = _walk_approved_certificate_chain(source_type, latest_doc)
    if not active_names:
        return []
    target_field = (
        "original_contract_certificate"
        if source_type == "IPC Contract Certificate"
        else "original_ipc_calculation"
    )
    adj_names = frappe.get_all(
        "IPC Adjustment",
        filters={
            "source_certificate_type": source_type,
            target_field: ["in", active_names],
            "status": "Approved",
        },
        pluck="name",
        order_by="creation asc",
        ignore_permissions=True,
    )
    records = []
    for adj_name in adj_names or ():
        if adj_name in absorbed_names:
            continue
        adj = frappe.get_doc("IPC Adjustment", adj_name)
        if (adj.get("adjustment_type") or "") == "Full Certificate Supersession":
            continue
        records.append(adj.as_dict() if callable(getattr(adj, "as_dict", None)) else dict(adj))
    return records


def _load_approved_adjustments_for_ipc(prev_ipc, header_name: str) -> list[dict]:
    """Load unapplied approved adjustments affecting a standalone or contract-member IPC chain."""
    if not prev_ipc:
        return []
    contract_cert = (prev_ipc.get("contract_certificate") or "").strip()
    if not contract_cert:
        return _load_unapplied_approved_adjustments_for_certificate("IPC Calculation", prev_ipc)

    prev_cert = frappe.get_doc("IPC Contract Certificate", contract_cert)
    cert_adjustments = _load_unapplied_approved_adjustments_for_certificate(
        "IPC Contract Certificate", prev_cert
    )
    records: list[dict] = []
    for adj in cert_adjustments:
        hdr_rows = [
            row
            for row in (adj.get("affected_boq_items") or ())
            if (row.get("boq_header") or "") == header_name
        ]
        if not hdr_rows:
            continue
        hdr_gross_var = sum((to_decimal(row.get("variance_value")) for row in hdr_rows), ZERO)
        records.append(
            {
                **adj,
                "affected_boq_items": hdr_rows,
                "gross_variance": dec_str(hdr_gross_var),
                "variance": dec_str(hdr_gross_var),
            }
        )
    return records


def _apply_summary_adjustments(
    prev_summary_cum: dict[str, Decimal],
    approved_adjustments: list[dict],
    *,
    prior_cum_net_payable: Decimal,
    precision: int,
    rounding_mode: str,
) -> Decimal:
    """Propagate approved adjustment gross/policy/net deltas into cumulative opening summaries."""
    if not approved_adjustments:
        return prior_cum_net_payable

    curr_net_pay = prior_cum_net_payable
    for adj in approved_adjustments:
        if (adj.get("adjustment_type") or "") == "Full Certificate Supersession":
            continue
        gross_var = round_currency(
            adj.get("gross_variance"), precision=precision, rounding_mode=rounding_mode
        )
        adv_delta = round_currency(
            adj.get("advance_recovery_delta"), precision=precision, rounding_mode=rounding_mode
        )
        init_delta = round_currency(
            adj.get("initial_retention_delta"), precision=precision, rounding_mode=rounding_mode
        )
        final_delta = round_currency(
            adj.get("final_retention_delta"), precision=precision, rounding_mode=rounding_mode
        )
        net_var = round_currency(adj.get("variance"), precision=precision, rounding_mode=rounding_mode)

        prev_summary_cum["Gross Certified Value (Total)"] = round_currency(
            prev_summary_cum.get("Gross Certified Value (Total)", ZERO) + gross_var,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        prev_summary_cum["Advance Recovery"] = round_currency(
            prev_summary_cum.get("Advance Recovery", ZERO) + adv_delta,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        prev_summary_cum["Initial Retention"] = round_currency(
            prev_summary_cum.get("Initial Retention", ZERO) + init_delta,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        prev_summary_cum["Final Retention"] = round_currency(
            prev_summary_cum.get("Final Retention", ZERO) + final_delta,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        curr_net_pay = round_currency(
            curr_net_pay + net_var, precision=precision, rounding_mode=rounding_mode
        )
        prev_summary_cum["Approved Net Payable"] = curr_net_pay

    return curr_net_pay


def _build_ipc_rows_from_handoff(
    *,
    handoff: dict,
    prev_ipc,
    profile,
    tol_policy,
    committee_caps: dict | None,
    cap_at_contract_qty: bool,
) -> dict:
    """Compute exact Decimal item rows, snapshot rows, financial summary, and header totals."""
    precision = cint(profile.rounding_precision or 2)
    rounding_mode = profile.rounding_mode or "ROUND_HALF_UP"
    deduction_mode = (profile.deduction_mode or "none").strip()
    tol_cfg = _tolerance_policy_dict(tol_policy)

    prev_items_map = {row.boq_item: row for row in (prev_ipc.items or ())} if prev_ipc else {}
    approved_adjustments = (
        _load_approved_adjustments_for_ipc(prev_ipc, profile.boq_header) if prev_ipc else []
    )
    adj_state = (
        apply_approved_adjustments_to_prior_state(
            prior_items_map={
                item_id: {"qty": row.current_certified_cum_qty, "value": row.approved_value}
                for item_id, row in prev_items_map.items()
            },
            prior_cumulative_net_certified_work=prev_ipc.cumulative_net_certified_work,
            prior_cumulative_net_payable=prev_ipc.cumulative_current_net_payable,
            approved_adjustments=approved_adjustments,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        if prev_ipc
        else {
            "items": {},
            "cumulative_net_certified_work": ZERO,
            "cumulative_current_net_payable": ZERO,
            "applied_adjustment_names": [],
        }
    )
    handoff_by_item = {row["boq_item"]: row for row in (handoff.get("items") or ())}
    caps_map = {k: to_decimal(v, label=f"Committee cap for {k}") for k, v in (committee_caps or {}).items()}

    ordered_item_ids = list(handoff_by_item.keys())
    for prev_item_id, eff_prev in adj_state["items"].items():
        if prev_item_id not in handoff_by_item:
            if to_decimal(eff_prev["qty"]) > ZERO or to_decimal(eff_prev["value"]) != ZERO:
                ordered_item_ids.append(prev_item_id)
    ordered_item_ids.sort()

    ipc_items: list[dict] = []
    snapshot_rows: list[dict] = []
    cum_gross_before = ZERO
    cum_progress_ded = ZERO
    cum_net_after = ZERO
    prior_cum_net = adj_state["cumulative_net_certified_work"] if prev_ipc else ZERO
    orig_period_gross = ZERO
    var_period_gross = ZERO

    for item_id in ordered_item_ids:
        h_item = handoff_by_item.get(item_id)
        prev_row = prev_items_map.get(item_id)
        eff_prev = adj_state["items"].get(item_id)

        prior_cert_qty = eff_prev["qty"] if eff_prev else ZERO
        prior_app_val = eff_prev["value"] if eff_prev else ZERO

        if h_item is not None:
            factor = to_decimal(h_item["factor"], label="Factor")
            orig_qty = to_decimal(h_item["original_qty"], label="Original qty")
            base_qty = to_decimal(h_item["baseline_lock_qty"], label="Baseline qty")
            drawing_rev_qty = to_decimal(h_item["drawing_revised_qty"], allow_none=True)
            current_rev_qty = to_decimal(h_item["current_revised_qty"], label="Current revised qty")
            eff_approved_qty = to_decimal(h_item["effective_approved_qty"], label="Effective approved qty")
            unit_price = to_decimal(h_item["effective_unit_price"], label="Effective unit price")
            rate_bands = h_item.get("rate_bands") or []
            rate_basis = h_item.get("rate_application_basis") or "Contract Rate Unchanged"
            rate_band_ver = h_item.get("rate_band_version") or "quantity-value-factor/v1"
            pricing_status = h_item.get("pricing_status") or "Contract Priced"
            measured_cum = to_decimal(h_item["cum_accepted_measured_qty"], label="Measured cum qty")
            is_var = cint(h_item.get("is_variation_item"))
            boq_structure = h_item.get("boq_structure")
            uom = h_item.get("uom")
            rev_ids_json = json.dumps(h_item.get("revision_ids") or [], sort_keys=True)
            pre_open_unavail = 1 if h_item.get("pre_opening_history_unavailable") else 0
            raw_nodes = h_item.get("evidence_nodes") or []
            stage_summary_parts = [
                f"{st.get('stage_code') or st.get('boq_item_stage')}: {st.get('cum_accepted_measured_qty')}"
                for st in (h_item.get("stage_breakdown") or ())
            ]
            split_summary = " / ".join(stage_summary_parts) if stage_summary_parts else "Direct Item"
        else:
            # Carried-forward skipped / post-certification omitted item (AD-01)
            factor = to_decimal(prev_row.factor or ONE, label="Factor")
            orig_qty = to_decimal(prev_row.original_qty)
            base_qty = orig_qty
            drawing_rev_qty = ZERO
            current_rev_qty = prior_cert_qty
            eff_approved_qty = prior_cert_qty
            unit_price = to_decimal(prev_row.applicable_rate)
            rate_bands = json.loads(prev_row.rate_bands_snapshot or "[]")
            rate_basis = prev_row.rate_basis_snapshot or "Omitted Carry-Forward"
            rate_band_ver = "quantity-value-bands/v2" if rate_bands else "quantity-value-factor/v1"
            pricing_status = "Commercially Approved"
            measured_cum = prior_cert_qty
            is_var = cint(frappe.db.get_value("BOQ Item", item_id, "is_variation_item") or 0)
            boq_structure = prev_row.boq_structure
            uom = prev_row.uom
            rev_ids_json = "[]"
            pre_open_unavail = 0
            raw_nodes = [
                {
                    "node_type": "BOQ Item",
                    "boq_item_stage": None,
                    "execution_node": None,
                    "location_ref": "",
                    "execution_node_path": "",
                    "stage_plan_status": "Omitted Carry-Forward",
                    "planned_qty": dec_str(eff_approved_qty),
                    "cum_accepted_measured_qty": dec_str(prior_cert_qty),
                    "opening_balance_qty": "0",
                    "late_accepted_qty": "0",
                    "percent_retention": dec_str(to_decimal(prev_row.progress_retention_pct)),
                    "retention_is_explicit": True,
                    "effective_retention_line_id": None,
                    "progress_measurement_ids": [],
                    "measurement_line_ids": [],
                    "measurement_dates": [],
                    "qs_acceptance_dates": [],
                }
            ]
            split_summary = "Carried-Forward Omitted Item"

        if item_id in caps_map:
            cap_qty = caps_map[item_id]
        elif cap_at_contract_qty:
            cap_qty = current_rev_qty if pricing_status == "Pending Pricing" else eff_approved_qty
        else:
            cap_qty = None

        target_k = min(measured_cum, cap_qty) if cap_qty is not None else measured_cum

        # Step A: Orthogonal rate-band valuation -> frozen L
        band_val = value_quantity_from_bands(
            target_k,
            rate_bands=rate_bands,
            contract_unit_price=unit_price,
            factor=factor,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        frozen_l = band_val["gross_value"]

        # Step B: AD-04 Contract Quantity Tolerance evaluation (never creates VOs)
        has_approved_vo_scope = bool(pricing_status == "Commercially Approved" and current_rev_qty > orig_qty)
        tol_res = evaluate_tolerance_ad04(
            original_qty=orig_qty,
            baseline_lock_qty=base_qty,
            revised_approved_qty=current_rev_qty,
            accepted_measured_cum_qty=measured_cum,
            target_certified_cum_qty=target_k,
            rate_bands=rate_bands,
            contract_unit_price=unit_price,
            factor=factor,
            policy=tol_cfg,
            approved_vo_covers_qty=has_approved_vo_scope,
            precision=precision,
            rounding_mode=rounding_mode,
        )

        # Step C: Three-Engine Rollup (A primary, B audit uncapped, C diagnostic) consuming frozen L
        engine_nodes = _build_engine_nodes_from_evidence(raw_nodes, factor=factor)
        rollup = compute_three_engine_item_rollup(
            nodes=engine_nodes,
            deduction_mode=deduction_mode,
            frozen_gross_l=frozen_l,
            cap_qty=cap_qty,
            default_reference_rate=band_val["effective_unit_rate"],
            default_factor=factor,
            precision=precision,
            rounding_mode=rounding_mode,
        )

        k_qty = rollup["certified_k"]
        p_net = rollup["net_p"]
        period_qty = k_qty - prior_cert_qty
        uncertified_wip = max(ZERO, measured_cum - k_qty)
        period_app_val = compute_period_movement(
            p_net,
            prior_app_val,
            precision=precision,
            rounding_mode=rounding_mode,
        )

        unit_count = max(1, cint(profile.unit_count))
        unit_qty = (
            (eff_approved_qty / Decimal(unit_count)) if cint(profile.priced_per_unit) else eff_approved_qty
        )

        cum_gross_before = round_currency(
            cum_gross_before + frozen_l, precision=precision, rounding_mode=rounding_mode
        )
        cum_progress_ded = round_currency(
            cum_progress_ded + rollup["deduction_n"], precision=precision, rounding_mode=rounding_mode
        )
        cum_net_after = round_currency(
            cum_net_after + p_net, precision=precision, rounding_mode=rounding_mode
        )

        if is_var:
            var_period_gross = round_currency(
                var_period_gross + period_app_val, precision=precision, rounding_mode=rounding_mode
            )
        else:
            orig_period_gross = round_currency(
                orig_period_gross + period_app_val, precision=precision, rounding_mode=rounding_mode
            )

        ipc_items.append(
            {
                "boq_item": item_id,
                "boq_structure": boq_structure,
                "uom": uom,
                "factor": dec_str(factor),
                "original_qty": dec_str(orig_qty),
                "drawing_revised_qty": dec_str(drawing_rev_qty) if drawing_rev_qty is not None else "0",
                "unit_quantity": dec_str(unit_qty),
                "unit_count": unit_count,
                "contractual_total_qty": dec_str(eff_approved_qty),
                "committee_cap_qty": dec_str(cap_qty) if cap_qty is not None else None,
                "committee_cap_applied": 1 if cap_qty is not None else 0,
                "applicable_rate": dec_str(band_val["effective_unit_rate"]),
                "contractual_total_value": dec_str(
                    round_currency(
                        eff_approved_qty * unit_price * factor,
                        precision=precision,
                        rounding_mode=rounding_mode,
                    )
                ),
                "planning_location_split_summary": split_summary,
                "accepted_measured_cum_qty": dec_str(measured_cum),
                "submitted_cum_qty": dec_str(k_qty),
                "prior_certified_cum_qty": dec_str(prior_cert_qty),
                "period_certified_qty": dec_str(period_qty),
                "current_certified_cum_qty": dec_str(k_qty),
                "uncertified_wip_qty": dec_str(uncertified_wip),
                "over_under_qty": dec_str(k_qty - eff_approved_qty),
                "percent_complete": dec_str((measured_cum / eff_approved_qty) * HUNDRED)
                if eff_approved_qty > ZERO
                else "0",
                "tolerance_reference_qty": dec_str(tol_res["tolerance_reference_qty"]),
                "tolerance_floor_qty": dec_str(tol_res["tolerance_floor_qty"]),
                "tolerance_ceiling_qty": dec_str(tol_res["tolerance_ceiling_qty"]),
                "within_tolerance_certifiable_qty": dec_str(tol_res["within_tolerance_certifiable_qty"]),
                "beyond_tolerance_exposure_qty": dec_str(tol_res["beyond_tolerance_exposure_qty"]),
                "vo_attention_required": 1 if tol_res["vo_attention_required"] else 0,
                "vo_attention_status": tol_res["vo_attention_status"],
                "value_at_contract_rate": dec_str(tol_res["value_at_contract_rate"]),
                "value_requiring_commercial_decision": dec_str(
                    tol_res["value_requiring_commercial_decision"]
                ),
                "rate_basis_snapshot": rate_basis,
                "rate_bands_snapshot": json.dumps(rate_bands, sort_keys=True),
                "prior_approved_cum_value": dec_str(prior_app_val),
                "gross_certified_value": dec_str(frozen_l),
                "progress_retention_pct": dec_str(rollup["progress_retention_pct"]),
                "deduction_value": dec_str(rollup["deduction_n"]),
                "net_value_after_deduction": dec_str(p_net),
                "system_calculated_value": dec_str(p_net),
                "submitted_value": dec_str(p_net),
                "owner_certified_value": dec_str(p_net),
                "approved_value": dec_str(p_net),
                "period_approved_value": dec_str(period_app_val),
                "uncapped_net_b": dec_str(rollup["uncapped_net_b"]),
                "capped_net_b": dec_str(rollup["capped_net_b"]),
                "cap_artifact": dec_str(rollup["cap_artifact"]),
                "rate_mix_signal": dec_str(rollup["rate_mix_signal"]),
                "total_variance": dec_str(rollup["total_variance"]),
                "m_effective": dec_str(rollup["m_effective"]) if rollup["m_effective"] is not None else None,
                "m_effective_undefined": 1 if rollup["m_effective_undefined"] else 0,
                "m_effective_reference_basis": rollup["m_effective_reference_basis"],
                "variance_qty": "0",
                "variance_value": "0",
                "negative_classification": "Quantity Movement" if period_qty < ZERO else "None",
                "pre_opening_history_unavailable": pre_open_unavail,
            }
        )

        for raw_node, node_res in zip(raw_nodes, rollup["node_results"], strict=True):
            snapshot_rows.append(
                {
                    "boq_item": item_id,
                    "node_type": node_res["node_type"],
                    "boq_item_stage": raw_node.get("boq_item_stage"),
                    "execution_breakdown_node_id": raw_node.get("execution_node"),
                    "location_ref": raw_node.get("location_ref") or "",
                    "wbs_path_snapshot": raw_node.get("execution_node_path") or "",
                    "stage_plan_status_snapshot": raw_node.get("stage_plan_status") or "Active",
                    "planned_qty": dec_str(to_decimal(raw_node.get("planned_qty"))),
                    "cum_accepted_qty": dec_str(node_res["executed_qty"]),
                    "opening_balance_qty": dec_str(to_decimal(raw_node.get("opening_balance_qty"))),
                    "late_accepted_qty": dec_str(to_decimal(raw_node.get("late_accepted_qty"))),
                    "percent_complete": dec_str(node_res["percent_complete"]),
                    "percent_retention": dec_str(node_res["percent_retention"]),
                    "retention_is_explicit": 1 if node_res["retention_is_explicit"] else 0,
                    "effective_retention_line_id": raw_node.get("effective_retention_line_id") or "",
                    "reference_rate": dec_str(node_res["reference_rate"]),
                    "reference_rate_is_explicit": 1
                    if (
                        raw_node["reference_rate_is_explicit"]
                        if "reference_rate_is_explicit" in raw_node
                        else raw_node.get("reference_rate") not in (None, "")
                    )
                    else 0,
                    "node_net_value_b": dec_str(node_res["node_net_value_b"]),
                    "progress_measurement_ids": json.dumps(
                        raw_node.get("progress_measurement_ids") or [], sort_keys=True
                    ),
                    "measurement_line_ids": json.dumps(raw_node.get("measurement_line_ids") or []),
                    "measurement_dates": json.dumps(raw_node.get("measurement_dates") or [], sort_keys=True),
                    "qs_acceptance_dates": json.dumps(
                        raw_node.get("qs_acceptance_dates") or [], sort_keys=True
                    ),
                    "cutoff_date": handoff["period_cutoff_date"],
                    "rate_band_version": rate_band_ver,
                    "revision_ids": rev_ids_json,
                    "source_response_hash": handoff["source_response_hash"],
                    "evidence_manifest_hash": handoff["evidence_manifest_hash"],
                }
            )

    prev_summary_cum = (
        {
            row.component_type: to_decimal(row.cumulative_current_amount)
            for row in (prev_ipc.financial_summary or ())
        }
        if prev_ipc
        else {}
    )
    prior_cum_net_payable = _apply_summary_adjustments(
        prev_summary_cum,
        approved_adjustments,
        prior_cum_net_payable=to_decimal(prev_ipc.cumulative_current_net_payable) if prev_ipc else ZERO,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    summary_rows: list[dict] = []
    for comp, direction in FINANCIAL_COMPONENT_SPECS:
        prev_cum = round_currency(
            prev_summary_cum.get(comp, ZERO), precision=precision, rounding_mode=rounding_mode
        )
        if comp == "Gross Certified Work (Original)":
            amt = orig_period_gross
        elif comp == "Gross Certified Work (Variations)":
            amt = var_period_gross
        elif comp == "Gross Certified Value (Total)":
            amt = round_currency(
                orig_period_gross + var_period_gross, precision=precision, rounding_mode=rounding_mode
            )
        else:
            amt = round_currency(ZERO, precision=precision, rounding_mode=rounding_mode)

        curr_cum = round_currency(prev_cum + amt, precision=precision, rounding_mode=rounding_mode)
        summary_rows.append(
            {
                "component_type": comp,
                "direction": direction,
                "system_calculated_amount": dec_str(amt),
                "owner_certified_amount": dec_str(amt),
                "approved_amount": dec_str(amt),
                "variance_amount": "0",
                "approval_status": "Pending",
                "cumulative_previous_amount": dec_str(prev_cum),
                "cumulative_current_amount": dec_str(curr_cum),
            }
        )

    period_net_work = round_currency(
        cum_net_after - prior_cum_net, precision=precision, rounding_mode=rounding_mode
    )
    curr_cum_net_payable = round_currency(
        prior_cum_net_payable + period_net_work, precision=precision, rounding_mode=rounding_mode
    )
    for row in summary_rows:
        if row["component_type"] == "Approved Net Payable":
            row["system_calculated_amount"] = dec_str(period_net_work)
            row["owner_certified_amount"] = dec_str(period_net_work)
            row["approved_amount"] = dec_str(period_net_work)
            row["cumulative_current_amount"] = dec_str(curr_cum_net_payable)

    return {
        "items": ipc_items,
        "measurement_snapshots": snapshot_rows,
        "financial_summary": summary_rows,
        "cumulative_gross_before_deductions": dec_str(cum_gross_before),
        "cumulative_progress_deductions": dec_str(cum_progress_ded),
        "cumulative_net_certified_work": dec_str(cum_net_after),
        "prior_cumulative_net_certified_work": dec_str(prior_cum_net),
        "period_net_certified_work": dec_str(period_net_work),
        "system_calculated_net_payable": dec_str(period_net_work),
        "submitted_net_payable": dec_str(period_net_work),
        "owner_certified_net_payable": dec_str(period_net_work),
        "approved_net_payable": dec_str(period_net_work),
        "cumulative_prior_net_payable": dec_str(prior_cum_net_payable),
        "cumulative_current_net_payable": dec_str(curr_cum_net_payable),
        "orig_period_gross": orig_period_gross,
        "var_period_gross": var_period_gross,
        "applied_adjustment_names": adj_state["applied_adjustment_names"],
    }


def _create_regular_ipc_doc_internal(
    *,
    user: str,
    header,
    prev_ipc,
    ipc_period_start: str,
    ipc_period_end: str,
    cutoff_date: str | None = None,
    committee_caps: dict | None = None,
    cap_at_contract_qty: bool = False,
    contract_certificate: str | None = None,
    supersedes_ipc: str | None = None,
    ipc_number_override: str | None = None,
    sequence_no_override: int | None = None,
):
    """Build and insert a regular Draft IPC Calculation from live handoff."""
    p_start = getdate(ipc_period_start)
    p_end = getdate(ipc_period_end)
    if p_end < p_start:
        frappe.throw(_("IPC Period End cannot precede IPC Period Start."), frappe.ValidationError)
    if cint(prev_ipc.is_opening_baseline) == 0 and p_start <= getdate(prev_ipc.ipc_period_end):
        frappe.throw(
            _("IPC Period Start ({0}) must be strictly after previous approved IPC period end ({1}).").format(
                p_start.isoformat(), prev_ipc.ipc_period_end
            ),
            frappe.ValidationError,
        )

    profile, tol_policy, _adv, _init_ret, _final_ret = _load_profile_and_policies(header.name)
    if profile.approval_state != "Active":
        frappe.throw(
            _("Contract Commercial Profile '{0}' must be Active before preparing an IPC.").format(
                profile.name
            ),
            frappe.ValidationError,
        )

    eff_cutoff = getdate(cutoff_date or ipc_period_end).isoformat()
    handoff = get_ipc_handoff_snapshot(header.name, eff_cutoff)
    computed = _build_ipc_rows_from_handoff(
        handoff=handoff,
        prev_ipc=prev_ipc,
        profile=profile,
        tol_policy=tol_policy,
        committee_caps=committee_caps,
        cap_at_contract_qty=cap_at_contract_qty,
    )
    computed_doc_fields = {
        k: v
        for k, v in computed.items()
        if k not in ("orig_period_gross", "var_period_gross", "applied_adjustment_names")
    }
    applied_adj_json = json.dumps(
        sorted(set(computed.get("applied_adjustment_names") or ())), ensure_ascii=False
    )

    next_seq = sequence_no_override if sequence_no_override is not None else (cint(prev_ipc.sequence_no) + 1)
    ipc_num = ipc_number_override or _format_ipc_number(profile.ipc_numbering_policy, header.name, next_seq)

    with _ipc_transition_context("__NEW_IPC__"):
        doc = frappe.get_doc(
            {
                "doctype": "IPC Calculation",
                "project": header.project,
                "boq_header": header.name,
                "commercial_profile": profile.name,
                "company": handoff["company"] or profile.company,
                "customer": handoff["customer"] or profile.customer,
                "currency": handoff["currency"] or profile.currency,
                "contract_certificate": contract_certificate,
                "ipc_number": ipc_num,
                "sequence_no": next_seq,
                "is_opening_baseline": 0,
                "previous_approved_ipc": prev_ipc.name,
                "supersedes_ipc": supersedes_ipc,
                "ipc_period_start": p_start.isoformat(),
                "ipc_period_end": p_end.isoformat(),
                "cutoff_date": handoff["period_cutoff_date"],
                "cutoff_end_timestamp": handoff["cutoff_end_timestamp"],
                "site_timezone": handoff["site_timezone"],
                "observed_at": handoff["observed_at"],
                "pre_opening_history_unavailable": 1 if handoff["pre_opening_history_unavailable"] else 0,
                "deduction_mode_snapshot": profile.deduction_mode or "none",
                "prices_include_vat_snapshot": cint(profile.prices_include_vat),
                "vat_rate_pct_snapshot": dec_str(to_decimal(profile.vat_rate_pct)),
                "vat_withholding_applies_snapshot": cint(profile.vat_withholding_applies),
                **_profile_vat_snapshots(profile),
                "rounding_precision_snapshot": cint(profile.rounding_precision or 2),
                "rounding_mode_snapshot": profile.rounding_mode or "ROUND_HALF_UP",
                "status": "Draft",
                "invoicing_status": "Pending Invoice",
                "source_response_snapshot": json.dumps(handoff, sort_keys=True, ensure_ascii=False),
                "source_response_hash": handoff["source_response_hash"],
                "evidence_manifest_hash": handoff["evidence_manifest_hash"],
                "prepared_by": user,
                "valuation_rule_version": IPC_VALUATION_RULE_VERSION,
                "applied_adjustment_names_json": applied_adj_json,
                **computed_doc_fields,
            }
        )
        doc.insert()
    return doc, computed


def prepare_ipc_calculation(
    boq_header: str,
    ipc_period_start: str,
    ipc_period_end: str,
    *,
    cutoff_date: str | None = None,
    committee_caps: dict | None = None,
    cap_at_contract_qty: bool = False,
):
    """Prepare a Draft regular ``IPC Calculation`` strictly under caller session authority."""
    user = _enforce_authenticated_active_user()
    if not is_enabled("enable_ipc_certification"):
        frappe.throw(
            _("Enable IPC Certification in Construction Settings before preparing IPCs."),
            frappe.ValidationError,
        )
    header = frappe.db.get_value("BOQ Header", boq_header, ["name", "project", "status"], as_dict=True)
    if not header:
        frappe.throw(_("BOQ Header {0} does not exist.").format(boq_header), frappe.DoesNotExistError)
    if header.status != "Locked":
        frappe.throw(_("BOQ Header must be Locked before preparing an IPC."), frappe.ValidationError)

    _enforce_ipc_project_access(user, header.project, header.name)
    if user != "Administrator" and not _has_explicit_role(
        user, IPC_PREPARER_ROLES | frozenset({"System Manager"})
    ):
        frappe.throw(_("Not permitted to prepare IPC Calculations."), frappe.PermissionError)

    existing_chain = _lock_ipc_chain(header.name)
    for row in existing_chain:
        if row.status in OPEN_IPC_STATUSES:
            frappe.throw(
                _("An open IPC Calculation ({0} — {1}) already exists for BOQ Header '{2}'.").format(
                    row.name, row.status, header.name
                ),
                frappe.ValidationError,
            )

    prev_ipc = _previous_approved_ipc_doc(header.name)
    if not prev_ipc:
        frappe.throw(
            _("An approved/locked IPC-000 opening baseline is required before preparing IPC-001."),
            frappe.ValidationError,
        )

    doc, _computed = _create_regular_ipc_doc_internal(
        user=user,
        header=header,
        prev_ipc=prev_ipc,
        ipc_period_start=ipc_period_start,
        ipc_period_end=ipc_period_end,
        cutoff_date=cutoff_date,
        committee_caps=committee_caps,
        cap_at_contract_qty=cap_at_contract_qty,
    )
    return doc


def refresh_draft_ipc(
    ipc_name: str,
    *,
    committee_caps: dict | None = None,
    cap_at_contract_qty: bool = False,
):
    """Refresh a Draft regular IPC from live caller-session handoff."""
    user = _enforce_authenticated_active_user()
    doc = frappe.get_doc("IPC Calculation", ipc_name)
    _enforce_standalone_ipc_not_contract_bound(doc, "refresh_draft_ipc")
    _enforce_ipc_project_access(user, doc.project, doc.boq_header)
    if cint(doc.is_opening_baseline) == 1:
        frappe.throw(_("Opening Baseline IPC-000 cannot be refreshed from progress handoff."))
    if doc.status != "Draft":
        frappe.throw(_("Only Draft IPC Calculations can be refreshed."), frappe.ValidationError)

    _lock_ipc_chain(doc.boq_header)
    doc = frappe.get_doc("IPC Calculation", ipc_name)
    prev_ipc = frappe.get_doc("IPC Calculation", doc.previous_approved_ipc)
    profile, tol_policy, _adv, _init_ret, _final_ret = _load_profile_and_policies(doc.boq_header)
    eff_cutoff = getdate(doc.cutoff_date or doc.ipc_period_end).isoformat()
    handoff = get_ipc_handoff_snapshot(doc.boq_header, eff_cutoff)
    computed = _build_ipc_rows_from_handoff(
        handoff=handoff,
        prev_ipc=prev_ipc,
        profile=profile,
        tol_policy=tol_policy,
        committee_caps=committee_caps,
        cap_at_contract_qty=cap_at_contract_qty,
    )

    with _ipc_transition_context(doc.name):
        doc.cutoff_end_timestamp = handoff["cutoff_end_timestamp"]
        doc.site_timezone = handoff["site_timezone"]
        doc.observed_at = handoff["observed_at"]
        doc.pre_opening_history_unavailable = 1 if handoff["pre_opening_history_unavailable"] else 0
        doc.source_response_snapshot = json.dumps(handoff, sort_keys=True, ensure_ascii=False)
        doc.source_response_hash = handoff["source_response_hash"]
        doc.evidence_manifest_hash = handoff["evidence_manifest_hash"]
        doc.deduction_mode_snapshot = profile.deduction_mode or "none"
        doc.prices_include_vat_snapshot = cint(profile.prices_include_vat)
        doc.vat_rate_pct_snapshot = dec_str(to_decimal(profile.vat_rate_pct))
        doc.vat_withholding_applies_snapshot = cint(profile.vat_withholding_applies)
        doc.rounding_precision_snapshot = cint(profile.rounding_precision or 2)
        doc.rounding_mode_snapshot = profile.rounding_mode or "ROUND_HALF_UP"
        doc.set("items", computed["items"])
        doc.set("measurement_snapshots", computed["measurement_snapshots"])
        doc.set("financial_summary", computed["financial_summary"])
        for field in (
            "cumulative_gross_before_deductions",
            "cumulative_progress_deductions",
            "cumulative_net_certified_work",
            "prior_cumulative_net_certified_work",
            "period_net_certified_work",
            "system_calculated_net_payable",
            "submitted_net_payable",
            "owner_certified_net_payable",
            "approved_net_payable",
            "cumulative_prior_net_payable",
            "cumulative_current_net_payable",
        ):
            doc.set(field, computed[field])
        doc.save()
    return doc


def submit_ipc_for_certification(ipc_name: str):
    """Freeze source snapshot & submitted claim and transition ``Draft -> Submitted for Certification``."""
    user = _enforce_authenticated_active_user()
    doc = frappe.get_doc("IPC Calculation", ipc_name)
    _enforce_standalone_ipc_not_contract_bound(doc, "submit_ipc_for_certification")
    _enforce_ipc_project_access(user, doc.project, doc.boq_header)
    if user != "Administrator" and not _has_explicit_role(
        user, IPC_PREPARER_ROLES | frozenset({"System Manager"})
    ):
        frappe.throw(_("Not permitted to submit IPC Calculations."), frappe.PermissionError)

    _lock_ipc_chain(doc.boq_header)
    doc = frappe.get_doc("IPC Calculation", ipc_name)
    if doc.status != "Draft":
        frappe.throw(_("Only Draft IPC Calculations can be submitted for certification."))
    if cint(doc.is_opening_baseline) == 1:
        frappe.throw(_("Use lock_opening_baseline_ipc for IPC-000."))

    profile, _tol, _adv, _init_ret, _final_ret = _load_profile_and_policies(doc.boq_header)
    if profile.approval_state != "Active":
        frappe.throw(_("Contract Commercial Profile must be Active before submitting an IPC."))

    if (
        cint(doc.pre_opening_history_unavailable) == 1
        and cint(profile.require_pre_opening_exception_note) == 1
        and not (doc.pre_opening_exception_note or "").strip()
    ):
        frappe.throw(
            _(
                "Pre-Opening Exception Note is required because pre_opening_history_unavailable is flagged (FD-13)."
            ),
            frappe.ValidationError,
        )

    with _ipc_transition_context(doc.name):
        doc.status = "Submitted for Certification"
        doc.submitted_by = user
        doc.submitted_on = str(now_datetime())
        doc.submitted_net_payable = dec_str(to_decimal(doc.system_calculated_net_payable))
        for row in doc.items or ():
            row.submitted_cum_qty = dec_str(to_decimal(row.current_certified_cum_qty))
            row.submitted_value = dec_str(to_decimal(row.system_calculated_value))
        doc.save()
    return doc


def return_ipc_to_draft(ipc_name: str, *, reason: str):
    """Return a submitted or consultant-recorded IPC back to ``Draft`` via ``Returned``."""
    user = _enforce_authenticated_active_user()
    if not (reason or "").strip():
        frappe.throw(_("A Return Reason is required."), frappe.ValidationError)
    doc = frappe.get_doc("IPC Calculation", ipc_name)
    _enforce_standalone_ipc_not_contract_bound(doc, "return_ipc_to_draft")
    _enforce_ipc_project_access(user, doc.project, doc.boq_header)
    if user != "Administrator" and not _has_explicit_role(
        user, COMMERCIAL_APPROVER_ROLES | frozenset({"QS Engineer", "System Manager"})
    ):
        frappe.throw(_("Not permitted to return IPC Calculations."), frappe.PermissionError)

    _lock_ipc_chain(doc.boq_header)
    doc = frappe.get_doc("IPC Calculation", ipc_name)
    if doc.status not in (
        "Submitted for Certification",
        "Consultant Signed — Pending Commercial Approval",
        "Pending Reconciliation",
    ):
        frappe.throw(_("Cannot return IPC Calculation from status '{0}'.").format(doc.status))

    with _ipc_transition_context(doc.name):
        doc.status = "Draft"
        doc.return_reason = reason.strip()
        doc.save()
    return doc


def _enforce_standalone_ipc_not_contract_bound(doc, action_label: str) -> None:
    if doc.get("contract_certificate"):
        frappe.throw(
            _(
                "IPC Calculation '{0}' belongs to Contract Certificate '{1}'; execute '{2}' through the Contract Certificate workflow."
            ).format(doc.name, doc.contract_certificate, action_label),
            frappe.ValidationError,
        )


def _reconcile_ipc_items_from_overrides(
    doc,
    *,
    item_overrides: list[dict] | None,
    tol_cfg: dict,
    precision: int,
    rounding_mode: str,
    deduction_mode: str,
) -> dict:
    """Reconcile BOQ-Item overrides & three-engine diagnostics, preserving frozen per-node rates."""
    handoff = json.loads(doc.source_response_snapshot or "{}")
    handoff_by_item = {row["boq_item"]: row for row in (handoff.get("items") or ())}
    item_ov_map = {row["boq_item"]: row for row in (item_overrides or ())}
    frozen_snapshot_rates = {
        (snap.boq_item, snap.boq_item_stage or "", snap.location_ref or ""): snap.reference_rate
        for snap in (doc.measurement_snapshots or ())
        if cint(snap.get("reference_rate_is_explicit")) == 1 and snap.get("reference_rate") not in (None, "")
    }

    orig_period_gross = ZERO
    var_period_gross = ZERO
    cum_gross_before = ZERO
    cum_progress_ded = ZERO
    cum_net_after = ZERO
    updated_snapshots: dict[tuple[str, str, str], tuple[str, str]] = {}

    for row in doc.items or ():
        ov = item_ov_map.get(row.boq_item) or {}
        h_item = handoff_by_item.get(row.boq_item) or {}
        factor = to_decimal(row.factor or ONE)
        rate_bands = json.loads(row.rate_bands_snapshot or "[]")
        unit_price = to_decimal(row.applicable_rate)
        measured_cum = to_decimal(row.accepted_measured_cum_qty)
        prior_cert_qty = to_decimal(row.prior_certified_cum_qty)
        prior_app_val = to_decimal(row.prior_approved_cum_value)

        was_capped = cint(row.get("committee_cap_applied")) == 1
        cap_cleared = False
        if "committee_cap_qty" in ov:
            if ov["committee_cap_qty"] is not None and ov["committee_cap_qty"] != "":
                cap_qty = to_decimal(ov["committee_cap_qty"], label="Committee cap qty")
                row.committee_cap_qty = dec_str(cap_qty)
                row.committee_cap_applied = 1
            else:
                cap_qty = None
                row.committee_cap_qty = None
                row.committee_cap_applied = 0
                cap_cleared = was_capped
        elif was_capped and row.committee_cap_qty not in (None, ""):
            cap_qty = to_decimal(row.committee_cap_qty)
        else:
            cap_qty = None

        if ov.get("current_certified_cum_qty") is not None and ov.get("current_certified_cum_qty") != "":
            target_k = to_decimal(ov["current_certified_cum_qty"], label="Current certified cum qty")
            if cap_qty is not None:
                target_k = min(target_k, cap_qty)
        elif cap_qty is not None:
            target_k = min(measured_cum, cap_qty)
        elif cap_cleared:
            target_k = measured_cum
        else:
            target_k = to_decimal(row.current_certified_cum_qty)

        band_val = value_quantity_from_bands(
            target_k,
            rate_bands=rate_bands,
            contract_unit_price=unit_price,
            factor=factor,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        frozen_l = band_val["gross_value"]

        raw_nodes = h_item.get("evidence_nodes") or []
        engine_nodes = _build_engine_nodes_from_evidence(
            raw_nodes,
            factor=factor,
            frozen_snapshot_rates=frozen_snapshot_rates,
            boq_item=row.boq_item,
        )
        rollup = compute_three_engine_item_rollup(
            nodes=engine_nodes,
            deduction_mode=deduction_mode,
            frozen_gross_l=frozen_l,
            cap_qty=target_k if raw_nodes else None,
            default_reference_rate=band_val["effective_unit_rate"],
            default_factor=factor,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        for n_raw, n_res in zip(raw_nodes, rollup["node_results"], strict=True):
            updated_snapshots[
                (row.boq_item, n_raw.get("boq_item_stage") or "", n_raw.get("location_ref") or "")
            ] = (dec_str(n_res["reference_rate"]), dec_str(n_res["node_net_value_b"]))

        eff_approved_qty = to_decimal(row.contractual_total_qty)
        pricing_status = h_item.get("pricing_status") or "Contract Priced"
        current_rev_qty = to_decimal(
            h_item.get("current_revised_qty")
            if h_item.get("current_revised_qty") is not None
            else row.contractual_total_qty
        )
        tol_res = evaluate_tolerance_ad04(
            original_qty=to_decimal(row.original_qty),
            baseline_lock_qty=to_decimal(h_item.get("baseline_lock_qty") or row.original_qty),
            revised_approved_qty=current_rev_qty,
            accepted_measured_cum_qty=measured_cum,
            target_certified_cum_qty=target_k,
            rate_bands=rate_bands,
            contract_unit_price=unit_price,
            factor=factor,
            policy=tol_cfg,
            approved_vo_covers_qty=bool(
                pricing_status == "Commercially Approved" and current_rev_qty > to_decimal(row.original_qty)
            ),
            authorized_provisional_rate=ov.get("authorized_provisional_rate"),
            allow_owner_override=bool(
                (ov.get("override_reason_code") or row.override_reason_code)
                and (ov.get("override_reason") or row.override_reason)
            ),
            precision=precision,
            rounding_mode=rounding_mode,
        )

        computed_p = rollup["net_p"]
        own_val = (
            round_currency(ov["owner_certified_value"], precision=precision, rounding_mode=rounding_mode)
            if ov.get("owner_certified_value") is not None
            else (
                round_currency(ov["approved_value"], precision=precision, rounding_mode=rounding_mode)
                if ov.get("approved_value") is not None
                else computed_p
            )
        )
        app_val = (
            round_currency(ov["approved_value"], precision=precision, rounding_mode=rounding_mode)
            if ov.get("approved_value") is not None
            else own_val
        )

        period_qty = target_k - prior_cert_qty
        period_app_val = compute_period_movement(
            app_val, prior_app_val, precision=precision, rounding_mode=rounding_mode
        )
        sys_val = to_decimal(row.system_calculated_value)
        sub_qty = to_decimal(row.submitted_cum_qty)
        var_qty = target_k - sub_qty
        var_val = round_currency(app_val - sys_val, precision=precision, rounding_mode=rounding_mode)

        row.current_certified_cum_qty = dec_str(target_k)
        row.period_certified_qty = dec_str(period_qty)
        row.uncertified_wip_qty = dec_str(max(ZERO, measured_cum - target_k))
        row.over_under_qty = dec_str(target_k - eff_approved_qty)
        row.gross_certified_value = dec_str(frozen_l)
        row.progress_retention_pct = dec_str(rollup["progress_retention_pct"])
        row.deduction_value = dec_str(rollup["deduction_n"])
        row.net_value_after_deduction = dec_str(computed_p)
        row.owner_certified_value = dec_str(own_val)
        row.approved_value = dec_str(app_val)
        row.period_approved_value = dec_str(period_app_val)
        row.variance_qty = dec_str(var_qty)
        row.variance_value = dec_str(var_val)

        if raw_nodes:
            row.uncapped_net_b = dec_str(rollup["uncapped_net_b"])
            row.capped_net_b = dec_str(rollup["capped_net_b"])
            row.cap_artifact = dec_str(rollup["cap_artifact"])
            row.rate_mix_signal = dec_str(rollup["rate_mix_signal"])
            row.total_variance = dec_str(rollup["total_variance"])
            row.m_effective = dec_str(rollup["m_effective"]) if rollup["m_effective"] is not None else None
            row.m_effective_undefined = 1 if rollup["m_effective_undefined"] else 0

        row.within_tolerance_certifiable_qty = dec_str(tol_res["within_tolerance_certifiable_qty"])
        row.beyond_tolerance_exposure_qty = dec_str(tol_res["beyond_tolerance_exposure_qty"])
        row.vo_attention_required = 1 if tol_res["vo_attention_required"] else 0
        row.vo_attention_status = tol_res["vo_attention_status"]
        row.value_at_contract_rate = dec_str(tol_res["value_at_contract_rate"])
        row.value_requiring_commercial_decision = dec_str(tol_res["value_requiring_commercial_decision"])

        for manual_field in ("measurement_book_no", "measurement_page", "owner_note_no"):
            if manual_field in ov:
                row.set(manual_field, ov[manual_field])
        if "override_reason_code" in ov:
            row.override_reason_code = ov["override_reason_code"]
        if "override_reason" in ov:
            row.override_reason = ov["override_reason"]
        if "supporting_evidence" in ov:
            row.supporting_evidence = ov["supporting_evidence"]
        if "negative_classification" in ov:
            row.negative_classification = ov["negative_classification"]

        has_override_reason = bool(
            (row.override_reason_code or "").strip() and (row.override_reason or "").strip()
        )
        if (var_qty != ZERO or var_val != ZERO) and not has_override_reason:
            frappe.throw(
                _(
                    "Item '{0}' has an override variance (qty {1}, value {2}); override_reason_code and override_reason are required."
                ).format(row.boq_item, dec_str(var_qty), dec_str(var_val)),
                frappe.ValidationError,
            )
        if cap_qty is None and target_k != measured_cum and not has_override_reason:
            frappe.throw(
                _(
                    "Item '{0}' certifies qty {1} without an active committee cap while accepted measured qty is {2}; override_reason_code and override_reason are required."
                ).format(row.boq_item, dec_str(target_k), dec_str(measured_cum)),
                frappe.ValidationError,
            )
        if period_qty < ZERO or period_app_val < ZERO:
            if (row.negative_classification or "None") not in D12_NEGATIVE_CLASSIFICATIONS:
                frappe.throw(
                    _("Item '{0}' has negative period movement; negative_classification is required.").format(
                        row.boq_item
                    ),
                    frappe.ValidationError,
                )

        cum_gross_before = round_currency(
            cum_gross_before + frozen_l, precision=precision, rounding_mode=rounding_mode
        )
        cum_progress_ded = round_currency(
            cum_progress_ded + rollup["deduction_n"], precision=precision, rounding_mode=rounding_mode
        )
        cum_net_after = round_currency(
            cum_net_after + app_val, precision=precision, rounding_mode=rounding_mode
        )
        is_var = cint(
            h_item.get("is_variation_item")
            or frappe.db.get_value("BOQ Item", row.boq_item, "is_variation_item")
            or 0
        )
        if is_var:
            var_period_gross = round_currency(
                var_period_gross + period_app_val, precision=precision, rounding_mode=rounding_mode
            )
        else:
            orig_period_gross = round_currency(
                orig_period_gross + period_app_val, precision=precision, rounding_mode=rounding_mode
            )

    for snap in doc.measurement_snapshots or ():
        s_key = (snap.boq_item, snap.boq_item_stage or "", snap.location_ref or "")
        if s_key in updated_snapshots:
            ref_rate_str, net_b_str = updated_snapshots[s_key]
            snap.reference_rate = ref_rate_str
            snap.node_net_value_b = net_b_str

    has_item_reasons = any(
        (r.override_reason_code or "").strip() and (r.override_reason or "").strip()
        for r in (doc.items or ())
    )
    return {
        "orig_period_gross": orig_period_gross,
        "var_period_gross": var_period_gross,
        "cum_gross_before": cum_gross_before,
        "cum_progress_ded": cum_progress_ded,
        "cum_net_after": cum_net_after,
        "has_item_reasons": has_item_reasons,
    }


def _reconcile_summary_bridge_rows(
    existing_summary_rows,
    *,
    orig_period_gross: Decimal,
    var_period_gross: Decimal,
    summary_overrides: list[dict] | None,
    prices_include_vat: bool,
    vat_withholding_applies: bool,
    advance_remaining_before: Decimal | None,
    prior_cum_net_payable: Decimal,
    system_net_payable: Decimal,
    net_override_reason_code: str | None,
    net_override_reason: str | None,
    doc_net_override_reason_code: str | None,
    doc_net_override_reason: str | None,
    has_item_reasons: bool,
    precision: int,
    rounding_mode: str,
    header_summaries: list[dict] | None = None,
) -> dict:
    """Reconcile Manual Verified Summary bridge (optionally across aggregated SA/TA headers)."""
    sum_ov_map = {row["component_type"]: row for row in (summary_overrides or ())}
    summary_dicts = []
    for row in existing_summary_rows or ():
        comp = row.component_type
        sov = sum_ov_map.get(comp) or {}
        if comp == "Gross Certified Work (Original)":
            own_amt = orig_period_gross
            app_amt = orig_period_gross
        elif comp == "Gross Certified Work (Variations)":
            own_amt = var_period_gross
            app_amt = var_period_gross
        elif comp == "Gross Certified Value (Total)":
            own_amt = round_currency(
                orig_period_gross + var_period_gross, precision=precision, rounding_mode=rounding_mode
            )
            app_amt = own_amt
        elif comp == "Approved Net Payable":
            own_amt = ZERO
            app_amt = ZERO
        else:
            own_amt = to_decimal(
                sov.get("owner_certified_amount", row.owner_certified_amount),
                label=f"{comp} owner amount",
            )
            app_amt = to_decimal(
                sov.get("approved_amount", sov.get("owner_certified_amount", row.approved_amount)),
                label=f"{comp} approved amount",
            )
        summary_dicts.append(
            {
                "component_type": comp,
                "direction": row.direction or FINANCIAL_COMPONENT_DIRECTIONS[comp],
                "system_calculated_amount": row.system_calculated_amount,
                "owner_certified_amount": own_amt,
                "approved_amount": app_amt,
                "variance_reason_code": sov.get("variance_reason_code", row.variance_reason_code),
                "variance_reason": sov.get("variance_reason", row.variance_reason),
                "supporting_evidence": sov.get("supporting_evidence", row.supporting_evidence),
                "approval_status": sov.get("approval_status", "Verified"),
                "cumulative_previous_amount": row.cumulative_previous_amount,
                "allow_unexplained_variance": comp
                in (
                    "Gross Certified Work (Original)",
                    "Gross Certified Work (Variations)",
                    "Gross Certified Value (Total)",
                    "Approved Net Payable",
                ),
            }
        )

    if header_summaries is not None:
        agg = aggregate_contract_period_headers(
            header_summaries,
            financial_rows=summary_dicts,
            prices_include_vat=prices_include_vat,
            vat_withholding_applies=vat_withholding_applies,
            advance_remaining_before=advance_remaining_before,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        bridge = agg["bridge"]
    else:
        agg = None
        bridge = validate_financial_summary_bridge(
            summary_dicts,
            prices_include_vat=prices_include_vat,
            vat_withholding_applies=vat_withholding_applies,
            advance_remaining_before=advance_remaining_before,
            precision=precision,
            rounding_mode=rounding_mode,
        )

    computed_net = bridge["computed_net_payable"]
    owner_add = ZERO
    owner_ded = ZERO
    for r in bridge["rows"]:
        if r["direction"] == "Addition":
            owner_add += to_decimal(r["owner_certified_amount"])
        elif r["direction"] == "Deduction":
            owner_ded += to_decimal(r["owner_certified_amount"])
    owner_net = round_currency(owner_add - owner_ded, precision=precision, rounding_mode=rounding_mode)
    curr_cum_net_payable = round_currency(
        prior_cum_net_payable + computed_net, precision=precision, rounding_mode=rounding_mode
    )
    net_override_amt = round_currency(
        computed_net - owner_net,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    has_summary_reasons = any(
        (r.get("variance_reason_code") or "").strip() and (r.get("variance_reason") or "").strip()
        for r in bridge["rows"]
    )
    if (
        net_override_amt != ZERO
        and not has_item_reasons
        and not has_summary_reasons
        and not (
            (net_override_reason_code or doc_net_override_reason_code or "").strip()
            and (net_override_reason or doc_net_override_reason or "").strip()
        )
    ):
        frappe.throw(
            _(
                "Net Override Reason Code and Net Override Reason are required when approved net diverges from owner certified net."
            ),
            frappe.ValidationError,
        )

    final_summary_rows = []
    for r in bridge["rows"]:
        if r["component_type"] == "Approved Net Payable":
            r = {
                **r,
                "owner_certified_amount": owner_net,
                "approved_amount": computed_net,
                "variance_amount": net_override_amt,
                "cumulative_current_amount": curr_cum_net_payable,
            }
        final_summary_rows.append(
            {
                "component_type": r["component_type"],
                "direction": r["direction"],
                "system_calculated_amount": dec_str(to_decimal(r["system_calculated_amount"])),
                "owner_certified_amount": dec_str(to_decimal(r["owner_certified_amount"])),
                "approved_amount": dec_str(to_decimal(r["approved_amount"])),
                "variance_amount": dec_str(to_decimal(r["variance_amount"])),
                "variance_reason_code": r.get("variance_reason_code") or "",
                "variance_reason": r.get("variance_reason") or "",
                "supporting_evidence": r.get("supporting_evidence") or "",
                "approval_status": r.get("approval_status") or "Verified",
                "cumulative_previous_amount": dec_str(to_decimal(r["cumulative_previous_amount"])),
                "cumulative_current_amount": dec_str(to_decimal(r["cumulative_current_amount"])),
            }
        )

    return {
        "agg": agg,
        "bridge": bridge,
        "computed_net": computed_net,
        "owner_net": owner_net,
        "curr_cum_net_payable": curr_cum_net_payable,
        "net_override_amt": net_override_amt,
        "final_summary_rows": final_summary_rows,
    }


def _enforce_ipc_items_ad04_before_approval(
    doc, *, tol_cfg: dict, precision: int, rounding_mode: str
) -> None:
    handoff = json.loads(doc.source_response_snapshot or "{}")
    handoff_by_item = {row["boq_item"]: row for row in (handoff.get("items") or ())}
    for row in doc.items or ():
        h_item = handoff_by_item.get(row.boq_item) or {}
        pricing_status = h_item.get("pricing_status") or "Contract Priced"
        current_rev_qty = to_decimal(
            h_item.get("current_revised_qty")
            if h_item.get("current_revised_qty") is not None
            else row.contractual_total_qty
        )
        has_override_audit = bool(
            (row.override_reason_code or "").strip() and (row.override_reason or "").strip()
        )
        tol_res = evaluate_tolerance_ad04(
            original_qty=to_decimal(row.original_qty),
            baseline_lock_qty=to_decimal(h_item.get("baseline_lock_qty") or row.original_qty),
            revised_approved_qty=current_rev_qty,
            accepted_measured_cum_qty=to_decimal(row.accepted_measured_cum_qty),
            target_certified_cum_qty=to_decimal(row.current_certified_cum_qty),
            rate_bands=json.loads(row.rate_bands_snapshot or "[]"),
            contract_unit_price=to_decimal(row.applicable_rate),
            factor=to_decimal(row.factor or ONE),
            policy=tol_cfg,
            approved_vo_covers_qty=bool(
                pricing_status == "Commercially Approved" and current_rev_qty > to_decimal(row.original_qty)
            ),
            allow_owner_override=has_override_audit,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        if not tol_res["can_certify_target_qty"]:
            frappe.throw(
                _("Item '{0}': {1}").format(row.boq_item, tol_res["certification_gate_reason"]),
                frappe.ValidationError,
            )


def record_consultant_certification(
    ipc_name: str,
    *,
    owner_ipc_reference: str,
    owner_ipc_document: str,
    consultant_certified_date: str,
    item_overrides: list[dict] | None = None,
    summary_overrides: list[dict] | None = None,
    net_override_reason_code: str | None = None,
    net_override_reason: str | None = None,
):
    """Record external signed owner certificate PDF (SHA-256) and reconciled owner/approved values.

    NEVER auto-approves ``Commercial Approved`` (AD-02). Preserves ``system_calculated_*`` intact.
    """
    user = _enforce_authenticated_active_user()
    doc = frappe.get_doc("IPC Calculation", ipc_name)
    _enforce_standalone_ipc_not_contract_bound(doc, "record_consultant_certification")
    _enforce_ipc_project_access(user, doc.project, doc.boq_header)
    if user != "Administrator" and not _has_explicit_role(
        user, IPC_PREPARER_ROLES | frozenset({"System Manager"})
    ):
        frappe.throw(_("Not permitted to record external consultant certification."), frappe.PermissionError)
    if not (owner_ipc_reference or "").strip():
        frappe.throw(_("Owner IPC Reference is required."), frappe.ValidationError)
    if not consultant_certified_date:
        frappe.throw(_("Consultant Certified Date is required."), frappe.ValidationError)

    _lock_ipc_chain(doc.boq_header)
    doc = frappe.get_doc("IPC Calculation", ipc_name)
    if doc.status not in ("Submitted for Certification", "Consultant Signed — Pending Commercial Approval"):
        frappe.throw(
            _("Consultant certification can only be recorded after 'Submitted for Certification'."),
            frappe.ValidationError,
        )

    file_doc = validate_private_pdf_attachment(
        owner_ipc_document,
        "IPC Calculation",
        doc.name,
        require_present=True,
        label=_("Owner Signed IPC Document"),
    )
    pdf_sha256 = compute_file_sha256(file_doc)

    profile, tol_policy, adv_policy, _init_ret, _final_ret = _load_profile_and_policies(doc.boq_header)
    precision = cint(doc.rounding_precision_snapshot or profile.rounding_precision or 2)
    rounding_mode = doc.rounding_mode_snapshot or profile.rounding_mode or "ROUND_HALF_UP"
    deduction_mode = doc.deduction_mode_snapshot or profile.deduction_mode or "none"
    tol_cfg = _tolerance_policy_dict(tol_policy)

    rec = _reconcile_ipc_items_from_overrides(
        doc,
        item_overrides=item_overrides,
        tol_cfg=tol_cfg,
        precision=precision,
        rounding_mode=rounding_mode,
        deduction_mode=deduction_mode,
    )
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

    prior_cum_net = to_decimal(doc.prior_cumulative_net_certified_work)
    period_net_work = round_currency(
        rec["cum_net_after"] - prior_cum_net, precision=precision, rounding_mode=rounding_mode
    )
    computed_net = bridge_res["computed_net"]
    next_status = (
        "Pending Reconciliation" if computed_net < ZERO else "Consultant Signed — Pending Commercial Approval"
    )
    with _ipc_transition_context(doc.name):
        doc.owner_ipc_reference = owner_ipc_reference.strip()
        doc.owner_ipc_document = file_doc.file_url
        doc.owner_ipc_document_hash = pdf_sha256
        doc.consultant_certified_date = getdate(consultant_certified_date).isoformat()
        doc.consultant_recorded_by = user
        doc.consultant_recorded_on = str(now_datetime())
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
        doc.status = next_status
        doc.save()
    return doc


def record_negative_reconciliation_stamp(ipc_name: str, role_type: str):
    """Record independent QS / Commercial / Finance sign-off on ``Pending Reconciliation`` IPC (DEC-09)."""
    user = _enforce_authenticated_active_user()
    role_key = (role_type or "").strip()
    if role_key not in ("QS", "Commercial", "Finance"):
        frappe.throw(_("role_type must be one of QS, Commercial, or Finance."))

    doc = frappe.get_doc("IPC Calculation", ipc_name)
    _enforce_standalone_ipc_not_contract_bound(doc, "record_negative_reconciliation_stamp")
    _enforce_ipc_project_access(user, doc.project, doc.boq_header)
    if doc.status != "Pending Reconciliation":
        frappe.throw(_("Reconciliation stamps apply only to Pending Reconciliation IPCs."))

    if role_key == "QS":
        if not _has_explicit_role(user, frozenset({"QS Engineer"})):
            frappe.throw(
                _("Explicit QS Engineer role is required for QS reconciliation stamp."),
                frappe.PermissionError,
            )
    elif role_key == "Commercial":
        if not _has_explicit_role(user, COMMERCIAL_APPROVER_ROLES):
            frappe.throw(
                _("Explicit Contracts Manager or Construction Owner role is required."),
                frappe.PermissionError,
            )
    else:
        if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
            frappe.throw(
                _("Explicit Accountant or Accounts Manager role is required."), frappe.PermissionError
            )

    _lock_ipc_chain(doc.boq_header)
    doc = frappe.get_doc("IPC Calculation", ipc_name)
    frappe.has_permission("IPC Calculation", "read", doc=doc, user=user, throw=True)
    now_str = str(now_datetime())
    with _ipc_transition_context(doc.name):
        if role_key == "QS":
            if doc.commercial_approver == user or doc.finance_verified_by == user:
                frappe.throw(
                    _("Segregation of Duties violation across negative reconciliation stamps."),
                    frappe.PermissionError,
                )
            doc.qs_reconciled_by = user
            doc.qs_reconciled_on = now_str
        elif role_key == "Commercial":
            if doc.qs_reconciled_by == user or doc.finance_verified_by == user:
                frappe.throw(
                    _("Segregation of Duties violation across negative reconciliation stamps."),
                    frappe.PermissionError,
                )
            doc.commercial_approver = user
            doc.commercial_approval_time = now_str
        else:
            if doc.qs_reconciled_by == user or doc.commercial_approver == user:
                frappe.throw(
                    _("Segregation of Duties violation across negative reconciliation stamps."),
                    frappe.PermissionError,
                )
            doc.finance_verified_by = user
            doc.finance_verified_on = now_str
        doc.save(ignore_permissions=(role_key == "Finance"))
    return doc


def approve_ipc_commercial(ipc_name: str):
    """Independently approve IPC -> ``Commercial Approved``, freezing snapshots & updating rollups."""
    user = _enforce_authenticated_active_user()
    if not _has_explicit_role(user, COMMERCIAL_APPROVER_ROLES):
        frappe.throw(
            _("Only an explicit Contracts Manager or Construction Owner can grant Commercial Approval."),
            frappe.PermissionError,
        )

    doc = frappe.get_doc("IPC Calculation", ipc_name)
    _enforce_standalone_ipc_not_contract_bound(doc, "approve_ipc_commercial")
    _enforce_ipc_project_access(user, doc.project, doc.boq_header)
    _lock_ipc_chain(doc.boq_header)
    doc = frappe.get_doc("IPC Calculation", ipc_name)

    if doc.status == "Commercial Approved":
        if _verify_approved_snapshot_hash(doc, is_contract_cert=False):
            return doc
        frappe.throw(
            _("IPC Calculation '{0}' was modified or superseded concurrently. Reload and inspect.").format(
                doc.name
            ),
            frappe.ValidationError,
        )

    if doc.status not in ("Consultant Signed — Pending Commercial Approval", "Pending Reconciliation"):
        frappe.throw(
            _("IPC Calculation must be Consultant Signed before Commercial Approval (current: {0}).").format(
                doc.status
            ),
            frappe.ValidationError,
        )

    # Hard non-bypass SoD (AD-02, §4.2) — applies equally to Administrator
    prior_actors = {a for a in (doc.prepared_by, doc.submitted_by, doc.consultant_recorded_by) if a}
    if user in prior_actors:
        frappe.throw(
            _(
                "Segregation of Duties violation: Commercial Approver cannot be the preparer, submitter, or consultant-certificate recorder."
            ),
            frappe.PermissionError,
        )

    if doc.status == "Pending Reconciliation":
        if not (doc.qs_reconciled_by and doc.finance_verified_by):
            frappe.throw(
                _(
                    "Negative IPC approval requires independent QS and Finance reconciliation stamps first (DEC-09)."
                ),
                frappe.ValidationError,
            )
        if user in {doc.qs_reconciled_by, doc.finance_verified_by}:
            frappe.throw(
                _(
                    "Segregation of Duties violation: Commercial Approver must differ from QS and Finance stamps."
                ),
                frappe.PermissionError,
            )

    file_doc = validate_private_pdf_attachment(
        doc.owner_ipc_document,
        "IPC Calculation",
        doc.name,
        require_present=True,
        label=_("Owner Signed IPC Document"),
    )
    pdf_sha = compute_file_sha256(file_doc)
    if doc.owner_ipc_document_hash and pdf_sha != doc.owner_ipc_document_hash:
        frappe.throw(
            _("Owner Signed IPC Document SHA-256 mismatch; re-upload the signed certificate."),
            frappe.ValidationError,
        )

    profile, tol_policy, adv_policy, init_ret, final_ret = _load_profile_and_policies(doc.boq_header)
    precision = cint(doc.rounding_precision_snapshot or profile.rounding_precision or 2)
    rounding_mode = doc.rounding_mode_snapshot or profile.rounding_mode or "ROUND_HALF_UP"
    tol_cfg = _tolerance_policy_dict(tol_policy)
    _enforce_ipc_items_ad04_before_approval(
        doc, tol_cfg=tol_cfg, precision=precision, rounding_mode=rounding_mode
    )

    summary_dicts = [
        {
            "component_type": row.component_type,
            "direction": row.direction or FINANCIAL_COMPONENT_DIRECTIONS[row.component_type],
            "system_calculated_amount": row.system_calculated_amount,
            "owner_certified_amount": row.owner_certified_amount,
            "approved_amount": row.approved_amount,
            "variance_reason_code": row.variance_reason_code,
            "variance_reason": row.variance_reason,
            "supporting_evidence": row.supporting_evidence,
            "approval_status": "Approved",
            "cumulative_previous_amount": row.cumulative_previous_amount,
            "allow_unexplained_variance": row.component_type
            in (
                "Gross Certified Work (Original)",
                "Gross Certified Work (Variations)",
                "Gross Certified Value (Total)",
                "Approved Net Payable",
            ),
        }
        for row in (doc.financial_summary or ())
    ]
    adv_rem_before = to_decimal(adv_policy.remaining_advance_balance) if adv_policy else None
    bridge = validate_financial_summary_bridge(
        summary_dicts,
        prices_include_vat=bool(cint(doc.prices_include_vat_snapshot)),
        vat_withholding_applies=bool(cint(doc.vat_withholding_applies_snapshot)),
        advance_remaining_before=adv_rem_before,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    if not bridge["is_balanced"] or bridge["computed_net_payable"] != to_decimal(doc.approved_net_payable):
        frappe.throw(
            _("Financial Summary arithmetic does not tie out to Approved Net Payable."),
            frappe.ValidationError,
        )

    now_str = str(now_datetime())
    bridge_totals = compute_ipc_invoice_bridge_totals(
        bridge["rows"], precision=precision, rounding_mode=rounding_mode
    )
    closing_balances = _compute_closing_policy_balances(
        adv_policy=adv_policy,
        init_ret_policy=init_ret,
        final_ret_policy=final_ret,
        summary_rows=bridge["rows"],
        precision=precision,
        rounding_mode=rounding_mode,
    )
    with _ipc_transition_context(doc.name):
        doc.owner_ipc_document_hash = pdf_sha
        doc.status = "Commercial Approved"
        doc.invoicing_status = (
            "Pending Invoice" if bridge_totals["requires_sales_invoice"] else "Zero-Net Closed"
        )
        doc.commercial_approver = user
        doc.commercial_approval_time = now_str
        for row in doc.items or ():
            if (
                to_decimal(row.variance_qty) != ZERO
                or to_decimal(row.variance_value) != ZERO
                or ((row.override_reason_code or "").strip() and (row.override_reason or "").strip())
            ):
                row.override_approver = user
                row.override_approval_time = now_str
        for row in doc.financial_summary or ():
            row.approval_status = "Approved"
        _stamp_closing_policy_balances(doc, closing_balances)
        doc.approved_snapshot_sha256 = _compute_approved_snapshot_hash(doc)
        doc.save()

    _rollup_approved_ipc_to_boq(doc)
    return doc


def reject_ipc_calculation(ipc_name: str, *, reason: str):
    """Terminate an unapproved IPC as ``Rejected`` (adds 0 to cumulative totals)."""
    user = _enforce_authenticated_active_user()
    if not (reason or "").strip():
        frappe.throw(_("Rejection Reason is required."), frappe.ValidationError)
    doc = frappe.get_doc("IPC Calculation", ipc_name)
    _enforce_standalone_ipc_not_contract_bound(doc, "reject_ipc_calculation")
    _enforce_ipc_project_access(user, doc.project, doc.boq_header)
    if user != "Administrator" and not _has_explicit_role(
        user, COMMERCIAL_APPROVER_ROLES | frozenset({"System Manager"})
    ):
        frappe.throw(_("Not permitted to reject IPC Calculations."), frappe.PermissionError)

    _lock_ipc_chain(doc.boq_header)
    doc = frappe.get_doc("IPC Calculation", ipc_name)
    if doc.status in APPROVED_IPC_STATUSES | frozenset({"Rejected", "Superseded"}):
        frappe.throw(_("Cannot reject IPC Calculation in status '{0}'.").format(doc.status))
    if doc.submitted_by and doc.submitted_by == user:
        frappe.throw(
            _("Segregation of Duties violation: IPC submitter cannot reject their own IPC."),
            frappe.PermissionError,
        )

    with _ipc_transition_context(doc.name):
        doc.status = "Rejected"
        doc.rejection_reason = reason.strip()
        doc.save()
    return doc


# ---------------------------------------------------------------------------
# Multi-Header Governed Contract Certificate Workflow (FD-17)
# ---------------------------------------------------------------------------


def _effective_contract_reference(profile) -> str:
    return (profile.get("contract_reference") or "").strip() or profile.boq_header


def _lock_contract_certificate_chain(
    project: str, contract_reference: str, boq_headers: list[str]
) -> tuple[list[str], list[dict]]:
    """Canonical deadlock-free locking across sorted BOQ Headers -> IPCs -> Contract Certificates."""
    ordered = sorted({str(h).strip() for h in (boq_headers or ()) if h and str(h).strip()})
    for hdr in ordered:
        _lock_ipc_chain(hdr)
    cert_rows = current_boq_sql(
        """
        SELECT name, sequence_no, status, is_opening_baseline,
               ipc_period_start, ipc_period_end, previous_approved_certificate
        FROM `tabIPC Contract Certificate`
        WHERE project = %s
          AND contract_reference = %s
        ORDER BY sequence_no ASC, name ASC
        FOR UPDATE NOWAIT
        """,
        (project, contract_reference),
        as_dict=True,
    )
    return ordered, cert_rows


def _previous_approved_contract_certificate(project: str, contract_reference: str):
    rows = frappe.db.sql(
        """
        SELECT name
        FROM `tabIPC Contract Certificate`
        WHERE project = %s
          AND contract_reference = %s
          AND status IN ('Opening Locked', 'Commercial Approved')
        ORDER BY sequence_no DESC, creation DESC
        LIMIT 1
        """,
        (project, contract_reference),
        as_dict=True,
    )
    if not rows:
        return None
    return frappe.get_doc("IPC Contract Certificate", rows[0].name)


def _load_and_validate_contract_headers(
    boq_headers: list[str],
    *,
    user: str,
    allowed_roles: frozenset[str],
    lead_boq_header: str | None = None,
    contract_reference: str | None = None,
    require_explicit_role: bool = False,
) -> dict:
    """Validate project, Lock status, contract identity, permissions, profiles, and compatibility."""
    ordered = sorted({str(h).strip() for h in (boq_headers or ()) if h and str(h).strip()})
    if not ordered:
        frappe.throw(_("At least one BOQ Header is required."), frappe.ValidationError)

    headers_map: dict[str, object] = {}
    profiles_map: dict[str, tuple] = {}
    project_name: str | None = None

    for hdr_name in ordered:
        header = frappe.db.get_value("BOQ Header", hdr_name, ["name", "project", "status"], as_dict=True)
        if not header:
            frappe.throw(_("BOQ Header {0} does not exist.").format(hdr_name), frappe.DoesNotExistError)
        if header.status != "Locked":
            frappe.throw(
                _("BOQ Header '{0}' must be Locked before contract certification.").format(hdr_name),
                frappe.ValidationError,
            )
        if project_name is None:
            project_name = header.project
        elif header.project != project_name:
            frappe.throw(
                _("All member BOQ Headers in a Contract Certificate must belong to the same Project."),
                frappe.ValidationError,
            )
        _enforce_ipc_project_access(user, header.project, header.name)
        headers_map[hdr_name] = header

    if (require_explicit_role or user != "Administrator") and not _has_explicit_role(user, allowed_roles):
        frappe.throw(_("Not permitted to manage Contract Certificates."), frappe.PermissionError)

    lead_hdr = lead_boq_header or ordered[0]
    if lead_hdr not in headers_map:
        frappe.throw(
            _("Lead BOQ Header '{0}' must be included in boq_headers.").format(lead_hdr),
            frappe.ValidationError,
        )

    for hdr_name in ordered:
        bundle = _load_profile_and_policies(hdr_name)
        profile = bundle[0]
        if profile.approval_state != "Active":
            frappe.throw(
                _("Contract Commercial Profile '{0}' must be Active.").format(profile.name),
                frappe.ValidationError,
            )
        profiles_map[hdr_name] = bundle

    lead_profile = profiles_map[lead_hdr][0]
    contract_ref = (contract_reference or "").strip() or _effective_contract_reference(lead_profile)
    for hdr_name, (prof, *_rest) in profiles_map.items():
        hdr_contract_ref = _effective_contract_reference(prof)
        if hdr_contract_ref != contract_ref:
            frappe.throw(
                _("BOQ Header '{0}' belongs to contract '{1}', not '{2}'.").format(
                    hdr_name, hdr_contract_ref, contract_ref
                ),
                frappe.ValidationError,
            )
        if (
            prof.company != lead_profile.company
            or prof.customer != lead_profile.customer
            or prof.currency != lead_profile.currency
            or cint(prof.prices_include_vat) != cint(lead_profile.prices_include_vat)
            or to_decimal(prof.vat_rate_pct) != to_decimal(lead_profile.vat_rate_pct)
            or cint(prof.vat_withholding_applies) != cint(lead_profile.vat_withholding_applies)
            or cint(prof.rounding_precision or 2) != cint(lead_profile.rounding_precision or 2)
            or (prof.rounding_mode or "ROUND_HALF_UP") != (lead_profile.rounding_mode or "ROUND_HALF_UP")
        ):
            frappe.throw(
                _(
                    "BOQ Header '{0}' has incompatible company/customer/currency/VAT/rounding profile with lead header '{1}'."
                ).format(hdr_name, lead_hdr),
                frappe.ValidationError,
            )

    return {
        "ordered": ordered,
        "project": project_name,
        "contract_reference": contract_ref,
        "lead_boq_header": lead_hdr,
        "lead_profile": lead_profile,
        "headers": headers_map,
        "profiles": profiles_map,
    }


def _contract_header_summaries_from_docs(member_docs: list, precision: int, rounding_mode: str) -> list[dict]:
    return [
        {
            "boq_header": m.boq_header,
            "cumulative_gross_before_deductions": dec_str(
                round_currency(
                    m.cumulative_gross_before_deductions,
                    precision=precision,
                    rounding_mode=rounding_mode,
                )
            ),
            "cumulative_progress_deductions": dec_str(
                round_currency(
                    m.cumulative_progress_deductions,
                    precision=precision,
                    rounding_mode=rounding_mode,
                )
            ),
            "cumulative_net_certified_work": dec_str(
                round_currency(
                    m.cumulative_net_certified_work,
                    precision=precision,
                    rounding_mode=rounding_mode,
                )
            ),
            "prior_cumulative_net_certified_work": dec_str(
                round_currency(
                    m.prior_cumulative_net_certified_work,
                    precision=precision,
                    rounding_mode=rounding_mode,
                )
            ),
        }
        for m in member_docs
    ]


def _member_rows_payload(member_docs: list) -> list[dict]:
    return [
        {
            "boq_header": m.boq_header,
            "commercial_profile": m.commercial_profile,
            "ipc_calculation": m.name,
            "deduction_mode_snapshot": m.deduction_mode_snapshot,
            "cumulative_gross_before_deductions": dec_str(to_decimal(m.cumulative_gross_before_deductions)),
            "cumulative_progress_deductions": dec_str(to_decimal(m.cumulative_progress_deductions)),
            "cumulative_net_certified_work": dec_str(to_decimal(m.cumulative_net_certified_work)),
            "prior_cumulative_net_certified_work": dec_str(to_decimal(m.prior_cumulative_net_certified_work)),
            "period_net_certified_work": dec_str(to_decimal(m.period_net_certified_work)),
        }
        for m in member_docs
    ]


def validate_contract_financial_policies(
    *,
    project: str,
    contract_reference: str,
    member_headers: set[str] | list[str],
    member_profiles_by_header: dict[str, str],
    advance_recovery_policy: str | None = None,
    initial_retention_policy: str | None = None,
    final_retention_policy: str | None = None,
) -> tuple:
    """Validate ownership and retention type for contract-level financial policies."""
    member_header_set = {str(h).strip() for h in (member_headers or ()) if h and str(h).strip()}
    adv_name = (advance_recovery_policy or "").strip() or None
    init_name = (initial_retention_policy or "").strip() or None
    final_name = (final_retention_policy or "").strip() or None

    if init_name and final_name and init_name == final_name:
        frappe.throw(
            _("Initial Retention and Final Retention must reference separate Retention Policy records."),
            frappe.ValidationError,
        )

    def _enforce_policy_membership(policy_doc, label: str) -> None:
        if policy_doc.project != project or policy_doc.boq_header not in member_header_set:
            frappe.throw(
                _("{0} '{1}' does not belong to Contract '{2}' (Project '{3}').").format(
                    label, policy_doc.name, contract_reference, project
                ),
                frappe.ValidationError,
            )
        expected_prof = member_profiles_by_header.get(policy_doc.boq_header)
        if (
            policy_doc.get("commercial_profile")
            and expected_prof
            and policy_doc.commercial_profile != expected_prof
        ):
            frappe.throw(
                _("{0} '{1}' commercial profile does not match BOQ Header '{2}'.").format(
                    label, policy_doc.name, policy_doc.boq_header
                ),
                frappe.ValidationError,
            )
        hdr_prof = frappe.db.get_value(
            "Contract Commercial Profile",
            {"boq_header": policy_doc.boq_header},
            ["name", "boq_header", "contract_reference"],
            as_dict=True,
        )
        hdr_contract_ref = (
            ((hdr_prof.get("contract_reference") or "").strip() or hdr_prof.boq_header)
            if hdr_prof
            else policy_doc.boq_header
        )
        if hdr_contract_ref != contract_reference:
            frappe.throw(
                _("{0} '{1}' belongs to contract '{2}', not '{3}'.").format(
                    label, policy_doc.name, hdr_contract_ref, contract_reference
                ),
                frappe.ValidationError,
            )

    adv_doc = None
    if adv_name:
        if not frappe.db.exists("Advance Recovery Policy", adv_name):
            frappe.throw(
                _("Advance Recovery Policy {0} does not exist.").format(adv_name),
                frappe.ValidationError,
            )
        adv_doc = frappe.get_doc("Advance Recovery Policy", adv_name)
        _enforce_policy_membership(adv_doc, _("Advance Recovery Policy"))

    init_doc = None
    if init_name:
        if not frappe.db.exists("Retention Policy", init_name):
            frappe.throw(
                _("Initial Retention Policy {0} does not exist.").format(init_name),
                frappe.ValidationError,
            )
        init_doc = frappe.get_doc("Retention Policy", init_name)
        _enforce_policy_membership(init_doc, _("Initial Retention Policy"))
        if init_doc.retention_type != "Initial Retention":
            frappe.throw(
                _("Initial Retention Policy Reference must have type 'Initial Retention'."),
                frappe.ValidationError,
            )

    final_doc = None
    if final_name:
        if not frappe.db.exists("Retention Policy", final_name):
            frappe.throw(
                _("Final Retention Policy {0} does not exist.").format(final_name),
                frappe.ValidationError,
            )
        final_doc = frappe.get_doc("Retention Policy", final_name)
        _enforce_policy_membership(final_doc, _("Final Retention Policy"))
        if final_doc.retention_type != "Final Retention":
            frappe.throw(
                _("Final Retention Policy Reference must have type 'Final Retention'."),
                frappe.ValidationError,
            )

    return adv_doc, init_doc, final_doc


def _load_contract_policies_from_cert(cert_doc) -> tuple:
    member_headers = [m.boq_header for m in (cert_doc.members or ())]
    member_profiles = {m.boq_header: m.commercial_profile for m in (cert_doc.members or ()) if m.boq_header}
    return validate_contract_financial_policies(
        project=cert_doc.project,
        contract_reference=cert_doc.contract_reference,
        member_headers=member_headers,
        member_profiles_by_header=member_profiles,
        advance_recovery_policy=cert_doc.get("advance_recovery_policy"),
        initial_retention_policy=cert_doc.get("initial_retention_policy"),
        final_retention_policy=cert_doc.get("final_retention_policy"),
    )


def _compute_contract_cert_approved_snapshot_hash(
    cert_doc, *, include_closing_balances: bool | None = None
) -> str:
    payload = {
        "name": cert_doc.name,
        "project": cert_doc.project,
        "contract_reference": cert_doc.contract_reference or "",
        "certificate_number": cert_doc.certificate_number,
        "sequence_no": cint(cert_doc.sequence_no),
        "is_opening_baseline": cint(cert_doc.is_opening_baseline),
        "cutoff_date": str(cert_doc.cutoff_date or ""),
        "evidence_manifest_hash": cert_doc.evidence_manifest_hash or "",
        "owner_ipc_document_hash": cert_doc.owner_ipc_document_hash or "",
        "approved_net_payable": dec_str(to_decimal(cert_doc.approved_net_payable)),
        "members": [
            {
                "boq_header": row.boq_header,
                "ipc_calculation": row.ipc_calculation,
                "cumulative_net_certified_work": dec_str(to_decimal(row.cumulative_net_certified_work)),
                "period_net_certified_work": dec_str(to_decimal(row.period_net_certified_work)),
            }
            for row in (cert_doc.members or ())
        ],
        "financial_summary": [
            {
                "component_type": row.component_type,
                "approved_amount": dec_str(to_decimal(row.approved_amount)),
                "cumulative_current_amount": dec_str(to_decimal(row.cumulative_current_amount)),
            }
            for row in (cert_doc.financial_summary or ())
        ],
    }
    _append_closing_balance_snapshot_payload(
        payload, cert_doc, include_closing_balances=include_closing_balances
    )
    return compute_canonical_sha256(payload)


def _verify_approved_snapshot_hash(doc, *, is_contract_cert: bool) -> str | None:
    """Verify approved_snapshot_sha256 for both Slice 2B snapshotted (v2) and legacy Slice 2A (v1) approvals."""
    stored = (doc.get("approved_snapshot_sha256") or "").strip()
    if not stored:
        return None
    compute_fn = (
        _compute_contract_cert_approved_snapshot_hash if is_contract_cert else _compute_approved_snapshot_hash
    )
    if cint(doc.get("closing_balances_snapshotted")) == 1:
        expected = compute_fn(doc, include_closing_balances=True)
        return expected if stored == expected else None
    for fld in (
        "closing_advance_balance_snapshot",
        "closing_initial_retention_balance_snapshot",
        "closing_final_retention_balance_snapshot",
    ):
        if to_decimal(doc.get(fld)) != ZERO:
            return None
    expected = compute_fn(doc, include_closing_balances=False)
    return expected if stored == expected else None


def create_contract_opening_certificate(
    boq_headers: list[str],
    opening_date: str,
    *,
    items_payload_by_header: dict[str, list[dict]] | None = None,
    financial_summary_payload: list[dict] | None = None,
    opening_reference: str | None = None,
    lead_boq_header: str | None = None,
    contract_reference: str | None = None,
    advance_recovery_policy: str | None = None,
    initial_retention_policy: str | None = None,
    final_retention_policy: str | None = None,
):
    """Create multi-header ``IPC-000`` opening baseline Contract Certificate (FD-17 / DEC-11)."""
    user = _enforce_authenticated_active_user()
    if not is_enabled("enable_ipc_certification"):
        frappe.throw(
            _("Enable IPC Certification in Construction Settings before creating Contract Certificates."),
            frappe.ValidationError,
        )

    ctx = _load_and_validate_contract_headers(
        boq_headers,
        user=user,
        allowed_roles=IPC_PREPARER_ROLES | FINANCE_VERIFIER_ROLES | frozenset({"System Manager"}),
        lead_boq_header=lead_boq_header,
        contract_reference=contract_reference,
    )
    ordered = ctx["ordered"]
    project = ctx["project"]
    contract_ref = ctx["contract_reference"]
    lead_profile = ctx["lead_profile"]
    precision = cint(lead_profile.rounding_precision or 2)
    rounding_mode = lead_profile.rounding_mode or "ROUND_HALF_UP"
    opening_dt = getdate(opening_date)

    lead_bundle = ctx["profiles"][ctx["lead_boq_header"]]
    adv_name = advance_recovery_policy or (lead_bundle[2].name if lead_bundle[2] else None)
    init_name = initial_retention_policy or (lead_bundle[3].name if lead_bundle[3] else None)
    final_name = final_retention_policy or (lead_bundle[4].name if lead_bundle[4] else None)
    adv_doc, init_doc, final_doc = validate_contract_financial_policies(
        project=project,
        contract_reference=contract_ref,
        member_headers=ordered,
        member_profiles_by_header={hdr: ctx["profiles"][hdr][0].name for hdr in ordered},
        advance_recovery_policy=adv_name,
        initial_retention_policy=init_name,
        final_retention_policy=final_name,
    )

    _ordered, cert_rows = _lock_contract_certificate_chain(project, contract_ref, ordered)
    for row in cert_rows:
        if cint(row.is_opening_baseline) == 1 and row.status not in ("Rejected", "Superseded"):
            frappe.throw(
                _(
                    "An active Opening Contract Certificate ({0}) already exists for Contract '{1}' (Project '{2}')."
                ).format(row.name, contract_ref, project),
                frappe.ValidationError,
            )

    for hdr_name in ordered:
        hdr_ipcs = current_boq_sql(
            """
            SELECT name, is_opening_baseline, status
            FROM `tabIPC Calculation`
            WHERE boq_header = %s
            ORDER BY sequence_no ASC
            FOR UPDATE NOWAIT
            """,
            hdr_name,
            as_dict=True,
        )
        for ipc_row in hdr_ipcs:
            if cint(ipc_row.is_opening_baseline) == 1 and ipc_row.status not in ("Rejected", "Superseded"):
                frappe.throw(
                    _("BOQ Header '{0}' already has active Opening Baseline '{1}'.").format(
                        hdr_name, ipc_row.name
                    ),
                    frappe.ValidationError,
                )

    member_docs = []
    orig_period_sum = ZERO
    var_period_sum = ZERO
    for hdr_name in ordered:
        m_doc = _create_opening_ipc_doc_internal(
            user=user,
            header=ctx["headers"][hdr_name],
            opening_date=opening_dt.isoformat(),
            items_payload=(items_payload_by_header or {}).get(hdr_name),
            opening_reference=opening_reference,
        )
        member_docs.append(m_doc)
        m_comp_map = {
            r.component_type: to_decimal(r.approved_amount) for r in (m_doc.financial_summary or ())
        }
        orig_period_sum = round_currency(
            orig_period_sum + m_comp_map.get("Gross Certified Work (Original)", ZERO),
            precision=precision,
            rounding_mode=rounding_mode,
        )
        var_period_sum = round_currency(
            var_period_sum + m_comp_map.get("Gross Certified Work (Variations)", ZERO),
            precision=precision,
            rounding_mode=rounding_mode,
        )

    fin_by_comp = {row["component_type"]: row for row in (financial_summary_payload or ())}

    opening_adv = (
        to_decimal(adv_doc.opening_recovered_amount)
        if adv_doc and "Advance Recovery" not in fin_by_comp
        else to_decimal((fin_by_comp.get("Advance Recovery") or {}).get("approved_amount"))
    )
    opening_init_ret = (
        to_decimal(init_doc.cumulative_balance)
        if init_doc and "Initial Retention" not in fin_by_comp
        else to_decimal((fin_by_comp.get("Initial Retention") or {}).get("approved_amount"))
    )
    opening_final_ret = (
        to_decimal(final_doc.cumulative_balance)
        if final_doc and "Final Retention" not in fin_by_comp
        else to_decimal((fin_by_comp.get("Final Retention") or {}).get("approved_amount"))
    )

    summary_rows: list[dict] = []
    for comp, direction in FINANCIAL_COMPONENT_SPECS:
        custom = fin_by_comp.get(comp) or {}
        if comp == "Gross Certified Work (Original)":
            amt = orig_period_sum
        elif comp == "Gross Certified Work (Variations)":
            amt = var_period_sum
        elif comp == "Gross Certified Value (Total)":
            amt = round_currency(
                orig_period_sum + var_period_sum, precision=precision, rounding_mode=rounding_mode
            )
        elif comp == "Advance Recovery":
            amt = opening_adv
        elif comp == "Initial Retention":
            amt = opening_init_ret
        elif comp == "Final Retention":
            amt = opening_final_ret
        elif comp == "Approved Net Payable":
            amt = ZERO
        else:
            amt = to_decimal(custom.get("approved_amount"))
        amt = round_currency(amt, precision=precision, rounding_mode=rounding_mode)
        summary_rows.append(
            {
                "component_type": comp,
                "direction": direction,
                "system_calculated_amount": dec_str(amt),
                "owner_certified_amount": dec_str(amt),
                "approved_amount": dec_str(amt),
                "variance_amount": "0",
                "approval_status": "Verified",
                "cumulative_previous_amount": "0",
                "cumulative_current_amount": dec_str(amt),
            }
        )

    agg = aggregate_contract_period_headers(
        _contract_header_summaries_from_docs(member_docs, precision, rounding_mode),
        financial_rows=summary_rows,
        prices_include_vat=bool(cint(lead_profile.prices_include_vat)),
        vat_withholding_applies=bool(cint(lead_profile.vat_withholding_applies)),
        precision=precision,
        rounding_mode=rounding_mode,
    )
    net_val = agg["bridge"]["computed_net_payable"]
    final_rows = []
    for r in agg["bridge"]["rows"]:
        if r["component_type"] == "Approved Net Payable":
            r = {
                **r,
                "system_calculated_amount": dec_str(net_val),
                "owner_certified_amount": dec_str(net_val),
                "approved_amount": dec_str(net_val),
                "cumulative_current_amount": dec_str(net_val),
            }
        final_rows.append(
            {
                "component_type": r["component_type"],
                "direction": r["direction"],
                "system_calculated_amount": dec_str(to_decimal(r["system_calculated_amount"])),
                "owner_certified_amount": dec_str(to_decimal(r["owner_certified_amount"])),
                "approved_amount": dec_str(to_decimal(r["approved_amount"])),
                "variance_amount": dec_str(to_decimal(r["variance_amount"])),
                "approval_status": r.get("approval_status") or "Verified",
                "cumulative_previous_amount": "0",
                "cumulative_current_amount": dec_str(to_decimal(r["cumulative_current_amount"])),
            }
        )

    cert_number = f"IPCC-{project}-{contract_ref}-000"
    with _contract_cert_transition_context("__NEW_CONTRACT_CERT__"):
        cert_doc = frappe.get_doc(
            {
                "doctype": "IPC Contract Certificate",
                "project": project,
                "contract_reference": contract_ref,
                "lead_boq_header": ctx["lead_boq_header"],
                "lead_commercial_profile": lead_profile.name,
                "company": lead_profile.company,
                "customer": lead_profile.customer,
                "currency": lead_profile.currency,
                "certificate_number": cert_number,
                "sequence_no": 0,
                "is_opening_baseline": 1,
                "ipc_period_start": opening_dt.isoformat(),
                "ipc_period_end": opening_dt.isoformat(),
                "cutoff_date": opening_dt.isoformat(),
                "status": "Draft",
                "invoicing_status": "Not Applicable (Opening)",
                "advance_recovery_policy": adv_name,
                "initial_retention_policy": init_name,
                "final_retention_policy": final_name,
                "prices_include_vat_snapshot": cint(lead_profile.prices_include_vat),
                "vat_rate_pct_snapshot": dec_str(to_decimal(lead_profile.vat_rate_pct)),
                "vat_withholding_applies_snapshot": cint(lead_profile.vat_withholding_applies),
                **_profile_vat_snapshots(lead_profile),
                "rounding_precision_snapshot": precision,
                "rounding_mode_snapshot": rounding_mode,
                "owner_ipc_reference": opening_reference or "IPC-000 Contract Opening Baseline",
                "cumulative_gross_before_deductions": dec_str(agg["cumulative_gross_before_deductions"]),
                "cumulative_progress_deductions": dec_str(agg["cumulative_progress_deductions"]),
                "cumulative_net_certified_work": dec_str(agg["cumulative_net_certified_work"]),
                "prior_cumulative_net_certified_work": "0",
                "period_net_certified_work": dec_str(agg["period_net_certified_work"]),
                "system_calculated_net_payable": dec_str(net_val),
                "submitted_net_payable": dec_str(net_val),
                "owner_certified_net_payable": dec_str(net_val),
                "approved_net_payable": dec_str(net_val),
                "cumulative_prior_net_payable": "0",
                "cumulative_current_net_payable": dec_str(net_val),
                "prepared_by": user,
                "valuation_rule_version": IPC_VALUATION_RULE_VERSION,
                "members": _member_rows_payload(member_docs),
                "financial_summary": final_rows,
            }
        )
        is_finance_only = _is_finance_only_actor(user)
        if is_finance_only:
            frappe.has_permission("IPC Contract Certificate", "read", doc=cert_doc, user=user, throw=True)
        cert_doc.insert(ignore_permissions=is_finance_only)

    for m_doc in member_docs:
        with _ipc_transition_context(m_doc.name):
            m_doc.contract_certificate = cert_doc.name
            m_doc.save(ignore_permissions=_is_finance_only_actor(user))

    return cert_doc


def verify_contract_certificate_finance(cert_name: str):
    """Finance stamps verification on Draft Opening Contract Certificate (IPC-000)."""
    user = _enforce_authenticated_active_user()
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(
            _("Only an explicit Accountant or Accounts Manager can verify IPC-000 balances."),
            frappe.PermissionError,
        )
    cert_doc = frappe.get_doc("IPC Contract Certificate", cert_name)
    member_headers = [m.boq_header for m in (cert_doc.members or ())]
    _load_and_validate_contract_headers(
        member_headers,
        user=user,
        allowed_roles=FINANCE_VERIFIER_ROLES,
        lead_boq_header=cert_doc.lead_boq_header,
        contract_reference=cert_doc.contract_reference,
        require_explicit_role=True,
    )
    if cint(cert_doc.is_opening_baseline) != 1:
        frappe.throw(_("Only opening baseline Contract Certificate uses Finance opening verification."))
    if cert_doc.status != "Draft":
        frappe.throw(_("Contract Certificate must be in Draft state for Finance verification."))

    _lock_contract_certificate_chain(cert_doc.project, cert_doc.contract_reference, member_headers)
    cert_doc = frappe.get_doc("IPC Contract Certificate", cert_name)
    frappe.has_permission("IPC Contract Certificate", "read", doc=cert_doc, user=user, throw=True)
    member_docs = [
        frappe.get_doc("IPC Calculation", m_row.ipc_calculation) for m_row in (cert_doc.members or ())
    ]
    for m_ipc in member_docs:
        frappe.has_permission("IPC Calculation", "read", doc=m_ipc, user=user, throw=True)
    now_str = str(now_datetime())
    with _contract_cert_transition_context(cert_doc.name):
        cert_doc.finance_verified_by = user
        cert_doc.finance_verified_on = now_str
        cert_doc.save(ignore_permissions=True)
    for m_ipc in member_docs:
        with _ipc_transition_context(m_ipc.name):
            m_ipc.finance_verified_by = user
            m_ipc.finance_verified_on = now_str
            m_ipc.save(ignore_permissions=True)
    return cert_doc


def lock_contract_opening_certificate(cert_name: str):
    """Commercial locks multi-header Opening Contract Certificate ``IPC-000`` (never invoiced)."""
    user = _enforce_authenticated_active_user()
    if not _has_explicit_role(user, COMMERCIAL_APPROVER_ROLES):
        frappe.throw(
            _("Only an explicit Contracts Manager or Construction Owner can lock IPC-000."),
            frappe.PermissionError,
        )
    cert_doc = frappe.get_doc("IPC Contract Certificate", cert_name)
    member_headers = [m.boq_header for m in (cert_doc.members or ())]
    _load_and_validate_contract_headers(
        member_headers,
        user=user,
        allowed_roles=COMMERCIAL_APPROVER_ROLES,
        lead_boq_header=cert_doc.lead_boq_header,
        contract_reference=cert_doc.contract_reference,
        require_explicit_role=True,
    )
    if cint(cert_doc.is_opening_baseline) != 1:
        frappe.throw(_("Only IPC-000 Contract Certificate can transition to Opening Locked."))

    _lock_contract_certificate_chain(cert_doc.project, cert_doc.contract_reference, member_headers)
    cert_doc = frappe.get_doc("IPC Contract Certificate", cert_name)
    if cert_doc.status == "Opening Locked":
        return cert_doc
    if cert_doc.status != "Draft":
        frappe.throw(_("Opening Contract Certificate must be Draft before locking."))
    if not cert_doc.finance_verified_by:
        frappe.throw(
            _("Finance verification is required before locking Contract Certificate IPC-000."),
            frappe.ValidationError,
        )
    if cert_doc.finance_verified_by == user:
        frappe.throw(
            _("Segregation of Duties violation: Finance verifier cannot also lock IPC-000."),
            frappe.PermissionError,
        )

    now_str = str(now_datetime())
    member_docs = [frappe.get_doc("IPC Calculation", m.ipc_calculation) for m in (cert_doc.members or ())]
    if cert_doc.prepared_by and cert_doc.prepared_by == user:
        if any(
            to_decimal(r.current_certified_cum_qty) > ZERO
            for m_doc in member_docs
            for r in (m_doc.items or ())
        ):
            frappe.throw(
                _("Segregation of Duties violation: IPC-000 preparer cannot lock non-zero opening balances."),
                frappe.PermissionError,
            )

    adv_pol, init_ret, final_ret = _load_contract_policies_from_cert(cert_doc)
    precision = cint(cert_doc.rounding_precision_snapshot or 2)
    rounding_mode = cert_doc.rounding_mode_snapshot or "ROUND_HALF_UP"
    closing_balances = _compute_closing_policy_balances(
        adv_policy=adv_pol,
        init_ret_policy=init_ret,
        final_ret_policy=final_ret,
        summary_rows=cert_doc.financial_summary,
        precision=precision,
        rounding_mode=rounding_mode,
    )

    for m_doc in member_docs:
        with _ipc_transition_context(m_doc.name):
            m_doc.status = "Opening Locked"
            m_doc.invoicing_status = "Not Applicable (Opening)"
            m_doc.commercial_approver = user
            m_doc.commercial_approval_time = now_str
            _stamp_closing_policy_balances(m_doc, closing_balances)
            m_doc.approved_snapshot_sha256 = _compute_approved_snapshot_hash(m_doc)
            m_doc.save()
        _rollup_approved_ipc_to_boq(m_doc, skip_contract_financial_policies=True)

    with _contract_cert_transition_context(cert_doc.name):
        cert_doc.status = "Opening Locked"
        cert_doc.invoicing_status = "Not Applicable (Opening)"
        cert_doc.commercial_approver = user
        cert_doc.commercial_approval_time = now_str
        _stamp_closing_policy_balances(cert_doc, closing_balances)
        cert_doc.approved_snapshot_sha256 = _compute_contract_cert_approved_snapshot_hash(cert_doc)
        cert_doc.save()

    _rollup_financial_policies(
        adv_policy=adv_pol,
        init_ret_policy=init_ret,
        final_ret_policy=final_ret,
        summary_rows=cert_doc.financial_summary,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    return cert_doc


def prepare_contract_certificate(
    boq_headers: list[str],
    ipc_period_start: str,
    ipc_period_end: str,
    *,
    cutoff_date: str | None = None,
    committee_caps_by_header: dict[str, dict] | None = None,
    cap_at_contract_qty: bool = False,
    lead_boq_header: str | None = None,
    contract_reference: str | None = None,
    supersedes_certificate: str | None = None,
    certificate_number_override: str | None = None,
    sequence_no_override: int | None = None,
    supersedes_member_ipc_by_header: dict[str, str] | None = None,
    member_number_override_by_header: dict[str, str] | None = None,
    prev_cert_override=None,
):
    """Prepare a governed multi-header Contract Certificate aggregating BOQ Headers (FD-17)."""
    user = _enforce_authenticated_active_user()
    if not is_enabled("enable_ipc_certification"):
        frappe.throw(
            _("Enable IPC Certification in Construction Settings before preparing Contract Certificates."),
            frappe.ValidationError,
        )

    ctx = _load_and_validate_contract_headers(
        boq_headers,
        user=user,
        allowed_roles=IPC_PREPARER_ROLES | frozenset({"System Manager"}),
        lead_boq_header=lead_boq_header,
        contract_reference=contract_reference,
    )
    ordered = ctx["ordered"]
    project = ctx["project"]
    contract_ref = ctx["contract_reference"]
    lead_profile = ctx["lead_profile"]
    precision = cint(lead_profile.rounding_precision or 2)
    rounding_mode = lead_profile.rounding_mode or "ROUND_HALF_UP"

    _ordered, cert_rows = _lock_contract_certificate_chain(project, contract_ref, ordered)
    for row in cert_rows:
        if row.status in OPEN_IPC_STATUSES:
            frappe.throw(
                _(
                    "An open Contract Certificate ({0} — {1}) already exists for Contract '{2}' (Project '{3}')."
                ).format(row.name, row.status, contract_ref, project),
                frappe.ValidationError,
            )

    prev_cert = prev_cert_override or _previous_approved_contract_certificate(project, contract_ref)
    if not prev_cert:
        frappe.throw(
            _(
                "An approved/locked Opening Contract Certificate (IPC-000) is required before preparing periods."
            ),
            frappe.ValidationError,
        )

    prev_member_by_hdr = {m.boq_header: m for m in (prev_cert.members or ())}
    if set(ordered) != set(prev_member_by_hdr.keys()):
        frappe.throw(
            _(
                "Contract Certificate membership mismatch: expected {0} matching previous approved certificate '{1}', received {2}."
            ).format(sorted(prev_member_by_hdr.keys()), prev_cert.name, ordered),
            frappe.ValidationError,
        )

    p_start = getdate(ipc_period_start)
    p_end = getdate(ipc_period_end)
    if p_end < p_start:
        frappe.throw(_("IPC Period End cannot precede IPC Period Start."), frappe.ValidationError)
    if cint(prev_cert.is_opening_baseline) == 0 and p_start <= getdate(prev_cert.ipc_period_end):
        frappe.throw(
            _(
                "Period Start ({0}) must be strictly after previous approved Contract Certificate end ({1})."
            ).format(p_start.isoformat(), prev_cert.ipc_period_end),
            frappe.ValidationError,
        )

    for hdr_name in ordered:
        open_hdr_ipcs = frappe.get_all(
            "IPC Calculation",
            filters={"boq_header": hdr_name, "status": ["in", sorted(OPEN_IPC_STATUSES)]},
            pluck="name",
            ignore_permissions=True,
        )
        if open_hdr_ipcs:
            frappe.throw(
                _("BOQ Header '{0}' already has open IPC Calculation '{1}'.").format(
                    hdr_name, open_hdr_ipcs[0]
                ),
                frappe.ValidationError,
            )

    member_docs = []
    orig_period_sum = ZERO
    var_period_sum = ZERO
    member_manifest_hashes: dict[str, str] = {}

    for hdr_name in ordered:
        prev_m_ipc = frappe.get_doc("IPC Calculation", prev_member_by_hdr[hdr_name].ipc_calculation)
        m_doc, m_computed = _create_regular_ipc_doc_internal(
            user=user,
            header=ctx["headers"][hdr_name],
            prev_ipc=prev_m_ipc,
            ipc_period_start=ipc_period_start,
            ipc_period_end=ipc_period_end,
            cutoff_date=cutoff_date,
            committee_caps=(committee_caps_by_header or {}).get(hdr_name),
            cap_at_contract_qty=cap_at_contract_qty,
            supersedes_ipc=(supersedes_member_ipc_by_header or {}).get(hdr_name),
            ipc_number_override=(member_number_override_by_header or {}).get(hdr_name),
            sequence_no_override=sequence_no_override,
        )
        member_docs.append(m_doc)
        member_manifest_hashes[hdr_name] = m_doc.evidence_manifest_hash or ""
        orig_period_sum = round_currency(
            orig_period_sum + m_computed["orig_period_gross"],
            precision=precision,
            rounding_mode=rounding_mode,
        )
        var_period_sum = round_currency(
            var_period_sum + m_computed["var_period_gross"], precision=precision, rounding_mode=rounding_mode
        )

    prev_summary_cum = {
        row.component_type: to_decimal(row.cumulative_current_amount)
        for row in (prev_cert.financial_summary or ())
    }
    cert_adjustments = _load_unapplied_approved_adjustments_for_certificate(
        "IPC Contract Certificate", prev_cert
    )
    applied_cert_adj_json = json.dumps(
        sorted({a["name"] for a in cert_adjustments if a.get("name")}), ensure_ascii=False
    )
    prior_cum_net_payable = _apply_summary_adjustments(
        prev_summary_cum,
        cert_adjustments,
        prior_cum_net_payable=to_decimal(prev_cert.cumulative_current_net_payable),
        precision=precision,
        rounding_mode=rounding_mode,
    )
    summary_rows: list[dict] = []
    for comp, direction in FINANCIAL_COMPONENT_SPECS:
        prev_cum = round_currency(
            prev_summary_cum.get(comp, ZERO), precision=precision, rounding_mode=rounding_mode
        )
        if comp == "Gross Certified Work (Original)":
            amt = orig_period_sum
        elif comp == "Gross Certified Work (Variations)":
            amt = var_period_sum
        elif comp == "Gross Certified Value (Total)":
            amt = round_currency(
                orig_period_sum + var_period_sum, precision=precision, rounding_mode=rounding_mode
            )
        else:
            amt = round_currency(ZERO, precision=precision, rounding_mode=rounding_mode)
        curr_cum = round_currency(prev_cum + amt, precision=precision, rounding_mode=rounding_mode)
        summary_rows.append(
            {
                "component_type": comp,
                "direction": direction,
                "system_calculated_amount": dec_str(amt),
                "owner_certified_amount": dec_str(amt),
                "approved_amount": dec_str(amt),
                "variance_amount": "0",
                "approval_status": "Pending",
                "cumulative_previous_amount": dec_str(prev_cum),
                "cumulative_current_amount": dec_str(curr_cum),
            }
        )

    agg = aggregate_contract_period_headers(
        _contract_header_summaries_from_docs(member_docs, precision, rounding_mode),
        financial_rows=summary_rows,
        prices_include_vat=bool(cint(lead_profile.prices_include_vat)),
        vat_withholding_applies=bool(cint(lead_profile.vat_withholding_applies)),
        precision=precision,
        rounding_mode=rounding_mode,
    )
    period_net = agg["period_net_certified_work"]
    curr_cum_net_payable = round_currency(
        prior_cum_net_payable + period_net, precision=precision, rounding_mode=rounding_mode
    )
    final_rows = []
    for r in agg["bridge"]["rows"]:
        if r["component_type"] == "Approved Net Payable":
            r = {
                **r,
                "system_calculated_amount": period_net,
                "owner_certified_amount": period_net,
                "approved_amount": period_net,
                "cumulative_current_amount": curr_cum_net_payable,
            }
        final_rows.append(
            {
                "component_type": r["component_type"],
                "direction": r["direction"],
                "system_calculated_amount": dec_str(to_decimal(r["system_calculated_amount"])),
                "owner_certified_amount": dec_str(to_decimal(r["owner_certified_amount"])),
                "approved_amount": dec_str(to_decimal(r["approved_amount"])),
                "variance_amount": dec_str(to_decimal(r["variance_amount"])),
                "approval_status": "Pending",
                "cumulative_previous_amount": dec_str(to_decimal(r["cumulative_previous_amount"])),
                "cumulative_current_amount": dec_str(to_decimal(r["cumulative_current_amount"])),
            }
        )

    next_seq = sequence_no_override if sequence_no_override is not None else (cint(prev_cert.sequence_no) + 1)
    cert_number = certificate_number_override or f"IPCC-{project}-{contract_ref}-{next_seq:03d}"
    combined_manifest_hash = compute_canonical_sha256(member_manifest_hashes)
    eff_cutoff = getdate(cutoff_date or ipc_period_end).isoformat()

    with _contract_cert_transition_context("__NEW_CONTRACT_CERT__"):
        cert_doc = frappe.get_doc(
            {
                "doctype": "IPC Contract Certificate",
                "project": project,
                "contract_reference": contract_ref,
                "lead_boq_header": ctx["lead_boq_header"],
                "lead_commercial_profile": lead_profile.name,
                "company": lead_profile.company,
                "customer": lead_profile.customer,
                "currency": lead_profile.currency,
                "certificate_number": cert_number,
                "sequence_no": next_seq,
                "is_opening_baseline": 0,
                "previous_approved_certificate": prev_cert.name,
                "supersedes_certificate": supersedes_certificate,
                "ipc_period_start": p_start.isoformat(),
                "ipc_period_end": p_end.isoformat(),
                "cutoff_date": eff_cutoff,
                "status": "Draft",
                "invoicing_status": "Pending Invoice",
                "advance_recovery_policy": prev_cert.advance_recovery_policy,
                "initial_retention_policy": prev_cert.initial_retention_policy,
                "final_retention_policy": prev_cert.final_retention_policy,
                "prices_include_vat_snapshot": cint(lead_profile.prices_include_vat),
                "vat_rate_pct_snapshot": dec_str(to_decimal(lead_profile.vat_rate_pct)),
                "vat_withholding_applies_snapshot": cint(lead_profile.vat_withholding_applies),
                **_profile_vat_snapshots(lead_profile),
                "rounding_precision_snapshot": precision,
                "rounding_mode_snapshot": rounding_mode,
                "cumulative_gross_before_deductions": dec_str(agg["cumulative_gross_before_deductions"]),
                "cumulative_progress_deductions": dec_str(agg["cumulative_progress_deductions"]),
                "cumulative_net_certified_work": dec_str(agg["cumulative_net_certified_work"]),
                "prior_cumulative_net_certified_work": dec_str(agg["prior_cumulative_net_certified_work"]),
                "period_net_certified_work": dec_str(period_net),
                "system_calculated_net_payable": dec_str(period_net),
                "submitted_net_payable": dec_str(period_net),
                "owner_certified_net_payable": dec_str(period_net),
                "approved_net_payable": dec_str(period_net),
                "cumulative_prior_net_payable": dec_str(prior_cum_net_payable),
                "cumulative_current_net_payable": dec_str(curr_cum_net_payable),
                "evidence_manifest_hash": combined_manifest_hash,
                "prepared_by": user,
                "valuation_rule_version": IPC_VALUATION_RULE_VERSION,
                "applied_adjustment_names_json": applied_cert_adj_json,
                "members": _member_rows_payload(member_docs),
                "financial_summary": final_rows,
            }
        )
        cert_doc.insert()

    for m_doc in member_docs:
        with _ipc_transition_context(m_doc.name):
            m_doc.contract_certificate = cert_doc.name
            m_doc.save()

    return cert_doc


def submit_contract_certificate(cert_name: str):
    """Freeze multi-header Contract Certificate and all members -> ``Submitted for Certification``."""
    user = _enforce_authenticated_active_user()
    cert_doc = frappe.get_doc("IPC Contract Certificate", cert_name)
    member_headers = [m.boq_header for m in (cert_doc.members or ())]
    ctx = _load_and_validate_contract_headers(
        member_headers,
        user=user,
        allowed_roles=IPC_PREPARER_ROLES | frozenset({"System Manager"}),
        lead_boq_header=cert_doc.lead_boq_header,
        contract_reference=cert_doc.contract_reference,
    )
    _lock_contract_certificate_chain(cert_doc.project, cert_doc.contract_reference, member_headers)
    cert_doc = frappe.get_doc("IPC Contract Certificate", cert_name)
    if cert_doc.status != "Draft":
        frappe.throw(_("Only Draft Contract Certificates can be submitted for certification."))
    if cint(cert_doc.is_opening_baseline) == 1:
        frappe.throw(_("Use lock_contract_opening_certificate for IPC-000."))

    now_str = str(now_datetime())
    for m_row in cert_doc.members or ():
        m_doc = frappe.get_doc("IPC Calculation", m_row.ipc_calculation)
        prof = ctx["profiles"][m_doc.boq_header][0]
        if (
            cint(m_doc.pre_opening_history_unavailable) == 1
            and cint(prof.require_pre_opening_exception_note) == 1
            and not (m_doc.pre_opening_exception_note or "").strip()
        ):
            frappe.throw(
                _(
                    "Pre-Opening Exception Note is required on '{0}' because pre_opening_history_unavailable is flagged."
                ).format(m_doc.name),
                frappe.ValidationError,
            )
        with _ipc_transition_context(m_doc.name):
            m_doc.status = "Submitted for Certification"
            m_doc.submitted_by = user
            m_doc.submitted_on = now_str
            m_doc.submitted_net_payable = dec_str(to_decimal(m_doc.system_calculated_net_payable))
            for item_row in m_doc.items or ():
                item_row.submitted_cum_qty = dec_str(to_decimal(item_row.current_certified_cum_qty))
                item_row.submitted_value = dec_str(to_decimal(item_row.system_calculated_value))
            m_doc.save()

    with _contract_cert_transition_context(cert_doc.name):
        cert_doc.status = "Submitted for Certification"
        cert_doc.submitted_by = user
        cert_doc.submitted_on = now_str
        cert_doc.submitted_net_payable = dec_str(to_decimal(cert_doc.system_calculated_net_payable))
        cert_doc.save()
    return cert_doc


def return_contract_certificate_to_draft(cert_name: str, *, reason: str):
    """Return a submitted/reconciled Contract Certificate and all members back to ``Draft``."""
    user = _enforce_authenticated_active_user()
    if not (reason or "").strip():
        frappe.throw(_("A Return Reason is required."), frappe.ValidationError)
    cert_doc = frappe.get_doc("IPC Contract Certificate", cert_name)
    member_headers = [m.boq_header for m in (cert_doc.members or ())]
    _load_and_validate_contract_headers(
        member_headers,
        user=user,
        allowed_roles=COMMERCIAL_APPROVER_ROLES | frozenset({"QS Engineer", "System Manager"}),
        lead_boq_header=cert_doc.lead_boq_header,
        contract_reference=cert_doc.contract_reference,
    )
    _lock_contract_certificate_chain(cert_doc.project, cert_doc.contract_reference, member_headers)
    cert_doc = frappe.get_doc("IPC Contract Certificate", cert_name)
    if cert_doc.status not in (
        "Submitted for Certification",
        "Consultant Signed — Pending Commercial Approval",
        "Pending Reconciliation",
    ):
        frappe.throw(_("Cannot return Contract Certificate from status '{0}'.").format(cert_doc.status))

    clean_reason = reason.strip()
    for m_row in cert_doc.members or ():
        m_doc = frappe.get_doc("IPC Calculation", m_row.ipc_calculation)
        with _ipc_transition_context(m_doc.name):
            m_doc.status = "Draft"
            m_doc.return_reason = clean_reason
            m_doc.save()

    with _contract_cert_transition_context(cert_doc.name):
        cert_doc.status = "Draft"
        cert_doc.return_reason = clean_reason
        cert_doc.save()
    return cert_doc


def record_contract_consultant_certification(
    cert_name: str,
    *,
    owner_ipc_reference: str,
    owner_ipc_document: str,
    consultant_certified_date: str,
    item_overrides_by_header: dict[str, list[dict]] | None = None,
    summary_overrides: list[dict] | None = None,
    net_override_reason_code: str | None = None,
    net_override_reason: str | None = None,
):
    """Record external signed owner certificate on multi-header Contract Certificate (FD-17).

    Reconciles each member BOQ Header via ``_reconcile_ipc_items_from_overrides`` (preserving
    per-node ``reference_rate``), aggregates member totals via ``aggregate_contract_period_headers``,
    and applies VAT / Advance / Retentions ONCE at contract level.
    """
    user = _enforce_authenticated_active_user()
    if not (owner_ipc_reference or "").strip():
        frappe.throw(_("Owner IPC Reference is required."), frappe.ValidationError)
    if not consultant_certified_date:
        frappe.throw(_("Consultant Certified Date is required."), frappe.ValidationError)

    cert_doc = frappe.get_doc("IPC Contract Certificate", cert_name)
    member_headers = [m.boq_header for m in (cert_doc.members or ())]
    ctx = _load_and_validate_contract_headers(
        member_headers,
        user=user,
        allowed_roles=IPC_PREPARER_ROLES | frozenset({"System Manager"}),
        lead_boq_header=cert_doc.lead_boq_header,
        contract_reference=cert_doc.contract_reference,
    )
    _lock_contract_certificate_chain(cert_doc.project, cert_doc.contract_reference, member_headers)
    cert_doc = frappe.get_doc("IPC Contract Certificate", cert_name)
    if cert_doc.status not in (
        "Submitted for Certification",
        "Consultant Signed — Pending Commercial Approval",
    ):
        frappe.throw(
            _("Consultant certification can only be recorded after 'Submitted for Certification'."),
            frappe.ValidationError,
        )

    file_doc = validate_private_pdf_attachment(
        owner_ipc_document,
        "IPC Contract Certificate",
        cert_doc.name,
        require_present=True,
        label=_("Owner Signed IPC Document"),
    )
    pdf_sha256 = compute_file_sha256(file_doc)

    precision = cint(cert_doc.rounding_precision_snapshot or 2)
    rounding_mode = cert_doc.rounding_mode_snapshot or "ROUND_HALF_UP"
    ov_by_hdr = item_overrides_by_header or {}
    now_str = str(now_datetime())
    cert_date_iso = getdate(consultant_certified_date).isoformat()

    member_docs = []
    orig_period_sum = ZERO
    var_period_sum = ZERO
    any_item_override_reasons = False

    for m_row in cert_doc.members or ():
        m_doc = frappe.get_doc("IPC Calculation", m_row.ipc_calculation)
        profile, tol_policy, *_rest = ctx["profiles"][m_doc.boq_header]
        rec = _reconcile_ipc_items_from_overrides(
            m_doc,
            item_overrides=ov_by_hdr.get(m_doc.boq_header),
            tol_cfg=_tolerance_policy_dict(tol_policy),
            precision=precision,
            rounding_mode=rounding_mode,
            deduction_mode=m_doc.deduction_mode_snapshot or profile.deduction_mode or "none",
        )
        m_prior_cum = to_decimal(m_doc.prior_cumulative_net_certified_work)
        m_period_net = round_currency(
            rec["cum_net_after"] - m_prior_cum, precision=precision, rounding_mode=rounding_mode
        )
        orig_period_sum = round_currency(
            orig_period_sum + rec["orig_period_gross"], precision=precision, rounding_mode=rounding_mode
        )
        var_period_sum = round_currency(
            var_period_sum + rec["var_period_gross"], precision=precision, rounding_mode=rounding_mode
        )
        if rec["has_item_reasons"]:
            any_item_override_reasons = True

        with _ipc_transition_context(m_doc.name):
            m_doc.owner_ipc_reference = owner_ipc_reference.strip()
            m_doc.owner_ipc_document = file_doc.file_url
            m_doc.owner_ipc_document_hash = pdf_sha256
            m_doc.consultant_certified_date = cert_date_iso
            m_doc.consultant_recorded_by = user
            m_doc.consultant_recorded_on = now_str
            m_doc.cumulative_gross_before_deductions = dec_str(rec["cum_gross_before"])
            m_doc.cumulative_progress_deductions = dec_str(rec["cum_progress_ded"])
            m_doc.cumulative_net_certified_work = dec_str(rec["cum_net_after"])
            m_doc.period_net_certified_work = dec_str(m_period_net)
            m_doc.owner_certified_net_payable = dec_str(m_period_net)
            m_doc.approved_net_payable = dec_str(m_period_net)
            m_doc.save()
        member_docs.append(m_doc)

    header_summaries = _contract_header_summaries_from_docs(member_docs, precision, rounding_mode)
    adv_pol, _init_ret, _final_ret = _load_contract_policies_from_cert(cert_doc)
    adv_rem_before = to_decimal(adv_pol.remaining_advance_balance) if adv_pol else None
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
        has_item_reasons=any_item_override_reasons,
        precision=precision,
        rounding_mode=rounding_mode,
        header_summaries=header_summaries,
    )

    agg = bridge_res["agg"]
    computed_net = bridge_res["computed_net"]
    next_status = (
        "Pending Reconciliation" if computed_net < ZERO else "Consultant Signed — Pending Commercial Approval"
    )

    for m_doc in member_docs:
        with _ipc_transition_context(m_doc.name):
            m_doc.status = next_status
            m_doc.save()

    with _contract_cert_transition_context(cert_doc.name):
        cert_doc.owner_ipc_reference = owner_ipc_reference.strip()
        cert_doc.owner_ipc_document = file_doc.file_url
        cert_doc.owner_ipc_document_hash = pdf_sha256
        cert_doc.consultant_certified_date = cert_date_iso
        cert_doc.consultant_recorded_by = user
        cert_doc.consultant_recorded_on = now_str
        cert_doc.cumulative_gross_before_deductions = dec_str(agg["cumulative_gross_before_deductions"])
        cert_doc.cumulative_progress_deductions = dec_str(agg["cumulative_progress_deductions"])
        cert_doc.cumulative_net_certified_work = dec_str(agg["cumulative_net_certified_work"])
        cert_doc.period_net_certified_work = dec_str(agg["period_net_certified_work"])
        cert_doc.owner_certified_net_payable = dec_str(bridge_res["owner_net"])
        cert_doc.approved_net_payable = dec_str(computed_net)
        cert_doc.cumulative_current_net_payable = dec_str(bridge_res["curr_cum_net_payable"])
        cert_doc.net_override_amount = dec_str(bridge_res["net_override_amt"])
        if net_override_reason_code is not None:
            cert_doc.net_override_reason_code = net_override_reason_code
        if net_override_reason is not None:
            cert_doc.net_override_reason = net_override_reason
        cert_doc.set("members", _member_rows_payload(member_docs))
        cert_doc.set("financial_summary", bridge_res["final_summary_rows"])
        cert_doc.status = next_status
        cert_doc.save()
    return cert_doc


def record_contract_negative_reconciliation_stamp(cert_name: str, role_type: str):
    """Record independent QS / Commercial / Finance sign-off on ``Pending Reconciliation`` Contract Certificate."""
    user = _enforce_authenticated_active_user()
    role_key = (role_type or "").strip()
    if role_key not in ("QS", "Commercial", "Finance"):
        frappe.throw(_("role_type must be one of QS, Commercial, or Finance."))

    cert_doc = frappe.get_doc("IPC Contract Certificate", cert_name)
    member_headers = [m.boq_header for m in (cert_doc.members or ())]
    if role_key == "QS":
        allowed = frozenset({"QS Engineer"})
        if not _has_explicit_role(user, allowed):
            frappe.throw(
                _("Explicit QS Engineer role is required for QS reconciliation stamp."),
                frappe.PermissionError,
            )
    elif role_key == "Commercial":
        allowed = COMMERCIAL_APPROVER_ROLES
        if not _has_explicit_role(user, allowed):
            frappe.throw(
                _("Explicit Contracts Manager or Construction Owner role is required."),
                frappe.PermissionError,
            )
    else:
        allowed = FINANCE_VERIFIER_ROLES
        if not _has_explicit_role(user, allowed):
            frappe.throw(
                _("Explicit Accountant or Accounts Manager role is required."),
                frappe.PermissionError,
            )

    _load_and_validate_contract_headers(
        member_headers,
        user=user,
        allowed_roles=allowed,
        lead_boq_header=cert_doc.lead_boq_header,
        contract_reference=cert_doc.contract_reference,
        require_explicit_role=True,
    )
    if cert_doc.status != "Pending Reconciliation":
        frappe.throw(_("Reconciliation stamps apply only to Pending Reconciliation Contract Certificates."))

    _lock_contract_certificate_chain(cert_doc.project, cert_doc.contract_reference, member_headers)
    cert_doc = frappe.get_doc("IPC Contract Certificate", cert_name)
    frappe.has_permission("IPC Contract Certificate", "read", doc=cert_doc, user=user, throw=True)
    now_str = str(now_datetime())
    with _contract_cert_transition_context(cert_doc.name):
        if role_key == "QS":
            if cert_doc.commercial_approver == user or cert_doc.finance_verified_by == user:
                frappe.throw(
                    _("Segregation of Duties violation across negative reconciliation stamps."),
                    frappe.PermissionError,
                )
            cert_doc.qs_reconciled_by = user
            cert_doc.qs_reconciled_on = now_str
        elif role_key == "Commercial":
            if cert_doc.qs_reconciled_by == user or cert_doc.finance_verified_by == user:
                frappe.throw(
                    _("Segregation of Duties violation across negative reconciliation stamps."),
                    frappe.PermissionError,
                )
            cert_doc.commercial_approver = user
            cert_doc.commercial_approval_time = now_str
        else:
            if cert_doc.qs_reconciled_by == user or cert_doc.commercial_approver == user:
                frappe.throw(
                    _("Segregation of Duties violation across negative reconciliation stamps."),
                    frappe.PermissionError,
                )
            cert_doc.finance_verified_by = user
            cert_doc.finance_verified_on = now_str
        cert_doc.save(ignore_permissions=(role_key == "Finance"))
    return cert_doc


def approve_contract_certificate_commercial(cert_name: str):
    """Independently approve multi-header Contract Certificate -> ``Commercial Approved``."""
    user = _enforce_authenticated_active_user()
    if not _has_explicit_role(user, COMMERCIAL_APPROVER_ROLES):
        frappe.throw(
            _("Only an explicit Contracts Manager or Construction Owner can grant Commercial Approval."),
            frappe.PermissionError,
        )

    cert_doc = frappe.get_doc("IPC Contract Certificate", cert_name)
    member_headers = [m.boq_header for m in (cert_doc.members or ())]
    ctx = _load_and_validate_contract_headers(
        member_headers,
        user=user,
        allowed_roles=COMMERCIAL_APPROVER_ROLES,
        lead_boq_header=cert_doc.lead_boq_header,
        contract_reference=cert_doc.contract_reference,
        require_explicit_role=True,
    )
    _lock_contract_certificate_chain(cert_doc.project, cert_doc.contract_reference, member_headers)
    cert_doc = frappe.get_doc("IPC Contract Certificate", cert_name)

    if cert_doc.status == "Commercial Approved":
        if _verify_approved_snapshot_hash(cert_doc, is_contract_cert=True):
            return cert_doc
        frappe.throw(
            _("Contract Certificate '{0}' was modified concurrently. Reload and inspect.").format(
                cert_doc.name
            ),
            frappe.ValidationError,
        )

    if cert_doc.status not in (
        "Consultant Signed — Pending Commercial Approval",
        "Pending Reconciliation",
    ):
        frappe.throw(
            _(
                "Contract Certificate must be Consultant Signed before Commercial Approval (current: {0})."
            ).format(cert_doc.status),
            frappe.ValidationError,
        )

    prior_actors = {
        a for a in (cert_doc.prepared_by, cert_doc.submitted_by, cert_doc.consultant_recorded_by) if a
    }
    if user in prior_actors:
        frappe.throw(
            _(
                "Segregation of Duties violation: Commercial Approver cannot be the preparer, submitter, or consultant-certificate recorder."
            ),
            frappe.PermissionError,
        )

    if cert_doc.status == "Pending Reconciliation":
        if not (cert_doc.qs_reconciled_by and cert_doc.finance_verified_by):
            frappe.throw(
                _(
                    "Negative Contract Certificate approval requires QS and Finance reconciliation stamps first."
                ),
                frappe.ValidationError,
            )
        if user in {cert_doc.qs_reconciled_by, cert_doc.finance_verified_by}:
            frappe.throw(
                _(
                    "Segregation of Duties violation: Commercial Approver must differ from QS and Finance stamps."
                ),
                frappe.PermissionError,
            )

    file_doc = validate_private_pdf_attachment(
        cert_doc.owner_ipc_document,
        "IPC Contract Certificate",
        cert_doc.name,
        require_present=True,
        label=_("Owner Signed IPC Document"),
    )
    pdf_sha = compute_file_sha256(file_doc)
    if cert_doc.owner_ipc_document_hash and pdf_sha != cert_doc.owner_ipc_document_hash:
        frappe.throw(
            _("Owner Signed IPC Document SHA-256 mismatch; re-upload the signed certificate."),
            frappe.ValidationError,
        )

    precision = cint(cert_doc.rounding_precision_snapshot or 2)
    rounding_mode = cert_doc.rounding_mode_snapshot or "ROUND_HALF_UP"
    member_docs = [frappe.get_doc("IPC Calculation", m.ipc_calculation) for m in (cert_doc.members or ())]

    for m_doc in member_docs:
        tol_policy = ctx["profiles"][m_doc.boq_header][1]
        _enforce_ipc_items_ad04_before_approval(
            m_doc,
            tol_cfg=_tolerance_policy_dict(tol_policy),
            precision=precision,
            rounding_mode=rounding_mode,
        )

    adv_pol, init_ret, final_ret = _load_contract_policies_from_cert(cert_doc)
    adv_rem_before = to_decimal(adv_pol.remaining_advance_balance) if adv_pol else None
    summary_dicts = [
        {
            "component_type": row.component_type,
            "direction": row.direction or FINANCIAL_COMPONENT_DIRECTIONS[row.component_type],
            "system_calculated_amount": row.system_calculated_amount,
            "owner_certified_amount": row.owner_certified_amount,
            "approved_amount": row.approved_amount,
            "variance_reason_code": row.variance_reason_code,
            "variance_reason": row.variance_reason,
            "supporting_evidence": row.supporting_evidence,
            "approval_status": "Approved",
            "cumulative_previous_amount": row.cumulative_previous_amount,
            "allow_unexplained_variance": row.component_type
            in (
                "Gross Certified Work (Original)",
                "Gross Certified Work (Variations)",
                "Gross Certified Value (Total)",
                "Approved Net Payable",
            ),
        }
        for row in (cert_doc.financial_summary or ())
    ]
    agg = aggregate_contract_period_headers(
        _contract_header_summaries_from_docs(member_docs, precision, rounding_mode),
        financial_rows=summary_dicts,
        prices_include_vat=bool(cint(cert_doc.prices_include_vat_snapshot)),
        vat_withholding_applies=bool(cint(cert_doc.vat_withholding_applies_snapshot)),
        advance_remaining_before=adv_rem_before,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    bridge = agg["bridge"]
    if not bridge["is_balanced"] or bridge["computed_net_payable"] != to_decimal(
        cert_doc.approved_net_payable
    ):
        frappe.throw(
            _("Contract Certificate Financial Summary arithmetic does not tie out to Approved Net Payable."),
            frappe.ValidationError,
        )

    now_str = str(now_datetime())
    bridge_totals = compute_ipc_invoice_bridge_totals(
        bridge["rows"], precision=precision, rounding_mode=rounding_mode
    )
    cert_invoicing_status = (
        "Pending Invoice" if bridge_totals["requires_sales_invoice"] else "Zero-Net Closed"
    )
    closing_balances = _compute_closing_policy_balances(
        adv_policy=adv_pol,
        init_ret_policy=init_ret,
        final_ret_policy=final_ret,
        summary_rows=bridge["rows"],
        precision=precision,
        rounding_mode=rounding_mode,
    )

    for m_doc in member_docs:
        with _ipc_transition_context(m_doc.name):
            m_doc.owner_ipc_document_hash = pdf_sha
            m_doc.status = "Commercial Approved"
            m_doc.invoicing_status = cert_invoicing_status
            m_doc.commercial_approver = user
            m_doc.commercial_approval_time = now_str
            for item_row in m_doc.items or ():
                if (
                    to_decimal(item_row.variance_qty) != ZERO
                    or to_decimal(item_row.variance_value) != ZERO
                    or (
                        (item_row.override_reason_code or "").strip()
                        and (item_row.override_reason or "").strip()
                    )
                ):
                    item_row.override_approver = user
                    item_row.override_approval_time = now_str
            _stamp_closing_policy_balances(m_doc, closing_balances)
            m_doc.approved_snapshot_sha256 = _compute_approved_snapshot_hash(m_doc)
            m_doc.save()
        _rollup_approved_ipc_to_boq(m_doc, skip_contract_financial_policies=True)

    with _contract_cert_transition_context(cert_doc.name):
        cert_doc.owner_ipc_document_hash = pdf_sha
        cert_doc.status = "Commercial Approved"
        cert_doc.invoicing_status = cert_invoicing_status
        cert_doc.commercial_approver = user
        cert_doc.commercial_approval_time = now_str
        for row in cert_doc.financial_summary or ():
            row.approval_status = "Approved"
        _stamp_closing_policy_balances(cert_doc, closing_balances)
        cert_doc.approved_snapshot_sha256 = _compute_contract_cert_approved_snapshot_hash(cert_doc)
        cert_doc.save()

    _rollup_financial_policies(
        adv_policy=adv_pol,
        init_ret_policy=init_ret,
        final_ret_policy=final_ret,
        summary_rows=cert_doc.financial_summary,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    return cert_doc


def reject_contract_certificate(cert_name: str, *, reason: str):
    """Terminate an unapproved multi-header Contract Certificate and all members as ``Rejected``."""
    user = _enforce_authenticated_active_user()
    if not (reason or "").strip():
        frappe.throw(_("Rejection Reason is required."), frappe.ValidationError)
    cert_doc = frappe.get_doc("IPC Contract Certificate", cert_name)
    member_headers = [m.boq_header for m in (cert_doc.members or ())]
    _load_and_validate_contract_headers(
        member_headers,
        user=user,
        allowed_roles=COMMERCIAL_APPROVER_ROLES | frozenset({"System Manager"}),
        lead_boq_header=cert_doc.lead_boq_header,
        contract_reference=cert_doc.contract_reference,
    )
    _lock_contract_certificate_chain(cert_doc.project, cert_doc.contract_reference, member_headers)
    cert_doc = frappe.get_doc("IPC Contract Certificate", cert_name)
    if cert_doc.status in APPROVED_IPC_STATUSES | frozenset({"Rejected", "Superseded"}):
        frappe.throw(_("Cannot reject Contract Certificate in status '{0}'.").format(cert_doc.status))
    if cert_doc.submitted_by and cert_doc.submitted_by == user:
        frappe.throw(
            _(
                "Segregation of Duties violation: Contract Certificate submitter cannot reject their own certificate."
            ),
            frappe.PermissionError,
        )

    clean_reason = reason.strip()
    for m_row in cert_doc.members or ():
        m_doc = frappe.get_doc("IPC Calculation", m_row.ipc_calculation)
        with _ipc_transition_context(m_doc.name):
            m_doc.status = "Rejected"
            m_doc.rejection_reason = clean_reason
            m_doc.save()

    with _contract_cert_transition_context(cert_doc.name):
        cert_doc.status = "Rejected"
        cert_doc.rejection_reason = clean_reason
        cert_doc.save()
    return cert_doc
