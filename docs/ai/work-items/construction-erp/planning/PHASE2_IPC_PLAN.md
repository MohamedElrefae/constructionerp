# Phase 2 IPC Implementation Blueprint — Interim Payment Certificate Architecture & Controls

**Status:** HoE-Ready Implementation Blueprint for Management Sign-Off (Planning & Solution Design ONLY — zero production code, DocTypes, JSON schema files, migrations, fixtures, tests, branches, issues, pull requests, or site changes are created or authorized by this document)  
**Prepared:** 2 December 2026  
**Product Priority:** **IPC is the core commercial selling point of the Construction ERP application.**  
**Target Market:** Egyptian construction contracts, especially Egyptian Government Direct Contracts (`عقد مباشر`), with indicative/remeasured BOQ, Arabic/English bilingual certification, owner/consultant-controlled IPC formats, progressive billing, advance recovery, initial/final retention, deductions, and statutory invoicing, alongside Private Fixed BOQ contracts.  
**Platform:** Frappe Framework v16, ERPNext v16, MariaDB / InnoDB (`REPEATABLE READ`), custom Frappe app `construction`  
**Repository:** `https://github.com/MohamedElrefae/constructionerp` · Working Branch: `develop`  
**Repository Baselines:** `ebde1c2` (original pilot-plan baseline); `ba73f9e1f986795f2914712e6da0ba05fa77b2ef` (Phase 1 release and owner sign-off baseline)  
**Authorized Test Site:** `v16.localhost` only (no site operation is authorized by this blueprint; do not create another disposable site unless separately instructed)  
**Primary Inputs Inlined:** `construction-erp-pilot-plan.md`, `PHASE1_VO_STAGES_PROGRESS_PLAN.md`, `PHASE1_HANDOFF_TO_IPC.md`, `PHASE1_USER_GUIDE.md`, `PHASE2_IPC_ARCHITECTURE_DECISION_REPORT.md`, `IPC_CONTEXT_HANDOFF.md`, `LOCAL_AGENT_INSTRUCTIONS_IPC_PLAN.md`, and verified `construction` source code at `develop` (`ba73f9e`).

---

**Owner-format review incorporated:** 3 December 2026. Proposed changes await the decisions in §26.3.

## Self-Contained Context & Epistemic Standard

This blueprint is **100% self-contained** so the Owner, General Manager, Head of Engineering (HoE), Finance, Commercial/Contracts, Engineering, auditors, and any future AI agent can evaluate, sign off, and execute Slice `2A` (once separately authorized) without external repository lookups or context loss. Every substantive statement is tagged explicitly:

- **`[FACT]`** — Verified directly in repository source code on `develop` at `ba73f9e` or verified planning documents.
- **`[APPROVED BUSINESS DECISION]`** — Formally approved rule (`DEC-01`–`DEC-11`, `AD-01`–`AD-07`).
- **`[ARCHITECTURAL RECOMMENDATION]`** — Proposed engineering design, schema, lock order, or control resolving identified gaps.
- **`[ASSUMPTION]`** — Provisional working assumption pending contract/pilot confirmation.
- **`[OPEN DECISION]`** — Unresolved business, contractual, finance, legal, or tax rule (`FD-01`–`FD-13`) that **must not** be guessed or hardcoded before accountable owner sign-off.

### Inlined Phase 1 Delivered Baseline `[FACT]`
- **BOQ Master & Revisions (`BOQ Header`, `BOQ Structure`, `BOQ Item`, `BOQ Quantity Revision`, `boq_valuation.py`):**
  - `construction/construction/doctype/boq_header/boq_header.json`: stores `project`, `project_name`, `boq_type` (`Tender | Contract | Variation`), `contract_mode` (`Private Fixed BOQ | Government Direct (Indicative BOQ)`), `employer_authority_name`, `contract_ref`, `rate_change_threshold_pct`, `status` (`Draft → Pricing → Frozen → Locked`), `total_contract_value`, `total_estimated_value`, `total_budgeted_cost`, `total_revised_budget_cost`, `total_revised_value`. **Has no `customer`, `currency`, `company`, or `total_certified_value` fields.** (`company` lives on `Project`.)
  - `construction/construction/doctype/boq_item/boq_item.json`: stores `original_qty`, `drawing_revised_qty`, `current_revised_qty`, `current_revised_unit_price`, `current_revised_value`, `current_rate_bands_json`, `factor` (`> 0`), `pricing_status` (`Contract Priced | Pending Pricing | Provisional Rate | Commercially Approved`), `budget_status` (`Budgeted | Budget Pending`), `stage_plan_reconciliation_status`, `quantity_executed` (read-only), and **`quantity_certified` (`lines 412-418`, `Float`, `read_only: 1`, `hidden: 1`, currently unpopulated)**.
  - `BOQ Quantity Revision` (`construction/services/quantity_revisions.py:179-260`) provides decoupled `scope_status` vs. `pricing_status`, `effective_date`, and private `%PDF-` + SHA-256 verification (`validate_private_pdf_attachment`, `compute_file_sha256`).
  - `construction/services/boq_valuation.py:22-42, 170-203` implements `quantity-value-bands/v2` with Python `Decimal` (`ROUND_HALF_UP`, `DEFAULT_VALUE_PRECISION = 6`) across 5 rate bases (`Contract Rate Unchanged`, `Whole Quantity (Retroactive)`, `Excess Above Tender Qty`, `Excess Above Threshold`, `Prospective From Effective Qty`) strictly at cumulative **BOQ Item** level (`evaluate_bands`, `bands_total_qty`, `trim_bands_to_qty`).
- **WBS / Stage Planning & Legacy Certification (`BOQ Item Stage`, `Stage Plan Revision`, `variation_orders.py`):**
  - `Stage Plan Revision` atomically updates `planned_qty` (`Keep`, `Adjust Qty`, `Add New Stage`, `Mark Omitted`), marking omitted stages `Omitted / Closed` while preserving measured history.
  - **Legacy Defect G-01 still active:** `construction/construction/doctype/boq_item_stage/boq_item_stage.py:300-321` allows `Project Manager`, `Construction Owner`, and `System Manager` to manually edit `certified_qty` or set `stage_status = "Certified"`, freezing stage operational fields; `construction/services/variation_orders.py:121, 204` and `construction/services/boq_export_service.py:333` still read `BOQ Item Stage.certified_qty`.
- **Progress Measurement Ledger (`Progress Measurement`, `Progress Measurement Line`, `progress_measurement.py`):**
  - Append-only dated measurements (`Opening Measurement | Regular Period | Dated Adjustment / Correction`; modes `Incremental | Cumulative | Percent of Stage Planned`; states `Draft → Submitted → Accepted / Rejected`).
  - QS review (`progress_measurement.py:205-240, 283-354`) requires explicit `QS Engineer` in `tabHas Role` (zero `Administrator` / `PM` / `Owner` / `System Manager` bypass), explicit project membership (`Project User` or `User Permission` on `Project`), and `qs_accepted_by != submitted_by` (including `Administrator`).
  - Accepted `-1` corrections link strictly to an earlier `Accepted` line and update read-only `BOQ Item Stage.measured_executed_qty` and `BOQ Item.quantity_executed` atomically.
- **Phase 1 Cutoff API (`construction.api.progress_measurement_api.get_accepted_progress_as_of`):**
  - Enforces cutoff at `YYYY-MM-DD 23:59:59.999999` (`site_timezone`): regular/adjustment sheets require `measurement_date <= period_cutoff_date <= cutoff_date` AND `qs_accepted_on <= cutoff_end_dt`; genuine system migration openings use `period_cutoff_date <= cutoff_date`; acceptances after `cutoff_end_dt` appear only in `late_activity` with `observed_at` and enter the next eligible period (**settling prior open question Q-05 strictly as strict cutoff**). Fails closed via `is_complete_boq_handoff`; surfaces `pre_opening_history_unavailable`.
  - **Known Phase 1 Handoff Constraints Requiring a Phase 2 Adapter (`[FACT]`):** (1) `progress_measurement.py:2282-2303, 2818-2927` casts quantities/rates/bands through binary `flt()`; (2) `pm_rows` (`L2453-2535`) queries `pm.name` and line deltas internally but omits the included `Progress Measurement` / Line ID manifest from the returned payload; (3) payload lacks `company`, `currency`, and `customer`; (4) `L2765` flips whole-item `pricing_status = "Pending Pricing"` when an unpriced scope revision exists; (5) `_enforce_progress_query_authority` (`L2082`) requires `BROWSE_ROLES` (`Site Engineer`, `QS Engineer`, `Project Manager`, `Construction Owner`, `System Manager` at `execution_tree_rules.py:280-282`), which omits `Accountant` and commercial approver roles.
- **Existing `Sales Invoice` Integration & Permissions (`hooks.py`, `install.py`, `boq_scope_registry.py`, `boq_filters.js`, `file_permissions.py`):**
  - `construction/install.py:319-332` places `is_progress_billing` on **`Sales Invoice Item` (child)** — NOT parent `Sales Invoice` — paired with `boq_header`, `boq_structure`, `boq_item`, `boq_item_stage`, `boq_scope_registry.py:28`, and `boq_filters.js:300`.
  - `construction/install.py:240-262` registers **`BOQ Item` as an ERPNext `Accounting Dimension`** across accounting DocTypes (`Sales Invoice Item` / GL).
  - `construction/hooks.py:313` currently attaches **only** `Sales Invoice.validate` (`boq_transaction_validation.validate_document`).
  - `construction/overrides/boq_permissions.py` (`BOQ_CHILD_DOCTYPES`), `construction/overrides/file_permissions.py:15-24` (`BOQ_PARENT_DOCTYPES`), `construction/overrides/file_download.py`, and `construction/overrides/scope_enforcement.py` govern BOQ/File boundaries; Phase 1 flags `enable_stage_plan_revisions` and `enable_progress_measurement_ledger` default to `0` (`construction_settings.json`, `feature_flags.py`).

---

## 1. Executive Decision Record

The [owner-format review](PHASE2_IPC_OWNER_FORMAT_DUAL_LAYER_PLAN.md) identified three design gates for the pilot: contract-level certification across BOQ Headers (`FD-17`), QS ownership and placement of progress-deduction inputs (`FD-18`), and the relationship between the workbook quantity cap and contract tolerance (`FD-19`). The approved decisions below govern until management records an amendment. The reviewed pilot design and its approval dependencies are in §§2.1, 8.4, 9.4, 17.1 and 26.3.

This blueprint incorporates **all 11 approved business decisions (`DEC-01`–`DEC-11`)** and **all 7 approved architectural decisions (`AD-01`–`AD-07`)**.

### 1.1 Approved Business Decisions (`DEC-01`–`DEC-11`) `[APPROVED BUSINESS DECISION]`

| ID | Decision | Approved Position | Architectural & Implementation Consequence |
|---|---|---|---|
| **DEC-01** | **Sales Invoice ↔ IPC Cardinality** *(Amended per FD-17 / Provisional FD-07, 7 Dec 2026)* | **One ERPNext `Sales Invoice` equals one approved owner certificate for a period** — either one combined multi-header `IPC Contract Certificate` or one standalone single-header `IPC Calculation` (never combine multiple IPC periods or duplicate invoices). | Enforce `len(ipc_summary) == 1` on IPC invoices, prevent standalone invoicing of contract-bound member IPCs, and enforce DB-backed uniqueness (`active_ipc_lock UNIQUE`, `active_invoice_lock UNIQUE`) so each certificate links to at most one active non-cancelled (`docstatus < 2`) `Sales Invoice`. |
| **DEC-02** | **Sales Invoice Carries Summary Only** | Add a summary-only child table on `Sales Invoice` named **`Sales Invoice IPC Summary`**. | Holds only IPC number, period start/end, contract/project ref, gross certified value, VAT added, gross due incl. VAT, VAT withheld, 1% tax withholding, advance recovery summary, initial retention summary, final retention summary, other deductions/additions summary, tax treatment/reference, approved net payable, commercial approval metadata, and link to `IPC Contract Certificate` / `IPC Calculation`. |
| **DEC-03** | **Invoice Total Tie-Out** *(Amended per Provisional FD-07, 7 Dec 2026)* | **Option 1 gross tax-invoice bridge under `disable_rounded_total = 1`:** `Sales Invoice.grand_total` ties to approved Gross Due incl. VAT, and subtracting approved settlement deductions reconciles to cash due (`approved_net_payable`). *(Regime B working assumption pending licensed Egyptian tax advisor before live ETA submission.)* | Server validation on `Sales Invoice` `validate` / `before_submit` requires `disable_rounded_total = 1`, enforces `abs(grand_total - expected_gross_due_incl_vat) <= tolerance` (plus ex-VAT `net_total` & VAT checks when `prices_include_vat = 0`), and verifies `abs(grand_total - settlement_deductions - approved_net_payable) <= tolerance`. |
| **DEC-04** | **No Construction Detail on Invoice** | **Do not place BOQ Item, WBS/Stage, measurement, certification, deduction-formula, or adjustment rows on `Sales Invoice`.** | When `is_ipc_invoice = 1`, forbid `boq_item`, `boq_item_stage`, `boq_header`, `boq_structure`, and `is_progress_billing = 1` on `Sales Invoice Item` rows. All detail remains in linked `construction` DocTypes accessed by drill-down. |
| **DEC-05** | **Advance Recovery (Contract-Configured)** | **Advance recovery is contract-configured** (`15%` in the pilot example is **illustrative only**, not a fixed system rule). Treated explicitly as advance recovery, NOT a generic revenue discount. | Reduces cash payable and outstanding advance liability without reducing recognized contract revenue. Percentage, base, recovery ceiling, stop condition, tax interaction, and GL treatment are configured per `Advance Recovery Policy` and confirmed by Finance/Legal (`FD-01`, `FD-02`). |
| **DEC-06** | **Initial Retention (Contract-Configured)** | **Initial retention is a separate contract-configured withholding policy** (`5%` released at initial site completion is a **pilot example only**). | Percentage, calculation base, cap, release trigger/evidence, tax, and GL treatment are configured per `Retention Policy` (`Initial Retention`) and confirmed from the contract (`FD-03`, `FD-04`). |
| **DEC-07** | **Final Retention (Contract-Configured & Separate)** | **Final retention is a separate contract-configured withholding policy** (`5%` released one year after completion / defects-liability expiry is a **pilot example only**). | Initial and final retention **must remain strictly separate cumulative balances, policy records, summary components, and release events** — never merged into one combined bucket. |
| **DEC-08** | **Deductions Require a Separate Plan** | **Phase 2 builds only the manual-verified financial summary bridge and cumulative balance structure.** Do NOT build a generic automated deduction, tax, or GL engine in Phase 2. | Automated deduction formulas, tax sequencing, retention-release billing, and GL posting rules belong to the separate signed Deductions Plan (`deductions-financial-relationships-plan.md`). |
| **DEC-09** | **Negative IPC Net May Be Invoiced** | **A negative IPC net may be invoiced**, subject to explicit approval, linked correction/reversal evidence, reconciliation controls, and Finance-confirmed ERPNext Credit Note / e-invoice treatment. | Requires `Pending Reconciliation` multi-role sign-off and remains blocked on `Sales Invoice` unless `Contract Commercial Profile.negative_ipc_invoicing_enabled == 1` (gated on `[OPEN DECISION: FD-06]`). |
| **DEC-10** | **Commercial Approval Before Finance Invoicing** | **Commercial/Contracts approves the final IPC net payable before `Sales Invoice` submission. Finance creates the `Sales Invoice` manually** from the approved IPC. | **Zero automatic `Sales Invoice` generation in Release 1.** `Sales Invoice` submit is blocked unless linked `IPC Calculation.status == "Commercial Approved"`. |
| **DEC-11** | **`IPC-000` Opening Baseline** | **Create an approved and locked `IPC-000` opening baseline** before the first system-generated IPC (including explicit zero opening for new contracts). | Captures cumulative prior certified quantities/values, prior invoices, remaining advance balance, initial retention held, final retention held, other balances, and outstanding receivable. **`IPC-000` can never be invoiced.** |

### 1.2 Approved Architectural Decisions (`AD-01`–`AD-07`) `[APPROVED BUSINESS DECISION]`

| ID | Architectural Decision | Approved Specification |
|---|---|---|
| **AD-01** | **BOQ Item-Level Certification & Unified `IPC Calculation`** | Certify and value strictly at **`BOQ Item` level** (`1` line per eligible `BOQ Item`, including carried-forward and explicitly skipped/omitted items with prior certified balance). Remove all per-target Stage/Direct certification lines and remove band allocation across Direct/Staged quantities. Freeze Phase 1 WBS/Stage breakdown as a read-only supporting `IPC Measurement Snapshot` without shrinking Stage measured quantities (`350 measured → 330 certified → 20 Uncertified WIP`, next IPC opens at `330`). Rate bands remain cumulative at `BOQ Item` level. Use a unified `IPC Calculation` DocType for both `IPC-000` (`is_opening_baseline = 1`) and regular IPCs. |
| **AD-02** | **External Consultant Signs; ERP Records Evidence + Caller-Session Security** | No external consultant portal in Release 1. External consultant signs externally; an authorized internal user uploads the private signed `%PDF-` certificate (`SHA-256`, upload timestamp, uploader identity, immutable IPC link, file-access permission control) and records certified figures and differences. Uploaded PDF **never** auto-approves `Commercial Approved`; strict SoD is mandatory (`frappe.session.user` for handoff — never a privileged service identity; fail closed on incomplete visibility; extend `BROWSE_ROLES` only for explicitly authorized IPC roles). |
| **AD-03** | **`Contract Commercial Profile` & `IPC Financial Summary` Financial Bridge** | Add `Contract Commercial Profile` (1:1 extension of `BOQ Header`) holding Customer, Company, Currency, Contract Type, Rounding Policy, Tax Policy Reference, Advance Recovery Policy Reference, Initial Retention Policy Reference, Final Retention Policy Reference, IPC Numbering Policy, IPC Approval Policy, Effective Dates, and Approval State. Add `IPC Financial Summary` inside `IPC Calculation` using `Manual Verified Summary` mode: Commercial enters/approves deduction/retention/advance amounts while the system validates exact arithmetic and cumulative balances (`cumulative_prior_net_payable`, `cumulative_current_net_payable`). Automated formula/tax/GL engines remain deferred. |
| **AD-04** | **Contract-Driven Quantity Tolerance** | Replace any hardcoded "certify up to priced quantity" rule with a configurable **`Contract Quantity Tolerance Policy`** on `Contract Commercial Profile`. Evaluate certified quantity against tolerance policy, approved rate bands, approved scope, and provisional-rate authorization. Calculate and display separately per BOQ Item: tolerance reference qty, tolerance ceiling qty, certified cumulative qty, within-tolerance certifiable qty, beyond-tolerance exposure qty, value at contract rate, value requiring commercial decision, VO attention status, and applicable rate basis. Never auto-create a Variation Order; emit a non-blocking **`VO Attention Required`** commercial signal. Certification beyond tolerance requires explicit authorization via VO, revised-rate rule, or authorized provisional rate. |
| **AD-05** | **Flagship IPC Product Scope & Slice Sequence** | Include all 4 core commercial selling-point deliverables sequenced after the core engine: (1) Bilingual EN/AR RTL IPC Certificate Print Package (`مستخلص جاري`), (2) IPC Commercial Reconciliation Workbench, (3) Finance "Link Approved IPC" picker & live variance banner, and (4) IPC Register & Contract Financial Status Report. Sequence: **2A** Core IPC Engine → **2B** Bilingual Certificate & `Sales Invoice` Bridge → **2C** Commercial Reconciliation Workbench & Finance Picker → **2D** IPC Register & Financial Status Reporting + Pilot Acceptance. |
| **AD-06** | **Controlled Commercial Override & Owner IPC Reconciliation** | Because owner/consultant IPC formats vary across Egyptian contracts, the ERP calculates proposed entitlement (`system_calculated_value`) but never assumes ERP math overrides the owner's certificate. Preserve three values at BOQ Item and IPC level: `system_calculated_value` (internal audit baseline, never deleted), `owner_certified_value` (external certification), and `approved_value` (final Commercial-approved basis driving invoicing and next-IPC carry-forward). Variances require variance calculation, reason code, explanation, supporting evidence, and independent Commercial/Contracts approval before freezing. |
| **AD-07** | **Contract-Driven Deductions & Separate Financial Components** | Treat advance recovery, initial retention, final retention, insurance/social insurance, tax withholding, penalties/LDs, commercial adjustments, and other deductions/additions as separate contract-configured financial components — never merged into one generic deduction. Retain parallel component values: `system_calculated_amount`, `owner_certified_amount`, `approved_amount`, `variance_amount`, `variance_reason`, `supporting_evidence`, `approval_status`, `cumulative_previous_amount`, and `cumulative_current_amount`. The Commercial-approved owner amount carries the financial effect while ERP calculation remains visible for reconciliation. |

### 1.3 Non-Negotiable Architecture Guardrails `[APPROVED BUSINESS DECISION]`
This plan **explicitly forbids**: automatically generating `Sales Invoices` (`DEC-10`), automatically generating Variation Orders (`AD-04`), building a generic deduction formula or automated tax/GL engine (`DEC-08`), building an external consultant portal (`AD-02`), calling IPC handoff queries under a privileged service identity (`AD-02`), using binary `flt()` in financial certification (`AD-04`/`Section 14`), letting `Sales Invoice` become the source of truth for certified work (`DEC-04`), letting an uploaded consultant PDF bypass Commercial approval (`AD-02`), editing an approved IPC (`Section 11`), or overriding accepted measurements, QS acceptance history, approved revisions, rate bands, or consultant evidence.

---

## 2. End-to-End IPC Process Flow

IPC is not a standalone invoice screen; it is the commercial certification and financial-control hub connecting engineering execution to ERPNext receivables across **three strictly separated organizational layers** `[APPROVED BUSINESS DECISION]`:

| Layer | Accountable Owners | Authoritative Records | Business Effect |
|---|---|---|---|
| **1. Operational Measurement** | `Site Engineer` → `QS Engineer` | `Progress Measurement` (`Accepted`), `BOQ Item Stage` / `BOQ Item` rollups | Records and verifies physical progress on site; **creates zero payment entitlement**. |
| **2. Commercial Certification** | External `Consultant / Owner` (external sign-off) → `QS / Commercial` (evidence recording) → `Commercial / Contracts` (approval) | `IPC Calculation`, `IPC Calculation Item`, `IPC Financial Summary`, `IPC Measurement Snapshot`, `IPC Adjustment / Correction` | Determines certified quantities, reconciles owner overrides, locks cumulative financial balances, and authorizes **`approved_net_payable`**. |
| **3. Financial Invoicing** | `Finance` (`Accountant` / `Accounts Manager`) | ERPNext `Sales Invoice` + summary-only `Sales Invoice IPC Summary` (`1:1`) | Posts statutory receivable, taxes, and customer billing strictly equal to Commercial's `approved_net_payable`. |

```mermaid
flowchart TD
    SETUP["1. Contract Baseline: Locked BOQ Header + Contract Commercial Profile (1:1) + Tolerance/Advance/Retention Policies"]
    REV["2. Scope & Rates: BOQ Quantity Revision + boq_valuation.py (v2 Bands, Effective Dates)"]
    EXEC["3. Field Work & QS Gate: Progress Measurement + -1 Corrections -> Independent QS Acceptance"]
    OPEN["4. Opening Baseline: Approved & Locked IPC-000 (Zero for New Contract or Mid-Stream Opening)"]
    HANDOFF["5. Decimal Handoff Adapter: Caller Session Auth (No Service Escalation) + Exact Decimal Strings + PM/Line Manifest"]
    PREP["6. IPC Draft & System Calculation: BOQ Item Lines + Tolerance Evaluation + System Financial Summary"]
    CONS["7. External Consultant Sign-Off: Upload Private Signed PDF (SHA-256) + Record Owner Certified Values & Variances"]
    COMM["8. Commercial/Contracts Approval: Independent SoD Review of Overrides & Deductions -> Freeze IPC + BOQ Rollups"]
    FIN["9. Manual Finance Sales Invoice: Picker -> 1 Summary Row (Zero BOQ Detail) + active_ipc_lock + Total Tie-Out"]
    POST["10. Downstream Lifecycle: Bilingual Print (مستخلص جاري), IPC Register & AR Reconciliation, Linked Adjustments/Cancels"]

    SETUP --> HANDOFF
    REV --> HANDOFF
    EXEC --> HANDOFF
    OPEN --> PREP
    HANDOFF --> PREP
    PREP --> CONS
    CONS --> COMM
    COMM --> FIN
    FIN --> POST
```

### Opening vs. Consecutive Period Mechanics `[ARCHITECTURAL RECOMMENDATION]`
1. **Contract Onboarding (`IPC-000`, `DEC-11`):** Before `IPC-001` can be created, Commercial and Finance jointly lock `IPC-000` (`is_opening_baseline = 1`, `sequence_no = 0`).
   - For a **brand-new contract**, `IPC-000` records explicit `0.00` opening certified quantities, `0.00` certified values, and opening contract balances (`0.00` or initial advance received).
   - For a **live mid-stream contract**, Commercial and Finance reconcile `IPC-000` against the last signed certificate, prior invoices, remaining advance balance, cumulative initial retention held, cumulative final retention held, other balances, and outstanding AR. **`IPC-000` certified opening and Phase 1 measurement opening cutover (`is_system_opening`) describe distinct lifecycle quantities** (e.g., `330` certified vs. `350` measured) and must be reconciled separately without adding one to the other.
2. **Consecutive Periods (`IPC-001`, `IPC-002`, ...):**
   - Each period starts strictly after the previous approved IPC's cutoff/end and calls the Phase 2 Decimal Handoff Adapter under `frappe.session.user` as of `cutoff_date` (`23:59:59.999999` site timezone).
   - Period entitlement always computes from **cumulative current approved less cumulative prior approved**, carrying forward every previously certified BOQ Item (`AD-01`, `AD-06`) and updating running cumulative balances across every `IPC Financial Summary` component (`AD-03`, `AD-07`).

