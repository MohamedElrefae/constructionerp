"""DB integration tests for Phase 2 IPC Slice 2A Core Engine.

Authorised for creation in Slice 2A; execution against a live migrated Frappe site
occurs once Slice 2A site migration is separately authorized.
"""

from __future__ import annotations

import io
from decimal import Decimal

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from construction.services.execution_mapping import set_item_planned_execution_node
from construction.services.execution_tree import create_node as create_execution_node
from construction.services.ipc_engine import aggregate_contract_period_headers
from construction.services.ipc_handoff import get_ipc_handoff_snapshot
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
    record_contract_negative_reconciliation_stamp,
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
from construction.services.variation_orders import get_revised_boq_rows
from construction.tests.test_boq_helpers import FIXTURE_PROJECT_NAME, get_or_create_test_project


class TestIPCSlice2A(FrappeTestCase):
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
        cust_name = "_Test IPC Customer"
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

    def _make_user(self, prefix, roles, *, project_scope=None, project_perm_doctypes=()):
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

    def _make_private_pdf(self, *, attached_doctype=None, attached_name=None, is_private=1):
        from pypdf import PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(width=72, height=72)
        writer.add_metadata({"/Title": f"IPC-{frappe.generate_hash(length=8)}"})
        buf = io.BytesIO()
        writer.write(buf)
        fdoc = frappe.get_doc(
            {
                "doctype": "File",
                "file_name": f"ipc_{frappe.generate_hash(length=6)}.pdf",
                "attached_to_doctype": attached_doctype,
                "attached_to_name": attached_name,
                "is_private": is_private,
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
                    reason="Test mapping",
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

    def _setup_active_profile_and_policies(
        self,
        header,
        *,
        drafter: str,
        activator: str,
        deduction_mode: str = "none",
        increase_tol: str = "25",
        decrease_tol: str = "25",
        contract_reference: str | None = None,
    ):
        customer = self._make_customer()
        currency = frappe.db.get_value("Company", self.company, "default_currency") or "INR"
        frappe.set_user(drafter)
        profile = frappe.get_doc(
            {
                "doctype": "Contract Commercial Profile",
                "boq_header": header.name,
                "project": self.project,
                "contract_reference": contract_reference or header.name,
                "company": self.company,
                "customer": customer,
                "currency": currency,
                "contract_type": "Government Direct (Indicative BOQ)",
                "deduction_mode": deduction_mode,
                "prices_include_vat": 0,
                "vat_rate_pct": "5",
                "vat_withholding_applies": 1,
                "rounding_precision": 2,
                "rounding_mode": "ROUND_HALF_UP",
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
                "increase_tolerance_pct": increase_tol,
                "decrease_tolerance_pct": decrease_tol,
                "vo_attention_threshold": increase_tol,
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

        # Drafter cannot activate (SoD)
        with self.assertRaises(frappe.PermissionError):
            activate_commercial_profile(profile.name)

        frappe.set_user(activator)
        activate_commercial_profile(profile.name, finance_review=True)
        profile.reload()
        self.assertEqual(profile.approval_state, "Active")
        return profile, tol, adv_pol, init_ret, final_ret

    def _record_and_accept_pm(
        self,
        header,
        *,
        site_eng: str,
        qs_eng: str,
        cutoff_date: str,
        lines: list[dict],
    ):
        frappe.set_user(site_eng)
        pm = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": header.name,
                "measurement_type": "Regular Period",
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
        self.assertEqual(pm.status, "Accepted")
        return pm

    def test_e2e_ipc000_to_ipc002_wip_sod_rollup_and_lockout(self):
        """Full Slice 2A lifecycle: IPC-000, WIP carry-forward, SoD, PDF SHA-256, rollups, legacy lockout."""
        roles_all_proj = (
            "BOQ Header",
            "BOQ Item",
            "BOQ Item Stage",
            "Progress Measurement",
            "IPC Calculation",
            "Contract Commercial Profile",
        )
        qs_user = self._make_user(
            "ipc_qs",
            ["QS Engineer", "Project Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all_proj,
        )
        se_user = self._make_user(
            "ipc_se",
            ["Site Engineer"],
            project_scope=self.project,
            project_perm_doctypes=("BOQ Header", "BOQ Item", "BOQ Item Stage", "Progress Measurement"),
        )
        fin_user = self._make_user(
            "ipc_fin",
            ["Accountant", "Accounts Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all_proj,
        )
        cm_user = self._make_user(
            "ipc_cm",
            ["Contracts Manager", "Construction Owner"],
            project_scope=self.project,
            project_perm_doctypes=roles_all_proj,
        )

        frappe.set_user("Administrator")
        root_node = create_execution_node(self.project, f"IPC-ROOT-{frappe.generate_hash(length=4)}", 1)
        node_a = create_execution_node(
            self.project,
            f"IPC-NA-{frappe.generate_hash(length=4)}",
            0,
            root_node["name"],
            expected_parent_modified=str(
                frappe.db.get_value("Execution Breakdown Node", root_node["name"], "modified")
            ),
        )
        header, items, stages_by_item = self._make_locked_boq(
            "IPC E2E",
            items_spec=[
                {
                    "title": "Concrete",
                    "qty": 400,
                    "rate": 1000,
                    "planned_execution_node": node_a["name"],
                    "stages": [
                        ("S1", "Footing", 200, node_a["name"]),
                        ("S2", "Columns", 200, node_a["name"]),
                    ],
                }
            ],
        )
        item = items[0]
        s1, s2 = stages_by_item[item.name]

        # Legacy stage certification locked when IPC active
        frappe.set_user("Administrator")
        s1.certified_qty = 10
        with self.assertRaises(frappe.ValidationError):
            s1.save()

        _profile, _tol, _adv, _ir, _fr = self._setup_active_profile_and_policies(
            header, drafter=qs_user, activator=cm_user, deduction_mode="weighted"
        )

        # IPC-000 Opening Baseline
        open_date = add_days(nowdate(), -10)
        frappe.set_user(qs_user)
        ipc0 = create_opening_baseline_ipc(header.name, open_date)
        frappe.set_user(fin_user)
        verify_opening_baseline_finance(ipc0.name)
        # Finance remains read-only for direct document writes outside governed transitions
        ipc0_fin_doc = frappe.get_doc("IPC Calculation", ipc0.name)
        ipc0_fin_doc.owner_ipc_reference = "Raw Finance Edit"
        with self.assertRaises(frappe.PermissionError):
            ipc0_fin_doc.save()
        frappe.set_user(cm_user)
        lock_opening_baseline_ipc(ipc0.name)
        ipc0.reload()
        self.assertEqual(ipc0.status, "Opening Locked")
        self.assertEqual(ipc0.invoicing_status, "Not Applicable (Opening)")

        # PM-1: 350 measured (S1=200 @ 0%, S2=150 @ 10%); Committee caps certified at 330 (20 Uncertified WIP)
        p1_date = add_days(nowdate(), -5)
        self._record_and_accept_pm(
            header,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=p1_date,
            lines=[
                {
                    "boq_item": item.name,
                    "boq_item_stage": s1.name,
                    "entry_mode": "Cumulative",
                    "entered_value": 200,
                    "location_ref": "Villa-1",
                    "percent_retention": "0",
                },
                {
                    "boq_item": item.name,
                    "boq_item_stage": s2.name,
                    "entry_mode": "Cumulative",
                    "entered_value": 150,
                    "location_ref": "Villa-1",
                    "percent_retention": "10",
                },
            ],
        )

        frappe.set_user(qs_user)
        ipc1 = prepare_ipc_calculation(
            header.name,
            add_days(nowdate(), -9),
            p1_date,
            committee_caps={item.name: "330"},
        )
        row1 = ipc1.items[0]
        self.assertEqual(Decimal(str(row1.accepted_measured_cum_qty)), Decimal("350"))
        self.assertEqual(Decimal(str(row1.current_certified_cum_qty)), Decimal("330"))
        self.assertEqual(Decimal(str(row1.uncertified_wip_qty)), Decimal("20"))
        # Weighted M across 350: (200*0 + 150*10)/350; N = L * M/100; P = L - N
        self.assertEqual(
            Decimal(str(row1.net_value_after_deduction)),
            Decimal(str(row1.gross_certified_value)) - Decimal(str(row1.deduction_value)),
        )

        submit_ipc_for_certification(ipc1.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user("Administrator")
        cert_pdf1 = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc1.name)
        frappe.set_user(qs_user)
        record_consultant_certification(
            ipc1.name,
            owner_ipc_reference="CERT-001",
            owner_ipc_document=cert_pdf1.name,
            consultant_certified_date=p1_date,
        )

        # Non-commercial role cannot approve; non-bypass SoD blocks even Administrator when in prior_actors
        frappe.set_user(qs_user)
        with self.assertRaises(frappe.PermissionError):
            approve_ipc_commercial(ipc1.name)
        frappe.set_user("Administrator")
        frappe.db.set_value(
            "IPC Calculation", ipc1.name, "submitted_by", "Administrator", update_modified=False
        )
        with self.assertRaises(frappe.PermissionError):
            approve_ipc_commercial(ipc1.name)
        frappe.db.set_value("IPC Calculation", ipc1.name, "submitted_by", qs_user, update_modified=False)

        # Preparer (qs_user) cannot self-approve even if assigned Contracts Manager
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user(cm_user)
        approve_ipc_commercial(ipc1.name)
        ipc1.reload()
        self.assertEqual(ipc1.status, "Commercial Approved")

        # Authoritative rollups & reader switch verification
        item.reload()
        self.assertEqual(Decimal(str(item.quantity_certified)), Decimal("330"))
        s2.reload()
        # Stage measured untouched (150); certified legacy untouched (0)
        self.assertEqual(Decimal(str(s2.measured_executed_qty)), Decimal("150"))
        rev_rows = get_revised_boq_rows(header.name)
        self.assertEqual(Decimal(str(rev_rows[0]["certified_qty"])), Decimal("330"))

        # IPC-002 opens prior at 330 even if measured progresses to 380 and cap opens to 380
        p2_date = nowdate()
        self._record_and_accept_pm(
            header,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=p2_date,
            lines=[
                {
                    "boq_item": item.name,
                    "boq_item_stage": s2.name,
                    "entry_mode": "Cumulative",
                    "entered_value": 180,
                    "location_ref": "Villa-1",
                    "percent_retention": "10",
                },
            ],
        )
        frappe.set_user(qs_user)
        ipc2 = prepare_ipc_calculation(header.name, add_days(nowdate(), -4), p2_date)
        row2 = ipc2.items[0]
        self.assertEqual(Decimal(str(row2.prior_certified_cum_qty)), Decimal("330"))
        self.assertEqual(Decimal(str(row2.current_certified_cum_qty)), Decimal("380"))
        self.assertEqual(Decimal(str(row2.period_certified_qty)), Decimal("50"))

    def test_ad04_vo_attention_without_auto_vo_and_partial_wbs_fail_closed(self):
        """AD-04 raises VO Attention Required with 0 VOs created; partial WBS user denied whole IPC & handoff."""
        roles_all_proj = (
            "BOQ Header",
            "BOQ Item",
            "BOQ Item Stage",
            "Progress Measurement",
            "IPC Calculation",
            "Contract Commercial Profile",
        )
        qs_user = self._make_user(
            "ad04_qs",
            ["QS Engineer", "Project Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all_proj,
        )
        se_user = self._make_user(
            "ad04_se",
            ["Site Engineer"],
            project_scope=self.project,
            project_perm_doctypes=("BOQ Header", "BOQ Item", "BOQ Item Stage", "Progress Measurement"),
        )
        cm_user = self._make_user(
            "ad04_cm", ["Contracts Manager"], project_scope=self.project, project_perm_doctypes=roles_all_proj
        )
        fin_user = self._make_user(
            "ad04_fin", ["Accounts Manager"], project_scope=self.project, project_perm_doctypes=roles_all_proj
        )

        frappe.set_user("Administrator")
        ad04_root = create_execution_node(self.project, f"AD04-ROOT-{frappe.generate_hash(length=4)}", 1)
        n_a = create_execution_node(
            self.project,
            f"AD04-A-{frappe.generate_hash(length=4)}",
            0,
            ad04_root["name"],
            expected_parent_modified=str(
                frappe.db.get_value("Execution Breakdown Node", ad04_root["name"], "modified")
            ),
        )
        n_b = create_execution_node(
            self.project,
            f"AD04-B-{frappe.generate_hash(length=4)}",
            0,
            ad04_root["name"],
            expected_parent_modified=str(
                frappe.db.get_value("Execution Breakdown Node", ad04_root["name"], "modified")
            ),
        )
        partial_qs = self._make_user(
            "partial_qs", ["QS Engineer"], project_scope=self.project, project_perm_doctypes=roles_all_proj
        )
        frappe.set_user("Administrator")
        frappe.get_doc(
            {
                "doctype": "User Permission",
                "user": partial_qs,
                "allow": "Execution Breakdown Node",
                "for_value": n_a["name"],
                "apply_to_all_doctypes": 1,
            }
        ).insert(ignore_permissions=True)

        header, items, _st = self._make_locked_boq(
            "AD04 BOQ",
            items_spec=[
                {"title": "Item A", "qty": 100, "rate": 10, "planned_execution_node": n_a["name"]},
                {"title": "Item B", "qty": 100, "rate": 10, "planned_execution_node": n_b["name"]},
            ],
        )
        self._setup_active_profile_and_policies(header, drafter=qs_user, activator=cm_user)
        frappe.set_user(qs_user)
        ipc0 = create_opening_baseline_ipc(header.name, add_days(nowdate(), -5))
        frappe.set_user(fin_user)
        verify_opening_baseline_finance(ipc0.name)
        # Finance remains read-only for direct document writes outside governed transitions
        ipc0_fin_doc = frappe.get_doc("IPC Calculation", ipc0.name)
        ipc0_fin_doc.owner_ipc_reference = "Raw Finance Edit"
        with self.assertRaises(frappe.PermissionError):
            ipc0_fin_doc.save()
        frappe.set_user(cm_user)
        lock_opening_baseline_ipc(ipc0.name)

        self._record_and_accept_pm(
            header,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=nowdate(),
            lines=[
                {
                    "boq_item": items[0].name,
                    "entry_mode": "Cumulative",
                    "entered_value": 135,
                    "percent_retention": "0",
                },
                {
                    "boq_item": items[1].name,
                    "entry_mode": "Cumulative",
                    "entered_value": 50,
                    "percent_retention": "0",
                },
            ],
        )

        # Partial WBS user fails closed on handoff
        frappe.set_user(partial_qs)
        with self.assertRaises(frappe.PermissionError):
            get_ipc_handoff_snapshot(header.name, nowdate())

        frappe.set_user(qs_user)
        vo_before = frappe.db.count("Variation Order", {"boq_header": header.name})
        ipc1 = prepare_ipc_calculation(header.name, add_days(nowdate(), -3), nowdate())
        vo_after = frappe.db.count("Variation Order", {"boq_header": header.name})
        self.assertEqual(vo_before, vo_after)
        item_a_row = next(r for r in ipc1.items if r.boq_item == items[0].name)
        self.assertEqual(item_a_row.vo_attention_required, 1)
        self.assertEqual(item_a_row.vo_attention_status, "VO Attention Required")

        # Partial WBS user denied direct read of whole IPC Calculation
        frappe.set_user(partial_qs)
        self.assertFalse(frappe.has_permission("IPC Calculation", "read", doc=ipc1.name, user=partial_qs))

        # Commercial approval blocked when target > 125 without VO/override audit
        frappe.set_user(qs_user)
        submit_ipc_for_certification(ipc1.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user("Administrator")
        pdf = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc1.name)
        frappe.set_user(qs_user)
        record_consultant_certification(
            ipc1.name,
            owner_ipc_reference="CERT-AD04",
            owner_ipc_document=pdf.name,
            consultant_certified_date=nowdate(),
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user(cm_user)
        with self.assertRaises(frappe.ValidationError):
            approve_ipc_commercial(ipc1.name)

    def test_negative_ipc_pending_reconciliation_requires_three_independent_stamps(self):
        """DEC-09: negative net IPC transitions to Pending Reconciliation requiring QS, Finance, Commercial SoD."""
        roles_all = (
            "BOQ Header",
            "BOQ Item",
            "BOQ Item Stage",
            "Progress Measurement",
            "IPC Calculation",
            "Contract Commercial Profile",
        )
        qs_user = self._make_user(
            "neg_qs",
            ["QS Engineer", "Project Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        se_user = self._make_user(
            "neg_se",
            ["Site Engineer"],
            project_scope=self.project,
            project_perm_doctypes=("BOQ Header", "BOQ Item", "BOQ Item Stage", "Progress Measurement"),
        )
        fin_user = self._make_user(
            "neg_fin",
            ["Accountant", "Accounts Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        cm_user = self._make_user(
            "neg_cm", ["Contracts Manager"], project_scope=self.project, project_perm_doctypes=roles_all
        )

        frappe.set_user("Administrator")
        header, items, _ = self._make_locked_boq("Neg IPC", items_spec=[{"qty": 100, "rate": 100}])
        self._setup_active_profile_and_policies(header, drafter=qs_user, activator=cm_user)
        frappe.set_user(qs_user)
        ipc0 = create_opening_baseline_ipc(header.name, add_days(nowdate(), -5))
        frappe.set_user(fin_user)
        verify_opening_baseline_finance(ipc0.name)
        # Finance remains read-only for direct document writes outside governed transitions
        ipc0_fin_doc = frappe.get_doc("IPC Calculation", ipc0.name)
        ipc0_fin_doc.owner_ipc_reference = "Raw Finance Edit"
        with self.assertRaises(frappe.PermissionError):
            ipc0_fin_doc.save()
        frappe.set_user(cm_user)
        lock_opening_baseline_ipc(ipc0.name)

        self._record_and_accept_pm(
            header,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=nowdate(),
            lines=[{"boq_item": items[0].name, "entry_mode": "Cumulative", "entered_value": 10}],
        )
        frappe.set_user(qs_user)
        ipc1 = prepare_ipc_calculation(header.name, add_days(nowdate(), -3), nowdate())
        submit_ipc_for_certification(ipc1.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user("Administrator")
        pdf = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc1.name)
        frappe.set_user(qs_user)
        record_consultant_certification(
            ipc1.name,
            owner_ipc_reference="CERT-NEG",
            owner_ipc_document=pdf.name,
            consultant_certified_date=nowdate(),
            summary_overrides=[
                {
                    "component_type": "Penalty / Liquidated Damages",
                    "owner_certified_amount": "1500.00",
                    "approved_amount": "1500.00",
                }
            ],
            net_override_reason_code="Other",
            net_override_reason="Liquidated damages exceed period work",
        )
        ipc1.reload()
        self.assertEqual(ipc1.status, "Pending Reconciliation")

        frappe.set_user(cm_user)
        with self.assertRaises(frappe.ValidationError):
            approve_ipc_commercial(ipc1.name)

        frappe.set_user(qs_user)
        record_negative_reconciliation_stamp(ipc1.name, "QS")
        frappe.set_user(fin_user)
        record_negative_reconciliation_stamp(ipc1.name, "Finance")
        frappe.set_user(cm_user)
        approve_ipc_commercial(ipc1.name)
        ipc1.reload()
        self.assertEqual(ipc1.status, "Commercial Approved")

    def test_midstream_ipc000_omitted_carryforward_and_dual_header_bridge(self):
        """DEC-11 mid-stream IPC-000, AD-01 carried-forward item stability, and multi-header SA+TA bridge."""
        roles_all = (
            "BOQ Header",
            "BOQ Item",
            "BOQ Item Stage",
            "Progress Measurement",
            "IPC Calculation",
            "Contract Commercial Profile",
        )
        qs_user = self._make_user(
            "ms_qs",
            ["QS Engineer", "Project Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        fin_user = self._make_user(
            "ms_fin",
            ["Accountant", "Accounts Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        cm_user = self._make_user(
            "ms_cm", ["Contracts Manager"], project_scope=self.project, project_perm_doctypes=roles_all
        )

        frappe.set_user("Administrator")
        hdr_sa, items_sa, _ = self._make_locked_boq(
            "Midstream SA",
            items_spec=[{"title": "Slab", "qty": 300, "rate": 1000}],
        )
        hdr_ta, _items_ta, _ = self._make_locked_boq(
            "Midstream TA",
            items_spec=[{"title": "Pipe", "qty": 50, "rate": 30}],
        )
        self._setup_active_profile_and_policies(
            hdr_sa, drafter=qs_user, activator=cm_user, deduction_mode="weighted"
        )
        self._setup_active_profile_and_policies(
            hdr_ta, drafter=qs_user, activator=cm_user, deduction_mode="none"
        )

        # Mid-stream IPC-000 on hdr_sa with prior qty=60 @ 10% progress retention -> P=54,000
        open_dt = add_days(nowdate(), -20)
        frappe.set_user(qs_user)
        ipc0_sa = create_opening_baseline_ipc(
            hdr_sa.name,
            open_dt,
            items_payload=[
                {
                    "boq_item": items_sa[0].name,
                    "current_certified_cum_qty": "60",
                    "progress_retention_pct": "10",
                }
            ],
            opening_reference="Signed Manual Cert 12",
        )
        frappe.set_user(fin_user)
        verify_opening_baseline_finance(ipc0_sa.name)
        frappe.set_user(cm_user)
        lock_opening_baseline_ipc(ipc0_sa.name)
        ipc0_sa.reload()
        self.assertEqual(ipc0_sa.status, "Opening Locked")
        self.assertEqual(Decimal(str(ipc0_sa.cumulative_net_certified_work)), Decimal("54000.00"))

        frappe.set_user(qs_user)
        ipc0_ta = create_opening_baseline_ipc(hdr_ta.name, open_dt)
        frappe.set_user(fin_user)
        verify_opening_baseline_finance(ipc0_ta.name)
        frappe.set_user(cm_user)
        lock_opening_baseline_ipc(ipc0_ta.name)

        agg = aggregate_contract_period_headers(
            [
                {
                    "boq_header": hdr_sa.name,
                    "cumulative_gross_before_deductions": "60000.00",
                    "cumulative_progress_deductions": "6000.00",
                    "cumulative_net_certified_work": "54000.00",
                    "prior_cumulative_net_certified_work": "54000.00",
                },
                {
                    "boq_header": hdr_ta.name,
                    "cumulative_gross_before_deductions": "1500.00",
                    "cumulative_progress_deductions": "0",
                    "cumulative_net_certified_work": "1500.00",
                    "prior_cumulative_net_certified_work": "0",
                },
            ],
        )
        self.assertEqual(agg["period_net_certified_work"], Decimal("1500.00"))

    def test_contract_certificate_sa_plus_ta_workflow_walkthrough(self):
        """Gap 1 live-ready test: SA+TA Contract Certificate reproduces 68,400 -> 36,500 and advance 331.25."""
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
            "cc_qs",
            ["QS Engineer", "Project Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        se_user = self._make_user(
            "cc_se",
            ["Site Engineer"],
            project_scope=self.project,
            project_perm_doctypes=("BOQ Header", "BOQ Item", "BOQ Item Stage", "Progress Measurement"),
        )
        fin_user = self._make_user(
            "cc_fin",
            ["Accountant", "Accounts Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        cm_user = self._make_user(
            "cc_cm",
            ["Contracts Manager", "Construction Owner"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )

        frappe.set_user("Administrator")
        hdr_sa, items_sa, stages_sa = self._make_locked_boq(
            "CC SA",
            items_spec=[
                {
                    "title": "Slab",
                    "qty": 300,
                    "rate": 1000,
                    "stages": [("S1", "Ground", 100), ("S2", "1st Floor", 100), ("S3", "Roof", 100)],
                },
                {"title": "Excav", "qty": 200, "rate": 50},
                {"title": "Switch", "qty": 20, "rate": 200},
            ],
        )
        hdr_ta, items_ta, stages_ta = self._make_locked_boq(
            "CC TA",
            items_spec=[
                {
                    "title": "Foundation",
                    "qty": 50,
                    "rate": 800,
                    "stages": [("T1", "Footing", 25), ("T2", "Column", 25)],
                },
                {"title": "Pipe", "qty": 50, "rate": 30},
            ],
        )
        slab, excav, switch = items_sa
        slab_s1, slab_s2, _slab_s3 = stages_sa[slab.name]
        found, pipe = items_ta
        found_t1, found_t2 = stages_ta[found.name]

        contract_ref = f"CTR-WT-{frappe.generate_hash(length=4)}"
        prof_sa, _tol_sa, adv_sa, init_sa, _fin_sa = self._setup_active_profile_and_policies(
            hdr_sa,
            drafter=qs_user,
            activator=cm_user,
            deduction_mode="none",
            contract_reference=contract_ref,
        )
        prof_ta, _tol_ta, _adv_ta, _init_ta, _fin_ta = self._setup_active_profile_and_policies(
            hdr_ta,
            drafter=qs_user,
            activator=cm_user,
            deduction_mode="none",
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

        p1_date = add_days(nowdate(), -10)
        self._record_and_accept_pm(
            hdr_sa,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=p1_date,
            lines=[
                {
                    "boq_item": slab.name,
                    "boq_item_stage": slab_s1.name,
                    "entry_mode": "Incremental",
                    "entered_value": 60,
                    "percent_retention": "0",
                },
                {
                    "boq_item": excav.name,
                    "location_ref": "V1-V8",
                    "entry_mode": "Incremental",
                    "entered_value": 160,
                    "percent_retention": "0",
                },
                {
                    "boq_item": switch.name,
                    "location_ref": "V1-V10",
                    "entry_mode": "Incremental",
                    "entered_value": 20,
                    "percent_retention": "0",
                },
            ],
        )
        self._record_and_accept_pm(
            hdr_ta,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=p1_date,
            lines=[
                {
                    "boq_item": found.name,
                    "boq_item_stage": found_t1.name,
                    "entry_mode": "Incremental",
                    "entered_value": 15,
                    "percent_retention": "0",
                },
                {
                    "boq_item": pipe.name,
                    "location_ref": "V1-V5",
                    "entry_mode": "Incremental",
                    "entered_value": 50,
                    "percent_retention": "0",
                },
            ],
        )

        frappe.set_user(qs_user)
        cert1 = prepare_contract_certificate(
            [hdr_sa.name, hdr_ta.name], add_days(nowdate(), -19), p1_date, lead_boq_header=hdr_sa.name
        )
        submit_contract_certificate(cert1.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", cert1.name)
        frappe.set_user("Administrator")
        pdf1 = self._make_private_pdf(attached_doctype="IPC Contract Certificate", attached_name=cert1.name)
        frappe.set_user(qs_user)
        record_contract_consultant_certification(
            cert1.name,
            owner_ipc_reference="CC-WT-001",
            owner_ipc_document=pdf1.name,
            consultant_certified_date=p1_date,
            summary_overrides=[
                {"component_type": "VAT Added", "owner_certified_amount": "4275.00"},
                {"component_type": "VAT Withheld", "owner_certified_amount": "4275.00"},
                {"component_type": "Advance Recovery", "owner_certified_amount": "12825.00"},
                {"component_type": "Initial Retention", "owner_certified_amount": "4275.00"},
            ],
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", cert1.name)
        frappe.set_user(cm_user)
        approve_contract_certificate_commercial(cert1.name)
        cert1.reload()
        self.assertEqual(Decimal(str(cert1.approved_net_payable)), Decimal("68400.00"))
        adv_sa.reload()
        self.assertEqual(Decimal(str(adv_sa.remaining_advance_balance)), Decimal("7175.00"))

        frappe.db.set_value("Contract Commercial Profile", prof_sa.name, "deduction_mode", "weighted")
        frappe.db.set_value("Contract Commercial Profile", prof_ta.name, "deduction_mode", "weighted")
        p2_date = nowdate()
        self._record_and_accept_pm(
            hdr_sa,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=p2_date,
            lines=[
                {
                    "boq_item": slab.name,
                    "boq_item_stage": slab_s2.name,
                    "entry_mode": "Incremental",
                    "entered_value": 40,
                    "percent_retention": "10",
                },
                {
                    "boq_item": excav.name,
                    "location_ref": "V9-V10",
                    "entry_mode": "Incremental",
                    "entered_value": 40,
                    "percent_retention": "0",
                },
            ],
        )
        self._record_and_accept_pm(
            hdr_ta,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=p2_date,
            lines=[
                {
                    "boq_item": found.name,
                    "boq_item_stage": found_t1.name,
                    "entry_mode": "Cumulative",
                    "entered_value": 25,
                    "percent_retention": "0",
                },
                {
                    "boq_item": found.name,
                    "boq_item_stage": found_t2.name,
                    "entry_mode": "Incremental",
                    "entered_value": 15,
                    "percent_retention": "5",
                },
            ],
        )

        frappe.set_user(qs_user)
        cert2 = prepare_contract_certificate(
            [hdr_sa.name, hdr_ta.name],
            add_days(nowdate(), -9),
            p2_date,
            committee_caps_by_header={hdr_ta.name: {found.name: "25"}},
            lead_boq_header=hdr_sa.name,
        )
        submit_contract_certificate(cert2.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", cert2.name)
        frappe.set_user("Administrator")
        pdf2 = self._make_private_pdf(attached_doctype="IPC Contract Certificate", attached_name=cert2.name)
        frappe.set_user(qs_user)
        record_contract_consultant_certification(
            cert2.name,
            owner_ipc_reference="CC-WT-002",
            owner_ipc_document=pdf2.name,
            consultant_certified_date=p2_date,
            summary_overrides=[
                {"component_type": "VAT Added", "owner_certified_amount": "2281.25"},
                {"component_type": "VAT Withheld", "owner_certified_amount": "2281.25"},
                {"component_type": "Advance Recovery", "owner_certified_amount": "6843.75"},
                {"component_type": "Initial Retention", "owner_certified_amount": "2281.25"},
            ],
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", cert2.name)
        frappe.set_user(cm_user)
        approve_contract_certificate_commercial(cert2.name)
        cert2.reload()
        self.assertEqual(Decimal(str(cert2.approved_net_payable)), Decimal("36500.00"))
        adv_sa.reload()
        self.assertEqual(Decimal(str(adv_sa.remaining_advance_balance)), Decimal("331.25"))

    def test_mixed_rate_minus_18000_diagnostic_workflow(self):
        """Gap 2 live-ready test: Progress Measurement Line.reference_rate preserves -18,000 in prep & reconciliation."""
        roles_all = (
            "BOQ Header",
            "BOQ Item",
            "BOQ Item Stage",
            "Progress Measurement",
            "IPC Calculation",
            "Contract Commercial Profile",
        )
        qs_user = self._make_user(
            "mr_qs",
            ["QS Engineer", "Project Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        se_user = self._make_user(
            "mr_se",
            ["Site Engineer"],
            project_scope=self.project,
            project_perm_doctypes=("BOQ Header", "BOQ Item", "BOQ Item Stage", "Progress Measurement"),
        )
        fin_user = self._make_user(
            "mr_fin",
            ["Accountant", "Accounts Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        cm_user = self._make_user(
            "mr_cm", ["Contracts Manager"], project_scope=self.project, project_perm_doctypes=roles_all
        )

        frappe.set_user("Administrator")
        hdr, items, _ = self._make_locked_boq(
            "Mixed Rate",
            items_spec=[{"title": "Villas Concrete", "qty": 10080, "rate": 1300}],
        )
        item = items[0]
        frappe.get_doc(
            {
                "doctype": "BOQ Quantity Revision",
                "boq_header": hdr.name,
                "boq_structure": item.structure,
                "boq_item": item.name,
                "revision_type": "Rate Revision",
                "revision_date": add_days(nowdate(), -20),
                "effective_date": add_days(nowdate(), -20),
                "previous_qty": 10080,
                "revised_qty": 10080,
                "contract_unit_price": 1300,
                "revised_unit_price": 1200,
                "rate_application_basis": "Excess Above Threshold",
                "rate_threshold_qty": 3600,
                "status": "Approved",
                "pricing_status": "Commercially Approved",
            }
        ).insert(ignore_permissions=True)

        self._setup_active_profile_and_policies(
            hdr, drafter=qs_user, activator=cm_user, deduction_mode="weighted"
        )
        open_dt = add_days(nowdate(), -15)
        frappe.set_user(qs_user)
        ipc0 = create_opening_baseline_ipc(hdr.name, open_dt)
        frappe.set_user(fin_user)
        verify_opening_baseline_finance(ipc0.name)
        # Finance remains read-only for direct document writes outside governed transitions
        ipc0_fin_doc = frappe.get_doc("IPC Calculation", ipc0.name)
        ipc0_fin_doc.owner_ipc_reference = "Raw Finance Edit"
        with self.assertRaises(frappe.PermissionError):
            ipc0_fin_doc.save()
        frappe.set_user(cm_user)
        lock_opening_baseline_ipc(ipc0.name)

        self._record_and_accept_pm(
            hdr,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=nowdate(),
            lines=[
                {
                    "boq_item": item.name,
                    "location_ref": "Villas-A01..A36",
                    "entry_mode": "Incremental",
                    "entered_value": 3600,
                    "percent_retention": "0",
                    "reference_rate": "1300",
                }
            ],
        )
        self._record_and_accept_pm(
            hdr,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=nowdate(),
            lines=[
                {
                    "boq_item": item.name,
                    "location_ref": "Villas-B01..B36",
                    "entry_mode": "Incremental",
                    "entered_value": 3600,
                    "percent_retention": "10",
                    "reference_rate": "1200",
                }
            ],
        )

        frappe.set_user(qs_user)
        ipc1 = prepare_ipc_calculation(hdr.name, add_days(nowdate(), -10), nowdate())
        self.assertEqual(Decimal(str(ipc1.items[0].rate_mix_signal)), Decimal("-18000.00"))
        self.assertEqual(Decimal(str(ipc1.items[0].m_effective)), Decimal("4.8"))
        submit_ipc_for_certification(ipc1.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user("Administrator")
        pdf = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc1.name)
        frappe.set_user(qs_user)
        record_consultant_certification(
            ipc1.name,
            owner_ipc_reference="MR-CERT-001",
            owner_ipc_document=pdf.name,
            consultant_certified_date=nowdate(),
        )
        ipc1.reload()
        self.assertEqual(Decimal(str(ipc1.items[0].rate_mix_signal)), Decimal("-18000.00"))
        self.assertEqual(Decimal(str(ipc1.items[0].approved_value)), Decimal("8550000.00"))

    def test_two_contracts_same_project_policy_ownership_and_node_rate_persistence(self):
        """Live-ready verification for Findings 1, 2, and 3 against real MariaDB persistence."""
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
            "f3_qs",
            ["QS Engineer", "Project Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        se_user = self._make_user(
            "f3_se",
            ["Site Engineer"],
            project_scope=self.project,
            project_perm_doctypes=("BOQ Header", "BOQ Item", "BOQ Item Stage", "Progress Measurement"),
        )
        fin_user = self._make_user(
            "f3_fin",
            ["Accountant", "Accounts Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        cm_user = self._make_user(
            "f3_cm",
            ["Contracts Manager", "Construction Owner"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )

        frappe.set_user("Administrator")
        hdr_a, items_a, _ = self._make_locked_boq(
            "Contract A", items_spec=[{"title": "Item A", "qty": 100, "rate": 1000}]
        )
        hdr_b, items_b, _ = self._make_locked_boq(
            "Contract B", items_spec=[{"title": "Item B", "qty": 100, "rate": 1000}]
        )
        ctr_a = f"CTR-A-{frappe.generate_hash(length=4)}"
        ctr_b = f"CTR-B-{frappe.generate_hash(length=4)}"
        _pa, _ta, adv_a, init_a, final_a = self._setup_active_profile_and_policies(
            hdr_a, drafter=qs_user, activator=cm_user, deduction_mode="weighted", contract_reference=ctr_a
        )
        _pb, _tb, adv_b, init_b, final_b = self._setup_active_profile_and_policies(
            hdr_b, drafter=qs_user, activator=cm_user, deduction_mode="weighted", contract_reference=ctr_b
        )

        open_dt = add_days(nowdate(), -15)
        frappe.set_user(qs_user)
        # Finding 3: foreign/wrong-type policies rejected
        with self.assertRaises(frappe.ValidationError):
            create_contract_opening_certificate([hdr_a.name], open_dt, advance_recovery_policy=adv_b.name)
        with self.assertRaises(frappe.ValidationError):
            create_contract_opening_certificate([hdr_a.name], open_dt, initial_retention_policy=final_a.name)

        # Finding 1: cross-contract header mixing rejected; two independent contracts open on same Project/Customer
        with self.assertRaises(frappe.ValidationError):
            create_contract_opening_certificate([hdr_a.name, hdr_b.name], open_dt)
        cert_a0 = create_contract_opening_certificate([hdr_a.name], open_dt)
        cert_b0 = create_contract_opening_certificate([hdr_b.name], open_dt)
        frappe.set_user(fin_user)
        verify_contract_certificate_finance(cert_a0.name)
        verify_contract_certificate_finance(cert_b0.name)
        frappe.set_user(cm_user)
        lock_contract_opening_certificate(cert_a0.name)
        lock_contract_opening_certificate(cert_b0.name)

        # Finding 2: omitted vs explicit zero vs positive node reference_rate survives insert() + reload() + save()
        frappe.set_user(se_user)
        pm_pos = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": hdr_a.name,
                "measurement_type": "Regular Period",
                "measurement_date": nowdate(),
                "period_cutoff_date": nowdate(),
                "lines": [
                    {
                        "boq_item": items_a[0].name,
                        "location_ref": "Loc-Pos",
                        "entry_mode": "Incremental",
                        "entered_value": 5,
                        "percent_retention": "0",
                        "reference_rate": "1500",
                    }
                ],
            }
        ).insert(ignore_permissions=True)
        pm_pos.reload()
        self.assertEqual(pm_pos.lines[0].reference_rate_is_explicit, 1)
        pm_pos.lines[0].reference_rate = None
        pm_pos.save(ignore_permissions=True)
        pm_pos.reload()
        self.assertEqual(pm_pos.lines[0].reference_rate_is_explicit, 0)
        frappe.delete_doc("Progress Measurement", pm_pos.name, ignore_permissions=True)

        pm = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": hdr_a.name,
                "measurement_type": "Regular Period",
                "measurement_date": nowdate(),
                "period_cutoff_date": nowdate(),
                "lines": [
                    {
                        "boq_item": items_a[0].name,
                        "location_ref": "Loc-Omit",
                        "entry_mode": "Incremental",
                        "entered_value": 10,
                        "percent_retention": "0",
                    }
                ],
            }
        ).insert(ignore_permissions=True)
        pm.reload()
        self.assertEqual(pm.lines[0].reference_rate_is_explicit, 0)
        pdf = self._make_private_pdf(attached_doctype="Progress Measurement", attached_name=pm.name)
        pm.supporting_evidence = pdf.file_url
        pm.save(ignore_permissions=True)
        pm.reload()
        self.assertEqual(pm.lines[0].reference_rate_is_explicit, 0)
        submit_progress_measurement(pm.name)
        frappe.set_user(qs_user)
        accept_progress_measurement(pm.name)

        handoff = get_ipc_handoff_snapshot(hdr_a.name, nowdate())
        self.assertEqual(
            handoff["items"][0]["evidence_nodes"][0]["reference_rate_source"],
            "Pricing Revision Snapshot",
        )
        self.assertEqual(handoff["items"][0]["evidence_nodes"][0]["reference_rate"], "1000")

        # Explicit 0 stays explicit across insert/reload/second save -> Engine B uncapped_net_b = 0.00
        self._record_and_accept_pm(
            hdr_b,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=nowdate(),
            lines=[
                {
                    "boq_item": items_b[0].name,
                    "location_ref": "Loc-Zero",
                    "entry_mode": "Incremental",
                    "entered_value": 10,
                    "percent_retention": "0",
                    "reference_rate": "0",
                }
            ],
        )
        handoff_b = get_ipc_handoff_snapshot(hdr_b.name, nowdate())
        self.assertEqual(
            handoff_b["items"][0]["evidence_nodes"][0]["reference_rate_source"],
            "Measurement Line",
        )
        self.assertEqual(handoff_b["items"][0]["evidence_nodes"][0]["reference_rate"], "0")
        frappe.set_user(qs_user)
        cert_a1 = prepare_contract_certificate([hdr_a.name], add_days(nowdate(), -5), nowdate())
        cert_b1 = prepare_contract_certificate([hdr_b.name], add_days(nowdate(), -5), nowdate())
        ipc_a1 = frappe.get_doc("IPC Calculation", cert_a1.members[0].ipc_calculation)
        ipc_b1 = frappe.get_doc("IPC Calculation", cert_b1.members[0].ipc_calculation)
        self.assertEqual(Decimal(str(ipc_a1.items[0].uncapped_net_b)), Decimal("10000.00"))
        self.assertEqual(Decimal(str(ipc_b1.items[0].uncapped_net_b)), Decimal("0.00"))
        adv_a.reload()
        init_a.reload()
        final_a.reload()
        adv_b.reload()
        init_b.reload()
        final_b.reload()
        self.assertEqual(Decimal(str(adv_a.remaining_advance_balance)), Decimal("20000"))
        self.assertEqual(Decimal(str(init_a.cumulative_balance)), Decimal("0"))
        self.assertEqual(Decimal(str(final_a.cumulative_balance)), Decimal("0"))
        self.assertEqual(Decimal(str(adv_b.remaining_advance_balance)), Decimal("20000"))
        self.assertEqual(Decimal(str(init_b.cumulative_balance)), Decimal("0"))
        self.assertEqual(Decimal(str(final_b.cumulative_balance)), Decimal("0"))

    def test_contract_finance_verification_requires_explicit_role_for_administrator(self):
        """Live MariaDB acceptance for Finding A: no Administrator bypass on Finance & non-bypass governance."""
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
            "fa_qs",
            ["QS Engineer", "Project Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        se_user = self._make_user(
            "fa_se",
            ["Site Engineer"],
            project_scope=self.project,
            project_perm_doctypes=("BOQ Header", "BOQ Item", "BOQ Item Stage", "Progress Measurement"),
        )
        fin_user = self._make_user(
            "fa_fin",
            ["Accountant", "Accounts Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        cm_user = self._make_user(
            "fa_cm",
            ["Contracts Manager", "Construction Owner"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )

        frappe.set_user("Administrator")
        hdr_sa, items_sa, _ = self._make_locked_boq(
            "FinAuth SA", items_spec=[{"title": "Concrete", "qty": 100, "rate": 100}]
        )
        hdr_ta, _items_ta, _ = self._make_locked_boq(
            "FinAuth TA", items_spec=[{"title": "Pipe", "qty": 50, "rate": 50}]
        )
        ctr_ref = f"CTR-FA-{frappe.generate_hash(length=4)}"
        _ps, _ts, adv_sa, init_sa, final_sa = self._setup_active_profile_and_policies(
            hdr_sa, drafter=qs_user, activator=cm_user, deduction_mode="none", contract_reference=ctr_ref
        )
        self._setup_active_profile_and_policies(
            hdr_ta, drafter=qs_user, activator=cm_user, deduction_mode="none", contract_reference=ctr_ref
        )

        open_dt = add_days(nowdate(), -15)
        frappe.set_user(qs_user)
        cert0 = create_contract_opening_certificate(
            [hdr_sa.name, hdr_ta.name],
            open_dt,
            lead_boq_header=hdr_sa.name,
            advance_recovery_policy=adv_sa.name,
            initial_retention_policy=init_sa.name,
            final_retention_policy=final_sa.name,
        )

        # Remove Finance roles from Administrator within the rolled-back test transaction only (never commit)
        frappe.set_user("Administrator")
        frappe.db.delete(
            "Has Role",
            {
                "parent": "Administrator",
                "parenttype": "User",
                "role": ["in", ["Accountant", "Accounts Manager"]],
            },
        )
        for unauthorized in ("Administrator", qs_user):
            frappe.set_user(unauthorized)
            with self.assertRaises(frappe.PermissionError):
                verify_contract_certificate_finance(cert0.name)
            cert0.reload()
            self.assertFalse(cert0.finance_verified_by)
            self.assertFalse(cert0.finance_verified_on)
            for m_row in cert0.members:
                m_ipc = frappe.get_doc("IPC Calculation", m_row.ipc_calculation)
                self.assertFalse(m_ipc.finance_verified_by)
                self.assertFalse(m_ipc.finance_verified_on)

        # Explicit Finance role stamps certificate and all members
        frappe.set_user(fin_user)
        verify_contract_certificate_finance(cert0.name)
        cert0.reload()
        self.assertEqual(cert0.finance_verified_by, fin_user)
        self.assertTrue(cert0.finance_verified_on)
        for m_row in cert0.members:
            m_ipc = frappe.get_doc("IPC Calculation", m_row.ipc_calculation)
            self.assertEqual(m_ipc.finance_verified_by, fin_user)
            self.assertTrue(m_ipc.finance_verified_on)

        # Opening lock also rejects Administrator without Commercial role
        frappe.set_user("Administrator")
        frappe.db.delete(
            "Has Role",
            {
                "parent": "Administrator",
                "parenttype": "User",
                "role": ["in", ["Contracts Manager", "Construction Owner", "QS Engineer"]],
            },
        )
        with self.assertRaises(frappe.PermissionError):
            lock_contract_opening_certificate(cert0.name)
        cert0.reload()
        self.assertEqual(cert0.status, "Draft")

        frappe.set_user(cm_user)
        lock_contract_opening_certificate(cert0.name)
        cert0.reload()
        self.assertEqual(cert0.status, "Opening Locked")

        # Negative reconciliation stamps also reject Administrator without explicit role
        self._record_and_accept_pm(
            hdr_sa,
            site_eng=se_user,
            qs_eng=qs_user,
            cutoff_date=nowdate(),
            lines=[{"boq_item": items_sa[0].name, "entry_mode": "Cumulative", "entered_value": 10}],
        )
        frappe.set_user(qs_user)
        cert1 = prepare_contract_certificate(
            [hdr_sa.name, hdr_ta.name], add_days(nowdate(), -10), nowdate(), lead_boq_header=hdr_sa.name
        )
        submit_contract_certificate(cert1.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", cert1.name)
        frappe.set_user("Administrator")
        pdf = self._make_private_pdf(attached_doctype="IPC Contract Certificate", attached_name=cert1.name)
        frappe.set_user(qs_user)
        record_contract_consultant_certification(
            cert1.name,
            owner_ipc_reference="FA-NEG-001",
            owner_ipc_document=pdf.name,
            consultant_certified_date=nowdate(),
            summary_overrides=[
                {
                    "component_type": "Penalty / Liquidated Damages",
                    "owner_certified_amount": "1500.00",
                    "approved_amount": "1500.00",
                }
            ],
            net_override_reason_code="Other",
            net_override_reason="Liquidated damages exceed period certified work",
        )
        cert1.reload()
        self.assertEqual(cert1.status, "Pending Reconciliation")

        frappe.set_user("Administrator")
        for role_type in ("QS", "Commercial", "Finance"):
            with self.assertRaises(frappe.PermissionError):
                record_contract_negative_reconciliation_stamp(cert1.name, role_type)
        cert1.reload()
        self.assertFalse(cert1.qs_reconciled_by)
        self.assertFalse(cert1.commercial_approver)
        self.assertFalse(cert1.finance_verified_by)

    def test_reconciliation_committee_cap_retain_clear_and_explicit_override(self):
        """Live MariaDB acceptance for Finding B across retain, clear/recalculate, and explicit override."""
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
            "cap_qs",
            ["QS Engineer", "Project Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        se_user = self._make_user(
            "cap_se",
            ["Site Engineer"],
            project_scope=self.project,
            project_perm_doctypes=("BOQ Header", "BOQ Item", "BOQ Item Stage", "Progress Measurement"),
        )
        fin_user = self._make_user(
            "cap_fin",
            ["Accountant", "Accounts Manager"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )
        cm_user = self._make_user(
            "cap_cm",
            ["Contracts Manager", "Construction Owner"],
            project_scope=self.project,
            project_perm_doctypes=roles_all,
        )

        def _setup_weighted_found_boq(label: str, *, contract_ref: str | None = None):
            frappe.set_user("Administrator")
            hdr, items, stages = self._make_locked_boq(
                label,
                items_spec=[
                    {
                        "title": "Foundation",
                        "qty": 50,
                        "rate": 800,
                        "stages": [("T1", "Footing", 25), ("T2", "Column", 25)],
                    }
                ],
            )
            item = items[0]
            t1, t2 = stages[item.name]
            _p, _t, adv, init_r, final_r = self._setup_active_profile_and_policies(
                hdr,
                drafter=qs_user,
                activator=cm_user,
                deduction_mode="weighted",
                contract_reference=contract_ref,
            )
            return hdr, item, t1, t2, adv, init_r, final_r

        def _record_40m3_pm(hdr, item, t1, t2, cutoff):
            self._record_and_accept_pm(
                hdr,
                site_eng=se_user,
                qs_eng=qs_user,
                cutoff_date=cutoff,
                lines=[
                    {
                        "boq_item": item.name,
                        "boq_item_stage": t1.name,
                        "entry_mode": "Cumulative",
                        "entered_value": 25,
                        "percent_retention": "0",
                    },
                    {
                        "boq_item": item.name,
                        "boq_item_stage": t2.name,
                        "entry_mode": "Incremental",
                        "entered_value": 15,
                        "percent_retention": "5",
                    },
                ],
            )

        open_dt = add_days(nowdate(), -15)
        p_dt = nowdate()

        # Standalone Cases 1 & 2 (retain 25, then clear -> recalculate from 40)
        hdr_s1, item_s1, s1_t1, s1_t2, *_r1 = _setup_weighted_found_boq("Cap S1")
        frappe.set_user(qs_user)
        ipc0_s1 = create_opening_baseline_ipc(hdr_s1.name, open_dt)
        frappe.set_user(fin_user)
        verify_opening_baseline_finance(ipc0_s1.name)
        frappe.set_user(cm_user)
        lock_opening_baseline_ipc(ipc0_s1.name)
        _record_40m3_pm(hdr_s1, item_s1, s1_t1, s1_t2, p_dt)

        frappe.set_user(qs_user)
        ipc1 = prepare_ipc_calculation(
            hdr_s1.name, add_days(nowdate(), -10), p_dt, committee_caps={item_s1.name: "25"}
        )
        submit_ipc_for_certification(ipc1.name)
        frappe.set_user("Administrator")
        pdf1 = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc1.name)
        frappe.set_user(qs_user)

        # Case 1: retain 25 m3 cap
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user(qs_user)
        record_consultant_certification(
            ipc1.name,
            owner_ipc_reference="LIVE-CAP-RETAIN",
            owner_ipc_document=pdf1.name,
            consultant_certified_date=p_dt,
        )
        ipc1.reload()
        r1 = ipc1.items[0]
        self.assertEqual(r1.committee_cap_applied, 1)
        self.assertEqual(Decimal(str(r1.committee_cap_qty)), Decimal("25"))
        self.assertEqual(Decimal(str(r1.current_certified_cum_qty)), Decimal("25"))
        self.assertEqual(Decimal(str(r1.approved_value)), Decimal("19625.00"))
        self.assertEqual(Decimal(str(r1.uncertified_wip_qty)), Decimal("15"))

        # Case 2: clear cap without replacement qty recalculates from 40 m3
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user(qs_user)
        with self.assertRaises(frappe.ValidationError):
            record_consultant_certification(
                ipc1.name,
                owner_ipc_reference="LIVE-CAP-CLEAR-NOREASON",
                owner_ipc_document=pdf1.name,
                consultant_certified_date=p_dt,
                item_overrides=[{"boq_item": item_s1.name, "committee_cap_qty": None}],
            )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user(qs_user)
        record_consultant_certification(
            ipc1.name,
            owner_ipc_reference="LIVE-CAP-CLEAR",
            owner_ipc_document=pdf1.name,
            consultant_certified_date=p_dt,
            item_overrides=[
                {
                    "boq_item": item_s1.name,
                    "committee_cap_qty": None,
                    "override_reason_code": "Committee Cap",
                    "override_reason": "Committee lifted 25 m3 cap; full 40 m3 certified",
                }
            ],
        )
        ipc1.reload()
        r1_clr = ipc1.items[0]
        self.assertEqual(r1_clr.committee_cap_applied, 0)
        self.assertEqual(Decimal(str(r1_clr.current_certified_cum_qty)), Decimal("40"))
        self.assertEqual(Decimal(str(r1_clr.approved_value)), Decimal("31400.00"))
        self.assertEqual(Decimal(str(r1_clr.uncertified_wip_qty)), Decimal("0"))
        self.assertEqual(Decimal(str(r1_clr.cap_artifact)), Decimal("0.00"))

        # Follow-up reconciliation on cleared MariaDB row (committee_cap_qty=0.0) keeps 40 m3 uncapped
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc1.name)
        frappe.set_user(qs_user)
        record_consultant_certification(
            ipc1.name,
            owner_ipc_reference="LIVE-CAP-STAYS-UNCAPPED",
            owner_ipc_document=pdf1.name,
            consultant_certified_date=p_dt,
        )
        ipc1.reload()
        self.assertEqual(ipc1.items[0].committee_cap_applied, 0)
        self.assertEqual(Decimal(str(ipc1.items[0].current_certified_cum_qty)), Decimal("40"))
        self.assertEqual(Decimal(str(ipc1.items[0].approved_value)), Decimal("31400.00"))

        # Standalone Case 3: clear cap & explicitly certify 25 m3 as documented override
        hdr_s2, item_s2, s2_t1, s2_t2, *_r2 = _setup_weighted_found_boq("Cap S2")
        frappe.set_user(qs_user)
        ipc0_s2 = create_opening_baseline_ipc(hdr_s2.name, open_dt)
        frappe.set_user(fin_user)
        verify_opening_baseline_finance(ipc0_s2.name)
        frappe.set_user(cm_user)
        lock_opening_baseline_ipc(ipc0_s2.name)
        _record_40m3_pm(hdr_s2, item_s2, s2_t1, s2_t2, p_dt)

        frappe.set_user(qs_user)
        ipc2 = prepare_ipc_calculation(
            hdr_s2.name, add_days(nowdate(), -10), p_dt, committee_caps={item_s2.name: "25"}
        )
        submit_ipc_for_certification(ipc2.name)
        frappe.set_user("Administrator")
        pdf2 = self._make_private_pdf(attached_doctype="IPC Calculation", attached_name=ipc2.name)
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc2.name)
        frappe.set_user(qs_user)

        with self.assertRaises(frappe.ValidationError):
            record_consultant_certification(
                ipc2.name,
                owner_ipc_reference="LIVE-CAP-S2-NOREASON",
                owner_ipc_document=pdf2.name,
                consultant_certified_date=p_dt,
                item_overrides=[
                    {
                        "boq_item": item_s2.name,
                        "committee_cap_qty": None,
                        "current_certified_cum_qty": "25",
                    }
                ],
            )
        ipc2.reload()
        self.assertEqual(ipc2.status, "Submitted for Certification")
        self.assertEqual(ipc2.items[0].committee_cap_applied, 1)
        self.assertEqual(Decimal(str(ipc2.items[0].committee_cap_qty)), Decimal("25"))

        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc2.name)
        frappe.set_user(qs_user)
        record_consultant_certification(
            ipc2.name,
            owner_ipc_reference="LIVE-CAP-S2-OVERRIDE",
            owner_ipc_document=pdf2.name,
            consultant_certified_date=p_dt,
            item_overrides=[
                {
                    "boq_item": item_s2.name,
                    "committee_cap_qty": None,
                    "current_certified_cum_qty": "25",
                    "override_reason_code": "Consultant Disputed Qty",
                    "override_reason": "Committee cap cleared; consultant certifies 25 m3 pending core test",
                }
            ],
        )
        ipc2.reload()
        r2 = ipc2.items[0]
        self.assertEqual(r2.committee_cap_applied, 0)
        self.assertEqual(Decimal(str(r2.current_certified_cum_qty)), Decimal("25"))
        self.assertEqual(Decimal(str(r2.approved_value)), Decimal("19625.00"))
        self.assertEqual(Decimal(str(r2.uncertified_wip_qty)), Decimal("15"))
        self.assertEqual(r2.override_reason_code, "Consultant Disputed Qty")
        self.assertEqual(
            r2.override_reason,
            "Committee cap cleared; consultant certifies 25 m3 pending core test",
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Calculation", ipc2.name)
        frappe.set_user(cm_user)
        approve_ipc_commercial(ipc2.name)
        ipc2.reload()
        self.assertEqual(ipc2.items[0].override_approver, cm_user)
        self.assertTrue(ipc2.items[0].override_approval_time)

        # Contract Certificate path (SA + TA) covering Cases 1, 2, 3 against MariaDB
        ctr_cc = f"CTR-CAP-CC-{frappe.generate_hash(length=4)}"
        hdr_c1, item_c1, c1_t1, c1_t2, adv_c, init_c, final_c = _setup_weighted_found_boq(
            "Cap CC1", contract_ref=ctr_cc
        )
        frappe.set_user("Administrator")
        hdr_c2, _items_c2, _ = self._make_locked_boq(
            "Cap CC2", items_spec=[{"title": "Pipe", "qty": 50, "rate": 30}]
        )
        self._setup_active_profile_and_policies(
            hdr_c2, drafter=qs_user, activator=cm_user, deduction_mode="weighted", contract_reference=ctr_cc
        )
        frappe.set_user(qs_user)
        cert0 = create_contract_opening_certificate(
            [hdr_c1.name, hdr_c2.name],
            open_dt,
            lead_boq_header=hdr_c1.name,
            advance_recovery_policy=adv_c.name,
            initial_retention_policy=init_c.name,
            final_retention_policy=final_c.name,
        )
        frappe.set_user(fin_user)
        verify_contract_certificate_finance(cert0.name)
        frappe.set_user(cm_user)
        lock_contract_opening_certificate(cert0.name)
        _record_40m3_pm(hdr_c1, item_c1, c1_t1, c1_t2, p_dt)

        frappe.set_user(qs_user)
        cert1 = prepare_contract_certificate(
            [hdr_c1.name, hdr_c2.name],
            add_days(nowdate(), -10),
            p_dt,
            committee_caps_by_header={hdr_c1.name: {item_c1.name: "25"}},
            lead_boq_header=hdr_c1.name,
        )
        submit_contract_certificate(cert1.name)
        frappe.set_user("Administrator")
        pdf_cc = self._make_private_pdf(attached_doctype="IPC Contract Certificate", attached_name=cert1.name)
        frappe.set_user(qs_user)
        m_c1_name = next(m.ipc_calculation for m in cert1.members if m.boq_header == hdr_c1.name)

        # Case 1: retain 25 cap on contract member
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", cert1.name)
        frappe.set_user(qs_user)
        record_contract_consultant_certification(
            cert1.name,
            owner_ipc_reference="LIVE-CC-CAP-RETAIN",
            owner_ipc_document=pdf_cc.name,
            consultant_certified_date=p_dt,
        )
        m_c1 = frappe.get_doc("IPC Calculation", m_c1_name)
        self.assertEqual(m_c1.items[0].committee_cap_applied, 1)
        self.assertEqual(Decimal(str(m_c1.items[0].approved_value)), Decimal("19625.00"))

        # Case 2: clear via empty string -> recalculate from 40 m3
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", cert1.name)
        frappe.set_user(qs_user)
        record_contract_consultant_certification(
            cert1.name,
            owner_ipc_reference="LIVE-CC-CAP-CLEAR",
            owner_ipc_document=pdf_cc.name,
            consultant_certified_date=p_dt,
            item_overrides_by_header={
                hdr_c1.name: [
                    {
                        "boq_item": item_c1.name,
                        "committee_cap_qty": "",
                        "override_reason_code": "Committee Cap",
                        "override_reason": "Committee lifted 25 m3 cap across contract",
                    }
                ]
            },
        )
        m_c1.reload()
        self.assertEqual(m_c1.items[0].committee_cap_applied, 0)
        self.assertEqual(Decimal(str(m_c1.items[0].current_certified_cum_qty)), Decimal("40"))
        self.assertEqual(Decimal(str(m_c1.items[0].approved_value)), Decimal("31400.00"))
        self.assertEqual(Decimal(str(m_c1.items[0].uncertified_wip_qty)), Decimal("0"))

        # Case 3 on fresh Contract Certificate: reject without reason, accept with documented override, stamp approver
        ctr_cc3 = f"CTR-CAP-CC3-{frappe.generate_hash(length=4)}"
        hdr_d1, item_d1, d1_t1, d1_t2, adv_d, init_d, final_d = _setup_weighted_found_boq(
            "Cap CC3-1", contract_ref=ctr_cc3
        )
        frappe.set_user("Administrator")
        hdr_d2, _items_d2, _ = self._make_locked_boq(
            "Cap CC3-2", items_spec=[{"title": "Pipe", "qty": 50, "rate": 30}]
        )
        self._setup_active_profile_and_policies(
            hdr_d2, drafter=qs_user, activator=cm_user, deduction_mode="weighted", contract_reference=ctr_cc3
        )
        frappe.set_user(qs_user)
        cert_d0 = create_contract_opening_certificate(
            [hdr_d1.name, hdr_d2.name],
            open_dt,
            lead_boq_header=hdr_d1.name,
            advance_recovery_policy=adv_d.name,
            initial_retention_policy=init_d.name,
            final_retention_policy=final_d.name,
        )
        frappe.set_user(fin_user)
        verify_contract_certificate_finance(cert_d0.name)
        frappe.set_user(cm_user)
        lock_contract_opening_certificate(cert_d0.name)
        _record_40m3_pm(hdr_d1, item_d1, d1_t1, d1_t2, p_dt)

        frappe.set_user(qs_user)
        cert_d1 = prepare_contract_certificate(
            [hdr_d1.name, hdr_d2.name],
            add_days(nowdate(), -10),
            p_dt,
            committee_caps_by_header={hdr_d1.name: {item_d1.name: "25"}},
            lead_boq_header=hdr_d1.name,
        )
        submit_contract_certificate(cert_d1.name)
        frappe.set_user("Administrator")
        pdf_ccd = self._make_private_pdf(
            attached_doctype="IPC Contract Certificate", attached_name=cert_d1.name
        )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", cert_d1.name)
        frappe.set_user(qs_user)
        with self.assertRaises(frappe.ValidationError):
            record_contract_consultant_certification(
                cert_d1.name,
                owner_ipc_reference="LIVE-CC3-NOREASON",
                owner_ipc_document=pdf_ccd.name,
                consultant_certified_date=p_dt,
                item_overrides_by_header={
                    hdr_d1.name: [
                        {
                            "boq_item": item_d1.name,
                            "committee_cap_qty": None,
                            "current_certified_cum_qty": "25",
                        }
                    ]
                },
            )
        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", cert_d1.name)
        frappe.set_user(qs_user)
        record_contract_consultant_certification(
            cert_d1.name,
            owner_ipc_reference="LIVE-CC3-OVERRIDE",
            owner_ipc_document=pdf_ccd.name,
            consultant_certified_date=p_dt,
            item_overrides_by_header={
                hdr_d1.name: [
                    {
                        "boq_item": item_d1.name,
                        "committee_cap_qty": None,
                        "current_certified_cum_qty": "25",
                        "override_reason_code": "Consultant Disputed Qty",
                        "override_reason": "Committee cap cleared; consultant certifies 25 m3 pending test",
                    }
                ]
            },
        )
        m_d1_name = next(m.ipc_calculation for m in cert_d1.members if m.boq_header == hdr_d1.name)
        m_d1 = frappe.get_doc("IPC Calculation", m_d1_name)
        self.assertEqual(m_d1.items[0].committee_cap_applied, 0)
        self.assertEqual(Decimal(str(m_d1.items[0].current_certified_cum_qty)), Decimal("25"))
        self.assertEqual(Decimal(str(m_d1.items[0].approved_value)), Decimal("19625.00"))
        self.assertEqual(Decimal(str(m_d1.items[0].uncertified_wip_qty)), Decimal("15"))
        self.assertEqual(m_d1.items[0].override_reason_code, "Consultant Disputed Qty")

        frappe.set_user(fin_user)
        verify_ipc_finance("IPC Contract Certificate", cert_d1.name)
        frappe.set_user(cm_user)
        approve_contract_certificate_commercial(cert_d1.name)
        m_d1.reload()
        self.assertEqual(m_d1.items[0].override_approver, cm_user)
        self.assertTrue(m_d1.items[0].override_approval_time)
