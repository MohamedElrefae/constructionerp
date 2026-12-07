# Phase 2 IPC Architecture Review & Decision Report

**Document Status:** Architecture Review & Decision Pack (zero code, DocTypes, schemas, migrations, or site changes executed; all future site work strictly confined to `v16.localhost`)  
**Date:** 2026-12-02  
**Author Role:** Software Architect  
**Product:** Construction ERP custom app on Frappe / ERPNext v16 (MariaDB / InnoDB)  
**Repository Baseline:** `MohamedElrefae/constructionerp`, branch `develop` at commit `ba73f9e1f986795f2914712e6da0ba05fa77b2ef`  
**Target Domain:** Egyptian Government Direct Contracts (`عقد مباشر` — indicative/remeasured BOQ, Arabic/English bilingual certification and statutory invoicing) and Private Fixed BOQ contracts  
**Strategic Priority:** **Interim Payment Certificate (IPC) is the core commercial selling point of the Construction ERP app.**

---

## Self-Contained Context Block (For Management & External Online AI Reviewers)

> **Reader Note:** This document is intentionally **100% self-contained**. All approved business decisions (`DEC-01`–`DEC-11`), verified Phase 1 codebase behaviors, API contracts, schema constraints, worked examples, and unresolved policy questions are inlined directly below so both management stakeholders and stateless external AI reviewers (such as Perplexity) can evaluate the architecture end-to-end without access to local repository files. Code locations are cited as inline references (for example, `construction/services/progress_measurement.py:2765`).

### Machine-Scannable Architecture Profile
- **Platform Stack:** Frappe Framework v16 + ERPNext v16 + MariaDB (InnoDB `REPEATABLE READ`), custom app `construction`.
- **Financial Document of Record (`DEC-10`):** ERPNext `Sales Invoice`, manually created and posted by Finance after Commercial/Contracts approves an IPC.
- **Construction Evidence Layer:** New Phase 2 `IPC Calculation` evidence hierarchy in `construction`, built over Phase 1 `BOQ Header`, `BOQ Item`, `BOQ Item Stage`, `BOQ Quantity Revision`, `Stage Plan Revision`, `Execution Breakdown Node`, and `Progress Measurement`.
- **Billing Model (`DEC-01`–`DEC-04`):** Strictly `1 Sales Invoice = 1 IPC`; summary-only `Sales Invoice IPC Summary` child table on `Sales Invoice` (zero BOQ/WBS/Stage/measurement/formula lines copied onto `Sales Invoice`); server-enforced `Sales Invoice` total tie-out to approved IPC net payable.
- **Deductions Boundary (`DEC-08`):** Generic automated deduction/tax/GL calculation formulas are explicitly excluded from Phase 2 implementation pending a separate signed Deductions Plan; however, **typed summary buckets and running cumulative balances** are required now so pilot certificates reconcile end-to-end.

### Epistemic Legend
- **`[CODE-VERIFIED FACT]`** — Directly observed in `MohamedElrefae/constructionerp` source code on `develop` at `ba73f9e` or verified repository planning artifacts.
- **`[APPROVED BUSINESS DECISION]`** — Formally approved business rule (`DEC-01` through `DEC-11`, approved 2026-12-01).
- **`[ARCHITECTURAL RECOMMENDATION]`** — Proposed engineering design resolving draft contradictions and codebase gaps.
- **`[OPEN DECISION]`** — Decision requiring Management (`AD-01`–`AD-05`) or Finance/Commercial/HoE (`FD-01`–`FD-07`) confirmation before Slice 2A engineering begins.

---

## 1. Executive Summary & 1-Page Decision Scorecard

Phase 1 delivered a hardened, CI-verified engineering and measurement foundation (`BOQ Quantity Revision`, banded valuation `quantity-value-bands/v2`, `Stage Plan Revision`, and the append-only `Progress Measurement` ledger with Segregation of Duties and a cutoff handoff endpoint). However, reviewing the draft Phase 2 plan (`PHASE2_IPC_PLAN.md`) against the implemented Phase 1 code and approved pilot decisions reveals **7 concrete architectural gaps and contradictions**. If left unresolved, Slice 2A would build the wrong line granularity, miswire `Sales Invoice` custom fields, risk MariaDB deadlocks, leak data or over-privilege service accounts, and omit the exact UX/bilingual print/reporting features that make IPC our flagship commercial product.

Because **IPC is the primary selling point of Construction ERP**, management should lock **5 architectural decisions (`AD-01`–`AD-05`)** below before authorizing Slice 2A.

### 1.1 Management Decision Scorecard (`AD-01`–`AD-05`)

| ID | Decision Topic | Core Conflict / Gap in Draft Plan | Architect Recommendation | Management Sign-Off Choice |
|---|---|---|---|---|
| **AD-01** | **Certification Granularity & `IPC-000` Model** | Draft proposes per-target (Stage + Direct) payable lines and asks to split bands across stages, contradicting the Owner's BOQ-Item certification rule (`350 vs. 330` with `20 m³` item-level WIP) and `boq_valuation.py` item-level bands. | **Option A:** Strictly **BOQ-Item-level certification** (`1` line per eligible/carried-forward `BOQ Item`), freezing Stage/Direct WBS measurements as read-only supporting evidence; **unified `IPC Calculation` DocType** for both `IPC-000` opening and regular IPCs. | `[ ] Option A (Rec)` / `[ ] Option B` / `[ ] Option C` |
| **AD-02** | **Consultant Certification Actor Model & SoD** | Draft workflow implies the external Consultant/Client acts directly in Desk inside state 3, whereas the approved pilot scope explicitly excludes an external consultant portal in Release 1. | **Option A:** **Internal recording of external Consultant signed PDF** (QS/Commercial records certified figures + mandatory private `%PDF-` / SHA-256) + strict independent **Commercial/Contracts Approver** (SoD, no `Administrator` bypass) + independent Finance invoicing. | `[ ] Option A (Rec)` / `[ ] Option B` / `[ ] Option C` |
| **AD-03** | **Financial Bridge (Gross → Net Payable) & `Contract Commercial Profile`** | Draft drops `Contract Commercial Profile`, and `BOQ Header` lacks `customer`, `currency`, and `company`. Deferring summary deduction buckets entirely prevents reconciling pilot certificates or populating `Sales Invoice IPC Summary`. | **Option A:** Add **`Contract Commercial Profile`** (1:1 with `BOQ Header`) + **typed Manual Verified Summary buckets & running cumulative balances** (`Advance 15%`, `Initial Retention 5%`, `Final Retention 5%`, `Other`, `Tax Ref`) while keeping automated formula/GL engines deferred per `DEC-08`. | `[ ] Option A (Rec)` / `[ ] Option B` / `[ ] Option C` |
| **AD-04** | **Unpriced Drawing Scope (`Pending Pricing`), Valuation Precision & Visibility** | Phase 1 marks an entire `BOQ Item` as `Pending Pricing` even when `0..100` contract units remain priced in `rate_bands`; Phase 1 handoff uses `flt()`, omits PM ID manifest, and draft suggests calling it under an elevated service identity. | **Option A:** Certify up to **`priced_qty` (`bands_total_qty`)** while holding unpriced overrun as visible `Unpriced Scope Exposure` (contract-gated provisional rate optional); execute handoff under **calling user identity (no privilege escalation)**; **fail-closed whole-IPC visibility**; exact `Decimal` adapter. | `[ ] Option A (Rec)` / `[ ] Option B` / `[ ] Option C` |
| **AD-05** | **Document Structure & Core Selling-Point Scope** | Draft omits the flagship commercial differentiators: Bilingual EN/AR RTL IPC print package (`مستخلص جاري`), IPC Reconciliation Workbench UI, Finance Link Picker/Variance Banner, and IPC Register & Financial Status Report. | **Option A:** Full implementation-grade revision of `PHASE2_IPC_PLAN.md` specifying all 4 selling-point UX/print/report deliverables plus complete schema, state machine, locking, and `Sales Invoice` integration specs. | `[ ] Option A (Rec)` / `[ ] Option B` / `[ ] Option C` |

### 1.2 Summary of the 7 Code-Verified Architectural Findings

| # | Severity | Verified Finding | Exact Source Evidence (`develop` @ `ba73f9e`) | Architectural Fix Required |
|---|---|---|---|---|
| **F-01** | **CRITICAL** | Draft asks to split rate bands across Stage/Direct targets, conflicting with item-level Owner certification (`350 vs. 330`) and item-level `boq_valuation.py` bands. | `construction/services/boq_valuation.py:170-203` (`evaluate_bands`, `bands_total_qty`, `trim_bands_to_qty` operate on cumulative BOQ Item quantity only) | Certify & value strictly at `BOQ Item` level; snapshot Stage/Direct breakdown as read-only supporting evidence (`AD-01`). |
| **F-02** | **CRITICAL** | Phase 1 handoff casts values via binary `flt()`, omits the included `Progress Measurement` / Line manifest, omits `company`/`currency`/`customer`, and Draft proposes calling it with an elevated service identity. | `construction/services/progress_measurement.py:2282-2303, 2453-2535, 2818-2927`; `construction/services/execution_tree_rules.py:280-282` (`BROWSE_ROLES`) | Build a Phase 2 Decimal/Manifest Handoff Adapter; execute strictly under caller session; extend `BROWSE_ROLES` cleanly; settle `Q-05` as already fixed by strict cutoff (`AD-04`). |
| **F-03** | **HIGH** | `BOQ Header` lacks `customer`, `currency`, `company`, and rounding policy; draft drops `Contract Commercial Profile` and lacks the Gross → Net Payable summary bridge needed for `Sales Invoice IPC Summary`. | `construction/construction/doctype/boq_header/boq_header.json:7-146` (has `project`, `contract_mode`, `employer_authority_name`, `contract_ref` only) | Re-introduce `Contract Commercial Profile` (1:1 with `BOQ Header`) + typed Manual Verified Summary ledger with cumulative advance/retention tracking (`AD-03`). |
| **F-04** | **HIGH** | Unpriced drawing scope revision (`100 -> 130`) flips the whole `BOQ Item` to `pricing_status = "Pending Pricing"`, risking cash-flow freeze on the `100` contract-priced units. | `construction/services/progress_measurement.py:2746-2789` (`scope_is_priced_at_cutoff` sets whole item `Pending Pricing` while `pricing_source` retains base `rate_bands`) | Add `evaluate_quantity_against_bands` in `boq_valuation.py` to separate contract-priced quantity (`bands_total_qty`) from unpriced scope exposure (`AD-04`). |
| **F-05** | **CRITICAL** | `is_progress_billing` already exists on **`Sales Invoice Item` (child)**, paired with `boq_filters.js` and `BOQ Item` Accounting Dimension; `hooks.py` wires only `Sales Invoice.validate`. Naively adding `is_progress_billing` on parent or locking `BOQ Header` after `Sales Invoice` risks collisions and deadlocks. | `construction/install.py:240-262, 319-332`; `construction/services/boq_scope_registry.py:28`; `construction/public/js/boq_filters.js:300`; `construction/hooks.py:313` | Use distinct parent custom field `is_ipc_invoice`, forbid child `boq_item`/`is_progress_billing=1` when `is_ipc_invoice=1`, use nullable `active_ipc_lock` `UNIQUE` index, and lock only `tabIPC Calculation FOR UPDATE NOWAIT` from `Sales Invoice` hooks. |
| **F-06** | **HIGH** | `BOQ Item.quantity_certified` is hidden/unused; legacy `BOQ Item Stage.certified_qty` is still manually writable and still read by `variation_orders.py` and `boq_export_service.py`; `IPC Calculation` is not wired into BOQ/File permission guards. | `boq_item.json:412-418`; `boq_item_stage.py:300-321`; `variation_orders.py:121, 204`; `boq_export_service.py:333`; `file_permissions.py:15-24` | Add `enable_ipc_certification` rollout flag, lock out manual `BOQ Item Stage.certified_qty` when enabled, populate `BOQ Item.quantity_certified` + `BOQ Header.total_certified_value`, update downstream readers, and wire `boq_permissions.py` + `file_permissions.py`. |
| **F-07** | **MEDIUM-HIGH** | Draft workflow assumes external consultant acts in Desk (conflicting with pilot scope) and omits the commercial UX/bilingual print/report deliverables that sell the app. | `construction/print_format/bilingual_sales_invoice/bilingual_sales_invoice.json:1-28` (existing EN/AR pattern on `Sales Invoice`) | Define clean internal recording + private PDF + independent Commercial approval (`AD-02`), and include Bilingual EN/AR IPC Print, Workbench, Finance Picker/Banner, and IPC Register Report (`AD-05`). |

