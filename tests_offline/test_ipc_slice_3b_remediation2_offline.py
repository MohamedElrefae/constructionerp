"""Slice 3B cross-slice remediation: D-03 versioning, parity binding, Policy Enforced.

These regressions cover the findings raised against the first 3B remediation:

* the invoice bridge must keep the historical settlement meaning of a manual
  ``Tax Adjustment / Reference`` row while treating only an explicit snapshot-bound D-03
  carry as pre-VAT invoice base (no double deduction of negative stockpile/price movements);
* a Finance reference shadow is strictly bound to scope, two consecutive periods, canonical
  rows with explicit zeroes, carry-forward and a frozen signed hash;
* Policy Enforced mode has a real governed attestation flow instead of protected fields no
  code writes;
* the D-03 carry binding validates the signed residual and original tax treatment, verifies
  the actual source hash, and fails closed instead of silently dropping a broken carry.
"""

from __future__ import annotations

import importlib.util
import json
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec3b = importlib.util.spec_from_file_location("slice3b_base2", HERE / "test_ipc_slice_3b_offline.py")
slice3b = importlib.util.module_from_spec(_spec3b)
assert _spec3b.loader is not None
_spec3b.loader.exec_module(slice3b)
_spec3a = importlib.util.spec_from_file_location(
    "slice3a_settlement_base2", HERE / "test_ipc_slice_3a_settlement_offline.py"
)
slice3a = importlib.util.module_from_spec(_spec3a)
assert _spec3a.loader is not None
_spec3a.loader.exec_module(slice3a)
_specrem = importlib.util.spec_from_file_location(
    "slice3b_remediation_base2", HERE / "test_ipc_slice_3b_remediation_offline.py"
)
remediation = importlib.util.module_from_spec(_specrem)
assert _specrem.loader is not None
_specrem.loader.exec_module(remediation)

_runtime = slice3b._runtime
_DictObj = slice3b._DictObj
_dec = slice3b._dec


def _summary_row(component, amount, direction=None):
    return _DictObj(
        {
            "component_type": component,
            "direction": direction or "",
            "approved_amount": str(amount),
        }
    )


def _cert_with_summary(rows, *, carry_snapshot=None, taxable=None):
    data = {"financial_summary": [_summary_row(*row) for row in rows]}
    if carry_snapshot is not None:
        data["negative_supply_carry_amount_snapshot"] = str(carry_snapshot)
    if taxable is not None:
        data["taxable_base_period_effective_snapshot"] = str(taxable)
    return _DictObj(data)


def _bridge(rt, doc):
    return rt.ipc_engine.compute_ipc_invoice_bridge_totals(
        doc.financial_summary,
        d03_invoice_base_amount=doc.get("negative_supply_carry_amount_snapshot")
        if doc.get("negative_supply_carry_amount_snapshot") not in (None, "")
        else None,
    )


def _make_sales_invoice(rt, doc):
    totals = _bridge(rt, doc)
    grand = Decimal(str(totals["expected_invoice_grand_total"]))
    advance_amount = Decimal(str(totals["advance_recovery"]))
    data = {
        "doctype": "Sales Invoice",
        "posting_date": "2026-04-02",
        "company": doc.company,
        "customer": doc.customer,
        "currency": doc.currency,
        "project": doc.project,
        "grand_total": str(grand),
        "net_total": str(totals["expected_invoice_net_before_vat"]),
        "total_taxes_and_charges": str(totals["vat_added"]),
        "disable_rounded_total": 1,
        "is_ipc_invoice": 1,
        "outstanding_amount": str(grand - advance_amount),
        "total_advance": str(advance_amount),
        "items": [
            {
                "item_code": "IPC-CONTRACT-WORKS",
                "qty": 1,
                "rate": str(totals["expected_invoice_net_before_vat"]),
                "amount": str(totals["expected_invoice_net_before_vat"]),
            }
        ],
        "ipc_summary": [
            {
                "source_certificate_type": doc.doctype,
                **(
                    {"ipc_contract_certificate": doc.name}
                    if doc.doctype == "IPC Contract Certificate"
                    else {"ipc_calculation": doc.name}
                ),
            }
        ],
    }
    si = rt.frappe.get_doc(data)
    si.insert()
    si.submit()
    if advance_amount > Decimal("0"):
        slice3a._advance_reference(rt, si, advance_amount, name=f"PE-ADV-{si.name}")
    return si, totals


