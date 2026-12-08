# FD-11 End-to-End Synthetic Rehearsal Pack — Brief for the Online Research Agent

**Date:** 2026-12-08 (revised — three-layer model corrected)
**Prepared for:** Online research agent (Perplexity) supporting the Construction ERP FD-11 rehearsal
**Prepared by:** Local engineering agent, Construction ERP repository
**Status:** Research and data-generation brief. Synthetic data only.

---

## 0. Your role and the boundary of this task

You are an online research and data-generation agent. Your job is to research public Egyptian construction IPC practice and then produce a complete, internally consistent **synthetic** dataset for an FD-11 end-to-end rehearsal covering:

```text
IPC-000 (mid-contract opening baseline)
  → IPC-001 (first regular certificate)
  → IPC-002 (second consecutive certificate)
```

The dataset must be built as **three structural layers** that roll up into each other:

```text
LAYER 1 — Site execution detail
          Quantities executed on site, recorded across MANY locations
          (per villa / floor / stage / execution node), each with its own
          measurement line, measurement book/page, retention note, and
          QS acceptance evidence.
              ↓ roll up
LAYER 2 — BOQ Item rollup
          One row per eligible BOQ Item. Layer-1 quantities are summed into
          accepted measured cumulative quantity. Rates, rate bands, committee
          caps, tolerance, and the L / M / N / P valuation columns are applied.
              ↓ roll up
LAYER 3 — IPC summary with contractual deductions
          The 17 typed financial components (gross work, stockpiles, price
          differences, VAT, VAT withheld, advance recovery, initial retention,
          final retention, insurance, tax withholding, penalties, commercial
          adjustment, other, tax reference) reconciling to approved net payable.
```

Each of Layer 2 and Layer 3 additionally carries a **reconciliation triple** (`system` / `owner` / `approved`) plus variance, reason code, and evidence. That triple is a reconciliation dimension *inside* a layer. It is **not** the three-layer structure.

**Important boundary:** this is a rehearsal, not live FD-11 closure. FD-11 live closure still requires a real Employer/Owner Customer, a real pilot Project, a real locked BOQ, four real segregated users, real Egyptian tax/account setup, and an actual replay on the pilot site. Do not describe synthetic data as closing FD-11. You may describe it as a complete FD-11 rehearsal pack that lets the Owner decide whether to accept it as an interim internal gate.

---

## 1. Hard constraints

1. **Synthetic only.** Use fictional companies, employers, projects, users, and references. Do not use any real customer, contract, certificate, person, or database record.
2. **No confidential material.** Do not request or reproduce signed Owner/Consultant PDFs, unredacted contract pages, live database dumps, credentials, or private repository content.
3. **Label everything.** Every file and every record must carry `SYNTHETIC-REHEARSAL` and the scenario ID `FD11-REH-2026-12-08`.
4. **Exact arithmetic.** Use decimal strings with 2 decimal places for EGP and 3 decimal places for quantities. Never use binary floating point for money. All totals must be recomputable from detail rows.
5. **Cite public sources.** For every Egyptian tax, retention, advance, or IPC-format assumption, give a public source URL, the date accessed, and a confidence label. Mark unsourced rules `[ASSUMPTION]`.
6. **No legal or tax advice.** Present the VAT/withholding treatment as a working assumption for rehearsal, not a ruling.
7. **No invented human approval.** Use role-based synthetic actors with example.test addresses. Never attribute actions to real people or real authorities.

---

## 2. Verified product context (use this; do not invent extra behavior)

These facts were verified in the current Construction ERP source and planning documents:

**Layer 1 structures**
- `Progress Measurement` (header): `boq_header`, `execution_node_filter`, `measurement_date`, `period_cutoff_date`, `status`, `qs_accepted_by`, `qs_accepted_on`.
- `Progress Measurement Line`: `boq_item`, `boq_structure`, `boq_item_stage`, `execution_node`, `location_ref`, `previous_accepted_qty`, `period_qty_delta`, `resulting_cumulative_qty`, `stage_planned_qty_snapshot`, `percent_retention`, `retention_note_ref`.
- `IPC Measurement Snapshot` (frozen evidence per node/location): `boq_item`, `node_type`, `boq_item_stage`, `execution_breakdown_node_id`, `location_ref`, `wbs_path_snapshot`, `stage_plan_status_snapshot`, `planned_qty`, `cum_accepted_qty`, `opening_balance_qty`, `late_accepted_qty`, `percent_complete`, `percent_retention`, `retention_is_explicit`, `effective_retention_line_id`, `reference_rate`, `reference_rate_is_explicit`, `node_net_value_b`, `progress_measurement_ids`, `measurement_line_ids`, `measurement_dates`, `qs_acceptance_dates`, `cutoff_date`, `rate_band_version`, `revision_ids`, `source_response_hash`, `evidence_manifest_hash`.

