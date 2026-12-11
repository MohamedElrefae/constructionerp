import frappe
from frappe import _
from frappe.model.document import Document

from construction.services.ipc_deductions import (
    OPTIONAL_RULE_NUMERIC_FIELDS,
    IPCValidationError,
    reconcile_optional_numeric_flags,
)


class ContractDeductionTemplateRule(Document):
    def validate(self):
        labels = {field: _(self.meta.get_label(field)) for field, _flag in OPTIONAL_RULE_NUMERIC_FIELDS}
        try:
            updates = reconcile_optional_numeric_flags(self, self.get_doc_before_save(), labels=labels)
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
            self.set(field, value)
