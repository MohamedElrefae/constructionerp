"""Live-ready MariaDB & ERPNext integration tests for Phase 2 Slice 2D.

Authored during offline Slice 2D implementation; DO NOT execute against
``v16.localhost`` until Slice 2D migration and live acceptance are explicitly
authorized by the Owner.
"""

from __future__ import annotations

import io
from decimal import Decimal

import frappe
from frappe.desk import query_report
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from construction.api import ipc_api
from construction.services.execution_mapping import set_item_planned_execution_node
from construction.services.execution_tree import create_node as create_execution_node
from construction.services.ipc_print import build_ipc_print_context
from construction.services.ipc_service import (
    _verify_approved_snapshot_hash,
    activate_commercial_profile,
    approve_contract_certificate_commercial,
    create_contract_opening_certificate,
    lock_contract_opening_certificate,
    prepare_contract_certificate,
    record_contract_consultant_certification,
    record_finance_vat_review,
    submit_contract_certificate,
    verify_contract_certificate_finance,
    verify_ipc_finance,
)
from construction.services.progress_measurement import (
    accept_progress_measurement,
    submit_progress_measurement,
)
from construction.services.quantity_revisions import create_lock_baseline
from construction.tests.test_boq_helpers import FIXTURE_PROJECT_NAME, get_or_create_test_project


