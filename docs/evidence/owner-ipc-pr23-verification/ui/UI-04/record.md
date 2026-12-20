# UI-04 — FD-21 Project Location roster, idempotency, label rename & duplicate-code refusal

**Status:** PASS

- **Acting user / role:** `site_b_e2e@example.com` (Project Manager, Projects User).
- **Roster list:** 5 units `PLOC-00001..PLOC-00005` (SA-001..SA-005) visible in Desk list.
- **Idempotent Generate Roster:** Desk `Generate Roster` (Project `PROJ-0001`, BOQ Header `BOQ-E2E-SA`, prefix `SA`, 1..5, padding 3) preview returned counts `{"requested": 5, "to_create": 0, "unchanged": 5, "conflicts": 0}`, conflicts `[]`; commit result `{"created": 0, "already_applied": false, "preview_token": "899baeaa34f616f258860dce5ea805ef32f9e7d277370763e3cfac557d996769", "roster_fingerprint": "e80fa1ba1a3227e5dfc70bbe3d98bc5e47056468794d7aa08a6216f553c32d15", "ids": [], "headers": ["BOQ-E2E-SA"]}` — no new units created.
- **Label rename (`PLOC-00003` / SA-003 via Desk form):** `title_en` = `Villa SA-003 — Owner Model`, `title_ar` = `فيلا SA-003 — نموذج المالك`, `actual_villa_no` = `V-003`; immutable ID still `PLOC-00003` and normalized code `sa-003`; audit actions `['Label Updated', 'Label Updated', 'Label Updated', 'Label Updated', 'Label Updated', 'Label Updated', 'Label Updated', 'Label Updated', 'Label Updated', 'Created']`.
- **Duplicate-code refusal:** Import Roster CSV with `SA-001` + `sa-001` showed conflicts (`duplicate_input`) in Desk and API commit refused: `The roster changed after this preview. Take a fresh preview before confirming. | frappe.exceptions.ValidationError: The roster changed after this preview. Take a fresh preview before confirming.`; total Project Location rows remains `5`.
- **Console:** app errors = 0; raw captured entries = 54 (environmental socket.io 404s).

## Evidence files in this bundle
- `ui04_roster_list_en.png` — Project Location list with 5 units
- `ui04_generate_roster_dialog_en.png` — Generate Roster dialog
- `ui04_generate_idempotent_preview_en.png` — idempotent preview (0 to create / 5 unchanged)
- `ui04_label_rename_en.png` — SA-003 form after label rename (immutable ID preserved)
- `ui04_duplicate_code_refusal_en.png` — duplicate code conflict refusal in Import Roster
- `evidence.json`, `console.log`, `record.md`
