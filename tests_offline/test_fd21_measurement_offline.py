"""FD-21 F3 offline acceptance: measurement policies, 6 modes, 2dp, matrix.

The deterministic rules and the real production services/controllers are
exercised against an isolated in-memory Frappe surface.  Database locks,
DocPerm/User Permission runtime, real concurrent transactions and browser Desk
interaction are authored as gated integration/concurrency tests and are not
executed here.
"""

from __future__ import annotations

import contextlib
import copy
import json
import sys
import types
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

RULES_PATH = ROOT / "construction/services/location_measurement_rules.py"
POLICY_SERVICE_PATH = ROOT / "construction/services/location_measurement_policy.py"
PROGRESS_SERVICE_PATH = ROOT / "construction/services/progress_measurement.py"
PROGRESS_CONTROLLER_PATH = (
    ROOT / "construction/construction/doctype/progress_measurement/progress_measurement.py"
)
POLICY_CONTROLLER_PATH = (
    ROOT / "construction/construction/doctype/location_measurement_policy/location_measurement_policy.py"
)
MATRIX_SERVICE_PATH = ROOT / "construction/services/location_matrix.py"
MATRIX_API_PATH = ROOT / "construction/api/location_matrix_api.py"

_STUB_NAMES = (
    "frappe",
    "frappe.utils",
    "frappe.model",
    "frappe.model.document",
    "construction",
    "construction.api",
    "construction.api.scope_context_api",
    "construction.services",
    "construction.services.location_measurement_rules",
    "construction.services.location_measurement_policy",
    "construction.services.location_ipc_evidence",
    "construction.services.progress_measurement",
    "construction.services.location_matrix",
    "construction.services.project_location_access",
    "construction.services.project_locations",
    "construction.services.location_plans",
    "construction.services.feature_flags",
    "construction.services.boq_transactions",
    "construction.services.boq_operational",
    "construction.services.boq_valuation",
    "construction.services.execution_tree_rules",
    "construction.construction",
    "construction.construction.doctype",
    "construction.construction.doctype.progress_measurement",
    "construction.construction.doctype.progress_measurement.progress_measurement",
    "construction.construction.doctype.location_measurement_policy",
    "construction.construction.doctype.location_measurement_policy.location_measurement_policy",
    "construction.api.location_matrix_api",
)


def _load_module(name: str, path: Path):
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


rules = _load_module("fd21_measurement_rules", RULES_PATH)


class _Doc(dict):
    def __getattr__(self, key):
        if key.startswith("__") and key.endswith("__"):
            raise AttributeError(key)
        return self.get(key)

    def __setattr__(self, key, value):
        if key.startswith("_"):
            object.__setattr__(self, key, value)
        else:
            self[key] = value

    def get(self, key, default=None):
        return super().get(key, default)

    def set(self, key, value):
        self[key] = value


def _match(row, filters) -> bool:
    if filters is None:
        return True
    if isinstance(filters, str):
        return row.get("name") == filters
    for key, value in filters.items():
        current = row.get(key)
        if isinstance(value, list | tuple) and len(value) == 2:
            operator, target = str(value[0]).lower(), value[1]
            if operator == "in":
                if current not in target:
                    return False
            elif operator == "not in":
                if current in target:
                    return False
            elif operator == "!=":
                if current == target:
                    return False
            elif operator == ">":
                if not (current is not None and float(current) > float(target)):
                    return False
            elif operator == "<":
                if not (current is not None and float(current) < float(target)):
                    return False
            elif operator == "like":
                needle = str(target).strip("%").lower()
                if needle not in str(current or "").lower():
                    return False
            else:
                raise AssertionError(f"unsupported filter operator {operator}")
        elif current != value:
            return False
    return True


CHILD_LINE_DOCTYPE = "Progress Measurement Line"


class _FakeDoc:
    def __init__(self, env, data, existing_name=None, doctype=None):
        object.__setattr__(self, "_env", env)
        object.__setattr__(self, "_doctype", doctype or data.get("doctype"))
        object.__setattr__(self, "_data", copy.deepcopy(dict(data)))
        object.__setattr__(self, "name", existing_name or data.get("name"))
        object.__setattr__(self, "flags", types.SimpleNamespace())
        object.__setattr__(self, "_is_new", existing_name is None and not data.get("name"))
        self._attach_children()

    def _attach_children(self):
        env = self._env
        doctype = self._doctype
        if doctype == "Progress Measurement":
            children = [
                _FakeChild(env, copy.deepcopy(row))
                for row in env.tables.get(CHILD_LINE_DOCTYPE, {}).values()
                if row.get("parent") == self.name
            ]
            children.sort(key=lambda row: row.get("idx") or 0)
            object.__setattr__(self, "lines", children)

    def __getattr__(self, key):
        if key.startswith("_"):
            raise AttributeError(key)
        if key == "lines":
            return []
        return self._data.get(key)

    def __setattr__(self, key, value):
        if key.startswith("_") or key in ("name", "lines"):
            object.__setattr__(self, key, value)
        else:
            self._data[key] = value

    def get(self, key, default=None):
        return self._data.get(key, default)

    def set(self, key, value):
        self._data[key] = value

    def is_new(self):
        return self._is_new

    def append(self, fieldname, row):
        self._data.setdefault(fieldname, []).append(dict(row))

    def insert(self, **kwargs):
        env = self._env
        doctype = self._doctype or self._data.get("doctype")
        env.seq += 1
        prefix = {
            "Location Measurement Policy": "LMP",
            "Progress Measurement": "PM",
            "Project Location": "PLOC",
        }.get(doctype, "DOC")
        name = f"{prefix}-{env.seq:05d}"
        if doctype == "Progress Measurement":
            name = f"PM-{self._data.get('boq_header') or 'BOQ'}-{env.seq:05d}"
        self._data["name"] = name
        object.__setattr__(self, "name", name)
        self._data.setdefault("doctype", doctype)
        env.tables.setdefault(doctype, {})[name] = copy.deepcopy(self._data)
        if doctype == "Progress Measurement":
            self._sync_lines()
        object.__setattr__(self, "_is_new", False)
        return self

    def _sync_lines(self):
        env = self._env
        table = env.tables.setdefault(CHILD_LINE_DOCTYPE, {})
        for key in [k for k, row in table.items() if row.get("parent") == self.name]:
            del table[key]
        for idx, row in enumerate(getattr(self, "lines", None) or [], start=1):
            env.seq += 1
            data = copy.deepcopy(row.as_dict() if hasattr(row, "as_dict") else dict(row))
            data.update(
                {
                    "name": data.get("name") or f"PML-{env.seq:05d}",
                    "parent": self.name,
                    "parenttype": "Progress Measurement",
                    "parentfield": "lines",
                    "idx": idx,
                    "doctype": CHILD_LINE_DOCTYPE,
                }
            )
            table[data["name"]] = data
            if hasattr(row, "name"):
                object.__setattr__(row, "name", data["name"])
            row["name"] = data["name"]

    def save(self, **kwargs):
        env = self._env
        doctype = self._doctype or self._data.get("doctype")
        self._data["name"] = self.name
        env.tables.setdefault(doctype, {})[self.name] = copy.deepcopy(self._data)
        if doctype == "Progress Measurement":
            self._sync_lines()
        return self


class _FakeChild(_Doc):
    def __init__(self, env, data):
        super().__init__(data)
        object.__setattr__(self, "_env", env)

    def __setattr__(self, key, value):
        if key.startswith("_"):
            object.__setattr__(self, key, value)
        else:
            self[key] = value

    def as_dict(self):
        return dict(self)

    def get(self, key, default=None):
        return super().get(key, default)

    def set(self, key, value):
        self[key] = value


class Env:
    def __init__(self):
        self.user = "site@example.test"
        self.seq = 0
        self.now = "2026-12-14 09:00:00"
        self.today = "2026-12-14"
        self.tables: dict[str, dict[str, dict]] = {
            "Project": {},
            "BOQ Header": {},
            "BOQ Item": {},
            "BOQ Item Stage": {},
            "Project Location": {},
            "Project Location Audit": {},
            "Location Plan Standard": {},
            "Location Plan Standard Unit": {},
            "Location Unit Exception": {},
            "Location Unit Exception Line": {},
            "Location Measurement Policy": {},
            "Progress Measurement": {},
            "Progress Measurement Line": {},
            "Execution Breakdown Node": {},
            "BOQ Quantity Revision": {},
            "Stage Plan Revision": {},
            "Stage Plan Revision Line": {},
            "IPC Measurement Snapshot": {},
            "IPC Calculation": {},
            "Version": {},
            "Execution Mapping Audit": {},
            "User": {},
            "Has Role": {},
            "Project User": {},
            "User Permission": {},
            "File": {},
            "BOQ Structure": {},
        }
        self.flags = {
            "enable_project_locations": 1,
            "enable_progress_measurement_ledger": 1,
            "enable_stage_plan_revisions": 1,
        }
        self.settings = {"enable_project_locations": 1, "enable_scope_context": 0}
        self.roles_by_user: dict[str, list[str]] = {}
        self.access_visible: dict[tuple, set | None] = {}
        self.locations_state = "enabled"
        self.failed_permissions: set[str] = set()
        self.unit_plans: dict[tuple, str] = {}
        self.unit_plan_exceptions: dict[tuple, str] = {}
        self.savepoints: dict[str, dict] = {}
        self.local = types.SimpleNamespace()
        self.snapshot_tables = None
        self.fail_set_value = None
        self.calendar_now = None

    # fixtures -------------------------------------------------------------
    def add_project(self, name="PRJ-1", company="CO-1", cost_center="CC-1"):
        self.tables["Project"][name] = {
            "name": name,
            "company": company,
            "cost_center": cost_center,
        }

    def add_header(self, name, project="PRJ-1", status="Locked", enabled=1):
        self.tables["BOQ Header"][name] = {
            "name": name,
            "project": project,
            "status": status,
            "contract_mode": "Private Fixed BOQ",
            "physical_unit_roster_enabled": enabled,
            "expected_physical_unit_count": 0,
        }

    def add_item(
        self,
        name,
        header="SA",
        unit="m",
        quantity="100",
        current=None,
        has_stages=0,
        structure="STR-1",
    ):
        self.tables["BOQ Item"][name] = {
            "name": name,
            "boq_header": header,
            "structure": structure,
            "unit": unit,
            "quantity": float(quantity),
            "original_qty": float(quantity),
            "current_revised_qty": float(quantity if current is None else current),
            "has_stages": has_stages,
            "quantity_executed": 0.0,
            "quantity_certified": 0.0,
            "planned_execution_node": None,
            "last_quantity_revision": None,
        }

    def add_stage(self, name, item, planned, code=None):
        self.tables["BOQ Item Stage"][name] = {
            "name": name,
            "boq_item": item,
            "boq_header": self.tables["BOQ Item"][item]["boq_header"],
            "stage_code": code or name,
            "stage_name": code or name,
            "planned_qty": float(planned),
            "measured_executed_qty": 0.0,
            "certified_qty": 0.0,
            "stage_status": "Not Started",
            "percent_complete": 0.0,
            "execution_node": None,
            "stage_plan_status": "Active",
            "plan_effective_date": "2026-12-14",
        }

    def add_unit(
        self,
        name,
        code,
        header="SA",
        project="PRJ-1",
        status="Active",
        title_en=None,
        title_ar=None,
        actual_villa_no=None,
    ):
        self.tables["Project Location"][name] = {
            "name": name,
            "project": project,
            "boq_header": header,
            "location_code": code,
            "actual_villa_no": actual_villa_no or code,
            "plot_no": "",
            "zone": "",
            "title_en": title_en or code,
            "title_ar": title_ar or ("فيلا " + code),
            "status": status,
            "effective_from": "",
            "effective_to": "",
            "is_referenced": 0,
        }

    def add_user(self, user, *roles, qs_project=None):
        self.tables["User"][user] = {"name": user, "enabled": 1}
        self.roles_by_user[user] = list(roles)
        for role in roles:
            self.tables["Has Role"][f"{user}-{role}"] = {
                "name": f"{user}-{role}",
                "parent": user,
                "parenttype": "User",
                "parentfield": "roles",
                "role": role,
            }
        if qs_project:
            self.tables["Project User"][f"{qs_project}-{user}"] = {
                "name": f"{qs_project}-{user}",
                "parent": qs_project,
                "parenttype": "Project",
                "parentfield": "users",
                "user": user,
            }

    def add_policy(
        self,
        name,
        header,
        item,
        stage,
        mode,
        version=1,
        status="Active",
        project="PRJ-1",
        effective_date="2026-12-14",
    ):
        self.tables["Location Measurement Policy"][name] = {
            "name": name,
            "project": project,
            "company": "CO-1",
            "cost_center": "CC-1",
            "boq_header": header,
            "boq_item": item,
            "boq_item_stage": stage,
            "measurement_mode": mode,
            "policy_version": version,
            "effective_date": effective_date,
            "status": status,
            "cutover_reconciliation_ref": "",
            "proposed_by": "qs@example.test",
            "approved_by": "contracts@example.test" if status in ("Active", "Superseded") else None,
            "approved_on": "2026-12-14 08:00:00" if status in ("Active", "Superseded") else None,
        }
        return self.tables["Location Measurement Policy"][name]

    def add_opening_line(
        self,
        pm_name,
        item,
        stage,
        unit,
        qty,
        *,
        header="SA",
        measurement_date="2026-01-01",
        qs_accepted_on="2026-01-01 10:00:00",
    ):
        self.seq += 1
        self.tables["Progress Measurement"][pm_name] = {
            "name": pm_name,
            "project": "PRJ-1",
            "boq_header": header,
            "measurement_type": "Opening Measurement",
            "measurement_date": measurement_date,
            "period_cutoff_date": measurement_date,
            "status": "Accepted",
            "is_system_opening": 1,
            "imported_on": qs_accepted_on,
            "qs_accepted_on": qs_accepted_on,
            "creation": measurement_date + " 00:00:00",
            "modified": measurement_date + " 00:00:00",
        }
        line_name = f"PML-OPEN-{self.seq:05d}"
        key = rules.opening_target_key(header, item, stage, unit)
        self.tables["Progress Measurement Line"][line_name] = {
            "name": line_name,
            "parent": pm_name,
            "parenttype": "Progress Measurement",
            "parentfield": "lines",
            "doctype": CHILD_LINE_DOCTYPE,
            "idx": 1,
            "boq_item": item,
            "boq_item_stage": stage,
            "project_location": unit,
            "period_qty_delta": float(qty),
            "previous_accepted_qty": 0.0,
            "resulting_cumulative_qty": float(qty),
            "entered_value": float(qty),
            "entered_value_raw": rules.format_2dp(qty),
            "is_explicit_zero": 1 if Decimal(str(qty)) == 0 else 0,
            "stage_planned_qty_snapshot": 0.0,
            "basis_qty_snapshot": 0.0,
            "measurement_policy_version": 1,
            "entry_mode": "Incremental",
            "location_ref": self.tables["Project Location"][unit]["location_code"],
            "opening_target_key": key,
        }

    def capture_snapshot(self):
        self.snapshot_tables = copy.deepcopy(self.tables)

    def restore_snapshot(self):
        if self.snapshot_tables is not None:
            self.tables = copy.deepcopy(self.snapshot_tables)

    def read_tables(self):
        return self.snapshot_tables if self.snapshot_tables is not None else self.tables


