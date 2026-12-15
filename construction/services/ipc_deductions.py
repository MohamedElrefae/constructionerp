"""Pure-Python Decimal Deduction Schedule Engine (Slice 3B).

Zero Frappe/ERPNext imports and zero binary floating-point arithmetic.  The module is
loaded directly by the offline suite through ``importlib.util.spec_from_file_location``
and reused by the Frappe services/controllers so the same Decimal rules run on every
route (standalone IPC, consolidated contract certificate, Workbench and approval).

Design contract (``docs/ai/work-items/construction-erp/planning/
deductions-financial-relationships-plan.md`` §§3-4, D-02/D-03):

* Each contract owns an ordered, effective-dated ``Contract Deduction Rule`` schedule.
* A rule evaluates either ``Cumulative-to-Date Delta`` (cumulative total minus the
  prior approved cumulative) or ``Period Movement`` (current period only).
* Triggers are ``Every IPC``, ``Periodic / Scheduled``, ``Threshold / Progress Window``
  or ``Manual / Event-Driven``.  A skipped period carries the prior cumulative with a
  zero movement; a repeated retry must reuse the same occurrence identity.
* Caps are applied after rounding.  A blank cap is unbounded; an explicit zero cap is
  zero.
* The taxable base is written once by ``affects_taxable_base`` rules (stockpiles and
  price differences) and consumed once by the VAT statutory rows.
* A signed negative stockpile is accepted.  If the whole supply base is negative the
  signed base is preserved and routed to ``Pending Reconciliation`` with a once-only
  linked carry-forward for the next certificate.
* No component is ever supplied twice.  The 17 canonical summary rows stay the single
  bridge contract used by the invoice engine.
"""

from __future__ import annotations

import json
from decimal import Decimal

from construction.services.ipc_engine import (
    FINANCIAL_COMPONENT_DIRECTIONS,
    FINANCIAL_COMPONENT_SPECS,
    HUNDRED,
    SYSTEM_COMPUTED_SUMMARY_COMPONENTS,
    ZERO,
    IPCValidationError,
    compute_canonical_sha256,
    compute_period_movement,
    dec_str,
    round_currency,
    to_decimal,
)

DEDUCTION_RULE_VERSION = "ipc-deduction-schedule/v1"
# The schedule fingerprint is versioned.  ``v1`` is the historical payload that predates the
# principal recovery limit; applied schedules and certificates keep verifying under it.  ``v2``
# additionally binds the resolved principal limit so a later change to that input invalidates a
# new pending schedule/cutover/exception instead of silently altering recovery.
LEGACY_RULE_SCHEDULE_HASH_VERSION = "ipc-rule-schedule-hash/v1"
RULE_SCHEDULE_HASH_VERSION = "ipc-rule-schedule-hash/v2"

VALID_CALCULATION_METHODS = frozenset({"Cumulative-to-Date Delta", "Period Movement"})
VALID_TRIGGER_CADENCES = frozenset(
    {
        "Every IPC (Automated)",
        "Periodic / Scheduled",
        "Threshold / Progress Window",
        "Manual / Event-Driven",
    }
)
VALID_FORMULA_MODES = frozenset(
    {
        "Percentage of Base",
        "Tiered / Slab %",
        "Fixed Amount Per Trigger",
        "Manual Verified",
    }
)
VALID_BASE_REFERENCES = frozenset(
    {
        "Cumulative Certified Work (Total)",
        "Cumulative Taxable Gross Base",
        "Cumulative Post-Advance Work",
        "Period Certified Work (Total)",
        "Period Taxable Gross Base",
        "Period VAT Added",
        "Referenced Rule Output",
    }
)
VALID_OVERRIDE_POLICIES = frozenset({"Policy Assisted", "Policy Enforced"})
VALID_DEDUCTION_CALCULATION_MODES = frozenset(
    {"Manual Verified Summary", "Policy Assisted", "Policy Enforced"}
)
VALID_ACCOUNTING_CLASSES = frozenset(
    {
        "Refundable / Releasable Held Fund",
        "Advance Amortization",
        "Tax / Authority Remittance Clearing",
        "Non-Refundable Backcharge / Expense",
        "Contractual Addition",
    }
)
TAXABLE_BASE_COMPONENTS = frozenset(
    {"Stockpiled Materials (Net)", "Materials Price Differences", "Commercial Adjustment"}
)
TAX_STATUTORY_COMPONENTS = frozenset({"VAT Added", "VAT Withheld", "Tax Withholding"})
NON_NEGATIVE_DEDUCTION_COMPONENTS = frozenset(
    comp for comp, direction in FINANCIAL_COMPONENT_SPECS if direction == "Deduction"
)

# Currency/Percent columns persist a blank as numeric zero, so presence must be carried by a
# non-numeric companion flag.  A blank cap/limit is unbounded; a flagged zero is an exact zero.
OPTIONAL_RULE_NUMERIC_FIELDS = (
    ("cap_amount", "cap_amount_specified"),
    ("cap_pct_of_contract", "cap_pct_of_contract_specified"),
    ("principal_limit", "principal_limit_specified"),
)


def _blank_optional_numeric(value) -> bool:
    return value is None or value == "" or (isinstance(value, str) and not value.strip())


def optional_numeric_specified(rule, field: str) -> bool:
    """Whether an optional cap/limit is present.

    Legacy rows predate the companion flag: a non-zero value is still treated as specified,
    while a numeric zero without the flag stays ambiguous and therefore absent.
    """
    if cint_like(rule.get(f"{field}_specified")):
        return True
    value = rule.get(field)
    if isinstance(value, str):
        return bool(value.strip())
    if _blank_optional_numeric(value):
        return False
    return to_decimal(value) != ZERO


def resolve_optional_numeric(rule, field: str, *, label: str = ""):
    """Return the Decimal value when present, else ``None``.

    A companion flag with no value is invalid rather than silently zero: the persisted Desk
    representation must always distinguish "no cap" from "zero cap".
    """
    if not optional_numeric_specified(rule, field):
        return None
    value = rule.get(field)
    if _blank_optional_numeric(value):
        rule_code = str(rule.get("rule_code") or "").strip()
        raise IPCValidationError(
            "deduction_specified_value_required",
            f"Rule '{rule_code}': {label or field} is marked as specified but has no value.",
            (rule_code,),
        )
    return to_decimal(value, label=label or field.replace("_", " "))


def _parse_slabs(raw):
    """Return validated slab bands as a list of ``(from_pct, to_pct, rate_pct)``.

    Only progressive *progress percentage* bands are supported.  The bands must start at 0,
    be strictly increasing and non-overlapping.  An open upper band (``to`` blank/100) is
    allowed for the final band only.
    """
    if raw in (None, ""):
        return []
    data = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise IPCValidationError("deduction_invalid_slabs", "Slab JSON must be valid JSON.", ()) from exc
    if not isinstance(data, list):
        raise IPCValidationError("deduction_invalid_slabs", "Slab definition must be a list of bands.", ())
    bands = []
    previous_to = ZERO
    for idx, band in enumerate(data):
        if not isinstance(band, dict):
            raise IPCValidationError("deduction_invalid_slabs", f"Slab band {idx + 1} must be an object.", ())
        frm = to_decimal(band.get("from_pct", band.get("from")), label=f"Slab {idx + 1} from")
        to = to_decimal(band.get("to_pct", band.get("to")), label=f"Slab {idx + 1} to", allow_none=True)
        rate = to_decimal(band.get("rate_pct", band.get("rate")), label=f"Slab {idx + 1} rate")
        if frm < ZERO or (to is not None and to <= frm):
            raise IPCValidationError(
                "deduction_invalid_slabs",
                f"Slab band {idx + 1} must have from >= 0 and to > from.",
                (),
            )
        if frm != previous_to:
            raise IPCValidationError(
                "deduction_invalid_slabs",
                f"Slab band {idx + 1} must start where the previous band ends ({dec_str(previous_to)}).",
                (dec_str(previous_to),),
            )
        if rate < ZERO:
            raise IPCValidationError(
                "deduction_invalid_slabs", f"Slab band {idx + 1} rate cannot be negative.", ()
            )
        previous_to = to if to is not None else HUNDRED
        bands.append((frm, to, rate))
    return bands


def _slab_amount(base_amount, progress_pct, contract_value, bands, *, precision, rounding_mode):
    """Progressive slab deduction on a progress-percentage band schedule."""
    if not bands or contract_value <= ZERO:
        return round_currency(ZERO, precision=precision, rounding_mode=rounding_mode)
    amount = ZERO
    for frm, to, rate in bands:
        upper = progress_pct if to is None else min(progress_pct, to)
        if upper <= frm:
            continue
        band_width_pct = upper - frm
        band_value = contract_value * (band_width_pct / HUNDRED)
        amount += band_value * (rate / HUNDRED)
    return round_currency(amount, precision=precision, rounding_mode=rounding_mode)


