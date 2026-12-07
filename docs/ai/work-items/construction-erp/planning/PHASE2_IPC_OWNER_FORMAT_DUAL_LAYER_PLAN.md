# Phase 2 IPC — Owner Format, Dual-Layer Quantity/Deduction Model & Calculation Engines

**Status:** Supplementary working blueprint / context-preservation document. Planning and solution design only — no production code, DocTypes, JSON schema files, migrations, fixtures, tests, branches, issues, pull requests, or site changes are created or authorized here.
**Prepared:** 3 December 2026
**Relationship to `PHASE2_IPC_PLAN.md`:** This document **does not modify** `PHASE2_IPC_PLAN.md`. It preserves the owner-Excel analysis, the corrected two-layer model, and the calculation engines so a future AI agent can continue without losing context. `PHASE2_IPC_PLAN.md` remains the controlling HoE blueprint until it is separately amended.
**Repository baseline referenced:** `develop` @ `ba73f9e1f986795f2914712e6da0ba05fa77b2ef`
**Authorized test site:** `v16.localhost` only (no site operation authorized by this document).

---

## 0. Epistemic Legend

- **`[FACT]`** — verified directly in repository source or in the analysed Excel files.
- **`[APPROVED BUSINESS DECISION]`** — formally approved rule (`DEC-01`–`DEC-11`, `AD-01`–`AD-07`) from `PHASE2_IPC_PLAN.md`.
- **`[ARCHITECTURAL RECOMMENDATION]`** — proposed engineering design resolving an identified gap.
- **`[ASSUMPTION]`** — provisional working assumption pending confirmation.
- **`[OPEN DECISION]`** — unresolved business/contractual/finance rule that must not be guessed.

---

## 1. Purpose and Scope

This document records:

1. The verified structure and arithmetic of the Egyptian owner IPC Excel reference files supplied by the owner (`format.xlsx`, `الختامي للفيلات-1-FULLY-CLEANED.xlsx`).
2. The corrected separation between the **QS/detailed execution layer** and the **owner IPC layer**, plus the **contract/financial layer**.
3. The full mapping of owner-format columns to proposed ERP fields.
4. Two calculation engines (weighted-average and node-cumulative) with worked examples.
5. Open decisions and next steps.

It is written to be self-contained: a fresh agent should be able to read this plus `PHASE2_IPC_PLAN.md` and continue.

---

## 2. Reference Files Analysed `[FACT]`

### 2.1 `format.xlsx` (attached template)

- Raw XLSX package contains **one worksheet only**: `xl/worksheets/sheet1.xml`; `workbook.xml` declares `<sheet name="Sheet1" .../>`. No hidden/chartsheet.
- Layout: header rows 1–2, section rows 3–4, data rows 5–8, columns A–R.
- Row 1 headers: `م`, `رقم البند بالمقايسة`, `بيان الاعمال`, `الوحدة`, `الكمية بالمقايسة للفيلا الواحدة`, `الكمية لعدد 72 فيلا`, `سعر الوحدة`, `قيمة الاعمال لعدد 72 فيلا`, `كمية الأعمال التى تمت حتى المستخلص السابق`, `كمية الأعمال التى تمت خلال الفترة`, `اجمالي كمية الأعمال التي تمت حتى تاريخ`, `إجمالي قيمة الأعمال التي تمت`, `التعليات`, `صافى المستحق صرفه`, `دفتر الحصر`.
- Row 2 sub-headers: `نسبة التعلية`, `قيمة التعلية`, `رقم الملاحظة`, `رقم الدفتر`, `رقم الصفحة`.
- Sample data (rows 5–8):

| A | B | C | D | E | F | G | H | I | J | K | L | M | N | P | Q | R |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 1-1 | حفر للأساسات وخلافه | م3 | 395 | 28440 | 40 | 1137600 | 27789 | 0 | 27789 | 1111560 | 0% | 0 | 1111560 | 9 | 1 |
| 2 | 2-1 | ردم برمال نظيفه | م3 | 730 | 52560 | 250 | 13140000 | 27262 | 2954 | 30216 | 7554000 | 0% | 0 | 7554000 | 9 | 1 |
| 3 | 1-2 | تربة احلال اسفل الاساسات | م3 | 195 | 14040 | 400 | 5616000 | 14040 | 0 | 14040 | 5616000 | 0% | 0 | 5616000 | 9 | 1 |
| 4 | 1-4 | خرسانة عادية للاساسات | م3 | 140 | 10080 | 1300 | 13104000 | 10080 | 0 | 10080 | 13104000 | 0% | 0 | 13104000 | 9 | 1 |

