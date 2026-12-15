"""FD-21 F3 scoped bilingual Site Progress Matrix service.

The matrix is a read model over accepted Progress Measurement Lines, the F2
effective unit plan and the active Location Measurement Policy.  It filters
before aggregation and pagination, never exposes hidden villas/counts/totals,
keeps Execution Breakdown (EBS) and Villa/unit selectors separate, blocks
cross-UOM summation and labels every filtered total as a visible subtotal.
"""

from __future__ import annotations

import hashlib
import json
import re
import types
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal

import frappe
from frappe import _
from frappe.utils import cint, get_datetime, getdate

from construction.services import location_measurement_policy as policy_service
from construction.services import location_measurement_rules as lm_rules
from construction.services import project_location_access as access
from construction.services.progress_measurement import (
    _enforce_progress_query_authority,
    _get_allowed_execution_nodes_for_user,
    _resolve_line_context,
    compute_line_values,
    get_accepted_target_decimal,
)

MATRIX_UNIT_FIELDS = (
    "name",
    "location_code",
    "actual_villa_no",
    "plot_no",
    "zone",
    "title_en",
    "title_ar",
    "status",
    "effective_from",
    "effective_to",
)
MAX_MATRIX_ROWS = 500
MAX_REPORT_PAGE_SIZE = 200
MAX_REPORT_EXPORT_ROWS = 5000
LOCATION_EXPORT_KINDS = frozenset({"MATRIX", "REPORT", "AUDIT", "CUTOVER"})
LOCATION_QUERY_ROLES = frozenset(
    {
        "Site Engineer",
        "QS Engineer",
        "Project Manager",
        "Construction Owner",
        "Contracts Manager",
        "Accountant",
        "Accounts Manager",
        "Read-Only",
        "System Manager",
    }
)


def _clean_date(value) -> str:
    if value is None or str(value).strip() == "":
        return ""
    try:
        return date.fromisoformat(str(value).strip()[:10]).isoformat()
    except ValueError as exc:
        raise frappe.ValidationError(_("Measurement Date must be a valid date.")) from exc


def _header_for_matrix(project: str, boq_header: str, allowed_roles=None) -> dict:
    header = _enforce_progress_query_authority(
        boq_header, allowed_roles=allowed_roles or LOCATION_QUERY_ROLES
    )
    if project and header.project != project:
        frappe.throw(_("BOQ Header does not belong to the selected Project."), frappe.ValidationError)
    decision = access.resolve_location_access(header.project, header.name, "read")
    if not decision.get("allowed"):
        frappe.throw(_("Not permitted."), frappe.PermissionError)
    return dict(header)


def _allowed_node_ids(project: str):
    return _get_allowed_execution_nodes_for_user(frappe.session.user)


def _project_headers(project: str, user: str) -> list[dict]:
    rows = frappe.get_all(
        "BOQ Header",
        filters={"project": project},
        fields=["name"],
        order_by="name asc",
        limit_page_length=0,
    )
    headers = []
    for row in rows:
        name = row.get("name")
        if not name:
            continue
        decision = access.resolve_location_access(project, name, "read", user)
        if decision.get("allowed"):
            headers.append({"name": name, "label": name})
    return headers


def _execution_nodes(project: str, allowed_nodes=None) -> list[dict]:
    if not frappe.db.table_exists("Execution Breakdown Node"):
        return []
    rows = frappe.db.sql(
        """
        SELECT name, title, ebs_code, parent_node, is_group, disabled
        FROM `tabExecution Breakdown Node`
        WHERE project = %s
        ORDER BY ebs_code ASC, title ASC, name ASC
        """,
        (project,),
        as_dict=True,
    )
    nodes = []
    for row in rows:
        if cint(row.get("disabled")):
            continue
        if allowed_nodes is not None and row.get("name") not in allowed_nodes:
            continue
        nodes.append(dict(row))
    return nodes


def _filter_nodes_by_root(nodes: list[dict], root: str) -> list[dict]:
    by_name = {row["name"]: row for row in nodes}
    root_row = by_name.get(root)
    if not root_row:
        frappe.throw(
            _("Not permitted to access Execution Location '{0}'.").format(root), frappe.PermissionError
        )
    children: dict[str, list[str]] = {}
    for row in nodes:
        parent = row.get("parent_node")
        if parent:
            children.setdefault(parent, []).append(row["name"])
    keep = set()
    queue = [root]
    while queue:
        current = queue.pop(0)
        if current in keep:
            continue
        keep.add(current)
        queue.extend(children.get(current, ()))
    return [row for row in nodes if row["name"] in keep]


def assert_single_uom(item_uom: str | None, requested_uom: str | None) -> str:
    """Block cross-UOM summation explicitly (never add unlike units)."""
    unit = str(item_uom or "").strip()
    requested = str(requested_uom or "").strip()
    if requested and requested != unit:
        frappe.throw(
            _("Matrix rows cannot be summed across different UOMs."),
            frappe.ValidationError,
        )
    return unit


def get_location_matrix_filters(project: str, boq_header: str, boq_item: str | None = None) -> dict:
    header = _header_for_matrix(project, boq_header)
    user = frappe.session.user
    decision = access.resolve_location_access(header["project"], header["name"], "read", user)
    restricted = not decision.get("full_header")
    allowed_nodes = _allowed_node_ids(header["project"])
    nodes = _execution_nodes(header["project"], allowed_nodes)
    location_filters = {"project": header["project"], "boq_header": header["name"]}
    if restricted:
        visible = set(decision.get("visible_names") or set())
        if not visible:
            units = []
        else:
            units = frappe.get_all(
                "Project Location",
                filters=location_filters,
                fields=list(MATRIX_UNIT_FIELDS),
                order_by="location_code asc",
                limit_page_length=0,
            )
            units = [dict(row) for row in units if row.get("name") in visible]
    else:
        units = [
            dict(row)
            for row in frappe.get_all(
                "Project Location",
                filters=location_filters,
                fields=list(MATRIX_UNIT_FIELDS),
                order_by="location_code asc",
                limit_page_length=0,
            )
        ]
    items = [
        {
            "name": row.get("name"),
            "title": row.get("cost_item") or row.get("name"),
            "uom": row.get("unit"),
        }
        for row in frappe.get_all(
            "BOQ Item",
            filters={"boq_header": header["name"]},
            fields=["name", "cost_item", "unit"],
            order_by="name asc",
            limit_page_length=0,
        )
    ]
    stages = []
    item = None
    if boq_item:
        item = frappe.db.get_value(
            "BOQ Item", boq_item, ["name", "boq_header", "unit", "structure"], as_dict=True
        )
        if not item:
            frappe.throw(_("BOQ Item {0} does not exist.").format(boq_item), frappe.DoesNotExistError)
        if item.get("boq_header") != header["name"]:
            frappe.throw(_("BOQ Item does not belong to the selected BOQ Header."), frappe.ValidationError)
        stage_rows = frappe.get_all(
            "BOQ Item Stage",
            filters={"boq_item": boq_item},
            fields=["name", "stage_code", "stage_name", "execution_node", "planned_qty", "stage_plan_status"],
            order_by="stage_code asc, name asc",
            limit_page_length=0,
        )
        for row in stage_rows:
            if (row.get("stage_plan_status") or "Active") == "Omitted / Closed":
                continue
            stages.append(
                {
                    "name": row.get("name"),
                    "stage_code": row.get("stage_code") or "",
                    "stage_name": row.get("stage_name") or "",
                    "execution_node": row.get("execution_node"),
                    "planned_qty": lm_rules.format_2dp(row.get("planned_qty") or 0),
                }
            )
    return {
        "project": header["project"],
        "boq_header": header["name"],
        "boq_item": boq_item,
        "uom": (item.get("unit") if item else None),
        "execution_breakdowns": [
            {
                "name": row.get("name"),
                "title": row.get("title") or row.get("name"),
                "ebs_code": row.get("ebs_code") or "",
                "parent_node": row.get("parent_node"),
            }
            for row in nodes
        ],
        "items": items,
        "units": [{field: row.get(field) for field in MATRIX_UNIT_FIELDS} for row in units],
        "stages": stages,
        "visible_subtotal": restricted,
        "complete": not restricted,
        "reason": "visible_subtotal" if restricted else "complete",
        "entry_modes": sorted(lm_rules.VALID_ENTRY_MODES),
        "headers": _project_headers(header["project"], user),
    }


