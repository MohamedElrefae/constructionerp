"""Pure FD-21 F2 location-plan arithmetic and lifecycle rules.

This module imports nothing from Frappe. It owns the deterministic parts of
``Location Plan Standard`` and ``Location Unit Exception`` processing so the
offline suite exercises the real production rules without a database:

* strict 2dp ``Decimal`` parsing and ``ROUND_HALF_UP`` derived arithmetic
  (``FD21-REV-05`` / ``Q01``);
* exact 2dp aggregate comparison that refuses legacy 3dp drift instead of
  silently rounding approved history (``Q06``);
* roster applicability, effective-plan summation and the model-standard
  invariant (``E01``/``E02``/``T04``);
* zero-net versus contractual-scope classification, stop-gate evaluation and
  canonical payload digests used for idempotent retry / changed-payload
  rejection (``Q03``/``FD21-REV-06``/``T06``).

Database-facing behaviour (locking reads, governed lifecycle, native
``Stage Plan Revision`` and ``BOQ Quantity Revision`` projections) lives in
``construction.services.location_plans``.
"""

from __future__ import annotations

import hashlib
import json
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

TWO_PLACES = Decimal("0.01")
ZERO = Decimal("0.00")
MAX_QUANTITY = Decimal("1000000000000.00")
# Float noise from MariaDB FLOAT columns is accepted only below this bound; a
# real third decimal is refused rather than rounded.
FLOAT_NOISE = Decimal("0.000000001")

PLAN_STATUSES = ("Draft", "Approved", "Superseded")
ROSTER_MODES = ("All Active Units", "Explicit Roster")
EXCEPTION_STATUSES = ("Draft", "Approved", "Applied")
EXCEPTION_TYPES = ("Zero-Net Redistribution", "Contractual Scope Change")
ZERO_NET = "Zero-Net Redistribution"
SCOPE_CHANGE = "Contractual Scope Change"

# Roles permitted to approve a shared model standard or approve/apply a unit
# exception. Contractual scope changes additionally require the native revision
# authority (Project Manager / Construction Owner) so the legacy BOQ revision
# gate is never weakened.
PLAN_APPROVE_ROLES = frozenset(
    {"Project Manager", "Construction Owner", "Contracts Manager", "System Manager"}
)
REVISION_AUTHORITY_ROLES = frozenset({"Project Manager", "Construction Owner", "System Manager"})
PLAN_READ_ROLES = frozenset(
    {
        "Project Manager",
        "Site Engineer",
        "QS Engineer",
        "Construction Owner",
        "Contracts Manager",
        "Accountant",
        "Accounts Manager",
        "Read-Only",
        "System Manager",
    }
)


