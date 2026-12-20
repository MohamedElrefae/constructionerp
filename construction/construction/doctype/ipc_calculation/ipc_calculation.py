import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, getdate

TERMINAL_STATUSES = frozenset(
    {
        "Commercial Approved",
        "Opening Locked",
        "Rejected",
        "Superseded",
    }
)

SERVER_CONTROLLED_FIELDS = (
    "status",
    "invoicing_status",
    "supersedes_ipc",
    "superseded_by_ipc",
    "contract_certificate",
    "linked_sales_invoice",
    "active_invoice_lock",
    "invoice_link_audit",
    "source_response_hash",
    "evidence_manifest_hash",
    "owner_ipc_document_hash",
    "prepared_by",
    "submitted_by",
    "submitted_on",
    "consultant_recorded_by",
    "consultant_recorded_on",
    "qs_reconciled_by",
    "qs_reconciled_on",
    "commercial_approver",
    "commercial_approval_time",
    "finance_verified_by",
    "finance_verified_on",
    "finance_verification_hash",
    "finance_attested_by",
    "finance_attested_on",
    "finance_attested_snapshot_sha256",
    "finance_attestation_reference",
    "certification_basis",
    "external_certifier_name",
    "external_certifier_role",
    "external_certification_channel",
    "closing_advance_balance_snapshot",
    "closing_initial_retention_balance_snapshot",
    "closing_final_retention_balance_snapshot",
    "closing_balances_snapshotted",
    "applied_adjustment_names_json",
    "approved_snapshot_sha256",
    "deduction_engine_version",
    "deduction_calculation_mode_snapshot",
    "deduction_schedule_hash",
    "deduction_schedule_snapshot",
    "deduction_parity_status",
    "taxable_base_period_snapshot",
    "taxable_base_cum_snapshot",
    "tax_withholding_pct_snapshot",
    "negative_supply_route",
    "negative_supply_carry",
    "deduction_lines",
)

FINANCE_VERIFICATION_STAMP_FIELDS = (
    "finance_verified_by",
    "finance_verified_on",
    "finance_verification_hash",
)