---

### 2.1 Owner-format pilot flow `[ARCHITECTURAL RECOMMENDATION]`

| Layer | Frozen inputs and output |
|---|---|
| **L2 · Site / QS execution** | Accepted execution at terminal execution node × location supplies cumulative measured quantity, completion and QS progress-deduction evidence. Commercial consumes the frozen snapshot. Authoring and rollup semantics await `FD-18`. |
| **L3 · Owner certificate** | One row per BOQ Item shows cumulative certified quantity and gross, progress deduction (`تعلية`), and cumulative net certified work. The period movement is current approved cumulative net less prior approved cumulative net. Group and discipline subtotals reconcile to the proposed certificate total. |
| **L4 · Contract / Finance** | Verify the applicable contract-level financial components against the confirmed calculation bases. Carry their balances independently and pass only the approved period net payable and typed summaries to the invoice. `FD-14` governs the bridge from L3. `DEC-08` governs the separate automation workstream. |

The review reports that `SA` and `TA` are separate BOQ Headers under one contract and share the owner certificate. The workbook also has `TB` sheets. Confirm each member header against the pilot contract exhibits (`FD-11`, `FD-17`). Project is a scope dimension. A certificate can aggregate only the selected headers for the same contract and period.

If `FD-17` is approved, preserve the per-header `IPC Calculation`, BOQ Item valuation, opening baseline and audit chain. Add a governed contract-period Owner Certificate with a contract-level financial profile and frozen membership. Amend `DEC-01` to one active Sales Invoice per approved Owner Certificate and `AD-03` to define the financial profile. The amendment must specify complete header coverage (including zero-movement members), compatible accounting identity and currency, unique active member allocation, cumulative openings, single application of contract deductions, whole-certificate permissions, and invoice lock/cancellation/reissue semantics. Reflect the approved design in §§4, 6, 8, 11–15 and 19–20 before building the multi-header pilot path.

## 3. Pilot Boundary

### 3.1 Pilot Objective `[ASSUMPTION — Pending Pilot Contract Selection FD-11]`
Deliver and prove the end-to-end commercial and financial IPC workflow on **one live Egyptian Government Direct Contract (`عقد مباشر`)** across Slices `2A`–`2D`, demonstrating that ERPNext `Sales Invoice` (financial document of record) and `construction` (`IPC Calculation` evidence layer) reproduce **two consecutive signed payment certificates** from locked indicative BOQ and accepted measurements through approved net payable and manual Finance invoices with `0.00` reconciliation variance.

### 3.2 Explicit In-Scope vs. Out-of-Scope Boundaries `[APPROVED BUSINESS DECISION]`

| In Scope for Phase 2 (Slices `2A`–`2D`) | Explicitly Out of Scope ("Do Not Build Yet") |
|---|---|
| `Contract Commercial Profile` (1:1 with `BOQ Header`) & contract-configured policy references (`Tolerance`, `Advance Recovery`, separate `Initial` & `Final` `Retention`). | **Generic Automated Deduction / Tax / GL Engine (`DEC-08`):** Automated percentage/base formulas, statutory tax/social-insurance sequencing, retention release billing, and GL journal automation belong to the separate Deductions Plan. |
| Unified `IPC Calculation` (`IPC-000` opening + `IPC-001+`), BOQ-Item-level certification (`AD-01`), Decimal & Evidence-Manifest Handoff Adapter, and frozen `IPC Measurement Snapshot`. | **Automatic `Sales Invoice` Generation (`DEC-10`):** Finance creates every `Sales Invoice` manually from an approved IPC. |
| External consultant signed private PDF evidence + SHA-256, multi-value reconciliation (`system` / `owner` / `approved`), controlled overrides (`AD-06`), and independent Commercial approval. | **Automatic Variation Order Creation (`AD-04`):** Exceeding tolerance raises `VO Attention Required` only; never auto-inserts a `Variation Order`. |
| `IPC Financial Summary` (`Manual Verified Summary` mode with exact arithmetic & cumulative balance tracking across separate financial components per `AD-03`/`AD-07`). | **External Consultant Portal Login (`AD-02`):** Consultants sign externally; internal staff record PDF and certified figures. |
| Summary-only `Sales Invoice` integration (`is_ipc_invoice = 1`, `Sales Invoice IPC Summary`, `active_ipc_lock UNIQUE`, deadlock-free locking, cancellation/reissue). | **WBS / Floor Cost Control & Earned-Value Cockpit (`Inc 5`):** Deferred until Finance closes 5-doc material (`MR/PO/PR/PI/SE`) GL tie-outs. |
| Legacy `BOQ Item Stage.certified_qty` lockout (`enable_ipc_certification`), `BOQ Item.quantity_certified` & `BOQ Header.total_certified_value` rollups. | **Subcontractor IPCs, Automated Retention Release Billing, & Multi-Currency Escalation Indexes:** Deferred to later phases. |
| Core selling-point UX & reporting (`AD-05`): Bilingual EN/AR RTL Print (`مستخلص جاري`), Commercial Reconciliation Workbench, Finance Picker & Variance Banner, and `IPC Register & Financial Status Report`. | **Auto-enabled Negative Net Posting (`DEC-09`):** Schema/workflow built, but `Sales Invoice` negative-net posting remains hard-blocked (`negative_ipc_invoicing_enabled = 0`) until Finance confirms `FD-06`/`FD-07`. |

---

## 4. Roles, Permissions, and Segregation of Duties

### 4.1 Role Inventory & `BROWSE_ROLES` Boundary `[FACT]` + `[ARCHITECTURAL RECOMMENDATION]`
- **Existing Seeded Construction Roles (`construction/install.py:1663-1675`) `[FACT]`:** `Construction Owner`, `Project Manager`, `Site Engineer`, `QS Engineer`, `Cost Database Maintainer`, plus ERPNext standard roles `Accountant`, `Accounts Manager`, `System Manager`, and `Read-Only`.
- **New Role `[ARCHITECTURAL RECOMMENDATION]`:** Seed **`Contracts Manager`** (Commercial/Contracts approver) via `seed_construction_roles()` in `install.py` so Commercial approval is cleanly separated from both field/QS preparation and Finance accounting, matching `DEC-10` and pilot question `Q-06`. (Until customer user assignment maps `Contracts Manager`, explicitly assigned `Construction Owner` may act only when not the preparer/uploader.)
- **`BROWSE_ROLES` Extension Rule (`[FACT]` + `[ARCHITECTURAL RECOMMENDATION]`):** Currently `BROWSE_ROLES` in `construction/services/execution_tree_rules.py:280-282` allows only `Site Engineer`, `QS Engineer`, `Project Manager`, `Construction Owner`, and `System Manager`. When preparing or reviewing an IPC, extend `BROWSE_ROLES` (or the IPC handoff authorization allowlist) **strictly** to include explicitly authorized IPC roles (`Contracts Manager`, plus `Accountant` / `Accounts Manager` for read-only IPC verification), **never** lowering Project/BOQ/Scope/WBS containment checks.

### 4.2 Role-to-Action & Segregation of Duties (SoD) Matrix `[ARCHITECTURAL RECOMMENDATION]`

| Action / Transition | Permitted Roles (Plus Project + `User Scope Context` + BOQ Read) | Mandatory Segregation of Duties (Zero `Administrator` Bypass) |
|---|---|---|
| **Configure / Amend `Contract Commercial Profile` & Policies** | `Contracts Manager`, `Construction Owner`, `Accounts Manager`, `System Manager` | Activation / Amendment approval requires Commercial (`Contracts Manager`/`Owner`) + Finance (`Accounts Manager`) review (`active_by != drafted_by`). |
| **Create / Edit / Refresh `Draft` IPC** | `QS Engineer`, `Project Manager`, `Contracts Manager` | Caller must hold complete BOQ/Project/WBS/PM read visibility (`frappe.session.user` — fail closed). Cross-user Draft editing within the same permitted project scope matches Phase 1 measurement policy while in `Draft` only. |
| **Submit IPC (`Draft → Submitted for Certification`)** | `QS Engineer`, `Project Manager`, `Contracts Manager` | Records `submitted_by`, `submitted_on`; freezes source snapshot, hash, and evidence manifest. |
| **Upload Owner Signed PDF & Record Consultant Values (`→ Consultant Signed — Pending Commercial Approval`)** | `QS Engineer`, `Project Manager`, `Contracts Manager` | Records `consultant_recorded_by`, upload timestamp, private `%PDF-` + `SHA-256`. **Never auto-approves `Commercial Approved`.** |
| **Enter Item/Summary Overrides** | `QS Engineer`, `Contracts Manager` | Any difference from `system_calculated` requires variance reason code, text explanation, and supporting evidence (`AD-06`, `AD-07`). |
| **Return to Draft / Reject Certificate** | `Contracts Manager`, `Construction Owner` (or `QS Engineer` for pre-approval return to Draft) | Mandatory reason; `actor != submitted_by` on Reject. Rejected IPCs are terminal and add `0`. |
| **Approve Final Net Payable (`→ Commercial Approved`)** | `Contracts Manager`, `Construction Owner` (explicitly authorized on Project) | **Hard non-bypass SoD:** `commercial_approver` MUST NOT equal `prepared_by` (if single preparer), `submitted_by`, OR `consultant_recorded_by` (and if item/net overrides exist, approver follows `[OPEN DECISION: FD-09]`). Applies identically to `Administrator`. |
| **Reconcile Negative Net (`Pending Reconciliation`)** | Joint stamps: `QS Engineer` + `Contracts Manager` + `Accounts Manager` | Independent QS + Commercial + Finance sign-offs required before `Commercial Approved` (`DEC-09`). |
| **Lock `IPC-000` Opening Baseline** | Joint sign-off: `Contracts Manager`/`Construction Owner` + `Accounts Manager` | Commercial approver MUST NOT equal Finance verifier (`finance_verified_by != commercial_approver`). |
| **Create / Submit / Cancel `Sales Invoice` (`1:1` IPC)** | `Accountant`, `Accounts Manager` (`Finance`) | **Hard SoD:** `finance_invoiced_by != commercial_approver` (`DEC-10`, applies to `Administrator` too). Commercial cannot submit `Sales Invoice`; Finance cannot modify `IPC Calculation` lines. |
| **Approve `IPC Adjustment / Correction` / Supersession** | `Contracts Manager` + `Accounts Manager` (if invoiced/financial impact) | `approver != creator`; preserves immutable original IPC. |

---

## 5. Five Quantity Authorities

Phase 2 permanently enforces **five distinct, independently governed quantity figures** per `BOQ Item` `[APPROVED BUSINESS DECISION]`:

| # | Quantity Authority | Authoritative Storage & Owner | Source Evidence | Mutation & Lifecycle Rule | Payment / Invoice Authority |
|---|---|---|---|---|---|
| **1** | **Tender / Original Quantity** (`original_qty`) | `BOQ Item.original_qty` + `Original Lock` revision (`Commercial`) | Signed Indicative Tender BOQ | **Immutable** once `BOQ Header` transitions `Frozen → Locked`. | **No** (contract baseline & tolerance/band reference only). |
| **2** | **Approved Drawing / Revised Quantity** (`drawing_revised_qty` / `current_revised_qty`) | `BOQ Item` projected from `BOQ Quantity Revision` (`Technical Office` scope + `Commercial` pricing) | Approved Drawing Revision, Consultant Instruction, Remeasurement, VO | Append-only revisions; decoupled `scope_status` vs. `pricing_status`; effective-dated. | **Scope & Rate Ceiling Only** (never pays unmeasured work). |
| **3** | **Planning Location Split** (`SUM(BOQ Item Stage.planned_qty)`) | `BOQ Item Stage.planned_qty` + `Stage Plan Revision` (`Planning`) | Internal WBS Takeoff & Floor Allocation | Atomic `Stage Plan Revision`; plan variance never blocks measurement or IPC. | **No** (operational WBS tracking only). |
| **4** | **Accepted Measured Quantity** (`quantity_executed`) | `Progress Measurement` (`status = Accepted`) → read-only rollups to Stage & Item (`Site → QS`) | Dated Site Sheets, Surveys, Pour Cards, Linked `-1` Adjustments | Append-only ledger; `qs_accepted_by != submitted_by`; strict `qs_accepted_on <= cutoff_end`. | **Submitted Basis Only** (feeds `submitted_cum_qty`; cannot authorize payment alone). |
| **5** | **Consultant-Certified Quantity** (`quantity_certified`) | `IPC Calculation Item.current_certified_cum_qty` (`Commercial Approved`) → atomic rollup to `BOQ Item.quantity_certified` (`Consultant/Owner → Commercial`) | External Signed Consultant Certificate PDF (`%PDF-` + `SHA-256`) + Commercial Approval | Sequential chain (`IPC-000 → IPC-001 → IPC-002`); permanently frozen once `Commercial Approved`. | **Yes — Sole Payment Basis** (drives certified value, summary balances, and `Sales Invoice` tie-out). |

### 5.1 Preserving the Item-Level `350 vs. 330` Rule & Skipped/Omitted Carry-Forward (`AD-01`) `[APPROVED BUSINESS DECISION]`

- **Worked WIP Example:** Suppose BOQ Item `CONC-01` has Stage `Floor-1 = 200 m³` and Stage `Floor-2 = 150 m³` accepted in Period 1 (`350 m³` total accepted measured) and the external consultant certifies **`330 m³`** at the `BOQ Item` level in `IPC-001`:
  1. `IPC-001` records `accepted_measured_cum_qty = 350`, `submitted_cum_qty = 350`, `current_certified_cum_qty = 330`, `uncertified_wip_qty = 20`.
  2. **`BOQ Item Stage.measured_executed_qty` stays `200` and `150` — NEVER proportionally reduced.** Stage/WBS quantities are frozen strictly as read-only supporting evidence inside `IPC Measurement Snapshot`.
  3. Rate bands evaluate strictly on `330 m³` at the `BOQ Item` level (`0` band splitting across Direct vs. Staged targets).
  4. In `IPC-002`, when cumulative accepted measured reaches `600 m³` and consultant certifies `580 m³`:
     - `prior_certified_cum_qty` opens strictly at **`330 m³`** (not `350 m³`).
     - Claim movement = `600 - 330 = +270 m³`; payable movement = `580 - 330 = +250 m³`; remaining `Uncertified WIP = 20 m³`; next IPC opens at **`580 m³`**.
- **Skipped & Post-Certification Omitted Items:** Every `BOQ Item` with `prior_certified_cum_qty > 0` OR `prior_approved_cum_value != 0` **must** appear on every subsequent IPC (`IPC-001+`) even if zero new site progress occurred in that period or if a subsequent drawing revision omitted the item to `0` (`current_certified_cum_qty = prior_certified_cum_qty`, `period = 0` unless an authorized negative adjustment is certified). This guarantees cumulative certified contract totals never silently lose prior certified items.

---

## 6. Contract Commercial Profile

`Contract Commercial Profile` (`[ARCHITECTURAL RECOMMENDATION]`, governed by `AD-03`, `AD-04`, `AD-07`) is a **1:1 extension of `BOQ Header`** holding all commercial, financial-reference, rounding, tolerance, and billing rules that `BOQ Header` currently lacks (`[FACT]` verified in `boq_header.json`).

### 6.1 Logical Schema: `Contract Commercial Profile`

| Fieldname | Fieldtype | Mandatory | Details & Validation Rules |
|---|---|---|---|
| `boq_header` | `Link → BOQ Header` | Yes (Unique) | Strict 1:1 unique link; `BOQ Header` must belong to `project`. |
| `project` | `Link → Project` | Yes | Auto-synced / validated against `BOQ Header.project`. |
| `company` | `Link → Company` | Yes | Validated against `Project.company` and `Sales Invoice.company`. |
| `customer` | `Link → Customer` | Yes (before Active) | Owner / Employer customer billed on `Sales Invoice`. |
| `currency` | `Link → Currency` | Yes | Contract billing currency (e.g., `EGP`); validated against `Sales Invoice.currency`. |
| `contract_type` | `Select` | Yes | Mirrors/validates contract regime (`Government Direct (Indicative BOQ) | Private Fixed BOQ | Re-measured Unit Price | Lump Sum`). |
| `rounding_precision` | `Int` | Yes | Currency decimal scale (e.g., `2` for EGP `[OPEN DECISION: FD-03/FD-07]`). |
| `rounding_mode` | `Select` | Yes | `ROUND_HALF_UP` (default) or contract-specified decimal rounding rule. |
| `rounding_tolerance` | `Float` | Yes | Maximum allowed `abs(Sales_Invoice_total - approved_net_payable)` (e.g., `0.00` or `0.01`, `[OPEN DECISION: FD-07]`). |
| `tax_policy_reference` | `Data / Link` | Yes (before Active) | Reference to contract tax/VAT/withholding rules & ERPNext tax template reference (`[OPEN DECISION: FD-05, FD-07]`). |
| `advance_recovery_policy_reference` | `Link → Advance Recovery Policy` | Conditional | Contract-configured advance recovery policy (`DEC-05`, `AD-03`). |
| `initial_retention_policy_reference` | `Link → Retention Policy` | Conditional | Contract-configured Initial Retention policy (`DEC-06`, `AD-03`). |
| `final_retention_policy_reference` | `Link → Retention Policy` | Conditional | Separate contract-configured Final Retention policy (`DEC-07`, `AD-03`). |
| `quantity_tolerance_policy` | `Link → Contract Quantity Tolerance Policy` | Yes (before Active) | Contract-driven increase/decrease tolerance and rate/provisional policy (`AD-04`). |
| `ipc_numbering_policy` | `Data / Select` | Yes | Prefix & sequence pattern (e.g., `IPC-{boq_header}-{###}` with `000` opening, `001`, `002`...). |
| `ipc_approval_policy` | `Link / Small Text` | Yes | Defines required approval tiers, override thresholds (`FD-09`), and mandatory attachment rules. |
| `deduction_calculation_mode` | `Select` | Yes | Locked to **`Manual Verified Summary`** in Phase 2 (`DEC-08`); future `Rule Driven` reserved for Deductions Plan. |
| `negative_ipc_invoicing_enabled` | `Check` | Yes | Default `0`; cannot be enabled until Finance confirms Credit Note / ETA e-invoice rules (`FD-06`, `FD-07`). |
| `effective_from` / `effective_to` | `Date` | `effective_from` Yes | Effective contractual window of this commercial profile version. |
| `approval_state` | `Select` | Yes | `Draft | Active | Amended`. Must be **`Active`** before submitting any non-opening `IPC Calculation`. Profile amendments require dual Commercial + Finance sign-off and never rewrite already-approved IPCs. |

### 6.2 Linked Contract-Configured Policy Records (`AD-03`, `AD-07`) `[ARCHITECTURAL RECOMMENDATION]`

*(Automated calculation formulas and GL engines remain excluded per `DEC-08`; these records capture contractual terms, ceilings, opening balances, and reference parameters without hardcoding `15%` or `5%`.)*

1. **`Advance Recovery Policy` (`DEC-05`, `FD-01`, `FD-02`):**
   - Fields: `commercial_profile`, `recovery_percentage`, `calculation_base` (`[OPEN DECISION: FD-01]`), `recovery_method`, `original_advance_amount`, `opening_recovered_amount` (tied to `IPC-000`), `remaining_advance_balance` (maintained monotonically as IPCs approve), `recovery_ceiling`, `stop_condition`, `tax_treatment`, `gl_treatment`, `approval_requirement`, `evidence_requirement`.
   - Phase 2 Enforcement: Validates that cumulative approved advance recovery does not exceed `recovery_ceiling` / `original_advance_amount` unless an authorized Finance-verified adjustment is provided; displays `system_calculated_amount` only when contract base is explicitly configured and verified, otherwise leaves Commercial/Finance `Manual Verified Summary` reconciliation authoritative.

2. **`Retention Policy` — Separate Records for `Initial Retention` (`DEC-06`) & `Final Retention` (`DEC-07`):**
   - Fields: `commercial_profile`, `retention_type` (`Initial Retention | Final Retention`), `percentage`, `calculation_base` (`[OPEN DECISION: FD-03]`), `withholding_method`, `maximum_withheld_amount`, `release_trigger` (e.g., Initial Completion Certificate vs. 1-Year Final Completion Certificate `[OPEN DECISION: FD-04]`), `release_evidence`, `release_method`, `tax_treatment`, `gl_treatment`, `approval_requirement`, `cumulative_balance`.
   - **Hard Invariant:** `Initial Retention` and `Final Retention` always reference two distinct `Retention Policy` rows, two distinct `IPC Financial Summary` component rows, and two distinct running cumulative balances.

---

## 7. Contract Quantity-Tolerance Policy

In compliance with **`AD-04`**, Phase 2 **explicitly replaces** any simplified rule that hardcodes "certify only up to priced quantity" with a **contract-driven quantity-tolerance model**. On Egyptian Government Direct contracts, quantities frequently vary within a contractual tolerance (commonly ±25%, though actual contractual limits remain `[OPEN DECISION: FD-10]`) at contract rates, while quantities beyond tolerance trigger formal Variation Order review, revised-rate rules, or explicitly authorized provisional rates.

### 7.1 Logical Schema: `Contract Quantity Tolerance Policy` `[ARCHITECTURAL RECOMMENDATION]`

| Fieldname | Fieldtype | Purpose & Governance Rule |
|---|---|---|
| `commercial_profile` | `Link → Contract Commercial Profile` | Parent contract commercial profile. |
| `increase_tolerance_pct` | `Percent` | Contractually allowed quantity increase % before triggering beyond-tolerance review (e.g., `25%` illustrative `[OPEN DECISION: FD-10]`). |
| `decrease_tolerance_pct` | `Percent` | Contractually allowed quantity decrease % before triggering quantity-reduction rate review (`[OPEN DECISION: FD-10]`). |
| `tolerance_reference_qty` | `Select` | Basis for tolerance denominator: `Original Tender Qty | Baseline Lock Qty | Revised Approved Qty` (`[OPEN DECISION: FD-10]`). |
| `rate_treatment_within_tolerance` | `Select` | e.g., `Contract Rate Unchanged | Banded Revision Engine` (governs how quantities inside `[floor, ceiling]` price). |
| `rate_treatment_beyond_tolerance` | `Select` | e.g., `Require Approved Revised Rate / VO | Allow Authorized Provisional Rate | Contract Rate Until Amended` (`[OPEN DECISION: FD-10]`). |
| `provisional_rate_authorization` | `Check` | Whether contract permits provisional-rate certification pending final commercial rate sign-off. |
| `provisional_rate_ceiling` | `Percent / Currency` | Maximum cap on provisional rate % or quantity/value exposure when authorized. |
| `vo_attention_threshold` | `Percent` | Threshold (often equal to `increase_tolerance_pct`) at which the item triggers a non-blocking **`VO Attention Required`** signal. |
| `effective_date` | `Date` | Effective date of this tolerance policy version. |

### 7.2 Per-Item Tolerance & Valuation Evaluation Engine `[ARCHITECTURAL RECOMMENDATION]`

For every `BOQ Item` evaluated on an `IPC Calculation`, the pure-Python Decimal engine (`construction/services/boq_valuation.py` + IPC valuation module) evaluates `current_certified_cum_qty` against: (1) `Contract Quantity Tolerance Policy`, (2) approved Phase 1 `rate_bands` (`quantity-value-bands/v2`), (3) effective approved scope (`effective_approved_qty`), and (4) provisional-rate authorization (if applicable).

**Mandatory Calculated & Displayed Fields per `IPC Calculation Item` (`AD-04`):**
- `tolerance_reference_qty`: Reference baseline quantity per policy (e.g., `original_qty`).
- `tolerance_ceiling_qty`: `tolerance_reference_qty * (1 + increase_tolerance_pct / 100)` (plus floor `tolerance_reference_qty * (1 - decrease_tolerance_pct / 100)` tracked for decrease variance alerts).
- `current_certified_cum_qty`: Proposed/owner/approved cumulative certified quantity.
- `within_tolerance_certifiable_qty`: `min(current_certified_cum_qty, tolerance_ceiling_qty)` (or up to approved revised scope where a formal `BOQ Quantity Revision` / VO already covers higher scope).
- `beyond_tolerance_exposure_qty`: `max(0, current_certified_cum_qty - effective_authorized_ceiling)` where `effective_authorized_ceiling` accounts for tolerance ceiling plus any formally approved `BOQ Quantity Revision` / VO quantity.
- `value_at_contract_rate`: Exact Decimal valuation of within-tolerance / contract-banded portion (`* factor`).
- `value_requiring_commercial_decision`: Monetary exposure of `beyond_tolerance_exposure_qty` (and/or unpriced/provisional portion) requiring explicit commercial authorization.
- `vo_attention_required` (`Check`) & `vo_attention_status` (`None | Within Tolerance | VO Attention Required | Covered by Approved VO/Revision | Decrease Beyond Tolerance`).
- `rate_basis_snapshot`: Applicable rate basis from `boq_valuation.py` (`Contract Rate Unchanged | Whole Quantity (Retroactive) | Excess Above Tender Qty | Excess Above Threshold | Prospective From Effective Qty`).

**Hard Governance Rules (`AD-04`):**
1. **Never Auto-Create a Variation Order:** When `current_certified_cum_qty` (or `accepted_measured_cum_qty`) crosses `vo_attention_threshold`, emit a prominent non-blocking **`VO Attention Required`** commercial signal on both `IPC Calculation Item` and the Workbench. Commercial/Technical Office decides separately whether to initiate a formal `Variation Order` / `BOQ Quantity Revision`.
2. **Gate Beyond-Tolerance Certification:** Beyond-tolerance quantities **cannot** be certified silently at an arbitrary rate. Certification of `beyond_tolerance_exposure_qty` requires explicit commercial backing in the snapshot: an approved `Variation Order` / `BOQ Quantity Revision` (`pricing_status = Commercially Approved`), an authorized revised-rate rule (`rate_treatment_beyond_tolerance`), OR an explicitly authorized provisional rate within `provisional_rate_ceiling` (subject to `AD-06` owner override controls if the owner forces an exceptional certification with signed evidence and approval).

