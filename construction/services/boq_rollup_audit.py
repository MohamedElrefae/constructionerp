"""Read-only discrepancy audit for stored BOQ header and structure rollups.

``audit_boq_rollups`` preserves its existing Administrator-only header/structure
behaviour.  ``audit_boq_location_quantities`` adds the FD-21 F5 scoped
QS/Finance independent quantity/location discrepancy view over Accepted
Progress Measurement Lines.  It never writes, never rounds legacy 3dp history
and never attributes financial values or cash to villas.
"""

from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import frappe
from frappe import _
from frappe.utils import cint, flt

from construction.services.boq_valuation import evaluate_item_revised_value

TWO_PLACES = Decimal("0.01")
ZERO = Decimal("0.00")
FLOAT_NOISE = Decimal("0.000000001")
LOCATION_AUDIT_ROLES = frozenset(
    {
        "QS Engineer",
        "Accountant",
        "Accounts Manager",
        "Construction Owner",
        "Contracts Manager",
        "System Manager",
    }
)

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


# ---------------------------------------------------------------------------
# FD-21 F5 scoped quantity/location discrepancy audit (read-only)
# ---------------------------------------------------------------------------


def _audit_decimal(value, label):
    if value is None or value == "":
        return ZERO
    if isinstance(value, bool):
        frappe.throw(
            _("Location audit quantity for {0} is not a valid decimal.").format(label),
            frappe.ValidationError,
        )
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        frappe.throw(
            _("Location audit quantity for {0} is not a valid decimal.").format(label),
            frappe.ValidationError,
        )
    if not parsed.is_finite():
        frappe.throw(
            _("Location audit quantity for {0} is not a valid decimal.").format(label),
            frappe.ValidationError,
        )
    return parsed


def _audit_qty_text(value):
    dec = value if isinstance(value, Decimal) else Decimal(str(value or 0))
    text = format(dec, "f")
    if "." not in text:
        return text + ".00"
    integer, fraction = text.split(".")
    if len(fraction) < 2:
        fraction = fraction.ljust(2, "0")
    return f"{integer}.{fraction}"


def _audit_places(value):
    dec = value if isinstance(value, Decimal) else Decimal(str(value or 0))
    return max(0, -dec.as_tuple().exponent)


def _audit_clean_date(value):
    if value is None or str(value).strip() == "":
        return str(frappe.utils.nowdate())[:10]
    text = str(value).strip()[:10]
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as exc:
        raise frappe.ValidationError(_("As-of Date must be a valid date.")) from exc


def _audit_visible_at_cutoff(row, cutoff_date, cutoff_end_dt):
    measurement_date = fp_getdate(row.get("measurement_date"))
    period_cutoff = fp_getdate(row.get("period_cutoff_date") or row.get("measurement_date"))
    if measurement_date > period_cutoff:
        return False
    is_genuine_system_opening = (
        str(row.get("measurement_type") or "") == "Opening Measurement"
        and cint(row.get("is_system_opening")) == 1
        and not row.get("qs_accepted_on")
    )
    if is_genuine_system_opening:
        return period_cutoff <= cutoff_date
    if measurement_date > cutoff_date or period_cutoff > cutoff_date:
        return False
    accepted_on = row.get("qs_accepted_on")
    if not accepted_on:
        return False
    return fp_get_datetime(accepted_on) <= cutoff_end_dt


def fp_getdate(value):
    from frappe.utils import getdate

    return getdate(value)


def fp_get_datetime(value):
    from frappe.utils import get_datetime

    return get_datetime(value)


def _audit_policy_mode(line, policies):
    item = str(line.get("boq_item") or "")
    stage = str(line.get("boq_item_stage") or "").strip()
    version = cint(line.get("measurement_policy_version"))
    matching = [
        row
        for row in policies
        if str(row.get("boq_item") or "") == item
        and str(row.get("boq_item_stage") or "").strip() == stage
        and cint(row.get("policy_version")) == version
        and row.get("status") in ("Active", "Superseded")
    ]
    if not matching and version == 0:
        return None
    if not matching:
        # A stamped version without an approved policy row is a discrepancy
        # signal; resolve by effective date only when history is unambiguous.
        as_of = str(line.get("measurement_date") or "")[:10]
        history = [
            row
            for row in policies
            if str(row.get("boq_item") or "") == item
            and str(row.get("boq_item_stage") or "").strip() == stage
            and row.get("status") in ("Active", "Superseded")
            and str(row.get("effective_date") or "")[:10] <= as_of
        ]
        matching = history
    if not matching:
        return None
    chosen = max(
        matching,
        key=lambda row: (
            str(row.get("effective_date") or "")[:10],
            cint(row.get("policy_version")),
            str(row.get("name") or ""),
        ),
    )
    return chosen.get("measurement_mode")


