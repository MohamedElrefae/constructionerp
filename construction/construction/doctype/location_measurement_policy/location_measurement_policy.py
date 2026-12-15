from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

from construction.services import location_measurement_policy as service
from construction.services import location_measurement_rules as rules
from construction.services import project_locations as locations

FROZEN_WHEN_GOVERNED = (
    "project",
    "company",
    "cost_center",
    "boq_header",
    "boq_item",
    "boq_item_stage",
    "measurement_mode",
    "effective_date",
    "policy_version",
    "cutover_reconciliation_ref",
    "proposed_by",
    "approved_by",
    "approved_on",
)


class LocationMeasurementPolicy(Document):
    """Governed measurement scope policy with direct-write lifecycle safety."""

    def before_insert(self):
        if not service.is_governed_policy_lifecycle("create"):
            self.status = "Draft"
            self.proposed_by = frappe.session.user
            self.approved_by = None
            self.approved_on = None
            if self.project and self.boq_header and self.boq_item:
                rows = service._read_policies(
                    self.boq_header,
                    self.boq_item,
                    self.boq_item_stage,
                    locking=False,
                )
                self.policy_version = service._next_policy_version(rows)
        if not cint(self.policy_version):
            self.policy_version = 1

    def validate(self):
        previous = self.get_doc_before_save()
        governed = (
            service.is_governed_policy_lifecycle("create")
            or service.is_governed_policy_lifecycle("approve", self.name)
            or service.is_governed_policy_lifecycle("supersede", self.name)
            or service.is_governed_policy_lifecycle("withdraw", self.name)
        )
        # The governed service already validated scope/state with current
        # locking reads; ordinary Desk/REST saves must pass the full non-locking
        # validation path below.
        if not governed:
            self._apply_scope()
        self._validate_fields()
        self._validate_lifecycle(previous)
        if not governed and (self.is_new() or (previous and previous.status == "Draft")):
            locations.assert_new_location_work_allowed(
                self.project, self.boq_header, self.boq_item, self.boq_item_stage or None
            )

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
        self.boq_item_stage = str(self.boq_item_stage or "").strip() or None
        self.measurement_mode = str(self.measurement_mode or "").strip() if self.measurement_mode else ""
        service.validate_policy_scope(
            self.project,
            self.boq_header,
            self.boq_item,
            self.boq_item_stage,
            self.measurement_mode,
        )

    def _validate_fields(self):
        mode = (self.measurement_mode or "").strip()
        if mode not in rules.MEASUREMENT_MODES:
            frappe.throw(
                _("Measurement Mode must be Location Based, Aggregate or Evidence Only."),
                frappe.ValidationError,
            )
        self.effective_date = service._canonical_date(self.effective_date)
        self.cutover_reconciliation_ref = str(self.cutover_reconciliation_ref or "").strip() or None

    def _validate_lifecycle(self, previous):
        requested = self.status or "Draft"
        if requested not in rules.POLICY_STATUSES:
            frappe.throw(_("Invalid Location Measurement Policy status."), frappe.ValidationError)
        if self.is_new():
            if requested != "Draft" and not service.is_governed_policy_lifecycle("create"):
                frappe.throw(
                    _("Create the policy as Draft and approve it through the governed action."),
                    frappe.ValidationError,
                )
            if requested != "Draft":
                frappe.throw(
                    _("Create the policy as Draft and approve it through the governed action."),
                    frappe.ValidationError,
                )
            return
        if previous is None:
            return
        if requested != previous.status:
            allowed = (
                service.is_governed_policy_lifecycle("approve", self.name)
                and previous.status == "Draft"
                and requested == "Active"
            ) or (
                (
                    service.is_governed_policy_lifecycle("supersede", self.name)
                    or service.is_governed_policy_lifecycle("withdraw", self.name)
                )
                and previous.status == "Active"
                and requested == "Superseded"
            )
            if not allowed:
                frappe.throw(
                    _(
                        "Location Measurement Policy status is managed by the governed approval and withdrawal actions."
                    ),
                    frappe.ValidationError,
                )
        if previous.status in ("Active", "Superseded"):
            for fieldname in FROZEN_WHEN_GOVERNED:
                before, after = previous.get(fieldname), self.get(fieldname)
                if isinstance(before, float) or isinstance(after, float):
                    changed = abs(float(before or 0) - float(after or 0)) > 0.000001
                else:
                    changed = str(before or "") != str(after or "")
                if changed and not (
                    fieldname in ("approved_by", "approved_on")
                    and service.is_governed_policy_lifecycle("approve", self.name)
                    and previous.status == "Draft"
                ):
                    frappe.throw(
                        _("An Active or Superseded Location Measurement Policy is immutable history."),
                        frappe.ValidationError,
                    )
        if previous.status == "Draft" and not service.is_governed_policy_lifecycle("approve", self.name):
            for fieldname in ("proposed_by", "policy_version"):
                if str(previous.get(fieldname) or "") != str(self.get(fieldname) or ""):
                    frappe.throw(
                        _("Policy governance fields are managed by the Location Measurement Policy service."),
                        frappe.ValidationError,
                    )
        if (
            previous.status == "Active"
            and requested == "Active"
            and not (service.is_governed_policy_lifecycle("approve", self.name))
        ):
            for fieldname in FROZEN_WHEN_GOVERNED:
                before, after = previous.get(fieldname), self.get(fieldname)
                if str(before or "") != str(after or ""):
                    frappe.throw(
                        _("An Active Location Measurement Policy is immutable history."),
                        frappe.ValidationError,
                    )

    def on_trash(self):
        if self.status != "Draft":
            frappe.throw(
                _("Only a Draft Location Measurement Policy can be deleted; approved history is immutable."),
                frappe.ValidationError,
            )

    def before_rename(self, old, new, merge=False):
        frappe.throw(
            _("Location Measurement Policy identifiers are immutable. Create a new revision instead."),
            frappe.ValidationError,
        )


def on_doctype_update():
    frappe.db.add_index("Location Measurement Policy", ["boq_header", "boq_item", "boq_item_stage", "status"])
    frappe.db.add_index("Location Measurement Policy", ["boq_header", "status"])
