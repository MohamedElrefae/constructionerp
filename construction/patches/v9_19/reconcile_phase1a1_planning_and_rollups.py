"""Repeat-safe follow-up repair patch for Slice 1A-1 planning provenance and rollups.

- Reconciles ``BOQ Item.last_scope_revision``, ``drawing_revised_qty``,
  ``stage_plan_reconciliation_status``, and ``stage_plan_variance_qty`` strictly
  from ``BOQ Quantity Revision`` provenance (never from Frappe's Float default).
- Explicitly identifies and skips ONLY headers that contain legacy items with
  invalid ``factor <= 0``; propagates ALL unexpected exceptions without swallowing.
- Registered as a new ``[post_model_sync]`` patch so already-migrated sites
  (such as ``v16.localhost``) execute it automatically on ``bench migrate``.
"""

import frappe
from frappe.utils import flt

from construction.services.boq_operational import recompute_item_stage_reconciliation
from construction.services.quantity_revisions import update_boq_header_totals


def _find_invalid_factor_items(boq_header):
    """Return BOQ Items under ``boq_header`` that have an explicit legacy factor <= 0."""
    invalid = []
    for row in frappe.get_all(
        "BOQ Item",
        filters={"boq_header": boq_header},
        fields=["name", "factor"],
    ):
        if row.factor not in (None, "") and flt(row.factor) <= 0:
            invalid.append({"item": row.name, "factor": flt(row.factor)})
    return invalid


def _backfill_phase1a1_defaults():
    if frappe.db.table_exists("BOQ Header"):
        if frappe.db.has_column("BOQ Header", "contract_mode"):
            frappe.db.sql(
                """
                UPDATE `tabBOQ Header`
                SET contract_mode = 'Private Fixed BOQ'
                WHERE COALESCE(contract_mode, '') = ''
                """
            )
        if frappe.db.has_column("BOQ Header", "rate_change_threshold_pct"):
            frappe.db.sql(
                """
                UPDATE `tabBOQ Header`
                SET rate_change_threshold_pct = 25
                WHERE rate_change_threshold_pct IS NULL
                """
            )

    if frappe.db.table_exists("BOQ Item Stage") and frappe.db.has_column(
        "BOQ Item Stage", "stage_plan_status"
    ):
        frappe.db.sql(
            """
            UPDATE `tabBOQ Item Stage`
            SET stage_plan_status = 'Active'
            WHERE COALESCE(stage_plan_status, '') = ''
            """
        )

    if frappe.db.table_exists("BOQ Quantity Revision"):
        if frappe.db.has_column("BOQ Quantity Revision", "revision_source_type"):
            frappe.db.sql(
                """
                UPDATE `tabBOQ Quantity Revision`
                SET revision_source_type = CASE
                    WHEN revision_type = 'Original Lock' THEN 'Original Lock'
                    WHEN COALESCE(variation_order, '') != '' THEN 'Variation Order'
                    ELSE 'Standalone Correction'
                END
                WHERE COALESCE(revision_source_type, '') = ''
                """
            )
        if frappe.db.has_column("BOQ Quantity Revision", "effective_date"):
            frappe.db.sql(
                """
                UPDATE `tabBOQ Quantity Revision`
                SET effective_date = revision_date
                WHERE effective_date IS NULL
                """
            )
        if frappe.db.has_column("BOQ Quantity Revision", "scope_status"):
            frappe.db.sql(
                """
                UPDATE `tabBOQ Quantity Revision`
                SET scope_status = 'Scope Approved',
                    scope_approved_by = COALESCE(NULLIF(scope_approved_by, ''), approved_by),
                    scope_approved_on = COALESCE(scope_approved_on, approved_on)
                WHERE status = 'Approved'
                  AND COALESCE(scope_status, 'Draft') != 'Scope Approved'
                """
            )
        if frappe.db.has_column("BOQ Quantity Revision", "pricing_status"):
            frappe.db.sql(
                """
                UPDATE `tabBOQ Quantity Revision`
                SET pricing_status = CASE
                    WHEN revision_type = 'New Variation Item' OR COALESCE(rate_change_triggered, 0) = 1
                        THEN 'Commercially Approved'
                    ELSE 'Not Required'
                END
                WHERE status = 'Approved'
                  AND COALESCE(pricing_status, '') = ''
                """
            )

    if frappe.db.table_exists("BOQ Item"):
        if frappe.db.has_column("BOQ Item", "pricing_status"):
            frappe.db.sql(
                """
                UPDATE `tabBOQ Item`
                SET pricing_status = CASE
                    WHEN COALESCE(is_variation_item, 0) = 1 THEN 'Commercially Approved'
                    ELSE 'Contract Priced'
                END
                WHERE COALESCE(pricing_status, '') = ''
                """
            )
        if frappe.db.has_column("BOQ Item", "budget_status"):
            frappe.db.sql(
                """
                UPDATE `tabBOQ Item`
                SET budget_status = 'Budgeted'
                WHERE COALESCE(budget_status, '') = ''
                """
            )


def reconcile_phase1a1_site_data(*, run_backfill_defaults=True):
    """Idempotently repair Slice 1A-1 planning provenance and BOQ rollups.

    Returns a structured reconciliation summary. Unexpected errors are NEVER
    swallowed; ONLY headers with explicit legacy ``factor <= 0`` items are
    identified and skipped.
    """
    if run_backfill_defaults:
        _backfill_phase1a1_defaults()

    reconciled_items = 0
    if frappe.db.table_exists("BOQ Item"):
        for row in frappe.get_all("BOQ Item", fields=["name"]):
            recompute_item_stage_reconciliation(row.name, sync_has_stages=False)
            reconciled_items += 1

    reconciled_headers = 0
    skipped_invalid_factor_headers = []
    if frappe.db.table_exists("BOQ Header"):
        for row in frappe.get_all("BOQ Header", fields=["name"]):
            invalid_items = _find_invalid_factor_items(row.name)
            if invalid_items:
                skipped_invalid_factor_headers.append(
                    {"boq_header": row.name, "invalid_factor_items": invalid_items}
                )
                frappe.logger("construction").warning(
                    "Skipped Slice 1A-1 rollup repair for BOQ Header %s due to legacy factor <= 0 items: %s",
                    row.name,
                    invalid_items,
                )
                continue
            update_boq_header_totals(row.name)
            reconciled_headers += 1

    return {
        "reconciled_items": reconciled_items,
        "reconciled_headers": reconciled_headers,
        "skipped_invalid_factor_headers": skipped_invalid_factor_headers,
    }


def execute():
    return reconcile_phase1a1_site_data(run_backfill_defaults=True)
