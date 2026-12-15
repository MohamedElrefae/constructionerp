"""Whitelisted FD-21 F2 shared plan and unit exception endpoints.

Every endpoint resolves authorization, project/header scope and the F1
operating state on the server. Mutations are POST-only and delegate to the
locked service; a whitelisted read never widens the caller's villa scope.
"""

from __future__ import annotations

import frappe
from frappe import _

from construction.services import location_plans as plans


@frappe.whitelist(methods=["GET"])
def resolve_unit_effective_plan(
    boq_header,
    boq_item,
    project_location,
    boq_item_stage=None,
    as_of_date=None,
):
    """Return the standard + applied exceptions for one villa as of a date."""
    return plans.resolve_unit_effective_plan(
        boq_header,
        boq_item,
        boq_item_stage,
        project_location,
        as_of_date,
    )


@frappe.whitelist(methods=["GET"])
def get_location_plan_summary(boq_header, boq_item, boq_item_stage=None, as_of_date=None):
    """Return the model standard, permitted villa plans and exact variance."""
    return plans.get_location_plan_summary(boq_header, boq_item, boq_item_stage, as_of_date)


@frappe.whitelist(methods=["POST"])
def approve_location_plan_standard(name):
    """Approve one Draft shared model standard atomically."""
    return plans.approve_location_plan_standard(name)


@frappe.whitelist(methods=["POST"])
def revise_location_plan_standard(name, effective_date=None):
    """Create the next Draft revision of an approved shared standard."""
    return plans.revise_location_plan_standard(name, effective_date=effective_date)


@frappe.whitelist(methods=["POST"])
def create_location_unit_exception(
    project,
    boq_header,
    boq_item,
    exception_type,
    effective_date,
    reason,
    lines,
    boq_item_stage=None,
    supporting_evidence=None,
):
    """Create one Draft exception idempotently from signed unit deltas."""
    if not isinstance(lines, list):
        frappe.throw(_("Exception lines must be a list of unit deltas."), frappe.ValidationError)
    if len(lines) > 500:
        frappe.throw(_("Too many unit exception lines."), frappe.ValidationError)
    return plans.create_location_unit_exception(
        project=project,
        boq_header=boq_header,
        boq_item=boq_item,
        boq_item_stage=boq_item_stage,
        exception_type=exception_type,
        effective_date=effective_date,
        reason=reason,
        lines=lines,
        supporting_evidence=supporting_evidence,
    )


@frappe.whitelist(methods=["POST"])
def approve_location_unit_exception(name):
    """Commercial approval of a Draft exception (no quantity effect yet)."""
    return plans.approve_location_unit_exception(name)


@frappe.whitelist(methods=["POST"])
def apply_location_unit_exception(name):
    """Apply an approved exception in one lock-ordered atomic transaction."""
    return plans.apply_location_unit_exception(name)


@frappe.whitelist(methods=["GET"])
def get_location_unit_exception(name):
    """Return one full-header exception with its signed lines and linkage."""
    user = frappe.session.user
    try:
        if not name or not frappe.db.exists("Location Unit Exception", name):
            raise frappe.DoesNotExistError(name)
        doc = frappe.get_doc("Location Unit Exception", name)
    except frappe.DoesNotExistError:
        if user == "Administrator":
            raise
        frappe.throw(_("Not permitted."), frappe.PermissionError)
    # Exceptions carry unit lists; restricted villa users receive a generic
    # refusal before any lines or identity labels are disclosed.
    try:
        plans.assert_plan_full_header_access(doc.project, doc.boq_header)
    except frappe.PermissionError:
        frappe.throw(_("Not permitted."), frappe.PermissionError)
    lines = frappe.get_all(
        "Location Unit Exception Line",
        filters={"parent": doc.name, "parenttype": "Location Unit Exception"},
        fields=[
            "project_location",
            "prior_effective_qty",
            "delta_qty",
            "revised_effective_qty",
            "accepted_qty_snapshot",
            "certified_qty_snapshot",
        ],
        order_by="idx asc",
        limit_page_length=0,
    )
    return {
        "name": doc.name,
        "project": doc.project,
        "boq_header": doc.boq_header,
        "boq_item": doc.boq_item,
        "boq_item_stage": doc.boq_item_stage,
        "exception_type": doc.exception_type,
        "effective_date": str(doc.effective_date or ""),
        "status": doc.status,
        "reason": doc.reason,
        "supporting_evidence": doc.supporting_evidence,
        "net_delta_qty": doc.net_delta_qty,
        "linked_quantity_revision": doc.linked_quantity_revision,
        "linked_stage_plan_revision": doc.linked_stage_plan_revision,
        "approved_by": doc.approved_by,
        "approved_on": str(doc.approved_on or ""),
        "applied_by": doc.applied_by,
        "applied_on": str(doc.applied_on or ""),
        "lines": lines,
    }
