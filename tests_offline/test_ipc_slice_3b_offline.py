"""Offline Slice 3B tests: deduction schedule, §4.2 walkthrough, cutover parity, D-02/D-03.

The §4.2 walkthrough is reproduced through the real service entry points
(``prepare_ipc_calculation`` -> ``submit_ipc_for_certification`` -> Finance ->
``record_consultant_certification`` -> ``approve_ipc_commercial``) and every component is
compared to the signed plan at EGP 0.00 difference, including the -6,000 stockpile.
"""

from __future__ import annotations

import importlib.util
import json
import unittest
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("slice2c_harness", HERE / "test_ipc_slice_2c_offline.py")
slice2c = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(slice2c)

_runtime = slice2c._slice2c_runtime
_DictObj = slice2c._DictObj


def _dec(value) -> Decimal:
    return Decimal(str(value or "0"))


def _rules():
    return [
        {
            "rule_code": "10",
            "sequence": 10,
            "deduction_type": "STOCK",
            "summary_bucket": "Stockpiled Materials (Net)",
            "calculation_method": "Cumulative-to-Date Delta",
            "trigger_cadence": "Manual / Event-Driven",
            "formula_mode": "Manual Verified",
            "affects_taxable_base": 1,
            "opening_cum_amount": "0",
        },
        {
            "rule_code": "20",
            "sequence": 20,
            "deduction_type": "PRICE-DIFF",
            "summary_bucket": "Materials Price Differences",
            "calculation_method": "Cumulative-to-Date Delta",
            "trigger_cadence": "Manual / Event-Driven",
            "formula_mode": "Manual Verified",
            "affects_taxable_base": 1,
            "opening_cum_amount": "0",
        },
        {
            "rule_code": "30",
            "sequence": 30,
            "deduction_type": "ADV",
            "summary_bucket": "Advance Recovery",
            "calculation_method": "Cumulative-to-Date Delta",
            "trigger_cadence": "Every IPC (Automated)",
            "formula_mode": "Percentage of Base",
            "base_reference": "Cumulative Certified Work (Total)",
            "rate_pct": "15",
            "cap_amount": "200000",
            "principal_limit": "200000",
            "opening_cum_amount": "60000",
        },
        {
            "rule_code": "40",
            "sequence": 40,
            "deduction_type": "INIT-RET",
            "summary_bucket": "Initial Retention",
            "calculation_method": "Cumulative-to-Date Delta",
            "trigger_cadence": "Every IPC (Automated)",
            "formula_mode": "Percentage of Base",
            "base_reference": "Cumulative Certified Work (Total)",
            "rate_pct": "5",
            "opening_cum_amount": "20000",
        },
        {
            "rule_code": "50",
            "sequence": 50,
            "deduction_type": "FINAL-RET",
            "summary_bucket": "Final Retention",
            "calculation_method": "Cumulative-to-Date Delta",
            "trigger_cadence": "Every IPC (Automated)",
            "formula_mode": "Percentage of Base",
            "base_reference": "Cumulative Certified Work (Total)",
            "rate_pct": "5",
            "opening_cum_amount": "20000",
        },
        {
            "rule_code": "60",
            "sequence": 60,
            "deduction_type": "SOC-INS",
            "summary_bucket": "Insurance / Social Insurance",
            "calculation_method": "Cumulative-to-Date Delta",
            "trigger_cadence": "Every IPC (Automated)",
            "formula_mode": "Percentage of Base",
            "base_reference": "Cumulative Taxable Gross Base",
            "rate_pct": "1",
            "opening_cum_amount": "4000",
        },
        {
            "rule_code": "70",
            "sequence": 70,
            "deduction_type": "UTIL",
            "summary_bucket": "Other Deductions / Additions",
            "calculation_method": "Period Movement",
            "trigger_cadence": "Manual / Event-Driven",
            "formula_mode": "Manual Verified",
        },
    ]


def _openings():
    return [
        ("10", "Stockpiled Materials (Net)", "0"),
        ("20", "Materials Price Differences", "0"),
        ("30", "Advance Recovery", "60000"),
        ("40", "Initial Retention", "20000"),
        ("50", "Final Retention", "20000"),
        ("60", "Insurance / Social Insurance", "4000"),
        ("70", "Other Deductions / Additions", "0"),
    ]


def _cum_openings(doc):
    """Cutover openings at the end of an approved manual certificate."""
    summary = _summary(doc)
    return [
        (code, bucket, summary[bucket].cumulative_current_amount) for code, bucket, _amount in _openings()
    ]


def _seed_deduction_types(env, codes):
    names = {
        "STOCK": ("Stockpiled Materials", "Contractual Addition", "Stockpiled Materials (Net)"),
        "PRICE-DIFF": ("Materials Price Differences", "Contractual Addition", "Materials Price Differences"),
        "ADV": ("Advance Recovery", "Advance Amortization", "Advance Recovery"),
        "INIT-RET": ("Initial Retention", "Refundable / Releasable Held Fund", "Initial Retention"),
        "FINAL-RET": ("Final Retention", "Refundable / Releasable Held Fund", "Final Retention"),
        "SOC-INS": (
            "Social Insurance Held",
            "Refundable / Releasable Held Fund",
            "Insurance / Social Insurance",
        ),
        "UTIL": (
            "Site Utilities Backcharge",
            "Non-Refundable Backcharge / Expense",
            "Other Deductions / Additions",
        ),
    }
    for code in codes:
        if code not in names:
            continue
        name_en, accounting_class, bucket = names[code]
        env.insert_raw(
            "Contract Deduction Type",
            {
                "name": code,
                "deduction_code": code,
                "deduction_name_en": name_en,
                "deduction_name_ar": name_en,
                "accounting_class": accounting_class,
                "summary_bucket": bucket,
            },
        )


def _shadow_entry(
    rt,
    *,
    period_start,
    period_end,
    sequence_no,
    cum_work,
    period_work,
    prior_work,
    prior_taxable,
    manual_inputs,
    prior_rule_cum=None,
    certificate="",
    openings=None,
    contract_value="10000000",
):
    """Build an explicit parity reference-shadow period from the schedule engine.

    Tests use this to encode the Finance-validated reference the activation service
    demands when a profile has fewer than two approved regular certificates.
    """
    profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
    rules = [
        (r.as_dict() if callable(getattr(r, "as_dict", None)) else dict(r))
        for r in (profile.deduction_rules or ())
    ]
    openings = dict(openings) if openings is not None else {code: amount for code, _b, amount in _openings()}
    prior = dict(openings)
    for key, value in (prior_rule_cum or {}).items():
        prior[key] = value
    result = rt.ipc_deductions.evaluate_deduction_schedule(
        rules=rules,
        period_start=period_start,
        period_end=period_end,
        sequence_no=sequence_no,
        contract_value=contract_value,
        cum_work_total=cum_work,
        period_work_total=period_work,
        prior_cum_work_total=prior_work,
        prior_rule_cum=prior,
        opening_rule_cum=openings,
        prior_taxable_base=prior_taxable,
        prices_include_vat=bool(int(profile.get("prices_include_vat") or 0)),
        vat_rate_pct=profile.get("vat_rate_pct"),
        vat_withholding_regime=profile.get("vat_withholding_regime") or "None",
        tax_withholding_pct=profile.get("tax_withholding_pct"),
        manual_inputs=manual_inputs,
        precision=2,
    )
    component_period = {
        comp: str(amount) for comp, amount in result["component_period_approved"].items()
    }
    for comp, _direction in rt.ipc_engine.FINANCIAL_COMPONENT_SPECS:
        if comp in ("Gross Certified Work (Original)", "Gross Certified Work (Variations)",
                    "Gross Certified Value (Total)", "Approved Net Payable"):
            continue
        component_period.setdefault(comp, "0")
    schedule_hash = rt.ipc_service.compute_rule_schedule_sha256_v2(rules)
    return {
        "certificate": certificate,
        "commercial_profile": profile.name,
        "contract_reference": profile.get("contract_reference") or "",
        "boq_header": profile.get("boq_header") or "",
        "schedule_hash": schedule_hash,
        "period_start": period_start,
        "period_end": period_end,
        "sequence_no": sequence_no,
        "contract_value": str(contract_value),
        "prices_include_vat": 1 if int(profile.get("prices_include_vat") or 0) else 0,
        "vat_rate_pct": str(profile.get("vat_rate_pct") or ""),
        "vat_withholding_regime": profile.get("vat_withholding_regime") or "None",
        "tax_withholding_pct": str(profile.get("tax_withholding_pct") or ""),
        "cum_work_total": str(cum_work),
        "period_work_total": str(period_work),
        "prior_cum_work_total": str(prior_work),
        "prior_taxable_base": str(prior_taxable),
        "prior_rule_cum": {k: str(v) for k, v in prior.items()},
        "manual_inputs": manual_inputs,
        "component_period": component_period,
        "net_payable": str(result["approved_net_payable"]),
        "taxable_base_period": str(result["taxable_base_period"]),
    }


def _entry_rule_cum(rt, entry):
    """Replay a shadow entry and return the per-rule cumulative amounts."""
    profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
    rules = [
        (r.as_dict() if callable(getattr(r, "as_dict", None)) else dict(r))
        for r in (profile.deduction_rules or ())
    ]
    openings = {
        str(code): str(amount) for code, amount in (entry.get("prior_rule_cum") or {}).items()
    }
    result = rt.ipc_deductions.evaluate_deduction_schedule(
        rules=rules,
        period_start=entry["period_start"],
        period_end=entry["period_end"],
        sequence_no=entry["sequence_no"],
        contract_value=entry["contract_value"],
        cum_work_total=entry["cum_work_total"],
        period_work_total=entry["period_work_total"],
        prior_cum_work_total=entry["prior_cum_work_total"],
        prior_rule_cum=openings,
        opening_rule_cum=openings,
        prior_taxable_base=entry["prior_taxable_base"],
        prices_include_vat=bool(entry["prices_include_vat"]),
        vat_rate_pct=entry["vat_rate_pct"],
        vat_withholding_regime=entry["vat_withholding_regime"],
        tax_withholding_pct=entry["tax_withholding_pct"] or None,
        manual_inputs=entry["manual_inputs"],
        precision=2,
    )
    return {line["rule_code"]: str(line["approved_cum_amount"]) for line in result["lines"]}


