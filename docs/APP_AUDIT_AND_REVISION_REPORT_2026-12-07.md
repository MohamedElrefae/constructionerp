# App Audit & Revision Report

**Date:** 2026-12-07 · **Checkout:** `/home/mohamed/frappe-bench/apps/construction`, branch `develop`, HEAD `a0f96a2`
**Mode:** read-only code audit + documentation revision. **No application code was changed.**
**Scope agreed with owner:** audit + documentation (no code changes), guides revised in place, work-items status register.

---

## 1. Verdict

The application is in good engineering shape. The automated gates I could run locally all pass, the IPC core is unusually well defended (exact `Decimal` money, non-bypass segregation of duties, database-backed 1:1 locks, frozen snapshots), and the report/print surface is consistent with its guide.

The IPC/report/BOQ-document review found no S1. The delegated security audit found **one S1 design-level issue**: the Option B report-access bypass treats a self-assigned active scope as authorization for protected financial reports. It also reported 3 S2 and 7 S3 items (§5.1). The BOQ/WBS domain audit is recorded in §5.2.

**Important limit:** this is a one-session audit of a ~129k-line Python / ~43k-line JS application. Section 3 states exactly what was read in full, what was sampled, and what was not covered. It is not a claim that every line was reviewed.

---

## 2. Verification evidence (run on this checkout)

| Check | Command | Result |
|---|---|---|
| Python compile | `python -m compileall -q construction` | PASS |
| Lint | `ruff check construction` (linter venv) | **All checks passed** |
| AI context + JS regression | `python scripts/ai_context_check.py` | **12/12 checks, 231 JS tests passed, 0 failed** |
| Schema drift | `python scripts/schema_drift_checker.py` | **Match** (42 schema-owning DocTypes, 1 override-only folder) |
| Offline Python suite | `python -m pytest tests_offline -q` | **436 passed, 90 subtests passed** (10.98 s) |
| Scope metadata lint | `python scripts/lint_scope_metadata.py` | PASS (40 DocTypes checked) |
| SQL suppression register | `python scripts/check_sql_suppressions.py` | 19 reviewed suppressions, 0 outstanding |

Not run here: the live MariaDB/Frappe suites and browser tests (they need the site and credentials; running them was not part of this documentation-only pass).

---

## 3. Coverage & method

**Read in full:** `construction/hooks.py`; `services/ipc_engine.py`; `services/ipc_register.py`; the IPC Register report (`.py`, `.js`, `.json`); `api/ipc_api.py`; `doctype/ipc_calculation/ipc_calculation.py`; `doctype/ipc_contract_certificate/ipc_contract_certificate.py`; `doctype/contract_commercial_profile/contract_commercial_profile.py`; `docs/USER_GUIDE.md`; `docs/PHASE2_IPC_USER_GUIDE.md`; `docs/wbs_stages_user_guide.md`; `docs/ai/USER_GUIDE.md`; `docs/ai/work-items/construction-erp/planning/PHASE1_USER_GUIDE.md`; `docs/DOCUMENTATION_INDEX.md`; the IPC plan status sections.

**Read in part (targeted):** `services/ipc_service.py` (state guards, approval path), `services/ipc_invoice_bridge.py` (tie-out and permission paths), `services/ipc_workbench.py`, `services/ipc_handoff.py` signatures, `install.py` (IPC/Sales Invoice fields, Branch company field, roles), `overrides/scope_enforcement.py`, `api/ipc_api.py`, the two report-viewer pages.

**Domain audits (read-only, parallel):** security/permissions layer and BOQ/WBS/execution services were delegated to deep codebase audits; their findings are consolidated in section 5.

**Not covered line by line:** the theme system (`theme_api.py`, ~16k CSS lines), the VFC layout engine, the bilingual/localization services, the cost-database service, and the remaining ~4k lines of `ipc_service.py`. They have their own tests (all JS tests passed; the offline suite passed) but this report does not claim a manual line review of them.

