# Owner IPC End-to-End User Guide, Full UI Test Guide & Gap Analysis
# دليل المستخدم الشامل لدورة مستخلصات المالك واختبارات الواجهة وتحليل الفجوات

**Version:** 1.2 · **Date:** 2026-12-17 · **Baseline Repo HEAD:** `construction` `a81a4dd8` (`develop`, including merged PRs `#16`, `#17`, `#18`)<br>
**Supersedes / Consolidates:** [PHASE2_IPC_USER_GUIDE.md](PHASE2_IPC_USER_GUIDE.md) (`2026-12-07`) · [wbs_stages_user_guide.md](wbs_stages_user_guide.md) (`2026-12-07`)  
**Audience / الفئة المستهدفة:** Construction Owners, Project Managers, Site Engineers, QS Engineers, Contracts & Commercial Managers, Accountants, Accounts Managers, and System Administrators.

---

## Current Qualification Baseline (`2026-12-16`, `HEAD a81a4dd8`)

This guide unifies the complete **Company → Owner IPC** lifecycle implemented across four capability layers in `apps/construction`:

1. **Phase 1 + Phase 2 Slices `2A`–`2D` (WBS/EBS, Stages, Progress Measurement, IPC & Invoicing):**
   - `BOQ Header` → `BOQ Structure` → `BOQ Item` → `BOQ Item Stage` + `Execution Breakdown Node` (Strict Exclusivity `D-A1 Option 3`).
   - `Progress Measurement` (`Regular Period` / `Dated Adjustment / Correction` / `Opening Measurement`) with independent QS acceptance.
   - `IPC Calculation` (single `BOQ Header`) & `IPC Contract Certificate` (multi-header combined contract certificate), Commercial Reconciliation Workbench, Bilingual EN/AR Print (`Columns A–R` + Audit Appendix), Summary `Sales Invoice` (`DEC-01`/`DEC-03`/`DEC-04`), `IPC Adjustment` & Governed Supersession (`-R{n}`), and `IPC Register and Contract Financial Status`.
2. **Slices `3A`–`3C` (`826d92ab` — AR Settlement, Deductions Engine & Treasury):**
   - **Slice `3A`:** `Payment Entry` & settlement `Journal Entry` guards, native advance allocation, partial/final caps, FX conversion, and reconciliation reversal.
   - **Slice `3B`:** `Contract Commercial Profile` deduction modes (`Manual Verified Summary`, `Policy Assisted`, `Policy Enforced`), `Contract Deduction Rule` / `Opening` / `Cutover` (2-period `0.00` parity), thresholds/caps/events, and `IPC Negative Supply Carry`.
   - **Slice `3C`:** `Contract Held-Fund Pool`, `Contract Held-Fund Release` (Cash, Defect Offset, Retention-LG Substitution), `Bank Credit Facility`, `Contract Bank Guarantee`, `Contract LG Amendment`, and `Contract LG Reduction Request`.
3. **FD-21 (`13180182` — Physical Locations, Inheritance, 6 Entry Modes & 2dp Matrix):**
   - `Project Location`, `Location Plan Standard`, `Location Unit Exception`, `Location Measurement Policy` (`Location Based`, `Aggregate`, `Evidence Only`).
   - Strict 2dp `Decimal` (`ROUND_HALF_UP`), ordinary negative cumulative remeasurement (`≥ 0.00`) without attachment, all 6 explicit entry modes, unit-keyed `_opening_target_key` & `resolve_reference_line`, bilingual Site Matrix (`location_progress_matrix.js`), dual-reader cutoff reconciliation, conditional snapshot digest in `_compute_approved_snapshot_hash`, `Location Progress Report`, `Location Quantity Audit`, and `Legacy Cutover Dry Run`.
4. **PR #15 (`15bab759` — Three Owner Commercial/Finance Decisions):**
   - **Positive `Commercial Adjustment` (`ipc_engine.py:1069-1117`):** Positive `Commercial Adjustment` enters `expected_invoice_net_before_vat` (taxable invoice base); negative `Commercial Adjustment` remains a settlement deduction (`other_deductions_net`).
   - **`IPC-000` External Opening Tie (`ipc_calculation.py:300-348`, `ipc_service.py:1192-1202`):** Stores `opening_external_invoiced_total`, `opening_external_collected_total`, computed `opening_external_ar_balance`, mandatory `opening_external_reconciliation_ref` before `Opening Locked`, and `opening_external_reconciliation_evidence`, included in `approved_snapshot_sha256`.
   - **Settled Retention-LG Cover Retirement (`bank_guarantee_api.py:317-340`, `ipc_bank_guarantee_service.py`):** New `retire_settled_retention_cover` service/API retiring reserved retention cover against settled `Contract Held-Fund Release` records with employer completion ref, bank advice ref, evidence ref, and independent commercial approval.
5. **Desk UI Entry Points & Setup Actions (PRs `#16`, `#17`, `#18` — Closing `GAP-UI-01`, `GAP-UI-02`, `GAP-UI-03`):**
   - **PR `#16` (merge `a81a4dd8`, head `fe873c12` — `GAP-UI-01`):** Fail-closed feature-flag query (`get_ipc_feature_flags`) plus core Desk buttons/dialogs for `Activate Profile`, `Create Opening IPC-000`, `Create Contract Opening Certificate`, `Prepare IPC Calculation`, `Prepare Contract Certificate`, and `Refresh from Approved Measurements`.
   - **PR `#17` (merge `86fdb59d`, head `31d46cf2` — `GAP-UI-02`):** Commercial Reconciliation Workbench callouts in `ipc_workbench.js` for `IPC-000` external opening reconciliation (`opening_external_*`) and positive vs. negative `Commercial Adjustment` invoice-base treatment, plus **`Retire Settled LG Cover`** dialogs on `Contract Held-Fund Release` and `Contract Bank Guarantee`.
   - **PR `#18` (merge `1f18a933`, head `697fd27a` — `GAP-UI-03`):** Slice `3B`/`3C` setup & cutover Desk buttons/dialogs (`Clone Deduction Template`, `Record Deduction Cutover`, `Verify Deduction Cutover`, `Attempt Assisted Activation`, `Recover to Manual Mode`, `Create Held-Fund Pools`, `Create Held-Fund Release`) documented in [UI_WIRING_PLAN.md](release_test/UI_WIRING_PLAN.md) and [SUPPORT_ASSISTED_PROCEDURES.md](release_test/SUPPORT_ASSISTED_PROCEDURES.md).

> **Important Qualification Status:** Synthetic/offline test suites pass for each slice, while **live real-contract `FD-11` two-consecutive-certificate replay** and **end-to-end Desk UI execution (`UI-01`–`UI-26`)** covering staged + un-staged + FD-21 + Treasury remain required before declaring full UI readiness.

---

## §1 · Live Test IPC Company Baseline (`v16.localhost`, Observed `2026-12-16`)

The following baseline was observed directly on `v16.localhost` via read-only `erpnext-construction` MCP inspection:

### 1.1 Existing Test Company, Projects, Contracts & Certificates

