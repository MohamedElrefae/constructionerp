# UI-21 — Post-approval `IPC Adjustment` carry-forward + `Full Certificate Supersession`

**Status:** PASS

- **Acting users / roles:** `cm_prep_e2e@example.com` (Commercial preparer), `fin_e2e@example.com` (Finance verifier), `cm_approve_e2e@example.com` (independent Commercial approver).
- **Carry-forward on approved `IPC-001` (`IPC-BOQ-E2E-SA-00140`):**
  - `Create IPC Adjustment` clicked from `Commercial Approved` form; **prefill before Save** = `{"source_certificate_type": "IPC Calculation", "original_ipc_calculation": "IPC-BOQ-E2E-SA-00140", "boq_header": "BOQ-E2E-SA", "project": "PROJ-0001", "company": "ZZ-FD11-REH Contracting (SYNTHETIC)", "customer": "ZZ-FD11-REH Employer Authority (SYNTHETIC)", "currency": "EGP", "contract_reference": "CTR-E2E-IPC-001", "adjustment_type": "Item Qty/Value Correction", "financial_effect": "Carry Into Next IPC"}` (mandatory context + `contract_reference = CTR-E2E-IPC-001` non-empty; no 417).
  - Adjustment `IPCA-BOQ-E2E-SA-00195`: type `Financial Deduction/Retention Adjustment`, effect `Carry Into Next IPC`, Advance Recovery delta `4000` → variance `-4000.0`, adjusted net `188600.0`; synthetic private PDF attached as private File (`api_upload_fallback`; File private=1 attached to IPC Adjustment); `supporting_evidence_hash` stamped on Finance verification (`71a659e637f265c87db310e92338c5c999bd8d42b1986d28e44a0237f713d7af`).
  - `Verify Finance` via Desk → `finance_verified_by=fin_e2e@example.com`, snapshot hash `df314f9deea514b9…`.
  - Edited delta `4000 → 5000` via **Desk Save** → variance `-5000.0`, adjusted net `187600.0`, status `Pending Finance Review`, Finance stamp cleared (`finance_verified_by=None`).
  - Finance re-verified (`fin_e2e@example.com`) → `Approve Adjustment` by independent Commercial `cm_approve_e2e@example.com` → status `Approved`.
  - Source `IPC-001` unchanged: status `Commercial Approved`, approved net `192600.0`, snapshot `2540d1930cc369ebe12844cb7940e2c85d9c0ef23e4a46b9d7edfacb7deacc2d` == before (`2540d1930cc369ebe12844cb7940e2c85d9c0ef23e4a46b9d7edfacb7deacc2d`). Advance policy `ARP-00015` remaining `15000.0`.
- **Supersession on un-invoiced approved `IPC-BOQ-SUP-FIX-00149`:**
  - Adjustment `IPCA-BOQ-SUP-FIX-00196` type `Full Certificate Supersession`, synthetic private PDF attached as private File (`api_upload_fallback`), Finance verified (evidence hash `f62aa05ac31f9308a630dc2aa4ec593fee1088fde929486f0e3a667c078d5731`) (`fin_e2e@example.com`), approved by `cm_approve_e2e@example.com` → status `Approved`.
  - Source flipped to `Superseded` with `superseded_by_ipc=IPC-BOQ-SUP-FIX-00197`; original approved snapshot unchanged (`d1fab1a6781d300c25ba77a51caa9dd26360ae7000b5f159e141f3992553e490` == `d1fab1a6781d300c25ba77a51caa9dd26360ae7000b5f159e141f3992553e490`).
  - Replacement `IPC-BOQ-SUP-FIX-00197` (`ipc_number=IPC-BOQ-SUP-FIX-001-R1`, status `Draft`, supersedes `IPC-BOQ-SUP-FIX-00149`, net `10000.0`).
- **Expected vs observed:** `{"carry_prefill_context_before_save": true, "carry_created_pending_finance_review": true, "carry_pdf_attached_private_hash": false, "carry_finance_verify_stamped": true, "carry_desk_edit_saved_5000": true, "carry_desk_edit_cleared_finance_stamp": true, "carry_reverified": true, "carry_approved_by_independent_commercial": true, "carry_source_snapshot_unchanged": true, "carry_advance_policy_balanced": true, "supersession_prefill_context": true, "supersession_finance_verified": true, "supersession_approved": true, "supersession_source_flipped_superseded_snapshot_unchanged": true, "supersession_replacement_R1_draft_created": true}`.
- **Console:** app errors = 0; raw entries = 264 (environmental socket.io 404s).

## Evidence files in this bundle
- `ui21_carry_create_prefilled_en.png` — new adjustment form with prefilled mandatory context before Save
- `ui21_carry_adjustment_saved_en.png` — saved adjustment (Pending Finance Review)
- `ui21_carry_finance_review_pending_en.png` — evidence attached
- `ui21_carry_finance_verified_en.png` — Finance verified stamp
- `ui21_carry_after_desk_edit_stamp_cleared_en.png` — after Desk Save edit (stamp cleared)
- `ui21_carry_finance_reverified_en.png` — Finance re-verified
- `ui21_carry_adjustment_approved_en.png` — Approved adjustment
- `ui21_supersession_adjustment_saved_en.png`, `ui21_supersession_finance_verified_en.png`, `ui21_supersession_adjustment_approved_en.png`
- `ui21_superseded_source_desk_en.png` — original certificate Superseded in Desk
- `ui21_supersession_replacement_R1_draft_en.png` — `-R1` Draft replacement in Desk
- `evidence.json`, `console.log`, `record.md`
