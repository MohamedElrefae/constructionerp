# Phase 2 IPC — Operational Rollout, Reconciliation & Pilot Replay Runbook

**Status:** Slice 2D Operational Runbook (Target Site: `v16.localhost` unless separate written authorization is issued)  
**Controlling Blueprint:** [PHASE2_IPC_PLAN.md](PHASE2_IPC_PLAN.md)  
**Numeric Reference Baseline:** [PHASE2_IPC_TWO_CERTIFICATE_ILLUSTRATIVE_WALKTHROUGH.md](PHASE2_IPC_TWO_CERTIFICATE_ILLUSTRATIVE_WALKTHROUGH.md)  

---

## 1. Pre-Activation Checklist (`Construction Settings.enable_ipc_certification`)

Before enabling Phase 2 IPC certification on `v16.localhost`, verify every prerequisite below:

1. **Phase 1 Prerequisites Active:**
   - `Construction Settings.enable_stage_plan_revisions = 1`
   - `Construction Settings.enable_progress_measurement_ledger = 1`
   - Site measurement opening baselines reconciled against historical execution progress.
2. **Contract Master Data & Policies Active:**
   - Each contract's `BOQ Header` (or set of member `BOQ Header`s sharing a `contract_reference`) is **Locked** with baseline revisions recorded.
   - `Contract Commercial Profile` configured (`contract_type`, `deduction_mode`, `prices_include_vat`, `vat_rate_pct`, `vat_withholding_applies`, `vat_regime`, `vat_withholding_regime`, `rounding_precision`, `rounding_mode`, `rounding_tolerance`, `negative_ipc_invoicing_enabled = 0`) and transitioned to **`Active`** following Finance review (`activate_commercial_profile`).
   - Linked `Contract Quantity Tolerance Policy`, `Advance Recovery Policy`, and separate Initial & Final `Retention Policy` records created and validated.
3. **ERPNext Finance & Accounting Dimension Settings (`DEC-01`–`DEC-04`):**
   - Summary income/tax item codes and Company accounts verified (`disable_rounded_total = 1` on IPC invoices).
   - If using `BOQ Item` as an Accounting Dimension on `Sales Invoice Item`, confirm configuration matches Finance policy (`DEC-04`: detail per-BOQ-item lines remain forbidden on `is_ipc_invoice = 1`; only the 1:1 `Sales Invoice IPC Summary` table links to the approved certificate).
4. **Security, Scope & Roles Verified:**
   - Explicit role assignments checked for `QS Engineer`, `Contracts Manager`, `Project Manager`, `Accountant`, `Accounts Manager`, and `Construction Owner`.
   - `User Scope Context` defaults verified when `enable_scope_context = 1` (restricted users cannot view partial-WBS IPCs; whole-IPC authorization applies across forms, Desk workbench, Print, and `IPC Register & Contract Financial Status`).
5. **Bilingual Print & Report Readiness:**
   - Both Print Formats deployed and tested: `Construction Bilingual IPC Contract Certificate` and `Construction Bilingual IPC Calculation`.
   - `IPC Register and Contract Financial Status` Script Report accessible to authorized readers.
6. **Activation:**
   - Set `Construction Settings.enable_ipc_certification = 1`.

---

## 2. Opt-In & Safe Post-Approval Pause Policy

- **Dormant Deployment:** With `enable_ipc_certification = 0`, Phase 2 certification preparation and IPC invoicing remain blocked while pre-IPC workflows operate normally.
- **Pre-Transaction Rollback:** Toggling `enable_ipc_certification` back to `0` before any certificate leaves `Draft` reverts site behavior cleanly without residual ledger side effects.
- **Post-Approval Safe Pause (Never Delete Financial History):**
  1. Once any `IPC Calculation` or `IPC Contract Certificate` reaches `Opening Locked` / `Commercial Approved` or links to a `Sales Invoice`, **never** delete approved certificates, snapshots, or linked accounting entries.
  2. Legacy `BOQ Item Stage.certified_qty` and `stage_status = "Certified"` edits remain permanently locked wherever any approved IPC exists, preventing dual certification truths.
  3. Setting `enable_ipc_certification = 0` safely halts new `Draft` IPC preparation, post-approval `IPC Adjustment` approval, and new `Sales Invoice` linking while keeping approved certificates, audit appendices, bilingual print formats, and `IPC Register & Contract Financial Status` read-only and inspectable.

---

## 3. Mid-Contract & Zero Opening Baseline (`IPC-000`) Procedure

1. **New Contract Zero Opening:**
   - Create `IPC-000` (`create_opening_baseline_ipc` for standalone BOQ Header, or `create_contract_opening_certificate` across multiple member headers) with zero cumulative certified quantities and zero financial balances.
   - Obtain Finance verification stamp (`verify_opening_baseline_finance` / `verify_contract_certificate_finance`) and Commercial lock (`lock_opening_baseline_ipc` / `lock_contract_opening_certificate`).
