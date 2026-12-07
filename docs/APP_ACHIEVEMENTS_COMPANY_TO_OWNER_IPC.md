# Achievements: Company → BOQ → Measurement → IPC → Owner IPC Financial Treatment

**Date:** 2026-12-07 · **App:** `construction` (Construction ERP) · **Platform:** Frappe v16 / ERPNext v16
**Audience:** Owner, General Manager, Head of Engineering, Finance, Commercial, QS, Engineering
**Purpose:** one readable record of what the application already does end to end, so the team can see the achieved scope before the remaining gates.

---

## 1. What has been achieved, in one paragraph

Construction ERP is no longer a BOQ add-on. It is a governed commercial lifecycle for construction contracts: organization and scope setup, contract BOQ with WBS and revision control, physical execution mapping, a field measurement ledger with independent QS acceptance, and a full Interim Payment Certificate engine that ingests the owner/consultant certificate, reconciles it line by line, records the owner's financial treatment (advance, retentions, VAT, withholding, penalties, adjustments), freezes an immutable approved snapshot, bridges to ERPNext `Sales Invoice` under a strict 1:1 lock, and tracks live receivables back in a bilingual register report.

---

## 2. The end-to-end chain

```mermaid
flowchart TD
    A["Company + Branch + Cost Center + Project"] --> B["User Scope Context (company/project/department)"]
    B --> C["BOQ Header (Draft → Pricing → Frozen → Locked)"]
    C --> D["BOQ Structure (WBS tree) → BOQ Item → BOQ Item Stage"]
    D --> E["Variation Orders & BOQ Quantity Revisions"]
    D --> F["Execution Breakdown Tree + Item/Stage Location Mapping"]
    D --> G["Progress Measurement (Site submit → independent QS accept)"]
    C --> H["Contract Commercial Profile + Tolerance / Advance / Retention Policies"]
    G --> I["IPC-000 Opening Baseline (Finance verify → Commercial lock)"]
    H --> I
    I --> J["IPC Calculation / IPC Contract Certificate (period)"]
    J --> K["Owner/Consultant signed PDF + reconciliation workbench (System / Owner / Approved)"]
    K --> L["Negative net? → Pending Reconciliation (QS + Commercial + Finance stamps)"]
    L --> M["Commercial Approved (snapshot frozen, BOQ rollups posted)"]
    M --> N["IPC Adjustment / governed supersession"]
    M --> O["Sales Invoice bridge (summary-only, 1:1 lock, DEC-03 tie-out)"]
    O --> P["Payment Entry → live AR outstanding"]
    P --> Q["IPC Register & Contract Financial Status report + bilingual print"]
```

---

## 3. Stage by stage

### 3.1 Company and organization setup
- Standard ERPNext `Company`, `Branch`, `Cost Center`, `Department`, `Project`.
- App-added organization controls:
  - `Branch.company` custom field (branch–company integrity is validated on every document save by the wildcard scope hook).
  - Six construction roles seeded idempotently on migrate: `Construction Owner`, `Project Manager`, `Site Engineer`, `QS Engineer`, `Contracts Manager`, `Cost Database Maintainer`.
  - Bilingual (EN/AR) enforcement and narrative sanitization on `Company`, `Project`, `Cost Center`, `Department`, `Warehouse`, `Employee`, `Item`, `Customer`, `Supplier` and other masters.
- **Project integrity:** a Project's Company cannot be changed after the first execution code is issued; execution-tree counters and nodes are protected on rename/trash.

### 3.2 Scope control
- `User Scope Context` (user + company required; cost center, project, department; `branch` retained as legacy → use Cost Center).
- `Construction Settings.enable_scope_context` plus per-dimension switches.
- Server-side enforcement on **every** document (`permission_query_conditions["*"]` + wildcard `validate`), including timesheet project aliases; fails closed if settings cannot be read.
- BOQ/IPC doctypes add a whole-certificate WBS visibility rule on top: partial-WBS users cannot see or print whole-IPC financial data.
- Redis-cached (5 min TTL) scope resolution, NestedSet expansion for cost-center descendants, admin bypass.

### 3.3 Contract BOQ
- `BOQ Header` with contract mode (`Private Fixed BOQ` / `Government Direct (Indicative BOQ)`), status lifecycle `Draft → Pricing → Frozen → Locked`, contract/estimated/budget/revised totals.
- `BOQ Structure` (NestedSet WBS tree, `wbs_code`, leaf-only items) and `BOQ Item` (quantity, unit, contract rate, factor, pricing status, executed/certified rollups).
- `BOQ Item Stage` splits an item into execution portions with planned/measured/certified quantities.
- `Variation Order` + `VO Line` (quantity change, omission, new item) with Engineer → Client approval and atomic application.
- `BOQ Quantity Valuation` engine (v2 rate bands, exact `Decimal`, 5 rate bases) and `BOQ Quantity Revision` (scope vs. pricing status, private PDF evidence with SHA-256).

