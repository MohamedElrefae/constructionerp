# `FD-11` Owner-Certification Revision — Local Verification Report

| Field | Value |
|---|---|
| **Date** | 2026-12-08 |
| **Repository** | `MohamedElrefae/constructionerp` |
| **Checkout** | `/home/mohamed/frappe-bench/apps/construction` |
| **Branch / HEAD** | `develop` / `0115fca99da34c67d294e4acc67722d7c1a8fb8b` |
| **Working tree at start** | 13 untracked documentation files only; no staged or unstaged tracked changes |
| **Target site inspected** | `v16.localhost` (read-only SQL inspection only; zero mutations) |
| **Task class** | Planning / solution-design verification. No production code, DocType JSON, migration, fixture, test, branch, issue, pull request, or live-site mutation is authorized. |
| **Owner brief** | `FD-11` pilot-replay session handoff supplied 2026-12-08 (`FD11-REV-01`–`FD11-REV-09`) |

## Startup Baseline

Required startup commands were run from the repository root:

| Command | Result |
|---|---|
| `git rev-parse --show-toplevel` | `/home/mohamed/frappe-bench/apps/construction` |
| `git rev-parse --abbrev-ref HEAD` | `develop` |
| `git rev-parse HEAD` | `0115fca99da34c67d294e4acc67722d7c1a8fb8b` |
| `git status --short` | 13 untracked documentation files; nothing else |
| `python3 scripts/schema_drift_checker.py` | PASS — `Schema facts match live DocType JSON. Schema-owning DocTypes: 42; Override-only folders: 1.` |
| `python3 scripts/ai_context_check.py` | PASS — `Checks passed: 12`, `Checks failed: 0`, `ALL CHECKS PASSED` (includes 232 JS tests) |

### Files Read

- `AGENTS.md`; `docs/ai/PROFESSIONAL_ENGINEERING_STANDARD.md`; `SESSION_MEMORY.md` (IPC entries); `docs/ai/CONTEXT_INDEX.md`; `docs/ai/SCHEMA_FACTS.md` (IPC schemas); `AGENT_WORKFLOW.md` (checked governed-workflow applicability; this is not a dispatched worker task).
- `docs/ai/work-items/construction-erp/planning/FD11_PILOT_REPLAY_PREPARATION_KIT.md`.
- `docs/ai/work-items/construction-erp/planning/PHASE2_IPC_PLAN.md` — `DEC-01`–`DEC-11`, `AD-01`–`AD-07`, `§2.1`, `§10.1`–`§10.2`, `§11`, `§21`, `§23`, `§26.1`.
- `docs/ai/work-items/construction-erp/planning/IPC_CONTEXT_HANDOFF.md` (`AD-06`, `AD-07`, `§5`).
- `docs/ai/work-items/construction-erp/planning/PHASE2_IPC_OPERATIONAL_RUNBOOK.md` (`§7`).
- Source: `construction/construction/doctype/ipc_calculation_item/*`, `ipc_calculation/*`, `ipc_financial_summary/*`, `ipc_contract_certificate/*`; `construction/services/ipc_service.py`, `ipc_workbench.py`, `ipc_invoice_bridge.py`; `construction/api/ipc_api.py`; `construction/hooks.py`; `construction/public/js/ipc_workbench.js`.
- Tests: `construction/tests/test_ipc_slice_2c.py`, `tests_offline/test_ipc_slice_2c_offline.py`.

---

## 1. Fifteen-Item Verification Results

Status key: **EXISTS** = implemented and evidenced; **PARTIAL** = some capability exists but the required contract is not met; **GAP** = not implemented.

