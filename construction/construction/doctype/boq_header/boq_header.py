import frappe
from frappe import _
from frappe.model.document import Document

from construction.api.scope_context_api import get_user_scope_context
from construction.services.boq_transactions import current_boq_sql, lock_boq_header, read_boq_totals
from construction.services.execution_mapping import enforce_boq_header_project_change_guard


class BOQHeader(Document):
    def before_print(self, print_settings):
        # WP03 BD-15: no mandate template grants print (see
        # ProgressMeasurement.before_print). Privileged actors unaffected.
        try:
            from construction.services import mandate_evaluator as _ev

            _probe = _ev.mandate_user_probe(frappe.session.user)
            _generic = _ev.GENERIC_DENIAL_EN
        except Exception:
            _probe = None
            _generic = "This record or action is unavailable."
        if _probe is None or _probe is True:
            frappe.throw(_(_generic), frappe.PermissionError)

    VALID_TRANSITIONS = {
        "Draft": "Pricing",
        "Pricing": "Frozen",
        "Frozen": "Locked",
    }

    def validate(self):
        self.validate_status_transition()
        self.validate_contract_mode_immutability()
        self.sync_project_from_scope_context()
        self.sync_project_name()
        enforce_boq_header_project_change_guard(self)
        self.calculate_total_value()

    def validate_contract_mode_immutability(self):
        if self.is_new() or not frappe.db.has_column("BOQ Header", "contract_mode"):
            return
        old_doc = self.get_doc_before_save()
        if not old_doc:
            return
        if old_doc.status == "Locked" and (old_doc.get("contract_mode") or "Private Fixed BOQ") != (
            self.get("contract_mode") or "Private Fixed BOQ"
        ):
            frappe.throw(
                _("Cannot change Contract Mode after BOQ Header is Locked."),
                frappe.ValidationError,
            )

    def sync_project_from_scope_context(self):
        try:
            scope_context_enabled = bool(
                frappe.db.get_single_value("Construction Settings", "enable_scope_context") or False
            )
        except Exception:
            scope_context_enabled = False

        if not scope_context_enabled:
            return

        scope_context = get_user_scope_context()
        scope_project = scope_context.project if scope_context else None

        if self.project:
            if (
                scope_project
                and self.project != scope_project
                and frappe.session.user != "Administrator"
                and not self.flags.ignore_permissions
                and "System Manager" not in frappe.get_roles()
            ):
                frappe.throw(
                    _(
                        "Cannot create BOQ Header for Project '{0}' outside active Scope Context '{1}'."
                    ).format(self.project, scope_project),
                    frappe.PermissionError,
                )
            return
        elif scope_project:
            self.project = scope_project
            return

        frappe.throw(
            _("Project comes from Scope Context. Set a Project in the top bar before creating a BOQ Header.")
        )

    def sync_project_name(self):
        if not self.project:
            self.project_name = None
            return

        project = frappe.get_all(
            "Project",
            filters={"name": self.project},
            fields=["project_name"],
            limit=1,
        )
        if not project:
            frappe.throw(_("Project {0} does not exist.").format(self.project))

        self.project_name = project[0].project_name or self.project

    def _save(self, *args, **kwargs):
        if self.get("__islocal") or not self.get("name") or self.status != "Locked":
            return super()._save(*args, **kwargs)

        save_point = f"boq_header_lock_{frappe.generate_hash(length=8)}"
        frappe.db.savepoint(save_point)
        try:
            return super()._save(*args, **kwargs)
        except Exception:
            frappe.db.rollback(save_point=save_point)
            old_doc = self.get_doc_before_save()
            if old_doc:
                self.status = old_doc.status
                self.locked_by = old_doc.get("locked_by")
                self.locked_date = old_doc.get("locked_date")
                if old_doc.get("modified"):
                    self.modified = old_doc.modified
            raise

    def on_update(self):
        if self.status == "Locked":
            old_status = self.get_doc_before_save().status if self.get_doc_before_save() else "Draft"
            if old_status != "Locked":
                # Create baseline quantity revisions before recording lock metadata
                from construction.services.quantity_revisions import create_lock_baseline

                try:
                    result = create_lock_baseline(self.name)
                except Exception:
                    self.db_set("status", old_status, update_modified=False)
                    self.status = old_status
                    raise
                if not isinstance(result, dict) or not result.get("success"):
                    self.db_set("status", old_status, update_modified=False)
                    self.status = old_status
                    frappe.throw(_("No BOQ items found for this header."), frappe.ValidationError)
                self.db_set("locked_by", frappe.session.user, update_modified=False)
                self.db_set("locked_date", frappe.utils.now(), update_modified=False)

    def _validate_lock_baseline_items(self):
        lock_boq_header(self.name)
        has_var_col = frappe.db.has_column("BOQ Item", "is_variation_item")
        query = (
            "SELECT name FROM `tabBOQ Item` WHERE boq_header = %s AND docstatus < 2 "
            "AND COALESCE(is_variation_item, 0) = 0 LIMIT 1 FOR UPDATE NOWAIT"
            if has_var_col
            else "SELECT name FROM `tabBOQ Item` WHERE boq_header = %s AND docstatus < 2 LIMIT 1 FOR UPDATE NOWAIT"
        )
        if not current_boq_sql(query, self.name):
            frappe.throw(_("No BOQ items found for this header."), frappe.ValidationError)

    def validate_status_transition(self):
        if self.is_new():
            if self.status == "Locked":
                frappe.throw(_("No BOQ items found for this header."), frappe.ValidationError)
            return
        old_doc = self.get_doc_before_save()
        old_status = old_doc.status if old_doc else "Draft"
        if old_status != self.status:
            if self.VALID_TRANSITIONS.get(old_status) != self.status:
                frappe.throw(_("Status can only move forward: Draft → Pricing → Frozen → Locked."))
            if self.status == "Locked":
                self._validate_lock_baseline_items()

    def calculate_total_value(self):
        """Compute all Phase 1 roll-up totals including total_revised_value and total_revised_budget_cost.

        Variation items are excluded from contract totals but included in revised totals.
        """
        if self.is_new():
            self.total_contract_value = 0
            self.total_estimated_value = 0
            self.total_budgeted_cost = 0
            self.total_revised_value = 0
            if frappe.db.has_column("BOQ Header", "total_revised_budget_cost"):
                self.total_revised_budget_cost = 0
            return
        totals = read_boq_totals(self.name)
        (
            self.total_contract_value,
            self.total_estimated_value,
            self.total_budgeted_cost,
            self.total_revised_value,
        ) = totals[:4]
        if frappe.db.has_column("BOQ Header", "total_revised_budget_cost") and len(totals) > 4:
            self.total_revised_budget_cost = totals[4]

    def recalculate_phase1_totals(self):
        """Recalculate all Phase 1 roll-up totals from BOQ Items.
        Called by BOQ Item on_update and after_delete.
        Uses a guarded current read and db_set to avoid triggering a full save cycle.

        Variation items are excluded from contract totals but included in revised totals.
        """
        totals = read_boq_totals(self.name)
        updates = dict(
            zip(
                (
                    "total_contract_value",
                    "total_estimated_value",
                    "total_budgeted_cost",
                    "total_revised_value",
                ),
                totals[:4],
                strict=True,
            )
        )
        if frappe.db.has_column("BOQ Header", "total_revised_budget_cost") and len(totals) > 4:
            updates["total_revised_budget_cost"] = totals[4]
        self.db_set(updates, update_modified=False)
        self.recalculate_structure_rollups()

    def recalculate_structure_rollups(self):
        """Sync BOQ Structure row roll-up fields for list/tree display.

        Aligns BOQ Structure contract/budget totals with BOQ Header (excluding variation items)
        and computes total_revised_value across all items using the unified banded valuation.
        """
        from construction.services.boq_valuation import item_revised_value_sql

        if not self.name:
            return

        lock_boq_header(self.name)
        has_struct_revised = frappe.db.has_column("BOQ Structure", "total_revised_value")
        has_bands = frappe.db.has_column("BOQ Item", "current_rate_bands_json")
        has_val = frappe.db.has_column("BOQ Item", "current_revised_value")
        revised_expr = (
            item_revised_value_sql(alias="i")
            if (has_bands and has_val)
            else "COALESCE(i.current_revised_qty, i.quantity) * COALESCE(i.current_revised_unit_price, i.contract_unit_price) * COALESCE(i.factor, 1.0)"
        )
        set_revised = ", target.total_revised_value = agg.total_revised_value" if has_struct_revised else ""
        # SQL fragments are fixed schema-dependent constants; values use bound parameters.
        frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
            f"""
            UPDATE `tabBOQ Structure` target
            JOIN (
                SELECT
                    s.name AS structure_name,
                    COUNT(DISTINCT i.name) AS item_count,
                    COALESCE(
                        SUM(
                            CASE
                                WHEN i.docstatus < 2 AND COALESCE(i.is_variation_item, 0) = 0 THEN i.line_total
                                ELSE 0
                            END
                        ),
                        0
                    ) AS total_contract_value,
                    COALESCE(
                        SUM(
                            CASE
                                WHEN i.docstatus < 2 AND COALESCE(i.is_variation_item, 0) = 0
                                THEN i.quantity * i.est_unit_cost * COALESCE(i.factor, 1.0)
                                ELSE 0
                            END
                        ),
                        0
                    ) AS total_budgeted_cost,
                    COALESCE(
                        SUM(
                            CASE
                                WHEN i.docstatus < 2 THEN {revised_expr}
                                ELSE 0
                            END
                        ),
                        0
                    ) AS total_revised_value
                FROM `tabBOQ Structure` s
                LEFT JOIN `tabBOQ Structure` d
                    ON d.boq_header = s.boq_header
                   AND d.lft >= s.lft
                   AND d.rgt <= s.rgt
                   AND d.docstatus < 2
                LEFT JOIN `tabBOQ Item` i
                    ON i.structure = d.name
                   AND i.docstatus < 2
                WHERE s.boq_header = %(header)s
                  AND s.docstatus < 2
                GROUP BY s.name
            ) agg ON target.name = agg.structure_name
            SET target.item_count = agg.item_count,
                target.total_contract_value = agg.total_contract_value,
                target.total_budgeted_cost = agg.total_budgeted_cost
                {set_revised}
            """,
            {"header": self.name},
        )
