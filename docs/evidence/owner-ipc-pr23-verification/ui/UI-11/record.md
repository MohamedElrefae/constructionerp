# UI-11 — L2 repeated-villas location measurement matrix (E03/E04)

**Status:** PASS (all required assertions pass; direct Item 4 matrix observation below)

- **Acting users / roles:** `site_b_e2e@example.com` (Site Engineer/Project Manager), `qs_e2e@example.com` (QS Engineer).
- **Matrix (`Open Site Matrix`) with separate `Execution breakdown` (EBS-0003 Villas Zone) and `Villa / unit` selectors on Item 3:**
  - **First acceptance (`PM-BOQ-E2E-SA-00134`):** Item 3 STG-1 SA-003 entered `20.00` (Cumulative) via matrix → Draft → submitted → QS accepted; Stage 1 measured after first accept = `20.0`.
  - **Second matrix measurement (`PM-BOQ-E2E-SA-00135`):** SA-001 `40.00`, SA-002 `55.00`, SA-003 `18.00` (prior 20 → delta `-2.0`), SA-004 left blank (no line), SA-005 explicit `0.00` (`is_explicit_zero=1`); retention notes set on Draft before submit (SA-001 10%, SA-002 20%, SA-003 0%). QS accepted. Stage 1 total = `113.0`; matrix visible subtotal accepted total = `113.00` (plan `365.00`), SA-003 prior `18.00`.
  - **Percent of Unit Stage Plan (`PM-BOQ-E2E-SA-00136`):** Item 3 STG-2 SA-004 entered `10%` of unit stage plan 70 → resulting qty `7.0`; QS accepted; Stage 2 total = `7.0`.
- **Item 4 direct / un-staged Location Based (`PM-BOQ-E2E-SA-00137`):** **Observation/limitation:** direct Item 4 matrix dialog renders no stage columns or editable cell inputs (`stages=[]`, `cells={}`; only `direct_policy` returned). Completed Item 4 location rows via Desk `Add Raw Measurement Entry` (Cumulative SA-001 `10.00` ret 10%, SA-002 `5.00` ret 20%) → submitted → QS accepted; `BOQ Item Item 4.quantity_executed = 15.0`.
- **Duplicate unit row refused:** `Duplicate target (BOQI-BOQ-E2E-SA-0006, BOQ-STG-00007 / SA-001) in Progress Measurement. | frappe.exceptions.ValidationError: Duplicate target (BOQI-BOQ-E2E-SA-0006, BOQ-STG-00007 / SA-001) in Progress Measurement.`.
- **FD-20 expected weighted retention (from accepted period deltas):** Item 3 `12.7916666667%` (Σ `1535.0` / `120.0` = stage1 113 + stage2 7), Item 4 `13.3333333333%` (Σ `200.0` / `15.0`).
- **Expected vs observed:** `{"first_accept_SA003_20": true, "matrix_item3_stage1_subtotal_113": true, "matrix_item3_stage1_SA003_prior_18": true, "second_measurement_S003_delta_minus2": true, "SA004_blank_no_line_in_second": true, "SA005_explicit_zero": true, "stage1_total_113": true, "percent_unit_stage_SA004_7": true, "stage2_total_7": true, "item4_quantity_15": true, "item4_matrix_direct_no_cells_observation": true, "duplicate_unit_row_refused": true}`.
- **Console:** app errors = 0; raw entries = 36 (environmental socket.io 404s).

## Evidence files in this bundle
- `ui11_matrix_first_20_sa003_en.png` — matrix dialog with SA-003 20.00 before save
- `ui11_first_draft_created_en.png`, `ui11_first_qs_accepted_en.png`
- `ui11_matrix_after_first_accept_en.png` — matrix showing prior 20.00 for SA-003
- `ui11_matrix_second_entries_en.png` — matrix entries 40 / 55 / 18 / blank SA-004 / explicit 0.00 SA-005
- `ui11_second_draft_saved_en.png`, `ui11_second_qs_accepted_en.png`
- `ui11_matrix_after_second_accept_en.png` — matrix visible subtotal after second acceptance (113.00)
- `ui11_matrix_percent_unit_stage_en.png`, `ui11_third_qs_accepted_en.png`, `ui11_matrix_stage2_after_accept_en.png`
- `ui11_matrix_item4_direct_en.png` — direct Item 4 matrix observation (no editable stage columns)
- `ui11_item4_raw_entry_draft_en.png`, `ui11_item4_draft_saved_en.png`, `ui11_fourth_qs_accepted_en.png`
- `evidence.json`, `console.log`, `record.md`
