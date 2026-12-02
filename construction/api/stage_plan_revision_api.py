import frappe

from construction.services.stage_plan_revisions import (
    apply_stage_plan_revision as _apply_stage_plan_revision,
)
from construction.services.stage_plan_revisions import (
    prepare_stage_plan_revision_payload,
)
from construction.services.stage_plan_revisions import (
    reject_stage_plan_revision as _reject_stage_plan_revision,
)


@frappe.whitelist(methods=["GET"])
def prepare_stage_plan_revision(boq_item):
    """Return a pre-populated Stage Plan Revision draft payload for Desk UI."""
    return prepare_stage_plan_revision_payload(boq_item)


@frappe.whitelist(methods=["POST"])
def apply_stage_plan_revision(name):
    """Atomically apply a Draft Stage Plan Revision."""
    return _apply_stage_plan_revision(name)


@frappe.whitelist(methods=["POST"])
def reject_stage_plan_revision(name, reason=None):
    """Reject a Draft Stage Plan Revision."""
    return _reject_stage_plan_revision(name, reason=reason)
