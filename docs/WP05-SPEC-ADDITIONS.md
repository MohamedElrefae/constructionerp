# WP05 specification additions (separate from the approved 684 matrix)

**Scope:** isolated synthetic testing only (`phase1-iso.localhost`). The
approved WP02 expected matrix (`expected-matrix.json`, 684 entries,
sha256 `6e03fed017ea76a6cb859a0e88e28b7f9d1edd692e0735865b7b01545debc850`)
is preserved unchanged. WP03's template action grants (no print, export,
DocShare or self-approval; no role/template widening) are preserved unchanged.

WP05 adds a **separate restricted server-projection delivery contract** for
the same nine synthetic identities. These additions never widen a WP03
action grant; they define what the server may *serialize* for an authorized
current mandate:

1. Complete certificates projection (`get_scoped_certificate`) — whole
   certificate only; all member BOQ Headers must be covered by one complete
   active mandate; mixed-scope certificates are withheld with the generic
   denial. QS Observer receives summary fields only; Project Accountant
   receives approved-summary grain only; Owner/GM has no full-certificate
   route (only the 8-field summary).
2. 8-field GM summary (`get_gm_summary`) — one row per authorized
   `(Company, Project, Period)`: `approved_progress_pct`,
   `certified_gross_work`, `billed_incl_tax`, `net_payable`,
   `collected_cash`, `net_payable_outstanding`,
   `retention_held_pool_closing`, `unrecovered_advance_remaining`, plus
   separate retention release collected/pending status. Incomplete evidence
   suppresses totals and returns an explicit incomplete/retry indicator.
   Duplicate/shared invoice, receipt, release or financial-summary evidence
   and contradictory components-vs-total or net-payable evidence fail closed;
   receipt allocations must match the eligible invoice party and currency.
   `approved_progress_pct` respects the requested period cutoff, excludes
   future measurements, applies signed downward corrections in deterministic
   order, and refuses to blend incompatible BOQ units without governed weights.
   All aggregated money must use one governed project reporting currency
   (the project's company `default_currency`): certificate, invoice, allocated
   payment and retention-release currencies must be present and match it;
   mixed or ambiguous currency evidence withholds without FX conversion.
3. Journal projection (`get_scoped_journal`) — Project Accountant and
   Finance Checker only, with row-level project/BOQ/cost-center/account
   scope coverage by one mandate and HR/private fields excluded.
4. Finance views (`get_scoped_finance`) — Contract Held-Fund Pool/Release,
   Payment Entry and Sales Invoice projections for finance roles and
   contract-bound held-fund views for Contracts Manager. Raw native
   Journal Entry/Sales Invoice/Payment Entry/Held-Fund routes are denied to
   mandate users.
5. Rates projection (`get_scoped_rates`) — role-specific field contract:
   QS Reviewer contract rate only; PM/Accountant matching contract rate and
   line value; Contracts Manager and Finance Checker commercial/cost view;
   zero rate fields for Site Engineer, QS Observer, Buyer, Storekeeper and
   Owner/GM. Native BOQ totals/rates and measurement reference rates are
   stripped for every mandate user before native delivery.
6. Files: metadata/download projection and file privacy — classification-based
   preview/download/upload rights, duplicate file reference withholding,
   uploader-owner fallback removal after mandate loss, no-store responses,
   and direct private-file route reauthorization on every request.
7. Storekeeper warehouse-receipt projection (`get_scoped_receipt`) —
   quantity-only receipt view for warehouse-bound mandates; no rates,
   prices or amounts.
8. Output denial — no template grants print/export; all print, PDF, report,
   prepared-report, synchronous/background export and retrieval routes deny
   the nine users with the generic message. No default output exception is
   granted to any of the nine.
9. Permanent trusted schema — construction-owned BOQ Header fields
   `package`, `zone`, `execution_node`, `department`, `cost_center`,
   `account_scope`, `supplier_scope` are provisioned idempotently by
   `construction.setup.phase1_dimensions` and the `v10_0` patch; migration
   never guesses values and strict BD-15 fails closed on blanks.

These additions are covered by `tests_offline/test_phase1_wp05_projection_policy.py`
and the integrated evidence under `evidence/wp05-runtime/`.
