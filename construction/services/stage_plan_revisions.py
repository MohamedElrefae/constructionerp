"""Atomic Stage Plan Revision service (Phase 1A / Slice 1A-2).

Allows authorized planners to redistribute, split, or omit BOQ Item Stages on a
Locked BOQ Header in one all-or-nothing transaction:
- Enforces rollout flag ``enable_stage_plan_revisions`` and planner authority.
- Locks strictly in canonical order aligned with ``execution_mapping.py`` and
  ``boq_transactions.py``:
  Project -> Execution Breakdown Node -> BOQ Item -> BOQ Header ->
  advisory stage-distribution lock -> BOQ Quantity Revision ->
  BOQ Item Stage (sorted by name) -> Stage Plan Revision.
- Rejects duplicate stages, foreign stages, missing active stages, invalid
  totals, and stale draft snapshots BEFORE any DB write.
- Preserves measured/certified history on ``Mark Omitted`` and on reductions
  below measured work (P1-Q2: ``planned 8, measured 10, over_plan_qty 2``,
  allocation variance zero).
- Integrates D-A1 Option 3 item-default inheritance/clearing and
  ``Execution Mapping Audit`` inside a single DB savepoint.
- Repeat apply on an already-Applied revision returns its existing result
  idempotently.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

import frappe
from frappe import _
from frappe.utils import flt

from construction.api.scope_context_api import get_user_scope_context
from construction.services import execution_mapping
from construction.services import execution_tree_access as access
from construction.services import execution_tree_rules as tree_rules
from construction.services.boq_operational import (
    TOLERANCE,
    _acquire_stage_distribution_lock,
    recompute_item_stage_reconciliation,
    resolve_item_stage_reconciliation,
)
from construction.services.boq_transactions import current_boq_sql
from construction.services.feature_flags import is_enabled

PLANNER_ROLES = frozenset({"Project Manager", "Construction Owner", "System Manager"})
VALID_ACTIONS = frozenset({"Keep", "Adjust Qty", "Add New Stage", "Mark Omitted"})

_STAGE_PLAN_APPLY_GUARD: ContextVar[str | None] = ContextVar("stage_plan_apply_guard", default=None)
_STAGE_PLAN_STATUS_GUARD: ContextVar[str | None] = ContextVar("stage_plan_status_guard", default=None)


@contextmanager
def _stage_plan_apply_context(boq_item: str):
    token = _STAGE_PLAN_APPLY_GUARD.set(boq_item)
    try:
        yield
    finally:
        _STAGE_PLAN_APPLY_GUARD.reset(token)


@contextmanager
def _stage_plan_status_context(spr_name: str):
    token = _STAGE_PLAN_STATUS_GUARD.set(spr_name)
    try:
        yield
    finally:
        _STAGE_PLAN_STATUS_GUARD.reset(token)


def is_stage_plan_apply_guard(boq_item: str | None) -> bool:
    return bool(boq_item and _STAGE_PLAN_APPLY_GUARD.get() == boq_item)


def is_stage_plan_status_guard(spr_name: str | None) -> bool:
    return bool(spr_name and _STAGE_PLAN_STATUS_GUARD.get() == spr_name)


def enforce_stage_plan_authority(boq_header: str, project: str | None = None):
    """Authorize caller for Stage Plan Revision preparation, apply, or reject."""
    if not is_enabled("enable_stage_plan_revisions"):
        frappe.throw(
            _("Stage Plan Revisions are disabled in Construction Settings."),
            frappe.ValidationError,
        )

    header = frappe.db.get_value(
        "BOQ Header", boq_header, ["name", "project", "status", "contract_mode"], as_dict=True
    )
    if not header:
        frappe.throw(_("BOQ Header {0} does not exist.").format(boq_header), frappe.DoesNotExistError)
    if project and header.project != project:
        frappe.throw(_("BOQ Header does not belong to the selected Project."), frappe.ValidationError)
    if header.status != "Locked":
        frappe.throw(
            _("Stage Plan Revisions can only be prepared or applied on a Locked BOQ Header."),
            frappe.ValidationError,
        )

    user = frappe.session.user
    if user != "Administrator":
        roles = set(frappe.get_roles(user))
        if not roles.intersection(PLANNER_ROLES):
            frappe.throw(
                _(
                    "Only Project Manager, Construction Owner, or System Manager may manage Stage Plan Revisions."
                ),
                frappe.PermissionError,
            )
        frappe.has_permission("BOQ Header", "write", doc=boq_header, throw=True)
        try:
            access.authorize(header.project, "read")
        except Exception as err:
            if isinstance(err, access.AccessDenied | access.UnsupportedProfile | access.IntegrityFailure):
                frappe.throw(_("Not permitted."), frappe.PermissionError)
            raise

        scope = get_user_scope_context(user)
        try:
            scope_enabled = bool(
                frappe.db.get_single_value("Construction Settings", "enable_scope_context") or False
            )
        except Exception:
            scope_enabled = False
        if scope_enabled and "System Manager" not in roles:
            if not scope or not (scope.company or scope.project):
                frappe.throw(
                    _("An active project Scope Context is required for Stage Plan Revisions."),
                    frappe.PermissionError,
                )
            if scope.project and scope.project != header.project:
                frappe.throw(
                    _("BOQ Header Project '{0}' is outside your active Scope Context '{1}'.").format(
                        header.project, scope.project
                    ),
                    frappe.PermissionError,
                )

    return header


def prepare_stage_plan_revision_payload(boq_item: str) -> dict:
    """Return a pre-populated Stage Plan Revision draft payload for ``boq_item``."""
    item = frappe.db.get_value(
        "BOQ Item",
        boq_item,
        ["name", "boq_header", "structure", "unit", "planned_execution_node", "last_quantity_revision"],
        as_dict=True,
    )
    if not item:
        frappe.throw(_("BOQ Item {0} does not exist.").format(boq_item), frappe.DoesNotExistError)

    header = enforce_stage_plan_authority(item.boq_header)
    resolved = resolve_item_stage_reconciliation(item.name)

    has_plan_status = frappe.db.has_column("BOQ Item Stage", "stage_plan_status")
    active_clause = (
        "AND COALESCE(stage_plan_status, 'Active') != 'Omitted / Closed'" if has_plan_status else ""
    )
    # SQL fragments are fixed schema-dependent constants; values use bound parameters.
    stages = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
        f"""
        SELECT name, stage_code, stage_name, execution_node, planned_qty,
               measured_executed_qty, certified_qty
        FROM `tabBOQ Item Stage`
        WHERE boq_item = %s {active_clause}
        ORDER BY stage_code ASC, name ASC
        """,
        (item.name,),
        as_dict=True,
    )

    lines = []
    for st in stages:
        planned = flt(st.planned_qty)
        measured = flt(st.measured_executed_qty)
        lines.append(
            {
                "action": "Keep",
                "boq_item_stage": st.name,
                "stage_code": st.stage_code or "",
                "stage_name": st.stage_name or "",
                "previous_execution_node": st.execution_node or None,
                "execution_node": st.execution_node or None,
                "previous_planned_qty": planned,
                "new_planned_qty": planned,
                "measured_qty_snapshot": measured,
                "certified_qty_snapshot": flt(st.certified_qty),
                "over_plan_qty": max(0.0, measured - planned),
            }
        )

    target_qty = flt(resolved["target_qty"])
    prev_allocated = flt(resolved["allocated_qty"])
    target_basis = "Drawing Revised Qty" if resolved.get("last_scope_revision") else "Current Revised Qty"
    triggering_rev = resolved.get("last_scope_revision") or item.last_quantity_revision

    return {
        "doctype": "Stage Plan Revision",
        "project": header.project,
        "boq_header": header.name,
        "boq_item": item.name,
        "triggering_revision": triggering_rev,
        "plan_effective_date": frappe.utils.nowdate(),
        "target_basis": target_basis,
        "target_total_qty": target_qty,
        "previous_allocated_qty": prev_allocated,
        "proposed_allocated_qty": prev_allocated,
        "variance_qty": prev_allocated - target_qty,
        "over_plan_warning_qty": sum(flt(line["over_plan_qty"]) for line in lines),
        "status": "Draft",
        "item_planned_execution_node": item.planned_execution_node or None,
        "lines": lines,
    }


def _apply_stage_line(doc, line, *, active_stages_by_name, existing_codes, effective_date):
    """Apply a single validated Stage Plan Revision line inside the active savepoint.

    Factored as a dedicated helper so rollback tests can deterministically inject
    a failure AFTER the first stage write.
    """
    action = line.action
    if action == "Add New Stage":
        stage_code = (line.stage_code or "").strip()
        if not stage_code:
            max_seq = 0
            for code in existing_codes:
                upper = str(code or "").strip().upper()
                if upper.startswith("STG-") and upper[4:].isdigit():
                    max_seq = max(max_seq, int(upper[4:]))
            stage_code = f"STG-{max_seq + 1:03d}"
        existing_codes.add(stage_code)

        stage_doc = frappe.get_doc(
            {
                "doctype": "BOQ Item Stage",
                "boq_item": doc.boq_item,
                "boq_header": doc.boq_header,
                "project": doc.project,
                "stage_code": stage_code,
                "stage_name": (line.stage_name or "").strip(),
                "stage_status": "Not Started",
                "stage_plan_status": "Active",
                "plan_effective_date": effective_date,
                "execution_node": (line.execution_node or "").strip() or None,
                "planned_qty": flt(line.new_planned_qty),
                "measured_executed_qty": 0.0,
                "certified_qty": 0.0,
                "percent_complete": 0.0,
                "over_plan_qty": 0.0,
            }
        )
        stage_doc.insert(ignore_permissions=True)
        line.boq_item_stage = stage_doc.name
        line.stage_code = stage_doc.stage_code
        line.execution_node = stage_doc.execution_node
        line.over_plan_qty = 0.0
        return stage_doc.name

    stage_doc = frappe.get_doc("BOQ Item Stage", line.boq_item_stage, for_update=True)
    measured = flt(stage_doc.measured_executed_qty)

    if action == "Mark Omitted":
        stage_doc.planned_qty = 0.0
        stage_doc.stage_plan_status = "Omitted / Closed"
        stage_doc.plan_effective_date = effective_date
        stage_doc.over_plan_qty = max(0.0, measured)
        stage_doc.save(ignore_permissions=True)
        line.over_plan_qty = max(0.0, measured)
        return stage_doc.name

    # Keep or Adjust Qty
    new_planned = flt(line.new_planned_qty)
    stage_doc.planned_qty = new_planned
    stage_doc.stage_plan_status = "Active"
    stage_doc.plan_effective_date = effective_date
    stage_doc.over_plan_qty = max(0.0, measured - new_planned)
    if new_planned > 0:
        stage_doc.percent_complete = min(100.0, flt(measured / new_planned * 100.0, 2))
    elif measured > 0:
        stage_doc.percent_complete = 100.0
    else:
        stage_doc.percent_complete = 0.0
    stage_doc.save(ignore_permissions=True)

    # Update stage execution location through the governed mapping service only when
    # the draft explicitly requested a change from its validated original location
    prev_node = (line.previous_execution_node or "").strip() or None
    requested_node = (line.execution_node or "").strip() or None
    current_node = (stage_doc.execution_node or "").strip() or None
    if requested_node != prev_node and requested_node != current_node:
        stage_doc.reload()
        execution_mapping.set_stage_execution_node(
            stage_doc.name,
            execution_node=requested_node,
            reason=doc.reason or _("Updated via Stage Plan Revision {0}").format(doc.name),
            expected_modified=str(stage_doc.modified),
        )

    line.over_plan_qty = max(0.0, measured - new_planned)
    return stage_doc.name


def apply_stage_plan_revision(name: str) -> dict:
    """Atomically lock, validate, apply, audit, and freeze a ``Stage Plan Revision``.

    Idempotent: a repeated apply on an already-Applied revision returns its
    existing result without mutating any records.
    """
    if not name or not frappe.db.exists("Stage Plan Revision", name):
        frappe.throw(_("Stage Plan Revision {0} does not exist.").format(name), frappe.DoesNotExistError)

    initial = frappe.db.get_value(
        "Stage Plan Revision",
        name,
        ["name", "project", "boq_header", "boq_item", "status"],
        as_dict=True,
    )
    header = enforce_stage_plan_authority(initial.boq_header, project=initial.project)

    # Canonical lock order aligned with execution_mapping.py & boq_transactions.py:
    # 1. Project -> 2. Execution Breakdown Nodes -> 3. BOQ Item -> 4. BOQ Header
    # -> 5. Stage distribution advisory lock -> 6. BOQ Quantity Revisions
    # -> 7. BOQ Item Stages (sorted by name) -> 8. Stage Plan Revision
    current_boq_sql(
        "SELECT name, company, cost_center FROM `tabProject` WHERE name = %s FOR UPDATE",
        (header.project,),
        as_dict=True,
    )
    project_nodes = current_boq_sql(
        "SELECT name, title, project, company, parent_node, is_group, disabled, ebs_code, modified "
        "FROM `tabExecution Breakdown Node` WHERE project = %s ORDER BY name FOR UPDATE",
        (header.project,),
        as_dict=True,
    )
    nodes_by_name = tree_rules.index_nodes_by_name(
        [
            {
                "name": row.name,
                "title": row.title,
                "project": row.project,
                "company": row.company,
                "parent_node": row.parent_node or None,
                "is_group": int(row.is_group or 0),
                "disabled": int(row.disabled or 0),
                "ebs_code": row.ebs_code,
            }
            for row in project_nodes
        ]
    )

    locked_items = current_boq_sql(
        "SELECT name, boq_header, structure, has_stages, quantity, current_revised_qty, "
        "last_quantity_revision, planned_execution_node "
        "FROM `tabBOQ Item` WHERE name = %s FOR UPDATE WAIT 5",
        (initial.boq_item,),
        as_dict=True,
    )
    if not locked_items:
        frappe.throw(_("BOQ Item {0} does not exist.").format(initial.boq_item), frappe.DoesNotExistError)
    locked_item = locked_items[0]

    locked_headers = current_boq_sql(
        "SELECT name, project, status FROM `tabBOQ Header` WHERE name = %s FOR UPDATE WAIT 5",
        (locked_item.boq_header,),
        as_dict=True,
    )
    if not locked_headers or locked_headers[0].status != "Locked":
        frappe.throw(
            _("Stage Plan Revisions can only be applied on a Locked BOQ Header."),
            frappe.ValidationError,
        )

    _acquire_stage_distribution_lock(locked_item.name)

    # Lock BOQ Quantity Revisions for this item to serialize against concurrent scope revisions
    current_boq_sql(
        "SELECT name, scope_status, status, revised_qty, effective_date "
        "FROM `tabBOQ Quantity Revision` WHERE boq_item = %s ORDER BY name FOR UPDATE",
        (locked_item.name,),
        as_dict=True,
    )

    # Lock all existing BOQ Item Stages for this item in deterministic name order
    has_plan_status = frappe.db.has_column("BOQ Item Stage", "stage_plan_status")
    plan_status_col = (
        "COALESCE(stage_plan_status, 'Active') AS stage_plan_status"
        if has_plan_status
        else "'Active' AS stage_plan_status"
    )
    locked_stages = current_boq_sql(
        f"""
        SELECT name, boq_item, boq_header, stage_code, stage_name, stage_status,
               {plan_status_col}, execution_node, planned_qty, measured_executed_qty, certified_qty
        FROM `tabBOQ Item Stage`
        WHERE boq_item = %s
        ORDER BY name ASC
        FOR UPDATE
        """,
        (locked_item.name,),
        as_dict=True,
    )

    # Lock the Stage Plan Revision itself
    locked_spr = current_boq_sql(
        "SELECT name, status, boq_item, boq_header, project, approved_by, approved_on "
        "FROM `tabStage Plan Revision` WHERE name = %s FOR UPDATE",
        (name,),
        as_dict=True,
    )
    if not locked_spr:
        frappe.throw(_("Stage Plan Revision {0} does not exist.").format(name), frappe.DoesNotExistError)

    doc = frappe.get_doc("Stage Plan Revision", name)
    if locked_spr[0].status == "Applied":
        return {
            "success": True,
            "already_applied": True,
            "stage_plan_revision": doc.name,
            "boq_item": doc.boq_item,
            "target_total_qty": flt(doc.target_total_qty),
            "proposed_allocated_qty": flt(doc.proposed_allocated_qty),
            "variance_qty": flt(doc.variance_qty),
            "over_plan_warning_qty": flt(doc.over_plan_warning_qty),
            "approved_by": locked_spr[0].approved_by,
            "approved_on": str(locked_spr[0].approved_on) if locked_spr[0].approved_on else None,
        }
    if locked_spr[0].status == "Rejected":
        frappe.throw(
            _("Rejected Stage Plan Revision {0} cannot be applied.").format(doc.name),
            frappe.ValidationError,
        )

    if doc.boq_header != locked_item.boq_header or doc.project != locked_headers[0].project:
        frappe.throw(
            _("Stage Plan Revision context no longer matches the BOQ Item and Project."),
            frappe.ValidationError,
        )

    # Re-resolve authoritative planning target and scope revision under lock
    resolved = resolve_item_stage_reconciliation(locked_item.name)
    live_target_qty = flt(resolved["target_qty"])
    live_scope_rev = resolved.get("last_scope_revision")
    live_triggering_rev = live_scope_rev or locked_item.last_quantity_revision

    if abs(flt(doc.target_total_qty) - live_target_qty) > TOLERANCE:
        frappe.throw(
            _(
                "Stale Stage Plan Revision snapshot: effective planning quantity changed from {0} to {1}. Prepare a fresh revision."
            ).format(flt(doc.target_total_qty), live_target_qty),
            frappe.ValidationError,
        )
    if (
        (doc.triggering_revision or "")
        and (live_triggering_rev or "")
        and doc.triggering_revision != live_triggering_rev
    ):
        frappe.throw(
            _(
                "Stale Stage Plan Revision snapshot: authoritative revision changed from {0} to {1}. Prepare a fresh revision."
            ).format(doc.triggering_revision, live_triggering_rev),
            frappe.ValidationError,
        )

    active_stages_by_name = {
        row.name: row for row in locked_stages if row.stage_plan_status != "Omitted / Closed"
    }
    all_existing_codes = {row.stage_code for row in locked_stages if row.stage_code}

    if not doc.lines:
        frappe.throw(_("Stage Plan Revision must contain at least one Stage line."), frappe.ValidationError)

    seen_stages = set()
    seen_new_codes = set()
    proposed_active_total = 0.0
    total_over_plan = 0.0

    for idx, line in enumerate(doc.lines, start=1):
        if line.action not in VALID_ACTIONS:
            frappe.throw(
                _("Row {0}: Invalid Stage Plan Revision action '{1}'.").format(idx, line.action),
                frappe.ValidationError,
            )
        if flt(line.new_planned_qty) < 0:
            frappe.throw(
                _("Row {0}: New Planned Qty must be non-negative.").format(idx),
                frappe.ValidationError,
            )

        if line.action == "Add New Stage":
            if line.boq_item_stage:
                frappe.throw(
                    _("Row {0}: 'Add New Stage' cannot reference an existing BOQ Item Stage.").format(idx),
                    frappe.ValidationError,
                )
            if not (line.stage_name or "").strip():
                frappe.throw(
                    _("Row {0}: Stage Name is required for a new stage.").format(idx), frappe.ValidationError
                )
            if flt(line.new_planned_qty) <= 0:
                frappe.throw(
                    _("Row {0}: 'Add New Stage' requires a positive New Planned Qty.").format(idx),
                    frappe.ValidationError,
                )
            req_code = (line.stage_code or "").strip()
            if req_code:
                if req_code in all_existing_codes or req_code in seen_new_codes:
                    frappe.throw(
                        _("Row {0}: Duplicate Stage Code '{1}' for BOQ Item {2}.").format(
                            idx, req_code, doc.boq_item
                        ),
                        frappe.ValidationError,
                    )
                seen_new_codes.add(req_code)
            req_node = (line.execution_node or "").strip() or None
            if req_node:
                try:
                    tree_rules.validate_eligible_execution_leaf(
                        nodes_by_name, req_node, project=header.project
                    )
                except tree_rules.RuleViolation as err:
                    frappe.throw(_(err.message), frappe.ValidationError)
            proposed_active_total += flt(line.new_planned_qty)
            continue

        # Existing stage actions: Keep, Adjust Qty, Mark Omitted
        stage_id = (line.boq_item_stage or "").strip()
        if not stage_id:
            frappe.throw(
                _("Row {0}: BOQ Item Stage is required for action '{1}'.").format(idx, line.action),
                frappe.ValidationError,
            )
        if stage_id in seen_stages:
            frappe.throw(
                _("Duplicate BOQ Item Stage '{0}' in Stage Plan Revision lines.").format(stage_id),
                frappe.ValidationError,
            )
        seen_stages.add(stage_id)

        live_stage = active_stages_by_name.get(stage_id)
        if live_stage is None:
            # Distinguish foreign stage vs already omitted stage
            owner_item = frappe.db.get_value("BOQ Item Stage", stage_id, "boq_item")
            if owner_item != doc.boq_item:
                frappe.throw(
                    _("Row {0}: BOQ Item Stage '{1}' does not belong to BOQ Item {2}.").format(
                        idx, stage_id, doc.boq_item
                    ),
                    frappe.ValidationError,
                )
            frappe.throw(
                _("Row {0}: BOQ Item Stage '{1}' is not an Active stage (stale snapshot).").format(
                    idx, stage_id
                ),
                frappe.ValidationError,
            )

        # Reject stale draft snapshot when live planned_qty or execution_node changed concurrently
        if abs(flt(line.previous_planned_qty) - flt(live_stage.planned_qty)) > TOLERANCE:
            frappe.throw(
                _(
                    "Stale Stage Plan Revision snapshot for Stage '{0}': planned quantity changed from {1} to {2}. Refresh and retry."
                ).format(stage_id, flt(line.previous_planned_qty), flt(live_stage.planned_qty)),
                frappe.ValidationError,
            )
        prev_node = (line.previous_execution_node or "").strip() or None
        live_node = (live_stage.execution_node or "").strip() or None
        if prev_node != live_node:
            frappe.throw(
                _(
                    "Stale Stage Plan Revision snapshot for Stage '{0}': execution location changed from '{1}' to '{2}'. Refresh and retry."
                ).format(stage_id, prev_node or _("Unmapped"), live_node or _("Unmapped")),
                frappe.ValidationError,
            )

        if line.action == "Keep" and abs(flt(line.new_planned_qty) - flt(live_stage.planned_qty)) > TOLERANCE:
            frappe.throw(
                _("Row {0}: Action 'Keep' requires New Planned Qty to match Previous Planned Qty.").format(
                    idx
                ),
                frappe.ValidationError,
            )
        if line.action == "Mark Omitted" and abs(flt(line.new_planned_qty)) > TOLERANCE:
            frappe.throw(
                _("Row {0}: Action 'Mark Omitted' requires New Planned Qty to be 0.").format(idx),
                frappe.ValidationError,
            )

        if line.action != "Mark Omitted":
            req_node = (line.execution_node or "").strip() or None
            curr_node = (live_stage.execution_node or "").strip() or None
            if req_node != curr_node and req_node:
                try:
                    tree_rules.validate_eligible_execution_leaf(
                        nodes_by_name, req_node, project=header.project
                    )
                except tree_rules.RuleViolation as err:
                    frappe.throw(_(err.message), frappe.ValidationError)
            proposed_active_total += flt(line.new_planned_qty)

        measured_snap = flt(live_stage.measured_executed_qty)
        line.measured_qty_snapshot = measured_snap
        line.certified_qty_snapshot = flt(live_stage.certified_qty)
        over_plan = max(
            0.0, measured_snap - (0.0 if line.action == "Mark Omitted" else flt(line.new_planned_qty))
        )
        line.over_plan_qty = over_plan
        total_over_plan += over_plan

    # Ensure every currently Active stage is accounted for (zero silent omissions)
    missing_active = sorted(set(active_stages_by_name) - seen_stages)
    if missing_active:
        frappe.throw(
            _("Stage Plan Revision is missing active stage(s) for BOQ Item {0}: {1}.").format(
                doc.boq_item, ", ".join(missing_active)
            ),
            frappe.ValidationError,
        )

    # Atomic batch total check BEFORE any DB write
    if abs(proposed_active_total - live_target_qty) > TOLERANCE:
        frappe.throw(
            _(
                "Proposed active stage total ({0}) must equal effective planning quantity ({1}) before applying."
            ).format(proposed_active_total, live_target_qty),
            frappe.ValidationError,
        )

    effective_date = doc.plan_effective_date or frappe.utils.nowdate()
    save_point = f"spr_apply_{frappe.generate_hash(length=8)}"
    frappe.db.savepoint(save_point)
    try:
        applied_stages = []
        with _stage_plan_apply_context(doc.boq_item):
            # Apply updates/omissions/additions in deterministic order (sorted existing stages, then additions)
            ordered_lines = sorted(
                doc.lines,
                key=lambda row: (
                    1 if row.action == "Add New Stage" else 0,
                    row.boq_item_stage or "",
                    row.idx or 0,
                ),
            )
            for line in ordered_lines:
                stage_name = _apply_stage_line(
                    doc,
                    line,
                    active_stages_by_name=active_stages_by_name,
                    existing_codes=all_existing_codes,
                    effective_date=effective_date,
                )
                applied_stages.append(stage_name)

        reconciled = recompute_item_stage_reconciliation(doc.boq_item, sync_has_stages=True)

        doc.target_basis = "Drawing Revised Qty" if live_scope_rev else "Current Revised Qty"
        doc.triggering_revision = live_triggering_rev
        doc.target_total_qty = live_target_qty
        doc.previous_allocated_qty = flt(resolved["allocated_qty"])
        doc.proposed_allocated_qty = proposed_active_total
        doc.variance_qty = 0.0
        doc.over_plan_warning_qty = total_over_plan
        doc.status = "Applied"
        doc.approved_by = frappe.session.user
        doc.approved_on = frappe.utils.now()
        with _stage_plan_status_context(doc.name):
            doc.save(ignore_permissions=True)

        return {
            "success": True,
            "already_applied": False,
            "stage_plan_revision": doc.name,
            "boq_item": doc.boq_item,
            "target_total_qty": live_target_qty,
            "proposed_allocated_qty": proposed_active_total,
            "variance_qty": 0.0,
            "over_plan_warning_qty": total_over_plan,
            "reconciliation_status": reconciled["status"] if reconciled else "Balanced",
            "applied_stages": applied_stages,
            "approved_by": doc.approved_by,
            "approved_on": str(doc.approved_on),
        }
    except Exception:
        frappe.db.rollback(save_point=save_point)
        raise


def reject_stage_plan_revision(name: str, reason: str | None = None) -> dict:
    """Mark a Draft Stage Plan Revision as Rejected (terminal, zero impact on Stages)."""
    if not name or not frappe.db.exists("Stage Plan Revision", name):
        frappe.throw(_("Stage Plan Revision {0} does not exist.").format(name), frappe.DoesNotExistError)

    doc = frappe.get_doc("Stage Plan Revision", name, for_update=True)
    enforce_stage_plan_authority(doc.boq_header, project=doc.project)

    if doc.status == "Applied":
        frappe.throw(
            _("Applied Stage Plan Revision {0} cannot be rejected.").format(doc.name), frappe.ValidationError
        )
    if doc.status == "Rejected":
        return {"success": True, "already_rejected": True, "stage_plan_revision": doc.name}

    if reason:
        doc.reason = reason
    doc.status = "Rejected"
    doc.approved_by = frappe.session.user
    doc.approved_on = frappe.utils.now()
    with _stage_plan_status_context(doc.name):
        doc.save(ignore_permissions=True)
    return {"success": True, "already_rejected": False, "stage_plan_revision": doc.name}


def apply_contract_scope_stage_adjustment(
    *,
    boq_item: str,
    boq_item_stage: str,
    delta_qty,
    effective_date,
    reason,
    exception_name: str,
    stage_rows=None,
    item_target_qty=None,
    stage_planned_qty=None,
):
    """Adjust one stage inside an FD-21 F2 contractual scope-change transaction.

    Called only by ``construction.services.location_plans`` after the signed
    unit deltas and FD-21 approval role are resolved. The helper reuses the
    canonical Stage Plan Revision lifecycle so every existing validation,
    authority check, lock and audit row still runs; it never writes a stage
    quantity directly.
    """
    from construction.services import location_plan_rules as plan_rules

    delta = plan_rules.decimal_2dp(delta_qty, "Contractual scope delta")
    if delta == plan_rules.ZERO:
        frappe.throw(_("A stage adjustment requires a non-zero delta."), frappe.ValidationError)
    if not is_enabled("enable_stage_plan_revisions"):
        frappe.throw(
            _("Stage Plan Revisions are disabled in Construction Settings."),
            frappe.ValidationError,
        )
    item_rows = current_boq_sql(
        "SELECT `name`, `boq_header`, `structure`, `current_revised_qty`, `quantity` "
        "FROM `tabBOQ Item` WHERE `name` = %s FOR UPDATE WAIT 5",
        (boq_item,),
        as_dict=True,
    )
    if not item_rows:
        frappe.throw(_("BOQ Item {0} does not exist.").format(boq_item), frappe.DoesNotExistError)
    item = dict(item_rows[0])
    if stage_rows is None:
        stage_fields = ["name", "stage_code", "stage_name", "planned_qty", "execution_node"]
        if frappe.db.has_column("BOQ Item Stage", "stage_plan_status"):
            stage_fields.append("stage_plan_status")
        stage_rows = frappe.get_all(
            "BOQ Item Stage",
            filters={"boq_item": boq_item},
            fields=stage_fields,
            order_by="name asc",
            limit_page_length=0,
        )
        for row in stage_rows:
            row.setdefault("stage_plan_status", "Active")
    active = [row for row in stage_rows if (row.get("stage_plan_status") or "Active") != "Omitted / Closed"]
    if not active:
        frappe.throw(_("This BOQ Item has no active stages to adjust."), frappe.ValidationError)
    target = next((row for row in active if row.get("name") == boq_item_stage), None)
    if target is None:
        frappe.throw(
            _("BOQ Item Stage {0} is not an active stage of this item.").format(boq_item_stage),
            frappe.ValidationError,
        )
    if stage_planned_qty is not None:
        # The caller passes the locked stage quantity; the pure builder must see
        # the same basis it was validated against.
        active = [
            dict(row, planned_qty=stage_planned_qty) if row.get("name") == boq_item_stage else row
            for row in active
        ]
    try:
        built = plan_rules.build_stage_adjustment_lines(active, boq_item_stage, delta)
    except plan_rules.PlanRuleError as exc:
        frappe.throw(_(exc.message), frappe.ValidationError)
    target_total = plan_rules.database_2dp(
        item_target_qty
        if item_target_qty is not None
        else (
            item.get("current_revised_qty")
            if item.get("current_revised_qty") is not None
            else item.get("quantity")
        ),
        "Current BOQ Item quantity",
    )
    lines = built["lines"]
    header_rows = current_boq_sql(
        "SELECT `project` FROM `tabBOQ Header` WHERE `name` = %s FOR UPDATE WAIT 5",
        (item["boq_header"],),
        as_dict=True,
    )
    project = header_rows[0].get("project") if header_rows else None
    doc = frappe.get_doc(
        {
            "doctype": "Stage Plan Revision",
            "project": project,
            "boq_header": item["boq_header"],
            "boq_item": boq_item,
            "plan_effective_date": str(effective_date)[:10],
            "target_total_qty": float(target_total),
            "reason": reason or _("FD-21 contractual scope exception {0}").format(exception_name),
            "status": "Draft",
            "lines": lines,
        }
    )
    doc.insert(ignore_permissions=True)
    result = apply_stage_plan_revision(doc.name)
    return {
        "stage_plan_revision": doc.name,
        "proposed_allocated_qty": result.get("proposed_allocated_qty"),
        "exception_name": exception_name,
    }