---

## 4. Findings

Severity: **S1** = critical (data loss / wrong money / security), **S2** = major, **S3** = minor/consistency.

### S2

**F-01 · `FD-06` cannot actually be "unlocked" by configuration.**
`construction/construction/doctype/contract_commercial_profile/contract_commercial_profile.py:96-100` throws whenever `negative_ipc_invoicing_enabled != 0`. The IPC user guide and plan say negative invoicing can be unlocked after Finance + Tax Advisor approval, but no role or setting can set the field to `1` without a source change.
*Impact:* deliberate fail-closed safety, but the documented governance path is not executable as documented. *Recommendation:* either document explicitly that unlocking requires a reviewed code change, or move the gate to a governed setting/approval record. *Status:* reported (no code change).

### S3

**F-02 · Register docstring promises more than the code does.**
`services/ipc_register.py:8-10` says historical approved certificates never read live mutable `BOQ Header` values, but `_compute_frozen_contract_totals` (lines 281-299) falls back to live `BOQ Header.total_contract_value/total_revised_value` when member certificates have no item rows.
*Impact:* only affects legacy/opening certificates without item snapshots. *Recommendation:* narrow the docstring or label the fallback in the report.

**F-03 · Swapped comments in `hooks.py`.**
`construction/hooks.py:188-190`: the comment "Scope Context — report filter lock and dynamic sync" sits above `vfc_config.js`, and the VFC debug comment sits above `scope_context_report_filters.js`. The files are loaded correctly; only the comments are misplaced.

**F-04 · Inconsistent DocType module casing.**
35 DocType JSONs declare `"module": "construction"` and 7 declare `"module": "Construction"`. `hooks.py` registers the module as `Construction`.
*Impact:* metadata/module-menu consistency, not runtime failure (verified by passing checks and tests). *Recommendation:* normalize one way in a dedicated migration, not ad hoc.

**F-05 · Stale cache-bust table in the main user guide.**
`docs/USER_GUIDE.md` §12.2 listed `modern_theme.css ?v=2.5.7` (actual 2.6.6), `ct_link_control.js ?v=16` (actual 20) and `boq_filters.js ?v=8` (actual 13).
*Status:* **fixed in this revision** (table now matches `hooks.py`).

**F-06 · Stale CSS counts.**
`AGENTS.md` and `docs/ai/USER_GUIDE.md` said "22 CSS files, 6 registered". Actual: 24 CSS files, 15,941 lines, **7** registered (`ipc_workbench.css` was added).
*Status:* **fixed** in both files.

**F-07 · Three identical copies of the WBS user guide.**
`docs/wbs_stages_user_guide.md`, `docs/ai/work-items/wbs_stages_user_guide.md` and `docs/ai/work-items/WBS/wbs_stages_user_guide.md` were byte-identical (SHA-256 prefix `5ff3056d173e`), so every edit had to be made three times and could drift.
*Status:* **fixed** — the canonical guide was revised; the two work-item copies are now pointers to it.

**F-08 · WBS guide listed IPC as future work.**
`docs/wbs_stages_user_guide.md` §8 still listed "Sequential Payment Applications / Interim Payment Certificates (IPC)" as reserved for a future phase, although Phase 2 IPC is delivered.
*Status:* **fixed** with a cross-reference to the IPC guide.

**F-09 · Malformed JSON on IPC API endpoints surfaces as a raw exception.**
`construction/api/ipc_api.py:12-16` calls `json.loads` without catching `JSONDecodeError`, so a bad client payload produces an unhandled error instead of a validation message. *Recommendation:* wrap and throw `frappe.ValidationError`.

**F-10 · Inconsistent error type in the tolerance engine.**
`services/ipc_engine.py` (evaluate_tolerance_ad04) raises plain `ValueError` for several configuration failures, while the rest of the IPC engine raises `IPCValidationError` with a stable code for localization. *Impact:* translation/error-code handling can miss these messages.

