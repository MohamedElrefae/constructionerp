"""Pure-Python Decimal bank-facility and guarantee rules (Slice 3C, stage two).

Zero Frappe/ERPNext imports and zero binary floating-point arithmetic.  The module is
loaded directly by the offline suite and reused by ``ipc_bank_guarantee_service``, the
DocType controllers and the held-fund retention-LG settlement path.

Design contract (``docs/ai/work-items/construction-erp/planning/
deductions-financial-relationships-plan.md`` §§5, 6, 9 and D-05–D-07):

* A facility is identified by ``company / issuing bank / facility reference / currency``.
  Exposure is recomputed from live guarantees; a new issue or increase must fit the
  remaining limit in the facility currency.
* A construction guarantee is a one-to-one extension of one submitted native ERPNext
  ``Bank Guarantee``.  The native instrument carries the bank facts; the extension carries
  the contract scope, customer beneficiary, four LG categories, margin and the endorsed
  event ledger.  No purchase order or supplier is invented.
* Only bank-confirmed, effective events move face or margin.  A bank endorsement changes
  face exposure and never changes cash margin; a cash-margin refund is a distinct event
  with its own bank advice.
* Expiry alone never releases cover.  A return or reduction needs a bank confirmation.
* An advance guarantee reduction request is bounded by the written coverage terms, the
  remaining advance principal and recoveries that are eligible but not already applied.
* A retention LG can cover a D-05 cash release only when it is an accepted, endorsed
  Retention Guarantee for the same beneficiary, company, contract and currency, is valid
  on the release date, and has unused face.  Unused cover is reserved once.
* Liquidation uses the actual margin applied and the actual bank-funded shortfall from the
  bank advice; it never assumes the whole call is margin-funded.
* Money is quantized once at the document precision; tolerance is half a minor unit.
"""

from __future__ import annotations

import importlib.util
import sys
from decimal import Decimal
from pathlib import Path


def _load_engine():
    """Load the sibling pure engine in both the app and the offline suite."""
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
ZERO = _engine.ZERO
compute_canonical_sha256 = _engine.compute_canonical_sha256
dec_str = _engine.dec_str
round_currency = _engine.round_currency
to_decimal = _engine.to_decimal

FACILITY_KEY_VERSION = "ipc-bank-facility-key/v1"
GUARANTEE_KEY_VERSION = "ipc-contract-guarantee/v1"
EVENT_HASH_VERSION = "ipc-contract-lg-event/v1"
EVENT_OPERATION_VERSION = "ipc-contract-lg-event-operation/v1"
COVER_HASH_VERSION = "ipc-retention-lg-cover/v1"

LG_BID = "Bid Bond"
LG_PERFORMANCE = "Performance Bond"
LG_ADVANCE = "Advance Payment Guarantee"
LG_RETENTION = "Retention Guarantee"
LG_TYPES = (LG_BID, LG_PERFORMANCE, LG_ADVANCE, LG_RETENTION)

FACILITY_DRAFT = "Draft"
FACILITY_ACTIVE = "Active"
FACILITY_CLOSED = "Closed"
FACILITY_STATUSES = frozenset({FACILITY_DRAFT, FACILITY_ACTIVE, FACILITY_CLOSED})

GUARANTEE_DRAFT = "Draft"
GUARANTEE_ISSUED = "Issued"
GUARANTEE_PARTIALLY_REDUCED = "Partially Reduced"
GUARANTEE_EXTENDED = "Extended / Renewed"
GUARANTEE_RETURNED = "Released / Returned"
GUARANTEE_LIQUIDATED = "Liquidated"
GUARANTEE_CANCELLED = "Cancelled"
GUARANTEE_STATUSES = frozenset(
    {
        GUARANTEE_DRAFT,
        GUARANTEE_ISSUED,
        GUARANTEE_PARTIALLY_REDUCED,
        GUARANTEE_EXTENDED,
        GUARANTEE_RETURNED,
        GUARANTEE_LIQUIDATED,
        GUARANTEE_CANCELLED,
    }
)
# Statuses whose face is still part of the live facility exposure.
LIVE_GUARANTEE_STATUSES = frozenset({GUARANTEE_ISSUED, GUARANTEE_PARTIALLY_REDUCED, GUARANTEE_EXTENDED})

