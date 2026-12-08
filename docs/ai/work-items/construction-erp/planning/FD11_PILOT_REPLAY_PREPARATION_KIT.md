# `FD-11` Real-Data Pilot Replay — Pre-Flight Audit & Preparation Kit

| Field | Value |
|---|---|
| **Document Path** | `docs/ai/work-items/construction-erp/planning/FD11_PILOT_REPLAY_PREPARATION_KIT.md` |
| **Date** | 2026-12-08 |
| **Repository Baseline** | `MohamedElrefae/constructionerp` · Branch `develop` · Verified through `bec86e1` (`BOQ-01`–`BOQ-06` S2 remediation) |
| **Target Site Audited** | `v16.localhost` (read-only live inspection on 2026-12-08; zero production mutations) |
| **Audience** | Owner, Commercial / Contracts, QS / Technical Office, Finance, Engineering / System Administrator |
| **Artifact Standing** | **Live pre-flight readiness audit + external exhibit intake templates + `0.00`-tolerance replay procedure.** Does **NOT** close `FD-11` and contains zero fabricated/confidential customer certificates. |

**Related Governance & Guides:**
- [Phase 2 IPC Master Plan (`§3.1`, `§26.1–§26.2`)](PHASE2_IPC_PLAN.md)
- [Phase 2 IPC Operational Runbook (`§1`, `§3`–`§7`)](PHASE2_IPC_OPERATIONAL_RUNBOOK.md)
- [Phase 2 IPC Bilingual User Guide](../../../../PHASE2_IPC_USER_GUIDE.md)
- Pilot Document Checklist (Bench Meeting): `/home/mohamed/frappe-bench/docs/ai/work-items/construction-erp-meeting/pilot-document-checklist.md`
- [Owner Confidentiality Policy](../../../OWNER_CONFIDENTIALITY_POLICY.md)

> **Governance Reminder (`FD-11`, `FD-06`, `FD-07 Regime B`):**
> - **`FD-11` stays OPEN** until Commercial and Finance supply **two genuine consecutive signed payment certificates** from one active contract (New Mansoura villas certificate 14 + consecutive certificate is the preferred candidate), together with supporting measurement sheets and Finance `Sales Invoice` / `Payment Entry` records, and the live replay passes all 5 checks in Section 4 at `0.00` tolerance.
> - **`FD-06` stays LOCKED (`0`)** (`Contract Commercial Profile.negative_ipc_invoicing_enabled = 0`) per Owner operational approval (`0f52ade`, `Q5`). Negative-net certificates route through 3-party `Pending Reconciliation`; Credit Notes (`is_return = 1`) wait for Increment 4.
> - **`FD-07 Regime B` (`36% × 14% = 5.04%`) & Regime C (`14%`, operational default for new contracts)** are both supported per `Contract Commercial Profile` (`0f52ade`, `Q1`–`Q4`; `c8a2cf2`); final Regime B ETA XML tag choice is deferred until ETA integration.

---

## 1. Live `v16.localhost` Pre-Flight Readiness Audit (2026-12-08)

Read-only inspection of `v16.localhost` (`bench --site v16.localhost mariadb --batch`) recorded the schema, indexes, deployed print formats, and dormant settings below, while **5 live site master-data / SoD / tax prerequisites** remain open before pilot activation.

### 1.1 Verified Technical Readiness (`PASS` — Read-Only Evidence)