### 3.4 WBS and execution locations
- `Execution Breakdown Node` tree per Project with stable `ebs_code` generation (`EBS-0001…`) under a locked counter.
- Strict Item-vs-Stage exclusivity: a BOQ Item with Stages cannot also hold a location; the first Stage inherits and clears the item default atomically.
- `Execution Mapping Audit` (immutable: user, timestamp, path snapshot, reason).
- `Execution Coverage` page with KPIs, filters, item summary and authorized CSV/Excel export.
- Protected tree permissions and DocShare rejection for protected records.

### 3.5 Field measurement (L2)
- `Progress Measurement` / `Progress Measurement Line`: regular period, dated adjustment/correction, incremental / cumulative / percent-of-planned entry.
- Independent QS acceptance with **non-bypass** rules: explicit `QS Engineer` role, project membership, reviewer ≠ submitter (Administrator included).
- Cutoff API `get_accepted_progress_as_of` with strict cutoff semantics, late-activity reporting and a completeness gate.
- Accepted measurements roll up to stage and item quantities atomically; negative corrections must reference an earlier accepted line.

### 3.6 Contract commercial setup
- `Contract Commercial Profile` (1:1 per BOQ Header): customer, company, currency, contract type, VAT regime, VAT withholding regime, deduction mode, rounding policy, approval state.
- `Contract Quantity Tolerance Policy` (AD-04: reference qty, increase/decrease %, VO attention threshold, beyond-tolerance treatment, provisional-rate authorization).
- `Advance Recovery Policy` and separate `Retention Policy` records for **Initial** and **Final** retention.
- Non-bypass activation: the drafter cannot activate their own profile.

### 3.7 Opening baseline `IPC-000` (DEC-11)
- Zero opening for new contracts; mid-contract cutover records prior signed cumulative quantities and balances.
- Two-step governance: Finance verification (Accountant/Accounts Manager) → Commercial lock (Contracts Manager/Construction Owner), each independent of the other and (for non-zero openings) of the preparer.
- `Opening Locked` is terminal for edits, invoicing-ineligible, and becomes the carry-forward basis of `IPC-001`.

### 3.8 IPC preparation and owner certification (L3)
- Unified `IPC Calculation` for `IPC-000` and regular periods; `IPC Contract Certificate` aggregates several member BOQ Headers of one contract period (FD-17).
- Prepare from a frozen progress handoff (`IPC Measurement Snapshot`): exact `Decimal` valuation, rate bands, tolerance evaluation, WIP, Engine B/C diagnostics.
- Owner/consultant signed PDF is validated as `%PDF-` private file + SHA-256 recorded; upload never auto-approves.
- Commercial Reconciliation Workbench overrides with mandatory reason codes.
- Three preserved values per line and per financial component (AD-06/AD-07): **system calculated**, **owner certified**, **approved**. Variance needs reason + evidence + independent approval.

### 3.9 Owner IPC financial treatment
- 17 standardized summary components: gross work original/variations, stockpiled materials, price differences, VAT added, VAT withheld, advance recovery, initial retention, final retention, insurance, 1% tax withholding, penalties/LDs, commercial adjustment, other deductions/additions, tax adjustment, approved net payable.
- Arithmetic is verified exactly (no binary floats): component directions, duplicate retention rows, VAT policy flags, advance-recovery ceiling, declared net = additions − deductions, cumulative previous/current balances.
- Closing balances for advance and both retentions are stamped into the approved snapshot; historical un-snapshotted certificates show *Unavailable (not snapshotted)* rather than mutable live values.
- Negative net: `Pending Reconciliation` with three distinct stamps (QS + Commercial + Finance); cannot invoice while `FD-06` stays locked at 0.
- FD-12: a certificate can be tax-invoice bearing even when cash due is 0.00; `Zero-Net Closed` only when both are zero.
- Multi-regime VAT support: historical 5%, Law 157/2025 transitional `36% × 14%`, general 14%, exempt/other; VAT withholding none / full employer / 20% government direct remittance.

