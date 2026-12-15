"""Additional authorization for construction attachments and report exports.

Native File access includes owner/share allowances. Construction attachments
must also satisfy their current parent and selected scope; generated export
ownership alone does not authorize access after scope/row rights change.
Unrelated files continue through native permission checks.
"""

import json
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

import frappe

BOQ_PARENT_DOCTYPES = (
    "BOQ Header",
    "BOQ Item",
    "BOQ Structure",
    "BOQ Item Stage",
    "BOQ Quantity Revision",
    "BOQ Cost Analysis",
    "Variation Order",
    "VO Line",
    "IPC Calculation",
    "IPC Contract Certificate",
    "IPC Adjustment",
)


def is_boq_attached(file_doc):
    return bool(file_doc) and file_doc.get("attached_to_doctype") in BOQ_PARENT_DOCTYPES


def is_construction_export(doc):
    """Recognize generated report URLs even if File metadata is renamed."""
    if not doc:
        return False
    names = [
        doc.get("file_name") or "",
        PurePosixPath(unquote(urlsplit(doc.get("file_url") or "").path)).name,
    ]
    return any(name.startswith("F19_") and name.endswith(".json") for name in names)


def is_location_export(doc):
    """Recognize FD-21 F5 location report/matrix/audit exports by safe prefix."""
    if not doc:
        return False
    names = [
        doc.get("file_name") or "",
        PurePosixPath(unquote(urlsplit(doc.get("file_url") or "").path)).name,
    ]
    return any(name.startswith("FD21_LOCATION_") and name.endswith((".xlsx", ".json")) for name in names)


def _location_export_readable(doc, user):
    if user == "Guest" or doc.get("owner") != user or not doc.get("is_private"):
        return False
    try:
        from construction.overrides.boq_permissions import scope_allows_project
        from construction.services import location_matrix as matrix

        name = doc.get("file_name") or PurePosixPath(unquote(urlsplit(doc.get("file_url") or "").path)).name
        parsed = matrix.parse_location_export_file_name(name)
        if not parsed:
            return False
        attached_dt = doc.get("attached_to_doctype")
        attached_dn = doc.get("attached_to_name")
        if not attached_dn or not frappe.db.exists(attached_dt, attached_dn):
            return False
        if attached_dt == "BOQ Header":
            project = frappe.db.get_value("BOQ Header", attached_dn, "project")
            if not project:
                return False
            expected = matrix.export_scope_fingerprint(project, attached_dn, user)
        elif attached_dt == "Project" and parsed["kind"] == "REPORT":
            project = attached_dn
            expected = matrix.export_scope_fingerprint(project, None, user)
        else:
            return False
        if not project or not scope_allows_project(project, user):
            return False
        if not frappe.has_permission("Project", "read", doc=project, user=user):
            return False
        return expected == parsed["scope_fp"]
    except Exception:
        return False


_EV_FALLBACK = {"loaded": False, "module": None}


def _ev_module():
    try:
        from construction.services import mandate_evaluator as ev

        return ev
    except Exception:
        pass
    if _EV_FALLBACK["loaded"]:
        return _EV_FALLBACK["module"]
    module = None
    try:
        import importlib.util
        from pathlib import Path

        path = Path(__file__).resolve().parents[1] / "services" / "mandate_evaluator.py"
        spec = importlib.util.spec_from_file_location("mandate_evaluator_file_fallback", path)
        if spec is not None and spec.loader is not None:
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
    except Exception:
        module = None
    _EV_FALLBACK.update({"loaded": True, "module": module})
    return module


def _mandate_probe(user):
    ev = _ev_module()
    if ev is None:
        return None, None
    try:
        return ev, ev.mandate_user_probe(user)
    except Exception:
        return ev, None


def _file_siblings(file_doc):
    """All File records sharing the same URL or content hash (dedup references)."""
    if not file_doc:
        return []
    rows = []
    seen = set()
    try:
        file_url = file_doc.get("file_url")
        if file_url:
            for row in (
                frappe.get_all(
                    "File",
                    filters={"file_url": file_url},
                    fields=["name"],
                    ignore_permissions=True,
                )
                or []
            ):
                if row.get("name") not in seen:
                    seen.add(row.get("name"))
                    rows.append(frappe.get_doc("File", row["name"], ignore_permissions=True))
        content_hash = file_doc.get("content_hash")
        if content_hash:
            for row in (
                frappe.get_all(
                    "File",
                    filters={"content_hash": content_hash},
                    fields=["name"],
                    ignore_permissions=True,
                )
                or []
            ):
                if row.get("name") not in seen:
                    seen.add(row.get("name"))
                    rows.append(frappe.get_doc("File", row["name"], ignore_permissions=True))
    except Exception:
        return []
    if not rows and getattr(file_doc, "name", None):
        rows = [file_doc]
    return rows


