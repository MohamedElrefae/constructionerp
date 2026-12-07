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
        for f in (*_SCOPE_DIMENSION_FIELDS, _TIMESHEET_HEADER_PROJECT_FIELD)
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
    if not enabled:
        return True

    if _is_scope_excluded_doctype(getattr(doc, "doctype", None)):
        return True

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

    # In migration / setup / install, skip scope enforcement
    if _in_system_install():
        return

    # Explicit service-only bypass token (server-controlled flag).
    if getattr(frappe.flags, "construction_scope_bypass", False):
        return

    # ─────────────────────────────────────────────────────────
    # OPTIONAL: Scope context checks (only when feature is enabled).
    # Configuration-read failures fail CLOSED (see helper).
    # ─────────────────────────────────────────────────────────
    enabled = _scope_enabled_or_fail_closed()

    if not enabled:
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
