"""Unified, versioned banded rate valuation engine for Construction BOQ revisions, VOs, and rollups.

Pure Python + Decimal implementation (no Frappe DB dependency in core math) so
every valuation invariant can be verified both offline and inside MariaDB/Frappe.

Rule versions:
- ``quantity-value-factor/v1``: Legacy single-rate formula (``qty * rate * factor``).
  Historical approved v1 records remain untouched.
- ``quantity-value-bands/v2``: Authoritative banded valuation supporting:
  - ``Contract Rate Unchanged``
  - ``Whole Quantity (Retroactive)``
  - ``Excess Above Tender Qty``
  - ``Excess Above Threshold``
  - ``Prospective From Effective Qty``
"""

from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

RULE_VERSION_V1 = "quantity-value-factor/v1"
RULE_VERSION_V2 = "quantity-value-bands/v2"

RATE_BASIS_UNCHANGED = "Contract Rate Unchanged"
RATE_BASIS_WHOLE = "Whole Quantity (Retroactive)"
RATE_BASIS_EXCESS_TENDER = "Excess Above Tender Qty"
RATE_BASIS_EXCESS_THRESHOLD = "Excess Above Threshold"
RATE_BASIS_PROSPECTIVE = "Prospective From Effective Qty"

VALID_RATE_BASES = (
    RATE_BASIS_UNCHANGED,
    RATE_BASIS_WHOLE,
    RATE_BASIS_EXCESS_TENDER,
    RATE_BASIS_EXCESS_THRESHOLD,
    RATE_BASIS_PROSPECTIVE,
)

ZERO = Decimal("0")
ONE = Decimal("1")
HUNDRED = Decimal("100")
DEFAULT_VALUE_PRECISION = 6


def _to_decimal(value, *, label="value", allow_none=False) -> Decimal | None:
    if value is None or value == "":
        if allow_none:
            return None
        return ZERO
    if isinstance(value, bool):
        raise ValueError(f"{label} must be numeric.")
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"{label} must be a valid number.") from exc
    if not dec.is_finite():
        raise ValueError(f"{label} must be a finite number.")
    return dec


def _dec_str(dec: Decimal) -> str:
    """Serialize Decimal cleanly without scientific notation or trailing zeros."""
    normalized = dec.normalize()
    if normalized == ZERO:
        return "0"
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _round_value(dec: Decimal, precision: int | None = DEFAULT_VALUE_PRECISION) -> Decimal:
    if precision is None:
        return dec
    quantum = Decimal(1).scaleb(-int(precision))
    return dec.quantize(quantum, rounding=ROUND_HALF_UP)


def _merge_adjacent_bands(bands: list[dict[str, Decimal]]) -> list[dict[str, Decimal]]:
    merged: list[dict[str, Decimal]] = []
    cursor = ZERO
    for raw in bands:
        qty = _to_decimal(raw.get("qty"), label="Band qty")
        rate = _to_decimal(raw.get("rate"), label="Band rate")
        if qty < ZERO:
            raise ValueError("Band quantity cannot be negative.")
        if rate < ZERO:
            raise ValueError("Band rate cannot be negative.")
        if qty == ZERO:
            continue
        if merged and merged[-1]["rate"] == rate:
            prev = merged[-1]
            prev["qty"] += qty
            cursor += qty
            prev["to_qty"] = cursor
        else:
            start = cursor
            cursor += qty
            merged.append(
                {
                    "from_qty": start,
                    "to_qty": cursor,
                    "qty": qty,
                    "rate": rate,
                }
            )
    return merged