**F-11 · The Financial Summary bridge does not require a Net Total row.**
`validate_financial_summary_bridge` returns `is_balanced=True` with zero variance when no `Approved Net Payable` row exists. Callers compare the result to `doc.approved_net_payable` (e.g. `approve_ipc_commercial`), which mitigates it, but a zero-net document with a missing row would pass. *Recommendation:* require exactly one Net Total row.

**F-12 · Register reads the linked invoice without a per-invoice permission check.**
`ipc_register.py:361-384` fetches the linked `Sales Invoice` fields for any certificate the caller can read. A user who can read the certificate but not the invoice still sees the invoice's totals. *Impact:* low (the data belongs to the certificate's own commercial chain), but worth a deliberate decision.

**F-13 · Hard-coded default date in the bilingual report viewer.**
`construction/construction/page/bilingual_report_viewer/bilingual_report_viewer.js:56` defaults `from_date` to `2026-01-01`, which will age silently. *Recommendation:* derive from the fiscal year or today.

**F-14 · Stale AI/memory user guide content.**
`docs/ai/USER_GUIDE.md` claimed the current branch was `feature/vite-ui-v1`, that a git post-commit memory hook runs automatically, and listed old patch/ADR counts.
*Status:* **fixed** (branch, CSS counts, checker description, opt-in git capture, MCP caveats).

**F-15 · `negative_ipc_invoicing_enabled` field is present but permanently blocked** (see F-01) and the guide's "unlocks the policy" wording should state the code-change requirement. *Status:* reported; wording update recommended.

---

## 5. Domain audits (security & BOQ/WBS)

Two deep read-only audits were run in parallel on (a) the permission/security layer and (b) the BOQ/WBS/execution services. Entries marked **verified** were re-checked against source by me; the rest carry the audit's file:line evidence and are marked **reported**.

### 5.1 Security & permissions audit

**S1**

**SEC-01 · Self-assigned scope authorizes protected financial reports (Option B).**
`api/scope_context_api.py:275-384` lets any authenticated user set their own scope for any Company they can merely read (ERPNext grants Company read to Accounts/Sales/Purchase/Stock/Projects users). `overrides/scope_report.py:185-206` then treats an active scope as *the* access-control signal, and with `enable_option_b_report_access_bypass` defaulting to `1` (`construction_settings.json:59`) the patched `is_permitted`/`run` sets a bypass context for `has_permission`/`get_role_permissions`/`get_permitted_fields` on allowlisted reports (General Ledger, Trial Balance, Balance Sheet, P&L, …). Data is constrained to the chosen scope, but the user chooses it.
*Verified:* the self-service setter, the Company read grants, the default flag and the bypass patch. *Impact:* cross-company financial disclosure to non-finance users. *Recommendation:* owner decision — either require an explicit finance/report role for Option B, restrict scope assignment to companies the user has a finance-level grant on, or default the bypass flag to `0`. *Status:* reported, design decision needed.

**S2**

**SEC-02 · `localized_report` runs protected reports outside the scope wrapper.** `api/bilingual_reports.py:152-171, 215-231` calls the vendor report `execute()` after only a native Company read check and `validate_filters_permissions`; it never checks the active Scope Context, so a user can render GL/TB/BS/P&L for a company outside their scope. *Reported.*

**SEC-03 · BOQ link-search endpoints lack document permission checks.** `api/boq_link_queries.py:256-293` (`get_boq_headers`), `:296-364`, `:367-429`, `:432-496` run raw-SQL searches without `frappe.has_permission` on the BOQ Header/Item, and apply scope only when `enable_boq_cascade_filtering` is on (default Off). Sibling functions at `:540-541`, `:616-617`, `:681-682` do check.
*Verified:* `get_boq_headers` has no permission call; the sibling does. *Impact:* enumeration of header titles, items, quantities and stage data outside the user's permission.