### 7.3 Worked Contract-Driven Tolerance & Banded Valuation Examples (Illustrative Only) `[ARCHITECTURAL RECOMMENDATION]`

*(Assumes illustrative policy: `tolerance_reference = original_qty (100)`, `increase_tolerance_pct = +25% → ceiling = 125`, `decrease_tolerance_pct = -25% → floor = 75`, `contract_unit_price = 10.00 EGP`, `factor = 1`. Actual percentages are `[OPEN DECISION: FD-10]`.)*

| Scenario | Approved Revised Scope & Bands | Accepted Measured Cum | Certified Cum Target | Within-Tol Qty | Beyond-Tol Exposure | `VO Attention Required` | System Calculated Value (`EGP`) | Commercial Rule Applied |
|---|---|---|---|---:|---:|---|---:|---|
| **A. Overrun Within +25% Tolerance (No VO Yet)** | `original = 100`, `rate = 10` (no VO yet) | `120` | `120` | `120` | `0` | `No (Within Tolerance)` | **`1,200.00`** | Contract-configured `+25%` tolerance permits up to `125` at contract rate `10.00`. |
| **B. Overrun Beyond +25% Tolerance (No Approved Rate/Provisional)** | `original = 100`, `ceiling = 125` | `135` | `125` *(or `135` if authorized)* | `125` | `10` measured *(or certified if provisional)* | **`Yes — VO Attention Required`** | `1,250.00` (contract) + `100.00` exposure decision | `10` units beyond `125` blocked from payable unless covered by approved VO/revision or authorized provisional rate. |
| **C. Formal Revision `100 -> 140` (`Excess Above Tender`)** | `0–100 @ 10`, `100–140 @ 12` (`Commercially Approved`) | `130` | `130` | `130` *(covered by VO)* | `0` | `Covered by Approved VO/Revision` | **`1,360.00`** | `100*10 + 30*12 = 1,360.00`. Period delta over `IPC-001 (1,000.00)` = `+360.00`. |
| **D. Whole Quantity Retroactive `100 -> 130 @ 12`** | `0–130 @ 12` (`Commercially Approved`) | `130` | `130` | `130` | `0` | `Covered by Approved VO/Revision` | **`1,560.00`** | Period delta over `IPC-001 (1,000.00)` = **`+560.00`** (captures retroactive repricing on first 100). |
| **E. Linked `-1` Correction in Band 2** | `0–100 @ 10`, `100–140 @ 12` | `119` (was `120`) | `119` (was `120`) | `119` | `0` | `Covered` | **`1,228.00`** | `100*10 + 19*12 = 1,228.00`; period delta vs `1,240.00` = **`-12.00`**. |
| **F. `factor != 1` Precision Check** | `0–50 @ 10`, `factor = 0.3333` | `30` (was `10`) | `30` (was `10`) | `30` | `0` | `No` | `99.99` (prev `33.33`) | Period delta = `round(99.99) - round(33.33) = +66.66` (`0.00` drift). |

---

## 8. IPC Calculation Data Model

Phase 2 introduces a **unified `IPC Calculation` DocType** (`AD-01`) covering both `IPC-000` (`is_opening_baseline = 1`) and regular certificates (`IPC-001`, `IPC-002`, ...) strictly at **BOQ Item level** with read-only frozen WBS/Stage supporting snapshots.

### 8.1 `IPC Calculation` (Parent DocType) `[ARCHITECTURAL RECOMMENDATION]`

| Fieldname | Fieldtype | Mandatory | Mutability & Governance |
|---|---|---|---|
| `project` | `Link → Project` | Yes | Set on Draft; must match `BOQ Header.project` and `User Scope Context`. |
| `boq_header` | `Link → BOQ Header` | Yes | Must be `Locked`; triggers `Contract Commercial Profile` lookup. |
| `commercial_profile` | `Link → Contract Commercial Profile` | Yes | Must be `Active` before non-opening submission. |
| `ipc_number` | `Data` | Yes | Unique per `boq_header` (e.g., `IPC-000`, `IPC-001`, `IPC-002` per `ipc_numbering_policy`). |
| `sequence_no` | `Int` | Yes | `0` for `IPC-000`; strictly sequential `1, 2, 3...` across active chain (`Rejected`/`Superseded` excluded via active sequence guard). |
| `is_opening_baseline` | `Check` | Yes | `1` for `IPC-000`, `0` otherwise. Cannot be changed after creation; hard-blocked from invoicing (`DEC-11`). |
| `ipc_period_start` | `Date` | Yes | Must strictly follow `previous_approved_ipc.ipc_period_end` (or contract start for `IPC-001` / `IPC-000`). |
| `ipc_period_end` | `Date` | Yes | Period closing date (`>= ipc_period_start`). |
| `previous_approved_ipc` | `Link → IPC Calculation` | Conditional | Empty only for `IPC-000`; mandatory (`Commercial Approved` / `Opening Locked`) for every `IPC-001+`. |
| `cutoff_date` | `Date` | Conditional | Phase 1 handoff cutoff date (typically `ipc_period_end`; N/A or cutover date on `IPC-000`). |
| `cutoff_end_timestamp` | `Datetime` | Conditional | Exact `YYYY-MM-DD 23:59:59.999999` returned by handoff adapter. |
| `site_timezone` | `Data` | Conditional | Site timezone string (e.g., `Africa/Cairo`). |
| `observed_at` | `Datetime` | Conditional | Server observation timestamp when handoff query ran (freezes `late_activity` observation point). |
| `currency` | `Link → Currency` | Yes | Read-only from `Contract Commercial Profile`. |
| `company` | `Link → Company` | Yes | Read-only from `Contract Commercial Profile` / `Project`. |
| `customer` | `Link → Customer` | Yes | Read-only from `Contract Commercial Profile`. |
| `status` | `Select` | Yes | Server-controlled: `Draft | Submitted for Certification | Returned | Consultant Signed — Pending Commercial Approval | Pending Reconciliation | Commercial Approved | Opening Locked | Rejected | Superseded`. |
| `source_response_snapshot` | `Long Text (JSON)` | Conditional | Immutable JSON copy of exact Decimal Phase 1/2 handoff response + `late_activity` observed at submission. |
| `source_response_hash` | `Data` | Conditional | Canonical SHA-256 hex digest of `source_response_snapshot`. |
| `evidence_manifest_hash` | `Data` | Conditional | Canonical SHA-256 hex digest of included `Progress Measurement`, Line, Stage, Node, and Revision IDs. |
| `owner_ipc_reference` | `Data` | On Cert | External consultant/owner certificate reference number (e.g., `مستخلص جاري رقم 1`). |
| `owner_ipc_document` | `Attach` | On Cert | **Private `%PDF-` file** of signed owner/consultant certificate (`validate_private_pdf_attachment`). |
| `owner_ipc_document_hash` | `Data` | On Cert | Server-computed `SHA-256` digest of `owner_ipc_document` (`compute_file_sha256`). |
| `consultant_certified_date` | `Date` | On Cert | Date signed by external consultant/owner. |
| `system_calculated_net_payable` | `Currency` | Yes | Server-calculated Decimal net payable from `IPC Financial Summary` (`system_calculated_amount`). |
| `submitted_net_payable` | `Currency` | Yes | Frozen contractor submitted net claim at `Submitted for Certification`. |
| `owner_certified_net_payable` | `Currency` | On Cert | Total net payable certified on the external signed owner PDF (`owner_certified_amount`). |
| `approved_net_payable` | `Currency` | On Appr | Final Commercial-approved net payable driving `Sales Invoice` tie-out (`DEC-03`, `AD-06`). |
| `net_override_amount` | `Currency` | Read-only | `approved_net_payable - system_calculated_net_payable`. |
| `net_override_reason_code` | `Select / Link` | Conditional | Mandatory if `net_override_amount != 0` (`Consultant Disputed Qty | Rate Pending | Owner Deduction Format | Retention Adjustment | Rounding | Other`). |
| `net_override_reason` | `Small Text` | Conditional | Mandatory textual explanation when `net_override_amount != 0`. |
| `prepared_by` / `submitted_by` / `submitted_on` / `consultant_recorded_by` / `consultant_recorded_on` | `Link → User` / `Datetime` | Server | Server-populated actor & timestamp stamps enforcing non-bypass SoD (`AD-02`). |
| `commercial_approver` | `Link → User` | On Appr | Server-populated independent Commercial/Contracts approver. |
| `commercial_approval_time` | `Datetime` | On Appr | Server-populated approval timestamp. |
| `finance_verified_by` / `finance_verified_on` | `Link → User` / `Datetime` | Opening / Neg | Required on `IPC-000` (`Opening Locked`) and `Pending Reconciliation` (`DEC-09`, `DEC-11`). |
| `valuation_rule_version` / `approved_snapshot_sha256` | `Data` | On Appr | E.g., `ipc-valuation/v1` + canonical digest of approved items, summary, and PDF hash. |
| `linked_sales_invoice` | `Link → Sales Invoice` | Read-only | Back-link maintained atomically by `Sales Invoice` submit/cancel hooks (`DEC-01`, `DEC-10`). |
| `invoicing_status` | `Select` | Yes | Orthogonal state: `Not Applicable (Opening) | Pending Invoice | Draft Invoice Linked | Invoiced | Zero-Net Closed | Invoice Cancelled — Re-issue Required`. |
| `active_invoice_lock` | `Data` | Read-only | Mirrors active `Sales Invoice` name (`docstatus < 2`), cleared on cancel/trash. |
| `items` | `Table → IPC Calculation Item` | Yes | Exactly 1 row per eligible/carried-forward `BOQ Item` (`AD-01`). |
| `financial_summary` | `Table → IPC Financial Summary` | Yes | Typed Gross → Deductions/Retentions/Advance/Tax → Net Payable reconciliation (`AD-03`, `AD-07`). |
| `measurement_snapshots` | `Table → IPC Measurement Snapshot` | Conditional | Frozen read-only WBS/Stage/PM/Revision evidence manifest (`AD-01`). |
| `invoice_link_logs` | `Table → IPC Invoice Link Log` | Read-only | Append-only audit log of every Draft link, Submit, Cancel, and Re-issue. |

**Parent Constraints & DB Indexes:** Unique `(boq_header, ipc_number)`; active non-rejected/non-superseded sequence uniqueness per `(boq_header, sequence_no)`; at most **one open in-progress IPC** (`status IN ("Draft", "Submitted for Certification", "Returned", "Consultant Signed — Pending Commercial Approval", "Pending Reconciliation")`) per `boq_header`; indexes on `(boq_header, status)`, `(project, invoicing_status)`.

### 8.2 `IPC Calculation Item` (Child Table — Strictly BOQ-Item Level) `[ARCHITECTURAL RECOMMENDATION]`

*(One line per eligible BOQ Item, including carried-forward and explicitly skipped/omitted items with prior certified balances. Zero per-target Stage/Direct rows.)*

| Fieldname Group | Exact Required Fields | Notes & Arithmetic Rules |
|---|---|---|
| **Item Identity** | `boq_item`, `boq_structure`, `uom`, `factor`, `original_qty`, `drawing_revised_qty`, `planning_location_split_summary` | `planning_location_split_summary` is a read-only summary string of frozen WBS stages (e.g., `B1-F1: 200 / B1-F2: 150`), purely informational (`AD-01`). |
| **Quantities & WIP** | `accepted_measured_cum_qty`, `submitted_cum_qty`, `prior_certified_cum_qty`, `current_certified_cum_qty`, `uncertified_wip_qty` | `uncertified_wip_qty = max(0, accepted_measured_cum_qty - current_certified_cum_qty)`. `period_certified_qty = current_certified_cum_qty - prior_certified_cum_qty`. |
| **Contract Tolerance (`AD-04`)** | `tolerance_reference_qty`, `tolerance_ceiling_qty`, `within_tolerance_certifiable_qty`, `beyond_tolerance_exposure_qty`, `vo_attention_required`, `vo_attention_status`, `value_at_contract_rate`, `value_requiring_commercial_decision` | Evaluated against `Contract Quantity Tolerance Policy`, approved scope, and rate bands; triggers non-blocking `VO Attention Required` (never creates a VO). |
| **Rate Snapshot & Parallel Values (`AD-06`)** | `rate_basis_snapshot`, `rate_bands_snapshot` (JSON), `prior_approved_cum_value`, `system_calculated_value`, `submitted_value`, `owner_certified_value`, `approved_value`, `period_approved_value` | `system_calculated_value` = Decimal banded valuation at `accepted/submitted` basis (`* factor`). `owner_certified_value` = external certificate value. `approved_value` = final cumulative certified value driving `period_approved_value = approved_value - prior_approved_cum_value`. |
| **Override & D12 Audit** | `variance_qty` (`approved_cum_qty - system_cum_qty`), `variance_value` (`approved_value - system_calculated_value`), `override_reason_code`, `override_reason`, `supporting_evidence`, `override_approver`, `override_approval_time`, `negative_classification` (`None | Quantity Movement | Value Movement | Commercial Adjustment`) | Override fields mandatory whenever `variance_qty != 0` or `variance_value != 0`. Unique `(parent, boq_item)`. |

### 8.3 `IPC Measurement Snapshot` (Child Table — Read-Only Supporting Evidence) `[ARCHITECTURAL RECOMMENDATION]`

Stores the frozen WBS/Stage/Direct measurement evidence backing each BOQ Item without driving payment math (`AD-01`):
- Required fields per row / target manifest: `boq_item`, `boq_item_stage` (blank for direct un-staged item), `execution_breakdown_node_id`, `wbs_path_snapshot`, `stage_plan_status_snapshot`, `cum_accepted_qty`, `opening_balance_qty`, `late_accepted_qty`, **`progress_measurement_ids`** (JSON array), **`measurement_line_ids`** (JSON array), **`measurement_dates`** (JSON array), **`qs_acceptance_dates`** (JSON array), **`cutoff_date`**, **`rate_band_version`** (e.g., `quantity-value-bands/v2`), **`revision_ids`** (`BOQ Quantity Revision` & `Stage Plan Revision` IDs), **`source_response_hash`**, and **`evidence_manifest_hash`**.

---

### 8.4 Location and owner-format evidence `[ARCHITECTURAL RECOMMENDATION]`

- `BOQ Structure` is the contract breakdown. `Execution Breakdown Node` is the execution tree (WBS). `Location` is the physical execution unit or area. Use these terms in labels and the pilot glossary, preserving existing code identifiers subject to `FD-16`. Decide whether Location is flat or hierarchical and how it maps to existing execution nodes under `FD-21`.
- Subject to `FD-18`, record the effective QS progress-deduction percentage on accepted `Progress Measurement Line` evidence, with zero and missing distinguished and the governed latest-effective value resolved at cutoff. Freeze the accepted cumulative quantity, completion, note ratio, effective source line and location on the `IPC Measurement Snapshot`. A staged item uses stage targets. An un-staged item uses direct item targets. A stage or item rollup, if adopted, is read-only and derives from accepted evidence. Define how amendments, cancellations and late acceptance affect the effective note before enabling the rollup.
- Preserve one certificate row per BOQ Item. The proposed owner-format projection adds `unit_quantity`, `unit_count`, `contractual_total_qty`, `applicable_rate`, `contractual_total_value`, and individual gross, progress-deduction and net values for the system, owner and approved views. Per-unit pricing multiplies by the configured count. Aggregate pricing uses the stated BOQ total directly. Keep owner note numbers and manually entered measurement book/page references with the frozen item evidence. Report completion and variance in detail or audit views.

## 9. IPC Financial Summary and Dual-Value Override Model

### 9.1 `IPC Financial Summary` Schema (`AD-03`, `AD-06`, `AD-07`) `[ARCHITECTURAL RECOMMENDATION]`

Every `IPC Calculation` includes an `IPC Financial Summary` table enforcing typed financial separation (never one merged deduction bucket). Phase 2 runs in **`Manual Verified Summary`** mode: Commercial enters/verifies owner and approved summary amounts while the server validates exact arithmetic, running cumulative balances, and override audit completeness.

| Fieldname | Fieldtype | Description |
|---|---|---|
| `component_type` | `Select` | `Gross Certified Work (Original)` \| `Gross Certified Work (Variations)` \| `Gross Certified Value (Total)` \| `Advance Recovery` \| `Initial Retention` \| `Final Retention` \| `Insurance / Social Insurance` \| `Tax Withholding` \| `Penalty / Liquidated Damages` \| `Commercial Adjustment` \| `Other Deductions / Additions` \| `Tax Adjustment / Reference` \| `Approved Net Payable` |
| `system_calculated_amount` | `Currency` | ERP-calculated period figure (from `IPC Calculation Item` totals for Gross Work, or policy-derived reference where defined; read-only baseline, never deleted). |
| `owner_certified_amount` | `Currency` | Period amount shown on external signed owner/consultant IPC. |
| `approved_amount` | `Currency` | Final Commercial-approved period amount carrying the actual financial effect (`Sales Invoice` & carry-forward). |
| `variance_amount` | `Currency` | Read-only `approved_amount - system_calculated_amount` (and `owner_certified_amount - system_calculated_amount` surfaced in workbench). |
| `variance_reason_code` | `Select` | Mandatory when `variance_amount != 0`. |
| `variance_reason` | `Small Text` | Mandatory explanation whenever `variance_amount != 0`. |
| `supporting_evidence` | `Attach` | Private backup calculation sheet / authority memo when component diverges or uses manual adjustment. |
| `approval_status` | `Select` | `Pending | Verified | Approved | Rejected`. |
| `cumulative_previous_amount` | `Currency` | Read-only carried forward from `previous_approved_ipc.financial_summary.cumulative_current_amount` (or `IPC-000` opening balance). |
| `cumulative_current_amount` | `Currency` | `cumulative_previous_amount + approved_amount` (using signed direction for recoveries/withholdings/releases). |

Header also displays `cumulative_prior_net_payable` and `cumulative_current_net_payable` (`AD-03`).

### 9.2 Dual/Multi-Value Override Carry-Forward Principle (`AD-06`) `[APPROVED BUSINESS DECISION]`

A later IPC **always** opens from the prior IPC's **commercially effective `approved_value`** (never from `system_calculated_value` when the owner certified less/more), while retaining `system_calculated_value` permanently for internal audit and future claim recovery:

| Period | System Calculated Movement | Owner Certified / Approved | Cumulative Approved Carry-Forward | Internal Reference Preserved |
|---|---:|---:|---:|---|
| **`IPC-001`** | `3,500.00 EGP` | `3,300.00 EGP` | **`3,300.00 EGP`** | `system = 3,500.00` (variance `-200.00` documented with reason & evidence) |
| **`IPC-002`** | `+2,000.00 EGP` additional | `+1,800.00 EGP` | **`5,100.00 EGP`** (`3,300 + 1,800`) | Opens strictly from **`3,300.00`**; retains `system = +2,000.00` (cum `5,500.00`) |

### 9.3 Worked Financial Summary Walkthrough (`IPC-000 → IPC-001 → IPC-002`) `[ASSUMPTION — Illustrative Pilot Rates Only]`

*(Percentages shown — `15%` advance, `5%` initial retention, `5%` final retention, `14%` VAT — are **illustrative pilot examples only** per `DEC-05`/`DEC-06`/`DEC-07`; real bases, caps, and VAT sequence remain `[OPEN DECISION: FD-01–FD-05]`.)*

Assume Contract Advance = `300,000.00 EGP` (opening recovered `75,000.00 EGP` at `IPC-000`, remaining balance `225,000.00 EGP`):

| Financial Summary Component (`EGP`) | `IPC-000` (Opening Locked) | `IPC-001` Period Approved | `IPC-001` Cum Balance | `IPC-002` Period Approved | `IPC-002` Cum Balance |
|---|---:|---:|---:|---:|---:|
| **Gross Certified Work (Original + Variations)** | `500,000.00` | **`+400,000.00`** | `900,000.00` | **`+400,000.00`** | `1,300,000.00` |
| **Advance Recovery** *(15% pilot ex.)* | `(75,000.00)` | **`(60,000.00)`** | `(135,000.00)` *(Rem: `165k`)* | **`(60,000.00)`** | `(195,000.00)` *(Rem: `105k`)* |
| **Initial Retention** *(5% pilot ex., separate)* | `(25,000.00)` | **`(20,000.00)`** | `(45,000.00)` Held | **`(20,000.00)`** | `(65,000.00)` Held |
| **Final Retention** *(5% pilot ex., separate)* | `(25,000.00)` | **`(20,000.00)`** | `(45,000.00)` Held | **`(20,000.00)`** | `(65,000.00)` Held |
| **Insurance / Penalties / MOS / Other Summary** | `0.00` | **`(4,000.00)`** (Ins. ref) | `(4,000.00)` | **`+10,000.00`** (MOS ref) | `+6,000.00` |
| **Tax Adjustment / Reference** *(per `FD-05`)* | `—` | **`+56,000.00`** *(VAT ref)* | `+56,000.00` | **`+56,000.00`** *(VAT ref)* | `+112,000.00` |
| **`approved_net_payable` → `Sales Invoice` Total** | **Blocked (`IPC-000`)** | **`352,000.00`** | `—` | **`366,000.00`** | `—` |

---

### 9.4 Owner workbook replay and bottom-up reconciliation `[ARCHITECTURAL RECOMMENDATION]`

**Workbook evidence `[FACT]`.** In the supplied villa workbooks, `F = E × unit count` (72 in the template), `H = F × G`, `J = K − I`, `L = K × G`, `N = M × L`, and `P = L − N`. The December 3 check selected every civil row with numeric cached `L`, `N` and `P`. All 470 satisfied `P = L − N`, with no discrepancy. The earlier review reported 464 civil rows without specifying its full filter. `SA Civil!DK154:DK158` supports the executed/committee cap and quantity weighting, including `M = 49/71` for HDF floors. `SA ELRe!G83:G87` shows the electrical proxy `M = 1 − average execution`. `المستخلص مدني!M1012:P1013` shows a combined discipline total and subtracts the preceding cumulative total for the period movement. These are observations from layout, formulas and cached values.

**Method A · Owner-format replay.** Use `K = min(total executed quantity, committee quantity)` where the workbook specifies that cap. Use `L = K × owner unit rate`. Civil `M` is `Σ(executed quantity × effective note ratio) ÷ Σ(executed quantity)` using the pre-cap executed quantities. Electrical rows configured for the workbook proxy use `1 − the source average execution ratio`. With no executed quantity, the observed civil formula returns zero. Missing evidence stays visible as a reconciliation exception. Calculate `N = L × M`, `P = L − N`. Keep the workbook cap in the owner comparison path pending `FD-19`. System entitlement still applies `AD-04` and cumulative BOQ Item bands. A workbook’s single displayed rate cannot replace those bands.

**Method B · Bottom-up execution reference.** For each node × location with accepted quantity `q`, compute the gross reference `q × rate`, progress deduction `q × rate × note ratio`, and sum the net values. With a positive planned quantity, `q = planned quantity × completion ratio`. Use accepted quantity directly, including for reference rows with zero or missing planned quantity, and flag the undefined completion ratio. Any node rate in this analysis is a reference input. Certification bands stay at BOQ Item level (`AD-01`).

**Variances and carry-forward.** Record `P(A) − net(B)` and identify differences in cap, rate, note source or rounding. The methods reconcile on a common uncapped quantity basis with a uniform rate and quantity-weighted notes. A cap or different rates can produce a valid variance. Review the system/owner/approved gross, progress deduction and net side by side. Carry the prior approved cumulative values into the next period. The difference between current and prior approved cumulative net certified work feeds the proposed financial bridge. Finance and Commercial must settle `FD-14` before that amount can become a contract-component base. Issue the Sales Invoice from `approved_net_payable` under `DEC-03`.

| Verification case | Worked result |
|---|---|
| 72 villas × 140 m³ at 1,300, fully executed, no progress deduction | Gross and net are 13,104,000. Prior approved cumulative gross and net of 10,400,000 give a period net of 2,704,000. |
| Same case with a 10% note on 36 villas | `M = 5%`, deduction 655,200 and net 12,448,800 by both methods. |
| Same contract with 100 m³ executed per villa, 36 at a 10% note | Completion is 71.43%. Both methods yield 8,892,000 net. Deducting against planned value produces 8,704,800, understating net by 187,200. |
| Same partial execution with a 1,300 rate on the zero-note villas and 1,200 on the 10% group | At a gross of 9,000,000 a quantity-weighted reference deducts 450,000, yielding 8,550,000. Method B deducts 432,000, yielding 8,568,000. This is a rate-mix sensitivity. A single-rate workbook replay requires the actual owner rate. |
| Aggregate quantity 28,440 m³ at 40 | Contract total value is 1,137,600 directly. No location-count multiplier applies to this BOQ total. |
| Un-staged item or committee-capped item | A direct item target supplies execution evidence. With 110 executed, 100 committee quantity, one rate of 40 and zero notes, Method A shows 4,000 and Method B shows 4,400. System entitlement is evaluated independently under `AD-04`. |

## 10. Owner IPC Reconciliation Workflow

### 10.1 Commercial Lifecycle State Machine (`AD-02`, `AD-06`) `[ARCHITECTURAL RECOMMENDATION]`