class _DB:
    def __init__(self, env: Env):
        self.env = env

    # base helpers ---------------------------------------------------------
    def _table(self, doctype):
        return self.env.tables.get(doctype, {})

    def get_value(self, doctype, name, fields="name", as_dict=False, **kwargs):
        table = self._table(doctype)
        if isinstance(name, dict):
            rows = [row for row in table.values() if _match(row, name)]
        else:
            row = table.get(name)
            rows = [row] if row else []
        if not rows:
            return None
        row = rows[0]
        if isinstance(fields, list | tuple):
            payload = {field: row.get(field) for field in fields}
            return _Doc(payload) if as_dict else [row.get(field) for field in fields]
        if as_dict:
            return _Doc({fields: row.get(fields)})
        return row.get(fields)

    def get_list(self, doctype, filters=None, **kwargs):
        return self.get_all(doctype, filters=filters, **kwargs)

    def exists(self, doctype, filters=None):
        table = self._table(doctype)
        if isinstance(filters, dict):
            for name, row in table.items():
                if _match(row, filters):
                    return name
            return False
        return filters if filters in table else False

    def count(self, doctype, filters=None):
        return sum(1 for row in self._table(doctype).values() if _match(row, filters))

    def set_value(self, doctype, name, field, value=None, **kwargs):
        if self.env.fail_set_value and self.env.fail_set_value(doctype, name):
            raise RuntimeError("forced rollup failure")
        row = self._table(doctype)[name]
        if isinstance(field, dict):
            row.update(field)
        else:
            row[field] = value

    def savepoint(self, name):
        self.env.savepoints[name] = copy.deepcopy(self.env.tables)

    def rollback(self, save_point=None, **kwargs):
        if save_point and save_point in self.env.savepoints:
            self.env.tables = copy.deepcopy(self.env.savepoints[save_point])

    def table_exists(self, doctype):
        return doctype in self.env.tables

    def has_column(self, doctype, field):
        if doctype == "Progress Measurement Line" and field in (
            "project_location",
            "basis_qty_snapshot",
            "measurement_policy_version",
            "entered_value_raw",
            "is_explicit_zero",
        ):
            return True
        if doctype == "BOQ Item Stage" and field in ("stage_plan_status", "planned_qty"):
            return True
        if doctype in ("Location Plan Standard", "Location Unit Exception", "Location Measurement Policy"):
            return True
        return any(field in row for row in self._table(doctype).values())

    def escape(self, value):
        return "'" + str(value).replace("'", "''") + "'"

    def get_single_value(self, doctype, field):
        if doctype == "Construction Settings":
            return self.env.settings.get(field)
        return None

    def set_single_value(self, doctype, field, value):
        if doctype == "Construction Settings":
            self.env.settings[field] = value

    # SQL -----------------------------------------------------------------
    def sql(self, query, values=(), as_dict=False, **kwargs):
        q = " ".join(str(query).split())
        env = self.env
        params = list(values) if isinstance(values, tuple | list) else [values]
        if "information_schema.TABLE_CONSTRAINTS" in q:
            return [_Doc({"CONSTRAINT_NAME": "uniq"})] if as_dict else [["uniq"]]
        if "GET_LOCK" in q:
            return [[1]]
        if "RELEASE_LOCK" in q:
            return [[1]]

        def out(rows):
            rows = [_Doc(dict(row)) for row in rows]
            return rows if as_dict else [[row.get(f, "") for f in list(row.keys())] for row in rows]

        # EBS nodes
        if "FROM `tabExecution Breakdown Node`" in q:
            rows = list(env.tables.get("Execution Breakdown Node", {}).values())
            if "WHERE project = %s" in q:
                rows = [r for r in rows if r.get("project") == params[0]]
            if "ORDER BY ebs_code" in q:
                rows.sort(key=lambda r: (r.get("ebs_code") or "", r.get("title") or "", r.get("name") or ""))
            else:
                rows.sort(key=lambda r: r.get("name") or "")
            return out(rows)
        # Project Location selects
        if "FROM `tabProject Location`" in q:
            rows = list(env.tables.get("Project Location", {}).values())
            if "WHERE `name` = %s" in q or "WHERE name = %s" in q:
                rows = [r for r in rows if r.get("name") == params[0]]
            elif "WHERE `project` = %s AND `boq_header` = %s" in q:
                rows = [r for r in rows if r.get("project") == params[0] and r.get("boq_header") == params[1]]
            elif "WHERE project = %s" in q:
                rows = [r for r in rows if r.get("project") == params[0]]
            elif "WHERE `name` IN" in q:
                names = set(params[1] if len(params) > 1 and isinstance(params[1], list | tuple) else params)
                rows = [r for r in rows if r.get("name") in names]
            if "COUNT(*)" in q:
                return out([{"total": len(rows)}])
            if q.startswith("SELECT `name` FROM") or q.startswith("SELECT name FROM"):
                return out([{"name": r["name"]} for r in rows])
            rows.sort(key=lambda r: r.get("name") or "")
            return out(rows)
        # Project
        if "FROM `tabProject`" in q and ("`name` = %s" in q or "name = %s" in q):
            row = env.tables.get("Project", {}).get(params[0])
            if not row:
                return out([])
            return out([row])
        # BOQ Header
        if "FROM `tabBOQ Header`" in q and ("WHERE `name` = %s" in q or "WHERE name = %s" in q):
            row = env.tables.get("BOQ Header", {}).get(params[0])
            return out([row] if row else [])
        # BOQ Item locking / select
        if "FROM `tabBOQ Item`" in q and "WHERE `name` = %s" in q:
            row = env.tables.get("BOQ Item", {}).get(params[0])
            return out([row] if row else [])
        if "FROM `tabBOQ Item`" in q and "WHERE name IN %s" in q:
            names = set(params[0] if isinstance(params[0], list | tuple) else [params[0]])
            rows = [r for r in env.tables.get("BOQ Item", {}).values() if r.get("name") in names]
            rows.sort(key=lambda r: r.get("name") or "")
            return out(rows)
        if "FROM `tabBOQ Item`" in q and "boq_header = %s" in q:
            rows = [r for r in env.tables.get("BOQ Item", {}).values() if r.get("boq_header") == params[0]]
            rows.sort(key=lambda r: r.get("name") or "")
            return out(rows)
        # BOQ Item Stage
        if "FROM `tabBOQ Item Stage`" in q:
            rows = list(env.tables.get("BOQ Item Stage", {}).values())
            if "WHERE boq_header = %s" in q and "AND boq_item IN %s" in q:
                hdr, items = params[0], set(params[1])
                rows = [r for r in rows if r.get("boq_header") == hdr and r.get("boq_item") in items]
                rows.sort(
                    key=lambda r: (r.get("boq_item") or "", r.get("stage_code") or "", r.get("name") or "")
                )
                return out(rows)
            if "WHERE `name` = %s" in q or "WHERE name = %s" in q:
                rows = [r for r in rows if r.get("name") == params[0]]
            elif "WHERE name IN %s" in q:
                names = set(params[0] if isinstance(params[0], list | tuple) else [params[0]])
                rows = [r for r in rows if r.get("name") in names]
            elif "WHERE boq_item IN %s" in q or "WHERE `boq_item` = %s" in q:
                key = params[0]
                if isinstance(key, list | tuple):
                    rows = [r for r in rows if r.get("boq_item") in set(key)]
                else:
                    rows = [r for r in rows if r.get("boq_item") == key]
            elif "WHERE boq_item = %s" in q:
                rows = [r for r in rows if r.get("boq_item") == params[0]]
            if "SELECT name, boq_item, planned_qty, measured_executed_qty, certified_qty" in q:
                rows = [
                    {
                        "name": r["name"],
                        "boq_item": r["boq_item"],
                        "planned_qty": r.get("planned_qty", 0),
                        "measured_executed_qty": r.get("measured_executed_qty", 0),
                        "certified_qty": r.get("certified_qty", 0),
                        "stage_status": r.get("stage_status"),
                        "percent_complete": r.get("percent_complete", 0),
                    }
                    for r in rows
                ]
            rows.sort(key=lambda r: r.get("name") or "")
            return out(rows)
        # Location Plan Standard / Exception
        if "FROM `tabLocation Plan Standard`" in q:
            rows = list(env.tables.get("Location Plan Standard", {}).values())
            if "`status` IN ('Approved', 'Superseded')" in q or "`status` = 'Approved'" in q:
                if "`boq_header` = %s" in q and len(params) == 1:
                    rows = [r for r in rows if r.get("boq_header") == params[0]]
                    if "`status` = 'Approved'" in q:
                        rows = [r for r in rows if r.get("status") == "Approved"]
            if (
                "WHERE `boq_header` = %s AND `boq_item` = %s" in q
                and "COALESCE(`boq_item_stage`, '') = %s" in q
            ):
                rows = [
                    r
                    for r in rows
                    if r.get("boq_header") == params[0]
                    and r.get("boq_item") == params[1]
                    and str(r.get("boq_item_stage") or "") == str(params[2] or "")
                ]
            elif "WHERE `boq_header` = %s AND `boq_item` = %s AND `boq_item_stage` = %s" in q:
                rows = [
                    r
                    for r in rows
                    if r.get("boq_header") == params[0]
                    and r.get("boq_item") == params[1]
                    and r.get("boq_item_stage") == params[2]
                ]
            elif "WHERE `boq_header` = %s AND `boq_item` = %s" in q:
                rows = [
                    r for r in rows if r.get("boq_header") == params[0] and r.get("boq_item") == params[1]
                ]
            elif "WHERE boq_item IN %s" in q:
                rows = [r for r in rows if r.get("boq_item") in set(params[0])]
            return out(rows[:1] if "LIMIT 1" in q else rows)
        if "FROM `tabLocation Unit Exception`" in q:
            rows = list(env.tables.get("Location Unit Exception", {}).values())
            if (
                "WHERE `boq_header` = %s AND `boq_item` = %s" in q
                and "COALESCE(`boq_item_stage`, '') = %s" in q
            ):
                rows = [
                    r
                    for r in rows
                    if r.get("boq_header") == params[0]
                    and r.get("boq_item") == params[1]
                    and str(r.get("boq_item_stage") or "") == str(params[2] or "")
                ]
            elif "WHERE boq_item IN %s" in q:
                rows = [r for r in rows if r.get("boq_item") in set(params[0])]
            return out(rows[:1] if "LIMIT 1" in q else rows)
        for child, parent in (
            ("Location Plan Standard Unit", "Location Plan Standard"),
            ("Location Unit Exception Line", "Location Unit Exception"),
        ):
            if f"FROM `tab{child}`" in q and f"INNER JOIN `tab{parent}`" in q:
                rows = [
                    row
                    for row in env.tables[child].values()
                    if env.tables[parent][row["parent"]]["boq_header"] == params[0]
                ]
                return out(sorted(rows, key=lambda row: row["name"]))
        if "FROM `tabProject Location Audit` WHERE `project` = %s" in q:
            rows = [r for r in env.tables["Project Location Audit"].values() if r.get("project") == params[0]]
            return out(sorted(rows, key=lambda r: (str(r.get("changed_on")), r["name"])))
        # Location Measurement Policy
        if "FROM `tabLocation Measurement Policy`" in q:
            rows = list(env.tables.get("Location Measurement Policy", {}).values())
            if "WHERE `name` = %s" in q:
                rows = [r for r in rows if r.get("name") == params[0]]
            elif "WHERE `boq_header` = %s AND `boq_item` = %s" in q:
                rows = [
                    r
                    for r in rows
                    if r.get("boq_header") == params[0]
                    and r.get("boq_item") == params[1]
                    and str(r.get("boq_item_stage") or "") == str(params[2] or "")
                ]
            elif (
                "WHERE `boq_header` = %s" in q and "ORDER BY `name` ASC FOR UPDATE" in q and "LIMIT" not in q
            ):
                if len(params) == 1:
                    rows = [r for r in rows if r.get("boq_header") == params[0]]
            elif "WHERE `boq_header` = %s" in q and "LIMIT 1" in q:
                if "`status` IN ('Active', 'Superseded')" in q:
                    rows = [
                        r
                        for r in rows
                        if r.get("boq_header") == params[0] and r.get("status") in ("Active", "Superseded")
                    ]
                else:
                    rows = [r for r in rows if r.get("boq_header") == params[0]]
                rows = rows[:1]
            elif "WHERE boq_item IN %s" in q:
                rows = [r for r in rows if r.get("boq_item") in set(params[0])]
            rows.sort(key=lambda r: r.get("name") or "")
            return out(rows)
        # Progress Measurement documents
        if "FROM `tabProgress Measurement`" in q and "Progress Measurement Line" not in q:
            rows = list(env.tables.get("Progress Measurement", {}).values())
            if "WHERE name = %s" in q or "WHERE `name` = %s" in q:
                rows = [r for r in rows if r.get("name") == params[0]]
            elif "WHERE name IN %s" in q:
                names = set(params[0])
                rows = [r for r in rows if r.get("name") in names]
            elif "WHERE pm.`boq_header` = %s" in q:
                rows = [r for r in rows if r.get("boq_header") == params[0]]
            if "ORDER BY name ASC" in q:
                rows.sort(key=lambda r: r.get("name") or "")
            return out(rows)
        # Progress Measurement Line joins
        if "FROM `tabProgress Measurement Line`" in q:
            line_rows = list(env.tables.get("Progress Measurement Line", {}).values())
            pm_rows = env.tables.get("Progress Measurement", {})
            if q.startswith("SELECT line.* FROM `tabProgress Measurement Line` line"):
                hdr = params[0]
                found = []
                for line in line_rows:
                    pm = pm_rows.get(line.get("parent"))
                    if not pm or pm.get("boq_header") != hdr:
                        continue
                    item = dict(line)
                    item.setdefault("parenttype", "Progress Measurement")
                    found.append(item)
                found.sort(key=lambda r: str(r.get("name") or ""))
                return out(found)
            if (
                "line.`project_location` IS NOT NULL" in q
                and "COALESCE(pm.`status`, '') NOT IN ('Rejected', 'Cancelled')" in q
            ):
                hdr = params[0]
                found = []
                for line in line_rows:
                    pm = pm_rows.get(line.get("parent"))
                    if (
                        pm
                        and pm.get("boq_header") == hdr
                        and str(pm.get("status") or "") not in ("Rejected", "Cancelled")
                        and str(line.get("project_location") or "").strip()
                    ):
                        found.append({"name": line.get("name")})
                        break
                return out(found)
            if "pm.boq_header = %s AND line.boq_item = %s" in q:
                hdr, item = params[0], params[1]
                as_of = str(params[2])[:10] if len(params) > 2 else ""
                rows = []
                for line in line_rows:
                    pm = pm_rows.get(line.get("parent"))
                    if (
                        not pm
                        or pm.get("boq_header") != hdr
                        or pm.get("status") != "Accepted"
                        or line.get("boq_item") != item
                    ):
                        continue
                    if as_of:
                        pm_date = str(pm.get("measurement_date") or "")[:10]
                        cutoff = str(pm.get("period_cutoff_date") or pm.get("measurement_date") or "")[:10]
                        if pm_date > as_of or cutoff > as_of:
                            continue
                    data = dict(line)
                    data.update(
                        {
                            "line_name": line.get("name"),
                            "pm_name": pm.get("name"),
                            "measurement_type": pm.get("measurement_type"),
                            "measurement_date": pm.get("measurement_date"),
                            "period_cutoff_date": pm.get("period_cutoff_date"),
                            "qs_accepted_on": pm.get("qs_accepted_on"),
                            "imported_on": pm.get("imported_on"),
                            "is_system_opening": pm.get("is_system_opening", 0),
                            "pm_creation": pm.get("creation"),
                        }
                    )
                    rows.append(data)
                rows.sort(
                    key=lambda r: (
                        str(r.get("measurement_date") or ""),
                        str(r.get("qs_accepted_on") or r.get("imported_on") or r.get("pm_creation") or ""),
                        r.get("pm_name") or "",
                        int(r.get("idx") or 0),
                    )
                )
                return out(rows)
            if (
                "pm.`boq_header` = %s" in q
                and "pm.`status` = 'Accepted'" in q
                and "line.`boq_item` = %s" in q
                and "COALESCE(line.`boq_item_stage`, '') = %s" in q
            ):
                hdr, item, stage = params[0], params[1], str(params[2] or "")
                found = []
                for line in line_rows:
                    pm = pm_rows.get(line.get("parent"))
                    if (
                        pm
                        and pm.get("boq_header") == hdr
                        and pm.get("status") == "Accepted"
                        and line.get("boq_item") == item
                        and str(line.get("boq_item_stage") or "") == stage
                    ):
                        found.append({"name": line.get("name")})
                        break
                return out(found)
            if (
                "WHERE pm.boq_header = %s" in q
                and "pm.status = 'Accepted'" in q
                and "line.boq_item = %s" not in q
                and "line.`boq_item` = %s" not in q
                and "line.boq_item IN %s" not in q
                and "line.`boq_item` IN %s" not in q
            ):
                # get_accepted_progress_as_of / matrix accepted lines
                hdr = params[0]
                rows = []
                for line in line_rows:
                    pm = pm_rows.get(line.get("parent"))
                    if not pm or pm.get("boq_header") != hdr or pm.get("status") != "Accepted":
                        continue
                    item = dict(line)
                    item.update(
                        {
                            "line_name": line.get("name"),
                            "pm_name": pm.get("name"),
                            "measurement_type": pm.get("measurement_type"),
                            "measurement_date": pm.get("measurement_date"),
                            "period_cutoff_date": pm.get("period_cutoff_date"),
                            "qs_accepted_on": pm.get("qs_accepted_on"),
                            "imported_on": pm.get("imported_on"),
                            "is_system_opening": pm.get("is_system_opening", 0),
                            "pm_creation": pm.get("creation"),
                        }
                    )
                    rows.append(item)
                if "line.boq_item = %s" in q:
                    rows = [r for r in rows if r.get("boq_item") == params[1]]
                if "line.`boq_item` = %s" in q:
                    rows = [r for r in rows if r.get("boq_item") == params[1]]
                if "line.boq_item IN %s" in q or "line.`boq_item` IN %s" in q:
                    names = set(params[1])
                    rows = [r for r in rows if r.get("boq_item") in names]
                rows.sort(
                    key=lambda r: (
                        str(r.get("period_cutoff_date") or ""),
                        str(r.get("measurement_date") or ""),
                        str(r.get("qs_accepted_on") or r.get("imported_on") or r.get("pm_creation") or ""),
                        r.get("pm_name") or "",
                        int(r.get("idx") or 0),
                    )
                )
                return out(rows)
            if "line.reference_measurement_line = %s" in q:
                row = []
                for r in line_rows:
                    pm = pm_rows.get(r.get("parent"))
                    if not pm or pm.get("status") != "Accepted":
                        continue
                    if (
                        r.get("reference_measurement_line") == params[0]
                        and float(r.get("period_qty_delta") or 0) < 0
                    ):
                        row.append(r)
                return out([{"period_qty_delta": r.get("period_qty_delta")} for r in row])
            # accepted target / item total join
            if "line.boq_item = %s" in q or "line.`boq_item` = %s" in q:
                accepted = []
                for line in line_rows:
                    pm = pm_rows.get(line.get("parent"))
                    if not pm or pm.get("status") != "Accepted":
                        continue
                    if line.get("boq_item") != params[0]:
                        continue
                    accepted.append(line)
                idx_param = 1
                if "line.boq_item_stage = %s" in q:
                    stage_val = params[idx_param]
                    idx_param += 1
                    accepted = [r for r in accepted if r.get("boq_item_stage") == stage_val]
                elif "(line.boq_item_stage IS NULL OR line.boq_item_stage = '')" in q:
                    accepted = [r for r in accepted if not r.get("boq_item_stage")]
                if "FOR UPDATE" in q and "pm.status = 'Accepted'" in q and "line.boq_item IN %s" in q:
                    return out(
                        [
                            {
                                "boq_item": r.get("boq_item"),
                                "boq_item_stage": r.get("boq_item_stage"),
                                "period_qty_delta": r.get("period_qty_delta"),
                            }
                            for r in accepted
                        ]
                    )
                if "line.project_location = %s" in q:
                    loc = params[idx_param]
                    accepted = [r for r in accepted if r.get("project_location") == loc]
                elif "COALESCE(line.project_location, '') = ''" in q:
                    accepted = [r for r in accepted if not r.get("project_location")]
                if "line.boq_item IN %s" in q or "line.`boq_item` IN %s" in q:
                    pass
                if "pm.name AS pm_name" in q or "pm.name as pm_name" in q:
                    return out(
                        [
                            {"pm_name": r.get("parent"), "period_qty_delta": r.get("period_qty_delta")}
                            for r in accepted
                        ]
                    )
                return out([{"period_qty_delta": r.get("period_qty_delta")} for r in accepted])
            if "line.boq_item IN %s" in q or "line.`boq_item` IN %s" in q:
                names = set(params[0])
                rows = []
                for line in line_rows:
                    pm = pm_rows.get(line.get("parent"))
                    if not pm or pm.get("status") != "Accepted":
                        continue
                    if line.get("boq_item") in names:
                        rows.append(
                            {
                                "boq_item": line.get("boq_item"),
                                "boq_item_stage": line.get("boq_item_stage"),
                                "period_qty_delta": line.get("period_qty_delta"),
                            }
                        )
                return out(rows)
            if "WHERE `name` = %s" in q or "WHERE name = %s" in q:
                row = [r for r in line_rows if r.get("name") == params[0]]
                return out(row)
            if "WHERE parent = %s" in q:
                rows = [
                    r
                    for r in line_rows
                    if r.get("parent") == params[0] and float(r.get("period_qty_delta") or 0) > 0
                ]
                return out(rows)
            if "WHERE `parent` = %s" in q:
                rows = [r for r in line_rows if r.get("parent") == params[0]]
                if "AND `period_qty_delta` > 0" in q:
                    rows = [r for r in rows if float(r.get("period_qty_delta") or 0) > 0]
                return out(rows)
            if "pm.boq_header = %s" in q and "Opening Measurement" in q:
                rows = []
                for line in line_rows:
                    pm = pm_rows.get(line.get("parent"))
                    if (
                        pm
                        and pm.get("boq_header") == params[0]
                        and pm.get("measurement_type") == "Opening Measurement"
                        and pm.get("status") == "Accepted"
                    ):
                        rows.append(line)
                return out(rows)
            if "opening_target_key" in q and "boq_header = %s" in q:
                rows = []
                for line in line_rows:
                    pm = pm_rows.get(line.get("parent"))
                    if (
                        pm
                        and pm.get("boq_header") == params[0]
                        and pm.get("measurement_type") == "Opening Measurement"
                        and pm.get("status") == "Accepted"
                    ):
                        rows.append(line)
                return out(rows)
            raise AssertionError(f"Unhandled PM line SQL: {q}")
        # User Permission
        if "FROM `tabUser Permission`" in q:
            rows = [
                r
                for r in env.tables.get("User Permission", {}).values()
                if r.get("user") == params[0] and r.get("allow") == params[1]
            ]
            return out(rows)
        # Version / mapping audits: empty
        if "FROM `tabVersion`" in q or "FROM `tabExecution Mapping Audit`" in q:
            return out([])
        if "FROM `tabStage Plan Revision`" in q:
            return out([])
        if "FROM `tabStage Plan Revision Line`" in q:
            return out([])
        if "FROM `tabBOQ Quantity Revision`" in q:
            return out([])
        if "FROM `tabBOQ Structure`" in q:
            return out(from_structure(env, q, params))
        raise AssertionError(f"Unhandled SQL in offline F3 test: {q}")