**Layer 2 structure** — `IPC Calculation Item`, one row per eligible `BOQ Item`:
- Identity/scope: `boq_item`, `boq_structure`, `uom`, `factor`, `original_qty`, `drawing_revised_qty`, `unit_quantity`, `unit_count`, `contractual_total_qty`, `committee_cap_qty`, `committee_cap_applied`.
- Quantities: `accepted_measured_cum_qty`, `submitted_cum_qty`, `prior_certified_cum_qty`, `period_certified_qty`, `current_certified_cum_qty`, `uncertified_wip_qty`, `over_under_qty`, `percent_complete`.
- Tolerance: `tolerance_reference_qty`, `tolerance_floor_qty`, `tolerance_ceiling_qty`, `within_tolerance_certifiable_qty`, `beyond_tolerance_exposure_qty`, `vo_attention_required`, `vo_attention_status`, `value_at_contract_rate`, `value_requiring_commercial_decision`.
- Valuation: `applicable_rate`, `rate_basis_snapshot`, `rate_bands_snapshot`, `prior_approved_cum_value`, `gross_certified_value` (L), `progress_retention_pct` (M), `deduction_value` (N), `net_value_after_deduction` (P).
- Reconciliation triple: `system_calculated_value`, `submitted_value`, `owner_certified_value`, `approved_value`, `period_approved_value`, `variance_qty`, `variance_value`.
- Audit: `override_reason_code`, `override_reason`, `supporting_evidence`, `override_approver`, `override_approval_time`, `negative_classification`, `measurement_book_no`, `measurement_page`, `owner_note_no`, `pre_opening_history_unavailable`.

**Layer 3 structure** — `IPC Financial Summary` per component:
`component_type`, `direction`, `system_calculated_amount`, `owner_certified_amount`, `approved_amount`, `variance_amount`, `variance_reason_code`, `variance_reason`, `approval_status`, `cumulative_previous_amount`, `cumulative_current_amount`.

**Header / certificate state**
- `IPC Calculation` header carries `cumulative_gross_before_deductions`, `cumulative_progress_deductions`, `cumulative_net_certified_work`, `prior_cumulative_net_certified_work`, `period_net_certified_work`, `system_calculated_net_payable`, `submitted_net_payable`, `owner_certified_net_payable`, `approved_net_payable`, `cumulative_prior_net_payable`, `cumulative_current_net_payable`, and closing advance/initial-retention/final-retention snapshots.
- Statuses: `Draft`, `Submitted for Certification`, `Returned`, `Consultant Signed — Pending Commercial Approval`, `Pending Reconciliation`, `Commercial Approved`, `Opening Locked`, `Rejected`, `Superseded`.
- `IPC-000` is an opening baseline: locked, never invoiceable, carrying prior cumulative item quantities/values plus opening financial balances.
- `IPC-001` and `IPC-002` are regular IPCs: Commercial approval is required before a linked summary `Sales Invoice`; payment must follow final approval.
- One Sales Invoice equals one approved Owner certificate for a period. The Sales Invoice carries summary rows only: no BOQ, WBS, measurement, certification, or deduction detail.
- External signed certificates are optional evidence in the revised FD-11 model. They are not an approval trigger.

**Known implementation gap (do not work around it; produce data that exposes it)**
- At Layer 2 there is currently only one effective certified quantity, `current_certified_cum_qty`. Separate `system_calculated_qty`, `owner_certified_qty`, and `approved_qty` quantity fields are a **target model, not implemented**. Your dataset must include them anyway so the rehearsal is ready for that implementation.

---

## 3. Research tasks (search online first)

Produce a short research note (`01_research_note.md`) covering each topic below. For each: source URL, date accessed, what it supports, and confidence (High / Medium / Low). If sources conflict, show both and state the default you chose.

