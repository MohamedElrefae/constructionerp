"""FD-21 Project Location access resolver.

Intersects four independent boundaries and is shared by the document
permission hooks, Desk list/query conditions, Link search, direct API access,
preview redaction, counts and exports:

1. the FD-21 role matrix;
2. the parent ``BOQ Header`` permission and selected Scope Context;
3. ``User Permission`` rows for ``Project Location`` (villa-level restriction);
4. the stored/requested project + header identity of the document.

Hidden villas never leak identifiers, counts or totals. Restricted users get a
generic refusal, and every resolver result is computed server-side.

System Manager is intentionally **not** treated as an administrator here. The
framework bypasses every permission only for ``Administrator``; treating a role
as a bypass would expose villas that native User Permissions hide. A whole
header role (including System Manager) assigned only part of a header is
denied rather than shown an incomplete header. A Site Engineer has no implicit
full-header grant: zero assignments fail closed, including after the last
assignment was removed.
"""

from __future__ import annotations

import frappe
from frappe import _

from construction.overrides.boq_permissions import (
    boq_parent_query_conditions,
    has_boq_parent_permission,
)
from construction.services.boq_transactions import current_boq_sql
from construction.services.project_location_rules import (
    FULL_HEADER_ROLES,
    READ_ROLES,
    SITE_SCOPED_ROLES,
    resolve_access_decision,
)

LOCATION_DOCTYPE = "Project Location"
AUDIT_DOCTYPE = "Project Location Audit"
POLICY_DOCTYPE = "Location Measurement Policy"


class _ParentProbe:
    """Minimal document surface for the shared BOQ parent permission gate."""

    doctype = LOCATION_DOCTYPE

    def __init__(self, project: str, boq_header: str):
        self._data = {"project": project, "boq_header": boq_header}

    def get(self, key, default=None):
        return self._data.get(key, default)

    def is_new(self):
        return True


def _is_admin(user: str) -> bool:
    """Only Frappe's system administrator bypasses native permissions."""
    return user == "Administrator"


def _permission_cache():
    cache = getattr(frappe.local, "_fd21_location_access_cache", None)
    if cache is None:
        cache = frappe.local._fd21_location_access_cache = {}
    return cache


def header_belongs_to_project(project: str, boq_header: str, *, locking: bool = False) -> bool:
    """Return True only when the header is owned by the project.

    Every resolver entry point (including custom whitelisted APIs) checks this,
    so a caller-supplied project/header pair cannot be mixed to borrow another
    project's authority.
    """
    if not project or not boq_header:
        return False
    if locking:
        rows = current_boq_sql(
            "SELECT `project` FROM `tabBOQ Header` WHERE `name` = %s FOR UPDATE WAIT 5",
            (boq_header,),
            as_dict=True,
        )
        stored = rows[0].get("project") if rows else None
    else:
        stored = frappe.db.get_value("BOQ Header", boq_header, "project")
    return bool(stored) and stored == project


def location_permission_scope(user: str, *, locking: bool = False) -> tuple[bool, tuple[str, ...]]:
    """Return ``(has_rows, for_values)`` for Project Location User Permissions.

    ``has_rows`` means the user is villa-restricted in principle; an empty
    assignment for a project must deny rather than widen access.

    ``locking=True`` is used by the roster confirmation recheck: a plain read
    after the canonical locks would still return the older REPEATABLE READ
    snapshot and could miss a permission added while waiting.
    """
    cache = _permission_cache()
    key = ("user_permissions", user, locking)
    if key in cache:
        return cache[key]
    if locking:
        rows = current_boq_sql(
            "SELECT `for_value`, `applicable_for` FROM `tabUser Permission` "
            "WHERE `user` = %s AND `allow` = %s FOR UPDATE",
            (user, LOCATION_DOCTYPE),
            as_dict=True,
        )
    else:
        rows = frappe.get_all(
            "User Permission",
            filters={"user": user, "allow": LOCATION_DOCTYPE},
            fields=["for_value", "applicable_for"],
            limit_page_length=0,
        )
    names = tuple(
        sorted(
            {
                row.get("for_value")
                for row in rows
                if row.get("for_value") and row.get("applicable_for") in (None, "", LOCATION_DOCTYPE)
            }
        )
    )
    present = any(row.get("applicable_for") in (None, "", LOCATION_DOCTYPE) for row in rows)
    cache[key] = (present, names)
    return cache[key]


