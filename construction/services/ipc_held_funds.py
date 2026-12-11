"""Pure-Python Decimal held-fund pool and release rules (Slice 3C, stage one).

Zero Frappe/ERPNext imports and zero binary floating-point arithmetic.  The module is
loaded directly by the offline suite through ``importlib.util.spec_from_file_location``
and reused by ``ipc_held_fund_service`` and the DocType controllers.

Design contract (``docs/ai/work-items/construction-erp/planning/
deductions-financial-relationships-plan.md`` §§5-6, D-05):

* A pool is identified by the stable dimension
  ``company / project / customer / contract / currency / pool``; the readable key is
  versioned so a future change cannot silently reinterpret an existing pool.
* Opening booked balance is a reconciled ledger fact, never a certified cumulative
  amount.  Booked withholdings come from validated posted Option-1 allocations.
* ``available = opening + booked - settled - active reservations``.  A reservation is
  approved once and is consumed exactly once by a posted settlement.
* A release may be cash-only or a documented defect offset, optionally split between
  cash and forfeiture.  Cash-against-retention-LG settlement is stage two and is not an
  exposed value here.
* Reversing a posted settlement restores the receivable and reopens the reservation when
  the approval still stands; cancelling an unpaid approval frees it.
* Money is quantized once at the document precision; tolerance is half a minor unit.
"""

from __future__ import annotations

import importlib.util
import sys
from decimal import Decimal
from pathlib import Path