| # | Verification question | Verified result | Evidence | Status |
|---|---|---|---|---|
| 1 | Does `IPC Calculation Item` already have Owner-certified quantity and value fields? | **Value: yes.** `owner_certified_value` (`Currency`, editable) and `approved_value` (`Currency`, editable) exist. **Quantity: no distinct Owner-certified quantity field.** `current_certified_cum_qty` (`Float`, editable) is the single effective certified cumulative quantity; `variance_qty` is read-only and computed as `target_k - submitted_cum_qty`, not Owner-vs-system. `prior_certified_cum_qty`, `period_certified_qty`, `accepted_measured_cum_qty`, and `submitted_cum_qty` exist. | `construction/construction/doctype/ipc_calculation_item/ipc_calculation_item.json`; `ipc_service.py::_reconcile_ipc_items_from_overrides` (~2143, ~2255–2292) | **PARTIAL** |
| 2 | Does it already have `system_calculated_value`, `owner_certified_value`, and `approved_value`? | **Yes**, all three exist on the item (`system_calculated_value` read-only; `owner_certified_value` and `approved_value` editable). They are reconciled by the service and Workbench, and preserved through approval. | `ipc_calculation_item.json`; `ipc_service.py` (~2143, ~2274–2292); `ipc_workbench.py` (~252–308); `tests_offline/test_ipc_slice_2c_offline.py` (~2199–2203) | **EXISTS** |
| 3 | Does it already have `owner_certified_qty`, `approved_qty`, or equivalent fields? | **No.** A repo-wide search found no `owner_certified_qty` or `approved_qty` field. The identifiers `eff_approved_qty` / `effective_approved_qty` are local variables for the contractual/effective BOQ quantity, not an IPC Owner-approved quantity layer. There is also no `system_calculated_qty`. | `ipc_calculation_item.json` (68 fields); `grep owner_certified_qty/approved_qty` across `.py/.json/.js`; `ipc_service.py` (~1492, ~2239) | **GAP** |
| 4 | Does the workflow support Owner/Consultant review after internal approval? | **Partially.** Statuses are `Draft`, `Submitted for Certification`, `Returned`, `Consultant Signed — Pending Commercial Approval`, `Pending Reconciliation`, `Commercial Approved`, `Opening Locked`, `Rejected`, `Superseded`. `record_consultant_certification` moves `Submitted for Certification` → `Consultant Signed — Pending Commercial Approval` (or `Pending Reconciliation`). There is **no** explicit `QS Verified`, `Finance Verified`, or `Owner Certified` state; QS verification is `Progress Measurement` acceptance before IPC submission. No external Owner/Consultant role exists (`tabRole` has only the internal `Construction Owner`). | `ipc_calculation.json` (`status` options); `ipc_service.py` (~2113, ~2626–2705); `ipc_workbench.js` (~1285–1345); live `tabRole` query | **PARTIAL** |
| 5 | Can Owner/Consultant quantity and net value be edited before final approval? | **Partially.** `save_ipc_workbench_overrides` accepts item overrides (`current_certified_cum_qty`, `owner_certified_value`, `approved_value`) and summary overrides in `Draft`, `Returned`, `Submitted for Certification`, `Consultant Signed — Pending Commercial Approval`, and `Pending Reconciliation`; `record_consultant_certification` also accepts item/summary overrides. Allowed roles are `QS Engineer`, `Project Manager`, `Contracts Manager`, `Construction Owner`, `System Manager`. Audit fields exist (`override_reason_code`, `override_reason`, `supporting_evidence`, `override_approver`, `override_approval_time`, `variance_qty`, `variance_value`, `consultant_recorded_by/on`). **Gaps:** no Owner/Consultant identity field (only the internal recorder); no server-side guard against direct Desk edits of these editable fields outside the service; `supporting_evidence` is not enforced (reason code + reason only). | `ipc_workbench.py` (~55, ~78–89, ~493–522); `ipc_service.py` (~72, ~2274–2365, ~2626+); `ipc_calculation.py` terminal guard (~73–120) | **PARTIAL** |
| 6 | Does an Owner edit trigger financial-bridge recalculation? | **Yes through the service paths only.** `record_consultant_certification` and the Workbench save call `_reconcile_ipc_items_from_overrides` and `_reconcile_summary_bridge_rows`, which recalculate item values, period movements, and the summary bridge. Tests cover summary overrides and item quantity/value overrides. Direct Desk edits do not trigger this recalculation, and no test can cover `owner_certified_qty` because the field does not exist. | `ipc_service.py` (~2143, ~2664–2700); `construction/tests/test_ipc_slice_2c.py` (~475, ~759, ~820); `tests_offline/test_ipc_slice_2c_offline.py` (~2199–2203) | **PARTIAL** |
| 7 | Does the next IPC inherit final approved cumulative quantity and value? | **Yes.** A new regular IPC reads the previous approved IPC (plus approved adjustment net effects) into `prior_certified_cum_qty` and `prior_approved_cum_value`; period movement is computed from those. Tests assert `IPC-002.prior_certified_cum_qty == IPC-001` approved cumulative quantity, and the plan already contains the `3,500 / 3,300 → 3,300 + 1,800 = 5,100` example. | `ipc_service.py` (~1492–1517, ~1661–1682); `test_ipc_slice_2c.py` (~556, ~1010, ~1144); `tests_offline/test_ipc_slice_2c_offline.py` (~1738, ~1818, ~2708, ~3013, ~3092); `PHASE2_IPC_PLAN.md §23.1` | **EXISTS** |
| 8 | Is `Payment Entry` currently blocked until final approval? | **No.** `Payment Entry` appears only in the `has_permission` scope-enforcement list. There is no `doc_events` hook or validation tying a payment to IPC final approval. `Sales Invoice` submission is gated on `Commercial Approved`, but payment is not. | `hooks.py` (~288–334, ~517); `ipc_invoice_bridge.py` (~206–210); no Payment Entry service guard | **GAP** |
| 9 | Is the external signed PDF already optional in UI/workflow? | **No.** `record_consultant_certification` requires `owner_ipc_document` via `validate_private_pdf_attachment(..., require_present=True, ...)`, plus `owner_ipc_reference` and `consultant_certified_date`; `approve_ipc_commercial` re-validates the PDF and its SHA-256. The schema field is not `reqd`, but the workflow transition is. The Desk dialog also requires the attachment. | `ipc_service.py` (~2643–2660, ~2848+); `ipc_workbench.js` (~1266–1282); `ipc_calculation.json` (`owner_ipc_document`) | **GAP** vs `FD11-REV-01` |
| 10 | Does `IPC-000` support mid-contract opening balances? | **Yes.** `create_opening_baseline_ipc` accepts `items_payload`, `financial_summary_payload`, and `opening_reference`; the IPC carries `is_opening_baseline`, `pre_opening_history_unavailable`, `pre_opening_exception_note`, and `pre_opening_exception_approved_by`. Finance verification and Commercial lock exist; opening IPCs are non-invoiceable. Tests exercise opening items payloads. | `ipc_api.py` (~37–51); `ipc_service.py` (~781–820, ~1146, ~1172); `test_ipc_slice_2c.py` (~459, ~745); `tests_offline/test_ipc_slice_2c_offline.py` (~1271, ~1477) | **EXISTS** |
| 11 | Does `FD-11` currently require two signed certificates? | **Yes, before this revision.** `FD11_PILOT_REPLAY_PREPARATION_KIT.md`: governance reminder (pre-revision line 20), Exhibit D (pre-revision lines 147–165), replay Step 2 (pre-revision lines 207–212), Step 3 (pre-revision lines 213–214), scorecard checks 1/3/4 (pre-revision lines 224–228), confidentiality note (pre-revision lines 230–234). `PHASE2_IPC_PLAN.md` also records the two-signed-certificate requirement in several places. | FD-11 kit; `PHASE2_IPC_PLAN.md` (~485–490, ~889, ~899, ~916, ~929, ~943, ~958, ~970, ~984, ~1019, ~1108) | **REVISED** (this task) |
| 12 | Do the five FD-11 checks currently reference signed certificates? | **Yes, before this revision.** Check 1 referenced the prior signed certificate; check 3 required line-by-line tie-out to signed Owner schedules; check 4 referenced signed commercial adjustments; check 5 referenced historical IPC immutability. Check 2 was quantity continuity. Section `4.2` is now replaced by the Owner's six-check scorecard. | FD-11 kit (pre-revision lines 220–228) | **REVISED** |
| 13 | Are the four SoD users and their project access implemented? | **No.** Live read-only role counts: `QS Engineer` = 0 enabled users, `Contracts Manager` = 0; `Accountant` = 5, `Accounts Manager` = 7, `Construction Owner` = 5, `Project Manager` = 4, `Site Engineer` = 9. The roles exist and are enabled, but the four distinct users are not provisioned, and no pilot project or `User Scope Context` access has been established (all 15 projects have `customer = NULL`). | Live `tabHas Role`/`tabUser`/`tabRole`/`tabProject` queries on `v16.localhost` (read-only) | **GAP** |
| 14 | Are Egyptian VAT, WHT, advance, retention, and revenue accounts present? | **Partially.** `Elrefae` has `4110 - Sales - E`, `2310 - TDS Payable - E`, and `GST - E`; the only sales tax template is `Egypt Tax - E` using `GST - E` at `10%` `On Net Total`. No explicit Output VAT Payable, VAT direct-remittance receivable, customer-advance liability, or initial/final retention receivable accounts were verified. | Live `tabAccount` / `tabSales Taxes and Charges Template` / `tabSales Taxes and Charges` queries (read-only) | **GAP** |
| 15 | Is the IPC summary billing item present? | **No.** `SELECT COUNT(*) FROM tabItem WHERE item_code LIKE 'IPC%'` returned `0`; no `IPC-CONTRACT-WORKS` non-stock sales item exists. | Live `tabItem` query (read-only) | **GAP** |

