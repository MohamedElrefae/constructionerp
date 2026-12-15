# Schema Facts - Verified DocType Schemas

> Generated from live DocType JSON by `scripts/schema_drift_checker.py --update`.
> Do not hand-edit field tables. Update the DocType JSON, then regenerate this file.
> Last verified: 2026-12-15

## Summary

- Schema-owning DocTypes: 69
- Override-only DocType folders: 1
- Source path: `construction/construction/doctype/*/*.json`

| Folder | DocType | JSON | Fields | Notes |
|---|---|---|---:|---|
| `advance_recovery_policy` | Advance Recovery Policy | `advance_recovery_policy.json` | 18 |  |
| `bank_credit_facility` | Bank Credit Facility | `bank_credit_facility.json` | 23 |  |
| `boq_cost_analysis` | BOQ Cost Analysis | `boq_cost_analysis.json` | 33 |  |
| `boq_cost_analysis_detail` | BOQ Cost Analysis Detail | `boq_cost_analysis_detail.json` | 11 | Child table |
| `boq_header` | BOQ Header | `boq_header.json` | 21 |  |
| `boq_import_batch` | BOQ Import Batch | `boq_import_batch.json` | 18 |  |
| `boq_item` | BOQ Item | `boq_item.json` | 62 |  |
| `boq_item_stage` | BOQ Item Stage | `boq_item_stage.json` | 22 |  |
| `boq_quantity_revision` | BOQ Quantity Revision | `boq_quantity_revision.json` | 61 |  |
| `boq_structure` | BOQ Structure | `boq_structure.json` | 32 |  |
| `construction_settings` | Construction Settings | `construction_settings.json` | 34 |  |
| `construction_theme` | Construction Theme | `construction_theme.json` | 94 |  |
| `contract_bank_guarantee` | Contract Bank Guarantee | `contract_bank_guarantee.json` | 66 |  |
| `contract_commercial_profile` | Contract Commercial Profile | `contract_commercial_profile.json` | 69 |  |
| `contract_deduction_cutover` | Contract Deduction Cutover | `contract_deduction_cutover.json` | 32 |  |
| `contract_deduction_opening` | Contract Deduction Opening | `contract_deduction_opening.json` | 7 | Child table |
| `contract_deduction_rule` | Contract Deduction Rule | `contract_deduction_rule.json` | 32 | Child table |
| `contract_deduction_template` | Contract Deduction Template | `contract_deduction_template.json` | 7 |  |
| `contract_deduction_template_rule` | Contract Deduction Template Rule | `contract_deduction_template_rule.json` | 32 | Child table |
| `contract_deduction_type` | Contract Deduction Type | `contract_deduction_type.json` | 10 |  |
| `contract_held_fund_pool` | Contract Held-Fund Pool | `contract_held_fund_pool.json` | 51 |  |
| `contract_held_fund_release` | Contract Held-Fund Release | `contract_held_fund_release.json` | 75 |  |
| `contract_lg_amendment` | Contract LG Amendment | `contract_lg_amendment.json` | 47 |  |
| `contract_lg_reduction_request` | Contract LG Reduction Request | `contract_lg_reduction_request.json` | 25 |  |
| `contract_quantity_tolerance_policy` | Contract Quantity Tolerance Policy | `contract_quantity_tolerance_policy.json` | 16 |  |
| `correlated_mandate` | Correlated Mandate | `correlated_mandate.json` | 25 |  |
| `correlated_mandate_policy` | Correlated Mandate Policy | `correlated_mandate_policy.json` | 2 |  |
| `costitem` | CostItem | `cost_item.json` | 9 |  |
| `direct_labor_designation` | Direct Labor Designation | `direct_labor_designation.json` | 2 | Child table |
| `execution_breakdown_node` | Execution Breakdown Node | `execution_breakdown_node.json` | 9 |  |
| `execution_code_counter` | Execution Code Counter | `execution_code_counter.json` | 2 |  |
| `execution_mapping_audit` | Execution Mapping Audit | `execution_mapping_audit.json` | 29 |  |
| `form_layout_profile` | Form Layout Profile | `form_layout_profile.json` | 13 |  |
| `ipc_adjustment` | IPC Adjustment | `ipc_adjustment.json` | 47 |  |
| `ipc_adjustment_item` | IPC Adjustment Item | `ipc_adjustment_item.json` | 10 | Child table |
| `ipc_advance_settlement_evidence` | IPC Advance Settlement Evidence | `ipc_advance_settlement_evidence.json` | 19 |  |
| `ipc_calculation` | IPC Calculation | `ipc_calculation.json` | 124 |  |
| `ipc_calculation_item` | IPC Calculation Item | `ipc_calculation_item.json` | 73 | Child table |
| `ipc_contract_certificate` | IPC Contract Certificate | `ipc_contract_certificate.json` | 111 |  |
| `ipc_contract_certificate_member` | IPC Contract Certificate Member | `ipc_contract_certificate_member.json` | 9 | Child table |
| `ipc_deduction_line` | IPC Deduction Line | `ipc_deduction_line.json` | 30 | Child table |
| `ipc_financial_account_mapping` | IPC Financial Account Mapping | `ipc_financial_account_mapping.json` | 3 | Child table |
| `ipc_financial_account_profile` | IPC Financial Account Profile | `ipc_financial_account_profile.json` | 8 |  |
| `ipc_financial_summary` | IPC Financial Summary | `ipc_financial_summary.json` | 12 | Child table |
| `ipc_invoice_link_audit` | IPC Invoice Link Audit | `ipc_invoice_link_audit.json` | 7 | Child table |
| `ipc_measurement_snapshot` | IPC Measurement Snapshot | `ipc_measurement_snapshot.json` | 36 | Child table |
| `ipc_negative_supply_carry` | IPC Negative Supply Carry | `ipc_negative_supply_carry.json` | 23 |  |
| `location_measurement_policy` | Location Measurement Policy | `location_measurement_policy.json` | 18 |  |
| `location_plan_standard` | Location Plan Standard | `location_plan_standard.json` | 21 |  |
| `location_plan_standard_unit` | Location Plan Standard Unit | `location_plan_standard_unit.json` | 2 | Child table |
| `location_unit_exception` | Location Unit Exception | `location_unit_exception.json` | 27 |  |
| `location_unit_exception_line` | Location Unit Exception Line | `location_unit_exception_line.json` | 6 | Child table |
| `mandate_audit_event` | Mandate Audit Event | `mandate_audit_event.json` | 13 |  |
| `modern_theme_settings` | Modern Theme Settings | `modern_theme_settings.json` | 10 |  |
| `plantresource` | PlantResource | `plant_resource.json` | 5 |  |
| `progress_measurement` | Progress Measurement | `progress_measurement.json` | 27 |  |
| `progress_measurement_line` | Progress Measurement Line | `progress_measurement_line.json` | 33 | Child table |
| `project_location` | Project Location | `project_location.json` | 29 |  |
| `project_location_audit` | Project Location Audit | `project_location_audit.json` | 10 |  |
| `resource_price_history` | Resource Price History | `resource_price_history.json` | 22 |  |
| `retention_policy` | Retention Policy | `retention_policy.json` | 18 |  |
| `sales_invoice_ipc_summary` | Sales Invoice IPC Summary | `sales_invoice_ipc_summary.json` | 23 | Child table |
| `scope_report_access_log` | Scope Report Access Log | `scope_report_access_log.json` | 12 |  |
| `stage_plan_revision` | Stage Plan Revision | `stage_plan_revision.json` | 23 |  |
| `stage_plan_revision_line` | Stage Plan Revision Line | `stage_plan_revision_line.json` | 12 | Child table |
| `user_desk_theme` | User Desk Theme | `user_desk_theme.json` | 25 |  |
| `user_scope_context` | User Scope Context | `user_scope_context.json` | 10 |  |
| `variation_order` | Variation Order | `variation_order.json` | 22 |  |
| `vo_line` | VO Line | `vo_line.json` | 35 | Child table |
| `journal_entry` | Journal Entry | - | - | Override only; no local schema JSON |

## Critical Invariants

- `BOQ Item` uses `cost_item` as a `Data` field and must not define `item_code` or `item_name`.
- `BOQ Structure` must keep NestedSet fields: `lft`, `rgt`, `old_parent`, `is_group`, `wbs_code`.
- `CostItem` uses `cost_item_code`; it must not be confused with ERPNext `Item.item_code`.
- `PlantResource` uses `resource_code`, `equipment_type`, and hourly cost fields.
- `journal_entry` is override-only in this app; its schema belongs to ERPNext core.

## Field Snapshot

### Advance Recovery Policy (`advance_recovery_policy/advance_recovery_policy.json`) - 18 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `boq_header` | Link | BOQ Header | reqd |
| `project` | Link | Project | reqd, read_only |
| `commercial_profile` | Link | Contract Commercial Profile |  |
| `recovery_percentage` | Percent |  |  |
| `calculation_base` | Select | Period Certified Work / Gross Certified Value / Manual Verified |  |
| `recovery_method` | Data |  |  |
| `cb_amounts` | Column Break |  |  |
| `original_advance_amount` | Currency |  |  |
| `opening_recovered_amount` | Currency |  |  |
| `remaining_advance_balance` | Currency |  | read_only |
| `recovery_ceiling` | Currency |  |  |
| `stop_condition` | Data |  |  |
| `sb_treatments` | Section Break |  |  |
| `tax_treatment` | Data |  |  |
| `gl_treatment` | Data |  |  |
| `cb_requirements` | Column Break |  |  |
| `approval_requirement` | Small Text |  |  |
| `evidence_requirement` | Small Text |  |  |

### Bank Credit Facility (`bank_credit_facility/bank_credit_facility.json`) - 23 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `naming_series` | Select | BCF-.##### | reqd |
| `facility_key` | Data |  | unique, read_only |
| `status` | Select | Draft / Active / Closed | read_only |
| `company` | Link | Company | reqd |
| `company_currency` | Link | Currency | read_only |
| `issuing_bank` | Link | Bank | reqd |
| `bank_account` | Link | Account | reqd |
| `facility_reference` | Data |  | reqd |
| `currency` | Link | Currency | reqd |
| `section_limits` | Section Break |  |  |
| `total_lg_facility_limit` | Currency |  | reqd |
| `utilized_lg_exposure` | Currency |  | read_only |
| `available_lg_capacity` | Currency |  | read_only |
| `default_cash_margin_pct` | Percent |  |  |
| `default_quarterly_commission_pct` | Percent |  |  |
| `section_control` | Section Break |  |  |
| `prepared_by` | Link | User | read_only |
| `prepared_on` | Datetime |  | read_only |
| `approved_by` | Link | User | read_only |
| `approved_on` | Datetime |  | read_only |
| `facility_hash` | Data |  | read_only |
| `last_recomputed_on` | Datetime |  | read_only |
| `notes` | Small Text |  |  |

### BOQ Cost Analysis (`boq_cost_analysis/boq_cost_analysis.json`) - 33 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `naming_series` | Select | BCA-.YYYY.- | reqd |
| `title` | Data |  | reqd |
| `boq_item` | Link | BOQ Item |  |
| `boq_header` | Link | BOQ Header | read_only |
| `boq_structure` | Link | BOQ Structure | read_only |
| `project` | Link | Project | read_only |
| `company` | Link | Company | reqd |
| `analysis_status` | Select | Draft / Approved / Superseded / Cancelled | reqd |
| `cb_identity` | Column Break |  |  |
| `analysis_uom` | Link | UOM | reqd |
| `analysis_qty` | Float |  | reqd |
| `effective_date` | Date |  |  |
| `currency` | Link | Currency | reqd |
| `is_template` | Check |  |  |
| `template_name` | Data |  |  |
| `category` | Data |  |  |
| `description_ar` | Small Text |  |  |
| `sb_details` | Section Break |  |  |
| `details` | Table | BOQ Cost Analysis Detail | reqd |
| `sb_totals` | Section Break |  |  |
| `total_direct_cost` | Currency |  | read_only |
| `overhead_pct` | Percent |  |  |
| `profit_pct` | Percent |  |  |
| `total_unit_cost` | Currency |  | read_only |
| `cb_totals` | Column Break |  |  |
| `suggested_sell_rate` | Currency |  | read_only |
| `sb_approval` | Section Break |  |  |
| `approved_by` | Link | User | read_only |
| `approved_on` | Datetime |  | read_only |
| `remarks` | Small Text |  |  |
| `tender_tax_pct` | Percent |  |  |
| `pricing_rule_version` | Data |  | read_only |
| `supersedes_analysis` | Link | BOQ Cost Analysis | read_only |

### BOQ Cost Analysis Detail (`boq_cost_analysis_detail/boq_cost_analysis_detail.json`) - 11 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `cost_stream` | Select | M / L / P / S / O | reqd |
| `item_code` | Link | Item | reqd |
| `item_name` | Data |  | read_only |
| `resource_uom` | Link | UOM | reqd |
| `qty_per_boq_unit` | Float |  | reqd |
| `wastage_pct` | Percent |  |  |
| `cost_rate` | Currency |  | reqd |
| `amount` | Currency |  | read_only |
| `rate_source` | Select | Manual / Import / Item Price / Last PI / Last PO / Weighted Average / Supplier-Specific / Project-Specific / Resource Price History / Last Price History / Template |  |
| `supplier` | Link | Supplier |  |
| `remarks` | Small Text |  |  |

### BOQ Header (`boq_header/boq_header.json`) - 21 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `project` | Link | Project | reqd, hidden, read_only |
| `project_name` | Data |  | read_only |
| `boq_type` | Select | Tender / Contract / Variation |  |
| `contract_mode` | Select | Private Fixed BOQ / Government Direct (Indicative BOQ) |  |
| `physical_unit_roster_enabled` | Check |  |  |
| `expected_physical_unit_count` | Int |  |  |
| `employer_authority_name` | Data |  |  |
| `contract_ref` | Data |  |  |
| `rate_change_threshold_pct` | Percent |  |  |
| `status` | Select | Draft / Pricing / Frozen / Locked |  |
| `version` | Int |  |  |
| `title` | Data |  |  |
| `total_contract_value` | Currency |  | read_only |
| `total_estimated_value` | Currency |  | read_only |
| `total_budgeted_cost` | Currency |  | read_only |
| `total_revised_budget_cost` | Currency |  | read_only |
| `total_revised_value` | Currency |  | read_only |
| `total_certified_value` | Currency |  | read_only |
| `last_approved_ipc` | Link | IPC Calculation | read_only |
| `locked_by` | Link | User | hidden, read_only |
| `locked_date` | Datetime |  | hidden, read_only |

### BOQ Import Batch (`boq_import_batch/boq_import_batch.json`) - 18 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `boq_header` | Link | BOQ Header | reqd |
| `project` | Link | Project | read_only |
| `status` | Select | Preview / Committed / Failed / Cancelled |  |
| `import_mode` | Select | Structured / Semi-Structured / Flat |  |
| `source_file` | Attach |  |  |
| `source_file_name` | Data |  |  |
| `sheet_name` | Data |  |  |
| `sb_counts` | Section Break |  |  |
| `row_count` | Int |  |  |
| `section_count` | Int |  |  |
| `item_count` | Int |  |  |
| `ambiguous_count` | Int |  |  |
| `error_count` | Int |  |  |
| `warning_count` | Int |  |  |
| `sb_review` | Section Break |  |  |
| `errors_json` | Long Text |  |  |
| `warnings_json` | Long Text |  |  |
| `preview_json` | Long Text |  |  |

