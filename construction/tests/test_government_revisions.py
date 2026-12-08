import io
import os
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt, nowdate

from construction.api.boq_api import get_revised_boq_view
from construction.patches.v9_19 import reconcile_phase1a1_planning_and_rollups as repair_patch
from construction.services.boq_operational import (
    get_effective_planning_qty,
    resolve_item_stage_reconciliation,
)
from construction.services.boq_rollup_audit import audit_boq_rollups
from construction.services.boq_valuation import (
    RATE_BASIS_EXCESS_TENDER,
    RATE_BASIS_PROSPECTIVE,
    RATE_BASIS_WHOLE,
)
from construction.services.execution_tree import create_node as create_execution_node
from construction.services.quantity_revisions import (
    approve_quantity_revision,
    compute_file_sha256,
    create_lock_baseline,
    create_new_drawing_work_item,
    create_quantity_revision,
)
from construction.services.revised_boq_queries import get_revised_boq
from construction.services.variation_orders import get_revised_boq_rows
from construction.tests.test_boq_helpers import get_or_create_test_project


class TestGovernmentRevisionsAndSlice1A1(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        self.project = get_or_create_test_project()
        frappe.db.delete("User Scope Context", {"user": "Administrator"})
        self._created_files = []
        self._orig_stage_flag = frappe.db.get_single_value(
            "Construction Settings", "enable_stage_plan_revisions"
        )
        self._orig_scope_flag = frappe.db.get_single_value("Construction Settings", "enable_scope_context")

    def tearDown(self):
        frappe.set_user("Administrator")
        if hasattr(frappe.local, "_boq_perm_scope_dims"):
            frappe.local._boq_perm_scope_dims = {}
        for f in getattr(self, "_created_files", []):
            try:
                path = f.get_full_path()
                if os.path.exists(path):
                    os.remove(path)
                frappe.db.delete("File", {"name": f.name})
            except Exception:
                pass
        self._created_files = []
        frappe.db.rollback()

    def _make_pdf_file(
        self,
        attached_doctype=None,
        attached_name=None,
        is_private=1,
        owner="Administrator",
        pdf_label=None,
        page_count=1,
    ):
        from pypdf import PdfWriter

        writer = PdfWriter()
        for idx in range(page_count):
            writer.add_blank_page(width=72 + idx * 10, height=72 + idx * 10)
        if pdf_label:
            writer.add_metadata({"/Title": str(pdf_label)})
        buf = io.BytesIO()
        writer.write(buf)
        file_doc = frappe.get_doc(
            {
                "doctype": "File",
                "file_name": f"phase1a1_{frappe.generate_hash(length=6)}.pdf",
                "attached_to_doctype": attached_doctype,
                "attached_to_name": attached_name,
                "is_private": is_private,
                "content": buf.getvalue(),
            }
        ).insert(ignore_permissions=True)
        if owner and owner != "Administrator":
            frappe.db.set_value("File", file_doc.name, "owner", owner, update_modified=False)
            file_doc.reload()
        self._created_files.append(file_doc)
        return file_doc

    def _ensure_user(self, email, roles, *, scope_project=None, scope_company=None):
        if frappe.db.exists("User", email):
            user = frappe.get_doc("User", email)
        else:
            user = frappe.get_doc(
                {
                    "doctype": "User",
                    "email": email,
                    "first_name": email.split("@")[0],
                    "enabled": 1,
                    "send_welcome_email": 0,
                }
            ).insert(ignore_permissions=True)
        user.set("roles", [{"role": r} for r in roles])
        user.save(ignore_permissions=True)

        frappe.db.delete("User Scope Context", {"user": email})
        if scope_project or scope_company:
            company = scope_company or (
                frappe.db.get_value("Project", scope_project, "company") if scope_project else None
            )
            frappe.get_doc(
                {
                    "doctype": "User Scope Context",
                    "user": email,
                    "company": company,
                    "project": scope_project,
                }
            ).insert(ignore_permissions=True)
        if hasattr(frappe.local, "_boq_perm_scope_dims"):
            frappe.local._boq_perm_scope_dims = {}
        frappe.clear_cache(user=email)
        return email

    def _make_second_project(self):
        company = frappe.db.get_value("Project", self.project, "company") or frappe.db.get_value(
            "Company", {}, "name"
        )
        name = f"PROJ-1A1-B-{frappe.generate_hash(length=6)}"
        proj = frappe.get_doc(
            {
                "doctype": "Project",
                "project_name": name,
                "company": company,
            }
        ).insert(ignore_permissions=True)
        return proj.name

    def _make_locked_boq(
        self,
        title,
        *,
        project=None,
        quantity=100,
        rate=10,
        factor=1,
        contract_mode="Private Fixed BOQ",
        stages=None,
    ):
        header = frappe.get_doc(
            {
                "doctype": "BOQ Header",
                "title": title,
                "project": project or self.project,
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
        item.factor = factor
        if stages:
            item.has_stages = 1
        item.save(ignore_permissions=True)

        created_stages = []
        for code, name, planned in stages or ():
            st = frappe.get_doc(
                {
                    "doctype": "BOQ Item Stage",
                    "boq_item": item.name,
                    "stage_code": code,
                    "stage_name": name,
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

    def _approve_vo(self, vo):
        vo.status = "Submitted"
        vo.save(ignore_permissions=True)
        vo.status = "Approved by Engineer"
        vo.save(ignore_permissions=True)
        pdf = self._make_pdf_file("Variation Order", vo.name)
        vo.status = "Approved by Client"
        vo.client_approval_document = pdf.name
        vo.save(ignore_permissions=True)
        vo.reload()
        return vo

    def test_banded_excess_1360_vs_whole_1560_ties_out_end_to_end(self):
        # 1) Excess Above Tender Qty: 100 @ 10 + 30 @ 12 = 1,360 (factor = 1)
        header_b, group_b, leaf_b, item_b, _ = self._make_locked_boq(
            "Banded 1360", quantity=100, rate=10, factor=1
        )
        vo_b = frappe.get_doc(
            {
                "doctype": "Variation Order",
                "boq_header": header_b.name,
                "status": "Draft",
                "lines": [
                    {
                        "line_type": "Quantity Change",
                        "boq_item": item_b.name,
                        "revised_qty": 130,
                        "revised_unit_price": 12,
                        "rate_application_basis": RATE_BASIS_EXCESS_TENDER,
                        "rate_change_justification": "Excess above tender priced at 12",
                    }
                ],
            }
        ).insert(ignore_permissions=True)
        self.assertEqual(flt(vo_b.lines[0].revised_line_value), 1360.0)
        self.assertEqual(flt(vo_b.lines[0].line_delta_value), 360.0)
        self.assertEqual(flt(vo_b.total_contract_delta), 360.0)

        self._approve_vo(vo_b)
        item_b.reload()
        header_b.reload()
        group_b.reload()
        leaf_b.reload()

        self.assertEqual(flt(item_b.current_revised_qty), 130.0)
        self.assertEqual(flt(item_b.current_revised_value), 1360.0)
        self.assertEqual(flt(leaf_b.total_revised_value), 1360.0)
        self.assertEqual(flt(group_b.total_revised_value), 1360.0)
        self.assertEqual(flt(header_b.total_revised_value), 1360.0)
        self.assertEqual(flt(header_b.total_contract_value), 1000.0)
        self.assertEqual(flt(group_b.total_contract_value), 1000.0)

        rev_query_row = next(r for r in get_revised_boq(header_b.name) if r.boq_item == item_b.name)
        self.assertEqual(flt(rev_query_row.revised_value), 1360.0)
        vo_rows = get_revised_boq_rows(header_b.name, include_variation=True)
        vo_row = next(r for r in vo_rows if r["boq_item"] == item_b.name)
        self.assertEqual(flt(vo_row["revised_value"]), 1360.0)

        audit = audit_boq_rollups(header_b.name)
        self.assertEqual(audit["header"]["mismatched_fields"], [])
        for srow in audit["structures"]:
            self.assertEqual(srow["mismatched_fields"], [])

        # 2) Whole Quantity (Retroactive): 130 @ 12 = 1,560
        header_w, group_w, _, item_w, _ = self._make_locked_boq("Whole 1560", quantity=100, rate=10, factor=1)
        vo_w = frappe.get_doc(
            {
                "doctype": "Variation Order",
                "boq_header": header_w.name,
                "status": "Draft",
                "lines": [
                    {
                        "line_type": "Quantity Change",
                        "boq_item": item_w.name,
                        "revised_qty": 130,
                        "revised_unit_price": 12,
                        "rate_application_basis": RATE_BASIS_WHOLE,
                        "rate_change_justification": "Whole quantity repriced at 12",
                    }
                ],
            }
        ).insert(ignore_permissions=True)
        self.assertEqual(flt(vo_w.lines[0].revised_line_value), 1560.0)
        self.assertEqual(flt(vo_w.total_contract_delta), 560.0)
        self._approve_vo(vo_w)
        header_w.reload()
        group_w.reload()
        self.assertEqual(flt(header_w.total_revised_value), 1560.0)
        self.assertEqual(flt(group_w.total_revised_value), 1560.0)

    def test_routine_stage_save_succeeds_after_vo_revision_independent_of_flags(self):
        frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", 0)
        frappe.db.set_single_value("Construction Settings", "enable_progress_measurement_ledger", 0)

        header, _, _, item, stages = self._make_locked_boq(
            "C1 Routine Save",
            quantity=100,
            rate=10,
            stages=[("FL-A", "Floor A", 60), ("FL-B", "Floor B", 40)],
        )
        vo = frappe.get_doc(
            {
                "doctype": "Variation Order",
                "boq_header": header.name,
                "status": "Draft",
                "lines": [
                    {
                        "line_type": "Quantity Change",
                        "boq_item": item.name,
                        "revised_qty": 130,
                        "revised_unit_price": 12,
                        "rate_application_basis": RATE_BASIS_EXCESS_TENDER,
                        "rate_change_justification": "Slab extension +30",
                    }
                ],
            }
        ).insert(ignore_permissions=True)
        self._approve_vo(vo)

        item.reload()
        self.assertEqual(item.stage_plan_reconciliation_status, "Unallocated Surplus")
        self.assertEqual(flt(item.stage_plan_variance_qty), 30.0)

        floor_a = frappe.get_doc("BOQ Item Stage", stages[0].name)
        floor_a.measured_executed_qty = 15
        floor_a.percent_complete = 25
        floor_a.stage_status = "In Progress"
        floor_a.save(ignore_permissions=True)
        floor_a.reload()
        self.assertEqual(flt(floor_a.measured_executed_qty), 15.0)

        floor_a.planned_qty = 75
        with self.assertRaises(frappe.ValidationError):
            floor_a.save(ignore_permissions=True)

        floor_a.reload()
        with self.assertRaises(frappe.ValidationError):
            frappe.delete_doc("BOQ Item Stage", floor_a.name, ignore_permissions=True)

    def test_duplicate_vo_item_lines_rejected(self):
        header, _, _, item, _ = self._make_locked_boq("G02 Duplicate VO", quantity=100, rate=10)
        vo = frappe.get_doc(
            {
                "doctype": "Variation Order",
                "boq_header": header.name,
                "status": "Draft",
                "lines": [
                    {"line_type": "Quantity Change", "boq_item": item.name, "revised_qty": 110},
                    {"line_type": "Omission", "boq_item": item.name, "revised_qty": 0},
                ],
            }
        )
        with self.assertRaises(frappe.ValidationError):
            vo.insert(ignore_permissions=True)

    def test_pure_rate_change_classified_and_prospective_requires_effective_qty(self):
        header, _, _, item, _ = self._make_locked_boq(
            "G03 Rate Only",
            quantity=100,
            rate=10,
            contract_mode="Government Direct (Indicative BOQ)",
        )
        rev = create_quantity_revision(
            boq_item=item.name,
            previous_qty=100,
            revised_qty=100,
            contract_unit_price=10,
            revised_unit_price=12,
            revision_source_type="Rate Revision",
            rate_application_basis=RATE_BASIS_WHOLE,
            reason="Government rate adjustment",
        )
        self.assertEqual(rev.revision_type, "Rate Change Only")
        approve_quantity_revision(rev.name)
        item.reload()
        self.assertEqual(flt(item.current_revised_value), 1200.0)

        with self.assertRaises(frappe.ValidationError):
            create_quantity_revision(
                boq_item=item.name,
                previous_qty=100,
                revised_qty=130,
                contract_unit_price=10,
                revised_unit_price=15,
                rate_application_basis=RATE_BASIS_PROSPECTIVE,
                effective_qty=None,
                rate_change_justification="Prospective rate",
            )

    def test_p1_1_migrated_zero_drawing_qty_stays_balanced_and_omission_targets_zero(self):
        # 1) Migrated 60/40 split against commercial qty 100 with Frappe default drawing_revised_qty = 0.0
        header_mig, _, _, item_mig, _ = self._make_locked_boq(
            "P1-1 Migrated 60-40",
            quantity=100,
            rate=10,
            contract_mode="Private Fixed BOQ",
            stages=[("F1", "Floor 1", 60), ("F2", "Floor 2", 40)],
        )
        frappe.db.set_value(
            "BOQ Item",
            item_mig.name,
            {"drawing_revised_qty": 0.0, "last_scope_revision": None},
            update_modified=False,
        )

        # 2) Explicit approved omission (revised_qty = 0) on a Government Direct BOQ with 60/40 stages
        frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", 1)
        header_omit, _, _, item_omit, _ = self._make_locked_boq(
            "P1-1 Explicit Omission",
            quantity=100,
            rate=10,
            contract_mode="Government Direct (Indicative BOQ)",
            stages=[("Z1", "Zone 1", 60), ("Z2", "Zone 2", 40)],
        )
        pdf = self._make_pdf_file("BOQ Header", header_omit.name, is_private=1)
        omit_rev = create_quantity_revision(
            boq_item=item_omit.name,
            previous_qty=100,
            revised_qty=0,
            contract_unit_price=10,
            revised_unit_price=0,
            revision_source_type="Drawing Revision",
            drawing_no="STR-OMIT-01",
            authority_approval_date=nowdate(),
            effective_date=nowdate(),
            supporting_document=pdf.name,
            scope_status="Scope Approved",
            pricing_status="Pending Pricing",
            status="Draft",
        )

        # Verify BEFORE and AFTER rerunning the repair patch twice
        for _run in range(3):
            item_mig.reload()
            item_omit.reload()

            self.assertIsNone(item_mig.last_scope_revision)
            self.assertEqual(flt(get_effective_planning_qty(item_mig.name)), 100.0)
            self.assertEqual(item_mig.stage_plan_reconciliation_status, "Balanced")
            self.assertEqual(flt(item_mig.stage_plan_variance_qty), 0.0)

            self.assertEqual(item_omit.last_scope_revision, omit_rev.name)
            self.assertEqual(flt(get_effective_planning_qty(item_omit.name)), 0.0)
            self.assertEqual(item_omit.stage_plan_reconciliation_status, "Over-Allocated")
            self.assertEqual(flt(item_omit.stage_plan_variance_qty), -100.0)
            # Pending pricing omission preserves prior recognized value (1,000)
            self.assertEqual(flt(item_omit.current_revised_value), 1000.0)
            self.assertEqual(flt(header_omit.reload().total_revised_value), 1000.0)

            repair_patch.execute()

        self.assertEqual(audit_boq_rollups(header_mig.name)["header"]["mismatched_fields"], [])
        self.assertEqual(audit_boq_rollups(header_omit.name)["header"]["mismatched_fields"], [])

    def test_p1_2_stale_revision_pricing_rejected_and_future_effective_date_respected(self):
        frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", 1)
        today = nowdate()
        future_date = add_days(today, 10)

        header, _, _, item, _ = self._make_locked_boq(
            "P1-2 Supersession & Future Eff",
            quantity=100,
            rate=10,
            contract_mode="Government Direct (Indicative BOQ)",
            stages=[("F1", "Floor 1", 60), ("F2", "Floor 2", 40)],
        )
        pdf = self._make_pdf_file("BOQ Header", header.name, is_private=1)

        # Scope-approve Drawing A -> 130 (effective today)
        rev_a = create_quantity_revision(
            boq_item=item.name,
            previous_qty=100,
            revised_qty=130,
            contract_unit_price=10,
            revised_unit_price=10,
            revision_source_type="Drawing Revision",
            drawing_no="DWG-A",
            drawing_revision="Rev 1",
            authority_approval_date=today,
            effective_date=today,
            supporting_document=pdf.name,
            scope_status="Scope Approved",
            pricing_status="Pending Pricing",
            status="Draft",
        )
        item.reload()
        self.assertEqual(item.last_scope_revision, rev_a.name)
        self.assertEqual(flt(get_effective_planning_qty(item.name)), 130.0)

        # Supersede with Drawing B -> 150 (effective today)
        rev_b = create_quantity_revision(
            boq_item=item.name,
            previous_qty=100,
            revised_qty=150,
            contract_unit_price=10,
            revised_unit_price=10,
            revision_source_type="Drawing Revision",
            drawing_no="DWG-B",
            drawing_revision="Rev 2",
            supersedes_drawing_revision=rev_a.name,
            authority_approval_date=today,
            effective_date=today,
            supporting_document=pdf.name,
            scope_status="Scope Approved",
            pricing_status="Pending Pricing",
            status="Draft",
        )
        item.reload()
        self.assertEqual(item.last_scope_revision, rev_b.name)
        self.assertEqual(flt(get_effective_planning_qty(item.name)), 150.0)

        # Attempt to price stale Drawing A MUST be rejected and planning MUST remain 150
        rev_a.reload()
        rev_a.revised_unit_price = 12
        rev_a.rate_application_basis = RATE_BASIS_EXCESS_TENDER
        rev_a.rate_change_justification = "Attempt to price stale Drawing A"
        rev_a.pricing_status = "Commercially Approved"
        rev_a.status = "Approved"
        with self.assertRaises(frappe.ValidationError):
            rev_a.save(ignore_permissions=True)

        with self.assertRaises(frappe.ValidationError):
            approve_quantity_revision(rev_a.name)

        item.reload()
        self.assertEqual(item.last_scope_revision, rev_b.name)
        self.assertEqual(flt(item.drawing_revised_qty), 150.0)
        self.assertEqual(flt(get_effective_planning_qty(item.name)), 150.0)
        self.assertEqual(flt(item.current_revised_qty), 100.0)

        # Pricing current Drawing B succeeds cleanly: 100@10 + 50@12 = 1,600
        rev_b.reload()
        rev_b.revised_unit_price = 12
        rev_b.rate_application_basis = RATE_BASIS_EXCESS_TENDER
        rev_b.rate_change_justification = "Commercial pricing on current Drawing B"
        rev_b.pricing_status = "Commercially Approved"
        rev_b.status = "Approved"
        rev_b.save(ignore_permissions=True)

        item.reload()
        self.assertEqual(flt(item.current_revised_qty), 150.0)
        self.assertEqual(flt(item.current_revised_value), 1600.0)
        self.assertEqual(flt(get_effective_planning_qty(item.name)), 150.0)

        # Future-effective Drawing C (effective_date = today + 10, qty = 180)
        rev_c = create_quantity_revision(
            boq_item=item.name,
            previous_qty=150,
            revised_qty=180,
            contract_unit_price=12,
            revised_unit_price=12,
            revision_source_type="Drawing Revision",
            drawing_no="DWG-C",
            drawing_revision="Rev 3",
            supersedes_drawing_revision=rev_b.name,
            authority_approval_date=today,
            effective_date=future_date,
            supporting_document=pdf.name,
            scope_status="Scope Approved",
            pricing_status="Pending Pricing",
            status="Draft",
        )
        item.reload()
        # Before effective_date: stays at 150 (rev_b)
        self.assertEqual(item.last_scope_revision, rev_b.name)
        self.assertEqual(flt(item.drawing_revised_qty), 150.0)
        self.assertEqual(flt(get_effective_planning_qty(item.name, as_of_date=today)), 150.0)
        self.assertEqual(
            flt(get_effective_planning_qty(item.name, as_of_date=add_days(future_date, -1))), 150.0
        )
        # On effective_date: transitions to 180 (rev_c)
        self.assertEqual(flt(get_effective_planning_qty(item.name, as_of_date=future_date)), 180.0)
        self.assertEqual(rev_c.scope_status, "Scope Approved")

    def test_p1_3_consistent_authority_contract_mode_flag_and_pdf_across_both_entry_points(self):
        project_b = self._make_second_project()
        company_a = frappe.db.get_value("Project", self.project, "company")
        today = nowdate()

        sysmgr_only = self._ensure_user("sysmgr_1a1@example.com", ["System Manager"])
        site_eng = self._ensure_user(
            "siteeng_1a1@example.com",
            ["Site Engineer"],
            scope_project=self.project,
            scope_company=company_a,
        )
        pm_user = self._ensure_user(
            "pm_1a1@example.com",
            ["Project Manager"],
            scope_project=self.project,
            scope_company=company_a,
        )
        owner_user = self._ensure_user(
            "owner_1a1@example.com",
            ["Construction Owner"],
            scope_project=self.project,
            scope_company=company_a,
        )

        # Locked Gov Direct BOQ on Project A
        hdr_a, grp_a, _, item_a, _ = self._make_locked_boq(
            "P1-3 Gov Project A",
            project=self.project,
            quantity=100,
            rate=10,
            contract_mode="Government Direct (Indicative BOQ)",
        )
        # Locked Private Fixed BOQ on Project A
        hdr_priv, grp_priv, _, item_priv, _ = self._make_locked_boq(
            "P1-3 Private Project A",
            project=self.project,
            quantity=100,
            rate=10,
            contract_mode="Private Fixed BOQ",
        )
        # Locked Gov Direct BOQ on Project B (out of pm_user scope)
        hdr_b, grp_b, _, item_b, _ = self._make_locked_boq(
            "P1-3 Gov Project B",
            project=project_b,
            quantity=100,
            rate=10,
            contract_mode="Government Direct (Indicative BOQ)",
        )

        pdf_a = self._make_pdf_file("BOQ Header", hdr_a.name, is_private=1, owner=pm_user)
        pdf_priv = self._make_pdf_file("BOQ Header", hdr_priv.name, is_private=1, owner=pm_user)
        pdf_b = self._make_pdf_file("BOQ Header", hdr_b.name, is_private=1)
        pdf_public = self._make_pdf_file("BOQ Header", hdr_a.name, is_private=0, owner=pm_user)

        frappe.db.set_single_value("Construction Settings", "enable_scope_context", 1)

        def _direct_rev(boq_hdr, boq_item, supporting_doc, qty=120, drawing="DWG-P13"):
            doc = frappe.get_doc(
                {
                    "doctype": "BOQ Quantity Revision",
                    "boq_header": boq_hdr.name,
                    "boq_structure": boq_item.structure,
                    "boq_item": boq_item.name,
                    "revision_source_type": "Drawing Revision",
                    "revision_type": "Increase Within 25%",
                    "revision_date": today,
                    "drawing_no": drawing,
                    "authority_approval_date": today,
                    "effective_date": today,
                    "supporting_document": supporting_doc,
                    "previous_qty": 100,
                    "revised_qty": qty,
                    "contract_unit_price": 10,
                    "revised_unit_price": 10,
                    "scope_status": "Scope Approved",
                    "pricing_status": "Pending Pricing",
                    "status": "Draft",
                }
            )
            return doc.insert()

        # 1) Flag OFF blocks BOTH entry points for in-scope Project Manager
        frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", 0)
        frappe.set_user(pm_user)
        with self.assertRaises(frappe.ValidationError):
            _direct_rev(hdr_a, item_a, pdf_a.name)
        with self.assertRaises(frappe.ValidationError):
            create_new_drawing_work_item(
                boq_header=hdr_a.name,
                parent_structure=grp_a.name,
                title="Flag Off Item",
                unit=item_a.unit,
                quantity=20,
                drawing_no="DWG-OFF",
                authority_approval_date=today,
                supporting_document=pdf_a.name,
            )

        # Enable rollout flag for remaining P1-3 checks
        frappe.set_user("Administrator")
        frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", 1)

        # 2) Plain System Manager (without PM / Construction Owner) is REJECTED on BOTH entry points
        frappe.set_user(sysmgr_only)
        with self.assertRaises(frappe.PermissionError):
            _direct_rev(hdr_a, item_a, pdf_a.name)
        with self.assertRaises(frappe.PermissionError):
            create_new_drawing_work_item(
                boq_header=hdr_a.name,
                parent_structure=grp_a.name,
                title="SysMgr Item",
                unit=item_a.unit,
                quantity=20,
                drawing_no="DWG-SM",
                authority_approval_date=today,
                supporting_document=pdf_a.name,
            )

        # 3) Site Engineer is REJECTED on BOTH entry points
        frappe.set_user(site_eng)
        with self.assertRaises(frappe.PermissionError):
            _direct_rev(hdr_a, item_a, pdf_a.name)
        with self.assertRaises(frappe.PermissionError):
            create_new_drawing_work_item(
                boq_header=hdr_a.name,
                parent_structure=grp_a.name,
                title="SiteEng Item",
                unit=item_a.unit,
                quantity=20,
                drawing_no="DWG-SE",
                authority_approval_date=today,
                supporting_document=pdf_a.name,
            )

        # 4) Out-of-scope Project Manager (Project A user hitting Project B BOQ) is REJECTED on BOTH
        frappe.set_user(pm_user)
        with self.assertRaises(frappe.PermissionError):
            _direct_rev(hdr_b, item_b, pdf_b.name)
        with self.assertRaises(frappe.PermissionError):
            create_new_drawing_work_item(
                boq_header=hdr_b.name,
                parent_structure=grp_b.name,
                title="Cross Project Item",
                unit=item_b.unit,
                quantity=20,
                drawing_no="DWG-XP",
                authority_approval_date=today,
                supporting_document=pdf_b.name,
            )

        # 5) Private Fixed BOQ is REJECTED on BOTH entry points
        with self.assertRaises(frappe.ValidationError):
            _direct_rev(hdr_priv, item_priv, pdf_priv.name)
        with self.assertRaises(frappe.ValidationError):
            create_new_drawing_work_item(
                boq_header=hdr_priv.name,
                parent_structure=grp_priv.name,
                title="Private BOQ Item",
                unit=item_priv.unit,
                quantity=20,
                drawing_no="DWG-PRIV",
                authority_approval_date=today,
                supporting_document=pdf_priv.name,
            )

        # 6) Missing PDF, public PDF, and foreign-BOQ PDF are REJECTED on initial insert & service
        with self.assertRaises(frappe.ValidationError):
            _direct_rev(hdr_a, item_a, None)
        with self.assertRaises(frappe.ValidationError):
            _direct_rev(hdr_a, item_a, pdf_public.name)
        with self.assertRaises(frappe.PermissionError):
            _direct_rev(hdr_a, item_a, pdf_b.name)
        with self.assertRaises(frappe.ValidationError):
            create_new_drawing_work_item(
                boq_header=hdr_a.name,
                parent_structure=grp_a.name,
                title="Public PDF Item",
                unit=item_a.unit,
                quantity=20,
                drawing_no="DWG-PUB",
                authority_approval_date=today,
                supporting_document=pdf_public.name,
            )
        with self.assertRaises(frappe.PermissionError):
            create_new_drawing_work_item(
                boq_header=hdr_a.name,
                parent_structure=grp_a.name,
                title="Foreign PDF Item",
                unit=item_a.unit,
                quantity=20,
                drawing_no="DWG-FOR",
                authority_approval_date=today,
                supporting_document=pdf_b.name,
            )

        # 7) In-scope Project Manager succeeds on BOTH direct doc write and service registration
        pm_rev = _direct_rev(hdr_a, item_a, pdf_a.name, qty=125, drawing="DWG-PM-01")
        self.assertEqual(pm_rev.scope_status, "Scope Approved")
        self.assertEqual(flt(get_effective_planning_qty(item_a.name)), 125.0)

        pm_new = create_new_drawing_work_item(
            boq_header=hdr_a.name,
            parent_structure=grp_a.name,
            title="PM Registered Dewatering",
            unit=item_a.unit,
            quantity=35,
            drawing_no="DWG-PM-02",
            authority_approval_date=today,
            supporting_document=pdf_a.name,
        )
        self.assertTrue(pm_new["success"])
        self.assertFalse(pm_new["deduplicated"])

        # 8) In-scope Construction Owner also succeeds on BOTH
        frappe.set_user(owner_user)
        owner_rev = _direct_rev(hdr_a, item_a, pdf_a.name, qty=140, drawing="DWG-OWN-01")
        self.assertEqual(owner_rev.scope_status, "Scope Approved")
        self.assertEqual(flt(get_effective_planning_qty(item_a.name)), 140.0)

        owner_new = create_new_drawing_work_item(
            boq_header=hdr_a.name,
            parent_structure=grp_a.name,
            title="Owner Registered Shoring",
            unit=item_a.unit,
            quantity=45,
            drawing_no="DWG-OWN-02",
            authority_approval_date=today,
            supporting_document=pdf_a.name,
        )
        self.assertTrue(owner_new["success"])

    def test_p1_4_deterministic_instruction_identity_retry_conflict_and_multi_line_drawing(self):
        frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", 1)
        today = nowdate()
        header, group, _, orig_item, _ = self._make_locked_boq(
            "P1-4 Deterministic Identity",
            quantity=100,
            rate=10,
            contract_mode="Government Direct (Indicative BOQ)",
        )
        pdf = self._make_pdf_file("BOQ Header", header.name, is_private=1)

        # (a) Identical retry WITHOUT explicit source_instruction_key deduplicates cleanly
        res1 = create_new_drawing_work_item(
            boq_header=header.name,
            parent_structure=group.name,
            title="Emergency Dewatering Works",
            unit=orig_item.unit,
            quantity=50,
            drawing_no="STR-DWG-014",
            drawing_revision="Rev C",
            authority_name="Government Resident Engineer",
            authority_approval_ref="ENG-INST-09",
            authority_approval_date=today,
            supporting_document=pdf.name,
        )
        self.assertTrue(res1["success"])
        self.assertFalse(res1["deduplicated"])
        self.assertTrue(res1["source_instruction_key"].startswith("dwg-auto:"))

        res1_retry = create_new_drawing_work_item(
            boq_header=header.name,
            parent_structure=group.name,
            title="Emergency Dewatering Works",
            unit=orig_item.unit,
            quantity=50,
            drawing_no="STR-DWG-014",
            drawing_revision="Rev C",
            authority_name="Government Resident Engineer",
            authority_approval_ref="ENG-INST-09",
            authority_approval_date=today,
            supporting_document=pdf.name,
        )
        self.assertTrue(res1_retry["deduplicated"])
        self.assertEqual(res1_retry["boq_structure"], res1["boq_structure"])
        self.assertEqual(res1_retry["boq_item"], res1["boq_item"])
        self.assertEqual(res1_retry["revision"], res1["revision"])

        # (b) Conflicting payload for the same instruction line is rejected with ValidationError
        with self.assertRaises(frappe.ValidationError):
            create_new_drawing_work_item(
                boq_header=header.name,
                parent_structure=group.name,
                title="Emergency Dewatering Works",
                unit=orig_item.unit,
                quantity=75,  # conflicting quantity!
                drawing_no="STR-DWG-014",
                drawing_revision="Rev C",
                authority_name="Government Resident Engineer",
                authority_approval_ref="ENG-INST-09",
                authority_approval_date=today,
                supporting_document=pdf.name,
            )

        # (c) Two distinct lines from the SAME drawing both register cleanly
        line_1 = create_new_drawing_work_item(
            boq_header=header.name,
            parent_structure=group.name,
            title="Retaining Wall North",
            unit=orig_item.unit,
            quantity=25,
            drawing_no="STR-DWG-020",
            drawing_revision="Rev A",
            authority_approval_ref="ENG-INST-20",
            authority_approval_date=today,
            instruction_line_no="1",
            supporting_document=pdf.name,
        )
        line_2 = create_new_drawing_work_item(
            boq_header=header.name,
            parent_structure=group.name,
            title="Retaining Wall South",
            unit=orig_item.unit,
            quantity=30,
            drawing_no="STR-DWG-020",
            drawing_revision="Rev A",
            authority_approval_ref="ENG-INST-20",
            authority_approval_date=today,
            instruction_line_no="2",
            supporting_document=pdf.name,
        )
        self.assertFalse(line_1["deduplicated"])
        self.assertFalse(line_2["deduplicated"])
        self.assertNotEqual(line_1["boq_item"], line_2["boq_item"])

        # Same instruction_line_no with conflicting title is rejected
        with self.assertRaises(frappe.ValidationError):
            create_new_drawing_work_item(
                boq_header=header.name,
                parent_structure=group.name,
                title="Retaining Wall North Modified",
                unit=orig_item.unit,
                quantity=25,
                drawing_no="STR-DWG-020",
                drawing_revision="Rev A",
                authority_approval_ref="ENG-INST-20",
                authority_approval_date=today,
                instruction_line_no="1",
                supporting_document=pdf.name,
            )

        # Verify two-stage pricing & commercial approval tie-out on res1
        new_item = frappe.get_doc("BOQ Item", res1["boq_item"])
        rev = frappe.get_doc("BOQ Quantity Revision", res1["revision"])
        header.reload()
        group.reload()

        self.assertEqual(flt(new_item.original_qty), 0.0)
        self.assertEqual(flt(new_item.current_revised_qty), 0.0)
        self.assertEqual(flt(new_item.current_revised_value), 0.0)
        self.assertEqual(flt(new_item.drawing_revised_qty), 50.0)
        self.assertEqual(new_item.pricing_status, "Pending Pricing")
        self.assertEqual(new_item.budget_status, "Budget Pending")
        self.assertEqual(flt(header.total_contract_value), 1000.0)
        self.assertEqual(flt(header.total_revised_value), 1000.0)

        rev.revised_qty = 60
        with self.assertRaises(frappe.ValidationError):
            rev.save(ignore_permissions=True)
        rev.reload()

        rev.status = "Approved"
        with self.assertRaises(frappe.ValidationError):
            rev.save(ignore_permissions=True)
        rev.reload()

        rev.revised_unit_price = 200
        rev.rate_change_justification = "Agreed commercial rate analysis"
        rev.pricing_status = "Commercially Approved"
        rev.status = "Approved"
        rev.save(ignore_permissions=True)

        new_item.reload()
        header.reload()
        group.reload()
        self.assertEqual(flt(new_item.current_revised_qty), 50.0)
        self.assertEqual(flt(new_item.current_revised_value), 10000.0)
        self.assertEqual(new_item.pricing_status, "Commercially Approved")
        self.assertEqual(flt(header.total_contract_value), 1000.0)
        self.assertEqual(flt(header.total_revised_value), 11000.0)
        self.assertEqual(audit_boq_rollups(header.name)["header"]["mismatched_fields"], [])

    def test_p2_1_reconcile_patch_reports_invalid_factors_and_propagates_unexpected_errors(self):
        header, _, _, item, _ = self._make_locked_boq(
            "P2-1 Patch Integrity",
            quantity=100,
            rate=10,
            contract_mode="Private Fixed BOQ",
        )
        # Simulate a legacy invalid factor (<= 0): patch explicitly identifies & skips ONLY that header
        frappe.db.sql("UPDATE `tabBOQ Item` SET factor = 0 WHERE name = %s", (item.name,))
        report = repair_patch.reconcile_phase1a1_site_data(run_backfill_defaults=False)
        skipped_headers = [row["boq_header"] for row in report["skipped_invalid_factor_headers"]]
        self.assertIn(header.name, skipped_headers)

        # Restore valid factor -> unexpected errors MUST propagate (never swallowed)
        frappe.db.sql("UPDATE `tabBOQ Item` SET factor = 1 WHERE name = %s", (item.name,))
        with patch.object(
            repair_patch,
            "update_boq_header_totals",
            side_effect=RuntimeError("simulated unexpected rollup failure"),
        ):
            with self.assertRaisesRegex(RuntimeError, "simulated unexpected rollup failure"):
                repair_patch.reconcile_phase1a1_site_data(run_backfill_defaults=False)

    def _assert_planning_read_paths(
        self,
        header_name,
        item_name,
        *,
        expected_target,
        expected_rev,
        expected_variance,
        expected_status,
    ):
        # 1) Direct resolver functions
        self.assertEqual(flt(get_effective_planning_qty(item_name)), expected_target)
        resolved = resolve_item_stage_reconciliation(item_name)
        self.assertEqual(flt(resolved["target_qty"]), expected_target)
        self.assertEqual(resolved["last_scope_revision"], expected_rev)
        self.assertEqual(flt(resolved["variance"]), expected_variance)
        self.assertEqual(resolved["status"], expected_status)

        # 2) Normal BOQ Item Desk form load path (onload keeps stored pointer separate from __onload display)
        loaded_item = frappe.get_doc("BOQ Item", item_name)
        loaded_item.run_method("onload")
        self.assertEqual(
            loaded_item.last_scope_revision,
            frappe.db.get_value("BOQ Item", item_name, "last_scope_revision"),
        )
        self.assertEqual(flt(loaded_item.stage_plan_variance_qty), expected_variance)
        self.assertEqual(loaded_item.stage_plan_reconciliation_status, expected_status)
        self.assertEqual(flt(loaded_item.get_onload("planning_state")["target_qty"]), expected_target)
        self.assertEqual(loaded_item.get_onload("planning_state")["last_scope_revision"], expected_rev)
        self.assertEqual(flt(loaded_item.get_onload("planning_state")["variance"]), expected_variance)

        # 3) Normal Revised BOQ View API presented to Planning / Commercial
        view = get_revised_boq_view(header_name)
        view_row = next(r for r in view["contract_rows"] if r["boq_item"] == item_name)
        self.assertEqual(flt(view_row["planning_qty"]), expected_target)
        self.assertEqual(view_row["last_scope_revision"], expected_rev)
        self.assertEqual(flt(view_row["stage_plan_variance_qty"]), expected_variance)
        self.assertEqual(view_row["stage_plan_reconciliation_status"], expected_status)

        # 4) Revised BOQ query report
        query_row = next(r for r in get_revised_boq(header_name) if r.boq_item == item_name)
        self.assertEqual(flt(query_row.planning_qty), expected_target)
        self.assertEqual(query_row.last_scope_revision, expected_rev)
        self.assertEqual(flt(query_row.stage_plan_variance_qty), expected_variance)
        self.assertEqual(query_row.stage_plan_reconciliation_status, expected_status)

    def test_hoe_1a_first_future_drawing_dated_planning_and_commercial_approval(self):
        frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", 1)
        day_d_minus_1 = "2026-12-10"
        day_d = "2026-12-11"

        with patch("frappe.utils.nowdate", return_value=day_d_minus_1):
            header, _, _, item, _ = self._make_locked_boq(
                "HoE-1A First Future Drawing",
                quantity=100,
                rate=10,
                contract_mode="Government Direct (Indicative BOQ)",
                stages=[("FL-1", "Floor 1", 60), ("FL-2", "Floor 2", 40)],
            )
            pdf = self._make_pdf_file("BOQ Header", header.name, is_private=1, pdf_label="DWG-FUT-180")

            # Scope-approve AND commercially approve drawing for 180 effective on day D
            rev = create_quantity_revision(
                boq_item=item.name,
                previous_qty=100,
                revised_qty=180,
                contract_unit_price=10,
                revised_unit_price=10,
                revision_source_type="Drawing Revision",
                drawing_no="DWG-FUT-180",
                drawing_revision="Rev 1",
                authority_approval_date=day_d_minus_1,
                effective_date=day_d,
                supporting_document=pdf.name,
                scope_status="Scope Approved",
                pricing_status="Pending Pricing",
                status="Draft",
            )
            rev.reload()
            rev.revised_unit_price = 12
            rev.rate_application_basis = RATE_BASIS_EXCESS_TENDER
            rev.rate_change_justification = "Commercial approval ahead of effective date D"
            rev.pricing_status = "Commercially Approved"
            rev.status = "Approved"
            rev.save(ignore_permissions=True)

            # Commercial already updated current_revised_qty = 180 (100@10 + 80@12 = 1,960)
            item.reload()
            self.assertEqual(flt(item.current_revised_qty), 180.0)
            self.assertEqual(flt(item.current_revised_value), 1960.0)

            # On D-1: displayed planning target MUST remain 100 and variance 0 across ALL read paths
            self._assert_planning_read_paths(
                header.name,
                item.name,
                expected_target=100.0,
                expected_rev=None,
                expected_variance=0.0,
                expected_status="Balanced",
            )

        # Advance test clock to D with NO stage save, NO repair patch, NO manual refresh
        with patch("frappe.utils.nowdate", return_value=day_d):
            self._assert_planning_read_paths(
                header.name,
                item.name,
                expected_target=180.0,
                expected_rev=rev.name,
                expected_variance=80.0,
                expected_status="Unallocated Surplus",
            )

    def test_hoe_1b_superseding_future_drawing_priced_on_effective_date_without_refresh(self):
        frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", 1)
        day_d_minus_2 = "2026-12-09"
        day_d_minus_1 = "2026-12-10"
        day_d = "2026-12-11"

        with patch("frappe.utils.nowdate", return_value=day_d_minus_2):
            header, _, _, item, _ = self._make_locked_boq(
                "HoE-1B Superseding Future Drawing",
                quantity=100,
                rate=10,
                contract_mode="Government Direct (Indicative BOQ)",
                stages=[("FL-1", "Floor 1", 60), ("FL-2", "Floor 2", 40)],
            )
            pdf = self._make_pdf_file("BOQ Header", header.name, is_private=1, pdf_label="DWG-BC")

            # Effective drawing B at 150 (Pending Pricing)
            rev_b = create_quantity_revision(
                boq_item=item.name,
                previous_qty=100,
                revised_qty=150,
                contract_unit_price=10,
                revised_unit_price=10,
                revision_source_type="Drawing Revision",
                drawing_no="DWG-B",
                drawing_revision="Rev 1",
                authority_approval_date=day_d_minus_2,
                effective_date=day_d_minus_2,
                supporting_document=pdf.name,
                scope_status="Scope Approved",
                pricing_status="Pending Pricing",
                status="Draft",
            )

        with patch("frappe.utils.nowdate", return_value=day_d_minus_1):
            # Scope-approved drawing C at 180 effective on day D
            rev_c = create_quantity_revision(
                boq_item=item.name,
                previous_qty=100,
                revised_qty=180,
                contract_unit_price=10,
                revised_unit_price=10,
                revision_source_type="Drawing Revision",
                drawing_no="DWG-C",
                drawing_revision="Rev 2",
                supersedes_drawing_revision=rev_b.name,
                authority_approval_date=day_d_minus_1,
                effective_date=day_d,
                supporting_document=pdf.name,
                scope_status="Scope Approved",
                pricing_status="Pending Pricing",
                status="Draft",
            )
            # On D-1: B is effective (150, +50), cached DB last_scope_revision is B
            self._assert_planning_read_paths(
                header.name,
                item.name,
                expected_target=150.0,
                expected_rev=rev_b.name,
                expected_variance=50.0,
                expected_status="Unallocated Surplus",
            )
            self.assertEqual(frappe.db.get_value("BOQ Item", item.name, "last_scope_revision"), rev_b.name)

        # Advance test clock to D WITHOUT any intervening stage save, repair patch, or manual refresh
        with patch("frappe.utils.nowdate", return_value=day_d):
            # Confirm cached DB column is still stale B before pricing
            self.assertEqual(frappe.db.get_value("BOQ Item", item.name, "last_scope_revision"), rev_b.name)

            # Planning read paths MUST already present C (180, +80)
            self._assert_planning_read_paths(
                header.name,
                item.name,
                expected_target=180.0,
                expected_rev=rev_c.name,
                expected_variance=80.0,
                expected_status="Unallocated Surplus",
            )

            # Pricing superseded B after C takes effect MUST be rejected, leaving quantities/values intact
            rev_b.reload()
            rev_b.revised_unit_price = 12
            rev_b.rate_application_basis = RATE_BASIS_EXCESS_TENDER
            rev_b.rate_change_justification = "Stale pricing attempt on B"
            rev_b.pricing_status = "Commercially Approved"
            rev_b.status = "Approved"
            with self.assertRaises(frappe.ValidationError):
                rev_b.save(ignore_permissions=True)

            item.reload()
            header.reload()
            self.assertEqual(flt(item.current_revised_qty), 100.0)
            self.assertEqual(flt(item.current_revised_value), 1000.0)
            self.assertEqual(flt(header.total_revised_value), 1000.0)

            # Pricing C on D succeeds WITHOUT any intervening stage save, patch, or manual refresh
            rev_c.reload()
            rev_c.revised_unit_price = 12
            rev_c.rate_application_basis = RATE_BASIS_EXCESS_TENDER
            rev_c.rate_change_justification = "Commercial approval of effective drawing C on day D"
            rev_c.pricing_status = "Commercially Approved"
            rev_c.status = "Approved"
            rev_c.save(ignore_permissions=True)

            item.reload()
            header.reload()
            self.assertEqual(flt(item.current_revised_qty), 180.0)
            self.assertEqual(flt(item.current_revised_value), 1960.0)
            self.assertEqual(flt(header.total_revised_value), 1960.0)
            self.assertEqual(item.last_scope_revision, rev_c.name)

            self._assert_planning_read_paths(
                header.name,
                item.name,
                expected_target=180.0,
                expected_rev=rev_c.name,
                expected_variance=80.0,
                expected_status="Unallocated Surplus",
            )

            # Pricing B after C is priced also remains rejected and leaves 180 / 1,960 intact
            with self.assertRaises(frappe.ValidationError):
                approve_quantity_revision(rev_b.name)
            item.reload()
            header.reload()
            self.assertEqual(flt(item.current_revised_qty), 180.0)
            self.assertEqual(flt(item.current_revised_value), 1960.0)
            self.assertEqual(flt(header.total_revised_value), 1960.0)

    def test_hoe_2_conflicting_registration_retries_location_and_evidence_identity(self):
        frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", 1)
        today = nowdate()
        header, group, _, orig_item, _ = self._make_locked_boq(
            "HoE-2 Registration Retries",
            quantity=100,
            rate=10,
            contract_mode="Government Direct (Indicative BOQ)",
        )

        # Create real Execution Breakdown Nodes: Tower -> Floor A, Floor B
        tower = create_execution_node(self.project, f"Tower-{frappe.generate_hash(length=5)}", 1)
        floor_a = create_execution_node(
            self.project,
            f"Floor-A-{frappe.generate_hash(length=5)}",
            0,
            tower["name"],
            expected_parent_modified=str(
                frappe.db.get_value("Execution Breakdown Node", tower["name"], "modified")
            ),
        )
        floor_b = create_execution_node(
            self.project,
            f"Floor-B-{frappe.generate_hash(length=5)}",
            0,
            tower["name"],
            expected_parent_modified=str(
                frappe.db.get_value("Execution Breakdown Node", tower["name"], "modified")
            ),
        )

        # Create two distinct valid private PDFs attached to the BOQ Header
        pdf_a = self._make_pdf_file(
            "BOQ Header", header.name, is_private=1, pdf_label="PDF-A-ORIGINAL", page_count=1
        )
        pdf_b = self._make_pdf_file(
            "BOQ Header", header.name, is_private=1, pdf_label="PDF-B-CONFLICT", page_count=2
        )
        sha_a = compute_file_sha256(pdf_a)
        sha_b = compute_file_sha256(pdf_b)
        self.assertNotEqual(sha_a, sha_b)

        instr_key = f"HOE-RETRY:{frappe.generate_hash(length=8)}"
        orig = create_new_drawing_work_item(
            boq_header=header.name,
            parent_structure=group.name,
            title="New Shear Wall Tie",
            unit=orig_item.unit,
            quantity=40,
            drawing_no="STR-RETRY-01",
            drawing_revision="Rev A",
            authority_name="Resident Engineer",
            authority_approval_ref="RE-RETRY-01",
            authority_approval_date=today,
            planned_execution_node=floor_a["name"],
            supporting_document=pdf_a.name,
            source_instruction_key=instr_key,
        )
        self.assertTrue(orig["success"])
        self.assertFalse(orig["deduplicated"])

        rev_doc = frappe.get_doc("BOQ Quantity Revision", orig["revision"])
        copied_file_name = rev_doc.supporting_document
        # Confirm copying PDF A onto the revision created a distinct File record with identical SHA-256
        self.assertNotEqual(copied_file_name, pdf_a.name)
        self.assertEqual(rev_doc.supporting_document_sha256, sha_a)
        self.assertEqual(rev_doc.planned_execution_node, floor_a["name"])
        self.assertEqual(
            frappe.db.get_value("BOQ Item", orig["boq_item"], "planned_execution_node"),
            floor_a["name"],
        )

        def _snapshot_counts():
            return {
                "structures": frappe.db.count("BOQ Structure", {"boq_header": header.name}),
                "items": frappe.db.count("BOQ Item", {"boq_header": header.name}),
                "revisions": frappe.db.count("BOQ Quantity Revision", {"boq_header": header.name}),
                "revision_files": frappe.db.count(
                    "File",
                    {"attached_to_doctype": "BOQ Quantity Revision", "attached_to_name": orig["revision"]},
                ),
                "mapping_audits": frappe.db.count("Execution Mapping Audit", {"boq_item": orig["boq_item"]}),
            }

        counts_before = _snapshot_counts()

        # Retry 1: Floor A, PDF A -> returns exact original structure, item, and revision IDs
        retry_same = create_new_drawing_work_item(
            boq_header=header.name,
            parent_structure=group.name,
            title="New Shear Wall Tie",
            unit=orig_item.unit,
            quantity=40,
            drawing_no="STR-RETRY-01",
            drawing_revision="Rev A",
            authority_name="Resident Engineer",
            authority_approval_ref="RE-RETRY-01",
            authority_approval_date=today,
            planned_execution_node=floor_a["name"],
            supporting_document=pdf_a.name,
            source_instruction_key=instr_key,
        )
        self.assertTrue(retry_same["success"])
        self.assertTrue(retry_same["deduplicated"])
        self.assertEqual(retry_same["boq_structure"], orig["boq_structure"])
        self.assertEqual(retry_same["boq_item"], orig["boq_item"])
        self.assertEqual(retry_same["revision"], orig["revision"])

        # Retry 2: Floor B, PDF A -> rejects location conflict
        with self.assertRaisesRegex(frappe.ValidationError, "planned_execution_node"):
            create_new_drawing_work_item(
                boq_header=header.name,
                parent_structure=group.name,
                title="New Shear Wall Tie",
                unit=orig_item.unit,
                quantity=40,
                drawing_no="STR-RETRY-01",
                drawing_revision="Rev A",
                authority_name="Resident Engineer",
                authority_approval_ref="RE-RETRY-01",
                authority_approval_date=today,
                planned_execution_node=floor_b["name"],
                supporting_document=pdf_a.name,
                source_instruction_key=instr_key,
            )

        # Retry 3: Floor A, different PDF B -> rejects evidence conflict
        with self.assertRaisesRegex(frappe.ValidationError, "supporting_document"):
            create_new_drawing_work_item(
                boq_header=header.name,
                parent_structure=group.name,
                title="New Shear Wall Tie",
                unit=orig_item.unit,
                quantity=40,
                drawing_no="STR-RETRY-01",
                drawing_revision="Rev A",
                authority_name="Resident Engineer",
                authority_approval_ref="RE-RETRY-01",
                authority_approval_date=today,
                planned_execution_node=floor_a["name"],
                supporting_document=pdf_b.name,
                source_instruction_key=instr_key,
            )

        # All three retries leave original mapping, evidence, and record counts completely intact
        self.assertEqual(
            frappe.db.get_value("BOQ Item", orig["boq_item"], "planned_execution_node"),
            floor_a["name"],
        )
        rev_doc.reload()
        self.assertEqual(rev_doc.supporting_document, copied_file_name)
        self.assertEqual(rev_doc.supporting_document_sha256, sha_a)
        self.assertEqual(rev_doc.planned_execution_node, floor_a["name"])
        self.assertEqual(_snapshot_counts(), counts_before)

    def test_desk_onload_after_effective_scope_revision_allows_unrelated_save_and_blocks_direct_edit(self):
        frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", 1)
        day_d_minus_1 = "2026-12-10"
        day_d = "2026-12-11"

        # A) Full end-to-end save on an editable (Pricing) item with an effective Standalone Correction
        with patch("frappe.utils.nowdate", return_value=day_d_minus_1):
            header = frappe.get_doc(
                {
                    "doctype": "BOQ Header",
                    "title": "HoE Desk Onload Pricing Header",
                    "project": self.project,
                    "status": "Draft",
                    "boq_type": "Contract",
                    "contract_mode": "Government Direct (Indicative BOQ)",
                }
            ).insert(ignore_permissions=True)
            sec = frappe.get_doc(
                {
                    "doctype": "BOQ Structure",
                    "boq_header": header.name,
                    "title": "Desk Section",
                    "is_group": 1,
                }
            ).insert(ignore_permissions=True)
            leaf = frappe.get_doc(
                {
                    "doctype": "BOQ Structure",
                    "boq_header": header.name,
                    "title": "Desk Item",
                    "parent_structure": sec.name,
                    "is_group": 0,
                }
            ).insert(ignore_permissions=True)
            item = frappe.get_doc("BOQ Item", {"structure": leaf.name})
            item.quantity = 100
            item.unit = frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos"
            item.contract_unit_price = 10
            item.save(ignore_permissions=True)
            header.status = "Pricing"
            header.save(ignore_permissions=True)

            rev = create_quantity_revision(
                boq_item=item.name,
                previous_qty=100,
                revised_qty=120,
                contract_unit_price=10,
                revised_unit_price=10,
                revision_source_type="Standalone Correction",
                effective_date=day_d,
                scope_status="Scope Approved",
                pricing_status="Pending Pricing",
                status="Draft",
            )
            self.assertIsNone(frappe.db.get_value("BOQ Item", item.name, "last_scope_revision"))

        with patch("frappe.utils.nowdate", return_value=day_d):
            loaded = frappe.get_doc("BOQ Item", item.name)
            loaded.run_method("onload")
            self.assertEqual(loaded.get_onload("planning_state")["last_scope_revision"], rev.name)
            self.assertIsNone(loaded.last_scope_revision)

            loaded.owner_ref_no = "DESK-EDIT-OK"
            loaded.save(ignore_permissions=True)
            loaded.reload()
            self.assertEqual(loaded.owner_ref_no, "DESK-EDIT-OK")
            self.assertIsNone(loaded.last_scope_revision)

            loaded.last_scope_revision = rev.name
            with self.assertRaises(frappe.ValidationError):
                loaded.save(ignore_permissions=True)

        # B) Locked header with Drawing Revision effective on day D: onload keeps display separate from stored pointer
        with patch("frappe.utils.nowdate", return_value=day_d_minus_1):
            locked_hdr, _, _, locked_item, _ = self._make_locked_boq(
                "HoE Desk Onload Locked Drawing",
                quantity=100,
                rate=10,
                contract_mode="Government Direct (Indicative BOQ)",
            )
            pdf = self._make_pdf_file("BOQ Header", locked_hdr.name, is_private=1, pdf_label="DWG-LOCKED")
            dwg_rev = create_quantity_revision(
                boq_item=locked_item.name,
                previous_qty=100,
                revised_qty=150,
                contract_unit_price=10,
                revised_unit_price=10,
                revision_source_type="Drawing Revision",
                drawing_no="DWG-LOCKED",
                drawing_revision="Rev 1",
                authority_approval_date=day_d_minus_1,
                effective_date=day_d,
                supporting_document=pdf.name,
                scope_status="Scope Approved",
                pricing_status="Pending Pricing",
                status="Draft",
            )

        with patch("frappe.utils.nowdate", return_value=day_d):
            loaded_locked = frappe.get_doc("BOQ Item", locked_item.name)
            loaded_locked.run_method("onload")
            self.assertEqual(loaded_locked.get_onload("planning_state")["last_scope_revision"], dwg_rev.name)
            self.assertIsNone(loaded_locked.last_scope_revision)
            # Passes validate_system_valuation_fields() and only hits the Locked header status guard
            with self.assertRaisesRegex(frappe.ValidationError, "BOQ is Locked"):
                loaded_locked.save(ignore_permissions=True)

            loaded_locked_mutated = frappe.get_doc("BOQ Item", locked_item.name)
            loaded_locked_mutated.run_method("onload")
            loaded_locked_mutated.last_scope_revision = dwg_rev.name
            with self.assertRaisesRegex(frappe.ValidationError, "approved revision"):
                loaded_locked_mutated.save(ignore_permissions=True)
