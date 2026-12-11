from frappe import _
from frappe.model.document import Document

IMMUTABLE_FIELDS = (
    "pool_key",
    "company",
    "project",
    "customer",
    "boq_header",
    "commercial_profile",
    "contract_reference",
    "currency",
    "company_currency",
    "rule_code",
    "deduction_type",
    "summary_bucket",
    "pool_code",
    "pool_name",
    "accounting_class",
    "release_rule_summary",
    "receivable_account",
    "cost_center",
    "opening_booked_balance",
    "opening_certified_balance",
    "opening_as_of_date",
    "opening_source",
    "opening_reconciliation_reference",
    "cutover",
    "cutover_reference",
    "schedule_hash",
    "prepared_by",
    "prepared_on",
)


class ContractHeldFundPool(Document):
    """Per-contract releasable held-fund pool.

    Pools are created and verified only by ``ipc_held_fund_service``.  Direct Desk/REST
    saves cannot invent an opening balance, change the populated dimensions or move the
    pool to Active.
    """

    def validate(self):
        from construction.services.ipc_held_fund_service import is_pool_guard

        if self.is_new():
            if not is_pool_guard("__new__"):
                frappe_throw_permission()
            if (self.status or "Draft Opening") != "Draft Opening":
                import frappe

                frappe.throw(
                    _("A new held-fund pool must start in Draft Opening."),
                    frappe.ValidationError,
                )
            return

        if not is_pool_guard(self.name):
            frappe_throw_permission()
        previous = self.get_doc_before_save()
        if previous:
            for field in IMMUTABLE_FIELDS:
                if (previous.get(field) or "") != (self.get(field) or ""):
                    frappe_throw_permission()
            # Status moves stay inside the governed service: reaching this controller at all
            # already requires the service-only ``_pool_guard``; the service owns the
            # Draft Opening -> Active transition and its evidence/hash checks.

    def on_trash(self):
        from construction.services.ipc_held_fund_service import is_pool_guard

        if not is_pool_guard(self.name):
            frappe_throw_permission()
        if self.status != "Draft Opening":
            import frappe

            frappe.throw(
                _("An Active held-fund pool cannot be deleted."),
                frappe.ValidationError,
            )


def frappe_throw_permission():
    import frappe

    frappe.throw(
        _("Held-fund pools can only change through the governed treasury service."),
        frappe.PermissionError,
    )
