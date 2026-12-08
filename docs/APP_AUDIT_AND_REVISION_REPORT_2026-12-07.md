# App Audit & Revision Report

**Date:** 2026-12-07 · **Checkout:** `/home/mohamed/frappe-bench/apps/construction`, branch `develop`
**Reconciliation:** the audit started at HEAD `a0f96a2`. While it ran, the owner session advanced the repository to `c8a2cf2` + `0f52ade` and committed this documentation set as `968f261`; the findings were rechecked and the status statements below reconciled against those commits.
**Mode:** read-only code audit + documentation revision. **No application code was changed.**
**Scope agreed with owner:** audit + documentation (no code changes), guides revised in place, work-items status register.

---

## 1. Verdict

The application is in good engineering shape. The automated gates I could run locally all pass, the IPC core is unusually well defended (exact `Decimal` money, non-bypass segregation of duties, database-backed 1:1 locks, frozen snapshots), and the report/print surface is consistent with its guide.

The IPC/report/BOQ-document review found no S1. The delegated security audit found **one S1 design-level issue**: the Option B report-access bypass treats a self-assigned active scope as authorization for protected financial reports (plus 3 S2 and 7 S3, §5.1). The delegated BOQ/WBS audit found **no S1**, but 6 integrity/concurrency S2 and 14 S3 items (§5.2), the most serious being unguarded BOQ Item valuation fields and a non-atomic header-wide baseline creation.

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

**S2**

| ID | Finding | Location | Check |
|---|---|---|---|
| BOQ-01 | System-owned BOQ Item valuation fields (`original_qty`, `current_revised_*`, bands, `last_quantity_revision`) are only form-level read-only, and `create_lock_baseline` returns as soon as **any** item has a non-empty `last_quantity_revision` — so an injected value can suppress baseline creation header-wide. `read_boq_totals` then trusts stored bands/value. | `boq_item/boq_item.py:284-298`; `boq_item.json:263-315`; `quantity_revisions.py:358-365`; `boq_transactions.py:91-120` | **remediated (2026-12-08)** |
| BOQ-02 | `create_lock_baseline` is header-wide all-or-nothing and not internally atomic: a pre-lock approved revision sets the pointer and skips every remaining item's Original Lock baseline; the v7 patch can persist a partial baseline. Downstream VO/rate classification then starts from contract qty 0. | `quantity_revisions.py:352-451`; `vo_line/vo_line.py:145-151`; `patches/v7_0_migrate_quantity_revisions.py:67-77` | **remediated (2026-12-08)** |
| BOQ-03 | A BOQ Item can point to a BOQ Structure of a different BOQ Header (`validate_leaf_only` checks only `is_group`); header totals and structure rollups then diverge and the item appears in another project's WBS tree. Related: `BOQ Structure.parent_structure` can move across headers on update. | `boq_item/boq_item.py:79-93,143-148`; `boq_permissions.py:82-87`; `boq_structure/boq_structure.py:12-15` | **remediated (2026-12-08)** |
| BOQ-04 | Global NestedSet rebuild/mutation is serialized only per BOQ Header, while `rebuild_tree("BOQ Structure")` rewrites `lft/rgt` for all headers and auto-commits: two concurrent VO approvals or drawing registrations on different headers can corrupt the global WBS tree. | `variation_order.py:540`; `quantity_revisions.py:850,1053,1093`; `frappe/nestedset.py:174-201` | **remediated (2026-12-08)** |
| BOQ-05 | VO lines remain editable after Engineer Approval in fields that drive variation-item creation (`boq_structure`, `wbs_code`, `title`, `unit`, …); the guard compares only qty/price/line type/item. | `variation_order.py:441-477,507-541` | **remediated (2026-12-08)** |
| BOQ-06 | An older Draft revision can be approved after a newer one and overwrite the current valuation: `_new_projection` skips the pointer-equality check, and the controller's superseded check only applies to previously scope-approved revisions (the qty check misses rate-only changes). | `quantity_revisions.py:161-167,631-643`; `boq_quantity_revision.py:311-333` | **remediated (2026-12-08)** |

**S3**

