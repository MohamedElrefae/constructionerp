"""Dated Field Work Progress Ledger service (Phase 1B / Slice 1B-1).

Provides server-controlled Progress Measurement transitions, P1-Q1 project-
authorized QS review & Segregation of Duties, stale-basis detection under lock,
linked dated adjustment reversals, accepted-only rollups to BOQ Item Stage and
BOQ Item, scalar-write lockout, and repeat-safe cutover/opening reconciliation.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

import frappe
from frappe import _
from frappe.utils import flt, getdate, now, nowdate

from construction.api.scope_context_api import get_user_scope_context
from construction.services.boq_operational import (
    TOLERANCE,
    get_effective_planning_qty,
    get_latest_effective_scope_revision,
)
from construction.services.boq_transactions import current_boq_sql
from construction.services.feature_flags import is_enabled

VALID_MEASUREMENT_TYPES = frozenset(
    {"Opening Measurement", "Regular Period", "Dated Adjustment / Correction"}
)
VALID_ENTRY_MODES = frozenset({"Incremental", "Cumulative", "Percent of Stage Planned"})
VALID_STATUSES = frozenset({"Draft", "Submitted", "Accepted", "Rejected"})
SITE_SUBMITTER_ROLES = frozenset(
    {"Site Engineer", "Project Manager", "Construction Owner", "QS Engineer", "System Manager"}
)

_PM_TRANSITION_GUARD: ContextVar[str | None] = ContextVar("pm_transition_guard", default=None)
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

    header = frappe.db.get_value(
        "BOQ Header", boq_header, ["name", "project", "status"], as_dict=True
    )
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
            _("Project '{0}' is outside your active Scope Context '{1}'.").format(
                project, scope.project
            ),
            frappe.PermissionError,
        )
    if scope.company:
        project_company = frappe.db.get_value("Project", project, "company")
        if project_company and project_company != scope.company:
            frappe.throw(
                _("Project '{0}' belongs to a company outside your active Scope Context.").format(
                    project
                ),
                frappe.PermissionError,
            )


def _has_explicit_qs_role(user: str) -> bool:
    """Check explicit ``Has Role`` assignment for ``QS Engineer``.

    Deliberately queries ``tabHas Role`` directly instead of ``frappe.get_roles()``
    so ``Administrator`` (whose ``get_roles()`` returns every role) and privileged
    accounts without an explicit QS assignment are never implicitly admitted (P1-Q1).
    """
    return bool(
        frappe.db.exists("Has Role", {"parent": user, "parenttype": "User", "role": "QS Engineer"})
    )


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

    header = frappe.db.get_value(
        "BOQ Header", doc.boq_header, ["name", "project", "status"], as_dict=True
    )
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
            _(
                "Segregation of Duties: the submitter ({0}) cannot {1} their own Progress Measurement."
            ).format(user, action_label),
            frappe.PermissionError,
        )

    if user != "Administrator" and not frappe.db.get_value("User", user, "enabled"):
        frappe.throw(_("User account is disabled."), frappe.PermissionError)

    # P1-Q1: Explicit QS Engineer role assignment (no PM / Owner / System Manager / Administrator bypass)
    if not _has_explicit_qs_role(user):
        frappe.throw(
            _(
                "Only a project-authorized QS Engineer may accept or reject Progress Measurements."
            ),
            frappe.PermissionError,
        )

    # P1-Q1: Explicit project-level assignment for this specific project
    if not _has_explicit_project_qs_assignment(user, header.project):
        frappe.throw(
            _(
                "User '{0}' is not assigned QS review authority for Project '{1}'."
            ).format(user, header.project),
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


def get_accepted_target_qty(
    boq_item: str, boq_item_stage: str | None = None, *, for_update: bool = False
) -> float:
    """Return authoritative accepted cumulative quantity for ``(boq_item, boq_item_stage)``.

    Pass ``for_update=True`` inside locking transactions so InnoDB ``REPEATABLE READ``
    performs a current read that includes freshly committed sheets from other sessions.
    """
    stage_val = (boq_item_stage or "").strip() or None
    lock_clause = " FOR UPDATE" if for_update else ""
    if stage_val:
        rows = current_boq_sql(
            f"""
            SELECT line.period_qty_delta
            FROM `tabProgress Measurement Line` line
            INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
            WHERE pm.status = 'Accepted'
              AND line.boq_item = %s
              AND line.boq_item_stage = %s
            {lock_clause}
            """,
            (boq_item, stage_val),
            as_dict=True,
        )
    else:
        rows = current_boq_sql(
            f"""
            SELECT line.period_qty_delta
            FROM `tabProgress Measurement Line` line
            INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
            WHERE pm.status = 'Accepted'
              AND line.boq_item = %s
              AND (line.boq_item_stage IS NULL OR line.boq_item_stage = '')
            {lock_clause}
            """,
            (boq_item,),
            as_dict=True,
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


def item_has_active_stages(boq_item: str) -> bool:
    has_plan_status = frappe.db.has_column("BOQ Item Stage", "stage_plan_status")
    if has_plan_status:
        rows = frappe.db.sql(
            """
            SELECT name FROM `tabBOQ Item Stage`
            WHERE boq_item = %s
              AND COALESCE(stage_plan_status, 'Active') != 'Omitted / Closed'
            LIMIT 1
            """,
            (boq_item,),
        )
        return bool(rows)
    return bool(frappe.db.exists("BOQ Item Stage", {"boq_item": boq_item}))


def resolve_reference_line(doc, line, idx: int):
    """Resolve and validate the exact original Accepted Progress Measurement Line for a correction."""
    ref_pm_name = (line.reference_measurement or "").strip()
    if not ref_pm_name:
        frappe.throw(
            _("Row {0}: Reference Measurement is required for Dated Adjustment / Correction.").format(idx),
            frappe.ValidationError,
        )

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

    ref_line_name = (line.reference_measurement_line or "").strip()
    if ref_line_name:
        ref_line = frappe.db.get_value(
            "Progress Measurement Line",
            ref_line_name,
            ["name", "parent", "boq_item", "boq_item_stage", "period_qty_delta", "execution_node"],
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
        candidates = frappe.get_all(
            "Progress Measurement Line",
            filters=filters,
            fields=["name", "parent", "boq_item", "boq_item_stage", "period_qty_delta", "execution_node"],
        )
        if not candidates and (line.boq_item or "").strip() and not (line.boq_item_stage or "").strip():
            # Fallback to direct-item line only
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
    return ref_line


def compute_line_delta(entry_mode: str, entered_value: float, previous_accepted_qty: float, stage_planned_qty: float, has_stage: bool, idx: int) -> float:
    if entry_mode not in VALID_ENTRY_MODES:
        frappe.throw(_("Row {0}: Invalid Entry Mode '{1}'.").format(idx, entry_mode), frappe.ValidationError)

    val = flt(entered_value)
    prev = flt(previous_accepted_qty)
    if entry_mode == "Incremental":
        return val
    if entry_mode == "Cumulative":
        if val < -TOLERANCE:
            frappe.throw(
                _("Row {0}: Cumulative entered value cannot be negative.").format(idx),
                frappe.ValidationError,
            )
        return val - prev
    # Percent of Stage Planned: cumulative target against snapshotted stage plan
    if not has_stage:
        frappe.throw(
            _("Row {0}: 'Percent of Stage Planned' is only allowed when a BOQ Item Stage is selected.").format(
                idx
            ),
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
    return target_cum - prev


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
    accepted_by_stage: dict[str, float] = {}
    accepted_by_item: dict[str, float] = {}
    for r in accepted_line_rows:
        delta = flt(r.period_qty_delta)
        accepted_by_item[r.boq_item] = flt(accepted_by_item.get(r.boq_item, 0.0)) + delta
        if r.boq_item_stage:
            accepted_by_stage[r.boq_item_stage] = flt(accepted_by_stage.get(r.boq_item_stage, 0.0)) + delta
    accepted_by_stage = {k: max(0.0, flt(v)) for k, v in accepted_by_stage.items()}
    accepted_by_item = {k: max(0.0, flt(v)) for k, v in accepted_by_item.items()}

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
            _("Only a Draft Progress Measurement can be submitted (current status: {0}).").format(
                doc.status
            ),
            frappe.ValidationError,
        )

    validate_supporting_evidence(doc)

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


def accept_progress_measurement(name: str) -> dict:
    """Lock targets, enforce P1-Q1 + SoD, detect stale Cumulative/Percentage basis,
    enforce reversal caps, accept atomically, and update Stage/Item rollups."""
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

    line_targets = frappe.get_all(
        "Progress Measurement Line",
        filters={"parent": name},
        fields=["boq_item", "boq_item_stage", "reference_measurement"],
    )
    item_ids = sorted({r.boq_item for r in line_targets if r.boq_item})
    stage_ids = sorted({r.boq_item_stage for r in line_targets if r.boq_item_stage})
    ref_pm_ids = sorted({r.reference_measurement for r in line_targets if r.reference_measurement})

    # Canonical lock order aligned with stage_plan_revisions.py & boq_transactions.py:
    # 1. Project -> 2. BOQ Items (sorted) -> 3. BOQ Header -> 4. BOQ Item Stages (sorted)
    # -> 5. Referenced Progress Measurements (sorted) -> 6. Current Progress Measurement
    current_boq_sql(
        "SELECT name FROM `tabProject` WHERE name = %s FOR UPDATE",
        (initial.project,),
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
    all_pm_to_lock = sorted(set(ref_pm_ids) | {name})
    current_boq_sql(
        "SELECT name, status FROM `tabProgress Measurement` WHERE name IN %s ORDER BY name ASC FOR UPDATE",
        (tuple(all_pm_to_lock),),
    )

    doc = frappe.get_doc("Progress Measurement", name, for_update=True)
    # Re-verify P1-Q1 + SoD under lock
    enforce_qs_review_authority(doc, action_label="accept")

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

    # Under lock, recompute every line's basis, detect stale Cumulative/Percent basis,
    # enforce reversal caps, and compute whole-item exposure across all stages + direct lines.
    seen_targets = set()
    delta_by_item: dict[str, float] = {}
    reversal_by_ref_line: dict[str, float] = {}

    for idx, line in enumerate(doc.lines, start=1):
        stage_id = (line.boq_item_stage or "").strip() or None
        target_key = (line.boq_item, stage_id or "")
        if target_key in seen_targets:
            frappe.throw(
                _("Duplicate target ({0}, {1}) in Progress Measurement.").format(
                    line.boq_item, stage_id or _("Direct Item")
                ),
                frappe.ValidationError,
            )
        seen_targets.add(target_key)

        live_prev = get_accepted_target_qty(line.boq_item, stage_id, for_update=True)
        live_planned = 0.0
        if stage_id:
            st_rows = current_boq_sql(
                """
                SELECT boq_item, planned_qty, COALESCE(stage_plan_status, 'Active') AS stage_plan_status
                FROM `tabBOQ Item Stage`
                WHERE name = %s
                FOR UPDATE
                """,
                (stage_id,),
                as_dict=True,
            )
            st_row = st_rows[0] if st_rows else None
            if not st_row or st_row.boq_item != line.boq_item:
                frappe.throw(
                    _("Row {0}: BOQ Item Stage '{1}' does not belong to BOQ Item '{2}'.").format(
                        idx, stage_id, line.boq_item
                    ),
                    frappe.ValidationError,
                )
            if (
                doc.measurement_type != "Dated Adjustment / Correction"
                and (st_row.stage_plan_status or "Active") == "Omitted / Closed"
            ):
                frappe.throw(
                    _("Row {0}: Stage '{1}' is Omitted / Closed and cannot accept new regular measurements.").format(
                        idx, stage_id
                    ),
                    frappe.ValidationError,
                )
            live_planned = flt(st_row.planned_qty)

        # Stale-basis rejection for Cumulative and Percent of Stage Planned entries
        if line.entry_mode in ("Cumulative", "Percent of Stage Planned"):
            if abs(live_prev - flt(line.previous_accepted_qty)) > TOLERANCE:
                frappe.throw(
                    _(
                        "Row {0}: Stale {1} measurement basis — accepted balance changed from {2} to {3}. Reject and re-submit for fresh review."
                    ).format(idx, line.entry_mode, flt(line.previous_accepted_qty), live_prev),
                    frappe.ValidationError,
                )
            if (
                line.entry_mode == "Percent of Stage Planned"
                and abs(live_planned - flt(line.stage_planned_qty_snapshot)) > TOLERANCE
            ):
                frappe.throw(
                    _(
                        "Row {0}: Stale percentage measurement basis — stage planned quantity changed from {1} to {2}. Reject and re-submit for fresh review."
                    ).format(idx, flt(line.stage_planned_qty_snapshot), live_planned),
                    frappe.ValidationError,
                )

        delta = compute_line_delta(
            line.entry_mode,
            line.entered_value,
            live_prev,
            flt(line.stage_planned_qty_snapshot) if stage_id else 0.0,
            bool(stage_id),
            idx,
        )

        if doc.measurement_type == "Dated Adjustment / Correction":
            ref_line = resolve_reference_line(doc, line, idx)
            line.reference_measurement_line = ref_line.name
            if not (line.adjustment_reason or "").strip():
                frappe.throw(
                    _("Row {0}: Adjustment Reason is required for Dated Adjustment / Correction.").format(
                        idx
                    ),
                    frappe.ValidationError,
                )
            if delta >= -TOLERANCE:
                frappe.throw(
                    _("Row {0}: Dated Adjustment / Correction must have a negative quantity delta.").format(
                        idx
                    ),
                    frappe.ValidationError,
                )
            already_reversed = get_accepted_reversals_for_line(ref_line.name, for_update=True)
            pending_here = reversal_by_ref_line.get(ref_line.name, 0.0)
            total_reversed = already_reversed + pending_here + abs(delta)
            if total_reversed > flt(ref_line.period_qty_delta) + TOLERANCE:
                remaining = max(0.0, flt(ref_line.period_qty_delta) - already_reversed - pending_here)
                frappe.throw(
                    _(
                        "Row {0}: Cumulative reversals ({1}) exceed the remaining quantity ({2}) of referenced line '{3}'."
                    ).format(idx, total_reversed, remaining, ref_line.name),
                    frappe.ValidationError,
                )
            reversal_by_ref_line[ref_line.name] = pending_here + abs(delta)
        else:
            if delta <= TOLERANCE:
                frappe.throw(
                    _("Row {0}: Period quantity delta must be positive for '{1}'.").format(
                        idx, doc.measurement_type
                    ),
                    frappe.ValidationError,
                )

        resulting = live_prev + delta
        if resulting < -TOLERANCE:
            frappe.throw(
                _("Row {0}: Resulting cumulative quantity ({1}) cannot be negative.").format(
                    idx, resulting
                ),
                frappe.ValidationError,
            )
        if abs(resulting) <= TOLERANCE:
            resulting = 0.0

        line.previous_accepted_qty = live_prev
        line.period_qty_delta = delta
        line.resulting_cumulative_qty = resulting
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
            _("Accepted Progress Measurement {0} cannot be rejected. Create a Dated Adjustment / Correction instead.").format(
                doc.name
            ),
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


def _opening_target_key(boq_header: str, boq_item: str, boq_item_stage: str | None) -> str:
    return f"{boq_header}::{boq_item}::{boq_item_stage or 'DIRECT'}"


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
                    if row.opening_target_key:
                        existing_keys.add(row.opening_target_key)
                    existing_keys.add(_opening_target_key(hdr.name, row.boq_item, row.boq_item_stage or None))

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
                        t["boq_item_stage"]: t["qty"]
                        for t in targets_to_open
                        if t.get("boq_item_stage")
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
