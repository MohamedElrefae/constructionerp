# UI-10 — L2 direct/un-staged measurement, 2dp refusal (`40.005`), retention note & QS accept

**Status:** PASS

- **Acting users / roles:** `site_b_e2e@example.com` (Site Engineer/Project Manager), `qs_e2e@example.com` (QS Engineer).
- **2dp refusal (`40.005`):** Desk `Add Raw Measurement Entry` with Item 2 direct (`stage blank`), Incremental raw `40.005`; Save refused: `Message
Row 1: Incremental entered value must not have more than two decimal places.`. Direct server insert with `40.005` also refused: `Row 1: Incremental entered value must not have more than two decimal places. | frappe.exceptions.ValidationError: Row 1: Incremental entered value must not have more than two decimal places.`.
- **Correct entry (`PM-BOQ-E2E-SA-00132`):** Desk `Add Raw Measurement Entry` on direct Item 2 `BOQI-BOQ-E2E-SA-0005` (stage blank), `Percent of Item Planned = 50` (`entered_value_raw 50.00`), `percent_retention = 10` (`retention_note_ref UI10-NOTE-10`) → computed cumulative `50.00` at 2dp.
- **QS acceptance:** after `Submit for QS Review`, QS clicked `Accept Measurement` via Desk: status `Accepted`, `qs_accepted_by=qs_e2e@example.com`. `BOQ Item BOQI-BOQ-E2E-SA-0005.quantity_executed = 50.0`; line delta `50.0`, resulting `50.0`, retention `10.0%` explicit.
- **Expected vs observed:** `{"40005_refused_ui_and_server": true, "raw_50_exact_2dp": true, "retention_10_explicit": true, "stage_blank_direct": true, "pm_accepted_by_qs": true, "item2_quantity_executed_50": true}`.
- **Console:** app errors = 3; raw entries = 93 (environmental socket.io 404s; expected 2dp validation refusal shown via Desk message, not browser console).

## Evidence files in this bundle
- `ui10_raw_entry_40005_before_save_en.png` — raw entry dialog with 40.005 before save
- `ui10_40005_refused_en.png` — Desk refusal message for >2dp
- `ui10_raw_entry_50_before_save_en.png` — raw entry dialog with 50 + retention 10
- `ui10_direct_draft_saved_en.png` — saved Draft direct measurement
- `ui10_submitted_en.png` — submitted for QS review
- `ui10_qs_accepted_en.png` — QS accepted
- `evidence.json`, `console.log`, `record.md`
