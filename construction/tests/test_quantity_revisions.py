import os

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from construction.services.quantity_revisions import (
    apply_approved_revision,
    approve_quantity_revision,
    create_lock_baseline,
    create_quantity_revision,
    create_variation_item_revision,
    get_current_qty,
    get_current_unit_price,
    update_boq_header_totals,
)
from construction.services.revised_boq_queries import (
    get_omitted_items,
    get_original_boq,
    get_quantity_history,
    get_revised_boq,
    get_variation_items,
    get_vo_impact,
)
from construction.tests.test_boq_helpers import get_or_create_test_project


class TestQuantityRevisions(FrappeTestCase):
    def setUp(self):
        self.project = get_or_create_test_project()
        frappe.db.delete("User Scope Context", {"user": "Administrator"})
        self._created_files = []

    def tearDown(self):
        if hasattr(self, "_created_files"):
            for f in self._created_files:
                try:
                    path = f.get_full_path()
                    if os.path.exists(path):
                        os.remove(path)
                    frappe.db.delete("File", {"name": f.name})
                except Exception:
                    pass
            self._created_files = []
        frappe.db.rollback()

    def _create_valid_pdf_file(self, attached_doctype, attached_name):
        import io
        import os

        from pypdf import PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(width=72, height=72)
        buf = io.BytesIO()
        writer.write(buf)
        pdf_content = buf.getvalue()

        file_doc = frappe.get_doc(
            {
                "doctype": "File",
                "file_name": f"approval_{frappe.generate_hash(length=6)}.pdf",
                "attached_to_doctype": attached_doctype,
                "attached_to_name": attached_name,
                "is_private": 1,
                "content": pdf_content,
            }
        )
        file_doc.insert(ignore_permissions=True)
        self._created_files.append(file_doc)
        return file_doc

    def _make_boq_item(self, title, quantity=100, rate=50):
        header = frappe.get_doc(
            {
                "doctype": "BOQ Header",
                "title": title,
                "project": self.project,
                "status": "Draft",
                "boq_type": "Tender",
            }
        ).insert(ignore_permissions=True)
        structure = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header.name,
                "title": f"{title} Item",
                "is_group": 0,
            }
        ).insert(ignore_permissions=True)
        item = frappe.get_doc("BOQ Item", {"structure": structure.name})
        item.quantity = quantity
        item.unit = frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos"
        item.contract_unit_price = rate
        item.save(ignore_permissions=True)
        return header, item

    def _move_header_to_locked(self, header_name):
        header = frappe.get_doc("BOQ Header", header_name)
        for status in ("Pricing", "Frozen", "Locked"):
            header.status = status
            header.save(ignore_permissions=True)
        # Explicitly create baseline for tests
        from construction.services.quantity_revisions import create_lock_baseline

        create_lock_baseline(header_name)
        return header

    def _make_vo(
        self, header_name, item_name, revised_qty=None, revised_rate=None, line_type="Quantity Change"
    ):
        item = frappe.get_doc("BOQ Item", item_name)
        line = {
            "doctype": "VO Line",
            "line_type": line_type,
            "boq_item": item_name if line_type != "New Item" else None,
        }
        if revised_qty is not None:
            line["revised_qty"] = revised_qty
        if revised_rate:
            line["revised_unit_price"] = revised_rate
        return frappe.get_doc(
            {
                "doctype": "Variation Order",
                "boq_header": header_name,
                "status": "Draft",
                "lines": [line],
            }
        )

    def _approve_to_engineer(self, vo):
        vo.status = "Submitted"
        vo.save(ignore_permissions=True)
        vo.status = "Approved by Engineer"
        vo.save(ignore_permissions=True)
        vo.reload()
        return vo

    def _approve_by_client(self, vo):
        file_doc = self._create_valid_pdf_file("Variation Order", vo.name)
        vo.status = "Approved by Client"
        vo.client_approval_document = file_doc.name
        vo.save(ignore_permissions=True)
        vo.reload()
        return vo

    def test_locking_boq_creates_baseline_revisions(self):
        header, item = self._make_boq_item("Baseline Test", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        # Reload header to check if on_update fired
        header.reload()
        self.assertIsNotNone(header.locked_by)
        self.assertIsNotNone(header.locked_date)

        # Check baseline revision exists
        revisions = frappe.get_all(
            "BOQ Quantity Revision",
            filters={"boq_item": item.name, "revision_type": "Original Lock"},
            fields=["name", "previous_qty", "revised_qty", "status"],
        )
        self.assertEqual(len(revisions), 1)
        self.assertEqual(revisions[0].previous_qty, 0)
        self.assertEqual(revisions[0].revised_qty, 100)
        self.assertEqual(revisions[0].status, "Approved")

        # Check BOQ Item has original and current qty
        item.reload()
        self.assertEqual(item.original_qty, 100)
        self.assertEqual(item.current_revised_qty, 100)
        self.assertEqual(item.current_revised_unit_price, 50)

    def test_re_saving_locked_boq_does_not_duplicate_baseline(self):
        header, _item = self._make_boq_item("Baseline Dup", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        # Count baseline revisions using SQL
        count1 = frappe.db.sql(
            "SELECT COUNT(*) FROM `tabBOQ Quantity Revision` WHERE boq_header = %s AND revision_type = 'Original Lock'",
            header.name,
        )[0][0]

        # Save header again
        header = frappe.get_doc("BOQ Header", header.name)
        header.save(ignore_permissions=True)

        count2 = frappe.db.sql(
            "SELECT COUNT(*) FROM `tabBOQ Quantity Revision` WHERE boq_header = %s AND revision_type = 'Original Lock'",
            header.name,
        )[0][0]

        self.assertEqual(count1, count2)
        self.assertEqual(count1, 1)

    def test_original_qty_unchanged_after_revisions(self):
        header, item = self._make_boq_item("Original Unchanged", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        vo = self._make_vo(header.name, item.name, revised_qty=125, revised_rate=60)
        vo.lines[0].rate_change_justification = "Quantity changed beyond 25%."
        vo.insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo))

        item.reload()
        self.assertEqual(item.original_qty, 100)
        self.assertEqual(item.current_revised_qty, 125)

    def test_current_revised_qty_updates_after_approved_revision(self):
        header, item = self._make_boq_item("Current Qty Update", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        vo = self._make_vo(header.name, item.name, revised_qty=110)
        vo.insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo))

        item.reload()
        self.assertEqual(item.current_revised_qty, 110)
        self.assertEqual(
            item.last_quantity_revision,
            frappe.db.get_value(
                "BOQ Quantity Revision",
                {"boq_item": item.name, "revision_type": "Increase Within 25%"},
                "name",
            ),
        )

    def test_factor_scaled_standalone_correction_updates_all_current_readers(self):
        from construction.services.boq_export_service import BOQExportService
        from construction.services.variation_orders import get_revised_qty

        header, item = self._make_boq_item("Factor Scaled Revision", quantity=100, rate=50)
        item.factor = 0.5
        item.save(ignore_permissions=True)
        self._move_header_to_locked(header.name)

        revision = create_quantity_revision(
            boq_item=item.name,
            previous_qty=100,
            revised_qty=110,
            contract_unit_price=50,
            revised_unit_price=50,
            reason="Correct approved quantity",
        )
        approve_quantity_revision(revision.name)
        revision.reload()
        self.assertEqual(revision.pricing_factor, 0.5)
        self.assertEqual(revision.delta_value, 250)

        item.reload()
        self.assertEqual(item.current_revised_qty, 110)
        self.assertEqual(get_revised_qty(item.name), 110)

        report = get_revised_boq(header.name)
        row = next(row for row in report if row.boq_item == item.name)
        self.assertEqual(row.current_revised_qty, 110)
        self.assertEqual(row.delta_value, 250)
        self.assertEqual(row.revised_value, 2750)

        export_row = next(
            row for row in BOQExportService.get_tree_data(header.name) if row.get("name") == item.structure
        )
        self.assertEqual(export_row["revised_qty"], 110)
        self.assertEqual(export_row["revised_value"], 2750)
        self.assertEqual(header.reload().total_revised_value, 2750)

    def test_draft_revision_does_not_update_current_revised_qty(self):
        header, item = self._make_boq_item("Draft No Update", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        revision = create_quantity_revision(
            boq_item=item.name,
            previous_qty=100,
            revised_qty=120,
            contract_unit_price=50,
            revised_unit_price=50,
            status="Draft",
        )

        item.reload()
        self.assertEqual(item.current_revised_qty, 100)  # Unchanged
        self.assertNotEqual(item.last_quantity_revision, revision.name)

    def test_quantity_increase_computes_correct_delta_and_value(self):
        header, item = self._make_boq_item("Increase Qty", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        vo = self._make_vo(header.name, item.name, revised_qty=126, revised_rate=60)
        vo.lines[0].rate_change_justification = "Quantity changed beyond 25%."
        vo.insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo))

        revision = frappe.get_doc(
            "BOQ Quantity Revision", {"boq_item": item.name, "revision_type": "Increase Above 25%"}
        )

        self.assertEqual(revision.previous_qty, 100)
        self.assertEqual(revision.revised_qty, 126)
        self.assertEqual(revision.delta_qty, 26)
        self.assertEqual(revision.delta_from_contract_qty, 26)
        self.assertEqual(revision.change_pct_from_contract, 26)
        self.assertEqual(revision.rate_change_triggered, 1)
        self.assertEqual(revision.previous_value, 100 * 50)
        self.assertEqual(revision.revised_value, 126 * 60)
        self.assertEqual(revision.delta_value, 126 * 60 - 100 * 50)

    def test_quantity_decrease_computes_correct_delta_and_value(self):
        header, item = self._make_boq_item("Decrease Qty", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        vo = self._make_vo(header.name, item.name, revised_qty=75)
        vo.insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo))

        revision = frappe.get_doc(
            "BOQ Quantity Revision", {"boq_item": item.name, "revision_type": "Decrease Within 25%"}
        )

        self.assertEqual(revision.previous_qty, 100)
        self.assertEqual(revision.revised_qty, 75)
        self.assertEqual(revision.delta_qty, -25)
        self.assertEqual(revision.delta_from_contract_qty, -25)
        self.assertEqual(revision.change_pct_from_contract, 25)
        self.assertEqual(revision.rate_change_triggered, 0)
        self.assertEqual(revision.previous_value, 100 * 50)
        self.assertEqual(revision.revised_value, 75 * 50)
        self.assertEqual(revision.delta_value, 75 * 50 - 100 * 50)

    def test_rate_change_triggered_computed_from_contract_pct(self):
        header, item = self._make_boq_item("Rate Change Trigger", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        # 26% increase from contract = rate change triggered
        vo = self._make_vo(header.name, item.name, revised_qty=126, revised_rate=60)
        vo.lines[0].rate_change_justification = "Quantity changed beyond 25%."
        vo.insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo))

        revision = frappe.get_doc(
            "BOQ Quantity Revision", {"boq_item": item.name, "revision_type": "Increase Above 25%"}
        )

        self.assertEqual(revision.change_pct_from_contract, 26)
        self.assertEqual(revision.rate_change_triggered, 1)

        # Current unit price updated
        item.reload()
        self.assertEqual(item.current_revised_unit_price, 60)

    def test_omission_sets_revised_qty_to_zero(self):
        header, item = self._make_boq_item("Omission", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        vo = self._make_vo(header.name, item.name, revised_qty=0, line_type="Omission")
        vo.insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo))

        revision = frappe.get_doc(
            "BOQ Quantity Revision", {"boq_item": item.name, "revision_type": "Omission"}
        )

        self.assertEqual(revision.revised_qty, 0)
        self.assertEqual(revision.previous_qty, 100)
        self.assertEqual(revision.delta_qty, -100)

        item.reload()
        self.assertEqual(item.current_revised_qty, 0)

    def test_new_variation_item_creates_structure_and_item(self):
        header, _ = self._make_boq_item("New Variation", quantity=100, rate=50)
        group = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header.name,
                "title": "Group Section",
                "is_group": 1,
            }
        ).insert(ignore_permissions=True)
        self._move_header_to_locked(header.name)

        vo = frappe.get_doc(
            {
                "doctype": "Variation Order",
                "boq_header": header.name,
                "status": "Draft",
                "lines": [
                    {
                        "doctype": "VO Line",
                        "line_type": "New Item",
                        "boq_structure": group.name,
                        "title": "New variation item",
                        "unit": frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos",
                        "revised_qty": 20,
                        "revised_unit_price": 80,
                        "rate_change_justification": "New item.",
                    }
                ],
            }
        ).insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo))

        line = vo.lines[0]
        self.assertTrue(line.created_boq_structure)
        self.assertTrue(line.created_boq_item)
        self.assertTrue(line.created_quantity_revision)

        item = frappe.get_doc("BOQ Item", line.created_boq_item)
        self.assertEqual(item.original_qty, 0)
        self.assertEqual(item.current_revised_qty, 20)
        self.assertEqual(item.is_variation_item, 1)

        revision = frappe.get_doc("BOQ Quantity Revision", line.created_quantity_revision)
        self.assertEqual(revision.revision_type, "New Variation Item")
        self.assertEqual(revision.previous_qty, 0)
        self.assertEqual(revision.revised_qty, 20)

    def test_normal_post_lock_boq_item_creation_blocked(self):
        header, _ = self._make_boq_item("Lock Block", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        # Try to create a new BOQ Structure directly after lock
        with self.assertRaises(Exception):
            frappe.get_doc(
                {
                    "doctype": "BOQ Structure",
                    "boq_header": header.name,
                    "title": "New Item",
                    "is_group": 0,
                }
            ).insert(ignore_permissions=True)

    def test_controlled_variation_item_creation_after_lock_allowed(self):
        header, _ = self._make_boq_item("Controlled Variation", quantity=100, rate=50)
        group = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header.name,
                "title": "Group Section",
                "is_group": 1,
            }
        ).insert(ignore_permissions=True)
        self._move_header_to_locked(header.name)

        vo = frappe.get_doc(
            {
                "doctype": "Variation Order",
                "boq_header": header.name,
                "status": "Draft",
                "lines": [
                    {
                        "doctype": "VO Line",
                        "line_type": "New Item",
                        "boq_structure": group.name,
                        "title": "Controlled variation",
                        "unit": frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos",
                        "revised_qty": 15,
                        "revised_unit_price": 70,
                        "rate_change_justification": "Controlled variation.",
                    }
                ],
            }
        ).insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo))

        # Should have created the variation item
        self.assertTrue(vo.lines[0].created_boq_item)

    def test_omitted_item_hidden_from_transaction_selectors(self):
        header, item = self._make_boq_item("Hide Omitted", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        vo = self._make_vo(header.name, item.name, revised_qty=0, line_type="Omission")
        vo.insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo))

        # Item should be hidden with exclude_zero_revised filter
        from construction.api.boq_link_queries import get_boq_items

        items = get_boq_items(
            "BOQ Item", "", "name", 0, 10, {"boq_header": header.name, "exclude_zero_revised": True}
        )
        self.assertNotIn(item.name, [i[0] for i in items])

        # But should be visible without the filter
        items_all = get_boq_items(
            "BOQ Item",
            "",
            "name",
            0,
            10,
            {
                "boq_header": header.name,
            },
        )
        self.assertIn(item.name, [i[0] for i in items_all])

    def test_quantity_history_reconstructs_item_timeline(self):
        header, item = self._make_boq_item("History", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        # First VO: increase to 120
        vo1 = self._make_vo(header.name, item.name, revised_qty=120)
        vo1.insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo1))

        # Second VO: decrease to 90
        vo2 = self._make_vo(header.name, item.name, revised_qty=90)
        vo2.insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo2))

        # Get history
        history = get_quantity_history(item.name)
        self.assertEqual(len(history), 3)  # Original Lock + 2 changes

        # Check types
        types = [h.revision_type for h in history]
        self.assertIn("Original Lock", types)
        self.assertIn("Increase Within 25%", types)
        self.assertIn("Decrease Within 25%", types)

        # Check values
        increase_rev = next(h for h in history if h.revision_type == "Increase Within 25%")
        self.assertEqual(increase_rev.delta_qty, 20)

        decrease_rev = next(h for h in history if h.revision_type == "Decrease Within 25%")
        self.assertEqual(decrease_rev.delta_qty, -30)

    def test_no_item_code_required_for_new_item(self):
        header, _ = self._make_boq_item("No Item Code", quantity=100, rate=50)
        group = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header.name,
                "title": "Group Section",
                "is_group": 1,
            }
        ).insert(ignore_permissions=True)
        self._move_header_to_locked(header.name)

        vo = frappe.get_doc(
            {
                "doctype": "Variation Order",
                "boq_header": header.name,
                "status": "Draft",
                "lines": [
                    {
                        "doctype": "VO Line",
                        "line_type": "New Item",
                        "boq_structure": group.name,
                        "title": "No item code needed",
                        "unit": frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos",
                        "revised_qty": 10,
                        "revised_unit_price": 60,
                        "rate_change_justification": "No item code.",
                    }
                ],
            }
        )
        # Should not throw about item_code
        vo.insert(ignore_permissions=True)

        line = vo.lines[0]
        self.assertIsNone(line.get("item_code"))
        self._approve_by_client(self._approve_to_engineer(vo))

    def test_vo_line_editing_blocked_after_engineer_approved(self):
        header, item = self._make_boq_item("Block Edit", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        vo = self._make_vo(header.name, item.name, revised_qty=110)
        vo.insert(ignore_permissions=True)

        # Approve to Engineer
        vo = self._approve_to_engineer(vo)

        # Try to edit a line
        vo.lines[0].revised_qty = 120
        with self.assertRaises(Exception):
            vo.save(ignore_permissions=True)

    def test_re_saving_approved_vo_does_not_duplicate_revisions(self):
        header, item = self._make_boq_item("No Dup", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        vo = self._make_vo(header.name, item.name, revised_qty=110)
        vo.insert(ignore_permissions=True)
        vo = self._approve_by_client(self._approve_to_engineer(vo))

        # Count revisions
        count1 = frappe.db.count("BOQ Quantity Revision", {"boq_item": item.name})

        # Re-save the approved VO
        vo.save(ignore_permissions=True)

        count2 = frappe.db.count("BOQ Quantity Revision", {"boq_item": item.name})

        self.assertEqual(count1, count2)

    def test_total_revised_value_computed_correctly(self):
        header, item = self._make_boq_item("Revised Value", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        # At lock, total_revised_value should equal total_contract_value
        header.reload()
        self.assertEqual(header.total_revised_value, header.total_contract_value)

        # Create VO with rate change (>25% to trigger rate change)
        vo = self._make_vo(header.name, item.name, revised_qty=126, revised_rate=60)
        vo.lines[0].rate_change_justification = "Rate change."
        vo.insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo))

        # total_revised_value should now include the new rate
        header.reload()
        self.assertEqual(header.total_revised_value, 126 * 60)
        self.assertNotEqual(header.total_revised_value, header.total_contract_value)

    def test_revision_type_auto_computed_correctly(self):
        header, item = self._make_boq_item("Type Auto", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        # Within 25%: 100 -> 124 (24% change)
        vo1 = self._make_vo(header.name, item.name, revised_qty=124)
        vo1.insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo1))

        revision1 = frappe.get_doc(
            "BOQ Quantity Revision", {"boq_item": item.name, "revision_type": "Increase Within 25%"}
        )
        self.assertEqual(revision1.change_pct_from_contract, 24)

        # Above 25%: 124 -> 130 (30% from original)
        vo2 = self._make_vo(header.name, item.name, revised_qty=130, revised_rate=60)
        vo2.lines[0].rate_change_justification = "Above 25%."
        vo2.insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo2))

        revision2 = frappe.get_doc(
            "BOQ Quantity Revision", {"boq_item": item.name, "revision_type": "Increase Above 25%"}
        )
        self.assertEqual(revision2.change_pct_from_contract, 30)

    def test_fidic_rule_for_variation_items_with_zero_original_qty(self):
        header, _ = self._make_boq_item("Var FIDIC", quantity=100, rate=50)
        group = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header.name,
                "title": "Group Section",
                "is_group": 1,
            }
        ).insert(ignore_permissions=True)
        self._move_header_to_locked(header.name)

        vo = frappe.get_doc(
            {
                "doctype": "Variation Order",
                "boq_header": header.name,
                "status": "Draft",
                "lines": [
                    {
                        "doctype": "VO Line",
                        "line_type": "New Item",
                        "boq_structure": group.name,
                        "title": "Variation FIDIC",
                        "unit": frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos",
                        "revised_qty": 10,
                        "revised_unit_price": 80,
                        "rate_change_justification": "New item.",
                    }
                ],
            }
        ).insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo))

        line = vo.lines[0]
        revision = frappe.get_doc("BOQ Quantity Revision", line.created_quantity_revision)
        self.assertEqual(revision.change_pct_from_contract, 100)
        self.assertEqual(revision.rate_change_triggered, 1)

    def test_revised_boq_query_returns_correct_data(self):
        header, item = self._make_boq_item("Revised Query", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        vo = self._make_vo(header.name, item.name, revised_qty=126, revised_rate=60)
        vo.lines[0].rate_change_justification = "Rate change."
        vo.insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo))

        rows = get_revised_boq(header.name)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row.revised_value, 126 * 60)
        self.assertEqual(row.delta_value, 126 * 60 - 100 * 50)

    def test_vo_impact_query_groups_by_vo(self):
        header, item = self._make_boq_item("VO Impact", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        vo1 = self._make_vo(header.name, item.name, revised_qty=110)
        vo1.insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo1))

        vo2 = self._make_vo(header.name, item.name, revised_qty=90)
        vo2.insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo2))

        impact = get_vo_impact(header.name)
        self.assertEqual(len(impact), 2)
        # VO1: delta = +10 * 50 = +500
        # VO2: delta = (90 - 110) * 50 = -1000
        # Total = -500
        total_delta = sum(row.total_delta_value for row in impact)
        self.assertEqual(total_delta, -500)

    def test_omitted_items_report(self):
        header, item = self._make_boq_item("Omitted Report", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        vo = self._make_vo(header.name, item.name, revised_qty=0, line_type="Omission")
        vo.insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo))

        omitted = get_omitted_items(header.name)
        self.assertEqual(len(omitted), 1)
        self.assertEqual(omitted[0].boq_item, item.name)
        self.assertEqual(omitted[0].original_qty, 100)

    def test_original_boq_query_excludes_variation_items(self):
        header, _ = self._make_boq_item("Original BOQ", quantity=100, rate=50)
        group = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header.name,
                "title": "Group Section",
                "is_group": 1,
            }
        ).insert(ignore_permissions=True)
        self._move_header_to_locked(header.name)

        vo = frappe.get_doc(
            {
                "doctype": "Variation Order",
                "boq_header": header.name,
                "status": "Draft",
                "lines": [
                    {
                        "doctype": "VO Line",
                        "line_type": "New Item",
                        "boq_structure": group.name,
                        "title": "Variation",
                        "unit": frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos",
                        "revised_qty": 20,
                        "revised_unit_price": 80,
                        "rate_change_justification": "New item.",
                    }
                ],
            }
        ).insert(ignore_permissions=True)
        self._approve_by_client(self._approve_to_engineer(vo))

        original = get_original_boq(header.name)
        self.assertEqual(len(original), 1)  # Only original item
        self.assertEqual(original[0].contract_qty, 100)

        revised = get_revised_boq(header.name)
        self.assertEqual(len(revised), 2)  # Original + variation