| # | Research topic | What to look for |
|---|---|---|
| R1 | Egyptian interim payment certificate (`مستخلص جاري`) structure | Typical cover fields, item schedule columns (prior, period, current cumulative, gross, progress deduction, deduction value, net), summary components, and bilingual labels. |
| R2 | Site measurement books (`دفتر حصر`) | How quantities are recorded per location/element, book and page referencing, and how the consultant verifies them. |
| R3 | Progress deduction (`تعلية`) | How the incomplete-stage deduction ratio is expressed per item and how it is weighted across locations. |
| R4 | VAT Law 157/2025 | General-rate 14% treatment and the 36% × 14% = 5.04% treatment for existing contracts. |
| R5 | VAT withholding on government payments | 20% direct-remittance treatment versus full employer withholding. |
| R6 | Withholding tax | The 1% deduction commonly applied on Egyptian contracting payments. |
| R7 | Retention | Typical 5% initial and 5% final retention practice and release events. |
| R8 | Advance payment recovery | Typical advance percentages and recovery mechanics. |
| R9 | Insurance / social insurance | Typical deduction treatment on Egyptian construction certificates. |
| R10 | Stockpiled materials (`تشوينات`) and price differences (`فروق أسعار`) | How these are presented separately from certified work. |
| R11 | ETA e-invoicing context | Only enough context to explain why the invoice summary and tax reference matter. Do not produce ETA XML. |
| R12 | Public villa BOQ examples | Typical civil, electrical, and plumbing items, units, and plausible unit rates for a villa project. |

Keep the research note under 1,800 words. Separate `[FACT]` (sourced), `[ASSUMPTION]` (not sourced), and `[DECISION]` (a rule this rehearsal chooses).

---

## 4. Scenario definition

| Field | Value |
|---|---|
| Company | `Nile Build Contracting` (fictional) |
| Employer / Owner Customer | `Delta Coastal Development Authority` (fictional government-direct employer) |
| Project | `Delta Coastal Villas — Phase 2` |
| Contract reference | `DCDA-2026-014` |
| Currency | `EGP` |
| Contract type | `Government Direct (Indicative BOQ)` |
| Pricing | Re-measured unit price |
| VAT regime (primary) | Regime C: 14% |
| VAT regime (sensitivity) | Regime B: 36% × 14% = 5.04% |
| VAT withholding | 20% of VAT (Government Direct Remittance) |
| Withholding tax | 1% |
| Advance | 10% of contract value; recovery 15% of gross certified work per period |
| Initial retention | 5% |
| Final retention | 5% |
| Insurance | 1% |
| Rounding | 2 dp, `ROUND_HALF_UP` |
| Negative IPC invoicing | Disabled |
| IPC sequence | `IPC-000`, `IPC-001`, `IPC-002` |

### 4.1 Locations (Layer 1 dimension)

Four villas, three floors each, plus an external-works zone:

| Location ref | Description |
|---|---|
| `V-A` | Villa A |
| `V-B` | Villa B |
| `V-C` | Villa C |
| `V-D` | Villa D |
| `EXT` | External works zone |

Stage dimensions per villa: `F1` (ground floor), `F2` (first floor), `F3` (roof). Layer-1 rows are keyed by `(boq_item_code, location_ref, stage_code)`.

### 4.2 Synthetic BOQ (10 items)

| Code | Description (EN / AR) | UOM | Contract Qty | Unit Rate (EGP) | Special scenario |
|---|---|---|---:|---:|---|
| `CIV-EXC-001` | Excavation / أعمال حفر | m³ | 12,000 | 45.00 | Normal; spread across all 4 villas |
| `CIV-PCC-001` | Plain concrete / خرسانة عادية | m³ | 800 | 950.00 | Owner decreases qty in IPC-001 |
| `CIV-RCC-001` | Reinforced concrete / خرسانة مسلحة | m³ | 2,400 | 1,850.00 | Rate band: above 2,400 m³ at 1,800.00 |
| `CIV-REB-001` | Reinforcement steel / حديد تسليح | ton | 180 | 38,000.00 | Committee cap in IPC-001 |
| `CIV-BLK-001` | Block masonry / مباني بلوك | m² | 6,000 | 320.00 | Owner increases qty in IPC-001 |
| `CIV-PLS-001` | Plaster / محارة | m² | 9,000 | 140.00 | Zero movement in IPC-002 |
| `CIV-TIL-001` | Ceramic tiles / بلاط سيراميك | m² | 4,500 | 280.00 | Carried-forward omitted in IPC-002 |
| `ELE-CND-001` | Electrical conduits / مواسير كهرباء | m | 7,500 | 65.00 | Negative −1 correction in IPC-002 |
| `PLB-PIP-001` | Water supply pipes / مواسير مياه | m | 3,200 | 110.00 | Value-only Owner edit |
| `VAR-EXT-001` | Variation: external works / أعمال خارجية إضافية | m² | 1,200 | 450.00 | Variation item with approved VO |

Compute and state the contract total from `sum(contract qty × rate)`. Do not hand-copy a total.

### 4.3 Policy records

Provide one row per policy with parameters: `Contract Quantity Tolerance Policy` (increase/decrease tolerance, attention threshold, rate treatment), `Advance Recovery Policy` (original advance, opening recovered, recovery %, calculation base, ceiling), `Retention Policy` × 2 (initial 5%, final 5%, base, cap, release trigger).