def _normalize_rule(rule, *, index: int):
    rule = rule.as_dict() if callable(getattr(rule, "as_dict", None)) else dict(rule or {})
    rule_code = str(rule.get("rule_code") or "").strip()
    if not rule_code:
        raise IPCValidationError(
            "deduction_rule_code_required", f"Deduction rule {index + 1} requires rule_code.", ()
        )
    method = str(rule.get("calculation_method") or "Cumulative-to-Date Delta").strip()
    if method not in VALID_CALCULATION_METHODS:
        raise IPCValidationError(
            "deduction_invalid_method",
            f"Rule '{rule_code}': unsupported calculation method '{method}'.",
            (rule_code, method),
        )
    cadence = str(rule.get("trigger_cadence") or "Every IPC (Automated)").strip()
    if cadence not in VALID_TRIGGER_CADENCES:
        raise IPCValidationError(
            "deduction_invalid_cadence",
            f"Rule '{rule_code}': unsupported trigger cadence '{cadence}'.",
            (rule_code, cadence),
        )
    formula = str(rule.get("formula_mode") or "Manual Verified").strip()
    if formula not in VALID_FORMULA_MODES:
        raise IPCValidationError(
            "deduction_invalid_formula",
            f"Rule '{rule_code}': unsupported formula mode '{formula}'.",
            (rule_code, formula),
        )
    base_ref = str(rule.get("base_reference") or "").strip()
    if formula in ("Percentage of Base", "Tiered / Slab %") and base_ref not in VALID_BASE_REFERENCES:
        raise IPCValidationError(
            "deduction_invalid_base",
            f"Rule '{rule_code}': unsupported base reference '{base_ref}'.",
            (rule_code, base_ref),
        )
    policy = str(rule.get("override_policy") or "Policy Assisted").strip()
    if policy not in VALID_OVERRIDE_POLICIES:
        raise IPCValidationError(
            "deduction_invalid_override_policy",
            f"Rule '{rule_code}': unsupported override policy '{policy}'.",
            (rule_code, policy),
        )
    bucket = str(rule.get("summary_bucket") or "").strip()
    if bucket not in FINANCIAL_COMPONENT_DIRECTIONS:
        raise IPCValidationError(
            "deduction_invalid_bucket",
            f"Rule '{rule_code}': '{bucket}' is not a canonical summary component.",
            (rule_code, bucket),
        )
    if bucket in SYSTEM_COMPUTED_SUMMARY_COMPONENTS or bucket == "Approved Net Payable":
        raise IPCValidationError(
            "deduction_reserved_bucket",
            f"Rule '{rule_code}': '{bucket}' is written by the engine and cannot be a deduction rule bucket.",
            (rule_code, bucket),
        )
    if bucket in TAX_STATUTORY_COMPONENTS:
        raise IPCValidationError(
            "deduction_statutory_bucket",
            f"Rule '{rule_code}': '{bucket}' is owned by the Finance tax inputs and cannot be a rule bucket.",
            (rule_code, bucket),
        )
    if cint_like(rule.get("affects_taxable_base")) and bucket not in TAXABLE_BASE_COMPONENTS:
        raise IPCValidationError(
            "deduction_taxable_base_bucket",
            f"Rule '{rule_code}': only stockpiles and price differences may affect the taxable base.",
            (rule_code,),
        )
    normalized = {
        "rule_code": rule_code,
        "sequence": _int_or(rule.get("sequence"), 0),
        "deduction_type": str(rule.get("deduction_type") or "").strip(),
        "summary_bucket": bucket,
        "calculation_method": method,
        "trigger_cadence": cadence,
        "formula_mode": formula,
        "base_reference": base_ref,
        "rate_pct": to_decimal(rule.get("rate_pct"), label=f"{rule_code} rate %", allow_none=True),
        "fixed_amount": to_decimal(
            rule.get("fixed_amount"), label=f"{rule_code} fixed amount", allow_none=True
        ),
        "slabs": _parse_slabs(rule.get("slabs_json") or rule.get("slabs")),
        "cap_amount": resolve_optional_numeric(rule, "cap_amount", label=f"{rule_code} cap amount"),
        "cap_pct_of_contract": resolve_optional_numeric(
            rule, "cap_pct_of_contract", label=f"{rule_code} cap % of contract"
        ),
        "effective_from": str(rule.get("effective_from") or "").strip(),
        "effective_to": str(rule.get("effective_to") or "").strip(),
        "interval_ipcs": _int_or(rule.get("interval_ipcs"), 0),
        "interval_months": _parse_months(rule.get("interval_months")),
        "threshold_start_pct": to_decimal(
            rule.get("threshold_start_pct"),
            label=f"{rule_code} threshold start",
            allow_none=True,
        ),
        "threshold_stop_pct": to_decimal(
            rule.get("threshold_stop_pct"),
            label=f"{rule_code} threshold stop",
            allow_none=True,
        ),
        "threshold_apply_mode": str(rule.get("threshold_apply_mode") or "Excess Above Threshold").strip(),
        "affects_taxable_base": 1 if cint_like(rule.get("affects_taxable_base")) else 0,
        "depends_on_rule_code": str(rule.get("depends_on_rule_code") or "").strip(),
        "override_policy": policy,
        "gl_account_override": str(rule.get("gl_account_override") or "").strip(),
        "release_rule_summary": str(rule.get("release_rule_summary") or "").strip(),
        "opening_cum_amount": to_decimal(
            rule.get("opening_cum_amount"), label=f"{rule_code} opening", allow_none=True
        ),
        "principal_limit": resolve_optional_numeric(
            rule, "principal_limit", label=f"{rule_code} principal limit"
        ),
        "currency": str(rule.get("currency") or "").strip(),
    }
    # Carry presence forward so re-hashing or re-snapshotting a normalized schedule keeps an
    # exact zero distinct from an absent cap/limit.
    for field, _flag_field in OPTIONAL_RULE_NUMERIC_FIELDS:
        normalized[f"{field}_specified"] = 1 if normalized[field] is not None else 0
    if normalized["threshold_apply_mode"] not in (
        "Excess Above Threshold",
        "Whole Eligible Base",
    ):
        raise IPCValidationError(
            "deduction_invalid_threshold_mode",
            f"Rule '{rule_code}': unsupported threshold apply mode.",
            (rule_code,),
        )
    return normalized


def cint_like(value) -> int:
    if value in (None, "", False):
        return 0
    if isinstance(value, bool):
        return 1 if value else 0
    try:
        return int(Decimal(str(value)))
    except Exception:
        return 0


def reconcile_optional_numeric_flags(rule, previous=None, *, labels=None) -> dict:
    """Resolve Desk presence-flag edits for one rule row.

    Returns the field updates the caller should apply.  Ticking a flag with no value is
    rejected; unticking a previously ticked flag clears the stored numeric so the cap/limit
    becomes genuinely omitted; a first save of a positive legacy/programmatic value keeps its
    existing presence by setting the flag.
    """
    previous = previous or {}
    labels = labels or {}
    updates = {}
    for field, flag_field in OPTIONAL_RULE_NUMERIC_FIELDS:
        flag = cint_like(rule.get(flag_field))
        value = rule.get(field)
        if flag:
            if _blank_optional_numeric(value):
                rule_code = str(rule.get("rule_code") or "").strip()
                label = labels.get(field) or field
                raise IPCValidationError(
                    "deduction_specified_value_required",
                    f"Rule '{rule_code}': {label} is marked as specified but has no value.",
                    (rule_code, label),
                )
            continue
        if previous and cint_like(previous.get(flag_field)):
            # Explicit uncheck: clear the persisted value so it cannot be resurrected.
            updates[field] = 0
            continue
        if previous:
            # Already unflagged before this save; respect a cleared value.
            continue
        if optional_numeric_specified(rule, field):
            # First save of a deliberate positive legacy/programmatic value.
            updates[flag_field] = 1
    return updates


def _int_or(value, default: int) -> int:
    if value in (None, ""):
        return default
    try:
        return int(Decimal(str(value)))
    except Exception:
        return default


def _parse_months(raw):
    if raw in (None, ""):
        return ()
    if isinstance(raw, list | tuple):
        parts = list(raw)
    else:
        parts = [p for p in str(raw).replace(";", ",").split(",") if p.strip()]
    months = set()
    for part in parts:
        try:
            month = int(Decimal(str(part).strip()))
        except Exception:
            raise IPCValidationError("deduction_invalid_months", "Interval months must be 1-12.", ())
        if month < 1 or month > 12:
            raise IPCValidationError("deduction_invalid_months", "Interval months must be 1-12.", ())
        months.add(month)
    return tuple(sorted(months))