### BOQ Item (`boq_item/boq_item.json`) - 62 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `sb_identity` | Section Break |  |  |
| `structure` | Link | BOQ Structure | reqd, unique |
| `boq_header` | Link | BOQ Header | reqd |
| `item_type` | Select | Measured Work / Provisional Sum / Prime Cost / Daywork / Contingency / TBD |  |
| `cost_item` | Data |  |  |
| `planned_execution_node` | Link | Execution Breakdown Node | read_only |
| `cb_identity` | Column Break |  |  |
| `owner_page` | Data |  |  |
| `owner_ref_no` | Data |  |  |
| `owner_file_ref` | Data |  |  |
| `is_variation_item` | Check |  | read_only |
| `variation_order` | Link | Variation Order | read_only |
| `sb_import_traceability` | Section Break |  |  |
| `import_batch` | Link | BOQ Import Batch | read_only |
| `import_batch_id` | Data |  | read_only |
| `import_mode` | Select |  / Manual / Structured / Semi-Structured / Flat / Variation | read_only |
| `source_sheet_name` | Data |  | read_only |
| `source_row_no` | Int |  | read_only |
| `source_item_ref` | Data |  | read_only |
| `sb_quantity` | Section Break |  |  |
| `quantity` | Float |  |  |
| `unit` | Link | UOM |  |
| `factor` | Float |  | reqd |
| `has_stages` | Check |  |  |
| `cb_quantity` | Column Break |  |  |
| `est_unit_cost` | Currency |  |  |
| `est_unit_price` | Currency |  |  |
| `contract_unit_price` | Currency |  |  |
| `line_total` | Currency |  | read_only |
| `sb_quantity_revisions` | Section Break |  |  |
| `original_qty` | Float |  | read_only |
| `drawing_revised_qty` | Float |  | read_only |
| `last_scope_revision` | Link | BOQ Quantity Revision | read_only |
| `current_revised_qty` | Float |  | read_only |
| `current_revised_unit_price` | Currency |  | read_only |
| `current_revised_value` | Currency |  | read_only |
| `current_rate_bands_json` | Long Text |  | hidden, read_only |
| `last_quantity_revision` | Link | BOQ Quantity Revision | read_only |
| `cb_quantity_revisions` | Column Break |  |  |
| `pricing_status` | Select | Contract Priced / Pending Pricing / Provisional Rate / Commercially Approved | read_only |
| `budget_status` | Select | Budgeted / Budget Pending | read_only |
| `stage_plan_reconciliation_status` | Select | Not Applicable (Un-Staged) / Balanced / Unallocated Surplus / Over-Allocated | read_only |
| `stage_plan_variance_qty` | Float |  | read_only |
| `sb_cost_estimation` | Section Break |  |  |
| `overhead_pct` | Percent |  |  |
| `profit_pct` | Percent |  |  |
| `cb_cost_estimation` | Column Break |  |  |
| `overhead_amount` | Currency |  | read_only |
| `profit_amount` | Currency |  | read_only |
| `calculated_sell_price` | Currency |  | read_only |
| `est_line_total` | Currency |  | read_only |
| `quantity_executed` | Float |  | read_only |
| `quantity_certified` | Float |  | read_only |
| `sb_future_bidding` | Section Break |  | hidden |
| `sb_future_cost_control` | Section Break |  | hidden |
| `sb_future_progress` | Section Break |  | hidden |
| `sb_future_payment` | Section Break |  | hidden |
| `tender_tax_pct` | Percent |  |  |
| `tender_tax_amount` | Currency |  | read_only |
| `cost_basis` | Select | Manual / Approved Analysis / Legacy Review | read_only |
| `active_cost_analysis` | Link | BOQ Cost Analysis | read_only |
| `manual_cost_snapshot` | Long Text |  | hidden, read_only |

### BOQ Item Stage (`boq_item_stage/boq_item_stage.json`) - 22 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `sb_identity` | Section Break |  |  |
| `boq_item` | Link | BOQ Item | reqd |
| `boq_header` | Link | BOQ Header | reqd |
| `project` | Link | Project | reqd, read_only |
| `boq_structure` | Link | BOQ Structure | reqd |
| `cb_identity` | Column Break |  |  |
| `stage_code` | Data |  |  |
| `stage_name` | Data |  | reqd |
| `stage_status` | Select | Not Started / In Progress / Completed / Certified / On Hold | reqd |
| `stage_plan_status` | Select | Active / Omitted / Closed | read_only |
| `plan_effective_date` | Date |  | read_only |
| `execution_node` | Link | Execution Breakdown Node | read_only |
| `sb_quantities` | Section Break |  |  |
| `planned_qty` | Float |  |  |
| `measured_executed_qty` | Float |  |  |
| `over_plan_qty` | Float |  | read_only |
| `certified_qty` | Float |  |  |
| `percent_complete` | Percent |  |  |
| `legacy_measured_qty` | Float |  | hidden, read_only |
| `legacy_certified_qty` | Float |  | hidden, read_only |
| `sb_notes` | Section Break |  |  |
| `description` | Small Text |  |  |

### BOQ Quantity Revision (`boq_quantity_revision/boq_quantity_revision.json`) - 61 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `sb_identity` | Section Break |  |  |
| `boq_header` | Link | BOQ Header | reqd |
| `boq_structure` | Link | BOQ Structure | reqd |
| `boq_item` | Link | BOQ Item | reqd |
| `variation_order` | Link | Variation Order |  |
| `revision_source_type` | Select | Original Lock / Variation Order / Drawing Revision / Consultant Instruction / Remeasurement / Rate Revision / Standalone Correction |  |
| `source_instruction_key` | Data |  | hidden |
| `cb_identity` | Column Break |  |  |
| `revision_date` | Date |  | reqd |
| `effective_date` | Date |  |  |
| `revision_type` | Select | Original Lock / New Variation Item / New Drawing Work Item / Rate Change Only / Increase Within 25% / Decrease Within 25% / Increase Above 25% / Decrease Above 25% / Omission | reqd |
| `scope_status` | Select | Draft / Scope Approved / Rejected |  |
| `pricing_status` | Select | Not Required / Pending Pricing / Provisional Rate / Commercially Approved |  |
| `status` | Select | Draft / Submitted / Approved / Rejected | reqd |
| `sb_drawing_authority` | Section Break |  |  |
| `drawing_no` | Data |  |  |
| `drawing_revision` | Data |  |  |
| `supersedes_drawing_revision` | Data |  |  |
| `cb_drawing_authority` | Column Break |  |  |
| `authority_name` | Data |  |  |
| `authority_approval_ref` | Data |  |  |
| `authority_approval_date` | Date |  |  |
| `supporting_document` | Attach |  |  |
| `supporting_document_sha256` | Data |  | hidden, read_only |
| `planned_execution_node` | Link | Execution Breakdown Node | read_only |
| `sb_quantity` | Section Break |  |  |
| `previous_qty` | Float |  | reqd |
| `revised_qty` | Float |  | reqd |
| `delta_qty` | Float |  | read_only |
| `delta_from_contract_qty` | Float |  | read_only |
| `cb_quantity` | Column Break |  |  |
| `change_pct` | Percent |  | read_only |
| `change_pct_from_contract` | Percent |  | read_only |
| `rate_change_triggered` | Check |  | read_only |
| `executed_qty_at_revision` | Float |  | read_only |
| `open_po_exposure_flag` | Check |  | read_only |
| `sb_pricing` | Section Break |  |  |
| `rate_application_basis` | Select | Contract Rate Unchanged / Whole Quantity (Retroactive) / Excess Above Tender Qty / Excess Above Threshold / Prospective From Effective Qty |  |
| `rate_threshold_qty` | Float |  |  |
| `effective_qty` | Float |  |  |
| `contract_unit_price` | Currency |  |  |
| `revised_unit_price` | Currency |  |  |
| `cb_pricing` | Column Break |  |  |
| `previous_value` | Currency |  | read_only |
| `revised_value` | Currency |  | read_only |
| `delta_value` | Currency |  | read_only |
| `rate_bands_json` | Long Text |  | hidden, read_only |
| `sb_reason` | Section Break |  |  |
| `rate_change_justification` | Small Text |  |  |
| `reason` | Small Text |  |  |
| `cb_reason` | Column Break |  |  |
| `owner_page` | Data |  |  |
| `owner_ref_no` | Data |  |  |
| `owner_file_ref` | Data |  |  |
| `sb_approval` | Section Break |  |  |
| `scope_approved_by` | Link | User | read_only |
| `scope_approved_on` | Datetime |  | read_only |
| `approved_by` | Link | User | read_only |
| `approved_on` | Datetime |  | read_only |
| `pricing_factor` | Float |  | read_only |
| `financial_rule_version` | Data |  | read_only |

### BOQ Structure (`boq_structure/boq_structure.json`) - 32 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `sb0` | Section Break |  |  |
| `title` | Data |  | reqd |
| `category` | Data |  |  |
| `wbs_code` | Data |  | read_only |
| `parent_structure` | Link | BOQ Structure |  |
| `boq_header` | Link | BOQ Header | reqd |
| `project` | Link | Project | read_only |
| `item_count` | Int |  | read_only |
| `total_contract_value` | Currency |  | read_only |
| `total_revised_value` | Currency |  | read_only |
| `total_budgeted_cost` | Currency |  | read_only |
| `cb0` | Column Break |  |  |
| `is_group` | Check |  |  |
| `description` | Small Text |  |  |
| `description_ar` | Small Text |  |  |
| `is_variation_item` | Check |  | read_only |
| `variation_order` | Link | Variation Order | read_only |
| `sb_owner` | Section Break |  |  |
| `owner_page` | Data |  |  |
| `owner_ref_no` | Data |  |  |
| `owner_file_ref` | Data |  |  |
| `sb_import_traceability` | Section Break |  |  |
| `import_batch` | Link | BOQ Import Batch | read_only |
| `import_batch_id` | Data |  | read_only |
| `import_mode` | Select |  / Manual / Structured / Semi-Structured / Flat / Variation | read_only |
| `source_sheet_name` | Data |  | read_only |
| `source_row_no` | Int |  | read_only |
| `source_wbs_code` | Data |  | read_only |
| `wbs_generated_by_system` | Check |  | read_only |
| `lft` | Int |  | hidden, read_only |
| `rgt` | Int |  | hidden, read_only |
| `old_parent` | Link | BOQ Structure | hidden |

### Construction Settings (`construction_settings/construction_settings.json`) - 34 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `enable_scope_context` | Check |  |  |
| `option_b_section` | Section Break |  |  |
| `enable_option_b_report_access_bypass` | Check |  |  |
| `scope_dimensions_section` | Section Break |  |  |
| `enable_scope_company` | Check |  |  |
| `enable_scope_cost_center` | Check |  |  |
| `enable_scope_project` | Check |  |  |
| `enable_scope_department` | Check |  |  |
| `scope_filter_exclusions` | Small Text |  |  |
| `boq_cascade_section` | Section Break |  |  |
| `enable_boq_cascade_filtering` | Select | Off / On / Strict |  |
| `improve_now_rollout_section` | Section Break |  |  |
| `enable_boq_excel_import_preview` | Check |  |  |
| `enable_boq_excel_import_commit` | Check |  |  |
| `enable_boq_wbs_resequence` | Check |  |  |
| `enable_stage_measurement_ui` | Check |  |  |
| `enable_boq_scope_registry` | Check |  |  |
| `enable_bilingual_boq_print` | Check |  |  |
| `enable_variation_orders` | Check |  |  |
| `enable_stage_plan_revisions` | Check |  |  |
| `enable_progress_measurement_ledger` | Check |  |  |
| `enable_ipc_certification` | Check |  |  |
| `enable_project_locations` | Check |  |  |
| `global_export_menu_section` | Section Break |  |  |
| `enable_global_export_menu` | Check |  |  |
| `vfc_form_config_section` | Section Break |  |  |
| `enable_form_config` | Check |  |  |
| `vfc_debug_logging_section` | Section Break |  |  |
| `enable_vfc_debug_logging` | Check |  |  |
| `direct_labor_designations` | Table | Direct Labor Designation |  |
| `section_break_2` | Section Break |  |  |
| `scope_context_settings_help` | HTML | <div class="text-muted small"> /   <p><strong>Scope Context</strong> controls how users interact with multi-company, multi-cost-center environments.</p> /   <ul> /     <li>When enabled, users see Company/Cost Center/Project/Department selectors in the top bar.</li> /     <li>List views and form defaults respect the active scope.</li> /     <li>Use the Scope Dimensions section to choose which dimensions appear in the UI.</li> /     <li>Disable this to restore default Frappe behavior without uninstalling.</li> /   </ul> / </div> |  |
| `scope_hierarchy_section` | Section Break |  |  |
| `scope_hierarchy_ui` | HTML | <p class="text-muted">Loading scope hierarchy...</p> |  |

### Construction Theme (`construction_theme/construction_theme.json`) - 94 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `theme_name` | Data |  | reqd, unique |
| `emoji_icon` | Data |  |  |
| `is_active` | Check |  |  |
| `theme_type` | Select | Construction Light / Construction Dark / Custom Light / Custom Dark | reqd |
| `branding_section` | Section Break |  |  |
| `app_title` | Data |  |  |
| `logo_url` | Attach Image |  |  |
| `favicon` | Attach Image |  |  |
| `column_break_branding_1` | Column Break |  |  |
| `primary_color` | Color |  |  |
| `accent_color` | Color |  |  |
| `danger_color` | Color |  |  |
| `color_scheme` | Select | light / dark |  |
| `features_section` | Section Break |  |  |
| `disable_update_popup` | Check |  |  |
| `hide_help_menu` | Check |  |  |
| `column_break_1` | Column Break |  |  |
| `is_system_theme` | Check |  | read_only |
| `is_default_light` | Check |  |  |
| `is_default_dark` | Check |  |  |
| `description_section` | Section Break |  |  |
| `description` | Small Text |  |  |
| `general_tab` | Tab Break |  |  |
| `accent_primary` | Color |  | reqd |
| `accent_primary_hover` | Color |  |  |
| `accent_secondary` | Color |  |  |
| `column_break_general_1` | Column Break |  |  |
| `sidebar_bg` | Color |  | reqd |
| `surface_bg` | Color |  | reqd |
| `body_bg` | Color |  | reqd |
| `column_break_general_2` | Column Break |  |  |
| `text_primary` | Color |  | reqd |
| `text_secondary` | Color |  |  |
| `border_color` | Color |  |  |
| `login_page_tab` | Tab Break |  |  |
| `login_btn_bg` | Color |  |  |
| `login_btn_text` | Color |  |  |
| `login_btn_hover_bg` | Color |  |  |
| `login_btn_hover_text` | Color |  |  |
| `column_break_login_1` | Column Break |  |  |
| `login_page_bg_type` | Select |  / Solid Color / Background Image |  |
| `login_page_bg_color` | Color |  |  |
| `login_page_bg_image` | Attach Image |  |  |
| `column_break_login_2` | Column Break |  |  |
| `login_box_position` | Select |  / Default / Left / Right |  |
| `login_logo_inside_box` | Check |  |  |
| `login_page_title` | Data |  |  |
| `login_heading_text_color` | Color |  |  |
| `login_tab_bg_color` | Color |  |  |
| `buttons_tab` | Tab Break |  |  |
| `primary_btn_bg` | Color |  |  |
| `primary_btn_text` | Color |  |  |
| `primary_btn_hover_bg` | Color |  |  |
| `primary_btn_hover_text` | Color |  |  |
| `column_break_buttons_1` | Column Break |  |  |
| `secondary_btn_bg` | Color |  |  |
| `secondary_btn_text` | Color |  |  |
| `secondary_btn_hover_bg` | Color |  |  |
| `secondary_btn_hover_text` | Color |  |  |
| `tables_tab` | Tab Break |  |  |
| `table_header_bg` | Color |  |  |
| `table_header_text` | Color |  |  |
| `table_body_bg` | Color |  |  |
| `table_body_text` | Color |  |  |
| `column_break_tables_1` | Column Break |  |  |
| `hide_like_comment` | Check |  |  |
| `mobile_card_view` | Check |  |  |
| `widgets_tab` | Tab Break |  |  |
| `number_card_bg` | Color |  |  |
| `number_card_border` | Color |  |  |
| `number_card_text` | Color |  |  |
| `input_fields_tab` | Tab Break |  |  |
| `input_bg` | Color |  |  |
| `input_border` | Color |  |  |
| `input_text` | Color |  |  |
| `input_label_color` | Color |  |  |
| `navbar_tab` | Tab Break |  |  |
| `navbar_bg` | Color |  | reqd |
| `navbar_text_color` | Color |  |  |
| `footer_tab` | Tab Break |  |  |
| `footer_bg` | Color |  |  |
| `footer_text` | Color |  |  |
| `semantic_colors_tab` | Tab Break |  |  |
| `success_color` | Color |  |  |
| `warning_color` | Color |  |  |
| `error_color` | Color |  |  |
| `preview_tab` | Tab Break |  |  |
| `preview_colors` | JSON |  | read_only |
| `contrast_ratio` | Float |  | read_only |
| `advanced_tab` | Tab Break |  |  |
| `hide_help_button` | Check |  |  |
| `hide_search_bar` | Check |  |  |
| `hide_sidebar` | Check |  |  |
| `custom_css` | Code | CSS |  |