def _record_parent_dims(ev, doc, headers, project):
    dims = ev.target_dims_from_values(doc, doctype=doc.doctype)
    if project:
        dims.setdefault("project", project)
    if headers:
        dims.setdefault("boq_header", sorted(headers)[0])
    return dims


def mandate_file_allowed(file_doc, user, action="preview"):
    """Live mandate + classification authorization for a File record.

    Returns True only when EVERY File record sharing the same URL/content hash
    has an authorized parent inside one complete active mandate and the
    mandate's template classification permits ``action`` (preview/download).
    Uploader/owner fallback never survives mandate revocation.
    """
    from construction.services import wp05_policy as policy

    ev, probe = _mandate_probe(user)
    if probe is None:
        return False
    if probe is False:
        # Not a mandate user; caller keeps native behavior.
        return None
    if ev is None or not user or user in ("Guest", "Anonymous"):
        return False
    siblings = _file_siblings(file_doc)
    if not siblings:
        return False
    try:
        active = ev.active_mandates(user)
    except Exception:
        return False
    if not active:
        return False
    for item in siblings:
        parent_dt = item.get("attached_to_doctype")
        parent_dn = item.get("attached_to_name")
        if not parent_dt or not parent_dn:
            # Orphan/generated output files have no mandate-authorized parent.
            return False
        if parent_dt in ("Prepared Report", "File", "User", "Employee", ""):
            return False
        try:
            if not frappe.db.exists(parent_dt, parent_dn):
                return False
            parent = frappe.get_doc(parent_dt, parent_dn, ignore_permissions=True)
        except Exception:
            return False
        classification = policy.classify_attachment(
            parent_dt, item.get("attached_to_field"), item.get("file_name")
        )
        if classification in (policy.UNCLASSIFIED, policy.HR_PRIVATE, policy.GENERIC_FILE):
            return False
        headers = set()
        project = parent.get("project") if hasattr(parent, "get") else None
        if parent_dt == "IPC Contract Certificate":
            if parent.get("lead_boq_header"):
                headers.add(parent.get("lead_boq_header"))
            for row in parent.get("members") or []:
                if row.get("boq_header"):
                    headers.add(row.get("boq_header"))
            stored = (
                frappe.get_all(
                    "IPC Contract Certificate Member",
                    filters={"parent": parent_dn, "parenttype": "IPC Contract Certificate"},
                    pluck="boq_header",
                    ignore_permissions=True,
                )
                or []
            )
            headers.update(h for h in stored if h)
            if not headers:
                return False
            leader = frappe.db.get_value("BOQ Header", sorted(headers)[0], "project")
            project = project or leader
        elif parent_dt in ("BOQ Header", "BOQ Item"):
            hdr = parent.get("boq_header") if parent_dt == "BOQ Item" else parent.get("name")
            if hdr:
                headers.add(hdr)
            project = project or frappe.db.get_value("BOQ Header", sorted(headers)[0], "project")
        elif parent_dt == "Progress Measurement":
            if parent.get("boq_header"):
                headers.add(parent.get("boq_header"))
            project = project or parent.get("project")
        else:
            if parent.get("boq_header"):
                headers.add(parent.get("boq_header"))
        dims = _record_parent_dims(ev, parent, headers, project)
        if not dims.get("company") and dims.get("project"):
            dims["company"] = frappe.db.get_value("Project", dims["project"], "company")
        if not dims.get("project") and headers:
            project = frappe.db.get_value("BOQ Header", sorted(headers)[0], "project")
            if project:
                dims["project"] = project
                dims.setdefault("company", frappe.db.get_value("Project", project, "company"))
        if not dims.get("company") or not dims.get("project"):
            return False
        access_action = "download_private_attachment" if action == "download" else "view_operational_detail"
        matched = False
        for mandate in active:
            template = mandate.get("template_id") or ""
            if not policy.file_action_allowed(template, classification, action):
                continue
            if headers and len(headers) > 1:
                ok = all(
                    ev.mandate_covers_dims(
                        mandate,
                        ev.target_dims_from_values(
                            {
                                "name": h,
                                "boq_header": h,
                                "project": frappe.db.get_value("BOQ Header", h, "project") or project,
                            },
                            doctype="BOQ Header",
                        ),
                    )
                    for h in headers
                )
                if not ok:
                    continue
            elif headers:
                h = sorted(headers)[0]
                hdims = ev.target_dims_from_values(
                    {
                        "name": h,
                        "boq_header": h,
                        "project": frappe.db.get_value("BOQ Header", h, "project") or project,
                    },
                    doctype="BOQ Header",
                )
                # Cover trusted header dims plus document project/company.
                combined = dict(hdims)
                combined.setdefault("project", dims.get("project"))
                combined.setdefault("company", dims.get("company"))
                if not ev.mandate_covers_dims(mandate, combined):
                    continue
            elif not ev.mandate_covers_dims(mandate, dims):
                continue
            decision = ev.evaluate_against(
                [mandate],
                user=user,
                action=access_action,
                target_dims=dims,
                context=None,
                current_policy_revision=ev.current_policy_revision(),
                now=ev._now(),
                user_enabled=True,
            )
            if decision["allowed"]:
                matched = True
                break
        if not matched:
            return False
    return True