| ID | Finding | Location |
|---|---|---|
| BOQ-07 | Two divergent rollup implementations (header excludes variation items and filters `docstatus < 2`; structure includes them and never maintains `total_revised_value`); the audit misses `total_revised_budget_cost`. | `boq_header/boq_header.py:182-235`; `boq_structure/boq_structure.py:85-114`; `boq_transactions.py:107-120`; `boq_rollup_audit.py:23-30` |
| BOQ-08 | WBS resequence: `regenerate_all()` bypasses flag/role/Draft checks; `resequence_wbs()` lacks a BOQ Header write check; a parent cycle can leave `__RESEQ__` codes while returning success; cancelled rows consume sequence numbers; unbounded recursion. | `wbs_generator.py:20-59,122-153,187-226`; `boq_migration_service.py:101-106` |
| BOQ-09 | Stage planning fields (`stage_plan_status`, `plan_effective_date`, `over_plan_qty`, `percent_complete`, `stage_status`) are not protected from non-header writers; `MEASUREMENT_EDITABLE_FIELDS` is unused; auto stage codes are chosen before the distribution lock. | `boq_item_stage/boq_item_stage.py:113-154,248-298`; `boq_operational.py:67-107` |
| BOQ-10 | An unexecuted Active stage can be deleted from a Locked BOQ without a Stage Plan Revision (guards cover certified/measured/transaction references only); `on_trash` does not lock the header. | `boq_lifecycle.py:17-52`; `boq_item_stage.py:129-135`; `boq_operational.py:330-344` |
| BOQ-11 | Lock-order inversions (child writers lock Item→Header; header writers lock Header→Items) cause `NOWAIT`/`WAIT 5` aborts under legitimate concurrency. | `stage_plan_revisions.py:324-373`; `execution_mapping.py:501-516,713-724`; `boq_item.py:83-87`; `boq_transactions.py:16-69` |
| BOQ-12 | Scope-context guards fail open on broad exceptions (a metadata/DB error silently disables scope), unlike `execution_tree_rules.parse_scope_enabled()` which fails closed. | `boq_header.py:39-45`; `boq_item_stage.py:90-95`; `variation_order.py:96-101`; `boq_operational.py:293-299` |
| BOQ-13 | Derived `has_stages` is client-writable and gates stage-distribution validation; unchecking it allows item quantity changes below the stage total. | `boq_item/boq_item.py:231-232`; `boq_operational.py:26-39`; `boq_item.json:224` |
| BOQ-14 | Legacy `revised_boq_queries` is NULL-unsafe, returns unfiltered revision statuses, and duplicates live logic without production callers. | `revised_boq_queries.py:27-29,72-73,104-134,210` |
| BOQ-15 | `evaluate_item_revised_value()` accepts `factor <= 0` (every writer rejects it) and can reprice legacy no-band items at contract rate on a quantity reduction. | `boq_valuation.py:170-182,318-333,351-373`; `boq_transactions.py:82-89` |
| BOQ-16 | Project is only UI-read-only on a Locked BOQ Header; if no execution mapping exists it can be changed and child `project` fields go stale (BOQ Structure never resyncs). | `boq_header.py:17-23,92-101`; `execution_mapping.py:877-926` |
| BOQ-17 | Client-approved VO snapshot is validated before `fetch_header_context()` overwrites `project` (and `vo_date`), so a header project change can be persisted on a re-save. | `variation_order.py:37-77,133-136` |
| BOQ-18 | Stage Plan Revision apply/reject check header authority but not `has_permission` on the SPR document itself. | `stage_plan_revisions.py:303-318,687-693` |
| BOQ-19 | Transaction BOQ attribution validates existence/status/project/stage but not the caller's read/write on the BOQ Item/Header; decide whether cost capture is intentionally broader. | `boq_accounting.py:79-148` |
| BOQ-20 | Baseline creation is O(n²)-ish: each baseline revision insert triggers a full header rollup while holding all item locks, risking timeouts on large BOQs at the irreversible lock transition. | `quantity_revisions.py:440-447,656-658`; `boq_header.py:160-235` |

