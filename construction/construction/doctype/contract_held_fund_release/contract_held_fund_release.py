from frappe import _
from frappe.model.document import Document


class ContractHeldFundRelease(Document):
    """A single approved/released tranche of one held-fund pool.

    Draft preparation may happen in the Desk form, but approval, reservation, settlement,
    cancellation and reversal are service-only.  The controller refuses a direct REST/Desk
    attempt to create an Approved row, change an approved amount, or submit/cancel without
    the governed transition context.
    """

    def validate(self):
        from construction.services.ipc_held_fund_service import (
            is_release_guard,
            is_release_reversal_guard,
            is_release_settlement_guard,
            validate_release_document,
        )

        if self.is_new():
            validate_release_document(self, is_new=True)
            return
        if (
            is_release_guard(self.name)
            or is_release_settlement_guard(self.name)
            or is_release_reversal_guard(self.name)
        ):
            return
        validate_release_document(self, is_new=False)

    def before_submit(self):
        import frappe

        from construction.services.ipc_held_fund_service import is_release_guard

        if not is_release_guard(self.name):
            frappe.throw(
                _("A held-fund release can only be submitted through the governed workflow."),
                frappe.PermissionError,
            )

    def before_update_after_submit(self):
        import frappe

        from construction.services.ipc_held_fund_service import (
            is_release_guard,
            is_release_reversal_guard,
            is_release_settlement_guard,
        )

        if not (
            is_release_guard(self.name)
            or is_release_settlement_guard(self.name)
            or is_release_reversal_guard(self.name)
        ):
            frappe.throw(
                _("A submitted held-fund release can only change through settlement or reversal."),
                frappe.PermissionError,
            )

    def before_cancel(self):
        from construction.services.ipc_held_fund_service import is_release_guard

        if not is_release_guard(self.name):
            import frappe

            frappe.throw(
                _("A held-fund release can only be cancelled through the governed workflow."),
                frappe.PermissionError,
            )

    def on_trash(self):
        import frappe

        from construction.services.ipc_held_fund_service import is_release_guard

        if not is_release_guard(self.name):
            frappe.throw(
                _("A held-fund release can only be removed through the governed workflow."),
                frappe.PermissionError,
            )
        if self.docstatus == 1:
            frappe.throw(_("Cancel a submitted release instead of deleting it."), frappe.ValidationError)