def validate_deduction_schedule(
    rules,
    *,
    contract_value=ZERO,
    currency: str = "",
    precision: int = 2,
    rounding_mode: str = "ROUND_HALF_UP",
) -> list[dict]:
    """Validate and normalize an ordered, effective-dated deduction schedule."""
    normalized = [_normalize_rule(rule, index=idx) for idx, rule in enumerate(rules or ())]
    if not normalized:
        raise IPCValidationError(
            "deduction_schedule_empty", "A deduction schedule must contain at least one rule.", ()
        )
    seen_codes = set()
    seen_sequences = set()
    for rule in normalized:
        code = rule["rule_code"]
        if code in seen_codes:
            raise IPCValidationError(
                "deduction_duplicate_rule_code",
                f"Duplicate deduction rule code '{code}'.",
                (code,),
            )
        seen_codes.add(code)
        if rule["sequence"] <= 0:
            raise IPCValidationError(
                "deduction_invalid_sequence",
                f"Rule '{code}' must define a positive integer sequence.",
                (code,),
            )
        if rule["sequence"] in seen_sequences:
            raise IPCValidationError(
                "deduction_duplicate_sequence",
                f"Duplicate deduction rule sequence {rule['sequence']}.",
                (str(rule["sequence"]),),
            )
        seen_sequences.add(rule["sequence"])
        if rule["currency"] and currency and rule["currency"] != currency:
            raise IPCValidationError(
                "deduction_currency_mismatch",
                f"Rule '{code}' currency '{rule['currency']}' does not match contract currency '{currency}'.",
                (code,),
            )
        if rule["effective_from"] and rule["effective_to"] and rule["effective_to"] < rule["effective_from"]:
            raise IPCValidationError(
                "deduction_invalid_effective_window",
                f"Rule '{code}' effective-to precedes effective-from.",
                (code,),
            )
        if rule["formula_mode"] == "Percentage of Base":
            if rule["rate_pct"] is None or rule["rate_pct"] < ZERO:
                raise IPCValidationError(
                    "deduction_rate_required",
                    f"Rule '{code}' requires a non-negative rate for Percentage of Base.",
                    (code,),
                )
        elif rule["formula_mode"] == "Tiered / Slab %":
            if not rule["slabs"]:
                raise IPCValidationError(
                    "deduction_slabs_required",
                    f"Rule '{code}' requires ordered slab bands.",
                    (code,),
                )
        elif rule["formula_mode"] == "Fixed Amount Per Trigger":
            if rule["fixed_amount"] is None:
                raise IPCValidationError(
                    "deduction_fixed_amount_required",
                    f"Rule '{code}' requires a fixed amount.",
                    (code,),
                )
        if rule["cap_amount"] is not None and rule["cap_amount"] < ZERO:
            raise IPCValidationError(
                "deduction_negative_cap", f"Rule '{code}' cap amount cannot be negative.", (code,)
            )
        if rule["cap_pct_of_contract"] is not None and (
            rule["cap_pct_of_contract"] < ZERO or rule["cap_pct_of_contract"] > HUNDRED
        ):
            raise IPCValidationError(
                "deduction_invalid_cap_pct",
                f"Rule '{code}' cap % of contract must be between 0 and 100.",
                (code,),
            )
        if rule["trigger_cadence"] == "Periodic / Scheduled":
            if rule["interval_ipcs"] < 0:
                raise IPCValidationError(
                    "deduction_invalid_interval", f"Rule '{code}' interval IPCs cannot be negative.", (code,)
                )
        if rule["trigger_cadence"] == "Threshold / Progress Window":
            start = rule["threshold_start_pct"] or ZERO
            stop = rule["threshold_stop_pct"]
            if start < ZERO or (stop is not None and stop <= start):
                raise IPCValidationError(
                    "deduction_invalid_threshold",
                    f"Rule '{code}' threshold window requires 0 <= start < stop.",
                    (code,),
                )
    # Dependency ordering: a referenced rule must exist and run earlier.
    seq_by_code = {r["rule_code"]: r["sequence"] for r in normalized}
    taxable_sequences = [r["sequence"] for r in normalized if r["affects_taxable_base"]]
    for rule in normalized:
        dep = rule["depends_on_rule_code"]
        if dep and dep not in seq_by_code:
            raise IPCValidationError(
                "deduction_missing_dependency",
                f"Rule '{rule['rule_code']}' depends on unknown rule '{dep}'.",
                (rule["rule_code"], dep),
            )
        if dep and seq_by_code[dep] >= rule["sequence"]:
            raise IPCValidationError(
                "deduction_dependency_order",
                f"Rule '{rule['rule_code']}' must run after its dependency '{dep}'.",
                (rule["rule_code"], dep),
            )
        if rule["base_reference"] in ("Cumulative Taxable Gross Base", "Period Taxable Gross Base"):
            violating = [s for s in taxable_sequences if s >= rule["sequence"]]
            if violating:
                raise IPCValidationError(
                    "deduction_taxable_base_order",
                    f"Rule '{rule['rule_code']}' consumes the taxable base before all taxable-base rules run.",
                    (rule["rule_code"],),
                )
    normalized.sort(key=lambda r: r["sequence"])
    return normalized


def _rule_schedule_hash_payload(rules, *, include_principal_limit: bool):
    payload = []
    for rule in rules or ():
        cap_amount = resolve_optional_numeric(rule, "cap_amount")
        cap_pct = resolve_optional_numeric(rule, "cap_pct_of_contract")
        row = {
            "rule_code": rule.get("rule_code"),
            "sequence": _int_or(rule.get("sequence"), 0),
            "deduction_type": rule.get("deduction_type") or "",
            "summary_bucket": rule.get("summary_bucket") or "",
            "calculation_method": rule.get("calculation_method") or "",
            "trigger_cadence": rule.get("trigger_cadence") or "",
            "formula_mode": rule.get("formula_mode") or "",
            "base_reference": rule.get("base_reference") or "",
            "rate_pct": dec_str(to_decimal(rule.get("rate_pct")))
            if rule.get("rate_pct") not in (None, "")
            else "",
            "fixed_amount": dec_str(to_decimal(rule.get("fixed_amount")))
            if rule.get("fixed_amount") not in (None, "")
            else "",
            "slabs_json": rule.get("slabs_json") or "",
            "cap_amount": dec_str(cap_amount) if cap_amount is not None else "",
            "cap_pct_of_contract": dec_str(cap_pct) if cap_pct is not None else "",
            "effective_from": str(rule.get("effective_from") or ""),
            "effective_to": str(rule.get("effective_to") or ""),
            "interval_ipcs": _int_or(rule.get("interval_ipcs"), 0),
            "interval_months": rule.get("interval_months") or "",
            "threshold_start_pct": dec_str(to_decimal(rule.get("threshold_start_pct")))
            if rule.get("threshold_start_pct") not in (None, "")
            else "",
            "threshold_stop_pct": dec_str(to_decimal(rule.get("threshold_stop_pct")))
            if rule.get("threshold_stop_pct") not in (None, "")
            else "",
            "affects_taxable_base": 1 if cint_like(rule.get("affects_taxable_base")) else 0,
            "override_policy": rule.get("override_policy") or "",
            "opening_cum_amount": dec_str(to_decimal(rule.get("opening_cum_amount")))
            if rule.get("opening_cum_amount") not in (None, "")
            else "",
        }
        if include_principal_limit:
            principal_limit = resolve_optional_numeric(rule, "principal_limit")
            # Only present principals extend the payload, so a schedule without a principal
            # keeps the exact legacy fingerprint instead of gaining an empty key.
            if principal_limit is not None:
                row["principal_limit"] = dec_str(principal_limit)
        payload.append(row)
    return payload


def compute_rule_schedule_sha256(rules) -> str:
    """Legacy ``v1`` hash of the frozen rule schedule.

    Kept byte-for-byte compatible so applied cutovers, profiles and approved certificates keep
    verifying under their original fingerprint.  New pending schedules use
    :func:`compute_rule_schedule_sha256_v2`.
    """
    return compute_canonical_sha256(_rule_schedule_hash_payload(rules, include_principal_limit=False))


def compute_rule_schedule_sha256_v2(rules) -> str:
    """Current ``v2`` hash: the legacy payload plus the resolved principal recovery limit."""
    return compute_canonical_sha256(_rule_schedule_hash_payload(rules, include_principal_limit=True))


def accepted_rule_schedule_sha256(rules) -> tuple[str, str]:
    """Return ``(current_v2, legacy_v1)`` fingerprints for a rule set."""
    return (
        compute_rule_schedule_sha256_v2(rules),
        compute_rule_schedule_sha256(rules),
    )


def rule_active_on(rule, date_str: str) -> bool:
    if not date_str:
        return True
    if rule.get("effective_from") and str(rule["effective_from"]) > date_str:
        return False
    if rule.get("effective_to") and str(rule["effective_to"]) < date_str:
        return False
    return True


