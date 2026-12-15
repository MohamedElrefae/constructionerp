import frappe

from construction.api.scope_context_api import get_allowed_scope_dimensions, get_user_scope_context

# Scope dimension columns recognized on documents.
_SCOPE_DIMENSION_FIELDS = ("company", "project", "cost_center", "department")

# A Timesheet carries its project on the parent under ``parent_project`` and on
# every child row of ``time_logs``. The wildcard validate hook only ever sees
# the parent document, so the generic ``doc.project`` rule never reached a
# Timesheet project reference. These aliases make the SAME active
# company/project boundary apply to a Timesheet, without changing any other
# doctype and without invoking any child document lifecycle.
_TIMESHEET_DOCTYPE = "Timesheet"
_TIMESHEET_HEADER_PROJECT_FIELD = "parent_project"
_TIMESHEET_ROWS_FIELD = "time_logs"
_TIMESHEET_ROW_PROJECT_FIELD = "project"

# Explicit service-only bypass token. Server code that MUST cross scope
# boundaries programmatically (e.g. system migrations driven outside
# install/patch flags) may set ``frappe.flags.construction_scope_bypass``.
# A plain ``doc.flags.ignore_permissions`` is NOT sufficient anymore.


_MANDATE_DOCTYPES = {"Correlated Mandate", "Mandate Audit Event", "Correlated Mandate Policy"}
_PILOT_SHARE_DOCTYPES = {
    "Progress Measurement",
    "BOQ Header",
    "BOQ Item",
    "BOQ Structure",
    "IPC Calculation",
    "IPC Contract Certificate",
    "IPC Adjustment",
    "Project",
    "File",
    "Journal Entry",
    "Sales Invoice",
    "Payment Entry",
    "Contract Held-Fund Pool",
    "Contract Held-Fund Release",
}

# WP05: restricted finance/journal source records are never delivered raw to
# the nine mandate users; the role-checked projection API is the only channel.
_WP05_PROJECTION_ONLY_NATIVE_DOCTYPES = {
    "Journal Entry",
    "Sales Invoice",
    "Payment Entry",
    "Contract Held-Fund Pool",
    "Contract Held-Fund Release",
}


_MANDATE_EVALUATOR_FALLBACK = {"loaded": False, "module": None}


def _mandate_evaluator():
    try:
        from construction.services import mandate_evaluator

        return mandate_evaluator
    except Exception:
        pass
    # Fallback by file path (e.g. stubbed-package test environments):
    # recovers the real evaluator when the file exists. When the file
    # itself is unavailable this still returns None (fail closed).
    if _MANDATE_EVALUATOR_FALLBACK["loaded"]:
        return _MANDATE_EVALUATOR_FALLBACK["module"]
    module = None
    try:
        import importlib.util
        from pathlib import Path

        _path = Path(__file__).resolve().parents[1] / "services" / "mandate_evaluator.py"
        _spec = importlib.util.spec_from_file_location("mandate_evaluator_fallback", _path)
        if _spec is not None and _spec.loader is not None:
            module = importlib.util.module_from_spec(_spec)
            _spec.loader.exec_module(module)
    except Exception:
        module = None
    _MANDATE_EVALUATOR_FALLBACK.update({"loaded": True, "module": module})
    return module


def _mandate_probe(user):
    """(evaluator, probe) where probe is True/False, or None if unavailable."""
    ev = _mandate_evaluator()
    if ev is None:
        return None, None
    try:
        return ev, ev.mandate_user_probe(user)
    except Exception:
        return ev, None


def _is_mandate_user(user) -> bool:
    _ev, probe = _mandate_probe(user)
    return probe is True


def _is_protected_doctype(doctype) -> bool:
    if not doctype or _is_scope_excluded_doctype(doctype):
        return False
    if doctype in _PILOT_SHARE_DOCTYPES:
        return True
    try:
        return any(
            _has_scope_column(doctype, field) for field in (*_SCOPE_DIMENSION_FIELDS, "boq_header", "package")
        )
    except Exception:
        return True


