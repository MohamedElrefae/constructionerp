"""Slice 3B closure: bind the resolved principal recovery limit into schedule verification.

The historical ``v1`` schedule fingerprint deliberately omitted ``principal_limit``.  New
pending schedules, cutovers and exceptions use ``v2`` which binds it.  Applied historical
schedules stay on ``v1`` and are re-checked against their frozen snapshot principal settings
with a fail-closed mismatch.
"""

from __future__ import annotations

import importlib.util
import json
import unittest
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location(
    "slice3b_principal_base", HERE / "test_ipc_slice_3b_offline.py"
)
slice3b = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(slice3b)

_runtime = slice3b._runtime
_DictObj = slice3b._DictObj
_dec = slice3b._dec


def _principal_rule(*, principal, cap="200000", flag=None):
    rule = {
        "rule_code": "30",
        "sequence": 30,
        "deduction_type": "ADV",
        "summary_bucket": "Advance Recovery",
        "calculation_method": "Cumulative-to-Date Delta",
        "trigger_cadence": "Every IPC (Automated)",
        "formula_mode": "Percentage of Base",
        "base_reference": "Cumulative Certified Work (Total)",
        "rate_pct": "15",
        "cap_amount": cap,
        "cap_amount_specified": 1 if cap not in (None, "") else 0,
        "opening_cum_amount": "60000",
        "principal_limit": principal,
    }
    if flag is not None:
        rule["principal_limit_specified"] = flag
    return rule


def _profile_wrapper(rules):
    return {"deduction_rules": [dict(rule) for rule in rules]}


def _legacy_snapshot_without_principal(rt, rules):
    rows = json.loads(rt.ipc_service.schedule_to_snapshot_json(rules))
    for row in rows:
        row.pop("principal_limit", None)
    return json.dumps(rows, sort_keys=True)


class TestPrincipalHashBinding(unittest.TestCase):
    def test_v2_binds_principal_while_legacy_hash_stays_stable(self):
        with _runtime() as rt:
            base = _principal_rule(principal="", cap="200000")
            legacy_absent = rt.ipc_service.compute_rule_schedule_sha256([base])
            v2_absent = rt.ipc_service.compute_rule_schedule_sha256_v2([base])
            # No principal anywhere: the two versions are byte-identical.
            self.assertEqual(legacy_absent, v2_absent)

            positive = _principal_rule(principal="200000")
            legacy_positive = rt.ipc_service.compute_rule_schedule_sha256([positive])
            v2_positive = rt.ipc_service.compute_rule_schedule_sha256_v2([positive])
            # The legacy fingerprint never sees the principal.
            self.assertEqual(legacy_positive, legacy_absent)
            self.assertNotEqual(v2_positive, v2_absent)

            altered = _principal_rule(principal="150000")
            self.assertEqual(rt.ipc_service.compute_rule_schedule_sha256([altered]), legacy_positive)
            self.assertNotEqual(rt.ipc_service.compute_rule_schedule_sha256_v2([altered]), v2_positive)

            zero = _principal_rule(principal=0, flag=1)
            ambiguous = _principal_rule(principal=0)
            self.assertEqual(
                rt.ipc_service.compute_rule_schedule_sha256([zero]),
                rt.ipc_service.compute_rule_schedule_sha256([ambiguous]),
            )
            self.assertNotEqual(
                rt.ipc_service.compute_rule_schedule_sha256_v2([zero]),
                rt.ipc_service.compute_rule_schedule_sha256_v2([ambiguous]),
            )

    def test_snapshot_serializes_resolved_principal_limit(self):
        with _runtime() as rt:
            positive = json.loads(
                rt.ipc_service.schedule_to_snapshot_json([_principal_rule(principal="200000")])
            )
            self.assertEqual(positive[0]["principal_limit"], "200000")

            explicit_zero = json.loads(
                rt.ipc_service.schedule_to_snapshot_json([_principal_rule(principal=0, flag=1)])
            )
            self.assertEqual(explicit_zero[0]["principal_limit"], "0")

            absent = json.loads(rt.ipc_service.schedule_to_snapshot_json([_principal_rule(principal=0)]))
            self.assertEqual(absent[0]["principal_limit"], "")

            # A ticked flag with no value must not fall back to an unsigned omission.
            with self.assertRaises(rt.ipc_deductions.IPCValidationError):
                rt.ipc_service.schedule_to_snapshot_json([_principal_rule(principal="", flag=1)])

    def test_new_pending_cutover_and_exception_bind_v2(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt)
            rt.frappe.session.user = "comm@test.local"
            cut = rt.ipc_service.record_deduction_cutover(
                "PROF-ST",
                cutover_reference="CUT-PRINCIPAL-V2",
                cutover_date="2026-01-02",
                source_mode="Manual",
                openings=[
                    {"rule_code": code, "summary_bucket": bucket, "opening_cum_amount": amount}
                    for code, bucket, amount in slice3b._openings()
                ],
            )
            rules = rt.ipc_service._rule_schedule_payload(
                rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            )
            self.assertEqual(cut.schedule_hash, rt.ipc_service.compute_rule_schedule_sha256_v2(rules))
            self.assertNotEqual(cut.schedule_hash, rt.ipc_service.compute_rule_schedule_sha256(rules))

            rt.frappe.session.user = "comm@test.local"
            rt.ipc_service.record_deduction_exception(
                "PROF-ST",
                rule_code="30",
                period_start="2026-01-02",
                period_end="2026-02-28",
                system_cum_amount="200000",
                approved_cum_amount="200000",
                reference="EXC-PRINCIPAL-V2",
                supporting_evidence="Synthetic principal binding regression.",
            )
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            record = json.loads(profile.deduction_exceptions_json)[0]
            self.assertEqual(record["schedule_hash"], rt.ipc_service.compute_rule_schedule_sha256_v2(rules))
            self.assertEqual(record["schedule_hash_version"], rt.ipc_service.RULE_SCHEDULE_HASH_VERSION)