Note: `F = E × 72`, `H = G × F`, `K = I + J`, `P = L − N`. This template is a static example; the live workbook below carries the real formulas.

### 2.2 `الختامي للفيلات-1-FULLY-CLEANED.xlsx` (live final-payment set)

Sheets `[FACT]`:

| Layer | Sheets |
|---|---|
| Detailed per-villa execution matrices | `SA Civil`, `TB Civil`, `TA Civil`, `SA ELRe`, `TA ELRe`, `TB ERep`, `SA Mec`, `TA Mec`, `TB Mec` |
| Measurement books (دفاتر الحصر) | `دفتر  مدني` (2228 rows), `دفتر  ميكانيكا` (439), `دفتر  كهرباء` (385) |
| Owner IPC format per discipline | `المستخلص مدني` (1024 rows), `المستخلص كهرباء ` (377), `المستخلص ميكانيكا` (166) |
| Per-item deduction/average sheets | `TB DEDUCTION`, `sa ded`, `TA DED` (rows: `Attribute.1`, `AVERAGE`, `Retention`) |
| Per-villa note/ratio sheets | `SA_NOTES`, `TB_NOTES`, `TA_Notes`, `SaNotes`, `SA_R`, `TA_R`, `TB_R`, `المرايا` |

Group counts by sheet: `SA` = 72 villas, `TB` = 10 villas, `TA` = 9 villas. Each group has civil/electrical/mechanical structures. Project header states 91 villas while the BOQ group is 72 — a data-reconciliation point for the pilot, not a design blocker.

---

## 3. Verified Owner-Format Arithmetic `[FACT]`

Extracted from live cell formulas in `المستخلص مدني` / `المستخلص كهرباء ` and their linked detail matrices.

### 3.1 Owner IPC row formulas

For every owner-format data row:

```
F  = E × unit_count                (contract quantity for all units)
H  = G × F                         (contract value at unit rate)
J  = K − I                         (period quantity = current cumulative − prior cumulative)
K  = current cumulative certified quantity
L  = K × G                         (cumulative value)
M  = deduction ratio (نسبة التعلية)
N  = M × L                         (deduction value)
P  = L − N                         (net payable to date)
V  = K − F                         (over/under versus contract quantity)
```

Verification result: **`P == L − N` holds on all 464 numeric civil rows** with zero mismatches.

### 3.2 Detail-matrix formulas (source of `K` and `M`)

Civil matrix (`SA Civil` example, column DK):

| Row | Label | Formula |
|---|---|---|
| 7–150 | paired villa rows | odd = `تنفيذ` (execution ratio), even = `ملاحظات` (deduction/note ratio) |
| 151 | count of villas executed | `COUNTIFS(exec range, ">0")` |
| 152 | approved quantity per unit | manual/approved |
| 153 | average execution ratio | `AVERAGEIFS(exec where >0)` |
| 154 | total executed quantity | `152 × 151 × 153` |
| 155 | committee (BOQ) quantity per unit | manual |
| 156 | committee total quantity | `155 × 72` |
| 157 | **certified cumulative qty `K`** | `MIN(154, 156)` |
| 158 | **deduction ratio `M`** | `Σ(exec_i × note_i) × 152 ÷ 154` (quantity-weighted average note) |

Worked verification (HDF floors, column DK): 71 villas executed, 69 carry notes (mostly `0.7`), `Σ(exec × note) = 49.0`, so `M = 49 / 71 = 0.690140845`, exactly matching the owner sheet’s `M`.

Electrical sheets use a **proxy** instead: `نسبة التعلية = 100% − متوسط نسبة التنفيذ` (row 87 = `1 − row 83`). Civil uses the explicit note-ratio weighting. Both encode “deduct when work is not as expected”; the authoritative general source is the **note ratio**, which falls to `0` when the work is completed correctly.

### 3.3 Summary page `[FACT]`

```
إجمالي قيمة الأعمال المدنية = SUM(civil owner rows P)
إجمالي قيمة الأعمال الكهربائية = electrical sheet P total
إجمالي قيمة الأعمال الميكانيكية = mechanical sheet P total
صافى قيمة المستخلص = SUM(civil, electrical, mechanical)      # cumulative net certified
P1013 = M1012 − 405,322,703.47                                 # current-period net movement
```

