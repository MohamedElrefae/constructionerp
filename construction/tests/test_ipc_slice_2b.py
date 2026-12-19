"""Live-ready MariaDB & ERPNext integration tests for Phase 2 Slice 2B.

Authored during offline Slice 2B implementation; DO NOT execute against
``v16.localhost`` until Slice 2B migration is explicitly authorized.
"""

from __future__ import annotations

import io
from decimal import Decimal

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from construction.api import ipc_api
from construction.services.ipc_engine import compute_canonical_sha256, dec_str, to_decimal
from construction.services.ipc_service import (
    _compute_approved_snapshot_hash,
    _compute_contract_cert_approved_snapshot_hash,
    activate_commercial_profile,
    approve_contract_certificate_commercial,
    approve_ipc_commercial,
    create_contract_opening_certificate,
    create_opening_baseline_ipc,
    lock_contract_opening_certificate,
    lock_opening_baseline_ipc,
    prepare_contract_certificate,
    prepare_ipc_calculation,
    record_consultant_certification,
    record_contract_consultant_certification,
    record_negative_reconciliation_stamp,
    submit_contract_certificate,
    submit_ipc_for_certification,
    verify_contract_certificate_finance,
    verify_ipc_finance,
    verify_opening_baseline_finance,
)
from construction.services.progress_measurement import (
    accept_progress_measurement,
    submit_progress_measurement,
)
from construction.services.quantity_revisions import create_lock_baseline
from construction.tests.test_boq_helpers import FIXTURE_PROJECT_NAME, get_or_create_test_project


