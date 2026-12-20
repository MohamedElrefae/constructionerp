# UI-16 — L3 Financial Summary / Commercial Adjustment editor (+10,000 / −10,000 / reset 0) + AR RTL + Finance re-verify

**Status:** PASS

- **Acting users / roles:** `cm_prep_e2e@example.com` (Commercial preparer; temporarily `ar` then restored `en`), `fin_e2e@example.com` (Finance — Verify Finance after last edit).
- **Baseline (before UI-16 edits):** approved net payable `192600.00`, expected invoice grand total `192600.00`, Commercial Adjustment `0.00`, Approved Net Payable row `192600.00`.
- **+10,000 Commercial Adjustment (taxable invoice base):** Desk `Edit Financial Summary Overrides` saved `+10000` → approved net payable `202600.00` (**+10,000**), expected invoice grand total `202600.00` (**+10,000 taxable base**), Commercial Adjustment row `10000.00`; callout `Positive Commercial Adjustment — Taxable Invoice Base` present = `True`.
- **−10,000 Commercial Adjustment (settlement deduction):** saved `-10000` → approved net payable `182600.00` (**−10,000 vs baseline**), expected invoice grand total `192600.00` (**unchanged vs baseline**), Commercial Adjustment row `-10000.00`; callout `Negative Commercial Adjustment — Settlement Deduction` present = `True`.
- **Reset 0 (neutral):** saved `0` → approved net payable `192600.00`, expected invoice grand total `192600.00`, Commercial Adjustment `0.00`; callout `Zero Commercial Adjustment — Neutral` present = `True`.
- **Finance stamp after last edit:** cleared (`finance_verified_by=None`, hash present `False`); Finance clicked `Verify Finance` → `fin_e2e@example.com`, hash present `True`.
- **Arabic RTL:** `lang=ar`, `dir=rtl`; modal/button label Arabic `تعديل تجاوزات الملخص المالي` present = `True`, `المستند الداعم` present = `True`; language restored to `en`.
- **Expected vs observed:** all expected checks true (`evidence.json`).
- **Console:** app errors = 0; raw entries = 105 (environmental socket.io 404s).

## Evidence files in this bundle
- `ui16_summary_modal_positive_en.png` — EN Financial Summary modal with +10,000
- `ui16_after_positive_callout_en.png` — callout + invoice base effect
- `ui16_summary_modal_negative_en.png` — EN Financial Summary modal with −10,000
- `ui16_after_negative_callout_en.png` — negative settlement deduction callout
- `ui16_after_reset_callout_en.png` — neutral reset 0
- `ui16_finance_reverified_after_reset_en.png` — Finance re-verified after last UI-16 edit
- `ui16_workbench_ar_rtl.png`, `ui16_financial_summary_modal_ar_rtl.png` — Arabic RTL Workbench & Financial Summary modal
- `evidence.json`, `console.log`, `record.md`