So the certificate carries both **cumulative net value** and **current-period net value**.

### 3.4 Important owner behaviours observed `[FACT]`

- **Quantity cap:** `K = MIN(executed total, committee/BOQ total)`. The owner caps certified quantity at the contract quantity and exposes the over/under in `V`.
- **Negative item rates exist** (`علاوة بالخصم`), e.g. an electrical Wi‑Fi outlet row with rate `-663`. Rare and concentrated in final-payment corrections.
- **Per-item deduction ratios vary widely** (0%, 5%, 10%, 23.8%, 69%), and within one item they can differ by villa/location.
- **One certificate number per period** covers all disciplines/groups (`مستخلص جاري رقم 14`), with a combined summary.

---

## 4. Corrected Layer Model

Three strictly separated layers `[ARCHITECTURAL RECOMMENDATION]`, confirmed by the owner:

```
L2  SITE / QS EXECUTION DETAIL          (no Commercial linkage at all)
    BOQ Item Stage (+ Location) : percent_complete, percent_retention
    Approved QS quantities per WBS execution node / location
      → item progress_retention_pct = Σ(qty × percent_retention) / Σ(qty)
      → item deduction_value        = progress_retention_pct × cumulative_value
      → item net_value              = cumulative_value − deduction_value

L3  OWNER IPC FORMAT                    (per BOQ item only; Commercial/approved/audited)
    cumulative qty/value, period qty, M = progress_retention_pct,
    N = deduction_value, P = L − N
    TOTAL NET VALUE PER PROJECT = Σ P   (across SA + TA + TB headers/groups)

L4  CONTRACT / FINANCE
    Contractual deductions (advance recovery 15%, initial retention 5%,
    final retention 5%, …) applied to the PROJECT total net value
    → financial amount for Sales Invoice, surfaced as the child summary table
```

**Hard rule:** the Layer‑2 `تعلة`/deduction is quantity/progress-based and goes to zero when work is completed correctly. Layer‑4 contractual deductions are fixed contract percentages that persist until their contractual release event. Never merge them into one bucket (`DEC-08`, `AD-07`).

### 4.1 Aggregation across villa-model groups `[OPEN DECISION]`

Actual practice per owner: `SA` and `TA` are separate `BOQ Header`s, each aggregating its own items to a header total, but **they belong to one contract**. Contractual deductions apply to the **combined** `SA + TA` period net value, and the owner certificate/invoice covers both.

Consequence: `IPC Calculation` stays per `BOQ Header` (audit unit, profile, tolerance, numbering), and a new governed **Owner Certificate / IPC Aggregation** record at contract/project level links the period’s `IPC Calculation`(s), produces the single owner format, and drives the single `Sales Invoice`.

This **amends the scope of `DEC-01` and `AD-03`** and must be approved, not silently assumed. Proposed replacement wording:

> `DEC-01` (amended): One ERPNext `Sales Invoice` equals one **owner certificate for a period**. An owner certificate aggregates the approved per-`BOQ Header` `IPC Calculation`(s) belonging to the same contract and period. Each `IPC Calculation` still links to at most one active non-cancelled `Sales Invoice` through the certificate.

`AD-03` gains a two-level profile: per-`BOQ Header` commercial profile (item/tolerance rules) + **contract-level financial profile** (customer/company/currency, contractual deduction policies).

---

## 5. Terminology `[FACT]` + `[ARCHITECTURAL RECOMMENDATION]`

| Axis | Canonical entity | Notes |
|---|---|---|
| Contract BOQ breakdown | **`BOQ Structure`** (NestedSet, per `BOQ Header`) | discipline breakdown: مدني / كهرباء / ميكانيكا |
| WBS / execution breakdown | **`Execution Breakdown Node`** | execution tree (`ebs_code`, `parent_node`); currently where villa/location nodes live |
| Unit / location | **new `Location`** | 72 villas/units, first-class list |
| Villa-model group | **`BOQ Header`** | `SA` / `TA` / `TB` |

**Warning:** existing repo docs (`AGENTS.md` §3C, some Phase 1 plans) call `BOQ Structure` the “WBS tree”, and `boq_structure.json` has a `wbs_code` field. This conflicts with domain usage above.

Recommendation: **do not rename code** (`wbs_code`, `ebs_code`, hooks, imports). Add a canonical glossary to `AGENTS.md` and this blueprint; change only human-readable labels where cheap; add a documentation-consistency check later. `[OPEN DECISION]`

---