def _default_shadow(rt, openings=None):
    opening_map = (
        {str(code): str(amount) for code, amount in openings.items()}
        if openings is not None
        else {code: amount for code, _bucket, amount in _openings()}
    )
    first = _shadow_entry(
        rt,
        period_start="2026-01-02",
        period_end="2026-02-28",
        sequence_no=1,
        cum_work="500000",
        period_work="100000",
        prior_work="400000",
        prior_taxable="400000",
        manual_inputs={
            "10": {"cum_amount": opening_map.get("10", "0")},
            "20": {"cum_amount": "5000"},
        },
        openings=opening_map,
    )
    first_rule_cum = _entry_rule_cum(rt, first)
    first_taxable_cum = str(
        _dec(first["prior_taxable_base"]) + _dec(first["taxable_base_period"])
    )
    return [
        first,
        _shadow_entry(
            rt,
            period_start="2026-03-01",
            period_end="2026-03-31",
            sequence_no=2,
            cum_work="620000",
            period_work="120000",
            prior_work="500000",
            prior_taxable=first_taxable_cum,
            manual_inputs={
                "10": {"cum_amount": "4000"},
                "20": {"cum_amount": "5000"},
                "70": {"period_amount": "-2000"},
            },
            prior_rule_cum=first_rule_cum,
            openings=opening_map,
        ),
    ]


def _activate_assisted(rt, *, shadow=None, openings=None, mode="Policy Assisted"):
    profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
    profile.deduction_calculation_mode = mode
    with rt.ipc_service._profile_transition_context(profile.name):
        profile.save()
    rt.frappe.session.user = "comm@test.local"
    opening_rows = openings or [
        {"rule_code": code, "summary_bucket": bucket, "opening_cum_amount": amount}
        for code, bucket, amount in _openings()
    ]
    cut = rt.ipc_service.record_deduction_cutover(
        "PROF-ST",
        cutover_reference="CUT-ST-ACT",
        cutover_date="2026-01-02",
        source_mode="Manual",
        openings=opening_rows,
    )
    if shadow is None:
        shadow = _default_shadow(
            rt, {row["rule_code"]: row["opening_cum_amount"] for row in opening_rows}
        )
    rt.frappe.session.user = "finance@test.local"
    cut = rt.ipc_service.verify_deduction_cutover(cut.name, reference_shadow=shadow)
    rt.frappe.session.user = "comm@test.local"
    result = rt.ipc_service.attempt_assisted_deduction_activation("PROF-ST", cutover_name=cut.name)
    return result, cut


def _force_activate_for_fixture(rt, profile_name, cut, shadow):
    """Simulate a prior successful activation for a legacy fixture whose manual values do
    not follow the cumulative rule (the parity gate correctly rejects it). Activation
    governance itself is covered by dedicated tests."""
    schedule_hash = rt.ipc_service.compute_rule_schedule_sha256(
        [
            (r.as_dict() if callable(getattr(r, "as_dict", None)) else dict(r))
            for r in rt.frappe.get_doc("Contract Commercial Profile", profile_name).deduction_rules
        ]
    )
    parity_hash = rt.ipc_service._compute_deduction_parity_hash(
        cut.name, schedule_hash, cut.reference_shadow_hash or "", 2
    )
    with rt.ipc_service._deduction_cutover_transition_context(cut.name):
        cut.status = "Applied"
        cut.applied_by = "comm@test.local"
        cut.applied_on = "2026-03-01 09:00:00"
        cut.commercial_approved_by = "comm@test.local"
        cut.commercial_approved_on = "2026-03-01 09:00:00"
        cut.parity_hash = parity_hash
        cut.save()
    profile = rt.frappe.get_doc("Contract Commercial Profile", profile_name)
    with rt.ipc_service._profile_transition_context(profile.name):
        profile.deduction_parity_status = "Passed"
        profile.deduction_parity_detail = "Fixture activation (see test comment)."
        profile.deduction_parity_hash = parity_hash
        profile.deduction_schedule_hash = schedule_hash
        profile.deduction_schedule_snapshot = rt.ipc_service.schedule_to_snapshot_json(
            [
                (r.as_dict() if callable(getattr(r, "as_dict", None)) else dict(r))
                for r in profile.deduction_rules
            ]
        )
        profile.deduction_activated_by = "comm@test.local"
        profile.deduction_activated_on = "2026-03-01 09:00:00"
        profile.deduction_activation_cutover = cut.name
        profile.save()
    return rt.frappe.get_doc("Contract Commercial Profile", profile_name)


def _seed_assisted_standalone(
    rt, *, mode="Policy Assisted", vat_rate="14", wht="20", opening_stockpile="0", with_period=True
):
    env = rt.env
    slice2c._seed_roles_and_master(env)
    _seed_deduction_types(env, ["STOCK", "PRICE-DIFF", "ADV", "INIT-RET", "FINAL-RET", "SOC-INS", "UTIL"])
    env.insert_raw(
        "BOQ Header",
        {
            "name": "BOQ-ST",
            "title": "Assisted Standalone Works",
            "project": "PROJ-NM",
            "status": "Locked",
            "total_contract_value": "10000000",
        },
    )
    env.insert_raw(
        "BOQ Structure", {"name": "STR-ST-1", "boq_header": "BOQ-ST", "wbs_code": "1.1", "title": "Concrete"}
    )
    env.insert_raw(
        "BOQ Item",
        {
            "name": "ITEM-ST-1",
            "boq_header": "BOQ-ST",
            "structure": "STR-ST-1",
            "unit": "m3",
            "quantity": "1000",
            "original_qty": "1000",
            "contract_unit_price": "1000",
            "factor": "1",
            "is_variation_item": 0,
            "quantity_certified": "0",
        },
    )
    env.insert_raw(
        "Advance Recovery Policy",
        {
            "name": "ADV-ST",
            "project": "PROJ-NM",
            "boq_header": "BOQ-ST",
            "commercial_profile": "PROF-ST",
            "original_advance_amount": "200000.00",
            "opening_recovered_amount": "60000.00",
            "remaining_advance_balance": "140000.00",
            "recovery_percentage": "15",
        },
    )
    env.insert_raw(
        "Retention Policy",
        {
            "name": "RET-INIT-ST",
            "project": "PROJ-NM",
            "boq_header": "BOQ-ST",
            "commercial_profile": "PROF-ST",
            "retention_type": "Initial Retention",
            "percentage": "5",
            "cumulative_balance": "20000.00",
        },
    )
    env.insert_raw(
        "Retention Policy",
        {
            "name": "RET-FINAL-ST",
            "project": "PROJ-NM",
            "boq_header": "BOQ-ST",
            "commercial_profile": "PROF-ST",
            "retention_type": "Final Retention",
            "percentage": "5",
            "cumulative_balance": "20000.00",
        },
    )
    env.insert_raw(
        "Contract Commercial Profile",
        {
            "name": "PROF-ST",
            "boq_header": "BOQ-ST",
            "project": "PROJ-NM",
            "contract_reference": "CTR-ST-01",
            "company": "NM Contracting",
            "customer": "NUCA Client",
            "currency": "EGP",
            "deduction_mode": "weighted",
            "deduction_calculation_mode": "Manual Verified Summary",
            "prices_include_vat": 0,
            "vat_rate_pct": vat_rate,
            "vat_withholding_applies": 1,
            "vat_regime": "Law 157/2025 General (14%)",
            "vat_withholding_regime": "Government Direct Remittance (20% of VAT)"
            if wht == "20"
            else "Full Employer Withholding (100%)",
            "tax_withholding_pct": "1",
            "negative_ipc_invoicing_enabled": 0,
            "advance_recovery_policy_reference": "ADV-ST",
            "initial_retention_policy_reference": "RET-INIT-ST",
            "final_retention_policy_reference": "RET-FINAL-ST",
            "ipc_numbering_policy": "IPC-{boq_header}-{###}",
            "rounding_precision": 2,
            "rounding_mode": "ROUND_HALF_UP",
            "rounding_tolerance": "0.01",
            "approval_state": "Active",
            "quantity_tolerance_policy": "TOL-ST",
            "deduction_rules": [
                {
                    **rule,
                    "override_policy": "Policy Enforced" if mode == "Policy Enforced" else "Policy Assisted",
                }
                for rule in _rules()
            ],
        },
    )
    env.insert_raw(
        "Contract Quantity Tolerance Policy",
        {"name": "TOL-ST", "boq_header": "BOQ-ST"},
    )

    rt.frappe.session.user = "qs@test.local"
    ipc0 = rt.ipc_service.create_opening_baseline_ipc(
        "BOQ-ST",
        "2026-01-01",
        items_payload=[{"boq_item": "ITEM-ST-1", "current_certified_cum_qty": 400}],
        financial_summary_payload=[
            {"component_type": "Insurance / Social Insurance", "approved_amount": "4000.00"},
            {"component_type": "Stockpiled Materials (Net)", "approved_amount": opening_stockpile},
        ],
    )
    env.add_private_pdf("IPC Calculation", ipc0.name, "open.pdf", b"%PDF-1.4\nopen")
    rt.frappe.session.user = "finance@test.local"
    rt.ipc_service.verify_opening_baseline_finance(ipc0.name)
    rt.frappe.session.user = "comm@test.local"
    ipc0 = rt.ipc_service.lock_opening_baseline_ipc(ipc0.name)
    for name, dt, qty, opening in (
        ("PM-ST-0", "2026-01-01", "400", 1),
        ("PM-ST-1", "2026-02-28", "100", 0),
    ):
        if not with_period and name == "PM-ST-1":
            continue
        env.insert_raw(
            "Progress Measurement",
            {
                "name": name,
                "boq_header": "BOQ-ST",
                "project": "PROJ-NM",
                "status": "Accepted",
                "measurement_type": "Opening Measurement" if opening else "Period Measurement",
                "measurement_date": dt,
                "period_cutoff_date": dt,
                "qs_accepted_on": f"{dt} 10:00:00",
                "is_system_opening": opening,
                "lines": [{"name": f"{name}-L1", "boq_item": "ITEM-ST-1", "period_qty_delta": qty}],
            },
        )
    if mode != "Manual Verified Summary":
        if mode == "Policy Enforced":
            rt.frappe.session.user = "comm@test.local"
            rt.ipc_service.record_policy_enforced_attestation(
                "PROF-ST", exception_reference="EXC-ST-01"
            )
            rt.frappe.session.user = "finance@test.local"
            rt.ipc_service.record_policy_enforced_attestation(
                "PROF-ST", exception_reference="EXC-ST-01"
            )
        _activate_assisted(
            rt,
            mode=mode,
            openings=[
                {
                    "rule_code": code,
                    "summary_bucket": bucket,
                    "opening_cum_amount": opening_stockpile if code == "10" else amount,
                }
                for code, bucket, amount in _openings()
            ],
        )
        rt.frappe.session.user = "qs@test.local"
    return {"ipc0": ipc0}


