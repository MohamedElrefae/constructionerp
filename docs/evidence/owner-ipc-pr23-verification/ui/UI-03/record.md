# UI-03 — Un-staged / direct BOQ Item + atomic Lock (`Original Lock` revisions)

**Status:** PASS

- **Acting user / role:** `site_b_e2e@example.com` (Project Manager); Administrator read-only verification.
- **Direct BOQ Item (`BOQI-BOQ-E2E-SA-0005`):** `has_stages = 0`, planned execution location saved directly as `EBN-00120` (EBS-0002 General Works (Aggregate)); quantity `100.0` m @ `500.0` EGP, line total `50000.0`.
- **BOQ Header `BOQ-E2E-SA`:** status `Locked`; `locked_by = Administrator`; `locked_date = 2026-12-20 17:53:22.024317`; total contract value `940000.0`.
- **Original Lock baseline revisions:** 4/4 BOQ items have one Approved `Original Lock` revision with `previous_qty=0`, `revised_qty = item quantity`, `delta_qty = item quantity`, and matching value:
  - `lq38ac273n` BOQI-...-0002 revised_qty `140.0` value `140000.0`
  - `lq3iugr472` BOQI-...-0005 revised_qty `100.0` value `50000.0`
  - `lq376tgemn` BOQI-...-0006 revised_qty `700.0` value `700000.0`
  - `lq4g7jcf5f` BOQI-...-0009 revised_qty `100.0` value `50000.0`
- **Atomic lock / immutability refusal:** direct Desk API save attempt changing Item 2 quantity to 101 was refused: `Cannot modify BOQ Item: BOQ is Locked. | frappe.exceptions.ValidationError: Cannot modify BOQ Item: BOQ is Locked.`; persisted quantity remains `100.0`.
- **Expected vs observed:** all checks true: `{"direct_item_has_zero_stages": true, "direct_item_link_saved": true, "header_status_locked": true, "all_4_items_have_original_lock": true, "revision_qty_matches_item_qty": true, "locked_edit_refused": true, "quantity_unchanged_after_refusal": true}`.
- **Console:** app errors = 0; raw captured entries = 36 (environmental socket.io 404s).

## Evidence files in this bundle
- `ui03_direct_item_en.png` — Direct/un-staged BOQ Item 2 with planned EBS location (Desk EN)
- `ui03_boq_header_locked_en.png` — BOQ Header `BOQ-E2E-SA` in Locked status (Desk EN)
- `ui03_original_lock_revision_en.png` — `Original Lock` BOQ Quantity Revision (Desk EN)
- `evidence.json`, `console.log`, `record.md`