EVENT_ISSUANCE = "Issuance"
EVENT_RENEWAL = "Quarterly Renewal / Extension"
EVENT_REDUCTION = "Progressive IPC Reduction"
EVENT_MARGIN_REFUND = "Cash Margin Release"
EVENT_RETURN = "Full Release / Return of Original LG"
EVENT_LIQUIDATION = "Employer Liquidation (Call)"
EVENT_EXPIRY = "Expiry Lapse (No Release)"
EFFECTIVE_EVENT_TYPES = frozenset(
    {
        EVENT_ISSUANCE,
        EVENT_RENEWAL,
        EVENT_REDUCTION,
        EVENT_MARGIN_REFUND,
        EVENT_RETURN,
        EVENT_LIQUIDATION,
    }
)
EVENT_TYPES = EFFECTIVE_EVENT_TYPES | {EVENT_EXPIRY}

REQUEST_REQUESTED = "Requested"
REQUEST_ENDORSED = "Bank Endorsed"
REQUEST_PARTIALLY_ENDORSED = "Partially Endorsed"
REQUEST_REJECTED = "Rejected"
REQUEST_CANCELLED = "Cancelled"
REQUEST_STATUSES = frozenset(
    {REQUEST_REQUESTED, REQUEST_ENDORSED, REQUEST_PARTIALLY_ENDORSED, REQUEST_REJECTED, REQUEST_CANCELLED}
)

MARGIN_CURRENT = "Current Asset"
MARGIN_NON_CURRENT = "Non-current Asset"
MARGIN_CLASSIFICATIONS = (MARGIN_CURRENT, MARGIN_NON_CURRENT)

DEFAULT_COVERAGE_RATIO = "1"
DEFAULT_PRECISION = 2


