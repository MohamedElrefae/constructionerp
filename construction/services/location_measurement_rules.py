"""Pure FD-21 F3 location-measurement policy, 2dp and entry-mode rules.

This module imports nothing from Frappe.  It owns the deterministic parts of
the Location Measurement Policy lifecycle and the six explicit entry modes so
the offline suite exercises real production arithmetic without a database:

* strict raw 2dp ``Decimal`` validation before any binary ``flt()`` coercion
  (``FD21-REV-05`` / ``Q01``);
* ``ROUND_HALF_UP`` derived target/delta arithmetic;
* mode compatibility for Location Based, Aggregate and Evidence Only scopes;
* unit-scoped opening keys and reference-location matching
  (``FD21-REV-02``);
* payable-mode cutover rules (``Q01`` / ``T08``).
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

TWO_PLACES = Decimal("0.01")
ZERO = Decimal("0.00")
MAX_QUANTITY = Decimal("1000000000000.00")
# MariaDB FLOAT may surface binary noise (0.30000000000000004); real third
# decimals are refused rather than silently rounded (Q06).
FLOAT_NOISE = Decimal("0.000000001")

POLICY_DOCTYPE = "Location Measurement Policy"
POLICY_STATUSES = ("Draft", "Active", "Superseded")
MEASUREMENT_MODES = ("Location Based", "Aggregate", "Evidence Only")
LOCATION_BASED = "Location Based"
AGGREGATE = "Aggregate"
EVIDENCE_ONLY = "Evidence Only"
PAYABLE_MODES = frozenset({LOCATION_BASED, AGGREGATE})

ENTRY_INCREMENTAL = "Incremental"
ENTRY_CUMULATIVE = "Cumulative"
ENTRY_PERCENT_ITEM = "Percent of Item Planned"
ENTRY_PERCENT_STAGE = "Percent of Stage Planned"
ENTRY_PERCENT_UNIT_ITEM = "Percent of Unit Item Plan"
ENTRY_PERCENT_UNIT_STAGE = "Percent of Unit Stage Plan"

VALID_ENTRY_MODES = frozenset(
    {
        ENTRY_INCREMENTAL,
        ENTRY_CUMULATIVE,
        ENTRY_PERCENT_ITEM,
        ENTRY_PERCENT_STAGE,
        ENTRY_PERCENT_UNIT_ITEM,
        ENTRY_PERCENT_UNIT_STAGE,
    }
)
LEGACY_ENTRY_MODES = frozenset({ENTRY_INCREMENTAL, ENTRY_CUMULATIVE, ENTRY_PERCENT_STAGE})
PERCENT_MODES = frozenset(
    {
        ENTRY_PERCENT_ITEM,
        ENTRY_PERCENT_STAGE,
        ENTRY_PERCENT_UNIT_ITEM,
        ENTRY_PERCENT_UNIT_STAGE,
    }
)
UNIT_PERCENT_MODES = frozenset({ENTRY_PERCENT_UNIT_ITEM, ENTRY_PERCENT_UNIT_STAGE})
AGGREGATE_PERCENT_MODES = frozenset({ENTRY_PERCENT_ITEM, ENTRY_PERCENT_STAGE})

# QS proposes, Commercial/Contracts approves; Administrator is handled by the
# caller.  These are explicit role sets shared with the controller/API tests.
POLICY_PROPOSE_ROLES = frozenset({"QS Engineer", "Construction Owner", "System Manager"})
POLICY_APPROVE_ROLES = frozenset({"Contracts Manager", "Construction Owner", "System Manager"})
POLICY_READ_ROLES = frozenset(
    {
        "Project Manager",
        "QS Engineer",
        "Construction Owner",
        "Contracts Manager",
        "Accountant",
        "Accounts Manager",
        "Read-Only",
        "System Manager",
    }
)


class MeasurementRuleError(Exception):
    """Deterministic rule refusal with a stable machine code."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


def _decimal(value, field: str) -> Decimal:
    if isinstance(value, Decimal):
        parsed = value
    elif isinstance(value, bool):
        raise MeasurementRuleError("invalid_number", f"{field} must be a decimal number.")
    elif value is None or str(value).strip() == "":
        raise MeasurementRuleError("required", f"{field} is required.")
    else:
        try:
            parsed = Decimal(str(value).strip())
        except (InvalidOperation, ValueError) as exc:
            raise MeasurementRuleError("invalid_number", f"{field} must be a decimal number.") from exc
    if not parsed.is_finite():
        raise MeasurementRuleError("invalid_number", f"{field} must be finite.")
    return parsed


