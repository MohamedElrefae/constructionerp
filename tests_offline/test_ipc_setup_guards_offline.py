"""Offline server-side guard tests for PR 3 Slice 3B/3C setup endpoints."""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("slice2c_setup_guards", HERE / "test_ipc_slice_2c_offline.py")
slice2c = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(slice2c)


def _load_3c_module(rt):
    hf = slice2c._load_pure_module(
        "construction.services.ipc_held_funds", "construction/services/ipc_held_funds.py"
    )
    sys.modules["construction.services.ipc_held_funds"] = hf
    settlement = slice2c._load_pure_module(
        "construction.services.ipc_settlement", "construction/services/ipc_settlement.py"
    )
    sys.modules["construction.services.ipc_settlement"] = settlement
    service = slice2c._load_pure_module(
        "construction.services.ipc_held_fund_service",
        "construction/services/ipc_held_fund_service.py",
    )
    sys.modules["construction.services.ipc_held_fund_service"] = service
    rt.ipc_held_funds = hf
    rt.ipc_held_fund_service = service
    return service


def _seed_pool_env(rt):
    env = rt.env
    slice2c._seed_roles_and_master(env)
    env.insert_raw(
        "BOQ Header",
        {
            "name": "BOQ-HF",
            "title": "Held Fund Works",
            "project": "PROJ-NM",
            "status": "Locked",
        },
    )
    env.insert_raw(
        "Contract Commercial Profile",
        {
            "name": "PROF-HF",
            "boq_header": "BOQ-HF",
            "project": "PROJ-NM",
            "contract_reference": "CTR-HF",
            "company": "NM Contracting",
            "customer": "NUCA Client",
            "currency": "EGP",
            "deduction_mode": "weighted",
            "deduction_calculation_mode": "Policy Assisted",
            "approval_state": "Active",
        },
    )
    env.insert_raw(
        "Account",
        {
            "name": "Bank - NM",
            "company": "NM Contracting",
            "account_type": "Bank",
            "account_currency": "EGP",
        },
    )
    env.insert_raw(
        "Account",
        {
            "name": "Retention Receivable - NM",
            "company": "NM Contracting",
            "account_type": "Receivable",
            "account_currency": "EGP",
        },
    )
    env.insert_raw(
        "Contract Held-Fund Pool",
        {
            "name": "CHFP-1",
            "pool_key": "NM Contracting::PROJ-NM::NUCA Client::CTR-HF::EGP::INIT-RET",
            "status": "Active",
            "company": "NM Contracting",
            "project": "PROJ-NM",
            "customer": "NUCA Client",
            "boq_header": "BOQ-HF",
            "commercial_profile": "PROF-HF",
            "contract_reference": "CTR-HF",
            "currency": "EGP",
            "company_currency": "EGP",
            "receivable_account": "Retention Receivable - NM",
            "opening_as_of_date": "2026-01-01",
            "opening_booked_balance": "0",
            "opening_certified_balance": "0",
        },
    )


