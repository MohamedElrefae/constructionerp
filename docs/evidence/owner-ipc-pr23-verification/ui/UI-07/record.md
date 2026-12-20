# UI-07 — Location Measurement Policies (Aggregate / Location Based / Evidence Only, supersession, invalid direct on staged)

**Status:** PASS

- **Acting users / roles:** `qs_e2e@example.com` (QS Engineer — proposes policies), `cm_approve_e2e@example.com` (Construction Owner / Contracts Manager — approves via Desk `Approve Policy`).
- **Active policies (one per scope):**
  - `LMP-00006` Item 1 STG-1 Aggregate: mode `Aggregate`, status `Active`, version 1, approved_by `cm_approve_e2e@example.com`
  - `LMP-00007` Item 1 STG-2 Evidence Only: mode `Evidence Only`, status `Active`, version 1, approved_by `cm_approve_e2e@example.com`
  - `LMP-00008` Item 2 Direct Aggregate: mode `Aggregate`, status `Active`, version 1, approved_by `cm_approve_e2e@example.com`
  - `LMP-00009` Item 3 STG-1 Location Based: mode `Location Based`, status `Active`, version 1, approved_by `cm_approve_e2e@example.com`
  - `LMP-00010` Item 3 STG-2 Location Based: mode `Location Based`, status `Active`, version 1, approved_by `cm_approve_e2e@example.com`
  - `LMP-00011` Item 4 Direct Location Based: mode `Location Based`, status `Active`, version 1, approved_by `cm_approve_e2e@example.com`
  - `LMP-00012` Item 2 Direct Aggregate v2 (replacement): mode `Aggregate`, status `Active`, version 2, approved_by `cm_approve_e2e@example.com`
- **Replacement supersession:** proposed `LMP-00012` for Item 2 Aggregate; after approval old `LMP-00008` became `Superseded` and new policy `Active` (version 2).
- **Invalid direct policy on staged Item 1 (stage blank):** refused — `Staged items reject a direct measurement policy covering the same scope; select a BOQ Item Stage. | frappe.exceptions.ValidationError: Staged items reject a direct measurement policy covering the same scope; select a BOQ Item Stage.`.
- **Expected vs observed:** `{"all_six_initial_policies_active": true, "modes_present": true, "replacement_superseded_old": true, "invalid_direct_on_staged_refused": true}`.
- **Console:** app errors = 0; raw captured entries = 144 (environmental socket.io 404s).

## Evidence files in this bundle
- `ui07_evidence_only_policy_active_en.png` — Evidence Only policy Active in Desk
- `ui07_location_based_policy_active_en.png` — Location Based policy Active in Desk
- `ui07_policy_supersession_en.png` — replacement policy Active after superseding prior version
- `ui07_policy_list_en.png` — Location Measurement Policy list
- `evidence.json`, `console.log`, `record.md`