def _triggered(
    rule,
    *,
    sequence_no: int,
    period_end: str,
    cum_work_total: Decimal,
    cum_work_prior: Decimal,
    contract_value: Decimal,
    manual_input: dict | None,
    occurrence_key: str,
    consumed_occurrences: set[str],
) -> dict:
    cadence = rule["trigger_cadence"]
    if not rule_active_on(rule, period_end):
        return {"triggered": False, "reason": "Outside effective window"}
    if cadence == "Every IPC (Automated)":
        return {"triggered": True, "reason": "Every IPC"}
    if cadence == "Periodic / Scheduled":
        if rule["interval_ipcs"] and sequence_no > 0 and sequence_no % rule["interval_ipcs"] != 0:
            return {"triggered": False, "reason": "Interval not reached"}
        if rule["interval_months"]:
            try:
                month = int(str(period_end)[5:7])
            except (TypeError, ValueError):
                month = 0
            if month not in rule["interval_months"]:
                return {"triggered": False, "reason": "Month not scheduled"}
        return {"triggered": True, "reason": "Scheduled occurrence"}
    if cadence == "Threshold / Progress Window":
        progress = (cum_work_total / contract_value) * HUNDRED if contract_value > ZERO else ZERO
        prior_progress = (cum_work_prior / contract_value) * HUNDRED if contract_value > ZERO else ZERO
        start = rule["threshold_start_pct"] or ZERO
        stop = rule["threshold_stop_pct"]
        if progress < start:
            return {"triggered": False, "reason": "Below start threshold", "progress": progress}
        if stop is not None and prior_progress >= stop:
            return {"triggered": False, "reason": "Threshold window already closed", "progress": progress}
        return {
            "triggered": True,
            "reason": "Threshold window",
            "progress": progress,
            "prior_progress": prior_progress,
        }
    # Manual / Event-Driven
    if manual_input and (
        manual_input.get("cum_amount") not in (None, "")
        or manual_input.get("period_amount") not in (None, "")
    ):
        if manual_input.get("occurrence_key") and manual_input["occurrence_key"] != occurrence_key:
            occurrence_key = str(manual_input["occurrence_key"])
        return {"triggered": True, "reason": "Manual event", "occurrence_key": occurrence_key}
    if occurrence_key in consumed_occurrences:
        return {
            "triggered": True,
            "reason": "Previously consumed occurrence (idempotent)",
            "idempotent": True,
        }
    return {"triggered": False, "reason": "No manual amount supplied"}


def _cap_for_rule(rule, contract_value: Decimal):
    caps = []
    if rule["cap_amount"] is not None:
        caps.append(rule["cap_amount"])
    if rule["cap_pct_of_contract"] is not None:
        caps.append(contract_value * (rule["cap_pct_of_contract"] / HUNDRED))
    if not caps:
        return None
    return min(caps)