```mermaid
stateDiagram-v2
    [*] --> Draft: "Create IPC (Period > Previous Approved)"
    Draft --> SubmittedForCertification: "Submit (Freeze Source Response + Evidence Manifest)"
    SubmittedForCertification --> Returned: "Return for Revision (Reason Required)"
    Returned --> Draft: "Re-open Draft (Refresh Snapshot Allowed)"
    SubmittedForCertification --> ConsultantSignedPendingCommercial: "Upload Private Signed PDF (SHA-256) + Record Owner Values"
    SubmittedForCertification --> Rejected: "Reject (Mandatory Reason; Adds 0)"
    ConsultantSignedPendingCommercial --> PendingReconciliation: "If Net < 0 or Policy Escalation"
    ConsultantSignedPendingCommercial --> CommercialApproved: "Independent Commercial Approval (Freeze Everything)"
    PendingReconciliation --> CommercialApproved: "QS + Commercial + Finance Reconciled"
    ConsultantSignedPendingCommercial --> Rejected: "Reject (Mandatory Reason; Adds 0)"
    CommercialApproved --> Superseded: "Governed Supersession Workflow Only"

    state "IPC-000 Opening Baseline" as Opening {
        [*] --> OpeningDraft: "is_opening_baseline = 1"
        OpeningDraft --> OpeningLocked: "Commercial + Finance Joint Lock (Never Invoiced)"
    }
```

*(Note: Once `Commercial Approved`, Finance invoicing lifecycle runs orthogonally via **`invoicing_status`** — `Pending Invoice → Draft Invoice Linked → Invoiced` or `Cancelled / Re-issue Required` — see Section 13.)*

### 10.2 External Consultant Evidence & Override Reconciliation Controls `[ARCHITECTURAL RECOMMENDATION]`
1. **No External Portal in Release 1 (`AD-02`):** External consultants/owners sign certificates outside ERPNext. Internal QS/Commercial staff upload the signed certificate and record line-by-line and financial-summary figures.
2. **Mandatory Private PDF Gate (`AD-02`):** Transitioning to `Consultant Signed — Pending Commercial Approval` hard-requires:
   - `owner_ipc_reference` and `consultant_certified_date`
   - `owner_ipc_document`: validated via `validate_private_pdf_attachment` (must be `is_private = 1`, valid `%PDF-` header, not hijacked from another BOQ/document) and hashed via `compute_file_sha256` into `owner_ipc_document_hash`
   - Automatic server capture of `consultant_recorded_by` and `consultant_recorded_on`
3. **Zero Auto-Approval Rule (`AD-02`):** Uploading `owner_ipc_document` and entering `owner_certified_value` **never** transitions an IPC to `Commercial Approved`. Independent Commercial/Contracts approval (`commercial_approver != consultant_recorded_by` and `!= submitted_by`) is mandatory on every IPC.
4. **Controlled Override Reconciliation (`AD-06`, `AD-07`):** Whenever `owner_certified_value != system_calculated_value` OR `approved_value != system_calculated_value` (at BOQ Item, Financial Summary component, or Net Payable level):
   - System retains `system_calculated_*` untouched, displays `variance_*`, requires `override_reason_code` + `override_reason` + private `supporting_evidence` (typically `owner_ipc_document` or addendum), records `override_approver` + `override_approval_time`, and freezes all parallel columns on approval.
   - Owner IPC format variations and exact override threshold matrix remain `[OPEN DECISION: FD-08, FD-09]`.

> **`FD-11` amendment (2026-12-08, Owner-confirmed `FD11-REV-01`–`FD11-REV-09`):** `FD-11` closure no longer requires two genuine externally signed Owner/Consultant certificates. The replay is a **mid-contract cutover** using `IPC-000` opening balances followed by two consecutive internally prepared, Owner-certified, and commercially approved IPCs (`IPC-001`, `IPC-002`). External signed certificates remain optional evidence/reference attachments. The private-PDF gate above still governs any externally signed evidence that is supplied, but `FD-11` additionally requires a non-PDF Owner-certification path because the Owner/Consultant may record or edit certified quantity and net value per BOQ Item under `AD-06`. No other `DEC-*`/`AD-*` decision changes. Verified gaps, workflow mapping, the revised acceptance checklist, and the test plan are in the [FD-11 verification report](FD11_OWNER_CERTIFICATION_REVISION_VERIFICATION_2026-12-08.md); the Owner-confirmed brief is the 2026-12-08 session handoff.

---

## 11. IPC Locking, Adjustment, Correction, and Supersession

### 11.1 Permanent Immutability Upon `Commercial Approved` `[APPROVED BUSINESS DECISION]`
When `IPC Calculation` enters **`Commercial Approved`** (or **`Opening Locked`** for `IPC-000`), the server permanently freezes:
- All `IPC Calculation Item` rows (quantities, tolerance snapshots, rate bands, `system_calculated_value`, `owner_certified_value`, `approved_value`, override reasons),
- All `IPC Financial Summary` rows and cumulative running balances,
- `approved_net_payable`, `approved_snapshot_sha256`, `source_response_snapshot`, and `IPC Measurement Snapshot`,
- `owner_ipc_document`, `owner_ipc_document_hash`, `commercial_approver`, and `commercial_approval_time`,
- `BOQ Item.quantity_certified` and `BOQ Header.total_certified_value` rollups.

Ordinary edits, deletions (`on_trash` blocked), and retroactive mutations via Desk, REST (`/api/resource`), or client scripts are **hard-blocked**.

### 11.2 Governed Change & Correction Paths `[ARCHITECTURAL RECOMMENDATION]`

| Post-Approval Scenario | Forbidden Action | Governed Response |
|---|---|---|
| **Owner reduces a line value or quantity in next period** | Editing prior approved IPC | Record as a D12-classified **negative commercial movement** in the next sequential IPC (`IPC-002`), preserving prior IPC untouched. |
| **Owner/Consultant corrects a previously approved IPC after freeze** | Unlocking/editing the approved IPC | Create a linked **`IPC Adjustment / Correction`** record referencing `original_ipc_calculation`. |
| **Owner reverses a previously certified item** | Deleting item row or mutating prior IPC | Create linked negative `IPC Adjustment / Correction` (or classified movement in next IPC) with reason & signed evidence. |
| **Owner changes advance recovery, retention, or other deduction retroactively** | Overwriting prior `IPC Financial Summary` | Create linked financial adjustment in **`IPC Adjustment / Correction`** (or next IPC adjustment line). |
| **Finance cancels a `Sales Invoice` before payment** | Cancelling or unlocking Commercial IPC | `Sales Invoice.on_cancel` clears `active_ipc_lock` (`NULL`), sets `invoicing_status = "Invoice Cancelled — Re-issue Required"`, logs audit row, and **preserves `Commercial Approved` 100% intact**. |
| **Owner re-issues an entire replacement certificate for a period** | Overwriting `IPC-001` in place | Execute governed **Supersession** (`original.status → Superseded`, replacement linked via `supersedes_ipc`, requiring Commercial + Finance authorization; blocked if active uncancelled `Sales Invoice` exists until Finance cancels/adjusts it). |

**Carry-Forward Invariant:** The next sequential IPC **always** opens from the **latest commercially effective cumulative approved balance** (latest `Commercial Approved` IPC + any subsequent approved `IPC Adjustment / Correction` net effects), never from a mutated historical IPC.

### 11.3 Logical Schema: `IPC Adjustment / Correction` `[ARCHITECTURAL RECOMMENDATION]`

| Fieldname | Fieldtype | Description & Constraints |
|---|---|---|
| `original_ipc_calculation` | `Link → IPC Calculation` | Must be `Commercial Approved` (`is_opening_baseline = 0` or governed opening correction with Finance+Commercial lock). |
| `boq_header` / `project` | `Link` | Read-only from original IPC; used for locking and permissions. |
| `adjustment_type` | `Select` | `Item Qty/Value Correction | Financial Deduction/Retention Adjustment | Item Reversal | Full Certificate Supersession`. |
| `reason` | `Small Text` | Mandatory audit explanation. |
| `supporting_evidence` | `Attach` | Mandatory private `%PDF-` + `SHA-256` authorizing the correction/reversal. |
| `affected_boq_items` | `Table` (child) | Per-item table capturing `boq_item`, **`prior_approved_values`** (qty & value), **`adjusted_values`** (new cumulative/delta), and **`variance`**. |
| `prior_approved_values` | `Currency / JSON` | Parent summary snapshot of prior net/gross before adjustment. |
| `adjusted_values` | `Currency / JSON` | Resulting adjusted cumulative/net figures. |
| `variance` | `Currency` | Exact Decimal net financial delta (`adjusted - prior`). |
| `approval_metadata` | Fields (`status`, `prepared_by`, `commercial_approver`, `commercial_approval_time`, `finance_verified_by`) | Independent SoD approval (`approver != prepared_by`; Finance stamp mandatory if `financial_effect != 0` or original IPC was already invoiced). |
| `financial_effect` | `Select` | `Carry Into Next IPC | Issue Supplementary/Credit Invoice | Supersede Prior Unsettled Invoice`. |
| `linked_sales_invoice_or_credit_note` | `Link → Sales Invoice` | Optional 1:1 link if adjustment posts directly as supplementary `Sales Invoice` or Credit Note (`FD-06`), validated by `Sales Invoice` hooks. |


---

## 12. Sales Invoice Summary-Only Integration

ERPNext **`Sales Invoice`** remains the financial document of record (`DEC-10`); `construction` remains the commercial and engineering evidence layer (`DEC-04`). **`Sales Invoice` must never become the source of truth for certified construction work.**

### 12.1 Field Collision Resolution (`[FACT]` + `[ARCHITECTURAL RECOMMENDATION]`)
- **Verified Codebase Collision Risk (`[FACT]`):** `construction/install.py:319-332`, `construction/services/boq_scope_registry.py:28`, and `construction/public/js/boq_filters.js:300` already define **`is_progress_billing`** on **`Sales Invoice Item` (child row)** to gate item-level BOQ attribution fields (`boq_header`, `boq_structure`, `boq_item`, `boq_item_stage`).
- **Architectural Rule:** **Do NOT reuse `Sales Invoice Item.is_progress_billing` as the IPC invoice gate.** Add distinct parent-level custom fields on **`Sales Invoice`**:
  - `is_ipc_invoice` (`Check`, default `0`, parent field)
  - `ipc_summary` (`Table → Sales Invoice IPC Summary`, visible when `is_ipc_invoice == 1`)
  - `active_ipc_lock` (`Data`, hidden, `read_only: 1`, `no_copy: 1`, MariaDB **`unique: 1`**)
- Existing non-IPC `Sales Invoice` documents (`is_ipc_invoice == 0`) remain 100% unaffected.

### 12.2 Proposed Child Table: `Sales Invoice IPC Summary` (`DEC-02`) `[ARCHITECTURAL RECOMMENDATION]`

Added as Custom Field `ipc_summary` on `Sales Invoice` (`depends_on = "eval:doc.is_ipc_invoice == 1"`):

| Fieldname | Fieldtype | Mandatory | Editability & Source | Purpose |
|---|---|---|---|---|
| `ipc_calculation` | `Link → IPC Calculation` | Yes | Selected via Finance Picker (only `Commercial Approved`, `is_opening_baseline = 0`) | 1:1 authoritative link to commercial & measurement evidence (`DEC-01`). |
| `ipc_number` | `Data` | Yes | Auto-fetched read-only | Sequential IPC identifier (`IPC-001`, `IPC-002`; never `IPC-000`). |
| `ipc_period_start` | `Date` | Yes | Auto-fetched read-only | Certificate period start date. |
| `ipc_period_end` | `Date` | Yes | Auto-fetched read-only | Certificate period end / cutoff date. |
| `boq_header` | `Link → BOQ Header` | Yes | Auto-fetched read-only | Contract / BOQ reference. |
| `project` | `Link → Project` | Yes | Auto-fetched read-only | Must equal `Sales Invoice.project`. |
| `gross_certified_value` | `Currency` | Yes | Auto-fetched read-only | Approved current-period gross certified work (`Original + Variations`). |
| `advance_recovery_summary` | `Currency` | No | Auto-fetched read-only | Contract-configured advance recovery applied in this IPC (`DEC-05`, `AD-07`). |
| `initial_retention_summary` | `Currency` | No | Auto-fetched read-only | Separate initial retention movement in this IPC (`DEC-06`, `AD-07`). |
| `final_retention_summary` | `Currency` | No | Auto-fetched read-only | Separate final retention movement in this IPC (`DEC-07`, `AD-07`). |
| `other_deductions_additions_summary` | `Currency` | No | Auto-fetched read-only | Net summary of insurance, penalties, MOS, withholding, or commercial adjustments. |
| `tax_treatment_reference` | `Data` | Yes | Auto-fetched read-only | Explicit reference to contract tax policy / template (`FD-05`, `FD-07`). |
| `approved_net_payable` | `Currency` | Yes | Auto-fetched read-only | Commercial-approved final net payable (`DEC-03`, `AD-06`). |
| `commercial_approval_status` | `Data` | Yes | Auto-fetched read-only | Must equal `Commercial Approved` on save and submit (`DEC-10`). |
| `commercial_approved_by` | `Link → User` | Yes | Auto-fetched read-only | Traceability of independent Commercial approver (`DEC-10`). |
| `approved_snapshot_sha256` | `Data` | Yes | Auto-fetched read-only (hidden) | Server re-verifies against `IPC Calculation.approved_snapshot_sha256` to prevent stale or tampered links. |

### 12.3 Mandatory Server Validation Rules When `is_ipc_invoice == 1` `[ARCHITECTURAL RECOMMENDATION]`

Every validation runs server-side across Desk, REST, and programmatic saves whenever `doc.is_ipc_invoice == 1` OR `len(doc.ipc_summary or []) > 0`:
1. **Strict 1:1 Cardinality (`DEC-01`):** `len(doc.ipc_summary)` MUST equal **`1`**. Reject `0` rows, `>= 2` rows, or any `IPC Calculation` with `is_opening_baseline == 1` (`IPC-000`, `DEC-11`).
2. **Summary-Only / Zero Construction Detail (`DEC-04`):** Hard-block save/submit if **any** `Sales Invoice Item` row contains `boq_item`, `boq_item_stage`, `boq_header`, `boq_structure`, or `is_progress_billing == 1`. Also block any attempt to add IPC invoices into `boq_transaction_validation` item rows.
3. **Commercial Approval & Integrity Prerequisite (`DEC-10`):** Server re-fetches `IPC Calculation` under row lock and requires `status == "Commercial Approved"` AND matching `approved_snapshot_sha256` AND `invoicing_status IN ("Pending Invoice", "Draft Invoice Linked", "Invoice Cancelled — Re-issue Required")`.
4. **Invoice Total Tie-Out (`DEC-03`):** Enforce `abs(Decimal(invoice_tie_out_total) - Decimal(ipc.approved_net_payable)) <= Decimal(profile.rounding_tolerance)`. Exact comparison field (`grand_total`, `rounded_total`, or `net_total`), rounding tolerance, and tax/GL account blueprint remain **`[OPEN DECISION: FD-07]`**.
5. **Master-Data Consistency:** `Sales Invoice.project`, `Sales Invoice.company`, `Sales Invoice.currency`, and `Sales Invoice.customer` MUST match `IPC Calculation` / `Contract Commercial Profile`.
6. **Negative-Net Policy Gate (`DEC-09`):** If `approved_net_payable < 0`, hard-block save/submit unless `Contract Commercial Profile.negative_ipc_invoicing_enabled == 1` AND the document matches Finance's confirmed Credit Note / adjustment mode (`[OPEN DECISION: FD-06, FD-07]`).
7. **Accounting Dimension Compatibility (`[FACT]` + `[OPEN DECISION: FD-07]`):** Because `construction/install.py:240-262` deploys `BOQ Item` as an ERPNext `Accounting Dimension`, Slice `2B` must verify on `v16.localhost` that summary-only `Sales Invoice Item` / `GL Entry` income lines do not fail mandatory-dimension checks when `is_ipc_invoice == 1` (since `DEC-04` forbids `boq_item` on `Sales Invoice Item`).

---

## 13. Invoice Lifecycle, Locking, Cancellation, and Reissue

### 13.1 Required `Sales Invoice` Hooks (`construction/hooks.py`) `[ARCHITECTURAL RECOMMENDATION]`
Extend `doc_events["Sales Invoice"]` (currently `validate`-only at `construction/hooks.py:313`) to cover the full lifecycle:
- `validate` — Validate rules in Section 12.3, sync read-only `Sales Invoice IPC Summary` values from DB (ignoring client tampering), set `active_ipc_lock = ipc_calculation` (if Draft/new) after confirming no competing active invoice holds that lock, and log `Draft Invoice Linked` if newly linked.
- `before_submit` — Re-acquire `tabIPC Calculation FOR UPDATE NOWAIT`, re-verify `Commercial Approved`, `approved_snapshot_sha256`, `approved_net_payable` tie-out, `finance_invoiced_by != commercial_approver` SoD, and `active_ipc_lock` uniqueness.
- `on_submit` — Atomically set `IPC Calculation.linked_sales_invoice = doc.name`, `active_invoice_lock = doc.name`, `invoicing_status = "Invoiced"`, and append `"Submitted"` row to `IPC Invoice Link Audit`.
- `on_cancel` — Require non-empty Finance cancellation reason (`ipc_cancellation_reason` / comment); atomically set `Sales Invoice.active_ipc_lock = NULL`, clear `IPC Calculation.linked_sales_invoice = NULL` & `active_invoice_lock = NULL`, set `IPC Calculation.invoicing_status = "Invoice Cancelled — Re-issue Required"`, and append `"Cancelled"` row to `IPC Invoice Link Audit` — **preserving `IPC Calculation.status == "Commercial Approved"` untouched**.
- `on_trash` — If a Draft `Sales Invoice` linked to an IPC is deleted, atomically clear `active_ipc_lock`, revert `invoicing_status` (`"Pending Invoice"` or `"Invoice Cancelled — Re-issue Required"` based on prior history), and append `"Unlinked (Draft Deleted)"` row to `IPC Invoice Link Audit`.

### 13.2 Nullable `active_ipc_lock` MariaDB `UNIQUE` Index Mechanics `[ARCHITECTURAL RECOMMENDATION]`
- **Database Enforcement:** On `tabSales Invoice`, `active_ipc_lock` (`VARCHAR(140) NULL`) carries a MariaDB **`UNIQUE` index** (`uq_si_active_ipc_lock`).
- **How It Works:**
  - Active Draft or Submitted `Sales Invoice` (`docstatus < 2`) sets `active_ipc_lock = <ipc_calculation_name>`. Any simultaneous attempt by a second user/request to save or submit a second invoice for the same IPC hits either `tabIPC Calculation FOR UPDATE NOWAIT` or `DuplicateEntryError` on `uq_si_active_ipc_lock` and rolls back cleanly.
  - Cancelled `Sales Invoice` (`docstatus == 2`) sets `active_ipc_lock = NULL`. MariaDB allows unlimited `NULL` rows in a `UNIQUE` column, so historical cancelled invoices stay permanently preserved for audit while allowing Finance to re-issue one valid replacement `Sales Invoice`.
  - `no_copy: 1` ensures Frappe `Amend` or `Duplicate` starts clean and re-runs `validate` against `IPC Calculation` before acquiring the lock.

### 13.3 Deadlock-Free Canonical Lock Order & Failure Atomicity `[ARCHITECTURAL RECOMMENDATION]`

Frappe locks `tabSales Invoice` natively before invoking submit/cancel hooks. Acquiring `tabBOQ Header` locks inside `Sales Invoice` hooks would invert lock order against BOQ/Measurement writers (`tabBOQ Header → tabIPC Calculation`) and trigger MariaDB deadlocks.

| Execution Path | Canonical Lock Order (Single Direction) | Deadlock & Atomicity Guarantee |
|---|---|---|
| **IPC Prepare / Submit / Record Owner Cert / Commercial Approve / Adjust** | 1. `tabBOQ Header` (`FOR UPDATE NOWAIT`)<br>2. `tabIPC Calculation` (`ORDER BY sequence_no ASC FOR UPDATE NOWAIT`)<br>3. `tabBOQ Item` (`ORDER BY name ASC FOR UPDATE NOWAIT`, rollup only) | Matches Phase 1 (`boq_transactions.py:40-56`). Serializes competing IPC transitions for a contract, re-reads latest approved baseline under lock, and aborts partial commits on lock contention via `current_boq_sql` `before_commit` guard. |
| **`Sales Invoice` `validate` / `before_submit` / `on_submit` / `on_cancel` / `on_trash`** | 1. `tabSales Invoice` *(Frappe native row lock)*<br>2. **`tabIPC Calculation` (`FOR UPDATE NOWAIT`) ONLY** — **NEVER lock `tabBOQ Header` after `tabSales Invoice`!** | `Commercial Approved` IPCs are permanently immutable (`BOQ Header` writes cannot change approved IPC amounts). Eliminates all lock-order cycles with BOQ/Measurement writers while guaranteeing 1:1 invoice serialization. |

- **Idempotency & Retries:** Repeated identical server calls (e.g., submitting an already `Commercial Approved` IPC via retry, or `on_submit` already recorded for the exact `Sales Invoice`) return idempotently; conflicting retries or stale snapshot hashes abort cleanly with a reload prompt.
- **Server `ContextVar` Guards:** Protected fields (`BOQ Item.quantity_certified`, `BOQ Header.total_certified_value`, `IPC Calculation.status`, `linked_sales_invoice`, `invoicing_status`, `active_invoice_lock`) may only be mutated inside governed `ContextVar`-guarded service transitions.

---

## 14. Decimal Precision and Evidence Manifest

### 14.1 Zero Binary Floating-Point Rule (`AD-02` / `IPC_CONTEXT_HANDOFF.md §7`) `[APPROVED BUSINESS DECISION]`
- **Strict Prohibition:** Never use binary float `flt()` for financial certification quantities, rates, bands, certified values, deductions, cumulative balances, tolerances, or SHA-256 digests.
- **Exact `Decimal` Arithmetic:** All valuation, rounding, summary arithmetic, and tie-out checks run using Python `decimal.Decimal` with contract-configured `rounding_precision` and `rounding_mode` (default `2` decimals, `ROUND_HALF_UP`, configurable via `Contract Commercial Profile`).
- **Currency Quantization Reconciliation:** Resolve the gap between Phase 1 `boq_valuation.py:42` (`DEFAULT_VALUE_PRECISION = 6`) and certificate currency settlement (`2` decimals):
  1. Compute exact cumulative Decimal value for each line, then quantize cumulative line value to currency precision: `q_cum = round_curr(cum_val)`.
  2. Compute line period movement strictly from quantized cumulative totals: `period_approved_value = q_cum - prev_q_cum` (zero cumulative cent drift across periods!).
  3. Compute header Gross Certified Total as exact sum of quantized line movements: `header_period_gross == SUM(line.period_approved_value)` (`0.00` discrepancy guaranteed).

### 14.2 Phase 2 Decimal & Evidence-Manifest Handoff Adapter `[ARCHITECTURAL RECOMMENDATION]`
Because Phase 1's `get_accepted_progress_as_of` casts numbers via `flt()` and omits the PM/Line ID manifest and contract master context (`[FACT]`, Section 0), Slice `2A` adds an internal server adapter (`get_ipc_handoff_snapshot`) wrapping the Phase 1 query logic without breaking existing Phase 1 API callers:
- **Exact Inputs & Cutoff Semantics:** Uses `period_cutoff_date` (`23:59:59.999999` in `site_timezone`), strictly matching Phase 1's accepted-cutoff semantics (settling `Q-05` strictly: acceptances after `cutoff_end_timestamp` stay in `late_activity` with `observed_at` and enter the next period only).
- **Required Returned Payload Fields:**
  - Exact `Decimal` strings (never binary floats) for all quantities, rates, factors, and `rate_bands`
  - Complete **`included_pm_ids`** (`Progress Measurement` IDs) and **`included_pm_line_ids`** (`Progress Measurement Line` IDs) with `measurement_dates` and `qs_acceptance_dates`
  - Included `BOQ Item Stage` IDs, `Execution Breakdown Node` IDs, historical `wbs_paths`, and `revision_ids` (`BOQ Quantity Revision` & `Stage Plan Revision`)
  - `rate_band_version` (`quantity-value-bands/v2` or `v1`), `cutoff_date`, `cutoff_end_timestamp`, `site_timezone`, `observed_at`
  - `company`, `currency`, `customer`, and contract context from `Contract Commercial Profile`
  - `is_complete_boq_handoff`, `pre_opening_history_unavailable`, and frozen `late_activity` list as of `observed_at`
  - Deterministic canonical SHA-256 **`source_response_hash`** and **`evidence_manifest_hash`** (`json.dumps(..., sort_keys=True, separators=(",", ":"))`).
- **Immutability:** `IPC Calculation` freezes the exact `source_response_snapshot`, `source_response_hash`, `evidence_manifest_hash`, `observed_at`, and `IPC Measurement Snapshot` on `Submitted for Certification` (editable/refreshable ONLY while `Draft`). Later measurements, `-1` corrections, repricing, stage moves, or WBS renames never alter frozen IPC snapshots.

---

## 15. Security and Permission Model