def _accepted_line_visible_at_cutoff(row: dict, cutoff_date: date, cutoff_end_dt: datetime) -> bool:
    """Match ``get_accepted_progress_as_of`` cutoff classification for one accepted line.

    Genuine system openings follow their cutover ``period_cutoff_date`` (they
    have no QS acceptance timestamp).  Regular/correction rows and human-
    reviewed opening sheets count at the cutoff only when both their dated
    fields and their QS acceptance timestamp are on/before the cutoff end.
    """
    measurement_date = getdate(row.get("measurement_date"))
    period_cutoff = getdate(row.get("period_cutoff_date") or row.get("measurement_date"))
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
    return get_datetime(accepted_on) <= cutoff_end_dt


def _accepted_lines(header: str, item: str, as_of_date: str) -> list[dict]:
    has_loc = frappe.db.has_column("Progress Measurement Line", "project_location")
    has_basis = frappe.db.has_column("Progress Measurement Line", "basis_qty_snapshot")
    has_policy_version = frappe.db.has_column("Progress Measurement Line", "measurement_policy_version")
    has_ret_explicit = frappe.db.has_column("Progress Measurement Line", "retention_is_explicit")
    extra = ""
    if has_loc:
        extra += ", line.project_location"
    if has_basis:
        extra += ", line.basis_qty_snapshot"
    if has_policy_version:
        extra += ", line.measurement_policy_version"
    if has_ret_explicit:
        extra += ", line.retention_is_explicit"
    rows = frappe.db.sql(
        """
        SELECT line.name AS line_name, pm.name AS pm_name, pm.measurement_type,
               pm.measurement_date, pm.period_cutoff_date, pm.qs_accepted_on,
               pm.is_system_opening, pm.imported_on, pm.creation AS pm_creation,
               line.boq_item, line.boq_item_stage, line.period_qty_delta,
               line.entered_value, line.entered_value_raw, line.previous_accepted_qty,
               line.resulting_cumulative_qty, line.is_explicit_zero,
               line.percent_retention, line.retention_note_ref, line.idx,
               line.opening_target_key, line.remarks
               """
        + extra
        + """
        FROM `tabProgress Measurement Line` line
        INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
        WHERE pm.boq_header = %s AND line.boq_item = %s AND pm.status = 'Accepted'
          AND pm.measurement_date <= %s
          AND COALESCE(pm.period_cutoff_date, pm.measurement_date) <= %s
        ORDER BY COALESCE(pm.period_cutoff_date, pm.measurement_date) ASC,
                 pm.measurement_date ASC,
                 COALESCE(pm.qs_accepted_on, pm.imported_on, pm.creation) ASC,
                 pm.name ASC, line.idx ASC, line.name ASC
        """,
        (header, item, as_of_date, as_of_date),
        as_dict=True,
    )
    cutoff_date = date.fromisoformat(as_of_date)
    cutoff_end_dt = datetime.combine(cutoff_date, time(23, 59, 59, 999999))
    return [
        dict(row) for row in rows if _accepted_line_visible_at_cutoff(dict(row), cutoff_date, cutoff_end_dt)
    ]


def _accepted_line_sort_key(row: dict) -> tuple:
    measurement_date = str(row.get("measurement_date") or "")[:10]
    period_cutoff = str(row.get("period_cutoff_date") or measurement_date)[:10]
    accepted_at = str(
        row.get("qs_accepted_on")
        or row.get("imported_on")
        or row.get("pm_creation")
        or row.get("creation")
        or ""
    )
    return (
        period_cutoff,
        measurement_date,
        accepted_at,
        str(row.get("pm_name") or row.get("parent") or ""),
        cint(row.get("idx")),
        str(row.get("line_name") or row.get("name") or ""),
    )


def _latest_by_key(rows: list[dict]) -> dict[tuple, dict]:
    latest = {}
    for row in sorted(rows, key=_accepted_line_sort_key):
        key = (
            (row.get("boq_item_stage") or "").strip(),
            lm_rules.normalize_location(row.get("project_location")),
        )
        latest[key] = row
    return latest