---

## 2A. The Three Structural Layers (Owner correction, 2026-12-08)

The IPC data model has **three structural layers** that roll up into each other. The `system` / `owner` / `approved` reconciliation is a dimension carried *inside* Layers 2 and 3; it is not the layer structure.

| Layer | Name | Structure | Rollup rule | Status |
|---|---|---|---|---|
| **1** | **Site execution detail across many locations** | `Progress Measurement` + `Progress Measurement Line` (`boq_item`, `boq_item_stage`, `execution_node`, `location_ref`, `previous_accepted_qty`, `period_qty_delta`, `resulting_cumulative_qty`, `stage_planned_qty_snapshot`, `percent_retention`, `retention_note_ref`), frozen into `IPC Measurement Snapshot` per `(boq_item, stage, location)` with evidence manifest hashes | Per measurement line: `resulting_cumulative_qty = previous_accepted_qty + period_qty_delta` | **EXISTS** |
| **1 → 2** | Rollup | Layer-1 accepted quantities summed per BOQ Item | `IPC Calculation Item.accepted_measured_cum_qty == SUM(IPC Measurement Snapshot.cum_accepted_qty)` for that item at the cutoff | **EXISTS** |
| **2** | **BOQ Item rollup** | `IPC Calculation Item` — one row per eligible BOQ Item, carrying quantities, tolerance, rate bands, `L / M / N / P`, and the value reconciliation triple | `period_certified_qty = current − prior`; `N = L × M`; `P = L − N` | **EXISTS**, except the quantity reconciliation triple (row 3 above) |
| **2 → 3** | Rollup | Layer-2 approved period values summed into gross work, split by variation | `Gross Certified Work (Original/Variations) == SUM(period_approved_value)` by `is_variation_item` | **EXISTS** |
| **3** | **IPC summary with contractual deductions** | `IPC Financial Summary` — 17 typed components with the amount reconciliation triple and cumulative balances, reconciling to `approved_net_payable` | Bridge formula in `PHASE2_IPC_PLAN.md §9` | **EXISTS** |

