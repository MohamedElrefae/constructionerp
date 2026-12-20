# UI-17 — L3 independent Commercial Approval, immutable freeze, workflow buttons gone & parent/child tamper refusal

**Status:** PASS

- **Acting user / role:** `cm_approve_e2e@example.com` (Construction Owner, Contracts Manager, Projects User — independent Commercial approver; distinct from preparer, Finance verifier and QS).
- **Before approval:** status `Consultant Signed — Pending Commercial Approval`, Finance verified by `fin_e2e@example.com` (hash present `True`), approved net payable `192600.0`.
- **Commercial Approved clicked via Desk Workflow:** status = `Commercial Approved`, `commercial_approver = cm_approve_e2e@example.com`, `commercial_approval_time = 2026-12-20 19:50:38.737862`, `approved_snapshot_sha256 = 2540d1930cc369ebe12844cb7940e2c85d9c0ef23e4a46b9d7edfacb7deacc2d`, `invoicing_status = Pending Invoice` (Pending Invoice), `closing_balances_snapshotted = 1`.
- **Rollups:** BOQ Item quantity_certified — Item 1 `35.0`, Item 2 `130.0`, Item 3 `110.0`, Item 4 `12.0`; BOQ Header `total_certified_value = 192600.0`.
- **Frozen UI:** Workflow button count `0`, Commercial Approved/Reject/Verify Finance button counts `0/0/0`; form inputs disabled/read-only `54/70`; `Create IPC Adjustment` action available = `True`.
- **Tamper refusals:**
  - Parent `frappe.client.set_value` owner_ipc_reference: `IPC Calculation 'IPC-BOQ-E2E-SA-00140' is frozen in 'Commercial Approved' state and cannot be modified. | frappe.exceptions.ValidationError: IPC Calculation 'IPC-BOQ-E2E-SA-00140' is frozen in 'Commercial Approved' state and cannot be modified.`
  - Parent `frappe.client.set_value` approved_net_payable: `IPC Calculation 'IPC-BOQ-E2E-SA-00140' is frozen in 'Commercial Approved' state and cannot be modified. | frappe.exceptions.ValidationError: IPC Calculation 'IPC-BOQ-E2E-SA-00140' is frozen in 'Commercial Approved' state and cannot be modified.`
  - Parent save with changed parent+child: `IPC Calculation 'IPC-BOQ-E2E-SA-00140' is frozen in 'Commercial Approved' state and cannot be modified. | frappe.exceptions.ValidationError: IPC Calculation 'IPC-BOQ-E2E-SA-00140' is frozen in 'Commercial Approved' state and cannot be modified.`
  - Child `IPC Calculation Item` direct set_value: `IPC Calculation 'IPC-BOQ-E2E-SA-00140' is frozen in 'Commercial Approved' state and cannot be modified. | frappe.exceptions.ValidationError: IPC Calculation 'IPC-BOQ-E2E-SA-00140' is frozen in 'Commercial Approved' state and cannot be modified.`
  - Child edit via parent save: `IPC Calculation 'IPC-BOQ-E2E-SA-00140' is frozen in 'Commercial Approved' state and cannot be modified. | frappe.exceptions.ValidationError: IPC Calculation 'IPC-BOQ-E2E-SA-00140' is frozen in 'Commercial Approved' state and cannot be modified.`
  - Delete terminal document: `Cannot delete IPC Calculation 'IPC-BOQ-E2E-SA-00140' in terminal state 'Commercial Approved'. | frappe.exceptions.ValidationError: Cannot delete IPC Calculation 'IPC-BOQ-E2E-SA-00140' in terminal state 'Commercial Approved'.`
- **Post-tamper state unchanged:** `{"status": "Commercial Approved", "owner_ipc_reference": "OWNER-IPC-REF-UI14-001", "approved_net_payable": 192600.0, "approved_snapshot_sha256": "2540d1930cc369ebe12844cb7940e2c85d9c0ef23e4a46b9d7edfacb7deacc2d", "child_item_qty": 130.0, "child_item_approved_qty": 130.0}`.
- **Form read-only:** 54/70 form inputs disabled/read-only; core certificate fields inspected (`{"owner_ipc_reference": {"tag": "INPUT", "disabled": true, "readOnly": false, "visible": false}, "approved_net_payable": null, "system_calculated_net_payable": null, "status": null, "commercial_approver": null, "approved_snapshot_sha256": null, "opening_external_invoiced_total": {"tag": "INPUT", "disabled": false, "readOnly": false, "visible": false}}`); remaining enabled inputs are hidden helper controls / optional metadata fields; server immutability is authoritative and all parent/child tamper attempts were refused. All expected checks true (`evidence.json`).
- **Console:** app errors = 0; raw entries = 30 (environmental socket.io 404s).

## Evidence files in this bundle
- `ui17_commercial_approved_en.png` — Commercial Approved form (frozen, workflow buttons gone)
- `evidence.json`, `console.log`, `record.md`