def get_location_matrix(
    project: str,
    boq_header: str,
    boq_item: str,
    *,
    boq_item_stage: str | None = None,
    measurement_date=None,
    execution_breakdown: str | None = None,
    project_location: str | None = None,
    uom: str | None = None,
) -> dict:
    header = _header_for_matrix(project, boq_header)
    user = frappe.session.user
    decision = access.resolve_location_access(header["project"], header["name"], "read", user)
    restricted = not decision.get("full_header")
    visible_names = None if not restricted else set(decision.get("visible_names") or set())
    as_of_date = _clean_date(measurement_date) or frappe.utils.nowdate()
    item = frappe.db.get_value(
        "BOQ Item",
        boq_item,
        ["name", "boq_header", "unit", "structure", "cost_item"],
        as_dict=True,
    )
    if not item:
        frappe.throw(_("BOQ Item {0} does not exist.").format(boq_item), frappe.DoesNotExistError)
    if item.get("boq_header") != header["name"]:
        frappe.throw(_("BOQ Item does not belong to the selected BOQ Header."), frappe.ValidationError)
    unit = assert_single_uom(item.get("unit"), uom)

    requested_location = lm_rules.normalize_location(project_location)
    if requested_location and restricted and requested_location not in (visible_names or set()):
        frappe.throw(_("Not permitted."), frappe.PermissionError)

    all_stages = frappe.get_all(
        "BOQ Item Stage",
        filters={"boq_item": boq_item},
        fields=[
            "name",
            "stage_code",
            "stage_name",
            "execution_node",
            "planned_qty",
            "stage_plan_status",
        ],
        order_by="stage_code asc, name asc",
        limit_page_length=0,
    )
    active_stages = [
        dict(row) for row in all_stages if (row.get("stage_plan_status") or "Active") != "Omitted / Closed"
    ]
    if boq_item_stage:
        stage_key = str(boq_item_stage).strip()
        active_stages = [row for row in active_stages if row.get("name") == stage_key]
        if not active_stages:
            frappe.throw(_("BOQ Item Stage {0} does not exist.").format(stage_key), frappe.DoesNotExistError)
    allowed_nodes = _allowed_node_ids(header["project"])
    nodes = _execution_nodes(header["project"], allowed_nodes)
    selected_node = none_or_clean(execution_breakdown)
    if selected_node:
        kept_nodes = _filter_nodes_by_root(nodes, selected_node)
        keep_node_ids = {row["name"] for row in kept_nodes}
        active_stages = [
            row
            for row in active_stages
            if not row.get("execution_node") or row.get("execution_node") in keep_node_ids
        ]
    else:
        kept_nodes = nodes
        if allowed_nodes is not None:
            active_stages = [
                row
                for row in active_stages
                if not row.get("execution_node") or row.get("execution_node") in allowed_nodes
            ]

    location_filters = {"project": header["project"], "boq_header": header["name"]}
    all_units = frappe.get_all(
        "Project Location",
        filters=location_filters,
        fields=list(MATRIX_UNIT_FIELDS),
        order_by="location_code asc",
        limit_page_length=0,
    )
    if restricted:
        unit_rows = [dict(row) for row in all_units if row.get("name") in (visible_names or set())]
    else:
        unit_rows = [dict(row) for row in all_units]
    if requested_location:
        unit_rows = [row for row in unit_rows if row.get("name") == requested_location]
        if not unit_rows and not restricted:
            frappe.throw(
                _("Project Location {0} does not exist.").format(requested_location),
                frappe.DoesNotExistError,
            )
    filtered_view = restricted or bool(selected_node) or bool(requested_location) or bool(boq_item_stage)
    rows_raw = _accepted_lines(header["name"], boq_item, as_of_date)
    if restricted:
        rows_raw = [
            row
            for row in rows_raw
            if not lm_rules.normalize_location(row.get("project_location"))
            or lm_rules.normalize_location(row.get("project_location")) in (visible_names or set())
        ]
    rows_raw = [row for row in rows_raw if row.get("boq_item_stage") in {s["name"] for s in active_stages}]
    latest = _latest_by_key(rows_raw)
    accepted_by_key: dict[tuple, Decimal] = {}
    for row in rows_raw:
        key = (
            (row.get("boq_item_stage") or "").strip(),
            lm_rules.normalize_location(row.get("project_location")),
        )
        if not key[1]:
            continue
        delta = lm_rules.database_decimal(row.get("period_qty_delta") or 0, "Accepted period quantity")
        accepted_by_key[key] = (accepted_by_key.get(key, lm_rules.ZERO) + delta).quantize(lm_rules.TWO_PLACES)

    from construction.services import location_plans

    stage_payload = []
    policy_by_stage = {}
    for stage in active_stages:
        stage_id = stage.get("name")
        policy_resolution = policy_service.resolve_policy_for_date(
            header["name"], boq_item, stage_id, as_of_date
        )
        active_policy = policy_resolution.get("policy")
        policy_mode = active_policy.get("measurement_mode") if active_policy else None
        policy_version = cint(active_policy.get("policy_version")) if active_policy else 0
        policy_by_stage[stage_id] = active_policy
        stage_payload.append(
            {
                "name": stage_id,
                "stage_code": stage.get("stage_code") or "",
                "stage_name": stage.get("stage_name") or "",
                "execution_node": stage.get("execution_node"),
                "planned_qty": lm_rules.format_2dp(stage.get("planned_qty") or 0),
                "policy_mode": policy_mode,
                "policy_version": policy_version,
                "policy_name": active_policy.get("name") if active_policy else None,
                "policy_effective_date": (
                    str(active_policy.get("effective_date") or "")[:10] if active_policy else ""
                ),
                "policy_state": policy_resolution.get("reason") or "none",
                "entry_modes": lm_rules.allowed_entry_modes(policy_mode, has_stage=True),
                "financial_contribution": 0 if policy_mode == lm_rules.EVIDENCE_ONLY else 1,
            }
        )
    direct_policy = None
    direct_policy_resolution = None
    if not active_stages:
        direct_policy_resolution = policy_service.resolve_policy_for_date(
            header["name"], boq_item, None, as_of_date
        )
        direct_policy = direct_policy_resolution.get("policy")
        policy_by_stage[""] = direct_policy

    audit_by_key: dict[tuple, list[dict]] = {}
    for row in rows_raw:
        loc_key = lm_rules.normalize_location(row.get("project_location"))
        if not loc_key:
            continue
        audit_key = ((row.get("boq_item_stage") or "").strip(), loc_key)
        audit_by_key.setdefault(audit_key, []).append(
            {
                "progress_measurement": row.get("pm_name"),
                "measurement_line": row.get("line_name"),
                "measurement_type": row.get("measurement_type"),
                "measurement_date": str(row.get("measurement_date") or "")[:10],
                "period_cutoff_date": str(row.get("period_cutoff_date") or row.get("measurement_date") or "")[
                    :10
                ],
                "qs_accepted_on": str(row.get("qs_accepted_on") or "") or None,
                "period_qty_delta": str(
                    row.get("period_qty_delta") if row.get("period_qty_delta") is not None else 0
                ),
                "entered_value_raw": row.get("entered_value_raw") or "",
                "measurement_policy_version": cint(row.get("measurement_policy_version")),
                "execution_node": row.get("execution_node") or None,
                "entry_mode": row.get("entry_mode") or None,
            }
        )

    rows_payload = []
    stage_totals = {
        stage["name"]: {
            "accepted_qty": lm_rules.ZERO,
            "effective_plan_qty": lm_rules.ZERO,
        }
        for stage in stage_payload
    }
    for unit_row in unit_rows:
        loc = unit_row.get("name")
        cells = {}
        for stage in stage_payload:
            stage_id = stage["name"]
            policy_mode = stage.get("policy_mode")
            plan = location_plans.resolve_unit_effective_plan(
                header["name"], boq_item, stage_id, loc, as_of_date
            )
            plan_applicable = bool(plan.get("applicable"))
            effective_plan = (
                lm_rules.parse_raw_decimal(
                    plan.get("effective_qty"), "Unit effective plan", allow_negative=False
                )
                if plan_applicable
                else lm_rules.ZERO
            )
            standard_qty = (
                lm_rules.parse_raw_decimal(
                    plan.get("standard_qty") or "0.00",
                    "Unit standard plan",
                    allow_negative=False,
                )
                if plan_applicable
                else lm_rules.ZERO
            )
            exception_qty = (
                lm_rules.parse_raw_decimal(
                    plan.get("exception_qty"), "Unit exception quantity", allow_negative=True
                )
                if plan_applicable
                else lm_rules.ZERO
            )
            key = (stage_id, loc)
            accepted = accepted_by_key.get(key, lm_rules.ZERO)
            latest_line = latest.get(key)
            evidence_only = policy_mode == lm_rules.EVIDENCE_ONLY
            if evidence_only:
                accepted = lm_rules.ZERO
            cells[stage_id] = {
                "boq_item_stage": stage_id,
                "project_location": loc,
                "policy_mode": policy_mode,
                "policy_version": stage.get("policy_version") or 0,
                "policy_name": stage.get("policy_name"),
                "policy_effective_date": stage.get("policy_effective_date") or "",
                "policy_state": stage.get("policy_state") or "none",
                "editable": policy_mode == lm_rules.LOCATION_BASED,
                "aggregate_claim": policy_mode == lm_rules.AGGREGATE,
                "policy_required": policy_mode is None,
                "entry_modes": stage.get("entry_modes") or [],
                "expected_prior_accepted_qty": lm_rules.format_2dp(accepted),
                "expected_policy_version": stage.get("policy_version") or 0,
                "expected_basis_qty": lm_rules.format_2dp(effective_plan),
                "prior_accepted_qty": lm_rules.format_2dp(accepted),
                "latest_prior_accepted_qty": (
                    lm_rules.format_2dp(latest_line.get("previous_accepted_qty") or 0) if latest_line else ""
                ),
                "previous_accepted_qty": (
                    lm_rules.format_2dp(latest_line.get("previous_accepted_qty") or 0) if latest_line else ""
                ),
                "entered_value_raw": ((latest_line.get("entered_value_raw") if latest_line else None) or ""),
                "entered_value": (
                    lm_rules.format_2dp(latest_line.get("entered_value") or 0) if latest_line else ""
                ),
                "latest_delta_qty": (
                    lm_rules.format_2dp(latest_line.get("period_qty_delta") or 0) if latest_line else ""
                ),
                "actual_new_delta": (
                    lm_rules.format_2dp(latest_line.get("period_qty_delta") or 0) if latest_line else ""
                ),
                "resulting_cumulative_qty": (
                    lm_rules.format_2dp(latest_line.get("resulting_cumulative_qty") or 0)
                    if latest_line
                    else ""
                ),
                "effective_plan_qty": lm_rules.format_2dp(effective_plan),
                "standard_qty": lm_rules.format_2dp(standard_qty),
                "exception_qty": lm_rules.format_2dp(exception_qty),
                "exception_badge": bool(exception_qty != lm_rules.ZERO),
                "plan_source": {
                    "standard_name": plan.get("standard_name") or "",
                    "standard_qty": lm_rules.format_2dp(standard_qty),
                    "exception_qty": lm_rules.format_2dp(exception_qty),
                    "applicable": plan_applicable,
                    "reason": plan.get("reason") or "",
                },
                "qs_note": {
                    "percent_retention": (
                        str(latest_line.get("percent_retention"))
                        if latest_line
                        and latest_line.get("percent_retention") not in (None, "")
                        and (
                            "retention_is_explicit" not in latest_line
                            or cint(latest_line.get("retention_is_explicit")) == 1
                            or Decimal(str(latest_line.get("percent_retention"))) != Decimal("0")
                        )
                        else ""
                    ),
                    "retention_note_ref": (
                        latest_line.get("retention_note_ref") or "" if latest_line else ""
                    ),
                },
                "audit_trail": list(audit_by_key.get(key, [])),
                "latest_progress_measurement": (latest_line.get("pm_name") if latest_line else ""),
                "latest_measurement_line": (latest_line.get("line_name") if latest_line else ""),
                "has_entry": bool(latest_line) and not evidence_only,
                "blank": (not latest_line) or evidence_only,
                "is_explicit_zero": bool(latest_line and cint(latest_line.get("is_explicit_zero")))
                if latest_line
                else False,
                "financial_contribution_qty": ("0.00" if evidence_only else lm_rules.format_2dp(accepted)),
                "uom": unit,
            }
            stage_totals[stage_id]["accepted_qty"] += accepted
            stage_totals[stage_id]["effective_plan_qty"] += effective_plan
        row_accepted = sum(
            (
                lm_rules.parse_raw_decimal(cell["prior_accepted_qty"], "Accepted subtotal")
                for cell in cells.values()
            ),
            lm_rules.ZERO,
        )
        row_plan = sum(
            (
                lm_rules.parse_raw_decimal(cell["effective_plan_qty"], "Plan subtotal")
                for cell in cells.values()
            ),
            lm_rules.ZERO,
        )
        rows_payload.append(
            {
                **{field: unit_row.get(field) for field in MATRIX_UNIT_FIELDS},
                "cells": cells,
                "accepted_total_qty": lm_rules.format_2dp(row_accepted),
                "effective_plan_total_qty": lm_rules.format_2dp(row_plan),
                "executed_percent": _percent_text(row_accepted, row_plan),
            }
        )

    subtotal_by_stage = {}
    total_accepted = lm_rules.ZERO
    total_plan = lm_rules.ZERO
    for stage in stage_payload:
        stage_id = stage["name"]
        accepted = stage_totals[stage_id]["accepted_qty"].quantize(lm_rules.TWO_PLACES)
        plan_total = stage_totals[stage_id]["effective_plan_qty"].quantize(lm_rules.TWO_PLACES)
        total_accepted += accepted
        total_plan += plan_total
        subtotal_by_stage[stage_id] = {
            "accepted_qty": lm_rules.format_2dp(accepted),
            "effective_plan_qty": lm_rules.format_2dp(plan_total),
            "executed_percent": _percent_text(accepted, plan_total),
        }
    return {
        "project": header["project"],
        "boq_header": header["name"],
        "boq_item": boq_item,
        "boq_item_title": item.get("cost_item") or boq_item,
        "uom": unit,
        "measurement_date": as_of_date,
        "execution_breakdown": selected_node,
        "project_location_filter": requested_location or None,
        "execution_breakdowns": [
            {
                "name": row.get("name"),
                "title": row.get("title") or row.get("name"),
                "ebs_code": row.get("ebs_code") or "",
                "parent_node": row.get("parent_node"),
            }
            for row in kept_nodes
        ],
        "units": [{field: row.get(field) for field in MATRIX_UNIT_FIELDS} for row in unit_rows],
        "stages": stage_payload,
        "rows": rows_payload,
        "headers": _project_headers(header["project"], user),
        "direct_policy": (
            {
                "policy_mode": direct_policy_resolution.get("measurement_mode")
                if direct_policy_resolution
                else None,
                "policy_version": cint(direct_policy.get("policy_version")) if direct_policy else 0,
                "policy_state": (direct_policy_resolution or {}).get("reason") or "none",
                "entry_modes": lm_rules.allowed_entry_modes(
                    (direct_policy or {}).get("measurement_mode"), has_stage=False
                )
                if direct_policy
                else [],
            }
            if not active_stages
            else None
        ),
        "subtotal": {
            "label": _("Visible subtotal"),
            "visible_subtotal": True,
            "complete": not filtered_view,
            "reason": "visible_subtotal" if filtered_view else "complete",
            "accepted_total_qty": lm_rules.format_2dp(total_accepted),
            "effective_plan_total_qty": lm_rules.format_2dp(total_plan),
            "executed_percent": _percent_text(total_accepted, total_plan),
            "by_stage": subtotal_by_stage,
        },
        "complete": not filtered_view,
        "visible_subtotal": True,
        "reason": "visible_subtotal" if filtered_view else "complete",
        "cross_uom_sum_blocked": True,
    }


