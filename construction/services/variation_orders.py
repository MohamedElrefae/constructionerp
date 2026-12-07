import frappe
from frappe import _
from frappe.utils import flt

from construction.services.boq_pricing import positive_factor

APPROVED_STATUS = "Approved by Client"


def get_revised_qty(boq_item_name):
    item = frappe.db.get_value(
        "BOQ Item",
        boq_item_name,
        ["quantity", "current_revised_qty", "last_quantity_revision", "boq_header"],
        as_dict=True,
    )
    if not item:
        frappe.throw(_("BOQ Item does not exist"), frappe.DoesNotExistError)
    if (
        not item.last_quantity_revision
        and frappe.db.get_value("BOQ Header", item.boq_header, "status") != "Locked"
    ):
        return flt(item.quantity)
    return flt(item.current_revised_qty if item.current_revised_qty is not None else item.quantity)


def get_revised_boq_rows(boq_header, include_variation=False):
    """Return the current projection, including approved standalone corrections.

    Uses the unified banded valuation engine so revised_value matches BOQ Quantity Revision,
    BOQ Structure, and BOQ Header totals identically.
    """
    from construction.services.boq_operational import resolve_item_stage_reconciliation
    from construction.services.boq_valuation import evaluate_item_revised_value

    has_bands = frappe.db.has_column("BOQ Item", "current_rate_bands_json")
    has_val = frappe.db.has_column("BOQ Item", "current_revised_value")
    extra_cols = ""
    if has_bands:
        extra_cols += ", item.current_rate_bands_json"
    if has_val:
        extra_cols += ", item.current_revised_value"

    # SQL fragments are fixed schema-dependent constants; values use bound parameters.
    items = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
        f"""
        select
            item.name as boq_item,
            item.structure,
            CASE WHEN item.is_variation_item = 1 THEN 0 ELSE item.quantity END as contract_qty,
            item.quantity,
            item.contract_unit_price,
            item.line_total as contract_line_value,
            item.factor,
            item.current_revised_qty,
            item.current_revised_unit_price,
            item.has_stages,
            item.quantity_executed,
            structure.wbs_code,
            structure.title,
            structure.is_group,
            structure.is_variation_item,
            item.unit
            {extra_cols}
        from `tabBOQ Item` item
        inner join `tabBOQ Structure` structure on structure.name = item.structure
        where item.boq_header = %(boq_header)s
          and (%(include_variation)s = 1 or item.is_variation_item = 0)
        order by structure.lft
        """,
        {"boq_header": boq_header, "include_variation": int(bool(include_variation))},
        as_dict=True,
    )
    if not items:
        return []

    item_names = [row.boq_item for row in items]
    deltas = _get_approved_line_deltas(item_names)
    stages = _get_stage_totals(item_names)
    from construction.services.progress_measurement import is_scalar_measurement_locked

    ledger_active = is_scalar_measurement_locked(boq_header)

    rows = []
    for row in items:
        delta = deltas.get(row.boq_item, {})
        stage = stages.get(row.boq_item, {})
        vo_qty_delta = flt(delta.get("qty_delta"))
        vo_value_delta = flt(delta.get("value_delta"))
        factor = positive_factor(row.factor)
        revised_qty = flt(
            row.current_revised_qty if row.current_revised_qty is not None else row.contract_qty
        )
        revised_value = float(evaluate_item_revised_value(row))
        planning = resolve_item_stage_reconciliation(row.boq_item) or {}
        if ledger_active or not row.has_stages:
            measured_qty = flt(row.quantity_executed)
        else:
            measured_qty = flt(stage.get("measured_qty"))
        rows.append(
            {
                "boq_item": row.boq_item,
                "structure": row.structure,
                "wbs_code": row.wbs_code,
                "title": row.title,
                "unit": row.unit,
                "is_group": row.is_group,
                "is_variation_item": row.is_variation_item,
                "contract_qty": flt(row.contract_qty),
                "vo_qty_delta": vo_qty_delta,
                "revised_qty": revised_qty,
                "planning_qty": flt(planning.get("target_qty", revised_qty)),
                "last_scope_revision": planning.get("last_scope_revision"),
                "stage_plan_reconciliation_status": planning.get("status"),
                "stage_plan_variance_qty": flt(planning.get("variance")),
                "contract_unit_price": flt(row.contract_unit_price),
                "contract_line_value": flt(row.contract_qty) * flt(row.contract_unit_price) * factor,
                "vo_value_delta": vo_value_delta,
                "revised_value": revised_value,
                "measured_qty": measured_qty,
                "certified_qty": flt(stage.get("certified_qty")),
            }
        )
    return rows


