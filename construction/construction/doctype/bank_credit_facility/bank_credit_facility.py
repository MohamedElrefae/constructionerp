import frappe
from frappe import _
from frappe.model.document import Document

IMMUTABLE_FIELDS = (
    "facility_key",
    "company",
    "company_currency",
    "issuing_bank",
    "bank_account",
    "facility_reference",
    "currency",
    "total_lg_facility_limit",
    "default_cash_margin_pct",
    "default_quarterly_commission_pct",
    "prepared_by",
    "prepared_on",
)


class BankCreditFacility(Document):
    """Company/bank/currency LG facility.

    The service creates the Draft, Finance activates it and every exposure stamp is
    recomputed under the facility lock.  Desk/REST cannot create, activate or move a
    facility directly.
    """

    def validate(self):
        from construction.services.ipc_bank_guarantee_service import is_facility_guard

        if self.is_new():
            if not is_facility_guard("__new__"):
                _throw_permission()
            if (self.status or "Draft") != "Draft":
                frappe.throw(_("A new facility must start in Draft."), frappe.ValidationError)
            return
        if not is_facility_guard(self.name):
            _throw_permission()
        previous = self.get_doc_before_save()
        if previous:
            from construction.services.ipc_bank_guarantees import values_match

            for field in IMMUTABLE_FIELDS:
                if not values_match(self.meta, field, previous.get(field), self.get(field)):
                    _throw_permission()

    def on_trash(self):
        from construction.services.ipc_bank_guarantee_service import is_facility_guard

        if not is_facility_guard(self.name):
            _throw_permission()
        if self.status != "Draft":
            frappe.throw(_("An activated facility cannot be deleted."), frappe.ValidationError)


def _throw_permission():
    frappe.throw(
        _("Bank credit facilities can only change through the governed treasury service."),
        frappe.PermissionError,
    )
