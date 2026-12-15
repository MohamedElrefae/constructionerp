"""FD-21 F4 location-aware IPC cutoff evidence, reconciliation and reader parity.

Both cutoff readers (``ipc_handoff.get_ipc_handoff_snapshot`` and
``progress_measurement.get_accepted_progress_as_of``) use this module to resolve
the same effective policy scope, unit effective plans, frozen unit labels,
Evidence Only zero contribution and exact 2dp cuts.  IPC preparation and
submission independently reconcile the assembled evidence against the source
accepted measurement lines at the same cutoff, including source-line
completeness and uniqueness checks.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import frappe
from frappe import _
from frappe.utils import cint, get_datetime, getdate

try:
    from construction.services import location_measurement_rules as lm_rules
except (ImportError, AssertionError):  # offline isolated runtimes
    cached = sys.modules.get("construction.services.location_measurement_rules")
    if cached is not None:
        lm_rules = cached
    else:
        _path = Path(__file__).resolve().with_name("location_measurement_rules.py")
        _spec = importlib.util.spec_from_file_location("fd21_location_rules_for_ipc", _path)
        lm_rules = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(lm_rules)

try:
    from construction.services.boq_transactions import current_boq_sql
except (ImportError, AssertionError):  # pragma: no cover - offline runtime fallback

    def current_boq_sql(query, values, **kwargs):
        return frappe.db.sql(query, values, **kwargs)


TWO_PLACES = Decimal("0.01")
ZERO = Decimal("0.00")
LOCATION_POLICY = "Location Measurement Policy"
LOCATION_DOCTYPE = "Project Location"
LOCATION_AUDIT = "Project Location Audit"
PLAN_DOCTYPE = "Location Plan Standard"
PLAN_UNIT_DOCTYPE = "Location Plan Standard Unit"
EXCEPTION_DOCTYPE = "Location Unit Exception"
EXCEPTION_LINE_DOCTYPE = "Location Unit Exception Line"

POLICY_FIELDS = [
    "name",
    "project",
    "boq_header",
    "boq_item",
    "boq_item_stage",
    "measurement_mode",
    "policy_version",
    "effective_date",
    "status",
    "approved_on",
]
LOCATION_FIELDS = [
    "name",
    "project",
    "boq_header",
    "location_code",
    "actual_villa_no",
    "title_en",
    "title_ar",
    "status",
    "effective_from",
    "effective_to",
]
AUDIT_FIELDS = [
    "name",
    "project",
    "project_location",
    "action",
    "fieldname",
    "old_value",
    "new_value",
    "changed_on",
    "creation",
]
STANDARD_FIELDS = [
    "name",
    "project",
    "boq_header",
    "boq_item",
    "boq_item_stage",
    "standard_qty_per_unit",
    "roster_mode",
    "effective_date",
    "revision_no",
    "status",
]
PLAN_UNIT_FIELDS = ["name", "parent", "project_location", "included"]
EXCEPTION_FIELDS = [
    "name",
    "boq_header",
    "boq_item",
    "boq_item_stage",
    "exception_type",
    "effective_date",
    "status",
]
EXCEPTION_LINE_FIELDS = ["name", "parent", "project_location", "delta_qty"]


def _serialize_dec(value) -> str:
    dec = value if isinstance(value, Decimal) else Decimal(str(value if value not in (None, "") else 0))
    normalized = dec.normalize()
    if normalized == Decimal("0"):
        return "0"
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _dec2(value, default=ZERO) -> Decimal:
    if value is None or value == "":
        return default
    return Decimal(str(value)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _fmt2(value) -> str:
    return f"{_dec2(value):.2f}"


def _stage_key(value) -> str:
    return str(value or "").strip()


def _date_key(value) -> str:
    if not value:
        return ""
    return str(value)[:10]


def retention_is_explicit(row: dict, *, has_flag_col: bool = True) -> bool:
    """Resolve durable QS-note presence, preserving legacy non-zero notes.

    MariaDB stores Frappe ``Percent`` columns as NOT NULL numeric zero, so a
    blank note collapses to ``0``.  New governed lines carry
    ``retention_is_explicit``; legacy rows without a flag retain a non-zero
    note, while a zero without the flag is treated as missing.
    """
    raw = row.get("percent_retention")
    if raw is None or raw == "":
        return False
    if not has_flag_col:
        return True
    if cint(row.get("retention_is_explicit")) == 1:
        return True
    try:
        return Decimal(str(raw)) != ZERO
    except Exception:
        return False


def _parse_db_2dp(value, field: str, *, allow_negative: bool = True) -> Decimal:
    try:
        return lm_rules.database_decimal(value, field, allow_negative=allow_negative)
    except lm_rules.MeasurementRuleError as exc:
        frappe.throw(_("Location IPC evidence: {0}").format(exc.message), frappe.ValidationError)


def _table_exists(doctype: str) -> bool:
    try:
        return bool(frappe.db.table_exists(doctype))
    except Exception as exc:
        frappe.throw(
            _(
                "Location measurement evidence metadata could not be verified for '{0}'; writes are blocked pending review."
            ).format(doctype),
            frappe.ValidationError,
        )
        raise exc  # pragma: no cover


def _has_column(doctype: str, fieldname: str) -> bool:
    try:
        return bool(frappe.db.has_column(doctype, fieldname))
    except Exception as exc:
        frappe.throw(
            _(
                "Location measurement evidence metadata could not be verified for '{0}.{1}'; writes are blocked pending review."
            ).format(doctype, fieldname),
            frappe.ValidationError,
        )
        raise exc  # pragma: no cover


_GOVERNANCE_LOCK_SQL = {
    LOCATION_POLICY: (
        "SELECT `name`, `status` FROM `tabLocation Measurement Policy` "
        "WHERE `boq_header` = %s ORDER BY `name` ASC FOR UPDATE"
    ),
    PLAN_DOCTYPE: (
        "SELECT `name`, `status` FROM `tabLocation Plan Standard` "
        "WHERE `boq_header` = %s ORDER BY `name` ASC FOR UPDATE"
    ),
    EXCEPTION_DOCTYPE: (
        "SELECT `name`, `status` FROM `tabLocation Unit Exception` "
        "WHERE `boq_header` = %s ORDER BY `name` ASC FOR UPDATE"
    ),
}


def _governance_rows(
    doctype: str,
    *,
    boq_header: str,
    locking: bool,
) -> list[dict]:
    if not _table_exists(doctype):
        return []
    if locking:
        sql = _GOVERNANCE_LOCK_SQL.get(doctype)
        if not sql:
            frappe.throw(
                _("Location measurement evidence governance source is unsupported."),
                frappe.ValidationError,
            )
        return [dict(row) for row in (current_boq_sql(sql, (boq_header,), as_dict=True) or ())]
    return [
        dict(row)
        for row in (
            frappe.get_all(
                doctype,
                filters={"boq_header": boq_header},
                fields=["name", "status"],
                limit_page_length=0,
            )
            or ()
        )
    ]


def governance_state(boq_header: str, *, locking: bool = False) -> dict:
    """Return whether governed FD-21 location history exists on this BOQ Header.

    ``locking=True`` re-reads every governance source with current locking
    reads so a REPEATABLE READ snapshot cannot hide a newly approved policy,
    plan/exception or accepted unit measurement while waiting for locks.
    """
    state = {
        "has_policy_history": False,
        "has_active_policy": False,
        "has_unit_history": False,
        "has_plan_history": False,
        "has_exception_history": False,
        "governed": False,
    }
    try:
        policy_rows = _governance_rows(LOCATION_POLICY, boq_header=boq_header, locking=locking)
        state["has_policy_history"] = any(
            row.get("status") in ("Active", "Superseded") for row in policy_rows
        )
        state["has_active_policy"] = any(row.get("status") == "Active" for row in policy_rows)
        if (
            _table_exists("Progress Measurement")
            and _table_exists("Progress Measurement Line")
            and _has_column("Progress Measurement Line", "project_location")
        ):
            sql = (
                "SELECT 1 FROM `tabProgress Measurement Line` line "
                "INNER JOIN `tabProgress Measurement` pm ON pm.`name` = line.`parent` "
                "WHERE pm.`boq_header` = %s AND line.`project_location` IS NOT NULL "
                "AND line.`project_location` != '' "
                "AND COALESCE(pm.`status`, '') NOT IN ('Rejected', 'Cancelled') LIMIT 1"
            )
            if locking:
                line_rows = current_boq_sql(sql + " FOR UPDATE", (boq_header,), as_dict=True)
            else:
                line_rows = frappe.db.sql(sql, (boq_header,), as_dict=True)
            state["has_unit_history"] = bool(line_rows)
        plan_rows = _governance_rows(PLAN_DOCTYPE, boq_header=boq_header, locking=locking)
        state["has_plan_history"] = any(row.get("status") in ("Approved", "Superseded") for row in plan_rows)
        exception_rows = _governance_rows(EXCEPTION_DOCTYPE, boq_header=boq_header, locking=locking)
        state["has_exception_history"] = any(row.get("status") == "Applied" for row in exception_rows)
    except frappe.ValidationError:
        raise
    except Exception:
        frappe.throw(
            _(
                "Location measurement evidence state could not be verified for IPC preparation; writes are blocked pending review."
            ),
            frappe.ValidationError,
        )
    state["governed"] = bool(
        state["has_policy_history"]
        or state["has_unit_history"]
        or state["has_plan_history"]
        or state["has_exception_history"]
    )
    return state


def is_governed_header(boq_header: str, *, locking: bool = False) -> bool:
    return bool(governance_state(boq_header, locking=locking).get("governed"))


def assert_governed_schema_ready(boq_header: str) -> None:
    required = (
        LOCATION_POLICY,
        LOCATION_DOCTYPE,
        PLAN_DOCTYPE,
        PLAN_UNIT_DOCTYPE,
        EXCEPTION_DOCTYPE,
        EXCEPTION_LINE_DOCTYPE,
        "Progress Measurement",
        "Progress Measurement Line",
    )
    missing = [name for name in required if not _table_exists(name)]
    if missing or not _has_column("Progress Measurement Line", "project_location"):
        frappe.throw(
            _(
                "Location measurement evidence schema is incomplete for governed IPC preparation; complete migration and review before preparing IPC."
            ),
            frappe.ValidationError,
        )


def assert_full_header_scope(project: str, boq_header: str, user: str, *, locking: bool = False) -> None:
    if not user or user == "Administrator":
        return
    try:
        from construction.services import project_location_access as access
    except (ImportError, AssertionError):
        frappe.throw(
            _("Full BOQ Header read scope is required for location IPC evidence."),
            frappe.PermissionError,
        )
        return
    decision = access.resolve_location_access(project, boq_header, "read", user, locking=locking)
    if not decision.get("allowed") or not decision.get("full_header"):
        frappe.throw(
            _("Full BOQ Header read scope is required for location IPC evidence."),
            frappe.PermissionError,
        )


def _read_rows(
    doctype: str,
    *,
    filters,
    fields: list[str],
    order_by: str = "name asc",
    locking: bool = False,
    lock_sql: str | None = None,
    lock_values=(),
) -> list[dict]:
    if not _table_exists(doctype):
        return []
    if locking:
        if not lock_sql:
            raise frappe.ValidationError("Locking read SQL is required.")
        rows = current_boq_sql(lock_sql + " FOR UPDATE", lock_values, as_dict=True)
        return [dict(row) for row in (rows or ())]
    rows = frappe.get_all(
        doctype,
        filters=filters,
        fields=fields,
        order_by=order_by,
        limit_page_length=0,
    )
    return [dict(row) for row in (rows or ())]


def _active_on(unit: dict, as_of: str) -> bool:
    status = str(unit.get("status") or "Active")
    start = _date_key(unit.get("effective_from"))
    end = _date_key(unit.get("effective_to"))
    if status != "Active":
        if not end:
            return False
    if start and as_of < start:
        return False
    if end and as_of > end:
        return False
    return True


class CutoffLocationResolver:
    """Resolve effective policy, unit plan and frozen labels at one cutoff."""

    def __init__(
        self,
        boq_header: str,
        project: str,
        cutoff_date,
        cutoff_end_dt: datetime,
        *,
        pm_rows: list | None = None,
        locking: bool = False,
    ):
        self.boq_header = boq_header
        self.project = project
        self.cutoff_date = _date_key(cutoff_date)
        self.cutoff_end_dt = cutoff_end_dt
        self.locking = bool(locking)
        self.pm_rows = list(pm_rows or [])

        self.policies = _read_rows(
            LOCATION_POLICY,
            filters={"boq_header": boq_header},
            fields=POLICY_FIELDS,
            locking=self.locking,
            lock_sql=(
                "SELECT `name`, `project`, `boq_header`, `boq_item`, `boq_item_stage`, "
                "`measurement_mode`, `policy_version`, `effective_date`, `status`, `approved_on` "
                "FROM `tabLocation Measurement Policy` WHERE `boq_header` = %s ORDER BY `name` ASC"
            ),
            lock_values=(boq_header,),
        )
        self.locations_raw = _read_rows(
            LOCATION_DOCTYPE,
            filters={"project": project},
            fields=LOCATION_FIELDS,
            locking=self.locking,
            lock_sql=(
                "SELECT `name`, `project`, `boq_header`, `location_code`, `actual_villa_no`, "
                "`title_en`, `title_ar`, `status`, `effective_from`, `effective_to` "
                "FROM `tabProject Location` WHERE `project` = %s ORDER BY `name` ASC"
            ),
            lock_values=(project,),
        )
        self.locations = {str(row.get("name")): row for row in self.locations_raw}
        self.audit_rows = _read_rows(
            LOCATION_AUDIT,
            filters={"project": project},
            fields=AUDIT_FIELDS,
            order_by="changed_on asc, name asc",
            locking=self.locking,
            lock_sql=(
                "SELECT `name`, `project`, `project_location`, `action`, `fieldname`, "
                "`old_value`, `new_value`, `changed_on`, `creation` "
                "FROM `tabProject Location Audit` WHERE `project` = %s "
                "ORDER BY `changed_on` ASC, `name` ASC"
            ),
            lock_values=(project,),
        )
        self.standards = _read_rows(
            PLAN_DOCTYPE,
            filters={"boq_header": boq_header},
            fields=STANDARD_FIELDS,
            locking=self.locking,
            lock_sql=(
                "SELECT `name`, `project`, `boq_header`, `boq_item`, `boq_item_stage`, "
                "`standard_qty_per_unit`, `roster_mode`, `effective_date`, `revision_no`, `status` "
                "FROM `tabLocation Plan Standard` WHERE `boq_header` = %s ORDER BY `name` ASC"
            ),
            lock_values=(boq_header,),
        )
        self.plan_units_by_parent: dict[str, list[dict]] = {}
        if _table_exists(PLAN_UNIT_DOCTYPE):
            plan_units = _read_rows(
                PLAN_UNIT_DOCTYPE,
                filters={},
                fields=PLAN_UNIT_FIELDS,
                locking=self.locking,
                lock_sql=(
                    "SELECT u.`name`, u.`parent`, u.`project_location`, u.`included` "
                    "FROM `tabLocation Plan Standard Unit` u "
                    "INNER JOIN `tabLocation Plan Standard` s ON s.`name` = u.`parent` "
                    "WHERE s.`boq_header` = %s ORDER BY u.`name` ASC"
                ),
                lock_values=(boq_header,),
            )
            for row in plan_units:
                self.plan_units_by_parent.setdefault(str(row.get("parent") or ""), []).append(row)
        if not self.plan_units_by_parent:
            for standard in self.standards:
                for row in standard.get("applicable_units") or ():
                    if isinstance(row, dict):
                        self.plan_units_by_parent.setdefault(str(standard.get("name")), []).append(row)
        self.exceptions = _read_rows(
            EXCEPTION_DOCTYPE,
            filters={"boq_header": boq_header},
            fields=EXCEPTION_FIELDS,
            locking=self.locking,
            lock_sql=(
                "SELECT `name`, `boq_header`, `boq_item`, `boq_item_stage`, `exception_type`, "
                "`effective_date`, `status` FROM `tabLocation Unit Exception` "
                "WHERE `boq_header` = %s ORDER BY `name` ASC"
            ),
            lock_values=(boq_header,),
        )
        self.exception_lines_by_parent: dict[str, list[dict]] = {}
        if self.exceptions and _table_exists(EXCEPTION_LINE_DOCTYPE):
            ex_lines = _read_rows(
                EXCEPTION_LINE_DOCTYPE,
                filters={},
                fields=EXCEPTION_LINE_FIELDS,
                locking=self.locking,
                lock_sql=(
                    "SELECT l.`name`, l.`parent`, l.`project_location`, l.`delta_qty` "
                    "FROM `tabLocation Unit Exception Line` l "
                    "INNER JOIN `tabLocation Unit Exception` ex ON ex.`name` = l.`parent` "
                    "WHERE ex.`boq_header` = %s ORDER BY l.`name` ASC"
                ),
                lock_values=(boq_header,),
            )
            for row in ex_lines:
                self.exception_lines_by_parent.setdefault(str(row.get("parent") or ""), []).append(row)
        if not self.exception_lines_by_parent:
            for exception in self.exceptions:
                for row in exception.get("lines") or ():
                    if isinstance(row, dict):
                        self.exception_lines_by_parent.setdefault(str(exception.get("name")), []).append(row)
        self._policy_cache: dict[tuple[str, str], dict] = {}
        self._plan_cache: dict[tuple[str, str, str], dict] = {}
        self._label_cache: dict[str, dict] = {}
        self._scope_lines: dict[tuple[str, str], bool] = {}
        for row in self.pm_rows:
            key = (str(row.get("boq_item") or ""), _stage_key(row.get("boq_item_stage")))
            self._scope_lines[key] = True

    def _scope_has_lines(self, item: str, stage: str) -> bool:
        return bool(self._scope_lines.get((item, stage)))

    def resolve_policy(self, item: str, stage) -> dict:
        stage_value = _stage_key(stage)
        cache_key = (item, stage_value)
        if cache_key in self._policy_cache:
            return self._policy_cache[cache_key]
        rows = [
            row
            for row in self.policies
            if str(row.get("boq_item") or "") == item and _stage_key(row.get("boq_item_stage")) == stage_value
        ]
        active_rows = [row for row in rows if row.get("status") == "Active"]
        if len(active_rows) > 1:
            frappe.throw(
                _(
                    "Multiple active Location Measurement Policies exist for this scope. Reconcile before continuing."
                ),
                frappe.ValidationError,
            )
        approved_rows = [row for row in rows if row.get("status") in ("Active", "Superseded")]
        withdrawn = bool(approved_rows and not active_rows)
        if withdrawn and self._scope_has_lines(item, stage_value):
            frappe.throw(
                _(
                    "The Location Measurement Policy for this measurement scope has been withdrawn; new work is blocked pending reconciliation."
                ),
                frappe.ValidationError,
            )
        chosen = None
        reason = "none"
        if active_rows:
            active_eligible = [
                row for row in active_rows if _date_key(row.get("effective_date")) <= self.cutoff_date
            ]
            if len(active_eligible) > 1:
                frappe.throw(
                    _(
                        "Multiple active Location Measurement Policies exist for this scope. Reconcile before continuing."
                    ),
                    frappe.ValidationError,
                )
            if active_eligible:
                chosen = active_eligible[0]
                reason = "active"
            else:
                eligible = [
                    row for row in approved_rows if _date_key(row.get("effective_date")) <= self.cutoff_date
                ]
                if eligible:
                    chosen = max(
                        eligible,
                        key=lambda row: (
                            _date_key(row.get("effective_date")),
                            cint(row.get("policy_version")),
                            str(row.get("name") or ""),
                        ),
                    )
                    reason = "historical_superseded"
                else:
                    reason = "future"
        elif approved_rows:
            if not withdrawn:
                eligible = [
                    row for row in approved_rows if _date_key(row.get("effective_date")) <= self.cutoff_date
                ]
                if eligible:
                    chosen = max(
                        eligible,
                        key=lambda row: (
                            _date_key(row.get("effective_date")),
                            cint(row.get("policy_version")),
                            str(row.get("name") or ""),
                        ),
                    )
                    reason = "historical_superseded"
            else:
                reason = "withdrawn"
        result = {
            "policy": chosen,
            "policy_name": chosen.get("name") if chosen else None,
            "policy_mode": chosen.get("measurement_mode") if chosen else None,
            "policy_version": cint(chosen.get("policy_version")) if chosen else 0,
            "reason": reason,
            "withdrawn": withdrawn,
            "approved_history": bool(approved_rows),
        }
        self._policy_cache[cache_key] = result
        return result

    def location_labels_at_cutoff(self, project_location: str) -> dict:
        ploc = str(project_location or "").strip()
        if ploc in self._label_cache:
            return self._label_cache[ploc]
        unit = self.locations.get(ploc)
        if not unit:
            frappe.throw(
                _("Project Location {0} does not exist for IPC evidence.").format(ploc),
                frappe.ValidationError,
            )
        if unit.get("project") != self.project or unit.get("boq_header") != self.boq_header:
            frappe.throw(
                _("Project Location {0} belongs to a different project or BOQ Header.").format(ploc),
                frappe.ValidationError,
            )
        values = {
            "location_code": unit.get("location_code") or ploc,
            "title_en": unit.get("title_en") or "",
            "title_ar": unit.get("title_ar") or "",
            "actual_villa_no": unit.get("actual_villa_no") or "",
            "plot_no": unit.get("plot_no") or "",
            "zone": unit.get("zone") or "",
        }
        audit_rows = [row for row in self.audit_rows if str(row.get("project_location") or "") == ploc]
        audit_rows.sort(
            key=lambda row: (
                str(row.get("changed_on") or row.get("creation") or ""),
                str(row.get("name") or ""),
            ),
            reverse=True,
        )
        for row in audit_rows:
            if (row.get("action") or "") not in ("Label Updated", "Identity Corrected"):
                continue
            fieldname = str(row.get("fieldname") or "").strip()
            if fieldname not in values:
                continue
            changed_on = row.get("changed_on") or row.get("creation")
            if not changed_on:
                continue
            try:
                ts = get_datetime(changed_on)
            except Exception:
                continue
            if ts > self.cutoff_end_dt:
                values[fieldname] = row.get("old_value") or ""
        snapshot = {
            "project_location": ploc,
            "location_code_snapshot": values["location_code"] or ploc,
            "location_title_snapshot": values["title_en"] or values["location_code"] or ploc,
            "location_title_ar_snapshot": values["title_ar"] or "",
            "location_villa_no_snapshot": values["actual_villa_no"] or "",
        }
        self._label_cache[ploc] = snapshot
        return snapshot

    def _select_standard(self, item: str, stage_value: str) -> dict | None:
        matches = [
            row
            for row in self.standards
            if str(row.get("boq_item") or "") == item
            and _stage_key(row.get("boq_item_stage")) == stage_value
            and row.get("status") in ("Approved", "Superseded")
            and _date_key(row.get("effective_date")) <= self.cutoff_date
        ]
        if not matches:
            return None
        return max(
            matches,
            key=lambda row: (
                _date_key(row.get("effective_date")),
                cint(row.get("revision_no")),
                str(row.get("name") or ""),
            ),
        )

    def resolve_unit_plan(self, item: str, stage, project_location: str) -> dict:
        ploc = str(project_location or "").strip()
        stage_value = _stage_key(stage)
        cache_key = (item, stage_value, ploc)
        if cache_key in self._plan_cache:
            return self._plan_cache[cache_key]
        standard = self._select_standard(item, stage_value)
        base = {
            "effective_qty": ZERO,
            "standard_qty": ZERO,
            "exception_qty": ZERO,
            "applicable": False,
            "reason": "no_standard",
            "standard_name": None,
        }
        if not standard:
            self._plan_cache[cache_key] = base
            return base
        unit = self.locations.get(ploc)
        if not unit:
            base["reason"] = "missing_unit"
            self._plan_cache[cache_key] = base
            return base
        children = self.plan_units_by_parent.get(str(standard.get("name") or ""), [])
        roster_mode = str(standard.get("roster_mode") or "All Active Units")
        if roster_mode == "Explicit Roster":
            included = [
                str(row.get("project_location") or "") for row in children if cint(row.get("included"))
            ]
            if ploc not in included:
                base["reason"] = "not_in_roster"
                base["standard_name"] = standard.get("name")
                self._plan_cache[cache_key] = base
                return base
        elif children:
            frozen_names = {
                str(row.get("project_location") or "") for row in children if row.get("project_location")
            }
            if ploc not in frozen_names:
                base["reason"] = "not_in_roster"
                base["standard_name"] = standard.get("name")
                self._plan_cache[cache_key] = base
                return base
        if not _active_on(unit, self.cutoff_date):
            base["reason"] = "inactive_or_outside_window"
            base["standard_name"] = standard.get("name")
            self._plan_cache[cache_key] = base
            return base
        standard_qty = _parse_db_2dp(
            standard.get("standard_qty_per_unit"), "Standard Qty Per Unit", allow_negative=False
        )
        exception_total = ZERO
        for exception in self.exceptions:
            if exception.get("status") != "Applied":
                continue
            if str(exception.get("boq_item") or "") != item:
                continue
            if _stage_key(exception.get("boq_item_stage")) != stage_value:
                continue
            if _date_key(exception.get("effective_date")) > self.cutoff_date:
                continue
            for line in self.exception_lines_by_parent.get(str(exception.get("name") or ""), []):
                if str(line.get("project_location") or "") != ploc:
                    continue
                exception_total += _parse_db_2dp(line.get("delta_qty"), "Unit exception delta")
        exception_total = exception_total.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
        effective = (standard_qty + exception_total).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
        if effective < ZERO:
            frappe.throw(
                _("Unit effective plan cannot be negative for Project Location {0}.").format(ploc),
                frappe.ValidationError,
            )
        base.update(
            {
                "effective_qty": effective,
                "standard_qty": standard_qty,
                "exception_qty": exception_total,
                "applicable": True,
                "reason": "applicable",
                "standard_name": standard.get("name"),
            }
        )
        self._plan_cache[cache_key] = base
        return base

    def classify_line(self, row: dict) -> dict:
        item = str(row.get("boq_item") or "")
        stage = _stage_key(row.get("boq_item_stage"))
        resolution = self.resolve_policy(item, stage)
        policy_mode = resolution.get("policy_mode")
        ploc = lm_rules.normalize_location(row.get("project_location"))
        loc_ref = str(row.get("location_ref") or "").strip()
        stored_version = cint(row.get("measurement_policy_version"))
        if policy_mode == lm_rules.LOCATION_BASED and not ploc:
            frappe.throw(
                _("A Location Based policy requires a Project Location for every measurement row."),
                frappe.ValidationError,
            )
        if policy_mode == lm_rules.AGGREGATE and ploc:
            frappe.throw(
                _("An Aggregate policy does not accept a Project Location."),
                frappe.ValidationError,
            )
        if policy_mode is None:
            if ploc or stored_version:
                frappe.throw(
                    _("An active Location Measurement Policy is required for this measurement scope."),
                    frappe.ValidationError,
                )
        if policy_mode == lm_rules.EVIDENCE_ONLY and ploc:
            self.location_labels_at_cutoff(ploc)
        labels = self.location_labels_at_cutoff(ploc) if ploc else None
        unit_plan = self.resolve_unit_plan(item, stage, ploc) if ploc else None
        delta = _parse_db_2dp(row.get("period_qty_delta"), "Accepted period quantity")
        payable = policy_mode != lm_rules.EVIDENCE_ONLY
        if not payable and delta != ZERO:
            frappe.throw(
                _("Evidence Only policy cannot contribute quantity."),
                frappe.ValidationError,
            )
        identity_key = ("PLOC", ploc) if ploc else ("REF", loc_ref)
        if ploc:
            location_code = labels["location_code_snapshot"] if labels else ploc
        else:
            location_code = loc_ref
        return {
            "project_location": ploc or None,
            "location_ref": location_code,
            "identity_key": identity_key,
            "policy_mode": policy_mode,
            "policy_version": cint(resolution.get("policy_version")),
            "policy_name": resolution.get("policy_name"),
            "contribution": delta if payable else ZERO,
            "contribute_financially": payable,
            "labels": labels,
            "unit_plan": unit_plan,
        }

    def metadata_for_identity(self, item: str, stage, identity_key) -> dict:
        stage_value = _stage_key(stage)
        policy = self.resolve_policy(item, stage_value)
        kind, value = identity_key
        if kind == "PLOC":
            labels = self.location_labels_at_cutoff(value)
            plan = self.resolve_unit_plan(item, stage_value, value)
            return {
                "project_location": value,
                "location_code_snapshot": labels["location_code_snapshot"],
                "location_title_snapshot": labels["location_title_snapshot"],
                "location_title_ar_snapshot": labels["location_title_ar_snapshot"],
                "location_villa_no_snapshot": labels["location_villa_no_snapshot"],
                "policy_version_snapshot": cint(policy.get("policy_version")),
                "measurement_mode_snapshot": policy.get("policy_mode") or "",
                "unit_effective_planned_qty": _serialize_dec(plan["effective_qty"]),
                "unit_plan": plan,
            }
        return {
            "project_location": "",
            "location_code_snapshot": "",
            "location_title_snapshot": "",
            "location_title_ar_snapshot": "",
            "location_villa_no_snapshot": "",
            "policy_version_snapshot": cint(policy.get("policy_version")),
            "measurement_mode_snapshot": policy.get("policy_mode") or "",
            "unit_effective_planned_qty": "0",
            "unit_plan": None,
        }


def build_evidence_node(
    *,
    node_type: str,
    boq_item_stage,
    stage_code: str,
    stage_name: str,
    stage_plan_status: str,
    planned_qty: str,
    execution_node,
    execution_node_title: str,
    execution_node_ebs_code: str,
    execution_node_path: str,
    location_ref: str,
    cum_accepted_measured_qty: str,
    opening_balance_qty: str,
    late_accepted_qty: str,
    percent_retention,
    retention_is_explicit: bool,
    effective_retention_line_id,
    reference_rate,
    reference_rate_is_explicit: bool,
    reference_rate_source: str,
    effective_rate_source_ref,
    progress_measurement_ids: list,
    measurement_line_ids: list,
    measurement_dates: list,
    qs_acceptance_dates: list,
    location_meta: dict | None = None,
) -> dict:
    row = {
        "node_type": node_type,
        "boq_item_stage": boq_item_stage,
        "stage_code": stage_code or "",
        "stage_name": stage_name or "",
        "stage_plan_status": stage_plan_status or "Active",
        "planned_qty": planned_qty,
        "execution_node": execution_node,
        "execution_node_title": execution_node_title or "",
        "execution_node_ebs_code": execution_node_ebs_code or "",
        "execution_node_path": execution_node_path or "",
        "location_ref": location_ref or "",
        "cum_accepted_measured_qty": cum_accepted_measured_qty,
        "opening_balance_qty": opening_balance_qty,
        "late_accepted_qty": late_accepted_qty,
        "percent_retention": percent_retention,
        "retention_is_explicit": bool(retention_is_explicit),
        "effective_retention_line_id": effective_retention_line_id,
        "reference_rate": reference_rate,
        "reference_rate_is_explicit": bool(reference_rate_is_explicit),
        "reference_rate_source": reference_rate_source or "",
        "effective_rate_source_ref": effective_rate_source_ref,
        "progress_measurement_ids": list(progress_measurement_ids or ()),
        "measurement_line_ids": list(measurement_line_ids or ()),
        "measurement_dates": list(measurement_dates or ()),
        "qs_acceptance_dates": list(qs_acceptance_dates or ()),
    }
    if location_meta is not None:
        planned_dec = _norm_decimal(planned_qty)
        cum_dec = _norm_decimal(cum_accepted_measured_qty)
        pct_complete = _serialize_dec((cum_dec / planned_dec) * Decimal("100")) if planned_dec > ZERO else "0"
        row.update(
            {
                "project_location": location_meta.get("project_location") or "",
                "location_code_snapshot": location_meta.get("location_code_snapshot") or "",
                "location_title_snapshot": location_meta.get("location_title_snapshot") or "",
                "location_title_ar_snapshot": location_meta.get("location_title_ar_snapshot") or "",
                "location_villa_no_snapshot": location_meta.get("location_villa_no_snapshot") or "",
                "policy_version_snapshot": cint(location_meta.get("policy_version_snapshot")),
                "measurement_mode_snapshot": location_meta.get("measurement_mode_snapshot") or "",
                "unit_effective_planned_qty": location_meta.get("unit_effective_planned_qty") or "0",
                "percent_complete": pct_complete,
            }
        )
    return row


def _norm_decimal(value) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if value is None or value == "":
        return ZERO
    return Decimal(str(value))


def _compare_decimal(left, right, label: str, *, context: str) -> None:
    left_dec = _norm_decimal(left)
    right_dec = _norm_decimal(right)
    if left_dec != right_dec:
        variance = left_dec - right_dec
        frappe.throw(
            _(
                "Location IPC cutoff reconciliation failed ({0}): assembled {1}, independent source {2}, variance {3}."
            ).format(context, _fmt2(left_dec), _fmt2(right_dec), _fmt2(variance)),
            frappe.ValidationError,
        )


def _identity_from_node(node) -> tuple[str, str]:
    ploc = str(node.get("project_location") or "").strip()
    if ploc:
        return ("PLOC", ploc)
    return ("REF", str(node.get("location_ref") or "").strip())


def _node_value(node, field):
    if hasattr(node, "get"):
        return node.get(field)
    return getattr(node, field, None)


def _payload_items_map(handoff: dict) -> dict:
    return {str(row.get("boq_item") or ""): row for row in (handoff.get("items") or ())}


def _expected_item_groups_from_handoff(handoff: dict) -> dict:
    groups = {}
    for item in handoff.get("items") or ():
        item_id = str(item.get("boq_item") or "")
        for node in item.get("evidence_nodes") or ():
            key = (
                item_id,
                _stage_key(node.get("boq_item_stage")),
                _identity_from_node(node),
            )
            if key in groups:
                frappe.throw(
                    _("Duplicate unit evidence node for item '{0}', stage '{1}'.").format(
                        item_id, key[1] or "DIRECT"
                    ),
                    frappe.ValidationError,
                )
            groups[key] = node
    return groups


def assert_handoff_rows_consistent(handoff: dict, *, cutoff: str) -> None:
    """Internal consistency of the frozen handoff shape at cutoff."""
    item_map = _payload_items_map(handoff)
    if len(item_map) != len(handoff.get("items") or ()):
        frappe.throw(
            _("Duplicate BOQ Item evidence in IPC handoff at cutoff {0}.").format(cutoff),
            frappe.ValidationError,
        )
    for item_id, item in item_map.items():
        stage_keys = set()
        for stage in item.get("stage_breakdown") or ():
            key = _stage_key(stage.get("boq_item_stage"))
            if key in stage_keys:
                frappe.throw(
                    _("Duplicate stage evidence for item '{0}' stage '{1}' at cutoff {2}.").format(
                        item_id, key or "DIRECT", cutoff
                    ),
                    frappe.ValidationError,
                )
            stage_keys.add(key)
        node_keys = set()
        for node in item.get("evidence_nodes") or ():
            key = (_stage_key(node.get("boq_item_stage")), _identity_from_node(node))
            if key in node_keys:
                frappe.throw(
                    _(
                        "Duplicate unit evidence for item '{0}', stage '{1}', unit '{2}' at cutoff {3}."
                    ).format(item_id, key[0] or "DIRECT", key[1][1] or "AGGREGATE", cutoff),
                    frappe.ValidationError,
                )
            node_keys.add(key)


def reconcile_location_ledger_to_item_totals(
    boq_header: str,
    period_cutoff_date,
    handoff_payload: dict,
    *,
    locking: bool = False,
) -> dict:
    """Independent SQL reconciliation of accepted source lines to handoff evidence.

    Called at IPC preparation and submission for governed location headers.
    Compares exact 2dp item/stage/unit totals, source-line completeness and
    uniqueness, and refuses an override bypass by blocking before any
    consultant or commercial override can be applied.
    """
    if not is_governed_header(boq_header, locking=locking):
        return {"skipped": True, "governed": False}
    if not handoff_payload:
        frappe.throw(
            _("Location IPC cutoff reconciliation requires the frozen handoff evidence."),
            frappe.ValidationError,
        )

    def _locked_sql(sql: str, values, *, as_dict: bool = True):
        if locking:
            return current_boq_sql(sql.rstrip() + " FOR UPDATE", values, as_dict=as_dict)
        return frappe.db.sql(sql, values, as_dict=as_dict)

    cutoff_date = getdate(period_cutoff_date)
    cutoff_date_str = cutoff_date.isoformat()
    cutoff_end_dt = datetime(cutoff_date.year, cutoff_date.month, cutoff_date.day, 23, 59, 59, 999999)
    pm_headers = _locked_sql(
        "SELECT pm.* FROM `tabProgress Measurement` pm WHERE pm.`boq_header` = %s " "ORDER BY pm.`name` ASC",
        (boq_header,),
    )
    line_rows = _locked_sql(
        "SELECT line.* FROM `tabProgress Measurement Line` line "
        "WHERE line.`parent` IN (SELECT pm.`name` FROM `tabProgress Measurement` pm "
        "WHERE pm.`boq_header` = %s) ORDER BY line.`name` ASC",
        (boq_header,),
    )
    pm_by_name = {}
    for row in pm_headers or ():
        pm_name = str(row.get("name") or "")
        if not pm_name:
            frappe.throw(
                _("Location source progress measurement row is missing its name at cutoff {0}.").format(
                    cutoff_date_str
                ),
                frappe.ValidationError,
            )
        if pm_name in pm_by_name:
            frappe.throw(
                _("Duplicate progress measurement '{0}' in location source ledger at cutoff {1}.").format(
                    pm_name, cutoff_date_str
                ),
                frappe.ValidationError,
            )
        pm_by_name[pm_name] = dict(row)
    item_rows = _locked_sql(
        "SELECT name FROM `tabBOQ Item` WHERE boq_header = %s ORDER BY name ASC",
        (boq_header,),
    )
    stage_rows = _locked_sql(
        "SELECT name, boq_item FROM `tabBOQ Item Stage` WHERE boq_header = %s " "ORDER BY name ASC",
        (boq_header,),
    )
    valid_items = {str(row.get("name") or "") for row in (item_rows or ())}
    valid_stages = {str(row.get("name") or ""): str(row.get("boq_item") or "") for row in (stage_rows or ())}
    seen_line_names = set()
    seen_parent_idx = set()
    accepted_for_resolver = []
    for row in line_rows or ():
        parent = str(row.get("parent") or "")
        pm = pm_by_name.get(parent)
        if not pm:
            continue
        parenttype = str(row.get("parenttype") or "").strip()
        if parenttype and parenttype != "Progress Measurement":
            if pm.get("status") == "Accepted":
                frappe.throw(
                    _("Location source line '{0}' has invalid parent type at cutoff {1}.").format(
                        row.get("name"), cutoff_date_str
                    ),
                    frappe.ValidationError,
                )
            continue
        if pm.get("status") != "Accepted":
            continue
        line_name = str(row.get("name") or "")
        if not line_name:
            frappe.throw(
                _("Accepted location source line is missing its identity at cutoff {0}.").format(
                    cutoff_date_str
                ),
                frappe.ValidationError,
            )
        if line_name in seen_line_names:
            frappe.throw(
                _(
                    "Duplicate accepted source line '{0}' in location ledger at cutoff {1}; reconciliation blocked."
                ).format(line_name, cutoff_date_str),
                frappe.ValidationError,
            )
        seen_line_names.add(line_name)
        idx_key = (parent, str(row.get("idx") or ""))
        if idx_key in seen_parent_idx:
            frappe.throw(
                _(
                    "Duplicate source line index '{0}' on progress measurement '{1}' at cutoff {2}; reconciliation blocked."
                ).format(idx_key[1], parent, cutoff_date_str),
                frappe.ValidationError,
            )
        seen_parent_idx.add(idx_key)
        item_id = str(row.get("boq_item") or "")
        stage_id = _stage_key(row.get("boq_item_stage"))
        if item_id not in valid_items:
            frappe.throw(
                _(
                    "Accepted location source line '{0}' references BOQ Item '{1}' outside header '{2}' at cutoff {3}."
                ).format(line_name, item_id, boq_header, cutoff_date_str),
                frappe.ValidationError,
            )
        if stage_id and valid_stages.get(stage_id) != item_id:
            frappe.throw(
                _(
                    "Accepted location source line '{0}' references BOQ Item Stage '{1}' outside item '{2}' at cutoff {3}."
                ).format(line_name, stage_id, item_id, cutoff_date_str),
                frappe.ValidationError,
            )
        clean = dict(row)
        clean.update(
            {
                "pm_name": parent,
                "measurement_type": pm.get("measurement_type"),
                "measurement_date": pm.get("measurement_date"),
                "period_cutoff_date": pm.get("period_cutoff_date"),
                "qs_accepted_on": pm.get("qs_accepted_on"),
                "imported_on": pm.get("imported_on"),
                "is_system_opening": pm.get("is_system_opening", 0),
                "pm_creation": pm.get("creation"),
            }
        )
        accepted_for_resolver.append(clean)
    resolver = CutoffLocationResolver(
        boq_header,
        str(handoff_payload.get("project") or ""),
        cutoff_date_str,
        cutoff_end_dt,
        pm_rows=accepted_for_resolver,
        locking=locking,
    )
    expected_items: dict[str, dict] = {}
    expected_stages: dict[tuple[str, str], dict] = {}
    expected_groups: dict[tuple[str, str, tuple[str, str]], dict] = {}
    expected_line_ids = set()
    expected_pm_ids = set()
    expected_late_entries = []

    def _bucket(store, key):
        if key not in store:
            store[key] = {
                "cum": ZERO,
                "opening": ZERO,
                "late": ZERO,
                "line_ids": [],
                "pm_ids": set(),
                "labels": None,
                "policy_version": 0,
                "policy_mode": "",
                "unit_plan": None,
                "location_ref": "",
            }
        return store[key]

    for row in accepted_for_resolver:
        pm = pm_by_name[row["pm_name"]]
        m_date = getdate(pm.get("measurement_date"))
        p_date = getdate(pm.get("period_cutoff_date"))
        if m_date > p_date:
            continue
        item_id = str(row.get("boq_item") or "")
        stage_id = _stage_key(row.get("boq_item_stage"))
        meta = resolver.classify_line(row)
        contribution = meta["contribution"]
        identity_key = meta["identity_key"]
        location_meta = resolver.metadata_for_identity(item_id, stage_id, identity_key)
        item_bucket = _bucket(expected_items, item_id)
        stage_bucket = _bucket(expected_stages, (item_id, stage_id))
        group_bucket = _bucket(expected_groups, (item_id, stage_id, identity_key))
        group_bucket.update(
            {
                "labels": meta.get("labels"),
                "policy_version": location_meta.get("policy_version_snapshot") or 0,
                "policy_mode": location_meta.get("measurement_mode_snapshot") or "",
                "unit_plan": location_meta.get("unit_effective_planned_qty") or "0",
                "location_ref": meta.get("location_ref") or "",
            }
        )
        is_genuine_system_opening = (
            (pm.get("measurement_type") == "Opening Measurement")
            and cint(pm.get("is_system_opening")) == 1
            and not pm.get("qs_accepted_on")
        )
        if is_genuine_system_opening:
            if p_date <= cutoff_date:
                item_bucket["cum"] += contribution
                item_bucket["opening"] += contribution
                stage_bucket["cum"] += contribution
                stage_bucket["opening"] += contribution
                group_bucket["cum"] += contribution
                group_bucket["opening"] += contribution
                expected_line_ids.add(str(row.get("name")))
                expected_pm_ids.add(str(row["pm_name"]))
                group_bucket["line_ids"].append(str(row.get("name")))
                group_bucket["pm_ids"].add(str(row["pm_name"]))
            continue
        if m_date > cutoff_date or p_date > cutoff_date:
            continue
        acc_dt = get_datetime(pm.get("qs_accepted_on")) if pm.get("qs_accepted_on") else None
        if acc_dt is not None and acc_dt <= cutoff_end_dt:
            item_bucket["cum"] += contribution
            stage_bucket["cum"] += contribution
            group_bucket["cum"] += contribution
            expected_line_ids.add(str(row.get("name")))
            expected_pm_ids.add(str(row["pm_name"]))
            group_bucket["line_ids"].append(str(row.get("name")))
            group_bucket["pm_ids"].add(str(row["pm_name"]))
        else:
            item_bucket["late"] += contribution
            stage_bucket["late"] += contribution
            group_bucket["late"] += contribution
            expected_late_entries.append(
                {
                    "progress_measurement": row["pm_name"],
                    "measurement_line": str(row.get("name")),
                    "project_location": meta.get("project_location") or "",
                    "period_qty_delta": contribution,
                }
            )

    assert_handoff_rows_consistent(handoff_payload, cutoff=cutoff_date_str)
    payload_items = _payload_items_map(handoff_payload)
    for item_id, expected in expected_items.items():
        if item_id not in payload_items:
            frappe.throw(
                _(
                    "Location cutoff reconciliation failed for BOQ Header '{0}' at cutoff {1}: accepted source lines for item '{2}' are missing from assembled evidence (independent total {3})."
                ).format(boq_header, cutoff_date_str, item_id, _fmt2(expected["cum"])),
                frappe.ValidationError,
            )
        item = payload_items[item_id]
        _compare_decimal(
            item.get("cum_accepted_measured_qty"),
            expected["cum"],
            "item cumulative",
            context=f"BOQ Header '{boq_header}', cutoff {cutoff_date_str}, item '{item_id}', stage DIRECT, unit AGGREGATE",
        )
        _compare_decimal(
            item.get("opening_balance_qty"),
            expected["opening"],
            "item opening",
            context=f"BOQ Header '{boq_header}', cutoff {cutoff_date_str}, item '{item_id}', stage DIRECT, unit AGGREGATE opening",
        )
        _compare_decimal(
            item.get("late_accepted_qty"),
            expected["late"],
            "item late",
            context=f"BOQ Header '{boq_header}', cutoff {cutoff_date_str}, item '{item_id}', stage DIRECT, unit AGGREGATE late",
        )
        stage_rows = {
            _stage_key(stage.get("boq_item_stage")): stage for stage in (item.get("stage_breakdown") or ())
        }
        for (exp_item, exp_stage), stage_expected in expected_stages.items():
            if exp_item != item_id:
                continue
            if not exp_stage:
                continue
            if exp_stage not in stage_rows:
                frappe.throw(
                    _(
                        "Location cutoff reconciliation failed for BOQ Header '{0}' at cutoff {1}: stage '{2}' of item '{3}' is missing from assembled evidence."
                    ).format(boq_header, cutoff_date_str, exp_stage, item_id),
                    frappe.ValidationError,
                )
            stage_row = stage_rows[exp_stage]
            _compare_decimal(
                stage_row.get("cum_accepted_measured_qty"),
                stage_expected["cum"],
                "stage cumulative",
                context=f"BOQ Header '{boq_header}', cutoff {cutoff_date_str}, item '{item_id}', stage '{exp_stage}', unit AGGREGATE",
            )
            _compare_decimal(
                stage_row.get("opening_balance_qty"),
                stage_expected["opening"],
                "stage opening",
                context=f"BOQ Header '{boq_header}', cutoff {cutoff_date_str}, item '{item_id}', stage '{exp_stage}' opening",
            )
            _compare_decimal(
                stage_row.get("late_accepted_qty"),
                stage_expected["late"],
                "stage late",
                context=f"BOQ Header '{boq_header}', cutoff {cutoff_date_str}, item '{item_id}', stage '{exp_stage}' late",
            )
        for stage_key, stage_row in stage_rows.items():
            if (item_id, stage_key) not in expected_stages:
                _compare_decimal(
                    stage_row.get("cum_accepted_measured_qty"),
                    ZERO,
                    "extra stage",
                    context=f"BOQ Header '{boq_header}', cutoff {cutoff_date_str}, item '{item_id}', stage '{stage_key or 'DIRECT'}'",
                )
        payload_nodes = {}
        for node in item.get("evidence_nodes") or ():
            key = (_stage_key(node.get("boq_item_stage")), _identity_from_node(node))
            if key in payload_nodes:
                frappe.throw(
                    _(
                        "Location cutoff reconciliation failed: duplicate unit evidence for item '{0}', stage '{1}' at cutoff {2}."
                    ).format(item_id, key[0] or "DIRECT", cutoff_date_str),
                    frappe.ValidationError,
                )
            payload_nodes[key] = node
        expected_node_keys = {
            (exp_stage, exp_identity)
            for (exp_item, exp_stage, exp_identity) in expected_groups
            if exp_item == item_id
        }
        for (exp_item, exp_stage, exp_identity), group in expected_groups.items():
            if exp_item != item_id:
                continue
            node = payload_nodes.get((exp_stage, exp_identity))
            unit_label = exp_identity[1] if exp_identity[0] == "PLOC" else (exp_identity[1] or "AGGREGATE")
            context = (
                f"BOQ Header '{boq_header}', cutoff {cutoff_date_str}, item '{item_id}', "
                f"stage '{exp_stage or 'DIRECT'}', unit '{unit_label}'"
            )
            if node is None:
                frappe.throw(
                    _(
                        "Location cutoff reconciliation failed ({0}): unit evidence is missing from assembled evidence (independent total {1})."
                    ).format(context, _fmt2(group["cum"])),
                    frappe.ValidationError,
                )
            _compare_decimal(
                node.get("cum_accepted_measured_qty"), group["cum"], "unit cumulative", context=context
            )
            _compare_decimal(
                node.get("opening_balance_qty"), group["opening"], "unit opening", context=context
            )
            _compare_decimal(node.get("late_accepted_qty"), group["late"], "unit late", context=context)
            if exp_identity[0] == "PLOC":
                labels = group.get("labels") or {}
                for field, expected_value in (
                    ("location_code_snapshot", labels.get("location_code_snapshot") or ""),
                    ("location_title_snapshot", labels.get("location_title_snapshot") or ""),
                    ("location_title_ar_snapshot", labels.get("location_title_ar_snapshot") or ""),
                    ("location_villa_no_snapshot", labels.get("location_villa_no_snapshot") or ""),
                ):
                    if str(node.get(field) or "") != str(expected_value):
                        frappe.throw(
                            _(
                                "Location cutoff reconciliation failed ({0}): frozen label '{1}' is '{2}' in assembled evidence but '{3}' at cutoff."
                            ).format(context, field, node.get(field) or "", expected_value),
                            frappe.ValidationError,
                        )
                if cint(node.get("policy_version_snapshot")) != cint(group.get("policy_version")):
                    frappe.throw(
                        _(
                            "Location cutoff reconciliation failed ({0}): policy version {1} differs from effective cutoff version {2}."
                        ).format(context, node.get("policy_version_snapshot"), group.get("policy_version")),
                        frappe.ValidationError,
                    )
                if str(node.get("measurement_mode_snapshot") or "") != str(group.get("policy_mode") or ""):
                    frappe.throw(
                        _(
                            "Location cutoff reconciliation failed ({0}): measurement mode '{1}' differs from effective scope '{2}'."
                        ).format(
                            context,
                            node.get("measurement_mode_snapshot") or "",
                            group.get("policy_mode") or "",
                        ),
                        frappe.ValidationError,
                    )
                _compare_decimal(
                    node.get("unit_effective_planned_qty"),
                    group.get("unit_plan") or "0",
                    "unit effective plan",
                    context=context,
                )
                _compare_decimal(
                    node.get("planned_qty"),
                    group.get("unit_plan") or "0",
                    "unit planned qty",
                    context=context,
                )
            else:
                if cint(node.get("policy_version_snapshot")) != cint(group.get("policy_version")):
                    frappe.throw(
                        _(
                            "Location cutoff reconciliation failed ({0}): policy version differs from effective cutoff version."
                        ).format(context),
                        frappe.ValidationError,
                    )
        for (exp_stage, exp_identity), node in payload_nodes.items():
            if (exp_stage, exp_identity) in expected_node_keys:
                continue
            nonzero = any(
                _norm_decimal(node.get(field)) != ZERO
                for field in (
                    "cum_accepted_measured_qty",
                    "opening_balance_qty",
                    "late_accepted_qty",
                )
            )
            if nonzero or (node.get("measurement_line_ids") or ()):
                frappe.throw(
                    _(
                        "Location cutoff reconciliation failed for BOQ Header '{0}' at cutoff {1}: item '{2}', stage '{3}', unit evidence '{4}' is not supported by accepted source lines."
                    ).format(
                        boq_header,
                        cutoff_date_str,
                        item_id,
                        exp_stage or "DIRECT",
                        exp_identity[1] or "AGGREGATE",
                    ),
                    frappe.ValidationError,
                )

    for item_id, item in payload_items.items():
        if item_id in expected_items:
            continue
        _compare_decimal(
            item.get("cum_accepted_measured_qty"),
            ZERO,
            "extra item",
            context=f"BOQ Header '{boq_header}', cutoff {cutoff_date_str}, item '{item_id}', stage DIRECT, unit AGGREGATE",
        )
    payload_line_ids = list(handoff_payload.get("included_pm_line_ids") or ())
    payload_pm_ids = list(handoff_payload.get("included_pm_ids") or ())
    if len(payload_line_ids) != len(set(payload_line_ids)):
        frappe.throw(
            _(
                "Location cutoff reconciliation failed for BOQ Header '{0}' at cutoff {1}: duplicate source line identifiers in assembled evidence."
            ).format(boq_header, cutoff_date_str),
            frappe.ValidationError,
        )
    if set(payload_line_ids) != expected_line_ids:
        missing = sorted(expected_line_ids - set(payload_line_ids))
        extra = sorted(set(payload_line_ids) - expected_line_ids)
        frappe.throw(
            _(
                "Location cutoff reconciliation failed for BOQ Header '{0}' at cutoff {1}: source-line completeness/uniqueness mismatch (missing {2}, extra {3})."
            ).format(
                boq_header,
                cutoff_date_str,
                ", ".join(missing) or "—",
                ", ".join(extra) or "—",
            ),
            frappe.ValidationError,
        )
    if len(payload_pm_ids) != len(set(payload_pm_ids)) or set(payload_pm_ids) != expected_pm_ids:
        frappe.throw(
            _(
                "Location cutoff reconciliation failed for BOQ Header '{0}' at cutoff {1}: progress measurement evidence manifest differs from independent accepted source rows."
            ).format(boq_header, cutoff_date_str),
            frappe.ValidationError,
        )
    payload_late = list(handoff_payload.get("late_activity") or ())
    expected_late = {
        (
            str(row["progress_measurement"]),
            str(row["measurement_line"]),
            str(row["project_location"] or ""),
            _fmt2(row["period_qty_delta"]),
        )
        for row in expected_late_entries
    }
    actual_late = {
        (
            str(row.get("progress_measurement") or ""),
            str(row.get("measurement_line") or ""),
            str(row.get("project_location") or ""),
            _fmt2(row.get("period_qty_delta")),
        )
        for row in payload_late
    }
    if expected_late != actual_late:
        frappe.throw(
            _(
                "Location cutoff reconciliation failed for BOQ Header '{0}' at cutoff {1}: late accepted evidence differs between independent source and assembled payload."
            ).format(boq_header, cutoff_date_str),
            frappe.ValidationError,
        )
    return {
        "governed": True,
        "cutoff": cutoff_date_str,
        "item_totals": {item: _fmt2(bucket["cum"]) for item, bucket in expected_items.items()},
        "unit_count": len(expected_groups),
        "line_count": len(expected_line_ids),
        "pm_count": len(expected_pm_ids),
    }


def _snapshot_expected_from_node(item_id: str, node: dict) -> dict:
    return {
        "boq_item": item_id,
        "boq_item_stage": node.get("boq_item_stage") or "",
        "project_location": node.get("project_location") or "",
        "location_ref": node.get("location_ref") or "",
        "location_code_snapshot": node.get("location_code_snapshot") or "",
        "location_title_snapshot": node.get("location_title_snapshot") or "",
        "location_title_ar_snapshot": node.get("location_title_ar_snapshot") or "",
        "location_villa_no_snapshot": node.get("location_villa_no_snapshot") or "",
        "policy_version_snapshot": cint(node.get("policy_version_snapshot")),
        "measurement_mode_snapshot": node.get("measurement_mode_snapshot") or "",
        "unit_effective_planned_qty": node.get("unit_effective_planned_qty") or "0",
        "planned_qty": node.get("planned_qty") or "0",
        "cum_accepted_qty": node.get("cum_accepted_measured_qty") or "0",
        "opening_balance_qty": node.get("opening_balance_qty") or "0",
        "late_accepted_qty": node.get("late_accepted_qty") or "0",
        "percent_retention": node.get("percent_retention"),
        "retention_is_explicit": 1 if node.get("retention_is_explicit") else 0,
        "reference_rate": node.get("reference_rate"),
        "reference_rate_is_explicit": 1 if node.get("reference_rate_is_explicit") else 0,
        "measurement_line_ids": list(node.get("measurement_line_ids") or ()),
        "progress_measurement_ids": list(node.get("progress_measurement_ids") or ()),
    }


def _json_list(value) -> list:
    if isinstance(value, list | tuple):
        return list(value)
    if not value:
        return []
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return []
    return list(parsed) if isinstance(parsed, list) else []


def assert_ipc_rows_match_handoff(
    handoff: dict,
    items,
    snapshots,
    *,
    context: str,
    governed: bool | None = None,
) -> None:
    """Verify computed or stored IPC item/snapshot rows against frozen handoff."""
    header = str(handoff.get("boq_header") or "")
    if governed is None:
        if "location_governed" in handoff:
            governed = bool(handoff.get("location_governed"))
        else:
            governed = is_governed_header(header)
    if not governed:
        return
    item_map = {str(_node_value(row, "boq_item") or ""): row for row in (items or ())}
    for expected_item in handoff.get("items") or ():
        item_id = str(expected_item.get("boq_item") or "")
        row = item_map.get(item_id)
        if row is None:
            frappe.throw(
                _("{0}: governed IPC item '{1}' is missing from the prepared/submitted evidence.").format(
                    context, item_id
                ),
                frappe.ValidationError,
            )
        _compare_decimal(
            _node_value(row, "accepted_measured_cum_qty"),
            expected_item.get("cum_accepted_measured_qty"),
            "assembled item accepted qty",
            context=f"{context}, item '{item_id}', stage DIRECT, unit AGGREGATE",
        )
        _compare_decimal(
            _node_value(row, "contractual_total_qty"),
            expected_item.get("effective_approved_qty"),
            "assembled item contractual total",
            context=f"{context}, item '{item_id}', contractual quantity",
        )
    snapshot_map = {}
    for row in snapshots or ():
        key = (
            str(_node_value(row, "boq_item") or ""),
            _stage_key(_node_value(row, "boq_item_stage")),
            str(_node_value(row, "project_location") or "").strip(),
            str(_node_value(row, "location_ref") or "").strip(),
        )
        if key in snapshot_map:
            frappe.throw(
                _("{0}: duplicate measurement snapshot for item '{1}', stage '{2}'.").format(
                    context, key[0], key[1] or "DIRECT"
                ),
                frappe.ValidationError,
            )
        snapshot_map[key] = row
    handoff_items = set(_payload_items_map(handoff))
    for expected_item in handoff.get("items") or ():
        item_id = str(expected_item.get("boq_item") or "")
        for node in expected_item.get("evidence_nodes") or ():
            expected = _snapshot_expected_from_node(item_id, node)
            key = (
                item_id,
                _stage_key(expected["boq_item_stage"]),
                expected["project_location"].strip(),
                expected["location_ref"].strip(),
            )
            row = snapshot_map.get(key)
            unit = expected["project_location"] or expected["location_ref"] or "AGGREGATE"
            loc_context = f"{context}, item '{item_id}', stage '{key[1] or 'DIRECT'}', unit '{unit}'"
            if row is None:
                frappe.throw(
                    _("{0}: frozen measurement snapshot evidence is missing.").format(loc_context),
                    frappe.ValidationError,
                )
            for field in (
                "location_code_snapshot",
                "location_title_snapshot",
                "location_title_ar_snapshot",
                "location_villa_no_snapshot",
                "measurement_mode_snapshot",
            ):
                if str(_node_value(row, field) or "") != str(expected.get(field) or ""):
                    frappe.throw(
                        _("{0}: frozen snapshot field '{1}' changed.").format(loc_context, field),
                        frappe.ValidationError,
                    )
            if cint(_node_value(row, "policy_version_snapshot")) != cint(expected["policy_version_snapshot"]):
                frappe.throw(
                    _("{0}: frozen snapshot policy version changed.").format(loc_context),
                    frappe.ValidationError,
                )
            for field, expected_field in (
                ("unit_effective_planned_qty", "unit_effective_planned_qty"),
                ("planned_qty", "planned_qty"),
                ("cum_accepted_qty", "cum_accepted_qty"),
                ("opening_balance_qty", "opening_balance_qty"),
                ("late_accepted_qty", "late_accepted_qty"),
            ):
                _compare_decimal(
                    _node_value(row, field),
                    expected[expected_field],
                    f"snapshot {field}",
                    context=loc_context,
                )
            if cint(_node_value(row, "retention_is_explicit")) != expected["retention_is_explicit"]:
                frappe.throw(
                    _("{0}: frozen snapshot retention explicit flag changed.").format(loc_context),
                    frappe.ValidationError,
                )
            if expected["retention_is_explicit"]:
                _compare_decimal(
                    _node_value(row, "percent_retention"),
                    expected["percent_retention"],
                    "snapshot percent_retention",
                    context=loc_context,
                )
            if cint(_node_value(row, "reference_rate_is_explicit")) != expected["reference_rate_is_explicit"]:
                frappe.throw(
                    _("{0}: frozen snapshot reference-rate explicit flag changed.").format(loc_context),
                    frappe.ValidationError,
                )
            if expected["reference_rate_is_explicit"]:
                _compare_decimal(
                    _node_value(row, "reference_rate"),
                    expected["reference_rate"],
                    "snapshot reference_rate",
                    context=loc_context,
                )
            if sorted(_json_list(_node_value(row, "measurement_line_ids"))) != sorted(
                expected["measurement_line_ids"]
            ):
                frappe.throw(
                    _("{0}: frozen snapshot measurement-line evidence changed.").format(loc_context),
                    frappe.ValidationError,
                )
            if sorted(_json_list(_node_value(row, "progress_measurement_ids"))) != sorted(
                expected["progress_measurement_ids"]
            ):
                frappe.throw(
                    _("{0}: frozen snapshot progress-measurement evidence changed.").format(loc_context),
                    frappe.ValidationError,
                )
    for key, row in snapshot_map.items():
        if key[0] not in handoff_items:
            continue
        ploc = str(_node_value(row, "project_location") or "").strip()
        if not ploc:
            continue
        expected_keys = {
            (
                str(item.get("boq_item") or ""),
                _stage_key(node.get("boq_item_stage")),
                str(node.get("project_location") or "").strip(),
                str(node.get("location_ref") or "").strip(),
            )
            for item in handoff.get("items") or ()
            for node in item.get("evidence_nodes") or ()
        }
        if key not in expected_keys:
            frappe.throw(
                _(
                    "{0}: frozen unit snapshot for item '{1}', stage '{2}', unit '{3}' is not in the cutoff evidence."
                ).format(context, key[0], key[1] or "DIRECT", ploc),
                frappe.ValidationError,
            )


def canonical_handoff_state_hash(handoff: dict) -> str:
    late_activity = []
    for row in handoff.get("late_activity") or ():
        entry = dict(row) if hasattr(row, "items") else {}
        entry.pop("observed_at", None)
        late_activity.append(entry)
    payload = {
        "items": handoff.get("items") or [],
        "location_governed": bool(handoff.get("location_governed")),
        "late_activity": late_activity,
        "included_pm_ids": handoff.get("included_pm_ids") or [],
        "included_pm_line_ids": handoff.get("included_pm_line_ids") or [],
        "included_stage_ids": handoff.get("included_stage_ids") or [],
        "included_revision_ids": handoff.get("included_revision_ids") or [],
        "pre_opening_history_unavailable": bool(handoff.get("pre_opening_history_unavailable")),
        "opening_cutover_date": handoff.get("opening_cutover_date"),
    }
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def verify_handoff_payload_hash(handoff: dict) -> bool:
    stored = str(handoff.get("source_response_hash") or "")
    if not stored:
        return False
    payload = dict(handoff)
    payload.pop("source_response_hash", None)
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest() == stored


def compare_cutoff_reader_payloads(handoff: dict, legacy: dict) -> dict:
    """Assert both cutoff readers agree at the same cutoff and visibility."""
    header = str(handoff.get("boq_header") or "")
    cutoff = str(handoff.get("period_cutoff_date") or "")
    if str(legacy.get("period_cutoff_date") or "") and str(legacy.get("period_cutoff_date")) != cutoff:
        frappe.throw(
            _("Cutoff reader mismatch for BOQ Header '{0}': cutoff {1} vs {2}.").format(
                header, cutoff, legacy.get("period_cutoff_date")
            ),
            frappe.ValidationError,
        )
    h_items = _payload_items_map(handoff)
    l_items = _payload_items_map(legacy)
    if set(h_items) != set(l_items):
        frappe.throw(
            _(
                "Cutoff reader mismatch for BOQ Header '{0}' at cutoff {1}: item sets differ ({2} vs {3})."
            ).format(header, cutoff, sorted(h_items), sorted(l_items)),
            frappe.ValidationError,
        )
    for item_id in sorted(h_items):
        h_item = h_items[item_id]
        l_item = l_items[item_id]
        context = (
            f"cutoff reader mismatch, BOQ Header '{header}', cutoff {cutoff}, "
            f"item '{item_id}', stage DIRECT, unit AGGREGATE"
        )
        for field in (
            "cum_accepted_measured_qty",
            "opening_balance_qty",
            "late_accepted_qty",
            "effective_approved_qty",
            "original_qty",
            "current_revised_qty",
            "effective_unit_price",
            "factor",
            "exceeds_approved_scope_qty",
        ):
            _compare_decimal(
                h_item.get(field),
                l_item.get(field),
                field,
                context=context,
            )
        for field in ("pricing_status", "rate_application_basis"):
            if str(h_item.get(field) or "") != str(l_item.get(field) or ""):
                frappe.throw(
                    _("{0}: item field '{1}' differs between cutoff readers.").format(context, field),
                    frappe.ValidationError,
                )
        h_stages = {
            _stage_key(row.get("boq_item_stage")): row for row in (h_item.get("stage_breakdown") or ())
        }
        l_stages = {
            _stage_key(row.get("boq_item_stage")): row for row in (l_item.get("stage_breakdown") or ())
        }
        if set(h_stages) != set(l_stages):
            frappe.throw(
                _(
                    "Cutoff reader mismatch for BOQ Header '{0}' at cutoff {1}: stage sets differ for item '{2}'."
                ).format(header, cutoff, item_id),
                frappe.ValidationError,
            )
        for stage_key in sorted(h_stages):
            stage_context = (
                f"cutoff reader mismatch, BOQ Header '{header}', cutoff {cutoff}, "
                f"item '{item_id}', stage '{stage_key or 'DIRECT'}'"
            )
            for field in (
                "cum_accepted_measured_qty",
                "opening_balance_qty",
                "late_accepted_qty",
                "planned_qty",
            ):
                _compare_decimal(
                    h_stages[stage_key].get(field),
                    l_stages[stage_key].get(field),
                    field,
                    context=stage_context,
                )
            for field in ("stage_code", "stage_name", "stage_plan_status", "execution_node"):
                if str(h_stages[stage_key].get(field) or "") != str(l_stages[stage_key].get(field) or ""):
                    frappe.throw(
                        _("{0}: stage field '{1}' differs between cutoff readers.").format(
                            stage_context, field
                        ),
                        frappe.ValidationError,
                    )
        h_nodes = {
            (_stage_key(node.get("boq_item_stage")), _identity_from_node(node)): node
            for node in (h_item.get("evidence_nodes") or ())
        }
        l_nodes = {
            (_stage_key(node.get("boq_item_stage")), _identity_from_node(node)): node
            for node in (l_item.get("evidence_nodes") or ())
        }
        if set(h_nodes) != set(l_nodes):
            frappe.throw(
                _(
                    "Cutoff reader mismatch for BOQ Header '{0}' at cutoff {1}: unit evidence sets differ for item '{2}'."
                ).format(header, cutoff, item_id),
                frappe.ValidationError,
            )
        for node_key in sorted(h_nodes):
            h_node = h_nodes[node_key]
            l_node = l_nodes[node_key]
            unit = node_key[1][1] or "AGGREGATE"
            node_context = (
                f"cutoff reader mismatch, BOQ Header '{header}', cutoff {cutoff}, "
                f"item '{item_id}', stage '{node_key[0] or 'DIRECT'}', unit '{unit}'"
            )
            for field in (
                "cum_accepted_measured_qty",
                "opening_balance_qty",
                "late_accepted_qty",
                "planned_qty",
                "unit_effective_planned_qty",
                "percent_complete",
                "percent_retention",
                "reference_rate",
            ):
                _compare_decimal(
                    h_node.get(field),
                    l_node.get(field),
                    field,
                    context=node_context,
                )
            if cint(h_node.get("policy_version_snapshot")) != cint(l_node.get("policy_version_snapshot")):
                frappe.throw(
                    _("{0}: policy version snapshots differ.").format(node_context),
                    frappe.ValidationError,
                )
            if str(h_node.get("measurement_mode_snapshot") or "") != str(
                l_node.get("measurement_mode_snapshot") or ""
            ):
                frappe.throw(
                    _("{0}: policy scope snapshots differ.").format(node_context),
                    frappe.ValidationError,
                )
            for field in (
                "node_type",
                "execution_node",
                "execution_node_title",
                "execution_node_ebs_code",
                "execution_node_path",
                "project_location",
                "location_ref",
                "location_code_snapshot",
                "location_title_snapshot",
                "location_title_ar_snapshot",
                "location_villa_no_snapshot",
            ):
                if str(h_node.get(field) or "") != str(l_node.get(field) or ""):
                    frappe.throw(
                        _("{0}: frozen unit field '{1}' differs between cutoff readers.").format(
                            node_context, field
                        ),
                        frappe.ValidationError,
                    )
            if bool(h_node.get("retention_is_explicit")) != bool(l_node.get("retention_is_explicit")):
                frappe.throw(
                    _("{0}: retention explicitness differs between cutoff readers.").format(node_context),
                    frappe.ValidationError,
                )
            if bool(h_node.get("reference_rate_is_explicit")) != bool(
                l_node.get("reference_rate_is_explicit")
            ):
                frappe.throw(
                    _("{0}: reference-rate explicitness differs between cutoff readers.").format(
                        node_context
                    ),
                    frappe.ValidationError,
                )
            for field in ("measurement_line_ids", "progress_measurement_ids"):
                if sorted(h_node.get(field) or ()) != sorted(l_node.get(field) or ()):
                    frappe.throw(
                        _("{0}: source evidence field '{1}' differs between cutoff readers.").format(
                            node_context, field
                        ),
                        frappe.ValidationError,
                    )
    if set(handoff.get("included_pm_line_ids") or ()) != set(legacy.get("included_pm_line_ids") or ()):
        frappe.throw(
            _(
                "Cutoff readers disagree on accepted source-line completeness for BOQ Header '{0}' at cutoff {1}."
            ).format(header, cutoff),
            frappe.ValidationError,
        )
    if set(handoff.get("included_pm_ids") or ()) != set(legacy.get("included_pm_ids") or ()):
        frappe.throw(
            _(
                "Cutoff readers disagree on accepted progress-measurement evidence for BOQ Header '{0}' at cutoff {1}."
            ).format(header, cutoff),
            frappe.ValidationError,
        )
    if "included_stage_ids" in legacy and set(handoff.get("included_stage_ids") or ()) != set(
        legacy.get("included_stage_ids") or ()
    ):
        frappe.throw(
            _("Cutoff readers disagree on stage evidence for BOQ Header '{0}' at cutoff {1}.").format(
                header, cutoff
            ),
            frappe.ValidationError,
        )
    h_late = sorted(
        (
            str(row.get("progress_measurement") or ""),
            str(row.get("measurement_line") or ""),
            str(row.get("project_location") or ""),
            _fmt2(row.get("period_qty_delta")),
        )
        for row in (handoff.get("late_activity") or ())
    )
    l_late = sorted(
        (
            str(row.get("progress_measurement") or ""),
            str(row.get("measurement_line") or ""),
            str(row.get("project_location") or ""),
            _fmt2(row.get("period_qty_delta")),
        )
        for row in (legacy.get("late_activity") or ())
    )
    if h_late != l_late:
        frappe.throw(
            _("Cutoff readers disagree on late accepted activity for BOQ Header '{0}' at cutoff {1}.").format(
                header, cutoff
            ),
            frappe.ValidationError,
        )
    return {
        "aligned": True,
        "item_count": len(h_items),
        "cutoff": cutoff,
        "included_line_count": len(set(handoff.get("included_pm_line_ids") or ())),
    }


def fetch_legacy_cutoff_payload(boq_header: str, period_cutoff_date, *, locking: bool = False) -> dict:
    """Invoke the independent legacy cutoff reader under the current session identity."""
    from construction.services import progress_measurement as pm

    reader = getattr(pm, "get_accepted_progress_as_of_for_ipc", None)
    if reader is None:
        reader = getattr(pm, "get_accepted_progress_as_of", None)
    if reader is None:
        frappe.throw(
            _("The independent Progress Measurement cutoff reader is unavailable."),
            frappe.ValidationError,
        )
    # A failure inside the reader must never downgrade a locked read.
    return reader(str(boq_header), getdate(period_cutoff_date).isoformat(), locking=locking)


def assert_cutoff_readers_agree(
    boq_header: str,
    period_cutoff_date,
    handoff: dict,
    *,
    locking: bool = False,
    governed: bool | None = None,
) -> dict:
    """Require exact production reader agreement for a governed cutoff."""
    if governed is None:
        if "location_governed" in handoff:
            governed = bool(handoff.get("location_governed"))
        else:
            governed = is_governed_header(boq_header, locking=locking)
    if not governed:
        return {"skipped": True, "governed": False}
    legacy = fetch_legacy_cutoff_payload(boq_header, period_cutoff_date, locking=locking)
    return compare_cutoff_reader_payloads(handoff, legacy)


def lock_location_evidence_for_submit(
    boq_header: str, project: str, *, item_ids=None, stage_ids=None
) -> None:
    """Acquire canonical FD-21 §3.4 locks before a current locked submit read.

    Callers re-check governance with ``governance_state(..., locking=True)``
    after these locks together with the IPC chain locks; this helper must not
    use an ordinary pre-lock governance read to decide whether to run.
    """
    current_boq_sql(
        "SELECT `name` FROM `tabProject` WHERE `name` = %s FOR UPDATE",
        (project,),
    )
    if _table_exists("Execution Breakdown Node"):
        current_boq_sql(
            "SELECT `name` FROM `tabExecution Breakdown Node` WHERE `project` = %s "
            "ORDER BY `name` ASC FOR UPDATE",
            (project,),
            as_dict=True,
        )
    if _table_exists(LOCATION_DOCTYPE):
        current_boq_sql(
            "SELECT `name` FROM `tabProject Location` WHERE `project` = %s " "ORDER BY `name` ASC FOR UPDATE",
            (project,),
            as_dict=True,
        )
    if item_ids:
        current_boq_sql(
            "SELECT `name` FROM `tabBOQ Item` WHERE `name` IN %s ORDER BY `name` ASC FOR UPDATE WAIT 5",
            (tuple(sorted(item_ids)),),
        )
    else:
        current_boq_sql(
            "SELECT `name` FROM `tabBOQ Item` WHERE `boq_header` = %s "
            "ORDER BY `name` ASC FOR UPDATE WAIT 5",
            (boq_header,),
            as_dict=True,
        )
    current_boq_sql(
        "SELECT `name`, `project`, `status` FROM `tabBOQ Header` WHERE `name` = %s FOR UPDATE WAIT 5",
        (boq_header,),
        as_dict=True,
    )
    if stage_ids:
        current_boq_sql(
            "SELECT `name` FROM `tabBOQ Item Stage` WHERE `name` IN %s ORDER BY `name` ASC FOR UPDATE",
            (tuple(sorted(stage_ids)),),
            as_dict=True,
        )
    else:
        current_boq_sql(
            "SELECT `name` FROM `tabBOQ Item Stage` WHERE `boq_header` = %s "
            "ORDER BY `name` ASC FOR UPDATE",
            (boq_header,),
            as_dict=True,
        )
    for table, sql in (
        (
            PLAN_DOCTYPE,
            "SELECT `name` FROM `tabLocation Plan Standard` WHERE `boq_header` = %s "
            "ORDER BY `name` ASC FOR UPDATE",
        ),
        (
            PLAN_UNIT_DOCTYPE,
            "SELECT u.`name` FROM `tabLocation Plan Standard Unit` u "
            "INNER JOIN `tabLocation Plan Standard` s ON s.`name` = u.`parent` "
            "WHERE s.`boq_header` = %s ORDER BY u.`name` ASC FOR UPDATE",
        ),
        (
            EXCEPTION_DOCTYPE,
            "SELECT `name` FROM `tabLocation Unit Exception` WHERE `boq_header` = %s "
            "ORDER BY `name` ASC FOR UPDATE",
        ),
        (
            EXCEPTION_LINE_DOCTYPE,
            "SELECT l.`name` FROM `tabLocation Unit Exception Line` l "
            "INNER JOIN `tabLocation Unit Exception` ex ON ex.`name` = l.`parent` "
            "WHERE ex.`boq_header` = %s ORDER BY l.`name` ASC FOR UPDATE",
        ),
        (
            LOCATION_POLICY,
            "SELECT `name` FROM `tabLocation Measurement Policy` WHERE `boq_header` = %s "
            "ORDER BY `name` ASC FOR UPDATE",
        ),
    ):
        if _table_exists(table):
            current_boq_sql(sql, (boq_header,), as_dict=True)
    current_boq_sql(
        "SELECT `name` FROM `tabProgress Measurement` WHERE `boq_header` = %s "
        "ORDER BY `name` ASC FOR UPDATE",
        (boq_header,),
        as_dict=True,
    )
    current_boq_sql(
        "SELECT line.`name` FROM `tabProgress Measurement Line` line "
        "INNER JOIN `tabProgress Measurement` pm ON pm.`name` = line.`parent` "
        "WHERE pm.`boq_header` = %s ORDER BY line.`name` ASC FOR UPDATE",
        (boq_header,),
        as_dict=True,
    )