class TestD03BridgeVersioning(unittest.TestCase):
    def test_legacy_tax_adjustment_keeps_settlement_meaning(self):
        """A Phase 3A snapshot with a manual Tax Adjustment must bridge exactly as before."""
        with _runtime() as rt:
            slice3a._load_settlement(rt)
            doc = _cert_with_summary(
                [
                    ("Gross Certified Work (Original)", "100000"),
                    ("Stockpiled Materials (Net)", "-6000"),
                    ("Materials Price Differences", "5000"),
                    ("Tax Adjustment / Reference", "-4000"),
                    ("VAT Added", "13300"),
                    ("Advance Recovery", "15000"),
                    ("Initial Retention", "5000"),
                    ("Final Retention", "5000"),
                    ("Insurance / Social Insurance", "1150"),
                    ("Tax Withholding", "1150"),
                ]
            )
            bridge = _bridge(rt, doc)
            # Historical interpretation: the adjustment never enters the invoice base.
            self.assertEqual(bridge["expected_invoice_net_before_vat"], Decimal("99000.00"))
            self.assertEqual(bridge["vat_added"], Decimal("13300.00"))
            self.assertEqual(bridge["expected_invoice_grand_total"], Decimal("112300.00"))
            self.assertEqual(bridge["d03_invoice_base_amount"], Decimal("0.00"))
            self.assertEqual(bridge["settlement_tax_adjustment"], Decimal("-4000.00"))
            # ... but it is part of the settlement arithmetic exactly once.
            self.assertEqual(bridge["total_settlement_deductions"], Decimal("31300.00"))
            # A negative stockpile/price movement is already in the base, never a cash deduction.
            caps = rt.ipc_settlement._component_caps(doc, 2)
            self.assertNotIn("Stockpiled Materials (Net)", caps)
            self.assertNotIn("Materials Price Differences", caps)
            self.assertEqual(caps["Tax Adjustment / Reference"], Decimal("4000"))

    def test_explicit_d03_carry_is_invoice_base_and_not_double_capped(self):
        with _runtime() as rt:
            slice3a._load_settlement(rt)
            doc = _cert_with_summary(
                [
                    ("Gross Certified Work (Original)", "5000"),
                    ("Tax Adjustment / Reference", "-5000"),
                    ("VAT Added", "0"),
                    ("Approved Net Payable", "0"),
                ],
                carry_snapshot="-5000",
                taxable="0",
            )
            bridge = _bridge(rt, doc)
            self.assertEqual(bridge["expected_invoice_net_before_vat"], Decimal("0.00"))
            self.assertEqual(bridge["d03_invoice_base_amount"], Decimal("-5000.00"))
            self.assertEqual(bridge["settlement_tax_adjustment"], Decimal("0.00"))
            caps = rt.ipc_settlement._component_caps(doc, 2)
            self.assertNotIn("Tax Adjustment / Reference", caps)


