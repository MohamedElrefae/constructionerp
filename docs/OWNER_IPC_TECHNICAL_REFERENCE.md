# Owner IPC Technical Reference — Single Source of Truth
# المرجع الفني لمستخلصات المالك — المصدر الموحد

**Version:** 1.0 · **Date:** 2026-12-20 · **Baseline:** `develop` `217f078c6e49e211ba874bf821587d5811a6e1fd` (PRs `#16`–`#22`)
**Independent verification note:** The original documentation baseline `217f078c` predates PR #23's own merge (`9cb721acf1385030eb003f195c2eced1b07ca183`); this independent verification pass ran against `9cb721ac` (plus PR #24 `d1a5087076fcf6d5f5e7e341cfe387c756baaee8` for `UI-19`/`UI-23`/`UI-25`).
**Status:** **Single Source of Truth (SSOT)** for Owner IPC technical architecture, governance, schema, security, multi-app deployment, CI/testing, and next-feature development.
**Cross-reference:** End-user workflow, UAT/UI testing, and FD-11 pilot acceptance live in [OWNER_IPC_END_TO_END_USER_AND_UI_TEST_GUIDE.md](OWNER_IPC_END_TO_END_USER_AND_UI_TEST_GUIDE.md).
**Confidentiality:** Follow [OWNER_CONFIDENTIALITY_POLICY.md](ai/OWNER_CONFIDENTIALITY_POLICY.md) — never commit credentials, session data, private customer records, or raw signed customer evidence.

> **Scope note:** This reference consolidates the implemented Owner IPC system as merged on `develop` through PR `#22`. Dated design/planning documents under `docs/ai/work-items/construction-erp/planning/` remain historical records and are indexed in **§10**.

---

## 1. Baseline & Merged Delivery Ledger

**Baseline commit:** `217f078c6e49e211ba874bf821587d5811a6e1fd` (`origin/develop`)

| PR | Title / Scope | Feature head SHA | Merge commit SHA | What it closed / delivered |
|---|---|---|---|---|
| **#16** | `feat(ipc): add core IPC Desk entry points and fail-closed actions` | `fe873c1242c7fe9f2ce52bf4aa8a4b0a9fd26b23` (stacked PR branch; reviewed head `7aaab208`) | `a81a4dd8601dcae53b39bea13ec2969dc4f247e2` | Closed **`GAP-UI-01`**: `get_ipc_feature_flags` (fail-closed), `Activate Profile`, `Create Opening IPC-000`, `Create Contract Opening Certificate`, `Prepare IPC Calculation`, `Prepare Contract Certificate`, `Refresh from Approved Measurements` Desk actions; server role/flag/SoD guards; offline/UI tests and Arabic strings. |
| **#17** | `feat(ipc): add PR15 Workbench callouts and settled LG retirement` | `31d46cf2fea15bfd75f4dd2c2c4ca726515a5b63` | `86fdb59dd660cd12d14aba7ba3d16e8b7eec4d4d` | Closed **`GAP-UI-02`**: `IPC-000` external opening reconciliation callout, positive/negative/zero `Commercial Adjustment` invoice-base callouts, and **`Retire Settled LG Cover`** dialogs on `Contract Held-Fund Release` and `Contract Bank Guarantee` (server flag/role/SoD/settlement enforcement). |
| **#18** | `feat(ipc): add Slice 3B/3C setup Desk actions and operating procedures` | `697fd27a48f719231603a0cf6db3c763cc301c58` | `1f18a933413fe624a8383e17773db9bb92db0f53` | Closed **`GAP-UI-03`**: `Clone Deduction Template`, `Record Deduction Cutover`, `Verify Deduction Cutover`, `Attempt Assisted Activation`, `Recover to Manual Mode`, `Create Held-Fund Pools`, `Create Held-Fund Release`; procedural documentation in [UI_WIRING_PLAN.md](release_test/UI_WIRING_PLAN.md) and [SUPPORT_ASSISTED_PROCEDURES.md](release_test/SUPPORT_ASSISTED_PROCEDURES.md). |
| **#19** | `docs(ipc): add unified Owner IPC guide, link PHASE2 guide (GAP-DOC-01), and record PR #16-#18 closures` | `bf1c1f2f4b1c1875e40cd3e0ae439e06e00a38e6` | `b4b32556e1d9d93b2ed25c91e323ddfc54f88c60` | Closed **`GAP-DOC-01`**: unified Owner IPC guide and pointer from `PHASE2_IPC_USER_GUIDE.md`. Both are now consolidated into this technical reference and the updated v2.0 user/UAT guide. |
| **#20** | `fix(ipc): preserve printview context arg, guard non-draft invoice lookup, and bind 2D VAT review fixtures` | `d4d6df6bb6c89d00239cbcdd3ebe1aa961842a41` | `faa82219af834e5b98647f100d6f2071c6d08d61` | Fixed **UI-22** `_print_context` argument preservation in `wp05_guards.py`, **UI-23** non-draft `Sales Invoice` IPC summary lookup guard in `ipc_sales_invoice.js`, and Slice 2D VAT review fixture bindings (`vat_review_hash`). |
| **#21** | `fix(ipc): integrate owner IPC v2 integrity, Desk UX, and test hardening` | `8181b910bc525beaeeec21f0515411b506a5e04c` (integration commit `f659c44e96ad015e31d831332611fc9df9f42a3d`) | `34f7c6277ad9cef3d9e2540d1aec896bf641b0b2` | Permanent unique `uq_si_active_ipc_lock` preservation across schema sync; WP05 role-lookup recursion fix; semantic `finance_verified_on` / Draft invalidation fix; `IPC Adjustment` context pre-fill + `contract_reference` fallback; Workbench **UI-15** `Supporting Evidence` and **UI-16** Financial Summary editor; test hardening + localization pin update. |
| **#22** | `fix(execution-tree): support approved multi-app deployment profiles` | `7bff934439b4b0cb0b86b47ee3638bf46d63155c` | `217f078c6e49e211ba874bf821587d5811a6e1fd` | Closed the five-app deployment blocker in `execution_tree_rules.parse_installed_apps()` by adding explicit approved 3-, 4-, and 5-app profiles (including Egypt compliance and ETA simulator orders), preserving strict order/unknown-app/authority-hook guards. |

### 1.1 Prior capability layers included in this baseline

- **Phase 1 + Phase 2 Slices 2A–2D:** BOQ/EBS/stages, progress measurement ledger, opening `IPC-000`, single-header `IPC Calculation`, multi-header `IPC Contract Certificate`, Workbench, bilingual print, summary `Sales Invoice`, `IPC Adjustment` and supersession, and `IPC Register and Contract Financial Status`.
- **Slices 3A–3C (`826d92ab`):** AR settlement guards, deductions engine (`Manual Verified Summary` / `Policy Assisted` / `Policy Enforced`), held-fund pool/release, bank credit facility, and bank guarantees.
- **FD-21 (`13180182`):** Physical locations, plan standards, unit exceptions, measurement policies, 6 entry modes, 2dp rules, location matrix, reports, and cutover dry run.
- **PR #15 (`15bab759`):** Positive `Commercial Adjustment` taxable-base treatment, `IPC-000` external opening AR tie, and settled retention-LG cover retirement.

---

## 2. Architecture & Data Model

Owner IPC separates three layers: **L2 operational measurement** (`Progress Measurement` → independent QS acceptance), **L3 commercial certification** (`IPC Calculation` / `IPC Contract Certificate` → external evidence/overrides → independent Commercial approval), and **L4 financial billing/settlement** (summary-only ERPNext `Sales Invoice` → `Payment Entry` settlement → register tie-out). Detail lives only in `construction` DocTypes; `Sales Invoice` is never the source of truth for certified work (`DEC-04`).

### 2.1 Core DocTypes & Workflow Lifecycles

