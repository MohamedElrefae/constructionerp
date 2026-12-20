# PR #23 Step 5 — Offline / static gates independent verification

**Commit under test:** `9cb721acf1385030eb003f195c2eced1b07ca183` (`origin/develop`, PR #23 merge)
**Artifact directory:** `/tmp/opencode/verify23-artifacts/gates/`

## Environment / layout

- Clean clone: `/tmp/opencode/verify23-gates/apps/construction` (`git checkout --detach 9cb721ac...`, clean working tree).
- Sibling vendor trees (read-only):
  - `apps/frappe` = local shallow clone of `/home/mohamed/frappe-bench/apps/frappe` at `314dec450f578db4f4cd1987b152563648b32010`
  - `apps/erpnext` = local shallow clone of `/home/mohamed/frappe-bench/apps/erpnext` at `316a03a7b660b672b40f23c75c920128a924669e`
- Python: `/home/mohamed/frappe-bench/env/bin/python` / `python3` = `Python 3.14.5` (pytest `9.0.3`)
- Node: `v24.15.0`; pre-commit `4.6.0`; uid `1000` (mohamed)
- **Symlink note:** The first pytest attempt used symlinks for siblings and failed `test_supported_vendor_profiles_deny_unknown_and_mixed_combinations` because `execution_tree_access._read_regular_source` calls `Path.resolve().relative_to(root)` and rejects a resolved path outside the canonical root (`A source file escapes its canonical app root.`). Log preserved as `pytest-offline-symlink-attempt.log`; all gate runs below use real sibling checkouts.
- Isolated check: separate clean clone at `/tmp/opencode/verify23-gates/isolated/construction` with no `frappe`/`erpnext` in its parent or grandparent.

## Results table

| # | Gate | Exact command | Exit | Observed result | Raw log |
|---:|---|---|---:|---|---|
| 1 | Offline Python suite (`apps/` layout) | `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 /home/mohamed/frappe-bench/env/bin/python -m pytest -q tests_offline` | `0` | **977 passed, 107 subtests passed** in 24.20s | `pytest-offline.log` |
| 2 | Offline Python suite (isolated, no siblings) | same, from isolated clone | `1` | **3 failed, 973 passed, 1 skipped, 107 subtests passed** in 25.53s | `pytest-isolated-worktree-check.log` |
| 3 | Non-browser JS suite (`apps/` layout) | `node --test $(ls *.js \| grep -v "^test_browser_scope\.js$" \| grep -v "^test_print_settings_properties\.js$")` from `construction/tests` | `0` | **231 tests: 231 passed, 0 failed, 0 skipped**, 13 suites | `js-non-browser.log` |
| 4 | Print property tests | `NODE_PATH=/home/mohamed/frappe-bench/apps/construction/construction/tests/node_modules node --test test_print_settings_properties.js` | `0` | **35 tests: 35 passed, 0 failed, 0 skipped**, 9 suites (fast-check 3.23.2) | `js-print-properties.log` |
| 5 | Localization gate (`--ci-source-only`) | `GITHUB_ACTIONS=true /home/mohamed/frappe-bench/env/bin/python scripts/check_localization_gates.py --ci-source-only` | `0` | `errors=0`; `checked={"construction/locale/ar.po": 3728, "csv_rows": 4337, "extract": {"files": 524, "json_labels": 89, "missing": 0, "wrapped": 3365}, "raw_text": {"files": 7, "missing": 0, "texts": 2}}` | `localization-gate.log` |
| 6a | Scope metadata linter | `python3 scripts/lint_scope_metadata.py` | `0` | `PASS: no scope-dimension field has in_standard_filter=1 (67 DocTypes checked).` | `static-gates.log` |
| 6b | Schema drift checker | `python3 scripts/schema_drift_checker.py` | `0` | `Schema facts match live DocType JSON.`; `Schema-owning DocTypes: 69`; `Override-only folders: 1` | `static-gates.log` |
| 6c | Translation writes linter | `python3 scripts/lint_translation_writes.py` | `0` | `Translation write lint PASSED` | `static-gates.log` |
| 6d | AI context check | `python3 scripts/ai_context_check.py` | `0` | **Checks passed: 12 / Checks failed: 0 / ALL CHECKS PASSED**; JS check: 19 files, 231 passed, 0 failed, `test_print_settings_properties.js` deferred (fast-check not local) | `static-gates.log` |
| 6e | Pre-commit | `pre-commit run --all-files` | `0` | All 13 hooks `Passed` (trailing-whitespace, merge-conflict, ast, json, toml, yaml, debug-statements, ruff import-sorter, ruff linter, ruff formatter, prettier, eslint, lint-scope-metadata) | `static-gates.log` |
| 6f | Whitespace check | `git diff --check` | `0` | Clean (no output); clone working tree still clean after all gates | `static-gates.log` |

## Exact 3 isolated-worktree offline failures

From `pytest-isolated-worktree-check.log` (no sibling `frappe`/`erpnext`):

1. `tests_offline/test_execution_tree_access_rules.py::test_supported_vendor_profiles_deny_unknown_and_mixed_combinations`
   - Reason: `execution_tree_access_under_test.UnsupportedProfile: A canonical source file is missing or not regular.`
   - Triggered reading `ROOT.parent / "erpnext" / "erpnext" / "stock/doctype/company_restriction/company_restriction.py"` through `_resolve_vendor_profile(..., roots={"frappe": ROOT.parent/"frappe"/"frappe", "erpnext": ROOT.parent/"erpnext"/"erpnext"})`; absent sibling trees fail closed.
2. `tests_offline/test_execution_tree_access_rules.py::test_company_restriction_handler_source_is_bound_and_drift_denied`
   - Reason: `AssertionError: assert False` on `vendor_source.is_file()` where `vendor_source = ROOT.parent / "erpnext" / "erpnext" / "stock/doctype/company_restriction/company_restriction.py"`.
3. `tests_offline/test_fd21_reporting_cutover_offline.py::test_reporting_export_sql_projections_match_real_schema`
   - Reason: `AssertionError: GL Entry` (`assert 'GL Entry' in schemas`).
   - `_load_schema_fields()` only loads vendor DocType JSONs from existing sibling roots `ROOT.parent/"erpnext"/"erpnext"/{"accounts","projects"}/"doctype"` and `ROOT.parent/"frappe"/"frappe"/"core"/"doctype"`; with siblings absent those bases do not exist, so vendor DocTypes such as `GL Entry` are missing from `schemas`.

Also observed in the isolated run: **1 skipped** — `tests_offline/test_ipc_slice_3a_settlement_offline.py::test_native_ledger_field_projections_match_installed_vendor_schema` skips with `ERPNext vendor checkout is not available` when the sibling ERPNext tree is absent. In the `apps/` layout it runs and passes (hence 977 passed there).

## JS skip split

- `apps/` layout: **231 passed / 0 skipped / 0 failed** (`js-non-browser.log`), matching the independent verifier.
- Earlier-author split reproduced: isolated clone with `F44_PINNED_VENDOR_ROOT=/tmp/opencode/verify23-gates/apps` and no sibling Frappe dispatcher -> **226 passed / 5 skipped / 0 failed** (`js-non-browser-isolated-with-vendor-root.log`).
- The 5 skips are the `script_manager.js` dispatcher-probe tests in `test_timesheet_designation_client.js` that skip when `qualifiedDispatcherSource()` cannot find a candidate whose SHA-256 matches `e7204be9...` (`F44_PINNED_SCRIPT_MANAGER` or sibling `apps/frappe/frappe/public/js/frappe/form/script_manager.js`). `F44_PINNED_VENDOR_ROOT` does not satisfy this lookup.
- Full per-test analysis, including the 1 root-only skip and the 6 `F44_VENDOR_HERMETIC_CHILD`-only skips in `test_boq_native_query_client.js`, is in `js-skip-analysis.md`.

## `ar.po` 3,729 raw `msgid` lines vs 3,728 gate catalog count

- `grep -c '^msgid ' construction/locale/ar.po` / line scan = **3,729** raw `msgid` blocks (`SHA256 33f06c6da57c01d74ca30ceb177174af2bf85f7fad2320f244dc82aca992eee3`, matching `CURRENT_SOURCE_PINS`).
- Gate script `parse_po_file()` returns **3,728** entries (`errors=0`), because line 6 is the PO header `msgid ""` followed by `msgstr ""` and metadata; `parse_po_file` drops empty-msgid entries via `[e for e in entries if e["msgid"]]`.
- The other `msgid ""` at line 1034 is **not** a second empty entry: it is a multi-line msgid whose continuation is `"Warning: The following color pairs have contrast ratios below WCAG AA standard (4.5:1):\n"...`, so it parses to one real non-empty catalog entry.
- Net difference: 3,729 raw lines - 1 header = 3,728 catalog entries. Evidence: `ar-po-msgid-count.log`.

## Cleanup

Disposable checkout `/tmp/opencode/verify23-gates` was removed after saving every raw log and analysis; `/tmp/opencode/verify23-artifacts/gates/` retained intact. No file under `/home/mohamed/frappe-bench/apps/*` or the `v16.localhost` site was modified.