**Areas reviewed and found clean:** `execution_tree.py` / `execution_tree_rules.py` (counter monotonicity, cycle/depth checks, capability model), `execution_mapping.py` (no bypass or audit-integrity defect), `boq_valuation.py` band arithmetic/continuity (only BOQ-15), `boq_rollup_audit.py` (Administrator-gated, recomputes from bands), `boq_accounting.py` historical-attribution binding, `boq_lifecycle.py` guards (gap is BOQ-10), `stage_plan_revisions.py` locking/savepoints/idempotency, and the four main BOQ controllers (no TODO/FIXME/pass stubs).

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
3. Select the **FD-11** pilot contract and prepare the replay (business gate, not code). `Q1–Q6` were Owner-approved operationally on 2026-12-07; external written Tax Advisor/Finance signatures are not on file and the final Regime B ETA XML tag choice is deferred until ETA integration.
4. Address SEC-02/SEC-03/SEC-04 (S2) with the security owner: localized report scope, BOQ link-search permissions, and direct-access scope boundary.
5. Address the BOQ S2 cluster (BOQ-01…BOQ-06) before the next irreversible lock on a real contract; BOQ-01/02 (baseline integrity) first, then BOQ-03 (cross-header structure), BOQ-04 (global NestedSet concurrency), BOQ-05 (post-approval VO edits) and BOQ-06 (stale revision approval).
6. Fix the S3 nits in one small batch: F-03 comments, F-09 JSON error handling, F-10 error type, F-11 Net Total requirement, SEC-06 fail-open, SEC-07/08 caches, SEC-09, SEC-10/11.
7. Decide F-12 (invoice fields visibility) and F-04 (module casing) explicitly.
8. Add the IPC guide to any customer-facing documentation set once `FD-11` replays and the ETA integration is confirmed.

---

## 9. Owner decisions requested

- SEC-01: who may use Option B report access, and which company grants back it?
- F-01: unlock path for negative IPC invoicing.
- F-12: should a certificate reader always see the linked invoice totals?
- F-04: normalize DocType module casing or leave as-is?
- Whether to commit this documentation revision as one commit or split guide-by-guide.

**Update (2026-12-07, post-`0f52ade` & `c8a2cf2`):** Owner operationally approved Closure Pack `Q1–Q6` without external written signatures (`0f52ade`; final Regime B ETA XML tag choice deferred until ETA integration). In `c8a2cf2`, added one-click Desk `Workflow` transition buttons on `IPC Calculation` / `IPC Contract Certificate` and switched `Contract Commercial Profile.vat_regime` UI default to `Law 157/2025 General (14%)`. In the accompanying documentation reconciliation, updated `docs/PHASE2_IPC_USER_GUIDE.md` (`F-15` wording clarified that unlocking `FD-06` Credit Notes requires a reviewed Increment 4 code/schema release; fixed Appendix A test paths/counts in `docs/USER_GUIDE.md` & `docs/PHASE2_IPC_USER_GUIDE.md`). Security audit items `SEC-01`–`SEC-11`, `FD-11`, and the remaining code/bug nits (`F-02`–`F-04`, `F-09`–`F-13`) remain open for Owner prioritization.

**Update (2026-12-08, remediation commit `f9d05ef`):** All security findings (`SEC-01`–`SEC-11`) and code/bug nits (`F-02`, `F-03`, `F-09`–`F-13`) have been remediated in `f9d05ef` alongside `tests_offline/test_audit_remediation_2026_12_07.py` and renewed security seals (`PINNED_HOOK_HASHES["construction"]` in `execution_tree_access.py` and Entries 1, 3, and 4 in `.github/security/semgrep_review_ledger.json`). Owner decisions recorded:
- **`SEC-01`:** `Construction Settings.enable_option_b_report_access_bypass` defaults to `0` (with one-time `patches.txt` `[post_model_sync]` execute hook `disable_option_b_report_bypass_default`), while `_user_has_active_scope` keeps Option A+ filter rewriting active for natively permitted restricted report users.
- **`F-12`:** `ipc_register.py` enforces per-invoice `Sales Invoice` `read` permission (plus gated orphan-lock lookup); callers lacking `Sales Invoice` `read` still see their authorized commercial certificate row with redacted invoice/AR totals and status `Permission Required` (`restricted`).
- **`F-04`:** Closed by Owner decision to leave DocType module casing (`35` `"construction"`, `7` `"Construction"`) as-is to avoid unnecessary churn across 42 JSONs and 5 Semgrep-pinned DocType JSONs.
- **Verification at `f9d05ef`:** `pytest tests_offline` **449 passed, 94 subtests passed** (including 13 new tests in `test_audit_remediation_2026_12_07.py`), `pre-commit run --all-files` passed, `ai_context_check.py` 12/12 checks + 232/232 JS tests passed, `schema_drift_checker.py` Match, `lint_scope_metadata.py` PASS, `check_sql_suppressions.py` 19/19 OK, `test_semgrep_review_ledger.py` 13/13 OK, standalone suites passed (`test_boq_dimension_policy.py` 20/20, `test_timesheet_project_scope.py` 29/29, `test_boq_journal_project.py` 46/46), and `check_localization_gates.py --ci-source-only` preserved the source contract (`ar.po=2071`, `files=419`, `wrapped=1826`, `missing=0`, `errors=1` expected local `vendor-delta`). Live MariaDB/Frappe site tests (including updated `test_option_a_plus.py`, `test_stage7_bilingual_reports.py`, and `test_ipc_slice_2d.py`) remain to be executed on `v16.localhost`.
- **Remaining open items:** BOQ/WBS S2/S3 domain audit findings `BOQ-01`–`BOQ-20` (§5.2), `FD-11` real-data pilot replay, and Increment 4 `FD-06` (`is_return = 1`) / ETA Regime B XML tag finalization.