def _standalone_export_readable(doc, user):
    if user == "Guest" or doc.get("owner") != user or not doc.get("is_private"):
        return False
    try:
        payload = json.loads(doc.get_content())
        company = payload.get("filters", {}).get("company")
        from construction.overrides.boq_permissions import scope_company_allows

        if not company or not frappe.has_permission("Company", "read", doc=company, user=user):
            return False
        if not scope_company_allows(company, user):
            return False
        rows = payload.get("rows")
        if payload.get("report") != "price_history" or not isinstance(rows, list) or len(rows) > 2000:
            return False
        for row in rows:
            name = row.get("name")
            if not name or not frappe.has_permission("Resource Price History", "read", doc=name, user=user):
                return False
            if frappe.db.get_value("Resource Price History", name, "company") != company:
                return False
        return True
    except Exception:
        return False


def has_file_parent_permission(doc, ptype, user=None, **kwargs):
    """Deny unauthorized File access using requested AND stored attachments.

    True delegates to native File rights; it does not grant a role permission.
    For the nine mandate users, every File route (native metadata, downloads,
    duplicate references, owner fallback) is authorized against the live parent
    mandate and attachment classification.  Unattached/generated outputs are
    denied; unrelated non-mandate users keep native behavior.
    """
    user = user or frappe.session.user
    if user == "Administrator":
        return True
    try:
        if "System Manager" in frappe.get_roles(user):
            return True
    except Exception:
        pass
    _ev_fp, _probe_fp = _mandate_probe(user)
    if _probe_fp is None:
        return False
    if _probe_fp is True:
        if ptype in ("create", "write", "delete", "submit", "cancel", "amend"):
            # No mandate template grants native File mutation/share operations.
            return False
        return bool(mandate_file_allowed(doc, user, action="preview"))
    candidates = [doc]
    if not doc.is_new() and doc.name and frappe.db.exists("File", doc.name):
        stored = frappe.get_doc("File", doc.name)
        candidates.append(stored)
        if is_construction_export(stored) and (not is_construction_export(doc) or not doc.get("is_private")):
            return False
        if is_location_export(stored) and (not is_location_export(doc) or not doc.get("is_private")):
            return False
    for candidate in candidates:
        if is_location_export(candidate):
            if not _location_export_readable(candidate, user):
                return False
            continue
        if is_construction_export(candidate) and not is_boq_attached(candidate):
            if not _standalone_export_readable(candidate, user):
                return False
            continue
        if not is_boq_attached(candidate):
            continue
        attached_dt = candidate.get("attached_to_doctype")
        attached_dn = candidate.get("attached_to_name")
        if not attached_dn or not frappe.db.exists(attached_dt, attached_dn):
            return False
        parent_type = "write" if ptype in ("write", "delete") else "read"
        if not frappe.has_permission(attached_dt, parent_type, doc=attached_dn, user=user):
            return False
    return True