class PlanRuleError(Exception):
    """Deterministic rule refusal with a stable machine code."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


def _decimal(value, field: str) -> Decimal:
    if isinstance(value, Decimal):
        parsed = value
    elif isinstance(value, bool):
        raise PlanRuleError("invalid_number", f"{field} must be a decimal number.")
    elif value is None or str(value).strip() == "":
        raise PlanRuleError("required", f"{field} is required.")
    else:
        try:
            parsed = Decimal(str(value).strip())
        except (InvalidOperation, ValueError) as exc:
            raise PlanRuleError("invalid_number", f"{field} must be a decimal number.") from exc
    if not parsed.is_finite():
        raise PlanRuleError("invalid_number", f"{field} must be finite.")
    return parsed


def decimal_2dp(
    value,
    field: str,
    *,
    allow_negative: bool = True,
    max_abs: Decimal = MAX_QUANTITY,
) -> Decimal:
    """Parse an explicit operator quantity: strict, unrounded, at most 2dp."""
    parsed = _decimal(value, field)
    if parsed.as_tuple().exponent < -2:
        raise PlanRuleError(
            "too_many_decimals",
            f"{field} must not have more than two decimal places.",
        )
    if not allow_negative and parsed < 0:
        raise PlanRuleError("negative", f"{field} must not be negative.")
    if abs(parsed) > max_abs:
        raise PlanRuleError("out_of_range", f"{field} is outside the permitted range.")
    return parsed.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def database_2dp(value, field: str, *, allow_negative: bool = True) -> Decimal:
    """Normalise a stored ``Float`` value to 2dp without hiding real drift.

    MariaDB FLOAT may surface binary noise (for example
    ``0.30000000000000004``); that is accepted and quantized. A genuine third
    decimal (``140.005``) is refused so approved legacy precision is never
    silently rounded (``Q06``).
    """
    parsed = _decimal(value if value is not None else 0, field)
    quantized = parsed.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    if abs(parsed - quantized) > FLOAT_NOISE:
        raise PlanRuleError(
            "aggregate_precision",
            f"{field} is not an exact 2dp quantity; reconcile the stored precision before continuing.",
        )
    if not allow_negative and quantized < 0:
        raise PlanRuleError("negative", f"{field} must not be negative.")
    return quantized


def quantize_2dp(value) -> Decimal:
    """Derived arithmetic only: quantize ``ROUND_HALF_UP`` to two places."""
    parsed = _decimal(value, "Quantity")
    return parsed.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def format_2dp(value) -> str:
    return f"{quantize_2dp(value):.2f}"


def canonical_2dp(value) -> str:
    """Canonical Data-field representation for a stored 2dp standard."""
    return format_2dp(value)


def to_float(value) -> float:
    return float(quantize_2dp(value))


def sum_2dp(values) -> Decimal:
    total = ZERO
    for value in values:
        total += quantize_2dp(value)
    return total.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def is_explicit_zero(value) -> bool:
    try:
        return quantize_2dp(value) == ZERO
    except PlanRuleError:
        return False


def is_iso_date(value) -> bool:
    from datetime import date

    text = str(value or "").strip()
    if not text:
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def canonical_date(value, field: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise PlanRuleError("required", f"{field} is required.")
    if not is_iso_date(text):
        raise PlanRuleError("invalid_date", f"{field} must be an ISO date (YYYY-MM-DD).")
    return text


def unit_active_on(unit: dict, as_of_date: str, *, allow_inactive: bool = False) -> bool:
    """Return whether a unit's active window covers ``as_of_date``.

    ``allow_inactive`` is used by historical as-of resolution: an inactive unit
    still resolves approved history for dates inside its window. New plan work
    (``allow_inactive=False``) never counts an inactive unit.
    """
    status = str(unit.get("status") or "Active")
    as_of = str(as_of_date or "")[:10]
    start = str(unit.get("effective_from") or "")[:10]
    end = str(unit.get("effective_to") or "")[:10]
    if status != "Active":
        if not allow_inactive:
            return False
        # Historical reads may include a deactivated unit only inside its recorded
        # active window. Without an end date the window is unknown, so it is not
        # assumed active (never invent a historical fact).
        if not end:
            return False
    if start and as_of and as_of < start:
        return False
    if end and as_of and as_of > end:
        return False
    return True


def roster_units(
    units: list[dict],
    *,
    roster_mode: str,
    included_names=None,
    as_of_date: str,
    allow_inactive: bool = False,
) -> list[dict]:
    """Resolve the applicable unit roster in deterministic name order."""
    mode = str(roster_mode or "All Active Units")
    if mode not in ROSTER_MODES:
        raise PlanRuleError("invalid_roster_mode", "Roster Mode must be All Active Units or Explicit Roster.")
    included = None if included_names is None else {name for name in included_names if name}
    applicable = []
    for unit in sorted(units, key=lambda row: str(row.get("name") or "")):
        if not unit_active_on(unit, as_of_date, allow_inactive=allow_inactive):
            continue
        if included is not None and unit.get("name") not in included:
            continue
        applicable.append(unit)
    return applicable


def validate_explicit_roster(rows, *, project: str, boq_header: str, units_by_name: dict) -> list[str]:
    """Validate an ``Explicit Roster`` child table and return included names.

    Every roster row must reference a unit of the same project/header and every
    included unit may appear once. Excluded rows remain for history but do not
    contribute quantity.
    """
    seen: set[str] = set()
    included: list[str] = []
    for index, row in enumerate(rows or [], start=1):
        name = str(row.get("project_location") or "").strip()
        if not name:
            raise PlanRuleError("roster_unit_required", f"Roster row {index}: Project Location is required.")
        if name in seen:
            raise PlanRuleError("duplicate_roster_unit", f"Roster row {index}: duplicate unit {name}.")
        seen.add(name)
        unit = units_by_name.get(name)
        if not unit:
            raise PlanRuleError(
                "roster_unit_unavailable",
                f"Roster row {index}: the unit is unavailable in this project/header.",
            )
        if unit.get("project") != project or unit.get("boq_header") != boq_header:
            raise PlanRuleError(
                "roster_unit_scope",
                f"Roster row {index}: the unit belongs to another project or BOQ Header.",
            )
        if int(row.get("included") or 0):
            included.append(name)
    if not included:
        raise PlanRuleError(
            "empty_roster",
            "An Explicit Roster must include at least one unit.",
        )
    return included


def standard_effective_qty(standard_qty, exception_deltas) -> Decimal:
    """Effective plan for one unit: standard plus applied signed deltas."""
    total = quantize_2dp(standard_qty)
    for delta in exception_deltas:
        total += quantize_2dp(delta)
    return total.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def plan_total(unit_plans) -> Decimal:
    return sum_2dp(unit_plans)


def invariant_variance(unit_plans, aggregate_qty) -> Decimal:
    return (plan_total(unit_plans) - quantize_2dp(aggregate_qty)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def assert_standard_invariant(unit_plans, aggregate_qty) -> Decimal:
    variance = invariant_variance(unit_plans, aggregate_qty)
    if variance != ZERO:
        raise PlanRuleError(
            "plan_variance",
            (
                f"The applicable unit plans total {format_2dp(plan_total(unit_plans))} "
                f"but the aggregate target is {format_2dp(aggregate_qty)} "
                f"(variance {format_2dp(variance)}). Reconcile the roster or aggregate before approving."
            ),
        )
    return variance


def classify_exception(net_delta) -> str:
    return ZERO_NET if quantize_2dp(net_delta) == ZERO else SCOPE_CHANGE


def assert_line_delta(delta_qty) -> Decimal:
    delta = decimal_2dp(delta_qty, "Delta Qty")
    if delta == ZERO:
        raise PlanRuleError(
            "zero_delta", "A unit exception line must change quantity; use 0.00 only as a no-op omission."
        )
    return delta


def exception_net(lines) -> Decimal:
    return sum_2dp(quantize_2dp(line.get("delta_qty")) for line in lines or [])


def revised_effective_qty(prior_qty, delta_qty) -> Decimal:
    return (quantize_2dp(prior_qty) + quantize_2dp(delta_qty)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def stop_gate_violations(lines) -> list[dict]:
    """Return the lines whose revised plan would fall below accepted/certified work."""
    violations = []
    for index, line in enumerate(lines or [], start=1):
        revised = quantize_2dp(line.get("revised_effective_qty"))
        floor = max(
            quantize_2dp(line.get("accepted_qty_snapshot") or 0),
            quantize_2dp(line.get("certified_qty_snapshot") or 0),
        )
        if revised < floor:
            violations.append(
                {
                    "row": index,
                    "project_location": line.get("project_location"),
                    "revised_effective_qty": format_2dp(revised),
                    "accepted_qty_snapshot": format_2dp(line.get("accepted_qty_snapshot") or 0),
                    "certified_qty_snapshot": format_2dp(line.get("certified_qty_snapshot") or 0),
                    "floor_qty": format_2dp(floor),
                }
            )
    return violations


def canonical_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _line_digest_row(line: dict) -> dict:
    return {
        "project_location": str(line.get("project_location") or "").strip(),
        "delta_qty": format_2dp(line.get("delta_qty") or 0),
    }


def exception_payload(row: dict) -> dict:
    """Canonical payload used for idempotency keys and changed-payload checks."""
    return {
        "schema": "fd21-location-unit-exception/v1",
        "project": str(row.get("project") or "").strip(),
        "boq_header": str(row.get("boq_header") or "").strip(),
        "boq_item": str(row.get("boq_item") or "").strip(),
        "boq_item_stage": str(row.get("boq_item_stage") or "").strip(),
        "exception_type": str(row.get("exception_type") or "").strip(),
        "effective_date": str(row.get("effective_date") or "")[:10],
        "reason": str(row.get("reason") or "").strip(),
        "supporting_evidence": str(row.get("supporting_evidence") or "").strip(),
        "lines": sorted(
            (_line_digest_row(line) for line in row.get("lines") or []),
            key=lambda line: (line["project_location"], line["delta_qty"]),
        ),
    }


def payload_digest(row: dict) -> str:
    return sha256_hex(canonical_json(exception_payload(row)))


def idempotency_key(row: dict) -> str:
    return "LUE-KEY-" + payload_digest(row)[:40]


def changed_payload(stored_digest: str | None, current_digest: str) -> bool:
    return bool(stored_digest) and str(stored_digest) != str(current_digest)


def plan_lock_order(project: str, boq_item: str, boq_header: str, stage_names=()) -> list[tuple[str, object]]:
    """Canonical ``FD-21 §3.4`` subset for F2 writes.

    Project -> Project Location (all, sorted) -> BOQ Item -> BOQ Header ->
    BOQ Item Stage (sorted) -> plan/exception rows (sorted). EBS and progress
    measurement locks are not used by F2.
    """
    ordered_stages = sorted({str(name) for name in stage_names if name})
    return [
        ("Project", str(project or "").strip()),
        ("Project Location", None),
        ("BOQ Item", str(boq_item or "").strip()),
        ("BOQ Header", str(boq_header or "").strip()),
        ("BOQ Item Stage", ordered_stages),
    ]


def build_stage_adjustment_lines(stages, target_stage: str, delta_qty) -> dict:
    """Build complete Stage Plan Revision lines that move one active stage.

    Every other active stage is a ``Keep`` line, so the native service never
    silently omits a stage and the proposed active total still equals the new
    aggregate target. Returns a deterministic name-sorted line list.
    """
    active = [row for row in stages or [] if (row.get("stage_plan_status") or "Active") != "Omitted / Closed"]
    target = next((row for row in active if row.get("name") == target_stage), None)
    if target is None:
        raise PlanRuleError(
            "stage_unavailable",
            f"BOQ Item Stage {target_stage} is not an active stage of this item.",
        )
    current = database_2dp(target.get("planned_qty") or 0, "Stage planned quantity")
    revised = (current + quantize_2dp(delta_qty)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    if revised < ZERO:
        raise PlanRuleError(
            "negative_stage_plan",
            "The stage adjustment would make the planned quantity negative.",
        )
    lines = []
    for stage in sorted(active, key=lambda row: str(row.get("name") or "")):
        planned = database_2dp(stage.get("planned_qty") or 0, "Stage planned quantity")
        is_target = stage.get("name") == target_stage
        lines.append(
            {
                "action": "Adjust Qty" if is_target else "Keep",
                "boq_item_stage": stage.get("name"),
                "stage_code": stage.get("stage_code") or "",
                "stage_name": stage.get("stage_name") or "",
                "previous_execution_node": stage.get("execution_node") or None,
                "execution_node": stage.get("execution_node") or None,
                "previous_planned_qty": float(planned),
                "new_planned_qty": float(revised if is_target else planned),
            }
        )
    return {
        "lines": lines,
        "current_qty": current,
        "revised_qty": revised,
        "proposed_total": sum_2dp(
            [revised if row.get("name") == target_stage else row.get("planned_qty") or 0 for row in active]
        ),
    }