| Entity | Live Record / Value | Status & Observations |
|---|---|---|
| **Company** | `ZZ-FD11-REH Contracting (SYNTHETIC)` (`abbr: ZZFH`, currency `EGP`) | Active synthetic E2E test company |
| **Project 1** | `PROJ-0063` — `ZZ-FD11-REH Delta Villas Phase 2 (SYNTHETIC)` | Customer: `ZZ-FD11-REH Employer Authority (SYNTHETIC)`; `percent_complete_method = "Task Completion"` *(recommend `"Manual"`)* |
| **BOQ Header 1A** | `BOQ-2026-11911` (`Locked`, `Government Direct`) | **10 items, 0 staged** (`CCP-BOQ-2026-11911` Active, `Manual Verified Summary`, 14% VAT, 20% VAT WHT); `IPC-000` (`4,140,000`), `IPC-001` (`1,991,200` / `ACC-SINV-2026-00001`), `IPC-002` (`1,447,160` / `ACC-SINV-2026-00005`), `IPC-003` (`562,035` / `ACC-SINV-2026-00006`) — all settled `0.00` AR (`ACC-PAY-2026-00001..00012`) |
| **BOQ Header 1B** | `BOQ-2026-11947` (`Locked`, `Government Direct`) | **2 items, 0 staged** (`CCP-BOQ-2026-11947` Active, `Manual Verified Summary`); `IPC-000` (`91,900`), `IPC-001` (`-94,000.00`, `Pending Reconciliation`) |
| **Project 2** | `PROJ-0064` — `ZZ-FD11-3B Deduction Pilot (SYNTHETIC)` | Customer: `ZZ-FD11-3B Employer Authority (SYNTHETIC)`; `percent_complete_method = "Task Completion"` *(recommend `"Manual"`)* |
| **BOQ Header 2A** | `BOQ-2026-11956` (`Locked`, `Government Direct`) | **1 item, 0 staged** (`CCP-BOQ-2026-11956` Active, `Policy Assisted`, 7 deduction rules, 2-period parity `Passed`); `IPC-000` (`296,000`), `IPC-001` (`100,580.00` / `ACC-SINV-2026-00007` `131,100.00`), `IPC-002` (`92,488.00` / `ACC-SINV-2026-00008` `129,960.00`) — settled `0.00` AR (`ACC-PAY-2026-00013..00016`) |
| **BOQ Headers 2B/2C** | `BOQ-2026-11972` (`Locked`), `BOQ-2026-11974` (`Draft`) | Deduction zero-presence & principal-binding fixtures (`CCP` in `Draft`) |
| **Test Users** | `zz-fd11-reh.{site,qs,commercial,finance}@example.test` (`enabled = 1`) | Ready for SoD role testing; `zz-fd11-3b.*@example.test` are currently disabled (`enabled = 0`) |

### 1.2 Immediate Live Pre-Flight Blockers Observed

1. **`Construction Settings` flags disabled on `v16.localhost`:**
   - `enable_progress_measurement_ledger = 0` *(blocks Progress Measurement acceptance & workflows)*
   - `enable_ipc_certification = 0` *(blocks IPC preparation & lifecycle)*
   - `enable_project_locations = 1` *(enabled)*
2. **Missing live test fixtures under `ZZ-FD11-REH Contracting (SYNTHETIC)`:**
   - **0 staged items** (`BOQ Item Stage`) on `BOQ-2026-11911`, `BOQ-2026-11947`, and `BOQ-2026-11956` (only `BOQ-2026-10396` Draft and `BOQ-2026-0006` Frozen under other projects have stages).
   - **0 FD-21 location records** (`Project Location`, `Location Plan Standard`, `Location Unit Exception`, `Location Measurement Policy`).
   - **0 multi-header `IPC Contract Certificate`** and **0 `IPC Adjustment`** records.
   - **0 Slice 3C Treasury records** (`Contract Held-Fund Pool`, `Contract Held-Fund Release`, `Bank Credit Facility`, `Contract Bank Guarantee`).

---

## §2 · End-to-End Architecture, Roles & Governance Controls

### 2.1 Complete End-to-End Lifecycle (`L1/L2 → L3 → L4 → Treasury`)

```mermaid
flowchart TD
    S0["1. Setup: Construction Settings + Locked BOQ + EBS Mapping + Commercial Profile + Policies"] --> LOC["2. Optional FD-21: Project Locations + Plan Standard / Exceptions + Measurement Policy"]
    LOC --> O["3. Opening Baseline IPC-000 (+ Optional External Invoiced/Collected Tie) -> Verify Finance -> Opening Locked"]
    O --> L2["4. L2 Progress Measurement (Staged, Un-Staged, or Location Matrix) -> Submit -> Independent QS Accept"]
    L2 --> L3A["5. L3 Prepare & Submit: IPC Calculation (Single BOQ) or IPC Contract Certificate (Multi-Header)"]
    L3A --> L3B["6. Workbench: Verify Finance -> Owner Signed PDF + Overrides (+ Positive Adj / Deductions Engine)"]
    L3B --> NEG{"Approved Net Payable < 0?"}
    NEG -- "Yes (DEC-09)" --> STAMP["7a. Pending Reconciliation: 3 Distinct Stamps (QS + Commercial + Finance)"]
    STAMP --> L3C["7b. Commercial Approved (Frozen Snapshot SHA-256 + Location Digest)"]
    NEG -- "No" --> L3C
    L3C --> PRINT["8. Bilingual EN/AR Print Package (Cols A-R) + Audit Appendix"]
    L3C --> INV["9. L4 Finance Sales Invoice (Is IPC Invoice -> Link Approved IPC -> Green Reconciled -> Submit)"]
    INV --> PAY["10. Payment Entry (Receipts, Advance Allocation, Partial/Final Settlement -> 0.00 AR)"]
    L3C --> ADJ["Optional: IPC Adjustment or Governed Supersession (-R{n})"]
    L3C --> TR["11. Treasury: Held-Fund Pool & Release + Bank Guarantee + Settled LG Cover Retirement"]
    PAY --> REG["12. IPC Register, Location Progress Report & Location Quantity Audit"]
    TR --> REG
```

### 2.2 Non-Bypass Segregation of Duties (`SoD`) & Scope Rules

All SoD rules execute server-side and **cannot be bypassed even by `Administrator`**:

