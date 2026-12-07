import frappe
from frappe import _
from frappe.model.document import Document

from construction.services.ipc_engine import HUNDRED, ZERO, to_decimal


class RetentionPolicy(Document):
    def validate(self):
        from construction.services.ipc_service import is_ipc_rollup_guard

        if not self.boq_header:
            frappe.throw(_("BOQ Header is required."), frappe.ValidationError)
        project = frappe.db.get_value("BOQ Header", self.boq_header, "project")
        if not project:
            frappe.throw(
                _("BOQ Header {0} does not exist.").format(self.boq_header), frappe.DoesNotExistError
            )
        self.project = project

        if self.retention_type not in ("Initial Retention", "Final Retention"):
            frappe.throw(
                _("Retention Type must be 'Initial Retention' or 'Final Retention'."),
                frappe.ValidationError,
            )
        pct = to_decimal(self.percentage, label="Retention Percentage")
        max_amt = to_decimal(self.maximum_withheld_amount, label="Maximum Withheld Amount")
        if pct < ZERO or pct > HUNDRED:
            frappe.throw(_("Retention Percentage must be between 0 and 100."), frappe.ValidationError)
        if max_amt < ZERO:
            frappe.throw(_("Maximum Withheld Amount cannot be negative."), frappe.ValidationError)

        if not self.is_new():
            prev = self.get_doc_before_save()
            if prev and not is_ipc_rollup_guard(self.boq_header):
                old_bal = to_decimal(prev.cumulative_balance, label="Cumulative Balance")
                new_bal = to_decimal(self.cumulative_balance, label="Cumulative Balance")
                if new_bal != old_bal:
                    frappe.throw(
                        _("Cumulative Retention Balance is maintained by governed IPC approvals only."),
                        frappe.ValidationError,
                    )