def from_structure(env, q, params):
    rows = list(env.tables.get("BOQ Structure", {}).values())
    if "WHERE it.boq_header = %s" in q:
        return []
    return rows


class _Runtime:
    def __init__(self, env: Env):
        self.env = env
        self.frappe = self._build_frappe()

    def _build_frappe(self):
        env = self.env
        frappe = types.ModuleType("frappe")

        class _Session:
            def __init__(self, environment):
                object.__setattr__(self, "_env", environment)

            @property
            def user(self):
                return self._env.user

            @user.setter
            def user(self, value):
                self._env.user = value

        frappe.session = _Session(env)
        frappe.local = env.local
        frappe.flags = types.SimpleNamespace()

        class ValidationError(Exception):
            pass

        class PermissionError(Exception):
            pass

        class DoesNotExistError(Exception):
            pass

        class QueryTimeoutError(Exception):
            pass

        class QueryDeadlockError(Exception):
            pass

        frappe.ValidationError = ValidationError
        frappe.PermissionError = PermissionError
        frappe.DoesNotExistError = DoesNotExistError
        frappe.QueryTimeoutError = QueryTimeoutError
        frappe.QueryDeadlockError = QueryDeadlockError
        frappe._ = lambda message: message

        def _throw(message, exc=None):
            raise (exc or ValidationError)(message)

        frappe.throw = _throw
        frappe.log_error = lambda *a, **k: None
        frappe.permissions = types.SimpleNamespace(get_user_permissions=lambda user=None: {})
        frappe.db = _DB(env)
        frappe.cache = lambda: types.SimpleNamespace(
            get_value=lambda *a, **k: None, set_value=lambda *a, **k: None
        )
        frappe.get_roles = lambda user=None: list(env.roles_by_user.get(user or env.session.user, []))
        frappe.has_websocket = False

        def has_permission(doctype, ptype="read", doc=None, user=None, throw=False):
            denied = doctype in env.failed_permissions
            if denied and throw:
                raise PermissionError("Not permitted.")
            return not denied

        frappe.has_permission = has_permission

        def get_all(
            doctype,
            filters=None,
            fields=None,
            pluck=None,
            order_by=None,
            limit_page_length=None,
            start=0,
            page_length=None,
            ignore_permissions=False,
            **kwargs,
        ):
            tables = env.read_tables()
            rows = [copy.deepcopy(row) for row in tables.get(doctype, {}).values() if _match(row, filters)]
            if order_by:
                clause = str(order_by).split(",")[0].strip()
                part, _, direction = clause.partition(" ")
                rows.sort(key=lambda r: str(r.get(part) or ""), reverse=direction.lower() == "desc")
            if pluck:
                return [r.get(pluck) for r in rows]
            if fields:
                rows = [dict({field: row.get(field) for field in fields}) for row in rows]
            if page_length not in (None, 0):
                return rows[start : start + page_length]
            if limit_page_length not in (None, 0):
                return rows[start : start + limit_page_length]
            return rows

        frappe.get_all = get_all
        frappe.get_list = get_all

        def get_doc(arg, name=None, for_update=False, **kwargs):
            if isinstance(arg, dict):
                doc = _FakeDoc(env, arg)
                return doc
            row = env.tables.get(arg, {}).get(name)
            if row is None:
                raise DoesNotExistError(f"{arg} {name}")
            return _FakeDoc(env, copy.deepcopy(row), existing_name=name, doctype=arg)

        frappe.get_doc = get_doc

        def parse_json(value):
            if isinstance(value, str):
                return json.loads(value)
            return value

        frappe.parse_json = parse_json
        counter = {"n": 0}

        def generate_hash(length=8):
            counter["n"] += 1
            return f"{counter['n']:0{max(1, int(length))}x}"

        frappe.generate_hash = generate_hash

        def getdate(value=None):
            if value is None:
                value = env.today
            if isinstance(value, datetime):
                return value.date()
            if isinstance(value, date):
                return value
            return date.fromisoformat(str(value)[:10])

        def get_datetime(value=None):
            if value is None:
                value = env.now
            if isinstance(value, datetime):
                return value
            text = str(value)
            if len(text) == 10:
                return datetime.fromisoformat(text + " 00:00:00")
            return datetime.fromisoformat(text.replace("T", " ")[:26])

        frappe.utils = types.SimpleNamespace(
            nowdate=lambda: env.today,
            now_datetime=lambda: datetime.fromisoformat(env.now),
            now=lambda: env.now,
            getdate=getdate,
            get_datetime=get_datetime,
            cint=lambda value: int(value or 0),
            flt=lambda value, precision=None: float(value or 0),
            get_system_timezone=lambda: "UTC",
        )
        return frappe


def _wrap_value(value):
    if isinstance(value, dict):
        return _Doc({k: _wrap_value(v) for k, v in value.items()})
    if isinstance(value, list):
        return [_wrap_value(v) for v in value]
    return value


@contextlib.contextmanager
def _runtime_context():
    env = Env()
    runtime = _Runtime(env)
    frappe = runtime.frappe

    class _FakeBaseDocument:
        def __init__(self, data=None):
            object.__setattr__(self, "_data", copy.deepcopy(dict(data or {})))
            object.__setattr__(self, "flags", types.SimpleNamespace())
            object.__setattr__(self, "name", (data or {}).get("name"))
            for key, value in (data or {}).items():
                if key == "lines":
                    lines = []
                    for row in value or []:
                        child = _FakeChild(env, row)
                        lines.append(child)
                    object.__setattr__(self, "lines", lines)
                else:
                    object.__setattr__(self, key, _wrap_value(value))

        def __getattr__(self, key):
            if key.startswith("_"):
                raise AttributeError(key)
            return None

        def get(self, key, default=None):
            if key == "lines":
                return getattr(self, "lines", [])
            return getattr(self, key, default)

        def set(self, key, value):
            object.__setattr__(self, key, value)

        def is_new(self):
            return not bool(getattr(self, "name", None))

        def get_doc_before_save(self):
            return None

        def __setattr__(self, key, value):
            if key.startswith("_") or key in ("flags", "lines", "name"):
                object.__setattr__(self, key, value)
            else:
                object.__setattr__(self, key, _wrap_value(value))

    model = types.ModuleType("frappe.model")
    document = types.ModuleType("frappe.model.document")
    document.Document = _FakeBaseDocument
    model.document = document

    construction = types.ModuleType("construction")
    construction.__path__ = []
    api_pkg = types.ModuleType("construction.api")
    api_pkg.__path__ = []
    services = types.ModuleType("construction.services")
    services.__path__ = []

    scope_api = types.ModuleType("construction.api.scope_context_api")
    scope_api.get_user_scope_context = lambda user=None: None

    feature_flags = types.ModuleType("construction.services.feature_flags")

    def is_enabled(name):
        return bool(env.settings.get(name, env.flags.get(name, 0)))

    feature_flags.is_enabled = is_enabled

    boq_transactions = types.ModuleType("construction.services.boq_transactions")

    def current_boq_sql(query, values, **kwargs):
        return frappe.db.sql(query, values, **kwargs)

    boq_transactions.current_boq_sql = current_boq_sql

    boq_operational = types.ModuleType("construction.services.boq_operational")
    boq_operational.TOLERANCE = 0.001

    def get_effective_planning_qty_item(item_name, *, as_of_date=None):
        if (item_name, as_of_date) in env.unit_plans:
            return env.unit_plans[(item_name, as_of_date)]
        row = env.tables.get("BOQ Item", {}).get(item_name)
        if not row:
            return 0.0
        return float(row.get("current_revised_qty", row.get("quantity") or 0))

    boq_operational.get_effective_planning_qty = get_effective_planning_qty_item
    boq_operational.get_latest_effective_scope_revision = lambda boq_item, as_of_date=None: None

    boq_valuation = types.ModuleType("construction.services.boq_valuation")
    boq_valuation.RATE_BASIS_UNCHANGED = "Rate Unchanged"
    boq_valuation.parse_bands = lambda value: []

    execution_tree_rules = types.ModuleType("construction.services.execution_tree_rules")
    execution_tree_rules.BROWSE_ROLES = frozenset(
        {"Site Engineer", "QS Engineer", "Project Manager", "Construction Owner", "System Manager"}
    )

    access = types.ModuleType("construction.services.project_location_access")
    access.clear_request_cache = lambda: None

    def resolve_location_access(project, boq_header, ptype, user=None, locking=False):
        user = user or frappe.session.user
        roles = set(env.roles_by_user.get(user, []))
        visible = env.access_visible.get((user, boq_header), None)
        allowed = user == "Administrator" or bool(roles)
        full = allowed and visible is None
        if not allowed:
            visible = set()
        return {
            "allowed": allowed,
            "full_header": full,
            "reason": "test",
            "visible_names": None if full else visible,
            "locking": locking,
        }

    access.resolve_location_access = resolve_location_access
    access.visible_location_names = lambda user, project, boq_header: (
        None if user == "Administrator" else (env.access_visible.get((user, boq_header), None))
    )
    access.assert_header_read = lambda project, boq_header, user=None: None

    locations = types.ModuleType("construction.services.project_locations")

    def assert_new_location_work_allowed(
        project, boq_header, boq_item=None, boq_item_stage=None, *, locking=False
    ):
        if env.locations_state == "suspended":
            raise frappe.ValidationError("Project Locations are suspended for this BOQ Header.")
        if env.locations_state == "disabled":
            raise frappe.ValidationError("Project Locations are disabled for this BOQ Header.")
        if env.locations_state == "unknown":
            raise frappe.ValidationError("Location history could not be determined.")
        return {"state": "enabled", "locking": locking}

    def assert_aggregate_fallback_allowed(
        project, boq_header, boq_item=None, boq_item_stage=None, *, locking=False
    ):
        if env.locations_state == "unknown":
            raise frappe.ValidationError("Location history could not be determined.")
        return {"state": env.locations_state, "locking": locking}

    def mark_location_referenced(name, reason=""):
        row = env.tables.get("Project Location", {}).get(name)
        if row:
            row["is_referenced"] = 1
        return True

    locations.assert_new_location_work_allowed = assert_new_location_work_allowed
    locations.assert_aggregate_fallback_allowed = assert_aggregate_fallback_allowed
    locations.mark_location_referenced = mark_location_referenced
    locations.resolve_location_operating_state = lambda project, boq_header, locking=False: {
        "state": env.locations_state
    }

    location_plans = types.ModuleType("construction.services.location_plans")

    def resolve_unit_effective_plan(
        boq_header, boq_item, boq_item_stage, project_location, as_of_date=None, *, locking=False
    ):
        key = (boq_item, boq_item_stage, project_location)
        if key not in env.unit_plans:
            return {
                "applicable": False,
                "reason": "no_standard",
                "effective_qty": "0.00",
                "exception_qty": "0.00",
            }
        standard = Decimal(str(env.unit_plans[key]))
        exception = Decimal(str(env.unit_plan_exceptions.get(key, "0.00")))
        return {
            "applicable": True,
            "reason": "applicable",
            "effective_qty": f"{standard + exception:.2f}",
            "exception_qty": f"{exception:.2f}",
        }

    location_plans.resolve_unit_effective_plan = resolve_unit_effective_plan

    rules_mod = _load_module("fd21_measurement_rules_in_runtime", RULES_PATH)

    pm_services = types.ModuleType("construction.services.progress_measurement")
    services.location_measurement_rules = rules_mod
    services.project_location_access = access
    services.project_locations = locations
    services.location_plans = location_plans
    services.progress_measurement = pm_services

    modules = {
        "frappe": frappe,
        "frappe.utils": frappe.utils,
        "frappe.model": model,
        "frappe.model.document": document,
        "construction": construction,
        "construction.api": api_pkg,
        "construction.api.scope_context_api": scope_api,
        "construction.services": services,
        "construction.services.location_measurement_rules": rules_mod,
        "construction.services.project_location_access": access,
        "construction.services.project_locations": locations,
        "construction.services.location_plans": location_plans,
        "construction.services.feature_flags": feature_flags,
        "construction.services.boq_transactions": boq_transactions,
        "construction.services.boq_operational": boq_operational,
        "construction.services.boq_valuation": boq_valuation,
        "construction.services.execution_tree_rules": execution_tree_rules,
    }
    for name, module in modules.items():
        sys.modules[name] = module
    try:
        policy_mod = _load_module("fd21_policy_service_under_test", POLICY_SERVICE_PATH)
        services.location_measurement_policy = policy_mod
        sys.modules["construction.services.location_measurement_policy"] = policy_mod
        pm_mod = _load_module("fd21_progress_service_under_test", PROGRESS_SERVICE_PATH)
        sys.modules["construction.services.progress_measurement"] = pm_mod
        services.progress_measurement = pm_mod
        api_pkg.scope_context_api = scope_api
        services.location_matrix = None

        matrix_mod = _load_module("fd21_matrix_service_under_test", MATRIX_SERVICE_PATH)
        services.location_matrix = matrix_mod
        sys.modules["construction.services.location_matrix"] = matrix_mod

        # Real controllers loaded against the fake Document base and real services.
        pm_doc_pkg = types.ModuleType("construction.construction.doctype.progress_measurement")
        pm_doc_pkg.__path__ = []
        sys.modules["construction.construction.doctype.progress_measurement"] = pm_doc_pkg
        sys.modules["construction.construction.doctype.progress_measurement.progress_measurement"] = (
            pm_doc_pkg
        )
        pm_ctrl = _load_module(
            "construction.construction.doctype.progress_measurement.progress_measurement",
            PROGRESS_CONTROLLER_PATH,
        )
        pm_doc_pkg.ProgressMeasurement = pm_ctrl.ProgressMeasurement

        policy_pkg = types.ModuleType("construction.construction.doctype.location_measurement_policy")
        policy_pkg.__path__ = []
        sys.modules["construction.construction.doctype.location_measurement_policy"] = policy_pkg
        policy_ctrl = _load_module(
            "construction.construction.doctype.location_measurement_policy.location_measurement_policy",
            POLICY_CONTROLLER_PATH,
        )
        policy_pkg.LocationMeasurementPolicy = policy_ctrl.LocationMeasurementPolicy

        def whitelist(*a, **k):
            if a and callable(a[0]):
                return a[0]
            return lambda fn: fn

        frappe.whitelist = whitelist
        matrix_api = _load_module("fd21_matrix_api_under_test", MATRIX_API_PATH)
        sys.modules["construction.api.location_matrix_api"] = matrix_api
        api_pkg.location_matrix_api = matrix_api

        yield types.SimpleNamespace(
            env=env,
            frappe=frappe,
            rules=rules_mod,
            policy=policy_mod,
            pm=pm_mod,
            pm_ctrl=pm_ctrl.ProgressMeasurement,
            policy_ctrl=policy_ctrl.LocationMeasurementPolicy,
            matrix=matrix_mod,
            matrix_api=matrix_api,
            access=access,
            locations=locations,
            location_plans=location_plans,
        )
    finally:
        for name in _STUB_NAMES:
            sys.modules.pop(name, None)


def _seed_e04(
    env: Env, rt, *, units=("PLOC-001", "PLOC-002", "PLOC-003"), stage="STG-LINE", item="ITEM-LINE"
):
    env.add_project()
    env.add_header("SA", status="Locked", enabled=1)
    env.add_item(item, header="SA", unit="m", quantity="200", has_stages=1)
    env.add_stage(stage, item, "200", code="Linear Stage")
    codes = ("SA-001", "SA-002", "SA-003")
    for idx, loc in enumerate(units):
        env.add_unit(loc, codes[idx], header="SA", title_en=f"Villa {idx+1}", title_ar=f"فيلا {idx+1}")
    env.add_user("site@example.test", "Site Engineer")
    env.add_user("qs@example.test", "QS Engineer", qs_project="PRJ-1")
    env.add_user("qs2@example.test", "QS Engineer", qs_project="PRJ-1")
    env.add_user("contracts@example.test", "Contracts Manager")
    env.add_user("pm@example.test", "Project Manager")
    env.add_policy("LMP-00001", "SA", item, stage, "Location Based", version=1, status="Active")
    env.unit_plans[(item, stage, "PLOC-001")] = "200.00"
    env.unit_plans[(item, stage, "PLOC-002")] = "200.00"
    env.unit_plans[(item, stage, "PLOC-003")] = "200.00"


def _make_pm_draft(
    rt,
    *,
    lines,
    boq_header="SA",
    measurement_type="Regular Period",
    date="2026-12-14",
    cutoff=None,
    supporting_evidence=None,
    notes=None,
    user=None,
    project="PRJ-1",
):
    env = rt.env
    if user:
        env.user = user
    payload = {
        "doctype": "Progress Measurement",
        "project": project,
        "boq_header": boq_header,
        "measurement_type": measurement_type,
        "measurement_date": date,
        "period_cutoff_date": cutoff or date,
        "supporting_evidence": supporting_evidence,
        "notes": notes,
        "status": "Draft",
        "lines": [],
    }
    doc = rt.pm_ctrl(payload)
    for line in lines:
        child = _FakeChild(env, dict(line))
        doc.lines.append(child)
    doc.validate()
    # Persist through the fake DB in the same shape the service reads.
    env.seq += 1
    name = f"PM-{boq_header}-{env.seq:05d}"
    doc.name = name
    row = {
        "name": name,
        "doctype": "Progress Measurement",
        "project": doc.project,
        "boq_header": doc.boq_header,
        "measurement_type": doc.measurement_type,
        "measurement_date": doc.measurement_date,
        "period_cutoff_date": doc.period_cutoff_date,
        "status": "Draft",
        "supporting_evidence": doc.supporting_evidence,
        "notes": doc.notes,
        "execution_node_filter": getattr(doc, "execution_node_filter", None),
        "creation": f"{env.today} 00:00:00",
        "modified": f"{env.today} 00:00:00",
    }
    env.tables["Progress Measurement"][name] = row
    for idx, line in enumerate(doc.lines, start=1):
        env.seq += 1
        line_name = line.get("name") or f"PML-{env.seq:05d}"
        data = dict(line)
        data.pop("name", None)
        data.update(
            {
                "name": line_name,
                "parent": name,
                "parenttype": "Progress Measurement",
                "parentfield": "lines",
                "idx": idx,
                "doctype": CHILD_LINE_DOCTYPE,
            }
        )
        env.tables["Progress Measurement Line"][line_name] = data
    return name