def evaluate_deduction_schedule(
    *,
    rules,
    period_start: str,
    period_end: str,
    sequence_no: int,
    contract_value=ZERO,
    cum_work_total=ZERO,
    period_work_total=ZERO,
    prior_cum_work_total=ZERO,
    prior_rule_cum=None,
    opening_rule_cum=None,
    prior_taxable_base=ZERO,
    prices_include_vat: bool = False,
    vat_rate_pct=ZERO,
    vat_withholding_regime: str = "None",
    tax_withholding_pct=None,
    supply_carry_amount=ZERO,
    supply_carry_vat_rate_pct=None,
    supply_carry_prices_include_vat: bool = False,
    vat_segments=None,
    manual_inputs=None,
    consumed_occurrences=None,
    overrides=None,
    enforced_exceptions=None,
    precision: int = 2,
    rounding_mode: str = "ROUND_HALF_UP",
) -> dict:
    """Evaluate an ordered deduction schedule and return signed canonical rows.

    The caller owns gross certified work.  This function owns every other component,
    including the VAT statutory rows.  Amounts are exact ``Decimal`` with the contract
    rounding point applied once after each formula.
    """
    contract_value = to_decimal(contract_value, label="Contract value")
    cum_work = to_decimal(cum_work_total, label="Cumulative work")
    period_work = to_decimal(period_work_total, label="Period work")
    prior_cum_work = to_decimal(prior_cum_work_total, label="Prior cumulative work")
    prior_taxable = to_decimal(prior_taxable_base, label="Prior taxable base")
    prior_rule_cum = {str(k): to_decimal(v) for k, v in (prior_rule_cum or {}).items()}
    opening_rule_cum = {str(k): to_decimal(v) for k, v in (opening_rule_cum or {}).items()}
    manual_inputs = manual_inputs or {}
    overrides = overrides or {}
    consumed = {str(x) for x in (consumed_occurrences or set())}
    if isinstance(enforced_exceptions, list | tuple | set | frozenset):
        raise IPCValidationError(
            "deduction_exceptions_unverified",
            "Policy Enforced exceptions must be recorded Commercial + Finance attestations, "
            "not a caller-supplied list of rule codes.",
            (),
        )
    enforced_exceptions = dict(enforced_exceptions or {})
    normalized = validate_deduction_schedule(
        rules,
        contract_value=contract_value,
        precision=precision,
        rounding_mode=rounding_mode,
    )

    component_period: dict[str, Decimal] = {comp: ZERO for comp, _ in FINANCIAL_COMPONENT_SPECS}
    component_period_system: dict[str, Decimal] = {comp: ZERO for comp, _ in FINANCIAL_COMPONENT_SPECS}
    component_period_owner: dict[str, Decimal] = {comp: ZERO for comp, _ in FINANCIAL_COMPONENT_SPECS}
    component_period_approved: dict[str, Decimal] = {comp: ZERO for comp, _ in FINANCIAL_COMPONENT_SPECS}
    component_cum: dict[str, Decimal] = {comp: ZERO for comp, _ in FINANCIAL_COMPONENT_SPECS}
    lines: list[dict] = []
    rule_outputs: dict[str, dict] = {}
    cum_stockpile = ZERO
    cum_price_diff = ZERO
    cum_advance = ZERO
    negative_deduction_routes: list[dict] = []
    occurrences: list[dict] = []
    pending_carry: list[dict] = []

    # Seed cumulative taxable-base inputs from the ledger opening so a rule can read them
    # after the affects_taxable_base rules run in sequence order.
    for rule in normalized:
        if rule["summary_bucket"] == "Stockpiled Materials (Net)":
            cum_stockpile = prior_rule_cum.get(rule["rule_code"], rule["opening_cum_amount"] or ZERO)
        elif rule["summary_bucket"] == "Materials Price Differences":
            cum_price_diff = prior_rule_cum.get(rule["rule_code"], rule["opening_cum_amount"] or ZERO)
        elif rule["summary_bucket"] == "Advance Recovery":
            cum_advance = prior_rule_cum.get(rule["rule_code"], rule["opening_cum_amount"] or ZERO)

    def _taxable_cum() -> Decimal:
        return round_currency(
            cum_work + cum_stockpile + cum_price_diff, precision=precision, rounding_mode=rounding_mode
        )

    def _taxable_period() -> Decimal:
        return round_currency(
            _taxable_cum() - prior_taxable, precision=precision, rounding_mode=rounding_mode
        )

    def _resolve_base(rule, prior_cum: Decimal) -> tuple[Decimal, str]:
        ref = rule["base_reference"]
        if ref == "Cumulative Certified Work (Total)":
            return cum_work, "cum"
        if ref == "Cumulative Taxable Gross Base":
            return _taxable_cum(), "cum"
        if ref == "Cumulative Post-Advance Work":
            return round_currency(
                cum_work - cum_advance, precision=precision, rounding_mode=rounding_mode
            ), "cum"
        if ref == "Period Certified Work (Total)":
            return period_work, "period"
        if ref == "Period Taxable Gross Base":
            return _taxable_period(), "period"
        if ref == "Period VAT Added":
            return _compute_vat(period_vat_only=True), "period"
        if ref == "Referenced Rule Output":
            dep = rule["depends_on_rule_code"] or rule.get("referenced_rule_code")
            dep_out = rule_outputs.get(dep or "")
            if not dep_out:
                return ZERO, "period"
            if rule["calculation_method"] == "Cumulative-to-Date Delta":
                return to_decimal(dep_out.get("system_cum_amount", ZERO)), "cum"
            return to_decimal(dep_out.get("period_system_amount", ZERO)), "period"
        return ZERO, "cum"

    # VAT is derived once from the rolled-up taxable base.  ``_compute_vat`` closes over
    # the current running taxable cumulative so intra-schedule calls see the same base.
    def _compute_vat(*, period_vat_only: bool = False) -> Decimal:
        base = _taxable_period()
        return _vat_on_base(
            base,
            prices_include_vat,
            vat_rate_pct,
            vat_segments,
            period_start,
            period_end,
            precision,
            rounding_mode,
        )

    for rule in normalized:
        code = rule["rule_code"]
        manual = manual_inputs.get(code) or {}
        occurrence_key = str(manual.get("occurrence_key") or f"{code}:{period_end}")
        prior_cum = prior_rule_cum.get(code)
        if prior_cum is None:
            prior_cum = rule["opening_cum_amount"] or ZERO
        prior_cum = round_currency(prior_cum, precision=precision, rounding_mode=rounding_mode)

        trig = _triggered(
            rule,
            sequence_no=sequence_no,
            period_end=period_end,
            cum_work_total=cum_work,
            cum_work_prior=prior_cum_work,
            contract_value=contract_value,
            manual_input=manual,
            occurrence_key=occurrence_key,
            consumed_occurrences=consumed,
        )
        if not trig["triggered"]:
            # Skipped period: carry the prior cumulative with zero movement.
            lines.append(
                _line_payload(
                    rule,
                    prior_cum=prior_cum,
                    system_cum=prior_cum,
                    owner_cum=prior_cum,
                    approved_cum=prior_cum,
                    period_system=ZERO,
                    period_approved=ZERO,
                    base_amount=ZERO,
                    applied="",
                    triggered=0,
                    trigger_reason=trig["reason"],
                    occurrence_key=occurrence_key,
                    precision=precision,
                    rounding_mode=rounding_mode,
                )
            )
            rule_outputs[code] = {
                "system_cum_amount": prior_cum,
                "period_system_amount": ZERO,
                "period_approved_amount": ZERO,
                "triggered": False,
            }
            continue

        base_amount, base_kind = _resolve_base(rule, prior_cum)
        if rule["trigger_cadence"] == "Threshold / Progress Window":
            base_amount = _apply_threshold_base(
                rule,
                base_amount,
                base_kind,
                contract_value,
                cum_work,
                prior_cum_work,
                trig.get("prior_progress"),
                precision,
                rounding_mode,
            )

        formula = rule["formula_mode"]
        method = rule["calculation_method"]
        if method == "Cumulative-to-Date Delta":
            base_for_formula = base_amount
            if formula == "Percentage of Base":
                raw = base_for_formula * ((rule["rate_pct"] or ZERO) / HUNDRED)
            elif formula == "Tiered / Slab %":
                progress = (base_for_formula / contract_value) * HUNDRED if contract_value > ZERO else ZERO
                raw = _slab_amount(
                    base_for_formula,
                    progress,
                    contract_value,
                    rule["slabs"],
                    precision=precision,
                    rounding_mode=rounding_mode,
                )
            elif formula == "Fixed Amount Per Trigger":
                raw = rule["fixed_amount"] or ZERO
            else:  # Manual Verified
                if manual.get("cum_amount") not in (None, ""):
                    raw = to_decimal(manual.get("cum_amount"), label=f"{code} manual cumulative")
                elif manual.get("period_amount") not in (None, ""):
                    raw = prior_cum + to_decimal(manual.get("period_amount"), label=f"{code} manual period")
                else:
                    raw = prior_cum
            raw = round_currency(raw, precision=precision, rounding_mode=rounding_mode)
            # A fixed amount is an occurrence, not a cumulative balance.
            if formula == "Fixed Amount Per Trigger":
                system_cum = round_currency(prior_cum + raw, precision=precision, rounding_mode=rounding_mode)
            elif method == "Cumulative-to-Date Delta" and base_kind == "cum":
                system_cum = raw
            else:
                system_cum = round_currency(prior_cum + raw, precision=precision, rounding_mode=rounding_mode)
            cap = _cap_for_rule(rule, contract_value)
            if cap is not None:
                system_cum = min(system_cum, cap)
            if rule["principal_limit"] is not None:
                system_cum = min(system_cum, rule["principal_limit"])
            system_cum = round_currency(system_cum, precision=precision, rounding_mode=rounding_mode)
            period_system = compute_period_movement(
                system_cum, prior_cum, precision=precision, rounding_mode=rounding_mode
            )
        else:  # Period Movement
            if formula == "Percentage of Base":
                raw = base_amount * ((rule["rate_pct"] or ZERO) / HUNDRED)
            elif formula == "Tiered / Slab %":
                progress = (base_amount / contract_value) * HUNDRED if contract_value > ZERO else ZERO
                raw = _slab_amount(
                    base_amount,
                    progress,
                    contract_value,
                    rule["slabs"],
                    precision=precision,
                    rounding_mode=rounding_mode,
                )
            elif formula == "Fixed Amount Per Trigger":
                raw = rule["fixed_amount"] or ZERO
            else:
                raw = to_decimal(manual.get("period_amount", ZERO), label=f"{code} manual period")
            period_system = round_currency(raw, precision=precision, rounding_mode=rounding_mode)
            system_cum = round_currency(
                prior_cum + period_system, precision=precision, rounding_mode=rounding_mode
            )
            cap = _cap_for_rule(rule, contract_value)
            if cap is not None:
                system_cum = min(system_cum, cap)
                period_system = compute_period_movement(
                    system_cum, prior_cum, precision=precision, rounding_mode=rounding_mode
                )
            if rule["principal_limit"] is not None:
                system_cum = min(system_cum, rule["principal_limit"])
                period_system = compute_period_movement(
                    system_cum, prior_cum, precision=precision, rounding_mode=rounding_mode
                )

        # Idempotent occurrence handling for periodic/fixed/manual events.
        occurrence_state = "New"
        if (
            rule["trigger_cadence"] in ("Periodic / Scheduled", "Manual / Event-Driven")
            or formula == "Fixed Amount Per Trigger"
        ):
            if trig.get("idempotent") or occurrence_key in consumed:
                occurrence_state = "Reused"
                period_system = ZERO
                system_cum = prior_cum
            occurrences.append(
                {
                    "rule_code": code,
                    "occurrence_key": occurrence_key,
                    "period_end": period_end,
                    "state": occurrence_state,
                    "period_amount": dec_str(period_system),
                }
            )

        owner_cum, approved_cum, variance, variance_reason_code, variance_reason, supporting_evidence = (
            _apply_override(
                rule,
                prior_cum=prior_cum,
                system_cum=system_cum,
                override=overrides.get(code) or {},
                enforced_exceptions=enforced_exceptions,
                precision=precision,
                rounding_mode=rounding_mode,
            )
        )
        period_approved = compute_period_movement(
            approved_cum, prior_cum, precision=precision, rounding_mode=rounding_mode
        )
        if owner_cum != system_cum:
            owner_period = compute_period_movement(
                owner_cum, prior_cum, precision=precision, rounding_mode=rounding_mode
            )
        else:
            owner_period = period_system

        line = _line_payload(
            rule,
            prior_cum=prior_cum,
            system_cum=system_cum,
            owner_cum=owner_cum,
            approved_cum=approved_cum,
            period_system=period_system,
            period_approved=period_approved,
            base_amount=base_amount,
            applied=_applied_label(rule),
            triggered=1,
            trigger_reason=trig["reason"],
            occurrence_key=occurrence_key,
            precision=precision,
            rounding_mode=rounding_mode,
            period_owner=owner_period,
            occurrence_state=occurrence_state,
        )
        if variance != ZERO:
            line["variance_reason_code"] = variance_reason_code
            line["variance_reason"] = variance_reason
        elif variance_reason_code:
            line["variance_reason_code"] = variance_reason_code
            line["variance_reason"] = variance_reason
        if supporting_evidence:
            line["supporting_evidence"] = supporting_evidence
        lines.append(line)
        rule_outputs[code] = {
            "system_cum_amount": system_cum,
            "approved_cum_amount": approved_cum,
            "period_system_amount": period_system,
            "period_approved_amount": period_approved,
            "triggered": True,
        }

        bucket = rule["summary_bucket"]
        if rule["affects_taxable_base"]:
            if bucket == "Stockpiled Materials (Net)":
                cum_stockpile = approved_cum
            elif bucket == "Materials Price Differences":
                cum_price_diff = approved_cum
        if bucket == "Advance Recovery":
            cum_advance = approved_cum

        if bucket in NON_NEGATIVE_DEDUCTION_COMPONENTS and period_approved < ZERO:
            # Retain the signed calculation but do not reduce a non-negative deduction bucket.
            negative_deduction_routes.append(
                {
                    "rule_code": code,
                    "summary_bucket": bucket,
                    "signed_amount": dec_str(period_approved),
                    "reason": "Negative deduction delta requires Finance forward adjustment or pool release",
                }
            )
        else:
            component_period[bucket] = round_currency(
                component_period.get(bucket, ZERO) + period_approved,
                precision=precision,
                rounding_mode=rounding_mode,
            )
            component_period_system[bucket] = round_currency(
                component_period_system.get(bucket, ZERO) + period_system,
                precision=precision,
                rounding_mode=rounding_mode,
            )
            component_period_owner[bucket] = round_currency(
                component_period_owner.get(bucket, ZERO) + owner_period,
                precision=precision,
                rounding_mode=rounding_mode,
            )
            component_period_approved[bucket] = round_currency(
                component_period_approved.get(bucket, ZERO) + period_approved,
                precision=precision,
                rounding_mode=rounding_mode,
            )
        component_cum[bucket] = round_currency(
            component_cum.get(bucket, ZERO) + approved_cum,
            precision=precision,
            rounding_mode=rounding_mode,
        )

    # Gross work rows are owned by the item engine, not the schedule.
    for comp in SYSTEM_COMPUTED_SUMMARY_COMPONENTS:
        component_period[comp] = ZERO
        component_period_system[comp] = ZERO
        component_period_owner[comp] = ZERO
        component_period_approved[comp] = ZERO

    taxable_base_cum = _taxable_cum()
    taxable_base_period = _taxable_period()
    carry_amount = to_decimal(supply_carry_amount, label="Supply carry amount")
    effective_taxable_period = round_currency(
        taxable_base_period + carry_amount, precision=precision, rounding_mode=rounding_mode
    )
    carry_component = "Tax Adjustment / Reference"
    if carry_amount != ZERO:
        if any(rule["summary_bucket"] == carry_component for rule in normalized):
            raise IPCValidationError(
                "deduction_carry_bucket_conflict",
                "A Finance-approved negative supply carry and a schedule rule cannot both write "
                f"'{carry_component}'.",
                (carry_component,),
            )
        for target in (
            component_period,
            component_period_system,
            component_period_owner,
            component_period_approved,
        ):
            target[carry_component] = round_currency(
                target.get(carry_component, ZERO) + carry_amount,
                precision=precision,
                rounding_mode=rounding_mode,
            )
    vat_added = _vat_on_base(
        taxable_base_period,
        prices_include_vat,
        vat_rate_pct,
        vat_segments,
        period_start,
        period_end,
        precision,
        rounding_mode,
    )
    if carry_amount != ZERO:
        carry_rate = (
            to_decimal(supply_carry_vat_rate_pct)
            if supply_carry_vat_rate_pct not in (None, "")
            else to_decimal(vat_rate_pct)
        )
        carry_vat = _vat_on_base(
            carry_amount,
            bool(supply_carry_prices_include_vat),
            carry_rate,
            None,
            period_start,
            period_end,
            precision,
            rounding_mode,
        )
        vat_added = round_currency(vat_added + carry_vat, precision=precision, rounding_mode=rounding_mode)
    component_period["VAT Added"] = vat_added
    component_period_system["VAT Added"] = vat_added
    component_period_owner["VAT Added"] = vat_added
    component_period_approved["VAT Added"] = vat_added
    vat_withheld = _vat_withholding(
        vat_added if vat_added > ZERO else ZERO, vat_withholding_regime, precision, rounding_mode
    )
    component_period["VAT Withheld"] = vat_withheld
    component_period_system["VAT Withheld"] = vat_withheld
    component_period_owner["VAT Withheld"] = vat_withheld
    component_period_approved["VAT Withheld"] = vat_withheld
    if tax_withholding_pct not in (None, ""):
        tax_withholding = round_currency(
            (effective_taxable_period if effective_taxable_period > ZERO else ZERO)
            * (to_decimal(tax_withholding_pct) / HUNDRED),
            precision=precision,
            rounding_mode=rounding_mode,
        )
    else:
        tax_withholding = ZERO
    component_period["Tax Withholding"] = tax_withholding
    component_period_system["Tax Withholding"] = tax_withholding
    component_period_owner["Tax Withholding"] = tax_withholding
    component_period_approved["Tax Withholding"] = tax_withholding

    # D-03: classify a negative effective supply base and prepare a once-only carry of the
    # residual (the raw base may already be reduced by a carry consumed from an earlier
    # certificate, so the residual is the effective base, never the raw movement).
    negative_supply_base = round_currency(
        effective_taxable_period if effective_taxable_period < ZERO else ZERO,
        precision=precision,
        rounding_mode=rounding_mode,
    )
    supply_route = "None"
    if negative_supply_base < ZERO:
        supply_route = "Pending Reconciliation"
        pending_carry.append(
            {
                "carry_amount": dec_str(negative_supply_base),
                "tax_regime": vat_regime_from_rate(vat_rate_pct, prices_include_vat),
                "vat_rate_pct": dec_str(to_decimal(vat_rate_pct)),
                "prices_include_vat": 1 if prices_include_vat else 0,
                "period_end": period_end,
                "source_taxable_base": dec_str(taxable_base_period),
                "source_effective_taxable_base": dec_str(effective_taxable_period),
                "once_only": 1,
            }
        )

    additions = round_currency(period_work, precision=precision, rounding_mode=rounding_mode)
    deductions = ZERO
    for comp, direction in FINANCIAL_COMPONENT_SPECS:
        if comp in SYSTEM_COMPUTED_SUMMARY_COMPONENTS:
            continue
        amt = component_period.get(comp, ZERO)
        if direction == "Addition":
            additions = round_currency(additions + amt, precision=precision, rounding_mode=rounding_mode)
        elif direction == "Deduction":
            deductions = round_currency(deductions + amt, precision=precision, rounding_mode=rounding_mode)
    net_payable = round_currency(additions - deductions, precision=precision, rounding_mode=rounding_mode)

    return {
        "rule_schedule_version": DEDUCTION_RULE_VERSION,
        "lines": lines,
        "component_period": component_period,
        "component_period_system": component_period_system,
        "component_period_owner": component_period_owner,
        "component_period_approved": component_period_approved,
        "component_cum": component_cum,
        "taxable_base_period": taxable_base_period,
        "taxable_base_cum": taxable_base_cum,
        "taxable_base_period_effective": effective_taxable_period,
        "supply_carry_applied": round_currency(
            carry_amount, precision=precision, rounding_mode=rounding_mode
        ),
        "vat_added": vat_added,
        "vat_withheld": vat_withheld,
        "approved_net_payable": net_payable,
        "negative_deduction_routes": negative_deduction_routes,
        "negative_supply_base": negative_supply_base,
        "negative_supply_route": supply_route,
        "pending_carry": pending_carry,
        "occurrences": occurrences,
        "rule_outputs": rule_outputs,
    }