1. **Strict Caller-Session Execution (`AD-02`):** **Never** execute `get_ipc_handoff_snapshot` / `get_accepted_progress_as_of` under `Administrator` or a privileged service account. Every IPC preparation and refresh executes strictly under **`frappe.session.user`**, failing closed if the caller lacks complete `Project`, `BOQ Header`, `BOQ Item`, `BOQ Item Stage`, `Execution Breakdown Node`, `Progress Measurement`, or `User Scope Context` visibility.
2. **Scoped `BROWSE_ROLES` Extension:** Extend `BROWSE_ROLES` in `construction/services/execution_tree_rules.py:280-282` (or IPC read-policy allowlist) **only** for explicitly authorized IPC roles (`Contracts Manager`, plus `Accountant` / `Accounts Manager` where authorized), preserving full native `Project`/`BOQ`/`User Scope Context` containment.
3. **Fail-Closed Whole-IPC Visibility:** A financial payment certificate cannot safely render partial totals to a WBS-restricted user (because subtracting visible lines from the invoice/certificate header total leaks hidden line values). Partially authorized users are **denied read/export/print/report access to the entire `IPC Calculation`** across Desk, REST (`/api/resource`, `get_docinfo`), Print Formats, exports, and error messages.
4. **BOQ & File Permission Hooks (`construction/hooks.py`):**
   - Wire `Contract Commercial Profile`, `IPC Calculation`, and `IPC Adjustment / Correction` into `construction/overrides/boq_permissions.py` (`BOQ_CHILD_DOCTYPES`, `permission_query_conditions`, `has_permission`) and wildcard `construction/overrides/scope_enforcement.py`.
   - Wire `IPC Calculation` and `IPC Adjustment / Correction` into **`construction/overrides/file_permissions.py` (`BOQ_PARENT_DOCTYPES`)** so `has_file_parent_permission` and `construction/overrides/file_download.py` enforce BOQ/Project/Scope boundaries on every private signed consultant PDF and adjustment attachment.
   - Enforce `validate_private_pdf_attachment` + `compute_file_sha256` (`quantity_revisions.py:179-260`) on all private PDF attachments (`is_private = 1`, valid `%PDF-`, no cross-document file hijacking).
5. **Server-Boundary Enforcement (Desk = REST = Service):** All state transitions, field locks, SoD checks (with zero `Administrator` bypass), and numeric validations run in DocType controllers and `before_submit`/service handlers, never relying on client JS hiding buttons.

---

## 16. Legacy Certification Lockout

- **New Opt-In Rollout Flag:** Add **`enable_ipc_certification`** (`Check`, default `0`) to `Construction Settings` (`construction_settings.json`) and `IMPROVE_NOW_FLAGS` (`construction/services/feature_flags.py`). Enabling it requires `enable_progress_measurement_ledger == 1`.
- **Mandatory Lockout & Authoritative Rollup Rules (`[ARCHITECTURAL RECOMMENDATION]`):** When `enable_ipc_certification == 1` **OR** any non-cancelled/non-rejected `IPC Calculation` exists for a `BOQ Header`:
  1. **Lock Legacy Stage Certification:** In `construction/construction/doctype/boq_item_stage/boq_item_stage.py`, hard-block manual edits to `certified_qty` and manual transitions to `stage_status = "Certified"` (mirroring Phase 1 `is_scalar_measurement_locked` in `progress_measurement.py:165-169`).
  2. **Preserve Historical Stage Values:** Retain all pre-existing `BOQ Item Stage.certified_qty` and `legacy_certified_qty` values read-only for historical continuity and `IPC-000` opening reconciliation (`DEC-11`).
  3. **Activate `BOQ Item.quantity_certified`:** Unhide `BOQ Item.quantity_certified` (`boq_item.json:412-418`) and maintain it atomically (via `ContextVar` guard) from the latest commercially effective `Commercial Approved` / `Opening Locked` / approved `IPC Adjustment / Correction` cumulative quantity.
  4. **Maintain `BOQ Header.total_certified_value`:** Add read-only `total_certified_value` and `last_approved_ipc` to `BOQ Header`, maintained atomically under lock alongside `BOQ Item.quantity_certified`.
  5. **Update Downstream Legacy Readers:** Update `construction/services/variation_orders.py:121, 204` and `construction/services/boq_export_service.py:333` so when `enable_ipc_certification` is ON (or IPCs exist), certified progress reads from `BOQ Item.quantity_certified` / `IPC Calculation` instead of legacy `BOQ Item Stage.certified_qty`.
  6. **Wire Permission Guards:** Ensure `IPC Calculation` is included in both `boq_permissions.py` and `file_permissions.py` before enabling the flag.

---

## 17. Bilingual IPC Certificate Print Package

As a core selling point (`AD-05`, Slice `2B`), Phase 2 ships an official **Bilingual English / Arabic RTL IPC Certificate Print Format (`مستخلص جاري` — Interim Payment Certificate)** following the app's existing `bdi_join` Jinja/CSS pattern (`construction/print_format/bilingual_sales_invoice/bilingual_sales_invoice.json`) and registering all new IPC DocTypes in `hooks.py` `translated_doctypes` (`["ar"]`).

### Required Print Package Structure `[ARCHITECTURAL RECOMMENDATION]`
1. **Certificate Cover Sheet (`ملخص المستخلص`):**
   - Company EN/AR header, Customer / Authority Name, Project EN/AR, Contract Ref, BOQ Header, `IPC Number`, Period (`From / To`), Cutoff Date, Currency, and External Owner IPC Reference.
   - **Financial Bridge Table (`IPC Financial Summary`):** Previous Approved Cumulative Gross, Current Period Gross (`Original` + `Variations`), Cumulative Gross Certified; followed by separate typed lines for **Advance Recovery**, **Initial Retention**, **Final Retention**, **Other Deductions / Additions**, **Tax Adjustment / Reference**, and **Approved Net Payable** (in digits AND formatted EN/AR amount-in-words), plus running cumulative balances (Remaining Advance, Initial Retention Held, Final Retention Held).
   - **Dual / Multi-Party Signature Blocks:** Prepared By (`QS`), External Consultant Reference/Date, Commercial Approved By (`Contracts Manager`), and Finance Verification / Linked `Sales Invoice` Ref.
2. **Detailed BOQ Item Schedule (`جدول بنود الأعمال`):**
   - Per-BOQ-Item rows showing Item Code/Title (EN/AR), UOM, Contract Qty, Revised Scope Qty, Accepted Measured Cum, Prior Certified Cum, Period Certified Qty, Current Certified Cum, Uncertified WIP, Effective Rate / Band Summary, Period Value, Cumulative Approved Value, and `VO Attention Required` indicator where applicable.
3. **Owner Reconciliation & Override Appendix (Toggleable Audit View):**
   - Side-by-side internal vs. owner audit breakdown (`system_calculated` vs. `owner_certified` vs. `approved`, variance, reason codes, and SHA-256 digest stamps) — printable for internal Commercial/Management sign-off and hideable on clean external owner submissions.
4. **Measurement Evidence Index:**
   - Summarizes frozen WBS/Stage paths and `Progress Measurement` sheet IDs from `IPC Measurement Snapshot` for complete audit traceability.
- **Security Gate:** Print/PDF generation enforces whole-IPC read authorization (`Section 15`).

---

### 17.1 Pilot owner-format schedule (`FD-08`) `[ARCHITECTURAL RECOMMENDATION]`

Use the `format.xlsx` A–R layout for the pilot owner schedule, subject to signed exhibits. The workbook export uses `المستخلص` for these columns and `تفصيل الكميات` for frozen node/location detail. Print uses the same certificate column meanings in Arabic RTL and English. Keep system deltas and extra operational fields in the audit appendix or detail sheet.

| Columns | Owner schedule mapping |
|---|---|
| A–D | Row number, BOQ item reference, work description, UOM. |
| E–H | Contract quantity per unit, total contract quantity, owner unit rate, total contract value. Display the configured unit count in the relevant heading. |
| I–L | Prior cumulative certified quantity, period certified quantity, current cumulative certified quantity, cumulative gross certified value. |
| M–P | Progress-deduction percentage, progress-deduction amount, owner note number, cumulative net certified work. |
| Q–R | Manually entered measurement book number and page. |

`percent_complete`, execution note inputs, node rates used for reference, `K − F`, and A/B variance belong to the detail or audit view. Bind exports to the approved snapshot and enforce §15 on each view. Keep the signed owner document as private, hashed evidence. Commercial enters the owner values through the `AD-02` workflow.

## 18. Commercial Reconciliation Workbench

As a flagship UX differentiator (`AD-05`, Slice `2C`), `IPC Calculation` renders a dedicated interactive **Commercial Reconciliation Workbench** inside Frappe Desk:

1. **Summary KPI Ribbon:** Shows Contract Revised Value, Cumulative Accepted Measured Value, `System Calculated Gross/Net`, `Owner Certified Gross/Net`, `Approved Gross/Net`, Total Override Variance, Total Uncertified WIP, Remaining Advance Balance, Initial Retention Held, and Final Retention Held.
2. **Per-BOQ-Item Interactive Reconciliation Grid:**
   - Columns: BOQ Item & WBS Path Summary, Tender Qty, Latest Revised Qty, Tolerance Reference & Ceiling (`±%`), Accepted Measured Cum, Prior Certified Cum, Submitted Cum, Owner Certified Cum, Approved Cum, **Uncertified WIP**, **Within-Tolerance vs. Beyond-Tolerance Exposure**, **`VO Attention Required` badge**, **Rate Bands Breakdown Tooltip/Popover**, `System Value`, `Owner Value`, `Approved Value`, **Variance Highlight**, and inline Override Reason Code / Evidence controls.
   - Action filters: *"Show Only Items With Variance"*, *"Show Only Uncertified WIP > 0"*, *"Show Only VO Attention Required"*, *"Show Only Negative / D12 Lines"*.
3. **Financial Summary Reconciliation Panel (`AD-07`):**
   - Side-by-side table per component (`Gross`, `Advance Recovery`, `Initial Retention`, `Final Retention`, `Insurance`, `Withholding`, `Penalties`, `Other`, `Tax Ref`, `Approved Net Payable`) comparing `System Calculated`, `Owner Certified`, `Approved`, `Variance`, Reason/Evidence, and Cumulative Previous → Current balances.
4. **1-Click Evidence Drill-Down Drawer:**
   - Clicking any BOQ Item opens its frozen `IPC Measurement Snapshot` (Stage breakdown + clickable `Progress Measurement` links + `BOQ Quantity Revision` links), while a side panel previews the attached private signed Owner PDF and displays its verified `SHA-256` hash.

---

## 19. Finance Picker and Variance Banner

Preserving Finance's manual `Sales Invoice` workflow (`DEC-10`) while eliminating manual re-keying errors (`AD-05`, Slice `2C`), `Sales Invoice` client UX provides:

1. **"Link Approved IPC" Picker:**
   - Appears when Finance checks **`is_ipc_invoice = 1`** on a Draft `Sales Invoice`.
   - Calls a server-filtered query returning **only** `IPC Calculation` records matching `company`, `project`, `customer`, and `currency` where `status == "Commercial Approved"`, `is_opening_baseline == 0`, and `invoicing_status IN ("Pending Invoice", "Invoice Cancelled — Re-issue Required")`.
   - Selecting an IPC populates the single read-only `Sales Invoice IPC Summary` row automatically (`ipc_calculation`, `ipc_number`, period dates, `gross_certified_value`, typed deduction/retention summaries, `tax_treatment_reference`, `approved_net_payable`, `commercial_approval_status`, `commercial_approved_by`, `approved_snapshot_sha256`).
2. **Live Tie-Out Variance Banner:**
   - Displays in real time on the `Sales Invoice` form header:
     - **Green Banner (`Reconciled`):** *"Sales Invoice total matches Approved IPC Net Payable (`<currency> <amount>`) within tolerance."*
     - **Red Blocking Banner (`Variance Detected`):** Displays `Approved IPC Net Payable`, current `Sales Invoice` comparison total (`FD-07`), exact `Variance` amount, and notes that server validation will block Submit until reconciled.
   - Includes a 1-click **"Inspect IPC Evidence & Signed PDF"** button opening the linked `IPC Calculation` in a new tab.
3. **Client Guardrails:** Automatically warns and clears forbidden child BOQ item selections if `is_ipc_invoice == 1` (`DEC-04`), while server `validate` / `before_submit` remains the authoritative enforcement gate.

---

## 20. IPC Register and Financial Status Report

As the executive portfolio view (`AD-05`, Slice `2D`), implement a read-only Frappe Script Report **`IPC Register & Contract Financial Status`** scoped strictly by `User Scope Context` and whole-IPC permissions:

- **Filters:** Company, Project, Customer, BOQ Header, Contract Type, IPC Status, Invoicing Status, Cutoff Date Range.
- **Columns:**
  - Contract / BOQ Header, Customer, Currency, Original Contract Value, Revised Contract Value
  - Sequence / `IPC Number`, Period Start / End, Workflow Status, Invoicing Status
  - Cumulative Accepted Measured Value *(internal reference)*, Cumulative System Calculated Gross, Cumulative Approved Gross (`%` of Revised Contract), Uncertified WIP Value, Override Variance Total
  - Period Approved Gross, Period Advance Recovery, Period Initial Retention, Period Final Retention, Period Other/Tax Summary, **Approved Net Payable**
  - **Running Balances:** Remaining Unrecovered Advance Balance, Cumulative Initial Retention Held, Cumulative Final Retention Held
  - **ERPNext Finance Reconciliation:** Linked `Sales Invoice`, Invoice Posting Date, Invoice Total, Paid Amount, and live **ERPNext AR `outstanding_amount`** (flagging any mismatch immediately).

---

## 21. Negative IPC and Correction Handling

Phase 2 supports the full **4-case D12 negative & correction matrix** (`DEC-09`, `AD-06`, `AD-07`) `[ARCHITECTURAL RECOMMENDATION]`:

| Case | Scenario | Required Evidence & Workflow Gate | `Sales Invoice` Treatment |
|---|---|---|---|
| **Case 1: Negative Item Line in Positive IPC** | E.g., `-1` accepted `Progress Measurement` correction (`10 → 9`) or owner quantity/rate reduction inside a net-positive IPC (`approved_net_payable > 0`). | Line MUST carry `negative_classification` (`Quantity Movement | Value Movement | Commercial Adjustment`), `override_reason` / `difference_reason`, and pointer to accepted `-1` `Progress Measurement` / revision / Owner PDF; approved via normal Commercial approval. | Normal `1:1` positive `Sales Invoice` matching `approved_net_payable`. |
| **Case 2: Negative IPC Net (`approved_net_payable < 0`, `DEC-09`)** | Deductions, reversals, or downward owner adjustments exceed period gross work, producing negative net payable. | Routes automatically through **`Pending Reconciliation`** requiring independent **QS + Commercial + Finance** verification stamps and linked correction/reversal evidence. | **Hard-blocked until Finance confirms `[OPEN DECISION: FD-06, FD-07]`** (`negative_ipc_invoicing_enabled == 0` by default). Once confirmed and enabled per profile, links to Finance-selected ERPNext Credit Note (`is_return = 1`) / negative-invoice / ETA e-invoice route. |
| **Case 3: Zero-Net IPC (`approved_net_payable == 0.00`)** | Period certified gross exactly offsets deductions/adjustments so cumulative balances advance with `0.00` net cash movement. | Approved normally on `IPC Calculation` (`Commercial Approved`), advancing cumulative item certified quantities and summary balances (`Advance`, `Retentions`). | Closes as **`Zero-Net Closed (No Invoice)`** by default unless Finance requires a zero-value statutory invoice under **`[OPEN DECISION: FD-12]`**. |
| **Case 4: Post-Approval Reversal / Adjustment** | Error discovered after `Commercial Approved` or owner issues revised certificate for an approved period. | Handled strictly via **`IPC Adjustment / Correction`** or governed **Supersession** (`Section 11`); original `IPC Calculation` and any posted `Sales Invoice` remain immutable. | Posts supplementary/credit invoice only if Finance & Commercial confirm financial adjustment (`[OPEN DECISION: FD-06]`). |

---

## 22. Deductions and Financial Relationships — Separate Future Plan

### 22.1 Mandatory Workstream Boundary (`DEC-08`) `[APPROVED BUSINESS DECISION]`
Phase 2 implements **only**:
1. Contract-configured policy reference records (`Advance Recovery Policy`, separate Initial & Final `Retention Policy`) storing percentages, ceilings, opening balances, and release triggers; AND
2. The typed `IPC Financial Summary` bridge in **`Manual Verified Summary`** mode (enforcing arithmetic tie-out, parallel `system` / `owner` / `approved` audit values, and cumulative balances without merging components).

**Phase 2 explicitly excludes** building a generic automated deduction formula engine, automated tax-withholding / VAT / social-insurance sequencing calculator, retention-release billing workflow, or automated GL journal automation (`DEC-08`).

### 22.2 Crucial Domain & Accounting Principle `[FACT]`
Advance recovery (`DEC-05`), initial retention (`DEC-06`), final retention (`DEC-07`), social/contractual insurance, withholding tax, VAT, penalties, and commercial adjustments have **distinct legal, cash-flow, tax, and General Ledger effects** (`AD-07`). Advance recovery returns prior owner cash and reduces Customer Advance Liability without reducing recognized contract revenue; initial and final retention are separate future release receivables with distinct completion milestones.

### 22.3 Required Scope of Future `deductions-financial-relationships-plan.md`
Authored separately and signed off by Owner, Commercial/Contracts, Finance, and Legal using actual pilot contract exhibits (`FD-01`–`FD-07`) before building automated deduction/tax/GL rules:
1. Exact contractual calculation bases and caps for advance recovery, initial retention, and final retention (`FD-01`, `FD-02`, `FD-03`).
2. Initial Completion Certificate and +1-Year Final Completion Certificate (+ clearance) retention-release billing workflow (`FD-04`).
3. Exact VAT, withholding tax, stamp duty, and social insurance sequencing order (`FD-05`).
4. ERPNext `Sales Invoice` item/tax/GL mapping posting full gross revenue alongside Advance Liability reduction, separate Retention Receivables, and tax/deduction accounts (`FD-07`).
5. Exact ERPNext Credit Note (`is_return`) + Egyptian Tax Authority (ETA) e-invoicing rules for negative IPC nets (`FD-06`).

---

## 23. Test Strategy

All tests must exercise **Desk form actions, REST API (`/api/resource` and whitelisted methods), and service entry points** using isolated test fixtures (preserving zero openings and existing `v16.localhost` test data) `[ARCHITECTURAL RECOMMENDATION]`:

1. **Offline Pure-Python Unit Tests (`boq_valuation.py` & IPC Math Engine):**
   - Exact `Decimal` precision (zero `flt()`), `ROUND_HALF_UP`, line-vs-header cent quantization reconciliation.
   - Contract quantity tolerance calculations (within-tolerance, beyond-tolerance exposure, `VO Attention Required` signal without auto-creating VO, decrease beyond tolerance, provisional rate ceiling).
   - All 5 rate bases (`Contract Rate Unchanged`, `Whole Quantity (Retroactive)`, `Excess Above Tender Qty`, `Excess Above Threshold`, `Prospective From Effective Qty`) + `factor != 1`.
   - Dual/multi-value override carry-forward (`IPC-001` system `3,500` / approved `3,300` → `IPC-002` opens at `3,300` + `1,800` = `5,100`) and canonical SHA-256 hash determinism.
2. **Native Frappe / MariaDB Integration Tests:**
   - `IPC-000` zero opening (new contract) and mid-stream historical opening (separate from measurement cutover); hard block on invoicing `IPC-000`.
   - `350 / 330 → 600 / +270 → 580 / +250` item-level WIP leaving `BOQ Item Stage.measured_executed_qty` untouched; skipped/omitted item carry-forward; `BOQ Item.quantity_certified` and `BOQ Header.total_certified_value` atomic rollups; downstream `variation_orders.py` and `boq_export_service.py` updated reads.
   - Legacy `BOQ Item Stage.certified_qty` & `stage_status = "Certified"` write block once `enable_ipc_certification == 1` or IPC exists.
   - `Contract Commercial Profile` `Active` requirement, `IPC Adjustment / Correction`, and governed supersession preserving immutable originals.
3. **`Sales Invoice` Integration & Multi-Connection Concurrency Tests:**
   - Separate MariaDB connections testing: (a) competing `IPC Calculation` approvals (`tabBOQ Header FOR UPDATE NOWAIT`), (b) two simultaneous `Sales Invoice` submits for the same IPC (`tabIPC Calculation FOR UPDATE NOWAIT` + `active_ipc_lock UNIQUE`), (c) simultaneous `BOQ Quantity Revision` / `Progress Measurement` commit + `Sales Invoice` submit proving **zero MariaDB deadlock cycle**, and (d) forced mid-transaction exception proving 100% rollback atomicity.
   - `DEC-01`–`DEC-04` & `DEC-10` negative checks: unapproved IPC blocked, `2` summary rows blocked, `Sales Invoice Item.boq_item` / `is_progress_billing = 1` blocked when `is_ipc_invoice = 1`, tampered total blocked, project/company/currency/customer mismatch blocked, cancel + re-issue preserving `Commercial Approved` + append-only `IPC Invoice Link Audit`, negative-net switch blocked when disabled.
4. **Security, Permission & Attachment Privacy Tests:**
   - Caller-session handoff denial when `frappe.session.user` lacks full Project/BOQ/WBS/PM visibility (proving zero service-account escalation).
   - Partial-WBS user denied entire `IPC Calculation` across Desk, REST, `get_docinfo`, Print, Export, and `IPC Register Report`.
   - Non-private PDF, non-`%PDF-` payload, and cross-document File attachment hijacking rejected; unauthorized user blocked from `File` & `download_file`.
   - Direct REST `PUT`/`POST` attempts to bypass workflow states, mutate frozen approved IPCs, or self-approve as `Administrator` rejected.
5. **UX, Print & CI Gates:**
   - Bilingual EN/AR RTL print rendering tests (`مستخلص جاري`); JS tests for Commercial Workbench, Finance Picker, Live Variance Banner, plus existing `98/98` JS regression suite.
   - Full CI green (`Server`, `Stage-2`, `Linters` including `ruff` and reviewed-SQL suppression hygiene — zero unreviewed suppressions).
6. **Owner-format pilot acceptance (subject to §26.3):**
   - Replay two consecutive signed certificates. Check prior `K` against next `I` by item. Reconcile `K/L/M/N/P`, discipline and member-header subtotals, prior/current/period net certified work, every typed contract component, and invoice net payable at the agreed precision.
   - Exercise §9.4 examples, electrical and civil note rules, late acceptance, missing notes, zero planned or executed quantities, a quantity cap with a separately valued system entitlement, and a banded rate case. Check the note/book/page fields in the frozen export and revalidate file hashes and scope.
   - If `FD-17` is approved, exercise a missing or duplicate header, zero-movement member, cross-contract or currency mismatch, single application of contractual components, aggregate permissions, race to attach an invoice, and cancel/reissue with unchanged certificate history.

---

## 24. Rollback and Rollout Plan

### 24.1 Opt-In Feature Gate & Prerequisites `[ARCHITECTURAL RECOMMENDATION]`
- Phase 2 deploys completely dormant behind **`Construction Settings.enable_ipc_certification = 0`**.
- **Pre-Activation Checklist (on `v16.localhost` first; any other site requires separate authorization):**
  1. Confirm Phase 1 flags (`enable_stage_plan_revisions = 1`, `enable_progress_measurement_ledger = 1`) and verified measurement opening reconciliation.
  2. Configure and activate `Contract Commercial Profile` + `Contract Quantity Tolerance Policy` + `Advance Recovery Policy` + separate Initial/Final `Retention Policy` records for each active BOQ.
  3. Reconcile and jointly lock `IPC-000` (Commercial + Finance sign-off) for every active contract (explicit zero opening for new contracts).
  4. Verify `BOQ Item` Accounting Dimension settings allow summary-only `Sales Invoice` income lines when `is_ipc_invoice == 1` (`FD-07`).
  5. Verify explicit `Contracts Manager`, `QS Engineer`, `Accountant` / `Accounts Manager` roles, `Project User` / `User Permission` assignments, and `User Scope Context` defaults.
  6. Enable `enable_ipc_certification = 1` on `v16.localhost`.

### 24.2 Safe Rollback & Pause Policy `[ARCHITECTURAL RECOMMENDATION]`
- **Pre-Transaction Rollback:** If `enable_ipc_certification` is toggled back to `0` **before** any `IPC Calculation` leaves `Draft`, normal pre-IPC workflows remain untouched (`Sales Invoice` non-IPC flows unaffected).
- **Post-Approval Pause (Never Delete Financial History):** Once any `Commercial Approved` / `Opening Locked` IPC or linked `Sales Invoice` exists on a site:
  1. **Never** delete approved IPCs or roll back accounting/invoice records; **keep legacy `BOQ Item Stage.certified_qty` locked** wherever any approved IPC exists (mirroring Phase 1 `is_scalar_measurement_locked` so toggling a flag never creates dual certification truths!).
  2. Pause feature rollout safely by disabling creation/submission of new `Draft` IPCs while leaving existing approved IPCs, drill-downs, and posted `Sales Invoices` readable for audit and settlement.

---

## 25. Implementation Slices

Following **`AD-05`**, engineering proceeds in **4 strictly gated slices** (all site work strictly on `v16.localhost`; **Slice `2A` does NOT start until management reviews this blueprint, settles blocking `AD`/`FD` prerequisites, and issues a separate execution instruction**):

