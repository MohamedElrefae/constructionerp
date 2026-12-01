import io
import os
import threading

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt, nowdate

from construction.services.boq_valuation import RATE_BASIS_EXCESS_TENDER
from construction.services.execution_mapping import set_item_planned_execution_node
from construction.services.execution_tree import create_node as create_execution_node
from construction.services.progress_measurement import (
    accept_progress_measurement,
    activate_progress_measurement_ledger,
    get_accepted_target_qty,
    reconcile_and_create_opening_measurements,
    reconcile_ledger_cached_totals,
    reject_progress_measurement,
    submit_progress_measurement,
)
from construction.services.quantity_revisions import create_lock_baseline
from construction.services.stage_plan_revisions import (
    apply_stage_plan_revision,
    prepare_stage_plan_revision_payload,
)
from construction.services.variation_orders import get_revised_boq_rows
from construction.tests.test_boq_helpers import get_or_create_test_project


class TestProgressMeasurement(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        self.project = get_or_create_test_project()
        self.company = frappe.db.get_value("Project", self.project, "company")
        frappe.db.delete("User Scope Context", {"user": "Administrator"})
        self._created_files = []
        self._orig_pm_flag = frappe.db.get_single_value(
            "Construction Settings", "enable_progress_measurement_ledger"
        )
        self._orig_spr_flag = frappe.db.get_single_value(
            "Construction Settings", "enable_stage_plan_revisions"
        )
        frappe.db.set_single_value("Construction Settings", "enable_progress_measurement_ledger", 1)
        frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", 1)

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

    def _make_user(self, prefix, roles, *, project_scope=None, project_qs_perm=None):
        email = f"{prefix}_{frappe.generate_hash(length=6)}@example.com"
        user = frappe.get_doc(
            {
                "doctype": "User",
                "email": email,
                "first_name": prefix,
                "last_name": "Test",
                "enabled": 1,
                "user_type": "System User",
                "send_welcome_email": 0,
                "roles": [{"role": r} for r in roles],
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
        if project_qs_perm:
            frappe.get_doc(
                {
                    "doctype": "User Permission",
                    "user": user.name,
                    "allow": "Project",
                    "for_value": project_qs_perm,
                    "apply_to_all_doctypes": 0,
                    "applicable_for": "Progress Measurement",
                }
            ).insert(ignore_permissions=True)
        return user

    def _make_file(self, *, attached_doctype=None, attached_name=None, is_private=1, owner=None):
        from pypdf import PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(width=72, height=72)
        writer.add_metadata({"/Title": f"PM-{frappe.generate_hash(length=10)}"})
        buf = io.BytesIO()
        writer.write(buf)
        fdoc = frappe.get_doc(
            {
                "doctype": "File",
                "file_name": f"pm_ev_{frappe.generate_hash(length=6)}.pdf",
                "attached_to_doctype": attached_doctype,
                "attached_to_name": attached_name,
                "is_private": is_private,
                "content": buf.getvalue(),
            }
        ).insert(ignore_permissions=True)
        if owner:
            frappe.db.set_value("File", fdoc.name, "owner", owner, update_modified=False)
            fdoc.reload()
        self._created_files.append(fdoc)
        return fdoc

    def _make_floors(self):
        tower = create_execution_node(self.project, f"PM-TWR-{frappe.generate_hash(length=5)}", 1)
        floor_a = create_execution_node(
            self.project,
            f"PM-FLA-{frappe.generate_hash(length=5)}",
            0,
            tower["name"],
            expected_parent_modified=str(
                frappe.db.get_value("Execution Breakdown Node", tower["name"], "modified")
            ),
        )
        floor_b = create_execution_node(
            self.project,
            f"PM-FLB-{frappe.generate_hash(length=5)}",
            0,
            tower["name"],
            expected_parent_modified=str(
                frappe.db.get_value("Execution Breakdown Node", tower["name"], "modified")
            ),
        )
        return tower, floor_a, floor_b

    def _make_locked_boq(
        self,
        title,
        *,
        project=None,
        items_spec=None,
        contract_mode="Government Direct (Indicative BOQ)",
    ):
        proj = project or self.project
        unit = frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos"
        header = frappe.get_doc(
            {
                "doctype": "BOQ Header",
                "title": title,
                "project": proj,
                "status": "Draft",
                "boq_type": "Contract",
                "contract_mode": contract_mode,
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

        created_items = []
        created_stages = {}
        for idx, spec in enumerate(items_spec or [{"qty": 100, "stages": []}], start=1):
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
            item.quantity = spec.get("qty", 100)
            item.unit = unit
            item.contract_unit_price = spec.get("rate", 10)
            item.est_unit_cost = spec.get("rate", 10) * 0.7
            item.factor = 1
            stages_spec = spec.get("stages") or []
            if stages_spec:
                item.has_stages = 1
            item.save(ignore_permissions=True)
            if spec.get("planned_execution_node"):
                item.reload()
                set_item_planned_execution_node(
                    item.name,
                    execution_node=spec["planned_execution_node"],
                    reason="Test fixture initial planned node",
                    expected_modified=str(item.modified),
                )
                item.reload()

            st_list = []
            for st_entry in stages_spec:
                st = frappe.get_doc(
                    {
                        "doctype": "BOQ Item Stage",
                        "boq_item": item.name,
                        "stage_code": st_entry[0],
                        "stage_name": st_entry[1],
                        "planned_qty": st_entry[2],
                        "execution_node": st_entry[3] if len(st_entry) > 3 else None,
                        "measured_executed_qty": 0,
                        "certified_qty": 0,
                        "percent_complete": 0,
                        "stage_status": "Not Started",
                    }
                ).insert(ignore_permissions=True)
                st_list.append(st)
            created_items.append(item)
            created_stages[item.name] = st_list

        for status in ("Pricing", "Frozen", "Locked"):
            header.reload()
            header.status = status
            header.save(ignore_permissions=True)
        create_lock_baseline(header.name)
        header.reload()
        for it in created_items:
            it.reload()
        return header, created_items, created_stages

    def _approve_vo_qty(self, header, item, revised_qty, revised_rate=12):
        vo = frappe.get_doc(
            {
                "doctype": "Variation Order",
                "boq_header": header.name,
                "status": "Draft",
                "lines": [
                    {
                        "line_type": "Quantity Change",
                        "boq_item": item.name,
                        "revised_qty": revised_qty,
                        "revised_unit_price": revised_rate,
                        "rate_application_basis": RATE_BASIS_EXCESS_TENDER,
                        "rate_change_justification": f"VO to {revised_qty}",
                    }
                ],
            }
        ).insert(ignore_permissions=True)
        vo.status = "Submitted"
        vo.save(ignore_permissions=True)
        vo.status = "Approved by Engineer"
        vo.save(ignore_permissions=True)
        pdf = self._make_file(attached_doctype="Variation Order", attached_name=vo.name, is_private=1)
        vo.status = "Approved by Client"
        vo.client_approval_document = pdf.name
        vo.save(ignore_permissions=True)
        item.reload()
        return vo

    def test_p1_q1_qs_authority_and_sod_accept_and_reject(self):
        """P1-Q1: QS Engineer role seeded; PM/Owner/System Manager/Administrator denied without
        explicit QS assignment for that project; SoD blocks self-review on BOTH Accept and Reject
        for every account including Administrator; submitted & terminal records are immutable."""
        self.assertTrue(frappe.db.exists("Role", "QS Engineer"))

        header, items, stages_by_item = self._make_locked_boq(
            "PM P1-Q1 Auth",
            items_spec=[{"qty": 100, "stages": [("S-1", "Stage 1", 100)]}],
        )
        item = items[0]
        stage = stages_by_item[item.name][0]

        other_proj = frappe.get_doc(
            {
                "doctype": "Project",
                "project_name": f"PM-Other-Proj-{frappe.generate_hash(length=5)}",
                "company": self.company,
            }
        ).insert(ignore_permissions=True)

        site_eng = self._make_user(
            "pm_site", ["Site Engineer", "Projects User"], project_scope=self.project
        )
        pm_no_qs = self._make_user(
            "pm_mgr_noqs", ["Project Manager", "Projects User"], project_scope=self.project
        )
        owner_no_qs = self._make_user(
            "pm_owner_noqs", ["Construction Owner", "Projects User"], project_scope=self.project
        )
        sysmgr_no_qs = self._make_user(
            "pm_sys_noqs", ["System Manager", "Projects User"], project_scope=self.project
        )
        qs_wrong_proj = self._make_user(
            "pm_qs_other",
            ["QS Engineer", "Projects User"],
            project_scope=self.project,
            project_qs_perm=other_proj.name,
        )
        qs_proj = self._make_user(
            "pm_qs_auth",
            ["QS Engineer", "Projects User"],
            project_scope=self.project,
            project_qs_perm=self.project,
        )
        pm_with_qs = self._make_user(
            "pm_dual_qs",
            ["Project Manager", "QS Engineer", "Projects User"],
            project_scope=self.project,
            project_qs_perm=self.project,
        )

        # Site Engineer creates a Draft (cannot forge Accepted/Submitted directly)
        frappe.set_user(site_eng.name)
        pm_forged = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": header.name,
                "measurement_type": "Regular Period",
                "measurement_date": nowdate(),
                "period_cutoff_date": nowdate(),
                "status": "Accepted",
                "lines": [
                    {
                        "boq_item": item.name,
                        "boq_item_stage": stage.name,
                        "entry_mode": "Incremental",
                        "entered_value": 10,
                    }
                ],
            }
        )
        with self.assertRaises(frappe.ValidationError):
            pm_forged.insert(ignore_permissions=True)

        pm = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": header.name,
                "measurement_type": "Regular Period",
                "measurement_date": nowdate(),
                "period_cutoff_date": nowdate(),
                "lines": [
                    {
                        "boq_item": item.name,
                        "boq_item_stage": stage.name,
                        "entry_mode": "Incremental",
                        "entered_value": 10,
                    }
                ],
            }
        ).insert()

        # Draft has zero impact on Stage/Item balances
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", stage.name, "measured_executed_qty")), 0.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item", item.name, "quantity_executed")), 0.0)

        sub_res = submit_progress_measurement(pm.name)
        self.assertTrue(sub_res["success"])
        self.assertEqual(sub_res["submitted_by"], site_eng.name)

        # Submitted sheet is frozen against ordinary save AND cannot be deleted
        pm.reload()
        pm.lines[0].entered_value = 99
        with self.assertRaises(frappe.ValidationError):
            pm.save(ignore_permissions=True)
        pm.reload()
        with self.assertRaises(frappe.ValidationError):
            frappe.delete_doc("Progress Measurement", pm.name, ignore_permissions=True)

        # Non-QS privileged roles + wrong-project QS + Administrator without explicit QS assignment are ALL denied
        for denied_user in (
            site_eng.name,  # submitter (SoD)
            pm_no_qs.name,
            owner_no_qs.name,
            sysmgr_no_qs.name,
            qs_wrong_proj.name,
            "Administrator",
        ):
            frappe.set_user(denied_user)
            with self.assertRaises(frappe.PermissionError, msg=f"{denied_user} should be denied Accept"):
                accept_progress_measurement(pm.name)
            with self.assertRaises(frappe.PermissionError, msg=f"{denied_user} should be denied Reject"):
                reject_progress_measurement(pm.name, reason="Unauthorized reject attempt")

        # Project-authorized QS Engineer CAN reject; Rejected has zero balance impact & records reviewer
        frappe.set_user(qs_proj.name)
        rej = reject_progress_measurement(pm.name, reason="Missing pour card")
        self.assertTrue(rej["success"])
        self.assertEqual(rej["qs_reviewed_by"], qs_proj.name)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", stage.name, "measured_executed_qty")), 0.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item", item.name, "quantity_executed")), 0.0)

        # Rejected sheet is terminal: child snapshots immutable & delete blocked
        frappe.set_user("Administrator")
        pm.reload()
        pm.lines[0].previous_accepted_qty = 50
        with self.assertRaises(frappe.ValidationError):
            pm.save(ignore_permissions=True)
        pm.reload()
        with self.assertRaises(frappe.ValidationError):
            frappe.delete_doc("Progress Measurement", pm.name, ignore_permissions=True)

        # Dual-hat PM with QS Engineer + project assignment accepts a fresh sheet submitted by Site Engineer
        frappe.set_user(site_eng.name)
        pm2 = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": header.name,
                "measurement_type": "Regular Period",
                "measurement_date": nowdate(),
                "period_cutoff_date": nowdate(),
                "lines": [
                    {
                        "boq_item": item.name,
                        "boq_item_stage": stage.name,
                        "entry_mode": "Incremental",
                        "entered_value": 10,
                    }
                ],
            }
        ).insert()
        submit_progress_measurement(pm2.name)

        frappe.set_user(pm_with_qs.name)
        acc = accept_progress_measurement(pm2.name)
        self.assertTrue(acc["success"])
        self.assertFalse(acc["already_accepted"])
        self.assertEqual(acc["qs_accepted_by"], pm_with_qs.name)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", stage.name, "measured_executed_qty")), 10.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item", item.name, "quantity_executed")), 10.0)

        # Repeat acceptance is idempotent (no duplicate posting)
        acc_repeat = accept_progress_measurement(pm2.name)
        self.assertTrue(acc_repeat["already_accepted"])
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", stage.name, "measured_executed_qty")), 10.0)

        # Accepted sheet is permanently immutable & undeletable
        frappe.set_user("Administrator")
        pm2.reload()
        pm2.lines[0].period_qty_delta = 999
        with self.assertRaises(frappe.ValidationError):
            pm2.save(ignore_permissions=True)
        pm2.reload()
        with self.assertRaises(frappe.ValidationError):
            frappe.delete_doc("Progress Measurement", pm2.name, ignore_permissions=True)

        # Even Administrator WITH explicit QS role + project assignment cannot self-accept or self-reject
        frappe.get_doc(
            {
                "doctype": "Has Role",
                "parent": "Administrator",
                "parenttype": "User",
                "parentfield": "roles",
                "role": "QS Engineer",
            }
        ).insert(ignore_permissions=True)
        frappe.get_doc(
            {
                "doctype": "User Permission",
                "user": "Administrator",
                "allow": "Project",
                "for_value": self.project,
                "apply_to_all_doctypes": 0,
                "applicable_for": "Progress Measurement",
            }
        ).insert(ignore_permissions=True)
        pm_admin = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": header.name,
                "measurement_type": "Regular Period",
                "measurement_date": nowdate(),
                "period_cutoff_date": nowdate(),
                "lines": [
                    {
                        "boq_item": item.name,
                        "boq_item_stage": stage.name,
                        "entry_mode": "Incremental",
                        "entered_value": 5,
                    }
                ],
            }
        ).insert(ignore_permissions=True)
        submit_progress_measurement(pm_admin.name)
        with self.assertRaises(frappe.PermissionError):
            accept_progress_measurement(pm_admin.name)
        with self.assertRaises(frappe.PermissionError):
            reject_progress_measurement(pm_admin.name, reason="Self-reject blocked")

    def test_staged_and_unstaged_entry_modes_rollups_evidence_and_overscope(self):
        """Covers staged & un-staged items, 3 entry modes, private evidence guard,
        non-blocking measurement during Unallocated Surplus, G-04 get_revised_boq_rows(),
        and whole-item exceeds_approved_scope exposure."""
        _, floor_a, floor_b = self._make_floors()
        header, items, stages_by_item = self._make_locked_boq(
            "PM Staged & Unstaged",
            items_spec=[
                {
                    "title": "Staged Slab",
                    "qty": 100,
                    "stages": [("FL-1", "Floor 1", 60, floor_a["name"]), ("FL-2", "Floor 2", 40, floor_b["name"])],
                },
                {
                    "title": "Unstaged Preliminaries",
                    "qty": 50,
                    "planned_execution_node": floor_a["name"],
                    "stages": [],
                },
            ],
        )
        staged_item, unstaged_item = items[0], items[1]
        st1, st2 = stages_by_item[staged_item.name]

        site_eng = self._make_user("pm_se2", ["Site Engineer", "Projects User"], project_scope=self.project)
        qs_eng = self._make_user(
            "pm_qs2",
            ["QS Engineer", "Projects User"],
            project_scope=self.project,
            project_qs_perm=self.project,
        )

        # Public evidence file rejected; foreign private file rejected; valid private file accepted
        pub_file = self._make_file(attached_doctype="BOQ Header", attached_name=header.name, is_private=0)
        foreign_file = self._make_file(attached_doctype="Project", attached_name=self.project, is_private=1)
        valid_priv = self._make_file(
            attached_doctype="BOQ Header", attached_name=header.name, is_private=1, owner=site_eng.name
        )

        frappe.set_user(site_eng.name)
        # Reject measurement_date > period_cutoff_date
        with self.assertRaises(frappe.ValidationError):
            frappe.get_doc(
                {
                    "doctype": "Progress Measurement",
                    "project": self.project,
                    "boq_header": header.name,
                    "measurement_type": "Regular Period",
                    "measurement_date": add_days(nowdate(), 2),
                    "period_cutoff_date": nowdate(),
                    "lines": [{"boq_item": unstaged_item.name, "entry_mode": "Incremental", "entered_value": 5}],
                }
            ).insert()

        # Reject public file and foreign attached file
        for bad_url, exc_cls in ((pub_file.file_url, frappe.ValidationError), (foreign_file.file_url, frappe.PermissionError)):
            with self.assertRaises(exc_cls):
                frappe.get_doc(
                    {
                        "doctype": "Progress Measurement",
                        "project": self.project,
                        "boq_header": header.name,
                        "measurement_type": "Regular Period",
                        "measurement_date": nowdate(),
                        "period_cutoff_date": nowdate(),
                        "supporting_evidence": bad_url,
                        "lines": [{"boq_item": unstaged_item.name, "entry_mode": "Incremental", "entered_value": 5}],
                    }
                ).insert()

        # Reject blank stage on staged item, and Percent mode on un-staged item
        with self.assertRaises(frappe.ValidationError):
            frappe.get_doc(
                {
                    "doctype": "Progress Measurement",
                    "project": self.project,
                    "boq_header": header.name,
                    "measurement_type": "Regular Period",
                    "measurement_date": nowdate(),
                    "period_cutoff_date": nowdate(),
                    "lines": [{"boq_item": staged_item.name, "entry_mode": "Incremental", "entered_value": 10}],
                }
            ).insert()
        with self.assertRaises(frappe.ValidationError):
            frappe.get_doc(
                {
                    "doctype": "Progress Measurement",
                    "project": self.project,
                    "boq_header": header.name,
                    "measurement_type": "Regular Period",
                    "measurement_date": nowdate(),
                    "period_cutoff_date": nowdate(),
                    "lines": [
                        {
                            "boq_item": unstaged_item.name,
                            "entry_mode": "Percent of Stage Planned",
                            "entered_value": 50,
                        }
                    ],
                }
            ).insert()

        # Approve a VO on staged_item (100 -> 130) leaving Unallocated Surplus -> must NOT block Site!
        frappe.set_user("Administrator")
        self._approve_vo_qty(header, staged_item, 130)
        self.assertEqual(staged_item.stage_plan_reconciliation_status, "Unallocated Surplus")

        # Sheet 1: Incremental +20 on FL-1, Percent 50% (= 20 of 40) on FL-2, Incremental +15 on un-staged item
        frappe.set_user(site_eng.name)
        pm1 = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": header.name,
                "measurement_type": "Regular Period",
                "measurement_date": nowdate(),
                "period_cutoff_date": nowdate(),
                "supporting_evidence": valid_priv.file_url,
                "lines": [
                    {
                        "boq_item": staged_item.name,
                        "boq_item_stage": st1.name,
                        "entry_mode": "Incremental",
                        "entered_value": 20,
                    },
                    {
                        "boq_item": staged_item.name,
                        "boq_item_stage": st2.name,
                        "entry_mode": "Percent of Stage Planned",
                        "entered_value": 50,
                    },
                    {
                        "boq_item": unstaged_item.name,
                        "entry_mode": "Incremental",
                        "entered_value": 15,
                    },
                ],
            }
        ).insert()
        self.assertEqual(pm1.lines[0].execution_node, floor_a["name"])
        self.assertEqual(flt(pm1.lines[1].stage_planned_qty_snapshot), 40.0)
        self.assertEqual(flt(pm1.lines[1].period_qty_delta), 20.0)
        self.assertEqual(pm1.lines[2].execution_node, floor_a["name"])
        submit_progress_measurement(pm1.name)

        frappe.set_user(qs_eng.name)
        accept_progress_measurement(pm1.name)

        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st1.name, "measured_executed_qty")), 20.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st2.name, "measured_executed_qty")), 20.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st2.name, "percent_complete")), 50.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item", staged_item.name, "quantity_executed")), 40.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item", unstaged_item.name, "quantity_executed")), 15.0)

        # G-04: get_revised_boq_rows reports authoritative measured_qty for BOTH staged and un-staged items
        frappe.set_user("Administrator")
        rev_rows = {r["boq_item"]: r for r in get_revised_boq_rows(header.name)}
        self.assertEqual(flt(rev_rows[staged_item.name]["measured_qty"]), 40.0)
        self.assertEqual(flt(rev_rows[unstaged_item.name]["measured_qty"]), 15.0)

        # Sheet 2: Cumulative 60 on un-staged item (exceeds approved scope 50 -> flags exposure, never blocks!)
        frappe.set_user(site_eng.name)
        pm2 = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": header.name,
                "measurement_type": "Regular Period",
                "measurement_date": nowdate(),
                "period_cutoff_date": nowdate(),
                "lines": [
                    {
                        "boq_item": unstaged_item.name,
                        "entry_mode": "Cumulative",
                        "entered_value": 60,
                    }
                ],
            }
        ).insert()
        self.assertEqual(flt(pm2.lines[0].previous_accepted_qty), 15.0)
        self.assertEqual(flt(pm2.lines[0].period_qty_delta), 45.0)
        self.assertEqual(pm2.lines[0].exceeds_approved_scope, 1)
        submit_progress_measurement(pm2.name)

        frappe.set_user(qs_eng.name)
        accept_progress_measurement(pm2.name)
        pm2.reload()
        self.assertEqual(pm2.lines[0].exceeds_approved_scope, 1)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item", unstaged_item.name, "quantity_executed")), 60.0)

    def test_stale_cumulative_and_percentage_basis_rejected_under_lock(self):
        """Stale Cumulative (balance changed) and stale Percentage (stage plan changed) entries
        are rejected under lock at acceptance so they return for fresh review."""
        header, items, stages_by_item = self._make_locked_boq(
            "PM Stale Basis",
            items_spec=[{"qty": 100, "stages": [("FL-1", "Floor 1", 60), ("FL-2", "Floor 2", 40)]}],
        )
        item = items[0]
        st1, st2 = stages_by_item[item.name]

        site_eng = self._make_user("pm_se3", ["Site Engineer", "Projects User"], project_scope=self.project)
        qs_eng = self._make_user(
            "pm_qs3",
            ["QS Engineer", "Projects User"],
            project_scope=self.project,
            project_qs_perm=self.project,
        )

        frappe.set_user(site_eng.name)
        pm_inc = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": header.name,
                "measurement_type": "Regular Period",
                "measurement_date": nowdate(),
                "period_cutoff_date": nowdate(),
                "lines": [{"boq_item": item.name, "boq_item_stage": st1.name, "entry_mode": "Incremental", "entered_value": 20}],
            }
        ).insert()
        pm_cum = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": header.name,
                "measurement_type": "Regular Period",
                "measurement_date": nowdate(),
                "period_cutoff_date": nowdate(),
                "lines": [{"boq_item": item.name, "boq_item_stage": st1.name, "entry_mode": "Cumulative", "entered_value": 40}],
            }
        ).insert()
        pm_pct = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": header.name,
                "measurement_type": "Regular Period",
                "measurement_date": nowdate(),
                "period_cutoff_date": nowdate(),
                "lines": [
                    {
                        "boq_item": item.name,
                        "boq_item_stage": st2.name,
                        "entry_mode": "Percent of Stage Planned",
                        "entered_value": 50,
                    }
                ],
            }
        ).insert()
        submit_progress_measurement(pm_inc.name)
        submit_progress_measurement(pm_cum.name)
        submit_progress_measurement(pm_pct.name)

        # Accept Incremental +20 on st1 -> st1 accepted balance moves 0 -> 20
        frappe.set_user(qs_eng.name)
        accept_progress_measurement(pm_inc.name)

        # Accepting stale Cumulative sheet (snapshotted prev=0) MUST fail
        with self.assertRaises(frappe.ValidationError) as ctx_cum:
            accept_progress_measurement(pm_cum.name)
        self.assertIn("stale cumulative", str(ctx_cum.exception).lower())

        # Redistribute stage plan (60/40 -> 50/50) so st2 planned_qty moves 40 -> 50
        frappe.set_user("Administrator")
        spr_payload = prepare_stage_plan_revision_payload(item.name)
        spr_payload["reason"] = "Shift 10 from FL-1 to FL-2"
        spr_payload["lines"][0]["action"] = "Adjust Qty"
        spr_payload["lines"][0]["new_planned_qty"] = 50
        spr_payload["lines"][1]["action"] = "Adjust Qty"
        spr_payload["lines"][1]["new_planned_qty"] = 50
        spr = frappe.get_doc(spr_payload).insert(ignore_permissions=True)
        apply_stage_plan_revision(spr.name)

        # Accepting stale Percentage sheet (snapshotted planned=40) MUST fail
        frappe.set_user(qs_eng.name)
        with self.assertRaises(frappe.ValidationError) as ctx_pct:
            accept_progress_measurement(pm_pct.name)
        self.assertIn("stale percentage", str(ctx_pct.exception).lower())

    def test_linked_corrections_historical_targets_certified_and_concurrent_cap(self):
        """Covers 10 -> 9 linked correction preserving 10, net zero, reversal cap,
        corrections against historical direct-item and omitted-stage targets,
        certified_qty preservation + discrepancy surfacing, and two simultaneous
        corrections on independent MariaDB connections."""
        site = frappe.local.site
        created_headers = []
        created_users = []
        created_nodes = []
        try:
            tower, floor_a, floor_b = self._make_floors()
            created_nodes.extend([floor_a["name"], floor_b["name"], tower["name"]])

            header, items, stages_by_item = self._make_locked_boq(
                f"PM Corrections {frappe.generate_hash(length=5)}",
                items_spec=[
                    {
                        "title": "Staged Concrete",
                        "qty": 100,
                        "stages": [("C-1", "Stage 1", 60, floor_a["name"]), ("C-2", "Stage 2", 40, floor_b["name"])],
                    },
                    {
                        "title": "Direct Then Split",
                        "qty": 50,
                        "planned_execution_node": floor_a["name"],
                        "stages": [],
                    },
                ],
            )
            created_headers.append(header.name)
            staged_item, direct_item = items[0], items[1]
            st1, st2 = stages_by_item[staged_item.name]

            site_eng = self._make_user("pm_corr_se", ["Site Engineer", "Projects User"], project_scope=self.project)
            qs_eng = self._make_user(
                "pm_corr_qs",
                ["QS Engineer", "Projects User"],
                project_scope=self.project,
                project_qs_perm=self.project,
            )
            created_users.extend([site_eng.name, qs_eng.name])

            # 1) Accept +10 on st1, +10 on st2, and +12 direct on direct_item
            frappe.set_user(site_eng.name)
            pm_orig = frappe.get_doc(
                {
                    "doctype": "Progress Measurement",
                    "project": self.project,
                    "boq_header": header.name,
                    "measurement_type": "Regular Period",
                    "measurement_date": nowdate(),
                    "period_cutoff_date": nowdate(),
                    "lines": [
                        {"boq_item": staged_item.name, "boq_item_stage": st1.name, "entry_mode": "Incremental", "entered_value": 10},
                        {"boq_item": staged_item.name, "boq_item_stage": st2.name, "entry_mode": "Incremental", "entered_value": 10},
                        {"boq_item": direct_item.name, "entry_mode": "Incremental", "entered_value": 12},
                    ],
                }
            ).insert()
            submit_progress_measurement(pm_orig.name)
            frappe.set_user(qs_eng.name)
            accept_progress_measurement(pm_orig.name)
            pm_orig.reload()
            line_st1 = pm_orig.lines[0].name
            line_st2 = pm_orig.lines[1].name
            line_direct = pm_orig.lines[2].name

            # 2) Linked -1 correction on st1 -> reconciles 10 -> 9 while preserving PM-orig (+10)
            frappe.set_user(site_eng.name)
            pm_adj1 = frappe.get_doc(
                {
                    "doctype": "Progress Measurement",
                    "project": self.project,
                    "boq_header": header.name,
                    "measurement_type": "Dated Adjustment / Correction",
                    "measurement_date": nowdate(),
                    "period_cutoff_date": nowdate(),
                    "lines": [
                        {
                            "boq_item": staged_item.name,
                            "boq_item_stage": st1.name,
                            "entry_mode": "Incremental",
                            "entered_value": -1,
                            "reference_measurement": pm_orig.name,
                            "reference_measurement_line": line_st1,
                            "adjustment_reason": "Survey tape recheck -1 m3",
                        }
                    ],
                }
            ).insert()
            submit_progress_measurement(pm_adj1.name)
            frappe.set_user(qs_eng.name)
            accept_progress_measurement(pm_adj1.name)

            self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st1.name, "measured_executed_qty")), 9.0)
            self.assertEqual(flt(frappe.db.get_value("Progress Measurement Line", line_st1, "period_qty_delta")), 10.0)

            # 3) Legacy certified_qty = 8 on st1: reducing 9 -> 0 (net zero) preserves certified_qty=8
            #    and surfaces certification_discrepancies!
            frappe.set_user("Administrator")
            frappe.db.set_value("BOQ Item Stage", st1.name, {"certified_qty": 8.0, "stage_status": "Certified"})
            frappe.set_user(site_eng.name)
            pm_net0 = frappe.get_doc(
                {
                    "doctype": "Progress Measurement",
                    "project": self.project,
                    "boq_header": header.name,
                    "measurement_type": "Dated Adjustment / Correction",
                    "measurement_date": nowdate(),
                    "period_cutoff_date": nowdate(),
                    "lines": [
                        {
                            "boq_item": staged_item.name,
                            "boq_item_stage": st1.name,
                            "entry_mode": "Incremental",
                            "entered_value": -9,
                            "reference_measurement": pm_orig.name,
                            "reference_measurement_line": line_st1,
                            "adjustment_reason": "Full reversal to net zero",
                        }
                    ],
                }
            ).insert()
            submit_progress_measurement(pm_net0.name)
            frappe.set_user(qs_eng.name)
            res_net0 = accept_progress_measurement(pm_net0.name)
            self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st1.name, "measured_executed_qty")), 0.0)
            self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st1.name, "certified_qty")), 8.0)
            self.assertEqual(frappe.db.get_value("BOQ Item Stage", st1.name, "stage_status"), "Certified")
            self.assertTrue(len(res_net0["certification_discrepancies"]) == 1)

            # 3b) Deleting a Stage referenced by Progress Measurement Line is blocked even at measured=0
            frappe.set_user("Administrator")
            frappe.db.set_value("BOQ Item Stage", st1.name, {"certified_qty": 0.0, "stage_status": "Not Started"})
            with self.assertRaises(frappe.ValidationError):
                frappe.delete_doc("BOQ Item Stage", st1.name, ignore_permissions=True)

            # 3c) Mark st2 as Omitted / Closed via Stage Plan Revision (100 -> 60 on st1, st2 omitted):
            #     new regular measurement on omitted st2 is rejected, while linked correction STILL succeeds!
            self._approve_vo_qty(header, staged_item, 60)
            spr_omit = prepare_stage_plan_revision_payload(staged_item.name)
            spr_omit["reason"] = "Omit Stage 2 (historical measurement stays traceable)"
            spr_omit["lines"][0]["action"] = "Keep"
            spr_omit["lines"][1]["action"] = "Mark Omitted"
            spr_omit["lines"][1]["new_planned_qty"] = 0
            spr_o_doc = frappe.get_doc(spr_omit).insert(ignore_permissions=True)
            apply_stage_plan_revision(spr_o_doc.name)
            self.assertEqual(frappe.db.get_value("BOQ Item Stage", st2.name, "stage_plan_status"), "Omitted / Closed")

            frappe.set_user(site_eng.name)
            with self.assertRaises(frappe.ValidationError):
                frappe.get_doc(
                    {
                        "doctype": "Progress Measurement",
                        "project": self.project,
                        "boq_header": header.name,
                        "measurement_type": "Regular Period",
                        "measurement_date": nowdate(),
                        "period_cutoff_date": nowdate(),
                        "lines": [{"boq_item": staged_item.name, "boq_item_stage": st2.name, "entry_mode": "Incremental", "entered_value": 1}],
                    }
                ).insert()

            pm_omit_corr = frappe.get_doc(
                {
                    "doctype": "Progress Measurement",
                    "project": self.project,
                    "boq_header": header.name,
                    "measurement_type": "Dated Adjustment / Correction",
                    "measurement_date": nowdate(),
                    "period_cutoff_date": nowdate(),
                    "lines": [
                        {
                            "boq_item": staged_item.name,
                            "boq_item_stage": st2.name,
                            "entry_mode": "Incremental",
                            "entered_value": -1,
                            "reference_measurement": pm_orig.name,
                            "reference_measurement_line": line_st2,
                            "adjustment_reason": "Adjust omitted historical stage -1 (10 -> 9)",
                        }
                    ],
                }
            ).insert()
            submit_progress_measurement(pm_omit_corr.name)
            frappe.set_user(qs_eng.name)
            accept_progress_measurement(pm_omit_corr.name)
            self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st2.name, "measured_executed_qty")), 9.0)

            # 4) Split direct_item into stages (D-A1 Option 3) -> historical direct-item correction STILL works!
            frappe.set_user("Administrator")
            spr_direct = prepare_stage_plan_revision_payload(direct_item.name)
            spr_direct["reason"] = "Split direct item into 2 floors"
            spr_direct["lines"] = [
                {"action": "Add New Stage", "stage_code": "D-1", "stage_name": "Direct Fl 1", "execution_node": floor_a["name"], "new_planned_qty": 30},
                {"action": "Add New Stage", "stage_code": "D-2", "stage_name": "Direct Fl 2", "execution_node": floor_b["name"], "new_planned_qty": 20},
            ]
            spr_d_doc = frappe.get_doc(spr_direct).insert(ignore_permissions=True)
            apply_stage_plan_revision(spr_d_doc.name)

            frappe.set_user(site_eng.name)
            pm_hist_direct = frappe.get_doc(
                {
                    "doctype": "Progress Measurement",
                    "project": self.project,
                    "boq_header": header.name,
                    "measurement_type": "Dated Adjustment / Correction",
                    "measurement_date": nowdate(),
                    "period_cutoff_date": nowdate(),
                    "lines": [
                        {
                            "boq_item": direct_item.name,
                            "entry_mode": "Incremental",
                            "entered_value": -2,
                            "reference_measurement": pm_orig.name,
                            "reference_measurement_line": line_direct,
                            "adjustment_reason": "Adjust historical pre-split direct measurement",
                        }
                    ],
                }
            ).insert()
            submit_progress_measurement(pm_hist_direct.name)
            frappe.set_user(qs_eng.name)
            accept_progress_measurement(pm_hist_direct.name)
            self.assertEqual(flt(frappe.db.get_value("BOQ Item", direct_item.name, "quantity_executed")), 10.0)

            # 5) Two simultaneous -6 corrections on st2 (+9 remaining after -1 omitted-stage correction)
            #    using independent DB connections: exactly ONE commits (leaving 3.0) and the other is rejected!
            frappe.set_user(site_eng.name)
            pm_c1 = frappe.get_doc(
                {
                    "doctype": "Progress Measurement",
                    "project": self.project,
                    "boq_header": header.name,
                    "measurement_type": "Dated Adjustment / Correction",
                    "measurement_date": nowdate(),
                    "period_cutoff_date": nowdate(),
                    "lines": [
                        {
                            "boq_item": staged_item.name,
                            "boq_item_stage": st2.name,
                            "entry_mode": "Incremental",
                            "entered_value": -6,
                            "reference_measurement": pm_orig.name,
                            "reference_measurement_line": line_st2,
                            "adjustment_reason": "Concurrent correction A",
                        }
                    ],
                }
            ).insert()
            pm_c2 = frappe.get_doc(
                {
                    "doctype": "Progress Measurement",
                    "project": self.project,
                    "boq_header": header.name,
                    "measurement_type": "Dated Adjustment / Correction",
                    "measurement_date": nowdate(),
                    "period_cutoff_date": nowdate(),
                    "lines": [
                        {
                            "boq_item": staged_item.name,
                            "boq_item_stage": st2.name,
                            "entry_mode": "Incremental",
                            "entered_value": -6,
                            "reference_measurement": pm_orig.name,
                            "reference_measurement_line": line_st2,
                            "adjustment_reason": "Concurrent correction B",
                        }
                    ],
                }
            ).insert()
            submit_progress_measurement(pm_c1.name)
            submit_progress_measurement(pm_c2.name)
            frappe.db.commit()

            barrier = threading.Barrier(2)
            out = {}

            def _accept_worker(pm_name, key):
                frappe.init(site=site)
                frappe.connect()
                frappe.set_user(qs_eng.name)
                try:
                    barrier.wait(timeout=10)
                    res = accept_progress_measurement(pm_name)
                    frappe.db.commit()
                    out[key] = {"ok": True, "res": res}
                except Exception as exc:
                    frappe.db.rollback()
                    out[key] = {"ok": False, "err": str(exc)}
                finally:
                    frappe.destroy()

            t1 = threading.Thread(target=_accept_worker, args=(pm_c1.name, "c1"))
            t2 = threading.Thread(target=_accept_worker, args=(pm_c2.name, "c2"))
            t1.start()
            t2.start()
            t1.join(timeout=30)
            t2.join(timeout=30)

            winners = [k for k, v in out.items() if v["ok"]]
            losers = [k for k, v in out.items() if not v["ok"]]
            self.assertEqual(len(winners), 1, f"Expected 1 winner, got {out}")
            self.assertEqual(len(losers), 1, f"Expected 1 clean rejection, got {out}")

            frappe.set_user("Administrator")
            frappe.db.rollback()
            self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st2.name, "measured_executed_qty")), 3.0)
        finally:
            frappe.set_user("Administrator")
            if self._orig_pm_flag is not None:
                frappe.db.set_single_value("Construction Settings", "enable_progress_measurement_ledger", self._orig_pm_flag)
            if self._orig_spr_flag is not None:
                frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", self._orig_spr_flag)
            for hname in created_headers:
                pms = frappe.get_all("Progress Measurement", {"boq_header": hname}, pluck="name") or ["__none__"]
                frappe.db.delete("Progress Measurement Line", {"parent": ("in", pms)})
                frappe.db.delete("Progress Measurement", {"boq_header": hname})
                sprs = frappe.get_all("Stage Plan Revision", {"boq_header": hname}, pluck="name") or ["__none__"]
                frappe.db.delete("Stage Plan Revision Line", {"parent": ("in", sprs)})
                frappe.db.delete("Stage Plan Revision", {"boq_header": hname})
                vos = frappe.get_all("Variation Order", {"boq_header": hname}, pluck="name") or ["__none__"]
                frappe.db.delete("VO Line", {"parent": ("in", vos)})
                frappe.db.delete("Variation Order", {"boq_header": hname})
                frappe.db.delete("Execution Mapping Audit", {"boq_header": hname})
                frappe.db.delete("BOQ Quantity Revision", {"boq_header": hname})
                frappe.db.delete("BOQ Item Stage", {"boq_header": hname})
                frappe.db.delete("BOQ Item", {"boq_header": hname})
                frappe.db.delete("BOQ Structure", {"boq_header": hname})
                frappe.db.delete("BOQ Header", {"name": hname})
            for fdoc in list(self._created_files):
                try:
                    p = fdoc.get_full_path()
                    if p and os.path.exists(p):
                        os.remove(p)
                    frappe.db.delete("File", {"name": fdoc.name})
                except Exception:
                    pass
            self._created_files = []
            for uname in created_users:
                frappe.db.delete("User Permission", {"user": uname})
                frappe.db.delete("User Scope Context", {"user": uname})
                frappe.db.delete("Has Role", {"parent": uname})
                frappe.db.delete("User", {"name": uname})
            for nname in created_nodes:
                frappe.db.delete("Execution Breakdown Node", {"name": nname})
            frappe.db.commit()

    def test_repeat_safe_opening_cutover_partial_resume_flag_lockout_and_recovery(self):
        """Tests legacy reconciliation before activation, discrepancy refusal, partial cutover resume,
        repeat migration counting legacy measurements exactly once, truthful opening provenance (P1-3),
        new measurement after activation, flag-disable lockout, scalar-write lockout, and recovery."""
        frappe.db.set_single_value("Construction Settings", "enable_progress_measurement_ledger", 0)
        header, items, stages_by_item = self._make_locked_boq(
            "PM Opening Cutover",
            items_spec=[
                {"title": "Legacy Staged", "qty": 100, "stages": [("L-1", "Floor 1", 60), ("L-2", "Floor 2", 40)]},
                {"title": "Legacy Direct", "qty": 50, "stages": []},
            ],
        )
        staged_item, direct_item = items[0], items[1]
        st1, st2 = stages_by_item[staged_item.name]

        # Seed legacy scalar measurements (L-1=20, L-2=30, certified=15; direct=12)
        frappe.db.set_value("BOQ Item Stage", st1.name, {"measured_executed_qty": 20.0, "certified_qty": 15.0})
        frappe.db.set_value("BOQ Item Stage", st2.name, {"measured_executed_qty": 30.0})
        frappe.db.set_value("BOQ Item", direct_item.name, "quantity_executed", 12.0)

        # 1) Unexplained staged discrepancy (item=80 != stages 20+30=50) refuses cutover before switching writers!
        frappe.db.set_value("BOQ Item", staged_item.name, "quantity_executed", 80.0)
        with self.assertRaises(frappe.ValidationError):
            activate_progress_measurement_ledger(cutover_date=nowdate())
        self.assertEqual(
            int(frappe.db.get_single_value("Construction Settings", "enable_progress_measurement_ledger") or 0),
            0,
        )
        self.assertEqual(frappe.db.count("Progress Measurement", {"boq_header": header.name}), 0)

        # Resolve discrepancy (80 -> 50)
        frappe.db.set_value("BOQ Item", staged_item.name, "quantity_executed", 50.0)

        # 2) Simulate an interrupted partial cutover where ONLY L-1's opening line was previously written
        frappe.db.set_value("BOQ Item Stage", st2.name, "measured_executed_qty", 30.0)
        partial_open = reconcile_and_create_opening_measurements(boq_header=header.name, cutover_date=nowdate())
        self.assertEqual(len(partial_open["created_openings"]), 1)
        first_pm_name = partial_open["created_openings"][0]["progress_measurement"]
        # Verify P1-3 provenance on opening record: imported_by set, human QS attestations EMPTY!
        first_pm = frappe.get_doc("Progress Measurement", first_pm_name)
        self.assertEqual(first_pm.is_system_opening, 1)
        self.assertEqual(first_pm.imported_by, "Administrator")
        self.assertTrue(bool(first_pm.imported_on))
        self.assertFalse(first_pm.submitted_by)
        self.assertFalse(first_pm.qs_reviewed_by)
        self.assertFalse(first_pm.qs_accepted_by)

        # Remove L-2 and direct opening lines via SQL to simulate a crashed/partial prior cutover
        frappe.db.sql(
            "DELETE FROM `tabProgress Measurement Line` WHERE parent = %s AND (boq_item_stage != %s OR boq_item_stage IS NULL)",
            (first_pm_name, st1.name),
        )
        frappe.db.set_value("BOQ Item Stage", st2.name, "measured_executed_qty", 30.0, update_modified=False)
        frappe.db.set_value("BOQ Item", staged_item.name, "quantity_executed", 50.0, update_modified=False)
        frappe.db.set_value("BOQ Item", direct_item.name, "quantity_executed", 12.0, update_modified=False)

        # Resume via site-wide activation -> skips L-1, opens ONLY missing L-2 + direct!
        act_res = activate_progress_measurement_ledger(cutover_date=nowdate())
        self.assertTrue(act_res["ledger_enabled"])
        hdr_openings = [o for o in act_res["created_openings"] if o["boq_header"] == header.name]
        self.assertEqual(len(hdr_openings), 1)
        self.assertEqual(hdr_openings[0]["line_count"], 2)  # Only L-2 and direct opened!

        # 3) Run cutover a SECOND time -> 0 new openings for header, all 3 targets skipped, exact balances preserved!
        repeat_res = reconcile_and_create_opening_measurements(boq_header=header.name, cutover_date=nowdate())
        self.assertEqual(len(repeat_res["created_openings"]), 0)
        self.assertEqual(repeat_res["skipped_existing_targets"], 3)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st1.name, "measured_executed_qty")), 20.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st2.name, "measured_executed_qty")), 30.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item", staged_item.name, "quantity_executed")), 50.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item", direct_item.name, "quantity_executed")), 12.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st1.name, "legacy_measured_qty")), 20.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st1.name, "legacy_certified_qty")), 15.0)

        # 4) New measurement AFTER activation adds cleanly on top of opening balance (20 + 5 = 25; legacy stays 20)
        site_eng = self._make_user("pm_cut_se", ["Site Engineer", "Projects User"], project_scope=self.project)
        qs_eng = self._make_user(
            "pm_cut_qs",
            ["QS Engineer", "Projects User"],
            project_scope=self.project,
            project_qs_perm=self.project,
        )
        frappe.set_user(site_eng.name)
        pm_new = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": header.name,
                "measurement_type": "Regular Period",
                "measurement_date": nowdate(),
                "period_cutoff_date": nowdate(),
                "lines": [{"boq_item": staged_item.name, "boq_item_stage": st1.name, "entry_mode": "Incremental", "entered_value": 5}],
            }
        ).insert()
        submit_progress_measurement(pm_new.name)
        frappe.set_user(qs_eng.name)
        accept_progress_measurement(pm_new.name)

        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st1.name, "measured_executed_qty")), 25.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item", staged_item.name, "quantity_executed")), 55.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st1.name, "legacy_measured_qty")), 20.0)

        # 5) Scalar write lockout + flag toggle 1 -> 0 blocked while accepted postings exist
        frappe.set_user("Administrator")
        st1_doc = frappe.get_doc("BOQ Item Stage", st1.name)
        st1_doc.measured_executed_qty = 99.0
        with self.assertRaises(frappe.ValidationError):
            st1_doc.save(ignore_permissions=True)

        settings = frappe.get_single("Construction Settings")
        settings.enable_progress_measurement_ledger = 0
        with self.assertRaises(frappe.ValidationError):
            settings.save(ignore_permissions=True)

        # Even if DB flag were forced to 0 directly, BOQItemStage STILL blocks scalar writes while accepted postings exist!
        frappe.db.set_single_value("Construction Settings", "enable_progress_measurement_ledger", 0)
        st1_doc.reload()
        st1_doc.measured_executed_qty = 88.0
        with self.assertRaises(frappe.ValidationError):
            st1_doc.save(ignore_permissions=True)

        # 6) Recovery utility detects and repairs cached drift from authoritative Accepted ledger
        frappe.db.set_value("BOQ Item Stage", st1.name, "measured_executed_qty", 999.0, update_modified=False)
        frappe.db.set_value("BOQ Item", staged_item.name, "quantity_executed", 999.0, update_modified=False)
        rec = reconcile_ledger_cached_totals(boq_header=header.name)
        self.assertGreaterEqual(rec["drifts_found"], 2)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st1.name, "measured_executed_qty")), 25.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item", staged_item.name, "quantity_executed")), 55.0)

    def test_p1_1_atomic_two_boq_activation_settings_save_and_10_plus_2_equals_12(self):
        """P1-1 & P1-3: Two dedicated Locked BOQs; unresolved discrepancy on BOQ B aborts BOTH
        Construction Settings save and activate_progress_measurement_ledger atomically (flag stays 0,
        zero openings on either BOQ, both legacy balances intact). After resolution, enabling via
        Construction Settings reconciles BOTH BOQs with truthful migration provenance (no fake QS
        attestation), and normal Site submit + QS accept of +2 produces 10 + 2 = 12."""
        frappe.db.set_single_value("Construction Settings", "enable_progress_measurement_ledger", 0)

        h_a, items_a, stages_a = self._make_locked_boq(
            "PM P1-1 BOQ-A",
            items_spec=[{"title": "Slab A", "qty": 100, "stages": [("A-1", "Floor A1", 100)]}],
        )
        h_b, items_b, stages_b = self._make_locked_boq(
            "PM P1-1 BOQ-B",
            items_spec=[{"title": "Slab B", "qty": 100, "stages": [("B-1", "Floor B1", 100)]}],
        )
        item_a, st_a = items_a[0], stages_a[items_a[0].name][0]
        item_b, st_b = items_b[0], stages_b[items_b[0].name][0]

        # Seed BOQ-A clean legacy=10; BOQ-B unexplained discrepancy (stage=50, item=80)
        frappe.db.set_value("BOQ Item Stage", st_a.name, "measured_executed_qty", 10.0)
        frappe.db.set_value("BOQ Item", item_a.name, "quantity_executed", 10.0)
        frappe.db.set_value("BOQ Item Stage", st_b.name, "measured_executed_qty", 50.0)
        frappe.db.set_value("BOQ Item", item_b.name, "quantity_executed", 80.0)

        # Attempt 1: Enable via Construction Settings save -> MUST fail atomically!
        settings = frappe.get_single("Construction Settings")
        settings.enable_progress_measurement_ledger = 1
        with self.assertRaises(frappe.ValidationError):
            settings.save(ignore_permissions=True)

        # Flag remains 0, ZERO openings created on BOQ-A or BOQ-B, BOTH legacy balances untouched
        self.assertEqual(
            int(frappe.db.get_single_value("Construction Settings", "enable_progress_measurement_ledger") or 0),
            0,
        )
        self.assertEqual(frappe.db.count("Progress Measurement", {"boq_header": ("in", [h_a.name, h_b.name])}), 0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st_a.name, "measured_executed_qty")), 10.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st_b.name, "measured_executed_qty")), 50.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item", item_b.name, "quantity_executed")), 80.0)

        # Attempt 2: activate_progress_measurement_ledger() -> ALSO fails atomically!
        with self.assertRaises(frappe.ValidationError):
            activate_progress_measurement_ledger(cutover_date=nowdate())
        self.assertEqual(
            int(frappe.db.get_single_value("Construction Settings", "enable_progress_measurement_ledger") or 0),
            0,
        )
        self.assertEqual(frappe.db.count("Progress Measurement", {"boq_header": ("in", [h_a.name, h_b.name])}), 0)

        # Resolve BOQ-B discrepancy (80 -> 50) and enable via Construction Settings save
        frappe.db.set_value("BOQ Item", item_b.name, "quantity_executed", 50.0)
        settings = frappe.get_single("Construction Settings")
        settings.enable_progress_measurement_ledger = 1
        settings.save(ignore_permissions=True)

        self.assertEqual(
            int(frappe.db.get_single_value("Construction Settings", "enable_progress_measurement_ledger") or 0),
            1,
        )
        # Both BOQ-A and BOQ-B now have exactly 1 system opening sheet with truthful migration provenance
        for hname, expected_qty in ((h_a.name, 10.0), (h_b.name, 50.0)):
            pms = frappe.get_all(
                "Progress Measurement",
                filters={"boq_header": hname, "measurement_type": "Opening Measurement"},
                fields=["name", "is_system_opening", "imported_by", "imported_on", "submitted_by", "qs_reviewed_by", "qs_accepted_by"],
            )
            self.assertEqual(len(pms), 1)
            self.assertEqual(pms[0].is_system_opening, 1)
            self.assertEqual(pms[0].imported_by, "Administrator")
            self.assertTrue(bool(pms[0].imported_on))
            self.assertFalse(pms[0].submitted_by)
            self.assertFalse(pms[0].qs_reviewed_by)
            self.assertFalse(pms[0].qs_accepted_by)
            lines = frappe.get_all(
                "Progress Measurement Line", filters={"parent": pms[0].name}, fields=["period_qty_delta"]
            )
            self.assertEqual(len(lines), 1)
            self.assertEqual(flt(lines[0].period_qty_delta), expected_qty)

        # Normal Site submit + project-authorized QS acceptance of +2 on BOQ-A -> 10 + 2 = 12!
        site_eng = self._make_user("pm_p11_se", ["Site Engineer", "Projects User"], project_scope=self.project)
        qs_eng = self._make_user(
            "pm_p11_qs",
            ["QS Engineer", "Projects User"],
            project_scope=self.project,
            project_qs_perm=self.project,
        )
        frappe.set_user(site_eng.name)
        pm_plus2 = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": h_a.name,
                "measurement_type": "Regular Period",
                "measurement_date": nowdate(),
                "period_cutoff_date": nowdate(),
                "lines": [{"boq_item": item_a.name, "boq_item_stage": st_a.name, "entry_mode": "Incremental", "entered_value": 2}],
            }
        ).insert()
        submit_progress_measurement(pm_plus2.name)
        frappe.set_user(qs_eng.name)
        accept_progress_measurement(pm_plus2.name)

        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st_a.name, "measured_executed_qty")), 12.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item", item_a.name, "quantity_executed")), 12.0)
        pm_plus2.reload()
        self.assertEqual(pm_plus2.is_system_opening, 0)
        self.assertFalse(pm_plus2.imported_by)
        self.assertEqual(pm_plus2.submitted_by, site_eng.name)
        self.assertEqual(pm_plus2.qs_reviewed_by, qs_eng.name)
        self.assertEqual(pm_plus2.qs_accepted_by, qs_eng.name)

    def test_p1_2a_genuine_zero_legacy_snapshot_and_retry_idempotency(self):
        """Genuine zero at cutover: persisted opening_target_key determines snapshot capture.
        Proves legacy measured 0 -> opening 0 -> accepted +5 -> reconciliation retry AND
        migration patch rerun reload as: 1 opening line of 0, accepted total 5, cached
        measured 5, legacy measured 0; original certified snapshots (both 0 and positive)
        survive retry; positive legacy opening still counts exactly once."""
        from construction.patches.v9_19 import reconcile_phase1b1_opening_balances

        h_zero, items_z, stages_z = self._make_locked_boq(
            f"PM P1-2A Zero {frappe.generate_hash(length=5)}",
            items_spec=[
                {
                    "title": "Zero Staged",
                    "qty": 200,
                    "stages": [
                        ("Z-0", "Zero Cert0 Floor", 100),
                        ("Z-C", "Zero Cert3 Floor", 100),
                    ],
                },
                {
                    "title": "Positive Staged",
                    "qty": 100,
                    "stages": [("P-1", "Pos Floor", 100)],
                },
                {"title": "Zero Direct", "qty": 50, "stages": []},
            ],
        )
        it_z_staged, it_pos_staged, it_z_direct = items_z[0], items_z[1], items_z[2]
        st_zero_cert0, st_zero_cert3 = stages_z[it_z_staged.name]
        st_pos = stages_z[it_pos_staged.name][0]

        # Seed legacy pre-cutover state:
        # - st_zero_cert0: measured 0, certified 0
        # - st_zero_cert3: measured 0, certified 3 (genuine zero measured + positive legacy certified)
        # - st_pos: measured 14, certified 6 (positive legacy opening)
        # - it_z_direct: executed 0
        frappe.db.set_value("BOQ Item Stage", st_zero_cert3.name, "certified_qty", 3.0)
        frappe.db.set_value("BOQ Item Stage", st_pos.name, {"measured_executed_qty": 14.0, "certified_qty": 6.0})
        frappe.db.set_value("BOQ Item", it_pos_staged.name, "quantity_executed", 14.0)

        cut1 = reconcile_and_create_opening_measurements(boq_header=h_zero.name, cutover_date=nowdate())
        self.assertEqual(len(cut1["created_openings"]), 1)
        self.assertEqual(cut1["created_openings"][0]["line_count"], 4)
        self.assertEqual(cut1["created_openings"][0]["zero_line_count"], 3)
        self.assertEqual(cut1["created_openings"][0]["positive_line_count"], 1)

        site_eng = self._make_user("pm_z_se", ["Site Engineer", "Projects User"], project_scope=self.project)
        qs_eng = self._make_user(
            "pm_z_qs",
            ["QS Engineer", "Projects User"],
            project_scope=self.project,
            project_qs_perm=self.project,
        )

        # Accept +5 on both zero stages and direct item, plus +4 on positive stage (14 + 4 = 18)
        frappe.set_user(site_eng.name)
        pm5 = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": h_zero.name,
                "measurement_type": "Regular Period",
                "measurement_date": nowdate(),
                "period_cutoff_date": nowdate(),
                "lines": [
                    {"boq_item": it_z_staged.name, "boq_item_stage": st_zero_cert0.name, "entry_mode": "Incremental", "entered_value": 5},
                    {"boq_item": it_z_staged.name, "boq_item_stage": st_zero_cert3.name, "entry_mode": "Incremental", "entered_value": 5},
                    {"boq_item": it_pos_staged.name, "boq_item_stage": st_pos.name, "entry_mode": "Incremental", "entered_value": 4},
                    {"boq_item": it_z_direct.name, "entry_mode": "Incremental", "entered_value": 5},
                ],
            }
        ).insert()
        submit_progress_measurement(pm5.name)
        frappe.set_user(qs_eng.name)
        accept_progress_measurement(pm5.name)

        # Simulate subsequent post-cutover certification increases on all three stages
        frappe.set_user("Administrator")
        frappe.db.set_value("BOQ Item Stage", st_zero_cert0.name, "certified_qty", 2.0, update_modified=False)
        frappe.db.set_value("BOQ Item Stage", st_zero_cert3.name, "certified_qty", 5.0, update_modified=False)
        frappe.db.set_value("BOQ Item Stage", st_pos.name, "certified_qty", 9.0, update_modified=False)

        # Retry 1: Reconciliation retry on this BOQ Header
        cut2 = reconcile_and_create_opening_measurements(boq_header=h_zero.name, cutover_date=nowdate())
        self.assertEqual(len(cut2["created_openings"]), 0)
        self.assertEqual(cut2["skipped_existing_targets"], 4)

        # Retry 2: Migration patch rerun (with flag=0 so it exercises the snapshot preservation loop cleanly)
        frappe.db.set_single_value("Construction Settings", "enable_progress_measurement_ledger", 0)
        reconcile_phase1b1_opening_balances.execute()
        frappe.db.set_single_value("Construction Settings", "enable_progress_measurement_ledger", 1)

        def _opening_lines_for(boq_item, boq_item_stage):
            if boq_item_stage:
                return frappe.db.sql(
                    """
                    SELECT line.period_qty_delta, line.opening_target_key
                    FROM `tabProgress Measurement Line` line
                    INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
                    WHERE pm.boq_header = %s
                      AND pm.measurement_type = 'Opening Measurement'
                      AND pm.status = 'Accepted'
                      AND line.boq_item = %s
                      AND line.boq_item_stage = %s
                    """,
                    (h_zero.name, boq_item, boq_item_stage),
                    as_dict=True,
                )
            return frappe.db.sql(
                """
                SELECT line.period_qty_delta, line.opening_target_key
                FROM `tabProgress Measurement Line` line
                INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
                WHERE pm.boq_header = %s
                  AND pm.measurement_type = 'Opening Measurement'
                  AND pm.status = 'Accepted'
                  AND line.boq_item = %s
                  AND (line.boq_item_stage IS NULL OR line.boq_item_stage = '')
                """,
                (h_zero.name, boq_item),
                as_dict=True,
            )

        # Reload from DB and assert exact values for st_zero_cert0 (0 -> 0 -> +5 -> retry)
        st_zero_cert0.reload()
        open_z0 = _opening_lines_for(it_z_staged.name, st_zero_cert0.name)
        self.assertEqual(len(open_z0), 1)
        self.assertEqual(flt(open_z0[0].period_qty_delta), 0.0)
        self.assertEqual(get_accepted_target_qty(it_z_staged.name, st_zero_cert0.name), 5.0)
        self.assertEqual(flt(st_zero_cert0.measured_executed_qty), 5.0)
        self.assertEqual(flt(st_zero_cert0.legacy_measured_qty), 0.0)
        self.assertEqual(flt(st_zero_cert0.legacy_certified_qty), 0.0)

        # Reload from DB and assert exact values for st_zero_cert3 (0 measured, 3 certified -> +5 -> retry)
        st_zero_cert3.reload()
        open_zc = _opening_lines_for(it_z_staged.name, st_zero_cert3.name)
        self.assertEqual(len(open_zc), 1)
        self.assertEqual(flt(open_zc[0].period_qty_delta), 0.0)
        self.assertEqual(get_accepted_target_qty(it_z_staged.name, st_zero_cert3.name), 5.0)
        self.assertEqual(flt(st_zero_cert3.measured_executed_qty), 5.0)
        self.assertEqual(flt(st_zero_cert3.legacy_measured_qty), 0.0)
        self.assertEqual(flt(st_zero_cert3.legacy_certified_qty), 3.0)

        # Reload from DB and assert positive legacy opening counts exactly once (14 + 4 = 18)
        st_pos.reload()
        open_pos = _opening_lines_for(it_pos_staged.name, st_pos.name)
        self.assertEqual(len(open_pos), 1)
        self.assertEqual(flt(open_pos[0].period_qty_delta), 14.0)
        self.assertEqual(get_accepted_target_qty(it_pos_staged.name, st_pos.name), 18.0)
        self.assertEqual(flt(st_pos.measured_executed_qty), 18.0)
        self.assertEqual(flt(st_pos.legacy_measured_qty), 14.0)
        self.assertEqual(flt(st_pos.legacy_certified_qty), 6.0)

        # Direct zero target
        open_dir = _opening_lines_for(it_z_direct.name, None)
        self.assertEqual(len(open_dir), 1)
        self.assertEqual(flt(open_dir[0].period_qty_delta), 0.0)
        self.assertEqual(get_accepted_target_qty(it_z_direct.name, None), 5.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item", it_z_direct.name, "quantity_executed")), 5.0)

    def test_p1_2b_concurrent_cutovers_single_dedicated_boq(self):
        """P1-2 concurrency: Two independent connections run cutover concurrently against ONE
        dedicated fixture BOQ. Both workers must succeed; exactly one creates the opening (1, 0),
        the other skips the same 2 targets (0, 2), and final quantities match originals.
        Cleans up ONLY explicitly recorded fixture IDs."""
        site = frappe.local.site
        created_header = None
        try:
            # Keep site-wide flags at their original values BEFORE committing the fixture BOQ!
            if self._orig_pm_flag is not None:
                frappe.db.set_single_value("Construction Settings", "enable_progress_measurement_ledger", self._orig_pm_flag)
            if self._orig_spr_flag is not None:
                frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", self._orig_spr_flag)

            h_conc, items_c, stages_c = self._make_locked_boq(
                f"PM P1-2B Conc {frappe.generate_hash(length=5)}",
                items_spec=[
                    {"title": "Conc Staged", "qty": 100, "stages": [("CC-1", "Conc Floor", 100)]},
                    {"title": "Conc Direct", "qty": 50, "stages": []},
                ],
            )
            created_header = h_conc.name
            it_c_staged, it_c_direct = items_c[0], items_c[1]
            st_c = stages_c[it_c_staged.name][0]
            frappe.db.set_value("BOQ Item Stage", st_c.name, {"measured_executed_qty": 14.0, "certified_qty": 6.0})
            frappe.db.set_value("BOQ Item", it_c_staged.name, "quantity_executed", 14.0)
            frappe.db.set_value("BOQ Item", it_c_direct.name, "quantity_executed", 9.0)
            frappe.db.commit()

            barrier = threading.Barrier(2)
            out = {}

            def _cutover_worker(key):
                frappe.init(site=site)
                frappe.connect()
                frappe.set_user("Administrator")
                try:
                    barrier.wait(timeout=10)
                    res = reconcile_and_create_opening_measurements(
                        boq_header=created_header, cutover_date=nowdate(), strict=True
                    )
                    frappe.db.commit()
                    out[key] = {
                        "ok": True,
                        "created": len(res["created_openings"]),
                        "skipped": res["skipped_existing_targets"],
                    }
                except Exception as exc:
                    frappe.db.rollback()
                    out[key] = {"ok": False, "err": str(exc)}
                finally:
                    frappe.destroy()

            t1 = threading.Thread(target=_cutover_worker, args=("w1",))
            t2 = threading.Thread(target=_cutover_worker, args=("w2",))
            t1.start()
            t2.start()
            t1.join(timeout=30)
            t2.join(timeout=30)

            frappe.set_user("Administrator")
            frappe.db.rollback()
            # Assert BOTH workers succeeded, one created 1 opening (0 skipped) and the other skipped both targets (0 created, 2 skipped)
            self.assertTrue(out.get("w1", {}).get("ok"), f"Worker w1 failed: {out}")
            self.assertTrue(out.get("w2", {}).get("ok"), f"Worker w2 failed: {out}")
            self.assertEqual(
                sorted((v["created"], v["skipped"]) for v in out.values()),
                [(0, 2), (1, 0)],
                f"Expected one creator (1, 0) and one skipper (0, 2), got: {out}",
            )
            self.assertEqual(
                frappe.db.count("Progress Measurement", {"boq_header": created_header, "measurement_type": "Opening Measurement"}),
                1,
            )
            self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st_c.name, "measured_executed_qty")), 14.0)
            self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st_c.name, "legacy_measured_qty")), 14.0)
            self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st_c.name, "legacy_certified_qty")), 6.0)
            self.assertEqual(flt(frappe.db.get_value("BOQ Item", it_c_staged.name, "quantity_executed")), 14.0)
            self.assertEqual(flt(frappe.db.get_value("BOQ Item", it_c_direct.name, "quantity_executed")), 9.0)
        finally:
            frappe.set_user("Administrator")
            if created_header:
                pm_ids = frappe.get_all("Progress Measurement", {"boq_header": created_header}, pluck="name")
                if pm_ids:
                    frappe.db.delete("Progress Measurement Line", {"parent": ("in", pm_ids)})
                    frappe.db.delete("Progress Measurement", {"name": ("in", pm_ids)})
                frappe.db.delete("BOQ Quantity Revision", {"boq_header": created_header})
                frappe.db.delete("BOQ Item Stage", {"boq_header": created_header})
                frappe.db.delete("BOQ Item", {"boq_header": created_header})
                frappe.db.delete("BOQ Structure", {"boq_header": created_header})
                frappe.db.delete("BOQ Header", {"name": created_header})
            frappe.db.commit()

    def test_p1_4_maintenance_scope_and_post_only_enforcement(self):
        """P1-4: All mutating Progress Measurement APIs require POST. An ordinary Construction Owner
        assigned to Project A is denied site-wide maintenance and Project B maintenance (leaving
        Project B balances & opening counts intact), while allowed delegated maintenance on Project A."""
        from construction.api import progress_measurement_api as pm_api

        # 1) Verify every mutating whitelisted API strictly enforces POST-only
        for fn_name in (
            "submit_progress_measurement",
            "accept_progress_measurement",
            "reject_progress_measurement",
            "activate_progress_measurement_ledger",
            "reconcile_opening_measurements",
            "reconcile_ledger_cached_totals",
        ):
            fn = getattr(pm_api, fn_name)
            allowed = frappe.allowed_http_methods_for_whitelisted_func.get(fn)
            self.assertEqual(allowed, ["POST"], f"{fn_name} must be POST-only, got {allowed}")

        # 2) Build Project A (self.project) and Project B with dedicated Locked BOQs
        proj_b = frappe.get_doc(
            {
                "doctype": "Project",
                "project_name": f"PM-P14-ProjB-{frappe.generate_hash(length=5)}",
                "company": self.company,
            }
        ).insert(ignore_permissions=True)

        h_a, items_a, stages_a = self._make_locked_boq(
            "PM P1-4 BOQ-A",
            project=self.project,
            items_spec=[{"title": "ProjA Slab", "qty": 100, "stages": [("PA-1", "Floor A", 100)]}],
        )
        h_b, items_b, stages_b = self._make_locked_boq(
            "PM P1-4 BOQ-B",
            project=proj_b.name,
            items_spec=[{"title": "ProjB Slab", "qty": 100, "stages": [("PB-1", "Floor B", 100)]}],
        )
        item_a, st_a = items_a[0], stages_a[items_a[0].name][0]
        item_b, st_b = items_b[0], stages_b[items_b[0].name][0]

        frappe.db.set_value("BOQ Item Stage", st_a.name, "measured_executed_qty", 10.0)
        frappe.db.set_value("BOQ Item", item_a.name, "quantity_executed", 10.0)
        frappe.db.set_value("BOQ Item Stage", st_b.name, "measured_executed_qty", 25.0)
        frappe.db.set_value("BOQ Item", item_b.name, "quantity_executed", 25.0)

        # Ordinary Construction Owner assigned strictly to Project A
        owner_a = self._make_user(
            "pm_owner_a",
            ["Construction Owner", "Projects User"],
            project_scope=self.project,
        )
        frappe.get_doc(
            {
                "doctype": "User Permission",
                "user": owner_a.name,
                "allow": "Project",
                "for_value": self.project,
                "apply_to_all_doctypes": 1,
            }
        ).insert(ignore_permissions=True)

        frappe.set_user(owner_a.name)
        # Site-wide operations DENIED for ordinary Construction Owner
        with self.assertRaises(frappe.PermissionError):
            pm_api.reconcile_opening_measurements(boq_header=None)
        with self.assertRaises(frappe.PermissionError):
            pm_api.reconcile_ledger_cached_totals(boq_header=None)
        with self.assertRaises(frappe.PermissionError):
            pm_api.activate_progress_measurement_ledger()

        # Project B operations DENIED for Project A Construction Owner
        with self.assertRaises(frappe.PermissionError):
            pm_api.reconcile_opening_measurements(boq_header=h_b.name)
        with self.assertRaises(frappe.PermissionError):
            pm_api.reconcile_ledger_cached_totals(boq_header=h_b.name)

        # Verify Project B balances & opening count completely untouched
        self.assertEqual(frappe.db.count("Progress Measurement", {"boq_header": h_b.name}), 0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st_b.name, "measured_executed_qty")), 25.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item", item_b.name, "quantity_executed")), 25.0)

        # Delegated single-header cutover on Project A SUCCEEDS for Project A owner
        res_a = pm_api.reconcile_opening_measurements(boq_header=h_a.name, cutover_date=nowdate())
        self.assertEqual(len(res_a["created_openings"]), 1)
        self.assertEqual(res_a["created_openings"][0]["imported_by"], owner_a.name)
        self.assertEqual(frappe.db.count("Progress Measurement", {"boq_header": h_a.name}), 1)
        self.assertEqual(frappe.db.count("Progress Measurement", {"boq_header": h_b.name}), 0)

        # Delegated single-header recovery on Project A repairs Project A only, leaving Project B untouched
        frappe.set_user("Administrator")
        frappe.db.set_value("BOQ Item Stage", st_a.name, "measured_executed_qty", 999.0, update_modified=False)
        frappe.set_user(owner_a.name)
        rec_a = pm_api.reconcile_ledger_cached_totals(boq_header=h_a.name)
        self.assertGreaterEqual(rec_a["drifts_found"], 1)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st_a.name, "measured_executed_qty")), 10.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st_b.name, "measured_executed_qty")), 25.0)
        self.assertEqual(frappe.db.count("Progress Measurement", {"boq_header": h_b.name}), 0)