def _get_approved_line_deltas(item_names):
    rows = frappe.db.sql(
        """
        select
            line.boq_item,
            coalesce(sum(line.delta_qty), 0) as qty_delta,
            coalesce(sum(line.line_delta_value), 0) as value_delta
        from `tabVO Line` line
        inner join `tabVariation Order` vo on vo.name = line.parent
        where line.boq_item in %(item_names)s
          and line.line_type in ('Quantity Change', 'Omission')
          and vo.status = %(approved_status)s
          and vo.docstatus < 2
        group by line.boq_item
        """,
        {"item_names": tuple(item_names), "approved_status": APPROVED_STATUS},
        as_dict=True,
    )
    return {row.boq_item: row for row in rows}


def get_revised_variation_rows(boq_header):
    """Return variation items created by approved New Item VOs / New Drawing Work Items."""
    from construction.services.boq_operational import resolve_item_stage_reconciliation
    from construction.services.boq_valuation import evaluate_item_revised_value

    has_bands = frappe.db.has_column("BOQ Item", "current_rate_bands_json")
    has_val = frappe.db.has_column("BOQ Item", "current_revised_value")
    extra_cols = ""
    if has_bands:
        extra_cols += ", item.current_rate_bands_json"
    if has_val:
        extra_cols += ", item.current_revised_value"

    # SQL fragments are fixed schema-dependent constants; values use bound parameters.
    rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
        f"""
        select
            item.name as boq_item,
            item.structure,
            item.quantity,
            item.current_revised_qty,
            item.contract_unit_price,
            item.current_revised_unit_price,
            COALESCE(item.current_revised_qty, item.quantity) as delta_qty,
            COALESCE(item.current_revised_unit_price, item.contract_unit_price) as revised_unit_price,
            item.factor,
            structure.wbs_code,
            structure.title,
            structure.variation_order,
            item.unit
            {extra_cols}
        from `tabBOQ Item` item
        inner join `tabBOQ Structure` structure on structure.name = item.structure
        where item.boq_header = %(boq_header)s
          and item.is_variation_item = 1
        order by structure.lft
        """,
        {"boq_header": boq_header},
        as_dict=True,
    )
    for row in rows:
        row.revised_line_value = float(evaluate_item_revised_value(row))
        planning = resolve_item_stage_reconciliation(row.boq_item) or {}
        row.planning_qty = flt(planning.get("target_qty"))
        row.last_scope_revision = planning.get("last_scope_revision")
        row.stage_plan_reconciliation_status = planning.get("status")
        row.stage_plan_variance_qty = flt(planning.get("variance"))
    return rows


def _get_stage_totals(item_names):
    from construction.services.ipc_service import is_ipc_certification_locked

    rows = frappe.db.sql(
        """
        select
            boq_item,
            coalesce(sum(measured_executed_qty), 0) as measured_qty,
            coalesce(sum(certified_qty), 0) as certified_qty
        from `tabBOQ Item Stage`
        where boq_item in %(item_names)s
        group by boq_item
        """,
        {"item_names": tuple(item_names)},
        as_dict=True,
    )
    by_item = {row.boq_item: frappe._dict(row) for row in rows}
    item_rows = frappe.db.sql(
        """
        select
            name as boq_item,
            boq_header,
            coalesce(quantity_certified, 0) as quantity_certified
        from `tabBOQ Item`
        where name in %(item_names)s
        """,
        {"item_names": tuple(item_names)},
        as_dict=True,
    )
    header_lock_cache = {}
    for item_row in item_rows:
        hdr = item_row.boq_header
        if hdr not in header_lock_cache:
            header_lock_cache[hdr] = is_ipc_certification_locked(hdr)
        if header_lock_cache[hdr]:
            entry = by_item.setdefault(
                item_row.boq_item,
                frappe._dict({"boq_item": item_row.boq_item, "measured_qty": 0.0, "certified_qty": 0.0}),
            )
            entry.certified_qty = flt(item_row.quantity_certified)
    return by_item
