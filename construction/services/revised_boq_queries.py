import frappe
from frappe.utils import flt

from construction.services.boq_pricing import positive_factor


def validate_report_factors(boq_header):
    """Read-only reports must refuse invalid legacy factors as writers do."""
    for row in frappe.get_all("BOQ Item", filters={"boq_header": boq_header}, fields=["name", "factor"]):
        positive_factor(row.factor)


def get_original_boq(boq_header):
    """Return the original BOQ view using original_qty.

    Shows only non-variation items with original contract values.
    """
    validate_report_factors(boq_header)
    rows = frappe.db.sql(
        """
        SELECT
            item.name as boq_item,
            item.structure,
            structure.wbs_code,
            structure.title,
            item.unit,
            item.original_qty as contract_qty,
            item.contract_unit_price,
            item.original_qty * item.contract_unit_price * COALESCE(item.factor, 1.0) as contract_line_value
        FROM `tabBOQ Item` item
        INNER JOIN `tabBOQ Structure` structure ON structure.name = item.structure
        WHERE item.boq_header = %(boq_header)s
          AND item.is_variation_item = 0
        ORDER BY structure.lft
    """,
        {"boq_header": boq_header},
        as_dict=True,
    )

    return rows


def get_revised_boq(boq_header):
    """Return the current revised BOQ view.

    Uses the unified banded valuation expression (falling back to single-rate for legacy v1 rows).
    Includes both contract and variation items.
    """
    from construction.services.boq_operational import resolve_item_stage_reconciliation
    from construction.services.boq_valuation import item_revised_value_sql

    validate_report_factors(boq_header)
    has_bands = frappe.db.has_column("BOQ Item", "current_rate_bands_json")
    has_val = frappe.db.has_column("BOQ Item", "current_revised_value")
    revised_expr = (
        item_revised_value_sql(alias="item")
        if (has_bands and has_val)
        else "COALESCE(item.current_revised_qty, item.quantity) * COALESCE(item.current_revised_unit_price, item.contract_unit_price) * COALESCE(item.factor, 1.0)"
    )
    # SQL fragments are fixed schema-dependent constants; values use bound parameters.
    rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
        f"""
        SELECT
            item.name as boq_item,
            item.structure,
            structure.wbs_code,
            structure.title,
            item.unit,
            item.is_variation_item,
            item.original_qty,
            item.current_revised_qty,
            item.current_revised_qty - item.original_qty as delta_qty,
            item.current_revised_qty - item.original_qty as delta_from_contract_qty,
            item.contract_unit_price,
            item.current_revised_unit_price,
            item.original_qty * item.contract_unit_price * COALESCE(item.factor, 1.0) as original_value,
            ({revised_expr}) as revised_value,
            ({revised_expr}) -
            (item.original_qty * item.contract_unit_price * COALESCE(item.factor, 1.0)) as delta_value
        FROM `tabBOQ Item` item
        INNER JOIN `tabBOQ Structure` structure ON structure.name = item.structure
        WHERE item.boq_header = %(boq_header)s
        ORDER BY structure.lft
    """,
        {"boq_header": boq_header},
        as_dict=True,
    )

    for row in rows:
        planning = resolve_item_stage_reconciliation(row.boq_item) or {}
        row.planning_qty = flt(planning.get("target_qty"))
        row.last_scope_revision = planning.get("last_scope_revision")
        row.stage_plan_reconciliation_status = planning.get("status")
        row.stage_plan_variance_qty = flt(planning.get("variance"))

    return rows


def get_quantity_history(boq_item):
    """Return full quantity revision timeline for a BOQ Item.

    Ordered by revision_date descending.
    """
    rows = frappe.db.sql(
        """
        SELECT
            name,
            revision_date,
            revision_type,
            previous_qty,
            revised_qty,
            delta_qty,
            delta_from_contract_qty,
            change_pct,
            change_pct_from_contract,
            contract_unit_price,
            revised_unit_price,
            previous_value,
            revised_value,
            delta_value,
            rate_change_triggered,
            variation_order,
            status,
            approved_by,
            approved_on
        FROM `tabBOQ Quantity Revision`
        WHERE boq_item = %(boq_item)s
        ORDER BY revision_date DESC, modified DESC
    """,
        {"boq_item": boq_item},
        as_dict=True,
    )

    return rows


def get_vo_impact(boq_header):
    """Return commercial impact grouped by Variation Order.

    Sums delta_value per VO for the given BOQ Header.
    """
    rows = frappe.db.sql(
        """
        SELECT
            rev.variation_order,
            vo.vo_number,
            vo.vo_date,
            vo.status,
            COUNT(rev.name) as revision_count,
            SUM(rev.delta_value) as total_delta_value,
            SUM(CASE WHEN rev.delta_value > 0 THEN rev.delta_value ELSE 0 END) as positive_delta,
            SUM(CASE WHEN rev.delta_value < 0 THEN rev.delta_value ELSE 0 END) as negative_delta
        FROM `tabBOQ Quantity Revision` rev
        INNER JOIN `tabVariation Order` vo ON vo.name = rev.variation_order
        WHERE rev.boq_header = %(boq_header)s
          AND rev.status = 'Approved'
        GROUP BY rev.variation_order
        ORDER BY vo.vo_date DESC
    """,
        {"boq_header": boq_header},
        as_dict=True,
    )

    return rows


def get_omitted_items(boq_header):
    """Return items that have been fully omitted.

    current_revised_qty = 0 and is_variation_item = 0.
    """
    validate_report_factors(boq_header)
    rows = frappe.db.sql(
        """
        SELECT
            item.name as boq_item,
            item.structure,
            structure.wbs_code,
            structure.title,
            item.unit,
            item.original_qty,
            item.current_revised_qty,
            item.contract_unit_price,
            item.original_qty * item.contract_unit_price * COALESCE(item.factor, 1.0) as original_value
        FROM `tabBOQ Item` item
        INNER JOIN `tabBOQ Structure` structure ON structure.name = item.structure
        WHERE item.boq_header = %(boq_header)s
          AND item.is_variation_item = 0
          AND COALESCE(item.current_revised_qty, item.quantity) = 0
        ORDER BY structure.lft
    """,
        {"boq_header": boq_header},
        as_dict=True,
    )

    return rows


def get_variation_items(boq_header):
    """Return all variation items for a BOQ Header."""
    from construction.services.boq_operational import resolve_item_stage_reconciliation
    from construction.services.boq_valuation import item_revised_value_sql

    validate_report_factors(boq_header)
    has_bands = frappe.db.has_column("BOQ Item", "current_rate_bands_json")
    has_val = frappe.db.has_column("BOQ Item", "current_revised_value")
    revised_expr = (
        item_revised_value_sql(alias="item")
        if (has_bands and has_val)
        else "item.current_revised_qty * COALESCE(item.current_revised_unit_price, item.contract_unit_price) * COALESCE(item.factor, 1.0)"
    )
    # SQL fragments are fixed schema-dependent constants; values use bound parameters.
    rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
        f"""
        SELECT
            item.name as boq_item,
            item.structure,
            structure.wbs_code,
            structure.title,
            item.unit,
            item.original_qty,
            item.current_revised_qty,
            item.contract_unit_price,
            item.current_revised_unit_price,
            item.variation_order,
            ({revised_expr}) as revised_value
        FROM `tabBOQ Item` item
        INNER JOIN `tabBOQ Structure` structure ON structure.name = item.structure
        WHERE item.boq_header = %(boq_header)s
          AND item.is_variation_item = 1
        ORDER BY structure.lft
    """,
        {"boq_header": boq_header},
        as_dict=True,
    )

    return rows
