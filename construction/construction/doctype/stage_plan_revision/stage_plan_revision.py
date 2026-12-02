from decimal import Decimal, InvalidOperation

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt

from construction.services.boq_operational import resolve_item_stage_reconciliation
from construction.services.stage_plan_revisions import (
    VALID_ACTIONS,
    enforce_stage_plan_authority,
    is_stage_plan_status_guard,
)


class StagePlanRevision(Document):
    TERMINAL_FROZEN_FIELDS = (
        "project",
        "boq_header",
        "boq_item",
        "triggering_revision",
        "plan_effective_date",
        "target_basis",
        "target_total_qty",
        "previous_allocated_qty",
        "proposed_allocated_qty",
        "variance_qty",
        "over_plan_warning_qty",
        "reason",
        "status",
        "approved_by",
        "approved_on",
    )

    def validate(self):
        self.validate_terminal_immutability()
        if self._previously_terminal():
            return
        self.validate_status_transition()
        self.validate_context_and_authority()
        self.sync_and_validate_lines()

    def _previously_terminal(self):
        prev = self.get_doc_before_save()
        if not prev:
            return None
        return prev if prev.status in ("Applied", "Rejected") else None

    def _compare_field_changed(self, fieldname, before, after):
        field = self.meta.get_field(fieldname)
        if field and field.fieldtype in ("Float", "Currency", "Percent", "Check"):
            try:
                a = Decimal(str(before or 0))
                b = Decimal(str(after or 0))
                return abs(a - b) > Decimal("0.000001")
            except (InvalidOperation, ValueError):
                return True
        return str(before or "") != str(after or "")

    @staticmethod
    def _line_snapshot_tuple(row):
        return (
            row.action or "",
            row.boq_item_stage or "",
            row.stage_code or "",
            row.stage_name or "",
            row.previous_execution_node or "",
            row.execution_node or "",
            round(flt(row.previous_planned_qty), 6),
            round(flt(row.new_planned_qty), 6),
            round(flt(row.measured_qty_snapshot), 6),
            round(flt(row.certified_qty_snapshot), 6),
            round(flt(row.over_plan_qty), 6),
        )

    def validate_terminal_immutability(self):
        prev = self._previously_terminal()
        if not prev:
            return
        for fieldname in self.TERMINAL_FROZEN_FIELDS:
            if self._compare_field_changed(fieldname, prev.get(fieldname), self.get(fieldname)):
                label = self.meta.get_label(fieldname) or fieldname
                frappe.throw(
                    _("Cannot modify field '{0}' on a {1} Stage Plan Revision.").format(label, prev.status),
                    frappe.ValidationError,
                )
        prev_lines = [self._line_snapshot_tuple(r) for r in (prev.lines or [])]
        curr_lines = [self._line_snapshot_tuple(r) for r in (self.lines or [])]
        if prev_lines != curr_lines:
            frappe.throw(
                _("Cannot modify lines on a {0} Stage Plan Revision.").format(prev.status),
                frappe.ValidationError,
            )

    def validate_status_transition(self):
        if not self.status:
            self.status = "Draft"
        if self.status in ("Applied", "Rejected"):
            if not is_stage_plan_status_guard(self.name):
                frappe.throw(
                    _(
                        "Stage Plan Revision status '{0}' can only be set by the apply or reject action."
                    ).format(self.status),
                    frappe.ValidationError,
                )
            return
        if self.approved_by or self.approved_on:
            frappe.throw(
                _("Approval attribution is managed by the Stage Plan Revision service."),
                frappe.ValidationError,
            )

    def validate_context_and_authority(self):
        if not self.boq_item:
            frappe.throw(_("BOQ Item is required."), frappe.ValidationError)

        item = frappe.db.get_value(
            "BOQ Item", self.boq_item, ["name", "boq_header", "last_quantity_revision"], as_dict=True
        )
        if not item:
            frappe.throw(_("BOQ Item {0} does not exist.").format(self.boq_item), frappe.DoesNotExistError)

        if self.boq_header and self.boq_header != item.boq_header:
            frappe.throw(_("BOQ Item does not belong to the selected BOQ Header."), frappe.ValidationError)
        self.boq_header = item.boq_header

        header = enforce_stage_plan_authority(self.boq_header, project=self.project or None)
        self.project = header.project

        if not self.plan_effective_date:
            self.plan_effective_date = frappe.utils.nowdate()

        # Populate live target snapshot on Draft creation (preserved across Draft edits so
        # apply_stage_plan_revision can detect stale snapshots if target changes before apply!)
        if self.is_new() or self.status == "Draft":
            resolved = resolve_item_stage_reconciliation(self.boq_item)
            if self.is_new():
                self.target_basis = (
                    "Drawing Revised Qty" if resolved.get("last_scope_revision") else "Current Revised Qty"
                )
                self.target_total_qty = flt(resolved["target_qty"])
                self.previous_allocated_qty = flt(resolved["allocated_qty"])
                if not self.triggering_revision:
                    self.triggering_revision = (
                        resolved.get("last_scope_revision") or item.last_quantity_revision
                    )

    def sync_and_validate_lines(self):
        if not self.lines:
            frappe.throw(
                _("Stage Plan Revision must contain at least one Stage line."), frappe.ValidationError
            )

        prev_doc = None if self.is_new() else self.get_doc_before_save()
        prev_lines_by_stage = {
            (r.boq_item_stage or "").strip(): r
            for r in ((prev_doc.lines or []) if prev_doc else ())
            if (r.boq_item_stage or "").strip()
        }
        status_guarded = is_stage_plan_status_guard(self.name)

        seen_stages = set()
        proposed_total = 0.0
        total_over_plan = 0.0

        for idx, line in enumerate(self.lines, start=1):
            if line.action not in VALID_ACTIONS:
                frappe.throw(
                    _("Row {0}: Invalid Stage Plan Revision action '{1}'.").format(idx, line.action),
                    frappe.ValidationError,
                )
            if flt(line.new_planned_qty) < 0:
                frappe.throw(
                    _("Row {0}: New Planned Qty must be non-negative.").format(idx), frappe.ValidationError
                )

            if line.action == "Mark Omitted":
                line.new_planned_qty = 0.0

            if line.action == "Add New Stage":
                if line.boq_item_stage and not status_guarded:
                    frappe.throw(
                        _("Row {0}: 'Add New Stage' cannot reference an existing BOQ Item Stage.").format(
                            idx
                        ),
                        frappe.ValidationError,
                    )
                line.previous_execution_node = None
                line.previous_planned_qty = 0.0
                line.measured_qty_snapshot = 0.0
                line.certified_qty_snapshot = 0.0
                line.over_plan_qty = 0.0
                proposed_total += flt(line.new_planned_qty)
            else:
                stage_id = (line.boq_item_stage or "").strip()
                if not stage_id:
                    frappe.throw(
                        _("Row {0}: BOQ Item Stage is required for action '{1}'.").format(idx, line.action),
                        frappe.ValidationError,
                    )
                if stage_id in seen_stages:
                    frappe.throw(
                        _("Duplicate BOQ Item Stage '{0}' in Stage Plan Revision lines.").format(stage_id),
                        frappe.ValidationError,
                    )
                seen_stages.add(stage_id)

                stage_row = frappe.db.get_value(
                    "BOQ Item Stage",
                    stage_id,
                    [
                        "boq_item",
                        "stage_code",
                        "stage_name",
                        "execution_node",
                        "planned_qty",
                        "measured_executed_qty",
                        "certified_qty",
                    ],
                    as_dict=True,
                )
                if not stage_row or stage_row.boq_item != self.boq_item:
                    frappe.throw(
                        _("Row {0}: BOQ Item Stage '{1}' does not belong to BOQ Item {2}.").format(
                            idx, stage_id, self.boq_item
                        ),
                        frappe.ValidationError,
                    )
                if not line.stage_code:
                    line.stage_code = stage_row.stage_code
                if not line.stage_name:
                    line.stage_name = stage_row.stage_name
                if self.is_new():
                    line.previous_planned_qty = flt(stage_row.planned_qty)
                    if not (line.previous_execution_node or "").strip():
                        if (
                            stage_row.execution_node
                            and (line.execution_node or "").strip() == stage_row.execution_node
                        ):
                            line.previous_execution_node = stage_row.execution_node
                        else:
                            line.previous_execution_node = None
                    line.measured_qty_snapshot = flt(stage_row.measured_executed_qty)
                    line.certified_qty_snapshot = flt(stage_row.certified_qty)
                elif not status_guarded:
                    prev_line = prev_lines_by_stage.get(stage_id)
                    if prev_line is not None:
                        line.previous_planned_qty = flt(prev_line.previous_planned_qty)
                        line.previous_execution_node = prev_line.previous_execution_node or None
                        line.measured_qty_snapshot = flt(prev_line.measured_qty_snapshot)
                        line.certified_qty_snapshot = flt(prev_line.certified_qty_snapshot)
                    else:
                        line.previous_planned_qty = flt(stage_row.planned_qty)
                        if not (line.previous_execution_node or "").strip():
                            if (
                                stage_row.execution_node
                                and (line.execution_node or "").strip() == stage_row.execution_node
                            ):
                                line.previous_execution_node = stage_row.execution_node
                            else:
                                line.previous_execution_node = None
                        line.measured_qty_snapshot = flt(stage_row.measured_executed_qty)
                        line.certified_qty_snapshot = flt(stage_row.certified_qty)
                if line.action == "Keep" and self.is_new():
                    line.new_planned_qty = flt(line.previous_planned_qty)
                if line.action != "Mark Omitted":
                    proposed_total += flt(line.new_planned_qty)
                eff_new = 0.0 if line.action == "Mark Omitted" else flt(line.new_planned_qty)
                line.over_plan_qty = max(0.0, flt(line.measured_qty_snapshot) - eff_new)
                total_over_plan += flt(line.over_plan_qty)

        self.proposed_allocated_qty = proposed_total
        self.variance_qty = flt(proposed_total) - flt(self.target_total_qty)
        self.over_plan_warning_qty = total_over_plan

    def on_trash(self):
        if self.status in ("Applied", "Rejected"):
            frappe.throw(
                _("{0} Stage Plan Revision {1} cannot be deleted.").format(self.status, self.name),
                frappe.ValidationError,
            )


def on_doctype_update():
    frappe.db.add_index("Stage Plan Revision", ["boq_item", "status"])
    frappe.db.add_index("Stage Plan Revision", ["boq_header", "status"])