def _header_unit_count(project: str, boq_header: str, *, locking: bool = False) -> int:
    cache = _permission_cache()
    key = ("unit_count", project, boq_header, locking)
    if key not in cache:
        if locking:
            rows = current_boq_sql(
                "SELECT COUNT(*) AS total FROM `tabProject Location` "
                "WHERE `project` = %s AND `boq_header` = %s FOR UPDATE",
                (project, boq_header),
                as_dict=True,
            )
            cache[key] = int((rows[0].get("total") if rows else 0) or 0)
        else:
            cache[key] = int(
                frappe.db.count(LOCATION_DOCTYPE, filters={"project": project, "boq_header": boq_header}) or 0
            )
    return cache[key]


def _visible_names(user: str, project: str, boq_header: str, *, locking: bool = False) -> set[str] | None:
    """Visible location names, or ``None`` when the user has full header scope."""
    if _is_admin(user):
        return None
    cache = _permission_cache()
    key = ("visible", user, project, boq_header, locking)
    if key in cache:
        return cache[key]
    present, names = location_permission_scope(user, locking=locking)
    if not present or not names:
        cache[key] = set()
        return set()
    if locking:
        rows = current_boq_sql(
            "SELECT `name` FROM `tabProject Location` WHERE `project` = %s "
            "AND `boq_header` = %s AND `name` IN (" + ", ".join(["%s"] * len(names)) + ") FOR UPDATE",
            (project, boq_header, *names),
            as_dict=True,
        )
        visible = {row.get("name") for row in rows}
    else:
        visible = set(
            frappe.get_all(
                LOCATION_DOCTYPE,
                filters={"project": project, "boq_header": boq_header, "name": ["in", list(names)]},
                pluck="name",
                limit_page_length=0,
            )
        )
    cache[key] = visible
    return visible


def visible_location_names(user: str, project: str, boq_header: str) -> set[str] | None:
    """Redaction view: ``None`` only for an unrestricted (full-header) caller."""
    if _is_admin(user):
        return None
    decision = resolve_location_access(project, boq_header, "read", user)
    if decision["allowed"] and decision["full_header"]:
        return None
    return decision["visible_names"] or set()


def _denied(reason: str, roles=frozenset()) -> dict:
    return {
        "allowed": False,
        "full_header": False,
        "reason": reason,
        "visible_names": set(),
        "roles": roles,
    }


def resolve_location_access(
    project: str,
    boq_header: str,
    ptype: str,
    user: str | None = None,
    *,
    locking: bool = False,
) -> dict:
    """Resolve one project/header access decision for a caller.

    ``locking=True`` re-reads the villa boundary and header unit counts through
    locking reads; use it after the canonical locks are held.
    """
    user = user or frappe.session.user
    if not project or not boq_header:
        return _denied("unresolved_scope")
    roles = frozenset(frappe.get_roles(user))
    cache = _permission_cache()
    key = ("access", user, project, boq_header, ptype, locking)
    if key in cache:
        return cache[key]
    if _is_admin(user):
        result = {
            "allowed": True,
            "full_header": True,
            "reason": "admin",
            "visible_names": None,
            "roles": roles,
        }
        cache[key] = result
        return result
    if not header_belongs_to_project(project, boq_header, locking=locking):
        # An unresolved/mixed pair is never a permission scope.
        result = _denied("scope_mismatch", roles)
        cache[key] = result
        return result

    parent_allowed = bool(has_boq_parent_permission(_ParentProbe(project, boq_header), ptype, user))
    present, _names = location_permission_scope(user, locking=locking)
    visible_names = _visible_names(user, project, boq_header, locking=locking) if present else set()
    visible_count = len(visible_names or ())
    allowed, full_header, reason = resolve_access_decision(
        roles=roles,
        ptype=ptype,
        parent_allowed=parent_allowed,
        location_permission_present=present,
        visible_count=visible_count,
        header_unit_count=_header_unit_count(project, boq_header, locking=locking),
        is_admin=False,
    )
    result = {
        "allowed": allowed,
        "full_header": full_header,
        "reason": reason,
        "visible_names": None if full_header else (visible_names or set()),
        "roles": roles,
    }
    cache[key] = result
    return result


