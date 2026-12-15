from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, get_datetime, now_datetime

from construction.services import project_location_access as access
from construction.services import project_location_rules as rules
from construction.services import project_locations as service
from construction.services.boq_transactions import current_boq_sql

LABEL_FIELDS = ("title_en", "title_ar", "actual_villa_no", "plot_no", "zone")
IDENTITY_FIELDS = ("boq_header", "location_code")
GOVERNANCE_FIELDS = (
    "last_identity_change_by",
    "last_identity_change_on",
    "last_identity_change_reason",
)
DEACTIVATION_FIELDS = ("deactivated_by", "deactivated_on", "deactivation_reason")


class ProjectLocation(Document):
    """Immutable unit identity with governed corrections and safe deactivation."""

    def before_insert(self):
        service.assert_unique_index_installed()
        # Also enforced in validate; checking here closes the
        # ``flags.ignore_validate`` path to a direct roster insert.
        if not service.is_governed_roster_insert(self.project, self.boq_header):
            frappe_throw(
                _(
                    "Units can only be created through a confirmed roster preview. "
                    "Take a preview and confirm it instead of inserting directly."
                )
            )

    def validate(self):
        previous = self.get_doc_before_save()
        # Locks (and current reads) come first so every later fact is read from
        # the locked, current rows rather than the transaction's older snapshot.
        locked = self._lock_and_check_current(previous)
        self._apply_derived_scope(locked)
        self._validate_labels()
        self._validate_status_transition(previous)
        identity_changed = self._validate_identity_change(previous)
        self.normalized_location_code = rules.normalize_location_code(self.location_code)
        if self.is_new() or identity_changed:
            service.assert_code_available(
                self.project,
                self.normalized_location_code,
                exclude=None if self.is_new() else self.name,
            )
        if self.is_new():
            self._assert_creation_enabled(locked)
        self._protect_governed_fields(previous)
        self._stamp_changes(previous)

    def _lock_and_check_current(self, previous):
        """Lock the affected rows and return their current committed facts.

        On an existing document Frappe's ``check_if_latest`` has already taken
        the row lock; locking the project first here would invert the canonical
        order and risk a deadlock with a roster batch. For a new document the
        project lock is taken first, then the header.
        """
        if self.is_new():
            project = self._lock_project()
            header = self._lock_header()
            return {"project": project, "header": header}
        current = self._lock_location_row()
        if not current:
            frappe_throw(_("Project Location {0} no longer exists.").format(self.name))
        if current.get("project") != self.project:
            frappe_throw(_("A Project Location can never move to another Project."))
        if previous is not None and get_datetime(current.get("modified")) != get_datetime(
            previous.get("modified")
        ):
            frappe_throw(_("This unit changed while you were editing it. Reload and retry the operation."))
        site_flag = service._lock_site_flag()
        header = self._lock_header()
        service.assert_roster_writable(self.project, {self.boq_header: header}, site_flag)
        return {"project": None, "header": header, "current": current}

    def _apply_derived_scope(self, locked):
        if not self.project:
            frappe_throw(_("Project is required."))
        if locked.get("project") is not None:
            project = locked["project"]
        else:
            project = frappe.db.get_value("Project", self.project, ["company", "cost_center"], as_dict=True)
        if not project:
            frappe_throw(_("Project {0} does not exist.").format(self.project), frappe.DoesNotExistError)
        self.company = project.get("company")
        self.cost_center = project.get("cost_center")
        if not self.boq_header:
            frappe_throw(_("BOQ Header is required."))
        header = locked.get("header")
        if not header:
            frappe_throw(
                _("BOQ Header {0} does not exist.").format(self.boq_header), frappe.DoesNotExistError
            )
        if header.get("project") != self.project:
            frappe_throw(_("BOQ Header does not belong to the selected Project."))

    def _validate_labels(self):
        self.location_code = _clean(self.location_code, "Location Code", required=True)
        self.title_en = _clean(self.title_en, "Title En", required=True)
        self.title_ar = _clean(self.title_ar, "Title Ar", required=True)
        self.actual_villa_no = _clean(self.actual_villa_no, "Actual Villa No")
        self.plot_no = _clean(self.plot_no, "Plot No")
        self.zone = _clean(self.zone, "Zone")
        try:
            rules.validate_effective_window(self.effective_from or "", self.effective_to or "")
        except rules.LocationRuleError as exc:
            frappe_throw(_(exc.message))

    def _validate_status_transition(self, previous):
        status = self.status or "Active"
        if status not in rules.LOCATION_STATUSES:
            frappe_throw(_("Status must be Active or Inactive."))
        if self.is_new():
            if status != "Active":
                frappe_throw(_("New units must be Active; create then deactivate to keep an audit trail."))
        elif previous and previous.status == "Inactive" and status == "Active":
            frappe_throw(
                _("A deactivated unit cannot be reactivated. Create a distinct replacement identity.")
            )
        elif previous and previous.status == "Active" and status == "Inactive":
            # Deactivation is a governed action: it requires the audit reason
            # and writes the Deactivated history row through the service.
            if not service.is_governed_deactivation():
                frappe_throw(
                    _(
                        "Deactivate the unit through the governed deactivation action so an audit "
                        "reason and history are recorded."
                    )
                )
            if not str(self.deactivation_reason or "").strip():
                frappe_throw(_("A deactivation reason is required."))
        self.status = status

    def _validate_identity_change(self, previous) -> bool:
        if self.is_new() or previous is None:
            return True
        if self.project != previous.project:
            frappe_throw(_("A Project Location can never move to another Project."))
        identity_changed = (
            self.location_code != previous.location_code or self.boq_header != previous.boq_header
        )
        if not identity_changed:
            return False
        if not service.is_governed_identity_change():
            frappe_throw(
                _("Unit identity can only change through the governed correction action before first use.")
            )
        if cint(previous.is_referenced) or service.derive_reference_status(self.name, locking=True):
            frappe_throw(
                _("A referenced unit cannot change identity. Create a distinct replacement identity.")
            )
        return True

    def _lock_project(self) -> dict:
        rows = current_boq_sql(
            "SELECT `name`, `company`, `cost_center` FROM `tabProject` WHERE `name` = %s FOR UPDATE",
            (self.project,),
            as_dict=True,
        )
        if not rows:
            frappe_throw(_("Project {0} does not exist.").format(self.project), frappe.DoesNotExistError)
        return dict(rows[0])

    def _assert_creation_enabled(self, locked):
        header = locked.get("header") or {}
        if header.get("project") != self.project:
            frappe_throw(_("BOQ Header does not belong to the selected Project."))
        # A direct insert must never bypass the preview: roster rows are only
        # created by a confirmed, locked, expected-count-validated batch.
        if not service.is_governed_roster_insert(self.project, self.boq_header):
            frappe_throw(
                _(
                    "Units can only be created through a confirmed roster preview. "
                    "Take a preview and confirm it instead of inserting directly."
                )
            )
        if not cint(header.get("physical_unit_roster_enabled")):
            frappe_throw(
                _(
                    "Project Locations are disabled for this BOQ Header. Enable the site flag and "
                    "the unit roster switch before creating units."
                )
            )
        state = service.resolve_location_operating_state(self.project, self.boq_header)
        if state["state"] != "enabled":
            frappe_throw(
                _("Project Locations are not enabled for this BOQ Header. Roster writes are blocked.")
            )
        if not access.resolve_location_access(self.project, self.boq_header, "write")["allowed"]:
            raise frappe.PermissionError(_("Not permitted to set up units for this BOQ Header."))

    def _lock_location_row(self) -> dict | None:
        rows = current_boq_sql(
            "SELECT `name`, `project`, `modified`, `status`, `is_referenced`, "
            "`boq_header`, `location_code` FROM `tabProject Location` "
            "WHERE `name` = %s FOR UPDATE",
            (self.name,),
            as_dict=True,
        )
        return dict(rows[0]) if rows else None

    def _lock_header(self) -> dict:
        rows = current_boq_sql(
            "SELECT `name`, `project`, `physical_unit_roster_enabled`, "
            "`expected_physical_unit_count` FROM `tabBOQ Header` "
            "WHERE `name` = %s FOR UPDATE WAIT 5",
            (self.boq_header,),
            as_dict=True,
        )
        if not rows:
            frappe_throw(
                _("BOQ Header {0} does not exist.").format(self.boq_header),
                frappe.DoesNotExistError,
            )
        return dict(rows[0])

    def _protect_governed_fields(self, previous):
        if self.is_new():
            self.is_referenced = 0
            self.identity_version = 1
            for field in GOVERNANCE_FIELDS + DEACTIVATION_FIELDS:
                self.set(field, None)
            return
        if previous is None:
            return
        if not service.is_governed_reference_update(self.name):
            self.is_referenced = cint(previous.is_referenced)
        if not service.is_governed_identity_change():
            self.identity_version = previous.identity_version
            for field in GOVERNANCE_FIELDS:
                self.set(field, previous.get(field))
        if self.status == "Inactive":
            if previous.status != "Inactive":
                self.deactivated_by = frappe.session.user
                self.deactivated_on = now_datetime()
            else:
                # Freeze the recorded deactivation identity; a later save must
                # not rewrite who/when/why the unit was deactivated.
                for field in DEACTIVATION_FIELDS:
                    self.set(field, previous.get(field))
        else:
            for field in DEACTIVATION_FIELDS:
                self.set(field, None if previous.status != "Inactive" else previous.get(field))

    def _stamp_changes(self, previous):
        if previous is None:
            return
        labels_changed = any((self.get(field) or "") != (previous.get(field) or "") for field in LABEL_FIELDS)
        if labels_changed:
            self.last_label_change_by = frappe.session.user
            self.last_label_change_on = now_datetime()
            self.flags.fd21_label_changed = True
        else:
            self.last_label_change_by = previous.get("last_label_change_by")
            self.last_label_change_on = previous.get("last_label_change_on")

    def after_insert(self):
        service.write_audit_row(
            project_location=self.name,
            project=self.project,
            boq_header=self.boq_header,
            action="Created",
            fieldname="location_code",
            old_value="",
            new_value=self.location_code,
            reason=self.flags.get("fd21_audit_reason") or _("Roster setup"),
        )

    def on_update(self):
        previous = self.get_doc_before_save()
        if previous is None:
            return
        # Defence in depth for callers that set ``flags.ignore_validate``:
        # identity and deactivation changes still need their governed context.
        identity_changed = self.project != previous.project or any(
            (self.get(field) or "") != (previous.get(field) or "") for field in IDENTITY_FIELDS
        )
        if identity_changed and not service.is_governed_identity_change():
            frappe_throw(
                _("Unit identity can only change through the governed correction action before first use.")
            )
        if (
            previous.status == "Active"
            and self.status == "Inactive"
            and not service.is_governed_deactivation()
        ):
            frappe_throw(
                _(
                    "Deactivate the unit through the governed deactivation action so an audit "
                    "reason and history are recorded."
                )
            )
        reason = self.flags.get("fd21_audit_reason") or ""
        for field in IDENTITY_FIELDS:
            before, after = previous.get(field) or "", self.get(field) or ""
            if before != after:
                service.write_audit_row(
                    project_location=self.name,
                    project=self.project,
                    boq_header=self.boq_header,
                    action="Identity Corrected",
                    fieldname=field,
                    old_value=before,
                    new_value=after,
                    reason=reason,
                )
        for field in LABEL_FIELDS:
            before, after = previous.get(field) or "", self.get(field) or ""
            if before != after:
                service.write_audit_row(
                    project_location=self.name,
                    project=self.project,
                    boq_header=self.boq_header,
                    action="Label Updated",
                    fieldname=field,
                    old_value=before,
                    new_value=after,
                    reason=reason,
                )
        if previous.status != self.status and self.status == "Inactive":
            service.write_audit_row(
                project_location=self.name,
                project=self.project,
                boq_header=self.boq_header,
                action="Deactivated",
                fieldname="status",
                old_value=previous.status or "",
                new_value=self.status,
                reason=reason or (self.deactivation_reason or ""),
            )

    def before_rename(self, old, new, merge=False):
        frappe.throw(_("Project Location IDs are immutable. Create a distinct replacement identity instead."))

    def on_trash(self):
        # The delete flow already holds this row with NOWAIT; lock the header
        # next (canonical order) and re-read references so a measurement
        # accepted after the document was loaded still blocks deletion.
        current = service.lock_location_row_for_delete(self.name)
        site_flag = service._lock_site_flag()
        header = self._lock_header()
        service.assert_roster_writable(self.project, {self.boq_header: header}, site_flag)
        if cint(current.get("is_referenced")) or service.derive_reference_status(self.name, locking=True):
            frappe_throw(_("A referenced unit cannot be deleted. Deactivate it instead to preserve history."))


def _clean(value, field, required=False):
    try:
        return rules.clean_text(value, field=field, required=required)
    except rules.LocationRuleError as exc:
        raise frappe.ValidationError(_(exc.message)) from exc


def frappe_throw(message, exc=None):
    raise (exc or frappe.ValidationError)(message)


def on_doctype_update():
    # Only this DocType's table is guaranteed to exist here: ``sync_all``
    # imports DocTypes in alphabetical order, so ``Project Location Audit`` is
    # created after this hook runs. Its index lives in its own controller.
    frappe.db.add_unique(
        "Project Location",
        ["project", "normalized_location_code"],
        constraint_name=service.UNIQUE_CONSTRAINT,
    )
    frappe.db.add_index("Project Location", ["project", "boq_header"])
    frappe.db.add_index("Project Location", ["boq_header", "status"])
