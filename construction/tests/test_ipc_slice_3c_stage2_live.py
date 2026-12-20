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
from construction.tests.test_ipc_slice_3c_live import _HeldFundLiveHelpers

FINANCE_USER = "3c-stage2.finance@example.test"


class _StageTwoLiveHelpers(_HeldFundLiveHelpers):
    def setUp(self):
        super().setUp()
        self._created_finance_user = False
        self._created_finance_scope = False
        self._created_banks = []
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
            self._created_finance_user = True

        if not frappe.db.exists("User Scope Context", {"user": FINANCE_USER, "project": self.project}):
            frappe.get_doc(
                {
                    "doctype": "User Scope Context",
                    "user": FINANCE_USER,
                    "company": self.company,
                    "project": self.project,
                }
            ).insert(ignore_permissions=True)
            self._created_finance_scope = True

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
            self._created_banks.append(bank)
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

    def _make_native_guarantee(self, amount="100000", expiry=None, suffix="1", customer=None):
        bank = frappe.db.get_value("Bank", {}, "name")
        customer = customer or self.customer
        return frappe.get_doc(
            {
                "doctype": "Bank Guarantee",
                "bg_type": "Providing",
                "customer": customer,
                "project": self.project,
                "amount": amount,
                "start_date": nowdate(),
                "end_date": expiry or add_days(nowdate(), 365),
                "bank": bank,
                "bank_guarantee_number": f"_TEST-LG-{suffix}",
                "name_of_beneficiary": customer,
            }
        ).insert(ignore_permissions=True)

    def _make_construction_guarantee(
        self, facility, native, *, lg_type=bg.LG_RETENTION, suffix="1", profile=None
    ):
        profile = profile or self.profile
        return service.create_contract_bank_guarantee(
            bank_guarantee=native.name,
            company=self.company,
            project=self.project,
            customer=profile.customer or self.customer,
            commercial_profile=profile.name,
            bank_credit_facility=facility.name,
            bank_lg_number=f"_TEST-LG-{suffix}",
            lg_type=lg_type,
            currency=facility.currency,
            original_face_value=native.amount,
            issue_date=native.start_date,
            expiry_date=native.end_date,
            contract_reference=profile.contract_reference,
            issuing_bank=native.bank,
            bank_account=facility.bank_account,
            accepted_by_employer=1 if lg_type == bg.LG_RETENTION else 0,
            margin_classification=bg.MARGIN_CURRENT,
        )

    def _cleanup_committed_stage2_fixture(
        self, *, guarantees=(), facility=None, native_guarantees=(), banks=()
    ):
        """Remove only this test's committed synthetic treasury rows.

        The opt-in race tests require committed fixtures for their second connection.
        Production controls intentionally have no delete path for issued guarantees,
        events or activated facilities, so teardown removes the exact synthetic rows
        created by this test after proving their owning facility/guarantee scope.
        """
        frappe.set_user("Administrator")
        errors: list[str] = []

        def attempt(label, func):
            try:
                func()
                frappe.db.commit()  # nosemgrep: frappe-manual-commit
            except Exception as exc:  # pragma: no cover - observed only on cleanup defects
                frappe.db.rollback()
                errors.append(f"{label}: {exc}")

        guarantee_names = sorted({getattr(g, "name", g) for g in guarantees if g})
        explicit_facility = getattr(facility, "name", facility) if facility else None
        facility_names = sorted({explicit_facility} if explicit_facility else set())
        rows = []
        if guarantee_names:
            rows = frappe.get_all(
                "Contract Bank Guarantee",
                filters={"name": ["in", guarantee_names]},
                fields=["name", "bank_guarantee", "bank_credit_facility"],
                limit_page_length=0,
            )
        if explicit_facility:
            rows += frappe.get_all(
                "Contract Bank Guarantee",
                filters={"bank_credit_facility": explicit_facility},
                fields=["name", "bank_guarantee", "bank_credit_facility"],
                limit_page_length=0,
            )
        guarantee_names = sorted({r["name"] for r in rows})
        facility_names = sorted(
            set(facility_names) | {r["bank_credit_facility"] for r in rows if r.get("bank_credit_facility")}
        )
        native_names = sorted(
            {getattr(n, "name", n) for n in native_guarantees if n}
            | {r["bank_guarantee"] for r in rows if r.get("bank_guarantee")}
        )
        event_rows = (
            frappe.get_all(
                "Contract LG Amendment",
                filters={"guarantee": ["in", guarantee_names]},
                fields=["name", "journal_entry"],
                limit_page_length=0,
            )
            if guarantee_names
            else []
        )
        event_names = sorted({r["name"] for r in event_rows})
        journal_names = sorted({r["journal_entry"] for r in event_rows if r.get("journal_entry")})
        if event_names:
            journal_names = sorted(
                set(journal_names)
                | set(
                    frappe.get_all(
                        "Journal Entry",
                        filters={"cheque_no": ["in", event_names]},
                        pluck="name",
                        limit_page_length=0,
                    )
                    or ()
                )
            )

        def purge_events_and_journals():
            if event_names:
                frappe.db.delete("Contract LG Amendment", {"name": ["in", event_names]})
            if journal_names:
                frappe.db.delete(
                    "GL Entry",
                    {"voucher_type": "Journal Entry", "voucher_no": ["in", journal_names]},
                )
                frappe.db.delete("Journal Entry Account", {"parent": ["in", journal_names]})
                frappe.db.delete("Journal Entry", {"name": ["in", journal_names]})

        if event_names or journal_names:
            attempt("events and event journals", purge_events_and_journals)
        if guarantee_names:
            attempt(
                "contract guarantees",
                lambda: frappe.db.delete("Contract Bank Guarantee", {"name": ["in", guarantee_names]}),
            )
        if facility_names:
            attempt(
                "bank credit facilities",
                lambda: frappe.db.delete("Bank Credit Facility", {"name": ["in", facility_names]}),
            )
        if native_names:

            def purge_native():
                meta = frappe.get_meta("Bank Guarantee")
                child_tables = [tf.options for tf in meta.get_table_fields()]
                for child in child_tables:
                    frappe.db.delete(child, {"parent": ["in", native_names]})
                frappe.db.delete("Bank Guarantee", {"name": ["in", native_names]})

            attempt("native bank guarantees", purge_native)
        for bank in sorted(set(banks or ())):
            if frappe.db.exists("Bank", bank):
                if (
                    not frappe.db.exists("Bank Credit Facility", {"issuing_bank": bank})
                    and not frappe.db.exists("Bank Guarantee", {"bank": bank})
                    and not frappe.db.exists("Contract Bank Guarantee", {"issuing_bank": bank})
                ):
                    attempt(
                        f"bank {bank}",
                        lambda bank=bank: frappe.delete_doc("Bank", bank, force=1, ignore_permissions=True),
                    )

        def purge_finance_user():
            if getattr(self, "_created_finance_scope", False):
                frappe.db.delete("User Scope Context", {"user": FINANCE_USER})
            if getattr(self, "_created_finance_user", False) and frappe.db.exists("User", FINANCE_USER):
                frappe.db.delete("User Permission", {"user": FINANCE_USER})
                frappe.delete_doc("User", FINANCE_USER, force=1, ignore_permissions=True)

        if getattr(self, "_created_finance_user", False) or getattr(self, "_created_finance_scope", False):
            attempt("finance user", purge_finance_user)

        residue = {
            "event": [name for name in event_names if frappe.db.exists("Contract LG Amendment", name)],
            "journal": [name for name in journal_names if frappe.db.exists("Journal Entry", name)],
            "journal_gl": frappe.db.count("GL Entry", {"voucher_no": ["in", journal_names]})
            if journal_names
            else 0,
            "guarantee": [
                name for name in guarantee_names if frappe.db.exists("Contract Bank Guarantee", name)
            ],
            "facility": [name for name in facility_names if frappe.db.exists("Bank Credit Facility", name)],
            "native": [name for name in native_names if frappe.db.exists("Bank Guarantee", name)],
            "finance_user": bool(
                getattr(self, "_created_finance_user", False) and frappe.db.exists("User", FINANCE_USER)
            ),
        }
        if errors or any(bool(value) for value in residue.values()):
            raise AssertionError(f"Slice 3C stage2 fixture cleanup failed: errors={errors} residue={residue}")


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
        natives = []
        try:
            for index in range(2):
                native = self._make_native_guarantee(amount="100000", suffix=f"race-{index}")
                natives.append(native)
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
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=40)
            self.assertTrue(all(not thread.is_alive() for thread in threads))
            self.assertEqual(len([v for v in outcome.values() if v["ok"]]), 1, outcome)
            self.assertEqual(len([v for v in outcome.values() if not v["ok"]]), 1, outcome)
            frappe.set_user("Administrator")
            frappe.db.commit()  # nosemgrep: frappe-manual-commit
            facility.reload()
            self.assertLessEqual(
                Decimal(str(facility.utilized_lg_exposure)),
                Decimal(str(facility.total_lg_facility_limit)),
            )
        finally:
            self._cleanup_committed_stage2_fixture(
                guarantees=guarantees,
                facility=facility,
                native_guarantees=natives,
                banks=self._created_banks,
            )

    def test_two_releases_cannot_share_unused_retention_lg_cover_live(self):
        """D-05: two 20,000 cash releases against one 31,000 LG; only one cover reservation wins.

        The held-fund pool opening is 50,000 so both requests fit the pool; only the
        retention-LG unused cover (31,000) is contested.  The losing release remains
        Finance Verified without claiming a reservation or LG cover.
        """
        if os.environ.get("RUN_LIVE_STAGE2_RACE") != "1":
            self.skipTest("Set RUN_LIVE_STAGE2_RACE=1 to authorize the committed race.")
        self._require_profile()
        accounts = self._ensure_treasury_mapping()
        opening_date = add_days(nowdate(), -2)
        ctx = self._create_opening_and_pool(opening_date=opening_date, amount="50000")
        pool_users = ctx["users"]
        pool_profile = ctx["profile"]
        facility = self._make_facility(limit="500000", suffix="5")
        native = self._make_native_guarantee(amount="31000", suffix="cover", customer=pool_profile.customer)
        guarantee = None
        releases = []
        try:
            native.submit()
            guarantee = self._make_construction_guarantee(
                facility, native, suffix="cover", profile=pool_profile
            )
            self._verify(guarantee, margin_account=accounts["margin"])
            service.post_guarantee_event(
                guarantee.name,
                bg.EVENT_ISSUANCE,
                bank_reference="_TEST-ISSUE-COVER",
                evidence_reference="_TEST-ISSUE-ADVICE",
                effective_date=nowdate(),
            )
            for index in range(2):
                evidence = self._make_private_pdf(
                    attached_doctype="BOQ Header", attached_name=ctx["header"].name
                )
                frappe.set_user(pool_users["qs_user"])
                release = held_service.create_held_fund_release(
                    pool=ctx["pool"].name,
                    release_reference=f"S3C-LG-COVER-{index}",
                    idempotency_key=f"s3c-lg-cover-{frappe.generate_hash(length=10)}",
                    release_trigger=hf.TRIGGER_INITIAL_HANDOVER,
                    tranche_reference=f"LG-TR-{index}",
                    tranche_number=index + 1,
                    settlement_path=hf.PATH_LG,
                    release_amount="20000",
                    cash_amount="20000",
                    offset_amount="0",
                    eligibility_date=nowdate(),
                    eligibility_reference=f"HANDOVER-LG-{index}",
                    posting_date=nowdate(),
                    evidence_reference=f"HANDOVER-LG-{index}",
                    evidence_date=nowdate(),
                    bank_account=ctx["accounts"]["cash"],
                    retention_guarantee=guarantee.name,
                    supporting_evidence=evidence.file_url,
                )
                releases.append(release)
            for release in releases:
                frappe.set_user(pool_users["fin_user"])
                held_service.verify_held_fund_release(release.name)
            frappe.set_user("Administrator")
            frappe.db.commit()  # nosemgrep: frappe-manual-commit
            site, sites_path = frappe.local.site, frappe.local.sites_path
            barrier = threading.Barrier(2)
            outcome = {}

            def worker(index, release_name):
                frappe.init(site=site, sites_path=sites_path)
                frappe.connect()
                frappe.set_user(pool_users["cm_user"])
                try:
                    barrier.wait(timeout=15)
                    held_service.approve_held_fund_release(release_name)
                    frappe.db.commit()  # nosemgrep: frappe-manual-commit
                    outcome[index] = {"ok": True}
                except Exception as exc:  # pragma: no cover - MariaDB lock timing
                    frappe.db.rollback()
                    outcome[index] = {"ok": False, "error": str(exc)}
                finally:
                    frappe.destroy()

            threads = [
                threading.Thread(target=worker, args=(index, release.name))
                for index, release in enumerate(releases)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=40)
            self.assertTrue(all(not thread.is_alive() for thread in threads))
            wins = [index for index, value in outcome.items() if value["ok"]]
            losses = [index for index, value in outcome.items() if not value["ok"]]
            self.assertEqual(len(wins), 1, outcome)
            self.assertEqual(len(losses), 1, outcome)
            frappe.set_user("Administrator")
            frappe.db.commit()  # nosemgrep: frappe-manual-commit
            winner = frappe.get_doc("Contract Held-Fund Release", releases[wins[0]].name)
            loser = frappe.get_doc("Contract Held-Fund Release", releases[losses[0]].name)
            self.assertEqual(winner.status, hf.STATUS_APPROVED)
            self.assertEqual(winner.docstatus, 1)
            self.assertEqual(winner.reservation_active, 1)
            self.assertEqual(winner.lg_cover_reserved, 1)
            self.assertEqual(Decimal(str(winner.lg_cover_reserved_amount)), Decimal("20000"))
            self.assertEqual(winner.commercial_approved_by, pool_users["cm_user"])
            self.assertEqual(loser.status, hf.STATUS_FINANCE_VERIFIED)
            self.assertEqual(loser.docstatus, 0)
            self.assertEqual(loser.reservation_active, 0)
            self.assertEqual(loser.lg_cover_reserved, 0)
            # The concurrent loser either hit the pool lock refusal or the cover check.
            # Retrying it now proves the deterministic unused-LG-cover refusal even though
            # the 50,000 pool still has enough available balance for a 20,000 request.
            self.assertNotEqual(outcome[losses[0]]["error"], "")
            frappe.set_user(pool_users["cm_user"])
            with self.assertRaises((frappe.ValidationError, bg.BankGuaranteeError)) as cover_exc:
                held_service.approve_held_fund_release(loser.name)
            self.assertIn("unused lg cover", str(cover_exc.exception).lower())
            frappe.db.rollback()
            frappe.set_user("Administrator")
            loser.reload()
            self.assertEqual(loser.status, hf.STATUS_FINANCE_VERIFIED)
            self.assertEqual(loser.docstatus, 0)
            self.assertEqual(loser.reservation_active, 0)
            self.assertEqual(loser.lg_cover_reserved, 0)
            guarantee.reload()
            self.assertEqual(Decimal(str(guarantee.reserved_cover_amount)), Decimal("20000"))
            frappe.set_user(pool_users["fin_user"])
            ledger = held_service.reconcile_held_fund_pool(ctx["pool"].name)
            self.assertEqual(ledger["active_reservations"], Decimal("20000"))
            self.assertEqual(ledger["available_amount"], Decimal("30000"))
            self.assertEqual(ledger["gl_balance"], Decimal("50000"))
            self.assertEqual(ledger["reconciliation_difference"], Decimal("0"))
        finally:
            ctx["releases"] = releases
            self._cleanup_committed_fixture(ctx)
            if facility is not None and (guarantee is not None or native is not None):
                self._cleanup_committed_stage2_fixture(
                    guarantees=[guarantee] if guarantee else (),
                    facility=facility,
                    native_guarantees=[native] if native else (),
                    banks=self._created_banks,
                )
