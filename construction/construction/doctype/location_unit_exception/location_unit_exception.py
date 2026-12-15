from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document

from construction.services import location_plan_rules as rules
from construction.services import location_plans as service

FROZEN_AFTER_APPROVAL = (
    "project",
    "company",
    "cost_center",
    "boq_header",
    "boq_item",
    "boq_item_stage",
    "exception_type",
    "effective_date",
    "reason",
    "supporting_evidence",
    "idempotency_key",
    "payload_digest",
    "approved_by",
    "approved_on",
)


class LocationUnitException(Document):
    """Signed unit deltas committed through one governed atomic transaction."""

    def before_insert(self):
        if (self.status or "Draft") != "Draft":
            frappe.throw(
                _("Create the exception as Draft and approve it through the governed action."),
                frappe.ValidationError,
            )
        self.status = "Draft"
        self.approved_by = None
        self.approved_on = None
        self.applied_by = None
        self.applied_on = None
        self.linked_quantity_revision = None
        self.linked_stage_plan_revision = None
        if not self.effective_date:
            frappe.throw(_("Effective Date is required."), frappe.ValidationError)

    def validate(self):
        previous = self.get_doc_before_save()
        self._apply_scope()
        self._validate_evidence()
        self._validate_lines()
        self._validate_lifecycle(previous)
        if not (
            service.is_governed_lifecycle(service.EXCEPTION_DOCTYPE, self.name, "apply")
            or service.is_governed_lifecycle(service.EXCEPTION_DOCTYPE, self.name, "approve")
        ):
            # Preview snapshots are always server-recomputed; a tampered value
            # cannot survive approval/apply because the service recalculates
            # from locking reads and rejects a stale basis. Governed approve/apply
            # already hold the canonical locks and must not run ordinary reads.
            service.compute_exception_preview(self)
        self.payload_digest = rules.payload_digest(service._exception_payload_from_doc(self))

    def _apply_scope(self):
        if not self.project:
            frappe.throw(_("Project is required."), frappe.ValidationError)
        project = frappe.db.get_value("Project", self.project, ["company", "cost_center"], as_dict=True)
        if not project:
            frappe.throw(_("Project {0} does not exist.").format(self.project), frappe.DoesNotExistError)
        self.company = project.get("company")
        self.cost_center = project.get("cost_center")
        if not self.boq_header or not self.boq_item:
            frappe.throw(_("BOQ Header and BOQ Item are required."), frappe.ValidationError)
        header = frappe.db.get_value("BOQ Header", self.boq_header, ["project"], as_dict=True)
        if not header:
            frappe.throw(
                _("BOQ Header {0} does not exist.").format(self.boq_header), frappe.DoesNotExistError
            )
        if header.get("project") != self.project:
            frappe.throw(_("BOQ Header does not belong to the selected Project."), frappe.ValidationError)
        item = frappe.db.get_value("BOQ Item", self.boq_item, ["boq_header"], as_dict=True)
        if not item:
            frappe.throw(_("BOQ Item {0} does not exist.").format(self.boq_item), frappe.DoesNotExistError)
        if item.get("boq_header") != self.boq_header:
            frappe.throw(_("BOQ Item does not belong to the selected BOQ Header."), frappe.ValidationError)
        if self.boq_item_stage:
            stage = frappe.db.get_value("BOQ Item Stage", self.boq_item_stage, ["boq_item"], as_dict=True)
            if not stage:
                frappe.throw(
                    _("BOQ Item Stage {0} does not exist.").format(self.boq_item_stage),
                    frappe.DoesNotExistError,
                )
            if stage.get("boq_item") != self.boq_item:
                frappe.throw(
                    _("BOQ Item Stage does not belong to the selected BOQ Item."),
                    frappe.ValidationError,
                )

    def _validate_evidence(self):
        if (self.exception_type or "") not in rules.EXCEPTION_TYPES:
            frappe.throw(
                _("Exception Type must be Zero-Net Redistribution or Contractual Scope Change."),
                frappe.ValidationError,
            )
        if not str(self.reason or "").strip():
            frappe.throw(_("A reason is required."), frappe.ValidationError)
        try:
            self.effective_date = rules.canonical_date(self.effective_date, "Effective Date")
        except rules.PlanRuleError as exc:
            raise frappe.ValidationError(_(exc.message)) from exc

    def _validate_lines(self):
        if not self.get("lines"):
            frappe.throw(_("At least one unit exception line is required."), frappe.ValidationError)
        seen = set()
        for index, row in enumerate(self.lines, start=1):
            name = (row.get("project_location") or "").strip()
            if not name:
                frappe.throw(
                    _("Row {0}: Project Location is required.").format(index), frappe.ValidationError
                )
            if name in seen:
                frappe.throw(
                    _("Duplicate unit {0} in the exception lines.").format(name),
                    frappe.ValidationError,
                )
            seen.add(name)
            unit = frappe.db.get_value(
                "Project Location", name, ["project", "boq_header", "status"], as_dict=True
            )
            if not unit:
                frappe.throw(_("Project Location {0} does not exist.").format(name), frappe.DoesNotExistError)
            if unit.get("project") != self.project or unit.get("boq_header") != self.boq_header:
                frappe.throw(
                    _("The selected unit belongs to a different BOQ Header/model."),
                    frappe.ValidationError,
                )
            if unit.get("status") != "Active":
                frappe.throw(_("The selected unit is inactive."), frappe.ValidationError)
            try:
                row.delta_qty = rules.to_float(rules.assert_line_delta(row.get("delta_qty")))
            except rules.PlanRuleError as exc:
                raise frappe.ValidationError(_(exc.message)) from exc

    def _validate_lifecycle(self, previous):
        requested = self.status or "Draft"
        if requested not in rules.EXCEPTION_STATUSES:
            frappe.throw(_("Invalid Location Unit Exception status."), frappe.ValidationError)
        if self.is_new():
            if requested != "Draft":
                frappe.throw(
                    _("Create the exception as Draft and use the governed actions."),
                    frappe.ValidationError,
                )
            return
        if previous is None:
            return
        governed_action = None
        for action in ("approve", "apply"):
            if service.is_governed_lifecycle(service.EXCEPTION_DOCTYPE, self.name, action):
                governed_action = action
        if requested != previous.status:
            allowed = (
                governed_action == "approve" and previous.status == "Draft" and requested == "Approved"
            ) or (governed_action == "apply" and previous.status == "Approved" and requested == "Applied")
            if not allowed:
                frappe.throw(
                    _("Exception status is managed by the governed approval and apply actions."),
                    frappe.ValidationError,
                )
        if previous.status in ("Approved", "Applied"):
            for fieldname in FROZEN_AFTER_APPROVAL:
                before, after = previous.get(fieldname), self.get(fieldname)
                if isinstance(before, float) or isinstance(after, float):
                    changed = abs(float(before or 0) - float(after or 0)) > 0.000001
                else:
                    changed = str(before or "") != str(after or "")
                if changed:
                    frappe.throw(
                        _("An approved or applied exception is immutable. Create a new exception."),
                        frappe.ValidationError,
                    )
            prev_rows = [
                (
                    row.get("project_location") or "",
                    round(float(row.get("delta_qty") or 0), 6),
                )
                for row in previous.get("lines") or []
            ]
            curr_rows = [
                (
                    row.get("project_location") or "",
                    round(float(row.get("delta_qty") or 0), 6),
                )
                for row in self.get("lines") or []
            ]
            if prev_rows != curr_rows:
                frappe.throw(
                    _("An approved or applied exception is immutable. Create a new exception."),
                    frappe.ValidationError,
                )
        if previous.status == "Applied":
            for fieldname in (
                "linked_quantity_revision",
                "linked_stage_plan_revision",
                "applied_by",
                "applied_on",
            ):
                if str(previous.get(fieldname) or "") != str(self.get(fieldname) or ""):
                    frappe.throw(_("Applied exception linkage is immutable."), frappe.ValidationError)

    def on_trash(self):
        if self.status != "Draft":
            frappe.throw(
                _("Only a Draft Location Unit Exception can be deleted; approved history is immutable."),
                frappe.ValidationError,
            )

    def before_rename(self, old, new, merge=False):
        frappe.throw(
            _("Location Unit Exception identifiers are immutable. Create a new exception instead."),
            frappe.ValidationError,
        )


def on_doctype_update():
    # Only this DocType's table is guaranteed to exist here; the idempotency key
    # is the database-level duplicate guard for exact retries.
    frappe.db.add_unique(
        "Location Unit Exception",
        ["idempotency_key"],
        constraint_name="uniq_location_unit_exception_idempotency_key",
    )
    frappe.db.add_index("Location Unit Exception", ["boq_item", "status"])
    frappe.db.add_index("Location Unit Exception", ["boq_header", "status"])
