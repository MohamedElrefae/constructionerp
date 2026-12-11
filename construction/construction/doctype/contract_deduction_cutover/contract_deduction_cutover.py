from frappe import _
from frappe.model.document import Document

IMMUTABLE_FIELDS = (
    "boq_header",
    "commercial_profile",
    "project",
    "contract_reference",
    "currency",
    "cutover_reference",
    "cutover_date",
    "source_mode",
    "legacy_total",
    "schedule_hash",
    "source_certificate_type",
    "source_certificate",
    "source_sequence_no",
    "source_approved_hash",
    "source_summary_hash",
    "reference_shadow_json",
    "reference_shadow_hash",
    "recorded_by",
)

ATTESTATION_FIELDS = (
    "finance_verified_by",
    "finance_verified_on",
    "finance_verification_hash",
    "parity_hash",
    "applied_by",
    "applied_on",
    "commercial_approved_by",
    "commercial_approved_on",
)


class ContractDeductionCutover(Document):
    """Governed manual-to-assisted deduction cutover.

    Records are created and transitioned only by ``construction.services.ipc_service``.
    Desk/API writes cannot fabricate openings, change verified openings, or move a
    cutover into Finance Verified/Applied without the service guards.
    """

    def validate(self):
        import frappe

        from construction.services.ipc_service import (
            _compute_cutover_verification_hash,
            is_deduction_cutover_transition_guard,
        )

        user = getattr(frappe.session, "user", None)
        if not user or user == "Guest":
            frappe.throw(_("An authenticated user is required."), frappe.PermissionError)
        guard = is_deduction_cutover_transition_guard(self.name) or (
            self.is_new() and is_deduction_cutover_transition_guard("__new__")
        )
        if not self.commercial_profile or not self.boq_header:
            frappe.throw(_("Commercial Profile and BOQ Header are required."), frappe.ValidationError)
        profile = frappe.get_doc("Contract Commercial Profile", self.commercial_profile)
        if profile.boq_header != self.boq_header:
            frappe.throw(
                _("The cutover BOQ Header does not match the commercial profile."),
                frappe.ValidationError,
            )
        if self.project and self.project != profile.project:
            frappe.throw(_("The cutover Project does not match the profile."), frappe.ValidationError)
        if self.currency and self.currency != profile.currency:
            frappe.throw(_("The cutover Currency does not match the profile."), frappe.ValidationError)
        if not (self.cutover_reference or "").strip() or not self.cutover_date:
            frappe.throw(_("A cutover reference and cutover date are required."), frappe.ValidationError)
        if self.source_mode not in ("Legacy Summary", "Booked Balances", "Manual"):
            frappe.throw(_("Unsupported cutover source mode."), frappe.ValidationError)
        codes = [str(row.rule_code or "").strip() for row in (self.openings or ())]
        if any(not code for code in codes):
            frappe.throw(_("Every opening row requires a rule code."), frappe.ValidationError)
        if len(codes) != len(set(codes)):
            frappe.throw(_("Cutover opening rule codes must be unique."), frappe.ValidationError)
        for row in self.openings or ():
            if not row.summary_bucket:
                frappe.throw(
                    _("Opening rule '{0}' requires a summary bucket.").format(row.rule_code),
                    frappe.ValidationError,
                )

        if self.is_new():
            if not guard:
                frappe.throw(
                    _("Deduction cutovers must be recorded through the governed service."),
                    frappe.PermissionError,
                )
            if (self.status or "Draft") != "Draft":
                frappe.throw(_("A new cutover must start in Draft status."), frappe.ValidationError)
            self.status = "Draft"
            self.recorded_by = user
            return

        prev = self.get_doc_before_save()
        if prev:
            verified = (prev.get("status") or "") in ("Finance Verified", "Applied", "Rejected")

            def _openings_signature(rows):
                return [
                    (
                        str(row.get("rule_code") or ""),
                        str(row.get("summary_bucket") or ""),
                        str(row.get("opening_cum_amount") or ""),
                        str(row.get("source") or ""),
                    )
                    for row in (rows or ())
                ]

            if verified and _openings_signature(prev.get("openings")) != _openings_signature(
                self.get("openings")
            ):
                frappe.throw(_("Verified cutover openings are immutable."), frappe.PermissionError)
            for field in IMMUTABLE_FIELDS:
                if (prev.get(field) or "") != (self.get(field) or ""):
                    if not guard or verified:
                        frappe.throw(
                            _("Cutover field '{0}' cannot be changed after verification.").format(field),
                            frappe.PermissionError,
                        )
            if (prev.get("status") or "") != (self.get("status") or "") and not guard:
                frappe.throw(
                    _("Cutover status transitions are governed by the service."),
                    frappe.PermissionError,
                )
            for field in ATTESTATION_FIELDS:
                if (prev.get(field) or "") != (self.get(field) or "") and not guard:
                    frappe.throw(
                        _("Cutover attestation field '{0}' cannot be changed directly.").format(field),
                        frappe.PermissionError,
                    )
        if not guard:
            frappe.throw(
                _("Deduction cutovers can only be changed through the governed service."),
                frappe.PermissionError,
            )
        if self.status not in ("Draft", "Finance Verified", "Applied", "Rejected"):
            frappe.throw(_("Unsupported cutover status."), frappe.ValidationError)
        if self.status == "Finance Verified" and not self.finance_verification_hash:
            frappe.throw(
                _("A Finance Verified cutover requires its verification hash."),
                frappe.ValidationError,
            )
        if self.finance_verification_hash:
            expected = _compute_cutover_verification_hash(self)
            if self.finance_verification_hash != expected:
                frappe.throw(
                    _("The cutover verification hash does not verify against its content."),
                    frappe.ValidationError,
                )

    def on_trash(self):
        import frappe

        from construction.services.ipc_service import is_deduction_cutover_transition_guard

        if (self.status or "") != "Draft" or not is_deduction_cutover_transition_guard(self.name):
            frappe.throw(
                _("Verified or applied deduction cutovers cannot be deleted."),
                frappe.PermissionError,
            )