| Slice | Scope & Deliverables | Minimum Exit Gate Before Next Slice |
|---|---|---|
| **Slice 2A — Core IPC Engine** | `Contract Commercial Profile`, `Contract Quantity Tolerance Policy`, `Advance Recovery Policy`, separate Initial/Final `Retention Policy`; `enable_ipc_certification` rollout flag; Phase 2 Decimal & Evidence-Manifest Handoff Adapter (caller-session `frappe.session.user`, `BROWSE_ROLES` update); unified `IPC Calculation` (`IPC-000` + regular IPCs), `IPC Calculation Item` (BOQ Item level, tolerance & banded Decimal valuation, `system`/`owner`/`approved` override model, `VO Attention Required` signal), `IPC Financial Summary` (`Manual Verified Summary` + cumulative balances), `IPC Measurement Snapshot`; external consultant private PDF + `SHA-256` + SoD state transitions (`Draft → Submitted → Consultant Signed — Pending Commercial Approval → Commercial Approved`); legacy `BOQ Item Stage.certified_qty` lockout; `BOQ Item.quantity_certified` / `BOQ Header.total_certified_value` rollups; `variation_orders.py` / `boq_export_service.py` reader switch; BOQ/File permission wiring. | Offline unit tests + Frappe/MariaDB tests proving: zero & mid-stream `IPC-000` openings; `350/330 → 600/+270 → 580/+250` item WIP leaving Stage measured untouched; tolerance within/beyond calculations + `VO Attention Required` (no auto VO); `system`/`owner`/`approved` carry-forward (`3,500/3,300 → +1,800 = 5,100`); caller-session fail-closed denial; private PDF/SHA-256 + non-bypass SoD; legacy stage lockout; and dual-connection IPC approval lock tests. |
| **Slice 2B — Bilingual Certificate & `Sales Invoice` Summary-Only Bridge** | Official Bilingual EN/AR RTL IPC Certificate Print Package (`مستخلص جاري`); `Sales Invoice` parent `is_ipc_invoice` + `Sales Invoice IPC Summary` + nullable `active_ipc_lock UNIQUE`; `Sales Invoice` hooks (`validate`, `before_submit`, `on_submit`, `on_cancel`, `on_trash`), orthogonal `invoicing_status`, `IPC Invoice Link Audit`; deadlock-free `tabIPC Calculation FOR UPDATE NOWAIT` locking; `DEC-01`–`DEC-04` / `DEC-10` / Accounting Dimension checks; `translated_doctypes` registration. | Desk + REST + multi-connection concurrency tests verifying: 1:1 `Sales Invoice` uniqueness (`active_ipc_lock`), zero BOQ detail on `Sales Invoice Item` (`DEC-04`), unapproved & `IPC-000` invoice block, tampered total block, zero deadlock cycle between concurrent BOQ/Measurement writes and `Sales Invoice` submits, Finance cancel + re-issue preserving `Commercial Approved`, EN/AR RTL print rendering, and Finance `FD-07` tie-out verification. |
| **Slice 2C — Commercial Reconciliation Workbench, Finance Picker & Governed Adjustments** | Interactive Desk **IPC Commercial Reconciliation Workbench** (item variance/WIP/tolerance grid, 1-click drill-down to frozen `IPC Measurement Snapshot` & `Progress Measurement` / revision PDFs, Owner PDF preview, financial summary reconciliation panel); **Finance "Link Approved IPC" Picker & Live Variance Banner** on `Sales Invoice`; **`IPC Adjustment / Correction`** DocType & governed supersession workflow; D12 negative-line handling and controlled negative-IPC workflow (invoicing switch gated on `FD-06`). | JS/UI + Desk + REST tests covering: Workbench variance filtering, inline override capture, 1-click evidence drill-down, Finance Picker auto-population & green/red Variance Banner accuracy, `IPC Adjustment / Correction` & supersession preserving immutable originals, D12 4-case matrix, plus full `98/98` JS regression pass. |
| **Slice 2D — IPC Register, Financial Status Reporting & Pilot Acceptance** | **`IPC Register & Contract Financial Status`** Script Report (reconciling contract value, cumulative certified %, uncertified WIP, override variances, advance/initial retention/final retention balances, linked `Sales Invoice`, and live ERPNext AR `outstanding_amount`); end-to-end reproduction of **two consecutive real signed pilot certificates** (`IPC-000 → IPC-001 → IPC-002` + manual `Sales Invoices`) to `0.00` variance; historic immutability proof after later measurements, `-1` corrections, repricing, and WBS moves; operational runbook & clean `v16.localhost` site verification. | Signed pilot tie-out report from Commercial, QS, Finance, and HoE (`0.00` variance on two real certificates); historic reproducibility verification; zero unreviewed SQL suppressions; full green CI (`Server`, `Stage-2`, `Linters`, JS) on exact release candidate; explicit operational sign-off prior to any non-test deployment. |

---

## 26. Open Decisions and Approvals

### Session decisions recorded on 6 December 2026

Use this update for the current status of each decision below. The earlier tables and owner guide retain the original questions, options, responsible parties and evidence requirements. [Full consolidated handoff](PHASE2_IPC_SESSION_CONSOLIDATED_HANDOFF.md)

| Decision | Current pilot disposition |
|---|---|
| FD-01, FD-03, FD-05 | Period work is the stated advance basis for the works-based form. Confirm the signed base and rate per contract. Certificate 3 shows one works guarantee and VAT added on ex-VAT work then withheld. Confirm the retention split, release and contract-specific tax treatment with Finance. VAT pricing basis and employer withholding are separate settings. |
| FD-07, FD-14 | Owner selected cash due after deductions as approved net payable. Finance must reconcile the VAT-inclusive invoice through withholding, advance, retention and other components to cash due, and sign off the accounting and DEC-03 amendment before 2B. |
| FD-08, FD-11 | The owner approved the [locked numeric walkthrough](PHASE2_IPC_TWO_CERTIFICATE_ILLUSTRATIVE_WALKTHROUGH.md). **FD-11: Deferred — awaiting real contract data.** Use the walkthrough for Slice 2A design and collect actual exhibits for Slice 2D replay when available. Two screenshot formats belong to separate contracts. New Mansoura villas certificate 14 is the preferred pilot. The Waqf Bahri certificate 13 supplies a valuation example. FD-11 requires two consecutive signed certificates and supporting Finance records from the selected contract. |
| FD-10, FD-19 | The owner format shows over-BOQ work separately and the workbook uses a committee cap. Keep measured, system-entitled and approved quantities visible. Contract-specific tolerance, excess pricing and authorization remain open. |
| FD-17 | Owner confirms one contract-period rollup of the SA/TA/TB BOQ Headers. Civil, electrical and mechanical are subdivisions within each header. Apply contract deductions once. Record formal DEC-01/AD-03 amendments and obtain Finance confirmation of the invoice count. |
| FD-18, FD-20 | تعلية means a QS progress-deduction ratio. Authoring placement and effective-date rules remain open. Owner selected contract-configured deduction mode, quantity-weighted A as the primary comparison, bottom-up B for audit and implied percentage C for diagnostics. Commercial approval governs the financial value. Keep valuation and deduction calculations separate. |
| FD-22 · Stockpiled materials (تشوينات) | Record verified current less previous stockpile value separately from works. The movement may be negative. Confirm contract eligibility, evidence and treatment in each deduction base. |
| FD-23 · Materials price differences (فروق أسعار) | Record the verified adjustment separately with supporting detail. Confirm the contract basis, period and approval before inclusion. FD-22 and FD-23 use manual verification in the pilot. |
| FD-02, FD-04, FD-06, FD-09, FD-12, FD-13, FD-15, FD-16, FD-21 | Remain open under the responsible parties and evidence requirements below. |


For the business workflow, examples, competitor comparisons and a recommendation for each decision, start with **§26.4 Owner’s guide to the decisions**.

### 26.1 Open Business, Contractual, Finance & Tax Decisions (`[OPEN DECISION]` — Do Not Assume)

*(All 10 mandatory open decisions `FD-01`–`FD-10` from `IPC_CONTEXT_HANDOFF.md`, plus operational decisions `FD-11`–`FD-13` with the individual gates shown below.)*

| ID | Open Decision | Required Confirmation / Options | Accountable Owner | Required Evidence | Gates Slice |
|---|---|---|---|---|---|
| **FD-01** | **Advance-recovery base** | Is advance recovery applied to gross certified value, value before retention, gross + MOS, or another contractual base? | Finance + Commercial + Legal | Signed contract advance clause + signed pilot certificate worksheets | **2A** (policy config) & Deductions Plan |
| **FD-02** | **Advance balance** | What is the contract/opening advance balance (`IPC-000`), recovery cap, and stop condition (including VO scope changes)? | Finance + Commercial | Advance payment guarantee / contract ledger + `IPC-000` evidence | **2A** (`IPC-000`) & Deductions Plan |
| **FD-03** | **Retention base & rounding** | Are initial and final retention percentages based on gross certified value or post-advance value, are there overall caps, and what exact currency rounding rule applies? | Finance + Commercial + Legal | Signed contract retention clauses + pilot deduction worksheets | **2A / 2B** & Deductions Plan |
| **FD-04** | **Retention release evidence** | What exact documentary evidence/event authorizes initial retention release (e.g., Initial Site Completion Certificate) vs. final retention release (e.g., +1-Year Final Completion Certificate & clearances)? | Commercial + Finance + Owner | Sample completion certificates & clearance templates | Deductions Plan (`Inc 4+`) |
| **FD-05** | **Tax sequence** | Is VAT calculated before or after advance recovery, retention, MOS, social insurance, stamp duty, and withholding tax? | Finance + Tax Advisor | Pilot tax invoices + Egyptian statutory/contract tax rule | **2B** (`FD-07` tie-out) & Deductions Plan |
| **FD-06** | **Negative IPC accounting** | When `approved_net_payable < 0`, does ERPNext post a linked Credit Note (`is_return = 1`), standalone Credit Note, or carry forward into next-period recovery (`DEC-09`) — and what Egyptian ETA e-invoice rules apply? | Finance + Tax Advisor | Finance accounting policy + tax advisor ruling + sample credit note | **2C** (`negative_ipc_invoicing_enabled` stays `0` until confirmed) |
| **FD-07** | **GL, AR & `Sales Invoice` tie-out treatment** | Which ERPNext `Sales Invoice` total field (`grand_total`, `rounded_total`, or `net_total`) ties out to `approved_net_payable`, what exact rounding tolerance applies, what GL accounts/tax templates post full Gross Revenue vs. Advance Liability & Retentions, and how does `BOQ Item` Accounting Dimension behave on summary-only IPC invoices? | Finance (Lead) | Chart of Accounts mapping + sample ERPNext `Sales Invoice` posting blueprint + `v16.localhost` dimension check | **2B** (mandatory before `Sales Invoice` submit validation) |
| **FD-08** | **Owner IPC format** | What owner/consultant IPC formats (table columns, cumulative vs. period layout, summary groupings, bilingual labels) must be supported in Release 1? | Commercial + Owner | Signed copies of pilot owner/consultant certificates | **2A / 2B** |
| **FD-09** | **Override authority** | Who may enter and approve item-level and IPC-level overrides (`owner_certified != system_calculated`), and what materiality thresholds (if any) escalate to GM/Owner? | Owner + GM + Commercial | Signed Delegation of Authority / Responsibility Matrix | **2A** |
| **FD-10** | **Quantity tolerance** | What are the actual contractual increase/decrease tolerance percentages (e.g., ±25%), reference quantity basis (`original` vs. `revised`), beyond-tolerance rate rules, and provisional-rate authorization & ceiling? | Commercial + Legal + HoE | Signed Government Direct contract variation/remeasurement clauses (e.g., Law 182/2018 / contract terms) | **2A** |
| **FD-11** | **Pilot contract selection & exhibits** (Deferred — awaiting real contract data; **amended 2026-12-08**: external signed certificates are optional) | Which single live Egyptian Government Direct Contract (`عقد مباشر`) supplies two consecutive IPC periods, measurement sheets, scope/rate instructions, and `IPC-000` opening ledger balances? | Owner + Commercial + Finance | Signed contract award, indicative BOQ, 1 approved drawing/rate change, `IPC-000` opening balances, and 2 consecutive IPCs (Owner-certified; external signed certificates optional) | **2D** (real-data pilot replay) |
| **FD-12** | **Zero-net IPC treatment** | When an approved IPC nets to `0.00`, does it close as `Zero-Net Closed (No Invoice)` or require a zero-value invoice? **System rule accepted; statutory basis and applicable tax point pending written advisor confirmation** (7 Dec 2026): positive expected invoice gross due (certified work, stockpiled materials, or price differences plus VAT) can require a VAT-bearing `Sales Invoice` even when approved cash due is `0.00`. Zero-Net Closed applies when expected invoice gross due and approved cash due are both zero. (`ipc_engine.py`; Closure Pack Q6 asks the advisor to identify the controlling provision for the contract.) | Finance + Commercial + Tax Advisor | Written Finance ruling + licensed Tax Advisor identification of controlling statutory provision | **2B / 2C** |
| **FD-13** | **Pre-opening history warning rule** | What documented evidence or sign-off exception is required when `pre_opening_history_unavailable == True` appears on an item included in an IPC? | HoE + Commercial | Pilot cutover governance policy | **2A** |

### 26.2 Phase 2 Slice `2A`–`2D` acceptance and remaining gates
**Accepted by the owner on 7 December 2026.** The Core IPC Engine passed acceptance with both final findings closed: contract-level Finance verification requires an explicitly assigned role, and clearing a committee cap recalculates the measured quantity unless a documented override is supplied. The acceptance record reports 409 offline tests plus 90 subtests, 62 live tests across seven modules on `v16.localhost`, and zero missing strings in scoped localization extraction. The full localization check retained three pre-existing freshness/vendor notices.

- [x] The [consolidated handoff, §4](PHASE2_IPC_SESSION_CONSOLIDATED_HANDOFF.md) specifies the three engines, the signed cap and rate-mix variance, and how the engines use the frozen item valuation.
- [x] The [owner-approved walkthrough](PHASE2_IPC_TWO_CERTIFICATE_ILLUSTRATIVE_WALKTHROUGH.md) supplies the two-period design baseline, including the committee cap, change in deduction mode, cash due and outstanding advance.
- [x] Section 26 records dispositions for FD-01 through FD-23, including the stockpile and price-difference components.
- [x] FD-11 is deferred to Slice 2D. The acceptance evidence for that replay is two genuine consecutive signed certificates from one contract, with supporting measurements and Finance records.
- [x] Owner accepted the delivered Slice 2A scope. Individual commercial decisions retain the dispositions in §26.
- [x] **FD-07 & FD-12 Provisionally Approved by Finance (7 December 2026) — Slice 2B Offline Build Authorized:**
  - Finance provisionally approved **Option 1** (gross tax invoice `Sales Invoice.grand_total` with `disable_rounded_total = 1` + governed regime-parameterized deduction bridge to cash due `approved_net_payable`), combined SA+TA single invoice (`DEC-01`), optional `BOQ Item` accounting dimension on IPC summary revenue accounts (`DEC-04`), and `FD-12` (positive period work netting to `0.00` cash still requires a VAT-bearing invoice; `Zero-Net Closed` applies only when both certified work/gross due and cash due are `0.00`).
  - **Conditions:** (1) Law 157/2025 existing-contract Regime B (`36% × 14%` special VAT base, `20%-of-VAT` gov direct-supply `ض.ق.م`, `1%` WHT: `45,625.00 + 2,299.50 = 47,924.50 → 37,883.35`) is a working assumption pending licensed Egyptian tax-advisor confirmation before first live ETA submission; (2) `DEC-03` bridge remains regime-parameterized alongside Regime A (`47,906.25 → 36,500.00`) and Regime C (`52,012.50 → 41,153.75`); (3) `FD-11` still gates Slice 2D; (4) all walkthrough numbers remain illustrative.
  - **Pause Gate (Cleared):** Owner initially authorized **Slice 2B implementation and offline verification** on 7 December 2026, pausing before `bench --site v16.localhost migrate` and live acceptance tests, and subsequently authorized live migration and acceptance on `v16.localhost` on 7 December 2026.

- [x] **Slice `2B` Accepted by the Owner on 7 December 2026 (Bilingual Certificate & `Sales Invoice` Summary-Only Bridge):**
  - Formally accepted for the scope verified on `v16.localhost` following the HoE / Owner review recommendation.
  - **Live test verification on `v16.localhost` (19 live tests passed across three modules):**
    - `construction.tests.test_ipc_slice_2b` (5 Slice 2B acceptance tests)
    - `construction.tests.test_ipc_slice_2a` (9 Slice 2A regression tests)
    - `construction.tests.test_hook_regression` (5 hook regression tests)
    - *(Scope note: the broader 62-test live regression suite was last reported during Slice 2A.)*
  - **Offline & live schema/deployment verification:** **419 offline tests and 90 subtests passed**; clean `bench --site v16.localhost migrate`; all three unique lock indexes verified (`tabSales Invoice.uq_si_active_ipc_lock`, `tabIPC Calculation.uq_ipc_active_invoice_lock`, `tabIPC Contract Certificate.uq_ipcc_active_invoice_lock`); `IPC Invoice Link Audit.sales_invoice` stored as historical `Data` (enabling Finance draft deletion while preserving audit history); both bilingual EN/AR print formats (`Construction Bilingual IPC Contract Certificate` and `Construction Bilingual IPC Calculation`) deployed; and Slice 2A legacy approval-hash verification plus historical closing-balance reprint immutability verified.
  - **Carried conditions & remaining gates:**
    - **FD-07 Regime B** (`Law 157/2025 Existing (36% × 14%)` + `Government Direct Remittance (20% of VAT)` + `1%` WHT) remains provisional and requires licensed Egyptian tax-advisor confirmation prior to live ETA filing.
    - **FD-11** remains deferred to the **Slice 2D** replay using two consecutive signed certificates from the same contract.
    - **`FD-06`** continues to keep `negative_ipc_invoicing_enabled` locked to `0` until Finance and tax advisor confirm negative IPC Credit Note / ETA treatment. (Slice 2C was subsequently authorized and accepted below.)

- [x] **Slice `2C` Accepted by the Owner on 7 December 2026 (Commercial Reconciliation Workbench, Post-Approval Adjustments & Supersession):**
  - Formally accepted for the scope verified on `v16.localhost` following the HoE / Owner review recommendation.
  - **Live test verification on `v16.localhost` (25/25 live tests passed across four modules):**
    - `construction.tests.test_ipc_slice_2c` (6 Slice 2C acceptance tests, including sequential stacked corrections `100 → 90 → 80` carrying forward `80 units / EGP 800`, and manual `EGP 800` vs calculated `EGP 750` cash-due retention-change separation + first-save Desk checkbox preservation)
    - `construction.tests.test_ipc_slice_2b` (5 Slice 2B regression tests)
    - `construction.tests.test_ipc_slice_2a` (9 Slice 2A regression tests)
    - `construction.tests.test_hook_regression` (5 hook regression tests)
  - **Offline & JavaScript unit verification:** **428 offline Python tests and 90 subtests passed**; **215 JavaScript unit tests passed** across 13 runnable files (`test_ipc_workbench_ui.js` included).
  - **Browser acceptance scope distinction:** Desk assets deployed (`sites/assets/construction/js/ipc_workbench.js`, `ipc_sales_invoice.js`, `css/ipc_workbench.css`) and JS unit coverage (215 tests) verified, distinct from live browser acceptance; `test_browser_scope.js` was excluded from this run.
  - **Schema & indexes verified on `v16.localhost`:** Clean `bench --site v16.localhost migrate`; `tabIPC Adjustment` (including `adjusted_net_payable_is_manual`, `finance_verified_snapshot_sha256`, `approved_snapshot_sha256`), `tabIPC Adjustment Item`, `tabIPC Calculation` & `tabIPC Contract Certificate` supersession and applied-adjustment columns; indexes `idx_ipca_header_status`, `idx_ipca_orig_ipc`, `idx_ipca_orig_cert`; and preserved unique lock indexes `uq_si_active_ipc_lock`, `uq_ipc_active_invoice_lock`, `uq_ipcc_active_invoice_lock`.
  - **Carried conditions & next gate:** `FD-06` continues to keep `negative_ipc_invoicing_enabled = 0`; `FD-07 Regime B` remains provisional pending licensed Egyptian tax-advisor confirmation prior to live ETA filing; `FD-11` remains deferred to the **Slice 2D** replay using two consecutive signed certificates from the same contract. Owner authorized **Slice 2D offline build and verification** on 7 December 2026 (pausing before `bench --site v16.localhost migrate` and live MariaDB tests).

- [x] **Slice `2D` Accepted by the Owner on 7 December 2026 (IPC Register & Contract Financial Status Report, Immutability Replay & Operational Runbook):**
  - Formally accepted for the scope verified on `v16.localhost` following the HoE / Owner review recommendation.
  - **Live test verification on `v16.localhost` (29/29 live tests passed across five modules):**
    - `construction.tests.test_ipc_slice_2d` (4 Slice 2D acceptance tests: walkthrough two-certificate replay with real ERPNext `Sales Invoice` & `Payment Entry` reconciliation; foreign-currency AR partial settlement — USD 100 invoice booked at 5,000 in company receivable currency with a 2,000 payment leaving 3,000 outstanding — plus `Total Invoiced Gross` showing `0` in draft, `100` on submission, and `0` after cancellation; 5-vector post-approval historical immutability; and fail-closed whole-IPC permissions, `User Scope Context`, and partial-WBS checks)
    - `construction.tests.test_ipc_slice_2c` (6 Slice 2C regression tests)
    - `construction.tests.test_ipc_slice_2b` (5 Slice 2B regression tests)
    - `construction.tests.test_ipc_slice_2a` (9 Slice 2A regression tests)
    - `construction.tests.test_hook_regression` (5 hook regression tests)
  - **Offline & JavaScript unit verification:** **435 offline Python tests** (with 90 subtests independently reported) passed; **217 JavaScript unit tests passed** across 14 runnable files (`test_ipc_register_report_ui.js` included); **12/12** `ai_context_check.py` checks passed; `check_sql_suppressions.py` passed (`19` reviewed suppressions, `0` outstanding).
  - **Browser acceptance scope distinction:** Script Report `IPC Register and Contract Financial Status` (`Script Report`, `prepared_report = 0`, 8 roles), whitelisted API `construction.api.ipc_api.get_ipc_register_report`, Desk assets (`ipc_workbench.js`, `ipc_sales_invoice.js`, `ipc_workbench.css`), and JS unit coverage (217 tests) verified; live browser UI acceptance remains unverified (`test_browser_scope.js` excluded because it requires a running bench + credentials).
  - **Schema, report & indexes verified on `v16.localhost`:** Clean `bench --site v16.localhost migrate` and `clear-cache`; `tabReport` registration verified; preserved unique active-lock indexes (`uq_si_active_ipc_lock`, `uq_ipc_active_invoice_lock`, `uq_ipcc_active_invoice_lock`) and adjustment indexes (`idx_ipca_header_status`, `idx_ipca_orig_ipc`, `idx_ipca_orig_cert`).
  - **Operational runbook delivered:** `PHASE2_IPC_OPERATIONAL_RUNBOOK.md` (§24 rollout, opt-in/pause policy, `IPC-000`, L2→L3→L4 procedures, Slice 2C adjustment playbook, Slice 2D register reconciliation, and the `FD-11` pilot tie-out worksheet).
  - **Carried / deferred conditions:** `FD-06` continues to gate negative IPC invoicing (`negative_ipc_invoicing_enabled = 0`); `FD-07 Regime B` remains provisional pending licensed Egyptian tax-advisor confirmation prior to live ETA filing; `FD-11` stays open for replay against two genuine consecutive signed certificates from the same contract.

### 26.2A Statutory Research Verification & Corrected Closure Positions (7 December 2026)

Following HoE / Finance review of the independent online statutory research and audit corrections, the positions below govern closure documentation while **preserving `negative_ipc_invoicing_enabled = 0`** and **keeping `FD-07 Regime B` & `FD-06` gated on written Tax Advisor + Finance countersignature** via the standalone [Tax Advisor & Finance Closure Pack](PHASE2_IPC_TAX_FINANCE_CLOSURE_PACK.md):

