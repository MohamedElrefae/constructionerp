# UI-08 — Opening baseline `IPC-000`, external reconciliation tie, Finance verify/edit/re-verify, Opening Locked & invoice-link refusal

**Status:** PASS

- **Acting users / roles:** `cm_prep_e2e@example.com` (Commercial preparer — create/edit Draft), `fin_e2e@example.com` (Accountant/Accounts Manager — Verify Finance), `cm_approve_e2e@example.com` (Construction Owner/Contracts Manager — Opening Locked).
- **Created opening baseline via Desk:** BOQ Header `BOQ-E2E-SA` → `Create Opening IPC-000` → `IPC-BOQ-E2E-SA-00129` (`is_opening_baseline=1`, `sequence_no=0`, `invoicing_status=Not Applicable (Opening)`).
- **External reconciliation tie:** entered `opening_external_invoiced_total = 50000`, `opening_external_collected_total = 30000` via Desk Save + reload; server auto-computed `opening_external_ar_balance = 20000.0`.
- **Finance verified:** `finance_verified_by = fin_e2e@example.com`, `finance_verified_on = 2026-12-20 19:17:20.156856`. (Opening IPC-000 verification uses `finance_verified_by` + `finance_verified_on`; no hash is expected on the opening path.)
- **Lock without reference blocked:** Commercial `Opening Locked` attempt refused (UI and server) — `Opening external reconciliation reference is required before locking IPC-000.`
- **Desk Save after Finance Verify (Draft edit):** editing `opening_external_reconciliation_ref` to `EXT-REC-2026-001` and clicking Save succeeded (no error) and automatically cleared both Finance stamps (`finance_verified_by=None`, `finance_verified_on=None`) while retaining AR balance `20000.0`.
- **Finance re-verified:** `finance_verified_by = fin_e2e@example.com`, `finance_verified_on = 2026-12-20 19:18:24.196262`.
- **Opening Locked:** final status `Opening Locked`, `invoicing_status = Not Applicable (Opening)`, `commercial_approver = cm_approve_e2e@example.com`, `approved_snapshot_sha256 = 2019cf718b4b79a37844c81e4ce76cddc138e5124cf4c5c1a35705a8547de7b3`, closing balances snapshotted.
- **Invoice-link refusal:** `get_invoiceable_ipc_certificates` returned 0 rows (IPC-000 not offered); `get_ipc_invoice_summary_payload` refused — `DEC-11 violation: Opening baseline IPC-000 ('IPC-BOQ-E2E-SA-00129') can never be invoiced.`
- **Expected vs observed:** all expected checks true (`evidence.json`).
- **Console:** app errors = 3, all from the intentional lock-without-reference refusal (HTTP 417 + Frappe API traceback on the denied RPC); raw captured entries = 69 (the remainder are environmental socket.io 404s).

## Evidence files in this bundle
- `ui08_create_opening_dialog_en.png` — Desk Create Opening IPC-000 dialog
- `ui08_opening_external_tie_en.png` — Draft IPC-000 after external tie Save/reload with AR balance
- `ui08_finance_verified_en.png` — Finance verification stamped
- `ui08_lock_without_ref_blocked_en.png` — Opening Locked blocked without reconciliation reference
- `ui08_desk_save_clears_finance_en.png` — Desk Save after verify succeeded and cleared Finance stamp
- `ui08_finance_reverified_en.png` — Finance re-verified
- `ui08_opening_locked_en.png` — Opening Locked terminal form
- `evidence.json`, `console.log`, `record.md`