def _line_payload(
    rule,
    *,
    prior_cum,
    system_cum,
    owner_cum,
    approved_cum,
    period_system,
    period_approved,
    base_amount,
    applied,
    triggered,
    trigger_reason,
    occurrence_key,
    precision,
    rounding_mode,
    period_owner=None,
    occurrence_state=None,
):
    return {
        "rule_code": rule["rule_code"],
        "sequence": rule["sequence"],
        "deduction_type": rule["deduction_type"],
        "summary_bucket": rule["summary_bucket"],
        "calculation_method": rule["calculation_method"],
        "trigger_cadence": rule["trigger_cadence"],
        "formula_mode": rule["formula_mode"],
        "base_reference": rule["base_reference"],
        "basis_amount_used": dec_str(to_decimal(base_amount)),
        "applied_rate_or_fixed": applied,
        "prior_approved_cum_amount": dec_str(to_decimal(prior_cum)),
        "system_cum_amount": dec_str(to_decimal(system_cum)),
        "owner_cum_amount": dec_str(to_decimal(owner_cum)),
        "approved_cum_amount": dec_str(to_decimal(approved_cum)),
        "period_system_amount": dec_str(to_decimal(period_system)),
        "period_owner_amount": dec_str(
            to_decimal(period_owner if period_owner is not None else period_system)
        ),
        "period_approved_amount": dec_str(to_decimal(period_approved)),
        "variance_amount": dec_str(
            round_currency(
                to_decimal(approved_cum) - to_decimal(system_cum),
                precision=precision,
                rounding_mode=rounding_mode,
            )
        ),
        "triggered": int(triggered),
        "trigger_reason": trigger_reason,
        "occurrence_key": occurrence_key,
        "occurrence_state": occurrence_state or ("New" if triggered else "Skipped"),
        "override_policy": rule["override_policy"],
        "affects_taxable_base": rule["affects_taxable_base"],
        "effective_from": rule["effective_from"],
        "effective_to": rule["effective_to"],
        "rule_version": DEDUCTION_RULE_VERSION,
    }


def _applied_label(rule) -> str:
    if rule["formula_mode"] == "Percentage of Base":
        return dec_str(rule["rate_pct"] or ZERO) + "%"
    if rule["formula_mode"] == "Tiered / Slab %":
        return json.dumps(
            [
                {
                    "from_pct": dec_str(frm),
                    "to_pct": dec_str(to) if to is not None else "",
                    "rate_pct": dec_str(rate),
                }
                for frm, to, rate in rule["slabs"]
            ],
            sort_keys=True,
        )
    if rule["formula_mode"] == "Fixed Amount Per Trigger":
        return dec_str(rule["fixed_amount"] or ZERO)
    return "Manual"


def _apply_threshold_base(
    rule,
    base_amount,
    base_kind,
    contract_value,
    cum_work,
    prior_cum_work,
    prior_progress,
    precision,
    rounding_mode,
):
    start = rule["threshold_start_pct"] or ZERO
    stop = rule["threshold_stop_pct"]
    if rule["threshold_apply_mode"] == "Whole Eligible Base":
        return base_amount
    # Excess above threshold: apply only the eligible portion of the base above ``start``.
    if contract_value <= ZERO:
        return ZERO
    if base_kind == "cum":
        progress = (cum_work / contract_value) * HUNDRED
        effective_progress = (
            max(ZERO, min(progress, stop) - start) if stop is not None else max(ZERO, progress - start)
        )
    else:
        prior = (
            prior_progress
            if prior_progress is not None
            else ((prior_cum_work / contract_value) * HUNDRED if contract_value > ZERO else ZERO)
        )
        current = (cum_work / contract_value) * HUNDRED
        upper = min(current, stop) if stop is not None else current
        effective_progress = max(ZERO, upper - max(prior, start))
    return round_currency(
        contract_value * (effective_progress / HUNDRED),
        precision=precision,
        rounding_mode=rounding_mode,
    )