| DocType | Purpose & key relationships | Exact status lifecycle / key controls |
|---|---|---|
| **BOQ Header** | Contract/project BOQ master (`project`, `boq_type` = `Tender \| Contract \| Variation`, `contract_mode` = `Private Fixed BOQ \| Government Direct (Indicative BOQ)`, `contract_ref`, `status`, `total_certified_value`, `last_approved_ipc`, `physical_unit_roster_enabled`, `expected_physical_unit_count`). `company` lives on `Project`. | `Draft → Pricing → Frozen → Locked`. Locking is the baseline gate for certification and creates `Original Lock` `BOQ Quantity Revision` rows for non-variation items. |
| **BOQ Item** | BOQ line (`boq_header`, `structure`, `cost_item`, `unit`, `factor`, `original_qty`, `drawing_revised_qty`, `current_revised_qty`, `current_revised_unit_price`, `current_revised_value`, `current_rate_bands_json`, `quantity_executed`, `quantity_certified`, `planned_execution_node`, `has_stages`, `pricing_status`, `budget_status`, `stage_plan_reconciliation_status`). Five quantity authorities: original, approved/revised, planning split, accepted measured, consultant-certified. | `pricing_status` = `Contract Priced \| Pending Pricing \| Provisional Rate \| Commercially Approved`; `budget_status` = `Budgeted \| Budget Pending`; `stage_plan_reconciliation_status` = `Not Applicable (Un-Staged) \| Balanced \| Unallocated Surplus \| Over-Allocated`. Strict Exclusivity `D-A1 Option 3`: either 1+ stages (EBS link only on stages) or 0 stages (EBS link on item). |
| **BOQ Item Stage** | Stage plan/execution node under a staged `BOQ Item` (`planned_qty`, `measured_executed_qty`, `certified_qty`, `legacy_certified_qty`, `percent_complete`, `execution_node`, `stage_status`, `stage_plan_status`). | `stage_status` = `Not Started \| In Progress \| Completed \| Certified \| On Hold`; `stage_plan_status` = `Active \| Omitted / Closed`. Legacy manual `certified_qty` / `Certified` edits are locked where an approved IPC exists; accepted measurement rolls up `measured_executed_qty`; IPC approval rolls up certified quantities through the governed chain. |
| **Project Location** | FD-21 physical unit/area roster (`PLOC-.#####`; `project`, `company`, `cost_center`, `boq_header`, `location_code`, `actual_villa_no`, `plot_no`, `zone`, `title_en`, `title_ar`, identity/deactivation audit fields). | `status` = `Active \| Inactive`. `project` immutable; roster preview/commit is idempotent with concurrency fingerprint; **`Correct Identity`** updates labels without changing immutable ID; observed units cannot move across `BOQ Header`s — use **`Deactivate Unit`** and create a new unit. |
| **Location Plan Standard** | Shared per-unit plan (`LPS-.#####`; scope `boq_header` + `boq_item` + optional `boq_item_stage`; `standard_qty_per_unit`, `standard_qty`, `is_explicit_zero`, `roster_mode`, `applicable_units`, `revision_no`). | `Draft → Approved → Superseded` via **`Approve Plan`** / **`Revise Plan`**. `roster_mode` = `All Active Units \| Explicit Roster`. Staged items require stage-scoped standards; direct claims on staged items are rejected. |
| **Location Unit Exception** | Unit-specific change (`LUE-.#####`; `exception_type`, `lines`, `net_delta_qty`, `payload_digest`, `idempotency_key`, evidence). | `Draft → Approved → Applied` via **`Approve Exception`** → **`Apply Exception`**. Types: `Zero-Net Redistribution` and `Contractual Scope Change`. Scope changes atomically create `BOQ Quantity Revision` + `Stage Plan Revision`; deductions that would cut below `max(accepted_qty, certified_qty)` fail closed for reconciliation. |
| **Location Measurement Policy** | Per `(boq_header, boq_item, boq_item_stage or DIRECT)` measurement rule (`LMP-.#####`; `measurement_mode`, `policy_version`, `effective_date`). | `Draft → Active → Superseded` via **`Approve Policy`** / **`Withdraw Policy`**. `measurement_mode` = `Location Based \| Aggregate \| Evidence Only` (`Evidence Only` contributes `0.00` payable). Operational states (`F1-R04`): `Enabled`, `Disabled`, `Suspended` (flag off with existing location history blocks new location writes while history stays readable). |
| **Progress Measurement** | Append-only dated measurement ledger (`PM-{boq_header}-{#####}`; `project`, `boq_header`, `measurement_type`, `measurement_date`, `period_cutoff_date`, `lines`, `supporting_evidence`, `status`). | `measurement_type` = `Opening Measurement \| Regular Period \| Dated Adjustment / Correction`; `status` = `Draft → Submitted → Accepted / Rejected`. Independent QS acceptance (`qs_accepted_by != submitted_by`); negative deltas require dated adjustment; only `Accepted` lines enter cutoffs. |
| **Contract Commercial Profile** | 1:1 commercial extension of `BOQ Header` (`CCP-{boq_header}`; `contract_reference`, `company`, `customer`, `currency`, `contract_type`, `vat_regime`, `vat_rate_pct`, `prices_include_vat`, `vat_withholding_regime`, `deduction_mode`, `deduction_calculation_mode`, `rounding_*`, `negative_ipc_invoicing_enabled`, policy links, deduction schedule/parity, `drafted_by` / `activated_by` / `finance_reviewed_*`). | `approval_state` = `Draft \| Active \| Amended`. Activation requires `Active` dual-role SoD (`activator != drafted_by`), `customer`, tolerance policy, locked header, and flag. `deduction_mode` = `none \| weighted`; `deduction_calculation_mode` = `Manual Verified Summary \| Policy Assisted \| Policy Enforced`; `vat_withholding_regime` = `None \| Full Employer Withholding (100%) \| Government Direct Remittance (20% of VAT)`; `negative_ipc_invoicing_enabled` is locked `0` in Phase 2 (`FD-06`). |
| **IPC Calculation** | Single-header certificate (`IPC-{boq_header}-{#####}`; `sequence_no` 0 for `IPC-000`; `items`, 17-component `financial_summary`, `measurement_snapshots`, `deduction_lines`, owner evidence, hashes, approval/verification fields, `linked_sales_invoice`, `active_invoice_lock`, supersession links, `ipc_number`). | Workflow `status` = `Draft \| Submitted for Certification \| Returned \| Consultant Signed — Pending Commercial Approval \| Pending Reconciliation \| Commercial Approved \| Opening Locked \| Rejected \| Superseded`. Orthogonal `invoicing_status` = `Not Applicable (Opening) \| Pending Invoice \| Draft Invoice Linked \| Invoiced \| Zero-Net Closed \| Invoice Cancelled — Re-issue Required`. `IPC-000` locks at `Opening Locked` and is never invoiceable (`DEC-11`). |
| **IPC Contract Certificate** | Multi-header contract-period certificate (`IPCC-{project}-{#####}`; `project`, `contract_reference`, `lead_boq_header`, `members` containing member `IPC Calculation`s, contract-level policies and one set of financial/deduction components). Member IPCs are read-only and cannot be invoiced standalone. | Same workflow `status` and `invoicing_status` sets as `IPC Calculation`. Unique `(project, contract_reference, certificate_number)` and `active_invoice_lock`. One combined certificate per contract-period with deductions applied once at contract level (`FD-17` / amended `DEC-01`). |
| **IPC Adjustment** | Post-approval correction (`IPCA-{boq_header}-{#####}`; `source_certificate_type`, target link, context fields, `adjustment_type`, `financial_effect`, `affected_boq_items`, policy deltas, adjusted net/manual flag, PDF evidence + SHA-256, approval/verification fields, replacement links). | `status` = `Draft \| Pending Finance Review \| Approved \| Rejected`. Created as `Pending Finance Review` when Finance verification is required; Finance verify seals `finance_verified_snapshot_sha256`; independent Commercial **`Approve Adjustment`** freezes/updates balances or atomically executes supersession; **`Reject Adjustment`** requires reason. `adjustment_type` = `Item Qty/Value Correction \| Financial Deduction/Retention Adjustment \| Item Reversal \| Full Certificate Supersession`; `financial_effect` = `Carry Into Next IPC \| Issue Supplementary/Credit Invoice \| Supersede Prior Unsettled Invoice`. |
| **Contract Held-Fund Pool** | Retention/held-fund liability pool (`CHFP-.#####`; `commercial_profile`, `contract_reference`, `deduction_type`, `pool_code`, balances, `booked_withholdings`, `settled_releases`, `active_reservations`, `available_amount`, `gl_balance`, `reconciliation_difference`). | `status` = `Draft Opening \| Active \| Closed \| Cancelled`. Opening requires Finance verification and GL reconciliation; releases reserve/settle against active pools. |
| **Contract Held-Fund Release** | Pool release tranche (`CHFR-.#####`; `pool`, `release_trigger`, `settlement_path`, amounts/splits, accounts, LG cover fields, evidence, finance/commercial/settlement hashes). | `status` = `Draft \| Pending Finance Verification \| Finance Verified \| Approved \| Settled \| Cancelled`; `settlement_state` = `Not Settled \| Settled \| Reversed`; `settlement_path` = `Cash Release \| Defect Offset \| Cash Against Retention LG`; `release_trigger` = `Initial Handover \| Final Handover + DLP \| Social Insurance Clearance \| Custom Multi-Tranche`. Independent **`Finance Verify`** → **`Commercial Approve & Reserve`** → **`Post Settlement`**, with reversal/cancel guards. |
| **Contract Bank Guarantee** | Bank LG lifecycle (`CBG-.#####`; native `bank_guarantee`, `issuing_bank`, `bank_credit_facility`, `lg_type`, face/called/cash-margin/cover fields, expiry and hash chain). | `status` = `Draft \| Issued \| Partially Reduced \| Extended / Renewed \| Released / Returned \| Liquidated \| Cancelled`; `lg_type` = `Bid Bond \| Performance Bond \| Advance Payment Guarantee \| Retention Guarantee`; `margin_classification` = `Current Asset \| Non-current Asset`. Governed events: Finance verify/classify → issuance → renewal → bank-endorsed reduction → margin refund → full return → employer call → expiry reminder; `Contract LG Reduction Request` / `Contract LG Amendment` support planned changes. |
| **Sales Invoice (summary billing)** | ERPNext financial document of record with custom fields `is_ipc_invoice`, child table `ipc_summary` (`Sales Invoice IPC Summary`), `ipc_cancellation_reason`, hidden unique `active_ipc_lock`; link back on certificate via `linked_sales_invoice` / `active_invoice_lock`; append-only `IPC Invoice Link Audit`. | `DEC-01`: exactly one certificate per IPC invoice; `DEC-02`: summary-only child row; `DEC-03`: `disable_rounded_total = 1` and gross/Net/Tax/cash tie-out; `DEC-04`: zero BOQ/stage/location detail rows; `DEC-10`: no automatic invoice creation. Draft link → submit (`Invoiced`) → cancel with mandatory reason (`Invoice Cancelled — Re-issue Required`) → re-issue. `FD-12`: gross > 0 with cash due 0 still invoices; `Zero-Net Closed` only when both gross and cash due are `0.00`. |

