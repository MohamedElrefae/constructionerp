# Schema Facts - Verified DocType Schemas

> Generated from live DocType JSON by `scripts/schema_drift_checker.py --update`.
> Do not hand-edit field tables. Update the DocType JSON, then regenerate this file.
> Last verified: 2026-12-07

## Summary

- Schema-owning DocTypes: 42
- Override-only DocType folders: 1
- Source path: `construction/construction/doctype/*/*.json`

| Folder | DocType | JSON | Fields | Notes |
|---|---|---|---:|---|
| `advance_recovery_policy` | Advance Recovery Policy | `advance_recovery_policy.json` | 18 |  |
| `boq_cost_analysis` | BOQ Cost Analysis | `boq_cost_analysis.json` | 33 |  |
| `boq_cost_analysis_detail` | BOQ Cost Analysis Detail | `boq_cost_analysis_detail.json` | 11 | Child table |
| `boq_header` | BOQ Header | `boq_header.json` | 19 |  |
| `boq_import_batch` | BOQ Import Batch | `boq_import_batch.json` | 18 |  |
| `boq_item` | BOQ Item | `boq_item.json` | 62 |  |
| `boq_item_stage` | BOQ Item Stage | `boq_item_stage.json` | 22 |  |
| `boq_quantity_revision` | BOQ Quantity Revision | `boq_quantity_revision.json` | 61 |  |
| `boq_structure` | BOQ Structure | `boq_structure.json` | 32 |  |
| `construction_settings` | Construction Settings | `construction_settings.json` | 33 |  |
| `construction_theme` | Construction Theme | `construction_theme.json` | 94 |  |
| `contract_commercial_profile` | Contract Commercial Profile | `contract_commercial_profile.json` | 44 |  |
| `contract_quantity_tolerance_policy` | Contract Quantity Tolerance Policy | `contract_quantity_tolerance_policy.json` | 16 |  |
| `costitem` | CostItem | `cost_item.json` | 9 |  |
| `direct_labor_designation` | Direct Labor Designation | `direct_labor_designation.json` | 2 | Child table |
| `execution_breakdown_node` | Execution Breakdown Node | `execution_breakdown_node.json` | 9 |  |
| `execution_code_counter` | Execution Code Counter | `execution_code_counter.json` | 2 |  |
| `execution_mapping_audit` | Execution Mapping Audit | `execution_mapping_audit.json` | 29 |  |
| `form_layout_profile` | Form Layout Profile | `form_layout_profile.json` | 13 |  |
| `ipc_adjustment` | IPC Adjustment | `ipc_adjustment.json` | 47 |  |
| `ipc_adjustment_item` | IPC Adjustment Item | `ipc_adjustment_item.json` | 10 | Child table |
| `ipc_calculation` | IPC Calculation | `ipc_calculation.json` | 91 |  |
| `ipc_calculation_item` | IPC Calculation Item | `ipc_calculation_item.json` | 68 | Child table |
| `ipc_contract_certificate` | IPC Contract Certificate | `ipc_contract_certificate.json` | 83 |  |
| `ipc_contract_certificate_member` | IPC Contract Certificate Member | `ipc_contract_certificate_member.json` | 9 | Child table |
| `ipc_financial_summary` | IPC Financial Summary | `ipc_financial_summary.json` | 12 | Child table |
| `ipc_invoice_link_audit` | IPC Invoice Link Audit | `ipc_invoice_link_audit.json` | 7 | Child table |
| `ipc_measurement_snapshot` | IPC Measurement Snapshot | `ipc_measurement_snapshot.json` | 28 | Child table |
| `modern_theme_settings` | Modern Theme Settings | `modern_theme_settings.json` | 10 |  |
| `plantresource` | PlantResource | `plant_resource.json` | 5 |  |
| `progress_measurement` | Progress Measurement | `progress_measurement.json` | 27 |  |
| `progress_measurement_line` | Progress Measurement Line | `progress_measurement_line.json` | 27 | Child table |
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

### BOQ Header (`boq_header/boq_header.json`) - 19 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `project` | Link | Project | reqd, hidden, read_only |
| `project_name` | Data |  | read_only |
| `boq_type` | Select | Tender / Contract / Variation |  |
| `contract_mode` | Select | Private Fixed BOQ / Government Direct (Indicative BOQ) |  |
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

### Construction Settings (`construction_settings/construction_settings.json`) - 33 fields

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

