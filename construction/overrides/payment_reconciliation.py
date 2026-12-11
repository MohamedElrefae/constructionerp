"""Superclass-preserving Payment Reconciliation extension.

The mixed-invoice, company, currency and approval gates for IPC invoices must run immediately
before ERPNext mutates posted allocation references.  Extending the controller (rather than
editing ERPNext) covers the whitelisted reconcile button and the asynchronous Process Payment
Reconciliation job, both of which bypass the document ``validate`` event.
"""

from erpnext.accounts.doctype.payment_reconciliation.payment_reconciliation import PaymentReconciliation

from construction.overrides.payment_reconciliation_guard import PaymentReconciliationGuard


class CustomPaymentReconciliation(PaymentReconciliationGuard, PaymentReconciliation):
    pass