### 2.2 Supporting DocTypes

- **Certification support:** `IPC Calculation Item` (per-BOQ-item three-value reconciliation `system_calculated` / `owner_certified` / `approved`, tolerance/`VO Attention Required`, rate bands, progress retention `M`, Engine B/C audit fields), `IPC Financial Summary` (17 standardized components with system/owner/approved/variance and cumulative previous/current), `IPC Measurement Snapshot` (frozen stage/direct/location evidence manifest), `IPC Contract Certificate Member`, `IPC Deduction Line`, `IPC Negative Supply Carry`, `IPC Advance Settlement Evidence`, `IPC Invoice Link Audit`.
- **Contract policies/setup:** `Contract Quantity Tolerance Policy`, `Advance Recovery Policy`, `Retention Policy` (separate Initial/Final records), `IPC Financial Account Profile` + `IPC Financial Account Mapping`, `Contract Deduction Template` / `Contract Deduction Template Rule` / `Contract Deduction Rule` / `Contract Deduction Opening` / `Contract Deduction Cutover` / `Contract Deduction Type`.
- **Treasury/bank support:** `Bank Credit Facility`, `Contract LG Amendment`, `Contract LG Reduction Request`.
- **FD-21 support:** `Location Plan Standard Unit`, `Location Unit Exception Line`, `Project Location Audit`.

### 2.3 Financial Summary Components (17)

`Gross Certified Work (Original)`, `Gross Certified Work (Variations)`, `Gross Certified Value (Total)`, `Stockpiled Materials (Net)` (`تشوينات`), `Materials Price Differences` (`فروق أسعار`), `VAT Added`, `VAT Withheld`, `Advance Recovery`, `Initial Retention`, `Final Retention`, `Insurance / Social Insurance`, `Tax Withholding`, `Penalty / Liquidated Damages`, `Commercial Adjustment`, `Other Deductions / Additions`, `Tax Adjustment / Reference`, `Approved Net Payable`.

---

## 3. Database Integrity & Unique Indexes

### 3.1 The three active-lock unique indexes

| Table | Column | Index name | Purpose / definition |
|---|---|---|---|
| `tabSales Invoice` | `active_ipc_lock` | **`uq_si_active_ipc_lock`** | Single-column, non-prefix `UNIQUE` BTREE index. Stores `"<Source Certificate Type>::<certificate name>"` while a Draft or Submitted (`docstatus < 2`) IPC invoice is active; `NULL` for non-IPC, cancelled, or cleared rows. |
| `tabIPC Calculation` | `active_invoice_lock` | **`uq_ipc_active_invoice_lock`** | `UNIQUE` index created by `IPC Calculation.on_doctype_update()` (`ipc_calculation.py`). Holds the active linked `Sales Invoice` name or `NULL`. |
| `tabIPC Contract Certificate` | `active_invoice_lock` | **`uq_ipcc_active_invoice_lock`** | `UNIQUE` index created by `IPC Contract Certificate.on_doctype_update()` (`ipc_contract_certificate.py`). Holds the active linked `Sales Invoice` name or `NULL`. |

Related indexes: `uq_ipc_header_number` (`boq_header`, `ipc_number`), `idx_ipc_header_status`, `idx_ipc_header_seq`, `idx_ipc_project_invoicing`; `uq_ipcc_proj_contract_num` (`project`, `contract_reference`, `certificate_number`), `idx_ipcc_proj_contract_status`, `idx_ipcc_proj_contract_seq`; adjustment indexes `idx_ipca_header_status`, `idx_ipca_orig_ipc`, `idx_ipca_orig_cert`.

### 3.2 Schema-sync preservation & installer guarantee

Frappe schema sync can drop or replace custom-field unique indexes. The merged fix in `construction/install.py` (`setup_ipc_sales_invoice_integration`, registered in both `after_install` and `after_migrate`) guarantees preservation on every migrate/install:

1. **Preflight duplicate check** — `_preflight_active_ipc_lock_duplicates()` refuses migration if duplicate non-null `active_ipc_lock` values exist, with an explicit remediation message.
2. **Idempotent custom-field sync** — re-syncs `is_ipc_invoice`, `sb_ipc_summary`, `ipc_summary`, `ipc_cancellation_reason`, and hidden `active_ipc_lock` (`unique = 1`).
3. **Preserve healthy index** — `_ensure_sales_invoice_active_ipc_lock_index()` leaves an existing valid `uq_si_active_ipc_lock` untouched; refuses to auto-replace a malformed same-named index; adopts and renames a valid single-column unique index on `active_ipc_lock` if named differently; otherwise creates it via `add_unique`.
4. **Fail-closed verification** — confirms `uq_si_active_ipc_lock` is a single-column (`seq_in_index = 1`), non-prefix (`sub_part` null), `non_unique = 0`, BTREE/UNIQUE index on `Sales Invoice.active_ipc_lock`; raises if not.

### 3.3 App-layer + DB-layer duplicate blocking

- **App layer (`construction/services/ipc_invoice_bridge.py`):** before draft linking/submit, checks existing active `Sales Invoice` rows by `active_ipc_lock` and the certificate's `active_invoice_lock`; raises `DEC-01 violation: ... already linked to another active Sales Invoice` / `... is locked to active Sales Invoice ...`. Enforces `len(ipc_summary) == 1`, rejects opening/member/unapproved certificates, validates totals and settlement tie-out, locks certificate chains with `FOR UPDATE NOWAIT`, and cleans locks on cancel/draft delete. `ipc_register.py` separately verifies lock/link consistency and flags mismatches.
- **DB layer (MariaDB `UNIQUE`):** a second active invoice insert/update for the same certificate fails with duplicate-key `1062` on the unique index even if application code is bypassed; `NULL` values allow multiple non-active rows. The 4 offline + 4 DB regression tests cover repeated sync, fresh/legacy indexes, refusal of duplicate active locks, and allowance of `NULL`s.

---

## 4. Governance, Financial & Tax Decisions

### 4.1 Approved Business Decisions (`DEC-01`–`DEC-11`)

| ID | Approved decision | Implemented effect |
|---|---|---|
| **DEC-01** | One ERPNext `Sales Invoice` = one approved owner certificate for a period (single-header `IPC Calculation` or combined `IPC Contract Certificate`); never combine periods or duplicate invoices. | `len(ipc_summary) == 1`; standalone member invoicing blocked; three unique active-lock indexes; cancel/re-issue preserves `Commercial Approved`. |
| **DEC-02** | `Sales Invoice` carries summary only through `Sales Invoice IPC Summary`. | Auto-populated read-only summary row (`ipc_number`, periods, contract/project refs, gross/VAT/gross due, settlements, approved net payable, approval metadata, certificate link). |
| **DEC-03** | Option-1 gross tax-invoice bridge under `disable_rounded_total = 1`: `grand_total` ties to gross due incl. VAT; settlement deductions reconcile to cash due (`approved_net_payable`). | Server validation on `validate` / `before_submit` plus live Workbench/Finance banner; tolerance from `Contract Commercial Profile.rounding_tolerance`. |
| **DEC-04** | No construction detail on `Sales Invoice` when `is_ipc_invoice = 1`. | Forbids `boq_header`, `boq_structure`, `boq_item`, `boq_item_stage`, `is_progress_billing` on `Sales Invoice Item`; detail remains drill-down in linked certificate. |
| **DEC-05** | Advance recovery is contract-configured (not a fixed discount). | `Advance Recovery Policy` fields (`recovery_percentage`, `calculation_base`, ceiling, opening/remaining balance); separate revenue/liability treatment; no hardcoded 15%. |
| **DEC-06** | Initial retention is a separate contract-configured policy. | Separate `Retention Policy` (`Initial Retention`), summary component, cumulative balance; no hardcoded 5%. |
| **DEC-07** | Final retention is a separate contract-configured policy and never merged with Initial. | Separate `Retention Policy` (`Final Retention`), summary component, running balance, release trigger. |
| **DEC-08** | Deductions require a separate plan; Phase 2 builds manual-verified bridge first. | `Manual Verified Summary` remains the baseline; `Policy Assisted` / `Policy Enforced` are governed opt-ins via deduction templates/cutover/parity and dual attestation; no generic ungoverned formula/GL engine. |
| **DEC-09** | Negative IPC net may be invoiced only under explicit controls. | Negative net routes to `Pending Reconciliation` requiring three distinct stamps (QS + Commercial + Finance); invoicing remains blocked unless `negative_ipc_invoicing_enabled = 1` (locked `0` by `FD-06`). |
| **DEC-10** | Commercial approval precedes Finance invoicing; Finance creates `Sales Invoice` manually. | Zero automatic invoice generation; `Sales Invoice` save/submit requires linked `Commercial Approved` certificate with valid snapshot/hash. |
| **DEC-11** | `IPC-000` opening baseline is mandatory before regular IPCs (explicit zero opening for new contracts). | `is_opening_baseline = 1`, `sequence_no = 0`, Finance verification → Commercial `Opening Locked`, `invoicing_status = Not Applicable (Opening)`, never invoiceable. |

