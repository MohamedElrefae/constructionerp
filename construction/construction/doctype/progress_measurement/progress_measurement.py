from copy import copy
from decimal import Decimal, InvalidOperation

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, getdate, nowdate

from construction.services import location_measurement_rules as lm_rules
from construction.services.boq_operational import (
    TOLERANCE,
    get_effective_planning_qty,
    get_latest_effective_scope_revision,
)
from construction.services.progress_measurement import (
    VALID_MEASUREMENT_TYPES,
    _assert_line_baseline_current,
    _get_allowed_execution_nodes_for_user,
    _get_visible_accepted_item_total_qty,
    _get_visible_accepted_target_decimal,
    _get_visible_accepted_target_qty,
    _has_pm_location_column,
    _resolve_line_context,
    compute_line_values,
    enforce_site_measurement_authority,
    get_accepted_reversals_for_line,
    is_pm_transition_guard,
    item_has_active_stages,
    resolve_reference_line,
    validate_supporting_evidence,
)


class ProgressMeasurement(Document):
    def before_print(self, print_settings):
        # WP03 BD-15: no mandate template grants print. Frappe's
        # printview accepts read OR print permission, so a mandate
        # user's allowed read would otherwise pass printview; enforce
        # the print denial here (both classic and standalone print
        # paths run before_print). Privileged actors are unaffected.
        try:
            from construction.services import mandate_evaluator as _ev

            _probe = _ev.mandate_user_probe(frappe.session.user)
            _generic = _ev.GENERIC_DENIAL_EN
        except Exception:
            _probe = None
            _generic = "This record or action is unavailable."
        if _probe is None or _probe is True:
            frappe.throw(_(_generic), frappe.PermissionError)

    def apply_fieldlevel_read_permissions(self):
        """Keep accepted aggregate snapshots private from partially scoped readers.

        Desk and both document REST APIs call this on the response document.  Do
        not change the stored snapshots: acceptance and caches use those values.
        """
        super().apply_fieldlevel_read_permissions()
        user = frappe.session.user
        if user == "Administrator":
            return
        # Restricted villa users never receive rows for hidden Project
        # Locations (F1-R02) on any Progress Measurement response.
        if _has_pm_location_column():
            try:
                from construction.services.project_location_access import visible_location_names

                visible_names = visible_location_names(user, self.project, self.boq_header)
            except Exception:
                visible_names = set()
            if visible_names is not None:
                allowed = set(visible_names)
                filtered = [
                    line
                    for line in (self.lines or [])
                    if not lm_rules.normalize_location(line.get("project_location"))
                    or lm_rules.normalize_location(line.get("project_location")) in allowed
                ]
                if len(filtered) != len(self.lines or []):
                    self.lines = filtered
        if self.status != "Accepted":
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
                fields = [
                    "previous_accepted_qty",
                    "resulting_cumulative_qty",
                    "entered_value_raw",
                    "basis_qty_snapshot",
                ]
                # All cumulative target modes encode the resulting quantity.
                if line.entry_mode in (
                    "Cumulative",
                    "Percent of Item Planned",
                    "Percent of Stage Planned",
                    "Percent of Unit Item Plan",
                    "Percent of Unit Stage Plan",
                ):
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
            row.get("project_location") or "",
            row.execution_node or "",
            row.uom or "",
            row.entry_mode or "",
            row.get("entered_value_raw") or "",
            cint(row.get("is_explicit_zero")),
            round(flt(row.entered_value), 6),
            round(flt(row.previous_accepted_qty), 6),
            round(flt(row.period_qty_delta), 6),
            round(flt(row.resulting_cumulative_qty), 6),
            round(flt(row.stage_planned_qty_snapshot), 6),
            round(flt(row.get("basis_qty_snapshot")), 6),
            cint(row.get("measurement_policy_version")),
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
            cint(row.get("retention_is_explicit")),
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
                # Inherit exact (boq_item, boq_item_stage, project_location) from original Accepted line
                line.boq_item = ref_line.boq_item
                line.boq_item_stage = (ref_line.boq_item_stage or "").strip() or None
                if _has_pm_location_column():
                    ref_location = (
                        ref_line.get("project_location")
                        if isinstance(ref_line, dict)
                        else getattr(ref_line, "project_location", None)
                    )
                    line.project_location = lm_rules.normalize_location(ref_location) or None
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

            ctx = _resolve_line_context(
                self,
                line,
                idx,
                user=user,
                allowed_nodes=allowed_nodes,
                locking=False,
            )
            item = ctx["item"]
            stage_id = ctx["stage_id"]
            policy = ctx["policy"]
            policy_mode = ctx["policy_mode"]
            project_location = ctx["project_location"]
            target_key = (item["name"], stage_id or "", project_location or "")
            if target_key in seen_targets:
                target_label = stage_id or _("Direct Item")
                if project_location:
                    target_label = f"{target_label} / {ctx['unit_code'] or project_location}"
                frappe.throw(
                    _("Duplicate target ({0}, {1}) in Progress Measurement.").format(
                        item["name"], target_label
                    ),
                    frappe.ValidationError,
                )
            seen_targets.add(target_key)

            vis_prev, is_partial = _get_visible_accepted_target_decimal(
                user,
                item["name"],
                stage_id,
                project_location=project_location or None,
                pm_perm_cache=pm_perm_cache,
            )
            if is_partial:
                if line.entry_mode in (
                    "Cumulative",
                    "Percent of Item Planned",
                    "Percent of Stage Planned",
                    "Percent of Unit Item Plan",
                    "Percent of Unit Stage Plan",
                ):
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

            existing_prev_line = prev_lines_by_name.get(line.get("name")) if line.get("name") else None
            if existing_prev_line is not None:
                _assert_line_baseline_current(
                    existing_prev_line,
                    idx,
                    ctx,
                    vis_prev,
                    compare_legacy_prior=True,
                    entry_mode_override=line.entry_mode,
                    measurement_type=self.measurement_type,
                )

            raw_value = getattr(line, "entered_value_raw", None)
            if policy is not None and (raw_value is None or str(raw_value).strip() == ""):
                raw_value = line.entered_value
            computed = compute_line_values(
                line.entry_mode,
                line.entered_value,
                vis_prev,
                ctx["stage_planned"],
                bool(stage_id),
                idx,
                entered_value_raw=raw_value,
                basis_qty=ctx["basis"],
                policy_mode=policy_mode,
                project_location=project_location,
                measurement_type=self.measurement_type,
            )
            delta_dec = computed["delta"]
            delta = float(delta_dec)
            prev_dec = computed["previous_accepted_qty"]
            resulting_dec = computed["resulting_cumulative_qty"]
            resulting = float(resulting_dec)
            legacy_path = bool(computed.get("legacy_path"))

            if self.measurement_type == "Dated Adjustment / Correction":
                if delta_dec >= lm_rules.ZERO:
                    frappe.throw(
                        _(
                            "Row {0}: Dated Adjustment / Correction must have a negative quantity delta."
                        ).format(idx),
                        frappe.ValidationError,
                    )
                already_rev = get_accepted_reversals_for_line(ref_line.name)
                pending_rev = reversal_by_ref_line.get(ref_line.name, 0.0)
                if legacy_path:
                    if already_rev + pending_rev + abs(delta) > flt(ref_line.period_qty_delta) + TOLERANCE:
                        remaining = max(0.0, flt(ref_line.period_qty_delta) - already_rev - pending_rev)
                        frappe.throw(
                            _(
                                "Row {0}: Cumulative reversals ({1}) exceed the remaining quantity ({2}) of referenced line '{3}'."
                            ).format(
                                idx,
                                already_rev + pending_rev + abs(delta),
                                remaining,
                                ref_line.name,
                            ),
                            frappe.ValidationError,
                        )
                else:
                    try:
                        original = lm_rules.database_decimal(
                            ref_line.period_qty_delta, "Referenced line quantity"
                        )
                        already_dec = lm_rules.database_decimal(already_rev, "Accepted reversals")
                        pending_dec = lm_rules.database_decimal(pending_rev, "Pending reversals")
                        new_abs = abs(delta_dec)
                        total_reversed = (already_dec + pending_dec + new_abs).quantize(lm_rules.TWO_PLACES)
                        if total_reversed > original:
                            remaining = max(
                                lm_rules.ZERO,
                                (original - already_dec - pending_dec).quantize(lm_rules.TWO_PLACES),
                            )
                            frappe.throw(
                                _(
                                    "Row {0}: Cumulative reversals ({1}) exceed the remaining quantity ({2}) of referenced line '{3}'."
                                ).format(
                                    idx,
                                    lm_rules.format_2dp(total_reversed),
                                    lm_rules.format_2dp(remaining),
                                    ref_line.name,
                                ),
                                frappe.ValidationError,
                            )
                    except lm_rules.MeasurementRuleError as exc:
                        frappe.throw(_("Row {0}: {1}").format(idx, exc.message), frappe.ValidationError)
                reversal_by_ref_line[ref_line.name] = pending_rev + abs(delta)
            else:
                if legacy_path:
                    if delta <= TOLERANCE:
                        frappe.throw(
                            _("Row {0}: Period quantity delta must be positive for '{1}'.").format(
                                idx, self.measurement_type
                            ),
                            frappe.ValidationError,
                        )
                elif policy_mode != lm_rules.EVIDENCE_ONLY and line.entry_mode == "Incremental":
                    if delta_dec <= lm_rules.ZERO:
                        frappe.throw(
                            _("Row {0}: Period quantity delta must be positive for '{1}'.").format(
                                idx, self.measurement_type
                            ),
                            frappe.ValidationError,
                        )

            if legacy_path:
                if resulting < -TOLERANCE:
                    frappe.throw(
                        _("Row {0}: Resulting cumulative quantity ({1}) cannot be negative.").format(
                            idx, resulting
                        ),
                        frappe.ValidationError,
                    )
                if abs(resulting) <= TOLERANCE:
                    resulting = 0.0
            elif resulting_dec < lm_rules.ZERO:
                frappe.throw(
                    _("Row {0}: Resulting cumulative quantity ({1}) cannot be negative.").format(
                        idx, lm_rules.format_2dp(resulting_dec)
                    ),
                    frappe.ValidationError,
                )

            scope_rev = get_latest_effective_scope_revision(item["name"])
            line.boq_structure = item.get("structure")
            line.uom = item.get("unit")
            line.execution_node = ctx["exec_node"]
            line.stage_planned_qty_snapshot = ctx["stage_planned"]
            line.basis_qty_snapshot = float(ctx["basis"] or lm_rules.ZERO)
            line.measurement_policy_version = cint(policy.get("policy_version")) if policy else 0
            line.project_location = project_location or None
            if project_location and ctx["unit_code"]:
                line.location_ref = ctx["unit_code"]
            line.source_drawing_revision = scope_rev.name if scope_rev else None
            line.pricing_revision_snapshot = item.get("last_quantity_revision") or None
            if not legacy_path:
                line.entered_value_raw = computed["raw"]
                line.entered_value = float(computed["raw_decimal"])
                line.is_explicit_zero = 1 if computed["is_explicit_zero"] else 0
                line.previous_accepted_qty = float(prev_dec)
                line.period_qty_delta = float(delta_dec)
                line.resulting_cumulative_qty = float(resulting_dec)
            else:
                if computed["raw"]:
                    line.entered_value_raw = computed["raw"]
                line.is_explicit_zero = 1 if computed["is_explicit_zero"] else 0
                line.previous_accepted_qty = float(prev_dec)
                line.period_qty_delta = delta
                line.resulting_cumulative_qty = resulting

            raw_ret = line.get("percent_retention")
            prev_line = prev_lines_by_name.get(line.get("name")) if line.get("name") else None
            prev_ret_explicit = cint(prev_line.get("retention_is_explicit")) if prev_line is not None else 0
            incoming_ret_flag = cint(line.get("retention_is_explicit"))
            ret_dec = None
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
            if raw_ret is None or raw_ret == "" or ret_dec is None:
                line.retention_is_explicit = 0
            elif prev_line is None:
                line.retention_is_explicit = 1
            elif prev_ret_explicit == 1 or incoming_ret_flag == 1:
                line.retention_is_explicit = 1
            elif ret_dec != Decimal("0"):
                line.retention_is_explicit = 1
            else:
                line.retention_is_explicit = 0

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

            delta_by_item[item["name"]] = delta_by_item.get(item["name"], 0.0) + delta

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