def _in_system_install() -> bool:
    return bool(
        getattr(frappe.flags, "in_migrate", False)
        or getattr(frappe.flags, "in_install", False)
        or getattr(frappe.flags, "in_patch", False)
    )


def _scope_enabled_or_fail_closed() -> bool:
    """Read the feature flag. Any failure to load configuration fails CLOSED."""
    try:
        return bool(frappe.db.get_single_value("Construction Settings", "enable_scope_context") or False)
    except Exception as e:
        frappe.logger("scope_enforcement").error(f"Failed to read scope context settings: {e}")
        frappe.throw(
            frappe._("Security Error: Scope enforcement configuration could not be loaded."),
            frappe.PermissionError,
        )


def _validate_own_scope_context_write(doc):
    """Narrow validation for writes to ``User Scope Context`` itself.

    This is the ONLY bootstrap path that bypasses the generic scoped-document
    requirement; without it a user could never create the first context
    (the wildcard hook demanded an active scope before allowing the very
    record that establishes it — a deadlock).

    Policy:
      - System Manager / Administrator may manage any context.
      - Everyone else may ONLY create/update the context whose ``user``
        matches ``frappe.session.user`` (no forging other users' contexts,
        including via REST/doc.save where DocType-level ``if_owner``
        would not help because ``owner`` != ``user``).
      - Every supplied dimension must lie within the caller's permitted
        hierarchy (User Permissions), same policy as the whitelisted API.
    """
    session_user = frappe.session.user
    privileged = session_user == "Administrator" or "System Manager" in frappe.get_roles()

    if not privileged:
        if doc.user != session_user:
            frappe.throw(
                frappe._("You may only manage your own User Scope Context."),
                frappe.PermissionError,
            )
        # Permission-correct allowlists (get_list + User Permissions).
        # An EMPTY allowed set means NOTHING is allowed — never "allow all".
        allowed = get_allowed_scope_dimensions(session_user)
        for field, allowed_set in allowed.items():
            value = getattr(doc, field, None)
            if value and value not in allowed_set:
                frappe.throw(
                    frappe._("Not authorized: {0} '{1}' is outside your permitted hierarchy.").format(
                        field.replace("_", " ").title(), value
                    ),
                    frappe.PermissionError,
                )

    # Keep the branch/company integrity rule for the context document too.
    if getattr(doc, "branch", None) and getattr(doc, "company", None):
        branch_company = frappe.db.get_value("Branch", doc.branch, "company")
        if branch_company and branch_company != doc.company:
            frappe.throw(
                frappe._("Branch '{0}' belongs to Company '{1}', not '{2}.'").format(
                    doc.branch, branch_company, doc.company
                )
            )


def _timesheet_project_references(doc):
    """Distinct project values a document references outside a ``project`` field.

    A Timesheet stores its project on the parent under ``parent_project`` and
    on every child row of ``time_logs``. Every other doctype returns an empty
    list, so the generic document rules stay untouched.
    """
    if getattr(doc, "doctype", None) != _TIMESHEET_DOCTYPE:
        return []

    references = []
    header_project = getattr(doc, _TIMESHEET_HEADER_PROJECT_FIELD, None)
    if header_project:
        references.append(header_project)

    for row in getattr(doc, _TIMESHEET_ROWS_FIELD, None) or []:
        if hasattr(row, "get"):
            row_project = row.get(_TIMESHEET_ROW_PROJECT_FIELD)
        else:
            row_project = getattr(row, _TIMESHEET_ROW_PROJECT_FIELD, None)
        if row_project and row_project not in references:
            references.append(row_project)
    return references


def _referenced_project_companies(referenced_projects):
    """Authoritative company of each referenced Project (server-side data)."""
    companies = {}
    for project in referenced_projects:
        if project not in companies:
            companies[project] = frappe.db.get_value("Project", project, "company")
    return companies