**Update (2026-12-08, Track 1 `8a3cbe9` + Track 2 BOQ S2 remediation `BOQ-01`–`BOQ-06`):**
- **Track 1 (`8a3cbe9`, live `v16.localhost` migration + CI `47944771723` green):** Migrated `v16.localhost` (`SEC-01` patch disabled `enable_option_b_report_access_bypass = 0`), refined `scope_enforcement.has_scope_permission` so unsaved `create` defers to `validate()` for descriptive localized `PermissionError` messages while keeping `read`/`write`/`delete`/`cancel`/`submit` fail-closed, fixed Option B/stage-7 test isolation, and verified all **11/11** security/IPC live test modules (**166 tests OK**) plus GitHub Actions **CI run `47944771723` (`success`)**.
- **Track 2 (`BOQ-01`–`BOQ-06` remediated):**
  - `BOQ-01`: Added `BOQItem.validate_system_valuation_fields()` (and controlled `allow_boq_item_valuation_write()` context manager used by `create_new_drawing_work_item`), blocking direct client writes to system-owned valuation/projection fields while preserving Draft auto-sync and desk `onload()` projection sanitization.
  - `BOQ-02`: Reworked `create_lock_baseline()` to check missing `Original Lock` per contract item (skipping variation items), preserve pre-lock approved projections when recording a missing baseline (`skip_baseline_projection`), and wrap baseline creation + totals rollup in a MariaDB savepoint.
  - `BOQ-03`: Enforced same-`boq_header` integrity in `BOQItem.validate_leaf_only()`, `BOQStructure.validate_parent_structure()` (on insert and update), and `boq_permissions._headers()`.
  - `BOQ-04`: Added site-scoped MariaDB advisory lock `lock_boq_structure_tree()` and transactional savepoint-safe DFS `rebuild_boq_structure_tree_locked()` in `boq_transactions.py`; eliminated unserialized `rebuild_tree("BOQ Structure")` calls from `variation_order.py` and `quantity_revisions.py`, and serialized `BOQStructure` tree mutations (`before_insert`, reparent/init `validate`, `on_trash`).
  - `BOQ-05`: Expanded `VariationOrder._validate_no_line_changes_after_approval()` to freeze all `New Item` creation, WBS, justification, and reference fields (`boq_structure`, `wbs_code`, `title`, `unit`, `owner_page`, `owner_ref_no`, `owner_file_ref`, `rate_change_justification`, `notes`).
  - `BOQ-06`: Hardened `BOQQuantityRevision` and `apply_approved_revision()` to reject stale Drafts (including rate-only and same-qty supersessions) both at controller validation and inside service projection.
  - **Verification:** Offline suite `tests_offline/test_boq_audit_remediation_2026_12_08.py` (6 tests; full `pytest tests_offline` **455 passed, 94 subtests passed**), all 13 `pre-commit` hooks passed, `check_sql_suppressions.py` 19/19 OK, `ai_context_check.py` 12/12 + 232 JS tests passed, `test_semgrep_review_ledger.py` 13/13 OK, localization gates preserved (`ar.po=2071`, `files=419`, `wrapped=1826`, `missing=0`), and all **14/14** live `v16.localhost` BOQ/VO/Stage/IPC modules (**168 tests OK**, including 6 new live regression tests across `test_boq_financial_integrity.py`, `test_quantity_revisions.py`, and `test_variation_orders.py`).
- **Remaining open items:** BOQ S3 backlog (`BOQ-07`–`BOQ-20`), `FD-11` real-data pilot replay, and Increment 4 `FD-06` (`is_return = 1`) / ETA Regime B XML tag finalization.