---

## 5. Layer 1 — Site execution detail (many locations)

This is the detailed measurement layer. It must show many locations per BOQ Item, not a single item-level number.

### 5.1 Required schema

```text
ipc_sequence, progress_measurement_id, measurement_date, period_cutoff_date,
boq_item_code, location_ref, stage_code, execution_node_id, wbs_path,
stage_plan_status, stage_planned_qty,
previous_accepted_qty, period_qty_delta, resulting_cumulative_qty,
percent_retention, retention_is_explicit, retention_note_ref,
measurement_book_no, measurement_page,
site_engineer_user, qs_accepted_by, qs_accepted_on,
pm_status, source_response_hash, evidence_manifest_hash
```

### 5.2 Required rules

1. `resulting_cumulative_qty = previous_accepted_qty + period_qty_delta` for every line.
2. Quantities for one BOQ Item must be distributed across **at least 3 locations** wherever the item is location-based.
3. Every accepted line must carry a QS acceptance user and timestamp, a measurement book number, and a measurement page.
4. `percent_retention` (`تعلية`) is a per-line ratio, not a single item-wide ratio. State whether it is explicit or derived.
5. A `-1` correction is a **new dated measurement line** with a negative `period_qty_delta` and a reference to the superseded line. Never edit the original line.
6. `IPC-000` has no Layer-1 measurement lines. It is a locked opening baseline only.

### 5.3 Frozen snapshot rows

For each IPC, also emit the frozen `IPC Measurement Snapshot` view keyed by `(boq_item_code, location_ref, stage_code)`:

```text
planned_qty, cum_accepted_qty, opening_balance_qty, late_accepted_qty,
percent_complete, percent_retention, retention_is_explicit,
reference_rate, reference_rate_is_explicit, node_net_value_b,
progress_measurement_ids, measurement_line_ids, measurement_dates,
qs_acceptance_dates, cutoff_date, rate_band_version, revision_ids,
source_response_hash, evidence_manifest_hash
```

`node_net_value_b` is the bottom-up reference net value for that node/location. It is audit evidence, not the payment basis.

---

## 6. Layer 2 — BOQ Item rollup

One row per eligible `BOQ Item` per IPC.

### 6.1 Required schema

```text
ipc_sequence, boq_item_code, uom, factor,
original_qty, drawing_revised_qty, contractual_total_qty,
committee_cap_qty, committee_cap_applied,
layer1_location_count,
accepted_measured_cum_qty, submitted_cum_qty,
prior_certified_cum_qty, period_certified_qty, current_certified_cum_qty,
uncertified_wip_qty, over_under_qty, percent_complete,
tolerance_reference_qty, tolerance_floor_qty, tolerance_ceiling_qty,
within_tolerance_certifiable_qty, beyond_tolerance_exposure_qty,
vo_attention_required, vo_attention_status,
applicable_rate, rate_basis_snapshot, rate_bands_snapshot,
prior_approved_cum_value,
gross_certified_value_L, progress_retention_pct_M, deduction_value_N,
net_value_after_deduction_P,
system_calculated_qty, owner_certified_qty, approved_qty,
system_calculated_value, submitted_value,
owner_certified_value, approved_value, period_approved_value,
owner_variance_qty, owner_variance_value,
approved_variance_qty, approved_variance_value,
override_reason_code, override_reason, supporting_evidence_ref,
override_approver, override_approval_time,
negative_classification, measurement_book_no, measurement_page,
owner_note_no, row_status
```

### 6.2 Rollup rule from Layer 1

For every BOQ Item and IPC:

```text
accepted_measured_cum_qty (Layer 2)  ==  SUM(cum_accepted_qty) over that item's
                                        Layer-1 snapshot rows at the same cutoff
```

This must tie at `0.000`. Report the location count used.

### 6.3 Valuation rules

1. `gross_certified_value_L` = banded valuation of the certified cumulative quantity at the applicable rate, bands, and factor.
2. `progress_retention_pct_M` = quantity-weighted `تعلية` ratio across that item's Layer-1 lines.
3. `deduction_value_N = gross_certified_value_L × progress_retention_pct_M`.
4. `net_value_after_deduction_P = gross_certified_value_L − deduction_value_N`.
5. `period_certified_qty = current_certified_cum_qty − prior_certified_cum_qty`.
6. `uncertified_wip_qty = max(0, accepted_measured_cum_qty − current_certified_cum_qty)`.
7. `owner_variance_qty = owner_certified_qty − system_calculated_qty`; same for value.
8. `approved_variance_qty = approved_qty − system_calculated_qty`; same for value.
9. `period_approved_value = approved_value − prior_approved_cum_value`.
10. `system_calculated_qty` and `system_calculated_value` are the ERP proposal and are never overwritten by an Owner edit.
11. Every non-zero variance requires a reason code, a free-text reason, and an evidence reference.
12. An approved quantity beyond tolerance requires an approved VO, a revised-rate rule, or an authorized provisional rate.
13. Negative period movement requires a `negative_classification` (`Quantity Movement`, `Value Movement`, or `Commercial Adjustment`).