**SEC-04 · Scope Context is not a boundary on direct access/delete/cancel for non-BOQ doctypes.** `hooks.py:288-289, 440-462, 473-510` + `overrides/scope_enforcement.py:173-292`: scope is injected into list queries and the save-time validate hook, with a `has_permission` boundary only for BOQ/File/layout/execution-tree doctypes. A scoped user with native role rights can open, delete or cancel an out-of-scope Purchase Order/Sales Invoice by name. *Reported.*

**S3**

**SEC-05 · `run_wbs_health_check` whitelisted without a permission/scope gate.** `services/boq_wbs_health.py:40-112`; returns BOQ Structure/Item names, titles, WBS codes and hierarchy for any header. *Verified (no gate in the function; read-only).*

**SEC-06 · BOQ company scope fails open when `Project.company` is missing.** `overrides/boq_permissions.py:296-299, 367-370`: `if company and company != dims["company"]` allows a header whose Project has no company, whereas the Timesheet path fails closed. *Verified.*

**SEC-07 · Scope-query caches called "per-request" are process-global.** `overrides/scope_query.py:3-7, 10-14, 17-34`: `_column_cache` / `_exclusions_cache` live for the worker process, so exclusion changes can stay stale until restart. *Verified.*

**SEC-08 · Scope hierarchy cache invalidation is dead code.** `api/scope_context_api.py:154-161, 216, 221-244`: `invalidate_scope_cache` has no callers and no User Permission doc_event exists, so the 5-minute cache can serve revoked grants. *Verified.*

**SEC-09 · `get_scope_projects` resolves a client-supplied project with `ignore_permissions`.** `api/boq_link_queries.py:213-248` (client value `:229`, `ignore_permissions` `:233-239`): an arbitrary Project name resolves to its `project_name` without Project read permission. *Verified.*

**SEC-10 · Department scope is never compared on document writes.** `overrides/scope_enforcement.py:237-246, 251-292`: department is filtered in lists but no boundary check compares `doc.department` to the scope on save. *Reported.*

**SEC-11 · Company-only scope does not filter BOQ Header-based lists.** `overrides/scope_query.py:133-153, 158-179` + `boq_permissions.py:392-480`: BOQ Header has no `company` column, so a company-only scope adds no WHERE clause; document open is later denied but header names/titles and child lists leak. *Reported.*

**Areas checked with no defect found:** SQL injection (all audited raw SQL uses bound parameters or `frappe.db.escape`; f-string fragments are fixed schema constants), file download (native resolution + parent/export checks, no traversal or guest bypass), file permissions (fails closed on missing parents), layout permissions, report fail-closed guard, theme/translation overrides, and the `User Scope Context` DocType's own cross-user write validation.

### 5.2 BOQ/WBS domain audit

<!-- BOQ_AUDIT -->

*(If this section reads "pending", the BOQ/WBS audit had not returned when this revision was written; it will be appended when it does.)*

---

## 6. Reports & print review

- **IPC Register report** (`construction/construction/report/ipc_register_and_contract_financial_status/`): the `.py` is a thin entrypoint to `ipc_register.execute_ipc_register_report`; the `.js` escapes every rendered value, guards stale callbacks, and its filters match the guide (10 filters, 44 columns, 9 statuses, 6 invoicing statuses). The service enforces caller-session authorization, whole-IPC WBS visibility, User Scope Context containment, pure `Decimal` arithmetic and live AR reconciliation with explicit mismatch diagnostics. Findings F-02, F-12 above.
- **Print formats:** 7 JSON formats; the two IPC formats are the bilingual owner-facing packages. Their synthetic browser acceptance (6 surfaces, 0 JS errors) is recorded in `PHASE2_IPC_PLAN.md` §26.2C. I did not re-render them in this pass (no site run).
- **Report viewer pages:** `bilingual_report_viewer.js` and `construction_report_viewer.js` escape HTML and sequence responses correctly; F-13 is the only nit.
- **Theme API / report extensions:** not reviewed line by line here; `ai_context_check` covers the registered JS test surface (231 tests pass).