def parse_bands(bands_or_json) -> list[dict[str, Decimal]]:
    """Parse and validate canonical band JSON or list into Decimal band dicts."""
    if not bands_or_json:
        return []
    if isinstance(bands_or_json, str):
        text = bands_or_json.strip()
        if not text:
            return []
        try:
            raw_list = json.loads(text)
        except (ValueError, TypeError) as exc:
            raise ValueError("Rate bands JSON is malformed.") from exc
    elif isinstance(bands_or_json, list | tuple):
        raw_list = bands_or_json
    else:
        raise ValueError("Rate bands must be a JSON array or list.")

    if not isinstance(raw_list, list | tuple):
        raise ValueError("Rate bands must be a list of band objects.")

    parsed: list[dict[str, Decimal]] = []
    cursor = ZERO
    for idx, entry in enumerate(raw_list):
        if not isinstance(entry, dict):
            raise ValueError(f"Rate band row {idx + 1} must be an object.")
        qty = _to_decimal(entry.get("qty"), label=f"Band {idx + 1} qty")
        rate = _to_decimal(entry.get("rate"), label=f"Band {idx + 1} rate")
        if qty < ZERO or rate < ZERO:
            raise ValueError(f"Rate band row {idx + 1} cannot have negative qty or rate.")
        if qty == ZERO:
            continue
        from_qty = _to_decimal(entry.get("from_qty"), label=f"Band {idx + 1} from_qty", allow_none=True)
        to_qty = _to_decimal(entry.get("to_qty"), label=f"Band {idx + 1} to_qty", allow_none=True)
        if from_qty is not None and abs(from_qty - cursor) > Decimal("0.000001"):
            raise ValueError(f"Rate band row {idx + 1} from_qty is not contiguous.")
        if to_qty is not None and abs((to_qty - cursor) - qty) > Decimal("0.000001"):
            raise ValueError(f"Rate band row {idx + 1} to_qty does not match from_qty + qty.")
        start = cursor
        cursor += qty
        parsed.append({"from_qty": start, "to_qty": cursor, "qty": qty, "rate": rate})
    return parsed


def serialize_bands(bands: list[dict[str, Decimal]]) -> str:
    """Deterministically serialize canonical Decimal band dicts to JSON."""
    if not bands:
        return "[]"
    normalized = _merge_adjacent_bands(bands)
    payload = [
        {
            "from_qty": _dec_str(b["from_qty"]),
            "to_qty": _dec_str(b["to_qty"]),
            "qty": _dec_str(b["qty"]),
            "rate": _dec_str(b["rate"]),
        }
        for b in normalized
    ]
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def evaluate_bands(
    bands_or_json,
    factor=1,
    *,
    precision: int | None = DEFAULT_VALUE_PRECISION,
) -> Decimal:
    """Evaluate total value = SUM(band.qty * band.rate) * factor."""
    factor_dec = _to_decimal(factor if factor is not None else 1, label="Pricing factor")
    if factor_dec <= ZERO:
        raise ValueError("Pricing factor must be greater than zero.")
    bands = parse_bands(bands_or_json)
    subtotal = sum((b["qty"] * b["rate"] for b in bands), ZERO)
    return _round_value(subtotal * factor_dec, precision=precision)


def bands_total_qty(bands_or_json) -> Decimal:
    bands = parse_bands(bands_or_json)
    return sum((b["qty"] for b in bands), ZERO)


def trim_bands_to_qty(bands: list[dict[str, Decimal]], target_qty: Decimal) -> list[dict[str, Decimal]]:
    """Trim bands from the top down so total quantity equals ``target_qty`` (or less if bands are shorter)."""
    if target_qty <= ZERO:
        return []
    remaining = target_qty
    kept: list[dict[str, Decimal]] = []
    for band in parse_bands(bands):
        if remaining <= ZERO:
            break
        take = min(band["qty"], remaining)
        if take > ZERO:
            kept.append({"qty": take, "rate": band["rate"]})
            remaining -= take
    return _merge_adjacent_bands(kept)