class IPCCalculation(Document):
    def validate(self):
        from construction.services.ipc_service import is_ipc_invoicing_guard, is_ipc_transition_guard

        invoicing_guard_active = is_ipc_invoicing_guard(self.name)
        guard_active = (
            is_ipc_transition_guard(self.name)
            or (self.is_new() and is_ipc_transition_guard("__NEW_IPC__"))
            or invoicing_guard_active
        )

        self._enforce_terminal_immutability(guard_active, invoicing_guard_active=invoicing_guard_active)
        self._enforce_server_controlled_fields(guard_active)
        self._enforce_protected_children(guard_active)
        self._validate_context_and_links()
        self._validate_unique_items()
        self._validate_opening_baseline_invariants()
        self._invalidate_finance_verification_on_draft_edit(guard_active)

    def on_trash(self):
        if self.status in TERMINAL_STATUSES:
            frappe.throw(
                _("Cannot delete IPC Calculation '{0}' in terminal state '{1}'.").format(
                    self.name, self.status
                ),
                frappe.ValidationError,
            )

    def _enforce_terminal_immutability(self, guard_active: bool, *, invoicing_guard_active: bool = False):
        if self.is_new():
            return
        prev = self.get_doc_before_save()
        if not prev:
            return
        if prev.status in TERMINAL_STATUSES:
            if (
                invoicing_guard_active
                and prev.status == "Commercial Approved"
                and self.status == "Commercial Approved"
            ):
                from construction.services.ipc_service import enforce_invoicing_only_update

                enforce_invoicing_only_update(
                    self,
                    prev,
                    child_tables=("items", "financial_summary", "measurement_snapshots", "deduction_lines"),
                )
                return
            # Supersession from Commercial Approved -> Superseded is the only governed commercial transition out.
            if (
                guard_active
                and not invoicing_guard_active
                and prev.status == "Commercial Approved"
                and self.status == "Superseded"
            ):
                from construction.services.ipc_service import enforce_supersession_only_update

                enforce_supersession_only_update(
                    self,
                    prev,
                    child_tables=(
                        "items",
                        "financial_summary",
                        "measurement_snapshots",
                        "deduction_lines",
                        "invoice_link_audit",
                    ),
                    superseded_by_field="superseded_by_ipc",
                )
                return
            frappe.throw(
                _("IPC Calculation '{0}' is frozen in '{1}' state and cannot be modified.").format(
                    self.name, prev.status
                ),
                frappe.ValidationError,
            )

    def _enforce_server_controlled_fields(self, guard_active: bool):
        if guard_active:
            return
        from construction.services.ipc_engine import ZERO, to_decimal
        from construction.services.ipc_service import (
            _finance_stamp_cleared,
            _governed_fieldtype,
            _same_governed_value,
            assert_derived_totals_unchanged,
        )

        currency_snapshot_fields = (
            "closing_advance_balance_snapshot",
            "closing_initial_retention_balance_snapshot",
            "closing_final_retention_balance_snapshot",
        )
        if self.is_new():
            if not self.status:
                self.status = "Draft"
            if self.status != "Draft":
                frappe.throw(
                    _("New IPC Calculations must start in 'Draft' status."),
                    frappe.ValidationError,
                )
            if not self.prepared_by:
                self.prepared_by = frappe.session.user
            for field in (
                "submitted_by",
                "submitted_on",
                "consultant_recorded_by",
                "consultant_recorded_on",
                "qs_reconciled_by",
                "qs_reconciled_on",
                "commercial_approver",
                "commercial_approval_time",
                "finance_verified_by",
                "finance_verified_on",
                "finance_verification_hash",
                "finance_attested_by",
                "finance_attested_on",
                "finance_attested_snapshot_sha256",
                "finance_attestation_reference",
                "certification_basis",
                "external_certifier_name",
                "external_certifier_role",
                "external_certification_channel",
                "applied_adjustment_names_json",
                "approved_snapshot_sha256",
                "supersedes_ipc",
                "superseded_by_ipc",
                "contract_certificate",
                "linked_sales_invoice",
                "active_invoice_lock",
                "invoice_link_audit",
            ):
                if self.get(field):
                    frappe.throw(
                        _("Field '{0}' is server-controlled and cannot be set directly.").format(field),
                        frappe.ValidationError,
                    )
            for field in currency_snapshot_fields:
                if to_decimal(self.get(field) or 0) != ZERO:
                    frappe.throw(
                        _("Field '{0}' is server-controlled and cannot be set directly.").format(field),
                        frappe.ValidationError,
                    )
            if cint(self.get("closing_balances_snapshotted")) != 0:
                frappe.throw(
                    _("Field '{0}' is server-controlled and cannot be set directly.").format(
                        "closing_balances_snapshotted"
                    ),
                    frappe.ValidationError,
                )
            assert_derived_totals_unchanged(self, None)
            return

        prev = self.get_doc_before_save()
        if not prev:
            return
        for field in SERVER_CONTROLLED_FIELDS:
            prev_value = prev.get(field)
            curr_value = self.get(field)
            if field in currency_snapshot_fields:
                changed = to_decimal(prev_value or 0) != to_decimal(curr_value or 0)
            elif field == "closing_balances_snapshotted":
                changed = cint(prev_value) != cint(curr_value)
            elif field in FINANCE_VERIFICATION_STAMP_FIELDS and _finance_stamp_cleared(
                prev_value, curr_value
            ):
                # Clearing a Finance stamp on a Draft edit is a safe invalidation, not a spoof.
                for stamp_field in FINANCE_VERIFICATION_STAMP_FIELDS:
                    setattr(self, stamp_field, None)
                continue
            else:
                changed = not _same_governed_value(
                    prev_value, curr_value, fieldtype=_governed_fieldtype(self, field)
                )
            if changed:
                frappe.throw(
                    _("Field '{0}' can only be updated by governed IPC workflow transitions.").format(field),
                    frappe.ValidationError,
                )
        if cint(prev.is_opening_baseline) != cint(self.is_opening_baseline):
            frappe.throw(
                _("Is Opening Baseline cannot be changed after creation."),
                frappe.ValidationError,
            )
        assert_derived_totals_unchanged(self, prev)

    def _invalidate_finance_verification_on_draft_edit(self, guard_active: bool):
        if guard_active or self.is_new():
            return
        prev = self.get_doc_before_save()
        if not prev:
            return
        from construction.services.ipc_service import invalidate_draft_finance_verification

        invalidate_draft_finance_verification(
            self,
            prev,
            stamp_fields=FINANCE_VERIFICATION_STAMP_FIELDS,
            is_contract_cert=False,
        )

    def _enforce_protected_children(self, guard_active: bool):
        if guard_active or self.is_new():
            return
        prev = self.get_doc_before_save()
        if not prev:
            return
        from construction.services.ipc_service import enforce_protected_child_fields

        enforce_protected_child_fields(self, prev)

    def _validate_context_and_links(self):
        if not self.boq_header:
            frappe.throw(_("BOQ Header is required."), frappe.ValidationError)
        header = frappe.db.get_value("BOQ Header", self.boq_header, ["name", "project"], as_dict=True)
        if not header:
            frappe.throw(
                _("BOQ Header {0} does not exist.").format(self.boq_header), frappe.DoesNotExistError
            )
        if self.project and self.project != header.project:
            frappe.throw(_("BOQ Header does not belong to the selected Project."), frappe.ValidationError)
        self.project = header.project

        if not self.commercial_profile:
            frappe.throw(_("Contract Commercial Profile is required."), frappe.ValidationError)
        profile = frappe.db.get_value(
            "Contract Commercial Profile",
            self.commercial_profile,
            ["name", "boq_header", "company", "customer", "currency"],
            as_dict=True,
        )
        if not profile:
            frappe.throw(
                _("Contract Commercial Profile {0} does not exist.").format(self.commercial_profile),
                frappe.DoesNotExistError,
            )
        if profile.boq_header != self.boq_header:
            frappe.throw(
                _("Contract Commercial Profile must belong to the selected BOQ Header."),
                frappe.ValidationError,
            )
        self.company = profile.company
        self.customer = profile.customer
        self.currency = profile.currency

        if self.ipc_period_start and self.ipc_period_end:
            if getdate(self.ipc_period_end) < getdate(self.ipc_period_start):
                frappe.throw(
                    _("IPC Period End cannot precede IPC Period Start."),
                    frappe.ValidationError,
                )

    def _validate_unique_items(self):
        seen: set[str] = set()
        for row in self.items or ():
            if not row.boq_item:
                frappe.throw(_("Every IPC Calculation Item row must specify a BOQ Item."))
            if row.boq_item in seen:
                frappe.throw(
                    _("Duplicate BOQ Item '{0}' in IPC Calculation Items.").format(row.boq_item),
                    frappe.ValidationError,
                )
            seen.add(row.boq_item)

    def _validate_opening_baseline_invariants(self):
        from construction.services.ipc_engine import ZERO, dec_str, round_currency, to_decimal

        ext_invoiced = to_decimal(self.get("opening_external_invoiced_total") or 0)
        ext_collected = to_decimal(self.get("opening_external_collected_total") or 0)
        ext_ref = (self.get("opening_external_reconciliation_ref") or "").strip()

        if cint(self.is_opening_baseline) == 1:
            if cint(self.sequence_no) != 0:
                frappe.throw(
                    _("Opening Baseline IPC-000 must have sequence_no = 0."),
                    frappe.ValidationError,
                )
            if ext_invoiced < ZERO or ext_collected < ZERO:
                frappe.throw(
                    _("Opening external invoiced and collected totals cannot be negative."),
                    frappe.ValidationError,
                )
            if ext_collected > ext_invoiced:
                frappe.throw(
                    _("Opening external collected total cannot exceed opening external invoiced total."),
                    frappe.ValidationError,
                )
            ext_ar = round_currency(ext_invoiced - ext_collected)
            self.opening_external_invoiced_total = dec_str(round_currency(ext_invoiced))
            self.opening_external_collected_total = dec_str(round_currency(ext_collected))
            self.opening_external_ar_balance = dec_str(ext_ar)
            if (
                (ext_invoiced > ZERO or ext_collected > ZERO)
                and self.status == "Opening Locked"
                and not ext_ref
            ):
                frappe.throw(
                    _("Opening external reconciliation reference is required before locking IPC-000."),
                    frappe.ValidationError,
                )
            self.invoicing_status = "Not Applicable (Opening)"
        else:
            if cint(self.sequence_no) <= 0:
                frappe.throw(
                    _("Regular IPC Calculations must have sequence_no >= 1."),
                    frappe.ValidationError,
                )
            if ext_invoiced != ZERO or ext_collected != ZERO or ext_ref:
                frappe.throw(
                    _("Opening external invoiced/collected baseline fields are only allowed on IPC-000."),
                    frappe.ValidationError,
                )
            self.opening_external_ar_balance = "0"
            if self.invoicing_status == "Not Applicable (Opening)":
                self.invoicing_status = "Pending Invoice"


def on_doctype_update():
    frappe.db.add_unique("IPC Calculation", ["boq_header", "ipc_number"], "uq_ipc_header_number")
    frappe.db.add_unique("IPC Calculation", ["active_invoice_lock"], "uq_ipc_active_invoice_lock")
    frappe.db.add_index("IPC Calculation", ["boq_header", "status"], "idx_ipc_header_status")
    frappe.db.add_index("IPC Calculation", ["boq_header", "sequence_no"], "idx_ipc_header_seq")
    frappe.db.add_index("IPC Calculation", ["project", "invoicing_status"], "idx_ipc_project_invoicing")