Consequences for the FD-11 rehearsal dataset:

- Layer 1 must show **many locations per BOQ Item** with measurement book/page and QS acceptance, not a single item-level number.
- A `-1` correction is a **new dated Layer-1 line** referencing the superseded line; the original line is never edited.
- `IPC-000` has **no Layer-1 measurement lines**; it is a locked opening baseline.
- Layer-2 and Layer-3 rows each carry `system` / `owner` / `approved` plus variance, reason code, and evidence.

---

## 2. Additional Findings

| ID | Finding | Evidence | Consequence |
|---|---|---|---|
| `F-01` | The workflow hard-requires a private signed Owner PDF at consultant certification and again at Commercial approval. | `ipc_service.py` ~2643–2660, ~2848+; `ipc_workbench.js` ~1266–1282 | `FD11-REV-01` cannot be executed without a code change or an internally signed substitute document. The Owner decision makes the external certificate optional, not the internal evidence itself. |
| `F-02` | There is no explicit Finance verification/approval step on a regular positive IPC. `finance_verified_by/on` is set only for `IPC-000`, contract opening certificates, and the negative `Pending Reconciliation` stamp. | `ipc_service.py` ~1146, ~2783, ~3608; `ipc_workbench.js` ~1310–1311 | `FD11-REV-02`/`FD11-REV-05` (Finance verifies before Owner submission) are not implemented for `IPC-001`/`IPC-002`. |
| `F-03` | `Payment Entry` is not gated by IPC final approval. | `hooks.py`; no Payment Entry validation | `FD11-REV-05` is not enforced. |
| `F-04` | At Layer 2 there is no parallel Owner-certified quantity reconciliation (`system_calculated_qty`, `owner_certified_qty`, `approved_qty`) or quantity-variance audit. The three structural layers themselves exist (Section 2A). | `ipc_calculation_item.json`; `ipc_service.py` | The Owner may edit the single `current_certified_cum_qty`, but the system cannot retain all three quantity reconciliation values at Layer 2 as `AD-06` already does for value. |
| `F-05` | There is no external Owner/Consultant actor or role; `consultant_recorded_by` records the internal user who entered the data. | `ipc_calculation.json`; `tabRole` | The business actor in the Owner brief must be mapped to an internal recorder plus an external reference, or a new role/identity field must be approved. |
| `F-06` | `owner_certified_value`, `approved_value`, and `current_certified_cum_qty` are editable fields with write permission, and the controller does not validate them before terminal state. | `ipc_calculation_item.json`; `ipc_calculation.py` | A user with write permission can bypass the Workbench service's recalculation/audit by editing the child table directly. |
| `F-07` | The status model is coarser than the Owner brief: no `QS Verified`, `Finance Verified`, or distinct `Owner/Consultant Certified` state. | `ipc_calculation.json` status options; `ipc_service.py` | The mapping must reuse existing states and stamps; inventing duplicate status fields is prohibited by the brief. |
| `F-08` | `PHASE2_IPC_PLAN.md §10.2` item 2 mandates the private PDF gate; the FD-11 brief makes external certificates optional. | `PHASE2_IPC_PLAN.md` ~486–490 | A clearly identified FD-11 amendment is required so the plan is not silently contradicted. |
| `F-09` | `PHASE2_IPC_PLAN.md` records `finance_verified_by/on` as required only on `IPC-000` and `Pending Reconciliation`. | `PHASE2_IPC_PLAN.md` ~353 | The Owner brief's Finance verification requirement for every IPC needs an explicit amendment/work item. |
| `F-10` | The brief's per-item Exhibit D table records final approved **value** but no final approved **quantity** column, while its rule 3 requires the final approved cumulative quantity to be retained. | Owner brief §9.2 | Recommend adding a `Final Approved Qty` column when `approved_qty` is implemented; recorded here instead of silently altering the Owner brief. |