### Contract Commercial Profile (`contract_commercial_profile/contract_commercial_profile.json`) - 44 fields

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
| `deduction_calculation_mode` | Select | Manual Verified Summary | reqd, read_only |
| `prices_include_vat` | Check |  |  |
| `vat_rate_pct` | Percent |  |  |
| `vat_regime` | Select | Historical 5% Schedule Tax / Law 157/2025 Existing (36% x 14%) / Law 157/2025 General (14%) / Exempt / Other |  |
| `vat_withholding_applies` | Check |  |  |
| `vat_withholding_regime` | Select | None / Full Employer Withholding (100%) / Government Direct Remittance (20% of VAT) |  |
| `cb_rounding` | Column Break |  |  |
| `rounding_precision` | Int |  | reqd |
| `rounding_mode` | Select | ROUND_HALF_UP / ROUND_HALF_EVEN | reqd |
| `rounding_tolerance` | Float |  |  |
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

### IPC Calculation (`ipc_calculation/ipc_calculation.json`) - 91 fields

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
| `owner_certified_net_payable` | Currency |  |  |
| `approved_net_payable` | Currency |  |  |
| `cumulative_prior_net_payable` | Currency |  | read_only |
| `cumulative_current_net_payable` | Currency |  | read_only |
| `closing_advance_balance_snapshot` | Currency |  | read_only |
| `closing_initial_retention_balance_snapshot` | Currency |  | read_only |
| `closing_final_retention_balance_snapshot` | Currency |  | read_only |
| `closing_balances_snapshotted` | Check |  | hidden, read_only |
| `financial_summary` | Table | IPC Financial Summary | reqd |
| `sb_owner_evidence` | Section Break |  |  |
| `owner_ipc_reference` | Data |  |  |
| `owner_ipc_document` | Attach |  |  |
| `owner_ipc_document_hash` | Data |  | read_only |
| `consultant_certified_date` | Date |  |  |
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
| `valuation_rule_version` | Data |  | read_only |
| `applied_adjustment_names_json` | Long Text |  | read_only |
| `approved_snapshot_sha256` | Data |  | read_only |

### IPC Calculation Item (`ipc_calculation_item/ipc_calculation_item.json`) - 68 fields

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

### IPC Contract Certificate (`ipc_contract_certificate/ipc_contract_certificate.json`) - 83 fields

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
| `sb_owner_evidence` | Section Break |  |  |
| `owner_ipc_reference` | Data |  |  |
| `owner_ipc_document` | Attach |  |  |
| `owner_ipc_document_hash` | Data |  | read_only |
| `consultant_certified_date` | Date |  |  |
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
| `valuation_rule_version` | Data |  | read_only |
| `applied_adjustment_names_json` | Long Text |  | read_only |
| `approved_snapshot_sha256` | Data |  | read_only |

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

### IPC Measurement Snapshot (`ipc_measurement_snapshot/ipc_measurement_snapshot.json`) - 28 fields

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

### Progress Measurement Line (`progress_measurement_line/progress_measurement_line.json`) - 27 fields

| Field | Type | Options | Flags |
|---|---|---|---|
| `boq_item` | Link | BOQ Item | reqd |
| `boq_structure` | Link | BOQ Structure | read_only |
| `boq_item_stage` | Link | BOQ Item Stage |  |
| `execution_node` | Link | Execution Breakdown Node | read_only |
| `uom` | Link | UOM | read_only |
| `cb_entry` | Column Break |  |  |
| `entry_mode` | Select | Incremental / Cumulative / Percent of Stage Planned | reqd |
| `entered_value` | Float |  | reqd |
| `previous_accepted_qty` | Float |  | read_only |
| `period_qty_delta` | Float |  | read_only |
| `resulting_cumulative_qty` | Float |  | read_only |
| `sb_snapshots` | Section Break |  |  |
| `stage_planned_qty_snapshot` | Float |  | read_only |
| `source_drawing_revision` | Link | BOQ Quantity Revision | read_only |
| `pricing_revision_snapshot` | Link | BOQ Quantity Revision | read_only |
| `exceeds_approved_scope` | Check |  | read_only |
| `cb_adjustment` | Column Break |  |  |
| `reference_measurement` | Link | Progress Measurement |  |
| `reference_measurement_line` | Data |  |  |
| `adjustment_reason` | Small Text |  |  |
| `opening_target_key` | Data |  | hidden, read_only |
| `location_ref` | Data |  |  |
| `percent_retention` | Percent |  |  |
| `retention_note_ref` | Data |  |  |
| `reference_rate` | Currency |  |  |
| `reference_rate_is_explicit` | Check |  |  |
| `remarks` | Data |  |  |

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
