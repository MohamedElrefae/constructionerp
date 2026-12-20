# UI-20 — Multi-header `IPC Contract Certificate` full lifecycle + contract-level deduction once + read-only member IPCs

**Status:** PASS

- **Acting users / roles:** `cm_prep_e2e@example.com` (Commercial preparer / consultant recorder), `fin_e2e@example.com` (Finance verifier), `cm_approve_e2e@example.com` (independent Commercial approver).
- **Dedicated SA+TA fixture (site data):** `BOQ-MS-FIX-SA` + `BOQ-MS-FIX-TA` sharing contract `CTR-MS-FIX-001`, both Locked with Original Lock baselines and Active policies (Advance Recovery Policy `ARP-00183`, Initial Retention Policy `RETP-00181`, Final Retention Policy `RETP-00182`); locked Opening Contract Certificate `IPCC-PROJ-0001-00191`; accepted measurements SA `10` / TA `5`.
- **Prepared via Desk:** `IPC Contract Certificate` list → `Prepare Contract Certificate` dialog (members SA+TA, lead SA, contract ref `CTR-MS-FIX-001`, period `2026-11-02` → `2026-12-20`, cutoff `2026-12-20`) → Draft `IPCC-PROJ-0001-00202` (`IPCC-PROJ-0001-CTR-MS-FIX-001-001`, sequence 1). *(Note: the pair's lead profile was seeded with an assisted cutover; because the opening Contract Certificate was created after cutover activation, the cutover source-binding no longer verifies at prepare time, so the certificate uses the Manual Verified Summary bridge. Contract-level VAT/Initial Retention were applied once via the governed Desk Financial Summary override modal.)*
- **Contract-level deductions (applied once at certificate level):** Desk `Edit Financial Summary Overrides` set VAT Added `2100.00` (14% on `15000.00`) and Initial Retention `750.00` (5%) with reason/evidence; snapshot `edit-summary-overrides` → saved. Certificate summary: Gross Certified Value `15000.0`, VAT Added `2100.0`, Initial Retention `750.0`, **Approved Net Payable `16350.0`**.
- **Full lifecycle via Desk:** Returned to Draft → Submitted for Certification (`Submitted for Certification`) → Finance Verified (`fin_e2e@example.com`) → Owner Signed PDF (`api_upload_fallback`, hash matches `True`) → Commercial Approved by `cm_approve_e2e@example.com` (`status=Commercial Approved`, snapshot `0d3188441bd17b58c28207b2e7b999bdfd5f98d3bf9231106737332dccaf86f9`).
- **Member IPCs (no duplicate contract-level VAT/deduction):** SA net `10000.0` (`deduction_lines=0`, VAT `0.0`, retention `0.0`), TA net `5000.0` (`deduction_lines=0`, VAT `0.0`, retention `0.0`); member sum = `15000.00` = contract gross before deductions; contract VAT/retention appear once only at certificate level.
- **Member IPC in Desk:** member `IPC-BOQ-MS-FIX-SA-00200` opened read-only, `contract_certificate=IPCC-PROJ-0001-00202`, status `Commercial Approved`; Workflow button count `0`, Commercial Approved `0`, Create IPC Adjustment `0`, Verify Finance `0`.
- **Members cannot be invoiced standalone:** picker lists certificate `True`, lists members standalone `False`; member summary payload refused = `True` (`IPC Calculation 'IPC-BOQ-MS-FIX-SA-00200' belongs to Contract Certificate 'IPCC-PROJ-0001-00202'; link the Contract Certificate instead. | frappe.exceptions.ValidationError: IPC Calculation 'IPC-BOQ-MS-FIX-SA-00200' belongs to Contract Certificate 'IPCC-PROJ-0001-00202'; link the Contract Certificate instead.`).
- **Expected vs observed:** `{"prepared_via_desk_draft": true, "two_member_headers": true, "full_lifecycle_commercial_approved": true, "contract_deductions_recorded_once_exact": true, "members_net_sum_to_work_no_contract_deduction": true, "members_vat_zero_and_no_retention": true, "member_readonly_no_workflow_or_adjustment_buttons": true, "members_cannot_be_invoiced_standalone": true}`.
- **Console:** app errors = 0; raw entries = 141 (environmental socket.io 404s).

## Evidence files in this bundle
- `ui20_prepare_contract_certificate_dialog_en.png`
- `ui20_contract_cert_draft_workbench_en.png`
- `ui20_contract_cert_summary_override_modal_en.png`
- `ui20_contract_cert_draft_with_contract_deductions_en.png`
- `ui20_contract_cert_submitted_en.png`
- `ui20_contract_cert_finance_verified_en.png`
- `ui20_owner_signed_prompt_en.png`
- `ui20_contract_cert_commercial_approved_en.png`
- `ui20_member_ipc_readonly_desk_en.png`
- `evidence.json`, `console.log`, `record.md`