def compute_override_attestation_sha256(payload) -> str:
    """Stable hash of a recorded Commercial/Finance exception against one rule."""
    canonical = {
        "rule_code": payload.get("rule_code"),
        "period_start": str(payload.get("period_start") or ""),
        "period_end": str(payload.get("period_end") or ""),
        "schedule_hash": payload.get("schedule_hash") or "",
        "system_cum_amount": dec_str(to_decimal(payload.get("system_cum_amount"))),
        "approved_cum_amount": dec_str(to_decimal(payload.get("approved_cum_amount"))),
        "commercial_approved_by": payload.get("commercial_approved_by") or "",
        "commercial_approved_on": str(payload.get("commercial_approved_on") or ""),
        "finance_approved_by": payload.get("finance_approved_by") or "",
        "finance_approved_on": str(payload.get("finance_approved_on") or ""),
        "reference": payload.get("reference") or "",
        "supporting_evidence": payload.get("supporting_evidence") or "",
    }
    return compute_canonical_sha256(canonical)


def _validate_exception_attestation(rule, exception, *, approved_cum, system_cum, precision, rounding_mode):
    """Re-verify a server-recorded Policy Enforced exception inside the engine."""
    if not isinstance(exception, dict):
        raise IPCValidationError(
            "deduction_exceptions_unverified",
            f"Rule '{rule['rule_code']}' is Policy Enforced; a recorded Commercial + Finance "
            "attestation is required (a bare exception code is not acceptable).",
            (rule["rule_code"],),
        )
    if str(exception.get("rule_code")) != rule["rule_code"]:
        raise IPCValidationError(
            "deduction_exception_rule_mismatch",
            f"Exception attestation for '{exception.get('rule_code')}' does not bind rule '{rule['rule_code']}'.",
            (rule["rule_code"],),
        )
    commercial = (exception.get("commercial_approved_by") or "").strip()
    finance = (exception.get("finance_approved_by") or "").strip()
    if not commercial or not finance or commercial == finance:
        raise IPCValidationError(
            "deduction_exception_signoff_required",
            f"Rule '{rule['rule_code']}' requires distinct Commercial and Finance attestations.",
            (rule["rule_code"],),
        )
    if not (exception.get("commercial_approved_on") and exception.get("finance_approved_on")):
        raise IPCValidationError(
            "deduction_exception_dates_required",
            f"Rule '{rule['rule_code']}' exception attestations require both approval dates.",
            (rule["rule_code"],),
        )
    if (
        not (exception.get("reference") or "").strip()
        or not (exception.get("supporting_evidence") or "").strip()
    ):
        raise IPCValidationError(
            "deduction_exception_evidence_required",
            f"Rule '{rule['rule_code']}' exception requires a reference and supporting evidence.",
            (rule["rule_code"],),
        )
    expected_hash = compute_override_attestation_sha256(exception)
    if (exception.get("attestation_hash") or "").strip() != expected_hash:
        raise IPCValidationError(
            "deduction_exception_hash_mismatch",
            f"Rule '{rule['rule_code']}' exception attestation hash is stale or tampered.",
            (rule["rule_code"],),
        )
    attested_amount = to_decimal(exception.get("approved_cum_amount"), label="exception approved cumulative")
    if round_currency(attested_amount, precision=precision, rounding_mode=rounding_mode) != round_currency(
        approved_cum, precision=precision, rounding_mode=rounding_mode
    ):
        raise IPCValidationError(
            "deduction_exception_amount_mismatch",
            f"Rule '{rule['rule_code']}' exception binds {dec_str(attested_amount)} but the "
            f"approved cumulative is {dec_str(approved_cum)}.",
            (rule["rule_code"],),
        )
    attested_system = to_decimal(exception.get("system_cum_amount"), label="exception system cumulative")
    if round_currency(attested_system, precision=precision, rounding_mode=rounding_mode) != round_currency(
        system_cum, precision=precision, rounding_mode=rounding_mode
    ):
        raise IPCValidationError(
            "deduction_exception_system_mismatch",
            f"Rule '{rule['rule_code']}' exception was signed against system "
            f"{dec_str(attested_system)} but the current system amount is {dec_str(system_cum)}.",
            (rule["rule_code"],),
        )


def _apply_override(
    rule,
    *,
    prior_cum,
    system_cum,
    override,
    enforced_exceptions,
    precision,
    rounding_mode,
):
    owner_cum = system_cum
    approved_cum = system_cum
    if not override:
        return owner_cum, approved_cum, ZERO, "", "", ""
    has_owner = override.get("owner_cum_amount") not in (None, "")
    has_approved = override.get("approved_cum_amount") not in (None, "")
    if not (has_owner or has_approved):
        return owner_cum, approved_cum, ZERO, "", "", ""
    owner_cum = (
        to_decimal(override.get("owner_cum_amount"), label="owner cumulative") if has_owner else system_cum
    )
    approved_cum = (
        to_decimal(override.get("approved_cum_amount"), label="approved cumulative")
        if has_approved
        else owner_cum
    )
    variance = round_currency(owner_cum - system_cum, precision=precision, rounding_mode=rounding_mode)
    reason_code = str(override.get("variance_reason_code") or "").strip()
    reason = str(override.get("variance_reason") or "").strip()
    evidence = str(override.get("supporting_evidence") or "").strip()
    if not (reason_code and reason):
        raise IPCValidationError(
            "deduction_override_reason_required",
            f"Rule '{rule['rule_code']}' override requires variance_reason_code and variance_reason "
            "for every change, including an approved-only change.",
            (rule["rule_code"],),
        )
    if not evidence:
        raise IPCValidationError(
            "deduction_override_evidence_required",
            f"Rule '{rule['rule_code']}' override requires supporting_evidence for every change.",
            (rule["rule_code"],),
        )
    if rule["override_policy"] == "Policy Enforced":
        exception = (
            enforced_exceptions.get(rule["rule_code"]) if isinstance(enforced_exceptions, dict) else None
        )
        _validate_exception_attestation(
            rule,
            exception,
            approved_cum=approved_cum,
            system_cum=system_cum,
            precision=precision,
            rounding_mode=rounding_mode,
        )
    return owner_cum, approved_cum, variance, reason_code, reason, evidence


def vat_regime_from_rate(vat_rate_pct, prices_include_vat: bool) -> str:
    rate = to_decimal(vat_rate_pct)
    if prices_include_vat:
        return "Inclusive"
    if rate == Decimal("5"):
        return "Historical 5% Schedule Tax"
    if rate == Decimal("14"):
        return "Law 157/2025 Existing (36% x 14%)"
    if rate == ZERO:
        return "Exempt / Other"
    return f"Custom {dec_str(rate)}%"


def compute_vat_segments_sha256(vat_segments) -> str:
    """Stable hash of the economic content of dated VAT segments."""
    payload = []
    for seg in vat_segments or ():
        payload.append(
            {
                "period_start": str(seg.get("period_start") or ""),
                "period_end": str(seg.get("period_end") or ""),
                "base_amount": dec_str(to_decimal(seg.get("base_amount"))),
                "vat_rate_pct": dec_str(to_decimal(seg.get("vat_rate_pct"))),
                "prices_include_vat": 1 if cint_like(seg.get("prices_include_vat")) else 0,
            }
        )
    payload.sort(key=lambda row: (row["period_start"], row["period_end"]))
    return compute_canonical_sha256(payload)


def _segment_date(value, label):
    from datetime import date

    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        raise IPCValidationError(
            "vat_segment_date_required", f"{label} is required for a dated VAT segment.", ()
        )
    try:
        return date.fromisoformat(text[:10])
    except ValueError as exc:
        raise IPCValidationError(
            "vat_segment_invalid_date", f"{label} '{text}' is not a valid ISO date.", (text,)
        ) from exc