class TestQuantityRevisionService(FrappeTestCase):
    def setUp(self):
        self.project = get_or_create_test_project()
        self._created_files = []

    def tearDown(self):
        if hasattr(self, "_created_files"):
            for f in self._created_files:
                try:
                    path = f.get_full_path()
                    if os.path.exists(path):
                        os.remove(path)
                    frappe.db.delete("File", {"name": f.name})
                except Exception:
                    pass
            self._created_files = []
        frappe.db.rollback()

    def _create_valid_pdf_file(self, attached_doctype, attached_name):
        import io
        import os

        from pypdf import PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(width=72, height=72)
        buf = io.BytesIO()
        writer.write(buf)
        pdf_content = buf.getvalue()

        file_doc = frappe.get_doc(
            {
                "doctype": "File",
                "file_name": f"approval_{frappe.generate_hash(length=6)}.pdf",
                "attached_to_doctype": attached_doctype,
                "attached_to_name": attached_name,
                "is_private": 1,
                "content": pdf_content,
            }
        )
        file_doc.insert(ignore_permissions=True)
        self._created_files.append(file_doc)
        return file_doc

    def _make_boq_item(self, title, quantity=100, rate=50):
        header = frappe.get_doc(
            {
                "doctype": "BOQ Header",
                "title": title,
                "project": self.project,
                "status": "Draft",
                "boq_type": "Tender",
            }
        ).insert(ignore_permissions=True)
        structure = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header.name,
                "title": f"{title} Item",
                "is_group": 0,
            }
        ).insert(ignore_permissions=True)
        item = frappe.get_doc("BOQ Item", {"structure": structure.name})
        item.quantity = quantity
        item.unit = frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos"
        item.contract_unit_price = rate
        item.save(ignore_permissions=True)
        return header, item

    def _move_header_to_locked(self, header_name):
        header = frappe.get_doc("BOQ Header", header_name)
        for status in ("Pricing", "Frozen", "Locked"):
            header.status = status
            header.save(ignore_permissions=True)
        # Explicitly create baseline for tests
        from construction.services.quantity_revisions import create_lock_baseline

        create_lock_baseline(header_name)
        return header

    def test_create_lock_baseline_idempotent(self):
        header, _item = self._make_boq_item("Baseline", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        # Count after first (implicit) baseline creation
        count_before = frappe.db.count(
            "BOQ Quantity Revision", {"boq_header": header.name, "revision_type": "Original Lock"}
        )

        result1 = create_lock_baseline(header.name)
        self.assertTrue(result1["success"])
        self.assertEqual(result1.get("message"), "Baseline already exists.")

        result2 = create_lock_baseline(header.name)
        self.assertTrue(result2["success"])
        self.assertEqual(result2.get("message"), "Baseline already exists.")

        # Count should not change
        count_after = frappe.db.count(
            "BOQ Quantity Revision", {"boq_header": header.name, "revision_type": "Original Lock"}
        )
        self.assertEqual(count_before, count_after)

    def test_approve_revision_updates_current_revised_unit_price(self):
        header, item = self._make_boq_item("Unit Price", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        revision = create_quantity_revision(
            boq_item=item.name,
            previous_qty=100,
            revised_qty=110,
            contract_unit_price=50,
            revised_unit_price=60,
            status="Draft",
        )

        approve_quantity_revision(revision.name)

        item.reload()
        self.assertEqual(item.current_revised_unit_price, 60)
        self.assertEqual(item.current_revised_qty, 110)

    def test_get_current_qty_and_unit_price(self):
        header, item = self._make_boq_item("Get Current", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        qty = get_current_qty(item.name)
        price = get_current_unit_price(item.name)

        self.assertEqual(qty, 100)
        self.assertEqual(price, 50)

    def test_variation_item_revision_creates_approved_revision(self):
        _header, item = self._make_boq_item("Var Revision", quantity=20, rate=80)
        # A new variation starts with no original contract quantity. A normal
        # contract item with a baseline is not a New Variation Item.
        item.is_variation_item = 1
        item.save(ignore_permissions=True)

        revision = create_variation_item_revision(
            boq_item=item.name,
            quantity=20,
            unit_price=80,
            variation_order=None,
            rate_change_justification="New variation item.",
        )

        self.assertEqual(revision.status, "Approved")
        self.assertEqual(revision.revision_type, "New Variation Item")
        self.assertEqual(revision.previous_qty, 0)
        self.assertEqual(revision.revised_qty, 20)
        self.assertEqual(revision.revised_unit_price, 80)

    def test_update_boq_header_totals(self):
        header, item = self._make_boq_item("Header Totals", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        update_boq_header_totals(header.name)

        header.reload()
        self.assertEqual(header.total_revised_value, 100 * 50)

        # Create a revision
        revision = create_quantity_revision(
            boq_item=item.name,
            previous_qty=100,
            revised_qty=110,
            contract_unit_price=50,
            revised_unit_price=60,
            status="Draft",
        )
        with self.assertRaises(frappe.ValidationError):
            apply_approved_revision(revision)
        header.reload()
        self.assertEqual(header.total_revised_value, 100 * 50)
        approve_quantity_revision(revision.name)

        header.reload()
        self.assertEqual(header.total_revised_value, 110 * 60)

    def test_process_approved_vo_lines_idempotent(self):
        header, item = self._make_boq_item("Process Idempotent", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        vo = frappe.get_doc(
            {
                "doctype": "Variation Order",
                "boq_header": header.name,
                "status": "Draft",
                "lines": [
                    {
                        "doctype": "VO Line",
                        "line_type": "Quantity Change",
                        "boq_item": item.name,
                        "revised_qty": 110,
                    }
                ],
            }
        ).insert(ignore_permissions=True)

        # Approve to Engineer
        vo.status = "Submitted"
        vo.save(ignore_permissions=True)
        vo.status = "Approved by Engineer"
        vo.save(ignore_permissions=True)

        # Approve by Client
        vo.status = "Approved by Client"
        pdf_file = self._create_valid_pdf_file("Variation Order", vo.name)
        vo.client_approval_document = pdf_file.name
        vo.save(ignore_permissions=True)

        line = vo.lines[0]
        self.assertTrue(line.created_quantity_revision)

        # Re-save should not create duplicate
        vo.save(ignore_permissions=True)

        count = frappe.db.count("BOQ Quantity Revision", {"boq_item": item.name})
        self.assertEqual(count, 2)  # Original Lock + 1 change

    def test_boq_02_baseline_handles_prior_pointer_and_rolls_back_atomically(self):
        from unittest.mock import patch

        header, item1 = self._make_boq_item("BOQ-02 Multi", quantity=100, rate=50)
        struct2 = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header.name,
                "title": "BOQ-02 Second Item",
                "is_group": 0,
            }
        ).insert(ignore_permissions=True)
        item2 = frappe.get_doc("BOQ Item", {"structure": struct2.name})
        item2.quantity = 50
        item2.unit = item1.unit
        item2.contract_unit_price = 20
        item2.save(ignore_permissions=True)

        # Pre-lock approved revision on item1 sets last_quantity_revision before Lock
        pre_rev = create_quantity_revision(
            boq_item=item1.name,
            previous_qty=100,
            revised_qty=120,
            contract_unit_price=50,
            revised_unit_price=50,
            rate_change_justification="Pre-lock approved revision",
            status="Draft",
        )
        approve_quantity_revision(pre_rev.name)
        item1.reload()
        self.assertEqual(item1.last_quantity_revision, pre_rev.name)

        self._move_header_to_locked(header.name)

        baselines = frappe.get_all(
            "BOQ Quantity Revision",
            filters={"boq_header": header.name, "revision_type": "Original Lock"},
            fields=["name", "boq_item"],
        )
        self.assertEqual({row.boq_item for row in baselines}, {item1.name, item2.name})
        item1.reload()
        item2.reload()
        self.assertEqual(flt(item1.original_qty), 100.0)
        self.assertEqual(flt(item1.current_revised_qty), 120.0)
        self.assertEqual(item1.last_quantity_revision, pre_rev.name)
        self.assertEqual(flt(item2.original_qty), 50.0)
        self.assertEqual(flt(item2.current_revised_qty), 50.0)
        item2_orig = next(row.name for row in baselines if row.boq_item == item2.name)
        self.assertEqual(item2.last_quantity_revision, item2_orig)

        # Savepoint atomicity on mid-loop failure
        hdr2, b1 = self._make_boq_item("BOQ-02 Atomic", quantity=10, rate=5)
        b2_struct = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": hdr2.name,
                "title": "BOQ-02 Atomic Second",
                "is_group": 0,
            }
        ).insert(ignore_permissions=True)
        b2 = frappe.get_doc("BOQ Item", {"structure": b2_struct.name})
        b2.quantity = 20
        b2.unit = b1.unit
        b2.contract_unit_price = 5
        b2.save(ignore_permissions=True)

        calls = []

        def _fail_second(name):
            calls.append(name)
            if len(calls) >= 2:
                raise RuntimeError("simulated mid-baseline failure")

        with patch(
            "construction.services.quantity_revisions.recompute_item_stage_reconciliation", _fail_second
        ):
            with self.assertRaises(RuntimeError):
                create_lock_baseline(hdr2.name)

        self.assertEqual(
            frappe.db.count(
                "BOQ Quantity Revision", {"boq_header": hdr2.name, "revision_type": "Original Lock"}
            ),
            0,
        )
        self.assertFalse(b1.reload().last_quantity_revision)

    def test_boq_06_stale_draft_rejected_after_newer_rate_only_approval(self):
        header, item = self._make_boq_item("BOQ-06 Stale Rate", quantity=100, rate=50)
        self._move_header_to_locked(header.name)

        rev_old = create_quantity_revision(
            boq_item=item.name,
            previous_qty=100,
            revised_qty=120,
            contract_unit_price=50,
            revised_unit_price=50,
            status="Draft",
        )
        rev_rate = create_quantity_revision(
            boq_item=item.name,
            previous_qty=100,
            revised_qty=100,
            contract_unit_price=50,
            revised_unit_price=65,
            revision_source_type="Rate Revision",
            rate_application_basis="Whole Quantity (Retroactive)",
            rate_change_justification="Approved commercial rate change",
            status="Draft",
        )
        approve_quantity_revision(rev_rate.name)

        item.reload()
        self.assertEqual(flt(item.current_revised_qty), 100.0)
        self.assertEqual(flt(item.current_revised_unit_price), 65.0)
        self.assertEqual(item.last_quantity_revision, rev_rate.name)

        with self.assertRaises(frappe.ValidationError):
            approve_quantity_revision(rev_old.name)

        rev_old.reload()
        rev_old.status = "Approved"
        with self.assertRaises(frappe.ValidationError):
            rev_old.save(ignore_permissions=True)

        item.reload()
        self.assertEqual(flt(item.current_revised_qty), 100.0)
        self.assertEqual(flt(item.current_revised_unit_price), 65.0)
        self.assertEqual(item.last_quantity_revision, rev_rate.name)

    def test_empty_contract_boq_cannot_lock_and_stays_frozen(self):
        from construction.tests.test_boq_helpers import get_or_create_test_project

        empty_header = frappe.get_doc(
            {
                "doctype": "BOQ Header",
                "title": "Empty Contract BOQ Lock Check",
                "project": get_or_create_test_project(),
                "status": "Draft",
                "boq_type": "Contract",
            }
        ).insert(ignore_permissions=True)

        for status in ("Pricing", "Frozen"):
            empty_header.status = status
            empty_header.save(ignore_permissions=True)

        empty_header.status = "Locked"
        with self.assertRaises(frappe.ValidationError):
            empty_header.save(ignore_permissions=True)

        empty_header.reload()
        self.assertEqual(empty_header.status, "Frozen")
        self.assertFalse(empty_header.locked_by)
        self.assertFalse(empty_header.locked_date)
        self.assertEqual(
            frappe.db.count("BOQ Quantity Revision", {"boq_header": empty_header.name}),
            0,
        )


class TestBOQLockCommitBoundary(FrappeTestCase):
    """Commit-boundary lock rollback regression isolated on a secondary connection."""

    def setUp(self):
        self.assertTrue(frappe.conf.allow_tests)
        frappe.set_user("Administrator")
        self.project = get_or_create_test_project()
        primary_conn_id = frappe.db.sql("SELECT CONNECTION_ID()")[0][0]
        with self.secondary_connection():
            frappe.db.rollback()
            self.assertNotEqual(primary_conn_id, frappe.db.sql("SELECT CONNECTION_ID()")[0][0])
        # Legacy Frappe helper initializes _secondary_connection before capturing current_conn.
        frappe.local.db = self._primary_connection
        self.assertIsNot(self._primary_connection, self._secondary_connection)

    def tearDown(self):
        frappe.set_user("Administrator")
        if getattr(self, "_primary_connection", None):
            self._primary_connection.rollback()
        if getattr(self, "_secondary_connection", None):
            self._secondary_connection.rollback()
        frappe.local.db = self._primary_connection

    def test_lock_baseline_insert_exception_rolls_back_header_to_frozen_even_after_commit(self):
        from unittest.mock import patch

        from construction.construction.doctype.boq_quantity_revision.boq_quantity_revision import (
            BOQQuantityRevision,
        )

        scope_fields = ["name", "user", "company", "project", "cost_center"]
        scopes_before = frappe.get_all("User Scope Context", fields=scope_fields, order_by="name")
        admin_scopes_before = [row for row in scopes_before if row.user == "Administrator"]

        header_name = None
        with self.secondary_connection():
            self.assertIs(frappe.local.db, self._secondary_connection)
            try:
                header = frappe.get_doc(
                    {
                        "doctype": "BOQ Header",
                        "title": "Atomic Lock Rollback Test",
                        "project": self.project,
                        "status": "Draft",
                        "boq_type": "Contract",
                    }
                ).insert(ignore_permissions=True)
                header_name = header.name

                uom = frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos"
                items = []
                for idx in (1, 2):
                    struct = frappe.get_doc(
                        {
                            "doctype": "BOQ Structure",
                            "boq_header": header_name,
                            "title": f"Atomic Item {idx}",
                            "is_group": 0,
                        }
                    ).insert(ignore_permissions=True)
                    item = frappe.get_doc("BOQ Item", {"structure": struct.name})
                    item.quantity = 10 * idx
                    item.unit = uom
                    item.contract_unit_price = 50
                    item.save(ignore_permissions=True)
                    items.append(item)

                for status in ("Pricing", "Frozen"):
                    header.status = status
                    header.save(ignore_permissions=True)
                frappe.db.commit()

                orig_insert = BOQQuantityRevision.insert
                insert_calls = 0

                def _fail_second_insert(rev_self, *args, **kwargs):
                    nonlocal insert_calls
                    insert_calls += 1
                    if insert_calls >= 2:
                        raise RuntimeError("forced revision insert failure")
                    return orig_insert(rev_self, *args, **kwargs)

                header.reload()
                header.status = "Locked"
                with patch.object(BOQQuantityRevision, "insert", _fail_second_insert):
                    with self.assertRaisesRegex(RuntimeError, "forced revision insert failure"):
                        header.save(ignore_permissions=True)

                # Even if a caller catches the exception and commits, the header must remain Frozen
                frappe.db.commit()

                header.reload()
                self.assertEqual(header.status, "Frozen")
                self.assertFalse(header.locked_by)
                self.assertFalse(header.locked_date)
                self.assertEqual(
                    frappe.db.count("BOQ Quantity Revision", {"boq_header": header_name}),
                    0,
                )
                for item in items:
                    item.reload()
                    self.assertFalse(item.last_quantity_revision)
                    self.assertEqual(flt(item.original_qty), 0.0)
            finally:
                frappe.db.rollback()
                if header_name:
                    frappe.db.delete("BOQ Quantity Revision", {"boq_header": header_name})
                    frappe.db.delete("BOQ Item", {"boq_header": header_name})
                    frappe.db.delete("BOQ Structure", {"boq_header": header_name})
                    frappe.db.delete("BOQ Header", {"name": header_name})
                    frappe.db.commit()

        frappe.local.db = self._primary_connection
        # Reset primary snapshot under REPEATABLE-READ before reading post-test committed state.
        frappe.db.rollback()
        if header_name:
            self.assertFalse(frappe.db.exists("BOQ Header", header_name))
        scopes_after = frappe.get_all("User Scope Context", fields=scope_fields, order_by="name")
        admin_scopes_after = [row for row in scopes_after if row.user == "Administrator"]
        self.assertEqual(scopes_after, scopes_before)
        self.assertEqual(admin_scopes_after, admin_scopes_before)