def _enforce_referenced_project_scope(scope, referenced_projects):
    """Apply the active company/project boundary to referenced projects.

    The boundary is the SAME one the generic document rules apply:

    * a project-scoped active scope compares the referenced project with the
      scope project;
    * a company-only active scope compares the referenced Project's OWN
      (authoritative) company with the scope company, so a blank document
      company can never carry a cross-company project reference.

    A reference whose company cannot be read fails closed.
    """
    if scope.project:
        for project in referenced_projects:
            if project != scope.project:
                frappe.throw(
                    frappe._(
                        "Scope boundary violation: Document project '{0}' does not match active user scope '{1}.'"
                    ).format(project, scope.project),
                    frappe.PermissionError,
                )
        return

    if not scope.company:
        return

    for project, project_company in _referenced_project_companies(referenced_projects).items():
        if not project_company:
            frappe.throw(
                frappe._(
                    "Scope boundary violation: Document project '{0}' does not match active user scope '{1}.'"
                ).format(project, scope.company),
                frappe.PermissionError,
            )
        if project_company != scope.company:
            frappe.throw(
                frappe._(
                    "Scope boundary violation: Document company '{0}' does not match active user scope '{1}.'"
                ).format(project_company, scope.company),
                frappe.PermissionError,
            )


def _field_value(doc, fieldname: str):
    if doc is None:
        return None
    if hasattr(doc, "get"):
        return doc.get(fieldname)
    return getattr(doc, fieldname, None)


def _has_scope_column(doctype: str, fieldname: str) -> bool:
    try:
        from construction.overrides.scope_query import _has_column

        return bool(_has_column(doctype, fieldname))
    except Exception:
        has_col = getattr(getattr(frappe, "db", None), "has_column", None)
        return bool(has_col(doctype, fieldname)) if callable(has_col) else False


def _is_scope_excluded_doctype(doctype: str | None) -> bool:
    if not doctype:
        return True
    try:
        from construction.overrides.scope_query import SKIP_DOCTYPES, _get_dynamic_exclusions

        return doctype in SKIP_DOCTYPES or doctype in _get_dynamic_exclusions()
    except Exception:
        return False


def _stored_scope_values(doc):
    doctype = getattr(doc, "doctype", None)
    docname = getattr(doc, "name", None)
    if not doctype or not docname:
        return None
    is_new = doc.is_new() if callable(getattr(doc, "is_new", None)) else False
    if is_new:
        return None
    fields = [
        f
        for f in (
            *_SCOPE_DIMENSION_FIELDS,
            _TIMESHEET_HEADER_PROJECT_FIELD,
            "boq_header",
            "package",
        )
        if _has_scope_column(doctype, f)
    ]
    if not fields:
        return None
    try:
        stored = frappe.db.get_value(doctype, docname, fields, as_dict=True)
    except Exception:
        return None
    if not isinstance(stored, dict) or not stored:
        return None
    return stored


def _timesheet_stored_row_projects(doc) -> list[str]:
    if getattr(doc, "doctype", None) != _TIMESHEET_DOCTYPE:
        return []
    docname = getattr(doc, "name", None)
    is_new = doc.is_new() if callable(getattr(doc, "is_new", None)) else False
    if not docname or is_new or not callable(getattr(frappe, "get_all", None)):
        return []
    try:
        rows = frappe.get_all(
            "Timesheet Detail",
            filters={"parent": docname, "parenttype": _TIMESHEET_DOCTYPE},
            pluck=_TIMESHEET_ROW_PROJECT_FIELD,
            ignore_permissions=True,
        )
    except Exception:
        return []
    return list(dict.fromkeys(p for p in (rows or ()) if p))