2. **Mid-Contract Cutover Opening:**
   - Enter previously signed cumulative certified quantities per `BOQ Item` and opening `IPC Financial Summary` components (`Gross Certified Work`, `Advance Recovery`, `Initial Retention`, `Final Retention`, `Approved Net Payable`) tying to the last signed legacy certificate.
   - Verify policy opening balances (`Advance Recovery Policy` remaining balance, Initial & Final `Retention Policy` cumulative held).
   - **Finance Verification + Commercial Lock:** Both stamps are required before regular `IPC-001` preparation.
   - **`DEC-11` Hard Rule:** `IPC-000` carries `invoicing_status = "Not Applicable (Opening)"` and can **never** be linked to a `Sales Invoice`.

---

## 4. Routine Monthly Certification & Invoicing Cycle

1. **L2 — Field Execution & QS Acceptance:**
   - Site Engineers submit `Progress Measurement` sheets up to period `cutoff_date`; QS Engineers review and accept/reject (`Period Measurement` and `Dated Adjustment / Correction` referencing prior accepted PMs).
2. **L3 — Prepare & Submit System Certificate:**
   - Commercial / QS runs `prepare_ipc_calculation` or `prepare_contract_certificate` for the period (`ipc_period_start`, `ipc_period_end`, `cutoff_date`, optional committee caps).
   - Inspect frozen `IPC Measurement Snapshot` records, `Uncertified WIP`, Tolerance `VO Attention Required` signals, and Engine B/C diagnostics.
   - Transition to `Submitted for Certification` (`submit_ipc_for_certification` / `submit_contract_certificate`).
3. **Consultant Signed Evidence & Commercial Reconciliation Workbench:**
   - Attach the private signed Owner/Consultant PDF (`%PDF-`, validated SHA-256) and enter `owner_ipc_reference`, `consultant_certified_date`, item/summary overrides, and reason codes via `record_consultant_certification` / `record_contract_consultant_certification` or the Desk **Commercial Reconciliation Workbench**.
   - **Negative Net Payable (`DEC-09`):** When `approved_net_payable < 0`, the certificate routes through `Pending Reconciliation`, requiring independent `QS + Commercial + Finance` stamps (`record_negative_reconciliation_stamp`).
4. **Commercial Approval & Bilingual Print Package:**
   - Commercial Approver (distinct from preparer/submitter/consultant-recorder under non-bypass SoD) approves (`approve_ipc_commercial` / `approve_contract_certificate_commercial`).
   - System freezes `approved_snapshot_sha256`, closing policy balance snapshots, `BOQ Item.quantity_certified`, and `BOQ Header.total_certified_value`.
   - Print official bilingual EN/AR RTL certificate (`مستخلص جاري`) with optional Reconciliation & Audit Appendix toggle.
5. **L4 — Finance Summary-Only `Sales Invoice` & AR Settlement:**
   - **No Automatic Invoicing (`DEC-10`):** Accountant / Accounts Manager opens a new `Sales Invoice`, enables `is_ipc_invoice = 1`, `disable_rounded_total = 1`, and uses the **"Link Approved IPC"** picker to populate `Sales Invoice IPC Summary` and verify the green **Reconciled** banner.
   - Submit `Sales Invoice` (`1:1` lock transitions certificate `invoicing_status` → `Invoiced` and writes `IPC Invoice Link Audit`).
   - Record ERPNext `Payment Entry` receipts against the `Sales Invoice`; live `outstanding_amount` automatically updates the `IPC Register`.
   - If Finance cancels an invoice, `invoicing_status` transitions to `Invoice Cancelled — Re-issue Required` while preserving `Commercial Approved` and enabling clean re-issue.

---

## 5. Post-Approval Corrections & Supersession Playbook (Slice 2C)

1. **Ordinary Post-Approval `IPC Adjustment`:**
   - Create an `IPC Adjustment` (Desk button on approved certificate or `create_ipc_adjustment`) when a correction applies forward without cancelling the certificate's history.
   - Editing `corrected_qty`, `advance_recovery_delta`, retention deltas, or `supporting_evidence` invalidates prior Finance verification (`finance_verified_snapshot_sha256` mismatch) and requires fresh Finance review (`Verify Finance`) before Commercial approval.
   - Check **`Manual Adjusted Net Payable`** (`adjusted_net_payable_is_manual = 1`) only when Finance intentionally locks a fixed manual cash-due amount; unchecking it recalculates cash due from the active effective baseline (`100 → 90 → 80` stacked corrections automatically layer prior approved adjustments onto the baseline).
2. **Governed Supersession:**
   - Allowed only before active invoicing (un-invoiced or cancelled invoice only). Creates replacement certificate linked via `supersedes_*` / `superseded_by_*`, transitions the prior version to `Superseded` while preserving its frozen snapshots and audit hashes intact.

---

## 6. `IPC Register & Contract Financial Status` Reconciliation Procedure