---

## 7. Layer 3 — IPC summary with contractual deductions

### 7.1 The 17 components

Emit one row per component per IPC with the full reconciliation triple:

```text
ipc_sequence, component_type, direction,
system_calculated_amount, owner_certified_amount, approved_amount,
variance_amount, variance_reason_code, variance_reason, approval_status,
cumulative_previous_amount, cumulative_current_amount
```

Components in order:

1. `Gross Certified Work (Original)`
2. `Gross Certified Work (Variations)`
3. `Gross Certified Value (Total)`
4. `Stockpiled Materials (Net)` (`تشوينات`)
5. `Materials Price Differences` (`فروق أسعار`)
6. `VAT Added`
7. `VAT Withheld`
8. `Advance Recovery`
9. `Initial Retention`
10. `Final Retention`
11. `Insurance / Social Insurance`
12. `Tax Withholding`
13. `Penalty / Liquidated Damages`
14. `Commercial Adjustment`
15. `Other Deductions / Additions`
16. `Tax Adjustment / Reference`
17. `Approved Net Payable`

### 7.2 Rollup rule from Layer 2

```text
Gross Certified Work (Original)     == SUM(period_approved_value) for non-variation items
Gross Certified Work (Variations)   == SUM(period_approved_value) for variation items
Gross Certified Value (Total)       == Original + Variations
```

Contractual deductions are then applied per component. Never merge VAT, advance, retentions, insurance, tax, penalties, and other deductions into one generic deduction.

### 7.3 Bridge formula

```text
Approved Net Payable
  = Gross Certified Value (Total)
  + Stockpiled Materials (Net)
  + Materials Price Differences
  + VAT Added
  − VAT Withheld
  − Advance Recovery
  − Initial Retention
  − Final Retention
  − Insurance / Social Insurance
  − Tax Withholding
  − Penalty / Liquidated Damages
  ± Commercial Adjustment
  ± Other Deductions / Additions
  ± Tax Adjustment / Reference
```

The bridge must reconcile at `0.00` at certificate precision.

---

## 8. IPC-000 opening baseline

`IPC-000` is a mid-contract cutover. It has **no Layer-1 measurement lines**; it is a locked historical fact.

### 8.1 Per-item opening (Layer 2)

```text
boq_item_code, uom, prior_cum_certified_qty, prior_cum_certified_value,
system_calculated_qty, owner_certified_qty, approved_qty,
system_calculated_value, owner_certified_value, approved_value,
layer1_history_available, source_legacy_certificate_ref, notes
```

Initialize the reconciliation triple equal to the opening certified values. Document that this is an initialization convention, not a reconstructed Owner edit. Set `layer1_history_available = 0` where pre-cutover measurement ledgers are unavailable.

### 8.2 Opening financial balances (Layer 3, primary scenario)

| Component | Opening amount (EGP) | Source reference |
|---|---:|---|
| Gross certified work (original) | 5,700,000.00 | `LEGACY-IPC-012` |
| Gross certified work (variations) | 300,000.00 | `LEGACY-IPC-012` |
| Gross certified value (total) | 6,000,000.00 | `LEGACY-IPC-012` |
| Remaining advance balance | 1,200,000.00 | Advance ledger |
| Cumulative initial retention held | 300,000.00 | Retention ledger |
| Cumulative final retention held | 300,000.00 | Retention ledger |
| Cumulative tax withholding / other deductions | 60,000.00 | Tax ledger |
| Prior invoiced baseline | 5,400,000.00 | AR ledger |
| Prior cash collected baseline | 5,000,000.00 | AR ledger |
| Outstanding receivable baseline | 400,000.00 | AR ledger |

Distribute per-item opening values so their sums equal these anchors exactly. Include `pre_opening_history_unavailable = 1` with a `Pre-Opening Exception Note` referencing the legacy certificate archive, to exercise the exception path. State `invoicing_status = Not Applicable (Opening)` and that invoicing is impossible.

---

## 9. IPC-001 (first regular certificate)

### 9.1 Required item scenarios

All 10 items appear at Layer 2. Layer 1 must show the location distribution behind each item. Item 2 has an Owner quantity decrease; item 3 exercises the rate band; item 4 has a committee cap; item 5 has an Owner quantity increase; item 9 has a value-only Owner edit; item 10 is the variation. Every other item is normal.