# ---------------------------------------------------------------------------
# Pure rule vectors
# ---------------------------------------------------------------------------


def test_strict_raw_2dp_validation_and_round_half_up():
    assert rules.parse_raw_decimal("40", "Qty") == Decimal("40.00")
    assert rules.parse_raw_decimal("40.5", "Qty") == Decimal("40.50")
    with pytest.raises(rules.MeasurementRuleError, match="two decimal"):
        rules.parse_raw_decimal("40.005", "Qty")
    with pytest.raises(rules.MeasurementRuleError, match="two decimal"):
        rules.parse_raw_decimal("40.000", "Qty")
    with pytest.raises(rules.MeasurementRuleError, match="negative"):
        rules.parse_raw_decimal("-0.01", "Qty", allow_negative=False)
    with pytest.raises(rules.MeasurementRuleError):
        rules.parse_raw_decimal("nan", "Qty")
    with pytest.raises(rules.MeasurementRuleError):
        rules.parse_raw_decimal(True, "Qty")
    # 33.33% * 30.01 = 9.998? Use exact half-up boundary: 50% * 10.01 = 5.005 -> 5.01
    computed = rules.compute_entry(
        rules.ENTRY_PERCENT_UNIT_STAGE,
        "50.00",
        0,
        has_stage=True,
        policy_mode=rules.LOCATION_BASED,
        has_project_location=True,
        basis_qty="10.01",
    )
    assert computed["target_cumulative"] == Decimal("5.01")
    assert computed["delta"] == Decimal("5.01")
    assert rules.opening_target_key("SA", "ITEM", "STG") == "SA::ITEM::STG"
    assert rules.opening_target_key("SA", "ITEM", "STG", "PLOC-1") == "SA::ITEM::STG|loc:PLOC-1"
    assert rules.reference_locations_match("", "") and not rules.reference_locations_match("PLOC-1", "")


def test_six_entry_modes_compatibility_and_values():
    # Aggregate direct item percent
    item = rules.compute_entry(
        rules.ENTRY_PERCENT_ITEM,
        "33.33",
        0,
        has_stage=False,
        policy_mode=rules.AGGREGATE,
        has_project_location=False,
        basis_qty="100.00",
    )
    assert item["target_cumulative"] == Decimal("33.33")
    # Aggregate stage percent
    stage = rules.compute_entry(
        rules.ENTRY_PERCENT_STAGE,
        "50.00",
        0,
        has_stage=True,
        policy_mode=rules.AGGREGATE,
        has_project_location=False,
        stage_planned_qty="40.00",
    )
    assert stage["delta"] == Decimal("20.00")
    # Unit item percent (ROUND_HALF_UP: 12.50% * 80.04 = 10.005 -> 10.01)
    unit_item = rules.compute_entry(
        rules.ENTRY_PERCENT_UNIT_ITEM,
        "12.50",
        0,
        has_stage=False,
        policy_mode=rules.LOCATION_BASED,
        has_project_location=True,
        basis_qty="80.04",
    )
    assert unit_item["target_cumulative"] == Decimal("10.01")
    # Unit stage percent
    unit_stage = rules.compute_entry(
        rules.ENTRY_PERCENT_UNIT_STAGE,
        "33.33",
        0,
        has_stage=True,
        policy_mode=rules.LOCATION_BASED,
        has_project_location=True,
        basis_qty="30.00",
    )
    assert unit_stage["target_cumulative"] == Decimal("10.00")
    # Cumulative negative ordinary movement is allowed when target >= 0
    neg = rules.compute_entry(
        rules.ENTRY_CUMULATIVE,
        "18.00",
        20.00,
        has_stage=True,
        policy_mode=rules.LOCATION_BASED,
        has_project_location=True,
    )
    assert neg["delta"] == Decimal("-2.00") and neg["resulting_cumulative_qty"] == Decimal("18.00")
    with pytest.raises(rules.MeasurementRuleError, match="negative"):
        rules.compute_entry(
            rules.ENTRY_CUMULATIVE,
            "-0.01",
            0,
            has_stage=False,
            policy_mode=rules.LOCATION_BASED,
            has_project_location=True,
        )
    # Compatibility negatives
    with pytest.raises(rules.MeasurementRuleError):
        rules.validate_entry_mode(
            rules.ENTRY_PERCENT_UNIT_STAGE,
            has_stage=True,
            policy_mode=rules.AGGREGATE,
            has_project_location=False,
        )
    with pytest.raises(rules.MeasurementRuleError):
        rules.validate_entry_mode(
            rules.ENTRY_PERCENT_STAGE,
            has_stage=True,
            policy_mode=rules.LOCATION_BASED,
            has_project_location=True,
        )
    with pytest.raises(rules.MeasurementRuleError):
        rules.validate_entry_mode(
            rules.ENTRY_PERCENT_ITEM,
            has_stage=True,
            policy_mode=rules.AGGREGATE,
            has_project_location=False,
        )
    assert rules.mode_switch_requires_cutover(rules.AGGREGATE, rules.LOCATION_BASED, True)
    assert not rules.mode_switch_requires_cutover(rules.AGGREGATE, rules.LOCATION_BASED, False)
    assert not rules.mode_switch_requires_cutover(rules.AGGREGATE, rules.EVIDENCE_ONLY, True)


# ---------------------------------------------------------------------------
# T10 / E04 — independent prior balances, one sheet, 113.00
# ---------------------------------------------------------------------------


def test_t10_e04_unit_openings_deltas_and_113_accepted_with_replay():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.add_opening_line("PM-OPEN-1", "ITEM-LINE", "STG-LINE", "PLOC-001", "30.00")
        env.add_opening_line("PM-OPEN-2", "ITEM-LINE", "STG-LINE", "PLOC-002", "40.00")
        env.add_opening_line("PM-OPEN-3", "ITEM-LINE", "STG-LINE", "PLOC-003", "20.00")
        name = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "40.00",
                },
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-002",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "55.00",
                },
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-003",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "18.00",
                },
            ],
        )
        lines = sorted(
            [row for row in env.tables["Progress Measurement Line"].values() if row.get("parent") == name],
            key=lambda row: row.get("idx"),
        )
        assert [row["project_location"] for row in lines] == ["PLOC-001", "PLOC-002", "PLOC-003"]
        assert [row["previous_accepted_qty"] for row in lines] == [30.0, 40.0, 20.0]
        assert [row["period_qty_delta"] for row in lines] == [10.0, 15.0, -2.0]
        assert [row["resulting_cumulative_qty"] for row in lines] == [40.0, 55.0, 18.0]
        assert [row["entered_value_raw"] for row in lines] == ["40.00", "55.00", "18.00"]
        assert [row["measurement_policy_version"] for row in lines] == [1, 1, 1]
        assert [
            row["opening_target_key"]
            for row in env.tables["Progress Measurement Line"].values()
            if row.get("parent", "").startswith("PM-OPEN")
        ] == [
            "SA::ITEM-LINE::STG-LINE|loc:PLOC-001",
            "SA::ITEM-LINE::STG-LINE|loc:PLOC-002",
            "SA::ITEM-LINE::STG-LINE|loc:PLOC-003",
        ]
        assert sum(row["period_qty_delta"] for row in lines) == pytest.approx(23.0)

        # Submit as Site Engineer and accept as QS Engineer.
        env.user = "site@example.test"
        sub = rt.pm.submit_progress_measurement(name)
        assert sub["success"] and sub["submitted_by"] == "site@example.test"
        env.user = "qs@example.test"
        accepted = rt.pm.accept_progress_measurement(name)
        assert accepted["success"] and not accepted["already_accepted"]
        assert env.tables["BOQ Item Stage"]["STG-LINE"]["measured_executed_qty"] == pytest.approx(113.0)
        assert env.tables["BOQ Item"]["ITEM-LINE"]["quantity_executed"] == pytest.approx(113.0)
        assert env.tables["Progress Measurement"][name]["status"] == "Accepted"
        assert env.tables["Progress Measurement Line"][lines[0]["name"]]["period_qty_delta"] == pytest.approx(
            10.0
        )
        # repeat acceptance is idempotent and adds nothing
        replay = rt.pm.accept_progress_measurement(name)
        assert replay["already_accepted"] is True
        assert env.tables["BOQ Item Stage"]["STG-LINE"]["measured_executed_qty"] == pytest.approx(113.0)
        assert env.tables["Project Location"]["PLOC-001"]["is_referenced"] == 1


def test_ordinary_negative_cumulative_needs_no_attachment_and_result_nonnegative():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.add_opening_line("PM-OPEN-1", "ITEM-LINE", "STG-LINE", "PLOC-001", "20.00")
        name = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "18.00",
                }
            ],
            supporting_evidence=None,
        )
        env.user = "site@example.test"
        rt.pm.submit_progress_measurement(name)
        env.user = "qs@example.test"
        res = rt.pm.accept_progress_measurement(name)
        assert res["success"]
        line = next(r for r in env.tables["Progress Measurement Line"].values() if r.get("parent") == name)
        assert line["period_qty_delta"] == pytest.approx(-2.0)
        assert line["resulting_cumulative_qty"] == pytest.approx(18.0)
        # Negative target itself rejected at draft validation
        with pytest.raises(frappe_error(rt), match="negative"):
            _make_pm_draft(
                rt,
                lines=[
                    {
                        "boq_item": "ITEM-LINE",
                        "boq_item_stage": "STG-LINE",
                        "project_location": "PLOC-001",
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "-1.00",
                    }
                ],
            )


def frappe_error(rt):
    return rt.frappe.ValidationError


# ---------------------------------------------------------------------------
# T08 / T09 — policies, Aggregate without units, Evidence Only, blank vs 0
# ---------------------------------------------------------------------------


def _seed_aggregate(rt):
    env = rt.env
    env.add_project()
    env.add_header("SA", status="Locked", enabled=1)
    env.add_item("ITEM-DIRECT", header="SA", unit="m", quantity="100", has_stages=0)
    env.add_item("ITEM-STAGED", header="SA", unit="m", quantity="100", has_stages=1)
    env.add_stage("STG-1", "ITEM-STAGED", "100", code="Stage 1")
    env.add_user("site@example.test", "Site Engineer")
    env.add_user("qs@example.test", "QS Engineer", qs_project="PRJ-1")
    env.add_user("qs2@example.test", "QS Engineer", qs_project="PRJ-1")
    env.add_user("contracts@example.test", "Contracts Manager")
    env.add_user("pm@example.test", "Project Manager")


def test_t08_policy_lifecycle_aggregate_without_units_and_duplicate_scope_rejected():
    with _runtime_context() as rt:
        env = rt.env
        _seed_aggregate(rt)
        # QS proposes; Commercial approves.
        env.user = "qs@example.test"
        proposed = rt.matrix_api.propose_location_measurement_policy(
            "PRJ-1",
            "SA",
            "ITEM-DIRECT",
            "Aggregate",
            "2026-12-14",
        )
        assert proposed["status"] == "Draft" and proposed["policy_version"] == 1
        # Direct Desk write cannot jump straight to Active.
        direct = rt.policy_ctrl(
            {
                "doctype": "Location Measurement Policy",
                "project": "PRJ-1",
                "boq_header": "SA",
                "boq_item": "ITEM-DIRECT",
                "measurement_mode": "Aggregate",
                "effective_date": "2026-12-14",
                "status": "Active",
            }
        )
        with pytest.raises(rt.frappe.ValidationError):
            direct.validate()
        # QS cannot approve own proposal
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.approve_location_measurement_policy(proposed["name"])
        env.user = "contracts@example.test"
        approved = rt.matrix_api.approve_location_measurement_policy(proposed["name"])
        assert approved["status"] == "Active" and approved["approved_by"] == "contracts@example.test"
        # Aggregate works with no Project Locations and no unit on the line.
        env.user = "site@example.test"
        name = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-DIRECT",
                    "entry_mode": "Percent of Item Planned",
                    "entered_value_raw": "25.00",
                }
            ],
        )
        line = next(r for r in env.tables["Progress Measurement Line"].values() if r.get("parent") == name)
        assert line["project_location"] is None
        assert line["basis_qty_snapshot"] == pytest.approx(100.0)
        assert line["period_qty_delta"] == pytest.approx(25.0)
        assert line["resulting_cumulative_qty"] == pytest.approx(25.0)
        rt.pm.submit_progress_measurement(name)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(name)
        assert env.tables["BOQ Item"]["ITEM-DIRECT"]["quantity_executed"] == pytest.approx(25.0)

        # Staged item rejects a blank/direct policy scope (duplicate direct claim).
        env.user = "qs@example.test"
        with pytest.raises(rt.frappe.ValidationError, match="Staged items"):
            rt.policy.propose_location_measurement_policy(
                "PRJ-1",
                "SA",
                "ITEM-STAGED",
                "Aggregate",
                "2026-12-14",
            )
        # Direct item rejects a stage-scoped policy.
        with pytest.raises((rt.frappe.ValidationError, rt.frappe.DoesNotExistError)):
            rt.policy.propose_location_measurement_policy(
                "PRJ-1",
                "SA",
                "ITEM-DIRECT",
                "Aggregate",
                "2026-12-14",
                boq_item_stage="STG-1",
            )
        # A second same-scope Active policy replaces via supersession; duplicate active never persists.
        p2 = rt.policy.propose_location_measurement_policy(
            "PRJ-1",
            "SA",
            "ITEM-STAGED",
            "Aggregate",
            "2026-12-14",
            boq_item_stage="STG-1",
        )
        env.user = "contracts@example.test"
        a2 = rt.policy.approve_location_measurement_policy(p2["name"])
        assert a2["status"] == "Active"
        env.user = "qs@example.test"
        p3 = rt.policy.propose_location_measurement_policy(
            "PRJ-1",
            "SA",
            "ITEM-STAGED",
            "Aggregate",
            "2026-12-15",
            boq_item_stage="STG-1",
        )
        env.user = "contracts@example.test"
        a3 = rt.policy.approve_location_measurement_policy(p3["name"])
        assert a3["superseded_policy"] == p2["name"]
        active = [
            row
            for row in env.tables["Location Measurement Policy"].values()
            if row.get("boq_item") == "ITEM-STAGED" and row.get("status") == "Active"
        ]
        assert len(active) == 1 and active[0]["name"] == p3["name"]


def test_t09_evidence_only_contributes_zero_and_blank_vs_explicit_zero():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.add_policy("LMP-EV", "SA", "ITEM-LINE", "STG-LINE", "Evidence Only", version=2, status="Active")
        # supersede the previously active Location Based policy row
        env.tables["Location Measurement Policy"]["LMP-00001"]["status"] = "Superseded"
        env.user = "site@example.test"
        name = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "10.00",
                }
            ],
        )
        line = next(r for r in env.tables["Progress Measurement Line"].values() if r.get("parent") == name)
        assert line["period_qty_delta"] == 0.0
        assert line["resulting_cumulative_qty"] == 0.0
        assert line["entered_value_raw"] == "10.00"
        assert line["measurement_policy_version"] == 2
        rt.pm.submit_progress_measurement(name)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(name)
        assert env.tables["BOQ Item Stage"]["STG-LINE"]["measured_executed_qty"] == 0.0
        assert env.tables["BOQ Item"]["ITEM-LINE"]["quantity_executed"] == 0.0
        # Duplicate unit in the same sheet is rejected.
        env.user = "site@example.test"
        with pytest.raises(rt.frappe.ValidationError, match="Duplicate target"):
            _make_pm_draft(
                rt,
                lines=[
                    {
                        "boq_item": "ITEM-LINE",
                        "boq_item_stage": "STG-LINE",
                        "project_location": "PLOC-001",
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "10.00",
                    },
                    {
                        "boq_item": "ITEM-LINE",
                        "boq_item_stage": "STG-LINE",
                        "project_location": "PLOC-001",
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "12.00",
                    },
                ],
            )
        # Explicit 0.00 is persisted and distinct from a blank cell (no row).
        env.tables["Location Measurement Policy"]["LMP-EV"]["status"] = "Superseded"
        env.tables["Location Measurement Policy"]["LMP-00001"]["status"] = "Active"
        zero_sheet = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-002",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "0.00",
                }
            ],
        )
        zline = next(
            r for r in env.tables["Progress Measurement Line"].values() if r.get("parent") == zero_sheet
        )
        assert zline["entered_value_raw"] == "0.00"
        assert zline["is_explicit_zero"] == 1
        assert zline["period_qty_delta"] == 0.0
        assert zline["resulting_cumulative_qty"] == 0.0