class TestD03StandaloneSettlement(unittest.TestCase):
    def test_positive_net_standalone_with_applied_carry_reaches_zero_balance(self):
        with _runtime() as rt:
            settlement = slice3a._load_settlement(rt)
            account_map, _profile = slice3a._seed_settlement_accounts(rt)
            slice3b._seed_assisted_standalone(rt, opening_stockpile="10000", with_period=False)

            rt.frappe.session.user = "qs@test.local"
            ipc1 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST",
                "2026-01-02",
                "2026-02-28",
                cutoff_date="2026-02-28",
                deduction_inputs={"10": {"cum_amount": "0"}, "20": {"cum_amount": "0"}},
            )
            ipc1 = remediation._approve_negative(rt, ipc1)
            carry = rt.frappe.get_doc(
                "IPC Negative Supply Carry",
                rt.frappe.get_all("IPC Negative Supply Carry", filters={"status": "Pending"}, pluck="name")[
                    0
                ],
            )
            self.assertEqual(_dec(carry.carry_amount), Decimal("-10000"))

            rt.env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-ST-D03",
                    "boq_header": "BOQ-ST",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-03-31",
                    "period_cutoff_date": "2026-03-31",
                    "qs_accepted_on": "2026-03-31 10:00:00",
                    "lines": [{"name": "PM-ST-D03-L1", "boq_item": "ITEM-ST-1", "period_qty_delta": "20"}],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc2 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST",
                "2026-03-01",
                "2026-03-31",
                cutoff_date="2026-03-31",
                deduction_inputs={"10": {"cum_amount": "10000"}, "20": {"cum_amount": "0"}},
            )
            self.assertEqual(ipc2.negative_supply_carry, carry.name)
            self.assertEqual(_dec(ipc2.taxable_base_period_effective_snapshot), Decimal("20000"))
            ipc2 = remediation._approve_negative(rt, ipc2)
            ipc2 = rt.frappe.get_doc("IPC Calculation", ipc2.name)
            self.assertGreater(_dec(ipc2.approved_net_payable), Decimal("0"))

            bridge = _bridge(rt, ipc2)
            self.assertEqual(
                bridge["expected_invoice_net_before_vat"],
                _dec(ipc2.taxable_base_period_effective_snapshot),
            )
            self.assertEqual(bridge["approved_net_payable"], _dec(ipc2.approved_net_payable))
            caps = settlement._component_caps(ipc2, 2)
            self.assertNotIn("Tax Adjustment / Reference", caps)
            self.assertNotIn("Stockpiled Materials (Net)", caps)

            rt.frappe.session.user = "finance@test.local"
            si, totals = _make_sales_invoice(rt, ipc2)
            self.assertEqual(_dec(si.grand_total), bridge["expected_invoice_grand_total"])
            self.assertEqual(_dec(si.net_total), bridge["expected_invoice_net_before_vat"])
            cert = rt.frappe.get_doc("IPC Calculation", ipc2.name)
            pe = slice3a._pe(
                name="PE-IPC-D03",
                references=[(si.name, _dec(si.outstanding_amount))],
                deductions=slice3a._full_deductions(settlement, cert, account_map),
            )
            settlement.validate_payment_entry(pe)
            self.assertEqual(
                _dec(si.outstanding_amount) + _dec(totals["advance_recovery"]), _dec(si.grand_total)
            )
            self.assertEqual(
                _dec(cert.approved_net_payable),
                _dec(si.grand_total) - _dec(totals["total_settlement_deductions"]),
            )
            self.assertEqual(carry.name, rt.frappe.get_all("IPC Negative Supply Carry", pluck="name")[0])
            self.assertEqual(
                rt.frappe.get_doc("IPC Negative Supply Carry", carry.name).status,
                "Consumed",
            )


