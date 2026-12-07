import frappe
from frappe import _
from frappe.model.document import Document

from construction.services.ipc_engine import HUNDRED, ZERO, to_decimal


class ContractQuantityTolerancePolicy(Document):
    def validate(self):
        if not self.boq_header:
            frappe.throw(_("BOQ Header is required."), frappe.ValidationError)
        project = frappe.db.get_value("BOQ Header", self.boq_header, "project")
        if not project:
            frappe.throw(
                _("BOQ Header {0} does not exist.").format(self.boq_header), frappe.DoesNotExistError
            )
        self.project = project

        for fieldname, label in (
            ("increase_tolerance_pct", "Increase Tolerance %"),
            ("decrease_tolerance_pct", "Decrease Tolerance %"),
            ("vo_attention_threshold", "VO Attention Threshold %"),
            ("provisional_rate_ceiling", "Provisional Rate Ceiling %"),
        ):
            val = to_decimal(self.get(fieldname), label=label)
            if val < ZERO:
                frappe.throw(_("{0} cannot be negative.").format(label), frappe.ValidationError)
        if to_decimal(self.decrease_tolerance_pct, label="Decrease Tolerance %") > HUNDRED:
            frappe.throw(_("Decrease Tolerance % cannot exceed 100%."), frappe.ValidationError)