def none_or_clean(value):
    text = str(value or "").strip()
    return text or None


def _percent_text(numerator: Decimal, denominator: Decimal) -> str:
    if denominator <= lm_rules.ZERO:
        return "0.00%"
    pct = ((numerator / denominator) * Decimal("100")).quantize(lm_rules.TWO_PLACES, rounding=ROUND_HALF_UP)
    return f"{pct:.2f}%"


def _parse_expected_quantity(value, index: int, label: str):
    if value is None or str(value).strip() == "":
        frappe.throw(
            _("Matrix row {0}: {1} is required. Refresh the matrix before saving.").format(index, label),
            frappe.ValidationError,
        )
    try:
        return lm_rules.parse_raw_decimal(value, label, allow_negative=False)
    except lm_rules.MeasurementRuleError as exc:
        frappe.throw(_("Matrix row {0}: {1}").format(index, exc.message), frappe.ValidationError)


def _parse_expected_version(value, index: int) -> int:
    text = "" if value is None else str(value).strip()
    if not text:
        frappe.throw(
            _(
                "Matrix row {0}: Expected policy version is required. Refresh the matrix before saving."
            ).format(index),
            frappe.ValidationError,
        )
    try:
        return int(Decimal(text))
    except Exception:
        frappe.throw(
            _("Matrix row {0}: Expected policy version must be an integer.").format(index),
            frappe.ValidationError,
        )


