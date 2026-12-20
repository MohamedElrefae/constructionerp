# UI-01 — Construction Settings, Project Manual method, Working Context & disabled-flag refusal

**Status:** PASS

- **Site:** `http://verify5app.localhost:18223` (isolated 5-app disposable bench `/tmp/opencode/verify23-bench`)
- **Acting users / roles:** Administrator (System Manager); cm_prep_e2e@example.com (Contracts Manager, Projects User); fin_e2e@example.com (Accountant, Accounts Manager, Accounts User, Projects User)
- **Environment note:** Browser console recorded only environmental `socket.io` polling 404s because the disposable web server on :18223 has no nginx `/socket.io` proxy; application console errors = 0. Seeded fixture repair applied before row: `User Scope Context.cost_center` cleared to match seed manifest scope (the UI ScopeContext validates projects against Cost Center lft/rgt which non-Accounts roles cannot read in link queries); `BOQ Header.cost_center` populated to project cost center (Main - ZFR / Main - _TC). This is site data only; no app files touched.

## Verified
- **Flags observed (initial & restored):** `enable_stage_plan_revisions=1`, `enable_progress_measurement_ledger=1`, `enable_ipc_certification=1`, `enable_project_locations=1`, `enable_scope_context=1`, `enable_option_b_report_access_bypass=0`.
- **Project `PROJ-0001`:** `percent_complete_method = "Manual"`; company `ZZ-FD11-REH Contracting (SYNTHETIC)`; customer `ZZ-FD11-REH Employer Authority (SYNTHETIC)`.
- **Working Context selector:** topbar shows company `ZZ-FD11-REH Contracting (SYNTHETIC)`; after selecting project via topbar dropdown: `ZZ-FD11-REH Contracting (SYNTHETIC) | › | Cost Center | › | ZZ-FD11-REH Delta Villas Phase 2 (SYNTHETIC)`; client scope `{"company": "ZZ-FD11-REH Contracting (SYNTHETIC)", "cost_center": null, "project": "PROJ-0001", "department": null}`.
- **Disabled-flag negative check (via Desk Save + reload):** `enable_ipc_certification=0` persisted. BOQ Header `BOQ-E2E-SA` showed no `Prepare IPC Calculation` / `Create Opening IPC-000` buttons (fail-closed). Server refused prepare (`Enable IPC Certification in Construction Settings before preparing IPCs. | frappe.exceptions.ValidationError: Enable IPC Certification in Construction Settings before preparing IPCs.`), activate profile (`Enable IPC Certification in Construction Settings before activating a Contract Commercial Profile. | frappe.exceptions.ValidationError: Enable IPC Certification in Construction Settings before activating a Contract Commercial Profile.`), create opening (`Enable IPC Certification in Construction Settings before creating IPCs. | frappe.exceptions.ValidationError: Enable IPC Certification in Construction Settings before creating IPCs.`). Counts before/after identical: `{"IPC Calculation": 0, "IPC Contract Certificate": 0, "Contract Commercial Profile": 4, "Progress Measurement": 0}`; nothing created.
- **Restored:** `enable_ipc_certification=1` saved/reloaded via Desk; all required flags match expected. App console errors: 0 (raw 66 environmental socket.io 404 console entries).

## Evidence files in this bundle
- `ui01_settings_flags_enabled_en.png` — Construction Settings flags (EN, Desk)
- `ui01_project_manual_en.png` — Project PROJ-0001 Manual percent complete method (EN, Desk)
- `ui01_flag_disabled_reloaded_en.png` — IPC flag disabled after Desk Save + reload
- `ui01_disabled_prepare_hidden_en.png` — BOQ Header `BOQ-E2E-SA` without Prepare IPC action while flag disabled
- `ui01_settings_flags_restored_en.png`, `ui01_flags_all_restored_en.png` — restored flags after reload
- `ui01_working_context_en.png` — Working Context selector with company/project
- `evidence.json` — redacted flags, counts, refusal messages, expected-vs-observed
- `console.log` — raw browser console entries captured
- `record.md` — this record
