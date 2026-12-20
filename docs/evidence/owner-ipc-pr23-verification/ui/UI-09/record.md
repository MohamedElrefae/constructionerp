# UI-09 — L2 staged aggregate measurement (Percent of Stage Planned), QS accept & direct-claim-on-staged refusal

**Status:** PASS

- **Acting users / roles:** `site_b_e2e@example.com` (Site Engineer/Project Manager), `qs_e2e@example.com` (QS Engineer — independent acceptance).
- **Fixture note:** initial QS accept was refused (403) because the seed lacked the explicit project assignment required by `enforce_qs_review_authority`; added site fixture `User Permission` allow `Project` = `PROJ-0001` for `qs_e2e@example.com` (documented QS review authority requirement). Desk `Accept Measurement` then succeeded.
- **Progress Measurement:** `PM-BOQ-E2E-SA-00130` (Regular Period, date/cutoff 2026-12-20). Desk `Select Execution Location` → EBS-0002 General Works (Aggregate), `Load Stages for Location` loaded Item 1 stages `BOQ-STG-00003` (Aggregate) and `BOQ-STG-00004` (Evidence Only).
- **Line entries:** Stage 1 `Percent of Stage Planned = 50` (raw `50.00`) with retention note `5%` → cumulative `35.00`; Stage 2 (Evidence Only) `Incremental = 10` recorded but contributes `0.00`.
- **After QS Desk `Accept Measurement`:** status `Accepted`, `qs_accepted_by=qs_e2e@example.com`.
  - Stage 1 `BOQ-STG-00003`: measured_executed_qty `35.0`, percent_complete `50.0%`.
  - Stage 2 `BOQ-STG-00004` (Evidence Only): measured_executed_qty `0.0`, percent_complete `0.0%` → zero delta.
  - `BOQ Item BOQI-BOQ-E2E-SA-0002.quantity_executed` = `35.0`.
- **Direct-claim-on-staged refusal:** raw row on staged Item 1 with stage blank refused — `Row 1: BOQ Item 'BOQI-BOQ-E2E-SA-0002' has active stages — select a BOQ Item Stage. | frappe.exceptions.ValidationError: Row 1: BOQ Item 'BOQI-BOQ-E2E-SA-0002' has active stages — select a BOQ Item Stage.`.
- **Expected vs observed:** `{"pm_accepted_by_qs": true, "stage1_measured_35_pct50": true, "stage2_evidence_only_zero": true, "item1_quantity_executed_35": true, "direct_claim_on_staged_refused": true}`.
- **Console:** app errors = 3 (3 entries are the expected 403 from the initial denied QS accept before fixture authorization; subsequent accept produced 0 app errors); raw entries = 99.

## Evidence files in this bundle
- `ui09_loaded_stages_before_save_en.png` — Desk Draft with loaded stages and entered values
- `ui09_draft_saved_en.png` — saved Draft PM
- `ui09_submitted_en.png` — submitted for QS review
- `ui09_qs_accepted_en.png` — QS accepted measurement
- `evidence.json`, `console.log`, `record.md`
