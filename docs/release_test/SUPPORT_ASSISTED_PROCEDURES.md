# Support-Assisted & Governed Slice 3B / 3C Procedures

**Branch:** `feat/desk-ui-setup`  
**Governance Note:** All seven Slice 3B/3C setup procedures now expose governed Desk UI entry points gated by `enable_ipc_certification` and strict server-side role, project-scope, hash, and Segregation of Duties (SoD) checks. Assisted deduction activation and held-fund treasury pool setup remain **Finance/Commercial-governed setup operations**, not routine Site/QS self-service actions.

---

## 1. Clone Deduction Template
- **Purpose:** Copy a validated `Contract Deduction Template` rule set into a `Draft` or manual `Contract Commercial Profile`.
- **Authorized Roles:** `Contracts Manager`, `Construction Owner`, `Accounts Manager`, or `System Manager` (within project/BOQ scope).
- **Desk Entry Point:** `Contract Commercial Profile` form → `Deductions → Clone Deduction Template`.
- **Whitelisted API:** `POST construction.api.ipc_api.clone_deduction_template`
  - Arguments: `profile_name`, `template_name`.
- **Preconditions:** `enable_ipc_certification == 1`; profile cannot be both `Active` and in an assisted deduction mode (requires governed revision).
- **Verification:** Reload `Contract Commercial Profile` and inspect the populated `deduction_rules` child rows.

## 2. Record Deduction Cutover
- **Purpose:** Create a `Draft` `Contract Deduction Cutover` snapshot anchored to legacy approved certificates (`Legacy Summary` / `Booked Balances`) or an explicit manual split.
- **Authorized Roles:** `Accountant`, `Accounts Manager`, `Contracts Manager`, `Construction Owner`, or `System Manager`.
- **Desk Entry Point:** `Contract Commercial Profile` form → `Deductions → Record Deduction Cutover`.
- **Whitelisted API:** `POST construction.api.ipc_api.record_deduction_cutover`
  - Arguments: `profile_name`, `cutover_reference`, `cutover_date`, `source_mode`, optional `legacy_total`, optional `openings` (JSON array).
- **Preconditions:** `enable_ipc_certification == 1`, valid `cutover_date`, non-empty unique `cutover_reference`.
- **Verification:** Desk opens the new `Draft` `Contract Deduction Cutover` showing `recorded_by`, `schedule_hash`, and `openings`.

## 3. Verify Deduction Cutover (Finance)
- **Purpose:** Finance verification of per-rule opening balances and freezing of the two-period `Reference Shadow JSON` (required for assisted deduction modes).
- **Authorized Roles & SoD:** Explicit `Accountant` or `Accounts Manager`; caller **must differ** from `cutover.recorded_by`.
- **Desk Entry Point:** `Contract Deduction Cutover` form (`Draft`) → `Finance → Verify Deduction Cutover`.
- **Whitelisted API:** `POST construction.api.ipc_api.verify_deduction_cutover`
  - Arguments: `cutover_name`, optional `reference_shadow` (JSON list of canonical period shadows).
- **Preconditions:** `status == "Draft"`, bound profile schedule hash matches, and Reference Shadow JSON provided when profile uses assisted deduction calculation.
- **Verification:** `status` transitions to `Finance Verified` with `finance_verification_hash` and `reference_shadow_hash` populated.

## 4. Attempt Assisted Deduction Activation
- **Purpose:** Execute two-period parity check between manual verified summaries and the assisted deduction engine; activates assisted mode on 0.00 difference across every row or automatically reverts to `Manual Verified Summary` on mismatch.
- **Authorized Roles & SoD:** `Contracts Manager`, `Construction Owner`, `Accounts Manager`, or `System Manager`; caller **must differ** from `cutover.finance_verified_by`.
- **Desk Entry Point:** `Contract Commercial Profile` form (assisted mode) → `Deductions → Attempt Assisted Activation`.
- **Whitelisted API:** `POST construction.api.ipc_api.attempt_assisted_deduction_activation`
  - Arguments: `profile_name`, optional `cutover_name`, optional `reference_shadow` (JSON).