def compute_revision_valuation(
    *,
    original_qty,
    previous_qty,
    revised_qty,
    contract_unit_price,
    previous_unit_price=None,
    revised_unit_price=None,
    factor=1,
    rate_application_basis: str | None = None,
    rate_threshold_qty=0,
    threshold_pct=25,
    effective_qty=None,
    previous_bands=None,
    is_omission: bool = False,
    precision: int | None = DEFAULT_VALUE_PRECISION,
) -> dict:
    """Compute authoritative banded valuation for a BOQ Quantity Revision or VO Line.

    Returns a dictionary containing Decimal values (`previous_value`, `revised_value`,
    `delta_value`, `effective_boundary_qty`, `bands`) and canonical `bands_json`
    plus `financial_rule_version = "quantity-value-bands/v2"`.
    """
    orig_q = _to_decimal(original_qty, label="Original quantity")
    prev_q = _to_decimal(previous_qty, label="Previous quantity")
    rev_q = _to_decimal(revised_qty, label="Revised quantity")
    contract_r = _to_decimal(contract_unit_price, label="Contract unit price")
    prev_r = (
        _to_decimal(previous_unit_price, label="Previous unit price")
        if previous_unit_price is not None
        else contract_r
    )
    rev_r = (
        _to_decimal(revised_unit_price, label="Revised unit price")
        if revised_unit_price is not None
        else prev_r
    )
    fac = _to_decimal(factor if factor is not None else 1, label="Pricing factor")
    thresh_q = _to_decimal(rate_threshold_qty, label="Rate threshold quantity")
    thresh_pct = _to_decimal(threshold_pct if threshold_pct is not None else 25, label="Threshold %")
    eff_q = _to_decimal(effective_qty, label="Effective quantity", allow_none=True)

    if orig_q < ZERO or prev_q < ZERO or rev_q < ZERO:
        raise ValueError("Quantities cannot be negative.")
    if contract_r < ZERO or prev_r < ZERO or rev_r < ZERO:
        raise ValueError("Unit prices cannot be negative.")
    if fac <= ZERO:
        raise ValueError("Pricing factor must be greater than zero.")
    if thresh_q < ZERO or thresh_pct < ZERO:
        raise ValueError("Threshold quantity and percentage cannot be negative.")

    basis = (rate_application_basis or "").strip() or RATE_BASIS_UNCHANGED
    if basis not in VALID_RATE_BASES:
        raise ValueError(f"Unsupported rate application basis: {basis}")

    parsed_prev_bands = parse_bands(previous_bands)
    if parsed_prev_bands:
        previous_value = evaluate_bands(parsed_prev_bands, fac, precision=precision)
    else:
        previous_value = _round_value(prev_q * prev_r * fac, precision=precision)

    # Omission or zero revised quantity always produces empty bands and zero value.
    if is_omission or rev_q == ZERO:
        revised_bands: list[dict[str, Decimal]] = []
        boundary = ZERO
    elif basis == RATE_BASIS_WHOLE:
        revised_bands = _merge_adjacent_bands([{"qty": rev_q, "rate": rev_r}])
        boundary = ZERO
    elif basis == RATE_BASIS_EXCESS_TENDER:
        boundary = orig_q
        base_qty = min(rev_q, boundary)
        excess_qty = max(ZERO, rev_q - boundary)
        revised_bands = _merge_adjacent_bands(
            [
                {"qty": base_qty, "rate": contract_r},
                {"qty": excess_qty, "rate": rev_r},
            ]
        )
    elif basis == RATE_BASIS_EXCESS_THRESHOLD:
        boundary = thresh_q if thresh_q > ZERO else (orig_q * (ONE + thresh_pct / HUNDRED))
        base_qty = min(rev_q, boundary)
        excess_qty = max(ZERO, rev_q - boundary)
        revised_bands = _merge_adjacent_bands(
            [
                {"qty": base_qty, "rate": contract_r},
                {"qty": excess_qty, "rate": rev_r},
            ]
        )
    elif basis == RATE_BASIS_PROSPECTIVE:
        if eff_q is None:
            raise ValueError(
                "Effective quantity is required when Rate Application Basis is 'Prospective From Effective Qty'."
            )
        if eff_q < ZERO:
            raise ValueError("Effective quantity cannot be negative.")
        if eff_q > rev_q:
            raise ValueError("Effective quantity cannot exceed revised quantity.")
        boundary = eff_q
        seed_bands = parsed_prev_bands or (
            _merge_adjacent_bands([{"qty": prev_q, "rate": prev_r}]) if prev_q > ZERO else []
        )
        preserved = trim_bands_to_qty(seed_bands, eff_q)
        preserved_qty = bands_total_qty(preserved)
        gap_before_boundary = max(ZERO, eff_q - preserved_qty)
        prospective_qty = max(ZERO, rev_q - eff_q)
        revised_bands = _merge_adjacent_bands(
            [
                *preserved,
                {"qty": gap_before_boundary, "rate": prev_r},
                {"qty": prospective_qty, "rate": rev_r},
            ]
        )
    else:
        # RATE_BASIS_UNCHANGED:
        # - Preserve existing bands when reducing across bands (trims top band down).
        # - Extend with contract_r (or prev_r when contract_r == 0 for variation items) when growing.
        boundary = ZERO
        fill_rate = contract_r if contract_r > ZERO else prev_r
        if parsed_prev_bands:
            prev_band_qty = bands_total_qty(parsed_prev_bands)
            if rev_q <= prev_band_qty:
                revised_bands = trim_bands_to_qty(parsed_prev_bands, rev_q)
            else:
                revised_bands = _merge_adjacent_bands(
                    [*parsed_prev_bands, {"qty": rev_q - prev_band_qty, "rate": fill_rate}]
                )
        else:
            revised_bands = _merge_adjacent_bands([{"qty": rev_q, "rate": fill_rate}])

    revised_value = evaluate_bands(revised_bands, fac, precision=precision)
    delta_value = _round_value(revised_value - previous_value, precision=precision)

    return {
        "financial_rule_version": RULE_VERSION_V2,
        "rate_application_basis": basis,
        "effective_boundary_qty": boundary,
        "bands": revised_bands,
        "bands_json": serialize_bands(revised_bands),
        "previous_value": previous_value,
        "revised_value": revised_value,
        "delta_value": delta_value,
        "pricing_factor": fac,
    }


