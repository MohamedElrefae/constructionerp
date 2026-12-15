# WP06 route, query and ordering inventory

**Date:** 2026-12-15 · **Scope:** Phase 1 isolated synthetic testing (`phase1-iso.localhost`)
**Model:** OpenCode Go `opencode-go/deepseek-v4.1-flash` (DeepSeek V4.1 Flash 1214)

This register covers the reachable `get_all` / `get_values` / raw-SQL /
`ignore_permissions` paths in the WP06 service boundary and the dispositions
applied at source.  It preserves the WP03 correlated-mandate evaluator, the
WP05 restricted projections/guards, and existing non-mandate behaviour.

## 1. Policy boundary

* **Mandate users** are probed with `mandate_evaluator.mandate_user_probe`
  (fail-closed: `None` denies protected output).  Commercial report/rate access
  requires ONE active mandate covering the target dimensions and granting the
  template action; mixed roles never combine across projects.
* **Native WP05 restrictions stay authoritative:** native print/export/PDF/
  report/prepared-report/private-file routes remain denied by `wp05_guards`;
  custom report/export/BOQ output routes now also deny mandate users generically
  and create no `File` record.  Native BOQ serialization stripping in
  `wp05_policy.strip_native_fields` is unchanged.
* **Non-mandate users** continue through the existing native DocType/User
  Permission checks and existing tests.

## 2. Register