### Contract Bank Guarantee (`contract_bank_guarantee/contract_bank_guarantee.json`) - 66 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `naming_series` | Select | CBG-.##### | reqd |
| `guarantee_key` | Data |  | unique, read_only |
| `status` | Select | Draft / Issued / Partially Reduced / Extended / Renewed / Released / Returned / Liquidated / Cancelled | read_only |
| `bank_guarantee` | Link | Bank Guarantee | reqd, unique |
| `company` | Link | Company | reqd |
| `company_currency` | Link | Currency | read_only |
| `facility_currency` | Link | Currency | read_only |
| `project` | Link | Project | reqd |
| `cost_center` | Link | Cost Center |  |
| `customer` | Link | Customer | reqd |
| `boq_header` | Link | BOQ Header |  |
| `commercial_profile` | Link | Contract Commercial Profile | reqd |
| `contract_reference` | Data |  | reqd |
| `issuing_bank` | Link | Bank | reqd |
| `bank_credit_facility` | Link | Bank Credit Facility | reqd |
| `bank_lg_number` | Data |  | reqd |
| `currency` | Link | Currency | reqd |
| `exchange_rate` | Float |  |  |
| `exchange_rate_reference` | Data |  |  |
| `section_terms` | Section Break |  |  |
| `lg_type` | Select | Bid Bond / Performance Bond / Advance Payment Guarantee / Retention Guarantee | reqd |
| `advance_recovery_policy` | Link | Advance Recovery Policy |  |
| `advance_coverage_ratio` | Float |  |  |
| `advance_floor_amount` | Currency |  |  |
| `issue_date` | Date |  | reqd |
| `expiry_date` | Date |  | reqd |
| `alert_days_before_expiry` | Int |  |  |
| `commission_rate_pct_per_quarter` | Percent |  |  |
| `accepted_by_employer` | Check |  |  |
| `section_amounts` | Section Break |  |  |
| `original_face_value` | Currency |  | reqd |
| `current_active_face_value` | Currency |  | read_only |
| `called_amount` | Currency |  | read_only |
| `called_shortfall_amount` | Currency |  | read_only |
| `cash_margin_pct` | Percent |  |  |
| `initial_cash_margin_amount` | Currency |  | read_only |
| `initial_cash_margin_company_amount` | Currency |  | read_only |
| `current_cash_margin_held` | Currency |  | read_only |
| `margin_refunded` | Currency |  | read_only |
| `margin_applied_on_call` | Currency |  | read_only |
| `margin_account` | Link | Account |  |
| `margin_classification` | Select | Current Asset / Non-current Asset |  |
| `margin_classification_approved_by` | Link | User | read_only |
| `margin_classification_approved_on` | Datetime |  | read_only |
| `bank_account` | Link | Account |  |
| `cumulative_commissions_charged` | Currency |  | read_only |
| `section_cover` | Section Break |  |  |
| `reserved_cover_amount` | Currency |  | read_only |
| `last_cover_release` | Data |  | read_only |
| `last_cover_reserved_on` | Datetime |  | read_only |
| `last_cover_released_on` | Datetime |  | read_only |
| `expiry_notice_state` | Data |  | read_only |
| `last_expiry_alert_on` | Datetime |  | read_only |
| `section_evidence` | Section Break |  |  |
| `lg_scan` | Attach |  |  |
| `lg_scan_sha256` | Data |  | read_only |
| `section_approval` | Section Break |  |  |
| `prepared_by` | Link | User | read_only |
| `prepared_on` | Datetime |  | read_only |
| `finance_verified_by` | Link | User | read_only |
| `finance_verified_on` | Datetime |  | read_only |
| `finance_verification_hash` | Data |  | read_only |
| `guarantee_hash` | Data |  | read_only |
| `last_event_hash` | Data |  | read_only |
| `last_event_on` | Datetime |  | read_only |
| `notes` | Small Text |  |  |

### Contract Commercial Profile (`contract_commercial_profile/contract_commercial_profile.json`) - 69 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `sb_identity` | Section Break |  |  |
| `boq_header` | Link | BOQ Header | reqd, unique |
| `project` | Link | Project | reqd, read_only |
| `contract_reference` | Data |  |  |
| `company` | Link | Company | reqd |
| `customer` | Link | Customer |  |
| `cb_identity` | Column Break |  |  |
| `currency` | Link | Currency | reqd |
| `contract_type` | Select | Government Direct (Indicative BOQ) / Private Fixed BOQ / Re-measured Unit Price / Lump Sum | reqd |
| `priced_per_unit` | Check |  |  |
| `unit_count` | Int |  |  |
| `approval_state` | Select | Draft / Active / Amended | reqd, read_only |
| `sb_valuation_tax` | Section Break |  |  |
| `deduction_mode` | Select | none / weighted | reqd |
| `deduction_calculation_mode` | Select | Manual Verified Summary / Policy Assisted / Policy Enforced | reqd |
| `prices_include_vat` | Check |  |  |
| `vat_rate_pct` | Percent |  |  |
| `vat_regime` | Select | Historical 5% Schedule Tax / Law 157/2025 Existing (36% x 14%) / Law 157/2025 General (14%) / Exempt / Other |  |
| `vat_withholding_applies` | Check |  |  |
| `vat_withholding_regime` | Select | None / Full Employer Withholding (100%) / Government Direct Remittance (20% of VAT) |  |
| `tax_withholding_pct` | Percent |  |  |
| `cb_rounding` | Column Break |  |  |
| `rounding_precision` | Int |  | reqd |
| `rounding_mode` | Select | ROUND_HALF_UP / ROUND_HALF_EVEN | reqd |
| `rounding_tolerance` | Float |  |  |
| `sb_deduction_schedule` | Section Break |  |  |
| `deduction_schedule_revision` | Int |  | read_only |
| `deduction_schedule_hash` | Data |  | read_only |
| `deduction_schedule_effective_from` | Date |  |  |
| `deduction_activated_by` | Link | User | read_only |
| `deduction_activated_on` | Datetime |  | read_only |
| `deduction_activation_cutover` | Link | Contract Deduction Cutover | read_only |
| `deduction_parity_status` | Select |  / Not Checked / Passed / Failed / Recovered To Manual | read_only |
| `deduction_parity_detail` | Small Text |  | read_only |
| `policy_enforced_exception_reference` | Data |  |  |
| `policy_enforced_finance_approved_by` | Link | User | read_only |
| `policy_enforced_finance_approved_on` | Datetime |  | read_only |
| `policy_enforced_commercial_approved_by` | Link | User | read_only |
| `policy_enforced_commercial_approved_on` | Datetime |  | read_only |
| `policy_enforced_attestation_hash` | Data |  | read_only |
| `deduction_rules` | Table | Contract Deduction Rule |  |
| `tax_policy_reference` | Data |  |  |
| `negative_ipc_invoicing_enabled` | Check |  | read_only |
| `require_pre_opening_exception_note` | Check |  |  |
| `sb_policies` | Section Break |  |  |
| `quantity_tolerance_policy` | Link | Contract Quantity Tolerance Policy |  |
| `advance_recovery_policy_reference` | Link | Advance Recovery Policy |  |
| `initial_retention_policy_reference` | Link | Retention Policy |  |
| `final_retention_policy_reference` | Link | Retention Policy |  |
| `cb_governance` | Column Break |  |  |
| `ipc_numbering_policy` | Data |  | reqd |
| `ipc_approval_policy` | Small Text |  |  |
| `effective_from` | Date |  | reqd |
| `effective_to` | Date |  |  |
| `sb_audit` | Section Break |  |  |
| `drafted_by` | Link | User | read_only |
| `activated_by` | Link | User | read_only |
| `activated_on` | Datetime |  | read_only |
| `cb_audit` | Column Break |  |  |
| `finance_reviewed_by` | Link | User | read_only |
| `finance_reviewed_on` | Datetime |  | read_only |
| `deduction_parity_hash` | Data |  | read_only |
| `deduction_schedule_snapshot` | Long Text |  | read_only |
| `vat_segments_json` | Long Text |  | read_only |
| `vat_segments_hash` | Data |  | read_only |
| `vat_review_hash` | Data |  | read_only |
| `deduction_exceptions_json` | Long Text |  | read_only |
| `deduction_exceptions_hash` | Data |  | read_only |
| `vat_review_reference` | Data |  | read_only |

### Contract Deduction Cutover (`contract_deduction_cutover/contract_deduction_cutover.json`) - 32 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `boq_header` | Link | BOQ Header | reqd |
| `commercial_profile` | Link | Contract Commercial Profile | reqd |
| `contract_reference` | Data |  |  |
| `cutover_reference` | Data |  | reqd, unique |
| `cutover_date` | Date |  | reqd |
| `source_mode` | Select | Legacy Summary / Booked Balances / Manual | reqd |
| `legacy_total` | Currency |  |  |
| `openings` | Table | Contract Deduction Opening |  |
| `parity_status` | Select |  / Not Checked / Passed / Failed | read_only |
| `parity_detail` | Small Text |  | read_only |
| `parity_checked_on` | Datetime |  | read_only |
| `status` | Select | Draft / Finance Verified / Applied / Rejected | read_only |
| `finance_verified_by` | Link | User | read_only |
| `finance_verified_on` | Datetime |  | read_only |
| `finance_verification_hash` | Data |  | read_only |
| `commercial_approved_by` | Link | User | read_only |
| `commercial_approved_on` | Datetime |  | read_only |
| `applied_by` | Link | User | read_only |
| `applied_on` | Datetime |  | read_only |
| `rejection_reason` | Small Text |  |  |
| `project` | Link | Project | read_only |
| `currency` | Link | Currency | read_only |
| `schedule_hash` | Data |  | read_only |
| `source_certificate_type` | Data |  | read_only |
| `source_certificate` | Data |  | read_only |
| `source_sequence_no` | Int |  | read_only |
| `source_approved_hash` | Data |  | read_only |
| `source_summary_hash` | Data |  | read_only |
| `reference_shadow_json` | Long Text |  | read_only |
| `reference_shadow_hash` | Data |  | read_only |
| `parity_hash` | Data |  | read_only |
| `recorded_by` | Link | User | read_only |

### Contract Deduction Opening (`contract_deduction_opening/contract_deduction_opening.json`) - 7 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `rule_code` | Data |  | reqd |
| `deduction_type` | Link | Contract Deduction Type |  |
| `summary_bucket` | Data |  |  |
| `opening_cum_amount` | Currency |  | reqd |
| `source` | Select | Legacy Summary / Booked Balance / Manual |  |
| `legacy_amount` | Currency |  |  |
| `note` | Small Text |  |  |

### Contract Deduction Rule (`contract_deduction_rule/contract_deduction_rule.json`) - 32 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `rule_code` | Data |  | reqd |
| `sequence` | Int |  | reqd |
| `deduction_type` | Link | Contract Deduction Type |  |
| `summary_bucket` | Select | Stockpiled Materials (Net) / Materials Price Differences / VAT Added / VAT Withheld / Advance Recovery / Initial Retention / Final Retention / Insurance / Social Insurance / Tax Withholding / Penalty / Liquidated Damages / Commercial Adjustment / Other Deductions / Additions / Tax Adjustment / Reference | reqd |
| `calculation_method` | Select | Cumulative-to-Date Delta / Period Movement | reqd |
| `trigger_cadence` | Select | Every IPC (Automated) / Periodic / Scheduled / Threshold / Progress Window / Manual / Event-Driven | reqd |
| `formula_mode` | Select | Percentage of Base / Tiered / Slab % / Fixed Amount Per Trigger / Manual Verified | reqd |
| `base_reference` | Select | Cumulative Certified Work (Total) / Cumulative Taxable Gross Base / Cumulative Post-Advance Work / Period Certified Work (Total) / Period Taxable Gross Base / Period VAT Added / Referenced Rule Output |  |
| `rate_pct` | Percent |  |  |
| `fixed_amount` | Currency |  |  |
| `slabs_json` | Long Text |  |  |
| `cap_amount_specified` | Check |  |  |
| `cap_amount` | Currency |  |  |
| `cap_pct_of_contract_specified` | Check |  |  |
| `cap_pct_of_contract` | Percent |  |  |
| `effective_from` | Date |  |  |
| `effective_to` | Date |  |  |
| `interval_ipcs` | Int |  |  |
| `interval_months` | Data |  |  |
| `threshold_start_pct` | Percent |  |  |
| `threshold_stop_pct` | Percent |  |  |
| `threshold_apply_mode` | Select | Excess Above Threshold / Whole Eligible Base |  |
| `affects_taxable_base` | Check |  |  |
| `depends_on_rule_code` | Data |  |  |
| `referenced_rule_code` | Data |  |  |
| `override_policy` | Select | Policy Assisted / Policy Enforced | reqd |
| `gl_account_override` | Link | Account |  |
| `release_rule_summary` | Small Text |  |  |
| `opening_cum_amount` | Currency |  |  |
| `principal_limit_specified` | Check |  |  |
| `principal_limit` | Currency |  |  |
| `currency` | Link | Currency |  |

### Contract Deduction Template (`contract_deduction_template/contract_deduction_template.json`) - 7 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `template_name` | Data |  | reqd, unique |
| `company` | Link | Company |  |
| `contract_type` | Data |  |  |
| `currency` | Link | Currency |  |
| `is_active` | Check |  |  |
| `description` | Small Text |  |  |
| `rules` | Table | Contract Deduction Template Rule |  |