### 9.2 Layer 3 anchors (primary scenario)

Distribute item-level values so these totals reconcile exactly:

| Component | Amount (EGP) |
|---|---:|
| Gross Certified Work (Original) | 2,000,000.00 |
| Gross Certified Work (Variations) | 100,000.00 |
| Gross Certified Value (Total) | 2,100,000.00 |
| Stockpiled Materials (Net) | 200,000.00 |
| Materials Price Differences | 50,000.00 |
| VAT Added (14% × 2,350,000.00) | 329,000.00 |
| VAT Withheld (20% of VAT) | 65,800.00 |
| Advance Recovery (15% × 2,100,000.00) | 315,000.00 |
| Initial Retention (5%) | 105,000.00 |
| Final Retention (5%) | 105,000.00 |
| Insurance / Social Insurance (1%) | 21,000.00 |
| Tax Withholding (1%) | 21,000.00 |
| Penalty / Liquidated Damages | 30,000.00 |
| Commercial Adjustment (deduction) | −20,000.00 |
| Other Deductions / Additions (deduction) | −5,000.00 |
| Tax Adjustment / Reference | 0.00 |
| **Approved Net Payable** | **1,991,200.00** |

Both retentions are 5% of `2,100,000.00` = `105,000.00` each.

Bridge check:

```text
2,100,000 + 200,000 + 50,000 + 329,000
− 65,800 − 315,000 − 105,000 − 105,000 − 21,000 − 21,000
− 30,000 − 20,000 − 5,000 = 1,991,200
```

Naming note: the two "Gross Certified Work" rows carry the approved item value after progress deduction (`P`), matching the current aggregation. Keep `L`, `M`, `N`, and `P` in Layer 2 for audit.

### 9.3 Sales Invoice and Payment (IPC-001)

| Field | Value |
|---|---:|
| Summary revenue row | `IPC-CONTRACT-WORKS` only |
| Invoice gross ex-VAT (work + stockpiles + price differences) | 2,350,000.00 |
| VAT Added | 329,000.00 |
| Invoice grand total | 2,679,000.00 |
| Settlement deductions | 687,800.00 |
| Invoice outstanding after settlement / cash due | 1,991,200.00 |
| Payment Entry amount | 1,991,200.00 |
| Payment timing | After final Commercial approval only |

The invoice must have no BOQ, WBS, measurement, certification, or deduction rows.

### 9.4 Approval chain (IPC-001)

Use six distinct synthetic actors. The external Owner/Consultant is a reference identity; the certification entry is performed by an authorized internal recorder.

```text
step, ipc_sequence, layer, actor_role, actor_user, action, timestamp,
resulting_state, evidence_ref
```

Required order: Site measurement (Layer 1) → QS quantity verification (Layer 1) → PM/Contracts issue to Finance → Finance verification → Owner/Consultant certification (Layer 2 quantity and value edits) → Finance re-verification if the Owner edit occurred after Finance verification → final Commercial approval (freezes Layer 2 and Layer 3) → summary Sales Invoice → Payment Entry.

In `IPC-001`, place the Owner edit **before** Finance verification. In `IPC-002`, place the Owner edit **after** Finance verification, then require a second Finance verification before Commercial approval. This exercises both paths.

SoD invariants to state and prove: the final Commercial approver differs from the preparer, submitter, Owner-certification recorder, and Finance verifier.

---

## 10. IPC-002 (second consecutive certificate)

### 10.1 Opening

Every item's `prior_certified_cum_qty` and `prior_approved_cum_value` must equal the corresponding `IPC-001` approved cumulative values exactly. The Layer-3 opening must use the `IPC-001` closing balances (advance, initial retention, final retention, cumulative net payable).

### 10.2 Required item scenarios

Item 6 has zero movement; item 7 is carried forward with no new Layer-1 measurement but retains its prior certified balance; item 8 has a `-1` quantity correction recorded as a new dated Layer-1 line with `negative_classification = Quantity Movement`; item 9 has another value-only Owner edit; the remaining items progress normally.

### 10.3 Layer 3 anchors (primary scenario)