| Route / entry point | Callers | Query / permission source | Policy / filter | Fields / response | Ordering, labels, disposition |
|---|---|---|---|---|---|
| `api/construction_reports.py::report_view` | `construction_report_viewer.js` (whitelisted RPC) | `boq_report_service` raw SQL (COST_ANALYSIS_SUMMARY, COST_VS_CONTRACT, RESOURCE_REQUIREMENTS, PRICE_HISTORY via qb, MISSING_ANALYSIS); `_readable*` row checks; Company read + `scope_company_allows` + BOQ Header read | Mandate users: single-mandate `view_commercial_rates_costs` covering full scope resolved from the authoritative RPH record plus trusted source parents (BOQ/Project/child links); missing, partial, conflicting or ambiguous links are withheld; request company is only an equality filter, never scope fallback; no existence oracle. Non-mandate unchanged. | Reports return existing rate/cost columns only for commercial-rate grant; `resource_requirements` aggregates only authorized item names; interactive row totals and post-filter pagination are unbounded by the separate 2000-row export cap (page size capped at 200, deterministic service ordering keeps pages stable). | Fixed: deterministic service SQL (`bi.idx, bi.name...`; resource stream/cost/keys; RPH `item_code, price_date desc, name`) + post-filter page slice; removed pre-total `rows[:2000]` truncation. Tested: `test_wp06_boq_payload...`, `test_wp06_price_history_strict_scope...`, `test_wp06_report_service...`, `test_wp06_construction_reports...`, `test_wp06_price_history_totals_pagination_and_export_limit`, integrated T08. |
| `api/construction_reports.py::report_export` | `construction_report_viewer.js` | Same view boundary | Mandate/unknown user denied generically before view/file; non-mandate keeps existing flow. | Export collects at most `EXPORT_MAX` (2000) rows through stable 200-row pages and reports `truncated` when the full filtered total is larger; each permitted export uses the private File content API with a unique per-export token/name (no shared timestamp staging path), and a failed File insert removes only an unreferenced newly written private file; no file creation for restricted users. | Disposition: fixed (deny at source; separate export bound with stable pagination; concurrency-safe private content identity/lifecycle). Tested offline overlapping/cleanup + integrated. |
| `api/construction_reports.py::integrity_view` | report viewer (admin tool) | `boq_rollup_audit` raw SQL/read-only | Mandate/unknown users denied generically. | Rollup audit payload unchanged for admin/ordinary path. | Disposition: fixed guard; audit service unchanged. |
| `api/export_api.py::export_doctype_{excel,pdf,list_excel,list_pdf}` | `generic_export_menu.js` | `get_doc` / `get_list` permission-enforcing; `_resolve_columns` permitted fields; formula sanitizer | Mandate/unknown users denied generically before try/File; non-mandate read+export checks unchanged. | Private file created only for permitted non-mandate users; fields filtered by native permitted fields. | Fixed: list exports order by `modified desc, name asc`; guards added. Tested offline helper + integrated export denials. |
| `services/transaction_link_search.py::search_transactions` | `searchable_dropdown.js` sidecar | allow-listed transaction doctypes; `searchable_link_search` uses `frappe.get_list`; client filters sanitized | Existing permission-enforcing delegation; no chain field overwrite. | Result value/label/description. | Fixed label leak: `_arabic_label_map` and `_enrich` now use `get_list` (permission-aware, `name asc`, catch PermissionError -> omit label). No `get_all` for labels. Tested offline + integrated T06. |
| `services/transaction_link_search.py::_enrich` / `_arabic_label_map` | Arabic search leg | master read through `get_list`; target link values through `get_list`; projection-only/unknown mandate templates denied labels | Unreadable master/target label withheld; projection-only mandate templates receive no master labels; no expanding set. | Arabic label only for readable master documents. | Fixed and covered by `test_wp06_transaction_link_search...`. |
| `api/boq_link_queries.py::get_boq_headers` | BOQ cascade forms / `ct_link_control.js` / `boq_filters.js` | raw SQL; target + BOQ Header select permission; `DatabaseQuery.build_match_conditions`; active scope/cascade | Existing permission/scope/status/gate filters preserved; mandate scope query continues to hide excluded C/D. | `name, title, project, title_ar` (4-tuple); Arabic `title_ar`/normalized search preserved, autosuggest keeps English label + Arabic description per pinned tests. | Fixed: `ORDER BY h.modified DESC, h.name ASC`. Tested offline order + integrated T06. |
| `api/boq_link_queries.py::get_boq_structures` | same | raw SQL with joins/scope | Existing filters preserved. | `name, title, wbs_code, title_ar`. | Fixed: `s.modified DESC, s.name ASC`. Tested. |
| `api/boq_link_queries.py::get_boq_items` | same | raw SQL with header/native dimension policy | Existing filters + native ERPNext accounting dimension policy preserved. | `name, h.title, quantity, project`. | Fixed: `i.modified DESC, i.name ASC`. Tested. |
| `api/boq_link_queries.py::get_boq_item_stages` | same | raw SQL joins | Existing filters preserved. | `name, stage_code, stage_name, planned_qty`. | Fixed: `st.modified DESC, st.name ASC`. Tested. |
| `api/boq_link_queries.py::get_variation_orders` | VO form/list | raw SQL joins | Existing filters/allowed statuses preserved. | `name, vo_number, status, boq_header`. | Fixed: `vo.modified DESC, vo.name ASC`. Tested. |
| `api/boq_link_queries.py::get_vo_line_boq_items` / `get_variation_structures` | VO Line form | raw SQL joins | Existing variation/leaf/omitted filters preserved. | `name, cost_item, quantity[, h.title]` / `name, title, wbs_code, variation_order`. | Fixed: `i.modified DESC, i.name ASC` / `s.modified DESC, s.name ASC`. Tested. |
| `api/boq_link_queries.py::get_scope_projects` | scope link validation | small-scope fallback: `get_list` unless requested == active scope project then pinned `get_all` name/project_name | Denies other projects; pinned active-scope-only fallback. | name/project_name only. | Disposition: retained (already pinned by SEC-09); no widening; tested by existing offline suite. |
| `api/boq_link_queries.py::log_boq_scope_drift` | client drift guard | logging endpoint | Now authenticated (Guest denied), POST-only, bounded string validation; no arbitrary payload. | Error log only. | Fixed; tested offline. |
| `api/boq_link_queries.py::get_boq_scope_token` / `get_allowed_transaction_boq_statuses` | client scope/drift | scope resolver / static status list | No raw unrestricted query. | Scope summary/status list only. | Disposition: retained. |
| `api/boq_api.py::get_children` | BOQ Structure tree | `require_boq_access` read + raw SQL `ORDER BY lft` | Mandate users: protected amount/cost/total fields filtered by covering template (`wp06_scope.filter_boq_payload`). | Structure values/expandable/item_count; totals only if template grants. | Fixed field filter; tested offline + integrated. |
| `api/boq_api.py::get_variation_order_summary` | VO summary | `require_boq_access` + raw aggregate SQL | Mandate users: `total_delta` withheld unless template grants `total_contract_value`; counts retained. | `by_status` counts/total delta. | Fixed filter; tested integrated T08. |
| `api/boq_api.py::get_revised_boq_view` | revised BOQ view | `require_boq_access` + `variation_orders` raw SQL | Mandate users: rate/cost/total fields filtered by covering template; row order from NestedSet `structure.lft` unchanged. | Contract/variation rows with allowed fields only. | Fixed filter; SQL suppression register preserved (no SQL text change). |
| `api/boq_api.py::get_boq_structure_summary` | BOQ Structure form | `require_boq_access` + raw tree summary | Mandate users: header/summary totals filtered by template; item/group counts remain. | Header/nodes/summary. | Fixed filter; tested integrated. |
| `api/boq_api.py::export_boq_{header_excel,header_pdf,excel,pdf}` and `generate_boq_import_error_report` | BOQ UI export menu | native export permission + `boq_export_service` | Mandate/unknown users denied generically before permission/File flow. | No workbook/File for restricted users. | Fixed at API and export service; tested integrated. |
| `api/boq_api.py::import_boq_excel` / `get_boq_tree_summary` / `get_boq_header_scope_context` | BOQ UI | write/read permission checks; raw tree SQL ordered by `lft` | No new scope widening; mutation uses existing write boundary. | Imports/tree/scope context only. | Retained; no ignored-permission expansion. |
| `services/boq_export_service.py::export_{header_to_excel,to_excel,header_to_pdf,to_pdf}` and `export_location_*_to_excel` | BOQ/location APIs | internal callers; permission checks in API/service | Mandate/unknown users denied generically (export data); `get_tree_data` ordering made deterministic (`lft asc, name asc`; items `name asc`). | No export bytes/file for restricted mandate users. | Fixed; offline tests remain green (fake-runtime guard tolerated). |
| `api/bilingual_reports.py::localized_report` | bilingual report viewer | allowlisted report execute; report/company/scope checks (`_check_report_access`) | Mandate/unknown users denied generically before vendor execute (no raw financial report bypass via custom endpoint). Non-mandate checks unchanged. | Columns/data unchanged for permitted non-mandate users. | Fixed guard; existing offline tests pass. |
| `api/translation_tools.py::seed_missing_arabic_translations`, `get_missing_arabic_translation_sources`, `get_placeholder_arabic_translation_sources` | translation admin | raw SQL on tabTranslation, bounded limit | Now `System Manager` only (`frappe.only_for`); authenticated non-admin denied; no data returned. | Missing/placeholder source strings only for admin. | Fixed auth; tested offline. |
| `services/ipc_settlement.py::_evidence_rows_for_invoice` / `_historical_evidence_rows_for_invoice` / `_active_evidence_amounts` / `_reverse_evidence` | settlement validation internals | permission-bynature service reads of invoice-scoped evidence | Scoped by invoice/company/voucher; no external payload. | Evidence fields. | Fixed: explicit `order_by="creation asc, name asc"`; `_evidence_index` sorts rows and flags duplicate detail ties; `_select_evidence` returns no match on conflicting same-amount/detail ties (fail closed). Tested offline. |
| `services/ipc_settlement.py::_active_advance_ledger_rows` | advance verification internals | raw SQL on tabAdvance Payment Ledger Entry | Company+voucher+active filter unchanged; lock suffix preserved. | Against source/amount/event/delinked. | Fixed SQL `ORDER BY aple.creation ASC, aple.name ASC`; Python deterministic sort. Tested offline. |
| `services/ipc_settlement.py::_submitted_{payment_entries,journal_entries}_for_invoice` | tax/settlement history internals | `SELECT DISTINCT` raw SQL | Invoice-scoped. | Names only. | Fixed `ORDER BY pe.name ASC` / `je.name ASC`; tested offline. |
| `services/boq_report_service.py` (5 report helpers) | only `construction_reports.report_view` | raw SQL / qb query; no authorization inside | Authorization remains in adapter; aggregate helper filters `authorized_items` before GROUP BY. | Existing report columns. | Fixed stable tie-breakers: analysis/cost-vs-contract/missing `bi.idx, bi.name[, bca.name]`; resource `cost_stream, total_resource_cost DESC, item_code, item_name, resource_uom`; price history `item_code, price_date DESC, name`. Tested offline. |
| `api/bank_guarantee_api.py::get_guarantee_detail` + `services/ipc_bank_guarantee_service.py::get_facility_capacity` | treasury/finance API | role check + scope/permission; events/requests ordered `creation asc, name asc` | Role checked before record fetch; missing and out-of-scope return same generic unavailable; no existence oracle. | Detail/facility payload only for authorized roles. | Fixed existence-oracle ordering; tested integrated T17-style parity. |
| `api/held_fund_api.py::get_held_fund_release_context` + `services/ipc_held_fund_service.py::get_held_fund_pool_ledger` | finance/contracts API | role check before record fetch; scope enforced | Missing and out-of-scope both generic unavailable. | Ledger/context unchanged for authorized. | Fixed existence-oracle ordering. |
| `api/location_plan_api.py::get_location_unit_exception` | location plan read API | full-header role/scope check (`assert_plan_full_header_access`); lines ordered `idx asc` | Missing and unauthorized both `Not permitted.` for non-admin; admin retains not-found. | Lines ordered `idx asc`; no hidden labels. | Fixed existence-oracle parity. |
| `searchable_dropdown/api/search.py` | bilingual link search | `frappe.get_list` permission-enforcing; registry Arabic fields | Byte-frozen invariant file (`test_transaction_link_search` code diad); no change authorised. | Labels/description. | Disposition: preserve untouched; ordering/uuid checks remain as pinned. |
| `api/desk_link_search.py` / `construction/overrides/report_guard.py` / `wp05_guards.py` | standard desk search / report/print routes | existing permission hooks / fail-closed report guard / WP05 wrappers | WP03/WP05 restrictions preserved; no bypass added. | Existing contracts. | Disposition: preserved unchanged. |