def _approve(rt, doc, *, source="IPC Calculation"):
    rt.frappe.session.user = "qs@test.local"
    if source == "IPC Calculation":
        rt.ipc_service.submit_ipc_for_certification(doc.name)
    else:
        rt.ipc_service.submit_contract_certificate(doc.name)
    rt.frappe.session.user = "finance@test.local"
    rt.ipc_service.verify_ipc_finance(source, doc.name)
    rt.frappe.session.user = "pm@test.local"
    if source == "IPC Calculation":
        rt.ipc_service.record_consultant_certification(doc.name, certification_basis="Internal Only")
    else:
        rt.ipc_service.record_contract_consultant_certification(doc.name, certification_basis="Internal Only")
    # Finance re-verifies the final effective content after the consultant path.
    rt.frappe.session.user = "finance@test.local"
    rt.ipc_service.verify_ipc_finance(source, doc.name)
    rt.frappe.session.user = "comm@test.local"
    if source == "IPC Calculation":
        return rt.ipc_service.approve_ipc_commercial(doc.name)
    return rt.ipc_service.approve_contract_certificate_commercial(doc.name)


def _approve_manual(rt, doc, overrides):
    rt.frappe.session.user = "qs@test.local"
    rt.ipc_service.submit_ipc_for_certification(doc.name)
    rt.frappe.session.user = "finance@test.local"
    rt.ipc_service.verify_ipc_finance("IPC Calculation", doc.name)
    rt.frappe.session.user = "pm@test.local"
    rt.ipc_service.record_consultant_certification(
        doc.name,
        certification_basis="Internal Only",
        summary_overrides=[
            {"component_type": comp, "owner_certified_amount": amount, "approved_amount": amount}
            for comp, amount in overrides.items()
        ],
    )
    rt.frappe.session.user = "finance@test.local"
    rt.ipc_service.verify_ipc_finance("IPC Calculation", doc.name)
    rt.frappe.session.user = "comm@test.local"
    return rt.ipc_service.approve_ipc_commercial(doc.name)


def _summary(doc):
    return {row.component_type: row for row in (doc.financial_summary or ())}


def _period(doc, component):
    return _dec(_summary(doc)[component].approved_amount)


def _cum(doc, component):
    return _dec(_summary(doc)[component].cumulative_current_amount)