def evaluate_item_revised_value(item_row, *, precision: int | None = DEFAULT_VALUE_PRECISION) -> Decimal:
    """Compute authoritative revised value for a BOQ Item row/doc (v2 banded or legacy v1)."""
    if not item_row:
        return ZERO
    getter = item_row.get if hasattr(item_row, "get") else lambda k, d=None: getattr(item_row, k, d)
    bands_json = (getter("current_rate_bands_json") or "").strip()
    factor = getter("factor")
    if factor is None:
        factor = 1
    if bands_json:
        return evaluate_bands(bands_json, factor, precision=precision)
    qty = getter("current_revised_qty")
    if qty is None:
        qty = getter("quantity") or 0
    rate = getter("current_revised_unit_price")
    if rate is None:
        rate = getter("contract_unit_price") or 0
    return _round_value(
        _to_decimal(qty, label="Quantity")
        * _to_decimal(rate, label="Unit price")
        * _to_decimal(factor, label="Factor"),
        precision=precision,
    )


def item_revised_value_sql(alias: str = "i") -> str:
    """Canonical SQL expression matching ``evaluate_item_revised_value`` across all rollups and reports."""
    p = f"{alias}." if alias else ""
    return (
        f"CASE "
        f"WHEN COALESCE({p}current_rate_bands_json, '') != '' "
        f"THEN COALESCE({p}current_revised_value, 0) "
        f"ELSE COALESCE({p}current_revised_qty, {p}quantity) "
        f"* COALESCE({p}current_revised_unit_price, {p}contract_unit_price) "
        f"* COALESCE({p}factor, 1.0) "
        f"END"
    )