### 4.2 Owner-approved governance decisions (`FD-*`)

- **`FD-06` — Negative IPC lock:** `Contract Commercial Profile.negative_ipc_invoicing_enabled` is locked at **`0`** (`Carry Into Next IPC`) in Phase 2. Negative-net certificates use `Pending Reconciliation` and three-party reconciliation stamps; contractual delay penalties (`غرامة تأخير`) are **not** VAT-reducing Credit Notes. ERPNext Credit Notes (`is_return = 1`) and ETA linking rules are deferred to **Increment 4**.
- **`FD-07` — VAT regimes & invoice tie-out:** **Regime C (`Law 157/2025 General (14%)`)** is the default for new contracts; **Regime B (`Law 157/2025 Existing (36% x 14%)` = `5.04%`)** is supported for eligible pre-18-July-2025 contracts; also `Historical 5% Schedule Tax` and `Exempt / Other`. VAT withholding regimes: `None`, `Full Employer Withholding (100%)`, `Government Direct Remittance (20% of VAT)`. Option-1 3-voucher settlement-only bridge (`20%` direct VAT and `1%` WHT off invoice discounts) approved operationally (`Q1`–`Q4`); final Regime B ETA XML tag selection (`Opt B1 36% @ T1/V009` vs `Opt B2 T1/V010`) is deferred until ETA integration. `FD-12`: invoice required when gross due > 0 even if cash due is `0.00`; `Zero-Net Closed` only when both are `0.00`.
- **`FD-11` — Owner-certification authority & mid-contract cutover:** Replay is a **mid-contract cutover** using `IPC-000` opening balances followed by two consecutive internally prepared, Owner-certified, and commercially approved IPCs (`IPC-001`, `IPC-002`). The Owner/Consultant may record/edit certified cumulative quantity and/or certified net value per `BOQ Item`; the system retains `system_calculated`, `owner_certified`, variance, reason/evidence, and final `approved` values. Final approved values drive invoicing and next-IPC opening basis; variance requires explicit reason, explanation, and supporting evidence. External signed Owner/Consultant PDFs are **optional** private evidence and must never auto-approve the IPC. `Payment Entry` is posted only after final Commercial approval. `FD-11` remains **OPEN** until real-contract replay on `v16.localhost` completes at `0.00` tolerance (see **§9** and the [user guide](OWNER_IPC_END_TO_END_USER_AND_UI_TEST_GUIDE.md)).
- **`FD-20` — Weighted progress retention (`تعلية`):** Contract-configured `deduction_mode = none | weighted`. For civil rows, `progress_retention_pct` (`M`) uses **unrounded quantity-weighted** notes: `Σ(qty × note%) / Σ(qty)` (Method A primary); bottom-up Method B and implied percentage Method C are retained for audit/diagnostics; value-weighted comparison is shown where rates differ and reconciled by Commercial. The electrical proxy (`one minus average execution`) applies only where the approved exhibit specifies it. Accepted notes are frozen at certificate cutoff; later clearance affects the next period.
- **`FD-21` — Locations, plans & exceptions:** Physical-location hierarchy starts at compound → physical unit with stable codes mapped to the relevant BOQ; `Project Location`, `Location Plan Standard`, `Location Unit Exception`, and `Location Measurement Policy` govern repeated units. Strict 2dp `Decimal` (`ROUND_HALF_UP`), ordinary negative cumulative remeasurement (`resulting_cumulative_qty >= 0.00`) allowed without attachment, all 6 entry modes, unit-keyed opening targets, bilingual site matrix, dual-reader cutoff reconciliation, conditional location digest in `approved_snapshot_sha256`, and `Legacy Location Cutover Dry Run` support historical migration.

### 4.3 Extended operational approvals (`Q1`–`Q6`)

Owner operationally approved: **Q1** both Regime C and Regime B per profile; **Q2** Option-1 settlement-only bridge with Regime B ETA XML tag choice deferred; **Q3** `تشوينات` and `فروق أسعار` inside VAT/WHT base and Social Insurance post-VAT; **Q4** 3-voucher Option-1 CoA flow with `BOQ Item` dimension non-mandatory on IPC invoices; **Q5** `FD-06` penalty ≠ VAT Credit Note and `negative_ipc_invoicing_enabled = 0` with Credit Notes in Increment 4; **Q6** `FD-12` gross-vs-zero-net rule.

---

## 5. Security, SoD, Scope Context & Governed Fields

### 5.1 Non-bypass Segregation of Duties (SoD)

All SoD checks run server-side using explicit `tabHas Role` lookups (never `Administrator`/`System Manager` implicit elevation):

