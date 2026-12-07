import frappe
from frappe import _
from frappe.model.document import Document

from construction.services.ipc_engine import HUNDRED, ZERO, dec_str, to_decimal


class AdvanceRecoveryPolicy(Document):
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

        pct = to_decimal(self.recovery_percentage, label="Recovery Percentage")
        orig = to_decimal(self.original_advance_amount, label="Original Advance Amount")
        opening = to_decimal(self.opening_recovered_amount, label="Opening Recovered Amount")
        ceiling = to_decimal(self.recovery_ceiling, label="Recovery Ceiling")

        if pct < ZERO or pct > HUNDRED:
            frappe.throw(_("Recovery Percentage must be between 0 and 100."), frappe.ValidationError)
        if orig < ZERO or opening < ZERO or ceiling < ZERO:
            frappe.throw(_("Advance amounts cannot be negative."), frappe.ValidationError)
        if opening > orig and orig > ZERO:
            frappe.throw(
                _("Opening Recovered Amount cannot exceed Original Advance Amount."),
                frappe.ValidationError,
            )

        if self.is_new():
            self.remaining_advance_balance = dec_str(max(ZERO, orig - opening))
            return

        prev = self.get_doc_before_save()
        if prev and not is_ipc_rollup_guard(self.boq_header):
            old_rem = to_decimal(prev.remaining_advance_balance, label="Remaining Advance Balance")
            new_rem = to_decimal(self.remaining_advance_balance, label="Remaining Advance Balance")
            if new_rem != old_rem:
                frappe.throw(
                    _("Remaining Advance Balance is maintained by governed IPC approvals only."),
                    frappe.ValidationError,
                )