def normalize_vat_segments(
    vat_segments, *, period_start, period_end, precision=2, rounding_mode="ROUND_HALF_UP"
):
    """Validate dated, Finance-approved VAT segments for one certificate period.

    Segments must be contiguous, non-overlapping and cover the certificate period exactly.
    Each segment must carry its Finance approval identity; the caller also verifies the
    profile-level review hash so an edited segment set is rejected.
    """
    from datetime import timedelta

    if not vat_segments:
        return []
    p_start = _segment_date(period_start, "Certificate period start")
    p_end = _segment_date(period_end, "Certificate period end")
    if p_end < p_start:
        raise IPCValidationError("vat_segment_period_invalid", "Certificate period end precedes start.", ())
    normalized = []
    seen_approvers = set()
    for idx, seg in enumerate(vat_segments):
        if not isinstance(seg, dict):
            raise IPCValidationError("vat_segment_invalid", f"VAT segment {idx + 1} must be an object.", ())
        s_start = _segment_date(seg.get("period_start"), f"VAT segment {idx + 1} start")
        s_end = _segment_date(seg.get("period_end"), f"VAT segment {idx + 1} end")
        if s_start < p_start or s_end > p_end or s_end < s_start:
            raise IPCValidationError(
                "vat_segment_out_of_period",
                f"VAT segment {idx + 1} ({s_start}..{s_end}) is outside the certificate period "
                f"({p_start}..{p_end}).",
                (str(s_start), str(s_end)),
            )
        base = to_decimal(seg.get("base_amount"), label=f"VAT segment {idx + 1} base")
        if base < ZERO:
            raise IPCValidationError(
                "vat_segment_negative_base",
                f"VAT segment {idx + 1} base cannot be negative.",
                (dec_str(base),),
            )
        rate = to_decimal(seg.get("vat_rate_pct"), label=f"VAT segment {idx + 1} rate")
        if rate < ZERO or rate > HUNDRED:
            raise IPCValidationError(
                "vat_segment_invalid_rate",
                f"VAT segment {idx + 1} rate must be between 0 and 100.",
                (dec_str(rate),),
            )
        approver = str(seg.get("finance_approved_by") or "").strip()
        approved_on = str(seg.get("finance_approved_on") or "").strip()
        if not approver or not approved_on:
            raise IPCValidationError(
                "vat_segment_finance_approval_required",
                f"VAT segment {idx + 1} requires its Finance approver and approval date.",
                (str(idx + 1),),
            )
        seen_approvers.add(approver)
        normalized.append(
            {
                **seg,
                "period_start": s_start.isoformat(),
                "period_end": s_end.isoformat(),
                "base_amount": base,
                "vat_rate_pct": rate,
                "prices_include_vat": 1 if cint_like(seg.get("prices_include_vat")) else 0,
                "finance_approved_by": approver,
                "finance_approved_on": approved_on,
            }
        )
    normalized.sort(key=lambda row: (row["period_start"], row["period_end"]))
    cursor = p_start
    for idx, seg in enumerate(normalized):
        s_start = _segment_date(seg["period_start"], "segment start")
        s_end = _segment_date(seg["period_end"], "segment end")
        if s_start != cursor:
            raise IPCValidationError(
                "vat_segment_gap_or_overlap",
                f"VAT segment {idx + 1} must start on {cursor.isoformat()} to cover the period "
                "without gaps or overlaps.",
                (cursor.isoformat(), s_start.isoformat()),
            )
        cursor = s_end + timedelta(days=1)
    if cursor != p_end + timedelta(days=1):
        raise IPCValidationError(
            "vat_segment_coverage_incomplete",
            f"VAT segments must cover the certificate period through {p_end.isoformat()}.",
            (p_end.isoformat(),),
        )
    return normalized


def _vat_on_base(
    base, prices_include_vat, vat_rate_pct, vat_segments, period_start, period_end, precision, rounding_mode
):
    """Compute VAT Added for the period.  Inclusive prices add zero incremental VAT."""
    base = to_decimal(base)
    if prices_include_vat:
        return round_currency(ZERO, precision=precision, rounding_mode=rounding_mode)
    if vat_segments:
        normalized = normalize_vat_segments(
            vat_segments,
            period_start=period_start,
            period_end=period_end,
            precision=precision,
            rounding_mode=rounding_mode,
        )
        total = ZERO
        covered = ZERO
        for seg in normalized:
            seg_base = to_decimal(seg.get("base_amount", ZERO), label="VAT segment base")
            seg_rate = to_decimal(seg.get("vat_rate_pct", vat_rate_pct), label="VAT segment rate")
            seg_inclusive = cint_like(seg.get("prices_include_vat"))
            covered = round_currency(covered + seg_base, precision=precision, rounding_mode=rounding_mode)
            if seg_inclusive:
                continue
            total = round_currency(
                total + seg_base * (seg_rate / HUNDRED),
                precision=precision,
                rounding_mode=rounding_mode,
            )
        if covered != base:
            raise IPCValidationError(
                "vat_segments_do_not_cover_base",
                f"VAT segments cover {dec_str(covered)} but the taxable base is {dec_str(base)}.",
                (dec_str(covered), dec_str(base)),
            )
        return total
    return round_currency(
        base * (to_decimal(vat_rate_pct) / HUNDRED),
        precision=precision,
        rounding_mode=rounding_mode,
    )


def _vat_withholding(vat_added, regime, precision, rounding_mode):
    regime = (regime or "None").strip()
    if regime == "None" or vat_added == ZERO:
        return round_currency(ZERO, precision=precision, rounding_mode=rounding_mode)
    if regime == "Full Employer Withholding (100%)":
        return round_currency(vat_added, precision=precision, rounding_mode=rounding_mode)
    if regime == "Government Direct Remittance (20% of VAT)":
        return round_currency(vat_added * Decimal("0.2"), precision=precision, rounding_mode=rounding_mode)
    raise IPCValidationError(
        "unsupported_vat_withholding_regime",
        f"Unsupported VAT withholding regime '{regime}'.",
        (regime,),
    )


def build_canonical_summary_rows(
    *,
    base_rows,
    component_period: dict,
    prior_cum_by_component: dict | None = None,
    component_period_system: dict | None = None,
    component_period_owner: dict | None = None,
    component_period_approved: dict | None = None,
    precision: int = 2,
    rounding_mode: str = "ROUND_HALF_UP",
) -> list[dict]:
    """Merge engine components into the 17 canonical Financial Summary rows.

    ``base_rows`` must carry the item-owned gross work rows.  Every other component comes
    from ``component_period`` and only one writer supplies it.
    """
    prior_cum_by_component = prior_cum_by_component or {}
    component_period_system = component_period_system or component_period
    component_period_owner = component_period_owner or component_period
    component_period_approved = component_period_approved or component_period
    rows = []
    for comp, direction in FINANCIAL_COMPONENT_SPECS:
        prev_cum = round_currency(
            prior_cum_by_component.get(comp, ZERO),
            precision=precision,
            rounding_mode=rounding_mode,
        )
        if comp in SYSTEM_COMPUTED_SUMMARY_COMPONENTS:
            amt = round_currency(ZERO, precision=precision, rounding_mode=rounding_mode)
            for base in base_rows or ():
                if (base.get("component_type") or "") == comp:
                    amt = round_currency(
                        base.get("system_calculated_amount", ZERO),
                        precision=precision,
                        rounding_mode=rounding_mode,
                    )
                    break
            sys_amt = own_amt = app_amt = amt
        else:
            sys_amt = round_currency(
                component_period_system.get(comp, ZERO),
                precision=precision,
                rounding_mode=rounding_mode,
            )
            own_amt = round_currency(
                component_period_owner.get(comp, ZERO),
                precision=precision,
                rounding_mode=rounding_mode,
            )
            app_amt = round_currency(
                component_period_approved.get(comp, ZERO),
                precision=precision,
                rounding_mode=rounding_mode,
            )
        variance = round_currency(app_amt - sys_amt, precision=precision, rounding_mode=rounding_mode)
        curr_cum = round_currency(prev_cum + app_amt, precision=precision, rounding_mode=rounding_mode)
        rows.append(
            {
                "component_type": comp,
                "direction": direction,
                "system_calculated_amount": dec_str(sys_amt),
                "owner_certified_amount": dec_str(own_amt),
                "approved_amount": dec_str(app_amt),
                "variance_amount": dec_str(variance),
                "approval_status": "Pending",
                "cumulative_previous_amount": dec_str(prev_cum),
                "cumulative_current_amount": dec_str(curr_cum),
            }
        )
    return rows


def schedule_to_snapshot_json(rules) -> str:
    """Serialize a validated schedule for the frozen approval snapshot."""
    rows = []
    for r in rules or ():
        cap_amount = resolve_optional_numeric(r, "cap_amount")
        cap_pct = resolve_optional_numeric(r, "cap_pct_of_contract")
        principal_limit = resolve_optional_numeric(r, "principal_limit")
        rows.append(
            {
                "rule_code": r.get("rule_code"),
                "sequence": _int_or(r.get("sequence"), 0),
                "deduction_type": r.get("deduction_type") or "",
                "summary_bucket": r.get("summary_bucket") or "",
                "calculation_method": r.get("calculation_method") or "",
                "trigger_cadence": r.get("trigger_cadence") or "",
                "formula_mode": r.get("formula_mode") or "",
                "base_reference": r.get("base_reference") or "",
                "rate_pct": dec_str(to_decimal(r.get("rate_pct")))
                if r.get("rate_pct") not in (None, "")
                else "",
                "fixed_amount": dec_str(to_decimal(r.get("fixed_amount")))
                if r.get("fixed_amount") not in (None, "")
                else "",
                "slabs_json": r.get("slabs_json") or r.get("slabs") or "",
                "cap_amount": dec_str(cap_amount) if cap_amount is not None else "",
                "cap_pct_of_contract": dec_str(cap_pct) if cap_pct is not None else "",
                "principal_limit": dec_str(principal_limit) if principal_limit is not None else "",
                "effective_from": str(r.get("effective_from") or ""),
                "effective_to": str(r.get("effective_to") or ""),
                "affects_taxable_base": 1 if cint_like(r.get("affects_taxable_base")) else 0,
                "override_policy": r.get("override_policy") or "",
                "opening_cum_amount": dec_str(to_decimal(r.get("opening_cum_amount")))
                if r.get("opening_cum_amount") not in (None, "")
                else "",
            }
        )
    return json.dumps(rows, sort_keys=True)
