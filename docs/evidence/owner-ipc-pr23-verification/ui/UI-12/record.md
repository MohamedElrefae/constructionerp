# UI-12 — L2 self-accept SoD refusal, Dated Adjustment / Correction `-10.00`, excess/mismatched reversal refusal

**Status:** PASS

- **Acting users / roles:** `site_b_e2e@example.com` (Site Engineer/PM), `qs_e2e@example.com` (QS Engineer).
- **Self-accept SoD refusal (`PM-BOQ-E2E-SA-00138` submitted by `qs_e2e`):** API refused `Segregation of Duties: the submitter (qs_e2e@example.com) cannot accept their own Progress Measurement. | frappe.exceptions.PermissionError: Segregation of Duties: the submitter (qs_e2e@example.com) cannot accept their own Progress Measurement.`; Desk `Accept Measurement` refused in UI: `Message
Segregation of Duties: the submitter (qs_e2e@example.com) cannot accept their own Progress Measurement.`.
- **Mismatched-location reversal refused:** referencing PM2 SA-001 positive line but entering `PLOC-00002` (SA-002) refused — `Row 1: Project Location does not match the referenced Accepted line. | frappe.exceptions.ValidationError: Row 1: Project Location does not match the referenced Accepted line.`.
- **Excess negative reversal refused:** `-45.00` against referenced line qty `40.00` refused — `Row 1: Resulting cumulative quantity (-5.00) cannot be negative. | frappe.exceptions.ValidationError: Row 1: Resulting cumulative quantity (-5.00) cannot be negative.`.
- **Valid Dated Adjustment / Correction (`PM-BOQ-E2E-SA-00139`):** `-10.00` referencing `PM-BOQ-E2E-SA-00135` line `ch2kk5s9aj` same location SA-001 with reason; QS accepted (`status=Accepted`, `qs_accepted_by=qs_e2e@example.com`). Line delta `-10.0`, previous 40 → resulting cumulative `30.0`. Stage 1 measured now `103.0` (103.00); Item 3 `quantity_executed = 110.0`.
- **Expected vs observed:** all checks true (`evidence.json`); excess `-45.00` against referenced `40.00` line refused — `Resulting cumulative quantity (-5.00) cannot be negative.` (negative-result gate).
- **Console:** app errors = 3 (expected HTTP 417 from denied self-accept call); raw entries = 78.

## Evidence files in this bundle
- `ui12_self_accept_refused_en.png` — QS trying to accept own submitted sheet (SoD refusal)
- `ui12_dated_reversal_accepted_en.png` — accepted Dated Adjustment / Correction -10.00
- `evidence.json`, `console.log`, `record.md`
