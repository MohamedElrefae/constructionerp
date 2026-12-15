import frappe
from frappe.model.document import Document


class ProgressMeasurementLine(Document):
    pass


def on_doctype_update():
    ensure_measurement_line_indexes()


def ensure_measurement_line_indexes():
    frappe.db.add_index("Progress Measurement Line", ["boq_item", "boq_item_stage"])
    frappe.db.add_index("Progress Measurement Line", ["reference_measurement_line"])
    if frappe.db.has_column("Progress Measurement Line", "project_location"):
        frappe.db.add_index("Progress Measurement Line", ["boq_item", "boq_item_stage", "project_location"])
    frappe.db.add_unique(
        "Progress Measurement Line", ["opening_target_key"], "uniq_pm_line_opening_target_key"
    )