- **Source-Tagging Discipline Enforced:** `[VERIFIED PRIMARY SOURCE]` is reserved strictly for official statutes/ETA PDFs (`Law 157/2025`, official ETA copy of `Ministerial Decree 418/2025` pp. 1–2, VAT Executive Regulations), official ETA e-Invoicing SDK documentation (`sdk.invoicing.eta.gov.eg/codes/tax-types/` & Credit Note schema), and verified Frappe/ERPNext v16 source code. All secondary tax blogs/advisory articles (`TaxSpoc`, `VATUpdate`, `Amwal Al Ghad`, `Al Masdar`, `Deloitte Tax@Hand`, `Accflex`) are tagged `[SECONDARY INTERPRETATION]`.
- **`FD-07 Regime B` & `FD-05` Verified Legal Alignment:**
  - **Law No. 157 of 2025** (effective **18 July 2025**) `[VERIFIED PRIMARY SOURCE]` abolished the 5% contracting Schedule Tax (Item 9) and subjected contracting/construction to **14% Standard VAT** with input tax deduction (Regime C).
  - **Ministerial Decree No. 418 of 2025** (ETA copy, pp. 1–2: `eta.gov.eg/sites/default/files/2025-12/mof.decision.no_.418.of_.2025.pdf`) `[VERIFIED PRIMARY SOURCE]` defines Regime B (`36% × 14% = 5.04%` effective, **no input VAT deduction**) strictly for a contract **concluded AND supported by a consultant-approved certificate, electronic invoice, or electronic receipt before Law 157/2025 took effect (18 July 2025)**, with performance continuing afterward (matching [`ipc_engine.py`](file:///home/mohamed/frappe-bench/apps/construction/construction/services/ipc_engine.py)). Closure Pack Q1 captures both the conclusion date and the supporting pre-effective-date document.
  - **Decree 418 Reclassification Caveat:** Under Decree 418/2025 (pp. 1–2), **renewing the contract OR an increase beyond the percentage specified in the contract** reclassifies it as Regime C (`14%` full VAT) — Commercial & Finance must verify the contract-specified percentage and actual VOs (`AD-04`) before applying Regime B.
  - **`20%` Direct VAT Remittance**, **`1%` Contracting WHT (`Decree 405/2018` / Law 91/2005 Art. 59)**, **`تشوينات` (`FD-22`)**, and **`فروق أسعار` (`FD-23`, Law 84/2017)** align with `expected_invoice_net_before_vat` and Option-1 settlement deductions in `ipc_engine.py`.
- **`FD-12` Status (`Zero-Cash Tax Invoice`):** **System rule accepted; statutory basis and applicable tax point pending written advisor confirmation.** Keep the accepted system rule that positive expected invoice gross due (certified work, stockpiled materials, or price differences plus VAT) can require a VAT-bearing `Sales Invoice` even when approved cash due is `0.00`. Zero-Net Closed applies when expected invoice gross due and approved cash due are both zero. (Closure Pack Q6 asks the advisor to identify the controlling statutory/regulatory provision for the contract; prior reference to Law 67/2016 Art. 24 was removed because Art. 24 governs changes in use of Art. 23 exempt goods).
- **`FD-06` Corrected Position (Locked at `0`):** Per ETA SDK `[VERIFIED PRIMARY SOURCE]`, Credit Notes (`documentType = "c"`) require active prior invoice `references` UUIDs and cap adjustments at previously invoiced supply lines. **Contractual delay penalties (`غرامة تأخير`) are NOT quantity/supply reversals** and must not be blindly issued as VAT-reducing Credit Notes. `negative_ipc_invoicing_enabled` remains **`0`** until Tax Advisor + Finance countersign Q5 in the Closure Pack (confirming penalty separation, ETA Credit Note linking window, and ERPNext `is_return = 1` schema mapping).
- **Delivered Technical & Sign-Off Artifacts:** [PHASE2_IPC_TAX_FINANCE_CLOSURE_PACK.md](PHASE2_IPC_TAX_FINANCE_CLOSURE_PACK.md) supplies the ETA SDK tax code matrix (`V009`, `V010`, `Tbl01`, `W001`–`W004`, explicitly noting SDK code lists do not establish that the 64% outside the transitional base is exempt or that single-line `V010` @ 5.04% is accepted; Closure Pack Q2 adds *"Other encoding — attach ETA guidance or an accepted example applicable to this regime"*), the **ERPNext v16 Option-1 DR/CR CoA + `BOQ Item` Accounting Dimension blueprint (`FD-07`)**, and the **1-page Bilingual (EN/AR) Tax Advisor & Finance Sign-Off Sheet**.
- **Sequencing Boundaries:** Step 2 (Track C live browser acceptance `test_browser_scope.js` & global localization baseline closure) awaits separate authorization; Step 3 (`FD-11` real-data pilot replay) remains blocked awaiting two genuine consecutive signed certificates from one contract.

### 26.2B Track C live browser smoke verification (7 December 2026)

Executed on `v16.localhost` under owner authorization. Local `develop` commits, all unpushed: `ec10734` (Phase 2 IPC slices 2A–2D and owner acceptance), `141dae4` (tax and finance sign-off questions), `008a98d` (localized reconciliation and adjustment validation messages), `a9ff3fa` (hardened `test_browser_scope.js` auth, logout and readiness gate), `d2d5408` (pre-commit formatting and the `no-inner-declarations` fix). **Superseded 2026-12-07:** the "all unpushed" wording was accurate when written; these commits — plus `0a9a299`, `2b31fed`, `b6ee161`, `5816d98` (Stage-2 M1K re-measurement) and `c4fffc6` (publication-posture reconciliation) — were pushed to `origin/develop` on owner authorization. See `AGENTS.md` §1.1.

- **Live result — `construction/tests/test_browser_scope.js`:** **10 of the 11 allowlisted reports reached a settled ready state** (`General Ledger`, `Trial Balance`, `Profit and Loss Statement`, `Balance Sheet`, `Accounts Payable`, `Accounts Payable Summary`, `Accounts Receivable`, `Accounts Receivable Summary`, `Budget Variance Report`, `Cash Flow`), each `HTTP 200`, `ready = true`, with **0 `construction` console/page errors**. `"Project-wise Profitability"` fails as the known WP5-absent report (`report_doc_matches = false`; this site only has `Profitability Analysis`), so the run stays fail-closed with exit `1`.
- **Readiness gate requires execution evidence:** a report counts as ready only when `frappe.query_report.refreshed_at` is set (a successful `frappe.desk.query_report.run` response) **and** a live `DataTable` or a settled message is present. On the first live run this correctly refused 8 reports that never executed, because the only empty mandatory filter was `company` (`"يرجى تعيين عوامل التصفية"` / "Please set filters"); the previous gate would have counted them as passes.
- **Site data change (owner-approved):** `Administrator` default `company = Elrefae`, written as `defkey: company` (`parenttype: __default`, `parentfield: system_defaults`) to match every other scoped user. Frappe resolves user-permission keys through `frappe.scrub`, so a `Company`-cased row is ignored by `get_user_default`.
- **Environment facts for future live runs:** on Frappe `16.51.1` `GET /app` returns `301` to `/desk`, and `/desk` returns `500` until the bench Redis instances are up (`redis_cache`/`redis_socketio` on `:13000`, `redis_queue` on `:11000`); `bench serve --port 8000` alone is not sufficient.
- **Localization and lint gates:** `scripts/check_localization_gates.py` reports `ar.po = 2071`, `csv_rows = 4337`, `extract.missing = 0` (419 files, 89 JSON labels, 1826 wrapped) and `raw_text.missing = 0`; `--ci-source-only` reports only the local `vendor-delta` (satisfied in CI by the pinned private vendor divergence). After the 2026-12-07 Stage-2 re-measurement (M1K) the full local run reports 56 findings (20 `evidence-stale`, 11 `evidence-index-artifact-value`, 11 `evidence-artifact-mismatch`, 8 `evidence-schema`, 4 `evidence-merkle*`, 1 `evidence-index-head`, plus the local `vendor-delta`); all of them concern archived/historical evidence captures, which are preserved and not rewritten, and `evidence-contract-source-drift` is cleared because the contract pins now match the live artifacts. `scripts/lint_scope_metadata.py`, `scripts/check_sql_suppressions.py` (19 reviewed suppressions, 0 outstanding) and `pre-commit run --all-files` all pass. The Semgrep review-ledger gate (`scripts/check_semgrep_review_ledger.py`, semgrep 1.167.0 with rules pinned at `81a6e3d4`) also exits `0`: 5 findings, 5 reviewed, 0 unresolved, 0 scanner errors. Clearing it required two follow-ups: three `unchecked-frappe-permission-call` findings in the new IPC services (no exact ledger entry) were removed by consuming `frappe.has_permission(...)` results directly — no suppressions and no security-ledger edits — and `linter.yml` now passes a bounded `--timeout 120`, because measurement showed the `frappe-monkey-patching-not-allowed` timeouts were a parallel-scheduling artifact (26–38 s accounting versus ~5 s single-threaded, 0 findings either way).
- **Stage-2 current contract re-measured (M1K, 2026-12-07):** the `2026-12-02-phase1` contract still pinned pre-IPC digests for `construction/locale/ar.po` and `construction/data/localization/localization_manifest.json`, and its frozen counts no longer described the live source, which failed `ci.yml`'s `Stage-2 evidence protocol` job. `CURRENT_CONTRACT_ID` is now `stage2-current-contract/2026-12-07-phase2` with `catalog=2071 files=419 wrapped=1826 json_labels=89 missing=0`; pins were re-recorded for those two artifacts only, the approved CSV / `vendor_catalog_baseline.json` / `stage2_inventory_manifest.json` are untouched, module set, module counts, aggregate (283) and dry-run (4337/0/0/4337/0) are unchanged, and the previous frozen block is preserved verbatim under `previous_frozen_contract_kept_as_history`. The reviewed record carries measurement M1K with its raw artifact `construction/tests/tools/measurements/2026-12-07-phase2/source_scan.txt`; **review status: PENDING**. Verified: `test_stage2_contract_source_agreement.py` 8/8, `test_localization_gates.py` 101 tests with only the local `vendor-delta` failure, `test_stage2_evidence_shallow_vendor.py` 6/6.
- **Remaining open items:** live browser UI acceptance for the IPC Desk surfaces (`ipc_workbench.js`, `ipc_sales_invoice.js`, the `IPC Register and Contract Financial Status` report) and for the bilingual EN/AR print formats (`bilingual_ipc_calculation`, `bilingual_ipc_contract_certificate`) remains unverified; `DEC-03` still requires the `disable_rounded_total = 1` gross tie-out; `FD-11` remains paused awaiting two genuine consecutive signed certificates from one contract; Closure Pack **Q1–Q6** await written Tax Advisor + Finance signatures; Step 2's global localization baseline closure still awaits separate authorization. **Update (7 December 2026, §26.2C):** synthetic Track C browser UI acceptance across all 6 saved-IPC Desk, report, invoice, and bilingual print surfaces is now verified on `v16.localhost` (0 `construction`/IPC errors); real-data `FD-11`, Closure Pack **Q1–Q6**, and Step 2 global localization baseline closure remain open.

### 26.2C Synthetic Track C saved-IPC browser acceptance & dark-theme UI fix (7 December 2026)

- **CI green on `457b1da`:** `CI` (`47882402577`, attempt 2: `Server` + `Stage-2 evidence protocol`) and `Linters` (`47901128021`: `Vulnerable Dependency Check` + `Frappe Linter`) both passed.
- **`v16.localhost` Draft `Sales Invoice` cleanup & live Custom Field verification:** removed all `6,177` Draft `Sales Invoice` records (`108,086` rows across `tabSales Invoice`, `tabSales Invoice Item`, `tabItem Wise Tax Detail`, `tabSales Taxes and Charges`, `tabPayment Schedule`, and `tabVersion`; `0` non-draft, `0` GL/PLE/SLE/Payment/JE links; `6` historical `2026-10-06` `Deleted` `tabComment` rows with `reference_name IS NULL` preserved) and reset `tabSeries` (`ACC-SINV-2026-`, `T-SINV-` → `0`), keeping unrelated DocTypes intact (`Sales Order=773`, `Purchase Invoice=1,544`, `Journal Entry=2,318`, `BOQ Header=24`, `Project=15`); `OPTIMIZE TABLE` (`28.00 MB` `DATA_FREE`) timed out at `lock_wait_timeout=3s` due to `erpnext-construction` MCP's open `REPEATABLE READ` snapshot and is deferred post-MCP. Confirmed all 5 IPC Custom Fields (`is_ipc_invoice`, `sb_ipc_summary`, `ipc_summary`, `ipc_cancellation_reason`, `active_ipc_lock`) exist live in `tabCustom Field` and `tabSales Invoice`.
- **Synthetic 6-surface browser UI acceptance (distinct from `FD-11`):** verified live on `http://v16.localhost:8000` (after local DB backup `20261208_013724-v16_localhost-database.sql.gz`) using disposable `Elrefae` / `PROJ-0240` records and a Draft-only `Sales Invoice` (`docstatus = 0`, `is_ipc_invoice = 1`, `disable_rounded_total = 1`): (1) saved `IPC Calculation` workbench + signed PDF preview modal, (2) `Construction Bilingual IPC Calculation` EN/AR print, (3) saved `IPC Contract Certificate` workbench, (4) `Construction Bilingual IPC Contract Certificate` multi-header print, (5) Draft `Sales Invoice` summary + green `DEC-03` Reconciled banner + `Link Approved IPC` picker, and (6) populated `IPC Register and Contract Financial Status` report — **0 `construction`/IPC JS errors or Jinja tracebacks**. Full deterministic cleanup restored exact baseline counts (`0` IPC/PM/`Sales Invoice` rows, `12` synthetic PDFs deleted, `Construction Settings` and `tabSeries` restored) and stopped all temporary services (`bench serve`, `redis_cache`, `redis_queue`).
- **Dark-theme / responsive contrast fix (`7b7ac1a`):** fixed undefined `--subtle-bg`, paired text/background tokens in `construction/public/css/ipc_workbench.css`, added dark-mode `.ct-ipc-si-banner` styles, added `data-label` on stacked picker cells in `construction/public/js/ipc_sales_invoice.js` (zero new `__(...)` calls; `wrapped = 1826` unchanged), and added regression tests in `construction/tests/test_ipc_sales_invoice_ui.js`. Left `construction/hooks.py` untouched so its SHA-256 pin in `.github/security/semgrep_review_ledger.json` remains intact.
- **Bilingual End-User Guide (7 December 2026):** added [PHASE2_IPC_USER_GUIDE.md](../../../../PHASE2_IPC_USER_GUIDE.md) (comprehensive EN/AR role-by-role workflow, Commercial Reconciliation Workbench, bilingual print appendix, Finance `Sales Invoice` linking, `IPC Adjustment`/supersession, and `IPC Register and Contract Financial Status` report guide) and appended Section 6 to [BILINGUAL_TASK_GUIDES.md](../../../../BILINGUAL_TASK_GUIDES.md).
- **Closure Pack Q1–Q6 Owner-Approved Operationally (7 December 2026):** Owner approved all 6 operational positions without external written signatures (see [PHASE2_IPC_TAX_FINANCE_CLOSURE_PACK.md](PHASE2_IPC_TAX_FINANCE_CLOSURE_PACK.md) §6): **Q1** both Regime C (`14%` operational default for new contracts) and Regime B (`5.04%` for eligible pre-18-Jul-2025 contracts) per profile; **Q2** Option-1 settlement-only bridge (`20%` direct VAT & `1%` WHT off invoice discounts) with final Regime B ETA XML tag choice deferred to ETA integration; **Q3** `ipc_engine.py` tax bases (`تشوينات` and `فروق أسعار` inside VAT/WHT base, Social Insurance post-VAT); **Q4** 3-voucher Option-1 CoA flow with `BOQ Item` dimension non-mandatory on IPC `Sales Invoice`s; **Q5** `FD-06` penalty ≠ VAT Credit Note, keeping `negative_ipc_invoicing_enabled = 0` (`Carry Into Next IPC`) in Phase 2 and building `is_return = 1` Credit Notes in Increment 4; **Q6** `FD-12` rule requiring a `Sales Invoice` when gross due `> 0` and `Zero-Net Closed` only when both gross and cash due equal `0.00`. Zero Phase 2 code changes required.
- **Step 2 Localization Closure, Desk Workflow Actions & Docs Reconciliation (7 December 2026, `c8a2cf2` + docs commit):**
  - **Step 2 Localization Gates:** Verified clean for CI (`freshness-stale = 0`, `manifest-stale = 0`, `extract.missing = 0`, `raw_text.missing = 0`, `evidence-contract-source-drift = 0`; `ar.po = 2071`, `files = 419`, `wrapped = 1826`, `json_labels = 89`). Local-only `vendor-delta` (`frappe HEAD 2871914b != pinned af440917`) is expected locally because CI (`ci.yml` & `linter.yml`) reconstructs the owner-authorized private vendor divergence `af440917`; `vendor_catalog_baseline.json` and immutable 2026-09-29 archived logs remain untouched.
  - **Desk Workflow Buttons & Regime C UI Default (`c8a2cf2`):** Added state-gated **`Workflow`** toolbar actions (`Verify Finance`, `Opening Locked`, `Submitted for Certification`, `Owner Signed IPC Document`, `Returned`, `Commercial Approved`, `Reject`) to `construction/public/js/ipc_workbench.js` for standalone `IPC Calculation` and `IPC Contract Certificate` forms (reusing existing wrapped `__(...)` literals so `wrapped = 1826`, `ar.po`, and Stage-2 contract pins stay untouched), added comprehensive unit coverage in `construction/tests/test_ipc_workbench_ui.js` (`9/9` IPC UI tests, `232` total JS tests across 15 files), and set `Contract Commercial Profile.vat_regime` UI default to `"Law 157/2025 General (14%)"` (aligning new profiles with Q1 while keeping server fallback backward-compatible).
  - **2026-12-07 Docs & Audit Set Reconciled:** Audited and reconciled `AGENTS.md` (CSS count 24 / 7 registered), `docs/DOCUMENTATION_INDEX.md`, `docs/USER_GUIDE.md` v1.5, `docs/PHASE2_IPC_USER_GUIDE.md` (updated for Q1–Q6 `0f52ade`, `c8a2cf2` Desk buttons, F-15 Increment 4 `FD-06` clarification, and verified Appendix A paths/counts), `docs/ai/USER_GUIDE.md`, `docs/WORK_ITEMS_STATUS_REGISTER_2026-12-07.md`, `docs/APP_ACHIEVEMENTS_COMPANY_TO_OWNER_IPC.md`, and `docs/APP_AUDIT_AND_REVISION_REPORT_2026-12-07.md` (noting F-01–F-15 and `SEC-01`–`SEC-11`).
- **Remaining gates:** **`FD-11`** real-data pilot replay (two genuine consecutive signed certificates from one contract; final Regime B ETA XML tag choice deferred to ETA integration), plus Owner triage of `APP_AUDIT_AND_REVISION_REPORT_2026-12-07.md` findings (`SEC-01`–`SEC-11` and code nits `F-02`–`F-13`).

### 26.3 Owner-format decisions (`FD-14`–`FD-21`) `[OPEN DECISION]`

| ID | Decision required | Owner and gate | Affected plan and acceptance evidence |
|---|---|---|---|
| **FD-14** | Confirm whether the variance-approved period movement in `Σ P` is a financial input or the base for specified contract components. Confirm owner `P` override authority and each component base. | Finance + Commercial before financial bridge finalization (2B). | §§6, 9, 12, 19, 22. Reconcile signed cumulative and period amounts, component bases and `approved_net_payable` to the invoice. |
| **FD-15** | Decide whether negative owner item rates (`علاوة بالخصم`) are in pilot scope and how to represent them. | Commercial + Finance at exhibit selection (2A), before implementing supported cases. | §§8, 9, 21. Include a signed negative-rate row and distinguish it from negative quantity or an overall negative invoice. |
| **FD-16** | Approve the glossary and the scope of label changes for BOQ Structure, execution WBS and Location. | HoE + QS before delivery of affected labels (2A/2B). | §§8, 17, 18. Check consistent names across Desk, workbook and print. |
| **FD-17** | Confirm contract-level certificate scope and membership. Approve the `DEC-01` and `AD-03` amendments if the pilot covers several BOQ Headers on one certificate. | Owner + HoE + Finance before 2A pilot chain and 2B link design. | §§2, 6, 8, 11–15, 20. Signed contract/certificate and a multi-header two-period tie-out, including invoice uniqueness and reissue. |
| **FD-18** | Approve QS authoring on accepted measurement lines, authoring roles and effective-note semantics, or select another governed source. | QS + Commercial + HoE before 2A source and snapshot design. | §§4, 8, 9, 14. Prove traceability through staged/direct, changed-note, late acceptance and cancelled-line cases. |
| **FD-19** | Confirm committee quantity source and when the owner cap applies. Decide whether and how capped owner quantities may become approved through reconciliation when contract tolerance yields a different system result. | Commercial + Owner + HoE before 2A valuation design. | §§5, 7, 9, 10. Replay a capped exhibit, preserve measured WIP and the `AD-04` outcome, and verify independent override approval. |
| **FD-20** | Confirm quantity weighting for civil workbook replay, when the electrical proxy applies, and whether a value-weighted reference is required. | QS + Commercial before 2B rendering and 2D replay. | §§9, 17, 20. Check otherwise equivalent and rate-mix cases against owner formulas. |
| **FD-21** | Choose location level, hierarchy, header scope and mapping to execution nodes. | QS + HoE before 2A location-linked data design. | §§2, 8, 17. Validate stable location identity, no double counting, staged/direct targets and historical snapshots. |

Resolve `FD-17`, `FD-18` and `FD-19` before authorizing affected Slice `2A` work. Record the approved outcomes alongside the original decisions and update affected schemas, permissions, lifecycle and tests before implementation. The same gate applies to `FD-21` where the approved design depends on location-linked inputs.

### 26.4 Owner’s guide to the decisions

Here **you** are the owner of the contracting business. **Employer** means your customer, the party commissioning the works. **QS** means the quantity surveyor who checks the measured work. **Commercial** means the contracts team that reconciles your claim with the consultant’s signed certificate. **Finance** records the invoice, the amount collectible and the balances still due. Every recommendation below is proposed for your decision. All amounts and percentages in the examples are illustrative.

**Follow one certificate through the month.** Suppose the consultant signs cumulative net work of EGP 1,200,000 after deductions for site observations (تعليات). The previous signed balance was EGP 1,000,000. This month contributes EGP 200,000. If this contract calls for EGP 20,000 of advance recovery and EGP 10,000 of contractual retention this period, EGP 170,000 is due before any applicable tax or other components. QS explains the site observations, Commercial signs off the EGP 200,000 movement, and Finance explains how the EGP 170,000 reconciles to the invoice and ledger. Your team should be able to point to the document behind each number.

**For Slice 2A, start with the locked walkthrough.** At Slice 2D replay, use the selected contract’s two consecutive signed certificates (FD-11). Look at who signed, which BOQs appear on the cover and what quantities were accepted (FD-17 to FD-19). Then ask Finance to walk you from one signed cover sheet to the invoice and the customer account (FD-14, FD-05, FD-07). Sections 26.1–26.3 identify who signs each decision and when it is needed. In those sections, 2A means building the certificate calculation and 2B means connecting the certificate to the invoice.

#### What the Egyptian and enterprise products document

Egyptian-market products give two relevant comparisons. Swap+ describes daily execution records, technical confirmation, cumulative certificates, advance recovery, retention caps, and a report of manual changes to advances and retention. ConstructINS describes importing historical certificates and tracking submitted, certified and paid amounts separately. These are the suppliers’ published descriptions. [Swap+ construction workflow][sw] · [ConstructINS certificate workflow][ci]

For an enterprise comparison, Procore organizes owner invoices and approved changes under the client contract and supports a separate location hierarchy. Oracle Textura’s owner billing report shows previous work, current materials, retention and net payment separately. Its subcontractor guide also illustrates how project settings control what a party can claim in a period. The subcontractor guide is a workflow analogy. Your employer’s signed certificate is the reference for your owner-side rules. [Procore prime contracts][pc] · [Procore locations][loc] · [Oracle owner billing][or] · [Oracle claim workflow][ow]

#### Which job, document and people will you pilot?

| Decision | What it means on your job | Market comparison | My recommendation for your pilot |
|---|---|---|---|
| **FD-11 · Pilot contract** | Can your team explain the second month using only the opening figures, the first certificate and the intervening work? A final certificate alone cannot demonstrate the monthly handover. | ConstructINS accepts prior and cumulative amounts. Textura’s owner report distinguishes previous work from the latest draw. [Egypt][ci] · [Enterprise][or] | Select one Egyptian direct contract with two consecutive signed certificates, their measurement books, a signed change, opening balances and matching invoices. Prefer the villa project if those records are available. Ask QS, Commercial and Finance to reproduce the second month before Slice 2D pilot acceptance. |
| **FD-08 · What the employer receives** | The consultant needs the familiar Arabic columns and book/page numbers to sign. Your team also needs detail showing where each quantity came from. | Swap+ describes configurable print forms. Procore uses a contract schedule of values, meaning a priced breakdown of the work. [Egypt][sw] · [Enterprise][pc] | Agree one employer template for release one. Reproduce its A–R columns and order, retain manual book/page references, and put villa detail in a separate sheet. Have the consultant or authorized employer representative confirm a sample print against a signed copy. |
| **FD-17 · One certificate for which contracts and BOQs?** | If SA and TA are separate BOQs under one contract and the consultant signs one combined monthly total, invoicing each BOQ separately could recover the same advance twice. Two contracts for the same employer can still have different terms. | Swap+ links BOQs and certificates to contract work. Procore places owner invoices under a prime contract. Neither cited description establishes your precise multi-BOQ rule. [Egypt][sw] · [Enterprise][pc] | Approve one certificate per contract and period **if the signed cover and award confirm that scope**. Keep a subtotal and history for each included BOQ, apply the contract deductions once and link one active invoice. Ask Finance to demonstrate cancellation and reissue before approving the DEC-01/AD-03 amendment. |
| **FD-09 · Who can accept a difference?** | If we claim 350 m³ and the consultant signs 330, someone enters the 20 m³ difference and someone with authority decides how it affects this period. | ConstructINS tracks submitted and certified figures. Procore documents approval workflows for contract changes. The amount that must reach your desk is a company decision. [Egypt][ci] · [Enterprise][pc] | Have Commercial enter the signed figure, reason and evidence. A different authorized manager approves it. You and the GM should set a written escalation threshold in EGP and percentage, and reserve disputed rates and contractual exceptions for named signatories. Keep the original 350 visible for follow-up. |
| **FD-13 · Starting halfway through a job** | Suppose the latest signed certificate shows 800 m³ to date, but the early villa measurement books are missing. Guessing the villa split creates a history nobody can defend. | ConstructINS describes importing historical certificate balances. Oracle reports cumulative values by draw. Neither source specifies your waiver authority. [Egypt][ci] · [Enterprise][or] | Use the signed certificate for the opening certified quantity and Finance’s reconciled ledger for opening money. Label unavailable detail and obtain a named exception with its scope. Hold the affected approval if the opening balance itself cannot be supported. |

#### How does measured work become certified work?

| Decision | What it means on your job | Market comparison | My recommendation for your pilot |
|---|---|---|---|
| **FD-16 · Names people use** | “Flooring” is a priced contract item, “install flooring” is an execution activity, and “Villa 12” is where it happened. Calling all three WBS makes it difficult to explain what was certified. | Swap+ describes a BOQ tree. Procore gives physical locations their own hierarchy. [Egypt][sw] · [Enterprise][loc] | Adopt three bilingual labels on screens and reports: Contract BOQ / المقايسة التعاقدية, Execution breakdown / هيكل تنفيذ الأعمال, and Location / الموقع. Have QS and Commercial trace one villa item using those labels. |
| **FD-21 · How detailed should locations be?** | Recording every room costs site time. Recording only the compound hides which villa has the outstanding note. | The Egyptian example follows measured work into the certificate. Procore can attach site records to a parent or sublocation. The required depth depends on the evidence your consultant signs. [Egypt][sw] · [Enterprise][loc] | Start with compound → villa and stable villa codes mapped to the relevant BOQ. Add floor or room where the measurement book distinguishes it. Count each accepted quantity once at the level where the work was recorded. |
| **FD-18 · Who records a site deduction?** | Villa 12 has 100 m² of flooring and a 10% observation. QS needs to record the affected work, what was wrong and when it was cleared. This affects work value and is distinct from contractual retention held as security. | Swap+ distinguishes site execution from technical confirmation. Procore links defects to locations. Neither cited product prescribes your note percentage or author. [Egypt][sw] · [Enterprise][loc] | Let QS record the note on the dated measurement for that item and location, with evidence. Freeze the accepted note at the certificate cutoff. A later accepted clearance affects the next period. Commercial separately records any difference in the signed certificate. |
| **FD-20 · How do several notes become one percentage?** | If 90 m² has no note and 10 m² has a 50% note, the quantity-weighted deduction is 5%. Averaging the two percentages equally gives 25%. | The cited products document progress, certification or retention. The evidence for your specific weighting and electrical proxy is the pilot workbook in §9.4. [Egypt][ci] · [Enterprise][ow] | For civil rows, weight notes by executed quantity. Use the electrical “one minus average execution” rule only for the rows where the approved exhibit specifies it. Show a value-weighted comparison when rates differ, and have Commercial reconcile any variance to the signed value. |
| **FD-10 · When does extra quantity need a commercial decision?** | A BOQ says 100 m³ and site measures 112. Whether the extra 12 attracts the existing rate, a revised rate or a pending claim depends on the signed clause and approved changes. | Swap+ describes configurable contract controls and price changes. Procore tracks prime-contract change approvals. [Egypt][sw] · [Enterprise][pc] | For each contract, have Commercial record the reference quantity, upper and lower limits, rate treatment and authority for provisional prices. Preserve the measured 112. Flag exposure and route the excess for review when required. Adopt a percentage only when the contract supports it. |
| **FD-19 · What if the committee signs less?** | With 110 m³ measured and a committee cap of 100, the employer workbook may show 100 even when the contract calculation supports 110. Losing the extra 10 weakens your next claim. | Swap+ distinguishes executed and certified work. Procore tracks contract changes. The committee cap comes from your employer’s exhibit. [Egypt][sw] · [Enterprise][pc] | Preserve 110 measured, calculate contract entitlement under FD-10, and record 100 as the signed quantity with the committee reference. After independent approval, open the next certificate at 100 and keep the outstanding 10 visible until resolved. |
| **FD-15 · A BOQ item has a negative rate** | A signed adjustment of 10 units at –EGP 50 reduces this certificate by EGP 500 even if the certificate overall is positive. It has a different meaning from reversing 10 units of measured work. | Both products describe contract changes. The cited pages do not establish treatment of negative unit prices. The signed BOQ line is the decisive pilot evidence. [Egypt][sw] · [Enterprise][pc] | Support a clearly labelled negative-rate line when a pilot exhibit requires it. Preserve the signed rate, positive quantity, reason and approval. If the whole period becomes negative, apply FD-06. Otherwise include the line once in the normal total. |

#### How much do you collect, and what stays on the books?

| Decision | What it means on your job | Market comparison | My recommendation for your pilot |
|---|---|---|---|
| **FD-14 · Which amount goes to Finance?** | Column P is net certified work **to date** after site deductions. In the opening example it is EGP 1.2m. Sending the whole amount to Finance again would include EGP 1m from previous periods. | ConstructINS tracks prior, cumulative and certified amounts. Oracle’s owner billing report identifies net payment due and retention. [Egypt][ci] · [Enterprise][or] | Reconcile the signed item totals, then pass the **approved movement this period** to Finance. Show each contractual deduction on its own line against its agreed base. A change to owner P needs signed evidence and a separate approver. Never deduct the same site observation again as retention. |
| **FD-01 · What is the advance recovered against?** | Suppose work is EGP 100,000, materials on site add EGP 20,000 and the agreed recovery is 10%. Recovery is EGP 10,000 on work alone or EGP 12,000 if eligible materials are included. | Swap+ supports advance recovery. Textura distinguishes stored materials from work completed. Neither determines which base your contract permits. [Egypt][sw] · [Enterprise][ow] | Ask Commercial to identify the clause and highlight the eligible lines on a signed example, including treatment of variations and site deductions. Finance verifies the result. Store the rule per contract and keep the pilot recovery amount manually verified. |
| **FD-02 · When should recovery stop?** | If EGP 300,000 was advanced and EGP 260,000 has already been recovered, EGP 40,000 remains. A routine calculation of EGP 50,000 this month would over-recover EGP 10,000. | ConstructINS tracks advance deductions across certificates. Oracle’s previous/current reporting illustrates how to show movements, without prescribing advance limits. [Egypt][ci] · [Enterprise][or] | Reconcile the actual advance paid and prior recoveries to the ledger at opening. Limit ordinary recovery to the remaining authorized balance and stop at zero. Change it only for a documented additional advance, reversal or contract amendment with Finance approval. |
| **FD-03 · How much contractual retention is held?** | At an illustrative 5%, EGP 100,000 of work gives EGP 5,000 held. If the clause uses EGP 90,000 after advance recovery, it gives EGP 4,500. A retention ceiling can reduce the amount further. | Swap+ describes capped retention. Oracle reports retention held this period. These are useful controls for either contract base. [Egypt][sw] · [Enterprise][or] | Record the clause, base, cap and rounding point separately for initial and final retention. Have Finance reproduce one signed month including a fractional amount and the month the cap is reached. Keep each retained balance visible until release. |
| **FD-04 · What releases retained money?** | Practical completion may release one balance. A final acceptance certificate or clearance may release another. A calendar anniversary can arrive while the employer still disputes a defect. | Swap+ describes releasing the oldest retention first. Textura distinguishes retention held from periods when retention can be billed. Allocation order and entitlement to release answer different questions. [Egypt][sw] · [Enterprise][ow] | For each balance, name the contractual event, required document, authorized signer and releasable amount. Commercial attaches the signed evidence, Finance checks the balance and records the release. Use dates to prompt follow-up. |
| **FD-05 · Which deductions affect tax?** | A certificate can show work, advance, retention, materials, withholding and VAT. Two lines that both reduce the cash received can have different tax treatment. | ConstructINS lists withholding and tax separately. Oracle distinguishes work, materials and retention. For Egypt, ETA lists specific transitional provisions for qualifying continuing construction contracts. [Egypt][ci] · [Enterprise][or] · [Egyptian Tax Authority][vat] | Give your Egyptian tax adviser the award date, first qualifying certificate or invoice date, contract clauses and a real invoice. Ask for a dated worksheet showing the base and sequence for every applicable tax and deduction. Finance should reproduce the filed example before configuring posting. |
| **FD-06 · What if the whole period is negative?** | A correction reverses EGP 40,000 and new work adds EGP 15,000. The period is –EGP 25,000. Commercial must preserve the correction even while Finance determines the document to issue. | The product comparisons show certificate and billing workflows. ETA specifically describes a credit note for reducing previously invoiced amounts and limits it to the previously invoiced lines. [Egypt][ci] · [Enterprise][or] · [ETA credit notes][cn] | Require joint QS, Commercial and Finance reconciliation. Where a prior billed amount is being reduced, ask Finance to test a credit note linked to the relevant invoice and lines. For an unbilled movement, obtain a written disposition. Enable negative invoicing only for the route Finance and the tax adviser have validated. |
| **FD-07 · Which invoice figure has to agree?** | The value of work earned, the invoice total and the cash currently collectible may differ. A deduction can settle an advance or create a retained balance. Treating every deduction as a sales discount can hide both. | Swap+ describes invoicing work plus tax and settling retention and advances at collection. Oracle’s owner report also exposes net payment due. The Egyptian example shows why this design needs a real posting test. [Egypt][sw] · [Enterprise][or] | Ask Finance for one signed reconciliation from gross work through tax, advance, retained balances and net due to the customer ledger. Name the invoice field, accounts, dimensions and rounding it proves. If the statutory invoice total must differ from the approved payable, bring DEC-03 back to you for amendment before enabling posting. Reject unexplained differences. |
| **FD-12 · What happens when the period nets to zero?** | EGP 20,000 of work and EGP 20,000 of approved offsets can leave nothing collectible while changing advance and retention balances. The next month still needs that history. | ConstructINS distinguishes certified and paid amounts. Textura shows net for the period. Neither cited workflow establishes when Egypt requires an invoice on a zero-cash period. [Egypt][ci] · [Enterprise][ow] | Always finalize the commercial certificate and carry its balances forward. Use “closed with no invoice” only when Finance and the tax adviser confirm the underlying supply and tax treatment permit it. Otherwise record the required invoice and settlement, with zero cash due. |

**Record your decision.** For each ID enter the selected rule, the contract or certificate supporting it, who approved it and the first period it covers. A recommendation becomes a pilot rule when its accountable owner signs. Your highest-leverage choices are the pilot contract (FD-11), the scope of a signed certificate (FD-17), who owns site observations (FD-18), and how outstanding measured quantities stay visible (FD-19). Finance should bring you a worked invoice reconciliation for FD-07 if it exposes a conflict with the approved architecture.

[sw]: https://www.swapsolutions-eg.com/ar/industries/construction/
[ci]: https://constructins.com/ar/solutions/payment-certificates-software
[pc]: https://support.procore.com/products/online/user-guide/project-level/prime-contracts
[loc]: https://support.procore.com/products/online/user-guide/project-level/admin/tutorials/add-multi-tiered-locations-to-a-project
[or]: https://docs.oracle.com/en/industries/construction-engineering/textura-payment-management/daas/daas-owner-billing-with-invoice-codes-report-mapping.html
[ow]: https://docs.oracle.com/cd/E97085_01/English/workflow_guides/sub_billing_guide_aus/10312854.htm
[vat]: https://www.eta.gov.eg/ar/content/qwanyn-aldrybt-ly-alqymt-almdaft
[cn]: https://sdk.invoicing.eta.gov.eg/types/credit-note/

---

## 27. Traceability Matrix

### 27.1 Approved Business Decisions (`DEC-01`–`DEC-11`) Traceability

| Decision | Plan Sections | Proposed DocTypes | Proposed Key Fields | Validation Rules | Workflow States | Permissions | `Sales Invoice` Integration | Test Cases |
|---|---|---|---|---|---|---|---|---|
| **DEC-01** (1:1 SI ↔ IPC) | §1.1, §2, §12, §13 | `IPC Calculation`, `Sales Invoice IPC Summary` | `ipc_calculation`, `linked_sales_invoice`, `active_ipc_lock` (`UNIQUE`), `active_invoice_lock` | `len(ipc_summary) == 1`; reject duplicate active SI; lock `tabIPC Calculation FOR UPDATE NOWAIT` | `Commercial Approved`, orthogonal `invoicing_status` | Finance (`Accountant`/`Accounts Manager`) creates SI | `validate`, `before_submit`, `on_submit`, `on_cancel`, `on_trash` | Duplicate SI block; concurrent dual-submit DB lock test; cancel + single re-issue |
| **DEC-02** (Summary-only child table) | §1.1, §12.2, §19 | `Sales Invoice IPC Summary` | 16 summary fields (`ipc_number` through `approved_snapshot_sha256`) | Auto-populated read-only from `IPC Calculation`; hash verified on submit | `Draft Invoice Linked` → `Invoiced` | Finance views summary; Commercial read-only | Child table `ipc_summary` gated by `is_ipc_invoice == 1` | Tampered summary fields overwritten/rejected on save & submit |
| **DEC-03** (SI total == approved net) | §1.1, §12.3, §14, §19 | `Contract Commercial Profile`, `IPC Calculation`, `Sales Invoice IPC Summary` | `approved_net_payable`, `rounding_precision`, `rounding_tolerance` | `abs(SI_total - approved_net_payable) <= tolerance` (`FD-07`) | `Commercial Approved` | Finance cannot alter `approved_net_payable` | Live Variance Banner + `validate` / `before_submit` block | Exact match pass; +/- variance > tolerance blocked via Desk & REST |
| **DEC-04** (No construction detail on SI) | §1.1, §12.1, §12.3 | `Sales Invoice`, `Sales Invoice Item` | `is_ipc_invoice` (parent) vs. `is_progress_billing` (child) | When `is_ipc_invoice == 1`, forbid `boq_item`, `boq_item_stage`, `boq_header`, `boq_structure`, `is_progress_billing = 1` | `Draft` → `Submitted` SI | Non-IPC SIs retain BOQ item behavior | Parent gate `is_ipc_invoice` cleanly isolated from child gate | Attempt to add `boq_item` or `is_progress_billing=1` on IPC SI rejected |
| **DEC-05** (Advance recovery contract-configured) | §1.1, §6.2, §9, §22 | `Advance Recovery Policy`, `IPC Financial Summary`, `Sales Invoice IPC Summary` | `recovery_percentage`, `calculation_base`, `remaining_advance_balance`, `advance_recovery_summary` | Never hardcoded 15%; monotonic cap sanity vs. advance balance; separate from revenue discount | `Manual Verified Summary` in `IPC Financial Summary` | Commercial + Finance review | Summary field only on SI (`FD-01`, `FD-02`, `FD-07`) | Advance carry-forward across `IPC-000 → IPC-001 → IPC-002`; over-recovery check |
| **DEC-06** (Initial retention contract-configured) | §1.1, §6.2, §9, §22 | `Retention Policy` (`Initial Retention`), `IPC Financial Summary` | `retention_type = Initial Retention`, `cumulative_previous_amount`, `cumulative_current_amount`, `initial_retention_summary` | Never hardcoded 5%; strictly distinct from Final Retention | `Manual Verified Summary` → `Commercial Approved` | Commercial + Finance review | Summary field only on SI (`FD-03`, `FD-04`) | Independent running Initial Retention balance from `IPC-000` |
| **DEC-07** (Final retention separate) | §1.1, §6.2, §9, §22 | `Retention Policy` (`Final Retention`), `IPC Financial Summary` | `retention_type = Final Retention`, `release_trigger`, `final_retention_summary` | Cannot merge Initial & Final retention records or balances | `Manual Verified Summary` → `Commercial Approved` | Commercial + Finance review | Summary field only on SI (`FD-03`, `FD-04`) | Verify separate Initial vs. Final cumulative balances across 2 IPCs |
| **DEC-08** (Separate Deductions Plan) | §1.1, §3.2, §22 | `IPC Financial Summary`, Policy ref DocTypes | `deduction_calculation_mode = "Manual Verified Summary"` | Block automated deduction/GL engines in Phase 2 | `Manual Verified Summary` | Commercial/Finance manual summary verification | Summary totals only; no automated deduction formulas | Verify `Manual Verified Summary` arithmetic without formula engine |
| **DEC-09** (Negative IPC net) | §1.1, §10, §12.3, §21 | `Contract Commercial Profile`, `IPC Calculation`, `IPC Calculation Item` | `negative_ipc_invoicing_enabled`, `negative_classification`, `finance_verified_by` | Require `Pending Reconciliation` + QS/Commercial/Finance stamps; block SI until `negative_ipc_invoicing_enabled == 1` | `Pending Reconciliation` → `Commercial Approved` | Joint QS + Commercial + Finance | Blocked until `FD-06` Credit Note / ETA confirmed | Negative line in positive IPC; negative net blocked when switch = `0` |
| **DEC-10** (Commercial approval + manual SI) | §1.1, §2, §4, §12, §19 | `IPC Calculation`, `Sales Invoice` | `commercial_approver`, `commercial_approval_time`, `linked_sales_invoice` | Block SI submit unless `status == "Commercial Approved"`; SoD `finance != commercial_approver`; no auto-SI creation | `Commercial Approved` → Finance manual SI | Contracts Manager/Owner approves IPC; Finance submits SI | Finance Link Picker + manual SI creation | Unapproved IPC submit blocked; self-invoice by Commercial approver blocked |
| **DEC-11** (`IPC-000` opening baseline) | §1.1, §2, §8.1 | `IPC Calculation` (`is_opening_baseline = 1`) | `is_opening_baseline`, `sequence_no = 0`, `finance_verified_by` | Mandatory locked `IPC-000` before `IPC-001` (zero for new contract); hard-blocked from SI | `Opening Draft` → `Opening Locked` (`invoicing_status = Not Applicable`) | Joint Commercial + Finance lock (`SoD`) | Blocked on `Sales Invoice.validate` & Picker | Zero opening; mid-stream opening; attempt to invoice `IPC-000` rejected |

### 27.2 Architectural Decisions (`AD-01`–`AD-07`) Traceability

| Decision | Plan Sections | Proposed DocTypes | Proposed Key Fields | Validation Rules | Workflow States | Permissions | `Sales Invoice` Integration | Test Cases |
|---|---|---|---|---|---|---|---|---|
| **AD-01** (BOQ Item certification & unified IPC) | §1.2, §5, §8, §16 | `IPC Calculation`, `IPC Calculation Item`, `IPC Measurement Snapshot` | `is_opening_baseline`, `boq_item`, `uncertified_wip_qty`, `planning_location_split_summary` | Strictly 1 row per eligible/carried-forward BOQ Item; zero stage band splitting; WBS snapshot read-only; Stage measured untouched | All IPC states | Whole-IPC BOQ/Scope visibility | Summary totals derived from BOQ Item lines | `350/330 → 600/+270 → 580/+250`; skipped/omitted item carry-forward |
| **AD-02** (External consultant PDF + caller-session) | §1.2, §4, §10, §15 | `IPC Calculation` | `owner_ipc_reference`, `owner_ipc_document`, `owner_ipc_document_hash`, `consultant_recorded_by` | Private `%PDF-` + `SHA-256`; PDF upload never auto-approves; handoff runs under `frappe.session.user` (no service account); `BROWSE_ROLES` strict | `Submitted` → `Consultant Signed — Pending Commercial Approval` → `Commercial Approved` | Zero `Administrator` SoD bypass; `file_permissions.py` guard | `Sales Invoice` verifies `approved_snapshot_sha256` | Non-private/non-PDF blocked; self-approval blocked; partial-user handoff denied |
| **AD-03** (`Contract Commercial Profile` & financial bridge) | §1.2, §6, §9 | `Contract Commercial Profile`, `IPC Financial Summary` | `customer`, `company`, `currency`, `rounding_policy`, `approval_state`, `cumulative_prior/current_net_payable` | Profile must be `Active`; exact Decimal arithmetic across summary rows; company/customer/currency consistency | Profile: `Draft → Active → Amended`; IPC summary verified before approval | Commercial + Finance manage Profile | `Sales Invoice` validates customer/company/currency against Profile & IPC | Profile inactive blocks IPC submit; currency/customer mismatch on SI blocked |
| **AD-04** (Contract-driven quantity tolerance) | §1.2, §7 | `Contract Quantity Tolerance Policy`, `IPC Calculation Item` | `increase_tolerance_pct`, `decrease_tolerance_pct`, `tolerance_reference_qty`, `tolerance_ceiling_qty`, `within_tolerance_certifiable_qty`, `beyond_tolerance_exposure_qty`, `vo_attention_required`, `value_at_contract_rate`, `value_requiring_commercial_decision` | Never auto-create VO; emit non-blocking `VO Attention Required`; require VO/revised-rate/authorized provisional rate beyond tolerance | Draft calculation → Commercial decision | Commercial authorizes beyond-tolerance / provisional rule | Reflected in approved gross only after explicit authorization | Within `+25%` at contract rate; beyond ceiling emits `VO Attention Required` (0 VOs created) |
| **AD-05** (Flagship deliverables & slices) | §1.2, §17–§20, §25 | Print Format, Script Report, Desk UI, `IPC Calculation` | `مستخلص جاري` Print, Workbench, Finance Picker/Banner, `IPC Register` | Print/Report enforce whole-IPC & `User Scope Context` boundary | Slices `2A → 2B → 2C → 2D` | Bilingual `translated_doctypes`; scoped Report | Finance Link Picker + Live Variance Banner on `Sales Invoice` | Bilingual RTL print test; JS Workbench/Picker/Banner tests; AR tie-out report |
| **AD-06** (Controlled override & owner reconciliation) | §1.2, §9, §10, §11 | `IPC Calculation`, `IPC Calculation Item`, `IPC Adjustment / Correction` | `system_calculated_value`, `submitted_value`, `owner_certified_value`, `approved_value`, `variance_qty/value`, `override_reason_code/reason`, `override_approver` | Retain system baseline untouched; require reason/evidence/independent approval on variance; next IPC opens from `approved_value` | `Consultant Signed — Pending Commercial Approval` → `Commercial Approved` | Independent `Contracts Manager` / `Owner` (`FD-09`) | `Sales Invoice` ties solely to `approved_net_payable` | `IPC-001` sys `3,500` / appr `3,300` → `IPC-002` opens at `3,300` + `1,800` = `5,100` |
| **AD-07** (Separate contract-configured financial components) | §1.2, §6.2, §9, §22 | `IPC Financial Summary`, `Advance Recovery Policy`, `Retention Policy` | `component_type`, `system_calculated_amount`, `owner_certified_amount`, `approved_amount`, `variance_amount`, `cumulative_previous/current_amount` | Never merge advance/initial/final retention/tax/insurance/penalties into one deduction; retain system vs. owner-approved audit | `Manual Verified Summary` → `Commercial Approved` | Commercial & Finance verify summary variances | Separate summary columns on `Sales Invoice IPC Summary` | Component-level owner override + running cumulative balance reconciliation |

### 27.3 Open Decisions (`FD-01`–`FD-13`) Traceability & Gate Mapping

| Open ID | Decision Topic | Plan Sections | Affected DocTypes / Fields | Gated Validation / Config Rule | Gated Slice | Required Pre-Build Evidence / Test |
|---|---|---|---|---|---|---|
| **FD-01** | Advance-recovery base | §6.2, §9, §22, §26 | `Advance Recovery Policy.calculation_base`, `IPC Financial Summary` | No automated advance percentage formula until base confirmed | **2A** (policy setup) & Deductions Plan | Pilot contract advance clause & signed IPC advance tie-out |
| **FD-02** | Advance balance & stop condition | §6.2, §9, §22, §26 | `Advance Recovery Policy.remaining_advance_balance`, `recovery_ceiling`, `IPC-000` | Monotonic ceiling check once opening balance confirmed | **2A** (`IPC-000`) & Deductions Plan | Opening advance ledger extract & guarantee terms |
| **FD-03** | Retention base & rounding | §6.2, §7, §9, §14, §26 | `Retention Policy.calculation_base`, `Contract Commercial Profile.rounding_policy` | No automated retention formula until base/caps confirmed; Decimal rounding confirmed | **2A / 2B** & Deductions Plan | Signed retention clause & line/header rounding verification test |
| **FD-04** | Retention release evidence | §6.2, §22, §26 | `Retention Policy.release_trigger`, `release_evidence` | Retention release automation deferred to Deductions Plan | Deductions Plan (`Inc 4+`) | Sample Initial & Final Completion Certificate templates |
| **FD-05** | Tax sequence (VAT / WHT / stamp / social ins.) | §6.1, §9, §12, §22, §26 | `Contract Commercial Profile.tax_policy_reference`, `IPC Financial Summary` | `Manual Verified Summary` carries `tax_treatment_reference` only | **2B** & Deductions Plan | Pilot tax calculation worksheet + tax advisor confirmation |
| **FD-06** | Negative IPC credit-note & ETA accounting | §1.1, §6.1, §12.3, §21, §26 | `Contract Commercial Profile.negative_ipc_invoicing_enabled`, `Sales Invoice` | `negative_ipc_invoicing_enabled` locked to `0` on `Sales Invoice` until Finance confirms | **2C** (invoicing gate) | Finance policy + ETA e-invoice test for `is_return = 1` vs. adjustment |
| **FD-07** | GL, AR, Accounting Dimension & exact SI total tie-out | §1.1, §12.3, §19, §20, §26 | `Sales Invoice` (`grand_total`/`rounded_total`/`net_total`), `rounding_tolerance`, `BOQ Item` Dimension | Exact SI comparison field + dimension exemption verified before SI submit gate ships | **2B** (mandatory pre-submit gate) | Finance CoA posting blueprint + `v16.localhost` dimension test |
| **FD-08** | Release 1 owner IPC formats | §10.2, §17, §26 | `IPC Calculation`, Print Format `مستخلص جاري` | Bilingual print sections & summary columns match pilot owner layout | **2A / 2B** | Signed pilot owner/consultant certificates |
| **FD-09** | Override authority & thresholds | §4.2, §10.2, §26 | `Contract Commercial Profile.ipc_approval_policy`, `IPC Calculation Item` | Enforce role/threshold escalation on `owner_certified != system_calculated` | **2A** | Signed Delegation of Authority matrix + threshold unit tests |
| **FD-10** | Contractual quantity tolerance & provisional rules | §7.1–§7.3, §26 | `Contract Quantity Tolerance Policy` | Configure actual contract % / basis / beyond-tolerance rate & provisional caps | **2A** | Signed Government Direct contract tolerance clauses |
| **FD-11** | Pilot contract & two signed certificates | §3.1, §25, §26 | Pilot fixtures & `IPC-000` / `IPC-001` / `IPC-002` | Deferred until the real-data pilot replay and tie-out | **2D** | Real contract award, indicative BOQ, 1 revision, 2 signed IPCs |
| **FD-12** | Zero-net IPC treatment | §13.1, §21, §26 | `IPC Calculation.invoicing_status` (`Zero-Net Closed`) | Close without SI vs. zero-value statutory invoice | **2B / 2C** | Finance/Commercial ruling + zero-net transition test |
| **FD-13** | Pre-opening history warning disposition | §2, §14.2, §26 | `IPC Calculation.pre_opening_history_unavailable` | Documented exception / evidence rule before approval | **2A** | HoE/Commercial cutover rule + pre-opening warning test |

### 27.4 Owner-format traceability

§26.3 maps `FD-14`–`FD-21` to affected sections, acceptance evidence and gates. `DEC-01` and `AD-03` retain their approved traceability above until an `FD-17` amendment is approved. `AD-01`, `AD-02`, `AD-04`, `AD-06`, `AD-07` and `DEC-08` govern the corresponding owner-format proposals in §§2.1, 8.4, 9.4, 17.1 and 23.