def has_permission(doc=None, ptype="read", user=None, **kwargs):
    """``has_permission`` hook for Project Location and its audit history.

    Returning True only lets Frappe's native role/User Permission checks
    continue; it never grants a permission the DocPerm matrix does not.
    """
    user = user or frappe.session.user
    if doc is None:
        return True
    doctype = getattr(doc, "doctype", None)
    if doctype not in (LOCATION_DOCTYPE, AUDIT_DOCTYPE):
        return True
    if _is_admin(user):
        return True
    if doctype == AUDIT_DOCTYPE:
        location_name = doc.get("project_location") if hasattr(doc, "get") else None
        if not location_name:
            return False
        return _location_name_allowed(location_name, "read", user)
    project = doc.get("project") if hasattr(doc, "get") else None
    header = doc.get("boq_header") if hasattr(doc, "get") else None
    name = doc.get("name") if hasattr(doc, "get") else None
    is_new = not bool(name) or (hasattr(doc, "is_new") and doc.is_new())
    if (not project or not header) and name and not is_new:
        stored = frappe.db.get_value(LOCATION_DOCTYPE, name, ["project", "boq_header"], as_dict=True)
        if stored:
            project = project or stored.get("project")
            header = header or stored.get("boq_header")
    if not project or not header:
        return False

    # Check the proposed scope and, on an existing document, the stored scope
    # too: an edit cannot borrow authority from a header the caller may not use.
    pairs = [(project, header)]
    if not is_new:
        stored = frappe.db.get_value(LOCATION_DOCTYPE, name, ["project", "boq_header"], as_dict=True)
        if stored and (stored.get("project"), stored.get("boq_header")) not in pairs:
            pairs.append((stored.get("project"), stored.get("boq_header")))
    for scope_project, scope_header in pairs:
        access = resolve_location_access(scope_project, scope_header, ptype, user)
        if not access["allowed"]:
            return False
        if not access["full_header"] and not (name and name in (access["visible_names"] or set())):
            return False
    return True


def _location_name_allowed(name: str, ptype: str, user: str) -> bool:
    stored = frappe.db.get_value(LOCATION_DOCTYPE, name, ["project", "boq_header"], as_dict=True)
    if not stored:
        return False
    access = resolve_location_access(stored.get("project"), stored.get("boq_header"), ptype, user)
    if not access["allowed"]:
        return False
    return access["full_header"] or name in (access["visible_names"] or set())


def _covered_header_names(user: str, names: tuple[str, ...]) -> list[str]:
    """Headers whose every unit is explicitly assigned to this user.

    A partial assignment on a whole-header role must not widen access, so only
    completely covered headers are listed. Values are already restricted to the
    caller's own grants; nothing hidden is disclosed.
    """
    if not names:
        return []
    rows = frappe.db.sql(
        "SELECT l.`project` AS project, l.`boq_header` AS header, COUNT(*) AS assigned "
        "FROM `tabProject Location` l "
        "WHERE l.`name` IN (" + ", ".join(["%s"] * len(names)) + ") "
        "AND COALESCE(l.`boq_header`, '') != '' "
        "GROUP BY l.`project`, l.`boq_header`",
        tuple(names),
        as_dict=True,
    )
    covered: list[str] = []
    for row in rows:
        header = row.get("header")
        project = row.get("project")
        if not header or not project:
            continue
        total = int(
            frappe.db.count(LOCATION_DOCTYPE, filters={"boq_header": header, "project": project}) or 0
        )
        if total and int(row.get("assigned") or 0) >= total:
            covered.append(header)
    return sorted(covered)


def query_conditions(user=None, doctype=None):
    """``permission_query_conditions`` hook for locations and their audit rows."""
    user = user or frappe.session.user
    if doctype not in (LOCATION_DOCTYPE, AUDIT_DOCTYPE):
        return ""
    if _is_admin(user):
        return ""
    roles = set(frappe.get_roles(user))
    if not roles.intersection(READ_ROLES):
        return "1=0"

    header_condition = boq_parent_query_conditions(user, LOCATION_DOCTYPE)
    present, names = location_permission_scope(user)
    whole_header_role = bool(roles.intersection(FULL_HEADER_ROLES))

    def combine(extra: str) -> str:
        if header_condition and extra:
            return f"({header_condition}) AND ({extra})"
        return header_condition or extra

    if whole_header_role:
        if not present:
            location_condition = header_condition
        else:
            covered = _covered_header_names(user, names)
            if not covered:
                return "1=0"
            escaped = ", ".join(frappe.db.escape(header) for header in covered)
            location_condition = combine(f"`tabProject Location`.`boq_header` IN ({escaped})")
    elif roles.intersection(SITE_SCOPED_ROLES):
        # Site-only access is explicitly assigned; zero assignments deny.
        if not present or not names:
            return "1=0"
        escaped = ", ".join(frappe.db.escape(name) for name in names)
        location_condition = combine(f"`tabProject Location`.`name` IN ({escaped})")
    else:
        # A read role outside the FD-21 matrix has no location authority.
        return "1=0"

    if not location_condition:
        # Full-header role with no narrower header/villa predicate: native
        # DocPerm and User Permissions remain the only boundary.
        return ""
    if doctype == LOCATION_DOCTYPE:
        return location_condition
    return (
        "`tabProject Location Audit`.`project_location` IN "
        f"(SELECT `tabProject Location`.`name` FROM `tabProject Location` WHERE {location_condition})"
    )