| Component | Amount (EGP) |
|---|---:|
| Gross Certified Work (Original) | 1,500,000.00 |
| Gross Certified Work (Variations) | 50,000.00 |
| Gross Certified Value (Total) | 1,550,000.00 |
| Stockpiled Materials (Net) | 100,000.00 |
| Materials Price Differences | 30,000.00 |
| VAT Added (14% × 1,680,000.00) | 235,200.00 |
| VAT Withheld (20% of VAT) | 47,040.00 |
| Advance Recovery (15% × 1,550,000.00) | 232,500.00 |
| Initial Retention (5%) | 77,500.00 |
| Final Retention (5%) | 77,500.00 |
| Insurance / Social Insurance (1%) | 15,500.00 |
| Tax Withholding (1%) | 15,500.00 |
| Penalty / Liquidated Damages | 0.00 |
| Commercial Adjustment (addition) | +10,000.00 |
| Other Deductions / Additions (deduction) | −2,500.00 |
| Tax Adjustment / Reference | 0.00 |
| **Approved Net Payable** | **1,457,160.00** |

Bridge check:

```text
1,550,000 + 100,000 + 30,000 + 235,200
− 47,040 − 232,500 − 77,500 − 77,500 − 15,500 − 15,500
+ 10,000 − 2,500 = 1,457,160
```

### 10.4 Sales Invoice and Payment (IPC-002)

| Field | Value |
|---|---:|
| Invoice gross ex-VAT | 1,680,000.00 |
| VAT Added | 235,200.00 |
| Invoice grand total | 1,915,200.00 |
| Settlement deductions | 458,040.00 |
| Invoice outstanding after settlement / cash due | 1,457,160.00 |
| Payment Entry amount | 1,457,160.00 |

### 10.5 Register expectations

Provide expected `IPC Register and Contract Financial Status` rows after IPC-002, clearly stating period versus cumulative:

- Period approved gross: IPC-001 2,100,000.00 + IPC-002 1,550,000.00 = 3,650,000.00.
- Period approved net payable: 1,991,200.00 + 1,457,160.00 = 3,448,360.00.
- Total invoiced gross: 2,679,000.00 + 1,915,200.00 = 4,594,200.00.
- Open AR outstanding after both payments: 0.00.
- Reconciliation mismatches: 0.

If the register includes `IPC-000` opening balances, show them separately and do not double count.

---

## 11. Required output package

Return one Markdown cover document plus these files (CSV in fenced code blocks is acceptable):

| File | Layer | Content |
|---|---|---|
| `00_README.md` | — | Scenario identity, assumptions, how to run validation, and a clear synthetic-rehearsal statement. |
| `01_research_note.md` | — | R1–R12 with sources and confidence. |
| `02_contract_profile.csv` | — | Contract identity, commercial profile parameters, tax regime, rounding. |
| `03_policy_records.csv` | — | Tolerance, advance, and two retention policies. |
| `04_boq_items.csv` | — | 10 BOQ items with bands, caps, variation flags. |
| `05_locations_and_stages.csv` | 1 | Location and stage master with WBS paths. |
| `06_ipc_000_opening_items.csv` | 2 | Opening per-item quantities/values, reconciliation triple initialized. |
| `07_ipc_000_opening_financials.csv` | 3 | Opening financial balances. |
| `08_ipc_001_measurement_lines.csv` | 1 | Site measurement lines across locations with book/page and QS acceptance. |
| `09_ipc_001_measurement_snapshots.csv` | 1 | Frozen per-location snapshot rows with evidence manifest hashes. |
| `10_ipc_001_items.csv` | 2 | Item rollup with `L/M/N/P`, reconciliation triple, variances, reasons, evidence. |
| `11_ipc_001_financial_summary.csv` | 3 | All 17 components with reconciliation triple and cumulative balances. |
| `12_ipc_002_measurement_lines.csv` | 1 | Same schema as IPC-001. |
| `13_ipc_002_measurement_snapshots.csv` | 1 | Same schema as IPC-001. |
| `14_ipc_002_items.csv` | 2 | Same schema as IPC-001. |
| `15_ipc_002_financial_summary.csv` | 3 | Same schema as IPC-001. |
| `16_approval_chain.csv` | — | Every actor, layer, action, timestamp, state, evidence reference. |
| `17_sales_invoices.csv` | — | Summary-only invoice rows and tie-out fields. |
| `18_payment_entries.csv` | — | Payment rows tied to final approval. |
| `19_register_expected.csv` | — | Expected register rows and reconciliation mismatch count. |
| `20_validation_report.md` | — | Expected vs. actual for every assertion. |
| `21_seed_dataset.json` | — | One machine-readable file containing all tables and metadata. |
| `22_validate_dataset.py` | — | Standalone validation script using `decimal.Decimal` only. |
| `23_fd11_rehearsal_closure_pack.md` | — | Checklist mapping each FD-11 acceptance item to evidence, with honest `PASS / FAIL / NOT COVERED`. |
| `24_open_questions_and_assumptions.md` | — | Every unresolved assumption, ambiguity, and source conflict. |

---

## 12. Validation script requirements

`22_validate_dataset.py` must load `21_seed_dataset.json` and assert at least:

