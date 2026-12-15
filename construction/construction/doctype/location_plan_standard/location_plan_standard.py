from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

from construction.services import location_plan_rules as rules
from construction.services import location_plans as service

FROZEN_WHEN_APPROVED = (
    "project",
    "company",
    "cost_center",
    "boq_header",
    "boq_item",
    "boq_item_stage",
    "uom",
    "standard_qty_per_unit",
    "standard_qty",
    "is_explicit_zero",
    "roster_mode",
    "effective_date",
    "revision_no",
    "approved_by",
    "approved_on",
)


class LocationPlanStandard(Document):
    """One shared model standard per BOQ Item / Stage with frozen approval."""

    def before_insert(self):
        self.status = "Draft"
        self.approved_by = None
        self.approved_on = None
        if not cint(self.revision_no):
            self.revision_no = 1

    def validate(self):
        previous = self.get_doc_before_save()
        self._apply_scope()
        self._validate_standard()
        self._validate_roster()
        self._validate_lifecycle(previous)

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
        item = frappe.db.get_value("BOQ Item", self.boq_item, ["boq_header", "unit"], as_dict=True)
        if not item:
            frappe.throw(_("BOQ Item {0} does not exist.").format(self.boq_item), frappe.DoesNotExistError)
        if item.get("boq_header") != self.boq_header:
            frappe.throw(_("BOQ Item does not belong to the selected BOQ Header."), frappe.ValidationError)
        self.uom = item.get("unit")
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

    def _validate_standard(self):
        try:
            standard = rules.decimal_2dp(
                self.standard_qty_per_unit, "Standard Qty Per Unit", allow_negative=False
            )
        except rules.PlanRuleError as exc:
            raise frappe.ValidationError(_(exc.message)) from exc
        self.standard_qty_per_unit = rules.format_2dp(standard)
        self.standard_qty = rules.to_float(standard)
        self.is_explicit_zero = 1 if standard == rules.ZERO else 0
        if not self.effective_date:
            frappe.throw(_("Effective Date is required."), frappe.ValidationError)
        try:
            self.effective_date = rules.canonical_date(self.effective_date, "Effective Date")
        except rules.PlanRuleError as exc:
            raise frappe.ValidationError(_(exc.message)) from exc
        if (self.roster_mode or "All Active Units") not in rules.ROSTER_MODES:
            frappe.throw(
                _("Roster Mode must be All Active Units or Explicit Roster."), frappe.ValidationError
            )

    def _validate_roster(self):
        if self.roster_mode != "Explicit Roster":
            if self.get("applicable_units"):
                previous = self.get_doc_before_save()
                snapshot_allowed = service.is_governed_lifecycle(
                    service.PLAN_DOCTYPE, self.name, "approve"
                ) or bool(previous and previous.status in ("Approved", "Superseded"))
                if not snapshot_allowed:
                    frappe.throw(
                        _("Remove the explicit roster rows or select Explicit Roster."),
                        frappe.ValidationError,
                    )
                seen = set()
                for index, row in enumerate(self.applicable_units, start=1):
                    name = (row.get("project_location") or "").strip()
                    if not name or name in seen:
                        frappe.throw(
                            _("Roster row {0}: duplicate or missing unit.").format(index),
                            frappe.ValidationError,
                        )
                    seen.add(name)
                    unit = frappe.db.get_value(
                        "Project Location", name, ["project", "boq_header"], as_dict=True
                    )
                    if (
                        not unit
                        or unit.get("project") != self.project
                        or unit.get("boq_header") != self.boq_header
                    ):
                        frappe.throw(
                            _("Roster row {0}: the unit belongs to another project or BOQ Header.").format(
                                index
                            ),
                            frappe.ValidationError,
                        )
            return
        if not self.get("applicable_units"):
            frappe.throw(_("An Explicit Roster must include at least one unit."), frappe.ValidationError)
        seen = set()
        included = 0
        for index, row in enumerate(self.applicable_units, start=1):
            name = (row.get("project_location") or "").strip()
            if not name:
                frappe.throw(
                    _("Roster row {0}: Project Location is required.").format(index),
                    frappe.ValidationError,
                )
            if name in seen:
                frappe.throw(
                    _("Roster row {0}: duplicate unit {1}.").format(index, name),
                    frappe.ValidationError,
                )
            seen.add(name)
            unit = frappe.db.get_value("Project Location", name, ["project", "boq_header"], as_dict=True)
            if not unit or unit.get("project") != self.project or unit.get("boq_header") != self.boq_header:
                frappe.throw(
                    _("Roster row {0}: the unit belongs to another project or BOQ Header.").format(index),
                    frappe.ValidationError,
                )
            included += 1 if cint(row.get("included")) else 0
        if not included:
            frappe.throw(_("An Explicit Roster must include at least one unit."), frappe.ValidationError)

    def _validate_lifecycle(self, previous):
        requested = self.status or "Draft"
        if requested not in rules.PLAN_STATUSES:
            frappe.throw(_("Invalid Location Plan Standard status."), frappe.ValidationError)
        if self.is_new():
            if requested != "Draft":
                frappe.throw(
                    _("Create the plan as Draft and approve it through the governed action."),
                    frappe.ValidationError,
                )
            return
        if previous is None:
            return
        if requested != previous.status and not service.is_governed_lifecycle(
            service.PLAN_DOCTYPE, self.name, "approve"
        ):
            if not (
                requested == "Superseded"
                and service.is_governed_lifecycle(service.PLAN_DOCTYPE, self.name, "supersede")
            ):
                frappe.throw(
                    _("Location Plan Standard status is managed by the governed approval service."),
                    frappe.ValidationError,
                )
        if previous.status in ("Approved", "Superseded"):
            for fieldname in FROZEN_WHEN_APPROVED:
                before, after = previous.get(fieldname), self.get(fieldname)
                if isinstance(before, float) or isinstance(after, float):
                    changed = abs(float(before or 0) - float(after or 0)) > 0.000001
                else:
                    changed = str(before or "") != str(after or "")
                if changed and not (
                    fieldname == "status"
                    and service.is_governed_lifecycle(service.PLAN_DOCTYPE, self.name, "supersede")
                ):
                    frappe.throw(
                        _("Approved Location Plan Standards are immutable. Revise to a new Draft."),
                        frappe.ValidationError,
                    )
            prev_rows = [
                ((row.get("project_location") or ""), int(row.get("included") or 0))
                for row in previous.get("applicable_units") or []
            ]
            curr_rows = [
                ((row.get("project_location") or ""), int(row.get("included") or 0))
                for row in self.get("applicable_units") or []
            ]
            if prev_rows != curr_rows:
                frappe.throw(
                    _("Approved Location Plan Standards are immutable. Revise to a new Draft."),
                    frappe.ValidationError,
                )

    def on_trash(self):
        if self.status != "Draft":
            frappe.throw(
                _("Only a Draft Location Plan Standard can be deleted; approved history is immutable."),
                frappe.ValidationError,
            )

    def before_rename(self, old, new, merge=False):
        frappe.throw(
            _("Location Plan Standard identifiers are immutable. Create a new revision instead."),
            frappe.ValidationError,
        )


def on_doctype_update():
    # Only this DocType's table is guaranteed to exist here (``sync_all`` imports
    # DocTypes alphabetically). Child-table indexes live in their own controller.
    frappe.db.add_index("Location Plan Standard", ["boq_item", "boq_item_stage", "status"])
    frappe.db.add_index("Location Plan Standard", ["boq_header", "status"])