### Contract Deduction Template Rule (`contract_deduction_template_rule/contract_deduction_template_rule.json`) - 32 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `rule_code` | Data |  | reqd |
| `sequence` | Int |  | reqd |
| `deduction_type` | Link | Contract Deduction Type |  |
| `summary_bucket` | Select | Stockpiled Materials (Net) / Materials Price Differences / VAT Added / VAT Withheld / Advance Recovery / Initial Retention / Final Retention / Insurance / Social Insurance / Tax Withholding / Penalty / Liquidated Damages / Commercial Adjustment / Other Deductions / Additions / Tax Adjustment / Reference | reqd |
| `calculation_method` | Select | Cumulative-to-Date Delta / Period Movement | reqd |
| `trigger_cadence` | Select | Every IPC (Automated) / Periodic / Scheduled / Threshold / Progress Window / Manual / Event-Driven | reqd |
| `formula_mode` | Select | Percentage of Base / Tiered / Slab % / Fixed Amount Per Trigger / Manual Verified | reqd |
| `base_reference` | Select | Cumulative Certified Work (Total) / Cumulative Taxable Gross Base / Cumulative Post-Advance Work / Period Certified Work (Total) / Period Taxable Gross Base / Period VAT Added / Referenced Rule Output |  |
| `rate_pct` | Percent |  |  |
| `fixed_amount` | Currency |  |  |
| `slabs_json` | Long Text |  |  |
| `cap_amount_specified` | Check |  |  |
| `cap_amount` | Currency |  |  |
| `cap_pct_of_contract_specified` | Check |  |  |
| `cap_pct_of_contract` | Percent |  |  |
| `effective_from` | Date |  |  |
| `effective_to` | Date |  |  |
| `interval_ipcs` | Int |  |  |
| `interval_months` | Data |  |  |
| `threshold_start_pct` | Percent |  |  |
| `threshold_stop_pct` | Percent |  |  |
| `threshold_apply_mode` | Select | Excess Above Threshold / Whole Eligible Base |  |
| `affects_taxable_base` | Check |  |  |
| `depends_on_rule_code` | Data |  |  |
| `referenced_rule_code` | Data |  |  |
| `override_policy` | Select | Policy Assisted / Policy Enforced | reqd |
| `gl_account_override` | Link | Account |  |
| `release_rule_summary` | Small Text |  |  |
| `opening_cum_amount` | Currency |  |  |
| `principal_limit_specified` | Check |  |  |
| `principal_limit` | Currency |  |  |
| `currency` | Link | Currency |  |

### Contract Deduction Type (`contract_deduction_type/contract_deduction_type.json`) - 10 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `deduction_code` | Data |  | reqd, unique |
| `deduction_name_en` | Data |  | reqd |
| `deduction_name_ar` | Data |  |  |
| `accounting_class` | Select | Refundable / Releasable Held Fund / Advance Amortization / Tax / Authority Remittance Clearing / Non-Refundable Backcharge / Expense / Contractual Addition | reqd |
| `summary_bucket` | Select | Stockpiled Materials (Net) / Materials Price Differences / VAT Added / VAT Withheld / Advance Recovery / Initial Retention / Final Retention / Insurance / Social Insurance / Tax Withholding / Penalty / Liquidated Damages / Commercial Adjustment / Other Deductions / Additions / Tax Adjustment / Reference | reqd |
| `affects_taxable_base` | Check |  |  |
| `is_releasable` | Check |  |  |
| `lg_replacement_allowed` | Check |  |  |
| `default_gl_account_role` | Data |  |  |
| `description` | Small Text |  |  |

### Contract Held-Fund Pool (`contract_held_fund_pool/contract_held_fund_pool.json`) - 51 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `naming_series` | Select | CHFP-.##### | reqd |
| `pool_key` | Data |  | reqd, unique, read_only |
| `status` | Select | Draft Opening / Active / Closed / Cancelled | reqd, read_only |
| `company` | Link | Company | reqd, read_only |
| `project` | Link | Project | reqd, read_only |
| `customer` | Link | Customer | reqd, read_only |
| `boq_header` | Link | BOQ Header | reqd, read_only |
| `commercial_profile` | Link | Contract Commercial Profile | reqd, read_only |
| `contract_reference` | Data |  | reqd, read_only |
| `currency` | Link | Currency | reqd, read_only |
| `company_currency` | Link | Currency | reqd, read_only |
| `section_pool` | Section Break |  |  |
| `rule_code` | Data |  | reqd, read_only |
| `deduction_type` | Link | Contract Deduction Type | read_only |
| `summary_bucket` | Data |  | reqd, read_only |
| `pool_code` | Data |  | reqd, read_only |
| `pool_name` | Data |  | read_only |
| `accounting_class` | Data |  | read_only |
| `release_rule_summary` | Small Text |  | read_only |
| `section_ledger` | Section Break |  |  |
| `receivable_account` | Link | Account | reqd, read_only |
| `cost_center` | Link | Cost Center | read_only |
| `opening_booked_balance` | Currency |  | reqd, read_only |
| `opening_certified_balance` | Currency |  | read_only |
| `opening_as_of_date` | Date |  | reqd, read_only |
| `opening_source` | Select | GL Reconciliation | read_only |
| `opening_reconciliation_reference` | Data |  | read_only |
| `opening_evidence` | Attach |  | read_only |
| `opening_evidence_sha256` | Data |  | read_only |
| `cutover` | Link | Contract Deduction Cutover | read_only |
| `cutover_reference` | Data |  | read_only |
| `schedule_hash` | Data |  | read_only |
| `section_verification` | Section Break |  |  |
| `prepared_by` | Link | User | read_only |
| `prepared_on` | Datetime |  | read_only |
| `opening_verified_by` | Link | User | read_only |
| `opening_verified_on` | Datetime |  | read_only |
| `opening_verification_hash` | Data |  | read_only |
| `section_balances` | Section Break |  |  |
| `booked_withholdings` | Currency |  | read_only |
| `settled_releases` | Currency |  | read_only |
| `active_reservations` | Currency |  | read_only |
| `available_amount` | Currency |  | read_only |
| `certified_cumulative` | Currency |  | read_only |
| `certified_awaiting_booking` | Currency |  | read_only |
| `certified_over_booked` | Currency |  | read_only |
| `gl_balance` | Currency |  | read_only |
| `reconciliation_difference` | Currency |  | read_only |
| `last_reconciled_on` | Datetime |  | read_only |
| `last_reconciled_by` | Link | User | read_only |
| `notes` | Small Text |  |  |

### Contract Held-Fund Release (`contract_held_fund_release/contract_held_fund_release.json`) - 75 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `naming_series` | Select | CHFR-.##### | reqd |
| `pool` | Link | Contract Held-Fund Pool | reqd, read_only |
| `pool_key` | Data |  | reqd, read_only |
| `status` | Select | Draft / Pending Finance Verification / Finance Verified / Approved / Settled / Cancelled | reqd, read_only |
| `settlement_state` | Select | Not Settled / Settled / Reversed | reqd, read_only |
| `idempotency_key` | Data |  | reqd, unique |
| `release_reference` | Data |  | reqd |
| `company` | Link | Company | reqd, read_only |
| `project` | Link | Project | reqd, read_only |
| `customer` | Link | Customer | reqd, read_only |
| `boq_header` | Link | BOQ Header | reqd, read_only |
| `commercial_profile` | Link | Contract Commercial Profile | reqd, read_only |
| `contract_reference` | Data |  | reqd, read_only |
| `currency` | Link | Currency | reqd, read_only |
| `section_release` | Section Break |  |  |
| `release_trigger` | Select | Initial Handover / Final Handover + DLP / Social Insurance Clearance / Custom Multi-Tranche | reqd |
| `tranche_reference` | Data |  | reqd |
| `tranche_number` | Int |  |  |
| `settlement_path` | Select | Cash Release / Defect Offset / Cash Against Retention LG | reqd |
| `release_amount` | Currency |  | reqd |
| `cash_amount` | Currency |  |  |
| `offset_amount` | Currency |  |  |
| `bank_account` | Link | Account |  |
| `offset_expense_account` | Link | Account |  |
| `retention_guarantee` | Link | Contract Bank Guarantee |  |
| `lg_cover_reserved` | Check |  | read_only |
| `lg_cover_reserved_amount` | Currency |  | read_only |
| `lg_cover_hash` | Data |  | read_only |
| `lg_cover_retired` | Check |  | read_only |
| `lg_cover_retired_amount` | Currency | currency | read_only |
| `lg_cover_retired_on` | Datetime |  | read_only |
| `lg_cover_retired_by` | Link | User | read_only |
| `lg_cover_retirement_ref` | Data |  | read_only |
| `lg_cover_retirement_bank_ref` | Data |  | read_only |
| `lg_cover_retirement_hash` | Data |  | read_only |
| `eligibility_date` | Date |  | reqd |
| `eligibility_reference` | Data |  | reqd |
| `posting_date` | Date |  | reqd |
| `section_evidence` | Section Break |  |  |
| `supporting_evidence` | Attach |  |  |
| `evidence_sha256` | Data |  | read_only |
| `evidence_reference` | Data |  | reqd |
| `evidence_date` | Date |  | reqd |
| `section_preparation` | Section Break |  |  |
| `prepared_by` | Link | User | read_only |
| `prepared_on` | Datetime |  | read_only |
| `section_finance` | Section Break |  |  |
| `finance_verified_by` | Link | User | read_only |
| `finance_verified_on` | Datetime |  | read_only |
| `finance_verification_hash` | Data |  | read_only |
| `section_approval` | Section Break |  |  |
| `commercial_approved_by` | Link | User | read_only |
| `commercial_approved_on` | Datetime |  | read_only |
| `approval_hash` | Long Text |  | read_only |
| `reservation_active` | Check |  | read_only |
| `reserved_amount` | Currency |  | read_only |
| `section_settlement` | Section Break |  |  |
| `settlement_voucher_type` | Link | DocType | read_only |
| `settlement_voucher_no` | Dynamic Link | settlement_voucher_type | read_only |
| `settlement_posting_date` | Date |  | read_only |
| `settled_amount` | Currency |  | read_only |
| `settlement_hash` | Data |  | read_only |
| `settlement_request_hash` | Data |  | read_only |
| `previous_settlement_voucher_type` | Link | DocType | read_only |
| `previous_settlement_voucher_no` | Dynamic Link | previous_settlement_voucher_type | read_only |
| `previous_settlement_hash` | Data |  | read_only |
| `section_cancellation` | Section Break |  |  |
| `cancelled_by` | Link | User | read_only |
| `cancelled_on` | Datetime |  | read_only |
| `cancellation_reason` | Small Text |  |  |
| `reversal_voucher_type` | Link | DocType | read_only |
| `reversal_voucher_no` | Dynamic Link | reversal_voucher_type | read_only |
| `reversed_on` | Datetime |  | read_only |
| `operation_fingerprint` | Long Text |  | read_only |
| `notes` | Small Text |  |  |

### Contract LG Amendment (`contract_lg_amendment/contract_lg_amendment.json`) - 47 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `naming_series` | Select | CLGA-.##### | reqd |
| `event_key` | Data |  | unique, read_only |
| `guarantee` | Link | Contract Bank Guarantee | reqd |
| `bank_credit_facility` | Link | Bank Credit Facility |  |
| `company` | Link | Company |  |
| `project` | Link | Project |  |
| `currency` | Link | Currency |  |
| `company_currency` | Link | Currency |  |
| `event_type` | Select | Issuance / Quarterly Renewal / Extension / Progressive IPC Reduction / Cash Margin Release / Full Release / Return of Original LG / Employer Liquidation (Call) / Expiry Lapse (No Release) | reqd |
| `status` | Select | Draft / Posted / Reversed | read_only |
| `bank_reference` | Data |  | reqd |
| `effective_date` | Date |  | reqd |
| `posting_date` | Date |  |  |
| `section_effect` | Section Break |  |  |
| `face_before` | Currency |  | read_only |
| `face_after` | Currency |  | read_only |
| `face_delta` | Currency |  | read_only |
| `margin_before` | Currency |  | read_only |
| `margin_after` | Currency |  | read_only |
| `margin_delta` | Currency |  | read_only |
| `commission_amount` | Currency |  | read_only |
| `called_amount` | Currency |  | read_only |
| `called_margin_applied` | Currency |  | read_only |
| `called_shortfall_amount` | Currency |  | read_only |
| `expiry_before` | Date |  | read_only |
| `expiry_after` | Date |  | read_only |
| `status_before` | Data |  | read_only |
| `status_after` | Data |  | read_only |
| `section_chain` | Section Break |  |  |
| `prior_event_hash` | Data |  | read_only |
| `event_hash` | Data |  | read_only |
| `journal_entry` | Link | Journal Entry | read_only |
| `reduction_request` | Link | Contract LG Reduction Request |  |
| `section_evidence` | Section Break |  |  |
| `evidence_reference` | Data |  |  |
| `evidence_sha256` | Data |  |  |
| `supporting_evidence` | Attach |  |  |
| `section_audit` | Section Break |  |  |
| `called_total_before` | Currency |  | read_only |
| `margin_refunded_before` | Currency |  | read_only |
| `commissions_before` | Currency |  | read_only |
| `prepared_by` | Link | User | read_only |
| `prepared_on` | Datetime |  | read_only |
| `reversed_by` | Link | User | read_only |
| `reversed_on` | Datetime |  | read_only |
| `reversal_reason` | Small Text |  | read_only |
| `notes` | Small Text |  |  |

### Contract LG Reduction Request (`contract_lg_reduction_request/contract_lg_reduction_request.json`) - 25 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `naming_series` | Select | CLGR-.##### | reqd |
| `guarantee` | Link | Contract Bank Guarantee | reqd |
| `company` | Link | Company |  |
| `project` | Link | Project |  |
| `currency` | Link | Currency |  |
| `status` | Select | Requested / Bank Endorsed / Partially Endorsed / Rejected / Cancelled | read_only |
| `certificate_type` | Link | DocType |  |
| `certificate` | Dynamic Link | certificate_type |  |
| `section_terms` | Section Break |  |  |
| `remaining_principal` | Currency |  | read_only |
| `required_cover` | Currency |  | read_only |
| `eligible_recoveries` | Currency |  | read_only |
| `outstanding_requests` | Currency |  | read_only |
| `requested_amount` | Currency |  | read_only |
| `endorsed_amount` | Currency |  | read_only |
| `section_evidence` | Section Break |  |  |
| `bank_request_reference` | Data |  |  |
| `evidence_reference` | Data |  |  |
| `effective_date` | Date |  |  |
| `last_event` | Link | Contract LG Amendment | read_only |
| `bank_reference` | Data |  | read_only |
| `section_audit` | Section Break |  |  |
| `prepared_by` | Link | User | read_only |
| `prepared_on` | Datetime |  | read_only |
| `notes` | Small Text |  |  |

### Contract Quantity Tolerance Policy (`contract_quantity_tolerance_policy/contract_quantity_tolerance_policy.json`) - 16 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `boq_header` | Link | BOQ Header | reqd |
| `project` | Link | Project | reqd, read_only |
| `commercial_profile` | Link | Contract Commercial Profile |  |
| `effective_date` | Date |  | reqd |
| `cb_limits` | Column Break |  |  |
| `tolerance_reference_qty` | Select | Original Tender Qty / Baseline Lock Qty / Revised Approved Qty | reqd |
| `increase_tolerance_pct` | Percent |  | reqd |
| `decrease_tolerance_pct` | Percent |  | reqd |
| `vo_attention_threshold` | Percent |  | reqd |
| `sb_rates` | Section Break |  |  |
| `rate_treatment_within_tolerance` | Select | Contract Rate Unchanged / Banded Revision Engine | reqd |
| `rate_treatment_beyond_tolerance` | Select | Require Approved Revised Rate / VO / Allow Authorized Provisional Rate / Contract Rate Until Amended | reqd |
| `cb_provisional` | Column Break |  |  |
| `provisional_rate_authorization` | Check |  |  |
| `provisional_rate_ceiling` | Percent |  |  |
| `notes` | Small Text |  |  |

### Correlated Mandate (`correlated_mandate/correlated_mandate.json`) - 25 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `mandate_id` | Data |  | reqd, unique |
| `user` | Link | User | reqd |
| `template_id` | Data |  | reqd |
| `persona` | Data |  |  |
| `state` | Select | Active / Suspended / Revoked | reqd |
| `company` | Link | Company | reqd |
| `project` | Link | Project | reqd |
| `department` | Link | Department |  |
| `package` | Data |  |  |
| `zone` | Data |  |  |
| `boq_header` | Link | BOQ Header |  |
| `execution_node` | Data |  |  |
| `cost_center` | Link | Cost Center |  |
| `warehouse_scope` | Small Text |  |  |
| `account_scope` | Small Text |  |  |
| `supplier_scope` | Small Text |  |  |
| `dimensions_json` | Code |  |  |
| `currency` | Data |  |  |
| `monetary_limit` | Currency |  |  |
| `starts_at` | Datetime |  | reqd |
| `ends_at` | Datetime |  | reqd |
| `policy_revision` | Int |  | reqd |
| `source` | Data |  |  |
| `requested_by` | Link | User |  |
| `approved_by` | Link | User |  |