def _cost_center_matches(doc_cc_name: str, scope_cc_name: str) -> bool:
    scope_cc = frappe.db.get_value("Cost Center", scope_cc_name, ["lft", "rgt"], as_dict=True)
    doc_cc = frappe.db.get_value("Cost Center", doc_cc_name, ["lft", "rgt"], as_dict=True)
    if scope_cc and doc_cc:
        s_lft = scope_cc.get("lft") if hasattr(scope_cc, "get") else getattr(scope_cc, "lft", None)
        s_rgt = scope_cc.get("rgt") if hasattr(scope_cc, "get") else getattr(scope_cc, "rgt", None)
        d_lft = doc_cc.get("lft") if hasattr(doc_cc, "get") else getattr(doc_cc, "lft", None)
        d_rgt = doc_cc.get("rgt") if hasattr(doc_cc, "get") else getattr(doc_cc, "rgt", None)
        if None not in (s_lft, s_rgt, d_lft, d_rgt):
            return bool(d_lft >= s_lft and d_rgt <= s_rgt)
    return doc_cc_name == scope_cc_name


def _referenced_projects_match(scope, referenced_projects) -> bool:
    scope_proj = getattr(scope, "project", None)
    scope_comp = getattr(scope, "company", None)
    if scope_proj:
        return all(project == scope_proj for project in referenced_projects)
    if not scope_comp:
        return True
    for project_company in _referenced_project_companies(referenced_projects).values():
        if not project_company or project_company != scope_comp:
            return False
    return True


def _doc_scope_values_match(doc_like, scope, *, referenced_projects=()) -> bool:
    doc_company = _field_value(doc_like, "company")
    scope_company = getattr(scope, "company", None)
    if doc_company and scope_company and doc_company != scope_company:
        return False

    doc_project = _field_value(doc_like, "project")
    scope_project = getattr(scope, "project", None)
    if doc_project and scope_project and doc_project != scope_project:
        return False

    if referenced_projects and not _referenced_projects_match(scope, referenced_projects):
        return False

    doc_cc = _field_value(doc_like, "cost_center")
    scope_cc = getattr(scope, "cost_center", None)
    if doc_cc and scope_cc and not _cost_center_matches(doc_cc, scope_cc):
        return False

    doc_dept = _field_value(doc_like, "department")
    scope_dept = getattr(scope, "department", None)
    if doc_dept and scope_dept and doc_dept != scope_dept:
        return False

    return True


