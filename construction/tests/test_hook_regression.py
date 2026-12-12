import frappe
from frappe.tests.utils import FrappeTestCase


class TestBOQHookRegression(FrappeTestCase):
    def test_scope_wildcard_hook_preserved(self):
        import construction.hooks as hooks

        self.assertIn("*", hooks.doc_events)
        self.assertEqual(
            hooks.doc_events["*"]["validate"],
            "construction.overrides.scope_enforcement.validate",
        )

    def test_boq_transaction_hooks_registered(self):
        """The single-handler DocTypes keep the EXACT shared BOQ validator."""
        import construction.hooks as hooks

        for doctype in (
            "Purchase Order",
            "Purchase Receipt",
            "Purchase Invoice",
            "Stock Entry",
            "Material Request",
        ):
            with self.subTest(doctype=doctype):
                self.assertEqual(
                    hooks.doc_events[doctype]["validate"],
                    "construction.services.boq_transaction_validation.validate_document",
                )

    def test_sales_invoice_hook_order(self):
        """Sales Invoice runs the IPC bridge validator before the shared BOQ validator."""
        import construction.hooks as hooks

        si_hooks = hooks.doc_events["Sales Invoice"]
        self.assertEqual(
            si_hooks["validate"],
            [
                "construction.services.ipc_invoice_bridge.validate_sales_invoice",
                "construction.services.boq_transaction_validation.validate_document",
            ],
        )
        for event_name, handler in (
            ("on_update", "construction.services.ipc_invoice_bridge.on_update_sales_invoice"),
            (
                "before_submit",
                [
                    "construction.services.ipc_invoice_bridge.before_submit_sales_invoice",
                    "construction.services.ipc_settlement.before_submit_sales_invoice_settlement",
                ],
            ),
            (
                "on_submit",
                [
                    "construction.services.ipc_invoice_bridge.on_submit_sales_invoice",
                    "construction.services.ipc_settlement.on_submit_sales_invoice_settlement",
                ],
            ),
            (
                "on_cancel",
                [
                    "construction.services.ipc_invoice_bridge.on_cancel_sales_invoice",
                    "construction.services.ipc_settlement.on_cancel_sales_invoice_settlement",
                ],
            ),
            ("on_trash", "construction.services.ipc_invoice_bridge.on_trash_sales_invoice"),
        ):
            self.assertEqual(si_hooks[event_name], handler)
        self.assertIn(
            "construction.services.ipc_print.get_ipc_print_context",
            hooks.jinja["methods"],
        )

    def test_timesheet_validate_hook_order(self):
        """The Timesheet validation order is the EXACT ordered list."""
        import construction.hooks as hooks

        self.assertEqual(
            hooks.doc_events["Timesheet"]["validate"],
            [
                "construction.services.timesheet_designation.derive_row_designations",
                "construction.services.boq_transaction_validation.validate_document",
            ],
        )

    def test_journal_entry_validate_hook_order(self):
        """The Journal Entry validation order is the EXACT ordered list.

        The shared BOQ validator normalizes the BOQ chain first; the Journal
        Entry helper then derives and validates the authoritative BOQ project,
        because the wildcard scope hook never sees a Journal Entry Account
        project (a Journal Entry has no parent ``project`` field).
        """
        import construction.hooks as hooks

        self.assertEqual(
            hooks.doc_events["Journal Entry"]["validate"],
            [
                "construction.services.boq_transaction_validation.validate_document",
                "construction.services.boq_journal_project.validate_document",
                "construction.services.ipc_settlement.validate_journal_entry",
                "construction.services.ipc_held_fund_service.validate_held_fund_journal_entry",
                "construction.services.ipc_bank_guarantee_service.validate_event_journal_entry",
            ],
        )

    def test_journal_entry_update_after_submit_dispatch(self):
        """Frappe must load each submitted-voucher guard as a separate handler."""
        handlers = [
            "construction.services.ipc_settlement.before_update_after_submit_journal_entry",
            "construction.services.ipc_held_fund_service.before_update_after_submit_held_fund_journal_entry",
            "construction.services.ipc_bank_guarantee_service.before_update_after_submit_event_journal_entry",
        ]
        events = frappe.get_hooks("doc_events", app_name="construction")
        self.assertEqual(events["Journal Entry"]["before_update_after_submit"], handlers)
