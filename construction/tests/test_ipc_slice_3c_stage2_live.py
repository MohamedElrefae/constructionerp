"""Live-ready MariaDB tests for Slice 3C stage-two bank facilities and guarantees.

DO NOT execute against ``v16.localhost`` until the Owner separately authorizes the live
Slice 3C stage-two pilot and migration.  The sequential tests roll back their own
transaction.  The two-connection issue and LG-cover races are additionally gated by
``RUN_LIVE_STAGE2_RACE=1`` because committed fixtures are required; they clean up their
unique synthetic rows in ``finally``.
"""

from __future__ import annotations

import os
import threading
from decimal import Decimal

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from construction.services import ipc_bank_guarantee_service as service
from construction.services import ipc_bank_guarantees as bg
from construction.services import ipc_held_fund_service as held_service
from construction.services import ipc_held_funds as hf
from construction.tests.test_ipc_slice_2d import _IPCSlice2DHelpers

FINANCE_USER = "3c-stage2.finance@example.test"


class _StageTwoLiveHelpers(_IPCSlice2DHelpers):
    def setUp(self):
        super().setUp()
        if os.environ.get("RUN_LIVE_SLICE3C_STAGE2") != "1":
            self.skipTest(
                "Set RUN_LIVE_SLICE3C_STAGE2=1 after the Owner authorizes the live stage-two pilot."
            )
        self._ensure_finance_user()
        profile_name = frappe.db.get_value(
            "Contract Commercial Profile",
            {"project": self.project, "company": self.company},
            "name",
            order_by="modified desc",
        )
        self.profile = frappe.get_doc("Contract Commercial Profile", profile_name) if profile_name else None
        self.customer = self.profile.customer if self.profile else None

    def _ensure_finance_user(self):
        if not frappe.db.exists("User", FINANCE_USER):
            frappe.get_doc(
                {
                    "doctype": "User",
                    "email": FINANCE_USER,
                    "first_name": "3C Stage2 Finance",
                    "last_name": "Synthetic",
                    "enabled": 1,
                    "user_type": "System User",
                    "send_welcome_email": 0,
                    "roles": [
                        {"role": "Accounts Manager"},
                        {"role": "Accounts User"},
                        {"role": "Projects User"},
                    ],
                }
            ).insert(ignore_permissions=True)

        if not frappe.db.exists(
            "User Scope Context", {"user": FINANCE_USER, "project": self.project}
        ):
            frappe.get_doc(
                {
                    "doctype": "User Scope Context",
                    "user": FINANCE_USER,
                    "company": self.company,
                    "project": self.project,
                }
            ).insert(ignore_permissions=True)

    def _verify(self, guarantee, **kwargs):
        frappe.set_user(FINANCE_USER)
        try:
            return service.verify_contract_bank_guarantee(guarantee.name, **kwargs)
        finally:
            frappe.set_user("Administrator")

    def _require_profile(self):
        if not self.profile or not self.customer:
            self.skipTest("An existing Contract Commercial Profile is required for the treasury fixture.")

    def _ensure_account(self, account_name, root_type, parent_account, account_type=""):
        existing = frappe.db.get_value(
            "Account", {"company": self.company, "account_name": account_name}, "name"
        )
        if existing:
            return existing
        return (
            frappe.get_doc(
                {
                    "doctype": "Account",
                    "account_name": account_name,
                    "parent_account": parent_account,
                    "company": self.company,
                    "root_type": root_type,
                    "account_type": account_type,
                    "is_group": 0,
                    "account_currency": frappe.db.get_value("Company", self.company, "default_currency"),
                }
            )
            .insert(ignore_permissions=True)
            .name
        )

    def _ensure_treasury_mapping(self):
        profile_name = frappe.db.get_value(
            "IPC Financial Account Profile", {"company": self.company, "status": "Approved"}, "name"
        )
        if not profile_name:
            self.skipTest("Finance-approved IPC Financial Account Profile is required.")
        profile = frappe.get_doc("IPC Financial Account Profile", profile_name)
        parent = frappe.db.get_value(
            "Account",
            {"company": self.company, "is_group": 1, "root_type": "Asset"},
            "name",
        )
        expense_parent = frappe.db.get_value(
            "Account", {"company": self.company, "is_group": 1, "root_type": "Expense"}, "name"
        )
        margin = self._ensure_account("_Test Restricted Margin", "Asset", parent)
        commission = self._ensure_account("_Test LG Commission", "Expense", expense_parent)
        loss = self._ensure_account("_Test LG Call Loss", "Expense", expense_parent)
        existing = {(row.component_type or ""): row for row in profile.get("accounts") or ()}
        for component, account in (
            (service.MARGIN_ROLE, margin),
            (service.COMMISSION_ROLE, commission),
            (service.CALL_LOSS_ROLE, loss),
        ):
            if component not in existing:
                profile.append("accounts", {"component_type": component, "account": account})
        profile.save(ignore_permissions=True)
        return {"margin": margin, "commission": commission, "loss": loss}

    def _make_facility(self, limit="500000", currency=None, suffix="1"):
        currency = currency or frappe.db.get_value("Company", self.company, "default_currency")
        cash = frappe.db.get_value(
            "Account", {"company": self.company, "is_group": 0, "account_type": "Bank"}, "name"
        )
        bank = frappe.db.get_value("Bank", {}, "name")
        if not bank:
            bank = (
                frappe.get_doc({"doctype": "Bank", "bank_name": "_Test LG Bank"})
                .insert(ignore_permissions=True)
                .name
            )
        facility = service.create_bank_credit_facility(
            company=self.company,
            issuing_bank=bank,
            bank_account=cash,
            facility_reference=f"_TEST-LG-FAC-{suffix}",
            currency=currency,
            total_lg_facility_limit=limit,
            default_cash_margin_pct="25",
        )
        frappe.set_user(FINANCE_USER)
        try:
            facility = service.activate_bank_credit_facility(facility.name)
        finally:
            frappe.set_user("Administrator")
        return facility

    def _make_native_guarantee(self, amount="100000", expiry=None, suffix="1"):
        bank = frappe.db.get_value("Bank", {}, "name")
        return frappe.get_doc(
            {
                "doctype": "Bank Guarantee",
                "bg_type": "Providing",
                "customer": self.customer,
                "project": self.project,
                "amount": amount,
                "start_date": nowdate(),
                "end_date": expiry or add_days(nowdate(), 365),
                "bank": bank,
                "bank_guarantee_number": f"_TEST-LG-{suffix}",
                "name_of_beneficiary": self.customer,
            }
        ).insert(ignore_permissions=True)

    def _make_construction_guarantee(self, facility, native, *, lg_type=bg.LG_RETENTION, suffix="1"):
        return service.create_contract_bank_guarantee(
            bank_guarantee=native.name,
            company=self.company,
            project=self.project,
            customer=self.customer,
            commercial_profile=self.profile.name,
            bank_credit_facility=facility.name,
            bank_lg_number=f"_TEST-LG-{suffix}",
            lg_type=lg_type,
            currency=facility.currency,
            original_face_value=native.amount,
            issue_date=native.start_date,
            expiry_date=native.end_date,
            contract_reference=self.profile.contract_reference,
            issuing_bank=native.bank,
            bank_account=facility.bank_account,
            accepted_by_employer=1 if lg_type == bg.LG_RETENTION else 0,
            margin_classification=bg.MARGIN_CURRENT,
        )


