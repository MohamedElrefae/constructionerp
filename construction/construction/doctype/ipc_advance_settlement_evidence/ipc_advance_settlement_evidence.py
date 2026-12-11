# Copyright (c) 2026, Mohamed Elrefae and contributors
# For license information, please see license.txt

from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import getdate

CLASSIFICATIONS = frozenset({"Order Advance", "Separate Party Advance", "Unallocated Advance", "Cash"})
STATUSES = frozenset({"Active", "Reversed", "Superseded"})


class IPCAdvanceSettlementEvidence(Document):
    """Persistent, invoice-scoped proof of how a settlement allocation was classified.

    ERPNext's ``Payment Ledger Entry`` identifies the invoice allocation and its exact
    ``voucher_detail_no``; ``Advance Payment Ledger Entry`` identifies the native advance source
    on ``against_voucher_type``/``against_voucher_no`` (normally a Sales Order), not the invoice.
    A previously unallocated receipt applied through Payment Reconciliation has neither an order
    source nor an APLE row, so the voucher alone cannot distinguish cash from advance after the
    native rows are rewritten.  This record preserves that scoped classification at the
    mutation boundary so later reconciliation, same-voucher splits, cancellation, unreconciliation
    and reapplication observe the same answer.
    """

    def validate(self) -> None:
        from construction.services.ipc_settlement import is_ipc_evidence_write_allowed

        if not is_ipc_evidence_write_allowed(self.evidence_key):
            raise frappe.PermissionError
        if (self.classification or "") not in CLASSIFICATIONS:
            frappe.throw(_("Invalid IPC advance settlement classification."), frappe.ValidationError)
        if (self.status or "") not in STATUSES:
            frappe.throw(_("Invalid IPC advance settlement evidence status."), frappe.ValidationError)
        if not self.invoice:
            frappe.throw(_("IPC advance settlement evidence requires an invoice."), frappe.ValidationError)
        if not self.voucher_type or not self.voucher_no:
            frappe.throw(
                _("IPC advance settlement evidence requires an allocation voucher."),
                frappe.ValidationError,
            )
        if self.effective_date:
            getdate(self.effective_date)

    def on_trash(self) -> None:
        if (self.status or "") == "Active" and not frappe.flags.get("ipc_evidence_maintenance"):
            frappe.throw(
                _("Active IPC advance settlement evidence cannot be deleted; reverse it instead."),
                frappe.ValidationError,
            )


def on_doctype_update() -> None:
    frappe.db.add_index("IPC Advance Settlement Evidence", ["invoice", "status"])
    frappe.db.add_index("IPC Advance Settlement Evidence", ["voucher_type", "voucher_no"])