### Correlated Mandate Policy (`correlated_mandate_policy/correlated_mandate_policy.json`) - 2 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `enabled` | Check |  |  |
| `policy_revision` | Int |  | reqd |

### CostItem (`costitem/cost_item.json`) - 9 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `cost_item_code` | Data |  | reqd, unique |
| `category` | Link | CostCategory |  |
| `title` | Data |  | reqd |
| `description` | Text |  |  |
| `unit` | Link | UOM | reqd |
| `base_productivity` | Float |  |  |
| `default_wastage_pct` | Percent |  |  |
| `status` | Select | Active / Deprecated / Pending Review |  |
| `total_direct_cost` | Currency |  | read_only |

### Direct Labor Designation (`direct_labor_designation/direct_labor_designation.json`) - 2 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `designation` | Link | Designation | reqd |
| `boq_requirement` | Select | Mandatory / Optional / Not Applicable | reqd |

### Execution Breakdown Node (`execution_breakdown_node/execution_breakdown_node.json`) - 9 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `sb_identity` | Section Break |  |  |
| `project` | Link | Project | reqd, read_only |
| `company` | Link | Company | reqd, read_only |
| `ebs_code` | Data |  | read_only |
| `cb_identity` | Column Break |  |  |
| `title` | Data |  | reqd |
| `parent_node` | Link | Execution Breakdown Node |  |
| `is_group` | Check |  |  |
| `disabled` | Check |  |  |

### Execution Code Counter (`execution_code_counter/execution_code_counter.json`) - 2 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `project` | Link | Project | reqd, unique, read_only |
| `last_issued` | Long Int |  | reqd, read_only |

### Execution Mapping Audit (`execution_mapping_audit/execution_mapping_audit.json`) - 29 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `sb_target` | Section Break |  |  |
| `target_doctype` | Select | BOQ Item / BOQ Item Stage | reqd, read_only |
| `target_name` | Data |  | reqd, read_only |
| `project` | Link | Project | reqd, read_only |
| `cb_target` | Column Break |  |  |
| `boq_header` | Data |  | reqd, read_only |
| `boq_item` | Data |  | reqd, read_only |
| `action` | Select | set / change / clear / set_on_create / inherit_on_create / initial_historical_map | reqd, read_only |
| `sb_historical` | Section Break |  |  |
| `is_historical_assignment` | Check |  | read_only |
| `historical_trigger` | Small Text |  | read_only |
| `cb_historical` | Column Break |  |  |
| `stage_status_snapshot` | Data |  | read_only |
| `measured_qty_snapshot` | Float |  | read_only |
| `certified_qty_snapshot` | Float |  | read_only |
| `sb_transition` | Section Break |  |  |
| `old_node` | Data |  | read_only |
| `old_ebs_code` | Data |  | read_only |
| `old_title` | Data |  | read_only |
| `old_path_snapshot` | Small Text |  | read_only |
| `cb_transition` | Column Break |  |  |
| `new_node` | Data |  | read_only |
| `new_ebs_code` | Data |  | read_only |
| `new_title` | Data |  | read_only |
| `new_path_snapshot` | Small Text |  | read_only |
| `sb_actor` | Section Break |  |  |
| `reason` | Small Text |  | read_only |
| `changed_by` | Link | User | reqd, read_only |
| `changed_on` | Datetime |  | reqd, read_only |

### Form Layout Profile (`form_layout_profile/form_layout_profile.json`) - 13 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `reference_doctype` | Link | DocType | reqd |
| `profile_name` | Data |  | reqd |
| `cb_meta` | Column Break |  |  |
| `enabled` | Check |  |  |
| `is_default` | Check |  |  |
| `is_system` | Check |  | read_only |
| `sb_targeting` | Section Break |  |  |
| `for_role` | Link | Role |  |
| `for_user` | Link | User |  |
| `priority` | Int |  |  |
| `layout_version` | Int |  | reqd |
| `sb_layout` | Section Break |  |  |
| `sections_json` | JSON |  |  |

### IPC Adjustment (`ipc_adjustment/ipc_adjustment.json`) - 47 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `sb_target` | Section Break |  |  |
| `source_certificate_type` | Select | IPC Calculation / IPC Contract Certificate | reqd |
| `original_ipc_calculation` | Link | IPC Calculation |  |
| `original_contract_certificate` | Link | IPC Contract Certificate |  |
| `boq_header` | Link | BOQ Header | reqd, read_only |
| `project` | Link | Project | reqd, read_only |
| `company` | Link | Company | reqd, read_only |
| `customer` | Link | Customer | read_only |
| `currency` | Link | Currency | reqd, read_only |
| `contract_reference` | Data |  | read_only |
| `cb_classification` | Column Break |  |  |
| `adjustment_type` | Select | Item Qty/Value Correction / Financial Deduction/Retention Adjustment / Item Reversal / Full Certificate Supersession | reqd |
| `financial_effect` | Select | Carry Into Next IPC / Issue Supplementary/Credit Invoice / Supersede Prior Unsettled Invoice | reqd |
| `status` | Select | Draft / Pending Finance Review / Approved / Rejected | reqd, read_only |
| `reason` | Small Text |  | reqd |
| `supporting_evidence` | Attach |  |  |
| `supporting_evidence_hash` | Data |  | read_only |
| `rejection_reason` | Small Text |  | read_only |
| `sb_items` | Section Break |  |  |
| `affected_boq_items` | Table | IPC Adjustment Item |  |
| `sb_financials` | Section Break |  |  |
| `prior_approved_gross` | Currency |  | read_only |
| `adjusted_gross` | Currency |  | read_only |
| `gross_variance` | Currency |  | read_only |
| `prior_approved_net_payable` | Currency |  | read_only |
| `adjusted_net_payable` | Currency |  |  |
| `adjusted_net_payable_is_manual` | Check |  |  |
| `variance` | Currency |  | read_only |
| `cb_deltas` | Column Break |  |  |
| `advance_recovery_delta` | Currency |  |  |
| `initial_retention_delta` | Currency |  |  |
| `final_retention_delta` | Currency |  |  |
| `prior_approved_values_json` | Long Text |  | read_only |
| `adjusted_values_json` | Long Text |  | read_only |
| `sb_linkage` | Section Break |  |  |
| `replacement_ipc_calculation` | Link | IPC Calculation | read_only |
| `replacement_contract_certificate` | Link | IPC Contract Certificate | read_only |
| `linked_sales_invoice_or_credit_note` | Data |  | read_only |
| `sb_audit` | Section Break |  |  |
| `prepared_by` | Link | User | read_only |
| `finance_verified_by` | Link | User | read_only |
| `finance_verified_on` | Datetime |  | read_only |
| `finance_verified_snapshot_sha256` | Data |  | read_only |
| `cb_audit` | Column Break |  |  |
| `commercial_approver` | Link | User | read_only |
| `commercial_approval_time` | Datetime |  | read_only |
| `approved_snapshot_sha256` | Data |  | read_only |

### IPC Adjustment Item (`ipc_adjustment_item/ipc_adjustment_item.json`) - 10 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `boq_item` | Link | BOQ Item | reqd |
| `boq_header` | Link | BOQ Header | read_only |
| `prior_approved_qty` | Float |  | read_only |
| `adjusted_qty` | Float |  |  |
| `delta_qty` | Float |  | read_only |
| `prior_approved_value` | Currency |  | read_only |
| `adjusted_value` | Currency |  |  |
| `variance_value` | Currency |  | read_only |
| `negative_classification` | Select | None / Quantity Movement / Value Movement / Commercial Adjustment |  |
| `item_reason` | Small Text |  |  |

### IPC Advance Settlement Evidence (`ipc_advance_settlement_evidence/ipc_advance_settlement_evidence.json`) - 19 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `evidence_key` | Data |  | reqd, unique, hidden, read_only |
| `invoice` | Data |  | reqd |
| `company` | Link | Company | reqd |
| `classification` | Select | Order Advance / Separate Party Advance / Unallocated Advance / Cash | reqd |
| `status` | Select | Active / Reversed / Superseded | reqd |
| `voucher_section` | Section Break |  |  |
| `voucher_type` | Link | DocType | reqd |
| `voucher_no` | Dynamic Link | voucher_type | reqd |
| `voucher_detail_no` | Data |  | read_only |
| `allocation_key` | Data |  | hidden, read_only |
| `source_section` | Section Break |  |  |
| `source_voucher_type` | Link | DocType | read_only |
| `source_voucher_no` | Dynamic Link | source_voucher_type | read_only |
| `amount` | Currency |  | reqd |
| `effective_date` | Date |  | reqd |
| `reversal_section` | Section Break |  |  |
| `reversed_on` | Datetime |  | read_only |
| `reason` | Small Text |  | read_only |
| `native_evidence` | Long Text |  | read_only |

### IPC Calculation (`ipc_calculation/ipc_calculation.json`) - 124 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `sb_context` | Section Break |  |  |
| `project` | Link | Project | reqd |
| `boq_header` | Link | BOQ Header | reqd |
| `commercial_profile` | Link | Contract Commercial Profile | reqd |
| `company` | Link | Company | reqd, read_only |
| `customer` | Link | Customer | read_only |
| `currency` | Link | Currency | reqd, read_only |
| `cb_period` | Column Break |  |  |
| `ipc_number` | Data |  | reqd |
| `sequence_no` | Int |  | reqd |
| `is_opening_baseline` | Check |  |  |
| `opening_external_invoiced_total` | Currency | currency |  |
| `opening_external_collected_total` | Currency | currency |  |
| `opening_external_ar_balance` | Currency | currency | read_only |
| `opening_external_reconciliation_ref` | Data |  |  |
| `opening_external_reconciliation_evidence` | Attach |  |  |
| `previous_approved_ipc` | Link | IPC Calculation | read_only |
| `supersedes_ipc` | Link | IPC Calculation | read_only |
| `superseded_by_ipc` | Link | IPC Calculation | read_only |
| `ipc_period_start` | Date |  | reqd |
| `ipc_period_end` | Date |  | reqd |
| `status` | Select | Draft / Submitted for Certification / Returned / Consultant Signed — Pending Commercial Approval / Pending Reconciliation / Commercial Approved / Opening Locked / Rejected / Superseded | reqd, read_only |
| `invoicing_status` | Select | Not Applicable (Opening) / Pending Invoice / Draft Invoice Linked / Invoiced / Zero-Net Closed / Invoice Cancelled — Re-issue Required | reqd, read_only |
| `sb_cutoff` | Section Break |  |  |
| `cutoff_date` | Date |  |  |
| `cutoff_end_timestamp` | Datetime |  | read_only |
| `site_timezone` | Data |  | read_only |
| `observed_at` | Datetime |  | read_only |
| `pre_opening_history_unavailable` | Check |  | read_only |
| `pre_opening_exception_note` | Small Text |  |  |
| `pre_opening_exception_approved_by` | Link | User | read_only |
| `cb_profile_snap` | Column Break |  |  |
| `deduction_mode_snapshot` | Select | none / weighted | read_only |
| `prices_include_vat_snapshot` | Check |  | read_only |
| `vat_rate_pct_snapshot` | Percent |  | read_only |
| `vat_regime_snapshot` | Data |  | read_only |
| `vat_withholding_applies_snapshot` | Check |  | read_only |
| `vat_withholding_regime_snapshot` | Data |  | read_only |
| `rounding_precision_snapshot` | Int |  | read_only |
| `rounding_mode_snapshot` | Data |  | read_only |
| `contract_certificate` | Link | IPC Contract Certificate | read_only |
| `linked_sales_invoice` | Data |  | read_only |
| `active_invoice_lock` | Data |  | hidden, read_only |
| `invoice_link_audit` | Table | IPC Invoice Link Audit | read_only |
| `sb_items` | Section Break |  |  |
| `items` | Table | IPC Calculation Item | reqd |
| `sb_financial_summary` | Section Break |  |  |
| `cumulative_gross_before_deductions` | Currency |  | read_only |
| `cumulative_progress_deductions` | Currency |  | read_only |
| `cumulative_net_certified_work` | Currency |  | read_only |
| `prior_cumulative_net_certified_work` | Currency |  | read_only |
| `period_net_certified_work` | Currency |  | read_only |
| `cb_net_totals` | Column Break |  |  |
| `system_calculated_net_payable` | Currency |  | read_only |
| `submitted_net_payable` | Currency |  | read_only |
| `owner_certified_net_payable` | Currency |  | read_only |
| `approved_net_payable` | Currency |  | read_only |
| `cumulative_prior_net_payable` | Currency |  | read_only |
| `cumulative_current_net_payable` | Currency |  | read_only |
| `closing_advance_balance_snapshot` | Currency |  | read_only |
| `closing_initial_retention_balance_snapshot` | Currency |  | read_only |
| `closing_final_retention_balance_snapshot` | Currency |  | read_only |
| `closing_balances_snapshotted` | Check |  | hidden, read_only |
| `financial_summary` | Table | IPC Financial Summary | reqd |
| `sb_deductions` | Section Break |  |  |
| `deduction_engine_version` | Data |  | read_only |
| `deduction_calculation_mode_snapshot` | Data |  | read_only |
| `deduction_schedule_hash` | Data |  | read_only |
| `deduction_schedule_snapshot` | Long Text |  | read_only |
| `deduction_parity_status` | Data |  | read_only |
| `taxable_base_period_snapshot` | Currency |  | read_only |
| `taxable_base_cum_snapshot` | Currency |  | read_only |
| `tax_withholding_pct_snapshot` | Percent |  | read_only |
| `negative_supply_route` | Select |  / None / Pending Reconciliation / Carry Forward | read_only |
| `negative_supply_carry` | Link | IPC Negative Supply Carry | read_only |
| `deduction_lines` | Table | IPC Deduction Line |  |
| `sb_owner_evidence` | Section Break |  |  |
| `owner_ipc_reference` | Data |  |  |
| `owner_ipc_document` | Attach |  |  |
| `owner_ipc_document_hash` | Data |  | read_only |
| `consultant_certified_date` | Date |  |  |
| `certification_basis` | Select |  / Internal Only / External Recorded / External Signed Document |  |
| `external_certifier_name` | Data |  |  |
| `external_certifier_role` | Data |  |  |
| `external_certification_channel` | Data |  |  |
| `cb_override` | Column Break |  |  |
| `net_override_amount` | Currency |  | read_only |
| `net_override_reason_code` | Select |  / Consultant Disputed Qty / Rate Pending / Owner Deduction Format / Retention Adjustment / Rounding / Committee Cap / Advance Adjustment / Other |  |
| `net_override_reason` | Small Text |  |  |
| `return_reason` | Small Text |  |  |
| `rejection_reason` | Small Text |  |  |
| `sb_snapshots` | Section Break |  |  |
| `measurement_snapshots` | Table | IPC Measurement Snapshot |  |
| `source_response_snapshot` | Long Text |  | read_only |
| `source_response_hash` | Data |  | read_only |
| `evidence_manifest_hash` | Data |  | read_only |
| `sb_audit` | Section Break |  |  |
| `prepared_by` | Link | User | read_only |
| `submitted_by` | Link | User | read_only |
| `submitted_on` | Datetime |  | read_only |
| `consultant_recorded_by` | Link | User | read_only |
| `consultant_recorded_on` | Datetime |  | read_only |
| `cb_approvals` | Column Break |  |  |
| `qs_reconciled_by` | Link | User | read_only |
| `qs_reconciled_on` | Datetime |  | read_only |
| `commercial_approver` | Link | User | read_only |
| `commercial_approval_time` | Datetime |  | read_only |
| `finance_verified_by` | Link | User | read_only |
| `finance_verified_on` | Datetime |  | read_only |
| `finance_verification_hash` | Data |  | read_only |
| `finance_attested_by` | Link | User | read_only |
| `finance_attested_on` | Datetime |  | read_only |
| `finance_attested_snapshot_sha256` | Data |  | read_only |
| `finance_attestation_reference` | Data |  |  |
| `valuation_rule_version` | Data |  | read_only |
| `applied_adjustment_names_json` | Long Text |  | read_only |
| `approved_snapshot_sha256` | Data |  | read_only |
| `taxable_base_period_effective_snapshot` | Currency |  | read_only |
| `vat_segments_snapshot` | Long Text |  | read_only |
| `vat_segments_hash` | Data |  | read_only |
| `negative_supply_base_snapshot` | Currency |  | read_only |
| `negative_supply_tax_regime_snapshot` | Data |  | read_only |
| `negative_supply_vat_rate_snapshot` | Percent |  | read_only |
| `negative_supply_carry_amount_snapshot` | Currency |  | read_only |