---

## 3. Phase 2 IPC Workflow / State Mapping

The brief requires mapping business states to actual fields and states rather than inventing duplicate status fields. Current mapping:

| Business state in Owner brief | Existing implementation | Gap | Planning-only mapping recommendation |
|---|---|---|---|
| `Draft` | `IPC Calculation.status = Draft`; Site Engineer/PM prepares and records measurement. | None. | Keep `Draft`. |
| `QS Verified` | No IPC state. QS accepts `Progress Measurement`; acceptance dates are frozen in `IPC Measurement Snapshot`. | No IPC-level stamp/state. | Keep measurement acceptance as the evidence; optionally add a QS verification stamp/state only if the Owner requires it. Do not duplicate the measurement acceptance. |
| `Commercial Reviewed / Issued to Finance` | `Submitted for Certification` via `submit_ipc_for_certification`; `submitted_by`/`submitted_on` stamped. | No distinct "issued to Finance" stamp. | Reuse `Submitted for Certification` + `submitted_by`; add Finance verification before Owner submission. |
| `Finance Verified` | `finance_verified_by/on` exists but is not set for regular positive IPCs. | Missing service/state for `IPC-001`/`IPC-002`. | Add a regular-IPC Finance verification action (reusing the fields) and require it before consultant/Owner certification. |
| `Submitted for Owner / Consultant Review` | Same `Submitted for Certification` state. | No separate marker. | Distinguish by presence of Finance verification; no new status field unless approved. |
| `Owner / Consultant Certified` | `Consultant Signed — Pending Commercial Approval` after `record_consultant_certification`; `Pending Reconciliation` if net negative. | PDF is mandatory; no Owner-certified quantity fields; external Owner identity is not captured. | Make PDF optional, add quantity layers, and record the external reference/certifier identity. |
| `Commercial Approved / Finally Approved` | `Commercial Approved` via `approve_ipc_commercial`; snapshot/hash frozen; SoD enforced. | None for the state itself. | Keep; ensure Finance re-verification is invalidated/re-required after an Owner edit. |
| `Invoiced` | `invoicing_status` + linked summary `Sales Invoice`; unique active locks. | None. | Keep. |
| `Paid` | No IPC state; `Payment Entry` is not gated. | Missing gate. | Add a Payment Entry validation that the linked IPC is finally approved and the amount ties to `approved_net_payable`. |
| `Cancelled / Superseded / Adjusted` | `Rejected`, `Superseded`, `IPC Adjustment / Correction`, governed supersession. | None for the governed paths. | Keep; never unlock an approved IPC for a post-approval Owner change. |

