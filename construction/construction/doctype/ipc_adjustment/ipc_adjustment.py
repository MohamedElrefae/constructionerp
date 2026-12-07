import frappe
from frappe import _
from frappe.model.document import Document

TERMINAL_STATUSES = frozenset({"Approved", "Rejected"})

SERVER_CONTROLLED_FIELDS = (
    "status",
    "boq_header",
    "project",
    "company",
    "customer",
    "currency",
    "contract_reference",
    "supporting_evidence_hash",
    "rejection_reason",
    "prior_approved_gross",
    "adjusted_gross",
    "gross_variance",
    "prior_approved_net_payable",
    "variance",
    "prior_approved_values_json",
    "adjusted_values_json",
    "replacement_ipc_calculation",
    "replacement_contract_certificate",
    "linked_sales_invoice_or_credit_note",
    "prepared_by",
    "finance_verified_by",
    "finance_verified_on",
    "finance_verified_snapshot_sha256",
    "commercial_approver",
    "commercial_approval_time",
    "approved_snapshot_sha256",
)


class IPCAdjustment(Document):
    def validate(self):
        from construction.services.ipc_adjustment_service import (
            is_ipc_adjustment_transition_guard,
            sync_ipc_adjustment_doc_on_validate,
        )

        was_new = self.is_new()
        prev_doc = None if was_new else self.get_doc_before_save()
        guard_active = is_ipc_adjustment_transition_guard(self.name) or (
            was_new and is_ipc_adjustment_transition_guard("__NEW_IPC_ADJUSTMENT__")
        )
        self._enforce_terminal_immutability()
        self._enforce_server_controlled_fields(guard_active)
        self._validate_target_and_context()
        self._validate_unique_items()
        if not guard_active:
            sync_ipc_adjustment_doc_on_validate(self, is_new=was_new, prev_doc=prev_doc)

    def on_trash(self):
        if self.status in TERMINAL_STATUSES:
            frappe.throw(
                _("Cannot delete IPC Adjustment '{0}' in terminal state '{1}'.").format(
                    self.name, self.status
                ),
                frappe.ValidationError,
            )

    def _enforce_terminal_immutability(self):
        if self.is_new():
            return
        prev = self.get_doc_before_save()
        if prev and prev.status in TERMINAL_STATUSES:
            frappe.throw(
                _("IPC Adjustment '{0}' is frozen in '{1}' state and cannot be modified.").format(
                    self.name, prev.status
                ),
                frappe.ValidationError,
            )

    def _enforce_server_controlled_fields(self, guard_active: bool):
        if guard_active:
            return
        from construction.services.ipc_engine import ZERO, to_decimal

        currency_fields = (
            "prior_approved_gross",
            "adjusted_gross",
            "gross_variance",
            "prior_approved_net_payable",
            "variance",
        )
        if self.is_new():
            if not self.status:
                self.status = "Draft"
            if self.status != "Draft":
                frappe.throw(
                    _("New IPC Adjustments must start in 'Draft' status."),
                    frappe.ValidationError,
                )
            if not self.prepared_by:
                self.prepared_by = frappe.session.user
            for field in (
                "supporting_evidence_hash",
                "rejection_reason",
                "prior_approved_values_json",
                "adjusted_values_json",
                "replacement_ipc_calculation",
                "replacement_contract_certificate",
                "linked_sales_invoice_or_credit_note",
                "finance_verified_by",
                "finance_verified_on",
                "finance_verified_snapshot_sha256",
                "commercial_approver",
                "commercial_approval_time",
                "approved_snapshot_sha256",
            ):
                if self.get(field):
                    frappe.throw(
                        _("Field '{0}' is server-controlled and cannot be set directly.").format(field),
                        frappe.ValidationError,
                    )
            for field in currency_fields:
                if to_decimal(self.get(field) or 0) != ZERO:
                    frappe.throw(
                        _("Field '{0}' is server-controlled and cannot be set directly.").format(field),
                        frappe.ValidationError,
                    )
            return

        prev = self.get_doc_before_save()
        if not prev:
            return
        for field in SERVER_CONTROLLED_FIELDS:
            if field in currency_fields:
                changed = to_decimal(prev.get(field) or 0) != to_decimal(self.get(field) or 0)
            else:
                changed = (prev.get(field) or "") != (self.get(field) or "")
            if changed:
                frappe.throw(
                    _("Field '{0}' can only be updated by governed IPC Adjustment workflows.").format(field),
                    frappe.ValidationError,
                )

    def _validate_target_and_context(self):
        if not (self.get("reason") or "").strip():
            frappe.throw(_("Adjustment Reason is required."), frappe.ValidationError)

        src_type = (self.get("source_certificate_type") or "").strip()
        if src_type not in ("IPC Calculation", "IPC Contract Certificate"):
            frappe.throw(
                _("Source Certificate Type must be 'IPC Calculation' or 'IPC Contract Certificate'."),
                frappe.ValidationError,
            )
        if src_type == "IPC Calculation":
            if not self.get("original_ipc_calculation"):
                frappe.throw(_("Original IPC Calculation is required."), frappe.ValidationError)
            if self.get("original_contract_certificate"):
                frappe.throw(
                    _("Leave Original Contract Certificate blank for standalone IPC adjustments."),
                    frappe.ValidationError,
                )
            target = frappe.db.get_value(
                "IPC Calculation",
                self.original_ipc_calculation,
                ["boq_header", "project", "company", "customer", "currency", "commercial_profile"],
                as_dict=True,
            )
            if not target:
                frappe.throw(
                    _("IPC Calculation '{0}' does not exist.").format(self.original_ipc_calculation),
                    frappe.DoesNotExistError,
                )
            self.boq_header = target.boq_header
            self.project = target.project
            self.company = target.company
            self.customer = target.customer
            self.currency = target.currency
            prof_ref = (
                frappe.db.get_value(
                    "Contract Commercial Profile", target.commercial_profile, "contract_reference"
                )
                if target.commercial_profile
                else ""
            )
            self.contract_reference = (prof_ref or "").strip() or target.boq_header
        else:
            if not self.get("original_contract_certificate"):
                frappe.throw(_("Original Contract Certificate is required."), frappe.ValidationError)
            if self.get("original_ipc_calculation"):
                frappe.throw(
                    _("Leave Original IPC Calculation blank for Contract Certificate adjustments."),
                    frappe.ValidationError,
                )
            target = frappe.db.get_value(
                "IPC Contract Certificate",
                self.original_contract_certificate,
                ["lead_boq_header", "project", "company", "customer", "currency", "contract_reference"],
                as_dict=True,
            )
            if not target:
                frappe.throw(
                    _("IPC Contract Certificate '{0}' does not exist.").format(
                        self.original_contract_certificate
                    ),
                    frappe.DoesNotExistError,
                )
            self.boq_header = target.lead_boq_header
            self.project = target.project
            self.company = target.company
            self.customer = target.customer
            self.currency = target.currency
            self.contract_reference = target.contract_reference

    def _validate_unique_items(self):
        seen: set[str] = set()
        for row in self.get("affected_boq_items") or ():
            if not row.boq_item:
                frappe.throw(_("Every IPC Adjustment Item must specify a BOQ Item."), frappe.ValidationError)
            if row.boq_item in seen:
                frappe.throw(
                    _("Duplicate BOQ Item '{0}' in IPC Adjustment.").format(row.boq_item),
                    frappe.ValidationError,
                )
            seen.add(row.boq_item)


def on_doctype_update():
    frappe.db.add_index("IPC Adjustment", ["boq_header", "status"], "idx_ipca_header_status")
    frappe.db.add_index("IPC Adjustment", ["original_ipc_calculation"], "idx_ipca_orig_ipc")
    frappe.db.add_index("IPC Adjustment", ["original_contract_certificate"], "idx_ipca_orig_cert")
