"""Live-ready MariaDB & ERPNext integration tests for Phase 2 Slice 2C.

Authored during offline Slice 2C implementation; DO NOT execute against
``v16.localhost`` until Slice 2C migration is explicitly authorized.
"""

from __future__ import annotations

import io
import os
from decimal import Decimal

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from construction.api import ipc_api
from construction.services.ipc_service import (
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


class TestIPCSlice2C(FrappeTestCase):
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
        for fdoc in getattr(self, "_created_files", []):
            try:
                p = fdoc.get_full_path()
                if p and os.path.exists(p):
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
        cust_name = "_Test IPC 2C Customer"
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
        item_code = "_Test IPC 2C Summary Item"
        if not frappe.db.exists("Item", item_code):
            item_group = frappe.db.get_value("Item Group", {"is_group": 0}, "name") or "All Item Groups"
            uom = frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos"
            frappe.get_doc(
                {
                    "doctype": "Item",
                    "item_code": item_code,
                    "item_name": "IPC 2C Summary Contracting Work",
                    "item_group": item_group,
                    "stock_uom": uom,
                    "is_stock_item": 0,
                    "is_sales_item": 1,
                }
            ).insert(ignore_permissions=True)
        return item_code

    def _get_income_and_tax_accounts(self):
        income_acc = frappe.db.get_value(
            "Company", self.company, "default_income_account"
        ) or frappe.db.get_value(
            "Account", {"company": self.company, "is_group": 0, "root_type": "Income"}, "name"
        )
        tax_acc = frappe.db.get_value(
            "Account", {"company": self.company, "is_group": 0, "account_type": "Tax"}, "name"
        ) or frappe.db.get_value(
            "Account", {"company": self.company, "is_group": 0, "root_type": "Liability"}, "name"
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
        writer.add_metadata({"/Title": f"IPC2C-{frappe.generate_hash(length=8)}"})
        buf = io.BytesIO()
        writer.write(buf)
        fdoc = frappe.get_doc(
            {
                "doctype": "File",
                "file_name": f"ipc2c_{frappe.generate_hash(length=6)}.pdf",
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
        vat_regime: str = "Law 157/2025 Existing (36% x 14%)",
        vat_withholding_regime: str = "Government Direct Remittance (20% of VAT)",
        vat_rate_pct: str = "5.04",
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

    def _record_pm(
        self,
        header,
        *,
        site_eng,
        qs_eng,
        cutoff_date,
        item,
        qty,
        reference_pm=None,
        adjustment_reason: str | None = None,
    ):
        frappe.set_user(site_eng)
        line_payload = {
            "boq_item": item.name,
            "location_ref": "Villa-01",
            "entry_mode": "Incremental",
            "entered_value": qty,
            "percent_retention": "0",
        }
        if reference_pm is not None:
            line_payload["reference_measurement"] = reference_pm.name
            line_payload["reference_measurement_line"] = reference_pm.lines[0].name
            line_payload["adjustment_reason"] = adjustment_reason or "Remeasurement reversal"
        pm = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": header.name,
                "measurement_type": "Regular Period"
                if Decimal(str(qty)) >= 0
                else "Dated Adjustment / Correction",
                "measurement_date": cutoff_date,
                "period_cutoff_date": cutoff_date,
                "lines": [line_payload],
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

    def _setup_roles(self):
        roles_all = (
            "BOQ Header",
            "BOQ Item",
            "BOQ Item Stage",
            "Progress Measurement",
            "IPC Calculation",
            "IPC Contract Certificate",
            "IPC Adjustment",
            "Contract Commercial Profile",
        )
        qs_user = self._make_user(
            "s2c_qs",
            ["QS Engineer", "Project Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        se_user = self._make_user(
            "s2c_se",
            ["Site Engineer"],
            project_scope=self.project,
            project_perm_doctypes=("BOQ Header", "BOQ Item", "BOQ Item Stage", "Progress Measurement"),
        )
        fin_user = self._make_user(
            "s2c_fin",
            ["Accountant", "Accounts Manager", "Accounts User"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        cm_user = self._make_user(
            "s2c_cm",
            ["Contracts Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        owner_user = self._make_user(
            "s2c_owner",
            ["Construction Owner"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        return {
            "qs_user": qs_user,
            "se_user": se_user,
            "fin_user": fin_user,
            "cm_user": cm_user,
            "owner_user": owner_user,
        }

    def test_ipc_adjustment_sod_immutability_and_carry_forward_standalone_and_contract(self):
        users = self._setup_roles()
        qs_user, se_user, fin_user, cm_user = (
            users["qs_user"],
            users["se_user"],
            users["fin_user"],
            users["cm_user"],
        )

        frappe.set_user("Administrator")
        hdr, items = self._make_locked_boq(
            "S2C Standalone BOQ", [{"title": "Concrete", "qty": 100, "rate": 1000}]
        )
        _prof, adv_pol, _init_ret, _ = self._setup_profile(
            hdr,
            drafter=qs_user,
            activator=cm_user,
            contract_reference=f"CTR-2C-ST-{frappe.generate_hash(length=4)}",
        )

        open_dt = add_days(nowdate(), -20)
        frappe.set_user(qs_user)
        ipc0 = create_opening_baseline_ipc(
            hdr.name, open_dt, items_payload=[{"boq_item": items[0].name, "current_certified_cum_qty": 10}]
        )
        frappe.set_user(fin_user)
        verify_opening_baseline_finance(ipc0.name)
        frappe.set_user(cm_user)
        lock_opening_baseline_ipc(ipc0.name)

        p1_dt = add_days(nowdate(), -10)
        self._record_pm(hdr, site_eng=se_user, qs_eng=qs_user, cutoff_date=open_dt, item=items[0], qty=10)
        self._record_pm(hdr, site_eng=se_user, qs_eng=qs_user, cutoff_date=p1_dt, item=items[0], qty=20)
        frappe.set_user(qs_user)
        ipc1 = prepare_ipc_calculation(hdr.name, add_days(nowdate(), -19), p1_dt, cutoff_date=p1_dt)
        submit_ipc_for_certification(ipc1.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user("Administrator")
        pdf1 = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc1.name)
        frappe.set_user(qs_user)
        record_consultant_certification(
            ipc1.name,
            owner_ipc_reference="OWN-2C-01",
            owner_ipc_document=pdf1.file_url,
            consultant_certified_date=p1_dt,
            summary_overrides=[
                {
                    "component_type": "Advance Recovery",
                    "owner_certified_amount": "3000.00",
                    "approved_amount": "3000.00",
                },
                {
                    "component_type": "Initial Retention",
                    "owner_certified_amount": "1000.00",
                    "approved_amount": "1000.00",
                },
            ],
            net_override_reason_code="Other",
            net_override_reason="Standard advance and retention",
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user(cm_user)
        ipc1 = approve_ipc_commercial(ipc1.name)
        orig_hash = ipc1.approved_snapshot_sha256

        # QS creates IPC Adjustment reducing certified qty 30 -> 28 and advance recovery delta -300
        frappe.set_user(qs_user)
        adj = ipc_api.create_ipc_adjustment(
            source_certificate_type="IPC Calculation",
            target_certificate_name=ipc1.name,
            adjustment_type="Item Qty/Value Correction",
            financial_effect="Carry Into Next IPC",
            reason="Remeasurement reduction by 2 m3",
            affected_boq_items=[
                {
                    "boq_item": items[0].name,
                    "adjusted_qty": 28,
                    "adjusted_value": 28000,
                    "negative_classification": "Quantity Movement",
                    "item_reason": "Two pours deferred",
                }
            ],
            advance_recovery_delta="-300.00",
        )
        adj_doc = frappe.get_doc("IPC Adjustment", adj["name"])
        frappe.set_user("Administrator")
        adj_pdf = self._make_private_pdf(attached_doctype="IPC Adjustment", attached_name=adj_doc.name)
        frappe.set_user(qs_user)
        adj_doc.reload()
        adj_doc.supporting_evidence = adj_pdf.file_url
        adj_doc.save()

        frappe.db.savepoint("sp_adj_sod_fin")
        with self.assertRaises(frappe.PermissionError):
            ipc_api.verify_ipc_adjustment_finance(adj_doc.name)
        frappe.db.rollback(save_point="sp_adj_sod_fin")

        frappe.set_user(fin_user)
        ipc_api.verify_ipc_adjustment_finance(adj_doc.name)

        frappe.db.savepoint("sp_adj_sod_comm")
        with self.assertRaises(frappe.PermissionError):
            ipc_api.approve_ipc_adjustment(adj_doc.name)
        frappe.db.rollback(save_point="sp_adj_sod_comm")

        frappe.set_user(cm_user)
        adj_approved = ipc_api.approve_ipc_adjustment(adj_doc.name)
        self.assertEqual(adj_approved["status"], "Approved")

        # Original IPC-001 unchanged, advance policy & BOQ synced, IPC-002 carries forward adjusted 28 m3
        ipc1.reload()
        self.assertEqual(ipc1.approved_snapshot_sha256, orig_hash)
        adv_pol.reload()
        self.assertEqual(Decimal(str(adv_pol.remaining_advance_balance)), Decimal("17300"))
        self.assertEqual(
            Decimal(str(frappe.db.get_value("BOQ Item", items[0].name, "quantity_certified"))), Decimal("28")
        )

        p2_dt = add_days(nowdate(), -5)
        self._record_pm(hdr, site_eng=se_user, qs_eng=qs_user, cutoff_date=p2_dt, item=items[0], qty=10)
        frappe.set_user(qs_user)
        ipc2 = prepare_ipc_calculation(hdr.name, add_days(p1_dt, 1), p2_dt, cutoff_date=p2_dt)
        self.assertEqual(Decimal(str(ipc2.items[0].prior_certified_cum_qty)), Decimal("28"))

    def test_full_certificate_supersession_with_sales_invoice_guard_and_picker_exclusion(self):
        users = self._setup_roles()
        qs_user, se_user, fin_user, cm_user = (
            users["qs_user"],
            users["se_user"],
            users["fin_user"],
            users["cm_user"],
        )

        frappe.set_user("Administrator")
        hdr_sa, items_sa = self._make_locked_boq(
            "S2C Sup SA", [{"title": "SA Work", "qty": 100, "rate": 1000}]
        )
        hdr_ta, items_ta = self._make_locked_boq("S2C Sup TA", [{"title": "TA Work", "qty": 50, "rate": 500}])
        contract_ref = f"CTR-2C-SUP-{frappe.generate_hash(length=4)}"
        _prof_sa, adv_pol, _init_ret, _ = self._setup_profile(
            hdr_sa, drafter=qs_user, activator=cm_user, contract_reference=contract_ref
        )
        self._setup_profile(hdr_ta, drafter=qs_user, activator=cm_user, contract_reference=contract_ref)

        open_dt = add_days(nowdate(), -20)
        frappe.set_user(qs_user)
        cert0 = create_contract_opening_certificate(
            [hdr_sa.name, hdr_ta.name],
            open_dt,
            lead_boq_header=hdr_sa.name,
            contract_reference=contract_ref,
        )
        frappe.set_user(fin_user)
        verify_contract_certificate_finance(cert0.name)
        frappe.set_user(cm_user)
        lock_contract_opening_certificate(cert0.name)

        p1_dt = add_days(nowdate(), -10)
        self._record_pm(hdr_sa, site_eng=se_user, qs_eng=qs_user, cutoff_date=p1_dt, item=items_sa[0], qty=20)
        self._record_pm(hdr_ta, site_eng=se_user, qs_eng=qs_user, cutoff_date=p1_dt, item=items_ta[0], qty=10)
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
            owner_ipc_reference="OWN-2C-SUP",
            owner_ipc_document=pdf1.name,
            consultant_certified_date=p1_dt,
            summary_overrides=[
                {
                    "component_type": "VAT Added",
                    "owner_certified_amount": "1260.00",
                    "approved_amount": "1260.00",
                },
                {
                    "component_type": "VAT Withheld",
                    "owner_certified_amount": "252.00",
                    "approved_amount": "252.00",
                },
                {
                    "component_type": "Tax Withholding",
                    "owner_certified_amount": "250.00",
                    "approved_amount": "250.00",
                },
                {
                    "component_type": "Advance Recovery",
                    "owner_certified_amount": "3750.00",
                    "approved_amount": "3750.00",
                },
                {
                    "component_type": "Initial Retention",
                    "owner_certified_amount": "1250.00",
                    "approved_amount": "1250.00",
                },
            ],
            net_override_reason_code="Other",
            net_override_reason="Standard deductions",
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", cert1.name)
        frappe.set_user(cm_user)
        cert1 = approve_contract_certificate_commercial(cert1.name)

        # Link draft Sales Invoice -> blocks supersession
        item_code = self._make_service_item()
        income_acc, tax_acc = self._get_income_and_tax_accounts()
        frappe.set_user(fin_user)
        draft_si = frappe.get_doc(
            {
                "doctype": "Sales Invoice",
                "company": cert1.company,
                "customer": cert1.customer,
                "project": cert1.project,
                "currency": cert1.currency,
                "posting_date": nowdate(),
                "due_date": add_days(nowdate(), 30),
                "disable_rounded_total": 1,
                "is_ipc_invoice": 1,
                "ipc_summary": [
                    {
                        "source_certificate_type": "IPC Contract Certificate",
                        "ipc_contract_certificate": cert1.name,
                    }
                ],
                "items": [{"item_code": item_code, "qty": 1, "rate": 25000.0, "income_account": income_acc}],
                "taxes": [
                    {
                        "charge_type": "Actual",
                        "account_head": tax_acc,
                        "description": "VAT",
                        "tax_amount": 1260.0,
                    }
                ],
            }
        ).insert()

        frappe.set_user(qs_user)
        frappe.db.savepoint("sp_sup_blocked_si")
        with self.assertRaises(frappe.ValidationError):
            ipc_api.create_ipc_adjustment(
                source_certificate_type="IPC Contract Certificate",
                target_certificate_name=cert1.name,
                adjustment_type="Full Certificate Supersession",
                financial_effect="Supersede Prior Unsettled Invoice",
                reason="Blocked while draft SI exists",
            )
        frappe.db.rollback(save_point="sp_sup_blocked_si")

        # Delete draft SI -> create + approve Full Certificate Supersession
        frappe.set_user(fin_user)
        frappe.delete_doc("Sales Invoice", draft_si.name, force=False)

        frappe.set_user(qs_user)
        sup_adj = ipc_api.create_ipc_adjustment(
            source_certificate_type="IPC Contract Certificate",
            target_certificate_name=cert1.name,
            adjustment_type="Full Certificate Supersession",
            financial_effect="Supersede Prior Unsettled Invoice",
            reason="Supersede combined contract certificate",
        )
        sup_doc = frappe.get_doc("IPC Adjustment", sup_adj["name"])
        sup_pdf = self._make_private_pdf(attached_doctype="IPC Adjustment", attached_name=sup_doc.name)
        sup_doc.supporting_evidence = sup_pdf.file_url
        sup_doc.save()

        frappe.set_user(fin_user)
        ipc_api.verify_ipc_adjustment_finance(sup_doc.name)
        frappe.set_user(cm_user)
        sup_res = ipc_api.approve_ipc_adjustment(sup_doc.name)

        cert1.reload()
        self.assertEqual(cert1.status, "Superseded")
        self.assertEqual(cert1.superseded_by_certificate, sup_res["replacement_contract_certificate"])
        repl = frappe.get_doc("IPC Contract Certificate", sup_res["replacement_contract_certificate"])
        self.assertEqual(repl.supersedes_certificate, cert1.name)
        self.assertEqual(repl.status, "Draft")
        adv_pol.reload()
        self.assertEqual(Decimal(str(adv_pol.remaining_advance_balance)), Decimal("20000"))

        frappe.set_user(fin_user)
        inv_list = ipc_api.get_invoiceable_ipc_certificates(
            cert1.company, cert1.project, cert1.customer, cert1.currency
        )
        self.assertFalse(any(r["name"] == cert1.name for r in inv_list))

    def test_workbench_live_api_frozen_balances_overrides_d12_and_fd06(self):
        users = self._setup_roles()
        qs_user, se_user, fin_user, cm_user, owner_user = (
            users["qs_user"],
            users["se_user"],
            users["fin_user"],
            users["cm_user"],
            users["owner_user"],
        )

        frappe.set_user("Administrator")
        hdr, items = self._make_locked_boq("S2C WB BOQ", [{"title": "Excavation", "qty": 100, "rate": 1000}])
        _prof, adv_pol, _, _ = self._setup_profile(
            hdr,
            drafter=qs_user,
            activator=cm_user,
            contract_reference=f"CTR-2C-WB-{frappe.generate_hash(length=4)}",
            negative_ipc_invoicing_enabled=0,
        )

        open_dt = add_days(nowdate(), -20)
        frappe.set_user(qs_user)
        ipc0 = create_opening_baseline_ipc(
            hdr.name, open_dt, items_payload=[{"boq_item": items[0].name, "current_certified_cum_qty": 20}]
        )
        frappe.set_user(fin_user)
        verify_opening_baseline_finance(ipc0.name)
        frappe.set_user(cm_user)
        lock_opening_baseline_ipc(ipc0.name)

        p1_dt = add_days(nowdate(), -10)
        self._record_pm(hdr, site_eng=se_user, qs_eng=qs_user, cutoff_date=open_dt, item=items[0], qty=20)
        pm1 = self._record_pm(hdr, site_eng=se_user, qs_eng=qs_user, cutoff_date=p1_dt, item=items[0], qty=10)
        frappe.set_user(qs_user)
        ipc1 = prepare_ipc_calculation(hdr.name, add_days(nowdate(), -19), p1_dt, cutoff_date=p1_dt)
        submit_ipc_for_certification(ipc1.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user(qs_user)
        pdf1 = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc1.name)
        record_consultant_certification(
            ipc1.name,
            owner_ipc_reference="OWN-2C-WB-1",
            owner_ipc_document=pdf1.file_url,
            consultant_certified_date=p1_dt,
            summary_overrides=[
                {
                    "component_type": "Advance Recovery",
                    "owner_certified_amount": "1500.00",
                    "approved_amount": "1500.00",
                }
            ],
            net_override_reason_code="Advance Adjustment",
            net_override_reason="Standard advance recovery",
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user(cm_user)
        ipc1 = approve_ipc_commercial(ipc1.name)

        # Edit live Advance Recovery Policy -> Workbench still prints frozen closing balance 18,500
        frappe.set_user("Administrator")
        frappe.db.set_value("Advance Recovery Policy", adv_pol.name, "remaining_advance_balance", "99999.00")
        frappe.set_user(cm_user)
        wb1 = ipc_api.get_ipc_workbench_data("IPC Calculation", ipc1.name)
        self.assertEqual(Decimal(wb1["kpis"]["remaining_advance_balance"]), Decimal("18500"))
        self.assertFalse(wb1["header"]["can_edit_overrides"])

        # Partial / unauthorized or out-of-scope user cannot read Workbench (fail-closed permission check)
        frappe.set_user(se_user)
        frappe.db.savepoint("sp_wb_se_noperm")
        with self.assertRaises(frappe.PermissionError):
            ipc_api.get_ipc_workbench_data("IPC Calculation", ipc1.name)
        frappe.db.rollback(save_point="sp_wb_se_noperm")

        other_project = get_or_create_test_project(f"_Test S2C Other Proj {frappe.generate_hash(length=4)}")
        no_perm_user = self._make_user(
            "s2c_noperm",
            ["QS Engineer"],
            project_scope=other_project,
            project_perm_doctypes=("Project", "BOQ Header", "IPC Calculation"),
        )
        frappe.set_user(no_perm_user)
        frappe.db.savepoint("sp_wb_noperm")
        with self.assertRaises(frappe.PermissionError):
            ipc_api.get_ipc_workbench_data("IPC Calculation", ipc1.name)
        frappe.db.rollback(save_point="sp_wb_noperm")

        # D12 Case 2: negative period creates Pending Reconciliation + Workbench edit clears partial stamps + FD-06 blocks picker
        p2_dt = add_days(nowdate(), -4)
        self._record_pm(
            hdr,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=p2_dt,
            item=items[0],
            qty=-5,
            reference_pm=pm1,
        )
        frappe.set_user(qs_user)
        ipc2 = prepare_ipc_calculation(hdr.name, add_days(p1_dt, 1), p2_dt, cutoff_date=p2_dt)
        submit_ipc_for_certification(ipc2.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc2.name)
        frappe.set_user(qs_user)
        pdf2 = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc2.name)
        record_consultant_certification(
            ipc2.name,
            owner_ipc_reference="OWN-2C-WB-2",
            owner_ipc_document=pdf2.file_url,
            consultant_certified_date=p2_dt,
        )
        frappe.set_user(qs_user)
        record_negative_reconciliation_stamp(ipc2.name, "QS")
        frappe.set_user(cm_user)
        wb2 = ipc_api.save_ipc_workbench_overrides(
            doctype="IPC Calculation",
            docname=ipc2.name,
            summary_overrides=[
                {
                    "component_type": "Initial Retention",
                    "owner_certified_amount": "100.00",
                    "approved_amount": "100.00",
                }
            ],
            net_override_reason_code="Retention Adjustment",
            net_override_reason="Edit clears prior D12 stamps",
        )
        self.assertEqual(wb2["d12_summary"]["qs_reconciled_by"], "")

        frappe.set_user(qs_user)
        record_negative_reconciliation_stamp(ipc2.name, "QS")
        frappe.set_user(fin_user)
        record_negative_reconciliation_stamp(ipc2.name, "Finance")
        frappe.set_user(cm_user)
        record_negative_reconciliation_stamp(ipc2.name, "Commercial")
        frappe.set_user(owner_user)
        ipc2 = approve_ipc_commercial(ipc2.name)

        frappe.set_user(fin_user)
        inv_rows = ipc_api.get_invoiceable_ipc_certificates(
            ipc2.company, ipc2.project, ipc2.customer, ipc2.currency
        )
        neg_entry = next(r for r in inv_rows if r["name"] == ipc2.name)
        self.assertTrue(neg_entry["negative_invoicing_blocked"])
        payload1 = ipc_api.get_ipc_invoice_summary_payload("IPC Calculation", ipc1.name)
        self.assertEqual(Decimal(str(payload1["expected_approved_net_payable"])), Decimal("8500.00"))

    def test_desk_entry_finance_snapshot_binding_and_late_older_cert_correction(self):
        users = self._setup_roles()
        qs_user, se_user, fin_user, cm_user = (
            users["qs_user"],
            users["se_user"],
            users["fin_user"],
            users["cm_user"],
        )

        frappe.set_user("Administrator")
        hdr, items = self._make_locked_boq(
            "S2C Desk & Late BOQ", [{"title": "Concrete", "qty": 300, "rate": 1000}]
        )
        _prof, adv_pol, init_ret, _ = self._setup_profile(
            hdr,
            drafter=qs_user,
            activator=cm_user,
            contract_reference=f"CTR-2C-LATE-{frappe.generate_hash(length=4)}",
        )

        open_dt = add_days(nowdate(), -30)
        frappe.set_user(qs_user)
        ipc0 = create_opening_baseline_ipc(hdr.name, open_dt)
        frappe.set_user(fin_user)
        verify_opening_baseline_finance(ipc0.name)
        frappe.set_user(cm_user)
        lock_opening_baseline_ipc(ipc0.name)

        # Approve IPC-001 (100 m3, Advance 1,000, Retention 500)
        p1_dt = add_days(nowdate(), -20)
        self._record_pm(hdr, site_eng=se_user, qs_eng=qs_user, cutoff_date=p1_dt, item=items[0], qty=100)
        frappe.set_user(qs_user)
        ipc1 = prepare_ipc_calculation(hdr.name, add_days(open_dt, 1), p1_dt, cutoff_date=p1_dt)
        submit_ipc_for_certification(ipc1.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user(qs_user)
        pdf1 = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc1.name)
        record_consultant_certification(
            ipc1.name,
            owner_ipc_reference="OWN-2C-L1",
            owner_ipc_document=pdf1.file_url,
            consultant_certified_date=p1_dt,
            summary_overrides=[
                {
                    "component_type": "Advance Recovery",
                    "owner_certified_amount": "1000",
                    "approved_amount": "1000",
                },
                {
                    "component_type": "Initial Retention",
                    "owner_certified_amount": "500",
                    "approved_amount": "500",
                },
            ],
            net_override_reason_code="Other",
            net_override_reason="Period 1 deductions",
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user(cm_user)
        ipc1 = approve_ipc_commercial(ipc1.name)

        # Approve IPC-002 (cum 120 m3, Advance 2,000, Retention 1,000)
        p2_dt = add_days(nowdate(), -10)
        self._record_pm(hdr, site_eng=se_user, qs_eng=qs_user, cutoff_date=p2_dt, item=items[0], qty=20)
        frappe.set_user(qs_user)
        ipc2 = prepare_ipc_calculation(hdr.name, add_days(p1_dt, 1), p2_dt, cutoff_date=p2_dt)
        submit_ipc_for_certification(ipc2.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc2.name)
        frappe.set_user(qs_user)
        pdf2 = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc2.name)
        record_consultant_certification(
            ipc2.name,
            owner_ipc_reference="OWN-2C-L2",
            owner_ipc_document=pdf2.file_url,
            consultant_certified_date=p2_dt,
            summary_overrides=[
                {
                    "component_type": "Advance Recovery",
                    "owner_certified_amount": "2000",
                    "approved_amount": "2000",
                },
                {
                    "component_type": "Initial Retention",
                    "owner_certified_amount": "1000",
                    "approved_amount": "1000",
                },
            ],
            net_override_reason_code="Other",
            net_override_reason="Period 2 deductions",
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc2.name)
        frappe.set_user(cm_user)
        ipc2 = approve_ipc_commercial(ipc2.name)

        # Finding 1 + 2: Desk-created correction targeting older IPC-001
        frappe.set_user(qs_user)
        adj = frappe.get_doc(
            {
                "doctype": "IPC Adjustment",
                "source_certificate_type": "IPC Calculation",
                "original_ipc_calculation": ipc1.name,
                "adjustment_type": "Item Qty/Value Correction",
                "financial_effect": "Carry Into Next IPC",
                "reason": "Late Desk correction on IPC-001",
                "affected_boq_items": [
                    {
                        "boq_item": items[0].name,
                        "adjusted_qty": 95,
                        "negative_classification": "Quantity Movement",
                        "item_reason": "Initial draft entry",
                    }
                ],
            }
        ).insert()
        self.assertEqual(Decimal(str(adj.affected_boq_items[0].delta_qty)), Decimal("-5"))

        adj_pdf1 = self._make_private_pdf(attached_doctype="IPC Adjustment", attached_name=adj.name)
        adj.supporting_evidence = adj_pdf1.file_url
        adj.save()
        frappe.set_user(fin_user)
        adj = frappe.get_doc("IPC Adjustment", ipc_api.verify_ipc_adjustment_finance(adj.name)["name"])
        self.assertTrue(bool(adj.finance_verified_snapshot_sha256))

        # Edit draft qty 95 -> 90 and retention delta -500 -> recalculates to -10 & invalidates Finance stamp!
        frappe.set_user(qs_user)
        adj.reload()
        adj.affected_boq_items[0].adjusted_qty = 90
        adj.initial_retention_delta = "-500"
        adj.save()
        self.assertEqual(Decimal(str(adj.affected_boq_items[0].delta_qty)), Decimal("-10"))
        self.assertFalse(adj.finance_verified_by)
        self.assertFalse(adj.finance_verified_snapshot_sha256)

        frappe.set_user(cm_user)
        frappe.db.savepoint("sp_adj_stale_fin")
        with self.assertRaises(frappe.ValidationError):
            ipc_api.approve_ipc_adjustment(adj.name)
        frappe.db.rollback(save_point="sp_adj_stale_fin")

        frappe.set_user(fin_user)
        ipc_api.verify_ipc_adjustment_finance(adj.name)
        frappe.set_user(cm_user)
        ipc_api.approve_ipc_adjustment(adj.name)

        # BOQ updated immediately (120 -> 110); IPC-003 picks up late correction once & matches policies
        init_ret.reload()
        adv_pol.reload()
        self.assertEqual(
            Decimal(str(frappe.db.get_value("BOQ Item", items[0].name, "quantity_certified"))), Decimal("110")
        )
        p3_dt = add_days(nowdate(), -2)
        self._record_pm(hdr, site_eng=se_user, qs_eng=qs_user, cutoff_date=p3_dt, item=items[0], qty=15)
        frappe.set_user(qs_user)
        ipc3 = prepare_ipc_calculation(hdr.name, add_days(p2_dt, 1), p3_dt, cutoff_date=p3_dt)
        self.assertEqual(Decimal(str(ipc3.items[0].prior_certified_cum_qty)), Decimal("110"))
        sum3 = {r.component_type: r for r in ipc3.financial_summary}
        self.assertEqual(
            Decimal(str(sum3["Initial Retention"].cumulative_previous_amount)),
            Decimal(str(init_ret.cumulative_balance)),
        )

    def test_two_corrections_to_same_item_use_effective_baseline_and_require_fresh_finance_verification(
        self,
    ):
        users = self._setup_roles()
        qs_user, se_user, fin_user, cm_user = (
            users["qs_user"],
            users["se_user"],
            users["fin_user"],
            users["cm_user"],
        )

        frappe.set_user("Administrator")
        hdr, items = self._make_locked_boq("S2C Stacked BOQ", [{"title": "Concrete", "qty": 200, "rate": 10}])
        self._setup_profile(
            hdr,
            drafter=qs_user,
            activator=cm_user,
            contract_reference=f"CTR-2C-STK-{frappe.generate_hash(length=4)}",
            vat_rate_pct="0",
        )

        open_dt = add_days(nowdate(), -30)
        frappe.set_user(qs_user)
        ipc0 = create_opening_baseline_ipc(hdr.name, open_dt)
        frappe.set_user(fin_user)
        verify_opening_baseline_finance(ipc0.name)
        frappe.set_user(cm_user)
        lock_opening_baseline_ipc(ipc0.name)

        p1_dt = add_days(nowdate(), -20)
        self._record_pm(hdr, site_eng=se_user, qs_eng=qs_user, cutoff_date=p1_dt, item=items[0], qty=100)
        frappe.set_user(qs_user)
        ipc1 = prepare_ipc_calculation(hdr.name, add_days(open_dt, 1), p1_dt, cutoff_date=p1_dt)
        submit_ipc_for_certification(ipc1.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user(qs_user)
        pdf1 = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc1.name)
        record_consultant_certification(
            ipc1.name,
            owner_ipc_reference="OWN-2C-STK1",
            owner_ipc_document=pdf1.file_url,
            consultant_certified_date=p1_dt,
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user(cm_user)
        ipc1 = approve_ipc_commercial(ipc1.name)
        self.assertEqual(Decimal(str(ipc1.cumulative_net_certified_work)), Decimal("1000"))

        # Draft both adjustments concurrently before either is approved, then Finance-verify both
        frappe.set_user(qs_user)
        adj1 = frappe.get_doc(
            {
                "doctype": "IPC Adjustment",
                "source_certificate_type": "IPC Calculation",
                "original_ipc_calculation": ipc1.name,
                "adjustment_type": "Item Qty/Value Correction",
                "financial_effect": "Carry Into Next IPC",
                "reason": "Correction 1: 100 -> 90",
                "affected_boq_items": [
                    {
                        "boq_item": items[0].name,
                        "adjusted_qty": 90,
                        "negative_classification": "Quantity Movement",
                        "item_reason": "First deduction",
                    }
                ],
            }
        ).insert()
        adj2 = frappe.get_doc(
            {
                "doctype": "IPC Adjustment",
                "source_certificate_type": "IPC Calculation",
                "original_ipc_calculation": ipc1.name,
                "adjustment_type": "Item Qty/Value Correction",
                "financial_effect": "Carry Into Next IPC",
                "reason": "Correction 2: 90 -> 80",
                "affected_boq_items": [
                    {
                        "boq_item": items[0].name,
                        "adjusted_qty": 80,
                        "negative_classification": "Quantity Movement",
                        "item_reason": "Second deduction",
                    }
                ],
            }
        ).insert()
        p_a1 = self._make_private_pdf(attached_doctype="IPC Adjustment", attached_name=adj1.name)
        adj1.supporting_evidence = p_a1.file_url
        adj1.save()
        p_a2 = self._make_private_pdf(attached_doctype="IPC Adjustment", attached_name=adj2.name)
        adj2.supporting_evidence = p_a2.file_url
        adj2.save()

        frappe.set_user(fin_user)
        ipc_api.verify_ipc_adjustment_finance(adj1.name)
        fin2_before = ipc_api.verify_ipc_adjustment_finance(adj2.name)
        old_fin2_hash = fin2_before["finance_verified_snapshot_sha256"]

        # Approving adj1 shifts the effective baseline from 100 to 90 -> adj2's old stamp must fail
        frappe.set_user(cm_user)
        ipc_api.approve_ipc_adjustment(adj1.name)
        frappe.db.savepoint("sp_adj2_stale_baseline_fin")
        with self.assertRaises(frappe.ValidationError):
            ipc_api.approve_ipc_adjustment(adj2.name)
        frappe.db.rollback(save_point="sp_adj2_stale_baseline_fin")

        # Fresh Finance verification updates adj2 to 90 -> 80 (delta -10, variance -100) and new hash
        frappe.set_user(fin_user)
        fin2_after = ipc_api.verify_ipc_adjustment_finance(adj2.name)
        self.assertNotEqual(fin2_after["finance_verified_snapshot_sha256"], old_fin2_hash)
        self.assertEqual(
            Decimal(str(fin2_after["affected_boq_items"][0]["prior_approved_qty"])), Decimal("90")
        )
        self.assertEqual(Decimal(str(fin2_after["affected_boq_items"][0]["adjusted_qty"])), Decimal("80"))
        self.assertEqual(Decimal(str(fin2_after["affected_boq_items"][0]["delta_qty"])), Decimal("-10"))
        self.assertEqual(
            Decimal(str(fin2_after["affected_boq_items"][0]["prior_approved_value"])), Decimal("900")
        )
        self.assertEqual(Decimal(str(fin2_after["affected_boq_items"][0]["adjusted_value"])), Decimal("800"))
        self.assertEqual(Decimal(str(fin2_after["affected_boq_items"][0]["variance_value"])), Decimal("-100"))

        frappe.set_user(cm_user)
        ipc_api.approve_ipc_adjustment(adj2.name)
        self.assertEqual(
            Decimal(str(frappe.db.get_value("BOQ Item", items[0].name, "quantity_certified"))), Decimal("80")
        )

        p2_dt = add_days(nowdate(), -5)
        frappe.set_user(qs_user)
        ipc2 = prepare_ipc_calculation(hdr.name, add_days(p1_dt, 1), p2_dt, cutoff_date=p2_dt)
        self.assertEqual(Decimal(str(ipc2.items[0].prior_certified_cum_qty)), Decimal("80"))
        self.assertEqual(Decimal(str(ipc2.items[0].prior_approved_cum_value)), Decimal("800"))
        self.assertEqual(Decimal(str(ipc2.prior_cumulative_net_certified_work)), Decimal("800"))

    def test_manual_vs_calculated_cash_due_preserved_across_retention_baseline_shift(self):
        users = self._setup_roles()
        qs_user, se_user, fin_user, cm_user = (
            users["qs_user"],
            users["se_user"],
            users["fin_user"],
            users["cm_user"],
        )

        frappe.set_user("Administrator")
        hdr, items = self._make_locked_boq(
            "S2C Cash Due BOQ", [{"title": "Concrete", "qty": 200, "rate": 10}]
        )
        self._setup_profile(
            hdr,
            drafter=qs_user,
            activator=cm_user,
            contract_reference=f"CTR-2C-CASH-{frappe.generate_hash(length=4)}",
            vat_rate_pct="0",
        )

        open_dt = add_days(nowdate(), -30)
        frappe.set_user(qs_user)
        ipc0 = create_opening_baseline_ipc(hdr.name, open_dt)
        frappe.set_user(fin_user)
        verify_opening_baseline_finance(ipc0.name)
        frappe.set_user(cm_user)
        lock_opening_baseline_ipc(ipc0.name)

        p1_dt = add_days(nowdate(), -20)
        self._record_pm(hdr, site_eng=se_user, qs_eng=qs_user, cutoff_date=p1_dt, item=items[0], qty=100)
        frappe.set_user(qs_user)
        ipc1 = prepare_ipc_calculation(hdr.name, add_days(open_dt, 1), p1_dt, cutoff_date=p1_dt)
        submit_ipc_for_certification(ipc1.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user(qs_user)
        pdf1 = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc1.name)
        record_consultant_certification(
            ipc1.name,
            owner_ipc_reference="OWN-2C-CASH1",
            owner_ipc_document=pdf1.file_url,
            consultant_certified_date=p1_dt,
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user(cm_user)
        ipc1 = approve_ipc_commercial(ipc1.name)
        self.assertEqual(Decimal(str(ipc1.approved_net_payable)), Decimal("1000"))

        # Create two drafts starting at EGP 800 (matching formula 1000 - 200): one manual, one calculated
        frappe.set_user(qs_user)
        manual_adj = ipc_api.create_ipc_adjustment(
            source_certificate_type="IPC Calculation",
            target_certificate_name=ipc1.name,
            adjustment_type="Item Qty/Value Correction",
            financial_effect="Carry Into Next IPC",
            reason="Manual cash due EGP 800",
            adjusted_net_payable="800",
            affected_boq_items=[
                {
                    "boq_item": items[0].name,
                    "adjusted_qty": 80,
                    "negative_classification": "Quantity Movement",
                    "item_reason": "Manual cash cap",
                }
            ],
        )
        calc_adj = ipc_api.create_ipc_adjustment(
            source_certificate_type="IPC Calculation",
            target_certificate_name=ipc1.name,
            adjustment_type="Item Qty/Value Correction",
            financial_effect="Carry Into Next IPC",
            reason="Calculated cash due EGP 800",
            affected_boq_items=[
                {
                    "boq_item": items[0].name,
                    "adjusted_qty": 80,
                    "negative_classification": "Quantity Movement",
                    "item_reason": "Calculated reduction",
                }
            ],
        )
        self.assertEqual(manual_adj["adjusted_net_payable_is_manual"], 1)
        self.assertEqual(calc_adj["adjusted_net_payable_is_manual"], 0)

        for name_val in (manual_adj["name"], calc_adj["name"]):
            p = self._make_private_pdf(attached_doctype="IPC Adjustment", attached_name=name_val)
            d = frappe.get_doc("IPC Adjustment", name_val)
            d.supporting_evidence = p.file_url
            d.save()

        frappe.set_user(fin_user)
        ipc_api.verify_ipc_adjustment_finance(manual_adj["name"])
        ipc_api.verify_ipc_adjustment_finance(calc_adj["name"])

        # Approve separate EGP 50 retention correction -> prior_approved_net_payable shifts 1000 -> 950
        frappe.set_user(qs_user)
        ret_adj = ipc_api.create_ipc_adjustment(
            source_certificate_type="IPC Calculation",
            target_certificate_name=ipc1.name,
            adjustment_type="Financial Deduction/Retention Adjustment",
            financial_effect="Carry Into Next IPC",
            reason="Separate EGP 50 retention correction",
            initial_retention_delta="50",
        )
        p_ret = self._make_private_pdf(attached_doctype="IPC Adjustment", attached_name=ret_adj["name"])
        d_ret = frappe.get_doc("IPC Adjustment", ret_adj["name"])
        d_ret.supporting_evidence = p_ret.file_url
        d_ret.save()
        frappe.set_user(fin_user)
        ipc_api.verify_ipc_adjustment_finance(ret_adj["name"])
        frappe.set_user(cm_user)
        ipc_api.approve_ipc_adjustment(ret_adj["name"])

        # Both drafts require fresh Finance review before approval
        for name_val, sp_name in ((manual_adj["name"], "sp_cash_man"), (calc_adj["name"], "sp_cash_calc")):
            frappe.db.savepoint(sp_name)
            with self.assertRaises(frappe.ValidationError):
                ipc_api.approve_ipc_adjustment(name_val)
            frappe.db.rollback(save_point=sp_name)

        frappe.set_user(fin_user)
        man_after = ipc_api.verify_ipc_adjustment_finance(manual_adj["name"])
        calc_after = ipc_api.verify_ipc_adjustment_finance(calc_adj["name"])
        self.assertEqual(Decimal(str(man_after["adjusted_net_payable"])), Decimal("800"))
        self.assertEqual(man_after["adjusted_net_payable_is_manual"], 1)
        self.assertEqual(Decimal(str(man_after["variance"])), Decimal("-150"))

        self.assertEqual(Decimal(str(calc_after["adjusted_net_payable"])), Decimal("750"))
        self.assertEqual(calc_after["adjusted_net_payable_is_manual"], 0)
        self.assertEqual(Decimal(str(calc_after["variance"])), Decimal("-200"))

        # First save with calculated due EGP 750: entering EGP 800 + Manual unchecked saves EGP 750; checked keeps EGP 800
        frappe.set_user(qs_user)
        first_unchecked = frappe.get_doc(
            {
                "doctype": "IPC Adjustment",
                "source_certificate_type": "IPC Calculation",
                "original_ipc_calculation": ipc1.name,
                "adjustment_type": "Item Qty/Value Correction",
                "financial_effect": "Carry Into Next IPC",
                "reason": "First save unchecked overrides stale 800 to 750",
                "adjusted_net_payable": "800",
                "adjusted_net_payable_is_manual": 0,
                "affected_boq_items": [
                    {
                        "boq_item": items[0].name,
                        "adjusted_qty": 80,
                        "negative_classification": "Quantity Movement",
                        "item_reason": "Calculated save",
                    }
                ],
            }
        ).insert()
        self.assertEqual(Decimal(str(first_unchecked.adjusted_net_payable)), Decimal("750"))
        self.assertEqual(first_unchecked.adjusted_net_payable_is_manual, 0)
        self.assertEqual(Decimal(str(first_unchecked.variance)), Decimal("-200"))

        first_checked = frappe.get_doc(
            {
                "doctype": "IPC Adjustment",
                "source_certificate_type": "IPC Calculation",
                "original_ipc_calculation": ipc1.name,
                "adjustment_type": "Item Qty/Value Correction",
                "financial_effect": "Carry Into Next IPC",
                "reason": "First save checked keeps explicit 800",
                "adjusted_net_payable": "800",
                "adjusted_net_payable_is_manual": 1,
                "affected_boq_items": [
                    {
                        "boq_item": items[0].name,
                        "adjusted_qty": 80,
                        "negative_classification": "Quantity Movement",
                        "item_reason": "Manual save",
                    }
                ],
            }
        ).insert()
        self.assertEqual(Decimal(str(first_checked.adjusted_net_payable)), Decimal("800"))
        self.assertEqual(first_checked.adjusted_net_payable_is_manual, 1)
        self.assertEqual(Decimal(str(first_checked.variance)), Decimal("-150"))