---

## 2. Complete Self-Contained Baseline (For Management & Stateless Online AI Agents)

### 2.1 Approved Business Decisions (`DEC-01` through `DEC-11`, Approved 2026-12-01) `[APPROVED BUSINESS DECISION]`

These 11 decisions were formally approved by management and **govern all Phase 2 design choices** (retiring an earlier proposal for a standalone financial IPC DocType):

| ID | Decision Title | Approved Rule | Architectural Implication |
|---|---|---|---|
| **DEC-01** | **Sales Invoice ↔ IPC Cardinality** | **One `Sales Invoice` equals one IPC.** Never combine multiple IPC periods on a single `Sales Invoice`. | Enforce `len(ipc_summary) == 1` on IPC invoices and DB-backed uniqueness so each `IPC Calculation` links to at most one non-cancelled (`docstatus < 2`) `Sales Invoice`. |
| **DEC-02** | **Sales Invoice Child Table Scope** | Add a summary-only child table on `Sales Invoice` named **`Sales Invoice IPC Summary`**. | Holds only IPC number, period start/end, BOQ/project ref, gross certified value, advance/retention/other deduction summary values, tax treatment ref, approved net payable, commercial approval metadata, and link to `IPC Calculation`. |
| **DEC-03** | **Invoice Total Tie-Out Rule** | **`Sales Invoice` total must equal the approved IPC net payable.** | Server validation on `Sales Invoice` save and submit blocks posting if invoice total diverges from `approved_net_payable` beyond configured rounding tolerance. |
| **DEC-04** | **No Construction Detail on Invoice** | **Do not place BOQ-item, WBS/Stage, measurement, certification, or deduction-formula rows on `Sales Invoice`.** | All engineering/commercial evidence remains exclusively inside `construction` DocTypes (`IPC Calculation`, `Progress Measurement`, `BOQ Item`, `BOQ Quantity Revision`), accessible via drill-down. |
| **DEC-05** | **Advance Recovery (15%)** | **15% advance recovery on sales/gross certified value** — explicitly treated as **advance recovery**, NOT a generic revenue discount. | Reduces cash payable and reduces Customer Advance Liability without reducing recognized contract revenue; capped at remaining unrecovered advance balance (`IPC-000` onward). |
| **DEC-06** | **Initial Retention (5%)** | **5% initial retention**, released at **initial site completion** (provisional handover). | Tracked as a distinct cumulative balance separate from final retention. |
| **DEC-07** | **Final Retention (5%)** | **5% final retention**, released **one year after completion** (final handover / defects liability expiry). | Modeled as a strictly separate balance and release milestone from Initial Retention (never merged into a single 10% bucket). |
| **DEC-08** | **Separate Detailed Deductions Plan** | **Automated deduction formulas, tax sequencing, and GL posting rules require a separate signed Deductions Plan.** Do not build a generic deduction calculation engine before contract clauses and Finance GL rules are signed off. | Phase 2 builds the **Summary Ledger & Cumulative Balance structure** (`Manual Verified Summary` mode) cleanly decoupled from automated formulas/GL automation (`calculation_mode` switch). |
| **DEC-09** | **Negative IPC Net Invoicing** | **A negative IPC net may be invoiced.** | Must carry D12 3-way negative-line classification (`Quantity Movement`, `Value Movement`, `Commercial Adjustment`), linked correction/reversal evidence, multi-role reconciliation approval, and Finance-confirmed ERPNext Credit Note / e-invoice mode (gated off until Finance confirms). |
| **DEC-10** | **Approval Gate & Manual Finance Invoicing** | **Commercial/Contracts approves the final IPC net payable before `Sales Invoice` submission. Finance creates the `Sales Invoice` manually** from the approved IPC. | No automatic `Sales Invoice` generation in Release 1. `Sales Invoice` validation blocks submission unless linked `IPC Calculation` is `Commercial Approved`. |
| **DEC-11** | **`IPC-000` Opening Baseline** | **Create an approved and locked `IPC-000` opening baseline** before the first system-generated IPC (including explicit zero opening for new contracts). | Captures opening certified quantities/values per BOQ item, prior invoice refs, remaining advance balance, initial retention held, final retention held, other balances, and outstanding receivable, verified jointly by Commercial and Finance. `IPC-000` can never be invoiced. |

### 2.2 Phase 1 Delivered Codebase & Realities (`develop` @ `ba73f9e`) `[CODE-VERIFIED FACT]`

1. **BOQ Master & Revisions (`BOQ Header`, `BOQ Item`, `BOQ Quantity Revision`, `boq_valuation.py`):**
   - `BOQ Header` (`construction/construction/doctype/boq_header/boq_header.json`) stores `project`, `project_name`, `boq_type` (`Tender | Contract | Variation`), `contract_mode` (`Private Fixed BOQ | Government Direct (Indicative BOQ)`), `employer_authority_name`, `contract_ref`, `rate_change_threshold_pct`, `status` (`Draft → Pricing → Frozen → Locked`), and header rollups (`total_contract_value`, `total_estimated_value`, `total_budgeted_cost`, `total_revised_budget_cost`, `total_revised_value`). **It has no `customer`, `currency`, `company`, or `total_certified_value` fields.** (`company` currently lives on `Project`.)
   - `BOQ Item` (`construction/construction/doctype/boq_item/boq_item.json`) tracks `original_qty`, `drawing_revised_qty`, `current_revised_qty`, `current_revised_unit_price`, `current_revised_value`, `current_rate_bands_json`, `factor` (`> 0`), `pricing_status` (`Contract Priced | Pending Pricing | Provisional Rate | Commercially Approved`), `budget_status` (`Budgeted | Budget Pending`), `stage_plan_reconciliation_status`, and read-only `quantity_executed`. **`BOQ Item.quantity_certified` already exists at lines 412–418 (`Float`, `read_only: 1`, `hidden: 1`, default `0`) and is not yet populated by any service.**
   - `BOQ Quantity Revision` supports decoupled `scope_status` (`Draft | Scope Approved | Rejected`) and `pricing_status` (`Not Required | Pending Pricing | Provisional Rate | Commercially Approved`), `effective_date`, private `%PDF-` + SHA-256 verification (`validate_private_pdf_attachment` and `compute_file_sha256` in `construction/services/quantity_revisions.py:179-260`), and 5 rate bases in `construction/services/boq_valuation.py:22-37`:
     - `Contract Rate Unchanged`
     - `Whole Quantity (Retroactive)`
     - `Excess Above Tender Qty`
     - `Excess Above Threshold`
     - `Prospective From Effective Qty`
   - `boq_valuation.py` implements `quantity-value-bands/v2` using Python `Decimal` (`ROUND_HALF_UP`, `DEFAULT_VALUE_PRECISION = 6` at line 42). All band functions (`evaluate_bands`, `bands_total_qty`, `trim_bands_to_qty` at lines 170–203) operate strictly on cumulative `BOQ Item` quantity—there is no stage-level band concept.

2. **WBS Planning & Stage Certification Legacy State (`BOQ Item Stage`, `Stage Plan Revision`, `variation_orders.py`):**
   - `BOQ Item Stage` supports strict WBS mapping exclusivity (locations sit either on `BOQ Item.planned_execution_node` for un-staged/direct items OR on `BOQ Item Stage.execution_node` for staged items, audited in `Execution Mapping Audit`).
   - `Stage Plan Revision` atomically redistributes `planned_qty` (`Keep`, `Adjust Qty`, `Add New Stage`, `Mark Omitted`), marking omitted stages `stage_plan_status = "Omitted / Closed"` while preserving measured history.
   - **Legacy Gap G-01 still active:** `BOQ Item Stage` (`boq_item_stage.py:300-321`) still allows `Project Manager`, `Construction Owner`, and `System Manager` to manually edit `certified_qty` or set `stage_status = "Certified"`, which permanently freezes operational stage fields. Meanwhile, `variation_orders.py:121, 204` and `boq_export_service.py:333` still read `BOQ Item Stage.certified_qty`.

3. **Dated Progress Measurement Ledger (`Progress Measurement` & `Progress Measurement Line`):**
   - `measurement_type`: `Opening Measurement | Regular Period | Dated Adjustment / Correction`.
   - `entry_mode`: `Incremental | Cumulative | Percent of Stage Planned`.
   - Status flow: `Draft → Submitted → Accepted / Rejected`.
   - Drafts may be edited by another authorized measurement user in the same project scope (`BOQ Header` read suffices via `boq_permissions.py:79-86`).
   - **QS Review Authority & SoD (`progress_measurement.py:205-240, 283-354`):** Acceptance/rejection requires an explicit `QS Engineer` row in `tabHas Role` (checked directly in DB so `Administrator`, `System Manager`, `Project Manager`, and `Construction Owner` get **zero** implicit bypass), explicit assignment on the project (`tabProject User` or `tabUser Permission` for `Project`), and strict Segregation of Duties (`user != doc.submitted_by` for every account including `Administrator`).
   - Accepted `-1` corrections link strictly to an earlier `Accepted` `Progress Measurement Line` (`reference_measurement` + `reference_measurement_line`), cannot reverse more than remaining line quantity, and update read-only `BOQ Item Stage.measured_executed_qty` and `BOQ Item.quantity_executed` atomically.
   - Partially scoped users (restricted by Execution Breakdown Node permissions) see `"XXXXXXXX"` masks on aggregate totals (`apply_fieldlevel_read_permissions` in `progress_measurement.py` DocType controller and `get_safe_docinfo` override in `hooks.py:257`).

4. **Phase 1 Cutoff Handoff API (`construction.api.progress_measurement_api.get_accepted_progress_as_of`):**
   - Signature: `GET /api/method/construction.api.progress_measurement_api.get_accepted_progress_as_of?boq_header=<name>&period_cutoff_date=<YYYY-MM-DD>`.
   - **Exact Cutoff Rule (`progress_measurement.py:2334, 2491-2560`):**
     - Cutoff timestamp = `YYYY-MM-DD 23:59:59.999999` in `site_timezone`.
     - Genuine system migration openings (`measurement_type == "Opening Measurement"`, `is_system_opening == 1`, no `qs_accepted_on`) enter cumulative totals when `period_cutoff_date <= cutoff_date`.
     - Regular sheets, dated adjustments, and human-reviewed openings enter cumulative totals **only when** `measurement_date <= period_cutoff_date <= cutoff_date` **AND** `qs_accepted_on <= cutoff_end_dt`.
     - Rows with `measurement_date <= period_cutoff_date <= cutoff_date` whose `qs_accepted_on > cutoff_end_dt` are **excluded** from cumulative totals for that cutoff and reported separately under `late_accepted_qty` and `late_activity` with `observed_at` (entering the next eligible cutoff). **Note: This already settles pilot open question `Q-05` strictly as Option A (strict cutoff; late acceptances always route to the next IPC, never pulled into an earlier period even while Draft).**
   - **Representative Response Shape (`progress_measurement.py:2883-2927`):**
     ```json
     {
       "boq_header": "BOQ-2026-0001",
       "project": "PROJ-0001",
       "contract_mode": "Government Direct (Indicative BOQ)",
       "period_cutoff_date": "2026-06-30",
       "cutoff_end_timestamp": "2026-06-30 23:59:59.999999",
       "site_timezone": "Africa/Cairo",
       "observed_at": "2026-07-02 10:15:30.123456",
       "is_complete_boq_handoff": true,
       "pre_opening_history_unavailable": false,
       "opening_cutover_date": "2026-05-01",
       "late_activity": [
         {
           "progress_measurement": "PM-BOQ-2026-0001-00014",
           "measurement_type": "Regular Period",
           "measurement_date": "2026-06-29",
           "period_cutoff_date": "2026-06-30",
           "qs_accepted_on": "2026-07-01 09:00:00",
           "observed_at": "2026-07-02 10:15:30.123456",
           "boq_item": "BOQI-BOQ-2026-0001-0001",
           "boq_item_stage": "STG-0001",
           "period_qty_delta": 12.0
         }
       ],
       "items": [
         {
           "boq_item": "BOQI-BOQ-2026-0001-0001",
           "boq_structure": "BOQS-0001",
           "title": "Excavation",
           "uom": "m3",
           "factor": 1.0,
           "original_qty": 100.0,
           "drawing_revised_qty": 130.0,
           "current_revised_qty": 130.0,
           "effective_approved_qty": 130.0,
           "effective_scope_revision": "BQR-0002",
           "effective_pricing_revision": "BQR-0002",
           "pricing_status": "Commercially Approved",
           "effective_unit_price": 12.0,
           "rate_application_basis": "Excess Above Tender Qty",
           "rate_bands": [
             {"from_qty": 0.0, "to_qty": 100.0, "qty": 100.0, "rate": 10.0},
             {"from_qty": 100.0, "to_qty": 130.0, "qty": 30.0, "rate": 12.0}
           ],
           "cum_accepted_measured_qty": 130.0,
           "opening_balance_qty": 0.0,
           "late_accepted_qty": 0.0,
           "exceeds_approved_scope_qty": 0.0,
           "pre_opening_history_unavailable": false,
           "opening_cutover_date": null,
           "direct_execution_node": null,
           "direct_execution_node_path": "",
           "direct_cum_accepted_measured_qty": 0.0,
           "direct_late_accepted_qty": 0.0,
           "stage_breakdown": [
             {
               "boq_item_stage": "STG-0001",
               "stage_code": "STG-001",
               "stage_name": "Zone A",
               "stage_plan_status": "Active",
               "planned_qty": 80.0,
               "execution_node": "EBN-001",
               "execution_node_title": "Building 1",
               "execution_node_ebs_code": "B1",
               "execution_node_path": "B1",
               "cum_accepted_measured_qty": 80.0,
               "opening_balance_qty": 0.0,
               "late_accepted_qty": 0.0,
               "pre_opening_history_unavailable": false,
               "opening_cutover_date": null
             }
           ]
         }
       ]
     }
     ```
   - **5 Verified Gaps in `get_accepted_progress_as_of`:**
     1. Casts values through binary float `flt()` (`progress_measurement.py:2282-2303, 2818-2910`), risking representation drift vs. `Decimal` valuation/SHA-256 digests.
     2. Queries `pm.name` and line deltas internally (`L2453-2535`) but omits the included `Progress Measurement` / Line manifest from the returned JSON.
     3. Omits `company`, `currency`, and `customer`.
     4. Marks the entire `BOQ Item` `pricing_status = "Pending Pricing"` at `L2765` when an unpriced scope revision exists, even though `rate_bands` still covers the previously contract-priced quantity.
     5. `_enforce_progress_query_authority` (`L2082`) requires `BROWSE_ROLES` (`Site Engineer`, `QS Engineer`, `Project Manager`, `Construction Owner`, `System Manager` in `execution_tree_rules.py:280-282`) — excluding `Accountant` and any new Commercial/Contracts role unless extended.

