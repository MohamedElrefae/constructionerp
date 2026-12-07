import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint


class ConstructionSettings(Document):
    def validate(self):
        self._guard_progress_ledger_flag_transition()
        self._guard_ipc_certification_flag_transition()

    def _guard_ipc_certification_flag_transition(self):
        if cint(self.get("enable_ipc_certification")) and not cint(
            self.get("enable_progress_measurement_ledger")
        ):
            frappe.throw(
                _("Enable Progress Measurement Ledger must be enabled before activating IPC Certification."),
                frappe.ValidationError,
            )

    def _guard_progress_ledger_flag_transition(self):
        from construction.services.progress_measurement import (
            enforce_maintenance_authority,
            is_pm_activation_guard,
            ledger_has_accepted_postings,
            reconcile_and_create_opening_measurements,
        )

        prev_enabled = cint(
            frappe.db.get_single_value("Construction Settings", "enable_progress_measurement_ledger") or 0
        )
        new_enabled = cint(self.get("enable_progress_measurement_ledger"))

        if prev_enabled and not new_enabled:
            if ledger_has_accepted_postings():
                frappe.throw(
                    _(
                        "Cannot disable Progress Measurement Ledger while accepted postings exist. Reconcile accepted evidence and cached totals before changing ledger mode."
                    ),
                    frappe.ValidationError,
                )
            return

        if not prev_enabled and new_enabled and not is_pm_activation_guard():
            # Route every enable transition through the exact same atomic site-wide cutover
            enforce_maintenance_authority(boq_header=None, site_wide_only=True)
            reconcile_and_create_opening_measurements(boq_header=None, strict=True)