### IPC Calculation Item (`ipc_calculation_item/ipc_calculation_item.json`) - 73 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `boq_item` | Link | BOQ Item | reqd |
| `boq_structure` | Link | BOQ Structure | read_only |
| `uom` | Link | UOM | read_only |
| `factor` | Float |  | read_only |
| `original_qty` | Float |  | read_only |
| `drawing_revised_qty` | Float |  | read_only |
| `unit_quantity` | Float |  | read_only |
| `unit_count` | Int |  | read_only |
| `contractual_total_qty` | Float |  | read_only |
| `committee_cap_qty` | Float |  |  |
| `committee_cap_applied` | Check |  |  |
| `applicable_rate` | Currency |  | read_only |
| `contractual_total_value` | Currency |  | read_only |
| `planning_location_split_summary` | Small Text |  | read_only |
| `measurement_book_no` | Data |  |  |
| `measurement_page` | Data |  |  |
| `owner_note_no` | Data |  |  |
| `sb_quantities` | Section Break |  |  |
| `accepted_measured_cum_qty` | Float |  | read_only |
| `submitted_cum_qty` | Float |  | read_only |
| `prior_certified_cum_qty` | Float |  | read_only |
| `period_certified_qty` | Float |  | read_only |
| `current_certified_cum_qty` | Float |  |  |
| `system_calculated_qty` | Float |  | read_only |
| `owner_certified_qty` | Float |  |  |
| `approved_qty` | Float |  |  |
| `variance_owner_system_qty` | Float |  | read_only |
| `variance_approved_system_qty` | Float |  | read_only |
| `uncertified_wip_qty` | Float |  | read_only |
| `over_under_qty` | Float |  | read_only |
| `percent_complete` | Percent |  | read_only |
| `sb_tolerance` | Section Break |  |  |
| `tolerance_reference_qty` | Float |  | read_only |
| `tolerance_floor_qty` | Float |  | read_only |
| `tolerance_ceiling_qty` | Float |  | read_only |
| `within_tolerance_certifiable_qty` | Float |  | read_only |
| `beyond_tolerance_exposure_qty` | Float |  | read_only |
| `vo_attention_required` | Check |  | read_only |
| `vo_attention_status` | Select | None / Within Tolerance / VO Attention Required / Covered by Approved VO/Revision / Decrease Beyond Tolerance | read_only |
| `value_at_contract_rate` | Currency |  | read_only |
| `value_requiring_commercial_decision` | Currency |  | read_only |
| `sb_valuation` | Section Break |  |  |
| `rate_basis_snapshot` | Data |  | read_only |
| `rate_bands_snapshot` | Long Text |  | read_only |
| `prior_approved_cum_value` | Currency |  | read_only |
| `gross_certified_value` | Currency |  | read_only |
| `progress_retention_pct` | Percent |  | read_only |
| `deduction_value` | Currency |  | read_only |
| `net_value_after_deduction` | Currency |  | read_only |
| `system_calculated_value` | Currency |  | read_only |
| `submitted_value` | Currency |  | read_only |
| `owner_certified_value` | Currency |  |  |
| `approved_value` | Currency |  |  |
| `period_approved_value` | Currency |  | read_only |
| `sb_audit_engines` | Section Break |  |  |
| `uncapped_net_b` | Currency |  | read_only |
| `capped_net_b` | Currency |  | read_only |
| `cap_artifact` | Currency |  | read_only |
| `rate_mix_signal` | Currency |  | read_only |
| `total_variance` | Currency |  | read_only |
| `m_effective` | Percent |  | read_only |
| `m_effective_undefined` | Check |  | read_only |
| `m_effective_reference_basis` | Data |  | read_only |
| `sb_override` | Section Break |  |  |
| `variance_qty` | Float |  | read_only |
| `variance_value` | Currency |  | read_only |
| `override_reason_code` | Select |  / Consultant Disputed Qty / Rate Pending / Owner Deduction Format / Retention Adjustment / Rounding / Committee Cap / Advance Adjustment / Other |  |
| `override_reason` | Small Text |  |  |
| `supporting_evidence` | Attach |  |  |
| `override_approver` | Link | User | read_only |
| `override_approval_time` | Datetime |  | read_only |
| `negative_classification` | Select | None / Quantity Movement / Value Movement / Commercial Adjustment |  |
| `pre_opening_history_unavailable` | Check |  | read_only |

### IPC Contract Certificate (`ipc_contract_certificate/ipc_contract_certificate.json`) - 111 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `sb_context` | Section Break |  |  |
| `project` | Link | Project | reqd |
| `contract_reference` | Data |  | reqd |
| `lead_boq_header` | Link | BOQ Header | reqd |
| `lead_commercial_profile` | Link | Contract Commercial Profile | reqd |
| `company` | Link | Company | reqd, read_only |
| `customer` | Link | Customer | reqd, read_only |
| `currency` | Link | Currency | reqd, read_only |
| `cb_period` | Column Break |  |  |
| `certificate_number` | Data |  | reqd |
| `sequence_no` | Int |  | reqd |
| `is_opening_baseline` | Check |  | reqd |
| `previous_approved_certificate` | Link | IPC Contract Certificate | read_only |
| `supersedes_certificate` | Link | IPC Contract Certificate | read_only |
| `superseded_by_certificate` | Link | IPC Contract Certificate | read_only |
| `ipc_period_start` | Date |  | reqd |
| `ipc_period_end` | Date |  | reqd |
| `cutoff_date` | Date |  |  |
| `status` | Select | Draft / Submitted for Certification / Returned / Consultant Signed — Pending Commercial Approval / Pending Reconciliation / Commercial Approved / Opening Locked / Rejected / Superseded | reqd, read_only |
| `invoicing_status` | Select | Not Applicable (Opening) / Pending Invoice / Draft Invoice Linked / Invoiced / Zero-Net Closed / Invoice Cancelled — Re-issue Required | reqd, read_only |
| `sb_policies` | Section Break |  |  |
| `advance_recovery_policy` | Link | Advance Recovery Policy |  |
| `initial_retention_policy` | Link | Retention Policy |  |
| `final_retention_policy` | Link | Retention Policy |  |
| `cb_policy_snap` | Column Break |  |  |
| `prices_include_vat_snapshot` | Check |  | read_only |
| `vat_rate_pct_snapshot` | Percent |  | read_only |
| `vat_regime_snapshot` | Data |  | read_only |
| `vat_withholding_applies_snapshot` | Check |  | read_only |
| `vat_withholding_regime_snapshot` | Data |  | read_only |
| `rounding_precision_snapshot` | Int |  | read_only |
| `rounding_mode_snapshot` | Data |  | read_only |
| `linked_sales_invoice` | Data |  | read_only |
| `active_invoice_lock` | Data |  | hidden, read_only |
| `invoice_link_audit` | Table | IPC Invoice Link Audit | read_only |
| `sb_members` | Section Break |  |  |
| `members` | Table | IPC Contract Certificate Member | reqd |
| `sb_totals` | Section Break |  |  |
| `cumulative_gross_before_deductions` | Currency |  | read_only |
| `cumulative_progress_deductions` | Currency |  | read_only |
| `cumulative_net_certified_work` | Currency |  | read_only |
| `prior_cumulative_net_certified_work` | Currency |  | read_only |
| `period_net_certified_work` | Currency |  | read_only |
| `cb_net_totals` | Column Break |  |  |
| `system_calculated_net_payable` | Currency |  | read_only |
| `submitted_net_payable` | Currency |  | read_only |
| `owner_certified_net_payable` | Currency |  | read_only |
| `approved_net_payable` | Currency |  | read_only |
| `cumulative_prior_net_payable` | Currency |  | read_only |
| `cumulative_current_net_payable` | Currency |  | read_only |
| `closing_advance_balance_snapshot` | Currency |  | read_only |
| `closing_initial_retention_balance_snapshot` | Currency |  | read_only |
| `closing_final_retention_balance_snapshot` | Currency |  | read_only |
| `closing_balances_snapshotted` | Check |  | hidden, read_only |
| `financial_summary` | Table | IPC Financial Summary |  |
| `sb_deductions` | Section Break |  |  |
| `deduction_engine_version` | Data |  | read_only |
| `deduction_calculation_mode_snapshot` | Data |  | read_only |
| `deduction_schedule_hash` | Data |  | read_only |
| `deduction_schedule_snapshot` | Long Text |  | read_only |
| `deduction_parity_status` | Data |  | read_only |
| `taxable_base_period_snapshot` | Currency |  | read_only |
| `taxable_base_cum_snapshot` | Currency |  | read_only |
| `tax_withholding_pct_snapshot` | Percent |  | read_only |
| `negative_supply_route` | Select |  / None / Pending Reconciliation / Carry Forward | read_only |
| `negative_supply_carry` | Link | IPC Negative Supply Carry | read_only |
| `deduction_lines` | Table | IPC Deduction Line |  |
| `sb_owner_evidence` | Section Break |  |  |
| `owner_ipc_reference` | Data |  |  |
| `owner_ipc_document` | Attach |  |  |
| `owner_ipc_document_hash` | Data |  | read_only |
| `consultant_certified_date` | Date |  |  |
| `certification_basis` | Select |  / Internal Only / External Recorded / External Signed Document |  |
| `external_certifier_name` | Data |  |  |
| `external_certifier_role` | Data |  |  |
| `external_certification_channel` | Data |  |  |
| `cb_override` | Column Break |  |  |
| `net_override_amount` | Currency |  | read_only |
| `net_override_reason_code` | Select |  / Consultant Disputed Qty / Rate Pending / Owner Deduction Format / Retention Adjustment / Rounding / Committee Cap / Advance Adjustment / Other |  |
| `net_override_reason` | Small Text |  |  |
| `return_reason` | Small Text |  |  |
| `rejection_reason` | Small Text |  |  |
| `sb_audit` | Section Break |  |  |
| `evidence_manifest_hash` | Data |  | read_only |
| `prepared_by` | Link | User | read_only |
| `submitted_by` | Link | User | read_only |
| `submitted_on` | Datetime |  | read_only |
| `consultant_recorded_by` | Link | User | read_only |
| `consultant_recorded_on` | Datetime |  | read_only |
| `cb_approvals` | Column Break |  |  |
| `qs_reconciled_by` | Link | User | read_only |
| `qs_reconciled_on` | Datetime |  | read_only |
| `commercial_approver` | Link | User | read_only |
| `commercial_approval_time` | Datetime |  | read_only |
| `finance_verified_by` | Link | User | read_only |
| `finance_verified_on` | Datetime |  | read_only |
| `finance_verification_hash` | Data |  | read_only |
| `finance_attested_by` | Link | User | read_only |
| `finance_attested_on` | Datetime |  | read_only |
| `finance_attested_snapshot_sha256` | Data |  | read_only |
| `finance_attestation_reference` | Data |  |  |
| `valuation_rule_version` | Data |  | read_only |
| `applied_adjustment_names_json` | Long Text |  | read_only |
| `approved_snapshot_sha256` | Data |  | read_only |
| `taxable_base_period_effective_snapshot` | Currency |  | read_only |
| `vat_segments_snapshot` | Long Text |  | read_only |
| `vat_segments_hash` | Data |  | read_only |
| `negative_supply_base_snapshot` | Currency |  | read_only |
| `negative_supply_tax_regime_snapshot` | Data |  | read_only |
| `negative_supply_vat_rate_snapshot` | Percent |  | read_only |
| `negative_supply_carry_amount_snapshot` | Currency |  | read_only |

### IPC Contract Certificate Member (`ipc_contract_certificate_member/ipc_contract_certificate_member.json`) - 9 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `boq_header` | Link | BOQ Header | reqd |
| `commercial_profile` | Link | Contract Commercial Profile | read_only |
| `ipc_calculation` | Link | IPC Calculation | reqd, read_only |
| `deduction_mode_snapshot` | Data |  | read_only |
| `cumulative_gross_before_deductions` | Currency |  | read_only |
| `cumulative_progress_deductions` | Currency |  | read_only |
| `cumulative_net_certified_work` | Currency |  | read_only |
| `prior_cumulative_net_certified_work` | Currency |  | read_only |
| `period_net_certified_work` | Currency |  | read_only |

### IPC Deduction Line (`ipc_deduction_line/ipc_deduction_line.json`) - 30 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `rule_code` | Data |  | reqd |
| `sequence` | Int |  |  |
| `deduction_type` | Link | Contract Deduction Type |  |
| `summary_bucket` | Select | Stockpiled Materials (Net) / Materials Price Differences / VAT Added / VAT Withheld / Advance Recovery / Initial Retention / Final Retention / Insurance / Social Insurance / Tax Withholding / Penalty / Liquidated Damages / Commercial Adjustment / Other Deductions / Additions / Tax Adjustment / Reference |  |
| `calculation_method` | Data |  |  |
| `trigger_cadence` | Data |  |  |
| `formula_mode` | Data |  |  |
| `base_reference` | Data |  |  |
| `basis_amount_used` | Currency |  |  |
| `applied_rate_or_fixed` | Data |  |  |
| `prior_approved_cum_amount` | Currency |  |  |
| `system_cum_amount` | Currency |  |  |
| `owner_cum_amount` | Currency |  |  |
| `approved_cum_amount` | Currency |  |  |
| `period_system_amount` | Currency |  |  |
| `period_owner_amount` | Currency |  |  |
| `period_approved_amount` | Currency |  |  |
| `variance_amount` | Currency |  |  |
| `variance_reason_code` | Select |  / Consultant Disputed Qty / Rate Pending / Owner Deduction Format / Retention Adjustment / Rounding / Committee Cap / Advance Adjustment / Other |  |
| `variance_reason` | Small Text |  |  |
| `supporting_evidence` | Attach |  |  |
| `held_fund_pool` | Data |  |  |
| `occurrence_key` | Data |  |  |
| `occurrence_state` | Data |  |  |
| `triggered` | Check |  |  |
| `trigger_reason` | Data |  |  |
| `override_policy` | Data |  |  |
| `affects_taxable_base` | Check |  |  |
| `audit_json` | Long Text |  |  |
| `rule_version` | Data |  |  |

### IPC Financial Account Mapping (`ipc_financial_account_mapping/ipc_financial_account_mapping.json`) - 3 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `component_type` | Select | Gross Certified Work (Original) / Gross Certified Work (Variations) / Gross Certified Value (Total) / Stockpiled Materials (Net) / Materials Price Differences / VAT Added / VAT Withheld / Advance Recovery / Initial Retention / Final Retention / Insurance / Social Insurance / Tax Withholding / Penalty / Liquidated Damages / Commercial Adjustment / Other Deductions / Additions / Tax Adjustment / Reference / Approved Net Payable / Margin with Banks (Restricted) / Bank LG Commissions Expense / Bank LG Liquidation Shortfall | reqd |
| `account` | Link | Account | reqd |
| `cost_center` | Link | Cost Center |  |