5. **Existing `Sales Invoice` Integration (`hooks.py`, `install.py`, `boq_scope_registry.py`, `boq_filters.js`):**
   - `construction/install.py:319-332` creates `is_progress_billing` on **`Sales Invoice Item` (child)** — NOT `Sales Invoice` (parent) — followed by child `boq_header`, `boq_structure`, `boq_item`, `boq_item_stage`, `boq_selection_scope_type` (`depends_on = "eval:doc.is_progress_billing"`).
   - `construction/services/boq_scope_registry.py:28` registers `("Sales Invoice", "items", "Sales Invoice Item", "is_progress_billing", 1)`.
   - `construction/install.py:240-262` registers **`BOQ Item` as an ERPNext `Accounting Dimension`** synced across accounting DocTypes (including `Sales Invoice Item` / GL Entry).
   - `construction/hooks.py:313` currently attaches **only** `"Sales Invoice": {"validate": "construction.services.boq_transaction_validation.validate_document"}` — there are no `before_submit`, `on_submit`, `on_cancel`, or `on_trash` hooks yet.

6. **Permissions, Files, Feature Flags & Localization:**
   - `Construction Settings` (`construction_settings.json`) + `feature_flags.py` hold opt-in flags (`enable_stage_plan_revisions`, `enable_progress_measurement_ledger`, both default `0`).
   - Seeded roles (`install.py:1663-1675`): `Construction Owner`, `Project Manager`, `Site Engineer`, `QS Engineer`, `Cost Database Maintainer` (plus standard ERPNext roles `Accountant`, `Accounts Manager`, `System Manager`, `Read-Only`).
   - `boq_permissions.py` enforces parent `BOQ Header` read/write and `User Scope Context` containment across `BOQ_CHILD_DOCTYPES`.
   - `file_permissions.py` + `overrides/file_download.py` restrict attached files for `BOQ_PARENT_DOCTYPES` (`L15-24`) — **`Progress Measurement` and future `IPC Calculation` must be verified/added here** so private PDFs cannot leak via direct File access or `download_file`.
   - `bilingual_sales_invoice.json` demonstrates the app's existing EN/AR `bdi_join` Jinja print format convention on `Sales Invoice`.

---

## 3. End-to-End IPC Target Architecture & Lifecycle

```mermaid
flowchart TD
    BOQ["BOQ Header (Locked) + Contract Commercial Profile (1:1)\nCustomer, Currency, Rounding, Overrun/Provisional Rules"]
    REV["BOQ Quantity Revision + boq_valuation.py\nDecoupled Scope vs Pricing + Banded Rates (v2)"]
    PM["Progress Measurement Ledger (Phase 1)\nDated Measurements + -1 Corrections + QS Acceptance (SoD)"]
    ADAPT["Phase 2 Decimal Handoff Adapter\nCaller Session Auth (No Escalation) + Exact Decimal Strings + PM Manifest"]
    OPEN["IPC-000 Opening Baseline\nPrior Certified Qty/Value + Opening Advance & Retentions + Prior Invoices"]
    IPC["IPC Calculation + IPC Calculation Item (BOQ Item Level)\nDraft -> Submitted -> Consultant Certified -> Commercial Approved"]
    SNAP["Frozen Supporting Evidence\nIPC Measurement Snapshot (Stage/Direct WBS + PM IDs) + Signed PDF SHA-256"]
    ROLL["Atomic Rollups (Enable Flag ON)\nBOQ Item.quantity_certified + BOQ Header.total_certified_value\n(Legacy Stage.certified_qty Locked Out)"]
    SI["ERPNext Sales Invoice (Manual by Finance)\nis_ipc_invoice = 1 + 1 Sales Invoice IPC Summary Row (Zero BOQ Detail)\nactive_ipc_lock UNIQUE + Total == Approved Net Payable"]
    SELL["Flagship Commercial & Audit Outputs\nBilingual EN/AR IPC Print (مستخلص جاري) + Workbench UI + IPC Register Report"]

    BOQ --> ADAPT
    REV --> ADAPT
    PM --> ADAPT
    OPEN --> IPC
    ADAPT --> IPC
    IPC --> SNAP
    IPC -->|"On Commercial Approved"| ROLL
    IPC -->|"1:1 Manual Tie-Out (DEC-01/02/03/10)"| SI
    IPC --> SELL
    SI -->|"Posted AR & Outstanding Status"| SELL
```

### 3.1 The Five Quantity Authorities (Strict Non-Overlapping Governance)

| # | Quantity Figure | Authoritative Storage & Owner | Source Evidence | Mutation & Cutoff Rule | May It Authorize Payment / Invoice? |
|---|---|---|---|---|---|
| **1** | **Tender Quantity** (`original_qty`) | `BOQ Item.original_qty` + `Original Lock` revision (**Commercial**) | Signed Contract / Indicative BOQ | Immutable after `BOQ Header` moves `Frozen → Locked`. | **No** (contract baseline & band denominator only). |
| **2** | **Approved Drawing / Scope Quantity** (`drawing_revised_qty` / `current_revised_qty`) | `BOQ Item` projected from `BOQ Quantity Revision` (**Technical Office + Commercial**) | Approved Drawing, Instruction, Remeasurement, VO | Append-only revisions; `scope_status` decoupled from `pricing_status`; effective-dated. | **Ceiling & Rate Only** (sets certifiable cap & rate bands; never pays unmeasured work). |
| **3** | **Stage Planned Allocation** (`SUM(BOQ Item Stage.planned_qty)`) | `BOQ Item Stage` + `Stage Plan Revision` (**Planning**) | Internal WBS Split & Takeoff | Updated atomically via `Stage Plan Revision`; variance never blocks measurement or IPC. | **No** (operational WBS tracking only). |
| **4** | **Accepted Measured Quantity** (`quantity_executed`) | `Progress Measurement` (`Accepted`) → read-only Stage & Item rollups (**Site → QS**) | Dated Site Sheets, Pour Cards, Survey, Linked `-1` Corrections | Append-only; `qs_accepted_by != submitted_by`; `qs_accepted_on <= cutoff_end`. | **Submitted Basis Only** (feeds IPC submitted claim; cannot bypass certification). |
| **5** | **Consultant-Certified Quantity** (`quantity_certified`) | `IPC Calculation Item.cum_certified_qty` (`Commercial Approved`) → `BOQ Item.quantity_certified` (**Consultant / QS / Commercial**) | Signed Certificate PDF (`%PDF-` + SHA-256) + Independent Commercial Approval | Sequential chain (`IPC-000 → IPC-001 → IPC-002`); permanently immutable once approved. | **Yes — Sole Payment Basis** (drives gross value, summary balances, and `Sales Invoice` tie-out). |

---

## 4. Deep Dive on the 5 Architectural Decisions (`AD-01` through `AD-05`)

---

### Decision AD-01: Certification Granularity (`BOQ Item` vs. Per-Target) & Unified vs. Separate `IPC-000` DocType

#### (a) Problem Statement & Code Evidence
- `PHASE2_IPC_PLAN.md` (Sections 4, 5, and 6) designs per-target (Stage + Direct) calculation lines and states *"Define band allocation across direct and staged quantities... before implementation"*.
- However, the Owner's confirmed rule (`construction-erp-pilot-plan.md:181`, `HOE_OWNER_GM_DECISION_BRIEF_2026-11-26.md:37`) explicitly specifies **BOQ-Item-level certification**: when `350 m³` is measured and accepted across floor stages and the Consultant certifies `330 m³` on the BOQ Item, the `20 m³` difference stays at BOQ Item level as `Uncertified WIP = 20 m³` and **never proportionally shrinks Stage quantities**.
- Furthermore, in `construction/services/boq_valuation.py:170-203`, rate bands (`from_qty`, `to_qty`, `qty`, `rate`) are defined purely over cumulative **BOQ Item** quantity (e.g., first `100` units at `10`, excess `30` units at `12`). Splitting a cumulative band curve across dynamically added, split, or omitted `BOQ Item Stage` rows creates arbitrary allocation ambiguity and breaks reproducibility whenever Planning runs a `Stage Plan Revision`.
- Similarly, the draft lists a separate logical `IPC opening` record vs. regular `IPC calculation` records, raising the question of whether `IPC-000` should be a separate DocType or a mode of `IPC Calculation`.

#### (b) Structured Options Comparison

| Criterion | Option A: Strictly BOQ-Item Certification + Read-Only WBS Snapshot + Unified `IPC Calculation` *(Recommended)* | Option B: BOQ-Item Certification, but Separate DocTypes for `IPC-000` & `IPC Calculation` | Option C: Per-Target (Stage + Direct) Payable Certification Lines |
|---|---|---|---|
| **Business / Contract Fit (Egypt Gov Direct & FIDIC)** | **Exact match.** Government/FIDIC certificates certify per BOQ line item; `350 vs. 330` item-level WIP works natively with zero artificial stage prorating. | Good fit on lines, but forces every downstream query, carry-forward, and report to union two separate DocTypes (`IPC Opening` vs. `IPC Calculation`). | **Poor fit.** Forces engineers to invent arbitrary stage splits when a consultant certifies a single item number, and breaks if an item has both historical direct & staged measurements. |
| **Rate Band & Valuation Integrity** | **Clean & exact.** `boq_valuation.py` evaluates cumulative item certified qty directly against item `rate_bands` with zero band-splitting math. | Clean on bands, awkward carry-forward schema duplication. | **High risk.** Requires inventing a contract rule to apportion lower/higher price bands across Stage A vs. Stage B vs. Direct targets. |
| **ERPNext / Migration Complexity** | **Low.** One chain `IPC-000 → IPC-001 → IPC-002` with uniform foreign keys (`previous_approved_ipc`) and uniform carry-forward logic. | Medium (duplicated parent/child schemas, dual permissions, dual audit views). | High (complex target lifecycle as stages are omitted or added). |

