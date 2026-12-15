"""FD-21 F2 shared model standards, unit exceptions and atomic revisions.

Responsibilities:

* ``approve_location_plan_standard`` freezes one shared model standard per
  ``(boq_header, boq_item, boq_item_stage)`` after proving the exact 2dp
  invariant that the applicable unit plans equal the aggregate BOQ Item / Stage
  target (``E01``/``T04``). The approved standard is immutable; a later approval
  supersedes it and both revisions remain readable.
* ``resolve_unit_effective_plan`` resolves standard + applied signed unit
  deltas as of a measurement date (history as of date), honouring the explicit
  applicable roster and unit active windows.
* ``apply_location_unit_exception`` runs one canonical lock-ordered transaction
  (``FD-21 §3.4``): zero-net redistributions write no aggregate revision; non
  zero contractual scope changes link a native ``BOQ Quantity Revision`` and,
  when staged, a ``Stage Plan Revision`` atomically. Retries are idempotent on
  the persisted payload digest; changed payloads are refused; deductive lines
  below accepted/certified work stop for reconciliation (``Q03``,
  ``FD21-REV-06``, ``T06``).

F3/F4-only dependencies (deliberately absent in F2, never invented here):

* per-unit accepted quantities require ``Progress Measurement Line.
  project_location`` (F3);
* per-unit certified quantities require a frozen ``IPC Measurement Snapshot``
  villa link (F4);
* when those sources are unavailable and the aggregate stage/item already has
  measured or certified work, deductive exceptions fail closed pending
  reconciliation instead of auto-dividing the legacy aggregate.

The service never mutates a legacy aggregate by guesswork and never edits an
approved standard or applied exception in place.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import cint, now_datetime, nowdate

from construction.services import location_plan_rules as rules
from construction.services import project_location_access as access
from construction.services import project_locations as locations
from construction.services.boq_transactions import current_boq_sql
from construction.services.feature_flags import is_enabled

PLAN_DOCTYPE = "Location Plan Standard"
PLAN_UNIT_DOCTYPE = "Location Plan Standard Unit"
EXCEPTION_DOCTYPE = "Location Unit Exception"
EXCEPTION_LINE_DOCTYPE = "Location Unit Exception Line"

_LIFECYCLE_GUARD: ContextVar[dict | None] = ContextVar("fd21_plan_lifecycle_guard", default=None)

UNIT_FIELDS = (
    "name",
    "project",
    "boq_header",
    "location_code",
    "actual_villa_no",
    "title_en",
    "title_ar",
    "status",
    "effective_from",
    "effective_to",
)


def is_governed_lifecycle(doctype: str, name: str | None = None, action: str | None = None) -> bool:
    guard = _LIFECYCLE_GUARD.get()
    if not guard or guard.get("doctype") != doctype:
        return False
    if name and guard.get("name") != name:
        return False
    if action and guard.get("action") != action:
        return False
    return True


@contextmanager
def governed_lifecycle(doctype: str, name: str, action: str):
    token = _LIFECYCLE_GUARD.set({"doctype": doctype, "name": name, "action": action})
    try:
        yield
    finally:
        _LIFECYCLE_GUARD.reset(token)


def _rule_error(exc: rules.PlanRuleError):
    frappe.throw(_(exc.message), frappe.ValidationError)


def _clean(value, field: str, *, required: bool = False) -> str:
    text = "" if value is None else str(value).strip()
    if not text and required:
        frappe.throw(_("{0} is required.").format(_(field)), frappe.ValidationError)
    if len(text) > 1000:
        frappe.throw(_("{0} is too long.").format(_(field)), frappe.ValidationError)
    return text


def _row_get(row, field: str, default=None):
    return row.get(field, default)


def _row_set(row, field: str, value) -> None:
    if isinstance(row, dict):
        row[field] = value
    else:
        row.set(field, value)


def _stage_key(value) -> str:
    return str(value or "").strip()


def _as_of(value) -> str:
    text = str(value or "").strip()[:10]
    if not text:
        return str(nowdate())[:10]
    try:
        return rules.canonical_date(text, "As Of Date")
    except rules.PlanRuleError as exc:
        _rule_error(exc)


def _scope_roles() -> set[str]:
    return set(frappe.get_roles(frappe.session.user))


def assert_plan_read_authority(project: str, boq_header: str) -> None:
    if not project or not boq_header:
        frappe.throw(_("Project and BOQ Header are required."), frappe.ValidationError)
    if frappe.session.user == "Administrator":
        return
    if not _scope_roles() & rules.PLAN_READ_ROLES:
        frappe.throw(_("Not permitted."), frappe.PermissionError)
    if not access.resolve_location_access(project, boq_header, "read")["allowed"]:
        frappe.throw(_("Not permitted."), frappe.PermissionError)


def assert_plan_write_authority(
    project: str,
    boq_header: str,
    *,
    name: str | None = None,
    doctype: str = PLAN_DOCTYPE,
    ptype: str = "write",
    require_revision_authority: bool = False,
    locking: bool = False,
) -> None:
    """Resolve the FD-21 plan authority boundary on the server.

    Approvals require one of the FD-21 Commercial/Contracts or planning roles,
    the parent BOQ Header scope and the DocType permission. Contractual scope
    changes additionally require the native revision authority so the legacy
    ``Stage Plan Revision`` / ``BOQ Quantity Revision`` gates are never
    weakened by this service.
    """
    if not project or not boq_header:
        frappe.throw(_("Project and BOQ Header are required."), frappe.ValidationError)
    user = frappe.session.user
    if user == "Administrator":
        return
    roles = _scope_roles()
    if not roles & rules.PLAN_APPROVE_ROLES:
        frappe.throw(
            _("Only Commercial/Contracts, Project Manager or Construction Owner may govern location plans."),
            frappe.PermissionError,
        )
    if require_revision_authority and not roles & rules.REVISION_AUTHORITY_ROLES:
        frappe.throw(
            _(
                "A contractual scope change reuses the existing BOQ revision authority; "
                "Project Manager or Construction Owner approval is required."
            ),
            frappe.PermissionError,
        )
    if name:
        frappe.has_permission(doctype, ptype, doc=name, throw=True)
    elif ptype in ("create", "write"):
        frappe.has_permission(doctype, "create", throw=True)
    # The resolver's villa role matrix is scoped to F1 roster writes; FD-21 F2
    # approval authority is the explicit role set above plus the DocType
    # permission and the parent BOQ Header/scope read boundary. Standard and
    # exception documents list units, so they require full-header visibility.
    decision = access.resolve_location_access(project, boq_header, "read", user, locking=locking)
    if not decision.get("allowed") or not decision.get("full_header"):
        frappe.throw(_("Not permitted."), frappe.PermissionError)


def assert_plan_full_header_access(project: str, boq_header: str, user: str | None = None) -> None:
    """Require full-header read scope before exposing plan/exception unit lists."""
    if not project or not boq_header:
        frappe.throw(_("Project and BOQ Header are required."), frappe.ValidationError)
    user = user or frappe.session.user
    if user == "Administrator":
        return
    if not _scope_roles() & rules.PLAN_READ_ROLES:
        frappe.throw(_("Not permitted."), frappe.PermissionError)
    decision = access.resolve_location_access(project, boq_header, "read", user)
    if not decision.get("allowed") or not decision.get("full_header"):
        frappe.throw(_("Not permitted."), frappe.PermissionError)


# ---------------------------------------------------------------------------
# Read helpers
# ---------------------------------------------------------------------------


def _read_locations(project: str, *, locking: bool = False) -> list[dict]:
    if locking:
        rows = current_boq_sql(
            "SELECT `name`, `project`, `boq_header`, `location_code`, `actual_villa_no`, "
            "`title_en`, `title_ar`, `status`, `effective_from`, `effective_to` "
            "FROM `tabProject Location` WHERE `project` = %s ORDER BY `name` ASC FOR UPDATE",
            (project,),
            as_dict=True,
        )
        return [dict(row) for row in rows]
    return [
        dict(row)
        for row in frappe.get_all(
            "Project Location",
            filters={"project": project},
            fields=list(UNIT_FIELDS),
            order_by="name asc",
            limit_page_length=0,
        )
    ]


def _read_header(boq_header: str, *, locking: bool = False) -> dict:
    fields = ["name", "project", "status", "physical_unit_roster_enabled"]
    if locking:
        rows = current_boq_sql(
            "SELECT `name`, `project`, `status`, `physical_unit_roster_enabled` "
            "FROM `tabBOQ Header` WHERE `name` = %s FOR UPDATE WAIT 5",
            (boq_header,),
            as_dict=True,
        )
        if not rows:
            frappe.throw(_("BOQ Header {0} does not exist.").format(boq_header), frappe.DoesNotExistError)
        return dict(rows[0])
    row = frappe.db.get_value("BOQ Header", boq_header, fields, as_dict=True)
    if not row:
        frappe.throw(_("BOQ Header {0} does not exist.").format(boq_header), frappe.DoesNotExistError)
    return dict(row)


def _read_item(boq_item: str, *, locking: bool = False) -> dict:
    fields = [
        "name",
        "boq_header",
        "unit",
        "quantity",
        "original_qty",
        "quantity_executed",
        "quantity_certified",
        "current_revised_qty",
        "has_stages",
    ]
    if locking:
        rows = current_boq_sql(
            "SELECT `name`, `boq_header`, `unit`, `quantity`, `original_qty`, `quantity_executed`, "
            "`quantity_certified`, `current_revised_qty`, `has_stages` "
            "FROM `tabBOQ Item` WHERE `name` = %s FOR UPDATE WAIT 5",
            (boq_item,),
            as_dict=True,
        )
        if not rows:
            frappe.throw(_("BOQ Item {0} does not exist.").format(boq_item), frappe.DoesNotExistError)
        return dict(rows[0])
    row = frappe.db.get_value("BOQ Item", boq_item, fields, as_dict=True)
    if not row:
        frappe.throw(_("BOQ Item {0} does not exist.").format(boq_item), frappe.DoesNotExistError)
    return dict(row)


def _read_stages(boq_item: str, *, locking: bool = False) -> list[dict]:
    has_plan_status = frappe.db.has_column("BOQ Item Stage", "stage_plan_status")
    fields = [
        "name",
        "boq_item",
        "boq_header",
        "stage_code",
        "stage_name",
        "planned_qty",
        "measured_executed_qty",
        "certified_qty",
        "stage_status",
        "execution_node",
        "plan_effective_date",
    ]
    if has_plan_status:
        fields.insert(8, "stage_plan_status")
    if locking:
        plan_expr = "`stage_plan_status`" if has_plan_status else "'Active'"
        rows = current_boq_sql(
            f"SELECT `name`, `boq_item`, `boq_header`, `stage_code`, `stage_name`, `planned_qty`, "
            f"`measured_executed_qty`, `certified_qty`, {plan_expr} AS `stage_plan_status`, "
            f"`stage_status`, `execution_node`, `plan_effective_date` "
            f"FROM `tabBOQ Item Stage` WHERE `boq_item` = %s ORDER BY `name` ASC FOR UPDATE",
            (boq_item,),
            as_dict=True,
        )
        return [dict(row) for row in rows]
    rows = [
        dict(row)
        for row in frappe.get_all(
            "BOQ Item Stage",
            filters={"boq_item": boq_item},
            fields=fields,
            order_by="name asc",
            limit_page_length=0,
        )
    ]
    for row in rows:
        row.setdefault("stage_plan_status", "Active")
    return rows


def _active_stages(stages: list[dict]) -> list[dict]:
    return [row for row in stages if (row.get("stage_plan_status") or "Active") != "Omitted / Closed"]


def _read_standards(boq_header: str, boq_item: str, *, locking: bool = False) -> list[dict]:
    fields = [
        "name",
        "project",
        "boq_header",
        "boq_item",
        "boq_item_stage",
        "uom",
        "standard_qty_per_unit",
        "roster_mode",
        "effective_date",
        "revision_no",
        "status",
        "approved_by",
        "approved_on",
    ]
    if locking:
        rows = current_boq_sql(
            "SELECT `name`, `project`, `boq_header`, `boq_item`, `boq_item_stage`, `uom`, "
            "`standard_qty_per_unit`, `roster_mode`, `effective_date`, `revision_no`, `status`, "
            "`approved_by`, `approved_on` "
            "FROM `tabLocation Plan Standard` WHERE `boq_item` = %s ORDER BY `name` ASC FOR UPDATE",
            (boq_item,),
            as_dict=True,
        )
        return [dict(row) for row in rows]
    return [
        dict(row)
        for row in frappe.get_all(
            PLAN_DOCTYPE,
            filters={"boq_item": boq_item},
            fields=fields,
            order_by="name asc",
            limit_page_length=0,
        )
    ]


def _read_standard_units(standard: str, *, locking: bool = False) -> list[dict]:
    if locking:
        rows = current_boq_sql(
            "SELECT `project_location`, `included` FROM `tabLocation Plan Standard Unit` "
            "WHERE `parent` = %s AND `parenttype` = %s ORDER BY `idx` ASC FOR UPDATE",
            (standard, PLAN_DOCTYPE),
            as_dict=True,
        )
        return [dict(row) for row in rows]
    return [
        dict(row)
        for row in frappe.get_all(
            PLAN_UNIT_DOCTYPE,
            filters={"parent": standard, "parenttype": PLAN_DOCTYPE},
            fields=["project_location", "included"],
            order_by="idx asc",
            limit_page_length=0,
        )
    ]


def _read_applied_exceptions(
    boq_header: str,
    boq_item: str,
    stage: str | None,
    as_of: str,
    *,
    locking: bool = False,
    exclude_name: str | None = None,
) -> list[dict]:
    fields = [
        "name",
        "boq_header",
        "boq_item",
        "boq_item_stage",
        "exception_type",
        "effective_date",
        "status",
    ]
    if locking:
        rows = current_boq_sql(
            "SELECT `name`, `boq_header`, `boq_item`, `boq_item_stage`, `exception_type`, "
            "`effective_date`, `status` FROM `tabLocation Unit Exception` "
            "WHERE `boq_item` = %s ORDER BY `name` ASC FOR UPDATE",
            (boq_item,),
            as_dict=True,
        )
        candidates = [dict(row) for row in rows]
    else:
        candidates = [
            dict(row)
            for row in frappe.get_all(
                EXCEPTION_DOCTYPE,
                filters={"boq_item": boq_item},
                fields=fields,
                order_by="name asc",
                limit_page_length=0,
            )
        ]
    result = []
    for row in candidates:
        if exclude_name and row.get("name") == exclude_name:
            continue
        if row.get("status") != "Applied":
            continue
        if str(row.get("boq_header") or "") != boq_header:
            continue
        if _stage_key(row.get("boq_item_stage")) != _stage_key(stage):
            continue
        if str(row.get("effective_date") or "")[:10] > as_of:
            continue
        result.append(row)
    return result


def _read_exception_lines(exception: str, *, locking: bool = False) -> list[dict]:
    fields = [
        "name",
        "project_location",
        "prior_effective_qty",
        "delta_qty",
        "revised_effective_qty",
        "accepted_qty_snapshot",
        "certified_qty_snapshot",
    ]
    if locking:
        rows = current_boq_sql(
            "SELECT `name`, `project_location`, `prior_effective_qty`, `delta_qty`, "
            "`revised_effective_qty`, `accepted_qty_snapshot`, `certified_qty_snapshot` "
            "FROM `tabLocation Unit Exception Line` WHERE `parent` = %s "
            "AND `parenttype` = %s ORDER BY `idx` ASC FOR UPDATE",
            (exception, EXCEPTION_DOCTYPE),
            as_dict=True,
        )
        return [dict(row) for row in rows]
    return [
        dict(row)
        for row in frappe.get_all(
            EXCEPTION_LINE_DOCTYPE,
            filters={"parent": exception, "parenttype": EXCEPTION_DOCTYPE},
            fields=fields,
            order_by="idx asc",
            limit_page_length=0,
        )
    ]


def _standard_effective_on(standards: list[dict], stage: str | None, as_of: str) -> dict | None:
    """Resolve effective-dated standard history as of ``as_of``.

    Superseded rows remain effective history for dates before their replacement;
    an approved future revision is invisible to earlier dates. Draft rows never
    resolve. Ties on the same effective date use revision number/name.
    """
    matches = [
        row
        for row in standards
        if row.get("status") in ("Approved", "Superseded")
        and _stage_key(row.get("boq_item_stage")) == _stage_key(stage)
        and str(row.get("effective_date") or "")[:10] <= as_of
    ]
    if not matches:
        return None

    def key(row):
        return (
            str(row.get("effective_date") or "")[:10],
            cint(row.get("revision_no")),
            row.get("name") or "",
        )

    return sorted(matches, key=key)[-1]


def _latest_standard_effective_date(
    standards: list[dict], stage: str | None, *, exclude_name: str | None = None
) -> str | None:
    dates = [
        str(row.get("effective_date") or "")[:10]
        for row in standards
        if row.get("name") != exclude_name
        and row.get("status") in ("Approved", "Superseded")
        and _stage_key(row.get("boq_item_stage")) == _stage_key(stage)
        and str(row.get("effective_date") or "")[:10]
    ]
    return max(dates) if dates else None


def _latest_applied_exception_date(
    boq_header: str,
    boq_item: str,
    stage: str | None,
    *,
    locking: bool = False,
    exclude_name: str | None = None,
) -> str | None:
    rows = _read_applied_exceptions(
        boq_header,
        boq_item,
        stage,
        "9999-12-31",
        locking=locking,
        exclude_name=exclude_name,
    )
    dates = [str(row.get("effective_date") or "")[:10] for row in rows if row.get("effective_date")]
    return max(dates) if dates else None


def _assert_standard_effective_not_backdated(
    effective_date: str,
    standards: list[dict],
    *,
    boq_header: str,
    boq_item: str,
    stage: str | None,
    exclude_name: str | None = None,
    locking: bool = False,
) -> None:
    latest_standard = _latest_standard_effective_date(standards, stage, exclude_name=exclude_name)
    latest_exception = _latest_applied_exception_date(
        boq_header,
        boq_item,
        stage,
        locking=locking,
        exclude_name=exclude_name,
    )
    for label, prior in (("standard revision", latest_standard), ("applied exception", latest_exception)):
        if prior and effective_date <= prior:
            frappe.throw(
                _(
                    "Backdating conflict: the new standard effective date {0} must be after the latest "
                    "effective {1} ({2})."
                ).format(effective_date, label, prior),
                frappe.ValidationError,
            )


def _assert_exception_effective_not_backdated(
    effective_date: str,
    standards: list[dict],
    *,
    boq_header: str,
    boq_item: str,
    stage: str | None,
    exclude_name: str | None = None,
    locking: bool = False,
) -> None:
    latest_standard = _latest_standard_effective_date(standards, stage)
    latest_exception = _latest_applied_exception_date(
        boq_header,
        boq_item,
        stage,
        locking=locking,
        exclude_name=exclude_name,
    )
    for label, prior in (("standard", latest_standard), ("applied exception", latest_exception)):
        if prior and effective_date < prior:
            frappe.throw(
                _(
                    "Backdating conflict: the exception effective date {0} cannot be before the latest "
                    "effective {1} ({2})."
                ).format(effective_date, label, prior),
                frappe.ValidationError,
            )


def _exception_deltas(exceptions: list[dict], location: str, *, locking: bool = False) -> list[dict]:
    rows = []
    for exception in exceptions:
        for line in _read_exception_lines(exception["name"], locking=locking):
            if line.get("project_location") != location:
                continue
            rows.append(
                {
                    "name": exception["name"],
                    "effective_date": exception.get("effective_date"),
                    "delta_qty": rules.format_2dp(line.get("delta_qty") or 0),
                }
            )
    return rows


def _applicable_roster(
    standard: dict,
    units: list[dict],
    *,
    as_of: str,
    for_write: bool,
    locking: bool = False,
) -> tuple[list[dict], set[str]]:
    roster_mode = standard.get("roster_mode") or "All Active Units"
    header = standard.get("boq_header")
    units = [unit for unit in units if not header or unit.get("boq_header") == header]
    child_rows = _read_standard_units(standard["name"], locking=locking)
    if roster_mode == "Explicit Roster":
        included = [row.get("project_location") for row in child_rows if cint(row.get("included"))]
        applicable = rules.roster_units(
            units,
            roster_mode=roster_mode,
            included_names=included,
            as_of_date=as_of,
            allow_inactive=not for_write,
        )
        return applicable, set(included or [])
    if standard.get("status") in ("Approved", "Superseded") and child_rows:
        # Approved standards freeze roster membership in child rows. Units added
        # after approval never silently join an existing standard; a new revision
        # is required to version the roster change. Active windows still govern
        # whether an already-frozen unit resolves for a given date.
        frozen_names = {row.get("project_location") for row in child_rows if row.get("project_location")}
        frozen_units = [unit for unit in units if unit.get("name") in frozen_names]
        applicable = rules.roster_units(
            frozen_units,
            roster_mode="All Active Units",
            as_of_date=as_of,
            allow_inactive=not for_write,
        )
        return applicable, frozen_names
    applicable = rules.roster_units(
        units,
        roster_mode="All Active Units",
        as_of_date=as_of,
        allow_inactive=not for_write,
    )
    return applicable, set()


def _aggregate_target(item: dict, stage: dict | None) -> Decimal:
    if stage is not None:
        return rules.database_2dp(stage.get("planned_qty") or 0, "BOQ Item Stage planned quantity")
    value = item.get("current_revised_qty")
    if value in (None, ""):
        value = item.get("quantity")
    return rules.database_2dp(value or 0, "BOQ Item quantity")


def _query_current_or_plain(query: str, values, *, locking: bool, as_dict: bool = True):
    if locking:
        return current_boq_sql(query + " FOR UPDATE", values, as_dict=as_dict)
    return frappe.db.sql(query, values, as_dict=as_dict)


def _read_native_quantity_revisions(boq_item: str, *, locking: bool = False) -> list[dict]:
    rows = _query_current_or_plain(
        "SELECT `name`, `boq_header`, `boq_item`, `status`, `scope_status`, `revision_type`, "
        "`previous_qty`, `revised_qty`, `effective_date`, `revision_date`, `approved_on`, "
        "`scope_approved_on`, `creation` FROM `tabBOQ Quantity Revision` "
        "WHERE `boq_item` = %s ORDER BY `name` ASC",
        (boq_item,),
        locking=locking,
    )
    return [dict(row) for row in rows]


def _read_native_stage_revision_lines(
    boq_item: str, stage: str | None, *, locking: bool = False
) -> list[dict]:
    if not stage:
        return []
    rows = _query_current_or_plain(
        "SELECT spr.`name` AS revision, spr.`plan_effective_date` AS effective_date, "
        "spr.`approved_on` AS approved_on, line.`action` AS action, "
        "line.`previous_planned_qty` AS previous_planned_qty, "
        "line.`new_planned_qty` AS new_planned_qty "
        "FROM `tabStage Plan Revision` spr "
        "INNER JOIN `tabStage Plan Revision Line` line ON line.`parent` = spr.`name` "
        "AND line.`parenttype` = 'Stage Plan Revision' "
        "WHERE spr.`boq_item` = %s AND spr.`status` = 'Applied' "
        "AND line.`boq_item_stage` = %s ORDER BY spr.`name` ASC",
        (boq_item, stage),
        locking=locking,
    )
    return [dict(row) for row in rows]


def _aggregate_target_as_of(item: dict, stage: dict | None, as_of: str, *, locking: bool = False) -> Decimal:
    """Resolve the aggregate item/stage target effective on ``as_of``.

    Native ``BOQ Quantity Revision`` and applied ``Stage Plan Revision`` history
    are authoritative. Before the first effective revision the baseline is the
    original contract quantity / the earliest stage revision's previous value,
    never today's mutated target.
    """
    if stage is not None:
        rows = _read_native_stage_revision_lines(item.get("name"), stage.get("name"), locking=locking)
        if rows:

            def order(row):
                return (
                    str(row.get("effective_date") or row.get("approved_on") or "")[:10],
                    str(row.get("approved_on") or ""),
                    str(row.get("revision") or ""),
                )

            ordered = sorted(rows, key=order)
            baseline = rules.database_2dp(
                ordered[0].get("previous_planned_qty") or 0, "Stage planned quantity"
            )
            state = baseline
            for row in ordered:
                effective = str(row.get("effective_date") or row.get("approved_on") or "")[:10]
                if effective and effective > as_of:
                    continue
                if (row.get("action") or "") == "Mark Omitted":
                    state = rules.ZERO
                else:
                    state = rules.database_2dp(row.get("new_planned_qty") or 0, "Stage planned quantity")
            return state.quantize(rules.TWO_PLACES)
        return rules.database_2dp(stage.get("planned_qty") or 0, "BOQ Item Stage planned quantity")

    revisions = _read_native_quantity_revisions(item.get("name"), locking=locking)
    non_baseline = [
        row
        for row in revisions
        if str(row.get("status") or "") != "Rejected"
        and (
            str(row.get("scope_status") or "") == "Scope Approved"
            or str(row.get("status") or "") == "Approved"
        )
        and str(row.get("revision_type") or "") != "Original Lock"
    ]

    def rev_key(row):
        return (
            str(row.get("effective_date") or row.get("revision_date") or "")[:10],
            str(row.get("scope_approved_on") or row.get("approved_on") or row.get("creation") or ""),
            str(row.get("name") or ""),
        )

    effective_rows = [
        row
        for row in non_baseline
        if str(row.get("effective_date") or row.get("revision_date") or "")[:10] <= as_of
    ]
    if effective_rows:
        winner = sorted(effective_rows, key=rev_key)[-1]
        return rules.database_2dp(winner.get("revised_qty") or 0, "BOQ Item quantity")

    baseline_rows = [
        row
        for row in revisions
        if str(row.get("status") or "") != "Rejected"
        and str(row.get("revision_type") or "") == "Original Lock"
    ]
    if baseline_rows:
        winner = sorted(
            baseline_rows,
            key=lambda row: (str(row.get("creation") or ""), str(row.get("name") or "")),
        )[-1]
        return rules.database_2dp(winner.get("revised_qty") or 0, "BOQ Item quantity")
    if non_baseline:
        baseline = item.get("original_qty")
        if baseline in (None, ""):
            baseline = item.get("quantity")
        return rules.database_2dp(baseline or 0, "BOQ Item quantity")
    value = item.get("current_revised_qty")
    if value in (None, ""):
        value = item.get("quantity")
    return rules.database_2dp(value or 0, "BOQ Item quantity")


def _ensure_stage_belongs(item: dict, stage: str | None, stages: list[dict]) -> dict | None:
    if not stage:
        return None
    for row in stages:
        if row.get("name") == stage:
            if row.get("boq_item") != item.get("name"):
                frappe.throw(
                    _("BOQ Item Stage does not belong to the selected BOQ Item."),
                    frappe.ValidationError,
                )
            return row
    frappe.throw(_("BOQ Item Stage {0} does not exist.").format(stage), frappe.DoesNotExistError)


def _standard_units_map(units: list[dict]) -> dict:
    return {row.get("name"): row for row in units}


def _calculate_standard_plans(
    *,
    standard_row: dict,
    units: list[dict],
    item: dict,
    stage: dict | None,
    as_of: str,
    locking: bool = False,
) -> dict:
    standard_qty = rules.decimal_2dp(
        standard_row.get("standard_qty_per_unit"), "Standard Qty Per Unit", allow_negative=False
    )
    applicable, included = _applicable_roster(
        standard_row, units, as_of=as_of, for_write=True, locking=locking
    )
    exceptions = _read_applied_exceptions(
        standard_row["boq_header"],
        item["name"],
        _stage_key(standard_row.get("boq_item_stage")),
        as_of,
        locking=locking,
    )
    plans = []
    for unit in applicable:
        deltas = [row["delta_qty"] for row in _exception_deltas(exceptions, unit["name"], locking=locking)]
        plans.append(
            {
                "project_location": unit["name"],
                "location_code": unit.get("location_code"),
                "standard_qty": rules.format_2dp(standard_qty),
                "exception_qty": rules.format_2dp(rules.sum_2dp(deltas)),
                "effective_qty": rules.format_2dp(rules.standard_effective_qty(standard_qty, deltas)),
            }
        )
    aggregate = _aggregate_target_as_of(item, stage, as_of, locking=locking)
    variance = rules.invariant_variance([row["effective_qty"] for row in plans], aggregate)
    return {
        "standard_qty": rules.format_2dp(standard_qty),
        "applicable_units": plans,
        "included_names": included,
        "aggregate_qty": rules.format_2dp(aggregate),
        "total_qty": rules.format_2dp(rules.plan_total([row["effective_qty"] for row in plans])),
        "variance_qty": rules.format_2dp(variance),
        "balanced": variance == rules.ZERO,
    }


def _accepted_floor_context(
    boq_item: str,
    boq_item_stage: str | None,
    *,
    allowed_locations=None,
    locking: bool = False,
) -> dict:
    """Load accepted per-unit deltas only when the facts are complete.

    ``Progress Measurement Line.period_qty_delta`` is the actual accepted movement
    per dated sheet; summing ``resulting_cumulative_qty`` double-counts history.
    Missing source columns, legacy/mixed unallocated lines, unknown units,
    non-2dp values, or query failures all mark the context unavailable so
    deductive guards fail closed instead of guessing.
    """
    context = {
        "available": False,
        "reason": "source_unavailable",
        "by_location": {},
        "total": rules.ZERO,
        "has_rows": False,
        "error": None,
    }
    try:
        if (
            not frappe.db.table_exists("Progress Measurement Line")
            or not frappe.db.has_column("Progress Measurement Line", "project_location")
            or not frappe.db.has_column("Progress Measurement Line", "period_qty_delta")
        ):
            return context
        query = (
            "SELECT line.`name` AS name, line.`period_qty_delta` AS period_qty_delta, "
            "line.`project_location` AS project_location "
            "FROM `tabProgress Measurement Line` line "
            "INNER JOIN `tabProgress Measurement` pm ON pm.`name` = line.`parent` "
            "WHERE line.`parenttype` = 'Progress Measurement' AND line.`boq_item` = %s "
            "AND COALESCE(line.`boq_item_stage`, '') = %s AND pm.`status` = 'Accepted' "
            "ORDER BY line.`name` ASC"
        )
        rows = _query_current_or_plain(
            query,
            (boq_item, _stage_key(boq_item_stage)),
            locking=locking,
        )
        context["has_rows"] = bool(rows)
        if not rows:
            context["available"] = True
            context["reason"] = "ok"
            return context
        allowed = None if allowed_locations is None else {str(name) for name in allowed_locations if name}
        by_location: dict[str, Decimal] = {}
        total = rules.ZERO
        for row in rows:
            location = str(row.get("project_location") or "").strip()
            if not location or (allowed is not None and location not in allowed):
                context["reason"] = "unallocated_or_mixed"
                return context
            delta = rules.database_2dp(row.get("period_qty_delta") or 0, "Accepted period delta")
            by_location[location] = (by_location.get(location, rules.ZERO) + delta).quantize(rules.TWO_PLACES)
            total = (total + delta).quantize(rules.TWO_PLACES)
        context.update(available=True, reason="ok", by_location=by_location, total=total)
        return context
    except Exception as exc:  # unknown floors must stop deductions, never default to zero
        frappe.log_error(
            title="FD-21 unit floor resolution failed",
            message=f"{boq_item}/{boq_item_stage}: {type(exc).__name__}: {exc}",
        )
        context["error"] = f"{type(exc).__name__}: {exc}"
        return context


def _unit_floor_facts(
    boq_item: str,
    boq_item_stage: str | None,
    location: str,
    *,
    allowed_locations=None,
    locking: bool = False,
    accepted_context: dict | None = None,
) -> dict:
    """Resolve per-unit accepted/certified floors without inventing facts.

    Accepted data comes only from fully attributed ``period_qty_delta`` rows on
    accepted measurement sheets. No reliable per-unit certification source
    exists in the current schema (IPC snapshot ``cum_accepted_qty`` is accepted
    measurement evidence, not per-unit certified quantity), so certified floors
    are explicitly unavailable and aggregate certified exposure fails closed.
    """
    context = accepted_context or _accepted_floor_context(
        boq_item,
        boq_item_stage,
        allowed_locations=allowed_locations,
        locking=locking,
    )
    if context.get("error"):
        return {
            "accepted_qty": None,
            "certified_qty": None,
            "accepted_available": False,
            "certified_available": False,
            "error": context["error"],
            "accepted_context": context,
        }
    accepted = context["by_location"].get(location, rules.ZERO) if context.get("available") else None
    return {
        "accepted_qty": accepted,
        "certified_qty": None,
        "accepted_available": bool(context.get("available")),
        "certified_available": False,
        "error": None,
        "accepted_context": context,
    }


# ---------------------------------------------------------------------------
# Public read API
# ---------------------------------------------------------------------------


def resolve_unit_effective_plan(
    boq_header: str,
    boq_item: str,
    boq_item_stage: str | None,
    project_location: str,
    as_of_date=None,
    *,
    locking: bool = False,
) -> dict:
    """Return the effective plan for one unit as of a measurement date.

    ``locking=True`` uses current locking reads after the caller has acquired
    the canonical locks (F3 acceptance stale-plan recheck).
    """
    as_of = _as_of(as_of_date)
    item = _read_item(boq_item, locking=locking)
    if item.get("boq_header") != boq_header:
        frappe.throw(_("BOQ Item does not belong to the selected BOQ Header."), frappe.ValidationError)
    header = _read_header(boq_header, locking=locking)
    assert_plan_read_authority(header.get("project"), boq_header)
    stages = _read_stages(boq_item, locking=locking)
    stage = _ensure_stage_belongs(item, _stage_key(boq_item_stage) or None, stages)
    visible = access.visible_location_names(frappe.session.user, header.get("project"), boq_header)
    if visible is not None and project_location not in visible:
        # Check the visible boundary before existence so a restricted caller
        # cannot distinguish a hidden unit from a missing identifier.
        frappe.throw(_("Not permitted."), frappe.PermissionError)
    if locking:
        unit_rows = current_boq_sql(
            "SELECT `name`, `project`, `boq_header`, `location_code`, `actual_villa_no`, "
            "`title_en`, `title_ar`, `status`, `effective_from`, `effective_to` "
            "FROM `tabProject Location` WHERE `name` = %s FOR UPDATE",
            (project_location,),
            as_dict=True,
        )
        unit = dict(unit_rows[0]) if unit_rows else None
    else:
        unit = frappe.db.get_value("Project Location", project_location, list(UNIT_FIELDS), as_dict=True)
    if not unit:
        frappe.throw(
            _("Project Location {0} does not exist.").format(project_location), frappe.DoesNotExistError
        )
    if unit.get("project") != header.get("project") or unit.get("boq_header") != boq_header:
        frappe.throw(_("The selected unit belongs to a different BOQ Header/model."), frappe.ValidationError)
    standards = _read_standards(boq_header, boq_item, locking=locking)
    standard = _standard_effective_on(standards, _stage_key(boq_item_stage), as_of)
    base = {
        "project": header.get("project"),
        "boq_header": boq_header,
        "boq_item": boq_item,
        "boq_item_stage": _stage_key(boq_item_stage),
        "project_location": project_location,
        "as_of_date": as_of,
        "standard_name": standard.get("name") if standard else None,
        "standard_qty": "0.00",
        "exception_qty": "0.00",
        "effective_qty": "0.00",
        "applicable": False,
        "reason": "no_standard",
        "exceptions": [],
    }
    if not standard:
        return base
    units = _read_locations(header.get("project"), locking=locking)
    applicable, included = _applicable_roster(standard, units, as_of=as_of, for_write=False, locking=locking)
    applicable_names = {row.get("name") for row in applicable}
    if project_location not in applicable_names:
        reason = (
            "not_in_roster" if included and project_location not in included else "inactive_or_outside_window"
        )
        base["reason"] = reason
        return base
    exceptions = _read_applied_exceptions(
        boq_header, boq_item, _stage_key(boq_item_stage), as_of, locking=locking
    )
    deltas = _exception_deltas(exceptions, project_location, locking=locking)
    standard_qty = rules.decimal_2dp(
        standard.get("standard_qty_per_unit"), "Standard Qty Per Unit", allow_negative=False
    )
    effective = rules.standard_effective_qty(standard_qty, [row["delta_qty"] for row in deltas])
    base.update(
        {
            "standard_qty": rules.format_2dp(standard_qty),
            "exception_qty": rules.format_2dp(rules.sum_2dp([row["delta_qty"] for row in deltas])),
            "effective_qty": rules.format_2dp(effective),
            "applicable": True,
            "reason": "applicable",
            "exceptions": deltas,
        }
    )
    return base


def get_location_plan_summary(
    boq_header: str,
    boq_item: str,
    boq_item_stage: str | None,
    as_of_date=None,
) -> dict:
    """Return the model standard, visible unit plans and exact variance.

    A restricted caller receives only assigned villas and an explicit
    ``visible_subtotal`` marker; hidden identifiers never appear and a partial
    total is never presented as complete (``FD21-REV-03``).
    """
    as_of = _as_of(as_of_date)
    item = _read_item(boq_item)
    if item.get("boq_header") != boq_header:
        frappe.throw(_("BOQ Item does not belong to the selected BOQ Header."), frappe.ValidationError)
    header = _read_header(boq_header)
    project = header.get("project")
    assert_plan_read_authority(project, boq_header)
    stages = _read_stages(boq_item)
    stage = _ensure_stage_belongs(item, _stage_key(boq_item_stage) or None, stages)
    standards = _read_standards(boq_header, boq_item)
    standard = _standard_effective_on(standards, _stage_key(boq_item_stage), as_of)
    visible_names = access.visible_location_names(frappe.session.user, project, boq_header)
    restricted = visible_names is not None
    units = _read_locations(project)
    aggregate = _aggregate_target_as_of(item, stage, as_of)
    if not standard:
        result = {
            "project": project,
            "boq_header": boq_header,
            "boq_item": boq_item,
            "boq_item_stage": _stage_key(boq_item_stage),
            "as_of_date": as_of,
            "standard_name": None,
            "standard_qty": "0.00",
            "roster_mode": None,
            "units": [],
            "total_qty": "0.00",
            "aggregate_qty": rules.format_2dp(aggregate),
            "variance_qty": rules.format_2dp(-aggregate),
            "balanced": False,
            "visible_subtotal": restricted,
            "complete": False,
            "reason": "no_standard",
        }
        if restricted:
            result.update({"aggregate_qty": None, "variance_qty": None, "balanced": None})
        return result
    applicable, _included = _applicable_roster(standard, units, as_of=as_of, for_write=False)
    exceptions = _read_applied_exceptions(boq_header, boq_item, _stage_key(boq_item_stage), as_of)
    standard_qty = rules.decimal_2dp(
        standard.get("standard_qty_per_unit"), "Standard Qty Per Unit", allow_negative=False
    )
    rows = []
    for unit in applicable:
        if restricted and unit.get("name") not in visible_names:
            continue
        deltas = _exception_deltas(exceptions, unit.get("name"))
        rows.append(
            {
                "project_location": unit.get("name"),
                "location_code": unit.get("location_code"),
                "actual_villa_no": unit.get("actual_villa_no"),
                "title_en": unit.get("title_en"),
                "title_ar": unit.get("title_ar"),
                "standard_qty": rules.format_2dp(standard_qty),
                "exception_qty": rules.format_2dp(rules.sum_2dp([row["delta_qty"] for row in deltas])),
                "effective_qty": rules.format_2dp(
                    rules.standard_effective_qty(standard_qty, [row["delta_qty"] for row in deltas])
                ),
                "exceptions": deltas,
            }
        )
    total = rules.plan_total([row["effective_qty"] for row in rows])
    variance = (total - aggregate).quantize(rules.TWO_PLACES)
    result = {
        "project": project,
        "boq_header": boq_header,
        "boq_item": boq_item,
        "boq_item_stage": _stage_key(boq_item_stage),
        "as_of_date": as_of,
        "standard_name": standard.get("name"),
        "standard_qty": rules.format_2dp(standard_qty),
        "roster_mode": standard.get("roster_mode") or "All Active Units",
        "units": rows,
        "total_qty": rules.format_2dp(total),
        "aggregate_qty": rules.format_2dp(aggregate),
        "variance_qty": rules.format_2dp(variance),
        "balanced": variance == rules.ZERO,
        "visible_subtotal": restricted,
        "complete": not restricted,
        "reason": "visible_subtotal" if restricted else "complete",
    }
    if restricted:
        # F1-R02: partial users never receive full-header aggregate facts or a
        # balance/variance computed against the hidden roster.
        result.update({"aggregate_qty": None, "variance_qty": None, "balanced": None})
    return result


# ---------------------------------------------------------------------------
# Canonical locking
# ---------------------------------------------------------------------------


def _lock_context(project: str, boq_item: str, boq_header: str) -> dict:
    """Acquire the F2 subset of the ``FD-21 §3.4`` lock order.

    Project -> execution nodes -> locations -> item -> header -> distribution
    lock -> quantity revisions -> stages. Plan/exception rows are locked by
    their own callers afterwards. Every returned fact comes from a locking read
    so a concurrent change committed while waiting cannot be hidden by the
    transaction's older REPEATABLE READ snapshot.
    """
    project_rows = current_boq_sql(
        "SELECT `name`, `company`, `cost_center` FROM `tabProject` WHERE `name` = %s FOR UPDATE",
        (project,),
        as_dict=True,
    )
    if not project_rows:
        frappe.throw(_("Project {0} does not exist.").format(project), frappe.DoesNotExistError)
    # The nested native stage revision takes these locks before the item.
    # Take them in the same order even if the stage association changes while waiting.
    current_boq_sql(
        "SELECT name FROM `tabExecution Breakdown Node` WHERE project = %s ORDER BY name FOR UPDATE",
        (project,),
        as_dict=True,
    )
    locations = _read_locations(project, locking=True)
    item = _read_item(boq_item, locking=True)
    if item.get("boq_header") != boq_header:
        frappe.throw(_("BOQ Item does not belong to the selected BOQ Header."), frappe.ValidationError)
    header = _read_header(boq_header, locking=True)
    if header.get("project") != project:
        frappe.throw(_("BOQ Header does not belong to the selected Project."), frappe.ValidationError)
    if cint(item.get("has_stages")):
        from construction.services.boq_operational import _acquire_stage_distribution_lock

        _acquire_stage_distribution_lock(boq_item)
    revisions = _read_native_quantity_revisions(boq_item, locking=True)
    stages = _read_stages(boq_item, locking=True)
    return {
        "project": dict(project_rows[0]),
        "locations": locations,
        "item": item,
        "header": header,
        "revisions": revisions,
        "stages": stages,
    }


def _lock_standard_row(name: str) -> dict:
    rows = current_boq_sql(
        "SELECT `name`, `project`, `boq_header`, `boq_item`, `boq_item_stage`, `status`, "
        "`effective_date`, `revision_no` FROM `tabLocation Plan Standard` "
        "WHERE `name` = %s FOR UPDATE",
        (name,),
        as_dict=True,
    )
    if not rows:
        frappe.throw(_("Location Plan Standard {0} does not exist.").format(name), frappe.DoesNotExistError)
    return dict(rows[0])


def _lock_exception_row(name: str) -> dict:
    rows = current_boq_sql(
        "SELECT `name`, `project`, `boq_header`, `boq_item`, `boq_item_stage`, `exception_type`, "
        "`effective_date`, `status`, `payload_digest`, `idempotency_key`, `net_delta_qty`, "
        "`linked_quantity_revision`, `linked_stage_plan_revision`, `approved_by`, `approved_on`, "
        "`applied_by`, `applied_on` FROM `tabLocation Unit Exception` WHERE `name` = %s FOR UPDATE",
        (name,),
        as_dict=True,
    )
    if not rows:
        frappe.throw(_("Location Unit Exception {0} does not exist.").format(name), frappe.DoesNotExistError)
    return dict(rows[0])


def _lock_standard_rows_for_key(boq_item: str, stage: str | None) -> list[dict]:
    rows = _read_standards("", boq_item, locking=True)
    return [row for row in rows if _stage_key(row.get("boq_item_stage")) == _stage_key(stage)]


def _assert_enabled(
    project: str,
    boq_header: str,
    boq_item: str | None = None,
    stage: str | None = None,
    *,
    locking: bool = False,
):
    return locations.assert_new_location_work_allowed(project, boq_header, boq_item, stage, locking=locking)


def _assert_locked_header(header: dict) -> None:
    if header.get("status") != "Locked":
        frappe.throw(
            _("Location plans and unit exceptions require a Locked BOQ Header."),
            frappe.ValidationError,
        )


def assert_unique_index_installed() -> None:
    if getattr(frappe.local, "_fd21_plan_key_index_checked", False):
        return
    rows = frappe.db.sql(
        "SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s "
        "AND CONSTRAINT_TYPE = 'UNIQUE' AND CONSTRAINT_NAME = %s",
        ("tabLocation Unit Exception", "uniq_location_unit_exception_idempotency_key"),
        as_dict=True,
    )
    if not rows:
        frappe.throw(
            _("The unit exception idempotency index is missing. Run migration before applying exceptions."),
            frappe.ValidationError,
        )
    frappe.local._fd21_plan_key_index_checked = True


# ---------------------------------------------------------------------------
# Location Plan Standard lifecycle
# ---------------------------------------------------------------------------


def claim_reference_markers(units, reason: str) -> None:
    for name in sorted({unit for unit in units if unit}):
        locations.mark_location_referenced(name, reason=reason)


def approve_location_plan_standard(name: str) -> dict:
    """Approve one Draft shared model standard after the exact 2dp invariant."""
    name = _clean(name, "Location Plan Standard", required=True)
    initial = frappe.db.get_value(
        PLAN_DOCTYPE,
        name,
        ["name", "project", "boq_header", "boq_item", "boq_item_stage", "status"],
        as_dict=True,
    )
    if not initial:
        frappe.throw(_("Location Plan Standard {0} does not exist.").format(name), frappe.DoesNotExistError)
    project = initial.get("project")
    header = initial.get("boq_header")
    item_name = initial.get("boq_item")
    stage_name = _stage_key(initial.get("boq_item_stage"))
    assert_plan_write_authority(project, header, name=name)
    access.clear_request_cache()
    locked = _lock_context(project, item_name, header)
    # Lock every shared standard row of this item before any exception row:
    # group 7 is name-sorted (LPS before LUE) for all governed writers.
    locked_standards = _read_standards(header, item_name, locking=True)
    plan_row = _lock_standard_row(name)
    access.clear_request_cache()
    assert_plan_write_authority(project, header, name=name, locking=True)
    plan = frappe.get_doc(PLAN_DOCTYPE, name, for_update=True)
    if plan_row.get("status") == "Approved":
        return {
            "name": name,
            "already_approved": True,
            "status": "Approved",
            "boq_header": header,
            "boq_item": item_name,
            "boq_item_stage": stage_name,
        }
    if plan_row.get("status") == "Superseded":
        frappe.throw(
            _("A superseded Location Plan Standard is immutable history and cannot be approved again."),
            frappe.ValidationError,
        )
    if (
        plan_row.get("project") != project
        or plan_row.get("boq_header") != header
        or plan_row.get("boq_item") != item_name
        or _stage_key(plan_row.get("boq_item_stage")) != stage_name
    ):
        frappe.throw(
            _("This plan changed while waiting for approval. Reload and retry."), frappe.ValidationError
        )
    _assert_locked_header(locked["header"])
    _assert_enabled(project, header, item_name, stage_name or None, locking=True)
    stage = _ensure_stage_belongs(locked["item"], stage_name or None, locked["stages"])
    if stage is None and _active_stages(locked["stages"]):
        frappe.throw(
            _("This BOQ Item is staged; approve the plan against a BOQ Item Stage."),
            frappe.ValidationError,
        )
    effective_date = str(plan.get("effective_date") or nowdate())[:10]
    _assert_standard_effective_not_backdated(
        effective_date,
        locked_standards,
        boq_header=header,
        boq_item=item_name,
        stage=stage_name,
        exclude_name=name,
        locking=True,
    )
    calculation_row = dict(plan_row)
    calculation_row["standard_qty_per_unit"] = plan.get("standard_qty_per_unit")
    calculation_row["roster_mode"] = plan.get("roster_mode") or "All Active Units"
    calculation = _calculate_standard_plans(
        standard_row=calculation_row,
        units=locked["locations"],
        item=locked["item"],
        stage=stage,
        as_of=effective_date,
        locking=True,
    )
    if not calculation["balanced"]:
        frappe.throw(
            _(
                "The applicable unit plans total {0} but the aggregate target is {1} "
                "(variance {2}). Reconcile before approving."
            ).format(calculation["total_qty"], calculation["aggregate_qty"], calculation["variance_qty"]),
            frappe.ValidationError,
        )

    savepoint = "fd21_plan_standard_approve"
    frappe.db.savepoint(savepoint)
    try:
        approved_on = now_datetime()
        with governed_lifecycle(PLAN_DOCTYPE, name, "approve"):
            plan = frappe.get_doc(PLAN_DOCTYPE, name, for_update=True)
            plan.standard_qty = rules.to_float(calculation["standard_qty"])
            plan.is_explicit_zero = 1 if rules.is_explicit_zero(calculation["standard_qty"]) else 0
            if (plan.get("roster_mode") or "All Active Units") != "Explicit Roster":
                # Freeze the resolved applicable roster at approval so later
                # roster additions/deactivation cannot mutate this standard.
                plan.set(
                    "applicable_units",
                    [
                        {"project_location": row["project_location"], "included": 1}
                        for row in calculation["applicable_units"]
                    ],
                )
            plan.status = "Approved"
            plan.approved_by = frappe.session.user
            plan.approved_on = approved_on
            plan.save(ignore_permissions=True)
        superseded = []
        for row in _lock_standard_rows_for_key(item_name, stage_name):
            if row.get("name") == name or row.get("status") != "Approved":
                continue
            with governed_lifecycle(PLAN_DOCTYPE, row["name"], "supersede"):
                frappe.db.set_value(PLAN_DOCTYPE, row["name"], "status", "Superseded", update_modified=False)
            superseded.append(row["name"])
        claim_reference_markers(
            [row["project_location"] for row in calculation["applicable_units"]],
            _("Approved on Location Plan Standard {0}").format(name),
        )
    except Exception:
        frappe.db.rollback(save_point=savepoint)
        raise
    return {
        "name": name,
        "already_approved": False,
        "status": "Approved",
        "boq_header": header,
        "boq_item": item_name,
        "boq_item_stage": stage_name,
        "standard_qty": calculation["standard_qty"],
        "applicable_units": calculation["applicable_units"],
        "aggregate_qty": calculation["aggregate_qty"],
        "total_qty": calculation["total_qty"],
        "variance_qty": calculation["variance_qty"],
        "superseded": superseded,
        "approved_by": plan.get("approved_by"),
        "approved_on": str(plan.get("approved_on")),
    }


def revise_location_plan_standard(name: str, *, effective_date=None) -> dict:
    """Create the next Draft revision of an approved shared standard."""
    from datetime import date, timedelta

    name = _clean(name, "Location Plan Standard", required=True)
    source = frappe.get_doc(PLAN_DOCTYPE, name)
    if source.status == "Draft":
        frappe.throw(_("Only an approved or superseded standard can be revised."), frappe.ValidationError)
    project = source.project
    header = source.boq_header
    item_name = source.boq_item
    stage_name = _stage_key(source.boq_item_stage)
    assert_plan_write_authority(project, header, name=name)
    if frappe.session.user != "Administrator":
        frappe.has_permission(PLAN_DOCTYPE, "create", throw=True)
    locked = _lock_context(project, item_name, header)
    existing = _read_standards(header, item_name, locking=True)
    source_row = _lock_standard_row(name)
    access.clear_request_cache()
    assert_plan_write_authority(project, header, name=name, locking=True)
    if source_row.get("status") == "Draft":
        frappe.throw(_("Only an approved or superseded standard can be revised."), frappe.ValidationError)
    if (
        source_row.get("project") != project
        or source_row.get("boq_header") != header
        or source_row.get("boq_item") != item_name
        or _stage_key(source_row.get("boq_item_stage")) != stage_name
    ):
        frappe.throw(
            _("This plan changed while waiting for revision. Reload and retry."), frappe.ValidationError
        )
    source = frappe.get_doc(PLAN_DOCTYPE, name, for_update=True)
    _assert_enabled(project, header, item_name, stage_name or None, locking=True)
    latest_standard = _latest_standard_effective_date(existing, stage_name, exclude_name=None)
    latest_exception = _latest_applied_exception_date(header, item_name, stage_name, locking=True)
    floor = max([value for value in (latest_standard, latest_exception) if value] or [])
    if effective_date in (None, ""):
        requested_date = str(nowdate())[:10]
        if floor and requested_date <= floor:
            requested_date = (date.fromisoformat(floor) + timedelta(days=1)).isoformat()
    else:
        requested_date = _as_of(effective_date)
        if floor and requested_date <= floor:
            frappe.throw(
                _(
                    "Backdating conflict: the new standard effective date {0} must be after the latest "
                    "effective history ({1})."
                ).format(requested_date, floor),
                frappe.ValidationError,
            )
    revision_no = (
        max(
            [cint(row.get("revision_no")) or 1 for row in existing]
            + [cint(source_row.get("revision_no")) or 1]
        )
        + 1
    )
    payload = {
        "doctype": PLAN_DOCTYPE,
        "project": project,
        "company": locked["project"].get("company"),
        "cost_center": locked["project"].get("cost_center"),
        "boq_header": header,
        "boq_item": item_name,
        "boq_item_stage": source_row.get("boq_item_stage"),
        "standard_qty_per_unit": source.get("standard_qty_per_unit"),
        "roster_mode": source.get("roster_mode") or "All Active Units",
        "effective_date": requested_date,
        "revision_no": revision_no,
        "status": "Draft",
    }
    new_doc = frappe.get_doc(payload)
    if payload["roster_mode"] == "Explicit Roster":
        for row in _read_standard_units(source_row.get("name") or name, locking=True):
            new_doc.append(
                "applicable_units",
                {
                    "project_location": row.get("project_location"),
                    "included": cint(row.get("included")),
                },
            )
    new_doc.insert(ignore_permissions=True)
    return {"name": new_doc.name, "revision_no": revision_no, "status": "Draft"}


# ---------------------------------------------------------------------------
# Location Unit Exception lifecycle
# ---------------------------------------------------------------------------


def create_location_unit_exception(
    *,
    project: str,
    boq_header: str,
    boq_item: str,
    boq_item_stage: str | None,
    exception_type: str,
    effective_date,
    reason: str,
    lines: list[dict],
    supporting_evidence: str | None = None,
) -> dict:
    """Create one Draft exception idempotently from a canonical payload."""
    project = _clean(project, "Project", required=True)
    boq_header = _clean(boq_header, "BOQ Header", required=True)
    boq_item = _clean(boq_item, "BOQ Item", required=True)
    if not isinstance(lines, list) or not lines:
        frappe.throw(_("At least one unit exception line is required."), frappe.ValidationError)
    if len(lines) > 1000:
        frappe.throw(_("Too many unit exception lines."), frappe.ValidationError)
    if exception_type not in rules.EXCEPTION_TYPES:
        frappe.throw(_("Invalid exception type."), frappe.ValidationError)
    canonical_lines = []
    for index, line in enumerate(lines, start=1):
        if not isinstance(line, dict):
            frappe.throw(_("Each exception line must be an object."), frappe.ValidationError)
        location = _clean(line.get("project_location"), "Project Location", required=True)
        try:
            delta = rules.assert_line_delta(line.get("delta_qty"))
        except rules.PlanRuleError as exc:
            _rule_error(exc)
        canonical_lines.append({"project_location": location, "delta_qty": rules.to_float(delta)})
    payload = {
        "project": project,
        "boq_header": boq_header,
        "boq_item": boq_item,
        "boq_item_stage": _stage_key(boq_item_stage),
        "exception_type": exception_type,
        "effective_date": _as_of(effective_date),
        "reason": _clean(reason, "Reason", required=True),
        "supporting_evidence": _clean(supporting_evidence, "Supporting Evidence"),
        "lines": canonical_lines,
    }
    assert_plan_write_authority(project, boq_header, doctype=EXCEPTION_DOCTYPE, ptype="create")
    header = _read_header(boq_header)
    if header.get("project") != project:
        frappe.throw(_("BOQ Header does not belong to the selected Project."), frappe.ValidationError)
    item = _read_item(boq_item)
    if item.get("boq_header") != boq_header:
        frappe.throw(_("BOQ Item does not belong to the selected BOQ Header."), frappe.ValidationError)
    seen_units = set()
    standards = _read_standards(boq_header, boq_item)
    standard = _standard_effective_on(standards, _stage_key(boq_item_stage), payload["effective_date"])
    if not standard:
        frappe.throw(
            _("An approved Location Plan Standard is required before applying a unit exception."),
            frappe.ValidationError,
        )
    _assert_exception_effective_not_backdated(
        payload["effective_date"],
        standards,
        boq_header=boq_header,
        boq_item=boq_item,
        stage=_stage_key(boq_item_stage),
    )
    project_units = _read_locations(project)
    applicable, _included = _applicable_roster(
        standard,
        project_units,
        as_of=payload["effective_date"],
        for_write=True,
    )
    applicable_names = {row.get("name") for row in applicable}
    for index, line in enumerate(canonical_lines, start=1):
        unit = frappe.db.get_value(
            "Project Location",
            line["project_location"],
            ["name", "project", "boq_header", "status"],
            as_dict=True,
        )
        if not unit:
            frappe.throw(
                _("Project Location {0} does not exist.").format(line["project_location"]),
                frappe.DoesNotExistError,
            )
        if unit.get("project") != project or unit.get("boq_header") != boq_header:
            frappe.throw(
                _("The selected unit belongs to a different BOQ Header/model."),
                frappe.ValidationError,
            )
        if unit.get("status") != "Active":
            frappe.throw(_("The selected unit is inactive."), frappe.ValidationError)
        if unit.get("name") not in applicable_names:
            frappe.throw(
                _("Unit {0} is not in the applicable roster for this plan standard.").format(
                    unit.get("name")
                ),
                frappe.ValidationError,
            )
        if unit.get("name") in seen_units:
            frappe.throw(
                _("Duplicate unit {0} in the exception lines.").format(unit.get("name")),
                frappe.ValidationError,
            )
        seen_units.add(unit.get("name"))
    _assert_enabled(project, boq_header, boq_item, _stage_key(boq_item_stage) or None)
    digest = rules.payload_digest(payload)
    key = rules.idempotency_key(payload)
    existing = frappe.db.exists(EXCEPTION_DOCTYPE, {"idempotency_key": key})
    if existing:
        stored = frappe.db.get_value(
            EXCEPTION_DOCTYPE, existing, ["name", "payload_digest", "status"], as_dict=True
        )
        if rules.changed_payload(stored.get("payload_digest") if stored else None, digest):
            frappe.throw(
                _("This idempotency key is already bound to a different payload. Create a new exception."),
                frappe.ValidationError,
            )
        return {"name": existing, "already_exists": True, "status": stored.get("status") if stored else None}
    doc = frappe.get_doc(
        {
            "doctype": EXCEPTION_DOCTYPE,
            "project": project,
            "company": _read_project_scope(project).get("company"),
            "cost_center": _read_project_scope(project).get("cost_center"),
            "boq_header": boq_header,
            "boq_item": boq_item,
            "boq_item_stage": _stage_key(boq_item_stage) or None,
            "exception_type": exception_type,
            "effective_date": payload["effective_date"],
            "reason": payload["reason"],
            "supporting_evidence": payload["supporting_evidence"] or None,
            "idempotency_key": key,
            "payload_digest": digest,
            "status": "Draft",
            "lines": canonical_lines,
        }
    )
    try:
        doc.insert()
    except Exception:
        # A concurrent exact retry may lose the idempotency-key race after the
        # pre-check; return the winner only when its canonical payload matches.
        existing = frappe.db.exists(EXCEPTION_DOCTYPE, {"idempotency_key": key})
        if not existing:
            raise
        stored = frappe.db.get_value(
            EXCEPTION_DOCTYPE, existing, ["name", "payload_digest", "status"], as_dict=True
        )
        if rules.changed_payload(stored.get("payload_digest") if stored else None, digest):
            frappe.throw(
                _("This idempotency key is already bound to a different payload. Create a new exception."),
                frappe.ValidationError,
            )
        return {"name": existing, "already_exists": True, "status": stored.get("status") if stored else None}
    return {"name": doc.name, "already_exists": False, "status": "Draft", "idempotency_key": key}


def _read_project_scope(project: str) -> dict:
    row = frappe.db.get_value("Project", project, ["company", "cost_center"], as_dict=True)
    return dict(row) if row else {}


def compute_exception_preview(doc) -> dict:
    """Recompute read-only snapshots for a Draft/Approved exception form.

    This is presentation/preview only: ``apply_location_unit_exception``
    recomputes everything again from locking reads and rejects a stale basis.
    Full-header access is required before any unit labels or snapshots are read.
    """
    project = doc.get("project")
    header = doc.get("boq_header")
    item_name = doc.get("boq_item")
    stage_name = _stage_key(doc.get("boq_item_stage"))
    assert_plan_full_header_access(project, header)
    header_row = _read_header(header)
    if header_row.get("project") != project:
        frappe.throw(_("BOQ Header does not belong to the selected Project."), frappe.ValidationError)
    item = _read_item(item_name)
    if item.get("boq_header") != header:
        frappe.throw(_("BOQ Item does not belong to the selected BOQ Header."), frappe.ValidationError)
    context = {
        "project": _read_project_scope(project),
        "locations": _read_locations(project),
        "item": item,
        "header": header_row,
        "stages": _read_stages(item_name),
    }
    _ensure_stage_belongs(item, stage_name or None, context["stages"])
    calculation = _recalculate_exception_lines(doc, context, locking=False, compare_stored=False)
    for entry in calculation["lines"]:
        _row_set(entry["row"], "prior_effective_qty", rules.to_float(entry["prior_effective_qty"]))
        _row_set(entry["row"], "revised_effective_qty", rules.to_float(entry["revised_effective_qty"]))
        _row_set(entry["row"], "accepted_qty_snapshot", rules.to_float(entry["accepted_qty"]))
        _row_set(entry["row"], "certified_qty_snapshot", rules.to_float(entry["certified_qty"]))
    doc.net_delta_qty = rules.to_float(calculation["net_delta"])
    doc.payload_digest = rules.payload_digest(_exception_payload_from_doc(doc))
    doc.idempotency_key = rules.idempotency_key(_exception_payload_from_doc(doc))
    return calculation


def _lock_exception_lines(exception: str) -> list[dict]:
    rows = current_boq_sql(
        "SELECT `name`, `project_location`, `prior_effective_qty`, `delta_qty`, "
        "`revised_effective_qty`, `accepted_qty_snapshot`, `certified_qty_snapshot` "
        "FROM `tabLocation Unit Exception Line` WHERE `parent` = %s "
        "AND `parenttype` = %s ORDER BY `idx` ASC FOR UPDATE",
        (exception, EXCEPTION_DOCTYPE),
        as_dict=True,
    )
    return [dict(row) for row in rows]


def _verify_exception_row_identity(row: dict, *, project: str, header: str, item: str, stage: str) -> None:
    if (
        str(row.get("project") or "") != str(project or "")
        or str(row.get("boq_header") or "") != str(header or "")
        or str(row.get("boq_item") or "") != str(item or "")
        or _stage_key(row.get("boq_item_stage")) != _stage_key(stage)
    ):
        frappe.throw(
            _("This exception changed while waiting for locking. Reload and retry."), frappe.ValidationError
        )


def _load_locked_exception(name: str) -> tuple[object, list[dict]]:
    """Load the parent and child rows from current locking reads.

    Frappe's ordinary child-table load can use an older REPEATABLE READ snapshot
    even after the parent row is locked, so the locked child rows are copied
    into the document before any payload digest or snapshot calculation.
    """
    locked_lines = _lock_exception_lines(name)
    doc = frappe.get_doc(EXCEPTION_DOCTYPE, name, for_update=True)
    doc_lines = list(doc.get("lines") or [])
    if len(doc_lines) != len(locked_lines):
        frappe.throw(
            _("This exception changed while waiting for locking. Reload and retry."), frappe.ValidationError
        )
    by_name = {str(line.get("name") or ""): line for line in doc_lines if line.get("name")}
    for locked in locked_lines:
        target = by_name.get(str(locked.get("name") or ""))
        if target is None:
            frappe.throw(
                _("This exception changed while waiting for locking. Reload and retry."),
                frappe.ValidationError,
            )
        for field in (
            "project_location",
            "prior_effective_qty",
            "delta_qty",
            "revised_effective_qty",
            "accepted_qty_snapshot",
            "certified_qty_snapshot",
        ):
            _row_set(target, field, locked.get(field))
    return doc, locked_lines


def approve_location_unit_exception(name: str) -> dict:
    """Commercial approval of a Draft exception (no quantity effect yet)."""
    name = _clean(name, "Location Unit Exception", required=True)
    initial = frappe.db.get_value(
        EXCEPTION_DOCTYPE,
        name,
        ["name", "project", "boq_header", "boq_item", "boq_item_stage", "status"],
        as_dict=True,
    )
    if not initial:
        frappe.throw(_("Location Unit Exception {0} does not exist.").format(name), frappe.DoesNotExistError)
    assert_plan_write_authority(
        initial.get("project"),
        initial.get("boq_header"),
        name=name,
        doctype=EXCEPTION_DOCTYPE,
        ptype="write",
    )
    project = initial.get("project")
    header = initial.get("boq_header")
    item_name = initial.get("boq_item")
    stage_name = _stage_key(initial.get("boq_item_stage"))
    access.clear_request_cache()
    locked = _lock_context(project, item_name, header)
    # Group 7 lock order is LPS before LUE (sorted by name), so the shared
    # standard rows are locked before the exception row in every path.
    locked_standards = _read_standards(header, item_name, locking=True)
    row = _lock_exception_row(name)
    _verify_exception_row_identity(row, project=project, header=header, item=item_name, stage=stage_name)
    access.clear_request_cache()
    assert_plan_write_authority(
        project,
        header,
        name=name,
        doctype=EXCEPTION_DOCTYPE,
        ptype="write",
        locking=True,
    )
    if row.get("status") == "Approved":
        return {"name": name, "already_approved": True, "status": "Approved"}
    if row.get("status") == "Applied":
        return {"name": name, "already_approved": True, "status": "Applied"}
    _assert_locked_header(locked["header"])
    _assert_enabled(project, header, item_name, stage_name or None, locking=True)
    doc, _locked_lines = _load_locked_exception(name)
    effective_date = str(doc.get("effective_date") or nowdate())[:10]
    _assert_exception_effective_not_backdated(
        effective_date,
        locked_standards,
        boq_header=header,
        boq_item=item_name,
        stage=stage_name,
        exclude_name=name,
        locking=True,
    )
    _recalculate_exception_lines(doc, locked, locking=True, compare_stored=False)
    _assert_exception_class(doc)
    with governed_lifecycle(EXCEPTION_DOCTYPE, name, "approve"):
        doc.status = "Approved"
        doc.approved_by = frappe.session.user
        doc.approved_on = now_datetime()
        doc.save(ignore_permissions=True)
    return {
        "name": name,
        "already_approved": False,
        "status": "Approved",
        "net_delta_qty": rules.format_2dp(doc.get("net_delta_qty") or 0),
    }


def _assert_exception_class(doc) -> None:
    net = rules.sum_2dp([_row_get(row, "delta_qty") for row in doc.get("lines") or []])
    declared = doc.get("exception_type")
    if declared == rules.ZERO_NET and net != rules.ZERO:
        frappe.throw(
            _("A Zero-Net Redistribution must total 0.00; the current signed lines total {0}.").format(
                rules.format_2dp(net)
            ),
            frappe.ValidationError,
        )
    if declared == rules.SCOPE_CHANGE and net == rules.ZERO:
        frappe.throw(
            _("A Contractual Scope Change must change the aggregate quantity; the signed lines total 0.00."),
            frappe.ValidationError,
        )


def _recalculate_exception_lines(doc, locked: dict, *, locking: bool, compare_stored: bool) -> dict:
    """Recompute prior/revised/floor snapshots from locked current facts.

    ``compare_stored`` is used at apply: a Draft approved against an older plan
    must fail with a stale-basis refusal instead of silently changing meaning.
    """
    project = doc.get("project")
    header = doc.get("boq_header")
    item = doc.get("boq_item")
    stage_name = _stage_key(doc.get("boq_item_stage"))
    as_of = str(doc.get("effective_date") or nowdate())[:10]
    if (
        locked["item"].get("name") != item
        or locked["item"].get("boq_header") != header
        or locked["header"].get("project") != project
    ):
        frappe.throw(_("The exception no longer matches its BOQ Item and Project."), frappe.ValidationError)
    stage = _ensure_stage_belongs(locked["item"], stage_name or None, locked["stages"])
    standards = _read_standards(header, item, locking=locking)
    standard = _standard_effective_on(standards, stage_name, as_of)
    if not standard:
        frappe.throw(
            _("An approved Location Plan Standard is required before applying a unit exception."),
            frappe.ValidationError,
        )
    applicable, included = _applicable_roster(
        standard, locked["locations"], as_of=as_of, for_write=True, locking=locking
    )
    applicable_names = {row.get("name") for row in applicable}
    units_by_name = {
        name: row
        for name, row in _standard_units_map(locked["locations"]).items()
        if row.get("boq_header") == header
    }
    prior_exceptions = _read_applied_exceptions(header, item, stage_name, as_of, locking=locking)
    accepted_context = _accepted_floor_context(
        item,
        stage_name or None,
        allowed_locations=units_by_name.keys(),
        locking=locking,
    )
    seen: set[str] = set()
    results = []
    for index, row in enumerate(doc.get("lines") or [], start=1):
        location = _clean(_row_get(row, "project_location"), "Project Location", required=True)
        if location in seen:
            frappe.throw(
                _("Duplicate unit {0} in the exception lines.").format(location),
                frappe.ValidationError,
            )
        seen.add(location)
        if location not in units_by_name:
            frappe.throw(
                _("The selected unit belongs to a different BOQ Header/model."),
                frappe.ValidationError,
            )
        if included and location not in included:
            frappe.throw(
                _("Unit {0} is not in the applicable roster for this plan standard.").format(location),
                frappe.ValidationError,
            )
        if location not in applicable_names:
            frappe.throw(
                _("Unit {0} is inactive or outside its effective window.").format(location),
                frappe.ValidationError,
            )
        try:
            delta = rules.assert_line_delta(_row_get(row, "delta_qty"))
        except rules.PlanRuleError as exc:
            _rule_error(exc)
        deltas = _exception_deltas(prior_exceptions, location, locking=locking)
        standard_qty = rules.decimal_2dp(
            standard.get("standard_qty_per_unit"), "Standard Qty Per Unit", allow_negative=False
        )
        prior = rules.standard_effective_qty(standard_qty, [entry["delta_qty"] for entry in deltas])
        revised = rules.revised_effective_qty(prior, delta)
        if revised < rules.ZERO:
            frappe.throw(
                _(
                    "Unit {0} would have a negative effective plan ({1}). Reduce the deduction or reconcile."
                ).format(location, rules.format_2dp(revised)),
                frappe.ValidationError,
            )
        floors = _unit_floor_facts(
            item,
            stage_name or None,
            location,
            allowed_locations=units_by_name.keys(),
            locking=locking,
            accepted_context=accepted_context,
        )
        if floors.get("error"):
            frappe.throw(
                _(
                    "Accepted/certified work could not be verified for unit {0}; reconciliation is required."
                ).format(location),
                frappe.ValidationError,
            )
        accepted = floors["accepted_qty"]
        certified = floors["certified_qty"]
        accepted_value = rules.ZERO if accepted is None else accepted
        certified_value = rules.ZERO if certified is None else certified
        if compare_stored:
            stored_prior = rules.database_2dp(
                _row_get(row, "prior_effective_qty") or 0, "Prior Effective Qty"
            )
            stored_revised = rules.database_2dp(
                _row_get(row, "revised_effective_qty") or 0, "Revised Effective Qty"
            )
            if stored_prior != prior or stored_revised != revised:
                frappe.throw(
                    _(
                        "The plan basis for unit {0} changed after approval (stored {1} -> {2}; "
                        "current {3} -> {4}). Prepare a fresh exception."
                    ).format(
                        location,
                        rules.format_2dp(stored_prior),
                        rules.format_2dp(stored_revised),
                        rules.format_2dp(prior),
                        rules.format_2dp(revised),
                    ),
                    frappe.ValidationError,
                )
        _row_set(row, "prior_effective_qty", rules.to_float(prior))
        _row_set(row, "revised_effective_qty", rules.to_float(revised))
        _row_set(row, "accepted_qty_snapshot", rules.to_float(accepted_value))
        _row_set(row, "certified_qty_snapshot", rules.to_float(certified_value))
        results.append(
            {
                "row": row,
                "project_location": location,
                "prior_effective_qty": prior,
                "delta_qty": delta,
                "revised_effective_qty": revised,
                "accepted_qty": accepted_value,
                "certified_qty": certified_value,
                "accepted_available": floors.get("accepted_available"),
                "certified_available": floors.get("certified_available"),
                "is_deduction": revised < prior,
            }
        )
    net = rules.sum_2dp([entry["delta_qty"] for entry in results])
    return {
        "lines": results,
        "net_delta": net,
        "standard": standard,
        "stage": stage,
        "aggregate_qty": _aggregate_target_as_of(locked["item"], stage, as_of, locking=locking),
        "included_names": included,
        "applicable_names": applicable_names,
        "accepted_context": accepted_context,
    }


def _assert_aggregate_floor_guard(calculation: dict, locked: dict, stage) -> None:
    """Fail closed on deductions when aggregate work cannot be attributed.

    Applies to every negative leg, including a zero-net redistribution whose
    aggregate total is unchanged. Reliable per-unit acceptance requires complete
    acceptance-line attribution; no reliable per-unit certification source
    exists, so any certified aggregate exposure blocks deductions.
    """
    deductions = [entry for entry in calculation["lines"] if entry["is_deduction"]]
    if not deductions:
        return
    if stage is not None:
        measured_raw = stage.get("measured_executed_qty") or 0
        certified_raw = stage.get("certified_qty") or 0
    else:
        measured_raw = locked["item"].get("quantity_executed") or 0
        certified_raw = locked["item"].get("quantity_certified") or 0
    aggregate_measured = rules.database_2dp(measured_raw, "Measured quantity")
    aggregate_certified = rules.database_2dp(certified_raw, "Certified quantity")
    context = calculation.get("accepted_context") or {}
    if context.get("error"):
        frappe.throw(
            _("Accepted work could not be verified per unit; a deductive exception requires reconciliation."),
            frappe.ValidationError,
        )
    if not context.get("available"):
        if (
            aggregate_measured != rules.ZERO
            or context.get("has_rows")
            or context.get("reason") == "unallocated_or_mixed"
        ):
            frappe.throw(
                _(
                    "This item/stage already has measured work but per-unit acceptance is not reliably "
                    "available. A deductive exception requires reconciliation before it can be applied."
                ),
                frappe.ValidationError,
            )
    elif aggregate_measured != rules.ZERO:
        attributed = rules.database_2dp(context.get("total") or 0, "Per-unit accepted quantity")
        if attributed != aggregate_measured:
            frappe.throw(
                _(
                    "Per-unit accepted work totals {0} but the aggregate measured quantity is {1}. "
                    "Reconcile the ledger before applying a deductive exception."
                ).format(rules.format_2dp(attributed), rules.format_2dp(aggregate_measured)),
                frappe.ValidationError,
            )
    # IPC approval writes the item total independently of stage certification.
    # Until unit attribution exists a zero stage cache cannot clear that exposure.
    item_certified = rules.database_2dp(locked["item"].get("quantity_certified") or 0, "Certified quantity")
    if aggregate_certified != rules.ZERO or item_certified != rules.ZERO:
        frappe.throw(
            _(
                "This item/stage already has certified work but reliable per-unit certification is not "
                "available. A deductive exception requires reconciliation before it can be applied."
            ),
            frappe.ValidationError,
        )


def _read_native_quantity_revision(revision: str, *, locking: bool = True) -> dict | None:
    if not revision:
        return None
    rows = _query_current_or_plain(
        "SELECT `name`, `boq_header`, `boq_item`, `status`, `scope_status`, `previous_qty`, "
        "`revised_qty`, `delta_qty`, `effective_date` FROM `tabBOQ Quantity Revision` "
        "WHERE `name` = %s",
        (revision,),
        locking=locking,
    )
    return dict(rows[0]) if rows else None


def _read_native_stage_revision(revision: str, *, locking: bool = True) -> dict | None:
    if not revision:
        return None
    rows = _query_current_or_plain(
        "SELECT `name`, `project`, `boq_header`, `boq_item`, `status`, `plan_effective_date`, "
        "`triggering_revision`, `target_total_qty`, `proposed_allocated_qty` "
        "FROM `tabStage Plan Revision` WHERE `name` = %s",
        (revision,),
        locking=locking,
    )
    return dict(rows[0]) if rows else None


def _read_native_stage_revision_line(revision: str, stage: str, *, locking: bool = True) -> dict | None:
    rows = _query_current_or_plain(
        "SELECT `name`, `boq_item_stage`, `action`, `previous_planned_qty`, `new_planned_qty` "
        "FROM `tabStage Plan Revision Line` WHERE `parent` = %s "
        "AND `parenttype` = 'Stage Plan Revision' AND `boq_item_stage` = %s",
        (revision, stage),
        locking=locking,
    )
    return dict(rows[0]) if rows else None


def _verify_native_effects(
    doc,
    row: dict,
    locked: dict,
    calculation: dict | None,
    *,
    new_aggregate: Decimal,
    already_applied: bool,
) -> None:
    """Prove linked native revisions and persisted targets before Applied.

    A successful collaborator return value is not enough: the linked quantity
    revision must exist with the signed net delta, the staged target must have
    persisted to its stage line and current row, and zero-net redistributions
    must leave aggregate targets unchanged with no native linkage.
    """
    project = str(doc.get("project") or "")
    header = str(doc.get("boq_header") or "")
    item = str(doc.get("boq_item") or "")
    stage_name = _stage_key(doc.get("boq_item_stage"))
    net = rules.sum_2dp([_row_get(line, "delta_qty") for line in doc.get("lines") or []])
    linked_q = row.get("linked_quantity_revision") or doc.get("linked_quantity_revision")
    linked_s = row.get("linked_stage_plan_revision") or doc.get("linked_stage_plan_revision")
    if locked["item"].get("name") != item or locked["item"].get("boq_header") != header:
        frappe.throw(_("The exception no longer matches its BOQ Item and Project."), frappe.ValidationError)
    if locked["header"].get("project") != project:
        frappe.throw(_("The exception no longer matches its BOQ Item and Project."), frappe.ValidationError)

    if net == rules.ZERO:
        if linked_q or linked_s:
            frappe.throw(
                _("A zero-net redistribution cannot link aggregate revisions."), frappe.ValidationError
            )
        if not already_applied:
            baseline = rules.database_2dp(
                locked["item"].get("current_revised_qty")
                if locked["item"].get("current_revised_qty") is not None
                else locked["item"].get("quantity") or 0,
                "BOQ Item quantity",
            )
            current_item = _read_item(item, locking=True)
            current_agg = rules.database_2dp(
                (
                    current_item.get("current_revised_qty")
                    if current_item.get("current_revised_qty") is not None
                    else current_item.get("quantity")
                )
                or 0,
                "BOQ Item quantity",
            )
            if current_agg != baseline:
                frappe.throw(
                    _("The aggregate target changed while applying a zero-net redistribution."),
                    frappe.ValidationError,
                )
            if stage_name:
                current_stages = _read_stages(item, locking=True)
                current_stage = next((s for s in current_stages if s.get("name") == stage_name), None)
                if not current_stage:
                    frappe.throw(
                        _("BOQ Item Stage {0} no longer exists.").format(stage_name), frappe.ValidationError
                    )
                locked_stage = next((s for s in locked["stages"] if s.get("name") == stage_name), None)
                if rules.database_2dp(
                    current_stage.get("planned_qty") or 0, "Stage planned quantity"
                ) != rules.database_2dp(
                    (locked_stage or {}).get("planned_qty") or 0, "Stage planned quantity"
                ):
                    frappe.throw(
                        _("The stage target changed while applying a zero-net redistribution."),
                        frappe.ValidationError,
                    )
        return

    if not linked_q:
        frappe.throw(
            _("A contractual scope change requires a linked BOQ Quantity Revision."), frappe.ValidationError
        )
    qrev = _read_native_quantity_revision(linked_q, locking=True)
    if (
        not qrev
        or qrev.get("boq_item") != item
        or qrev.get("boq_header") != header
        or qrev.get("status") != "Approved"
    ):
        frappe.throw(
            _("The linked BOQ Quantity Revision is missing, unapproved or belongs to another item."),
            frappe.ValidationError,
        )
    q_prev = rules.database_2dp(qrev.get("previous_qty") or 0, "BOQ Quantity Revision previous quantity")
    q_rev = rules.database_2dp(qrev.get("revised_qty") or 0, "BOQ Quantity Revision revised quantity")
    if (q_rev - q_prev) != net:
        frappe.throw(
            _("The linked BOQ Quantity Revision delta does not match the signed exception net."),
            frappe.ValidationError,
        )
    if not already_applied:
        locked_stage_dict = (
            next((s for s in locked["stages"] if s.get("name") == stage_name), None) if stage_name else None
        )
        # For staged items the item quantity is still the aggregate item target.
        baseline_item = rules.database_2dp(
            locked["item"].get("current_revised_qty")
            if locked["item"].get("current_revised_qty") is not None
            else locked["item"].get("quantity") or 0,
            "BOQ Item quantity",
        )
        if q_prev != baseline_item or q_rev != rules.quantize_2dp(new_aggregate):
            frappe.throw(
                _("The linked BOQ Quantity Revision quantities do not match the expected aggregate target."),
                frappe.ValidationError,
            )
        current_item = _read_item(item, locking=True)
        current_q = rules.database_2dp(
            current_item.get("current_revised_qty")
            if current_item.get("current_revised_qty") is not None
            else current_item.get("quantity") or 0,
            "BOQ Item quantity",
        )
        if current_q != q_rev:
            frappe.throw(
                _("The persisted BOQ Item target quantity does not match the linked revision."),
                frappe.ValidationError,
            )
        if stage_name:
            if not linked_s:
                frappe.throw(
                    _("A staged contractual scope change requires a linked Stage Plan Revision."),
                    frappe.ValidationError,
                )
            srev = _read_native_stage_revision(linked_s, locking=True)
            if (
                not srev
                or srev.get("boq_item") != item
                or srev.get("boq_header") != header
                or srev.get("status") != "Applied"
            ):
                frappe.throw(
                    _("The linked Stage Plan Revision is missing, unapplied or belongs to another item."),
                    frappe.ValidationError,
                )
            line = _read_native_stage_revision_line(linked_s, stage_name, locking=True)
            if not line or (line.get("action") or "") == "Mark Omitted":
                frappe.throw(
                    _("The linked Stage Plan Revision does not carry the exception stage line."),
                    frappe.ValidationError,
                )
            line_prev = rules.database_2dp(
                line.get("previous_planned_qty") or 0, "Stage previous planned quantity"
            )
            line_new = rules.database_2dp(line.get("new_planned_qty") or 0, "Stage new planned quantity")
            baseline_stage = rules.database_2dp(
                (locked_stage_dict or {}).get("planned_qty") or 0, "Stage planned quantity"
            )
            if line_prev != baseline_stage or (line_new - line_prev) != net:
                frappe.throw(
                    _("The linked Stage Plan Revision line does not match the signed stage change."),
                    frappe.ValidationError,
                )
            current_stages = _read_stages(item, locking=True)
            current_stage = next((s for s in current_stages if s.get("name") == stage_name), None)
            if not current_stage:
                frappe.throw(
                    _("BOQ Item Stage {0} no longer exists.").format(stage_name), frappe.ValidationError
                )
            current_planned = rules.database_2dp(
                current_stage.get("planned_qty") or 0, "Stage planned quantity"
            )
            if current_planned != line_new or current_planned != (baseline_stage + net):
                frappe.throw(
                    _("The persisted BOQ Item Stage target quantity does not match the linked revision."),
                    frappe.ValidationError,
                )
        elif linked_s:
            frappe.throw(
                _("A direct item exception cannot link a Stage Plan Revision."), frappe.ValidationError
            )
    else:
        if stage_name:
            if not linked_s:
                frappe.throw(
                    _("Applied staged exception is missing its linked Stage Plan Revision."),
                    frappe.ValidationError,
                )
            srev = _read_native_stage_revision(linked_s, locking=True)
            if (
                not srev
                or srev.get("boq_item") != item
                or srev.get("boq_header") != header
                or srev.get("status") != "Applied"
            ):
                frappe.throw(
                    _("The linked Stage Plan Revision is missing, unapplied or belongs to another item."),
                    frappe.ValidationError,
                )
            line = _read_native_stage_revision_line(linked_s, stage_name, locking=True)
            if not line or (line.get("action") or "") == "Mark Omitted":
                frappe.throw(
                    _("The linked Stage Plan Revision does not carry the exception stage line."),
                    frappe.ValidationError,
                )
            line_prev = rules.database_2dp(
                line.get("previous_planned_qty") or 0, "Stage previous planned quantity"
            )
            line_new = rules.database_2dp(line.get("new_planned_qty") or 0, "Stage new planned quantity")
            if (line_new - line_prev) != net:
                frappe.throw(
                    _("The linked Stage Plan Revision line does not match the signed stage change."),
                    frappe.ValidationError,
                )
        elif linked_s:
            frappe.throw(
                _("A direct item exception cannot link a Stage Plan Revision."), frappe.ValidationError
            )


def apply_location_unit_exception(name: str) -> dict:
    """Apply an approved exception atomically under the canonical lock order."""
    name = _clean(name, "Location Unit Exception", required=True)
    initial = frappe.db.get_value(
        EXCEPTION_DOCTYPE,
        name,
        ["name", "project", "boq_header", "boq_item", "boq_item_stage", "status"],
        as_dict=True,
    )
    if not initial:
        frappe.throw(_("Location Unit Exception {0} does not exist.").format(name), frappe.DoesNotExistError)
    project = initial.get("project")
    header = initial.get("boq_header")
    item_name = initial.get("boq_item")
    stage_name = _stage_key(initial.get("boq_item_stage"))
    assert_plan_write_authority(project, header, name=name, doctype=EXCEPTION_DOCTYPE, ptype="write")
    access.clear_request_cache()
    locked = _lock_context(project, item_name, header)
    # Lock the approved standard rows (group 7, name-sorted before LUE) before
    # the exception row so the two governed writers cannot deadlock.
    locked_standards = _read_standards(header, item_name, locking=True)
    row = _lock_exception_row(name)
    _verify_exception_row_identity(row, project=project, header=header, item=item_name, stage=stage_name)
    access.clear_request_cache()
    assert_plan_write_authority(
        project,
        header,
        name=name,
        doctype=EXCEPTION_DOCTYPE,
        ptype="write",
        locking=True,
    )
    doc, _locked_lines = _load_locked_exception(name)
    if (
        str(doc.get("project") or "") != project
        or str(doc.get("boq_header") or "") != header
        or str(doc.get("boq_item") or "") != item_name
        or _stage_key(doc.get("boq_item_stage")) != _stage_key(stage_name)
    ):
        frappe.throw(
            _("This exception changed while waiting for locking. Reload and retry."), frappe.ValidationError
        )

    if row.get("status") == "Applied":
        # Concurrent retry: always use the locked doc/child rows and re-prove
        # both the approved payload and the linked native revision effects.
        digest = rules.payload_digest(_exception_payload_from_doc(doc))
        if rules.changed_payload(row.get("payload_digest"), digest) or rules.changed_payload(
            doc.get("payload_digest"), digest
        ):
            frappe.throw(
                _("The payload changed after this exception was applied; create a new exception."),
                frappe.ValidationError,
            )
        stored_net = row.get("net_delta_qty")
        line_net = rules.sum_2dp([_row_get(line, "delta_qty") for line in doc.get("lines") or []])
        if stored_net is not None and rules.database_2dp(stored_net, "Net delta quantity") != line_net:
            frappe.throw(
                _("The applied exception net quantity no longer matches its signed lines."),
                frappe.ValidationError,
            )
        _verify_native_effects(
            doc,
            row,
            locked,
            None,
            new_aggregate=rules.ZERO,
            already_applied=True,
        )
        return _applied_result(doc, row, already_applied=True)

    if row.get("status") != "Approved":
        frappe.throw(_("Approve the exception before applying it."), frappe.ValidationError)
    digest = rules.payload_digest(_exception_payload_from_doc(doc))
    if rules.changed_payload(row.get("payload_digest"), digest):
        frappe.throw(
            _("The exception payload changed after approval; create a new exception with the signed lines."),
            frappe.ValidationError,
        )
    _assert_locked_header(locked["header"])
    _assert_enabled(project, header, item_name, stage_name or None, locking=True)
    effective_date = str(doc.get("effective_date") or nowdate())[:10]
    _assert_exception_effective_not_backdated(
        effective_date,
        locked_standards,
        boq_header=header,
        boq_item=item_name,
        stage=stage_name,
        exclude_name=name,
        locking=True,
    )
    assert_unique_index_installed()
    calculation = _recalculate_exception_lines(doc, locked, locking=True, compare_stored=True)
    _assert_exception_class(doc)
    violations = rules.stop_gate_violations(
        [
            {
                "project_location": entry["project_location"],
                "revised_effective_qty": entry["revised_effective_qty"],
                "accepted_qty_snapshot": entry["accepted_qty"],
                "certified_qty_snapshot": entry["certified_qty"],
            }
            for entry in calculation["lines"]
        ]
    )
    if violations:
        detail = "; ".join(
            (
                f"{violation['project_location']}: {violation['revised_effective_qty']} "
                + f"< accepted {violation['accepted_qty_snapshot']} "
                + f"/ certified {violation['certified_qty_snapshot']}"
            )
            for violation in violations
        )
        frappe.throw(
            _("Deductive exception stops below accepted/certified work ({0}). Reconcile first.").format(
                detail
            ),
            frappe.ValidationError,
        )
    _assert_aggregate_floor_guard(calculation, locked, calculation["stage"])
    net = calculation["net_delta"]
    is_zero_net = net == rules.ZERO
    if doc.get("exception_type") == rules.ZERO_NET and not is_zero_net:
        frappe.throw(_("A Zero-Net Redistribution must total 0.00."), frappe.ValidationError)
    if doc.get("exception_type") == rules.SCOPE_CHANGE and is_zero_net:
        frappe.throw(
            _("A Contractual Scope Change must change the aggregate quantity."),
            frappe.ValidationError,
        )
    if not is_zero_net:
        assert_plan_write_authority(
            project,
            header,
            name=name,
            doctype=EXCEPTION_DOCTYPE,
            ptype="write",
            require_revision_authority=True,
            locking=True,
        )
    baseline_item_current = rules.database_2dp(
        locked["item"].get("current_revised_qty")
        if locked["item"].get("current_revised_qty") is not None
        else locked["item"].get("quantity") or 0,
        "BOQ Item quantity",
    )
    if calculation["stage"] is not None:
        baseline_target = rules.database_2dp(
            calculation["stage"].get("planned_qty") or 0, "BOQ Item Stage planned quantity"
        )
    else:
        baseline_target = baseline_item_current
    if calculation["aggregate_qty"] != baseline_target:
        frappe.throw(
            _(
                "The aggregate target effective on the exception date does not match the current locked "
                "target. Reconcile the revision history first."
            ),
            frappe.ValidationError,
        )
    expected_new_aggregate = rules.quantize_2dp(baseline_item_current + (rules.ZERO if is_zero_net else net))

    savepoint = "fd21_location_exception_apply"
    frappe.db.savepoint(savepoint)
    try:
        linked_quantity_revision = None
        linked_stage_plan_revision = None
        if not is_zero_net:
            from construction.services import quantity_revisions as qty_service

            revision = qty_service.apply_contract_scope_quantity_change(
                boq_item=item_name,
                delta_qty=rules.to_float(net),
                effective_date=effective_date,
                reason=doc.get("reason"),
                exception_name=name,
            )
            linked_quantity_revision = revision.get("revision")
            adapter_revised = rules.database_2dp(revision.get("revised_qty"), "Native revised quantity")
            if adapter_revised != expected_new_aggregate:
                frappe.throw(
                    _("The native BOQ Quantity Revision returned an unexpected revised quantity."),
                    frappe.ValidationError,
                )
            if calculation["stage"] is not None:
                from construction.services import stage_plan_revisions as stage_service

                stage_result = stage_service.apply_contract_scope_stage_adjustment(
                    boq_item=item_name,
                    boq_item_stage=calculation["stage"]["name"],
                    delta_qty=rules.to_float(net),
                    effective_date=effective_date,
                    reason=doc.get("reason"),
                    exception_name=name,
                    stage_rows=locked["stages"],
                    item_target_qty=rules.to_float(expected_new_aggregate),
                    stage_planned_qty=calculation["stage"].get("planned_qty"),
                )
                linked_stage_plan_revision = stage_result.get("stage_plan_revision")
        for entry in calculation["lines"]:
            _row_set(entry["row"], "prior_effective_qty", rules.to_float(entry["prior_effective_qty"]))
            _row_set(entry["row"], "revised_effective_qty", rules.to_float(entry["revised_effective_qty"]))
            _row_set(entry["row"], "accepted_qty_snapshot", rules.to_float(entry["accepted_qty"]))
            _row_set(entry["row"], "certified_qty_snapshot", rules.to_float(entry["certified_qty"]))
        doc.net_delta_qty = rules.to_float(net)
        doc.linked_quantity_revision = linked_quantity_revision
        doc.linked_stage_plan_revision = linked_stage_plan_revision
        applied_row = dict(row)
        applied_row["linked_quantity_revision"] = linked_quantity_revision
        applied_row["linked_stage_plan_revision"] = linked_stage_plan_revision
        _verify_native_effects(
            doc,
            applied_row,
            locked,
            calculation,
            new_aggregate=expected_new_aggregate,
            already_applied=False,
        )
        with governed_lifecycle(EXCEPTION_DOCTYPE, name, "apply"):
            # ``doc`` is already loaded FOR UPDATE above and carries the recomputed
            # snapshots; reloading here would discard them.
            doc.status = "Applied"
            doc.applied_by = frappe.session.user
            doc.applied_on = now_datetime()
            doc.save(ignore_permissions=True)
        claim_reference_markers(
            [entry["project_location"] for entry in calculation["lines"]],
            _("Applied on Location Unit Exception {0}").format(name),
        )
    except Exception:
        frappe.db.rollback(save_point=savepoint)
        raise
    return {
        "name": name,
        "already_applied": False,
        "status": "Applied",
        "exception_type": doc.get("exception_type"),
        "net_delta_qty": rules.format_2dp(net),
        "linked_quantity_revision": linked_quantity_revision,
        "linked_stage_plan_revision": linked_stage_plan_revision,
        "aggregate_before_qty": rules.format_2dp(baseline_item_current),
        "stage_before_qty": rules.format_2dp(baseline_target) if calculation["stage"] else None,
        "stage_after_qty": rules.format_2dp(baseline_target + net) if calculation["stage"] else None,
        "aggregate_after_qty": rules.format_2dp(expected_new_aggregate),
        "lines": [
            {
                "project_location": entry["project_location"],
                "prior_effective_qty": rules.format_2dp(entry["prior_effective_qty"]),
                "delta_qty": rules.format_2dp(entry["delta_qty"]),
                "revised_effective_qty": rules.format_2dp(entry["revised_effective_qty"]),
                "accepted_qty_snapshot": rules.format_2dp(entry["accepted_qty"]),
                "certified_qty_snapshot": rules.format_2dp(entry["certified_qty"]),
            }
            for entry in calculation["lines"]
        ],
        "applied_by": doc.get("applied_by"),
        "applied_on": str(doc.get("applied_on")),
    }


def _exception_payload_from_doc(doc) -> dict:
    return {
        "project": doc.get("project"),
        "boq_header": doc.get("boq_header"),
        "boq_item": doc.get("boq_item"),
        "boq_item_stage": _stage_key(doc.get("boq_item_stage")),
        "exception_type": doc.get("exception_type"),
        "effective_date": str(doc.get("effective_date") or "")[:10],
        "reason": doc.get("reason"),
        "supporting_evidence": doc.get("supporting_evidence"),
        "lines": [
            {
                "project_location": row.get("project_location"),
                "delta_qty": row.get("delta_qty"),
            }
            for row in doc.get("lines") or []
        ],
    }


def _applied_result(doc, row: dict, *, already_applied: bool) -> dict:
    return {
        "name": doc.name,
        "already_applied": already_applied,
        "status": "Applied",
        "exception_type": row.get("exception_type") or doc.get("exception_type"),
        "net_delta_qty": rules.format_2dp(row.get("net_delta_qty") or doc.get("net_delta_qty") or 0),
        "linked_quantity_revision": row.get("linked_quantity_revision")
        or doc.get("linked_quantity_revision"),
        "linked_stage_plan_revision": row.get("linked_stage_plan_revision")
        or doc.get("linked_stage_plan_revision"),
        "lines": [
            {
                "project_location": line.get("project_location"),
                "prior_effective_qty": rules.format_2dp(line.get("prior_effective_qty") or 0),
                "delta_qty": rules.format_2dp(line.get("delta_qty") or 0),
                "revised_effective_qty": rules.format_2dp(line.get("revised_effective_qty") or 0),
                "accepted_qty_snapshot": rules.format_2dp(line.get("accepted_qty_snapshot") or 0),
                "certified_qty_snapshot": rules.format_2dp(line.get("certified_qty_snapshot") or 0),
            }
            for line in doc.get("lines") or []
        ],
        "applied_by": row.get("applied_by") or doc.get("applied_by"),
        "applied_on": str(row.get("applied_on") or doc.get("applied_on") or ""),
    }