def test_t09_six_entry_modes_through_controller_with_frozen_basis():
    with _runtime_context() as rt:
        env = rt.env
        _seed_aggregate(rt)
        env.add_unit("PLOC-D1", "SA-101", header="SA")
        env.add_item("ITEM-AGG-D", header="SA", unit="m", quantity="100", has_stages=0)
        env.add_item("ITEM-AGG-S", header="SA", unit="m", quantity="100", has_stages=1)
        env.add_stage("STG-AGG", "ITEM-AGG-S", "50")
        env.add_item("ITEM-LB-D", header="SA", unit="m", quantity="90", has_stages=0)
        env.add_item("ITEM-LB-S", header="SA", unit="m", quantity="100", has_stages=1)
        env.add_stage("STG-LB", "ITEM-LB-S", "60")
        env.unit_plans[("ITEM-LB-D", None, "PLOC-D1")] = "75.00"
        env.unit_plan_exceptions[("ITEM-LB-D", None, "PLOC-D1")] = "5.00"
        env.unit_plans[("ITEM-LB-S", "STG-LB", "PLOC-D1")] = "40.00"
        env.unit_plan_exceptions[("ITEM-LB-S", "STG-LB", "PLOC-D1")] = "0.00"
        env.add_policy("LMP-AGG-D", "SA", "ITEM-AGG-D", None, "Aggregate", version=1, status="Active")
        env.add_policy("LMP-AGG-S", "SA", "ITEM-AGG-S", "STG-AGG", "Aggregate", version=1, status="Active")
        env.add_policy("LMP-LB-D", "SA", "ITEM-LB-D", None, "Location Based", version=2, status="Active")
        env.add_policy("LMP-LB-S", "SA", "ITEM-LB-S", "STG-LB", "Location Based", version=2, status="Active")
        env.user = "site@example.test"

        # 1 Incremental (Aggregate direct) + percent_retention preserved
        inc_sheet = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-AGG-D",
                    "entry_mode": "Incremental",
                    "entered_value_raw": "10.50",
                    "percent_retention": "5.00",
                }
            ],
        )
        inc_line = next(
            r for r in env.tables["Progress Measurement Line"].values() if r.get("parent") == inc_sheet
        )
        assert inc_line["period_qty_delta"] == pytest.approx(10.5)
        assert inc_line["percent_retention"] == "5.00"

        # 2 Cumulative (Aggregate direct)
        cum_sheet = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-AGG-D",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "12.25",
                }
            ],
        )
        cum_line = next(
            r for r in env.tables["Progress Measurement Line"].values() if r.get("parent") == cum_sheet
        )
        assert cum_line["period_qty_delta"] == pytest.approx(12.25)

        # 3 Percent of Item Planned (Aggregate direct)
        pct_item_sheet = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-AGG-D",
                    "entry_mode": "Percent of Item Planned",
                    "entered_value_raw": "33.33",
                }
            ],
        )
        pct_item_line = next(
            r for r in env.tables["Progress Measurement Line"].values() if r.get("parent") == pct_item_sheet
        )
        assert pct_item_line["basis_qty_snapshot"] == pytest.approx(100.0)
        assert pct_item_line["period_qty_delta"] == pytest.approx(33.33)

        # 4 Percent of Stage Planned (Aggregate staged)
        pct_stage_sheet = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-AGG-S",
                    "boq_item_stage": "STG-AGG",
                    "entry_mode": "Percent of Stage Planned",
                    "entered_value_raw": "50.00",
                }
            ],
        )
        pct_stage_line = next(
            r for r in env.tables["Progress Measurement Line"].values() if r.get("parent") == pct_stage_sheet
        )
        assert pct_stage_line["basis_qty_snapshot"] == pytest.approx(50.0)
        assert pct_stage_line["period_qty_delta"] == pytest.approx(25.0)

        # 5 Percent of Unit Item Plan (Location Based direct)
        unit_item_sheet = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LB-D",
                    "project_location": "PLOC-D1",
                    "entry_mode": "Percent of Unit Item Plan",
                    "entered_value_raw": "12.50",
                }
            ],
        )
        unit_item_line = next(
            r for r in env.tables["Progress Measurement Line"].values() if r.get("parent") == unit_item_sheet
        )
        assert unit_item_line["basis_qty_snapshot"] == pytest.approx(80.0)
        assert unit_item_line["period_qty_delta"] == pytest.approx(10.00)

        # 6 Percent of Unit Stage Plan (Location Based staged)
        unit_stage_sheet = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LB-S",
                    "boq_item_stage": "STG-LB",
                    "project_location": "PLOC-D1",
                    "entry_mode": "Percent of Unit Stage Plan",
                    "entered_value_raw": "33.33",
                }
            ],
        )
        unit_stage_line = next(
            r for r in env.tables["Progress Measurement Line"].values() if r.get("parent") == unit_stage_sheet
        )
        assert unit_stage_line["basis_qty_snapshot"] == pytest.approx(40.0)
        assert unit_stage_line["period_qty_delta"] == pytest.approx(13.33)
        assert unit_stage_line["stage_planned_qty_snapshot"] == pytest.approx(60.0)
        assert unit_stage_line["measurement_policy_version"] == 2

        # Cross-mode policy compatibility is rejected at draft validation.
        with pytest.raises(rt.frappe.ValidationError):
            _make_pm_draft(
                rt,
                lines=[
                    {
                        "boq_item": "ITEM-LB-S",
                        "boq_item_stage": "STG-LB",
                        "project_location": "PLOC-D1",
                        "entry_mode": "Percent of Stage Planned",
                        "entered_value_raw": "10.00",
                    }
                ],
            )


# ---------------------------------------------------------------------------
# T11 — precision, negative controls, reversals, stale, suspension, visibility
# ---------------------------------------------------------------------------


def _accept_e04_baseline(rt):
    env = rt.env
    _seed_e04(env, rt)
    env.add_opening_line("PM-OPEN-1", "ITEM-LINE", "STG-LINE", "PLOC-001", "30.00")
    env.add_opening_line("PM-OPEN-2", "ITEM-LINE", "STG-LINE", "PLOC-002", "40.00")
    env.add_opening_line("PM-OPEN-3", "ITEM-LINE", "STG-LINE", "PLOC-003", "20.00")
    env.user = "site@example.test"
    name = _make_pm_draft(
        rt,
        lines=[
            {
                "boq_item": "ITEM-LINE",
                "boq_item_stage": "STG-LINE",
                "project_location": "PLOC-001",
                "entry_mode": "Cumulative",
                "entered_value_raw": "40.00",
            }
        ],
    )
    rt.pm.submit_progress_measurement(name)
    env.user = "qs@example.test"
    rt.pm.accept_progress_measurement(name)
    line = next(r for r in env.tables["Progress Measurement Line"].values() if r.get("parent") == name)
    return name, line


def test_t11_strict_precision_rejects_third_decimal_before_coercion():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.user = "site@example.test"
        with pytest.raises(rt.frappe.ValidationError, match="two decimal"):
            _make_pm_draft(
                rt,
                lines=[
                    {
                        "boq_item": "ITEM-LINE",
                        "boq_item_stage": "STG-LINE",
                        "project_location": "PLOC-001",
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "40.005",
                    }
                ],
            )
        # Tampered raw precision is rechecked at QS acceptance under lock.
        name = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "40.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(name)
        line = next(r for r in env.tables["Progress Measurement Line"].values() if r.get("parent") == name)
        line["entered_value_raw"] = "40.005"
        env.user = "qs@example.test"
        with pytest.raises(rt.frappe.ValidationError, match="two decimal"):
            rt.pm.accept_progress_measurement(name)
        assert env.tables["Progress Measurement"][name]["status"] == "Submitted"


def test_t11_self_review_denied_and_formal_reversal_linked_and_capped():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.add_opening_line("PM-OPEN-1", "ITEM-LINE", "STG-LINE", "PLOC-001", "30.00")
        env.add_opening_line("PM-OPEN-2", "ITEM-LINE", "STG-LINE", "PLOC-002", "40.00")
        env.change_user = None
        # Self-review: QS recorder submits their own sheet and cannot accept it.
        env.user = "qs@example.test"
        own = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "40.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(own)
        with pytest.raises(rt.frappe.PermissionError, match="Segregation of Duties"):
            rt.pm.accept_progress_measurement(own)
        env.user = "qs2@example.test"
        rt.pm.accept_progress_measurement(own)
        original_line = next(
            r for r in env.tables["Progress Measurement Line"].values() if r.get("parent") == own
        )
        assert original_line["period_qty_delta"] == pytest.approx(10.0)

        env.user = "site@example.test"
        # Wrong project_location cannot reference another villa's original line.
        with pytest.raises(rt.frappe.ValidationError, match="Project Location does not match"):
            _make_pm_draft(
                rt,
                measurement_type="Dated Adjustment / Correction",
                lines=[
                    {
                        "boq_item": "ITEM-LINE",
                        "boq_item_stage": "STG-LINE",
                        "project_location": "PLOC-002",
                        "entry_mode": "Incremental",
                        "entered_value_raw": "-1.00",
                        "reference_measurement": own,
                        "reference_measurement_line": original_line["name"],
                        "adjustment_reason": "Wrong villa",
                    }
                ],
            )
        # Two formal reversals: -3 accepted, -8 then exceeds original +10 cap.
        rev1 = _make_pm_draft(
            rt,
            measurement_type="Dated Adjustment / Correction",
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Incremental",
                    "entered_value_raw": "-3.00",
                    "reference_measurement": own,
                    "reference_measurement_line": original_line["name"],
                    "adjustment_reason": "Survey correction",
                }
            ],
        )
        rev2 = _make_pm_draft(
            rt,
            measurement_type="Dated Adjustment / Correction",
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Incremental",
                    "entered_value_raw": "-8.00",
                    "reference_measurement": own,
                    "reference_measurement_line": original_line["name"],
                    "adjustment_reason": "Second correction",
                }
            ],
        )
        rt.pm.submit_progress_measurement(rev1)
        rt.pm.submit_progress_measurement(rev2)
        env.user = "qs2@example.test"
        rt.pm.accept_progress_measurement(rev1)
        with pytest.raises(rt.frappe.ValidationError, match="Cumulative reversals"):
            rt.pm.accept_progress_measurement(rev2)
        assert env.tables["Progress Measurement"][rev2]["status"] == "Submitted"
        stage_row = env.tables["BOQ Item Stage"]["STG-LINE"]
        assert stage_row["measured_executed_qty"] == pytest.approx(77.0)


def test_t11_stale_prior_and_stale_plan_block_acceptance_distinct_unit_succeeds():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.add_opening_line("PM-OPEN-1", "ITEM-LINE", "STG-LINE", "PLOC-001", "30.00")
        env.add_opening_line("PM-OPEN-2", "ITEM-LINE", "STG-LINE", "PLOC-002", "40.00")
        env.user = "site@example.test"
        first = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "40.00",
                }
            ],
        )
        same_unit_stale = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "45.00",
                }
            ],
        )
        other_unit = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-002",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "55.00",
                }
            ],
        )
        for name in (first, same_unit_stale, other_unit):
            rt.pm.submit_progress_measurement(name)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(first)
        with pytest.raises(rt.frappe.ValidationError, match="Stale Cumulative"):
            rt.pm.accept_progress_measurement(same_unit_stale)
        # Distinct unit was not made stale by SA-001's change and contributes once.
        rt.pm.accept_progress_measurement(other_unit)
        assert env.tables["BOQ Item Stage"]["STG-LINE"]["measured_executed_qty"] == pytest.approx(95.0)

        # Stale percentage basis (unit plan changes after submission).
        env.user = "site@example.test"
        env.unit_plans[("ITEM-LINE", "STG-LINE", "PLOC-003")] = "200.00"
        pct = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-003",
                    "entry_mode": "Percent of Unit Stage Plan",
                    "entered_value_raw": "50.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(pct)
        env.unit_plans[("ITEM-LINE", "STG-LINE", "PLOC-003")] = "220.00"
        env.user = "qs@example.test"
        with pytest.raises(rt.frappe.ValidationError, match="Stale percentage"):
            rt.pm.accept_progress_measurement(pct)

        # Stale policy version (policy version advanced after submission).
        env.user = "site@example.test"
        pct2 = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-003",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "5.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(pct2)
        env.tables["Location Measurement Policy"]["LMP-00001"]["policy_version"] = 2
        env.user = "qs@example.test"
        with pytest.raises(rt.frappe.ValidationError, match="Stale measurement policy version"):
            rt.pm.accept_progress_measurement(pct2)


def test_t11_stale_aggregate_stage_plan_basis_blocks_acceptance():
    with _runtime_context() as rt:
        env = rt.env
        _seed_aggregate(rt)
        env.add_item("ITEM-AGG-S", header="SA", unit="m", quantity="100", has_stages=1)
        env.add_stage("STG-AGG", "ITEM-AGG-S", "50")
        env.add_policy("LMP-AGG-S", "SA", "ITEM-AGG-S", "STG-AGG", "Aggregate", version=1, status="Active")
        env.user = "site@example.test"
        name = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-AGG-S",
                    "boq_item_stage": "STG-AGG",
                    "entry_mode": "Percent of Stage Planned",
                    "entered_value_raw": "50.00",
                }
            ],
        )
        assert (
            next(r for r in env.tables["Progress Measurement Line"].values() if r.get("parent") == name)[
                "basis_qty_snapshot"
            ]
            == 50.0
        )
        rt.pm.submit_progress_measurement(name)
        env.tables["BOQ Item Stage"]["STG-AGG"]["planned_qty"] = 60.0
        env.user = "qs@example.test"
        with pytest.raises(rt.frappe.ValidationError, match="Stale percentage"):
            rt.pm.accept_progress_measurement(name)


def test_t11_suspension_blocks_draft_and_pending_acceptance():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.user = "site@example.test"
        pending = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "10.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(pending)
        env.locations_state = "suspended"
        with pytest.raises(rt.frappe.ValidationError, match="suspended"):
            _make_pm_draft(
                rt,
                lines=[
                    {
                        "boq_item": "ITEM-LINE",
                        "boq_item_stage": "STG-LINE",
                        "project_location": "PLOC-001",
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "10.00",
                    }
                ],
            )
        env.user = "qs@example.test"
        with pytest.raises(rt.frappe.ValidationError, match="suspended"):
            rt.pm.accept_progress_measurement(pending)
        assert env.tables["Progress Measurement"][pending]["status"] == "Submitted"


def test_t11_visibility_hidden_unit_access_and_partial_qs_denied():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.add_user("site_restricted@example.test", "Site Engineer")
        env.access_visible[("site_restricted@example.test", "SA")] = {"PLOC-001"}
        env.user = "site_restricted@example.test"
        with pytest.raises(rt.frappe.PermissionError) as excinfo:
            _make_pm_draft(
                rt,
                lines=[
                    {
                        "boq_item": "ITEM-LINE",
                        "boq_item_stage": "STG-LINE",
                        "project_location": "PLOC-002",
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "10.00",
                    }
                ],
            )
        assert "PLOC-002" not in str(excinfo.value) and "SA-002" not in str(excinfo.value)
        # Restricted QS cannot accept a sheet (requires full BOQ Header read scope).
        env.user = "site@example.test"
        sheet = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "10.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(sheet)
        env.access_visible[("qs@example.test", "SA")] = {"PLOC-001"}
        env.user = "qs@example.test"
        with pytest.raises(rt.frappe.PermissionError, match="full BOQ Header read scope"):
            rt.pm.accept_progress_measurement(sheet)
        assert env.tables["Progress Measurement"][sheet]["status"] == "Submitted"


def test_t11_acceptance_rolls_back_atomically_on_rollup_failure():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.user = "site@example.test"
        sheet = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "10.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(sheet)
        env.user = "qs@example.test"
        env.fail_set_value = lambda doctype, name: doctype == "BOQ Item Stage"
        with pytest.raises(RuntimeError, match="forced rollup failure"):
            rt.pm.accept_progress_measurement(sheet)
        assert env.tables["Progress Measurement"][sheet]["status"] == "Submitted"
        assert env.tables["BOQ Item Stage"]["STG-LINE"]["measured_executed_qty"] == 0.0
        assert env.tables["BOQ Item"]["ITEM-LINE"]["quantity_executed"] == 0.0


# ---------------------------------------------------------------------------
# Matrix API — scoped bilingual view, visible subtotal, UOM guard, inspector
# ---------------------------------------------------------------------------


def test_matrix_scoped_bilingual_visible_subtotal_uom_guard_and_inspector():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.tables["Execution Breakdown Node"]["EBS-1"] = {
            "name": "EBS-1",
            "project": "PRJ-1",
            "title": "Linear Works",
            "ebs_code": "EB-01",
            "parent_node": None,
            "is_group": 0,
            "disabled": 0,
        }
        env.unit_plans[("ITEM-LINE", "STG-LINE", "PLOC-001")] = "200.00"
        env.unit_plans[("ITEM-LINE", "STG-LINE", "PLOC-002")] = "200.00"
        env.unit_plans[("ITEM-LINE", "STG-LINE", "PLOC-003")] = "200.00"
        env.unit_plan_exceptions[("ITEM-LINE", "STG-LINE", "PLOC-001")] = "15.00"
        # Accept SA-001 +10, SA-002 +15 in one sheet.
        env.user = "site@example.test"
        name = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Incremental",
                    "entered_value_raw": "10.00",
                    "percent_retention": "10.00",
                    "retention_note_ref": "QS-NOTE-1",
                },
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-002",
                    "entry_mode": "Incremental",
                    "entered_value_raw": "15.00",
                },
            ],
        )
        rt.pm.submit_progress_measurement(name)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(name)
        # Explicit zero on SA-001 subsequent sheet creates a distinct zero cell.
        env.user = "site@example.test"
        zero_sheet = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "0.00",
                    "percent_retention": "10.00",
                    "retention_note_ref": "QS-NOTE-1",
                }
            ],
        )
        rt.pm.submit_progress_measurement(zero_sheet)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(zero_sheet)

        env.user = "qs@example.test"
        filters = rt.matrix_api.get_location_matrix_filters("PRJ-1", "SA", "ITEM-LINE")
        assert set(filters) >= {"execution_breakdowns", "units", "stages"}
        assert filters["units"][0]["title_en"] == "Villa 1"
        assert filters["units"][0]["title_ar"].startswith("فيلا")
        assert filters["execution_breakdowns"][0]["name"] == "EBS-1"
        payload = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-LINE", execution_breakdown="EBS-1")
        assert payload["uom"] == "m"
        assert payload["visible_subtotal"] is True
        assert payload["complete"] is False
        assert payload["subtotal"]["label"] == "Visible subtotal"
        assert len(payload["rows"]) == 3
        row1 = next(r for r in payload["rows"] if r["name"] == "PLOC-001")
        cell1 = row1["cells"]["STG-LINE"]
        assert cell1["prior_accepted_qty"] == "0.00"
        assert cell1["entered_value_raw"] == "0.00"
        assert cell1["is_explicit_zero"] is True and cell1["blank"] is False
        assert cell1["exception_badge"] is True and cell1["exception_qty"] == "15.00"
        assert cell1["effective_plan_qty"] == "215.00"
        assert cell1["qs_note"]["percent_retention"] == "10.00"
        assert cell1["qs_note"]["retention_note_ref"] == "QS-NOTE-1"
        row2 = next(r for r in payload["rows"] if r["name"] == "PLOC-002")
        cell2 = row2["cells"]["STG-LINE"]
        assert cell2["prior_accepted_qty"] == "15.00"
        assert cell2["blank"] is False and cell2["is_explicit_zero"] is False
        row3 = next(r for r in payload["rows"] if r["name"] == "PLOC-003")
        assert row3["cells"]["STG-LINE"]["blank"] is True
        assert payload["subtotal"]["by_stage"]["STG-LINE"]["accepted_qty"] == "15.00"
        with pytest.raises(rt.frappe.ValidationError, match="different UOMs"):
            rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-LINE", uom="m3")

        # Restricted Site Engineer sees only assigned units, with a visible subtotal
        # and no hidden identities/counts/totals.
        env.add_user("site_partial@example.test", "Site Engineer")
        env.access_visible[("site_partial@example.test", "SA")] = {"PLOC-001", "PLOC-002"}
        env.user = "site_partial@example.test"
        scoped = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-LINE")
        assert {row["name"] for row in scoped["rows"]} == {"PLOC-001", "PLOC-002"}
        assert scoped["visible_subtotal"] is True and scoped["complete"] is False
        assert scoped["subtotal"]["by_stage"]["STG-LINE"]["accepted_qty"] == "15.00"
        assert "PLOC-003" not in json.dumps(scoped)
        assert "SA-003" not in json.dumps(scoped)
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-LINE", project_location="PLOC-003")
        scoped_filters = rt.matrix_api.get_location_matrix_filters("PRJ-1", "SA", "ITEM-LINE")
        assert {u["name"] for u in scoped_filters["units"]} == {"PLOC-001", "PLOC-002"}
        assert scoped_filters["visible_subtotal"] is True


