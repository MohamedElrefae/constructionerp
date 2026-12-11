"""Phase 2 Slice 2C Governed IPC Adjustment / Correction & Supersession Service (Section 11).

Enforces:
- Permanent immutability of ``Commercial Approved`` IPCs & Contract Certificates: adjustments
  never mutate or unlock historical certificates in place.
- Exact ``Decimal`` delta calculation and D12 negative-line classification enforcement.
- Mandatory private ``%PDF-`` + SHA-256 supporting evidence and strict SoD (``Accountant`` /
  ``Accounts Manager`` Finance verification + independent ``Contracts Manager`` / ``Construction Owner``
  Commercial approval — zero Administrator bypass).
- Governed ``Full Certificate Supersession`` preserving the original as ``Superseded`` while linking
  a fresh Draft replacement for the period and rewinding BOQ/policy rollups safely under canonical
  ``FOR UPDATE NOWAIT`` locks.
- Strict ``FD-06`` gate (blocking negative supplementary/credit invoices unless
  ``negative_ipc_invoicing_enabled == 1``).
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from construction.services.boq_transactions import current_boq_sql
from construction.services.feature_flags import is_enabled
from construction.services.ipc_engine import (
    ONE,
    ZERO,
    _derive_adjusted_item_value,
    apply_approved_adjustments_to_prior_state,
    compute_canonical_sha256,
    compute_ipc_adjustment_effects,
    dec_str,
    round_currency,
    to_decimal,
)
from construction.services.ipc_service import (
    COMMERCIAL_APPROVER_ROLES,
    FINANCE_VERIFIER_ROLES,
    IPC_PREPARER_ROLES,
    OPEN_IPC_STATUSES,
    _contract_cert_transition_context,
    _create_regular_ipc_doc_internal,
    _enforce_authenticated_active_user,
    _enforce_ipc_project_access,
    _enforce_standalone_ipc_not_contract_bound,
    _has_explicit_role,
    _ipc_rollup_context,
    _ipc_transition_context,
    _load_and_validate_contract_headers,
    _load_approved_adjustments_for_certificate,
    _load_approved_adjustments_for_ipc,
    _load_contract_policies_from_cert,
    _load_profile_and_policies,
    _load_unapplied_approved_adjustments_for_certificate,
    _lock_contract_certificate_chain,
    _lock_ipc_chain,
    _previous_approved_contract_certificate,
    _previous_approved_ipc_doc,
    prepare_contract_certificate,
)
from construction.services.quantity_revisions import (
    compute_file_sha256,
    validate_private_pdf_attachment,
)

SOURCE_IPC_CALCULATION = "IPC Calculation"
SOURCE_CONTRACT_CERTIFICATE = "IPC Contract Certificate"
VALID_SOURCE_TYPES = frozenset({SOURCE_IPC_CALCULATION, SOURCE_CONTRACT_CERTIFICATE})

_IPC_ADJUSTMENT_TRANSITION_GUARD: ContextVar[str | None] = ContextVar(
    "ipc_adjustment_transition_guard", default=None
)


@contextmanager
def _ipc_adjustment_transition_context(adjustment_name: str):
    token = _IPC_ADJUSTMENT_TRANSITION_GUARD.set(adjustment_name)
    try:
        yield
    finally:
        _IPC_ADJUSTMENT_TRANSITION_GUARD.reset(token)


def is_ipc_adjustment_transition_guard(adjustment_name: str | None) -> bool:
    return bool(adjustment_name and _IPC_ADJUSTMENT_TRANSITION_GUARD.get() == adjustment_name)


def _compute_adjustment_snapshot_hash(doc) -> str:
    payload = {
        "name": doc.name,
        "source_certificate_type": doc.source_certificate_type,
        "original_ipc_calculation": doc.get("original_ipc_calculation") or "",
        "original_contract_certificate": doc.get("original_contract_certificate") or "",
        "adjustment_type": doc.adjustment_type,
        "financial_effect": doc.financial_effect,
        "supporting_evidence_hash": doc.get("supporting_evidence_hash") or "",
        "gross_variance": dec_str(to_decimal(doc.get("gross_variance"))),
        "variance": dec_str(to_decimal(doc.get("variance"))),
        "adjusted_net_payable_is_manual": cint(doc.get("adjusted_net_payable_is_manual")),
        "advance_recovery_delta": dec_str(to_decimal(doc.get("advance_recovery_delta"))),
        "initial_retention_delta": dec_str(to_decimal(doc.get("initial_retention_delta"))),
        "final_retention_delta": dec_str(to_decimal(doc.get("final_retention_delta"))),
        "replacement_ipc_calculation": doc.get("replacement_ipc_calculation") or "",
        "replacement_contract_certificate": doc.get("replacement_contract_certificate") or "",
        "items": [
            {
                "boq_item": row.boq_item,
                "delta_qty": dec_str(to_decimal(row.delta_qty)),
                "variance_value": dec_str(to_decimal(row.variance_value)),
                "negative_classification": row.negative_classification or "None",
            }
            for row in sorted(doc.get("affected_boq_items") or (), key=lambda r: r.boq_item)
        ],
    }
    return compute_canonical_sha256(payload)


def _safe_json_bands(raw) -> list:
    if not raw:
        return []
    if isinstance(raw, list):
        return raw
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except (TypeError, ValueError):
        return []


def _collect_original_items_and_profile(source_type: str, target_doc) -> tuple[dict[str, dict], object]:
    original_items_map: dict[str, dict] = {}
    if source_type == SOURCE_IPC_CALCULATION:
        for row in target_doc.get("items") or ():
            original_items_map[row.boq_item] = {
                "boq_header": target_doc.boq_header,
                "qty": to_decimal(row.current_certified_cum_qty),
                "value": to_decimal(row.approved_value),
                "applicable_rate": to_decimal(row.get("applicable_rate")),
                "factor": to_decimal(row.get("factor") or ONE),
                "progress_retention_pct": to_decimal(row.get("progress_retention_pct")),
                "rate_bands": _safe_json_bands(row.get("rate_bands_snapshot")),
            }
        profile = frappe.get_doc("Contract Commercial Profile", target_doc.commercial_profile)
        return original_items_map, profile

    for member in target_doc.get("members") or ():
        m_doc = frappe.get_doc("IPC Calculation", member.ipc_calculation)
        for row in m_doc.get("items") or ():
            original_items_map[row.boq_item] = {
                "boq_header": m_doc.boq_header,
                "qty": to_decimal(row.current_certified_cum_qty),
                "value": to_decimal(row.approved_value),
                "applicable_rate": to_decimal(row.get("applicable_rate")),
                "factor": to_decimal(row.get("factor") or ONE),
                "progress_retention_pct": to_decimal(row.get("progress_retention_pct")),
                "rate_bands": _safe_json_bands(row.get("rate_bands_snapshot")),
            }
    profile = frappe.get_doc("Contract Commercial Profile", target_doc.lead_commercial_profile)
    return original_items_map, profile


def _collect_effective_target_baseline(
    source_type: str,
    target_doc,
    *,
    exclude_adjustment_name: str | None = None,
) -> tuple[dict[str, dict], object, Decimal, Decimal, int, str]:
    """Return effective target certificate items/gross/net after prior approved adjustments."""
    raw_items_map, profile = _collect_original_items_and_profile(source_type, target_doc)
    precision = cint(target_doc.get("rounding_precision_snapshot") or profile.get("rounding_precision") or 2)
    rounding_mode = (
        target_doc.get("rounding_mode_snapshot") or profile.get("rounding_mode") or "ROUND_HALF_UP"
    )
    raw_gross = round_currency(
        to_decimal(target_doc.get("cumulative_net_certified_work")),
        precision=precision,
        rounding_mode=rounding_mode,
    )
    raw_net = round_currency(
        to_decimal(target_doc.get("approved_net_payable")),
        precision=precision,
        rounding_mode=rounding_mode,
    )
    prior_adjs = _load_unapplied_approved_adjustments_for_certificate(source_type, target_doc)
    if exclude_adjustment_name:
        prior_adjs = [a for a in prior_adjs if (a.get("name") or "") != exclude_adjustment_name]
    if not prior_adjs:
        return raw_items_map, profile, raw_gross, raw_net, precision, rounding_mode

    eff_state = apply_approved_adjustments_to_prior_state(
        prior_items_map=raw_items_map,
        prior_cumulative_net_certified_work=raw_gross,
        prior_cumulative_net_payable=raw_net,
        approved_adjustments=prior_adjs,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    effective_items_map: dict[str, dict] = {}
    for item_id, meta in raw_items_map.items():
        eff = eff_state["items"].get(item_id)
        effective_items_map[item_id] = {
            **meta,
            "qty": eff["qty"] if eff is not None else meta["qty"],
            "value": eff["value"] if eff is not None else meta["value"],
        }

    target_field = (
        "original_contract_certificate"
        if source_type == SOURCE_CONTRACT_CERTIFICATE
        else "original_ipc_calculation"
    )
    effective_prior_net = raw_net
    for adj in prior_adjs:
        if (adj.get(target_field) or "") == target_doc.name:
            effective_prior_net = round_currency(
                effective_prior_net + to_decimal(adj.get("variance")),
                precision=precision,
                rounding_mode=rounding_mode,
            )

    return (
        effective_items_map,
        profile,
        eff_state["cumulative_net_certified_work"],
        effective_prior_net,
        precision,
        rounding_mode,
    )


def _resolve_adjusted_net_payable_arg(doc, *, is_new: bool = False, prev_doc=None):
    """Resolve manual vs auto-calculated Adjusted Net Payable without inferring from the formula."""
    if (doc.get("adjustment_type") or "").strip() == "Full Certificate Supersession":
        return None
    raw_adj_net = doc.get("adjusted_net_payable")
    has_value = raw_adj_net not in (None, "")
    curr_flag = cint(doc.get("adjusted_net_payable_is_manual")) == 1

    if is_new or prev_doc is None:
        return raw_adj_net if (curr_flag and has_value) else None

    if not has_value:
        return None

    prev_flag = cint(prev_doc.get("adjusted_net_payable_is_manual")) == 1
    if curr_flag != prev_flag:
        return raw_adj_net if curr_flag else None

    if prev_flag:
        return raw_adj_net

    prev_adj_net = prev_doc.get("adjusted_net_payable")
    if prev_adj_net in (None, "") or to_decimal(raw_adj_net) != to_decimal(prev_adj_net):
        return raw_adj_net
    return None


def _computed_item_rows_payload(computed: dict) -> list[dict]:
    return [
        {
            "boq_item": row["boq_item"],
            "boq_header": row["boq_header"],
            "prior_approved_qty": dec_str(row["prior_approved_qty"]),
            "adjusted_qty": dec_str(row["adjusted_qty"]),
            "delta_qty": dec_str(row["delta_qty"]),
            "prior_approved_value": dec_str(row["prior_approved_value"]),
            "adjusted_value": dec_str(row["adjusted_value"]),
            "variance_value": dec_str(row["variance_value"]),
            "negative_classification": row["negative_classification"],
            "item_reason": row["item_reason"],
        }
        for row in computed["rows"]
    ]


def _apply_computed_effects_to_doc(doc, computed: dict) -> None:
    doc.prior_approved_gross = dec_str(computed["prior_approved_gross"])
    doc.adjusted_gross = dec_str(computed["adjusted_gross"])
    doc.gross_variance = dec_str(computed["gross_variance"])
    doc.prior_approved_net_payable = dec_str(computed["prior_approved_net_payable"])
    doc.adjusted_net_payable = dec_str(computed["adjusted_net_payable"])
    doc.adjusted_net_payable_is_manual = 1 if computed.get("adjusted_net_payable_is_manual") else 0
    doc.variance = dec_str(computed["variance"])
    doc.advance_recovery_delta = dec_str(computed["advance_recovery_delta"])
    doc.initial_retention_delta = dec_str(computed["initial_retention_delta"])
    doc.final_retention_delta = dec_str(computed["final_retention_delta"])
    doc.prior_approved_values_json = json.dumps(
        computed["prior_approved_values"], sort_keys=True, ensure_ascii=False
    )
    doc.adjusted_values_json = json.dumps(computed["adjusted_values"], sort_keys=True, ensure_ascii=False)
    doc.set("affected_boq_items", _computed_item_rows_payload(computed))


def _compute_adjustment_review_hash(doc, *, pdf_sha: str) -> str:
    payload = {
        "source_certificate_type": (doc.get("source_certificate_type") or "").strip(),
        "original_ipc_calculation": (doc.get("original_ipc_calculation") or "").strip(),
        "original_contract_certificate": (doc.get("original_contract_certificate") or "").strip(),
        "adjustment_type": (doc.get("adjustment_type") or "").strip(),
        "financial_effect": (doc.get("financial_effect") or "").strip(),
        "reason": (doc.get("reason") or "").strip(),
        "supporting_evidence": (doc.get("supporting_evidence") or "").strip(),
        "supporting_evidence_hash": (pdf_sha or "").strip(),
        "prior_approved_gross": dec_str(to_decimal(doc.get("prior_approved_gross"))),
        "adjusted_gross": dec_str(to_decimal(doc.get("adjusted_gross"))),
        "gross_variance": dec_str(to_decimal(doc.get("gross_variance"))),
        "prior_approved_net_payable": dec_str(to_decimal(doc.get("prior_approved_net_payable"))),
        "adjusted_net_payable": dec_str(to_decimal(doc.get("adjusted_net_payable"))),
        "adjusted_net_payable_is_manual": cint(doc.get("adjusted_net_payable_is_manual")),
        "variance": dec_str(to_decimal(doc.get("variance"))),
        "advance_recovery_delta": dec_str(to_decimal(doc.get("advance_recovery_delta"))),
        "initial_retention_delta": dec_str(to_decimal(doc.get("initial_retention_delta"))),
        "final_retention_delta": dec_str(to_decimal(doc.get("final_retention_delta"))),
        "items": [
            {
                "boq_item": (r.get("boq_item") or "").strip(),
                "boq_header": (r.get("boq_header") or "").strip(),
                "prior_approved_qty": dec_str(to_decimal(r.get("prior_approved_qty"))),
                "adjusted_qty": dec_str(to_decimal(r.get("adjusted_qty"))),
                "delta_qty": dec_str(to_decimal(r.get("delta_qty"))),
                "prior_approved_value": dec_str(to_decimal(r.get("prior_approved_value"))),
                "adjusted_value": dec_str(to_decimal(r.get("adjusted_value"))),
                "variance_value": dec_str(to_decimal(r.get("variance_value"))),
                "negative_classification": (r.get("negative_classification") or "None").strip() or "None",
                "item_reason": (r.get("item_reason") or "").strip(),
            }
            for r in sorted(doc.get("affected_boq_items") or (), key=lambda x: x.get("boq_item") or "")
        ],
    }
    return compute_canonical_sha256(payload)


def _normalize_reviewable_items(doc) -> list[dict]:
    rows = []
    for r in doc.get("affected_boq_items") or ():
        raw_qty = r.get("adjusted_qty")
        raw_val = r.get("adjusted_value")
        rows.append(
            {
                "boq_item": (r.get("boq_item") or "").strip(),
                "adjusted_qty": (dec_str(to_decimal(raw_qty)) if raw_qty not in (None, "") else ""),
                "adjusted_value": (dec_str(to_decimal(raw_val)) if raw_val not in (None, "") else ""),
                "negative_classification": (r.get("negative_classification") or "None").strip() or "None",
                "item_reason": (r.get("item_reason") or "").strip(),
            }
        )
    rows.sort(key=lambda x: x["boq_item"])
    return rows


def _reviewable_inputs_changed(prev_doc, curr_doc) -> bool:
    for field in (
        "source_certificate_type",
        "original_ipc_calculation",
        "original_contract_certificate",
        "adjustment_type",
        "financial_effect",
        "reason",
        "supporting_evidence",
    ):
        if (prev_doc.get(field) or "").strip() != (curr_doc.get(field) or "").strip():
            return True
    if cint(prev_doc.get("adjusted_net_payable_is_manual")) != cint(
        curr_doc.get("adjusted_net_payable_is_manual")
    ):
        return True
    for dec_field in (
        "adjusted_net_payable",
        "advance_recovery_delta",
        "initial_retention_delta",
        "final_retention_delta",
    ):
        prev_v = prev_doc.get(dec_field)
        curr_v = curr_doc.get(dec_field)
        if (prev_v in (None, "")) != (curr_v in (None, "")):
            return True
        if prev_v not in (None, "") and to_decimal(prev_v) != to_decimal(curr_v):
            return True
    return _normalize_reviewable_items(prev_doc) != _normalize_reviewable_items(curr_doc)


def _throw_adjustment_validation_error(exc: ValueError) -> None:
    """Translate structured pure-engine IPC validation errors at the Frappe boundary."""
    code = getattr(exc, "code", None)
    args = getattr(exc, "message_args", ())
    if code == "unsupported_adjustment_type":
        frappe.throw(_("Unsupported adjustment_type: {0}").format(*args), frappe.ValidationError)
    if code == "unsupported_financial_effect":
        frappe.throw(_("Unsupported financial_effect: {0}").format(*args), frappe.ValidationError)
    if code == "opening_baseline_supersession":
        frappe.throw(
            _("Opening baseline IPC-000 cannot undergo Full Certificate Supersession."),
            frappe.ValidationError,
        )
    if code == "missing_boq_item":
        frappe.throw(_("Each affected adjustment row must specify boq_item."), frappe.ValidationError)
    if code == "duplicate_boq_item":
        frappe.throw(_("Duplicate BOQ Item '{0}' in IPC Adjustment.").format(*args), frappe.ValidationError)
    if code == "boq_item_not_on_target":
        frappe.throw(
            _("BOQ Item '{0}' is not present on the target certificate.").format(*args),
            frappe.ValidationError,
        )
    if code == "negative_adjusted_qty":
        frappe.throw(
            _("Item '{0}' adjusted_qty cannot be negative ({1}).").format(*args),
            frappe.ValidationError,
        )
    if code == "reversal_cannot_increase":
        frappe.throw(
            _("Item Reversal for '{0}' cannot increase quantity or value.").format(*args),
            frappe.ValidationError,
        )
    if code == "missing_negative_classification":
        frappe.throw(
            _("Item '{0}' has negative adjustment movement; D12 negative_classification is required.").format(
                *args
            ),
            frappe.ValidationError,
        )
    if code == "missing_item_reason":
        frappe.throw(
            _("Item '{0}' has negative adjustment movement; item_reason is required.").format(*args),
            frappe.ValidationError,
        )
    if code == "missing_affected_items":
        frappe.throw(_("{0} requires at least one affected BOQ Item.").format(*args), frappe.ValidationError)
    if code == "decimal_must_be_numeric":
        frappe.throw(_("{0} must be numeric.").format(*args), frappe.ValidationError)
    if code == "decimal_no_binary_float":
        frappe.throw(
            _("{0} cannot be a binary float; pass Decimal or string.").format(*args),
            frappe.ValidationError,
        )
    if code == "decimal_invalid_number":
        frappe.throw(_("{0} must be a valid number.").format(*args), frappe.ValidationError)
    if code == "decimal_must_be_finite":
        frappe.throw(_("{0} must be a finite number.").format(*args), frappe.ValidationError)
    if code == "unsupported_rounding_mode":
        frappe.throw(_("Unsupported rounding mode: {0}").format(*args), frappe.ValidationError)
    if code == "unsupported_rounding_precision":
        frappe.throw(_("Unsupported rounding precision: {0}").format(*args), frappe.ValidationError)
    if code == "negative_certified_qty_band":
        frappe.throw(
            _("Certified quantity cannot be negative in band valuation."),
            frappe.ValidationError,
        )
    if code == "non_positive_pricing_factor":
        frappe.throw(_("Pricing factor must be greater than zero."), frappe.ValidationError)
    frappe.throw(_("IPC adjustment validation failed: {0}").format(str(exc)), frappe.ValidationError)


def sync_ipc_adjustment_doc_on_validate(doc, *, is_new: bool, prev_doc=None) -> None:
    """Authoritatively recompute deltas on Desk/raw saves and invalidate stale Finance stamps."""
    user = _enforce_authenticated_active_user()
    if not is_enabled("enable_ipc_certification"):
        frappe.throw(
            _("Enable IPC Certification in Construction Settings before creating IPC Adjustments."),
            frappe.ValidationError,
        )

    src_type = (doc.get("source_certificate_type") or "").strip()
    target_name = (
        doc.get("original_contract_certificate")
        if src_type == SOURCE_CONTRACT_CERTIFICATE
        else doc.get("original_ipc_calculation")
    )
    target_doc = frappe.get_doc(src_type, target_name)
    _enforce_source_read_and_roles(
        user,
        src_type,
        target_doc,
        IPC_PREPARER_ROLES | frozenset({"System Manager"}),
    )

    if target_doc.status not in ("Commercial Approved", "Opening Locked"):
        frappe.throw(
            _(
                "IPC Adjustments only apply to 'Commercial Approved' or 'Opening Locked' certificates (current: {0})."
            ).format(target_doc.status),
            frappe.ValidationError,
        )
    if (src_type == SOURCE_IPC_CALCULATION and (target_doc.get("superseded_by_ipc") or "").strip()) or (
        src_type == SOURCE_CONTRACT_CERTIFICATE
        and (target_doc.get("superseded_by_certificate") or "").strip()
    ):
        frappe.throw(
            _("Certificate '{0}' has already been superseded.").format(target_doc.name),
            frappe.ValidationError,
        )

    orig_items_map, profile, prior_gross, prior_net, precision, rounding_mode = (
        _collect_effective_target_baseline(
            src_type,
            target_doc,
            exclude_adjustment_name=None if is_new else doc.name,
        )
    )

    prev_rows_by_item = {
        (r.get("boq_item") or "").strip(): r
        for r in ((prev_doc.get("affected_boq_items") or ()) if prev_doc else ())
    }
    affected_input = []
    for row in doc.get("affected_boq_items") or ():
        item_id = (row.get("boq_item") or "").strip()
        raw_qty = row.get("adjusted_qty")
        raw_val = row.get("adjusted_value")
        prev_row = prev_rows_by_item.get(item_id) if (not is_new and prev_doc) else None
        if prev_row and item_id in orig_items_map:
            prev_qty = (
                to_decimal(prev_row.get("adjusted_qty"))
                if prev_row.get("adjusted_qty") not in (None, "")
                else orig_items_map[item_id]["qty"]
            )
            curr_qty = to_decimal(raw_qty) if raw_qty not in (None, "") else orig_items_map[item_id]["qty"]
            prev_val = (
                round_currency(
                    prev_row.get("adjusted_value"), precision=precision, rounding_mode=rounding_mode
                )
                if prev_row.get("adjusted_value") not in (None, "")
                else None
            )
            curr_val = (
                round_currency(raw_val, precision=precision, rounding_mode=rounding_mode)
                if raw_val not in (None, "")
                else None
            )
            if curr_qty != prev_qty and prev_val is not None and curr_val == prev_val:
                orig = orig_items_map[item_id]
                ref_prior_qty = (
                    to_decimal(prev_row.get("prior_approved_qty"))
                    if prev_row.get("prior_approved_qty") not in (None, "")
                    else orig["qty"]
                )
                ref_prior_val = round_currency(
                    prev_row.get("prior_approved_value")
                    if prev_row.get("prior_approved_value") not in (None, "")
                    else orig["value"],
                    precision=precision,
                    rounding_mode=rounding_mode,
                )
                derived_prev = _derive_adjusted_item_value(
                    orig,
                    prev_qty,
                    ref_prior_qty,
                    ref_prior_val,
                    precision=precision,
                    rounding_mode=rounding_mode,
                )
                if prev_val == derived_prev:
                    raw_val = None
        affected_input.append(
            {
                "boq_item": item_id,
                "adjusted_qty": raw_qty,
                "adjusted_value": raw_val,
                "negative_classification": row.get("negative_classification"),
                "item_reason": row.get("item_reason"),
            }
        )

    adj_net_arg = _resolve_adjusted_net_payable_arg(
        doc,
        is_new=is_new,
        prev_doc=None if is_new else prev_doc,
    )

    try:
        computed = compute_ipc_adjustment_effects(
            adjustment_type=doc.get("adjustment_type"),
            financial_effect=doc.get("financial_effect"),
            original_items_map=orig_items_map,
            affected_items_input=affected_input,
            prior_approved_gross=prior_gross,
            prior_approved_net_payable=prior_net,
            adjusted_net_payable=adj_net_arg,
            advance_recovery_delta=doc.get("advance_recovery_delta") or 0,
            initial_retention_delta=doc.get("initial_retention_delta") or 0,
            final_retention_delta=doc.get("final_retention_delta") or 0,
            original_invoicing_status=target_doc.get("invoicing_status") or "Pending Invoice",
            original_is_opening_baseline=bool(cint(target_doc.get("is_opening_baseline"))),
            precision=precision,
            rounding_mode=rounding_mode,
        )
    except ValueError as exc:
        _throw_adjustment_validation_error(exc)

    _enforce_fd06_and_supersession_preconditions(
        adjustment_type=computed["adjustment_type"],
        financial_effect=computed["financial_effect"],
        variance=computed["variance"],
        target_doc=target_doc,
        profile=profile,
    )

    prev_review_hash = (
        _compute_adjustment_review_hash(prev_doc, pdf_sha=prev_doc.get("supporting_evidence_hash") or "")
        if (not is_new and prev_doc)
        else ""
    )
    inputs_changed = bool(not is_new and prev_doc and _reviewable_inputs_changed(prev_doc, doc))
    _apply_computed_effects_to_doc(doc, computed)
    curr_review_hash = _compute_adjustment_review_hash(doc, pdf_sha=doc.get("supporting_evidence_hash") or "")
    review_changed = bool(
        not is_new and prev_doc and (inputs_changed or prev_review_hash != curr_review_hash)
    )

    if is_new:
        doc.prepared_by = user
        doc.status = "Pending Finance Review" if computed["requires_finance_verification"] else "Draft"
    elif review_changed:
        doc.finance_verified_by = None
        doc.finance_verified_on = None
        doc.finance_verified_snapshot_sha256 = None
        if (prev_doc.get("supporting_evidence") or "").strip() != (
            doc.get("supporting_evidence") or ""
        ).strip():
            doc.supporting_evidence_hash = None
        doc.status = "Pending Finance Review" if computed["requires_finance_verification"] else "Draft"


def _enforce_source_read_and_roles(user: str, source_type: str, target_doc, allowed_roles: frozenset[str]):
    if source_type == SOURCE_IPC_CALCULATION:
        _enforce_standalone_ipc_not_contract_bound(target_doc, "IPC Adjustment")
        _enforce_ipc_project_access(user, target_doc.project, target_doc.boq_header)
        frappe.has_permission("IPC Calculation", "read", doc=target_doc, user=user, throw=True)
        if user != "Administrator" and not _has_explicit_role(user, allowed_roles):
            frappe.throw(_("Not permitted to access IPC Adjustment."), frappe.PermissionError)
        return

    member_headers = [m.boq_header for m in (target_doc.members or ())]
    _load_and_validate_contract_headers(
        member_headers,
        user=user,
        allowed_roles=allowed_roles,
        lead_boq_header=target_doc.lead_boq_header,
        contract_reference=target_doc.contract_reference,
    )
    frappe.has_permission("IPC Contract Certificate", "read", doc=target_doc, user=user, throw=True)
    for m in target_doc.members or ():
        m_doc = frappe.get_doc("IPC Calculation", m.ipc_calculation)
        frappe.has_permission("IPC Calculation", "read", doc=m_doc, user=user, throw=True)


def _enforce_fd06_and_supersession_preconditions(
    *,
    adjustment_type: str,
    financial_effect: str,
    variance: Decimal,
    target_doc,
    profile,
) -> None:
    if financial_effect == "Issue Supplementary/Credit Invoice" and variance < ZERO:
        if cint(profile.get("negative_ipc_invoicing_enabled")) != 1:
            frappe.throw(
                _(
                    "DEC-09 / FD-06 gate: negative supplementary/credit invoice adjustments are disabled until Finance confirms Credit Note treatment."
                ),
                frappe.ValidationError,
            )

    if (
        adjustment_type == "Full Certificate Supersession"
        or financial_effect == "Supersede Prior Unsettled Invoice"
    ):
        if cint(target_doc.is_opening_baseline) == 1:
            frappe.throw(
                _(
                    "Opening baseline IPC-000 cannot be superseded; use a governed opening adjustment instead."
                ),
                frappe.ValidationError,
            )
        if (
            (target_doc.get("active_invoice_lock") or "").strip()
            or (target_doc.get("linked_sales_invoice") or "").strip()
            or target_doc.get("invoicing_status") in ("Draft Invoice Linked", "Invoiced")
        ):
            frappe.throw(
                _(
                    "Cannot supersede certificate '{0}' while an active or draft Sales Invoice is linked. Cancel or delete the Sales Invoice first."
                ).format(target_doc.name),
                frappe.ValidationError,
            )


def _next_revision_number(existing_numbers: list[str], original_number: str) -> str:
    base = original_number.split("-R")[0]
    existing = set(existing_numbers or ())
    rev = 1
    while f"{base}-R{rev}" in existing:
        rev += 1
    return f"{base}-R{rev}"


def create_ipc_adjustment(
    *,
    source_certificate_type: str,
    target_certificate_name: str,
    adjustment_type: str,
    financial_effect: str,
    reason: str,
    supporting_evidence: str | None = None,
    affected_boq_items: list[dict] | None = None,
    adjusted_net_payable=None,
    advance_recovery_delta=0,
    initial_retention_delta=0,
    final_retention_delta=0,
):
    """Create a Draft (or Pending Finance Review) governed IPC Adjustment against an approved certificate."""
    user = _enforce_authenticated_active_user()
    if not is_enabled("enable_ipc_certification"):
        frappe.throw(
            _("Enable IPC Certification in Construction Settings before creating IPC Adjustments."),
            frappe.ValidationError,
        )
    src_type = (source_certificate_type or "").strip()
    if src_type not in VALID_SOURCE_TYPES:
        frappe.throw(
            _("Source Certificate Type must be 'IPC Calculation' or 'IPC Contract Certificate'."),
            frappe.ValidationError,
        )
    if not frappe.db.exists(src_type, target_certificate_name):
        frappe.throw(
            _("{0} '{1}' does not exist.").format(src_type, target_certificate_name),
            frappe.DoesNotExistError,
        )
    if not (reason or "").strip():
        frappe.throw(_("Adjustment Reason is required."), frappe.ValidationError)

    target_doc = frappe.get_doc(src_type, target_certificate_name)
    _enforce_source_read_and_roles(
        user,
        src_type,
        target_doc,
        IPC_PREPARER_ROLES | frozenset({"System Manager"}),
    )

    if target_doc.status not in ("Commercial Approved", "Opening Locked"):
        frappe.throw(
            _(
                "IPC Adjustments only apply to 'Commercial Approved' or 'Opening Locked' certificates (current: {0})."
            ).format(target_doc.status),
            frappe.ValidationError,
        )
    if (src_type == SOURCE_IPC_CALCULATION and (target_doc.get("superseded_by_ipc") or "").strip()) or (
        src_type == SOURCE_CONTRACT_CERTIFICATE
        and (target_doc.get("superseded_by_certificate") or "").strip()
    ):
        frappe.throw(
            _("Certificate '{0}' has already been superseded.").format(target_doc.name),
            frappe.ValidationError,
        )

    orig_items_map, profile, prior_gross, prior_net, precision, rounding_mode = (
        _collect_effective_target_baseline(src_type, target_doc)
    )

    try:
        computed = compute_ipc_adjustment_effects(
            adjustment_type=adjustment_type,
            financial_effect=financial_effect,
            original_items_map=orig_items_map,
            affected_items_input=affected_boq_items,
            prior_approved_gross=prior_gross,
            prior_approved_net_payable=prior_net,
            adjusted_net_payable=adjusted_net_payable,
            advance_recovery_delta=advance_recovery_delta,
            initial_retention_delta=initial_retention_delta,
            final_retention_delta=final_retention_delta,
            original_invoicing_status=target_doc.get("invoicing_status") or "Pending Invoice",
            original_is_opening_baseline=bool(cint(target_doc.get("is_opening_baseline"))),
            precision=precision,
            rounding_mode=rounding_mode,
        )
    except ValueError as exc:
        _throw_adjustment_validation_error(exc)

    _enforce_fd06_and_supersession_preconditions(
        adjustment_type=computed["adjustment_type"],
        financial_effect=computed["financial_effect"],
        variance=computed["variance"],
        target_doc=target_doc,
        profile=profile,
    )

    contract_ref = (
        target_doc.contract_reference
        if src_type == SOURCE_CONTRACT_CERTIFICATE
        else ((profile.get("contract_reference") or "").strip() or target_doc.boq_header)
    )
    boq_hdr = target_doc.lead_boq_header if src_type == SOURCE_CONTRACT_CERTIFICATE else target_doc.boq_header
    child_rows = _computed_item_rows_payload(computed)
    initial_status = "Pending Finance Review" if computed["requires_finance_verification"] else "Draft"

    with _ipc_adjustment_transition_context("__NEW_IPC_ADJUSTMENT__"):
        doc = frappe.get_doc(
            {
                "doctype": "IPC Adjustment",
                "source_certificate_type": src_type,
                "original_ipc_calculation": target_doc.name if src_type == SOURCE_IPC_CALCULATION else None,
                "original_contract_certificate": (
                    target_doc.name if src_type == SOURCE_CONTRACT_CERTIFICATE else None
                ),
                "boq_header": boq_hdr,
                "project": target_doc.project,
                "company": target_doc.company,
                "customer": target_doc.customer,
                "currency": target_doc.currency,
                "contract_reference": contract_ref,
                "adjustment_type": computed["adjustment_type"],
                "financial_effect": computed["financial_effect"],
                "status": initial_status,
                "reason": reason.strip(),
                "supporting_evidence": supporting_evidence or "",
                "prior_approved_gross": dec_str(computed["prior_approved_gross"]),
                "adjusted_gross": dec_str(computed["adjusted_gross"]),
                "gross_variance": dec_str(computed["gross_variance"]),
                "prior_approved_net_payable": dec_str(computed["prior_approved_net_payable"]),
                "adjusted_net_payable": dec_str(computed["adjusted_net_payable"]),
                "adjusted_net_payable_is_manual": 1 if computed["adjusted_net_payable_is_manual"] else 0,
                "variance": dec_str(computed["variance"]),
                "advance_recovery_delta": dec_str(computed["advance_recovery_delta"]),
                "initial_retention_delta": dec_str(computed["initial_retention_delta"]),
                "final_retention_delta": dec_str(computed["final_retention_delta"]),
                "prior_approved_values_json": json.dumps(
                    computed["prior_approved_values"], sort_keys=True, ensure_ascii=False
                ),
                "adjusted_values_json": json.dumps(
                    computed["adjusted_values"], sort_keys=True, ensure_ascii=False
                ),
                "prepared_by": user,
                "affected_boq_items": child_rows,
            }
        )
        doc.insert()

    if supporting_evidence:
        file_doc = validate_private_pdf_attachment(
            supporting_evidence,
            "IPC Adjustment",
            doc.name,
            require_present=True,
            label=_("Adjustment Supporting Evidence"),
        )
        pdf_sha = compute_file_sha256(file_doc)
        with _ipc_adjustment_transition_context(doc.name):
            doc.supporting_evidence = file_doc.file_url
            doc.supporting_evidence_hash = pdf_sha
            doc.save()

    return doc


def verify_ipc_adjustment_finance(adjustment_name: str):
    """Explicit Accountant / Accounts Manager verification stamp bound to reviewed figures & PDF."""
    user = _enforce_authenticated_active_user()
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(
            _("Only an explicit Accountant or Accounts Manager may verify IPC Adjustments."),
            frappe.PermissionError,
        )
    doc = frappe.get_doc("IPC Adjustment", adjustment_name)
    src_type = doc.source_certificate_type
    target_name = (
        doc.original_contract_certificate
        if src_type == SOURCE_CONTRACT_CERTIFICATE
        else doc.original_ipc_calculation
    )
    target_doc = frappe.get_doc(src_type, target_name)
    _enforce_source_read_and_roles(user, src_type, target_doc, FINANCE_VERIFIER_ROLES)

    if src_type == SOURCE_IPC_CALCULATION:
        _lock_ipc_chain(target_doc.boq_header)
    else:
        member_headers = [m.boq_header for m in (target_doc.members or ())]
        _lock_contract_certificate_chain(target_doc.project, target_doc.contract_reference, member_headers)

    doc = frappe.get_doc("IPC Adjustment", adjustment_name)
    target_doc = frappe.get_doc(src_type, target_name)
    if doc.status not in ("Draft", "Pending Finance Review"):
        frappe.throw(
            _("Cannot verify Finance stamp for IPC Adjustment in status '{0}'.").format(doc.status),
            frappe.ValidationError,
        )
    if doc.prepared_by == user or doc.commercial_approver == user:
        frappe.throw(
            _(
                "Segregation of Duties violation: Finance verifier must differ from preparer and commercial approver."
            ),
            frappe.PermissionError,
        )

    file_doc = validate_private_pdf_attachment(
        doc.supporting_evidence,
        "IPC Adjustment",
        doc.name,
        require_present=True,
        label=_("Adjustment Supporting Evidence"),
    )
    pdf_sha = compute_file_sha256(file_doc)

    orig_items_map, profile, prior_gross, prior_net, precision, rounding_mode = (
        _collect_effective_target_baseline(
            src_type,
            target_doc,
            exclude_adjustment_name=doc.name,
        )
    )
    adj_net_arg = _resolve_adjusted_net_payable_arg(doc)
    try:
        computed = compute_ipc_adjustment_effects(
            adjustment_type=doc.adjustment_type,
            financial_effect=doc.financial_effect,
            original_items_map=orig_items_map,
            affected_items_input=[
                {
                    "boq_item": r.boq_item,
                    "adjusted_qty": r.adjusted_qty,
                    "adjusted_value": r.adjusted_value,
                    "negative_classification": r.negative_classification,
                    "item_reason": r.item_reason,
                }
                for r in (doc.get("affected_boq_items") or ())
            ],
            prior_approved_gross=prior_gross,
            prior_approved_net_payable=prior_net,
            adjusted_net_payable=adj_net_arg,
            advance_recovery_delta=doc.advance_recovery_delta,
            initial_retention_delta=doc.initial_retention_delta,
            final_retention_delta=doc.final_retention_delta,
            original_invoicing_status=target_doc.get("invoicing_status") or "Pending Invoice",
            original_is_opening_baseline=bool(cint(target_doc.get("is_opening_baseline"))),
            precision=precision,
            rounding_mode=rounding_mode,
        )
    except ValueError as exc:
        _throw_adjustment_validation_error(exc)

    _enforce_fd06_and_supersession_preconditions(
        adjustment_type=computed["adjustment_type"],
        financial_effect=computed["financial_effect"],
        variance=computed["variance"],
        target_doc=target_doc,
        profile=profile,
    )

    with _ipc_adjustment_transition_context(doc.name):
        _apply_computed_effects_to_doc(doc, computed)
        doc.supporting_evidence = file_doc.file_url
        doc.supporting_evidence_hash = pdf_sha
        doc.finance_verified_by = user
        doc.finance_verified_on = str(now_datetime())
        doc.finance_verified_snapshot_sha256 = _compute_adjustment_review_hash(doc, pdf_sha=pdf_sha)
        doc.save(ignore_permissions=True)
    return doc


def _apply_policy_deltas(
    *,
    adv_policy,
    init_ret_policy,
    final_ret_policy,
    adv_delta: Decimal,
    init_delta: Decimal,
    final_delta: Decimal,
    precision: int,
    rounding_mode: str,
) -> None:
    if adv_delta != ZERO:
        if not adv_policy:
            frappe.throw(
                _("Advance Recovery Delta cannot be applied without an Advance Recovery Policy."),
                frappe.ValidationError,
            )
        new_adv = round_currency(
            to_decimal(adv_policy.remaining_advance_balance) - adv_delta,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        if new_adv < ZERO:
            frappe.throw(
                _("Adjustment would result in a negative Remaining Advance Balance ({0}).").format(
                    dec_str(new_adv)
                ),
                frappe.ValidationError,
            )
        frappe.db.set_value(
            "Advance Recovery Policy",
            adv_policy.name,
            "remaining_advance_balance",
            dec_str(new_adv),
            update_modified=False,
        )

    for policy_doc, delta, label in (
        (init_ret_policy, init_delta, "Initial Retention"),
        (final_ret_policy, final_delta, "Final Retention"),
    ):
        if delta == ZERO:
            continue
        if not policy_doc:
            frappe.throw(
                _("{0} Delta cannot be applied without a linked Retention Policy.").format(label),
                frappe.ValidationError,
            )
        new_ret = round_currency(
            to_decimal(policy_doc.cumulative_balance) + delta,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        if new_ret < ZERO:
            frappe.throw(
                _("Adjustment would result in a negative {0} balance ({1}).").format(label, dec_str(new_ret)),
                frappe.ValidationError,
            )
        frappe.db.set_value(
            "Retention Policy",
            policy_doc.name,
            "cumulative_balance",
            dec_str(new_ret),
            update_modified=False,
        )


def _rewind_header_rollups_to_previous(
    *,
    header_name: str,
    prev_ipc_doc,
    precision: int,
    rounding_mode: str,
) -> None:
    locked_items = current_boq_sql(
        """
        SELECT name
        FROM `tabBOQ Item`
        WHERE boq_header = %s
        ORDER BY name ASC
        FOR UPDATE NOWAIT
        """,
        header_name,
        as_dict=True,
    )
    prev_adjustments = _load_approved_adjustments_for_ipc(prev_ipc_doc, header_name)
    prev_state = apply_approved_adjustments_to_prior_state(
        prior_items_map={
            row.boq_item: {"qty": row.current_certified_cum_qty, "value": row.approved_value}
            for row in (prev_ipc_doc.items or ())
        },
        prior_cumulative_net_certified_work=prev_ipc_doc.cumulative_net_certified_work,
        prior_cumulative_net_payable=prev_ipc_doc.cumulative_current_net_payable,
        approved_adjustments=prev_adjustments,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    with _ipc_rollup_context(header_name):
        for item_row in locked_items:
            eff_item = prev_state["items"].get(item_row.name)
            qty_str = dec_str(eff_item["qty"]) if eff_item else "0"
            frappe.db.set_value(
                "BOQ Item",
                item_row.name,
                "quantity_certified",
                qty_str,
                update_modified=False,
            )
        frappe.db.set_value(
            "BOQ Header",
            header_name,
            {
                "total_certified_value": dec_str(prev_state["cumulative_net_certified_work"]),
                "last_approved_ipc": prev_ipc_doc.name,
            },
            update_modified=False,
        )


def _sum_adjustment_policy_deltas(
    adjustments: list[dict], *, precision: int, rounding_mode: str
) -> tuple[Decimal, Decimal, Decimal]:
    adv_sum = ZERO
    init_sum = ZERO
    final_sum = ZERO
    for adj in adjustments or ():
        adv_sum = round_currency(
            adv_sum + to_decimal(adj.get("advance_recovery_delta")),
            precision=precision,
            rounding_mode=rounding_mode,
        )
        init_sum = round_currency(
            init_sum + to_decimal(adj.get("initial_retention_delta")),
            precision=precision,
            rounding_mode=rounding_mode,
        )
        final_sum = round_currency(
            final_sum + to_decimal(adj.get("final_retention_delta")),
            precision=precision,
            rounding_mode=rounding_mode,
        )
    return adv_sum, init_sum, final_sum


def _rewind_policies_to_previous_certificate(
    *,
    superseded_doc,
    prev_doc,
    adv_policy,
    init_ret_policy,
    final_ret_policy,
    precision: int,
    rounding_mode: str,
) -> None:
    cert_type = superseded_doc.get("doctype") or (
        SOURCE_CONTRACT_CERTIFICATE if superseded_doc.get("certificate_number") else SOURCE_IPC_CALCULATION
    )
    if cint(prev_doc.get("closing_balances_snapshotted")) == 1:
        prev_adjs = _load_unapplied_approved_adjustments_for_certificate(cert_type, prev_doc)
        prev_adv_delta, prev_init_delta, prev_final_delta = _sum_adjustment_policy_deltas(
            prev_adjs, precision=precision, rounding_mode=rounding_mode
        )
        if adv_policy:
            base_adv = round_currency(
                to_decimal(prev_doc.closing_advance_balance_snapshot) - prev_adv_delta,
                precision=precision,
                rounding_mode=rounding_mode,
            )
            frappe.db.set_value(
                "Advance Recovery Policy",
                adv_policy.name,
                "remaining_advance_balance",
                dec_str(base_adv),
                update_modified=False,
            )
        if init_ret_policy:
            base_init = round_currency(
                to_decimal(prev_doc.closing_initial_retention_balance_snapshot) + prev_init_delta,
                precision=precision,
                rounding_mode=rounding_mode,
            )
            frappe.db.set_value(
                "Retention Policy",
                init_ret_policy.name,
                "cumulative_balance",
                dec_str(base_init),
                update_modified=False,
            )
        if final_ret_policy:
            base_final = round_currency(
                to_decimal(prev_doc.closing_final_retention_balance_snapshot) + prev_final_delta,
                precision=precision,
                rounding_mode=rounding_mode,
            )
            frappe.db.set_value(
                "Retention Policy",
                final_ret_policy.name,
                "cumulative_balance",
                dec_str(base_final),
                update_modified=False,
            )
        return

    summary_map = {
        row.component_type: to_decimal(row.approved_amount)
        for row in (superseded_doc.get("financial_summary") or ())
    }
    sup_adjs = _load_approved_adjustments_for_certificate(cert_type, superseded_doc.name)
    sup_adv_delta, sup_init_delta, sup_final_delta = _sum_adjustment_policy_deltas(
        sup_adjs, precision=precision, rounding_mode=rounding_mode
    )
    _apply_policy_deltas(
        adv_policy=adv_policy,
        init_ret_policy=init_ret_policy,
        final_ret_policy=final_ret_policy,
        adv_delta=-(summary_map.get("Advance Recovery", ZERO) + sup_adv_delta),
        init_delta=-(summary_map.get("Initial Retention", ZERO) + sup_init_delta),
        final_delta=-(summary_map.get("Final Retention", ZERO) + sup_final_delta),
        precision=precision,
        rounding_mode=rounding_mode,
    )


def _sync_single_ipc_header_rollup(ipc_doc, *, precision: int, rounding_mode: str) -> None:
    approved_adjs = _load_approved_adjustments_for_ipc(ipc_doc, ipc_doc.boq_header)
    eff_state = apply_approved_adjustments_to_prior_state(
        prior_items_map={
            row.boq_item: {"qty": row.current_certified_cum_qty, "value": row.approved_value}
            for row in (ipc_doc.items or ())
        },
        prior_cumulative_net_certified_work=ipc_doc.cumulative_net_certified_work,
        prior_cumulative_net_payable=ipc_doc.cumulative_current_net_payable,
        approved_adjustments=approved_adjs,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    locked_items = current_boq_sql(
        """
        SELECT name
        FROM `tabBOQ Item`
        WHERE boq_header = %s
        ORDER BY name ASC
        FOR UPDATE NOWAIT
        """,
        ipc_doc.boq_header,
        as_dict=True,
    )
    with _ipc_rollup_context(ipc_doc.boq_header):
        for item_row in locked_items:
            if item_row.name in eff_state["items"]:
                frappe.db.set_value(
                    "BOQ Item",
                    item_row.name,
                    "quantity_certified",
                    dec_str(eff_state["items"][item_row.name]["qty"]),
                    update_modified=False,
                )
        frappe.db.set_value(
            "BOQ Header",
            ipc_doc.boq_header,
            "total_certified_value",
            dec_str(eff_state["cumulative_net_certified_work"]),
            update_modified=False,
        )


def _sync_latest_header_rollups_after_adjustment(
    *,
    source_type: str,
    target_doc,
    precision: int,
    rounding_mode: str,
) -> None:
    if source_type == SOURCE_IPC_CALCULATION:
        latest = _previous_approved_ipc_doc(target_doc.boq_header)
        if latest:
            _sync_single_ipc_header_rollup(latest, precision=precision, rounding_mode=rounding_mode)
        return

    latest_cert = _previous_approved_contract_certificate(target_doc.project, target_doc.contract_reference)
    if not latest_cert:
        return
    for member in latest_cert.members or ():
        m_doc = frappe.get_doc("IPC Calculation", member.ipc_calculation)
        _sync_single_ipc_header_rollup(m_doc, precision=precision, rounding_mode=rounding_mode)


def approve_ipc_adjustment(adjustment_name: str):
    """Independently approve IPC Adjustment (or execute atomic Full Certificate Supersession)."""
    user = _enforce_authenticated_active_user()
    if not _has_explicit_role(user, COMMERCIAL_APPROVER_ROLES):
        frappe.throw(
            _("Only an explicit Contracts Manager or Construction Owner can approve IPC Adjustments."),
            frappe.PermissionError,
        )

    doc = frappe.get_doc("IPC Adjustment", adjustment_name)
    src_type = doc.source_certificate_type
    target_name = (
        doc.original_contract_certificate
        if src_type == SOURCE_CONTRACT_CERTIFICATE
        else doc.original_ipc_calculation
    )
    target_doc = frappe.get_doc(src_type, target_name)
    _enforce_source_read_and_roles(user, src_type, target_doc, COMMERCIAL_APPROVER_ROLES)

    if src_type == SOURCE_IPC_CALCULATION:
        _lock_ipc_chain(target_doc.boq_header)
    else:
        member_headers = [m.boq_header for m in (target_doc.members or ())]
        _lock_contract_certificate_chain(target_doc.project, target_doc.contract_reference, member_headers)

    doc = frappe.get_doc("IPC Adjustment", adjustment_name)
    target_doc = frappe.get_doc(src_type, target_name)

    if doc.status not in ("Draft", "Pending Finance Review"):
        frappe.throw(
            _("Cannot approve IPC Adjustment '{0}' in status '{1}'.").format(doc.name, doc.status),
            frappe.ValidationError,
        )
    if user == doc.prepared_by or (doc.finance_verified_by and user == doc.finance_verified_by):
        frappe.throw(
            _(
                "Segregation of Duties violation: Commercial Approver must differ from preparer and Finance verifier."
            ),
            frappe.PermissionError,
        )

    file_doc = validate_private_pdf_attachment(
        doc.supporting_evidence,
        "IPC Adjustment",
        doc.name,
        require_present=True,
        label=_("Adjustment Supporting Evidence"),
    )
    pdf_sha = compute_file_sha256(file_doc)
    if doc.supporting_evidence_hash and pdf_sha != doc.supporting_evidence_hash:
        frappe.throw(
            _("Supporting Evidence PDF SHA-256 mismatch; re-upload the signed authorization."),
            frappe.ValidationError,
        )

    if target_doc.status not in ("Commercial Approved", "Opening Locked"):
        frappe.throw(
            _("Target certificate '{0}' is no longer in an approved state (current: {1}).").format(
                target_doc.name, target_doc.status
            ),
            frappe.ValidationError,
        )

    carry_conflicts = frappe.get_all(
        "IPC Negative Supply Carry",
        filters={
            "source_certificate_type": src_type,
            "source_certificate": target_doc.name,
            "status": ["in", ["Pending", "Consumed"]],
        },
        pluck="name",
        ignore_permissions=True,
    )
    consumed_carries = frappe.get_all(
        "IPC Negative Supply Carry",
        filters={
            "consumed_by_certificate_type": src_type,
            "consumed_by_certificate": target_doc.name,
            "status": "Consumed",
        },
        pluck="name",
        ignore_permissions=True,
    )
    if carry_conflicts or consumed_carries:
        frappe.throw(
            _(
                "Cannot adjust certificate '{0}': negative supply carries {1} must be resolved "
                "(cancelled or reversed) before changing its approved taxable base."
            ).format(
                target_doc.name,
                ", ".join(sorted(set((carry_conflicts or []) + (consumed_carries or [])))),
            ),
            frappe.ValidationError,
        )

    if src_type == SOURCE_IPC_CALCULATION:
        open_ipcs = frappe.get_all(
            "IPC Calculation",
            filters={"boq_header": target_doc.boq_header, "status": ["in", sorted(OPEN_IPC_STATUSES)]},
            pluck="name",
            ignore_permissions=True,
        )
        if open_ipcs:
            frappe.throw(
                _("Cannot approve IPC Adjustment while open IPC Calculation '{0}' exists.").format(
                    open_ipcs[0]
                ),
                frappe.ValidationError,
            )
    else:
        open_certs = frappe.get_all(
            "IPC Contract Certificate",
            filters={
                "project": target_doc.project,
                "contract_reference": target_doc.contract_reference,
                "status": ["in", sorted(OPEN_IPC_STATUSES)],
            },
            pluck="name",
            ignore_permissions=True,
        )
        if open_certs:
            frappe.throw(
                _("Cannot approve IPC Adjustment while open Contract Certificate '{0}' exists.").format(
                    open_certs[0]
                ),
                frappe.ValidationError,
            )
        member_headers = [m.boq_header for m in (target_doc.members or ())]
        if member_headers:
            open_member_ipcs = frappe.get_all(
                "IPC Calculation",
                filters={
                    "boq_header": ["in", member_headers],
                    "status": ["in", sorted(OPEN_IPC_STATUSES)],
                },
                pluck="name",
                ignore_permissions=True,
            )
            if open_member_ipcs:
                frappe.throw(
                    _("Cannot approve IPC Adjustment while open IPC Calculation '{0}' exists.").format(
                        open_member_ipcs[0]
                    ),
                    frappe.ValidationError,
                )

    orig_items_map, profile, prior_gross, prior_net, precision, rounding_mode = (
        _collect_effective_target_baseline(
            src_type,
            target_doc,
            exclude_adjustment_name=doc.name,
        )
    )
    adj_net_arg = _resolve_adjusted_net_payable_arg(doc)

    try:
        computed = compute_ipc_adjustment_effects(
            adjustment_type=doc.adjustment_type,
            financial_effect=doc.financial_effect,
            original_items_map=orig_items_map,
            affected_items_input=[
                {
                    "boq_item": r.boq_item,
                    "adjusted_qty": r.adjusted_qty,
                    "adjusted_value": r.adjusted_value,
                    "negative_classification": r.negative_classification,
                    "item_reason": r.item_reason,
                }
                for r in (doc.get("affected_boq_items") or ())
            ],
            prior_approved_gross=prior_gross,
            prior_approved_net_payable=prior_net,
            adjusted_net_payable=adj_net_arg,
            advance_recovery_delta=doc.advance_recovery_delta,
            initial_retention_delta=doc.initial_retention_delta,
            final_retention_delta=doc.final_retention_delta,
            original_invoicing_status=target_doc.get("invoicing_status") or "Pending Invoice",
            original_is_opening_baseline=bool(cint(target_doc.get("is_opening_baseline"))),
            precision=precision,
            rounding_mode=rounding_mode,
        )
    except ValueError as exc:
        _throw_adjustment_validation_error(exc)

    _apply_computed_effects_to_doc(doc, computed)
    doc.supporting_evidence = file_doc.file_url
    current_review_hash = _compute_adjustment_review_hash(doc, pdf_sha=pdf_sha)

    if computed["requires_finance_verification"]:
        if (
            not (doc.finance_verified_by or "").strip()
            or not (doc.finance_verified_snapshot_sha256 or "").strip()
        ):
            frappe.throw(
                _("Finance verification stamp is required before approving this IPC Adjustment."),
                frappe.ValidationError,
            )
        if doc.finance_verified_snapshot_sha256 != current_review_hash:
            frappe.throw(
                _(
                    "Finance verification snapshot is out of date; re-verify the IPC Adjustment before approval."
                ),
                frappe.ValidationError,
            )
    elif (doc.finance_verified_by or "").strip() and (
        doc.finance_verified_snapshot_sha256 or ""
    ) != current_review_hash:
        frappe.throw(
            _("Finance verification snapshot is out of date; re-verify the IPC Adjustment before approval."),
            frappe.ValidationError,
        )

    _enforce_fd06_and_supersession_preconditions(
        adjustment_type=computed["adjustment_type"],
        financial_effect=computed["financial_effect"],
        variance=computed["variance"],
        target_doc=target_doc,
        profile=profile,
    )

    now_str = str(now_datetime())
    replacement_ipc_name = None
    replacement_cert_name = None

    if src_type == SOURCE_IPC_CALCULATION:
        _prof, _tol, adv_pol, init_ret, final_ret = _load_profile_and_policies(target_doc.boq_header)
    else:
        adv_pol, init_ret, final_ret = _load_contract_policies_from_cert(target_doc)

    if computed["adjustment_type"] == "Full Certificate Supersession":
        if target_doc.status != "Commercial Approved" or cint(target_doc.is_opening_baseline) == 1:
            frappe.throw(
                _(
                    "Only non-opening 'Commercial Approved' certificates can undergo Full Certificate Supersession."
                ),
                frappe.ValidationError,
            )

        if src_type == SOURCE_IPC_CALCULATION:
            latest = _previous_approved_ipc_doc(target_doc.boq_header)
            if not latest or latest.name != target_doc.name:
                frappe.throw(
                    _("Only the latest approved IPC Calculation on '{0}' can be superseded.").format(
                        target_doc.boq_header
                    ),
                    frappe.ValidationError,
                )
            open_ipcs = frappe.get_all(
                "IPC Calculation",
                filters={"boq_header": target_doc.boq_header, "status": ["in", sorted(OPEN_IPC_STATUSES)]},
                pluck="name",
                ignore_permissions=True,
            )
            if open_ipcs:
                frappe.throw(
                    _("Cannot supersede while open IPC Calculation '{0}' exists.").format(open_ipcs[0]),
                    frappe.ValidationError,
                )
            prev_doc = frappe.get_doc("IPC Calculation", target_doc.previous_approved_ipc)
            header = frappe.get_doc("BOQ Header", target_doc.boq_header)
            existing_nums = frappe.get_all(
                "IPC Calculation",
                filters={"boq_header": target_doc.boq_header},
                pluck="ipc_number",
                ignore_permissions=True,
            )
            repl_num = _next_revision_number(existing_nums, target_doc.ipc_number)
            repl_doc, _repl_comp = _create_regular_ipc_doc_internal(
                user=user,
                header=header,
                prev_ipc=prev_doc,
                ipc_period_start=str(target_doc.ipc_period_start),
                ipc_period_end=str(target_doc.ipc_period_end),
                cutoff_date=str(target_doc.cutoff_date or target_doc.ipc_period_end),
                supersedes_ipc=target_doc.name,
                ipc_number_override=repl_num,
                sequence_no_override=cint(target_doc.sequence_no),
            )
            replacement_ipc_name = repl_doc.name
            with _ipc_transition_context(target_doc.name):
                target_doc.status = "Superseded"
                target_doc.superseded_by_ipc = repl_doc.name
                target_doc.save()
            _rewind_header_rollups_to_previous(
                header_name=target_doc.boq_header,
                prev_ipc_doc=prev_doc,
                precision=precision,
                rounding_mode=rounding_mode,
            )
            _rewind_policies_to_previous_certificate(
                superseded_doc=target_doc,
                prev_doc=prev_doc,
                adv_policy=adv_pol,
                init_ret_policy=init_ret,
                final_ret_policy=final_ret,
                precision=precision,
                rounding_mode=rounding_mode,
            )
        else:
            latest_cert = _previous_approved_contract_certificate(
                target_doc.project, target_doc.contract_reference
            )
            if not latest_cert or latest_cert.name != target_doc.name:
                frappe.throw(
                    _(
                        "Only the latest approved Contract Certificate for contract '{0}' can be superseded."
                    ).format(target_doc.contract_reference),
                    frappe.ValidationError,
                )
            prev_cert = frappe.get_doc("IPC Contract Certificate", target_doc.previous_approved_certificate)
            member_headers = sorted(m.boq_header for m in (target_doc.members or ()))
            existing_cert_nums = frappe.get_all(
                "IPC Contract Certificate",
                filters={"project": target_doc.project, "contract_reference": target_doc.contract_reference},
                pluck="certificate_number",
                ignore_permissions=True,
            )
            repl_cert_num = _next_revision_number(existing_cert_nums, target_doc.certificate_number)
            supersedes_member_map: dict[str, str] = {}
            member_num_map: dict[str, str] = {}
            old_member_by_hdr: dict[str, object] = {}
            for m_row in target_doc.members or ():
                m_doc = frappe.get_doc("IPC Calculation", m_row.ipc_calculation)
                old_member_by_hdr[m_doc.boq_header] = m_doc
                supersedes_member_map[m_doc.boq_header] = m_doc.name
                existing_m_nums = frappe.get_all(
                    "IPC Calculation",
                    filters={"boq_header": m_doc.boq_header},
                    pluck="ipc_number",
                    ignore_permissions=True,
                )
                member_num_map[m_doc.boq_header] = _next_revision_number(existing_m_nums, m_doc.ipc_number)

            repl_cert = prepare_contract_certificate(
                member_headers,
                str(target_doc.ipc_period_start),
                str(target_doc.ipc_period_end),
                cutoff_date=str(target_doc.cutoff_date or target_doc.ipc_period_end),
                lead_boq_header=target_doc.lead_boq_header,
                contract_reference=target_doc.contract_reference,
                supersedes_certificate=target_doc.name,
                certificate_number_override=repl_cert_num,
                sequence_no_override=cint(target_doc.sequence_no),
                supersedes_member_ipc_by_header=supersedes_member_map,
                member_number_override_by_header=member_num_map,
                prev_cert_override=prev_cert,
            )
            replacement_cert_name = repl_cert.name
            repl_member_by_hdr = {m.boq_header: m.ipc_calculation for m in (repl_cert.members or ())}
            prev_member_by_hdr = {m.boq_header: m.ipc_calculation for m in (prev_cert.members or ())}
            for hdr_name, old_m_doc in old_member_by_hdr.items():
                with _ipc_transition_context(old_m_doc.name):
                    old_m_doc.status = "Superseded"
                    old_m_doc.superseded_by_ipc = repl_member_by_hdr.get(hdr_name)
                    old_m_doc.save()
                prev_m_doc = frappe.get_doc("IPC Calculation", prev_member_by_hdr[hdr_name])
                _rewind_header_rollups_to_previous(
                    header_name=hdr_name,
                    prev_ipc_doc=prev_m_doc,
                    precision=precision,
                    rounding_mode=rounding_mode,
                )

            with _contract_cert_transition_context(target_doc.name):
                target_doc.status = "Superseded"
                target_doc.superseded_by_certificate = repl_cert.name
                target_doc.save()

            _rewind_policies_to_previous_certificate(
                superseded_doc=target_doc,
                prev_doc=prev_cert,
                adv_policy=adv_pol,
                init_ret_policy=init_ret,
                final_ret_policy=final_ret,
                precision=precision,
                rounding_mode=rounding_mode,
            )

        with _ipc_adjustment_transition_context(doc.name):
            doc.supporting_evidence = file_doc.file_url
            doc.supporting_evidence_hash = pdf_sha
            doc.replacement_ipc_calculation = replacement_ipc_name
            doc.replacement_contract_certificate = replacement_cert_name
            doc.commercial_approver = user
            doc.commercial_approval_time = now_str
            doc.status = "Approved"
            doc.approved_snapshot_sha256 = _compute_adjustment_snapshot_hash(doc)
            doc.save()
        return doc

    # Path A: Non-supersession adjustment — preserve original certificate 100% immutable
    _apply_policy_deltas(
        adv_policy=adv_pol,
        init_ret_policy=init_ret,
        final_ret_policy=final_ret,
        adv_delta=computed["advance_recovery_delta"],
        init_delta=computed["initial_retention_delta"],
        final_delta=computed["final_retention_delta"],
        precision=precision,
        rounding_mode=rounding_mode,
    )

    with _ipc_adjustment_transition_context(doc.name):
        doc.supporting_evidence = file_doc.file_url
        doc.supporting_evidence_hash = pdf_sha
        doc.commercial_approver = user
        doc.commercial_approval_time = now_str
        doc.status = "Approved"
        doc.approved_snapshot_sha256 = _compute_adjustment_snapshot_hash(doc)
        doc.save()

    _sync_latest_header_rollups_after_adjustment(
        source_type=src_type,
        target_doc=target_doc,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    return doc


def reject_ipc_adjustment(adjustment_name: str, *, reason: str):
    """Terminate an unapproved IPC Adjustment as ``Rejected``."""
    user = _enforce_authenticated_active_user()
    if not (reason or "").strip():
        frappe.throw(_("Rejection Reason is required."), frappe.ValidationError)
    if not _has_explicit_role(user, COMMERCIAL_APPROVER_ROLES | FINANCE_VERIFIER_ROLES):
        frappe.throw(
            _(
                "Only an explicit Accountant, Accounts Manager, Contracts Manager, or Construction Owner may reject IPC Adjustments."
            ),
            frappe.PermissionError,
        )
    doc = frappe.get_doc("IPC Adjustment", adjustment_name)
    if doc.status not in ("Draft", "Pending Finance Review"):
        frappe.throw(
            _("Cannot reject IPC Adjustment in status '{0}'.").format(doc.status),
            frappe.ValidationError,
        )
    src_type = doc.source_certificate_type
    target_name = (
        doc.original_contract_certificate
        if src_type == SOURCE_CONTRACT_CERTIFICATE
        else doc.original_ipc_calculation
    )
    target_doc = frappe.get_doc(src_type, target_name)
    _enforce_source_read_and_roles(
        user, src_type, target_doc, COMMERCIAL_APPROVER_ROLES | FINANCE_VERIFIER_ROLES
    )

    with _ipc_adjustment_transition_context(doc.name):
        doc.status = "Rejected"
        doc.rejection_reason = reason.strip()
        doc.save(ignore_permissions=_has_explicit_role(user, FINANCE_VERIFIER_ROLES))
    return doc
