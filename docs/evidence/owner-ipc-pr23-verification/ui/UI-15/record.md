# UI-15 — L3 item overrides: decrease (WIP + VO attention), increase above tolerance with Supporting Evidence, stale-Finance block, re-verify & AR RTL

**Status:** PASS

- **Acting users / roles:** `cm_prep_e2e@example.com` (Commercial preparer — override edits; temporarily switched to `ar` for RTL and restored to `en`), `cm_approve_e2e@example.com` (Commercial approver — stale-Finance block), `fin_e2e@example.com` (Finance — Verify Finance).
- **UI quirk observed & handled:** Override modal prefilled `Committee Cap Qty = 0` even when `committee_cap_applied = 0`; per the field label (“leave blank to clear”) the cap field was cleared to blank before saving (otherwise `min(qty, 0) = 0` caps certified quantity to zero).
- **Decrease override Item 4 `BOQI-BOQ-E2E-SA-0009` via Desk Override modal:** Certified Cum Qty `12.00`, Owner Certified Value `5,200.00`, reason `Consultant Disputed Qty`. Saved: certified qty `12.0`, **Uncertified WIP = `3.0`**, `vo_attention_required=1` (`Decrease Beyond Tolerance`), cap cleared.
- **Increase override Item 2 `BOQI-BOQ-E2E-SA-0005`:** target `130` (> accepted 50, tolerance ceiling `125`). Blank `Supporting Evidence` blocked in UI: `Message
Supporting evidence is required when certifying above accepted measured quantity or tolerance ceiling.`; server blank evidence also refused: `Item 'BOQI-BOQ-E2E-SA-0005' certifies 131 above accepted measured qty 50; excess certification requires supporting evidence. | frappe.exceptions.ValidationError` with no state change. Saved with `Supporting Evidence = Owner Instruction OI-2026-15 / Consultant Letter UI15-EVID-130`: certified qty `130.0`, value `58500.0`, `vo_attention_required=1` (`VO Attention Required`), beyond-tolerance exposure `5.0`, evidence persisted.
- **Stale-Finance approval block:** `cm_approve_e2e` Workflow → `Commercial Approved` refused: `Message Finance verification is required before approval or settlement.` (server: `Finance verification is required before approval or settlement. | frappe.exceptions.ValidationError: Finance verification is required before approval or settlement.`); status stayed `Consultant Signed — Pending Commercial Approval`.
- **Finance re-verify:** `finance_verified_by=fin_e2e@example.com`, `finance_verified_on=2026-12-20 19:45:54.845008`, hash present `True`.
- **Arabic RTL:** `lang=ar`, `dir=rtl`; Workbench and Override modal screenshots captured; `المستند الداعم` present = `True`; user language restored to `en`.
- **Expected vs observed:** `{"decrease_qty_12_wip_3": true, "decrease_vo_attention": true, "decrease_owner_value_5200": true, "increase_blank_blocked_ui_and_server": true, "increase_qty_130_evidence_saved": true, "increase_vo_attention_required": true, "increase_owner_value_58500": true, "stale_finance_approval_blocked": true, "finance_reverified": true, "ar_rtl_rendered": true}`.
- **Console:** app errors = 3 (expected HTTP 417 from denied stale-finance approval); raw entries = 117.

## Evidence files in this bundle
- `ui15_override_decrease_modal_en.png` — EN Override modal decrease (cap cleared, qty 12, value 5,200)
- `ui15_after_decrease_wip_vo_en.png` — Workbench after decrease (WIP 3, VO attention)
- `ui15_override_evidence_required_en.png` — blank Supporting Evidence blocked in UI
- `ui15_override_increase_evidence_en.png` — EN Override modal increase with Supporting Evidence
- `ui15_after_increase_vo_en.png`, `ui15_vo_filter_en.png` — VO Attention Required after increase & filter
- `ui15_approval_stale_finance_blocked_en.png` — Commercial Approved blocked before Finance re-verify
- `ui15_finance_reverified_en.png` — Finance re-verified
- `ui15_workbench_ar_rtl.png`, `ui15_override_modal_ar_rtl.png` — Arabic RTL Workbench and Override modal (`المستند الداعم`)
- `evidence.json`, `console.log`, `record.md`
