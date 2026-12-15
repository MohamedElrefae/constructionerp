"""Dated Field Work Progress Ledger service (Phase 1B / Slice 1B-1).

Provides server-controlled Progress Measurement transitions, P1-Q1 project-
authorized QS review & Segregation of Duties, stale-basis detection under lock,
linked dated adjustment reversals, accepted-only rollups to BOQ Item Stage and
BOQ Item, scalar-write lockout, and repeat-safe cutover/opening reconciliation.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime, get_system_timezone, getdate, now, now_datetime, nowdate

from construction.api.scope_context_api import get_user_scope_context
from construction.services import location_measurement_policy as policy_service
from construction.services import location_measurement_rules as lm_rules
from construction.services import project_location_access as location_access
from construction.services import project_locations as location_service
from construction.services.boq_operational import (
    TOLERANCE,
    get_effective_planning_qty,
    get_latest_effective_scope_revision,
)
from construction.services.boq_transactions import current_boq_sql
from construction.services.boq_valuation import RATE_BASIS_UNCHANGED, parse_bands
from construction.services.execution_tree_rules import BROWSE_ROLES
from construction.services.feature_flags import is_enabled


def _load_location_ipc_evidence():
    try:
        from construction.services import location_ipc_evidence as mod

        return mod
    except (ImportError, AssertionError):
        cached = sys.modules.get("construction.services.location_ipc_evidence")
        if cached is not None:
            return cached
        path = Path(__file__).resolve().with_name("location_ipc_evidence.py")
        spec = importlib.util.spec_from_file_location("construction.services.location_ipc_evidence", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["construction.services.location_ipc_evidence"] = mod
        spec.loader.exec_module(mod)
        return mod


_location_evidence = _load_location_ipc_evidence()

VALID_MEASUREMENT_TYPES = frozenset(
    {"Opening Measurement", "Regular Period", "Dated Adjustment / Correction"}
)
VALID_ENTRY_MODES = lm_rules.VALID_ENTRY_MODES
_ANY_LOCATION = object()
VALID_STATUSES = frozenset({"Draft", "Submitted", "Accepted", "Rejected"})
SITE_SUBMITTER_ROLES = frozenset(
    {"Site Engineer", "Project Manager", "Construction Owner", "QS Engineer", "System Manager"}
)

_PM_TRANSITION_GUARD: ContextVar[str | None] = ContextVar("pm_transition_guard", default=None)
_IPC_READER_CONTEXT: ContextVar[bool] = ContextVar("ipc_reader_context", default=False)
_PROGRESS_ROLLUP_GUARD: ContextVar[str | None] = ContextVar("progress_rollup_guard", default=None)
_PM_ACTIVATION_GUARD: ContextVar[bool] = ContextVar("pm_activation_guard", default=False)
_CUTOVER_LOCK_NAME = "construction_pm_cutover"


@contextmanager
def _pm_transition_context(pm_name: str):
    token = _PM_TRANSITION_GUARD.set(pm_name)
    try:
        yield
    finally:
        _PM_TRANSITION_GUARD.reset(token)


@contextmanager
def _progress_rollup_context(boq_header: str):
    token = _PROGRESS_ROLLUP_GUARD.set(boq_header)
    try:
        yield
    finally:
        _PROGRESS_ROLLUP_GUARD.reset(token)


@contextmanager
def _pm_activation_context():
    token = _PM_ACTIVATION_GUARD.set(True)
    try:
        yield
    finally:
        _PM_ACTIVATION_GUARD.reset(token)


@contextmanager
def _cutover_advisory_lock(timeout_seconds: int = 10):
    """Serialize competing Progress Measurement cutover runs across DB connections."""
    rows = frappe.db.sql("SELECT GET_LOCK(%s, %s)", (_CUTOVER_LOCK_NAME, int(timeout_seconds)))
    acquired = bool(rows and rows[0] and rows[0][0] == 1)
    if not acquired:
        frappe.throw(
            _("Another Progress Measurement cutover is currently running. Retry after it completes."),
            frappe.QueryTimeoutError,
        )
    try:
        yield
    finally:
        try:
            frappe.db.sql("SELECT RELEASE_LOCK(%s)", (_CUTOVER_LOCK_NAME,))
        except Exception:
            pass


def is_pm_transition_guard(pm_name: str | None) -> bool:
    return bool(pm_name and _PM_TRANSITION_GUARD.get() == pm_name)


def is_progress_rollup_guard(boq_header: str | None) -> bool:
    return bool(boq_header and _PROGRESS_ROLLUP_GUARD.get() == boq_header)


def is_pm_activation_guard() -> bool:
    return bool(_PM_ACTIVATION_GUARD.get())


def enforce_maintenance_authority(boq_header: str | None = None, *, site_wide_only: bool = False):
    """Enforce strict authority and project scope on Progress Measurement maintenance operations.

    - Site-wide operations (``boq_header is None`` or ``site_wide_only=True``): strictly
      restricted to ``Administrator`` or an enabled ``System Manager``.
    - Delegated single-header operations (explicit ``boq_header``): allowed for site
      administrators OR an enabled ``Construction Owner`` with native ``BOQ Header`` write,
      native ``Project`` read, and matching active ``User Scope Context``.
    """
    user = frappe.session.user
    if not user or user == "Guest":
        frappe.throw(_("Authentication is required."), frappe.PermissionError)

    is_site_admin = user == "Administrator"
    if not is_site_admin:
        if not frappe.db.get_value("User", user, "enabled"):
            frappe.throw(_("User account is disabled."), frappe.PermissionError)
        roles = set(frappe.get_roles(user))
        is_site_admin = "System Manager" in roles
    else:
        roles = {"System Manager"}

    if site_wide_only or not boq_header:
        if not is_site_admin:
            frappe.throw(
                _(
                    "Site-wide Progress Measurement cutover and recovery require Administrator or System Manager."
                ),
                frappe.PermissionError,
            )
        return None

    header = frappe.db.get_value("BOQ Header", boq_header, ["name", "project", "status"], as_dict=True)
    if not header:
        frappe.throw(_("BOQ Header {0} does not exist.").format(boq_header), frappe.DoesNotExistError)

    if not is_site_admin:
        if "Construction Owner" not in roles:
            frappe.throw(
                _("Not permitted to run Progress Measurement maintenance for this BOQ Header."),
                frappe.PermissionError,
            )
        frappe.has_permission("Project", "read", doc=header.project, user=user, throw=True)
        frappe.has_permission("BOQ Header", "write", doc=header.name, user=user, throw=True)
        _check_scope_context_for_user(user, header.project, allow_system_manager_bypass=False)

    return header


def ledger_has_accepted_postings(boq_header: str | None = None) -> bool:
    """Return True if any Accepted Progress Measurement exists (globally or for ``boq_header``)."""
    if not frappe.db.exists("DocType", "Progress Measurement") or not frappe.db.table_exists(
        "Progress Measurement"
    ):
        return False
    filters = {"status": "Accepted"}
    if boq_header:
        filters["boq_header"] = boq_header
    return bool(frappe.db.exists("Progress Measurement", filters))


def is_scalar_measurement_locked(boq_header: str | None = None) -> bool:
    """Scalar edits on BOQ Item Stage.measured_executed_qty are locked whenever the
    rollout flag is ON or accepted ledger postings already exist (prevents a flag
    toggle from silently restoring scalar writes)."""
    return is_enabled("enable_progress_measurement_ledger") or ledger_has_accepted_postings(boq_header)


def _check_scope_context_for_user(user: str, project: str, *, allow_system_manager_bypass: bool) -> None:
    if user == "Administrator":
        return
    try:
        scope_enabled = bool(
            frappe.db.get_single_value("Construction Settings", "enable_scope_context") or False
        )
    except Exception:
        scope_enabled = False
    if not scope_enabled:
        return
    if allow_system_manager_bypass and "System Manager" in set(frappe.get_roles(user)):
        return
    scope = get_user_scope_context(user)
    if not scope or not (scope.company or scope.project):
        frappe.throw(
            _("An active project Scope Context is required for Progress Measurements."),
            frappe.PermissionError,
        )
    if scope.project and scope.project != project:
        frappe.throw(
            _("Project '{0}' is outside your active Scope Context '{1}'.").format(project, scope.project),
            frappe.PermissionError,
        )
    if scope.company:
        project_company = frappe.db.get_value("Project", project, "company")
        if project_company and project_company != scope.company:
            frappe.throw(
                _("Project '{0}' belongs to a company outside your active Scope Context.").format(project),
                frappe.PermissionError,
            )


def _has_explicit_qs_role(user: str) -> bool:
    """Check explicit ``Has Role`` assignment for ``QS Engineer``.

    Deliberately queries ``tabHas Role`` directly instead of ``frappe.get_roles()``
    so ``Administrator`` (whose ``get_roles()`` returns every role) and privileged
    accounts without an explicit QS assignment are never implicitly admitted (P1-Q1).
    """
    return bool(frappe.db.exists("Has Role", {"parent": user, "parenttype": "User", "role": "QS Engineer"}))


def _has_explicit_project_qs_assignment(user: str, project: str) -> bool:
    """Return True if ``user`` has an explicit project assignment on ``project``.

    Recognizes either:
    1. Native ``User Permission`` on ``Project == project`` (applicable to all
       DocTypes or specifically to ``Progress Measurement``), OR
    2. Explicit membership in ``Project.users`` (``tabProject User``).
    """
    if frappe.db.exists(
        "Project User",
        {"parent": project, "parenttype": "Project", "parentfield": "users", "user": user},
    ):
        return True
    rows = frappe.db.sql(
        """
        SELECT name
        FROM `tabUser Permission`
        WHERE user = %s
          AND allow = 'Project'
          AND for_value = %s
          AND (apply_to_all_doctypes = 1 OR applicable_for = 'Progress Measurement')
        LIMIT 1
        """,
        (user, project),
    )
    return bool(rows)


def enforce_site_measurement_authority(
    boq_header: str, *, project: str | None = None, require_ledger_enabled: bool = True
):
    """Authorize a user to create, edit, or submit a Draft Progress Measurement."""
    if require_ledger_enabled and not is_enabled("enable_progress_measurement_ledger"):
        frappe.throw(
            _("Progress Measurement Ledger is disabled in Construction Settings."),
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
            _("Progress Measurements can only be recorded on a Locked BOQ Header."),
            frappe.ValidationError,
        )

    user = frappe.session.user
    if user != "Administrator":
        if not frappe.db.get_value("User", user, "enabled"):
            frappe.throw(_("User account is disabled."), frappe.PermissionError)
        roles = set(frappe.get_roles(user))
        if not roles.intersection(SITE_SUBMITTER_ROLES):
            frappe.throw(
                _("You do not have a role permitted to record Progress Measurements."),
                frappe.PermissionError,
            )
        frappe.has_permission("Project", "read", doc=header.project, throw=True)
        frappe.has_permission("BOQ Header", "read", doc=header.name, throw=True)
        _check_scope_context_for_user(user, header.project, allow_system_manager_bypass=True)

    return header


def enforce_qs_review_authority(doc, *, action_label: str = "review"):
    """Enforce P1-Q1 project-authorized QS review authority and Segregation of Duties.

    Applies identically to BOTH ``Accept`` and ``Reject`` outcomes:
    - Acting user MUST NOT equal ``submitted_by`` (no exceptions, including Administrator).
    - Acting user MUST hold an explicit ``QS Engineer`` role row in ``tabHas Role``
      (PM, Construction Owner, System Manager, and Administrator have zero implicit bypass).
    - Acting user MUST hold explicit project assignment on ``doc.project`` (``Project User``
      or ``User Permission`` for ``Project``) plus native ``Project`` read, ``BOQ Header``
      read, and matching active ``User Scope Context``.
    """
    if not is_enabled("enable_progress_measurement_ledger"):
        frappe.throw(
            _("Progress Measurement Ledger is disabled in Construction Settings."),
            frappe.ValidationError,
        )

    header = frappe.db.get_value("BOQ Header", doc.boq_header, ["name", "project", "status"], as_dict=True)
    if not header or header.project != doc.project:
        frappe.throw(_("BOQ Header does not belong to the selected Project."), frappe.ValidationError)
    if header.status != "Locked":
        frappe.throw(
            _("Progress Measurements can only be reviewed on a Locked BOQ Header."),
            frappe.ValidationError,
        )

    user = frappe.session.user
    if not user or user == "Guest":
        frappe.throw(_("Authentication is required to review Progress Measurements."), frappe.PermissionError)

    if not doc.submitted_by:
        frappe.throw(
            _("Progress Measurement must have a recorded submitter before QS review."),
            frappe.ValidationError,
        )

    # P1-Q1 Segregation of Duties: independent reviewer required for EVERY account including Administrator
    if user == doc.submitted_by:
        frappe.throw(
            _("Segregation of Duties: the submitter ({0}) cannot {1} their own Progress Measurement.").format(
                user, action_label
            ),
            frappe.PermissionError,
        )

    if user != "Administrator" and not frappe.db.get_value("User", user, "enabled"):
        frappe.throw(_("User account is disabled."), frappe.PermissionError)

    # P1-Q1: Explicit QS Engineer role assignment (no PM / Owner / System Manager / Administrator bypass)
    if not _has_explicit_qs_role(user):
        frappe.throw(
            _("Only a project-authorized QS Engineer may accept or reject Progress Measurements."),
            frappe.PermissionError,
        )

    # P1-Q1: Explicit project-level assignment for this specific project
    if not _has_explicit_project_qs_assignment(user, header.project):
        frappe.throw(
            _("User '{0}' is not assigned QS review authority for Project '{1}'.").format(
                user, header.project
            ),
            frappe.PermissionError,
        )

    if user != "Administrator":
        frappe.has_permission("Project", "read", doc=header.project, throw=True)
        frappe.has_permission("BOQ Header", "read", doc=header.name, throw=True)
        frappe.has_permission("Progress Measurement", "write", doc=doc.name, throw=True)
        # No System Manager bypass for QS review scope
        _check_scope_context_for_user(user, header.project, allow_system_manager_bypass=False)

    return header


def validate_supporting_evidence(doc) -> None:
    """Validate private file evidence and prevent cross-document/unauthorized file linking."""
    evidence = (doc.supporting_evidence or "").strip()
    if not evidence:
        return

    file_rows = frappe.get_all(
        "File",
        filters={"file_url": evidence},
        fields=["name", "file_url", "is_private", "attached_to_doctype", "attached_to_name", "owner"],
    )
    if not file_rows:
        by_name = frappe.db.get_value(
            "File",
            evidence,
            ["name", "file_url", "is_private", "attached_to_doctype", "attached_to_name", "owner"],
            as_dict=True,
        )
        if by_name:
            file_rows = [by_name]
    if not file_rows:
        frappe.throw(
            _("Supporting Evidence file '{0}' does not exist.").format(evidence),
            frappe.ValidationError,
        )

    private_rows = [r for r in file_rows if int(r.is_private or 0) == 1]
    if not private_rows:
        frappe.throw(
            _("Supporting Evidence must be uploaded as a private file."),
            frappe.ValidationError,
        )

    allowed_targets = {("BOQ Header", doc.boq_header)}
    if not doc.is_new() and doc.name:
        allowed_targets.add(("Progress Measurement", doc.name))

    user = frappe.session.user
    eligible = []
    foreign_only = True
    for file_row in private_rows:
        attached_dt = (file_row.attached_to_doctype or "").strip()
        attached_name = (file_row.attached_to_name or "").strip()
        if attached_dt and (attached_dt, attached_name) not in allowed_targets:
            continue
        foreign_only = False
        if user == "Administrator":
            eligible.append(file_row)
        elif attached_dt:
            if frappe.has_permission("File", "read", doc=file_row.name, user=user):
                eligible.append(file_row)
        elif file_row.owner == user:
            eligible.append(file_row)

    if foreign_only:
        frappe.throw(
            _("Supporting Evidence file belongs to another document and cannot be linked here."),
            frappe.PermissionError,
        )
    if not eligible:
        if any(not (r.attached_to_doctype or "").strip() for r in private_rows):
            frappe.throw(
                _("Unattached private Supporting Evidence file belongs to another user."),
                frappe.PermissionError,
            )
        frappe.throw(
            _("You do not have permission to access the attached Supporting Evidence file."),
            frappe.PermissionError,
        )


def _has_pm_location_column() -> bool:
    try:
        return bool(frappe.db.has_column("Progress Measurement Line", "project_location"))
    except Exception:
        return False


def _location_clause(project_location, values: list) -> str:
    """Return a fixed SQL fragment for the exact balance-key location scope."""
    if project_location is _ANY_LOCATION:
        return ""
    if not _has_pm_location_column():
        return ""
    location = str(project_location or "").strip()
    if location:
        values.append(location)
        return " AND line.project_location = %s"
    return " AND COALESCE(line.project_location, '') = ''"


def _accepted_target_rows(
    boq_item: str,
    boq_item_stage: str | None = None,
    *,
    project_location=_ANY_LOCATION,
    for_update: bool = False,
):
    stage_val = (boq_item_stage or "").strip() or None
    lock_clause = " FOR UPDATE" if for_update else ""
    values: list = [boq_item]
    if stage_val:
        values.append(stage_val)
        sql = (
            "SELECT line.period_qty_delta "
            "FROM `tabProgress Measurement Line` line "
            "INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent "
            "WHERE pm.status = 'Accepted' AND line.boq_item = %s "
            "AND line.boq_item_stage = %s"
        )
    else:
        sql = (
            "SELECT line.period_qty_delta "
            "FROM `tabProgress Measurement Line` line "
            "INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent "
            "WHERE pm.status = 'Accepted' AND line.boq_item = %s "
            "AND (line.boq_item_stage IS NULL OR line.boq_item_stage = '')"
        )
    sql += _location_clause(project_location, values) + lock_clause
    return current_boq_sql(sql, tuple(values), as_dict=True)


def get_accepted_target_decimal(
    boq_item: str,
    boq_item_stage: str | None = None,
    *,
    project_location=_ANY_LOCATION,
    for_update: bool = False,
) -> Decimal:
    rows = _accepted_target_rows(
        boq_item, boq_item_stage, project_location=project_location, for_update=for_update
    )
    total = Decimal("0.00")
    for row in rows:
        total += lm_rules.database_decimal(row.get("period_qty_delta", 0), "Accepted period quantity")
    return total.quantize(lm_rules.TWO_PLACES)


def get_accepted_target_qty(
    boq_item: str,
    boq_item_stage: str | None = None,
    project_location=_ANY_LOCATION,
    *,
    for_update: bool = False,
) -> float:
    """Return authoritative accepted cumulative quantity for ``(boq_item, stage[, unit])``.

    Pass ``project_location`` to scope the balance to one villa key
    (``None``/``''`` for the aggregate key).  Omitting it preserves the legacy
    aggregate-over-all-locations total.  Pass ``for_update=True`` inside
    locking transactions so InnoDB ``REPEATABLE READ`` performs a current read
    that includes freshly committed sheets from other sessions.
    """
    rows = _accepted_target_rows(
        boq_item, boq_item_stage, project_location=project_location, for_update=for_update
    )
    return flt(sum(flt(r.period_qty_delta) for r in rows))


def get_accepted_item_total_qty(boq_item: str, *, for_update: bool = False) -> float:
    """Return total accepted cumulative quantity for ``boq_item`` across ALL stages
    (active + omitted) AND all historical direct-item (un-staged) lines."""
    lock_clause = " FOR UPDATE" if for_update else ""
    rows = current_boq_sql(
        f"""
        SELECT line.period_qty_delta
        FROM `tabProgress Measurement Line` line
        INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
        WHERE pm.status = 'Accepted'
          AND line.boq_item = %s
        {lock_clause}
        """,
        (boq_item,),
        as_dict=True,
    )
    return flt(sum(flt(r.period_qty_delta) for r in rows))


def get_accepted_reversals_for_line(reference_measurement_line: str, *, for_update: bool = False) -> float:
    """Return total accepted negative reversal magnitude already applied against ``reference_measurement_line``."""
    lock_clause = " FOR UPDATE" if for_update else ""
    rows = current_boq_sql(
        f"""
        SELECT line.period_qty_delta
        FROM `tabProgress Measurement Line` line
        INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
        WHERE pm.status = 'Accepted'
          AND line.reference_measurement_line = %s
          AND line.period_qty_delta < 0
        {lock_clause}
        """,
        (reference_measurement_line,),
        as_dict=True,
    )
    return flt(sum(abs(flt(r.period_qty_delta)) for r in rows))


def item_has_active_stages(boq_item: str, *, locking: bool = False) -> bool:
    has_plan_status = frappe.db.has_column("BOQ Item Stage", "stage_plan_status")
    if has_plan_status:
        sql = (
            "SELECT name FROM `tabBOQ Item Stage` WHERE boq_item = %s "
            "AND COALESCE(stage_plan_status, 'Active') != 'Omitted / Closed' LIMIT 1"
        )
        if locking:
            rows = current_boq_sql(sql + " FOR UPDATE", (boq_item,))
        else:
            rows = frappe.db.sql(sql, (boq_item,))
        return bool(rows)
    if locking:
        rows = current_boq_sql(
            "SELECT name FROM `tabBOQ Item Stage` WHERE boq_item = %s LIMIT 1 FOR UPDATE",
            (boq_item,),
            as_dict=True,
        )
        return bool(rows)
    return bool(frappe.db.exists("BOQ Item Stage", {"boq_item": boq_item}))


def _throw_measure_rule(exc: lm_rules.MeasurementRuleError):
    frappe.throw(_(exc.message), frappe.ValidationError)


def _scope_has_location_plan(
    boq_header: str, boq_item: str, boq_item_stage: str | None, *, locking: bool = False
) -> bool:
    stage_key = (boq_item_stage or "").strip()
    queries = []
    if frappe.db.table_exists("Location Plan Standard"):
        queries.append(
            (
                "SELECT `name` FROM `tabLocation Plan Standard` WHERE `boq_header` = %s "
                "AND `boq_item` = %s AND COALESCE(`boq_item_stage`, '') = %s "
                "AND `status` IN ('Approved', 'Superseded') LIMIT 1",
                (boq_header, boq_item, stage_key),
            )
        )
    if frappe.db.table_exists("Location Unit Exception"):
        queries.append(
            (
                "SELECT `name` FROM `tabLocation Unit Exception` WHERE `boq_header` = %s "
                "AND `boq_item` = %s AND COALESCE(`boq_item_stage`, '') = %s "
                "AND `status` = 'Applied' LIMIT 1",
                (boq_header, boq_item, stage_key),
            )
        )
    for sql, values in queries:
        if locking:
            rows = current_boq_sql(sql + " FOR UPDATE", values, as_dict=True)
        else:
            rows = frappe.db.sql(sql, values, as_dict=True)
        if rows:
            return True
    return False


def _resolve_line_policy(
    project: str,
    boq_header: str,
    boq_item: str,
    boq_item_stage: str | None,
    project_location: str | None,
    *,
    measurement_type: str,
    user: str,
    as_of_date=None,
    locking: bool = False,
) -> dict:
    stage_key = (boq_item_stage or "").strip() or None
    location = lm_rules.normalize_location(project_location)
    resolution = policy_service.resolve_policy_for_date(
        boq_header, boq_item, stage_key, as_of_date, locking=locking
    )
    active = resolution.get("policy")
    if active is None:
        has_scope_history = bool(resolution.get("approved_history")) or _scope_has_location_plan(
            boq_header, boq_item, stage_key, locking=locking
        )
        if location or has_scope_history:
            if resolution.get("reason") == "future":
                frappe.throw(
                    _(
                        "No Location Measurement Policy is effective on {0}; the next policy takes effect on {1}."
                    ).format(
                        resolution.get("as_of_date") or "",
                        resolution.get("future_effective_date") or "",
                    ),
                    frappe.ValidationError,
                )
            if resolution.get("withdrawn"):
                frappe.throw(
                    _(
                        "The Location Measurement Policy for this measurement scope has been withdrawn; new work is blocked pending reconciliation."
                    ),
                    frappe.ValidationError,
                )
            frappe.throw(
                _("An active Location Measurement Policy is required for this measurement scope."),
                frappe.ValidationError,
            )
    policy_mode = active.get("measurement_mode") if active else None
    if policy_mode == lm_rules.LOCATION_BASED and not location:
        frappe.throw(
            _("A Location Based policy requires a Project Location for every measurement row."),
            frappe.ValidationError,
        )
    if policy_mode == lm_rules.AGGREGATE and location:
        frappe.throw(
            _("An Aggregate policy does not accept a Project Location."),
            frappe.ValidationError,
        )
    unit = None
    unit_code = ""
    if location:
        if user != "Administrator":
            decision = location_access.resolve_location_access(
                project, boq_header, "read", user, locking=locking
            )
            if not decision.get("allowed"):
                frappe.throw(_("Not permitted."), frappe.PermissionError)
            if not decision.get("full_header") and location not in (decision.get("visible_names") or set()):
                frappe.throw(_("Not permitted."), frappe.PermissionError)
        fields = [
            "name",
            "project",
            "boq_header",
            "location_code",
            "actual_villa_no",
            "title_en",
            "title_ar",
            "status",
        ]
        if locking:
            unit_rows = current_boq_sql(
                "SELECT `name`, `project`, `boq_header`, `location_code`, `actual_villa_no`, "
                "`title_en`, `title_ar`, `status` FROM `tabProject Location` "
                "WHERE `name` = %s FOR UPDATE",
                (location,),
                as_dict=True,
            )
            unit = dict(unit_rows[0]) if unit_rows else None
        else:
            unit = frappe.db.get_value("Project Location", location, fields, as_dict=True)
        if not unit:
            frappe.throw(
                _("Project Location {0} does not exist.").format(location),
                frappe.DoesNotExistError,
            )
        if unit.get("project") != project or unit.get("boq_header") != boq_header:
            frappe.throw(
                _("The selected unit belongs to a different BOQ Header/model."),
                frappe.ValidationError,
            )
        historical_correction = measurement_type == "Dated Adjustment / Correction"
        if not historical_correction and unit.get("status") != "Active":
            frappe.throw(_("The selected unit is inactive."), frappe.ValidationError)
        unit_code = str(unit.get("location_code") or location)
    return {
        "policy": active,
        "policy_mode": policy_mode,
        "project_location": location or None,
        "unit": unit,
        "unit_code": unit_code,
    }


def _resolve_basis_snapshot(
    boq_header: str,
    boq_item: str,
    boq_item_stage: str | None,
    project_location: str | None,
    entry_mode: str,
    *,
    stage_row,
    item_name: str,
    period_cutoff_date,
    locking: bool = False,
) -> Decimal:
    if entry_mode not in lm_rules.PERCENT_MODES:
        return lm_rules.ZERO
    as_of = str(period_cutoff_date or nowdate())[:10]
    try:
        if entry_mode == lm_rules.ENTRY_PERCENT_ITEM:
            value = get_effective_planning_qty(item_name, as_of_date=as_of)
            basis = lm_rules.database_decimal(value, "BOQ Item effective planned quantity")
        elif entry_mode == lm_rules.ENTRY_PERCENT_STAGE:
            basis = lm_rules.database_decimal(
                stage_row.get("planned_qty") if stage_row else 0, "BOQ Item Stage planned quantity"
            )
        else:
            if not project_location:
                raise lm_rules.MeasurementRuleError(
                    "location_required", "Unit percentage entries require a Project Location."
                )
            from construction.services import location_plans

            resolved = location_plans.resolve_unit_effective_plan(
                boq_header,
                boq_item,
                boq_item_stage,
                project_location,
                as_of,
                locking=locking,
            )
            if not resolved.get("applicable") or resolved.get("reason") != "applicable":
                raise lm_rules.MeasurementRuleError(
                    "unit_plan_unavailable",
                    "Percentage entry requires an applicable unit effective plan for the selected Project Location.",
                )
            basis = lm_rules.parse_raw_decimal(
                resolved.get("effective_qty"), "Unit effective plan", allow_negative=False
            )
        if basis is None or basis <= lm_rules.ZERO:
            raise lm_rules.MeasurementRuleError(
                "basis_nonpositive",
                "Percentage entry requires a positive planned basis quantity.",
            )
        return basis
    except lm_rules.MeasurementRuleError:
        raise
    except frappe.ValidationError:
        raise
    except Exception as exc:
        frappe.throw(
            _("Percentage entry requires a valid planned basis quantity."),
            frappe.ValidationError,
        )
        raise exc


def resolve_reference_line(doc, line, idx: int, *, locking: bool = False):
    """Resolve and validate the exact original Accepted Progress Measurement Line for a correction.

    Unit-scoped lines must match the referenced line's immutable
    ``project_location`` (both blank for aggregate, or the identical unit ID);
    the legacy aggregate format stays valid.  ``locking=True`` uses current
    locking reads under the canonical lock order during QS acceptance.
    """
    ref_pm_name = (line.reference_measurement or "").strip()
    if not ref_pm_name:
        frappe.throw(
            _("Row {0}: Reference Measurement is required for Dated Adjustment / Correction.").format(idx),
            frappe.ValidationError,
        )

    if locking:
        pm_rows = current_boq_sql(
            "SELECT `name`, `project`, `boq_header`, `status` FROM `tabProgress Measurement` "
            "WHERE `name` = %s FOR UPDATE",
            (ref_pm_name,),
            as_dict=True,
        )
        ref_pm = pm_rows[0] if pm_rows else None
    else:
        ref_pm = frappe.db.get_value(
            "Progress Measurement",
            ref_pm_name,
            ["name", "project", "boq_header", "status"],
            as_dict=True,
        )
    if not ref_pm:
        frappe.throw(
            _("Row {0}: Reference Measurement '{1}' does not exist.").format(idx, ref_pm_name),
            frappe.DoesNotExistError,
        )
    if frappe.session.user != "Administrator" and not frappe.has_permission(
        "Progress Measurement", "read", doc=ref_pm_name
    ):
        frappe.throw(
            _("Not permitted to access Reference Measurement '{0}'.").format(ref_pm_name),
            frappe.PermissionError,
        )
    if ref_pm.status != "Accepted":
        frappe.throw(
            _("Row {0}: Reference Measurement '{1}' must be Accepted before it can be corrected.").format(
                idx, ref_pm_name
            ),
            frappe.ValidationError,
        )
    if ref_pm.boq_header != doc.boq_header or ref_pm.project != doc.project:
        frappe.throw(
            _("Row {0}: Reference Measurement '{1}' does not belong to BOQ Header '{2}'.").format(
                idx, ref_pm_name, doc.boq_header
            ),
            frappe.ValidationError,
        )

    has_loc_col = _has_pm_location_column()
    ref_fields = [
        "name",
        "parent",
        "boq_item",
        "boq_item_stage",
        "period_qty_delta",
        "execution_node",
    ]
    if has_loc_col:
        ref_fields.append("project_location")
    line_location = lm_rules.normalize_location(getattr(line, "project_location", None))

    ref_line_name = (line.reference_measurement_line or "").strip()
    if ref_line_name:
        if locking and has_loc_col:
            ref_rows = current_boq_sql(
                "SELECT `name`, `parent`, `boq_item`, `boq_item_stage`, `period_qty_delta`, "
                "`execution_node`, `project_location` FROM `tabProgress Measurement Line` "
                "WHERE `name` = %s FOR UPDATE",
                (ref_line_name,),
                as_dict=True,
            )
            ref_line = ref_rows[0] if ref_rows else None
        elif locking:
            ref_rows = current_boq_sql(
                "SELECT `name`, `parent`, `boq_item`, `boq_item_stage`, `period_qty_delta`, "
                "`execution_node` FROM `tabProgress Measurement Line` WHERE `name` = %s FOR UPDATE",
                (ref_line_name,),
                as_dict=True,
            )
            ref_line = ref_rows[0] if ref_rows else None
        else:
            ref_line = frappe.db.get_value(
                "Progress Measurement Line",
                ref_line_name,
                ref_fields,
                as_dict=True,
            )
        if not ref_line or ref_line.parent != ref_pm_name:
            frappe.throw(
                _("Row {0}: Reference Measurement Line '{1}' does not belong to '{2}'.").format(
                    idx, ref_line_name, ref_pm_name
                ),
                frappe.ValidationError,
            )
    else:
        filters = {"parent": ref_pm_name, "period_qty_delta": (">", 0)}
        if (line.boq_item or "").strip():
            filters["boq_item"] = line.boq_item.strip()
        if (line.boq_item_stage or "").strip():
            filters["boq_item_stage"] = line.boq_item_stage.strip()
        if locking:
            sql = (
                "SELECT `name`, `parent`, `boq_item`, `boq_item_stage`, `period_qty_delta`, "
                "`execution_node`"
                + (", `project_location`" if has_loc_col else "")
                + " FROM `tabProgress Measurement Line` WHERE `parent` = %s "
                "AND `period_qty_delta` > 0"
            )
            values: list = [ref_pm_name]
            if (line.boq_item or "").strip():
                sql += " AND `boq_item` = %s"
                values.append(line.boq_item.strip())
            if (line.boq_item_stage or "").strip():
                sql += " AND `boq_item_stage` = %s"
                values.append(line.boq_item_stage.strip())
            sql += " FOR UPDATE"
            candidates = current_boq_sql(sql, tuple(values), as_dict=True)
        else:
            candidates = frappe.get_all(
                "Progress Measurement Line",
                filters=filters,
                fields=ref_fields,
            )
        if not candidates and (line.boq_item or "").strip() and not (line.boq_item_stage or "").strip():
            # Fallback to direct-item line only
            if has_loc_col:
                candidates = frappe.db.sql(
                    """
                    SELECT name, parent, boq_item, boq_item_stage, period_qty_delta,
                           execution_node, project_location
                    FROM `tabProgress Measurement Line`
                    WHERE parent = %s
                      AND boq_item = %s
                      AND (boq_item_stage IS NULL OR boq_item_stage = '')
                      AND period_qty_delta > 0
                    """,
                    (ref_pm_name, line.boq_item.strip()),
                    as_dict=True,
                )
            else:
                candidates = frappe.db.sql(
                    """
                    SELECT name, parent, boq_item, boq_item_stage, period_qty_delta, execution_node
                    FROM `tabProgress Measurement Line`
                    WHERE parent = %s
                      AND boq_item = %s
                      AND (boq_item_stage IS NULL OR boq_item_stage = '')
                      AND period_qty_delta > 0
                    """,
                    (ref_pm_name, line.boq_item.strip()),
                    as_dict=True,
                )
        candidates = [
            row
            for row in (candidates or ())
            if lm_rules.reference_locations_match(
                line_location, row.get("project_location") if has_loc_col else ""
            )
        ]
        if len(candidates) != 1:
            frappe.throw(
                _(
                    "Row {0}: Could not uniquely resolve the original Accepted line on '{1}'. Specify Reference Measurement Line explicitly."
                ).format(idx, ref_pm_name),
                frappe.ValidationError,
            )
        ref_line = candidates[0]

    if flt(ref_line.period_qty_delta) <= TOLERANCE:
        frappe.throw(
            _("Row {0}: Corrections must reference an Accepted line with positive quantity.").format(idx),
            frappe.ValidationError,
        )
    if (line.boq_item or "").strip() and line.boq_item.strip() != ref_line.boq_item:
        frappe.throw(
            _("Row {0}: BOQ Item does not match the referenced Accepted line.").format(idx),
            frappe.ValidationError,
        )
    ref_stage = (ref_line.boq_item_stage or "").strip() or None
    if (line.boq_item_stage or "").strip() and line.boq_item_stage.strip() != ref_stage:
        frappe.throw(
            _("Row {0}: BOQ Item Stage does not match the referenced Accepted line.").format(idx),
            frappe.ValidationError,
        )
    ref_location = lm_rules.normalize_location(ref_line.get("project_location") if has_loc_col else "")
    if not lm_rules.reference_locations_match(line_location, ref_location):
        frappe.throw(
            _("Row {0}: Project Location does not match the referenced Accepted line.").format(idx),
            frappe.ValidationError,
        )
    return ref_line


def compute_line_values(
    entry_mode: str,
    entered_value: float,
    previous_accepted_qty: float,
    stage_planned_qty: float,
    has_stage: bool,
    idx: int,
    *,
    entered_value_raw=None,
    basis_qty=None,
    policy_mode: str | None = None,
    project_location: str | None = None,
    measurement_type: str = "Regular Period",
) -> dict:
    """Compute exact line values while preserving the legacy float path."""
    if entry_mode not in VALID_ENTRY_MODES:
        frappe.throw(_("Row {0}: Invalid Entry Mode '{1}'.").format(idx, entry_mode), frappe.ValidationError)
    has_location = bool(lm_rules.normalize_location(project_location))
    # Legacy non-policy aggregate rows keep their historical float path even
    # when the client mirrors the grid text into entered_value_raw so governed
    # rows can be validated strictly before coercion.
    legacy_path = policy_mode is None and entry_mode in lm_rules.LEGACY_ENTRY_MODES and not has_location
    if legacy_path:
        val = flt(entered_value)
        prev = flt(previous_accepted_qty)
        if entry_mode == "Incremental":
            delta = val
        elif entry_mode == "Cumulative":
            if val < -TOLERANCE:
                frappe.throw(
                    _("Row {0}: Cumulative entered value cannot be negative.").format(idx),
                    frappe.ValidationError,
                )
            delta = val - prev
        else:
            if not has_stage:
                frappe.throw(
                    _(
                        "Row {0}: 'Percent of Stage Planned' is only allowed when a BOQ Item Stage is selected."
                    ).format(idx),
                    frappe.ValidationError,
                )
            if flt(stage_planned_qty) <= TOLERANCE:
                frappe.throw(
                    _(
                        "Row {0}: 'Percent of Stage Planned' requires a Stage with positive planned quantity."
                    ).format(idx),
                    frappe.ValidationError,
                )
            if val < -TOLERANCE:
                frappe.throw(
                    _("Row {0}: Percentage entered value cannot be negative.").format(idx),
                    frappe.ValidationError,
                )
            target_cum = (val / 100.0) * flt(stage_planned_qty)
            delta = target_cum - prev
        return {
            "raw": None,
            "raw_decimal": None,
            "previous_accepted_qty": Decimal(str(prev)),
            "target_cumulative": Decimal(str(prev + delta)),
            "delta": Decimal(str(delta)),
            "resulting_cumulative_qty": Decimal(str(prev + delta)),
            "is_explicit_zero": bool(flt(entered_value) == 0),
            "contributes_financially": True,
            "legacy_path": True,
        }

    raw_value = entered_value_raw
    if raw_value is None or str(raw_value).strip() == "":
        raw_value = entered_value
    basis_value = basis_qty if basis_qty is not None else stage_planned_qty
    try:
        computed = lm_rules.compute_entry(
            entry_mode,
            raw_value,
            previous_accepted_qty,
            has_stage=has_stage,
            policy_mode=policy_mode,
            has_project_location=has_location,
            stage_planned_qty=stage_planned_qty,
            basis_qty=basis_value,
            measurement_type=measurement_type,
        )
    except lm_rules.MeasurementRuleError as exc:
        if exc.code == "invalid_entry_mode":
            frappe.throw(
                _("Row {0}: Invalid Entry Mode '{1}'.").format(idx, entry_mode), frappe.ValidationError
            )
        if exc.code in ("target_type", "policy_scope", "location_required", "policy_required"):
            frappe.throw(_("Row {0}: {1}").format(idx, exc.message), frappe.ValidationError)
        frappe.throw(_("Row {0}: {1}").format(idx, exc.message), frappe.ValidationError)
    computed["legacy_path"] = False
    return computed


def compute_line_delta(
    entry_mode: str,
    entered_value: float,
    previous_accepted_qty: float,
    stage_planned_qty: float,
    has_stage: bool,
    idx: int,
    *,
    entered_value_raw=None,
    basis_qty=None,
    policy_mode: str | None = None,
    project_location: str | None = None,
    measurement_type: str = "Regular Period",
):
    values = compute_line_values(
        entry_mode,
        entered_value,
        previous_accepted_qty,
        stage_planned_qty,
        has_stage,
        idx,
        entered_value_raw=entered_value_raw,
        basis_qty=basis_qty,
        policy_mode=policy_mode,
        project_location=project_location,
        measurement_type=measurement_type,
    )
    return float(values["delta"])


def _assert_line_baseline_current(
    line,
    idx: int,
    ctx: dict,
    live_prev_dec: Decimal,
    *,
    compare_legacy_prior: bool = True,
    entry_mode_override: str | None = None,
    measurement_type: str = "Regular Period",
) -> None:
    """Reject a silently rebased prior balance, percentage basis or policy version.

    Shared by submit, draft-update and QS acceptance so an operator's explicit
    edit can never be recalculated against a different accepted balance after
    it was loaded/saved.
    """
    policy = ctx.get("policy")
    policy_mode = ctx.get("policy_mode")
    current_version = cint(policy.get("policy_version")) if policy else 0
    stored_version = cint(getattr(line, "measurement_policy_version", 0) or 0)
    entry_mode = entry_mode_override or getattr(line, "entry_mode", None)
    if policy is not None and stored_version != current_version:
        frappe.throw(
            _(
                "Row {0}: Stale measurement policy version ({1} vs {2}). Reject and re-submit for fresh review."
            ).format(idx, stored_version, current_version),
            frappe.ValidationError,
        )
    if policy is None and stored_version:
        frappe.throw(
            _(
                "Row {0}: Stale measurement policy — the policy is no longer effective for the measurement date. Reject and re-submit for fresh review."
            ).format(idx),
            frappe.ValidationError,
        )
    stored_prev_dec = None
    prior_basis_relevant = measurement_type != "Dated Adjustment / Correction" or entry_mode in (
        "Cumulative",
        "Percent of Item Planned",
        "Percent of Stage Planned",
        "Percent of Unit Item Plan",
        "Percent of Unit Stage Plan",
    )
    if policy is not None and policy_mode != lm_rules.EVIDENCE_ONLY and prior_basis_relevant:
        stored_prev_dec = lm_rules.database_decimal(
            getattr(line, "previous_accepted_qty", 0) or 0,
            "Stored previous accepted quantity",
        )
        if stored_prev_dec != live_prev_dec:
            frappe.throw(
                _(
                    "Row {0}: Stale {1} measurement basis — accepted balance changed from {2} to {3}. Reject and re-submit for fresh review."
                ).format(
                    idx,
                    entry_mode,
                    lm_rules.format_2dp(stored_prev_dec),
                    lm_rules.format_2dp(live_prev_dec),
                ),
                frappe.ValidationError,
            )
    elif (
        policy is None
        and compare_legacy_prior
        and entry_mode
        in (
            "Cumulative",
            "Percent of Item Planned",
            "Percent of Stage Planned",
            "Percent of Unit Item Plan",
            "Percent of Unit Stage Plan",
        )
    ):
        stored_prev_dec = lm_rules.database_decimal(
            getattr(line, "previous_accepted_qty", 0) or 0,
            "Stored previous accepted quantity",
        )
        if abs(flt(stored_prev_dec) - flt(live_prev_dec)) > TOLERANCE:
            frappe.throw(
                _(
                    "Row {0}: Stale {1} measurement basis — accepted balance changed from {2} to {3}. Reject and re-submit for fresh review."
                ).format(
                    idx,
                    entry_mode,
                    lm_rules.format_2dp(stored_prev_dec),
                    lm_rules.format_2dp(live_prev_dec),
                ),
                frappe.ValidationError,
            )
    if entry_mode in lm_rules.PERCENT_MODES:
        if entry_mode == "Percent of Stage Planned" and policy is None:
            live_basis = lm_rules.database_decimal(
                ctx.get("stage_planned"), "BOQ Item Stage planned quantity"
            )
            stored_basis = lm_rules.database_decimal(
                getattr(line, "stage_planned_qty_snapshot", 0) or 0,
                "Stored stage planned quantity",
            )
        else:
            live_basis = lm_rules.database_decimal(ctx.get("basis"), "Percentage basis quantity")
            stored_basis = lm_rules.database_decimal(
                getattr(line, "basis_qty_snapshot", 0) or 0,
                "Stored percentage basis quantity",
            )
        if stored_basis != live_basis:
            frappe.throw(
                _(
                    "Row {0}: Stale percentage measurement basis — planned basis changed from {1} to {2}. Reject and re-submit for fresh review."
                ).format(
                    idx,
                    lm_rules.format_2dp(stored_basis),
                    lm_rules.format_2dp(live_basis),
                ),
                frappe.ValidationError,
            )


def _assert_measurement_lines_current(doc, *, locking: bool = False) -> None:
    """Current-read baseline validation used by submit before freezing a sheet."""
    lines = list(doc.lines or [])
    if locking and lines:
        item_ids = sorted({line.boq_item for line in lines if line.boq_item})
        stage_ids = sorted(
            {
                str(getattr(line, "boq_item_stage", "") or "").strip()
                for line in lines
                if str(getattr(line, "boq_item_stage", "") or "").strip()
            }
        )
        current_boq_sql(
            "SELECT name FROM `tabProject` WHERE name = %s FOR UPDATE",
            (doc.project,),
        )
        if frappe.db.table_exists("Execution Breakdown Node"):
            current_boq_sql(
                "SELECT name FROM `tabExecution Breakdown Node` WHERE project = %s "
                "ORDER BY name ASC FOR UPDATE",
                (doc.project,),
                as_dict=True,
            )
        if frappe.db.table_exists("Project Location"):
            current_boq_sql(
                "SELECT name FROM `tabProject Location` WHERE project = %s " "ORDER BY name ASC FOR UPDATE",
                (doc.project,),
                as_dict=True,
            )
        if item_ids:
            current_boq_sql(
                "SELECT name FROM `tabBOQ Item` WHERE name IN %s ORDER BY name ASC FOR UPDATE WAIT 5",
                (tuple(item_ids),),
            )
        current_boq_sql(
            "SELECT name, project, status FROM `tabBOQ Header` WHERE name = %s FOR UPDATE WAIT 5",
            (doc.boq_header,),
            as_dict=True,
        )
        if stage_ids:
            current_boq_sql(
                "SELECT name, planned_qty, stage_plan_status, execution_node "
                "FROM `tabBOQ Item Stage` WHERE name IN %s ORDER BY name ASC FOR UPDATE",
                (tuple(stage_ids),),
            )
        if item_ids:
            if frappe.db.table_exists("Location Plan Standard"):
                current_boq_sql(
                    "SELECT name FROM `tabLocation Plan Standard` WHERE boq_item IN %s "
                    "ORDER BY name ASC FOR UPDATE",
                    (tuple(item_ids),),
                    as_dict=True,
                )
            if frappe.db.table_exists("Location Unit Exception"):
                current_boq_sql(
                    "SELECT name FROM `tabLocation Unit Exception` WHERE boq_item IN %s "
                    "ORDER BY name ASC FOR UPDATE",
                    (tuple(item_ids),),
                    as_dict=True,
                )
            if frappe.db.table_exists("Location Measurement Policy"):
                current_boq_sql(
                    "SELECT name FROM `tabLocation Measurement Policy` WHERE boq_header = %s "
                    "ORDER BY name ASC FOR UPDATE",
                    (doc.boq_header,),
                    as_dict=True,
                )
    user = frappe.session.user
    allowed_nodes = _get_allowed_execution_nodes_for_user(user)
    for idx, line in enumerate(lines, start=1):
        ctx = _resolve_line_context(
            doc,
            line,
            idx,
            user=user,
            allowed_nodes=allowed_nodes,
            locking=locking,
        )
        live_prev_dec = get_accepted_target_decimal(
            line.boq_item,
            ctx.get("stage_id"),
            project_location=ctx.get("project_location") or None,
            for_update=locking,
        )
        _assert_line_baseline_current(line, idx, ctx, live_prev_dec, measurement_type=doc.measurement_type)


def _resolve_line_context(
    doc,
    line,
    idx: int,
    *,
    user: str,
    allowed_nodes,
    locking: bool = False,
) -> dict:
    """Validate and snapshot one measurement row's scope, policy and basis.

    Shared by Draft validation and locked QS acceptance so item/stage/unit/
    policy/target-type rules cannot drift between the two paths.
    """
    if not (line.boq_item or "").strip():
        frappe.throw(_("Row {0}: BOQ Item is required.").format(idx), frappe.ValidationError)
    if locking:
        item_rows = current_boq_sql(
            "SELECT `name`, `boq_header`, `structure`, `unit`, `planned_execution_node`, "
            "`last_quantity_revision` FROM `tabBOQ Item` WHERE `name` = %s FOR UPDATE WAIT 5",
            (line.boq_item,),
            as_dict=True,
        )
        item = item_rows[0] if item_rows else None
    else:
        item = frappe.db.get_value(
            "BOQ Item",
            line.boq_item,
            [
                "name",
                "boq_header",
                "structure",
                "unit",
                "planned_execution_node",
                "last_quantity_revision",
            ],
            as_dict=True,
        )
    if not item:
        frappe.throw(
            _("Row {0}: BOQ Item '{1}' does not exist.").format(idx, line.boq_item),
            frappe.DoesNotExistError,
        )
    if item.boq_header != doc.boq_header:
        frappe.throw(
            _("Row {0}: BOQ Item '{1}' does not belong to BOQ Header '{2}'.").format(
                idx, line.boq_item, doc.boq_header
            ),
            frappe.ValidationError,
        )
    stage_id = (line.boq_item_stage or "").strip() or None
    if doc.measurement_type != "Dated Adjustment / Correction":
        has_active = item_has_active_stages(item.name, locking=locking)
        if has_active and not stage_id:
            frappe.throw(
                _("Row {0}: BOQ Item '{1}' has active stages — select a BOQ Item Stage.").format(
                    idx, item.name
                ),
                frappe.ValidationError,
            )
        if not has_active and stage_id:
            frappe.throw(
                _("Row {0}: BOQ Item '{1}' is un-staged — leave BOQ Item Stage blank.").format(
                    idx, item.name
                ),
                frappe.ValidationError,
            )
    stage_planned = 0.0
    stage_row = None
    exec_node = item.planned_execution_node or None
    if stage_id:
        st_cols = ["boq_item", "boq_header", "planned_qty", "execution_node"]
        if frappe.db.has_column("BOQ Item Stage", "stage_plan_status"):
            st_cols.append("stage_plan_status")
        if locking:
            if frappe.db.has_column("BOQ Item Stage", "stage_plan_status"):
                st_rows = current_boq_sql(
                    "SELECT `boq_item`, `boq_header`, `planned_qty`, `execution_node`, "
                    "`stage_plan_status` FROM `tabBOQ Item Stage` WHERE `name` = %s FOR UPDATE",
                    (stage_id,),
                    as_dict=True,
                )
            else:
                st_rows = current_boq_sql(
                    "SELECT `boq_item`, `boq_header`, `planned_qty`, `execution_node` "
                    "FROM `tabBOQ Item Stage` WHERE `name` = %s FOR UPDATE",
                    (stage_id,),
                    as_dict=True,
                )
            st_row = st_rows[0] if st_rows else None
        else:
            st_row = frappe.db.get_value("BOQ Item Stage", stage_id, st_cols, as_dict=True)
        if not st_row or st_row.boq_item != item.name or st_row.boq_header != doc.boq_header:
            frappe.throw(
                _("Row {0}: BOQ Item Stage '{1}' does not belong to BOQ Item '{2}'.").format(
                    idx, stage_id, item.name
                ),
                frappe.ValidationError,
            )
        if (
            doc.measurement_type != "Dated Adjustment / Correction"
            and (st_row.get("stage_plan_status") or "Active") == "Omitted / Closed"
        ):
            frappe.throw(
                _("Row {0}: BOQ Item Stage '{1}' is Omitted / Closed.").format(idx, stage_id),
                frappe.ValidationError,
            )
        stage_planned = flt(st_row.planned_qty)
        stage_row = dict(st_row)
        exec_node = st_row.execution_node or None
    if exec_node and allowed_nodes is not None and exec_node not in allowed_nodes:
        frappe.throw(
            _("Not permitted to access Execution Location '{0}'.").format(exec_node),
            frappe.PermissionError,
        )
    resolved = _resolve_line_policy(
        doc.project,
        doc.boq_header,
        item.name,
        stage_id,
        getattr(line, "project_location", None),
        measurement_type=doc.measurement_type,
        user=user,
        as_of_date=getattr(doc, "measurement_date", None) or getattr(doc, "period_cutoff_date", None),
        locking=locking,
    )
    policy = resolved["policy"]
    policy_mode = resolved["policy_mode"]
    project_location = resolved["project_location"]
    try:
        lm_rules.validate_entry_mode(
            line.entry_mode,
            has_stage=bool(stage_id),
            policy_mode=policy_mode,
            has_project_location=bool(project_location),
        )
    except lm_rules.MeasurementRuleError as exc:
        if exc.code == "invalid_entry_mode":
            frappe.throw(
                _("Row {0}: Invalid Entry Mode '{1}'.").format(idx, line.entry_mode),
                frappe.ValidationError,
            )
        frappe.throw(_("Row {0}: {1}").format(idx, exc.message), frappe.ValidationError)
    basis = _resolve_basis_snapshot(
        doc.boq_header,
        item.name,
        stage_id,
        project_location,
        line.entry_mode,
        stage_row=stage_row,
        item_name=item.name,
        period_cutoff_date=doc.period_cutoff_date or doc.measurement_date,
        locking=locking,
    )
    _assert_line_state_allowed(
        doc.project,
        doc.boq_header,
        item.name,
        stage_id,
        project_location=project_location,
        policy=policy,
        locking=locking,
    )
    return {
        "item": dict(item),
        "stage_id": stage_id,
        "stage_row": stage_row,
        "stage_planned": stage_planned,
        "exec_node": exec_node,
        "policy": policy,
        "policy_mode": policy_mode,
        "project_location": project_location,
        "unit": resolved["unit"],
        "unit_code": resolved["unit_code"],
        "basis": basis,
    }


def _assert_line_state_allowed(
    project: str,
    boq_header: str,
    boq_item: str,
    boq_item_stage: str | None,
    *,
    project_location: str | None = None,
    policy: dict | None = None,
    locking: bool = False,
) -> None:
    if policy is not None or project_location:
        location_service.assert_new_location_work_allowed(
            project, boq_header, boq_item, boq_item_stage, locking=locking
        )
    else:
        location_service.assert_aggregate_fallback_allowed(
            project, boq_header, boq_item, boq_item_stage, locking=locking
        )


def recompute_measured_rollups(boq_header: str, *, boq_items: set[str] | list[str] | None = None) -> dict:
    """Recompute cached ``BOQ Item Stage.measured_executed_qty`` and ``BOQ Item.quantity_executed``
    strictly from ``Accepted`` Progress Measurement Lines.

    Returns certification discrepancies (stages where ``certified_qty > measured_executed_qty``)
    while preserving ``certified_qty`` and ``Certified`` / ``On Hold`` states untouched.
    """
    if boq_items is not None:
        item_list = sorted({str(x) for x in boq_items if x})
    else:
        item_list = sorted(frappe.get_all("BOQ Item", {"boq_header": boq_header}, pluck="name"))

    if not item_list:
        return {"updated_stages": 0, "updated_items": 0, "certification_discrepancies": []}

    stage_rows = current_boq_sql(
        """
        SELECT name, boq_item, planned_qty, measured_executed_qty, certified_qty,
               stage_status, percent_complete
        FROM `tabBOQ Item Stage`
        WHERE boq_item IN %s
        ORDER BY name ASC
        FOR UPDATE
        """,
        (tuple(item_list),),
        as_dict=True,
    )

    accepted_line_rows = current_boq_sql(
        """
        SELECT line.boq_item, line.boq_item_stage, line.period_qty_delta
        FROM `tabProgress Measurement Line` line
        INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
        WHERE pm.status = 'Accepted'
          AND line.boq_item IN %s
        FOR UPDATE
        """,
        (tuple(item_list),),
        as_dict=True,
    )
    accepted_by_stage: dict[str, Decimal] = {}
    accepted_by_item: dict[str, Decimal] = {}
    for r in accepted_line_rows:
        delta = Decimal(str(r.period_qty_delta if r.period_qty_delta not in (None, "") else 0))
        accepted_by_item[r.boq_item] = accepted_by_item.get(r.boq_item, lm_rules.ZERO) + delta
        if r.boq_item_stage:
            accepted_by_stage[r.boq_item_stage] = (
                accepted_by_stage.get(r.boq_item_stage, lm_rules.ZERO) + delta
            )
    accepted_by_stage = {k: float(max(lm_rules.ZERO, v)) for k, v in accepted_by_stage.items()}
    accepted_by_item = {k: float(max(lm_rules.ZERO, v)) for k, v in accepted_by_item.items()}

    has_over_plan = frappe.db.has_column("BOQ Item Stage", "over_plan_qty")
    cert_discrepancies = []
    updated_stages = 0

    with _progress_rollup_context(boq_header):
        for st in stage_rows:
            measured = flt(accepted_by_stage.get(st.name, 0.0))
            planned = flt(st.planned_qty)
            certified = flt(st.certified_qty)
            if planned > TOLERANCE:
                pct = min(100.0, flt(measured / planned * 100.0, 2))
            elif measured > TOLERANCE:
                pct = 100.0
            else:
                pct = 0.0

            new_status = st.stage_status or "Not Started"
            if new_status not in ("On Hold", "Certified"):
                if measured <= TOLERANCE:
                    new_status = "Not Started"
                elif planned > TOLERANCE and measured >= planned - TOLERANCE:
                    new_status = "Completed"
                else:
                    new_status = "In Progress"

            updates = {
                "measured_executed_qty": measured,
                "percent_complete": pct,
                "stage_status": new_status,
            }
            if has_over_plan:
                updates["over_plan_qty"] = max(0.0, measured - planned)

            frappe.db.set_value("BOQ Item Stage", st.name, updates, update_modified=False)
            updated_stages += 1

            if certified > measured + TOLERANCE:
                cert_discrepancies.append(
                    {
                        "boq_item": st.boq_item,
                        "boq_item_stage": st.name,
                        "measured_executed_qty": measured,
                        "certified_qty": certified,
                        "discrepancy_qty": flt(certified - measured),
                    }
                )

        updated_items = 0
        for item_name in item_list:
            item_measured = flt(accepted_by_item.get(item_name, 0.0))
            frappe.db.set_value(
                "BOQ Item", item_name, "quantity_executed", item_measured, update_modified=False
            )
            updated_items += 1

    return {
        "updated_stages": updated_stages,
        "updated_items": updated_items,
        "certification_discrepancies": cert_discrepancies,
    }


def submit_progress_measurement(name: str) -> dict:
    """Transition a Draft Progress Measurement to Submitted (freezes lines & evidence)."""
    if not name or not frappe.db.exists("Progress Measurement", name):
        frappe.throw(_("Progress Measurement {0} does not exist.").format(name), frappe.DoesNotExistError)

    doc = frappe.get_doc("Progress Measurement", name, for_update=True)
    enforce_site_measurement_authority(doc.boq_header, project=doc.project)

    if doc.status == "Submitted":
        return {
            "success": True,
            "already_submitted": True,
            "progress_measurement": doc.name,
            "status": doc.status,
            "submitted_by": doc.submitted_by,
            "submitted_on": str(doc.submitted_on) if doc.submitted_on else None,
        }
    if doc.status != "Draft":
        frappe.throw(
            _("Only a Draft Progress Measurement can be submitted (current status: {0}).").format(doc.status),
            frappe.ValidationError,
        )

    validate_supporting_evidence(doc)
    # Freeze only a sheet whose stored prior balances, percentage bases and
    # effective policy are still current.  Never let submit silently rebase a
    # stale draft against newly accepted work or a superseded plan/policy.
    _assert_measurement_lines_current(doc, locking=True)

    doc.status = "Submitted"
    doc.submitted_by = frappe.session.user
    doc.submitted_on = now()
    with _pm_transition_context(doc.name):
        doc.save(ignore_permissions=True)

    return {
        "success": True,
        "already_submitted": False,
        "progress_measurement": doc.name,
        "status": doc.status,
        "submitted_by": doc.submitted_by,
        "submitted_on": str(doc.submitted_on),
    }


def _assert_accept_full_header(doc, *, locking: bool = False) -> None:
    """FD21-REV-03: QS acceptance requires complete BOQ Header read scope."""
    user = frappe.session.user
    if user == "Administrator":
        return
    decision = location_access.resolve_location_access(
        doc.project, doc.boq_header, "read", user, locking=locking
    )
    if not decision.get("allowed") or not decision.get("full_header"):
        frappe.throw(
            _("QS acceptance requires full BOQ Header read scope across all Project Locations."),
            frappe.PermissionError,
        )


def accept_progress_measurement(name: str) -> dict:
    """Lock targets, enforce SoD/scope/suspension, recheck stale prior/plan/policy
    with current reads, accept atomically, and update Stage/Item rollups."""
    if not name or not frappe.db.exists("Progress Measurement", name):
        frappe.throw(_("Progress Measurement {0} does not exist.").format(name), frappe.DoesNotExistError)

    initial = frappe.db.get_value(
        "Progress Measurement",
        name,
        ["name", "project", "boq_header", "status", "submitted_by"],
        as_dict=True,
    )
    if not initial:
        frappe.throw(_("Progress Measurement {0} does not exist.").format(name), frappe.DoesNotExistError)

    # Pre-check P1-Q1 + SoD before taking locks (re-verified under lock below)
    enforce_qs_review_authority(initial, action_label="accept")
    _assert_accept_full_header(initial, locking=False)

    target_fields = ["boq_item", "boq_item_stage", "reference_measurement"]
    if _has_pm_location_column():
        target_fields.append("project_location")
    line_targets = frappe.get_all(
        "Progress Measurement Line",
        filters={"parent": name},
        fields=target_fields,
    )
    item_ids = sorted({r.get("boq_item") for r in line_targets if r.get("boq_item")})
    stage_ids = sorted({r.get("boq_item_stage") for r in line_targets if r.get("boq_item_stage")})
    ref_pm_ids = sorted(
        {r.get("reference_measurement") for r in line_targets if r.get("reference_measurement")}
    )
    location_ids = sorted(
        {
            str(r.get("project_location") or "").strip()
            for r in line_targets
            if str(r.get("project_location") or "").strip()
        }
    )

    # Canonical FD-21 §3.4 lock order:
    # 1. Project -> 2. Execution Breakdown Node -> 3. Project Location (sorted)
    # -> 4. BOQ Items (sorted, WAIT 5) -> 5. BOQ Header (WAIT 5)
    # -> 6. BOQ Item Stages (sorted) -> 7. Location Plan Standard /
    # Location Unit Exception / Location Measurement Policy (sorted)
    # -> 8. Referenced + current Progress Measurements (sorted).
    current_boq_sql(
        "SELECT name FROM `tabProject` WHERE name = %s FOR UPDATE",
        (initial.project,),
    )
    if frappe.db.table_exists("Execution Breakdown Node"):
        current_boq_sql(
            "SELECT name FROM `tabExecution Breakdown Node` WHERE project = %s ORDER BY name ASC FOR UPDATE",
            (initial.project,),
            as_dict=True,
        )
    if frappe.db.table_exists("Project Location"):
        current_boq_sql(
            "SELECT name FROM `tabProject Location` WHERE project = %s ORDER BY name ASC FOR UPDATE",
            (initial.project,),
            as_dict=True,
        )
    if item_ids:
        current_boq_sql(
            "SELECT name FROM `tabBOQ Item` WHERE name IN %s ORDER BY name ASC FOR UPDATE WAIT 5",
            (tuple(item_ids),),
        )
    locked_headers = current_boq_sql(
        "SELECT name, project, status FROM `tabBOQ Header` WHERE name = %s FOR UPDATE WAIT 5",
        (initial.boq_header,),
        as_dict=True,
    )
    if not locked_headers or locked_headers[0].status != "Locked":
        frappe.throw(
            _("Progress Measurements can only be accepted on a Locked BOQ Header."),
            frappe.ValidationError,
        )
    if stage_ids:
        current_boq_sql(
            "SELECT name, planned_qty, stage_plan_status, execution_node "
            "FROM `tabBOQ Item Stage` WHERE name IN %s ORDER BY name ASC FOR UPDATE",
            (tuple(stage_ids),),
        )
    if item_ids:
        if frappe.db.table_exists("Location Plan Standard"):
            current_boq_sql(
                "SELECT name FROM `tabLocation Plan Standard` WHERE boq_item IN %s "
                "ORDER BY name ASC FOR UPDATE",
                (tuple(item_ids),),
                as_dict=True,
            )
        if frappe.db.table_exists("Location Unit Exception"):
            current_boq_sql(
                "SELECT name FROM `tabLocation Unit Exception` WHERE boq_item IN %s "
                "ORDER BY name ASC FOR UPDATE",
                (tuple(item_ids),),
                as_dict=True,
            )
        if frappe.db.table_exists("Location Measurement Policy"):
            current_boq_sql(
                "SELECT name FROM `tabLocation Measurement Policy` WHERE boq_header = %s "
                "ORDER BY name ASC FOR UPDATE",
                (initial.boq_header,),
                as_dict=True,
            )
    all_pm_to_lock = sorted(set(ref_pm_ids) | {name})
    current_boq_sql(
        "SELECT name, status FROM `tabProgress Measurement` WHERE name IN %s ORDER BY name ASC FOR UPDATE",
        (tuple(all_pm_to_lock),),
    )

    doc = frappe.get_doc("Progress Measurement", name, for_update=True)
    # Re-verify P1-Q1 + SoD + full header scope under lock
    enforce_qs_review_authority(doc, action_label="accept")
    _assert_accept_full_header(doc, locking=True)

    if doc.status == "Accepted":
        return {
            "success": True,
            "already_accepted": True,
            "progress_measurement": doc.name,
            "status": "Accepted",
            "qs_reviewed_by": doc.qs_reviewed_by,
            "qs_reviewed_on": str(doc.qs_reviewed_on) if doc.qs_reviewed_on else None,
            "qs_accepted_by": doc.qs_accepted_by,
            "qs_accepted_on": str(doc.qs_accepted_on) if doc.qs_accepted_on else None,
        }
    if doc.status == "Rejected":
        frappe.throw(
            _("Rejected Progress Measurement {0} cannot be accepted.").format(doc.name),
            frappe.ValidationError,
        )
    if doc.status != "Submitted":
        frappe.throw(
            _("Progress Measurement {0} must be Submitted before QS acceptance.").format(doc.name),
            frappe.ValidationError,
        )

    validate_supporting_evidence(doc)
    if getdate(doc.measurement_date) > getdate(doc.period_cutoff_date):
        frappe.throw(
            _("Measurement Date ({0}) cannot be after Period Cutoff Date ({1}).").format(
                doc.measurement_date, doc.period_cutoff_date
            ),
            frappe.ValidationError,
        )

    if frappe.session.user != "Administrator":
        qs_pm_perm_cache: dict[str, bool] = {}
        checked_items: set[str] = set()
        for line in doc.lines:
            st_id = (line.boq_item_stage or "").strip() or None
            loc = (
                lm_rules.normalize_location(getattr(line, "project_location", None)) or None
                if _has_pm_location_column()
                else None
            )
            _vis_target, target_partial = _get_visible_accepted_target_qty(
                frappe.session.user,
                line.boq_item,
                st_id,
                project_location=loc or None,
                pm_perm_cache=qs_pm_perm_cache,
            )
            if target_partial:
                frappe.throw(
                    _(
                        "Not permitted to accept Progress Measurement '{0}' because accepted history for one or more targets is restricted."
                    ).format(doc.name),
                    frappe.PermissionError,
                )
            if line.boq_item not in checked_items:
                checked_items.add(line.boq_item)
                _vis_item, item_partial = _get_visible_accepted_item_total_qty(
                    frappe.session.user, line.boq_item, pm_perm_cache=qs_pm_perm_cache
                )
                if item_partial:
                    frappe.throw(
                        _(
                            "Not permitted to accept Progress Measurement '{0}' because accepted history for one or more targets is restricted."
                        ).format(doc.name),
                        frappe.PermissionError,
                    )

    user = frappe.session.user
    allowed_nodes = _get_allowed_execution_nodes_for_user(user)
    seen_targets = set()
    delta_by_item: dict[str, float] = {}
    reversal_by_ref_line: dict[str, float] = {}
    referenced_locations: set[str] = set()

    for idx, line in enumerate(doc.lines, start=1):
        if line.opening_target_key:
            frappe.throw(
                _("Row {0}: Opening Target Key is managed by the cutover service.").format(idx),
                frappe.ValidationError,
            )
        ref_line = None
        if doc.measurement_type == "Dated Adjustment / Correction":
            if (line.reference_measurement or "").strip():
                ref_line = resolve_reference_line(doc, line, idx, locking=True)
                line.boq_item = ref_line.boq_item
                line.boq_item_stage = (ref_line.boq_item_stage or "").strip() or None
                if _has_pm_location_column():
                    line.project_location = (
                        lm_rules.normalize_location(
                            ref_line.get("project_location")
                            if isinstance(ref_line, dict)
                            else getattr(ref_line, "project_location", None)
                        )
                        or None
                    )
                line.reference_measurement_line = ref_line.name
            if not (line.adjustment_reason or "").strip():
                frappe.throw(
                    _("Row {0}: Adjustment Reason is required for Dated Adjustment / Correction.").format(
                        idx
                    ),
                    frappe.ValidationError,
                )
        else:
            if (line.reference_measurement or "").strip() or (line.reference_measurement_line or "").strip():
                frappe.throw(
                    _(
                        "Row {0}: Reference Measurement is only allowed on Dated Adjustment / Correction sheets."
                    ).format(idx),
                    frappe.ValidationError,
                )

        ctx = _resolve_line_context(
            doc,
            line,
            idx,
            user=user,
            allowed_nodes=allowed_nodes,
            locking=True,
        )
        item = ctx["item"]
        stage_id = ctx["stage_id"]
        policy = ctx["policy"]
        policy_mode = ctx["policy_mode"]
        project_location = ctx["project_location"]
        target_key = (item["name"], stage_id or "", project_location or "")
        if target_key in seen_targets:
            target_label = stage_id or _("Direct Item")
            if project_location:
                target_label = f"{target_label} / {ctx['unit_code'] or project_location}"
            frappe.throw(
                _("Duplicate target ({0}, {1}) in Progress Measurement.").format(item["name"], target_label),
                frappe.ValidationError,
            )
        seen_targets.add(target_key)
        if project_location:
            referenced_locations.add(project_location)

        live_prev_dec = get_accepted_target_decimal(
            line.boq_item,
            stage_id,
            project_location=project_location or None,
            for_update=True,
        )
        _assert_line_baseline_current(line, idx, ctx, live_prev_dec, measurement_type=doc.measurement_type)
        current_version = cint(policy.get("policy_version")) if policy else 0

        raw_value = getattr(line, "entered_value_raw", None)
        if policy is not None and (raw_value is None or str(raw_value).strip() == ""):
            frappe.throw(
                _("Row {0}: Entered Value Raw is required for governed measurement lines.").format(idx),
                frappe.ValidationError,
            )
        computed = compute_line_values(
            line.entry_mode,
            line.entered_value,
            live_prev_dec,
            ctx["stage_planned"],
            bool(stage_id),
            idx,
            entered_value_raw=raw_value,
            basis_qty=ctx["basis"],
            policy_mode=policy_mode,
            project_location=project_location,
            measurement_type=doc.measurement_type,
        )
        delta_dec = computed["delta"]
        delta = float(delta_dec)
        prev_dec = computed["previous_accepted_qty"]
        resulting_dec = computed["resulting_cumulative_qty"]
        legacy_path = bool(computed.get("legacy_path"))

        if doc.measurement_type == "Dated Adjustment / Correction":
            if delta_dec >= lm_rules.ZERO:
                frappe.throw(
                    _("Row {0}: Dated Adjustment / Correction must have a negative quantity delta.").format(
                        idx
                    ),
                    frappe.ValidationError,
                )
            already_reversed = get_accepted_reversals_for_line(ref_line.name, for_update=True)
            pending_here = reversal_by_ref_line.get(ref_line.name, 0.0)
            if legacy_path:
                total_reversed = already_reversed + pending_here + abs(delta)
                if total_reversed > flt(ref_line.period_qty_delta) + TOLERANCE:
                    remaining = max(0.0, flt(ref_line.period_qty_delta) - already_reversed - pending_here)
                    frappe.throw(
                        _(
                            "Row {0}: Cumulative reversals ({1}) exceed the remaining quantity ({2}) of referenced line '{3}'."
                        ).format(idx, total_reversed, remaining, ref_line.name),
                        frappe.ValidationError,
                    )
            else:
                try:
                    original = lm_rules.database_decimal(
                        ref_line.period_qty_delta, "Referenced line quantity"
                    )
                    already_dec = lm_rules.database_decimal(already_reversed, "Accepted reversals")
                    pending_dec = lm_rules.database_decimal(pending_here, "Pending reversals")
                    new_abs = abs(delta_dec)
                    total_reversed = (already_dec + pending_dec + new_abs).quantize(lm_rules.TWO_PLACES)
                    if total_reversed > original:
                        remaining = max(
                            lm_rules.ZERO,
                            (original - already_dec - pending_dec).quantize(lm_rules.TWO_PLACES),
                        )
                        frappe.throw(
                            _(
                                "Row {0}: Cumulative reversals ({1}) exceed the remaining quantity ({2}) of referenced line '{3}'."
                            ).format(
                                idx,
                                lm_rules.format_2dp(total_reversed),
                                lm_rules.format_2dp(remaining),
                                ref_line.name,
                            ),
                            frappe.ValidationError,
                        )
                except lm_rules.MeasurementRuleError as exc:
                    frappe.throw(_("Row {0}: {1}").format(idx, exc.message), frappe.ValidationError)
            reversal_by_ref_line[ref_line.name] = pending_here + abs(delta)
        else:
            if legacy_path:
                if delta <= TOLERANCE:
                    frappe.throw(
                        _("Row {0}: Period quantity delta must be positive for '{1}'.").format(
                            idx, doc.measurement_type
                        ),
                        frappe.ValidationError,
                    )
            elif policy_mode != lm_rules.EVIDENCE_ONLY and line.entry_mode == "Incremental":
                if delta_dec <= lm_rules.ZERO:
                    frappe.throw(
                        _("Row {0}: Period quantity delta must be positive for '{1}'.").format(
                            idx, doc.measurement_type
                        ),
                        frappe.ValidationError,
                    )

        if legacy_path:
            resulting = prev_dec + delta_dec
            if float(resulting) < -TOLERANCE:
                frappe.throw(
                    _("Row {0}: Resulting cumulative quantity ({1}) cannot be negative.").format(
                        idx, float(resulting)
                    ),
                    frappe.ValidationError,
                )
            if abs(float(resulting)) <= TOLERANCE:
                resulting_dec = lm_rules.ZERO
        elif resulting_dec < lm_rules.ZERO:
            frappe.throw(
                _("Row {0}: Resulting cumulative quantity ({1}) cannot be negative.").format(
                    idx, lm_rules.format_2dp(resulting_dec)
                ),
                frappe.ValidationError,
            )

        scope_rev = get_latest_effective_scope_revision(item["name"])
        line.boq_structure = item.get("structure")
        line.uom = item.get("unit")
        line.execution_node = ctx["exec_node"]
        line.stage_planned_qty_snapshot = ctx["stage_planned"]
        line.basis_qty_snapshot = float(ctx["basis"] or lm_rules.ZERO)
        line.measurement_policy_version = current_version
        line.project_location = project_location or None
        if project_location and ctx["unit_code"]:
            line.location_ref = ctx["unit_code"]
        line.source_drawing_revision = scope_rev.name if scope_rev else None
        line.pricing_revision_snapshot = item.get("last_quantity_revision") or None
        if not legacy_path:
            line.entered_value_raw = computed["raw"]
            line.entered_value = float(computed["raw_decimal"])
            line.is_explicit_zero = 1 if computed["is_explicit_zero"] else 0
            line.previous_accepted_qty = float(prev_dec)
            line.period_qty_delta = float(delta_dec)
            line.resulting_cumulative_qty = float(resulting_dec)
        else:
            line.previous_accepted_qty = float(prev_dec)
            line.period_qty_delta = delta
            line.resulting_cumulative_qty = float(resulting_dec)
        delta_by_item[line.boq_item] = delta_by_item.get(line.boq_item, 0.0) + delta

    # Compute whole-item over-scope exposure across ALL stages (active + omitted) + direct lines
    item_exposure = {}
    for item_name, item_delta in delta_by_item.items():
        current_item_total = get_accepted_item_total_qty(item_name, for_update=True)
        projected_item_total = max(0.0, current_item_total + item_delta)
        eff_approved = flt(get_effective_planning_qty(item_name))
        item_exposure[item_name] = 1 if projected_item_total > eff_approved + TOLERANCE else 0

    for line in doc.lines:
        line.exceeds_approved_scope = item_exposure.get(line.boq_item, 0)

    save_point = f"pm_accept_{frappe.generate_hash(length=8)}"
    frappe.db.savepoint(save_point)
    try:
        for location_name in sorted(referenced_locations):
            location_service.mark_location_referenced(
                location_name, reason=_("Accepted progress measurement")
            )
        review_ts = now()
        reviewer = frappe.session.user
        doc.status = "Accepted"
        doc.qs_reviewed_by = reviewer
        doc.qs_reviewed_on = review_ts
        doc.qs_accepted_by = reviewer
        doc.qs_accepted_on = review_ts
        with _pm_transition_context(doc.name):
            doc.save(ignore_permissions=True)

        rollup = recompute_measured_rollups(doc.boq_header, boq_items=set(delta_by_item.keys()))
        return {
            "success": True,
            "already_accepted": False,
            "progress_measurement": doc.name,
            "status": "Accepted",
            "qs_reviewed_by": reviewer,
            "qs_reviewed_on": str(review_ts),
            "qs_accepted_by": reviewer,
            "qs_accepted_on": str(review_ts),
            "updated_stages": rollup["updated_stages"],
            "updated_items": rollup["updated_items"],
            "certification_discrepancies": rollup["certification_discrepancies"],
        }
    except Exception:
        frappe.db.rollback(save_point=save_point)
        raise


def reject_progress_measurement(name: str, reason: str | None = None) -> dict:
    """Enforce P1-Q1 + SoD and transition a Submitted Progress Measurement to Rejected
    (terminal, zero impact on Stage/Item balances)."""
    if not name or not frappe.db.exists("Progress Measurement", name):
        frappe.throw(_("Progress Measurement {0} does not exist.").format(name), frappe.DoesNotExistError)

    doc = frappe.get_doc("Progress Measurement", name, for_update=True)
    enforce_qs_review_authority(doc, action_label="reject")

    if doc.status == "Rejected":
        return {
            "success": True,
            "already_rejected": True,
            "progress_measurement": doc.name,
            "status": "Rejected",
            "qs_reviewed_by": doc.qs_reviewed_by,
            "qs_reviewed_on": str(doc.qs_reviewed_on) if doc.qs_reviewed_on else None,
        }
    if doc.status == "Accepted":
        frappe.throw(
            _(
                "Accepted Progress Measurement {0} cannot be rejected. Create a Dated Adjustment / Correction instead."
            ).format(doc.name),
            frappe.ValidationError,
        )
    if doc.status != "Submitted":
        frappe.throw(
            _("Only a Submitted Progress Measurement can be rejected.").format(),
            frappe.ValidationError,
        )

    cleaned_reason = (reason or "").strip()
    if not cleaned_reason:
        frappe.throw(_("Rejection Reason is required."), frappe.ValidationError)

    review_ts = now()
    reviewer = frappe.session.user
    doc.status = "Rejected"
    doc.rejection_reason = cleaned_reason
    doc.qs_reviewed_by = reviewer
    doc.qs_reviewed_on = review_ts
    with _pm_transition_context(doc.name):
        doc.save(ignore_permissions=True)

    return {
        "success": True,
        "already_rejected": False,
        "progress_measurement": doc.name,
        "status": "Rejected",
        "qs_reviewed_by": reviewer,
        "qs_reviewed_on": str(review_ts),
        "rejection_reason": cleaned_reason,
    }


def _opening_target_key(
    boq_header: str,
    boq_item: str,
    boq_item_stage: str | None,
    project_location: str | None = None,
) -> str:
    """Preserve legacy aggregate key format and add a unit suffix for villas."""
    return lm_rules.opening_target_key(boq_header, boq_item, boq_item_stage, project_location)


def reconcile_and_create_opening_measurements(
    boq_header: str | None = None,
    *,
    cutover_date: str | None = None,
    strict: bool = True,
) -> dict:
    """Atomic, serialized, repeat-safe cutover reconciliation for existing Stage & Item measurements.

    - Enforces site-admin authority for site-wide runs and project-scoped BOQ Header write
      authority for single-header delegated runs (P1-4).
    - Serializes competing cutover runs via advisory lock + ``FOR UPDATE`` reads and enforces
      a DB-level UNIQUE constraint on ``opening_target_key`` (P1-2).
    - Validates ALL target Locked BOQ Headers BEFORE writing ANY opening inside ONE savepoint:
      if ANY BOQ has an unexplained item/stage discrepancy when ``strict=True``, rolls back
      completely leaving every BOQ and the rollout flag untouched (P1-1).
    - Persists per-target cutover completion for BOTH positive AND zero-balance targets
      (staged and direct) so a later ``0 -> +5`` measurement can never be re-imported on retry,
      and never creates a second direct-item opening for a staged item (P1-2).
    - Stamps explicit migration provenance (``is_system_opening = 1``, ``imported_by``,
      ``imported_on``) and leaves human ``submitted_by`` / ``qs_reviewed_by`` / ``qs_accepted_by``
      fields empty so opening imports never fabricate independent QS attestation (P1-3).
    """
    enforce_maintenance_authority(boq_header=boq_header, site_wide_only=False)
    eff_date = str(cutover_date or nowdate())

    summary = {
        "cutover_date": eff_date,
        "processed_headers": 0,
        "created_openings": [],
        "skipped_existing_targets": 0,
        "discrepancies": [],
        "certification_discrepancies": [],
    }

    has_legacy_m = frappe.db.has_column("BOQ Item Stage", "legacy_measured_qty")
    has_legacy_c = frappe.db.has_column("BOQ Item Stage", "legacy_certified_qty")

    with _cutover_advisory_lock():
        save_point = f"pm_cutover_{frappe.generate_hash(length=8)}"
        frappe.db.savepoint(save_point)
        try:
            if boq_header:
                headers = current_boq_sql(
                    "SELECT name, project, status FROM `tabBOQ Header` WHERE name = %s FOR UPDATE WAIT 5",
                    (boq_header,),
                    as_dict=True,
                )
                if not headers:
                    frappe.throw(
                        _("BOQ Header {0} does not exist.").format(boq_header),
                        frappe.DoesNotExistError,
                    )
                if headers[0].status != "Locked":
                    frappe.throw(
                        _("Opening cutover can only run on a Locked BOQ Header."),
                        frappe.ValidationError,
                    )
            else:
                headers = current_boq_sql(
                    "SELECT name, project, status FROM `tabBOQ Header` WHERE status = 'Locked' "
                    "ORDER BY name ASC FOR UPDATE WAIT 5",
                    (),
                    as_dict=True,
                )

            planned_per_header = []

            # Phase 1: Lock and validate ALL target BOQs BEFORE writing ANY opening
            for hdr in headers:
                summary["processed_headers"] += 1
                items = current_boq_sql(
                    """
                    SELECT name, structure, unit, has_stages, quantity_executed,
                           planned_execution_node, last_quantity_revision
                    FROM `tabBOQ Item`
                    WHERE boq_header = %s
                    ORDER BY name ASC
                    FOR UPDATE
                    """,
                    (hdr.name,),
                    as_dict=True,
                )
                if not items:
                    continue

                item_names = [it.name for it in items]
                stage_extra = ""
                if has_legacy_m:
                    stage_extra += ", legacy_measured_qty"
                if has_legacy_c:
                    stage_extra += ", legacy_certified_qty"
                stages = current_boq_sql(
                    f"""
                    SELECT name, boq_item, execution_node, planned_qty,
                           measured_executed_qty, certified_qty{stage_extra}
                    FROM `tabBOQ Item Stage`
                    WHERE boq_item IN %s
                    ORDER BY name ASC
                    FOR UPDATE
                    """,
                    (tuple(item_names),),
                    as_dict=True,
                )
                stages_by_item: dict[str, list] = {}
                for st in stages:
                    stages_by_item.setdefault(st.boq_item, []).append(st)

                # Current locking read of all existing opening lines for this BOQ Header
                if _has_pm_location_column():
                    existing_opening_rows = current_boq_sql(
                        """
                        SELECT line.opening_target_key, line.boq_item, line.boq_item_stage,
                               line.project_location
                        FROM `tabProgress Measurement Line` line
                        INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
                        WHERE pm.boq_header = %s
                          AND pm.measurement_type = 'Opening Measurement'
                          AND pm.status = 'Accepted'
                        FOR UPDATE
                        """,
                        (hdr.name,),
                        as_dict=True,
                    )
                else:
                    existing_opening_rows = current_boq_sql(
                        """
                        SELECT line.opening_target_key, line.boq_item, line.boq_item_stage
                        FROM `tabProgress Measurement Line` line
                        INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
                        WHERE pm.boq_header = %s
                          AND pm.measurement_type = 'Opening Measurement'
                          AND pm.status = 'Accepted'
                        FOR UPDATE
                        """,
                        (hdr.name,),
                        as_dict=True,
                    )
                existing_keys = set()
                for row in existing_opening_rows:
                    loc = (
                        lm_rules.normalize_location(
                            row.get("project_location")
                            if isinstance(row, dict)
                            else getattr(row, "project_location", None)
                        )
                        or None
                    )
                    if row.get("opening_target_key"):
                        existing_keys.add(row.get("opening_target_key"))
                    existing_keys.add(
                        _opening_target_key(
                            hdr.name, row.get("boq_item"), row.get("boq_item_stage") or None, loc
                        )
                    )

                hdr_discrepancies = []
                targets_to_open = []

                for it in items:
                    it_stages = stages_by_item.get(it.name, [])
                    if it_stages:
                        stage_sum = sum(flt(st.measured_executed_qty) for st in it_stages)
                        item_exec = flt(it.quantity_executed)
                        if item_exec > TOLERANCE and abs(item_exec - stage_sum) > TOLERANCE:
                            ledger_sum = get_accepted_item_total_qty(it.name, for_update=True)
                            if abs(item_exec - ledger_sum) > TOLERANCE:
                                hdr_discrepancies.append(
                                    {
                                        "boq_header": hdr.name,
                                        "boq_item": it.name,
                                        "item_quantity_executed": item_exec,
                                        "stage_measured_sum": stage_sum,
                                        "difference": flt(item_exec - stage_sum),
                                    }
                                )
                                continue
                        # Staged item: open ONLY per-stage targets (BOTH positive AND zero-balance!)
                        # Never create a second direct-item opening for a staged item.
                        for st in it_stages:
                            cached_qty = flt(st.measured_executed_qty)
                            if flt(st.certified_qty) > cached_qty + TOLERANCE:
                                summary["certification_discrepancies"].append(
                                    {
                                        "boq_header": hdr.name,
                                        "boq_item": it.name,
                                        "boq_item_stage": st.name,
                                        "measured_executed_qty": cached_qty,
                                        "certified_qty": flt(st.certified_qty),
                                    }
                                )
                            tkey = _opening_target_key(hdr.name, it.name, st.name)
                            if tkey in existing_keys:
                                summary["skipped_existing_targets"] += 1
                                continue
                            accepted_so_far = get_accepted_target_qty(it.name, st.name, for_update=True)
                            opening_qty = max(0.0, flt(cached_qty - accepted_so_far))
                            if opening_qty <= TOLERANCE:
                                opening_qty = 0.0
                            targets_to_open.append(
                                {
                                    "boq_item": it.name,
                                    "boq_structure": it.structure,
                                    "boq_item_stage": st.name,
                                    "execution_node": st.execution_node or None,
                                    "uom": it.unit,
                                    "stage_planned_qty_snapshot": flt(st.planned_qty),
                                    "qty": opening_qty,
                                    "opening_target_key": tkey,
                                    "pricing_revision_snapshot": it.last_quantity_revision or None,
                                }
                            )
                    else:
                        # Un-staged item: direct-item opening target (BOTH positive AND zero-balance!)
                        tkey = _opening_target_key(hdr.name, it.name, None)
                        if tkey in existing_keys:
                            summary["skipped_existing_targets"] += 1
                            continue
                        cached_qty = flt(it.quantity_executed)
                        accepted_so_far = get_accepted_target_qty(it.name, None, for_update=True)
                        opening_qty = max(0.0, flt(cached_qty - accepted_so_far))
                        if opening_qty <= TOLERANCE:
                            opening_qty = 0.0
                        targets_to_open.append(
                            {
                                "boq_item": it.name,
                                "boq_structure": it.structure,
                                "boq_item_stage": None,
                                "execution_node": it.planned_execution_node or None,
                                "uom": it.unit,
                                "stage_planned_qty_snapshot": 0.0,
                                "qty": opening_qty,
                                "opening_target_key": tkey,
                                "pricing_revision_snapshot": it.last_quantity_revision or None,
                            }
                        )

                if hdr_discrepancies:
                    summary["discrepancies"].extend(hdr_discrepancies)
                planned_per_header.append(
                    {
                        "hdr": hdr,
                        "item_names": item_names,
                        "stages": stages,
                        "existing_keys": existing_keys,
                        "targets_to_open": targets_to_open,
                        "has_discrepancy": bool(hdr_discrepancies),
                    }
                )

            if summary["discrepancies"] and strict:
                affected = sorted({d["boq_header"] for d in summary["discrepancies"]})
                frappe.throw(
                    _(
                        "Cannot complete Progress Measurement cutover: {0} unexplained item/stage measurement discrepancy(ies) found across BOQ Header(s) {1}. Reconcile before activating."
                    ).format(len(summary["discrepancies"]), ", ".join(affected)),
                    frappe.ValidationError,
                )

            # Phase 2: All strict checks passed — snapshot legacy evidence and insert opening records
            ts = now()
            actor = frappe.session.user or "Administrator"
            for entry in planned_per_header:
                if entry["has_discrepancy"]:
                    continue
                hdr = entry["hdr"]
                stages = entry["stages"]
                targets_to_open = entry["targets_to_open"]
                item_names = entry["item_names"]
                existing_keys = entry["existing_keys"]

                if has_legacy_m or has_legacy_c:
                    opening_qty_by_stage = {
                        t["boq_item_stage"]: t["qty"] for t in targets_to_open if t.get("boq_item_stage")
                    }
                    for st in stages:
                        tkey = _opening_target_key(hdr.name, st.boq_item, st.name)
                        if tkey in existing_keys:
                            # Persisted opening_target_key proves the legacy snapshot
                            # (including a genuine numeric 0) was already captured at
                            # cutover — never overwrite on retry.
                            continue
                        updates = {}
                        if has_legacy_m:
                            updates["legacy_measured_qty"] = flt(
                                opening_qty_by_stage.get(st.name, flt(st.measured_executed_qty))
                            )
                        if has_legacy_c:
                            updates["legacy_certified_qty"] = flt(st.certified_qty)
                        if updates:
                            frappe.db.set_value("BOQ Item Stage", st.name, updates, update_modified=False)

                if targets_to_open:
                    cutover_key = f"OPENING::{hdr.name}::{eff_date}::{frappe.generate_hash(length=6)}"
                    pm_doc = frappe.get_doc(
                        {
                            "doctype": "Progress Measurement",
                            "project": hdr.project,
                            "boq_header": hdr.name,
                            "measurement_type": "Opening Measurement",
                            "measurement_date": eff_date,
                            "period_cutoff_date": eff_date,
                            "status": "Accepted",
                            "cutover_key": cutover_key,
                            "is_system_opening": 1,
                            "imported_by": actor,
                            "imported_on": ts,
                            "submitted_by": None,
                            "submitted_on": None,
                            "qs_reviewed_by": None,
                            "qs_reviewed_on": None,
                            "qs_accepted_by": None,
                            "qs_accepted_on": None,
                            "notes": _("System opening balance cutover from legacy BOQ measurements."),
                            "lines": [
                                {
                                    "boq_item": t["boq_item"],
                                    "boq_structure": t["boq_structure"],
                                    "boq_item_stage": t["boq_item_stage"],
                                    "execution_node": t["execution_node"],
                                    "uom": t["uom"],
                                    "entry_mode": "Incremental",
                                    "entered_value": t["qty"],
                                    "previous_accepted_qty": 0.0,
                                    "period_qty_delta": t["qty"],
                                    "resulting_cumulative_qty": t["qty"],
                                    "stage_planned_qty_snapshot": t["stage_planned_qty_snapshot"],
                                    "source_drawing_revision": (
                                        (get_latest_effective_scope_revision(t["boq_item"]) or {}).get("name")
                                    ),
                                    "pricing_revision_snapshot": t["pricing_revision_snapshot"],
                                    "opening_target_key": t["opening_target_key"],
                                    "remarks": (
                                        _("Opening balance cutover (zero balance)")
                                        if t["qty"] <= TOLERANCE
                                        else _("Opening balance cutover")
                                    ),
                                }
                                for t in targets_to_open
                            ],
                        }
                    )
                    with _pm_transition_context("__OPENING_CUTOVER__"):
                        pm_doc.insert(ignore_permissions=True)
                    summary["created_openings"].append(
                        {
                            "progress_measurement": pm_doc.name,
                            "boq_header": hdr.name,
                            "line_count": len(targets_to_open),
                            "positive_line_count": sum(1 for t in targets_to_open if t["qty"] > TOLERANCE),
                            "zero_line_count": sum(1 for t in targets_to_open if t["qty"] <= TOLERANCE),
                            "cutover_date": eff_date,
                            "imported_by": actor,
                        }
                    )

                if targets_to_open or existing_keys:
                    recompute_measured_rollups(hdr.name, boq_items=set(item_names))

            return summary
        except Exception:
            frappe.db.rollback(save_point=save_point)
            raise


def reconcile_ledger_cached_totals(boq_header: str | None = None) -> dict:
    """Recovery utility: detect and repair drift between Accepted Progress Measurement
    evidence and cached ``BOQ Item Stage.measured_executed_qty`` / ``BOQ Item.quantity_executed``.

    Enforces site-admin authority for site-wide runs and project-scoped BOQ Header write
    authority for single-header runs (P1-4).
    """
    enforce_maintenance_authority(boq_header=boq_header, site_wide_only=False)

    if boq_header:
        headers = current_boq_sql(
            "SELECT name FROM `tabBOQ Header` WHERE name = %s FOR UPDATE WAIT 5",
            (boq_header,),
            as_dict=True,
        )
    else:
        headers = current_boq_sql(
            "SELECT name FROM `tabBOQ Header` WHERE status = 'Locked' ORDER BY name ASC FOR UPDATE WAIT 5",
            (),
            as_dict=True,
        )
    header_names = [h.name for h in headers]

    drifts = []
    repaired_headers = 0
    for hname in header_names:
        if not ledger_has_accepted_postings(hname):
            continue
        items = current_boq_sql(
            "SELECT name, quantity_executed FROM `tabBOQ Item` WHERE boq_header = %s ORDER BY name ASC FOR UPDATE",
            (hname,),
            as_dict=True,
        )
        item_names = [r.name for r in items]
        if not item_names:
            continue
        stages = current_boq_sql(
            "SELECT name, boq_item, measured_executed_qty FROM `tabBOQ Item Stage` "
            "WHERE boq_item IN %s ORDER BY name ASC FOR UPDATE",
            (tuple(item_names),),
            as_dict=True,
        )
        for st in stages:
            expected = get_accepted_target_qty(st.boq_item, st.name, for_update=True)
            if abs(flt(st.measured_executed_qty) - expected) > TOLERANCE:
                drifts.append(
                    {
                        "boq_header": hname,
                        "target_type": "BOQ Item Stage",
                        "target": st.name,
                        "cached_qty": flt(st.measured_executed_qty),
                        "accepted_ledger_qty": expected,
                    }
                )
        for it in items:
            expected_item = get_accepted_item_total_qty(it.name, for_update=True)
            if abs(flt(it.quantity_executed) - expected_item) > TOLERANCE:
                drifts.append(
                    {
                        "boq_header": hname,
                        "target_type": "BOQ Item",
                        "target": it.name,
                        "cached_qty": flt(it.quantity_executed),
                        "accepted_ledger_qty": expected_item,
                    }
                )
        recompute_measured_rollups(hname, boq_items=set(item_names))
        repaired_headers += 1

    return {
        "repaired_headers": repaired_headers,
        "drifts_found": len(drifts),
        "drifts": drifts,
    }


def activate_progress_measurement_ledger(*, cutover_date: str | None = None) -> dict:
    """Atomically reconcile ALL Locked BOQ Headers on the site and enable the site-wide
    ``enable_progress_measurement_ledger`` flag inside one DB savepoint.

    If ANY Locked BOQ Header has an unexplained discrepancy, rolls back completely leaving
    the flag OFF and all legacy balances intact.
    """
    enforce_maintenance_authority(boq_header=None, site_wide_only=True)
    save_point = f"pm_activate_{frappe.generate_hash(length=8)}"
    frappe.db.savepoint(save_point)
    try:
        summary = reconcile_and_create_opening_measurements(
            boq_header=None, cutover_date=cutover_date, strict=True
        )
        settings = frappe.get_single("Construction Settings")
        settings.enable_progress_measurement_ledger = 1
        with _pm_activation_context():
            settings.save(ignore_permissions=True)
        summary["ledger_enabled"] = True
        return summary
    except Exception:
        frappe.db.rollback(save_point=save_point)
        raise


def _build_node_path_map(nodes_by_name: dict[str, dict]) -> dict[str, str]:
    """Compute cycle-safe ``Parent / Child`` location paths from a node dict map."""
    cache: dict[str, str] = {}

    def _resolve(name: str) -> str:
        if name in cache:
            return cache[name]
        parts: list[str] = []
        seen: set[str] = set()
        curr = name
        while curr and curr in nodes_by_name and curr not in seen:
            seen.add(curr)
            row = nodes_by_name[curr]
            label = (row.get("title") or row.get("ebs_code") or curr).strip()
            parts.append(label)
            curr = row.get("parent_node") or None
        parts.reverse()
        path = " / ".join(parts)
        cache[name] = path
        return path

    for node_name in nodes_by_name:
        _resolve(node_name)
    return cache


def _get_allowed_execution_nodes_for_user(
    user: str,
    *,
    applicable_doctypes: tuple[str, ...] = (
        "Execution Breakdown Node",
        "BOQ Item Stage",
        "Progress Measurement",
        "BOQ Item",
    ),
) -> frozenset[str] | None:
    """Return allowed ``Execution Breakdown Node`` IDs when the user has explicit
    User Permissions restricting execution nodes, or ``None`` if unrestricted.

    ``Execution Breakdown Node`` intentionally carries ``permissions: []`` in its
    DocType JSON, so visibility restrictions are expressed via User Permissions
    and enforced directly after project/scope authorization.
    """
    if not user or user == "Administrator":
        return None
    user_perms = frappe.permissions.get_user_permissions(user) or {}
    node_entries = user_perms.get("Execution Breakdown Node") or []
    matching = [
        entry
        for entry in node_entries
        if not entry.get("applicable_for") or entry.get("applicable_for") in applicable_doctypes
    ]
    if not matching:
        return None
    return frozenset(entry["doc"] for entry in matching if entry.get("doc"))


def _sum_visible_accepted_pm_rows(
    rows: list[dict], *, pm_perm_cache: dict[str, bool] | None = None
) -> tuple[float, bool]:
    """Sum ``period_qty_delta`` across Accepted Progress Measurement rows readable by caller."""
    cache = pm_perm_cache if pm_perm_cache is not None else {}
    visible_sum = 0.0
    is_partial = False
    for row in rows:
        pm_name = row.pm_name
        if pm_name not in cache:
            cache[pm_name] = False
            if frappe.has_permission("Progress Measurement", "read", doc=pm_name):
                cache[pm_name] = True
        if cache[pm_name]:
            visible_sum = flt(visible_sum + flt(row.period_qty_delta))
        else:
            is_partial = True
    return visible_sum, is_partial


def _get_visible_accepted_target_decimal(
    user: str,
    boq_item: str,
    boq_item_stage: str | None = None,
    *,
    project_location=_ANY_LOCATION,
    pm_perm_cache: dict[str, bool] | None = None,
) -> tuple[Decimal, bool]:
    if user == "Administrator":
        return (
            get_accepted_target_decimal(boq_item, boq_item_stage, project_location=project_location),
            False,
        )
    stage_val = (boq_item_stage or "").strip() or None
    has_loc = _has_pm_location_column()
    values: list = [boq_item]
    if stage_val:
        sql = (
            "SELECT pm.name AS pm_name, line.period_qty_delta "
            "FROM `tabProgress Measurement Line` line "
            "INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent "
            "WHERE line.boq_item = %s AND line.boq_item_stage = %s "
            "AND pm.status = 'Accepted'"
        )
        values.append(stage_val)
    else:
        sql = (
            "SELECT pm.name AS pm_name, line.period_qty_delta "
            "FROM `tabProgress Measurement Line` line "
            "INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent "
            "WHERE line.boq_item = %s AND (line.boq_item_stage IS NULL OR line.boq_item_stage = '') "
            "AND pm.status = 'Accepted'"
        )
    if project_location is not _ANY_LOCATION and has_loc:
        loc = str(project_location or "").strip()
        if loc:
            sql += " AND line.project_location = %s"
            values.append(loc)
        else:
            sql += " AND COALESCE(line.project_location, '') = ''"
    rows = frappe.db.sql(sql, tuple(values), as_dict=True)
    cache = pm_perm_cache if pm_perm_cache is not None else {}
    visible_sum = lm_rules.ZERO
    is_partial = False
    for row in rows:
        pm_name = row.get("pm_name") or row.get("name")
        if pm_name not in cache:
            cache[pm_name] = False
            if frappe.has_permission("Progress Measurement", "read", doc=pm_name):
                cache[pm_name] = True
        if cache[pm_name]:
            delta = lm_rules.database_decimal(row.get("period_qty_delta", 0), "Accepted period quantity")
            visible_sum = (visible_sum + delta).quantize(lm_rules.TWO_PLACES)
        else:
            is_partial = True
    return visible_sum, is_partial


def _get_visible_accepted_target_qty(
    user: str,
    boq_item: str,
    boq_item_stage: str | None = None,
    *,
    project_location=_ANY_LOCATION,
    pm_perm_cache: dict[str, bool] | None = None,
) -> tuple[float, bool]:
    """Return ``(visible_accepted_qty, is_partial)`` summing only Accepted
    ``Progress Measurement`` documents readable by ``user``.
    """
    total, partial = _get_visible_accepted_target_decimal(
        user,
        boq_item,
        boq_item_stage,
        project_location=project_location,
        pm_perm_cache=pm_perm_cache,
    )
    return flt(total), partial


def _get_visible_accepted_item_total_qty(
    user: str,
    boq_item: str,
    *,
    pm_perm_cache: dict[str, bool] | None = None,
) -> tuple[float, bool]:
    """Return ``(visible_item_total_qty, is_partial)`` summing only Accepted
    ``Progress Measurement`` sheets readable by ``user`` across the BOQ Item.
    """
    if user == "Administrator":
        return flt(get_accepted_item_total_qty(boq_item)), False

    rows = frappe.db.sql(
        """
        SELECT pm.name AS pm_name, line.period_qty_delta
        FROM `tabProgress Measurement Line` line
        INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
        WHERE line.boq_item = %s
          AND pm.status = 'Accepted'
        """,
        (boq_item,),
        as_dict=True,
    )
    return _sum_visible_accepted_pm_rows(rows, pm_perm_cache=pm_perm_cache)


def search_execution_location_filter(
    doctype: str,
    txt: str,
    searchfield: str,
    start: int,
    page_len: int,
    filters: dict | str | None = None,
    as_dict: bool = False,
):
    """Permission-checked custom Link query for Progress Measurement ``execution_node_filter``.

    ``Execution Breakdown Node`` intentionally carries empty DocPerms so standard Desk
    ``search_link`` returns nothing; this query enforces role, Project/BOQ Header read,
    Scope Context, active-node filtering, and per-node User Permissions explicitly.
    """
    if doctype and doctype != "Execution Breakdown Node":
        return []

    if isinstance(filters, str):
        filters = json.loads(filters) if filters.strip() else {}
    if not isinstance(filters, dict):
        filters = {}

    project = (filters.get("project") or "").strip()
    boq_header = (filters.get("boq_header") or "").strip()

    user = frappe.session.user
    if not user or user == "Guest":
        frappe.throw(_("Authentication is required."), frappe.PermissionError)
    if user != "Administrator":
        if not frappe.db.get_value("User", user, "enabled"):
            frappe.throw(_("User account is disabled."), frappe.PermissionError)
        roles = set(frappe.get_roles(user))
        if not roles.intersection(BROWSE_ROLES | SITE_SUBMITTER_ROLES):
            frappe.throw(
                _("You do not have a role permitted to record Progress Measurements."),
                frappe.PermissionError,
            )

    if boq_header:
        header = frappe.db.get_value("BOQ Header", boq_header, ["name", "project"], as_dict=True)
        if not header:
            return []
        if project and header.project != project:
            return []
        resolved_project = header.project
        if user != "Administrator":
            frappe.has_permission("BOQ Header", "read", doc=header.name, throw=True)
            frappe.has_permission("Project", "read", doc=resolved_project, throw=True)
            _check_scope_context_for_user(user, resolved_project, allow_system_manager_bypass=True)
    elif project:
        if not frappe.db.exists("Project", project):
            return []
        resolved_project = project
        if user != "Administrator":
            frappe.has_permission("Project", "read", doc=resolved_project, throw=True)
            _check_scope_context_for_user(user, resolved_project, allow_system_manager_bypass=True)
    else:
        return []

    rows = frappe.db.sql(
        """
        SELECT name, title, ebs_code, parent_node, is_group
        FROM `tabExecution Breakdown Node`
        WHERE project = %s
          AND COALESCE(disabled, 0) = 0
        ORDER BY ebs_code ASC, title ASC, name ASC
        """,
        (resolved_project,),
        as_dict=True,
    )

    allowed_nodes = _get_allowed_execution_nodes_for_user(user)
    if allowed_nodes is not None:
        rows = [row for row in rows if row.name in allowed_nodes]

    nodes_by_name = {row.name: dict(row) for row in rows}
    path_map = _build_node_path_map(nodes_by_name)

    needle = (txt or "").strip().lower()
    if needle:
        matched = [
            row
            for row in rows
            if needle in row.name.lower()
            or needle in (row.title or "").lower()
            or needle in (row.ebs_code or "").lower()
            or needle in path_map.get(row.name, "").lower()
        ]
    else:
        matched = rows

    offset = max(0, cint(start))
    limit = max(1, cint(page_len) or 20)
    page = matched[offset : offset + limit]

    if as_dict:
        return [
            {
                "name": row.name,
                "title": row.title or row.name,
                "ebs_code": row.ebs_code or "",
                "path": path_map.get(row.name, ""),
            }
            for row in page
        ]

    out = []
    for row in page:
        title = row.title or row.name
        path = path_map.get(row.name, "")
        detail = " · ".join(
            part
            for part in (
                (row.ebs_code or "").strip(),
                path if path and path != title else "",
            )
            if part
        )
        out.append((row.name, title, detail) if detail else (row.name, title))
    return out


def get_stages_for_execution_location(boq_header: str, execution_node: str) -> dict:
    """Return all eligible active BOQ Item Stages for ``boq_header`` under ``execution_node``
    (including non-disabled visible descendant locations in the same Project).

    Strictly read-only and permission-checked (Slice 1B-2 bulk location entry).
    """
    if not boq_header or not str(boq_header).strip():
        frappe.throw(_("BOQ Header is required."), frappe.ValidationError)
    if not execution_node or not str(execution_node).strip():
        frappe.throw(_("Execution Location is required."), frappe.ValidationError)

    header = enforce_site_measurement_authority(str(boq_header).strip(), require_ledger_enabled=True)
    user = frappe.session.user
    if user != "Administrator":
        frappe.has_permission("BOQ Item", "read", throw=True)
        frappe.has_permission("BOQ Item Stage", "read", throw=True)
        if not (
            frappe.has_permission("Progress Measurement", "create")
            or frappe.has_permission("Progress Measurement", "write")
        ):
            frappe.throw(
                _("Not permitted to load stages into a Progress Measurement."),
                frappe.PermissionError,
            )

    root_name = str(execution_node).strip()
    allowed_nodes = _get_allowed_execution_nodes_for_user(user)
    if allowed_nodes is not None and root_name not in allowed_nodes:
        # Check before project/disabled inspection so restricted nodes never leak
        # existence, title, disabled status, or path.
        frappe.throw(
            _("Not permitted to access Execution Location '{0}'.").format(root_name),
            frappe.PermissionError,
        )

    project_nodes = frappe.db.sql(
        """
        SELECT name, title, ebs_code, parent_node, is_group, disabled
        FROM `tabExecution Breakdown Node`
        WHERE project = %s
        ORDER BY name ASC
        """,
        (header.project,),
        as_dict=True,
    )
    if allowed_nodes is not None:
        project_nodes = [row for row in project_nodes if row.name in allowed_nodes]

    nodes_by_name = {row.name: dict(row) for row in project_nodes}
    root_node = nodes_by_name.get(root_name)
    if not root_node:
        frappe.throw(
            _("Execution Location '{0}' does not belong to Project '{1}'.").format(root_name, header.project),
            frappe.ValidationError,
        )
    if cint(root_node.get("disabled")):
        frappe.throw(
            _("Execution Location '{0}' is disabled.").format(root_name),
            frappe.ValidationError,
        )

    # Collect non-disabled visible subtree via parent_node adjacency (cycle-safe BFS)
    children_by_parent: dict[str, list[str]] = {}
    for row in project_nodes:
        if cint(row.disabled):
            continue
        if row.parent_node:
            children_by_parent.setdefault(row.parent_node, []).append(row.name)

    subtree_ids: list[str] = []
    visited: set[str] = set()
    queue = [root_name]
    while queue:
        curr = queue.pop(0)
        if curr in visited:
            continue
        visited.add(curr)
        subtree_ids.append(curr)
        for child_name in children_by_parent.get(curr, ()):
            if child_name not in visited:
                queue.append(child_name)

    path_map = _build_node_path_map(nodes_by_name)
    has_plan_status = frappe.db.has_column("BOQ Item Stage", "stage_plan_status")
    active_clause = (
        "AND COALESCE(st.stage_plan_status, 'Active') != 'Omitted / Closed'" if has_plan_status else ""
    )

    # SQL fragments are fixed schema-dependent constants; values use bound parameters.
    stage_rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
        f"""
        SELECT st.name, st.boq_item, st.stage_code, st.stage_name,
               st.planned_qty, st.execution_node,
               it.structure AS boq_structure, it.unit AS uom,
               it.last_quantity_revision,
               bs.title AS boq_item_title
        FROM `tabBOQ Item Stage` st
        INNER JOIN `tabBOQ Item` it ON it.name = st.boq_item
        LEFT JOIN `tabBOQ Structure` bs ON bs.name = it.structure
        WHERE st.boq_header = %s
          AND st.execution_node IN %s
          {active_clause}
        ORDER BY st.boq_item ASC, st.stage_code ASC, st.name ASC
        """,
        (header.name, tuple(subtree_ids)),
        as_dict=True,
    )

    eligible_stages = []
    item_perm_cache: dict[str, bool] = {}
    pm_perm_cache: dict[str, bool] = {}
    for row in stage_rows:
        if allowed_nodes is not None and row.execution_node not in allowed_nodes:
            continue
        if user != "Administrator":
            if row.boq_item not in item_perm_cache:
                item_perm_cache[row.boq_item] = False
                if frappe.has_permission("BOQ Item", "read", doc=row.boq_item):
                    item_perm_cache[row.boq_item] = True
            if not item_perm_cache[row.boq_item]:
                continue
            if not frappe.has_permission("BOQ Item Stage", "read", doc=row.name):
                continue

        node_path = path_map.get(row.execution_node, "")
        scope_rev = get_latest_effective_scope_revision(row.boq_item)
        vis_prev, prev_partial = _get_visible_accepted_target_qty(
            user, row.boq_item, row.name, pm_perm_cache=pm_perm_cache
        )
        eligible_stages.append(
            {
                "boq_item": row.boq_item,
                "boq_item_title": row.boq_item_title or row.boq_item,
                "boq_structure": row.boq_structure,
                "boq_item_stage": row.name,
                "stage_code": row.stage_code or "",
                "stage_name": row.stage_name or "",
                "execution_node": row.execution_node,
                "execution_node_path": node_path,
                "uom": row.uom,
                "planned_qty": flt(row.planned_qty),
                "stage_planned_qty_snapshot": flt(row.planned_qty),
                "previous_accepted_qty": vis_prev,
                "previous_accepted_qty_is_partial": prev_partial,
                "source_drawing_revision": scope_rev.get("name") if scope_rev else None,
                "pricing_revision_snapshot": row.last_quantity_revision or None,
                "entry_mode": "Incremental",
            }
        )

    eligible_stages.sort(
        key=lambda r: (
            r["execution_node_path"],
            r["boq_item"],
            r["stage_code"],
            r["stage_name"],
            r["boq_item_stage"],
        )
    )

    return {
        "boq_header": header.name,
        "project": header.project,
        "execution_node": root_name,
        "execution_node_path": path_map.get(root_name, ""),
        "subtree_node_count": len(subtree_ids),
        "stages": eligible_stages,
    }


def _reader_table_exists(doctype: str) -> bool:
    try:
        return bool(frappe.db.table_exists(doctype))
    except Exception:
        frappe.throw(
            _("Progress measurement metadata for '{0}' could not be verified.").format(doctype),
            frappe.ValidationError,
        )
        return False  # pragma: no cover


def _reader_has_column(doctype: str, fieldname: str) -> bool:
    try:
        return bool(frappe.db.has_column(doctype, fieldname))
    except Exception:
        frappe.throw(
            _("Progress measurement metadata for '{0}.{1}' could not be verified.").format(
                doctype, fieldname
            ),
            frappe.ValidationError,
        )
        return False  # pragma: no cover


def _reader_sql(query: str, values=(), *, as_dict: bool = True, locking: bool = False):
    if locking:
        return current_boq_sql(query.rstrip() + " FOR UPDATE", values, as_dict=as_dict)
    return frappe.db.sql(query, values, as_dict=as_dict)


_IPC_READER_ROLES = frozenset(set(BROWSE_ROLES) | {"Contracts Manager", "Accountant", "Accounts Manager"})


def _enforce_progress_query_authority(boq_header: str, *, locking: bool = False, allowed_roles=None):
    """Authorize read-only historical progress queries for ``boq_header``."""
    user = frappe.session.user
    if not user or user == "Guest":
        frappe.throw(_("Authentication is required."), frappe.PermissionError)

    if locking:
        rows = current_boq_sql(
            "SELECT `name`, `project`, `status`, `contract_mode` FROM `tabBOQ Header` "
            "WHERE `name` = %s FOR UPDATE WAIT 5",
            (boq_header,),
            as_dict=True,
        )
        header = rows[0] if rows else None
    else:
        header = frappe.db.get_value(
            "BOQ Header", boq_header, ["name", "project", "status", "contract_mode"], as_dict=True
        )
    if not header:
        frappe.throw(_("BOQ Header {0} does not exist.").format(boq_header), frappe.DoesNotExistError)

    if user != "Administrator":
        if not frappe.db.get_value("User", user, "enabled"):
            frappe.throw(_("User account is disabled."), frappe.PermissionError)
        roles = set(frappe.get_roles(user))
        if not roles.intersection(allowed_roles or BROWSE_ROLES):
            frappe.throw(
                _("You do not have permission to read Progress Measurement history."),
                frappe.PermissionError,
            )
        frappe.has_permission("Project", "read", doc=header.project, throw=True)
        frappe.has_permission("BOQ Header", "read", doc=header.name, throw=True)
        frappe.has_permission("BOQ Item", "read", throw=True)
        frappe.has_permission("BOQ Item Stage", "read", throw=True)
        frappe.has_permission("Progress Measurement", "read", throw=True)
        _check_scope_context_for_user(user, header.project, allow_system_manager_bypass=True)

    return header


def _build_historical_node_map(
    project: str,
    cutoff_end_str: str,
    *,
    allowed_nodes: frozenset[str] | None = None,
    locking: bool = False,
) -> tuple[dict[str, dict], dict[str, str]]:
    """Reconstruct ``Execution Breakdown Node`` titles, codes, parents, and paths as of ``cutoff_end_str``
    by rewinding Frappe ``tabVersion`` changes created strictly after ``cutoff_end_str``."""
    rows = _reader_sql(
        """
        SELECT name, title, ebs_code, parent_node, is_group, disabled
        FROM `tabExecution Breakdown Node`
        WHERE project = %s
        ORDER BY name ASC
        """,
        (project,),
        as_dict=True,
        locking=locking,
    )
    if allowed_nodes is not None:
        rows = [r for r in rows if r.name in allowed_nodes]
    nodes_by_name = {r.name: dict(r) for r in rows}
    if not nodes_by_name:
        return nodes_by_name, {}

    if _reader_table_exists("Version"):
        version_rows = _reader_sql(
            """
            SELECT docname, data
            FROM `tabVersion`
            WHERE ref_doctype = 'Execution Breakdown Node'
              AND docname IN %s
              AND creation > %s
            ORDER BY creation DESC, name DESC
            """,
            (tuple(nodes_by_name.keys()), cutoff_end_str),
            as_dict=True,
            locking=locking,
        )
        for vrow in version_rows:
            node = nodes_by_name.get(vrow.docname)
            if not node or not vrow.data:
                continue
            try:
                payload = json.loads(vrow.data)
            except (ValueError, TypeError):
                continue
            for change in payload.get("changed") or ():
                if not isinstance(change, list | tuple) or len(change) < 3:
                    continue
                field, old_val, _new_val = change[0], change[1], change[2]
                if field in ("title", "parent_node", "ebs_code"):
                    node[field] = old_val

    path_map = _build_node_path_map(nodes_by_name)
    return nodes_by_name, path_map


def _build_historical_stage_plan_map(
    boq_header: str,
    cutoff_date_str: str,
    cutoff_end_str: str,
    stages: list,
    *,
    locking: bool = False,
) -> dict[str, dict]:
    """Reconstruct each stage's existence, ``planned_qty``, and ``stage_plan_status`` as of
    cutoff by rewinding Applied ``Stage Plan Revision`` rows approved or effective strictly after cutoff."""
    state = {
        st.name: {
            "existed": True,
            "planned_qty": flt(st.planned_qty),
            "stage_plan_status": st.get("stage_plan_status") or "Active",
        }
        for st in stages
    }
    if not state or not _reader_table_exists("Stage Plan Revision"):
        return state

    spr_rows = _reader_sql(
        """
        SELECT line.boq_item_stage, line.action, line.previous_planned_qty
        FROM `tabStage Plan Revision Line` line
        INNER JOIN `tabStage Plan Revision` spr ON spr.name = line.parent
        WHERE spr.boq_header = %s
          AND spr.status = 'Applied'
          AND (
              COALESCE(spr.approved_on, spr.modified, spr.creation) > %s
              OR (spr.plan_effective_date IS NOT NULL AND spr.plan_effective_date > %s)
          )
          AND line.boq_item_stage IS NOT NULL
          AND line.boq_item_stage != ''
        ORDER BY COALESCE(spr.approved_on, spr.modified, spr.creation) DESC,
                 spr.creation DESC, spr.name DESC, line.idx DESC
        """,
        (boq_header, cutoff_end_str, cutoff_date_str),
        as_dict=True,
        locking=locking,
    )
    for row in spr_rows:
        entry = state.get(row.boq_item_stage)
        if not entry:
            continue
        if row.action in ("Adjust Qty", "Keep"):
            entry["planned_qty"] = flt(row.previous_planned_qty)
        elif row.action == "Mark Omitted":
            entry["planned_qty"] = flt(row.previous_planned_qty)
            entry["stage_plan_status"] = "Active"
        elif row.action == "Add New Stage":
            entry["existed"] = False
            entry["planned_qty"] = 0.0
    return state


def _build_historical_mapping_index(
    boq_header: str, cutoff_end_dt: datetime, *, locking: bool = False
) -> dict[tuple[str, str], dict]:
    """Index ``Execution Mapping Audit`` transitions for ``boq_header`` split around ``cutoff_end_dt``."""
    if not _reader_table_exists("Execution Mapping Audit"):
        return {}

    audit_rows = _reader_sql(
        """
        SELECT target_doctype, target_name, action,
               old_node, old_ebs_code, old_title, old_path_snapshot,
               new_node, new_ebs_code, new_title, new_path_snapshot,
               changed_on, creation, name
        FROM `tabExecution Mapping Audit`
        WHERE boq_header = %s
        ORDER BY changed_on ASC, creation ASC, name ASC
        """,
        (boq_header,),
        as_dict=True,
        locking=locking,
    )
    index: dict[tuple[str, str], dict] = {}
    for row in audit_rows:
        key = (row.target_doctype, row.target_name)
        bucket = index.setdefault(key, {"latest_pre": None, "earliest_post_change": None})
        ts = get_datetime(row.changed_on or row.creation)
        if ts <= cutoff_end_dt:
            bucket["latest_pre"] = row
        elif bucket["earliest_post_change"] is None and row.action not in (
            "set_on_create",
            "inherit_on_create",
        ):
            bucket["earliest_post_change"] = row
    return index


def _resolve_target_location_at_cutoff(
    target_doctype: str,
    target_name: str,
    current_node: str | None,
    evidence_node: str | None,
    mapping_index: dict[tuple[str, str], dict],
    hist_nodes: dict[str, dict],
    hist_paths: dict[str, str],
) -> tuple[str | None, str, str, str]:
    """Resolve ``(node_id, title, ebs_code, path)`` visible at cutoff for a stage or direct item."""
    bucket = mapping_index.get((target_doctype, target_name)) or {}
    fallback_title = ""
    fallback_code = ""
    fallback_path = ""

    if bucket.get("latest_pre") is not None:
        row = bucket["latest_pre"]
        node_id = (row.new_node or "").strip() or None
        fallback_title = row.new_title or ""
        fallback_code = row.new_ebs_code or ""
        fallback_path = row.new_path_snapshot or ""
    elif bucket.get("earliest_post_change") is not None:
        row = bucket["earliest_post_change"]
        node_id = (row.old_node or "").strip() or None
        fallback_title = row.old_title or ""
        fallback_code = row.old_ebs_code or ""
        fallback_path = row.old_path_snapshot or ""
    elif evidence_node:
        node_id = (evidence_node or "").strip() or None
    else:
        node_id = (current_node or "").strip() or None

    if not node_id:
        return None, "", "", ""

    node = hist_nodes.get(node_id)
    if node:
        return (
            node_id,
            (node.get("title") or fallback_title or "").strip(),
            (node.get("ebs_code") or fallback_code or "").strip(),
            hist_paths.get(node_id) or fallback_path,
        )
    return node_id, fallback_title, fallback_code, fallback_path


def _serialize_bands_for_handoff(bands_json: str | None, qty: float, unit_price: float) -> list[dict]:
    parsed = parse_bands(bands_json) if bands_json else []
    if parsed:
        return [
            {
                "from_qty": flt(b["from_qty"]),
                "to_qty": flt(b["to_qty"]),
                "qty": flt(b["qty"]),
                "rate": flt(b["rate"]),
            }
            for b in parsed
        ]
    if flt(qty) > TOLERANCE:
        return [
            {
                "from_qty": 0.0,
                "to_qty": flt(qty),
                "qty": flt(qty),
                "rate": flt(unit_price),
            }
        ]
    return []


def get_accepted_progress_as_of(
    boq_header: str,
    period_cutoff_date: str,
    *,
    locking: bool = False,
) -> dict:
    """Reproducible read-only Phase 1 -> Phase 2 handoff query as of end of ``period_cutoff_date``
    in the site timezone.

    Cutoff & reproducibility guarantees (Slice 1B-2):
    - Uses end of ``period_cutoff_date`` (``23:59:59.999999``) in the site timezone.
    - Includes Accepted regular/correction rows only when
      ``measurement_date <= period_cutoff_date <= cutoff_date`` AND
      ``qs_accepted_on <= cutoff_end``.
    - Reports Accepted rows assigned to ``<= cutoff_date`` whose ``qs_accepted_on`` falls
      strictly after ``cutoff_end`` separately as ``late_accepted_qty`` and ``late_activity``
      with ``observed_at``; they enter the next eligible cutoff's cumulative total.
    - Includes Accepted ``Opening Measurement`` rows whose cutover ``period_cutoff_date <= cutoff_date``;
      flags ``pre_opening_history_unavailable = True`` where only a post-cutoff positive cutover
      balance exists.
    - Resolves scope quantity, commercial pricing status, effective unit price, rate application
      basis, rate bands, and WBS location/path strictly from effective, approved evidence visible
      at ``cutoff_end`` (reproducible across subsequent repricing, later corrections, stage moves,
      and WBS location renames).
    """
    if not boq_header or not str(boq_header).strip():
        frappe.throw(_("BOQ Header is required."), frappe.ValidationError)
    if not period_cutoff_date or not str(period_cutoff_date).strip():
        frappe.throw(_("Period Cutoff Date is required."), frappe.ValidationError)

    header = _enforce_progress_query_authority(
        str(boq_header).strip(),
        locking=locking,
        allowed_roles=_IPC_READER_ROLES if _IPC_READER_CONTEXT.get() else BROWSE_ROLES,
    )
    cutoff_date = getdate(period_cutoff_date)
    cutoff_date_str = cutoff_date.isoformat()
    cutoff_end_dt = datetime(cutoff_date.year, cutoff_date.month, cutoff_date.day, 23, 59, 59, 999999)
    cutoff_end_str = cutoff_end_dt.strftime("%Y-%m-%d %H:%M:%S.%f")
    site_tz = get_system_timezone()
    observed_at_str = str(now_datetime())
    user = frappe.session.user
    governed = bool(_location_evidence.governance_state(header.name, locking=locking).get("governed"))
    if governed:
        _location_evidence.assert_governed_schema_ready(header.name)
        _location_evidence.assert_full_header_scope(header.project, header.name, user, locking=locking)
    allowed_nodes = _get_allowed_execution_nodes_for_user(user)

    def _deny_unpermitted_handoff():
        frappe.throw(
            _("Not permitted to read complete Progress Measurement handoff for BOQ Header '{0}'.").format(
                header.name
            ),
            frappe.PermissionError,
        )

    # 1. Load ALL BOQ Items on header (permission & cutoff existence enforced before returning)
    has_pricing_status = _reader_has_column("BOQ Item", "pricing_status")
    has_item_var = _reader_has_column("BOQ Item", "is_variation_item")
    has_import_mode = _reader_has_column("BOQ Item", "import_mode")
    has_struct_var = _reader_has_column("BOQ Structure", "is_variation_item")
    extra_item_cols = ""
    if has_pricing_status:
        extra_item_cols += ", it.pricing_status"
    if has_item_var:
        extra_item_cols += ", it.is_variation_item"
    if has_import_mode:
        extra_item_cols += ", it.import_mode"
    if has_struct_var:
        extra_item_cols += ", bs.is_variation_item AS structure_is_variation_item"
    # SQL fragments are fixed schema-dependent constants; values use bound parameters.
    raw_items = _reader_sql(  # nosemgrep: frappe-sql-format-injection
        f"""
        SELECT it.name, it.structure, it.unit, it.quantity, it.original_qty,
               it.contract_unit_price, it.factor, it.planned_execution_node,
               bs.title AS structure_title{extra_item_cols}
        FROM `tabBOQ Item` it
        LEFT JOIN `tabBOQ Structure` bs ON bs.name = it.structure
        WHERE it.boq_header = %s
        ORDER BY it.name ASC
        """,
        (header.name,),
        as_dict=True,
        locking=locking,
    )
    all_item_ids = [it.name for it in raw_items]

    # 2. Load ALL BOQ Item Stages (including omitted stages for historical traceability)
    has_plan_status = _reader_has_column("BOQ Item Stage", "stage_plan_status")
    plan_status_col = (
        ", COALESCE(stage_plan_status, 'Active') AS stage_plan_status" if has_plan_status else ""
    )
    if all_item_ids:
        # SQL fragments are fixed schema-dependent constants; values use bound parameters.
        raw_stages = _reader_sql(  # nosemgrep: frappe-sql-format-injection
            f"""
            SELECT name, boq_item, stage_code, stage_name, planned_qty, execution_node{plan_status_col}
            FROM `tabBOQ Item Stage`
            WHERE boq_header = %s
              AND boq_item IN %s
            ORDER BY boq_item ASC, stage_code ASC, name ASC
            """,
            (header.name, tuple(all_item_ids)),
            as_dict=True,
            locking=locking,
        )
    else:
        raw_stages = []

    # 3. Load BOQ Quantity Revisions across header for scope/pricing & post-lock addition existence
    revs_by_item: dict[str, list] = {}
    if all_item_ids and _reader_table_exists("BOQ Quantity Revision"):
        rev_cols = [
            "name",
            "boq_item",
            "revision_type",
            "revision_date",
            "status",
            "revised_qty",
            "contract_unit_price",
            "revised_unit_price",
            "approved_on",
            "creation",
            "modified",
        ]
        for opt_col in (
            "effective_date",
            "scope_status",
            "scope_approved_on",
            "pricing_status",
            "rate_application_basis",
            "rate_bands_json",
            "pricing_factor",
        ):
            if _reader_has_column("BOQ Quantity Revision", opt_col):
                rev_cols.append(opt_col)
        # SQL fragments are fixed schema-dependent constants; values use bound parameters.
        rev_rows = _reader_sql(  # nosemgrep: frappe-sql-format-injection
            f"""
            SELECT {", ".join(rev_cols)}
            FROM `tabBOQ Quantity Revision`
            WHERE boq_header = %s
              AND boq_item IN %s
              AND status != 'Rejected'
            ORDER BY creation ASC, name ASC
            """,
            (header.name, tuple(all_item_ids)),
            as_dict=True,
            locking=locking,
        )
        for rev in rev_rows:
            revs_by_item.setdefault(rev.boq_item, []).append(rev)

    # 4. Reconstruct historical WBS node titles/paths, mapping audit state & stage plan as of cutoff
    hist_nodes, hist_paths = _build_historical_node_map(
        header.project, cutoff_end_str, allowed_nodes=allowed_nodes, locking=locking
    )
    mapping_index = _build_historical_mapping_index(header.name, cutoff_end_dt, locking=locking)
    stage_plan_map = _build_historical_stage_plan_map(
        header.name, cutoff_date_str, cutoff_end_str, raw_stages, locking=locking
    )

    # 5. Load all Accepted Progress Measurement lines for header and classify around cutoff
    has_ret_explicit_col = _reader_has_column("Progress Measurement Line", "retention_is_explicit")
    has_loc_cols = all(
        _reader_has_column("Progress Measurement Line", column)
        for column in (
            "project_location",
            "measurement_policy_version",
            "basis_qty_snapshot",
            "entry_mode",
            "is_explicit_zero",
            "entered_value_raw",
            "location_ref",
            "percent_retention",
            "retention_note_ref",
            "reference_rate",
            "reference_rate_is_explicit",
        )
    )
    if has_loc_cols:
        pm_rows = _reader_sql(
            """
            SELECT line.name AS line_name, pm.name AS pm_name, pm.measurement_type,
                   pm.measurement_date, pm.period_cutoff_date, pm.qs_accepted_on,
                   pm.imported_on, pm.is_system_opening, pm.creation AS pm_creation,
                   line.boq_item, line.boq_item_stage, line.execution_node,
                   line.period_qty_delta, line.idx, line.pricing_revision_snapshot,
                   line.location_ref, line.percent_retention, line.retention_note_ref,
                   line.reference_rate, line.reference_rate_is_explicit,
                   line.project_location, line.measurement_policy_version,
                   line.basis_qty_snapshot, line.entry_mode, line.is_explicit_zero,
                   line.entered_value_raw
            FROM `tabProgress Measurement Line` line
            INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
            WHERE pm.boq_header = %s
              AND pm.status = 'Accepted'
            ORDER BY pm.period_cutoff_date ASC, pm.measurement_date ASC,
                     COALESCE(pm.qs_accepted_on, pm.imported_on, pm.creation) ASC,
                     pm.name ASC, line.idx ASC
            """,
            (header.name,),
            as_dict=True,
            locking=locking,
        )
    else:
        pm_rows = _reader_sql(
            """
            SELECT line.name AS line_name, pm.name AS pm_name, pm.measurement_type,
                   pm.measurement_date, pm.period_cutoff_date, pm.qs_accepted_on,
                   pm.imported_on, pm.is_system_opening, pm.creation AS pm_creation,
                   line.boq_item, line.boq_item_stage, line.execution_node,
                   line.period_qty_delta, line.idx
            FROM `tabProgress Measurement Line` line
            INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
            WHERE pm.boq_header = %s
              AND pm.status = 'Accepted'
            ORDER BY pm.period_cutoff_date ASC, pm.measurement_date ASC,
                     COALESCE(pm.qs_accepted_on, pm.imported_on, pm.creation) ASC,
                     pm.name ASC, line.idx ASC
            """,
            (header.name,),
            as_dict=True,
            locking=locking,
        )

    if has_ret_explicit_col and pm_rows:
        ret_flag_rows = _reader_sql(
            """
            SELECT line.name AS line_name, line.retention_is_explicit
            FROM `tabProgress Measurement Line` line
            INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
            WHERE pm.boq_header = %s
              AND pm.status = 'Accepted'
            """,
            (header.name,),
            as_dict=True,
            locking=locking,
        )
        ret_flags = {
            str(row.get("line_name") or row.get("name") or ""): cint(row.get("retention_is_explicit"))
            for row in (ret_flag_rows or ())
        }
        for row in pm_rows:
            row["retention_is_explicit"] = ret_flags.get(str(row.line_name), 0)

    D0 = Decimal("0.00")
    D_TOL = Decimal(str(TOLERANCE))
    resolver = None
    if governed:
        resolver = _location_evidence.CutoffLocationResolver(
            header.name,
            header.project,
            cutoff_date_str,
            cutoff_end_dt,
            pm_rows=pm_rows,
            locking=locking,
        )
    rev_rate_by_id: dict[str, Decimal] = {}

    def _finite_decimal_or_none(value):
        if value in (None, ""):
            return None
        try:
            candidate = Decimal(str(value))
        except Exception:
            return None
        return candidate if candidate.is_finite() else None

    for rev_list in revs_by_item.values():
        for rev in rev_list:
            rev_price = _finite_decimal_or_none(rev.get("revised_unit_price"))
            base_price = _finite_decimal_or_none(rev.get("contract_unit_price"))
            eff_rev_price = rev_price if rev_price is not None and rev_price > Decimal("0") else base_price
            if eff_rev_price is not None:
                rev_rate_by_id[rev.get("name")] = eff_rev_price

    cum_by_target: dict[tuple[str, str | None], Decimal] = {}
    opening_by_target: dict[tuple[str, str | None], Decimal] = {}
    late_by_target: dict[tuple[str, str | None], Decimal] = {}
    evidence_node_by_target: dict[tuple[str, str | None], str] = {}
    opening_date_by_target: dict[tuple[str, str | None], str] = {}
    pre_opening_unavailable_by_target: dict[tuple[str, str | None], str] = {}
    cutoff_existence_pms_by_target: dict[tuple[str, str | None], set[str]] = {}
    pre_opening_pms_by_target: dict[tuple[str, str | None], set[str]] = {}
    late_activity_entries: list[tuple[tuple[str, str | None], dict]] = []
    locations_by_pair: dict[tuple[str, str | None], set] = {}
    id_cum: dict[tuple, Decimal] = {}
    id_opening: dict[tuple, Decimal] = {}
    id_late: dict[tuple, Decimal] = {}
    id_pm_ids: dict[tuple, set[str]] = {}
    id_line_ids: dict[tuple, list[str]] = {}
    id_m_dates: dict[tuple, set[str]] = {}
    id_acc_dates: dict[tuple, set[str]] = {}
    id_latest_ret: dict[tuple, tuple[Decimal, str]] = {}
    id_latest_rate: dict[tuple, tuple[Decimal, str, str]] = {}
    all_item_id_set = set(all_item_ids)
    all_stage_id_set = {st.name for st in raw_stages}

    def _record_id_line_rate(id_key, pm_line) -> None:
        raw_rate = pm_line.get("reference_rate")
        rate_dec = None
        if raw_rate is not None and raw_rate != "":
            rate_dec = Decimal(str(raw_rate))
        is_explicit = False
        if cint(pm_line.get("reference_rate_is_explicit")) == 1 and rate_dec is not None:
            is_explicit = True
        if is_explicit and rate_dec is not None:
            id_latest_rate[id_key] = (
                rate_dec,
                "Measurement Line",
                pm_line.get("line_name") or pm_line.get("name") or "",
            )
        elif pm_line.get("pricing_revision_snapshot") and pm_line.pricing_revision_snapshot in rev_rate_by_id:
            prev_entry = id_latest_rate.get(id_key)
            if prev_entry is None or prev_entry[1] != "Measurement Line":
                id_latest_rate[id_key] = (
                    rev_rate_by_id[pm_line.pricing_revision_snapshot],
                    "Pricing Revision Snapshot",
                    pm_line.pricing_revision_snapshot,
                )

    def _record_identity_line(id_key, row, *, line_date, acc_dt, include_line: bool = True):
        id_pm_ids.setdefault(id_key, set()).add(row.pm_name)
        if include_line:
            id_line_ids.setdefault(id_key, []).append(row.get("line_name") or row.get("name") or "")
            id_m_dates.setdefault(id_key, set()).add(line_date.isoformat())
            if acc_dt is not None:
                id_acc_dates.setdefault(id_key, set()).add(str(acc_dt))
        raw_ret = row.get("percent_retention")
        if governed and _location_evidence.retention_is_explicit(row, has_flag_col=has_ret_explicit_col):
            id_latest_ret[id_key] = (Decimal(str(raw_ret)), row.get("line_name") or row.get("name") or "")
        if governed:
            _record_id_line_rate(id_key, row)

    for row in pm_rows:
        if row.boq_item not in all_item_id_set:
            continue
        st_id = (row.boq_item_stage or "").strip() or None
        if st_id and st_id not in all_stage_id_set:
            continue

        m_date = getdate(row.measurement_date)
        p_date = getdate(row.period_cutoff_date)
        if m_date > p_date:
            continue

        raw_loc_ref = (row.get("location_ref") or "").strip()
        if governed:
            line_meta = resolver.classify_line(row)
            identity_key = line_meta["identity_key"]
            loc_ref = line_meta.get("location_ref") or raw_loc_ref
            delta = line_meta["contribution"]
        else:
            line_meta = None
            identity_key = ("REF", "")
            loc_ref = raw_loc_ref
            delta = Decimal(
                str(row.get("period_qty_delta") if row.get("period_qty_delta") not in (None, "") else 0)
            )
        pair_key = (row.boq_item, st_id)
        id_key = (row.boq_item, st_id, identity_key)

        # Genuine system migration openings (created by cutover import without QS acceptance)
        # follow period_cutoff_date as documented cutover date. Human-reviewed Opening
        # Measurement sheets follow the QS acceptance timestamp just like regular sheets.
        is_genuine_system_opening = (
            row.measurement_type == "Opening Measurement"
            and cint(row.is_system_opening) == 1
            and not row.qs_accepted_on
        )
        if is_genuine_system_opening:
            p_iso = p_date.isoformat()
            if p_date <= cutoff_date:
                prev_open = opening_date_by_target.get(pair_key)
                if prev_open is None or p_iso < prev_open:
                    opening_date_by_target[pair_key] = p_iso
                cutoff_existence_pms_by_target.setdefault(pair_key, set()).add(row.pm_name)
                locations_by_pair.setdefault(pair_key, set()).add(identity_key)
                cum_by_target[pair_key] = cum_by_target.get(pair_key, D0) + delta
                opening_by_target[pair_key] = opening_by_target.get(pair_key, D0) + delta
                id_cum[id_key] = id_cum.get(id_key, D0) + delta
                id_opening[id_key] = id_opening.get(id_key, D0) + delta
                _record_identity_line(id_key, row, line_date=m_date, acc_dt=None)
                if row.execution_node:
                    evidence_node_by_target[pair_key] = row.execution_node
            elif delta > D_TOL:
                prev_open = opening_date_by_target.get(pair_key)
                if prev_open is None or p_iso < prev_open:
                    opening_date_by_target[pair_key] = p_iso
                prev_unavail = pre_opening_unavailable_by_target.get(pair_key)
                if prev_unavail is None or p_iso < prev_unavail:
                    pre_opening_unavailable_by_target[pair_key] = p_iso
                pre_opening_pms_by_target.setdefault(pair_key, set()).add(row.pm_name)
            continue

        # Regular Period, Dated Adjustment / Correction, & human-reviewed Opening Measurement
        if m_date > cutoff_date or p_date > cutoff_date:
            continue

        cutoff_existence_pms_by_target.setdefault(pair_key, set()).add(row.pm_name)
        acc_dt = get_datetime(row.qs_accepted_on) if row.qs_accepted_on else None
        if acc_dt is not None and acc_dt <= cutoff_end_dt:
            locations_by_pair.setdefault(pair_key, set()).add(identity_key)
            cum_by_target[pair_key] = cum_by_target.get(pair_key, D0) + delta
            id_cum[id_key] = id_cum.get(id_key, D0) + delta
            if row.measurement_type == "Opening Measurement":
                opening_by_target[pair_key] = opening_by_target.get(pair_key, D0) + delta
                id_opening[id_key] = id_opening.get(id_key, D0) + delta
            _record_identity_line(id_key, row, line_date=m_date, acc_dt=acc_dt)
            if row.execution_node:
                evidence_node_by_target[pair_key] = row.execution_node
        else:
            late_by_target[pair_key] = late_by_target.get(pair_key, D0) + delta
            id_late[id_key] = id_late.get(id_key, D0) + delta
            locations_by_pair.setdefault(pair_key, set()).add(identity_key)
            late_entry = {
                "progress_measurement": row.pm_name,
                "measurement_line": row.get("line_name") or row.get("name") or "",
                "measurement_type": row.measurement_type,
                "measurement_date": m_date.isoformat(),
                "period_cutoff_date": p_date.isoformat(),
                "qs_accepted_on": str(row.qs_accepted_on) if row.qs_accepted_on else None,
                "observed_at": observed_at_str,
                "boq_item": row.boq_item,
                "boq_item_stage": st_id,
                "location_ref": loc_ref,
                "period_qty_delta": float(delta),
            }
            if governed and line_meta:
                late_entry.update(
                    {
                        "project_location": line_meta.get("project_location") or "",
                        "location_code_snapshot": (line_meta.get("labels") or {}).get(
                            "location_code_snapshot", ""
                        ),
                        "location_title_snapshot": (line_meta.get("labels") or {}).get(
                            "location_title_snapshot", ""
                        ),
                        "location_villa_no_snapshot": (line_meta.get("labels") or {}).get(
                            "location_villa_no_snapshot", ""
                        ),
                    }
                )
            late_activity_entries.append((pair_key, late_entry))

    def _rev_effective_date(rev):
        return getdate(rev.get("effective_date") or rev.get("revision_date"))

    def _rev_visible_at_cutoff(rev) -> bool:
        if _rev_effective_date(rev) > cutoff_date:
            return False
        scope_ok = rev.get("scope_status") == "Scope Approved" and (
            rev.get("scope_approved_on") is None
            or get_datetime(rev.get("scope_approved_on")) <= cutoff_end_dt
        )
        price_ok = rev.status == "Approved" and (
            rev.get("approved_on") is None or get_datetime(rev.get("approved_on")) <= cutoff_end_dt
        )
        return bool(scope_ok or price_ok)

    # 6. Reconstruct which BOQ Items and Stages existed at cutoff
    items_with_cutoff_pms = {it_id for (it_id, _st_id) in cutoff_existence_pms_by_target}
    existent_items = []
    for it in raw_items:
        it_revs = revs_by_item.get(it.name, [])
        has_orig_lock = any(r.revision_type == "Original Lock" for r in it_revs)
        is_post_lock_addition = (not has_orig_lock) and (
            cint(it.get("is_variation_item")) == 1
            or cint(it.get("structure_is_variation_item")) == 1
            or (it.get("import_mode") or "") == "Variation"
            or any(r.revision_type in ("New Drawing Work Item", "New Item") for r in it_revs)
        )
        if is_post_lock_addition:
            existed_at_cutoff = (it.name in items_with_cutoff_pms) or any(
                _rev_visible_at_cutoff(r) for r in it_revs
            )
            if not existed_at_cutoff:
                continue
        existent_items.append(it)

    existent_item_ids = {it.name for it in existent_items}
    stages_by_item: dict[str, list] = {}
    existent_stages = []
    existent_stage_ids: set[str] = set()
    for st in raw_stages:
        if st.boq_item not in existent_item_ids:
            continue
        st_plan_state = stage_plan_map.get(st.name) or {"existed": True}
        st_has_cutoff_pm = (st.boq_item, st.name) in cutoff_existence_pms_by_target
        if not st_plan_state.get("existed", True) and not st_has_cutoff_pm:
            continue
        existent_stages.append(st)
        existent_stage_ids.add(st.name)
        stages_by_item.setdefault(st.boq_item, []).append(st)

    # 7. Fail-closed visibility enforcement over all cutoff-existent items, stages, nodes, and sheets
    resolved_direct_nodes: dict[str, tuple[str | None, str, str, str]] = {}
    for it in existent_items:
        if user != "Administrator" and not frappe.has_permission("BOQ Item", "read", doc=it.name):
            _deny_unpermitted_handoff()
        direct_loc = _resolve_target_location_at_cutoff(
            "BOQ Item",
            it.name,
            it.planned_execution_node,
            evidence_node_by_target.get((it.name, None)),
            mapping_index,
            hist_nodes,
            hist_paths,
        )
        if allowed_nodes is not None and direct_loc[0] and direct_loc[0] not in allowed_nodes:
            _deny_unpermitted_handoff()
        resolved_direct_nodes[it.name] = direct_loc

    resolved_stage_nodes: dict[str, tuple[str | None, str, str, str]] = {}
    for st in existent_stages:
        if user != "Administrator" and not frappe.has_permission("BOQ Item Stage", "read", doc=st.name):
            _deny_unpermitted_handoff()
        st_loc = _resolve_target_location_at_cutoff(
            "BOQ Item Stage",
            st.name,
            st.execution_node,
            evidence_node_by_target.get((st.boq_item, st.name)),
            mapping_index,
            hist_nodes,
            hist_paths,
        )
        if allowed_nodes is not None and st_loc[0] and st_loc[0] not in allowed_nodes:
            _deny_unpermitted_handoff()
        resolved_stage_nodes[st.name] = st_loc

    if user != "Administrator":
        pm_perm_cache: dict[str, bool] = {}
        for pm_map in (cutoff_existence_pms_by_target, pre_opening_pms_by_target):
            for (item_id, st_id), pm_names in pm_map.items():
                if item_id not in existent_item_ids:
                    continue
                if st_id is not None and st_id not in existent_stage_ids:
                    continue
                for pm_name in pm_names:
                    if pm_name not in pm_perm_cache:
                        pm_perm_cache[pm_name] = False
                        if frappe.has_permission("Progress Measurement", "read", doc=pm_name):
                            pm_perm_cache[pm_name] = True
                    if not pm_perm_cache[pm_name]:
                        _deny_unpermitted_handoff()

    late_activity = [
        entry
        for (item_id, st_id), entry in late_activity_entries
        if item_id in existent_item_ids and (st_id is None or st_id in existent_stage_ids)
    ]

    # 8. Resolve effective scope/rates visible at cutoff for each existent item

    def _resolve_item_scope_and_pricing(item):
        revs = revs_by_item.get(item.name, [])
        baselines = [r for r in revs if r.revision_type == "Original Lock"]
        baseline = baselines[-1] if baselines else None

        original_qty = (
            flt(baseline.revised_qty)
            if baseline is not None
            else flt(item.original_qty if item.original_qty is not None else item.quantity)
        )
        original_unit_price = (
            flt(
                baseline.revised_unit_price
                if baseline.revised_unit_price is not None and flt(baseline.revised_unit_price) > 0
                else (baseline.contract_unit_price or item.contract_unit_price)
            )
            if baseline is not None
            else flt(item.contract_unit_price)
        )
        original_factor = flt((baseline.get("pricing_factor") if baseline else None) or item.factor or 1.0)

        # Effective scope-approved non-baseline revisions visible at cutoff_end_dt
        eligible_scope = []
        eligible_priced = []
        for rev in revs:
            if rev.revision_type == "Original Lock":
                continue
            eff_d = _rev_effective_date(rev)
            if eff_d > cutoff_date:
                continue

            if rev.get("scope_status") == "Scope Approved":
                s_ts = rev.get("scope_approved_on") or rev.get("approved_on")
                if s_ts is None or get_datetime(s_ts) <= cutoff_end_dt:
                    eligible_scope.append(rev)

            if rev.status == "Approved" and (rev.get("pricing_status") or "Priced") != "Pending Pricing":
                p_ts = rev.get("approved_on")
                if p_ts is None or get_datetime(p_ts) <= cutoff_end_dt:
                    eligible_priced.append(rev)

        scope_rev = None
        if eligible_scope:
            eligible_scope.sort(
                key=lambda r: (
                    _rev_effective_date(r),
                    get_datetime(
                        r.get("scope_approved_on") or r.get("approved_on") or r.modified or r.creation
                    ),
                    get_datetime(r.creation),
                    r.name,
                ),
                reverse=True,
            )
            scope_rev = eligible_scope[0]

        priced_rev = None
        if eligible_priced:
            eligible_priced.sort(
                key=lambda r: (
                    _rev_effective_date(r),
                    get_datetime(r.get("approved_on") or r.modified or r.creation),
                    get_datetime(r.creation),
                    r.name,
                ),
                reverse=True,
            )
            priced_rev = eligible_priced[0]

        drawing_revised_qty = flt(scope_rev.revised_qty) if scope_rev is not None else None
        current_revised_qty = flt(priced_rev.revised_qty) if priced_rev is not None else original_qty
        effective_approved_qty = (
            drawing_revised_qty if drawing_revised_qty is not None else current_revised_qty
        )

        if scope_rev is not None:
            scope_is_priced_at_cutoff = bool(
                priced_rev is not None and priced_rev.name == scope_rev.name
            ) or bool(
                scope_rev.status == "Approved"
                and (scope_rev.get("pricing_status") or "Commercially Approved") != "Pending Pricing"
                and (
                    scope_rev.get("approved_on") is None
                    or get_datetime(scope_rev.get("approved_on")) <= cutoff_end_dt
                )
            )
            if scope_is_priced_at_cutoff:
                raw_ps = (scope_rev.get("pricing_status") or "").strip()
                pricing_status = (
                    raw_ps
                    if raw_ps in ("Provisional Rate", "Commercially Approved")
                    else "Commercially Approved"
                )
            else:
                pricing_status = "Pending Pricing"
        elif priced_rev is not None:
            raw_ps = (priced_rev.get("pricing_status") or "").strip()
            pricing_status = (
                raw_ps if raw_ps in ("Provisional Rate", "Commercially Approved") else "Commercially Approved"
            )
        elif baseline is not None:
            pricing_status = "Contract Priced"
        else:
            pricing_status = (
                (item.get("pricing_status") or "Contract Priced") if has_pricing_status else "Contract Priced"
            )

        pricing_source = priced_rev or baseline
        if pricing_source is not None:
            rate_basis = (pricing_source.get("rate_application_basis") or RATE_BASIS_UNCHANGED).strip()
            rev_price = pricing_source.get("revised_unit_price")
            if rev_price is not None and (flt(rev_price) > 0 or rate_basis != RATE_BASIS_UNCHANGED):
                eff_price = flt(rev_price)
            else:
                eff_price = flt(pricing_source.get("contract_unit_price") or original_unit_price)
            eff_factor = flt(pricing_source.get("pricing_factor") or original_factor)
            bands = _serialize_bands_for_handoff(
                pricing_source.get("rate_bands_json"), current_revised_qty, eff_price
            )
        else:
            rate_basis = RATE_BASIS_UNCHANGED
            eff_price = original_unit_price
            eff_factor = original_factor
            bands = _serialize_bands_for_handoff(None, current_revised_qty, eff_price)

        return {
            "original_qty": original_qty,
            "drawing_revised_qty": drawing_revised_qty,
            "current_revised_qty": current_revised_qty,
            "effective_approved_qty": effective_approved_qty,
            "effective_scope_revision": scope_rev.name if scope_rev is not None else None,
            "effective_pricing_revision": pricing_source.name if pricing_source is not None else None,
            "pricing_status": pricing_status,
            "effective_unit_price": eff_price,
            "rate_application_basis": rate_basis,
            "rate_bands": bands,
            "factor": eff_factor,
        }

    # 9. Assemble item & stage breakdown payload
    result_items: list[dict] = []
    any_pre_opening_unavailable = False
    header_opening_dates: list[str] = []

    def _node_for_identity(
        *,
        item,
        st_id,
        st_row,
        identity_key,
        node_type,
        node_id,
        node_title,
        node_code,
        node_path,
        stage_plan_status,
        default_planned_qty,
        scope_pricing,
    ):
        loc_meta = resolver.metadata_for_identity(item.name, st_id, identity_key)
        loc_output = (
            loc_meta["location_code_snapshot"] if loc_meta.get("project_location") else identity_key[1]
        )
        planned_qty = (
            loc_meta["unit_effective_planned_qty"]
            if loc_meta.get("project_location")
            else _location_evidence._serialize_dec(default_planned_qty)
        )
        id_key = (item.name, st_id, identity_key)
        ret_entry = id_latest_ret.get(id_key)
        rate_entry = id_latest_rate.get(id_key)
        return _location_evidence.build_evidence_node(
            node_type=node_type,
            boq_item_stage=st_row.get("name") if st_id else None,
            stage_code=(st_row.get("stage_code") or "") if st_row else "",
            stage_name=(st_row.get("stage_name") or "") if st_row else "",
            stage_plan_status=stage_plan_status,
            planned_qty=planned_qty,
            execution_node=node_id,
            execution_node_title=node_title,
            execution_node_ebs_code=node_code,
            execution_node_path=node_path,
            location_ref=loc_output,
            cum_accepted_measured_qty=_location_evidence._serialize_dec(id_cum.get(id_key, D0)),
            opening_balance_qty=_location_evidence._serialize_dec(id_opening.get(id_key, D0)),
            late_accepted_qty=_location_evidence._serialize_dec(id_late.get(id_key, D0)),
            percent_retention=(
                _location_evidence._serialize_dec(ret_entry[0]) if ret_entry is not None else None
            ),
            retention_is_explicit=ret_entry is not None,
            effective_retention_line_id=ret_entry[1] if ret_entry is not None else None,
            reference_rate=(
                _location_evidence._serialize_dec(rate_entry[0]) if rate_entry is not None else None
            ),
            reference_rate_is_explicit=rate_entry is not None,
            reference_rate_source=rate_entry[1] if rate_entry is not None else "",
            effective_rate_source_ref=rate_entry[2] if rate_entry is not None else None,
            progress_measurement_ids=sorted(id_pm_ids.get(id_key, set())),
            measurement_line_ids=list(id_line_ids.get(id_key, ())),
            measurement_dates=sorted(id_m_dates.get(id_key, set())),
            qs_acceptance_dates=sorted(id_acc_dates.get(id_key, set())),
            location_meta=loc_meta,
        )

    for item in existent_items:
        scope_pricing = _resolve_item_scope_and_pricing(item)
        direct_key = (item.name, None)
        direct_cum_dec = cum_by_target.get(direct_key, D0)
        direct_opening_dec = opening_by_target.get(direct_key, D0)
        direct_late_dec = late_by_target.get(direct_key, D0)
        direct_unavail_date = pre_opening_unavailable_by_target.get(direct_key)
        direct_open_date = opening_date_by_target.get(direct_key)
        direct_node_id, direct_title, direct_code, direct_node_path = resolved_direct_nodes[item.name]

        item_stage_rows: list[dict] = []
        item_evidence_nodes: list[dict] = []
        item_cum_dec = direct_cum_dec
        item_opening_dec = direct_opening_dec
        item_late_dec = direct_late_dec
        item_unavail_dates: list[str] = [direct_unavail_date] if direct_unavail_date else []
        item_open_dates: list[str] = [direct_open_date] if direct_open_date else []

        if governed:
            direct_locs = sorted(locations_by_pair.get(direct_key, set()))
            if not stages_by_item.get(item.name) and not direct_locs:
                direct_locs = [("REF", "")]
            for identity_key in direct_locs:
                item_evidence_nodes.append(
                    _node_for_identity(
                        item=item,
                        st_id=None,
                        st_row=None,
                        identity_key=identity_key,
                        node_type="BOQ Item",
                        node_id=direct_node_id,
                        node_title=direct_title,
                        node_code=direct_code,
                        node_path=direct_node_path,
                        stage_plan_status="Active",
                        default_planned_qty=Decimal(str(scope_pricing["effective_approved_qty"])),
                        scope_pricing=scope_pricing,
                    )
                )

        for st in stages_by_item.get(item.name, ()):
            skey = (item.name, st.name)
            st_cum_dec = cum_by_target.get(skey, D0)
            st_opening_dec = opening_by_target.get(skey, D0)
            st_late_dec = late_by_target.get(skey, D0)
            st_unavail_date = pre_opening_unavailable_by_target.get(skey)
            st_open_date = opening_date_by_target.get(skey)
            st_node_id, st_node_title, st_node_code, st_node_path = resolved_stage_nodes[st.name]

            item_cum_dec = item_cum_dec + st_cum_dec
            item_opening_dec = item_opening_dec + st_opening_dec
            item_late_dec = item_late_dec + st_late_dec
            if st_unavail_date:
                item_unavail_dates.append(st_unavail_date)
            if st_open_date:
                item_open_dates.append(st_open_date)

            st_plan_state = stage_plan_map.get(st.name) or {
                "planned_qty": flt(st.planned_qty),
                "stage_plan_status": st.get("stage_plan_status") or "Active",
            }
            st_planned_dec = Decimal(str(st_plan_state["planned_qty"]))
            item_stage_rows.append(
                {
                    "boq_item_stage": st.name,
                    "stage_code": st.stage_code or "",
                    "stage_name": st.stage_name or "",
                    "stage_plan_status": st_plan_state["stage_plan_status"],
                    "planned_qty": float(st_planned_dec),
                    "execution_node": st_node_id,
                    "execution_node_title": st_node_title,
                    "execution_node_ebs_code": st_node_code,
                    "execution_node_path": st_node_path,
                    "cum_accepted_measured_qty": float(st_cum_dec),
                    "opening_balance_qty": float(st_opening_dec),
                    "late_accepted_qty": float(st_late_dec),
                    "pre_opening_history_unavailable": bool(st_unavail_date),
                    "opening_cutover_date": st_open_date,
                }
            )
            if governed:
                st_locs = sorted(locations_by_pair.get(skey, set())) or [("REF", "")]
                for identity_key in st_locs:
                    item_evidence_nodes.append(
                        _node_for_identity(
                            item=item,
                            st_id=st.name,
                            st_row=st,
                            identity_key=identity_key,
                            node_type="Stage",
                            node_id=st_node_id,
                            node_title=st_node_title,
                            node_code=st_node_code,
                            node_path=st_node_path,
                            stage_plan_status=st_plan_state["stage_plan_status"],
                            default_planned_qty=st_planned_dec,
                            scope_pricing=scope_pricing,
                        )
                    )

        item_pre_opening_unavailable = bool(item_unavail_dates)
        if item_pre_opening_unavailable:
            any_pre_opening_unavailable = True
        if item_open_dates:
            header_opening_dates.extend(item_open_dates)

        eff_approved = flt(scope_pricing["effective_approved_qty"])
        item_cum = float(item_cum_dec)
        item_opening = float(item_opening_dec)
        item_late = float(item_late_dec)
        exceeds_qty = float(item_cum_dec - Decimal(str(eff_approved)))
        if exceeds_qty <= TOLERANCE:
            exceeds_qty = 0.0

        item_payload = {
            "boq_item": item.name,
            "boq_structure": item.structure,
            "title": item.structure_title or item.name,
            "uom": item.unit,
            "factor": scope_pricing["factor"],
            "original_qty": scope_pricing["original_qty"],
            "drawing_revised_qty": scope_pricing["drawing_revised_qty"],
            "current_revised_qty": scope_pricing["current_revised_qty"],
            "effective_approved_qty": eff_approved,
            "effective_scope_revision": scope_pricing["effective_scope_revision"],
            "effective_pricing_revision": scope_pricing["effective_pricing_revision"],
            "pricing_status": scope_pricing["pricing_status"],
            "effective_unit_price": scope_pricing["effective_unit_price"],
            "rate_application_basis": scope_pricing["rate_application_basis"],
            "rate_bands": scope_pricing["rate_bands"],
            "cum_accepted_measured_qty": item_cum,
            "opening_balance_qty": item_opening,
            "late_accepted_qty": item_late,
            "exceeds_approved_scope_qty": exceeds_qty,
            "pre_opening_history_unavailable": item_pre_opening_unavailable,
            "opening_cutover_date": min(item_open_dates) if item_open_dates else None,
            "direct_execution_node": direct_node_id,
            "direct_execution_node_path": direct_node_path,
            "direct_cum_accepted_measured_qty": float(direct_cum_dec),
            "direct_late_accepted_qty": float(direct_late_dec),
            "stage_breakdown": item_stage_rows,
        }
        if governed:
            item_payload["evidence_nodes"] = item_evidence_nodes
        result_items.append(item_payload)

    result_payload = {
        "boq_header": header.name,
        "project": header.project,
        "contract_mode": header.contract_mode,
        "period_cutoff_date": cutoff_date_str,
        "cutoff_end_timestamp": cutoff_end_str,
        "site_timezone": site_tz,
        "observed_at": observed_at_str,
        "is_complete_boq_handoff": True,
        "pre_opening_history_unavailable": any_pre_opening_unavailable,
        "opening_cutover_date": min(header_opening_dates) if header_opening_dates else None,
        "late_activity": late_activity,
        "items": result_items,
    }
    if governed:
        included_pm_ids = sorted({pid for ids in id_pm_ids.values() for pid in ids})
        included_line_ids = sorted({lid for ids in id_line_ids.values() for lid in ids if lid})
        included_stage_ids = sorted(
            {st.name for item in existent_items for st in stages_by_item.get(item.name, ())}
        )
        result_payload.update(
            {
                "location_governed": True,
                "included_pm_ids": included_pm_ids,
                "included_pm_line_ids": included_line_ids,
                "included_stage_ids": included_stage_ids,
            }
        )
    return result_payload


def get_accepted_progress_as_of_for_ipc(
    boq_header: str, period_cutoff_date: str, *, locking: bool = False
) -> dict:
    """Internal cutoff reader used by governed IPC dual-reader validation.

    Still enforces the current session, project/header permissions, Scope
    Context and full-header villa scope; the role set matches the authorized
    IPC handoff read roles (Finance/Commercial included) without widening the
    public progress query endpoint.
    """
    token = _IPC_READER_CONTEXT.set(True)
    try:
        return get_accepted_progress_as_of(boq_header, period_cutoff_date, locking=locking)
    finally:
        _IPC_READER_CONTEXT.reset(token)