def parse_raw_decimal(
    value,
    field: str,
    *,
    allow_blank: bool = False,
    allow_negative: bool = True,
    max_abs: Decimal = MAX_QUANTITY,
) -> Decimal | None:
    """Validate an operator raw quantity strictly at 2dp before any coercion.

    More than two decimal places is refused even when trailing zeros are used
    (``40.000`` and ``40.005`` both have exponent < -2).  No binary float is
    used as the source of truth.
    """
    if value is None or (isinstance(value, str) and value.strip() == ""):
        if allow_blank:
            return None
        raise MeasurementRuleError("required", f"{field} is required.")
    parsed = _decimal(value, field)
    if parsed.as_tuple().exponent < -2:
        raise MeasurementRuleError(
            "too_many_decimals",
            f"{field} must not have more than two decimal places.",
        )
    if not allow_negative and parsed < 0:
        raise MeasurementRuleError("negative", f"{field} must not be negative.")
    if abs(parsed) > max_abs:
        raise MeasurementRuleError("out_of_range", f"{field} is outside the permitted range.")
    return parsed.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def database_decimal(
    value,
    field: str,
    *,
    allow_negative: bool = True,
    max_abs: Decimal = MAX_QUANTITY,
) -> Decimal:
    """Normalise a stored ``Float`` without hiding real third-decimal drift."""
    parsed = _decimal(value if value is not None and value != "" else 0, field)
    quantized = parsed.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    if abs(parsed - quantized) > FLOAT_NOISE:
        raise MeasurementRuleError(
            "not_exact_2dp",
            f"{field} must be an exact 2dp value; legacy extra precision is read-only.",
        )
    if not allow_negative and quantized < 0:
        raise MeasurementRuleError("negative", f"{field} must not be negative.")
    if abs(quantized) > max_abs:
        raise MeasurementRuleError("out_of_range", f"{field} is outside the permitted range.")
    return quantized


def quantize_2dp(value) -> Decimal:
    return _decimal(value, "Quantity").quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def format_2dp(value) -> str:
    return f"{quantize_2dp(value):.2f}"


def to_float(value) -> float:
    if value is None or str(value).strip() == "":
        return 0.0
    return float(Decimal(str(value)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP))


def normalize_location(value) -> str:
    return str(value or "").strip()


def opening_target_key(
    boq_header: str,
    boq_item: str,
    boq_item_stage: str | None,
    project_location: str | None = None,
) -> str:
    """Preserve the legacy aggregate key; append a unit suffix for villas."""
    base = f"{boq_header}::{boq_item}::{boq_item_stage or 'DIRECT'}"
    location = normalize_location(project_location)
    if not location:
        return base
    return f"{base}|loc:{location}"


def reference_locations_match(line_location, reference_location) -> bool:
    return normalize_location(line_location) == normalize_location(reference_location)


def validate_policy_mode_scope(measurement_mode: str, *, item_has_stages: bool, stage: str | None) -> None:
    if measurement_mode not in MEASUREMENT_MODES:
        raise MeasurementRuleError(
            "invalid_mode",
            "Measurement Mode must be Location Based, Aggregate or Evidence Only.",
        )
    stage_key = str(stage or "").strip()
    if item_has_stages and not stage_key:
        raise MeasurementRuleError(
            "staged_direct_claim",
            "Staged items reject a direct measurement policy covering the same scope; select a BOQ Item Stage.",
        )
    if not item_has_stages and stage_key:
        raise MeasurementRuleError(
            "direct_stage_claim",
            "A direct BOQ Item must leave BOQ Item Stage blank for the measurement policy.",
        )


def mode_switch_requires_cutover(old_mode: str | None, new_mode: str, has_accepted_movement: bool) -> bool:
    if not old_mode or old_mode == new_mode or not has_accepted_movement:
        return False
    return {old_mode, new_mode} == set(PAYABLE_MODES)


def scope_change_requires_reconciliation(
    old_mode: str | None, new_mode: str, has_accepted_movement: bool
) -> bool:
    """Fail-closed scope guard used until genuine F5 cutover reconciliation exists.

    Any mode change after accepted movement - including switches through
    ``Evidence Only`` and the first unit policy over accepted legacy aggregate
    work - shifts or hides the payable ledger.  A free-text cutover reference
    alone cannot authorize such a change.
    """
    if not has_accepted_movement or old_mode == new_mode:
        return False
    if old_mode is None:
        # Accepted movement without a prior policy is the legacy aggregate ledger.
        return new_mode != AGGREGATE
    return True