## 6. Proposed Data Model Changes

### 6.1 New `Location` `[ARCHITECTURAL RECOMMENDATION]`

- Fields: `project`, `boq_header` (**one Location list per `BOQ Header`**), `location_code`, `title`, `unit_model`, optional `parent_location` (compound → villa grouping), `is_active`.
- Add `location` Link to **`BOQ Item Stage`** and **`Progress Measurement Line`**.
- Do **not** model villas as `BOQ Structure` nodes and do **not** reuse `Execution Breakdown Node` as locations.
- Development-only data: no migration runbook required.

### 6.2 Retention placement `[ARCHITECTURAL RECOMMENDATION]`

- Authoring: **`Progress Measurement Line.percent_retention`** (`Percent`, optional, QS-entered).
- The line already resolves via `execution_node` to either a `BOQ Item Stage` or directly to a `BOQ Item`, so the mechanism works uniformly for staged and un-staged items.
- Extend the existing governed rollup (`recompute_cached_progress_quantities`) to derive read-only `percent_retention` on `BOQ Item Stage` and `BOQ Item`, under the same `_progress_rollup_context` and row locks; add to scalar-lock lists.
- Weighting: latest accepted line per node/location; `Σ(accepted_qty × percent_retention) / Σ(accepted_qty)`.
- Cutoff: `IPC Measurement Snapshot` captures effective `percent_retention` per node/location with PM/line IDs.

### 6.3 Contract master data `[ARCHITECTURAL RECOMMENDATION]`

- On `BOQ Header` / contract profile: `priced_per_unit` (Check), `unit_count` (Int).
- No separate `pricing_model` enum (simplifies; `priced_per_unit` answers the only real question).

### 6.4 `IPC Calculation Item` fields

Owner-format required columns (must exist in the IPC format for a complete line calculation):

| Field | Meaning | Status |
|---|---|---|
| `boq_item`, `boq_structure`, `uom` | identity | exists |
| `unit_quantity` | per-single-unit quantity (owner col E) | new |
| `unit_count` | number of units on this line (owner F derivation) | new |
| `contractual_total_qty` | F = unit qty × unit count, or stated BOQ total | new |
| `applicable_rate` | G, effective band rate snapshot | new |
| `contractual_total_value` | H = F × G | new |
| `original_qty` / `drawing_revised_qty` | tender/revised scope | exists |
| `prior_certified_cum_qty` | I | exists |
| `period_certified_qty` | J = K − I | exists |
| `current_certified_cum_qty` | K | exists |
| `percent_complete` | item progress = Σ executed ÷ Σ contract qty | new |
| `prior_approved_cum_value` | prior cumulative approved value | exists |
| `system_calculated_value` | ERP proposed cumulative value | exists |
| `owner_certified_value` | owner-certified cumulative value | exists |
| `approved_value` | L, final approved cumulative value | exists |
| `progress_retention_pct` | M | new |
| `deduction_value` | N | new |
| `net_value_after_deduction` | P = L − N | new |
| `measurement_book_no` / `measurement_page` | Q / R — manual entry, kept | new (manual) |
| `override_reason_code` / `override_reason` / `supporting_evidence` | O and audit | exists |

Report-only fields (not owner-format columns): `over_under_qty` (K − F), `period_approved_value`, `average_vs_bottomup_variance`, `node_net_value`.

### 6.5 `IPC Measurement Snapshot`

Rows keyed by **last WBS execution node** × `Location`:
- `node_type` = `Stage` | `BOQ Item` (staged item → stage rows; un-staged → item rows)
- `execution_node`, `boq_item_stage` (blank for un-staged), `boq_item`, `location`
- `percent_complete`, `percent_retention`, accepted qty
- `progress_measurement_ids`, `measurement_line_ids`, `measurement_dates`, `qs_acceptance_dates`
- `revision_ids`, `rate_band_version`, `cutoff_date`, hashes

---

## 7. Calculation Engines

Both engines operate on **WBS execution node** × `Location` data and both use `percent_complete` and `percent_retention`.

Inputs per node:

| Term | Definition |
|---|---|
| `contract_qty` | node planned/contract quantity |
| `executed_qty` | accepted measured quantity |
| `percent_complete` | `executed_qty ÷ contract_qty` |
| `percent_retention` | QS deduction ratio at the node |
| `applicable_rate` | band/contract rate snapshot |

### 7.1 Method A — weighted average (reproduces the owner sheet)

