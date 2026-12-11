import frappe
from frappe import _
from frappe.model.document import Document


class ContractLGReductionRequest(Document):
    """Pending advance-guarantee reduction request; no GL effect until a bank endorsement."""

    def validate(self):
        from construction.services.ipc_bank_guarantee_service import is_guarantee_guard

        if self.is_new():
            if not (is_guarantee_guard("__new__") or is_guarantee_guard(self.guarantee)):
                _throw_permission()
            return
        if not is_guarantee_guard(self.guarantee):
            _throw_permission()

    def on_trash(self):
        _throw_permission()


def _throw_permission():
    frappe.throw(
        _("Guarantee reduction requests can only change through the governed treasury service."),
        frappe.PermissionError,
    )