| Area | Verified Live State on `v16.localhost` (`2026-12-08`) | Status |
|---|---|---|
| **Unique & Lookup DB Indexes** | `tabIPC Calculation`: `uq_ipc_active_invoice_lock` (unique), `uq_ipc_header_number` (unique), `idx_ipc_header_seq`, `idx_ipc_header_status`, `idx_ipc_project_invoicing`. `tabIPC Contract Certificate`: `uq_ipcc_active_invoice_lock` (unique), `uq_ipcc_proj_contract_num` (unique), `idx_ipcc_proj_contract_seq`, `idx_ipcc_proj_contract_status`. `tabSales Invoice`: `uq_si_active_ipc_lock` (unique). | **PASS** |
| **Bilingual Print Formats** | `Construction Bilingual IPC Calculation` (`disabled = 0`) and `Construction Bilingual IPC Contract Certificate` (`disabled = 0`) deployed. | **PASS** |
| **Dormant `Construction Settings` Posture** | `enable_stage_plan_revisions = 1`, `enable_progress_measurement_ledger = 0`, `enable_ipc_certification = 0`, `enable_scope_context = 1`, `enable_option_b_report_access_bypass = 0`. Clean dormant state preserved until pilot setup completes. | **PASS** |
| **Clean Transaction Baseline** | `0` rows in `Contract Commercial Profile`, `Contract Quantity Tolerance Policy`, `Advance Recovery Policy`, `Retention Policy`, `Progress Measurement`, `IPC Calculation`, `IPC Contract Certificate`, `IPC Adjustment`, and `0` `Elrefae` / IPC `Sales Invoice` rows. Zero stale test/pilot IPC state. | **PASS** |
| **Security & BOQ/IPC Regression Gates** | Track 1 (`8a3cbe9`, CI `47944771723` `success`): 11/11 live security/IPC suites = 166 tests OK. Track 2 (`bec86e1`, `BOQ-01`–`BOQ-06` remediated): 14/14 live BOQ/VO/Stage/IPC suites = 168 tests OK + 455 offline tests / 94 subtests passed. | **PASS** |

### 1.2 Five Operational Gaps to Clear on `v16.localhost` Before Pilot Activation

| # | Gap Area | Live Observed Evidence (`2026-12-08`) | Required Action Before Pilot Cutover |
|---|---|---|---|
| **Gap 1** | **Employer / Owner `Customer` Missing** | Operating company `Elrefae` (`abbr = E`, `default_currency = EGP`) exists, but non-`_Test` customers consist only of `Prestiga-Biz` and `Test Loyalty Customer`. Zero real government/employer authority `Customer` exists. | Create the real contracting Employer / Owner `Customer` record (for example, New Mansoura Development Authority / NUCA or confirmed pilot authority) linked to the `1310 - Debtors - E` receivable control account (or dedicated EGP receivable account). |
| **Gap 2** | **Real Pilot `Project` Missing** | All 8 `Elrefae` projects (`PROJ-0001..0003`, `PROJ-0008..0009`, `PROJ-0062`, `WBS-P1-CASE-20261120a`, `WBS-P1-UNCODED-20261120a`) are QA/test projects with `customer = NULL`. No New Mansoura villas or live pilot contract project exists. | Create the dedicated pilot `Project` under `Company = Elrefae` with `Customer` set to the real Employer `Customer` from Gap 1, contract start/end dates, and clean scope assignment. |
| **Gap 3** | **Real Locked `BOQ Header`(s) & `Original Lock` Baselines Missing** | All 24 existing `BOQ Header`s are QA/concurrency fixtures, and every single header reports **`orig_lock_items = 0`** (even the Locked QA headers). Zero genuine contract items exist. | Create fresh pilot `BOQ Header`(s) (single header or consolidated `SA`/`TA`/`TB` member headers under the same `Project` and `Contract Reference`), enter Exhibit B tender items (`original` qty & rates/bands), and transition `status` cleanly `Draft → Pricing → Frozen → Locked` so `BOQHeader.on_update()` executes Track 2 `BOQ-02` savepoint-safe `create_lock_baseline()` creating one `Original Lock` revision per non-variation item. |
| **Gap 4** | **CRITICAL — Segregation of Duties (SoD) Roles Unassigned** | `tabRole` has `QS Engineer` (`disabled = 0`) and `Contracts Manager` (`disabled = 0`), **but `0` enabled users hold `QS Engineer` and `0` enabled users hold `Contracts Manager`**. Four existing accounts share overlapping `System Manager`, `Accountant`, `Accounts Manager`, `Construction Owner`, `Project Manager`, and `Site Engineer` roles. | Because server-side SoD is non-bypass even for `Administrator`, provision **4 distinct pilot users** with active `User Scope Context` (`company = Elrefae`, `project = <PILOT_PROJECT>`, **whole-BOQ scope**, zero partial-WBS restriction):<br>• **User A (Site / Preparer):** `Site Engineer` + `Project Manager`<br>• **User B (Independent QS):** `QS Engineer`<br>• **User C (Commercial Approver):** `Contracts Manager` (+ `Construction Owner` if designated)<br>• **User D (Finance Verifier & Invoicer):** `Accountant` + `Accounts Manager` |
| **Gap 5** | **Dummy `10% GST` Tax Template & Incomplete `Elrefae` CoA / Summary Billing Item** | The only `Elrefae` `Sales Taxes and Charges Template`, **`Egypt Tax - E`**, configures `On Net Total` using **`GST - E` @ `10.0%`** — an unsuitably generic non-Egyptian placeholder. `tabAccount` for `Elrefae` currently has `1310 - Debtors - E`, `4110 - Sales - E`, `2310 - TDS Payable - E`, and `GST - E`, lacking explicit VAT/WHT/Retention/Advance settlement accounts and a clean non-stock IPC summary billing `Item`. | 1. Replace/retire `Egypt Tax - E` (`10% GST`) for pilot use and create official `Elrefae` Egyptian `Sales Taxes and Charges Template`(s): **`VAT 14% - Regime C - E`** and/or **`VAT 5.04% (36% x 14%) - Regime B - E`** for the contract-specific regime documented in Exhibit A and confirmed by Finance.<br>2. Add/confirm Option-1 settlement accounts on `Elrefae` (Output VAT Payable, 20% VAT Direct Remittance Receivable if applicable, 1% Withholding Tax Receivable, Customer Advance Liability, Initial Retention 5% Receivable, Final Retention 5% Receivable, plus revenue account `4110 - Sales - E`).<br>3. Create a non-stock summary billing `Item` (`is_stock_item = 0`, `is_sales_item = 1`, e.g., `IPC-CONTRACT-WORKS`) so `Sales Invoice` carries zero BOQ/WBS detail lines (`DEC-04`). |