```
current_certified_cum_qty = Σ executed_qty
cumulative_value          = Σ (executed_qty × applicable_rate)
progress_retention_pct    = Σ(executed_qty × percent_retention) ÷ Σ executed_qty
deduction_value           = cumulative_value × progress_retention_pct
net_value_after_deduction = cumulative_value − deduction_value
```

This is exactly the owner arithmetic of §3.1/§3.2, including the quantity-weighted average note.

### 7.2 Method B — node-cumulative (deduction on executed value)

```
node_gross_value = contract_qty × applicable_rate × percent_complete
node_deduction   = executed_qty  × applicable_rate × percent_retention
node_net_value   = node_gross_value − node_deduction
item_net_value_B = Σ node_net_value
```

Deductions are computed on **executed** value (not planned). With uniform rates this reproduces the owner `L − N` exactly at item level. A planned-value variant (`node_cum_qty × rate × percent_retention`) was tested and rejected: it over-deducts at partial completion (see Case 3).

### 7.3 Variance report

```
average_vs_bottomup_variance = net_value_after_deduction (A) − item_net_value_B
```

Reference/reporting only — never overrides `approved_value`. Node-level `node_net_value` is retained for later grouping by subcontractor assignment (item or stage).

### 7.4 Worked examples

**Case 1 — per-unit contract, staged item, all complete, no deductions.**
72 villas × 140 m³ × 1,300 = 10,080 m³ / 13,104,000. Prior IPC 8,000 m³ / 10,400,000.
- A: `percent_complete = 100%`, `progress_retention_pct = 0`, `cumulative_value = 13,104,000`, `net = 13,104,000`
- B: `72 × (140×1300×1 − 140×1300×0) = 13,104,000`; variance `0`
- Owner: K=10,080, L=13,104,000, M=0, N=0, P=13,104,000; period value 2,704,000 ✅

**Case 2 — 36 villas retain 10%, 36 retain 0%, all complete.**
- A: `progress_retention_pct = (36×140×0.10)/(72×140) = 5%`; `deduction = 655,200`; `net_A = 12,448,800`
- B: `36×182,000 + 36×(182,000−18,200) = 12,448,800`; variance `0` ✅

**Case 3 — partial completion (executes the planned-vs-executed trap).**
36 villas: contract 140, exec 100 (`pc=71.43%`), M=0. 36 villas: contract 140, exec 100, M=10%.
- A: `percent_complete = 200/280 = 71.43%`; `cumulative_value = 9,360,000`; `progress_retention_pct = 5%`; `deduction = 468,000`; `net_A = 8,892,000`
- B (executed deduction): `36×130,000 + 36×(130,000−13,000) = 8,892,000`; variance `0` ✅
- B1 (planned deduction, rejected): `36×130,000 + 36×(130,000−18,200) = 8,704,800`; variance `187,200`

**Case 4 — rate mix with differing retentions (why variance is reported).**
36 villas: contract 140, exec 100, rate 1,300, M=0. 36 villas: contract 140, exec 100, rate 1,200, M=10%.
- A: `cumulative_value = 36×100×1300 + 36×100×1200 = 9,000,000`; `progress_retention_pct = 5%`; `deduction = 450,000`; `net_A = 8,550,000`
- B: `36×(130,000 − 0) + 36×(120,000 − 12,000) = 8,568,000`; variance `−18,000`
- Cause: averaging blends rates; bottom-up keeps node rates. This is the intended reporting signal.

**Case 5 — aggregated BOQ total (no per-unit multiplier).**
Contract states 28,440 m³ at 40 = 1,137,600 directly; `unit_count = 1`, `unit_quantity` blank, `priced_per_unit = 0`, `contract_qty = 28,440`. Same formulas with one node per location.

**Case 6 — un-staged item.**
No `BOQ Item Stage`; each location resolves directly to `BOQ Item` (`node_type = BOQ Item`). Same math.

### 7.5 Choice of average `[OPEN DECISION]`

- Owner-faithful weighting = executed quantity (Method A above), matching signed certificates.
- Value-weighted average (`Σ(value × M)/Σ value`) is financially more accurate when rates differ; recommend exposing it as a **secondary reference metric** in the report, not as the owner-facing figure.
- Simple (unweighted) average is biased by small locations; do not use.

---

## 8. Owner-Format Rendering

