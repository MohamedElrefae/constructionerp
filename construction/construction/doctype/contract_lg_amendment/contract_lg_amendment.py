import frappe
from frappe import _
from frappe.model.document import Document


class ContractLGAmendment(Document):
    """Immutable bank-confirmed lifecycle event.

    Balance effects and hashes are written once by the treasury service.  Only a reversal
    through the service may move ``status`` to Reversed.  No Desk/REST edit or delete is
    allowed.
    """

    def validate(self):
        from construction.services.ipc_bank_guarantee_service import is_event_guard

        if self.is_new():
            if not is_event_guard("__new__"):
                _throw_permission()
            if (self.status or "Draft") != "Draft":
                frappe.throw(_("A new guarantee event must start in Draft."))
            return
        if not is_event_guard(self.name):
            _throw_permission()
        previous = self.get_doc_before_save()
        if previous and (previous.get("status") or "") == "Reversed":
            _throw_permission()
        if previous and (previous.get("event_hash") or ""):
            # An already hashed (Posted) event may only gain the service reversal stamp.
            for field in (
                "event_key",
                "guarantee",
                "event_type",
                "bank_reference",
                "effective_date",
                "posting_date",
                "face_before",
                "face_after",
                "face_delta",
                "margin_before",
                "margin_after",
                "margin_delta",
                "commission_amount",
                "called_amount",
                "called_margin_applied",
                "called_shortfall_amount",
                "event_hash",
                "journal_entry",
            ):
                from construction.services.ipc_bank_guarantees import values_match

                if not values_match(self.meta, field, previous.get(field), self.get(field)):
                    _throw_permission()

    def on_trash(self):
        _throw_permission()


def _throw_permission():
    frappe.throw(
        _("Guarantee events are immutable and can only be posted or reversed through the treasury service."),
        frappe.PermissionError,
    )
