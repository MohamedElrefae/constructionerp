from __future__ import annotations

import uuid

import frappe
from frappe.model.document import Document

_SCOPE_IDENTITY_FIELDS = (
    "user",
    "template_id",
    "persona",
    "company",
    "project",
    "department",
    "package",
    "zone",
    "boq_header",
    "execution_node",
    "cost_center",
    "warehouse_scope",
    "account_scope",
    "supplier_scope",
    "dimensions_json",
    "currency",
    "monetary_limit",
)


class CorrelatedMandate(Document):
    def _write_lifecycle_audit(
        self, event_type, action, reason_code=None, correlation_id=None, target_user=None, mandate_id=None
    ):
        from construction.services.mandate_evaluator import record_event

        actor = getattr(frappe.session, "user", None) or self.owner or "Administrator"
        reason = reason_code or event_type.lower()
        written = record_event(
            actor_user=actor,
            event_type=event_type,
            result="Info",
            reason_code=reason,
            action=action,
            target_user=target_user or self.user,
            mandate_id=mandate_id or self.mandate_id,
            template_id=self.template_id,
            target_doctype="Correlated Mandate",
            target_name=self.name,
            correlation_id=correlation_id or uuid.uuid4().hex,
            commit=False,
        )
        if not written:
            frappe.throw(
                frappe._("Mandate lifecycle audit could not be recorded."),
                frappe.ValidationError,
            )

    def validate(self):
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            frappe.throw(frappe._("Mandate end must be after start (inclusive start, exclusive end)."))
        if self.requested_by and self.approved_by and self.requested_by == self.approved_by:
            frappe.throw(
                frappe._("Mandate approver must differ from requester."),
                frappe.ValidationError,
            )
        if self.user and self.user == "Administrator":
            frappe.throw(frappe._("Pilot mandates cannot be issued to Administrator."))
        before = self.get_doc_before_save() if not self.is_new() else None
        if before is not None and not getattr(self.flags, "construction_ordered_transfer", False):
            changed_scope = any(
                (before.get(field) or None) != (self.get(field) or None) for field in _SCOPE_IDENTITY_FIELDS
            )
            if changed_scope:
                try:
                    from construction.services.mandate_evaluator import record_event

                    record_event(
                        actor_user=getattr(frappe.session, "user", None) or self.owner,
                        event_type="Transfer",
                        result="Deny",
                        reason_code="ordered_transfer_required",
                        action="mandate_transfer_blocked",
                        target_user=self.user,
                        mandate_id=self.mandate_id,
                        template_id=self.template_id,
                        target_doctype="Correlated Mandate",
                        target_name=self.name,
                        commit=True,
                    )
                except Exception:
                    pass
                frappe.throw(
                    frappe._(
                        "Changing an existing mandate's identity/scope in any state requires "
                        "the ordered transfer protocol (suspension, session termination and "
                        "cache purge before activation)."
                    ),
                    frappe.PermissionError,
                )

    def after_insert(self):
        self._write_lifecycle_audit(
            getattr(self.flags, "construction_lifecycle_event", None) or "Grant",
            getattr(self.flags, "construction_lifecycle_action", None) or "mandate_grant",
            getattr(self.flags, "construction_lifecycle_reason", None) or "grant_created",
            correlation_id=getattr(self.flags, "construction_transfer_correlation_id", None),
        )

    def on_update(self):
        before = self.get_doc_before_save()
        if before is None:
            return
        correlation_id = getattr(self.flags, "construction_transfer_correlation_id", None)
        flagged_event = getattr(self.flags, "construction_lifecycle_event", None)
        if flagged_event:
            self._write_lifecycle_audit(
                flagged_event,
                getattr(self.flags, "construction_lifecycle_action", None) or flagged_event.lower(),
                getattr(self.flags, "construction_lifecycle_reason", None),
                correlation_id=correlation_id,
            )
            return
        old_state = before.get("state") or ""
        new_state = self.get("state") or ""
        scope_changed = any(
            (before.get(field) or None) != (self.get(field) or None) for field in _SCOPE_IDENTITY_FIELDS
        )
        if old_state != new_state:
            if new_state == "Suspended":
                event, action = "Suspension", "mandate_suspend"
            elif new_state == "Revoked":
                event, action = "Revoke", "mandate_revoke"
            elif new_state == "Active":
                event, action = (
                    ("Transfer", "mandate_transfer_activate")
                    if scope_changed
                    else ("Renewal", "mandate_renew")
                )
            else:
                event, action = "Renewal", "mandate_update"
            self._write_lifecycle_audit(event, action, correlation_id=correlation_id)
        elif scope_changed:
            # Active scope/identity changes are blocked in validate unless the
            # ordered transfer flag is present.
            self._write_lifecycle_audit(
                "Transfer", "mandate_transfer_scope_change", correlation_id=correlation_id
            )
        elif (before.get("ends_at") or None) != (self.get("ends_at") or None):
            self._write_lifecycle_audit("Renewal", "mandate_renew", correlation_id=correlation_id)
        elif (before.get("policy_revision") or None) != (self.get("policy_revision") or None):
            self._write_lifecycle_audit("Renewal", "mandate_policy_revision", correlation_id=correlation_id)

    def on_trash(self):
        self._write_lifecycle_audit("Revoke", "mandate_delete", "mandate_deleted")