def has_scope_permission(doc, ptype="read", user=None, **kwargs) -> bool:
    """Enforce active Scope Context on direct read/write/delete/cancel for scoped DocTypes (SEC-04).

    Returning True lets Frappe's native role/User Permission checks proceed.
    Returning False fails closed cleanly on out-of-scope or tampered documents.
    """
    if doc is None or getattr(doc, "doctype", None) == "User Scope Context":
        return True
    is_new = doc.is_new() if callable(getattr(doc, "is_new", None)) else False
    if ptype == "create" and is_new:
        # New-document creation always runs scope_enforcement.validate() before db_insert(),
        # preserving descriptive localized PermissionError messages while keeping direct
        # read/write/delete/cancel/submit gates closed on persisted documents.
        return True
    if _in_system_install() or getattr(frappe.flags, "construction_scope_bypass", False):
        return True

    user = user or frappe.session.user
    if user == "Administrator":
        return True
    try:
        if "System Manager" in frappe.get_roles(user):
            return True
    except Exception:
        return False

    try:
        enabled = bool(frappe.db.get_single_value("Construction Settings", "enable_scope_context") or False)
    except Exception:
        return False
    # WP03 fail-closed probe: when the evaluator is unavailable, a
    # protected document is denied regardless of the UI flag (never
    # fall through to the flag-off allow below).
    ev, probe = _mandate_probe(user)
    if probe is None and _is_protected_doctype(getattr(doc, "doctype", None)):
        frappe.throw(
            frappe._("This record or action is unavailable."),
            frappe.PermissionError,
        )
    # WP03: a disabled UI scope flag never widens a mandate user. The flag
    # governs only users without correlated mandates.
    mandate_user = probe is True
    if not enabled and not mandate_user:
        return True

    if _is_scope_excluded_doctype(getattr(doc, "doctype", None)):
        return True

    if mandate_user:
        if ev is None:
            return False
        dims = ev.target_dims_from_values(doc, doctype=getattr(doc, "doctype", None))
        stored_dims = _stored_scope_values(doc)
        if stored_dims:
            # Trusted stored values win over in-memory (possibly
            # tampered) values; a document cannot be moved into an
            # allowed parent to pass this check.
            for key, value in stored_dims.items():
                if value not in (None, ""):
                    dims[key] = value
        if ptype in ("print", "export"):
            action = "print_document" if ptype == "print" else "export_data"
            decision = ev.evaluate(user, action, dims)
            if not decision["allowed"]:
                ev.record_event(
                    actor_user=user,
                    event_type="PrintAttempt" if ptype == "print" else "ExportAttempt",
                    result="Deny",
                    reason_code=decision["reason_code"],
                    action=action,
                    target_user=user,
                    target_doctype=getattr(doc, "doctype", None),
                    target_name=getattr(doc, "name", None),
                    commit=True,
                )
            return bool(decision["allowed"])
        if getattr(doc, "doctype", None) in _WP05_PROJECTION_ONLY_NATIVE_DOCTYPES and ptype in (
            "read",
            "select",
            "report",
            "print",
            "export",
        ):
            ev.record_event(
                actor_user=user,
                event_type="Authorization",
                result="Deny",
                reason_code="restricted_projection_route_required",
                action="view_operational_detail",
                target_user=user,
                target_doctype=getattr(doc, "doctype", None),
                target_name=getattr(doc, "name", None),
                commit=True,
            )
            return False
        if not dims and _is_protected_doctype(getattr(doc, "doctype", None)):
            # Strict BD-15: a mandate user on a protected record with no
            # resolvable trusted dimensions is missing required
            # dimensions — deny instead of falling through to legacy.
            return False
        if dims:
            if ptype in ("read", "select", "report"):
                action = "view_operational_detail"
            elif ptype in ("write", "create", "submit", "cancel", "amend", "delete"):
                # Progress Measurement review transitions run inside the PM
                # transition guard and are gated as review_measurement in
                # boq_permissions; a generic save is a field-record write.
                action = "create_or_edit_field_record"
            else:
                action = ptype
            decision = ev.evaluate(user, action, dims)
            if not decision["allowed"]:
                return False
            # Restricted server projections are the delivery channel for
            # projection-only templates; native source read/write is denied.
            if decision["delivery"] != "allow":
                return False

    stored = _stored_scope_values(doc)
    referenced_projects = list(_timesheet_project_references(doc))
    stored_row_projects = _timesheet_stored_row_projects(doc)
    for proj in stored_row_projects:
        if proj and proj not in referenced_projects:
            referenced_projects.append(proj)
    stored_header_project = _field_value(stored, _TIMESHEET_HEADER_PROJECT_FIELD)
    stored_ref_projects = list(stored_row_projects)
    if stored_header_project and stored_header_project not in stored_ref_projects:
        stored_ref_projects.append(stored_header_project)

    has_in_memory_scope = any(_field_value(doc, f) for f in _SCOPE_DIMENSION_FIELDS) or bool(
        referenced_projects
    )
    has_stored_scope = bool(
        stored
        and (any(_field_value(stored, f) for f in _SCOPE_DIMENSION_FIELDS) or bool(stored_ref_projects))
    )
    if not (has_in_memory_scope or has_stored_scope):
        return True

    if user == "Guest":
        return False

    try:
        scope = get_user_scope_context(user)
    except Exception:
        return False
    if not scope or not getattr(scope, "company", None):
        return False

    if not _doc_scope_values_match(doc, scope, referenced_projects=referenced_projects):
        return False
    if stored and not _doc_scope_values_match(stored, scope, referenced_projects=stored_ref_projects):
        return False
    return True