def test_matrix_evidence_only_contributes_zero_and_aggregate_policy_works_without_units():
    with _runtime_context() as rt:
        env = rt.env
        _seed_aggregate(rt)
        env.add_item("ITEM-AGG-D", header="SA", unit="m", quantity="100", has_stages=0)
        env.add_policy("LMP-AGG", "SA", "ITEM-AGG-D", None, "Aggregate", version=1, status="Active")
        env.user = "site@example.test"
        agg = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-AGG-D",
                    "entry_mode": "Percent of Item Planned",
                    "entered_value_raw": "25.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(agg)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(agg)
        assert env.tables["BOQ Item"]["ITEM-AGG-D"]["quantity_executed"] == pytest.approx(25.0)
        # Evidence Only policy on a unit-scoped item yields zero financial contribution.
        _seed_e04(env, rt)
        env.tables["Location Measurement Policy"]["LMP-00001"]["status"] = "Superseded"
        env.add_policy("LMP-EV", "SA", "ITEM-LINE", "STG-LINE", "Evidence Only", version=2, status="Active")
        env.user = "site@example.test"
        ev = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "10.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(ev)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(ev)
        payload = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-LINE")
        cell = payload["rows"][0]["cells"]["STG-LINE"]
        assert cell["policy_mode"] == "Evidence Only"
        assert cell["financial_contribution_qty"] == "0.00"
        assert cell["prior_accepted_qty"] == "0.00"
        assert payload["subtotal"]["accepted_total_qty"] == "0.00"


def test_policy_switch_after_accepted_movement_requires_cutover_and_withdrawal_suspends():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.user = "site@example.test"
        sheet = _make_pm_draft(
            rt,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "10.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(sheet)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(sheet)
        env.user = "qs@example.test"
        # Switching Location Based -> Aggregate after accepted movement fails closed
        # until genuine F5 reconciliation exists.
        p2 = rt.policy.propose_location_measurement_policy(
            "PRJ-1", "SA", "ITEM-LINE", "Aggregate", "2026-12-15", boq_item_stage="STG-LINE"
        )
        env.user = "contracts@example.test"
        with pytest.raises(rt.frappe.ValidationError, match="cutover reconciliation"):
            rt.policy.approve_location_measurement_policy(p2["name"])
        # A free-text cutover reference alone cannot shift the ledger either.
        env.user = "qs@example.test"
        p3 = rt.policy.propose_location_measurement_policy(
            "PRJ-1",
            "SA",
            "ITEM-LINE",
            "Aggregate",
            "2026-12-15",
            boq_item_stage="STG-LINE",
            cutover_reconciliation_ref="CUT-1",
        )
        env.user = "contracts@example.test"
        with pytest.raises(rt.frappe.ValidationError, match="cutover reference alone"):
            rt.policy.approve_location_measurement_policy(p3["name"])
        # Withdrawing the Active policy leaves scoped history readable but F1 state suspended.
        env.user = "contracts@example.test"
        withdrawn = rt.policy.withdraw_location_measurement_policy("LMP-00001")
        assert withdrawn["status"] == "Superseded"
        assert all(
            row["status"] != "Active"
            for row in env.tables["Location Measurement Policy"].values()
            if row.get("boq_header") == "SA"
        )
        # Recreating any policy after withdrawal with governed history fails closed.
        env.user = "qs@example.test"
        recreated = rt.policy.propose_location_measurement_policy(
            "PRJ-1", "SA", "ITEM-LINE", "Aggregate", "2026-12-15", boq_item_stage="STG-LINE"
        )
        env.user = "contracts@example.test"
        with pytest.raises(rt.frappe.ValidationError, match="withdrawn"):
            rt.policy.approve_location_measurement_policy(recreated["name"])


def test_t13_offline_late_acceptance_preserves_prior_cutoff_snapshot():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.add_opening_line("PM-OPEN-1", "ITEM-LINE", "STG-LINE", "PLOC-001", "30.00")
        env.add_opening_line("PM-OPEN-2", "ITEM-LINE", "STG-LINE", "PLOC-002", "40.00")
        env.add_opening_line("PM-OPEN-3", "ITEM-LINE", "STG-LINE", "PLOC-003", "20.00")
        env.today = "2026-12-14"
        env.now = "2026-12-14 09:00:00"
        env.user = "site@example.test"
        e04 = _make_pm_draft(
            rt,
            date="2026-12-14",
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "40.00",
                },
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-002",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "55.00",
                },
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-003",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "18.00",
                },
            ],
        )
        rt.pm.submit_progress_measurement(e04)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(e04)
        # Late sheet has a measurement date within the cutoff but is accepted after it.
        env.today = "2026-12-14"
        env.now = "2026-12-15 10:00:00"
        env.user = "site@example.test"
        late = _make_pm_draft(
            rt,
            date="2026-12-14",
            cutoff="2026-12-14",
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "45.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(late)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(late)
        env.user = "Administrator"
        snapshot = rt.pm.get_accepted_progress_as_of("SA", "2026-12-14")
        item = snapshot["items"][0]
        assert item["boq_item"] == "ITEM-LINE"
        assert item["cum_accepted_measured_qty"] == pytest.approx(113.0)
        assert item["late_accepted_qty"] == pytest.approx(5.0)
        assert snapshot["late_activity"]
        assert snapshot["late_activity"][0]["period_qty_delta"] == pytest.approx(5.0)


# ---------------------------------------------------------------------------
# Schema / hooks / localization / gated tests contract
# ---------------------------------------------------------------------------


def test_schema_contract_for_location_measurement_policy_and_line_extensions():
    pol = json.loads(
        (
            ROOT
            / "construction/construction/doctype/location_measurement_policy/location_measurement_policy.json"
        ).read_text()
    )
    fields = {f["fieldname"]: f for f in pol["fields"]}
    assert pol["autoname"] == "LMP-.#####"
    assert pol["allow_rename"] == 0 and pol["track_changes"] == 1
    assert fields["measurement_mode"]["options"] == "Location Based\nAggregate\nEvidence Only"
    assert fields["status"]["options"] == "Draft\nActive\nSuperseded"
    for name in ("project", "boq_header", "boq_item", "measurement_mode", "effective_date"):
        assert fields[name].get("reqd") == 1
    for name in ("project", "company", "cost_center", "boq_header", "boq_item", "boq_item_stage"):
        assert fields[name].get("in_standard_filter", 0) == 0
    assert fields["company"]["read_only"] == 1 and fields["company"]["fetch_from"] == "project.company"
    assert fields["cost_center"]["read_only"] == 1
    assert fields["policy_version"]["read_only"] == 1

    line = json.loads(
        (
            ROOT
            / "construction/construction/doctype/progress_measurement_line/progress_measurement_line.json"
        ).read_text()
    )
    lf = {f["fieldname"]: f for f in line["fields"]}
    for name in (
        "project_location",
        "measurement_policy_version",
        "basis_qty_snapshot",
        "entered_value_raw",
        "is_explicit_zero",
    ):
        assert name in lf, name
    assert lf["project_location"]["options"] == "Project Location"
    assert lf["project_location"].get("in_standard_filter", 0) == 0
    assert lf["entered_value_raw"]["hidden"] == 1 and lf["entered_value_raw"]["read_only"] == 1
    assert lf["is_explicit_zero"]["fieldtype"] == "Check"
    assert lf["basis_qty_snapshot"]["read_only"] == 1
    assert lf["measurement_policy_version"]["read_only"] == 1
    assert lf["location_ref"]["read_only"] == 1
    modes = lf["entry_mode"]["options"].splitlines()
    assert modes == [
        "Incremental",
        "Cumulative",
        "Percent of Item Planned",
        "Percent of Stage Planned",
        "Percent of Unit Item Plan",
        "Percent of Unit Stage Plan",
    ]
    for folder in ("location_measurement_policy",):
        base = ROOT / "construction/construction/doctype" / folder
        assert (base / "__init__.py").is_file()
        assert (base / f"{folder}.py").is_file()
    controller = (
        ROOT / "construction/construction/doctype/location_measurement_policy/location_measurement_policy.py"
    ).read_text()
    assert "is_governed_policy_lifecycle" in controller
    assert "before_rename" in controller and "on_trash" in controller
    assert "assert_new_location_work_allowed" in controller


def test_controller_direct_write_safety_for_policy():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.tables["Location Measurement Policy"]["LMP-00001"]["status"] = "Active"
        prev = _FakeChild(
            env,
            {
                "name": "LMP-00001",
                "project": "PRJ-1",
                "company": "CO-1",
                "cost_center": "CC-1",
                "boq_header": "SA",
                "boq_item": "ITEM-LINE",
                "boq_item_stage": "STG-LINE",
                "measurement_mode": "Location Based",
                "effective_date": "2026-12-14",
                "status": "Active",
                "policy_version": 1,
                "cutover_reconciliation_ref": None,
                "proposed_by": "qs@example.test",
                "approved_by": "contracts@example.test",
                "approved_on": "2026-12-14 08:00:00",
            },
        )

        class ExistingPolicy(rt.policy_ctrl):
            def __init__(self, data, previous):
                super().__init__(data)
                object.__setattr__(self, "name", "LMP-00001")
                self._previous = previous

            def get_doc_before_save(self):
                return self._previous

            def is_new(self):
                return False

        changed = ExistingPolicy(
            {
                "doctype": "Location Measurement Policy",
                "project": "PRJ-1",
                "boq_header": "SA",
                "boq_item": "ITEM-LINE",
                "boq_item_stage": "STG-LINE",
                "measurement_mode": "Aggregate",
                "effective_date": "2026-12-14",
                "status": "Active",
                "policy_version": 1,
                "proposed_by": "qs@example.test",
                "approved_by": "contracts@example.test",
                "approved_on": "2026-12-14 08:00:00",
            },
            prev,
        )
        with pytest.raises(rt.frappe.ValidationError):
            changed.validate()
        status_change = ExistingPolicy(
            {
                "doctype": "Location Measurement Policy",
                "project": "PRJ-1",
                "boq_header": "SA",
                "boq_item": "ITEM-LINE",
                "boq_item_stage": "STG-LINE",
                "measurement_mode": "Location Based",
                "effective_date": "2026-12-14",
                "status": "Superseded",
                "policy_version": 1,
                "proposed_by": "qs@example.test",
                "approved_by": "contracts@example.test",
                "approved_on": "2026-12-14 08:00:00",
            },
            prev,
        )
        with pytest.raises(rt.frappe.ValidationError):
            status_change.validate()
        # Direct Draft insert is blocked under suspension.
        env.locations_state = "suspended"
        direct_draft = rt.policy_ctrl(
            {
                "doctype": "Location Measurement Policy",
                "project": "PRJ-1",
                "boq_header": "SA",
                "boq_item": "ITEM-LINE",
                "boq_item_stage": "STG-LINE",
                "measurement_mode": "Location Based",
                "effective_date": "2026-12-14",
                "status": "Draft",
                "policy_version": 1,
            }
        )
        with pytest.raises(rt.frappe.ValidationError, match="suspended"):
            direct_draft.validate()


def test_hook_wiring_pin_localization_and_gated_tests_contract():
    import hashlib

    hooks = (ROOT / "construction/hooks.py").read_text()
    permissions = (ROOT / "construction/overrides/boq_permissions.py").read_text()
    access_source = (ROOT / "construction/services/project_location_access.py").read_text()
    assert '"Location Measurement Policy": "public/js/location_measurement_policy.js"' in hooks
    assert "location_progress_matrix.js?v=3" in hooks
    assert "location_progress_matrix.css?v=2" in hooks
    assert "policy_document_query_conditions" in hooks
    assert "policy_document_has_permission" in hooks
    assert "Location Measurement Policy" in permissions
    assert "def policy_document_has_permission" in access_source
    pin_source = (ROOT / "construction/services/execution_tree_access.py").read_text()
    assert hashlib.sha256((ROOT / "construction/hooks.py").read_bytes()).hexdigest() in pin_source
    po = (ROOT / "construction/locale/ar.po").read_text()
    for message in (
        "Location Measurement Policy",
        "Measurement Mode",
        "Location Based",
        "Evidence Only",
        "Open Site Matrix",
        "Execution breakdown",
        "Villa / unit",
        "Visible subtotal",
        "Evidence Only — reference only",
        "Cannot be summed across different UOMs.",
        "Switching payable measurement mode after accepted movement exists requires a cutover reconciliation reference.",
    ):
        if message == "Cannot be summed across different UOMs.":
            assert "different UOMs" in po
        else:
            assert f'msgid "{message}"' in po, message
    handoff = (ROOT / "construction/services/ipc_handoff.py").read_text()
    assert "_assert_location_handoff_supported" in handoff
    assert "FD-21 F4" in handoff
    integration = (ROOT / "construction/tests/test_fd21_integration.py").read_text()
    concurrency = (ROOT / "construction/tests/test_fd21_concurrency.py").read_text()
    assert "FD21_RUN_INTEGRATION" in integration
    assert "TestFD21LocationMeasurements" in integration
    assert "FD-21 F3" in integration
    assert "FD21_RUN_CONCURRENCY" in concurrency
    assert "TestFD21MeasurementConcurrency" in concurrency
    assert integration.count("@unittest.skipUnless(") >= 3
    assert concurrency.count("@unittest.skipUnless(") >= 1


# ---------------------------------------------------------------------------
# Follow-up review regressions: E03/E04 matrix, date cutoff, stale rebasing
# ---------------------------------------------------------------------------


def test_e03_matrix_430_of_700_visible_61_43_percent():
    with _runtime_context() as rt:
        env = rt.env
        env.add_project()
        env.add_header("SA", status="Locked", enabled=1)
        env.add_item("ITEM-CONC", header="SA", unit="m3", quantity="700", has_stages=1)
        stages = [
            ("STG-FND", "40.00"),
            ("STG-GFC", "20.00"),
            ("STG-GFS", "30.00"),
            ("STG-FFC", "20.00"),
            ("STG-FFS", "30.00"),
        ]
        for code, qty in stages:
            env.add_stage(code, "ITEM-CONC", qty, code=code)
        env.add_user("site@example.test", "Site Engineer")
        env.add_user("qs@example.test", "QS Engineer", qs_project="PRJ-1")
        env.add_user("contracts@example.test", "Contracts Manager")
        unit_names = []
        for idx in range(1, 6):
            loc = f"PLOC-00{idx}"
            code = f"SA-00{idx}"
            env.add_unit(loc, code, header="SA", title_en=f"Villa {idx}", title_ar=f"فيلا {idx}")
            unit_names.append((loc, code))
        for stage_idx, (stage_code, _qty) in enumerate(stages, start=1):
            env.add_policy(
                f"LMP-E03-{stage_idx}",
                "SA",
                "ITEM-CONC",
                stage_code,
                "Location Based",
                version=1,
                status="Active",
                effective_date="2026-12-14",
            )
            for loc, _code in unit_names:
                env.unit_plans[("ITEM-CONC", stage_code, loc)] = _qty
        cell_values = [
            [40, 20, 30, 20, 30],
            [40, 20, 30, 20, 0],
            [40, 20, 30, 0, 0],
            [40, 10, 0, 0, 0],
            [40, 0, 0, 0, 0],
        ]
        lines = []
        for row_idx, values in enumerate(cell_values):
            loc, _code = unit_names[row_idx]
            for stage_idx, (stage_code, _qty) in enumerate(stages):
                lines.append(
                    {
                        "boq_item": "ITEM-CONC",
                        "boq_item_stage": stage_code,
                        "project_location": loc,
                        "entry_mode": "Cumulative",
                        "entered_value_raw": f"{values[stage_idx]:.2f}",
                    }
                )
        env.user = "site@example.test"
        name = _make_pm_draft(rt, lines=lines, date="2026-12-14")
        rt.pm.submit_progress_measurement(name)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(name)

        payload = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-CONC", measurement_date="2026-12-14")
        assert payload["uom"] == "m3"
        assert payload["subtotal"]["accepted_total_qty"] == "430.00"
        assert payload["subtotal"]["effective_plan_total_qty"] == "700.00"
        assert payload["subtotal"]["executed_percent"] == "61.43%"
        assert payload["subtotal"]["by_stage"]["STG-FND"]["accepted_qty"] == "200.00"
        assert payload["subtotal"]["by_stage"]["STG-GFC"]["accepted_qty"] == "70.00"
        assert payload["subtotal"]["by_stage"]["STG-GFS"]["accepted_qty"] == "90.00"
        assert payload["subtotal"]["by_stage"]["STG-FFC"]["accepted_qty"] == "40.00"
        assert payload["subtotal"]["by_stage"]["STG-FFS"]["accepted_qty"] == "30.00"
        by_code = {row["location_code"]: row for row in payload["rows"]}
        assert by_code["SA-001"]["accepted_total_qty"] == "140.00"
        assert by_code["SA-001"]["executed_percent"] == "100.00%"
        assert by_code["SA-002"]["accepted_total_qty"] == "110.00"
        assert by_code["SA-002"]["executed_percent"] == "78.57%"
        assert by_code["SA-003"]["accepted_total_qty"] == "90.00"
        assert by_code["SA-003"]["executed_percent"] == "64.29%"
        assert by_code["SA-004"]["accepted_total_qty"] == "50.00"
        assert by_code["SA-004"]["executed_percent"] == "35.71%"
        assert by_code["SA-005"]["accepted_total_qty"] == "40.00"
        assert by_code["SA-005"]["executed_percent"] == "28.57%"
        cell = by_code["SA-001"]["cells"]["STG-FND"]
        assert cell["editable"] is True
        assert cell["expected_prior_accepted_qty"] == "40.00"
        assert cell["expected_policy_version"] == 1
        assert cell["expected_basis_qty"] == "40.00"
        assert cell["entered_value_raw"] == "40.00"
        assert cell["actual_new_delta"] == "40.00"
        assert cell["plan_source"]["applicable"] is True


def test_e04_matrix_real_service_113_and_signed_deltas():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.add_opening_line("PM-OPEN-1", "ITEM-LINE", "STG-LINE", "PLOC-001", "30.00")
        env.add_opening_line("PM-OPEN-2", "ITEM-LINE", "STG-LINE", "PLOC-002", "40.00")
        env.add_opening_line("PM-OPEN-3", "ITEM-LINE", "STG-LINE", "PLOC-003", "20.00")
        env.user = "site@example.test"
        name = _make_pm_draft(
            rt,
            date="2026-12-14",
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "40.00",
                },
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-002",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "55.00",
                },
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-003",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "18.00",
                },
            ],
        )
        rt.pm.submit_progress_measurement(name)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(name)
        payload = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-LINE", measurement_date="2026-12-14")
        assert payload["subtotal"]["accepted_total_qty"] == "113.00"
        by_name = {row["name"]: row for row in payload["rows"]}
        c1 = by_name["PLOC-001"]["cells"]["STG-LINE"]
        c2 = by_name["PLOC-002"]["cells"]["STG-LINE"]
        c3 = by_name["PLOC-003"]["cells"]["STG-LINE"]
        assert (c1["prior_accepted_qty"], c1["actual_new_delta"], c1["entered_value_raw"]) == (
            "40.00",
            "10.00",
            "40.00",
        )
        assert (c2["prior_accepted_qty"], c2["actual_new_delta"], c2["entered_value_raw"]) == (
            "55.00",
            "15.00",
            "55.00",
        )
        assert (c3["prior_accepted_qty"], c3["actual_new_delta"], c3["entered_value_raw"]) == (
            "18.00",
            "-2.00",
            "18.00",
        )


