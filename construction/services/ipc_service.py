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
from datetime import timedelta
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
    SYSTEM_COMPUTED_SUMMARY_COMPONENTS,
    ZERO,
    aggregate_contract_period_headers,
    apply_approved_adjustments_to_prior_state,
    compute_canonical_sha256,
    compute_ipc_invoice_bridge_totals,
    compute_period_movement,
    compute_three_engine_item_rollup,
    dec_str,
    evaluate_tolerance_ad04,
    invoice_base_tax_adjustment_amount,
    round_currency,
    to_decimal,
    validate_financial_summary_bridge,
    value_quantity_from_bands,
)
from construction.services.ipc_handoff import get_ipc_handoff_snapshot


def _load_ipc_deductions():
    """Load the Slice 3B deduction engine safely in Frappe and guarded offline suites."""
    try:
        from construction.services import ipc_deductions as mod

        return mod
    except (ImportError, AssertionError):
        import importlib.util
        import sys
        from pathlib import Path

        cached = sys.modules.get("construction.services.ipc_deductions")
        if cached is not None:
            return cached
        path = Path(__file__).resolve().with_name("ipc_deductions.py")
        spec = importlib.util.spec_from_file_location("construction.services.ipc_deductions", path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Could not locate ipc_deductions.py at {path}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["construction.services.ipc_deductions"] = mod
        spec.loader.exec_module(mod)
        return mod


def _load_location_ipc_evidence():
    """Load the FD-21 F4 cutoff evidence helper safely in guarded offline suites."""
    try:
        from construction.services import location_ipc_evidence as mod

        return mod
    except (ImportError, AssertionError):
        import importlib.util
        import sys
        from pathlib import Path

        cached = sys.modules.get("construction.services.location_ipc_evidence")
        if cached is not None:
            return cached
        path = Path(__file__).resolve().with_name("location_ipc_evidence.py")
        spec = importlib.util.spec_from_file_location("construction.services.location_ipc_evidence", path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Could not locate location_ipc_evidence.py at {path}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["construction.services.location_ipc_evidence"] = mod
        spec.loader.exec_module(mod)
        return mod


_ipc_deductions = _load_ipc_deductions()
_location_evidence = _load_location_ipc_evidence()
DEDUCTION_RULE_VERSION = _ipc_deductions.DEDUCTION_RULE_VERSION
RULE_SCHEDULE_HASH_VERSION = _ipc_deductions.RULE_SCHEDULE_HASH_VERSION
LEGACY_RULE_SCHEDULE_HASH_VERSION = _ipc_deductions.LEGACY_RULE_SCHEDULE_HASH_VERSION
VALID_DEDUCTION_CALCULATION_MODES = _ipc_deductions.VALID_DEDUCTION_CALCULATION_MODES
TAXABLE_BASE_COMPONENTS = _ipc_deductions.TAXABLE_BASE_COMPONENTS
build_canonical_summary_rows = _ipc_deductions.build_canonical_summary_rows
compute_rule_schedule_sha256 = _ipc_deductions.compute_rule_schedule_sha256
compute_rule_schedule_sha256_v2 = _ipc_deductions.compute_rule_schedule_sha256_v2
evaluate_deduction_schedule = _ipc_deductions.evaluate_deduction_schedule
schedule_to_snapshot_json = _ipc_deductions.schedule_to_snapshot_json
validate_deduction_schedule = _ipc_deductions.validate_deduction_schedule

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
_DEDUCTION_CUTOVER_GUARD: ContextVar[str | None] = ContextVar("deduction_cutover_guard", default=None)
_NEGATIVE_CARRY_GUARD: ContextVar[str | None] = ContextVar("negative_carry_guard", default=None)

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


@contextmanager
def _deduction_cutover_transition_context(cutover_name: str):
    token = _DEDUCTION_CUTOVER_GUARD.set(cutover_name)
    try:
        yield
    finally:
        _DEDUCTION_CUTOVER_GUARD.reset(token)


@contextmanager
def _negative_carry_transition_context(carry_name: str):
    token = _NEGATIVE_CARRY_GUARD.set(carry_name)
    try:
        yield
    finally:
        _NEGATIVE_CARRY_GUARD.reset(token)


def is_deduction_cutover_transition_guard(cutover_name: str | None) -> bool:
    return bool(cutover_name and _DEDUCTION_CUTOVER_GUARD.get() == cutover_name)


def is_negative_carry_transition_guard(carry_name: str | None) -> bool:
    return bool(carry_name and _NEGATIVE_CARRY_GUARD.get() == carry_name)


def is_contract_cert_transition_guard(cert_name: str | None) -> bool:
    return bool(cert_name and _CONTRACT_CERT_TRANSITION_GUARD.get() == cert_name)


def is_ipc_invoicing_guard(ipc_name: str | None) -> bool:
    return bool(ipc_name and _IPC_INVOICING_GUARD.get() == ipc_name)


def is_contract_cert_invoicing_guard(cert_name: str | None) -> bool:
    return bool(cert_name and _CONTRACT_CERT_INVOICING_GUARD.get() == cert_name)


PROTECTED_ITEM_FIELDS = (
    "current_certified_cum_qty",
    "period_certified_qty",
    "system_calculated_qty",
    "owner_certified_qty",
    "approved_qty",
    "variance_owner_system_qty",
    "variance_approved_system_qty",
    "system_calculated_value",
    "owner_certified_value",
    "approved_value",
    "period_approved_value",
    "variance_qty",
    "variance_value",
    "override_reason_code",
    "override_reason",
    "supporting_evidence",
    "override_approver",
    "override_approval_time",
)
PROTECTED_SUMMARY_FIELDS = (
    "system_calculated_amount",
    "owner_certified_amount",
    "approved_amount",
    "variance_amount",
    "variance_reason_code",
    "variance_reason",
    "supporting_evidence",
    "approval_status",
    "cumulative_previous_amount",
    "cumulative_current_amount",
)


def _same_numeric(a, b) -> bool:
    try:
        return to_decimal(a) == to_decimal(b)
    except (TypeError, ValueError):
        return (a or "") == (b or "")


def _same_governed_value(previous_value, current_value, *, fieldtype: str | None = None) -> bool:
    """Compare a DB-loaded value with a Desk/savedocs JSON payload value semantically.

    Frappe converts DATETIME columns to ``datetime`` objects on DB load while
    ``frappe.desk.form.save.savedocs`` receives JSON strings from the Desk form.
    Numeric columns can likewise arrive as floats from the DB and strings from
    JSON.  A raw ``!=`` comparison falsely reports an edit for untouched fields.
    """
    from datetime import date, datetime, timedelta

    if previous_value in (None, "") and current_value in (None, ""):
        return True
    if isinstance(previous_value, datetime):
        try:
            return previous_value == get_datetime(current_value)
        except Exception:
            return False
    if isinstance(previous_value, date):
        try:
            return previous_value == getdate(current_value)
        except Exception:
            return False
    if isinstance(previous_value, timedelta):
        if isinstance(current_value, timedelta):
            return previous_value == current_value
        try:
            from frappe.utils import get_timedelta

            return previous_value == get_timedelta(current_value)
        except Exception:
            return False
    if fieldtype in {"Int", "Check"}:
        try:
            return cint(previous_value) == cint(current_value)
        except Exception:
            return False
    if fieldtype in {"Currency", "Float", "Percent"} or (
        isinstance(previous_value, int | float | Decimal) and not isinstance(previous_value, bool)
    ):
        try:
            prev_dec = ZERO if previous_value in (None, "") else to_decimal(previous_value)
            curr_dec = ZERO if current_value in (None, "") else to_decimal(current_value)
            return prev_dec == curr_dec
        except Exception:
            return False
    prev_text = "" if previous_value is None else str(previous_value)
    curr_text = "" if current_value is None else str(current_value)
    return prev_text == curr_text


def _governed_fieldtype(doc, field: str) -> str | None:
    try:
        field_meta = doc.meta.get_field(field)
    except Exception:
        return None
    return getattr(field_meta, "fieldtype", None) if field_meta is not None else None


def _finance_stamp_cleared(previous_value, current_value) -> bool:
    """Return True when a Finance stamp changes from populated to empty/None."""
    prev_text = str(previous_value).strip() if previous_value not in (None, "") else ""
    curr_text = str(current_value).strip() if current_value not in (None, "") else ""
    return bool(prev_text) and not curr_text


_FINANCE_INVALIDATION_SKIP_FIELDS = frozenset(
    {
        "name",
        "doctype",
        "docstatus",
        "idx",
        "parent",
        "parenttype",
        "parentfield",
        "owner",
        "creation",
        "modified",
        "modified_by",
        "localname",
        "status",
        "invoicing_status",
        "finance_verified_by",
        "finance_verified_on",
        "finance_verification_hash",
        "finance_attested_by",
        "finance_attested_on",
        "finance_attested_snapshot_sha256",
        "finance_attestation_reference",
        "approved_snapshot_sha256",
        "items",
        "financial_summary",
        "measurement_snapshots",
        "members",
        "deduction_lines",
        "invoice_link_audit",
    }
)


def _doc_mapping(doc) -> dict:
    as_dict = getattr(doc, "as_dict", None)
    if callable(as_dict):
        return as_dict()
    return dict(doc)


def finance_verification_content_changed(doc, prev, *, is_contract_cert: bool = False) -> bool:
    """Return True when Draft content differs from the Finance-verified snapshot state."""
    prev_hash = _compute_finance_verification_hash(prev, is_contract_cert=is_contract_cert)
    curr_hash = _compute_finance_verification_hash(doc, is_contract_cert=is_contract_cert)
    if prev_hash != curr_hash:
        return True
    prev_map = _doc_mapping(prev)
    curr_map = _doc_mapping(doc)
    for key in set(prev_map) | set(curr_map):
        if key in _FINANCE_INVALIDATION_SKIP_FIELDS or str(key).startswith("_"):
            continue
        if not _same_governed_value(
            prev_map.get(key), curr_map.get(key), fieldtype=_governed_fieldtype(doc, key)
        ):
            return True
    return False


def invalidate_draft_finance_verification(
    doc,
    prev,
    *,
    stamp_fields: tuple[str, ...],
    is_contract_cert: bool = False,
) -> bool:
    """Invalidate Finance stamps when a Draft Desk/API edit clears or changes verified content."""
    if not prev:
        return False
    prev_map = _doc_mapping(prev)
    curr_map = _doc_mapping(doc)
    if not any(
        (prev_map.get(f) not in (None, "") and str(prev_map.get(f)).strip() != "") for f in stamp_fields
    ):
        return False
    cleared = any(_finance_stamp_cleared(prev_map.get(f), curr_map.get(f)) for f in stamp_fields)
    changed = finance_verification_content_changed(doc, prev, is_contract_cert=is_contract_cert)
    if not cleared and not changed:
        return False
    for field in stamp_fields:
        setattr(doc, field, None)
    return True


DERIVED_TOTAL_FIELDS = (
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
    "net_override_amount",
)


def assert_derived_totals_unchanged(doc, prev) -> None:
    """Refuse direct Desk/REST edits of derived parent financial totals (R4).

    Every value in ``DERIVED_TOTAL_FIELDS`` is computed by the IPC engine and written only
    inside a governed workflow transition context.  A direct draft save (Desk, REST,
    ``frappe.client.set_value``) has no such context and must not move any of them.  ``prev``
    is ``None`` for a new document, in which case every derived total must still be zero.
    """
    from construction.services.ipc_engine import to_decimal

    for field in DERIVED_TOTAL_FIELDS:
        if not doc.meta.has_field(field):
            continue
        if prev is None:
            changed = to_decimal(doc.get(field) or 0) != to_decimal(0)
        else:
            changed = to_decimal(doc.get(field) or 0) != to_decimal(prev.get(field) or 0)
        if changed:
            frappe.throw(
                _(
                    "Field '{0}' is a derived Finance-protected total and can only be set by a governed IPC workflow transition."
                ).format(field),
                frappe.ValidationError,
            )


def enforce_protected_child_fields(
    doc,
    prev,
    *,
    item_field: str = "items",
    summary_field: str = "financial_summary",
    item_key: str = "boq_item",
    item_fields: tuple[str, ...] = PROTECTED_ITEM_FIELDS,
    summary_fields: tuple[str, ...] = PROTECTED_SUMMARY_FIELDS,
    snapshot_field: str | None = "measurement_snapshots",
) -> None:
    """Refuse direct Desk/REST edits of protected child financial/audit values outside governed services (F-06)."""
    current_items = list(doc.get(item_field) or ())
    previous_items = list(prev.get(item_field) or ())
    if len(current_items) != len(previous_items):
        frappe.throw(
            _("Child table '{0}' can only be changed through governed IPC workflow services.").format(
                item_field
            ),
            frappe.ValidationError,
        )
    previous_by_key = {str(row.get(item_key) or ""): row for row in previous_items}
    for row in current_items:
        prior = previous_by_key.get(str(row.get(item_key) or ""))
        if prior is None:
            frappe.throw(
                _("Child table '{0}' can only be changed through governed IPC workflow services.").format(
                    item_field
                ),
                frappe.ValidationError,
            )
        for field in item_fields:
            if not _same_numeric(row.get(field), prior.get(field)):
                frappe.throw(
                    _(
                        "Protected child field '{0}' can only be changed through governed IPC services."
                    ).format(field),
                    frappe.ValidationError,
                )

    current_summary = list(doc.get(summary_field) or ())
    previous_summary = list(prev.get(summary_field) or ())
    if len(current_summary) != len(previous_summary):
        frappe.throw(
            _("Child table '{0}' can only be changed through governed IPC workflow services.").format(
                summary_field
            ),
            frappe.ValidationError,
        )
    previous_summary_by_type = {str(row.get("component_type") or ""): row for row in previous_summary}
    for row in current_summary:
        prior = previous_summary_by_type.get(str(row.get("component_type") or ""))
        if prior is None:
            frappe.throw(
                _("Child table '{0}' can only be changed through governed IPC workflow services.").format(
                    summary_field
                ),
                frappe.ValidationError,
            )
        for field in summary_fields:
            if not _same_numeric(row.get(field), prior.get(field)):
                frappe.throw(
                    _(
                        "Protected child field '{0}' can only be changed through governed IPC services."
                    ).format(field),
                    frappe.ValidationError,
                )

    if snapshot_field:
        current_snaps = list(doc.get(snapshot_field) or ())
        previous_snaps = list(prev.get(snapshot_field) or ())
        if len(current_snaps) != len(previous_snaps):
            frappe.throw(
                _("Child table '{0}' can only be changed through governed IPC workflow services.").format(
                    snapshot_field
                ),
                frappe.ValidationError,
            )
        for current_row, prior_row in zip(current_snaps, previous_snaps, strict=True):
            current_keys = (
                set(current_row.keys()) if hasattr(current_row, "keys") else set(current_row.as_dict().keys())
            )
            prior_keys = (
                set(prior_row.keys()) if hasattr(prior_row, "keys") else set(prior_row.as_dict().keys())
            )
            for key in current_keys | prior_keys:
                if key in {
                    "name",
                    "idx",
                    "parent",
                    "parenttype",
                    "parentfield",
                    "doctype",
                    "creation",
                    "modified",
                    "owner",
                    "modified_by",
                    "docstatus",
                }:
                    continue
                if not _same_numeric(current_row.get(key), prior_row.get(key)):
                    frappe.throw(
                        _(
                            "Protected snapshot field '{0}' can only be changed through governed IPC services."
                        ).format(key),
                        frappe.ValidationError,
                    )

    _enforce_protected_deduction_lines(doc, prev)


def _enforce_protected_deduction_lines(doc, prev) -> None:
    current_lines = list(doc.get("deduction_lines") or ())
    prior_lines = list(prev.get("deduction_lines") or ())
    if len(current_lines) != len(prior_lines):
        frappe.throw(
            _("Deduction lines can only be changed through governed IPC workflow services."),
            frappe.ValidationError,
        )
    meta = {
        "name",
        "idx",
        "parent",
        "parenttype",
        "parentfield",
        "doctype",
        "creation",
        "modified",
        "owner",
        "modified_by",
        "docstatus",
    }
    for current_row, prior_row in zip(current_lines, prior_lines, strict=True):
        for key in set(current_row.keys()) | set(prior_row.keys()):
            if key in meta:
                continue
            if not _same_numeric(current_row.get(key), prior_row.get(key)):
                frappe.throw(
                    _(
                        "Protected deduction field '{0}' can only be changed through governed IPC services."
                    ).format(key),
                    frappe.ValidationError,
                )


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


def _lock_governed_location_evidence(boq_header: str, project: str) -> bool:
    """Acquire canonical evidence locks when the pre-lock read sees governed history.

    The post-lock authoritative governance re-check still runs in every
    transition; a legacy fast path never skips that check.
    """
    state = _location_evidence.governance_state(boq_header)
    if not state.get("governed"):
        return False
    _location_evidence.assert_governed_schema_ready(boq_header)
    _location_evidence.lock_location_evidence_for_submit(boq_header, project)
    return True


def _recheck_governance_locked(boq_header: str, project: str, pre_governed: bool, *, action: str) -> bool:
    """Re-check governance with current locking reads after canonical locks."""
    state = _location_evidence.governance_state(boq_header, locking=True)
    current_governed = bool(state.get("governed"))
    if bool(pre_governed) != current_governed:
        frappe.throw(
            _(
                "Location measurement governance changed while waiting for locks during {0}; reload and retry."
            ).format(action),
            frappe.ValidationError,
        )
    if current_governed:
        _location_evidence.assert_governed_schema_ready(boq_header)
        _location_evidence.assert_full_header_scope(project, boq_header, frappe.session.user, locking=True)
    return current_governed


def _read_locked_header(header_name: str) -> dict:
    rows = current_boq_sql(
        "SELECT `name`, `project`, `status`, `contract_mode` FROM `tabBOQ Header` "
        "WHERE `name` = %s FOR UPDATE WAIT 5",
        (header_name,),
        as_dict=True,
    )
    if not rows:
        frappe.throw(_("BOQ Header {0} does not exist.").format(header_name), frappe.DoesNotExistError)
    header = rows[0]
    return header if isinstance(header, dict) else dict(header)


def _load_locked_ipc_calculation(ipc_name: str):
    # Frappe's for_update load locks both parent and child rows with current
    # locking reads; ordinary get_doc may keep an old REPEATABLE READ snapshot.
    doc = frappe.get_doc("IPC Calculation", ipc_name, for_update=True)
    if doc is None:
        frappe.throw(_("IPC Calculation {0} does not exist.").format(ipc_name), frappe.DoesNotExistError)
    return doc


def _load_locked_contract_certificate(cert_name: str):
    doc = frappe.get_doc("IPC Contract Certificate", cert_name, for_update=True)
    if doc is None:
        frappe.throw(
            _("IPC Contract Certificate {0} does not exist.").format(cert_name),
            frappe.DoesNotExistError,
        )
    return doc


def _verify_locked_header_scope(doc, user: str, *, expected_header: str | None = None) -> dict:
    header = _read_locked_header(doc.boq_header)
    if expected_header is not None and header.get("name") != expected_header:
        frappe.throw(
            _("Document header changed while waiting for locks; reload and retry."),
            frappe.ValidationError,
        )
    if str(header.get("project") or "") != str(doc.project or ""):
        frappe.throw(
            _("Document project does not match the locked BOQ Header; reload and retry."),
            frappe.ValidationError,
        )
    _enforce_ipc_project_access(user, header.get("project"), header.get("name"))
    return header


def _lock_contract_location_evidence(ordered_headers, project: str) -> dict[str, bool]:
    pre_map: dict[str, bool] = {}
    for hdr_name in ordered_headers:
        pre_map[hdr_name] = _lock_governed_location_evidence(hdr_name, project)
    return pre_map


def _recheck_contract_governance_locked(
    ordered_headers, project: str, pre_map: dict[str, bool], *, action: str
) -> dict[str, bool]:
    governed_map: dict[str, bool] = {}
    for hdr_name in ordered_headers:
        governed_map[hdr_name] = _recheck_governance_locked(
            hdr_name, project, bool(pre_map.get(hdr_name)), action=action
        )
    return governed_map


def _load_locked_contract_with_members(cert_name: str, expected_headers, user: str, project: str):
    doc = _load_locked_contract_certificate(cert_name)
    member_rows = list(doc.members or ())
    member_headers = [str(row.boq_header or "") for row in member_rows]
    if sorted(set(member_headers)) != sorted(set(expected_headers)):
        frappe.throw(
            _("Contract Certificate members changed while waiting for locks; reload and retry."),
            frappe.ValidationError,
        )
    if str(doc.project or "") != str(project or ""):
        frappe.throw(
            _("Contract Certificate project changed while waiting for locks; reload and retry."),
            frappe.ValidationError,
        )
    member_docs = []
    headers: dict[str, dict] = {}
    for row in member_rows:
        m_name = str(row.ipc_calculation or "").strip()
        if not m_name:
            frappe.throw(
                _("Contract Certificate member is missing its IPC Calculation; reload and retry."),
                frappe.ValidationError,
            )
        m_doc = _load_locked_ipc_calculation(m_name)
        if str(m_doc.boq_header or "") != str(row.boq_header or "") or str(
            m_doc.contract_certificate or ""
        ) != str(doc.name):
            frappe.throw(
                _("Contract Certificate member reference changed while waiting for locks; reload and retry."),
                frappe.ValidationError,
            )
        header = _verify_locked_header_scope(m_doc, user, expected_header=str(row.boq_header))
        if str(header.get("project") or "") != str(project or ""):
            frappe.throw(
                _("Member BOQ Header project does not match the locked Contract Certificate."),
                frappe.ValidationError,
            )
        headers[str(row.boq_header)] = header
        member_docs.append(m_doc)
    return doc, member_docs, headers


def _verify_stored_source_handoff(doc) -> dict:
    raw = doc.get("source_response_snapshot")
    try:
        stored = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
    except (TypeError, ValueError):
        stored = None
    if not isinstance(stored, dict) or not stored:
        frappe.throw(
            _("Frozen source handoff evidence is missing or malformed; refresh the draft."),
            frappe.ValidationError,
        )
    if not _location_evidence.verify_handoff_payload_hash(stored):
        frappe.throw(
            _("Frozen source handoff evidence hash mismatch; the draft source snapshot was modified."),
            frappe.ValidationError,
        )
    if (stored.get("source_response_hash") or "") != (doc.get("source_response_hash") or ""):
        frappe.throw(
            _("IPC source response hash changed unexpectedly; refresh the draft."),
            frappe.ValidationError,
        )
    if (stored.get("evidence_manifest_hash") or "") != (doc.get("evidence_manifest_hash") or ""):
        frappe.throw(
            _("IPC evidence manifest hash changed unexpectedly; refresh the draft."),
            frappe.ValidationError,
        )
    return stored


def _verify_governed_ipc_source(
    doc,
    *,
    locking: bool = False,
    compare_stored: bool = True,
    governed: bool | None = None,
) -> dict | None:
    header_name = str(doc.get("boq_header") or "")
    if governed is None:
        governed = _location_evidence.is_governed_header(header_name, locking=locking)
    if not governed:
        return None
    if cint(doc.get("is_opening_baseline")) == 1:
        return None
    eff_cutoff = getdate(doc.get("cutoff_date") or doc.get("ipc_period_end")).isoformat()
    current = get_ipc_handoff_snapshot(header_name, eff_cutoff, locking=locking)
    if not current.get("location_governed"):
        if locking:
            frappe.throw(
                _("Location measurement governance changed while waiting for locks; reload and retry."),
                frappe.ValidationError,
            )
        return None
    _location_evidence.reconcile_location_ledger_to_item_totals(
        header_name, eff_cutoff, current, locking=locking
    )
    _location_evidence.assert_cutoff_readers_agree(
        header_name, eff_cutoff, current, locking=locking, governed=True
    )
    _location_evidence.assert_ipc_rows_match_handoff(
        current,
        doc.get("items") or (),
        doc.get("measurement_snapshots") or (),
        context=f"IPC Calculation '{doc.get('name') or 'new'}' cutoff {eff_cutoff}",
        governed=True,
    )
    if compare_stored:
        stored = _verify_stored_source_handoff(doc)
        if _location_evidence.canonical_handoff_state_hash(
            stored
        ) != _location_evidence.canonical_handoff_state_hash(current):
            frappe.throw(
                _(
                    "IPC source ledger changed since draft preparation; refresh the IPC draft before continuing."
                ),
                frappe.ValidationError,
            )
    return current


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
    rows = current_boq_sql(
        """
        SELECT name
        FROM `tabIPC Calculation`
        WHERE boq_header = %s
          AND status IN ('Opening Locked', 'Commercial Approved')
        ORDER BY sequence_no DESC, creation DESC
        LIMIT 1 FOR UPDATE
        """,
        boq_header,
        as_dict=True,
    )
    if not rows:
        return None
    return frappe.get_doc("IPC Calculation", rows[0].name, for_update=True)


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


def _append_deduction_snapshot_payload(payload: dict, doc, *, include_audit: bool = True) -> None:
    """Append the frozen Slice 3B schedule and lines only when they exist (legacy hash safe)."""
    if not (doc.get("deduction_schedule_snapshot") or doc.get("deduction_lines")):
        return
    money_fields = (
        "basis_amount_used",
        "prior_approved_cum_amount",
        "system_cum_amount",
        "owner_cum_amount",
        "approved_cum_amount",
        "period_system_amount",
        "period_owner_amount",
        "period_approved_amount",
        "variance_amount",
    )
    payload["deduction_engine_version"] = doc.get("deduction_engine_version") or ""
    payload["deduction_calculation_mode_snapshot"] = doc.get("deduction_calculation_mode_snapshot") or ""
    payload["deduction_schedule_hash"] = doc.get("deduction_schedule_hash") or ""
    payload["deduction_schedule_snapshot"] = doc.get("deduction_schedule_snapshot") or ""
    payload["taxable_base_period_snapshot"] = dec_str(to_decimal(doc.get("taxable_base_period_snapshot")))
    payload["taxable_base_cum_snapshot"] = dec_str(to_decimal(doc.get("taxable_base_cum_snapshot")))
    payload["negative_supply_route"] = doc.get("negative_supply_route") or ""
    if doc.get("taxable_base_period_effective_snapshot") not in (None, ""):
        payload["taxable_base_period_effective_snapshot"] = dec_str(
            to_decimal(doc.get("taxable_base_period_effective_snapshot"))
        )
    if doc.get("negative_supply_carry_amount_snapshot") not in (None, ""):
        payload["negative_supply_carry_amount_snapshot"] = dec_str(
            to_decimal(doc.get("negative_supply_carry_amount_snapshot"))
        )
    lines = []
    for row in doc.get("deduction_lines") or ():
        entry = {
            "rule_code": row.get("rule_code") or "",
            "summary_bucket": row.get("summary_bucket") or "",
            "occurrence_key": row.get("occurrence_key") or "",
            **{field: dec_str(to_decimal(row.get(field))) for field in money_fields},
        }
        if include_audit:
            entry["audit_json"] = row.get("audit_json") or ""
        lines.append(entry)
    payload["deduction_lines"] = lines


def _snapshot_field(row, field):
    return row.get(field) if hasattr(row, "get") else getattr(row, field, None)


def _canonical_snapshot_list(raw) -> list:
    if raw in (None, ""):
        return []
    if isinstance(raw, list | tuple):
        values = list(raw)
    else:
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return []
        values = list(parsed) if isinstance(parsed, list) else []
    return sorted(str(value) for value in values)


def _location_snapshot_digest(rows) -> list[dict]:
    """Conditional digest of project_location-typed snapshots (legacy rows untouched)."""
    entries = []
    for row in rows or ():
        project_location = str(_snapshot_field(row, "project_location") or "").strip()
        if not project_location:
            continue
        entries.append(
            {
                "boq_item": _snapshot_field(row, "boq_item") or "",
                "node_type": _snapshot_field(row, "node_type") or "",
                "boq_item_stage": _snapshot_field(row, "boq_item_stage") or "",
                "execution_breakdown_node_id": _snapshot_field(row, "execution_breakdown_node_id") or "",
                "project_location": project_location,
                "location_ref": _snapshot_field(row, "location_ref") or "",
                "location_code_snapshot": _snapshot_field(row, "location_code_snapshot") or "",
                "location_title_snapshot": _snapshot_field(row, "location_title_snapshot") or "",
                "location_title_ar_snapshot": _snapshot_field(row, "location_title_ar_snapshot") or "",
                "location_villa_no_snapshot": _snapshot_field(row, "location_villa_no_snapshot") or "",
                "policy_version_snapshot": cint(_snapshot_field(row, "policy_version_snapshot")),
                "measurement_mode_snapshot": _snapshot_field(row, "measurement_mode_snapshot") or "",
                "unit_effective_planned_qty": dec_str(
                    to_decimal(_snapshot_field(row, "unit_effective_planned_qty"))
                ),
                "planned_qty": dec_str(to_decimal(_snapshot_field(row, "planned_qty"))),
                "cum_accepted_qty": dec_str(to_decimal(_snapshot_field(row, "cum_accepted_qty"))),
                "opening_balance_qty": dec_str(to_decimal(_snapshot_field(row, "opening_balance_qty"))),
                "late_accepted_qty": dec_str(to_decimal(_snapshot_field(row, "late_accepted_qty"))),
                "percent_complete": dec_str(to_decimal(_snapshot_field(row, "percent_complete"))),
                "percent_retention": dec_str(to_decimal(_snapshot_field(row, "percent_retention"))),
                "retention_is_explicit": cint(_snapshot_field(row, "retention_is_explicit")),
                "effective_retention_line_id": _snapshot_field(row, "effective_retention_line_id") or "",
                "reference_rate": dec_str(to_decimal(_snapshot_field(row, "reference_rate"))),
                "reference_rate_is_explicit": cint(_snapshot_field(row, "reference_rate_is_explicit")),
                "node_net_value_b": dec_str(to_decimal(_snapshot_field(row, "node_net_value_b"))),
                "wbs_path_snapshot": _snapshot_field(row, "wbs_path_snapshot") or "",
                "stage_plan_status_snapshot": _snapshot_field(row, "stage_plan_status_snapshot") or "",
                "progress_measurement_ids": _canonical_snapshot_list(
                    _snapshot_field(row, "progress_measurement_ids")
                ),
                "measurement_line_ids": _canonical_snapshot_list(
                    _snapshot_field(row, "measurement_line_ids")
                ),
                "measurement_dates": _canonical_snapshot_list(_snapshot_field(row, "measurement_dates")),
                "qs_acceptance_dates": _canonical_snapshot_list(_snapshot_field(row, "qs_acceptance_dates")),
                "cutoff_date": str(_snapshot_field(row, "cutoff_date") or ""),
                "rate_band_version": _snapshot_field(row, "rate_band_version") or "",
                "revision_ids": _canonical_snapshot_list(_snapshot_field(row, "revision_ids")),
                "source_response_hash": _snapshot_field(row, "source_response_hash") or "",
                "evidence_manifest_hash": _snapshot_field(row, "evidence_manifest_hash") or "",
            }
        )
    entries.sort(
        key=lambda row: (
            row["boq_item"],
            row["boq_item_stage"],
            row["project_location"],
            row["location_ref"],
            row["node_type"],
        )
    )
    return entries


def _contract_member_location_evidence(members) -> list[dict]:
    evidence = []
    for row in members or ():
        member_name = (row.get("ipc_calculation") or "").strip()
        if not member_name or not frappe.db.exists("IPC Calculation", member_name):
            continue
        member = frappe.get_doc("IPC Calculation", member_name)
        snapshot_digest = _location_snapshot_digest(member.get("measurement_snapshots"))
        if not snapshot_digest:
            continue
        evidence.append(
            {
                "boq_header": row.get("boq_header") or member.get("boq_header") or "",
                "ipc_calculation": member_name,
                "location_measurement_snapshots": snapshot_digest,
            }
        )
    evidence.sort(key=lambda row: (row["ipc_calculation"], row["boq_header"]))
    return evidence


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
    _append_fd11_snapshot_payload(payload, ipc_doc)
    _append_deduction_snapshot_payload(payload, ipc_doc)
    location_snapshots = _location_snapshot_digest(ipc_doc.get("measurement_snapshots"))
    if location_snapshots:
        payload["location_measurement_snapshots"] = location_snapshots
    if cint(ipc_doc.get("is_opening_baseline")) == 1:
        ext_inv = to_decimal(ipc_doc.get("opening_external_invoiced_total") or 0)
        ext_col = to_decimal(ipc_doc.get("opening_external_collected_total") or 0)
        ext_ref = (ipc_doc.get("opening_external_reconciliation_ref") or "").strip()
        if ext_inv != ZERO or ext_col != ZERO or ext_ref:
            payload["opening_external_baseline"] = {
                "invoiced_total": dec_str(ext_inv),
                "collected_total": dec_str(ext_col),
                "ar_balance": dec_str(ext_inv - ext_col),
                "reconciliation_ref": ext_ref,
            }
    return compute_canonical_sha256(payload)


CERTIFICATION_BASES = frozenset({"Internal Only", "External Recorded", "External Signed Document"})


def _fd11_snapshot_enabled(doc) -> bool:
    """Return True when an FD-11 (Slice 3A) field is present, keeping legacy hashes stable."""
    return bool(
        (doc.get("certification_basis") or "").strip() or (doc.get("finance_verification_hash") or "").strip()
    )


def _append_fd11_snapshot_payload(payload: dict, doc) -> None:
    if not _fd11_snapshot_enabled(doc):
        return
    payload["fd11_evidence"] = {
        "certification_basis": (doc.get("certification_basis") or "").strip(),
        "owner_ipc_reference": (doc.get("owner_ipc_reference") or "").strip(),
        "owner_ipc_document_hash": (doc.get("owner_ipc_document_hash") or "").strip(),
        "consultant_certified_date": str(doc.get("consultant_certified_date") or ""),
        "external_certifier_name": (doc.get("external_certifier_name") or "").strip(),
        "external_certifier_role": (doc.get("external_certifier_role") or "").strip(),
        "external_certification_channel": (doc.get("external_certification_channel") or "").strip(),
    }
    payload["fd11_quantity_audit"] = [
        {
            "boq_item": row.boq_item,
            "system_calculated_qty": dec_str(to_decimal(row.get("system_calculated_qty"))),
            "owner_certified_qty": dec_str(to_decimal(row.get("owner_certified_qty"))),
            "approved_qty": dec_str(to_decimal(row.get("approved_qty"))),
            "variance_owner_system_qty": dec_str(to_decimal(row.get("variance_owner_system_qty"))),
            "variance_approved_system_qty": dec_str(to_decimal(row.get("variance_approved_system_qty"))),
        }
        for row in (doc.get("items") or ())
    ]


def _compute_finance_verification_hash(doc, *, is_contract_cert: bool = False) -> str:
    """Hash the effective financial content Finance verified; the stamp itself is excluded."""
    payload = {
        "doctype": "IPC Contract Certificate" if is_contract_cert else "IPC Calculation",
        "name": doc.name,
        "boq_header": doc.get("boq_header") or "",
        "lead_boq_header": doc.get("lead_boq_header") or "",
        "contract_reference": doc.get("contract_reference") or "",
        "ipc_number": doc.get("ipc_number") or "",
        "certificate_number": doc.get("certificate_number") or "",
        "project": doc.get("project") or "",
        "company": doc.get("company") or "",
        "customer": doc.get("customer") or "",
        "currency": doc.get("currency") or "",
        "sequence_no": cint(doc.get("sequence_no")),
        "is_opening_baseline": cint(doc.get("is_opening_baseline")),
        "cutoff_date": str(doc.get("cutoff_date") or ""),
        "valuation_rule_version": doc.get("valuation_rule_version") or "",
        "certification_basis": (doc.get("certification_basis") or "").strip(),
        "owner_ipc_reference": (doc.get("owner_ipc_reference") or "").strip(),
        "owner_ipc_document_hash": (doc.get("owner_ipc_document_hash") or "").strip(),
        "consultant_certified_date": str(doc.get("consultant_certified_date") or ""),
        "external_certifier_name": (doc.get("external_certifier_name") or "").strip(),
        "external_certifier_role": (doc.get("external_certifier_role") or "").strip(),
        "external_certification_channel": (doc.get("external_certification_channel") or "").strip(),
        "owner_certified_net_payable": dec_str(to_decimal(doc.get("owner_certified_net_payable"))),
        "approved_net_payable": dec_str(to_decimal(doc.get("approved_net_payable"))),
        "period_net_certified_work": dec_str(to_decimal(doc.get("period_net_certified_work"))),
        "cumulative_current_net_payable": dec_str(to_decimal(doc.get("cumulative_current_net_payable"))),
        "items": [
            {
                "boq_item": row.boq_item,
                "accepted_measured_cum_qty": dec_str(to_decimal(row.get("accepted_measured_cum_qty"))),
                "prior_certified_cum_qty": dec_str(to_decimal(row.get("prior_certified_cum_qty"))),
                "current_certified_cum_qty": dec_str(to_decimal(row.get("current_certified_cum_qty"))),
                "period_certified_qty": dec_str(to_decimal(row.get("period_certified_qty"))),
                "system_calculated_qty": dec_str(to_decimal(row.get("system_calculated_qty"))),
                "owner_certified_qty": dec_str(to_decimal(row.get("owner_certified_qty"))),
                "approved_qty": dec_str(to_decimal(row.get("approved_qty"))),
                "system_calculated_value": dec_str(to_decimal(row.get("system_calculated_value"))),
                "owner_certified_value": dec_str(to_decimal(row.get("owner_certified_value"))),
                "approved_value": dec_str(to_decimal(row.get("approved_value"))),
                "period_approved_value": dec_str(to_decimal(row.get("period_approved_value"))),
                "negative_classification": row.get("negative_classification") or "None",
            }
            for row in (doc.get("items") or ())
        ],
        "financial_summary": [
            {
                "component_type": row.component_type,
                "direction": row.direction or FINANCIAL_COMPONENT_DIRECTIONS.get(row.component_type, ""),
                "system_calculated_amount": dec_str(to_decimal(row.get("system_calculated_amount"))),
                "owner_certified_amount": dec_str(to_decimal(row.get("owner_certified_amount"))),
                "approved_amount": dec_str(to_decimal(row.get("approved_amount"))),
                "variance_amount": dec_str(to_decimal(row.get("variance_amount"))),
                "cumulative_previous_amount": dec_str(to_decimal(row.get("cumulative_previous_amount"))),
                "cumulative_current_amount": dec_str(to_decimal(row.get("cumulative_current_amount"))),
            }
            for row in (doc.get("financial_summary") or ())
        ],
    }
    if is_contract_cert:
        payload["members"] = [
            {
                "boq_header": row.boq_header,
                "ipc_calculation": row.ipc_calculation,
                "cumulative_net_certified_work": dec_str(
                    to_decimal(row.get("cumulative_net_certified_work"))
                ),
                "period_net_certified_work": dec_str(to_decimal(row.get("period_net_certified_work"))),
            }
            for row in (doc.get("members") or ())
        ]
        payload["member_items"] = []
        for row in doc.get("members") or ():
            if not row.ipc_calculation or not frappe.db.exists("IPC Calculation", row.ipc_calculation):
                continue
            member = frappe.get_doc("IPC Calculation", row.ipc_calculation)
            payload["member_items"].append(
                {
                    "ipc_calculation": row.ipc_calculation,
                    "items": [
                        {
                            "boq_item": item.boq_item,
                            "current_certified_cum_qty": dec_str(
                                to_decimal(item.get("current_certified_cum_qty"))
                            ),
                            "system_calculated_qty": dec_str(to_decimal(item.get("system_calculated_qty"))),
                            "owner_certified_qty": dec_str(to_decimal(item.get("owner_certified_qty"))),
                            "approved_qty": dec_str(to_decimal(item.get("approved_qty"))),
                            "system_calculated_value": dec_str(
                                to_decimal(item.get("system_calculated_value"))
                            ),
                            "owner_certified_value": dec_str(to_decimal(item.get("owner_certified_value"))),
                            "approved_value": dec_str(to_decimal(item.get("approved_value"))),
                            "period_approved_value": dec_str(to_decimal(item.get("period_approved_value"))),
                        }
                        for item in (member.get("items") or ())
                    ],
                }
            )
        member_location_evidence = _contract_member_location_evidence(doc.get("members"))
        if member_location_evidence:
            payload["member_location_evidence"] = member_location_evidence
    else:
        location_snapshots = _location_snapshot_digest(doc.get("measurement_snapshots"))
        if location_snapshots:
            payload["location_measurement_snapshots"] = location_snapshots
    _append_deduction_snapshot_payload(payload, doc, include_audit=False)
    return compute_canonical_sha256(payload)


def _resolve_certification_evidence(
    *,
    attached_doctype: str,
    attached_name: str,
    certification_basis: str | None,
    owner_ipc_reference: str | None,
    owner_ipc_document: str | None,
    consultant_certified_date: str | None,
    external_certifier_name: str | None,
    external_certifier_role: str | None,
    external_certification_channel: str | None,
) -> dict:
    """Validate optional FD-11 external evidence and classify the certification path (D-01)."""
    reference = (owner_ipc_reference or "").strip()
    document = (owner_ipc_document or "").strip()
    certifier = (external_certifier_name or "").strip()
    basis = (certification_basis or "").strip()
    if basis and basis not in CERTIFICATION_BASES:
        frappe.throw(
            _("Certification Basis must be one of: {0}.").format(", ".join(sorted(CERTIFICATION_BASES)))
        )
    if not basis:
        if document:
            basis = "External Signed Document"
        elif certifier or reference:
            basis = "External Recorded"
        else:
            basis = "Internal Only"
    if basis == "External Signed Document" and not document:
        frappe.throw(_("An external signed certification requires a private PDF attachment."))
    if basis == "External Recorded" and not certifier:
        frappe.throw(_("An externally recorded certification requires the external certifier name."))
    if basis == "Internal Only" and certifier:
        frappe.throw(_("External certifier identity is inconsistent with an Internal Only certification."))

    file_doc = None
    pdf_sha = None
    if document:
        file_doc = validate_private_pdf_attachment(
            document,
            attached_doctype,
            attached_name,
            require_present=True,
            label=_("Owner Signed IPC Document"),
        )
        pdf_sha = compute_file_sha256(file_doc)
    certified_date = getdate(consultant_certified_date).isoformat() if consultant_certified_date else None
    return {
        "certification_basis": basis,
        "owner_ipc_reference": reference,
        "owner_ipc_document": file_doc.file_url if file_doc else None,
        "owner_ipc_document_hash": pdf_sha,
        "consultant_certified_date": certified_date,
        "external_certifier_name": certifier or None,
        "external_certifier_role": (external_certifier_role or "").strip() or None,
        "external_certification_channel": (external_certification_channel or "").strip() or None,
    }


def _validate_certification_evidence_on_approval(doc, *, attached_doctype: str) -> str | None:
    """Re-validate frozen evidence on approval; external PDF remains optional (F-01)."""
    basis = (doc.get("certification_basis") or "").strip()
    if not basis or basis not in CERTIFICATION_BASES:
        frappe.throw(
            _("A governance certification record (Internal Only or external) is required before approval.")
        )
    if not (doc.get("consultant_recorded_by") or "").strip() or not doc.get("consultant_recorded_on"):
        frappe.throw(_("The internal certification recorder and timestamp are required before approval."))
    document = (doc.get("owner_ipc_document") or "").strip()
    if not document:
        if basis == "External Signed Document":
            frappe.throw(_("The external signed certification PDF is missing."))
        if basis == "External Recorded" and not (doc.get("external_certifier_name") or "").strip():
            frappe.throw(_("The external certifier name is missing."))
        return None
    file_doc = validate_private_pdf_attachment(
        document,
        attached_doctype,
        doc.name,
        require_present=True,
        label=_("Owner Signed IPC Document"),
    )
    pdf_sha = compute_file_sha256(file_doc)
    if doc.get("owner_ipc_document_hash") and pdf_sha != doc.owner_ipc_document_hash:
        frappe.throw(
            _("Owner Signed IPC Document SHA-256 mismatch; re-upload or re-record certification."),
            frappe.ValidationError,
        )
    return pdf_sha


def verify_ipc_finance(doctype: str, docname: str):
    """Independent Finance verification of current effective content for either certificate path (F-02)."""
    user = _enforce_authenticated_active_user()
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(
            _("Only an explicit Accountant or Accounts Manager can verify IPC financial content."),
            frappe.PermissionError,
        )
    if doctype == "IPC Contract Certificate":
        cert_doc = frappe.get_doc(doctype, docname)
        member_headers = [m.boq_header for m in (cert_doc.members or ())]
        ctx = _load_and_validate_contract_headers(
            member_headers,
            user=user,
            allowed_roles=FINANCE_VERIFIER_ROLES,
            lead_boq_header=cert_doc.lead_boq_header,
            contract_reference=cert_doc.contract_reference,
            require_explicit_role=True,
        )
        ordered = ctx["ordered"]
        pre_map = _lock_contract_location_evidence(ordered, ctx["project"])
        _lock_contract_certificate_chain(cert_doc.project, cert_doc.contract_reference, ordered)
        doc, member_docs, _member_locked_headers = _load_locked_contract_with_members(
            docname, ordered, user, ctx["project"]
        )
        governed_map = _recheck_contract_governance_locked(
            ordered, ctx["project"], pre_map, action="contract Finance verification"
        )
        if cint(doc.is_opening_baseline) == 1:
            frappe.throw(_("Use opening-certificate Finance verification for IPC-000."))
        if doc.status not in (
            "Submitted for Certification",
            "Consultant Signed — Pending Commercial Approval",
            "Pending Reconciliation",
        ):
            frappe.throw(_("Finance verification applies only to submitted or certified certificates."))
        if user in {doc.prepared_by, doc.submitted_by, doc.consultant_recorded_by}:
            frappe.throw(
                _("Segregation of Duties violation: Finance verifier must be independent."),
                frappe.PermissionError,
            )
        for m_doc in member_docs:
            _verify_governed_ipc_source(
                m_doc,
                locking=True,
                compare_stored=True,
                governed=governed_map.get(m_doc.boq_header, False),
            )
        now_str = str(now_datetime())
        with _contract_cert_transition_context(doc.name):
            doc.finance_verified_by = user
            doc.finance_verified_on = now_str
            doc.finance_verification_hash = _compute_finance_verification_hash(doc, is_contract_cert=True)
            doc.save(ignore_permissions=True)
        return doc

    if doctype != "IPC Calculation":
        frappe.throw(_("Unsupported doctype for Finance verification: {0}.").format(doctype))
    doc = frappe.get_doc(doctype, docname)
    _enforce_standalone_ipc_not_contract_bound(doc, "verify_ipc_finance")
    _enforce_ipc_project_access(user, doc.project, doc.boq_header)
    locked_header_name = str(doc.boq_header or "")
    pre_governed = _lock_governed_location_evidence(locked_header_name, doc.project)
    _lock_ipc_chain(locked_header_name)
    doc = _load_locked_ipc_calculation(docname)
    if str(doc.boq_header or "") != locked_header_name:
        frappe.throw(
            _("IPC header changed while waiting for locks; reload and retry."), frappe.ValidationError
        )
    _enforce_standalone_ipc_not_contract_bound(doc, "verify_ipc_finance")
    if cint(doc.is_opening_baseline) == 1:
        frappe.throw(_("Use verify_opening_baseline_finance for IPC-000."))
    header = _verify_locked_header_scope(doc, user, expected_header=locked_header_name)
    governed_location = _recheck_governance_locked(
        header.get("name"), header.get("project"), pre_governed, action="Finance verification"
    )
    if doc.status not in (
        "Submitted for Certification",
        "Consultant Signed — Pending Commercial Approval",
        "Pending Reconciliation",
    ):
        frappe.throw(_("Finance verification applies only to submitted or certified IPCs."))
    if user in {doc.prepared_by, doc.submitted_by, doc.consultant_recorded_by}:
        frappe.throw(
            _("Segregation of Duties violation: Finance verifier must be independent."),
            frappe.PermissionError,
        )
    _verify_governed_ipc_source(doc, locking=True, compare_stored=True, governed=governed_location)
    now_str = str(now_datetime())
    with _ipc_transition_context(doc.name):
        doc.finance_verified_by = user
        doc.finance_verified_on = now_str
        doc.finance_verification_hash = _compute_finance_verification_hash(doc)
        doc.save(ignore_permissions=True)
    return doc


def assert_ipc_finance_verified(doc, *, is_contract_cert: bool = False) -> str:
    """Return 'current' or 'legacy_attested'; raise when approval evidence is absent or stale."""
    current_hash = _compute_finance_verification_hash(doc, is_contract_cert=is_contract_cert)
    stored = (doc.get("finance_verification_hash") or "").strip()
    if stored:
        if stored != current_hash:
            frappe.throw(
                _(
                    "Finance verification is out of date after a financial edit; re-verify before approval or settlement."
                ),
                frappe.ValidationError,
            )
        return "current"
    approved_hash = (doc.get("approved_snapshot_sha256") or "").strip()
    if approved_hash and _verify_approved_snapshot_hash(doc, is_contract_cert=is_contract_cert):
        if (
            (doc.get("finance_attested_snapshot_sha256") or "").strip() == approved_hash
            and (doc.get("finance_attested_by") or "").strip()
            and doc.get("finance_attested_on")
        ):
            return "legacy_attested"
        frappe.throw(
            _(
                "Legacy approval requires a linked Finance attestation against its exact approved snapshot before settlement."
            ),
            frappe.ValidationError,
        )
    frappe.throw(_("Finance verification is required before approval or settlement."), frappe.ValidationError)


def attest_legacy_ipc_finance(doctype: str, docname: str, *, reference: str):
    """Record Finance attestation against an existing pre-3A approved snapshot (metadata-only write)."""
    user = _enforce_authenticated_active_user()
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(_("Only Finance can attest a legacy certificate."), frappe.PermissionError)
    if doctype not in ("IPC Calculation", "IPC Contract Certificate"):
        frappe.throw(_("Unsupported doctype for legacy attestation."))
    if not (reference or "").strip():
        frappe.throw(_("A legacy Finance attestation reference is required."))
    doc = frappe.get_doc(doctype, docname)
    is_cert = doctype == "IPC Contract Certificate"
    if doc.status not in APPROVED_IPC_STATUSES:
        frappe.throw(_("Only approved legacy certificates can be attested."))
    if (doc.get("finance_verification_hash") or "").strip():
        frappe.throw(_("This certificate already carries current Finance verification."))
    if not _verify_approved_snapshot_hash(doc, is_contract_cert=is_cert):
        frappe.throw(_("The approved snapshot hash is missing or invalid; attestation refused."))
    # Direct setter is deliberate: the approved certificate is frozen and only audit metadata changes.
    frappe.db.set_value(
        doctype,
        docname,
        {
            "finance_attested_by": user,
            "finance_attested_on": now_datetime(),
            "finance_attested_snapshot_sha256": doc.approved_snapshot_sha256,
            "finance_attestation_reference": reference.strip(),
        },
    )
    return frappe.get_doc(doctype, docname)


def compute_quantity_audit(system_qty, owner_qty, approved_qty) -> dict:
    """Return the AD-06 quantity reconciliation triple and explicit variances."""
    system_val = to_decimal(system_qty)
    owner_val = to_decimal(owner_qty)
    approved_val = to_decimal(approved_qty)
    return {
        "system_calculated_qty": system_val,
        "owner_certified_qty": owner_val,
        "approved_qty": approved_val,
        "variance_owner_system_qty": owner_val - system_val,
        "variance_approved_system_qty": approved_val - system_val,
    }


def _build_engine_nodes_from_evidence(
    raw_nodes: list[dict],
    *,
    factor: Decimal,
    frozen_snapshot_rates: dict[tuple, str] | None = None,
    boq_item: str | None = None,
) -> list[dict]:
    """Assemble Engine B/C node dicts while preserving frozen per-node reference_rate."""
    nodes: list[dict] = []
    for n in raw_nodes:
        st_id = n.get("boq_item_stage")
        loc_ref = n.get("location_ref") or ""
        project_location = n.get("project_location") or ""
        if "reference_rate_is_explicit" in n and not n["reference_rate_is_explicit"]:
            ref_rate = None
        else:
            ref_rate = n.get("reference_rate")
        if (
            (ref_rate is None or ref_rate == "")
            and frozen_snapshot_rates is not None
            and boq_item is not None
        ):
            ref_rate = frozen_snapshot_rates.get((boq_item, st_id or "", loc_ref, project_location))
            if ref_rate is None:
                ref_rate = frozen_snapshot_rates.get((boq_item, st_id or "", loc_ref))
        retention_node = {
            "node_type": n.get("node_type") or "BOQ Item",
            "boq_item_stage": st_id,
            "execution_breakdown_node_id": n.get("execution_node"),
            "location_ref": loc_ref,
            "project_location": project_location,
            "executed_qty": n.get("cum_accepted_measured_qty"),
            "planned_qty": n.get("planned_qty"),
            "percent_retention": n.get("percent_retention"),
            "reference_rate": ref_rate if ref_rate not in (None, "") else None,
            "factor": dec_str(factor),
        }
        if "retention_is_explicit" in n:
            retention_node["retention_is_explicit"] = bool(n.get("retention_is_explicit"))
        nodes.append(retention_node)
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


DEDUCTION_LINE_FIELDS = (
    "rule_code",
    "sequence",
    "deduction_type",
    "summary_bucket",
    "calculation_method",
    "trigger_cadence",
    "formula_mode",
    "base_reference",
    "basis_amount_used",
    "applied_rate_or_fixed",
    "prior_approved_cum_amount",
    "system_cum_amount",
    "owner_cum_amount",
    "approved_cum_amount",
    "period_system_amount",
    "period_owner_amount",
    "period_approved_amount",
    "variance_amount",
    "variance_reason_code",
    "variance_reason",
    "supporting_evidence",
    "held_fund_pool",
    "occurrence_key",
    "occurrence_state",
    "triggered",
    "trigger_reason",
    "override_policy",
    "affects_taxable_base",
    "audit_json",
    "rule_version",
)


def _deduction_calculation_mode(profile) -> str:
    mode = (profile.get("deduction_calculation_mode") or "Manual Verified Summary").strip()
    return mode if mode in VALID_DEDUCTION_CALCULATION_MODES else "Manual Verified Summary"


def _cutover_openings_map(cut) -> dict[str, Decimal]:
    return {str(row.rule_code): to_decimal(row.opening_cum_amount) for row in (cut.get("openings") or ())}


def _compute_cutover_verification_hash(cut) -> str:
    """Immutable hash of the economic and source-chain content of a cutover."""
    openings = []
    for row in cut.get("openings") or ():
        openings.append(
            {
                "rule_code": str(row.get("rule_code") or ""),
                "summary_bucket": row.get("summary_bucket") or "",
                "opening_cum_amount": dec_str(to_decimal(row.get("opening_cum_amount"))),
                "source": row.get("source") or "",
                "legacy_amount": (
                    dec_str(to_decimal(row.get("legacy_amount")))
                    if row.get("legacy_amount") not in (None, "")
                    else ""
                ),
            }
        )
    openings.sort(key=lambda row: row["rule_code"])
    payload = {
        "commercial_profile": cut.get("commercial_profile") or "",
        "boq_header": cut.get("boq_header") or "",
        "project": cut.get("project") or "",
        "contract_reference": cut.get("contract_reference") or "",
        "currency": cut.get("currency") or "",
        "cutover_reference": cut.get("cutover_reference") or "",
        "cutover_date": str(cut.get("cutover_date") or ""),
        "source_mode": cut.get("source_mode") or "",
        "legacy_total": (
            dec_str(to_decimal(cut.get("legacy_total"))) if cut.get("legacy_total") not in (None, "") else ""
        ),
        "schedule_hash": cut.get("schedule_hash") or "",
        "source_certificate_type": cut.get("source_certificate_type") or "",
        "source_certificate": cut.get("source_certificate") or "",
        "source_sequence_no": cint(cut.get("source_sequence_no")),
        "source_approved_hash": cut.get("source_approved_hash") or "",
        "source_summary_hash": cut.get("source_summary_hash") or "",
        "reference_shadow_hash": cut.get("reference_shadow_hash") or "",
        "openings": openings,
    }
    return compute_canonical_sha256(payload)


def _compute_deduction_parity_hash(
    cut_name: str, schedule_hash: str, reference_shadow_hash: str, checked: int
) -> str:
    return compute_canonical_sha256(
        {
            "cutover": cut_name,
            "schedule_hash": schedule_hash,
            "reference_shadow_hash": reference_shadow_hash or "",
            "checked": int(checked),
        }
    )


def compute_policy_enforced_attestation_hash(profile, *, schedule_hash: str | None = None) -> str:
    """Bind the explicit Policy Enforced mode attestation to the mode, schedule and actors."""
    rules = _rule_schedule_payload(profile)
    if schedule_hash is None:
        schedule_hash = compute_rule_schedule_sha256_v2(rules)
    return compute_canonical_sha256(
        {
            "mode": _deduction_calculation_mode(profile),
            "schedule_hash": schedule_hash,
            "exception_reference": (profile.get("policy_enforced_exception_reference") or "").strip(),
            "finance_approved_by": (profile.get("policy_enforced_finance_approved_by") or "").strip(),
            "finance_approved_on": str(profile.get("policy_enforced_finance_approved_on") or ""),
            "commercial_approved_by": (profile.get("policy_enforced_commercial_approved_by") or "").strip(),
            "commercial_approved_on": str(profile.get("policy_enforced_commercial_approved_on") or ""),
        }
    )


def _cutover_binding_error(
    profile, cut, *, require_applied: bool = True, require_hash: bool = True
) -> str | None:
    """Return a human-readable reason when a cutover is not bound to this profile."""
    if cut is None:
        return "No deduction cutover is bound to the profile."
    if (cut.get("commercial_profile") or "") != profile.name:
        return "The deduction cutover belongs to another commercial profile."
    if (cut.get("boq_header") or "") != (profile.get("boq_header") or ""):
        return "The deduction cutover belongs to another BOQ Header."
    if (cut.get("contract_reference") or "") != (profile.get("contract_reference") or ""):
        return "The deduction cutover belongs to another contract reference."
    if (cut.get("currency") or "") != (profile.get("currency") or ""):
        return "The deduction cutover currency does not match the profile currency."
    project = frappe.db.get_value("BOQ Header", profile.get("boq_header"), "project")
    if project and project != (profile.get("project") or ""):
        return "The deduction cutover project does not match the profile project."
    if (cut.get("project") or "") and (cut.get("project") or "") != (profile.get("project") or ""):
        return "The deduction cutover row belongs to another project."
    source = _cutover_source_document(profile, cut.get("cutover_date"))
    if (cut.get("source_certificate") or "") != (source.name if source else ""):
        return "The deduction cutover source certificate does not match the approved chain at its date."
    if source is not None:
        if (cut.get("source_approved_hash") or "") != (source.get("approved_snapshot_sha256") or ""):
            return "The deduction cutover source approval hash does not verify."
        expected_summary = compute_canonical_sha256(
            [
                [row.component_type, dec_str(to_decimal(row.cumulative_current_amount))]
                for row in (source.get("financial_summary") or ())
            ]
        )
        if (cut.get("source_summary_hash") or "") != expected_summary:
            return "The deduction cutover source summary hash does not verify."
    if require_applied and (cut.get("status") or "") != "Applied":
        return "The deduction cutover has not been applied."
    if require_hash:
        if not (cut.get("finance_verified_by") or "").strip():
            return "The deduction cutover has no Finance verification."
        if not cut.get("finance_verified_on"):
            return "The deduction cutover has no Finance verification date."
        expected_hash = _compute_cutover_verification_hash(cut)
        if (cut.get("finance_verification_hash") or "") != expected_hash:
            return "The deduction cutover Finance verification hash does not verify."
    rules = _rule_schedule_payload(profile)
    current_hash, legacy_hash = _rule_schedule_hashes(rules)
    cut_hash = (cut.get("schedule_hash") or "").strip()
    matched_hash = _matched_rule_schedule_hash(cut_hash, rules)
    if matched_hash is None:
        return "The deduction cutover schedule hash does not match the current schedule."
    if matched_hash == legacy_hash and legacy_hash != current_hash:
        reason = _frozen_schedule_principal_error(
            profile,
            rules,
            profile.get("deduction_schedule_snapshot"),
            label=_("The legacy deduction cutover schedule"),
        )
        if reason:
            return reason
    rule_codes = [str(rule.get("rule_code")) for rule in rules]
    if len(rule_codes) != len(set(rule_codes)):
        return "The deduction schedule contains duplicate rule codes."
    openings = _cutover_openings_map(cut)
    if set(openings) != set(rule_codes) or len(cut.get("openings") or ()) != len(rule_codes):
        return "The deduction cutover openings do not match the schedule rules exactly."
    return None


def _activated_deduction_cutover(profile):
    """Return the applied cutover only when the full activation binding verifies."""
    if _deduction_calculation_mode(profile) == "Manual Verified Summary":
        return None
    if not _rule_schedule_payload(profile):
        return None
    cutover_name = (profile.get("deduction_activation_cutover") or "").strip()
    if not cutover_name:
        return None
    try:
        if not frappe.db.exists("Contract Deduction Cutover", cutover_name):
            return None
        cut = frappe.get_doc("Contract Deduction Cutover", cutover_name)
    except Exception:
        return None
    if (profile.get("deduction_parity_status") or "") != "Passed":
        return None
    rules = _rule_schedule_payload(profile)
    current_hash, legacy_hash = _rule_schedule_hashes(rules)
    matched_hash = _matched_rule_schedule_hash(profile.get("deduction_schedule_hash"), rules)
    if matched_hash is None:
        return None
    if matched_hash == legacy_hash and legacy_hash != current_hash:
        # Applied historical schedule: the legacy fingerprint does not bind the principal, so
        # the frozen activation snapshot must still agree with the live effective rules.
        if _frozen_schedule_principal_error(
            profile,
            rules,
            profile.get("deduction_schedule_snapshot"),
            label=_("The applied legacy deduction schedule"),
        ):
            return None
    if _cutover_binding_error(profile, cut, require_applied=True):
        return None
    expected_parity_hash = _compute_deduction_parity_hash(
        cut.name,
        matched_hash,
        cut.get("reference_shadow_hash") or "",
        2,
    )
    if (profile.get("deduction_parity_hash") or "") != expected_parity_hash:
        return None
    if (cut.get("parity_hash") or "") != expected_parity_hash:
        return None
    return cut


def _is_assisted_deductions(profile) -> bool:
    """True only for a fully activated, verified schedule.

    Mode + a non-empty rule table is not sufficient: a direct save or a normal
    ``activate_commercial_profile`` must never switch calculation to assisted before the
    Finance-verified cutover, two-certificate parity and immutable schedule binding exist.
    """
    return _activated_deduction_cutover(profile) is not None


_OPTIONAL_RULE_NUMERIC_FIELDS = tuple(field for field, _flag in _ipc_deductions.OPTIONAL_RULE_NUMERIC_FIELDS)


def _rule_schedule_payload(profile) -> list[dict]:
    rows = []
    for row in profile.get("deduction_rules") or ():
        plain = row.as_dict() if callable(getattr(row, "as_dict", None)) else dict(row)
        # Currency/Percent columns persist a blank as numeric 0, so presence is carried by
        # the companion ``*_specified`` flag.  Legacy rows keep a non-zero value without the
        # flag; an unflagged zero stays ambiguous and therefore unbounded.  Resolve once here
        # so hashing, snapshots, validation, the engine and cutovers all see the same value.
        for field in _OPTIONAL_RULE_NUMERIC_FIELDS:
            resolved = _ipc_deductions.resolve_optional_numeric(plain, field)
            if resolved is None:
                plain[field] = ""
            elif resolved == ZERO:
                # Keep an explicit zero distinguishable after this payload is hashed or
                # normalized again (a bare Decimal zero would look like a blank legacy row).
                plain[field] = "0"
            else:
                plain[field] = resolved
        rows.append(plain)
    return rows


def _rule_schedule_hashes(rules) -> tuple[str, str]:
    """Return ``(current_v2, legacy_v1)`` schedule fingerprints for a resolved rule set."""
    return _ipc_deductions.accepted_rule_schedule_sha256(rules)


def _matched_rule_schedule_hash(stored_hash, rules) -> str | None:
    """Return the accepted fingerprint a stored hash was issued under, else ``None``."""
    stored = (stored_hash or "").strip()
    if not stored:
        return None
    current, legacy = _rule_schedule_hashes(rules)
    if stored == current:
        return current
    if stored == legacy:
        return legacy
    return None


def _principal_value_string(value) -> str:
    if value in (None, ""):
        return ""
    if isinstance(value, str) and not value.strip():
        return ""
    return dec_str(to_decimal(value))


def _live_principal_map(rules) -> dict[str, str]:
    result = {}
    for rule in rules or ():
        code = str(rule.get("rule_code") or "")
        if not code:
            continue
        resolved = _ipc_deductions.resolve_optional_numeric(rule, "principal_limit")
        result[code] = dec_str(resolved) if resolved is not None else ""
    return result


def _snapshot_principal_rows(snapshot_json) -> dict[str, dict]:
    """Map rule code to its frozen principal/cap settings.

    ``principal_recorded`` is False for snapshots written before principal-limit
    serialization; those rows cannot prove the principal and are handled by a narrow
    signed-cap compatibility check rather than a silent fallback.
    """
    if not snapshot_json:
        return {}
    try:
        rows = json.loads(snapshot_json) if isinstance(snapshot_json, str) else list(snapshot_json)
    except (TypeError, ValueError) as exc:
        raise frappe.ValidationError(_("The frozen deduction schedule snapshot cannot be read.")) from exc
    result = {}
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        code = str(row.get("rule_code") or "")
        if not code:
            continue
        result[code] = {
            "principal_recorded": "principal_limit" in row,
            "principal": _principal_value_string(row.get("principal_limit")),
            "cap_amount": _principal_value_string(row.get("cap_amount")),
        }
    return result


def _frozen_schedule_principal_error(profile, rules, snapshot_json, *, label: str) -> str | None:
    """Fail closed unless the frozen schedule's principal settings match the live rules.

    New snapshots record ``principal_limit`` explicitly.  Historical snapshots written before
    that serializer change have no such key; for those the live principal is accepted only when
    it is absent or exactly equals the frozen (legacy-signed) cap amount.  Any other value is a
    mismatch that must invalidate the legacy schedule rather than silently change recovery.
    """
    live = _live_principal_map(rules)
    frozen = _snapshot_principal_rows(snapshot_json)
    if not frozen:
        offending = sorted(code for code, value in live.items() if value)
        if offending:
            return _(
                "{0} has no frozen schedule snapshot; live principal limits for {1} cannot be verified."
            ).format(label, ", ".join(offending))
        return None
    for code in sorted(set(live) | set(frozen)):
        live_value = live.get(code, "")
        frozen_row = frozen.get(code)
        if frozen_row is None:
            if live_value:
                return _(
                    "{0} does not freeze a schedule row for '{1}' but the live rule sets principal limit {2}."
                ).format(label, code, live_value)
            continue
        if frozen_row["principal_recorded"]:
            if frozen_row["principal"] != live_value:
                return _("{0} freezes principal limit {1} for '{2}' but the live rule resolves {3}.").format(
                    label, frozen_row["principal"] or "none", code, live_value or "none"
                )
            continue
        # Legacy serializer: tie the live principal to the legacy-signed cap.
        if live_value and live_value != frozen_row["cap_amount"]:
            return _(
                "{0} predates principal-limit freezing for '{1}'; the live principal {2} does not "
                "match the signed cap {3}."
            ).format(label, code, live_value, frozen_row["cap_amount"] or "none")
    return None


def _assert_frozen_schedule_principal(profile, rules, snapshot_json, *, label: str) -> None:
    reason = _frozen_schedule_principal_error(profile, rules, snapshot_json, label=label)
    if reason:
        frappe.throw(
            _("Deduction schedule principal verification failed: {0}").format(reason),
            frappe.ValidationError,
        )


def _verified_deduction_cutover(profile):
    """Return (openings_by_rule, cutover_doc) for the fully verified applied cutover."""
    cut = _activated_deduction_cutover(profile)
    if cut is None:
        return {}, None
    return _cutover_openings_map(cut), cut


def _component_cum_map(doc) -> dict[str, Decimal]:
    if not doc:
        return {}
    return {
        str(row.component_type): to_decimal(row.cumulative_current_amount)
        for row in (doc.get("financial_summary") or ())
    }


def _prior_rule_cum(prev_doc, openings: dict[str, Decimal], rules=None) -> dict[str, Decimal]:
    """Prior per-rule cumulative from frozen lines, otherwise the per-rule openings.

    A legacy summary bucket is never copied into every rule that shares it.  Openings are
    per rule and are reconciled to the signed prior summary at cutover verification; a
    multi-rule bucket therefore requires an explicit Finance split.
    """
    if prev_doc and cint(prev_doc.get("is_opening_baseline")) == 0:
        if prev_doc.get("deduction_lines"):
            result = {
                str(line.rule_code): to_decimal(line.approved_cum_amount)
                for line in (prev_doc.get("deduction_lines") or ())
            }
            for rule in rules or ():
                code = str(rule.get("rule_code"))
                if code not in result:
                    if code in (openings or {}):
                        result[code] = to_decimal(openings[code])
                    else:
                        frappe.throw(
                            _(
                                "Rule '{0}' has no frozen prior cumulative in certificate '{1}' "
                                "and no verified opening."
                            ).format(code, prev_doc.get("name")),
                            frappe.ValidationError,
                        )
            return result
        # Legacy manual predecessor: the cutover openings (not the summary bucket) are the
        # authoritative per-rule opening.  A bucket shared by two rules must have been split.
        return dict(openings or {})
    return dict(openings or {})


def _prior_taxable_base(prev_doc, prior_summary_cum: dict[str, Decimal]) -> Decimal:
    if prev_doc:
        snapshot = prev_doc.get("taxable_base_cum_snapshot")
        engine_version = str(prev_doc.get("deduction_engine_version") or "").strip()
        # A real 3B certificate carries the engine version even when its frozen cumulative
        # taxable base is exactly zero, so that zero must be trusted.  Rows without the
        # version predate 3B (including opening baselines that persist a numeric 0 column):
        # trust only a non-zero frozen snapshot and otherwise derive from their summary.
        if engine_version == DEDUCTION_RULE_VERSION:
            return round_currency(to_decimal(snapshot))
        if snapshot not in (None, "") and to_decimal(snapshot) != ZERO:
            return to_decimal(snapshot)
    return round_currency(
        prior_summary_cum.get("Gross Certified Value (Total)", ZERO)
        + prior_summary_cum.get("Stockpiled Materials (Net)", ZERO)
        + prior_summary_cum.get("Materials Price Differences", ZERO)
    )


def _profile_contract_value(profile, boq_headers) -> Decimal:
    total = ZERO
    for hdr in sorted({h for h in (boq_headers or ()) if h}):
        vals = frappe.db.get_value(
            "BOQ Header", hdr, ["total_revised_value", "total_contract_value"], as_dict=True
        )
        if not vals:
            continue
        val = vals.get("total_revised_value")
        if val in (None, "") or to_decimal(val) == ZERO:
            val = vals.get("total_contract_value")
        total = round_currency(total + to_decimal(val))
    return total


def _carry_source_document(carry):
    source_type = (carry.get("source_certificate_type") or "").strip()
    source_name = (carry.get("source_certificate") or "").strip()
    if source_type not in ("IPC Calculation", "IPC Contract Certificate") or not source_name:
        return None
    if not frappe.db.exists(source_type, source_name):
        return None
    return frappe.get_doc(source_type, source_name)


def _carry_binding_error(
    carry, profile, *, period_start=None, exclude_certificate=None, lock_source: bool = False
) -> str | None:
    """Fail closed when a pending carry is not bound to an approved, reviewed source."""
    if (carry.get("commercial_profile") or "") != profile.name:
        return "The carry belongs to another commercial profile."
    if (carry.get("status") or "") != "Pending":
        return "The carry is not Pending."
    source_type = (carry.get("source_certificate_type") or "").strip()
    source_name = (carry.get("source_certificate") or "").strip()
    if lock_source and source_type and source_name and frappe.db.exists(source_type, source_name):
        frappe.db.get_value(source_type, source_name, "name", for_update=True)
    source = _carry_source_document(carry)
    if source is None:
        return "The carry source certificate no longer exists."
    if (source.get("status") or "") not in APPROVED_IPC_STATUSES:
        return "The carry source certificate is not finally approved."
    if not (carry.get("finance_reviewed_by") or "").strip() or not carry.get("finance_reviewed_on"):
        return "The carry has no Finance review."
    source_hash = source.get("approved_snapshot_sha256") or ""
    if (carry.get("source_approved_snapshot_sha256") or "") != source_hash:
        return "The carry source approval hash does not verify."
    if source_hash:
        try:
            if (source.get("doctype") or "") == "IPC Contract Certificate":
                actual_source_hash = _compute_contract_cert_approved_snapshot_hash(source)
            else:
                actual_source_hash = _compute_approved_snapshot_hash(source)
        except Exception:
            return "The carry source approval hash cannot be recomputed."
        if actual_source_hash != source_hash:
            return "The carry source approval hash does not verify against the current source."
    if (carry.get("source_finance_verification_hash") or "") != (
        source.get("finance_verification_hash") or ""
    ):
        return "The carry source Finance verification hash does not verify."
    if (carry.get("source_sequence_no") or 0) and cint(carry.get("source_sequence_no")) != cint(
        source.get("sequence_no")
    ):
        return "The carry source sequence does not match the source certificate."
    if (carry.get("source_period_start") or "") and (source.get("ipc_period_start") or ""):
        if str(carry.get("source_period_start"))[:10] != str(source.get("ipc_period_start"))[:10]:
            return "The carry source period start does not match the source certificate."
    if (carry.get("source_period_end") or "") and (source.get("ipc_period_end") or ""):
        if str(carry.get("source_period_end"))[:10] != str(source.get("ipc_period_end"))[:10]:
            return "The carry source period end does not match the source certificate."
    source_period_end = source.get("ipc_period_end")
    if period_start and source_period_end and getdate(source_period_end) >= getdate(period_start):
        return "The carry source period is not strictly earlier than the target period."
    if exclude_certificate and (source.get("name") or "") == exclude_certificate:
        return "A certificate cannot consume its own carry."
    carry_amount = to_decimal(carry.get("carry_amount"))
    if carry_amount >= ZERO:
        return "A negative-supply carry amount must be negative."
    source_effective = to_decimal(source.get("taxable_base_period_effective_snapshot"))
    if source_effective >= ZERO:
        return "The carry source effective taxable base is not negative."
    if round_currency(carry_amount) != round_currency(source_effective):
        return "The carry amount does not equal the signed source effective taxable residual."
    if round_currency(to_decimal(carry.get("source_effective_taxable_base"))) != round_currency(
        source_effective
    ):
        return "The carry source effective taxable base does not match the source certificate."
    if round_currency(to_decimal(carry.get("source_taxable_base"))) != round_currency(
        to_decimal(source.get("taxable_base_period_snapshot"))
    ):
        return "The carry source taxable base does not match the source certificate."
    source_inclusive = bool(cint(source.get("prices_include_vat_snapshot")))
    if bool(cint(carry.get("prices_include_vat"))) != source_inclusive:
        return "The carry VAT-inclusive treatment does not match its source."
    source_rate = to_decimal(source.get("vat_rate_pct_snapshot"))
    if round_currency(to_decimal(carry.get("vat_rate_pct"))) != round_currency(source_rate):
        return "The carry VAT rate does not match its source."
    source_regime = source.get("vat_regime_snapshot") or ""
    derived_regime = _ipc_deductions.vat_regime_from_rate(
        source.get("vat_rate_pct_snapshot"), source_inclusive
    )
    if (carry.get("tax_regime") or "") not in (source_regime, derived_regime):
        return "The carry tax regime does not match its source."
    # A residual that mixes VAT treatments cannot be represented by a single carry rate.
    raw_segments = source.get("vat_segments_snapshot")
    if raw_segments:
        try:
            segments = json.loads(raw_segments) if isinstance(raw_segments, str) else list(raw_segments)
        except (TypeError, ValueError):
            return "The carry source VAT segments cannot be read; route the carry to Finance."
        treatments = {
            (
                dec_str(to_decimal(seg.get("vat_rate_pct"))),
                1 if cint(seg.get("prices_include_vat")) else 0,
            )
            for seg in segments
            if isinstance(seg, dict)
        }
        if len(treatments) > 1:
            return (
                "The carry source mixes VAT treatments; a single-rate carry is unsupported and "
                "must be routed to Finance."
            )
        if treatments:
            rate, inclusive = next(iter(treatments))
            if to_decimal(rate) != source_rate or bool(inclusive) != source_inclusive:
                return "The carry source VAT segments do not match the effective tax treatment."
    return None


def _pending_negative_supply_carry(profile, boq_header=None, *, period_start=None, exclude_certificate=None):
    """Deterministically select the earliest reviewed, finally approved pending carry.

    A Pending carry that is not yet applicable (its source period is not earlier than the
    target period) is skipped.  Any other binding failure is fatal: silently dropping the
    amount would re-open the negative base without a Finance decision.
    """
    try:
        names = frappe.get_all(
            "IPC Negative Supply Carry",
            filters={"commercial_profile": profile.name, "status": "Pending"},
            pluck="name",
            order_by="source_period_end asc, creation asc",
            ignore_permissions=True,
        )
    except Exception:
        names = []
    errors = []
    not_yet_applicable = "The carry source period is not strictly earlier than the target period."
    for name in names or ():
        carry = frappe.get_doc("IPC Negative Supply Carry", name)
        error = _carry_binding_error(
            carry,
            profile,
            period_start=period_start,
            exclude_certificate=exclude_certificate,
        )
        if error is None:
            return carry
        if error == not_yet_applicable:
            continue
        errors.append(f"{name}: {error}")
    if errors:
        frappe.throw(
            _(
                "A Pending negative supply carry failed its integrity binding and cannot be "
                "silently skipped: {0}"
            ).format("; ".join(errors)),
            frappe.ValidationError,
        )
    return None


def _deduction_line_payload(line: dict) -> dict:
    return {field: line.get(field) for field in DEDUCTION_LINE_FIELDS if field in line}


def _deduction_audit_json(line: dict) -> str:
    payload = {
        "rule_code": line.get("rule_code"),
        "rule_version": line.get("rule_version"),
        "lines": [
            {
                "role": role,
                "amount": line.get(field),
                "signed": dec_str(to_decimal(line.get(field))),
            }
            for role, field in (
                ("System", "system_cum_amount"),
                ("Owner", "owner_cum_amount"),
                ("Approved", "approved_cum_amount"),
            )
        ],
    }
    payload["signed_sha256"] = compute_canonical_sha256(payload)
    return json.dumps(payload, sort_keys=True)


def _profile_vat_segments(profile):
    raw = profile.get("vat_segments_json")
    segments = []
    if raw:
        try:
            segments = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError) as exc:
            frappe.throw(_("Profile VAT segments are not valid JSON."), frappe.ValidationError)
    if not segments:
        return [], ""
    segments = list(segments)
    expected = _ipc_deductions.compute_vat_segments_sha256(segments)
    if (profile.get("vat_segments_hash") or "") != expected:
        frappe.throw(
            _("Profile VAT segments do not match their recorded Finance-approved hash."),
            frappe.ValidationError,
        )
    return segments, expected


def _profile_deduction_exceptions(profile, rules, *, period_start, period_end, schedule_hash):
    raw = profile.get("deduction_exceptions_json")
    if not raw:
        return {}
    try:
        records = json.loads(raw) if isinstance(raw, str) else list(raw)
    except (TypeError, ValueError):
        frappe.throw(_("Profile deduction exceptions are not valid JSON."), frappe.ValidationError)
    expected = compute_canonical_sha256(records)
    if (profile.get("deduction_exceptions_hash") or "") != expected:
        frappe.throw(
            _("Profile deduction exceptions do not match their recorded hash."),
            frappe.ValidationError,
        )
    by_code = {str(rule.get("rule_code")): rule for rule in rules}
    # New exceptions bind the v2 fingerprint; exceptions recorded before the principal was
    # bound keep their legacy fingerprint and remain usable only inside an already verified
    # assisted schedule (their amounts are re-attested by the engine).
    accepted_hashes = {schedule_hash, *_rule_schedule_hashes(rules)}
    result = {}
    for record in records or ():
        if not isinstance(record, dict):
            continue
        code = str(record.get("rule_code") or "")
        if code not in by_code:
            continue
        if str(record.get("period_start") or "") != str(period_start or "")[:10]:
            continue
        if str(record.get("period_end") or "") != str(period_end or "")[:10]:
            continue
        if (record.get("schedule_hash") or "") not in accepted_hashes:
            continue
        result[code] = record
    return result


def _assisted_deduction_context(
    *,
    profile,
    prev_doc,
    base_rows,
    period_start,
    period_end,
    sequence_no,
    cum_work_total,
    period_work_total,
    prior_cum_work_total,
    boq_headers,
    manual_inputs=None,
    overrides=None,
    enforced_exceptions=None,
    precision=2,
    rounding_mode="ROUND_HALF_UP",
    consume_carry=True,
    vat_segments=None,
    document_name=None,
) -> dict:
    """Evaluate the effective-dated schedule and merge it into the canonical 17 rows."""
    rules = _rule_schedule_payload(profile)
    openings, _cutover = _verified_deduction_cutover(profile)
    if _cutover is not None:
        boundary = str(_cutover.get("cutover_date") or "")[:10]
        if boundary and str(period_start or "")[:10] < boundary:
            frappe.throw(
                _("An assisted certificate cannot start before its cutover effective date ({0}).").format(
                    boundary
                ),
                frappe.ValidationError,
            )
    prior_rule_cum = _prior_rule_cum(prev_doc, openings, rules)
    prior_summary_cum = _component_cum_map(prev_doc)
    prior_taxable = _prior_taxable_base(prev_doc, prior_summary_cum)
    contract_value = _profile_contract_value(profile, boq_headers)
    prices_include_vat = bool(cint(profile.get("prices_include_vat")))
    vat_rate_pct = to_decimal(profile.get("vat_rate_pct"))
    withholding = profile.get("vat_withholding_regime") or "None"
    tax_withholding_pct = profile.get("tax_withholding_pct")
    schedule_hash = compute_rule_schedule_sha256_v2(rules)

    recorded_segments, segments_hash = _profile_vat_segments(profile)
    if vat_segments:
        if not recorded_segments:
            frappe.throw(
                _("VAT segments must be recorded and Finance approved on the profile first."),
                frappe.ValidationError,
            )
        if _ipc_deductions.compute_vat_segments_sha256(vat_segments) != segments_hash:
            frappe.throw(
                _("Caller-supplied VAT segments do not match the Finance-approved profile snapshot."),
                frappe.ValidationError,
            )
        vat_segments = recorded_segments
    else:
        vat_segments = recorded_segments

    recorded_exceptions = _profile_deduction_exceptions(
        profile,
        rules,
        period_start=period_start,
        period_end=period_end,
        schedule_hash=schedule_hash,
    )
    if enforced_exceptions:
        frappe.throw(
            _("Policy Enforced exceptions must be recorded on the profile with both attestations."),
            frappe.ValidationError,
        )
    enforced_exceptions = recorded_exceptions

    carry_doc = None
    carry_amount = ZERO
    carry_rate = None
    carry_inclusive = False
    if consume_carry:
        carry_doc = _pending_negative_supply_carry(
            profile,
            boq_headers[0] if boq_headers else None,
            period_start=period_start,
            exclude_certificate=document_name,
        )
        if carry_doc is not None:
            carry_amount = to_decimal(carry_doc.get("carry_amount"))
            carry_rate = to_decimal(carry_doc.get("vat_rate_pct"))
            carry_inclusive = bool(cint(carry_doc.get("prices_include_vat")))

    consumed_occurrences = set()
    for chain_doc in _approved_chain(profile):
        if not chain_doc.get("deduction_lines"):
            continue
        for line in chain_doc.get("deduction_lines") or ():
            if line.get("occurrence_key") and (
                (line.get("occurrence_state") or "") == "New" or cint(line.get("triggered"))
            ):
                consumed_occurrences.add(str(line.get("occurrence_key")))

    try:
        result = evaluate_deduction_schedule(
            rules=rules,
            period_start=period_start,
            period_end=period_end,
            sequence_no=sequence_no,
            contract_value=contract_value,
            cum_work_total=cum_work_total,
            period_work_total=period_work_total,
            prior_cum_work_total=prior_cum_work_total,
            prior_rule_cum=prior_rule_cum,
            opening_rule_cum=openings,
            prior_taxable_base=prior_taxable,
            prices_include_vat=prices_include_vat,
            vat_rate_pct=vat_rate_pct,
            vat_withholding_regime=withholding,
            tax_withholding_pct=tax_withholding_pct,
            supply_carry_amount=carry_amount,
            supply_carry_vat_rate_pct=carry_rate,
            supply_carry_prices_include_vat=carry_inclusive,
            vat_segments=vat_segments,
            manual_inputs=manual_inputs,
            consumed_occurrences=consumed_occurrences,
            overrides=overrides,
            enforced_exceptions=enforced_exceptions,
            precision=precision,
            rounding_mode=rounding_mode,
        )
    except _ipc_deductions.IPCValidationError as exc:
        frappe.throw(
            _("Deduction schedule calculation failed: {0}").format(getattr(exc, "message", str(exc))),
            frappe.ValidationError,
        )
    rows = build_canonical_summary_rows(
        base_rows=base_rows,
        component_period=result["component_period"],
        component_period_system=result["component_period_system"],
        component_period_owner=result["component_period_owner"],
        component_period_approved=result["component_period_approved"],
        prior_cum_by_component=prior_summary_cum,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    prior_net = prior_summary_cum.get("Approved Net Payable", ZERO)
    net_period = result["approved_net_payable"]
    net_cum = round_currency(prior_net + net_period, precision=precision, rounding_mode=rounding_mode)
    for row in rows:
        if row["component_type"] == "Approved Net Payable":
            row["system_calculated_amount"] = dec_str(net_period)
            row["owner_certified_amount"] = dec_str(net_period)
            row["approved_amount"] = dec_str(net_period)
            row["cumulative_previous_amount"] = dec_str(prior_net)
            row["cumulative_current_amount"] = dec_str(net_cum)

    lines = []
    for line in result["lines"]:
        line = _deduction_line_payload(line)
        line["audit_json"] = _deduction_audit_json(line)
        lines.append(line)

    return {
        "rows": rows,
        "lines": lines,
        "result": result,
        "mode": _deduction_calculation_mode(profile),
        "schedule_hash": schedule_hash,
        "schedule_json": schedule_to_snapshot_json(rules),
        "taxable_base_period": result["taxable_base_period"],
        "taxable_base_cum": result["taxable_base_cum"],
        "taxable_base_period_effective": result["taxable_base_period_effective"],
        "tax_withholding_pct": tax_withholding_pct,
        "negative_supply_route": result["negative_supply_route"],
        "negative_supply_carry": carry_doc,
        "pending_carry": result["pending_carry"],
        "carry_amount": carry_amount,
        "vat_segments": vat_segments,
        "vat_segments_hash": segments_hash,
        "engine_version": DEDUCTION_RULE_VERSION,
        "prior_summary_cum": prior_summary_cum,
        "net_period": net_period,
        "net_cum": net_cum,
    }


def _stamp_assisted_deduction_fields(doc, ctx: dict) -> None:
    doc.deduction_engine_version = ctx["engine_version"]
    doc.deduction_calculation_mode_snapshot = ctx["mode"]
    doc.deduction_schedule_hash = ctx["schedule_hash"]
    doc.deduction_schedule_snapshot = ctx["schedule_json"]
    doc.taxable_base_period_snapshot = dec_str(ctx["taxable_base_period"])
    doc.taxable_base_cum_snapshot = dec_str(ctx["taxable_base_cum"])
    if hasattr(doc, "taxable_base_period_effective_snapshot"):
        doc.taxable_base_period_effective_snapshot = dec_str(ctx["taxable_base_period_effective"])
    if hasattr(doc, "vat_segments_snapshot") and ctx.get("vat_segments"):
        doc.vat_segments_snapshot = json.dumps(ctx["vat_segments"], sort_keys=True, default=str)
        doc.vat_segments_hash = ctx.get("vat_segments_hash") or ""
    if ctx.get("tax_withholding_pct") not in (None, ""):
        doc.tax_withholding_pct_snapshot = to_decimal(ctx["tax_withholding_pct"])
    doc.negative_supply_route = ctx["negative_supply_route"] or "None"
    carry_doc = ctx.get("negative_supply_carry")
    doc.negative_supply_carry = carry_doc.name if carry_doc is not None else None
    doc.negative_supply_carry_amount_snapshot = dec_str(
        ctx.get("carry_amount") if carry_doc is not None else ZERO
    )
    pending = (ctx.get("pending_carry") or [None])[0]
    if hasattr(doc, "negative_supply_base_snapshot"):
        doc.negative_supply_base_snapshot = (pending or {}).get("carry_amount") or ""
    if hasattr(doc, "negative_supply_tax_regime_snapshot"):
        doc.negative_supply_tax_regime_snapshot = (pending or {}).get("tax_regime") or ""
    if hasattr(doc, "negative_supply_vat_rate_snapshot"):
        doc.negative_supply_vat_rate_snapshot = (pending or {}).get("vat_rate_pct") or ""
    doc.set("deduction_lines", ctx["lines"])


def _persist_pending_negative_supply_carry(doc, carries, profile_name=None) -> None:
    """Deprecated: carries are created only after final approval in ``_finalize_negative_supply_carry``."""
    return None


def _finalize_negative_supply_carry(doc, actor: str) -> None:
    """Consume any applied carry and create the reviewed residual carry exactly once.

    Called only after Commercial approval.  Draft preparation never creates or consumes a
    carry, so a draft amount cannot inject itself into a later certificate.
    """
    profile_name = doc.get("commercial_profile") or doc.get("lead_commercial_profile")
    if not profile_name:
        return
    profile = frappe.get_doc("Contract Commercial Profile", profile_name)
    carry_name = (doc.get("negative_supply_carry") or "").strip()
    if carry_name:
        # Lock the pending row and re-read it so two concurrent approvals cannot both win.
        frappe.db.get_value("IPC Negative Supply Carry", carry_name, "name", for_update=True)
        carry = frappe.get_doc("IPC Negative Supply Carry", carry_name)
        if (carry.get("source_certificate") or "") == doc.name:
            frappe.throw(_("A certificate cannot consume the carry it created."), frappe.ValidationError)
        if (carry.get("status") or "") == "Consumed":
            if (carry.get("consumed_by_certificate") or "") != doc.name:
                frappe.throw(
                    _("Negative supply carry '{0}' was already consumed by '{1}'.").format(
                        carry_name, carry.get("consumed_by_certificate")
                    ),
                    frappe.ValidationError,
                )
        else:
            error = _carry_binding_error(
                carry,
                profile,
                period_start=doc.get("ipc_period_start"),
                exclude_certificate=doc.name,
                lock_source=True,
            )
            if error:
                frappe.throw(
                    _("Negative supply carry '{0}' cannot be consumed: {1}").format(carry_name, error),
                    frappe.ValidationError,
                )
            applied = to_decimal(doc.get("negative_supply_carry_amount_snapshot"))
            if applied != to_decimal(carry.get("carry_amount")):
                frappe.throw(
                    _("The approved certificate did not apply carry '{0}' exactly once.").format(carry_name),
                    frappe.ValidationError,
                )
            with _negative_carry_transition_context(carry_name):
                carry.status = "Consumed"
                carry.consumed_by_certificate_type = doc.doctype
                carry.consumed_by_certificate = doc.name
                carry.consumed_by_sequence_no = cint(doc.get("sequence_no"))
                carry.consumed_on = str(now_datetime())
                carry.save(ignore_permissions=True)

    effective_base = to_decimal(doc.get("taxable_base_period_effective_snapshot"))
    existing = frappe.get_all(
        "IPC Negative Supply Carry",
        filters={
            "source_certificate_type": doc.doctype,
            "source_certificate": doc.name,
            "status": "Pending",
        },
        pluck="name",
        ignore_permissions=True,
    )
    if effective_base >= ZERO:
        for stale in existing or ():
            with _negative_carry_transition_context(stale):
                old = frappe.get_doc("IPC Negative Supply Carry", stale)
                old.status = "Cancelled"
                old.reason = "Superseded: the approved effective taxable base is not negative."
                old.save(ignore_permissions=True)
        return
    if existing:
        return
    if (
        not (doc.get("finance_verified_by") or "").strip()
        or not (doc.get("finance_verification_hash") or "").strip()
    ):
        frappe.throw(
            _("A negative supply carry requires the source Finance verification."),
            frappe.ValidationError,
        )
    with _negative_carry_transition_context("__new__"):
        carry_doc = frappe.get_doc(
            {
                "doctype": "IPC Negative Supply Carry",
                "source_certificate_type": doc.doctype,
                "source_certificate": doc.name,
                "source_sequence_no": cint(doc.get("sequence_no")),
                "source_period_start": doc.get("ipc_period_start"),
                "source_period_end": doc.get("ipc_period_end"),
                "commercial_profile": profile_name,
                "rule_code": "",
                "carry_amount": dec_str(effective_base),
                "tax_regime": doc.get("negative_supply_tax_regime_snapshot")
                or doc.get("vat_regime_snapshot")
                or "",
                "vat_rate_pct": doc.get("negative_supply_vat_rate_snapshot")
                or doc.get("vat_rate_pct_snapshot")
                or 0,
                "prices_include_vat": cint(doc.get("prices_include_vat_snapshot")),
                "source_taxable_base": dec_str(to_decimal(doc.get("taxable_base_period_snapshot"))),
                "source_effective_taxable_base": dec_str(effective_base),
                "source_approved_snapshot_sha256": doc.get("approved_snapshot_sha256") or "",
                "source_finance_verification_hash": doc.get("finance_verification_hash") or "",
                "status": "Pending",
                "finance_reviewed_by": doc.get("finance_verified_by"),
                "finance_reviewed_on": doc.get("finance_verified_on"),
                "reason": (
                    "Negative effective supply base retained after a Finance-reviewed reversal; "
                    "negative invoicing disabled (D-03)."
                ),
            }
        )
        carry_doc.insert(ignore_permissions=True)
    return carry_doc


def _consume_negative_supply_carry(doc, actor: str) -> None:
    """Backward-compatible entry point: finalize consumption and the residual carry."""
    _finalize_negative_supply_carry(doc, actor)


def _stamp_deduction_audit_actors(
    doc, *, owner_actor: str | None = None, approved_actor: str | None = None
) -> None:
    """Add the authenticated Owner/Commercial actors to each rule's signed audit JSON."""
    for line in doc.get("deduction_lines") or ():
        payload = json.loads(line.get("audit_json") or "{}")
        for entry in payload.get("lines") or ():
            if entry.get("role") == "Owner" and owner_actor:
                entry["actor"] = owner_actor
                entry["occurred_on"] = str(now_datetime())
            if entry.get("role") == "Approved" and approved_actor:
                entry["actor"] = approved_actor
                entry["occurred_on"] = str(now_datetime())
        payload["signed_sha256"] = compute_canonical_sha256(
            {k: v for k, v in payload.items() if k != "signed_sha256"}
        )
        line.audit_json = json.dumps(payload, sort_keys=True)


def _assert_assisted_schedule_binding(doc, profile) -> None:
    """Reject an old draft prepared under a stale schedule or before the cutover boundary."""
    mode = (doc.get("deduction_calculation_mode_snapshot") or "").strip()
    if mode not in ("Policy Assisted", "Policy Enforced"):
        return
    cut = _activated_deduction_cutover(profile)
    if cut is None:
        frappe.throw(
            _("The assisted deduction schedule is not activated for this profile."),
            frappe.ValidationError,
        )
    rules = _rule_schedule_payload(profile)
    current_hash, legacy_hash = _rule_schedule_hashes(rules)
    matched_hash = _matched_rule_schedule_hash(doc.get("deduction_schedule_hash"), rules)
    if matched_hash is None:
        frappe.throw(
            _("This draft was prepared under a different deduction schedule; re-prepare it before approval."),
            frappe.ValidationError,
        )
    if matched_hash == legacy_hash and legacy_hash != current_hash:
        # Legacy certificate: its fingerprint omits the principal, so re-verify the frozen
        # snapshot principal against the live effective rules before allowing approval.
        _assert_frozen_schedule_principal(
            profile,
            rules,
            doc.get("deduction_schedule_snapshot"),
            label=_("This legacy deduction certificate"),
        )
    period_start = getattr(doc, "ipc_period_start", None) or doc.get("ipc_period_start")
    cutover_date = str(cut.get("cutover_date") or "")[:10]
    if period_start and cutover_date and str(period_start)[:10] < cutover_date:
        frappe.throw(
            _("An assisted certificate cannot start before the cutover effective date ({0}).").format(
                cutover_date
            ),
            frappe.ValidationError,
        )


def validate_assisted_deduction_lines(doc) -> None:
    """Prove each canonical component equals its single-writer rule lines (approval guard)."""
    if not doc.get("deduction_lines"):
        mode = (doc.get("deduction_calculation_mode_snapshot") or "").strip()
        if mode in ("Policy Assisted", "Policy Enforced"):
            frappe.throw(
                _("Assisted deduction certificate is missing its frozen deduction lines."),
                frappe.ValidationError,
            )
        return
    by_bucket: dict[str, Decimal] = {}
    for line in doc.get("deduction_lines") or ():
        bucket = (line.get("summary_bucket") or "").strip()
        by_bucket[bucket] = round_currency(
            by_bucket.get(bucket, ZERO) + to_decimal(line.get("period_approved_amount"))
        )
    summary = {
        str(row.component_type): to_decimal(row.approved_amount)
        for row in (doc.get("financial_summary") or ())
    }
    for bucket, amount in by_bucket.items():
        if amount < ZERO and bucket in _ipc_deductions.NON_NEGATIVE_DEDUCTION_COMPONENTS:
            # A negative delta is retained signed and routed to Finance; it must not reduce the bucket.
            continue
        if summary.get(bucket, ZERO) != amount:
            frappe.throw(
                _("Deduction line for '{0}' ({1}) diverges from the approved summary ({2}).").format(
                    bucket, dec_str(amount), dec_str(summary.get(bucket, ZERO))
                ),
                frappe.ValidationError,
            )


def _approved_chain(profile):
    """Return approved certificates for the profile's contract in sequence order."""
    if not frappe.db.exists("Contract Commercial Profile", profile.name):
        return []
    if frappe.db.exists("IPC Contract Certificate", {"lead_commercial_profile": profile.name}):
        names = frappe.get_all(
            "IPC Contract Certificate",
            filters={
                "lead_commercial_profile": profile.name,
                "status": ["in", ["Commercial Approved", "Opening Locked"]],
            },
            pluck="name",
            order_by="sequence_no asc",
            ignore_permissions=True,
        )
        return [frappe.get_doc("IPC Contract Certificate", n) for n in names]
    names = frappe.get_all(
        "IPC Calculation",
        filters={
            "boq_header": profile.boq_header,
            "status": ["in", ["Commercial Approved", "Opening Locked"]],
        },
        pluck="name",
        order_by="sequence_no asc",
        ignore_permissions=True,
    )
    return [frappe.get_doc("IPC Calculation", n) for n in names]


def _shadow_required_components() -> list[str]:
    return [
        comp
        for comp, _direction in FINANCIAL_COMPONENT_SPECS
        if comp not in SYSTEM_COMPUTED_SUMMARY_COMPONENTS and comp != "Approved Net Payable"
    ]


def _normalize_reference_shadow(profile, reference_shadow):
    """Validate an explicit Finance reference shadow for two consecutive periods.

    The shadow is the independently sourced benchmark Finance signs.  It must be bound to the
    exact profile/contract scope, carry both periods explicitly (including every canonical row
    and an explicit zero where the value is zero), use consecutive sequences and calendar
    periods, and carry the tax/contract inputs the replay depends on.  Anything less is rejected
    before any parity comparison can pass.
    """
    if not reference_shadow:
        return []
    entries = list(reference_shadow)
    if len(entries) != 2:
        raise frappe.ValidationError(
            _("The parity reference shadow must contain exactly two consecutive periods.")
        )
    rules = _rule_schedule_payload(profile)
    expected_codes = [str(rule.get("rule_code")) for rule in rules]
    current_hash, legacy_hash = _rule_schedule_hashes(rules)
    # New shadows bind the v2 fingerprint.  A frozen shadow issued under the legacy profile
    # fingerprint stays valid only while that profile is still bound to the legacy hash.
    accepted_schedule_hashes = {current_hash}
    if _matched_rule_schedule_hash(profile.get("deduction_schedule_hash"), rules) == legacy_hash:
        accepted_schedule_hashes.add(legacy_hash)
    required_components = _shadow_required_components()
    normalized = []
    seen_certs = set()
    seen_periods = set()
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise frappe.ValidationError(_("Reference shadow entry {0} must be an object.").format(idx + 1))
        cert = str(entry.get("certificate") or "").strip()
        if cert and cert in seen_certs:
            raise frappe.ValidationError(_("Reference shadow repeats certificate '{0}'.").format(cert))
        seen_certs.add(cert or f"__shadow_{idx + 1}")
        for field, expected in (
            ("commercial_profile", profile.name),
            ("contract_reference", profile.get("contract_reference") or ""),
            ("boq_header", profile.get("boq_header") or ""),
        ):
            supplied = str(entry.get(field) or "").strip()
            if supplied and supplied != str(expected or ""):
                raise frappe.ValidationError(
                    _("Reference shadow entry {0} is outside this profile/contract scope.").format(idx + 1)
                )
        p_start = str(entry.get("period_start") or "").strip()
        p_end = str(entry.get("period_end") or "").strip()
        if not p_start or not p_end or p_end < p_start:
            raise frappe.ValidationError(
                _("Reference shadow entry {0} requires ordered period dates.").format(idx + 1)
            )
        period_key = (p_start, p_end)
        if period_key in seen_periods:
            raise frappe.ValidationError(
                _("Reference shadow entry {0} duplicates the same period.").format(idx + 1)
            )
        seen_periods.add(period_key)
        sequence_no = cint(entry.get("sequence_no"))
        if sequence_no < 1:
            raise frappe.ValidationError(
                _("Reference shadow entry {0} requires a positive sequence number.").format(idx + 1)
            )
        if entry.get("schedule_hash") and str(entry.get("schedule_hash")) not in accepted_schedule_hashes:
            raise frappe.ValidationError(
                _("Reference shadow entry {0} was built from a different rule schedule.").format(idx + 1)
            )
        manual = entry.get("manual_inputs") or {}
        if not isinstance(manual, dict):
            raise frappe.ValidationError(
                _("Reference shadow entry {0} manual_inputs must be an object.").format(idx + 1)
            )
        prior_rule_cum = entry.get("prior_rule_cum")
        if not isinstance(prior_rule_cum, dict):
            raise frappe.ValidationError(
                _("Reference shadow entry {0} requires explicit prior_rule_cum values.").format(idx + 1)
            )
        missing_prior = [code for code in expected_codes if code not in prior_rule_cum]
        if missing_prior:
            raise frappe.ValidationError(
                _("Reference shadow entry {0} prior_rule_cum is missing: {1}.").format(
                    idx + 1, sorted(missing_prior)
                )
            )
        components = entry.get("component_period")
        if not cert:
            if not isinstance(components, dict):
                raise frappe.ValidationError(
                    _("Reference shadow entry {0} component_period must be an object.").format(idx + 1)
                )
            unknown = set(components) - {comp for comp, _ in FINANCIAL_COMPONENT_SPECS}
            if unknown:
                raise frappe.ValidationError(
                    _("Reference shadow entry {0} has unknown components: {1}.").format(
                        idx + 1, sorted(unknown)
                    )
                )
            missing_components = [comp for comp in required_components if comp not in components]
            if missing_components:
                raise frappe.ValidationError(
                    _(
                        "Reference shadow entry {0} must include every canonical row explicitly, "
                        "including zeroes; missing: {1}."
                    ).format(idx + 1, sorted(missing_components))
                )
            for field in (
                "net_payable",
                "taxable_base_period",
                "contract_value",
                "cum_work_total",
                "period_work_total",
                "prior_cum_work_total",
                "prior_taxable_base",
            ):
                if entry.get(field) in (None, ""):
                    raise frappe.ValidationError(
                        _("Reference shadow entry {0} requires an explicit {1}.").format(idx + 1, field)
                    )
            if entry.get("vat_rate_pct") in (None, ""):
                raise frappe.ValidationError(
                    _("Reference shadow entry {0} requires an explicit vat_rate_pct.").format(idx + 1)
                )
            if "prices_include_vat" not in entry:
                raise frappe.ValidationError(
                    _("Reference shadow entry {0} requires an explicit prices_include_vat.").format(idx + 1)
                )
            # A new-profile shadow must use the current Finance-approved tax/contract inputs;
            # a changed rate, inclusive flag, withholding or contract value is not a benchmark.
            if cint(entry.get("prices_include_vat")) != cint(profile.get("prices_include_vat")):
                raise frappe.ValidationError(
                    _("Reference shadow entry {0} changes the VAT-inclusive treatment.").format(idx + 1)
                )
            if to_decimal(entry.get("vat_rate_pct")) != to_decimal(profile.get("vat_rate_pct")):
                raise frappe.ValidationError(
                    _("Reference shadow entry {0} changes the approved VAT rate.").format(idx + 1)
                )
            if (entry.get("vat_withholding_regime") or "None") != (
                profile.get("vat_withholding_regime") or "None"
            ):
                raise frappe.ValidationError(
                    _("Reference shadow entry {0} changes the VAT withholding regime.").format(idx + 1)
                )
            if entry.get("tax_withholding_pct") not in (None, "") and to_decimal(
                entry.get("tax_withholding_pct")
            ) != to_decimal(profile.get("tax_withholding_pct")):
                raise frappe.ValidationError(
                    _("Reference shadow entry {0} changes the tax withholding rate.").format(idx + 1)
                )
            profile_contract_value = _profile_contract_value(profile, [profile.boq_header])
            if (
                profile_contract_value > ZERO
                and to_decimal(entry.get("contract_value")) != profile_contract_value
            ):
                raise frappe.ValidationError(
                    _("Reference shadow entry {0} changes the contract value.").format(idx + 1)
                )
        else:
            if not (entry.get("approved_snapshot_sha256") or "").strip():
                raise frappe.ValidationError(
                    _("Reference shadow entry {0} certifies '{1}' without its approved hash.").format(
                        idx + 1, cert
                    )
                )
            if components is not None and not isinstance(components, dict):
                raise frappe.ValidationError(
                    _("Reference shadow entry {0} component_period must be an object.").format(idx + 1)
                )
        normalized.append(
            {
                **entry,
                "certificate": cert,
                "commercial_profile": profile.name,
                "contract_reference": profile.get("contract_reference") or "",
                "boq_header": profile.get("boq_header") or "",
                "period_start": p_start,
                "period_end": p_end,
                "sequence_no": sequence_no,
                "manual_inputs": manual,
                "prior_rule_cum": {str(k): prior_rule_cum[k] for k in prior_rule_cum},
            }
        )
    normalized.sort(key=lambda row: (row["period_end"], row["sequence_no"]))
    previous = None
    for entry in normalized:
        if previous is not None:
            if entry["sequence_no"] != previous["sequence_no"] + 1:
                raise frappe.ValidationError(
                    _("Reference shadow periods must use consecutive sequence numbers.")
                )
            if getdate(entry["period_start"]) != getdate(previous["period_end"]) + timedelta(days=1):
                raise frappe.ValidationError(
                    _("Reference shadow periods must be consecutive with no gap or overlap.")
                )
        previous = entry
    return normalized


def _reference_shadow_hash(entries) -> str:
    return compute_canonical_sha256(
        [
            {
                **entry,
                "prior_rule_cum": {
                    key: dec_str(to_decimal(value))
                    for key, value in (entry.get("prior_rule_cum") or {}).items()
                },
                "component_period": {
                    key: dec_str(to_decimal(value))
                    for key, value in (entry.get("component_period") or {}).items()
                },
            }
            for entry in entries or ()
        ]
    )


def _compare_parity_period(
    result, *, expected_period, expected_net, expected_taxable, precision, rounding_mode
):
    mismatches = []
    for comp, _direction in FINANCIAL_COMPONENT_SPECS:
        if comp in SYSTEM_COMPUTED_SUMMARY_COMPONENTS or comp == "Approved Net Payable":
            continue
        expected = round_currency(
            (expected_period or {}).get(comp, ZERO),
            precision=precision,
            rounding_mode=rounding_mode,
        )
        assisted = round_currency(
            result["component_period_approved"].get(comp, ZERO),
            precision=precision,
            rounding_mode=rounding_mode,
        )
        if expected != assisted:
            mismatches.append(
                {
                    "component": comp,
                    "expected": dec_str(expected),
                    "assisted": dec_str(assisted),
                    "difference": dec_str(
                        round_currency(assisted - expected, precision=precision, rounding_mode=rounding_mode)
                    ),
                }
            )
    approved_net = round_currency(
        result["approved_net_payable"], precision=precision, rounding_mode=rounding_mode
    )
    expected_net = round_currency(expected_net, precision=precision, rounding_mode=rounding_mode)
    if approved_net != expected_net:
        mismatches.append(
            {
                "component": "Approved Net Payable",
                "expected": dec_str(expected_net),
                "assisted": dec_str(approved_net),
                "difference": dec_str(
                    round_currency(
                        approved_net - expected_net, precision=precision, rounding_mode=rounding_mode
                    )
                ),
            }
        )
    if expected_taxable is not None:
        expected_tax = round_currency(expected_taxable, precision=precision, rounding_mode=rounding_mode)
        assisted_tax = round_currency(
            result["taxable_base_period"], precision=precision, rounding_mode=rounding_mode
        )
        if expected_tax != assisted_tax:
            mismatches.append(
                {
                    "component": "Taxable Base (period)",
                    "expected": dec_str(expected_tax),
                    "assisted": dec_str(assisted_tax),
                    "difference": dec_str(
                        round_currency(
                            assisted_tax - expected_tax, precision=precision, rounding_mode=rounding_mode
                        )
                    ),
                }
            )
    return mismatches


def _replay_certificate_assisted(
    doc,
    prev_doc,
    profile,
    openings,
    rules,
    precision,
    rounding_mode,
    *,
    reference_entry,
):
    """Recompute one historical certificate in assisted mode and compare every row."""
    if not reference_entry:
        return {
            "mismatches": [
                {
                    "component": "__reference_shadow__",
                    "expected": "",
                    "assisted": "",
                    "difference": "",
                    "reason": "An explicit reference shadow entry is required to replay a legacy certificate.",
                }
            ],
            "result": None,
        }
    if (reference_entry.get("approved_snapshot_sha256") or "") != (doc.get("approved_snapshot_sha256") or ""):
        return {
            "mismatches": [
                {
                    "component": "__approved_hash__",
                    "expected": reference_entry.get("approved_snapshot_sha256") or "",
                    "assisted": doc.get("approved_snapshot_sha256") or "",
                    "difference": "",
                    "reason": "The reference shadow does not bind the certificate's approved hash.",
                }
            ],
            "result": None,
        }
    summary_period = {
        str(row.component_type): to_decimal(row.approved_amount)
        for row in (doc.get("financial_summary") or ())
    }
    prior_summary_cum = _component_cum_map(prev_doc)
    prior_rule_cum = _prior_rule_cum(prev_doc, openings, rules)
    for key, value in (reference_entry.get("prior_rule_cum") or {}).items():
        prior_rule_cum[str(key)] = value
    prior_work = to_decimal(prev_doc.get("cumulative_net_certified_work")) if prev_doc else ZERO
    cum_work = to_decimal(doc.get("cumulative_net_certified_work"))
    result = evaluate_deduction_schedule(
        rules=rules,
        period_start=str(doc.get("ipc_period_start")),
        period_end=str(doc.get("ipc_period_end")),
        sequence_no=cint(doc.get("sequence_no")),
        contract_value=_profile_contract_value(
            profile,
            [m.boq_header for m in (doc.get("members") or ())]
            if doc.get("members")
            else [doc.get("boq_header")],
        ),
        cum_work_total=cum_work,
        period_work_total=round_currency(cum_work - prior_work),
        prior_cum_work_total=prior_work,
        prior_rule_cum=prior_rule_cum,
        opening_rule_cum=openings,
        prior_taxable_base=_prior_taxable_base(prev_doc, prior_summary_cum),
        prices_include_vat=bool(cint(doc.get("prices_include_vat_snapshot"))),
        vat_rate_pct=to_decimal(doc.get("vat_rate_pct_snapshot")),
        vat_withholding_regime=doc.get("vat_withholding_regime_snapshot") or "None",
        tax_withholding_pct=profile.get("tax_withholding_pct"),
        manual_inputs=reference_entry.get("manual_inputs") or {},
        precision=precision,
        rounding_mode=rounding_mode,
    )
    expected_taxable = round_currency(
        summary_period.get("Gross Certified Value (Total)", ZERO)
        + summary_period.get("Stockpiled Materials (Net)", ZERO)
        + summary_period.get("Materials Price Differences", ZERO)
        + (invoice_base_tax_adjustment_amount(doc) or ZERO),
        precision=precision,
        rounding_mode=rounding_mode,
    )
    mismatches = _compare_parity_period(
        result,
        expected_period=summary_period,
        expected_net=doc.get("approved_net_payable"),
        expected_taxable=expected_taxable,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    return {"mismatches": mismatches, "result": result}


def _replay_reference_shadow_entry(profile, openings, rules, entry, precision, rounding_mode):
    manual_inputs = entry.get("manual_inputs") or {}
    prior_rule_cum = dict(openings or {})
    for key, value in (entry.get("prior_rule_cum") or {}).items():
        prior_rule_cum[str(key)] = value
    result = evaluate_deduction_schedule(
        rules=rules,
        period_start=entry.get("period_start"),
        period_end=entry.get("period_end"),
        sequence_no=cint(entry.get("sequence_no")),
        contract_value=to_decimal(entry.get("contract_value"))
        if entry.get("contract_value") not in (None, "")
        else _profile_contract_value(profile, [profile.boq_header]),
        cum_work_total=entry.get("cum_work_total"),
        period_work_total=entry.get("period_work_total"),
        prior_cum_work_total=entry.get("prior_cum_work_total"),
        prior_rule_cum=prior_rule_cum,
        opening_rule_cum=openings,
        prior_taxable_base=entry.get("prior_taxable_base"),
        prices_include_vat=bool(cint(entry.get("prices_include_vat", profile.get("prices_include_vat")))),
        vat_rate_pct=entry.get("vat_rate_pct", profile.get("vat_rate_pct")),
        vat_withholding_regime=entry.get("vat_withholding_regime")
        or profile.get("vat_withholding_regime")
        or "None",
        tax_withholding_pct=(
            entry.get("tax_withholding_pct")
            if entry.get("tax_withholding_pct") not in (None, "")
            else profile.get("tax_withholding_pct")
        ),
        manual_inputs=manual_inputs,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    mismatches = _compare_parity_period(
        result,
        expected_period=entry.get("component_period") or {},
        expected_net=entry.get("net_payable"),
        expected_taxable=entry.get("taxable_base_period")
        if entry.get("taxable_base_period") not in (None, "")
        else None,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    return {"mismatches": mismatches, "result": result}


def _shadow_entry_end_state(
    profile,
    openings,
    rules,
    entry,
    prev_doc,
    precision,
    rounding_mode,
):
    """Return (per-rule cumulative map, cumulative work, cumulative taxable) after an entry."""
    cert = (entry.get("certificate") or "").strip()
    if cert:
        doc = frappe.get_doc("IPC Calculation", cert) if frappe.db.exists("IPC Calculation", cert) else None
        if doc is None and frappe.db.exists("IPC Contract Certificate", cert):
            doc = frappe.get_doc("IPC Contract Certificate", cert)
        if doc is None:
            return None
        if doc.get("deduction_lines"):
            rule_cum = {
                str(line.rule_code): to_decimal(line.approved_cum_amount)
                for line in (doc.get("deduction_lines") or ())
            }
        else:
            replay = _replay_certificate_assisted(
                doc,
                prev_doc,
                profile,
                openings,
                rules,
                precision,
                rounding_mode,
                reference_entry=entry,
            )
            if replay.get("result") is None:
                return None
            rule_cum = {
                str(line["rule_code"]): to_decimal(line["approved_cum_amount"])
                for line in replay["result"]["lines"]
            }
        taxable = _prior_taxable_base(doc, _component_cum_map(doc))
        work = to_decimal(doc.get("cumulative_net_certified_work"))
        return rule_cum, work, taxable
    replay = _replay_reference_shadow_entry(profile, openings, rules, entry, precision, rounding_mode)
    if replay.get("result") is None:
        return None
    rule_cum = {
        str(line["rule_code"]): to_decimal(line["approved_cum_amount"]) for line in replay["result"]["lines"]
    }
    taxable = round_currency(
        to_decimal(entry.get("prior_taxable_base")) + to_decimal(replay["result"]["taxable_base_period"]),
        precision=precision,
        rounding_mode=rounding_mode,
    )
    return rule_cum, to_decimal(entry.get("cum_work_total")), taxable


def _shadow_history_mismatches(profile, openings, shadow, rules, precision, rounding_mode):
    """Reject a shadow whose carry-forward or opening history does not reconcile exactly."""
    if len(shadow) != 2:
        return [
            {
                "component": "__shadow_history__",
                "expected": "2",
                "assisted": str(len(shadow)),
                "difference": "",
                "reason": "Exactly two consecutive reference periods are required.",
            }
        ]
    mismatches = []
    first, second = shadow
    expected_openings = {str(k): to_decimal(v) for k, v in (openings or {}).items()}
    first_prior = {str(k): to_decimal(v) for k, v in (first.get("prior_rule_cum") or {}).items()}
    first_is_certificate = bool((first.get("certificate") or "").strip())
    if not first_is_certificate:
        for code in [str(rule.get("rule_code")) for rule in rules]:
            if round_currency(first_prior.get(code, ZERO)) != round_currency(
                expected_openings.get(code, ZERO)
            ):
                mismatches.append(
                    {
                        "component": f"__opening_history__:{code}",
                        "expected": dec_str(round_currency(expected_openings.get(code, ZERO))),
                        "assisted": dec_str(round_currency(first_prior.get(code, ZERO))),
                        "difference": "",
                        "reason": "The first reference period does not start from the verified openings.",
                    }
                )
    chain = _approved_chain(profile)
    chain_index = {doc.name: idx for idx, doc in enumerate(chain)}
    prev_doc = None
    first_cert = (first.get("certificate") or "").strip()
    if first_cert and first_cert in chain_index:
        idx = chain_index[first_cert]
        prev_doc = chain[idx - 1] if idx > 0 else None
    end_state = _shadow_entry_end_state(profile, openings, rules, first, prev_doc, precision, rounding_mode)
    if end_state is None:
        mismatches.append(
            {
                "component": "__shadow_history__",
                "expected": "",
                "assisted": "",
                "difference": "",
                "reason": "The first reference period could not be replayed.",
            }
        )
        return mismatches
    rule_cum, work, taxable = end_state
    second_prior = {str(k): to_decimal(v) for k, v in (second.get("prior_rule_cum") or {}).items()}
    for code, value in rule_cum.items():
        if round_currency(second_prior.get(code, ZERO)) != round_currency(value):
            mismatches.append(
                {
                    "component": f"__carry_forward__:{code}",
                    "expected": dec_str(round_currency(value)),
                    "assisted": dec_str(round_currency(second_prior.get(code, ZERO))),
                    "difference": "",
                    "reason": "The second reference period does not carry the first period forward.",
                }
            )
    second_is_certificate = bool((second.get("certificate") or "").strip())
    if not second_is_certificate:
        if round_currency(to_decimal(second.get("prior_cum_work_total"))) != round_currency(work):
            mismatches.append(
                {
                    "component": "__carry_forward_work__",
                    "expected": dec_str(round_currency(work)),
                    "assisted": dec_str(round_currency(to_decimal(second.get("prior_cum_work_total")))),
                    "difference": "",
                    "reason": "The second reference period prior work does not match the first period.",
                }
            )
        if round_currency(to_decimal(second.get("prior_taxable_base"))) != round_currency(taxable):
            mismatches.append(
                {
                    "component": "__carry_forward_taxable__",
                    "expected": dec_str(round_currency(taxable)),
                    "assisted": dec_str(round_currency(to_decimal(second.get("prior_taxable_base")))),
                    "difference": "",
                    "reason": "The second reference period prior taxable base does not carry forward.",
                }
            )
    return mismatches


def run_deduction_cutover_parity(
    profile,
    openings,
    *,
    required_certificates: int = 2,
    reference_shadow=None,
):
    """Replay **two** independent periods and require a 0.00 difference on every row.

    Real approved certificates are replayed only with an explicit reference shadow that
    binds each certificate's approved hash and manual inputs.  A profile without two
    approved regular certificates must supply an explicit validated reference shadow; a
    zero-certificate activation never passes on the strength of schema validation alone.
    """
    rules = validate_deduction_schedule(
        _rule_schedule_payload(profile),
        contract_value=_profile_contract_value(profile, [profile.boq_header]),
        currency=profile.get("currency") or "",
        precision=cint(profile.get("rounding_precision") or 2),
        rounding_mode=profile.get("rounding_mode") or "ROUND_HALF_UP",
    )
    precision = cint(profile.get("rounding_precision") or 2)
    rounding_mode = profile.get("rounding_mode") or "ROUND_HALF_UP"
    shadow = _normalize_reference_shadow(profile, reference_shadow)
    shadow_by_cert = {entry["certificate"]: entry for entry in shadow if entry.get("certificate")}
    chain = _approved_chain(profile)
    regular = [doc for doc in chain if cint(doc.get("is_opening_baseline")) == 0]
    to_check = regular[-required_certificates:] if regular else []
    mismatches = []
    if shadow:
        mismatches.extend(
            _shadow_history_mismatches(profile, openings, shadow, rules, precision, rounding_mode)
        )
        # A certificate entry must reference an approved certificate in this chain, and any
        # checked certificate must have its approved hash bound by the shadow.
        chain_names = {doc.name for doc in chain}
        for entry in shadow:
            cert = (entry.get("certificate") or "").strip()
            if cert and cert not in chain_names:
                mismatches.append(
                    {
                        "component": "__reference_shadow__",
                        "expected": "approved chain certificate",
                        "assisted": cert,
                        "difference": "",
                        "reason": "The reference shadow binds a certificate outside this approved chain.",
                        "certificate": cert,
                    }
                )
    checked = 0
    chain_index = {doc.name: idx for idx, doc in enumerate(chain)}
    for doc in to_check:
        idx = chain_index[doc.name]
        prev_doc = chain[idx - 1] if idx > 0 else None
        replay = _replay_certificate_assisted(
            doc,
            prev_doc,
            profile,
            openings,
            rules,
            precision,
            rounding_mode,
            reference_entry=shadow_by_cert.get(doc.name),
        )
        checked += 1
        for item in replay["mismatches"]:
            mismatches.append({**item, "certificate": doc.name})
    # Fill any remaining checks from explicit, unbound reference-shadow periods.
    if checked < required_certificates:
        synthetic = [entry for entry in shadow if not entry.get("certificate")]
        needed = required_certificates - checked
        if len(synthetic) < needed:
            mismatches.append(
                {
                    "component": "__reference_shadow__",
                    "expected": str(required_certificates),
                    "assisted": str(checked + len(synthetic)),
                    "difference": "",
                    "reason": (
                        "Two independently replayed periods are required; provide approved "
                        "history or an explicit validated reference shadow."
                    ),
                    "certificate": "",
                }
            )
        for entry in synthetic[:needed]:
            replay = _replay_reference_shadow_entry(profile, openings, rules, entry, precision, rounding_mode)
            checked += 1
            for item in replay["mismatches"]:
                mismatches.append(
                    {**item, "certificate": entry.get("certificate") or entry.get("period_end") or "shadow"}
                )
    return {
        "passed": bool(checked >= required_certificates and not mismatches),
        "checked": checked,
        "mismatches": mismatches,
        "reference_shadow_hash": _reference_shadow_hash(shadow) if shadow else "",
    }


def _openings_from_legacy(profile, last_doc):
    """Derive per-rule openings from a locked approved legacy summary (manual fallback)."""
    rules = _rule_schedule_payload(profile)
    summary_cum = _component_cum_map(last_doc)
    openings = []
    bucket_counts = {}
    for rule in rules:
        bucket_counts[rule.get("summary_bucket")] = bucket_counts.get(rule.get("summary_bucket"), 0) + 1
    for rule in rules:
        bucket = rule.get("summary_bucket")
        amount = summary_cum.get(bucket, ZERO) if bucket_counts.get(bucket) == 1 else ZERO
        openings.append(
            {
                "rule_code": rule.get("rule_code"),
                "deduction_type": rule.get("deduction_type"),
                "summary_bucket": bucket,
                "opening_cum_amount": dec_str(amount),
                "source": "Legacy Summary",
                "legacy_amount": dec_str(amount),
                "note": ""
                if bucket_counts.get(bucket) == 1
                else "Multiple rules share this bucket; manual split required.",
            }
        )
    return openings


def _cutover_source_document(profile, cutover_date):
    """Latest approved certificate whose period ends on/before the cutover date."""
    chain = _approved_chain(profile)
    eligible = [
        doc
        for doc in chain
        if cint(doc.get("is_opening_baseline")) == 1
        or not doc.get("ipc_period_end")
        or str(doc.get("ipc_period_end")) <= str(cutover_date)[:10]
    ]
    return eligible[-1] if eligible else None


def _verify_openings_against_source(profile, cut, rows):
    """Compare the per-bucket opening split with the actual signed prior summary."""
    rules = {str(rule.get("rule_code")): rule for rule in _rule_schedule_payload(profile)}
    source = _cutover_source_document(profile, cut.get("cutover_date"))
    bucket_totals: dict[str, Decimal] = {}
    seen_codes = set()
    for row in rows or ():
        code = str(row.get("rule_code") or "")
        if not code:
            raise frappe.ValidationError(_("Every opening row requires a rule_code."))
        if code in seen_codes:
            raise frappe.ValidationError(_("Duplicate opening row for rule '{0}'.").format(code))
        seen_codes.add(code)
        if code not in rules:
            raise frappe.ValidationError(_("Opening rule '{0}' is not in the current schedule.").format(code))
        rule = rules[code]
        bucket = row.get("summary_bucket") or rule.get("summary_bucket")
        if bucket != rule.get("summary_bucket"):
            raise frappe.ValidationError(
                _("Opening rule '{0}' summary bucket does not match the schedule.").format(code)
            )
        amount = to_decimal(row.get("opening_cum_amount"))
        bucket_totals[bucket] = round_currency(bucket_totals.get(bucket, ZERO) + amount)
    missing = set(rules) - seen_codes
    if missing:
        raise frappe.ValidationError(_("Cutover openings are missing rules: {0}.").format(sorted(missing)))
    if len(rows or ()) != len(rules):
        raise frappe.ValidationError(_("Cutover openings must contain exactly one row per schedule rule."))
    if not source:
        if (cut.get("source_mode") or "") != "Manual":
            raise frappe.ValidationError(
                _("A profile without an approved predecessor at the cutover date requires a Manual opening.")
            )
        return None
    summary_cum = _component_cum_map(source)
    expected_by_bucket = dict(summary_cum)
    if cint(source.get("is_opening_baseline")) == 1:
        # An opening baseline freezes work/stock/price; governed policy balances supply the
        # booked fund openings that the baseline summary may not repeat.
        if profile.get("advance_recovery_policy_reference"):
            adv = frappe.db.get_value(
                "Advance Recovery Policy",
                profile.get("advance_recovery_policy_reference"),
                ["opening_recovered_amount", "original_advance_amount", "remaining_advance_balance"],
                as_dict=True,
            )
            if adv:
                expected_by_bucket["Advance Recovery"] = to_decimal(adv.get("opening_recovered_amount"))
        for bucket, ref in (
            ("Initial Retention", profile.get("initial_retention_policy_reference")),
            ("Final Retention", profile.get("final_retention_policy_reference")),
        ):
            if not ref:
                continue
            ret = frappe.db.get_value("Retention Policy", ref, "cumulative_balance")
            if ret not in (None, ""):
                expected_by_bucket[bucket] = to_decimal(ret)
    for bucket, total in bucket_totals.items():
        expected = round_currency(expected_by_bucket.get(bucket, ZERO))
        if expected != round_currency(total):
            raise frappe.ValidationError(
                _(
                    "Opening split for '{0}' totals {1} but the signed prior summary/booked "
                    "balance is {2} (source '{3}')."
                ).format(bucket, dec_str(total), dec_str(expected), source.name)
            )
    return source


def clone_deduction_template(profile_name: str, template_name: str):
    """Clone a validated template rule set into a Draft/manual profile schedule."""
    user = _enforce_authenticated_active_user()
    if not is_enabled("enable_ipc_certification"):
        frappe.throw(
            _("Enable IPC Certification in Construction Settings before cloning a deduction template."),
            frappe.ValidationError,
        )
    frappe.db.get_value("Contract Commercial Profile", profile_name, "name", for_update=True)
    profile = frappe.get_doc("Contract Commercial Profile", profile_name)
    template = frappe.get_doc("Contract Deduction Template", template_name)
    _enforce_ipc_project_access(user, profile.project, profile.boq_header)
    if not _has_explicit_role(
        user, COMMERCIAL_APPROVER_ROLES | frozenset({"Accounts Manager", "System Manager"})
    ):
        frappe.throw(_("Not permitted to clone a deduction template."), frappe.PermissionError)
    if (profile.get("approval_state") or "") == "Active" and _is_assisted_deductions(profile):
        frappe.throw(
            _("A governed schedule revision is required before replacing an active assisted schedule."),
            frappe.ValidationError,
        )
    rows = []
    for row in template.get("rules") or ():
        plain = row.as_dict() if callable(getattr(row, "as_dict", None)) else dict(row)
        rows.append(
            {
                key: plain.get(key)
                for key in (
                    "rule_code",
                    "sequence",
                    "deduction_type",
                    "summary_bucket",
                    "calculation_method",
                    "trigger_cadence",
                    "formula_mode",
                    "base_reference",
                    "rate_pct",
                    "fixed_amount",
                    "slabs_json",
                    "cap_amount_specified",
                    "cap_amount",
                    "cap_pct_of_contract_specified",
                    "cap_pct_of_contract",
                    "effective_from",
                    "effective_to",
                    "interval_ipcs",
                    "interval_months",
                    "threshold_start_pct",
                    "threshold_stop_pct",
                    "threshold_apply_mode",
                    "affects_taxable_base",
                    "depends_on_rule_code",
                    "referenced_rule_code",
                    "override_policy",
                    "gl_account_override",
                    "release_rule_summary",
                    "opening_cum_amount",
                    "principal_limit_specified",
                    "principal_limit",
                    "currency",
                )
            }
        )
    with _profile_transition_context(profile.name):
        profile.set("deduction_rules", rows)
        profile.save()
    return profile


def record_deduction_cutover(
    profile_name: str,
    *,
    cutover_reference: str,
    cutover_date: str,
    source_mode: str = "Legacy Summary",
    openings: list[dict] | None = None,
    legacy_total=None,
):
    """Create a Draft Finance cutover from the locked legacy summary or explicit manual split."""
    user = _enforce_authenticated_active_user()
    if not is_enabled("enable_ipc_certification"):
        frappe.throw(
            _("Enable IPC Certification in Construction Settings before recording a deduction cutover."),
            frappe.ValidationError,
        )
    profile = frappe.get_doc("Contract Commercial Profile", profile_name)
    _enforce_ipc_project_access(user, profile.project, profile.boq_header)
    if not _has_explicit_role(
        user, FINANCE_VERIFIER_ROLES | COMMERCIAL_APPROVER_ROLES | frozenset({"System Manager"})
    ):
        frappe.throw(_("Not permitted to record a deduction cutover."), frappe.PermissionError)
    if not (cutover_reference or "").strip():
        frappe.throw(_("A cutover reference is required."), frappe.ValidationError)
    if source_mode not in ("Legacy Summary", "Booked Balances", "Manual"):
        frappe.throw(_("Unsupported cutover source mode."), frappe.ValidationError)
    try:
        getdate(cutover_date)
    except Exception:
        frappe.throw(_("A valid cutover date is required."), frappe.ValidationError)
    if openings:
        rows = [row.as_dict() if callable(getattr(row, "as_dict", None)) else dict(row) for row in openings]
    else:
        chain = _approved_chain(profile)
        last_doc = chain[-1] if chain else None
        if last_doc is None and source_mode != "Manual":
            frappe.throw(
                _("No approved legacy certificate exists; provide a manual opening split."),
                frappe.ValidationError,
            )
        rows = (
            _openings_from_legacy(profile, last_doc)
            if last_doc
            else [
                {
                    "rule_code": rule.get("rule_code"),
                    "deduction_type": rule.get("deduction_type"),
                    "summary_bucket": rule.get("summary_bucket"),
                    "opening_cum_amount": "0",
                    "source": "Manual",
                    "note": "Manual opening required.",
                }
                for rule in _rule_schedule_payload(profile)
            ]
        )
    source = _cutover_source_document(profile, cutover_date)
    with _deduction_cutover_transition_context("__new__"):
        cut = frappe.get_doc(
            {
                "doctype": "Contract Deduction Cutover",
                "boq_header": profile.boq_header,
                "commercial_profile": profile.name,
                "project": profile.project,
                "contract_reference": profile.contract_reference,
                "currency": profile.currency,
                "cutover_reference": cutover_reference.strip(),
                "cutover_date": cutover_date,
                "source_mode": source_mode,
                "legacy_total": dec_str(to_decimal(legacy_total)) if legacy_total is not None else "",
                "schedule_hash": compute_rule_schedule_sha256_v2(_rule_schedule_payload(profile)),
                "source_certificate_type": source.doctype if source else "",
                "source_certificate": source.name if source else "",
                "source_sequence_no": cint(source.get("sequence_no")) if source else 0,
                "source_approved_hash": (source.get("approved_snapshot_sha256") or "") if source else "",
                "source_summary_hash": (
                    compute_canonical_sha256(
                        [
                            [row.component_type, dec_str(to_decimal(row.cumulative_current_amount))]
                            for row in (source.get("financial_summary") or ())
                        ]
                    )
                    if source
                    else ""
                ),
                "recorded_by": user,
                "openings": rows,
                "status": "Draft",
            }
        )
        cut.insert(ignore_permissions=True)
    return cut


def verify_deduction_cutover(cutover_name: str, *, reference_shadow: list[dict] | None = None):
    """Finance verifies the per-rule opening split and freezes its signed hash."""
    user = _enforce_authenticated_active_user()
    if not is_enabled("enable_ipc_certification"):
        frappe.throw(
            _("Enable IPC Certification in Construction Settings before verifying a deduction cutover."),
            frappe.ValidationError,
        )
    # Lock in one order everywhere: profile first, then cutover.  This serializes verification
    # against activation and schedule edits for the same profile/contract.
    probe = frappe.get_doc("Contract Deduction Cutover", cutover_name)
    frappe.db.get_value("Contract Commercial Profile", probe.commercial_profile, "name", for_update=True)
    frappe.db.get_value("Contract Deduction Cutover", cutover_name, "name", for_update=True)
    cut = frappe.get_doc("Contract Deduction Cutover", cutover_name)
    _enforce_ipc_project_access(
        user, frappe.db.get_value("BOQ Header", cut.boq_header, "project"), cut.boq_header
    )
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(
            _("Only an explicit Accountant or Accounts Manager can verify a deduction cutover."),
            frappe.PermissionError,
        )
    if cut.status != "Draft":
        frappe.throw(_("Only Draft deduction cutovers can be Finance verified."))
    if (cut.get("recorded_by") or "").strip() == user:
        frappe.throw(
            _("Segregation of Duties violation: the cutover preparer cannot Finance verify it."),
            frappe.PermissionError,
        )
    profile = frappe.get_doc("Contract Commercial Profile", cut.commercial_profile)
    binding = _cutover_binding_error(profile, cut, require_applied=False, require_hash=False)
    if binding:
        frappe.throw(
            _("Contract Deduction Cutover is not bound: {0}").format(binding), frappe.ValidationError
        )
    rules = validate_deduction_schedule(
        _rule_schedule_payload(profile),
        contract_value=_profile_contract_value(profile, [profile.boq_header]),
        currency=profile.get("currency") or "",
        precision=cint(profile.get("rounding_precision") or 2),
        rounding_mode=profile.get("rounding_mode") or "ROUND_HALF_UP",
    )
    source = _verify_openings_against_source(profile, cut, cut.openings)
    shadow = _normalize_reference_shadow(profile, reference_shadow)
    if (
        _deduction_calculation_mode(profile) != "Manual Verified Summary"
        and profile.get("deduction_rules")
        and not shadow
    ):
        frappe.throw(
            _(
                "Finance must freeze a two-period reference shadow (exact scope, dates, sequence, "
                "all canonical rows/net/taxable, carry-forward and signed hash) before an assisted "
                "cutover can be verified."
            ),
            frappe.ValidationError,
        )
    if shadow:
        # The latest reference period must be effective at/after the cutover boundary; a
        # legacy-only shadow with approved certificates may predate it.
        has_synthetic = any(not (entry.get("certificate") or "").strip() for entry in shadow)
        if has_synthetic and str(shadow[-1]["period_start"]) < str(cut.get("cutover_date") or "")[:10]:
            frappe.throw(
                _("Reference shadow periods cannot start before the cutover effective date."),
                frappe.ValidationError,
            )
    shadow_hash = _reference_shadow_hash(shadow) if shadow else ""
    if shadow_hash and cut.get("reference_shadow_hash") not in (None, "", shadow_hash):
        frappe.throw(_("The cutover reference shadow has already been frozen."), frappe.ValidationError)
    with _deduction_cutover_transition_context(cut.name):
        cut.project = profile.project
        cut.currency = profile.currency
        cut.contract_reference = profile.contract_reference
        cut.schedule_hash = compute_rule_schedule_sha256_v2(_rule_schedule_payload(profile))
        cut.source_certificate_type = source.doctype if source else ""
        cut.source_certificate = source.name if source else ""
        cut.source_sequence_no = cint(source.get("sequence_no")) if source else 0
        cut.source_approved_hash = (source.get("approved_snapshot_sha256") or "") if source else ""
        cut.source_summary_hash = (
            compute_canonical_sha256(
                [
                    [row.component_type, dec_str(to_decimal(row.cumulative_current_amount))]
                    for row in (source.get("financial_summary") or ())
                ]
            )
            if source
            else ""
        )
        cut.reference_shadow_json = json.dumps(shadow, sort_keys=True) if shadow else ""
        cut.reference_shadow_hash = shadow_hash
        cut.status = "Finance Verified"
        cut.finance_verified_by = user
        cut.finance_verified_on = str(now_datetime())
        cut.finance_verification_hash = _compute_cutover_verification_hash(cut)
        cut.save(ignore_permissions=True)
    return cut


def attempt_assisted_deduction_activation(
    profile_name: str,
    *,
    cutover_name: str | None = None,
    reference_shadow: list[dict] | None = None,
):
    """Enforce two-period parity, then activate; recover to manual on failure."""
    user = _enforce_authenticated_active_user()
    if not is_enabled("enable_ipc_certification"):
        frappe.throw(
            _(
                "Enable IPC Certification in Construction Settings before activating an assisted deduction schedule."
            ),
            frappe.ValidationError,
        )
    # Serialize activation against verification and schedule edits for the same profile.
    frappe.db.get_value("Contract Commercial Profile", profile_name, "name", for_update=True)
    profile = frappe.get_doc("Contract Commercial Profile", profile_name)
    _enforce_ipc_project_access(user, profile.project, profile.boq_header)
    if not _has_explicit_role(
        user, COMMERCIAL_APPROVER_ROLES | frozenset({"Accounts Manager", "System Manager"})
    ):
        frappe.throw(_("Not permitted to activate a deduction schedule."), frappe.PermissionError)
    mode = _deduction_calculation_mode(profile)
    if mode == "Manual Verified Summary" or not profile.get("deduction_rules"):
        frappe.throw(
            _("A complete validated schedule and an assisted mode are required for assisted activation."),
            frappe.ValidationError,
        )
    if mode == "Policy Enforced":
        attestation_hash = (profile.get("policy_enforced_attestation_hash") or "").strip()
        finance_by = (profile.get("policy_enforced_finance_approved_by") or "").strip()
        commercial_by = (profile.get("policy_enforced_commercial_approved_by") or "").strip()
        rules = _rule_schedule_payload(profile)
        attestation_matches = bool(attestation_hash) and any(
            attestation_hash == compute_policy_enforced_attestation_hash(profile, schedule_hash=hash_value)
            for hash_value in _rule_schedule_hashes(rules)
        )
        if not (
            (profile.get("policy_enforced_exception_reference") or "").strip()
            and finance_by
            and commercial_by
            and finance_by != commercial_by
            and profile.get("policy_enforced_finance_approved_on")
            and profile.get("policy_enforced_commercial_approved_on")
            and attestation_matches
        ):
            frappe.throw(
                _(
                    "Policy Enforced requires a governed mode attestation with a signed exception "
                    "reference and distinct, dated Finance and Commercial approvals bound to the "
                    "current schedule."
                ),
                frappe.ValidationError,
            )
    if cutover_name:
        cut = frappe.get_doc("Contract Deduction Cutover", cutover_name)
    else:
        verified = frappe.get_all(
            "Contract Deduction Cutover",
            filters={"commercial_profile": profile.name, "status": ["in", ["Finance Verified", "Applied"]]},
            pluck="name",
            order_by="creation desc",
            ignore_permissions=True,
        )
        if len(verified or ()) != 1:
            frappe.throw(
                _(
                    "Specify the Finance-verified deduction cutover; {0} candidates exist for this profile."
                ).format(len(verified or ())),
                frappe.ValidationError,
            )
        cut = frappe.get_doc("Contract Deduction Cutover", verified[0])
    frappe.db.get_value("Contract Deduction Cutover", cut.name, "name", for_update=True)
    cut = frappe.get_doc("Contract Deduction Cutover", cut.name)
    binding = _cutover_binding_error(profile, cut, require_applied=False)
    if binding:
        frappe.throw(_("Cutover cannot activate this profile: {0}").format(binding), frappe.ValidationError)
    if cut.status not in ("Finance Verified", "Applied"):
        frappe.throw(_("The deduction cutover must be Finance Verified before activation."))
    if (cut.get("finance_verified_by") or "").strip() == user:
        frappe.throw(
            _("Segregation of Duties violation: the Finance verifier cannot also activate the schedule."),
            frappe.PermissionError,
        )
    if cut.status == "Applied":
        current = _activated_deduction_cutover(profile)
        if current is not None and current.name == cut.name:
            return {
                "activated": True,
                "profile": profile.name,
                "parity": {"passed": True, "checked": 2, "mismatches": []},
                "already_active": True,
            }
    expected_hash = _compute_cutover_verification_hash(cut)
    if (cut.get("finance_verification_hash") or "") != expected_hash:
        frappe.throw(
            _("The cutover Finance verification hash no longer verifies; re-verify the openings."),
            frappe.ValidationError,
        )
    frozen_hash = (cut.get("reference_shadow_hash") or "").strip()
    if reference_shadow and not frozen_hash:
        frappe.throw(
            _(
                "Finance did not freeze a reference shadow for this cutover; a caller-supplied "
                "shadow cannot be accepted after verification."
            ),
            frappe.ValidationError,
        )
    if frozen_hash:
        try:
            shadow = json.loads(cut.get("reference_shadow_json") or "[]")
        except (TypeError, ValueError) as exc:
            frappe.throw(_("The frozen reference shadow cannot be read."), frappe.ValidationError)
        shadow = _normalize_reference_shadow(profile, shadow)
        if _reference_shadow_hash(shadow) != frozen_hash:
            frappe.throw(_("The frozen reference shadow hash does not verify."), frappe.ValidationError)
        if reference_shadow:
            supplied_hash = _reference_shadow_hash(_normalize_reference_shadow(profile, reference_shadow))
            if supplied_hash != frozen_hash:
                frappe.throw(
                    _("The supplied reference shadow does not match the Finance-frozen shadow."),
                    frappe.ValidationError,
                )
    else:
        shadow = []
        frappe.throw(
            _(
                "A Finance-frozen two-period reference shadow is required to activate an assisted "
                "deduction schedule."
            ),
            frappe.ValidationError,
        )
    has_synthetic = any(not (entry.get("certificate") or "").strip() for entry in shadow)
    if has_synthetic and str(shadow[-1]["period_start"]) < str(cut.get("cutover_date") or "")[:10]:
        frappe.throw(
            _("Frozen reference periods cannot start before the cutover effective date."),
            frappe.ValidationError,
        )
    openings = {str(row.rule_code): to_decimal(row.opening_cum_amount) for row in (cut.openings or ())}
    parity = run_deduction_cutover_parity(profile, openings, required_certificates=2, reference_shadow=shadow)
    schedule_hash = compute_rule_schedule_sha256_v2(_rule_schedule_payload(profile))
    if not parity["passed"]:
        detail = "; ".join(
            f"{m.get('certificate')}:{m['component']} exp {m['expected']} got {m['assisted']} "
            + f"diff {m['difference']} {m.get('reason', '')}"
            for m in parity["mismatches"]
        )
        with _profile_transition_context(profile.name):
            profile.deduction_parity_status = "Failed"
            profile.deduction_parity_detail = detail[:1000]
            profile.deduction_parity_hash = ""
            profile.deduction_calculation_mode = "Manual Verified Summary"
            profile.deduction_activation_cutover = ""
            profile.save(ignore_permissions=True)
        return {"activated": False, "profile": profile.name, "parity": parity}
    parity_hash = _compute_deduction_parity_hash(
        cut.name, schedule_hash, cut.get("reference_shadow_hash") or "", parity["checked"]
    )
    with _profile_transition_context(profile.name):
        if (cut.get("parity_hash") or "") != parity_hash:
            with _deduction_cutover_transition_context(cut.name):
                cut.parity_hash = parity_hash
                cut.save(ignore_permissions=True)
        if cut.status == "Finance Verified":
            with _deduction_cutover_transition_context(cut.name):
                cut.status = "Applied"
                cut.applied_by = user
                cut.applied_on = str(now_datetime())
                cut.commercial_approved_by = user
                cut.commercial_approved_on = str(now_datetime())
                cut.save(ignore_permissions=True)
        profile.deduction_parity_status = "Passed"
        profile.deduction_parity_detail = (
            f"Checked {parity['checked']} certificate(s) at 0.00 difference on every row."
        )
        profile.deduction_parity_hash = parity_hash
        if (profile.get("deduction_schedule_hash") or "") != schedule_hash:
            profile.deduction_schedule_revision = cint(profile.get("deduction_schedule_revision")) + 1
        profile.deduction_schedule_hash = schedule_hash
        profile.deduction_schedule_snapshot = schedule_to_snapshot_json(_rule_schedule_payload(profile))
        profile.deduction_activated_by = user
        profile.deduction_activated_on = str(now_datetime())
        profile.deduction_activation_cutover = cut.name
        profile.save(ignore_permissions=True)
    return {"activated": True, "profile": profile.name, "parity": parity}


def compute_vat_review_hash(profile, segments=None) -> str:
    """Hash the exact VAT treatment a Finance review approves."""
    segments = segments if segments is not None else getattr(profile, "vat_segments_json", None)
    if isinstance(segments, str):
        try:
            segments = json.loads(segments) if segments else []
        except (TypeError, ValueError):
            segments = []
    segments = segments or []
    payload = {
        "vat_regime": profile.get("vat_regime") or "",
        "vat_rate_pct": dec_str(to_decimal(profile.get("vat_rate_pct"))),
        "prices_include_vat": 1 if cint(profile.get("prices_include_vat")) else 0,
        "vat_withholding_applies": 1 if cint(profile.get("vat_withholding_applies")) else 0,
        "vat_withholding_regime": profile.get("vat_withholding_regime") or "None",
        "tax_withholding_pct": dec_str(to_decimal(profile.get("tax_withholding_pct")))
        if profile.get("tax_withholding_pct") not in (None, "")
        else "",
        "effective_from": str(profile.get("effective_from") or ""),
        "effective_to": str(profile.get("effective_to") or ""),
        "segments_hash": _ipc_deductions.compute_vat_segments_sha256(segments) if segments else "",
        "reference": (
            profile.get("vat_review_reference")
            or next(
                (seg.get("review_reference") for seg in segments if seg.get("review_reference")),
                "",
            )
        ),
    }
    return compute_canonical_sha256(payload)


def record_finance_vat_review(
    profile_name: str,
    *,
    vat_segments: list[dict] | None = None,
    reference: str = "",
    vat_regime: str | None = None,
    vat_rate_pct=None,
    prices_include_vat=None,
    vat_withholding_applies=None,
    vat_withholding_regime: str | None = None,
    tax_withholding_pct=None,
    effective_from: str | None = None,
    effective_to: str | None = None,
):
    """Record a Finance review bound to the exact current VAT treatment and dated segments.

    Supplying tax fields applies the reviewed change and its hash together, so a prior
    profile-level Finance stamp can never authorise a later VAT edit.
    """
    user = _enforce_authenticated_active_user()
    profile = frappe.get_doc("Contract Commercial Profile", profile_name)
    _enforce_ipc_project_access(user, profile.project, profile.boq_header)
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES | frozenset({"System Manager"})):
        frappe.throw(_("Not permitted to record a Finance VAT review."), frappe.PermissionError)
    if not (reference or "").strip():
        frappe.throw(_("A Finance VAT review reference is required."), frappe.ValidationError)
    changes = {
        "vat_regime": vat_regime,
        "vat_rate_pct": vat_rate_pct,
        "prices_include_vat": prices_include_vat,
        "vat_withholding_applies": vat_withholding_applies,
        "vat_withholding_regime": vat_withholding_regime,
        "tax_withholding_pct": tax_withholding_pct,
        "effective_from": effective_from,
        "effective_to": effective_to,
    }
    segments = []
    if vat_segments:
        stamped = []
        for seg in vat_segments:
            stamped.append(
                {
                    **seg,
                    "finance_approved_by": user,
                    "finance_approved_on": str(now_datetime()),
                    "review_reference": reference.strip(),
                }
            )
        try:
            seg_start = min(getdate(seg.get("period_start")) for seg in stamped)
            seg_end = max(getdate(seg.get("period_end")) for seg in stamped)
            segments = _ipc_deductions.normalize_vat_segments(
                stamped,
                period_start=seg_start,
                period_end=seg_end,
                precision=cint(profile.get("rounding_precision") or 2),
                rounding_mode=profile.get("rounding_mode") or "ROUND_HALF_UP",
            )
        except _ipc_deductions.IPCValidationError as exc:
            frappe.throw(
                _("Invalid VAT segment review: {0}").format(getattr(exc, "message", str(exc))),
                frappe.ValidationError,
            )
        except (TypeError, ValueError):
            frappe.throw(
                _("Every VAT segment requires valid period start and end dates."),
                frappe.ValidationError,
            )
    with _profile_transition_context(profile.name):
        for field, value in changes.items():
            if value is not None:
                if field in ("effective_from", "effective_to"):
                    value = str(value or "")
                setattr(profile, field, value)
        profile.vat_segments_json = json.dumps(segments, sort_keys=True, default=str) if segments else ""
        profile.vat_segments_hash = _ipc_deductions.compute_vat_segments_sha256(segments) if segments else ""
        profile.vat_review_reference = reference.strip()
        profile.finance_reviewed_by = user
        profile.finance_reviewed_on = str(now_datetime())
        profile.vat_review_hash = compute_vat_review_hash(profile, segments)
        profile.save(ignore_permissions=True)
    return profile


def record_policy_enforced_attestation(profile_name: str, *, exception_reference: str):
    """Governed two-party attestation that explicitly selects Policy Enforced mode.

    The Commercial approver records the first half and also sets the explicit mode; a distinct
    Finance verifier records the second half.  The signed hash binds the mode, current schedule
    and both actors so a later schedule edit invalidates the attestation.
    """
    user = _enforce_authenticated_active_user()
    frappe.db.get_value("Contract Commercial Profile", profile_name, "name", for_update=True)
    profile = frappe.get_doc("Contract Commercial Profile", profile_name)
    _enforce_ipc_project_access(user, profile.project, profile.boq_header)
    if not _has_explicit_role(user, COMMERCIAL_APPROVER_ROLES | FINANCE_VERIFIER_ROLES):
        frappe.throw(
            _("Not permitted to attest a Policy Enforced deduction mode."),
            frappe.PermissionError,
        )
    reference = (exception_reference or "").strip() or (
        profile.get("policy_enforced_exception_reference") or ""
    ).strip()
    if not reference:
        frappe.throw(
            _("A Policy Enforced attestation requires the signed exception reference."),
            frappe.ValidationError,
        )
    if not _rule_schedule_payload(profile):
        frappe.throw(
            _("A validated deduction schedule is required before selecting Policy Enforced."),
            frappe.ValidationError,
        )
    now_str = str(now_datetime())
    commercial_by = (profile.get("policy_enforced_commercial_approved_by") or "").strip()
    finance_by = (profile.get("policy_enforced_finance_approved_by") or "").strip()
    if not commercial_by:
        if not _has_explicit_role(user, COMMERCIAL_APPROVER_ROLES):
            frappe.throw(
                _("The first Policy Enforced attestation must be recorded by Commercial."),
                frappe.PermissionError,
            )
        profile.policy_enforced_commercial_approved_by = user
        profile.policy_enforced_commercial_approved_on = now_str
    elif not finance_by:
        if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
            frappe.throw(
                _("The second Policy Enforced attestation must be recorded by Finance."),
                frappe.PermissionError,
            )
        if commercial_by == user:
            frappe.throw(
                _("Finance and Commercial Policy Enforced attestations must be distinct users."),
                frappe.PermissionError,
            )
        profile.policy_enforced_finance_approved_by = user
        profile.policy_enforced_finance_approved_on = now_str
    else:
        frappe.throw(_("This Policy Enforced mode already has both attestations."))
    profile.policy_enforced_exception_reference = reference
    profile.deduction_calculation_mode = "Policy Enforced"
    profile.policy_enforced_attestation_hash = compute_policy_enforced_attestation_hash(profile)
    with _profile_transition_context(profile.name):
        profile.save(ignore_permissions=True)
    return profile


def record_deduction_exception(
    profile_name: str,
    *,
    rule_code: str,
    period_start: str,
    period_end: str,
    system_cum_amount,
    approved_cum_amount,
    reference: str,
    supporting_evidence: str,
):
    """Record the Commercial then Finance halves of a Policy Enforced exception."""
    user = _enforce_authenticated_active_user()
    frappe.db.get_value("Contract Commercial Profile", profile_name, "name", for_update=True)
    profile = frappe.get_doc("Contract Commercial Profile", profile_name)
    _enforce_ipc_project_access(user, profile.project, profile.boq_header)
    rules = {str(rule.get("rule_code")): rule for rule in _rule_schedule_payload(profile)}
    if rule_code not in rules:
        frappe.throw(_("Unknown deduction rule '{0}'.").format(rule_code), frappe.ValidationError)
    if not (reference or "").strip() or not (supporting_evidence or "").strip():
        frappe.throw(
            _("A deduction exception requires a reference and supporting evidence."),
            frappe.ValidationError,
        )
    records = []
    if profile.get("deduction_exceptions_json"):
        try:
            records = json.loads(profile.get("deduction_exceptions_json"))
        except (TypeError, ValueError) as exc:
            frappe.throw(_("Recorded deduction exceptions are invalid."), frappe.ValidationError)
    key = (rule_code, str(period_start), str(period_end))
    record = None
    for existing in records:
        if (
            str(existing.get("rule_code") or ""),
            str(existing.get("period_start") or ""),
            str(existing.get("period_end") or ""),
        ) == key:
            record = existing
            break
    now_str = str(now_datetime())
    if record is None:
        record = {
            "rule_code": rule_code,
            "period_start": str(period_start),
            "period_end": str(period_end),
            "schedule_hash": compute_rule_schedule_sha256_v2(_rule_schedule_payload(profile)),
            "schedule_hash_version": RULE_SCHEDULE_HASH_VERSION,
            "system_cum_amount": dec_str(to_decimal(system_cum_amount)),
            "approved_cum_amount": dec_str(to_decimal(approved_cum_amount)),
            "reference": reference.strip(),
            "supporting_evidence": supporting_evidence.strip(),
            "commercial_approved_by": "",
            "commercial_approved_on": "",
            "finance_approved_by": "",
            "finance_approved_on": "",
            "attestation_hash": "",
        }
        records.append(record)
    if not record.get("commercial_approved_by"):
        if not _has_explicit_role(user, COMMERCIAL_APPROVER_ROLES):
            frappe.throw(
                _("The first exception attestation must be recorded by Commercial."),
                frappe.PermissionError,
            )
        record["commercial_approved_by"] = user
        record["commercial_approved_on"] = now_str
    elif not record.get("finance_approved_by"):
        if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
            frappe.throw(
                _("The second exception attestation must be recorded by Finance."),
                frappe.PermissionError,
            )
        if record.get("commercial_approved_by") == user:
            frappe.throw(
                _("Commercial and Finance exception attestations must be distinct users."),
                frappe.PermissionError,
            )
        record["finance_approved_by"] = user
        record["finance_approved_on"] = now_str
    else:
        frappe.throw(_("This deduction exception already has both attestations."))
    record["attestation_hash"] = _ipc_deductions.compute_override_attestation_sha256(record)
    with _profile_transition_context(profile.name):
        profile.deduction_exceptions_json = json.dumps(records, sort_keys=True)
        profile.deduction_exceptions_hash = compute_canonical_sha256(records)
        profile.save(ignore_permissions=True)
    return profile


def recover_to_manual_mode(profile_name: str, *, reason: str):
    """Return a profile to Manual Verified Summary while preserving approved history."""
    user = _enforce_authenticated_active_user()
    if not is_enabled("enable_ipc_certification"):
        frappe.throw(
            _("Enable IPC Certification in Construction Settings before recovering a deduction schedule."),
            frappe.ValidationError,
        )
    if not (reason or "").strip():
        frappe.throw(_("A recovery reason is required."))
    frappe.db.get_value("Contract Commercial Profile", profile_name, "name", for_update=True)
    profile = frappe.get_doc("Contract Commercial Profile", profile_name)
    _enforce_ipc_project_access(user, profile.project, profile.boq_header)
    if not _has_explicit_role(
        user, COMMERCIAL_APPROVER_ROLES | frozenset({"Accounts Manager", "System Manager"})
    ):
        frappe.throw(_("Not permitted to recover a deduction schedule."), frappe.PermissionError)
    with _profile_transition_context(profile.name):
        profile.deduction_calculation_mode = "Manual Verified Summary"
        profile.deduction_parity_status = "Recovered To Manual"
        profile.deduction_parity_detail = reason.strip()[:1000]
        profile.deduction_parity_hash = ""
        profile.deduction_activation_cutover = ""
        profile.save(ignore_permissions=True)
    return profile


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
    if not is_enabled("enable_ipc_certification"):
        frappe.throw(
            _(
                "Enable IPC Certification in Construction Settings before activating a Contract Commercial Profile."
            ),
            frappe.ValidationError,
        )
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
    if (profile.get("approval_state") or "") != "Draft":
        frappe.throw(
            _("Only Draft Contract Commercial Profiles can be activated."),
            frappe.ValidationError,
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
    if _deduction_calculation_mode(profile) != "Manual Verified Summary" and profile.get("deduction_rules"):
        # Fail closed: an intended assisted profile cannot become Active without the
        # Finance-verified cutover and two-period parity activation succeeding.
        attempt_assisted_deduction_activation(profile.name)
        profile = frappe.get_doc("Contract Commercial Profile", profile.name)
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
                "system_calculated_qty": dec_str(cert_qty),
                "owner_certified_qty": dec_str(cert_qty),
                "approved_qty": dec_str(cert_qty),
                "variance_owner_system_qty": "0",
                "variance_approved_system_qty": "0",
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
    ipc_period_start: str | None = None,
    deduction_inputs: dict | None = None,
    deduction_overrides: dict | None = None,
    enforced_exceptions: list[str] | None = None,
    vat_segments: list[dict] | None = None,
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
                "system_calculated_qty": dec_str(k_qty),
                "owner_certified_qty": dec_str(k_qty),
                "approved_qty": dec_str(k_qty),
                "variance_owner_system_qty": "0",
                "variance_approved_system_qty": "0",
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
                    "project_location": raw_node.get("project_location") or "",
                    "location_code_snapshot": raw_node.get("location_code_snapshot") or "",
                    "location_title_snapshot": raw_node.get("location_title_snapshot") or "",
                    "location_title_ar_snapshot": raw_node.get("location_title_ar_snapshot") or "",
                    "location_villa_no_snapshot": raw_node.get("location_villa_no_snapshot") or "",
                    "policy_version_snapshot": cint(raw_node.get("policy_version_snapshot") or 0),
                    "measurement_mode_snapshot": raw_node.get("measurement_mode_snapshot") or "",
                    "unit_effective_planned_qty": dec_str(
                        to_decimal(raw_node.get("unit_effective_planned_qty"))
                    ),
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

    assisted_ctx = None
    if _is_assisted_deductions(profile):
        assisted_ctx = _assisted_deduction_context(
            profile=profile,
            prev_doc=prev_ipc,
            base_rows=summary_rows,
            period_start=ipc_period_start
            or (prev_ipc.ipc_period_end if prev_ipc else handoff["period_cutoff_date"]),
            period_end=handoff["period_cutoff_date"],
            sequence_no=cint(prev_ipc.sequence_no if prev_ipc else 0) + 1,
            cum_work_total=cum_net_after,
            period_work_total=period_net_work,
            prior_cum_work_total=prior_cum_net,
            boq_headers=[profile.boq_header],
            manual_inputs=deduction_inputs,
            overrides=deduction_overrides,
            enforced_exceptions=enforced_exceptions,
            vat_segments=vat_segments,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        summary_rows = assisted_ctx["rows"]
        curr_cum_net_payable = assisted_ctx["net_cum"]
        period_net_work = assisted_ctx["net_period"]

    result = {
        "items": ipc_items,
        "measurement_snapshots": snapshot_rows,
        "financial_summary": summary_rows,
        "cumulative_gross_before_deductions": dec_str(cum_gross_before),
        "cumulative_progress_deductions": dec_str(cum_progress_ded),
        "cumulative_net_certified_work": dec_str(cum_net_after),
        "prior_cumulative_net_certified_work": dec_str(prior_cum_net),
        "period_net_certified_work": dec_str(cum_net_after - prior_cum_net),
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
    if assisted_ctx is not None:
        result.update(
            {
                "deduction_engine_version": assisted_ctx["engine_version"],
                "deduction_calculation_mode_snapshot": assisted_ctx["mode"],
                "deduction_schedule_hash": assisted_ctx["schedule_hash"],
                "deduction_schedule_snapshot": assisted_ctx["schedule_json"],
                "taxable_base_period_snapshot": dec_str(assisted_ctx["taxable_base_period"]),
                "taxable_base_cum_snapshot": dec_str(assisted_ctx["taxable_base_cum"]),
                "taxable_base_period_effective_snapshot": dec_str(
                    assisted_ctx["taxable_base_period_effective"]
                ),
                "vat_segments_snapshot": json.dumps(assisted_ctx["vat_segments"], sort_keys=True, default=str)
                if assisted_ctx.get("vat_segments")
                else "",
                "vat_segments_hash": assisted_ctx.get("vat_segments_hash") or "",
                "negative_supply_route": assisted_ctx["negative_supply_route"] or "None",
                "deduction_lines": assisted_ctx["lines"],
            }
        )
        pending = (assisted_ctx.get("pending_carry") or [None])[0]
        if pending:
            result["negative_supply_base_snapshot"] = pending.get("carry_amount")
            result["negative_supply_tax_regime_snapshot"] = pending.get("tax_regime")
            result["negative_supply_vat_rate_snapshot"] = pending.get("vat_rate_pct")
        if assisted_ctx.get("negative_supply_carry") is not None:
            result["negative_supply_carry"] = assisted_ctx["negative_supply_carry"].name
            result["negative_supply_carry_amount_snapshot"] = dec_str(
                assisted_ctx.get("carry_amount") or ZERO
            )
        else:
            result["negative_supply_pending_carry"] = assisted_ctx["pending_carry"]
        if assisted_ctx.get("tax_withholding_pct") not in (None, ""):
            result["tax_withholding_pct_snapshot"] = to_decimal(assisted_ctx["tax_withholding_pct"])
    return result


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
    deduction_inputs: dict | None = None,
    deduction_overrides: dict | None = None,
    enforced_exceptions: list[str] | None = None,
    vat_segments: list[dict] | None = None,
    governed_location: bool | None = None,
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
    if governed_location is None:
        governed_location = _location_evidence.is_governed_header(header.name)
    handoff = get_ipc_handoff_snapshot(header.name, eff_cutoff, locking=bool(governed_location))
    if bool(handoff.get("location_governed")) != bool(governed_location):
        frappe.throw(
            _("Location measurement governance changed during IPC preparation; reload and retry."),
            frappe.ValidationError,
        )
    if governed_location:
        _location_evidence.reconcile_location_ledger_to_item_totals(
            header.name, eff_cutoff, handoff, locking=True
        )
        _location_evidence.assert_cutoff_readers_agree(
            header.name, eff_cutoff, handoff, locking=True, governed=True
        )
    computed = _build_ipc_rows_from_handoff(
        handoff=handoff,
        prev_ipc=prev_ipc,
        profile=profile,
        tol_policy=tol_policy,
        committee_caps=committee_caps,
        cap_at_contract_qty=cap_at_contract_qty,
        ipc_period_start=p_start.isoformat(),
        deduction_inputs=deduction_inputs,
        deduction_overrides=deduction_overrides,
        enforced_exceptions=enforced_exceptions,
        vat_segments=vat_segments,
    )
    if governed_location:
        _location_evidence.assert_ipc_rows_match_handoff(
            handoff,
            computed["items"],
            computed["measurement_snapshots"],
            context=f"IPC Calculation preparation '{header.name}' cutoff {eff_cutoff}",
            governed=True,
        )
    computed_doc_fields = {
        k: v
        for k, v in computed.items()
        if k
        not in (
            "orig_period_gross",
            "var_period_gross",
            "applied_adjustment_names",
            "negative_supply_pending_carry",
        )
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
    deduction_inputs: dict | None = None,
    deduction_overrides: dict | None = None,
    enforced_exceptions: list[str] | None = None,
    vat_segments: list[dict] | None = None,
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

    pre_governed = _lock_governed_location_evidence(header.name, header.project)
    existing_chain = _lock_ipc_chain(header.name)
    locked_header = _read_locked_header(str(boq_header))
    if locked_header.get("name") != str(boq_header) or str(locked_header.get("project") or "") != str(
        header.project or ""
    ):
        frappe.throw(
            _("BOQ Header changed while waiting for locks; reload and retry."),
            frappe.ValidationError,
        )
    _enforce_ipc_project_access(user, locked_header.get("project"), locked_header.get("name"))
    header = locked_header
    if header.get("status") != "Locked":
        frappe.throw(_("BOQ Header must be Locked before preparing an IPC."), frappe.ValidationError)
    governed_location = _recheck_governance_locked(
        header.name, header.get("project"), pre_governed, action="IPC preparation"
    )
    for row in existing_chain:
        if row.status in OPEN_IPC_STATUSES:
            frappe.throw(
                _("An open IPC Calculation ({0} — {1}) already exists for BOQ Header '{2}'.").format(
                    row.name, row.status, header.name
                ),
                frappe.ValidationError,
            )
    # Durable open-draft guard independent of the advisory lock implementation.
    open_names = frappe.get_all(
        "IPC Calculation",
        filters={"boq_header": header.name, "status": ["in", sorted(OPEN_IPC_STATUSES)]},
        pluck="name",
        ignore_permissions=True,
    )
    if open_names:
        frappe.throw(
            _("An open IPC Calculation ({0}) already exists for BOQ Header '{1}'.").format(
                open_names[0], header.name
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
        deduction_inputs=deduction_inputs,
        deduction_overrides=deduction_overrides,
        enforced_exceptions=enforced_exceptions,
        vat_segments=vat_segments,
        governed_location=governed_location,
    )
    return doc


def refresh_draft_ipc(
    ipc_name: str,
    *,
    committee_caps: dict | None = None,
    cap_at_contract_qty: bool = False,
    deduction_inputs: dict | None = None,
    deduction_overrides: dict | None = None,
    enforced_exceptions: list[str] | None = None,
    vat_segments: list[dict] | None = None,
):
    """Refresh a Draft regular IPC from live caller-session handoff."""
    user = _enforce_authenticated_active_user()
    if not is_enabled("enable_ipc_certification"):
        frappe.throw(
            _("Enable IPC Certification in Construction Settings before refreshing IPCs."),
            frappe.ValidationError,
        )
    if user != "Administrator" and not _has_explicit_role(
        user, IPC_PREPARER_ROLES | frozenset({"System Manager"})
    ):
        frappe.throw(_("Not permitted to refresh IPC Calculation."), frappe.PermissionError)
    doc = frappe.get_doc("IPC Calculation", ipc_name)
    _enforce_standalone_ipc_not_contract_bound(doc, "refresh_draft_ipc")
    _enforce_ipc_project_access(user, doc.project, doc.boq_header)
    if cint(doc.is_opening_baseline) == 1:
        frappe.throw(_("Opening Baseline IPC-000 cannot be refreshed from progress handoff."))
    if doc.status != "Draft":
        frappe.throw(_("Only Draft IPC Calculations can be refreshed."), frappe.ValidationError)

    locked_header_name = str(doc.boq_header or "")
    pre_governed = _lock_governed_location_evidence(locked_header_name, doc.project)
    _lock_ipc_chain(locked_header_name)
    doc = _load_locked_ipc_calculation(ipc_name)
    if str(doc.boq_header or "") != locked_header_name:
        frappe.throw(
            _("IPC header changed while waiting for locks; reload and retry."), frappe.ValidationError
        )
    _enforce_standalone_ipc_not_contract_bound(doc, "refresh_draft_ipc")
    if cint(doc.is_opening_baseline) == 1:
        frappe.throw(_("Opening Baseline IPC-000 cannot be refreshed from progress handoff."))
    if doc.status != "Draft":
        frappe.throw(_("Only Draft IPC Calculations can be refreshed."), frappe.ValidationError)
    header = _verify_locked_header_scope(doc, user, expected_header=locked_header_name)
    governed_location = _recheck_governance_locked(
        header.get("name"), header.get("project"), pre_governed, action="IPC refresh"
    )
    prev_ipc = frappe.get_doc("IPC Calculation", doc.previous_approved_ipc, for_update=True)
    if prev_ipc is None or prev_ipc.boq_header != doc.boq_header:
        frappe.throw(
            _("Previous approved IPC reference changed while waiting for locks; reload and retry."),
            frappe.ValidationError,
        )
    profile, tol_policy, _adv, _init_ret, _final_ret = _load_profile_and_policies(doc.boq_header)
    eff_cutoff = getdate(doc.cutoff_date or doc.ipc_period_end).isoformat()
    handoff = get_ipc_handoff_snapshot(doc.boq_header, eff_cutoff, locking=bool(governed_location))
    if bool(handoff.get("location_governed")) != bool(governed_location):
        frappe.throw(
            _("Location measurement governance changed during IPC refresh; reload and retry."),
            frappe.ValidationError,
        )
    if governed_location:
        _location_evidence.reconcile_location_ledger_to_item_totals(
            doc.boq_header, eff_cutoff, handoff, locking=True
        )
        _location_evidence.assert_cutoff_readers_agree(
            doc.boq_header, eff_cutoff, handoff, locking=True, governed=True
        )
    computed = _build_ipc_rows_from_handoff(
        handoff=handoff,
        prev_ipc=prev_ipc,
        profile=profile,
        tol_policy=tol_policy,
        committee_caps=committee_caps,
        cap_at_contract_qty=cap_at_contract_qty,
        ipc_period_start=doc.ipc_period_start,
        deduction_inputs=deduction_inputs,
        deduction_overrides=deduction_overrides,
        enforced_exceptions=enforced_exceptions,
        vat_segments=vat_segments,
    )
    if governed_location:
        _location_evidence.assert_ipc_rows_match_handoff(
            handoff,
            computed["items"],
            computed["measurement_snapshots"],
            context=f"IPC Calculation refresh '{doc.name}' cutoff {eff_cutoff}",
            governed=True,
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
        if computed.get("deduction_lines") is not None:
            for field in (
                "deduction_engine_version",
                "deduction_calculation_mode_snapshot",
                "deduction_schedule_hash",
                "deduction_schedule_snapshot",
                "taxable_base_period_snapshot",
                "taxable_base_cum_snapshot",
                "negative_supply_route",
                "tax_withholding_pct_snapshot",
            ):
                if computed.get(field) is not None:
                    doc.set(field, computed[field])
            doc.set("deduction_lines", computed.get("deduction_lines") or [])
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

    locked_header_name = str(doc.boq_header or "")
    pre_governed = _lock_governed_location_evidence(locked_header_name, doc.project)
    _lock_ipc_chain(locked_header_name)
    doc = _load_locked_ipc_calculation(ipc_name)
    if str(doc.boq_header or "") != locked_header_name:
        frappe.throw(
            _("IPC header changed while waiting for locks; reload and retry."), frappe.ValidationError
        )
    _enforce_standalone_ipc_not_contract_bound(doc, "submit_ipc_for_certification")
    if doc.status != "Draft":
        frappe.throw(_("Only Draft IPC Calculations can be submitted for certification."))
    if cint(doc.is_opening_baseline) == 1:
        frappe.throw(_("Use lock_opening_baseline_ipc for IPC-000."))
    header = _verify_locked_header_scope(doc, user, expected_header=locked_header_name)
    governed_location = _recheck_governance_locked(
        header.get("name"), header.get("project"), pre_governed, action="IPC submission"
    )
    if doc.get("previous_approved_ipc"):
        prev_ref = frappe.get_doc("IPC Calculation", doc.previous_approved_ipc, for_update=True)
        if prev_ref is None or prev_ref.boq_header != doc.boq_header:
            frappe.throw(
                _("Previous approved IPC reference changed while waiting for locks; reload and retry."),
                frappe.ValidationError,
            )

    _verify_governed_ipc_source(doc, locking=True, compare_stored=True, governed=governed_location)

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
        doc.finance_verified_by = None
        doc.finance_verified_on = None
        doc.finance_verification_hash = None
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

    locked_header_name = str(doc.boq_header or "")
    pre_governed = _lock_governed_location_evidence(locked_header_name, doc.project)
    _lock_ipc_chain(locked_header_name)
    doc = _load_locked_ipc_calculation(ipc_name)
    if str(doc.boq_header or "") != locked_header_name:
        frappe.throw(
            _("IPC header changed while waiting for locks; reload and retry."), frappe.ValidationError
        )
    _enforce_standalone_ipc_not_contract_bound(doc, "return_ipc_to_draft")
    _verify_locked_header_scope(doc, user, expected_header=locked_header_name)
    _recheck_governance_locked(locked_header_name, doc.project, pre_governed, action="IPC return to draft")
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
        (
            snap.boq_item,
            snap.boq_item_stage or "",
            snap.location_ref or "",
            snap.get("project_location") or "",
        ): snap.reference_rate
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
            system_qty = to_decimal(ov["current_certified_cum_qty"], label="Current certified cum qty")
            if cap_qty is not None:
                system_qty = min(system_qty, cap_qty)
        elif cap_qty is not None:
            system_qty = min(measured_cum, cap_qty)
        elif cap_cleared:
            system_qty = measured_cum
        else:
            system_qty = to_decimal(row.current_certified_cum_qty)

        explicit_owner_qty = ov.get("owner_certified_qty") not in (None, "")
        explicit_approved_qty = ov.get("approved_qty") not in (None, "")
        owner_qty = (
            to_decimal(ov["owner_certified_qty"], label="Owner certified qty")
            if explicit_owner_qty
            else system_qty
        )
        approved_qty = (
            to_decimal(ov["approved_qty"], label="Approved qty") if explicit_approved_qty else owner_qty
        )
        target_k = approved_qty
        qty_audit = compute_quantity_audit(system_qty, owner_qty, approved_qty)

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
                (
                    row.boq_item,
                    n_raw.get("boq_item_stage") or "",
                    n_raw.get("location_ref") or "",
                    n_raw.get("project_location") or "",
                )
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
                and (ov.get("supporting_evidence") or row.supporting_evidence)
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
        row.system_calculated_qty = dec_str(qty_audit["system_calculated_qty"])
        row.owner_certified_qty = dec_str(qty_audit["owner_certified_qty"])
        row.approved_qty = dec_str(qty_audit["approved_qty"])
        row.variance_owner_system_qty = dec_str(qty_audit["variance_owner_system_qty"])
        row.variance_approved_system_qty = dec_str(qty_audit["variance_approved_system_qty"])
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
        has_override_evidence = bool((row.supporting_evidence or "").strip())
        qty_audit_varies = (
            qty_audit["variance_owner_system_qty"] != ZERO
            or qty_audit["variance_approved_system_qty"] != ZERO
        )
        if (explicit_owner_qty or explicit_approved_qty) and qty_audit_varies:
            if not has_override_reason:
                frappe.throw(
                    _(
                        "Item '{0}' has an Owner/approved quantity variance; override_reason_code and override_reason are required."
                    ).format(row.boq_item),
                    frappe.ValidationError,
                )
            if not (row.supporting_evidence or "").strip():
                frappe.throw(
                    _(
                        "Item '{0}' has an Owner/approved quantity variance; supporting evidence is required."
                    ).format(row.boq_item),
                    frappe.ValidationError,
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
        if target_k > measured_cum:
            if not has_override_reason:
                frappe.throw(
                    _(
                        "Item '{0}' certifies {1} above accepted measured qty {2}; excess certification requires override_reason_code and override_reason."
                    ).format(row.boq_item, dec_str(target_k), dec_str(measured_cum)),
                    frappe.ValidationError,
                )
            if not has_override_evidence:
                frappe.throw(
                    _(
                        "Item '{0}' certifies {1} above accepted measured qty {2}; excess certification requires supporting evidence."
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
        s_key = (
            snap.boq_item,
            snap.boq_item_stage or "",
            snap.location_ref or "",
            snap.get("project_location") or "",
        )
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
    certification_basis: str | None = None,
    owner_ipc_reference: str | None = None,
    owner_ipc_document: str | None = None,
    consultant_certified_date: str | None = None,
    external_certifier_name: str | None = None,
    external_certifier_role: str | None = None,
    external_certification_channel: str | None = None,
    item_overrides: list[dict] | None = None,
    summary_overrides: list[dict] | None = None,
    net_override_reason_code: str | None = None,
    net_override_reason: str | None = None,
):
    """Record internal approval plus optional external evidence and reconciled owner/approved values.

    NEVER auto-approves ``Commercial Approved`` (AD-02). External PDF/reference/date are optional
    under D-01; the authenticated internal recorder and timestamp are always retained.
    """
    user = _enforce_authenticated_active_user()
    doc = frappe.get_doc("IPC Calculation", ipc_name)
    _enforce_standalone_ipc_not_contract_bound(doc, "record_consultant_certification")
    _enforce_ipc_project_access(user, doc.project, doc.boq_header)
    if user != "Administrator" and not _has_explicit_role(
        user, IPC_PREPARER_ROLES | frozenset({"System Manager"})
    ):
        frappe.throw(_("Not permitted to record consultant certification."), frappe.PermissionError)

    locked_header_name = str(doc.boq_header or "")
    pre_governed = _lock_governed_location_evidence(locked_header_name, doc.project)
    _lock_ipc_chain(locked_header_name)
    doc = _load_locked_ipc_calculation(ipc_name)
    if str(doc.boq_header or "") != locked_header_name:
        frappe.throw(
            _("IPC header changed while waiting for locks; reload and retry."), frappe.ValidationError
        )
    _enforce_standalone_ipc_not_contract_bound(doc, "record_consultant_certification")
    if doc.status not in ("Submitted for Certification", "Consultant Signed — Pending Commercial Approval"):
        frappe.throw(
            _("Consultant certification can only be recorded after 'Submitted for Certification'."),
            frappe.ValidationError,
        )
    header = _verify_locked_header_scope(doc, user, expected_header=locked_header_name)
    governed_location = _recheck_governance_locked(
        header.get("name"), header.get("project"), pre_governed, action="consultant certification"
    )
    _verify_governed_ipc_source(doc, locking=True, compare_stored=True, governed=governed_location)
    assert_ipc_finance_verified(doc)
    finance_verified_hash = (doc.finance_verification_hash or "").strip()

    evidence = _resolve_certification_evidence(
        attached_doctype="IPC Calculation",
        attached_name=doc.name,
        certification_basis=certification_basis,
        owner_ipc_reference=owner_ipc_reference,
        owner_ipc_document=owner_ipc_document,
        consultant_certified_date=consultant_certified_date,
        external_certifier_name=external_certifier_name,
        external_certifier_role=external_certifier_role,
        external_certification_channel=external_certification_channel,
    )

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
        doc.certification_basis = evidence["certification_basis"]
        doc.owner_ipc_reference = evidence["owner_ipc_reference"] or None
        doc.owner_ipc_document = evidence["owner_ipc_document"]
        doc.owner_ipc_document_hash = evidence["owner_ipc_document_hash"]
        doc.consultant_certified_date = evidence["consultant_certified_date"]
        doc.external_certifier_name = evidence["external_certifier_name"]
        doc.external_certifier_role = evidence["external_certifier_role"]
        doc.external_certification_channel = evidence["external_certification_channel"]
        doc.consultant_recorded_by = user
        doc.consultant_recorded_on = str(now_datetime())
        if _compute_finance_verification_hash(doc) != finance_verified_hash:
            doc.finance_verified_by = None
            doc.finance_verified_on = None
            doc.finance_verification_hash = None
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
        if doc.get("deduction_lines"):
            _stamp_deduction_audit_actors(doc, owner_actor=user)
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
            doc.finance_verification_hash = _compute_finance_verification_hash(doc)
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
    locked_header_name = str(doc.boq_header or "")
    pre_governed = _lock_governed_location_evidence(locked_header_name, doc.project)
    _lock_ipc_chain(locked_header_name)
    doc = _load_locked_ipc_calculation(ipc_name)
    if str(doc.boq_header or "") != locked_header_name:
        frappe.throw(
            _("IPC header changed while waiting for locks; reload and retry."), frappe.ValidationError
        )
    _enforce_standalone_ipc_not_contract_bound(doc, "approve_ipc_commercial")
    header = _verify_locked_header_scope(doc, user, expected_header=locked_header_name)
    governed_location = _recheck_governance_locked(
        header.get("name"), header.get("project"), pre_governed, action="commercial approval"
    )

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
    if doc.finance_verified_by and user == doc.finance_verified_by:
        frappe.throw(
            _(
                "Segregation of Duties violation: Commercial Approver cannot be the Finance verifier for the same certificate."
            ),
            frappe.PermissionError,
        )
    if doc.qs_reconciled_by and user == doc.qs_reconciled_by:
        frappe.throw(
            _("Segregation of Duties violation: Commercial Approver cannot be the QS reconciler."),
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

    _verify_governed_ipc_source(doc, locking=True, compare_stored=True, governed=governed_location)
    assert_ipc_finance_verified(doc)
    pdf_sha = _validate_certification_evidence_on_approval(doc, attached_doctype="IPC Calculation")

    profile, tol_policy, adv_policy, init_ret, final_ret = _load_profile_and_policies(doc.boq_header)
    precision = cint(doc.rounding_precision_snapshot or profile.rounding_precision or 2)
    rounding_mode = doc.rounding_mode_snapshot or profile.rounding_mode or "ROUND_HALF_UP"
    tol_cfg = _tolerance_policy_dict(tol_policy)
    _enforce_ipc_items_ad04_before_approval(
        doc, tol_cfg=tol_cfg, precision=precision, rounding_mode=rounding_mode
    )
    validate_assisted_deduction_lines(doc)
    _assert_assisted_schedule_binding(doc, profile)
    if doc.get("deduction_lines"):
        _stamp_deduction_audit_actors(doc, owner_actor=doc.consultant_recorded_by, approved_actor=user)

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
        bridge["rows"],
        precision=precision,
        rounding_mode=rounding_mode,
        d03_invoice_base_amount=invoice_base_tax_adjustment_amount(doc),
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
        if pdf_sha:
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
    _consume_negative_supply_carry(doc, user)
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
    rows = current_boq_sql(
        """
        SELECT name
        FROM `tabIPC Contract Certificate`
        WHERE project = %s
          AND contract_reference = %s
          AND status IN ('Opening Locked', 'Commercial Approved')
        ORDER BY sequence_no DESC, creation DESC
        LIMIT 1 FOR UPDATE
        """,
        (project, contract_reference),
        as_dict=True,
    )
    if not rows:
        return None
    return frappe.get_doc("IPC Contract Certificate", rows[0].name, for_update=True)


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
    _append_fd11_snapshot_payload(payload, cert_doc)
    _append_deduction_snapshot_payload(payload, cert_doc)
    member_location_evidence = _contract_member_location_evidence(cert_doc.get("members"))
    if member_location_evidence:
        payload["member_location_evidence"] = member_location_evidence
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
    deduction_inputs: dict | None = None,
    deduction_overrides: dict | None = None,
    enforced_exceptions: list[str] | None = None,
    vat_segments: list[dict] | None = None,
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

    pre_governed_map = _lock_contract_location_evidence(ordered, project)
    _ordered, cert_rows = _lock_contract_certificate_chain(project, contract_ref, ordered)
    locked_headers = {}
    for hdr_name in ordered:
        locked_header = _read_locked_header(hdr_name)
        locked_headers[hdr_name] = locked_header
        if locked_header.get("status") != "Locked":
            frappe.throw(
                _("BOQ Header '{0}' must be Locked before contract certification.").format(hdr_name),
                frappe.ValidationError,
            )
        if str(locked_header.get("project") or "") != str(project or ""):
            frappe.throw(
                _("Member BOQ Header project changed while waiting for locks; reload and retry."),
                frappe.ValidationError,
            )
        _enforce_ipc_project_access(user, locked_header.get("project"), locked_header.get("name"))
    governed_map = _recheck_contract_governance_locked(
        ordered, project, pre_governed_map, action="Contract Certificate preparation"
    )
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
        prev_m_ipc = frappe.get_doc(
            "IPC Calculation", prev_member_by_hdr[hdr_name].ipc_calculation, for_update=True
        )
        m_doc, m_computed = _create_regular_ipc_doc_internal(
            user=user,
            header=locked_headers[hdr_name],
            prev_ipc=prev_m_ipc,
            ipc_period_start=ipc_period_start,
            ipc_period_end=ipc_period_end,
            cutoff_date=cutoff_date,
            committee_caps=(committee_caps_by_header or {}).get(hdr_name),
            cap_at_contract_qty=cap_at_contract_qty,
            supersedes_ipc=(supersedes_member_ipc_by_header or {}).get(hdr_name),
            ipc_number_override=(member_number_override_by_header or {}).get(hdr_name),
            sequence_no_override=sequence_no_override,
            governed_location=governed_map[hdr_name],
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

    assisted_ctx = None
    approved_period_net = period_net
    approved_cum_net = curr_cum_net_payable

    next_seq = sequence_no_override if sequence_no_override is not None else (cint(prev_cert.sequence_no) + 1)
    cert_number = certificate_number_override or f"IPCC-{project}-{contract_ref}-{next_seq:03d}"
    combined_manifest_hash = compute_canonical_sha256(member_manifest_hashes)
    eff_cutoff = getdate(cutoff_date or ipc_period_end).isoformat()

    if _is_assisted_deductions(lead_profile):
        assisted_ctx = _assisted_deduction_context(
            profile=lead_profile,
            prev_doc=prev_cert,
            base_rows=summary_rows,
            period_start=p_start.isoformat(),
            period_end=eff_cutoff,
            sequence_no=next_seq,
            cum_work_total=agg["cumulative_net_certified_work"],
            period_work_total=agg["period_net_certified_work"],
            prior_cum_work_total=agg["prior_cumulative_net_certified_work"],
            boq_headers=ordered,
            manual_inputs=deduction_inputs,
            overrides=deduction_overrides,
            enforced_exceptions=enforced_exceptions,
            vat_segments=vat_segments,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        final_rows = assisted_ctx["rows"]
        approved_period_net = assisted_ctx["net_period"]
        approved_cum_net = assisted_ctx["net_cum"]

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
                "system_calculated_net_payable": dec_str(approved_period_net),
                "submitted_net_payable": dec_str(approved_period_net),
                "owner_certified_net_payable": dec_str(approved_period_net),
                "approved_net_payable": dec_str(approved_period_net),
                "cumulative_prior_net_payable": dec_str(prior_cum_net_payable),
                "cumulative_current_net_payable": dec_str(approved_cum_net),
                "evidence_manifest_hash": combined_manifest_hash,
                "prepared_by": user,
                "valuation_rule_version": IPC_VALUATION_RULE_VERSION,
                "applied_adjustment_names_json": applied_cert_adj_json,
                "members": _member_rows_payload(member_docs),
                "financial_summary": final_rows,
            }
        )
        if assisted_ctx is not None:
            _stamp_assisted_deduction_fields(cert_doc, assisted_ctx)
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
    pre_governed_map = _lock_contract_location_evidence(ctx["ordered"], ctx["project"])
    _lock_contract_certificate_chain(cert_doc.project, cert_doc.contract_reference, ctx["ordered"])
    cert_doc, member_docs, _member_headers = _load_locked_contract_with_members(
        cert_name, ctx["ordered"], user, ctx["project"]
    )
    governed_map = _recheck_contract_governance_locked(
        ctx["ordered"], ctx["project"], pre_governed_map, action="Contract Certificate submission"
    )
    if cert_doc.status != "Draft":
        frappe.throw(_("Only Draft Contract Certificates can be submitted for certification."))
    if cint(cert_doc.is_opening_baseline) == 1:
        frappe.throw(_("Use lock_contract_opening_certificate for IPC-000."))
    for m_doc in member_docs:
        _verify_governed_ipc_source(
            m_doc,
            locking=True,
            compare_stored=True,
            governed=governed_map.get(m_doc.boq_header, False),
        )

    now_str = str(now_datetime())
    for m_doc in member_docs:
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
            m_doc.finance_verified_by = None
            m_doc.finance_verified_on = None
            m_doc.finance_verification_hash = None
            m_doc.submitted_net_payable = dec_str(to_decimal(m_doc.system_calculated_net_payable))
            for item_row in m_doc.items or ():
                item_row.submitted_cum_qty = dec_str(to_decimal(item_row.current_certified_cum_qty))
                item_row.submitted_value = dec_str(to_decimal(item_row.system_calculated_value))
            m_doc.save()

    with _contract_cert_transition_context(cert_doc.name):
        cert_doc.status = "Submitted for Certification"
        cert_doc.submitted_by = user
        cert_doc.submitted_on = now_str
        cert_doc.finance_verified_by = None
        cert_doc.finance_verified_on = None
        cert_doc.finance_verification_hash = None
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
    certification_basis: str | None = None,
    owner_ipc_reference: str | None = None,
    owner_ipc_document: str | None = None,
    consultant_certified_date: str | None = None,
    external_certifier_name: str | None = None,
    external_certifier_role: str | None = None,
    external_certification_channel: str | None = None,
    item_overrides_by_header: dict[str, list[dict]] | None = None,
    summary_overrides: list[dict] | None = None,
    net_override_reason_code: str | None = None,
    net_override_reason: str | None = None,
):
    """Record internal approval plus optional external evidence on multi-header Certificate (FD-17).

    Reconciles each member BOQ Header via ``_reconcile_ipc_items_from_overrides`` (preserving
    per-node ``reference_rate``), aggregates member totals via ``aggregate_contract_period_headers``,
    and applies VAT / Advance / Retentions ONCE at contract level.
    """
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
    pre_governed_map = _lock_contract_location_evidence(ctx["ordered"], ctx["project"])
    _lock_contract_certificate_chain(cert_doc.project, cert_doc.contract_reference, ctx["ordered"])
    cert_doc, member_docs, _member_headers = _load_locked_contract_with_members(
        cert_name, ctx["ordered"], user, ctx["project"]
    )
    governed_map = _recheck_contract_governance_locked(
        ctx["ordered"], ctx["project"], pre_governed_map, action="contract consultant certification"
    )
    if cert_doc.status not in (
        "Submitted for Certification",
        "Consultant Signed — Pending Commercial Approval",
    ):
        frappe.throw(
            _("Consultant certification can only be recorded after 'Submitted for Certification'."),
            frappe.ValidationError,
        )
    for m_doc in member_docs:
        _verify_governed_ipc_source(
            m_doc,
            locking=True,
            compare_stored=True,
            governed=governed_map.get(m_doc.boq_header, False),
        )

    assert_ipc_finance_verified(cert_doc, is_contract_cert=True)
    finance_verified_hash = (cert_doc.finance_verification_hash or "").strip()
    evidence = _resolve_certification_evidence(
        attached_doctype="IPC Contract Certificate",
        attached_name=cert_doc.name,
        certification_basis=certification_basis,
        owner_ipc_reference=owner_ipc_reference,
        owner_ipc_document=owner_ipc_document,
        consultant_certified_date=consultant_certified_date,
        external_certifier_name=external_certifier_name,
        external_certifier_role=external_certifier_role,
        external_certification_channel=external_certification_channel,
    )

    precision = cint(cert_doc.rounding_precision_snapshot or 2)
    rounding_mode = cert_doc.rounding_mode_snapshot or "ROUND_HALF_UP"
    ov_by_hdr = item_overrides_by_header or {}
    now_str = str(now_datetime())
    cert_date_iso = evidence["consultant_certified_date"]

    updated_member_docs = []
    orig_period_sum = ZERO
    var_period_sum = ZERO
    any_item_override_reasons = False

    for m_doc in member_docs:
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
            m_doc.certification_basis = evidence["certification_basis"]
            m_doc.owner_ipc_reference = evidence["owner_ipc_reference"] or None
            m_doc.owner_ipc_document = evidence["owner_ipc_document"]
            m_doc.owner_ipc_document_hash = evidence["owner_ipc_document_hash"]
            m_doc.consultant_certified_date = cert_date_iso
            m_doc.external_certifier_name = evidence["external_certifier_name"]
            m_doc.external_certifier_role = evidence["external_certifier_role"]
            m_doc.external_certification_channel = evidence["external_certification_channel"]
            m_doc.consultant_recorded_by = user
            m_doc.consultant_recorded_on = now_str
            m_doc.cumulative_gross_before_deductions = dec_str(rec["cum_gross_before"])
            m_doc.cumulative_progress_deductions = dec_str(rec["cum_progress_ded"])
            m_doc.cumulative_net_certified_work = dec_str(rec["cum_net_after"])
            m_doc.period_net_certified_work = dec_str(m_period_net)
            m_doc.owner_certified_net_payable = dec_str(m_period_net)
            m_doc.approved_net_payable = dec_str(m_period_net)
            m_doc.save()
        updated_member_docs.append(m_doc)
    member_docs = updated_member_docs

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
        cert_doc.certification_basis = evidence["certification_basis"]
        cert_doc.owner_ipc_reference = evidence["owner_ipc_reference"] or None
        cert_doc.owner_ipc_document = evidence["owner_ipc_document"]
        cert_doc.owner_ipc_document_hash = evidence["owner_ipc_document_hash"]
        cert_doc.consultant_certified_date = cert_date_iso
        cert_doc.external_certifier_name = evidence["external_certifier_name"]
        cert_doc.external_certifier_role = evidence["external_certifier_role"]
        cert_doc.external_certification_channel = evidence["external_certification_channel"]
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
        if cert_doc.get("deduction_lines"):
            _stamp_deduction_audit_actors(cert_doc, owner_actor=user)
        if _compute_finance_verification_hash(cert_doc, is_contract_cert=True) != finance_verified_hash:
            cert_doc.finance_verified_by = None
            cert_doc.finance_verified_on = None
            cert_doc.finance_verification_hash = None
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
            cert_doc.finance_verification_hash = _compute_finance_verification_hash(
                cert_doc, is_contract_cert=True
            )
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
    pre_governed_map = _lock_contract_location_evidence(ctx["ordered"], ctx["project"])
    _lock_contract_certificate_chain(cert_doc.project, cert_doc.contract_reference, ctx["ordered"])
    cert_doc, member_docs, _member_headers = _load_locked_contract_with_members(
        cert_name, ctx["ordered"], user, ctx["project"]
    )
    governed_map = _recheck_contract_governance_locked(
        ctx["ordered"], ctx["project"], pre_governed_map, action="Contract Certificate commercial approval"
    )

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
    if cert_doc.finance_verified_by and user == cert_doc.finance_verified_by:
        frappe.throw(
            _(
                "Segregation of Duties violation: Commercial Approver cannot be the Finance verifier for the same certificate."
            ),
            frappe.PermissionError,
        )
    if cert_doc.qs_reconciled_by and user == cert_doc.qs_reconciled_by:
        frappe.throw(
            _("Segregation of Duties violation: Commercial Approver cannot be the QS reconciler."),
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

    for m_doc in member_docs:
        _verify_governed_ipc_source(
            m_doc,
            locking=True,
            compare_stored=True,
            governed=governed_map.get(m_doc.boq_header, False),
        )
    assert_ipc_finance_verified(cert_doc, is_contract_cert=True)
    pdf_sha = _validate_certification_evidence_on_approval(
        cert_doc, attached_doctype="IPC Contract Certificate"
    )

    precision = cint(cert_doc.rounding_precision_snapshot or 2)
    rounding_mode = cert_doc.rounding_mode_snapshot or "ROUND_HALF_UP"

    for m_doc in member_docs:
        tol_policy = ctx["profiles"][m_doc.boq_header][1]
        _enforce_ipc_items_ad04_before_approval(
            m_doc,
            tol_cfg=_tolerance_policy_dict(tol_policy),
            precision=precision,
            rounding_mode=rounding_mode,
        )

    adv_pol, init_ret, final_ret = _load_contract_policies_from_cert(cert_doc)
    validate_assisted_deduction_lines(cert_doc)
    _assert_assisted_schedule_binding(cert_doc, ctx["profiles"][cert_doc.lead_boq_header][0])
    if cert_doc.get("deduction_lines"):
        _stamp_deduction_audit_actors(
            cert_doc, owner_actor=cert_doc.consultant_recorded_by, approved_actor=user
        )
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
        bridge["rows"],
        precision=precision,
        rounding_mode=rounding_mode,
        d03_invoice_base_amount=invoice_base_tax_adjustment_amount(cert_doc),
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
            if pdf_sha:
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
        if pdf_sha:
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
    _consume_negative_supply_carry(cert_doc, user)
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


def _row_value(row, field, default=None):
    return row.get(field, default) if hasattr(row, "get") else getattr(row, field, default)


def trace_ipc_evidence(source_doctype: str, source_name: str) -> dict:
    """Trace voucher/invoice/certificate to frozen BOQ item and villa evidence.

    Financial amounts remain at invoice/certificate level.  The trace never
    allocates cash to a villa.
    """
    user = _enforce_authenticated_active_user()
    if user != "Administrator" and not _has_explicit_role(
        user,
        IPC_PREPARER_ROLES
        | FINANCE_VERIFIER_ROLES
        | COMMERCIAL_APPROVER_ROLES
        | frozenset({"System Manager"}),
    ):
        frappe.throw(
            _("Not permitted to trace IPC evidence."),
            frappe.PermissionError,
        )
    allowed_sources = (
        "Payment Entry",
        "Sales Invoice",
        "IPC Contract Certificate",
        "IPC Calculation",
    )
    if source_doctype not in allowed_sources or not (source_name or "").strip():
        frappe.throw(_("Unsupported IPC evidence trace source."), frappe.ValidationError)
    source_name = source_name.strip()
    frappe.has_permission(source_doctype, "read", doc=source_name, user=user, throw=True)

    voucher_payload = None
    invoice_names: list[str] = []
    targets: list[tuple[str, str]] = []

    def _invoice_targets(si_name: str) -> list[tuple[str, str]]:
        si_doc = frappe.get_doc("Sales Invoice", si_name)
        frappe.has_permission("Sales Invoice", "read", doc=si_doc, user=user, throw=True)
        found = []
        for srow in si_doc.get("ipc_summary") or ():
            src_type = str(_row_value(srow, "source_certificate_type") or "").strip()
            cert_name = str(_row_value(srow, "ipc_contract_certificate") or "").strip()
            ipc_name = str(_row_value(srow, "ipc_calculation") or "").strip()
            if not src_type:
                if cert_name and not ipc_name:
                    src_type = "IPC Contract Certificate"
                elif ipc_name and not cert_name:
                    src_type = "IPC Calculation"
            if src_type == "IPC Contract Certificate":
                found.append((src_type, cert_name))
            elif src_type == "IPC Calculation":
                found.append((src_type, ipc_name))
        return found

    if source_doctype == "Payment Entry":
        doc = frappe.get_doc("Payment Entry", source_name)
        reference_rows = []
        for ref in doc.get("references") or ():
            if str(_row_value(ref, "reference_doctype") or "") != "Sales Invoice":
                continue
            ref_name = str(_row_value(ref, "reference_name") or "").strip()
            if not ref_name:
                continue
            reference_rows.append(
                {
                    "sales_invoice": ref_name,
                    "allocated_amount": dec_str(to_decimal(_row_value(ref, "allocated_amount"))),
                }
            )
            if ref_name not in invoice_names:
                invoice_names.append(ref_name)
        voucher_payload = {
            "doctype": "Payment Entry",
            "name": doc.get("name"),
            "posting_date": str(doc.get("posting_date") or ""),
            "paid_amount": dec_str(to_decimal(doc.get("paid_amount"))),
            "references": reference_rows,
        }
    elif source_doctype == "Sales Invoice":
        invoice_names = [source_name]
    else:
        targets.append((source_doctype, source_name))
        frappe.has_permission(source_doctype, "read", doc=source_name, user=user, throw=True)

    invoice_payloads = []
    for inv_name in invoice_names:
        si_doc = frappe.get_doc("Sales Invoice", inv_name)
        if not frappe.has_permission("Sales Invoice", "read", doc=si_doc, user=user):
            frappe.throw(_("Not permitted to trace IPC evidence."), frappe.PermissionError)
        found = _invoice_targets(inv_name)
        for target_type, target_name in found:
            if not target_name:
                continue
            target_doc = frappe.get_doc(target_type, target_name)
            if not frappe.has_permission(target_type, "read", doc=target_doc, user=user):
                frappe.throw(_("Not permitted to trace IPC evidence."), frappe.PermissionError)
        invoice_payloads.append(
            {
                "doctype": "Sales Invoice",
                "name": si_doc.get("name"),
                "docstatus": cint(si_doc.get("docstatus")),
                "posting_date": str(si_doc.get("posting_date") or ""),
                "grand_total": dec_str(to_decimal(si_doc.get("grand_total"))),
                "outstanding_amount": dec_str(to_decimal(si_doc.get("outstanding_amount"))),
                "certificates": [{"doctype": t, "name": n} for t, n in found],
            }
        )
        for target in found:
            if target not in targets:
                targets.append(target)

    def _certificate_trace(source_type: str, cert_name: str) -> dict:
        cert_doc = frappe.get_doc(source_type, cert_name)
        if not frappe.has_permission(source_type, "read", doc=cert_doc, user=user):
            frappe.throw(_("Not permitted to trace IPC evidence."), frappe.PermissionError)
        if source_type == "IPC Contract Certificate":
            member_docs = []
            for m_row in cert_doc.get("members") or ():
                m_name = str(_row_value(m_row, "ipc_calculation") or "").strip()
                if not m_name:
                    continue
                m_doc = frappe.get_doc("IPC Calculation", m_name)
                if not frappe.has_permission("IPC Calculation", "read", doc=m_doc, user=user):
                    frappe.throw(_("Not permitted to trace IPC evidence."), frappe.PermissionError)
                member_docs.append(m_doc)
        else:
            member_docs = [cert_doc]
        members_payload = []
        for m_doc in member_docs:
            items_payload = []
            for item_row in m_doc.get("items") or ():
                item_id = str(_row_value(item_row, "boq_item") or "")
                units = []
                for snap in m_doc.get("measurement_snapshots") or ():
                    if str(_row_value(snap, "boq_item") or "") != item_id:
                        continue
                    units.append(
                        {
                            "project_location": _row_value(snap, "project_location") or "",
                            "location_code_snapshot": _row_value(snap, "location_code_snapshot") or "",
                            "location_title_snapshot": _row_value(snap, "location_title_snapshot") or "",
                            "location_title_ar_snapshot": _row_value(snap, "location_title_ar_snapshot")
                            or "",
                            "location_villa_no_snapshot": _row_value(snap, "location_villa_no_snapshot")
                            or "",
                            "policy_version_snapshot": cint(_row_value(snap, "policy_version_snapshot")),
                            "measurement_mode_snapshot": _row_value(snap, "measurement_mode_snapshot") or "",
                            "unit_effective_planned_qty": dec_str(
                                to_decimal(_row_value(snap, "unit_effective_planned_qty"))
                            ),
                            "planned_qty": dec_str(to_decimal(_row_value(snap, "planned_qty"))),
                            "cum_accepted_qty": dec_str(to_decimal(_row_value(snap, "cum_accepted_qty"))),
                            "percent_complete": dec_str(to_decimal(_row_value(snap, "percent_complete"))),
                            "percent_retention": dec_str(to_decimal(_row_value(snap, "percent_retention"))),
                            "retention_is_explicit": cint(_row_value(snap, "retention_is_explicit")),
                            "reference_rate": dec_str(to_decimal(_row_value(snap, "reference_rate"))),
                            "wbs_path_snapshot": _row_value(snap, "wbs_path_snapshot") or "",
                            "measurement_line_ids": _canonical_snapshot_list(
                                _row_value(snap, "measurement_line_ids")
                            ),
                            "progress_measurement_ids": _canonical_snapshot_list(
                                _row_value(snap, "progress_measurement_ids")
                            ),
                            "source_response_hash": _row_value(snap, "source_response_hash") or "",
                            "evidence_manifest_hash": _row_value(snap, "evidence_manifest_hash") or "",
                        }
                    )
                items_payload.append(
                    {
                        "boq_item": item_id,
                        "approved_qty": dec_str(to_decimal(_row_value(item_row, "approved_qty"))),
                        "approved_value": dec_str(to_decimal(_row_value(item_row, "approved_value"))),
                        "unit_evidence": units,
                    }
                )
            members_payload.append(
                {
                    "boq_header": m_doc.get("boq_header") or "",
                    "ipc_calculation": m_doc.get("name"),
                    "approved_net_payable": dec_str(to_decimal(m_doc.get("approved_net_payable"))),
                    "approved_snapshot_sha256": m_doc.get("approved_snapshot_sha256") or "",
                    "items": items_payload,
                }
            )
        return {
            "doctype": source_type,
            "name": cert_doc.get("name"),
            "project": cert_doc.get("project") or "",
            "company": cert_doc.get("company") or "",
            "customer": cert_doc.get("customer") or "",
            "currency": cert_doc.get("currency") or "",
            "approved_net_payable": dec_str(to_decimal(cert_doc.get("approved_net_payable"))),
            "approved_snapshot_sha256": cert_doc.get("approved_snapshot_sha256") or "",
            "linked_sales_invoice": cert_doc.get("linked_sales_invoice") or "",
            "members": members_payload,
        }

    certificates_payload = []
    seen_targets = set()
    for source_type, cert_name in targets:
        key = (source_type, cert_name)
        if not cert_name or key in seen_targets:
            continue
        seen_targets.add(key)
        certificates_payload.append(_certificate_trace(source_type, cert_name))

    return {
        "source": {"doctype": source_doctype, "name": source_name},
        "voucher": voucher_payload,
        "invoices": invoice_payloads,
        "certificates": certificates_payload,
        "cash_attribution": "Invoice/certificate level only; no villa cash allocation",
    }