class TestLegacyFrozenPrincipalVerification(unittest.TestCase):
    def test_new_snapshot_principal_mismatch_fails_closed(self):
        with _runtime() as rt:
            rules = rt.ipc_service._rule_schedule_payload(
                _profile_wrapper([_principal_rule(principal="200000")])
            )
            snapshot = rt.ipc_service.schedule_to_snapshot_json(rules)
            self.assertIsNone(rt.ipc_service._frozen_schedule_principal_error({}, rules, snapshot, label="L"))
            altered = [dict(row) for row in rules]
            altered[0]["principal_limit"] = "150000"
            self.assertIn(
                "principal",
                rt.ipc_service._frozen_schedule_principal_error({}, altered, snapshot, label="L"),
            )

    def test_legacy_snapshot_without_principal_ties_to_signed_cap(self):
        with _runtime() as rt:
            rules = rt.ipc_service._rule_schedule_payload(
                _profile_wrapper([_principal_rule(principal="200000")])
            )
            legacy_snapshot = _legacy_snapshot_without_principal(rt, rules)
            # The real pilot snapshot predates principal serialization; it is usable only
            # while the live principal equals the legacy-signed cap.
            self.assertIsNone(
                rt.ipc_service._frozen_schedule_principal_error({}, rules, legacy_snapshot, label="L")
            )
            altered = [dict(row) for row in rules]
            altered[0]["principal_limit"] = "150000"
            self.assertIn(
                "signed cap",
                rt.ipc_service._frozen_schedule_principal_error({}, altered, legacy_snapshot, label="L"),
            )
            # A deliberate zero principal is not the signed cap and must fail closed.
            zero_rules = rt.ipc_service._rule_schedule_payload(
                _profile_wrapper([_principal_rule(principal=0, flag=1)])
            )
            self.assertIn(
                "signed cap",
                rt.ipc_service._frozen_schedule_principal_error({}, zero_rules, legacy_snapshot, label="L"),
            )

    def test_legacy_snapshot_with_absent_principal_rule_passes(self):
        with _runtime() as rt:
            rules = rt.ipc_service._rule_schedule_payload(
                _profile_wrapper([_principal_rule(principal="", cap="")])
            )
            legacy_snapshot = _legacy_snapshot_without_principal(rt, rules)
            self.assertIsNone(
                rt.ipc_service._frozen_schedule_principal_error({}, rules, legacy_snapshot, label="L")
            )


