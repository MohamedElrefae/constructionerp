import frappe
from frappe import _
from frappe.model.document import Document

from construction.services.ipc_deductions import (
    OPTIONAL_RULE_NUMERIC_FIELDS,
    IPCValidationError,
    reconcile_optional_numeric_flags,
)


class ContractDeductionTemplate(Document):
    def validate(self):
        self._reconcile_rule_presence()

    def _reconcile_rule_presence(self):
        """Apply Desk uncheck/clear intent on the template child rows (parent-save hook)."""
        previous = None if self.is_new() else self.get_doc_before_save()
        previous_rows = list((previous.get("rules") if previous else []) or ())
        by_name = {row.name: row for row in previous_rows if row.name}
        by_code = {str(row.rule_code or ""): row for row in previous_rows if row.rule_code}
        labels = {
            field: _(frappe.get_meta("Contract Deduction Template Rule").get_label(field))
            for field, _flag in OPTIONAL_RULE_NUMERIC_FIELDS
        }
        for row in self.get("rules") or ():
            previous_row = by_name.get(row.name) if row.name else None
            if previous_row is None:
                previous_row = by_code.get(str(row.rule_code or ""))
            try:
                updates = reconcile_optional_numeric_flags(row, previous_row, labels=labels)
            except IPCValidationError as exc:
                if exc.code == "deduction_specified_value_required":
                    rule_code, label = exc.message_args
                    frappe.throw(
                        _(
                            "Rule '{0}': enter a value for {1}, including 0 for an exact zero, "
                            "or untick the specify flag for no cap/limit."
                        ).format(rule_code, label),
                        frappe.ValidationError,
                    )
                frappe.throw(_(exc.message), frappe.ValidationError)
            for field, value in updates.items():
                row.set(field, value)
