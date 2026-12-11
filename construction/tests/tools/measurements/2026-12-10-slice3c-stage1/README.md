# Slice 3C stage one — held-fund pools and releases (offline evidence)

Date: 2026-12-10
Checkout: `apps/construction`, branch `develop`, HEAD `e83e3d5` plus the uncommitted
Slice 3A/3B/3C working tree. No commit, push, migration or live-site mutation was made.

## Implemented scope

- Generic `Contract Held-Fund Pool` per stable dimension
  `company / project / customer / contract / currency / pool`, derived from the applied
  Slice 3B releasable rules and the Finance-verified cutover.
- Opening booked balance is reconciled to the pool account GL through the opening date;
  certified cumulative opening is stored separately and never added to booked funds.
- `Contract Held-Fund Release` tranches with private evidence, Finance verification,
  distinct Commercial approval, atomic reservation, cash release and documented defect
  offset (including a cash/forfeiture split).
- Native balanced Journal Entry settlement against the pool receivable. Payment Entry is
  not used because a release is not an invoice settlement; no revenue invoice is created.
- Cancellation frees an unpaid reservation. Native Journal Entry reversal restores the
  receivable and reopens the reservation when the approval still stands.
- Booked holds are classified from validated posted Option-1 settlement vouchers
  (Payment Ledger allocation plus mapped component/account), never from IPC certification.
- Exact pool-to-GL reconciliation by company, account, project, cost center and posting
  date, with unclassified GL rows failing closed.
- Desk buttons and whitelisted API actions for pool ledger/reconcile/verify and release
  verify/approve/settle/cancel. Controllers refuse direct status, approval or amount
  manipulation outside the governed service.

## Evidence executed

| Check | Result |
|---|---|
| `pytest -q tests_offline` | 576 passed, 94 subtests passed |
| Slice 3C pure tests | 17 passed |
| Slice 3C service tests (`test_ipc_slice_3c_service_offline.py`) | 4 passed: booked-vs-certified, locking current reads, shared-stream ownership/attribution, mixed §4.2 pool creation |
| `python3 scripts/schema_drift_checker.py` | pass after intended schema regeneration |
| `python3 scripts/lint_scope_metadata.py` | pass (53 scoped DocTypes) |
| `python3 scripts/check_sql_suppressions.py` | pass (19 reviewed suppressions, no new suppression) |
| `python3 scripts/ai_context_check.py` | 12/12 checks, including 233 JS tests |
| `python3 scripts/check_localization_gates.py` source scan | `extract.missing = 0`, `raw_text.missing = 0`; new remediation strings added to `ar.po` |
| `ruff check` on changed 3C files | pass |
| `node --check` on new Desk JS | pass |
| Semgrep review ledger | independently pinned five findings, hook guard re-pinned to the candidate hook source |

## Stage-one remediation (2026-12-10)

- Pool creation now filters the mixed §4.2 schedule: stockpiles, advance recovery, taxes and
  non-refundable charges are skipped, while a rule that flags itself releasable but names a
  non-pool bucket still fails closed.
- Multiple releasable rules may own separate pools on the same canonical summary bucket
  and share one GL stream within the contract. The explicit per-rule openings must add up
  to the stream's GL through the cutover date. A rule detail (`IPC-RULE::<rule_code>`)
  attributes a booked voucher to its pool; without it a single-pool stream keeps the
  legacy component-only behaviour and a multi-pool stream fails closed as ambiguous. The
  pool account is the Slice 3A component mapping (a differing `gl_account_override` is
  refused until the mapping is aligned); the cost center is concrete (mapping or project)
  and a GL stream cannot be owned by another contract profile.
- Concurrency uses current locking reads for pool, release, GL, posting and reservation rows.
  Native booking cancellation/unreconciliation is refused when it would un-book a balance
  that is already consumed or reserved; posted held-fund settlement journals are immutable.
  Booked holds require an active *positive* posted Payment Ledger allocation, so a delinked
  or reversal-only voucher is not accepted as proof of a still-booked hold.
- Settlement idempotency now stores and verifies both the versioned request identity and the
  posted voucher hash, keeps the previous voucher identity on re-settle after reversal, and
  accepts a legitimate retry after reversal. Receivable-type pool accounts carry the
  contract customer; dedicated asset accounts carry no party. Company-currency and
  profile-precision checks are applied to settlement rows.
- Added offline service/controller/hook-path coverage and a supplied-applied-profile live
  test path. The legacy live lifecycle fixture remains explicitly labelled as a fixture, not
  as pool-creation evidence.

## Known outstanding items

- Live v16 integration was not executed: no migration, activation, live Desk replay,
  native voucher posting, two-connection approval race or live GL/bank tie-out. The
  authored live test file is `construction/tests/test_ipc_slice_3c_live.py`; the true
  two-connection race is additionally gated by `RUN_LIVE_HELD_FUND_RACE=1`.
- Localization deployment evidence remains stale after the new `ar.po` catalog:
  `freshness_evidence.json`/`localization_manifest.json` and the frozen Stage-2 evidence
  contract need re-collection on the authorized site; the local Frappe vendor checkout
  also diverges from the pinned vendor commit. These are recorded as pending, not passed.
- Historical/manual opening balances must first exist in the GL (for example via a
  Finance-reviewed opening entry) before pool creation. The service refuses an opening
  that does not reconcile to the GL. Each active pool also requires its own mapped
  receivable account and cost-center pair so its GL balance is unambiguous.
- Stage-one settlement intentionally supports company-currency pools. Foreign-currency
  held-fund settlement, retention-LG cash replacement, bank facilities, guarantee events,
  margin refunds and employer calls belong to stage two and are not exposed.
- The EGP 10,000 positive Commercial Adjustment and real-contract FD-11 acceptance remain
  open owner/Finance items and were not reclassified.