def allowed_entry_modes(policy_mode: str | None, *, has_stage: bool) -> list[str]:
    """Return explicit entry modes compatible with one effective policy scope."""
    if policy_mode == LOCATION_BASED:
        unit_percent = ENTRY_PERCENT_UNIT_STAGE if has_stage else ENTRY_PERCENT_UNIT_ITEM
        return [ENTRY_CUMULATIVE, ENTRY_INCREMENTAL, unit_percent]
    if policy_mode == AGGREGATE:
        aggregate_percent = ENTRY_PERCENT_STAGE if has_stage else ENTRY_PERCENT_ITEM
        return [ENTRY_CUMULATIVE, ENTRY_INCREMENTAL, aggregate_percent]
    if policy_mode == EVIDENCE_ONLY:
        return [ENTRY_CUMULATIVE, ENTRY_INCREMENTAL]
    return []


def validate_entry_mode(
    entry_mode: str,
    *,
    has_stage: bool,
    policy_mode: str | None,
    has_project_location: bool,
) -> None:
    if entry_mode not in VALID_ENTRY_MODES:
        raise MeasurementRuleError("invalid_entry_mode", f"Invalid Entry Mode '{entry_mode}'.")
    if policy_mode == LOCATION_BASED and not has_project_location:
        raise MeasurementRuleError(
            "location_required",
            "A Location Based policy requires a Project Location for every measurement row.",
        )
    if policy_mode == AGGREGATE and has_project_location:
        raise MeasurementRuleError(
            "unit_not_allowed",
            "An Aggregate policy does not accept a Project Location.",
        )
    if entry_mode in (ENTRY_INCREMENTAL, ENTRY_CUMULATIVE):
        if policy_mode is None and has_project_location:
            raise MeasurementRuleError(
                "policy_required",
                "An active Location Measurement Policy is required before location measurement.",
            )
        return
    if entry_mode == ENTRY_PERCENT_ITEM:
        if has_stage:
            raise MeasurementRuleError(
                "target_type",
                "'Percent of Item Planned' is only allowed for a Direct BOQ Item without a Stage.",
            )
        if policy_mode != AGGREGATE:
            raise MeasurementRuleError(
                "policy_scope",
                "'Percent of Item Planned' requires an Aggregate Location Measurement Policy.",
            )
        return
    if entry_mode == ENTRY_PERCENT_STAGE:
        if not has_stage:
            raise MeasurementRuleError(
                "target_type",
                "'Percent of Stage Planned' is only allowed when a BOQ Item Stage is selected.",
            )
        if policy_mode not in (None, AGGREGATE):
            raise MeasurementRuleError(
                "policy_scope",
                "'Percent of Stage Planned' is only allowed under an Aggregate policy.",
            )
        return
    if entry_mode == ENTRY_PERCENT_UNIT_ITEM:
        if has_stage:
            raise MeasurementRuleError(
                "target_type",
                "'Percent of Unit Item Plan' is only allowed for a Direct BOQ Item without a Stage.",
            )
        if policy_mode != LOCATION_BASED:
            raise MeasurementRuleError(
                "policy_scope",
                "'Percent of Unit Item Plan' requires a Location Based Location Measurement Policy.",
            )
        if not has_project_location:
            raise MeasurementRuleError(
                "location_required",
                "'Percent of Unit Item Plan' requires a Project Location.",
            )
        return
    if entry_mode == ENTRY_PERCENT_UNIT_STAGE:
        if not has_stage:
            raise MeasurementRuleError(
                "target_type",
                "'Percent of Unit Stage Plan' is only allowed when a BOQ Item Stage is selected.",
            )
        if policy_mode != LOCATION_BASED:
            raise MeasurementRuleError(
                "policy_scope",
                "'Percent of Unit Stage Plan' requires a Location Based Location Measurement Policy.",
            )
        if not has_project_location:
            raise MeasurementRuleError(
                "location_required",
                "'Percent of Unit Stage Plan' requires a Project Location.",
            )