---

## 4. Revised `FD-11` Acceptance Checklist

`FD-11` may close only when all are evidenced:

**Site prerequisites**
- [ ] Real Employer/Owner `Customer` exists and is linked to the pilot `Project`.
- [ ] Real pilot `Project` exists under `Elrefae` with contract dates.
- [ ] Locked `BOQ Header`(s) exist with `orig_lock_items == non_variation_items`.
- [ ] Four distinct SoD users exist with verified whole-pilot-project `User Scope Context`.
- [ ] Egyptian VAT template replaces the placeholder `10% GST`.
- [ ] VAT, WHT, advance, initial retention, final retention, and revenue accounts exist.
- [ ] Non-stock IPC summary billing item exists.
- [ ] `enable_progress_measurement_ledger = 1`; `enable_ipc_certification = 1`; `negative_ipc_invoicing_enabled = 0`.

**Replay prerequisites**
- [ ] `IPC-000` is a mid-contract opening baseline with prior cumulative quantities, certified value, advance, retentions, deductions, and prior invoiced/collected baseline.
- [ ] `IPC-000` is Finance-verified and Commercial-locked, and is non-invoiceable.
- [ ] `IPC-001` and `IPC-002` use the same locked BOQ and active commercial profile.
- [ ] Each regular IPC passes Site → QS → PM/Contracts → Finance verification.
- [ ] Each regular IPC supports Owner/Consultant quantity and net-value certification.
- [ ] Each regular IPC is finally approved before invoice creation.
- [ ] `Payment Entry` is posted only after final approval.