class BankGuaranteeError(ValueError):
    """A deterministic, testable treasury policy failure."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _text(value) -> str:
    return str(value or "").strip()


def _require_text(value, label: str, code: str = "missing_field") -> str:
    text = _text(value)
    if not text:
        raise BankGuaranteeError(code, f"{label} is required.")
    return text


def values_match(meta, fieldname, left, right) -> bool:
    """Compare an immutable document field without float/string false positives.

    Frappe loads Currency/Percent/Float values as binary floats while the governed service
    re-stamps them as decimal strings.  The immutable-field guards must compare the value,
    not its Python representation.
    """
    df = meta.get_field(fieldname) if hasattr(meta, "get_field") else None
    fieldtype = (df.fieldtype if df else "") or ""
    if fieldtype in ("Currency", "Percent", "Float", "Int", "Check"):
        return dec_str(to_decimal(left)) == dec_str(to_decimal(right))
    if fieldtype in ("Datetime", "Date"):
        return str(left or "") == str(right or "")
    return (left or "") == (right or "")


def _money(value, label: str) -> Decimal:
    if isinstance(value, bool):
        raise BankGuaranteeError("invalid_amount", f"{label} must be a number.")
    if isinstance(value, float):
        raise BankGuaranteeError("invalid_amount", f"{label} cannot be a binary float.")
    amount = to_decimal(value)
    if not amount.is_finite():
        raise BankGuaranteeError("invalid_amount", f"{label} must be finite.")
    return amount


def _positive(value, label: str) -> Decimal:
    amount = _money(value, label)
    if amount <= ZERO:
        raise BankGuaranteeError("invalid_amount", f"{label} must be positive.")
    return amount


def _non_negative(value, label: str) -> Decimal:
    amount = _money(value, label)
    if amount < ZERO:
        raise BankGuaranteeError("invalid_amount", f"{label} cannot be negative.")
    return amount


def _ratio(value, label: str = "Coverage ratio") -> Decimal:
    ratio = _money(value, label)
    if ratio < ZERO:
        raise BankGuaranteeError("invalid_ratio", f"{label} cannot be negative.")
    return ratio


def tolerance(precision: int = DEFAULT_PRECISION) -> Decimal:
    return Decimal(1).scaleb(-int(precision)) / Decimal(2)


def _round(value, precision: int, rounding_mode: str) -> Decimal:
    return round_currency(value, precision=precision, rounding_mode=rounding_mode)


def canonical_facility_key(*, company, issuing_bank, facility_reference, currency) -> str:
    parts = [
        _require_text(company, "Company"),
        _require_text(issuing_bank, "Issuing bank"),
        _require_text(facility_reference, "Facility reference"),
        _require_text(currency, "Facility currency"),
    ]
    for part in parts:
        if "::" in part:
            raise BankGuaranteeError("invalid_facility_key", "Facility identity values cannot contain '::'.")
    return "::".join(parts)


def canonical_guarantee_key(
    *, company, project, customer, contract_reference, currency, bank_lg_number
) -> str:
    parts = [
        _require_text(company, "Company"),
        _require_text(project, "Project"),
        _require_text(customer, "Customer beneficiary"),
        _require_text(contract_reference, "Contract reference"),
        _require_text(currency, "Guarantee currency"),
        _require_text(bank_lg_number, "Bank LG number"),
    ]
    for part in parts:
        if "::" in part:
            raise BankGuaranteeError(
                "invalid_guarantee_key", "Guarantee identity values cannot contain '::'."
            )
    return "::".join(parts)


def validate_lg_type(lg_type: str, *, has_advance_policy=0, retention_cover_path=0) -> str:
    value = _require_text(lg_type, "LG category")
    if value not in LG_TYPES:
        raise BankGuaranteeError("invalid_lg_type", f"Unsupported LG category: {value}.")
    if has_advance_policy and value != LG_ADVANCE:
        raise BankGuaranteeError(
            "advance_policy_lg_type",
            "An advance recovery policy can only be linked to an Advance Payment Guarantee.",
        )
    if retention_cover_path and value != LG_RETENTION:
        raise BankGuaranteeError(
            "retention_cover_lg_type",
            "A retention cash release can only be covered by a Retention Guarantee.",
        )
    return value


# ---------------------------------------------------------------------------
# Facility capacity
# ---------------------------------------------------------------------------


def facility_capacity(
    *, facility_limit, utilized_exposure, precision=DEFAULT_PRECISION, rounding_mode="ROUND_HALF_UP"
) -> dict:
    limit = _non_negative(facility_limit, "Facility limit")
    utilized = _non_negative(utilized_exposure, "Utilized exposure")
    available = limit - utilized
    return {
        "facility_limit": limit,
        "utilized_exposure": utilized,
        "available_capacity": available,
        "is_over_limit": utilized > limit + tolerance(precision),
    }


def ensure_facility_capacity(
    *, facility_limit, utilized_exposure, requested_exposure, precision=DEFAULT_PRECISION
) -> dict:
    """Refuse an additional issue or increase that would exceed the facility limit."""
    requested = _non_negative(requested_exposure, "Requested exposure")
    state = facility_capacity(
        facility_limit=facility_limit, utilized_exposure=utilized_exposure, precision=precision
    )
    if requested > state["available_capacity"] + tolerance(precision):
        raise BankGuaranteeError(
            "facility_over_limit",
            f"Requested {dec_str(requested)} exceeds the available facility capacity {dec_str(state['available_capacity'])}.",
        )
    return {
        **state,
        "requested_exposure": requested,
        "available_after": state["available_capacity"] - requested,
    }


def convert_to_facility_currency(
    *, amount, exchange_rate, precision=DEFAULT_PRECISION, rounding_mode="ROUND_HALF_UP"
) -> Decimal:
    value = _non_negative(amount, "Guarantee amount")
    rate = _positive(exchange_rate, "Exchange rate")
    return _round(value * rate, precision, rounding_mode)


def facility_exposure_from_guarantees(
    guarantees, *, facility_currency: str, precision=DEFAULT_PRECISION
) -> dict:
    """Recompute live facility commitment from current guarantee documents.

    ``guarantees`` is an iterable of mapping-like rows with ``currency``,
    ``exchange_rate``, ``current_active_face_value`` and ``status``.  A guarantee in
    another currency is converted with its recorded Finance-approved rate; a missing rate
    for a foreign guarantee fails closed.
    """
    total = ZERO
    by_currency = {}
    for row in guarantees or ():
        if (row.get("status") or "") not in LIVE_GUARANTEE_STATUSES:
            continue
        face = _non_negative(row.get("current_active_face_value"), "Guarantee active face")
        currency = _text(row.get("currency"))
        if currency == facility_currency:
            converted = face
        else:
            rate = row.get("exchange_rate")
            if not rate:
                raise BankGuaranteeError(
                    "missing_exchange_rate",
                    f"Guarantee in {currency} has no recorded exchange rate to {facility_currency}.",
                )
            converted = convert_to_facility_currency(amount=face, exchange_rate=rate, precision=precision)
        total += converted
        by_currency[currency] = by_currency.get(currency, ZERO) + face
    return {
        "utilized_exposure": total,
        "by_currency": {key: value for key, value in sorted(by_currency.items())},
    }


# ---------------------------------------------------------------------------
# Guarantee exposure, event effects and status
# ---------------------------------------------------------------------------


def guarantee_exposure(
    *,
    original_face_value,
    confirmed_reductions,
    called_amount,
    initial_cash_margin,
    margin_refunds,
    margin_applied_on_call,
    precision=DEFAULT_PRECISION,
) -> dict:
    original = _non_negative(original_face_value, "Original face value")
    reductions = _non_negative(confirmed_reductions, "Confirmed reductions")
    called = _non_negative(called_amount, "Called amount")
    initial_margin = _non_negative(initial_cash_margin, "Initial cash margin")
    refunds = _non_negative(margin_refunds, "Margin refunds")
    applied = _non_negative(margin_applied_on_call, "Margin applied on call")
    if reductions + called > original + tolerance(precision):
        raise BankGuaranteeError(
            "face_over_released", "Confirmed reductions and calls exceed the original face value."
        )
    if refunds + applied > initial_margin + tolerance(precision):
        raise BankGuaranteeError(
            "margin_over_released", "Margin refunds and calls exceed the initial cash margin."
        )
    return {
        "original_face_value": original,
        "confirmed_reductions": reductions,
        "called_amount": called,
        "active_face_value": original - reductions - called,
        "initial_cash_margin": initial_margin,
        "margin_refunds": refunds,
        "margin_applied_on_call": applied,
        "cash_margin_held": initial_margin - refunds - applied,
    }


def assert_bank_confirmation(
    *, event_type: str, bank_reference, bank_confirmed, evidence_reference=""
) -> str:
    """Only an effective, bank-confirmed event may post to the ledger.

    Expiry is deliberately not an effective event; it records an alert and leaves the
    exposure open until the bank confirms a return or reduction.
    """
    kind = _require_text(event_type, "Event type")
    if kind not in EVENT_TYPES:
        raise BankGuaranteeError("invalid_event_type", f"Unsupported guarantee event: {kind}.")
    reference = _text(bank_reference)
    if not reference:
        raise BankGuaranteeError(
            "bank_reference_required",
            "A bank advice reference is required for a guarantee event.",
        )
    if kind in EFFECTIVE_EVENT_TYPES and not int(bank_confirmed or 0):
        raise BankGuaranteeError(
            "bank_confirmation_required",
            "An effective guarantee event requires confirmed bank advice.",
        )
    if kind in EFFECTIVE_EVENT_TYPES and not _text(evidence_reference):
        raise BankGuaranteeError(
            "evidence_required", "An effective guarantee event requires bank advice evidence."
        )
    return reference


def event_effect(
    *,
    event_type,
    active_face,
    margin_held,
    amount=0,
    margin_amount=0,
    commission_amount=0,
    called_amount=0,
    shortfall_amount=0,
    old_expiry=None,
    new_expiry=None,
    precision=DEFAULT_PRECISION,
    rounding_mode="ROUND_HALF_UP",
) -> dict:
    """Apply one bank-confirmed event to the guarantee's live balances.

    The result is intentionally independent of the database so the same arithmetic is
    used by Desk validation, the governed service and the offline fixtures.
    """
    kind = _require_text(event_type, "Event type")
    if kind not in EVENT_TYPES:
        raise BankGuaranteeError("invalid_event_type", f"Unsupported guarantee event: {kind}.")
    face = _non_negative(active_face, "Active face value")
    margin = _non_negative(margin_held, "Cash margin held")
    amount = _non_negative(amount, "Face movement")
    margin_amount = _non_negative(margin_amount, "Margin movement")
    commission = _non_negative(commission_amount, "Commission amount")
    called = _non_negative(called_amount, "Called amount")
    shortfall = _non_negative(shortfall_amount, "Bank-funded shortfall")
    tol = tolerance(precision)

    new_face = face
    new_margin = margin
    if kind == EVENT_ISSUANCE:
        if face > tol:
            raise BankGuaranteeError("already_issued", "An issuance event requires an unissued guarantee.")
        if amount <= ZERO:
            raise BankGuaranteeError("invalid_amount", "Issuance requires a positive face value.")
        if margin_amount <= ZERO and margin > ZERO:
            raise BankGuaranteeError("invalid_margin", "Issuance margin is inconsistent.")
        new_face = amount
        new_margin = margin + margin_amount
    elif kind == EVENT_RENEWAL:
        if amount or margin_amount:
            raise BankGuaranteeError(
                "renewal_movement",
                "A renewal changes the expiry and commission only; face and margin remain.",
            )
        if not old_expiry or not new_expiry:
            raise BankGuaranteeError("renewal_dates", "A renewal requires old and new expiry dates.")
        if str(new_expiry)[:10] <= str(old_expiry)[:10]:
            raise BankGuaranteeError("renewal_dates", "The renewed expiry must be after the current expiry.")
    elif kind == EVENT_REDUCTION:
        if margin_amount or commission or called:
            raise BankGuaranteeError(
                "endorsement_cash",
                "A bank face endorsement cannot move cash margin or commission.",
            )
        if amount <= ZERO:
            raise BankGuaranteeError("invalid_amount", "A reduction requires a positive amount.")
        if amount > face + tol:
            raise BankGuaranteeError(
                "reduction_over_face", "A reduction cannot exceed the active face value."
            )
        new_face = face - amount
    elif kind == EVENT_MARGIN_REFUND:
        if amount or commission or called:
            raise BankGuaranteeError(
                "margin_refund_movement",
                "A confirmed margin refund moves cash margin only, not face exposure.",
            )
        if margin_amount <= ZERO:
            raise BankGuaranteeError("invalid_amount", "A margin refund requires a positive amount.")
        if margin_amount > margin + tol:
            raise BankGuaranteeError(
                "margin_refund_over_held", "A refund cannot exceed the cash margin still held."
            )
        new_margin = margin - margin_amount
    elif kind == EVENT_RETURN:
        if margin_amount or commission or called:
            raise BankGuaranteeError(
                "return_cash",
                "Returning the original LG does not move cash margin; refund it as a separate event.",
            )
        if amount <= ZERO:
            raise BankGuaranteeError("invalid_amount", "A return requires a positive face amount.")
        if abs(amount - face) > tol:
            raise BankGuaranteeError(
                "return_not_full",
                "A full return must equal the remaining active face; use a reduction for a partial endorsement.",
            )
        new_face = ZERO
    elif kind == EVENT_LIQUIDATION:
        if amount or commission:
            raise BankGuaranteeError(
                "liquidation_movement",
                "A call records the called, margin-applied and shortfall amounts only.",
            )
        if called <= ZERO:
            raise BankGuaranteeError("invalid_amount", "A call requires a positive called amount.")
        if called > face + tol:
            raise BankGuaranteeError("call_over_face", "A call cannot exceed the active face value.")
        if margin_amount > margin + tol:
            raise BankGuaranteeError(
                "margin_applied_over_held", "A call cannot apply more margin than is held."
            )
        expected_shortfall = called - margin_amount
        if expected_shortfall < ZERO:
            raise BankGuaranteeError("margin_exceeds_call", "Applied margin cannot exceed the called amount.")
        if shortfall_amount and abs(shortfall - expected_shortfall) > tol:
            raise BankGuaranteeError(
                "shortfall_mismatch",
                "The bank-funded shortfall must equal the called amount less the margin applied.",
            )
        new_face = face - called
        new_margin = margin - margin_amount
    elif kind == EVENT_EXPIRY:
        if amount or margin_amount or commission or called or shortfall:
            raise BankGuaranteeError(
                "expiry_movement",
                "Expiry alone cannot release face or margin; record a bank-confirmed return instead.",
            )

    return {
        "event_type": kind,
        "face_before": face,
        "face_after": new_face,
        "face_delta": new_face - face,
        "margin_before": margin,
        "margin_after": new_margin,
        "margin_delta": new_margin - margin,
        "commission_amount": commission,
        "called_amount": called,
        "margin_applied_on_call": margin_amount if kind == EVENT_LIQUIDATION else ZERO,
        "shortfall_amount": called - margin_amount if kind == EVENT_LIQUIDATION else ZERO,
        "releases_cover": kind == EVENT_RETURN or (kind == EVENT_REDUCTION and new_face <= tol),
    }


def next_guarantee_status(
    current_status: str, event_type: str, *, face_after=0, precision=DEFAULT_PRECISION
) -> str:
    current = _require_text(current_status, "Guarantee status")
    kind = _require_text(event_type, "Event type")
    face = _non_negative(face_after, "Face after event")
    if kind == EVENT_ISSUANCE:
        return GUARANTEE_ISSUED
    if kind == EVENT_RENEWAL:
        return GUARANTEE_EXTENDED
    if kind == EVENT_REDUCTION:
        return GUARANTEE_RETURNED if face <= tolerance(precision) else GUARANTEE_PARTIALLY_REDUCED
    if kind == EVENT_RETURN:
        return GUARANTEE_RETURNED
    if kind == EVENT_LIQUIDATION:
        return GUARANTEE_LIQUIDATED
    if kind in (EVENT_MARGIN_REFUND, EVENT_EXPIRY):
        return current
    raise BankGuaranteeError("invalid_event_type", f"Unsupported guarantee event: {kind}.")


def validate_guarantee_transition(current_status: str, event_type: str) -> None:
    current = _require_text(current_status, "Guarantee status")
    kind = _require_text(event_type, "Event type")
    if current == GUARANTEE_CANCELLED:
        raise BankGuaranteeError("guarantee_cancelled", "A cancelled guarantee cannot change.")
    if current == GUARANTEE_RETURNED:
        raise BankGuaranteeError("guarantee_returned", "A returned guarantee is closed.")
    if current == GUARANTEE_LIQUIDATED:
        raise BankGuaranteeError("guarantee_liquidated", "A liquidated guarantee is closed.")
    if current == GUARANTEE_DRAFT and kind != EVENT_ISSUANCE:
        raise BankGuaranteeError("not_issued", "Only an issuance event can activate a Draft guarantee.")
    if current != GUARANTEE_DRAFT and kind == EVENT_ISSUANCE:
        raise BankGuaranteeError("already_issued", "The guarantee is already issued.")
    if kind == EVENT_RENEWAL and current not in LIVE_GUARANTEE_STATUSES:
        raise BankGuaranteeError("renewal_status", "Only a live guarantee can be renewed.")
    if kind in (EVENT_REDUCTION, EVENT_RETURN, EVENT_LIQUIDATION) and current not in LIVE_GUARANTEE_STATUSES:
        raise BankGuaranteeError("not_live", "The guarantee has no live face to reduce or call.")
    if kind == EVENT_MARGIN_REFUND and current == GUARANTEE_DRAFT:
        raise BankGuaranteeError("not_issued", "A Draft guarantee has no held margin to refund.")


# ---------------------------------------------------------------------------
# Advance guarantee reduction requests
# ---------------------------------------------------------------------------


def advance_reduction_request(
    *,
    endorsed_face,
    remaining_principal,
    coverage_ratio=DEFAULT_COVERAGE_RATIO,
    floor_amount=0,
    eligible_unapplied_recoveries,
    outstanding_requests=0,
    requested_amount=None,
    precision=DEFAULT_PRECISION,
    rounding_mode="ROUND_HALF_UP",
) -> dict:
    """Bound a pending advance-guarantee reduction request by written terms.

    ``eligible_unrequested_face = max(0, endorsed face − required cover on the remaining
    principal − outstanding request amounts)``.  A request can never exceed either that
    unused face or the recoveries that are eligible but not already applied.
    """
    face = _non_negative(endorsed_face, "Endorsed face value")
    principal = _non_negative(remaining_principal, "Remaining advance principal")
    ratio = _ratio(coverage_ratio)
    floor = _non_negative(floor_amount, "Coverage floor")
    recoveries = _non_negative(eligible_unapplied_recoveries, "Eligible unapplied recoveries")
    outstanding = _non_negative(outstanding_requests, "Outstanding reduction requests")
    required_cover = max(floor, _round(principal * ratio, precision, rounding_mode))
    unrequested_face = face - required_cover - outstanding
    if unrequested_face < ZERO:
        unrequested_face = ZERO
    eligible = min(unrequested_face, recoveries)
    if requested_amount is None:
        amount = eligible
    else:
        amount = _non_negative(requested_amount, "Requested reduction")
        if amount <= ZERO:
            raise BankGuaranteeError("invalid_amount", "A reduction request requires a positive amount.")
        if amount > eligible + tolerance(precision):
            raise BankGuaranteeError(
                "reduction_not_eligible",
                f"Requested {dec_str(amount)} exceeds the eligible reduction {dec_str(eligible)}.",
            )
    return {
        "endorsed_face": face,
        "remaining_principal": principal,
        "coverage_ratio": ratio,
        "coverage_floor": floor,
        "required_cover": required_cover,
        "outstanding_requests": outstanding,
        "unrequested_face": unrequested_face,
        "eligible_unapplied_recoveries": recoveries,
        "eligible_request_amount": eligible,
        "request_amount": amount,
        "residual_face_after_request": face - amount,
    }


# ---------------------------------------------------------------------------
# Retention LG cover (D-05 cash release)
# ---------------------------------------------------------------------------


def available_retention_cover(*, active_face, reserved_cover, precision=DEFAULT_PRECISION) -> dict:
    face = _non_negative(active_face, "Active face value")
    reserved = _non_negative(reserved_cover, "Reserved LG cover")
    if reserved > face + tolerance(precision):
        raise BankGuaranteeError("cover_over_reserved", "Reserved cover exceeds the guarantee's active face.")
    return {
        "active_face": face,
        "reserved_cover": reserved,
        "available_cover": face - reserved,
    }


def assert_retention_lg_cover(
    *,
    lg_type,
    guarantee_status,
    accepted_by_employer,
    beneficiary,
    company,
    contract_reference,
    currency,
    expiry_date,
    release_date,
    active_face,
    reserved_cover,
    requested_amount,
    precision=DEFAULT_PRECISION,
) -> dict:
    """Validate and size a cash release against an accepted retention LG."""
    kind = validate_lg_type(lg_type, retention_cover_path=1)
    if kind != LG_RETENTION:
        raise BankGuaranteeError("retention_cover_lg_type", "A Retention Guarantee is required.")
    status = _require_text(guarantee_status, "Guarantee status")
    if status not in LIVE_GUARANTEE_STATUSES:
        raise BankGuaranteeError("retention_cover_status", "The retention guarantee is not live.")
    if not int(accepted_by_employer or 0):
        raise BankGuaranteeError(
            "retention_cover_not_accepted",
            "The employer must accept the retention guarantee before it can replace cash retention.",
        )
    for label, value in (
        ("Beneficiary", beneficiary),
        ("Company", company),
        ("Contract reference", contract_reference),
        ("Currency", currency),
    ):
        if not _text(value):
            raise BankGuaranteeError("missing_field", f"{label} is required.")
    if not expiry_date or not release_date:
        raise BankGuaranteeError("missing_date", "The guarantee expiry and release date are required.")
    if str(expiry_date)[:10] < str(release_date)[:10]:
        raise BankGuaranteeError(
            "retention_cover_expired",
            "The retention guarantee expires before the requested release date.",
        )
    cover = available_retention_cover(
        active_face=active_face, reserved_cover=reserved_cover, precision=precision
    )
    requested = _positive(requested_amount, "Requested cover")
    if requested > cover["available_cover"] + tolerance(precision):
        raise BankGuaranteeError(
            "retention_cover_insufficient",
            f"Requested cover {dec_str(requested)} exceeds unused LG cover {dec_str(cover['available_cover'])}.",
        )
    return {
        **cover,
        "requested_amount": requested,
        "available_after": cover["available_cover"] - requested,
    }


# ---------------------------------------------------------------------------
# Hashes, idempotency and D-06 exposure disclosure
# ---------------------------------------------------------------------------


def event_key(*, guarantee: str, bank_reference: str) -> str:
    return compute_canonical_sha256(
        {
            "version": EVENT_OPERATION_VERSION,
            "guarantee": _text(guarantee),
            "bank_reference": _text(bank_reference),
        }
    )


def facility_payload(facility, *, prepared_by="", approved_by="", approved_on="") -> dict:
    return {
        "version": FACILITY_KEY_VERSION,
        "facility_key": _text(facility.get("facility_key")),
        "company": _text(facility.get("company")),
        "issuing_bank": _text(facility.get("issuing_bank")),
        "facility_reference": _text(facility.get("facility_reference")),
        "currency": _text(facility.get("currency")),
        "total_lg_facility_limit": dec_str(to_decimal(facility.get("total_lg_facility_limit"))),
        "default_cash_margin_pct": dec_str(to_decimal(facility.get("default_cash_margin_pct"))),
        "default_quarterly_commission_pct": dec_str(
            to_decimal(facility.get("default_quarterly_commission_pct"))
        ),
        "prepared_by": _text(prepared_by or facility.get("prepared_by")),
        "approved_by": _text(approved_by or facility.get("approved_by")),
        "approved_on": _text(approved_on or facility.get("approved_on")),
    }


def facility_hash(facility, **kwargs) -> str:
    return compute_canonical_sha256(facility_payload(facility, **kwargs))


def guarantee_payload(guarantee, *, prepared_by="", finance_verified_by="", finance_verified_on="") -> dict:
    return {
        "version": GUARANTEE_KEY_VERSION,
        "guarantee_key": _text(guarantee.get("guarantee_key")),
        "bank_guarantee": _text(guarantee.get("bank_guarantee")),
        "company": _text(guarantee.get("company")),
        "project": _text(guarantee.get("project")),
        "customer": _text(guarantee.get("customer")),
        "contract_reference": _text(guarantee.get("contract_reference")),
        "currency": _text(guarantee.get("currency")),
        "lg_type": _text(guarantee.get("lg_type")),
        "bank_lg_number": _text(guarantee.get("bank_lg_number")),
        "bank_credit_facility": _text(guarantee.get("bank_credit_facility")),
        "original_face_value": dec_str(to_decimal(guarantee.get("original_face_value"))),
        "cash_margin_pct": dec_str(to_decimal(guarantee.get("cash_margin_pct"))),
        "initial_cash_margin_amount": dec_str(to_decimal(guarantee.get("initial_cash_margin_amount"))),
        "issue_date": _text(guarantee.get("issue_date"))[:10],
        "expiry_date": _text(guarantee.get("expiry_date"))[:10],
        "margin_account": _text(guarantee.get("margin_account")),
        "margin_classification": _text(guarantee.get("margin_classification")),
        "prepared_by": _text(prepared_by or guarantee.get("prepared_by")),
        "finance_verified_by": _text(finance_verified_by or guarantee.get("finance_verified_by")),
        "finance_verified_on": _text(finance_verified_on or guarantee.get("finance_verified_on")),
    }


def guarantee_hash(guarantee, **kwargs) -> str:
    return compute_canonical_sha256(guarantee_payload(guarantee, **kwargs))


def event_payload(event, *, prior_hash="") -> dict:
    return {
        "version": EVENT_HASH_VERSION,
        "guarantee": _text(event.get("guarantee")),
        "facility": _text(event.get("bank_credit_facility")),
        "event_type": _text(event.get("event_type")),
        "effective_date": _text(event.get("effective_date"))[:10],
        "bank_reference": _text(event.get("bank_reference")),
        "face_delta": dec_str(to_decimal(event.get("face_delta"))),
        "margin_delta": dec_str(to_decimal(event.get("margin_delta"))),
        "commission_amount": dec_str(to_decimal(event.get("commission_amount"))),
        "called_amount": dec_str(to_decimal(event.get("called_amount"))),
        "shortfall_amount": dec_str(to_decimal(event.get("shortfall_amount"))),
        "expiry_before": _text(event.get("expiry_before"))[:10],
        "expiry_after": _text(event.get("expiry_after"))[:10],
        "journal_entry": _text(event.get("journal_entry")),
        "evidence_sha256": _text(event.get("evidence_sha256")).lower(),
        "prior_hash": _text(prior_hash),
    }


def event_hash(event, *, prior_hash="") -> str:
    return compute_canonical_sha256(event_payload(event, prior_hash=prior_hash))


def event_operation_fingerprint(**payload) -> str:
    return compute_canonical_sha256(
        {"version": EVENT_OPERATION_VERSION, "operation": "guarantee-event", "payload": payload}
    )


def cover_reservation_hash(
    *,
    release: str,
    guarantee: str,
    pool_key: str,
    amount,
    release_date,
    beneficiary,
    company,
    contract_reference,
    currency,
) -> str:
    return compute_canonical_sha256(
        {
            "version": COVER_HASH_VERSION,
            "release": _text(release),
            "guarantee": _text(guarantee),
            "pool_key": _text(pool_key),
            "amount": dec_str(_positive(amount, "Cover amount")),
            "release_date": _text(release_date)[:10],
            "beneficiary": _text(beneficiary),
            "company": _text(company),
            "contract_reference": _text(contract_reference),
            "currency": _text(currency),
        }
    )


def exposure_disclosure(guarantees, *, facility_rows=None, company_currency="") -> dict:
    """D-06 subledger/exposure disclosure by company, project, type and currency.

    The disclosure is derived from the guarantee subledger and does not create a memo
    asset/liability pair in the GL.  Face amounts are shown in their instrument currency;
    the facility view supplies the converted commitment.
    """
    by_company = {}
    by_project = {}
    by_type = {}
    by_currency = {}
    margin_by_company = {}
    called_total = ZERO
    shortfall_total = ZERO
    for row in guarantees or ():
        if (row.get("status") or "") not in LIVE_GUARANTEE_STATUSES:
            continue
        face = _non_negative(row.get("current_active_face_value"), "Active face")
        margin = _non_negative(row.get("current_cash_margin_held"), "Cash margin")
        called = _non_negative(row.get("called_amount"), "Called amount")
        shortfall = _non_negative(row.get("called_shortfall_amount"), "Called shortfall")
        company = _text(row.get("company"))
        project = _text(row.get("project"))
        lg_type = _text(row.get("lg_type"))
        currency = _text(row.get("currency"))
        by_company[company] = by_company.get(company, ZERO) + face
        by_project[project] = by_project.get(project, ZERO) + face
        by_type[lg_type] = by_type.get(lg_type, ZERO) + face
        by_currency[currency] = by_currency.get(currency, ZERO) + face
        margin_by_company[company] = margin_by_company.get(company, ZERO) + margin
        called_total += called
        shortfall_total += shortfall
    return {
        "company_currency": _text(company_currency),
        "by_company": {key: value for key, value in sorted(by_company.items())},
        "by_project": {key: value for key, value in sorted(by_project.items())},
        "by_type": {key: value for key, value in sorted(by_type.items())},
        "by_currency": {key: value for key, value in sorted(by_currency.items())},
        "margin_by_company": {key: value for key, value in sorted(margin_by_company.items())},
        "called_amount": called_total,
        "called_shortfall_amount": shortfall_total,
        "memo_posting": False,
        "facilities": list(facility_rows or ()),
    }