class TestSlice3BWalkthrough(unittest.TestCase):
    def test_4_2_every_component_through_production_entry_points(self):
        with _runtime() as rt:
            _seed_assisted_standalone(rt)
            rt.frappe.session.user = "qs@test.local"
            ipc1 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST",
                "2026-01-02",
                "2026-02-28",
                cutoff_date="2026-02-28",
                deduction_inputs={"10": {"cum_amount": "10000"}, "20": {"cum_amount": "5000"}},
            )
            self.assertEqual(ipc1.deduction_calculation_mode_snapshot, "Policy Assisted")
            self.assertTrue(ipc1.deduction_schedule_hash)
            self.assertEqual(len(ipc1.deduction_lines), 7)
            ipc1 = _approve(rt, ipc1)
            self.assertEqual(ipc1.status, "Commercial Approved")

            expected1 = {
                "Gross Certified Work (Original)": "100000",
                "Gross Certified Value (Total)": "100000",
                "Stockpiled Materials (Net)": "10000",
                "Materials Price Differences": "5000",
                "VAT Added": "16100",
                "VAT Withheld": "3220",
                "Advance Recovery": "15000",
                "Initial Retention": "5000",
                "Final Retention": "5000",
                "Insurance / Social Insurance": "1150",
                "Tax Withholding": "1150",
                "Approved Net Payable": "100580",
            }
            for comp, amount in expected1.items():
                self.assertEqual(_period(ipc1, comp), _dec(amount), f"IPC-001 period {comp}")
            self.assertEqual(_dec(ipc1.approved_net_payable), Decimal("100580"))
            self.assertEqual(_cum(ipc1, "Stockpiled Materials (Net)"), Decimal("10000"))
            self.assertEqual(_cum(ipc1, "Advance Recovery"), Decimal("75000"))
            self.assertEqual(_cum(ipc1, "Insurance / Social Insurance"), Decimal("5150"))

            # Audited system/Owner/approved lines are signed and preserved.
            stock_line = next(line for line in ipc1.deduction_lines if line.rule_code == "10")
            audit = json.loads(stock_line.audit_json)
            self.assertEqual({e["role"] for e in audit["lines"]}, {"System", "Owner", "Approved"})
            self.assertTrue(audit["signed_sha256"])
            self.assertEqual(audit["lines"][1]["actor"], "pm@test.local")
            self.assertEqual(audit["lines"][2]["actor"], "comm@test.local")

            # IPC-002 consumes the 10k stockpile down to 4k: a signed -6k movement.
            rt.env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-ST-2",
                    "boq_header": "BOQ-ST",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-03-31",
                    "period_cutoff_date": "2026-03-31",
                    "qs_accepted_on": "2026-03-31 10:00:00",
                    "lines": [{"name": "PM-ST-2-L1", "boq_item": "ITEM-ST-1", "period_qty_delta": "120"}],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc2 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST",
                "2026-03-01",
                "2026-03-31",
                cutoff_date="2026-03-31",
                deduction_inputs={
                    "10": {"cum_amount": "4000"},
                    "20": {"cum_amount": "5000"},
                    "70": {"period_amount": "-2000"},
                },
            )
            ipc2 = _approve(rt, ipc2)
            expected2 = {
                "Gross Certified Work (Original)": "120000",
                "Stockpiled Materials (Net)": "-6000",
                "Materials Price Differences": "0",
                "VAT Added": "15960",
                "VAT Withheld": "3192",
                "Advance Recovery": "18000",
                "Initial Retention": "6000",
                "Final Retention": "6000",
                "Insurance / Social Insurance": "1140",
                "Tax Withholding": "1140",
                "Other Deductions / Additions": "-2000",
                "Approved Net Payable": "92488",
            }
            for comp, amount in expected2.items():
                self.assertEqual(_period(ipc2, comp), _dec(amount), f"IPC-002 period {comp}")
            self.assertEqual(_dec(ipc2.approved_net_payable), Decimal("92488"))
            self.assertEqual(_cum(ipc2, "Stockpiled Materials (Net)"), Decimal("4000"))
            self.assertEqual(_cum(ipc2, "Advance Recovery"), Decimal("93000"))

    def test_cutover_parity_passes_then_forward_assisted(self):
        with _runtime() as rt:
            _seed_assisted_standalone(rt, mode="Manual Verified Summary")
            # One locked manual certificate matching §4.2.
            rt.frappe.session.user = "qs@test.local"
            ipc1 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST", "2026-01-02", "2026-02-28", cutoff_date="2026-02-28"
            )
            ipc1 = _approve_manual(
                rt,
                ipc1,
                {
                    "Stockpiled Materials (Net)": "10000",
                    "Materials Price Differences": "5000",
                    "VAT Added": "16100",
                    "VAT Withheld": "3220",
                    "Advance Recovery": "15000",
                    "Initial Retention": "5000",
                    "Final Retention": "5000",
                    "Insurance / Social Insurance": "1150",
                    "Tax Withholding": "1150",
                },
            )
            self.assertEqual(ipc1.status, "Commercial Approved")

            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            profile.deduction_calculation_mode = "Policy Assisted"
            with rt.ipc_service._profile_transition_context(profile.name):
                profile.save()
            rt.frappe.session.user = "comm@test.local"
            cut = rt.ipc_service.record_deduction_cutover(
                "PROF-ST",
                cutover_reference="CUT-ST-PARITY",
                cutover_date="2026-03-01",
                source_mode="Manual",
                openings=[
                    {"rule_code": code, "summary_bucket": bucket, "opening_cum_amount": amount}
                    for code, bucket, amount in _cum_openings(ipc1)
                ],
            )
            rt.frappe.session.user = "finance@test.local"
            # The real certificate needs a reference shadow bound to its approved hash;
            # one additional explicit shadow period satisfies the two-period gate.
            shadow = [
                {
                    "certificate": ipc1.name,
                    "approved_snapshot_sha256": ipc1.approved_snapshot_sha256,
                    "period_start": "2026-01-02",
                    "period_end": "2026-02-28",
                    "sequence_no": 1,
                    "manual_inputs": {
                        "10": {"cum_amount": "10000"},
                        "20": {"cum_amount": "5000"},
                    },
                    "prior_rule_cum": {code: amount for code, _bucket, amount in _openings()},
                },
                _shadow_entry(
                    rt,
                    period_start="2026-03-01",
                    period_end="2026-03-31",
                    sequence_no=2,
                    cum_work="620000",
                    period_work="120000",
                    prior_work="500000",
                    prior_taxable="515000",
                    manual_inputs={
                        "10": {"cum_amount": "4000"},
                        "20": {"cum_amount": "5000"},
                        "70": {"period_amount": "-2000"},
                    },
                    prior_rule_cum={
                        "10": "10000",
                        "20": "5000",
                        "30": "75000",
                        "40": "25000",
                        "50": "25000",
                        "60": "5150",
                        "70": "0",
                    },
                ),
            ]
            cut = rt.ipc_service.verify_deduction_cutover(cut.name, reference_shadow=shadow)
            self.assertEqual(cut.status, "Finance Verified")
            rt.frappe.session.user = "comm@test.local"
            result = rt.ipc_service.attempt_assisted_deduction_activation("PROF-ST", cutover_name=cut.name)
            self.assertTrue(result["activated"])
            self.assertEqual(result["parity"]["checked"], 2)
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            self.assertEqual(profile.deduction_parity_status, "Passed")
            self.assertEqual(profile.deduction_calculation_mode, "Policy Assisted")

            # Forward certificate is now driven by the schedule.
            rt.env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-ST-2",
                    "boq_header": "BOQ-ST",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-03-31",
                    "period_cutoff_date": "2026-03-31",
                    "qs_accepted_on": "2026-03-31 10:00:00",
                    "lines": [{"name": "PM-ST-2-L1", "boq_item": "ITEM-ST-1", "period_qty_delta": "120"}],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc2 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST",
                "2026-03-01",
                "2026-03-31",
                cutoff_date="2026-03-31",
                deduction_inputs={
                    "10": {"cum_amount": "4000"},
                    "20": {"cum_amount": "5000"},
                    "70": {"period_amount": "-2000"},
                },
            )
            self.assertEqual(_period(ipc2, "Stockpiled Materials (Net)"), Decimal("-6000"))
            self.assertEqual(_period(ipc2, "Advance Recovery"), Decimal("18000"))
            self.assertEqual(_dec(ipc2.approved_net_payable), Decimal("92488"))

    def test_parity_failure_recovers_to_manual_and_preserves_history(self):
        with _runtime() as rt:
            _seed_assisted_standalone(rt, mode="Manual Verified Summary")
            rt.frappe.session.user = "qs@test.local"
            ipc1 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST", "2026-01-02", "2026-02-28", cutoff_date="2026-02-28"
            )
            ipc1 = _approve(rt, ipc1)
            approved_hash = ipc1.approved_snapshot_sha256
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            profile.deduction_calculation_mode = "Policy Assisted"
            with rt.ipc_service._profile_transition_context(profile.name):
                profile.save()
            rt.frappe.session.user = "comm@test.local"
            # An unbalanced opening split is rejected at Finance verification, before any
            # activation can consume it.
            bad_openings = [
                {
                    "rule_code": code,
                    "summary_bucket": bucket,
                    "opening_cum_amount": ("0" if code == "30" else amount),
                }
                for code, bucket, amount in _cum_openings(ipc1)
            ]
            bad_cut = rt.ipc_service.record_deduction_cutover(
                "PROF-ST",
                cutover_reference="CUT-ST-BAD",
                cutover_date="2026-03-01",
                source_mode="Manual",
                openings=bad_openings,
            )
            rt.frappe.session.user = "finance@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.verify_deduction_cutover(bad_cut.name, reference_shadow=_default_shadow(rt))
            self.assertEqual(rt.frappe.get_doc("Contract Deduction Cutover", bad_cut.name).status, "Draft")

            # A correctly split cutover with a deliberately wrong reference shadow passes
            # Finance verification but fails the two-period parity gate.
            rt.frappe.session.user = "comm@test.local"
            cut = rt.ipc_service.record_deduction_cutover(
                "PROF-ST",
                cutover_reference="CUT-ST-BAD-SHADOW",
                cutover_date="2026-03-01",
                source_mode="Manual",
                openings=[
                    {"rule_code": code, "summary_bucket": bucket, "opening_cum_amount": amount}
                    for code, bucket, amount in _cum_openings(ipc1)
                ],
            )
            wrong_shadow = _default_shadow(rt)
            wrong_shadow[0]["component_period"]["Advance Recovery"] = "-1"
            wrong_shadow[0]["prior_rule_cum"] = {code: amount for code, _bucket, amount in _openings()}
            rt.frappe.session.user = "finance@test.local"
            cut = rt.ipc_service.verify_deduction_cutover(cut.name, reference_shadow=wrong_shadow)
            rt.frappe.session.user = "comm@test.local"
            result = rt.ipc_service.attempt_assisted_deduction_activation("PROF-ST", cutover_name=cut.name)
            self.assertFalse(result["activated"])
            self.assertFalse(result["parity"]["passed"])
            self.assertTrue(any(m["component"] == "Advance Recovery" for m in result["parity"]["mismatches"]))
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            self.assertEqual(profile.deduction_calculation_mode, "Manual Verified Summary")
            self.assertEqual(profile.deduction_parity_status, "Failed")
            # Approved historical record and its hash are untouched.
            ipc1_after = rt.frappe.get_doc("IPC Calculation", ipc1.name)
            self.assertEqual(ipc1_after.status, "Commercial Approved")
            self.assertEqual(ipc1_after.approved_snapshot_sha256, approved_hash)
            self.assertFalse(ipc1_after.deduction_lines)

    def test_cutover_parity_two_consecutive_certificates(self):
        with _runtime() as rt:
            _seed_assisted_standalone(rt, mode="Manual Verified Summary")
            overrides_1 = {
                "Stockpiled Materials (Net)": "10000",
                "Materials Price Differences": "5000",
                "VAT Added": "16100",
                "VAT Withheld": "3220",
                "Advance Recovery": "15000",
                "Initial Retention": "5000",
                "Final Retention": "5000",
                "Insurance / Social Insurance": "1150",
                "Tax Withholding": "1150",
            }
            overrides_2 = {
                "Stockpiled Materials (Net)": "-6000",
                "VAT Added": "15960",
                "VAT Withheld": "3192",
                "Advance Recovery": "18000",
                "Initial Retention": "6000",
                "Final Retention": "6000",
                "Insurance / Social Insurance": "1140",
                "Tax Withholding": "1140",
                "Other Deductions / Additions": "-2000",
            }
            rt.frappe.session.user = "qs@test.local"
            ipc1 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST", "2026-01-02", "2026-02-28", cutoff_date="2026-02-28"
            )
            ipc1 = _approve_manual(rt, ipc1, overrides_1)
            rt.env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-ST-2",
                    "boq_header": "BOQ-ST",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-03-31",
                    "period_cutoff_date": "2026-03-31",
                    "qs_accepted_on": "2026-03-31 10:00:00",
                    "lines": [{"name": "PM-ST-2-L1", "boq_item": "ITEM-ST-1", "period_qty_delta": "120"}],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc2 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST", "2026-03-01", "2026-03-31", cutoff_date="2026-03-31"
            )
            ipc2 = _approve_manual(rt, ipc2, overrides_2)
            self.assertEqual(_dec(ipc2.approved_net_payable), Decimal("92488"))

            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            profile.deduction_calculation_mode = "Policy Assisted"
            with rt.ipc_service._profile_transition_context(profile.name):
                profile.save()
            rt.frappe.session.user = "comm@test.local"
            cut = rt.ipc_service.record_deduction_cutover(
                "PROF-ST",
                cutover_reference="CUT-ST-TWO",
                cutover_date="2026-04-01",
                source_mode="Manual",
                openings=[
                    {"rule_code": code, "summary_bucket": bucket, "opening_cum_amount": amount}
                    for code, bucket, amount in _cum_openings(ipc2)
                ],
            )
            rt.frappe.session.user = "finance@test.local"
            shadow = [
                {
                    "certificate": ipc1.name,
                    "approved_snapshot_sha256": ipc1.approved_snapshot_sha256,
                    "period_start": "2026-01-02",
                    "period_end": "2026-02-28",
                    "sequence_no": 1,
                    "manual_inputs": {
                        "10": {"cum_amount": "10000"},
                        "20": {"cum_amount": "5000"},
                    },
                    "prior_rule_cum": {code: amount for code, _bucket, amount in _openings()},
                },
                {
                    "certificate": ipc2.name,
                    "approved_snapshot_sha256": ipc2.approved_snapshot_sha256,
                    "period_start": "2026-03-01",
                    "period_end": "2026-03-31",
                    "sequence_no": 2,
                    "manual_inputs": {
                        "10": {"cum_amount": "4000"},
                        "20": {"cum_amount": "5000"},
                        "70": {"period_amount": "-2000"},
                    },
                    "prior_rule_cum": {code: amount for code, _bucket, amount in _cum_openings(ipc1)},
                },
            ]
            rt.ipc_service.verify_deduction_cutover(cut.name, reference_shadow=shadow)
            rt.frappe.session.user = "comm@test.local"
            result = rt.ipc_service.attempt_assisted_deduction_activation("PROF-ST", cutover_name=cut.name)
            self.assertTrue(result["activated"])
            self.assertEqual(result["parity"]["checked"], 2)
            self.assertEqual(result["parity"]["mismatches"], [])

    def test_consolidated_contract_certificate_applies_rules_once(self):
        with _runtime() as rt:
            slice2c._seed_contract_boq_and_ipcc1(rt)
            env = rt.env
            _seed_deduction_types(env, ["ADV", "INIT-RET", "FINAL-RET"])
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-SA")
            rules = [r for r in _rules() if r["rule_code"] in ("30", "40", "50")]
            for rule in rules:
                rule["opening_cum_amount"] = "0"
                if rule["rule_code"] == "30":
                    rule["cap_amount"] = "6000"
            profile.set("deduction_rules", rules)
            profile.deduction_calculation_mode = "Policy Assisted"
            with rt.ipc_service._profile_transition_context(profile.name):
                profile.save()
            # Cutover openings from the approved IPPC-001 summary.
            prev = rt.frappe.get_doc("IPC Contract Certificate", "IPCC-PROJ-NM-CTR-NM-001")
            summary = _summary(prev)
            openings = [
                {
                    "rule_code": "30",
                    "summary_bucket": "Advance Recovery",
                    "opening_cum_amount": summary["Advance Recovery"].cumulative_current_amount,
                },
                {
                    "rule_code": "40",
                    "summary_bucket": "Initial Retention",
                    "opening_cum_amount": summary["Initial Retention"].cumulative_current_amount,
                },
                {
                    "rule_code": "50",
                    "summary_bucket": "Final Retention",
                    "opening_cum_amount": summary["Final Retention"].cumulative_current_amount,
                },
            ]
            rt.frappe.session.user = "comm@test.local"
            cut = rt.ipc_service.record_deduction_cutover(
                "PROF-SA",
                cutover_reference="CUT-CT-01",
                cutover_date="2026-03-01",
                source_mode="Manual",
                openings=openings,
            )
            synthetic = rt.ipc_deductions.evaluate_deduction_schedule(
                rules=[(r.as_dict() if callable(getattr(r, "as_dict", None)) else dict(r)) for r in rules],
                period_start="2026-03-01",
                period_end="2026-03-31",
                sequence_no=2,
                contract_value="100000",
                cum_work_total="60000",
                period_work_total="20000",
                prior_cum_work_total="40000",
                prior_rule_cum={row["rule_code"]: row["opening_cum_amount"] for row in openings},
                opening_rule_cum={row["rule_code"]: row["opening_cum_amount"] for row in openings},
                prior_taxable_base="40000",
                prices_include_vat=False,
                vat_rate_pct="5",
                vat_withholding_regime="Full Employer Withholding (100%)",
                precision=2,
            )
            shadow = [
                {
                    "certificate": prev.name,
                    "approved_snapshot_sha256": prev.approved_snapshot_sha256,
                    "period_start": "2026-01-02",
                    "period_end": "2026-02-28",
                    "sequence_no": 1,
                    "manual_inputs": {},
                    "prior_rule_cum": {"30": "0", "40": "0", "50": "0"},
                },
                {
                    "certificate": "",
                    "commercial_profile": "PROF-SA",
                    "contract_reference": profile.get("contract_reference") or "",
                    "boq_header": profile.get("boq_header") or "",
                    "schedule_hash": rt.ipc_service.compute_rule_schedule_sha256_v2(
                        [(r.as_dict() if callable(getattr(r, "as_dict", None)) else dict(r)) for r in rules]
                    ),
                    "period_start": "2026-03-01",
                    "period_end": "2026-03-31",
                    "sequence_no": 2,
                    "contract_value": "100000",
                    "prices_include_vat": 0,
                    "vat_rate_pct": "5",
                    "vat_withholding_regime": "Full Employer Withholding (100%)",
                    "tax_withholding_pct": "",
                    "cum_work_total": "60000",
                    "period_work_total": "20000",
                    "prior_cum_work_total": "40000",
                    "prior_taxable_base": "40000",
                    "manual_inputs": {},
                    "prior_rule_cum": {row["rule_code"]: row["opening_cum_amount"] for row in openings},
                    "component_period": {
                        **{
                            comp: str(amount)
                            for comp, amount in synthetic["component_period_approved"].items()
                        },
                        **{
                            comp: "0"
                            for comp, _direction in rt.ipc_engine.FINANCIAL_COMPONENT_SPECS
                            if comp
                            not in (
                                "Gross Certified Work (Original)",
                                "Gross Certified Work (Variations)",
                                "Gross Certified Value (Total)",
                                "Approved Net Payable",
                            )
                            and comp not in synthetic["component_period_approved"]
                        },
                    },
                    "net_payable": str(synthetic["approved_net_payable"]),
                    "taxable_base_period": str(synthetic["taxable_base_period"]),
                },
            ]
            rt.frappe.session.user = "finance@test.local"
            cut = rt.ipc_service.verify_deduction_cutover(cut.name, reference_shadow=shadow)
            rt.frappe.session.user = "comm@test.local"
            # The 2C fixture's manual certificate recovers 15% of *period* work while this
            # schedule is cumulative, so two-period parity correctly rejects it. This test
            # exercises consolidated rule application; activation governance is covered by
            # the dedicated cutover/parity tests.
            _force_activate_for_fixture(rt, "PROF-SA", cut, shadow)
            for hdr, code, qty in (("BOQ-SA", "SA", "10"), ("BOQ-TA", "TA", "5")):
                env.insert_raw(
                    "Progress Measurement",
                    {
                        "name": f"PM-{code}-2",
                        "boq_header": hdr,
                        "project": "PROJ-NM",
                        "status": "Accepted",
                        "measurement_type": "Period Measurement",
                        "measurement_date": "2026-03-31",
                        "period_cutoff_date": "2026-03-31",
                        "qs_accepted_on": "2026-03-31 10:00:00",
                        "lines": [
                            {"name": f"PM-{code}-2-L1", "boq_item": f"ITEM-{code}-1", "period_qty_delta": qty}
                        ],
                    },
                )
            rt.frappe.session.user = "qs@test.local"
            cert2 = rt.ipc_service.prepare_contract_certificate(
                ["BOQ-SA", "BOQ-TA"],
                "2026-03-01",
                "2026-03-31",
                cutoff_date="2026-03-31",
                lead_boq_header="BOQ-SA",
                contract_reference="CTR-NM",
            )
            self.assertEqual(cert2.deduction_calculation_mode_snapshot, "Policy Assisted")
            self.assertTrue(cert2.deduction_lines)
            # Combined cumulative work 50,000 at 15% = 7,500, capped once at 6,000;
            # prior 3,750 -> period 2,250. Per-header application would have doubled the cap.
            self.assertEqual(_period(cert2, "Advance Recovery"), Decimal("2250"))
            self.assertEqual(_period(cert2, "Initial Retention"), Decimal("1250"))
            self.assertEqual(_period(cert2, "Final Retention"), Decimal("2500"))
            self.assertEqual(_period(cert2, "VAT Added"), Decimal("625"))
            self.assertEqual(_period(cert2, "VAT Withheld"), Decimal("625"))
            self.assertEqual(_dec(cert2.approved_net_payable), Decimal("6500"))

            # The consolidated Workbench save path re-runs the schedule instead of freezing
            # the legacy manual summary branch.
            rt.frappe.session.user = "qs@test.local"
            payload = rt.ipc_api.save_ipc_workbench_overrides(
                doctype="IPC Contract Certificate",
                docname=cert2.name,
                item_overrides={},
                deduction_inputs={},
            )
            self.assertTrue(payload["deduction_lines"])
            self.assertEqual(payload["header"]["deduction_calculation_mode"], "Policy Assisted")
            self.assertEqual(len(payload["deduction_rules"]), 3)

    def test_intra_period_vat_segments_through_service(self):
        with _runtime() as rt:
            _seed_assisted_standalone(rt)
            rt.frappe.session.user = "finance@test.local"
            rt.ipc_service.record_finance_vat_review(
                "PROF-ST",
                reference="FIN-VAT-2026-02",
                vat_segments=[
                    {
                        "period_start": "2026-01-02",
                        "period_end": "2026-01-31",
                        "base_amount": "60000",
                        "vat_rate_pct": "14",
                    },
                    {
                        "period_start": "2026-02-01",
                        "period_end": "2026-02-28",
                        "base_amount": "55000",
                        "vat_rate_pct": "5",
                    },
                ],
            )
            rt.frappe.session.user = "qs@test.local"
            ipc1 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST",
                "2026-01-02",
                "2026-02-28",
                cutoff_date="2026-02-28",
                deduction_inputs={"10": {"cum_amount": "10000"}, "20": {"cum_amount": "5000"}},
            )
            self.assertEqual(_period(ipc1, "VAT Added"), Decimal("11150"))
            self.assertEqual(_period(ipc1, "Tax Withholding"), Decimal("1150"))
            # The dated, Finance-approved segments are frozen on the certificate.
            self.assertTrue(ipc1.vat_segments_hash)
            self.assertIn("2026-01-31", ipc1.vat_segments_snapshot)

            # An undated or gapped segment set is rejected at review time.
            rt.frappe.session.user = "finance@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.record_finance_vat_review(
                    "PROF-ST",
                    reference="FIN-VAT-BAD",
                    vat_segments=[
                        {"base_amount": "60000", "vat_rate_pct": "14"},
                    ],
                )
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.record_finance_vat_review(
                    "PROF-ST",
                    reference="FIN-VAT-GAP",
                    vat_segments=[
                        {
                            "period_start": "2026-01-02",
                            "period_end": "2026-01-15",
                            "base_amount": "60000",
                            "vat_rate_pct": "14",
                        },
                        {
                            "period_start": "2026-02-01",
                            "period_end": "2026-02-28",
                            "base_amount": "55000",
                            "vat_rate_pct": "5",
                        },
                    ],
                )

    def test_policy_enforced_override_blocked_and_assisted_override_audited(self):
        with _runtime() as rt:
            _seed_assisted_standalone(rt, mode="Policy Enforced")
            rt.frappe.session.user = "qs@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.prepare_ipc_calculation(
                    "BOQ-ST",
                    "2026-01-02",
                    "2026-02-28",
                    cutoff_date="2026-02-28",
                    deduction_inputs={"10": {"cum_amount": "10000"}, "20": {"cum_amount": "5000"}},
                    deduction_overrides={
                        "30": {
                            "owner_cum_amount": "70000",
                            "approved_cum_amount": "70000",
                            "variance_reason_code": "Other",
                            "variance_reason": "Manual",
                            "supporting_evidence": "EXC-ST-01",
                        }
                    },
                )
            # Record the two distinct attestations against the exact rule/amount/period.
            rt.frappe.session.user = "comm@test.local"
            rt.ipc_service.record_deduction_exception(
                "PROF-ST",
                rule_code="30",
                period_start="2026-01-02",
                period_end="2026-02-28",
                system_cum_amount="75000",
                approved_cum_amount="70000",
                reference="EXC-ST-01",
                supporting_evidence="Owner letter EXC-ST-01",
            )
            rt.frappe.session.user = "finance@test.local"
            rt.ipc_service.record_deduction_exception(
                "PROF-ST",
                rule_code="30",
                period_start="2026-01-02",
                period_end="2026-02-28",
                system_cum_amount="75000",
                approved_cum_amount="70000",
                reference="EXC-ST-01",
                supporting_evidence="Owner letter EXC-ST-01",
            )
            rt.frappe.session.user = "qs@test.local"
            ipc1 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST",
                "2026-01-02",
                "2026-02-28",
                cutoff_date="2026-02-28",
                deduction_inputs={"10": {"cum_amount": "10000"}, "20": {"cum_amount": "5000"}},
                deduction_overrides={
                    "30": {
                        "owner_cum_amount": "70000",
                        "approved_cum_amount": "70000",
                        "variance_reason_code": "Other",
                        "variance_reason": "Approved exception",
                        "supporting_evidence": "Owner letter EXC-ST-01",
                    }
                },
            )
            line = next(l for l in ipc1.deduction_lines if l.rule_code == "30")
            self.assertEqual(_dec(line.approved_cum_amount), Decimal("70000"))
            self.assertEqual(_dec(line.variance_amount), Decimal("-5000"))
            self.assertEqual(line.supporting_evidence, "Owner letter EXC-ST-01")

            # A bare caller-supplied exception code is never accepted.
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.prepare_ipc_calculation(
                    "BOQ-ST",
                    "2026-03-01",
                    "2026-03-31",
                    cutoff_date="2026-03-31",
                    deduction_overrides={
                        "30": {
                            "owner_cum_amount": "80000",
                            "approved_cum_amount": "80000",
                            "variance_reason_code": "Other",
                            "variance_reason": "Bare code",
                            "supporting_evidence": "none",
                        }
                    },
                    enforced_exceptions=["30"],
                )

    def test_prior_sequence_race_blocks_second_draft(self):
        with _runtime() as rt:
            _seed_assisted_standalone(rt)
            rt.frappe.session.user = "qs@test.local"
            rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST",
                "2026-01-02",
                "2026-02-28",
                cutoff_date="2026-02-28",
                deduction_inputs={"10": {"cum_amount": "10000"}, "20": {"cum_amount": "5000"}},
            )
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.prepare_ipc_calculation(
                    "BOQ-ST",
                    "2026-01-02",
                    "2026-02-28",
                    cutoff_date="2026-02-28",
                    deduction_inputs={"10": {"cum_amount": "10000"}, "20": {"cum_amount": "5000"}},
                )

    def test_workbench_assisted_recompute_invalidates_finance(self):
        with _runtime() as rt:
            _seed_assisted_standalone(rt)
            rt.frappe.session.user = "qs@test.local"
            ipc1 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST",
                "2026-01-02",
                "2026-02-28",
                cutoff_date="2026-02-28",
                deduction_inputs={"10": {"cum_amount": "10000"}, "20": {"cum_amount": "5000"}},
            )
            rt.ipc_service.submit_ipc_for_certification(ipc1.name)
            rt.frappe.session.user = "finance@test.local"
            ipc1 = rt.ipc_service.verify_ipc_finance("IPC Calculation", ipc1.name)
            self.assertTrue(ipc1.finance_verification_hash)
            rt.frappe.session.user = "qs@test.local"
            payload = rt.ipc_api.save_ipc_workbench_overrides(
                doctype="IPC Calculation",
                docname=ipc1.name,
                deduction_inputs={"10": {"cum_amount": "12000"}, "20": {"cum_amount": "5000"}},
            )
            self.assertFalse(payload["header"]["finance_verification_hash"])
            self.assertEqual(_dec(payload["financial_summary"][3]["approved_amount"]), Decimal("12000"))

    def test_negative_supply_base_service_creates_pending_carry(self):
        with _runtime() as rt:
            _seed_assisted_standalone(rt, opening_stockpile="10000", with_period=False)
            rt.frappe.session.user = "qs@test.local"
            ipc1 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST",
                "2026-01-02",
                "2026-02-28",
                cutoff_date="2026-02-28",
                deduction_inputs={"10": {"cum_amount": "0"}, "20": {"cum_amount": "0"}},
            )
            self.assertEqual(ipc1.negative_supply_route, "Pending Reconciliation")
            # Draft preparation never creates a carry.
            self.assertEqual(
                len(rt.frappe.get_all("IPC Negative Supply Carry", filters={"status": "Pending"})),
                0,
            )
            rt.frappe.session.user = "qs@test.local"
            rt.ipc_service.submit_ipc_for_certification(ipc1.name)
            rt.frappe.session.user = "finance@test.local"
            rt.ipc_service.verify_ipc_finance("IPC Calculation", ipc1.name)
            rt.frappe.session.user = "pm@test.local"
            rt.ipc_service.record_consultant_certification(ipc1.name, certification_basis="Internal Only")
            rt.frappe.session.user = "finance@test.local"
            rt.ipc_service.verify_ipc_finance("IPC Calculation", ipc1.name)
            ipc1 = rt.frappe.get_doc("IPC Calculation", ipc1.name)
            if ipc1.status == "Pending Reconciliation":
                rt.frappe.session.user = "qs@test.local"
                rt.ipc_service.record_negative_reconciliation_stamp(ipc1.name, "QS")
            rt.frappe.session.user = "comm@test.local"
            ipc1 = rt.ipc_service.approve_ipc_commercial(ipc1.name)
            carries = rt.frappe.get_all("IPC Negative Supply Carry", filters={"status": "Pending"})
            self.assertEqual(len(carries), 1)
            self.assertEqual(_dec(carries[0]["carry_amount"]), Decimal("-10000"))
            self.assertEqual(carries[0]["source_certificate"], ipc1.name)
            self.assertTrue(carries[0]["finance_reviewed_by"])
            self.assertTrue(carries[0]["source_approved_snapshot_sha256"])

    def test_regime_change_requires_finance_review(self):
        with _runtime() as rt:
            _seed_assisted_standalone(rt)
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            profile.vat_regime = "Law 157/2025 Existing (36% x 14%)"
            with self.assertRaises(rt.frappe.ValidationError):
                profile.save()
            # A prior profile Finance stamp cannot authorise a later VAT change.
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            profile.vat_regime = "Law 157/2025 Existing (36% x 14%)"
            profile.finance_reviewed_by = "finance@test.local"
            profile.finance_reviewed_on = "2026-02-01 10:00:00"
            with self.assertRaises(rt.frappe.PermissionError):
                profile.save()
            rt.frappe.session.user = "finance@test.local"
            rt.ipc_service.record_finance_vat_review(
                "PROF-ST",
                reference="FIN-VAT-REGIME-01",
                vat_regime="Law 157/2025 Existing (36% x 14%)",
            )
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            self.assertEqual(profile.vat_regime, "Law 157/2025 Existing (36% x 14%)")
            self.assertTrue(profile.vat_review_hash)
            # A later rate edit without a fresh review is rejected.
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            profile.vat_rate_pct = "15"
            with self.assertRaises(rt.frappe.ValidationError):
                profile.save()

    def test_template_clone_into_draft_profile(self):
        with _runtime() as rt:
            env = rt.env
            slice2c._seed_roles_and_master(env)
            _seed_deduction_types(env, ["ADV", "INIT-RET"])
            env.insert_raw(
                "BOQ Header",
                {"name": "BOQ-TPL", "title": "Template Works", "project": "PROJ-NM", "status": "Locked"},
            )
            env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-TPL",
                    "boq_header": "BOQ-TPL",
                    "project": "PROJ-NM",
                    "contract_reference": "CTR-TPL",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "deduction_mode": "none",
                    "deduction_calculation_mode": "Manual Verified Summary",
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "vat_rate_pct": "14",
                    "approval_state": "Draft",
                },
            )
            env.insert_raw(
                "Contract Deduction Template",
                {
                    "name": "TPL-GOV",
                    "template_name": "TPL-GOV",
                    "currency": "EGP",
                    "rules": [
                        {
                            "rule_code": "30",
                            "sequence": 30,
                            "deduction_type": "ADV",
                            "summary_bucket": "Advance Recovery",
                            "calculation_method": "Cumulative-to-Date Delta",
                            "trigger_cadence": "Every IPC (Automated)",
                            "formula_mode": "Percentage of Base",
                            "base_reference": "Cumulative Certified Work (Total)",
                            "rate_pct": "15",
                            "cap_amount_specified": 0,
                            "cap_amount": 0,
                            "principal_limit_specified": 1,
                            "principal_limit": "0",
                            "override_policy": "Policy Assisted",
                        },
                        {
                            "rule_code": "40",
                            "sequence": 40,
                            "deduction_type": "INIT-RET",
                            "summary_bucket": "Initial Retention",
                            "calculation_method": "Cumulative-to-Date Delta",
                            "trigger_cadence": "Every IPC (Automated)",
                            "formula_mode": "Percentage of Base",
                            "base_reference": "Cumulative Certified Work (Total)",
                            "rate_pct": "5",
                            "override_policy": "Policy Assisted",
                        },
                    ],
                },
            )
            rt.frappe.session.user = "comm@test.local"
            profile = rt.ipc_service.clone_deduction_template("PROF-TPL", "TPL-GOV")
            self.assertEqual(len(profile.deduction_rules), 2)
            self.assertEqual(profile.deduction_rules[0].rule_code, "30")
            self.assertEqual(_dec(profile.deduction_rules[1].rate_pct), Decimal("5"))
            # Presence flags survive template -> profile cloning: an unflagged zero cap stays
            # unbounded while a flagged zero principal limit stays an exact zero.
            cloned = profile.deduction_rules[0]
            self.assertEqual(cloned.cap_amount_specified, 0)
            self.assertEqual(cloned.cap_amount, 0)
            self.assertEqual(cloned.principal_limit_specified, 1)
            self.assertEqual(_dec(cloned.principal_limit), Decimal("0"))

    def test_legacy_and_assisted_hash_compatibility(self):
        with _runtime() as rt:
            slice2c._seed_standalone_boq_and_ipc1(rt)
            legacy = rt.frappe.get_doc("IPC Calculation", "IPC-BOQ-ST-001")
            self.assertFalse(legacy.deduction_lines)
            self.assertEqual(
                rt.ipc_service._compute_approved_snapshot_hash(legacy),
                legacy.approved_snapshot_sha256,
            )
            # The assisted path appends its lines only when present.
            with _runtime() as rt2:
                _seed_assisted_standalone(rt2)
                rt2.frappe.session.user = "qs@test.local"
                assisted = rt2.ipc_service.prepare_ipc_calculation(
                    "BOQ-ST",
                    "2026-01-02",
                    "2026-02-28",
                    cutoff_date="2026-02-28",
                    deduction_inputs={"10": {"cum_amount": "10000"}, "20": {"cum_amount": "5000"}},
                )
                self.assertTrue(assisted.deduction_lines)
                payload = {}
                rt2.ipc_service._append_deduction_snapshot_payload(payload, assisted)
                self.assertIn("deduction_lines", payload)


