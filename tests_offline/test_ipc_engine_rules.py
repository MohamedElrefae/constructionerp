"""Offline pure-Python exact Decimal test suite for Slice 2A Core IPC Engine.

Covers:
- All 14 Acceptance Criteria (AC-1 through AC-14)
- Full Two-Certificate Illustrative Walkthrough (IPC-000 -> IPC-001 -> IPC-002)
- All 6 Worked Dual-Layer Cases (including combined cap + rate-mix)
- All 6 AD-04 Tolerance & Banded Scenarios + Financial Bridge validation
"""

from __future__ import annotations

import ast
import importlib.util
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_ENGINE_PATH = ROOT / "construction" / "services" / "ipc_engine.py"
_SPEC = importlib.util.spec_from_file_location("ipc_engine", _ENGINE_PATH)
ipc_engine = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(ipc_engine)


class TestIPCEngineRules(unittest.TestCase):
    def test_ac1_to_ac5_ac10_ac11_rollup_and_modes(self):
        """AC-1, AC-2, AC-3, AC-4, AC-5, AC-10, AC-11."""
        # Staged item: Foundation Footing (25 @ 0%) + Column (15 @ 5%) -> weighted M = 1.875%, K = 25
        l_found = ipc_engine.value_quantity_from_bands(
            Decimal("25"),
            contract_unit_price=Decimal("800"),
        )["gross_value"]
        self.assertEqual(l_found, Decimal("20000.00"))

        # AC-4: deduction_mode = "none" ignores node retention (M=0, P=L)
        none_res = ipc_engine.compute_three_engine_item_rollup(
            nodes=[
                {
                    "node_type": "Stage",
                    "boq_item_stage": "ST-FOOT",
                    "executed_qty": Decimal("25"),
                    "planned_qty": Decimal("25"),
                    "percent_retention": Decimal("0"),
                },
                {
                    "node_type": "Stage",
                    "boq_item_stage": "ST-COL",
                    "executed_qty": Decimal("15"),
                    "planned_qty": Decimal("25"),
                    "percent_retention": Decimal("5"),
                },
            ],
            deduction_mode="none",
            frozen_gross_l=l_found,
            cap_qty=Decimal("25"),
            default_reference_rate=Decimal("800"),
        )
        self.assertEqual(none_res["progress_retention_pct"], Decimal("0"))
        self.assertEqual(none_res["deduction_n"], Decimal("0.00"))
        self.assertEqual(none_res["net_p"], l_found)
        self.assertEqual(none_res["net_p"], none_res["gross_l"] - none_res["deduction_n"])

        # AC-1, AC-2, AC-3, AC-5, AC-10: deduction_mode = "weighted" on staged item
        weighted_res = ipc_engine.compute_three_engine_item_rollup(
            nodes=[
                {
                    "node_type": "Stage",
                    "boq_item_stage": "ST-FOOT",
                    "executed_qty": Decimal("25"),
                    "planned_qty": Decimal("25"),
                    "percent_retention": Decimal("0"),
                },
                {
                    "node_type": "Stage",
                    "boq_item_stage": "ST-COL",
                    "executed_qty": Decimal("15"),
                    "planned_qty": Decimal("25"),
                    "percent_retention": Decimal("5"),
                },
            ],
            deduction_mode="weighted",
            frozen_gross_l=l_found,
            cap_qty=Decimal("25"),
            default_reference_rate=Decimal("800"),
        )
        self.assertEqual(weighted_res["certified_k"], Decimal("25"))
        self.assertEqual(weighted_res["cumulative_executed_qty"], Decimal("40"))
        self.assertEqual(weighted_res["uncertified_wip_cap_qty"], Decimal("15"))
        # Must be quantity-weighted (1.875%), NOT simple average (2.5%)
        self.assertEqual(weighted_res["progress_retention_pct"], Decimal("1.875"))
        self.assertEqual(weighted_res["deduction_n"], Decimal("375.00"))
        self.assertEqual(weighted_res["net_p"], Decimal("19625.00"))
        self.assertEqual(weighted_res["net_p"], weighted_res["gross_l"] - weighted_res["deduction_n"])

        # AC-11: Un-staged item computed directly from location detail (node_type="BOQ Item")
        l_excav = ipc_engine.value_quantity_from_bands(
            Decimal("100"),
            contract_unit_price=Decimal("50"),
        )["gross_value"]
        unstaged_res = ipc_engine.compute_three_engine_item_rollup(
            nodes=[
                {
                    "node_type": "BOQ Item",
                    "location_ref": "Villa-1",
                    "executed_qty": Decimal("80"),
                    "planned_qty": Decimal("80"),
                    "percent_retention": Decimal("10"),
                },
                {
                    "node_type": "BOQ Item",
                    "location_ref": "Villa-2",
                    "executed_qty": Decimal("20"),
                    "planned_qty": Decimal("20"),
                    "percent_retention": Decimal("0"),
                },
            ],
            deduction_mode="weighted",
            frozen_gross_l=l_excav,
            cap_qty=Decimal("200"),
            default_reference_rate=Decimal("50"),
        )
        self.assertEqual(unstaged_res["progress_retention_pct"], Decimal("8"))
        self.assertEqual(unstaged_res["deduction_n"], Decimal("400.00"))
        self.assertEqual(unstaged_res["net_p"], Decimal("4600.00"))
        self.assertTrue(all(n["node_type"] == "BOQ Item" for n in unstaged_res["node_results"]))

    def test_ac6_ac7_ac8_ac13_ac14_decomposition_and_orthogonality(self):
        """AC-6, AC-7, AC-8, AC-13, AC-14."""
        # Rate-band valuation (boq_valuation v2 bands: 0..100 @ 1000, 100..150 @ 1200) -> L
        bands = [
            {"from_qty": "0", "to_qty": "100", "qty": "100", "rate": "1000"},
            {"from_qty": "100", "to_qty": "150", "qty": "50", "rate": "1200"},
        ]
        # Certify K = 120 (< executed 160), rate-banded frozen_L = 100*1000 + 20*1200 = 124,000.00
        band_val = ipc_engine.value_quantity_from_bands(
            Decimal("120"),
            rate_bands=bands,
            contract_unit_price=Decimal("1000"),
            factor=Decimal("1"),
        )
        self.assertEqual(band_val["gross_value"], Decimal("124000.00"))
        self.assertEqual(band_val["rate_band_version"], ipc_engine.RULE_VERSION_V2)

        # Orthogonal three-engine consumption of frozen_L with differing per-node reference rates
        res = ipc_engine.compute_three_engine_item_rollup(
            nodes=[
                {
                    "boq_item_stage": "ST-1",
                    "executed_qty": Decimal("100"),
                    "percent_retention": Decimal("0"),
                    "reference_rate": Decimal("1000"),
                },
                {
                    "boq_item_stage": "ST-2",
                    "executed_qty": Decimal("60"),
                    "percent_retention": Decimal("10"),
                    "reference_rate": Decimal("1200"),
                },
            ],
            deduction_mode="weighted",
            frozen_gross_l=band_val["gross_value"],
            cap_qty=Decimal("120"),
        )
        # Verify signed decomposition invariant with exact zero residual
        self.assertEqual(res["cap_artifact"], res["capped_net_b"] - res["uncapped_net_b"])
        self.assertEqual(res["rate_mix_signal"], res["net_p"] - res["capped_net_b"])
        self.assertEqual(res["total_variance"], res["net_p"] - res["uncapped_net_b"])
        self.assertEqual(res["cap_artifact"] + res["rate_mix_signal"], res["total_variance"])
        # Engine B/C must not mutate Engine A net_p
        self.assertEqual(res["net_p"], res["gross_l"] - res["deduction_n"])
        self.assertFalse(res["m_effective_undefined"])

        # AC-13: L == 0 marks Engine C m_effective undefined safely (never ZeroDivisionError)
        zero_res = ipc_engine.compute_three_engine_item_rollup(
            nodes=[
                {
                    "boq_item_stage": "ST-1",
                    "executed_qty": Decimal("0"),
                    "planned_qty": Decimal("50"),
                    "percent_retention": Decimal("5"),
                }
            ],
            deduction_mode="weighted",
            frozen_gross_l=Decimal("0"),
            default_reference_rate=Decimal("100"),
        )
        self.assertIsNone(zero_res["m_effective"])
        self.assertTrue(zero_res["m_effective_undefined"])
        self.assertEqual(zero_res["net_p"], Decimal("0.00"))

    def test_ac12_no_float_or_flt_in_ipc_modules(self):
        """AC-12: Exact Decimal only; zero flt()/float() calls in Slice 2A logic."""
        targets = [
            "construction/services/ipc_engine.py",
            "construction/services/ipc_handoff.py",
            "construction/services/ipc_service.py",
            "construction/api/ipc_api.py",
            "construction/construction/doctype/ipc_calculation/ipc_calculation.py",
            "construction/construction/doctype/ipc_contract_certificate/ipc_contract_certificate.py",
            "construction/construction/doctype/ipc_contract_certificate_member/ipc_contract_certificate_member.py",
            "construction/construction/doctype/contract_commercial_profile/contract_commercial_profile.py",
            "construction/construction/doctype/contract_quantity_tolerance_policy/contract_quantity_tolerance_policy.py",
            "construction/construction/doctype/advance_recovery_policy/advance_recovery_policy.py",
            "construction/construction/doctype/retention_policy/retention_policy.py",
        ]
        offenders: list[tuple[str, int, str]] = []
        for rel in targets:
            tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    fn = node.func
                    name = (
                        fn.id
                        if isinstance(fn, ast.Name)
                        else (fn.attr if isinstance(fn, ast.Attribute) else "")
                    )
                    if name in ("flt", "float"):
                        offenders.append((rel, node.lineno, name))
        self.assertEqual(offenders, [])

        with self.assertRaises(ValueError):
            ipc_engine.to_decimal(12.34, reject_float=True)
        with self.assertRaises(ValueError):
            ipc_engine.compute_canonical_sha256({"amount": 12.34})

    def test_locked_two_certificate_illustrative_walkthrough(self):
        """Full IPC-000 -> IPC-001 -> IPC-002 exact numeric walkthrough verification."""
        # --- IPC-001 (deduction_mode = "none") ---
        # SA: Slab 60 @ 1000, Excav 160 @ 50, Switch 20 @ 200 -> 72,000.00
        # TA: Foundation 15 @ 800, Pipe 50 @ 30 -> 13,500.00
        slab_1 = ipc_engine.compute_three_engine_item_rollup(
            nodes=[
                {
                    "boq_item_stage": "Ground",
                    "executed_qty": "60",
                    "planned_qty": "100",
                    "percent_retention": "0",
                },
                {
                    "boq_item_stage": "1st Floor",
                    "executed_qty": "0",
                    "planned_qty": "100",
                    "percent_retention": None,
                },
                {
                    "boq_item_stage": "Roof",
                    "executed_qty": "0",
                    "planned_qty": "100",
                    "percent_retention": None,
                },
            ],
            deduction_mode="none",
            frozen_gross_l=ipc_engine.value_quantity_from_bands("60", contract_unit_price="1000")[
                "gross_value"
            ],
            cap_qty="300",
            default_reference_rate="1000",
        )
        excav_1 = ipc_engine.compute_three_engine_item_rollup(
            nodes=[
                {
                    "location_ref": "V1-V8",
                    "executed_qty": "160",
                    "planned_qty": "200",
                    "percent_retention": "0",
                }
            ],
            deduction_mode="none",
            frozen_gross_l=ipc_engine.value_quantity_from_bands("160", contract_unit_price="50")[
                "gross_value"
            ],
            cap_qty="200",
            default_reference_rate="50",
        )
        switch_1 = ipc_engine.compute_three_engine_item_rollup(
            nodes=[
                {
                    "location_ref": "V1-V10",
                    "executed_qty": "20",
                    "planned_qty": "20",
                    "percent_retention": "0",
                }
            ],
            deduction_mode="none",
            frozen_gross_l=ipc_engine.value_quantity_from_bands("20", contract_unit_price="200")[
                "gross_value"
            ],
            cap_qty="20",
            default_reference_rate="200",
        )
        found_1 = ipc_engine.compute_three_engine_item_rollup(
            nodes=[
                {
                    "boq_item_stage": "Footing",
                    "executed_qty": "15",
                    "planned_qty": "25",
                    "percent_retention": "0",
                },
                {
                    "boq_item_stage": "Column",
                    "executed_qty": "0",
                    "planned_qty": "25",
                    "percent_retention": None,
                },
            ],
            deduction_mode="none",
            frozen_gross_l=ipc_engine.value_quantity_from_bands("15", contract_unit_price="800")[
                "gross_value"
            ],
            cap_qty="25",
            default_reference_rate="800",
        )
        pipe_1 = ipc_engine.compute_three_engine_item_rollup(
            nodes=[
                {"location_ref": "V1-V5", "executed_qty": "50", "planned_qty": "50", "percent_retention": "0"}
            ],
            deduction_mode="none",
            frozen_gross_l=ipc_engine.value_quantity_from_bands("50", contract_unit_price="30")[
                "gross_value"
            ],
            cap_qty="50",
            default_reference_rate="30",
        )

        sa_net_1 = slab_1["net_p"] + excav_1["net_p"] + switch_1["net_p"]
        ta_net_1 = found_1["net_p"] + pipe_1["net_p"]
        self.assertEqual(sa_net_1, Decimal("72000.00"))
        self.assertEqual(ta_net_1, Decimal("13500.00"))

        agg_1 = ipc_engine.aggregate_contract_period_headers(
            [
                {
                    "boq_header": "BOQ-SA",
                    "cumulative_gross_before_deductions": slab_1["gross_l"]
                    + excav_1["gross_l"]
                    + switch_1["gross_l"],
                    "cumulative_progress_deductions": "0",
                    "cumulative_net_certified_work": sa_net_1,
                    "prior_cumulative_net_certified_work": "0",
                },
                {
                    "boq_header": "BOQ-TA",
                    "cumulative_gross_before_deductions": found_1["gross_l"] + pipe_1["gross_l"],
                    "cumulative_progress_deductions": "0",
                    "cumulative_net_certified_work": ta_net_1,
                    "prior_cumulative_net_certified_work": "0",
                },
            ],
            financial_rows=[
                {
                    "component_type": "Gross Certified Work (Original)",
                    "system_calculated_amount": "85500.00",
                    "owner_certified_amount": "85500.00",
                    "approved_amount": "85500.00",
                    "cumulative_previous_amount": "0",
                },
                {
                    "component_type": "VAT Added",
                    "system_calculated_amount": "0",
                    "owner_certified_amount": "4275.00",
                    "approved_amount": "4275.00",
                    "cumulative_previous_amount": "0",
                },
                {
                    "component_type": "VAT Withheld",
                    "system_calculated_amount": "0",
                    "owner_certified_amount": "4275.00",
                    "approved_amount": "4275.00",
                    "cumulative_previous_amount": "0",
                },
                {
                    "component_type": "Advance Recovery",
                    "system_calculated_amount": "0",
                    "owner_certified_amount": "12825.00",
                    "approved_amount": "12825.00",
                    "cumulative_previous_amount": "0",
                },
                {
                    "component_type": "Initial Retention",
                    "system_calculated_amount": "0",
                    "owner_certified_amount": "4275.00",
                    "approved_amount": "4275.00",
                    "cumulative_previous_amount": "0",
                },
            ],
            prices_include_vat=False,
            vat_withholding_applies=True,
            advance_remaining_before="20000.00",
        )
        self.assertEqual(agg_1["cumulative_net_certified_work"], Decimal("85500.00"))
        self.assertEqual(agg_1["period_net_certified_work"], Decimal("85500.00"))
        self.assertEqual(agg_1["bridge"]["computed_net_payable"], Decimal("68400.00"))
        self.assertEqual(agg_1["bridge"]["advance_remaining_after"], Decimal("7175.00"))
        self.assertEqual(agg_1["bridge"]["approved_initial_retention"], Decimal("4275.00"))

        # --- IPC-002 (deduction_mode = "weighted") ---
        # AC-9 Chain Integrity: prior K from IPC-001 equals IPC-002 opening I
        k_ipc1 = {
            "slab": slab_1["certified_k"],
            "excav": excav_1["certified_k"],
            "switch": switch_1["certified_k"],
            "found": found_1["certified_k"],
            "pipe": pipe_1["certified_k"],
        }
        self.assertEqual(
            k_ipc1,
            {
                "slab": Decimal("60"),
                "excav": Decimal("160"),
                "switch": Decimal("20"),
                "found": Decimal("15"),
                "pipe": Decimal("50"),
            },
        )

        slab_2 = ipc_engine.compute_three_engine_item_rollup(
            nodes=[
                {
                    "boq_item_stage": "Ground",
                    "executed_qty": "60",
                    "planned_qty": "100",
                    "percent_retention": "0",
                },
                {
                    "boq_item_stage": "1st Floor",
                    "executed_qty": "40",
                    "planned_qty": "100",
                    "percent_retention": "10",
                },
                {
                    "boq_item_stage": "Roof",
                    "executed_qty": "0",
                    "planned_qty": "100",
                    "percent_retention": None,
                },
            ],
            deduction_mode="weighted",
            frozen_gross_l=ipc_engine.value_quantity_from_bands("100", contract_unit_price="1000")[
                "gross_value"
            ],
            cap_qty="300",
            default_reference_rate="1000",
        )
        self.assertEqual(slab_2["certified_k"] - k_ipc1["slab"], Decimal("40"))
        self.assertEqual(slab_2["progress_retention_pct"], Decimal("4"))
        self.assertEqual(slab_2["deduction_n"], Decimal("4000.00"))
        self.assertEqual(slab_2["net_p"], Decimal("96000.00"))
        self.assertEqual(slab_2["m_effective"], Decimal("4"))

        excav_2 = ipc_engine.compute_three_engine_item_rollup(
            nodes=[
                {
                    "location_ref": "V1-V8",
                    "executed_qty": "160",
                    "planned_qty": "160",
                    "percent_retention": "0",
                },
                {
                    "location_ref": "V9-V10",
                    "executed_qty": "40",
                    "planned_qty": "40",
                    "percent_retention": "0",
                },
            ],
            deduction_mode="weighted",
            frozen_gross_l=ipc_engine.value_quantity_from_bands("200", contract_unit_price="50")[
                "gross_value"
            ],
            cap_qty="200",
            default_reference_rate="50",
        )
        switch_2 = ipc_engine.compute_three_engine_item_rollup(
            nodes=[
                {
                    "location_ref": "V1-V10",
                    "executed_qty": "20",
                    "planned_qty": "20",
                    "percent_retention": "0",
                }
            ],
            deduction_mode="weighted",
            frozen_gross_l=ipc_engine.value_quantity_from_bands("20", contract_unit_price="200")[
                "gross_value"
            ],
            cap_qty="20",
            default_reference_rate="200",
        )
        found_2 = ipc_engine.compute_three_engine_item_rollup(
            nodes=[
                {
                    "boq_item_stage": "Footing",
                    "executed_qty": "25",
                    "planned_qty": "25",
                    "percent_retention": "0",
                },
                {
                    "boq_item_stage": "Column",
                    "executed_qty": "15",
                    "planned_qty": "25",
                    "percent_retention": "5",
                },
            ],
            deduction_mode="weighted",
            frozen_gross_l=ipc_engine.value_quantity_from_bands("25", contract_unit_price="800")[
                "gross_value"
            ],
            cap_qty="25",
            default_reference_rate="800",
        )
        pipe_2 = ipc_engine.compute_three_engine_item_rollup(
            nodes=[
                {"location_ref": "V1-V5", "executed_qty": "50", "planned_qty": "50", "percent_retention": "0"}
            ],
            deduction_mode="weighted",
            frozen_gross_l=ipc_engine.value_quantity_from_bands("50", contract_unit_price="30")[
                "gross_value"
            ],
            cap_qty="50",
            default_reference_rate="30",
        )

        self.assertEqual(found_2["certified_k"], Decimal("25"))
        self.assertEqual(found_2["certified_k"] - k_ipc1["found"], Decimal("10"))
        self.assertEqual(found_2["progress_retention_pct"], Decimal("1.875"))
        self.assertEqual(found_2["deduction_n"], Decimal("375.00"))
        self.assertEqual(found_2["net_p"], Decimal("19625.00"))
        self.assertEqual(found_2["uncapped_net_b"], Decimal("31400.00"))
        self.assertEqual(found_2["capped_net_b"], Decimal("19625.00"))
        self.assertEqual(found_2["cap_artifact"], Decimal("-11775.00"))
        self.assertEqual(found_2["rate_mix_signal"], Decimal("0.00"))
        self.assertEqual(found_2["total_variance"], Decimal("-11775.00"))
        self.assertEqual(found_2["m_effective"], Decimal("1.875"))

        sa_net_2 = slab_2["net_p"] + excav_2["net_p"] + switch_2["net_p"]
        ta_net_2 = found_2["net_p"] + pipe_2["net_p"]
        self.assertEqual(sa_net_2, Decimal("110000.00"))
        self.assertEqual(ta_net_2, Decimal("21125.00"))

        agg_2 = ipc_engine.aggregate_contract_period_headers(
            [
                {
                    "boq_header": "BOQ-SA",
                    "cumulative_gross_before_deductions": slab_2["gross_l"]
                    + excav_2["gross_l"]
                    + switch_2["gross_l"],
                    "cumulative_progress_deductions": slab_2["deduction_n"]
                    + excav_2["deduction_n"]
                    + switch_2["deduction_n"],
                    "cumulative_net_certified_work": sa_net_2,
                    "prior_cumulative_net_certified_work": sa_net_1,
                },
                {
                    "boq_header": "BOQ-TA",
                    "cumulative_gross_before_deductions": found_2["gross_l"] + pipe_2["gross_l"],
                    "cumulative_progress_deductions": found_2["deduction_n"] + pipe_2["deduction_n"],
                    "cumulative_net_certified_work": ta_net_2,
                    "prior_cumulative_net_certified_work": ta_net_1,
                },
            ],
            financial_rows=[
                {
                    "component_type": "Gross Certified Work (Original)",
                    "system_calculated_amount": "45625.00",
                    "owner_certified_amount": "45625.00",
                    "approved_amount": "45625.00",
                    "cumulative_previous_amount": "85500.00",
                },
                {
                    "component_type": "VAT Added",
                    "system_calculated_amount": "0",
                    "owner_certified_amount": "2281.25",
                    "approved_amount": "2281.25",
                    "cumulative_previous_amount": "4275.00",
                },
                {
                    "component_type": "VAT Withheld",
                    "system_calculated_amount": "0",
                    "owner_certified_amount": "2281.25",
                    "approved_amount": "2281.25",
                    "cumulative_previous_amount": "4275.00",
                },
                {
                    "component_type": "Advance Recovery",
                    "system_calculated_amount": "0",
                    "owner_certified_amount": "6843.75",
                    "approved_amount": "6843.75",
                    "cumulative_previous_amount": "12825.00",
                },
                {
                    "component_type": "Initial Retention",
                    "system_calculated_amount": "0",
                    "owner_certified_amount": "2281.25",
                    "approved_amount": "2281.25",
                    "cumulative_previous_amount": "4275.00",
                },
            ],
            prices_include_vat=False,
            vat_withholding_applies=True,
            advance_remaining_before=agg_1["bridge"]["advance_remaining_after"],
        )
        self.assertEqual(agg_2["cumulative_gross_before_deductions"], Decimal("135500.00"))
        self.assertEqual(agg_2["cumulative_progress_deductions"], Decimal("4375.00"))
        self.assertEqual(agg_2["cumulative_net_certified_work"], Decimal("131125.00"))
        self.assertEqual(agg_2["period_net_certified_work"], Decimal("45625.00"))
        self.assertEqual(agg_2["bridge"]["computed_net_payable"], Decimal("36500.00"))
        self.assertEqual(agg_2["bridge"]["advance_remaining_after"], Decimal("331.25"))
        init_row = next(r for r in agg_2["bridge"]["rows"] if r["component_type"] == "Initial Retention")
        self.assertEqual(init_row["cumulative_current_amount"], Decimal("6556.25"))
        # Combined cash due across IPC-001 + IPC-002
        self.assertEqual(
            agg_1["bridge"]["computed_net_payable"] + agg_2["bridge"]["computed_net_payable"],
            Decimal("104900.00"),
        )

    def test_six_dual_layer_worked_cases_and_combined_cap_rate_mix(self):
        """Dual-Layer Plan §7.4 Cases 1..6 + combined cap & rate-mix decomposition."""
        # Case 1: 72 villas x 140 m3 x 1300 = 13,104,000; prior = 10,400,000 -> period = 2,704,000
        nodes_c1 = [
            {
                "boq_item_stage": f"V{i}",
                "executed_qty": Decimal("140"),
                "planned_qty": Decimal("140"),
                "percent_retention": Decimal("0"),
                "reference_rate": Decimal("1300"),
            }
            for i in range(1, 73)
        ]
        res1 = ipc_engine.compute_three_engine_item_rollup(
            nodes=nodes_c1,
            deduction_mode="weighted",
            frozen_gross_l=Decimal("13104000.00"),
        )
        self.assertEqual(res1["net_p"], Decimal("13104000.00"))
        self.assertEqual(res1["uncapped_net_b"], Decimal("13104000.00"))
        self.assertEqual(res1["total_variance"], Decimal("0.00"))
        self.assertEqual(
            ipc_engine.compute_period_movement(res1["net_p"], Decimal("10400000.00")),
            Decimal("2704000.00"),
        )

        # Case 2: 36 villas @ 0%, 36 villas @ 10% -> M=5%, net=12,448,800, variance=0
        nodes_c2 = [
            {"boq_item_stage": f"A{i}", "executed_qty": "140", "planned_qty": "140", "percent_retention": "0"}
            for i in range(36)
        ] + [
            {
                "boq_item_stage": f"B{i}",
                "executed_qty": "140",
                "planned_qty": "140",
                "percent_retention": "10",
            }
            for i in range(36)
        ]
        res2 = ipc_engine.compute_three_engine_item_rollup(
            nodes=nodes_c2,
            deduction_mode="weighted",
            frozen_gross_l=Decimal("13104000.00"),
            default_reference_rate=Decimal("1300"),
        )
        self.assertEqual(res2["progress_retention_pct"], Decimal("5"))
        self.assertEqual(res2["deduction_n"], Decimal("655200.00"))
        self.assertEqual(res2["net_p"], Decimal("12448800.00"))
        self.assertEqual(res2["total_variance"], Decimal("0.00"))

        # Case 3: Partial completion executed vs planned trap -> 8,892,000 (not 8,704,800)
        nodes_c3 = [
            {"boq_item_stage": f"A{i}", "executed_qty": "100", "planned_qty": "140", "percent_retention": "0"}
            for i in range(36)
        ] + [
            {
                "boq_item_stage": f"B{i}",
                "executed_qty": "100",
                "planned_qty": "140",
                "percent_retention": "10",
            }
            for i in range(36)
        ]
        res3 = ipc_engine.compute_three_engine_item_rollup(
            nodes=nodes_c3,
            deduction_mode="weighted",
            frozen_gross_l=Decimal("9360000.00"),
            default_reference_rate=Decimal("1300"),
        )
        self.assertEqual(res3["deduction_n"], Decimal("468000.00"))
        self.assertEqual(res3["net_p"], Decimal("8892000.00"))
        self.assertEqual(res3["uncapped_net_b"], Decimal("8892000.00"))
        self.assertNotEqual(res3["uncapped_net_b"], Decimal("8704800.00"))
        self.assertEqual(res3["total_variance"], Decimal("0.00"))

        # Case 4: Rate mix (36x100 @ 1300 M=0%, 36x100 @ 1200 M=10%)
        nodes_c4 = [
            {
                "boq_item_stage": f"A{i}",
                "executed_qty": "100",
                "planned_qty": "140",
                "percent_retention": "0",
                "reference_rate": "1300",
            }
            for i in range(36)
        ] + [
            {
                "boq_item_stage": f"B{i}",
                "executed_qty": "100",
                "planned_qty": "140",
                "percent_retention": "10",
                "reference_rate": "1200",
            }
            for i in range(36)
        ]
        res4 = ipc_engine.compute_three_engine_item_rollup(
            nodes=nodes_c4,
            deduction_mode="weighted",
            frozen_gross_l=Decimal("9000000.00"),
        )
        self.assertEqual(res4["net_p"], Decimal("8550000.00"))
        self.assertEqual(res4["uncapped_net_b"], Decimal("8568000.00"))
        self.assertEqual(res4["cap_artifact"], Decimal("0.00"))
        self.assertEqual(res4["rate_mix_signal"], Decimal("-18000.00"))
        self.assertEqual(res4["total_variance"], Decimal("-18000.00"))
        self.assertEqual(res4["m_effective"], Decimal("4.8"))

        # Combined cap + rate-mix: cap at 3,600 (50% of 7,200) -> L=4,500,000, P=4,275,000
        res4_capped = ipc_engine.compute_three_engine_item_rollup(
            nodes=nodes_c4,
            deduction_mode="weighted",
            frozen_gross_l=Decimal("4500000.00"),
            cap_qty=Decimal("3600"),
        )
        self.assertEqual(res4_capped["uncapped_net_b"], Decimal("8568000.00"))
        self.assertEqual(res4_capped["capped_net_b"], Decimal("4284000.00"))
        self.assertEqual(res4_capped["cap_artifact"], Decimal("-4284000.00"))
        self.assertEqual(res4_capped["rate_mix_signal"], Decimal("-9000.00"))
        self.assertEqual(res4_capped["total_variance"], Decimal("-4293000.00"))
        self.assertEqual(
            res4_capped["cap_artifact"] + res4_capped["rate_mix_signal"],
            res4_capped["total_variance"],
        )
        self.assertEqual(res4_capped["m_effective"], Decimal("4.8"))

        # Case 5 & 6: Aggregated BOQ total / Un-staged direct locations (28,440 x 40 = 1,137,600)
        res5 = ipc_engine.compute_three_engine_item_rollup(
            nodes=[
                {
                    "node_type": "BOQ Item",
                    "location_ref": "Zone-A",
                    "executed_qty": Decimal("28440"),
                    "planned_qty": Decimal("28440"),
                    "percent_retention": Decimal("0"),
                }
            ],
            deduction_mode="weighted",
            frozen_gross_l=ipc_engine.value_quantity_from_bands("28440", contract_unit_price="40")[
                "gross_value"
            ],
            default_reference_rate=Decimal("40"),
        )
        self.assertEqual(res5["net_p"], Decimal("1137600.00"))
        self.assertEqual(res5["total_variance"], Decimal("0.00"))

    def test_ad04_tolerance_worked_scenarios_and_bridge_guards(self):
        """PHASE2_IPC_PLAN.md §7.3 worked Scenarios A..F + AD-04 / DEC-05..DEC-08 guards."""
        policy = {
            "tolerance_reference_qty": "Original Tender Qty",
            "increase_tolerance_pct": "25",
            "decrease_tolerance_pct": "25",
            "vo_attention_threshold": "25",
            "rate_treatment_within_tolerance": "Contract Rate Unchanged",
            "rate_treatment_beyond_tolerance": "Require Approved Revised Rate / VO",
            "provisional_rate_authorization": 0,
            "provisional_rate_ceiling": "0",
        }

        # Scenario A: 120 <= 125 tolerance ceiling (within tolerance)
        scen_a = ipc_engine.evaluate_tolerance_ad04(
            original_qty="100",
            accepted_measured_cum_qty="120",
            target_certified_cum_qty="120",
            contract_unit_price="10",
            policy=policy,
        )
        self.assertEqual(scen_a["tolerance_ceiling_qty"], Decimal("125"))
        self.assertEqual(scen_a["within_tolerance_certifiable_qty"], Decimal("120"))
        self.assertEqual(scen_a["beyond_tolerance_exposure_qty"], Decimal("0"))
        self.assertFalse(scen_a["vo_attention_required"])
        self.assertEqual(scen_a["value_at_contract_rate"], Decimal("1200.00"))
        self.assertTrue(scen_a["can_certify_target_qty"])

        # Scenario B: 135 beyond 125 without VO -> VO Attention Required, blocked if target=135
        scen_b = ipc_engine.evaluate_tolerance_ad04(
            original_qty="100",
            accepted_measured_cum_qty="135",
            target_certified_cum_qty="135",
            contract_unit_price="10",
            policy=policy,
        )
        self.assertEqual(scen_b["within_tolerance_certifiable_qty"], Decimal("125"))
        self.assertEqual(scen_b["beyond_tolerance_exposure_qty"], Decimal("10"))
        self.assertTrue(scen_b["vo_attention_required"])
        self.assertEqual(scen_b["vo_attention_status"], "VO Attention Required")
        self.assertEqual(scen_b["value_at_contract_rate"], Decimal("1250.00"))
        self.assertEqual(scen_b["value_requiring_commercial_decision"], Decimal("100.00"))
        self.assertFalse(scen_b["can_certify_target_qty"])

        # Provisional rate authorized within ceiling vs exceeding ceiling
        prov_pol = {
            **policy,
            "rate_treatment_beyond_tolerance": "Allow Authorized Provisional Rate",
            "provisional_rate_authorization": 1,
            "provisional_rate_ceiling": "110",
        }
        prov_ok = ipc_engine.evaluate_tolerance_ad04(
            original_qty="100",
            accepted_measured_cum_qty="135",
            target_certified_cum_qty="135",
            contract_unit_price="10",
            authorized_provisional_rate="10.50",
            policy=prov_pol,
        )
        self.assertTrue(prov_ok["can_certify_target_qty"])
        prov_bad = ipc_engine.evaluate_tolerance_ad04(
            original_qty="100",
            accepted_measured_cum_qty="135",
            target_certified_cum_qty="135",
            contract_unit_price="10",
            authorized_provisional_rate="12.00",
            policy=prov_pol,
        )
        self.assertFalse(prov_bad["can_certify_target_qty"])

        # Scenario C: Formal Revision 100 -> 140 (Excess Above Tender) + rate bands
        bands_c = [
            {"from_qty": "0", "to_qty": "100", "qty": "100", "rate": "10"},
            {"from_qty": "100", "to_qty": "140", "qty": "40", "rate": "12"},
        ]
        scen_c_tol = ipc_engine.evaluate_tolerance_ad04(
            original_qty="100",
            revised_approved_qty="140",
            accepted_measured_cum_qty="130",
            target_certified_cum_qty="130",
            rate_bands=bands_c,
            contract_unit_price="10",
            policy=policy,
            approved_vo_covers_qty=True,
        )
        self.assertFalse(scen_c_tol["vo_attention_required"])
        self.assertEqual(scen_c_tol["vo_attention_status"], "Covered by Approved VO/Revision")
        self.assertEqual(scen_c_tol["value_at_contract_rate"], Decimal("1360.00"))
        self.assertTrue(scen_c_tol["can_certify_target_qty"])

        # Scenario D: Whole quantity retroactive 130 @ 12 -> 1560 (period delta vs 1000 = +560)
        val_d = ipc_engine.value_quantity_from_bands(
            "130",
            rate_bands=[{"from_qty": "0", "to_qty": "130", "qty": "130", "rate": "12"}],
            contract_unit_price="10",
        )
        self.assertEqual(val_d["gross_value"], Decimal("1560.00"))
        self.assertEqual(
            ipc_engine.compute_period_movement(val_d["gross_value"], "1000.00"), Decimal("560.00")
        )

        # Scenario E: Linked -1 correction in Band 2 (120 -> 119 => 1228.00, delta -12.00)
        val_e1 = ipc_engine.value_quantity_from_bands("120", rate_bands=bands_c, contract_unit_price="10")
        val_e2 = ipc_engine.value_quantity_from_bands("119", rate_bands=bands_c, contract_unit_price="10")
        self.assertEqual(val_e2["gross_value"], Decimal("1228.00"))
        self.assertEqual(
            ipc_engine.compute_period_movement(val_e2["gross_value"], val_e1["gross_value"]),
            Decimal("-12.00"),
        )

        # Scenario F: factor = 0.3333 -> 30 vs 10 => 99.99 - 33.33 = 66.66
        val_f1 = ipc_engine.value_quantity_from_bands("10", contract_unit_price="10", factor="0.3333")
        val_f2 = ipc_engine.value_quantity_from_bands("30", contract_unit_price="10", factor="0.3333")
        self.assertEqual(val_f1["gross_value"], Decimal("33.33"))
        self.assertEqual(val_f2["gross_value"], Decimal("99.99"))
        self.assertEqual(
            ipc_engine.compute_period_movement(val_f2["gross_value"], val_f1["gross_value"]), Decimal("66.66")
        )

        # Decrease beyond floor tolerance (-25% => floor 75, target 60)
        dec_res = ipc_engine.evaluate_tolerance_ad04(
            original_qty="100",
            accepted_measured_cum_qty="60",
            target_certified_cum_qty="60",
            contract_unit_price="10",
            policy=policy,
        )
        self.assertEqual(dec_res["tolerance_floor_qty"], Decimal("75"))
        self.assertTrue(dec_res["vo_attention_required"])
        self.assertEqual(dec_res["vo_attention_status"], "Decrease Beyond Tolerance")

        # Bridge guards: separate Initial & Final Retention, negative Stockpiled Materials (FD-22), Price Diff (FD-23),
        # VAT-inclusive rejects unreasoned VAT Added, vat_withholding_applies=0 rejects unreasoned VAT Withheld, advance cap
        good_bridge = ipc_engine.validate_financial_summary_bridge(
            [
                {
                    "component_type": "Gross Certified Work (Original)",
                    "system_calculated_amount": "10000.00",
                    "owner_certified_amount": "10000.00",
                    "approved_amount": "10000.00",
                },
                {
                    "component_type": "Stockpiled Materials (Net)",
                    "system_calculated_amount": "0",
                    "owner_certified_amount": "-500.00",
                    "approved_amount": "-500.00",
                },
                {
                    "component_type": "Materials Price Differences",
                    "system_calculated_amount": "0",
                    "owner_certified_amount": "250.00",
                    "approved_amount": "250.00",
                },
                {
                    "component_type": "Initial Retention",
                    "system_calculated_amount": "0",
                    "owner_certified_amount": "500.00",
                    "approved_amount": "500.00",
                },
                {
                    "component_type": "Final Retention",
                    "system_calculated_amount": "0",
                    "owner_certified_amount": "250.00",
                    "approved_amount": "250.00",
                },
                {
                    "component_type": "Advance Recovery",
                    "system_calculated_amount": "0",
                    "owner_certified_amount": "1500.00",
                    "approved_amount": "1500.00",
                },
            ],
            prices_include_vat=True,
            vat_withholding_applies=False,
            advance_remaining_before="2000.00",
        )
        self.assertEqual(good_bridge["computed_net_payable"], Decimal("7500.00"))
        self.assertEqual(good_bridge["approved_initial_retention"], Decimal("500.00"))
        self.assertEqual(good_bridge["approved_final_retention"], Decimal("250.00"))
        self.assertEqual(good_bridge["advance_remaining_after"], Decimal("500.00"))

        with self.assertRaises(ValueError):
            ipc_engine.validate_financial_summary_bridge(
                [
                    {
                        "component_type": "VAT Added",
                        "system_calculated_amount": "0",
                        "owner_certified_amount": "100.00",
                        "approved_amount": "100.00",
                    }
                ],
                prices_include_vat=True,
            )

        with self.assertRaises(ValueError):
            ipc_engine.validate_financial_summary_bridge(
                [
                    {
                        "component_type": "VAT Withheld",
                        "system_calculated_amount": "0",
                        "owner_certified_amount": "100.00",
                        "approved_amount": "100.00",
                    }
                ],
                vat_withholding_applies=False,
            )

        with self.assertRaises(ValueError):
            ipc_engine.validate_financial_summary_bridge(
                [
                    {
                        "component_type": "Advance Recovery",
                        "system_calculated_amount": "0",
                        "owner_certified_amount": "3000.00",
                        "approved_amount": "3000.00",
                    }
                ],
                advance_remaining_before="2000.00",
            )

    def test_slice_2b_invoice_bridge_regimes_tieout_and_fd12(self):
        """DEC-03 / provisional FD-07 Regimes A/B/C, VAT-inclusive, tolerance edges, and FD-12."""
        # Regime A (IPC-002 walkthrough): 45,625.00 + 2,281.25 = 47,906.25 -> 36,500.00 cash due
        rows_a = [
            {"component_type": "Gross Certified Work (Original)", "approved_amount": "45625.00"},
            {"component_type": "VAT Added", "approved_amount": "2281.25"},
            {"component_type": "VAT Withheld", "approved_amount": "2281.25"},
            {"component_type": "Initial Retention", "approved_amount": "2281.25"},
            {"component_type": "Advance Recovery", "approved_amount": "6843.75"},
            {"component_type": "Approved Net Payable", "approved_amount": "36500.00"},
        ]
        bridge_a = ipc_engine.compute_ipc_invoice_bridge_totals(rows_a)
        self.assertEqual(bridge_a["gross_certified_work"], Decimal("45625.00"))
        self.assertEqual(bridge_a["expected_invoice_net_before_vat"], Decimal("45625.00"))
        self.assertEqual(bridge_a["vat_added"], Decimal("2281.25"))
        self.assertEqual(bridge_a["expected_invoice_grand_total"], Decimal("47906.25"))
        self.assertEqual(bridge_a["total_settlement_deductions"], Decimal("11406.25"))
        self.assertEqual(bridge_a["approved_net_payable"], Decimal("36500.00"))
        self.assertTrue(bridge_a["requires_sales_invoice"])

        tie_a = ipc_engine.validate_sales_invoice_ipc_tieout(
            bridge_totals=bridge_a,
            sales_invoice_grand_total="47906.25",
            sales_invoice_net_total="45625.00",
            sales_invoice_taxes_total="2281.25",
            disable_rounded_total=1,
            prices_include_vat=False,
            rounding_tolerance="0.01",
        )
        self.assertTrue(tie_a["is_reconciled"], tie_a["reasons"])
        self.assertEqual(tie_a["reconciled_cash_due"], Decimal("36500.00"))

        # Regime B (Pilot working assumption: 36% x 14% = 2,299.50; 20% VAT WHT = 459.90; 1% WHT = 456.25)
        rows_b = [
            {"component_type": "Gross Certified Work (Original)", "approved_amount": "45625.00"},
            {"component_type": "VAT Added", "approved_amount": "2299.50"},
            {"component_type": "VAT Withheld", "approved_amount": "459.90"},
            {"component_type": "Tax Withholding", "approved_amount": "456.25"},
            {"component_type": "Initial Retention", "approved_amount": "2281.25"},
            {"component_type": "Advance Recovery", "approved_amount": "6843.75"},
            {"component_type": "Approved Net Payable", "approved_amount": "37883.35"},
        ]
        bridge_b = ipc_engine.compute_ipc_invoice_bridge_totals(rows_b)
        self.assertEqual(bridge_b["expected_invoice_grand_total"], Decimal("47924.50"))
        self.assertEqual(bridge_b["total_settlement_deductions"], Decimal("10041.15"))
        self.assertEqual(bridge_b["approved_net_payable"], Decimal("37883.35"))
        self.assertTrue(bridge_b["requires_sales_invoice"])
        tie_b = ipc_engine.validate_sales_invoice_ipc_tieout(
            bridge_totals=bridge_b,
            sales_invoice_grand_total="47924.50",
            sales_invoice_net_total="45625.00",
            sales_invoice_taxes_total="2299.50",
            disable_rounded_total=1,
            prices_include_vat=False,
        )
        self.assertTrue(tie_b["is_reconciled"], tie_b["reasons"])

        # Regime C (New 14% general: VAT 6,387.50 -> 52,012.50 gross; 20% VAT WHT = 1,277.50; 1% = 456.25)
        rows_c = [
            {"component_type": "Gross Certified Work (Original)", "approved_amount": "45625.00"},
            {"component_type": "VAT Added", "approved_amount": "6387.50"},
            {"component_type": "VAT Withheld", "approved_amount": "1277.50"},
            {"component_type": "Tax Withholding", "approved_amount": "456.25"},
            {"component_type": "Initial Retention", "approved_amount": "2281.25"},
            {"component_type": "Advance Recovery", "approved_amount": "6843.75"},
            {"component_type": "Approved Net Payable", "approved_amount": "41153.75"},
        ]
        bridge_c = ipc_engine.compute_ipc_invoice_bridge_totals(rows_c)
        self.assertEqual(bridge_c["expected_invoice_grand_total"], Decimal("52012.50"))
        self.assertEqual(bridge_c["approved_net_payable"], Decimal("41153.75"))
        tie_c = ipc_engine.validate_sales_invoice_ipc_tieout(
            bridge_totals=bridge_c,
            sales_invoice_grand_total="52012.50",
            sales_invoice_net_total="45625.00",
            sales_invoice_taxes_total="6387.50",
            disable_rounded_total=1,
            prices_include_vat=False,
        )
        self.assertTrue(tie_c["is_reconciled"], tie_c["reasons"])

        # prices_include_vat = 1: expected_invoice_grand_total == gross_certified_work, no double-count
        rows_inc = [
            {"component_type": "Gross Certified Work (Original)", "approved_amount": "47906.25"},
            {"component_type": "VAT Added", "approved_amount": "0.00"},
            {"component_type": "Initial Retention", "approved_amount": "2281.25"},
            {"component_type": "Approved Net Payable", "approved_amount": "45625.00"},
        ]
        bridge_inc = ipc_engine.compute_ipc_invoice_bridge_totals(rows_inc)
        self.assertEqual(bridge_inc["expected_invoice_grand_total"], Decimal("47906.25"))
        tie_inc = ipc_engine.validate_sales_invoice_ipc_tieout(
            bridge_totals=bridge_inc,
            sales_invoice_grand_total="47906.25",
            sales_invoice_net_total="45625.00",
            sales_invoice_taxes_total="2281.25",
            disable_rounded_total=1,
            prices_include_vat=True,
        )
        self.assertTrue(tie_inc["is_reconciled"], tie_inc["reasons"])

        # disable_rounded_total = 0 rejection
        tie_no_disable = ipc_engine.validate_sales_invoice_ipc_tieout(
            bridge_totals=bridge_a,
            sales_invoice_grand_total="47906.25",
            sales_invoice_net_total="45625.00",
            sales_invoice_taxes_total="2281.25",
            disable_rounded_total=0,
        )
        self.assertFalse(tie_no_disable["is_reconciled"])
        self.assertTrue(any("disable_rounded_total = 1" in r for r in tie_no_disable["reasons"]))

        # Within tolerance (<= 0.01) vs beyond tolerance (> 0.01)
        tie_tol_ok = ipc_engine.validate_sales_invoice_ipc_tieout(
            bridge_totals=bridge_a,
            sales_invoice_grand_total="47906.26",
            sales_invoice_net_total="45625.01",
            sales_invoice_taxes_total="2281.25",
            disable_rounded_total=1,
            rounding_tolerance="0.01",
        )
        self.assertTrue(tie_tol_ok["is_reconciled"], tie_tol_ok["reasons"])

        tie_tol_bad = ipc_engine.validate_sales_invoice_ipc_tieout(
            bridge_totals=bridge_a,
            sales_invoice_grand_total="47906.27",
            sales_invoice_net_total="45625.00",
            sales_invoice_taxes_total="2281.25",
            disable_rounded_total=1,
            rounding_tolerance="0.01",
        )
        self.assertFalse(tie_tol_bad["is_reconciled"])
        self.assertEqual(tie_tol_bad["gross_variance"], Decimal("0.02"))

        # net_total / taxes mismatch rejection
        tie_split_bad = ipc_engine.validate_sales_invoice_ipc_tieout(
            bridge_totals=bridge_a,
            sales_invoice_grand_total="47906.25",
            sales_invoice_net_total="45000.00",
            sales_invoice_taxes_total="2906.25",
            disable_rounded_total=1,
            rounding_tolerance="0.01",
        )
        self.assertFalse(tie_split_bad["is_reconciled"])
        self.assertEqual(len(tie_split_bad["reasons"]), 2)

        # FD-12: positive period work + deductions netting to 0.00 cash -> still requires Sales Invoice
        rows_fd12_pos = [
            {"component_type": "Gross Certified Work (Original)", "approved_amount": "45625.00"},
            {"component_type": "VAT Added", "approved_amount": "2281.25"},
            {"component_type": "Advance Recovery", "approved_amount": "47906.25"},
            {"component_type": "Approved Net Payable", "approved_amount": "0.00"},
        ]
        bridge_fd12_pos = ipc_engine.compute_ipc_invoice_bridge_totals(rows_fd12_pos)
        self.assertEqual(bridge_fd12_pos["expected_invoice_grand_total"], Decimal("47906.25"))
        self.assertEqual(bridge_fd12_pos["approved_net_payable"], Decimal("0.00"))
        self.assertTrue(bridge_fd12_pos["requires_sales_invoice"])

        # True 0.00 work + 0.00 cash -> Zero-Net Closed (requires_sales_invoice == False)
        rows_fd12_zero = [
            {"component_type": "Gross Certified Work (Original)", "approved_amount": "0.00"},
            {"component_type": "VAT Added", "approved_amount": "0.00"},
            {"component_type": "Approved Net Payable", "approved_amount": "0.00"},
        ]
        bridge_fd12_zero = ipc_engine.compute_ipc_invoice_bridge_totals(rows_fd12_zero)
        self.assertEqual(bridge_fd12_zero["expected_invoice_grand_total"], Decimal("0.00"))
        self.assertEqual(bridge_fd12_zero["approved_net_payable"], Decimal("0.00"))
        self.assertFalse(bridge_fd12_zero["requires_sales_invoice"])


if __name__ == "__main__":
    unittest.main()