- Slice `2B`/`2D`: generate the owner Excel with **two sheets**:
  1. `تفصيل الكميات` — frozen `IPC Measurement Snapshot` grouped by WBS execution node / stage and location, with `percent_complete`, `percent_retention`, accepted qty, PM refs, manual book/page.
  2. `المستخلص` — columns A–R exactly as §2.1, sourced from `IPC Calculation Item`, with `percent_complete` visible and a toggleable audit appendix (system/owner/approved, bands, hashes).
- PDF/print package mirrors the same columns (`مستخلص جاري`).
- Do **not** auto-parse the signed owner file into ERP values (`AD-02`): Commercial manually enters `owner_certified_*`; the file stays hashed, private, permission-locked evidence. A separate read-only verification utility may compare owner values against ERP calculations.

---

## 9. Security / Permissions Notes

- Retention is Layer‑2 QS data: **no Commercial linkage**; Commercial never authors `percent_retention`.
- Layer‑3 IPC approval, overrides, and Commercial sign-off remain governed by the SoD matrix in `PHASE2_IPC_PLAN.md` §4.
- Private signed PDF gate, SHA‑256, caller-session handoff, fail-closed whole-IPC visibility, and file-permission hooks unchanged.

---

## 10. Verification Performed and Required

### 10.1 Already verified `[FACT]`

- `P == L − N` on all 464 numeric civil rows.
- Only 4 civil rows had non-zero deduction ratios in the analysed certificate (values 0.690, 0.5, 0.09, 0.7).
- `K = MIN(executed total, committee total)`; `J = K − I`; `L = K × G`; `N = M × L`.
- `M` civil = quantity-weighted note average (HDF floors `49/71 = 0.69014`); electrical `M = 100% − average execution`.
- Summary: `صافى قيمة المستخلص = SUM(civil, electrical, mechanical)`; period movement derives from cumulative minus prior.

### 10.2 Required future verification `[ARCHITECTURAL RECOMMENDATION]`

1. Replay the signed certificate from ERP data; compare every row `K/L/M/N/P` and summary totals within `FD-07` tolerance.
2. Cross-sheet tie-out: detail node quantities sum to owner `K` per item; percentages match; PM/book references resolve.
3. Chain integrity: `IPC-001.K == IPC-002.I` exactly; no sequence gaps/reuse.
4. Evidence binding: exported Excel + signed PDF SHA‑256 recorded on the IPC; re-hash on print/export; fail closed on mismatch.
5. Dual-engine reconciliation: Method A vs Method B variance within declared rounding tolerance; investigate outliers.

---

## 11. Open Decisions Register (supplementary)

| ID | Topic | Why open |
|---|---|---|
| **FD-14** | Owner net-payable basis: confirm invoice ties to `Σ P` after Layer‑2 deductions, and whether owner `P` may override ERP item values (`AD-06`) | Finance/Commercial ruling needed |
| **FD-15** | Negative item rates (`علاوة بالخصم`) treatment | Rare; candidate for Release 2 unless pilot exhibits require it |
| **FD-16** | Canonical terminology (`BOQ Structure` vs `Execution Breakdown Node`/WBS) and whether to rename code labels only | Avoid future agent confusion |
| **FD-17** | Contract-level Owner Certificate aggregation and the `DEC-01`/`AD-03` amendment | Amends approved decisions; needs management sign-off |
| **FD-18** | Retention authoring on `Progress Measurement Line` vs master stage field | Affects SoD and rollup design |
| **FD-19** | Quantity cap `MIN(executed, contract qty)` vs `AD-04` tolerance policy | Owner behaviour caps at committee qty; `AD-04` replaces hardcoded pricing cap |
| **FD-20** | Average method weighting (quantity vs value) and whether owner accepts value-weighted | Reproduces signed certificates vs financial accuracy |
| **FD-21** | Location granularity: flat list per `BOQ Header` vs hierarchical compound→villa | Affects data entry volume and reporting |

---

## 12. Next Steps for the Next Agent

1. Get owner answers to FD-14…FD-21 (especially FD-17 amendment and FD-18 authoring).
2. Update `PHASE2_IPC_PLAN.md` separately (do not edit it from this document alone) with: glossary, Location, retention rollup, IPC item fields, owner-format renderer, dual engines, aggregation section, traceability rows.
3. Then proceed to Slice `2A` only after the HoE sign-off gate defined in `PHASE2_IPC_PLAN.md` §26.2.
4. Keep the owner Excel files as the acceptance reference for the two-certificate pilot replay (`Slice 2D`).

---

*Prepared as supplementary context. No repository file other than this new document was modified.*