## 3. Deterministic ordering and first-row review

* Fixed explicit business order with stable `name`/identity tie-breakers in
  all seven BOQ cascade SQL queries, the report service queries, report list
  exports, settlement evidence/APLE/history queries, and permission-aware label
  reads.
* `ipc_settlement._select_evidence`: duplicate exact-detail evidence rows are
  marked ambiguous; same-amount multiple candidates with different
  classification/source bases return no selection rather than silently choosing
  an unordered `[0]`; identical-basis candidates are selected only in stable
  `creation, name` order.
* `variation_orders` NestedSet `structure.lft` order was retained unchanged
  (SQL suppression register hash stability; lft is unique tree order).
* Price-history mandate filtering resolves full scope from the authoritative
  Resource Price History record and trusted source parents, then requires one
  active mandate carrying the commercial-rate action to strictly cover that
  scope; unverifiable/ambiguous rows are withheld before native per-row
  permission checks and before total/pagination computation.
* Arabic labels: BOQ link queries preserve the 4-column shape and Arabic
  description/autocomplete contract; transaction link labels now read through
  permission-aware `get_list`; bilingual report header labels and the byte-
  frozen registry/search path are unchanged.

## 4. Verification and disposition

* Offline: `tests_offline/test_phase1_wp06_route_and_order.py` plus the full
  `tests_offline/` regression suite (905 passed, 94 subtests passed) on the
  isolated source copy.
* Integrated synthetic proof: T06 label/link marker sweep (nine users; excluded
  projects/companies C/D absent; EN/AR labels; BOQ links + transaction link
  search), T08 report/export/BOQ totals and pagination/mixed-role checks,
  permitted control vs denied controls, no outbound delivery, zero GL/SLE and
  zero business shares.  Evidence in the worker package.
* Untested / limited channels: actual browser UI/mobile rendering, outbound
  email/webhook/ETA delivery (muted/hard-disabled), real PDF/spreadsheet rendering
  engines (outputs are denied to restricted users pre-render; permitted
  non-mandate export path uses existing tested code), and Nginx
  `X-Accel-Redirect` follow-through (proxy route tested directly only).