def save_location_matrix_draft(
    project: str,
    boq_header: str,
    boq_item: str,
    rows,
    *,
    measurement_date=None,
    period_cutoff_date=None,
    measurement_type: str = "Regular Period",
    notes: str | None = None,
    supporting_evidence: str | None = None,
    boq_item_stage: str | None = None,
    execution_breakdown: str | None = None,
    project_location: str | None = None,
    uom: str | None = None,
) -> dict:
    """Create one Draft Progress Measurement from explicit matrix rows.

    Blank cells are omitted (blank means unchanged).  A raw ``"0.00"`` cell is
    persisted as an explicit zero so the inspector can distinguish it from a
    blank.  Every edited row must carry the prior accepted balance, effective
    policy version and (for percentage modes) planned basis it was loaded
    against; a changed baseline is rejected with a refresh prompt instead of
    silently rebasing the operator's entry.
    """
    if isinstance(rows, str):
        rows = frappe.parse_json(rows)
    if not isinstance(rows, list) or not rows:
        frappe.throw(_("At least one matrix row is required."), frappe.ValidationError)
    if len(rows) > MAX_MATRIX_ROWS:
        frappe.throw(_("Too many matrix rows in one entry."), frappe.ValidationError)
    allowed_keys = {
        "boq_item_stage",
        "project_location",
        "entry_mode",
        "entered_value_raw",
        "percent_retention",
        "retention_note_ref",
        "remarks",
        "expected_prior_accepted_qty",
        "expected_policy_version",
        "expected_basis_qty",
    }
    lines = []
    expectations = []
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            frappe.throw(_("Matrix row {0} must be an object.").format(index), frappe.ValidationError)
        unknown = set(row.keys()) - allowed_keys
        if unknown:
            frappe.throw(
                _("Matrix row {0} contains unsupported fields.").format(index),
                frappe.ValidationError,
            )
        raw = row.get("entered_value_raw")
        if raw is None or str(raw).strip() == "":
            # Blank cell means unchanged; do not create a posting row.
            continue
        if not isinstance(raw, str) or len(raw) > 40:
            frappe.throw(
                _("Matrix row {0}: Entered Value Raw must be a short decimal string.").format(index),
                frappe.ValidationError,
            )
        entry_mode = str(row.get("entry_mode") or "").strip()
        if not entry_mode:
            frappe.throw(
                _("Matrix row {0}: Entry Mode is required.").format(index),
                frappe.ValidationError,
            )
        line = {
            "boq_item": boq_item,
            "boq_item_stage": (str(row.get("boq_item_stage") or "").strip() or None),
            "project_location": (str(row.get("project_location") or "").strip() or None),
            "entry_mode": entry_mode,
            "entered_value_raw": raw.strip(),
            "entered_value": 0,
            "remarks": str(row.get("remarks") or "").strip() or None,
        }
        if row.get("percent_retention") not in (None, ""):
            line["percent_retention"] = row.get("percent_retention")
            line["retention_is_explicit"] = 1
        else:
            line["retention_is_explicit"] = 0
        if row.get("retention_note_ref"):
            line["retention_note_ref"] = str(row.get("retention_note_ref"))
        lines.append(line)
        expectations.append(
            {
                "index": index,
                "expected_prior_accepted_qty": row.get("expected_prior_accepted_qty"),
                "expected_policy_version": row.get("expected_policy_version"),
                "expected_basis_qty": row.get("expected_basis_qty"),
            }
        )
    if not lines:
        frappe.throw(_("At least one non-blank matrix entry is required."), frappe.ValidationError)

    from construction.services.progress_measurement import enforce_site_measurement_authority

    header = enforce_site_measurement_authority(boq_header, project=project)
    if header.get("project") != project:
        frappe.throw(_("BOQ Header does not belong to the selected Project."), frappe.ValidationError)
    decision = access.resolve_location_access(project, boq_header, "read")
    if not decision.get("allowed"):
        frappe.throw(_("Not permitted."), frappe.PermissionError)
    item = frappe.db.get_value(
        "BOQ Item", boq_item, ["name", "boq_header", "unit", "structure"], as_dict=True
    )
    if not item:
        frappe.throw(_("BOQ Item {0} does not exist.").format(boq_item), frappe.DoesNotExistError)
    if item.get("boq_header") != boq_header:
        frappe.throw(_("BOQ Item does not belong to the selected BOQ Header."), frappe.ValidationError)
    item_uom = assert_single_uom(item.get("unit"), uom)

    filter_stage = str(boq_item_stage or "").strip() or None
    filter_location = str(project_location or "").strip() or None
    if filter_location:
        if not decision.get("full_header") and filter_location not in (
            decision.get("visible_names") or set()
        ):
            frappe.throw(_("Not permitted."), frappe.PermissionError)
    if filter_stage:
        stage_row = frappe.db.get_value(
            "BOQ Item Stage",
            filter_stage,
            ["name", "boq_item", "stage_plan_status"],
            as_dict=True,
        )
        if not stage_row or stage_row.get("boq_item") != boq_item:
            frappe.throw(
                _("BOQ Item Stage {0} does not exist.").format(filter_stage),
                frappe.DoesNotExistError,
            )
        if (stage_row.get("stage_plan_status") or "Active") == "Omitted / Closed":
            frappe.throw(
                _("BOQ Item Stage {0} is Omitted / Closed.").format(filter_stage),
                frappe.ValidationError,
            )
    selected_node = none_or_clean(execution_breakdown)
    keep_node_ids = None
    if selected_node:
        allowed_nodes = _allowed_node_ids(project)
        nodes = _execution_nodes(project, allowed_nodes)
        keep_node_ids = {row["name"] for row in _filter_nodes_by_root(nodes, selected_node)}

    as_of = _clean_date(measurement_date) or frappe.utils.nowdate()
    cutoff = _clean_date(period_cutoff_date) or as_of
    measurement_type_clean = str(measurement_type or "Regular Period").strip() or "Regular Period"
    doc_view = types.SimpleNamespace(
        project=project,
        boq_header=boq_header,
        measurement_type=measurement_type_clean,
        measurement_date=as_of,
        period_cutoff_date=cutoff,
    )
    user = frappe.session.user
    allowed_nodes = _get_allowed_execution_nodes_for_user(user)
    for index, (line, expected) in enumerate(zip(lines, expectations, strict=True), start=1):
        if filter_stage and line["boq_item_stage"] != filter_stage:
            frappe.throw(
                _("Matrix row {0} does not match the selected BOQ Item Stage filter.").format(index),
                frappe.ValidationError,
            )
        if filter_location and line["project_location"] != filter_location:
            frappe.throw(
                _("Matrix row {0} does not match the selected Villa / unit filter.").format(index),
                frappe.ValidationError,
            )
        line_view = types.SimpleNamespace(**line)
        ctx = _resolve_line_context(
            doc_view,
            line_view,
            index,
            user=user,
            allowed_nodes=allowed_nodes,
            locking=False,
        )
        if keep_node_ids is not None and ctx.get("stage_id"):
            stage_exec = frappe.db.get_value("BOQ Item Stage", ctx["stage_id"], "execution_node")
            if stage_exec and stage_exec not in keep_node_ids:
                frappe.throw(
                    _("Matrix row {0} does not match the selected Execution breakdown filter.").format(index),
                    frappe.ValidationError,
                )
        live_prev = get_accepted_target_decimal(
            boq_item,
            ctx["stage_id"],
            project_location=ctx["project_location"] or None,
        ).quantize(lm_rules.TWO_PLACES)
        expected_prev = _parse_expected_quantity(
            expected["expected_prior_accepted_qty"], index, "Expected prior accepted quantity"
        )
        if expected_prev != live_prev:
            frappe.throw(
                _(
                    "Matrix row {0}: stale prior accepted quantity (expected {1}, current {2}). Refresh the matrix before saving."
                ).format(
                    index,
                    lm_rules.format_2dp(expected_prev),
                    lm_rules.format_2dp(live_prev),
                ),
                frappe.ValidationError,
            )
        live_version = cint(ctx["policy"].get("policy_version")) if ctx.get("policy") else 0
        expected_version = _parse_expected_version(expected["expected_policy_version"], index)
        if expected_version != live_version:
            frappe.throw(
                _(
                    "Matrix row {0}: stale policy version (expected {1}, current {2}). Refresh the matrix before saving."
                ).format(index, expected_version, live_version),
                frappe.ValidationError,
            )
        if line["entry_mode"] in lm_rules.PERCENT_MODES:
            expected_basis = _parse_expected_quantity(
                expected["expected_basis_qty"], index, "Expected basis quantity"
            )
            live_basis = lm_rules.database_decimal(ctx.get("basis"), "Percentage basis quantity")
            if expected_basis != live_basis:
                frappe.throw(
                    _(
                        "Matrix row {0}: stale percentage basis (expected {1}, current {2}). Refresh the matrix before saving."
                    ).format(
                        index,
                        lm_rules.format_2dp(expected_basis),
                        lm_rules.format_2dp(live_basis),
                    ),
                    frappe.ValidationError,
                )
        computed = compute_line_values(
            line["entry_mode"],
            line["entered_value"],
            live_prev,
            ctx["stage_planned"],
            bool(ctx.get("stage_id")),
            index,
            entered_value_raw=line["entered_value_raw"],
            basis_qty=ctx.get("basis"),
            policy_mode=ctx.get("policy_mode"),
            project_location=ctx.get("project_location"),
            measurement_type=measurement_type_clean,
        )
        line["entered_value"] = float(computed["raw_decimal"])
        line["previous_accepted_qty"] = float(computed["previous_accepted_qty"])
        line["period_qty_delta"] = float(computed["delta"])
        line["resulting_cumulative_qty"] = float(computed["resulting_cumulative_qty"])
        line["is_explicit_zero"] = 1 if computed["is_explicit_zero"] else 0
        line["measurement_policy_version"] = live_version
        line["stage_planned_qty_snapshot"] = float(ctx.get("stage_planned") or 0)
        line["basis_qty_snapshot"] = float(ctx.get("basis") or lm_rules.ZERO)
        line["execution_node"] = ctx.get("exec_node")
        line["boq_structure"] = ctx["item"].get("structure")
        line["uom"] = ctx["item"].get("unit")
        if ctx.get("project_location") and ctx.get("unit_code"):
            line["location_ref"] = ctx["unit_code"]

    doc = frappe.get_doc(
        {
            "doctype": "Progress Measurement",
            "project": project,
            "boq_header": boq_header,
            "measurement_type": measurement_type_clean,
            "measurement_date": as_of,
            "period_cutoff_date": cutoff,
            "notes": notes,
            "supporting_evidence": supporting_evidence,
            "lines": lines,
        }
    )
    doc.insert()
    return {
        "progress_measurement": doc.name,
        "status": doc.status,
        "line_count": len(lines),
        "boq_header": boq_header,
        "boq_item": boq_item,
        "uom": item_uom,
        "measurement_date": as_of,
    }


# ---------------------------------------------------------------------------
# FD-21 F5 scoped bilingual Desk reporting, export scope and drilldown
# ---------------------------------------------------------------------------

_SAFE_TOKEN_RE = re.compile(r"[^A-Za-z0-9.-]+")
_EXPORT_NAME_RE = re.compile(
    r"^FD21_LOCATION_(MATRIX|REPORT|AUDIT|CUTOVER)_([A-Za-z0-9.-]+)_([A-Za-z0-9.-]+)_([0-9a-f]{16})_"
    r"(\d{8})_(\d{6})\.(xlsx|json)$"
)


def safe_export_token(value, max_length: int = 32) -> str:
    token = _SAFE_TOKEN_RE.sub("-", str(value or "").strip()).strip(".-")
    while ".." in token:
        token = token.replace("..", "-")
    token = token[:max_length].strip(".-")
    return token or "NA"


def _report_scope_snapshot(project: str, boq_header: str | None, user: str) -> dict:
    if boq_header:
        header_names = [boq_header]
    else:
        header_names = [
            row.get("name")
            for row in frappe.get_all(
                "BOQ Header",
                filters={"project": project},
                fields=["name"],
                order_by="name asc",
                limit_page_length=0,
            )
            if row.get("name")
        ]
    headers = []
    for name in sorted({n for n in header_names if n}):
        decision = access.resolve_location_access(project, name, "read", user)
        if not decision.get("allowed"):
            continue
        visible = None if decision.get("full_header") else sorted(decision.get("visible_names") or [])
        headers.append(
            {
                "name": name,
                "full_header": bool(decision.get("full_header")),
                "visible_names": visible,
            }
        )
    allowed_nodes = _get_allowed_execution_nodes_for_user(user)
    scope_dims = None
    from construction.api.scope_context_api import get_user_scope_context

    scope = get_user_scope_context(user)
    if scope is not None:
        company = getattr(scope, "company", None)
        scope_project = getattr(scope, "project", None)
        if company or scope_project:
            scope_dims = {"company": company, "project": scope_project}
    roles = sorted(set(frappe.get_roles(user) or ()))
    return {
        "project": project,
        "headers": headers,
        "allowed_nodes": None if allowed_nodes is None else sorted(allowed_nodes),
        "scope_dims": scope_dims,
        "roles": roles,
    }


def export_scope_fingerprint(project: str, boq_header: str | None = None, user: str | None = None) -> str:
    """Return a stable access-scope fingerprint used by export download guards.

    The fingerprint binds the caller, project, accessible headers, full/partial
    villa scope, EBS node visibility, selected Scope Context dimensions and
    roles.  It intentionally excludes report filters: revoking a villa/EBS/scope
    grant changes the fingerprint and invalidates previously generated exports.
    """
    user = user or frappe.session.user
    snapshot = _report_scope_snapshot(project, boq_header, user)
    encoded = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