def _audit_authorize_location_reader(project, boq_header, user=None):
    user = user or frappe.session.user
    if not user or user == "Guest":
        frappe.throw(_("Authentication is required."), frappe.PermissionError)
    project = str(project or "").strip()
    boq_header = str(boq_header or "").strip()
    if not project or not boq_header:
        frappe.throw(_("Project and BOQ Header are required."), frappe.ValidationError)
    header = frappe.db.get_value("BOQ Header", boq_header, ["name", "project", "status"], as_dict=True)
    if not header:
        frappe.throw(_("BOQ Header {0} does not exist.").format(boq_header), frappe.DoesNotExistError)
    if str(header.get("project") or "") != project:
        frappe.throw(_("Not permitted."), frappe.PermissionError)
    if user != "Administrator":
        if not frappe.db.get_value("User", user, "enabled"):
            frappe.throw(_("User account is disabled."), frappe.PermissionError)
        roles = set(frappe.get_roles(user))
        if not roles.intersection(LOCATION_AUDIT_ROLES):
            frappe.throw(_("Not permitted."), frappe.PermissionError)
        for doctype, ptype, doc in (
            ("Project", "read", project),
            ("BOQ Header", "read", boq_header),
            ("BOQ Item", "read", None),
            ("BOQ Item Stage", "read", None),
            ("Progress Measurement", "read", None),
        ):
            if doc is None:
                frappe.has_permission(doctype, ptype, user=user, throw=True)
            else:
                frappe.has_permission(doctype, ptype, doc=doc, user=user, throw=True)
        from construction.services.project_location_access import resolve_location_access

        decision = resolve_location_access(project, boq_header, "read", user)
        if not decision.get("allowed") or not decision.get("full_header"):
            frappe.throw(_("Not permitted."), frappe.PermissionError)
        from construction.services.progress_measurement import (
            _get_allowed_execution_nodes_for_user,
        )

        allowed_nodes = _get_allowed_execution_nodes_for_user(user)
        if allowed_nodes is not None:
            stages = frappe.get_all(
                "BOQ Item Stage",
                filters={"boq_header": boq_header},
                fields=["execution_node"],
                limit_page_length=0,
            )
            items = frappe.get_all(
                "BOQ Item",
                filters={"boq_header": boq_header},
                fields=["planned_execution_node"],
                limit_page_length=0,
            )
            for row in list(stages) + list(items):
                node = row.get("execution_node") or row.get("planned_execution_node")
                if node and node not in allowed_nodes:
                    frappe.throw(_("Not permitted."), frappe.PermissionError)
    return dict(header)


def _audit_filter_nodes(project, root, user):
    if not root:
        return None
    if not frappe.db.table_exists("Execution Breakdown Node"):
        frappe.throw(_("Execution breakdown filter is unavailable."), frappe.ValidationError)
    rows = frappe.get_all(
        "Execution Breakdown Node",
        filters={"project": project},
        fields=["name", "parent_node", "disabled"],
        limit_page_length=0,
    )
    by_name = {row.get("name"): dict(row) for row in rows}
    if root not in by_name or cint(by_name[root].get("disabled")):
        frappe.throw(_("Not permitted."), frappe.PermissionError)
    if user != "Administrator":
        from construction.services.progress_measurement import (
            _get_allowed_execution_nodes_for_user,
        )

        allowed = _get_allowed_execution_nodes_for_user(user)
        if allowed is not None and root not in allowed:
            frappe.throw(_("Not permitted."), frappe.PermissionError)
    children = {}
    for row in rows:
        parent = row.get("parent_node")
        if parent:
            children.setdefault(parent, []).append(row.get("name"))
    keep = set()
    queue = [root]
    while queue:
        current = queue.pop(0)
        if current in keep:
            continue
        keep.add(current)
        queue.extend(children.get(current, ()))
    return keep