def compute_entry(
    entry_mode: str,
    entered_raw,
    previous_accepted_qty,
    *,
    has_stage: bool,
    policy_mode: str | None = None,
    has_project_location: bool = False,
    stage_planned_qty=None,
    basis_qty=None,
    measurement_type: str = "Regular Period",
) -> dict:
    """Compute one row using the strict 2dp Decimal rules.

    Returns exact decimal fields plus the canonical raw string and an explicit
    zero marker.  ``Evidence Only`` performs the same input/target validation
    but contributes ``0.00`` to every financial/quantity field.
    """
    validate_entry_mode(
        entry_mode,
        has_stage=has_stage,
        policy_mode=policy_mode,
        has_project_location=has_project_location,
    )
    evidence_only = policy_mode == EVIDENCE_ONLY
    prev = database_decimal(
        previous_accepted_qty if previous_accepted_qty is not None else 0,
        "Previous accepted quantity",
    )
    if entry_mode == ENTRY_CUMULATIVE:
        raw = parse_raw_decimal(entered_raw, "Cumulative entered value", allow_negative=False)
        delta = (raw - prev).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
        resulting = raw
        target_cumulative = raw
    elif entry_mode == ENTRY_INCREMENTAL:
        raw = parse_raw_decimal(entered_raw, "Incremental entered value", allow_negative=True)
        if measurement_type == "Dated Adjustment / Correction":
            if raw >= ZERO:
                raise MeasurementRuleError(
                    "reversal_not_negative",
                    "Dated Adjustment / Correction must have a negative quantity delta.",
                )
        elif raw <= ZERO:
            raise MeasurementRuleError(
                "incremental_must_be_positive",
                "Period quantity delta must be positive for Incremental entries on Regular sheets.",
            )
        delta = raw
        resulting = (prev + delta).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
        target_cumulative = resulting
    else:
        raw = parse_raw_decimal(entered_raw, "Percentage entered value", allow_negative=False)
        if entry_mode in UNIT_PERCENT_MODES:
            basis = basis_qty if basis_qty is not None else stage_planned_qty
        elif entry_mode == ENTRY_PERCENT_STAGE:
            basis = basis_qty if basis_qty is not None else stage_planned_qty
        else:
            basis = basis_qty
        if basis is None:
            raise MeasurementRuleError(
                "basis_required",
                "Percentage entry requires a positive planned basis quantity.",
            )
        basis_dec = database_decimal(basis, "Percentage basis quantity")
        if basis_dec <= ZERO:
            raise MeasurementRuleError(
                "basis_nonpositive",
                "Percentage entry requires a positive planned basis quantity.",
            )
        target_cumulative = ((raw * basis_dec) / Decimal("100")).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
        delta = (target_cumulative - prev).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
        resulting = target_cumulative
    if resulting < ZERO:
        raise MeasurementRuleError(
            "negative_result",
            f"Resulting cumulative quantity ({format_2dp(resulting)}) cannot be negative.",
        )
    raw_fmt = format_2dp(raw)
    explicit_zero = raw == ZERO
    if evidence_only:
        return {
            "raw": raw_fmt,
            "raw_decimal": raw,
            "previous_accepted_qty": ZERO,
            "target_cumulative": ZERO,
            "delta": ZERO,
            "resulting_cumulative_qty": ZERO,
            "basis_qty": (database_decimal(basis_qty, "Basis quantity") if basis_qty is not None else None),
            "is_explicit_zero": explicit_zero,
            "contributes_financially": False,
        }
    return {
        "raw": raw_fmt,
        "raw_decimal": raw,
        "previous_accepted_qty": prev,
        "target_cumulative": target_cumulative.quantize(TWO_PLACES, rounding=ROUND_HALF_UP),
        "delta": delta.quantize(TWO_PLACES, rounding=ROUND_HALF_UP),
        "resulting_cumulative_qty": resulting.quantize(TWO_PLACES, rounding=ROUND_HALF_UP),
        "basis_qty": (database_decimal(basis_qty, "Basis quantity") if basis_qty is not None else None),
        "is_explicit_zero": explicit_zero,
        "contributes_financially": True,
    }


def remaining_reversal_capacity(original_delta, already_reversed, pending_reversed=0) -> Decimal:
    original = database_decimal(original_delta, "Referenced line quantity")
    already = database_decimal(already_reversed or 0, "Accepted reversals")
    pending = database_decimal(pending_reversed or 0, "Pending reversals")
    return (original - already - pending).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def validate_reversal_cap(original_delta, already_reversed, pending_reversed, new_reversal) -> None:
    original = database_decimal(original_delta, "Referenced line quantity")
    already = database_decimal(already_reversed or 0, "Accepted reversals")
    pending = database_decimal(pending_reversed or 0, "Pending reversals")
    new_abs = database_decimal(abs(Decimal(str(new_reversal))), "Reversal quantity")
    total = (already + pending + new_abs).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    if total > original:
        remaining = max(ZERO, (original - already - pending).quantize(TWO_PLACES))
        raise MeasurementRuleError(
            "reversal_cap",
            f"Cumulative reversals ({format_2dp(total)}) exceed the remaining quantity "
            f"({format_2dp(remaining)}) of the referenced line.",
        )