#### (c) Architect Recommendation & Concrete Design
Adopt **Option A**:
1. **Payable Certification & Valuation Granularity = `BOQ Item` (`IPC Calculation Item`):** Every `IPC Calculation` contains exactly **one line per eligible or carried-forward `BOQ Item`** (including skipped items with zero new progress and post-certification omitted items that still carry a positive `prev_certified_qty` / `prev_certified_value`).
2. **Supporting WBS/Stage Granularity = Frozen Evidence Snapshot (`IPC Measurement Snapshot`):** On `Draft` preparation / refresh, freeze the exact per-target (`BOQ Item Stage` + Direct) `cum_accepted_measured_qty`, `opening_balance_qty`, `execution_node`, `execution_node_path`, and included `Progress Measurement` references into a read-only supporting snapshot child table. An optional `consultant_location_note` or breakdown attachment may still be recorded whenever the consultant explicitly specifies a floor/zone split, without altering Stage measured balances or payable band math.
3. **Unified `IPC Calculation` DocType with `is_opening_baseline = 1` (`IPC-000`):** `IPC-000` uses the exact same `IPC Calculation` + `IPC Calculation Item` structure so `IPC-001.previous_approved_ipc` always points cleanly to `IPC-000` (whether `IPC-000` carries mid-stream prior certified balances or explicit `0.00` balances for a brand-new contract). Server rules enforce: `IPC-000` allows `sequence_no = 0`, skips Phase 1 measurement cutoff fetch, requires joint Commercial + Finance lock sign-off, sets `invoicing_status = "Not Applicable (Opening)"`, and is **hard-blocked** from linking to any `Sales Invoice`.

#### (d) Worked Numerical Examples
- **Owner's `350 / 330 → 600 / +270 → 580 / +250` Item-Level WIP Scenario:**
  *(Suppose BOQ Item `CONC-01` has Stage F1 `200 m³` measured and Stage F2 `150 m³` measured in Period 1; unit rate = `1,000 EGP/m³`, factor = `1`)*:

| Period | Stage F1 + F2 Accepted Measured (Supporting Snapshot Only) | Prior Certified Cum (`prev_certified_qty`) | Current Accepted Cum (`cum_accepted_measured_qty`) | Claimed Cum / Movement (`cum_submitted` / `+delta`) | Consultant Certified Cum (`cum_certified_qty`) | Certified Period Qty (`period_certified_qty`) | Item Uncertified WIP (`cum_accepted - cum_certified`) | Stage Measured Qty Altered? |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| **IPC-000** | `0 + 0 = 0` | `0` | `0` | `0` | `0` | `0` | `0` | No |
| **IPC-001** | `200 + 150 = 350` | `0` | `350` | `350` / `+350` | **`330`** | **`+330`** (`330,000 EGP`) | **`20`** | **No (`200` and `150` untouched)** |
| **IPC-002** | `320 + 280 = 600` | **`330`** | `600` | `600` / **`+270`** | **`580`** | **`+250`** (`250,000 EGP`) | **`20`** | **No (`320` and `280` untouched)** |

- **Carry-Forward Across Skipped or Omitted Items:** If `ITEM-09` was certified at `50 units` (`50,000 EGP`) in `IPC-001`, has zero new progress in `IPC-002` (or was later omitted to `0` by a drawing revision while awaiting a formal credit certificate), `IPC-002` **must still include `ITEM-09`** with `prev_certified_qty = 50`, `cum_certified_qty = 50`, `period_certified_qty = 0`, `period_certified_value = 0` so total cumulative contract certified value (`SUM(cum_certified_value)`) never drops silently when an item is idle.

#### (e) Discussion Questions for Manager & Online AI Reviewer
1. On our Egyptian Government Direct contracts, do payment certificates (`المستخلصات`) ever apply split price bands at a floor/stage level rather than per BOQ line item?
2. Confirm that `IPC-000` (including zero opening on new contracts) is best modeled as `is_opening_baseline = 1` on `IPC Calculation` so carry-forward invariants stay uniform.

---

### Decision AD-02: Consultant Certification Actor Model & Segregation of Duties (SoD)

#### (a) Problem Statement & Code Evidence
- `PHASE2_IPC_PLAN.md` Section 6 Step 3 states: *"Certified — authorized consultant/client reviewer records per-line certified outcomes, differences and signed evidence"*, implying the external consultant logs into Frappe Desk to execute the transition.
- Conversely, `construction-erp-pilot-plan.md` Section 2 ("Explicitly Out of Scope for Pilot Release 1", line 74) explicitly marks **"External Consultant Portal Login"** as out of scope. In practice on Egyptian Government Direct contracts, the external consultant / employer committee marks up and signs a paper/PDF certificate externally, and internal QS/Commercial staff enter those signed certified quantities into the ERP alongside the scanned signed PDF.
- Additionally, `PHASE2_IPC_PLAN.md` preserves Phase 1's cross-user Draft measurement rule while leaving IPC cross-user Draft, approver roles, and `Administrator` SoD open.

#### (b) Structured Options Comparison

| Criterion | Option A: Internal Recording of External Consultant Signed PDF + Dual Internal SoD *(Recommended)* | Option B: Hybrid (Default Internal Recording + Optional `Consultant Reviewer` Desk Role) | Option C: Mandatory External Consultant Desk Login in Release 1 |
|---|---|---|---|
| **Alignment With Real Practice & Pilot Scope** | **100% aligned.** No external portal/user provisioning needed; mirrors real government contract paper/PDF sign-off immediately. | Aligned, adds optional external Desk permission complexity and security review surface. | **Violates pilot scope** and stalls pilot adoption whenever government consultants refuse to key into a contractor's ERP. |
| **Control & Fraud Prevention (SoD)** | **Strong.** Preparer/Recorder (`QS Engineer`) ≠ `Commercial Approver` (`Commercial/Contracts Manager` or `Construction Owner`), backed by immutable private signed PDF + SHA-256 hash; and both ≠ `Finance Invoicer` (`Accountant` / `Accounts Manager`). | Strong if dual SoD still holds when Consultant Reviewer is absent; weakens boundary clarity if role is optional. | Strong only if external users actually manage credentials and login securely. |
| **Security & License/Portal Exposure** | **Zero external attack surface** (`Construction` remains internal-only). | Requires strict external user scope isolation if ever enabled. | High external support, training, and access-boundary burden. |