def audit_boq_location_quantities(
    project,
    boq_header,
    *,
    boq_item=None,
    boq_item_stage=None,
    execution_breakdown=None,
    as_of_date=None,
    user=None,
):
    """Return an independent, read-only quantity/location discrepancy audit.

    QS and Finance callers require full BOQ Header location scope, complete
    Execution Breakdown visibility and normal project/header/Scope Context
    permission.  Source Accepted Progress Measurement Lines are re-summed with
    exact Decimal arithmetic and compared with cached item/stage/unit rollups.
    Evidence Only lines contribute zero; legacy extra precision is reported
    read-only and never rounded.  No rows are written and no financial or
    villa cash attribution is produced.
    """
    user = user or frappe.session.user
    header = _audit_authorize_location_reader(project, boq_header, user)
    cutoff = _audit_clean_date(as_of_date)
    cutoff_date = date.fromisoformat(cutoff)
    cutoff_end_dt = datetime.combine(cutoff_date, time(23, 59, 59, 999999))

    items = [
        dict(row)
        for row in frappe.get_all(
            "BOQ Item",
            filters={"boq_header": boq_header},
            fields=[
                "name",
                "boq_header",
                "structure",
                "cost_item",
                "unit",
                "has_stages",
                "quantity",
                "quantity_executed",
                "quantity_certified",
                "planned_execution_node",
            ],
            order_by="name asc",
            limit_page_length=0,
        )
    ]
    item_by_name = {row["name"]: row for row in items}
    total_item_count = len(items)
    total_stage_count = 0
    if boq_item:
        if boq_item not in item_by_name:
            frappe.throw(_("BOQ Item {0} does not exist.").format(boq_item), frappe.DoesNotExistError)
        items = [item_by_name[boq_item]]
    stages = [
        dict(row)
        for row in frappe.get_all(
            "BOQ Item Stage",
            filters={"boq_header": boq_header},
            fields=[
                "name",
                "boq_item",
                "boq_header",
                "stage_code",
                "stage_name",
                "planned_qty",
                "measured_executed_qty",
                "certified_qty",
                "execution_node",
                "stage_plan_status",
            ],
            order_by="name asc",
            limit_page_length=0,
        )
    ]
    if boq_item:
        stages = [row for row in stages if row.get("boq_item") == boq_item]
    stage_by_name = {row["name"]: row for row in stages}
    total_stage_count = len(stages)
    if boq_item_stage:
        if boq_item_stage not in stage_by_name:
            frappe.throw(
                _("BOQ Item Stage {0} does not exist.").format(boq_item_stage),
                frappe.DoesNotExistError,
            )
        stages = [stage_by_name[boq_item_stage]]

    keep_nodes = _audit_filter_nodes(project, execution_breakdown, user)
    if keep_nodes is not None:
        stages = [
            row for row in stages if not row.get("execution_node") or row.get("execution_node") in keep_nodes
        ]
        items = [
            row
            for row in items
            if not row.get("planned_execution_node")
            or row.get("planned_execution_node") in keep_nodes
            or any(stage.get("boq_item") == row["name"] for stage in stages)
        ]
        stage_by_name = {row["name"]: row for row in stages}
        item_by_name = {row["name"]: row for row in items}

    units = [
        dict(row)
        for row in frappe.get_all(
            "Project Location",
            filters={"project": project, "boq_header": boq_header},
            fields=[
                "name",
                "location_code",
                "actual_villa_no",
                "plot_no",
                "zone",
                "title_en",
                "title_ar",
                "status",
            ],
            order_by="location_code asc",
            limit_page_length=0,
        )
    ]
    unit_by_name = {row["name"]: row for row in units}

    policies = [
        dict(row)
        for row in frappe.get_all(
            "Location Measurement Policy",
            filters={"boq_header": boq_header},
            fields=[
                "name",
                "boq_item",
                "boq_item_stage",
                "measurement_mode",
                "policy_version",
                "effective_date",
                "status",
            ],
            limit_page_length=0,
        )
    ]

    pm_rows = frappe.get_all(
        "Progress Measurement",
        filters={"boq_header": boq_header, "status": "Accepted"},
        fields=[
            "name",
            "measurement_type",
            "measurement_date",
            "period_cutoff_date",
            "qs_accepted_on",
            "imported_on",
            "is_system_opening",
            "creation",
            "status",
        ],
        limit_page_length=0,
    )
    pm_by_name = {row.get("name"): dict(row) for row in pm_rows}
    pm_names = tuple(pm_by_name)
    line_rows = []
    if pm_names:
        line_rows = frappe.get_all(
            "Progress Measurement Line",
            filters={"parent": ["in", list(pm_names)]},
            fields=[
                "name",
                "parent",
                "idx",
                "boq_item",
                "boq_item_stage",
                "project_location",
                "location_ref",
                "execution_node",
                "period_qty_delta",
                "previous_accepted_qty",
                "resulting_cumulative_qty",
                "entered_value",
                "entered_value_raw",
                "measurement_policy_version",
                "is_explicit_zero",
                "entry_mode",
            ],
            limit_page_length=0,
        )

    accepted_lines = []
    for raw_line in line_rows:
        line = dict(raw_line)
        pm = pm_by_name.get(line.get("parent"))
        if not pm:
            continue
        line["measurement_type"] = pm.get("measurement_type")
        line["measurement_date"] = pm.get("measurement_date")
        line["period_cutoff_date"] = pm.get("period_cutoff_date")
        line["qs_accepted_on"] = pm.get("qs_accepted_on")
        line["is_system_opening"] = pm.get("is_system_opening", 0)
        line["imported_on"] = pm.get("imported_on")
        line["pm_creation"] = pm.get("creation")
        if _audit_visible_at_cutoff(line, cutoff_date, cutoff_end_dt):
            accepted_lines.append(line)

    item_names = set(item_by_name)
    stage_names = set(stage_by_name)
    accepted_by_item = {}
    accepted_by_stage = {}
    accepted_by_key = {}
    line_count_by_key = {}
    latest_by_key = {}
    precision_exceptions = []
    foreign_location_lines = []
    evidence_only_anomalies = []
    legacy_unmapped_count = 0
    audit_trail = []
    evidence_only_count = 0

    for line in sorted(
        accepted_lines,
        key=lambda row: (
            str(row.get("period_cutoff_date") or row.get("measurement_date") or "")[:10],
            str(row.get("measurement_date") or "")[:10],
            str(
                row.get("qs_accepted_on")
                or row.get("imported_on")
                or row.get("pm_creation")
                or row.get("creation")
                or ""
            ),
            str(row.get("parent") or ""),
            cint(row.get("idx")),
            str(row.get("name") or ""),
        ),
    ):
        item_id = str(line.get("boq_item") or "").strip()
        stage_id = str(line.get("boq_item_stage") or "").strip()
        if item_id not in item_names:
            continue
        if boq_item and item_id != boq_item:
            continue
        if stage_id and stage_id not in stage_names:
            continue
        if boq_item_stage and stage_id != boq_item_stage:
            continue
        location = str(line.get("project_location") or "").strip()
        location_ref = str(line.get("location_ref") or "").strip()
        if location and location not in unit_by_name:
            foreign_location_lines.append(
                {
                    "progress_measurement": line.get("parent"),
                    "measurement_line": line.get("name"),
                    "boq_item": item_id,
                    "boq_item_stage": stage_id or None,
                    "project_location": location,
                    "reason": "foreign_or_missing_project_location",
                }
            )
            continue
        if not location and location_ref:
            legacy_unmapped_count += 1
        if keep_nodes is not None:
            node = line.get("execution_node") or (
                stage_by_name.get(stage_id, {}).get("execution_node") if stage_id else None
            )
            if node and node not in keep_nodes:
                continue

        raw_delta = _audit_decimal(line.get("period_qty_delta"), "period_qty_delta")
        raw_line_precision = []
        for field in (
            "entered_value_raw",
            "entered_value",
            "previous_accepted_qty",
            "period_qty_delta",
            "resulting_cumulative_qty",
        ):
            value = line.get(field)
            if value is None or value == "":
                continue
            try:
                dec_value = Decimal(str(value).strip())
            except (InvalidOperation, ValueError):
                continue
            if not dec_value.is_finite():
                continue
            quantized = dec_value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
            raw_extra_places = field == "entered_value_raw" and _audit_places(dec_value) > 2
            if not raw_extra_places and abs(dec_value - quantized) <= FLOAT_NOISE:
                continue
            governed = cint(line.get("measurement_policy_version")) > 0
            classification = "new_precision_violation" if governed else "legacy_3dp_read_only"
            entry = {
                "progress_measurement": line.get("parent"),
                "measurement_line": line.get("name"),
                "measurement_date": str(line.get("measurement_date") or "")[:10],
                "boq_item": item_id,
                "boq_item_stage": stage_id or None,
                "project_location": location or None,
                "field": field,
                "raw_value": str(value),
                "decimal_places": _audit_places(dec_value),
                "classification": classification,
                "read_only": classification == "legacy_3dp_read_only",
                "rounded": False,
                "policy_version": cint(line.get("measurement_policy_version")),
            }
            precision_exceptions.append(entry)
            raw_line_precision.append(entry)

        policy_mode = _audit_policy_mode(line, policies)
        contribution = raw_delta
        if policy_mode == "Evidence Only":
            evidence_only_count += 1
            contribution = ZERO
            if raw_delta != ZERO:
                evidence_only_anomalies.append(
                    {
                        "progress_measurement": line.get("parent"),
                        "measurement_line": line.get("name"),
                        "boq_item": item_id,
                        "boq_item_stage": stage_id or None,
                        "project_location": location or None,
                        "stored_period_qty_delta": _audit_qty_text(raw_delta),
                    }
                )

        key = (item_id, stage_id or "", location or "AGGREGATE")
        accepted_by_key[key] = accepted_by_key.get(key, ZERO) + contribution
        line_count_by_key[key] = line_count_by_key.get(key, 0) + 1
        accepted_by_item[item_id] = accepted_by_item.get(item_id, ZERO) + contribution
        if stage_id:
            accepted_by_stage[stage_id] = accepted_by_stage.get(stage_id, ZERO) + contribution
        latest_by_key[key] = line
        audit_trail.append(
            {
                "progress_measurement": line.get("parent"),
                "measurement_line": line.get("name"),
                "measurement_type": line.get("measurement_type"),
                "measurement_date": str(line.get("measurement_date") or "")[:10],
                "period_cutoff_date": str(
                    line.get("period_cutoff_date") or line.get("measurement_date") or ""
                )[:10],
                "qs_accepted_on": str(line.get("qs_accepted_on") or "") or None,
                "boq_item": item_id,
                "boq_item_stage": stage_id or None,
                "project_location": location or None,
                "location_ref": location_ref or None,
                "execution_node": line.get("execution_node") or None,
                "period_qty_delta": _audit_qty_text(contribution),
                "stored_period_qty_delta": _audit_qty_text(raw_delta),
                "policy_mode": policy_mode or "legacy_aggregate",
                "measurement_policy_version": cint(line.get("measurement_policy_version")),
                "precision_exception": bool(raw_line_precision),
                "entry_mode": line.get("entry_mode") or None,
                "line_count": 1,
            }
        )

    today = str(frappe.utils.nowdate())[:10]
    historical_cutoff = cutoff < today
    discrepancies = []
    # Live BOQ Item / BOQ Item Stage caches reflect current state, not an
    # arbitrary past cutoff.  Comparing a historical independent sum with
    # those caches would invent discrepancies whenever later (or late-accepted)
    # movements exist after the requested cutoff.  Keep the cache comparison
    # for the current cutoff only; historical audits still compare stored
    # line-level cumulative basis below.
    if not historical_cutoff:
        for item in items:
            item_id = item["name"]
            independent = accepted_by_item.get(item_id, ZERO)
            stored = _audit_decimal(item.get("quantity_executed"), "quantity_executed")
            if abs(independent - stored) > FLOAT_NOISE:
                discrepancies.append(
                    {
                        "discrepancy_type": "boq_item_quantity",
                        "boq_item": item_id,
                        "boq_item_title": item.get("cost_item") or "",
                        "boq_item_stage": None,
                        "project_location": None,
                        "uom": item.get("unit") or "",
                        "stored_qty": _audit_qty_text(stored),
                        "independent_qty": _audit_qty_text(independent),
                        "variance": _audit_qty_text(independent - stored),
                    }
                )
        for stage in stages:
            stage_id = stage["name"]
            independent = accepted_by_stage.get(stage_id, ZERO)
            stored = _audit_decimal(stage.get("measured_executed_qty"), "measured_executed_qty")
            if abs(independent - stored) > FLOAT_NOISE:
                item = item_by_name.get(stage.get("boq_item"), {})
                discrepancies.append(
                    {
                        "discrepancy_type": "boq_item_stage_quantity",
                        "boq_item": stage.get("boq_item"),
                        "boq_item_title": item.get("cost_item") or "",
                        "boq_item_stage": stage_id,
                        "project_location": None,
                        "uom": item.get("unit") or "",
                        "stored_qty": _audit_qty_text(stored),
                        "independent_qty": _audit_qty_text(independent),
                        "variance": _audit_qty_text(independent - stored),
                    }
                )
    for key, latest in sorted(latest_by_key.items()):
        independent = accepted_by_key.get(key, ZERO)
        stored = _audit_decimal(latest.get("resulting_cumulative_qty"), "resulting_cumulative_qty")
        item_id, stage_id, loc = key
        if abs(independent - stored) > FLOAT_NOISE:
            unit = unit_by_name.get(loc, {})
            item = item_by_name.get(item_id, {})
            discrepancies.append(
                {
                    "discrepancy_type": "unit_cumulative_quantity",
                    "boq_item": item_id,
                    "boq_item_title": item.get("cost_item") or "",
                    "boq_item_stage": stage_id or None,
                    "project_location": None if loc == "AGGREGATE" else loc,
                    "location_code": unit.get("location_code") or "",
                    "title_en": unit.get("title_en") or "",
                    "title_ar": unit.get("title_ar") or "",
                    "uom": item.get("unit") or "",
                    "stored_qty": _audit_qty_text(stored),
                    "independent_qty": _audit_qty_text(independent),
                    "variance": _audit_qty_text(independent - stored),
                }
            )

    by_uom = {}
    for item in items:
        uom = item.get("unit") or ""
        independent = accepted_by_item.get(item["name"], ZERO)
        bucket = by_uom.setdefault(
            uom,
            {
                "uom": uom,
                "accepted_total_qty": ZERO,
                "item_count": 0,
                "line_count": 0,
            },
        )
        bucket["accepted_total_qty"] += independent
        bucket["item_count"] += 1
        bucket["line_count"] += sum(
            count for key, count in line_count_by_key.items() if key[0] == item["name"]
        )
    uom_summary = {
        uom: {
            "uom": uom,
            "accepted_total_qty": _audit_qty_text(bucket["accepted_total_qty"]),
            "item_count": bucket["item_count"],
            "line_count": bucket["line_count"],
        }
        for uom, bucket in sorted(by_uom.items())
    }

    filtered = bool(
        boq_item
        or boq_item_stage
        or execution_breakdown
        or len(items) != total_item_count
        or len(stages) != total_stage_count
    )
    return {
        "project": project,
        "boq_header": boq_header,
        "boq_header_status": header.get("status"),
        "as_of_date": cutoff,
        "filters": {
            "boq_item": boq_item or None,
            "boq_item_stage": boq_item_stage or None,
            "execution_breakdown": execution_breakdown or None,
        },
        "historical_cutoff": historical_cutoff,
        "stored_cache_comparison_applied": not historical_cutoff,
        "read_only": True,
        "mutations_permitted": False,
        "financial_attribution": False,
        "villa_cash_attribution": False,
        "ledger_posting": False,
        "complete": not filtered,
        "visible_subtotal": True,
        "reason": "visible_subtotal" if filtered else "complete",
        "uom_safe": True,
        "cross_uom_sum_blocked": True,
        "summary": {
            "item_count": len(items),
            "stage_count": len(stages),
            "unit_count": len(units),
            "accepted_line_count": len(audit_trail),
            "historical_cutoff": historical_cutoff,
            "stored_cache_comparison_applied": not historical_cutoff,
            "evidence_only_line_count": evidence_only_count,
            "discrepancy_count": len(discrepancies),
            "precision_exception_count": len(precision_exceptions),
            "foreign_location_count": len(foreign_location_lines),
            "evidence_only_anomaly_count": len(evidence_only_anomalies),
            "legacy_unmapped_location_ref_count": legacy_unmapped_count,
            "clean": not (
                discrepancies or precision_exceptions or foreign_location_lines or evidence_only_anomalies
            ),
            "by_uom": uom_summary,
        },
        "discrepancies": discrepancies,
        "precision_exceptions": precision_exceptions,
        "foreign_location_lines": foreign_location_lines,
        "evidence_only_anomalies": evidence_only_anomalies,
        "unit_breakdown": [
            {
                "boq_item": key[0],
                "boq_item_stage": key[1] or None,
                "project_location": None if key[2] == "AGGREGATE" else key[2],
                "location_code": unit_by_name.get(key[2], {}).get("location_code") or "",
                "accepted_qty": _audit_qty_text(value),
                "line_count": line_count_by_key.get(key, 0),
                "latest_progress_measurement": latest_by_key.get(key, {}).get("parent"),
                "latest_measurement_line": latest_by_key.get(key, {}).get("name"),
            }
            for key, value in sorted(accepted_by_key.items())
        ],
        "audit_trail": audit_trail,
        "aggregation_limit": _aggregation_limit(),
    }
