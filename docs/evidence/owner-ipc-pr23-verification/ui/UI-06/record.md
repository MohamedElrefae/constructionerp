# UI-06 — Shared plan standards, Zero-Net Redistribution, Contractual Scope Change & blocked deductive exception

**Status:** PASS

- **Acting user / role:** `cm_approve_e2e@example.com` (Construction Owner, Contracts Manager; Project Manager-equivalent revision authority for scope changes).
- **Standards approved (Desk `Approve Plan`):** `LPS-00006` (Item 3 STG-1 70.00/villa), `LPS-00007` (Item 3 STG-2 70.00/villa), `LPS-00008` (Item 4 direct 20.00/villa); all `Approved`, frozen roster with 5 active units.
- **Zero-Net Redistribution (`LUE-00001`):** SA-001 +10 / SA-002 −10 applied; status `Applied`, net delta `0.0`, no linked revisions; effective plans SA-001 `80.00`, SA-002 `60.00`; aggregate item qty unchanged `700.0`.
- **Contractual Scope Change (`LUE-00002`):** SA-003 +15 applied; linked BOQ Quantity Revision `4na8grijil` (700 → 715) and Stage Plan Revision `SPR-BOQI-BOQ-E2E-SA-0006-0128`; STG-1 planned `365.0`, STG-2 `350.0`; effective SA-003 plan `85.00`.
- **Deductive Scope Change below accepted work (`LUE-00003`):** SA-002 −20 (effective 60 → proposed 40 < accepted 55). Approved exception status `Approved`; Apply was refused: `Deductive exception stops below accepted/certified work (PLOC-00002: 40.00 &lt; accepted 55.00 / certified 0.00). Reconcile first. | frappe.exceptions.ValidationError: Deductive exception stops below accepted/certified work (PLOC-00002: 40.00 < accepted 55.00 / certified 0.00). Reconcile first.`; no linked revisions created; effective plan SA-002 remains `60.00`.
- **Expected vs observed:** `{"standards_all_approved": true, "zero_net_applied_status": true, "zero_net_no_linked_revisions": true, "zero_net_aggregate_unchanged": true, "zero_net_effective_80_60": true, "scope_change_applied_status": true, "scope_change_linked_revisions_present": true, "scope_change_item_qty_715": true, "scope_change_stage1_365_stage2_350": true, "scope_change_effective_SA003_85": true, "deductive_below_accepted_blocked": true}`.
- **Console:** app errors = 3 (expected HTTP 417 from the denied Apply Exception call); raw entries = 114.

## Evidence files in this bundle
- `ui06_standard_approved_en.png`, `ui06_zero_net_draft_en.png`, `ui06_zero_net_approved_en.png`, `ui06_zero_net_applied_en.png`
- `ui06_scope_change_applied_en.png`
- `ui06_deductive_blocked_en.png` — deductive exception Apply blocked below accepted qty
- `evidence.json`, `console.log`, `record.md`