class _IPCSlice2DHelpers(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        self.project = get_or_create_test_project(FIXTURE_PROJECT_NAME)
        self.company = frappe.db.get_value("Project", self.project, "company")
        frappe.db.delete("User Scope Context", {"user": "Administrator"})
        frappe.local._boq_perm_scope_dims = {}
        frappe.local.request_cache.clear()
        self._created_files = []
        self._orig_settings_flags = {
            field: frappe.db.get_single_value("Construction Settings", field)
            for field in (
                "enable_progress_measurement_ledger",
                "enable_stage_plan_revisions",
                "enable_ipc_certification",
                "enable_scope_context",
            )
        }
        self._orig_accounts_multi_currency = frappe.db.get_single_value(
            "Accounts Settings", "allow_multi_currency_invoices_against_single_party_account"
        )
        frappe.db.set_single_value("Construction Settings", "enable_progress_measurement_ledger", 1)
        frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", 1)
        frappe.db.set_single_value("Construction Settings", "enable_ipc_certification", 1)

    def tearDown(self):
        frappe.set_user("Administrator")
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
        if (
            hasattr(self, "_orig_accounts_multi_currency")
            and frappe.db.get_single_value(
                "Accounts Settings", "allow_multi_currency_invoices_against_single_party_account"
            )
            != self._orig_accounts_multi_currency
        ):
            frappe.db.set_single_value(
                "Accounts Settings",
                "allow_multi_currency_invoices_against_single_party_account",
                self._orig_accounts_multi_currency,
            )
            frappe.db.commit()
        frappe.local._boq_perm_scope_dims = {}
        frappe.local.request_cache.clear()

    def _make_customer(self):
        cust_name = "_Test IPC 2D Customer"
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
        item_code = "_Test IPC 2D Summary Item"
        if not frappe.db.exists("Item", item_code):
            item_group = frappe.db.get_value("Item Group", {"is_group": 0}, "name") or "All Item Groups"
            uom = frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos"
            frappe.get_doc(
                {
                    "doctype": "Item",
                    "item_code": item_code,
                    "item_name": "IPC 2D Summary Contracting Work",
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
        writer.add_metadata({"/Title": f"IPC2D-{frappe.generate_hash(length=8)}"})
        buf = io.BytesIO()
        writer.write(buf)
        fdoc = frappe.get_doc(
            {
                "doctype": "File",
                "file_name": f"ipc2d_{frappe.generate_hash(length=6)}.pdf",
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
        stages_by_item = {}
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
            item.factor = spec.get("factor", 1)
            if spec.get("stages"):
                item.has_stages = 1
            item.save(ignore_permissions=True)
            if spec.get("planned_execution_node"):
                item.reload()
                set_item_planned_execution_node(
                    item.name,
                    execution_node=spec["planned_execution_node"],
                    reason="Slice 2D test mapping",
                    expected_modified=str(item.modified),
                )
                item.reload()
            st_list = []
            for st_spec in spec.get("stages") or ():
                st = frappe.get_doc(
                    {
                        "doctype": "BOQ Item Stage",
                        "boq_item": item.name,
                        "stage_code": st_spec[0],
                        "stage_name": st_spec[1],
                        "planned_qty": st_spec[2],
                        "execution_node": st_spec[3] if len(st_spec) > 3 else None,
                    }
                ).insert(ignore_permissions=True)
                st_list.append(st)
            items.append(item)
            stages_by_item[item.name] = st_list

        for status in ("Pricing", "Frozen", "Locked"):
            header.reload()
            header.status = status
            header.save(ignore_permissions=True)
        create_lock_baseline(header.name)
        header.reload()
        for it in items:
            it.reload()
        return header, items, stages_by_item

    def _setup_contract_profile(
        self,
        header,
        *,
        drafter: str,
        activator: str,
        contract_reference: str,
        with_policies: bool = True,
        deduction_mode: str = "none",
        customer: str | None = None,
    ):
        customer = customer or self._make_customer()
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
                "contract_type": "Private Fixed BOQ",
                "deduction_mode": deduction_mode,
                "prices_include_vat": 0,
                "vat_rate_pct": "5",
                "vat_withholding_applies": 1,
                "vat_regime": "Historical 5% Schedule Tax",
                "vat_withholding_regime": "Full Employer Withholding (100%)",
                "negative_ipc_invoicing_enabled": 0,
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
        profile.quantity_tolerance_policy = tol.name

        adv_pol = init_ret = final_ret = None
        if with_policies:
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
                    "percentage": "0",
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
            profile.initial_retention_policy_reference = init_ret.name
            profile.final_retention_policy_reference = final_ret.name
            profile.advance_recovery_policy_reference = adv_pol.name

        profile.save(ignore_permissions=True)
        frappe.set_user(activator)
        activate_commercial_profile(profile.name, finance_review=True)
        profile.reload()
        return profile, adv_pol, init_ret, final_ret

    def _record_pm_lines(
        self,
        header,
        *,
        site_eng: str,
        qs_eng: str,
        cutoff_date: str,
        lines: list[dict],
        measurement_type: str = "Regular Period",
    ):
        frappe.set_user(site_eng)
        pm = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": header.name,
                "measurement_type": measurement_type,
                "measurement_date": cutoff_date,
                "period_cutoff_date": cutoff_date,
                "lines": lines,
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
        return {
            "qs_user": self._make_user(
                "s2d_qs",
                ["QS Engineer", "Project Manager"],
                project_scope=self.project,
                project_perm_doctypes=roles_all,
            ),
            "se_user": self._make_user(
                "s2d_se",
                ["Site Engineer"],
                project_scope=self.project,
                project_perm_doctypes=("BOQ Header", "BOQ Item", "BOQ Item Stage", "Progress Measurement"),
            ),
            "fin_user": self._make_user(
                "s2d_fin",
                ["Accountant", "Accounts Manager", "Accounts User"],
                project_scope=self.project,
                project_perm_doctypes=roles_all,
            ),
            "cm_user": self._make_user(
                "s2d_cm",
                ["Contracts Manager", "Construction Owner"],
                project_scope=self.project,
                project_perm_doctypes=roles_all,
            ),
        }

    def _build_contract_sales_invoice(self, *, cert_doc, net_amount: str, vat_amount: str):
        item_code = self._make_service_item()
        income_acc, tax_acc = self._get_income_and_tax_accounts()
        summary = {"source_certificate_type": cert_doc.doctype}
        if cert_doc.doctype == "IPC Contract Certificate":
            summary["ipc_contract_certificate"] = cert_doc.name
        elif cert_doc.doctype == "IPC Calculation":
            summary["ipc_calculation"] = cert_doc.name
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
                "ipc_summary": [summary],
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


class TestIPCSlice2D(_IPCSlice2DHelpers):
    def _seed_live_walkthrough(self):
        users = self._setup_roles()
        qs_user = users["qs_user"]
        se_user = users["se_user"]
        fin_user = users["fin_user"]
        cm_user = users["cm_user"]

        frappe.set_user("Administrator")
        root = create_execution_node(self.project, f"S2D-ROOT-{frappe.generate_hash(length=4)}", 1)
        node_sa = create_execution_node(
            self.project,
            f"S2D-NSA-{frappe.generate_hash(length=4)}",
            0,
            root["name"],
            expected_parent_modified=str(
                frappe.db.get_value("Execution Breakdown Node", root["name"], "modified")
            ),
        )
        node_ta = create_execution_node(
            self.project,
            f"S2D-NTA-{frappe.generate_hash(length=4)}",
            0,
            root["name"],
            expected_parent_modified=str(
                frappe.db.get_value("Execution Breakdown Node", root["name"], "modified")
            ),
        )

        hdr_sa, items_sa, stages_sa = self._make_locked_boq(
            "S2D New Mansoura SA",
            items_spec=[
                {
                    "title": "Slab Concrete",
                    "qty": 300,
                    "rate": 1000,
                    "planned_execution_node": node_sa["name"],
                    "stages": [
                        ("GF", "Ground Floor", 100, node_sa["name"]),
                        ("1F", "1st Floor", 100, node_sa["name"]),
                        ("RF", "Roof", 100, node_sa["name"]),
                    ],
                },
                {
                    "title": "Excavation",
                    "qty": 200,
                    "rate": 50,
                    "planned_execution_node": node_sa["name"],
                },
                {
                    "title": "Switch",
                    "qty": 20,
                    "rate": 200,
                    "planned_execution_node": node_sa["name"],
                },
            ],
        )
        hdr_ta, items_ta, stages_ta = self._make_locked_boq(
            "S2D New Mansoura TA",
            items_spec=[
                {
                    "title": "Foundation Concrete",
                    "qty": 50,
                    "rate": 800,
                    "planned_execution_node": node_ta["name"],
                    "stages": [
                        ("FT", "Footing", 25, node_ta["name"]),
                        ("COL", "Column", 25, node_ta["name"]),
                    ],
                },
                {
                    "title": "Pipe",
                    "qty": 50,
                    "rate": 30,
                    "planned_execution_node": node_ta["name"],
                },
            ],
        )

        contract_ref = f"NM-2D-{frappe.generate_hash(length=4)}"
        prof_sa, adv_pol, init_ret, _final_ret = self._setup_contract_profile(
            hdr_sa, drafter=qs_user, activator=cm_user, contract_reference=contract_ref, with_policies=True
        )
        prof_ta, _, _, _ = self._setup_contract_profile(
            hdr_ta, drafter=qs_user, activator=cm_user, contract_reference=contract_ref, with_policies=False
        )

        d0 = add_days(nowdate(), -30)
        d1 = add_days(nowdate(), -15)
        d2 = add_days(nowdate(), -5)

        frappe.set_user(qs_user)
        ipcc0 = create_contract_opening_certificate(
            [hdr_sa.name, hdr_ta.name],
            d0,
            lead_boq_header=hdr_sa.name,
            contract_reference=contract_ref,
        )
        self._make_private_pdf(attached_doctype="IPC Contract Certificate", attached_name=ipcc0.name)
        frappe.set_user(fin_user)
        verify_contract_certificate_finance(ipcc0.name)
        frappe.set_user(cm_user)
        lock_contract_opening_certificate(ipcc0.name)

        # Period 1 measurements -> SA=72,000, TA=13,500 => 85,500.00
        slab, exc, sw = items_sa
        fnd, pipe = items_ta
        slab_st = stages_sa[slab.name]
        fnd_st = stages_ta[fnd.name]

        self._record_pm_lines(
            hdr_sa,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=d1,
            lines=[
                {
                    "boq_item": slab.name,
                    "boq_item_stage": slab_st[0].name,
                    "entry_mode": "Incremental",
                    "entered_value": 60,
                    "location_ref": "V1-V6",
                    "percent_retention": "0",
                },
                {
                    "boq_item": exc.name,
                    "entry_mode": "Incremental",
                    "entered_value": 160,
                    "location_ref": "V1-V8",
                    "percent_retention": "0",
                },
                {
                    "boq_item": sw.name,
                    "entry_mode": "Incremental",
                    "entered_value": 20,
                    "location_ref": "V1-V10",
                    "percent_retention": "0",
                },
            ],
        )
        self._record_pm_lines(
            hdr_ta,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=d1,
            lines=[
                {
                    "boq_item": fnd.name,
                    "boq_item_stage": fnd_st[0].name,
                    "entry_mode": "Incremental",
                    "entered_value": 15,
                    "location_ref": "V1-V3",
                    "percent_retention": "0",
                },
                {
                    "boq_item": pipe.name,
                    "entry_mode": "Incremental",
                    "entered_value": 50,
                    "location_ref": "V1-V5",
                    "percent_retention": "0",
                },
            ],
        )

        frappe.set_user(qs_user)
        ipcc1 = prepare_contract_certificate(
            [hdr_sa.name, hdr_ta.name],
            add_days(d0, 1),
            d1,
            cutoff_date=d1,
            lead_boq_header=hdr_sa.name,
            contract_reference=contract_ref,
        )
        pdf1 = self._make_private_pdf(attached_doctype="IPC Contract Certificate", attached_name=ipcc1.name)
        submit_contract_certificate(ipcc1.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", ipcc1.name)
        frappe.set_user(qs_user)
        record_contract_consultant_certification(
            ipcc1.name,
            owner_ipc_reference="OWN-2D-13",
            owner_ipc_document=pdf1.file_url,
            consultant_certified_date=d1,
            summary_overrides=[
                {
                    "component_type": "VAT Added",
                    "owner_certified_amount": "4275.00",
                    "approved_amount": "4275.00",
                },
                {
                    "component_type": "VAT Withheld",
                    "owner_certified_amount": "4275.00",
                    "approved_amount": "4275.00",
                },
                {
                    "component_type": "Initial Retention",
                    "owner_certified_amount": "4275.00",
                    "approved_amount": "4275.00",
                },
                {
                    "component_type": "Advance Recovery",
                    "owner_certified_amount": "12825.00",
                    "approved_amount": "12825.00",
                },
            ],
            net_override_reason_code="Other",
            net_override_reason="Certificate 13 contractual deductions",
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", ipcc1.name)
        frappe.set_user(cm_user)
        approve_contract_certificate_commercial(ipcc1.name)
        ipcc1.reload()

        # Submit SI-1 (89,775.00)
        frappe.set_user(fin_user)
        si1 = self._build_contract_sales_invoice(cert_doc=ipcc1, net_amount="85500.00", vat_amount="4275.00")
        si1.insert()
        si1.submit()
        ipcc1.reload()

        # Switch profile deduction_mode -> weighted for IPC-002
        frappe.set_user("Administrator")
        for prof in (prof_sa, prof_ta):
            prof.reload()
            prof.deduction_mode = "weighted"
            prof.save(ignore_permissions=True)

        # Period 2 measurements
        pm_sa_2 = self._record_pm_lines(
            hdr_sa,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=d2,
            lines=[
                {
                    "boq_item": slab.name,
                    "boq_item_stage": slab_st[1].name,
                    "entry_mode": "Incremental",
                    "entered_value": 40,
                    "location_ref": "V1-V4",
                    "percent_retention": "10",
                },
                {
                    "boq_item": exc.name,
                    "entry_mode": "Incremental",
                    "entered_value": 40,
                    "location_ref": "V9-V10",
                    "percent_retention": "0",
                },
            ],
        )
        self._record_pm_lines(
            hdr_ta,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=d2,
            lines=[
                {
                    "boq_item": fnd.name,
                    "boq_item_stage": fnd_st[0].name,
                    "entry_mode": "Incremental",
                    "entered_value": 10,
                    "location_ref": "V4-V5",
                    "percent_retention": "0",
                },
                {
                    "boq_item": fnd.name,
                    "boq_item_stage": fnd_st[1].name,
                    "entry_mode": "Incremental",
                    "entered_value": 15,
                    "location_ref": "V1-V3",
                    "percent_retention": "5",
                },
            ],
        )

        frappe.set_user(qs_user)
        ipcc2 = prepare_contract_certificate(
            [hdr_sa.name, hdr_ta.name],
            add_days(d1, 1),
            d2,
            cutoff_date=d2,
            committee_caps_by_header={hdr_ta.name: {fnd.name: "25"}},
            lead_boq_header=hdr_sa.name,
            contract_reference=contract_ref,
        )
        pdf2 = self._make_private_pdf(attached_doctype="IPC Contract Certificate", attached_name=ipcc2.name)
        submit_contract_certificate(ipcc2.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", ipcc2.name)
        frappe.set_user(qs_user)
        record_contract_consultant_certification(
            ipcc2.name,
            owner_ipc_reference="OWN-2D-14",
            owner_ipc_document=pdf2.file_url,
            consultant_certified_date=d2,
            summary_overrides=[
                {
                    "component_type": "VAT Added",
                    "owner_certified_amount": "2281.25",
                    "approved_amount": "2281.25",
                },
                {
                    "component_type": "VAT Withheld",
                    "owner_certified_amount": "2281.25",
                    "approved_amount": "2281.25",
                },
                {
                    "component_type": "Initial Retention",
                    "owner_certified_amount": "2281.25",
                    "approved_amount": "2281.25",
                },
                {
                    "component_type": "Advance Recovery",
                    "owner_certified_amount": "6843.75",
                    "approved_amount": "6843.75",
                },
            ],
            net_override_reason_code="Other",
            net_override_reason="Certificate 14 contractual deductions",
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", ipcc2.name)
        frappe.set_user(cm_user)
        approve_contract_certificate_commercial(ipcc2.name)
        ipcc2.reload()

        frappe.set_user(fin_user)
        si2 = self._build_contract_sales_invoice(cert_doc=ipcc2, net_amount="45625.00", vat_amount="2281.25")
        si2.insert()
        si2.submit()
        ipcc2.reload()

        return {
            "users": users,
            "hdr_sa": hdr_sa,
            "hdr_ta": hdr_ta,
            "items_sa": items_sa,
            "items_ta": items_ta,
            "stages_sa": stages_sa,
            "node_sa": node_sa,
            "node_ta": node_ta,
            "adv_pol": adv_pol,
            "init_ret": init_ret,
            "pm_sa_2": pm_sa_2,
            "ipcc0": ipcc0,
            "ipcc1": ipcc1,
            "ipcc2": ipcc2,
            "si1": si1,
            "si2": si2,
        }

    def test_walkthrough_two_certificate_replay_with_real_sales_invoice_payment_entry_and_register(self):
        ctx = self._seed_live_walkthrough()
        ipcc1, ipcc2, si1, si2 = ctx["ipcc1"], ctx["ipcc2"], ctx["si1"], ctx["si2"]
        hdr_sa, hdr_ta = ctx["hdr_sa"], ctx["hdr_ta"]

        # Exact walkthrough numbers on DB docs
        self.assertEqual(Decimal(str(ipcc1.cumulative_net_certified_work)), Decimal("85500.00"))
        self.assertEqual(Decimal(str(ipcc1.approved_net_payable)), Decimal("68400.00"))
        self.assertEqual(Decimal(str(ipcc2.cumulative_net_certified_work)), Decimal("131125.00"))
        self.assertEqual(Decimal(str(ipcc2.approved_net_payable)), Decimal("36500.00"))

        # Post real ERPNext Payment Entry (40,000.00 partial payment against SI-1) updating live AR outstanding_amount
        from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

        frappe.set_user("Administrator")
        pe = get_payment_entry("Sales Invoice", si1.name)
        pe.paid_amount = 40000.0
        pe.received_amount = 40000.0
        if pe.references:
            pe.references[0].allocated_amount = 40000.0
        pe.insert(ignore_permissions=True)
        pe.submit()
        si1.reload()
        self.assertEqual(Decimal(str(si1.outstanding_amount)), Decimal("49775.00"))

        # Run real Frappe Script Report query_report.run AND whitelisted ipc_api.get_ipc_register_report
        frappe.set_user(ctx["users"]["cm_user"])
        cm_res = query_report.run(
            "IPC Register and Contract Financial Status",
            filters={"company": self.company, "boq_header": hdr_ta.name},
        )
        cm_by_name = {r["certificate_name"]: r for r in (cm_res.get("result") or [])}
        self.assertIn(ipcc1.name, cm_by_name)
        self.assertIn(ipcc2.name, cm_by_name)

        cm_r1, cm_r2 = cm_by_name[ipcc1.name], cm_by_name[ipcc2.name]
        self.assertEqual(Decimal(str(cm_r1["original_contract_value"])), Decimal("355500.00"))
        self.assertEqual(Decimal(str(cm_r2["remaining_advance_balance"])), Decimal("331.25"))
        self.assertEqual(Decimal(str(cm_r2["cumulative_initial_retention_held"])), Decimal("6556.25"))
        self.assertEqual(cm_r1["ar_reconciliation_code"], "restricted")
        self.assertEqual(cm_r1["ar_reconciliation_status"], "Permission Required")
        self.assertIsNone(cm_r1["paid_amount"])
        self.assertIsNone(cm_r1["outstanding_amount"])
        self.assertIsNone(cm_r1["invoice_grand_total"])
        self.assertEqual(cm_r1["has_reconciliation_mismatch"], 0)

        frappe.set_user(ctx["users"]["fin_user"])
        res = query_report.run(
            "IPC Register and Contract Financial Status",
            filters={"company": self.company, "boq_header": hdr_ta.name},
        )
        rows = res.get("result") or []
        by_name = {r["certificate_name"]: r for r in rows}
        self.assertIn(ipcc1.name, by_name)
        self.assertIn(ipcc2.name, by_name)

        r1, r2 = by_name[ipcc1.name], by_name[ipcc2.name]
        self.assertEqual(Decimal(str(r1["original_contract_value"])), Decimal("355500.00"))
        self.assertEqual(Decimal(str(r1["paid_amount"])), Decimal("40000.00"))
        self.assertEqual(Decimal(str(r1["outstanding_amount"])), Decimal("49775.00"))
        self.assertEqual(r1["has_reconciliation_mismatch"], 0)
        self.assertEqual(Decimal(str(r2["outstanding_amount"])), Decimal("47906.25"))
        self.assertEqual(Decimal(str(r2["remaining_advance_balance"])), Decimal("331.25"))
        self.assertEqual(Decimal(str(r2["cumulative_initial_retention_held"])), Decimal("6556.25"))
        self.assertEqual(r2["has_reconciliation_mismatch"], 0)

        api_payload = ipc_api.get_ipc_register_report(
            filters={"company": self.company, "boq_header": hdr_sa.name}
        )
        self.assertEqual(api_payload["mismatch_count"], 0)

    def test_draft_submit_cancel_kpi_and_foreign_currency_ar_reconciliation_live(self):
        """Verify Draft=0/Submitted=100/Cancelled=0 Total Invoiced Gross and multi-currency AR tie-out."""
        users = self._setup_roles()
        qs_user, se_user, fin_user, cm_user = (
            users["qs_user"],
            users["se_user"],
            users["fin_user"],
            users["cm_user"],
        )
        frappe.set_user("Administrator")
        frappe.db.set_single_value(
            "Accounts Settings", "allow_multi_currency_invoices_against_single_party_account", 1
        )
        company_currency = frappe.db.get_value("Company", self.company, "default_currency") or "EGP"
        foreign_currency = "USD" if company_currency != "USD" else "EUR"

        hdr, items, _ = self._make_locked_boq(
            "S2D Foreign Currency AR BOQ", [{"title": "Package", "qty": 10, "rate": 10}]
        )
        prof, _adv, _init, _fin = self._setup_contract_profile(
            hdr,
            drafter=qs_user,
            activator=cm_user,
            contract_reference=f"FC-2D-{frappe.generate_hash(length=4)}",
            with_policies=False,
        )
        frappe.set_user("Administrator")
        prof.reload()
        prof.currency = foreign_currency
        prof.save(ignore_permissions=True)
        frappe.set_user(fin_user)
        record_finance_vat_review(
            prof.name,
            reference=f"FC-2D-VAT-{frappe.generate_hash(length=4)}",
            vat_regime="Exempt / Other",
            vat_rate_pct="0",
            vat_withholding_applies=0,
            vat_withholding_regime="None",
        )
        frappe.set_user("Administrator")

        d0 = add_days(nowdate(), -15)
        d1 = add_days(nowdate(), -5)
        from construction.services.ipc_service import (
            approve_ipc_commercial,
            create_opening_baseline_ipc,
            lock_opening_baseline_ipc,
            prepare_ipc_calculation,
            record_consultant_certification,
            submit_ipc_for_certification,
            verify_opening_baseline_finance,
        )

        frappe.set_user(qs_user)
        ipc0 = create_opening_baseline_ipc(hdr.name, d0)
        frappe.set_user(fin_user)
        verify_opening_baseline_finance(ipc0.name)
        frappe.set_user(cm_user)
        lock_opening_baseline_ipc(ipc0.name)

        self._record_pm_lines(
            hdr,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=d1,
            lines=[
                {
                    "boq_item": items[0].name,
                    "entry_mode": "Incremental",
                    "entered_value": 10,
                    "location_ref": "Zone-FC",
                    "percent_retention": "0",
                }
            ],
        )

        frappe.set_user(qs_user)
        ipc = prepare_ipc_calculation(hdr.name, add_days(d1, -5), d1, cutoff_date=d1)
        pdf = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc.name)
        submit_ipc_for_certification(ipc.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc.name)
        frappe.set_user(qs_user)
        record_consultant_certification(
            ipc.name,
            owner_ipc_reference="OWN-FC-1",
            owner_ipc_document=pdf.file_url,
            consultant_certified_date=d1,
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc.name)
        frappe.set_user(cm_user)
        approve_ipc_commercial(ipc.name)
        ipc.reload()

        # Build Draft foreign-currency Sales Invoice (100 foreign currency at rate 50 -> 5,000 company currency AR)
        frappe.set_user(fin_user)
        item_code = self._make_service_item()
        income_acc, tax_acc = self._get_income_and_tax_accounts()
        debit_to = frappe.db.get_value(
            "Company", self.company, "default_receivable_account"
        ) or frappe.db.get_value(
            "Account",
            {"company": self.company, "account_type": "Receivable", "is_group": 0},
            "name",
        )
        si = frappe.get_doc(
            {
                "doctype": "Sales Invoice",
                "company": self.company,
                "customer": ipc.customer,
                "project": ipc.project,
                "currency": foreign_currency,
                "conversion_rate": 50.0,
                "price_list_currency": foreign_currency,
                "plc_conversion_rate": 50.0,
                "ignore_pricing_rule": 1,
                "debit_to": debit_to,
                "posting_date": nowdate(),
                "due_date": add_days(nowdate(), 30),
                "disable_rounded_total": 1,
                "is_ipc_invoice": 1,
                "ipc_summary": [{"source_certificate_type": "IPC Calculation", "ipc_calculation": ipc.name}],
                "items": [
                    {
                        "item_code": item_code,
                        "qty": 1,
                        "rate": 100.0,
                        "income_account": income_acc,
                        "is_progress_billing": 0,
                    }
                ],
                "taxes": [
                    {
                        "charge_type": "Actual",
                        "account_head": tax_acc,
                        "description": "IPC Zero VAT",
                        "tax_amount": 0.0,
                    }
                ],
            }
        ).insert()

        # Draft visible on row, but Total Invoiced Gross == 0
        frappe.set_user(fin_user)
        draft_rep = query_report.run(
            "IPC Register and Contract Financial Status",
            filters={"company": self.company, "boq_header": hdr.name},
        )
        r_draft = next(r for r in draft_rep["result"] if r["certificate_name"] == ipc.name)
        self.assertEqual(r_draft["linked_sales_invoice"], si.name)
        self.assertEqual(Decimal(str(r_draft["invoice_grand_total"])), Decimal("100.00"))
        draft_cards = {c["label"]: c for c in draft_rep["report_summary"]}
        self.assertEqual(Decimal(str(draft_cards["Total Invoiced Gross"]["value"])), Decimal("0.00"))

        # Submit -> Total Invoiced Gross == 100 foreign_currency, AR == 5000 company_currency, paid == 0
        frappe.set_user(fin_user)
        si.submit()
        si.reload()
        sub_rep = query_report.run(
            "IPC Register and Contract Financial Status",
            filters={"company": self.company, "boq_header": hdr.name},
        )
        r_sub = next(r for r in sub_rep["result"] if r["certificate_name"] == ipc.name)
        self.assertEqual(r_sub["has_reconciliation_mismatch"], 0)
        self.assertEqual(r_sub["ar_currency"], company_currency)
        self.assertEqual(Decimal(str(r_sub["ar_invoice_total"])), Decimal("5000.00"))
        self.assertEqual(Decimal(str(r_sub["paid_amount"])), Decimal("0.00"))
        self.assertEqual(Decimal(str(r_sub["outstanding_amount"])), Decimal("5000.00"))
        sub_cards = {c["label"]: c for c in sub_rep["report_summary"]}
        self.assertEqual(Decimal(str(sub_cards["Total Invoiced Gross"]["value"])), Decimal("100.00"))
        self.assertEqual(sub_cards["Total Invoiced Gross"]["currency"], foreign_currency)
        self.assertEqual(Decimal(str(sub_cards["Total Open AR Outstanding"]["value"])), Decimal("5000.00"))
        self.assertEqual(sub_cards["Total Open AR Outstanding"]["currency"], company_currency)

        # User lacking Sales Invoice read sees commercial certificate but redacted invoice/AR totals (F-12)
        frappe.set_user(cm_user)
        cm_sub_rep = query_report.run(
            "IPC Register and Contract Financial Status",
            filters={"company": self.company, "boq_header": hdr.name},
        )
        r_cm = next(r for r in cm_sub_rep["result"] if r["certificate_name"] == ipc.name)
        self.assertEqual(r_cm["ar_reconciliation_code"], "restricted")
        self.assertIsNone(r_cm["ar_invoice_total"])
        self.assertIsNone(r_cm["outstanding_amount"])

        # Partial settlement (2,000.00 in company currency -> 3,000.00 AR outstanding)
        from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

        frappe.set_user("Administrator")
        pe = get_payment_entry("Sales Invoice", si.name, party_amount=2000.0)
        pe.paid_amount = 2000.0
        pe.received_amount = 2000.0
        if pe.references:
            pe.references[0].allocated_amount = 2000.0
        pe.insert(ignore_permissions=True)
        pe.submit()
        si.reload()
        self.assertEqual(Decimal(str(si.outstanding_amount)), Decimal("3000.00"))

        frappe.set_user(fin_user)
        part_rep = query_report.run(
            "IPC Register and Contract Financial Status",
            filters={"company": self.company, "boq_header": hdr.name},
        )
        r_part = next(r for r in part_rep["result"] if r["certificate_name"] == ipc.name)
        self.assertEqual(r_part["ar_currency"], company_currency)
        self.assertEqual(Decimal(str(r_part["ar_invoice_total"])), Decimal("5000.00"))
        self.assertEqual(Decimal(str(r_part["paid_amount"])), Decimal("2000.00"))
        self.assertEqual(Decimal(str(r_part["outstanding_amount"])), Decimal("3000.00"))
        self.assertEqual(r_part["has_reconciliation_mismatch"], 0)
        self.assertEqual(r_part["ar_reconciliation_status"], "Invoiced — Partially Paid (Reconciled)")
        part_cards = {c["label"]: c for c in part_rep["report_summary"]}
        self.assertEqual(Decimal(str(part_cards["Total Invoiced Gross"]["value"])), Decimal("100.00"))
        self.assertEqual(part_cards["Total Invoiced Gross"]["currency"], foreign_currency)
        self.assertEqual(Decimal(str(part_cards["Total Open AR Outstanding"]["value"])), Decimal("3000.00"))
        self.assertEqual(part_cards["Total Open AR Outstanding"]["currency"], company_currency)

        # Cancel Payment Entry and Sales Invoice -> Total Invoiced Gross and Open AR return to 0
        frappe.set_user("Administrator")
        pe.reload()
        pe.cancel()
        frappe.set_user(fin_user)
        si.reload()
        si.ipc_cancellation_reason = "Verify Total Invoiced Gross returns to zero on cancel"
        si.cancel()
        frappe.set_user(fin_user)
        can_rep = query_report.run(
            "IPC Register and Contract Financial Status",
            filters={"company": self.company, "boq_header": hdr.name},
        )
        r_can = next(r for r in can_rep["result"] if r["certificate_name"] == ipc.name)
        self.assertEqual(r_can["invoicing_status"], "Invoice Cancelled — Re-issue Required")
        can_cards = {c["label"]: c for c in can_rep["report_summary"]}
        self.assertEqual(Decimal(str(can_cards["Total Invoiced Gross"]["value"])), Decimal("0.00"))
        self.assertEqual(Decimal(str(can_cards["Total Open AR Outstanding"]["value"])), Decimal("0.00"))

    def test_five_vector_post_approval_historic_immutability_live(self):
        ctx = self._seed_live_walkthrough()
        ipcc1, ipcc2 = ctx["ipcc1"], ctx["ipcc2"]
        hdr_sa, items_sa, stages_sa = ctx["hdr_sa"], ctx["items_sa"], ctx["stages_sa"]
        se_user, qs_user = ctx["users"]["se_user"], ctx["users"]["qs_user"]

        frappe.set_user(ctx["users"]["cm_user"])
        h1 = ipcc1.approved_snapshot_sha256
        h2 = ipcc2.approved_snapshot_sha256
        p1_before = build_ipc_print_context(ipcc1, include_audit_appendix=True)
        p2_before = build_ipc_print_context(ipcc2, include_audit_appendix=True)
        reg_before = ipc_api.get_ipc_register_report(
            filters={"company": self.company, "boq_header": hdr_sa.name}
        )

        # Apply 5 post-approval live mutations
        slab, exc, _ = items_sa
        roof = stages_sa[slab.name][2]
        self._record_pm_lines(
            hdr_sa,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=nowdate(),
            lines=[
                {
                    "boq_item": slab.name,
                    "boq_item_stage": roof.name,
                    "entry_mode": "Incremental",
                    "entered_value": 50,
                    "location_ref": "V1-V5",
                    "percent_retention": "0",
                }
            ],
        )
        exc_pm = self._record_pm_lines(
            hdr_sa,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=add_days(nowdate(), -5),
            lines=[
                {
                    "boq_item": exc.name,
                    "entry_mode": "Incremental",
                    "entered_value": 10,
                    "location_ref": "V1",
                    "percent_retention": "0",
                }
            ],
        )
        self._record_pm_lines(
            hdr_sa,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=nowdate(),
            measurement_type="Dated Adjustment / Correction",
            lines=[
                {
                    "boq_item": exc.name,
                    "entry_mode": "Incremental",
                    "entered_value": -5,
                    "location_ref": "V1",
                    "percent_retention": "0",
                    "reference_measurement": exc_pm.name,
                    "reference_measurement_line": exc_pm.lines[0].name,
                    "adjustment_reason": "Post-approval -1 live immutability check",
                }
            ],
        )

        frappe.set_user("Administrator")
        new_node = create_execution_node(
            self.project,
            f"S2D-MOVED-{frappe.generate_hash(length=4)}",
            0,
            ctx["node_sa"]["parent_node"],
            expected_parent_modified=str(
                frappe.db.get_value("Execution Breakdown Node", ctx["node_sa"]["parent_node"], "modified")
            ),
        )
        exc.reload()
        set_item_planned_execution_node(
            exc.name,
            execution_node=new_node["name"],
            reason="Post-approval WBS move",
            expected_modified=str(exc.modified),
        )
        frappe.db.set_value(
            "BOQ Header", hdr_sa.name, "total_revised_value", "999999.00", update_modified=False
        )
        frappe.db.set_value(
            "Advance Recovery Policy",
            ctx["adv_pol"].name,
            "remaining_advance_balance",
            "0.00",
            update_modified=False,
        )
        frappe.db.set_value(
            "Retention Policy", ctx["init_ret"].name, "cumulative_balance", "99999.00", update_modified=False
        )

        frappe.set_user(ctx["users"]["cm_user"])
        ipcc1.reload()
        ipcc2.reload()
        self.assertEqual(_verify_approved_snapshot_hash(ipcc1, is_contract_cert=True), h1)
        self.assertEqual(_verify_approved_snapshot_hash(ipcc2, is_contract_cert=True), h2)
        self.assertEqual(build_ipc_print_context(ipcc1, include_audit_appendix=True), p1_before)
        self.assertEqual(build_ipc_print_context(ipcc2, include_audit_appendix=True), p2_before)
        reg_after = ipc_api.get_ipc_register_report(
            filters={"company": self.company, "boq_header": hdr_sa.name}
        )
        self.assertEqual(reg_after, reg_before)

    def test_register_fail_closed_permissions_scope_context_and_partial_wbs_live(self):
        ctx = self._seed_live_walkthrough()
        se_user = ctx["users"]["se_user"]
        hdr_sa = ctx["hdr_sa"]

        # Unauthorized role denied
        frappe.set_user(se_user)
        with self.assertRaises(frappe.PermissionError):
            query_report.run("IPC Register and Contract Financial Status", filters={"company": self.company})

        # User Scope Context cross-company / cross-project denial
        frappe.set_user("Administrator")
        frappe.db.set_single_value("Construction Settings", "enable_scope_context", 1)
        frappe.local._boq_perm_scope_dims = {}
        frappe.local.request_cache.clear()
        frappe.set_user(ctx["users"]["cm_user"])
        with self.assertRaises(frappe.PermissionError):
            query_report.run(
                "IPC Register and Contract Financial Status",
                filters={"company": "_Other_Co_Invalid"},
            )
        with self.assertRaises(frappe.PermissionError):
            query_report.run(
                "IPC Register and Contract Financial Status",
                filters={"project": "_Other_Proj_Invalid"},
            )

        # Partial-WBS user denied entire Contract Certificate (permitted only node_sa, not node_ta)
        partial_user = self._make_user(
            "s2d_partial",
            ["QS Engineer", "Contracts Manager"],
            project_scope=self.project,
            project_perm_doctypes=(
                "BOQ Header",
                "BOQ Item",
                "BOQ Item Stage",
                "Progress Measurement",
                "IPC Calculation",
                "IPC Contract Certificate",
                "Execution Breakdown Node",
            ),
        )
        frappe.set_user("Administrator")
        frappe.get_doc(
            {
                "doctype": "User Permission",
                "user": partial_user,
                "allow": "Execution Breakdown Node",
                "for_value": ctx["node_sa"]["name"],
                "apply_to_all_doctypes": 1,
            }
        ).insert(ignore_permissions=True)
        frappe.local._boq_perm_scope_dims = {}
        frappe.local.request_cache.clear()

        frappe.set_user(partial_user)
        payload = ipc_api.get_ipc_register_report(filters={"boq_header": hdr_sa.name})
        self.assertEqual(payload["row_count"], 0)

    def test_matching_foreign_currency_receivable_ar_reconciliation_live(self):
        """100 USD @ 50, 40 USD (2,000 base) allocated -> 60 USD / 3,000 base remaining."""
        users = self._setup_roles()
        qs_user, se_user, fin_user, cm_user = (
            users["qs_user"],
            users["se_user"],
            users["fin_user"],
            users["cm_user"],
        )
        frappe.set_user("Administrator")
        frappe.db.set_single_value(
            "Accounts Settings", "allow_multi_currency_invoices_against_single_party_account", 1
        )
        company_currency = frappe.db.get_value("Company", self.company, "default_currency") or "EGP"
        self.assertNotEqual(company_currency, "USD")
        abbr = frappe.db.get_value("Company", self.company, "abbr")
        usd_account = f"Debtors USD - {abbr}"
        if not frappe.db.exists("Account", usd_account):
            parent = frappe.db.get_value(
                "Account",
                {"company": self.company, "is_group": 1, "account_name": ["like", "%Current Assets%"]},
                "name",
            ) or frappe.db.get_value(
                "Account", {"company": self.company, "is_group": 1, "root_type": "Asset"}, "name"
            )
            frappe.get_doc(
                {
                    "doctype": "Account",
                    "account_name": "Debtors USD",
                    "company": self.company,
                    "parent_account": parent,
                    "account_type": "Receivable",
                    "account_currency": "USD",
                    "is_group": 0,
                }
            ).insert(ignore_permissions=True)
        usd_customer = "_Test IPC 2D USD Customer"
        if not frappe.db.exists("Customer", usd_customer):
            cust = frappe.get_doc(
                {
                    "doctype": "Customer",
                    "customer_name": usd_customer,
                    "default_currency": "USD",
                    "customer_group": frappe.db.get_value("Customer Group", {}, "name"),
                    "territory": frappe.db.get_value("Territory", {}, "name"),
                }
            )
            cust.append("accounts", {"company": self.company, "account": usd_account})
            cust.insert(ignore_permissions=True)
        frappe.db.set_value("Project", self.project, "customer", usd_customer)

        hdr, items, _ = self._make_locked_boq(
            f"S2D Matching USD AR {frappe.generate_hash(length=4)}",
            [{"title": "USD Package", "qty": 10, "rate": 10}],
        )
        prof, _adv, _init, _fin = self._setup_contract_profile(
            hdr,
            drafter=qs_user,
            activator=cm_user,
            contract_reference=f"FC-USD-{frappe.generate_hash(length=4)}",
            with_policies=False,
            customer=usd_customer,
        )
        frappe.set_user("Administrator")
        prof.reload()
        prof.currency = "USD"
        prof.save(ignore_permissions=True)
        frappe.set_user(fin_user)
        record_finance_vat_review(
            prof.name,
            reference=f"USD-AR-VAT-{frappe.generate_hash(length=4)}",
            vat_regime="Exempt / Other",
            vat_rate_pct="0",
            vat_withholding_applies=0,
            vat_withholding_regime="None",
        )
        frappe.set_user("Administrator")

        from construction.services.ipc_service import (
            approve_ipc_commercial,
            create_opening_baseline_ipc,
            lock_opening_baseline_ipc,
            prepare_ipc_calculation,
            record_consultant_certification,
            submit_ipc_for_certification,
            verify_opening_baseline_finance,
        )

        d0 = add_days(nowdate(), -15)
        d1 = add_days(nowdate(), -5)
        frappe.set_user(qs_user)
        ipc0 = create_opening_baseline_ipc(hdr.name, d0)
        frappe.set_user(fin_user)
        verify_opening_baseline_finance(ipc0.name)
        frappe.set_user(cm_user)
        lock_opening_baseline_ipc(ipc0.name)
        self._record_pm_lines(
            hdr,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=d1,
            lines=[
                {
                    "boq_item": items[0].name,
                    "entry_mode": "Incremental",
                    "entered_value": 10,
                    "location_ref": "USD-AR",
                    "percent_retention": "0",
                }
            ],
        )
        frappe.set_user(qs_user)
        ipc = prepare_ipc_calculation(hdr.name, add_days(d1, -5), d1, cutoff_date=d1)
        pdf = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc.name)
        submit_ipc_for_certification(ipc.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc.name)
        frappe.set_user(qs_user)
        record_consultant_certification(
            ipc.name,
            owner_ipc_reference="OWN-USD-AR-1",
            owner_ipc_document=pdf.file_url,
            consultant_certified_date=d1,
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc.name)
        frappe.set_user(cm_user)
        approve_ipc_commercial(ipc.name)
        ipc.reload()

        income_acc, tax_acc = self._get_income_and_tax_accounts()
        frappe.set_user(fin_user)
        si = frappe.get_doc(
            {
                "doctype": "Sales Invoice",
                "company": self.company,
                "customer": usd_customer,
                "project": self.project,
                "currency": "USD",
                "conversion_rate": 50.0,
                "price_list_currency": "USD",
                "plc_conversion_rate": 50.0,
                "ignore_pricing_rule": 1,
                "debit_to": usd_account,
                "posting_date": nowdate(),
                "due_date": add_days(nowdate(), 30),
                "disable_rounded_total": 1,
                "is_ipc_invoice": 1,
                "ipc_summary": [{"source_certificate_type": "IPC Calculation", "ipc_calculation": ipc.name}],
                "items": [
                    {
                        "item_code": self._make_service_item(),
                        "qty": 1,
                        "rate": 100.0,
                        "income_account": income_acc,
                        "is_progress_billing": 0,
                    }
                ],
                "taxes": [
                    {
                        "charge_type": "Actual",
                        "account_head": tax_acc,
                        "description": "IPC Zero VAT",
                        "tax_amount": 0.0,
                    }
                ],
            }
        ).insert()
        si.submit()
        si.reload()
        self.assertEqual(si.party_account_currency, "USD")
        self.assertEqual(Decimal(str(si.grand_total)), Decimal("100.00"))
        self.assertEqual(Decimal(str(si.outstanding_amount)), Decimal("100.00"))

        from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

        frappe.set_user("Administrator")
        pe = get_payment_entry("Sales Invoice", si.name, party_amount=40.0)
        pe.paid_amount = 40.0
        pe.received_amount = 2000.0
        pe.source_exchange_rate = 50.0
        pe.target_exchange_rate = 1.0
        pe.reference_no = f"FX-USD-{frappe.generate_hash(length=6)}"
        pe.reference_date = nowdate()
        if pe.references:
            pe.references[0].allocated_amount = 40.0
        pe.insert(ignore_permissions=True)
        pe.submit()
        si.reload()
        self.assertEqual(Decimal(str(si.outstanding_amount)), Decimal("60.00"))

        frappe.set_user(fin_user)
        rep = query_report.run(
            "IPC Register and Contract Financial Status",
            filters={"company": self.company, "boq_header": hdr.name},
        )
        row = next(r for r in rep["result"] if r["certificate_name"] == ipc.name)
        self.assertEqual(row["ar_currency"], "USD")
        self.assertEqual(Decimal(str(row["ar_invoice_total"])), Decimal("100.00"))
        self.assertEqual(Decimal(str(row["paid_amount"])), Decimal("40.00"))
        self.assertEqual(Decimal(str(row["outstanding_amount"])), Decimal("60.00"))
        self.assertEqual(row["has_reconciliation_mismatch"], 0)
        cards = {c["label"]: c for c in rep["report_summary"]}
        self.assertEqual(Decimal(str(cards["Total Invoiced Gross"]["value"])), Decimal("100.00"))
        self.assertEqual(cards["Total Invoiced Gross"]["currency"], "USD")
        self.assertEqual(Decimal(str(cards["Total Open AR Outstanding"]["value"])), Decimal("60.00"))
        self.assertEqual(cards["Total Open AR Outstanding"]["currency"], "USD")

        payload = ipc_api.get_ipc_register_report(filters={"company": self.company, "boq_header": hdr.name})
        self.assertEqual(payload["mismatch_count"], 0)


def _assert_zero_cash_profile_compatible(
    *,
    profile_name: str,
    company: str,
    company_currency: str,
    profile_currency: str | None,
    mappings: dict[str, str],
    account: dict | None,
    required_components: tuple[str, ...] = ("Initial Retention",),
) -> None:
    """Reject an existing approved profile that cannot serve the zero-cash fixture.

    The fixture must never edit or replace an existing company profile.  Fail with a
    diagnostic naming the incompatible fields instead of letting a later posting or
    key lookup fail without context.
    """

    expected_currency = (company_currency or "").strip()
    actual_currency = (profile_currency or "").strip()
    if actual_currency != expected_currency:
        raise AssertionError(
            f"Existing Approved IPC Financial Account Profile '{profile_name}' for company "
            f"'{company}' has Company Currency '{actual_currency or '<empty>'}', expected "
            f"'{expected_currency or '<empty>'}'. Refusing to reuse or modify an incompatible profile."
        )
    missing_components = [
        component for component in required_components if not (mappings.get(component) or "").strip()
    ]
    if missing_components:
        mapped = ", ".join(sorted(mappings)) or "<none>"
        raise AssertionError(
            f"Existing Approved IPC Financial Account Profile '{profile_name}' for company "
            f"'{company}' does not map required component(s) "
            f"{', '.join(repr(component) for component in missing_components)} "
            f"(mapped components: {mapped}). Refusing to reuse or modify an incompatible profile."
        )
    if not account:
        raise AssertionError(
            f"Existing Approved IPC Financial Account Profile '{profile_name}' for company "
            f"'{company}' maps required component(s) "
            f"{', '.join(repr(component) for component in required_components)} to a missing Account."
        )
    if (account.get("company") or "") != company:
        raise AssertionError(
            f"Existing Approved IPC Financial Account Profile '{profile_name}' for company "
            f"'{company}' maps a required component to account '{account.get('name')}' "
            f"belonging to company '{account.get('company')}'."
        )
    if int(account.get("is_group") or 0) == 1:
        raise AssertionError(
            f"Existing Approved IPC Financial Account Profile '{profile_name}' for company "
            f"'{company}' maps a required component to group account '{account.get('name')}'."
        )
    if (account.get("account_type") or "") in ("Bank", "Cash"):
        raise AssertionError(
            f"Existing Approved IPC Financial Account Profile '{profile_name}' for company "
            f"'{company}' maps a required component to bank/cash account '{account.get('name')}'."
        )
    account_currency = (account.get("account_currency") or "").strip()
    if account_currency and account_currency != expected_currency:
        raise AssertionError(
            f"Existing Approved IPC Financial Account Profile '{profile_name}' for company "
            f"'{company}' maps a required component to account '{account.get('name')}' with "
            f"currency '{account_currency}', expected '{expected_currency or '<empty>'}'."
        )


class TestIPCSlice2DZeroCashJournalLive(_IPCSlice2DHelpers):
    """Live zero-cash JE after a native advance allocation on the synthetic rehearsal company."""

    COMPANY = "ZZ-FD11-REH Contracting (SYNTHETIC)"
    PROJECT_NAME = "ZZ-FD11-REH Delta Villas Phase 2 (SYNTHETIC)"
    CUSTOMER = "ZZ-FD11-REH Employer Authority (SYNTHETIC)"

    def setUp(self):
        super().setUp()
        frappe.set_user("Administrator")
        self.company = self.COMPANY
        self.project = frappe.db.get_value("Project", {"project_name": self.PROJECT_NAME}, "name")
        self.assertIsNotNone(self.project)
        self.assertIsNotNone(frappe.db.get_value("Company", self.company, "name"))

    def _make_customer(self):
        return self.CUSTOMER

    def _ensure_zero_cash_account_profile(self, finance_user):
        company_currency = frappe.db.get_value("Company", self.company, "default_currency")
        abbr = frappe.db.get_value("Company", self.company, "abbr")
        existing = frappe.db.get_value(
            "IPC Financial Account Profile",
            {"company": self.company, "status": "Approved"},
            "name",
        )
        if existing:
            profile = frappe.get_doc("IPC Financial Account Profile", existing)
            mappings = {
                (row.get("component_type") or "").strip(): (row.get("account") or "").strip()
                for row in (profile.get("accounts") or ())
                if (row.get("component_type") or "").strip()
            }
            mapped_account = mappings.get("Initial Retention") or ""
            account = (
                frappe.db.get_value(
                    "Account",
                    mapped_account,
                    ["name", "company", "account_currency", "account_type", "is_group"],
                    as_dict=True,
                )
                if mapped_account
                else None
            )
            _assert_zero_cash_profile_compatible(
                profile_name=existing,
                company=self.company,
                company_currency=company_currency,
                profile_currency=profile.get("company_currency"),
                mappings=mappings,
                account=account,
            )
            return existing
        # A non-party asset account keeps the JE component row pair-free; the
        # settlement guard only requires a non-group, non-bank/cash approved account.
        account_name = f"IPC Initial Retention Asset - {abbr}"
        if not frappe.db.exists("Account", account_name):
            parent = frappe.db.get_value(
                "Account",
                {
                    "company": self.company,
                    "is_group": 1,
                    "root_type": "Asset",
                    "account_name": ["like", "%Current Assets%"],
                },
                "name",
            ) or frappe.db.get_value(
                "Account",
                {"company": self.company, "is_group": 1, "root_type": "Asset"},
                "name",
            )
            frappe.get_doc(
                {
                    "doctype": "Account",
                    "account_name": "IPC Initial Retention Asset",
                    "company": self.company,
                    "parent_account": parent,
                    "root_type": "Asset",
                    "account_currency": company_currency,
                    "is_group": 0,
                }
            ).insert(ignore_permissions=True)
        frappe.set_user(finance_user)
        try:
            profile = frappe.get_doc(
                {
                    "doctype": "IPC Financial Account Profile",
                    "company": self.company,
                    "status": "Approved",
                    "company_currency": company_currency,
                    "accounts": [
                        {
                            "component_type": "Initial Retention",
                            "account": account_name,
                        }
                    ],
                    "notes": "S2D zero-cash synthetic fixture",
                }
            ).insert()
        finally:
            frappe.set_user("Administrator")
        return profile.name

    def test_native_zero_cash_invoice_referenced_journal_entry_after_advance_allocation_live(self):
        from construction.services.ipc_service import (
            approve_ipc_commercial,
            create_opening_baseline_ipc,
            lock_opening_baseline_ipc,
            prepare_ipc_calculation,
            record_consultant_certification,
            submit_ipc_for_certification,
            verify_opening_baseline_finance,
        )
        from construction.services.ipc_settlement import get_ipc_settlement_requirements

        users = self._setup_roles()
        qs_user, se_user, fin_user, cm_user = (
            users["qs_user"],
            users["se_user"],
            users["fin_user"],
            users["cm_user"],
        )
        self._ensure_zero_cash_account_profile(fin_user)

        hdr, items, _ = self._make_locked_boq(
            f"ZZ-FD11-REH ZC BOQ {frappe.generate_hash(length=4)}",
            [{"title": "Zero Cash Package", "qty": 10, "rate": 100}],
        )
        prof, adv_pol, init_ret, _final_ret = self._setup_contract_profile(
            hdr,
            drafter=qs_user,
            activator=cm_user,
            contract_reference=f"ZC-{frappe.generate_hash(length=4)}",
            with_policies=True,
        )

        frappe.set_user("Administrator")
        prof.reload()
        frappe.set_user(fin_user)
        record_finance_vat_review(
            prof.name,
            reference=f"ZC-VAT-{frappe.generate_hash(length=4)}",
            vat_regime="Exempt / Other",
            vat_rate_pct="0",
            vat_withholding_applies=0,
            vat_withholding_regime="None",
        )
        frappe.set_user("Administrator")
        adv_pol.reload()
        # Synthetic fixture setup before any approval: the rollup guard owns this field during
        # governed IPC transitions, so seed the starting balance directly in the test transaction.
        frappe.db.set_value(
            "Advance Recovery Policy",
            adv_pol.name,
            {
                "original_advance_amount": "200",
                "recovery_percentage": "20",
                "remaining_advance_balance": "200",
                "opening_recovered_amount": "0",
                "recovery_ceiling": "200",
            },
            update_modified=False,
        )
        init_ret.reload()
        frappe.db.set_value("Retention Policy", init_ret.name, {"percentage": "10"}, update_modified=False)
        adv_pol.reload()
        init_ret.reload()

        d0 = add_days(nowdate(), -10)
        d1 = add_days(nowdate(), -2)
        frappe.set_user(qs_user)
        ipc0 = create_opening_baseline_ipc(hdr.name, d0)
        frappe.set_user(fin_user)
        verify_opening_baseline_finance(ipc0.name)
        frappe.set_user(cm_user)
        lock_opening_baseline_ipc(ipc0.name)

        self._record_pm_lines(
            hdr,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=d1,
            lines=[
                {
                    "boq_item": items[0].name,
                    "entry_mode": "Incremental",
                    "entered_value": 10,
                    "location_ref": "ZC-1",
                    "percent_retention": "0",
                }
            ],
        )

        frappe.set_user(qs_user)
        ipc = prepare_ipc_calculation(hdr.name, add_days(d0, 1), d1, cutoff_date=d1)
        pdf = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc.name)
        submit_ipc_for_certification(ipc.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc.name)
        frappe.set_user(qs_user)
        record_consultant_certification(
            ipc.name,
            owner_ipc_reference="ZC-OWN-1",
            owner_ipc_document=pdf.file_url,
            consultant_certified_date=d1,
            summary_overrides=[
                {
                    "component_type": "Advance Recovery",
                    "owner_certified_amount": "200.00",
                    "approved_amount": "200.00",
                },
                {
                    "component_type": "Initial Retention",
                    "owner_certified_amount": "100.00",
                    "approved_amount": "100.00",
                },
            ],
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc.name)
        frappe.set_user(cm_user)
        approve_ipc_commercial(ipc.name)
        ipc.reload()

        self.assertEqual(Decimal(str(ipc.approved_net_payable)), Decimal("700.00"))
        mapping = {
            row.component_type: row
            for row in frappe.get_doc("IPC Financial Account Profile", self.company).accounts
        }
        retention_account = mapping["Initial Retention"].account
        debit_to = frappe.db.get_value("Company", self.company, "default_receivable_account")
        cash_account = frappe.db.get_value(
            "Account",
            {"company": self.company, "account_type": "Cash", "is_group": 0},
            "name",
        )

        # A plain unallocated receipt: native ERPNext offers it to the invoice's advances grid.
        frappe.set_user(fin_user)
        advance_pe = frappe.get_doc(
            {
                "doctype": "Payment Entry",
                "payment_type": "Receive",
                "company": self.company,
                "posting_date": nowdate(),
                "party_type": "Customer",
                "party": self.CUSTOMER,
                "paid_from": debit_to,
                "paid_to": cash_account,
                "paid_amount": 200,
                "received_amount": 200,
                "reference_no": f"ZC-ADV-{frappe.generate_hash(length=4)}",
                "reference_date": nowdate(),
                "project": self.project,
            }
        ).insert()
        advance_pe.submit()
        advance_pe.reload()
        self.assertEqual(Decimal(str(advance_pe.unallocated_amount)), Decimal("200.00"))

        si = self._build_contract_sales_invoice(cert_doc=ipc, net_amount="1000.00", vat_amount="0.00")
        si.insert()
        si.set_advances()
        advance_rows = [row for row in si.advances if row.reference_name == advance_pe.name]
        self.assertEqual(len(advance_rows), 1)
        self.assertEqual(Decimal(str(advance_rows[0].allocated_amount)), Decimal("200.00"))
        si.submit()
        si.reload()
        self.assertEqual(Decimal(str(si.total_advance)), Decimal("200.00"))
        self.assertEqual(Decimal(str(si.outstanding_amount)), Decimal("800.00"))

        evidence = frappe.get_all(
            "IPC Advance Settlement Evidence",
            filters={
                "invoice": si.name,
                "voucher_type": "Payment Entry",
                "voucher_no": advance_pe.name,
                "status": "Active",
            },
            fields=["name", "classification", "amount", "source_voucher_type", "source_voucher_no"],
        )
        self.assertEqual(len(evidence), 1)
        self.assertEqual(Decimal(str(evidence[0]["amount"])), Decimal("200.00"))
        self.assertIn(
            evidence[0]["classification"], ("Order Advance", "Separate Party Advance", "Unallocated Advance")
        )

        # Native invoice-referenced Journal Entry: mapped retention debit against AR, no cash row.
        je = frappe.get_doc(
            {
                "doctype": "Journal Entry",
                "voucher_type": "Journal Entry",
                "company": self.company,
                "posting_date": nowdate(),
                "user_remark": f"ZC retention settlement for {si.name}",
                "accounts": [
                    {
                        "account": retention_account,
                        "debit_in_account_currency": 100,
                        "credit_in_account_currency": 0,
                        "user_remark": "IPC-COMPONENT::Initial Retention",
                    },
                    {
                        "account": debit_to,
                        "reference_type": "Sales Invoice",
                        "reference_name": si.name,
                        "party_type": "Customer",
                        "party": self.CUSTOMER,
                        "project": self.project,
                        "debit_in_account_currency": 0,
                        "credit_in_account_currency": 100,
                    },
                ],
            }
        )
        je.insert()
        je.submit()
        si.reload()
        self.assertEqual(Decimal(str(si.outstanding_amount)), Decimal("700.00"))

        requirements = get_ipc_settlement_requirements(si.name)
        self.assertEqual(Decimal(str(requirements["advance_applied"])), Decimal("200.00"))
        self.assertEqual(Decimal(str(requirements["outstanding_amount"])), Decimal("700.00"))
        self.assertEqual(Decimal(str(requirements["component_used"]["Initial Retention"])), Decimal("100.00"))
        self.assertEqual(Decimal(str(requirements["prior_settled_amount"])), Decimal("300.00"))

        cash_rows = []
        for row in je.accounts:
            account_type = frappe.db.get_value("Account", row.account, "account_type")
            if account_type in ("Bank", "Cash"):
                cash_rows.append(row)
        self.assertEqual(cash_rows, [])

        gl = frappe.get_all(
            "GL Entry",
            filters={"voucher_type": "Journal Entry", "voucher_no": je.name, "is_cancelled": 0},
            fields=["account", "debit", "credit", "party"],
        )
        debit = sum(Decimal(str(row.debit)) for row in gl)
        credit = sum(Decimal(str(row.credit)) for row in gl)
        self.assertEqual(debit, Decimal("100.00"))
        self.assertEqual(credit, Decimal("100.00"))
        self.assertFalse(any(row.account == cash_account for row in gl))

    def _build_usd_profile_certificate(self, users, customer, tag):
        from construction.services.ipc_service import (
            approve_ipc_commercial,
            create_opening_baseline_ipc,
            lock_opening_baseline_ipc,
            prepare_ipc_calculation,
            record_consultant_certification,
            submit_ipc_for_certification,
            verify_opening_baseline_finance,
        )

        frappe.set_user("Administrator")
        qs_user, se_user, fin_user, cm_user = (
            users["qs_user"],
            users["se_user"],
            users["fin_user"],
            users["cm_user"],
        )
        hdr, items, _ = self._make_locked_boq(
            f"ZZ-FD11-REH FX {tag} {frappe.generate_hash(length=4)}",
            [{"title": f"FX {tag} Package", "qty": 10, "rate": 10}],
        )
        prof, _adv, _init, _fin = self._setup_contract_profile(
            hdr,
            drafter=qs_user,
            activator=cm_user,
            contract_reference=f"FX-{tag}-{frappe.generate_hash(length=4)}",
            with_policies=False,
            customer=customer,
        )
        frappe.set_user("Administrator")
        prof.reload()
        prof.currency = "USD"
        prof.save(ignore_permissions=True)
        frappe.set_user(fin_user)
        record_finance_vat_review(
            prof.name,
            reference=f"FX-USD-VAT-{frappe.generate_hash(length=4)}",
            vat_regime="Exempt / Other",
            vat_rate_pct="0",
            vat_withholding_applies=0,
            vat_withholding_regime="None",
        )
        frappe.set_user("Administrator")

        d0 = add_days(nowdate(), -12)
        d1 = add_days(nowdate(), -3)
        frappe.set_user(qs_user)
        ipc0 = create_opening_baseline_ipc(hdr.name, d0)
        frappe.set_user(fin_user)
        verify_opening_baseline_finance(ipc0.name)
        frappe.set_user(cm_user)
        lock_opening_baseline_ipc(ipc0.name)
        self._record_pm_lines(
            hdr,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=d1,
            lines=[
                {
                    "boq_item": items[0].name,
                    "entry_mode": "Incremental",
                    "entered_value": 10,
                    "location_ref": tag,
                    "percent_retention": "0",
                }
            ],
        )
        frappe.set_user(qs_user)
        ipc = prepare_ipc_calculation(hdr.name, add_days(d1, -5), d1, cutoff_date=d1)
        pdf = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc.name)
        submit_ipc_for_certification(ipc.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc.name)
        frappe.set_user(qs_user)
        record_consultant_certification(
            ipc.name,
            owner_ipc_reference=f"FX-OWN-{tag}",
            owner_ipc_document=pdf.file_url,
            consultant_certified_date=d1,
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc.name)
        frappe.set_user(cm_user)
        approve_ipc_commercial(ipc.name)
        return hdr, ipc.reload()

    def _make_usd_invoice(self, ipc, customer, debit_to, currency_usd=True):
        income_acc, tax_acc = self._get_income_and_tax_accounts()
        frappe.set_user(self._zero_cash_fin_user)
        si = frappe.get_doc(
            {
                "doctype": "Sales Invoice",
                "company": self.company,
                "customer": customer,
                "project": self.project,
                "currency": "USD",
                "conversion_rate": 50.0,
                "price_list_currency": "USD",
                "plc_conversion_rate": 50.0,
                "ignore_pricing_rule": 1,
                "debit_to": debit_to,
                "posting_date": nowdate(),
                "due_date": add_days(nowdate(), 30),
                "disable_rounded_total": 1,
                "is_ipc_invoice": 1,
                "ipc_summary": [{"source_certificate_type": "IPC Calculation", "ipc_calculation": ipc.name}],
                "items": [
                    {
                        "item_code": self._make_service_item(),
                        "qty": 1,
                        "rate": 100.0,
                        "income_account": income_acc,
                        "is_progress_billing": 0,
                    }
                ],
                "taxes": [
                    {
                        "charge_type": "Actual",
                        "account_head": tax_acc,
                        "description": "IPC Zero VAT",
                        "tax_amount": 0.0,
                    }
                ],
            }
        ).insert()
        si.submit()
        si.reload()
        return si

    def test_egp_company_common_and_matching_fx_receivable_live(self):
        """Required EGP evidence: 100 USD @ 50, 2,000 EGP allocated -> 3,000 EGP remaining."""
        from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

        users = self._setup_roles()
        self._zero_cash_fin_user = users["fin_user"]
        frappe.set_user("Administrator")
        frappe.db.set_single_value(
            "Accounts Settings", "allow_multi_currency_invoices_against_single_party_account", 1
        )
        egp_customer = self.CUSTOMER
        egp_receivable = frappe.db.get_value("Company", self.company, "default_receivable_account")
        usd_account = f"Debtors USD - {frappe.db.get_value('Company', self.company, 'abbr')}"
        if not frappe.db.exists("Account", usd_account):
            parent = frappe.db.get_value(
                "Account", {"company": self.company, "is_group": 1, "root_type": "Asset"}, "name"
            )
            frappe.get_doc(
                {
                    "doctype": "Account",
                    "account_name": "Debtors USD",
                    "company": self.company,
                    "parent_account": parent,
                    "account_type": "Receivable",
                    "account_currency": "USD",
                    "is_group": 0,
                }
            ).insert(ignore_permissions=True)
        usd_customer = "_ZZ FD11 FX USD Customer"
        if not frappe.db.exists("Customer", usd_customer):
            cust = frappe.get_doc(
                {
                    "doctype": "Customer",
                    "customer_name": usd_customer,
                    "default_currency": "USD",
                    "customer_group": frappe.db.get_value("Customer Group", {}, "name"),
                    "territory": frappe.db.get_value("Territory", {}, "name"),
                }
            )
            cust.append("accounts", {"company": self.company, "account": usd_account})
            cust.insert(ignore_permissions=True)

        # Common company-currency (EGP) receivable against a USD invoice.
        hdr, ipc = self._build_usd_profile_certificate(users, egp_customer, "EGP-AR")
        self.assertEqual(Decimal(str(ipc.approved_net_payable)), Decimal("100.00"))
        frappe.db.set_value("Project", self.project, "customer", egp_customer)
        si = self._make_usd_invoice(ipc, egp_customer, egp_receivable)
        self.assertEqual(si.currency, "USD")
        self.assertEqual(si.party_account_currency, "EGP")
        self.assertEqual(Decimal(str(si.outstanding_amount)), Decimal("5000.00"))
        frappe.set_user("Administrator")
        pe = get_payment_entry("Sales Invoice", si.name, party_amount=2000.0)
        pe.paid_amount = 2000.0
        pe.received_amount = 2000.0
        pe.reference_no = f"FX-EGP-{frappe.generate_hash(length=6)}"
        pe.reference_date = nowdate()
        if pe.references:
            pe.references[0].allocated_amount = 2000.0
        pe.insert(ignore_permissions=True)
        pe.submit()
        si.reload()
        self.assertEqual(Decimal(str(si.outstanding_amount)), Decimal("3000.00"))
        frappe.set_user(users["fin_user"])
        rep = query_report.run(
            "IPC Register and Contract Financial Status",
            filters={"company": self.company, "boq_header": hdr.name},
        )
        row = next(r for r in rep["result"] if r["certificate_name"] == ipc.name)
        self.assertEqual(row["ar_currency"], "EGP")
        self.assertEqual(Decimal(str(row["ar_invoice_total"])), Decimal("5000.00"))
        self.assertEqual(Decimal(str(row["paid_amount"])), Decimal("2000.00"))
        self.assertEqual(Decimal(str(row["outstanding_amount"])), Decimal("3000.00"))
        self.assertEqual(row["has_reconciliation_mismatch"], 0)
        cards = {c["label"]: c for c in rep["report_summary"]}
        self.assertEqual(Decimal(str(cards["Total Invoiced Gross"]["value"])), Decimal("100.00"))
        self.assertEqual(cards["Total Invoiced Gross"]["currency"], "USD")
        self.assertEqual(Decimal(str(cards["Total Open AR Outstanding"]["value"])), Decimal("3000.00"))
        self.assertEqual(cards["Total Open AR Outstanding"]["currency"], "EGP")

        # Matching USD receivable against the same USD document currency.
        hdr2, ipc2 = self._build_usd_profile_certificate(users, usd_customer, "USD-AR")
        frappe.db.set_value("Project", self.project, "customer", usd_customer)
        si2 = self._make_usd_invoice(ipc2, usd_customer, usd_account)
        self.assertEqual(si2.party_account_currency, "USD")
        self.assertEqual(Decimal(str(si2.outstanding_amount)), Decimal("100.00"))
        frappe.set_user("Administrator")
        pe2 = get_payment_entry("Sales Invoice", si2.name, party_amount=40.0)
        pe2.paid_amount = 40.0
        pe2.received_amount = 2000.0
        pe2.source_exchange_rate = 50.0
        pe2.target_exchange_rate = 1.0
        pe2.reference_no = f"FX-USD-{frappe.generate_hash(length=6)}"
        pe2.reference_date = nowdate()
        if pe2.references:
            pe2.references[0].allocated_amount = 40.0
        pe2.insert(ignore_permissions=True)
        pe2.submit()
        si2.reload()
        self.assertEqual(Decimal(str(si2.outstanding_amount)), Decimal("60.00"))
        frappe.set_user(users["fin_user"])
        rep2 = query_report.run(
            "IPC Register and Contract Financial Status",
            filters={"company": self.company, "boq_header": hdr2.name},
        )
        row2 = next(r for r in rep2["result"] if r["certificate_name"] == ipc2.name)
        self.assertEqual(row2["ar_currency"], "USD")
        self.assertEqual(Decimal(str(row2["ar_invoice_total"])), Decimal("100.00"))
        self.assertEqual(Decimal(str(row2["paid_amount"])), Decimal("40.00"))
        self.assertEqual(Decimal(str(row2["outstanding_amount"])), Decimal("60.00"))
        self.assertEqual(row2["has_reconciliation_mismatch"], 0)
        cards2 = {c["label"]: c for c in rep2["report_summary"]}
        self.assertEqual(Decimal(str(cards2["Total Invoiced Gross"]["value"])), Decimal("100.00"))
        self.assertEqual(cards2["Total Invoiced Gross"]["currency"], "USD")
        self.assertEqual(Decimal(str(cards2["Total Open AR Outstanding"]["value"])), Decimal("60.00"))
        self.assertEqual(cards2["Total Open AR Outstanding"]["currency"], "USD")