### IPC Financial Account Profile (`ipc_financial_account_profile/ipc_financial_account_profile.json`) - 8 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `company` | Link | Company | reqd, unique |
| `status` | Select | Draft / Approved / Retired | reqd |
| `company_currency` | Link | Currency | reqd |
| `cb_approval` | Column Break |  |  |
| `approved_by` | Link | User | read_only |
| `approved_on` | Datetime |  | read_only |
| `accounts` | Table | IPC Financial Account Mapping | reqd |
| `notes` | Small Text |  |  |

### IPC Financial Summary (`ipc_financial_summary/ipc_financial_summary.json`) - 12 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `component_type` | Select | Gross Certified Work (Original) / Gross Certified Work (Variations) / Gross Certified Value (Total) / Stockpiled Materials (Net) / Materials Price Differences / VAT Added / VAT Withheld / Advance Recovery / Initial Retention / Final Retention / Insurance / Social Insurance / Tax Withholding / Penalty / Liquidated Damages / Commercial Adjustment / Other Deductions / Additions / Tax Adjustment / Reference / Approved Net Payable | reqd |
| `direction` | Select | Addition / Deduction / Subtotal / Net Total | reqd, read_only |
| `system_calculated_amount` | Currency |  | read_only |
| `owner_certified_amount` | Currency |  |  |
| `approved_amount` | Currency |  |  |
| `variance_amount` | Currency |  | read_only |
| `variance_reason_code` | Select |  / Consultant Disputed Qty / Rate Pending / Owner Deduction Format / Retention Adjustment / Rounding / Committee Cap / Advance Adjustment / Other |  |
| `variance_reason` | Small Text |  |  |
| `supporting_evidence` | Attach |  |  |
| `approval_status` | Select | Pending / Verified / Approved / Rejected |  |
| `cumulative_previous_amount` | Currency |  | read_only |
| `cumulative_current_amount` | Currency |  | read_only |

### IPC Invoice Link Audit (`ipc_invoice_link_audit/ipc_invoice_link_audit.json`) - 7 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `event_type` | Select | Draft Linked / Submitted / Cancelled / Unlinked (Draft Deleted) | reqd, read_only |
| `sales_invoice` | Data |  | reqd, read_only |
| `actor` | Link | User | reqd, read_only |
| `event_timestamp` | Datetime |  | reqd, read_only |
| `invoice_grand_total` | Currency |  | read_only |
| `approved_net_payable` | Currency |  | read_only |
| `reason` | Small Text |  | read_only |

### IPC Measurement Snapshot (`ipc_measurement_snapshot/ipc_measurement_snapshot.json`) - 36 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `boq_item` | Link | BOQ Item | reqd, read_only |
| `node_type` | Select | Stage / BOQ Item | reqd, read_only |
| `boq_item_stage` | Link | BOQ Item Stage | read_only |
| `execution_breakdown_node_id` | Link | Execution Breakdown Node | read_only |
| `location_ref` | Data |  | read_only |
| `wbs_path_snapshot` | Small Text |  | read_only |
| `stage_plan_status_snapshot` | Data |  | read_only |
| `planned_qty` | Float |  | read_only |
| `cum_accepted_qty` | Float |  | read_only |
| `opening_balance_qty` | Float |  | read_only |
| `late_accepted_qty` | Float |  | read_only |
| `percent_complete` | Percent |  | read_only |
| `percent_retention` | Percent |  | read_only |
| `retention_is_explicit` | Check |  | read_only |
| `effective_retention_line_id` | Data |  | read_only |
| `reference_rate` | Currency |  | read_only |
| `reference_rate_is_explicit` | Check |  | read_only |
| `node_net_value_b` | Currency |  | read_only |
| `sb_manifest` | Section Break |  |  |
| `progress_measurement_ids` | Long Text |  | read_only |
| `measurement_line_ids` | Long Text |  | read_only |
| `measurement_dates` | Long Text |  | read_only |
| `qs_acceptance_dates` | Long Text |  | read_only |
| `cutoff_date` | Date |  | read_only |
| `rate_band_version` | Data |  | read_only |
| `revision_ids` | Long Text |  | read_only |
| `source_response_hash` | Data |  | read_only |
| `evidence_manifest_hash` | Data |  | read_only |
| `project_location` | Link | Project Location | read_only |
| `location_code_snapshot` | Data |  | read_only |
| `location_title_snapshot` | Data |  | read_only |
| `location_title_ar_snapshot` | Data |  | read_only |
| `location_villa_no_snapshot` | Data |  | read_only |
| `policy_version_snapshot` | Int |  | read_only |
| `measurement_mode_snapshot` | Data |  | read_only |
| `unit_effective_planned_qty` | Float |  | read_only |

### IPC Negative Supply Carry (`ipc_negative_supply_carry/ipc_negative_supply_carry.json`) - 23 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `source_certificate_type` | Data |  | reqd |
| `source_certificate` | Data |  | reqd |
| `source_period_end` | Date |  |  |
| `commercial_profile` | Link | Contract Commercial Profile |  |
| `rule_code` | Data |  |  |
| `carry_amount` | Currency |  | reqd |
| `tax_regime` | Data |  |  |
| `vat_rate_pct` | Percent |  |  |
| `prices_include_vat` | Check |  |  |
| `status` | Select | Pending / Consumed / Cancelled | reqd |
| `consumed_by_certificate_type` | Data |  |  |
| `consumed_by_certificate` | Data |  |  |
| `consumed_on` | Datetime |  |  |
| `finance_reviewed_by` | Link | User |  |
| `finance_reviewed_on` | Datetime |  |  |
| `reason` | Small Text |  |  |
| `source_period_start` | Date |  | read_only |
| `source_sequence_no` | Int |  | read_only |
| `source_taxable_base` | Currency |  | read_only |
| `source_effective_taxable_base` | Currency |  | read_only |
| `source_approved_snapshot_sha256` | Data |  | read_only |
| `source_finance_verification_hash` | Data |  | read_only |
| `consumed_by_sequence_no` | Int |  | read_only |

### Location Measurement Policy (`location_measurement_policy/location_measurement_policy.json`) - 18 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `sb_scope` | Section Break |  |  |
| `project` | Link | Project | reqd |
| `company` | Link | Company | read_only |
| `cost_center` | Link | Cost Center | read_only |
| `boq_header` | Link | BOQ Header | reqd |
| `boq_item` | Link | BOQ Item | reqd |
| `boq_item_stage` | Link | BOQ Item Stage |  |
| `cb_scope` | Column Break |  |  |
| `measurement_mode` | Select | Location Based / Aggregate / Evidence Only | reqd |
| `effective_date` | Date |  | reqd |
| `status` | Select | Draft / Active / Superseded |  |
| `policy_version` | Int |  | read_only |
| `sb_governance` | Section Break |  |  |
| `cutover_reconciliation_ref` | Data |  |  |
| `proposed_by` | Link | User | read_only |
| `cb_governance` | Column Break |  |  |
| `approved_by` | Link | User | read_only |
| `approved_on` | Datetime |  | read_only |

### Location Plan Standard (`location_plan_standard/location_plan_standard.json`) - 21 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `sb_scope` | Section Break |  |  |
| `project` | Link | Project | reqd |
| `company` | Link | Company | read_only |
| `cost_center` | Link | Cost Center | read_only |
| `boq_header` | Link | BOQ Header | reqd |
| `boq_item` | Link | BOQ Item | reqd |
| `boq_item_stage` | Link | BOQ Item Stage |  |
| `uom` | Link | UOM | read_only |
| `cb_scope` | Column Break |  |  |
| `effective_date` | Date |  | reqd |
| `revision_no` | Int |  | read_only |
| `status` | Select | Draft / Approved / Superseded |  |
| `approved_by` | Link | User | read_only |
| `approved_on` | Datetime |  | read_only |
| `sb_standard` | Section Break |  |  |
| `standard_qty_per_unit` | Data |  | reqd |
| `standard_qty` | Float |  | read_only |
| `is_explicit_zero` | Check |  | read_only |
| `roster_mode` | Select | All Active Units / Explicit Roster | reqd |
| `sb_roster` | Section Break |  |  |
| `applicable_units` | Table | Location Plan Standard Unit |  |

### Location Plan Standard Unit (`location_plan_standard_unit/location_plan_standard_unit.json`) - 2 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `project_location` | Link | Project Location | reqd |
| `included` | Check |  |  |

### Location Unit Exception (`location_unit_exception/location_unit_exception.json`) - 27 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `sb_scope` | Section Break |  |  |
| `project` | Link | Project | reqd |
| `company` | Link | Company | read_only |
| `cost_center` | Link | Cost Center | read_only |
| `boq_header` | Link | BOQ Header | reqd |
| `boq_item` | Link | BOQ Item | reqd |
| `boq_item_stage` | Link | BOQ Item Stage |  |
| `exception_type` | Select | Zero-Net Redistribution / Contractual Scope Change | reqd |
| `cb_scope` | Column Break |  |  |
| `effective_date` | Date |  | reqd |
| `status` | Select | Draft / Approved / Applied |  |
| `net_delta_qty` | Float |  | read_only |
| `idempotency_key` | Data |  | unique, hidden, read_only |
| `payload_digest` | Data |  | hidden, read_only |
| `sb_evidence` | Section Break |  |  |
| `reason` | Small Text |  | reqd |
| `supporting_evidence` | Attach |  |  |
| `sb_lines` | Section Break |  |  |
| `lines` | Table | Location Unit Exception Line | reqd |
| `sb_linkage` | Section Break |  |  |
| `linked_quantity_revision` | Link | BOQ Quantity Revision | read_only |
| `linked_stage_plan_revision` | Link | Stage Plan Revision | read_only |
| `sb_lifecycle` | Section Break |  |  |
| `approved_by` | Link | User | read_only |
| `approved_on` | Datetime |  | read_only |
| `applied_by` | Link | User | read_only |
| `applied_on` | Datetime |  | read_only |

### Location Unit Exception Line (`location_unit_exception_line/location_unit_exception_line.json`) - 6 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `project_location` | Link | Project Location | reqd |
| `prior_effective_qty` | Float |  | read_only |
| `delta_qty` | Float |  | reqd |
| `revised_effective_qty` | Float |  | read_only |
| `accepted_qty_snapshot` | Float |  | read_only |
| `certified_qty_snapshot` | Float |  | read_only |

### Mandate Audit Event (`mandate_audit_event/mandate_audit_event.json`) - 13 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `event_type` | Select | Authorization / Grant / Renewal / Suspension / Transfer / Revoke / Expiry / PrintAttempt / ExportAttempt / DocShareAttempt / ScopeSwitch | reqd |
| `event_time` | Datetime |  | reqd |
| `actor_user` | Link | User |  |
| `target_user` | Link | User |  |
| `mandate_id` | Data |  |  |
| `template_id` | Data |  |  |
| `action` | Data |  |  |
| `result` | Select | Allow / Deny / Info |  |
| `reason_code` | Data |  |  |
| `target_doctype` | Data |  |  |
| `target_name` | Data |  |  |
| `policy_revision` | Int |  |  |
| `correlation_id` | Data |  |  |

### Modern Theme Settings (`modern_theme_settings/modern_theme_settings.json`) - 10 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `default_light_theme` | Link | Construction Theme |  |
| `default_dark_theme` | Link | Construction Theme |  |
| `section_break_1` | Section Break |  |  |
| `allow_user_override` | Check |  |  |
| `enforce_contrast_check` | Check |  |  |
| `column_break_1` | Column Break |  |  |
| `theme_switcher_limit` | Int |  |  |
| `css_cache_ttl` | Int |  |  |
| `notes_section` | Section Break |  |  |
| `notes` | Text |  | read_only |

### PlantResource (`plantresource/plant_resource.json`) - 5 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `resource_code` | Data |  | reqd, unique |
| `equipment_type` | Data |  | reqd |
| `ownership_cost_hourly` | Currency |  |  |
| `operating_cost_hourly` | Currency |  |  |
| `mobilization_cost` | Currency |  |  |

### Progress Measurement (`progress_measurement/progress_measurement.json`) - 27 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `sb_context` | Section Break |  |  |
| `project` | Link | Project | reqd |
| `boq_header` | Link | BOQ Header | reqd |
| `measurement_type` | Select | Opening Measurement / Regular Period / Dated Adjustment / Correction | reqd |
| `execution_node_filter` | Link | Execution Breakdown Node |  |
| `cb_context` | Column Break |  |  |
| `measurement_date` | Date |  | reqd |
| `period_cutoff_date` | Date |  | reqd |
| `status` | Select | Draft / Submitted / Accepted / Rejected | reqd, read_only |
| `cutover_key` | Data |  | hidden, read_only |
| `sb_lines` | Section Break |  |  |
| `lines` | Table | Progress Measurement Line | reqd |
| `sb_evidence` | Section Break |  |  |
| `supporting_evidence` | Attach |  |  |
| `notes` | Small Text |  |  |
| `sb_audit` | Section Break |  |  |
| `is_system_opening` | Check |  | read_only |
| `imported_by` | Link | User | read_only |
| `imported_on` | Datetime |  | read_only |
| `submitted_by` | Link | User | read_only |
| `submitted_on` | Datetime |  | read_only |
| `cb_audit` | Column Break |  |  |
| `qs_reviewed_by` | Link | User | read_only |
| `qs_reviewed_on` | Datetime |  | read_only |
| `qs_accepted_by` | Link | User | read_only |
| `qs_accepted_on` | Datetime |  | read_only |
| `rejection_reason` | Small Text |  | read_only |

### Progress Measurement Line (`progress_measurement_line/progress_measurement_line.json`) - 33 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `boq_item` | Link | BOQ Item | reqd |
| `boq_structure` | Link | BOQ Structure | read_only |
| `boq_item_stage` | Link | BOQ Item Stage |  |
| `project_location` | Link | Project Location |  |
| `execution_node` | Link | Execution Breakdown Node | read_only |
| `uom` | Link | UOM | read_only |
| `cb_entry` | Column Break |  |  |
| `entry_mode` | Select | Incremental / Cumulative / Percent of Item Planned / Percent of Stage Planned / Percent of Unit Item Plan / Percent of Unit Stage Plan | reqd |
| `entered_value` | Float |  | reqd |
| `entered_value_raw` | Data |  | hidden, read_only |
| `is_explicit_zero` | Check |  | read_only |
| `previous_accepted_qty` | Float |  | read_only |
| `period_qty_delta` | Float |  | read_only |
| `resulting_cumulative_qty` | Float |  | read_only |
| `sb_snapshots` | Section Break |  |  |
| `stage_planned_qty_snapshot` | Float |  | read_only |
| `basis_qty_snapshot` | Float |  | read_only |
| `measurement_policy_version` | Int |  | read_only |
| `source_drawing_revision` | Link | BOQ Quantity Revision | read_only |
| `pricing_revision_snapshot` | Link | BOQ Quantity Revision | read_only |
| `exceeds_approved_scope` | Check |  | read_only |
| `cb_adjustment` | Column Break |  |  |
| `reference_measurement` | Link | Progress Measurement |  |
| `reference_measurement_line` | Data |  |  |
| `adjustment_reason` | Small Text |  |  |
| `opening_target_key` | Data |  | hidden, read_only |
| `location_ref` | Data |  | read_only |
| `percent_retention` | Percent |  |  |
| `retention_is_explicit` | Check |  | hidden |
| `retention_note_ref` | Data |  |  |
| `reference_rate` | Currency |  |  |
| `reference_rate_is_explicit` | Check |  |  |
| `remarks` | Data |  |  |