class TestPR3SetupServerGuards(unittest.TestCase):
    def test_all_seven_setup_endpoints_enforce_enable_ipc_certification(self):
        with slice2c._slice2c_runtime() as rt:
            _seed_pool_env(rt)
            hf_service = _load_3c_module(rt)
            rt.env.flags["enable_ipc_certification"] = 0

            rt.frappe.session.user = "comm@test.local"
            with self.assertRaisesRegex(rt.frappe.ValidationError, "Enable IPC Certification"):
                rt.ipc_service.clone_deduction_template("PROF-HF", "TPL-1")

            with self.assertRaisesRegex(rt.frappe.ValidationError, "Enable IPC Certification"):
                rt.ipc_service.record_deduction_cutover(
                    "PROF-HF",
                    cutover_reference="CUT-OFF-1",
                    cutover_date="2026-12-01",
                    source_mode="Manual",
                )

            with self.assertRaisesRegex(rt.frappe.ValidationError, "Enable IPC Certification"):
                rt.ipc_service.verify_deduction_cutover("CDC-MISSING")

            with self.assertRaisesRegex(rt.frappe.ValidationError, "Enable IPC Certification"):
                rt.ipc_service.attempt_assisted_deduction_activation("PROF-HF")

            with self.assertRaisesRegex(rt.frappe.ValidationError, "Enable IPC Certification"):
                rt.ipc_service.recover_to_manual_mode("PROF-HF", reason="Disabled test")

            rt.frappe.session.user = "mgr@test.local"
            with self.assertRaisesRegex(rt.frappe.ValidationError, "Enable IPC Certification"):
                hf_service.create_held_fund_pools("PROF-HF", cutover_name="CDC-MISSING")

            rt.frappe.session.user = "qs@test.local"
            with self.assertRaisesRegex(rt.frappe.ValidationError, "Enable IPC Certification"):
                hf_service.create_held_fund_release(
                    pool="CHFP-1",
                    release_reference="REL-OFF-1",
                    idempotency_key="IDEM-OFF-1",
                    release_trigger="Initial Handover",
                    tranche_reference="TR-1",
                    settlement_path="Cash Release",
                    release_amount="1000",
                    cash_amount="1000",
                    offset_amount="0",
                    eligibility_date="2026-12-16",
                    eligibility_reference="ELIG-1",
                    posting_date="2026-12-16",
                    evidence_reference="EV-1",
                    evidence_date="2026-12-16",
                    bank_account="Bank - NM",
                )

    def test_create_held_fund_release_enforces_project_scope_context(self):
        with slice2c._slice2c_runtime() as rt:
            _seed_pool_env(rt)
            hf_service = _load_3c_module(rt)
            rt.env.flags["enable_ipc_certification"] = 1
            rt.frappe.session.user = "qs@test.local"

            orig_scope = hf_service._enforce_ipc_project_access
            seen_scope: list[tuple[str, str, str]] = []

            def _deny_scope(user, project, boq_header):
                seen_scope.append((user, project, boq_header))
                rt.frappe.throw("Out of project scope", rt.frappe.PermissionError)

            hf_service._enforce_ipc_project_access = _deny_scope
            with self.assertRaises(rt.frappe.PermissionError):
                hf_service.create_held_fund_release(
                    pool="CHFP-1",
                    release_reference="REL-SCOPE-1",
                    idempotency_key="IDEM-SCOPE-1",
                    release_trigger="Initial Handover",
                    tranche_reference="TR-1",
                    settlement_path="Cash Release",
                    release_amount="1000",
                    cash_amount="1000",
                    offset_amount="0",
                    eligibility_date="2026-12-16",
                    eligibility_reference="ELIG-1",
                    posting_date="2026-12-16",
                    evidence_reference="EV-1",
                    evidence_date="2026-12-16",
                    bank_account="Bank - NM",
                )
            self.assertEqual(seen_scope, [("qs@test.local", "PROJ-NM", "BOQ-HF")])
            self.assertEqual(len(rt.env.tables.get("Contract Held-Fund Release", {})), 0)

            hf_service._enforce_ipc_project_access = orig_scope
            hf_service._assert_bank_account = lambda *a, **k: None
            created = hf_service.create_held_fund_release(
                pool="CHFP-1",
                release_reference="REL-SCOPE-1",
                idempotency_key="IDEM-SCOPE-1",
                release_trigger="Initial Handover",
                tranche_reference="TR-1",
                settlement_path="Cash Release",
                release_amount="1000",
                cash_amount="1000",
                offset_amount="0",
                eligibility_date="2026-12-16",
                eligibility_reference="ELIG-1",
                posting_date="2026-12-16",
                evidence_reference="EV-1",
                evidence_date="2026-12-16",
                bank_account="Bank - NM",
            )
            self.assertEqual(created.status, "Draft")
            self.assertEqual(created.project, "PROJ-NM")
            self.assertEqual(created.boq_header, "BOQ-HF")

    def test_create_held_fund_pools_requires_active_profile(self):
        with slice2c._slice2c_runtime() as rt:
            _seed_pool_env(rt)
            hf_service = _load_3c_module(rt)
            rt.env.flags["enable_ipc_certification"] = 1
            rt.env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-DRAFT",
                    "boq_header": "BOQ-HF",
                    "project": "PROJ-NM",
                    "contract_reference": "CTR-DRAFT",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "deduction_mode": "weighted",
                    "deduction_calculation_mode": "Policy Assisted",
                    "approval_state": "Draft",
                },
            )
            rt.frappe.session.user = "mgr@test.local"
            with self.assertRaisesRegex(
                rt.frappe.ValidationError, "Only Active Contract Commercial Profiles"
            ):
                hf_service.create_held_fund_pools("PROF-DRAFT", cutover_name="CDC-ANY")


if __name__ == "__main__":
    unittest.main()
