import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt

from construction.api.scope_context_api import get_user_scope_context
from construction.services.boq_operational import (
    recompute_item_stage_reconciliation,
    validate_stage_quantities,
)
from construction.services.execution_mapping import (
    enforce_boq_stage_mapping_guard,
    record_pending_mapping_audit,
)


class BOQItemStage(Document):
    CERTIFIER_ROLES = frozenset({"System Manager", "Construction Owner", "Project Manager"})
    FROZEN_LOCKED_IMMUTABLE_FIELDS = frozenset(
        {
            "project",
            "boq_header",
            "boq_structure",
            "boq_item",
            "stage_code",
            "stage_name",
            "stage_plan_status",
            "plan_effective_date",
            "planned_qty",
            "execution_node",
        }
    )
    CERTIFIED_IMMUTABLE_FIELDS = frozenset(
        {
            "project",
            "boq_header",
            "boq_structure",
            "boq_item",
            "stage_code",
            "stage_name",
            "stage_status",
            "planned_qty",
            "measured_executed_qty",
            "certified_qty",
            "percent_complete",
            "description",
            "execution_node",
        }
    )

    STAGE_PLAN_APPLY_MUTABLE_FIELDS = frozenset(
        {
            "planned_qty",
            "stage_plan_status",
            "plan_effective_date",
            "over_plan_qty",
            "percent_complete",
        }
    )

    PROGRESS_ROLLUP_MUTABLE_FIELDS = frozenset(
        {
            "measured_executed_qty",
            "percent_complete",
            "over_plan_qty",
            "stage_status",
        }
    )

    def validate(self):
        self.enforce_scope_context_project()
        self.validate_selection_chain()
        self.fetch_parent_context()
        self.enforce_certification_role()
        enforce_boq_stage_mapping_guard(self)
        self.enforce_stage_edit_policy()
        self.enforce_measurement_field_policy()
        self.sync_over_plan_qty()
        validate_stage_quantities(self)

    def sync_over_plan_qty(self):
        if self.meta.has_field("over_plan_qty"):
            self.over_plan_qty = max(0.0, flt(self.measured_executed_qty) - flt(self.planned_qty))

    def enforce_scope_context_project(self):
        if not self.is_new():
            return
        if frappe.session.user == "Administrator":
            return
        try:
            enabled = bool(
                frappe.db.get_single_value("Construction Settings", "enable_scope_context") or False
            )
        except Exception:
            enabled = False
        if not enabled:
            return
        scope = get_user_scope_context(frappe.session.user)
        if not scope or not scope.project:
            return
        doc_project = (
            self.project or frappe.db.get_value("BOQ Header", self.boq_header, "project")
            if self.boq_header
            else None
        )
        if doc_project and doc_project != scope.project:
            frappe.throw(
                _(
                    "Project {0} does not match your active scope project {1}. Switch your scope in the top bar and try again."
                ).format(doc_project, scope.project)
            )

    def before_insert(self):
        self.assign_stage_code_if_missing()
        if frappe.db.exists(
            "BOQ Item Stage",
            {"boq_item": self.boq_item, "stage_code": self.stage_code},
        ):
            frappe.throw(_("Stage code {0} already exists for this BOQ Item").format(self.stage_code))

    def after_insert(self):
        record_pending_mapping_audit(self)
        recompute_item_stage_reconciliation(self.boq_item)

    def on_update(self):
        record_pending_mapping_audit(self)
        recompute_item_stage_reconciliation(self.boq_item)

    def on_trash(self):
        from construction.services.boq_lifecycle import before_delete_boq_item_stage

        before_delete_boq_item_stage(self)

    def after_delete(self):
        recompute_item_stage_reconciliation(self.boq_item)

    def assign_stage_code_if_missing(self):
        if (self.stage_code or "").strip():
            return
        # Suggest next code from existing records for this BOQ Item.
        rows = frappe.get_all(
            "BOQ Item Stage",
            filters={"boq_item": self.boq_item},
            fields=["stage_code"],
        )
        max_seq = 0
        for row in rows:
            code = (row.stage_code or "").strip().upper()
            if not code.startswith("STG-"):
                continue
            part = code[4:]
            if part.isdigit():
                max_seq = max(max_seq, cint(part))
        self.stage_code = f"STG-{max_seq + 1:03d}"

    def fetch_parent_context(self):
        if not self.boq_item:
            frappe.throw(_("BOQ Item is required"))

        parent = frappe.db.get_value("BOQ Item", self.boq_item, ["boq_header", "structure"], as_dict=True)
        if not parent:
            frappe.throw(_("BOQ Item {0} does not exist").format(self.boq_item))

        if self.boq_header and self.boq_header != parent.boq_header:
            frappe.throw(_("BOQ Item does not belong to selected BOQ Header."))
        if self.boq_structure and self.boq_structure != parent.structure:
            frappe.throw(_("BOQ Item does not belong to selected BOQ Structure."))

        self.boq_header = parent.boq_header
        self.boq_structure = parent.structure
        self.project = frappe.db.get_value("BOQ Header", self.boq_header, "project")

    def validate_selection_chain(self):
        if self.boq_header and self.project:
            header_project = frappe.db.get_value("BOQ Header", self.boq_header, "project")
            if header_project and header_project != self.project:
                frappe.throw(_("Selected BOQ Header does not belong to selected Project."))

        if self.boq_structure and self.boq_header:
            structure_header = frappe.db.get_value("BOQ Structure", self.boq_structure, "boq_header")
            if structure_header and structure_header != self.boq_header:
                frappe.throw(_("Selected BOQ Structure does not belong to selected BOQ Header."))

    def enforce_stage_edit_policy(self):
        if self.is_new():
            return

        old_doc = self.get_doc_before_save()
        if not old_doc:
            return

        from construction.services.progress_measurement import (
            is_progress_rollup_guard,
            is_scalar_measurement_locked,
        )
        from construction.services.stage_plan_revisions import is_stage_plan_apply_guard

        in_plan_apply = is_stage_plan_apply_guard(self.boq_item)
        in_progress_rollup = is_progress_rollup_guard(self.boq_header)

        if not in_progress_rollup and is_scalar_measurement_locked(self.boq_header):
            scalar_locked = {"measured_executed_qty"}
            if not in_plan_apply:
                scalar_locked.add("percent_complete")
            changed_scalar = self._changed_fields(old_doc, scalar_locked)
            if changed_scalar:
                frappe.throw(
                    _(
                        "Direct scalar edits to {0} are locked while the Progress Measurement Ledger is active or has accepted postings. Record a Progress Measurement instead."
                    ).format(", ".join(changed_scalar)),
                    frappe.ValidationError,
                )

        if self._is_certified_state(old_doc):
            allowed = set()
            if in_plan_apply:
                allowed |= self.STAGE_PLAN_APPLY_MUTABLE_FIELDS
            if in_progress_rollup:
                allowed |= self.PROGRESS_ROLLUP_MUTABLE_FIELDS
            restricted = self.CERTIFIED_IMMUTABLE_FIELDS - allowed
            changed = self._changed_fields(old_doc, restricted)
            if changed:
                frappe.throw(
                    _(
                        "Cannot modify certified BOQ Item Stage fields: {0}. Create an adjustment stage instead."
                    ).format(", ".join(changed))
                )
            return

        header_status = frappe.db.get_value("BOQ Header", self.boq_header, "status")
        if header_status in ("Frozen", "Locked"):
            restricted = (
                self.FROZEN_LOCKED_IMMUTABLE_FIELDS - self.STAGE_PLAN_APPLY_MUTABLE_FIELDS
                if (in_plan_apply and header_status == "Locked")
                else self.FROZEN_LOCKED_IMMUTABLE_FIELDS
            )
            changed = self._changed_fields(old_doc, restricted)
            if changed:
                frappe.throw(
                    _("Cannot modify planning fields on BOQ Item Stage when BOQ is {0}: {1}.").format(
                        header_status, ", ".join(changed)
                    )
                )

    # Fields a caller without BOQ Header write may change on an existing,
    # non-certified stage. Planning identity and planned quantities stay with
    # header writers (PM/Owner); certification stays with certifier roles.
    MEASUREMENT_EDITABLE_FIELDS = frozenset(
        {
            "measured_executed_qty",
            "percent_complete",
            "description",
            "stage_status",
        }
    )

    def enforce_measurement_field_policy(self):
        """F11-D003: engineers record unapproved measurements; PM/Owner plan and certify.

        Callers admitted through the parent-read exception (no header write)
        may only touch measurement fields on non-certified stages. Creation
        is unrestricted (new records are uncertified, distribution-capped and
        removable by header writers). Certified-state and frozen/locked rules
        above still apply first.
        """
        if frappe.session.user == "Administrator":
            return
        if self.is_new():
            return
        if not self.boq_header:
            return
        if frappe.has_permission("BOQ Header", "write", doc=self.boq_header):
            return
        old_doc = self.get_doc_before_save()
        if not old_doc:
            return
        changed = [
            fieldname
            for fieldname in (
                "project",
                "boq_header",
                "boq_structure",
                "boq_item",
                "stage_code",
                "stage_name",
                "planned_qty",
                "execution_node",
            )
            if self._field_changed(old_doc, fieldname)
        ]
        if changed:
            labels = [(self.meta.get_label(f) or f) for f in changed]
            frappe.throw(
                _(
                    "Only the BOQ Header writer may change planning fields on a stage: {0}. Record measurements instead."
                ).format(", ".join(labels)),
                frappe.PermissionError,
            )

    def enforce_certification_role(self):
        from construction.services.ipc_service import is_ipc_certification_locked

        old_doc = None if self.is_new() else self.get_doc_before_save()
        old_certified_qty = flt(old_doc.certified_qty) if old_doc else 0
        certified_qty_changed = abs(flt(self.certified_qty) - old_certified_qty) > 0.000001
        setting_certified_status = self.stage_status == "Certified" and (
            not old_doc or old_doc.stage_status != "Certified"
        )

        if (certified_qty_changed or setting_certified_status) and is_ipc_certification_locked(
            self.boq_header
        ):
            frappe.throw(
                _(
                    "Legacy BOQ Item Stage certification is locked while IPC Certification is enabled or IPC records exist. Certify through IPC Calculation instead."
                ),
                frappe.ValidationError,
            )

        if self._user_can_certify():
            return

        if certified_qty_changed or setting_certified_status:
            frappe.throw(
                _("Only Project Manager, Construction Owner, or System Manager can certify BOQ Item Stages.")
            )

    def _user_can_certify(self):
        roles = set(frappe.get_roles(frappe.session.user))
        return bool(roles.intersection(self.CERTIFIER_ROLES))

    def _is_certified_state(self, doc):
        return doc.stage_status == "Certified" or flt(doc.certified_qty) > 0

    def _changed_fields(self, old_doc, fieldnames):
        changed = []
        for fieldname in sorted(fieldnames):
            if self._field_changed(old_doc, fieldname):
                changed.append(self.meta.get_label(fieldname) or fieldname)
        return changed

    def _field_changed(self, old_doc, fieldname):
        df = self.meta.get_field(fieldname)
        fieldtype = df.fieldtype if df else None
        old_value = old_doc.get(fieldname)
        new_value = self.get(fieldname)
        if fieldtype in ("Float", "Currency", "Percent"):
            return abs(flt(old_value) - flt(new_value)) > 0.000001
        if fieldtype in ("Int", "Check"):
            return cint(old_value) != cint(new_value)
        return (old_value or "") != (new_value or "")


def on_doctype_update():
    frappe.db.add_unique("BOQ Item Stage", ["boq_item", "stage_code"], "unique_stage_code_per_item")
    frappe.db.add_index("BOQ Item Stage", ["boq_item"])
    frappe.db.add_index("BOQ Item Stage", ["boq_item", "stage_code"], "idx_boq_item_stage_code")