class TestSlice3BEngineRules(unittest.TestCase):
    def _run(self, rt, rules, **kwargs):
        params = {
            "period_start": "2026-01-01",
            "period_end": "2026-02-28",
            "sequence_no": 1,
            "contract_value": "1000000",
            "cum_work_total": "500000",
            "period_work_total": "100000",
            "prior_cum_work_total": "400000",
            "vat_rate_pct": "14",
            "precision": 2,
        }
        params.update(kwargs)
        return rt.ipc_deductions.evaluate_deduction_schedule(rules=rules, **params)

    def test_threshold_crossing_applies_final_eligible_slice(self):
        with _runtime() as rt:
            rules = [
                {
                    "rule_code": "T",
                    "sequence": 10,
                    "summary_bucket": "Commercial Adjustment",
                    "calculation_method": "Cumulative-to-Date Delta",
                    "trigger_cadence": "Threshold / Progress Window",
                    "formula_mode": "Percentage of Base",
                    "base_reference": "Cumulative Certified Work (Total)",
                    "rate_pct": "10",
                    "threshold_start_pct": "20",
                    "threshold_stop_pct": "40",
                    "threshold_apply_mode": "Excess Above Threshold",
                }
            ]
            # cum 500k on 1,000k = 50% progress; prior 30% means the 20%-40% slice is still open.
            result = self._run(rt, rules, prior_cum_work_total="300000")
            self.assertEqual(_dec(result["component_period"]["Commercial Adjustment"]), Decimal("20000"))

    def test_explicit_zero_cap_is_zero_and_blank_cap_unbounded(self):
        with _runtime() as rt:
            base = {
                "rule_code": "C",
                "sequence": 10,
                "summary_bucket": "Commercial Adjustment",
                "calculation_method": "Period Movement",
                "trigger_cadence": "Every IPC (Automated)",
                "formula_mode": "Percentage of Base",
                "base_reference": "Period Certified Work (Total)",
                "rate_pct": "10",
            }
            zero = self._run(rt, [{**base, "cap_amount": "0"}])
            unbounded = self._run(rt, [{**base, "cap_amount": ""}])
            self.assertEqual(_dec(zero["component_period"]["Commercial Adjustment"]), Decimal("0"))
            self.assertEqual(_dec(unbounded["component_period"]["Commercial Adjustment"]), Decimal("10000"))

    def test_persisted_zero_requires_presence_flag_for_exact_zero(self):
        with _runtime() as rt:
            base = {
                "rule_code": "C",
                "sequence": 10,
                "summary_bucket": "Commercial Adjustment",
                "calculation_method": "Period Movement",
                "trigger_cadence": "Every IPC (Automated)",
                "formula_mode": "Percentage of Base",
                "base_reference": "Period Certified Work (Total)",
                "rate_pct": "10",
            }
            blank = self._run(rt, [{**base, "cap_amount": 0.0}])
            unflagged = self._run(rt, [{**base, "cap_amount": 0.0, "cap_amount_specified": 0}])
            zero = self._run(rt, [{**base, "cap_amount": 0.0, "cap_amount_specified": 1}])
            positive = self._run(
                rt, [{**base, "cap_amount": 6000.0, "cap_amount_specified": 1}]
            )
            self.assertEqual(
                _dec(blank["component_period"]["Commercial Adjustment"]), Decimal("10000")
            )
            self.assertEqual(
                _dec(unflagged["component_period"]["Commercial Adjustment"]), Decimal("10000")
            )
            self.assertEqual(
                _dec(zero["component_period"]["Commercial Adjustment"]), Decimal("0")
            )
            self.assertEqual(
                _dec(positive["component_period"]["Commercial Adjustment"]), Decimal("6000")
            )

            pct_zero = self._run(
                rt,
                [
                    {
                        **base,
                        "cap_pct_of_contract": 0.0,
                        "cap_pct_of_contract_specified": 1,
                    }
                ],
            )
            pct_blank = self._run(rt, [{**base, "cap_pct_of_contract": 0.0}])
            self.assertEqual(
                _dec(pct_zero["component_period"]["Commercial Adjustment"]), Decimal("0")
            )
            self.assertEqual(
                _dec(pct_blank["component_period"]["Commercial Adjustment"]), Decimal("10000")
            )

            limit_zero = self._run(
                rt,
                [
                    {
                        **base,
                        "principal_limit": 0.0,
                        "principal_limit_specified": 1,
                    }
                ],
            )
            limit_blank = self._run(rt, [{**base, "principal_limit": 0.0}])
            self.assertEqual(
                _dec(limit_zero["component_period"]["Commercial Adjustment"]), Decimal("0")
            )
            self.assertEqual(
                _dec(limit_blank["component_period"]["Commercial Adjustment"]), Decimal("10000")
            )

    def test_schedule_hash_distinguishes_explicit_zero_but_preserves_legacy_values(self):
        with _runtime() as rt:
            base = {
                "rule_code": "C",
                "sequence": 10,
                "summary_bucket": "Commercial Adjustment",
                "calculation_method": "Period Movement",
                "trigger_cadence": "Every IPC (Automated)",
                "formula_mode": "Percentage of Base",
                "base_reference": "Period Certified Work (Total)",
                "rate_pct": "10",
            }
            blank_string = rt.ipc_service.compute_rule_schedule_sha256(
                [{**base, "cap_amount": ""}]
            )
            legacy_zero = rt.ipc_service.compute_rule_schedule_sha256(
                [{**base, "cap_amount": 0.0}]
            )
            explicit_zero = rt.ipc_service.compute_rule_schedule_sha256(
                [{**base, "cap_amount": 0.0, "cap_amount_specified": 1}]
            )
            legacy_positive = rt.ipc_service.compute_rule_schedule_sha256(
                [{**base, "cap_amount": 200000.0}]
            )
            positive_text = rt.ipc_service.compute_rule_schedule_sha256(
                [{**base, "cap_amount": "200000"}]
            )
            self.assertEqual(blank_string, legacy_zero)
            self.assertNotEqual(blank_string, explicit_zero)
            self.assertEqual(legacy_positive, positive_text)
            normalized_blank = rt.ipc_deductions.validate_deduction_schedule(
                [{**base, "cap_amount": 0.0, "cap_amount_specified": 0}],
                contract_value="1000000",
            )
            normalized_zero = rt.ipc_deductions.validate_deduction_schedule(
                [{**base, "cap_amount": 0.0, "cap_amount_specified": 1}],
                contract_value="1000000",
            )
            self.assertNotEqual(
                rt.ipc_service.compute_rule_schedule_sha256(normalized_blank),
                rt.ipc_service.compute_rule_schedule_sha256(normalized_zero),
            )
            snapshot = rt.ipc_service.schedule_to_snapshot_json(
                [{**base, "cap_amount": 0.0, "cap_amount_specified": 1}]
            )
            self.assertIn('"cap_amount": "0"', snapshot)
            blank_snapshot = rt.ipc_service.schedule_to_snapshot_json([{**base, "cap_amount": 0.0}])
            self.assertIn('"cap_amount": ""', blank_snapshot)

    def test_profile_validation_resolves_persisted_presence(self):
        with _runtime() as rt:
            rows = [
                {
                    "rule_code": "C",
                    "sequence": 10,
                    "summary_bucket": "Commercial Adjustment",
                    "calculation_method": "Period Movement",
                    "trigger_cadence": "Every IPC (Automated)",
                    "formula_mode": "Percentage of Base",
                    "base_reference": "Period Certified Work (Total)",
                    "rate_pct": "10",
                    "cap_amount": 0.0,
                    "cap_amount_specified": 0,
                    "cap_pct_of_contract": 0.0,
                    "cap_pct_of_contract_specified": 0,
                    "principal_limit": 0.0,
                    "principal_limit_specified": 0,
                }
            ]
            normalized = rt.ipc_deductions.validate_deduction_schedule(
                rows, contract_value="1000000"
            )
            self.assertIsNone(normalized[0]["cap_amount"])
            self.assertIsNone(normalized[0]["cap_pct_of_contract"])
            self.assertIsNone(normalized[0]["principal_limit"])
            rows[0].update(
                {
                    "cap_amount_specified": 1,
                    "cap_pct_of_contract_specified": 1,
                    "principal_limit_specified": 1,
                }
            )
            normalized = rt.ipc_deductions.validate_deduction_schedule(
                rows, contract_value="1000000"
            )
            self.assertEqual(normalized[0]["cap_amount"], Decimal("0"))
            self.assertEqual(normalized[0]["cap_pct_of_contract"], Decimal("0"))
            self.assertEqual(normalized[0]["principal_limit"], Decimal("0"))

    def test_prior_taxable_base_trusts_versioned_zero_and_falls_back_legacy(self):
        with _runtime() as rt:
            summary = {
                "Gross Certified Value (Total)": Decimal("1000"),
                "Stockpiled Materials (Net)": Decimal("250"),
                "Materials Price Differences": Decimal("50"),
            }
            versioned_zero = {
                "deduction_engine_version": rt.ipc_service.DEDUCTION_RULE_VERSION,
                "taxable_base_cum_snapshot": 0,
            }
            self.assertEqual(
                rt.ipc_service._prior_taxable_base(versioned_zero, summary), Decimal("0")
            )
            legacy_zero = {
                "deduction_engine_version": None,
                "taxable_base_cum_snapshot": 0,
            }
            self.assertEqual(
                rt.ipc_service._prior_taxable_base(legacy_zero, summary), Decimal("1300")
            )
            legacy_nonzero = {
                "deduction_engine_version": "",
                "taxable_base_cum_snapshot": "123.45",
            }
            self.assertEqual(
                rt.ipc_service._prior_taxable_base(legacy_nonzero, summary), Decimal("123.45")
            )

    def test_skipped_and_repeated_periodic_events(self):
        with _runtime() as rt:
            rules = [
                {
                    "rule_code": "P",
                    "sequence": 10,
                    "summary_bucket": "Penalty / Liquidated Damages",
                    "calculation_method": "Period Movement",
                    "trigger_cadence": "Periodic / Scheduled",
                    "formula_mode": "Fixed Amount Per Trigger",
                    "fixed_amount": "1000",
                    "interval_ipcs": 2,
                    "opening_cum_amount": "0",
                }
            ]
            skipped = self._run(rt, rules, sequence_no=1, prior_rule_cum={"P": "0"})
            self.assertEqual(_dec(skipped["component_period"]["Penalty / Liquidated Damages"]), Decimal("0"))
            fired = self._run(rt, rules, sequence_no=2, prior_rule_cum={"P": "0"})
            self.assertEqual(_dec(fired["component_period"]["Penalty / Liquidated Damages"]), Decimal("1000"))
            repeated = self._run(
                rt,
                rules,
                sequence_no=2,
                prior_rule_cum={"P": "1000"},
                consumed_occurrences={"P:2026-02-28"},
            )
            self.assertEqual(_dec(repeated["component_period"]["Penalty / Liquidated Damages"]), Decimal("0"))

    def test_effective_dating_and_inclusive_vat(self):
        with _runtime() as rt:
            rules = [
                {
                    "rule_code": "D",
                    "sequence": 10,
                    "summary_bucket": "Commercial Adjustment",
                    "calculation_method": "Period Movement",
                    "trigger_cadence": "Every IPC (Automated)",
                    "formula_mode": "Percentage of Base",
                    "base_reference": "Period Certified Work (Total)",
                    "rate_pct": "10",
                    "effective_from": "2026-03-01",
                }
            ]
            inactive = self._run(rt, rules)
            self.assertEqual(_dec(inactive["component_period"]["Commercial Adjustment"]), Decimal("0"))
            inclusive = self._run(
                rt,
                [{**rules[0], "effective_from": ""}],
                prices_include_vat=True,
                vat_rate_pct="14",
            )
            self.assertEqual(_dec(inclusive["component_period"]["VAT Added"]), Decimal("0"))
            # Intra-period VAT change: two segments cover the same taxable base.
            changed = self._run(
                rt,
                [{**rules[0], "effective_from": ""}],
                period_work_total="115000",
                prior_cum_work_total="400000",
                cum_work_total="500000",
                prior_taxable_base="385000",
                vat_segments=[
                    {
                        "period_start": "2026-01-01",
                        "period_end": "2026-01-31",
                        "base_amount": "60000",
                        "vat_rate_pct": "14",
                        "finance_approved_by": "finance@test.local",
                        "finance_approved_on": "2026-02-01 10:00:00",
                    },
                    {
                        "period_start": "2026-02-01",
                        "period_end": "2026-02-28",
                        "base_amount": "55000",
                        "vat_rate_pct": "5",
                        "finance_approved_by": "finance@test.local",
                        "finance_approved_on": "2026-02-01 10:00:00",
                    },
                ],
            )
            self.assertEqual(_dec(changed["component_period"]["VAT Added"]), Decimal("11150"))

    def test_negative_deduction_delta_routes_without_reducing_bucket(self):
        with _runtime() as rt:
            rules = [
                {
                    "rule_code": "IR",
                    "sequence": 10,
                    "summary_bucket": "Initial Retention",
                    "calculation_method": "Cumulative-to-Date Delta",
                    "trigger_cadence": "Every IPC (Automated)",
                    "formula_mode": "Percentage of Base",
                    "base_reference": "Cumulative Certified Work (Total)",
                    "rate_pct": "5",
                    "opening_cum_amount": "30000",
                }
            ]
            result = self._run(
                rt,
                rules,
                cum_work_total="400000",
                period_work_total="0",
                prior_cum_work_total="400000",
                prior_rule_cum={"IR": "30000"},
            )
            self.assertEqual(_dec(result["component_period"]["Initial Retention"]), Decimal("0"))
            self.assertTrue(result["negative_deduction_routes"])

    def test_negative_supply_base_creates_once_only_carry(self):
        with _runtime() as rt:
            rules = [
                {
                    "rule_code": "10",
                    "sequence": 10,
                    "summary_bucket": "Stockpiled Materials (Net)",
                    "calculation_method": "Cumulative-to-Date Delta",
                    "trigger_cadence": "Manual / Event-Driven",
                    "formula_mode": "Manual Verified",
                    "affects_taxable_base": 1,
                    "opening_cum_amount": "10000",
                }
            ]
            negative = self._run(
                rt,
                rules,
                period_work_total="0",
                prior_cum_work_total="500000",
                cum_work_total="500000",
                prior_taxable_base="510000",
                manual_inputs={"10": {"cum_amount": "0"}},
            )
            self.assertEqual(negative["negative_supply_route"], "Pending Reconciliation")
            self.assertEqual(len(negative["pending_carry"]), 1)
            carry = negative["pending_carry"][0]
            self.assertEqual(_dec(carry["carry_amount"]), Decimal("-10000"))
            # The next positive period can consume the carry once.
            recovered = self._run(
                rt,
                rules,
                period_work_total="20000",
                prior_cum_work_total="500000",
                cum_work_total="520000",
                prior_taxable_base="510000",
                manual_inputs={"10": {"cum_amount": "0"}},
                supply_carry_amount="-10000",
                supply_carry_vat_rate_pct="5",
            )
            self.assertEqual(_dec(recovered["supply_carry_applied"]), Decimal("-10000"))
            # 10,000 at 14% less the 10,000 carry at its frozen 5% regime = 900.
            self.assertEqual(_dec(recovered["component_period"]["VAT Added"]), Decimal("900"))

    def test_prior_sequence_reuses_occurrence_and_slabs(self):
        with _runtime() as rt:
            rules = [
                {
                    "rule_code": "S",
                    "sequence": 10,
                    "summary_bucket": "Commercial Adjustment",
                    "calculation_method": "Cumulative-to-Date Delta",
                    "trigger_cadence": "Every IPC (Automated)",
                    "formula_mode": "Tiered / Slab %",
                    "base_reference": "Cumulative Certified Work (Total)",
                    "slabs_json": json.dumps(
                        [
                            {"from_pct": 0, "to_pct": 20, "rate_pct": 0},
                            {"from_pct": 20, "to_pct": 80, "rate_pct": 20},
                        ]
                    ),
                    "opening_cum_amount": "0",
                }
            ]
            result = self._run(
                rt, rules, contract_value="1000000", cum_work_total="500000", period_work_total="100000"
            )
            # 20%-50% band = 30% of 1,000,000 = 300,000 * 20% = 60,000.
            self.assertEqual(_dec(result["component_period"]["Commercial Adjustment"]), Decimal("60000"))
            retry = self._run(
                rt,
                rules,
                contract_value="1000000",
                cum_work_total="500000",
                period_work_total="100000",
                prior_rule_cum={"S": "60000"},
            )
            self.assertEqual(_dec(retry["component_period"]["Commercial Adjustment"]), Decimal("0"))


if __name__ == "__main__":
    unittest.main()