**Three-layer structural tie-out**
- [ ] Layer 1 shows site execution detail across many locations per BOQ Item, with measurement book/page and QS acceptance evidence.
- [ ] Layer 1 rolls up to Layer 2 `accepted_measured_cum_qty` at `0.000`.
- [ ] Layer 2 rolls up to Layer 3 gross certified work (original/variations) at `0.00`.
- [ ] Layer 3 applies contractual deductions per component and reconciles to `approved_net_payable` at `0.00`.
- [ ] A `-1` correction is a new dated Layer-1 line; no prior measurement line is edited.
- [ ] `IPC-000` carries no Layer-1 measurement lines.

**Tie-out (all at `0.00` at certificate precision)**
- [ ] `IPC-000` opening balances tie to the legacy certificate/ledger.
- [ ] Internal approval chain is complete with separated users.
- [ ] Owner-certified value reconciliation is retained per BOQ Item.
- [ ] Owner-certified quantity reconciliation is retained per BOQ Item.
- [ ] `IPC-001` final approved cumulative quantity/value equals `IPC-002` opening quantity/value.
- [ ] Financial bridge reconciles to approved net payable.
- [ ] Linked summary `Sales Invoice` reconciles to the bridge.
- [ ] `Payment Entry`, if posted, reconciles to final approved net payable.
- [ ] `IPC Register and Contract Financial Status` shows zero reconciliation mismatches.
- [ ] Five-vector immutability holds and `approved_snapshot_sha256` is unchanged.

---

## 5. Test Plan

No tests were added or modified in this planning task. The following is the required test plan for the later authorized implementation.

| # | Case | Layer | Expected evidence |
|---|---|---|---|
| 1 | Mid-contract `IPC-000` opening with prior cumulative quantity/value and financial balances | 2 + 3 | Opening rows tie `0.00`; no Layer-1 lines; `Opening Locked`; invoice attempt rejected; finance and commercial stamps separated. |
| 2 | Layer-1 site execution across many locations | 1 | `resulting_cumulative_qty = previous + delta` per line; multiple locations per item; measurement book/page and QS acceptance present. |
| 3 | Layer 1 → Layer 2 rollup | 1 → 2 | `accepted_measured_cum_qty` equals the sum of that item's snapshot `cum_accepted_qty` at `0.000`. |
| 4 | Layer 2 → Layer 3 rollup | 2 → 3 | Gross work original/variations equals the sum of `period_approved_value` split by variation at `0.00`. |
| 5 | Layer 3 contractual deductions and bridge | 3 | All 17 components reconcile to `approved_net_payable` at `0.00`; deductions never merged. |
| 6 | `IPC-001` full internal chain (Site → QS → PM/Contracts → Finance) | 1–3 | Each step by a distinct authorized user; denied-user and wrong-role cases fail closed. |
| 7 | `IPC-002` consecutive period | 2 + 3 | `IPC-002.prior_certified_cum_qty == IPC-001` final approved cumulative qty and same for value. |
| 8 | Owner quantity edit at Layer 2 (`owner_certified_qty != system_calculated_qty`) | 2 | All three quantity reconciliation values retained; variance, reason, evidence, approver, and timestamp recorded; `approved_qty` drives carry-forward. |
| 9 | Owner net-value edit at Layer 2 (`owner_certified_value != system_calculated_value`) | 2 | Same audit retention for value; system value never overwritten. |
| 10 | Financial-bridge recalculation after each Owner edit | 2 + 3 | All 17 components recalculate with `Decimal`; no stale totals; cumulative prior/current net payable consistent. |
| 11 | Finance re-verification after an Owner edit that follows Finance verification | 3 | Prior Finance stamp is invalidated; Commercial approval is blocked until Finance re-verifies. |
| 12 | Final Commercial approval and freeze | 2 + 3 | Independent approver; snapshot and policy hashes frozen; later edit attempts blocked. |
| 13 | Summary `Sales Invoice` | 3 | Exactly one active non-cancelled invoice; summary-only rows; `0.00` tie-out at certificate precision. |
| 14 | Post-approval `Payment Entry` | 3 | Payment blocked before final approval; allowed after; amount ties to approved net payable; no duplicate payment. |
| 15 | Next-IPC carry-forward | 2 + 3 | Approved (not system) cumulative quantity/value and adjustment net effects become the opening basis. |
| 16 | `-1` correction as a new dated Layer-1 line | 1 | Original measurement line unchanged; new line references it; negative classification set. |
| 17 | Five-vector immutability | 1–3 | Later PM, dated `-1` correction, approved BOQ revision, WBS stage change, and forward `IPC Adjustment` leave `IPC-001`/`IPC-002` and `approved_snapshot_sha256` unchanged. |
| 18 | Direct Desk/REST edit of an approved IPC | 2 + 3 | Hard-blocked by terminal immutability. |
| 19 | Post-approval Owner change | 2 + 3 | No direct edit; governed `IPC Adjustment`/next-IPC negative movement/supersession preserves the original. |
| 20 | Direct Desk edit of editable Owner/approved item fields before approval | 2 | Must not save without the service's bridge recalculation and audit fields (requires a controller validation work item). |