| Workflow Step | Required Explicit Role | Hard Conflict / SoD Prohibition |
|---|---|---|
| `Contract Commercial Profile` Activation | `Contracts Manager`, `Accounts Manager`, or `Construction Owner` | Activator ≠ profile drafter (`drafted_by`) |
| `Progress Measurement` QS Acceptance / Rejection | `QS Engineer` (with full `BOQ Header` read scope) | QS acceptor ≠ sheet `submitted_by` (even if submitted on recorder's behalf) |
| `IPC-000` Opening Lock | Finance: `Accountant`/`Accounts Manager` · Lock: `Contracts Manager`/`Construction Owner` | Commercial locker ≠ Finance verifier; for non-zero opening, locker ≠ preparer |
| Certificate Commercial Approval | `Contracts Manager` or `Construction Owner` | Approver ≠ preparer, submitter, or consultant-evidence recorder; Finance hash must be valid |
| Negative-Net 3-Party Stamps (`DEC-09`) | `QS Engineer` + `Contracts Manager`/`Construction Owner` + `Accountant`/`Accounts Manager` | Three **distinct** users required |
| `IPC Adjustment` | Finance: `Accountant`/`Accounts Manager` · Approve: `Contracts Manager`/`Construction Owner` | Preparer ≠ Finance Verifier ≠ Commercial Approver |
| `Sales Invoice` Cancellation | `Accountant` or `Accounts Manager` | Mandatory `ipc_cancellation_reason` |
| `Held-Fund Release` & `LG` Reduction/Retirement | Finance verify vs Commercial approve/endorse | Independent Finance & Commercial actors |

**Scope isolation (`User Scope Context` + `Project Location`):**
- **Site Engineers** may be restricted to assigned `Project Location`s (`SA-001..SA-020` vs `SA-021..SA-072`); Desk, Link searches, APIs, reports, and exports never leak hidden villas (`F1-R02`).
- **QS Engineers, Commercial, and Finance** acting on IPC certificates or accepting measurements require **full `BOQ Header` read scope** so whole-item exposure (`exceeds_approved_scope`) and cutoff reconciliation cannot miss hidden villas (`FD21-REV-03`).

---

## §3 · Step-by-Step User Guide — All IPC Cases (Staged, Un-Staged, Locations & Full Payment Cycle)

### Stage 1 — Contract Setup & Prerequisites

1. **System Flags (`Construction Settings`):** Enable `enable_stage_plan_revisions`, `enable_progress_measurement_ledger`, `enable_ipc_certification`, and (when using repeated units/villas) `enable_project_locations`. Keep `enable_scope_context = 1` for scoped testing.
2. **Project Settings:** Confirm `Project.customer` and `Project.company` are populated, and keep `Project.percent_complete_method = "Manual"` on construction projects (`Q04` / `FD21-REV-07`) so completing a Task never prematurely marks the Project 100% `Completed`.
3. **Locked BOQ Headers:** Lock each `BOQ Header` (`status = "Locked"`). For multi-header combined billing (`IPC Contract Certificate`), confirm all member `BOQ Header`s share the same `Project`, `Company`, and `Contract Reference`.
4. **Policies & Profiles:**
   - Create and link `Contract Quantity Tolerance Policy`, `Advance Recovery Policy`, and separate Initial & Final `Retention Policy` records.
   - Create `IPC Financial Account Profile` + `IPC Financial Account Mapping` (receivable, revenue, VAT, advance, initial/final retention, WHT, social insurance, penalty, commercial adjustment accounts).
   - Create `Contract Commercial Profile` (VAT Regime `Law 157/2025 General (14%)` or `Law 157/2025 Existing (36% x 14%)` = `5.04%`, VAT Withholding `None` / `Full Employer Withholding (100%)` / `Government Direct Remittance (20% of VAT)`, `deduction_mode = none | weighted`, `deduction_calculation_mode = Manual Verified Summary | Policy Assisted | Policy Enforced`, `negative_ipc_invoicing_enabled = 0`).
   - *Desk UI Status (`GAP-UI-01` / `GAP-UI-03` — **Closed** in PRs `#16` & `#18`):* Activating `Contract Commercial Profile` (`Activate Profile`) and running Slice 3B cutover actions (`Clone Deduction Template`, `Record Deduction Cutover`, `Verify Deduction Cutover`, `Attempt Assisted Activation`, `Recover to Manual Mode`) are implemented directly in Desk via `contract_commercial_profile.js` and `contract_deduction_cutover.js` (subject to `enable_ipc_certification = 1`, server role, and SoD checks; see [UI_WIRING_PLAN.md](release_test/UI_WIRING_PLAN.md) and [SUPPORT_ASSISTED_PROCEDURES.md](release_test/SUPPORT_ASSISTED_PROCEDURES.md)).

---

### Stage 2 — Working with Items WITH Stages vs Items WITHOUT Stages (Direct Items)

Every BOQ Item follows **Strict Exclusivity (`D-A1 Option 3`)** and preserves separate handling from BOQ setup through IPC snapshotting:

| Dimension | Items **WITH Stages** (Staged Items) | Items **WITHOUT Stages** (Direct / Un-Staged Items) |
|---|---|---|
| **BOQ Structure & Stages** | `BOQ Item` has 1+ `BOQ Item Stage` rows (`planned_qty` sum = `BOQ Item` effective qty). | `BOQ Item` has **0** `BOQ Item Stage` rows. |
| **Execution Breakdown (EBS)** | `execution_node` lives **only on each `BOQ Item Stage`**. Adding the 1st stage inherits an eligible `BOQ Item.planned_execution_node` and clears the item-level link (`execution_mapping.py`). | `planned_execution_node` lives directly on `BOQ Item`. Setting it while stages exist is blocked. |
| **Scope & Plan Revisions** | `Stage Plan Revision` redistributes or updates stage `planned_qty` (reconciled to `BOQ Item` total). | `BOQ Quantity Revision` updates `BOQ Item.current_revised_qty` directly. |
| **FD-21 Location Plan & Policy** | `Location Plan Standard` and `Location Measurement Policy` specify `boq_item_stage`. **Direct (blank-stage) payable claims on staged items are rejected (`T08`).** | `Location Plan Standard` and `Location Measurement Policy` leave `boq_item_stage` blank (`DIRECT`). |
| **Valid Percentage Entry Modes (`Q01`)** | `Percent of Stage Planned` (`Aggregate` only) or `Percent of Unit Stage Plan` (`Location Based` only). | `Percent of Item Planned` (`Aggregate` only) or `Percent of Unit Item Plan` (`Location Based` only). |
| **Desk Entry Workflow (`Progress Measurement`)** | Use **`Select Execution Location` → `Load Stages for Location`** (or **`Open Site Matrix`** / **`Add Raw Measurement Entry`** with Stage selected). | Use **`Add Raw Measurement Entry`** (leave Stage blank) or **`Open Site Matrix`** / grid row with Stage blank. |
| **`IPC Measurement Snapshot`** | `node_type = "Stage"`, `boq_item_stage` populated. | `node_type = "BOQ Item"`, `boq_item_stage` blank. |

---

### Stage 3 — Physical Locations (FD-21 Repeated Units — Villas / Buildings)

Use FD-21 whenever a contract repeats the same BOQ model across multiple physical units (e.g., `SA = 72`, `TA = 9`, `TB = 10` villas):

1. **Create / Import Roster (`Project Location` List View):**
   - Click **`Generate Roster`** (`project_location_list.js`) to preview and commit prefix + sequence codes (e.g., `SA-001`..`SA-072`), or **`Import Roster`** for CSV/JSON import. Previews carry a concurrency fingerprint; repeat runs are idempotent (`+0`).
   - Edit labels anytime via **`Correct Identity`** (`title_en`, `title_ar`, `actual_villa_no`, `plot_no`, `zone`); immutable ID (`PLOC-.#####`) and prior frozen IPC print labels never drift.
   - `project` is immutable from creation; moving a unit with accepted work across `BOQ Header`s is prohibited — use **`Deactivate Unit`** and create a new unit instead.
   - *Multiplier Separation:* Keep `BOQ Header.physical_unit_roster_enabled` & `expected_physical_unit_count` (`72`) strictly separate from `Contract Commercial Profile.unit_count` (`1` for aggregate-priced contracts).
2. **Model Standards & Unit Exceptions:**
   - Create **`Location Plan Standard`** (per item or stage, specifying `standard_qty_per_unit`, `is_explicit_zero`, and `All Active Units` or `Explicit Roster`) → **`Approve Plan`** (or **`Revise Plan`**).
   - For unit-specific changes, create **`Location Unit Exception`** (`Zero-Net Redistribution` or `Contractual Scope Change`) → **`Approve Exception`** → **`Apply Exception`**. Scope changes atomically update `Location Unit Exception` + `Stage Plan Revision` + `BOQ Quantity Revision`, and block cuts below `max(accepted_qty, certified_qty)`.
3. **Measurement Policy (`Location Measurement Policy`):**
   - Set per `(boq_header, boq_item, boq_item_stage or DIRECT)`: `Location Based` (villa matrix), `Aggregate` (common scope like roads), or `Evidence Only` (`0.00` payable contribution) → **`Approve Policy`** (or **`Withdraw Policy`**).
   - *Operational States (`F1-R04`):* `Enabled` (flag on, active policy), `Disabled` (legacy aggregate without location history), or `Suspended` (flag turned off after location history exists — blocks new location writes while keeping historical balances/reports readable).

---

### Stage 4 — Opening Baseline (`IPC-000`) & Mid-Contract External Tie (PR #15)

1. **Create `IPC-000`:** Create an opening `IPC Calculation` (`is_opening_baseline = 1`, `sequence_no = 0`) via `create_opening_baseline_ipc` or `IPC Contract Certificate` via `create_contract_opening_certificate`.
2. **Zero vs. Mid-Contract Opening:**
   - **New contract:** Leave prior certified quantities and financial balances at `0.00`.
   - **Mid-contract cutover:** Populate prior cumulative certified quantities per `BOQ Item`, prior financial summary balances (`Gross Certified Work`, `Advance Recovery`, `Initial Retention`, `Final Retention`, `Approved Net Payable`), and (per **PR #15**) the legacy external AR reconciliation fields on `IPC Calculation`:
     - `opening_external_invoiced_total` (e.g., `5,400,000.00`)
     - `opening_external_collected_total` (e.g., `5,000,000.00`)
     - `opening_external_ar_balance` *(auto-computed `invoiced - collected`, e.g., `400,000.00`)*
     - `opening_external_reconciliation_ref` *(mandatory before locking when external totals > 0)* & `opening_external_reconciliation_evidence`
3. **Verify & Lock:**
   - Finance user (`Accountant` / `Accounts Manager`) opens **`Workflow` → `Verify Finance`**.
   - Different Commercial user (`Contracts Manager` / `Construction Owner`) opens **`Workflow` → `Opening Locked`**.
   - Status freezes at **`Opening Locked` (`رصيد افتتاحي مقفل`)** with `Invoicing Status = "Not Applicable (Opening)"` — `IPC-000` can **never** be linked to a `Sales Invoice`.

---

### Stage 5 — L2 Progress Measurement & Independent QS Acceptance

1. **Create `Progress Measurement` (`Regular Period`):** Select `Project`, Locked `BOQ Header`, `Measurement Date` (`<= Period Cutoff Date`), and `Period Cutoff Date`.
2. **Enter Quantities (Three Desk Paths):**
   - **Staged Aggregate:** Click **`Select Execution Location`** → **`Load Stages for Location`**.
   - **Precise Raw Entry (Staged or Un-Staged, Aggregate or Location):** Click **`Add Raw Measurement Entry`** (`progress_measurement.js:344`) to input exact raw decimal text (`entered_value_raw`) up to 2 decimal places (`40.005` is rejected; blank vs explicit `0.00` distinguished), `percent_retention` (`تعلية %`), and `retention_note_ref`.
   - **Repeated Units / Villas Matrix:** Click **`Open Site Matrix`** (`location_progress_matrix.js`). Use the **separate** `Execution breakdown` (EBS) and `Villa / unit` (`Project Location`) selectors, inspect `Visible subtotal` (explicitly labeled as visible rows only), and verify cell details (prior accepted, entered, delta, effective plan, exception badge, QS note).
3. **Six Supported Entry Modes (`Q01`):**
   - `Cumulative`: Allowed in `Location Based` or `Aggregate` (Staged or Direct). **Ordinary negative remeasurement (`resulting_cumulative_qty >= 0.00`) is allowed without attachment** (e.g., `20.00 → 18.00 = -2.00`).
   - `Incremental`: Positive delta on Regular sheets; negative deltas require `Dated Adjustment / Correction`.
   - `Percent of Item Planned` (`Aggregate` + Direct Item only) · `Percent of Stage Planned` (`Aggregate` + Staged only) · `Percent of Unit Item Plan` (`Location Based` + Direct Item only) · `Percent of Unit Stage Plan` (`Location Based` + Staged only). All 4 compute `ROUND_HALF_UP` 2dp against `basis_qty_snapshot` and reject stale plans at QS acceptance.
4. **Submit & Independent QS Accept:**
   - Site Engineer saves and clicks **`Submit for QS Review`**.
   - A **different** `QS Engineer` (holding full `BOQ Header` read scope) inspects evidence/`percent_retention` and clicks **`Accept Measurement`** (or **`Reject Measurement`** with reason). Only `Accepted` lines update `BOQ Item Stage` / `BOQ Item` rollups and enter IPC cutoffs.

---

### Stage 6 — Monthly Certification (`L3`) & Commercial Reconciliation Workbench

1. **Prepare Certificate (`Draft`):**
   - Standalone single header: `prepare_ipc_calculation` (`IPC Calculation`).
   - Multi-header contract certificate (`FD-17`): `prepare_contract_certificate` (`IPC Contract Certificate`) aggregating member headers (`SA` + `TA` + `TB`) once so contractual deductions apply once at contract level.
   - **Cutoff & FD-20 Gates:** Both `ipc_handoff.py` and `get_accepted_progress_as_of` reconcile at `23:59:59.999999` on `Cutoff Date`. Any location-ledger-to-item mismatch (`113.01` vs `113.00`) hard-blocks prepare and submit (`T12`). `progress_retention_pct` (`M`) uses unrounded FD-20 quantity weighting (`Σ(qty × note%) / Σ(qty)`).
2. **Submit & Finance Verify (`Submitted for Certification`):**
   - Click **`Workflow` → `Submitted for Certification`** (or **`Returned`** with reason if rework is required).
   - Finance (`Accountant` / `Accounts Manager`) clicks **`Workflow` → `Verify Finance`** to stamp `finance_verification_hash`.
3. **Record Consultant Signed PDF & Reconcile Overrides:**
   - Click **`Workflow` → `Owner Signed IPC Document`**, attach the signed PDF (`%PDF-`, SHA-256 recorded), enter `Owner IPC Reference` and `Consultant Certified Date`.
   - In the **Commercial Reconciliation Workbench**:
     - Inspect the **11 KPI Cards**, **4 Toggle Filters** (`Variance`, `Uncertified WIP > 0`, `VO Attention Required`, `Negative / D12 Lines`), **`Evidence`** drill-down, and **`Rate Bands`**.
     - Click **`Override`** on any editable item to enter `Certified Cum Qty`, `Committee Cap Qty`, `Owner Certified Value`, `Override Reason Code`, `Override Reason`, and `D12 Negative Classification`.
     - **Important:** Any edit changing effective quantities/values after Finance verification **invalidates `finance_verification_hash`** — Finance must click **`Workflow` → `Verify Finance`** again before Commercial Approval.
4. **Special L3 Commercial & Deduction Cases:**
   - **Uncertified WIP vs Excess Certification (`E05`):** Owner certifying `100.00` against `113.00` measured leaves `13.00` visible as `Uncertified WIP`; certifying `120.00` requires Reason Code + Narrative + Evidence + independent Commercial Approval. Next IPC always opens from prior **approved** balances.
   - **Positive vs Negative `Commercial Adjustment` (PR #15):**
     - **Positive `Commercial Adjustment` (`> 0`):** Enters `expected_invoice_net_before_vat` (taxable `Sales Invoice` base) so `VAT`/`WHT`, `Grand Total`, and settlement caps remain 100% closable.
     - **Negative `Commercial Adjustment` (`< 0`):** Remains a settlement deduction inside `other_deductions_net`.
   - **Slice 3B Deductions (`Manual Verified Summary` vs `Policy Assisted` vs `Policy Enforced`):** Evaluates cumulative-to-date rules (advance recovery cap, initial/final retention, social insurance, 1% WHT, stockpiled materials `تشوينات`, price differences `فروق أسعار`), blank vs explicit-zero caps, thresholds, one-time events, and wholly negative supply routing (`IPC Negative Supply Carry`).
   - **Negative Net Payable (`DEC-09` / `FD-06`):** When `Approved Net Payable < 0` and `negative_ipc_invoicing_enabled = 0`, status transitions to **`Pending Reconciliation` (`بانتظار المطابقة`)**. Three distinct users click **`Record QS Stamp`**, **`Record Commercial Stamp`**, and **`Record Finance Stamp`** in the D12 panel before Commercial Approval (`Carry Into Next IPC`).
5. **Final Commercial Approval & Freeze (`Commercial Approved`):**
   - Independent `Contracts Manager` or `Construction Owner` clicks **`Workflow` → `Commercial Approved`**.
   - Certificate locks permanently, stamps `approved_snapshot_sha256` (including conditional FD-21 `location_measurement_snapshots` digest when present), and sets `Invoicing Status = "Pending Invoice"` (or `"Zero-Net Closed"` when both expected invoice gross and cash due are `0.00`).
6. **Post-Approval `IPC Adjustment` & Governed Supersession (`-R{n}`):**
   - Click **`Create IPC Adjustment`** on a `Commercial Approved` non-opening top-level certificate (`Carry Into Next IPC`, `Issue Supplementary/Credit Invoice`, or `Full Certificate Supersession` when no active invoice exists). Attach Private PDF + Reason → **`Verify Finance`** (by Finance) → **`Approve Adjustment`** (by independent Commercial) or **`Reject Adjustment`**.

---

### Stage 7 — Bilingual EN/AR Print Package & Audit Appendix

- Click **`Print Bilingual Certificate`** (`Construction Bilingual IPC Calculation` or `Construction Bilingual IPC Contract Certificate`):
  - Renders Cover Sheet + 5 KPI Boxes, Financial Summary Bridge + Amount in Words (EN/AR), Multi-Party Signatures, Columns **`A–R`** Schedule, and Measurement Evidence Index.
- For internal reconciliation, append **`&include_audit_appendix=1`** to `/printview?...` to attach System vs Owner vs Approved comparisons, SHA-256 digests (`Evidence`, `Approved Snapshot`, `Owner Signed PDF`), Engine B/C `Uncapped B` / `Capped B` / `Cap Artifact` / `Rate Mix`, and `Sales Invoice Link Audit`.

---

### Stage 8 — Finance Summary `Sales Invoice` & Full AR Settlement (`L4`, Slice 3A)

1. **Create Summary `Sales Invoice` (`Accountant` / `Accounts Manager`):**
   - Open **Accounting → Sales Invoice → New**. Set `Company`, `Project`, `Customer`, `Currency` matching the approved certificate.
   - Check **`Is IPC Invoice`** (`Disable Rounded Total = 1` auto-enforces `DEC-03`).
   - Click **`Link Approved IPC`** → **`Link Certificate`**.
   - Add **one summary income row** in `Items` (never add BOQ/stage/location breakdown lines — `DEC-04` clears them automatically) matching `Expected Invoice Net Before VAT` (including any `Stockpiled Materials`, `Price Differences`, and positive `Commercial Adjustment`), and select the matching `Taxes and Charges` template for `VAT Added`.
   - Verify the top **Live Tie-Out Banner** turns **Green (`Reconciled — IPC ... ties to Sales Invoice`)**; a **Red Banner** blocks submission on any field mismatch.
   - **Save Draft** (`Draft Invoice Linked`, `0.00` AR in Register) → **Submit** (`Invoiced`, `1:1` lock enforced).
   - **Cancel & Re-Issue:** Enter mandatory **`IPC Cancellation Reason`** before clicking **Cancel** → certificate transitions to `Invoice Cancelled — Re-issue Required` for clean replacement.
   - **`FD-12` Zero-Cash Invoice:** If `Expected Invoice Gross Due > 0` while `Approved Cash Due = 0.00`, still issue and settle the `Sales Invoice` against non-cash components.
2. **Record Owner Receipts & Settlement Entries (`Payment Entry` / `Journal Entry`):**
   - **Posting Date Gate:** Must be `>=` final Commercial Approval date (prior-day `Payment Entry` is rejected).
   - **Advance Allocation:** Link existing native Advance `Payment Entry` (retaining original advance receipt date; plain cash receipts cannot masquerade as advances).
   - **Partial & Final Receipts:** Record partial cash receipts (`Payment Entry` referencing the `Sales Invoice`), non-cash settlement allocations (Retention, 1% WHT, 20% Direct VAT, Social Insurance, Penalties) via governed `Journal Entry` / deductions, and final cash clearing (`outstanding_amount = 0.00`). Over-allocation beyond component caps or invoice grand total is blocked.
   - **FX & Reversal:** Multi-currency certificates validate receivable vs invoice/company currency conversion; cancelling/unreconciling a voucher cleanly restores open AR and evidence.

---

### Stage 9 — Treasury: Held-Fund Pools, Releases & Bank Guarantees (Slice 3C + PR #15)

1. **`Contract Held-Fund Pool` & `Contract Held-Fund Release`:**
   - Pools reconcile booked retention held against GL (`Reconcile to GL`, `Finance Verify Opening`, `Pool Ledger`).
   - Create `Contract Held-Fund Release` (Cash Release, Defect Offset `EGP 0` bank, or Retention-LG Substitution) → **`Finance Verify`** → **`Commercial Approve & Reserve`** → **`Post Settlement`** (`Open Settlement Voucher`, or **`Cancel Approval`**).
2. **`Bank Credit Facility` & `Contract Bank Guarantee`:**
   - Track facility exposure (`Refresh Exposure`) and guarantee lifecycle: **`Finance Verify & Classify Margin`** → **`Record Issuance`** → **`Renew / Extend`**, **`Bank-Endorsed Reduction`**, **`Confirmed Margin Refund`**, **`Full Return`**, **`Employer Call`**, **`Expiry Reminder (No Release)`**, and **`Exposure Disclosure`**.
   - Use `Contract LG Reduction Request` for planned reductions awaiting Finance endorsement.
3. **Settled Retention-LG Cover Retirement (PR #15):**
   - Once a retention-LG-covered `Contract Held-Fund Release` is settled, retire its reserved LG cover via `construction.api.bank_guarantee_api.retire_settled_retention_cover` supplying `guarantee_name`, `release_names`, `employer_completion_reference`, `bank_advice_reference`, `evidence_reference`, `retirement_date`, and independent `commercial_approver`.
   - *Desk UI Status (`GAP-UI-02` — **Closed** in PR `#17`):* **`Retire Settled LG Cover`** Desk dialogs are implemented on `Contract Held-Fund Release` (`contract_held_fund_release.js`) and `Contract Bank Guarantee` (`contract_bank_guarantee.js`) calling `retire_settled_retention_cover` with server-enforced feature-flag, role, and SoD checks (see [UI_WIRING_PLAN.md](release_test/UI_WIRING_PLAN.md)).

---

### Stage 10 — Reports & Location Audit Tools

1. **`IPC Register and Contract Financial Status`:** 10 filters (default `Certificate Scope = Top-Level Certificates` to avoid double-counting Contract Certificate members), 7 KPI cards (`Total Invoiced Gross` counts submitted `Sales Invoice`s only; Draft = `0.00`), 44 columns including common-currency AR and color-coded `AR Reconciliation Status`.
2. **FD-21 Location Reports (`Project Location` List View):**
   - **`Location Progress Report`** (`location_progress_report.js`): Bilingual progress & variance matrix across units.
   - **`Location Quantity Audit`**: Scoped `boq_rollup_audit` quantity/location discrepancy check for QS/Finance.
   - **`Legacy Location Cutover Dry Run`**: Read-only `location_ref` inventory, signed split check, 3dp precision audit, and two-period parallel parity check (`Q06`).

---

## §4 · Full End-to-End User UI Test Guide (`UI-01` through `UI-26`)

### Pre-Flight Setup Before Running UI Tests on `v16.localhost`

0. **Check the deployed build and record initial settings.** Confirm the Desk actions from PRs #16–18 are installed. With certification and the ledger disabled, verify that preparation is refused and no record is created. Preserve the starting flags and scope for restoration after the run.
1. **Enable Settings (`Administrator`):** In **Construction Settings**, check **`Enable Progress Measurement Ledger`** (`1`), **`Enable IPC Certification`** (`1`), **`Enable Project Locations`** (`1`), and **`Enable Stage Plan Revisions`** (`1`), then Save.
2. **Prepare Clean Unified E2E Test Dataset (under `ZZ-FD11-REH Contracting (SYNTHETIC)`):**
   - Create a dedicated Project (e.g. `ZZ-E2E-IPC-UNIFIED`, `percent_complete_method = "Manual"`) or add a new Locked `BOQ Header` pair (`BOQ-E2E-SA` + `BOQ-E2E-TA`, same `Contract Reference`) containing:
     - **Item 1 (Staged, Aggregate):** e.g., Concrete `140.00 m³` split into 2 `BOQ Item Stage`s (`Foundations 60.00`, `Slab 80.00`).
     - **Item 2 (Un-Staged / Direct, Aggregate):** e.g., Site Road `100.00 m` with **0 stages**.
     - **Item 3 (Staged + FD-21 Repeated Villas):** e.g., Villa Concrete `140.00 m³ × 5 villas = 700.00 m³` (`SA-001..SA-005`) across 2 shared stages.
     - **Item 4 (Un-Staged + FD-21 Repeated Villas):** e.g., Boundary Fence `20.00 m × 5 villas = 100.00 m` with **0 stages**.
   - Assign separate scoped accounts for Project Manager, Site A (SA-001 and SA-002 only), Site B (all five units for UI-11), QS, Commercial preparer, Commercial approver and Finance. Record the acting user per step. Keep the preparer, verifier and approver independent.
   - Use separate fixtures for standalone and combined SA/TA certificates. Reserve an unbilled certificate for supersession and a separate positive invoice for cancellation and reissue. Preserve historical rehearsal documents as read-only comparisons.

### Execution order and evidence

- Run the scope check in UI-05 immediately. Repeat the move and deactivation checks on a referenced unit after UI-11. Defer the UI-06 reduction below accepted quantity until then.
- Before UI-11, have Site B enter and QS accept 20.00 on the same SA-003 target. Enter 18.00 as the next cumulative reading and check the −2.00 delta. Use a separate target for Evidence Only in UI-07.
- After the last adjustment in UI-16, repeat Finance verification before the independent approval in UI-17. Use separate positive and negative trials with the same starting values.
- Complete the carry-forward portion of UI-21 before preparing IPC-002 in UI-18. Verify it appears once. Run the supersession case separately. Use a new negative-net test certificate for UI-19 and compare it with the existing historical example.
- For each row, record build, locale, theme, role, document IDs, expected and observed values, and evidence. Mark a row passed only after all required variants run. Retain separate results for automated checks and Desk acceptance.

### Executable UI Test Matrix (`UI-01` – `UI-26`)

| ID | Scope / Case | Actor & Desk Screen | Exact UI Steps / Buttons | Expected UI & Data Result | Status |
|---|---|---|---|---|---|
| **UI-01** | Settings & Scope Pre-Flight | `Administrator` → `Construction Settings`, `Project` | Verify flags `= 1`; set `Project.percent_complete_method = "Manual"`; verify top-bar Working Context selector | Flags saved cleanly; no console errors | `[ ]` |
| **UI-02** | Staged BOQ Item + EBS (`D-A1 Option 3`) | `Project Manager` → `BOQ Header` / `BOQ Item` / `Execution Breakdown` | Create Item 1 with `planned_execution_node`, then add 2 `BOQ Item Stage`s; assign `execution_node` on stages | 1st stage inherits & clears Item default; editing Item link while stages exist is blocked | `[ ]` |
| **UI-03** | Un-Staged (Direct) BOQ Item + EBS | `Project Manager` → `BOQ Item` | Create Item 2 (0 stages) and assign `planned_execution_node` | Link saved on Item; Lock `BOQ Header` succeeds | `[ ]` |
| **UI-04** | FD-21 Location Roster & Rename | `Project Manager` → `Project Location List` | **`Generate Roster`** (`SA-001..005`, preview → confirm); repeat identical run; open `SA-003` → **`Correct Identity`** (edit EN/AR title & villa no) | 5 units created; 2nd run adds `0`; immutable `PLOC` ID preserved; duplicate/cross-project code rejected | `[ ]` |
| **UI-05** | Villa Scope Isolation & Move Block | `Site Engineer A` (`SA-001..002` only) & `PM` | Open `Project Location List` as Site A; attempt API/URL open of `SA-003`; as PM attempt changing `boq_header` on referenced unit | Site A sees only 2 units; `SA-003` denied; cross-header move blocked after work; **`Deactivate Unit`** preserves history | `[ ]` |
| **UI-06** | Shared Plan Standard & Unit Exceptions | `Commercial` → `Location Plan Standard`, `Location Unit Exception` | Create & **`Approve Plan`** on Item 3 stages; create `Zero-Net Redistribution` (`+10` / `-10`) & `Contractual Scope Change` (`+15`) → **`Approve Exception`** → **`Apply Exception`** | Zero-net leaves aggregate unchanged; scope change updates `Stage Plan Revision` + `BOQ Quantity Revision` atomically; cut below accepted qty blocks | `[ ]` |
| **UI-07** | Measurement Policies (`Location` / `Aggregate` / `Evidence Only`) | `QS` → `Commercial` → `Location Measurement Policy` | Create policies for Items 1–4 + an `Evidence Only` policy → **`Approve Policy`** | At most 1 active policy per target; `Evidence Only` contributes `0.00` later | `[ ]` |
| **UI-08** | `IPC-000` Opening + PR #15 External Tie | `Finance` & `Commercial` → `IPC Calculation` (`IPC-000`) | Open `IPC-000`; test mid-contract fields `opening_external_invoiced_total`, `collected`, `ref` (`AR` auto-computes); **`Workflow → Verify Finance`** → **`Opening Locked`**; try linking in `Sales Invoice` | Status becomes `Opening Locked`; `Invoicing Status = Not Applicable (Opening)`; missing ref before lock blocked; cannot link to `Sales Invoice` | `[ ]` |
| **UI-09** | L2 Measurement — Staged Aggregate | `Site` → `QS` → `Progress Measurement` | Click **`Select Execution Location`** → **`Load Stages for Location`** on Item 1 (`Percent of Stage Planned` + `Incremental`); **`Submit for QS Review`** → switch to QS → **`Accept Measurement`** | Stage `measured_executed_qty` & `percent_complete` update; direct claim on staged item blocked | `[ ]` |
| **UI-10** | L2 Measurement — Un-Staged Direct & 2dp | `Site` → `QS` → `Progress Measurement` | Click **`Add Raw Measurement Entry`** on Item 2 (Stage blank): try `40.005` (expect reject), then `Percent of Item Planned = 50` + `percent_retention = 10`; submit & QS accept | `40.005` rejected; `50.00 m` accepted at 2dp; `BOQ Item.quantity_executed` updates | `[ ]` |
| **UI-11** | L2 Measurement — Repeated Villas Matrix (`E03`/`E04`) | `Site` → `QS` → `Progress Measurement` | Click **`Open Site Matrix`** on Item 3/4: verify separate `Execution breakdown` & `Villa / unit` selectors; enter `SA-001: 40`, `SA-002: 55`, `SA-003: 18` (`-2.00` from `20.00`), leave `SA-004` blank, enter explicit `0.00` on `SA-005`; test `Percent of Unit Stage Plan`; submit & accept | `Visible subtotal` updates accurately; `-2.00` accepted without attachment; blank unchanged vs `0.00` distinguished; duplicate unit row rejected | `[ ]` |
| **UI-12** | L2 Formal Reversal (`-1`) & SoD Block | `Site` → `QS` → `Progress Measurement` | Try accepting own submitted sheet (expect SoD error); create `Dated Adjustment / Correction` linking prior `SA-001` line (`-10.00`); try exceeding referenced qty or mismatched location | Self-accept blocked; matching-location reversal accepted; excess reversal or wrong villa blocked | `[ ]` |
| **UI-13** | L3 Prepare `IPC-001`, Cutoff Tie & FD-20 `تعلية` | `QS` / `Commercial` → `IPC Calculation` | Prepare `IPC-001` covering Items 1–4; open Workbench **`Evidence`** & **`Rate Bands`**; check `progress_retention_pct` (`M`) on weighted notes | Staged (`Stage` rows), Direct (`BOQ Item` rows), and Location rows appear; FD-20 exact unrounded weighting matches; any mismatch (`113.01` vs `113.00`) blocks | `[ ]` |
| **UI-14** | L3 Workbench Lifecycle & Owner PDF | `Commercial` & `Finance` → `IPC Calculation` | **`Workflow → Submitted for Certification`** → Finance **`Workflow → Verify Finance`** → **`Workflow → Owner Signed IPC Document`** (attach `%PDF-`, Ref, Date) → **`Preview Owner Signed PDF`** | PDF modal shows Ref, SHA-256, and embedded viewer | `[ ]` |
| **UI-15** | L3 Owner Qty & Value Overrides + Re-Verify | `Commercial` & `Finance` → `IPC Calculation` | Click **`Override`** on Item 1 (reduce qty → check `Uncertified WIP > 0`; increase > tolerance → check `VO Attention Required`); try **`Commercial Approved`** immediately (expect blocked for stale Finance hash) → Finance **`Verify Finance`** again | Override requires Reason Code + Reason (+ evidence on qty); approval blocked until Finance re-verifies | `[ ]` |
| **UI-16** | L3 Positive vs Negative `Commercial Adjustment` (PR #15) | `Commercial` / `Finance` → `IPC Calculation` | Add `+10,000.00` `Commercial Adjustment` in bridge; verify `Expected Invoice Net Before VAT` increases by `+10,000.00` (and test `-10,000.00` stays in settlement deductions) | Positive adj included in taxable invoice base (`Grand Total` includes VAT on it); settlement closable to `0.00` | `[ ]` |
| **UI-17** | L3 Commercial Approval, Freeze & Tamper Refusal | `Commercial` → `IPC Calculation` | Different Commercial user clicks **`Workflow → Commercial Approved`**; try editing item qty/net via Desk/REST | Form becomes read-only; `approved_snapshot_sha256` frozen (with location digest); direct edits refused | `[ ]` |
| **UI-18** | L3 Consecutive `IPC-002` + 3B `Policy Assisted` | `Commercial` & `Finance` → `IPC Calculation` | Prepare `IPC-002` from approved `IPC-001` (verify opening = `IPC-001` approved qty/value, not system estimate); on 3B profile verify automated Advance/Retention/Social Ins/WHT rules & caps | Opening variance `0.00`; 3B `100,580.00` / `92,488.00` parity intact | `[ ]` |
| **UI-19** | L3 Negative-Net Certificate (`Pending Reconciliation`) | `QS`, `Commercial`, `Finance` → `IPC Calculation` | Prepare a new certificate with net `< 0` (read-only comparison with `BOQ-2026-11947` `IPC-001` `-94,000.00`); verify status = `Pending Reconciliation`; record **`Record QS Stamp`**, **`Record Commercial Stamp`**, **`Record Finance Stamp`** by 3 distinct users; approve; check `Sales Invoice` picker | Same-user 2nd stamp blocked; `FD-06 Blocked` badge blocks invoicing while `negative_ipc_invoicing_enabled = 0` | `[ ]` |
| **UI-20** | Multi-Header `IPC Contract Certificate` | `Commercial` & `Finance` → `IPC Contract Certificate` | Prepare combined certificate across `BOQ-E2E-SA` + `BOQ-E2E-TA`; run full Workbench lifecycle & approve; inspect member `IPC Calculation`s | Member IPCs read-only without duplicate `Workflow` buttons; contract deductions applied once at contract level | `[ ]` |
| **UI-21** | Post-Approval `IPC Adjustment` & Supersession | `Commercial` & `Finance` → `IPC Adjustment` | On approved `IPC-001`, click **`Create IPC Adjustment`**; attach Private PDF + Reason; **`Verify Finance`** → edit delta (confirm hash invalidated) → re-verify → **`Approve Adjustment`**; test `Full Certificate Supersession` on un-invoiced cert | Prior cert unchanged; adjustment carries into `IPC-002` once; supersession flips old cert to `Superseded` & creates `-R1` | `[ ]` |
| **UI-22** | Bilingual Print & Internal Audit Appendix | Any permitted user → `IPC Calculation` / `Contract Certificate` | Click **`Print Bilingual Certificate`** (EN & AR UI modes); append `&include_audit_appendix=1` to `/printview` URL | Clean A4 landscape RTL/LTR columns `A–R`, Amount in Words, Evidence Index; appendix shows SHA-256 & Engine B/C variance | `[ ]` |
| **UI-23** | Finance Summary `Sales Invoice` (`DEC-03`/`DEC-04`) | `Finance` → `Sales Invoice` | New SI → check `Is IPC Invoice` (`Disable Rounded Total` auto-checked) → **`Link Approved IPC`** → try adding BOQ item link (blocked by `DEC-04`) → enter wrong total (Red banner blocks submit) → match total (Green banner) → Submit → enter `IPC Cancellation Reason` & Cancel → Re-issue | 1:1 lock enforced; Red banner blocks; Green banner submits; cancel sets `Invoice Cancelled — Re-issue Required`; replacement SI links cleanly | `[ ]` |
| **UI-24** | Full Owner AR Settlement (`Payment Entry` & `FD-12`) | `Finance` → `Payment Entry` | Attempt `Payment Entry` dated before approval date (rejected); allocate native Advance receipt; post partial receipt then final receipt to `0.00` AR; test `FD-12` zero-cash invoice (`gross > 0`, `cash = 0`) | Prior-date rejected; over-allocation blocked; `outstanding_amount` reaches `0.00`; `IPC Register` flips `Unpaid → Partially Paid → Paid` | `[ ]` |
| **UI-25** | Treasury (`Held-Fund Pool/Release` & `Bank Guarantee`) | `Finance` & `Commercial` → Treasury DocTypes | Open `Contract Held-Fund Pool` (`Finance Verify Opening`, `Reconcile to GL`, `Pool Ledger`); `Contract Held-Fund Release` (`Finance Verify` → `Commercial Approve & Reserve` → `Post Settlement`); `Contract Bank Guarantee` (`Finance Verify & Classify Margin` → `Record Issuance` → `Bank-Endorsed Reduction` / `Confirmed Margin Refund`); test `retire_settled_retention_cover` | GL ties `0.00`; bank-confirmed reduction/refund updates face & margin; voluntary reduction leaving stranded cover blocked; `retire_settled_retention_cover` frees cover | `[ ]` |
| **UI-26** | Reports, Bilingual RTL & Dark-Mode Audit | All roles → `IPC Register`, `Location Progress Report` | Open `IPC Register and Contract Financial Status` (test `Top-Level Certificates` vs `Include Member IPCs`, check `0` mismatches); open `Location Progress Report` & `Location Quantity Audit` & `Legacy Cutover Dry Run`; toggle Arabic RTL + Dark Theme | All figures tie `0.00`; zero JS console errors; dark-mode banners/matrix readable; zero unauthorized villa data | `[ ]` |

---

## §5 · Code-Grounded Gaps & Prioritized Recommendations

Before starting the next feature, the following verified gaps were tracked across the codebase (`503e5779` baseline → `a81a4dd8` after PRs `#16`–`#18`) and live `v16.localhost` database against the full UI journey:

### 5.1 Priority Gap Register

| Priority | Gap ID | Verified Finding (Code / Live Site) | Impact on End-to-End Owner Testing | Status & Resolution / Next Action |
|---|---|---|---|---|
| **P0** | **`GAP-SITE-01`** | Live `Construction Settings` on `v16.localhost` currently has `enable_progress_measurement_ledger = 0` and `enable_ipc_certification = 0` | Progress measurement acceptance and IPC workflows are blocked out-of-the-box | **Open** — Enable both flags (`1`) in `Construction Settings` (after disabled-flag negative checks) before running `UI-01`–`UI-26` |
| **P1** | **`GAP-UI-01`** | Core IPC Desk entry-point buttons/dialogs for `activate_commercial_profile`, `create_opening_baseline_ipc`, `create_contract_opening_certificate`, `prepare_ipc_calculation`, `prepare_contract_certificate`, and `refresh_draft_ipc` (`Contract Commercial Profile`, `BOQ Header`, `IPC Calculation`, `IPC Contract Certificate`) + fail-closed `get_ipc_feature_flags` | Closed — Operators can initiate `IPC-000`, `IPC-001`, multi-header Contract Certificates, profile activation, and draft refresh directly from Desk UI | **Closed** — PR `#16` (merge `a81a4dd8`, head `fe873c12`); see [UI_WIRING_PLAN.md](release_test/UI_WIRING_PLAN.md) |
| **P1** | **`GAP-UI-02`** | PR #15 Desk UI surface: **`Retire Settled LG Cover`** dialog buttons in [contract_bank_guarantee.js](../construction/construction/doctype/contract_bank_guarantee/contract_bank_guarantee.js) and [contract_held_fund_release.js](../construction/construction/doctype/contract_held_fund_release/contract_held_fund_release.js), plus `IPC-000` external AR tie (`opening_external_*`) and positive/negative `Commercial Adjustment` callouts in [ipc_workbench.js](../construction/public/js/ipc_workbench.js) | Closed — Testers can inspect opening external AR tie-outs, invoice-base adjustment classification, and retire settled LG retention cover from Desk UI | **Closed** — PR `#17` (merge `86fdb59d`, head `31d46cf2`); see [UI_WIRING_PLAN.md](release_test/UI_WIRING_PLAN.md) |
| **P1** | **`GAP-UI-03`** | Slice 3B / 3C Setup & Cutover Desk UI on `Contract Deduction Cutover`, `Contract Commercial Profile`, `Contract Held-Fund Pool`, and `Contract Held-Fund Release` for `clone_deduction_template`, `record_deduction_cutover`, `verify_deduction_cutover`, `attempt_assisted_deduction_activation`, `recover_to_manual_mode`, `create_held_fund_pools`, and `create_held_fund_release` | Closed — 3B deduction parity activation and 3C pool/release creation are operable from Desk UI with operational support procedures documented | **Closed** — PR `#18` (merge `1f18a933`, head `697fd27a`); see [UI_WIRING_PLAN.md](release_test/UI_WIRING_PLAN.md) and [SUPPORT_ASSISTED_PROCEDURES.md](release_test/SUPPORT_ASSISTED_PROCEDURES.md) |
| **P1** | **`GAP-DATA-01`** | **`ZZ-FD11-REH` live dataset is incomplete for full coverage:** `0` staged BOQ items (`BOQ Item Stage`), `0` FD-21 `Project Location` / `Plan Standard` / `Policy` rows, `0` `IPC Contract Certificate`, `0` `IPC Adjustment`, `0` Slice 3C Treasury records, `zz-fd11-3b.*` users disabled, and `PROJ-0063`/`PROJ-0064` use `percent_complete_method = "Task Completion"` | Cannot verify staged vs un-staged + FD-21 + multi-header + Treasury end-to-end in UI against one realistic project | **Open** — Seed one dedicated unified synthetic test project/header pair under `ZZ-FD11-REH` (preserving `PROJ-0063`/`PROJ-0064`) with `percent_complete_method = "Manual"` |
| **P2** | **`GAP-DOC-01`** | [PHASE2_IPC_USER_GUIDE.md](PHASE2_IPC_USER_GUIDE.md) (`2026-12-07`) predates Slice 3A/3B/3C, FD-21, PR #15, and PRs `#16`–`#18` | Closed — Pointer banner in `PHASE2_IPC_USER_GUIDE.md` now directs operators to this unified guide | **Closed** — `docs/owner-ipc-guide-and-gap-closure` PR (`PHASE2_IPC_USER_GUIDE.md` pointer banner added) |
| **P2** | **`GAP-CODE-01`** | Open hardening items noted in prior code audit (`FD11_LOCAL_AGENT_CODE_AUDIT_REPORT_2026-12-13.md (owner review dossier)`): same-day `Payment Entry` check uses `getdate` (date-only, not timestamp); `IPC Calculation` new-Draft `is_new` bypasses protected-child check until first save; held-fund vs guarantee `NOWAIT` lock-order divergence; manual-mode VAT stale warning after Owner overrides; real-contract `FD-11` replay still open | Edge-case race/tamper hygiene & real-contract sign-off | **Open** — Schedule as a focused hardening pass and record dispositions alongside real-contract `FD-11` replay |

---

### 5.2 Recommended Action Plan Before Moving to the Next Feature

1. **Desk UI Entry-Point & Documentation Gaps (`GAP-UI-01`, `GAP-UI-02`, `GAP-UI-03`, `GAP-DOC-01` — Closed):** PRs `#16` (`a81a4dd8`), `#17` (`86fdb59d`), and `#18` (`1f18a933`) delivered the missing core, PR #15, and Slice 3B/3C Desk UI actions (`UI_WIRING_PLAN.md`, `SUPPORT_ASSISTED_PROCEDURES.md`), and `PHASE2_IPC_USER_GUIDE.md` now points to this unified guide (`GAP-DOC-01`).
2. **Enable Live Flags & Seed Unified E2E Test Data (`GAP-SITE-01`, `GAP-DATA-01` — Open):** Run disabled-flag negative checks first, then turn on `enable_progress_measurement_ledger` and `enable_ipc_certification` in the `v16.localhost` test environment and create a dedicated `ZZ-FD11-REH` test contract (`percent_complete_method = "Manual"`, preserving `PROJ-0063`/`PROJ-0064`) covering **staged + un-staged + FD-21 villas + combined SA/TA + Treasury**.
3. **Execute Full UI Acceptance (`UI-01`–`UI-26` — Open):** Walk through every row of §4 using the distinct non-admin role users (`Site`, `QS`, `Commercial`, `Finance`) in both English LTR and Arabic RTL + Dark Theme, recording pass/fail/blocked status, document IDs, and screenshot evidence under `docs/release_test/ui_wiring_evidence/`.
4. **Complete Real-Contract `FD-11` Replay & Hardening Disposition (`GAP-CODE-01` — Open):** Verify or dispose the open hardening items and, once real contract exhibits (`SA`/`TA`/`TB` plots, signed consecutive certificates, and opening reconciliation references) are confirmed, execute the real-contract replay before opening the next feature (`Planning & Task Integration`).
