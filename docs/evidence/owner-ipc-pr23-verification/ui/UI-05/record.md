# UI-05 — Villa scope isolation (Site A) + referenced move block + Deactivate Unit preserving history

**Status:** PASS

- **Acting users / roles:** `site_a_e2e@example.com` (Site Engineer, User Permission on SA-001/SA-002 only), `site_b_e2e@example.com` (Project Manager).
- **Site A scope isolation:** Project Location list showed `2` rows (SA-001, SA-002 only); SA-003/004/005 absent. Direct URL `/desk/project-location/PLOC-00003` denied; API `frappe.client.get PLOC-00003` refused: `Not allowed via controller permission check | frappe.exceptions.PermissionError`; list API total `2` codes `['SA-001', 'SA-002']`.
- **Referenced move block after accepted work (main unit `PLOC-00003` / SA-003):** `is_referenced=1`; Desk form hides `Correct Identity` (`True`); governed correction refused: `A referenced unit cannot change identity. Create a distinct replacement identity. | frappe.exceptions.ValidationError: A referenced unit cannot change identity. Create a distinct replacement identity.`; direct Desk save changing `boq_header` to roster-enabled `BOQ-2026-0127` refused: `frappe.exceptions.ValidationError: Unit identity can only change through the governed correction action before first use.`.
- **Referenced move block + Deactivate Unit preserving history (disposable `PLOC-00281` / UX-001 on `BOQ-2026-0127`):** governed correction & direct move refused; Desk `Deactivate Unit` set status `Inactive` (`is_referenced=1`), deactivation reason recorded, history actions `['Deactivated', 'Referenced', 'Created']` preserved.
- **Expected vs observed:** `{"site_a_list_2_rows": true, "site_a_sees_only_SA001_002": true, "site_a_direct_sa003_refused": true, "referenced_move_governed_refused": true, "referenced_move_direct_save_refused": true, "deactivated_status_inactive": true, "deactivated_referenced_preserved": true, "history_has_referenced_and_deactivated": true, "main_sa003_referenced_move_blocked": true}`.
- **Console:** app errors = 4 (expected 403 from denied Site A direct SA-003 URL; expected 417 from denied move/correction RPC); raw entries = 79.

## Evidence files in this bundle
- `ui05_site_a_location_list_en.png` — Site A Project Location list (2 units only)
- `ui05_site_a_sa003_denied_en.png` — Site A direct SA-003 URL denied
- `ui05_referenced_demo_unit_en.png`, `ui05_unit_deactivated_en.png` — referenced demo unit deactivated with history preserved
- `ui05_referenced_sa003_move_blocked_en.png` — main SA-003 referenced unit move block after accepted work
- `evidence.json`, `console.log`, `record.md`
