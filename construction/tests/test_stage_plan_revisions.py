import io
import os
import threading
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt, nowdate

from construction.services import stage_plan_revisions as spr_service
from construction.services.boq_operational import (
    get_effective_planning_qty,
    resolve_item_stage_reconciliation,
)
from construction.services.boq_valuation import RATE_BASIS_EXCESS_TENDER
from construction.services.execution_coverage import (
    build_execution_coverage_export,
    get_execution_coverage,
)
from construction.services.execution_mapping import (
    set_item_planned_execution_node,
    set_stage_execution_node,
)
from construction.services.execution_tree import create_node as create_execution_node
from construction.services.quantity_revisions import (
    create_lock_baseline,
    create_quantity_revision,
)
from construction.services.stage_plan_revisions import (
    apply_stage_plan_revision,
    prepare_stage_plan_revision_payload,
    reject_stage_plan_revision,
)
from construction.tests.test_boq_helpers import get_or_create_test_project


class TestStagePlanRevisions(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        self.project = get_or_create_test_project()
        frappe.db.delete("User Scope Context", {"user": "Administrator"})
        self._created_files = []
        self._orig_flag = frappe.db.get_single_value("Construction Settings", "enable_stage_plan_revisions")
        frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", 1)

    def tearDown(self):
        frappe.set_user("Administrator")
        for f in getattr(self, "_created_files", []):
            try:
                p = f.get_full_path()
                if p and os.path.exists(p):
                    os.remove(p)
                frappe.db.delete("File", {"name": f.name})
            except Exception:
                pass
        self._created_files = []
        frappe.db.rollback()

    def _make_pdf_file(self, attached_doctype=None, attached_name=None, label="SPR-PDF"):
        from pypdf import PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(width=72, height=72)
        writer.add_metadata({"/Title": label})
        buf = io.BytesIO()
        writer.write(buf)
        file_doc = frappe.get_doc(
            {
                "doctype": "File",
                "file_name": f"spr_{frappe.generate_hash(length=6)}.pdf",
                "attached_to_doctype": attached_doctype,
                "attached_to_name": attached_name,
                "is_private": 1,
                "content": buf.getvalue(),
            }
        ).insert(ignore_permissions=True)
        self._created_files.append(file_doc)
        return file_doc

    def _make_floors(self):
        tower = create_execution_node(self.project, f"SPR-TWR-{frappe.generate_hash(length=5)}", 1)
        floor_a = create_execution_node(
            self.project,
            f"SPR-FLA-{frappe.generate_hash(length=5)}",
            0,
            tower["name"],
            expected_parent_modified=str(
                frappe.db.get_value("Execution Breakdown Node", tower["name"], "modified")
            ),
        )
        floor_b = create_execution_node(
            self.project,
            f"SPR-FLB-{frappe.generate_hash(length=5)}",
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
        quantity=100,
        rate=10,
        contract_mode="Government Direct (Indicative BOQ)",
        stages=None,
    ):
        header = frappe.get_doc(
            {
                "doctype": "BOQ Header",
                "title": title,
                "project": self.project,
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
        leaf = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header.name,
                "parent_structure": group.name,
                "title": f"{title} Slab",
                "is_group": 0,
            }
        ).insert(ignore_permissions=True)
        item = frappe.get_doc("BOQ Item", {"structure": leaf.name})
        item.quantity = quantity
        item.unit = frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos"
        item.contract_unit_price = rate
        item.est_unit_cost = rate * 0.7
        item.factor = 1
        if stages:
            item.has_stages = 1
        item.save(ignore_permissions=True)

        created_stages = []
        for entry in stages or ():
            code, name, planned = entry[0], entry[1], entry[2]
            exec_node = entry[3] if len(entry) > 3 else None
            st = frappe.get_doc(
                {
                    "doctype": "BOQ Item Stage",
                    "boq_item": item.name,
                    "stage_code": code,
                    "stage_name": name,
                    "execution_node": exec_node,
                    "planned_qty": planned,
                    "measured_executed_qty": 0,
                    "certified_qty": 0,
                    "percent_complete": 0,
                    "stage_status": "Not Started",
                }
            ).insert(ignore_permissions=True)
            created_stages.append(st)

        for status in ("Pricing", "Frozen", "Locked"):
            header.reload()
            header.status = status
            header.save(ignore_permissions=True)
        create_lock_baseline(header.name)
        header.reload()
        item.reload()
        return header, group, leaf, item, created_stages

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
                        "rate_change_justification": f"Qty revision to {revised_qty}",
                    }
                ],
            }
        ).insert(ignore_permissions=True)
        vo.status = "Submitted"
        vo.save(ignore_permissions=True)
        vo.status = "Approved by Engineer"
        vo.save(ignore_permissions=True)
        pdf = self._make_pdf_file("Variation Order", vo.name, label="VO-APPROVAL")
        vo.status = "Approved by Client"
        vo.client_approval_document = pdf.name
        vo.save(ignore_permissions=True)
        item.reload()
        return vo

    def test_atomic_redistribution_60_40_to_80_50_and_invalid_total_80_51_rejected(self):
        header, _, _, item, stages = self._make_locked_boq(
            "SPR 60-40 to 80-50",
            quantity=100,
            rate=10,
            stages=[("FL-A", "Floor A", 60), ("FL-B", "Floor B", 40)],
        )
        self._approve_vo_qty(header, item, 130)
        self.assertEqual(item.stage_plan_reconciliation_status, "Unallocated Surplus")
        self.assertEqual(flt(item.stage_plan_variance_qty), 30.0)

        # 1) Invalid batch total 80 + 51 = 131 != 130 rejected BEFORE any write
        payload_bad = prepare_stage_plan_revision_payload(item.name)
        payload_bad["reason"] = "Invalid sum test"
        payload_bad["lines"][0]["action"] = "Adjust Qty"
        payload_bad["lines"][0]["new_planned_qty"] = 80
        payload_bad["lines"][1]["action"] = "Adjust Qty"
        payload_bad["lines"][1]["new_planned_qty"] = 51
        spr_bad = frappe.get_doc(payload_bad).insert(ignore_permissions=True)

        with self.assertRaises(frappe.ValidationError):
            apply_stage_plan_revision(spr_bad.name)

        # Original 60/40 and Draft status completely untouched
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", stages[0].name, "planned_qty")), 60.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", stages[1].name, "planned_qty")), 40.0)
        self.assertEqual(frappe.db.get_value("Stage Plan Revision", spr_bad.name, "status"), "Draft")

        # 2) Valid atomic redistribution 60/40 -> 80/50 (sum = 130)
        spr_bad.reload()
        spr_bad.lines[1].new_planned_qty = 50
        spr_bad.reason = "Redistribute +30 across Floor A (+20) and Floor B (+10)"
        spr_bad.save(ignore_permissions=True)

        res = apply_stage_plan_revision(spr_bad.name)
        self.assertTrue(res["success"])
        self.assertFalse(res["already_applied"])
        self.assertEqual(flt(res["proposed_allocated_qty"]), 130.0)
        self.assertEqual(flt(res["variance_qty"]), 0.0)

        st_a = frappe.get_doc("BOQ Item Stage", stages[0].name)
        st_b = frappe.get_doc("BOQ Item Stage", stages[1].name)
        item.reload()
        spr_bad.reload()
        self.assertEqual(flt(st_a.planned_qty), 80.0)
        self.assertEqual(flt(st_b.planned_qty), 50.0)
        self.assertEqual(item.stage_plan_reconciliation_status, "Balanced")
        self.assertEqual(flt(item.stage_plan_variance_qty), 0.0)
        self.assertEqual(spr_bad.status, "Applied")
        self.assertEqual(spr_bad.approved_by, "Administrator")
        self.assertTrue(bool(spr_bad.approved_on))

        # 3) Repeated apply is idempotent
        repeat = apply_stage_plan_revision(spr_bad.name)
        self.assertTrue(repeat["success"])
        self.assertTrue(repeat["already_applied"])
        self.assertEqual(repeat["stage_plan_revision"], spr_bad.name)

        # 4) Applied revision is immutable and cannot be deleted or rejected
        spr_bad.reason = "Tampered reason"
        with self.assertRaises(frappe.ValidationError):
            spr_bad.save(ignore_permissions=True)
        spr_bad.reload()
        with self.assertRaises(frappe.ValidationError):
            frappe.delete_doc("Stage Plan Revision", spr_bad.name, ignore_permissions=True)
        with self.assertRaises(frappe.ValidationError):
            reject_stage_plan_revision(spr_bad.name, reason="Cannot reject applied")

    def test_rollback_on_failure_after_first_stage_write_staged_and_first_split(self):
        # Part A: Staged 60/40 -> 80/50 fails AFTER first stage write (60->80)
        header, _, _, item, stages = self._make_locked_boq(
            "SPR Mid-Batch Rollback Staged",
            quantity=100,
            rate=10,
            stages=[("FL-A", "Floor A", 60), ("FL-B", "Floor B", 40)],
        )
        self._approve_vo_qty(header, item, 130)

        payload = prepare_stage_plan_revision_payload(item.name)
        payload["reason"] = "Mid-batch failure test"
        payload["lines"][0]["action"] = "Adjust Qty"
        payload["lines"][0]["new_planned_qty"] = 80
        payload["lines"][1]["action"] = "Adjust Qty"
        payload["lines"][1]["new_planned_qty"] = 50
        spr = frappe.get_doc(payload).insert(ignore_permissions=True)

        real_apply_line = spr_service._apply_stage_line
        calls = {"count": 0, "first_stage_written_qty": None}

        def fail_on_second_line(doc, line, **kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                stage_name = real_apply_line(doc, line, **kwargs)
                # Confirm first stage write genuinely hit DB inside the savepoint
                calls["first_stage_written_qty"] = flt(
                    frappe.db.get_value("BOQ Item Stage", stage_name, "planned_qty")
                )
                return stage_name
            raise RuntimeError("Injected failure after first stage write")

        with patch.object(spr_service, "_apply_stage_line", side_effect=fail_on_second_line):
            with self.assertRaisesRegex(RuntimeError, "Injected failure after first stage write"):
                apply_stage_plan_revision(spr.name)

        # Verify first stage DID write 80 inside savepoint, AND rollback reverted everything!
        self.assertEqual(calls["first_stage_written_qty"], 80.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", stages[0].name, "planned_qty")), 60.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", stages[1].name, "planned_qty")), 40.0)
        item.reload()
        self.assertEqual(item.stage_plan_reconciliation_status, "Unallocated Surplus")
        self.assertEqual(flt(item.stage_plan_variance_qty), 30.0)
        self.assertEqual(frappe.db.get_value("Stage Plan Revision", spr.name, "status"), "Draft")

        # Part B: Un-staged first split with D-A1 Option 3 item mapping -> fail after Stage 1 insert
        _, floor_a, floor_b = self._make_floors()
        header2, _, _, item2, _ = self._make_locked_boq(
            "SPR Mid-Batch Rollback Unstaged",
            quantity=100,
            rate=10,
            stages=None,
        )
        set_item_planned_execution_node(
            item2.name,
            execution_node=floor_a["name"],
            reason="Initial item location",
            expected_modified=str(item2.modified),
        )
        item2.reload()
        self.assertEqual(item2.planned_execution_node, floor_a["name"])
        audit_count_before = frappe.db.count("Execution Mapping Audit", {"boq_item": item2.name})

        spr2 = frappe.get_doc(
            {
                "doctype": "Stage Plan Revision",
                "project": self.project,
                "boq_header": header2.name,
                "boq_item": item2.name,
                "reason": "First split rollback test",
                "lines": [
                    {
                        "action": "Add New Stage",
                        "stage_code": "FL-1",
                        "stage_name": "Floor 1",
                        "new_planned_qty": 60,
                    },
                    {
                        "action": "Add New Stage",
                        "stage_code": "FL-2",
                        "stage_name": "Floor 2",
                        "execution_node": floor_b["name"],
                        "new_planned_qty": 40,
                    },
                ],
            }
        ).insert(ignore_permissions=True)

        calls2 = {"count": 0, "cleared_inside_savepoint": None}

        def fail_on_second_insert(doc, line, **kwargs):
            calls2["count"] += 1
            if calls2["count"] == 1:
                st_name = real_apply_line(doc, line, **kwargs)
                calls2["cleared_inside_savepoint"] = frappe.db.get_value(
                    "BOQ Item", item2.name, "planned_execution_node"
                )
                return st_name
            raise RuntimeError("Injected failure after first stage insert and item default clear")

        with patch.object(spr_service, "_apply_stage_line", side_effect=fail_on_second_insert):
            with self.assertRaisesRegex(RuntimeError, "Injected failure after first stage insert"):
                apply_stage_plan_revision(spr2.name)

        # Confirm item default WAS cleared inside savepoint, then completely rolled back!
        self.assertIsNone(calls2["cleared_inside_savepoint"])
        self.assertEqual(frappe.db.count("BOQ Item Stage", {"boq_item": item2.name}), 0)
        self.assertEqual(
            frappe.db.get_value("BOQ Item", item2.name, "planned_execution_node"), floor_a["name"]
        )
        self.assertEqual(
            frappe.db.count("Execution Mapping Audit", {"boq_item": item2.name}), audit_count_before
        )
        self.assertEqual(frappe.db.get_value("Stage Plan Revision", spr2.name, "status"), "Draft")

    def test_reduction_below_measured_work_planned_8_measured_10_over_plan_2(self):
        # P1-Q2: Plan starts at 10, 10 units measured, drawing reduces plan to 8
        header, _, _, item, stages = self._make_locked_boq(
            "SPR P1-Q2 Reduction 10 to 8",
            quantity=10,
            rate=100,
            contract_mode="Government Direct (Indicative BOQ)",
            stages=[("FL-1", "Floor 1", 10)],
        )
        # Site records 10 measured units
        st = frappe.get_doc("BOQ Item Stage", stages[0].name)
        st.measured_executed_qty = 10
        st.percent_complete = 100
        st.stage_status = "Completed"
        st.save(ignore_permissions=True)

        # Approved drawing cuts quantity from 10 to 8
        pdf = self._make_pdf_file("BOQ Header", header.name, label="DWG-CUT-8")
        create_quantity_revision(
            boq_item=item.name,
            previous_qty=10,
            revised_qty=8,
            contract_unit_price=100,
            revised_unit_price=100,
            revision_source_type="Drawing Revision",
            drawing_no="DWG-CUT-8",
            authority_approval_date=nowdate(),
            effective_date=nowdate(),
            supporting_document=pdf.name,
            scope_status="Scope Approved",
            pricing_status="Pending Pricing",
            status="Draft",
        )
        item.reload()
        self.assertEqual(flt(get_effective_planning_qty(item.name)), 8.0)
        self.assertEqual(item.stage_plan_reconciliation_status, "Over-Allocated")
        self.assertEqual(flt(item.stage_plan_variance_qty), -2.0)

        # Planning applies Stage Plan Revision: FL-1 planned 10 -> 8
        payload = prepare_stage_plan_revision_payload(item.name)
        payload["reason"] = "Client drawing cut from 10 to 8 after pour"
        payload["lines"][0]["action"] = "Adjust Qty"
        payload["lines"][0]["new_planned_qty"] = 8
        spr = frappe.get_doc(payload).insert(ignore_permissions=True)
        res = apply_stage_plan_revision(spr.name)

        self.assertTrue(res["success"])
        self.assertEqual(flt(res["over_plan_warning_qty"]), 2.0)
        self.assertEqual(flt(res["variance_qty"]), 0.0)

        st.reload()
        item.reload()
        spr.reload()
        # Retain all 10 measured, show planned 8, over-plan 2, allocation variance 0
        self.assertEqual(flt(st.planned_qty), 8.0)
        self.assertEqual(flt(st.measured_executed_qty), 10.0)
        self.assertEqual(flt(st.over_plan_qty), 2.0)
        self.assertEqual(flt(st.percent_complete), 100.0)
        self.assertEqual(item.stage_plan_reconciliation_status, "Balanced")
        self.assertEqual(flt(item.stage_plan_variance_qty), 0.0)
        self.assertEqual(flt(spr.over_plan_warning_qty), 2.0)
        self.assertEqual(flt(spr.lines[0].over_plan_qty), 2.0)

    def test_first_split_balanced_redistribution_and_mark_omitted(self):
        _, floor_a, floor_b = self._make_floors()
        header, _, _, item, _ = self._make_locked_boq(
            "SPR First Split & Omission",
            quantity=100,
            rate=10,
            stages=None,
        )
        # Direct-item measurement & initial item location before first split
        frappe.db.set_value("BOQ Item", item.name, "quantity_executed", 12.0, update_modified=False)
        item.reload()
        set_item_planned_execution_node(
            item.name,
            execution_node=floor_a["name"],
            reason="Initial direct-item location",
            expected_modified=str(item.modified),
        )
        item.reload()
        self.assertEqual(item.stage_plan_reconciliation_status, "Not Applicable (Un-Staged)")

        # 1) First split on Locked un-staged item (D-A1 Option 3 inherits Floor A & clears Item default)
        spr_split = frappe.get_doc(
            {
                "doctype": "Stage Plan Revision",
                "project": self.project,
                "boq_header": header.name,
                "boq_item": item.name,
                "reason": "First floor split on locked un-staged item",
                "lines": [
                    {
                        "action": "Add New Stage",
                        "stage_code": "FL-A",
                        "stage_name": "Floor A",
                        "new_planned_qty": 60,
                    },
                    {
                        "action": "Add New Stage",
                        "stage_code": "FL-B",
                        "stage_name": "Floor B",
                        "execution_node": floor_b["name"],
                        "new_planned_qty": 40,
                    },
                ],
            }
        ).insert(ignore_permissions=True)
        res1 = apply_stage_plan_revision(spr_split.name)
        self.assertTrue(res1["success"])

        item.reload()
        self.assertEqual(int(item.has_stages), 1)
        self.assertIsNone(item.planned_execution_node)  # D-A1 Option 3 cleared!
        self.assertEqual(flt(item.quantity_executed), 12.0)  # Direct measurement preserved!
        self.assertEqual(item.stage_plan_reconciliation_status, "Balanced")

        spr_split.reload()
        st_a = frappe.get_doc("BOQ Item Stage", spr_split.lines[0].boq_item_stage)
        st_b = frappe.get_doc("BOQ Item Stage", spr_split.lines[1].boq_item_stage)
        self.assertEqual(st_a.execution_node, floor_a["name"])  # Inherited!
        self.assertEqual(st_b.execution_node, floor_b["name"])

        # 2) Balanced redistribution 60/40 -> 50/50 on already Balanced item
        payload2 = prepare_stage_plan_revision_payload(item.name)
        payload2["reason"] = "Balanced shift 60/40 -> 50/50"
        payload2["lines"][0]["action"] = "Adjust Qty"
        payload2["lines"][0]["new_planned_qty"] = 50
        payload2["lines"][1]["action"] = "Adjust Qty"
        payload2["lines"][1]["new_planned_qty"] = 50
        spr_bal = frappe.get_doc(payload2).insert(ignore_permissions=True)
        self.assertTrue(apply_stage_plan_revision(spr_bal.name)["success"])
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st_a.name, "planned_qty")), 50.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", st_b.name, "planned_qty")), 50.0)

        # 3) Mark Omitted preserves historical measurement & mapping on st_b
        st_b.reload()
        st_b.measured_executed_qty = 5
        st_b.save(ignore_permissions=True)

        payload3 = prepare_stage_plan_revision_payload(item.name)
        payload3["reason"] = "Omit Floor B and consolidate 100 on Floor A"
        payload3["lines"][0]["action"] = "Adjust Qty"
        payload3["lines"][0]["new_planned_qty"] = 100
        payload3["lines"][1]["action"] = "Mark Omitted"
        payload3["lines"][1]["new_planned_qty"] = 0
        spr_omit = frappe.get_doc(payload3).insert(ignore_permissions=True)
        res3 = apply_stage_plan_revision(spr_omit.name)
        self.assertTrue(res3["success"])

        st_a.reload()
        st_b.reload()
        item.reload()
        self.assertEqual(flt(st_a.planned_qty), 100.0)
        self.assertEqual(st_b.stage_plan_status, "Omitted / Closed")
        self.assertEqual(flt(st_b.planned_qty), 0.0)
        self.assertEqual(flt(st_b.measured_executed_qty), 5.0)
        self.assertEqual(st_b.execution_node, floor_b["name"])
        self.assertEqual(item.stage_plan_reconciliation_status, "Balanced")
        self.assertEqual(flt(item.stage_plan_variance_qty), 0.0)

    def test_guards_duplicate_foreign_missing_stale_flag_off_and_forged_status(self):
        header1, _, _, item1, stages1 = self._make_locked_boq(
            "SPR Guards 1", quantity=100, stages=[("S1", "Stage 1", 60), ("S2", "Stage 2", 40)]
        )
        _, _, _, _, stages2 = self._make_locked_boq(
            "SPR Guards 2", quantity=50, stages=[("F1", "Foreign 1", 50)]
        )

        # Forged status = Applied on direct insert rejected
        with self.assertRaises(frappe.ValidationError):
            frappe.get_doc(
                {
                    "doctype": "Stage Plan Revision",
                    "project": self.project,
                    "boq_header": header1.name,
                    "boq_item": item1.name,
                    "status": "Applied",
                    "reason": "Forged apply",
                    "lines": [
                        {"action": "Keep", "boq_item_stage": stages1[0].name, "new_planned_qty": 60},
                        {"action": "Keep", "boq_item_stage": stages1[1].name, "new_planned_qty": 40},
                    ],
                }
            ).insert(ignore_permissions=True)

        # Duplicate stage rejected
        with self.assertRaises(frappe.ValidationError):
            frappe.get_doc(
                {
                    "doctype": "Stage Plan Revision",
                    "project": self.project,
                    "boq_header": header1.name,
                    "boq_item": item1.name,
                    "reason": "Duplicate stage",
                    "lines": [
                        {"action": "Keep", "boq_item_stage": stages1[0].name, "new_planned_qty": 60},
                        {"action": "Keep", "boq_item_stage": stages1[0].name, "new_planned_qty": 40},
                    ],
                }
            ).insert(ignore_permissions=True)

        # Foreign stage rejected
        with self.assertRaises(frappe.ValidationError):
            frappe.get_doc(
                {
                    "doctype": "Stage Plan Revision",
                    "project": self.project,
                    "boq_header": header1.name,
                    "boq_item": item1.name,
                    "reason": "Foreign stage",
                    "lines": [
                        {"action": "Keep", "boq_item_stage": stages2[0].name, "new_planned_qty": 100},
                    ],
                }
            ).insert(ignore_permissions=True)

        # Missing active stage rejected on apply
        spr_missing = frappe.get_doc(
            {
                "doctype": "Stage Plan Revision",
                "project": self.project,
                "boq_header": header1.name,
                "boq_item": item1.name,
                "reason": "Missing S2",
                "lines": [
                    {
                        "action": "Adjust Qty",
                        "boq_item_stage": stages1[0].name,
                        "previous_planned_qty": 60,
                        "new_planned_qty": 100,
                    },
                ],
            }
        ).insert(ignore_permissions=True)
        with self.assertRaisesRegex(frappe.ValidationError, "missing active stage"):
            apply_stage_plan_revision(spr_missing.name)

        # Stale target snapshot rejected when scope changes before apply
        payload_stale = prepare_stage_plan_revision_payload(item1.name)
        payload_stale["reason"] = "Stale target"
        spr_stale = frappe.get_doc(payload_stale).insert(ignore_permissions=True)
        self._approve_vo_qty(header1, item1, 130)
        with self.assertRaisesRegex(frappe.ValidationError, "Stale Stage Plan Revision snapshot"):
            apply_stage_plan_revision(spr_stale.name)

        # Rejecting draft succeeds cleanly
        rej = reject_stage_plan_revision(spr_stale.name, reason="Superseded by VO")
        self.assertTrue(rej["success"])
        self.assertEqual(frappe.db.get_value("Stage Plan Revision", spr_stale.name, "status"), "Rejected")

        # Flag OFF blocks prepare and apply
        frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", 0)
        with self.assertRaises(frappe.ValidationError):
            prepare_stage_plan_revision_payload(item1.name)

    def test_p3_execution_coverage_revised_qty_plan_variance_and_omitted_item(self):
        _, floor_a, floor_b = self._make_floors()
        header, group, _, item_rev, _ = self._make_locked_boq(
            "SPR P3 Coverage",
            quantity=100,
            rate=10,
            stages=[("C1", "Floor A", 60, floor_a["name"]), ("C2", "Floor B", 40, floor_b["name"])],
        )
        # Add a second BOQ Item (omitted) under a second BOQ Header for clean comparison
        header_omit, _, _, item_omit, _ = self._make_locked_boq(
            "SPR P3 Omitted",
            quantity=50,
            rate=10,
            stages=[("O1", "Omit Zone", 50, floor_a["name"])],
        )
        self._approve_vo_qty(header, item_rev, 130)
        pdf_o = self._make_pdf_file("BOQ Header", header_omit.name, label="OMIT-COV")
        create_quantity_revision(
            boq_item=item_omit.name,
            previous_qty=50,
            revised_qty=0,
            contract_unit_price=10,
            revised_unit_price=0,
            revision_source_type="Drawing Revision",
            drawing_no="DWG-OMIT-COV",
            authority_approval_date=nowdate(),
            effective_date=nowdate(),
            supporting_document=pdf_o.name,
            scope_status="Scope Approved",
            pricing_status="Pending Pricing",
            status="Draft",
        )

        cov_rev = get_execution_coverage(project=self.project, boq_header=header.name, view_mode="items")
        row_rev = next(r for r in cov_rev["rows"] if r["name"] == item_rev.name)
        self.assertEqual(flt(row_rev["item_quantity"]), 100.0)
        self.assertEqual(flt(row_rev["revised_qty"]), 130.0)
        self.assertEqual(flt(row_rev["stage_planned_qty_sum"]), 100.0)
        self.assertEqual(flt(row_rev["plan_variance_qty"]), 30.0)
        self.assertFalse(row_rev["is_omitted"])
        # Mapping completeness remains strictly count-based: 2/2 healthy linked
        self.assertEqual(row_rev["healthy_linked"], 2)
        self.assertEqual(row_rev["total_item_stages"], 2)

        cov_omit = get_execution_coverage(
            project=self.project, boq_header=header_omit.name, view_mode="items"
        )
        row_omit = next(r for r in cov_omit["rows"] if r["name"] == item_omit.name)
        self.assertEqual(flt(row_omit["revised_qty"]), 0.0)
        self.assertTrue(row_omit["is_omitted"])
        self.assertEqual(flt(row_omit["plan_variance_qty"]), -50.0)

    def test_stale_floor_assignment_rejected_preserves_new_location_and_audit(self):
        """P1-1: Quantity-only draft prepared on Floor A cannot reverse a later move to Floor B."""
        _, floor_a, floor_b = self._make_floors()
        header, _, _, item, stages = self._make_locked_boq(
            "SPR Stale Floor Move",
            quantity=100,
            rate=10,
            stages=[
                ("FL-1", "Stage 1", 60, floor_a["name"]),
                ("FL-2", "Stage 2", 40, floor_b["name"]),
            ],
        )
        self._approve_vo_qty(header, item, 130)

        # Prepare quantity-only draft while Stage 1 is on Floor A (Keep Stage 1 = 60, Adjust Stage 2 -> 70)
        payload = prepare_stage_plan_revision_payload(item.name)
        self.assertEqual(payload["lines"][0]["previous_execution_node"], floor_a["name"])
        self.assertEqual(payload["lines"][0]["execution_node"], floor_a["name"])
        payload["reason"] = "Quantity-only adjustment on Stage 2"
        payload["lines"][0]["action"] = "Keep"
        payload["lines"][1]["action"] = "Adjust Qty"
        payload["lines"][1]["new_planned_qty"] = 70
        spr = frappe.get_doc(payload).insert(ignore_permissions=True)

        # Another planner moves Stage 1 from Floor A to Floor B before the draft is applied
        st1_mod = str(frappe.db.get_value("BOQ Item Stage", stages[0].name, "modified"))
        set_stage_execution_node(
            stages[0].name,
            execution_node=floor_b["name"],
            reason="Moved Stage 1 to Floor B",
            expected_modified=st1_mod,
        )
        self.assertEqual(
            frappe.db.get_value("BOQ Item Stage", stages[0].name, "execution_node"),
            floor_b["name"],
        )
        audit_count_after_move = frappe.db.count("Execution Mapping Audit", {"project": self.project})

        # Applying the stale draft MUST fail closed and preserve Floor B, original quantities, and audit count
        with self.assertRaises(frappe.ValidationError) as ctx:
            apply_stage_plan_revision(spr.name)
        self.assertIn("execution location changed", str(ctx.exception).lower())

        self.assertEqual(
            frappe.db.get_value("BOQ Item Stage", stages[0].name, "execution_node"),
            floor_b["name"],
        )
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", stages[0].name, "planned_qty")), 60.0)
        self.assertEqual(flt(frappe.db.get_value("BOQ Item Stage", stages[1].name, "planned_qty")), 40.0)
        self.assertEqual(
            frappe.db.count("Execution Mapping Audit", {"project": self.project}),
            audit_count_after_move,
        )
        self.assertEqual(frappe.db.get_value("Stage Plan Revision", spr.name, "status"), "Draft")

    def test_terminal_immutability_freezes_child_snapshots_and_blocks_rejected_delete(self):
        """P1-2: Full terminal business record (including child snapshots) is immutable for Applied and Rejected;
        neither Applied nor Rejected can be deleted."""
        _, floor_a, floor_b = self._make_floors()
        header, _, _, item, stages = self._make_locked_boq(
            "SPR Terminal Freeze 8-10-2",
            quantity=10,
            rate=50,
            stages=[("T-01", "Slab Pour", 10, floor_a["name"])],
        )
        frappe.db.set_value(
            "BOQ Item Stage",
            stages[0].name,
            {"measured_executed_qty": 10.0, "certified_qty": 4.0, "percent_complete": 100.0},
        )
        self._approve_vo_qty(header, item, 8, revised_rate=50)

        payload = prepare_stage_plan_revision_payload(item.name)
        payload["reason"] = "Reduce plan from 10 to 8 (10 measured -> 2 over plan)"
        payload["lines"][0]["action"] = "Adjust Qty"
        payload["lines"][0]["new_planned_qty"] = 8
        spr_applied = frappe.get_doc(payload).insert(ignore_permissions=True)
        apply_stage_plan_revision(spr_applied.name)
        spr_applied.reload()

        # Verify every child snapshot field on Applied is frozen against ordinary doc.save()
        for fieldname, bad_val in (
            ("previous_planned_qty", 99.0),
            ("measured_qty_snapshot", 0.0),
            ("certified_qty_snapshot", 9.0),
            ("over_plan_qty", 0.0),
            ("previous_execution_node", floor_b["name"]),
        ):
            spr_applied.reload()
            setattr(spr_applied.lines[0], fieldname, bad_val)
            with self.assertRaises(frappe.ValidationError, msg=f"Applied save should block {fieldname}"):
                spr_applied.save(ignore_permissions=True)

        # Reload 8/10/2 record and verify original evidence survives intact
        spr_applied.reload()
        self.assertEqual(spr_applied.status, "Applied")
        self.assertEqual(flt(spr_applied.lines[0].previous_planned_qty), 10.0)
        self.assertEqual(flt(spr_applied.lines[0].new_planned_qty), 8.0)
        self.assertEqual(flt(spr_applied.lines[0].measured_qty_snapshot), 10.0)
        self.assertEqual(flt(spr_applied.lines[0].certified_qty_snapshot), 4.0)
        self.assertEqual(flt(spr_applied.lines[0].over_plan_qty), 2.0)
        self.assertEqual(spr_applied.lines[0].previous_execution_node, floor_a["name"])

        # Prepare and Reject a second revision; verify child snapshots frozen AND deletion blocked
        payload_rej = prepare_stage_plan_revision_payload(item.name)
        payload_rej["reason"] = "Draft to reject"
        spr_rej = frappe.get_doc(payload_rej).insert(ignore_permissions=True)
        reject_stage_plan_revision(spr_rej.name, reason="Superseded draft")
        spr_rej.reload()
        self.assertEqual(spr_rej.status, "Rejected")

        for fieldname, bad_val in (
            ("previous_planned_qty", 123.0),
            ("measured_qty_snapshot", 0.0),
            ("certified_qty_snapshot", 99.0),
            ("over_plan_qty", 0.0),
            ("previous_execution_node", floor_b["name"]),
        ):
            spr_rej.reload()
            setattr(spr_rej.lines[0], fieldname, bad_val)
            with self.assertRaises(frappe.ValidationError, msg=f"Rejected save should block {fieldname}"):
                spr_rej.save(ignore_permissions=True)

        spr_rej.reload()
        with self.assertRaises(frappe.ValidationError):
            frappe.delete_doc("Stage Plan Revision", spr_rej.name, ignore_permissions=True)
        self.assertTrue(frappe.db.exists("Stage Plan Revision", spr_rej.name))

    def test_p3_coverage_scoped_user_hidden_stage_omitted_stage_and_exports(self):
        """P1-3: Ordinary scoped user with 1 visible active stage, 1 hidden active stage, and 1 omitted stage:
        - Omitted / Closed stage excluded from active mapping counts, rows, and exports.
        - Partial visibility suppresses whole-item Plan Variance (zero hidden-stage disclosure).
        - Both Desk payload and CSV/XLSX exports use the agreed 'Original Qty' label."""
        import csv

        import openpyxl

        created_headers = []
        created_nodes = []
        created_user = None
        try:
            tower, floor_a, floor_b = self._make_floors()
            created_nodes.extend([floor_a["name"], floor_b["name"], tower["name"]])
            header, _, _, item, stages = self._make_locked_boq(
                f"SPR P3 Scoped Coverage {frappe.generate_hash(length=5)}",
                quantity=100,
                rate=10,
                stages=[
                    ("VIS-1", "Visible Active Stage", 60, floor_a["name"]),
                    ("HID-2", "Hidden Active Stage", 40, floor_b["name"]),
                    ("OMT-3", "Omitted Historical Stage", 0, floor_a["name"]),
                ],
            )
            created_headers.append(header.name)
            # Mark stage 3 as Omitted / Closed (historical) and approve VO 100 -> 130
            frappe.db.set_value("BOQ Item Stage", stages[2].name, "stage_plan_status", "Omitted / Closed")
            self._approve_vo_qty(header, item, 130)

            # 1) Full-visibility Administrator sees 2 active stages (60 + 40 = 100), excludes OMT-3, variance = +30
            cov_admin = get_execution_coverage(
                project=self.project, boq_header=header.name, view_mode="items"
            )
            self.assertFalse(cov_admin["population_summary"]["partial_visibility"])
            self.assertEqual(cov_admin["summary"]["total_stages"], 2)
            admin_row = next(r for r in cov_admin["rows"] if r["name"] == item.name)
            self.assertEqual(admin_row["total_item_stages"], 2)
            self.assertEqual(admin_row["healthy_linked"], 2)
            self.assertEqual(flt(admin_row["stage_planned_qty_sum"]), 100.0)
            self.assertEqual(flt(admin_row["plan_variance_qty"]), 30.0)
            self.assertFalse(admin_row["plan_variance_suppressed"])

            # 2) Ordinary scoped user (Site Engineer + active User Scope Context + User Permissions
            #    granting VIS-1 and OMT-3, hiding HID-2). Commit so FreshAuthorityReader's independent
            #    read connection verifies real committed authority rows (cleaned up in finally).
            email = f"p3_scoped_{frappe.generate_hash(length=6)}@example.com"
            user = frappe.get_doc(
                {
                    "doctype": "User",
                    "email": email,
                    "first_name": "P3",
                    "last_name": "Scoped",
                    "enabled": 1,
                    "user_type": "System User",
                    "send_welcome_email": 0,
                    "roles": [{"role": "Site Engineer"}, {"role": "Projects User"}],
                }
            ).insert(ignore_permissions=True)
            created_user = user.name
            company = frappe.db.get_value("Project", self.project, "company")
            frappe.get_doc(
                {
                    "doctype": "User Scope Context",
                    "user": user.name,
                    "company": company,
                    "project": self.project,
                }
            ).insert(ignore_permissions=True)
            for allowed_stage in (stages[0].name, stages[2].name):
                frappe.get_doc(
                    {
                        "doctype": "User Permission",
                        "user": user.name,
                        "allow": "BOQ Item Stage",
                        "for_value": allowed_stage,
                        "apply_to_all_doctypes": 0,
                        "applicable_for": "BOQ Item Stage",
                    }
                ).insert(ignore_permissions=True)
            frappe.db.commit()

            frappe.set_user(user.name)
            cov_stages = get_execution_coverage(
                project=self.project, boq_header=header.name, view_mode="stages"
            )
            stage_names = [r["name"] for r in cov_stages["rows"]]
            self.assertEqual(stage_names, [stages[0].name])
            self.assertNotIn(stages[1].name, stage_names)  # hidden stage
            self.assertNotIn(stages[2].name, stage_names)  # omitted stage

            cov_items = get_execution_coverage(
                project=self.project, boq_header=header.name, view_mode="items"
            )
            self.assertTrue(cov_items["population_summary"]["partial_visibility"])
            self.assertEqual(cov_items["summary"]["total_stages"], 1)
            scoped_row = next(r for r in cov_items["rows"] if r["name"] == item.name)
            self.assertEqual(scoped_row["total_item_stages"], 1)
            self.assertEqual(scoped_row["healthy_linked"], 1)
            self.assertEqual(flt(scoped_row["stage_planned_qty_sum"]), 60.0)
            self.assertEqual(flt(scoped_row["item_quantity"]), 100.0)
            self.assertEqual(flt(scoped_row["revised_qty"]), 130.0)
            self.assertIsNone(scoped_row["plan_variance_qty"])
            self.assertTrue(scoped_row["plan_variance_suppressed"])

            # Verify CSV export
            csv_exp = build_execution_coverage_export(
                project=self.project, boq_header=header.name, view_mode="items", export_format="csv"
            )
            csv_text = csv_exp["filecontent"].decode("utf-8-sig")
            csv_rows = list(csv.reader(io.StringIO(csv_text)))
            header_idx = next(i for i, r in enumerate(csv_rows) if r and r[0] == "BOQ Item")
            csv_headers = csv_rows[header_idx]
            csv_data = csv_rows[header_idx + 1]
            self.assertIn("Original Qty", csv_headers)
            self.assertNotIn("Item Qty", csv_headers)
            self.assertIn("Revised Qty", csv_headers)
            self.assertIn("Plan Variance", csv_headers)
            self.assertEqual(csv_data[csv_headers.index("Plan Variance")], "")
            self.assertEqual(csv_data[csv_headers.index("Total Item Stages")], "1")
            csv_meta = {r[0]: r[1] for r in csv_rows[:header_idx] if len(r) >= 2}
            self.assertEqual(csv_meta.get("Summary — Plan Variance"), "Suppressed (Partial Visibility)")

            # Verify XLSX export
            xlsx_exp = build_execution_coverage_export(
                project=self.project, boq_header=header.name, view_mode="items", export_format="xlsx"
            )
            wb = openpyxl.load_workbook(io.BytesIO(xlsx_exp["filecontent"]), read_only=True)
            ws = wb.active
            xlsx_rows = [list(row) for row in ws.iter_rows(values_only=True)]
            wb.close()
            xh_idx = next(i for i, r in enumerate(xlsx_rows) if r and r[0] == "BOQ Item")
            xlsx_headers = xlsx_rows[xh_idx]
            xlsx_data = xlsx_rows[xh_idx + 1]
            self.assertIn("Original Qty", xlsx_headers)
            self.assertNotIn("Item Qty", xlsx_headers)
            self.assertIn("Revised Qty", xlsx_headers)
            self.assertIn("Plan Variance", xlsx_headers)
            self.assertIn(xlsx_data[xlsx_headers.index("Plan Variance")], ("", None))
            self.assertEqual(xlsx_data[xlsx_headers.index("Total Item Stages")], 1)
            xlsx_meta = {r[0]: r[1] for r in xlsx_rows[:xh_idx] if len(r) >= 2 and r[0]}
            self.assertEqual(xlsx_meta.get("Summary — Plan Variance"), "Suppressed (Partial Visibility)")
        finally:
            frappe.set_user("Administrator")
            if self._orig_flag is not None:
                frappe.db.set_single_value(
                    "Construction Settings", "enable_stage_plan_revisions", self._orig_flag
                )
            if created_user:
                frappe.db.delete("User Permission", {"user": created_user})
                frappe.db.delete("User Scope Context", {"user": created_user})
                frappe.db.delete("Has Role", {"parent": created_user})
                frappe.db.delete("User", {"name": created_user})
            for hname in created_headers:
                vo_names = frappe.get_all("Variation Order", {"boq_header": hname}, pluck="name") or [
                    "__none__"
                ]
                frappe.db.delete("VO Line", {"parent": ("in", vo_names)})
                frappe.db.delete("Variation Order", {"boq_header": hname})
                frappe.db.delete("BOQ Quantity Revision", {"boq_header": hname})
                frappe.db.delete("BOQ Item Stage", {"boq_header": hname})
                frappe.db.delete("BOQ Item", {"boq_header": hname})
                frappe.db.delete("BOQ Structure", {"boq_header": hname})
                frappe.db.delete("BOQ Header", {"name": hname})
            for nname in created_nodes:
                frappe.db.delete("Execution Breakdown Node", {"name": nname})
            for fdoc in list(self._created_files):
                try:
                    p = fdoc.get_full_path()
                    if p and os.path.exists(p):
                        os.remove(p)
                    frappe.db.delete("File", {"name": fdoc.name})
                except Exception:
                    pass
            self._created_files = []
            frappe.db.commit()

    def test_independent_connection_concurrency_two_plans_and_scope_revision(self):
        """Exercise real independent DB connections for:
        (A) two concurrent Stage Plan Revisions on the same BOQ Item, and
        (B) a Stage Plan Revision concurrent with a simultaneous scope revision.
        """
        site = frappe.local.site
        created_headers = []
        created_files = []
        old_flag = frappe.db.get_single_value("Construction Settings", "enable_stage_plan_revisions")

        try:
            frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", 1)

            # Fixture A: Two concurrent Stage Plan Revisions (80/50 vs 75/55) from same 60/40 snapshot
            h_a, _, _, item_a, stages_a = self._make_locked_boq(
                f"SPR-CONC-A-{frappe.generate_hash(length=5)}",
                quantity=100,
                rate=10,
                stages=[("CA-1", "Floor A", 60), ("CA-2", "Floor B", 40)],
            )
            created_headers.append(h_a.name)
            self._approve_vo_qty(h_a, item_a, 130)

            p1 = prepare_stage_plan_revision_payload(item_a.name)
            p1["reason"] = "Concurrent plan 80/50"
            p1["lines"][0]["action"] = "Adjust Qty"
            p1["lines"][0]["new_planned_qty"] = 80
            p1["lines"][1]["action"] = "Adjust Qty"
            p1["lines"][1]["new_planned_qty"] = 50
            spr_1 = frappe.get_doc(p1).insert(ignore_permissions=True)

            p2 = prepare_stage_plan_revision_payload(item_a.name)
            p2["reason"] = "Concurrent plan 75/55"
            p2["lines"][0]["action"] = "Adjust Qty"
            p2["lines"][0]["new_planned_qty"] = 75
            p2["lines"][1]["action"] = "Adjust Qty"
            p2["lines"][1]["new_planned_qty"] = 55
            spr_2 = frappe.get_doc(p2).insert(ignore_permissions=True)

            # Fixture B: Stage Plan Revision (80/50 -> 130) concurrent with Scope Revision (130 -> 160)
            h_b, _, _, item_b, stages_b = self._make_locked_boq(
                f"SPR-CONC-B-{frappe.generate_hash(length=5)}",
                quantity=100,
                rate=10,
                stages=[("CB-1", "Floor A", 60), ("CB-2", "Floor B", 40)],
            )
            created_headers.append(h_b.name)
            self._approve_vo_qty(h_b, item_b, 130)
            pdf_b = self._make_pdf_file("BOQ Header", h_b.name, label="CONC-SCOPE-160")
            created_files.append(pdf_b)

            pb = prepare_stage_plan_revision_payload(item_b.name)
            pb["reason"] = "Concurrent plan vs scope revision"
            pb["lines"][0]["action"] = "Adjust Qty"
            pb["lines"][0]["new_planned_qty"] = 80
            pb["lines"][1]["action"] = "Adjust Qty"
            pb["lines"][1]["new_planned_qty"] = 50
            spr_b = frappe.get_doc(pb).insert(ignore_permissions=True)

            # Commit fixtures so independent MariaDB connections can see them
            frappe.db.commit()

            def _run_in_independent_conn(fn, barrier, out_dict, key):
                frappe.init(site=site)
                frappe.connect()
                frappe.set_user("Administrator")
                try:
                    barrier.wait(timeout=10)
                    res = fn()
                    frappe.db.commit()
                    out_dict[key] = {"ok": True, "result": res}
                except Exception as exc:
                    frappe.db.rollback()
                    out_dict[key] = {"ok": False, "error_type": type(exc).__name__, "error": str(exc)}
                finally:
                    frappe.destroy()

            # Execute Scenario A: 2 independent connections racing to apply spr_1 vs spr_2
            barrier_a = threading.Barrier(2)
            out_a = {}
            t1 = threading.Thread(
                target=_run_in_independent_conn,
                args=(lambda: apply_stage_plan_revision(spr_1.name), barrier_a, out_a, "spr_1"),
            )
            t2 = threading.Thread(
                target=_run_in_independent_conn,
                args=(lambda: apply_stage_plan_revision(spr_2.name), barrier_a, out_a, "spr_2"),
            )
            t1.start()
            t2.start()
            t1.join(timeout=30)
            t2.join(timeout=30)

            self.assertIn("spr_1", out_a)
            self.assertIn("spr_2", out_a)
            # Exactly one wins; the loser is rejected cleanly (never both Applied!)
            successes_a = [k for k, v in out_a.items() if v["ok"]]
            failures_a = [k for k, v in out_a.items() if not v["ok"]]
            self.assertEqual(len(successes_a), 1, f"Expected 1 winner, got {out_a}")
            self.assertEqual(len(failures_a), 1, f"Expected 1 clean rejection, got {out_a}")

            frappe.db.rollback()  # Refresh parent read view after committed worker threads
            st_a1 = flt(frappe.db.get_value("BOQ Item Stage", stages_a[0].name, "planned_qty"))
            st_a2 = flt(frappe.db.get_value("BOQ Item Stage", stages_a[1].name, "planned_qty"))
            self.assertIn((st_a1, st_a2), {(80.0, 50.0), (75.0, 55.0)})
            self.assertEqual(st_a1 + st_a2, 130.0)
            self.assertEqual(
                frappe.db.get_value("BOQ Item", item_a.name, "stage_plan_reconciliation_status"),
                "Balanced",
            )

            # Execute Scenario B: Stage Plan Revision vs simultaneous Scope Revision (130 -> 160)
            barrier_b = threading.Barrier(2)
            out_b = {}

            def _apply_scope_160():
                rev = create_quantity_revision(
                    boq_item=item_b.name,
                    previous_qty=130,
                    revised_qty=160,
                    contract_unit_price=12,
                    revised_unit_price=12,
                    revision_source_type="Drawing Revision",
                    drawing_no="DWG-CONC-160",
                    authority_approval_date=nowdate(),
                    effective_date=nowdate(),
                    supporting_document=pdf_b.name,
                    scope_status="Scope Approved",
                    pricing_status="Pending Pricing",
                    status="Draft",
                )
                return rev.name

            tb1 = threading.Thread(
                target=_run_in_independent_conn,
                args=(lambda: apply_stage_plan_revision(spr_b.name), barrier_b, out_b, "spr_b"),
            )
            tb2 = threading.Thread(
                target=_run_in_independent_conn,
                args=(_apply_scope_160, barrier_b, out_b, "scope_160"),
            )
            tb1.start()
            tb2.start()
            tb1.join(timeout=30)
            tb2.join(timeout=30)

            self.assertIn("spr_b", out_b)
            self.assertIn("scope_160", out_b)
            # At least one must succeed; both must never produce an inconsistent state
            self.assertTrue(out_b["spr_b"]["ok"] or out_b["scope_160"]["ok"], f"Both failed: {out_b}")

            frappe.db.rollback()
            resolved_b = resolve_item_stage_reconciliation(item_b.name)
            st_b1 = flt(frappe.db.get_value("BOQ Item Stage", stages_b[0].name, "planned_qty"))
            st_b2 = flt(frappe.db.get_value("BOQ Item Stage", stages_b[1].name, "planned_qty"))
            # Verify strict consistency between live target, stage sum, and reconciliation status
            self.assertEqual(flt(resolved_b["allocated_qty"]), st_b1 + st_b2)
            if out_b["scope_160"]["ok"] and not out_b["spr_b"]["ok"]:
                self.assertEqual(flt(resolved_b["target_qty"]), 160.0)
                self.assertEqual((st_b1, st_b2), (60.0, 40.0))
                self.assertEqual(flt(resolved_b["variance"]), 60.0)
            elif out_b["spr_b"]["ok"] and not out_b["scope_160"]["ok"]:
                self.assertEqual(flt(resolved_b["target_qty"]), 130.0)
                self.assertEqual((st_b1, st_b2), (80.0, 50.0))
                self.assertEqual(flt(resolved_b["variance"]), 0.0)
            else:
                # SPR committed 80/50 first, then scope_160 committed cleanly after!
                self.assertEqual(flt(resolved_b["target_qty"]), 160.0)
                self.assertEqual((st_b1, st_b2), (80.0, 50.0))
                self.assertEqual(flt(resolved_b["variance"]), 30.0)
        finally:
            frappe.set_user("Administrator")
            if old_flag is not None:
                frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", old_flag)
            for hname in created_headers:
                spr_names = frappe.get_all("Stage Plan Revision", {"boq_header": hname}, pluck="name") or [
                    "__none__"
                ]
                frappe.db.delete("Stage Plan Revision Line", {"parent": ("in", spr_names)})
                frappe.db.delete("Stage Plan Revision", {"boq_header": hname})
                vo_names = frappe.get_all("Variation Order", {"boq_header": hname}, pluck="name") or [
                    "__none__"
                ]
                frappe.db.delete("VO Line", {"parent": ("in", vo_names)})
                frappe.db.delete("Variation Order", {"boq_header": hname})
                frappe.db.delete("BOQ Quantity Revision", {"boq_header": hname})
                frappe.db.delete("BOQ Item Stage", {"boq_header": hname})
                frappe.db.delete("BOQ Item", {"boq_header": hname})
                frappe.db.delete("BOQ Structure", {"boq_header": hname})
                frappe.db.delete("BOQ Header", {"name": hname})
            for fdoc in created_files:
                try:
                    p = fdoc.get_full_path()
                    if p and os.path.exists(p):
                        os.remove(p)
                    frappe.db.delete("File", {"name": fdoc.name})
                except Exception:
                    pass
            frappe.db.commit()