class TestParityHardening(unittest.TestCase):
    def _seed(self, rt):
        slice3b._seed_assisted_standalone(rt, mode="Manual Verified Summary")
        profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
        profile.deduction_calculation_mode = "Policy Assisted"
        with rt.ipc_service._profile_transition_context(profile.name):
            profile.save()
        return profile

    def _cutover(self, rt, openings=None, cutover_date="2026-01-02"):
        rt.frappe.session.user = "comm@test.local"
        if isinstance(openings, dict):
            rows = [
                {"rule_code": code, "summary_bucket": bucket, "opening_cum_amount": openings[code]}
                for code, bucket, _amount in slice3b._openings()
            ]
        else:
            rows = openings or [
                {"rule_code": code, "summary_bucket": bucket, "opening_cum_amount": amount}
                for code, bucket, amount in slice3b._openings()
            ]
        return rt.ipc_service.record_deduction_cutover(
            "PROF-ST",
            cutover_reference="CUT-REM2",
            cutover_date=cutover_date,
            source_mode="Manual",
            openings=rows,
        )

    def test_duplicate_gap_and_missing_rows_are_rejected(self):
        with _runtime() as rt:
            self._seed(rt)
            openings = {c: a for c, _b, a in slice3b._openings()}
            shadow = slice3b._default_shadow(rt)
            cut = self._cutover(rt, openings)
            rt.frappe.session.user = "finance@test.local"
            duplicate = [dict(shadow[0]), dict(shadow[1])]
            duplicate[1]["period_start"] = duplicate[0]["period_start"]
            duplicate[1]["period_end"] = duplicate[0]["period_end"]
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.verify_deduction_cutover(cut.name, reference_shadow=duplicate)
            gap = [dict(shadow[0]), dict(shadow[1])]
            gap[1]["period_start"] = "2026-03-02"
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.verify_deduction_cutover(cut.name, reference_shadow=gap)
            missing = [dict(shadow[0]), dict(shadow[1])]
            missing[0]["component_period"] = {
                k: v for k, v in missing[0]["component_period"].items() if k != "Penalty / Liquidated Damages"
            }
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.verify_deduction_cutover(cut.name, reference_shadow=missing)
            changed_tax = [dict(shadow[0]), dict(shadow[1])]
            changed_tax[0] = {**changed_tax[0], "vat_rate_pct": "5"}
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.verify_deduction_cutover(cut.name, reference_shadow=changed_tax)
            changed_contract = [dict(shadow[0]), dict(shadow[1])]
            changed_contract[0] = {**changed_contract[0], "contract_value": "1"}
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.verify_deduction_cutover(cut.name, reference_shadow=changed_contract)

    def test_blank_frozen_shadow_cannot_be_replaced_at_activation(self):
        with _runtime() as rt:
            profile = self._seed(rt)
            # A legacy manual cutover with no Finance shadow.
            rt.frappe.session.user = "comm@test.local"
            cut = self._cutover(rt)
            rt.frappe.session.user = "finance@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.verify_deduction_cutover(cut.name)
            # If a cutover was verified elsewhere with an empty hash, a caller shadow is refused.
            cut = rt.frappe.get_doc("Contract Deduction Cutover", cut.name)
            profile.deduction_parity_status = "Passed"
            rt.frappe.session.user = "comm@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.attempt_assisted_deduction_activation(
                    "PROF-ST",
                    cutover_name=cut.name,
                    reference_shadow=slice3b._default_shadow(rt),
                )

    def test_tampered_frozen_shadow_is_rejected(self):
        with _runtime() as rt:
            self._seed(rt)
            shadow = slice3b._default_shadow(rt)
            cut = self._cutover(rt)
            rt.frappe.session.user = "finance@test.local"
            cut = rt.ipc_service.verify_deduction_cutover(cut.name, reference_shadow=shadow)
            tampered = [dict(entry) for entry in shadow]
            tampered[1]["net_payable"] = str(_dec(tampered[1]["net_payable"]) + 1)
            rt.frappe.session.user = "comm@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.attempt_assisted_deduction_activation(
                    "PROF-ST", cutover_name=cut.name, reference_shadow=tampered
                )