---

## 2. Pre-Activation & Verification Sequence (`v16.localhost`)

Follow this order strictly when preparing the pilot site once Commercial & Finance deliver Section 3 exhibits:

1. **Master Data & Roles (Users / CoA / Customer / Project):**
   - Clear Gaps 1, 2, 4, and 5 above (`Customer`, `Project`, 4 distinct SoD `User`s + whole-project `User Scope Context`, Egyptian VAT tax template + accounts + summary billing `Item`).
   - Confirm **`BOQ Item` Accounting Dimension** (if enabled) is **not** marked mandatory on income/P&L accounts used by IPC summary `Sales Invoice`s (`Q1` / `DEC-04`).
2. **Tender BOQ Setup & Atomic Lock (`BOQ-01`–`BOQ-06` Safe):**
   - Create pilot `BOQ Header`(s) (`boq_type = "Contract"`, `contract_mode` matching Exhibit A), build `BOQ Structure` WBS nodes strictly within each item's own `boq_header` (`BOQ-03`), import/create `BOQ Item`s and any `BOQ Item Stage` plan splits.
   - Advance each header `Draft → Pricing → Frozen → Locked`. Verify `orig_lock_items == non_variation_items` via the query in §2.1 before recording post-lock drawing revisions or `Variation Order`s.
3. **Commercial Profile & Governance Policies (While `enable_ipc_certification = 0` or Pre-Cycle):**
   - Create `Contract Quantity Tolerance Policy` (per Exhibit A), `Advance Recovery Policy` (`original_advance_amount`, `opening_recovered_amount`, `recovery_percentage`, `calculation_base`), and **two separate `Retention Policy` records** (`Initial Retention` + `Final Retention`, separate cumulative balances per `DEC-06`/`DEC-07`).
   - Create `Contract Commercial Profile` (drafted by User C or another non-activator):
     - Check `contract_reference` matches across the commercial profiles of all member headers (required for `IPC Contract Certificate`).
     - Set `vat_regime`, `vat_rate_pct`, `prices_include_vat`, `vat_withholding_applies`, `vat_withholding_regime`, `deduction_mode`, `rounding_precision`, `rounding_mode`, `rounding_tolerance`.
     - Confirm `negative_ipc_invoicing_enabled = 0` (`FD-06` locked in Phase 2).
   - Activate the profile via a **different user** (`Contracts Manager`, `Accounts Manager`, or `Construction Owner` calling `construction.api.ipc_api.activate_commercial_profile`) with `finance_review = 1` once Finance confirms tax/account rules.
4. **Enable Phase 2 Feature Flags (`Construction Settings`):**
   - Keep `enable_stage_plan_revisions = 1`, `enable_scope_context = 1`, `enable_option_b_report_access_bypass = 0`.
   - Enable `enable_progress_measurement_ledger = 1` and `enable_ipc_certification = 1`.
