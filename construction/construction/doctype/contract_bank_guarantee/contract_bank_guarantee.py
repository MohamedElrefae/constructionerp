import frappe
from frappe import _
from frappe.model.document import Document

IMMUTABLE_FIELDS = (
    "guarantee_key",
    "bank_guarantee",
    "company",
    "company_currency",
    "facility_currency",
    "project",
    "customer",
    "boq_header",
    "commercial_profile",
    "contract_reference",
    "issuing_bank",
    "bank_credit_facility",
    "bank_lg_number",
    "currency",
    "lg_type",
    "original_face_value",
    "issue_date",
    "prepared_by",
    "prepared_on",
)


class ContractBankGuarantee(Document):
    """One-to-one construction extension of a native ERPNext Bank Guarantee.

    Face, margin, status and expiry are derived from the immutable event ledger.  A
    Desk/REST save cannot update them; the governed service and event guards do.
    """

    def validate(self):
        from construction.services.ipc_bank_guarantee_service import is_guarantee_guard

        if self.is_new():
            if not is_guarantee_guard("__new__"):
                _throw_permission()
            if (self.status or "Draft") != "Draft":
                frappe.throw(_("A new construction guarantee must start in Draft."))
            return
        if not is_guarantee_guard(self.name):
            _throw_permission()
        previous = self.get_doc_before_save()
        if previous:
            from construction.services.ipc_bank_guarantees import values_match

            for field in IMMUTABLE_FIELDS:
                if not values_match(self.meta, field, previous.get(field), self.get(field)):
                    _throw_permission()
            # Derived exposure, status, expiry and hash fields move only through the
            # service event ledger.  Reaching this controller already requires the
            # service-only guarantee guard, so no second value check is applied here.

    def on_trash(self):
        from construction.services.ipc_bank_guarantee_service import is_guarantee_guard

        if not is_guarantee_guard(self.name):
            _throw_permission()
        if self.status != "Draft":
            frappe.throw(_("An issued guarantee cannot be deleted."), frappe.ValidationError)


def _throw_permission():
    frappe.throw(
        _("Contract bank guarantees can only change through the governed treasury service."),
        frappe.PermissionError,
    )
