import importlib.util
from decimal import Decimal
from pathlib import Path
import unittest

_MOD_PATH = Path(__file__).resolve().parents[1] / "construction" / "services" / "boq_valuation.py"
_SPEC = importlib.util.spec_from_file_location("boq_valuation", _MOD_PATH)
boq_valuation = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(boq_valuation)

RATE_BASIS_EXCESS_TENDER = boq_valuation.RATE_BASIS_EXCESS_TENDER
RATE_BASIS_EXCESS_THRESHOLD = boq_valuation.RATE_BASIS_EXCESS_THRESHOLD
RATE_BASIS_PROSPECTIVE = boq_valuation.RATE_BASIS_PROSPECTIVE
RATE_BASIS_UNCHANGED = boq_valuation.RATE_BASIS_UNCHANGED
RATE_BASIS_WHOLE = boq_valuation.RATE_BASIS_WHOLE
RULE_VERSION_V2 = boq_valuation.RULE_VERSION_V2
compute_revision_valuation = boq_valuation.compute_revision_valuation
evaluate_bands = boq_valuation.evaluate_bands
evaluate_item_revised_value = boq_valuation.evaluate_item_revised_value
parse_bands = boq_valuation.parse_bands


class TestBOQValuationRules(unittest.TestCase):
    def test_excess_above_tender_100_at_10_plus_30_at_12_equals_1360(self):
        result = compute_revision_valuation(
            original_qty=100,
            previous_qty=100,
            revised_qty=130,
            contract_unit_price=10,
            previous_unit_price=10,
            revised_unit_price=12,
            factor=1,
            rate_application_basis=RATE_BASIS_EXCESS_TENDER,
        )
        self.assertEqual(result["financial_rule_version"], RULE_VERSION_V2)
        self.assertEqual(result["previous_value"], Decimal("1000.000000"))
        self.assertEqual(result["revised_value"], Decimal("1360.000000"))
        self.assertEqual(result["delta_value"], Decimal("360.000000"))
        self.assertEqual(result["effective_boundary_qty"], Decimal("100"))
        self.assertEqual(len(result["bands"]), 2)
        self.assertEqual(evaluate_bands(result["bands_json"], factor=1), Decimal("1360.000000"))

    def test_whole_quantity_130_at_12_equals_1560(self):
        result = compute_revision_valuation(
            original_qty=100,
            previous_qty=100,
            revised_qty=130,
            contract_unit_price=10,
            previous_unit_price=10,
            revised_unit_price=12,
            factor=1,
            rate_application_basis=RATE_BASIS_WHOLE,
        )
        self.assertEqual(result["revised_value"], Decimal("1560.000000"))
        self.assertEqual(result["delta_value"], Decimal("560.000000"))
        self.assertEqual(len(result["bands"]), 1)

    def test_excess_above_threshold_and_threshold_equality(self):
        above = compute_revision_valuation(
            original_qty=100,
            previous_qty=100,
            revised_qty=130,
            contract_unit_price=10,
            previous_unit_price=10,
            revised_unit_price=12,
            factor=1,
            rate_application_basis=RATE_BASIS_EXCESS_THRESHOLD,
            threshold_pct=25,
        )
        self.assertEqual(above["effective_boundary_qty"], Decimal("125"))
        self.assertEqual(above["revised_value"], Decimal("1310.000000"))

        equal = compute_revision_valuation(
            original_qty=100,
            previous_qty=100,
            revised_qty=125,
            contract_unit_price=10,
            previous_unit_price=10,
            revised_unit_price=12,
            factor=1,
            rate_application_basis=RATE_BASIS_EXCESS_THRESHOLD,
            threshold_pct=25,
        )
        self.assertEqual(equal["revised_value"], Decimal("1250.000000"))
        self.assertEqual(len(equal["bands"]), 1)

    def test_prospective_from_effective_qty_and_validation(self):
        prospective = compute_revision_valuation(
            original_qty=100,
            previous_qty=100,
            revised_qty=130,
            contract_unit_price=10,
            previous_unit_price=10,
            revised_unit_price=12,
            factor=1,
            rate_application_basis=RATE_BASIS_PROSPECTIVE,
            effective_qty=60,
        )
        self.assertEqual(prospective["revised_value"], Decimal("1440.000000"))
        self.assertEqual(prospective["delta_value"], Decimal("440.000000"))

        with self.assertRaises(ValueError):
            compute_revision_valuation(
                original_qty=100,
                previous_qty=100,
                revised_qty=130,
                contract_unit_price=10,
                revised_unit_price=12,
                rate_application_basis=RATE_BASIS_PROSPECTIVE,
                effective_qty=None,
            )

        with self.assertRaises(ValueError):
            compute_revision_valuation(
                original_qty=100,
                previous_qty=100,
                revised_qty=130,
                contract_unit_price=10,
                revised_unit_price=12,
                rate_application_basis=RATE_BASIS_PROSPECTIVE,
                effective_qty=140,
            )

    def test_reductions_across_bands_and_omission(self):
        initial = compute_revision_valuation(
            original_qty=100,
            previous_qty=100,
            revised_qty=130,
            contract_unit_price=10,
            previous_unit_price=10,
            revised_unit_price=12,
            factor=1,
            rate_application_basis=RATE_BASIS_EXCESS_TENDER,
        )
        red_1 = compute_revision_valuation(
            original_qty=100,
            previous_qty=130,
            revised_qty=110,
            contract_unit_price=10,
            previous_unit_price=12,
            revised_unit_price=10,
            factor=1,
            rate_application_basis=RATE_BASIS_UNCHANGED,
            previous_bands=initial["bands_json"],
        )
        self.assertEqual(red_1["previous_value"], Decimal("1360.000000"))
        self.assertEqual(red_1["revised_value"], Decimal("1120.000000"))
        self.assertEqual(red_1["delta_value"], Decimal("-240.000000"))

        red_2 = compute_revision_valuation(
            original_qty=100,
            previous_qty=110,
            revised_qty=80,
            contract_unit_price=10,
            previous_unit_price=10,
            revised_unit_price=10,
            factor=1,
            rate_application_basis=RATE_BASIS_UNCHANGED,
            previous_bands=red_1["bands_json"],
        )
        self.assertEqual(red_2["previous_value"], Decimal("1120.000000"))
        self.assertEqual(red_2["revised_value"], Decimal("800.000000"))
        self.assertEqual(red_2["delta_value"], Decimal("-320.000000"))
        self.assertEqual(len(red_2["bands"]), 1)

        omitted = compute_revision_valuation(
            original_qty=100,
            previous_qty=80,
            revised_qty=0,
            contract_unit_price=10,
            previous_unit_price=10,
            revised_unit_price=0,
            factor=1,
            previous_bands=red_2["bands_json"],
            is_omission=True,
        )
        self.assertEqual(omitted["revised_value"], Decimal("0.000000"))
        self.assertEqual(omitted["delta_value"], Decimal("-800.000000"))
        self.assertEqual(parse_bands(omitted["bands_json"]), [])

    def test_factor_other_than_one_and_rounding(self):
        scaled = compute_revision_valuation(
            original_qty=100,
            previous_qty=100,
            revised_qty=130,
            contract_unit_price=10,
            previous_unit_price=10,
            revised_unit_price=12,
            factor=Decimal("1.5"),
            rate_application_basis=RATE_BASIS_EXCESS_TENDER,
        )
        self.assertEqual(scaled["previous_value"], Decimal("1500.000000"))
        self.assertEqual(scaled["revised_value"], Decimal("2040.000000"))
        self.assertEqual(scaled["delta_value"], Decimal("540.000000"))

        fractional = compute_revision_valuation(
            original_qty=Decimal("10"),
            previous_qty=Decimal("10"),
            revised_qty=Decimal("13"),
            contract_unit_price=Decimal("3.333333"),
            previous_unit_price=Decimal("3.333333"),
            revised_unit_price=Decimal("4.125"),
            factor=Decimal("0.75"),
            rate_application_basis=RATE_BASIS_EXCESS_TENDER,
            precision=2,
        )
        self.assertEqual(fractional["revised_value"], Decimal("34.28"))

    def test_evaluate_item_revised_value_banded_and_legacy_fallback(self):
        banded = compute_revision_valuation(
            original_qty=100,
            previous_qty=100,
            revised_qty=130,
            contract_unit_price=10,
            revised_unit_price=12,
            factor=1,
            rate_application_basis=RATE_BASIS_EXCESS_TENDER,
        )
        self.assertEqual(
            evaluate_item_revised_value(
                {
                    "current_rate_bands_json": banded["bands_json"],
                    "current_revised_qty": 130,
                    "current_revised_unit_price": 12,
                    "factor": 1,
                }
            ),
            Decimal("1360.000000"),
        )
        self.assertEqual(
            evaluate_item_revised_value(
                {
                    "current_rate_bands_json": "",
                    "current_revised_qty": 130,
                    "current_revised_unit_price": 12,
                    "factor": 1,
                }
            ),
            Decimal("1560.000000"),
        )


if __name__ == "__main__":
    unittest.main()
