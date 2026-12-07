from copy import copy
from decimal import Decimal, InvalidOperation

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, getdate, nowdate

from construction.services.boq_operational import (
    TOLERANCE,
    get_effective_planning_qty,
    get_latest_effective_scope_revision,
)
from construction.services.progress_measurement import (
    VALID_MEASUREMENT_TYPES,
    _get_allowed_execution_nodes_for_user,
    _get_visible_accepted_item_total_qty,
    _get_visible_accepted_target_qty,
    compute_line_delta,
    enforce_site_measurement_authority,
    get_accepted_reversals_for_line,
    is_pm_transition_guard,
    item_has_active_stages,
    resolve_reference_line,
    validate_supporting_evidence,
)


class ProgressMeasurement(Document):
    def apply_fieldlevel_read_permissions(self):
        """Keep accepted aggregate snapshots private from partially scoped readers.

        Desk and both document REST APIs call this on the response document.  Do
        not change the stored snapshots: acceptance and caches use those values.
        """
        super().apply_fieldlevel_read_permissions()
        user = frappe.session.user
        if user == "Administrator" or self.status != "Accepted":
            return

        pm_perm_cache = {}
        target_partial = {}
        item_partial = {}
        has_hidden_aggregates = False
        for line in self.lines or []:
            if not line.boq_item:
                continue
            target = (line.boq_item, line.boq_item_stage or None)
            if target not in target_partial:
                _, target_partial[target] = _get_visible_accepted_target_qty(
                    user, *target, pm_perm_cache=pm_perm_cache
                )
            if line.boq_item not in item_partial:
                _, item_partial[line.boq_item] = _get_visible_accepted_item_total_qty(
                    user, line.boq_item, pm_perm_cache=pm_perm_cache
                )
            if target_partial[target]:
                fields = ["previous_accepted_qty", "resulting_cumulative_qty"]
                # Both entry modes encode the resulting cumulative quantity.
                if line.entry_mode in ("Cumulative", "Percent of Stage Planned"):
                    fields.append("entered_value")
                for field in fields:
                    line.set(field, "XXXXXXXX")
                line.flags.masked_fieldnames = set(line.flags.get("masked_fieldnames") or ()) | set(fields)
                has_hidden_aggregates = True
            if item_partial[line.boq_item]:
                line.set("exceeds_approved_scope", "XXXXXXXX")
                line.flags.masked_fieldnames = set(line.flags.get("masked_fieldnames") or ()) | {
                    "exceeds_approved_scope"
                }
                has_hidden_aggregates = True

        if has_hidden_aggregates:
            # Desk includes raw Version JSON in docinfo after this method.  Use
            # a per-document metadata copy so historical versions cannot bypass
            # the response mask and the shared metadata cache stays untouched.
            self.meta = copy(self.meta)
            self.meta.track_changes = 0

    FROZEN_HEADER_FIELDS = (
        "project",
        "boq_header",
        "measurement_type",
        "measurement_date",
        "period_cutoff_date",
        "execution_node_filter",
        "supporting_evidence",
        "notes",
        "status",
        "cutover_key",
        "is_system_opening",
        "imported_by",
        "imported_on",
        "submitted_by",
        "submitted_on",
        "qs_reviewed_by",
        "qs_reviewed_on",
        "qs_accepted_by",
        "qs_accepted_on",
        "rejection_reason",
    )

    def validate(self):
        if self._is_opening_cutover_insert():
            return
        self.validate_terminal_and_submitted_immutability()
        prev = self.get_doc_before_save()
        if prev and prev.status in ("Accepted", "Rejected"):
            return
        if prev and prev.status == "Submitted" and not is_pm_transition_guard(self.name):
            return
        self.validate_status_transition()
        self.validate_context_and_dates()
        validate_supporting_evidence(self)
        # During QS accept/reject transition, the service already validated & updated lines under lock
        if not (is_pm_transition_guard(self.name) and self.status in ("Accepted", "Rejected")):
            self.sync_and_validate_lines()

    def _is_opening_cutover_insert(self):
        return bool(
            self.is_new()
            and self.measurement_type == "Opening Measurement"
            and is_pm_transition_guard("__OPENING_CUTOVER__")
        )

    @staticmethod
    def _line_snapshot_tuple(row):
        return (
            row.boq_item or "",
            row.boq_structure or "",
            row.boq_item_stage or "",
            row.execution_node or "",
            row.uom or "",
            row.entry_mode or "",
            round(flt(row.entered_value), 6),
            round(flt(row.previous_accepted_qty), 6),
            round(flt(row.period_qty_delta), 6),
            round(flt(row.resulting_cumulative_qty), 6),
            round(flt(row.stage_planned_qty_snapshot), 6),
            row.source_drawing_revision or "",
            row.pricing_revision_snapshot or "",
            cint(row.exceeds_approved_scope),
            row.reference_measurement or "",
            row.reference_measurement_line or "",
            row.adjustment_reason or "",
            row.opening_target_key or "",
            row.get("location_ref") or "",
            ""
            if row.get("percent_retention") in (None, "")
            else str(Decimal(str(row.get("percent_retention")))),
            row.get("retention_note_ref") or "",
            cint(row.get("reference_rate_is_explicit")),
            None
            if not cint(row.get("reference_rate_is_explicit")) or row.get("reference_rate") in (None, "")
            else Decimal(str(row.get("reference_rate"))),
            row.remarks or "",
        )

    def _compare_field_changed(self, fieldname, before, after):
        field = self.meta.get_field(fieldname)
        if field and field.fieldtype in ("Float", "Currency", "Percent", "Check"):
            try:
                return abs(Decimal(str(before or 0)) - Decimal(str(after or 0))) > Decimal("0.000001")
            except (InvalidOperation, ValueError):
                return True
        return str(before or "") != str(after or "")

    def validate_terminal_and_submitted_immutability(self):
        prev = self.get_doc_before_save()
        if not prev:
            return
        if prev.status in ("Accepted", "Rejected"):
            for fieldname in self.FROZEN_HEADER_FIELDS:
                if self._compare_field_changed(fieldname, prev.get(fieldname), self.get(fieldname)):
                    label = self.meta.get_label(fieldname) or fieldname
                    frappe.throw(
                        _("Cannot modify field '{0}' on a {1} Progress Measurement.").format(
                            label, prev.status
                        ),
                        frappe.ValidationError,
                    )
            prev_lines = [self._line_snapshot_tuple(r) for r in (prev.lines or [])]
            curr_lines = [self._line_snapshot_tuple(r) for r in (self.lines or [])]
            if prev_lines != curr_lines:
                frappe.throw(
                    _("Cannot modify lines on a {0} Progress Measurement.").format(prev.status),
                    frappe.ValidationError,
                )
            # Frappe's v1 update and client.set_value return the server-loaded
            # document without applying read masks, even after a no-op save.
            if prev.status == "Accepted" and frappe.session.user != "Administrator":
                pm_perm_cache = {}
                for item in {row.boq_item for row in prev.lines or [] if row.boq_item}:
                    _visible_total, partial = _get_visible_accepted_item_total_qty(
                        frappe.session.user, item, pm_perm_cache=pm_perm_cache
                    )
                    if partial:
                        frappe.throw(
                            _("Cannot save an Accepted Progress Measurement with restricted balances."),
                            frappe.PermissionError,
                        )
            return

        if prev.status == "Submitted" and not is_pm_transition_guard(self.name):
            # Freeze all submitted content and evidence against ordinary saves
            for fieldname in self.FROZEN_HEADER_FIELDS:
                if self._compare_field_changed(fieldname, prev.get(fieldname), self.get(fieldname)):
                    label = self.meta.get_label(fieldname) or fieldname
                    frappe.throw(
                        _(
                            "Cannot modify field '{0}' on a Submitted Progress Measurement. Use QS Accept or Reject."
                        ).format(label),
                        frappe.ValidationError,
                    )
            prev_lines = [self._line_snapshot_tuple(r) for r in (prev.lines or [])]
            curr_lines = [self._line_snapshot_tuple(r) for r in (self.lines or [])]
            if prev_lines != curr_lines:
                frappe.throw(
                    _("Cannot modify lines on a Submitted Progress Measurement. Use QS Accept or Reject."),
                    frappe.ValidationError,
                )

    def validate_status_transition(self):
        if not self.status:
            self.status = "Draft"
        guarded = is_pm_transition_guard(self.name)
        if self.status in ("Submitted", "Accepted", "Rejected"):
            if not guarded:
                frappe.throw(
                    _(
                        "Progress Measurement status '{0}' can only be set by the governed workflow action."
                    ).format(self.status),
                    frappe.ValidationError,
                )
            return

        # Draft: server-owned audit & cutover fields must remain blank
        for audit_field in (
            "is_system_opening",
            "imported_by",
            "imported_on",
            "submitted_by",
            "submitted_on",
            "qs_reviewed_by",
            "qs_reviewed_on",
            "qs_accepted_by",
            "qs_accepted_on",
            "rejection_reason",
            "cutover_key",
        ):
            if self.get(audit_field):
                frappe.throw(
                    _("Workflow audit field '{0}' is managed by the Progress Measurement service.").format(
                        self.meta.get_label(audit_field) or audit_field
                    ),
                    frappe.ValidationError,
                )

    def validate_context_and_dates(self):
        if self.measurement_type not in VALID_MEASUREMENT_TYPES:
            frappe.throw(
                _("Invalid Measurement Type '{0}'.").format(self.measurement_type),
                frappe.ValidationError,
            )
        if not self.boq_header:
            frappe.throw(_("BOQ Header is required."), frappe.ValidationError)

        header = enforce_site_measurement_authority(self.boq_header, project=self.project or None)
        self.project = header.project

        if not self.measurement_date:
            self.measurement_date = nowdate()
        if not self.period_cutoff_date:
            self.period_cutoff_date = self.measurement_date
        if getdate(self.measurement_date) > getdate(self.period_cutoff_date):
            frappe.throw(
                _("Measurement Date ({0}) cannot be after Period Cutoff Date ({1}).").format(
                    self.measurement_date, self.period_cutoff_date
                ),
                frappe.ValidationError,
            )

        if self.execution_node_filter:
            allowed_nodes = _get_allowed_execution_nodes_for_user(frappe.session.user)
            if allowed_nodes is not None and self.execution_node_filter not in allowed_nodes:
                frappe.throw(
                    _("Not permitted to access Execution Location '{0}'.").format(self.execution_node_filter),
                    frappe.PermissionError,
                )
            node_proj = frappe.db.get_value("Execution Breakdown Node", self.execution_node_filter, "project")
            if not node_proj or node_proj != self.project:
                frappe.throw(
                    _("Execution Location Filter '{0}' does not belong to Project '{1}'.").format(
                        self.execution_node_filter, self.project
                    ),
                    frappe.ValidationError,
                )

    def sync_and_validate_lines(self):
        if not self.lines:
            frappe.throw(
                _("Progress Measurement must contain at least one measurement line."),
                frappe.ValidationError,
            )

        user = frappe.session.user
        pm_perm_cache: dict[str, bool] = {}
        allowed_nodes = _get_allowed_execution_nodes_for_user(user)
        seen_targets = set()
        delta_by_item: dict[str, float] = {}
        reversal_by_ref_line: dict[str, float] = {}

        prev_doc = self.get_doc_before_save()
        prev_lines_by_name = {r.name: r for r in (prev_doc.lines or ()) if r.get("name")} if prev_doc else {}
        for idx, line in enumerate(self.lines, start=1):
            if line.opening_target_key:
                frappe.throw(
                    _("Row {0}: Opening Target Key is managed by the cutover service.").format(idx),
                    frappe.ValidationError,
                )
            line.opening_target_key = None

            ref_line = None
            if self.measurement_type == "Dated Adjustment / Correction":
                ref_line = resolve_reference_line(self, line, idx)
                # Inherit exact (boq_item, boq_item_stage) from original Accepted line
                line.boq_item = ref_line.boq_item
                line.boq_item_stage = (ref_line.boq_item_stage or "").strip() or None
                line.reference_measurement_line = ref_line.name
                if not (line.adjustment_reason or "").strip():
                    frappe.throw(
                        _("Row {0}: Adjustment Reason is required for Dated Adjustment / Correction.").format(
                            idx
                        ),
                        frappe.ValidationError,
                    )
            else:
                if (line.reference_measurement or "").strip() or (
                    line.reference_measurement_line or ""
                ).strip():
                    frappe.throw(
                        _(
                            "Row {0}: Reference Measurement is only allowed on Dated Adjustment / Correction sheets."
                        ).format(idx),
                        frappe.ValidationError,
                    )

            if not (line.boq_item or "").strip():
                frappe.throw(_("Row {0}: BOQ Item is required.").format(idx), frappe.ValidationError)

            item = frappe.db.get_value(
                "BOQ Item",
                line.boq_item,
                [
                    "name",
                    "boq_header",
                    "structure",
                    "unit",
                    "planned_execution_node",
                    "last_quantity_revision",
                ],
                as_dict=True,
            )
            if not item:
                frappe.throw(
                    _("Row {0}: BOQ Item '{1}' does not exist.").format(idx, line.boq_item),
                    frappe.DoesNotExistError,
                )
            if item.boq_header != self.boq_header:
                frappe.throw(
                    _("Row {0}: BOQ Item '{1}' does not belong to BOQ Header '{2}'.").format(
                        idx, line.boq_item, self.boq_header
                    ),
                    frappe.ValidationError,
                )

            stage_id = (line.boq_item_stage or "").strip() or None
            if self.measurement_type != "Dated Adjustment / Correction":
                has_active = item_has_active_stages(item.name)
                if has_active and not stage_id:
                    frappe.throw(
                        _("Row {0}: BOQ Item '{1}' has active stages — select a BOQ Item Stage.").format(
                            idx, item.name
                        ),
                        frappe.ValidationError,
                    )
                if not has_active and stage_id:
                    frappe.throw(
                        _("Row {0}: BOQ Item '{1}' is un-staged — leave BOQ Item Stage blank.").format(
                            idx, item.name
                        ),
                        frappe.ValidationError,
                    )

            stage_planned = 0.0
            exec_node = item.planned_execution_node or None
            if stage_id:
                st_cols = ["boq_item", "boq_header", "planned_qty", "execution_node"]
                if frappe.db.has_column("BOQ Item Stage", "stage_plan_status"):
                    st_cols.append("stage_plan_status")
                st_row = frappe.db.get_value("BOQ Item Stage", stage_id, st_cols, as_dict=True)
                if not st_row or st_row.boq_item != item.name or st_row.boq_header != self.boq_header:
                    frappe.throw(
                        _("Row {0}: BOQ Item Stage '{1}' does not belong to BOQ Item '{2}'.").format(
                            idx, stage_id, item.name
                        ),
                        frappe.ValidationError,
                    )
                if (
                    self.measurement_type != "Dated Adjustment / Correction"
                    and (st_row.get("stage_plan_status") or "Active") == "Omitted / Closed"
                ):
                    frappe.throw(
                        _("Row {0}: BOQ Item Stage '{1}' is Omitted / Closed.").format(idx, stage_id),
                        frappe.ValidationError,
                    )
                stage_planned = flt(st_row.planned_qty)
                exec_node = st_row.execution_node or None

            if exec_node and allowed_nodes is not None and exec_node not in allowed_nodes:
                frappe.throw(
                    _("Not permitted to access Execution Location '{0}'.").format(exec_node),
                    frappe.PermissionError,
                )

            target_key = (item.name, stage_id or "")
            if target_key in seen_targets:
                frappe.throw(
                    _("Duplicate target ({0}, {1}) in Progress Measurement.").format(
                        item.name, stage_id or _("Direct Item")
                    ),
                    frappe.ValidationError,
                )
            seen_targets.add(target_key)

            vis_prev, is_partial = _get_visible_accepted_target_qty(
                user, item.name, stage_id, pm_perm_cache=pm_perm_cache
            )
            if is_partial:
                if line.entry_mode in ("Cumulative", "Percent of Stage Planned"):
                    frappe.throw(
                        _(
                            "Row {0}: Entry Mode '{1}' requires read access to all accepted Progress Measurements for this target."
                        ).format(idx, line.entry_mode),
                        frappe.PermissionError,
                    )
                if self.measurement_type == "Dated Adjustment / Correction":
                    frappe.throw(
                        _(
                            "Row {0}: Dated Adjustment / Correction requires read access to all accepted Progress Measurements for this target."
                        ).format(idx),
                        frappe.PermissionError,
                    )
            prev_accepted = vis_prev
            delta = compute_line_delta(
                line.entry_mode,
                line.entered_value,
                prev_accepted,
                stage_planned,
                bool(stage_id),
                idx,
            )

            if self.measurement_type == "Dated Adjustment / Correction":
                if delta >= -TOLERANCE:
                    frappe.throw(
                        _(
                            "Row {0}: Dated Adjustment / Correction must have a negative quantity delta."
                        ).format(idx),
                        frappe.ValidationError,
                    )
                already_rev = get_accepted_reversals_for_line(ref_line.name)
                pending_rev = reversal_by_ref_line.get(ref_line.name, 0.0)
                if already_rev + pending_rev + abs(delta) > flt(ref_line.period_qty_delta) + TOLERANCE:
                    remaining = max(0.0, flt(ref_line.period_qty_delta) - already_rev - pending_rev)
                    frappe.throw(
                        _(
                            "Row {0}: Cumulative reversals ({1}) exceed the remaining quantity ({2}) of referenced line '{3}'."
                        ).format(idx, already_rev + pending_rev + abs(delta), remaining, ref_line.name),
                        frappe.ValidationError,
                    )
                reversal_by_ref_line[ref_line.name] = pending_rev + abs(delta)
            else:
                if delta <= TOLERANCE:
                    frappe.throw(
                        _("Row {0}: Period quantity delta must be positive for '{1}'.").format(
                            idx, self.measurement_type
                        ),
                        frappe.ValidationError,
                    )

            resulting = prev_accepted + delta
            if resulting < -TOLERANCE:
                frappe.throw(
                    _("Row {0}: Resulting cumulative quantity ({1}) cannot be negative.").format(
                        idx, resulting
                    ),
                    frappe.ValidationError,
                )
            if abs(resulting) <= TOLERANCE:
                resulting = 0.0

            scope_rev = get_latest_effective_scope_revision(item.name)
            line.boq_structure = item.structure
            line.uom = item.unit
            line.execution_node = exec_node
            line.stage_planned_qty_snapshot = stage_planned
            line.source_drawing_revision = scope_rev.name if scope_rev else None
            line.pricing_revision_snapshot = item.last_quantity_revision or None
            line.previous_accepted_qty = prev_accepted
            line.period_qty_delta = delta
            line.resulting_cumulative_qty = resulting

            raw_ret = line.get("percent_retention")
            if raw_ret is not None and raw_ret != "":
                try:
                    ret_dec = Decimal(str(raw_ret))
                except (InvalidOperation, ValueError):
                    frappe.throw(
                        _("Row {0}: Progress Deduction % must be numeric.").format(idx),
                        frappe.ValidationError,
                    )
                if not ret_dec.is_finite() or ret_dec < Decimal("0") or ret_dec > Decimal("100"):
                    frappe.throw(
                        _("Row {0}: Progress Deduction % must be between 0 and 100.").format(idx),
                        frappe.ValidationError,
                    )

            prev_line = prev_lines_by_name.get(line.get("name")) if line.get("name") else None
            prev_explicit = cint(prev_line.get("reference_rate_is_explicit")) if prev_line is not None else 0
            explicit_flag = cint(line.get("reference_rate_is_explicit"))
            raw_rate = line.get("reference_rate")
            if raw_rate is None or raw_rate == "":
                if explicit_flag == 1 and prev_explicit == 0:
                    line.reference_rate = 0
                    line.reference_rate_is_explicit = 1
                else:
                    line.reference_rate_is_explicit = 0
            else:
                try:
                    rate_dec = Decimal(str(raw_rate))
                except (InvalidOperation, ValueError):
                    frappe.throw(
                        _("Row {0}: Node Reference Rate must be numeric.").format(idx),
                        frappe.ValidationError,
                    )
                if not rate_dec.is_finite() or rate_dec < Decimal("0"):
                    frappe.throw(
                        _("Row {0}: Node Reference Rate cannot be negative.").format(idx),
                        frappe.ValidationError,
                    )
                if rate_dec > Decimal("0"):
                    line.reference_rate_is_explicit = 1
                elif prev_line is None:
                    line.reference_rate_is_explicit = 1
                else:
                    line.reference_rate_is_explicit = 1 if explicit_flag else 0

            delta_by_item[item.name] = delta_by_item.get(item.name, 0.0) + delta

        # Preview whole-item over-scope exposure using caller-visible accepted work
        item_exposure = {}
        for item_name, item_delta in delta_by_item.items():
            vis_item_total, _item_partial = _get_visible_accepted_item_total_qty(
                user, item_name, pm_perm_cache=pm_perm_cache
            )
            projected = max(0.0, vis_item_total + item_delta)
            eff_approved = flt(get_effective_planning_qty(item_name))
            item_exposure[item_name] = 1 if projected > eff_approved + TOLERANCE else 0

        for line in self.lines:
            line.exceeds_approved_scope = item_exposure.get(line.boq_item, 0)

    def on_trash(self):
        if self.status in ("Submitted", "Accepted", "Rejected"):
            frappe.throw(
                _("{0} Progress Measurement {1} cannot be deleted.").format(self.status, self.name),
                frappe.ValidationError,
            )


def on_doctype_update():
    frappe.db.add_index("Progress Measurement", ["boq_header", "status"])
    frappe.db.add_index("Progress Measurement", ["project", "period_cutoff_date"])
    if frappe.db.table_exists("Progress Measurement Line"):
        from construction.construction.doctype.progress_measurement_line.progress_measurement_line import (
            ensure_measurement_line_indexes,
        )

        ensure_measurement_line_indexes()
