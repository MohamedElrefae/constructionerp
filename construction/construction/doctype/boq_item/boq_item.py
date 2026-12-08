from contextlib import contextmanager
from contextvars import ContextVar

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt

from construction.services.boq_operational import (
    resolve_item_stage_reconciliation,
    validate_boq_item_stage_distribution,
)
from construction.services.boq_pricing import (
    PERCENT_FIELDS,
    PRICING_RULE,
    number,
    positive_factor,
    tender_amounts,
)
from construction.services.boq_transactions import current_boq_sql, lock_boq_header
from construction.services.execution_mapping import (
    enforce_boq_item_mapping_guard,
    record_pending_mapping_audit,
)

_VALUATION_WRITE_GUARD = ContextVar("boq_item_valuation_write", default=None)


@contextmanager
def allow_boq_item_valuation_write(item_name):
    """Authorize system-owned BOQ Item valuation field writes inside controlled services."""
    token = _VALUATION_WRITE_GUARD.set(item_name)
    try:
        yield
    finally:
        _VALUATION_WRITE_GUARD.reset(token)


class BOQItem(Document):
    SYSTEM_VALUATION_FIELDS = (
        "original_qty",
        "current_revised_qty",
        "current_revised_unit_price",
        "current_revised_value",
        "current_rate_bands_json",
        "last_quantity_revision",
        "last_scope_revision",
        "pricing_status",
        "budget_status",
    )
    SYSTEM_VALUATION_DEFAULTS = {
        "pricing_status": "Contract Priced",
        "budget_status": "Budgeted",
    }
    ONLOAD_PROJECTION_FIELDS = {
        "drawing_revised_qty": 0.0,
        "stage_plan_reconciliation_status": "Not Applicable (Un-Staged)",
        "stage_plan_variance_qty": 0.0,
    }
    PRICING_EDITABLE = frozenset(
        {
            "est_unit_price",
            "contract_unit_price",
            "factor",
            "cost_item",
            "item_type",
            "overhead_pct",
            "profit_pct",
            "tender_tax_pct",
            "est_unit_cost",
            "owner_page",
            "owner_ref_no",
            "owner_file_ref",
            "has_stages",
        }
    )

    PHASE1_STEPS = [
        "validate_leaf_only",
        "enforce_boq_status",
        "validate_input_guards",
        "validate_stage_distribution",
        "fetch_cost_data",
        "calculate_cost_buildup",
        "calculate_line_total",
        "validate_output_guards",
    ]

    def onload(self):
        """Present live effective-date planning state on form load without mutating DB."""
        if not self.name:
            return
        resolved = resolve_item_stage_reconciliation(self.name)
        if not resolved:
            return
        from construction.services.feature_flags import is_enabled

        header_status = (
            frappe.db.get_value("BOQ Header", self.boq_header, "status") if self.boq_header else None
        )
        planning_payload = dict(resolved)
        planning_payload["header_status"] = header_status
        planning_payload["stage_plan_revisions_enabled"] = bool(is_enabled("enable_stage_plan_revisions"))
        if self.meta.has_field("last_scope_revision"):
            self.last_scope_revision = resolved["last_scope_revision"]
        if self.meta.has_field("drawing_revised_qty"):
            self.drawing_revised_qty = resolved["drawing_revised_qty"]
        if self.meta.has_field("stage_plan_reconciliation_status"):
            self.stage_plan_reconciliation_status = resolved["status"]
        if self.meta.has_field("stage_plan_variance_qty"):
            self.stage_plan_variance_qty = resolved["variance"]
        self.set_onload("planning_state", planning_payload)

    def validate(self):
        if self.is_new():
            enforce_boq_item_mapping_guard(self)
        previous = self.get_doc_before_save()
        headers = {self.boq_header}
        if previous:
            headers.add(previous.boq_header)
        for header in sorted(header for header in headers if header):
            lock_boq_header(header)
        if not self.is_new():
            enforce_boq_item_mapping_guard(self)
        self.validate_cost_provenance()
        self.validate_certified_rollup_guard()
        self.validate_system_valuation_fields()
        for step in self.PHASE1_STEPS:
            getattr(self, step)()

    def validate_system_valuation_fields(self):
        """Block direct or client writes to revision-owned valuation and status fields."""
        if self.name and _VALUATION_WRITE_GUARD.get() == self.name:
            return
        previous = None if self.is_new() else self.get_doc_before_save()
        for field in self.SYSTEM_VALUATION_FIELDS:
            if not frappe.db.has_column("BOQ Item", field):
                continue
            expected = previous.get(field) if previous else self.SYSTEM_VALUATION_DEFAULTS.get(field)
            current_val = self.get(field)
            if field in self.SYSTEM_VALUATION_DEFAULTS:
                expected = expected or self.SYSTEM_VALUATION_DEFAULTS[field]
                current_val = current_val or self.SYSTEM_VALUATION_DEFAULTS[field]
            if self._field_value_changed(field, expected, current_val):
                frappe.throw(
                    _("Only an approved revision can change current BOQ quantities."),
                    frappe.ValidationError,
                )
        for field, default_val in self.ONLOAD_PROJECTION_FIELDS.items():
            if frappe.db.has_column("BOQ Item", field):
                self.set(field, previous.get(field) if previous else default_val)

    def validate_certified_rollup_guard(self):
        """Protect quantity_certified against manual writes once IPC certification is active."""
        from construction.services.ipc_service import is_ipc_certification_locked, is_ipc_rollup_guard

        if not self.boq_header or is_ipc_rollup_guard(self.boq_header):
            return
        if not is_ipc_certification_locked(self.boq_header):
            return
        old_doc = None if self.is_new() else self.get_doc_before_save()
        old_val = flt(old_doc.quantity_certified) if old_doc else 0.0
        if abs(flt(self.quantity_certified) - old_val) > 0.000001:
            frappe.throw(
                _("BOQ Item Quantity Certified is maintained by approved IPC Calculations only."),
                frappe.ValidationError,
            )

    def after_insert(self):
        record_pending_mapping_audit(self)

    def on_update(self):
        self._trigger_header_rollup()

    def on_trash(self):
        # Frappe runs on_trash before link checks and SQL deletion.
        # Acquire header lock for concurrency protection (G05), but defer rollup to after_delete (G01).
        lock_boq_header(self.boq_header)

    def after_delete(self):
        # Frappe runs on_trash before link checks and SQL deletion. Aggregate
        # only after the row is removed, inside the same transaction.
        self._trigger_header_rollup()

    def _trigger_header_rollup(self):
        if getattr(frappe.flags, "defer_boq_rollups", False) or getattr(
            self.flags, "defer_boq_rollups", False
        ):
            return
        if not self.boq_header:
            return
        previous = self.get_doc_before_save()
        headers = {self.boq_header}
        if previous:
            headers.add(previous.boq_header)
        for header_name in sorted(header for header in headers if header):
            header = frappe.get_doc("BOQ Header", header_name)
            header.recalculate_phase1_totals()

    # --- Step 1: Leaf-only check ---
    def validate_leaf_only(self):
        """Verify the linked structure node exists, is a leaf (is_group=0), and belongs to this header."""
        if self.structure:
            struct = frappe.db.get_value(
                "BOQ Structure", self.structure, ["is_group", "boq_header"], as_dict=True
            )
            if not struct:
                frappe.throw(
                    _("Structure linked to BOQ Item {0} does not exist.").format(self.name or self.structure)
                )
            if struct.is_group:
                frappe.throw(_("BOQ Item can only be linked to leaf nodes (is_group=0)."))
            if self.boq_header and struct.boq_header != self.boq_header:
                frappe.throw(_("Selected BOQ Structure does not belong to selected BOQ Header."))

    # --- Step 2: Status enforcement ---
    def enforce_boq_status(self):
        """Enforce field-level edit restrictions based on BOQ Header status.
        Reads status from DB at validation time for race-condition safety.
        """
        if not self.boq_header:
            return
        if self.flags.get("ignore_boq_status_for_variation") and self.is_variation_item:
            return
        status = lock_boq_header(self.boq_header).status
        if status == "Locked":
            frappe.throw(_("Cannot modify BOQ Item: BOQ is Locked."))
        if status == "Frozen":
            frappe.throw(_("Cannot modify BOQ Item: BOQ is Frozen."))
        if status == "Pricing":
            old_doc = self.get_doc_before_save()
            if not old_doc:
                return  # New doc in Pricing status — allow all fields
            for field in self.meta.get_valid_columns():
                if field in self.PRICING_EDITABLE:
                    continue
                if field in (
                    "name",
                    "modified",
                    "modified_by",
                    "creation",
                    "owner",
                    "docstatus",
                    "idx",
                    "_user_tags",
                    "_comments",
                    "_assign",
                    "_liked_by",
                ):
                    continue
                old_val = old_doc.get(field)
                new_val = self.get(field)
                if self._field_value_changed(field, old_val, new_val):
                    frappe.throw(
                        _(
                            "Cannot modify field '{0}': BOQ is in Pricing status. "
                            "Only pricing-related fields can be edited."
                        ).format(field)
                    )

    def _field_value_changed(self, fieldname, old_val, new_val):
        df = self.meta.get_field(fieldname)
        fieldtype = df.fieldtype if df else None

        if fieldtype in ("Float", "Currency", "Percent"):
            return abs(flt(old_val) - flt(new_val)) > 0.000001
        if fieldtype in ("Int", "Check"):
            return cint(old_val) != cint(new_val)

        return (old_val or "") != (new_val or "")

    # --- Step 3: Input guards ---
    def validate_input_guards(self):
        self.factor = positive_factor(self.factor)
        for field in ("quantity", "est_unit_cost", "est_unit_price", "contract_unit_price"):
            self.set(field, number(self.get(field), self.meta.get_label(field)))
        for field in PERCENT_FIELDS:
            self.set(field, number(self.get(field), self.meta.get_label(field), maximum=100))

    def validate_cost_provenance(self):
        if not frappe.db.has_column("BOQ Item", "cost_basis"):
            return
        previous = self.get_doc_before_save()
        if not previous and not self.get("cost_basis"):
            self.cost_basis = "Manual"
        if previous and getattr(previous, "cost_basis", None) == "Legacy Review":
            frappe.throw(_("Legacy cost basis requires a reviewed conversion before this item can be saved."))
        for field in ("cost_basis", "active_cost_analysis", "manual_cost_snapshot"):
            expected = previous.get(field) if previous else ("Manual" if field == "cost_basis" else None)
            if (self.get(field) or "") != (expected or ""):
                frappe.throw(_("Cost provenance is managed by cost approval and cancellation."))
        if previous and getattr(previous, "active_cost_analysis", None):
            for field in ("est_unit_cost", *PERCENT_FIELDS):
                if self._field_value_changed(field, previous.get(field), self.get(field)):
                    frappe.throw(_("Approved cost and pricing percentages require a new cost analysis."))

    def validate_stage_distribution(self):
        validate_boq_item_stage_distribution(self)

    # --- Step 4: Fetch approved cost data ---
    def fetch_cost_data(self):
        """Fetch est_unit_cost from approved BOQ Cost Analysis.

        If an approved BOQ Cost Analysis exists, use its total_unit_cost.
        If none exists, preserve the current est_unit_cost value during saves.
        """
        approved_cost = self._get_approved_analysis_unit_cost()
        if approved_cost is not None:
            self.est_unit_cost = approved_cost
            return

        if self.is_new():
            self.est_unit_cost = self.get("est_unit_cost") or 0

    def _get_approved_analysis_unit_cost(self):
        """Query approved BOQ Cost Analysis for total_unit_cost."""
        if not self.name or not frappe.db.exists("DocType", "BOQ Cost Analysis"):
            return None
        approved = current_boq_sql(
            """SELECT name FROM `tabBOQ Cost Analysis`
            WHERE boq_item = %s AND analysis_status = 'Approved' AND docstatus = 1
            ORDER BY name LIMIT 2 FOR UPDATE NOWAIT""",
            self.name,
        )
        if len(approved) > 1:
            frappe.throw(_("Multiple approved analyses require reconciliation before repricing this item."))
        if approved:
            analysis = frappe.get_doc("BOQ Cost Analysis", approved[0][0], for_update=True)
            if (
                getattr(analysis, "pricing_rule_version", None)
                and analysis.pricing_rule_version != PRICING_RULE
            ):
                frappe.throw(_("Legacy approved pricing requires review before repricing this item."))
            for field in PERCENT_FIELDS:
                self.set(field, analysis.get(field))
            return number(analysis.total_unit_cost, _("Approved direct unit cost"))
        return None

    # --- Step 5: Cost buildup ---
    def calculate_cost_buildup(self):
        """Compute overhead, profit, calculated sell price, and estimated line total."""
        factor = positive_factor(self.factor)
        (self.overhead_amount, self.profit_amount, self.tender_tax_amount, self.calculated_sell_price) = (
            tender_amounts(self.est_unit_cost, self.overhead_pct, self.profit_pct, self.tender_tax_pct)
        )
        self.est_line_total = (
            number(self.quantity, _("Quantity")) * number(self.est_unit_cost, _("Direct unit cost")) * factor
        )

    # --- Step 6: Line total ---
    def calculate_line_total(self):
        """Compute line_total = quantity × contract_unit_price × factor."""
        quantity = flt(self.quantity)
        price = flt(self.contract_unit_price)
        factor = positive_factor(self.factor)
        self.line_total = quantity * price * factor
        if (
            not self.last_quantity_revision
            and frappe.db.get_value("BOQ Header", self.boq_header, "status") != "Locked"
        ):
            # Before the first baseline there is no separate approved quantity.
            # Keep the current projection aligned with normal estimate edits.
            self.current_revised_qty = quantity
            self.current_revised_unit_price = price

    # --- Step 7: Output guards ---
    def validate_output_guards(self):
        """Defensively validate that all computed fields are non-negative."""
        output_fields = [
            "overhead_amount",
            "profit_amount",
            "tender_tax_amount",
            "calculated_sell_price",
            "est_line_total",
            "line_total",
        ]
        for field in output_fields:
            number(self.get(field), self.meta.get_label(field))


def on_doctype_update():
    frappe.db.add_index("BOQ Item", ["boq_header"])