class TestBankGuaranteeSlice3CStageTwoLive(_StageTwoLiveHelpers):
    def test_issuance_endorsement_margin_refund_and_return_live(self):
        self._require_profile()
        accounts = self._ensure_treasury_mapping()
        facility = self._make_facility()
        service.activate_bank_credit_facility(facility.name)
        native = self._make_native_guarantee()
        native.submit()
        guarantee = self._make_construction_guarantee(facility, native)
        self._verify(
            guarantee,
            margin_account=accounts["margin"],
            margin_classification=bg.MARGIN_CURRENT,
        )
        issuance = service.post_guarantee_event(
            guarantee.name,
            bg.EVENT_ISSUANCE,
            bank_reference="_TEST-ISSUE-1",
            evidence_reference="_TEST-ISSUE-ADVICE",
            effective_date=nowdate(),
            commission_amount="0",
        )
        self.assertEqual(issuance.status, "Posted")
        guarantee.reload()
        self.assertEqual(Decimal(str(guarantee.current_active_face_value)), Decimal("100000"))
        self.assertEqual(Decimal(str(guarantee.current_cash_margin_held)), Decimal("25000"))
        # Native voucher: debit restricted margin, credit bank; no supplier/PO is created.
        je = frappe.get_doc("Journal Entry", issuance.journal_entry)
        debits = {
            row.account: Decimal(str(row.debit_in_account_currency))
            for row in je.accounts
            if row.debit_in_account_currency
        }
        self.assertEqual(debits[accounts["margin"]], Decimal("25000"))
        self.assertFalse(
            frappe.db.exists("Purchase Order", {"supplier": ["is", "set"], "project": self.project})
        )

        reduction = service.confirm_reduction(
            guarantee.name,
            amount="15000",
            bank_reference="_TEST-REDUCE-1",
            evidence_reference="_TEST-REDUCE-ADVICE",
            effective_date=nowdate(),
        )
        self.assertFalse(reduction.journal_entry)
        guarantee.reload()
        self.assertEqual(Decimal(str(guarantee.current_active_face_value)), Decimal("85000"))
        self.assertEqual(Decimal(str(guarantee.current_cash_margin_held)), Decimal("25000"))

        refund = service.confirm_margin_refund(
            guarantee.name,
            amount="3750",
            bank_reference="_TEST-REFUND-1",
            evidence_reference="_TEST-REFUND-ADVICE",
            effective_date=nowdate(),
        )
        guarantee.reload()
        self.assertEqual(Decimal(str(guarantee.current_active_face_value)), Decimal("85000"))
        self.assertEqual(Decimal(str(guarantee.current_cash_margin_held)), Decimal("21250"))
        refund_je = frappe.get_doc("Journal Entry", refund.journal_entry)
        self.assertEqual(
            sum(
                Decimal(str(row.debit_in_account_currency))
                for row in refund_je.accounts
                if row.account == guarantee.bank_account
            ),
            Decimal("3750"),
        )

        returned = service.confirm_return(
            guarantee.name,
            bank_reference="_TEST-RETURN-1",
            evidence_reference="_TEST-RETURN-ADVICE",
            effective_date=nowdate(),
        )
        guarantee.reload()
        self.assertEqual(guarantee.status, "Released / Returned")
        self.assertEqual(Decimal(str(guarantee.current_active_face_value)), Decimal("0"))
        # Returning the LG does not refund the remaining margin; that needs its own advice.
        self.assertEqual(Decimal(str(guarantee.current_cash_margin_held)), Decimal("21250"))
        self.assertFalse(returned.journal_entry)

    def test_partial_margin_refund_requires_bank_confirmation_live(self):
        self._require_profile()
        accounts = self._ensure_treasury_mapping()
        facility = self._make_facility(suffix="2")
        service.activate_bank_credit_facility(facility.name)
        native = self._make_native_guarantee(suffix="2")
        native.submit()
        guarantee = self._make_construction_guarantee(facility, native, suffix="2")
        self._verify(guarantee, margin_account=accounts["margin"])
        service.post_guarantee_event(
            guarantee.name,
            bg.EVENT_ISSUANCE,
            bank_reference="_TEST-ISSUE-2",
            evidence_reference="_TEST-ISSUE-ADVICE",
            effective_date=nowdate(),
        )
        with self.assertRaises(Exception):
            service.post_guarantee_event(
                guarantee.name,
                bg.EVENT_MARGIN_REFUND,
                margin_amount="3750",
                bank_reference="_TEST-UNCONFIRMED",
                evidence_reference="_TEST-NO-ADVICE",
                effective_date=nowdate(),
                bank_confirmed=0,
            )
        guarantee.reload()
        self.assertEqual(Decimal(str(guarantee.current_cash_margin_held)), Decimal("25000"))

    def test_event_reversal_restores_guarantee_and_facility_live(self):
        self._require_profile()
        accounts = self._ensure_treasury_mapping()
        facility = self._make_facility(suffix="3")
        service.activate_bank_credit_facility(facility.name)
        native = self._make_native_guarantee(suffix="3")
        native.submit()
        guarantee = self._make_construction_guarantee(facility, native, suffix="3")
        self._verify(guarantee, margin_account=accounts["margin"])
        event = service.post_guarantee_event(
            guarantee.name,
            bg.EVENT_ISSUANCE,
            bank_reference="_TEST-ISSUE-3",
            evidence_reference="_TEST-ISSUE-ADVICE",
            effective_date=nowdate(),
        )
        service.reverse_guarantee_event(event.name, reason="_TEST reversal")
        guarantee.reload()
        facility.reload()
        self.assertEqual(guarantee.status, "Draft")
        self.assertEqual(Decimal(str(guarantee.current_active_face_value)), Decimal("0"))
        self.assertEqual(Decimal(str(guarantee.current_cash_margin_held)), Decimal("0"))
        self.assertEqual(Decimal(str(facility.utilized_lg_exposure)), Decimal("0"))
        event.reload()
        self.assertEqual(event.status, "Reversed")
        # A reversed bank reference is not silently reused as a new posting.
        with self.assertRaises(Exception):
            service.post_guarantee_event(
                guarantee.name,
                bg.EVENT_ISSUANCE,
                bank_reference="_TEST-ISSUE-3",
                evidence_reference="_TEST-ISSUE-ADVICE",
                effective_date=nowdate(),
            )

    def test_two_issues_against_one_limit_only_one_wins_live(self):
        self._require_profile()
        if os.environ.get("RUN_LIVE_STAGE2_RACE") != "1":
            self.skipTest("Set RUN_LIVE_STAGE2_RACE=1 to authorize the committed race.")
        accounts = self._ensure_treasury_mapping()
        facility = self._make_facility(limit="150000", suffix="4")
        service.activate_bank_credit_facility(facility.name)
        guarantees = []
        for index in range(2):
            native = self._make_native_guarantee(amount="100000", suffix=f"race-{index}")
            native.submit()
            guarantee = self._make_construction_guarantee(facility, native, suffix=f"race-{index}")
            self._verify(guarantee, margin_account=accounts["margin"])
            guarantees.append(guarantee)
        frappe.db.commit()  # nosemgrep: frappe-manual-commit
        site, sites_path = frappe.local.site, frappe.local.sites_path
        barrier = threading.Barrier(2)
        outcome = {}

        def worker(index, guarantee_name, reference):
            frappe.init(site=site, sites_path=sites_path)
            frappe.connect()
            frappe.set_user("Administrator")
            try:
                barrier.wait(timeout=15)
                service.post_guarantee_event(
                    guarantee_name,
                    bg.EVENT_ISSUANCE,
                    bank_reference=reference,
                    evidence_reference="_TEST-RACE-ADVICE",
                    effective_date=nowdate(),
                )
                frappe.db.commit()  # nosemgrep: frappe-manual-commit
                outcome[index] = {"ok": True}
            except Exception as exc:  # pragma: no cover - MariaDB timing
                frappe.db.rollback()
                outcome[index] = {"ok": False, "error": str(exc)}
            finally:
                frappe.destroy()

        threads = [
            threading.Thread(target=worker, args=(index, guarantee.name, f"_TEST-RACE-{index}"))
            for index, guarantee in enumerate(guarantees)
        ]
        try:
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=40)
            self.assertTrue(all(not thread.is_alive() for thread in threads))
            self.assertEqual(len([v for v in outcome.values() if v["ok"]]), 1, outcome)
            self.assertEqual(len([v for v in outcome.values() if not v["ok"]]), 1, outcome)
            frappe.set_user("Administrator")
            facility.reload()
            self.assertLessEqual(
                Decimal(str(facility.utilized_lg_exposure)),
                Decimal(str(facility.total_lg_facility_limit)),
            )
        finally:
            for guarantee in guarantees:
                try:
                    frappe.delete_doc(
                        "Contract Bank Guarantee", guarantee.name, force=1, ignore_permissions=True
                    )
                except Exception:
                    frappe.db.rollback()
            try:
                frappe.delete_doc("Bank Credit Facility", facility.name, force=1, ignore_permissions=True)
            except Exception:
                frappe.db.rollback()
            frappe.db.commit()  # nosemgrep: frappe-manual-commit

    def test_two_releases_cannot_share_unused_retention_lg_cover_live(self):
        """D-05: two approved releases against one 31,000 LG; only one reservation wins."""
        if os.environ.get("RUN_LIVE_STAGE2_RACE") != "1":
            self.skipTest("Set RUN_LIVE_STAGE2_RACE=1 to authorize the committed race.")
        accounts = self._ensure_treasury_mapping()
        facility = self._make_facility(suffix="5")
        service.activate_bank_credit_facility(facility.name)
        native = self._make_native_guarantee(amount="31000", suffix="cover")
        native.submit()
        guarantee = self._make_construction_guarantee(facility, native, suffix="cover")
        self._verify(guarantee, margin_account=accounts["margin"])
        service.post_guarantee_event(
            guarantee.name,
            bg.EVENT_ISSUANCE,
            bank_reference="_TEST-ISSUE-COVER",
            evidence_reference="_TEST-ISSUE-ADVICE",
            effective_date=nowdate(),
        )
        # This test depends on the stage-one pool fixture builder.  It is intentionally a
        # skeleton until the authorized live pilot supplies the contract profile and pool.
        self.skipTest("Requires an authorized live held-fund pool fixture for the same contract.")
