from frappe import _
from frappe.model.document import Document

IMMUTABLE_FIELDS = (
    "source_certificate_type",
    "source_certificate",
    "source_sequence_no",
    "source_period_start",
    "source_period_end",
    "commercial_profile",
    "rule_code",
    "carry_amount",
    "tax_regime",
    "vat_rate_pct",
    "prices_include_vat",
    "source_taxable_base",
    "source_effective_taxable_base",
    "source_approved_snapshot_sha256",
    "source_finance_verification_hash",
    "finance_reviewed_by",
    "finance_reviewed_on",
)

CONSUMPTION_FIELDS = (
    "consumed_by_certificate_type",
    "consumed_by_certificate",
    "consumed_by_sequence_no",
    "consumed_on",
)


class IPCNegativeSupplyCarry(Document):
    """Finance-reviewed, once-only negative supply carry (D-03).

    Carries are created only after the source certificate is finally approved (never during
    draft preparation) and are consumed only by the governed approval transition under a
    row lock.
    """

    def validate(self):
        import frappe

        from construction.services.ipc_service import (
            _carry_binding_error,
            is_negative_carry_transition_guard,
        )

        user = getattr(frappe.session, "user", None)
        if not user or user == "Guest":
            frappe.throw(_("An authenticated user is required."), frappe.PermissionError)
        guard = is_negative_carry_transition_guard(self.name) or (
            self.is_new() and is_negative_carry_transition_guard("__new__")
        )
        if not self.commercial_profile:
            frappe.throw(_("A commercial profile is required."), frappe.ValidationError)
        profile = frappe.get_doc("Contract Commercial Profile", self.commercial_profile)
        if self.is_new():
            if not guard:
                frappe.throw(
                    _("Negative supply carries must be created by the governed service."),
                    frappe.PermissionError,
                )
            if (self.status or "Pending") != "Pending":
                frappe.throw(_("A new carry must start Pending."), frappe.ValidationError)
            if to_decimal_negative(self.carry_amount) is False:
                frappe.throw(_("A negative supply carry amount must be negative."), frappe.ValidationError)
            if not (self.finance_reviewed_by or "").strip() or not (self.finance_reviewed_on or "").strip():
                frappe.throw(_("A carry requires the source Finance review."), frappe.ValidationError)
            if not (self.source_approved_snapshot_sha256 or "").strip():
                frappe.throw(
                    _("A carry must bind the source approved snapshot hash."),
                    frappe.ValidationError,
                )
            error = _carry_binding_error(self, profile)
            if error:
                frappe.throw(_("Invalid negative supply carry: {0}").format(error), frappe.ValidationError)
            existing = frappe.get_all(
                "IPC Negative Supply Carry",
                filters={
                    "source_certificate_type": self.source_certificate_type,
                    "source_certificate": self.source_certificate,
                    "status": "Pending",
                },
                pluck="name",
                ignore_permissions=True,
            )
            if existing:
                frappe.throw(
                    _("A pending carry already exists for source certificate '{0}'.").format(
                        self.source_certificate
                    ),
                    frappe.ValidationError,
                )
            return
        prev = self.get_doc_before_save()
        if not prev:
            frappe.throw(_("The existing carry record could not be read."), frappe.ValidationError)
        for field in IMMUTABLE_FIELDS:
            if (prev.get(field) or "") != (self.get(field) or ""):
                frappe.throw(_("Carry field '{0}' is immutable.").format(field), frappe.PermissionError)
        consuming = (prev.get("status") or "") == "Pending" and (self.get("status") or "") == "Consumed"
        for field in CONSUMPTION_FIELDS:
            if (prev.get(field) or "") != (self.get(field) or ""):
                if not guard or not consuming:
                    frappe.throw(
                        _("Carry consumption field '{0}' is immutable.").format(field),
                        frappe.PermissionError,
                    )
        if not guard:
            frappe.throw(
                _("Negative supply carries can only be transitioned by the governed service."),
                frappe.PermissionError,
            )
        old_status = (prev.get("status") or "").strip()
        new_status = (self.get("status") or "").strip()
        if old_status != new_status and (old_status, new_status) not in (
            ("Pending", "Consumed"),
            ("Pending", "Cancelled"),
        ):
            frappe.throw(
                _("Unsupported carry status transition '{0}' -> '{1}'.").format(old_status, new_status),
                frappe.ValidationError,
            )
        if new_status == "Consumed":
            if not (self.consumed_by_certificate or "").strip() or not self.consumed_on:
                frappe.throw(
                    _("A consumed carry requires its consuming certificate and timestamp."),
                    frappe.ValidationError,
                )
            if self.consumed_by_certificate == self.source_certificate:
                frappe.throw(
                    _("A carry cannot be consumed by its own source certificate."),
                    frappe.ValidationError,
                )

    def on_trash(self):
        import frappe

        frappe.throw(
            _("Negative supply carries are retained for audit and cannot be deleted."),
            frappe.PermissionError,
        )


def to_decimal_negative(value) -> bool:
    from decimal import Decimal, InvalidOperation

    try:
        return Decimal(str(value or "0")) < Decimal("0")
    except (InvalidOperation, TypeError, ValueError):
        return False