class TestActiveAndFrozenVerificationInvalidates(unittest.TestCase):
    def test_altered_principal_invalidates_v2_active_schedule(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt)
            result, _cut = slice3b._activate_assisted(rt)
            self.assertTrue(result["activated"], result)
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            self.assertTrue(rt.ipc_service._is_assisted_deductions(profile))
            rows = [
                (r.as_dict() if callable(getattr(r, "as_dict", None)) else dict(r))
                for r in profile.deduction_rules
            ]
            rows[2]["principal_limit"] = "150000"
            profile.set("deduction_rules", rows)
            with rt.ipc_service._profile_transition_context(profile.name):
                profile.save()
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            self.assertFalse(rt.ipc_service._is_assisted_deductions(profile))

    def test_altered_principal_invalidates_legacy_active_and_frozen_certificate(self):
        with _runtime() as rt:
            slice3b._seed_assisted_standalone(rt)
            result, cut = slice3b._activate_assisted(rt)
            self.assertTrue(result["activated"], result)
            shadow = slice3b._default_shadow(rt)
            profile = slice3b._force_activate_for_fixture(rt, "PROF-ST", cut, shadow)
            # Simulate the historical snapshot serializer: no principal key at all.
            rows = json.loads(profile.deduction_schedule_snapshot)
            for row in rows:
                row.pop("principal_limit", None)
            with rt.ipc_service._profile_transition_context(profile.name):
                profile.deduction_schedule_snapshot = json.dumps(rows, sort_keys=True)
                profile.save()
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            self.assertTrue(rt.ipc_service._is_assisted_deductions(profile))

            live_rules = [
                (r.as_dict() if callable(getattr(r, "as_dict", None)) else dict(r))
                for r in profile.deduction_rules
            ]
            legacy_hash = rt.ipc_service.compute_rule_schedule_sha256(live_rules)
            frozen_doc = _DictObj(
                {
                    "deduction_calculation_mode_snapshot": "Policy Assisted",
                    "deduction_schedule_hash": legacy_hash,
                    "deduction_schedule_snapshot": rt.ipc_service.schedule_to_snapshot_json(live_rules),
                    "ipc_period_start": "2026-01-02",
                }
            )
            rt.ipc_service._assert_assisted_schedule_binding(frozen_doc, profile)

            live_rules[2]["principal_limit"] = "150000"
            profile.set("deduction_rules", live_rules)
            with rt.ipc_service._profile_transition_context(profile.name):
                profile.save()
            profile = rt.frappe.get_doc("Contract Commercial Profile", "PROF-ST")
            self.assertFalse(rt.ipc_service._is_assisted_deductions(profile))
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service._assert_assisted_schedule_binding(frozen_doc, profile)
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service._assert_frozen_schedule_principal(
                    profile,
                    rt.ipc_service._rule_schedule_payload(profile),
                    frozen_doc.deduction_schedule_snapshot,
                    label="Frozen certificate",
                )


class TestDeskCapClear(unittest.TestCase):
    def test_unchecking_positive_cap_clears_the_stored_value(self):
        with _runtime() as rt:
            reconcile = rt.ipc_deductions.reconcile_optional_numeric_flags
            updates = reconcile(
                {"rule_code": "30", "cap_amount": 6000, "cap_amount_specified": 0},
                {"cap_amount": 6000, "cap_amount_specified": 1},
            )
            self.assertEqual(updates, {"cap_amount": 0})
            # A first save of a legacy positive value keeps its presence.
            self.assertEqual(
                reconcile(
                    {"rule_code": "30", "cap_amount": "6000", "cap_amount_specified": 0},
                    None,
                ),
                {"cap_amount_specified": 1},
            )
            # Ticking the flag with no value is rejected, including for an exact zero.
            with self.assertRaises(rt.ipc_deductions.IPCValidationError):
                reconcile(
                    {"rule_code": "30", "cap_amount": "", "cap_amount_specified": 1},
                    None,
                )
            # An already-unflagged zero is never re-flagged.
            self.assertEqual(
                reconcile(
                    {"rule_code": "30", "cap_amount": 0, "cap_amount_specified": 0},
                    {"cap_amount": 0, "cap_amount_specified": 0},
                ),
                {},
            )
            # Once cleared, resolving the row yields an unbounded cap.
            cleared = {"rule_code": "30", "cap_amount": 0, "cap_amount_specified": 0}
            self.assertIsNone(rt.ipc_deductions.resolve_optional_numeric(cleared, "cap_amount"))
            self.assertEqual(
                rt.ipc_deductions.resolve_optional_numeric(
                    {"rule_code": "30", "cap_amount": 0, "cap_amount_specified": 1}, "cap_amount"
                ),
                Decimal("0"),
            )


if __name__ == "__main__":
    unittest.main()