1. Open Frappe Desk → Report: **`IPC Register and Contract Financial Status`** (or call `construction.api.ipc_api.get_ipc_register_report`).
2. Filter as needed by `Company`, `Project`, `Customer`, `BOQ Header`, `Contract Type`, `IPC Status`, `Invoicing Status`, `From/To Cutoff Date`, and `Certificate Scope` (`Top-Level Certificates` default prevents double-counting member IPCs against Contract Certificates).
3. Verify zero reconciliation mismatches (`Reconciliation Mismatches = 0` summary card):
   - **`Mismatch — Invoice / AR Discrepancy`**: Compare `Expected Invoice Total` vs `Invoice Total` (`Invoice Variance != 0` in invoice `Currency`), check `disable_rounded_total = 1`, or verify `ERPNext AR Outstanding (AR Currency)` against `Invoice Total (AR Currency)` in `AR Currency` (`party_account_currency`, which may be Company currency on multi-currency receivable accounts).
   - **`Mismatch — Missing Linked Sales Invoice` / `Unexpected Invoice Lock`**: Inspect `IPC Invoice Link Audit` and resolve draft/cancelled invoice lock state.
   - **`Invoice Cancelled — Re-issue Required`**: Action required by Finance to re-link and submit replacement `Sales Invoice`.
   - **`Unavailable (not snapshotted)`**: Expected display for pre-Slice-2B legacy approved records lacking closing advance balance snapshots (register never substitutes live mutable policy balances).
4. **Draft vs Posted KPI Totals & Multi-Currency Portfolios:**
   - **Draft Invoices Visible, Excluded From KPIs:** Approved certificates linked to Draft `Sales Invoice`s remain visible on their certificate rows (`Draft Linked (Reconciled)`), while contributing **`0.00`** to **`Total Invoiced Gross`** and **`Total Open AR Outstanding`** until submitted (`docstatus = 1`) and reverting to **`0.00`** if cancelled.
   - **Common-Currency AR & Multi-Currency Safety:** For foreign-currency invoices billed against a Company-currency receivable account (`party_account_currency`), the register displays `AR Currency`, `Invoice Total (AR Currency)`, `Paid Amount (AR Currency)`, and `ERPNext AR Outstanding (AR Currency)` in the receivable currency (`base_grand_total`). When active rows span multiple invoice or AR currencies, cross-currency summation is suppressed until filtered by `Company` or `Customer`.

---

## 7. Open Governance Gates & `FD-11` Pilot Exhibit Replay Worksheet

| Gate ID | Status | Operational Rule | Required Closure Evidence |
|---|---|---|---|
| **`FD-06`** | **Locked (`0`) — Owner-Approved for Phase 2 (2026-12-07)** | Contractual delay penalties (`غرامة تأخير`) ≠ VAT Credit Notes; `Contract Commercial Profile.negative_ipc_invoicing_enabled` stays `0` (`Carry Into Next IPC`) in Phase 2, routing negative-net certificates through `Pending Reconciliation`. | Owner operationally approved Phase 2 lock (`Q5`, 2026-12-07); ERPNext Credit Note (`is_return = 1`) and ETA linking rules scheduled for **Increment 4** (Separate Deductions Plan). |
| **`FD-07 Regime B`** | **Owner-Approved Operationally (2026-12-07)** | Both **Regime C (`14%` VAT, operational default for new contracts)** and **Regime B (`36% × 14% = 5.04%`, eligible pre-18-Jul-2025 contracts)** supported per `Contract Commercial Profile`; Option-1 3-voucher CoA flow (`BOQ Item` dimension non-mandatory on P&L for IPC invoices) and settlement-only `20%` VAT / `1%` WHT approved (`Q1`–`Q4`). | Owner operationally approved `Q1`–`Q4` (2026-12-07); final Regime B ETA XML tag selection (**Opt B1** `36% @ T1/V009` vs. **Opt B2** `T1/V010`) deferred until live ETA e-invoicing integration. |
| **`FD-11`** | **Pilot Exhibit Gate** | Automated Slice 2D replay proves `0.00` variance on the locked Owner-approved illustrative two-certificate walkthrough + 5-vector historic immutability; genuine contract certificates still required for live pilot closure. | Supply two genuine consecutive signed pilot certificates from the same contract with supporting `Progress Measurement`s and Finance `Sales Invoice` / payment records to execute the live pilot replay worksheet below. |

### `FD-11` Pilot Exhibit Replay Tie-Out Worksheet

| Check | Requirement | Pilot Result (`0.00` Tolerance) | Sign-Off |
|---|---|---|---|
| 1 | `IPC-000` opening balances match prior signed certificate / zero opening | `[ ] Pass` | Commercial + Finance |
| 2 | `IPC-001.current_certified_cum_qty (K) == IPC-002.prior_certified_cum_qty (I)` per `BOQ Item` | `[ ] Pass` | QS + Commercial |
| 3 | Item `K / L / M / N / P` & Member-Header subtotals tie to signed schedule (`0.00` diff) | `[ ] Pass` | QS + Commercial |
| 4 | Financial Bridge (`Period Work + VAT - Withholdings - Advance - Retentions == Approved Net Payable`) ties to `Sales Invoice.grand_total` | `[ ] Pass` | Finance |
| 5 | `IPC Register & Contract Financial Status` shows `0` mismatches & historical `IPC-001`/`IPC-002` remain immutable after later PMs, `-1` corrections, repricing, and WBS moves | `[ ] Pass` | HoE + Owner |
