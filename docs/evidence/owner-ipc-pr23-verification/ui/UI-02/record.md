# UI-02 — Staged BOQ Item + EBS location inheritance + stage-block guard

**Status:** PASS

- **Acting user / role:** `site_b_e2e@example.com` (Project Manager, Site Engineer, Projects User); Administrator used only to read verification data.
- **EBS nodes created (Desk tree API):** `EBN-00119` EBS-0001 SA Works Root (group), `EBN-00120` EBS-0002 General Works (Aggregate) leaf, `EBN-00121` EBS-0003 Villas Zone leaf.
- **Staged inheritance demo (disposable Draft header `BOQ-2026-0122`, item `BOQI-BOQ-2026-0122-0124`):**
  - Set Planned Execution Location via Desk `Execution Location → Set Planned Location` to EBS-0002. Persisted item planned link: `EBN-00120`.
  - First stage (`BOQ-STG-00125`) created with blank execution_node inherited EBS-0002 (`EBN-00120`) and the BOQ Item planned link was cleared atomically (`None`). Audit history records inheritance + parent clear.
  - Second stage (`BOQ-STG-00126`) saved with explicit execution_node EBS-0003 (`EBN-00121`); item shows `has_stages=1` and Balanced stage plan reconciliation.
- **Stage-block guard:** setting/changing item-level planned location while stages exist was refused on the demo item (`Cannot set or change Planned Execution Location while Stages exist on this BOQ Item. Assign locations on its Stages instead. | frappe.exceptions.ValidationError: Cannot set or change Planned Execution Location while Stages exist on this BOQ Item. Assign locations on its Stages instead.`) and on main Item 1 `BOQI-BOQ-E2E-SA-0002` (`Cannot set or change Planned Execution Location while Stages exist on this BOQ Item. Assign locations on its Stages instead. | frappe.exceptions.ValidationError: Cannot set or change Planned Execution Location while Stages exist on this BOQ Item. Assign locations on its Stages instead.`). Desk form for staged Item 1 hides the item-level Set Planned Location action.
- **Main header mappings persisted:** `BOQ-STG-00003/00004 → EBN-00120`, `BOQ-STG-00007/00008 → EBN-00121`, direct `BOQI-BOQ-E2E-SA-0005 → EBN-00120`, `BOQI-BOQ-E2E-SA-0009 → EBN-00121`.
- **Console:** app errors = 0; raw captured entries = 60 (all environmental socket.io 404s).

## Evidence files in this bundle
- `ui02_demo_item_before_stage_en.png` — demo item before planned location (Desk)
- `ui02_demo_item_planned_location_en.png` — demo item after Desk Set Planned Location
- `ui02_stage1_inherited_eBS_en.png` — first stage form showing inherited EBS location banner
- `ui02_main_item1_with_stages_no_item_link_en.png` — main staged Item 1 (Desk, stage-managed)
- `ui02_main_item2_direct_mapped_en.png` — direct Item 2 with planned execution location
- `evidence.json`, `console.log`, `record.md`
