"""Read-only discrepancy audit for stored BOQ header and structure rollups."""

import frappe
from frappe import _
from frappe.utils import cint, flt

from construction.services.boq_valuation import evaluate_item_revised_value

HEADER_TOTAL_FIELDS = (
    "total_contract_value",
    "total_estimated_value",
    "total_budgeted_cost",
    "total_revised_value",
)
STRUCTURE_TOTAL_FIELDS = (
    "item_count",
    "total_contract_value",
    "total_budgeted_cost",
    "total_revised_value",
)


def _aggregation_limit():
    """Translate this response text in the active request locale."""
    return _(
        "This audit mirrors current controller semantics: BOQ Header totals do not filter item docstatus; "
        "contract, estimated, and budget totals exclude variation items on both BOQ Header and BOQ Structure, "
        "while revised totals include all items (original and variation additions once) using unified banded valuation. "
        "BOQ Structure totals include only structures and items with docstatus below 2."
    )


def audit_boq_rollups(boq_header):
    """Return stored and recomputed totals without changing any BOQ records.

    This is an internal service function, not a whitelisted RPC endpoint. Only the
    Administrator session may inspect the selected BOQ's rollup values.
    """
    if frappe.session.user != "Administrator":
        frappe.throw(_("Only Administrator may audit BOQ rollups."), frappe.PermissionError)

    if not isinstance(boq_header, str) or not boq_header.strip():
        frappe.throw(_("A BOQ Header name is required."), frappe.ValidationError)

    header_rows = frappe.db.sql(
        """
        SELECT name, total_contract_value, total_estimated_value,
               total_budgeted_cost, total_revised_value
        FROM `tabBOQ Header`
        WHERE name = %s
        """,
        (boq_header,),
        as_dict=True,
    )
    if not header_rows:
        frappe.throw(_("BOQ Header {0} does not exist.").format(boq_header), frappe.DoesNotExistError)

    header_row = header_rows[0]

    item_cols = [
        "name",
        "structure",
        "docstatus",
        "is_variation_item",
        "quantity",
        "est_unit_cost",
        "contract_unit_price",
        "line_total",
        "est_line_total",
        "factor",
        "current_revised_qty",
        "current_revised_unit_price",
    ]
    if frappe.db.has_column("BOQ Item", "current_rate_bands_json"):
        item_cols.append("current_rate_bands_json")
    if frappe.db.has_column("BOQ Item", "current_revised_value"):
        item_cols.append("current_revised_value")

    # SQL fragments are fixed schema-dependent constants; values use bound parameters.
    items = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
        f"SELECT {', '.join(item_cols)} FROM `tabBOQ Item` WHERE boq_header = %s",
        (boq_header,),
        as_dict=True,
    )

    header_computed = {
        "total_contract_value": 0.0,
        "total_estimated_value": 0.0,
        "total_budgeted_cost": 0.0,
        "total_revised_value": 0.0,
    }
    items_by_structure = {}
    for item in items:
        factor = flt(item.factor) if item.factor is not None else 1.0
        is_var = cint(item.is_variation_item)
        item_revised = float(evaluate_item_revised_value(item))
        if not is_var:
            header_computed["total_contract_value"] += flt(item.line_total)
            header_computed["total_estimated_value"] += flt(item.est_line_total)
            header_computed["total_budgeted_cost"] += flt(item.quantity) * flt(item.est_unit_cost) * factor
        header_computed["total_revised_value"] += item_revised

        if cint(item.docstatus) < 2 and item.structure:
            items_by_structure.setdefault(item.structure, []).append((item, factor, is_var, item_revised))

    has_struct_revised = frappe.db.has_column("BOQ Structure", "total_revised_value")
    struct_rev_col = (
        "s.total_revised_value AS stored_total_revised_value,"
        if has_struct_revised
        else "0 AS stored_total_revised_value,"
    )
    # SQL fragments are fixed schema-dependent constants; values use bound parameters.
    structures = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
        f"""
        SELECT
            s.name,
            s.lft,
            s.rgt,
            s.item_count AS stored_item_count,
            s.total_contract_value AS stored_total_contract_value,
            s.total_budgeted_cost AS stored_total_budgeted_cost,
            {struct_rev_col}
            s.docstatus
        FROM `tabBOQ Structure` s
        WHERE s.boq_header = %s
          AND s.docstatus < 2
        ORDER BY s.lft, s.name
        """,
        (boq_header,),
        as_dict=True,
    )

    header_doc = frappe.get_doc("BOQ Header", boq_header)
    header_stored = {field: header_row.get(field) or 0 for field in HEADER_TOTAL_FIELDS}

    structure_doc = frappe.get_doc("BOQ Structure", structures[0].name) if structures else None
    struct_fields = STRUCTURE_TOTAL_FIELDS if has_struct_revised else STRUCTURE_TOTAL_FIELDS[:3]
    audited_structures = []
    for row in structures:
        item_count = 0
        contract_val = 0.0
        budget_val = 0.0
        revised_val = 0.0
        for desc in structures:
            if desc.lft >= row.lft and desc.rgt <= row.rgt:
                for item, factor, is_var, item_revised in items_by_structure.get(desc.name, ()):
                    item_count += 1
                    if not is_var:
                        contract_val += flt(item.line_total)
                        budget_val += flt(item.quantity) * flt(item.est_unit_cost) * factor
                    revised_val += item_revised

        stored = {
            "item_count": row.stored_item_count or 0,
            "total_contract_value": row.stored_total_contract_value or 0,
            "total_budgeted_cost": row.stored_total_budgeted_cost or 0,
        }
        computed = {
            "item_count": item_count,
            "total_contract_value": contract_val,
            "total_budgeted_cost": budget_val,
        }
        if has_struct_revised:
            stored["total_revised_value"] = row.stored_total_revised_value or 0
            computed["total_revised_value"] = revised_val

        audited_structures.append(
            {
                "name": row.name,
                "stored": stored,
                "computed": computed,
                "mismatched_fields": _mismatched_fields(struct_fields, stored, computed, structure_doc),
            }
        )

    return {
        "boq_header": boq_header,
        "header": {
            "stored": header_stored,
            "computed": header_computed,
            "mismatched_fields": _mismatched_fields(
                HEADER_TOTAL_FIELDS, header_stored, header_computed, header_doc
            ),
        },
        "structures": audited_structures,
        "aggregation_limit": _aggregation_limit(),
    }


def _mismatched_fields(fields, stored, computed, precision_doc):
    mismatches = []
    for field in fields:
        if field == "item_count":
            differs = cint(stored[field]) != cint(computed[field])
        else:
            precision = precision_doc.precision(field)
            differs = flt(stored[field], precision) != flt(computed[field], precision)
        if differs:
            mismatches.append(field)
    return mismatches