### Project Location (`project_location/project_location.json`) - 29 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `sb_identity` | Section Break |  |  |
| `project` | Link | Project | reqd |
| `company` | Link | Company | read_only |
| `cost_center` | Link | Cost Center | read_only |
| `boq_header` | Link | BOQ Header | reqd |
| `location_code` | Data |  | reqd |
| `normalized_location_code` | Data |  | hidden, read_only |
| `cb_identity` | Column Break |  |  |
| `actual_villa_no` | Data |  |  |
| `plot_no` | Data |  |  |
| `zone` | Data |  |  |
| `status` | Select | Active / Inactive |  |
| `effective_from` | Date |  |  |
| `effective_to` | Date |  |  |
| `is_referenced` | Check |  | read_only |
| `sb_labels` | Section Break |  |  |
| `title_en` | Data |  | reqd |
| `title_ar` | Data |  | reqd |
| `sb_governance` | Section Break |  |  |
| `identity_version` | Int |  | read_only |
| `last_identity_change_by` | Link | User | read_only |
| `last_identity_change_on` | Datetime |  | read_only |
| `last_identity_change_reason` | Small Text |  | read_only |
| `cb_governance` | Column Break |  |  |
| `last_label_change_by` | Link | User | read_only |
| `last_label_change_on` | Datetime |  | read_only |
| `deactivated_by` | Link | User | read_only |
| `deactivated_on` | Datetime |  | read_only |
| `deactivation_reason` | Small Text |  | read_only |

### Project Location Audit (`project_location_audit/project_location_audit.json`) - 10 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `project_location` | Link | Project Location | reqd |
| `project` | Link | Project | read_only |
| `boq_header` | Link | BOQ Header | read_only |
| `action` | Select | Created / Label Updated / Identity Corrected / Deactivated / Referenced | reqd, read_only |
| `fieldname` | Data |  | read_only |
| `old_value` | Small Text |  | read_only |
| `new_value` | Small Text |  | read_only |
| `reason` | Small Text |  | read_only |
| `changed_by` | Link | User | read_only |
| `changed_on` | Datetime |  | read_only |

### Resource Price History (`resource_price_history/resource_price_history.json`) - 22 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `naming_series` | Select | RPH-.YYYY.- | reqd |
| `item_code` | Link | Item | reqd |
| `item_name` | Data |  | read_only |
| `resource_type` | Select |  / Material / Labor / Plant / Subcontract / Overhead |  |
| `price_date` | Date |  | reqd |
| `rate` | Currency |  | reqd |
| `currency` | Link | Currency | reqd |
| `exchange_rate` | Float |  |  |
| `uom` | Link | UOM | reqd |
| `supplier` | Link | Supplier |  |
| `project` | Link | Project |  |
| `region` | Data |  |  |
| `company` | Link | Company | reqd |
| `sb_source` | Section Break |  |  |
| `source_doctype` | Data |  | read_only |
| `source_name` | Data |  | read_only |
| `source_row` | Data |  | read_only |
| `sb_status` | Section Break |  |  |
| `status` | Select | Active / Cancelled | reqd |
| `cancelled_by` | Data |  | read_only |
| `cancelled_on` | Datetime |  | read_only |
| `remarks` | Small Text |  |  |

### Retention Policy (`retention_policy/retention_policy.json`) - 18 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `boq_header` | Link | BOQ Header | reqd |
| `project` | Link | Project | reqd, read_only |
| `commercial_profile` | Link | Contract Commercial Profile |  |
| `retention_type` | Select | Initial Retention / Final Retention | reqd |
| `percentage` | Percent |  |  |
| `calculation_base` | Select | Period Certified Work / Gross Certified Value / Post-Advance Value / Manual Verified |  |
| `cb_caps` | Column Break |  |  |
| `withholding_method` | Data |  |  |
| `maximum_withheld_amount` | Currency |  |  |
| `cumulative_balance` | Currency |  | read_only |
| `release_trigger` | Data |  |  |
| `release_method` | Data |  |  |
| `sb_treatments` | Section Break |  |  |
| `tax_treatment` | Data |  |  |
| `gl_treatment` | Data |  |  |
| `cb_requirements` | Column Break |  |  |
| `release_evidence` | Small Text |  |  |
| `approval_requirement` | Small Text |  |  |

### Sales Invoice IPC Summary (`sales_invoice_ipc_summary/sales_invoice_ipc_summary.json`) - 23 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `source_certificate_type` | Select | IPC Contract Certificate / IPC Calculation | reqd |
| `ipc_contract_certificate` | Link | IPC Contract Certificate |  |
| `ipc_calculation` | Link | IPC Calculation |  |
| `ipc_number` | Data |  | reqd, read_only |
| `ipc_period_start` | Date |  | reqd, read_only |
| `ipc_period_end` | Date |  | reqd, read_only |
| `contract_reference` | Data |  | read_only |
| `boq_header` | Link | BOQ Header | reqd, read_only |
| `project` | Link | Project | reqd, read_only |
| `gross_certified_value` | Currency |  | reqd, read_only |
| `vat_added_summary` | Currency |  | read_only |
| `gross_due_incl_vat` | Currency |  | reqd, read_only |
| `vat_withheld_summary` | Currency |  | read_only |
| `tax_withholding_summary` | Currency |  | read_only |
| `advance_recovery_summary` | Currency |  | read_only |
| `initial_retention_summary` | Currency |  | read_only |
| `final_retention_summary` | Currency |  | read_only |
| `other_deductions_additions_summary` | Currency |  | read_only |
| `tax_treatment_reference` | Data |  | read_only |
| `approved_net_payable` | Currency |  | reqd, read_only |
| `commercial_approval_status` | Data |  | reqd, read_only |
| `commercial_approved_by` | Link | User | reqd, read_only |
| `approved_snapshot_sha256` | Data |  | reqd, hidden, read_only |

### Scope Report Access Log (`scope_report_access_log/scope_report_access_log.json`) - 12 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `user` | Link | User | reqd |
| `report_name` | Data |  | reqd |
| `access_granted` | Check |  |  |
| `denial_reason` | Small Text |  |  |
| `scope_section` | Section Break |  |  |
| `company` | Data |  |  |
| `cost_center` | Data |  |  |
| `project` | Data |  |  |
| `department` | Data |  |  |
| `request_section` | Section Break |  |  |
| `request_path` | Data |  |  |
| `timestamp` | Datetime |  |  |

### Stage Plan Revision (`stage_plan_revision/stage_plan_revision.json`) - 23 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `sb_context` | Section Break |  |  |
| `project` | Link | Project | reqd |
| `boq_header` | Link | BOQ Header | reqd |
| `boq_item` | Link | BOQ Item | reqd |
| `triggering_revision` | Link | BOQ Quantity Revision | read_only |
| `cb_context` | Column Break |  |  |
| `plan_effective_date` | Date |  | reqd |
| `target_basis` | Select | Current Revised Qty / Drawing Revised Qty | read_only |
| `status` | Select | Draft / Applied / Rejected | reqd, read_only |
| `sb_summary` | Section Break |  |  |
| `target_total_qty` | Float |  | read_only |
| `previous_allocated_qty` | Float |  | read_only |
| `cb_summary` | Column Break |  |  |
| `proposed_allocated_qty` | Float |  | read_only |
| `variance_qty` | Float |  | read_only |
| `over_plan_warning_qty` | Float |  | read_only |
| `sb_lines` | Section Break |  |  |
| `lines` | Table | Stage Plan Revision Line | reqd |
| `sb_reason` | Section Break |  |  |
| `reason` | Small Text |  | reqd |
| `sb_approval` | Section Break |  |  |
| `approved_by` | Link | User | read_only |
| `approved_on` | Datetime |  | read_only |

### Stage Plan Revision Line (`stage_plan_revision_line/stage_plan_revision_line.json`) - 12 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `action` | Select | Keep / Adjust Qty / Add New Stage / Mark Omitted | reqd |
| `boq_item_stage` | Link | BOQ Item Stage |  |
| `stage_code` | Data |  |  |
| `stage_name` | Data |  | reqd |
| `previous_execution_node` | Link | Execution Breakdown Node | read_only |
| `execution_node` | Link | Execution Breakdown Node |  |
| `cb_qty` | Column Break |  |  |
| `previous_planned_qty` | Float |  | read_only |
| `new_planned_qty` | Float |  | reqd |
| `measured_qty_snapshot` | Float |  | read_only |
| `certified_qty_snapshot` | Float |  | read_only |
| `over_plan_qty` | Float |  | read_only |

### User Desk Theme (`user_desk_theme/user_desk_theme.json`) - 25 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `user` | Link | User | reqd, unique |
| `inherit_from_site` | Check |  |  |
| `section_break_1` | Section Break |  |  |
| `light_theme` | Link | Construction Theme |  |
| `dark_theme` | Link | Construction Theme |  |
| `typography_section` | Section Break |  |  |
| `desk_font_family` | Select | System Default / Inter / Arial / Helvetica / Tahoma / Verdana / Trebuchet MS / Georgia / Times New Roman / Courier New / Roboto / Open Sans / Lato / Montserrat / Poppins / Noto Sans / Noto Sans Arabic / Cairo / Tajawal / Almarai |  |
| `desk_font_size` | Int |  |  |
| `desk_font_weight` | Select | 300 / 400 / 500 / 600 / 700 |  |
| `component_typography_section` | Section Break |  |  |
| `sidebar_font_family` | Select | Inherit / System Default / Inter / Arial / Helvetica / Tahoma / Verdana / Trebuchet MS / Georgia / Times New Roman / Courier New / Roboto / Open Sans / Lato / Montserrat / Poppins / Noto Sans / Noto Sans Arabic / Cairo / Tajawal / Almarai |  |
| `sidebar_font_size` | Int |  |  |
| `sidebar_font_weight` | Select | 300 / 400 / 500 / 600 / 700 |  |
| `navbar_font_family` | Select | Inherit / System Default / Inter / Arial / Helvetica / Tahoma / Verdana / Trebuchet MS / Georgia / Times New Roman / Courier New / Roboto / Open Sans / Lato / Montserrat / Poppins / Noto Sans / Noto Sans Arabic / Cairo / Tajawal / Almarai |  |
| `navbar_font_size` | Int |  |  |
| `navbar_font_weight` | Select | 300 / 400 / 500 / 600 / 700 |  |
| `form_font_family` | Select | Inherit / System Default / Inter / Arial / Helvetica / Tahoma / Verdana / Trebuchet MS / Georgia / Times New Roman / Courier New / Roboto / Open Sans / Lato / Montserrat / Poppins / Noto Sans / Noto Sans Arabic / Cairo / Tajawal / Almarai |  |
| `form_font_size` | Int |  |  |
| `form_font_weight` | Select | 300 / 400 / 500 / 600 / 700 |  |
| `list_font_family` | Select | Inherit / System Default / Inter / Arial / Helvetica / Tahoma / Verdana / Trebuchet MS / Georgia / Times New Roman / Courier New / Roboto / Open Sans / Lato / Montserrat / Poppins / Noto Sans / Noto Sans Arabic / Cairo / Tajawal / Almarai |  |
| `list_font_size` | Int |  |  |
| `list_font_weight` | Select | 300 / 400 / 500 / 600 / 700 |  |
| `menu_font_family` | Select | Inherit / System Default / Inter / Arial / Helvetica / Tahoma / Verdana / Trebuchet MS / Georgia / Times New Roman / Courier New / Roboto / Open Sans / Lato / Montserrat / Poppins / Noto Sans / Noto Sans Arabic / Cairo / Tajawal / Almarai |  |
| `menu_font_size` | Int |  |  |
| `menu_font_weight` | Select | 300 / 400 / 500 / 600 / 700 |  |

### User Scope Context (`user_scope_context/user_scope_context.json`) - 10 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `user` | Link | User | reqd, unique |
| `company` | Link | Company | reqd |
| `cost_center` | Link | Cost Center |  |
| `project` | Link | Project |  |
| `department` | Link | Department |  |
| `branch` | Link | Branch |  |
| `column_break_6` | Column Break |  |  |
| `scope_version` | Int |  | read_only |
| `last_active_at` | Datetime |  | read_only |
| `client_id` | Data |  |  |

### Variation Order (`variation_order/variation_order.json`) - 22 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `boq_header` | Link | BOQ Header | reqd |
| `project` | Link | Project | read_only |
| `vo_number` | Data |  | read_only |
| `vo_date` | Date |  | reqd |
| `status` | Select | Draft / Submitted / Approved by Engineer / Approved by Client / Rejected | reqd |
| `submitted_by` | Link | User | read_only |
| `submitted_at` | Datetime |  | read_only |
| `cb_approval` | Column Break |  |  |
| `description` | Small Text |  |  |
| `reason` | Small Text |  |  |
| `engineer_name` | Data |  |  |
| `engineer_approved_by` | Link | User | read_only |
| `engineer_approval_date` | Date |  | read_only |
| `client_approval_document` | Attach |  |  |
| `client_approval_ref` | Data |  |  |
| `client_approved_by` | Link | User | read_only |
| `client_approval_date` | Date |  | read_only |
| `sb_lines` | Section Break |  |  |
| `lines` | Table | VO Line |  |
| `sb_totals` | Section Break |  |  |
| `total_contract_delta` | Currency |  | read_only |
| `notes` | Text Editor |  |  |

### VO Line (`vo_line/vo_line.json`) - 35 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `line_type` | Select | Quantity Change / New Item / Omission | reqd |
| `boq_structure` | Link | BOQ Structure |  |
| `boq_item` | Link | BOQ Item |  |
| `wbs_code` | Data |  | read_only |
| `title` | Data |  |  |
| `unit` | Link | UOM |  |
| `contract_qty` | Float |  | read_only |
| `previous_qty` | Float |  | read_only |
| `revised_qty` | Float |  |  |
| `delta_qty` | Float |  | read_only |
| `delta_from_contract_qty` | Float |  | read_only |
| `change_pct_from_contract` | Percent |  | read_only |
| `abs_change_pct` | Percent |  | read_only |
| `rate_change_triggered` | Check |  | read_only |
| `rate_application_basis` | Select | Contract Rate Unchanged / Whole Quantity (Retroactive) / Excess Above Tender Qty / Excess Above Threshold / Prospective From Effective Qty |  |
| `rate_threshold_qty` | Float |  |  |
| `effective_qty` | Float |  |  |
| `rate_bands_json` | Long Text |  | hidden, read_only |
| `contract_unit_price` | Currency |  | read_only |
| `revised_unit_price` | Currency |  |  |
| `rate_change_justification` | Small Text |  |  |
| `contract_line_value` | Currency |  | read_only |
| `revised_line_value` | Currency |  | read_only |
| `line_delta_value` | Currency |  | read_only |
| `owner_page` | Data |  |  |
| `owner_ref_no` | Data |  |  |
| `owner_file_ref` | Data |  |  |
| `created_boq_structure` | Link | BOQ Structure | read_only |
| `created_boq_item` | Link | BOQ Item | read_only |
| `created_quantity_revision` | Link | BOQ Quantity Revision | read_only |
| `notes` | Small Text |  |  |
| `pricing_factor` | Float |  | read_only |
| `financial_rule_version` | Data |  | read_only |
| `previous_unit_price` | Currency |  | read_only |
| `previous_line_value` | Currency |  | read_only |

## Validation Checklist

- [ ] Run `python3 scripts/schema_drift_checker.py` before agent planning.
- [ ] Run `python3 scripts/schema_drift_checker.py --update` only after reviewing intended schema changes.
- [ ] Run `python3 scripts/ai_context_check.py` after schema facts are regenerated.
