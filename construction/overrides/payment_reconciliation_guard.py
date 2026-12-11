"""Guard mixin for ERPNext Payment Reconciliation.

Kept separate from the ERPNext subclass so the guard can be exercised by the offline suite
without importing vendor modules.  The real mutation boundary is ``reconcile_allocations``:
both the whitelisted ``PaymentReconciliation.reconcile`` method and the scheduled Process Payment
Reconciliation call it directly, so a document ``validate`` doc-event alone can never protect it.
"""


class PaymentReconciliationGuard:
    def reconcile_allocations(self, skip_ref_details_update_for_pe=False):
        from construction.services.ipc_settlement import validate_payment_reconciliation

        validate_payment_reconciliation(self)
        return super().reconcile_allocations(
            skip_ref_details_update_for_pe=skip_ref_details_update_for_pe
        )