class TestPolicyEnforcedGovernance(unittest.TestCase):
    def test_governed_attestation_enables_policy_enforced_activation(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt, mode="Manual Verified Summary")
            rt.frappe.session.user = "comm@test.local"
            profile = rt.ipc_service.record_policy_enforced_attestation(
                "PROF-ST", exception_reference="EXC-REM2-01"
            )
            self.assertEqual(profile.deduction_calculation_mode, "Policy Enforced")
            self.assertTrue(profile.policy_enforced_attestation_hash)
            rt.frappe.session.user = "finance@test.local"
            profile = rt.ipc_service.record_policy_enforced_attestation(
                "PROF-ST", exception_reference="EXC-REM2-01"
            )
            self.assertEqual(profile.policy_enforced_finance_approved_by, "finance@test.local")
            self.assertEqual(profile.policy_enforced_commercial_approved_by, "comm@test.local")

            # A direct edit of the protected attestation is refused.
            with self.assertRaises((rt.frappe.PermissionError, rt.frappe.ValidationError)):
                profile.policy_enforced_finance_approved_by = "someone@test.local"
                profile.save()

            rt.frappe.session.user = "comm@test.local"
            cut = rt.ipc_service.record_deduction_cutover(
                "PROF-ST",
                cutover_reference="CUT-PE2",
                cutover_date="2026-01-02",
                source_mode="Manual",
                openings=[
                    {"rule_code": code, "summary_bucket": bucket, "opening_cum_amount": amount}
                    for code, bucket, amount in slice3b._openings()
                ],
            )
            shadow = slice3b._default_shadow(rt)
            rt.frappe.session.user = "finance@test.local"
            cut = rt.ipc_service.verify_deduction_cutover(cut.name, reference_shadow=shadow)
            rt.frappe.session.user = "comm@test.local"
            before = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            real_hash = before.policy_enforced_attestation_hash
            result = rt.ipc_service.attempt_assisted_deduction_activation("PROF-ST", cutover_name=cut.name)
            self.assertTrue(result["activated"], result)
            after = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            self.assertEqual(after.policy_enforced_attestation_hash, real_hash)

    def test_single_party_or_missing_attestation_fails(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt, mode="Manual Verified Summary")
            rt.frappe.session.user = "comm@test.local"
            profile = rt.ipc_service.record_policy_enforced_attestation(
                "PROF-ST", exception_reference="EXC-REM2-02"
            )
            self.assertFalse(profile.policy_enforced_finance_approved_by)
            # Only one half recorded: activation must refuse Policy Enforced.
            cut = rt.ipc_service.record_deduction_cutover(
                "PROF-ST",
                cutover_reference="CUT-PE3",
                cutover_date="2026-01-02",
                source_mode="Manual",
                openings=[
                    {"rule_code": code, "summary_bucket": bucket, "opening_cum_amount": amount}
                    for code, bucket, amount in slice3b._openings()
                ],
            )
            rt.frappe.session.user = "finance@test.local"
            cut = rt.ipc_service.verify_deduction_cutover(
                cut.name, reference_shadow=slice3b._default_shadow(rt)
            )
            rt.frappe.session.user = "comm@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.attempt_assisted_deduction_activation("PROF-ST", cutover_name=cut.name)

    def test_schedule_edit_invalidates_attestation(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt, mode="Manual Verified Summary")
            rt.frappe.session.user = "comm@test.local"
            rt.ipc_service.record_policy_enforced_attestation("PROF-ST", exception_reference="EXC-REM2-03")
            rt.frappe.session.user = "finance@test.local"
            profile = rt.ipc_service.record_policy_enforced_attestation(
                "PROF-ST", exception_reference="EXC-REM2-03"
            )
            self.assertTrue(profile.policy_enforced_attestation_hash)
            # A schedule change invalidates the bound attestation.
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            rules = [
                (r.as_dict() if callable(getattr(r, "as_dict", None)) else dict(r))
                for r in profile.deduction_rules
            ]
            rules[0]["rate_pct"] = "6"
            profile.set("deduction_rules", rules)
            with rt.ipc_service._profile_transition_context(profile.name):
                with self.assertRaises(rt.frappe.ValidationError):
                    profile.save()