- **Preconditions:** Complete validated schedule in assisted mode, `Policy Enforced` dual attestation (when applicable), single `Finance Verified`/`Applied` cutover (or explicit `cutover_name`) with frozen reference shadow.
- **Verification:** Check alert + profile fields `deduction_parity_status == "Passed"` and `deduction_activation_cutover` populated (or inspect mismatch detail if parity failed).

## 5. Recover to Manual Mode
- **Purpose:** Revert an assisted `Contract Commercial Profile` back to `Manual Verified Summary` while preserving all previously approved certificates and audit history.
- **Authorized Roles:** `Contracts Manager`, `Construction Owner`, `Accounts Manager`, or `System Manager`.
- **Desk Entry Point:** `Contract Commercial Profile` form (assisted mode) → `Deductions → Recover to Manual Mode`.
- **Whitelisted API:** `POST construction.api.ipc_api.recover_to_manual_mode`
  - Arguments: `profile_name`, `reason`.
- **Preconditions:** Non-empty recovery `reason`.
- **Verification:** `deduction_calculation_mode == "Manual Verified Summary"` and `deduction_parity_status == "Recovered To Manual"`.

## 6. Create Held-Fund Pools
- **Purpose:** Provision `Draft Opening` `Contract Held-Fund Pool` records for every releasable deduction rule in an activated, parity-passed deduction cutover.
- **Authorized Roles:** `Accounts Manager` or `System Manager`.
- **Desk Entry Points:**
  - `Contract Held-Fund Pool` List View → `Create Held-Fund Pools`.
  - `Contract Commercial Profile` form (Active, assisted, `deduction_activation_cutover` set) → `Held Funds → Create Held-Fund Pools`.
- **Whitelisted API:** `POST construction.api.held_fund_api.create_held_fund_pools`
  - Arguments: `profile_name`, `cutover_name`, optional `opening_as_of_date`, optional `openings` (JSON list).
- **Preconditions:** `enable_ipc_certification == 1` (enforced server & UI), `Active` profile with parity-passed assisted schedule, `Applied` cutover (dialog filters `status: "Applied"`), contract currency equals company currency, `opening_as_of_date == cutover.cutover_date`.
- **Verification:** Open each created `Contract Held-Fund Pool`, run `Finance Verify Opening` (`verify_held_fund_pool`), and confirm `status == "Active"` before creating releases.

## 7. Create Held-Fund Release
- **Purpose:** Prepare a `Draft` `Contract Held-Fund Release` tranche (Cash Release, Defect Offset, or Cash Against Retention LG) against an `Active` pool using an explicit idempotency key.
- **Authorized Roles:** `QS Engineer`, `Project Manager`, `Contracts Manager`, `Construction Owner`, `Accountant`, or `Accounts Manager` (server enforces project & BOQ Header Scope Context access).
- **Desk Entry Point:** `Contract Held-Fund Pool` form (`Active`) → `Releases → Create Held-Fund Release`.
- **Whitelisted API:** `POST construction.api.held_fund_api.create_held_fund_release`
  - Arguments: `pool`, `release_reference`, `idempotency_key`, `release_trigger`, `tranche_reference`, `tranche_number`, `settlement_path`, `release_amount`, `cash_amount`, `offset_amount`, `eligibility_date`, `eligibility_reference`, `posting_date`, `evidence_reference`, `evidence_date`, conditional required accounts/guarantee (`bank_account` for Cash Release / Cash Against Retention LG / positive cash split, `offset_expense_account` for Defect Offset, `retention_guarantee` for Cash Against Retention LG), plus optional `supporting_evidence`, `notes`.
- **Preconditions:** `enable_ipc_certification == 1` (enforced server & UI), pool is `Active`, positive `release_amount`, valid cash/offset split, unique `idempotency_key`.
- **Verification:** Created `Contract Held-Fund Release` opens in `Draft` ready for Finance verification (`Finance Verify`), separate Commercial approval (`Commercial Approve & Reserve`), settlement (`Post Settlement`), and (where `Cash Against Retention LG` applies) PR #15 cover retirement (`Retire Settled LG Cover`).