def assert_location_read(name: str, user: str | None = None):
    user = user or frappe.session.user
    if not _location_name_allowed(name, "read", user):
        frappe.throw(_("Not permitted."), frappe.PermissionError)


def assert_location_write(name: str, user: str | None = None):
    user = user or frappe.session.user
    if not _location_name_allowed(name, "write", user):
        frappe.throw(_("Not permitted."), frappe.PermissionError)


def assert_header_read(project: str, boq_header: str, user: str | None = None):
    """Require readable access to the project/header pair (custom APIs)."""
    user = user or frappe.session.user
    if not resolve_location_access(project, boq_header, "read", user)["allowed"]:
        frappe.throw(_("Not permitted."), frappe.PermissionError)


def assert_header_roster_write(project: str, headers, user: str | None = None):
    """Require write authority on every header before a roster mutation."""
    user = user or frappe.session.user
    for header in sorted({header for header in headers if header}):
        access = resolve_location_access(project, header, "write", user)
        if not access["allowed"]:
            frappe.throw(_("Not permitted to set up units for this BOQ Header."), frappe.PermissionError)


def clear_request_cache():
    """Drop per-request resolver state (tests and permission-cache updates)."""
    for attr in ("_fd21_location_access_cache", "_boq_perm_scope_dims"):
        if hasattr(frappe.local, attr):
            delattr(frappe.local, attr)


PLAN_PARENT_DOCTYPES = ("Location Plan Standard", "Location Unit Exception")
PLAN_CHILD_PARENTS = {
    "Location Plan Standard Unit": "Location Plan Standard",
    "Location Unit Exception Line": "Location Unit Exception",
}
PLAN_DOCUMENT_DOCTYPES = PLAN_PARENT_DOCTYPES + tuple(PLAN_CHILD_PARENTS)


def _plan_scope_for_doc(doc, doctype):
    """Return every project/header scope pair touched by a plan/exception doc."""
    pairs = []
    if doctype in PLAN_PARENT_DOCTYPES:
        parent_docs = [doc]
        name = getattr(doc, "name", None) or (doc.get("name") if hasattr(doc, "get") else None)
        if name and not (hasattr(doc, "is_new") and doc.is_new()):
            try:
                if not doc.get("project") or not doc.get("boq_header"):
                    stored = frappe.db.get_value(doctype, name, ["project", "boq_header"], as_dict=True)
                    if stored:
                        parent_docs.append(stored)
            except Exception:
                pass
        for row in parent_docs:
            project = row.get("project") if hasattr(row, "get") else None
            header = row.get("boq_header") if hasattr(row, "get") else None
            if project and header:
                pairs.append((project, header))
        return pairs
    parent_doctype = PLAN_CHILD_PARENTS.get(doctype)
    parent_name = doc.get("parent") if hasattr(doc, "get") else None
    parenttype = doc.get("parenttype") if hasattr(doc, "get") else None
    if parenttype and parenttype != parent_doctype:
        return []
    if not parent_name:
        name = getattr(doc, "name", None) or (doc.get("name") if hasattr(doc, "get") else None)
        if name and not (hasattr(doc, "is_new") and doc.is_new()):
            stored = frappe.db.get_value(doctype, name, ["parent", "parenttype"], as_dict=True)
            if stored:
                parent_name = stored.get("parent")
                parenttype = stored.get("parenttype")
                if parenttype and parenttype != parent_doctype:
                    return []
    if not parent_name:
        return []
    parent = frappe.db.get_value(parent_doctype, parent_name, ["project", "boq_header"], as_dict=True)
    if parent and parent.get("project") and parent.get("boq_header"):
        pairs.append((parent.get("project"), parent.get("boq_header")))
    return pairs


def _plan_full_header_allowed(project: str, boq_header: str, user: str) -> bool:
    if not project or not boq_header:
        return False
    decision = resolve_location_access(project, boq_header, "read", user)
    return bool(decision.get("allowed") and decision.get("full_header"))


