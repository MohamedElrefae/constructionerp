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
        self._reconcile_deduction_rule_presence()
        self._validate_configuration_rules()
        self._validate_linked_policies()
        self._validate_deduction_governance()

    def _reconcile_deduction_rule_presence(self):
        """Apply Desk uncheck/clear intent on the child rows before validation.

        Child-table controllers are not invoked by the parent save in this Frappe version,
        so the parent must resolve the optional numeric presence flags itself.
        """
        from construction.services.ipc_deductions import (
            OPTIONAL_RULE_NUMERIC_FIELDS,
            IPCValidationError,
            reconcile_optional_numeric_flags,
        )

        previous = None if self.is_new() else self.get_doc_before_save()
        previous_rows = list((previous.get("deduction_rules") if previous else []) or ())
        by_name = {row.name: row for row in previous_rows if row.name}
        by_code = {str(row.rule_code or ""): row for row in previous_rows if row.rule_code}
        labels = {
            field: _(frappe.get_meta("Contract Deduction Rule").get_label(field))
            for field, _flag in OPTIONAL_RULE_NUMERIC_FIELDS
        }
        for row in self.get("deduction_rules") or ():
            previous_row = by_name.get(row.name) if row.name else None
            if previous_row is None:
                previous_row = by_code.get(str(row.rule_code or ""))
            try:
                updates = reconcile_optional_numeric_flags(row, previous_row, labels=labels)
            except IPCValidationError as exc:
                self._throw_rule_presence_error(exc)
            for field, value in updates.items():
                row.set(field, value)

    @staticmethod
    def _throw_rule_presence_error(exc):
        if exc.code == "deduction_specified_value_required":
            rule_code, label = exc.message_args
            frappe.throw(
                _(
                    "Rule '{0}': enter a value for {1}, including 0 for an exact zero, "
                    "or untick the specify flag for no cap/limit."
                ).format(rule_code, label),
                frappe.ValidationError,
            )
        frappe.throw(_(exc.message), frappe.ValidationError)

    GOVERNED_DEDUCTION_FIELDS = (
        "deduction_schedule_revision",
        "deduction_schedule_hash",
        "deduction_schedule_snapshot",
        "deduction_activated_by",
        "deduction_activated_on",
        "deduction_activation_cutover",
        "deduction_parity_status",
        "deduction_parity_detail",
        "deduction_parity_hash",
        "deduction_exceptions_json",
        "deduction_exceptions_hash",
        "vat_segments_json",
        "vat_segments_hash",
        "vat_review_hash",
        "vat_review_reference",
        "finance_reviewed_by",
        "finance_reviewed_on",
        "policy_enforced_exception_reference",
        "policy_enforced_finance_approved_by",
        "policy_enforced_finance_approved_on",
        "policy_enforced_commercial_approved_by",
        "policy_enforced_commercial_approved_on",
        "policy_enforced_attestation_hash",
    )

    VAT_INPUT_FIELDS = (
        "vat_regime",
        "vat_rate_pct",
        "prices_include_vat",
        "vat_withholding_applies",
        "vat_withholding_regime",
        "tax_withholding_pct",
        "effective_from",
        "effective_to",
    )

    def _validate_deduction_governance(self):
        from construction.services.ipc_service import (
            _activated_deduction_cutover,
            _deduction_calculation_mode,
            compute_vat_review_hash,
            is_profile_transition_guard,
        )

        prev = None if self.is_new() else self.get_doc_before_save()
        guard = is_profile_transition_guard(self.name) if not self.is_new() else False
        if prev and not guard:
            for field in self.GOVERNED_DEDUCTION_FIELDS:
                if (prev.get(field) or "") != (self.get(field) or ""):
                    frappe.throw(
                        _("Field '{0}' is governed by the deduction activation workflow.").format(field),
                        frappe.PermissionError,
                    )
            if (prev.get("deduction_calculation_mode") or "") != (
                self.get("deduction_calculation_mode") or ""
            ) and _deduction_calculation_mode(self) != "Manual Verified Summary":
                frappe.throw(
                    _(
                        "Switching to an assisted deduction mode requires the governed "
                        "cutover and two-period parity activation."
                    ),
                    frappe.PermissionError,
                )
        if (
            (self.approval_state or "") == "Active"
            and not guard
            and _deduction_calculation_mode(self) != "Manual Verified Summary"
            and list(self.get("deduction_rules") or ())
        ):
            if _activated_deduction_cutover(self) is None:
                frappe.throw(
                    _(
                        "An Active profile cannot use an assisted deduction mode without a verified, "
                        "applied cutover and passed two-period parity."
                    ),
                    frappe.ValidationError,
                )
        if prev and not guard:

            def _vat_input_changed(field):
                before = prev.get(field)
                after = self.get(field)
                if field in ("vat_rate_pct", "tax_withholding_pct"):
                    # Blank and numeric zero are the same zero rate; Frappe persists a blank
                    # Percent as 0 and may hand back a string on one round-trip and a float on
                    # the next.  Raw comparison would demand a spurious Finance review.
                    return to_decimal(before) != to_decimal(after)
                if field in ("prices_include_vat", "vat_withholding_applies"):
                    return cint(before) != cint(after)
                if field in ("effective_from", "effective_to"):
                    # A Desk save serializes a Date as an ISO string while the database
                    # document holds a date object; compare the calendar date only.
                    return str(before or "")[:10] != str(after or "")[:10]
                return (before or "") != (after or "")

            changed_vat = [field for field in self.VAT_INPUT_FIELDS if _vat_input_changed(field)]
            if changed_vat:
                if not (self.finance_reviewed_by and self.finance_reviewed_on):
                    frappe.throw(
                        _("A VAT treatment change requires a new Finance review bound to this change."),
                        frappe.ValidationError,
                    )
                expected = compute_vat_review_hash(self)
                if (self.vat_review_hash or "") != expected:
                    frappe.throw(
                        _(
                            "The Finance VAT review does not bind the current VAT treatment; "
                            "record the review again."
                        ),
                        frappe.ValidationError,
                    )
        if (self.vat_review_hash or "") and compute_vat_review_hash(self) != self.vat_review_hash:
            frappe.throw(
                _("The recorded VAT review hash does not verify against the current tax inputs."),
                frappe.ValidationError,
            )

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
        import json

        if (self.deduction_mode or "").strip() not in VALID_DEDUCTION_MODES:
            frappe.throw(
                _("Deduction Mode must be one of: {0}.").format(", ".join(sorted(VALID_DEDUCTION_MODES))),
                frappe.ValidationError,
            )
        from construction.services.ipc_deductions import (
            VALID_DEDUCTION_CALCULATION_MODES,
            validate_deduction_schedule,
        )

        prev = self.get_doc_before_save() if not self.is_new() else None
        if prev and (prev.approval_state or "") == "Active":
            from construction.services.ipc_service import is_profile_transition_guard

            def _signature(rows):
                ignored = {
                    "name",
                    "idx",
                    "parent",
                    "parenttype",
                    "parentfield",
                    "doctype",
                }
                payload = []
                for row in rows or ():
                    plain = row.as_dict() if callable(getattr(row, "as_dict", None)) else dict(row)
                    payload.append({k: str(v) for k, v in plain.items() if k not in ignored})
                return json.dumps(payload, sort_keys=True)

            if not is_profile_transition_guard(self.name):
                before = _signature(prev.get("deduction_rules"))
                after = _signature(self.get("deduction_rules"))
                if before != after:
                    frappe.throw(
                        _("Deduction schedule changes on an Active profile require a governed revision."),
                        frappe.ValidationError,
                    )

        calc_mode = (self.deduction_calculation_mode or "Manual Verified Summary").strip()
        if calc_mode not in VALID_DEDUCTION_CALCULATION_MODES:
            frappe.throw(
                _("Financial Deduction Mode must be one of: {0}.").format(
                    ", ".join(sorted(VALID_DEDUCTION_CALCULATION_MODES))
                ),
                frappe.ValidationError,
            )
        rules = list(self.get("deduction_rules") or ())
        if calc_mode != "Manual Verified Summary" and not rules:
            frappe.throw(
                _("A validated deduction schedule is required; without it use Manual Verified Summary."),
                frappe.ValidationError,
            )
        if rules:
            header_value = frappe.db.get_value(
                "BOQ Header",
                self.boq_header,
                ["total_revised_value", "total_contract_value"],
                as_dict=True,
            )
            contract_value = 0
            if header_value:
                contract_value = (
                    header_value.get("total_revised_value") or header_value.get("total_contract_value") or 0
                )
            try:
                validate_deduction_schedule(
                    [
                        row.as_dict() if callable(getattr(row, "as_dict", None)) else dict(row)
                        for row in rules
                    ],
                    contract_value=contract_value,
                    currency=self.currency or "",
                    precision=cint(self.rounding_precision or 2),
                    rounding_mode=self.rounding_mode or "ROUND_HALF_UP",
                )
            except Exception as exc:
                message = getattr(exc, "message", None) or str(exc)
                frappe.throw(
                    _("Deduction schedule validation failed: {0}").format(message),
                    frappe.ValidationError,
                )
        if (
            calc_mode == "Policy Enforced"
            and not (self.get("policy_enforced_exception_reference") or "").strip()
        ):
            frappe.throw(
                _("Policy Enforced requires a recorded Commercial + Finance exception reference."),
                frappe.ValidationError,
            )
        if self.get("policy_enforced_attestation_hash"):
            from construction.services.ipc_service import compute_policy_enforced_attestation_hash

            if self.get("policy_enforced_attestation_hash") != compute_policy_enforced_attestation_hash(self):
                frappe.throw(
                    _(
                        "The Policy Enforced mode attestation does not bind the current schedule, "
                        "exception reference and actors."
                    ),
                    frappe.ValidationError,
                )
            finance_by = (self.get("policy_enforced_finance_approved_by") or "").strip()
            commercial_by = (self.get("policy_enforced_commercial_approved_by") or "").strip()
            if finance_by and commercial_by and finance_by == commercial_by:
                frappe.throw(
                    _("Finance and Commercial Policy Enforced attestations must be distinct users."),
                    frappe.ValidationError,
                )
        prev = self.get_doc_before_save() if not self.is_new() else None
        if (
            prev
            and (prev.approval_state or "") == "Active"
            and (
                (prev.get("vat_regime") or "") != (self.get("vat_regime") or "")
                or to_decimal(prev.get("vat_rate_pct")) != to_decimal(self.get("vat_rate_pct"))
            )
        ):
            if not (self.finance_reviewed_by and self.finance_reviewed_on):
                frappe.throw(
                    _(
                        "A VAT regime or rate change on an Active profile requires Finance review before saving."
                    ),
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
