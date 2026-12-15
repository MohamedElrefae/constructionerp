from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime


class ProjectLocationAudit(Document):
    """Append-only identity/label/deactivation history.

    Rows are written by the Project Location controller and service; ordinary
    users only ever read them. Direct edits or deletions are refused so the
    audit trail cannot be rewritten through REST or Desk.
    """

    def before_insert(self):
        if not self.project_location or not self.action:
            frappe.throw(_("Project Location Audit requires a unit and an action."), frappe.ValidationError)
        self.changed_by = self.changed_by or frappe.session.user
        self.changed_on = self.changed_on or now_datetime()

    def validate(self):
        if not self.is_new():
            frappe.throw(_("Project Location Audit rows cannot be modified."), frappe.ValidationError)

    def on_trash(self):
        frappe.throw(_("Project Location Audit rows cannot be deleted."), frappe.ValidationError)


def on_doctype_update():
    # Kept in the audit controller because ``sync_all`` creates DocTypes in
    # alphabetical order; the parent controller runs before this table exists.
    frappe.db.add_index("Project Location Audit", ["project_location", "changed_on"])