5. **Run Pre-Cycle Read-Only Verification Query:**

```bash
bench --site v16.localhost mariadb --batch -e "
SELECT h.name, h.project, h.status, h.contract_mode,
       COUNT(DISTINCT CASE WHEN COALESCE(i.is_variation_item,0)=0 THEN i.name END) AS contract_items,
       COUNT(DISTINCT CASE WHEN COALESCE(i.is_variation_item,0)=0 AND r.revision_type='Original Lock' AND r.status='Approved' AND r.boq_header=h.name THEN r.boq_item END) AS orig_lock_items,
       p.name AS profile_name, p.approval_state, p.vat_regime, p.vat_rate_pct, p.negative_ipc_invoicing_enabled
FROM \`tabBOQ Header\` h
LEFT JOIN \`tabBOQ Item\` i ON i.boq_header = h.name AND i.docstatus < 2
LEFT JOIN \`tabBOQ Quantity Revision\` r ON r.boq_item = i.name
LEFT JOIN \`tabContract Commercial Profile\` p ON p.boq_header = h.name
WHERE h.project = '<PILOT_PROJECT>'
GROUP BY h.name, p.name;

SELECT r.role, COUNT(DISTINCT u.name) AS users
FROM \`tabHas Role\` r
JOIN \`tabUser\` u ON u.name = r.parent
WHERE r.parenttype='User' AND u.enabled=1
  AND r.role IN ('Site Engineer','Project Manager','QS Engineer','Contracts Manager','Accountant','Accounts Manager')
GROUP BY r.role ORDER BY r.role;"
```

Confirm before touching `IPC-000`: `status = 'Locked'`, `contract_items > 0`, `orig_lock_items = contract_items`, `approval_state = 'Active'`, `negative_ipc_invoicing_enabled = 0`, and `QS Engineer >= 1` + `Contracts Manager >= 1` in the role inventory. Separately verify the four distinct assigned users, their roles, and their effective access to the entire pilot project. Role totals alone cannot demonstrate that separation.

---

## 3. External Commercial & Finance Exhibit Intake Templates

Current status in `/home/mohamed/frappe-bench/docs/ai/work-items/construction-erp-meeting/pilot-document-checklist.md`: **all 14 exhibits `missing`**. Complete **Exhibits A–E** below with Commercial, Technical Office, QS, and Finance before running the `v16.localhost` replay.

### Exhibit A — Contract Identity & `Contract Commercial Profile` Parameters

| Field (`DocType`) | Required Input From Commercial / Finance | Confirmed Value / Note |
|---|---|---|
| Contract Reference & Title (`contract_reference`) | Signed contract/award ref & employer authority name | |
| Employer `Customer` (`customer`) | Legal customer name in Arabic & English | |
| Contract dates and regime evidence | Record the conclusion date, dated pre-cutoff supporting certificate/invoice/receipt, continued performance, any renewal date, and contractual versus actual increase percentages. Record the contract-specific decision against Q1 in the [Tax & Finance Closure Pack](PHASE2_IPC_TAX_FINANCE_CLOSURE_PACK.md) | |
| Single BOQ vs Multi-Header (`SA`/`TA`/`TB`) | Confirm if 1 `BOQ Header` (`IPC Calculation`) or N member headers (`IPC Contract Certificate`) | |
| `contract_type` (`Contract Commercial Profile`) | `Government Direct (Indicative BOQ)` / `Private Fixed BOQ` / `Re-measured Unit Price` / `Lump Sum` | |
| `vat_regime` & `vat_rate_pct` | `Law 157/2025 General (14%)` (`14%`) vs `Law 157/2025 Existing (36% x 14%)` (`5.04%`) vs `Historical 5% Schedule Tax` vs `Exempt / Other` | |
| `prices_include_vat` | `0` (Ex-VAT BOQ unit rates) or `1` (VAT-inclusive rates) | |
| `vat_withholding_regime` | `None` / `Full Employer Withholding (100%)` / `Government Direct Remittance (20% of VAT)` | |
| `deduction_mode` | `none` or `weighted` (incomplete-stage progress deduction % `تعلية`) | |
| `rounding_precision` / `rounding_mode` / `rounding_tolerance` | Decimal places (e.g., `2`), `ROUND_HALF_UP` / `ROUND_HALF_EVEN`, allowed `Sales Invoice` tie-out tolerance (`0.00` or e.g. `0.01`) | |
| `Contract Quantity Tolerance Policy` | `tolerance_reference_qty`, `increase_tolerance_pct`, `decrease_tolerance_pct`, `vo_attention_threshold`, rate rules within/beyond tolerance | |
| `Advance Recovery Policy` | `original_advance_amount`, `recovery_percentage` (e.g., `15%`), `calculation_base`, `recovery_ceiling` | |
| `Retention Policy` — Initial (`5%`) & Final (`5%`) | Separate `percentage`, `calculation_base`, `maximum_withheld_amount`, `release_trigger` | |

