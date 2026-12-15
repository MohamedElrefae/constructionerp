"""FD-21 F3 governed Location Measurement Policy lifecycle service.

A policy selects the payable measurement mode (``Location Based``,
``Aggregate`` or ``Evidence Only``) for one model scope
``(boq_header, boq_item, boq_item_stage or DIRECT)``.  At most one policy is
Active per scope; a replacement supersedes the previous Active row inside one
lock-ordered transaction.  Switching between the two payable modes after
accepted movement exists requires a governed cutover reconciliation reference
(``Q01`` / ``T08``).  Direct Desk/REST writes cannot bypass the lifecycle,
immutability or suspension checks.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from construction.services import location_measurement_rules as rules
from construction.services import project_location_access as access
from construction.services import project_locations as locations
from construction.services.boq_transactions import current_boq_sql

POLICY_DOCTYPE = rules.POLICY_DOCTYPE
POLICY_FIELDS = (
    "name",
    "project",
    "company",
    "cost_center",
    "boq_header",
    "boq_item",
    "boq_item_stage",
    "measurement_mode",
    "policy_version",
    "effective_date",
    "status",
    "cutover_reconciliation_ref",
    "proposed_by",
    "approved_by",
    "approved_on",
)

_LIFECYCLE_GUARD: ContextVar[dict | None] = ContextVar("fd21_policy_lifecycle_guard", default=None)


def is_governed_policy_lifecycle(action: str | None = None, name: str | None = None) -> bool:
    guard = _LIFECYCLE_GUARD.get()
    if not guard:
        return False
    if action and guard.get("action") != action:
        return False
    if name and guard.get("name") != name:
        return False
    return True


@contextmanager
def governed_policy_lifecycle(action: str, name: str | None = None):
    token = _LIFECYCLE_GUARD.set({"action": action, "name": name})
    try:
        yield
    finally:
        _LIFECYCLE_GUARD.reset(token)


def _rule_error(exc: rules.MeasurementRuleError):
    frappe.throw(_(exc.message), frappe.ValidationError)


def _clean(value, field: str, *, required: bool = False, max_length: int = 500) -> str:
    text = "" if value is None else str(value).strip()
    if not text and required:
        frappe.throw(_("{0} is required.").format(_(field)), frappe.ValidationError)
    if len(text) > max_length:
        frappe.throw(_("{0} is too long.").format(_(field)), frappe.ValidationError)
    return text


def _canonical_date(value) -> str:
    text = "" if value is None else str(value).strip()[:10]
    if not text:
        frappe.throw(_("Effective Date is required."), frappe.ValidationError)
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as exc:
        raise frappe.ValidationError(_("Effective Date must be a valid date.")) from exc


def _stage_key(value) -> str:
    return str(value or "").strip()


def _row(doc_or_dict, field: str, default=None):
    if isinstance(doc_or_dict, dict):
        return doc_or_dict.get(field, default)
    return doc_or_dict.get(field, default)


def _row_value(row: dict, field: str, default=None):
    value = row.get(field, default)
    return value


def _role_check(user: str, action: str, *, name: str | None = None):
    if user == "Administrator":
        return
    if not frappe.db.get_value("User", user, "enabled"):
        frappe.throw(_("User account is disabled."), frappe.PermissionError)
    roles = set(frappe.get_roles(user))
    if action == "read":
        if not roles.intersection(rules.POLICY_READ_ROLES | rules.POLICY_APPROVE_ROLES):
            frappe.throw(_("Not permitted."), frappe.PermissionError)
        return
    if action in ("propose", "create", "write"):
        if not roles.intersection(rules.POLICY_PROPOSE_ROLES):
            frappe.throw(
                _(
                    "Only QS Engineer, Construction Owner or System Manager may propose location measurement policies."
                ),
                frappe.PermissionError,
            )
        if frappe.has_permission:
            ptype = "write" if name else "create"
            if name:
                frappe.has_permission(POLICY_DOCTYPE, "write", doc=name, user=user, throw=True)
            else:
                frappe.has_permission(POLICY_DOCTYPE, ptype, user=user, throw=True)
    else:
        if not roles.intersection(rules.POLICY_APPROVE_ROLES):
            frappe.throw(
                _(
                    "Only Commercial/Contracts, Construction Owner or System Manager may govern location measurement policies."
                ),
                frappe.PermissionError,
            )
        if name and frappe.has_permission:
            frappe.has_permission(POLICY_DOCTYPE, "write", doc=name, user=user, throw=True)


def assert_policy_access(
    project: str,
    boq_header: str,
    action: str,
    *,
    name: str | None = None,
    user: str | None = None,
    locking: bool = False,
) -> None:
    user = user or frappe.session.user
    if not user or user == "Guest":
        frappe.throw(_("Authentication is required."), frappe.PermissionError)
    _role_check(user, action, name=name)
    if user == "Administrator":
        return
    decision = access.resolve_location_access(project, boq_header, "read", user, locking=locking)
    if not decision.get("allowed") or not decision.get("full_header"):
        frappe.throw(_("Not permitted."), frappe.PermissionError)


def _read_scope_facts(project: str, boq_header: str, boq_item: str, *, locking: bool = False) -> dict:
    if locking:
        project_rows = current_boq_sql(
            "SELECT `name`, `company`, `cost_center` FROM `tabProject` WHERE `name` = %s FOR UPDATE",
            (project,),
            as_dict=True,
        )
        if not project_rows:
            frappe.throw(_("Project {0} does not exist.").format(project), frappe.DoesNotExistError)
        current_boq_sql(
            "SELECT `name` FROM `tabExecution Breakdown Node` WHERE `project` = %s ORDER BY `name` FOR UPDATE",
            (project,),
            as_dict=True,
        )
        current_boq_sql(
            "SELECT `name` FROM `tabProject Location` WHERE `project` = %s ORDER BY `name` ASC FOR UPDATE",
            (project,),
            as_dict=True,
        )
        item_rows = current_boq_sql(
            "SELECT `name`, `boq_header`, `has_stages` FROM `tabBOQ Item` "
            "WHERE `name` = %s FOR UPDATE WAIT 5",
            (boq_item,),
            as_dict=True,
        )
        header_rows = current_boq_sql(
            "SELECT `name`, `project`, `status` FROM `tabBOQ Header` WHERE `name` = %s FOR UPDATE WAIT 5",
            (boq_header,),
            as_dict=True,
        )
        if not header_rows or header_rows[0].get("project") != project:
            frappe.throw(_("BOQ Header does not belong to the selected Project."), frappe.ValidationError)
        stage_rows = current_boq_sql(
            "SELECT `name`, `boq_item`, `boq_header`, `stage_plan_status`, `planned_qty` "
            "FROM `tabBOQ Item Stage` WHERE `boq_item` = %s ORDER BY `name` ASC FOR UPDATE",
            (boq_item,),
            as_dict=True,
        )
        project_row = dict(project_rows[0])
        header_row = dict(header_rows[0])
        item_row = dict(item_rows[0]) if item_rows else None
        stages = [dict(row) for row in stage_rows]
    else:
        project_row = frappe.db.get_value(
            "Project", project, ["name", "company", "cost_center"], as_dict=True
        )
        if not project_row:
            frappe.throw(_("Project {0} does not exist.").format(project), frappe.DoesNotExistError)
        project_row = dict(project_row)
        header_row = frappe.db.get_value(
            "BOQ Header", boq_header, ["name", "project", "status"], as_dict=True
        )
        if not header_row:
            frappe.throw(_("BOQ Header {0} does not exist.").format(boq_header), frappe.DoesNotExistError)
        header_row = dict(header_row)
        if header_row.get("project") != project:
            frappe.throw(_("BOQ Header does not belong to the selected Project."), frappe.ValidationError)
        item_row = frappe.db.get_value(
            "BOQ Item", boq_item, ["name", "boq_header", "has_stages"], as_dict=True
        )
        if not item_row:
            frappe.throw(_("BOQ Item {0} does not exist.").format(boq_item), frappe.DoesNotExistError)
        item_row = dict(item_row)
        stage_rows = frappe.get_all(
            "BOQ Item Stage",
            filters={"boq_item": boq_item},
            fields=["name", "boq_item", "boq_header", "stage_plan_status", "planned_qty"],
            order_by="name asc",
            limit_page_length=0,
        )
        stages = []
        for row in stage_rows:
            payload = dict(row)
            payload.setdefault("stage_plan_status", "Active")
            stages.append(payload)
    if item_row.get("boq_header") != boq_header:
        frappe.throw(_("BOQ Item does not belong to the selected BOQ Header."), frappe.ValidationError)
    for stage in stages:
        stage["stage_plan_status"] = stage.get("stage_plan_status") or "Active"
    return {
        "project": project_row,
        "header": header_row,
        "item": item_row,
        "stages": stages,
    }


def validate_policy_scope(
    project: str,
    boq_header: str,
    boq_item: str,
    boq_item_stage: str | None,
    measurement_mode: str,
    *,
    locking: bool = False,
) -> dict:
    facts = _read_scope_facts(project, boq_header, boq_item, locking=locking)
    stage_key = _stage_key(boq_item_stage)
    active_stages = [
        row for row in facts["stages"] if (row.get("stage_plan_status") or "Active") != "Omitted / Closed"
    ]
    if stage_key:
        stage_row = next((row for row in facts["stages"] if row.get("name") == stage_key), None)
        if not stage_row:
            frappe.throw(_("BOQ Item Stage {0} does not exist.").format(stage_key), frappe.DoesNotExistError)
        if stage_row.get("boq_item") != boq_item:
            frappe.throw(
                _("BOQ Item Stage does not belong to the selected BOQ Item."), frappe.ValidationError
            )
        if (stage_row.get("stage_plan_status") or "Active") == "Omitted / Closed":
            frappe.throw(
                _("BOQ Item Stage {0} is Omitted / Closed.").format(stage_key),
                frappe.ValidationError,
            )
    item_has_stages = bool(active_stages)
    try:
        rules.validate_policy_mode_scope(
            measurement_mode, item_has_stages=item_has_stages, stage=stage_key or None
        )
    except rules.MeasurementRuleError as exc:
        _rule_error(exc)
    facts["stage"] = stage_key or None
    facts["active_stages"] = active_stages
    facts["item_has_stages"] = item_has_stages
    return facts


def _read_policies(
    boq_header: str, boq_item: str, boq_item_stage: str | None, *, locking: bool = False
) -> list[dict]:
    stage_key = _stage_key(boq_item_stage)
    if locking:
        rows = current_boq_sql(
            "SELECT `name`, `project`, `company`, `cost_center`, `boq_header`, `boq_item`, "
            "`boq_item_stage`, `measurement_mode`, `policy_version`, `effective_date`, `status`, "
            "`cutover_reconciliation_ref`, `proposed_by`, `approved_by`, `approved_on` "
            "FROM `tabLocation Measurement Policy` WHERE `boq_header` = %s AND `boq_item` = %s "
            "AND COALESCE(`boq_item_stage`, '') = %s ORDER BY `name` ASC FOR UPDATE",
            (boq_header, boq_item, stage_key),
            as_dict=True,
        )
        return [dict(row) for row in rows]
    rows = frappe.get_all(
        POLICY_DOCTYPE,
        filters={"boq_header": boq_header, "boq_item": boq_item},
        fields=list(POLICY_FIELDS),
        order_by="name asc",
        limit_page_length=0,
    )
    return [dict(row) for row in rows if _stage_key(row.get("boq_item_stage")) == stage_key]


APPROVED_POLICY_STATUSES = ("Active", "Superseded")


def _effective_sort_key(row: dict) -> tuple[str, int, str]:
    return (
        str(row.get("effective_date") or "")[:10],
        cint(row.get("policy_version")),
        str(row.get("name") or ""),
    )


def _as_of_date(value=None) -> str:
    text = "" if value is None else str(value).strip()[:10]
    if not text:
        return str(frappe.utils.nowdate())[:10]
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as exc:
        raise frappe.ValidationError(_("Measurement Date must be a valid date.")) from exc


def resolve_policy_for_date(
    boq_header: str,
    boq_item: str,
    boq_item_stage: str | None,
    as_of_date=None,
    *,
    locking: bool = False,
) -> dict:
    """Resolve the policy governing ``as_of_date`` with effective-date history.

    ``effective_date`` is authoritative: a future-dated superseding policy does
    not govern earlier dates, while a backdated policy supersedes earlier dates
    immediately.  Withdrawn policies (latest approved row Superseded with no
    Active row) never govern new work, and a draft policy never governs.
    """
    as_of = _as_of_date(as_of_date)
    rows = _read_policies(boq_header, boq_item, boq_item_stage, locking=locking)
    active_rows = [row for row in rows if row.get("status") == "Active"]
    if len(active_rows) > 1:
        frappe.throw(
            _(
                "Multiple active Location Measurement Policies exist for this scope. Reconcile before continuing."
            ),
            frappe.ValidationError,
        )
    approved_rows = [row for row in rows if row.get("status") in APPROVED_POLICY_STATUSES]
    eligible = [row for row in approved_rows if str(row.get("effective_date") or "")[:10] <= as_of]
    active_eligible = [row for row in active_rows if str(row.get("effective_date") or "")[:10] <= as_of]
    future_rows = [row for row in approved_rows if str(row.get("effective_date") or "")[:10] > as_of]
    future_effective_date = (
        min(str(row.get("effective_date") or "")[:10] for row in future_rows) if future_rows else None
    )

    chosen = None
    reason = "none"
    withdrawn = False
    if active_eligible:
        chosen = active_eligible[0]
        reason = "active"
    elif approved_rows and not active_rows:
        # No Active policy anywhere but approved history exists: the active
        # policy was withdrawn.  Fail closed rather than reviving old history.
        withdrawn = True
        reason = "withdrawn"
    elif eligible:
        chosen = max(eligible, key=_effective_sort_key)
        reason = "historical_superseded"
    elif approved_rows:
        reason = "future"

    return {
        "policy": chosen,
        "policy_name": chosen.get("name") if chosen else None,
        "measurement_mode": chosen.get("measurement_mode") if chosen else None,
        "reason": reason,
        "withdrawn": withdrawn,
        "approved_history": bool(approved_rows),
        "any_policy_history": bool(rows),
        "future_effective_date": future_effective_date,
        "as_of_date": as_of,
    }


def get_active_policy(
    boq_header: str,
    boq_item: str,
    boq_item_stage: str | None,
    *,
    as_of_date=None,
    locking: bool = False,
) -> dict | None:
    """Return the policy effective for the scope on ``as_of_date`` (default today)."""
    return resolve_policy_for_date(boq_header, boq_item, boq_item_stage, as_of_date, locking=locking).get(
        "policy"
    )


def has_any_policy(
    boq_header: str, boq_item: str, boq_item_stage: str | None, *, locking: bool = False
) -> bool:
    return bool(_read_policies(boq_header, boq_item, boq_item_stage, locking=locking))


def has_approved_policy(
    boq_header: str, boq_item: str, boq_item_stage: str | None, *, locking: bool = False
) -> bool:
    return any(
        row.get("status") in APPROVED_POLICY_STATUSES
        for row in _read_policies(boq_header, boq_item, boq_item_stage, locking=locking)
    )


def scope_has_accepted_movement(
    boq_header: str,
    boq_item: str,
    boq_item_stage: str | None,
    *,
    locking: bool = False,
) -> bool:
    stage_key = _stage_key(boq_item_stage)
    base = (
        "SELECT line.`name` FROM `tabProgress Measurement Line` line "
        "INNER JOIN `tabProgress Measurement` pm ON pm.`name` = line.`parent` "
        "WHERE pm.`boq_header` = %s AND pm.`status` = 'Accepted' "
        "AND line.`boq_item` = %s AND COALESCE(line.`boq_item_stage`, '') = %s LIMIT 1"
    )
    if locking:
        rows = current_boq_sql(base + " FOR UPDATE", (boq_header, boq_item, stage_key), as_dict=True)
    else:
        rows = frappe.db.sql(base, (boq_header, boq_item, stage_key), as_dict=True)
    return bool(rows)


def _next_policy_version(rows: list[dict]) -> int:
    versions = [cint(row.get("policy_version")) for row in rows]
    return (max(versions) if versions else 0) + 1


def _policy_summary(row: dict, *, already_applied: bool = False, superseded: str | None = None) -> dict:
    return {
        "name": row.get("name"),
        "project": row.get("project"),
        "boq_header": row.get("boq_header"),
        "boq_item": row.get("boq_item"),
        "boq_item_stage": _stage_key(row.get("boq_item_stage")) or None,
        "measurement_mode": row.get("measurement_mode"),
        "policy_version": cint(row.get("policy_version")),
        "effective_date": str(row.get("effective_date") or "")[:10],
        "status": row.get("status"),
        "cutover_reconciliation_ref": row.get("cutover_reconciliation_ref") or "",
        "proposed_by": row.get("proposed_by"),
        "approved_by": row.get("approved_by"),
        "approved_on": str(row.get("approved_on") or "") or None,
        "already_applied": bool(already_applied),
        "superseded_policy": superseded,
    }


def _load_policy_row(name: str, *, locking: bool = False) -> dict:
    if locking:
        rows = current_boq_sql(
            "SELECT `name`, `project`, `company`, `cost_center`, `boq_header`, `boq_item`, "
            "`boq_item_stage`, `measurement_mode`, `policy_version`, `effective_date`, `status`, "
            "`cutover_reconciliation_ref`, `proposed_by`, `approved_by`, `approved_on` "
            "FROM `tabLocation Measurement Policy` WHERE `name` = %s FOR UPDATE",
            (name,),
            as_dict=True,
        )
        if not rows:
            frappe.throw(
                _("Location Measurement Policy {0} does not exist.").format(name),
                frappe.DoesNotExistError,
            )
        return dict(rows[0])
    row = frappe.db.get_value(POLICY_DOCTYPE, name, list(POLICY_FIELDS), as_dict=True)
    if not row:
        frappe.throw(
            _("Location Measurement Policy {0} does not exist.").format(name),
            frappe.DoesNotExistError,
        )
    return dict(row)


def propose_location_measurement_policy(
    project: str,
    boq_header: str,
    boq_item: str,
    measurement_mode: str,
    effective_date,
    *,
    boq_item_stage: str | None = None,
    cutover_reconciliation_ref: str | None = None,
) -> dict:
    project = _clean(project, "Project", required=True)
    boq_header = _clean(boq_header, "BOQ Header", required=True)
    boq_item = _clean(boq_item, "BOQ Item", required=True)
    stage = _stage_key(boq_item_stage) or None
    mode = _clean(measurement_mode, "Measurement Mode", required=True)
    eff_date = _canonical_date(effective_date)
    cutover_ref = _clean(cutover_reconciliation_ref, "Cutover Reconciliation Ref", max_length=1000)
    if mode not in rules.MEASUREMENT_MODES:
        frappe.throw(
            _("Measurement Mode must be Location Based, Aggregate or Evidence Only."),
            frappe.ValidationError,
        )

    assert_policy_access(project, boq_header, "propose")
    save_point = f"lmp_propose_{frappe.generate_hash(length=8)}"
    frappe.db.savepoint(save_point)
    try:
        facts = validate_policy_scope(project, boq_header, boq_item, stage, mode, locking=True)
        assert_policy_access(project, boq_header, "propose", locking=True)
        locations.assert_new_location_work_allowed(project, boq_header, boq_item, stage, locking=True)
        rows = _read_policies(boq_header, boq_item, stage, locking=True)
        version = _next_policy_version(rows)
        with governed_policy_lifecycle("create"):
            doc = frappe.get_doc(
                {
                    "doctype": POLICY_DOCTYPE,
                    "project": project,
                    "company": facts["project"].get("company"),
                    "cost_center": facts["project"].get("cost_center"),
                    "boq_header": boq_header,
                    "boq_item": boq_item,
                    "boq_item_stage": stage,
                    "measurement_mode": mode,
                    "policy_version": version,
                    "effective_date": eff_date,
                    "status": "Draft",
                    "cutover_reconciliation_ref": cutover_ref,
                    "proposed_by": frappe.session.user,
                    "approved_by": None,
                    "approved_on": None,
                }
            )
            doc.insert(ignore_permissions=True)
        return _policy_summary(
            {
                **{field: doc.get(field) for field in POLICY_FIELDS},
                "name": doc.name,
                "status": "Draft",
                "policy_version": version,
            }
        )
    except Exception:
        frappe.db.rollback(save_point=save_point)
        raise


def approve_location_measurement_policy(name: str) -> dict:
    name = _clean(name, "Location Measurement Policy", required=True)
    initial = _load_policy_row(name)
    project = initial["project"]
    boq_header = initial["boq_header"]
    boq_item = initial["boq_item"]
    stage = _stage_key(initial.get("boq_item_stage")) or None
    assert_policy_access(project, boq_header, "approve", name=name)

    save_point = f"lmp_approve_{frappe.generate_hash(length=8)}"
    frappe.db.savepoint(save_point)
    try:
        validate_policy_scope(project, boq_header, boq_item, stage, initial["measurement_mode"], locking=True)
        assert_policy_access(project, boq_header, "approve", name=name, locking=True)
        rows = _read_policies(boq_header, boq_item, stage, locking=True)
        current = next((row for row in rows if row.get("name") == name), None)
        if current is None:
            current = _load_policy_row(name, locking=True)
        if (
            current.get("project") != project
            or current.get("boq_header") != boq_header
            or current.get("boq_item") != boq_item
            or (_stage_key(current.get("boq_item_stage")) or None) != stage
        ):
            frappe.throw(
                _("Location Measurement Policy scope changed while locking."), frappe.ValidationError
            )
        if current.get("status") == "Active":
            return _policy_summary(current, already_applied=True)
        if current.get("status") == "Superseded":
            frappe.throw(
                _("A superseded Location Measurement Policy cannot be approved again."),
                frappe.ValidationError,
            )
        if current.get("status") != "Draft":
            frappe.throw(
                _("Only a Draft Location Measurement Policy can be approved."), frappe.ValidationError
            )
        locations.assert_new_location_work_allowed(project, boq_header, boq_item, stage, locking=True)
        validate_policy_scope(project, boq_header, boq_item, stage, current["measurement_mode"], locking=True)
        other_active = [row for row in rows if row.get("status") == "Active" and row.get("name") != name]
        if len(other_active) > 1:
            frappe.throw(
                _(
                    "Multiple active Location Measurement Policies exist for this scope. Reconcile before continuing."
                ),
                frappe.ValidationError,
            )
        new_mode = current.get("measurement_mode")
        has_movement = scope_has_accepted_movement(boq_header, boq_item, stage, locking=True)
        approved_history = any(row.get("status") in APPROVED_POLICY_STATUSES for row in rows)
        if has_movement:
            if not other_active:
                if approved_history:
                    frappe.throw(
                        _(
                            "A Location Measurement Policy was withdrawn for this scope after accepted movement exists. Recreating or changing it requires genuine cutover reconciliation, which is not available yet."
                        ),
                        frappe.ValidationError,
                    )
                if rules.scope_change_requires_reconciliation(None, new_mode, True):
                    frappe.throw(
                        _(
                            "Accepted legacy aggregate movement exists for this scope; approving a '{0}' policy requires genuine cutover reconciliation, which is not available yet. A cutover reference alone cannot shift the ledger."
                        ).format(new_mode),
                        frappe.ValidationError,
                    )
            else:
                old = other_active[0]
                old_mode = old.get("measurement_mode")
                if rules.scope_change_requires_reconciliation(old_mode, new_mode, True):
                    frappe.throw(
                        _(
                            "Changing measurement mode from '{0}' to '{1}' after accepted movement exists requires genuine cutover reconciliation, which is not available yet. A cutover reference alone cannot shift the ledger."
                        ).format(old_mode, new_mode),
                        frappe.ValidationError,
                    )
        superseded_name = None
        if other_active:
            old = other_active[0]
            with governed_policy_lifecycle("supersede", old["name"]):
                old_doc = frappe.get_doc(POLICY_DOCTYPE, old["name"])
                old_doc.status = "Superseded"
                old_doc.save(ignore_permissions=True)
            superseded_name = old["name"]

        stamp = str(now_datetime())
        with governed_policy_lifecycle("approve", name):
            doc = frappe.get_doc(POLICY_DOCTYPE, name)
            doc.status = "Active"
            doc.approved_by = frappe.session.user
            doc.approved_on = stamp
            doc.save(ignore_permissions=True)
        row = {field: doc.get(field) for field in POLICY_FIELDS}
        row["name"] = doc.name
        row["approved_on"] = stamp
        return _policy_summary(row, superseded=superseded_name)
    except Exception:
        frappe.db.rollback(save_point=save_point)
        raise


def withdraw_location_measurement_policy(name: str) -> dict:
    name = _clean(name, "Location Measurement Policy", required=True)
    initial = _load_policy_row(name)
    project = initial["project"]
    boq_header = initial["boq_header"]
    boq_item = initial["boq_item"]
    stage = _stage_key(initial.get("boq_item_stage")) or None
    assert_policy_access(project, boq_header, "withdraw", name=name)
    save_point = f"lmp_withdraw_{frappe.generate_hash(length=8)}"
    frappe.db.savepoint(save_point)
    try:
        # Acquire the canonical parent locks (Project/EBS/Locations/Item/Header/
        # Stages) before locking the policy rows so parent/header state is a
        # current read.
        _read_scope_facts(project, boq_header, boq_item, locking=True)
        _read_policies(boq_header, boq_item, stage, locking=True)
        current = _load_policy_row(name, locking=True)
        assert_policy_access(project, boq_header, "withdraw", name=name, locking=True)
        if (
            current.get("project") != project
            or current.get("boq_header") != boq_header
            or current.get("boq_item") != boq_item
            or (_stage_key(current.get("boq_item_stage")) or None) != stage
        ):
            frappe.throw(
                _("Location Measurement Policy scope changed while locking."), frappe.ValidationError
            )
        if current.get("status") == "Superseded":
            return _policy_summary(current, already_applied=True)
        if current.get("status") != "Active":
            frappe.throw(
                _("Only an Active Location Measurement Policy can be withdrawn."),
                frappe.ValidationError,
            )
        with governed_policy_lifecycle("withdraw", name):
            doc = frappe.get_doc(POLICY_DOCTYPE, name)
            doc.status = "Superseded"
            doc.save(ignore_permissions=True)
        row = {field: doc.get(field) for field in POLICY_FIELDS}
        row["name"] = doc.name
        return _policy_summary(row)
    except Exception:
        frappe.db.rollback(save_point=save_point)
        raise


def list_policies(project: str, boq_header: str, boq_item: str | None = None) -> list[dict]:
    assert_policy_access(project, boq_header, "read")
    filters = {"boq_header": boq_header}
    if boq_item:
        filters["boq_item"] = boq_item
    rows = frappe.get_all(
        POLICY_DOCTYPE,
        filters=filters,
        fields=list(POLICY_FIELDS),
        order_by="name asc",
        limit_page_length=0,
    )
    return [dict(row) for row in rows]