def build_location_export_file_name(
    kind: str,
    project: str,
    boq_header: str | None,
    scope_fp: str,
    *,
    extension: str = ".xlsx",
    timestamp: str | None = None,
) -> str:
    kind = str(kind or "").upper()
    if kind not in LOCATION_EXPORT_KINDS:
        frappe.throw(_("Unsupported location export kind."), frappe.ValidationError)
    extension = str(extension or ".xlsx").lower()
    if extension not in (".xlsx", ".json"):
        frappe.throw(_("Unsupported location export format."), frappe.ValidationError)
    if not re.fullmatch(r"[0-9a-f]{16}", str(scope_fp or "")):
        frappe.throw(_("Invalid location export scope."), frappe.ValidationError)
    if timestamp is None:
        timestamp = frappe.utils.now_datetime().strftime("%Y%m%d_%H%M%S")
    stamp = re.sub(r"[^0-9]", "", str(timestamp))
    if len(stamp) < 14:
        frappe.throw(_("Invalid location export timestamp."), frappe.ValidationError)
    project_token = safe_export_token(project, 24)
    header_token = safe_export_token(boq_header or "PROJECT", 24)
    return (
        f"FD21_LOCATION_{kind}_{project_token}_{header_token}_{scope_fp}_"
        f"{stamp[:8]}_{stamp[8:14]}{extension}"
    )


def parse_location_export_file_name(file_name: str) -> dict | None:
    name = str(file_name or "").replace("\\", "/").split("/")[-1]
    match = _EXPORT_NAME_RE.match(name)
    if not match:
        return None
    return {
        "kind": match.group(1),
        "project_token": match.group(2),
        "header_token": match.group(3),
        "scope_fp": match.group(4),
        "timestamp": match.group(5) + match.group(6),
        "extension": "." + match.group(7),
    }


def _report_int(value, label, *, default=None):
    source = default if value in (None, "") else value
    try:
        parsed = int(str(source).strip())
    except Exception:
        frappe.throw(_("{0} must be a whole number.").format(label), frappe.ValidationError)
    return parsed


def _report_decimal(value, label):
    try:
        return Decimal(str(value if value not in (None, "") else 0))
    except Exception:
        frappe.throw(_("{0} must be a valid decimal.").format(label), frappe.ValidationError)


def _report_totals_payload(bucket: dict) -> dict:
    accepted = bucket.get("accepted", lm_rules.ZERO)
    plan = bucket.get("plan", lm_rules.ZERO)
    return {
        "uom": bucket.get("uom") or "",
        "accepted_total_qty": lm_rules.format_2dp(accepted),
        "effective_plan_total_qty": lm_rules.format_2dp(plan),
        "executed_percent": _percent_text(accepted, plan),
        "item_count": bucket.get("item_count", 0),
        "unit_count": bucket.get("unit_count", 0),
    }


def _report_aggregate_items(
    project: str,
    header_name: str,
    item_rows: dict,
    as_of_date: str,
    keep_nodes: set[str] | None,
) -> list[dict]:
    cutoff_date = date.fromisoformat(as_of_date)
    cutoff_end_dt = datetime.combine(cutoff_date, time(23, 59, 59, 999999))
    pm_rows = frappe.get_all(
        "Progress Measurement",
        filters={"boq_header": header_name, "status": "Accepted"},
        fields=[
            "name",
            "measurement_type",
            "measurement_date",
            "period_cutoff_date",
            "qs_accepted_on",
            "is_system_opening",
            "imported_on",
            "creation",
        ],
        limit_page_length=0,
    )
    pm_by_name = {row.get("name"): dict(row) for row in pm_rows}
    if not pm_by_name:
        return []
    line_rows = frappe.get_all(
        "Progress Measurement Line",
        filters={"parent": ["in", list(pm_by_name)]},
        fields=[
            "name",
            "parent",
            "idx",
            "boq_item",
            "boq_item_stage",
            "project_location",
            "execution_node",
            "period_qty_delta",
            "measurement_policy_version",
        ],
        order_by="name asc",
        limit_page_length=0,
    )
    groups: dict[tuple, dict] = {}
    policy_cache: dict[tuple, str | None] = {}
    for raw in line_rows:
        line = dict(raw)
        pm = pm_by_name.get(line.get("parent"))
        if not pm:
            continue
        line.update(
            {
                "measurement_type": pm.get("measurement_type"),
                "measurement_date": pm.get("measurement_date"),
                "period_cutoff_date": pm.get("period_cutoff_date"),
                "qs_accepted_on": pm.get("qs_accepted_on"),
                "is_system_opening": pm.get("is_system_opening", 0),
            }
        )
        if not _accepted_line_visible_at_cutoff(line, cutoff_date, cutoff_end_dt):
            continue
        if lm_rules.normalize_location(line.get("project_location")):
            continue
        item = item_rows.get(line.get("boq_item"))
        if not item:
            continue
        stage = str(line.get("boq_item_stage") or "").strip()
        if keep_nodes is not None:
            node = line.get("execution_node")
            if node and node not in keep_nodes:
                continue
        line_date = str(line.get("measurement_date") or "")[:10]
        cache_key = (line.get("boq_item"), stage, line_date)
        if cache_key not in policy_cache:
            try:
                resolution = policy_service.resolve_policy_for_date(
                    header_name, line.get("boq_item"), stage or None, line_date
                )
                policy_cache[cache_key] = (resolution.get("policy") or {}).get("measurement_mode")
            except Exception:
                policy_cache[cache_key] = None
        mode = policy_cache[cache_key]
        contribution = _report_decimal(line.get("period_qty_delta"), "Accepted quantity")
        if mode == lm_rules.EVIDENCE_ONLY:
            contribution = lm_rules.ZERO
        key = (line.get("boq_item"), stage)
        group = groups.setdefault(
            key,
            {
                "project": project,
                "boq_header": header_name,
                "boq_item": line.get("boq_item"),
                "boq_item_title": item.get("cost_item") or line.get("boq_item"),
                "boq_item_stage": stage or None,
                "uom": item.get("unit") or "",
                "policy_mode": mode,
                "accepted": lm_rules.ZERO,
                "line_count": 0,
                "audit_trail": [],
            },
        )
        group["accepted"] += contribution
        group["line_count"] += 1
        group["audit_trail"].append(
            {
                "progress_measurement": line.get("parent"),
                "measurement_line": line.get("name"),
                "measurement_type": line.get("measurement_type"),
                "measurement_date": line_date,
                "qs_accepted_on": str(line.get("qs_accepted_on") or "") or None,
                "period_qty_delta": lm_rules.format_2dp(contribution),
            }
        )
    output = []
    for key in sorted(groups):
        group = groups[key]
        output.append(
            {
                "project": group["project"],
                "boq_header": group["boq_header"],
                "boq_item": group["boq_item"],
                "boq_item_title": group["boq_item_title"],
                "boq_item_stage": group["boq_item_stage"],
                "uom": group["uom"],
                "policy_mode": group["policy_mode"],
                "accepted_total_qty": lm_rules.format_2dp(group["accepted"]),
                "line_count": group["line_count"],
                "audit_trail": group["audit_trail"],
                "villa_attributed": False,
            }
        )
    return output


