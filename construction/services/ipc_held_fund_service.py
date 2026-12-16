"""Slice 3C stage-one held-fund pools, reservations and settlements (plan §6 / D-05).

Scope of this module
--------------------
* Generic per-contract pools for every releasable deduction rule in the applied Slice 3B
  schedule: opening booked balance, newly booked withholdings, settled releases/offsets,
  active reservations and certified-but-unbooked.
* Cash releases and documented defect offsets, including a cash/forfeiture split.
* Native balanced ``Journal Entry`` settlement against the pool receivable.  A Payment
  Entry cannot post a release against a non-invoice asset receivable without inventing a
  party/invoice allocation, so it is deliberately not used.  No revenue invoice is
  created by a release.
* Reservations are approved once under a pool row lock and consumed once by the posted
  voucher.  Cancelling an unpaid approval frees the reservation.  Cancelling the posted
  voucher (native reversal) restores the receivable and reopens the reservation when the
  approval still stands.
* Booked holds come from validated posted Option-1 settlement vouchers, not from IPC
  certification.  Opening balances must reconcile to the GL at the cutover date; a
  manual historical balance is first represented by a Finance-reviewable opening entry
  and then verified, so prior receipts/additions are never counted twice.

Stage two (bank facilities, guarantees, margin and cash against a retention LG) is not
imported or exposed here.  ``STAGE_TWO_PATHS`` in ``ipc_held_funds`` fails closed if a
caller tries to select it.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import cint, getdate, now_datetime, nowdate

from construction.services import ipc_held_funds as hf
from construction.services.feature_flags import is_enabled
from construction.services.ipc_engine import ZERO, compute_canonical_sha256, dec_str, to_decimal
from construction.services.ipc_service import (
    COMMERCIAL_APPROVER_ROLES,
    FINANCE_VERIFIER_ROLES,
    IPC_PREPARER_ROLES,
    _approved_chain,
    _enforce_authenticated_active_user,
    _enforce_ipc_project_access,
    _has_explicit_role,
    _is_assisted_deductions,
    _rule_schedule_payload,
    _verify_approved_snapshot_hash,
)
from construction.services.ipc_settlement import (
    _account_snapshot,
    _component_caps,
    _current_get_value,
    _current_sql,
    _load_account_profile,
    _parse_allocation_token,
    _parse_rule_token,
    _posted_invoice_state,
    _tolerance,
)
from construction.services.quantity_revisions import (
    compute_file_sha256,
    validate_private_pdf_attachment,
)

POOL_DOCTYPE = "Contract Held-Fund Pool"
RELEASE_DOCTYPE = "Contract Held-Fund Release"
CUTOVER_DOCTYPE = "Contract Deduction Cutover"
DEDUCTION_TYPE_DOCTYPE = "Contract Deduction Type"
JOURNAL_ENTRY = "Journal Entry"

PREPARER_ROLES = frozenset(IPC_PREPARER_ROLES | FINANCE_VERIFIER_ROLES)
POOL_CREATOR_ROLES = frozenset({"Accounts Manager", "System Manager"})
POOL_VERIFIER_ROLES = frozenset(FINANCE_VERIFIER_ROLES)
SETTLEMENT_ROLES = frozenset(FINANCE_VERIFIER_ROLES)

RELEASE_TOKEN = "HELD-FUND-RELEASE::"
OPENING_SOURCE = "GL Reconciliation"
DEFAULT_OFFSET_COMPONENTS = (
    "Penalty / Liquidated Damages",
    "Other Deductions / Additions",
)

_POOL_GUARD: ContextVar[str | None] = ContextVar("held_fund_pool_guard", default=None)
_RELEASE_GUARD: ContextVar[str | None] = ContextVar("held_fund_release_guard", default=None)
_RELEASE_SETTLEMENT_GUARD: ContextVar[str | None] = ContextVar(
    "held_fund_release_settlement_guard", default=None
)
_RELEASE_REVERSAL_GUARD: ContextVar[str | None] = ContextVar("held_fund_release_reversal_guard", default=None)


@contextmanager
def _pool_guard(name: str):
    token = _POOL_GUARD.set(name)
    try:
        yield
    finally:
        _POOL_GUARD.reset(token)


@contextmanager
def _release_guard(name: str):
    token = _RELEASE_GUARD.set(name)
    try:
        yield
    finally:
        _RELEASE_GUARD.reset(token)


@contextmanager
def _settlement_guard(name: str):
    token = _RELEASE_SETTLEMENT_GUARD.set(name)
    try:
        yield
    finally:
        _RELEASE_SETTLEMENT_GUARD.reset(token)


@contextmanager
def _reversal_guard(name: str):
    token = _RELEASE_REVERSAL_GUARD.set(name)
    try:
        yield
    finally:
        _RELEASE_REVERSAL_GUARD.reset(token)


def is_pool_guard(name: str | None) -> bool:
    return bool(name and _POOL_GUARD.get() == name)


def is_release_guard(name: str | None) -> bool:
    return bool(name and _RELEASE_GUARD.get() == name)


def is_release_settlement_guard(name: str | None) -> bool:
    return bool(name and _RELEASE_SETTLEMENT_GUARD.get() == name)


def is_release_reversal_guard(name: str | None) -> bool:
    return bool(name and _RELEASE_REVERSAL_GUARD.get() == name)


def _require_role(user: str, roles: frozenset[str], label: str) -> None:
    if not _has_explicit_role(user, roles):
        frappe.throw(_("Not permitted to {0}.").format(label), frappe.PermissionError)


def _require_finance(user: str, label: str) -> None:
    _require_role(user, FINANCE_VERIFIER_ROLES, label)


def _current_user() -> str:
    return _enforce_authenticated_active_user()


def _stream_filter(seed) -> dict:
    filters = {
        "company": seed.get("company"),
        "project": seed.get("project"),
        "receivable_account": seed.get("receivable_account"),
        "cost_center": seed.get("cost_center") or "",
        "status": ["in", ("Draft Opening", "Active")],
    }
    if seed.get("commercial_profile"):
        filters["commercial_profile"] = seed.get("commercial_profile")
    return filters


def _stream_pool_names(seed) -> list[str]:
    names = frappe.get_all(
        POOL_DOCTYPE,
        filters=_stream_filter(seed),
        pluck="name",
        order_by="name asc",
        ignore_permissions=True,
    )
    return sorted({name for name in (names or ()) if name})


def _pool_stream(pool, *, current: bool = False) -> list:
    """Return every live pool on the same GL stream, in stable name order."""
    names = _stream_pool_names(pool)
    if pool.name not in names:
        names = sorted({*names, pool.name})
    return [frappe.get_doc(POOL_DOCTYPE, name, for_update=current) for name in names] or [pool]


def _lock_pool(pool_name: str):
    if not pool_name:
        frappe.throw(_("A held-fund pool is required."), frappe.ValidationError)
    seed = frappe.db.get_value(
        POOL_DOCTYPE,
        pool_name,
        ["company", "project", "receivable_account", "cost_center", "commercial_profile"],
        as_dict=True,
    )
    if not seed:
        frappe.throw(_("Held-Fund Pool {0} does not exist.").format(pool_name), frappe.ValidationError)
    # Lock the whole GL stream in one deterministic order.  Two releasable rules of the
    # same contract may share an account/cost center, and their balances must be read
    # together or two releases could each spend the same remaining funds.
    for name in _stream_pool_names(seed) or [pool_name]:
        _current_sql(
            f"SELECT `name` FROM `tab{POOL_DOCTYPE}` WHERE `name` = %s FOR UPDATE NOWAIT",
            name,
            as_dict=False,
        )
    # A locking read must supply the document fields; an ordinary ``get_doc`` would reuse the
    # REPEATABLE READ snapshot captured before this lock.
    pool = frappe.get_doc(POOL_DOCTYPE, pool_name, for_update=True)
    if (
        (pool.receivable_account or "") != (seed.get("receivable_account") or "")
        or (pool.cost_center or "") != (seed.get("cost_center") or "")
        or (pool.project or "") != (seed.get("project") or "")
        or (pool.commercial_profile or "") != (seed.get("commercial_profile") or "")
    ):
        frappe.throw(
            _("The held-fund pool stream changed concurrently. Retry the operation."),
            frappe.ValidationError,
        )
    _enforce_pool_scope(pool)
    return pool


def _lock_release_after_pool(release_name: str):
    """Lock a release only after its pool, using current reads in a deterministic order.

    The pre-lock read discovers only the pool name; the pool is locked first, then the
    release, and the release is re-read under its own lock.  A concurrent pool move is
    detected rather than trusted from the stale discovery row.
    """
    discovered_pool = frappe.db.get_value(RELEASE_DOCTYPE, release_name, "pool")
    if not discovered_pool:
        frappe.throw(_("Held-Fund Release {0} does not exist.").format(release_name))
    pool = _lock_pool(discovered_pool)
    rows = _current_sql(
        f"SELECT `name` FROM `tab{RELEASE_DOCTYPE}` WHERE `name` = %s FOR UPDATE NOWAIT",
        release_name,
        as_dict=False,
    )
    if not rows:
        frappe.throw(_("Held-Fund Release {0} does not exist.").format(release_name))
    release = frappe.get_doc(RELEASE_DOCTYPE, release_name, for_update=True)
    _normalize_release_money(release)
    if release.pool != pool.name:
        frappe.throw(_("The release pool changed concurrently. Retry the operation."), frappe.ValidationError)
    return pool, release


def _enforce_pool_scope(pool) -> None:
    user = _current_user()
    _enforce_ipc_project_access(user, pool.project, pool.boq_header)


def _enforce_release_scope(release) -> None:
    user = _current_user()
    _enforce_ipc_project_access(user, release.project, release.boq_header)


# ---------------------------------------------------------------------------
# Account and schedule resolution
# ---------------------------------------------------------------------------


def _company_currency(company: str) -> str:
    currency = frappe.db.get_value("Company", company, "default_currency")
    if not currency:
        frappe.throw(_("Company '{0}' has no default currency.").format(company))
    return str(currency)


def _rule_deduction_type(rule) -> object:
    name = (rule.get("deduction_type") or "").strip()
    if not name or not frappe.db.exists(DEDUCTION_TYPE_DOCTYPE, name):
        frappe.throw(
            _("Releasable rule '{0}' has no valid Contract Deduction Type.").format(rule.get("rule_code")),
            frappe.ValidationError,
        )
    return frappe.get_doc(DEDUCTION_TYPE_DOCTYPE, name)


def _account_currency(snapshot) -> str:
    return str(snapshot.get("account_currency") or "")


def _assert_pool_account(account: str, company: str, company_currency: str) -> dict:
    snapshot = _account_snapshot(account)
    if not snapshot:
        frappe.throw(_("Pool receivable account '{0}' does not exist.").format(account))
    if (snapshot.get("company") or "") != company:
        frappe.throw(_("Pool receivable account '{0}' belongs to another company.").format(account))
    if cint(snapshot.get("is_group")):
        frappe.throw(_("Pool receivable account '{0}' is a group account.").format(account))
    if (snapshot.get("account_type") or "") in ("Bank", "Cash"):
        frappe.throw(_("Pool receivable account '{0}' cannot be a bank/cash account.").format(account))
    root_type = frappe.db.get_value("Account", account, "root_type")
    if root_type != "Asset":
        frappe.throw(_("Pool receivable account '{0}' must be an Asset account.").format(account))
    if _account_currency(snapshot) not in ("", company_currency):
        frappe.throw(
            _(
                "Stage-one held-fund settlement requires a company-currency pool account; '{0}' is {1}."
            ).format(account, _account_currency(snapshot)),
            frappe.ValidationError,
        )
    return snapshot


def _account_requires_party(snapshot) -> bool:
    """An ERPNext Receivable/Payable account requires a matching party on every GL row."""
    return (snapshot.get("account_type") or "") in ("Receivable", "Payable")


def _project_cost_center(profile) -> str:
    if (profile.get("cost_center") or "").strip():
        return profile.cost_center.strip()
    if not profile.get("project"):
        return ""
    return (frappe.db.get_value("Project", profile.project, "cost_center") or "").strip()


def _assert_bank_account(account: str, company: str, company_currency: str) -> dict:
    snapshot = _account_snapshot(account)
    if not snapshot:
        frappe.throw(_("Bank/cash account '{0}' does not exist.").format(account))
    if (snapshot.get("company") or "") != company:
        frappe.throw(_("Bank/cash account '{0}' belongs to another company.").format(account))
    if cint(snapshot.get("is_group")):
        frappe.throw(_("Bank/cash account '{0}' is a group account.").format(account))
    if (snapshot.get("account_type") or "") not in ("Bank", "Cash"):
        frappe.throw(_("Account '{0}' is not a Bank or Cash account.").format(account))
    if _account_currency(snapshot) not in ("", company_currency):
        frappe.throw(
            _(
                "Stage-one held-fund cash release requires a company-currency bank account; '{0}' is {1}."
            ).format(account, _account_currency(snapshot)),
            frappe.ValidationError,
        )
    return snapshot


def _resolve_mapped_account(profile_name: str, component: str, company: str) -> tuple[str, str]:
    profile = frappe.get_doc("Contract Commercial Profile", profile_name)
    account_profile, _mapping = _load_account_profile(company)
    for row in account_profile.get("accounts") or ():
        if (row.get("component_type") or "").strip() == component:
            account = (row.get("account") or "").strip()
            if account:
                return account, (row.get("cost_center") or "").strip()
    frappe.throw(
        _("No Finance-approved GL account is mapped for component '{0}'.").format(component),
        frappe.ValidationError,
    )


def _resolve_pool_account(profile, rule, company_currency: str) -> tuple[str, str]:
    """Resolve the pool GL account from the Slice 3A component mapping.

    The pool must post to the same Finance-approved account the 3A booking path uses.
    A rule-level ``gl_account_override`` is accepted only when it equals that mapping;
    otherwise bookings and the pool would live on different GL streams.  A wildcard
    (empty) cost center is refused: it would let one pool claim every project cost center.
    """
    mapped, mapped_cost_center = _resolve_mapped_account(
        profile.name, rule.get("summary_bucket"), profile.company
    )
    override = (rule.get("gl_account_override") or "").strip()
    if override and override != mapped:
        frappe.throw(
            _(
                "Rule '{0}' overrides the GL account to '{1}', but Slice 3A books component '{2}' to '{3}'. Align the override with the Finance-approved component mapping first."
            ).format(
                rule.get("rule_code"),
                override,
                rule.get("summary_bucket"),
                mapped,
            ),
            frappe.ValidationError,
        )
    _assert_pool_account(mapped, profile.company, company_currency)
    cost_center = (
        (mapped_cost_center or "").strip()
        or (rule.get("cost_center") or "").strip()
        or _project_cost_center(profile)
    )
    if not cost_center:
        frappe.throw(
            _(
                "Held-fund pool for rule '{0}' needs an explicit cost center on the account mapping or project; a wildcard cost center is not allowed."
            ).format(rule.get("rule_code")),
            frappe.ValidationError,
        )
    return mapped, cost_center


def _assert_offset_account(account: str, profile_name: str, company: str, company_currency: str) -> None:
    allowed = set()
    for component in DEFAULT_OFFSET_COMPONENTS:
        try:
            mapped, _cost_center = _resolve_mapped_account(profile_name, component, company)
        except Exception:
            continue
        allowed.add(mapped)
    if account not in allowed:
        frappe.throw(
            _(
                "Offset account '{0}' is not the Finance-approved Penalty / Other Deductions contra account."
            ).format(account),
            frappe.ValidationError,
        )
    snapshot = _account_snapshot(account)
    if not snapshot or (snapshot.get("company") or "") != company or cint(snapshot.get("is_group")):
        frappe.throw(_("Offset account '{0}' is not a valid company account.").format(account))
    if (snapshot.get("account_type") or "") in ("Bank", "Cash", "Receivable", "Payable"):
        frappe.throw(
            _("Offset account '{0}' cannot be a bank, cash, receivable or payable account.").format(account)
        )
    if _account_currency(snapshot) not in ("", company_currency):
        frappe.throw(_("Offset account '{0}' must use the company currency.").format(account))


# ---------------------------------------------------------------------------
# GL and booking evidence
# ---------------------------------------------------------------------------


def _gl_rows(pool, as_of_date: str | None = None, *, current: bool = False) -> list[dict]:
    cost_center = (pool.get("cost_center") or "").strip()
    if not cost_center:
        frappe.throw(
            _("A held-fund pool needs a concrete cost center before its GL can be reconciled."),
            frappe.ValidationError,
        )
    snapshot = _account_snapshot(pool.receivable_account) or {}
    party_clause = ""
    party_values: tuple = ()
    if _account_requires_party(snapshot):
        party_clause = " AND gl.party_type = %s AND gl.party = %s"
        party_values = ("Customer", pool.customer)
    suffix = " FOR UPDATE" if current else ""
    query = f"""
        SELECT gl.name, gl.voucher_type, gl.voucher_no, gl.voucher_detail_no, gl.account,
               gl.debit, gl.credit, gl.debit_in_account_currency, gl.credit_in_account_currency,
               gl.account_currency, gl.posting_date, gl.project, gl.cost_center,
               gl.party_type, gl.party, gl.against, gl.is_cancelled
        FROM `tabGL Entry` gl
        WHERE gl.company = %s
          AND gl.account = %s
          AND gl.project = %s
          AND gl.cost_center = %s
          AND gl.is_cancelled = 0{party_clause}
          AND (%s IS NULL OR gl.posting_date <= %s)
        ORDER BY gl.posting_date ASC, gl.voucher_type ASC, gl.voucher_no ASC, gl.name ASC{suffix}
    """
    cutoff = getdate(as_of_date) if as_of_date else None
    values = (
        pool.company,
        pool.receivable_account,
        pool.project,
        cost_center,
        *party_values,
        cutoff,
        cutoff,
    )
    runner = _current_sql if current else frappe.db.sql
    return runner(query, values, as_dict=True)


def _gl_delta(row) -> Decimal:
    return to_decimal(row.get("debit")) - to_decimal(row.get("credit"))


def _gl_net(rows, cutoff=None) -> Decimal:
    total = ZERO
    for row in rows:
        if cutoff and getdate(row.get("posting_date")) > getdate(cutoff):
            continue
        total += _gl_delta(row)
    return total


def _booking_invoice(si, pool) -> tuple[str, str]:
    if not si or cint(si.get("docstatus")) != 1:
        raise hf.HeldFundError("booking_invoice", "Booking invoice is not submitted.")
    if (si.get("company") or "") != pool.company:
        raise hf.HeldFundError("booking_invoice", "Booking invoice company does not match the pool.")
    if (si.get("customer") or "") != pool.customer:
        raise hf.HeldFundError("booking_invoice", "Booking invoice customer does not match the pool.")
    if (si.get("project") or "") and si.project != pool.project:
        raise hf.HeldFundError("booking_invoice", "Booking invoice project does not match the pool.")
    if (si.get("currency") or "") != pool.currency:
        raise hf.HeldFundError("booking_invoice", "Booking invoice currency does not match the pool.")
    summaries = list(si.get("ipc_summary") or ())
    if len(summaries) != 1:
        raise hf.HeldFundError(
            "booking_invoice", "Booking invoice does not carry exactly one IPC summary row."
        )
    srow = summaries[0]
    source_type = (srow.get("source_certificate_type") or "").strip()
    target_name = (srow.get("ipc_contract_certificate") or srow.get("ipc_calculation") or "").strip()
    if not source_type or not target_name:
        raise hf.HeldFundError("booking_invoice", "IPC summary row lacks its certificate identity.")
    if source_type not in ("IPC Calculation", "IPC Contract Certificate"):
        raise hf.HeldFundError("booking_invoice", "Unsupported IPC summary source type.")
    target = frappe.get_doc(source_type, target_name)
    if cint(target.get("is_opening_baseline")):
        raise hf.HeldFundError("booking_invoice", "An opening baseline cannot book a held fund.")
    if target.status != "Commercial Approved":
        raise hf.HeldFundError("booking_invoice", "Booking certificate is not commercially approved.")
    profile_name = (
        target.get("lead_commercial_profile")
        if source_type == "IPC Contract Certificate"
        else target.get("commercial_profile")
    )
    if (profile_name or "") != pool.commercial_profile:
        raise hf.HeldFundError("booking_invoice", "Booking certificate belongs to another contract.")
    verified = _verify_approved_snapshot_hash(
        target, is_contract_cert=(source_type == "IPC Contract Certificate")
    )
    if not verified or (target.get("approved_snapshot_sha256") or "") != verified:
        raise hf.HeldFundError("booking_invoice", "Booking certificate approval hash does not verify.")
    if (srow.get("approved_snapshot_sha256") or "") != verified:
        raise hf.HeldFundError("booking_invoice", "Invoice IPC summary hash does not match the certificate.")
    return source_type, target.name


def _only_settlement_component(cert_doc, precision: int) -> str | None:
    caps = _component_caps(cert_doc, precision)
    if len(caps) == 1:
        return next(iter(caps))
    return None


def _invoice_component_caps(invoice: str, pool) -> dict:
    si = frappe.get_doc("Sales Invoice", invoice)
    source_type, target_name = _booking_invoice(si, pool)
    target = frappe.get_doc(source_type, target_name)
    precision = cint(
        frappe.db.get_value("Contract Commercial Profile", pool.commercial_profile, "rounding_precision") or 2
    )
    return _component_caps(target, precision)


def _rule_period_cap(cert_doc, rule_code: str, component: str, precision: int) -> Decimal | None:
    """Approved period amount for one rule, or the component cap for legacy schedules."""
    lines = list(cert_doc.get("deduction_lines") or ())
    if lines:
        for line in lines:
            if (line.get("rule_code") or "").strip() == rule_code:
                return to_decimal(line.get("period_approved_amount"))
        return None
    caps = _component_caps(cert_doc, precision)
    return caps.get(component)


def _assert_booked_component(
    cert_doc,
    pool,
    amount: Decimal,
    rule_code: str | None,
    precision: int,
    *,
    posted_before: Decimal = ZERO,
) -> None:
    if amount <= ZERO:
        raise hf.HeldFundError("booking_voucher", "A held-fund booking must be a positive withholding.")
    cap = _rule_period_cap(cert_doc, rule_code or pool.rule_code, pool.summary_bucket, precision)
    if cap is None:
        raise hf.HeldFundError(
            "booking_voucher", "The certificate has no approved detail for this held-fund rule."
        )
    # A certificate's rule amount is a cap for the whole rule, not per voucher.  Two posted
    # payments against the same certificate (or two rows in a shared GL stream) must not
    # each pass the cap independently and together exceed the approved amount.
    if to_decimal(posted_before) + amount > cap + _tolerance(precision):
        raise hf.HeldFundError(
            "booking_voucher",
            "Cumulative booked amounts exceed the approved detail for this held-fund rule.",
        )


def _voucher_invoice_refs(voucher_type: str, voucher_no: str) -> set[str]:
    try:
        if voucher_type == "Payment Entry":
            pe = frappe.get_doc("Payment Entry", voucher_no)
            return {
                (ref.get("reference_name") or "").strip()
                for ref in (pe.get("references") or ())
                if (ref.get("reference_doctype") or "") == "Sales Invoice"
            }
        if voucher_type == "Journal Entry":
            je = frappe.get_doc("Journal Entry", voucher_no)
            return {
                (row.get("reference_name") or "").strip()
                for row in (je.get("accounts") or ())
                if (row.get("reference_type") or "") == "Sales Invoice"
            }
    except Exception:
        return set()
    return set()


def _rule_posted_booked_total(
    pool,
    invoice: str,
    rule_code: str,
    *,
    exclude_voucher: tuple[str, str] | None = None,
) -> Decimal:
    """Sum the already-posted bookings of this rule on this certificate.

    The calculation deliberately re-reads GL rows and their allocation detail rather than
    trusting a single voucher row.  It mirrors ``_classify_gl_row`` attribution without
    calling it (which would recurse back through ``_assert_booked_component``).
    """
    rule = (rule_code or "").strip()
    target_invoice = (invoice or "").strip()
    if not rule or not target_invoice:
        return ZERO
    stream = _pool_stream(pool)
    sibling_count = max(0, len(stream) - 1)
    total = ZERO
    for row in _gl_rows(pool):
        voucher_type = (row.get("voucher_type") or "").strip()
        voucher_no = (row.get("voucher_no") or "").strip()
        if voucher_type not in ("Payment Entry", "Journal Entry") or not voucher_no:
            continue
        if exclude_voucher and (voucher_type, voucher_no) == exclude_voucher:
            continue
        if voucher_type == JOURNAL_ENTRY:
            try:
                if _find_release_token(frappe.get_doc(JOURNAL_ENTRY, voucher_no)):
                    continue
            except Exception:
                continue
        detail = _booking_detail_text(voucher_type, row)
        token = _parse_rule_token(detail)
        if token:
            if token != rule:
                continue
        else:
            # Without rule detail only a single-pool stream keeps the legacy component
            # token; a shared stream is ambiguous and is treated as unclassified.
            _row_invoice, component = _parse_allocation_token(detail)
            if not component or component != pool.summary_bucket or sibling_count > 0:
                continue
        row_invoice, _component = _parse_allocation_token(detail)
        if row_invoice:
            if row_invoice != target_invoice:
                continue
        else:
            refs = _voucher_invoice_refs(voucher_type, voucher_no)
            if refs != {target_invoice}:
                continue
        total += _gl_delta(row)
    return total


def _pe_booking(invoice_hint, component_hint, detail, pool, *, precision=2, current=False) -> Decimal:
    pe = frappe.get_doc("Payment Entry", detail.get("voucher_no"), for_update=current)
    if cint(pe.get("docstatus")) != 1:
        raise hf.HeldFundError("booking_voucher", "Payment Entry is not submitted.")
    if (pe.get("company") or "") != pool.company:
        raise hf.HeldFundError("booking_voucher", "Payment Entry company does not match the pool.")
    if (pe.get("party_type") or "") != "Customer" or (pe.get("party") or "") != pool.customer:
        raise hf.HeldFundError("booking_voucher", "Payment Entry party does not match the pool.")
    if (pe.get("project") or "") and pe.project != pool.project:
        raise hf.HeldFundError("booking_voucher", "Payment Entry project does not match the pool.")
    deduction = _pe_deduction_row_for_gl(pe, detail)
    if deduction is None or (deduction.get("account") or "") != pool.receivable_account:
        raise hf.HeldFundError("booking_voucher", "Deduction row is not the pool receivable account.")
    if cint(deduction.get("is_exchange_gain_loss")):
        raise hf.HeldFundError("booking_voucher", "Exchange gain/loss is not a held-fund booking.")
    row_invoice, component = _parse_allocation_token(deduction.get("description"))
    rule_code = _parse_rule_token(deduction.get("description"))
    invoice = (row_invoice or invoice_hint or "").strip()
    refs = {
        (ref.get("reference_name") or "").strip()
        for ref in (pe.get("references") or ())
        if (ref.get("reference_doctype") or "") == "Sales Invoice"
    }
    if not invoice:
        if len(refs) != 1:
            raise hf.HeldFundError("booking_voucher", "Payment Entry does not identify one IPC invoice.")
        invoice = next(iter(refs))
    if invoice not in refs:
        raise hf.HeldFundError("booking_voucher", "Payment Entry does not reference the booking invoice.")
    caps = _invoice_component_caps(invoice, pool)
    resolved_component = (component or component_hint or "").strip()
    if not resolved_component:
        resolved_component = (
            _only_settlement_component(frappe.get_doc(*_booking_target(invoice, pool)), precision) or ""
        )
    if resolved_component != pool.summary_bucket:
        raise hf.HeldFundError("booking_voucher", "Deduction component does not match this pool.")
    if pool.summary_bucket not in caps:
        raise hf.HeldFundError("booking_voucher", "Certificate has no cap for this pool component.")
    if rule_code and rule_code != pool.rule_code:
        raise hf.HeldFundError("booking_voucher", "Deduction rule detail does not match this pool.")
    target = frappe.get_doc(*_booking_target(invoice, pool))
    amount = to_decimal(deduction.get("amount"))
    posted = _rule_posted_booked_total(
        pool,
        invoice,
        rule_code or pool.rule_code,
        exclude_voucher=("Payment Entry", pe.name),
    )
    _assert_booked_component(target, pool, amount, rule_code, precision, posted_before=posted)
    state = _posted_invoice_state(invoice, pool.company, current=current)
    pair = ("Payment Entry", pe.name)
    if pair not in state.get("active_positive_pairs", set()):
        raise hf.HeldFundError(
            "booking_voucher",
            "Payment Entry has no active positive posted Payment Ledger allocation for this invoice.",
        )
    return amount


def _booking_target(invoice: str, pool) -> tuple[str, str]:
    si = frappe.get_doc("Sales Invoice", invoice)
    return _booking_invoice(si, pool)


def _je_booking(invoice_hint, component_hint, detail, pool, *, precision=2, current=False) -> Decimal:
    je = frappe.get_doc("Journal Entry", detail.get("voucher_no"), for_update=current)
    if cint(je.get("docstatus")) != 1:
        raise hf.HeldFundError("booking_voucher", "Journal Entry is not submitted.")
    if (je.get("company") or "") != pool.company:
        raise hf.HeldFundError("booking_voucher", "Journal Entry company does not match the pool.")
    account_row = None
    for row in je.get("accounts") or ():
        if (row.get("name") or "") == (detail.get("voucher_detail_no") or "") and (
            row.get("account") or ""
        ) == pool.receivable_account:
            account_row = row
            break
    if account_row is None:
        matches = [
            row for row in (je.get("accounts") or ()) if (row.get("account") or "") == pool.receivable_account
        ]
        if len(matches) == 1:
            account_row = matches[0]
    if account_row is None:
        raise hf.HeldFundError("booking_voucher", "Journal Entry row is not the pool receivable account.")
    row_invoice, component = _parse_allocation_token(account_row.get("user_remark"))
    rule_code = _parse_rule_token(account_row.get("user_remark"))
    invoice = (row_invoice or invoice_hint or "").strip()
    if not invoice:
        refs = {
            (row.get("reference_name") or "").strip()
            for row in (je.get("accounts") or ())
            if (row.get("reference_type") or "") == "Sales Invoice"
        }
        if len(refs) != 1:
            raise hf.HeldFundError("booking_voucher", "Journal Entry does not identify one IPC invoice.")
        invoice = next(iter(refs))
    caps = _invoice_component_caps(invoice, pool)
    resolved_component = (component or component_hint or "").strip()
    if not resolved_component:
        resolved_component = (
            _only_settlement_component(frappe.get_doc(*_booking_target(invoice, pool)), precision) or ""
        )
    if resolved_component != pool.summary_bucket:
        raise hf.HeldFundError("booking_voucher", "Journal Entry component does not match this pool.")
    if pool.summary_bucket not in caps:
        raise hf.HeldFundError("booking_voucher", "Certificate has no cap for this pool component.")
    if rule_code and rule_code != pool.rule_code:
        raise hf.HeldFundError("booking_voucher", "Journal Entry rule detail does not match this pool.")
    target = frappe.get_doc(*_booking_target(invoice, pool))
    amount = to_decimal(account_row.get("debit_in_account_currency")) - to_decimal(
        account_row.get("credit_in_account_currency")
    )
    posted = _rule_posted_booked_total(
        pool,
        invoice,
        rule_code or pool.rule_code,
        exclude_voucher=("Journal Entry", je.name),
    )
    _assert_booked_component(target, pool, amount, rule_code, precision, posted_before=posted)
    state = _posted_invoice_state(invoice, pool.company, current=current)
    pair = ("Journal Entry", je.name)
    if pair not in state.get("active_positive_pairs", set()):
        raise hf.HeldFundError(
            "booking_voucher",
            "Journal Entry has no active positive posted Payment Ledger allocation for this invoice.",
        )
    return amount


def _release_settlement_index(
    pool, *, current: bool = False, pool_names: list[str] | None = None
) -> dict[tuple[str, str], object]:
    names = tuple(sorted({*(pool_names or ()), pool.name}))
    placeholders = ", ".join(["%s"] * len(names))
    suffix = " FOR UPDATE" if current else ""
    query = f"""
        SELECT `name`, `pool`, `settlement_voucher_type`, `settlement_voucher_no`, `settlement_state`
        FROM `tab{RELEASE_DOCTYPE}`
        WHERE `pool` IN ({placeholders}) AND IFNULL(`settlement_voucher_no`, '') != ''
        ORDER BY `name` ASC{suffix}
    """
    runner = _current_sql if current else frappe.db.sql
    rows = runner(query, names, as_dict=True)
    index = {}
    for row in rows or ():
        key = (
            (row.get("settlement_voucher_type") or "").strip(),
            (row.get("settlement_voucher_no") or "").strip(),
        )
        if key[0] and key[1]:
            index[key] = row
    return index


def _bucket_sibling_count(pool) -> int:
    """Number of live pools that could claim the same account/bucket stream."""
    rows = frappe.get_all(
        POOL_DOCTYPE,
        filters={
            "company": pool.company,
            "project": pool.project,
            "receivable_account": pool.receivable_account,
            "cost_center": pool.cost_center or "",
            "summary_bucket": pool.summary_bucket,
            "name": ["!=", pool.name],
            "status": ["in", ("Draft Opening", "Active")],
        },
        pluck="name",
        ignore_permissions=True,
    )
    return len(rows or ())


def _pe_deduction_row_for_gl(pe, detail):
    """Resolve the child deduction row behind a native Payment Entry GL row.

    ERPNext does not stamp ``voucher_detail_no`` on deduction GL entries.  A voucher
    with one deduction on an account can be resolved by account.  When several
    deductions share the account (two rules on one canonical bucket, or a mixed-invoice
    receipt), pair the voucher's deduction GL rows with its child rows in native
    creation order and by ``(account, amount)``.  This keeps the rule/invoice token of
    the exact row that produced each GL entry without changing vendor code.
    """
    target_name = (detail.get("voucher_detail_no") or "").strip()
    target_account = (detail.get("account") or "").strip()
    rows = [
        row
        for row in (pe.get("deductions") or ())
        if not cint(row.get("is_exchange_gain_loss")) and to_decimal(row.get("amount")) != ZERO
    ]
    if target_name:
        for row in rows:
            if (row.get("name") or "") == target_name and (row.get("account") or "") == target_account:
                return row
    matches = [row for row in rows if (row.get("account") or "") == target_account]
    if not matches:
        return None
    if len(matches) == 1:
        return matches[0]
    accounts = {(row.get("account") or "").strip() for row in rows if row.get("account")}
    if not accounts:
        return None
    gl_rows = frappe.db.sql(
        """
        SELECT name, account, debit, credit
        FROM `tabGL Entry`
        WHERE voucher_type = 'Payment Entry' AND voucher_no = %s
          AND is_cancelled = 0
        ORDER BY creation ASC, name ASC
        """,
        (pe.get("name"),),
        as_dict=True,
    )
    gl_rows = [gl_row for gl_row in (gl_rows or ()) if (gl_row.get("account") or "").strip() in accounts]
    used = set()
    for row in rows:
        account = (row.get("account") or "").strip()
        amount = to_decimal(row.get("amount"))
        for index, gl_row in enumerate(gl_rows or ()):
            if index in used:
                continue
            if (gl_row.get("account") or "").strip() != account:
                continue
            if _gl_delta(gl_row) != amount:
                continue
            used.add(index)
            if (gl_row.get("name") or "") == (detail.get("name") or ""):
                return row
            break
    return None


def _booking_detail_text(voucher_type: str, detail) -> str:
    """Return the free-text detail that may carry ``IPC-RULE::<rule_code>``."""
    try:
        if voucher_type == "Payment Entry":
            pe = frappe.get_doc("Payment Entry", detail.get("voucher_no"))
            row = _pe_deduction_row_for_gl(pe, detail)
            if row is not None:
                return str(row.get("description") or "")
        elif voucher_type == "Journal Entry":
            je = frappe.get_doc("Journal Entry", detail.get("voucher_no"))
            for row in je.get("accounts") or ():
                if (row.get("name") or "") == (detail.get("voucher_detail_no") or "") and (
                    row.get("account") or ""
                ) == detail.get("account"):
                    return str(row.get("user_remark") or "")
            for row in je.get("accounts") or ():
                if (row.get("account") or "") == detail.get("account"):
                    return str(row.get("user_remark") or "")
    except Exception:
        return ""
    return ""


def _classify_gl_row(pool, row, index: dict, precision: int, *, current: bool = False) -> tuple[str, Decimal]:
    voucher_type = (row.get("voucher_type") or "").strip()
    voucher_no = (row.get("voucher_no") or "").strip()
    if not voucher_type or not voucher_no:
        return "unclassified", ZERO
    key = (voucher_type, voucher_no)
    release = index.get(key)
    if release is None and voucher_type == JOURNAL_ENTRY and frappe.db.exists(JOURNAL_ENTRY, voucher_no):
        # Immutable-ledger cancellations keep both the original and reverse rows with
        # ``is_cancelled=0``.  Recover the release identity from the JE token so a
        # settlement that was later reversed (or re-settled) still reconciles.
        je_token = _find_release_token(frappe.get_doc(JOURNAL_ENTRY, voucher_no))
        if je_token:
            probe = frappe.db.get_value(RELEASE_DOCTYPE, je_token, "pool")
            if probe == pool.name:
                release = {"name": je_token}
            else:
                return "unclassified", ZERO
    if release is not None:
        if release.get("settlement_state") and release.get("settlement_state") not in (
            hf.SETTLEMENT_SETTLED,
            hf.SETTLEMENT_REVERSED,
        ):
            raise hf.HeldFundError("settlement_state", "A release settlement state is inconsistent.")
        return "settled", _gl_delta(row) * Decimal(-1)
    component_hint = None
    if voucher_type in ("Payment Entry", "Journal Entry"):
        try:
            rule_code = _parse_rule_token(_booking_detail_text(voucher_type, row))
            if not hf.booked_row_owned(
                rule_code=rule_code,
                pool_rule_code=pool.rule_code,
                sibling_count=_bucket_sibling_count(pool),
            ):
                return "unclassified", ZERO
            if voucher_type == "Payment Entry":
                amount = _pe_booking(None, component_hint, row, pool, precision=precision, current=current)
            else:
                amount = _je_booking(None, component_hint, row, pool, precision=precision, current=current)
        except hf.HeldFundError:
            return "unclassified", ZERO
        gl_amount = _gl_delta(row)
        if abs(amount - gl_amount) > _tolerance(precision):
            return "unclassified", ZERO
        return "booked", gl_amount
    return "unclassified", ZERO


def _active_reservations(pool, *, lock_releases: bool = False, current: bool = False) -> Decimal:
    suffix = " FOR UPDATE" if current else ""
    query = f"""
        SELECT `name`
        FROM `tab{RELEASE_DOCTYPE}`
        WHERE `pool` = %s AND `docstatus` = 1 AND `reservation_active` = 1
        ORDER BY `name` ASC{suffix}
    """
    runner = _current_sql if current else frappe.db.sql
    rows = runner(query, (pool.name,), as_dict=True)
    names = [row.get("name") for row in (rows or ()) if row.get("name")]
    total = ZERO
    for name in names:
        if lock_releases and not current:
            # Deterministic name order: the query above is ordered, and each later lock is
            # taken after the pool so all writers agree on the acquisition order.
            _current_sql(
                f"SELECT `name` FROM `tab{RELEASE_DOCTYPE}` WHERE `name` = %s FOR UPDATE NOWAIT",
                name,
                as_dict=False,
            )
        release = frappe.get_doc(RELEASE_DOCTYPE, name, for_update=bool(current or lock_releases))
        if release.settlement_state in (hf.SETTLEMENT_NOT_SETTLED, hf.SETTLEMENT_REVERSED):
            total += to_decimal(release.reserved_amount)
    return total


def _latest_certified_cumulative(pool) -> Decimal:
    profile = frappe.get_doc("Contract Commercial Profile", pool.commercial_profile)
    chain = _approved_chain(profile)
    if not chain:
        return ZERO
    latest = chain[-1]
    lines = list(latest.get("deduction_lines") or ())
    for line in lines:
        if (line.get("rule_code") or "").strip() == pool.rule_code:
            return to_decimal(line.get("approved_cum_amount"))
    if lines:
        # The approved chain carries rule detail and this rule is not part of it.  Never
        # fall back to the shared summary bucket: a sibling rule's cumulative is not this
        # pool's certified balance.
        return ZERO
    for row in latest.get("financial_summary") or ():
        if (row.get("component_type") or "").strip() == pool.summary_bucket:
            return to_decimal(row.get("cumulative_current_amount"))
    return ZERO


def _stream_row_owner(stream, row, index):
    voucher_type = (row.get("voucher_type") or "").strip()
    voucher_no = (row.get("voucher_no") or "").strip()
    if not voucher_type or not voucher_no:
        return None
    release = index.get((voucher_type, voucher_no))
    if release is not None:
        owner_name = (release.get("pool") or "").strip()
        return next((item for item in stream if item.name == owner_name), None)
    if voucher_type in ("Payment Entry", "Journal Entry"):
        detail = _booking_detail_text(voucher_type, row)
        rule_code = _parse_rule_token(detail)
        if rule_code:
            matches = [item for item in stream if (item.rule_code or "").strip() == rule_code]
            return matches[0] if len(matches) == 1 else None
        _invoice, component = _parse_allocation_token(detail)
        if component:
            matches = [item for item in stream if (item.summary_bucket or "").strip() == component]
            return matches[0] if len(matches) == 1 else None
        # Safe single-pool legacy fallback: the component token is unambiguous only when
        # one pool owns the stream.
        return stream[0] if len(stream) == 1 else None
    return None


def _compute_pool_ledger(
    pool,
    *,
    as_of_date: str | None = None,
    strict: bool = True,
    lock: bool = False,
) -> dict:
    as_of = str(as_of_date or nowdate())[:10]
    cutoff = str(pool.opening_as_of_date)[:10]
    if getdate(as_of) < getdate(cutoff):
        raise hf.HeldFundError(
            "as_of_before_opening",
            "A pool ledger cannot be measured before its opening as-of date.",
        )
    precision = cint(
        frappe.db.get_value("Contract Commercial Profile", pool.commercial_profile, "rounding_precision") or 2
    )
    stream = _pool_stream(pool, current=lock)
    stream_names = [item.name for item in stream]
    rows = _gl_rows(pool, as_of, current=lock)
    opening = to_decimal(pool.opening_booked_balance)
    stream_opening = sum((to_decimal(item.opening_booked_balance) for item in stream), ZERO)
    opening_gl = _gl_net(rows, cutoff)
    if abs(stream_opening - opening_gl) > _tolerance(precision):
        raise hf.HeldFundError(
            "opening_gl_mismatch",
            f"Opening split {dec_str(stream_opening)} does not equal GL through {cutoff} ({dec_str(opening_gl)}).",
        )
    index = _release_settlement_index(pool, current=lock, pool_names=stream_names)
    booked_by = {name: ZERO for name in stream_names}
    settled_by = {name: ZERO for name in stream_names}
    unclassified = []
    for row in rows:
        if getdate(row.get("posting_date")) <= getdate(cutoff):
            continue
        owner = _stream_row_owner(stream, row, index)
        if owner is None:
            unclassified.append(row)
            continue
        kind, amount = _classify_gl_row(owner, row, index, precision, current=lock)
        if kind == "booked":
            booked_by[owner.name] += amount
        elif kind == "settled":
            settled_by[owner.name] += amount
        else:
            unclassified.append(row)
    booked = booked_by.get(pool.name, ZERO)
    settled = settled_by.get(pool.name, ZERO)
    total_booked = sum(booked_by.values(), ZERO)
    total_settled = sum(settled_by.values(), ZERO)
    if total_settled < ZERO:
        raise hf.HeldFundError("negative_settlement", "Settled releases cannot be negative.")
    gl_balance = _gl_net(rows)
    expected = opening + booked - settled
    stream_expected = stream_opening + total_booked - total_settled
    difference = stream_expected - gl_balance
    if unclassified and strict:
        names = ", ".join(f"{row.get('voucher_type')} {row.get('voucher_no')}" for row in unclassified[:5])
        raise hf.HeldFundError(
            "unclassified_gl",
            f"Unclassified held-fund GL row(s) require Finance reconciliation: {names}.",
        )
    reservations = _active_reservations(pool, lock_releases=lock, current=lock)

    balances = hf.pool_balances(
        opening_booked_balance=opening,
        booked_withholdings=booked,
        settled_releases=settled,
        active_reservations=reservations,
    )
    certified = _latest_certified_cumulative(pool)
    certified_info = hf.certified_awaiting_booking(
        certified_cumulative=certified,
        opening_certified=to_decimal(pool.opening_certified_balance),
        booked_withholdings=booked,
    )
    if strict and abs(difference) > _tolerance(precision):
        raise hf.HeldFundError(
            "pool_gl_reconciliation",
            f"Held-fund stream {dec_str(stream_expected)} does not equal GL {dec_str(gl_balance)}.",
        )
    return {
        "as_of_date": as_of,
        "opening_booked_balance": opening,
        "opening_gl_balance": opening_gl,
        "stream_opening_booked_balance": stream_opening,
        "booked_withholdings": booked,
        "settled_releases": settled,
        "active_reservations": reservations,
        "available_amount": balances["available_amount"],
        # One pool per stream keeps the actual account balance.  A shared stream reports
        # this pool's split share; `stream_gl_balance` carries the account total.
        "gl_balance": expected if len(stream) > 1 else gl_balance,
        "stream_gl_balance": gl_balance,
        "expected_balance": expected,
        "reconciliation_difference": difference,
        "certified_cumulative": certified,
        "certified_awaiting_booking": certified_info["certified_awaiting_booking"],
        "certified_over_booked": certified_info["certified_over_booked"],
        "certified_difference": certified_info["certified_difference"],
        "unclassified_rows": unclassified,
        "precision": precision,
    }


def _stamp_pool_ledger(pool, ledger: dict, user: str) -> None:
    with _pool_guard(pool.name):
        pool.booked_withholdings = dec_str(ledger["booked_withholdings"])
        pool.settled_releases = dec_str(ledger["settled_releases"])
        pool.active_reservations = dec_str(ledger["active_reservations"])
        pool.available_amount = dec_str(ledger["available_amount"])
        pool.certified_cumulative = dec_str(ledger["certified_cumulative"])
        pool.certified_awaiting_booking = dec_str(ledger["certified_awaiting_booking"])
        pool.certified_over_booked = dec_str(ledger["certified_over_booked"])
        pool.gl_balance = dec_str(ledger["gl_balance"])
        pool.reconciliation_difference = dec_str(ledger["reconciliation_difference"])
        pool.last_reconciled_on = str(now_datetime())
        pool.last_reconciled_by = user
        pool.save(ignore_permissions=True)


# ---------------------------------------------------------------------------
# Pool creation and opening verification
# ---------------------------------------------------------------------------


def _assert_pool_opening_integrity(pool) -> None:
    """Re-verify the Finance-signed opening evidence before any money movement."""
    if pool.status != "Active":
        frappe.throw(_("The held-fund pool is not Active."))
    if not (pool.opening_verified_by and pool.opening_verification_hash):
        frappe.throw(_("The held-fund pool opening has not been Finance verified."))
    file_name = frappe.db.get_value("File", {"file_url": pool.opening_evidence}, "name")
    if not file_name and pool.opening_evidence:
        file_name = frappe.db.get_value("File", {"name": pool.opening_evidence}, "name")
    if not file_name:
        frappe.throw(_("The held-fund pool opening evidence is missing."))
    file_doc = frappe.get_doc("File", file_name)
    evidence_sha = compute_file_sha256(file_doc)
    if pool.opening_verification_hash != _opening_hash(pool, evidence_sha):
        frappe.throw(
            _("Held-fund pool opening evidence changed after Finance verification."),
            frappe.ValidationError,
        )


def _opening_hash(pool, evidence_sha256: str) -> str:
    return compute_canonical_sha256(
        {
            "version": hf.POOL_KEY_VERSION,
            "pool_key": pool.pool_key,
            "account": pool.receivable_account,
            "opening_booked_balance": dec_str(to_decimal(pool.opening_booked_balance)),
            "opening_certified_balance": dec_str(to_decimal(pool.opening_certified_balance)),
            "opening_as_of_date": str(pool.opening_as_of_date),
            "cutover": pool.cutover,
            "schedule_hash": pool.schedule_hash,
            "evidence_sha256": (evidence_sha256 or "").lower(),
        }
    )


def _pool_identity(pool) -> dict:
    return {
        "company": pool.company,
        "project": pool.project,
        "customer": pool.customer,
        "contract_reference": pool.contract_reference,
        "currency": pool.currency,
        "pool_code": pool.pool_code,
    }


def create_held_fund_pools(
    profile_name: str,
    *,
    cutover_name: str,
    openings: list[dict] | None = None,
    opening_as_of_date: str | None = None,
):
    """Create Draft Opening pools for every releasable rule in an applied cutover.

    ``openings`` carries per-rule ``opening_booked_balance`` plus a reconciliation
    reference.  The balance is verified against the pool account's GL through the opening
    date; a manual historical figure must therefore be represented in the GL first (for
    example by a Finance-reviewed opening entry).  Certified cumulative openings come from
    the cutover and are displayed separately, never added to the booked balance.
    """
    user = _current_user()
    if not is_enabled("enable_ipc_certification"):
        frappe.throw(
            _("Enable IPC Certification in Construction Settings before creating held-fund pools."),
            frappe.ValidationError,
        )
    _require_role(user, POOL_CREATOR_ROLES, "create held-fund pools")
    profile = frappe.get_doc("Contract Commercial Profile", profile_name)
    _enforce_ipc_project_access(user, profile.project, profile.boq_header)
    if (profile.get("approval_state") or "") != "Active":
        frappe.throw(
            _("Only Active Contract Commercial Profiles can create held-fund pools."),
            frappe.ValidationError,
        )
    if not cutover_name or not frappe.db.exists(CUTOVER_DOCTYPE, cutover_name):
        frappe.throw(_("A Finance-verified deduction cutover is required."))
    cut = frappe.get_doc(CUTOVER_DOCTYPE, cutover_name)
    _current_sql(
        "SELECT `name` FROM `tabContract Commercial Profile` WHERE `name` = %s FOR UPDATE NOWAIT",
        profile_name,
        as_dict=False,
    )
    profile = frappe.get_doc("Contract Commercial Profile", profile_name, for_update=True)
    if (profile.get("approval_state") or "") != "Active":
        frappe.throw(
            _("Only Active Contract Commercial Profiles can create held-fund pools."),
            frappe.ValidationError,
        )
    _current_sql(
        f"SELECT `name` FROM `tab{CUTOVER_DOCTYPE}` WHERE `name` = %s FOR UPDATE NOWAIT",
        cutover_name,
        as_dict=False,
    )
    cut = frappe.get_doc(CUTOVER_DOCTYPE, cutover_name, for_update=True)
    if cut.status not in ("Finance Verified", "Applied"):
        frappe.throw(_("The deduction cutover must be Finance Verified before pools can be created."))
    if (profile.get("deduction_activation_cutover") or "").strip() != cut.name:
        frappe.throw(
            _("The cutover is not the applied activation cutover for this profile."),
            frappe.ValidationError,
        )
    if not _is_assisted_deductions(profile):
        frappe.throw(
            _("Held-fund pools require a fully activated, parity-passed deduction schedule."),
            frappe.ValidationError,
        )
    expected_finance_hash = frappe.get_doc(CUTOVER_DOCTYPE, cut.name).get("finance_verification_hash") or ""
    from construction.services.ipc_service import _compute_cutover_verification_hash

    if expected_finance_hash != _compute_cutover_verification_hash(cut):
        frappe.throw(_("The cutover Finance verification hash no longer verifies."))
    as_of = str(opening_as_of_date or cut.cutover_date)[:10]
    if as_of != str(cut.cutover_date)[:10]:
        frappe.throw(
            _("Pool openings must use the cutover date as their opening as-of date."),
            frappe.ValidationError,
        )
    rules = _rule_schedule_payload(profile)
    company_currency = _company_currency(profile.company)
    if (profile.get("currency") or "").strip() != company_currency:
        frappe.throw(
            _(
                "Stage-one held-fund settlement supports company-currency contracts only; '{0}' is {1}."
            ).format(profile.name, profile.currency),
            frappe.ValidationError,
        )
    opening_by_rule = {}
    for row in openings or ():
        data = row.as_dict() if callable(getattr(row, "as_dict", None)) else dict(row)
        code = (data.get("rule_code") or "").strip()
        if not code:
            frappe.throw(_("Every pool opening row requires a rule code."))
        if code in opening_by_rule:
            frappe.throw(_("Duplicate pool opening for rule '{0}'.").format(code))
        opening_by_rule[code] = data
    valid_rule_codes = {(rule.get("rule_code") or "").strip() for rule in rules}
    unknown_openings = sorted(set(opening_by_rule) - valid_rule_codes)
    if unknown_openings:
        frappe.throw(
            _("Pool opening rule codes are not in the applied schedule: {0}").format(
                ", ".join(unknown_openings)
            ),
            frappe.ValidationError,
        )
    cut_openings = {}
    for row in cut.get("openings") or ():
        cut_openings[(row.get("rule_code") or "").strip()] = to_decimal(row.get("opening_cum_amount"))
    specs = []
    for rule in rules:
        type_name = (rule.get("deduction_type") or "").strip()
        if not type_name or not frappe.db.exists(DEDUCTION_TYPE_DOCTYPE, type_name):
            # A mixed schedule contains rules that are not expected to own a pool.  A
            # missing type on a non-releasable rule is not a treasury blocker.
            continue
        d_type = frappe.get_doc(DEDUCTION_TYPE_DOCTYPE, type_name)
        bucket = hf.releasable_rule_bucket(
            rule.get("summary_bucket"),
            (d_type.get("accounting_class") or "").strip(),
            is_releasable=d_type.get("is_releasable"),
        )
        if bucket is None:
            # Stockpiles, advance recovery, taxes and non-refundable charges are part of
            # §4.2 but are not held-fund pools: skip them instead of failing the whole run.
            continue
        account, cost_center = _resolve_pool_account(profile, rule, company_currency)
        opening_row = opening_by_rule.get(rule["rule_code"], {})
        opening_amount = to_decimal(opening_row.get("opening_booked_balance"))
        reference = (opening_row.get("opening_reconciliation_reference") or "").strip()
        if opening_amount > ZERO and not reference:
            frappe.throw(
                _("A positive opening for rule '{0}' requires a reconciliation reference.").format(
                    rule["rule_code"]
                ),
                frappe.ValidationError,
            )
        # Include the rule code so two releasable rules that share a deduction type
        # still map to distinct pools; the pair is stable across schedule revisions.
        pool_code = f"{(rule.get('deduction_type') or '').strip() or rule['rule_code']}-{rule['rule_code']}"
        pool_key = hf.canonical_pool_key(
            company=profile.company,
            project=profile.project,
            customer=profile.customer,
            contract_reference=profile.contract_reference,
            currency=profile.currency,
            pool_code=pool_code,
        )
        specs.append(
            {
                "rule": rule,
                "d_type": d_type,
                "bucket": bucket,
                "account": account,
                "cost_center": cost_center,
                "opening_amount": opening_amount,
                "reference": reference,
                "pool_code": pool_code,
                "pool_key": pool_key,
            }
        )
    if not specs:
        frappe.throw(_("No releasable deduction rules are available for pools."))

    # Multiple rules may write the same canonical summary bucket and share one GL stream
    # within the contract.  Their explicit per-rule openings must add up to that stream's
    # GL balance through the cutover date; rule detail on each booking keeps the rows split.
    groups: dict[tuple[str, str], list[dict]] = {}
    for spec in specs:
        groups.setdefault((spec["account"], spec["cost_center"]), []).append(spec)
    for (account, cost_center), group in groups.items():
        _assert_pool_stream_scope(profile, account, cost_center, cutover=cut.name)
        probe = frappe._dict(
            company=profile.company,
            project=profile.project,
            customer=profile.customer,
            receivable_account=account,
            cost_center=cost_center,
        )
        opening_gl = _gl_net(_gl_rows(probe, as_of), as_of)
        split_total = sum((spec["opening_amount"] for spec in group), ZERO)
        if abs(split_total - opening_gl) > _tolerance(2):
            codes = ", ".join(spec["rule"]["rule_code"] for spec in group)
            frappe.throw(
                _(
                    "Opening split {0} for rule(s) {1} does not reconcile to GL through {2} ({3}) on account {4}. Post a Finance-reviewed opening entry first."
                ).format(
                    dec_str(split_total),
                    codes,
                    as_of,
                    dec_str(opening_gl),
                    account,
                ),
                frappe.ValidationError,
            )

    created = []
    for spec in specs:
        rule = spec["rule"]
        d_type = spec["d_type"]
        bucket = spec["bucket"]
        account = spec["account"]
        cost_center = spec["cost_center"]
        opening_amount = spec["opening_amount"]
        reference = spec["reference"]
        pool_code = spec["pool_code"]
        pool_key = spec["pool_key"]
        existing = frappe.db.get_value(POOL_DOCTYPE, {"pool_key": pool_key}, "name")
        if existing:
            pool = frappe.get_doc(POOL_DOCTYPE, existing)
            if to_decimal(pool.opening_booked_balance) != opening_amount:
                frappe.throw(
                    _("Existing pool '{0}' carries a different opening balance.").format(existing),
                    frappe.ValidationError,
                )
            if (pool.receivable_account or "") != account or (pool.cost_center or "") != cost_center:
                frappe.throw(
                    _("Existing pool '{0}' carries a different GL account/cost center.").format(existing),
                    frappe.ValidationError,
                )
            created.append(pool)
            continue
        with _pool_guard("__new__"):
            pool = frappe.get_doc(
                {
                    "doctype": POOL_DOCTYPE,
                    "pool_key": pool_key,
                    "status": "Draft Opening",
                    "company": profile.company,
                    "project": profile.project,
                    "customer": profile.customer,
                    "boq_header": profile.boq_header,
                    "commercial_profile": profile.name,
                    "contract_reference": profile.contract_reference,
                    "currency": profile.currency,
                    "company_currency": company_currency,
                    "rule_code": rule["rule_code"],
                    "deduction_type": rule.get("deduction_type"),
                    "summary_bucket": bucket,
                    "pool_code": pool_code,
                    "pool_name": (d_type.get("deduction_name_en") or bucket),
                    "accounting_class": d_type.get("accounting_class"),
                    "release_rule_summary": rule.get("release_rule_summary"),
                    "receivable_account": account,
                    "cost_center": cost_center,
                    "opening_booked_balance": dec_str(opening_amount),
                    "opening_certified_balance": dec_str(cut_openings.get(rule["rule_code"], ZERO)),
                    "opening_as_of_date": as_of,
                    "opening_source": OPENING_SOURCE,
                    "opening_reconciliation_reference": reference,
                    "cutover": cut.name,
                    "cutover_reference": cut.cutover_reference,
                    "schedule_hash": cut.schedule_hash,
                    "prepared_by": user,
                    "prepared_on": str(now_datetime()),
                }
            )
            pool.insert(ignore_permissions=True)
        created.append(pool)
    return created


def _assert_pool_stream_scope(profile, account: str, cost_center: str, *, cutover: str | None = None) -> None:
    """Refuse a GL stream being shared by another contract profile or cutover.

    Multiple rules of the same applied cutover may share the stream; their openings and
    booked rows are split by rule.  Another profile, or a pool from a different cutover,
    must never be mixed into the same stream.
    """
    rows = frappe.get_all(
        POOL_DOCTYPE,
        filters={
            "company": profile.company,
            "project": profile.project,
            "receivable_account": account,
            "cost_center": cost_center,
            "status": ["in", ("Draft Opening", "Active")],
        },
        fields=["name", "commercial_profile", "cutover"],
        ignore_permissions=True,
    )
    for row in rows or ():
        if (row.get("commercial_profile") or "") != profile.name:
            frappe.throw(
                _(
                    "GL stream {0}/{1} is already owned by another contract profile ({2}). Use a distinct mapped account or cost center."
                ).format(
                    account,
                    cost_center,
                    row.get("commercial_profile") or row.get("name"),
                ),
                frappe.ValidationError,
            )
        if cutover and (row.get("cutover") or "") not in ("", cutover):
            frappe.throw(
                _(
                    "GL stream {0}/{1} already carries pools from cutover '{2}'. Resolve or retire them before creating pools for '{3}'."
                ).format(
                    account,
                    cost_center,
                    row.get("cutover") or "",
                    cutover,
                ),
                frappe.ValidationError,
            )


def verify_held_fund_pool(pool_name: str, *, opening_evidence: str | None = None):
    """Finance verifies a Draft Opening pool after reconciling its GL opening."""
    user = _current_user()
    _require_finance(user, "verify a held-fund pool opening")
    pool = _lock_pool(pool_name)
    if pool.status != "Draft Opening":
        if pool.status == "Active" and (pool.opening_verification_hash or ""):
            expected = _opening_hash(pool, pool.opening_evidence_sha256)
            if pool.opening_verification_hash == expected:
                return pool
        frappe.throw(_("Only a Draft Opening pool can be verified."))
    if (pool.prepared_by or "") == user:
        frappe.throw(
            _("Segregation of Duties violation: the pool preparer cannot verify its opening."),
            frappe.PermissionError,
        )
    file_doc = validate_private_pdf_attachment(
        opening_evidence,
        POOL_DOCTYPE,
        pool.name,
        require_present=True,
        allow_header_or_unattached=False,
        allowed_parents=[
            (POOL_DOCTYPE, pool.name),
            ("Contract Commercial Profile", pool.commercial_profile),
            ("BOQ Header", pool.boq_header),
        ],
        label=_("Opening reconciliation evidence"),
    )
    evidence_sha = compute_file_sha256(file_doc)
    ledger = _compute_pool_ledger(pool, strict=True, lock=True)
    if abs(ledger["reconciliation_difference"]) > _tolerance(ledger["precision"]):
        frappe.throw(
            _("The pool opening does not reconcile to the GL; Finance must resolve the difference."),
            frappe.ValidationError,
        )
    hash_value = _opening_hash(pool, evidence_sha)
    with _pool_guard(pool.name):
        pool.opening_evidence = file_doc.file_url or file_doc.name
        pool.opening_evidence_sha256 = evidence_sha
        pool.opening_verified_by = user
        pool.opening_verified_on = str(now_datetime())
        pool.opening_verification_hash = hash_value
        pool.status = "Active"
        pool.save(ignore_permissions=True)
    _stamp_pool_ledger(pool, ledger, user)
    return pool


def reconcile_held_fund_pool(pool_name: str, *, as_of_date: str | None = None):
    user = _current_user()
    _require_finance(user, "reconcile a held-fund pool")
    pool = _lock_pool(pool_name)
    if pool.status != "Active":
        frappe.throw(_("Only an Active pool can be reconciled."))
    ledger = _compute_pool_ledger(pool, as_of_date=as_of_date, strict=True, lock=True)
    _stamp_pool_ledger(pool, ledger, user)
    return ledger


def get_held_fund_pool_ledger(pool_name: str, *, as_of_date: str | None = None):
    user = _current_user()
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES | COMMERCIAL_APPROVER_ROLES | PREPARER_ROLES):
        frappe.throw(_("Not permitted to read held-fund balances."), frappe.PermissionError)
    try:
        if not pool_name or not frappe.db.exists(POOL_DOCTYPE, pool_name):
            raise frappe.DoesNotExistError(pool_name)
        pool = frappe.get_doc(POOL_DOCTYPE, pool_name)
        _enforce_pool_scope(pool)
    except frappe.DoesNotExistError:
        frappe.throw(_("This record or action is unavailable."), frappe.PermissionError)
    except frappe.PermissionError:
        frappe.throw(_("This record or action is unavailable."), frappe.PermissionError)
    ledger = _compute_pool_ledger(pool, as_of_date=as_of_date, strict=False)
    return {
        "pool": pool.name,
        "pool_key": pool.pool_key,
        "status": pool.status,
        **{
            key: dec_str(value) if isinstance(value, Decimal) else value
            for key, value in ledger.items()
            if key != "unclassified_rows"
        },
        "unclassified_vouchers": [
            {
                "voucher_type": row.get("voucher_type"),
                "voucher_no": row.get("voucher_no"),
                "posting_date": str(row.get("posting_date") or ""),
                "debit": dec_str(to_decimal(row.get("debit"))),
                "credit": dec_str(to_decimal(row.get("credit"))),
            }
            for row in ledger.get("unclassified_rows", ())
        ],
    }


# ---------------------------------------------------------------------------
# Release preparation
# ---------------------------------------------------------------------------


def _release_hash_payload(release) -> dict:
    payload = {
        "version": hf.RELEASE_HASH_VERSION,
        "pool_key": release.pool_key,
        "release_amount": dec_str(to_decimal(release.release_amount)),
        "cash_amount": dec_str(to_decimal(release.cash_amount)),
        "offset_amount": dec_str(to_decimal(release.offset_amount)),
        "settlement_path": release.settlement_path,
        "release_trigger": release.release_trigger,
        "tranche_reference": release.tranche_reference,
        "evidence_sha256": release.evidence_sha256,
        "offset_expense_account": release.offset_expense_account,
        "bank_account": release.bank_account,
        "posting_date": str(release.posting_date)[:10],
        "prepared_by": release.prepared_by,
        "finance_verified_by": release.finance_verified_by,
        "finance_verified_on": str(release.finance_verified_on or ""),
    }
    if (release.settlement_path or "") == hf.PATH_LG:
        payload["retention_guarantee"] = release.retention_guarantee
        payload["lg_cover_reserved_amount"] = dec_str(to_decimal(release.lg_cover_reserved_amount))
    return payload


def _finance_verification_hash(release, *, verified_on: str) -> str:
    payload = _release_hash_payload(release)
    payload["finance_verified_on"] = verified_on
    return compute_canonical_sha256(payload)


def _approval_hash(release, *, approved_on: str) -> str:
    payload = _release_hash_payload(release)
    payload["commercial_approved_by"] = release.commercial_approved_by
    payload["commercial_approved_on"] = approved_on
    return compute_canonical_sha256(payload)


def _assert_release_lg_cover(release, pool, *, lock_guarantee: bool = False):
    """Validate the accepted retention LG and its unused cover for a D-05 cash release."""
    from construction.services import ipc_bank_guarantees as bg

    guarantee_name = (release.retention_guarantee or "").strip()
    if not guarantee_name:
        frappe.throw(_("A cash release against a retention LG requires the guarantee link."))
    if not frappe.db.exists("Contract Bank Guarantee", guarantee_name):
        frappe.throw(_("Retention guarantee '{0}' does not exist.").format(guarantee_name))
    lg = frappe.get_doc("Contract Bank Guarantee", guarantee_name, for_update=bool(lock_guarantee))
    if (lg.company or "") != pool.company:
        frappe.throw(_("The retention guarantee belongs to another company."))
    if (lg.customer or "") != pool.customer:
        frappe.throw(_("The retention guarantee beneficiary is not the contract customer."))
    if (lg.contract_reference or "") != pool.contract_reference:
        frappe.throw(_("The retention guarantee belongs to another contract."))
    if (lg.currency or "") != pool.currency:
        frappe.throw(_("The retention guarantee currency does not match the pool."))
    if (lg.project or "") != pool.project:
        frappe.throw(_("The retention guarantee belongs to another project."))
    release_date = str(release.posting_date or release.eligibility_date or "")[:10]
    own_reservation = (
        to_decimal(release.lg_cover_reserved_amount) if int(release.lg_cover_reserved or 0) else ZERO
    )
    outstanding_reserved = to_decimal(lg.reserved_cover_amount) - own_reservation
    if outstanding_reserved < ZERO:
        frappe.throw(_("The retention guarantee reservation is inconsistent."))
    try:
        info = bg.assert_retention_lg_cover(
            lg_type=lg.lg_type,
            guarantee_status=lg.status,
            accepted_by_employer=lg.accepted_by_employer,
            beneficiary=lg.customer,
            company=lg.company,
            contract_reference=lg.contract_reference,
            currency=lg.currency,
            expiry_date=str(lg.expiry_date or "")[:10],
            release_date=release_date,
            active_face=dec_str(to_decimal(lg.current_active_face_value)),
            reserved_cover=dec_str(outstanding_reserved),
            requested_amount=dec_str(to_decimal(release.release_amount)),
        )
    except bg.BankGuaranteeError as exc:
        frappe.throw(_(exc.message), frappe.ValidationError)
    if (lg.status or "") not in bg.LIVE_GUARANTEE_STATUSES:
        frappe.throw(
            _("The retention guarantee is not live and cannot cover a cash release."),
            frappe.ValidationError,
        )
    return lg, info


def _validate_identity_and_evidence(release, *, require_evidence: bool) -> None:
    pool = frappe.get_doc(POOL_DOCTYPE, release.pool)
    if pool.status != "Active":
        frappe.throw(_("The held-fund pool must be Active before a release can use it."))
    if release.company != pool.company or release.project != pool.project:
        frappe.throw(_("Release company/project does not match its pool."))
    if release.customer != pool.customer or release.contract_reference != pool.contract_reference:
        frappe.throw(_("Release customer/contract does not match its pool."))
    if release.currency != pool.currency or release.currency != pool.company_currency:
        frappe.throw(_("Release currency does not match the company-currency pool."))
    if release.pool_key != pool.pool_key:
        frappe.throw(_("Release pool key does not match its pool."))
    hf.validate_release_amounts(
        settlement_path=release.settlement_path,
        release_amount=release.release_amount,
        cash_amount=release.cash_amount,
        offset_amount=release.offset_amount,
    )
    if release.settlement_path == hf.PATH_OFFSET and not (release.offset_expense_account or "").strip():
        frappe.throw(_("A defect offset requires an approved offset account."))
    if release.settlement_path == hf.PATH_LG:
        _assert_release_lg_cover(release, pool)
        if to_decimal(release.lg_cover_reserved_amount) not in (
            ZERO,
            to_decimal(release.release_amount),
        ):
            frappe.throw(_("The reserved LG cover does not equal the release amount."))
    elif (release.retention_guarantee or "").strip():
        frappe.throw(_("Only a cash release against a retention LG can link a guarantee."))
    if to_decimal(release.cash_amount) > ZERO:
        _assert_bank_account(release.bank_account, pool.company, pool.company_currency)
    if to_decimal(release.offset_amount) > ZERO:
        if (release.offset_expense_account or "").strip() == pool.receivable_account:
            frappe.throw(_("The offset account cannot be the pool receivable account."))
        _assert_offset_account(
            release.offset_expense_account,
            pool.commercial_profile,
            pool.company,
            pool.company_currency,
        )
    if not (release.eligibility_reference or "").strip() or not release.eligibility_date:
        frappe.throw(_("An eligibility reference and date are required."))
    if not release.posting_date:
        frappe.throw(_("A requested posting date is required."))
    if getdate(release.posting_date) <= getdate(pool.opening_as_of_date):
        frappe.throw(
            _("Release activity must post after the pool opening as-of date ({0}).").format(
                pool.opening_as_of_date
            ),
            frappe.ValidationError,
        )
    if getdate(release.posting_date) < getdate(release.eligibility_date):
        frappe.throw(_("The posting date cannot precede the eligibility date."))
    if require_evidence:
        file_doc = validate_private_pdf_attachment(
            release.supporting_evidence,
            RELEASE_DOCTYPE,
            release.name,
            require_present=True,
            allowed_parents=[
                (RELEASE_DOCTYPE, release.name),
                ("Contract Commercial Profile", release.commercial_profile),
                ("BOQ Header", release.boq_header),
            ],
            label=_("Release supporting evidence"),
        )
        sha = compute_file_sha256(file_doc)
        if release.evidence_sha256 and release.evidence_sha256.lower() != sha.lower():
            frappe.throw(
                _("The release supporting evidence changed after Finance verification."),
                frappe.ValidationError,
            )
        release.evidence_sha256 = sha


def _hydrate_release_from_pool(release) -> None:
    pool = frappe.get_doc(POOL_DOCTYPE, release.pool)
    release.pool_key = pool.pool_key
    release.company = pool.company
    release.project = pool.project
    release.customer = pool.customer
    release.boq_header = pool.boq_header
    release.commercial_profile = pool.commercial_profile
    release.contract_reference = pool.contract_reference
    release.currency = pool.currency


def _validate_duplicate_operation(release, fingerprint: str):
    key = (release.idempotency_key or "").strip()
    if not key:
        frappe.throw(_("An idempotency key is required."))
    existing = frappe.db.get_value(RELEASE_DOCTYPE, {"idempotency_key": key}, "name")
    if existing and existing != release.name:
        other = frappe.get_doc(RELEASE_DOCTYPE, existing)
        if (other.operation_fingerprint or "") != fingerprint:
            frappe.throw(
                _("Idempotency key '{0}' was already used for a different release.").format(key),
                frappe.ValidationError,
            )
        return other
    return None


def _normalize_release_money(release) -> None:
    """Keep service-side money as decimal strings, never a Frappe Currency float.

    Frappe Currency fields are binary floats once a Document is loaded or built from a
    dict.  The pure held-fund rules intentionally reject binary floats, so every service
    entry point converts the release amounts once at the boundary.
    """
    for fieldname in (
        "release_amount",
        "cash_amount",
        "offset_amount",
        "lg_cover_reserved_amount",
        "reserved_amount",
        "settled_amount",
    ):
        value = release.get(fieldname)
        if value is not None:
            setattr(release, fieldname, dec_str(to_decimal(value)))


def validate_release_document(release, *, is_new: bool, for_finance: bool = False) -> None:
    """Shared controller/API validation for a Draft release.

    Service transitions are allowed only while a transition guard is active.  A caller
    cannot create an approved document directly or edit an approved amount through Desk
    or REST.
    """
    user = _current_user()
    if is_new:
        _require_role(user, PREPARER_ROLES, "prepare a held-fund release")
        if not is_enabled("enable_ipc_certification"):
            frappe.throw(
                _(
                    "Enable IPC Certification in Construction Settings before creating held-fund releases."
                ),
                frappe.ValidationError,
            )
        _normalize_release_money(release)
        release.status = hf.STATUS_DRAFT
        release.docstatus = 0
        release.settlement_state = hf.SETTLEMENT_NOT_SETTLED
        release.reservation_active = 0
        release.prepared_by = user
        release.prepared_on = str(now_datetime())
        release.commercial_approved_by = None
        release.commercial_approved_on = None
        release.approval_hash = None
        release.finance_verified_by = None
        release.finance_verified_on = None
        release.finance_verification_hash = None
        release.settlement_voucher_type = None
        release.settlement_voucher_no = None
        release.settled_amount = 0
        release.settlement_hash = None
        release.settlement_request_hash = None
        release.previous_settlement_voucher_type = None
        release.previous_settlement_voucher_no = None
        release.previous_settlement_hash = None
        release.lg_cover_reserved = 0
        release.lg_cover_reserved_amount = 0
        release.lg_cover_hash = None
    else:
        guard = is_release_guard(release.name)
        if release.status != hf.STATUS_DRAFT and not guard:
            frappe.throw(
                _("A held-fund release can only change through the governed workflow."),
                frappe.PermissionError,
            )
        if release.status == hf.STATUS_DRAFT:
            if (release.prepared_by or "") != user and not _has_explicit_role(user, {"System Manager"}):
                frappe.throw(_("Only the preparer can edit a Draft release."), frappe.PermissionError)
        if not guard:
            previous = release.get_doc_before_save() if hasattr(release, "get_doc_before_save") else None
            if previous is not None and (previous.get("status") or "") != release.status:
                frappe.throw(
                    _("Release status changes require the governed workflow."), frappe.PermissionError
                )
    _hydrate_release_from_pool(release)
    _enforce_ipc_project_access(user, release.project, release.boq_header)
    _validate_identity_and_evidence(release, require_evidence=for_finance)
    fingerprint = hf.release_operation_fingerprint(
        pool_key=release.pool_key,
        release_amount=release.release_amount,
        cash_amount=release.cash_amount,
        offset_amount=release.offset_amount,
        settlement_path=release.settlement_path,
        release_trigger=release.release_trigger,
        tranche_reference=release.tranche_reference,
        evidence_sha256=release.evidence_sha256 or "",
        offset_expense_account=release.offset_expense_account,
        bank_account=release.bank_account,
        posting_date=release.posting_date,
        retention_guarantee=release.retention_guarantee or "",
        lg_cover_reserved_amount=release.lg_cover_reserved_amount or 0,
    )
    _validate_duplicate_operation(release, fingerprint)
    release.operation_fingerprint = fingerprint


def create_held_fund_release(**payload):
    """Create a Draft release through the API; Desk form drafts use the same controller rules."""
    user = _current_user()
    if not is_enabled("enable_ipc_certification"):
        frappe.throw(
            _("Enable IPC Certification in Construction Settings before creating held-fund releases."),
            frappe.ValidationError,
        )
    data = dict(payload or {})
    doc = frappe.get_doc({"doctype": RELEASE_DOCTYPE, **data})
    validate_release_document(doc, is_new=True)
    existing = _validate_duplicate_operation(doc, doc.operation_fingerprint)
    if existing is not None:
        return existing
    with _release_guard("__new__"):
        doc.insert(ignore_permissions=True)
    return doc


def verify_held_fund_release(release_name: str):
    user = _current_user()
    _require_finance(user, "Finance verify a held-fund release")
    pool, release = _lock_release_after_pool(release_name)
    if (release.prepared_by or "") == user:
        frappe.throw(
            _("Segregation of Duties violation: the preparer cannot Finance verify the release."),
            frappe.PermissionError,
        )
    _assert_pool_opening_integrity(pool)
    if release.status not in (hf.STATUS_DRAFT, hf.STATUS_PENDING_FINANCE):
        if release.status == hf.STATUS_FINANCE_VERIFIED:
            expected = _finance_verification_hash(release, verified_on=str(release.finance_verified_on or ""))
            if release.finance_verification_hash == expected:
                return release
        frappe.throw(_("Only a Draft release can be Finance verified."))
    _validate_identity_and_evidence(release, require_evidence=True)
    verified_on = str(now_datetime())
    release.finance_verified_by = user
    hash_value = _finance_verification_hash(release, verified_on=verified_on)
    with _release_guard(release.name):
        release.status = hf.STATUS_FINANCE_VERIFIED
        release.finance_verified_by = user
        release.finance_verified_on = verified_on
        release.finance_verification_hash = hash_value
        release.save(ignore_permissions=True)
    return release


def approve_held_fund_release(release_name: str):
    user = _current_user()
    _require_role(user, COMMERCIAL_APPROVER_ROLES, "commercially approve a held-fund release")
    pool, release = _lock_release_after_pool(release_name)
    if release.status != hf.STATUS_FINANCE_VERIFIED:
        frappe.throw(_("Finance verification is required before approval."))
    _assert_pool_opening_integrity(pool)
    if (release.prepared_by or "") == user:
        frappe.throw(
            _("Segregation of Duties violation: the preparer cannot commercially approve the release."),
            frappe.PermissionError,
        )
    if (release.finance_verified_by or "") == user:
        frappe.throw(
            _(
                "Segregation of Duties violation: the Finance verifier cannot commercially approve the release."
            ),
            frappe.PermissionError,
        )
    expected_finance = _finance_verification_hash(release, verified_on=str(release.finance_verified_on or ""))
    if release.finance_verification_hash != expected_finance:
        frappe.throw(_("The Finance verification hash no longer verifies; re-verify the release."))
    _validate_identity_and_evidence(release, require_evidence=True)
    ledger = _compute_pool_ledger(pool, strict=True, lock=True)
    hf.ensure_release_fits(
        available_amount=ledger["available_amount"],
        requested_amount=release.release_amount,
        precision=ledger["precision"],
    )
    lg_cover = None
    if release.settlement_path == hf.PATH_LG:
        from construction.services import ipc_bank_guarantee_service as lg_service

        lg_cover = lg_service.reserve_retention_cover(
            release.retention_guarantee,
            release=release.name,
            pool_key=release.pool_key,
            amount=release.release_amount,
            release_date=str(release.posting_date or release.eligibility_date)[:10],
            beneficiary=pool.customer,
            company=pool.company,
            contract_reference=pool.contract_reference,
            currency=pool.currency,
        )
    approved_on = str(now_datetime())
    release.commercial_approved_by = user
    if lg_cover is not None:
        release.lg_cover_reserved = 1
        release.lg_cover_reserved_amount = dec_str(to_decimal(release.release_amount))
        release.lg_cover_hash = lg_cover["cover_hash"]
    hash_value = _approval_hash(release, approved_on=approved_on)
    with _release_guard(release.name):
        release.status = hf.STATUS_APPROVED
        release.reservation_active = 1
        release.reserved_amount = dec_str(to_decimal(release.release_amount))
        release.commercial_approved_by = user
        release.commercial_approved_on = approved_on
        release.approval_hash = hash_value
        release.flags.ignore_permissions = True
        release.submit()
    ledger = _compute_pool_ledger(pool, strict=True, lock=True)
    _stamp_pool_ledger(pool, ledger, user)
    return release


def _assert_approval_hash(release) -> None:
    if not release.approval_hash:
        frappe.throw(_("The release approval hash is missing."))
    expected = _approval_hash(release, approved_on=str(release.commercial_approved_on or ""))
    if release.approval_hash != expected:
        frappe.throw(_("The release approval hash no longer verifies."), frappe.ValidationError)


def _assert_reservation_matches(release) -> None:
    if to_decimal(release.reserved_amount) != to_decimal(release.release_amount):
        frappe.throw(_("The release reservation no longer matches the approved amount."))


def _release_token(release_name: str) -> str:
    return f"{RELEASE_TOKEN}{release_name}"


def _find_release_token(doc) -> str | None:
    values = [doc.get("user_remark")]
    for row in doc.get("accounts") or ():
        values.append(row.get("user_remark"))
    for value in values:
        text = str(value or "")
        index = text.find(RELEASE_TOKEN)
        if index >= 0:
            return text[index + len(RELEASE_TOKEN) :].split()[0].strip()
    return None


def _build_settlement_journal_entry(
    release,
    pool,
    *,
    posting_date: str,
    bank_account: str | None,
    offset_expense_account: str | None,
    notes: str = "",
):
    split = hf.validate_release_amounts(
        settlement_path=release.settlement_path,
        release_amount=release.release_amount,
        cash_amount=release.cash_amount,
        offset_amount=release.offset_amount,
    )
    bank = (bank_account or release.bank_account or "").strip()
    offset_account = (offset_expense_account or release.offset_expense_account or "").strip()
    if split["has_cash"]:
        _assert_bank_account(bank, pool.company, pool.company_currency)
    if split["has_offset"]:
        _assert_offset_account(offset_account, pool.commercial_profile, pool.company, pool.company_currency)
    token = _release_token(release.name)
    rows = hf.build_settlement_rows(
        release_amount=release.release_amount,
        cash_amount=release.cash_amount,
        offset_amount=release.offset_amount,
        settlement_path=release.settlement_path,
        bank_account=bank,
        offset_expense_account=offset_account,
    )
    accounts = []
    pool_snapshot = _account_snapshot(pool.receivable_account) or {}
    pool_needs_party = _account_requires_party(pool_snapshot)
    for row in rows:
        account = pool.receivable_account if row["kind"] == "pool" else row["account"]
        entry = {
            "account": account,
            "project": pool.project,
            "cost_center": pool.cost_center,
            "user_remark": f"{token} {row['kind']}",
        }
        if row["kind"] == "pool" and pool_needs_party:
            entry["party_type"] = "Customer"
            entry["party"] = pool.customer
        if row["side"] == "debit":
            entry["debit_in_account_currency"] = dec_str(row["amount"])
        else:
            entry["credit_in_account_currency"] = dec_str(row["amount"])
        accounts.append(entry)
    je = frappe.get_doc(
        {
            "doctype": JOURNAL_ENTRY,
            "voucher_type": JOURNAL_ENTRY,
            "company": pool.company,
            "posting_date": posting_date,
            "user_remark": f"{token} {notes}".strip(),
            "cheque_no": release.name,
            "cheque_date": posting_date,
            "accounts": accounts,
        }
    )
    return je


def _assert_settlement_voucher_current(release) -> None:
    """A retry must still point at the exact posted settlement it claims."""
    if (release.settlement_voucher_type or "") != JOURNAL_ENTRY or not release.settlement_voucher_no:
        frappe.throw(_("The settled voucher identity is incomplete."), frappe.ValidationError)
    je = frappe.get_doc(JOURNAL_ENTRY, release.settlement_voucher_no, for_update=True)
    if cint(je.get("docstatus")) != 1:
        frappe.throw(_("The settled voucher is no longer submitted."), frappe.ValidationError)
    if _find_release_token(je) != release.name:
        frappe.throw(_("The settled voucher token does not match this release."), frappe.ValidationError)
    expected = hf.settlement_hash(
        release_name=release.name,
        pool_key=release.pool_key,
        release_amount=release.release_amount,
        settlement_voucher_type=JOURNAL_ENTRY,
        settlement_voucher_no=release.settlement_voucher_no,
        posting_date=str(release.settlement_posting_date or "")[:10],
    )
    if (release.settlement_hash or "") != expected:
        frappe.throw(_("The settled voucher hash no longer verifies."), frappe.ValidationError)


def settle_held_fund_release(
    release_name: str,
    *,
    posting_date: str | None = None,
    bank_account: str | None = None,
    offset_expense_account: str | None = None,
    notes: str = "",
):
    user = _current_user()
    _require_finance(user, "settle a held-fund release")
    pool, release = _lock_release_after_pool(release_name)
    if bank_account and (release.bank_account or "").strip() and bank_account != release.bank_account:
        frappe.throw(
            _("The settlement bank account differs from the approved release account."),
            frappe.ValidationError,
        )
    if (
        offset_expense_account
        and (release.offset_expense_account or "").strip()
        and offset_expense_account != release.offset_expense_account
    ):
        frappe.throw(
            _("The settlement offset account differs from the approved release account."),
            frappe.ValidationError,
        )
    settled_retry = bool(release.settlement_state == hf.SETTLEMENT_SETTLED and release.settlement_voucher_no)
    identity = {
        "release": release,
        "pool": pool,
        "posting_date": str(
            posting_date or (release.settlement_posting_date if settled_retry else release.posting_date) or ""
        )[:10],
        "bank_account": bank_account or release.bank_account,
        "offset_expense_account": offset_expense_account or release.offset_expense_account,
    }
    fingerprint = hf.settlement_operation_fingerprint(
        release_name=release.name,
        pool_key=release.pool_key,
        release_amount=release.release_amount,
        settlement_path=release.settlement_path,
        cash_amount=release.cash_amount,
        offset_amount=release.offset_amount,
        bank_account=identity["bank_account"],
        offset_expense_account=identity["offset_expense_account"],
        posting_date=identity["posting_date"],
    )
    if release.settlement_state == hf.SETTLEMENT_SETTLED and release.settlement_voucher_no:
        stored_request = (release.settlement_request_hash or "").strip() or (release.settlement_hash or "")
        if stored_request != fingerprint:
            frappe.throw(
                _("The release is already settled with a different settlement identity."),
                frappe.ValidationError,
            )
        _assert_settlement_voucher_current(release)
        return release
    if release.status != hf.STATUS_APPROVED:
        frappe.throw(_("Only an Approved release can be settled."))
    _assert_pool_opening_integrity(pool)
    if release.settlement_voucher_no and release.settlement_state == hf.SETTLEMENT_NOT_SETTLED:
        frappe.throw(_("The release already has a settlement voucher."))
    reopened = bool(release.settlement_voucher_no and release.settlement_state == hf.SETTLEMENT_REVERSED)
    _assert_approval_hash(release)
    _assert_reservation_matches(release)
    _validate_identity_and_evidence(release, require_evidence=True)
    posting = getdate(identity["posting_date"])
    approval_date = getdate(str(release.commercial_approved_on)[:10])
    if posting < approval_date:
        frappe.throw(
            _("The settlement posting date cannot precede the Commercial approval date."),
            frappe.ValidationError,
        )
    if not int(release.reservation_active or 0):
        frappe.throw(_("The release has no active reservation."))
    ledger = _compute_pool_ledger(pool, strict=True, lock=True)
    available_without_this = ledger["available_amount"] + to_decimal(release.reserved_amount)
    hf.ensure_release_fits(
        available_amount=available_without_this,
        requested_amount=release.release_amount,
        precision=ledger["precision"],
    )
    je = _build_settlement_journal_entry(
        release,
        pool,
        posting_date=identity["posting_date"],
        bank_account=identity["bank_account"],
        offset_expense_account=identity["offset_expense_account"],
        notes=notes,
    )
    with _settlement_guard(release.name):
        je.insert(ignore_permissions=True)
        je.submit()
    settlement_hash = hf.settlement_hash(
        release_name=release.name,
        pool_key=release.pool_key,
        release_amount=release.release_amount,
        settlement_voucher_type=JOURNAL_ENTRY,
        settlement_voucher_no=je.name,
        posting_date=identity["posting_date"],
    )
    with _release_guard(release.name):
        if reopened:
            # Preserve the exact reversed voucher identity before the retry replaces it.
            release.previous_settlement_voucher_type = release.settlement_voucher_type
            release.previous_settlement_voucher_no = release.settlement_voucher_no
            release.previous_settlement_hash = release.settlement_hash
        release.status = hf.STATUS_SETTLED
        release.settlement_state = hf.SETTLEMENT_SETTLED
        release.reservation_active = 0
        release.settlement_voucher_type = JOURNAL_ENTRY
        release.settlement_voucher_no = je.name
        release.settlement_posting_date = identity["posting_date"]
        release.settled_amount = dec_str(to_decimal(release.release_amount))
        release.settlement_hash = settlement_hash
        release.settlement_request_hash = fingerprint
        # The preserved prior voucher is intentionally a cancelled document.
        release.flags.ignore_links = True
        release.save(ignore_permissions=True)
    ledger = _compute_pool_ledger(pool, strict=True, lock=True)
    _stamp_pool_ledger(pool, ledger, user)
    return release


def cancel_held_fund_release(release_name: str, *, reason: str = ""):
    user = _current_user()
    pool, release = _lock_release_after_pool(release_name)
    if not (reason or "").strip():
        frappe.throw(_("A cancellation reason is required."))
    if release.settlement_state == hf.SETTLEMENT_SETTLED:
        frappe.throw(_("Reverse the posted settlement voucher before cancelling the approval."))
    if release.status in (hf.STATUS_DRAFT, hf.STATUS_PENDING_FINANCE):
        if (release.prepared_by or "") != user and not _has_explicit_role(
            user, COMMERCIAL_APPROVER_ROLES | FINANCE_VERIFIER_ROLES
        ):
            frappe.throw(
                _("Only the preparer or Finance can cancel this Draft release."), frappe.PermissionError
            )
    else:
        _require_role(user, COMMERCIAL_APPROVER_ROLES | FINANCE_VERIFIER_ROLES, "cancel a held-fund release")
        if (release.prepared_by or "") == user and release.status == hf.STATUS_APPROVED:
            frappe.throw(
                _("Segregation of Duties violation: the preparer cannot cancel the approved release."),
                frappe.PermissionError,
            )
    if int(release.lg_cover_reserved or 0) and release.settlement_state != hf.SETTLEMENT_SETTLED:
        from construction.services import ipc_bank_guarantee_service as lg_service

        lg_service.release_retention_cover(
            release.retention_guarantee,
            release=release.name,
            amount=release.lg_cover_reserved_amount,
            release_date=str(release.posting_date or release.eligibility_date)[:10],
            reason=reason,
        )
    with _release_guard(release.name):
        release.status = hf.STATUS_CANCELLED
        release.reservation_active = 0
        release.lg_cover_reserved = 0
        release.cancelled_by = user
        release.cancelled_on = str(now_datetime())
        release.cancellation_reason = reason
        if cint(release.docstatus) == 1:
            release.flags.ignore_permissions = True
            release.cancel()
        else:
            release.save(ignore_permissions=True)
    ledger = _compute_pool_ledger(pool, strict=True, lock=True)
    _stamp_pool_ledger(pool, ledger, user)
    return release


# ---------------------------------------------------------------------------
# Native Journal Entry guards and reversal restoration
# ---------------------------------------------------------------------------


def validate_held_fund_journal_entry(doc, method=None):
    """Validate a release settlement Journal Entry before submission.

    Ordinary non-held-fund journals are untouched.  A token-bearing journal must be
    submitted by Finance through the governed service while the release is Approved.
    """
    release_name = _find_release_token(doc)
    if not release_name:
        return
    user = _current_user()
    _require_finance(user, "post a held-fund settlement Journal Entry")
    if not is_release_settlement_guard(release_name):
        frappe.throw(
            _("Held-fund settlements must be posted through the governed release service."),
            frappe.PermissionError,
        )
    pool, release = _lock_release_after_pool(release_name)
    if release.status != hf.STATUS_APPROVED or release.settlement_state == hf.SETTLEMENT_SETTLED:
        frappe.throw(_("The release is not open for settlement."))
    if not int(release.reservation_active or 0):
        frappe.throw(_("The release has no active reservation."))
    _assert_approval_hash(release)
    _assert_reservation_matches(release)
    _validate_identity_and_evidence(release, require_evidence=True)
    if release.settlement_state == hf.SETTLEMENT_NOT_SETTLED and release.settlement_voucher_no:
        frappe.throw(_("The release already has a settlement voucher."))
    if release.settlement_state == hf.SETTLEMENT_SETTLED and (release.settlement_voucher_no or "") != (
        doc.get("name") or ""
    ):
        frappe.throw(_("The release already has a different settlement voucher."))
    if (doc.get("company") or "") != pool.company:
        frappe.throw(_("Settlement Journal Entry company does not match the pool."))
    if (doc.get("docstatus") or 0) not in (0, 1):
        frappe.throw(_("Settlement Journal Entry state is invalid."))
    if str(doc.get("posting_date"))[:10] < str(release.commercial_approved_on)[:10]:
        frappe.throw(_("Settlement posting date cannot precede the approval date."))
    precision = cint(
        frappe.db.get_value("Contract Commercial Profile", pool.commercial_profile, "rounding_precision") or 2
    )
    tolerance = _tolerance(precision)
    identity = hf.settlement_operation_fingerprint(
        release_name=release.name,
        pool_key=release.pool_key,
        release_amount=release.release_amount,
        settlement_path=release.settlement_path,
        cash_amount=release.cash_amount,
        offset_amount=release.offset_amount,
        bank_account=release.bank_account,
        offset_expense_account=release.offset_expense_account,
        posting_date=str(doc.get("posting_date")),
    )
    expected = hf.build_settlement_rows(
        release_amount=release.release_amount,
        cash_amount=release.cash_amount,
        offset_amount=release.offset_amount,
        settlement_path=release.settlement_path,
        bank_account=release.bank_account,
        offset_expense_account=release.offset_expense_account,
        precision=precision,
    )
    pool_snapshot = _account_snapshot(pool.receivable_account) or {}
    pool_needs_party = _account_requires_party(pool_snapshot)
    seen = {"cash": False, "offset": False, "pool": False}
    debit_total = ZERO
    credit_total = ZERO
    token_rows = 0
    for row in doc.get("accounts") or ():
        remark = str(row.get("user_remark") or "")
        if RELEASE_TOKEN not in remark:
            frappe.throw(_("Unexpected account row in a held-fund settlement Journal Entry."))
        token_rows += 1
        account = (row.get("account") or "").strip()
        debit = to_decimal(row.get("debit_in_account_currency"))
        credit = to_decimal(row.get("credit_in_account_currency"))
        if (row.get("project") or "") != pool.project:
            frappe.throw(_("Settlement row project does not match the pool."))
        if (pool.cost_center or "") and (row.get("cost_center") or "") != pool.cost_center:
            frappe.throw(_("Settlement row cost center does not match the pool."))
        if account == pool.receivable_account and credit > ZERO:
            if abs(credit - to_decimal(release.release_amount)) > tolerance:
                frappe.throw(_("Settlement pool credit does not equal the release amount."))
            if pool_needs_party:
                if (row.get("party_type") or "") != "Customer" or (row.get("party") or "") != pool.customer:
                    frappe.throw(
                        _("A Receivable pool account requires the contract customer on its settlement row."),
                        frappe.ValidationError,
                    )
            elif (row.get("party_type") or "") or (row.get("party") or ""):
                frappe.throw(_("A dedicated asset pool account must not carry a settlement party."))
            seen["pool"] = True
        elif account == (release.bank_account or "").strip() and debit > ZERO:
            if abs(debit - to_decimal(release.cash_amount)) > tolerance:
                frappe.throw(_("Settlement cash debit does not equal the cash portion."))
            seen["cash"] = True
        elif account == (release.offset_expense_account or "").strip() and debit > ZERO:
            if abs(debit - to_decimal(release.offset_amount)) > tolerance:
                frappe.throw(_("Settlement offset debit does not equal the offset portion."))
            seen["offset"] = True
        else:
            frappe.throw(_("Unexpected account or side in a held-fund settlement row."))
        debit_total += debit
        credit_total += credit
    expected_rows = len(expected)
    if token_rows != expected_rows:
        frappe.throw(_("Unexpected account row in a held-fund settlement Journal Entry."))
    for kind, needed in (
        ("cash", to_decimal(release.cash_amount) > ZERO),
        ("offset", to_decimal(release.offset_amount) > ZERO),
        ("pool", True),
    ):
        if needed and not seen[kind]:
            frappe.throw(_("Held-fund settlement is missing its {0} row.").format(kind))
    if abs(debit_total - credit_total) > tolerance:
        frappe.throw(_("Held-fund settlement Journal Entry is not balanced."))
    if abs(debit_total - to_decimal(release.release_amount)) > tolerance:
        frappe.throw(_("Held-fund settlement total does not equal the release amount."))
    ledger = _compute_pool_ledger(pool, strict=True, lock=True)
    available_without_this = ledger["available_amount"] + to_decimal(release.reserved_amount)
    hf.ensure_release_fits(
        available_amount=available_without_this,
        requested_amount=release.release_amount,
        precision=ledger["precision"],
    )
    return identity


def before_cancel_held_fund_journal_entry(doc, method=None):
    release_name = _find_release_token(doc)
    if not release_name:
        return
    user = _current_user()
    _require_finance(user, "cancel a held-fund settlement Journal Entry")
    _pool, release = _lock_release_after_pool(release_name)
    if release.settlement_state != hf.SETTLEMENT_SETTLED or (release.settlement_voucher_no or "") != (
        doc.get("name") or ""
    ):
        frappe.throw(_("The Journal Entry does not match the release's settled voucher."))
    _assert_approval_hash(release)
    _assert_reservation_matches(release)


def before_update_after_submit_held_fund_journal_entry(doc, method=None):
    """A posted held-fund settlement is immutable; reverse and re-settle instead.

    Native update-after-submit can rewrite account rows and would otherwise change the
    approved settlement scope while the pool balances still trust the old voucher.
    """
    release_name = _find_release_token(doc)
    if not release_name:
        return
    frappe.throw(
        _("A posted held-fund settlement Journal Entry cannot be edited; reverse it and settle again."),
        frappe.PermissionError,
    )


def before_cancel_held_fund_booking(doc, method=None):
    """Refuse cancelling an IPC booking voucher that would un-book a consumed/reserved pool.

    This is the Slice 3A settlement voucher that first creates the receivable hold.  Its
    cancellation removes booked withholdings; if the remaining pool balance is already
    reserved or released, the cancellation must wait until those releases are reversed.
    """
    if _find_release_token(doc):
        return
    doctype = (doc.get("doctype") or "").strip()
    if doctype not in ("Payment Entry", "Journal Entry"):
        return
    company = (doc.get("company") or "").strip()
    voucher_no = (doc.get("name") or "").strip()
    if not company or not voucher_no:
        return
    accounts = set()
    for row in (doc.get("deductions") if doctype == "Payment Entry" else doc.get("accounts")) or ():
        account = (row.get("account") or "").strip()
        if account:
            accounts.add(account)
    _guard_booking_removal(company, doctype, voucher_no, accounts)


def before_unreconcile_held_fund_booking(doc, method=None):
    """Unreconciliation must not un-book a hold behind a live reservation or release."""
    voucher_type = (doc.get("voucher_type") or "").strip()
    voucher_no = (doc.get("voucher_no") or "").strip()
    if voucher_type not in ("Payment Entry", "Journal Entry") or not voucher_no:
        return
    company = (doc.get("company") or "").strip() or (
        frappe.db.get_value(voucher_type, voucher_no, "company") or ""
    )
    if not company:
        return
    accounts = set()
    if voucher_type == "Payment Entry":
        pe = frappe.get_doc("Payment Entry", voucher_no)
        accounts = {
            (row.get("account") or "").strip() for row in (pe.get("deductions") or ()) if row.get("account")
        }
    else:
        je = frappe.get_doc("Journal Entry", voucher_no)
        accounts = {
            (row.get("account") or "").strip() for row in (je.get("accounts") or ()) if row.get("account")
        }
    _guard_booking_removal(company, voucher_type, voucher_no, accounts)


def _guard_booking_removal(company: str, doctype: str, voucher_no: str, accounts: set) -> None:
    if not company or not voucher_no or not accounts:
        return
    candidates = frappe.get_all(
        POOL_DOCTYPE,
        filters={
            "company": company,
            "receivable_account": ["in", tuple(sorted(accounts))],
            "status": "Active",
        },
        fields=["name"],
        order_by="name asc",
        ignore_permissions=True,
    )
    for row in candidates or ():
        pool = _lock_pool(row.get("name"))
        precision = cint(
            frappe.db.get_value("Contract Commercial Profile", pool.commercial_profile, "rounding_precision")
            or 2
        )
        booked = _voucher_booked_on_pool(pool, doctype, voucher_no)
        if booked <= ZERO:
            continue
        try:
            ledger = _compute_pool_ledger(pool, strict=False, lock=True)
        except hf.HeldFundError as exc:
            frappe.throw(
                _("Held-fund pool '{0}' cannot be reconciled before removing this voucher: {1}").format(
                    pool.name, exc.message
                ),
                frappe.ValidationError,
            )
        remaining = ledger["available_amount"] - booked
        if remaining < -_tolerance(precision):
            frappe.throw(
                _(
                    "Removing {0} {1} would un-book {2} from held-fund pool '{3}' whose available balance is only {4}."
                ).format(
                    doctype,
                    voucher_no,
                    dec_str(booked),
                    pool.name,
                    dec_str(ledger["available_amount"]),
                ),
                frappe.ValidationError,
            )


def _voucher_booked_on_pool(pool, voucher_type: str, voucher_no: str) -> Decimal:
    """Return only the selected allocation this voucher contributes to *this* pool.

    ``_guard_booking_removal`` runs per candidate pool.  A shared GL stream can carry two
    releasable rules plus several booking rows, so subtracting the whole account delta from
    every sibling pool would overstate each pool's loss.  Attribution follows the same
    rule-token/component ownership used by ``_stream_row_owner``.
    """
    rows = frappe.db.sql(
        """
        SELECT gl.debit, gl.credit, gl.voucher_detail_no, gl.account,
               gl.voucher_type, gl.voucher_no
        FROM `tabGL Entry` gl
        WHERE gl.company = %s
          AND gl.account = %s
          AND gl.project = %s
          AND gl.cost_center = %s
          AND gl.voucher_type = %s
          AND gl.voucher_no = %s
          AND gl.is_cancelled = 0
        """,
        (
            pool.company,
            pool.receivable_account,
            pool.project,
            pool.cost_center,
            voucher_type,
            voucher_no,
        ),
        as_dict=True,
    )
    if voucher_type == JOURNAL_ENTRY:
        try:
            if _find_release_token(frappe.get_doc(JOURNAL_ENTRY, voucher_no)):
                return ZERO
        except Exception:
            return ZERO
    stream = _pool_stream(pool)
    sibling_count = max(0, len(stream) - 1)
    rule = (pool.rule_code or "").strip()
    total = ZERO
    for row in rows or ():
        detail = _booking_detail_text(voucher_type, row)
        token = _parse_rule_token(detail)
        if token:
            if token != rule:
                continue
        else:
            _invoice, component = _parse_allocation_token(detail)
            if not component or component != pool.summary_bucket or sibling_count > 0:
                continue
        total += _gl_delta(row)
    return total


def on_cancel_held_fund_journal_entry(doc, method=None):
    release_name = _find_release_token(doc)
    if not release_name:
        return
    # The settled release keeps its historical voucher link by design; allow only that
    # intentional back-link while the native cancel runs.  Every other linked document
    # still blocks cancellation.
    ignored = list(getattr(doc, "ignore_linked_doctypes", None) or ())
    if RELEASE_DOCTYPE not in ignored:
        ignored.append(RELEASE_DOCTYPE)
    doc.ignore_linked_doctypes = ignored
    user = _current_user()
    pool, release = _lock_release_after_pool(release_name)
    if release.settlement_state != hf.SETTLEMENT_SETTLED or (release.settlement_voucher_no or "") != (
        doc.get("name") or ""
    ):
        frappe.throw(_("The cancelled Journal Entry does not match the settled release."))
    _assert_approval_hash(release)
    _assert_reservation_matches(release)
    with _reversal_guard(release.name):
        release.status = hf.STATUS_APPROVED
        release.settlement_state = hf.SETTLEMENT_REVERSED
        release.reservation_active = 1
        release.reversal_voucher_type = JOURNAL_ENTRY
        release.reversal_voucher_no = doc.get("name")
        release.reversed_on = str(now_datetime())
        # The reversal references the now-cancelled settlement voucher on purpose.
        release.flags.ignore_links = True
        release.save(ignore_permissions=True)
    ledger = _compute_pool_ledger(pool, strict=True, lock=True)
    _stamp_pool_ledger(pool, ledger, user)
    return ledger