### Exhibit B — Tender BOQ & Pre-Pilot Approved Variations / Drawing Revisions

| Member `BOQ Header` (`SA`/`TA`/Single) | BOQ Item Ref (`item_number` / `cost_item`) | Description (EN + AR) | UOM | Contract Qty | Contract Unit Rate (`EGP`) | Rate Bands (if any) | Pre-Opening Approved Revised Qty & VO/Rev Ref |
|---|---|---|---|---:|---:|---|---|
| | | | | | | | |

### Exhibit C — `IPC-000` Opening Baseline Sheet

- **Cutover Mode:** `[ ] New Contract (Zero Opening)` | `[ ] Mid-Contract Cutover (through prior signed Certificate # _____, dated __________ )`
- **Exception Flag (`require_pre_opening_exception_note`):** If line-level historical measurement ledgers before cutover are unavailable, record an explicit `Pre-Opening Exception Note` referencing the legacy signed certificate archive.

| `BOQ Header` | BOQ Item Ref | Prior Cum Certified Qty (up to Cutover) | Prior Cum Certified Value (`EGP`) | Notes / Discrepancy Check |
|---|---|---:|---:|---|
| | | | | |

**Opening Financial Policy & Summary Balances (Verified by Finance `User D`):**

| Component | Opening Signed Cumulative Amount (`EGP`) | Source Legacy Certificate / Ledger Ref |
|---|---:|---|
| Gross Certified Work (Original + Variations) | | |
| Advance Paid Less Cumulative Advance Recovered = `Remaining Advance Balance` | | |
| `Cumulative Initial Retention Held` (`initial_retention_policy`) | | |
| `Cumulative Final Retention Held` (`final_retention_policy`) | | |
| Cumulative Tax Withholding / Social Insurance / Other Deductions | | |
| Prior Invoiced & Cash Collected Baseline (`Approved Net Payable` cumulative) | | |

### Exhibit D — Two Consecutive Genuine Signed Certificates (`IPC-N` & `IPC-(N+1)`)

Provide two consecutive signed certificates from the same contract (for example, New Mansoura villas **Cert 14** and **Cert 15**). **Store raw signed `%PDF-` scans privately on the pilot site/secure storage — NEVER commit raw Owner/Consultant PDFs into public git.**

| Certificate Metadata | Certificate 1 (`IPC-N`) | Certificate 2 (`IPC-(N+1)`) |
|---|---|---|
| Target `IPC` Sequence (`IPC-001` / `IPC-002` in replay) | | |
| `owner_ipc_reference` | | |
| `ipc_period_start` / `ipc_period_end` / `cutoff_date` | | |
| `consultant_certified_date` | | |
| Signed `%PDF-` SHA-256 Digest (recorded on Desk preview) | | |

**Per-Item Schedule (`Cols I–P`, per certificate):**

| `BOQ Header` | BOQ Item Ref | Prior Cum Qty (`I`) | Period Qty (`J`) | Curr Cum Certified Qty (`K`) | Committee Cap? (`Y/N`) | Rate (`G`) | Gross Val (`L`) | Progress Ded % `M` (`تعلية`) | Ded Val (`N`) | Net Val (`P`) | Override Reason Code (if `K != measured`) |
|---|---|---:|---:|---:|---|---:|---:|---:|---:|---:|---|
| | | | | | | | | | | | |

**Financial Summary Bridge (All 17 Standardized Components per Certificate):**