### 3.10 Commercial approval and immutability
- Independent `Contracts Manager` / `Construction Owner` approval, distinct from preparer, submitter and consultant recorder.
- On approval: status → `Commercial Approved`, snapshot SHA-256 frozen, closing balances stamped, invoice status set, BOQ `quantity_certified` and header `total_certified_value` rolled up.
- Approved and opening-locked documents are then strictly read-only: only invoicing fields may change, and only through governed transitions.

### 3.11 Post-approval corrections
- `IPC Adjustment` with four types (item correction, financial deduction/retention, item reversal, full supersession) and three financial effects.
- Finance verification hash + independent Commercial approval; editing after verification invalidates the seal.
- Full supersession is atomic, allowed only when no active invoice exists, and preserves the superseded certificate with its hashes.

### 3.12 Invoicing and AR (L4)
- Summary-only bridge on `Sales Invoice` (`Sales Invoice IPC Summary`, `is_ipc_invoice`, `active_ipc_lock`) with a database unique lock on both sides.
- DEC-03 Option-1 tie-out: `disable_rounded_total = 1`; grand total = gross due incl. VAT; net = ex-VAT work; taxes = VAT added; grand total − settlement deductions = approved net payable. Submit is blocked until reconciled within tolerance.
- No construction detail on invoice lines (DEC-04); no automatic invoice creation (DEC-10).
- Cancel requires a mandatory reason, releases the lock, logs audit, and allows clean re-issue.
- Live AR (`outstanding_amount`, AR-currency conversion, partial/paid status) is reconciled back into the register.

### 3.13 Reporting and print
- `IPC Register and Contract Financial Status`: 44 columns, 10 filters, KPI cards, multi-currency guards, mismatch diagnostics, whole-IPC scope, pure Decimal.
- Bilingual EN/AR print packages for IPC Calculation and IPC Contract Certificate (cover sheet, KPI strip, financial bridge, amount in words, multi-party signatures, owner schedule A–R, measurement evidence index, optional audit appendix).
- Bilingual print formats also for Sales Invoice, Purchase Order, Material Request, Stock Entry and BOQ.

---

## 4. Documentation set

| Guide | Covers |
|---|---|
| `docs/USER_GUIDE.md` | Setup (Company → scope → project), BOQ, stages, cascade blocker, transactions, VOs, cost engine, cost database, VFC layout, admin, Arabic |
| `docs/PHASE2_IPC_USER_GUIDE.md` | Roles/SoD, contract setup, IPC-000, monthly cycle, workbench, print, invoicing, adjustments, register report |
| `docs/wbs_stages_user_guide.md` | Execution Breakdown tree, item/stage mapping, coverage and exports |
| `docs/ai/work-items/construction-erp/planning/PHASE1_USER_GUIDE.md` | Progress measurement ledger and stage-plan reconciliation |
| `docs/ai/work-items/construction-erp/planning/PHASE2_IPC_OPERATIONAL_RUNBOOK.md` | Operator runbook: rollout, IPC-000, L2→L3→L4 procedures, pilot tie-out worksheet |
| `docs/ai/work-items/construction-erp/planning/PHASE2_IPC_TAX_FINANCE_CLOSURE_PACK.md` | Tax/finance sign-off questions Q1–Q6, ETA matrix, CoA blueprint |

---

## 5. Evidence already on record

- Private CI Run 11: **17 Python modules + 35 JS cases green** (release-gate record; see `STATUS.md`, `VERIFICATION.md`).
- IPC Slice 2A acceptance: **409 offline tests + 90 subtests**, **62 live tests** on `v16.localhost`, **419 offline tests** in the later deployment verification (see `PHASE2_IPC_PLAN.md` §26.2).
- Synthetic 6-surface browser acceptance on `v16.localhost`: saved IPC workbench, both bilingual print formats, contract certificate workbench, Draft Sales Invoice summary/tie-out/picker, and the register report — 0 construction/IPC JS errors, deterministic cleanup.
- AI context check 12/12 and schema drift check pass on the current checkout (re-run 2026-12-07).

---

## 6. Remaining gates (not achievements yet)

1. **`FD-11` real-data pilot replay** with two genuine consecutive signed certificates from one contract.
2. **Closure Pack Q1–Q6** — **Owner-approved operationally (`0f52ade`)**; only final Regime B ETA XML tag choice (`V009` split vs. `V010`) remains deferred until ETA e-invoicing integration.
3. **Step 2 global localization baseline closure** — **CI source gates verified green (2026-12-07)** (`freshness-stale=0`, `manifest-stale=0`, `missing=0`; local `vendor-delta` reflects private CI vendor commit `af440917`).
4. Customer-release gap-fix ledger (G01–G09, G11, G13) and the production cutover/migration reviews recorded in the work-items register.