def _load_engine():
    """Load the sibling pure engine in both the app and the forbidden-import offline suite."""
    try:
        from construction.services import ipc_engine as mod

        return mod
    except (ImportError, AssertionError):
        cached = sys.modules.get("ipc_engine")
        if cached is not None:
            return cached
        path = Path(__file__).resolve().with_name("ipc_engine.py")
        spec = importlib.util.spec_from_file_location("ipc_engine", path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Could not locate ipc_engine.py at {path}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["ipc_engine"] = mod
        spec.loader.exec_module(mod)
        return mod


_engine = _load_engine()
FINANCIAL_COMPONENT_DIRECTIONS = _engine.FINANCIAL_COMPONENT_DIRECTIONS
ZERO = _engine.ZERO
compute_canonical_sha256 = _engine.compute_canonical_sha256
dec_str = _engine.dec_str
round_currency = _engine.round_currency
to_decimal = _engine.to_decimal

POOL_KEY_VERSION = "ipc-held-fund-pool-key/v1"
RELEASE_HASH_VERSION = "ipc-held-fund-release-hash/v1"
SETTLEMENT_HASH_VERSION = "ipc-held-fund-settlement-hash/v1"

# A booking voucher normally names only the summary component.  When two or more
# releasable rules write the same canonical summary bucket, that component token can no
# longer identify which rule/pool owns the money.  An explicit rule detail may therefore
# be appended to the free-text allocation detail:
#
#     IPC-INVOICE::<invoice>::IPC-COMPONENT::<component>::IPC-RULE::<rule_code>
#
# The rule token is deliberately versionless (the rule code is the stable schedule key).
RULE_TOKEN = "IPC-RULE::"
_RULE_TOKEN_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_./")

RELEASABLE_ACCOUNTING_CLASS = "Refundable / Releasable Held Fund"
PATH_CASH = "Cash Release"
PATH_OFFSET = "Defect Offset"
PATH_LG = "Cash Against Retention LG"
VALID_SETTLEMENT_PATHS = frozenset({PATH_CASH, PATH_OFFSET, PATH_LG})
# Retained for callers that used the stage-one guard; stage two now enables the LG path.
STAGE_TWO_PATHS = frozenset()

STATUS_DRAFT = "Draft"
STATUS_PENDING_FINANCE = "Pending Finance Verification"
STATUS_FINANCE_VERIFIED = "Finance Verified"
STATUS_APPROVED = "Approved"
STATUS_SETTLED = "Settled"
STATUS_CANCELLED = "Cancelled"
RELEASE_STATUSES = frozenset(
    {
        STATUS_DRAFT,
        STATUS_PENDING_FINANCE,
        STATUS_FINANCE_VERIFIED,
        STATUS_APPROVED,
        STATUS_SETTLED,
        STATUS_CANCELLED,
    }
)
OPEN_RELEASE_STATUSES = frozenset(
    {STATUS_DRAFT, STATUS_PENDING_FINANCE, STATUS_FINANCE_VERIFIED, STATUS_APPROVED}
)

SETTLEMENT_NOT_SETTLED = "Not Settled"
SETTLEMENT_SETTLED = "Settled"
SETTLEMENT_REVERSED = "Reversed"
SETTLEMENT_STATES = frozenset({SETTLEMENT_NOT_SETTLED, SETTLEMENT_SETTLED, SETTLEMENT_REVERSED})

EVENT_SUBMIT_FINANCE = "Submit Finance Verification"
EVENT_APPROVE = "Approve"
EVENT_SETTLE = "Settle"
EVENT_CANCEL = "Cancel Approval"
EVENT_REVERSE = "Reverse Settlement"
EVENT_REOPEN = "Reopen Reservation"

TRIGGER_INITIAL_HANDOVER = "Initial Handover"
TRIGGER_FINAL_HANDOVER_DLP = "Final Handover + DLP"
TRIGGER_SOCIAL_INSURANCE_CLEARANCE = "Social Insurance Clearance"
TRIGGER_CUSTOM = "Custom Multi-Tranche"
RELEASE_TRIGGERS = frozenset(
    {
        TRIGGER_INITIAL_HANDOVER,
        TRIGGER_FINAL_HANDOVER_DLP,
        TRIGGER_SOCIAL_INSURANCE_CLEARANCE,
        TRIGGER_CUSTOM,
    }
)

# Held funds are settlement deductions.  Advance amortization, statutory withholding and
# contractual additions are not releasable pools under D-05.
NON_POOL_SUMMARY_BUCKETS = frozenset(
    {
        "Stockpiled Materials (Net)",
        "Materials Price Differences",
        "VAT Added",
        "VAT Withheld",
        "Advance Recovery",
        "Tax Withholding",
        "Commercial Adjustment",
        "Tax Adjustment / Reference",
    }
)
POOL_SUMMARY_BUCKETS = frozenset(
    bucket
    for bucket, direction in FINANCIAL_COMPONENT_DIRECTIONS.items()
    if direction == "Deduction" and bucket not in NON_POOL_SUMMARY_BUCKETS
)


class HeldFundError(ValueError):
    """A deterministic, testable held-fund policy failure."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _text(value) -> str:
    return str(value or "").strip()


def _require_text(value, label: str, code: str = "missing_field") -> str:
    text = _text(value)
    if not text:
        raise HeldFundError(code, f"{label} is required.")
    return text


def _money(value, label: str) -> Decimal:
    if isinstance(value, bool):
        raise HeldFundError("invalid_amount", f"{label} must be a number.")
    if isinstance(value, float):
        # Callers must pass Decimal or a decimal string; a binary float is not money.
        raise HeldFundError("invalid_amount", f"{label} cannot be a binary float.")
    amount = to_decimal(value)
    if not amount.is_finite():
        raise HeldFundError("invalid_amount", f"{label} must be finite.")
    return amount


def tolerance(precision: int = 2) -> Decimal:
    return Decimal(1).scaleb(-int(precision)) / Decimal(2)


def canonical_pool_key(
    *,
    company,
    project,
    customer,
    contract_reference,
    currency,
    pool_code,
) -> str:
    """Return the stable, readable pooled dimension key.

    The six dimensions are the contract/pool identity approved in D-05.  A component
    such as ``Initial Retention`` with two rules is still one pool per contract; the
    service refuses more than one active releasable rule for the same bucket.
    """
    parts = [
        _require_text(company, "Company"),
        _require_text(project, "Project"),
        _require_text(customer, "Customer"),
        _require_text(contract_reference, "Contract reference"),
        _require_text(currency, "Currency"),
        _require_text(pool_code, "Pool code"),
    ]
    for part in parts:
        if "::" in part:
            raise HeldFundError("invalid_pool_key", "Pool identity values cannot contain '::'.")
    return "::".join(parts)


def validate_pool_bucket(summary_bucket: str, accounting_class: str, *, is_releasable=1) -> str:
    bucket = _require_text(summary_bucket, "Summary bucket")
    if accounting_class != RELEASABLE_ACCOUNTING_CLASS:
        raise HeldFundError(
            "not_releasable",
            "Only a Refundable / Releasable Held Fund deduction can own a held-fund pool.",
        )
    if not int(is_releasable or 0):
        raise HeldFundError("not_releasable", "The deduction type must be marked releasable.")
    if bucket not in POOL_SUMMARY_BUCKETS:
        raise HeldFundError(
            "unsupported_pool_bucket",
            f"Summary bucket '{bucket}' is not a releasable settlement deduction.",
        )
    return bucket


def releasable_rule_bucket(summary_bucket, accounting_class, *, is_releasable=1) -> str | None:
    """Return the pool bucket for a releasable rule, or ``None`` for a legitimate skip.

    A mixed §4.2 schedule also contains stockpile, advance, tax and other non-refundable
    rules.  They are not releasable pools and must be skipped silently.  Only a rule that
    explicitly flags itself releasable but names an unsupported bucket is a configuration
    error and is rejected by :func:`validate_pool_bucket`.
    """
    if accounting_class != RELEASABLE_ACCOUNTING_CLASS:
        return None
    if not int(is_releasable or 0):
        return None
    return validate_pool_bucket(
        summary_bucket, accounting_class, is_releasable=is_releasable
    )


def parse_rule_token(raw: str | None) -> str | None:
    """Return the explicit ``IPC-RULE::<rule_code>`` detail, if present."""
    text = str(raw or "")
    index = text.upper().find(RULE_TOKEN)
    if index < 0:
        return None
    tail = text[index + len(RULE_TOKEN) :]
    token = []
    for char in tail:
        if char in _RULE_TOKEN_CHARS:
            token.append(char)
            continue
        break
    value = "".join(token).strip()
    return value or None


def strip_rule_token(raw: str | None) -> str:
    """Remove an ``IPC-RULE::<rule_code>`` suffix from free-text allocation detail."""
    text = str(raw or "")
    upper = text.upper()
    index = upper.find(RULE_TOKEN)
    if index < 0:
        return text.strip()
    head = text[:index]
    if head.endswith("::"):
        head = head[:-2]
    return head.strip()


def booked_row_owned(*, rule_code: str | None, pool_rule_code: str | None, sibling_count) -> bool:
    """Decide which pool owns a booked GL row.

    * An explicit rule detail owns the row only for that rule.
    * Without detail, a single releasable pool on the account/bucket keeps the legacy
      component-token behaviour.
    * Without detail and with siblings, the row is ambiguous and must fail closed rather
      than be counted in every pool.
    """
    rule = _text(rule_code)
    if rule:
        return rule == _text(pool_rule_code)
    return int(sibling_count or 0) <= 1


def validate_release_amounts(
    *,
    settlement_path: str,
    release_amount,
    cash_amount,
    offset_amount,
    precision: int = 2,
    rounding_mode: str = "ROUND_HALF_UP",
) -> dict:
    """Validate the tranche amount and its cash/offset split."""
    path = _require_text(settlement_path, "Settlement path")
    if path in STAGE_TWO_PATHS:
        raise HeldFundError(
            "stage_two_path",
            "Cash against a retention LG belongs to stage two and is not available yet.",
        )
    if path not in VALID_SETTLEMENT_PATHS:
        raise HeldFundError("unsupported_settlement_path", f"Unsupported settlement path: {path}.")
    total = round_currency(
        _money(release_amount, "Release amount"), precision=precision, rounding_mode=rounding_mode
    )
    cash = round_currency(
        _money(cash_amount, "Cash amount"), precision=precision, rounding_mode=rounding_mode
    )
    offset = round_currency(
        _money(offset_amount, "Offset amount"), precision=precision, rounding_mode=rounding_mode
    )
    if total <= ZERO:
        raise HeldFundError("invalid_amount", "Release amount must be positive.")
    if cash < ZERO or offset < ZERO:
        raise HeldFundError("invalid_amount", "Cash and offset amounts cannot be negative.")
    if abs((cash + offset) - total) > tolerance(precision):
        raise HeldFundError(
            "split_mismatch",
            "Cash plus documented offset must equal the release amount.",
        )
    if path == PATH_CASH:
        if offset != ZERO or cash != total:
            raise HeldFundError(
                "cash_release_split",
                "A cash release cannot carry a defect offset.",
            )
    elif path == PATH_LG:
        if offset != ZERO or cash != total:
            raise HeldFundError(
                "lg_release_split",
                "A cash release against a retention LG is cash-only; record any defect separately.",
            )
    elif path == PATH_OFFSET:
        if offset <= ZERO:
            raise HeldFundError(
                "offset_required",
                "A documented defect offset requires a positive offset amount.",
            )
    return {
        "settlement_path": path,
        "release_amount": total,
        "cash_amount": cash,
        "offset_amount": offset,
        "has_cash": cash > ZERO,
        "has_offset": offset > ZERO,
        "is_split": cash > ZERO and offset > ZERO,
    }


def pool_balances(
    *,
    opening_booked_balance,
    booked_withholdings,
    settled_releases,
    active_reservations,
) -> dict:
    """Return the four tracked amounts and the signed available balance.

    Negative component amounts indicate corrupt/inconsistent ledger data and are
    rejected rather than silently clamped; the service then fails closed and asks Finance
    to reconcile instead of releasing money from a broken pool.
    """
    opening = _money(opening_booked_balance, "Opening booked balance")
    booked = _money(booked_withholdings, "Booked withholdings")
    settled = _money(settled_releases, "Settled releases")
    reserved = _money(active_reservations, "Active reservations")
    for label, value in (
        ("Opening booked balance", opening),
        ("Booked withholdings", booked),
        ("Settled releases", settled),
        ("Active reservations", reserved),
    ):
        if value < ZERO:
            raise HeldFundError("negative_pool_component", f"{label} cannot be negative.")
    available = opening + booked - settled - reserved
    return {
        "opening_booked_balance": opening,
        "booked_withholdings": booked,
        "settled_releases": settled,
        "active_reservations": reserved,
        "available_amount": available,
        "cash_and_booked": opening + booked,
    }


def ensure_release_fits(
    *,
    available_amount,
    requested_amount,
    precision: int = 2,
) -> dict:
    available = _money(available_amount, "Available amount")
    requested = _money(requested_amount, "Requested amount")
    if requested <= ZERO:
        raise HeldFundError("invalid_amount", "Requested release amount must be positive.")
    tol = tolerance(precision)
    if requested > available + tol:
        raise HeldFundError(
            "insufficient_available",
            f"Requested {dec_str(requested)} exceeds the available {dec_str(available)}.",
        )
    return {
        "requested_amount": requested,
        "available_before": available,
        "available_after": available - requested,
    }


def certified_awaiting_booking(
    *,
    certified_cumulative,
    opening_certified,
    booked_withholdings,
) -> dict:
    """Show certified-but-unbooked separately from the ledger-backed balance.

    The pool's available amount never uses this figure.  A negative difference means more
    was booked than certified since the cutover, which Finance must reconcile.
    """
    certified = _money(certified_cumulative, "Certified cumulative")
    opening = _money(opening_certified, "Opening certified cumulative")
    booked = _money(booked_withholdings, "Booked withholdings")
    certified_since_cutover = certified - opening
    awaiting = certified_since_cutover - booked
    return {
        "certified_cumulative": certified,
        "opening_certified": opening,
        "certified_since_cutover": certified_since_cutover,
        "certified_awaiting_booking": awaiting if awaiting > ZERO else ZERO,
        "certified_over_booked": (-awaiting) if awaiting < ZERO else ZERO,
        "certified_difference": awaiting,
    }


# ---------------------------------------------------------------------------
# State machine and reservation effects
# ---------------------------------------------------------------------------

_ALLOWED_EVENTS = {
    (STATUS_DRAFT, EVENT_SUBMIT_FINANCE),
    (STATUS_PENDING_FINANCE, EVENT_SUBMIT_FINANCE),
    (STATUS_FINANCE_VERIFIED, EVENT_APPROVE),
    (STATUS_APPROVED, EVENT_SETTLE),
    (STATUS_APPROVED, EVENT_CANCEL),
    (STATUS_PENDING_FINANCE, EVENT_CANCEL),
    (STATUS_FINANCE_VERIFIED, EVENT_CANCEL),
    (STATUS_SETTLED, EVENT_REVERSE),
    (STATUS_SETTLED, EVENT_CANCEL),  # only after the settlement voucher is reversed
    (STATUS_SETTLED, EVENT_SETTLE),  # explicit retry; rejected as already settled
    (STATUS_APPROVED, EVENT_REOPEN),
}


def validate_transition(
    *,
    status: str,
    event: str,
    settlement_state: str = SETTLEMENT_NOT_SETTLED,
    reservation_active: int = 0,
) -> str:
    """Validate a release lifecycle transition and return the resulting status."""
    current = _require_text(status, "Release status")
    action = _require_text(event, "Release event")
    settlement = _require_text(settlement_state, "Settlement state") or SETTLEMENT_NOT_SETTLED
    if (current, action) not in _ALLOWED_EVENTS:
        raise HeldFundError(
            "invalid_transition",
            f"Cannot {action.lower()} a release in status '{current}'.",
        )
    if action == EVENT_APPROVE and current != STATUS_FINANCE_VERIFIED:
        raise HeldFundError("invalid_transition", "Finance verification is required before approval.")
    if action == EVENT_SETTLE:
        if settlement == SETTLEMENT_SETTLED:
            raise HeldFundError("already_settled", "The release is already settled.")
        if settlement == SETTLEMENT_REVERSED:
            raise HeldFundError(
                "settlement_reversed",
                "A reversed settlement cannot be settled again; reopen the reservation first.",
            )
        if not int(reservation_active or 0):
            raise HeldFundError("reservation_missing", "The release has no active reservation.")
        return STATUS_SETTLED
    if action == EVENT_CANCEL and settlement == SETTLEMENT_SETTLED:
        raise HeldFundError(
            "settlement_posted",
            "Reverse the posted settlement voucher before cancelling the approval.",
        )
    if action == EVENT_REVERSE:
        if settlement != SETTLEMENT_SETTLED:
            raise HeldFundError("not_settled", "Only a posted settlement can be reversed.")
        return STATUS_APPROVED
    if action == EVENT_CANCEL:
        return STATUS_CANCELLED
    if action == EVENT_REOPEN:
        if settlement != SETTLEMENT_REVERSED:
            raise HeldFundError("not_reversed", "Only a reversed settlement can reopen a reservation.")
        return STATUS_APPROVED
    if action == EVENT_SUBMIT_FINANCE:
        return STATUS_PENDING_FINANCE
    if action == EVENT_APPROVE:
        return STATUS_APPROVED
    raise HeldFundError("invalid_transition", f"Unsupported release event: {action}.")


def reservation_effect(
    *,
    status: str,
    settlement_state: str,
    reservation_active: int,
    event: str,
) -> dict:
    """Return the reservation/settlement flags after a lifecycle event.

    This is the single place the approved-reservation arithmetic is defined, so approval,
    settlement, cancellation and reversal cannot drift apart.
    """
    current_status = _require_text(status, "Release status")
    current_settlement = _require_text(settlement_state, "Settlement state") or SETTLEMENT_NOT_SETTLED
    active = 1 if int(reservation_active or 0) else 0
    new_status = validate_transition(
        status=current_status,
        event=event,
        settlement_state=current_settlement,
        reservation_active=active,
    )
    if event == EVENT_APPROVE:
        return {
            "status": new_status,
            "settlement_state": SETTLEMENT_NOT_SETTLED,
            "reservation_active": 1,
        }
    if event == EVENT_SETTLE:
        return {
            "status": new_status,
            "settlement_state": SETTLEMENT_SETTLED,
            "reservation_active": 0,
        }
    if event == EVENT_CANCEL:
        return {
            "status": new_status,
            "settlement_state": current_settlement,
            "reservation_active": 0,
        }
    if event == EVENT_REVERSE:
        return {
            "status": new_status,
            "settlement_state": SETTLEMENT_REVERSED,
            "reservation_active": 1,
        }
    if event == EVENT_REOPEN:
        return {
            "status": new_status,
            "settlement_state": SETTLEMENT_NOT_SETTLED,
            "reservation_active": 1,
        }
    return {
        "status": new_status,
        "settlement_state": current_settlement,
        "reservation_active": active,
    }


# ---------------------------------------------------------------------------
# Canonical hashes and idempotency
# ---------------------------------------------------------------------------

def _release_payload(
    *,
    pool_key,
    release_amount,
    cash_amount,
    offset_amount,
    settlement_path,
    release_trigger,
    tranche_reference,
    evidence_sha256,
    offset_expense_account,
    bank_account,
    posting_date,
    retention_guarantee="",
    lg_cover_reserved_amount="0",
    prepared_by="",
    finance_verified_by="",
    commercial_approved_by="",
) -> dict:
    payload = {
        "version": RELEASE_HASH_VERSION,
        "pool_key": _text(pool_key),
        "release_amount": dec_str(_money(release_amount, "Release amount")),
        "cash_amount": dec_str(_money(cash_amount, "Cash amount")),
        "offset_amount": dec_str(_money(offset_amount, "Offset amount")),
        "settlement_path": _text(settlement_path),
        "release_trigger": _text(release_trigger),
        "tranche_reference": _text(tranche_reference),
        "evidence_sha256": _text(evidence_sha256).lower(),
        "offset_expense_account": _text(offset_expense_account),
        "bank_account": _text(bank_account),
        "posting_date": _text(posting_date)[:10],
        "prepared_by": _text(prepared_by),
        "finance_verified_by": _text(finance_verified_by),
        "commercial_approved_by": _text(commercial_approved_by),
    }
    if _text(settlement_path) == PATH_LG:
        # Only the LG path binds cover.  Keeping the keys out of the cash/offset payload
        # preserves every already-approved stage-one release hash.
        payload["retention_guarantee"] = _text(retention_guarantee)
        payload["lg_cover_reserved_amount"] = dec_str(
            _money(lg_cover_reserved_amount, "LG cover reserved amount")
        )
    return payload


def release_payload_hash(**kwargs) -> str:
    return compute_canonical_sha256(_release_payload(**kwargs))


def approval_hash(
    *,
    pool_key,
    release_amount,
    cash_amount,
    offset_amount,
    settlement_path,
    release_trigger,
    tranche_reference,
    evidence_sha256,
    offset_expense_account,
    bank_account,
    posting_date,
    retention_guarantee="",
    lg_cover_reserved_amount="0",
    prepared_by,
    finance_verified_by,
    commercial_approved_by,
    approval_time,
) -> str:
    payload = _release_payload(
        pool_key=pool_key,
        release_amount=release_amount,
        cash_amount=cash_amount,
        offset_amount=offset_amount,
        settlement_path=settlement_path,
        release_trigger=release_trigger,
        tranche_reference=tranche_reference,
        evidence_sha256=evidence_sha256,
        offset_expense_account=offset_expense_account,
        bank_account=bank_account,
        posting_date=posting_date,
        retention_guarantee=retention_guarantee,
        lg_cover_reserved_amount=lg_cover_reserved_amount,
        prepared_by=prepared_by,
        finance_verified_by=finance_verified_by,
        commercial_approved_by=commercial_approved_by,
    )
    payload["approval_time"] = _text(approval_time)
    return compute_canonical_sha256(payload)


def settlement_identity(
    *,
    release_name,
    pool_key,
    release_amount,
    settlement_voucher_type,
    settlement_voucher_no,
    posting_date,
) -> dict:
    return {
        "version": SETTLEMENT_HASH_VERSION,
        "release": _text(release_name),
        "pool_key": _text(pool_key),
        "release_amount": dec_str(_money(release_amount, "Release amount")),
        "settlement_voucher_type": _text(settlement_voucher_type),
        "settlement_voucher_no": _text(settlement_voucher_no),
        "posting_date": _text(posting_date)[:10],
    }


def settlement_hash(**kwargs) -> str:
    return compute_canonical_sha256(settlement_identity(**kwargs))


def operation_fingerprint(payload: dict) -> str:
    """Deterministic identity for an idempotent retry of the same operation."""
    return compute_canonical_sha256({"version": POOL_KEY_VERSION, "payload": payload})


def release_operation_fingerprint(
    *,
    pool_key,
    release_amount,
    cash_amount,
    offset_amount,
    settlement_path,
    release_trigger,
    tranche_reference,
    evidence_sha256,
    offset_expense_account,
    bank_account,
    posting_date,
    retention_guarantee="",
    lg_cover_reserved_amount="0",
) -> str:
    return compute_canonical_sha256(
        {
            "version": POOL_KEY_VERSION,
            "operation": "held-fund-release",
            "payload": _release_payload(
                pool_key=pool_key,
                release_amount=release_amount,
                cash_amount=cash_amount,
                offset_amount=offset_amount,
                settlement_path=settlement_path,
                release_trigger=release_trigger,
                tranche_reference=tranche_reference,
                evidence_sha256=evidence_sha256,
                offset_expense_account=offset_expense_account,
                bank_account=bank_account,
                posting_date=posting_date,
                retention_guarantee=retention_guarantee,
                lg_cover_reserved_amount=lg_cover_reserved_amount,
            ),
        }
    )


def settlement_operation_fingerprint(
    *,
    release_name,
    pool_key,
    release_amount,
    settlement_path,
    cash_amount,
    offset_amount,
    bank_account,
    offset_expense_account,
    posting_date,
) -> str:
    return compute_canonical_sha256(
        {
            "version": POOL_KEY_VERSION,
            "operation": "held-fund-settlement",
            "release": _text(release_name),
            "pool_key": _text(pool_key),
            "release_amount": dec_str(_money(release_amount, "Release amount")),
            "settlement_path": _text(settlement_path),
            "cash_amount": dec_str(_money(cash_amount, "Cash amount")),
            "offset_amount": dec_str(_money(offset_amount, "Offset amount")),
            "bank_account": _text(bank_account),
            "offset_expense_account": _text(offset_expense_account),
            "posting_date": _text(posting_date)[:10],
        }
    )


def build_settlement_rows(
    *,
    release_amount,
    cash_amount,
    offset_amount,
    settlement_path,
    bank_account,
    offset_expense_account,
    precision: int = 2,
    rounding_mode: str = "ROUND_HALF_UP",
) -> list[dict]:
    """Return the balanced debit/credit shape for the release Journal Entry.

    The pool receivable is credited for the whole tranche.  Cash is debited to the bank
    account; a documented defect offset is debited to the approved expense/contra account.
    The service resolves and validates the actual GL accounts and dimensions.
    """
    split = validate_release_amounts(
        settlement_path=settlement_path,
        release_amount=release_amount,
        cash_amount=cash_amount,
        offset_amount=offset_amount,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    bank = _text(bank_account)
    offset_account = _text(offset_expense_account)
    if split["has_cash"] and not bank:
        raise HeldFundError("bank_account_required", "A cash release requires a bank account.")
    if split["has_offset"] and not offset_account:
        raise HeldFundError(
            "offset_account_required",
            "A documented defect offset requires an approved expense/contra account.",
        )
    rows = []
    if split["has_cash"]:
        rows.append({"side": "debit", "kind": "cash", "account": bank, "amount": split["cash_amount"]})
    if split["has_offset"]:
        rows.append(
            {
                "side": "debit",
                "kind": "offset",
                "account": offset_account,
                "amount": split["offset_amount"],
            }
        )
    rows.append({"side": "credit", "kind": "pool", "amount": split["release_amount"]})
    debits = sum((row["amount"] for row in rows if row["side"] == "debit"), ZERO)
    credits = sum((row["amount"] for row in rows if row["side"] == "credit"), ZERO)
    if debits != credits:
        raise HeldFundError("unbalanced_settlement", "Release settlement rows are not balanced.")
    return rows
