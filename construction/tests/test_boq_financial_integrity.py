import frappe
from frappe.tests.utils import FrappeTestCase

from construction.tests.test_boq_helpers import get_or_create_test_project


def _make_header_with_items(title, item_specs):
    header = frappe.get_doc(
        {
            "doctype": "BOQ Header",
            "title": title,
            "project": get_or_create_test_project(),
            "status": "Draft",
            "boq_type": "Tender",
        }
    ).insert(ignore_permissions=True)
    items = []
    for spec in item_specs:
        structure = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header.name,
                "title": f"{title} - {spec['title']}",
                "is_group": 0,
            }
        ).insert(ignore_permissions=True)
        item = frappe.get_doc("BOQ Item", {"structure": structure.name})
        item.quantity = spec.get("quantity", 10)
        item.unit = spec.get("unit", "Nos")
        item.contract_unit_price = spec.get("rate", 100)
        if "factor" in spec:
            item.factor = spec["factor"]
        item.save(ignore_permissions=True)
        items.append(item)
    return header, items


class TestBoqFinancialIntegrity(FrappeTestCase):
    def setUp(self):
        super().setUp()
        frappe.db.sql("DELETE FROM `tabBOQ Quantity Revision` WHERE boq_header LIKE '%%G%%'")
        frappe.db.sql("DELETE FROM `tabBOQ Item` WHERE name LIKE '%%G%%'")
        frappe.db.sql("DELETE FROM `tabBOQ Structure` WHERE title LIKE '%%G%%'")
        frappe.db.sql("DELETE FROM `tabBOQ Header` WHERE title LIKE '%%G%%'")

    def test_g01_item_deletion_updates_header_totals(self):
        header, items = _make_header_with_items(
            "G01 Deletion Rollup",
            [
                {"title": "A", "quantity": 10, "rate": 10},
                {"title": "B", "quantity": 20, "rate": 10},
            ],
        )
        totals = frappe.db.get_value(
            "BOQ Header", header.name, ["total_contract_value", "total_revised_value"], as_dict=True
        )
        self.assertEqual(frappe.utils.flt(totals.total_contract_value), 300)

        frappe.delete_doc("BOQ Item", items[0].name, ignore_permissions=True)
        totals = frappe.db.get_value("BOQ Header", header.name, ["total_contract_value"], as_dict=True)
        self.assertEqual(frappe.utils.flt(totals.total_contract_value), 200)

    def test_g01_delete_last_item_zeroes_totals(self):
        header, items = _make_header_with_items("G01 Last Item", [{"title": "A", "quantity": 5, "rate": 100}])
        frappe.delete_doc("BOQ Item", items[0].name, ignore_permissions=True)
        totals = frappe.db.get_value("BOQ Header", header.name, ["total_contract_value"], as_dict=True)
        self.assertEqual(frappe.utils.flt(totals.total_contract_value), 0)

    def test_g02_approved_revision_blocks_commercial_edits(self):
        header, items = _make_header_with_items("G02 Approved", [{"title": "A", "quantity": 100, "rate": 10}])
        item = items[0]
        # Set original_qty via system DB write (BOQ-01 blocks direct controller writes)
        # so change_pct_from_contract stays <25% before validate_approval_integrity
        frappe.db.set_value("BOQ Item", item.name, "original_qty", 100, update_modified=False)
        item.reload()

        revision = frappe.get_doc(
            {
                "doctype": "BOQ Quantity Revision",
                "boq_header": header.name,
                "boq_structure": item.structure,
                "boq_item": item.name,
                "revision_date": frappe.utils.nowdate(),
                "revision_type": "Increase Within 25%",
                "previous_qty": 100,
                "revised_qty": 100,
                "contract_unit_price": 10,
                "revised_unit_price": 10,
                "status": "Approved",
                "approved_by": frappe.session.user,
                "approved_on": frappe.utils.now(),
                "rate_change_justification": "Justification for approved revision review",
            }
        ).insert(ignore_permissions=True)

        # Attempt to change revised_qty after approval -> ValidationError
        rev_fail1 = frappe.get_doc("BOQ Quantity Revision", revision.name)
        rev_fail1.revised_qty = 110
        with self.assertRaises(frappe.ValidationError):
            rev_fail1.save(ignore_permissions=True)

        # Attempt to change revised_unit_price after approval -> ValidationError
        rev_fail2 = frappe.get_doc("BOQ Quantity Revision", revision.name)
        rev_fail2.revised_unit_price = 12
        with self.assertRaises(frappe.ValidationError):
            rev_fail2.save(ignore_permissions=True)

        # Unchanged approved revision save is allowed (preserves snapshot)
        rev_ok = frappe.get_doc("BOQ Quantity Revision", revision.name)
        rev_ok.save(ignore_permissions=True)
        self.assertEqual(rev_ok.status, "Approved")

        # Modifying fields on approved revision is blocked under permanent approval rules
        rev_blocked = frappe.get_doc("BOQ Quantity Revision", revision.name)
        rev_blocked.reason = "Administrative note"
        with self.assertRaises(frappe.ValidationError):
            rev_blocked.save(ignore_permissions=True)

    def test_g04_zero_or_negative_factor_rejected(self):
        header, items = _make_header_with_items("G04 Factor", [{"title": "A", "quantity": 10, "rate": 10}])
        item = items[0]
        item_fail1 = frappe.get_doc("BOQ Item", item.name)
        item_fail1.factor = 0
        with self.assertRaises(frappe.ValidationError):
            item_fail1.save(ignore_permissions=True)

        item_fail2 = frappe.get_doc("BOQ Item", item.name)
        item_fail2.factor = -2
        with self.assertRaises(frappe.ValidationError):
            item_fail2.save(ignore_permissions=True)

    def test_g04_missing_factor_defaults_to_one(self):
        header, items = _make_header_with_items("G04 Default", [{"title": "A", "quantity": 10, "rate": 10}])
        item = items[0]
        item.factor = None
        item.save(ignore_permissions=True)
        actual_factor = frappe.utils.flt(frappe.db.get_value("BOQ Item", item.name, "factor"))
        self.assertEqual(actual_factor, 1.0)
        line_total = frappe.utils.flt(frappe.db.get_value("BOQ Item", item.name, "line_total"))
        self.assertEqual(line_total, 100)

    def test_boq_01_system_valuation_fields_blocked_on_controller_write(self):
        header, items = _make_header_with_items(
            "G05 BOQ-01 Guard", [{"title": "A", "quantity": 100, "rate": 10}]
        )
        item = items[0]

        # Normal Draft edit keeps recalculating current projection automatically
        item.quantity = 120
        item.save(ignore_permissions=True)
        self.assertEqual(frappe.utils.flt(item.reload().current_revised_qty), 120.0)

        for fieldname, forged_val in (
            ("original_qty", 500),
            ("current_revised_qty", 999),
            ("current_revised_unit_price", 88),
            ("current_revised_value", 9999),
            ("current_rate_bands_json", '[{"qty": 1}]'),
            ("last_quantity_revision", "REV-FORGED"),
            ("last_scope_revision", "REV-FORGED-SCOPE"),
            ("pricing_status", "Commercially Approved"),
            ("budget_status", "Budget Pending"),
        ):
            candidate = frappe.get_doc("BOQ Item", item.name)
            candidate.set(fieldname, forged_val)
            with self.assertRaises(frappe.ValidationError, msg=f"{fieldname} mutation should fail"):
                candidate.save(ignore_permissions=True)

        # New BOQ Item with forged last_quantity_revision must also fail
        struct = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header.name,
                "title": "G05 BOQ-01 Group",
                "is_group": 1,
            }
        ).insert(ignore_permissions=True)
        bad_new = frappe.get_doc(
            {
                "doctype": "BOQ Item",
                "boq_header": header.name,
                "structure": struct.name,
                "last_quantity_revision": "REV-FORGED",
            }
        )
        with self.assertRaises(frappe.ValidationError):
            bad_new.insert(ignore_permissions=True)

    def test_boq_03_cross_header_structure_and_parent_structure_rejected(self):
        header_a, items_a = _make_header_with_items(
            "G06 BOQ-03 Header A", [{"title": "A1", "quantity": 10, "rate": 10}]
        )
        header_b, items_b = _make_header_with_items(
            "G06 BOQ-03 Header B", [{"title": "B1", "quantity": 10, "rate": 10}]
        )
        group_b = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header_b.name,
                "title": "G06 BOQ-03 Group B",
                "is_group": 1,
            }
        ).insert(ignore_permissions=True)

        # Item in Header A cannot link to leaf structure of Header B
        item_a = frappe.get_doc("BOQ Item", items_a[0].name)
        item_a.structure = items_b[0].structure
        with self.assertRaises(frappe.ValidationError):
            item_a.save(ignore_permissions=True)

        # Creating BOQ Structure under Header A with parent in Header B is rejected
        cross_struct = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header_a.name,
                "parent_structure": group_b.name,
                "title": "G06 BOQ-03 Cross Parent",
                "is_group": 0,
            }
        )
        with self.assertRaises(frappe.ValidationError):
            cross_struct.insert(ignore_permissions=True)

        # Moving an existing Header A structure to Header B's parent or header is rejected
        group_a = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header_a.name,
                "title": "G06 BOQ-03 Group A",
                "is_group": 1,
            }
        ).insert(ignore_permissions=True)
        group_a.parent_structure = group_b.name
        with self.assertRaises(frappe.ValidationError):
            group_a.save(ignore_permissions=True)
        group_a.reload()
        group_a.boq_header = header_b.name
        with self.assertRaises(frappe.ValidationError):
            group_a.save(ignore_permissions=True)