def get_location_progress_report(
    project: str,
    boq_header: str | None = None,
    boq_item: str | None = None,
    *,
    boq_item_stage: str | None = None,
    execution_breakdown: str | None = None,
    project_location: str | None = None,
    measurement_date=None,
    uom: str | None = None,
    search: str | None = None,
    page=1,
    page_size=50,
    allow_export: bool = False,
) -> dict:
    """Return a scoped bilingual project/unit location progress report.

    Rows are physical units (one per visible unit), not a cross-UOM sum.
    Filters are applied before pagination and counts; hidden units never
    appear in rows, counts, filters or totals.  Every filtered/restricted view
    carries the explicit ``Visible subtotal`` label and separates unlike UOMs.
    """
    user = frappe.session.user
    if not user or user == "Guest":
        frappe.throw(_("Authentication is required."), frappe.PermissionError)
    project = str(project or "").strip()
    if not project:
        frappe.throw(_("Project is required."), frappe.ValidationError)
    project_row = frappe.db.get_value("Project", project, ["name", "project_name", "company"], as_dict=True)
    if not project_row:
        frappe.throw(_("Project {0} does not exist.").format(project), frappe.DoesNotExistError)
    if not frappe.has_permission("Project", "read", doc=project, user=user):
        frappe.throw(_("Not permitted."), frappe.PermissionError)
    from construction.overrides import boq_permissions

    if not boq_permissions.scope_allows_project(project, user):
        frappe.throw(_("Not permitted."), frappe.PermissionError)

    page = _report_int(page, _("Page"), default=1)
    if page < 1:
        frappe.throw(_("Page must be at least 1."), frappe.ValidationError)
    requested_size = MAX_REPORT_EXPORT_ROWS if allow_export and page_size in (None, "") else page_size
    page_size = _report_int(requested_size, _("Page Size"), default=50)
    if page_size < 1:
        frappe.throw(_("Page Size must be at least 1."), frappe.ValidationError)
    max_size = MAX_REPORT_EXPORT_ROWS if allow_export else MAX_REPORT_PAGE_SIZE
    page_size = min(page_size, max_size)
    as_of_date = _clean_date(measurement_date) or frappe.utils.nowdate()
    selected_node = none_or_clean(execution_breakdown)
    requested_location = lm_rules.normalize_location(project_location)
    requested_uom = str(uom or "").strip()
    search_text = str(search or "").strip().lower()

    accessible_headers = _project_headers(project, user)
    accessible_names = {row["name"] for row in accessible_headers}
    if boq_header:
        header_key = str(boq_header).strip()
        header_stored = frappe.db.get_value("BOQ Header", header_key, ["name", "project"], as_dict=True)
        if not header_stored:
            frappe.throw(_("BOQ Header {0} does not exist.").format(header_key), frappe.DoesNotExistError)
        if header_stored.get("project") != project or header_key not in accessible_names:
            frappe.throw(_("Not permitted."), frappe.PermissionError)
        headers = [row for row in accessible_headers if row["name"] == header_key]
    else:
        headers = list(accessible_headers)
        if not headers and user != "Administrator":
            project_headers = frappe.get_all(
                "BOQ Header",
                filters={"project": project},
                fields=["name"],
                limit_page_length=1,
            )
            if project_headers:
                frappe.throw(_("Not permitted."), frappe.PermissionError)

    selected_item_row = None
    if boq_item:
        item_key = str(boq_item).strip()
        selected_item_row = frappe.db.get_value(
            "BOQ Item", item_key, ["name", "boq_header", "unit", "planned_execution_node"], as_dict=True
        )
        if not selected_item_row:
            frappe.throw(_("BOQ Item {0} does not exist.").format(item_key), frappe.DoesNotExistError)
        if boq_header and selected_item_row.get("boq_header") != str(boq_header).strip():
            frappe.throw(_("BOQ Item does not belong to the selected BOQ Header."), frappe.ValidationError)
        if selected_item_row.get("boq_header") not in {h["name"] for h in headers}:
            frappe.throw(_("Not permitted."), frappe.PermissionError)
        boq_item = item_key
    else:
        boq_item = None

    selected_stage_row = None
    if boq_item_stage:
        stage_key = str(boq_item_stage).strip()
        selected_stage_row = frappe.db.get_value(
            "BOQ Item Stage",
            stage_key,
            ["name", "boq_item", "boq_header", "stage_plan_status"],
            as_dict=True,
        )
        if not selected_stage_row:
            frappe.throw(_("BOQ Item Stage {0} does not exist.").format(stage_key), frappe.DoesNotExistError)
        if boq_item and selected_stage_row.get("boq_item") != boq_item:
            frappe.throw(
                _("BOQ Item Stage does not belong to the selected BOQ Item."),
                frappe.ValidationError,
            )
        if selected_stage_row.get("boq_header") not in {h["name"] for h in headers}:
            frappe.throw(_("Not permitted."), frappe.PermissionError)
        if selected_stage_row.get("boq_item") not in {
            row.get("name")
            for row in frappe.get_all(
                "BOQ Item",
                filters={"boq_header": selected_stage_row.get("boq_header")},
                fields=["name"],
                limit_page_length=0,
            )
        }:
            frappe.throw(_("Not permitted."), frappe.PermissionError)
        boq_item_stage = stage_key
    else:
        boq_item_stage = None

    allowed_nodes = _allowed_node_ids(project)
    nodes = _execution_nodes(project, allowed_nodes)
    keep_nodes = None
    if selected_node:
        kept_nodes = _filter_nodes_by_root(nodes, selected_node)
        keep_nodes = {row["name"] for row in kept_nodes}
    elif allowed_nodes is not None:
        keep_nodes = {row["name"] for row in nodes}

    if requested_location:
        if not frappe.db.get_value(
            "Project Location",
            requested_location,
            "name",
        ):
            frappe.throw(
                _("Project Location {0} does not exist.").format(requested_location),
                frappe.DoesNotExistError,
            )
        location_row = frappe.db.get_value(
            "Project Location",
            requested_location,
            ["name", "project", "boq_header", "location_code"],
            as_dict=True,
        )
        if not location_row or location_row.get("project") != project:
            frappe.throw(
                _("Project Location {0} does not exist.").format(requested_location),
                frappe.DoesNotExistError,
            )
        if boq_header and location_row.get("boq_header") != str(boq_header).strip():
            frappe.throw(
                _("Project Location does not belong to the selected BOQ Header."),
                frappe.ValidationError,
            )
        header_decision = access.resolve_location_access(
            project, location_row.get("boq_header"), "read", user
        )
        if not header_decision.get("allowed"):
            frappe.throw(_("Not permitted."), frappe.PermissionError)
        if not header_decision.get("full_header") and requested_location not in (
            header_decision.get("visible_names") or set()
        ):
            frappe.throw(_("Not permitted."), frappe.PermissionError)

    units_map: dict[tuple, dict] = {}
    aggregate_items: list[dict] = []
    restricted_view = False
    accessible_unit_count = 0
    filtered_items: set[str] = set()
    headers_payload = []

    for header in headers:
        header_name = header["name"]
        matrix_header = _header_for_matrix(project, header_name)
        decision = access.resolve_location_access(project, header_name, "read", user)
        if not decision.get("allowed"):
            continue
        header_restricted = not decision.get("full_header")
        restricted_view = restricted_view or header_restricted
        headers_payload.append({"name": header_name, "full_header": not header_restricted})
        item_rows = [
            dict(row)
            for row in frappe.get_all(
                "BOQ Item",
                filters={"boq_header": header_name},
                fields=["name", "boq_header", "cost_item", "unit", "structure", "planned_execution_node"],
                order_by="name asc",
                limit_page_length=0,
            )
            if frappe.has_permission("BOQ Item", "read", doc=row.get("name"), user=user)
        ]
        if boq_item:
            item_rows = [row for row in item_rows if row.get("name") == boq_item]
        if selected_stage_row:
            item_rows = [row for row in item_rows if row.get("name") == selected_stage_row.get("boq_item")]
        item_rows = [
            row
            for row in item_rows
            if not (
                row.get("planned_execution_node")
                and keep_nodes is not None
                and row.get("planned_execution_node") not in keep_nodes
            )
        ]
        if requested_uom:
            item_rows = [row for row in item_rows if str(row.get("unit") or "") == requested_uom]
        item_lookup = {row["name"]: row for row in item_rows}
        filtered_items.update(item_lookup)
        if not header_restricted:
            aggregate_items.extend(
                _report_aggregate_items(
                    project,
                    header_name,
                    item_lookup,
                    as_of_date,
                    keep_nodes,
                )
            )
        for item in item_rows:
            item_name = item["name"]
            matrix_payload = get_location_matrix(
                project,
                header_name,
                item_name,
                boq_item_stage=boq_item_stage,
                measurement_date=as_of_date,
                execution_breakdown=selected_node,
                uom=requested_uom or None,
            )
            item_uom = str(item.get("unit") or "")
            stage_by_name = {stage["name"]: stage for stage in matrix_payload.get("stages") or []}
            for row in matrix_payload.get("rows") or []:
                unit_key = (header_name, row.get("name"))
                unit = units_map.setdefault(
                    unit_key,
                    {
                        "project": project,
                        "boq_header": header_name,
                        "name": row.get("name"),
                        "location_code": row.get("location_code") or "",
                        "actual_villa_no": row.get("actual_villa_no") or "",
                        "plot_no": row.get("plot_no") or "",
                        "zone": row.get("zone") or "",
                        "title_en": row.get("title_en") or "",
                        "title_ar": row.get("title_ar") or "",
                        "status": row.get("status") or "",
                        "items": [],
                        "_by_uom": {},
                    },
                )
                accepted_dec = _report_decimal(row.get("accepted_total_qty"), "Accepted total")
                plan_dec = _report_decimal(row.get("effective_plan_total_qty"), "Plan total")
                stage_details = []
                for stage_id, cell in (row.get("cells") or {}).items():
                    stage_meta = stage_by_name.get(stage_id) or {}
                    stage_details.append(
                        {
                            "boq_item_stage": stage_id,
                            "stage_code": stage_meta.get("stage_code") or "",
                            "stage_name": stage_meta.get("stage_name") or "",
                            "execution_node": stage_meta.get("execution_node"),
                            "policy_mode": cell.get("policy_mode"),
                            "policy_version": cell.get("policy_version") or 0,
                            "accepted_qty": cell.get("prior_accepted_qty") or "0.00",
                            "effective_plan_qty": cell.get("effective_plan_qty") or "0.00",
                            "standard_qty": cell.get("standard_qty") or "0.00",
                            "exception_qty": cell.get("exception_qty") or "0.00",
                            "exception_badge": bool(cell.get("exception_badge")),
                            "entered_value_raw": cell.get("entered_value_raw") or "",
                            "actual_new_delta": cell.get("actual_new_delta") or "",
                            "is_explicit_zero": bool(cell.get("is_explicit_zero")),
                            "blank": bool(cell.get("blank")),
                            "qs_note": cell.get("qs_note") or {},
                            "audit_trail": cell.get("audit_trail") or [],
                        }
                    )
                unit["items"].append(
                    {
                        "boq_header": header_name,
                        "boq_item": item_name,
                        "boq_item_title": item.get("cost_item") or item_name,
                        "uom": item_uom,
                        "accepted_total_qty": lm_rules.format_2dp(accepted_dec),
                        "effective_plan_total_qty": lm_rules.format_2dp(plan_dec),
                        "executed_percent": _percent_text(accepted_dec, plan_dec),
                        "stages": stage_details,
                    }
                )
                bucket = unit["_by_uom"].setdefault(
                    item_uom,
                    {
                        "uom": item_uom,
                        "accepted": lm_rules.ZERO,
                        "plan": lm_rules.ZERO,
                        "item_count": 0,
                    },
                )
                bucket["accepted"] += accepted_dec
                bucket["plan"] += plan_dec
                bucket["item_count"] += 1
        # Count accessible units independently of any item row (empty items still
        # expose no hidden totals).
        if header_restricted:
            accessible_unit_count += len(decision.get("visible_names") or set())
        else:
            accessible_unit_count += int(
                frappe.db.count("Project Location", filters={"project": project, "boq_header": header_name})
                or 0
            )

    all_rows = []
    for unit_key in sorted(units_map):
        unit = units_map[unit_key]
        if requested_location and unit.get("name") != requested_location:
            continue
        if search_text:
            haystack = " ".join(
                str(unit.get(field) or "")
                for field in (
                    "location_code",
                    "title_en",
                    "title_ar",
                    "actual_villa_no",
                    "plot_no",
                    "zone",
                    "boq_header",
                )
            ).lower()
            if search_text not in haystack:
                continue
        by_uom = {key: _report_totals_payload(bucket) for key, bucket in sorted(unit["_by_uom"].items())}
        single = len(by_uom) == 1
        only = next(iter(by_uom.values())) if single else None
        all_rows.append(
            {
                "project": unit["project"],
                "boq_header": unit["boq_header"],
                "name": unit["name"],
                "location_code": unit["location_code"],
                "actual_villa_no": unit["actual_villa_no"],
                "plot_no": unit["plot_no"],
                "zone": unit["zone"],
                "title_en": unit["title_en"],
                "title_ar": unit["title_ar"],
                "status": unit["status"],
                "uom": only["uom"] if only else None,
                "accepted_total_qty": only["accepted_total_qty"] if only else None,
                "effective_plan_total_qty": only["effective_plan_total_qty"] if only else None,
                "executed_percent": only["executed_percent"] if only else None,
                "totals_by_uom": by_uom,
                "items": unit["items"],
                "villa_cash_attribution": False,
            }
        )

    # Remove duplicate units discovered under multiple items.
    deduped = []
    seen_unit_keys = set()
    for row in all_rows:
        key = (row["boq_header"], row["name"])
        if key in seen_unit_keys:
            continue
        seen_unit_keys.add(key)
        deduped.append(row)
    all_rows = deduped

    totals_by_uom_buckets: dict[str, dict] = {}
    for row in all_rows:
        for uom_key, totals in (row.get("totals_by_uom") or {}).items():
            bucket = totals_by_uom_buckets.setdefault(
                uom_key,
                {
                    "uom": uom_key,
                    "accepted": lm_rules.ZERO,
                    "plan": lm_rules.ZERO,
                    "item_count": 0,
                    "unit_count": 0,
                },
            )
            bucket["accepted"] += _report_decimal(totals.get("accepted_total_qty"), "Accepted subtotal")
            bucket["plan"] += _report_decimal(totals.get("effective_plan_total_qty"), "Plan subtotal")
            bucket["item_count"] += int(totals.get("item_count") or 0)
            bucket["unit_count"] += 1
    totals_by_uom = {
        key: _report_totals_payload(bucket) for key, bucket in sorted(totals_by_uom_buckets.items())
    }
    aggregate_by_uom: dict[str, dict] = {}
    for row in aggregate_items:
        bucket = aggregate_by_uom.setdefault(
            row.get("uom") or "",
            {
                "uom": row.get("uom") or "",
                "accepted": lm_rules.ZERO,
                "plan": lm_rules.ZERO,
                "item_count": 0,
                "unit_count": 0,
            },
        )
        bucket["accepted"] += _report_decimal(row.get("accepted_total_qty"), "Aggregate total")
        bucket["item_count"] += 1
    aggregate_totals = {
        key: _report_totals_payload(bucket) for key, bucket in sorted(aggregate_by_uom.items())
    }
    single_uom = len(totals_by_uom) == 1
    only_total = next(iter(totals_by_uom.values())) if single_uom else None
    explicit_filter = bool(
        boq_header
        or boq_item
        or boq_item_stage
        or selected_node
        or requested_location
        or measurement_date
        or requested_uom
        or search_text
        or (len(headers) < len(accessible_headers))
    )
    ebs_restricted = allowed_nodes is not None
    complete = not restricted_view and not explicit_filter and not ebs_restricted
    reason = "complete" if complete else "visible_subtotal"
    row_count = len(all_rows)
    start = (page - 1) * page_size
    page_rows = all_rows[start : start + page_size]
    has_more = start + page_size < row_count
    return {
        "report": "location_progress",
        "project": project,
        "project_name": project_row.get("project_name") or project,
        "boq_header": boq_header,
        "boq_item": boq_item,
        "boq_item_stage": boq_item_stage,
        "measurement_date": as_of_date,
        "execution_breakdown": selected_node,
        "project_location_filter": requested_location or None,
        "uom": requested_uom or (only_total["uom"] if only_total else None),
        "search": search_text or None,
        "filters": {
            "boq_header": boq_header,
            "boq_item": boq_item,
            "boq_item_stage": boq_item_stage,
            "execution_breakdown": selected_node,
            "project_location": requested_location or None,
            "measurement_date": measurement_date or None,
            "uom": requested_uom or None,
            "search": search_text or None,
        },
        "rows": page_rows,
        "row_count": row_count,
        "page": page,
        "page_size": page_size,
        "has_more": has_more,
        "total_pages": (row_count + page_size - 1) // page_size if row_count else 0,
        "truncated": bool(allow_export and row_count > page_size),
        "headers": headers_payload,
        "aggregate_items": aggregate_items,
        "aggregate_totals_by_uom": aggregate_totals,
        "visible_subtotal": True,
        "complete": complete,
        "reason": reason,
        "cross_uom_sum_blocked": True,
        "uom_safe": True,
        "subtotal": {
            "label": _("Visible subtotal"),
            "visible_subtotal": True,
            "complete": complete,
            "reason": reason,
            "accepted_total_qty": only_total["accepted_total_qty"] if only_total else None,
            "effective_plan_total_qty": only_total["effective_plan_total_qty"] if only_total else None,
            "executed_percent": only_total["executed_percent"] if only_total else None,
            "item_count": len(filtered_items),
            "unit_count": row_count,
            "accessible_unit_count": accessible_unit_count,
            "by_uom": totals_by_uom,
            "aggregate_by_uom": aggregate_totals,
            "aggregate_note": _("Aggregate items are not attributed to villas."),
        },
        "drilldown": {
            "available": True,
            "unit_items": True,
            "audit_trail_fields": [
                "progress_measurement",
                "measurement_line",
                "measurement_type",
                "measurement_date",
                "qs_accepted_on",
                "period_qty_delta",
            ],
        },
        "financial_attribution": False,
        "villa_cash_attribution": False,
        "ledger_posting": False,
        "scope_fingerprint": export_scope_fingerprint(project, boq_header, user),
    }