def test_matrix_selected_date_excludes_future_totals_and_latest_rows():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.add_opening_line("PM-OPEN-1", "ITEM-LINE", "STG-LINE", "PLOC-001", "30.00")
        env.user = "site@example.test"
        current = _make_pm_draft(
            rt,
            date="2026-12-14",
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "40.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(current)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(current)
        env.user = "site@example.test"
        future = _make_pm_draft(
            rt,
            date="2026-12-20",
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "50.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(future)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(future)

        historical = rt.matrix_api.get_location_matrix(
            "PRJ-1", "SA", "ITEM-LINE", measurement_date="2026-12-14"
        )
        cell = historical["rows"][0]["cells"]["STG-LINE"]
        assert historical["subtotal"]["accepted_total_qty"] == "40.00"
        assert cell["prior_accepted_qty"] == "40.00"
        assert cell["entered_value_raw"] == "40.00"
        assert cell["actual_new_delta"] == "10.00"
        latest = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-LINE", measurement_date="2026-12-20")
        latest_cell = latest["rows"][0]["cells"]["STG-LINE"]
        assert latest["subtotal"]["accepted_total_qty"] == "50.00"
        assert latest_cell["entered_value_raw"] == "50.00"
        assert latest_cell["actual_new_delta"] == "10.00"


def test_matrix_save_rejects_stale_prior_and_stale_percentage_basis():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.add_unit("PLOC-004", "SA-004", header="SA", title_en="Villa 4", title_ar="فيلا 4")
        env.add_policy(
            "LMP-00001", "SA", "ITEM-LINE", "STG-LINE", "Location Based", version=1, status="Active"
        )
        env.add_opening_line("PM-OPEN-1", "ITEM-LINE", "STG-LINE", "PLOC-001", "30.00")
        env.user = "site@example.test"
        first = _make_pm_draft(
            rt,
            date="2026-12-14",
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "40.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(first)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(first)
        loaded = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-LINE", measurement_date="2026-12-14")
        loaded_cell = next(row for row in loaded["rows"] if row["name"] == "PLOC-001")["cells"]["STG-LINE"]
        assert loaded_cell["expected_prior_accepted_qty"] == "40.00"
        assert loaded_cell["expected_policy_version"] == 1
        assert loaded_cell["expected_basis_qty"] == "200.00"

        env.user = "site@example.test"
        second = _make_pm_draft(
            rt,
            date="2026-12-14",
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "45.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(second)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(second)

        env.user = "site@example.test"
        stale_row = {
            "boq_item_stage": "STG-LINE",
            "project_location": "PLOC-001",
            "entry_mode": "Cumulative",
            "entered_value_raw": "50.00",
            "expected_prior_accepted_qty": "40.00",
            "expected_policy_version": 1,
            "expected_basis_qty": "200.00",
        }
        with pytest.raises(rt.frappe.ValidationError, match="stale prior"):
            rt.matrix_api.save_location_matrix_draft(
                "PRJ-1",
                "SA",
                "ITEM-LINE",
                [stale_row],
                measurement_date="2026-12-14",
            )
        fresh = rt.matrix_api.save_location_matrix_draft(
            "PRJ-1",
            "SA",
            "ITEM-LINE",
            [
                {
                    **stale_row,
                    "expected_prior_accepted_qty": "45.00",
                }
            ],
            measurement_date="2026-12-14",
        )
        assert fresh["progress_measurement"].startswith("PM-SA-")
        assert fresh["line_count"] == 1

        # Stale percentage plan between matrix load and save must reject, not rebase.
        env.unit_plans[("ITEM-LINE", "STG-LINE", "PLOC-004")] = "200.00"
        pct_payload = rt.matrix_api.get_location_matrix(
            "PRJ-1", "SA", "ITEM-LINE", measurement_date="2026-12-14"
        )
        pct_cell = next(row for row in pct_payload["rows"] if row["name"] == "PLOC-004")["cells"]["STG-LINE"]
        assert pct_cell["expected_basis_qty"] == "200.00"
        env.unit_plans[("ITEM-LINE", "STG-LINE", "PLOC-004")] = "220.00"
        pct_row = {
            "boq_item_stage": "STG-LINE",
            "project_location": "PLOC-004",
            "entry_mode": "Percent of Unit Stage Plan",
            "entered_value_raw": "50.00",
            "expected_prior_accepted_qty": "0.00",
            "expected_policy_version": 1,
            "expected_basis_qty": "200.00",
        }
        with pytest.raises(rt.frappe.ValidationError, match="stale percentage basis"):
            rt.matrix_api.save_location_matrix_draft(
                "PRJ-1",
                "SA",
                "ITEM-LINE",
                [pct_row],
                measurement_date="2026-12-14",
            )


def test_submit_rejects_stale_prior_and_stale_percentage_plan_without_rebase():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.add_opening_line("PM-OPEN-1", "ITEM-LINE", "STG-LINE", "PLOC-001", "30.00")
        env.add_opening_line("PM-OPEN-2", "ITEM-LINE", "STG-LINE", "PLOC-002", "40.00")
        env.add_unit("PLOC-004", "SA-004", header="SA", title_en="Villa 4", title_ar="فيلا 4")
        env.unit_plans[("ITEM-LINE", "STG-LINE", "PLOC-004")] = "200.00"
        env.user = "site@example.test"
        first = _make_pm_draft(
            rt,
            date="2026-12-14",
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "40.00",
                }
            ],
        )
        stale = _make_pm_draft(
            rt,
            date="2026-12-14",
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "45.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(first)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(first)
        env.user = "site@example.test"
        with pytest.raises(rt.frappe.ValidationError, match="Stale Cumulative"):
            rt.pm.submit_progress_measurement(stale)
        assert env.tables["Progress Measurement"][stale]["status"] == "Draft"

        pct = _make_pm_draft(
            rt,
            date="2026-12-14",
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-004",
                    "entry_mode": "Percent of Unit Stage Plan",
                    "entered_value_raw": "50.00",
                }
            ],
        )
        env.unit_plans[("ITEM-LINE", "STG-LINE", "PLOC-004")] = "220.00"
        with pytest.raises(rt.frappe.ValidationError, match="Stale percentage"):
            rt.pm.submit_progress_measurement(pct)
        assert env.tables["Progress Measurement"][pct]["status"] == "Draft"


# ---------------------------------------------------------------------------
# Policy effective dating & fail-closed cutover follow-up regressions
# ---------------------------------------------------------------------------


def test_policy_approval_fails_closed_for_legacy_aggregate_evidence_only_and_withdrawn():
    with _runtime_context() as rt:
        env = rt.env
        _seed_aggregate(rt)
        env.user = "site@example.test"
        legacy = _make_pm_draft(
            rt,
            date="2026-12-14",
            lines=[
                {
                    "boq_item": "ITEM-DIRECT",
                    "entry_mode": "Incremental",
                    "entered_value": 10.0,
                }
            ],
        )
        # Draft policy alone does not block legacy aggregate processing.
        env.user = "qs@example.test"
        draft_policy = rt.policy.propose_location_measurement_policy(
            "PRJ-1", "SA", "ITEM-DIRECT", "Location Based", "2026-12-14"
        )
        env.user = "site@example.test"
        rt.pm.submit_progress_measurement(legacy)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(legacy)
        assert env.tables["BOQ Item"]["ITEM-DIRECT"]["quantity_executed"] == pytest.approx(10.0)

        # Accepted legacy aggregate -> first Location Based policy fails closed,
        # even with a free-text cutover reference.
        env.user = "qs@example.test"
        loc_policy = rt.policy.propose_location_measurement_policy(
            "PRJ-1",
            "SA",
            "ITEM-DIRECT",
            "Location Based",
            "2026-12-14",
            cutover_reconciliation_ref="CUT-LEGACY-1",
        )
        env.user = "contracts@example.test"
        with pytest.raises(rt.frappe.ValidationError, match="legacy aggregate"):
            rt.policy.approve_location_measurement_policy(loc_policy["name"])
        env.user = "qs@example.test"
        layout_policy = rt.policy.propose_location_measurement_policy(
            "PRJ-1", "SA", "ITEM-DIRECT", "Evidence Only", "2026-12-14"
        )
        env.user = "contracts@example.test"
        with pytest.raises(rt.frappe.ValidationError, match="legacy aggregate"):
            rt.policy.approve_location_measurement_policy(layout_policy["name"])
        # Same aggregate ledger is allowed to become governed.
        env.user = "qs@example.test"
        agg_policy = rt.policy.propose_location_measurement_policy(
            "PRJ-1", "SA", "ITEM-DIRECT", "Aggregate", "2026-12-14"
        )
        env.user = "contracts@example.test"
        approved = rt.policy.approve_location_measurement_policy(agg_policy["name"])
        assert approved["status"] == "Active"
        # Evidence Only intermediate switch after accepted movement is blocked.
        env.user = "qs@example.test"
        evidence_switch = rt.policy.propose_location_measurement_policy(
            "PRJ-1",
            "SA",
            "ITEM-DIRECT",
            "Evidence Only",
            "2026-12-15",
            cutover_reconciliation_ref="CUT-EV-1",
        )
        env.user = "contracts@example.test"
        with pytest.raises(rt.frappe.ValidationError, match="cutover reconciliation"):
            rt.policy.approve_location_measurement_policy(evidence_switch["name"])
        # Withdraw + recreate after governed movement fails closed.
        rt.policy.withdraw_location_measurement_policy(agg_policy["name"])
        env.user = "qs@example.test"
        recreated = rt.policy.propose_location_measurement_policy(
            "PRJ-1",
            "SA",
            "ITEM-DIRECT",
            "Location Based",
            "2026-12-16",
            cutover_reconciliation_ref="CUT-RECREATE-1",
        )
        env.user = "contracts@example.test"
        with pytest.raises(rt.frappe.ValidationError, match="withdrawn"):
            rt.policy.approve_location_measurement_policy(recreated["name"])


def test_effective_date_governs_matrix_and_measurement_writes_with_supersession():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.user = "qs@example.test"
        v1 = rt.policy.propose_location_measurement_policy(
            "PRJ-1", "SA", "ITEM-LINE", "Location Based", "2026-12-01", boq_item_stage="STG-LINE"
        )
        env.user = "contracts@example.test"
        rt.policy.approve_location_measurement_policy(v1["name"])
        env.user = "qs@example.test"

        before = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-LINE", measurement_date="2026-11-30")
        cell_before = before["rows"][0]["cells"]["STG-LINE"]
        assert cell_before["policy_mode"] is None
        assert cell_before["editable"] is False
        assert before["stages"][0]["policy_state"] == "future"

        env.user = "site@example.test"
        with pytest.raises(rt.frappe.ValidationError, match="No Location Measurement Policy is effective"):
            _make_pm_draft(
                rt,
                date="2026-11-30",
                lines=[
                    {
                        "boq_item": "ITEM-LINE",
                        "boq_item_stage": "STG-LINE",
                        "project_location": "PLOC-001",
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "10.00",
                    }
                ],
            )

        # Supersede with a future-dated Aggregate policy before any movement.
        env.user = "qs@example.test"
        v2 = rt.policy.propose_location_measurement_policy(
            "PRJ-1", "SA", "ITEM-LINE", "Aggregate", "2026-12-20", boq_item_stage="STG-LINE"
        )
        env.user = "contracts@example.test"
        approved = rt.policy.approve_location_measurement_policy(v2["name"])
        assert approved["superseded_policy"] == v1["name"]
        env.user = "qs@example.test"

        mid = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-LINE", measurement_date="2026-12-15")
        assert mid["stages"][0]["policy_mode"] == "Location Based"
        assert mid["stages"][0]["policy_version"] == v1["policy_version"]
        assert mid["stages"][0]["policy_state"] == "historical_superseded"
        assert mid["rows"][0]["cells"]["STG-LINE"]["editable"] is True
        after = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-LINE", measurement_date="2026-12-20")
        assert after["stages"][0]["policy_mode"] == "Aggregate"
        assert after["stages"][0]["policy_version"] == v2["policy_version"]
        assert after["rows"][0]["cells"]["STG-LINE"]["editable"] is False

        env.user = "site@example.test"
        pre = _make_pm_draft(
            rt,
            date="2026-12-15",
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "10.00",
                }
            ],
        )
        assert pre
        with pytest.raises(rt.frappe.ValidationError, match="Aggregate"):
            _make_pm_draft(
                rt,
                date="2026-12-20",
                lines=[
                    {
                        "boq_item": "ITEM-LINE",
                        "boq_item_stage": "STG-LINE",
                        "project_location": "PLOC-001",
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "10.00",
                    }
                ],
            )
        aggregate_after = _make_pm_draft(
            rt,
            date="2026-12-20",
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "10.00",
                }
            ],
        )
        assert aggregate_after


