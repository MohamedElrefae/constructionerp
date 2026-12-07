from decimal import Decimal

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, getdate

from construction.services.ipc_engine import (
    VALID_DEDUCTION_MODES,
    VALID_ROUNDING_MODES,
    VALID_VAT_REGIMES,
    VALID_VAT_WITHHOLDING_REGIMES,
    ZERO,
    to_decimal,
)


class ContractCommercialProfile(Document):
    def validate(self):
        self._sync_project_and_company()
        self._validate_approval_state_guard()
        self._validate_configuration_rules()
        self._validate_linked_policies()

    def _sync_project_and_company(self):
        if not self.boq_header:
            frappe.throw(_("BOQ Header is required."), frappe.ValidationError)
        header = frappe.db.get_value("BOQ Header", self.boq_header, ["name", "project"], as_dict=True)
        if not header:
            frappe.throw(
                _("BOQ Header {0} does not exist.").format(self.boq_header), frappe.DoesNotExistError
            )
        self.project = header.project
        self.contract_reference = (self.get("contract_reference") or "").strip() or self.boq_header
        if self.company:
            project_company = frappe.db.get_value("Project", self.project, "company")
            if project_company and project_company != self.company:
                frappe.throw(
                    _("Company '{0}' does not match Project company '{1}'.").format(
                        self.company, project_company
                    ),
                    frappe.ValidationError,
                )
        if self.is_new() and not self.drafted_by:
            self.drafted_by = frappe.session.user

    def _validate_approval_state_guard(self):
        from construction.services.ipc_service import is_profile_transition_guard

        if self.is_new():
            if not self.approval_state:
                self.approval_state = "Draft"
            if self.approval_state != "Draft" and not is_profile_transition_guard(self.name):
                frappe.throw(
                    _(
                        "Contract Commercial Profile must be created in Draft state and activated via workflow."
                    ),
                    frappe.ValidationError,
                )
            return

        prev = self.get_doc_before_save()
        if not prev:
            return
        if prev.approval_state != self.approval_state and not is_profile_transition_guard(self.name):
            frappe.throw(
                _("Approval State changes must go through the governed activation workflow."),
                frappe.ValidationError,
            )
        prev_contract_ref = (prev.get("contract_reference") or "").strip() or prev.boq_header
        if prev_contract_ref != self.contract_reference:
            if prev.approval_state == "Active":
                frappe.throw(
                    _("Contract Reference cannot be changed while Contract Commercial Profile is Active."),
                    frappe.ValidationError,
                )
            if frappe.db.exists("IPC Contract Certificate Member", {"boq_header": self.boq_header}):
                frappe.throw(
                    _(
                        "Contract Reference cannot be changed after '{0}' has been bound to a Contract Certificate."
                    ).format(self.boq_header),
                    frappe.ValidationError,
                )

    def _validate_configuration_rules(self):
        if (self.deduction_mode or "").strip() not in VALID_DEDUCTION_MODES:
            frappe.throw(
                _("Deduction Mode must be one of: {0}.").format(", ".join(sorted(VALID_DEDUCTION_MODES))),
                frappe.ValidationError,
            )
        if (self.deduction_calculation_mode or "Manual Verified Summary") != "Manual Verified Summary":
            frappe.throw(
                _("Financial Deduction Mode is locked to 'Manual Verified Summary' in Phase 2."),
                frappe.ValidationError,
            )
        if cint(self.negative_ipc_invoicing_enabled) != 0:
            frappe.throw(
                _("Negative IPC invoicing remains disabled until Finance confirms FD-06."),
                frappe.ValidationError,
            )
        if (self.rounding_mode or "").strip() not in VALID_ROUNDING_MODES:
            frappe.throw(_("Unsupported Rounding Mode."), frappe.ValidationError)
        if cint(self.rounding_precision) not in (0, 2, 3, 4, 6):
            frappe.throw(
                _("Rounding Precision must be one of 0, 2, 3, 4, or 6."),
                frappe.ValidationError,
            )
        vat_pct = to_decimal(self.vat_rate_pct, label="VAT Rate %")
        if vat_pct < ZERO or vat_pct > Decimal("100"):
            frappe.throw(_("VAT Rate % must be between 0 and 100."), frappe.ValidationError)
        self.vat_regime = (self.get("vat_regime") or "Historical 5% Schedule Tax").strip()
        if self.vat_regime not in VALID_VAT_REGIMES:
            frappe.throw(
                _("VAT Regime must be one of: {0}.").format(", ".join(sorted(VALID_VAT_REGIMES))),
                frappe.ValidationError,
            )
        wht_regime = (self.get("vat_withholding_regime") or "").strip()
        if cint(self.vat_withholding_applies) == 0:
            if wht_regime and wht_regime != "None":
                frappe.throw(
                    _("VAT Withholding Regime must be 'None' when VAT Withholding Applies is unchecked."),
                    frappe.ValidationError,
                )
            self.vat_withholding_regime = "None"
        else:
            if not wht_regime or wht_regime == "None":
                wht_regime = "Full Employer Withholding (100%)"
            if wht_regime not in VALID_VAT_WITHHOLDING_REGIMES or wht_regime == "None":
                frappe.throw(
                    _("Select an active VAT Withholding Regime when VAT Withholding Applies is checked."),
                    frappe.ValidationError,
                )
            self.vat_withholding_regime = wht_regime
        tol = to_decimal(self.rounding_tolerance, label="Rounding Tolerance")
        if tol < ZERO:
            frappe.throw(_("Rounding Tolerance cannot be negative."), frappe.ValidationError)
        if cint(self.unit_count) < 1:
            self.unit_count = 1
        if (
            self.effective_from
            and self.effective_to
            and getdate(self.effective_to) < getdate(self.effective_from)
        ):
            frappe.throw(_("Effective To date cannot precede Effective From date."), frappe.ValidationError)

    def _validate_linked_policies(self):
        init_ref = (self.initial_retention_policy_reference or "").strip()
        final_ref = (self.final_retention_policy_reference or "").strip()
        if init_ref and final_ref and init_ref == final_ref:
            frappe.throw(
                _("Initial Retention and Final Retention must reference separate Retention Policy records."),
                frappe.ValidationError,
            )
        if init_ref:
            init_row = frappe.db.get_value(
                "Retention Policy", init_ref, ["boq_header", "retention_type"], as_dict=True
            )
            if not init_row:
                frappe.throw(_("Initial Retention Policy {0} does not exist.").format(init_ref))
            if init_row.boq_header != self.boq_header:
                frappe.throw(_("Initial Retention Policy must belong to the same BOQ Header."))
            if init_row.retention_type != "Initial Retention":
                frappe.throw(_("Initial Retention Policy Reference must have type 'Initial Retention'."))
        if final_ref:
            final_row = frappe.db.get_value(
                "Retention Policy", final_ref, ["boq_header", "retention_type"], as_dict=True
            )
            if not final_row:
                frappe.throw(_("Final Retention Policy {0} does not exist.").format(final_ref))
            if final_row.boq_header != self.boq_header:
                frappe.throw(_("Final Retention Policy must belong to the same BOQ Header."))
            if final_row.retention_type != "Final Retention":
                frappe.throw(_("Final Retention Policy Reference must have type 'Final Retention'."))
        if self.advance_recovery_policy_reference:
            adv_header = frappe.db.get_value(
                "Advance Recovery Policy", self.advance_recovery_policy_reference, "boq_header"
            )
            if adv_header and adv_header != self.boq_header:
                frappe.throw(_("Advance Recovery Policy must belong to the same BOQ Header."))
        if self.quantity_tolerance_policy:
            tol_header = frappe.db.get_value(
                "Contract Quantity Tolerance Policy", self.quantity_tolerance_policy, "boq_header"
            )
            if tol_header and tol_header != self.boq_header:
                frappe.throw(_("Quantity Tolerance Policy must belong to the same BOQ Header."))