| Action | Required explicit role | Hard conflict |
|---|---|---|
| `Contract Commercial Profile` activation | `Contracts Manager`, `Accounts Manager`, or `Construction Owner` (also gated by flag/completeness) | Activator ≠ `drafted_by` |
| `Progress Measurement` QS accept/reject | `QS Engineer` with explicit project assignment and full `BOQ Header` read scope | `qs_accepted_by != submitted_by` (even if submitted on another's behalf; `Administrator` not bypassed) |
| `IPC-000` opening verify/lock | Finance: `Accountant` / `Accounts Manager`; Lock: `Contracts Manager` / `Construction Owner` | Locker ≠ Finance verifier; for non-zero opening, locker ≠ preparer |
| Certificate Finance verification | `Accountant` or `Accounts Manager` | Verifier ≠ preparer/submitter/consultant recorder as applicable; independent from Commercial approver |
| Certificate Commercial approval | `Contracts Manager` or `Construction Owner` | Approver ≠ preparer, submitter, consultant-evidence recorder, Finance verifier, or QS reconciler; valid Finance hash required |
| Negative-net 3-party stamps (`DEC-09`) | `QS Engineer` + `Contracts Manager`/`Construction Owner` + `Accountant`/`Accounts Manager` | Three **distinct** users; Commercial/Finance stamps cannot collide with QS or existing commercial approver/finance verifier |
| Post-approval `IPC Adjustment` | Finance verify: `Accountant` / `Accounts Manager`; Approve: `Contracts Manager` / `Construction Owner` | Preparer ≠ Finance verifier ≠ Commercial approver |
| Treasury release / bank guarantee / retirement | Finance verify vs Commercial approve/endorse; LG retirement Finance caller ≠ release preparer/commercial approver and Finance/Commercial approvers differ | Independent Finance/Commercial actors; settlement and hash checks |
| `Sales Invoice` cancellation | `Accountant` or `Accounts Manager` | Mandatory `ipc_cancellation_reason`; SoD from commercial approval enforced |

### 5.2 WP05 role-lookup recursion fix

In PR `#21`, the native list/query guard in [`wp05_guards.py`](../construction/services/wp05_guards.py) (`_install_native_list_guard`) previously called `_restricted(user)` before confirming the query was a protected permissioned lookup. Because `_restricted()` resolves roles/mandates via Frappe APIs that themselves query `Has Role`, role resolution could recurse into the same wrapped query engine. The fix reorders the guard so doctype/permission gating is checked first and `_restricted(user)` is evaluated **only** for protected native lookups with permissions applied. Role/mandate lookup queries now stay on the original query path without recursion, while protected denied/permitted and evaluator-failure cases still fail closed. Focused coverage lives in `tests_offline/test_phase1_wp05_query_wrapper.py`.

### 5.3 Semantic `finance_verified_on` validation & Draft invalidation

- **Root cause fixed:** Frappe loads `DATETIME` columns from the database as Python `datetime` objects while Desk `savedocs` submits JSON strings (and numerics can arrive as strings). Raw `!=` comparison falsely reported untouched server-controlled fields (notably `finance_verified_on`) as modified on Desk Save, blocking Draft edits after Finance verification.
- **Fix:** `ipc_service._same_governed_value(previous_value, current_value, fieldtype=...)` performs semantic comparison for `datetime`, `date`, `timedelta`, `Int`/`Check`, numeric (`Currency`/`Float`/`Percent`/Decimal), and text. It is used by `_enforce_server_controlled_fields` on `IPC Calculation`, `IPC Contract Certificate`, and `IPC Adjustment`.
- **Draft invalidation:** `invalidate_draft_finance_verification()` detects changed governed content or cleared stamps and clears `finance_verified_by` / `finance_verified_on` / `finance_verification_hash` (and Adjustment equivalents) on a Finance-verified Draft. Desk Save succeeds, the stamp is removed, and the workflow requires fresh **`Verify Finance`** before approval. Tests: `tests_offline/test_ipc_desk_save_fix_offline.py`.

### 5.4 Whole-BOQ vs location scope isolation

- **Whole-IPC fail-closed scope:** `boq_permissions._has_whole_ipc_wbs_visibility()` denies (`fail-closed`) any user with partial-WBS or partial-villa scope from seeing/acting on an IPC certificate, Adjustment, or register row; a Contract Certificate requires visibility of **all** member headers. `ipc_handoff` also authorizes complete BOQ reads strictly under `frappe.session.user`. Restricted callers without an active `User Scope Context` get zero register rows or a permission error.
- **Location-level isolation (`FD-21`):** `project_location_access.py` intersects four boundaries: FD-21 role matrix (`READ_ROLES`, `FULL_HEADER_ROLES`, `SITE_SCOPED_ROLES`), parent `BOQ Header` permission + Scope Context, `User Permission` rows for `Project Location`, and stored/requested project/header identity. Site Engineers see only assigned villas; full-header roles assigned only part of a header are denied (`location_scope_conflict`); hidden villas never leak identifiers, counts, or totals; only `Administrator` bypasses native permissions (System Manager is not a bypass). Used by document `has_permission` hooks, list/query conditions, Link search, APIs, reports, counts, previews, and exports.
- **Cutoff reconciliation authority:** QS/Commercial/Finance acting on certificates or accepting measurements must hold full `BOQ Header` read scope so whole-item tolerance/exposure and location-to-item cutoff reconciliation cannot miss hidden villas (`FD21-REV-03`).

---

## 6. Multi-App Deployment Profiles & Egypt/ETA Interoperability

### 6.1 Approved `installed_apps` profiles

`construction/services/execution_tree_rules.py::parse_installed_apps()` validates the raw `installed_apps` registry as a JSON list/tuple with no duplicates, non-empty string entries, and an **exact** match against `SUPPORTED_APP_PROFILES` (order is pinned; unknown apps, wrong order, missing `construction`, and duplicates fail closed):

1. **3-app:** `("frappe", "erpnext", "construction")`
2. **4-app (Egypt compliance):** `("frappe", "erpnext", "erpnext_egypt_compliance", "construction")` and `("frappe", "erpnext", "construction", "erpnext_egypt_compliance")`
3. **5-app (Egypt compliance + ETA simulator):**
   - `("frappe", "erpnext", "erpnext_egypt_compliance", "eta_simulator", "construction")`
   - `("frappe", "erpnext", "erpnext_egypt_compliance", "construction", "eta_simulator")`
   - `("frappe", "erpnext", "construction", "erpnext_egypt_compliance", "eta_simulator")`

`ADDITIVE_APP_NAMES = {"erpnext_egypt_compliance", "eta_simulator"}`; `SUPPORTED_APP_NAMES` is derived as the union of approved profiles. `frappe` remains first, `erpnext` second.

### 6.2 Authority-surface hook guard

`execution_tree_access._project_profile_source()` admits approved additive apps only through strict hook projection:

- Pinned vendor profiles still verify exact reviewed Frappe/ERPNext hook hashes and vendor handler source pins.
- For additive apps, `extract_hook_projection()` + `validate_hook_projection()` parse `hooks.py` deterministically (rejecting dynamic/conditional relevant registrations), reject authority-surface hooks (`has_permission`, `permission_query_conditions`, `doc_events` on authority DocTypes such as `Project`, `User`, `Role`, `Has Role`, `User Permission`, `DocPerm`, `Custom DocPerm`, `DocShare`, `Company`, `Cost Center`, `Department`, etc.), and reject unknown hook sources. Non-approved app names are rejected outside the reviewed profiles.
- Regression coverage: `tests_offline/test_execution_tree_rules.py` (all supported profiles + negatives) and `tests_offline/test_execution_tree_access_rules.py` (additive app accepted with strict projection; unapproved app and authority-surface hook rejected).

### 6.3 `eta_simulator` `before_install` note

`eta_simulator/hooks.py` registers `before_install = "eta_simulator.api.check_install"`. `check_install()` requires `frappe.local.site == "v16.localhost"` and developer mode, so direct `bench install-app eta_simulator` fails on any other site by design. Its README describes it as an optional local `v16` Desk app to exclude from deployed environments. Qualification used an in-memory runtime monkeypatch of `check_install` **only in the disposable bench**; this is not a deployable fix. Production deployments should exclude `eta_simulator` or its owner must change the guard. `eta_simulator` registers no database `doc_events`; it adds `doctype_js` for `BOQ Header` and an apps-screen/page route and did not interfere with IPC/Egypt hooks once registered.

### 6.4 Verified Egypt/ETA coexistence findings

- **Qualified stack (read-only exports, exact SHAs):** `frappe` `314dec450f` (16.65.0), `erpnext` `316a03a7b6` (16.63.0), `erpnext_egypt_compliance` `f7cd2aebcb` (16.1.0), `eta_simulator` `de8beb8ecd` (0.2.0), `construction` `34f7c627` (PR #21; PR #22 fixed the profile gate).
- **Schema/migrate/hooks:** double `migrate` exited 0; `uq_si_active_ipc_lock`, both bilingual print formats, custom fields/DocTypes/hooks coexisted; no duplicate custom fields, DocType definitions, or `override_doctype_class`; Sales Invoice `doc_events` from ERPNext, Egypt compliance (`before_submit` → `validate_eta_before_submit`), and Construction all imported with no duplicates/crashes.
- **Synthetic five-app FD-11 rehearsal:** `IPC-000 → IPC-001 (Owner override, SI submit/cancel/re-issue, Payment Entry) → IPC-002` passed for **Regime C 14%** and **Regime B 5.04%** with `0` reconciliation mismatches; duplicate active locks were blocked at app layer (`DEC-01 violation`) and DB layer (`1062` on `uq_si_active_ipc_lock`).
- **ETA behavior:** with no `ETA Connector` configured, `validate_eta_before_submit` no-ops safely; only `eta_exchange_rate = 1.0` was populated on IPC Sales Invoices while `eta_status`, UUID/signature/hash fields, `eta_cancellation_reason`, and `eta_details` stayed blank/empty. Before enabling a connector, full ETA company/branch/customer/item/UOM master data and mapping for the non-stock IPC summary item (`IPC-CONTRACT-WORKS`) are required.
- **Database matrix:** initial five-app run scored 89/96 with 7 errors all caused by `EXPECTED_APP_ORDER` rejecting the 5-app registry. PR `#22` added approved profiles; the isolated 5-app rerun passed **87/87** affected cases (2A 9/9, 2B 5/5, 2C 6/6, 2D 7/7, FD-21 integration 51/51, FD-21 concurrency 5/5, active-lock index 4/4) plus the 9/9 treasury cases already passing = **96/96**.

---

## 7. Frontend Workbench, Forms & Bilingual Localization

### 7.1 Commercial Reconciliation Workbench (`ipc_workbench.js`)

Loaded from `hooks.py` (`/assets/construction/js/ipc_workbench.js?v=5`) on saved `IPC Calculation` and `IPC Contract Certificate` forms (`mountWorkbench`/`configureCertificateForm`):

- **UI-15 — Item Override with `Supporting Evidence`:** the Override modal includes field `#ct-ov-evidence` (`name="supporting_evidence"`, `data-field="supporting_evidence"`, label `Supporting Evidence` / `المستند الداعم`, help text `Required when increasing above accepted measured quantity or tolerance ceiling.`). Client-side guard blocks save when qty exceeds accepted measured qty or tolerance ceiling without evidence, with message `Supporting evidence is required when certifying above accepted measured quantity or tolerance ceiling.`; payload sends `supporting_evidence` to `construction.api.ipc_api.save_ipc_workbench_overrides`, persisted on `IPC Calculation Item` and validated server-side. (Non-blocking observation: the workbench data payload omits saved evidence, so reopening the modal starts blank.)
- **UI-16 — Financial Summary / Commercial Adjustment editor:** button `Edit Financial Summary Overrides` / `تعديل تجاوزات الملخص المالي` opens a modal listing editable summary components with `Commercial Adjustment` first, input `Approved Override Amount`, `Override Reason Code`, `Override Reason`, and `Supporting Evidence`, explaining `Positive values enter the taxable invoice base; negative values are applied as settlement deductions. Enter 0 to reset.` Submit builds `summary_overrides` JSON (plus net override reason fields) for `save_ipc_workbench_overrides`. Financial Summary panel renders callouts: `Positive Commercial Adjustment — Taxable Invoice Base` (amount added to both net payable and expected invoice total), `Negative Commercial Adjustment — Settlement Deduction` (reduces net payable, leaves expected invoice total unchanged), `Zero Commercial Adjustment — Neutral`.
- **PR #15 callouts:** `Opening External Reconciliation (IPC-000)` panel shows invoiced/collected/auto-computed AR balance/ref/evidence, lock state (`Opening external reconciliation is locked with IPC-000.`) and missing-ref warning; Commercial Adjustment callout covers invoice-base vs settlement split.
- **Frozen/read-only guards:** terminal states (`Commercial Approved`, `Opening Locked`, `Rejected`, `Superseded`) call `frm.set_read_only()`; `can_edit_overrides` from server gates Override/Financial Summary editing; `canEditFinancialSummary()` additionally checks non-member/non-terminal status. Member IPCs of a Contract Certificate are read-only with no duplicate workflow buttons. Terminal/immutable checks are duplicated server-side.
- **Buttons:** `Refresh Workbench`, `Print Bilingual Certificate` (selects `Construction Bilingual IPC Calculation` or `Construction Bilingual IPC Contract Certificate`), `Preview Owner Signed PDF` (modal: Owner IPC Reference, SHA-256, embedded same-origin private viewer), `Create IPC Adjustment` (visible only for eligible `Commercial Approved` non-opening top-level cert), and state-gated `Workflow` actions.
- **Additional Desk surfaces:** `ipc_adjustment.js`, `ipc_calculation.js`, `ipc_calculation_list.js`, `ipc_contract_certificate.js`, `ipc_contract_certificate_list.js`, `ipc_sales_invoice.js`, `boq_header.js`, `contract_commercial_profile.js`, `contract_deduction_cutover.js`, `contract_bank_guarantee.js`, `contract_held_fund_release.js`, `contract_held_fund_pool.js`, `contract_held_fund_pool_list.js`, `contract_lg_amendment.js`, `contract_lg_reduction_request.js`, `progress_measurement.js`, `location_progress_matrix.js`, `project_location.js`, `project_location_list.js`, `location_plan_standard.js`, `location_unit_exception.js`, `location_measurement_policy.js`, `location_progress_report.js`, and the `IPC Register and Contract Financial Status` report UI.

### 7.2 `IPC Adjustment` form context pre-fill (`ipc_adjustment.js`)

- On new forms, `prefillAdjustmentContext()` fills mandatory context **before first Save** (`boq_header`, `project`, `company`, `customer`, `currency`) from the selected source certificate.
- For `IPC Calculation`, it fetches only fields that exist on that DocType (`boq_header`, `project`, `company`, `customer`, `currency`, `commercial_profile`) — removing the HTTP 417 `Field not permitted in query: contract_reference` — then resolves `contract_reference` from `Contract Commercial Profile.contract_reference`, falling back to `BOQ Header.contract_ref` (or the BOQ Header name).
- For `IPC Contract Certificate`, it fetches `lead_boq_header`, `project`, `company`, `customer`, `currency`, `contract_reference` directly.
- Server `before_validate` (`ipc_adjustment.py::_populate_context_from_source`) reapplies the same context on save; terminal `Approved`/`Rejected` records are read-only; negative supplementary/credit effects show the orange **FD-06 notice**.

### 7.3 Arabic localization & Stage-2 contract pins

- **Catalog:** `construction/locale/ar.po` contains **3,728** translation entries (excluding header); UI strings for the Workbench, forms, statuses, and dialogs are wrapped with `__()` and translated (including the PR #21 additions `تعديل تجاوزات الملخص المالي`, `المستند الداعم`, positive/negative/zero Commercial Adjustment callout titles). **Footnote:** `3,728` is `parse_po_file()`'s catalog counter; raw `^msgid ` lines in `ar.po` = **3,729** because `parse_po_file()` filters out the empty PO header `msgid ""` at line 6 (see [gates/ar-po-msgid-count.log](evidence/owner-ipc-pr23-verification/gates/ar-po-msgid-count.log) and [gates/SUMMARY.md](evidence/owner-ipc-pr23-verification/gates/SUMMARY.md)).
- **Gate script:** `scripts/check_localization_gates.py` enforces the Stage-2 current contract (`CURRENT_CONTRACT_ID = "stage2-current-contract/2026-12-20-owner-ipc-v2-integrity"`, constants `CURRENT_EXPECTED_GATE`, `CURRENT_EXPECTED_MODULES`, `CURRENT_SOURCE_PINS`). Current expected gate: `catalog = 3728`, `files = 524`, `wrapped = 3365`, `json_labels = 89`, `missing = 0`; dry-run `total = 4337`, `created = 0`, `updated = 0`, `skipped = 4337`, `drift = 0`; 11 localized test modules totaling 283 tests. `CURRENT_SOURCE_PINS` pins SHA-256 digests of `ar.po`, `localization_manifest.json`, vendor catalogs/deltas, approved overrides CSV, and covered lists; a changed source artifact invalidates the frozen counts (fail closed).
- **Measurement record:** `construction/tests/tools/stage2_current_measurements.json` records the current measurement contract and review history (`latest_review_utc` 2026-12-19; builder re-measurement M2G status pending owner/tester review). `construction/data/localization/localization_manifest.json` and `freshness_evidence.json` carry the corresponding `construction_po_sha` / `freshness_sha` bindings and packaged row counts (4,337). `scripts/lint_translation_writes.py` guards translation write atomicity.

### 7.4 Bilingual print formats

| Print format | DocType | Type | Key content |
|---|---|---|---|
| **`Construction Bilingual IPC Calculation`** | `IPC Calculation` | Jinja (module `Construction`) | Cover sheet + 5 KPI boxes, financial bridge + Amount in Words (EN/AR), signatures, Columns `A–R` schedule, evidence index; optional audit appendix via `&include_audit_appendix=1`. |
| **`Construction Bilingual IPC Contract Certificate`** | `IPC Contract Certificate` | Jinja (module `Construction`) | Same package aggregated across member BOQ Headers with contract-level subtotals/signatures. |

Columns `A–R`: `A #`, `B Ref`, `C Description (EN+AR)`, `D UOM`, `E Unit Qty`, `F Contract Qty`, `G Rate`, `H Contract Val`, `I Prior Qty`, `J Period Qty`, `K Curr Cum Qty`, `L Gross Val`, `M Ded %` (`نسبة الاستقطاع`), `N Ded Val`, `O Note`, `P Net Val`, `Q Book`, `R Page`. The PR #20 fix preserves the `context` argument through the WP05 `_print_context` wrapper so `/printview` runs without HTTP 500 while still enforcing authorization.

---

## 8. Verification Matrix & Local Developer Commands

### 8.1 Verified baseline (`217f078c`)

| Gate | Exact result |
|---|---|
| **Offline Python suite** (`tests_offline`) | **977 passed, 107 subtests passed, 0 failed** (PR #22; PR #21 recorded 952 passed + 107 subtests). |
| **Non-browser JS suite** (19 files on `9cb721ac`, excludes browser-only `test_browser_scope.js` and property test) | **231 passed, 0 skipped, 0 failed** on the `apps/` layout with sibling `frappe@314dec450f` + `erpnext@316a03a7b6` (231 tests, 13 suites); separate `test_print_settings_properties.js` **35 passed, 0 skipped, 0 failed** with exact `NODE_PATH`; on PR #24 (`d1a50870`) the JS suite including new regression tests + print properties totals **270 passed**. Earlier isolated runs reported **226 passed, 5 skipped** because 5 `skipWithoutVendor(t)` dispatcher-probe tests in `test_timesheet_designation_client.js` skip when the pinned sibling `frappe` `script_manager.js` (SHA-256 `e7204be9...`) is absent. Evidence: [gates/SUMMARY.md](evidence/owner-ipc-pr23-verification/gates/SUMMARY.md), [gates/js-skip-analysis.md](evidence/owner-ipc-pr23-verification/gates/js-skip-analysis.md), [gates/js-non-browser.log](evidence/owner-ipc-pr23-verification/gates/js-non-browser.log), [gates/js-print-properties.log](evidence/owner-ipc-pr23-verification/gates/js-print-properties.log). |
| **Print property tests** (`test_print_settings_properties.js`, fast-check) | **35 passed, 0 failed, 0 skipped** (9 suites; exact `NODE_PATH` command in [gates/js-print-properties.log](evidence/owner-ipc-pr23-verification/gates/js-print-properties.log)). |
| **Database integration — 3-app stack** | **96 passed, 0 errors, 0 failures**: 92 integrated cases (IPC 2A+2B+2C 20/20 [9+5+6], IPC 2D 7/7, FD-21 integration 51/51, FD-21 concurrency 5/5, Treasury live 4/4 + Stage-2 live 5/5 = 9/9) plus 4 separate active-lock unique-index DB regressions = **96**. |
| **Database integration — 5-app stack** (`frappe`, `erpnext`, `erpnext_egypt_compliance`, `construction`, `eta_simulator`) | **96/96**: initial qualification 89/96 (7 errors from `parse_installed_apps`), fixed by PR #22; affected rerun **87/87** (2A 9/9, 2B 5/5, 2C 6/6, 2D 7/7, FD-21 integration 51/51, FD-21 concurrency 5/5, active-lock index 4/4) + Treasury **9/9** (live 4 + Stage-2 live 5, passed in initial run) = **96/96**. |
| **Desk UI UAT (`UI-01`–`UI-26`, EN + Arabic RTL)** | **26/26 rows PASS live on the 5-app stack** (`verify5app.localhost`, disposable bench; each row under [ui/](evidence/owner-ipc-pr23-verification/ui/) has screenshot(s), redacted `evidence.json`, `console.log`, and `record.md`). **`UI-19`, `UI-23`, and `UI-25` initially hit 2 real code defects on `9cb721ac` and pass after PR #24 (`d1a50870`)** (5-app `doctype_js` concatenation error on Sales Invoice; GET-only Treasury read endpoint called without `type: "GET"`). Observations: `UI-11` direct-item matrix exposes no editable stage columns (`stages=[]`/`cells={}`; Item 4 location rows completed via Desk `Add Raw Measurement Entry`); `UI-15` Override modal prefills uncapped `Committee Cap Qty` as `0` (cleared to blank before save because `0` caps qty to `min(qty, 0)`). Evidence summaries: [ui/SUMMARY_01_17.md](evidence/owner-ipc-pr23-verification/ui/SUMMARY_01_17.md), [ui/SUMMARY_18_26.md](evidence/owner-ipc-pr23-verification/ui/SUMMARY_18_26.md). |
| **GitHub CI jobs** | **4/4 green** on PR #21/#22: `Frappe Linter`, `Vulnerable Dependency Check`, `Server` (CI), `Stage-2 evidence protocol (round trip + CLI matrix)`. |
| **Localization gates** | `errors=0`, `extract.missing=0`, `raw_text.missing=0`, catalog 3,728 (with vendor sibling trees available; `--ci-source-only` in isolated worktree reports expected `vendor-absent`). |
| **Static checks** | Ruff 0.8.1 check/format, ESLint 8.44.0, Prettier 2.7.1, `pre-commit run --all-files`; `lint_scope_metadata.py` PASS (67 DocTypes); `schema_drift_checker.py` PASS (69 schema-owning DocTypes, 1 override-only folder); `ai_context_check.py` 12/12 checks PASS (bundled JS 231 passed, 0 failed on the `apps/` layout); `git diff --check` clean. Evidence: [gates/static-gates.log](evidence/owner-ipc-pr23-verification/gates/static-gates.log). |
| **Five-app FD-11 synthetic rehearsal** | Regime C 14% and Regime B 5.04% `IPC-000 → IPC-001 → IPC-002`, owner override, SI cancel/re-issue, Payment Entry, `mismatch_count = 0`; app and DB duplicate locks blocked. |

> **Release gate still open:** Real-contract `FD-11` replay on `v16.localhost` (see [§9.1](#91-fd-11-real-contract-pilot-prerequisites-on-v16localhost)). Synthetic and CI evidence do not establish customer acceptance.

### 8.2 Copy-paste local commands

Run from the repository root (`apps/construction`) unless noted. Use your bench virtualenv Python (`$BENCH/env/bin/python`) or the active environment; set `F44_PINNED_VENDOR_ROOT` to your bench `apps/` directory (containing pinned `frappe` and `erpnext` checkouts).

**Layout portability (required for offline/JS gates):** The offline Python (`tests_offline`) and JS commands require the bench `apps/construction` layout with real sibling vendor checkouts `apps/frappe@314dec450f578db4f4cd1987b152563648b32010` and `apps/erpnext@316a03a7b660b672b40f23c75c920128a924669e` — actual clones, **not symlinks escaping the checkout root** (`execution_tree_access._read_regular_source` resolves paths and rejects a source that escapes its canonical app root). In an isolated worktree without sibling vendor trees the offline suite was **3 failed, 973 passed, 1 skipped, 107 subtests passed**; the exact failing node IDs were `tests_offline/test_execution_tree_access_rules.py::test_supported_vendor_profiles_deny_unknown_and_mixed_combinations`, `tests_offline/test_execution_tree_access_rules.py::test_company_restriction_handler_source_is_bound_and_drift_denied`, and `tests_offline/test_fd21_reporting_cutover_offline.py::test_reporting_export_sql_projections_match_real_schema`, and the 1 skipped node was `tests_offline/test_ipc_slice_3a_settlement_offline.py::test_native_ledger_field_projections_match_installed_vendor_schema` (`ERPNext vendor checkout is not available`; it runs and passes in the `apps/` layout). Evidence: [gates/pytest-isolated-worktree-check.log](evidence/owner-ipc-pr23-verification/gates/pytest-isolated-worktree-check.log), [gates/pytest-offline.log](evidence/owner-ipc-pr23-verification/gates/pytest-offline.log).

```bash
# 1. Pre-commit hooks (whitespace, AST/JSON/YAML, Ruff 0.8.1, Prettier, ESLint, scope metadata)
pre-commit run --all-files

# 2. Static governance / context / schema / translation gates
python3 scripts/lint_scope_metadata.py
python3 scripts/schema_drift_checker.py
python3 scripts/lint_translation_writes.py
F44_PINNED_VENDOR_ROOT="<bench>/apps" python3 scripts/ai_context_check.py
git diff --check

# 3. Localization gate (full check needs sibling frappe/erpnext trees for vendor catalogs)
GITHUB_ACTIONS=true python3 scripts/check_localization_gates.py --ci-source-only

# 4. Full offline Python suite (expect 977 passed, 107 subtests passed)
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest -q tests_offline

# 5. Non-browser JS suite (from construction/tests; apps/ layout with sibling
#    frappe@314dec450f + erpnext@316a03a7b6 expects 231 passed, 0 skipped)
cd construction/tests
node --test $(ls *.js | grep -v '^test_browser_scope\.js$' | grep -v '^test_print_settings_properties\.js$')

# 6. Print property tests (provide NODE_PATH with fast-check; expect 35 passed)
NODE_PATH="<node_modules-with-fast-check>" node --test test_print_settings_properties.js
```

**Desk/database integration suites** (run in a disposable bench/site; never against production; see [user guide](OWNER_IPC_END_TO_END_USER_AND_UI_TEST_GUIDE.md) for UAT steps):

```bash
# Core IPC / FD-21 suites (expect 9, 5, 6, 7)
for m in test_ipc_slice_2a test_ipc_slice_2b test_ipc_slice_2c test_ipc_slice_2d; do
  bench --site <disposable-site> run-tests --module "construction.tests.$m"
done

# FD-21 integration (51) and concurrency (5)
FD21_RUN_INTEGRATION=1 bench --site <disposable-site> run-tests --module construction.tests.test_fd21_integration
FD21_RUN_CONCURRENCY=1 bench --site <disposable-site> run-tests --module construction.tests.test_fd21_concurrency

# Treasury live (4) and Stage-2 live (5) — require seeded applied profile/cutover/frozen shadows
RUN_LIVE_HELD_FUND_RACE=1 HELD_FUND_LIVE_PROFILE=<profile> HELD_FUND_LIVE_CUTOVER=<cutover> \
  bench --site <disposable-site> run-tests --module construction.tests.test_ipc_slice_3c_live
RUN_LIVE_SLICE3C_STAGE2=1 RUN_LIVE_STAGE2_RACE=1 \
  bench --site <disposable-site> run-tests --module construction.tests.test_ipc_slice_3c_stage2_live

# Active-lock unique-index DB regressions (4; destructive/restorative on disposable site only)
IPC_LOCK_INDEX_DB_REGRESSION=1 IPC_LOCK_INDEX_DISPOSABLE_SITE=<disposable-site> \
  bench --site <disposable-site> run-tests --module construction.tests.test_ipc_active_lock_unique_index_db
```

On a **five-app stack**, install/register apps in an approved order (e.g., `frappe`, `erpnext`, `erpnext_egypt_compliance`, `construction`, `eta_simulator`), `bench migrate` twice, confirm exactly one `uq_si_active_ipc_lock` unique index, both bilingual print formats enabled, then run the same 96-test matrix. Do not deploy the `eta_simulator` qualification monkeypatch.

### 8.3 Independent verification evidence & deterministic seed (PR #23)

Committed redacted evidence bundle for the independent verification pass (`9cb721ac`; PR #24 `d1a50870` for `UI-19`/`UI-23`/`UI-25`): [docs/evidence/owner-ipc-pr23-verification/](evidence/owner-ipc-pr23-verification/) — [env-manifest.json](evidence/owner-ipc-pr23-verification/env-manifest.json), [SHA256SUMS](evidence/owner-ipc-pr23-verification/SHA256SUMS), [db-3app/RESULTS.md](evidence/owner-ipc-pr23-verification/db-3app/RESULTS.md) (`96 = 9+5+6+7+51+5+4+5+4`), [db-5app/RESULTS.md](evidence/owner-ipc-pr23-verification/db-5app/RESULTS.md) (`96 = 9+5+6+7+51+5+4+5+4`), [gates/SUMMARY.md](evidence/owner-ipc-pr23-verification/gates/SUMMARY.md), [ui/](evidence/owner-ipc-pr23-verification/ui/) (`UI-01/` … `UI-26/`), and [seed/](evidence/owner-ipc-pr23-verification/seed/) (`seed-manifest.json`, `seed-run.log`, `users-roles.md`). Deterministic redacted seed script: [scripts/seed_owner_ipc_verification.py](../scripts/seed_owner_ipc_verification.py) (passwords read only from `OWNER_IPC_SEED_PASSWORD`; none stored or logged). Checksums are verified with `(cd docs/evidence/owner-ipc-pr23-verification && sha256sum -c SHA256SUMS)`.

---

## 9. Roadmap & Open Items Before Next Feature / Increment 4

### 9.1 `FD-11` real-contract pilot prerequisites on `v16.localhost`

All five operational gaps remain **OPEN** until cleared with real Commercial/Finance/Technical Office inputs (synthetic `ZZ-*` data cannot close `FD-11`):

1. **Real Employer/Owner `Customer`** under the operating company (`Elrefae`) linked to the receivable control account — no real non-synthetic customer exists yet.
2. **Real pilot `Project`** under `Elrefae` with that `Customer`, contract start/end dates, and `percent_complete_method = "Manual"`.
3. **Real Locked `BOQ Header`(s) + `Original Lock` baseline + Active `Contract Commercial Profile`** from signed contract exhibits (`orig_lock_items = contract_items`; locked status; active profile; tolerance/advance/separate initial & final retention policies; confirmed VAT regime).
4. **Four distinct Elrefae-scoped SoD users** with whole-project/whole-BOQ scope: Site/PM, independent `QS Engineer`, Commercial (`Contracts Manager` / designated `Construction Owner`), and Finance (`Accountant` + `Accounts Manager`).
5. **Official Egyptian VAT template, CoA settlement accounts, and clean summary billing `Item`:** replace/disable placeholder `Egypt Tax - E` (`10% GST`); create `VAT 14% - Regime C` and/or `VAT 5.04% (36% x 14%) - Regime B` templates; add output VAT payable, direct-remittance receivable, WHT receivable, customer advance liability, initial/final retention receivable accounts; provide non-stock sales item `IPC-CONTRACT-WORKS` without synthetic naming.

Also enable `enable_progress_measurement_ledger = 1` and `enable_ipc_certification = 1` (keep `enable_stage_plan_revisions = 1`, `enable_scope_context = 1`, `enable_option_b_report_access_bypass = 0`, `enable_project_locations = 1` for FD-21) only after disabled-flag negative checks. Execute `IPC-000` → `IPC-001` → `IPC-002` at `0.00` tolerance with the 6-check scorecard in the [user guide](OWNER_IPC_END_TO_END_USER_AND_UI_TEST_GUIDE.md) (Part C.3) and record only redacted/anonymized scorecard evidence per the [confidentiality policy](ai/OWNER_CONFIDENTIALITY_POLICY.md).

### 9.2 Deferred to Increment 4 / next increment

- **`FD-06` Credit Notes (`is_return = 1`):** tax-advisor/Finance-validated ETA Credit Note schema mapping, prior-invoice UUID reference linking, reversal/correction evidence, and penalty-vs-supply-reversal separation. `negative_ipc_invoicing_enabled` stays hard-locked at `0` until this is reviewed and released.
- **Regime B ETA XML tags:** choose/implement final XML encoding (`Opt B1 36% @ T1/V009` vs `Opt B2 T1/V010`, with ETA tax-type/subtype review) when ETA integration is enabled; confirm with licensed Egyptian tax advisor before first live ETA filing.
- **Full Treasury Bank-master end-to-end Desk creation:** seed `IPC Financial Account Profile`/mappings, `Contract Deduction Cutover`/`Contract Deduction Type`, `Bank`, `Bank Account`, `Bank Credit Facility`, and native `Bank Guarantee` masters, then exercise full Pool → Release → Guarantee → Settled Retention-LG Retirement creation in Desk (UI-25 was verified as a smoke test only).
- **3B `Policy Assisted` Desk parity fixture:** seed an applied profile/cutover with Finance-frozen two-period reference shadow and verify `deduction_parity_status = Passed` / assisted activation and rule-driven parity end-to-end in Desk (UI-18 Desk run verified carry-forward on a manual profile only).
- **Tracked hardening items (`GAP-CODE-01`) and ETA readiness:** consider same-day timestamp precision on Payment Entry gate, new-Draft protected-child guard before first save, held-fund vs guarantee `NOWAIT` lock-order review, manual-mode VAT stale-warning behavior, and ETA master-data/item/UOM mapping before enabling an `ETA Connector`.

---

## 10. Superseded / Historical Planning Archive Index

The following files are historical planning/design records superseded operationally by this technical reference and the [v2.0 Owner IPC End-to-End User & UI Test Guide](OWNER_IPC_END_TO_END_USER_AND_UI_TEST_GUIDE.md). Consult them for original rationale and worked examples; do not treat dated open decisions or statuses in them as current.

| Historical document | Original purpose | Current authority |
|---|---|---|
| [PHASE2_IPC_PLAN.md](ai/work-items/construction-erp/planning/PHASE2_IPC_PLAN.md) | Original Phase 2 implementation blueprint, `DEC-01`–`DEC-11`, `AD-01`–`AD-07`, `FD-01`–`FD-21`, slices and traceability. | §2–§4 of this reference; user guide. |
| [PHASE2_IPC_OPERATIONAL_RUNBOOK.md](ai/work-items/construction-erp/planning/PHASE2_IPC_OPERATIONAL_RUNBOOK.md) | Operational rollout, opt-in/pause policy, monthly cycle, adjustment playbook, register reconciliation, FD-11 worksheet. | User guide Part B/C; §9.1 here. |
| [PHASE2_IPC_TAX_FINANCE_CLOSURE_PACK.md](ai/work-items/construction-erp/planning/PHASE2_IPC_TAX_FINANCE_CLOSURE_PACK.md) | Tax/Finance closure pack (`Q1`–`Q6`), ETA SDK tax codes, Option-1 CoA blueprint, sign-off sheet. | §4.2–§4.3 here. |
| [PHASE2_IPC_ARCHITECTURE_DECISION_REPORT.md](ai/work-items/construction-erp/planning/PHASE2_IPC_ARCHITECTURE_DECISION_REPORT.md) | Architecture options and decision analysis. | §2–§4 here. |
| [PHASE2_IPC_OWNER_FORMAT_DUAL_LAYER_PLAN.md](ai/work-items/construction-erp/planning/PHASE2_IPC_OWNER_FORMAT_DUAL_LAYER_PLAN.md) | Owner certificate format and dual-layer design (FD-17–FD-21 framing). | §2, §4 here; FD-21 implementation. |
| [PHASE2_IPC_TWO_CERTIFICATE_ILLUSTRATIVE_WALKTHROUGH.md](ai/work-items/construction-erp/planning/PHASE2_IPC_TWO_CERTIFICATE_ILLUSTRATIVE_WALKTHROUGH.md) | Illustrative two-certificate numeric walkthrough used for Slice 2D tests. | §8 verification; user guide FD-11 checklist. |
| [PHASE2_IPC_SCREENSHOT_EVIDENCE_HANDOFF.md](ai/work-items/construction-erp/planning/PHASE2_IPC_SCREENSHOT_EVIDENCE_HANDOFF.md) | Owner screenshot evidence analysis and open FD notes. | Historical context only. |
| [PHASE2_IPC_SESSION_CONSOLIDATED_HANDOFF.md](ai/work-items/construction-erp/planning/PHASE2_IPC_SESSION_CONSOLIDATED_HANDOFF.md) | Consolidated decision/handoff record (includes FD-20 resolution). | §4.2 here. |
| [FD11_PILOT_REPLAY_PREPARATION_KIT.md](ai/work-items/construction-erp/planning/FD11_PILOT_REPLAY_PREPARATION_KIT.md) | FD-11 pre-flight audit, five operational gaps, exhibit intake templates, 6-check `0.00` scorecard. | §9.1 here; user guide Part C.3. |
| [FD11_OWNER_CERTIFICATION_REVISION_VERIFICATION_2026-12-08.md](ai/work-items/construction-erp/planning/FD11_OWNER_CERTIFICATION_REVISION_VERIFICATION_2026-12-08.md) | FD-11 Owner-certification revision verification (external PDF optional). | §4.2 (`FD-11`) here. |
| [FD11_SYNTHETIC_REHEARSAL_BRIEF_FOR_ONLINE_AGENT_2026-12-08.md](ai/work-items/construction-erp/planning/FD11_SYNTHETIC_REHEARSAL_BRIEF_FOR_ONLINE_AGENT_2026-12-08.md) | Synthetic rehearsal brief for FD-11 workflow mapping. | Historical context only. |
| [IPC_CONTEXT_HANDOFF.md](ai/work-items/construction-erp/planning/IPC_CONTEXT_HANDOFF.md) | Initial IPC context handoff and open decisions. | Historical context only. |
| [PHASE1_HANDOFF_TO_IPC.md](ai/work-items/construction-erp/planning/PHASE1_HANDOFF_TO_IPC.md) | Phase 1 → Phase 2 IPC handoff notes. | Historical context only. |
| [deductions-financial-relationships-plan.md](ai/work-items/construction-erp/planning/deductions-financial-relationships-plan.md) | Separate Deductions Plan boundary (`DEC-08`) and future automated deduction/GL work. | §4.1 (`DEC-08`), §9.2. |
| [PHASE2_IPC_USER_GUIDE.md](PHASE2_IPC_USER_GUIDE.md) | Earlier bilingual operator guide (Slice 2A–2D baseline). | Superseded by the [v2.0 user/UAT guide](OWNER_IPC_END_TO_END_USER_AND_UI_TEST_GUIDE.md). |
| [UI_WIRING_PLAN.md](release_test/UI_WIRING_PLAN.md) | PR #16–#18 Desk action/API wiring reference. | §7 here; kept as implementation detail. |
| [SUPPORT_ASSISTED_PROCEDURES.md](release_test/SUPPORT_ASSISTED_PROCEDURES.md) | Slice 3B/3C support-assisted setup procedures. | §7 here; kept as operator procedure reference. |
