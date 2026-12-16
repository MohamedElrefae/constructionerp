"""Offline server-side guard tests for PR 1 Desk actions."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("slice2c_desk_guards", HERE / "test_ipc_slice_2c_offline.py")
slice2c = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(slice2c)


def _seed_profile_and_boq(rt, *, approval_state="Draft", drafted_by="qs@test.local"):
    env = rt.env
    slice2c._seed_roles_and_master(env)
    env.insert_raw(
        "BOQ Header",
        {
            "name": "BOQ-PR1",
            "title": "PR1 Works",
            "project": "PROJ-NM",
            "status": "Locked",
            "total_contract_value": "500000",
        },
    )
    env.insert_raw(
        "BOQ Structure",
        {"name": "STR-PR1", "boq_header": "BOQ-PR1", "wbs_code": "1.1", "title": "Works"},
    )
    env.insert_raw(
        "BOQ Item",
        {
            "name": "ITEM-PR1",
            "boq_header": "BOQ-PR1",
            "structure": "STR-PR1",
            "unit": "m3",
            "quantity": "100",
            "original_qty": "100",
            "contract_unit_price": "5000",
            "factor": "1",
            "is_variation_item": 0,
            "quantity_certified": "0",
        },
    )
    env.insert_raw(
        "Contract Quantity Tolerance Policy",
        {
            "name": "TOL-DEFAULT",
            "policy_name": "Default Tolerance",
            "tolerance_basis": "115 Percent Reference",
            "upper_tolerance_pct": "15",
            "lower_tolerance_pct": "15",
        },
    )
    env.insert_raw(
        "Contract Commercial Profile",
        {
            "name": "PROF-PR1",
            "boq_header": "BOQ-PR1",
            "project": "PROJ-NM",
            "contract_reference": "CTR-PR1",
            "company": "NM Contracting",
            "customer": "NUCA Client",
            "currency": "EGP",
            "quantity_tolerance_policy": "TOL-DEFAULT",
            "approval_state": approval_state,
            "drafted_by": drafted_by,
            "deduction_mode": "none",
            "deduction_calculation_mode": "Manual Verified Summary",
            "rounding_precision": 2,
            "rounding_mode": "ROUND_HALF_UP",
            "vat_regime": "Law 157/2025 General (14%)",
            "vat_rate_pct": "14",
        },
    )


class TestPR1DeskServerGuards(unittest.TestCase):
    def test_activate_commercial_profile_enforces_flag_draft_state_sod_and_explicit_role(self):
        with slice2c._slice2c_runtime() as rt:
            _seed_profile_and_boq(rt, approval_state="Draft", drafted_by="qs@test.local")

            # Flag OFF rejected before activation
            rt.frappe.session.user = "comm@test.local"
            rt.env.flags["enable_ipc_certification"] = 0
            with self.assertRaisesRegex(rt.frappe.ValidationError, "Enable IPC Certification"):
                rt.ipc_service.activate_commercial_profile("PROF-PR1")

            # Administrator without explicit activator Has Role row rejected
            rt.env.flags["enable_ipc_certification"] = 1
            rt.frappe.session.user = "Administrator"
            with self.assertRaises(rt.frappe.PermissionError):
                rt.ipc_service.activate_commercial_profile("PROF-PR1")

            # Drafter self-activation rejected
            rt.env.add_user("drafter-mgr@test.local", ["Contracts Manager"])
            rt.env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-SELF",
                    "boq_header": "BOQ-PR1",
                    "project": "PROJ-NM",
                    "contract_reference": "CTR-PR1",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "quantity_tolerance_policy": "TOL-DEFAULT",
                    "approval_state": "Draft",
                    "drafted_by": "drafter-mgr@test.local",
                    "deduction_mode": "none",
                    "deduction_calculation_mode": "Manual Verified Summary",
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                },
            )
            rt.frappe.session.user = "drafter-mgr@test.local"
            with self.assertRaises(rt.frappe.PermissionError):
                rt.ipc_service.activate_commercial_profile("PROF-SELF")

            # Authorized non-drafter succeeds on Draft when flag is ON
            rt.frappe.session.user = "comm@test.local"
            activated = rt.ipc_service.activate_commercial_profile("PROF-PR1")
            self.assertEqual(activated.approval_state, "Active")

            # Re-activating already Active profile rejected
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.activate_commercial_profile("PROF-PR1")

    def test_refresh_draft_ipc_enforces_flag_and_preparer_roles(self):
        with slice2c._slice2c_runtime() as rt:
            _seed_profile_and_boq(rt, approval_state="Active", drafted_by="pm@test.local")
            rt.env.add_user("site@test.local", ["Site Engineer"])

            rt.frappe.session.user = "qs@test.local"
            opening = rt.ipc_service.create_opening_baseline_ipc("BOQ-PR1", "2026-10-01")
            rt.frappe.session.user = "finance@test.local"
            rt.ipc_service.verify_opening_baseline_finance(opening.name)
            rt.frappe.session.user = "comm@test.local"
            rt.ipc_service.lock_opening_baseline_ipc(opening.name)

            rt.frappe.session.user = "qs@test.local"
            draft = rt.ipc_service.prepare_ipc_calculation("BOQ-PR1", "2026-10-02", "2026-10-31")

            # Flag OFF rejected
            rt.env.flags["enable_ipc_certification"] = 0
            with self.assertRaisesRegex(rt.frappe.ValidationError, "Enable IPC Certification"):
                rt.ipc_service.refresh_draft_ipc(draft.name)

            # Non-preparer roles (Site Engineer, Accountant) rejected
            rt.env.flags["enable_ipc_certification"] = 1
            for denied_user in ("site@test.local", "finance@test.local"):
                rt.frappe.session.user = denied_user
                with self.assertRaises(rt.frappe.PermissionError):
                    rt.ipc_service.refresh_draft_ipc(draft.name)

            # Preparer role (QS Engineer) succeeds when flag is ON
            rt.frappe.session.user = "qs@test.local"
            refreshed = rt.ipc_service.refresh_draft_ipc(draft.name)
            self.assertEqual(refreshed.status, "Draft")


if __name__ == "__main__":
    unittest.main()