class TestD03ContractSettlement(unittest.TestCase):
    def test_positive_net_consolidated_certificate_with_applied_carry_settles_zero_balance(self):
        with _runtime() as rt:
            settlement = slice3a._load_settlement(rt)
            account_map, _profile = slice3a._seed_settlement_accounts(rt)
            slice3b.slice2c._seed_contract_boq_and_ipcc1(rt)
            env = rt.env
            slice3b._seed_deduction_types(env, ["STOCK", "PRICE-DIFF", "ADV", "INIT-RET", "FINAL-RET"])
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-SA")
            rules = [r for r in slice3b._rules() if r["rule_code"] in ("10", "20", "30", "40", "50")]
            for rule in rules:
                rule["opening_cum_amount"] = "0"
            profile.set("deduction_rules", rules)
            profile.deduction_calculation_mode = "Policy Assisted"
            with rt.ipc_service._profile_transition_context(profile.name):
                profile.save()
            prev = rt.frappe.get_doc("IPC Contract Certificate", "IPCC-PROJ-NM-CTR-NM-001")
            summary = slice3b._summary(prev)
            openings = [
                {
                    "rule_code": code,
                    "summary_bucket": bucket,
                    "opening_cum_amount": summary[bucket].cumulative_current_amount,
                }
                for code, bucket, _amount in slice3b._openings()
                if code in ("10", "20", "30", "40", "50")
            ]
            rt.frappe.session.user = "comm@test.local"
            cut = rt.ipc_service.record_deduction_cutover(
                "PROF-SA",
                cutover_reference="CUT-CT-D03",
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
                cum_work_total="0",
                period_work_total="0",
                prior_cum_work_total="37500",
                prior_rule_cum={row["rule_code"]: row["opening_cum_amount"] for row in openings},
                opening_rule_cum={row["rule_code"]: row["opening_cum_amount"] for row in openings},
                prior_taxable_base="37500",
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
                    "prior_rule_cum": {row["rule_code"]: "0" for row in openings},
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
                    "cum_work_total": "0",
                    "period_work_total": "0",
                    "prior_cum_work_total": "37500",
                    "prior_taxable_base": "37500",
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
            slice3b._force_activate_for_fixture(rt, "PROF-SA", cut, shadow)

            for hdr, code, qty in (("BOQ-SA", "SA", "0"), ("BOQ-TA", "TA", "0")):
                env.insert_raw(
                    "Progress Measurement",
                    {
                        "name": f"PM-CT-D03-{code}",
                        "boq_header": hdr,
                        "project": "PROJ-NM",
                        "status": "Accepted",
                        "measurement_type": "Period Measurement",
                        "measurement_date": "2026-03-31",
                        "period_cutoff_date": "2026-03-31",
                        "qs_accepted_on": "2026-03-31 10:00:00",
                        "lines": [
                            {
                                "name": f"PM-CT-D03-{code}-L1",
                                "boq_item": f"ITEM-{code}-1",
                                "period_qty_delta": qty,
                            }
                        ],
                    },
                )
            rt.frappe.session.user = "qs@test.local"
            cert1 = rt.ipc_service.prepare_contract_certificate(
                ["BOQ-SA", "BOQ-TA"],
                "2026-03-01",
                "2026-03-31",
                cutoff_date="2026-03-31",
                deduction_inputs={"10": {"cum_amount": "-10000"}},
            )
            self.assertEqual(_dec(cert1.taxable_base_period_effective_snapshot), Decimal("-10000"))
            cert1 = _approve_contract_negative(rt, cert1)
            carry = rt.frappe.get_doc(
                "IPC Negative Supply Carry",
                rt.frappe.get_all("IPC Negative Supply Carry", filters={"status": "Pending"}, pluck="name")[
                    0
                ],
            )
            self.assertEqual(_dec(carry.carry_amount), Decimal("-10000"))

            for hdr, code, qty in (("BOQ-SA", "SA", "20"), ("BOQ-TA", "TA", "10")):
                env.insert_raw(
                    "Progress Measurement",
                    {
                        "name": f"PM-CT-D03B-{code}",
                        "boq_header": hdr,
                        "project": "PROJ-NM",
                        "status": "Accepted",
                        "measurement_type": "Period Measurement",
                        "measurement_date": "2026-04-30",
                        "period_cutoff_date": "2026-04-30",
                        "qs_accepted_on": "2026-04-30 10:00:00",
                        "lines": [
                            {
                                "name": f"PM-CT-D03B-{code}-L1",
                                "boq_item": f"ITEM-{code}-1",
                                "period_qty_delta": qty,
                            }
                        ],
                    },
                )
            rt.frappe.session.user = "qs@test.local"
            cert2 = rt.ipc_service.prepare_contract_certificate(
                ["BOQ-SA", "BOQ-TA"],
                "2026-04-01",
                "2026-04-30",
                cutoff_date="2026-04-30",
                deduction_inputs={"10": {"cum_amount": "0"}},
            )
            self.assertEqual(cert2.negative_supply_carry, carry.name)
            self.assertGreater(_dec(cert2.taxable_base_period_effective_snapshot), Decimal("0"))
            cert2 = _approve_contract_negative(rt, cert2)
            cert2 = rt.frappe.get_doc("IPC Contract Certificate", cert2.name)
            self.assertGreater(_dec(cert2.approved_net_payable), Decimal("0"))
            bridge = _bridge(rt, cert2)
            self.assertEqual(
                bridge["expected_invoice_net_before_vat"],
                _dec(cert2.taxable_base_period_effective_snapshot),
            )
            caps = settlement._component_caps(cert2, 2)
            self.assertNotIn("Tax Adjustment / Reference", caps)
            rt.frappe.session.user = "finance@test.local"
            si, _totals = _make_sales_invoice(rt, cert2)
            self.assertEqual(_dec(si.grand_total), bridge["expected_invoice_grand_total"])
            cert = rt.frappe.get_doc("IPC Contract Certificate", cert2.name)
            pe = slice3a._pe(
                name="PE-CT-D03",
                references=[(si.name, _dec(si.outstanding_amount))],
                deductions=slice3a._full_deductions(settlement, cert, account_map),
            )
            settlement.validate_payment_entry(pe)
            self.assertEqual(
                rt.frappe.get_doc("IPC Negative Supply Carry", carry.name).status,
                "Consumed",
            )


def _approve_contract_negative(rt, cert):
    rt.frappe.session.user = "qs@test.local"
    rt.ipc_service.submit_contract_certificate(cert.name)
    rt.frappe.session.user = "finance@test.local"
    rt.ipc_service.verify_ipc_finance("IPC Contract Certificate", cert.name)
    rt.frappe.session.user = "pm@test.local"
    rt.ipc_service.record_contract_consultant_certification(cert.name, certification_basis="Internal Only")
    rt.frappe.session.user = "finance@test.local"
    rt.ipc_service.verify_ipc_finance("IPC Contract Certificate", cert.name)
    fresh = rt.frappe.get_doc("IPC Contract Certificate", cert.name)
    if fresh.status == "Pending Reconciliation":
        rt.frappe.session.user = "qs@test.local"
        rt.ipc_service.record_contract_negative_reconciliation_stamp(fresh.name, "QS")
    rt.frappe.session.user = "comm@test.local"
    return rt.ipc_service.approve_contract_certificate_commercial(fresh.name)


class TestCarryBindingHardening(unittest.TestCase):
    def test_pending_selection_fails_closed_on_integrity_break(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt, opening_stockpile="10000", with_period=False)
            rt.frappe.session.user = "qs@test.local"
            ipc1 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST",
                "2026-01-02",
                "2026-02-28",
                cutoff_date="2026-02-28",
                deduction_inputs={"10": {"cum_amount": "0"}, "20": {"cum_amount": "0"}},
            )
            ipc1 = remediation._approve_negative(rt, ipc1)
            carry = rt.frappe.get_doc(
                "IPC Negative Supply Carry",
                rt.frappe.get_all("IPC Negative Supply Carry", filters={"status": "Pending"}, pluck="name")[
                    0
                ],
            )
            rt.env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-ST-FAIL",
                    "boq_header": "BOQ-ST",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-03-31",
                    "period_cutoff_date": "2026-03-31",
                    "qs_accepted_on": "2026-03-31 10:00:00",
                    "lines": [{"name": "PM-ST-FAIL-L1", "boq_item": "ITEM-ST-1", "period_qty_delta": "20"}],
                },
            )
            # Corrupt the stored binding directly (the DocType blocks normal edits).  The
            # selector must raise instead of silently skipping the -10,000 amount.
            rt.env.tables["IPC Negative Supply Carry"][carry.name]["source_approved_snapshot_sha256"] = (
                "corrupted"
            )
            rt.frappe.session.user = "qs@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.prepare_ipc_calculation(
                    "BOQ-ST",
                    "2026-03-01",
                    "2026-03-31",
                    cutoff_date="2026-03-31",
                    deduction_inputs={"10": {"cum_amount": "10000"}, "20": {"cum_amount": "0"}},
                )

    def test_signed_residual_is_required(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt, opening_stockpile="10000", with_period=False)
            rt.frappe.session.user = "qs@test.local"
            ipc1 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST",
                "2026-01-02",
                "2026-02-28",
                cutoff_date="2026-02-28",
                deduction_inputs={"10": {"cum_amount": "0"}, "20": {"cum_amount": "0"}},
            )
            ipc1 = remediation._approve_negative(rt, ipc1)
            carry = rt.frappe.get_doc(
                "IPC Negative Supply Carry",
                rt.frappe.get_all("IPC Negative Supply Carry", filters={"status": "Pending"}, pluck="name")[
                    0
                ],
            )
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            # The MariaDB adapter returns Date columns as date objects.
            rt.env.tables["IPC Calculation"][ipc1.name]["ipc_period_end"] = date(2026, 2, 28)
            self.assertIsNone(rt.ipc_service._carry_binding_error(carry, profile, period_start="2026-03-01"))
            self.assertIn(
                "not strictly earlier",
                rt.ipc_service._carry_binding_error(carry, profile, period_start="2026-02-28"),
            )
            rt.env.tables["IPC Negative Supply Carry"][carry.name]["carry_amount"] = "-9999"
            carry = rt.frappe.get_doc("IPC Negative Supply Carry", carry.name)
            error = rt.ipc_service._carry_binding_error(carry, profile)
            self.assertIn("does not equal the signed source effective taxable residual", error)

    def test_mixed_or_different_rate_residual_fails_closed(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt, opening_stockpile="10000", with_period=False)
            rt.frappe.session.user = "qs@test.local"
            ipc1 = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST",
                "2026-01-02",
                "2026-02-28",
                cutoff_date="2026-02-28",
                deduction_inputs={"10": {"cum_amount": "0"}, "20": {"cum_amount": "0"}},
            )
            ipc1 = remediation._approve_negative(rt, ipc1)
            carry = rt.frappe.get_doc(
                "IPC Negative Supply Carry",
                rt.frappe.get_all("IPC Negative Supply Carry", filters={"status": "Pending"}, pluck="name")[
                    0
                ],
            )
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            # The signed residual is validated against the source snapshot.
            source = rt.frappe.get_doc("IPC Calculation", carry.source_certificate)
            self.assertEqual(_dec(carry.carry_amount), _dec(source.taxable_base_period_effective_snapshot))
            source_row = rt.env.tables["IPC Calculation"][source.name]
            # A mixed-treatment source is unsupported and must route to Finance, not re-rate.
            source_row["vat_segments_snapshot"] = json.dumps(
                [
                    {
                        "period_start": "2026-01-02",
                        "period_end": "2026-01-20",
                        "base_amount": "1000",
                        "vat_rate_pct": "5",
                        "prices_include_vat": 0,
                    },
                    {
                        "period_start": "2026-01-21",
                        "period_end": "2026-02-28",
                        "base_amount": "1000",
                        "vat_rate_pct": "14",
                        "prices_include_vat": 0,
                    },
                ],
                sort_keys=True,
            )
            mixed_hash = rt.ipc_service._compute_approved_snapshot_hash(
                rt.frappe.get_doc("IPC Calculation", source.name)
            )
            source_row["approved_snapshot_sha256"] = mixed_hash
            carry.source_approved_snapshot_sha256 = mixed_hash
            error = rt.ipc_service._carry_binding_error(carry, profile)
            self.assertTrue(error)
            self.assertIn("mixes VAT treatments", error)
            # A corrupted stored hash fails closed rather than quietly skipping the amount.
            source_row["vat_segments_snapshot"] = ""
            source_row["approved_snapshot_sha256"] = "corrupted"
            carry.source_approved_snapshot_sha256 = "corrupted"
            error = rt.ipc_service._carry_binding_error(carry, profile)
            self.assertTrue(error)
            self.assertIn("hash", error)


if __name__ == "__main__":
    unittest.main()