def validate(doc, method):
    # ─────────────────────────────────────────────────────────
    # ALWAYS: Branch-Company integrity (regardless of scope context)
    # A document must never have a branch from a different company.
    # This runs on both INSERT and UPDATE.
    # ─────────────────────────────────────────────────────────
    if hasattr(doc, "branch") and doc.branch and hasattr(doc, "company") and doc.company:
        branch_company = frappe.db.get_value("Branch", doc.branch, "company")
        if branch_company and branch_company != doc.company:
            frappe.throw(
                frappe._("Branch '{0}' belongs to Company '{1}', not '{2}.'").format(
                    doc.branch, branch_company, doc.company
                )
            )

    # ─────────────────────────────────────────────────────────
    # SCOPE BOOTSTRAP: narrowly exempt writes to User Scope Context.
    # Must run BEFORE the generic active-scope requirement below,
    # otherwise the first scope can never be established.
    # ─────────────────────────────────────────────────────────
    if doc.doctype == "User Scope Context":
        _validate_own_scope_context_write(doc)
        return

    # WP03 mandate store/history/policy are System Manager governed records;
    # the evaluator reads them with ignore_permissions and must never recurse.
    if doc.doctype in _MANDATE_DOCTYPES:
        return

    # Framework authentication-failure logging inserts an Activity Log as
    # Guest; rejecting it here would turn a normal disabled-login
    # rejection into an HTTP 500. Activity Log carries no scope fields
    # and is already scope-query skipped — never a business record.
    if doc.doctype == "Activity Log":
        return

    # In migration / setup / install, skip scope enforcement
    if _in_system_install():
        return

    # Explicit service-only bypass token (server-controlled flag).
    if getattr(frappe.flags, "construction_scope_bypass", False):
        return

    # ─────────────────────────────────────────────────────────
    # WP03: business DocShares on pilot records are forbidden for every
    # non-privileged actor, for mandate users on any business doctype.
    # Frappe's automatic User self-shares (share_doctype == "User") are the
    # only permitted shares; execution-tree protected shares remain blocked
    # by execution_tree_access.reject_protected_share for everyone.
    # ─────────────────────────────────────────────────────────
    if doc.doctype == "DocShare":
        share_doctype = doc.get("share_doctype")
        if share_doctype == "User":
            return
        actor = frappe.session.user
        privileged_actor = actor == "Administrator" or "System Manager" in frappe.get_roles()
        _ev_docshare, _probe_docshare = _mandate_probe(actor)
        if not privileged_actor and (
            share_doctype in _PILOT_SHARE_DOCTYPES or _probe_docshare is True or _probe_docshare is None
        ):
            ev = _mandate_evaluator()
            if ev is not None:
                ev.record_event(
                    actor_user=actor,
                    event_type="DocShareAttempt",
                    result="Deny",
                    reason_code="business_docshare_forbidden",
                    action="share_record_via_docshare",
                    target_user=actor,
                    target_doctype=share_doctype,
                    target_name=doc.get("share_name"),
                    commit=True,
                )
            frappe.throw(
                frappe._("This record or action is unavailable."),
                frappe.PermissionError,
            )
        return

    # ─────────────────────────────────────────────────────────
    # OPTIONAL: Scope context checks (only when feature is enabled).
    # Configuration-read failures fail CLOSED (see helper).
    # ─────────────────────────────────────────────────────────
    enabled = _scope_enabled_or_fail_closed()

    # WP03 fail-closed probe: when the evaluator is unavailable, writes
    # to protected records deny regardless of the UI flag.
    _ev_validate, _probe_validate = _mandate_probe(frappe.session.user)
    if _probe_validate is None and _is_protected_doctype(doc.doctype):
        frappe.throw(
            frappe._("This record or action is unavailable."),
            frappe.PermissionError,
        )

    # WP03: mandate users stay enforced even when the UI scope flag is off.
    if not enabled and not _is_mandate_user(frappe.session.user):
        return

    user = frappe.session.user
    if user == "Administrator":
        return

    # Guests can never create or modify scoped business documents.
    if user == "Guest":
        frappe.throw(
            frappe._("Scope enforcement is active: Guest sessions cannot modify scoped documents."),
            frappe.PermissionError,
        )

    # Check if user has System Manager (document-write exemption).
    # NOTE: finance/report role exemptions apply to REPORTS only
    # (see overrides/scope_report.py) and deliberately do NOT bypass
    # document scope enforcement here.
    if "System Manager" in frappe.get_roles():
        return

    scope = get_user_scope_context(user)
    # A Timesheet project reference (the ``parent_project`` alias or a
    # ``time_logs`` row project) makes the document a scoped document, so it
    # can no longer evade the active-context requirement below.
    referenced_projects = _timesheet_project_references(doc)
    has_scope_fields = any(
        hasattr(doc, f) and getattr(doc, f, None) for f in _SCOPE_DIMENSION_FIELDS
    ) or bool(referenced_projects)
    if has_scope_fields and (not scope or not scope.company):
        frappe.throw(
            frappe._(
                "Scope enforcement is active: An active User Scope Context is required to create or modify scoped documents."
            ),
            frappe.PermissionError,
        )

    if not scope:
        return

    # Enforce company boundary for scoped non-admin users
    if hasattr(doc, "company") and doc.company and scope.company and doc.company != scope.company:
        frappe.throw(
            frappe._(
                "Scope boundary violation: Document company '{0}' does not match active user scope '{1}.'"
            ).format(doc.company, scope.company),
            frappe.PermissionError,
        )

    # Enforce project boundary for scoped non-admin users
    if hasattr(doc, "project") and doc.project and scope.project and doc.project != scope.project:
        frappe.throw(
            frappe._(
                "Scope boundary violation: Document project '{0}' does not match active user scope '{1}.'"
            ).format(doc.project, scope.project),
            frappe.PermissionError,
        )

    # A Timesheet project reference carries the SAME boundary as a document
    # ``project`` field: the wildcard hook never sees the child rows.
    if referenced_projects:
        _enforce_referenced_project_scope(scope, referenced_projects)

    # Enforce cost center boundary for scoped non-admin users
    if hasattr(doc, "cost_center") and doc.cost_center and scope.cost_center:
        if not _cost_center_matches(doc.cost_center, scope.cost_center):
            frappe.throw(
                frappe._(
                    "Scope boundary violation: Document cost center '{0}' is outside active user scope '{1}.'"
                ).format(doc.cost_center, scope.cost_center),
                frappe.PermissionError,
            )

    # Enforce department boundary for scoped non-admin users (SEC-10)
    if (
        hasattr(doc, "department")
        and doc.department
        and getattr(scope, "department", None)
        and doc.department != scope.department
    ):
        frappe.throw(
            frappe._("Not authorized: Department '{0}'").format(doc.department),
            frappe.PermissionError,
        )

    # WP03 correlated-mandate boundary (applies even with the UI scope flag
    # off, and independently of the chosen scope context): one active
    # mandate must grant a field-record write covering this document.
    # Progress Measurement saves inside the PM transition guard are the
    # existing QS accept/reject service path and are gated there and in
    # boq_permissions as review_measurement, not as generic writes.
    if _is_mandate_user(user):
        ev = _mandate_evaluator()
        if ev is None:
            frappe.throw(
                frappe._("This record or action is unavailable."),
                frappe.PermissionError,
            )
        in_pm_transition = False
        if doc.doctype == "Progress Measurement":
            try:
                from construction.services.progress_measurement import is_pm_transition_guard

                in_pm_transition = bool(is_pm_transition_guard(getattr(doc, "name", None)))
            except Exception:
                in_pm_transition = False
        if not in_pm_transition:
            dims = ev.target_dims_from_values(doc, doctype=doc.doctype)
            if dims.get("project") or dims.get("company") or dims.get("boq_header"):
                decision = ev.evaluate(user, "create_or_edit_field_record", dims)
                if not decision["allowed"]:
                    frappe.throw(
                        frappe._("This record or action is unavailable."),
                        frappe.PermissionError,
                    )