---

## 6. No-Code / Planning-Only Change Log

| Change | Type | Detail |
|---|---|---|
| Revised `FD11_PILOT_REPLAY_PREPARATION_KIT.md` | Documentation | Governance reminder, Exhibit D, replay Steps 2–3, and the six-check scorecard updated to the Owner-confirmed mid-contract cutover model. |
| Amended `PHASE2_IPC_PLAN.md` | Documentation | Clearly identified FD-11 amendment cross-referencing this report; no `DEC-*`/`AD-*` decision changed. |
| Added `FD11_SYNTHETIC_REHEARSAL_BRIEF_FOR_ONLINE_AGENT_2026-12-08.md` | Documentation | End-to-end brief for the online research agent to produce a synthetic `IPC-000`/`IPC-001`/`IPC-002` rehearsal dataset across the three structural layers. |
| Added Section 2A (three structural layers) to this report | Documentation | Owner correction: the layers are site execution detail → BOQ Item rollup → IPC summary with deductions; `system`/`owner`/`approved` is a reconciliation dimension inside Layers 2 and 3. |
| Added this verification report | Documentation | Fifteen-item verification, workflow mapping, acceptance checklist, test plan, and change log. |
| Production code / DocType JSON / migration / fixture / test / branch / issue / pull request / live-site mutation | None | Not authorized and not performed. |

**Required future implementation work (not authorized here):** parallel quantity fields and audit; optional-PDF Owner certification path; regular-IPC Finance verification action; `Payment Entry` approval gate; controller validation against direct Owner-field edits; Owner/Consultant identity/role decision; plan amendments for `§10.2` and the `finance_verified_by` scope.

**Unrelated working-tree changes preserved:** the 13 untracked documentation files listed by `git status` were not touched.

---

## 7. Limits

- No live replay was executed; no pilot `Customer`, `Project`, BOQ, users, VAT template, accounts, or billing item were created.
- The `v16.localhost` inspection was read-only SQL; it does not prove the runtime UI behavior.
- No external signed certificate or Owner/Consultant document was reviewed.
- The plan's historical dated entries that state "two signed certificates" are retained as history; the new amendment governs `FD-11` closure.
- `PHASE2_IPC_PLAN.md` remains a living document; implementation may reveal further gaps.