**Layer 1**
1. `resulting_cumulative_qty = previous_accepted_qty + period_qty_delta` for every measurement line.
2. Every accepted line has QS acceptance user/timestamp, measurement book, and page.
3. Every location-based item has at least 3 distinct `location_ref` values.
4. Snapshot `cum_accepted_qty` per `(item, location, stage)` equals the sum of accepted lines for that key.
5. A `-1` correction exists as a new dated line referencing the superseded line, and the original line is unchanged.

**Layer 1 → Layer 2 rollup**
6. Layer-2 `accepted_measured_cum_qty` equals the sum of that item's Layer-1 snapshot `cum_accepted_qty` at `0.000`.
7. `layer1_location_count` matches the actual distinct location count.

**Layer 2**
8. Every item row has the reconciliation triple for quantity and for value.
9. `period_certified_qty = current_certified_cum_qty − prior_certified_cum_qty`.
10. `period_approved_value = approved_value − prior_approved_cum_value`.
11. `deduction_value_N = gross_certified_value_L × progress_retention_pct_M`.
12. `net_value_after_deduction_P = gross_certified_value_L − deduction_value_N`.
13. `uncertified_wip_qty = max(0, accepted_measured_cum_qty − current_certified_cum_qty)`.
14. Owner and approved variances equal their layer differences.
15. `system_*` is unchanged from the system snapshot in every row.
16. Every non-zero variance has reason code, reason, and evidence reference.
17. Every negative period movement has a valid negative classification.

**Layer 2 → Layer 3 rollup**
18. `Gross Certified Work (Original)` equals the sum of non-variation `period_approved_value`.
19. `Gross Certified Work (Variations)` equals the sum of variation `period_approved_value`.
20. `Gross Certified Value (Total)` equals Original + Variations.

**Layer 3**
21. The 17 components reconcile to `approved_net_payable` using the bridge formula at `0.00`.
22. Each summary row's system/owner/approved/variance layers reconcile.
23. Deductions are never merged into a single generic deduction.

**Continuity**
24. `IPC-002.prior_*` equals `IPC-001.approved_*` for every item.
25. The next-IPC opening never uses a draft or unapproved Owner value.
26. `IPC-000` has no Layer-1 measurement lines and is non-invoiceable.

**Invoice and payment**
27. Sales Invoice grand total = invoice gross ex-VAT + VAT; settlement deductions = grand total − approved net payable; exactly one active invoice per IPC.
28. The Payment Entry equals the final approved net payable and is dated after the Commercial approval timestamp.
29. No Sales Invoice row contains BOQ, WBS, measurement, certification, or deduction detail.

**Integrity**
30. All Decimal operations are exact at the stated precision; no `float()` on money.
31. All records are labelled synthetic and no real customer, person, or authority appears.

The script must exit non-zero with a clear message on the first failed assertion.

---

## 13. Acceptance checklist for your deliverable

- [ ] All files in Section 11 are present.
- [ ] The research note cites public sources and separates fact, assumption, and decision.
- [ ] The dataset covers `IPC-000`, `IPC-001`, and `IPC-002`.
- [ ] Layer 1 shows many locations per item, with measurement book/page and QS acceptance.
- [ ] Layer 1 rolls up to Layer 2 at `0.000`.
- [ ] Layer 2 rolls up to Layer 3 gross work at `0.00`.
- [ ] Layer 2 carries the reconciliation triple for quantity and value.
- [ ] Layer 3 carries the 17 components with the reconciliation triple and reconciles to approved net payable.
- [ ] The required edge cases appear: Owner decrease, Owner increase, rate band, committee cap, value-only edit, zero movement, carried-forward omitted, `-1` correction, variation item.
- [ ] Every variance has reason and evidence.
- [ ] The Sales Invoice is summary-only and reconciles to the bridge.
- [ ] Payment is after final approval and equals the approved net payable.
- [ ] `IPC-002` opening equals `IPC-001` approved cumulative, item by item.
- [ ] The validation script passes on your own dataset and fails on a deliberately corrupted copy (show both runs).
- [ ] No confidential, real, or personal data is present.
- [ ] The closure pack marks anything not covered as `NOT COVERED` rather than claiming a pass.

---

## 14. Final response format

Return:

1. A short cover note stating what was produced and that it is synthetic rehearsal data.
2. The research note.
3. The complete output package.
4. The validation script's passing run and the corrupted-copy failing run.
5. A short list of assumptions and open questions.

Do not claim that FD-11 is closed. State explicitly: **"This is an FD-11 rehearsal pack. Live pilot closure still requires the real pilot contract, real opening balances, real segregated users, and an Owner-authorized replay."**