def plan_document_has_permission(doc=None, ptype="read", user=None, **kwargs):
    """Full-header-only visibility for standard/exception documents and children.

    These DocTypes carry unit rosters or exception lines. Restricted villa users
    must use the redacted summary/resolve APIs instead of native Desk/REST
    document access so hidden identities/counts/existence never leak.
    """
    user = user or frappe.session.user
    if _is_admin(user):
        return True
    if doc is None:
        return False
    doctype = getattr(doc, "doctype", None)
    if doctype not in PLAN_DOCUMENT_DOCTYPES:
        return True
    pairs = _plan_scope_for_doc(doc, doctype)
    if not pairs:
        return False
    if not all(_plan_full_header_allowed(project, header, user) for project, header in pairs):
        return False
    # Preserve the native BOQ parent gate (parent READ suffices for governed
    # plan writes, header WRITE remains required for deletion).
    if doctype in PLAN_PARENT_DOCTYPES:
        try:
            if not has_boq_parent_permission(doc, ptype, user):
                return False
        except Exception:
            return False
    return True


def _plan_document_header_condition(user: str, doctype: str) -> str:
    if _is_admin(user):
        return ""
    try:
        headers = frappe.get_list("BOQ Header", pluck="name", user=user, limit_page_length=0)
    except Exception:
        headers = []
    allowed = []
    for header in headers:
        project = frappe.db.get_value("BOQ Header", header, "project")
        if _plan_full_header_allowed(project, header, user):
            allowed.append(header)
    if not allowed:
        return "1=0"
    escaped = ", ".join(frappe.db.escape(name) for name in sorted(set(allowed)))
    if doctype in PLAN_PARENT_DOCTYPES:
        return f"`tab{doctype}`.`boq_header` IN ({escaped})"
    parent_doctype = PLAN_CHILD_PARENTS.get(doctype)
    if not parent_doctype:
        return "1=0"
    parent_condition = f"`tab{parent_doctype}`.`boq_header` IN ({escaped})"
    return (
        f"`tab{doctype}`.`parenttype` = {frappe.db.escape(parent_doctype)} "
        f"AND `tab{doctype}`.`parent` IN (SELECT `tab{parent_doctype}`.`name` "
        f"FROM `tab{parent_doctype}` WHERE {parent_condition})"
    )


def plan_document_query_conditions(user=None, doctype=None):
    """List/query boundary for standard/exception parents and child rows."""
    user = user or frappe.session.user
    if _is_admin(user):
        return ""
    if doctype not in PLAN_DOCUMENT_DOCTYPES:
        return "1=0"
    return _plan_document_header_condition(user, doctype)


def _policy_scope_for_doc(doc) -> list[tuple[str, str]]:
    pairs = []
    project = doc.get("project") if hasattr(doc, "get") else None
    header = doc.get("boq_header") if hasattr(doc, "get") else None
    name = getattr(doc, "name", None) or (doc.get("name") if hasattr(doc, "get") else None)
    is_new = not bool(name) or (hasattr(doc, "is_new") and doc.is_new())
    if (not project or not header) and name and not is_new:
        stored = frappe.db.get_value(POLICY_DOCTYPE, name, ["project", "boq_header"], as_dict=True)
        if stored:
            project = project or stored.get("project")
            header = header or stored.get("boq_header")
    if project and header:
        pairs.append((project, header))
    if not is_new:
        stored = frappe.db.get_value(POLICY_DOCTYPE, name, ["project", "boq_header"], as_dict=True)
        if stored and (stored.get("project"), stored.get("boq_header")) not in pairs:
            pairs.append((stored.get("project"), stored.get("boq_header")))
    return [(p, h) for p, h in pairs if p and h]


def policy_document_has_permission(doc=None, ptype="read", user=None, **kwargs):
    """Full-header-only visibility for Location Measurement Policy rows."""
    user = user or frappe.session.user
    if _is_admin(user):
        return True
    if doc is None:
        return False
    doctype = getattr(doc, "doctype", None)
    if doctype and doctype != POLICY_DOCTYPE:
        return True
    pairs = _policy_scope_for_doc(doc)
    if not pairs:
        return False
    if not all(_plan_full_header_allowed(project, header, user) for project, header in pairs):
        return False
    try:
        if not has_boq_parent_permission(doc, ptype, user):
            return False
    except Exception:
        return False
    return True


def policy_document_query_conditions(user=None, doctype=None):
    user = user or frappe.session.user
    if doctype != POLICY_DOCTYPE:
        return "1=0"
    if _is_admin(user):
        return ""
    try:
        headers = frappe.get_list("BOQ Header", pluck="name", user=user, limit_page_length=0)
    except Exception:
        headers = []
    allowed = []
    for header in headers:
        project = frappe.db.get_value("BOQ Header", header, "project")
        if _plan_full_header_allowed(project, header, user):
            allowed.append(header)
    if not allowed:
        return "1=0"
    escaped = ", ".join(frappe.db.escape(name) for name in sorted(set(allowed)))
    return f"`tab{POLICY_DOCTYPE}`.`boq_header` IN ({escaped})"
