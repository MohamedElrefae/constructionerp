"""Live-ready MariaDB tests for Slice 3C stage-one held-fund pools.

DO NOT execute against ``v16.localhost`` until the Owner separately authorizes live
Slice 3C integration.  The sequential test is written to roll back its own transaction.
The true two-connection race is additionally gated by ``RUN_LIVE_HELD_FUND_RACE=1``
because separate connections require committed fixtures; it cleans up the synthetic
pool/release/voucher rows in ``finally`` and never touches an existing contract.
"""

from __future__ import annotations

import json
import os
import threading
from decimal import Decimal

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from construction.services import ipc_held_fund_service as service
from construction.services import ipc_held_funds as hf
from construction.tests.test_ipc_slice_2d import _IPCSlice2DHelpers


class _HeldFundLiveHelpers(_IPCSlice2DHelpers):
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

    def _ensure_mapping(self):
        name = self.company
        profile_created = not bool(frappe.db.exists("IPC Financial Account Profile", name))
        profile = None if profile_created else frappe.get_doc("IPC Financial Account Profile", name)
        parent = frappe.db.get_value(
            "Account",
            {"company": self.company, "is_group": 1, "root_type": "Asset", "account_name": "Current Assets"},
            "name",
        ) or frappe.db.get_value(
            "Account", {"company": self.company, "is_group": 1, "root_type": "Asset"}, "name"
        )
        equity_parent = frappe.db.get_value(
            "Account", {"company": self.company, "is_group": 1, "root_type": "Liability"}, "name"
        )
        created_accounts = []
        retention_created = not bool(
            frappe.db.get_value(
                "Account", {"company": self.company, "account_name": "_Test Held Fund Retention"}, "name"
            )
        )
        retention = self._ensure_account("_Test Held Fund Retention", "Asset", parent)
        if retention_created:
            created_accounts.append(retention)
        cash = frappe.db.get_value(
            "Account", {"company": self.company, "is_group": 0, "account_type": "Bank"}, "name"
        ) or frappe.db.get_value(
            "Account", {"company": self.company, "is_group": 0, "account_type": "Cash"}, "name"
        )
        expense = frappe.db.get_value(
            "Account", {"company": self.company, "is_group": 0, "root_type": "Expense"}, "name"
        )
        contra_name = frappe.db.get_value(
            "Account",
            {"company": self.company, "account_name": "Temporary Opening", "is_group": 0},
            "name",
        )
        if contra_name:
            contra = contra_name
        else:
            opening_created = not bool(
                frappe.db.get_value(
                    "Account",
                    {"company": self.company, "account_name": "_Test Held Fund Opening"},
                    "name",
                )
            )
            contra = self._ensure_account("_Test Held Fund Opening", "Liability", equity_parent)
            if opening_created:
                created_accounts.append(contra)
        existing = (
            {(row.component_type or ""): row for row in profile.get("accounts") or ()} if profile else {}
        )
        mapping_rows = []
        for component, account in (
            ("Initial Retention", retention),
            ("Final Retention", retention),
            ("Insurance / Social Insurance", retention),
            ("Penalty / Liquidated Damages", expense),
            ("Other Deductions / Additions", expense),
        ):
            if component not in existing:
                mapping_rows.append({"component_type": component, "account": account})
        if profile_created:
            profile = frappe.get_doc(
                {
                    "doctype": "IPC Financial Account Profile",
                    "company": self.company,
                    "status": "Approved",
                    "company_currency": frappe.db.get_value("Company", self.company, "default_currency"),
                    "accounts": mapping_rows,
                }
            ).insert(ignore_permissions=True)
        else:
            for row in mapping_rows:
                profile.append("accounts", row)
            seen = set()
            deduped = []
            for row in profile.accounts:
                if row.component_type in seen:
                    continue
                seen.add(row.component_type)
                deduped.append(row)
            profile.accounts = deduped
            profile.flags.ignore_permissions = True
            profile.save(ignore_permissions=True)
        return {
            "retention": retention,
            "cash": cash,
            "expense": expense,
            "contra": contra,
            "profile": profile.name,
            "added_components": [row["component_type"] for row in mapping_rows],
            "created": {
                "accounts": created_accounts,
                "profile": profile.name if profile_created else None,
            },
        }

    def _create_opening_and_pool(self, *, opening_date, amount="31000"):
        accounts = self._ensure_mapping()
        # A per-invocation cost center isolates this fixture's GL stream.  The live test
        # class shares one transaction, so a shared stream would let an earlier method's
        # opening journal change this method's reconciliation.
        parent_cost_center = frappe.db.get_value(
            "Cost Center", {"company": self.company, "is_group": 1}, "name"
        )
        cost_center = (
            frappe.get_doc(
                {
                    "doctype": "Cost Center",
                    "cost_center_name": f"_Test Held Fund CC {frappe.generate_hash(length=6)}",
                    "company": self.company,
                    "parent_cost_center": parent_cost_center,
                }
            )
            .insert(ignore_permissions=True)
            .name
        )
        opening = frappe.get_doc(
            {
                "doctype": "Journal Entry",
                "voucher_type": "Journal Entry",
                "company": self.company,
                "posting_date": opening_date,
                "user_remark": "Slice 3C live opening reconciliation",
                "accounts": [
                    {
                        "account": accounts["retention"],
                        "project": self.project,
                        "cost_center": cost_center,
                        "debit_in_account_currency": amount,
                    },
                    {
                        "account": accounts["contra"],
                        "project": self.project,
                        "cost_center": cost_center,
                        "credit_in_account_currency": amount,
                    },
                ],
            }
        ).insert(ignore_permissions=True)
        opening.submit()

        header, _items, _stages = self._make_locked_boq(
            f"3C Live {frappe.generate_hash(length=6)}",
            [{"title": "3C live work", "qty": 100, "rate": 100}],
        )
        users = self._setup_roles()
        profile, adv_policy, init_ret, final_ret = self._setup_contract_profile(
            header,
            drafter=users["qs_user"],
            activator=users["cm_user"],
            contract_reference=f"3C-LIVE-{frappe.generate_hash(length=6)}",
        )
        created_policies = []
        for doctype, name in (
            ("Contract Quantity Tolerance Policy", profile.quantity_tolerance_policy),
            ("Advance Recovery Policy", adv_policy.name if adv_policy else None),
            ("Retention Policy", init_ret.name if init_ret else None),
            ("Retention Policy", final_ret.name if final_ret else None),
        ):
            if name:
                created_policies.append((doctype, name))
        customer = profile.customer
        currency = profile.currency
        pool_key = hf.canonical_pool_key(
            company=self.company,
            project=self.project,
            customer=customer,
            contract_reference=profile.contract_reference,
            currency=currency,
            pool_code="INIT-RET",
        )
        # This is a deliberately minimal lifecycle fixture, not evidence that the governed
        # pool-creation service works.  `test_create_pools_from_supplied_applied_profile_live`
        # exercises real creation once an applied schedule exists; the offline service tests
        # cover it for the mixed §4.2 schedule.
        with service._pool_guard("__new__"):
            pool = frappe.get_doc(
                {
                    "doctype": "Contract Held-Fund Pool",
                    "pool_key": pool_key,
                    "status": "Draft Opening",
                    "company": self.company,
                    "project": self.project,
                    "customer": customer,
                    "boq_header": header.name,
                    "commercial_profile": profile.name,
                    "contract_reference": profile.contract_reference,
                    "currency": currency,
                    "company_currency": currency,
                    "rule_code": "INIT-RET",
                    "summary_bucket": "Initial Retention",
                    "pool_code": "INIT-RET",
                    "pool_name": "Initial Retention",
                    "accounting_class": hf.RELEASABLE_ACCOUNTING_CLASS,
                    "receivable_account": accounts["retention"],
                    "cost_center": cost_center,
                    "opening_booked_balance": amount,
                    "opening_certified_balance": "0",
                    "opening_as_of_date": opening_date,
                    "opening_source": service.OPENING_SOURCE,
                    "opening_reconciliation_reference": "S3C-LIVE-OPENING",
                    "prepared_by": "Administrator",
                    "prepared_on": str(frappe.utils.now_datetime()),
                }
            ).insert(ignore_permissions=True)
        pdf = self._make_private_pdf(attached_doctype="Contract Held-Fund Pool", attached_name=pool.name)
        frappe.set_user(users["fin_user"])
        pool = service.verify_held_fund_pool(pool.name, opening_evidence=pdf.file_url)
        frappe.set_user("Administrator")
        return {
            "pool": pool,
            "profile": profile,
            "header": header,
            "users": users,
            "accounts": accounts,
            "opening": opening,
            "created_accounts": accounts["created"]["accounts"],
            "created_mapping_profile": accounts["created"]["profile"],
            "created_cost_centers": [cost_center],
            "created_users": list(users.values()),
            "created_policies": created_policies,
        }

    def _make_release(self, ctx, *, amount, path=None, cash=None, offset=None, suffix="1"):
        users = ctx["users"]
        header = ctx["header"]
        evidence = self._make_private_pdf(attached_doctype="BOQ Header", attached_name=header.name)
        frappe.set_user(users["qs_user"])
        return service.create_held_fund_release(
            pool=ctx["pool"].name,
            release_reference=f"S3C-LIVE-{suffix}",
            idempotency_key=f"s3c-live-{frappe.generate_hash(length=10)}",
            release_trigger=hf.TRIGGER_INITIAL_HANDOVER,
            tranche_reference=f"TR-{suffix}",
            tranche_number=int(suffix),
            settlement_path=path or hf.PATH_CASH,
            release_amount=amount,
            cash_amount=cash if cash is not None else amount,
            offset_amount=offset or "0",
            eligibility_date=nowdate(),
            eligibility_reference=f"HANDOVER-{suffix}",
            posting_date=nowdate(),
            evidence_reference=f"HANDOVER-{suffix}",
            evidence_date=nowdate(),
            bank_account=ctx["accounts"]["cash"],
            offset_expense_account=ctx["accounts"]["expense"] if offset else None,
            supporting_evidence=evidence.file_url,
        )

    def _verify_and_approve(self, ctx, release):
        users = ctx["users"]
        frappe.set_user(users["fin_user"])
        release = service.verify_held_fund_release(release.name)
        frappe.set_user(users["cm_user"])
        release = service.approve_held_fund_release(release.name)
        frappe.set_user("Administrator")
        return release

    def _cleanup_committed_fixture(self, ctx) -> None:
        """Remove only this synthetic fixture's committed rows, in dependency order.

        The opt-in race test needs committed fixtures for its second connection, so a test
        rollback cannot remove them.  Each step commits independently; failures are
        collected so the ``finally`` block never hides a leftover and the caller can fail
        on the real residue instead of silently polluting the site.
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

        for release in ctx.get("releases", ()):
            name = release.name
            if not frappe.db.exists("Contract Held-Fund Release", name):
                continue

            def drop_release(name=name):
                with service._release_guard(name):
                    doc = frappe.get_doc("Contract Held-Fund Release", name)
                    if doc.docstatus == 1:
                        doc.flags.ignore_permissions = True
                        doc.cancel()
                    frappe.delete_doc("Contract Held-Fund Release", name, force=1, ignore_permissions=True)

            attempt(f"release {name}", drop_release)

        pool_name = ctx["pool"].name
        if frappe.db.exists("Contract Held-Fund Pool", pool_name):

            def drop_pool():
                with service._pool_guard(pool_name):
                    pool = frappe.get_doc("Contract Held-Fund Pool", pool_name)
                    pool.status = "Draft Opening"
                    pool.save(ignore_permissions=True)
                    frappe.delete_doc("Contract Held-Fund Pool", pool_name, force=1, ignore_permissions=True)

            attempt("pool", drop_pool)

        opening = ctx.get("opening")
        if opening is not None and frappe.db.exists("Journal Entry", opening.name):

            def drop_opening(name=opening.name):
                doc = frappe.get_doc("Journal Entry", name)
                if doc.docstatus == 1:
                    doc.flags.ignore_permissions = True
                    doc.cancel()
                frappe.delete_doc("Journal Entry", name, force=1, ignore_permissions=True)
                frappe.db.delete("GL Entry", {"voucher_no": name})

            attempt("opening JE", drop_opening)

        profile_name = ctx["profile"].name
        customer = ctx["profile"].customer
        if frappe.db.exists("Contract Commercial Profile", profile_name):
            attempt(
                "profile",
                lambda: frappe.delete_doc(
                    "Contract Commercial Profile", profile_name, force=1, ignore_permissions=True
                ),
            )
        if customer and frappe.db.exists("Customer", customer):
            if not frappe.db.exists("Contract Commercial Profile", {"customer": customer}):
                attempt(
                    "customer",
                    lambda: frappe.delete_doc("Customer", customer, force=1, ignore_permissions=True),
                )

        for doctype, policy_name in ctx.get("created_policies", ()):
            if frappe.db.exists(doctype, policy_name):
                attempt(
                    f"{doctype} {policy_name}",
                    lambda doctype=doctype, policy_name=policy_name: frappe.delete_doc(
                        doctype, policy_name, force=1, ignore_permissions=True
                    ),
                )
        header_name = ctx["header"].name
        if frappe.db.exists("BOQ Header", header_name):
            attempt(
                "BOQ header",
                lambda: frappe.delete_doc("BOQ Header", header_name, force=1, ignore_permissions=True),
            )

        if ctx.get("created_mapping_profile"):
            mapping = ctx["created_mapping_profile"]
            if frappe.db.exists("IPC Financial Account Profile", mapping):
                attempt(
                    "mapping profile",
                    lambda: frappe.delete_doc(
                        "IPC Financial Account Profile", mapping, force=1, ignore_permissions=True
                    ),
                )
        for cost_center in ctx.get("created_cost_centers", ()):
            if frappe.db.exists("Cost Center", cost_center):
                attempt(
                    f"cost center {cost_center}",
                    lambda cost_center=cost_center: frappe.delete_doc(
                        "Cost Center", cost_center, force=1, ignore_permissions=True
                    ),
                )
        created_accounts = set(ctx.get("created_accounts") or ())
        added_components = set(ctx["accounts"].get("added_components") or ())
        if created_accounts or added_components:

            def prune_mapping():
                mapping_name = frappe.db.get_value(
                    "IPC Financial Account Profile", {"company": self.company}, "name"
                )
                if not mapping_name:
                    return
                mapping = frappe.get_doc("IPC Financial Account Profile", mapping_name)
                kept = [
                    row
                    for row in mapping.accounts
                    if (row.account or "") not in created_accounts
                    and (row.component_type or "") not in added_components
                ]
                if len(kept) != len(mapping.accounts):
                    mapping.accounts = kept
                    mapping.flags.ignore_permissions = True
                    mapping.save(ignore_permissions=True)

            attempt("prune shared account mapping", prune_mapping)
        for account in ctx.get("created_accounts", ()):
            if frappe.db.exists("Account", account):
                attempt(
                    f"account {account}",
                    lambda account=account: frappe.delete_doc(
                        "Account", account, force=1, ignore_permissions=True
                    ),
                )
        for user in ctx.get("created_users", ()):
            if frappe.db.exists("User", user):

                def drop_user(user=user):
                    frappe.db.delete("User Scope Context", {"user": user})
                    frappe.db.delete("User Permission", {"user": user})
                    frappe.delete_doc("User", user, force=1, ignore_permissions=True)

                attempt(f"user {user}", drop_user)

        residue = {
            "release": [
                r.name
                for r in ctx.get("releases", ())
                if frappe.db.exists("Contract Held-Fund Release", r.name)
            ],
            "pool": frappe.db.exists("Contract Held-Fund Pool", pool_name),
            "opening": bool(opening and frappe.db.exists("Journal Entry", opening.name)),
            "opening_gl": frappe.db.count("GL Entry", {"voucher_no": opening.name}) if opening else 0,
            "profile": frappe.db.exists("Contract Commercial Profile", profile_name),
            "boq": frappe.db.exists("BOQ Header", header_name),
            "customer": bool(
                customer
                and frappe.db.exists("Customer", customer)
                and not frappe.db.exists("Contract Commercial Profile", {"customer": customer})
            ),
            "account": [a for a in ctx.get("created_accounts", ()) if frappe.db.exists("Account", a)],
            "cost_center": [
                c for c in ctx.get("created_cost_centers", ()) if frappe.db.exists("Cost Center", c)
            ],
            "policy": [
                policy_name
                for doctype, policy_name in ctx.get("created_policies", ())
                if frappe.db.exists(doctype, policy_name)
            ],
            "user": [u for u in ctx.get("created_users", ()) if frappe.db.exists("User", u)],
        }
        if errors or any(bool(value) for value in residue.values()):
            raise AssertionError(f"Slice 3C fixture cleanup failed: errors={errors} residue={residue}")


class TestHeldFundSlice3CLive(_HeldFundLiveHelpers):
    def test_two_releases_payments_reversal_and_idempotent_retry_live(self):
        opening_date = add_days(nowdate(), -2)
        ctx = self._create_opening_and_pool(opening_date=opening_date, amount="31000")
        pool = ctx["pool"]
        users = ctx["users"]

        first = self._make_release(ctx, amount="20000", suffix="1")
        first = self._verify_and_approve(ctx, first)
        frappe.set_user(users["fin_user"])
        first = service.settle_held_fund_release(first.name, posting_date=nowdate())
        voucher = first.settlement_voucher_no

        # A valid retry returns the same settlement, never a second payment.
        retried = service.settle_held_fund_release(first.name, posting_date=nowdate())
        self.assertEqual(retried.settlement_voucher_no, voucher)
        self.assertEqual(
            frappe.db.count(
                "GL Entry",
                {"voucher_type": "Journal Entry", "voucher_no": voucher, "is_cancelled": 0},
            ),
            2,
        )

        # The second 20,000 request cannot fit against the remaining 11,000.
        second = self._make_release(ctx, amount="20000", suffix="2")
        frappe.set_user(users["fin_user"])
        second = service.verify_held_fund_release(second.name)
        frappe.set_user(users["cm_user"])
        with self.assertRaises((frappe.ValidationError, hf.HeldFundError)):
            service.approve_held_fund_release(second.name)
        frappe.set_user("Administrator")
        second.reload()
        self.assertEqual(second.status, hf.STATUS_FINANCE_VERIFIED)
        self.assertEqual(second.reservation_active, 0)
        ledger = service.reconcile_held_fund_pool(pool.name)
        self.assertEqual(ledger["active_reservations"], Decimal("0"))
        self.assertEqual(ledger["settled_releases"], Decimal("20000"))
        self.assertEqual(ledger["available_amount"], Decimal("11000"))
        self.assertEqual(ledger["gl_balance"], Decimal("11000"))
        self.assertEqual(ledger["reconciliation_difference"], Decimal("0"))

        # A third 11,000 tranche is the second payment.
        third = self._make_release(ctx, amount="11000", suffix="3")
        third = self._verify_and_approve(ctx, third)
        frappe.set_user(users["fin_user"])
        third = service.settle_held_fund_release(third.name, posting_date=nowdate())
        ledger = service.reconcile_held_fund_pool(pool.name)
        self.assertEqual(ledger["settled_releases"], Decimal("31000"))
        self.assertEqual(ledger["available_amount"], Decimal("0"))
        self.assertEqual(ledger["gl_balance"], Decimal("0"))
        self.assertEqual(ledger["reconciliation_difference"], Decimal("0"))

        # Native reversal restores the receivable and reopens exactly that reservation.
        voucher_doc = frappe.get_doc("Journal Entry", voucher)
        frappe.set_user(users["fin_user"])
        voucher_doc.cancel()
        first.reload()
        self.assertEqual(first.status, hf.STATUS_APPROVED)
        self.assertEqual(first.settlement_state, hf.SETTLEMENT_REVERSED)
        self.assertEqual(first.reservation_active, 1)
        ledger = service.reconcile_held_fund_pool(pool.name)
        self.assertEqual(ledger["settled_releases"], Decimal("11000"))
        self.assertEqual(ledger["active_reservations"], Decimal("20000"))
        self.assertEqual(ledger["available_amount"], Decimal("0"))

        frappe.set_user(users["cm_user"])
        first = service.cancel_held_fund_release(first.name, reason="Live reversal cleanup")
        frappe.set_user("Administrator")
        ledger = service.reconcile_held_fund_pool(pool.name)
        self.assertEqual(ledger["active_reservations"], Decimal("0"))
        self.assertEqual(ledger["settled_releases"], Decimal("11000"))
        self.assertEqual(ledger["available_amount"], Decimal("20000"))
        self.assertEqual(ledger["gl_balance"], Decimal("20000"))
        self.assertEqual(ledger["reconciliation_difference"], Decimal("0"))

    def test_documented_defect_offset_with_cash_split_live(self):
        opening_date = add_days(nowdate(), -2)
        ctx = self._create_opening_and_pool(opening_date=opening_date, amount="31000")
        users = ctx["users"]
        release = self._make_release(
            ctx,
            amount="20000",
            path=hf.PATH_OFFSET,
            cash="12500",
            offset="7500",
            suffix="4",
        )
        release = self._verify_and_approve(ctx, release)
        frappe.set_user(users["fin_user"])
        release = service.settle_held_fund_release(release.name, posting_date=nowdate())
        self.assertEqual(release.status, hf.STATUS_SETTLED)
        ledger = service.reconcile_held_fund_pool(ctx["pool"].name)
        self.assertEqual(ledger["settled_releases"], Decimal("20000"))
        self.assertEqual(ledger["available_amount"], Decimal("11000"))
        je = frappe.get_doc("Journal Entry", release.settlement_voucher_no)
        debits = {
            row.account: Decimal(str(row.debit_in_account_currency))
            for row in je.accounts
            if row.debit_in_account_currency
        }
        self.assertEqual(debits[ctx["accounts"]["cash"]], Decimal("12500"))
        self.assertEqual(debits[ctx["accounts"]["expense"]], Decimal("7500"))
        credit = sum(
            Decimal(str(row.credit_in_account_currency))
            for row in je.accounts
            if row.account == ctx["accounts"]["retention"]
        )
        self.assertEqual(credit, Decimal("20000"))

    def test_two_concurrent_20000_requests_only_one_wins_live(self):
        if os.environ.get("RUN_LIVE_HELD_FUND_RACE") != "1":
            self.skipTest("Set RUN_LIVE_HELD_FUND_RACE=1 to authorize the committed two-connection race.")
        opening_date = add_days(nowdate(), -2)
        ctx = self._create_opening_and_pool(opening_date=opening_date, amount="31000")
        users = ctx["users"]
        releases = [
            self._make_release(ctx, amount="20000", suffix="5"),
            self._make_release(ctx, amount="20000", suffix="6"),
        ]
        for release in releases:
            frappe.set_user(users["fin_user"])
            service.verify_held_fund_release(release.name)
        # Separate connections require committed fixtures; the race test is opt-in and
        # cleans up its unique synthetic rows in ``finally``.
        frappe.db.commit()  # nosemgrep: frappe-manual-commit
        site, sites_path = frappe.local.site, frappe.local.sites_path
        barrier = threading.Barrier(2)
        outcome = {}

        def worker(index, release_name):
            frappe.init(site=site, sites_path=sites_path)
            frappe.connect()
            frappe.set_user(users["cm_user"])
            try:
                barrier.wait(timeout=15)
                service.approve_held_fund_release(release_name)
                frappe.db.commit()  # nosemgrep: frappe-manual-commit
                outcome[index] = {"ok": True}
            except Exception as exc:  # pragma: no cover - depends on MariaDB lock timing
                frappe.db.rollback()
                outcome[index] = {"ok": False, "error": str(exc)}
            finally:
                frappe.destroy()

        threads = [
            threading.Thread(target=worker, args=(index, release.name))
            for index, release in enumerate(releases)
        ]
        try:
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=40)
            self.assertTrue(all(not thread.is_alive() for thread in threads))
            wins = [value for value in outcome.values() if value["ok"]]
            losses = [value for value in outcome.values() if not value["ok"]]
            self.assertEqual(len(wins), 1, outcome)
            self.assertEqual(len(losses), 1, outcome)
            frappe.db.commit()  # nosemgrep: frappe-manual-commit
            frappe.set_user(users["fin_user"])
            ledger = service.reconcile_held_fund_pool(ctx["pool"].name)
            self.assertEqual(ledger["active_reservations"], Decimal("20000"))
            self.assertEqual(ledger["available_amount"], Decimal("11000"))
            self.assertGreaterEqual(ledger["available_amount"], Decimal("0"))
        finally:
            ctx["releases"] = releases
            self._cleanup_committed_fixture(ctx)

    def test_create_pools_from_supplied_applied_profile_live(self):
        """Create pools through the real service on an independently activated profile.

        The fixture lifecycle tests deliberately use a small hand-built pool because an
        applied Slice 3B schedule is an owner/Finance-gated live artifact.  This test uses
        an existing applied profile instead of bypassing creation; set the three
        ``HELD_FUND_LIVE_*`` variables after the authorized activation.
        """
        profile_name = (os.environ.get("HELD_FUND_LIVE_PROFILE") or "").strip()
        cutover_name = (os.environ.get("HELD_FUND_LIVE_CUTOVER") or "").strip()
        raw_openings = os.environ.get("HELD_FUND_LIVE_OPENINGS") or "[]"
        if not profile_name or not cutover_name:
            self.skipTest("Set HELD_FUND_LIVE_PROFILE and HELD_FUND_LIVE_CUTOVER after live activation.")
        openings = json.loads(raw_openings)
        pools = service.create_held_fund_pools(
            profile_name,
            cutover_name=cutover_name,
            openings=openings,
        )
        self.assertTrue(pools)
        for pool in pools:
            self.assertTrue(pool.cost_center)
            self.assertTrue(pool.rule_code)
            self.assertTrue(pool.pool_key)
