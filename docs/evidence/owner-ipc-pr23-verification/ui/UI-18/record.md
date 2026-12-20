# UI-18 — Consecutive `IPC-002` carry-forward + 3B `Policy Assisted` parity

**Status:** PASS

- **Acting users / roles:** `cm_prep_e2e@example.com` (Commercial preparer — Desk Prepare IPC Calculation), `Administrator` (read-only Desk inspection of seeded 3B cutover/profile fixtures).
- **Part 1 — Consecutive `IPC-002` prepared via Desk:**
  - From `BOQ Header BOQ-E2E-SA` → `IPC → Prepare IPC Calculation` (period `2026-12-21` → `2026-12-31`, cutoff `2026-12-31`) → Draft `IPC-BOQ-E2E-SA-00198` (`ipc_number=IPC-BOQ-E2E-SA-002`, `sequence_no=2`, `previous_approved_ipc=IPC-BOQ-E2E-SA-00140`).
  - **Opening = prior `IPC-001` approved qty/value (incl. prior override) at `0.00` variance:**
    - `BOQI-BOQ-E2E-SA-0002`: opening qty `35.0` / value `33250.0` vs IPC-001 approved `35.0` / `33250.0` (Δqty `0.0`, Δvalue `0.0`)
    - `BOQI-BOQ-E2E-SA-0005`: opening qty `130.0` / value `58500.0` vs IPC-001 approved `130.0` / `58500.0` (Δqty `0.0`, Δvalue `0.0`)
    - `BOQI-BOQ-E2E-SA-0006`: opening qty `110.0` / value `95650.0` vs IPC-001 approved `110.0` / `95650.0` (Δqty `0.0`, Δvalue `0.0`)
    - `BOQI-BOQ-E2E-SA-0009`: opening qty `12.0` / value `5200.0` vs IPC-001 approved `12.0` / `5200.0` (Δqty `0.0`, Δvalue `0.0`)
  - **WIP release:** Item 4 `BOQI-BOQ-E2E-SA-0009` prior certified `12` → this period `+3` (accepted measured `15`), period approved value `1300.0` (WIP released, retention weighted `13.333333333%`).
  - **Approved carry-forward adjustment applied once:** `["IPCA-BOQ-E2E-SA-00195"]` includes `IPCA-BOQ-E2E-SA-00195` (Advance Recovery delta `5000`, variance `-5000`); summary cumulative previous Advance Recovery `5000.0`, cumulative previous Approved Net Payable `187600.0`; period net payable `1300.0`, cumulative current net payable `188900.0`.
  - Snapshots: `11` measurement snapshot rows; evidence manifest hash `09139c1165efe4fd372bb84b57838bbdc2ca41d254786cdc0e36cb78e0d17c01`.
- **Part 2 — 3B `Policy Assisted` parity fixture inspected in Desk & API:**
  - Profile `CCP-BOQ-HF-CUTOVER`: `approval_state=Active`, `deduction_calculation_mode=Policy Assisted`, `deduction_parity_status=Passed`, `deduction_parity_detail="Checked 2 certificate(s) at 0.00 difference on every row."`, `deduction_parity_hash=20a15355ca716cbd0a39631c97e2e9f4559c01f259ffe430eb80bc35c7e3d332`, `deduction_activation_cutover=CDC-00026` (Desk form shows Policy Assisted / Passed / `CDC-00026`).
  - Cutover `CDC-00026`: `status=Applied`, `finance_verified_by=fin_e2e@example.com`, `commercial_approved_by=cm_approve_e2e@example.com`, `applied_by=cm_approve_e2e@example.com`, `reference_shadow_hash=afd07b199f2aceb3cd8bb51156c60576ebd2835550843c18b477ceb7352606bc`, `parity_hash=20a15355ca716cbd0a39631c97e2e9f4559c01f259ffe430eb80bc35c7e3d332`.
  - **Finance-frozen two-period reference shadow:** `2` periods; net payable `['109000.00', '109000.00']`, VAT Added `['14000.00', '14000.00']`, Initial Retention `['5000.00', '5000.00']`; latest period start after cutover = `True`, all schedule hashes match = `True`.
- **Expected vs observed:** `{"ipc002_prepared_draft_sequence2": true, "ipc002_period_after_ipc001": true, "opening_item_qty_value_variance_zero": true, "opening_item_values_match_ipc001": true, "wip_release_item4_3_units_1300": true, "adjustment_carried_once": true, "adjustment_summary_carry_5000": true, "period_net_1300_cumulative_188900": true, "parity_status_passed": true, "policy_assisted_mode_live": true, "cutover_applied_and_finance_verified": true, "two_period_shadow_finance_frozen": true, "two_period_shadow_parity_values": true, "desk_shows_assisted_and_cutover": true}`.
- **Console:** app errors = 0; raw entries = 39 (environmental socket.io 404s).

## Evidence files in this bundle
- `ui18_prepare_ipc002_dialog_en.png` — Desk Prepare IPC Calculation dialog for IPC-002
- `ui18_ipc002_carry_forward_workbench_en.png` — IPC-002 Draft Workbench with opening carry
- `ui18_policy_assisted_profile_en.png` — Contract Commercial Profile `CCP-BOQ-HF-CUTOVER` (Policy Assisted / Passed / cutover)
- `ui18_deduction_cutover_applied_en.png` — Contract Deduction Cutover `CDC-00026` (Applied / Finance verified / shadow)
- `evidence.json`, `console.log`, `record.md`
