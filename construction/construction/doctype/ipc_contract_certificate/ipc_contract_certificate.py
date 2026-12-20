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
    "supersedes_certificate",
    "superseded_by_certificate",
    "contract_reference",
    "advance_recovery_policy",
    "initial_retention_policy",
    "final_retention_policy",
    "linked_sales_invoice",
    "active_invoice_lock",
    "invoice_link_audit",
    "owner_ipc_document_hash",
    "evidence_manifest_hash",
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


class IPCContractCertificate(Document):
    def validate(self):
        from construction.services.ipc_service import (
            is_contract_cert_invoicing_guard,
            is_contract_cert_transition_guard,
        )

        invoicing_guard_active = is_contract_cert_invoicing_guard(self.name)
        guard_active = (
            is_contract_cert_transition_guard(self.name)
            or (self.is_new() and is_contract_cert_transition_guard("__NEW_CONTRACT_CERT__"))
            or invoicing_guard_active
        )

        self._enforce_terminal_immutability(guard_active, invoicing_guard_active=invoicing_guard_active)
        self._enforce_server_controlled_fields(guard_active)
        self._enforce_protected_children(guard_active)
        self._validate_context_and_members()
        self._validate_opening_baseline_invariants()
        self._invalidate_finance_verification_on_draft_edit(guard_active)

    def on_trash(self):
        if self.status in TERMINAL_STATUSES:
            frappe.throw(
                _("Cannot delete IPC Contract Certificate '{0}' in terminal state '{1}'.").format(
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
                    child_tables=("members", "financial_summary", "deduction_lines"),
                )
                return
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
                    child_tables=("members", "financial_summary", "deduction_lines", "invoice_link_audit"),
                    superseded_by_field="superseded_by_certificate",
                )
                return
            frappe.throw(
                _("IPC Contract Certificate '{0}' is frozen in '{1}' state and cannot be modified.").format(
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
                    _("New IPC Contract Certificates must start in 'Draft' status."),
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
                "supersedes_certificate",
                "superseded_by_certificate",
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
                    _("Field '{0}' can only be updated by governed contract certificate transitions.").format(
                        field
                    ),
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
            is_contract_cert=True,
        )

    def _enforce_protected_children(self, guard_active: bool):
        if guard_active or self.is_new():
            return
        prev = self.get_doc_before_save()
        if not prev:
            return
        from construction.services.ipc_service import enforce_protected_child_fields

        enforce_protected_child_fields(
            self,
            prev,
            item_field="members",
            summary_field="financial_summary",
            item_key="boq_header",
            item_fields=(
                "ipc_calculation",
                "cumulative_net_certified_work",
                "period_net_certified_work",
            ),
            snapshot_field=None,
        )

    def _validate_context_and_members(self):
        from construction.services.ipc_service import validate_contract_financial_policies

        self.contract_reference = (self.get("contract_reference") or "").strip()
        if not self.contract_reference:
            frappe.throw(_("Contract Reference is required."), frappe.ValidationError)

        if not self.lead_boq_header:
            frappe.throw(_("Lead BOQ Header is required."), frappe.ValidationError)
        lead_hdr = frappe.db.get_value("BOQ Header", self.lead_boq_header, ["name", "project"], as_dict=True)
        if not lead_hdr:
            frappe.throw(
                _("BOQ Header {0} does not exist.").format(self.lead_boq_header),
                frappe.DoesNotExistError,
            )
        if self.project and self.project != lead_hdr.project:
            frappe.throw(
                _("Lead BOQ Header does not belong to the selected Project."),
                frappe.ValidationError,
            )
        self.project = lead_hdr.project

        if not self.lead_commercial_profile:
            frappe.throw(_("Lead Commercial Profile is required."), frappe.ValidationError)
        lead_profile = frappe.db.get_value(
            "Contract Commercial Profile",
            self.lead_commercial_profile,
            ["name", "boq_header", "contract_reference", "company", "customer", "currency"],
            as_dict=True,
        )
        if not lead_profile:
            frappe.throw(
                _("Contract Commercial Profile {0} does not exist.").format(self.lead_commercial_profile),
                frappe.DoesNotExistError,
            )
        if lead_profile.boq_header != self.lead_boq_header:
            frappe.throw(
                _("Lead Commercial Profile must belong to Lead BOQ Header."),
                frappe.ValidationError,
            )
        lead_contract_ref = (lead_profile.get("contract_reference") or "").strip() or lead_profile.boq_header
        if lead_contract_ref != self.contract_reference:
            frappe.throw(
                _("Contract Reference '{0}' does not match Lead BOQ Header contract identity '{1}'.").format(
                    self.contract_reference, lead_contract_ref
                ),
                frappe.ValidationError,
            )
        self.company = lead_profile.company
        self.customer = lead_profile.customer
        self.currency = lead_profile.currency

        if self.ipc_period_start and self.ipc_period_end:
            if getdate(self.ipc_period_end) < getdate(self.ipc_period_start):
                frappe.throw(
                    _("IPC Period End cannot precede IPC Period Start."),
                    frappe.ValidationError,
                )

        members = self.members or ()
        if not members:
            frappe.throw(
                _("At least one member BOQ Header IPC Calculation is required."),
                frappe.ValidationError,
            )
        seen_headers: set[str] = set()
        seen_ipcs: set[str] = set()
        member_profiles_by_header: dict[str, str] = {}
        for row in members:
            if not row.boq_header or not row.ipc_calculation:
                frappe.throw(
                    _("Every contract certificate member must specify BOQ Header and IPC Calculation."),
                    frappe.ValidationError,
                )
            if row.boq_header in seen_headers:
                frappe.throw(
                    _("Duplicate BOQ Header '{0}' in contract certificate members.").format(row.boq_header),
                    frappe.ValidationError,
                )
            if row.ipc_calculation in seen_ipcs:
                frappe.throw(
                    _("Duplicate IPC Calculation '{0}' in contract certificate members.").format(
                        row.ipc_calculation
                    ),
                    frappe.ValidationError,
                )
            m_hdr = frappe.db.get_value("BOQ Header", row.boq_header, ["name", "project"], as_dict=True)
            if not m_hdr or m_hdr.project != self.project:
                frappe.throw(
                    _("Member BOQ Header '{0}' does not belong to Project '{1}'.").format(
                        row.boq_header, self.project
                    ),
                    frappe.ValidationError,
                )
            m_prof = frappe.db.get_value(
                "Contract Commercial Profile",
                {"boq_header": row.boq_header},
                ["name", "boq_header", "contract_reference"],
                as_dict=True,
            )
            if not m_prof:
                frappe.throw(
                    _("Contract Commercial Profile is required for BOQ Header '{0}'.").format(row.boq_header),
                    frappe.ValidationError,
                )
            if row.get("commercial_profile") and row.commercial_profile != m_prof.name:
                frappe.throw(
                    _(
                        "Member commercial profile '{0}' does not match BOQ Header '{1}' profile '{2}'."
                    ).format(row.commercial_profile, row.boq_header, m_prof.name),
                    frappe.ValidationError,
                )
            m_contract_ref = (m_prof.get("contract_reference") or "").strip() or m_prof.boq_header
            if m_contract_ref != self.contract_reference:
                frappe.throw(
                    _("BOQ Header '{0}' belongs to contract '{1}', not '{2}'.").format(
                        row.boq_header, m_contract_ref, self.contract_reference
                    ),
                    frappe.ValidationError,
                )
            m_ipc_hdr = frappe.db.get_value("IPC Calculation", row.ipc_calculation, "boq_header")
            if m_ipc_hdr and m_ipc_hdr != row.boq_header:
                frappe.throw(
                    _("IPC Calculation '{0}' belongs to BOQ Header '{1}', not '{2}'.").format(
                        row.ipc_calculation, m_ipc_hdr, row.boq_header
                    ),
                    frappe.ValidationError,
                )
            seen_headers.add(row.boq_header)
            seen_ipcs.add(row.ipc_calculation)
            member_profiles_by_header[row.boq_header] = m_prof.name

        if self.lead_boq_header not in seen_headers:
            frappe.throw(
                _("Lead BOQ Header '{0}' must be included in contract certificate members.").format(
                    self.lead_boq_header
                ),
                frappe.ValidationError,
            )

        validate_contract_financial_policies(
            project=self.project,
            contract_reference=self.contract_reference,
            member_headers=seen_headers,
            member_profiles_by_header=member_profiles_by_header,
            advance_recovery_policy=self.get("advance_recovery_policy"),
            initial_retention_policy=self.get("initial_retention_policy"),
            final_retention_policy=self.get("final_retention_policy"),
        )

    def _validate_opening_baseline_invariants(self):
        if cint(self.is_opening_baseline) == 1:
            if cint(self.sequence_no) != 0:
                frappe.throw(
                    _("Opening Baseline Contract Certificate (IPC-000) must have sequence_no = 0."),
                    frappe.ValidationError,
                )
            self.invoicing_status = "Not Applicable (Opening)"
        else:
            if cint(self.sequence_no) <= 0:
                frappe.throw(
                    _("Regular Contract Certificates must have sequence_no >= 1."),
                    frappe.ValidationError,
                )
            if self.invoicing_status == "Not Applicable (Opening)":
                self.invoicing_status = "Pending Invoice"


def on_doctype_update():
    frappe.db.add_unique(
        "IPC Contract Certificate",
        ["project", "contract_reference", "certificate_number"],
        "uq_ipcc_proj_contract_num",
    )
    frappe.db.add_unique(
        "IPC Contract Certificate",
        ["active_invoice_lock"],
        "uq_ipcc_active_invoice_lock",
    )
    frappe.db.add_index(
        "IPC Contract Certificate",
        ["project", "contract_reference", "status"],
        "idx_ipcc_proj_contract_status",
    )
    frappe.db.add_index(
        "IPC Contract Certificate",
        ["project", "contract_reference", "sequence_no"],
        "idx_ipcc_proj_contract_seq",
    )