#### (c) Architect Recommendation & Concrete Design
Adopt **Option A** for Release 1 (with clean metadata extension points for a future portal):
1. **Explicit Role Separation & Non-Bypass SoD:**
   - **Preparer / External Certificate Recorder (`QS Engineer` or `Project Manager` with explicit Project assignment):** Generates `Draft`, refreshes Phase 1 handoff snapshot, submits `Submitted for Certification` (freezing the contractor's submitted claim basis), and—once the external consultant returns the signed certificate—records `external_consultant_name`, `consultant_certificate_ref`, `consultant_certified_date`, per-line `cum_certified_qty` + variance reasons, and attaches the **mandatory private signed `%PDF-` certificate** (validated via `validate_private_pdf_attachment` + `compute_file_sha256` from `quantity_revisions.py`).
   - **Independent Commercial/Contracts Approver (`Contracts Manager` / `Commercial Approver` — newly seeded role — or explicitly assigned `Construction Owner`):** Executes `approve_commercial_ipc`. **Hard server rule (zero `Administrator` bypass, mirroring Phase 1 `enforce_qs_review_authority`):** `commercial_approved_by` MUST NOT equal `submitted_by`, `prepared_by`, or `consultant_recorded_by` (unless an explicit audited exception flag is defined; recommended **strict separation**: the person who keys in the external consultant numbers cannot self-approve the net payable!).
   - **Finance (`Accountant` / `Accounts Manager`):** Manually creates ERPNext `Sales Invoice`, links the `Commercial Approved` IPC, ties out `approved_net_payable`, and submits the invoice. `finance_invoiced_by` SHOULD also enforce separation from `commercial_approved_by` (configurable strictness if small pilot Finance team overlaps; recommended strict SoD on `Sales Invoice.submit` with `Administrator` included in non-bypass).
2. **Cross-User Draft Editing Policy:** Match Phase 1 measurement policy intentionally — an authorized `QS Engineer` / `Project Manager` assigned to the project may edit another user's `Draft` IPC within the same project scope, **but once `Submitted for Certification`**, no edits are allowed without an explicit `Return to Draft` (which creates a new revision/audit record).

#### (d) Proposed Role-to-Action & SoD Matrix

| Action / Transition | Permitted Roles (Plus Project/Scope Check) | Mandatory SoD Rule (Includes `Administrator`) | Server Guard |
|---|---|---|---|
| Create / Edit / Refresh `Draft` IPC | `QS Engineer`, `Project Manager`, `Construction Owner` (assigned to Project) | — | Project read + `BOQ Header` read + active `User Scope Context` |
| Submit IPC (`Draft → Submitted for Certification`) | `QS Engineer`, `Project Manager` | Records `submitted_by`, `submitted_on`, immutable `source_snapshot` | Lock `BOQ Header` + freeze lines |
| Record External Consultant Decision (`Submitted → Consultant Certified`) | `QS Engineer`, `Project Manager`, `Commercial/Contracts` | Mandatory private `%PDF-` + `SHA-256` + ref/date + line variance reasons | `validate_private_pdf_attachment` + `compute_file_sha256` |
| Return / Reject Certificate | `Commercial/Contracts`, `Construction Owner`, `QS Engineer` (if returning draft before approval) | Mandatory `decision_reason`; `actor != submitted_by` on Reject | Immutable audit trail; rejected IPC adds `0` |
| Approve Final Net Payable (`→ Commercial Approved`) | `Contracts Manager` (new role) / `Construction Owner` (explicitly authorized) | **`commercial_approved_by` != `submitted_by` AND != `consultant_recorded_by`** | Freezes valuation digest, net payable, and `BOQ Item` / `Header` rollups |
| Lock `IPC-000` Opening Baseline | Joint sign-off: `Commercial/Contracts` + `Finance` (`Accounts Manager`) | Commercial approver != Finance verifier | `is_opening_baseline = 1` locked; `invoicing_status = Not Applicable (Opening)` |
| Create / Submit `Sales Invoice` (`1:1`) | `Accountant`, `Accounts Manager` | `finance_invoiced_by != commercial_approved_by` | Locks `tabIPC Calculation`, checks `total == approved_net_payable`, sets `active_ipc_lock` |

#### (e) Discussion Questions for Manager & Online AI Reviewer
1. Should we seed a dedicated **`Contracts Manager`** (or `Commercial Approver`) role in Release 1, and enforce strict 3-way SoD (`QS Submitter/Recorder` ≠ `Commercial Approver` ≠ `Finance Invoicer`) including `Administrator`?
2. Should `Consultant Certified` -> `Commercial Approved` always require **two distinct people** even if a small project only has one Commercial user, or is `QS Recorder` ≠ `Commercial Approver` sufficient?

---

### Decision AD-03: Financial Bridge (Gross → Net Payable) & `Contract Commercial Profile` vs. `BOQ Header`

#### (a) Problem Statement & Code Evidence
- Verified in `construction/construction/doctype/boq_header/boq_header.json`: `BOQ Header` currently holds `project`, `contract_mode`, `employer_authority_name`, `contract_ref`, and `rate_change_threshold_pct`, **but has no `customer`, `currency`, `company`, rounding policy, overrun rule, or commercial financial terms**.
- `construction-erp-pilot-plan.md` proposed `Contract Commercial Profile` (1:1 with `BOQ Header`) plus `Sales Invoice IPC Summary` fields (`gross_certified_value`, `advance_recovery_summary`, `initial_retention_summary`, `final_retention_summary`, `other_deductions_additions_summary`, `tax_treatment_reference`, `approved_net_payable`).
- `PHASE2_IPC_PLAN.md` omitted `Contract Commercial Profile` AND omitted any financial summary structure between `Gross Certified Value` and `Approved Net Payable` because `DEC-08` defers the automated deductions formula engine.
- **Architectural flaw in omitting the summary bridge:** Without typed financial summary fields and cumulative balance tracking (`IPC-000 → IPC-001 → IPC-002`), Finance and Commercial **cannot reproduce two real signed pilot certificates** (`DEC-01`/`DEC-02`/`DEC-03` require `Sales Invoice IPC Summary` and `approved_net_payable` tie-out!). There is a huge architectural difference between:
  1. **Automated Deduction/Tax Formula & GL Engine** (correctly deferred by `DEC-08` until contract clauses and Finance GL mappings are signed), versus
  2. **Typed Financial Summary Ledger & Cumulative Balance Structure** (required in Phase 2 so Commercial can enter/verify the signed certificate's Gross → Advance Recovery → Initial Retention → Final Retention → Other Deductions/MOS/Tax → Net Payable reconciliation and pass it cleanly to `Sales Invoice IPC Summary`).

#### (b) Structured Options Comparison

| Criterion | Option A: `Contract Commercial Profile` (1:1) + Typed Manual Verified Summary Ledger & Running Balances *(Recommended)* | Option B: Commercial Fields Directly on `BOQ Header` + Summary Ledger | Option C: Gross-Certified-Only Phase 2 (No Financial Summary Bridge) |
|---|---|---|---|
| **Pilot Reproducibility (2 Signed Certificates)** | **100% capable.** Ties out every EGP line from Gross to Net Payable, keeps `Initial` vs. `Final` Retention separate (`DEC-06`/`DEC-07`), tracks remaining Advance balance (`DEC-05`), and feeds `Sales Invoice IPC Summary` (`DEC-02`/`DEC-03`). | Capable, but bloats `BOQ Header` (already locked at `Frozen → Locked` and heavily guarded by existing BOQ tests/permissions). | **Fails pilot acceptance.** Real government certificates include 15% advance recovery, 5%+5% retention, insurance, and tax; `Sales Invoice` tie-out would fail or require off-system manual overrides. |
| **Respects `DEC-08` Boundary** | **Strictly respects `DEC-08`.** Phase 2 operates strictly in `calculation_mode = "Manual Verified Summary"` (no hidden/hardcoded deduction tax/GL formulas). Later Inc 4 automated formulas plug cleanly into the exact same schema under `calculation_mode = "Rule Driven"`. | Respects `DEC-08`, mixes engineering lock lifecycle with commercial/financial configuration changes. | Delays `Sales Invoice IPC Summary` validation indefinitely. |
| **Multi-Role Ownership** | **Clean.** Engineering owns `BOQ Header`; Commercial + Finance jointly manage `Contract Commercial Profile` (e.g., amending customer/rounding/policy without unlocking BOQ engineering lines). | Tangled permissions on `BOQ Header`. | — |

#### (c) Architect Recommendation & Concrete Design
Adopt **Option A**:
1. **Add `Contract Commercial Profile` (1:1 with `BOQ Header`, linked `Project` & `Company`):**
   - Stores: `boq_header` (unique), `project`, `company` (synced/validated against `Project.company`), `customer` (mandatory before first IPC), `currency` (defaults from Company currency; validated against `Sales Invoice.currency`), `currency_precision` / `rounding_mode` (`ROUND_HALF_UP` default), `rounding_tolerance`, `allow_provisional_rate_certification` (default `0`), `unpriced_scope_policy` (`Allow Priced Portion Only | Block Entire Item`), `overrun_certification_policy` (`Strict Approved Scope | Configurable Threshold`), `overrun_threshold_pct`, `negative_ipc_invoicing_enabled` (default `0` until Finance confirms GL/credit-note policy per `DEC-09`!), and `deduction_calculation_mode` (locked to `"Manual Verified Summary"` in Phase 2 per `DEC-08`).
2. **Add Typed Financial Summary & Cumulative Balance Block on `IPC Calculation`:**
   - **Work Certified Section (Calculated from `IPC Calculation Item`):**
     - `cum_certified_gross_original`, `cum_certified_gross_variations`, `cum_certified_gross_total`
     - `prev_certified_gross_total` (carried from `previous_approved_ipc`)
     - `period_certified_gross_total` (`= cum_certified_gross_total - prev_certified_gross_total`)
   - **Typed Summary Deductions / Additions / Tax Block (`Manual Verified Summary` in Phase 2; zero hardcoded tax/GL rules):**
     - **Advance Payment (`DEC-05`):** `opening_advance_balance`, `cum_advance_recovered_prev`, `period_advance_recovery` (with server sanity cap: cumulative advance recovered cannot exceed total contract advance received unless explicitly overridden with Finance reason), `remaining_advance_balance`.
     - **Initial Retention 5% (`DEC-06`):** `cum_initial_retention_prev`, `period_initial_retention_withheld`, `period_initial_retention_released`, `cum_initial_retention_balance`.
     - **Final Retention 5% (`DEC-07`):** `cum_final_retention_prev`, `period_final_retention_withheld`, `period_final_retention_released`, `cum_final_retention_balance`.
     - **Other Deductions / Additions (`DEC-08` summary):** Structured child or summary breakdown (`Materials on Site (MOS)`, `Social Insurance / Statutory Withholding`, `Penalties / Back-Charges`, `Other Commercial Adjustments`) summing to `period_other_net_adjustments`, plus `tax_treatment_reference`, `period_vat_amount` (if applicable per Finance `FD-02`), and `approved_net_payable` **with exact server-enforced arithmetic identity** (`period_certified_gross_total - period_advance_recovery - net_retention_movement + period_other_net_adjustments + period_tax_adjustment == approved_net_payable`).

#### (d) Worked EGP End-to-End Numerical Walkthrough (`IPC-000 → IPC-001 → IPC-002`)
*(Illustrative example showing schema reconciliation arithmetic only; exact contractual bases/VAT sequencing remain gated by Finance sign-off `FD-02` under `DEC-08`.)*

Suppose Government Direct Contract `PROJ-GOV-01` has Total Contract Advance = `300,000.00 EGP` (recovered at 15% of Gross Work), Initial Retention = `5%`, Final Retention = `5%`, and starts mid-stream at `IPC-000`:

| Line Item / Balance | `IPC-000` (Opening Locked) | `IPC-001` (Period 1) | `IPC-002` (Period 2) | Reconciliation Invariant |
|---|---:|---:|---:|---|
| **Cumulative Gross Certified Work** | `500,000.00` | `900,000.00` | `1,300,000.00` | Sum of `IPC Calculation Item.cum_certified_value` |
| Less: Prior Cumulative Gross Certified | `—` | `(500,000.00)` | `(900,000.00)` | Carried from `previous_approved_ipc` |
| **Period Gross Certified Work** | **`0.00` (Opening)** | **`400,000.00`** | **`400,000.00`** | Drives recognized contract revenue |
| Less: Period Advance Recovery (15% ref) | `(75,000.00)` cum recovered | `(60,000.00)` | `(60,000.00)` | `Remaining Advance`: `225,000 → 165,000 → 105,000` |
| Less: Period Initial Retention (5% ref) | `(25,000.00)` cum held | `(20,000.00)` | `(20,000.00)` | `Cum Initial Retention`: `25,000 → 45,000 → 65,000` |
| Less: Period Final Retention (5% ref) | `(25,000.00)` cum held | `(20,000.00)` | `(20,000.00)` | `Cum Final Retention`: `25,000 → 45,000 → 65,000` |
| Other Verified Deductions / Additions | `0.00` | `(4,000.00)` (e.g. insurance ref) | `+10,000.00` (e.g. MOS ref) | Typed summary + private backup worksheet |
| **Net Before VAT / Tax Ref** | `—` | **`296,000.00`** | **`310,000.00`** | Matches `Gross - Advance - Retentions ± Other` |
| VAT / Tax Ref (per Finance `FD-02` rule) | `—` | e.g. `+56,000.00` *(14% on gross or net per Finance)* | `+56,000.00` | **Must match Finance `FD-02` ERPNext `Sales Invoice` tie-out field!** |
| **`approved_net_payable` → `Sales Invoice` Total** | **Blocked (Non-Invoiceable)** | **`352,000.00`** | **`366,000.00`** | `abs(SI_total - approved_net_payable) <= tolerance` |

#### (e) Discussion Questions for Manager & Online AI Reviewer
1. Confirm creating `Contract Commercial Profile` (1:1 with `BOQ Header`) rather than adding `customer`/`currency`/financial policies onto `BOQ Header` directly.
2. Confirm including the **typed Manual Verified Summary buckets & running cumulative balances** (`Advance 15%`, `Initial Retention 5%`, `Final Retention 5%`, `Other`, `Tax Ref`) in Phase 2 (`calculation_mode = "Manual Verified Summary"`) while keeping automated formulas/GL generation in the separate Deductions Plan (`DEC-08`).

---

### Decision AD-04: Unpriced Drawing Scope (`Pending Pricing`), Banded Valuation Math & Partial-Visibility Security

#### (a) Problem Statement & Code Evidence
Three critical technical edges appear in the Phase 1 implementation:
1. **Whole-Item `Pending Pricing` Trap (`progress_measurement.py:2746-2789`):** When an item starts at `100 units @ 10 EGP` (`Contract Priced`) and Technical Office approves a drawing revision increasing scope to `130 units` while Commercial pricing is still `Pending Pricing`, `get_accepted_progress_as_of` sets item-level `pricing_status = "Pending Pricing"`, even though `rate_bands` still holds `[{"from_qty": 0, "to_qty": 100, "qty": 100, "rate": 10}]`. Blocking the entire item whenever `pricing_status == "Pending Pricing"` (as `construction-erp-pilot-plan.md` line 314 hints) would freeze cash flow on the contracted `100` units (`1,000 EGP`)!
2. **Handoff Security & Precision Gaps (`progress_measurement.py:2282-2303, 2818-2927`, `PHASE2_IPC_PLAN.md:41`):**
   - `PHASE2_IPC_PLAN.md:41` proposes calling `get_accepted_progress_as_of` *"using a service identity authorized to see the complete handoff"*. **That is a privilege-escalation risk:** if an unauthorized or partially-scoped user triggers IPC preparation, running under an elevated service account exposes restricted project/WBS measurement data.
   - `get_accepted_progress_as_of` serializes values with binary `flt()`, omits the included `Progress Measurement` / Line ID manifest, and uses `DEFAULT_VALUE_PRECISION = 6` in `boq_valuation.py:42` whereas certificates/invoices settle in 2-decimal currency (e.g., `0.01 EGP`).
3. **Partial-Reader IPC Visibility (`PHASE2_IPC_PLAN.md:92`):** Draft leaves open whether a partially-authorized user (allowed on some WBS nodes only) sees a masked partial view of an IPC or is denied the entire IPC. Partial masking on a financial certificate leaks hidden lines by subtracting visible lines from the invoice/certificate header total.

#### (b) Structured Options Comparison

| Sub-Topic | Option A *(Recommended)* | Option B |
|---|---|---|
| **Partially Priced Drawing Revisions** | **Allow certifying up to `priced_qty` (`bands_total_qty`)** using approved contract bands; hold unpriced quantity (`> bands_total_qty`) as visible `Unpriced Scope Exposure` (certifiable only after pricing approval, or via contract-enabled `Provisional Rate`). | **Block the entire `BOQ Item`** whenever `pricing_status == "Pending Pricing"` (risks freezing contractor cash flow on original tender scope). |
| **Handoff Query Identity & Partial Readers** | Execute handoff strictly under **calling user's session identity** (never escalate to Administrator/service user); **fail closed on whole `IPC Calculation`** read/create/export/print if user lacks access to the complete BOQ/Project/WBS scope (`is_complete_boq_handoff`). | Run preparation under service account and mask/hide restricted lines inside `IPC Calculation` (high risk of subtotal leakage and invoice mismatch). |

#### (c) Architect Recommendation & Concrete Design
1. **New Pure-Python Function `evaluate_quantity_against_bands(...)` in `boq_valuation.py`:**
   - Given `cum_qty` (`Decimal`), `rate_bands` (`Decimal` list), and `factor` (`Decimal > 0`):
     - Let `priced_cap_qty = bands_total_qty(rate_bands)`.
     - If `cum_qty <= priced_cap_qty`: evaluate `trim_bands_to_qty(rate_bands, cum_qty) * factor` at `currency_precision` (`ROUND_HALF_UP`).
     - If `cum_qty > priced_cap_qty`:
       - If item is `Pending Pricing` and `allow_provisional_rate_certification == 0`: **cap certifiable priced quantity at `priced_cap_qty`**, display `unpriced_exposure_qty = cum_qty - priced_cap_qty`, and block certifying above `priced_cap_qty` until pricing approval arrives.
       - If `pricing_status == "Provisional Rate"` AND `Contract Commercial Profile.allow_provisional_rate_certification == 1`: value excess at provisional rate, tag line `is_provisional_valuation = 1` for explicit reconciliation once final rate is approved.
       - Note on **Pure Quantity Reduction with Band Preservation (`rate_basis = "Contract Rate Unchanged"`):** Look carefully at `boq_valuation.py:324-327` — `trim_bands_to_qty` trims from the **top band down**, matching how cumulative certified quantity is valued up through the bands (`0..100` at `10`, `100..130` at `12`). Thus `120` cumulative certified units evaluates to `100*10 + 20*12 = 1,240`, and a subsequent `-1` correction to `119` evaluates to `100*10 + 19*12 = 1,228` (period movement `-12`, exact band-consistent reversal!).
2. **Phase 2 Decimal & Manifest Handoff Adapter (Additive Server Service):**
   - Calls internal Phase 1 resolution under **`frappe.session.user`** (NO service-user elevation; extends `BROWSE_ROLES` in `execution_tree_rules.py` or IPC query policy cleanly for authorized Commercial/Contracts/Finance readers).
   - Returns exact `Decimal`-string serialized values (zero `flt()` rounding before valuation), complete `included_measurements` manifest (`pm_name`, `pm_line_name`, `measurement_type`, `measurement_date`, `period_cutoff_date`, `qs_accepted_on`, `boq_item`, `boq_item_stage`, `period_qty_delta`), and `Contract Commercial Profile` context (`customer`, `company`, `currency`).
3. **Fail-Closed Whole-IPC Visibility:**
   - Any user reading, printing, exporting, or creating/refreshing an `IPC Calculation` must pass complete BOQ / Project / WBS / `User Scope Context` authorization across the whole BOQ Header (plus `QS Engineer` / `Commercial` / `Accountant` / `PM` / `Owner` role rights). Partial WBS site engineers keep using `Progress Measurement` (with masked aggregates) and **cannot** view partial financial IPCs.

#### (d) Worked Banded Valuation & Rounding Examples (`factor` & Quantization)

| Scenario | Previous Certified (`qty` / `value`) | Rate Bands (`from–to @ rate`) & `factor` | Current Cum Certified `qty` | Exact Unrounded Cum Value | Quantized Cum Value (`2 dec, HALF_UP`) | Period Value (`Current Cum - Prev Cum`) |
|---|---|---|---|---|---|---|
| **1. Excess Above Tender (`100 -> 130`)** | `100` / `1,000.00` | `0–100 @ 10`, `100–130 @ 12`; `factor=1` | `130` | `1,360.0000` | `1,360.00` | **`+360.00`** |
| **2. Whole Quantity Retroactive** | `100` / `1,000.00` | `0–130 @ 12`; `factor=1` | `130` | `1,560.0000` | `1,560.00` | **`+560.00`** (captures retroactive `+200` on prior 100 units!) |
| **3. Linked `-1` Correction in Band 2** | `120` / `1,240.00` | `0–100 @ 10`, `100–130 @ 12`; `factor=1` | `119` | `1,228.0000` | `1,228.00` | **`-12.00`** (D12 `Quantity Movement`) |
| **4. Unpriced Drawing Revision (`100 -> 130 Pending`)** | `80` / `800.00` | `0–100 @ 10` (priced cap = `100`); `120` measured | `100` *(20 unpriced exposure)* | `1,000.0000` | `1,000.00` | **`+200.00`** (unpriced `20` held outside payable) |
| **5. `factor != 1` & Cent Quantization** | `10` / `33.33` | `0–50 @ 10`; `factor = 0.3333` | `30` | `99.9900` | `99.99` | **`+66.66`** (never `33.33 * 2` drift; `cum - prev` guarantees zero drift) |

**Key Rounding Invariant:** Always compute `period_certified_value = round_currency(cum_certified_value) - round_currency(prev_certified_value)`, and compute header Gross Certified Total as `SUM(round_currency(line.cum_certified_value)) - SUM(round_currency(line.prev_certified_value))` (reconciled line-by-line) so `SUM(line.period_certified_value) == header.period_certified_gross_total` to **`0.00` tolerance**!

#### (e) Discussion Questions for Manager & Online AI Reviewer
1. When a drawing increases quantity (`100 → 130`) before pricing is finalized, should Commercial still be permitted to certify up to the **contract-priced quantity (`100`)** while holding the unpriced `30` as visible `Unpriced Scope Exposure`?
2. Confirm **fail-closed whole-IPC visibility** (only users authorized for the whole BOQ/Project can view or prepare an IPC; no partial-line masking on financial certificates).

---

### Decision AD-05: Document Structure & Core Selling-Point Deliverables

#### (a) Problem Statement
- `PHASE2_IPC_PLAN.md` covers backend controls well, **but treats IPC purely as an internal validation plumbing exercise**.
- Because **IPC is the core selling point of Construction ERP**, prospects and Finance/Commercial teams evaluate the product based on:
  1. **Bilingual English / Arabic RTL IPC Certificate Print Package (`مستخلص جاري`):** Showing Original vs. Revised BOQ, Previous Certified vs. Current Period vs. Cumulative Certified, WIP, Advance Recovery (15%), Initial Retention (5%), Final Retention (5%), Net Payable in numbers and Arabic/English words, and dual signature blocks — matching the existing `Construction Bilingual Sales Invoice` (`bilingual_sales_invoice.json`).
  2. **IPC Commercial Reconciliation Workbench (Desk UX):** Side-by-side interactive comparison per BOQ Item (`Contract Qty`, `Revised Qty`, `Pricing Status`, `Rate Bands Tooltip`, `Accepted Measured Cum`, `Prior Certified`, `Proposed Certified`, `Period Delta`, `Uncertified WIP`, `Unpriced Exposure`, `D12 Negative Classification`) with 1-click drill-down into included `Progress Measurement` sheets, `BOQ Item Stage` WBS breakdown, and `BOQ Quantity Revision` PDFs.
  3. **Finance `Sales Invoice` "Link Approved IPC" Picker & Live Tie-Out Banner:** Prevents Finance from typing stale summary figures manually — selecting a `Commercial Approved` IPC auto-populates `Sales Invoice IPC Summary`, displays a live green/red variance bar (`Invoice Total vs. Approved Net Payable`), and explains any blocking variance before Save/Submit.
  4. **IPC Register & Contract Financial Status Report:** One executive view showing Contract Value (Original vs. Revised), Cumulative Certified %, Uncertified WIP Value, Remaining Advance Balance, Initial Retention Held, Final Retention Held, Linked Sales Invoices, and Live ERPNext AR `outstanding_amount` / Cash Collected.

#### (b) Structured Options Comparison

| Criterion | Option A: Single Implementation-Grade `PHASE2_IPC_PLAN.md` Including Selling-Point Deliverables *(Recommended)* | Option B: Split Executive Plan + Companion Technical Spec | Option C: Backend, Workflow & Invoice Validation Only |
|---|---|---|---|
| **HoE / Executive Review Speed** | Good (executive summary + decisions upfront, technical blueprints & selling-point specs immediately traceable in one file). | Slightly faster skim for non-technical executives, two docs to keep in sync. | Fast read, misses the product value proposition. |
| **Engineering Readiness** | **Immediate.** Slice 2A–2D engineers get exact DocTypes, lock order, `Sales Invoice` hooks, permissions, UX workbench, print format, and report specs in one authoritative plan. | High readiness, requires cross-referencing two docs. | **Under-delivers.** Produces an invisible backend engine without a demoable commercial IPC workflow. |

#### (c) Architect Recommendation
Adopt **Option A**: Once management confirms `AD-01`–`AD-05` in this report, consolidate all revisions into **`PHASE2_IPC_PLAN.md`** as the single authoritative Phase 2 engineering and product blueprint covering backend integrity, `Sales Invoice` tie-out, AND the 4 flagship commercial deliverables (`Bilingual EN/AR IPC Print`, `IPC Reconciliation Workbench`, `Finance Link Picker & Variance Banner`, and `IPC Register & Financial Status Report`).

---

## 5. End-to-End Technical Architecture Blueprint

### 5.1 Rollout Flag & Proposed Data Model

#### A. New Rollout Flag (`Construction Settings` & `construction/services/feature_flags.py`)
- Add `enable_ipc_certification` (`Check`, default `0`) to `Construction Settings` and `IMPROVE_NOW_FLAGS`.
- Prerequisite check: enabling `enable_ipc_certification` requires `enable_progress_measurement_ledger == 1` (cannot run ledger-backed IPCs while scalar stage writes are unlocked).
- **Legacy Stage Certification Lockout:** Once `enable_ipc_certification == 1` OR any non-cancelled `IPC Calculation` exists for a `BOQ Header`, **`BOQ Item Stage` (`boq_item_stage.py`) hard-blocks manual edits to `certified_qty` and `stage_status = "Certified"`**, preserving existing legacy stage `certified_qty` values untouched (mirrored from Phase 1's `is_scalar_measurement_locked` pattern).

#### B. Proposed New Construction DocTypes & Child Tables

| # | DocType | Key Fields & Relationships | Key Constraints & DB Indexes |
|---|---|---|---|
| **1** | **`Contract Commercial Profile`** | `boq_header` (`Link`, unique), `project` (`Link`), `company` (`Link`), `customer` (`Link → Customer`), `currency` (`Link → Currency`), `currency_precision` (`Int`, default `2`), `rounding_mode` (`Select: ROUND_HALF_UP`), `rounding_tolerance` (`Float`, default `0.01`), `allow_provisional_rate_certification` (`Check`), `unpriced_scope_policy`, `overrun_certification_policy`, `overrun_threshold_pct`, `negative_ipc_invoicing_enabled` (`Check`, default `0`), `deduction_calculation_mode` (`Select: Manual Verified Summary`, locked in Phase 2), `status` (`Draft | Active | Amended`). | Unique `boq_header` (1:1); `company` must match `Project.company`; `Active` required before submitting any non-opening IPC. |
| **2** | **`IPC Calculation`** | `boq_header`, `project`, `company`, `customer`, `currency`, `commercial_profile`, `is_opening_baseline` (`Check`), `sequence_no` (`Int`: `0` for `IPC-000`, `1, 2...`), `ipc_number` (`IPC-000`, `IPC-001`...), `period_start_date`, `period_cutoff_date`, `previous_approved_ipc` (`Link → IPC Calculation`), `status` (`Draft | Submitted for Certification | Returned | Consultant Certified | Pending Reconciliation | Commercial Approved | Rejected | Superseded`), **`invoicing_status`** (`Not Applicable (Opening) | Pending Invoice | Draft Invoice Linked | Invoiced | Zero-Net Closed | Invoice Cancelled — Re-issue Required`), `source_observed_at`, `cutoff_end_timestamp`, `site_timezone`, `pre_opening_history_unavailable`, `source_payload_json` (immutable copy), `source_payload_sha256`, `valuation_rule_version` (`ipc-valuation/v1`), `approved_snapshot_sha256`, external consultant fields (`external_consultant_name`, `consultant_certificate_ref`, `consultant_certified_date`, `consultant_signed_pdf`, `consultant_pdf_sha256`), Work Certified totals, Typed Financial Summary & Cumulative Balance fields (`Advance`, `Initial Retention`, `Final Retention`, `Other`, `Tax Ref`, `approved_net_payable`), SoD actor stamps (`prepared_by`, `submitted_by`, `consultant_recorded_by`, `commercial_approved_by`, `finance_verified_by`), `linked_sales_invoice` (read-only back-link), `items` (`Table → IPC Calculation Item`), `measurement_snapshots` (`Table → IPC Measurement Snapshot`), `invoice_link_logs` (`Table → IPC Invoice Link Log`). | **DB Unique:** `(boq_header, sequence_no)` (unique active chain, excluding `Rejected`/`Superseded` via active sequence guard); `(boq_header, ipc_number)` unique; Index `["boq_header", "status"]`, `["project", "invoicing_status"]`. Enforce at most **1 non-terminal open IPC** (`Draft` / `Submitted` / `Consultant Certified` / `Pending Reconciliation`) per `boq_header`. |
| **3** | **`IPC Calculation Item`** *(Child)* | `boq_item` (`Link`), `boq_structure`, `item_title_snapshot`, `uom`, `original_qty`, `effective_approved_qty`, `pricing_status_snapshot`, `rate_basis_snapshot`, `rate_bands_snapshot_json`, `factor_snapshot`, `cum_accepted_measured_qty`, `opening_balance_qty`, `prev_certified_qty`, `prev_certified_value`, `cum_submitted_qty`, `period_submitted_qty`, `cum_certified_qty`, `period_certified_qty`, `uncertified_wip_qty`, `unpriced_exposure_qty`, `cum_certified_value`, `period_certified_value`, `is_provisional_valuation`, `negative_classification` (`None | Quantity Movement | Value Movement | Commercial Adjustment`), `difference_reason`, `reference_correction_measurement`. | Exact Decimal valuation & rounding; unique `(parent, boq_item)`. |
| **4** | **`IPC Measurement Snapshot`** *(Child)* | `boq_item`, `boq_item_stage` (nullable for direct item), `execution_node`, `execution_node_path_snapshot`, `stage_plan_status_snapshot`, `cum_accepted_qty`, `opening_balance_qty`, `late_accepted_qty`, `included_pm_manifest_json` (exact `pm_name`, `pm_line_name`, `period_qty_delta`, `qs_accepted_on`), `consultant_location_note`. | Strictly read-only supporting evidence (`AD-01`); explains Stage/WBS quantities behind each `BOQ Item` without altering payment math. |
| **5** | **`IPC Invoice Link Log`** *(Child)* | `sales_invoice`, `action` (`Linked Draft | Submitted | Cancelled | Unlinked / Re-issue`), `actor`, `timestamp`, `invoice_total_snapshot`, `reason`. | Append-only audit history preserving prior cancelled/re-issued invoices (`DEC-01`, `DEC-10`). |

#### C. Existing DocType Extensions & ERPNext `Sales Invoice` Integration
- **`BOQ Item`:** Unhide and populate read-only `quantity_certified` (`Float`, updated atomically on `Commercial Approved` IPCs and rollups); add read-only `last_certified_ipc` / `cum_certified_value`.
- **`BOQ Header`:** Add read-only `total_certified_value` (`Currency`), `last_approved_ipc` (`Link → IPC Calculation`).
- **Downstream Consumer Updates:** Update `construction/services/variation_orders.py:121, 204` and `construction/services/boq_export_service.py:333` so when `enable_ipc_certification` is ON, certified progress is read from `BOQ Item.quantity_certified` / `IPC Calculation` rather than legacy `BOQ Item Stage.certified_qty`.
- **ERPNext `Sales Invoice` Parent Custom Fields (in `install.py` — NO collision with child `Sales Invoice Item.is_progress_billing`):**
  1. `is_ipc_invoice` (`Check`, default `0`, on `Sales Invoice` parent) — cleanly distinct from child `Sales Invoice Item.is_progress_billing`!
  2. `ipc_summary` (`Table → Sales Invoice IPC Summary`, `depends_on: "eval:doc.is_ipc_invoice == 1"`).
  3. **`active_ipc_lock`** (`Data`, `hidden: 1`, `read_only: 1`, `no_copy: 1`, **`unique: 1`**) — MariaDB `UNIQUE` nullable column set by server hooks to `ipc_calculation` while `docstatus < 2` (`Draft` or `Submitted`), and set to `NULL` (SQL `NULL` allows unlimited cancelled rows!) upon `Sales Invoice.on_cancel` / `on_trash`. **Guarantees true database-level 1:1 active invoice uniqueness even under concurrent inserts.**
- **`Sales Invoice IPC Summary` (Child Table on `Sales Invoice`, per `DEC-02`/`DEC-04`):**
  - Holds ONLY: `ipc_calculation` (`Link → IPC Calculation`), `ipc_number`, `ipc_period_start`, `ipc_period_end`, `boq_header`, `project`, `gross_certified_value`, `advance_recovery_summary`, `initial_retention_summary`, `final_retention_summary`, `other_deductions_additions_summary`, `tax_treatment_reference`, `approved_net_payable`, `commercial_approval_status`, `commercial_approved_by`, `approved_snapshot_sha256`.
  - **Enforce `DEC-04` on `Sales Invoice` when `is_ipc_invoice == 1`:** Block saving/submitting if ANY `Sales Invoice Item` row has `is_progress_billing == 1`, `boq_header`, `boq_structure`, `boq_item`, or `boq_item_stage` populated.
  - **Accounting Dimension Check (`install.py:240-262`):** Ensure the `BOQ Item` Accounting Dimension is NOT marked `mandatory` for `Sales Invoice` / `Income` accounts (or allow summary-only IPC invoice lines without item-level `boq_item`, since `DEC-04` explicitly forbids BOQ items on `Sales Invoice`). Must be explicitly verified on `v16.localhost` in Slice 2C!

---

### 5.2 Lifecycle State Machine & Orthogonal Invoicing Status

Separating **`IPC Calculation.status`** (Commercial/Certification Lifecycle) from **`IPC Calculation.invoicing_status`** (Finance Invoicing Lifecycle) ensures that if Finance cancels a `Sales Invoice` before payment (`on_cancel`), **Commercial's approved certificate remains intact and immutable** while Finance cleanly re-issues a replacement invoice.

```mermaid
stateDiagram-v2
    [*] --> Draft: "Create IPC (Period > last approved)"
    Draft --> SubmittedForCert: "Submit (Freeze Source Snapshot + Manifest)"
    SubmittedForCert --> Returned: "Return for Correction (Reason Required)"
    Returned --> Draft: "Re-open New Revision"
    SubmittedForCert --> ConsultantCertified: "Record Signed PDF + SHA-256 + Certified Qtys"
    SubmittedForCert --> Rejected: "Consultant / Commercial Reject (Reason)"
    ConsultantCertified --> PendingReconciliation: "If Net < 0 or Policy Flagged"
    ConsultantCertified --> CommercialApproved: "Independent Approver (Net >= 0)"
    PendingReconciliation --> CommercialApproved: "QS + Commercial + Finance Reconciled"
    ConsultantCertified --> Rejected: "Reject (Reason)"
    CommercialApproved --> Superseded: "Formal Reversal / Superseded Only"

    state "IPC-000 Opening Path" as Opening {
        [*] --> OpeningDraft: "is_opening_baseline = 1"
        OpeningDraft --> OpeningLocked: "Commercial + Finance Joint Lock"
    }
```

**Orthogonal `invoicing_status` Transitions (on `Commercial Approved` IPCs):**
- `Not Applicable (Opening)` (permanent for `IPC-000`)
- `Pending Invoice` → `Draft Invoice Linked` (on `Sales Invoice.validate` with `docstatus == 0`) → `Invoiced` (on `Sales Invoice.on_submit`, writes `linked_sales_invoice`)
- `Pending Invoice` → `Zero-Net Closed` (if `approved_net_payable == 0` and policy `FD-06` elects no zero-value invoice)
- `Invoiced` / `Draft Invoice Linked` → `Invoice Cancelled — Re-issue Required` (on `Sales Invoice.on_cancel` / `on_trash` with mandatory Finance cancellation reason; clears `active_ipc_lock` to `NULL` and appends to `IPC Invoice Link Log`, allowing a single new `Sales Invoice` to be linked).

---

### 5.3 Mathematical & Accounting Invariants (Exact Decimal)

1. **Decimal-Only Valuation:** All IPC calculations run via Python `decimal.Decimal` (`ROUND_HALF_UP` at `Contract Commercial Profile.currency_precision`, default `2`), never `flt()`.
2. **Line Carry-Forward & Period Delta Identity:**
   - `line.period_certified_qty = line.cum_certified_qty - line.prev_certified_qty`
   - `line.period_certified_value = round_curr(line.cum_certified_value) - round_curr(line.prev_certified_value)`
   - `line.uncertified_wip_qty = max(0, line.cum_accepted_measured_qty - line.cum_certified_qty)`
3. **Header Reconciliation Invariants:**
   - `header.period_certified_gross_total == SUM(line.period_certified_value)`
   - `header.cum_certified_gross_total == header.prev_certified_gross_total + header.period_certified_gross_total`
   - `header.approved_net_payable == header.period_certified_gross_total - period_advance_recovery - (period_initial_retention_withheld - period_initial_retention_released) - (period_final_retention_withheld - period_final_retention_released) + period_other_net_adjustments + period_tax_adjustment`
4. **D12 Negative-Line Validation:** Whenever `line.period_certified_qty < 0` OR `line.period_certified_value < 0`, the line MUST declare `negative_classification` in `{"Quantity Movement", "Value Movement", "Commercial Adjustment"}` plus a non-empty `difference_reason` (and reference the accepted `-1` `Progress Measurement` or `BOQ Quantity Revision` where applicable).
5. **Negative Net Gate (`DEC-09`):** Whenever `approved_net_payable < 0`:
   - `IPC Calculation` must pass `Pending Reconciliation` with QS + Commercial + Finance verification stamps; AND
   - `Sales Invoice.submit` blocks negative invoices unless `Contract Commercial Profile.negative_ipc_invoicing_enabled == 1` (which remains `0` until Finance confirms Credit Note `is_return` / Egyptian ETA e-invoice treatment under `FD-05`).
6. **Canonical SHA-256 Digests:**
   - `source_payload_sha256`: canonical JSON (`sort_keys=True, separators=(",", ":")`) of the exact Decimal handoff payload (`observed_at`, `cutoff_end_timestamp`, items, bands, PM manifest, `late_activity` snapshot).
   - `approved_snapshot_sha256`: canonical JSON of `IPC Calculation` header totals, financial summary, per-item certified quantities/values/bands, `valuation_rule_version = "ipc-valuation/v1"`, and `consultant_pdf_sha256`. Stored on `Sales Invoice IPC Summary` and re-verified on `Sales Invoice.on_submit` to detect any tampering or drift.

---

### 5.4 Concurrency, Deadlock-Free Canonical Lock Order & Failure Atomicity

Because ERPNext/Frappe locks a submitted/saved document in MariaDB **before** running doc event hooks (`on_submit`, `on_cancel`), acquiring `tabBOQ Header` locks inside `Sales Invoice` hooks would invert lock order against BOQ/Measurement writers (`tabBOQ Header → tabIPC Calculation`) and cause MariaDB deadlocks!

| Workflow Path | Canonical Lock Acquisition Order | Why Deadlock-Free & Race-Safe |
|---|---|---|
| **IPC Prepare / Submit / Certify / Commercial Approve** | 1. `tabBOQ Header` (`FOR UPDATE NOWAIT`)<br>2. `tabIPC Calculation` (prior + current, `ORDER BY sequence_no ASC FOR UPDATE NOWAIT`)<br>3. `tabBOQ Item` (`ORDER BY name ASC FOR UPDATE NOWAIT` on approval rollup) | Single directional hierarchy matching Phase 1 (`boq_transactions.py:40-56`). Serializes competing drafts/approvals for the same BOQ, re-reads latest approved IPC under lock, and rolls back atomically on any failure. |
| **`Sales Invoice` Validate / Before Submit / On Submit / On Cancel / On Trash** | 1. `tabSales Invoice` *(locked natively by Frappe)*<br>2. `tabIPC Calculation` (`FOR UPDATE NOWAIT`) — **NEVER locks `tabBOQ Header`!** | `Commercial Approved` IPCs are permanently immutable (`BOQ Header` edits cannot change approved IPC amounts). Locking only `tabIPC Calculation FOR UPDATE NOWAIT` guarantees **zero lock-order cycle** with BOQ writers while preventing two `Sales Invoice` submits from claiming the same IPC. |

- **Double-Layer 1:1 Uniqueness:** Lock `tabIPC Calculation FOR UPDATE NOWAIT` in `Sales Invoice.validate / before_submit / on_submit` AND enforce `UNIQUE(active_ipc_lock)` on `tabSales Invoice` (`active_ipc_lock = ipc_calculation` when `docstatus < 2`, `NULL` when cancelled/trashed).
- **Idempotency & Stale Snapshots:** Repeated identical transition requests (e.g., network retry after `Commercial Approved` or already `Invoiced` for the same `Sales Invoice`) return idempotently; conflicting retries or stale draft basis (`source_payload_sha256` mismatch / new approved IPC superseded baseline) throw a clear concurrency/reload error and roll back completely (`current_boq_sql` `before_commit` abort guard pattern).
- **Server-Only Rollup Guards:** Use Python `ContextVar` guards (like `_PM_TRANSITION_GUARD` and `_PROGRESS_ROLLUP_GUARD` in `progress_measurement.py:40-41`) so `BOQ Item.quantity_certified` and `BOQ Header.total_certified_value` cannot be altered by REST/direct `doc.save()` calls outside governed IPC transitions.

---

### 5.5 Security, Permissions, Private PDF Gate & Bilingual Wiring

1. **Permission Hooks (`construction/hooks.py`):**
   - Add `"Contract Commercial Profile"` and `"IPC Calculation"` to `BOQ_CHILD_DOCTYPES` in `construction/overrides/boq_permissions.py` (inheriting `BOQ Header` read + `User Scope Context` containment + wildcard `scope_enforcement.py`).
   - Add `"Contract Commercial Profile"` and `"IPC Calculation"` to `BOQ_PARENT_DOCTYPES` in `construction/overrides/file_permissions.py` so private signed consultant PDFs attached to IPCs are protected identically in `File.has_permission` and `construction.overrides.file_download.download_file`.
2. **File Attachment Integrity:** Enforce `validate_private_pdf_attachment` + `compute_file_sha256` (`quantity_revisions.py:179-260`) on `consultant_signed_pdf` (rejects non-private files, non-`%PDF-` headers, and cross-document file hijacking).
3. **Desk & REST Boundary Parity:** Every transition (`submit_ipc`, `record_consultant_certification`, `approve_commercial_ipc`, `return_ipc`, `reject_ipc`, `lock_ipc_opening`) runs exclusively through server-validated controller/service methods enforcing roles, explicit project membership, `User Scope Context`, and non-bypass SoD — blocking direct `doc.save()` status jumps via Desk or `/api/resource/IPC Calculation`.
4. **Handoff & Read Privacy:** Execute handoff strictly as `frappe.session.user` (never an elevated service account); extend `BROWSE_ROLES` / IPC query permissions explicitly for authorized Commercial/Finance roles; fail closed on whole `IPC Calculation` when user lacks complete BOQ/Project/WBS visibility.
5. **Bilingual EN/AR Wiring:** Register `Contract Commercial Profile`, `IPC Calculation`, `IPC Calculation Item`, `IPC Measurement Snapshot`, `IPC Invoice Link Log`, and `Sales Invoice IPC Summary` in `hooks.py` `translated_doctypes` (`["ar"]`).

---

## 6. Open Commercial, Finance & HoE Policy Register (`FD-01`–`FD-07`)

*(Distinct from `AD-01`–`AD-05`: these are contractual, accounting, and tax inputs required from Pilot Owners, Finance, and Commercial before the relevant slice builds.)*

| ID | Policy / Evidence Needed | Options / Decision Required | Owner | Gates Slice |
|---|---|---|---|---|
| **FD-01** | **Pilot Contract & Historical Exhibits** | Name 1 live Egyptian Government Direct contract (`عقد مباشر`) + supply signed contract/award terms, 1 approved drawing/rate change, 2 consecutive signed payment certificates, measurement sheets, and `IPC-000` opening ledger balances (AR, advance balance, initial retention held, final retention held). | Owner + Commercial + Finance | **Slice 2A** |
| **FD-02** | **ERPNext `Sales Invoice` Field & Tax Tie-Out Blueprint** | Define exact `Sales Invoice` line/tax/deduction template and whether `approved_net_payable` ties to `Sales Invoice.grand_total`, `rounded_total`, or `net_total` (reflecting VAT + Egyptian withholding tax + advance/retention GL accounts). | Finance (Lead) | **Slice 2C** (and informs `2A` summary labels) |
| **FD-03** | **Currency Rounding Policy & Tolerance** | Confirm currency rounding precision (e.g., `2` decimal EGP, `ROUND_HALF_UP`), line vs. header rounding sequence, and maximum allowed invoice tie-out tolerance (e.g., `0.00` or `0.01 EGP`). | Finance + Commercial | **Slice 2B / 2C** |
| **FD-04** | **Overrun Ceiling & Provisional Rate Contract Rules** | Confirm whether unpriced drawing work can ever be billed on a provisional rate (`AD-04` contract toggle) and whether indicative BOQ overruns above a threshold (e.g., `125%`) require formal authority instruction before certification. | Commercial + HoE | **Slice 2A / 2B** |
| **FD-05** | **Negative IPC Net Credit-Note & ETA E-Invoice Route (`DEC-09`)** | Confirm exact ERPNext mode (`is_return = 1` linked to prior `Sales Invoice` vs. standalone Credit Note), VAT reversal, and Egyptian ETA e-invoicing handling. `negative_ipc_invoicing_enabled` stays `0` until confirmed. | Finance + Tax Advisor | **Slice 2C / Post-Pilot Neg-Net Gate** |
| **FD-06** | **Zero-Net IPC Invoicing Treatment** | When work offsets deductions so `approved_net_payable == 0.00`, close `IPC Calculation` as `Zero-Net Closed (No Invoice)` (recommended) OR require a zero-value statutory invoice. | Finance + Commercial | **Slice 2C** |
| **FD-07** | **Pre-Opening History Warning Disposition** | Confirm required evidence/sign-off note whenever `pre_opening_history_unavailable == True` appears on a target included in an IPC. | HoE + Commercial | **Slice 2A** |

---

## 7. Revised Delivery Slices (`2A`–`2D`) & Verification Gates

All site work stays strictly confined to **`v16.localhost`**, behind `enable_ipc_certification` (default `0`), and each slice requires passing Server, Stage-2, Linters (`ruff`, `semgrep` SQL suppression checks), JS regression checks, and multi-connection DB concurrency tests before opening the next slice.

| Slice | Core Deliverables (Backend + UX + Integration) | Minimum Acceptance & Verification Gate |
|---|---|---|
| **2A — Commercial Profile, Opening (`IPC-000`), Decimal Handoff Adapter & Security** | 1. `Contract Commercial Profile` DocType + `enable_ipc_certification` rollout flag.<br>2. Phase 2 Decimal/Manifest Handoff Adapter (`get_ipc_handoff_snapshot`: Decimal strings, included `Progress Measurement` / Line manifest, caller-session fail-closed enforcement, `BROWSE_ROLES` update).<br>3. `IPC Calculation` (`IPC-000` opening mode) + `IPC Measurement Snapshot` + permission/file/scope wiring (`boq_permissions.py`, `file_permissions.py`).<br>4. Pilot contract mapping (`FD-01`) + HoE schema review. | Reconcile a zero opening (`new contract`) and a mid-stream `IPC-000` opening against real pilot ledger figures. Prove fail-closed behavior for partial/unauthorized users, `pre_opening_history_unavailable` detection, `late_activity` freeze with `observed_at`, and non-escalation of caller identity. |
| **2B — BOQ-Item Valuation Engine, Certification Workflow, Legacy Lockout & Workbench** | 1. `evaluate_quantity_against_bands` in `boq_valuation.py` + `IPC Calculation Item` Decimal cumulative/period math.<br>2. Full state machine (`Draft → Submitted → Consultant Certified → [Pending Reconciliation] → Commercial Approved`, `Returned`, `Rejected`, `Superseded`), private `%PDF-` + SHA-256 gate, strict non-bypass SoD.<br>3. Legacy `BOQ Item Stage.certified_qty` lockout when flag is ON + `BOQ Item.quantity_certified` / `BOQ Header.total_certified_value` atomic rollups + `variation_orders.py` / `boq_export_service.py` reader switch.<br>4. **IPC Commercial Reconciliation Workbench UX** + **Bilingual EN/AR RTL IPC Print Format (`مستخلص جاري`)**. | Reproduce `350/330 → 600/+270 → 580/+250` item-level WIP without altering Stage quantities; verify skipped/omitted item carry-forward; test all 5 rate bases, `Unpriced Scope Exposure`, D12 negative lines, `factor != 1` cent rounding, dual-connection concurrency `FOR UPDATE NOWAIT`, rollback atomicity, REST-bypass denial, and EN/AR RTL print rendering. |
| **2C — 1:1 `Sales Invoice` Integration, Link Picker & Executive IPC Register** | 1. `Sales Invoice` custom fields (`is_ipc_invoice`, `ipc_summary`, nullable `active_ipc_lock UNIQUE`) + `Sales Invoice IPC Summary` child table.<br>2. `Sales Invoice` hooks (`validate`, `before_submit`, `on_submit`, `on_cancel`, `on_trash`) enforcing `DEC-01`–`DEC-04`, `DEC-10`, Accounting Dimension compatibility, deadlock-free `tabIPC Calculation FOR UPDATE NOWAIT` lock, total tie-out, and Finance cancellation/re-issue log.<br>3. **Finance "Link Approved IPC" Picker & Live Variance Banner** on `Sales Invoice` + **IPC Register & Contract Financial Status Report** (`Script Report` reconciling IPC balances to ERPNext AR `outstanding_amount`). | Desk + REST tests covering: 1:1 linkage, concurrent double-submit block (`active_ipc_lock`), unapproved IPC block, BOQ item row forbidden when `is_ipc_invoice = 1` (`DEC-04`), tampered total block, project/company/currency mismatch, cancellation + re-issue preserving Commercial approval, negative-net switch block until `FD-05` confirmed, and Finance tie-out test. |
| **2D — Pilot End-to-End Acceptance, Regression & Release Readiness** | 1. Reproduce two consecutive real signed pilot certificates (`IPC-000 → IPC-001 → IPC-002` + manual `Sales Invoices`) to `0.00` variance.<br>2. Re-verify historic IPC immutability after subsequent measurements, `-1` corrections, repricing, and WBS stage moves/renames.<br>3. Bilingual translation catalog sync + full CI (`Server`, `Stage-2`, `Linters`, `JS` tests) + operational guide + clean `v16.localhost` evidence bundle. | Signed pilot tie-out report from Commercial, QS, Finance, and HoE; zero unreviewed SQL suppressions; green CI on exact release candidate; explicit operational activation checklist before any non-test deployment. |

---

## 8. Management Walkthrough Guide & External AI (Perplexity) Verification Prompt

### 8.1 15-Minute Manager Sign-Off Checklist

1. **Confirm Strategic Positioning (`AD-05`):** Agree that Phase 2 delivers not only backend validation, but the **4 core selling-point capabilities** (`Bilingual EN/AR IPC Print`, `Reconciliation Workbench`, `Finance Link Picker & Variance Banner`, `IPC Register Report`).
2. **Lock the 5 Architecture Decisions (`AD-01`–`AD-05`):**
   - `AD-01`: BOQ-Item-level certification (`350 vs. 330`) + read-only WBS snapshot + unified `IPC Calculation` (`IPC-000` flag)?
   - `AD-02`: Internal recording of signed Consultant PDF + independent `Commercial/Contracts` Approver (strict SoD, no `Administrator` bypass) + independent Finance Invoicing?
   - `AD-03`: Add `Contract Commercial Profile` (1:1 with `BOQ Header`) + typed Manual Verified Summary buckets & running cumulative balances (keeping automated deduction/tax/GL engines deferred per `DEC-08`)?
   - `AD-04`: Certify up to contract-priced quantity (`bands_total_qty`) when drawing scope is `Pending Pricing`, execute handoff as caller (no service escalation), and fail closed on whole-IPC read?
   - `AD-05`: Consolidate full spec (including selling-point UX/Print/Reports) into `PHASE2_IPC_PLAN.md`?
3. **Assign Owners & Deadlines for `FD-01`–`FD-07`:** Especially selecting the pilot Government Direct contract (`FD-01`) and getting Finance's `Sales Invoice` tie-out specification (`FD-02`, `FD-03`, `FD-05`).

---

### 8.2 Copy-Paste Second-Opinion Review Prompt for Perplexity (Online AI Agent)

Copy the prompt below and attach/paste this entire Markdown file (`PHASE2_IPC_ARCHITECTURE_DECISION_REPORT.md`) into Perplexity to get an independent external engineering and domain audit:

```text
You are a Principal Construction ERP Architect and Egyptian Government Contracting / FIDIC & ERPNext v16 Expert.
I am attaching a complete, self-contained Architecture Review & Decision Report ("PHASE2_IPC_ARCHITECTURE_DECISION_REPORT.md") for Phase 2 Interim Payment Certificates (IPC) in our custom Frappe/ERPNext v16 Construction ERP app. IPC is our core commercial selling point.

Please audit this architecture critically against:
1. FIDIC Red Book (1999/2017 Clause 14) & Egyptian Government Direct Contracts (عقد مباشر / Law 182 of 2018 & executive regulations): indicative/remeasured BOQ, variations, 15% advance payment recovery, 5% initial retention (provisional handover) + 5% final retention (1-year final handover), materials on site, negative/corrective certificates, and Arabic/English billing requirements.
2. Egyptian Tax Authority (ETA) e-Invoicing & ERPNext v16 Sales Invoice / Accounting Dimension / Credit Note (`is_return`) realities.
3. Database concurrency (MariaDB InnoDB REPEATABLE READ, lock ordering between Frappe's Sales Invoice submit lock and BOQ Header locks), decimal precision/rounding, and fail-closed authorization security.
4. Commercial SaaS competitiveness (Procore, Autodesk Build, Oracle Primavera Unifier/Aconex, Odoo Construction): what makes an IPC module sell vs. fail in demos?

Output your audit in this exact structure:
1. Verdict Table on AD-01 through AD-05 (Approve / Approve with Modification / Reject + sharp rationale).
2. Top 5 Blind Spots or Edge Cases you still see in this architecture (including ETA e-invoicing, ERPNext Sales Invoice Accounting Dimension/GL impacts, cumulative rounding drift, or contract law nuances).
3. Specific Questions we MUST demand answers to from Finance/Commercial during pilot kickoff before Slice 2A starts.
4. Competitive UX/Feature Check: What 2-3 high-ROI polish items would make this IPC workflow unmistakably superior in live customer demos?
```