def test_future_first_policy_rejects_legacy_fallback_and_backdated_supersession_stales_acceptance():
    with _runtime_context() as rt:
        env = rt.env
        _seed_aggregate(rt)
        env.add_unit("PLOC-F1", "SA-901", header="SA")
        env.user = "qs@example.test"
        future_policy = rt.policy.propose_location_measurement_policy(
            "PRJ-1", "SA", "ITEM-STAGED", "Location Based", "2026-12-20", boq_item_stage="STG-1"
        )
        env.user = "contracts@example.test"
        rt.policy.approve_location_measurement_policy(future_policy["name"])
        env.user = "qs@example.test"
        future_matrix = rt.matrix_api.get_location_matrix(
            "PRJ-1", "SA", "ITEM-STAGED", measurement_date="2026-12-15"
        )
        assert future_matrix["stages"][0]["policy_mode"] is None
        assert future_matrix["stages"][0]["policy_state"] == "future"
        assert future_matrix["rows"][0]["cells"]["STG-1"]["editable"] is False
        env.user = "site@example.test"
        # No legacy aggregate fallback before the first policy effective date.
        with pytest.raises(rt.frappe.ValidationError, match="No Location Measurement Policy is effective"):
            _make_pm_draft(
                rt,
                date="2026-12-15",
                lines=[
                    {
                        "boq_item": "ITEM-STAGED",
                        "boq_item_stage": "STG-1",
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "10.00",
                    }
                ],
            )
        with pytest.raises(rt.frappe.ValidationError, match="No Location Measurement Policy is effective"):
            _make_pm_draft(
                rt,
                date="2026-12-15",
                lines=[
                    {
                        "boq_item": "ITEM-STAGED",
                        "boq_item_stage": "STG-1",
                        "project_location": "PLOC-F1",
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "10.00",
                    }
                ],
            )
        allowed = _make_pm_draft(
            rt,
            date="2026-12-20",
            lines=[
                {
                    "boq_item": "ITEM-STAGED",
                    "boq_item_stage": "STG-1",
                    "project_location": "PLOC-F1",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "10.00",
                }
            ],
        )
        assert allowed

    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.user = "qs@example.test"
        v1 = rt.policy.propose_location_measurement_policy(
            "PRJ-1", "SA", "ITEM-LINE", "Location Based", "2026-12-01", boq_item_stage="STG-LINE"
        )
        env.user = "contracts@example.test"
        rt.policy.approve_location_measurement_policy(v1["name"])
        env.user = "site@example.test"
        pending = _make_pm_draft(
            rt,
            date="2026-12-14",
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "10.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(pending)
        # Backdated same-mode supersession changes the effective policy version
        # for the pending measurement date; acceptance must reject as stale.
        env.user = "qs@example.test"
        v2 = rt.policy.propose_location_measurement_policy(
            "PRJ-1", "SA", "ITEM-LINE", "Location Based", "2026-12-10", boq_item_stage="STG-LINE"
        )
        env.user = "contracts@example.test"
        rt.policy.approve_location_measurement_policy(v2["name"])
        env.user = "qs@example.test"
        matrix = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-LINE", measurement_date="2026-12-14")
        assert matrix["stages"][0]["policy_version"] == v2["policy_version"]
        env.user = "qs@example.test"
        with pytest.raises(rt.frappe.ValidationError, match="Stale measurement policy version"):
            rt.pm.accept_progress_measurement(pending)
        assert env.tables["Progress Measurement"][pending]["status"] == "Submitted"


def _load_ipc_handoff_for_offline(rt):
    import hashlib
    import importlib.util
    import json

    boq_valuation = sys.modules["construction.services.boq_valuation"]
    boq_valuation.RATE_BASIS_UNCHANGED = "Rate Unchanged"
    boq_valuation.RULE_VERSION_V1 = "v1"
    boq_valuation.RULE_VERSION_V2 = "v2"
    boq_valuation.parse_bands = lambda value: []
    ipc_engine = types.ModuleType("construction.services.ipc_engine")
    ipc_engine.ONE = Decimal("1")
    ipc_engine.ZERO = Decimal("0")
    ipc_engine.RULE_VERSION_V1 = "v1"
    ipc_engine.RULE_VERSION_V2 = "v2"

    def _to_decimal(value, *, label="value", allow_none=False, reject_float=False):
        if value is None or value == "":
            return None if allow_none else Decimal("0")
        if isinstance(value, bool):
            raise ValueError(f"{label} must be numeric")
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
        if not dec.is_finite():
            raise ValueError(f"{label} must be finite")
        return dec

    def _dec_str(value):
        dec = value if isinstance(value, Decimal) else Decimal(str(value if value not in (None, "") else 0))
        normalized = dec.normalize()
        if normalized == Decimal("0"):
            return "0"
        text = format(normalized, "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text or "0"

    def _canonical(payload):
        def _norm(obj):
            if isinstance(obj, Decimal):
                return _dec_str(obj)
            if isinstance(obj, dict):
                return {str(k): _norm(v) for k, v in obj.items()}
            if isinstance(obj, list | tuple):
                return [_norm(v) for v in obj]
            return obj

        return hashlib.sha256(
            json.dumps(_norm(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
                "utf-8"
            )
        ).hexdigest()

    ipc_engine.to_decimal = _to_decimal
    ipc_engine.dec_str = _dec_str
    ipc_engine.compute_canonical_sha256 = _canonical
    sys.modules["construction.services.ipc_engine"] = ipc_engine
    spec = importlib.util.spec_from_file_location(
        "fd21_ipc_handoff_offline", ROOT / "construction/services/ipc_handoff.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module, ipc_engine


def test_ipc_handoff_guard_supports_governed_paths_and_blocks_unsafe_paths():
    with _runtime_context() as rt:
        env = rt.env
        _seed_aggregate(rt)
        env.add_policy(
            "LMP-DRAFT",
            "SA",
            "ITEM-DIRECT",
            None,
            "Location Based",
            version=1,
            status="Draft",
            effective_date="2026-12-14",
        )
        handoff, _ipc_engine = _load_ipc_handoff_for_offline(rt)
        try:
            # Draft-only policy with no governed history stays on the legacy path.
            assert handoff._assert_location_handoff_supported("SA") is False
            # Active/Superseded policy history is supported by F4, not a blanket block.
            env.tables["Location Measurement Policy"]["LMP-DRAFT"]["status"] = "Active"
            assert handoff._assert_location_handoff_supported("SA") is True
            env.tables["Location Measurement Policy"]["LMP-DRAFT"]["status"] = "Superseded"
            assert handoff._assert_location_handoff_supported("SA") is True
            # Normal active + superseded policy history remains supported.
            env.add_policy(
                "LMP-NEXT",
                "SA",
                "ITEM-DIRECT",
                None,
                "Location Based",
                version=2,
                status="Active",
                effective_date="2026-12-15",
            )
            env.user = "Administrator"
            snapshot = handoff.get_ipc_handoff_snapshot("SA", "2026-12-14")
            assert snapshot["boq_header"] == "SA"
            # Unit evidence under the effective policy is supported and carries frozen unit
            # evidence, while incomplete schema/withdrawn/out-of-scope states fail closed.
            env.add_unit("PLOC-H1", "SA-900", header="SA", title_en="Villa H1")
            env.add_opening_line("PM-H1", "ITEM-DIRECT", None, "PLOC-H1", "5.00")
            env.tables["Location Plan Standard"]["LPS-H1"] = {
                "name": "LPS-H1",
                "project": "PRJ-1",
                "boq_header": "SA",
                "boq_item": "ITEM-DIRECT",
                "boq_item_stage": None,
                "standard_qty_per_unit": "10.00",
                "roster_mode": "All Active Units",
                "effective_date": "2026-12-01",
                "revision_no": 1,
                "status": "Approved",
            }
            env.tables["Location Plan Standard Unit"]["LPSU-H1"] = {
                "name": "LPSU-H1",
                "parent": "LPS-H1",
                "project_location": "PLOC-H1",
                "included": 1,
            }
            snapshot = handoff.get_ipc_handoff_snapshot("SA", "2026-12-14")
            node = snapshot["items"][0]["evidence_nodes"][0]
            assert node["project_location"] == "PLOC-H1"
            assert node["location_code_snapshot"] == "SA-900"
            assert node["location_title_snapshot"] == "Villa H1"
            assert node["policy_version_snapshot"] == 1

            # PLOC evidence with no effective policy is unsafe.
            env.tables["Location Measurement Policy"]["LMP-DRAFT"]["status"] = "Draft"
            env.tables["Location Measurement Policy"]["LMP-NEXT"]["status"] = "Draft"
            with pytest.raises(rt.frappe.ValidationError, match="Policy"):
                handoff.get_ipc_handoff_snapshot("SA", "2026-12-14")

            # Withdrawn policy with accepted movement fails closed.
            env.tables["Location Measurement Policy"]["LMP-NEXT"]["status"] = "Superseded"
            with pytest.raises(rt.frappe.ValidationError, match="withdrawn"):
                handoff.get_ipc_handoff_snapshot("SA", "2026-12-14")

            # Missing governed schema fails closed instead of silently dropping unit evidence.
            saved = {
                key: env.tables.pop(key) for key in ("Location Plan Standard", "Location Plan Standard Unit")
            }
            try:
                with pytest.raises(rt.frappe.ValidationError, match="schema is incomplete"):
                    handoff._assert_location_handoff_supported("SA")
            finally:
                env.tables.update(saved)
        finally:
            sys.modules.pop("construction.services.ipc_engine", None)
            sys.modules.pop("construction.services.location_ipc_evidence", None)


def test_disabled_site_legacy_aggregate_measurement_remains_available_with_draft_policy():
    with _runtime_context() as rt:
        env = rt.env
        _seed_aggregate(rt)
        env.locations_state = "disabled"
        env.add_policy(
            "LMP-DRAFT-DISABLED",
            "SA",
            "ITEM-DIRECT",
            None,
            "Location Based",
            version=1,
            status="Draft",
            effective_date="2026-12-14",
        )
        env.user = "site@example.test"
        legacy = _make_pm_draft(
            rt,
            date="2026-12-14",
            lines=[
                {
                    "boq_item": "ITEM-DIRECT",
                    "entry_mode": "Incremental",
                    "entered_value": 7.5,
                }
            ],
        )
        rt.pm.submit_progress_measurement(legacy)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(legacy)
        assert env.tables["BOQ Item"]["ITEM-DIRECT"]["quantity_executed"] == pytest.approx(7.5)


# ---------------------------------------------------------------------------
# F3 parent-review regressions: historical cutoff matrix, stale backdated
# saves, legacy manual input preservation, exact 2dp rollups and cleanup safety
# ---------------------------------------------------------------------------


def test_matrix_historical_cutoff_excludes_late_regular_and_correction_acceptance():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.add_opening_line("PM-OPEN-1", "ITEM-LINE", "STG-LINE", "PLOC-001", "30.00")
        env.add_opening_line("PM-OPEN-2", "ITEM-LINE", "STG-LINE", "PLOC-002", "40.00")
        env.add_opening_line("PM-OPEN-3", "ITEM-LINE", "STG-LINE", "PLOC-003", "20.00")
        cutoff = "2026-12-14"
        next_cutoff = "2026-12-16"
        before = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-LINE", measurement_date=cutoff)
        assert before["subtotal"]["accepted_total_qty"] == "90.00"

        # Regular acceptance dated on the cutoff, accepted after the cutoff end.
        env.today = next_cutoff
        env.now = f"{next_cutoff} 10:00:00"
        env.user = "site@example.test"
        late = _make_pm_draft(
            rt,
            date=cutoff,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "40.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(late)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(late)

        historical = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-LINE", measurement_date=cutoff)
        assert historical["subtotal"]["accepted_total_qty"] == "90.00"
        by_code = {row["location_code"]: row for row in historical["rows"]}
        assert by_code["SA-001"]["accepted_total_qty"] == "30.00"
        assert by_code["SA-001"]["cells"]["STG-LINE"]["entered_value_raw"] == "30.00"
        eligible = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-LINE", measurement_date=next_cutoff)
        assert eligible["subtotal"]["accepted_total_qty"] == "100.00"
        by_code = {row["location_code"]: row for row in eligible["rows"]}
        assert by_code["SA-001"]["cells"]["STG-LINE"]["previous_accepted_qty"] == "30.00"
        assert by_code["SA-001"]["cells"]["STG-LINE"]["entered_value_raw"] == "40.00"
        assert by_code["SA-001"]["cells"]["STG-LINE"]["actual_new_delta"] == "10.00"

        # Late Dated Adjustment / Correction acceptance is excluded too.
        opening_line = next(
            row
            for row in env.tables["Progress Measurement Line"].values()
            if row.get("parent") == "PM-OPEN-3"
        )
        env.user = "site@example.test"
        correction = _make_pm_draft(
            rt,
            measurement_type="Dated Adjustment / Correction",
            date=cutoff,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-003",
                    "entry_mode": "Incremental",
                    "entered_value_raw": "-2.00",
                    "reference_measurement": "PM-OPEN-3",
                    "reference_measurement_line": opening_line["name"],
                    "adjustment_reason": "Late tape correction",
                }
            ],
        )
        rt.pm.submit_progress_measurement(correction)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(correction)

        historical = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-LINE", measurement_date=cutoff)
        assert historical["subtotal"]["accepted_total_qty"] == "90.00"
        eligible = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-LINE", measurement_date=next_cutoff)
        assert eligible["subtotal"]["accepted_total_qty"] == "98.00"
        env.user = "Administrator"
        snapshot = rt.pm.get_accepted_progress_as_of("SA", cutoff)
        assert snapshot["items"][0]["cum_accepted_measured_qty"] == pytest.approx(90.0)
        assert snapshot["items"][0]["late_accepted_qty"] == pytest.approx(8.0)


def test_matrix_opening_cutover_cutoff_matches_handoff():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.add_opening_line("PM-OPEN-1", "ITEM-LINE", "STG-LINE", "PLOC-001", "30.00")
        env.add_opening_line("PM-OPEN-2", "ITEM-LINE", "STG-LINE", "PLOC-002", "40.00")
        # Genuine system opening: follows period_cutoff_date even when the
        # import timestamp is later than the queried cutoff.
        genuine = env.tables["Progress Measurement"]["PM-OPEN-1"]
        genuine["measurement_date"] = "2026-12-10"
        genuine["period_cutoff_date"] = "2026-12-10"
        genuine["is_system_opening"] = 1
        genuine["qs_accepted_on"] = None
        genuine["imported_on"] = "2026-12-20 10:00:00"
        # Human-reviewed opening: follows the QS acceptance timestamp.
        human = env.tables["Progress Measurement"]["PM-OPEN-2"]
        human["measurement_date"] = "2026-12-10"
        human["period_cutoff_date"] = "2026-12-10"
        human["is_system_opening"] = 0
        human["qs_accepted_on"] = "2026-12-20 10:00:00"

        cutoff_matrix = rt.matrix_api.get_location_matrix(
            "PRJ-1", "SA", "ITEM-LINE", measurement_date="2026-12-14"
        )
        env.user = "Administrator"
        cutoff_snapshot = rt.pm.get_accepted_progress_as_of("SA", "2026-12-14")
        assert cutoff_matrix["subtotal"]["accepted_total_qty"] == "30.00"
        assert cutoff_snapshot["items"][0]["cum_accepted_measured_qty"] == pytest.approx(30.0)
        assert cutoff_snapshot["items"][0]["late_accepted_qty"] == pytest.approx(40.0)

        next_matrix = rt.matrix_api.get_location_matrix(
            "PRJ-1", "SA", "ITEM-LINE", measurement_date="2026-12-20"
        )
        next_snapshot = rt.pm.get_accepted_progress_as_of("SA", "2026-12-20")
        assert next_matrix["subtotal"]["accepted_total_qty"] == "70.00"
        assert next_snapshot["items"][0]["cum_accepted_measured_qty"] == pytest.approx(70.0)
        assert next_snapshot["items"][0]["late_accepted_qty"] == pytest.approx(0.0)


def test_matrix_backdated_stale_save_and_draft_submit_never_rebase():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.add_opening_line("PM-OPEN-1", "ITEM-LINE", "STG-LINE", "PLOC-001", "30.00")
        env.add_opening_line("PM-OPEN-2", "ITEM-LINE", "STG-LINE", "PLOC-002", "40.00")
        env.add_opening_line("PM-OPEN-3", "ITEM-LINE", "STG-LINE", "PLOC-003", "20.00")
        cutoff = "2026-12-14"
        env.today = "2026-12-14"
        env.now = "2026-12-14 09:00:00"
        loaded = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-LINE", measurement_date=cutoff)
        loaded_cell = next(row for row in loaded["rows"] if row["name"] == "PLOC-001")["cells"]["STG-LINE"]
        assert loaded_cell["expected_prior_accepted_qty"] == "30.00"
        env.user = "site@example.test"
        draft_name = _make_pm_draft(
            rt,
            date=cutoff,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "40.00",
                }
            ],
        )
        draft_line = next(
            row for row in env.tables["Progress Measurement Line"].values() if row.get("parent") == draft_name
        )
        assert draft_line["previous_accepted_qty"] == pytest.approx(30.0)
        assert draft_line["period_qty_delta"] == pytest.approx(10.0)

        # Another acceptance lands after the cutoff; the backdated draft and
        # any stale matrix save must fail closed instead of rebasing.
        env.today = "2026-12-16"
        env.now = "2026-12-16 10:00:00"
        env.user = "site@example.test"
        late = _make_pm_draft(
            rt,
            date=cutoff,
            lines=[
                {
                    "boq_item": "ITEM-LINE",
                    "boq_item_stage": "STG-LINE",
                    "project_location": "PLOC-001",
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "40.00",
                }
            ],
        )
        rt.pm.submit_progress_measurement(late)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(late)

        env.user = "site@example.test"
        before_count = len(env.tables["Progress Measurement"])
        with pytest.raises(rt.frappe.ValidationError, match="stale prior"):
            rt.matrix_api.save_location_matrix_draft(
                "PRJ-1",
                "SA",
                "ITEM-LINE",
                [
                    {
                        "boq_item_stage": "STG-LINE",
                        "project_location": "PLOC-001",
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "50.00",
                        "expected_prior_accepted_qty": "30.00",
                        "expected_policy_version": 1,
                        "expected_basis_qty": "200.00",
                    }
                ],
                measurement_date=cutoff,
            )
        assert len(env.tables["Progress Measurement"]) == before_count

        with pytest.raises(rt.frappe.ValidationError, match="Stale Cumulative"):
            rt.pm.submit_progress_measurement(draft_name)
        assert env.tables["Progress Measurement"][draft_name]["status"] == "Draft"
        draft_line = next(
            row for row in env.tables["Progress Measurement Line"].values() if row.get("parent") == draft_name
        )
        assert draft_line["previous_accepted_qty"] == pytest.approx(30.0)
        assert draft_line["period_qty_delta"] == pytest.approx(10.0)


def test_legacy_manual_input_with_mirrored_raw_and_governed_trailing_zeros():
    with _runtime_context() as rt:
        env = rt.env
        _seed_aggregate(rt)
        env.user = "site@example.test"
        # A mirrored grid raw must not pull a legacy non-policy aggregate row
        # off its historical float path.
        legacy = _make_pm_draft(
            rt,
            date="2026-12-14",
            lines=[
                {
                    "boq_item": "ITEM-DIRECT",
                    "entry_mode": "Incremental",
                    "entered_value": 7.555,
                    "entered_value_raw": "7.555",
                }
            ],
        )
        rt.pm.submit_progress_measurement(legacy)
        env.user = "qs@example.test"
        rt.pm.accept_progress_measurement(legacy)
        assert env.tables["BOQ Item"]["ITEM-DIRECT"]["quantity_executed"] == pytest.approx(7.555)

    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.user = "site@example.test"
        # Governed rows reject both 40.005 and trailing-zero 40.000 raw text.
        for raw in ("40.005", "40.000"):
            with pytest.raises(rt.frappe.ValidationError, match="two decimal"):
                _make_pm_draft(
                    rt,
                    date="2026-12-14",
                    lines=[
                        {
                            "boq_item": "ITEM-LINE",
                            "boq_item_stage": "STG-LINE",
                            "project_location": "PLOC-001",
                            "entry_mode": "Cumulative",
                            "entered_value_raw": raw,
                        }
                    ],
                )


def test_governed_movement_and_rollup_remain_exact_2dp_without_float_rereounding():
    with _runtime_context() as rt:
        env = rt.env
        _seed_e04(env, rt)
        env.today = "2026-12-14"
        env.now = "2026-12-14 09:00:00"
        for loc, raw in (("PLOC-001", "0.10"), ("PLOC-002", "0.20")):
            env.user = "site@example.test"
            draft = _make_pm_draft(
                rt,
                date="2026-12-14",
                lines=[
                    {
                        "boq_item": "ITEM-LINE",
                        "boq_item_stage": "STG-LINE",
                        "project_location": loc,
                        "entry_mode": "Incremental",
                        "entered_value_raw": raw,
                    }
                ],
            )
            rt.pm.submit_progress_measurement(draft)
            env.user = "qs@example.test"
            rt.pm.accept_progress_measurement(draft)
            line = next(
                row for row in env.tables["Progress Measurement Line"].values() if row.get("parent") == draft
            )
            assert Decimal(str(line["period_qty_delta"])) == Decimal(raw)
            assert Decimal(str(line["resulting_cumulative_qty"])) == Decimal(raw)
        stage_qty = env.tables["BOQ Item Stage"]["STG-LINE"]["measured_executed_qty"]
        item_qty = env.tables["BOQ Item"]["ITEM-LINE"]["quantity_executed"]
        assert Decimal(str(stage_qty)) == Decimal("0.30")
        assert Decimal(str(item_qty)) == Decimal("0.30")
        env.user = "Administrator"
        snapshot = rt.pm.get_accepted_progress_as_of("SA", "2026-12-14")
        assert snapshot["items"][0]["cum_accepted_measured_qty"] == pytest.approx(0.30, abs=1e-9)


def test_fd21_f3_gated_fixture_cleanup_isolation_and_timeline_contract():
    support = _load_module("fd21_test_support_under_test", ROOT / "construction/tests/fd21_test_support.py")
    timeline = support.build_fixture_timeline("2026-12-14")
    assert timeline == {
        "today": "2026-12-14",
        "cutoff": "2026-12-12",
        "history_date": "2026-12-11",
        "history_ts": "2026-12-11 08:00:00",
        "lock_date": "2026-12-10",
        "lock_ts": "2026-12-10 08:00:00",
        "next_cutoff": "2026-12-14",
    }
    assert timeline["lock_date"] < timeline["history_date"] < timeline["cutoff"] < timeline["next_cutoff"]
    before = {
        "enable_project_locations": 0,
        "enable_progress_measurement_ledger": 0,
        "enable_scope_context": 1,
        "enable_ipc_certification": 0,
    }
    applied = {
        "enable_project_locations": 1,
        "enable_progress_measurement_ledger": 1,
    }
    current = {
        "enable_project_locations": 1,
        "enable_progress_measurement_ledger": 1,
        "enable_scope_context": 1,
        "enable_ipc_certification": 0,
    }
    restore, preserved = support.plan_flag_restore(before, applied, current)
    assert restore == {"enable_project_locations": 0, "enable_progress_measurement_ledger": 0}
    assert preserved == {}
    # A concurrent external change is preserved, not overwritten; unrelated
    # fields and unchanged flags never enter the restore plan.
    current["enable_progress_measurement_ledger"] = 0
    current["enable_ipc_certification"] = 1
    restore, preserved = support.plan_flag_restore(before, applied, current)
    assert restore == {"enable_project_locations": 0}
    assert preserved == {"enable_progress_measurement_ledger": 0}
    restore, preserved = support.plan_flag_restore(
        before,
        {"enable_project_locations": 1},
        {"enable_project_locations": 1, "enable_scope_context": 1},
    )
    assert restore == {"enable_project_locations": 0}

    concurrency = (ROOT / "construction/tests/test_fd21_concurrency.py").read_text()
    assert "tabSeries" not in concurrency
    assert "tabSingles" not in concurrency
    assert 'frappe.get_value("Company", {}, "name")' not in concurrency
    assert "plan_flag_restore" in concurrency
    assert "build_fixture_timeline" in concurrency
    assert "SET SESSION innodb_lock_wait_timeout" in concurrency
    assert "SELECT CONNECTION_ID()" in concurrency
    for table in (
        "DefaultValue",
        "User Social Login",
        "Sessions",
        "Comment",
        "Contact",
        "Contact Email",
        "DocShare",
        "Notification Settings",
        "Notification Type Preference",
        "Permission Log",
        "Version",
    ):
        assert f'"{table}"' in concurrency
    t13 = concurrency[concurrency.index("def test_t13_late_acceptance") :]
    for token in (
        "cutoff",
        "next_cutoff",
        "90.0",
        "10.0",
        "100.0",
        "measurement_date=cutoff",
        "measurement_date=next_cutoff",
    ):
        assert token in t13
    integration = (ROOT / "construction/tests/test_fd21_integration.py").read_text()
    f3 = integration[integration.index("class TestFD21LocationMeasurements") :]
    assert 'frappe.get_value("Company", {}, "name")' not in f3
    integration_t13 = f3[f3.index("def test_t13_integration_late_acceptance") :]
    for token in ("cutoff", "next_cutoff", "90.0", "10.0", "100.0", "self.timeline"):
        assert token in integration_t13