| # | Financial Component (`PHASE2_IPC_USER_GUIDE.md` §6.4) | Cert 1 Period (`EGP`) | Cert 1 Cum (`EGP`) | Cert 2 Period (`EGP`) | Cert 2 Cum (`EGP`) |
|---|---|---:|---:|---:|---:|
| 1 | `Gross Certified Work (Original)` | | | | |
| 2 | `Gross Certified Work (Variations)` | | | | |
| 3 | `Gross Certified Value (Total)` | | | | |
| 4 | `Stockpiled Materials (Net)` (`تشوينات`) | | | | |
| 5 | `Materials Price Differences` (`فروق أسعار`) | | | | |
| 6 | `VAT Added` | | | | |
| 7 | `VAT Withheld` (`20%` direct or `100%`) | | | | |
| 8 | `Advance Recovery` | | | | |
| 9 | `Initial Retention` | | | | |
| 10 | `Final Retention` | | | | |
| 11 | `Insurance / Social Insurance` | | | | |
| 12 | `Tax Withholding` (`1%`) | | | | |
| 13 | `Penalty / Liquidated Damages` | | | | |
| 14 | `Commercial Adjustment` | | | | |
| 15 | `Other Deductions / Additions` | | | | |
| 16 | `Tax Adjustment / Reference` | | | | |
| 17 | **`Approved Net Payable` (Cash Due)** | | | | |

### Exhibit E — L2 Measurement Sheets & Finance `Sales Invoice` / `Payment Entry` Records

| Artifact | Cert 1 Ref & Date | Cert 2 Ref & Date | Amount (`EGP`) | Notes (Cutoff / Settlement Breakdown) |
|---|---|---|---|---|
| Supporting QS Measurement Sheets / Takeoffs | | | n/a | Must include cutoff date & staged/un-staged breakdown |
| Finance `Sales Invoice` (Gross Ex-VAT + VAT Added) | | | | Check matches `Expected Invoice Gross Due` |
| Finance `Payment Entry` / Settlement Deductions | | | | Ties Gross Invoice → Cash Collected via VAT/WHT/Advance/Retentions |

---

## 4. Step-by-Step Replay Execution & 5-Check `0.00`-Tolerance Scorecard

Execute on `v16.localhost` strictly using the 4 separate SoD user accounts provisioned in Gap 4 (never bypass SoD via shared credentials):

### 4.1 Execution Procedure (`IPC-000` → `IPC-N` → `IPC-(N+1)`)

1. **Create & Lock `IPC-000` Opening Baseline (`Exhibit C`):**
   - Call `construction.api.ipc_api.create_opening_baseline_ipc` (single header) or `create_contract_opening_certificate` (multi-header `SA`/`TA`).
   - **User D** (`Accountant` / `Accounts Manager`) runs Desk **`Workflow → Verify Finance`** (`verify_opening_baseline_finance` / `verify_contract_certificate_finance`).
   - **User C** (`Contracts Manager` / `Construction Owner`) runs Desk **`Workflow → Opening Locked`** (`lock_opening_baseline_ipc` / `lock_contract_opening_certificate`). Confirm `invoicing_status == "Not Applicable (Opening)"`.
2. **Execute Certificate 1 (`IPC-001` = Exhibit D Cert 1):**
   - **L2 Measurement:** **User A** (`Site Engineer` / `Project Manager`) submits cutoff-dated `Progress Measurement` sheets; **User B** (`QS Engineer`) reviews & accepts.
   - **L3 Prepare & Submit:** Prepare via `prepare_ipc_calculation` or `prepare_contract_certificate`; inspect KPI cards, `Uncertified WIP`, and `VO Attention Required` badges on Workbench; **User A** clicks **`Workflow → Submitted for Certification`**.
   - **Consultant Evidence & Overrides:** Record signed private PDF (`owner_ipc_document`), `owner_ipc_reference`, `consultant_certified_date`, committee caps / progress deduction % / summary overrides (with explicit reason codes) via **`Workflow → Owner Signed IPC Document`** and Workbench **`Override`** modals. If negative net triggers `Pending Reconciliation`, record independent **User B** (QS), **User C** (Commercial), and **User D** (Finance) stamps on the D12 panel.
   - **Commercial Approval & Print:** **User C** clicks **`Workflow → Commercial Approved`**. Verify `approved_snapshot_sha256` and policy snapshots freeze. Generate `Print Bilingual Certificate` (and internal `&include_audit_appendix=1` PDF for local review).
   - **L4 Manual `Sales Invoice` & `Payment Entry`:** **User D** creates a manual `Sales Invoice` (`is_ipc_invoice = 1`, `disable_rounded_total = 1`), clicks **`Link Approved IPC`**, enters 1 summary revenue row (`IPC-CONTRACT-WORKS`) + real Egyptian VAT template (`14%` or `5.04%`), verifies the **Green `Reconciled`** banner (`0.00` variance on `Grand Total`, `Net Total`, `Taxes Total`, and `Reconciled Cash Due`), Submits, and posts `Payment Entry` matching Exhibit E.
