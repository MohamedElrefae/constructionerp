"""Pure-Python exact Decimal IPC Core Engine (Slice 2A).

Zero Frappe/ERPNext imports and zero binary floating-point (``flt``/``float``) arithmetic.
Can be tested directly offline via ``importlib.util.spec_from_file_location`` and reused by
Frappe services and controllers.

Orthogonality rule (``PHASE2_IPC_SESSION_CONSOLIDATED_HANDOFF.md`` §4.1):
- Rate-band valuation (``boq_valuation.py`` v2 / ``value_quantity_from_bands``) produces ``L``.
- Three-engine deduction rollup (Engines A/B/C) consumes ``L`` as a frozen input and
  computes ``M``, ``N``, ``P = L - N``, audit ``uncapped_net_b``/``capped_net_b``,
  signed variance decomposition (``cap_artifact + rate_mix_signal == total_variance``),
  and diagnostic ``m_effective`` without re-deriving rates.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path


def _load_boq_valuation():
    """Load sibling ``boq_valuation.py`` safely in both Frappe and offline-guarded suites."""
    try:
        from construction.services import boq_valuation as mod

        return mod
    except (ImportError, AssertionError):
        cached = sys.modules.get("boq_valuation")
        if cached is not None:
            return cached
        path = Path(__file__).resolve().with_name("boq_valuation.py")
        spec = importlib.util.spec_from_file_location("boq_valuation", path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Could not locate boq_valuation.py at {path}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["boq_valuation"] = mod
        spec.loader.exec_module(mod)
        return mod


_boq_val = _load_boq_valuation()

RULE_VERSION_V1 = _boq_val.RULE_VERSION_V1
RULE_VERSION_V2 = _boq_val.RULE_VERSION_V2
RATE_BASIS_UNCHANGED = _boq_val.RATE_BASIS_UNCHANGED
bands_total_qty = _boq_val.bands_total_qty
evaluate_bands = _boq_val.evaluate_bands
parse_bands = _boq_val.parse_bands
serialize_bands = _boq_val.serialize_bands
trim_bands_to_qty = _boq_val.trim_bands_to_qty

IPC_VALUATION_RULE_VERSION = "ipc-valuation/v1"

ZERO = Decimal("0")
ONE = Decimal("1")
HUNDRED = Decimal("100")

VALID_DEDUCTION_MODES = frozenset({"none", "weighted"})
VALID_ROUNDING_MODES = {
    "ROUND_HALF_UP": ROUND_HALF_UP,
    "ROUND_HALF_EVEN": ROUND_HALF_EVEN,
}

VALID_TOLERANCE_REFERENCES = frozenset(
    {
        "Original Tender Qty",
        "Baseline Lock Qty",
        "Revised Approved Qty",
    }
)
VALID_BEYOND_TOLERANCE_TREATMENTS = frozenset(
    {
        "Require Approved Revised Rate / VO",
        "Allow Authorized Provisional Rate",
        "Contract Rate Until Amended",
    }
)
VALID_VAT_REGIMES = frozenset(
    {
        "Historical 5% Schedule Tax",
        "Law 157/2025 Existing (36% x 14%)",
        "Law 157/2025 General (14%)",
        "Exempt / Other",
    }
)
VALID_VAT_WITHHOLDING_REGIMES = frozenset(
    {
        "None",
        "Full Employer Withholding (100%)",
        "Government Direct Remittance (20% of VAT)",
    }
)
VALID_ADJUSTMENT_TYPES = frozenset(
    {
        "Item Qty/Value Correction",
        "Financial Deduction/Retention Adjustment",
        "Item Reversal",
        "Full Certificate Supersession",
    }
)
VALID_FINANCIAL_EFFECTS = frozenset(
    {
        "Carry Into Next IPC",
        "Issue Supplementary/Credit Invoice",
        "Supersede Prior Unsettled Invoice",
    }
)
VALID_D12_NEGATIVE_CLASSIFICATIONS = frozenset(
    {
        "Quantity Movement",
        "Value Movement",
        "Commercial Adjustment",
    }
)

# Ordered typed components for IPC Financial Summary (DEC-05, DEC-06, DEC-07, AD-07, FD-22, FD-23).
FINANCIAL_COMPONENT_SPECS: tuple[tuple[str, str], ...] = (
    ("Gross Certified Work (Original)", "Addition"),
    ("Gross Certified Work (Variations)", "Addition"),
    ("Gross Certified Value (Total)", "Subtotal"),
    ("Stockpiled Materials (Net)", "Addition"),
    ("Materials Price Differences", "Addition"),
    ("VAT Added", "Addition"),
    ("VAT Withheld", "Deduction"),
    ("Advance Recovery", "Deduction"),
    ("Initial Retention", "Deduction"),
    ("Final Retention", "Deduction"),
    ("Insurance / Social Insurance", "Deduction"),
    ("Tax Withholding", "Deduction"),
    ("Penalty / Liquidated Damages", "Deduction"),
    ("Commercial Adjustment", "Addition"),
    ("Other Deductions / Additions", "Addition"),
    ("Tax Adjustment / Reference", "Addition"),
    ("Approved Net Payable", "Net Total"),
)
FINANCIAL_COMPONENT_DIRECTIONS = dict(FINANCIAL_COMPONENT_SPECS)
# Components that always form part of the pre-VAT invoice base.  A negative movement here
# already lowers the invoice and must never also be recovered as a settlement deduction.
INVOICE_BASE_ADDITION_COMPONENTS = frozenset(
    {
        "Stockpiled Materials (Net)",
        "Materials Price Differences",
    }
)
# D-03 once-only negative supply carry.  It is a signed pre-VAT addition to the invoice base
# only when the certificate snapshot explicitly records the applied carry (see
# ``invoice_base_tax_adjustment_amount``).  A legacy/manual ``Tax Adjustment / Reference``
# row keeps the original settlement-adjustment interpretation.
D03_CARRY_COMPONENT = "Tax Adjustment / Reference"
SYSTEM_COMPUTED_SUMMARY_COMPONENTS = frozenset(
    {
        "Gross Certified Work (Original)",
        "Gross Certified Work (Variations)",
        "Gross Certified Value (Total)",
    }
)


class IPCValidationError(ValueError):
    """Pure-Python ValueError carrying structured code and placeholder args for caller localization."""

    def __init__(self, code: str, message: str, message_args: tuple = ()):
        super().__init__(message)
        self.code = code
        self.message = message
        self.message_args = tuple(message_args)


def to_decimal(
    value,
    *,
    label: str = "value",
    allow_none: bool = False,
    reject_float: bool = False,
) -> Decimal | None:
    """Parse ``value`` into a finite ``Decimal`` without binary float conversion."""
    if value is None or value == "":
        return None if allow_none else ZERO
    if isinstance(value, bool):
        raise IPCValidationError("decimal_must_be_numeric", f"{label} must be numeric.", (label,))
    if reject_float and isinstance(value, float):
        raise IPCValidationError(
            "decimal_no_binary_float",
            f"{label} cannot be a binary float; pass Decimal or string.",
            (label,),
        )
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise IPCValidationError(
            "decimal_invalid_number", f"{label} must be a valid number.", (label,)
        ) from exc
    if not dec.is_finite():
        raise IPCValidationError("decimal_must_be_finite", f"{label} must be a finite number.", (label,))
    return dec


def dec_str(dec: Decimal) -> str:
    """Serialize a ``Decimal`` without scientific notation or redundant trailing zeros."""
    normalized = dec.normalize()
    if normalized == ZERO:
        return "0"
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def round_currency(
    value,
    *,
    precision: int = 2,
    rounding_mode: str = "ROUND_HALF_UP",
) -> Decimal:
    """Quantize a monetary ``Decimal`` using contract rounding settings."""
    if rounding_mode not in VALID_ROUNDING_MODES:
        raise IPCValidationError(
            "unsupported_rounding_mode",
            f"Unsupported rounding mode: {rounding_mode}",
            (rounding_mode,),
        )
    prec = int(precision)
    if prec < 0 or prec > 9:
        raise IPCValidationError(
            "unsupported_rounding_precision",
            f"Unsupported rounding precision: {precision}",
            (precision,),
        )
    dec = to_decimal(value, label="monetary value")
    quantum = Decimal(1).scaleb(-prec)
    return dec.quantize(quantum, rounding=VALID_ROUNDING_MODES[rounding_mode])


def _normalize_for_hash(obj):
    if isinstance(obj, float):
        raise ValueError("Canonical SHA-256 payload must not contain binary floats.")
    if isinstance(obj, Decimal):
        return dec_str(obj)
    if isinstance(obj, dict):
        return {str(k): _normalize_for_hash(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [_normalize_for_hash(v) for v in obj]
    return obj


def compute_canonical_sha256(payload) -> str:
    """Return deterministic SHA-256 hex digest over normalized Decimal/JSON data."""
    normalized = _normalize_for_hash(payload)
    encoded = json.dumps(
        normalized,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compute_period_movement(
    current_cum_value,
    prior_cum_value,
    *,
    precision: int = 2,
    rounding_mode: str = "ROUND_HALF_UP",
) -> Decimal:
    """Compute period movement from quantized cumulative totals (zero cent drift)."""
    q_curr = round_currency(current_cum_value, precision=precision, rounding_mode=rounding_mode)
    q_prev = round_currency(prior_cum_value, precision=precision, rounding_mode=rounding_mode)
    return round_currency(q_curr - q_prev, precision=precision, rounding_mode=rounding_mode)


def value_quantity_from_bands(
    qty,
    *,
    rate_bands=None,
    contract_unit_price=ZERO,
    factor=ONE,
    beyond_band_rate=None,
    precision: int = 2,
    rounding_mode: str = "ROUND_HALF_UP",
) -> dict:
    """Orthogonal rate-band valuation layer producing frozen cumulative gross ``L``.

    Evaluates strictly at BOQ Item cumulative level using ``boq_valuation.py`` v2 bands
    when supplied, or single unit price * factor otherwise.
    """
    qty_dec = to_decimal(qty, label="Quantity")
    if qty_dec < ZERO:
        raise IPCValidationError(
            "negative_certified_qty_band",
            "Certified quantity cannot be negative in band valuation.",
        )
    unit_price_dec = to_decimal(contract_unit_price, label="Contract unit price")
    factor_dec = to_decimal(factor if factor is not None and factor != "" else ONE, label="Factor")
    if factor_dec <= ZERO:
        raise IPCValidationError(
            "non_positive_pricing_factor",
            "Pricing factor must be greater than zero.",
        )
    overflow_rate = (
        to_decimal(beyond_band_rate, label="Beyond-band rate")
        if beyond_band_rate is not None and beyond_band_rate != ""
        else unit_price_dec
    )

    if qty_dec == ZERO:
        zero_curr = round_currency(ZERO, precision=precision, rounding_mode=rounding_mode)
        return {
            "gross_value": zero_curr,
            "raw_gross_value": ZERO,
            "effective_unit_rate": unit_price_dec,
            "trimmed_bands": [],
            "rate_band_version": RULE_VERSION_V2 if rate_bands else RULE_VERSION_V1,
        }

    parsed = parse_bands(rate_bands) if rate_bands else []
    if parsed:
        band_cap_qty = bands_total_qty(parsed)
        if qty_dec <= band_cap_qty:
            trimmed = trim_bands_to_qty(parsed, qty_dec)
            raw_gross = evaluate_bands(trimmed, factor_dec, precision=None)
        else:
            overflow_qty = qty_dec - band_cap_qty
            trimmed = list(parsed)
            if overflow_qty > ZERO:
                trimmed.append(
                    {
                        "from_qty": band_cap_qty,
                        "to_qty": qty_dec,
                        "qty": overflow_qty,
                        "rate": overflow_rate,
                    }
                )
            raw_gross = evaluate_bands(parsed, factor_dec, precision=None) + (
                overflow_qty * overflow_rate * factor_dec
            )
        version = RULE_VERSION_V2
    else:
        raw_gross = qty_dec * unit_price_dec * factor_dec
        trimmed = [
            {
                "from_qty": ZERO,
                "to_qty": qty_dec,
                "qty": qty_dec,
                "rate": unit_price_dec,
            }
        ]
        version = RULE_VERSION_V1

    gross_value = round_currency(raw_gross, precision=precision, rounding_mode=rounding_mode)
    effective_rate = raw_gross / (qty_dec * factor_dec)
    return {
        "gross_value": gross_value,
        "raw_gross_value": raw_gross,
        "effective_unit_rate": effective_rate,
        "trimmed_bands": trimmed,
        "rate_band_version": version,
    }


def evaluate_tolerance_ad04(
    *,
    original_qty,
    baseline_lock_qty=None,
    revised_approved_qty=None,
    accepted_measured_cum_qty,
    target_certified_cum_qty,
    rate_bands=None,
    contract_unit_price=ZERO,
    factor=ONE,
    policy: dict | None = None,
    approved_vo_covers_qty: bool = False,
    authorized_provisional_rate=None,
    allow_owner_override: bool = False,
    precision: int = 2,
    rounding_mode: str = "ROUND_HALF_UP",
) -> dict:
    """Evaluate AD-04 contract quantity tolerance and emit non-blocking VO Attention signals.

    Never auto-creates Variation Orders. Uses only contract-configured tolerance parameters.
    """
    cfg = policy or {}
    ref_basis = (cfg.get("tolerance_reference_qty") or "Original Tender Qty").strip()
    if ref_basis not in VALID_TOLERANCE_REFERENCES:
        raise IPCValidationError(
            "unsupported_tolerance_reference_basis",
            f"Unsupported tolerance reference basis: {ref_basis}",
            (ref_basis,),
        )

    orig_q = to_decimal(original_qty, label="Original qty")
    base_q = to_decimal(baseline_lock_qty, label="Baseline lock qty", allow_none=True)
    rev_q = to_decimal(revised_approved_qty, label="Revised approved qty", allow_none=True)
    measured_q = to_decimal(accepted_measured_cum_qty, label="Accepted measured cum qty")
    target_q = to_decimal(target_certified_cum_qty, label="Target certified cum qty")
    unit_price_dec = to_decimal(contract_unit_price, label="Contract unit price")
    factor_dec = to_decimal(factor if factor is not None and factor != "" else ONE, label="Factor")
    if factor_dec <= ZERO:
        raise IPCValidationError(
            "non_positive_pricing_factor",
            "Pricing factor must be greater than zero.",
        )

    inc_pct = to_decimal(cfg.get("increase_tolerance_pct"), label="Increase tolerance %")
    dec_pct = to_decimal(cfg.get("decrease_tolerance_pct"), label="Decrease tolerance %")
    vo_thresh_raw = cfg.get("vo_attention_threshold")
    vo_thresh_pct = (
        to_decimal(vo_thresh_raw, label="VO attention threshold %")
        if vo_thresh_raw is not None and vo_thresh_raw != ""
        else inc_pct
    )
    beyond_treatment = (
        cfg.get("rate_treatment_beyond_tolerance") or "Require Approved Revised Rate / VO"
    ).strip()
    if beyond_treatment not in VALID_BEYOND_TOLERANCE_TREATMENTS:
        raise IPCValidationError(
            "unsupported_beyond_tolerance_rate_treatment",
            f"Unsupported beyond-tolerance rate treatment: {beyond_treatment}",
            (beyond_treatment,),
        )
    prov_auth = bool(cfg.get("provisional_rate_authorization"))
    prov_ceiling_pct = to_decimal(cfg.get("provisional_rate_ceiling"), label="Provisional rate ceiling %")
    prov_rate = to_decimal(authorized_provisional_rate, label="Authorized provisional rate", allow_none=True)

    if inc_pct < ZERO or dec_pct < ZERO or vo_thresh_pct < ZERO or prov_ceiling_pct < ZERO:
        raise IPCValidationError(
            "negative_tolerance_percentage",
            "Tolerance percentages cannot be negative.",
        )

    if ref_basis == "Baseline Lock Qty" and base_q is not None:
        ref_qty = base_q
    elif ref_basis == "Revised Approved Qty" and rev_q is not None:
        ref_qty = rev_q
    else:
        ref_qty = orig_q

    tolerance_ceiling_qty = ref_qty * (ONE + inc_pct / HUNDRED)
    tolerance_floor_qty = max(ZERO, ref_qty * (ONE - dec_pct / HUNDRED))
    vo_threshold_qty = ref_qty * (ONE + vo_thresh_pct / HUNDRED)

    has_approved_scope_expansion = bool(
        approved_vo_covers_qty or (rev_q is not None and rev_q > tolerance_ceiling_qty)
    )
    if has_approved_scope_expansion:
        if rev_q is not None:
            effective_authorized_ceiling = max(tolerance_ceiling_qty, rev_q)
        elif approved_vo_covers_qty:
            effective_authorized_ceiling = max(tolerance_ceiling_qty, measured_q, target_q)
        else:
            effective_authorized_ceiling = tolerance_ceiling_qty
    else:
        effective_authorized_ceiling = tolerance_ceiling_qty

    within_tolerance_certifiable_qty = min(target_q, effective_authorized_ceiling)
    peak_qty = max(measured_q, target_q)
    beyond_tolerance_exposure_qty = max(ZERO, peak_qty - effective_authorized_ceiling)
    certified_beyond_ceiling_qty = max(ZERO, target_q - effective_authorized_ceiling)

    if peak_qty > vo_threshold_qty and not (
        peak_qty <= effective_authorized_ceiling and has_approved_scope_expansion
    ):
        vo_attention_required = True
        vo_attention_status = "VO Attention Required"
    elif peak_qty > tolerance_ceiling_qty and has_approved_scope_expansion:
        vo_attention_required = False
        vo_attention_status = "Covered by Approved VO/Revision"
    elif dec_pct > ZERO and target_q > ZERO and target_q < tolerance_floor_qty:
        vo_attention_required = True
        vo_attention_status = "Decrease Beyond Tolerance"
    elif peak_qty > ZERO:
        vo_attention_required = False
        vo_attention_status = "Within Tolerance"
    else:
        vo_attention_required = False
        vo_attention_status = "None"

    within_val = value_quantity_from_bands(
        within_tolerance_certifiable_qty,
        rate_bands=rate_bands,
        contract_unit_price=unit_price_dec,
        factor=factor_dec,
        precision=precision,
        rounding_mode=rounding_mode,
    )["gross_value"]

    exposure_rate = prov_rate if prov_rate is not None else unit_price_dec
    decision_val = round_currency(
        beyond_tolerance_exposure_qty * exposure_rate * factor_dec,
        precision=precision,
        rounding_mode=rounding_mode,
    )

    can_certify_target_qty = True
    gate_reason = ""
    if certified_beyond_ceiling_qty > ZERO and not allow_owner_override:
        if beyond_treatment == "Contract Rate Until Amended":
            can_certify_target_qty = True
        elif beyond_treatment == "Allow Authorized Provisional Rate":
            if not prov_auth or prov_rate is None:
                can_certify_target_qty = False
                gate_reason = (
                    "Beyond-tolerance certification requires an explicitly authorized provisional rate."
                )
            elif prov_ceiling_pct > ZERO and unit_price_dec > ZERO:
                max_prov_rate = unit_price_dec * (prov_ceiling_pct / HUNDRED)
                if prov_rate > max_prov_rate:
                    can_certify_target_qty = False
                    gate_reason = "Provisional rate exceeds contract provisional rate ceiling percentage."
        else:
            can_certify_target_qty = False
            gate_reason = (
                "Certified quantity exceeds tolerance ceiling without an approved VO or scope revision."
            )

    return {
        "tolerance_reference_qty": ref_qty,
        "tolerance_floor_qty": tolerance_floor_qty,
        "tolerance_ceiling_qty": tolerance_ceiling_qty,
        "vo_threshold_qty": vo_threshold_qty,
        "effective_authorized_ceiling": effective_authorized_ceiling,
        "within_tolerance_certifiable_qty": within_tolerance_certifiable_qty,
        "beyond_tolerance_exposure_qty": beyond_tolerance_exposure_qty,
        "certified_beyond_ceiling_qty": certified_beyond_ceiling_qty,
        "vo_attention_required": vo_attention_required,
        "vo_attention_status": vo_attention_status,
        "value_at_contract_rate": within_val,
        "value_requiring_commercial_decision": decision_val,
        "can_certify_target_qty": can_certify_target_qty,
        "certification_gate_reason": gate_reason,
    }


def compute_three_engine_item_rollup(
    *,
    nodes: list[dict],
    deduction_mode: str,
    frozen_gross_l,
    cap_qty=None,
    default_reference_rate=None,
    default_factor=ONE,
    precision: int = 2,
    rounding_mode: str = "ROUND_HALF_UP",
) -> dict:
    """Compute orthogonal Engines A (Primary), B (Audit), and C (Diagnostic) on one BOQ Item.

    - Engine A produces owner-facing ``K``, ``L`` (consumed frozen), ``M``, ``N``, ``P = L - N``.
    - Engine B preserves bottom-up uncapped node truth (``uncapped_net_b``), computes
      proportional ``capped_net_b``, and isolates ``cap_artifact`` and ``rate_mix_signal``
      with exact invariant ``cap_artifact + rate_mix_signal == total_variance``.
    - Engine C computes diagnostic ``m_effective`` (marked undefined when ``L == 0``).
    """
    mode = (deduction_mode or "none").strip()
    if mode not in VALID_DEDUCTION_MODES:
        raise ValueError(f"Unsupported deduction_mode: {deduction_mode}")

    l_value = round_currency(frozen_gross_l, precision=precision, rounding_mode=rounding_mode)
    cap_dec = to_decimal(cap_qty, label="Cap quantity", allow_none=True)
    if cap_dec is not None and cap_dec < ZERO:
        raise ValueError("Cap quantity cannot be negative.")
    def_factor = to_decimal(
        default_factor if default_factor is not None and default_factor != "" else ONE,
        label="Default factor",
    )
    if def_factor <= ZERO:
        raise ValueError("Default factor must be greater than zero.")
    def_rate_opt = to_decimal(default_reference_rate, label="Default reference rate", allow_none=True)

    normalized_nodes: list[dict] = []
    cumulative_executed_qty = ZERO
    missing_retention_node_count = 0
    weighted_ret_numerator = ZERO

    for idx, node in enumerate(nodes or ()):
        exec_q = to_decimal(node.get("executed_qty"), label=f"Node {idx + 1} executed_qty")
        if exec_q < ZERO:
            raise ValueError(f"Node {idx + 1} executed_qty cannot be negative.")
        plan_q = to_decimal(node.get("planned_qty"), label=f"Node {idx + 1} planned_qty", allow_none=True)
        raw_ret = node.get("percent_retention")
        if "retention_is_explicit" in node:
            ret_is_explicit = bool(node.get("retention_is_explicit"))
            if not ret_is_explicit:
                raw_ret = None
        else:
            ret_is_explicit = raw_ret is not None and raw_ret != ""
        if not ret_is_explicit and exec_q > ZERO:
            missing_retention_node_count += 1
        ret_pct = to_decimal(raw_ret, label=f"Node {idx + 1} percent_retention")
        if ret_pct < ZERO or ret_pct > HUNDRED:
            raise ValueError(f"Node {idx + 1} percent_retention must be between 0 and 100.")
        node_factor = to_decimal(
            node.get("factor") if node.get("factor") not in (None, "") else def_factor,
            label=f"Node {idx + 1} factor",
        )
        if node_factor <= ZERO:
            raise ValueError(f"Node {idx + 1} factor must be greater than zero.")
        node_rate = to_decimal(
            node.get("reference_rate"),
            label=f"Node {idx + 1} reference_rate",
            allow_none=True,
        )
        cumulative_executed_qty += exec_q
        if mode == "weighted":
            weighted_ret_numerator += exec_q * ret_pct

        normalized_nodes.append(
            {
                **node,
                "executed_qty": exec_q,
                "planned_qty": plan_q,
                "percent_retention": ret_pct,
                "retention_is_explicit": ret_is_explicit,
                "factor": node_factor,
                "reference_rate": node_rate,
            }
        )

    certified_k = min(cumulative_executed_qty, cap_dec) if cap_dec is not None else cumulative_executed_qty
    uncertified_wip_cap_qty = max(ZERO, cumulative_executed_qty - certified_k)

    # Engine A: quantity-weighted average M across pre-cap executed quantities.
    if mode == "none" or cumulative_executed_qty == ZERO:
        m_pct = ZERO
        n_value = round_currency(ZERO, precision=precision, rounding_mode=rounding_mode)
    else:
        m_pct = weighted_ret_numerator / cumulative_executed_qty
        n_value = round_currency(
            l_value * (m_pct / HUNDRED),
            precision=precision,
            rounding_mode=rounding_mode,
        )
    p_value = round_currency(l_value - n_value, precision=precision, rounding_mode=rounding_mode)

    # Fallback reference rate for Engine B when per-node rate is omitted.
    if def_rate_opt is not None:
        fallback_rate = def_rate_opt
    elif certified_k > ZERO:
        fallback_rate = l_value / (certified_k * def_factor)
    else:
        fallback_rate = ZERO

    # Engine B: bottom-up node-cumulative on executed value (report-only, uncapped).
    uncapped_b_raw = ZERO
    node_results: list[dict] = []
    for n in normalized_nodes:
        exec_q = n["executed_qty"]
        plan_q = n["planned_qty"]
        ref_rate = n["reference_rate"] if n["reference_rate"] is not None else fallback_rate
        ret_fraction = ZERO if mode == "none" else (n["percent_retention"] / HUNDRED)
        node_gross = exec_q * ref_rate * n["factor"]
        node_ded = node_gross * ret_fraction
        node_net_raw = node_gross - node_ded
        uncapped_b_raw += node_net_raw

        if plan_q is not None and plan_q > ZERO:
            pct_complete = (exec_q / plan_q) * HUNDRED
            pct_complete_undefined = False
        else:
            pct_complete = ZERO
            pct_complete_undefined = True

        node_results.append(
            {
                "boq_item_stage": n.get("boq_item_stage"),
                "execution_breakdown_node_id": n.get("execution_breakdown_node_id"),
                "location_ref": n.get("location_ref"),
                "node_type": n.get("node_type") or ("Stage" if n.get("boq_item_stage") else "BOQ Item"),
                "executed_qty": exec_q,
                "planned_qty": plan_q,
                "percent_complete": pct_complete,
                "percent_complete_undefined": pct_complete_undefined,
                "percent_retention": n["percent_retention"],
                "retention_is_explicit": n["retention_is_explicit"],
                "reference_rate": ref_rate,
                "node_net_value_b": round_currency(
                    node_net_raw,
                    precision=precision,
                    rounding_mode=rounding_mode,
                ),
            }
        )

    uncapped_net_b = round_currency(uncapped_b_raw, precision=precision, rounding_mode=rounding_mode)
    if cumulative_executed_qty > ZERO and certified_k < cumulative_executed_qty:
        retained_fraction = certified_k / cumulative_executed_qty
        capped_net_b = round_currency(
            uncapped_b_raw * retained_fraction,
            precision=precision,
            rounding_mode=rounding_mode,
        )
    else:
        retained_fraction = ONE if cumulative_executed_qty > ZERO else ZERO
        capped_net_b = uncapped_net_b

    # Signed variance decomposition (exact zero residual).
    cap_artifact = round_currency(
        capped_net_b - uncapped_net_b,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    rate_mix_signal = round_currency(
        p_value - capped_net_b,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    total_variance = round_currency(
        p_value - uncapped_net_b,
        precision=precision,
        rounding_mode=rounding_mode,
    )

    # Engine C: M_effective back-solved diagnostic (report-only).
    if l_value == ZERO:
        m_effective = None
        m_effective_undefined = True
    else:
        m_effective = ((l_value - capped_net_b) / l_value) * HUNDRED
        m_effective_undefined = False

    return {
        "deduction_mode": mode,
        "cumulative_executed_qty": cumulative_executed_qty,
        "certified_k": certified_k,
        "uncertified_wip_cap_qty": uncertified_wip_cap_qty,
        "gross_l": l_value,
        "progress_retention_pct": m_pct,
        "deduction_n": n_value,
        "net_p": p_value,
        "uncapped_net_b": uncapped_net_b,
        "capped_net_b": capped_net_b,
        "retained_fraction": retained_fraction,
        "cap_artifact": cap_artifact,
        "rate_mix_signal": rate_mix_signal,
        "total_variance": total_variance,
        "m_effective": m_effective,
        "m_effective_undefined": m_effective_undefined,
        "m_effective_reference_basis": "capped_net_b",
        "missing_retention_node_count": missing_retention_node_count,
        "node_results": node_results,
    }


def validate_financial_summary_bridge(
    rows: list[dict],
    *,
    prices_include_vat: bool = False,
    vat_withholding_applies: bool = False,
    advance_remaining_before=None,
    allow_advance_over_recovery: bool = False,
    precision: int = 2,
    rounding_mode: str = "ROUND_HALF_UP",
) -> dict:
    """Validate Manual Verified Summary arithmetic, component separation, and balances (DEC-08).

    Never auto-computes contract/tax formulas; verifies exact Decimal sums, separate Initial
    vs Final Retention tracking, VAT policy flags, advance recovery ceiling, and cumulative
    running balances.
    """
    additions = ZERO
    deductions = ZERO
    seen_initial = False
    seen_final = False
    seen_net_total = False
    approved_advance_recovery = ZERO
    approved_initial_retention = ZERO
    approved_final_retention = ZERO
    declared_net_payable = None
    updated_rows: list[dict] = []

    adv_rem_before = to_decimal(
        advance_remaining_before,
        label="Advance remaining before",
        allow_none=True,
    )

    for idx, row in enumerate(rows or ()):
        comp = (row.get("component_type") or "").strip()
        if comp not in FINANCIAL_COMPONENT_DIRECTIONS:
            raise ValueError(f"Row {idx + 1}: unknown Financial Summary component '{comp}'.")
        expected_dir = FINANCIAL_COMPONENT_DIRECTIONS[comp]
        direction = (row.get("direction") or expected_dir).strip()
        if direction != expected_dir:
            raise ValueError(
                f"Row {idx + 1} ({comp}): direction '{direction}' does not match '{expected_dir}'."
            )

        sys_amt = round_currency(
            row.get("system_calculated_amount"), precision=precision, rounding_mode=rounding_mode
        )
        own_amt = round_currency(
            row.get("owner_certified_amount"), precision=precision, rounding_mode=rounding_mode
        )
        app_amt = round_currency(row.get("approved_amount"), precision=precision, rounding_mode=rounding_mode)
        prev_cum = round_currency(
            row.get("cumulative_previous_amount"), precision=precision, rounding_mode=rounding_mode
        )
        uses_system_baseline = sys_amt != ZERO or comp in SYSTEM_COMPUTED_SUMMARY_COMPONENTS
        baseline_amt = sys_amt if uses_system_baseline else own_amt
        variance = round_currency(app_amt - baseline_amt, precision=precision, rounding_mode=rounding_mode)

        has_override_reason = bool(
            (row.get("variance_reason_code") or "").strip() and (row.get("variance_reason") or "").strip()
        )
        if variance != ZERO and not has_override_reason and not row.get("allow_unexplained_variance"):
            ref_label = "system_calculated_amount" if uses_system_baseline else "owner_certified_amount"
            raise ValueError(
                f"Component '{comp}' diverges from {ref_label} by {dec_str(variance)}; "
                "variance_reason_code and variance_reason are required."
            )

        if comp == "VAT Added" and prices_include_vat and app_amt > ZERO and not has_override_reason:
            raise ValueError(
                "VAT Added must be 0 when prices_include_vat=1 unless an approved override reason is provided."
            )
        if (
            comp == "VAT Withheld"
            and not vat_withholding_applies
            and app_amt != ZERO
            and not has_override_reason
        ):
            raise ValueError(
                "VAT Withheld must be 0 when vat_withholding_applies=0 unless an approved override reason is provided."
            )

        if comp == "Initial Retention":
            if seen_initial:
                raise ValueError("Duplicate Initial Retention row in Financial Summary.")
            seen_initial = True
            approved_initial_retention = app_amt
        elif comp == "Final Retention":
            if seen_final:
                raise ValueError("Duplicate Final Retention row in Financial Summary.")
            seen_final = True
            approved_final_retention = app_amt
        elif comp == "Advance Recovery":
            approved_advance_recovery += app_amt

        if direction == "Addition":
            additions = round_currency(additions + app_amt, precision=precision, rounding_mode=rounding_mode)
        elif direction == "Deduction":
            if app_amt < ZERO:
                raise ValueError(
                    f"Deduction component '{comp}' must be non-negative (received {dec_str(app_amt)})."
                )
            deductions = round_currency(
                deductions + app_amt, precision=precision, rounding_mode=rounding_mode
            )
        elif direction == "Net Total":
            if seen_net_total:
                raise IPCValidationError(
                    "duplicate_net_total_row",
                    "Duplicate Approved Net Payable row in Financial Summary.",
                )
            seen_net_total = True
            declared_net_payable = app_amt

        curr_cum = round_currency(prev_cum + app_amt, precision=precision, rounding_mode=rounding_mode)
        updated_rows.append(
            {
                **row,
                "component_type": comp,
                "direction": direction,
                "system_calculated_amount": sys_amt,
                "owner_certified_amount": own_amt,
                "approved_amount": app_amt,
                "variance_amount": variance,
                "cumulative_previous_amount": prev_cum,
                "cumulative_current_amount": curr_cum,
            }
        )

    if (
        adv_rem_before is not None
        and approved_advance_recovery > adv_rem_before
        and not allow_advance_over_recovery
    ):
        raise ValueError(
            f"Advance Recovery ({dec_str(approved_advance_recovery)}) exceeds remaining advance "
            f"balance ({dec_str(adv_rem_before)})."
        )

    computed_net_payable = round_currency(
        additions - deductions,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    has_net_total_row = declared_net_payable is not None
    if has_net_total_row:
        net_variance = round_currency(
            declared_net_payable - computed_net_payable,
            precision=precision,
            rounding_mode=rounding_mode,
        )
    else:
        net_variance = None

    advance_remaining_after = (
        round_currency(
            adv_rem_before - approved_advance_recovery,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        if adv_rem_before is not None
        else None
    )

    return {
        "computed_net_payable": computed_net_payable,
        "declared_net_payable": declared_net_payable,
        "net_variance": net_variance,
        "has_net_total_row": has_net_total_row,
        "is_balanced": bool(has_net_total_row and net_variance == ZERO),
        "total_additions": additions,
        "total_deductions": deductions,
        "approved_advance_recovery": approved_advance_recovery,
        "approved_initial_retention": approved_initial_retention,
        "approved_final_retention": approved_final_retention,
        "advance_remaining_after": advance_remaining_after,
        "rows": updated_rows,
    }


def aggregate_contract_period_headers(
    header_summaries: list[dict],
    *,
    financial_rows: list[dict] | None = None,
    prices_include_vat: bool = False,
    vat_withholding_applies: bool = False,
    advance_remaining_before=None,
    allow_advance_over_recovery: bool = False,
    precision: int = 2,
    rounding_mode: str = "ROUND_HALF_UP",
) -> dict:
    """Aggregate per-BOQ-Header certified totals once per contract period (FD-17).

    Each header supplies its own cumulative net certified work and prior cumulative net
    certified work; deductions apply once on the combined contract period net movement.
    """
    if not header_summaries:
        raise ValueError("At least one BOQ Header summary is required for contract aggregation.")

    seen_headers: set[str] = set()
    cum_gross_before = ZERO
    cum_progress_ded = ZERO
    cum_net_curr = ZERO
    cum_net_prior = ZERO

    for h in header_summaries:
        h_name = (h.get("boq_header") or "").strip()
        if not h_name:
            raise ValueError("Each header summary must specify boq_header.")
        if h_name in seen_headers:
            raise ValueError(f"Duplicate BOQ Header '{h_name}' in contract aggregation.")
        seen_headers.add(h_name)

        cum_gross_before = round_currency(
            cum_gross_before + to_decimal(h.get("cumulative_gross_before_deductions")),
            precision=precision,
            rounding_mode=rounding_mode,
        )
        cum_progress_ded = round_currency(
            cum_progress_ded + to_decimal(h.get("cumulative_progress_deductions")),
            precision=precision,
            rounding_mode=rounding_mode,
        )
        cum_net_curr = round_currency(
            cum_net_curr + to_decimal(h.get("cumulative_net_certified_work")),
            precision=precision,
            rounding_mode=rounding_mode,
        )
        cum_net_prior = round_currency(
            cum_net_prior + to_decimal(h.get("prior_cumulative_net_certified_work")),
            precision=precision,
            rounding_mode=rounding_mode,
        )

    period_net_work = round_currency(
        cum_net_curr - cum_net_prior,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    bridge = (
        validate_financial_summary_bridge(
            financial_rows,
            prices_include_vat=prices_include_vat,
            vat_withholding_applies=vat_withholding_applies,
            advance_remaining_before=advance_remaining_before,
            allow_advance_over_recovery=allow_advance_over_recovery,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        if financial_rows is not None
        else None
    )

    return {
        "boq_headers": sorted(seen_headers),
        "cumulative_gross_before_deductions": cum_gross_before,
        "cumulative_progress_deductions": cum_progress_ded,
        "cumulative_net_certified_work": cum_net_curr,
        "prior_cumulative_net_certified_work": cum_net_prior,
        "period_net_certified_work": period_net_work,
        "bridge": bridge,
    }


def invoice_base_tax_adjustment_amount(cert_doc) -> Decimal | None:
    """Return the explicit snapshot-bound D-03 pre-VAT carry amount, or ``None`` for legacy.

    Certificates created before the D-03 snapshot field existed (and legacy/manual
    ``Tax Adjustment / Reference`` rows) have no such binding and must keep the original
    settlement-adjustment treatment.  A present value - including an explicit ``0`` - marks a
    certificate produced by the versioned D-03-aware engine.
    """
    if cert_doc is None:
        return None
    try:
        raw = cert_doc.get("negative_supply_carry_amount_snapshot")
    except Exception:
        return None
    if raw in (None, ""):
        return None
    return to_decimal(raw)


def compute_ipc_invoice_bridge_totals(
    financial_summary_rows,
    *,
    precision: int = 2,
    rounding_mode: str = "ROUND_HALF_UP",
    d03_invoice_base_amount=None,
) -> dict:
    """Derive exact Option-1 gross tax invoice and settlement-deduction totals (DEC-03 / FD-07).

    ``d03_invoice_base_amount`` is the explicit, snapshot-bound pre-VAT D-03 carry that already
    belongs to the invoice base.  When ``None`` the historical/manual interpretation is used:
    the whole ``Tax Adjustment / Reference`` bucket is a settlement adjustment and is *not*
    part of the invoice base.  This keeps legacy snapshots byte-for-byte identical and avoids
    double counting.  New certificates pass the applied carry snapshot so that only that typed
    amount participates in the base.
    """
    by_comp: dict[str, Decimal] = {}
    for row in financial_summary_rows or ():
        comp = (
            row.get("component_type") if hasattr(row, "get") else getattr(row, "component_type", "")
        ) or ""
        comp = str(comp).strip()
        if not comp:
            continue
        raw_amt = row.get("approved_amount") if hasattr(row, "get") else getattr(row, "approved_amount", ZERO)
        by_comp[comp] = round_currency(
            by_comp.get(comp, ZERO) + to_decimal(raw_amt, label=f"{comp} approved_amount"),
            precision=precision,
            rounding_mode=rounding_mode,
        )

    period_work_original = by_comp.get("Gross Certified Work (Original)", ZERO)
    period_work_variations = by_comp.get("Gross Certified Work (Variations)", ZERO)
    gross_certified_work = round_currency(
        period_work_original + period_work_variations,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    stockpiled_materials_net = by_comp.get("Stockpiled Materials (Net)", ZERO)
    materials_price_differences = by_comp.get("Materials Price Differences", ZERO)
    commercial_adj = by_comp.get("Commercial Adjustment", ZERO)
    positive_commercial_adj = commercial_adj if commercial_adj > ZERO else ZERO
    negative_commercial_adj = commercial_adj if commercial_adj < ZERO else ZERO
    tax_adj = by_comp.get(D03_CARRY_COMPONENT, ZERO)
    if d03_invoice_base_amount is None:
        # Historical/manual interpretation: the whole bucket is a settlement adjustment.
        invoice_base_tax_adj = ZERO
    else:
        invoice_base_tax_adj = round_currency(
            to_decimal(d03_invoice_base_amount, label="D-03 invoice base amount"),
            precision=precision,
            rounding_mode=rounding_mode,
        )
    settlement_tax_adj = round_currency(
        tax_adj - invoice_base_tax_adj,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    # FD-11 Decision 1: positive Commercial Adjustment enters the taxable invoice base so
    # VAT/WHT and Sales Invoice grand total stay reconciled and settlement is always closable;
    # negative Commercial Adjustment remains a settlement deduction.
    expected_invoice_net_before_vat = round_currency(
        gross_certified_work
        + stockpiled_materials_net
        + materials_price_differences
        + positive_commercial_adj
        + invoice_base_tax_adj,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    vat_added = by_comp.get("VAT Added", ZERO)
    expected_invoice_grand_total = round_currency(
        expected_invoice_net_before_vat + vat_added,
        precision=precision,
        rounding_mode=rounding_mode,
    )

    vat_withheld = by_comp.get("VAT Withheld", ZERO)
    tax_withholding = by_comp.get("Tax Withholding", ZERO)
    advance_recovery = by_comp.get("Advance Recovery", ZERO)
    initial_retention = by_comp.get("Initial Retention", ZERO)
    final_retention = by_comp.get("Final Retention", ZERO)
    insurance_ded = by_comp.get("Insurance / Social Insurance", ZERO)
    penalty_ded = by_comp.get("Penalty / Liquidated Damages", ZERO)
    other_add_ded = by_comp.get("Other Deductions / Additions", ZERO)

    other_deductions_net = round_currency(
        (insurance_ded + penalty_ded) - (negative_commercial_adj + other_add_ded + settlement_tax_adj),
        precision=precision,
        rounding_mode=rounding_mode,
    )
    total_settlement_deductions = round_currency(
        vat_withheld
        + tax_withholding
        + advance_recovery
        + initial_retention
        + final_retention
        + other_deductions_net,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    computed_net_payable = round_currency(
        expected_invoice_grand_total - total_settlement_deductions,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    declared_net = by_comp.get("Approved Net Payable")
    approved_net_payable = declared_net if declared_net is not None else computed_net_payable
    if declared_net is not None and declared_net != computed_net_payable:
        raise ValueError(
            f"Declared Approved Net Payable ({dec_str(declared_net)}) diverges from "
            f"bridge net ({dec_str(computed_net_payable)})."
        )

    # FD-12: positive certified work/gross due netting to 0.00 cash still requires a VAT-bearing invoice.
    requires_sales_invoice = bool(expected_invoice_grand_total != ZERO or approved_net_payable != ZERO)

    return {
        "period_work_original": period_work_original,
        "period_work_variations": period_work_variations,
        "gross_certified_work": gross_certified_work,
        "stockpiled_materials_net": stockpiled_materials_net,
        "materials_price_differences": materials_price_differences,
        "commercial_adjustment": commercial_adj,
        "positive_commercial_adjustment": positive_commercial_adj,
        "negative_commercial_adjustment": negative_commercial_adj,
        "tax_adjustment": tax_adj,
        "d03_invoice_base_amount": invoice_base_tax_adj,
        "settlement_tax_adjustment": settlement_tax_adj,
        "expected_invoice_net_before_vat": expected_invoice_net_before_vat,
        "vat_added": vat_added,
        "expected_invoice_grand_total": expected_invoice_grand_total,
        "vat_withheld": vat_withheld,
        "tax_withholding": tax_withholding,
        "advance_recovery": advance_recovery,
        "initial_retention": initial_retention,
        "final_retention": final_retention,
        "other_deductions_net": other_deductions_net,
        "total_settlement_deductions": total_settlement_deductions,
        "approved_net_payable": approved_net_payable,
        "requires_sales_invoice": requires_sales_invoice,
    }


def validate_sales_invoice_ipc_tieout(
    *,
    bridge_totals: dict,
    sales_invoice_grand_total,
    sales_invoice_net_total=None,
    sales_invoice_taxes_total=None,
    disable_rounded_total: int | bool = 1,
    prices_include_vat: bool = False,
    rounding_tolerance=ZERO,
    precision: int = 2,
    rounding_mode: str = "ROUND_HALF_UP",
) -> dict:
    """Validate manual ``Sales Invoice`` totals against approved IPC bridge under DEC-03 / FD-07."""
    tol = to_decimal(rounding_tolerance, label="Rounding tolerance")
    if tol < ZERO:
        raise IPCValidationError("negative_rounding_tolerance", "Rounding tolerance cannot be negative.")

    si_grand = round_currency(
        sales_invoice_grand_total,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    si_net = (
        round_currency(sales_invoice_net_total, precision=precision, rounding_mode=rounding_mode)
        if sales_invoice_net_total is not None
        else None
    )
    si_tax = (
        round_currency(sales_invoice_taxes_total, precision=precision, rounding_mode=rounding_mode)
        if sales_invoice_taxes_total is not None
        else None
    )

    exp_grand = to_decimal(bridge_totals.get("expected_invoice_grand_total"), label="Expected grand total")
    exp_net = to_decimal(
        bridge_totals.get("expected_invoice_net_before_vat"), label="Expected net before VAT"
    )
    exp_vat = to_decimal(bridge_totals.get("vat_added"), label="Expected VAT added")
    total_ded = to_decimal(
        bridge_totals.get("total_settlement_deductions"), label="Total settlement deductions"
    )
    exp_cash = to_decimal(bridge_totals.get("approved_net_payable"), label="Expected approved net payable")

    gross_variance = round_currency(si_grand - exp_grand, precision=precision, rounding_mode=rounding_mode)
    net_variance = (
        round_currency(si_net - exp_net, precision=precision, rounding_mode=rounding_mode)
        if si_net is not None
        else ZERO
    )
    vat_variance = (
        round_currency(si_tax - exp_vat, precision=precision, rounding_mode=rounding_mode)
        if si_tax is not None
        else ZERO
    )
    reconciled_cash_due = round_currency(
        si_grand - total_ded,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    cash_variance = round_currency(
        reconciled_cash_due - exp_cash,
        precision=precision,
        rounding_mode=rounding_mode,
    )

    reasons: list[str] = []
    reason_specs: list[dict] = []
    if not bool(disable_rounded_total):
        reasons.append(
            "IPC Sales Invoice must have disable_rounded_total = 1 so AR posts exact grand_total without rounding drift."
        )
        reason_specs.append({"code": "disable_rounded_total_required", "args": ()})
    if abs(gross_variance) > tol:
        reasons.append(
            f"Sales Invoice grand_total ({dec_str(si_grand)}) diverges from approved IPC Gross Due incl. VAT "
            f"({dec_str(exp_grand)}) by {dec_str(gross_variance)} (tolerance {dec_str(tol)})."
        )
        reason_specs.append(
            {
                "code": "grand_total_divergence",
                "args": (dec_str(si_grand), dec_str(exp_grand), dec_str(gross_variance), dec_str(tol)),
            }
        )
    if not prices_include_vat and si_net is not None and abs(net_variance) > tol:
        reasons.append(
            f"Sales Invoice net_total ({dec_str(si_net)}) diverges from ex-VAT certified work base "
            f"({dec_str(exp_net)}) by {dec_str(net_variance)} (tolerance {dec_str(tol)})."
        )
        reason_specs.append(
            {
                "code": "net_total_divergence",
                "args": (dec_str(si_net), dec_str(exp_net), dec_str(net_variance), dec_str(tol)),
            }
        )
    if not prices_include_vat and si_tax is not None and abs(vat_variance) > tol:
        reasons.append(
            f"Sales Invoice taxes total ({dec_str(si_tax)}) diverges from approved VAT Added "
            f"({dec_str(exp_vat)}) by {dec_str(vat_variance)} (tolerance {dec_str(tol)})."
        )
        reason_specs.append(
            {
                "code": "taxes_total_divergence",
                "args": (dec_str(si_tax), dec_str(exp_vat), dec_str(vat_variance), dec_str(tol)),
            }
        )
    if abs(cash_variance) > tol:
        reasons.append(
            f"Reconciled cash due ({dec_str(reconciled_cash_due)} = grand_total - settlement deductions {dec_str(total_ded)}) "
            f"diverges from Approved Net Payable ({dec_str(exp_cash)}) by {dec_str(cash_variance)}."
        )
        reason_specs.append(
            {
                "code": "cash_due_divergence",
                "args": (
                    dec_str(reconciled_cash_due),
                    dec_str(total_ded),
                    dec_str(exp_cash),
                    dec_str(cash_variance),
                ),
            }
        )

    return {
        "is_reconciled": len(reasons) == 0,
        "reasons": reasons,
        "reason_specs": reason_specs,
        "expected_invoice_grand_total": exp_grand,
        "expected_invoice_net_before_vat": exp_net,
        "expected_vat_added": exp_vat,
        "total_settlement_deductions": total_ded,
        "expected_approved_net_payable": exp_cash,
        "reconciled_cash_due": reconciled_cash_due,
        "gross_variance": gross_variance,
        "net_variance": net_variance,
        "vat_variance": vat_variance,
        "cash_variance": cash_variance,
    }


def _derive_adjusted_item_value(
    orig: dict,
    adj_qty: Decimal,
    prior_qty: Decimal,
    prior_val: Decimal,
    *,
    precision: int,
    rounding_mode: str,
) -> Decimal:
    """Derive adjusted item net value from adjusted quantity when Desk leaves adjusted_value blank."""
    if adj_qty == prior_qty:
        return prior_val

    rate_bands = orig.get("rate_bands")
    app_rate = to_decimal(orig.get("applicable_rate"), allow_none=True)
    factor = to_decimal(orig.get("factor"), allow_none=True) or ONE
    ret_pct = to_decimal(orig.get("progress_retention_pct"), allow_none=True) or ZERO
    ret_mult = ONE - (ret_pct / HUNDRED)

    if adj_qty >= ZERO and prior_qty > ZERO and (rate_bands or (app_rate is not None and app_rate > ZERO)):
        rate_val = app_rate if app_rate is not None else ZERO
        prior_band = value_quantity_from_bands(
            prior_qty,
            rate_bands=rate_bands,
            contract_unit_price=rate_val,
            factor=factor,
            precision=precision,
            rounding_mode=rounding_mode,
        )["gross_value"]
        prior_formula_net = round_currency(
            prior_band * ret_mult, precision=precision, rounding_mode=rounding_mode
        )
        if abs(prior_formula_net - prior_val) <= Decimal("0.01"):
            adj_band = value_quantity_from_bands(
                adj_qty,
                rate_bands=rate_bands,
                contract_unit_price=rate_val,
                factor=factor,
                precision=precision,
                rounding_mode=rounding_mode,
            )["gross_value"]
            return round_currency(adj_band * ret_mult, precision=precision, rounding_mode=rounding_mode)

    if prior_qty > ZERO:
        return round_currency(
            prior_val * (adj_qty / prior_qty), precision=precision, rounding_mode=rounding_mode
        )

    rate_val = app_rate if app_rate is not None else ZERO
    return round_currency(
        adj_qty * rate_val * factor * ret_mult, precision=precision, rounding_mode=rounding_mode
    )


def compute_ipc_adjustment_effects(
    *,
    adjustment_type: str,
    financial_effect: str,
    original_items_map: dict[str, dict],
    affected_items_input: list[dict] | None,
    prior_approved_gross,
    prior_approved_net_payable,
    adjusted_net_payable=None,
    advance_recovery_delta=ZERO,
    initial_retention_delta=ZERO,
    final_retention_delta=ZERO,
    original_invoicing_status: str = "Pending Invoice",
    original_is_opening_baseline: bool = False,
    precision: int = 2,
    rounding_mode: str = "ROUND_HALF_UP",
) -> dict:
    """Validate and compute exact Decimal deltas for IPC Adjustment / Correction (Section 11 & D12)."""
    adj_type = (adjustment_type or "").strip()
    if adj_type not in VALID_ADJUSTMENT_TYPES:
        raise IPCValidationError(
            "unsupported_adjustment_type",
            f"Unsupported adjustment_type: {adjustment_type}",
            (adjustment_type,),
        )
    fin_effect = (financial_effect or "").strip()
    if fin_effect not in VALID_FINANCIAL_EFFECTS:
        raise IPCValidationError(
            "unsupported_financial_effect",
            f"Unsupported financial_effect: {financial_effect}",
            (financial_effect,),
        )
    if adj_type == "Full Certificate Supersession" and original_is_opening_baseline:
        raise IPCValidationError(
            "opening_baseline_supersession",
            "Opening baseline IPC-000 cannot undergo Full Certificate Supersession.",
        )

    prior_gross = round_currency(prior_approved_gross, precision=precision, rounding_mode=rounding_mode)
    prior_net = round_currency(prior_approved_net_payable, precision=precision, rounding_mode=rounding_mode)
    adv_delta = round_currency(advance_recovery_delta, precision=precision, rounding_mode=rounding_mode)
    init_ret_delta = round_currency(initial_retention_delta, precision=precision, rounding_mode=rounding_mode)
    final_ret_delta = round_currency(final_retention_delta, precision=precision, rounding_mode=rounding_mode)

    seen_items: set[str] = set()
    normalized_rows: list[dict] = []
    gross_variance = ZERO

    for row in affected_items_input or ():
        item_id = (row.get("boq_item") or "").strip()
        if not item_id:
            raise IPCValidationError(
                "missing_boq_item",
                "Each affected adjustment row must specify boq_item.",
            )
        if item_id in seen_items:
            raise IPCValidationError(
                "duplicate_boq_item",
                f"Duplicate BOQ Item '{item_id}' in IPC Adjustment.",
                (item_id,),
            )
        if item_id not in original_items_map:
            raise IPCValidationError(
                "boq_item_not_on_target",
                f"BOQ Item '{item_id}' is not present on the target certificate.",
                (item_id,),
            )
        seen_items.add(item_id)

        orig = original_items_map[item_id]
        prior_qty = to_decimal(orig.get("qty"), label=f"{item_id} prior_approved_qty")
        prior_val = round_currency(orig.get("value"), precision=precision, rounding_mode=rounding_mode)

        raw_adj_qty = row.get("adjusted_qty")
        adj_qty = (
            to_decimal(raw_adj_qty, label=f"{item_id} adjusted_qty")
            if raw_adj_qty is not None and raw_adj_qty != ""
            else prior_qty
        )
        raw_adj_val = row.get("adjusted_value")
        adj_val = (
            round_currency(raw_adj_val, precision=precision, rounding_mode=rounding_mode)
            if raw_adj_val is not None and raw_adj_val != ""
            else _derive_adjusted_item_value(
                orig,
                adj_qty,
                prior_qty,
                prior_val,
                precision=precision,
                rounding_mode=rounding_mode,
            )
        )
        delta_qty = adj_qty - prior_qty
        var_val = round_currency(adj_val - prior_val, precision=precision, rounding_mode=rounding_mode)
        neg_cls = (row.get("negative_classification") or "None").strip() or "None"
        item_reason = (row.get("item_reason") or "").strip()

        if adj_type == "Item Reversal":
            if adj_qty < ZERO:
                raise IPCValidationError(
                    "negative_adjusted_qty",
                    f"Item '{item_id}' adjusted_qty cannot be negative ({dec_str(adj_qty)}).",
                    (item_id, dec_str(adj_qty)),
                )
            if delta_qty > ZERO or var_val > ZERO:
                raise IPCValidationError(
                    "reversal_cannot_increase",
                    f"Item Reversal for '{item_id}' cannot increase quantity or value.",
                    (item_id,),
                )

        if delta_qty < ZERO or var_val < ZERO or adj_type == "Item Reversal":
            if neg_cls not in VALID_D12_NEGATIVE_CLASSIFICATIONS:
                raise IPCValidationError(
                    "missing_negative_classification",
                    f"Item '{item_id}' has negative adjustment movement; D12 negative_classification is required.",
                    (item_id,),
                )
            if not item_reason:
                raise IPCValidationError(
                    "missing_item_reason",
                    f"Item '{item_id}' has negative adjustment movement; item_reason is required.",
                    (item_id,),
                )

        gross_variance = round_currency(
            gross_variance + var_val, precision=precision, rounding_mode=rounding_mode
        )
        normalized_rows.append(
            {
                "boq_item": item_id,
                "boq_header": orig.get("boq_header") or "",
                "prior_approved_qty": prior_qty,
                "adjusted_qty": adj_qty,
                "delta_qty": delta_qty,
                "prior_approved_value": prior_val,
                "adjusted_value": adj_val,
                "variance_value": var_val,
                "negative_classification": neg_cls,
                "item_reason": item_reason,
            }
        )

    if adj_type in ("Item Qty/Value Correction", "Item Reversal") and not normalized_rows:
        raise IPCValidationError(
            "missing_affected_items",
            f"{adj_type} requires at least one affected BOQ Item.",
            (adj_type,),
        )

    if adj_type == "Full Certificate Supersession":
        adjusted_gross = prior_gross
        gross_variance = ZERO
        adj_net = prior_net
        variance = ZERO
        adj_net_is_manual = False
    else:
        adjusted_gross = round_currency(
            prior_gross + gross_variance, precision=precision, rounding_mode=rounding_mode
        )
        if adjusted_net_payable is not None and adjusted_net_payable != "":
            adj_net = round_currency(adjusted_net_payable, precision=precision, rounding_mode=rounding_mode)
            adj_net_is_manual = True
        else:
            adj_net = round_currency(
                prior_net + gross_variance - adv_delta - init_ret_delta - final_ret_delta,
                precision=precision,
                rounding_mode=rounding_mode,
            )
            adj_net_is_manual = False
        variance = round_currency(adj_net - prior_net, precision=precision, rounding_mode=rounding_mode)

    requires_finance_verification = bool(
        variance != ZERO
        or adv_delta != ZERO
        or init_ret_delta != ZERO
        or final_ret_delta != ZERO
        or original_invoicing_status
        in ("Draft Invoice Linked", "Invoiced", "Invoice Cancelled — Re-issue Required")
        or original_is_opening_baseline
        or adj_type == "Full Certificate Supersession"
    )

    prior_snapshot = {
        "gross_certified": dec_str(prior_gross),
        "approved_net_payable": dec_str(prior_net),
        "items": {
            r["boq_item"]: {
                "qty": dec_str(r["prior_approved_qty"]),
                "value": dec_str(r["prior_approved_value"]),
            }
            for r in normalized_rows
        },
    }
    adjusted_snapshot = {
        "gross_certified": dec_str(adjusted_gross),
        "approved_net_payable": dec_str(adj_net),
        "adjusted_net_payable_is_manual": adj_net_is_manual,
        "advance_recovery_delta": dec_str(adv_delta),
        "initial_retention_delta": dec_str(init_ret_delta),
        "final_retention_delta": dec_str(final_ret_delta),
        "items": {
            r["boq_item"]: {
                "qty": dec_str(r["adjusted_qty"]),
                "value": dec_str(r["adjusted_value"]),
                "delta_qty": dec_str(r["delta_qty"]),
                "variance_value": dec_str(r["variance_value"]),
            }
            for r in normalized_rows
        },
    }

    return {
        "adjustment_type": adj_type,
        "financial_effect": fin_effect,
        "rows": normalized_rows,
        "prior_approved_gross": prior_gross,
        "adjusted_gross": adjusted_gross,
        "gross_variance": gross_variance,
        "prior_approved_net_payable": prior_net,
        "adjusted_net_payable": adj_net,
        "adjusted_net_payable_is_manual": adj_net_is_manual,
        "variance": variance,
        "advance_recovery_delta": adv_delta,
        "initial_retention_delta": init_ret_delta,
        "final_retention_delta": final_ret_delta,
        "requires_finance_verification": requires_finance_verification,
        "prior_approved_values": prior_snapshot,
        "adjusted_values": adjusted_snapshot,
    }


def apply_approved_adjustments_to_prior_state(
    *,
    prior_items_map: dict[str, dict],
    prior_cumulative_net_certified_work,
    prior_cumulative_net_payable,
    approved_adjustments: list[dict] | None,
    precision: int = 2,
    rounding_mode: str = "ROUND_HALF_UP",
) -> dict:
    """Apply approved non-supersession adjustments to carry forward latest effective commercial balances."""
    effective_items: dict[str, dict] = {
        item_id: {
            "qty": to_decimal(vals.get("qty"), label=f"{item_id} prior qty"),
            "value": round_currency(vals.get("value"), precision=precision, rounding_mode=rounding_mode),
        }
        for item_id, vals in (prior_items_map or {}).items()
    }
    cum_net_work = round_currency(
        prior_cumulative_net_certified_work, precision=precision, rounding_mode=rounding_mode
    )
    cum_net_pay = round_currency(
        prior_cumulative_net_payable, precision=precision, rounding_mode=rounding_mode
    )
    applied_names: list[str] = []

    for adj in approved_adjustments or ():
        if (adj.get("adjustment_type") or "") == "Full Certificate Supersession":
            continue
        adj_name = adj.get("name") or ""
        if adj_name:
            applied_names.append(adj_name)
        item_gross_delta = ZERO
        for row in adj.get("affected_boq_items") or ():
            item_id = (row.get("boq_item") or "").strip()
            if not item_id:
                continue
            d_qty = to_decimal(row.get("delta_qty"), label=f"{item_id} delta_qty")
            d_val = round_currency(
                row.get("variance_value"), precision=precision, rounding_mode=rounding_mode
            )
            if item_id in effective_items:
                effective_items[item_id]["qty"] = effective_items[item_id]["qty"] + d_qty
                effective_items[item_id]["value"] = round_currency(
                    effective_items[item_id]["value"] + d_val,
                    precision=precision,
                    rounding_mode=rounding_mode,
                )
            else:
                effective_items[item_id] = {
                    "qty": d_qty,
                    "value": d_val,
                }
            item_gross_delta = round_currency(
                item_gross_delta + d_val, precision=precision, rounding_mode=rounding_mode
            )

        gross_var = (
            round_currency(adj.get("gross_variance"), precision=precision, rounding_mode=rounding_mode)
            if adj.get("gross_variance") is not None
            else item_gross_delta
        )
        net_var = round_currency(adj.get("variance"), precision=precision, rounding_mode=rounding_mode)
        cum_net_work = round_currency(
            cum_net_work + gross_var, precision=precision, rounding_mode=rounding_mode
        )
        cum_net_pay = round_currency(cum_net_pay + net_var, precision=precision, rounding_mode=rounding_mode)

    return {
        "items": effective_items,
        "cumulative_net_certified_work": cum_net_work,
        "cumulative_current_net_payable": cum_net_pay,
        "applied_adjustment_names": applied_names,
    }