class TestIPCSlice2B(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        self.project = get_or_create_test_project(FIXTURE_PROJECT_NAME)
        self.company = frappe.db.get_value("Project", self.project, "company")
        frappe.db.delete("User Scope Context", {"user": "Administrator"})
        self._created_files = []
        self._orig_settings_flags = {
            field: frappe.db.get_single_value("Construction Settings", field)
            for field in (
                "enable_progress_measurement_ledger",
                "enable_stage_plan_revisions",
                "enable_ipc_certification",
            )
        }
        frappe.db.set_single_value("Construction Settings", "enable_progress_measurement_ledger", 1)
        frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", 1)
        frappe.db.set_single_value("Construction Settings", "enable_ipc_certification", 1)

    def tearDown(self):
        frappe.set_user("Administrator")
        frappe.form_dict.pop("include_audit_appendix", None)
        for fdoc in getattr(self, "_created_files", []):
            try:
                p = fdoc.get_full_path()
                if p:
                    import os

                    if os.path.exists(p):
                        os.remove(p)
                frappe.db.delete("File", {"name": fdoc.name})
            except Exception:
                pass
        self._created_files = []
        frappe.db.rollback()
        for field, val in getattr(self, "_orig_settings_flags", {}).items():
            if frappe.db.get_single_value("Construction Settings", field) != val:
                frappe.db.set_single_value("Construction Settings", field, val)
                frappe.db.commit()

    def _make_customer(self):
        cust_name = "_Test IPC 2B Customer"
        if not frappe.db.exists("Customer", cust_name):
            cust_group = frappe.db.get_value("Customer Group", {}, "name") or "All Customer Groups"
            territory = frappe.db.get_value("Territory", {}, "name") or "All Territories"
            frappe.get_doc(
                {
                    "doctype": "Customer",
                    "customer_name": cust_name,
                    "customer_group": cust_group,
                    "territory": territory,
                }
            ).insert(ignore_permissions=True)
        return cust_name

    def _make_service_item(self):
        item_code = "_Test IPC Summary Contracting Item"
        if not frappe.db.exists("Item", item_code):
            item_group = frappe.db.get_value("Item Group", {"is_group": 0}, "name") or "All Item Groups"
            uom = frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos"
            frappe.get_doc(
                {
                    "doctype": "Item",
                    "item_code": item_code,
                    "item_name": "IPC Summary Contracting Work",
                    "item_group": item_group,
                    "stock_uom": uom,
                    "is_stock_item": 0,
                    "is_sales_item": 1,
                }
            ).insert(ignore_permissions=True)
        return item_code

    def _get_income_and_tax_accounts(self):
        income_acc = frappe.db.get_value("Company", self.company, "default_income_account")
        if not income_acc:
            income_acc = frappe.db.get_value(
                "Account",
                {"company": self.company, "is_group": 0, "root_type": "Income"},
                "name",
            )
        tax_acc = frappe.db.get_value(
            "Account",
            {"company": self.company, "is_group": 0, "account_type": "Tax"},
            "name",
        )
        if not tax_acc:
            tax_acc = frappe.db.get_value(
                "Account",
                {"company": self.company, "is_group": 0, "root_type": "Liability"},
                "name",
            )
        return income_acc, tax_acc

    def _make_user(self, prefix, roles, *, project_scope=None, project_perm_doctypes=()):
        prev_user = frappe.session.user
        frappe.set_user("Administrator")
        try:
            email = f"{prefix}_{frappe.generate_hash(length=6)}@example.com"
            role_list = list(dict.fromkeys([*roles, "Projects User"]))
            user = frappe.get_doc(
                {
                    "doctype": "User",
                    "email": email,
                    "first_name": prefix,
                    "last_name": "Test",
                    "enabled": 1,
                    "user_type": "System User",
                    "send_welcome_email": 0,
                    "roles": [{"role": r} for r in role_list],
                }
            ).insert(ignore_permissions=True)
            if project_scope:
                comp = frappe.db.get_value("Project", project_scope, "company") or self.company
                frappe.get_doc(
                    {
                        "doctype": "User Scope Context",
                        "user": user.name,
                        "company": comp,
                        "project": project_scope,
                    }
                ).insert(ignore_permissions=True)
            for dt in project_perm_doctypes:
                frappe.get_doc(
                    {
                        "doctype": "User Permission",
                        "user": user.name,
                        "allow": "Project",
                        "for_value": project_scope or self.project,
                        "apply_to_all_doctypes": 0,
                        "applicable_for": dt,
                    }
                ).insert(ignore_permissions=True)
            return user.name
        finally:
            frappe.set_user(prev_user)

    def _make_private_pdf(self, *, attached_doctype=None, attached_name=None):
        from pypdf import PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(width=72, height=72)
        writer.add_metadata({"/Title": f"IPC2B-{frappe.generate_hash(length=8)}"})
        buf = io.BytesIO()
        writer.write(buf)
        fdoc = frappe.get_doc(
            {
                "doctype": "File",
                "file_name": f"ipc2b_{frappe.generate_hash(length=6)}.pdf",
                "attached_to_doctype": attached_doctype,
                "attached_to_name": attached_name,
                "is_private": 1,
                "content": buf.getvalue(),
            }
        ).insert(ignore_permissions=True)
        self._created_files.append(fdoc)
        return fdoc

    def _make_locked_boq(self, title, items_spec):
        unit = frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos"
        header = frappe.get_doc(
            {
                "doctype": "BOQ Header",
                "title": title,
                "project": self.project,
                "status": "Draft",
                "boq_type": "Contract",
                "contract_mode": "Government Direct (Indicative BOQ)",
            }
        ).insert(ignore_permissions=True)
        group = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header.name,
                "title": f"{title} Group",
                "is_group": 1,
            }
        ).insert(ignore_permissions=True)
        items = []
        for idx, spec in enumerate(items_spec, start=1):
            leaf = frappe.get_doc(
                {
                    "doctype": "BOQ Structure",
                    "boq_header": header.name,
                    "parent_structure": group.name,
                    "title": spec.get("title") or f"{title} Item {idx}",
                    "is_group": 0,
                }
            ).insert(ignore_permissions=True)
            item = frappe.get_doc("BOQ Item", {"structure": leaf.name})
            item.quantity = spec["qty"]
            item.unit = unit
            item.contract_unit_price = spec["rate"]
            item.est_unit_cost = spec["rate"] * 0.7
            item.save(ignore_permissions=True)
            items.append(item)

        for status in ("Pricing", "Frozen", "Locked"):
            header.reload()
            header.status = status
            header.save(ignore_permissions=True)
        create_lock_baseline(header.name)
        header.reload()
        return header, items

    def _setup_profile(
        self,
        header,
        *,
        drafter: str,
        activator: str,
        contract_reference: str,
        vat_regime: str = "Historical 5% Schedule Tax",
        vat_withholding_regime: str = "Full Employer Withholding (100%)",
        vat_rate_pct: str = "5",
        negative_ipc_invoicing_enabled: int = 0,
    ):
        customer = self._make_customer()
        currency = frappe.db.get_value("Company", self.company, "default_currency") or "EGP"
        frappe.set_user(drafter)
        profile = frappe.get_doc(
            {
                "doctype": "Contract Commercial Profile",
                "boq_header": header.name,
                "project": self.project,
                "contract_reference": contract_reference,
                "company": self.company,
                "customer": customer,
                "currency": currency,
                "contract_type": "Government Direct (Indicative BOQ)",
                "deduction_mode": "weighted",
                "prices_include_vat": 0,
                "vat_rate_pct": vat_rate_pct,
                "vat_withholding_applies": 1,
                "vat_regime": vat_regime,
                "vat_withholding_regime": vat_withholding_regime,
                "negative_ipc_invoicing_enabled": negative_ipc_invoicing_enabled,
                "rounding_precision": 2,
                "rounding_mode": "ROUND_HALF_UP",
                "rounding_tolerance": "0.01",
                "effective_from": nowdate(),
            }
        ).insert(ignore_permissions=True)
        tol = frappe.get_doc(
            {
                "doctype": "Contract Quantity Tolerance Policy",
                "boq_header": header.name,
                "project": self.project,
                "commercial_profile": profile.name,
                "tolerance_reference_qty": "Original Tender Qty",
                "increase_tolerance_pct": "25",
                "decrease_tolerance_pct": "25",
                "vo_attention_threshold": "25",
                "rate_treatment_within_tolerance": "Contract Rate Unchanged",
                "rate_treatment_beyond_tolerance": "Require Approved Revised Rate / VO",
                "effective_date": nowdate(),
            }
        ).insert(ignore_permissions=True)
        init_ret = frappe.get_doc(
            {
                "doctype": "Retention Policy",
                "boq_header": header.name,
                "project": self.project,
                "commercial_profile": profile.name,
                "retention_type": "Initial Retention",
                "percentage": "5",
            }
        ).insert(ignore_permissions=True)
        final_ret = frappe.get_doc(
            {
                "doctype": "Retention Policy",
                "boq_header": header.name,
                "project": self.project,
                "commercial_profile": profile.name,
                "retention_type": "Final Retention",
                "percentage": "5",
            }
        ).insert(ignore_permissions=True)
        adv_pol = frappe.get_doc(
            {
                "doctype": "Advance Recovery Policy",
                "boq_header": header.name,
                "project": self.project,
                "commercial_profile": profile.name,
                "recovery_percentage": "15",
                "original_advance_amount": "20000",
                "opening_recovered_amount": "0",
                "remaining_advance_balance": "20000",
            }
        ).insert(ignore_permissions=True)
        profile.quantity_tolerance_policy = tol.name
        profile.initial_retention_policy_reference = init_ret.name
        profile.final_retention_policy_reference = final_ret.name
        profile.advance_recovery_policy_reference = adv_pol.name
        profile.save(ignore_permissions=True)

        frappe.set_user(activator)
        activate_commercial_profile(profile.name, finance_review=True)
        profile.reload()
        return profile, adv_pol, init_ret, final_ret

    def _record_pm(self, header, *, site_eng, qs_eng, cutoff_date, item, qty):
        frappe.set_user(site_eng)
        pm = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": header.name,
                "measurement_type": "Regular Period",
                "measurement_date": cutoff_date,
                "period_cutoff_date": cutoff_date,
                "lines": [
                    {
                        "boq_item": item.name,
                        "location_ref": "Villa-01",
                        "entry_mode": "Incremental",
                        "entered_value": qty,
                        "percent_retention": "0",
                    }
                ],
            }
        ).insert(ignore_permissions=True)
        pdf = self._make_private_pdf(attached_doctype="Progress Measurement", attached_name=pm.name)
        pm.supporting_evidence = pdf.file_url
        pm.save(ignore_permissions=True)
        submit_progress_measurement(pm.name)
        frappe.set_user(qs_eng)
        accept_progress_measurement(pm.name)
        if cutoff_date < nowdate():
            frappe.db.set_value(
                "Progress Measurement",
                pm.name,
                "qs_accepted_on",
                f"{cutoff_date} 12:00:00",
                update_modified=False,
            )
        pm.reload()
        return pm

    def _make_approved_sa_ta_cert(self, *, regime: str):
        roles_all = (
            "BOQ Header",
            "BOQ Item",
            "BOQ Item Stage",
            "Progress Measurement",
            "IPC Calculation",
            "IPC Contract Certificate",
            "Contract Commercial Profile",
        )
        qs_user = self._make_user(
            "s2b_qs",
            ["QS Engineer", "Project Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        se_user = self._make_user(
            "s2b_se",
            ["Site Engineer"],
            project_scope=self.project,
            project_perm_doctypes=("BOQ Header", "BOQ Item", "BOQ Item Stage", "Progress Measurement"),
        )
        fin_user = self._make_user(
            "s2b_fin",
            ["Accountant", "Accounts Manager", "Accounts User"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        cm_user = self._make_user(
            "s2b_cm",
            ["Contracts Manager", "Construction Owner"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )

        frappe.set_user("Administrator")
        hdr_sa, items_sa = self._make_locked_boq(
            f"S2B SA {regime}", [{"title": "SA Work", "qty": 100, "rate": 1000}]
        )
        hdr_ta, items_ta = self._make_locked_boq(
            f"S2B TA {regime}", [{"title": "TA Work", "qty": 50, "rate": 525}]
        )
        contract_ref = f"CTR-2B-{regime}-{frappe.generate_hash(length=4)}"

        if regime == "A":
            vat_regime = "Historical 5% Schedule Tax"
            vat_wht = "Full Employer Withholding (100%)"
            vat_rate = "5"
            overrides = [
                {"component_type": "VAT Added", "owner_certified_amount": "2281.25"},
                {"component_type": "VAT Withheld", "owner_certified_amount": "2281.25"},
                {"component_type": "Initial Retention", "owner_certified_amount": "2281.25"},
                {"component_type": "Advance Recovery", "owner_certified_amount": "6843.75"},
            ]
        else:
            vat_regime = "Law 157/2025 Existing (36% x 14%)"
            vat_wht = "Government Direct Remittance (20% of VAT)"
            vat_rate = "5.04"
            overrides = [
                {"component_type": "VAT Added", "owner_certified_amount": "2299.50"},
                {"component_type": "VAT Withheld", "owner_certified_amount": "459.90"},
                {"component_type": "Tax Withholding", "owner_certified_amount": "456.25"},
                {"component_type": "Initial Retention", "owner_certified_amount": "2281.25"},
                {"component_type": "Advance Recovery", "owner_certified_amount": "6843.75"},
            ]

        prof_sa, adv_sa, init_sa, _ = self._setup_profile(
            hdr_sa,
            drafter=qs_user,
            activator=cm_user,
            contract_reference=contract_ref,
            vat_regime=vat_regime,
            vat_withholding_regime=vat_wht,
            vat_rate_pct=vat_rate,
        )
        self._setup_profile(
            hdr_ta,
            drafter=qs_user,
            activator=cm_user,
            contract_reference=contract_ref,
            vat_regime=vat_regime,
            vat_withholding_regime=vat_wht,
            vat_rate_pct=vat_rate,
        )

        open_dt = add_days(nowdate(), -15)
        frappe.set_user(qs_user)
        cert0 = create_contract_opening_certificate(
            [hdr_sa.name, hdr_ta.name],
            open_dt,
            lead_boq_header=hdr_sa.name,
            advance_recovery_policy=adv_sa.name,
            initial_retention_policy=init_sa.name,
        )
        frappe.set_user(fin_user)
        verify_contract_certificate_finance(cert0.name)
        frappe.set_user(cm_user)
        lock_contract_opening_certificate(cert0.name)

        p1_dt = add_days(nowdate(), -2)
        self._record_pm(
            hdr_sa, site_eng=se_user, qs_eng=qs_user, cutoff_date=p1_dt, item=items_sa[0], qty=32.5
        )
        self._record_pm(hdr_ta, site_eng=se_user, qs_eng=qs_user, cutoff_date=p1_dt, item=items_ta[0], qty=25)

        frappe.set_user(qs_user)
        cert1 = prepare_contract_certificate(
            [hdr_sa.name, hdr_ta.name], add_days(nowdate(), -14), p1_dt, lead_boq_header=hdr_sa.name
        )
        submit_contract_certificate(cert1.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", cert1.name)
        frappe.set_user("Administrator")
        pdf1 = self._make_private_pdf(attached_doctype="IPC Contract Certificate", attached_name=cert1.name)
        frappe.set_user(qs_user)
        record_contract_consultant_certification(
            cert1.name,
            owner_ipc_reference=f"OWN-2B-{regime}-01",
            owner_ipc_document=pdf1.name,
            consultant_certified_date=p1_dt,
            summary_overrides=overrides,
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", cert1.name)
        frappe.set_user(cm_user)
        approve_contract_certificate_commercial(cert1.name)
        cert1.reload()
        return {
            "cert": cert1,
            "cert0": cert0,
            "profile": prof_sa,
            "qs_user": qs_user,
            "fin_user": fin_user,
            "cm_user": cm_user,
            "se_user": se_user,
        }

    def _build_real_ipc_sales_invoice(self, *, cert_doc, vat_amount: str, net_amount: str = "45625.00"):
        item_code = self._make_service_item()
        income_acc, tax_acc = self._get_income_and_tax_accounts()
        return frappe.get_doc(
            {
                "doctype": "Sales Invoice",
                "company": cert_doc.company,
                "customer": cert_doc.customer,
                "project": cert_doc.project,
                "currency": cert_doc.currency,
                "posting_date": nowdate(),
                "due_date": add_days(nowdate(), 30),
                "disable_rounded_total": 1,
                "is_ipc_invoice": 1,
                "ipc_summary": [
                    {
                        "source_certificate_type": "IPC Contract Certificate",
                        "ipc_contract_certificate": cert_doc.name,
                    }
                ],
                "items": [
                    {
                        "item_code": item_code,
                        "qty": 1,
                        "rate": float(net_amount),
                        "income_account": income_acc,
                        "is_progress_billing": 0,
                    }
                ],
                "taxes": [
                    {
                        "charge_type": "Actual",
                        "account_head": tax_acc,
                        "description": "IPC VAT Added",
                        "tax_amount": float(vat_amount),
                    }
                ],
            }
        )

    def test_regime_a_and_b_real_sales_invoice_bridge_and_unique_locks(self):
        # Regime A: 45,625.00 + 2,281.25 = 47,906.25 -> 36,500.00 cash due
        ctx_a = self._make_approved_sa_ta_cert(regime="A")
        cert_a = ctx_a["cert"]
        fin_a = ctx_a["fin_user"]
        self.assertEqual(Decimal(str(cert_a.approved_net_payable)), Decimal("36500.00"))
        self.assertEqual(cert_a.invoicing_status, "Pending Invoice")

        frappe.set_user(fin_a)
        si1 = self._build_real_ipc_sales_invoice(cert_doc=cert_a, vat_amount="2281.25").insert()
        cert_a.reload()
        self.assertEqual(cert_a.invoicing_status, "Draft Invoice Linked")
        self.assertEqual(cert_a.active_invoice_lock, si1.name)
        for m in cert_a.members:
            self.assertFalse(frappe.db.get_value("IPC Calculation", m.ipc_calculation, "active_invoice_lock"))

        si1.submit()
        cert_a.reload()
        self.assertEqual(cert_a.invoicing_status, "Invoiced")
        self.assertEqual(Decimal(str(si1.grand_total)), Decimal("47906.25"))

        # Duplicate SI blocked (DEC-01)
        dup_si = self._build_real_ipc_sales_invoice(cert_doc=cert_a, vat_amount="2281.25")
        with self.assertRaises(frappe.ValidationError):
            dup_si.insert()

        # Cancel requires reason + Finance role; Administrator without explicit Finance role blocked
        frappe.db.savepoint("sp_cancel_no_reason")
        with self.assertRaises(frappe.ValidationError):
            si1.cancel()
        frappe.db.rollback(save_point="sp_cancel_no_reason")
        si1.reload()

        frappe.set_user("Administrator")
        frappe.db.savepoint("sp_cancel_admin")
        frappe.db.delete(
            "Has Role",
            {
                "parent": "Administrator",
                "parenttype": "User",
                "role": ["in", ["Accountant", "Accounts Manager"]],
            },
        )
        si1.ipc_cancellation_reason = "Re-issue test"
        with self.assertRaises(frappe.PermissionError):
            si1.cancel()
        frappe.db.rollback(save_point="sp_cancel_admin")
        si1.reload()

        frappe.set_user(fin_a)
        si1.reload()
        si1.ipc_cancellation_reason = "Tax classification updated"
        si1.cancel()
        cert_a.reload()
        self.assertEqual(cert_a.status, "Commercial Approved")
        self.assertEqual(cert_a.invoicing_status, "Invoice Cancelled — Re-issue Required")
        self.assertFalse(cert_a.active_invoice_lock)
        self.assertFalse(frappe.db.get_value("Sales Invoice", si1.name, "active_ipc_lock"))

        # Draft Delete (Frappe normal delete_doc path) retains historical Data audit rows & allows replacement
        si_draft = self._build_real_ipc_sales_invoice(cert_doc=cert_a, vat_amount="2281.25").insert()
        draft_name = si_draft.name
        frappe.delete_doc("Sales Invoice", draft_name, force=False)
        self.assertFalse(frappe.db.exists("Sales Invoice", draft_name))
        cert_a.reload()
        self.assertEqual(cert_a.invoicing_status, "Invoice Cancelled — Re-issue Required")
        self.assertFalse(cert_a.linked_sales_invoice)
        self.assertFalse(cert_a.active_invoice_lock)
        audit_events = [(row.event_type, row.sales_invoice) for row in cert_a.invoice_link_audit]
        self.assertIn(("Draft Linked", draft_name), audit_events)
        self.assertIn(("Unlinked (Draft Deleted)", draft_name), audit_events)

        si2 = self._build_real_ipc_sales_invoice(cert_doc=cert_a, vat_amount="2281.25").insert()
        si2.submit()
        cert_a.reload()
        self.assertEqual(cert_a.invoicing_status, "Invoiced")
        self.assertEqual(cert_a.linked_sales_invoice, si2.name)

        # Finding 3: verify live MariaDB single-column non_unique=0 constraints & duplicate failure
        for table_name, index_name, expected_col in (
            ("tabSales Invoice", "uq_si_active_ipc_lock", "active_ipc_lock"),
            ("tabIPC Calculation", "uq_ipc_active_invoice_lock", "active_invoice_lock"),
            ("tabIPC Contract Certificate", "uq_ipcc_active_invoice_lock", "active_invoice_lock"),
        ):
            idx_rows = frappe.db.sql(
                """
                SELECT column_name
                FROM information_schema.statistics
                WHERE table_schema = DATABASE()
                  AND table_name = %s
                  AND index_name = %s
                  AND non_unique = 0
                ORDER BY seq_in_index ASC
                """,
                (table_name, index_name),
            )
            self.assertEqual([r[0] for r in idx_rows], [expected_col], f"{table_name}.{index_name}")

        # Direct DB duplicate active_ipc_lock is rejected by MariaDB uq_si_active_ipc_lock
        dup_si_row = self._build_real_ipc_sales_invoice(cert_doc=cert_a, vat_amount="2281.25")
        dup_si_row.name = f"SINV-DUP-{frappe.generate_hash(length=6)}"
        dup_si_row.flags.ignore_validate = True
        dup_si_row.active_ipc_lock = si2.active_ipc_lock
        with self.assertRaises(frappe.UniqueValidationError):
            dup_si_row.db_insert()

        # Regime B: 45,625.00 + 2,299.50 = 47,924.50 -> 37,883.35 cash due
        ctx_b = self._make_approved_sa_ta_cert(regime="B")
        cert_b = ctx_b["cert"]
        self.assertEqual(Decimal(str(cert_b.approved_net_payable)), Decimal("37883.35"))
        frappe.set_user(ctx_b["fin_user"])
        payload_b = ipc_api.get_ipc_invoice_summary_payload("IPC Contract Certificate", cert_b.name)
        self.assertEqual(Decimal(payload_b["expected_grand_total"]), Decimal("47924.50"))
        self.assertEqual(Decimal(payload_b["expected_approved_net_payable"]), Decimal("37883.35"))
        si_b = self._build_real_ipc_sales_invoice(cert_doc=cert_b, vat_amount="2299.50").insert()
        si_b.submit()
        cert_b.reload()
        self.assertEqual(cert_b.invoicing_status, "Invoiced")

    def test_governance_guards_and_bilingual_print_formats(self):
        ctx_a = self._make_approved_sa_ta_cert(regime="A")
        cert_a = ctx_a["cert"]

        # Bilingual Print Format rendering: default hides Audit Appendix; flag=1 includes it
        frappe.set_user(ctx_a["qs_user"])
        frappe.form_dict.pop("include_audit_appendix", None)
        html_owner = frappe.get_print(
            "IPC Contract Certificate",
            cert_a.name,
            print_format="Construction Bilingual IPC Contract Certificate",
        )
        self.assertIn("47,906.25", html_owner)
        self.assertIn("36,500.00", html_owner)
        self.assertNotIn("Internal Reconciliation", html_owner)

        frappe.form_dict["include_audit_appendix"] = "1"
        html_audit = frappe.get_print(
            "IPC Contract Certificate",
            cert_a.name,
            print_format="Construction Bilingual IPC Contract Certificate",
        )
        self.assertIn("Internal Reconciliation", html_audit)
        self.assertIn(cert_a.approved_snapshot_sha256, html_audit)
        frappe.form_dict.pop("include_audit_appendix", None)

        # Standalone member print format renders cleanly
        member_ipc = cert_a.members[0].ipc_calculation
        html_member = frappe.get_print(
            "IPC Calculation",
            member_ipc,
            print_format="Construction Bilingual IPC Calculation",
        )
        self.assertIn(member_ipc, html_member)

        # §15 fail-closed denial on unauthorized user
        frappe.set_user(ctx_a["se_user"])
        with self.assertRaises(frappe.PermissionError):
            ipc_api.get_ipc_certificate_print_context("IPC Contract Certificate", cert_a.name)

        # DEC-11 opening baseline rejected; DEC-03 disable_rounded_total=0 rejected; DEC-04 rejected
        frappe.set_user(ctx_a["fin_user"])
        si_open = self._build_real_ipc_sales_invoice(cert_doc=cert_a, vat_amount="2281.25")
        si_open.ipc_summary[0].ipc_contract_certificate = ctx_a["cert0"].name
        with self.assertRaises(frappe.ValidationError):
            si_open.insert()

        si_no_disable = self._build_real_ipc_sales_invoice(cert_doc=cert_a, vat_amount="2281.25")
        si_no_disable.disable_rounded_total = 0
        with self.assertRaises(frappe.ValidationError):
            si_no_disable.insert()

        si_dec04 = self._build_real_ipc_sales_invoice(cert_doc=cert_a, vat_amount="2281.25")
        si_dec04.items[0].is_progress_billing = 1
        with self.assertRaises(frappe.ValidationError):
            si_dec04.insert()

    def test_standalone_ipc_fd12_dec09_and_commercial_approver_sod(self):
        roles_all = (
            "BOQ Header",
            "BOQ Item",
            "BOQ Item Stage",
            "Progress Measurement",
            "IPC Calculation",
            "Contract Commercial Profile",
        )
        qs_user = self._make_user(
            "s2b_s_qs",
            ["QS Engineer", "Project Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        se_user = self._make_user(
            "s2b_s_se",
            ["Site Engineer"],
            project_scope=self.project,
            project_perm_doctypes=("BOQ Header", "BOQ Item", "BOQ Item Stage", "Progress Measurement"),
        )
        fin_user = self._make_user(
            "s2b_s_fin",
            ["Accountant", "Accounts Manager", "Accounts User"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        # Dual-role approver + accountant to prove SoD blocks self-invoicing
        dual_cm = self._make_user(
            "s2b_s_cm",
            ["Contracts Manager", "Accountant", "Accounts Manager", "Accounts User"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )

        frappe.set_user("Administrator")
        hdr, items = self._make_locked_boq(
            "S2B Standalone", [{"title": "Concrete", "qty": 100, "rate": 1000}]
        )
        self._setup_profile(
            hdr,
            drafter=qs_user,
            activator=dual_cm,
            contract_reference=f"CTR-STD-{frappe.generate_hash(length=4)}",
        )

        open_dt = add_days(nowdate(), -15)
        frappe.set_user(qs_user)
        ipc0 = create_opening_baseline_ipc(hdr.name, open_dt)
        frappe.set_user(fin_user)
        verify_opening_baseline_finance(ipc0.name)
        frappe.set_user(dual_cm)
        lock_opening_baseline_ipc(ipc0.name)

        # IPC-001: FD-12 positive work (10,000 + 500 VAT = 10,500) completely offset by Advance Recovery (10,500) -> 0 cash
        p1_dt = add_days(nowdate(), -5)
        self._record_pm(hdr, site_eng=se_user, qs_eng=qs_user, cutoff_date=p1_dt, item=items[0], qty=10)
        frappe.set_user(qs_user)
        ipc1 = prepare_ipc_calculation(hdr.name, add_days(nowdate(), -14), p1_dt)
        submit_ipc_for_certification(ipc1.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user("Administrator")
        pdf1 = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc1.name)
        frappe.set_user(qs_user)
        record_consultant_certification(
            ipc1.name,
            owner_ipc_reference="OWN-STD-001",
            owner_ipc_document=pdf1.name,
            consultant_certified_date=p1_dt,
            summary_overrides=[
                {"component_type": "VAT Added", "owner_certified_amount": "500.00"},
                {"component_type": "Advance Recovery", "owner_certified_amount": "10500.00"},
            ],
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user(dual_cm)
        approve_ipc_commercial(ipc1.name)
        ipc1.reload()
        self.assertEqual(ipc1.invoicing_status, "Pending Invoice")
        self.assertEqual(Decimal(str(ipc1.approved_net_payable)), Decimal("0.00"))

        # Commercial Approver SoD blocks dual_cm from submitting Sales Invoice for their own approved IPC
        item_code = self._make_service_item()
        income_acc, tax_acc = self._get_income_and_tax_accounts()
        si_fd12 = frappe.get_doc(
            {
                "doctype": "Sales Invoice",
                "company": ipc1.company,
                "customer": ipc1.customer,
                "project": ipc1.project,
                "currency": ipc1.currency,
                "posting_date": nowdate(),
                "due_date": add_days(nowdate(), 30),
                "disable_rounded_total": 1,
                "is_ipc_invoice": 1,
                "ipc_summary": [{"source_certificate_type": "IPC Calculation", "ipc_calculation": ipc1.name}],
                "items": [
                    {
                        "item_code": item_code,
                        "qty": 1,
                        "rate": 10000,
                        "income_account": income_acc,
                        "is_progress_billing": 0,
                    }
                ],
                "taxes": [
                    {
                        "charge_type": "Actual",
                        "account_head": tax_acc,
                        "description": "VAT",
                        "tax_amount": 500,
                    }
                ],
            }
        ).insert()
        frappe.db.savepoint("sp_sod_submit")
        with self.assertRaises(frappe.PermissionError):
            si_fd12.submit()
        frappe.db.rollback(save_point="sp_sod_submit")
        si_fd12.reload()
        si_fd12.delete()

        # Explicit Accountant submits VAT-bearing zero-cash SI cleanly
        frappe.set_user(fin_user)
        si_fd12_ok = frappe.get_doc(
            {
                "doctype": "Sales Invoice",
                "company": ipc1.company,
                "customer": ipc1.customer,
                "project": ipc1.project,
                "currency": ipc1.currency,
                "posting_date": nowdate(),
                "due_date": add_days(nowdate(), 30),
                "disable_rounded_total": 1,
                "is_ipc_invoice": 1,
                "ipc_summary": [{"source_certificate_type": "IPC Calculation", "ipc_calculation": ipc1.name}],
                "items": [
                    {
                        "item_code": item_code,
                        "qty": 1,
                        "rate": 10000,
                        "income_account": income_acc,
                        "is_progress_billing": 0,
                    }
                ],
                "taxes": [
                    {
                        "charge_type": "Actual",
                        "account_head": tax_acc,
                        "description": "VAT",
                        "tax_amount": 500,
                    }
                ],
            }
        ).insert()
        si_fd12_ok.submit()
        ipc1.reload()
        self.assertEqual(ipc1.invoicing_status, "Invoiced")

        # IPC-002: True zero-work / zero-cash period -> Zero-Net Closed, invoice rejected
        p2_dt = add_days(nowdate(), -3)
        frappe.set_user(qs_user)
        ipc2 = prepare_ipc_calculation(hdr.name, add_days(nowdate(), -4), p2_dt)
        submit_ipc_for_certification(ipc2.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc2.name)
        frappe.set_user("Administrator")
        pdf2 = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc2.name)
        frappe.set_user(qs_user)
        record_consultant_certification(
            ipc2.name,
            owner_ipc_reference="OWN-STD-002",
            owner_ipc_document=pdf2.name,
            consultant_certified_date=p2_dt,
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc2.name)
        frappe.set_user(dual_cm)
        approve_ipc_commercial(ipc2.name)
        ipc2.reload()
        self.assertEqual(ipc2.invoicing_status, "Zero-Net Closed")

        frappe.set_user(fin_user)
        si_zero = frappe.get_doc(
            {
                "doctype": "Sales Invoice",
                "company": ipc2.company,
                "customer": ipc2.customer,
                "project": ipc2.project,
                "currency": ipc2.currency,
                "posting_date": nowdate(),
                "due_date": add_days(nowdate(), 30),
                "disable_rounded_total": 1,
                "is_ipc_invoice": 1,
                "ipc_summary": [{"source_certificate_type": "IPC Calculation", "ipc_calculation": ipc2.name}],
                "items": [
                    {
                        "item_code": item_code,
                        "qty": 1,
                        "rate": 0,
                        "income_account": income_acc,
                        "is_progress_billing": 0,
                    }
                ],
            }
        )
        with self.assertRaises(frappe.ValidationError):
            si_zero.insert()

        # IPC-003: Negative IPC rejected at Sales Invoice bridge when negative_ipc_invoicing_enabled == 0 (DEC-09)
        p3_dt = nowdate()
        frappe.set_user(qs_user)
        ipc3 = prepare_ipc_calculation(hdr.name, add_days(nowdate(), -2), p3_dt)
        submit_ipc_for_certification(ipc3.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc3.name)
        frappe.set_user("Administrator")
        pdf3 = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc3.name)
        frappe.set_user(qs_user)
        record_consultant_certification(
            ipc3.name,
            owner_ipc_reference="OWN-STD-NEG",
            owner_ipc_document=pdf3.name,
            consultant_certified_date=p3_dt,
            summary_overrides=[
                {
                    "component_type": "Penalty / Liquidated Damages",
                    "owner_certified_amount": "500.00",
                    "approved_amount": "500.00",
                }
            ],
            net_override_reason_code="Other",
            net_override_reason="Liquidated damages",
        )
        record_negative_reconciliation_stamp(ipc3.name, "QS")
        frappe.set_user(fin_user)
        record_negative_reconciliation_stamp(ipc3.name, "Finance")
        frappe.set_user(dual_cm)
        approve_ipc_commercial(ipc3.name)
        frappe.set_user(fin_user)
        si_neg = frappe.get_doc(
            {
                "doctype": "Sales Invoice",
                "company": ipc3.company,
                "customer": ipc3.customer,
                "project": ipc3.project,
                "currency": ipc3.currency,
                "posting_date": nowdate(),
                "due_date": add_days(nowdate(), 30),
                "disable_rounded_total": 1,
                "is_ipc_invoice": 1,
                "ipc_summary": [{"source_certificate_type": "IPC Calculation", "ipc_calculation": ipc3.name}],
                "items": [
                    {
                        "item_code": item_code,
                        "qty": 1,
                        "rate": 0,
                        "income_account": income_acc,
                        "is_progress_billing": 0,
                    }
                ],
            }
        )
        with self.assertRaises(frappe.ValidationError):
            si_neg.insert()

    def test_consecutive_ipc_reprint_historical_closing_balances(self):
        """Finding 2 live test: IPC-001 keeps 7,175.00 / 4,275.00 after IPC-002 updates live policy to 331.25 / 6,556.25."""
        roles_all = (
            "BOQ Header",
            "BOQ Item",
            "BOQ Item Stage",
            "Progress Measurement",
            "IPC Calculation",
            "IPC Contract Certificate",
            "Contract Commercial Profile",
        )
        qs_user = self._make_user(
            "s2b_h_qs",
            ["QS Engineer", "Project Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        se_user = self._make_user(
            "s2b_h_se",
            ["Site Engineer"],
            project_scope=self.project,
            project_perm_doctypes=("BOQ Header", "BOQ Item", "BOQ Item Stage", "Progress Measurement"),
        )
        fin_user = self._make_user(
            "s2b_h_fin",
            ["Accountant", "Accounts Manager", "Accounts User"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        cm_user = self._make_user(
            "s2b_h_cm",
            ["Contracts Manager", "Construction Owner"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )

        frappe.set_user("Administrator")
        hdr_sa, items_sa = self._make_locked_boq(
            "S2B Hist SA", [{"title": "SA Work", "qty": 200, "rate": 1000}]
        )
        hdr_ta, items_ta = self._make_locked_boq(
            "S2B Hist TA", [{"title": "TA Work", "qty": 100, "rate": 525}]
        )
        contract_ref = f"CTR-HIST-{frappe.generate_hash(length=4)}"
        _prof_sa, adv_sa, init_sa, _ = self._setup_profile(
            hdr_sa,
            drafter=qs_user,
            activator=cm_user,
            contract_reference=contract_ref,
        )
        self._setup_profile(
            hdr_ta,
            drafter=qs_user,
            activator=cm_user,
            contract_reference=contract_ref,
        )

        open_dt = add_days(nowdate(), -20)
        frappe.set_user(qs_user)
        cert0 = create_contract_opening_certificate(
            [hdr_sa.name, hdr_ta.name],
            open_dt,
            lead_boq_header=hdr_sa.name,
            advance_recovery_policy=adv_sa.name,
            initial_retention_policy=init_sa.name,
        )
        frappe.set_user(fin_user)
        verify_contract_certificate_finance(cert0.name)
        frappe.set_user(cm_user)
        lock_contract_opening_certificate(cert0.name)

        # IPC-001: 75*1000 + 20*525 = 85,500.00 -> adv rec 12,825.00 (rem 7,175.00), ret 4,275.00
        p1_dt = add_days(nowdate(), -10)
        self._record_pm(hdr_sa, site_eng=se_user, qs_eng=qs_user, cutoff_date=p1_dt, item=items_sa[0], qty=75)
        self._record_pm(hdr_ta, site_eng=se_user, qs_eng=qs_user, cutoff_date=p1_dt, item=items_ta[0], qty=20)
        frappe.set_user(qs_user)
        cert1 = prepare_contract_certificate(
            [hdr_sa.name, hdr_ta.name], add_days(nowdate(), -19), p1_dt, lead_boq_header=hdr_sa.name
        )
        submit_contract_certificate(cert1.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", cert1.name)
        frappe.set_user("Administrator")
        pdf1 = self._make_private_pdf(attached_doctype="IPC Contract Certificate", attached_name=cert1.name)
        frappe.set_user(qs_user)
        record_contract_consultant_certification(
            cert1.name,
            owner_ipc_reference="OWN-HIST-01",
            owner_ipc_document=pdf1.name,
            consultant_certified_date=p1_dt,
            summary_overrides=[
                {"component_type": "VAT Added", "owner_certified_amount": "4275.00"},
                {"component_type": "VAT Withheld", "owner_certified_amount": "4275.00"},
                {"component_type": "Initial Retention", "owner_certified_amount": "4275.00"},
                {"component_type": "Advance Recovery", "owner_certified_amount": "12825.00"},
            ],
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", cert1.name)
        frappe.set_user(cm_user)
        approve_contract_certificate_commercial(cert1.name)

        # IPC-002: +32.5*1000 + 25*525 = 45,625.00 -> adv rec 6,843.75 (rem 331.25), ret +2,281.25 (6,556.25)
        p2_dt = add_days(nowdate(), -2)
        self._record_pm(
            hdr_sa, site_eng=se_user, qs_eng=qs_user, cutoff_date=p2_dt, item=items_sa[0], qty=32.5
        )
        self._record_pm(hdr_ta, site_eng=se_user, qs_eng=qs_user, cutoff_date=p2_dt, item=items_ta[0], qty=25)
        frappe.set_user(qs_user)
        cert2 = prepare_contract_certificate(
            [hdr_sa.name, hdr_ta.name], add_days(nowdate(), -9), p2_dt, lead_boq_header=hdr_sa.name
        )
        submit_contract_certificate(cert2.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", cert2.name)
        frappe.set_user("Administrator")
        pdf2 = self._make_private_pdf(attached_doctype="IPC Contract Certificate", attached_name=cert2.name)
        frappe.set_user(qs_user)
        record_contract_consultant_certification(
            cert2.name,
            owner_ipc_reference="OWN-HIST-02",
            owner_ipc_document=pdf2.name,
            consultant_certified_date=p2_dt,
            summary_overrides=[
                {"component_type": "VAT Added", "owner_certified_amount": "2281.25"},
                {"component_type": "VAT Withheld", "owner_certified_amount": "2281.25"},
                {"component_type": "Initial Retention", "owner_certified_amount": "2281.25"},
                {"component_type": "Advance Recovery", "owner_certified_amount": "6843.75"},
            ],
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", cert2.name)
        frappe.set_user(cm_user)
        approve_contract_certificate_commercial(cert2.name)

        # Live policy now holds 331.25 / 6,556.25; reprint BOTH IPC-001 and IPC-002 and assert distinct closing balances
        adv_sa.reload()
        init_sa.reload()
        self.assertEqual(Decimal(str(adv_sa.remaining_advance_balance)), Decimal("331.25"))
        self.assertEqual(Decimal(str(init_sa.cumulative_balance)), Decimal("6556.25"))

        frappe.set_user(qs_user)
        html1 = frappe.get_print(
            "IPC Contract Certificate",
            cert1.name,
            print_format="Construction Bilingual IPC Contract Certificate",
        )
        self.assertIn("7,175.00", html1)
        self.assertIn("4,275.00", html1)
        self.assertNotIn("331.25", html1)
        self.assertNotIn("6,556.25", html1)

        html2 = frappe.get_print(
            "IPC Contract Certificate",
            cert2.name,
            print_format="Construction Bilingual IPC Contract Certificate",
        )
        self.assertIn("331.25", html2)
        self.assertIn("6,556.25", html2)

        # Policy edit after approval must NOT alter snapshotted cert1 historical print balance
        frappe.set_user(cm_user)
        adv_sa.original_advance_amount = 25000
        adv_sa.save()
        frappe.set_user(qs_user)
        html1_after_edit = frappe.get_print(
            "IPC Contract Certificate",
            cert1.name,
            print_format="Construction Bilingual IPC Contract Certificate",
        )
        self.assertIn("7,175.00", html1_after_edit)
        self.assertIn("4,275.00", html1_after_edit)
        self.assertNotIn("12,175.00", html1_after_edit)

    def test_legacy_slice_2a_compatibility_invoicing_and_policy_edit_reprint(self):
        """Findings 1 & 2 live compatibility test: Slice 2A 12-key hashes invoice & legacy reprints stay immune to policy edits."""

        def _literal_v1_ipc_hash(doc) -> str:
            payload = {
                "name": doc.name,
                "boq_header": doc.boq_header,
                "ipc_number": doc.ipc_number,
                "sequence_no": int(doc.sequence_no),
                "is_opening_baseline": int(doc.is_opening_baseline),
                "cutoff_date": str(doc.cutoff_date or ""),
                "source_response_hash": doc.source_response_hash or "",
                "evidence_manifest_hash": doc.evidence_manifest_hash or "",
                "owner_ipc_document_hash": doc.owner_ipc_document_hash or "",
                "approved_net_payable": dec_str(to_decimal(doc.approved_net_payable)),
                "items": [
                    {
                        "boq_item": row.boq_item,
                        "current_certified_cum_qty": dec_str(to_decimal(row.current_certified_cum_qty)),
                        "approved_value": dec_str(to_decimal(row.approved_value)),
                        "progress_retention_pct": dec_str(to_decimal(row.progress_retention_pct)),
                        "deduction_value": dec_str(to_decimal(row.deduction_value)),
                        "net_value_after_deduction": dec_str(to_decimal(row.net_value_after_deduction)),
                    }
                    for row in (doc.items or ())
                ],
                "financial_summary": [
                    {
                        "component_type": row.component_type,
                        "approved_amount": dec_str(to_decimal(row.approved_amount)),
                        "cumulative_current_amount": dec_str(to_decimal(row.cumulative_current_amount)),
                    }
                    for row in (doc.financial_summary or ())
                ],
            }
            return compute_canonical_sha256(payload)

        def _literal_v1_cert_hash(doc) -> str:
            payload = {
                "name": doc.name,
                "project": doc.project,
                "contract_reference": doc.contract_reference or "",
                "certificate_number": doc.certificate_number,
                "sequence_no": int(doc.sequence_no),
                "is_opening_baseline": int(doc.is_opening_baseline),
                "cutoff_date": str(doc.cutoff_date or ""),
                "evidence_manifest_hash": doc.evidence_manifest_hash or "",
                "owner_ipc_document_hash": doc.owner_ipc_document_hash or "",
                "approved_net_payable": dec_str(to_decimal(doc.approved_net_payable)),
                "members": [
                    {
                        "boq_header": row.boq_header,
                        "ipc_calculation": row.ipc_calculation,
                        "cumulative_net_certified_work": dec_str(
                            to_decimal(row.cumulative_net_certified_work)
                        ),
                        "period_net_certified_work": dec_str(to_decimal(row.period_net_certified_work)),
                    }
                    for row in (doc.members or ())
                ],
                "financial_summary": [
                    {
                        "component_type": row.component_type,
                        "approved_amount": dec_str(to_decimal(row.approved_amount)),
                        "cumulative_current_amount": dec_str(to_decimal(row.cumulative_current_amount)),
                    }
                    for row in (doc.financial_summary or ())
                ],
            }
            return compute_canonical_sha256(payload)

        # Case 1: Legacy Slice 2A Contract Certificate
        ctx_a = self._make_approved_sa_ta_cert(regime="A")
        cert_leg = ctx_a["cert"]
        for m in cert_leg.members:
            m_doc = frappe.get_doc("IPC Calculation", m.ipc_calculation)
            frappe.db.set_value(
                "IPC Calculation",
                m_doc.name,
                {
                    "closing_balances_snapshotted": 0,
                    "closing_advance_balance_snapshot": 0,
                    "closing_initial_retention_balance_snapshot": 0,
                    "closing_final_retention_balance_snapshot": 0,
                    "certification_basis": None,
                    "finance_verified_by": None,
                    "finance_verified_on": None,
                    "finance_verification_hash": None,
                    "approved_snapshot_sha256": _literal_v1_ipc_hash(m_doc),
                },
                update_modified=False,
            )
        v1_cert_hash = _literal_v1_cert_hash(cert_leg)
        self.assertNotEqual(
            v1_cert_hash,
            _compute_contract_cert_approved_snapshot_hash(cert_leg, include_closing_balances=True),
        )
        frappe.db.set_value(
            "IPC Contract Certificate",
            cert_leg.name,
            {
                "closing_balances_snapshotted": 0,
                "closing_advance_balance_snapshot": 0,
                "closing_initial_retention_balance_snapshot": 0,
                "closing_final_retention_balance_snapshot": 0,
                "certification_basis": None,
                "finance_verified_by": None,
                "finance_verified_on": None,
                "finance_verification_hash": None,
                "approved_snapshot_sha256": v1_cert_hash,
            },
            update_modified=False,
        )
        cert_leg.reload()

        frappe.set_user(ctx_a["fin_user"])
        payload_cert = ipc_api.get_ipc_invoice_summary_payload("IPC Contract Certificate", cert_leg.name)
        self.assertEqual(payload_cert["summary_row"]["approved_snapshot_sha256"], v1_cert_hash)
        si_cert = self._build_real_ipc_sales_invoice(cert_doc=cert_leg, vat_amount="2281.25").insert()
        si_cert.submit()
        cert_leg.reload()
        self.assertEqual(cert_leg.invoicing_status, "Invoiced")
        self.assertEqual(cert_leg.linked_sales_invoice, si_cert.name)

        frappe.set_user(ctx_a["qs_user"])
        ctx_before = ipc_api.get_ipc_certificate_print_context("IPC Contract Certificate", cert_leg.name)
        self.assertFalse(ctx_before["balances"]["remaining_advance_balance_available"])
        self.assertEqual(ctx_before["balances"]["remaining_advance_balance"], "Unavailable (not snapshotted)")
        self.assertEqual(ctx_before["balances"]["initial_retention_held"], "2,281.25")

        frappe.set_user(ctx_a["cm_user"])
        adv_pol = frappe.get_doc(
            "Advance Recovery Policy", ctx_a["profile"].advance_recovery_policy_reference
        )
        adv_pol.original_advance_amount = 25000
        adv_pol.opening_recovered_amount = 1000
        adv_pol.save()

        frappe.set_user(ctx_a["qs_user"])
        ctx_after = ipc_api.get_ipc_certificate_print_context("IPC Contract Certificate", cert_leg.name)
        self.assertEqual(ctx_after["balances"], ctx_before["balances"])
        html_cert = frappe.get_print(
            "IPC Contract Certificate",
            cert_leg.name,
            print_format="Construction Bilingual IPC Contract Certificate",
        )
        self.assertIn("Unavailable (not snapshotted)", html_cert)
        self.assertIn("غير متاح (شهادة سابقة)", html_cert)
        self.assertIn("2,281.25", html_cert)
        self.assertNotIn(f"Unavailable (not snapshotted) {cert_leg.currency}", html_cert)

        # Case 2: Legacy Slice 2A Standalone IPC Calculation
        roles_all = (
            "BOQ Header",
            "BOQ Item",
            "BOQ Item Stage",
            "Progress Measurement",
            "IPC Calculation",
            "Contract Commercial Profile",
        )
        qs_s = self._make_user(
            "s2b_2a_qs",
            ["QS Engineer", "Project Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        se_s = self._make_user(
            "s2b_2a_se",
            ["Site Engineer"],
            project_scope=self.project,
            project_perm_doctypes=("BOQ Header", "BOQ Item", "BOQ Item Stage", "Progress Measurement"),
        )
        fin_s = self._make_user(
            "s2b_2a_fin",
            ["Accountant", "Accounts Manager", "Accounts User"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        cm_s = self._make_user(
            "s2b_2a_cm",
            ["Contracts Manager", "Construction Owner"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )

        frappe.set_user("Administrator")
        hdr_s, items_s = self._make_locked_boq(
            "S2B Legacy 2A Std", [{"title": "Std Work", "qty": 100, "rate": 1000}]
        )
        _prof_s, adv_s, _init_s, _ = self._setup_profile(
            hdr_s,
            drafter=qs_s,
            activator=cm_s,
            contract_reference=f"CTR-2A-STD-{frappe.generate_hash(length=4)}",
        )
        open_dt = add_days(nowdate(), -15)
        frappe.set_user(qs_s)
        ipc0 = create_opening_baseline_ipc(hdr_s.name, open_dt)
        frappe.set_user(fin_s)
        verify_opening_baseline_finance(ipc0.name)
        frappe.set_user(cm_s)
        lock_opening_baseline_ipc(ipc0.name)

        p1_dt = add_days(nowdate(), -5)
        self._record_pm(hdr_s, site_eng=se_s, qs_eng=qs_s, cutoff_date=p1_dt, item=items_s[0], qty=10)
        frappe.set_user(qs_s)
        ipc1 = prepare_ipc_calculation(hdr_s.name, add_days(nowdate(), -14), p1_dt)
        submit_ipc_for_certification(ipc1.name)
        frappe.set_user(fin_s)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user("Administrator")
        pdf1 = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc1.name)
        frappe.set_user(qs_s)
        record_consultant_certification(
            ipc1.name,
            owner_ipc_reference="OWN-2A-STD-01",
            owner_ipc_document=pdf1.name,
            consultant_certified_date=p1_dt,
            summary_overrides=[
                {"component_type": "VAT Added", "owner_certified_amount": "500.00"},
                {"component_type": "VAT Withheld", "owner_certified_amount": "500.00"},
                {"component_type": "Initial Retention", "owner_certified_amount": "500.00"},
                {"component_type": "Advance Recovery", "owner_certified_amount": "1500.00"},
            ],
        )
        frappe.set_user(fin_s)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user(cm_s)
        approve_ipc_commercial(ipc1.name)
        ipc1.reload()

        v1_std_hash = _literal_v1_ipc_hash(ipc1)
        self.assertNotEqual(
            v1_std_hash,
            _compute_approved_snapshot_hash(ipc1, include_closing_balances=True),
        )
        frappe.db.set_value(
            "IPC Calculation",
            ipc1.name,
            {
                "closing_balances_snapshotted": 0,
                "closing_advance_balance_snapshot": 0,
                "closing_initial_retention_balance_snapshot": 0,
                "closing_final_retention_balance_snapshot": 0,
                "certification_basis": None,
                "finance_verified_by": None,
                "finance_verified_on": None,
                "finance_verification_hash": None,
                "approved_snapshot_sha256": v1_std_hash,
            },
            update_modified=False,
        )
        ipc1.reload()

        adv_s.reload()
        adv_s.original_advance_amount = 25000
        adv_s.save()

        frappe.set_user(qs_s)
        ctx_std = ipc_api.get_ipc_certificate_print_context("IPC Calculation", ipc1.name)
        self.assertFalse(ctx_std["balances"]["remaining_advance_balance_available"])
        self.assertEqual(ctx_std["balances"]["remaining_advance_balance"], "Unavailable (not snapshotted)")
        self.assertEqual(ctx_std["balances"]["initial_retention_held"], "500.00")
        html_std = frappe.get_print(
            "IPC Calculation",
            ipc1.name,
            print_format="Construction Bilingual IPC Calculation",
        )
        self.assertIn("Unavailable (not snapshotted)", html_std)
        self.assertIn("غير متاح (شهادة سابقة)", html_std)
        self.assertIn("500.00", html_std)
        self.assertNotIn("23,500.00", html_std)
        self.assertNotIn(f"Unavailable (not snapshotted) {ipc1.currency}", html_std)

        frappe.set_user(fin_s)
        payload_std = ipc_api.get_ipc_invoice_summary_payload("IPC Calculation", ipc1.name)
        self.assertEqual(payload_std["summary_row"]["approved_snapshot_sha256"], v1_std_hash)
        item_code = self._make_service_item()
        income_acc, tax_acc = self._get_income_and_tax_accounts()
        si_std = frappe.get_doc(
            {
                "doctype": "Sales Invoice",
                "company": ipc1.company,
                "customer": ipc1.customer,
                "project": ipc1.project,
                "currency": ipc1.currency,
                "posting_date": nowdate(),
                "due_date": add_days(nowdate(), 30),
                "disable_rounded_total": 1,
                "is_ipc_invoice": 1,
                "ipc_summary": [{"source_certificate_type": "IPC Calculation", "ipc_calculation": ipc1.name}],
                "items": [
                    {
                        "item_code": item_code,
                        "qty": 1,
                        "rate": 10000,
                        "income_account": income_acc,
                        "is_progress_billing": 0,
                    }
                ],
                "taxes": [
                    {
                        "charge_type": "Actual",
                        "account_head": tax_acc,
                        "description": "IPC VAT Added",
                        "tax_amount": 500,
                    }
                ],
            }
        ).insert()
        si_std.submit()
        ipc1.reload()
        self.assertEqual(ipc1.invoicing_status, "Invoiced")
        self.assertEqual(ipc1.linked_sales_invoice, si_std.name)
