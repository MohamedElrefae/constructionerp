"""Slice 3B remediation regressions: governed activation, parity, carry lifecycle, overrides.

These cases fail on the pre-remediation checkout:
* assisted mode was inferred from ``mode + non-empty rules``;
* parity passed with 0/1 certificates and ignored net/zero rows;
* a legacy summary bucket was copied into every rule that shared it;
* the cutover/carry DocTypes were ``pass`` and writable;
* carries were created during draft preparation and chosen as the latest Pending;
* approved-only overrides skipped reason/evidence and caller-supplied exception codes
  were trusted;
* VAT segments had no dates/coverage and could be changed under an old Finance stamp.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("slice3b_base", HERE / "test_ipc_slice_3b_offline.py")
slice3b = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(slice3b)

_runtime = slice3b._runtime
_DictObj = slice3b._DictObj
_dec = slice3b._dec


def _engine_rule(**overrides):
    rule = {
        "rule_code": "R",
        "sequence": 10,
        "deduction_type": "DED",
        "summary_bucket": "Initial Retention",
        "calculation_method": "Cumulative-to-Date Delta",
        "trigger_cadence": "Every IPC (Automated)",
        "formula_mode": "Percentage of Base",
        "base_reference": "Cumulative Certified Work (Total)",
        "rate_pct": "5",
        "opening_cum_amount": "0",
        "override_policy": "Policy Assisted",
    }
    rule.update(overrides)
    return rule


def _approve_negative(rt, doc):
    """Submit/verify/consult/QS-stamp/approve a negative-base certificate."""
    rt.frappe.session.user = "qs@test.local"
    rt.ipc_service.submit_ipc_for_certification(doc.name)
    rt.frappe.session.user = "finance@test.local"
    rt.ipc_service.verify_ipc_finance("IPC Calculation", doc.name)
    rt.frappe.session.user = "pm@test.local"
    rt.ipc_service.record_consultant_certification(doc.name, certification_basis="Internal Only")
    rt.frappe.session.user = "finance@test.local"
    rt.ipc_service.verify_ipc_finance("IPC Calculation", doc.name)
    fresh = rt.frappe.get_doc("IPC Calculation", doc.name)
    if fresh.status == "Pending Reconciliation":
        rt.frappe.session.user = "qs@test.local"
        rt.ipc_service.record_negative_reconciliation_stamp(fresh.name, "QS")
    rt.frappe.session.user = "comm@test.local"
    return rt.ipc_service.approve_ipc_commercial(fresh.name)


class TestGovernedActivation(unittest.TestCase):
    def test_direct_assisted_save_and_normal_activation_do_not_bypass_cutover(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt, mode="Manual Verified Summary")
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            profile.deduction_calculation_mode = "Policy Assisted"
            # A direct save on an Active profile cannot switch calculation mode.
            with self.assertRaises(rt.frappe.PermissionError):
                profile.save()
            self.assertEqual(
                rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST").deduction_calculation_mode,
                "Manual Verified Summary",
            )
            # Even a mode set under the governed transition is not "active" until the
            # Finance cutover, binding and two-period parity have all passed.
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            profile.deduction_calculation_mode = "Policy Assisted"
            with rt.ipc_service._profile_transition_context(profile.name):
                profile.save()
            self.assertFalse(
                rt.ipc_service._is_assisted_deductions(
                    rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
                )
            )
            rt.frappe.session.user = "comm@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.activate_commercial_profile("PROF-ST")

    def test_foreign_cutover_name_is_rejected(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt, mode="Manual Verified Summary")
            env = rt.env
            env.insert_raw(
                "BOQ Header",
                {"name": "BOQ-OTHER", "title": "Other", "project": "PROJ-NM", "status": "Locked"},
            )
            env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-OTHER",
                    "boq_header": "BOQ-OTHER",
                    "project": "PROJ-NM",
                    "contract_reference": "CTR-OTHER",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "deduction_mode": "none",
                    "deduction_calculation_mode": "Policy Assisted",
                    "prices_include_vat": 0,
                    "vat_rate_pct": "14",
                    "vat_withholding_applies": 1,
                    "vat_regime": "Law 157/2025 General (14%)",
                    "vat_withholding_regime": "Government Direct Remittance (20% of VAT)",
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "approval_state": "Active",
                    "deduction_rules": [
                        {**rule, "override_policy": "Policy Assisted"} for rule in slice3b._rules()
                    ],
                },
            )
            rt.frappe.session.user = "comm@test.local"
            cut = rt.ipc_service.record_deduction_cutover(
                "PROF-ST",
                cutover_reference="CUT-FOREIGN",
                cutover_date="2026-01-02",
                source_mode="Manual",
                openings=[
                    {"rule_code": c, "summary_bucket": b, "opening_cum_amount": a}
                    for c, b, a in slice3b._openings()
                ],
            )
            rt.frappe.session.user = "finance@test.local"
            rt.ipc_service.verify_deduction_cutover(cut.name, reference_shadow=slice3b._default_shadow(rt))
            rt.frappe.session.user = "comm@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.attempt_assisted_deduction_activation("PROF-OTHER", cutover_name=cut.name)

    def test_cutover_and_carry_doctypes_block_direct_writes(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt, mode="Manual Verified Summary")
            rt.frappe.session.user = "comm@test.local"
            with self.assertRaises(rt.frappe.PermissionError):
                rt.frappe.get_doc(
                    {
                        "doctype": "Contract Deduction Cutover",
                        "boq_header": "BOQ-ST",
                        "commercial_profile": "PROF-ST",
                        "cutover_reference": "DIRECT-1",
                        "cutover_date": "2026-01-02",
                        "source_mode": "Manual",
                        "status": "Finance Verified",
                        "openings": [],
                    }
                ).insert()
            with self.assertRaises(rt.frappe.PermissionError):
                rt.frappe.get_doc(
                    {
                        "doctype": "IPC Negative Supply Carry",
                        "source_certificate_type": "IPC Calculation",
                        "source_certificate": "X",
                        "commercial_profile": "PROF-ST",
                        "carry_amount": "-1000",
                        "status": "Pending",
                    }
                ).insert()


class TestParityGate(unittest.TestCase):
    def test_zero_or_one_period_never_passes_and_zero_rows_and_net_are_compared(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt, mode="Manual Verified Summary")
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            openings = {c: a for c, _b, a in slice3b._openings()}
            empty = rt.ipc_service.run_deduction_cutover_parity(profile, openings)
            self.assertFalse(empty["passed"])
            self.assertEqual(empty["checked"], 0)

            shadow = slice3b._default_shadow(rt)
            good = rt.ipc_service.run_deduction_cutover_parity(profile, openings, reference_shadow=shadow)
            self.assertTrue(good["passed"], good)
            self.assertEqual(good["checked"], 2)

            # A zero row that silently drifts is a parity failure.
            bad_zero = [dict(entry) for entry in shadow]
            bad_zero[0] = {
                **bad_zero[0],
                "component_period": {
                    **bad_zero[0]["component_period"],
                    "Penalty / Liquidated Damages": "1",
                },
            }
            drifted = rt.ipc_service.run_deduction_cutover_parity(
                profile, openings, reference_shadow=bad_zero
            )
            self.assertFalse(drifted["passed"])
            self.assertTrue(
                any(m["component"] == "Penalty / Liquidated Damages" for m in drifted["mismatches"])
            )

            # Approved Net Payable is part of the gate, not only component rows.
            bad_net = [dict(entry) for entry in shadow]
            bad_net[0] = {**bad_net[0], "net_payable": "100581"}
            net_fail = rt.ipc_service.run_deduction_cutover_parity(
                profile, openings, reference_shadow=bad_net
            )
            self.assertFalse(net_fail["passed"])
            self.assertTrue(any(m["component"] == "Approved Net Payable" for m in net_fail["mismatches"]))

    def test_two_rules_sharing_a_bucket_use_the_split_openings(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt, mode="Manual Verified Summary")
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            rules = [
                _engine_rule(rule_code="40A", summary_bucket="Initial Retention"),
                _engine_rule(rule_code="40B", summary_bucket="Initial Retention"),
            ]
            prev = _DictObj(
                {
                    "name": "LEGACY",
                    "doctype": "IPC Calculation",
                    "is_opening_baseline": 0,
                    "financial_summary": [
                        {
                            "component_type": "Initial Retention",
                            "approved_amount": "0",
                            "cumulative_current_amount": "5000",
                        }
                    ],
                }
            )
            prior = rt.ipc_service._prior_rule_cum(prev, {"40A": "3000", "40B": "2000"}, rules)
            self.assertEqual(_dec(prior["40A"]), Decimal("3000"))
            self.assertEqual(_dec(prior["40B"]), Decimal("2000"))
            # The legacy summary bucket is never copied wholesale into each rule.
            self.assertNotEqual(_dec(prior["40A"]), Decimal("5000"))
            self.assertNotEqual(_dec(prior["40B"]), Decimal("5000"))

    def test_first_post_cutover_certificate_uses_the_approved_shared_bucket_split(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt, mode="Manual Verified Summary")
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            rules = [
                _engine_rule(rule_code="40A", sequence=40, rate_pct="2.5"),
                _engine_rule(rule_code="40B", sequence=41, rate_pct="2.5"),
            ]
            profile.set("deduction_rules", rules)
            profile.deduction_calculation_mode = "Policy Assisted"
            with rt.ipc_service._profile_transition_context(profile.name):
                profile.save()
            split = {"40A": "12000", "40B": "8000"}
            rt.frappe.session.user = "comm@test.local"
            cut = rt.ipc_service.record_deduction_cutover(
                "PROF-ST",
                cutover_reference="CUT-SPLIT-GOOD",
                cutover_date="2026-01-02",
                source_mode="Manual",
                openings=[
                    {
                        "rule_code": code,
                        "summary_bucket": "Initial Retention",
                        "opening_cum_amount": amount,
                    }
                    for code, amount in split.items()
                ],
            )
            shadow = [
                slice3b._shadow_entry(
                    rt,
                    period_start="2026-01-02",
                    period_end="2026-02-28",
                    sequence_no=1,
                    cum_work="500000",
                    period_work="100000",
                    prior_work="400000",
                    prior_taxable="400000",
                    manual_inputs={},
                    openings=split,
                ),
                slice3b._shadow_entry(
                    rt,
                    period_start="2026-03-01",
                    period_end="2026-03-31",
                    sequence_no=2,
                    cum_work="620000",
                    period_work="120000",
                    prior_work="500000",
                    prior_taxable="500000",
                    manual_inputs={},
                    openings=split,
                    prior_rule_cum={
                        "40A": "12500",
                        "40B": "12500",
                    },
                ),
            ]
            rt.frappe.session.user = "finance@test.local"
            rt.ipc_service.verify_deduction_cutover(cut.name, reference_shadow=shadow)
            rt.frappe.session.user = "comm@test.local"
            result = rt.ipc_service.attempt_assisted_deduction_activation("PROF-ST", cutover_name=cut.name)
            self.assertTrue(result["activated"], result)

            rt.frappe.session.user = "qs@test.local"
            ipc1 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST", "2026-01-02", "2026-02-28", cutoff_date="2026-02-28"
            )
            lines = {l.rule_code: l for l in ipc1.deduction_lines}
            self.assertEqual(_dec(lines["40A"].prior_approved_cum_amount), Decimal("12000"))
            self.assertEqual(_dec(lines["40B"].prior_approved_cum_amount), Decimal("8000"))
            self.assertEqual(_dec(lines["40A"].period_approved_amount), Decimal("500"))
            self.assertEqual(_dec(lines["40B"].period_approved_amount), Decimal("4500"))
            summary = {r.component_type: r for r in ipc1.financial_summary}
            self.assertEqual(_dec(summary["Initial Retention"].approved_amount), Decimal("5000"))

    def test_unbalanced_multi_rule_opening_split_is_rejected(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt, mode="Manual Verified Summary")
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            profile.set(
                "deduction_rules",
                [
                    _engine_rule(rule_code="40A", sequence=40, summary_bucket="Initial Retention"),
                    _engine_rule(rule_code="40B", sequence=41, summary_bucket="Initial Retention"),
                ],
            )
            with rt.ipc_service._profile_transition_context(profile.name):
                profile.save()
            rt.frappe.session.user = "comm@test.local"
            cut = rt.ipc_service.record_deduction_cutover(
                "PROF-ST",
                cutover_reference="CUT-SPLIT-BAD",
                cutover_date="2026-01-02",
                source_mode="Manual",
                openings=[
                    {"rule_code": "40A", "summary_bucket": "Initial Retention", "opening_cum_amount": "1000"},
                    {"rule_code": "40B", "summary_bucket": "Initial Retention", "opening_cum_amount": "1000"},
                ],
            )
            rt.frappe.session.user = "finance@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.verify_deduction_cutover(cut.name)


class TestOccurrenceIdentity(unittest.TestCase):
    def test_occurrence_is_reused_across_the_full_approved_chain(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt)
            periods = [
                ("PM-3B-1", "2026-01-02", "2026-02-28", "100"),
                ("PM-3B-2", "2026-03-01", "2026-03-31", "10"),
                ("PM-3B-3", "2026-04-01", "2026-04-30", "10"),
            ]
            rt.env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-3B-X2",
                    "boq_header": "BOQ-ST",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-03-31",
                    "period_cutoff_date": "2026-03-31",
                    "qs_accepted_on": "2026-03-31 10:00:00",
                    "lines": [{"name": "PM-3B-X2-L1", "boq_item": "ITEM-ST-1", "period_qty_delta": "10"}],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc1 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST",
                "2026-01-02",
                "2026-02-28",
                cutoff_date="2026-02-28",
                deduction_inputs={
                    "10": {"cum_amount": "10000"},
                    "20": {"cum_amount": "5000"},
                    "70": {"period_amount": "-2000", "occurrence_key": "UTIL-ONCE"},
                },
            )
            ipc1 = slice3b._approve(rt, ipc1)
            line = next(l for l in ipc1.deduction_lines if l.rule_code == "70")
            self.assertEqual(_dec(line.period_approved_amount), Decimal("-2000"))

            # IPC-002 does not fire the event; its skipped line must not erase the identity.
            rt.frappe.session.user = "qs@test.local"
            ipc2 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST",
                "2026-03-01",
                "2026-03-31",
                cutoff_date="2026-03-31",
                deduction_inputs={"10": {"cum_amount": "10000"}, "20": {"cum_amount": "5000"}},
            )
            ipc2 = slice3b._approve(rt, ipc2)

            rt.env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-3B-3",
                    "boq_header": "BOQ-ST",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-04-30",
                    "period_cutoff_date": "2026-04-30",
                    "qs_accepted_on": "2026-04-30 10:00:00",
                    "lines": [{"name": "PM-3B-3-L1", "boq_item": "ITEM-ST-1", "period_qty_delta": "10"}],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc3 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST",
                "2026-04-01",
                "2026-04-30",
                cutoff_date="2026-04-30",
                deduction_inputs={
                    "10": {"cum_amount": "10000"},
                    "20": {"cum_amount": "5000"},
                    "70": {"period_amount": "-2000", "occurrence_key": "UTIL-ONCE"},
                },
            )
            reused = next(l for l in ipc3.deduction_lines if l.rule_code == "70")
            self.assertEqual(reused.occurrence_state, "Reused")
            self.assertEqual(_dec(reused.period_approved_amount), Decimal("0"))


class TestOverrideAndVatBinding(unittest.TestCase):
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

    def test_approved_only_override_requires_reason_and_evidence(self):
        with _runtime() as rt:
            rules = [_engine_rule()]
            with self.assertRaises(rt.ipc_deductions.IPCValidationError):
                self._run(
                    rt,
                    rules,
                    overrides={"R": {"approved_cum_amount": "30000"}},
                )
            with self.assertRaises(rt.ipc_deductions.IPCValidationError):
                self._run(
                    rt,
                    rules,
                    overrides={
                        "R": {
                            "approved_cum_amount": "30000",
                            "variance_reason_code": "Other",
                            "variance_reason": "Owner approved",
                        }
                    },
                )
            result = self._run(
                rt,
                rules,
                overrides={
                    "R": {
                        "approved_cum_amount": "30000",
                        "variance_reason_code": "Other",
                        "variance_reason": "Owner approved",
                        "supporting_evidence": "EVD-1",
                    }
                },
            )
            line = result["lines"][0]
            self.assertEqual(_dec(line["approved_cum_amount"]), Decimal("30000"))
            self.assertEqual(line["supporting_evidence"], "EVD-1")

    def test_bare_exception_code_and_unbound_attestation_are_rejected(self):
        with _runtime() as rt:
            rules = [_engine_rule(override_policy="Policy Enforced")]
            override = {
                "owner_cum_amount": "30000",
                "approved_cum_amount": "30000",
                "variance_reason_code": "Other",
                "variance_reason": "Exception",
                "supporting_evidence": "EVD-1",
            }
            with self.assertRaises(rt.ipc_deductions.IPCValidationError):
                self._run(rt, rules, overrides={"R": override}, enforced_exceptions=["R"])
            bad = {
                "rule_code": "R",
                "period_start": "2026-01-01",
                "period_end": "2026-02-28",
                "schedule_hash": "x",
                "system_cum_amount": "25000",
                "approved_cum_amount": "25000",  # stale: the override asks for 30000
                "commercial_approved_by": "comm@test.local",
                "commercial_approved_on": "2026-01-01 10:00:00",
                "finance_approved_by": "finance@test.local",
                "finance_approved_on": "2026-01-01 10:00:00",
                "reference": "EXC-1",
                "supporting_evidence": "EVD-1",
            }
            bad["attestation_hash"] = rt.ipc_deductions.compute_override_attestation_sha256(bad)
            with self.assertRaises(rt.ipc_deductions.IPCValidationError):
                self._run(rt, rules, overrides={"R": override}, enforced_exceptions={"R": bad})

    def test_vat_segments_require_dates_coverage_and_rates(self):
        with _runtime() as rt:
            rules = [_engine_rule()]
            base = {"period_start": "2026-01-01", "period_end": "2026-02-28"}
            with self.assertRaises(rt.ipc_deductions.IPCValidationError):
                self._run(
                    rt,
                    rules,
                    vat_segments=[{"base_amount": "115000", "vat_rate_pct": "14"}],
                )
            with self.assertRaises(rt.ipc_deductions.IPCValidationError):
                self._run(
                    rt,
                    rules,
                    vat_segments=[
                        {
                            **base,
                            "period_end": "2026-01-31",
                            "base_amount": "60000",
                            "vat_rate_pct": "14",
                            "finance_approved_by": "finance@test.local",
                            "finance_approved_on": "2026-02-01",
                        },
                        {
                            **base,
                            "period_start": "2026-02-02",
                            "base_amount": "55000",
                            "vat_rate_pct": "5",
                            "finance_approved_by": "finance@test.local",
                            "finance_approved_on": "2026-02-01",
                        },
                    ],
                )
            with self.assertRaises(rt.ipc_deductions.IPCValidationError):
                self._run(
                    rt,
                    rules,
                    vat_segments=[
                        {
                            **base,
                            "base_amount": "115000",
                            "vat_rate_pct": "101",
                            "finance_approved_by": "finance@test.local",
                            "finance_approved_on": "2026-02-01",
                        }
                    ],
                )


class TestCarryProductionItinerary(unittest.TestCase):
    def test_carry_is_reviewed_after_approval_and_consumed_once_across_certificates(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt, opening_stockpile="10000", with_period=False)
            rt.frappe.session.user = "qs@test.local"
            ipc1 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST",
                "2026-01-02",
                "2026-02-28",
                cutoff_date="2026-02-28",
                deduction_inputs={"10": {"cum_amount": "0"}},
            )
            self.assertEqual(ipc1.negative_supply_route, "Pending Reconciliation")
            self.assertEqual(
                len(rt.frappe.get_all("IPC Negative Supply Carry", filters={"status": "Pending"})),
                0,
            )
            ipc1 = _approve_negative(rt, ipc1)
            carries = rt.frappe.get_all(
                "IPC Negative Supply Carry",
                filters={"status": "Pending"},
                fields=["name", "carry_amount", "source_certificate", "source_approved_snapshot_sha256"],
            )
            self.assertEqual(len(carries), 1)
            first = carries[0]
            self.assertEqual(_dec(first["carry_amount"]), Decimal("-10000"))
            self.assertEqual(first["source_certificate"], ipc1.name)
            self.assertTrue(first["source_approved_snapshot_sha256"])

            for name, start, end, qty in (
                ("PM-ST-2", "2026-03-01", "2026-03-31", "5"),
                ("PM-ST-3", "2026-04-01", "2026-04-30", "5"),
            ):
                rt.env.insert_raw(
                    "Progress Measurement",
                    {
                        "name": name,
                        "boq_header": "BOQ-ST",
                        "project": "PROJ-NM",
                        "status": "Accepted",
                        "measurement_type": "Period Measurement",
                        "measurement_date": end,
                        "period_cutoff_date": end,
                        "qs_accepted_on": f"{end} 10:00:00",
                        "lines": [{"name": f"{name}-L1", "boq_item": "ITEM-ST-1", "period_qty_delta": qty}],
                    },
                )
                rt.frappe.session.user = "qs@test.local"
                doc = rt.ipc_service.prepare_ipc_calculation(
                    "BOQ-ST",
                    start,
                    end,
                    cutoff_date=end,
                    deduction_inputs={"10": {"cum_amount": "0"}},
                )
                if name == "PM-ST-2":
                    # Still negative after applying -10,000: consume once and carry -5,000.
                    self.assertEqual(_dec(doc.taxable_base_period_effective_snapshot), Decimal("-5000"))
                    self.assertEqual(doc.negative_supply_carry, first["name"])
                    doc = _approve_negative(rt, doc)
                    old = rt.frappe.get_doc("IPC Negative Supply Carry", first["name"])
                    self.assertEqual(old.status, "Consumed")
                    self.assertEqual(old.consumed_by_certificate, doc.name)
                    pending = rt.frappe.get_all(
                        "IPC Negative Supply Carry",
                        filters={"status": "Pending"},
                        fields=["name", "carry_amount", "source_certificate"],
                    )
                    self.assertEqual(len(pending), 1)
                    self.assertEqual(_dec(pending[0]["carry_amount"]), Decimal("-5000"))
                    self.assertEqual(pending[0]["source_certificate"], doc.name)
                    second = pending[0]
                else:
                    # The residual carry clears the period exactly once; no new carry.
                    self.assertEqual(_dec(doc.taxable_base_period_effective_snapshot), Decimal("0"))
                    self.assertEqual(doc.negative_supply_carry, second["name"])
                    doc = _approve_negative(rt, doc)
                    bridge = rt.ipc_engine.compute_ipc_invoice_bridge_totals(
                        doc.financial_summary,
                        d03_invoice_base_amount=doc.get("negative_supply_carry_amount_snapshot"),
                    )
                    self.assertEqual(bridge["approved_net_payable"], _dec(doc.approved_net_payable))
                    self.assertEqual(
                        bridge["expected_invoice_net_before_vat"],
                        _dec(doc.taxable_base_period_effective_snapshot),
                    )
                    old = rt.frappe.get_doc("IPC Negative Supply Carry", second["name"])
                    self.assertEqual(old.status, "Consumed")
                    self.assertEqual(
                        rt.frappe.get_all("IPC Negative Supply Carry", filters={"status": "Pending"}),
                        [],
                    )
                    summary = {row.component_type: row for row in doc.financial_summary}
                    self.assertEqual(_dec(summary["VAT Added"].approved_amount), Decimal("0"))
                    self.assertEqual(_dec(summary["Tax Withholding"].approved_amount), Decimal("0"))

    def test_stale_or_tampered_carry_is_not_selected(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt, opening_stockpile="10000", with_period=False)
            rt.frappe.session.user = "qs@test.local"
            ipc1 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST",
                "2026-01-02",
                "2026-02-28",
                cutoff_date="2026-02-28",
                deduction_inputs={"10": {"cum_amount": "0"}},
            )
            ipc1 = _approve_negative(rt, ipc1)
            carry = rt.frappe.get_doc(
                "IPC Negative Supply Carry",
                rt.frappe.get_all("IPC Negative Supply Carry", pluck="name")[0],
            )
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            # A tampered amount breaks the source approval binding.
            with rt.ipc_service._negative_carry_transition_context(carry.name):
                carry.carry_amount = "-9999"
                with self.assertRaises(rt.frappe.PermissionError):
                    carry.save()
            # Cross-profile selection is refused.
            rt.env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-OTHER2",
                    "boq_header": "BOQ-ST",
                    "project": "PROJ-NM",
                    "contract_reference": "CTR-OTHER2",
                    "currency": "EGP",
                    "deduction_mode": "none",
                    "deduction_calculation_mode": "Manual Verified Summary",
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "vat_rate_pct": "14",
                    "approval_state": "Active",
                },
            )
            other = rt.frappe.get_doc("Contract Commercial Profile", "PROF-OTHER2")
            self.assertIsNone(rt.ipc_service._pending_negative_supply_carry(other))
            self.assertIsNotNone(
                rt.ipc_service._pending_negative_supply_carry(profile, period_start="2026-03-01")
            )


if __name__ == "__main__":
    unittest.main()