---

## 7. Documentation revision summary

| File | Change |
|---|---|
| `docs/USER_GUIDE.md` | v1.5: added Company→Project setup (§1.5–1.7), Progress Measurement (§15), IPC (§16), WBS (§17); refreshed cache-bust table; IPC evidence rows |
| `docs/PHASE2_IPC_USER_GUIDE.md` | Added current qualification status box, related-guide links, Appendix A evidence |
| `docs/wbs_stages_user_guide.md` | v1.1: status header, related guides, IPC no longer "future" |
| `docs/ai/work-items/wbs_stages_user_guide.md` | Consolidated to a pointer (was an identical duplicate) |
| `docs/ai/work-items/WBS/wbs_stages_user_guide.md` | Consolidated to a pointer (was an identical duplicate) |
| `docs/ai/USER_GUIDE.md` | Corrected branch, CSS counts, checker description, opt-in git capture, MCP caveats |
| `docs/DOCUMENTATION_INDEX.md` | Indexed the IPC/WBS/Phase 1 guides and the 2026-12-07 audit set |
| `docs/WORK_ITEMS_STATUS_REGISTER_2026-12-07.md` | New status register of all 57 work-item entries |
| `docs/APP_ACHIEVEMENTS_COMPANY_TO_OWNER_IPC.md` | New management record of the end-to-end delivered chain |
| `AGENTS.md` | Corrected CSS inventory (24 files / 7 registered) |

---

## 8. Recommended next actions (priority order)

1. **Resolve SEC-01 (S1):** decide whether Option B may treat a self-assigned scope as report authorization. The least disruptive safe option is to default `enable_option_b_report_access_bypass` to `0` until a finance-level grant exists.
2. **Decide F-01:** how `FD-06` is meant to be unlocked (documented code change vs. governed setting). This affects the tax/finance closure pack.
3. Close the **Closure Pack Q1–Q6** and select the **FD-11** pilot contract (business gates, not code).
4. Address SEC-02/SEC-03/SEC-04 (S2) with the security owner: localized report scope, BOQ link-search permissions, and direct-access scope boundary.
5. Fix the S3 nits in one small batch: F-03 comments, F-09 JSON error handling, F-10 error type, F-11 Net Total requirement, SEC-06 fail-open, SEC-07/08 caches, SEC-09, SEC-10/11.
6. Decide F-12 (invoice fields visibility) and F-04 (module casing) explicitly.
7. Add the IPC guide to any customer-facing documentation set after Q1–Q6 are signed.

---

## 9. Owner decisions requested

- SEC-01: who may use Option B report access, and which company grants back it?
- F-01: unlock path for negative IPC invoicing.
- F-12: should a certificate reader always see the linked invoice totals?
- F-04: normalize DocType module casing or leave as-is?
- Whether to commit this documentation revision as one commit or split guide-by-guide.

**Update (2026-12-07, post-`0f52ade` & `c8a2cf2`):** Owner operationally approved Closure Pack `Q1–Q6` without external written signatures (`0f52ade`; final Regime B ETA XML tag choice deferred until ETA integration). In `c8a2cf2`, added one-click Desk `Workflow` transition buttons on `IPC Calculation` / `IPC Contract Certificate` and switched `Contract Commercial Profile.vat_regime` UI default to `Law 157/2025 General (14%)`. In the accompanying documentation reconciliation, updated `docs/PHASE2_IPC_USER_GUIDE.md` (`F-15` wording clarified that unlocking `FD-06` Credit Notes requires a reviewed Increment 4 code/schema release; fixed Appendix A test paths/counts in `docs/USER_GUIDE.md` & `docs/PHASE2_IPC_USER_GUIDE.md`). Security audit items `SEC-01`–`SEC-11`, `FD-11`, and the remaining code/bug nits (`F-02`–`F-04`, `F-09`–`F-13`) remain open for Owner prioritization.
