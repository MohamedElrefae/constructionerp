# DB integration results — verify5app.localhost (db-5app)

- Site: `verify5app.localhost`
- Bench: `/tmp/opencode/verify23-bench`
- Installed apps: `frappe, erpnext, erpnext_egypt_compliance, construction, eta_simulator`
- All commands were executed with `bench --site ... run-tests --module ...`; each log contains the complete raw console output and `exit_code:` line.

| Suite | Expected | Observed | Exit code | Log filename | Env |
|---|---:|---:|---:|---|---|
| `construction.tests.test_ipc_slice_2a` | 9 | 9 | 0 | `test_ipc_slice_2a.log` | `none` |
| `construction.tests.test_ipc_slice_2b` | 5 | 5 | 0 | `test_ipc_slice_2b.log` | `none` |
| `construction.tests.test_ipc_slice_2c` | 6 | 6 | 0 | `test_ipc_slice_2c.log` | `none` |
| `construction.tests.test_ipc_slice_2d` | 7 | 7 | 0 | `test_ipc_slice_2d.log` | `none` |
| `construction.tests.test_fd21_integration` | 51 | 51 | 0 | `test_fd21_integration.log` | `FD21_RUN_INTEGRATION=1` |
| `construction.tests.test_fd21_concurrency` | 5 | 5 | 0 | `test_fd21_concurrency.log` | `FD21_RUN_CONCURRENCY=1` |
| `construction.tests.test_ipc_slice_3c_live` | 4 | 4 | 0 | `test_ipc_slice_3c_live.log` | `RUN_LIVE_HELD_FUND_RACE=1 HELD_FUND_LIVE_PROFILE=CCP-BOQ-HF-CUTOVER HELD_FUND_LIVE_CUTOVER=CDC-00026` |
| `construction.tests.test_ipc_slice_3c_stage2_live` | 5 | 5 | 0 | `test_ipc_slice_3c_stage2_live.log` | `RUN_LIVE_SLICE3C_STAGE2=1 RUN_LIVE_STAGE2_RACE=1` |
| `construction.tests.test_ipc_active_lock_unique_index_db` | 4 | 4 | 0 | `test_ipc_active_lock_unique_index_db.log` | `IPC_LOCK_INDEX_DB_REGRESSION=1 IPC_LOCK_INDEX_DISPOSABLE_SITE=<site>` |
| **Total** | **96** | **96** | — | — | — |

**Reconciliation: 96 expected = 96; 96 observed; suite exit codes 0 and OK lines: PASS.**

Formula: 9 + 5 + 6 + 7 + 51 + 5 + 4 + 5 + 4 = 96.

## Additional Step 1 / Step 3 evidence (same directory)
- `migrate-1.log`, `migrate-2.log` — full double-migrate raw logs + exit codes (both 0).
- `post-migrate-assertions.txt` — raw SHOW INDEX / print formats / installed_apps registry output.
- `duplicate-lock-proof.txt` — app-layer `DEC-01 violation` refusal + raw MariaDB 1062 on `uq_si_active_ipc_lock`.
- `regime-bc-rehearsal.txt` — Regime C 14% and Regime B 5.04% live synthetic rehearsal outputs with `mismatch_count = 0`.