3. **Execute Certificate 2 (`IPC-002` = Exhibit D Cert 2):**
   - Repeat Step 2 strictly using Exhibit D Cert 2 measurements, cutoff date, signed PDF, overrides, approval, manual `Sales Invoice`, and `Payment Entry`.
4. **Verify `IPC Register and Contract Financial Status`:**
   - Filter by `Elrefae` + pilot `Project` (`Certificate Scope = Top-Level Certificates`). Confirm `Reconciliation Mismatches = 0` and verify `Total Period Approved Gross`, `Total Approved Net Payable`, `Total Invoiced Gross`, and `Total Open AR Outstanding` tie to Finance Exhibit E.
5. **Run 5-Vector Historic Immutability Check (Post-Approval Safety):**
   - In a staging clone or disposable follow-on test after capturing the tie-out scorecard, verify that adding a later `Progress Measurement`, posting a dated `-1` adjustment, approving a later `BOQ Quantity Revision`, changing a WBS stage plan, and creating a post-approval forward `IPC Adjustment` leaves approved `IPC-001` and `IPC-002` frozen figures and `approved_snapshot_sha256` **100% unchanged**.

### 4.2 `FD-11` Pilot Replay `0.00`-Tolerance Scorecard

| Check | Verification Rule (`PHASE2_IPC_OPERATIONAL_RUNBOOK.md` §7) | Observed Variance (`EGP` / Qty) | Pass (`0.00` Diff) | Sign-Off |
|---|---|---:|---|---|
| **1. Opening Baseline (`IPC-000`)** | Opening certified quantities, financial summary, remaining advance, and Initial/Final retention balances tie to Exhibit C / prior signed certificate (`0.00` diff); `IPC-000` locked & non-invoiceable. | | `[ ] Pass` | Commercial + Finance |
| **2. Inter-Period Continuity** | For every `BOQ Item` across all member headers: `IPC-001.current_certified_cum_qty (K) == IPC-002.prior_certified_cum_qty (I)`. | | `[ ] Pass` | QS + Commercial |
| **3. Schedule & Member Subtotals** | Columns `K / L / M / N / P`, rate bands, committee caps, and member-header subtotals tie line-by-line to Exhibit D signed Owner schedules (`0.00` diff). | | `[ ] Pass` | QS + Commercial |
| **4. Financial Bridge & `Sales Invoice`** | Reconcile original and variation period work + net stockpiles + materials price differences + VAT to invoice gross. Deduct VAT withheld, WHT, advance recovery, retentions, insurance and penalties, and apply the signed commercial, other and tax adjustments. Compare the resulting cash due to approved net payable. Record invoice and settlement differences against Exhibits D/E separately. FD-11 requires each difference to be `0.00` at certificate precision even when the invoice validator accepts a larger tolerance. | | `[ ] Pass` | Finance |
| **5. Register Tie-Out & 5-Vector Immutability** | `IPC Register and Contract Financial Status` shows **`Reconciliation Mismatches = 0`**, and historical `IPC-001`/`IPC-002` values + `approved_snapshot_sha256` stay byte-identical after later PM, `-1` correction, repricing, WBS move, and `IPC Adjustment`. | | `[ ] Pass` | HoE + Owner |

### 4.3 Confidentiality & Evidence Archival Rule Before Closing `FD-11`

Per [Owner Confidentiality Policy](../../../OWNER_CONFIDENTIALITY_POLICY.md):
- Keep raw signed Owner/Consultant PDF scans, unredacted contract pages, and live site database dumps **out of the public `MohamedElrefae/constructionerp` repository** (`private/` or local encrypted storage only).
- Commit only the anonymized/redacted `FD-11` Tie-Out Scorecard (completed §4.2 table, SHA-256 verification hashes, and test/register output summary) when closing `FD-11`.
