"""Whitelisted FD-21 Project Location endpoints.

Every endpoint validates caller input, resolves authorization on the server and
returns only fields the caller may see. Mutations are POST-only.
"""

from __future__ import annotations

import frappe
from frappe import _

from construction.services import project_location_access as access
from construction.services import project_locations as locations
from construction.services.project_location_rules import MAX_CONTENT_BYTES

LOCATION_DOCTYPE = "Project Location"
LIST_FIELDS = (
    "name",
    "boq_header",
    "location_code",
    "actual_villa_no",
    "plot_no",
    "zone",
    "title_en",
    "title_ar",
    "status",
    "effective_from",
    "effective_to",
    "is_referenced",
)


@frappe.whitelist(methods=["POST"])
def preview_generate_locations(
    project,
    boq_header,
    prefix,
    start_number,
    end_number,
    code_padding=3,
    actual_villa_start=None,
    plot_start=None,
    zone=None,
    effective_from=None,
    effective_to=None,
    title_en_template=None,
    title_ar_template=None,
):
    """Validate a generated roster and return a server-bound preview."""
    return locations.preview_generate_locations(
        project=project,
        boq_header=boq_header,
        prefix=prefix,
        start_number=start_number,
        end_number=end_number,
        code_padding=code_padding,
        actual_villa_start=actual_villa_start,
        plot_start=plot_start,
        zone=zone,
        effective_from=effective_from,
        effective_to=effective_to,
        title_en_template=title_en_template,
        title_ar_template=title_ar_template,
    )


@frappe.whitelist(methods=["POST"])
def commit_generate_locations(preview_token):
    """Confirm a previously previewed generated roster (all-or-nothing)."""
    return locations.commit_preview(preview_token)


@frappe.whitelist(methods=["POST"])
def preview_import_locations(project, content, file_format, default_boq_header=None):
    """Validate CSV/JSON roster content and return a server-bound preview."""
    if not isinstance(content, str):
        frappe.throw(_("Roster content must be text."), frappe.ValidationError)
    if len(content.encode("utf-8")) > MAX_CONTENT_BYTES:
        frappe.throw(
            _("Roster content exceeds the {0} KiB limit.").format(MAX_CONTENT_BYTES // 1024),
            frappe.ValidationError,
        )
    return locations.preview_import_locations(
        project=project,
        content=content,
        file_format=file_format,
        default_boq_header=default_boq_header,
    )


@frappe.whitelist(methods=["POST"])
def commit_import_locations(preview_token):
    """Confirm a previously previewed imported roster (all-or-nothing)."""
    return locations.commit_preview(preview_token)


@frappe.whitelist(methods=["POST"])
def update_location_labels(
    name,
    title_en=None,
    title_ar=None,
    actual_villa_no=None,
    plot_no=None,
    zone=None,
    reason=None,
):
    """Edit display labels without changing the immutable identity."""
    return locations.update_location_labels(
        name,
        title_en=title_en,
        title_ar=title_ar,
        actual_villa_no=actual_villa_no,
        plot_no=plot_no,
        zone=zone,
        reason=reason,
    )


@frappe.whitelist(methods=["POST"])
def correct_unused_location(name, boq_header=None, location_code=None, reason=None):
    """Governed header/code correction before first use."""
    return locations.correct_unused_location(
        name, boq_header=boq_header, location_code=location_code, reason=reason
    )


@frappe.whitelist(methods=["POST"])
def deactivate_project_location(name, reason=None, effective_to=None):
    """Deactivate a unit while preserving all history."""
    return locations.deactivate_project_location(name, reason=reason, effective_to=effective_to)


@frappe.whitelist(methods=["GET"])
def get_location_state(project, boq_header):
    """Return the FD-21 operating state for one project/header."""
    access.assert_header_read(project, boq_header)
    return locations.resolve_location_operating_state(project, boq_header)


@frappe.whitelist(methods=["GET"])
def list_locations(project, boq_header, query=None, start=0, page_length=50):
    """Permission-aware, paginated, searchable roster listing."""
    access.assert_header_read(project, boq_header)
    try:
        start = max(0, int(start))
        page_length = min(max(1, int(page_length)), 200)
    except (TypeError, ValueError) as exc:
        frappe.throw(_("Pagination values must be whole numbers."), frappe.ValidationError)
    filters = {"project": project, "boq_header": boq_header}
    or_filters = None
    search = str(query or "").strip()
    if search:
        if len(search) > 140:
            frappe.throw(_("Search text is too long."), frappe.ValidationError)
        or_filters = [
            ["location_code", "like", f"%{search}%"],
            ["title_en", "like", f"%{search}%"],
            ["title_ar", "like", f"%{search}%"],
            ["actual_villa_no", "like", f"%{search}%"],
            ["plot_no", "like", f"%{search}%"],
        ]
    rows = frappe.get_list(
        LOCATION_DOCTYPE,
        filters=filters,
        or_filters=or_filters,
        fields=list(LIST_FIELDS),
        order_by="location_code asc",
        start=start,
        page_length=page_length,
    )
    total = len(
        frappe.get_list(
            LOCATION_DOCTYPE,
            filters=filters,
            or_filters=or_filters,
            pluck="name",
            limit_page_length=0,
        )
    )
    return {"rows": rows, "total": total, "start": start, "page_length": page_length}


@frappe.whitelist(methods=["GET"])
def list_location_history(name, limit=100):
    """Readable, scoped audit history for one unit."""
    access.assert_location_read(name)
    try:
        limit = min(max(1, int(limit)), 200)
    except (TypeError, ValueError):
        frappe.throw(_("Limit must be a whole number."), frappe.ValidationError)
    return frappe.get_list(
        "Project Location Audit",
        filters={"project_location": name},
        fields=[
            "name",
            "action",
            "fieldname",
            "old_value",
            "new_value",
            "reason",
            "changed_by",
            "changed_on",
        ],
        order_by="changed_on desc",
        page_length=limit,
    )
