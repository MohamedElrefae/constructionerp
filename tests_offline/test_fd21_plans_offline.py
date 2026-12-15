"""FD-21 F2 offline acceptance: shared standards, unit exceptions, atomic revisions.

The deterministic rules and the real ``location_plans`` service are exercised
against an isolated in-memory Frappe surface. Native ``Stage Plan Revision`` and
``BOQ Quantity Revision`` projections are represented by recording collaborators
that mutate the aggregate tables, so the test proves call order, linkage,
savepoint rollback and retry behaviour without a database.

F3/F4-only facts (per-unit accepted/certified quantities) are injected as an
explicit floor source. When that source is absent, the production aggregate
guard must fail closed on deductions instead of auto-dividing legacy aggregate.

Database-only behaviour (real MariaDB locks, unique index, DocPerm hooks) is
authored in ``construction/tests/test_fd21_integration.py`` behind
``FD21_RUN_INTEGRATION=1`` and is not executed here.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import importlib.util
import json
import sys
import types
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

RULES_PATH = ROOT / "construction/services/location_plan_rules.py"
SERVICE_PATH = ROOT / "construction/services/location_plans.py"

_STUB_NAMES = (
    "frappe",
    "frappe.utils",
    "frappe.model",
    "frappe.model.document",
    "construction",
    "construction.services",
    "construction.services.location_plan_rules",
    "construction.services.location_plans",
    "construction.services.project_location_access",
    "construction.services.project_locations",
    "construction.services.feature_flags",
    "construction.services.boq_transactions",
    "construction.services.boq_operational",
    "construction.services.stage_plan_revisions",
    "construction.services.quantity_revisions",
)


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


rules = _load_module("fd21_plan_rules", RULES_PATH)


# ---------------------------------------------------------------------------
# In-memory framework surface
# ---------------------------------------------------------------------------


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


def _match(row, filters) -> bool:
    if filters is None:
        return True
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
            elif operator == "<=":
                if str(current or "") > str(target or ""):
                    return False
            elif operator == ">=":
                if str(current or "") < str(target or ""):
                    return False
            else:
                raise AssertionError(f"unsupported filter {operator}")
        elif current != value:
            return False
    return True


CHILD_TABLES = {
    "lines": "Location Unit Exception Line",
    "applicable_units": "Location Plan Standard Unit",
}


class _FakeDoc:
    def __init__(self, env, data, existing_name=None):
        object.__setattr__(self, "_env", env)
        object.__setattr__(self, "_data", copy.deepcopy(dict(data)))
        object.__setattr__(self, "name", existing_name or data.get("name"))
        object.__setattr__(self, "flags", types.SimpleNamespace())
        if existing_name:
            object.__setattr__(self, "_is_new", False)
        else:
            object.__setattr__(self, "_is_new", not bool(data.get("name")))

    def __getattr__(self, key):
        if key.startswith("_"):
            raise AttributeError(key)
        return self._data.get(key)

    def __setattr__(self, key, value):
        if key.startswith("_") or key == "name":
            object.__setattr__(self, key, value)
        else:
            self._data[key] = value

    def get(self, key, default=None):
        return self._data.get(key, default)

    def set(self, key, value):
        self._data[key] = value

    def append(self, fieldname, row):
        self._data.setdefault(fieldname, []).append(dict(row))

    def insert(self, **kwargs):
        env = self._env
        doctype = self._data.get("doctype")
        env.seq += 1
        prefix = {
            "Location Plan Standard": "LPS",
            "Location Unit Exception": "LUE",
        }.get(doctype, "DOC")
        name = f"{prefix}-{env.seq:05d}"
        self._data["name"] = name
        object.__setattr__(self, "name", name)
        env.tables.setdefault(doctype, {})[name] = copy.deepcopy(
            {k: v for k, v in self._data.items() if k not in CHILD_TABLES}
        )
        env.inserted.append((doctype, name))
        self._sync_children()
        object.__setattr__(self, "_is_new", False)
        return self

    def save(self, **kwargs):
        env = self._env
        doctype = self._data.get("doctype")
        env.tables.setdefault(doctype, {})[self.name] = copy.deepcopy(
            {k: v for k, v in self._data.items() if k not in CHILD_TABLES}
        )
        self._sync_children()
        return self

    def _sync_children(self):
        env = self._env
        doctype = self._data.get("doctype")
        for fieldname, child_doctype in CHILD_TABLES.items():
            if fieldname not in self._data:
                continue
            table = env.tables.setdefault(child_doctype, {})
            for key in [key for key, row in table.items() if row.get("parent") == self.name]:
                del table[key]
            for idx, row in enumerate(self._data[fieldname] or [], start=1):
                data = copy.deepcopy(dict(row))
                data.update(
                    {
                        "parent": self.name,
                        "parenttype": doctype,
                        "parentfield": fieldname,
                        "idx": idx,
                        "doctype": child_doctype,
                    }
                )
                key = data.get("name") or f"{child_doctype}-{self.name}-{idx}"
                data["name"] = key
                table[key] = data


class _Cache:
    def get_value(self, key, **kwargs):
        return None

    def set_value(self, key, value, **kwargs):
        return 0


class Env:
    def __init__(self):
        self.user = "pm@example.test"
        self.seq = 0
        self.tables: dict[str, dict[str, dict]] = {
            "Project": {},
            "BOQ Header": {},
            "BOQ Item": {},
            "BOQ Item Stage": {},
            "Project Location": {},
            "Location Plan Standard": {},
            "Location Plan Standard Unit": {},
            "Location Unit Exception": {},
            "Location Unit Exception Line": {},
            "BOQ Quantity Revision": {},
            "Stage Plan Revision": {},
            "Stage Plan Revision Line": {},
            "Progress Measurement": {},
            "Progress Measurement Line": {},
            "IPC Measurement Snapshot": {},
            "IPC Calculation": {},
        }
        self.roles_by_user: dict[str, list[str]] = {}
        self.parent_allowed: dict[tuple, bool] = {}
        self.visible_names: dict[tuple, set | None] = {}
        self.flags = {"enable_project_locations": 1, "enable_stage_plan_revisions": 1}
        self.access_default = True
        self.locations_state = "enabled"
        self.failed_permissions: set[str] = set()
        self.unique_index = True
        self.inserted: list[tuple] = []
        self.lock_log: list[str] = []
        self.savepoints: dict[str, dict] = {}
        self.local = types.SimpleNamespace()
        self.accepted_floors: dict[tuple, str] = {}
        self.accepted_rows: list[dict] = []
        self.certified_floors: dict[tuple, str] = {}
        self.accepted_source_available = False
        self.certified_source_available = False
        self.location_checks: list[bool] = []
        self.access_checks: list[tuple] = []
        self.reference_marks: list[tuple] = []
        self.revision_calls: list[dict] = []
        self.stage_calls: list[dict] = []
        self.fail_revision = False
        self.fail_stage = False
        self.stage_disabled = False
        self.corrupt_native_target = False
        self.drop_native_revision_link = False

    # fixtures -------------------------------------------------------------
    def add_project(self, name="PRJ-1", company="CO-1", cost_center="CC-1"):
        self.tables["Project"][name] = {
            "name": name,
            "company": company,
            "cost_center": cost_center,
        }

    def add_header(self, name, project="PRJ-1", status="Locked", enabled=1, expected=0):
        self.tables["BOQ Header"][name] = {
            "name": name,
            "project": project,
            "status": status,
            "physical_unit_roster_enabled": enabled,
            "expected_physical_unit_count": expected,
        }

    def add_item(
        self,
        name,
        header="SA",
        unit="m3",
        quantity="0",
        current="0",
        has_stages=1,
        quantity_executed="0",
    ):
        self.tables["BOQ Item"][name] = {
            "name": name,
            "boq_header": header,
            "project": "PRJ-1",
            "unit": unit,
            "quantity": float(quantity),
            "current_revised_qty": float(current),
            "has_stages": has_stages,
            "quantity_executed": float(quantity_executed),
            "quantity_certified": 0.0,
        }

    def add_stage(self, name, item, planned, measured="0", certified="0", code=None):
        self.tables["BOQ Item Stage"][name] = {
            "name": name,
            "boq_item": item,
            "boq_header": self.tables["BOQ Item"][item]["boq_header"],
            "stage_code": code or name,
            "stage_name": name,
            "planned_qty": float(planned),
            "measured_executed_qty": float(measured),
            "certified_qty": float(certified),
            "stage_plan_status": "Active",
            "stage_status": "Not Started",
            "execution_node": None,
            "plan_effective_date": "2026-12-14",
        }

    def add_unit(self, name, code, header="SA", status="Active", start="", end=""):
        self.tables["Project Location"][name] = {
            "name": name,
            "project": "PRJ-1",
            "boq_header": header,
            "location_code": code,
            "actual_villa_no": code,
            "title_en": code,
            "title_ar": code,
            "status": status,
            "effective_from": start,
            "effective_to": end,
        }

    def add_role(self, user, *roles):
        self.roles_by_user.setdefault(user, []).extend(roles)

    def allow_parent(self, user, header, ptype):
        self.parent_allowed[(user, header, ptype)] = True

    def capture_snapshot(self):
        self.savepoints["__snapshot__"] = copy.deepcopy(self.tables)

    def restore_snapshot(self):
        self.tables = copy.deepcopy(self.savepoints["__snapshot__"])


class _DB:
    def __init__(self, env: Env):
        self.env = env

    def get_value(self, doctype, name, fields="name", as_dict=False, **kwargs):
        table = self.env.tables.get(doctype, {})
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

    def exists(self, doctype, filters=None):
        table = self.env.tables.get(doctype, {})
        if isinstance(filters, dict):
            for name, row in table.items():
                if _match(row, filters):
                    return name
            return False
        return filters if filters in table else False

    def count(self, doctype, filters=None):
        return sum(1 for row in self.env.tables.get(doctype, {}).values() if _match(row, filters))

    def set_value(self, doctype, name, field, value=None, **kwargs):
        row = self.env.tables[doctype][name]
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
        if doctype == "Progress Measurement Line" and field in ("project_location", "period_qty_delta"):
            return self.env.accepted_source_available
        if doctype == "IPC Measurement Snapshot" and field == "project_location":
            return self.env.certified_source_available
        return any(field in row for row in self.env.tables.get(doctype, {}).values())

    def escape(self, value):
        return "'" + str(value).replace("'", "''") + "'"

    def sql(self, query, values=(), as_dict=False, **kwargs):
        q = " ".join(str(query).split())
        env = self.env
        params = values if isinstance(values, tuple | list) else (values,)
        table = None
        for candidate in (
            "Location Unit Exception Line",
            "Location Plan Standard Unit",
            "Location Unit Exception",
            "Location Plan Standard",
            "Execution Breakdown Node",
            "Project Location",
            "BOQ Item Stage",
            "Stage Plan Revision Line",
            "Stage Plan Revision",
            "BOQ Quantity Revision",
            "BOQ Header",
            "BOQ Item",
            "Project",
        ):
            if f"`tab{candidate}`" in q:
                table = candidate
                break
        if "information_schema.TABLE_CONSTRAINTS" in q:
            return [{"CONSTRAINT_NAME": "uniq"}] if env.unique_index else []
        if "FROM `tabProgress Measurement Line`" in q:
            item, stage = params[0], params[1]
            rows = []
            if env.accepted_rows:
                source_rows = env.accepted_rows
            else:
                source_rows = [
                    {
                        "boq_item": item_k,
                        "boq_item_stage": stage_k,
                        "project_location": loc,
                        "period_qty_delta": qty,
                    }
                    for (item_k, stage_k, loc), qty in sorted(env.accepted_floors.items())
                ]
            for index, row in enumerate(source_rows, start=1):
                if row.get("boq_item") != item or (row.get("boq_item_stage") or "") != stage:
                    continue
                rows.append(
                    {
                        "name": f"PML-{index:05d}",
                        "period_qty_delta": row.get("period_qty_delta"),
                        "project_location": row.get("project_location"),
                    }
                )
            return rows
        if "FROM `tabIPC Measurement Snapshot`" in q:
            raise AssertionError(
                "IPC snapshot cum_accepted_qty must not be treated as per-unit certification"
            )
        if "FROM `tabStage Plan Revision`" in q and "INNER JOIN `tabStage Plan Revision Line`" in q:
            env.lock_log.append("Stage Plan Revision")
            item, stage = params[0], params[1]
            rows = []
            for line in env.tables.get("Stage Plan Revision Line", {}).values():
                spr = env.tables.get("Stage Plan Revision", {}).get(line.get("parent"))
                if (
                    spr
                    and spr.get("boq_item") == item
                    and spr.get("status") == "Applied"
                    and line.get("boq_item_stage") == stage
                ):
                    rows.append(
                        {
                            "revision": spr.get("name"),
                            "effective_date": spr.get("plan_effective_date"),
                            "approved_on": spr.get("approved_on"),
                            "action": line.get("action"),
                            "previous_planned_qty": line.get("previous_planned_qty"),
                            "new_planned_qty": line.get("new_planned_qty"),
                        }
                    )
            return sorted(rows, key=lambda row: str(row.get("revision") or ""))
        if table is None:
            raise AssertionError(f"unhandled SQL: {q}")
        env.lock_log.append(table)
        rows = list(env.tables.get(table, {}).values())
        if table == "Project Location" and "`project` = %s" in q:
            rows = [row for row in rows if row.get("project") == params[0]]
        elif table == "BOQ Item Stage" and "`boq_item` = %s" in q:
            rows = [row for row in rows if row.get("boq_item") == params[0]]
        elif table == "BOQ Item" and "`name` = %s" in q:
            rows = [row for row in rows if row.get("name") == params[0]]
        elif table == "BOQ Header" and "`name` = %s" in q:
            rows = [row for row in rows if row.get("name") == params[0]]
        elif table == "Project" and "`name` = %s" in q:
            rows = [row for row in rows if row.get("name") == params[0]]
        elif table == "Location Plan Standard" and "`boq_item` = %s" in q:
            rows = [row for row in rows if row.get("boq_item") == params[0]]
        elif table == "Location Plan Standard" and "`name` = %s" in q:
            rows = [row for row in rows if row.get("name") == params[0]]
        elif table == "Location Unit Exception" and "`name` = %s" in q:
            rows = [row for row in rows if row.get("name") == params[0]]
        elif table == "Location Unit Exception" and "`boq_item` = %s" in q:
            rows = [row for row in rows if row.get("boq_item") == params[0]]
        elif table == "Location Plan Standard Unit" and "`parent` = %s" in q:
            rows = [row for row in rows if row.get("parent") == params[0]]
        elif table == "Location Unit Exception Line" and "`parent` = %s" in q:
            rows = [row for row in rows if row.get("parent") == params[0]]
        elif table == "BOQ Quantity Revision" and "`name` = %s" in q:
            rows = [row for row in rows if row.get("name") == params[0]]
        elif table == "BOQ Quantity Revision" and "`boq_item` = %s" in q:
            rows = [row for row in rows if row.get("boq_item") == params[0]]
        elif table == "Stage Plan Revision" and "`name` = %s" in q:
            rows = [row for row in rows if row.get("name") == params[0]]
        elif table == "Stage Plan Revision Line" and "`parent` = %s" in q:
            rows = [row for row in rows if row.get("parent") == params[0]]
            if "`boq_item_stage` = %s" in q:
                rows = [row for row in rows if row.get("boq_item_stage") == params[1]]
        rows = sorted(rows, key=lambda row: str(row.get("name") or ""))
        return [dict(row) if not as_dict else _Doc(row) for row in rows]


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

        frappe.ValidationError = ValidationError
        frappe.PermissionError = PermissionError
        frappe.DoesNotExistError = DoesNotExistError
        frappe._ = lambda message: message

        def _throw(message, exc=None):
            raise (exc or ValidationError)(message)

        frappe.throw = _throw
        frappe.log_error = lambda *a, **k: None
        frappe.db = _DB(env)
        frappe.cache = lambda: _Cache()
        frappe.get_roles = lambda user=None: list(env.roles_by_user.get(user or env.session.user, []))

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
            **kwargs,
        ):
            rows = [
                copy.deepcopy(row) for row in env.tables.get(doctype, {}).values() if _match(row, filters)
            ]
            if order_by:
                clause = str(order_by).split(",")[0].strip()
                part, _, direction = clause.partition(" ")
                rows.sort(key=lambda r: str(r.get(part) or ""), reverse=direction.lower() == "desc")
            if pluck:
                return [r.get(pluck) for r in rows]
            if fields:
                rows = [{field: row.get(field) for field in fields} for row in rows]
            if page_length is not None:
                return rows[start : start + page_length]
            return rows

        frappe.get_all = get_all
        frappe.get_list = get_all

        def get_doc(arg, name=None, for_update=False, **kwargs):
            if isinstance(arg, dict):
                doc = _FakeDoc(env, arg)
            else:
                row = env.tables.get(arg, {}).get(name)
                if row is None:
                    raise DoesNotExistError(f"{arg} {name}")
                data = copy.deepcopy(row)
                for fieldname, child_doctype in CHILD_TABLES.items():
                    children = [
                        copy.deepcopy(child)
                        for child in env.tables.get(child_doctype, {}).values()
                        if child.get("parent") == name
                    ]
                    if children:
                        data[fieldname] = sorted(children, key=lambda row: row.get("idx") or 0)
                doc = _FakeDoc(env, data, existing_name=name)
            return doc

        frappe.get_doc = get_doc
        frappe.utils = types.SimpleNamespace(
            nowdate=lambda: "2026-12-14",
            now_datetime=lambda: "2026-12-14 09:00:00",
            cint=lambda value: int(value or 0),
            flt=lambda value, precision=None: float(value or 0),
        )
        return frappe


_runtime = None


@contextlib.contextmanager
def _runtime_context():
    global _runtime
    env = Env()
    runtime = _Runtime(env)
    frappe = runtime.frappe

    construction = types.ModuleType("construction")
    construction.__path__ = []
    services = types.ModuleType("construction.services")
    services.__path__ = []
    model = types.ModuleType("frappe.model")
    document = types.ModuleType("frappe.model.document")
    document.Document = object
    model.document = document

    feature_flags = types.ModuleType("construction.services.feature_flags")
    feature_flags.is_enabled = lambda name: bool(env.flags.get(name, 0))
    boq_transactions = types.ModuleType("construction.services.boq_transactions")

    def current_boq_sql(query, values, **kwargs):
        return frappe.db.sql(query, values, **kwargs)

    boq_transactions.current_boq_sql = current_boq_sql

    access = types.ModuleType("construction.services.project_location_access")
    access.clear_request_cache = lambda: None

    def resolve_location_access(project, boq_header, ptype, user=None, locking=False):
        user = user or frappe.session.user
        env.access_checks.append((ptype, user, bool(locking)))
        roles = set(env.roles_by_user.get(user, []))
        allowed = env.access_default and (
            env.parent_allowed.get((user, boq_header, ptype), True) or "System Manager" in roles
        )
        visible = env.visible_names.get((user, boq_header), None)
        return {
            "allowed": allowed,
            "full_header": allowed and visible is None,
            "reason": "test",
            "visible_names": visible,
            "locking": locking,
        }

    access.resolve_location_access = resolve_location_access

    def visible_location_names(user, project, boq_header):
        return env.visible_names.get((user, boq_header), None)

    access.visible_location_names = visible_location_names
    access.assert_header_read = lambda project, boq_header, user=None: None

    locations = types.ModuleType("construction.services.project_locations")

    def assert_new_location_work_allowed(
        project, boq_header, boq_item=None, boq_item_stage=None, *, locking=False
    ):
        env.location_checks.append(bool(locking))
        if env.locations_state == "suspended":
            raise frappe.ValidationError("Project Locations are suspended for this BOQ Header.")
        if env.locations_state == "disabled":
            raise frappe.ValidationError("Project Locations are disabled for this BOQ Header.")
        if env.locations_state == "unknown":
            raise frappe.ValidationError("Location history could not be determined.")
        return {"state": "enabled"}

    locations.assert_new_location_work_allowed = assert_new_location_work_allowed

    def mark_location_referenced(name, reason=""):
        env.reference_marks.append((name, reason))
        return True

    locations.mark_location_referenced = mark_location_referenced
    locations.header_facts = lambda project, header: {
        "name": header,
        "project": project,
    }

    stage_service = types.ModuleType("construction.services.stage_plan_revisions")

    def apply_contract_scope_stage_adjustment(**kwargs):
        if env.stage_disabled:
            raise frappe.ValidationError("Stage Plan Revisions are disabled in Construction Settings.")
        if env.fail_stage:
            raise RuntimeError("forced stage plan failure")
        env.stage_calls.append(kwargs)
        env.seq += 1
        name = f"SPR-{env.seq:05d}"
        delta = Decimal(str(kwargs["delta_qty"]))
        stage = env.tables["BOQ Item Stage"][kwargs["boq_item_stage"]]
        item = env.tables["BOQ Item"][kwargs["boq_item"]]
        previous_planned = float(Decimal(str(stage["planned_qty"])))
        revised_planned = float(Decimal(str(stage["planned_qty"])) + delta)
        stage["planned_qty"] = revised_planned
        env.tables["Stage Plan Revision"][name] = {
            "name": name,
            "project": "PRJ-1",
            "boq_header": item["boq_header"],
            "boq_item": kwargs["boq_item"],
            "status": "Applied",
            "plan_effective_date": kwargs["effective_date"],
            "approved_on": "2026-12-14 09:00:00",
            "target_total_qty": kwargs.get("item_target_qty"),
            "proposed_allocated_qty": revised_planned,
        }
        env.tables["Stage Plan Revision Line"][f"{name}-1"] = {
            "name": f"{name}-1",
            "parent": name,
            "parenttype": "Stage Plan Revision",
            "idx": 1,
            "boq_item_stage": kwargs["boq_item_stage"],
            "action": "Adjust Qty",
            "previous_planned_qty": previous_planned,
            "new_planned_qty": revised_planned,
        }
        params = {
            "name": name,
            "boq_item": kwargs["boq_item"],
            "delta_qty": kwargs["delta_qty"],
        }
        return {
            "stage_plan_revision": name,
            "proposed_allocated_qty": stage["planned_qty"],
            "exception_name": kwargs.get("exception_name"),
            **params,
        }

    stage_service.apply_contract_scope_stage_adjustment = apply_contract_scope_stage_adjustment

    qty_service = types.ModuleType("construction.services.quantity_revisions")

    def apply_contract_scope_quantity_change(**kwargs):
        if env.fail_revision:
            raise RuntimeError("forced quantity revision failure")
        env.revision_calls.append(kwargs)
        env.seq += 1
        name = f"REV-{env.seq:05d}"
        delta = Decimal(str(kwargs["delta_qty"]))
        item = env.tables["BOQ Item"][kwargs["boq_item"]]
        previous = Decimal(str(item["current_revised_qty"]))
        revised = previous + delta
        item["current_revised_qty"] = float(revised + (Decimal("1.00") if env.corrupt_native_target else 0))
        if not env.drop_native_revision_link:
            env.tables["BOQ Quantity Revision"][name] = {
                "name": name,
                "boq_header": item["boq_header"],
                "boq_item": kwargs["boq_item"],
                "previous_qty": float(previous),
                "revised_qty": float(revised),
                "delta_qty": float(delta),
                "status": "Approved",
                "scope_status": "Scope Approved",
                "revision_type": "Increase Within 25%" if delta > 0 else "Decrease Within 25%",
                "effective_date": kwargs["effective_date"],
                "revision_date": kwargs["effective_date"],
                "scope_approved_on": "2026-12-14 09:00:00",
                "approved_on": "2026-12-14 09:00:00",
                "creation": "2026-12-14 09:00:00",
            }
        return {
            "revision": name,
            "previous_qty": float(previous),
            "revised_qty": float(revised),
            "delta_qty": float(delta),
            "exception_name": kwargs.get("exception_name"),
        }

    qty_service.apply_contract_scope_quantity_change = apply_contract_scope_quantity_change

    utils_module = types.ModuleType("frappe.utils")
    utils_module.nowdate = lambda: "2026-12-14"
    utils_module.now_datetime = lambda: "2026-12-14 09:00:00"
    utils_module.cint = lambda value: int(value or 0)
    utils_module.flt = lambda value, precision=None: float(value or 0)
    frappe.utils = utils_module

    modules = {
        "frappe": frappe,
        "frappe.utils": utils_module,
        "frappe.model": model,
        "frappe.model.document": document,
        "construction": construction,
        "construction.services": services,
        "construction.services.location_plan_rules": rules,
        "construction.services.project_location_access": access,
        "construction.services.project_locations": locations,
        "construction.services.feature_flags": feature_flags,
        "construction.services.boq_transactions": boq_transactions,
        "construction.services.boq_operational": types.SimpleNamespace(
            _acquire_stage_distribution_lock=lambda item: env.lock_log.append("Distribution lock")
        ),
        "construction.services.stage_plan_revisions": stage_service,
        "construction.services.quantity_revisions": qty_service,
    }
    for name, module in modules.items():
        sys.modules[name] = module
    try:
        service = _load_module("fd21_plan_service_under_test", SERVICE_PATH)
        services.location_plans = service
        _runtime = runtime
        yield env, service
    finally:
        _runtime = None
        for name in _STUB_NAMES:
            sys.modules.pop(name, None)


def _seed(env, *, units=72, stages=True):
    env.add_project()
    env.add_header("SA", status="Locked", enabled=1)
    env.add_role("pm@example.test", "Project Manager")
    env.add_role("owner@example.test", "Construction Owner")
    env.add_role("contracts@example.test", "Contracts Manager")
    env.add_role("qs@example.test", "QS Engineer")
    env.add_role("site@example.test", "Site Engineer")
    for user in ("pm@example.test", "owner@example.test", "contracts@example.test"):
        env.allow_parent(user, "SA", "write")
        env.allow_parent(user, "SA", "read")
    env.allow_parent("qs@example.test", "SA", "read")
    env.allow_parent("site@example.test", "SA", "read")
    total = 140 * units
    env.add_item("ITEM-CONC", header="SA", unit="m3", quantity=total, current=total, has_stages=1)
    if stages:
        for name, qty in (
            ("STG-FOUND", "40"),
            ("STG-GF-COL", "20"),
            ("STG-GF-SLAB", "30"),
            ("STG-FF-COL", "20"),
            ("STG-FF-SLAB", "30"),
        ):
            env.add_stage(name, "ITEM-CONC", Decimal(qty) * units)
    for index in range(1, units + 1):
        env.add_unit(f"PLOC-{index:03d}", f"SA-{index:03d}", header="SA")


def _make_standard(env, service, stage, qty, *, effective_date="2026-12-14", item="ITEM-CONC"):
    doc = env_doc(
        env,
        {
            "doctype": "Location Plan Standard",
            "project": "PRJ-1",
            "boq_header": "SA",
            "boq_item": item,
            "boq_item_stage": stage,
            "standard_qty_per_unit": qty,
            "roster_mode": "All Active Units",
            "effective_date": effective_date,
            "status": "Draft",
        },
    )
    doc.insert()
    return doc.name


def env_doc(env, payload):
    """Build a document through the same fake ``frappe.get_doc`` surface."""
    global _runtime
    return _runtime.frappe.get_doc(payload)


def _approve_all(env, service):
    for stage, qty in (
        ("STG-FOUND", "40.00"),
        ("STG-GF-COL", "20.00"),
        ("STG-GF-SLAB", "30.00"),
        ("STG-FF-COL", "20.00"),
        ("STG-FF-SLAB", "30.00"),
    ):
        name = _make_standard(env, service, stage, qty)
        service.approve_location_plan_standard(name)


def _make_exception(
    env,
    service,
    *,
    lines,
    exception_type="Contractual Scope Change",
    stage="STG-FOUND",
    item="ITEM-CONC",
    effective_date="2026-12-14",
):
    return service.create_location_unit_exception(
        project="PRJ-1",
        boq_header="SA",
        boq_item=item,
        boq_item_stage=stage,
        exception_type=exception_type,
        effective_date=effective_date,
        reason="Signed owner instruction",
        lines=lines,
    )


def _effective(service, location, stage="STG-FOUND", as_of="2026-12-14"):
    return service.resolve_unit_effective_plan("SA", "ITEM-CONC", stage, location, as_of)


# ---------------------------------------------------------------------------
# Pure rule vectors
# ---------------------------------------------------------------------------


def test_strict_2dp_rejects_third_decimal_and_negative_bounds():
    assert rules.decimal_2dp("40", "Qty") == Decimal("40.00")
    assert rules.decimal_2dp("40.5", "Qty") == Decimal("40.50")
    with pytest.raises(rules.PlanRuleError, match="two decimal"):
        rules.decimal_2dp("40.005", "Qty")
    with pytest.raises(rules.PlanRuleError, match="negative"):
        rules.decimal_2dp("-0.01", "Qty", allow_negative=False)
    with pytest.raises(rules.PlanRuleError):
        rules.decimal_2dp("nan", "Qty")
    with pytest.raises(rules.PlanRuleError):
        rules.decimal_2dp("", "Qty")
    assert rules.quantize_2dp("0.005") == Decimal("0.01")


def test_database_float_noise_is_quantized_but_real_third_decimal_refused():
    assert rules.database_2dp(0.1 + 0.2, "Aggregate") == Decimal("0.30")
    assert rules.database_2dp(10080.0, "Aggregate") == Decimal("10080.00")
    with pytest.raises(rules.PlanRuleError, match="not an exact 2dp"):
        rules.database_2dp(140.005, "Aggregate")


def test_effective_plan_and_exception_classification():
    assert rules.standard_effective_qty("40.00", []) == Decimal("40.00")
    assert rules.standard_effective_qty("40.00", ["15.00"]) == Decimal("55.00")
    assert rules.standard_effective_qty("40.00", ["15.00", "-10.00"]) == Decimal("45.00")
    assert rules.classify_exception("0.00") == rules.ZERO_NET
    assert rules.classify_exception("5.00") == rules.SCOPE_CHANGE
    assert rules.exception_net([{"delta_qty": "15"}, {"delta_qty": "-10"}]) == Decimal("5.00")


def test_zero_net_and_stop_gate_rules():
    assert rules.exception_net([{"delta_qty": "10"}, {"delta_qty": "-10"}]) == rules.ZERO
    violations = rules.stop_gate_violations(
        [
            {
                "project_location": "SA-025",
                "revised_effective_qty": "30.00",
                "accepted_qty_snapshot": "35.00",
                "certified_qty_snapshot": "0.00",
            },
            {
                "project_location": "SA-040",
                "revised_effective_qty": "40.00",
                "accepted_qty_snapshot": "0.00",
                "certified_qty_snapshot": "39.99",
            },
        ]
    )
    assert [row["project_location"] for row in violations] == ["SA-025"]
    assert rules.assert_standard_invariant(["140.00"] * 72, "10080.00") == rules.ZERO
    with pytest.raises(rules.PlanRuleError, match="variance"):
        rules.assert_standard_invariant(["140.00"] * 72, "10080.04")


def test_payload_digest_is_order_independent_and_detects_changes():
    base = {
        "project": "PRJ-1",
        "boq_header": "SA",
        "boq_item": "ITEM",
        "boq_item_stage": "STG",
        "exception_type": "Contractual Scope Change",
        "effective_date": "2026-12-14",
        "reason": "signed",
        "lines": [
            {"project_location": "PLOC-1", "delta_qty": 15},
            {"project_location": "PLOC-2", "delta_qty": -10},
        ],
    }
    reversed_lines = dict(base, lines=list(reversed(base["lines"])))
    assert rules.payload_digest(base) == rules.payload_digest(reversed_lines)
    changed = dict(base, lines=[{"project_location": "PLOC-1", "delta_qty": 16}])
    assert rules.payload_digest(base) != rules.payload_digest(changed)
    assert rules.changed_payload(rules.payload_digest(base), rules.payload_digest(changed))
    assert not rules.changed_payload(rules.payload_digest(base), rules.payload_digest(base))


def test_roster_applicability_windows_and_explicit_roster():
    units = [
        {"name": "PLOC-1", "project": "P", "boq_header": "SA", "status": "Active"},
        {
            "name": "PLOC-2",
            "project": "P",
            "boq_header": "SA",
            "status": "Active",
            "effective_from": "2026-01-01",
            "effective_to": "2026-06-30",
        },
        {"name": "PLOC-3", "project": "P", "boq_header": "SA", "status": "Inactive"},
    ]
    all_active = rules.roster_units(units, roster_mode="All Active Units", as_of_date="2026-12-14")
    assert [row["name"] for row in all_active] == ["PLOC-1"]
    historic = rules.roster_units(
        units, roster_mode="All Active Units", as_of_date="2026-03-01", allow_inactive=True
    )
    assert [row["name"] for row in historic] == ["PLOC-1", "PLOC-2"]
    explicit = rules.roster_units(
        units,
        roster_mode="Explicit Roster",
        included_names=["PLOC-2"],
        as_of_date="2026-03-01",
        allow_inactive=True,
    )
    assert [row["name"] for row in explicit] == ["PLOC-2"]
    with pytest.raises(rules.PlanRuleError, match="another project"):
        foreign = {row["name"]: dict(row) for row in units}
        foreign["PLOC-2"]["boq_header"] = "TA"
        rules.validate_explicit_roster(
            [{"project_location": "PLOC-2", "included": 1}],
            project="P",
            boq_header="SA",
            units_by_name=foreign,
        )


# ---------------------------------------------------------------------------
# E01 — one model, five stages, 72 units, 360 cells
# ---------------------------------------------------------------------------


def test_e01_five_shared_stages_and_360_cells():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        assert len(env.tables["Location Plan Standard"]) == 5
        assert len(env.tables["BOQ Item Stage"]) == 5
        assert len(env.tables["Project Location"]) == 72
        # 5 stages x 72 units = 360 measurable cells, never a cloned EBS tree.
        cells = 0
        expected = {
            "STG-FOUND": "40.00",
            "STG-GF-COL": "20.00",
            "STG-GF-SLAB": "30.00",
            "STG-FF-COL": "20.00",
            "STG-FF-SLAB": "30.00",
        }
        for stage, qty in expected.items():
            for index in range(1, 73):
                plan = _effective(service, f"PLOC-{index:03d}", stage)
                assert plan["applicable"]
                assert plan["standard_qty"] == qty
                cells += 1
        assert cells == 360
        # Approving a shared standard consumes the immutable unit identities, so
        # F1 now refuses header/code moves and deletion for all 72 villas.
        marked = {name for name, _reason in env.reference_marks}
        assert {f"PLOC-{index:03d}" for index in range(1, 73)} <= marked
        assert not env.tables.get("Execution Breakdown Node")
        # Aggregate contract remains exactly ten thousand and eighty cubic metres.
        assert env.tables["BOQ Item"]["ITEM-CONC"]["current_revised_qty"] == 10080.0
        assert sum(row["planned_qty"] for row in env.tables["BOQ Item Stage"].values()) == 10080.0


def test_history_as_of_date_does_not_see_future_standards_or_exceptions():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        before = service.resolve_unit_effective_plan("SA", "ITEM-CONC", "STG-FOUND", "PLOC-001", "2026-12-13")
        assert before["applicable"] is False
        assert before["reason"] == "no_standard"
        created = _make_exception(
            env, service, lines=[{"project_location": "PLOC-040", "delta_qty": "10.00"}]
        )
        service.approve_location_unit_exception(created["name"])
        service.apply_location_unit_exception(created["name"])
        at_apply = service.resolve_unit_effective_plan(
            "SA", "ITEM-CONC", "STG-FOUND", "PLOC-040", "2026-12-14"
        )
        assert at_apply["effective_qty"] == "50.00"
        earlier = service.resolve_unit_effective_plan(
            "SA", "ITEM-CONC", "STG-FOUND", "PLOC-040", "2026-12-13"
        )
        assert earlier["effective_qty"] == "0.00"


def test_e01_standard_values_and_aggregate_value():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        expected = {
            "STG-FOUND": ("40.00", 2880.0),
            "STG-GF-COL": ("20.00", 1440.0),
            "STG-GF-SLAB": ("30.00", 2160.0),
            "STG-FF-COL": ("20.00", 1440.0),
            "STG-FF-SLAB": ("30.00", 2160.0),
        }
        for stage, (qty, aggregate) in expected.items():
            assert _effective(service, "PLOC-001", stage)["effective_qty"] == qty
            assert env.tables["BOQ Item Stage"][stage]["planned_qty"] == aggregate
        total = Decimal("10080.00")
        assert (total * Decimal("1300")).quantize(rules.TWO_PLACES) == Decimal("13104000.00")


# ---------------------------------------------------------------------------
# E02 — two signed exceptions, +15 SA-025 and -10 SA-040
# ---------------------------------------------------------------------------


def test_e02_contractual_scope_change_is_atomic_and_linked():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        created = _make_exception(
            env,
            service,
            lines=[
                {"project_location": "PLOC-025", "delta_qty": "15.00"},
                {"project_location": "PLOC-040", "delta_qty": "-10.00"},
            ],
        )
        assert created["status"] == "Draft"
        service.approve_location_unit_exception(created["name"])
        result = service.apply_location_unit_exception(created["name"])
        assert result["status"] == "Applied"
        assert result["net_delta_qty"] == "5.00"
        assert (result["aggregate_before_qty"], result["aggregate_after_qty"]) == ("10080.00", "10085.00")
        assert (result["stage_before_qty"], result["stage_after_qty"]) == ("2880.00", "2885.00")
        assert env.tables["Project Location"]["PLOC-025"]["location_code"] == "SA-025"
        assert env.tables["Project Location"]["PLOC-040"]["location_code"] == "SA-040"
        assert result["linked_quantity_revision"]
        assert result["linked_stage_plan_revision"]
        assert len(env.revision_calls) == 1
        assert len(env.stage_calls) == 1
        assert env.tables["BOQ Item"]["ITEM-CONC"]["current_revised_qty"] == 10085.0
        assert env.tables["BOQ Item Stage"]["STG-FOUND"]["planned_qty"] == 2885.0
        exception = env.tables["Location Unit Exception"]
        stored = exception[created["name"]]
        assert stored["linked_quantity_revision"] == result["linked_quantity_revision"]
        assert stored["linked_stage_plan_revision"] == result["linked_stage_plan_revision"]
        marked = {name for name, _reason in env.reference_marks}
        assert {"PLOC-025", "PLOC-040"} <= marked


def test_e02_standard_and_seventy_units_unchanged():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        created = _make_exception(
            env,
            service,
            lines=[
                {"project_location": "PLOC-025", "delta_qty": "15.00"},
                {"project_location": "PLOC-040", "delta_qty": "-10.00"},
            ],
        )
        service.approve_location_unit_exception(created["name"])
        service.apply_location_unit_exception(created["name"])
        assert _effective(service, "PLOC-025")["effective_qty"] == "55.00"
        assert _effective(service, "PLOC-040")["effective_qty"] == "30.00"
        untouched = [f"PLOC-{index:03d}" for index in range(1, 73) if index not in (25, 40)]
        assert len(untouched) == 70
        assert {_effective(service, name)["effective_qty"] for name in untouched} == {"40.00"}
        # Standard remains 140.00; the revised total is never rebuilt from 140.07.
        for stage in ("STG-FOUND", "STG-GF-COL", "STG-GF-SLAB", "STG-FF-COL", "STG-FF-SLAB"):
            standard = env.tables["Location Plan Standard Unit"]
            row = next(
                plan
                for plan in env.tables["Location Plan Standard"].values()
                if plan["boq_item_stage"] == stage
            )
            assert (
                row["standard_qty_per_unit"]
                == {
                    "STG-FOUND": "40.00",
                    "STG-GF-COL": "20.00",
                    "STG-GF-SLAB": "30.00",
                    "STG-FF-COL": "20.00",
                    "STG-FF-SLAB": "30.00",
                }[stage]
            )
        total = Decimal("10085.00")
        assert (total * Decimal("1300")).quantize(rules.TWO_PLACES) == Decimal("13110500.00")
        # The shared standard stays 140.00 per villa; only the two signed
        # exceptions move.
        stage_standard_total = sum(
            Decimal(
                next(
                    plan
                    for plan in env.tables["Location Plan Standard"].values()
                    if plan["boq_item_stage"] == stage
                )["standard_qty_per_unit"]
            )
            for stage in ("STG-FOUND", "STG-GF-COL", "STG-GF-SLAB", "STG-FF-COL", "STG-FF-SLAB")
        )
        assert stage_standard_total == Decimal("140.00")
        assert 70 * Decimal("140.00") + Decimal("155.00") + Decimal("130.00") == Decimal("10085.00")


def test_plan_standard_revision_supersedes_and_preserves_history():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        approved = next(
            plan
            for plan in env.tables["Location Plan Standard"].values()
            if plan["boq_item_stage"] == "STG-FOUND" and plan["status"] == "Approved"
        )
        revised = service.revise_location_plan_standard(approved["name"])
        assert revised["revision_no"] == 2
        assert env.tables["Location Plan Standard"][revised["name"]]["status"] == "Draft"
        result = service.approve_location_plan_standard(revised["name"])
        assert result["superseded"] == [approved["name"]]
        assert env.tables["Location Plan Standard"][approved["name"]]["status"] == "Superseded"
        assert env.tables["Location Plan Standard"][revised["name"]]["status"] == "Approved"
        after = service.resolve_unit_effective_plan("SA", "ITEM-CONC", "STG-FOUND", "PLOC-001", "2026-12-15")
        assert after["standard_name"] == revised["name"]
        assert after["effective_qty"] == "40.00"
        # Superseded rows remain effective-dated history for earlier dates.
        earlier = service.resolve_unit_effective_plan(
            "SA", "ITEM-CONC", "STG-FOUND", "PLOC-001", "2026-12-14"
        )
        assert earlier["standard_name"] == approved["name"]
        assert earlier["effective_qty"] == "40.00"


# ---------------------------------------------------------------------------
# T06 — redistribution, idempotency, stop gates
# ---------------------------------------------------------------------------


def test_t06_zero_net_redistribution_has_no_aggregate_revision():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        created = _make_exception(
            env,
            service,
            exception_type="Zero-Net Redistribution",
            lines=[
                {"project_location": "PLOC-001", "delta_qty": "10.00"},
                {"project_location": "PLOC-002", "delta_qty": "-10.00"},
            ],
        )
        service.approve_location_unit_exception(created["name"])
        result = service.apply_location_unit_exception(created["name"])
        assert result["net_delta_qty"] == "0.00"
        assert result["aggregate_before_qty"] == result["aggregate_after_qty"] == "10080.00"
        assert result["stage_before_qty"] == result["stage_after_qty"] == "2880.00"
        assert not env.revision_calls
        assert not env.stage_calls
        assert env.tables["BOQ Item"]["ITEM-CONC"]["current_revised_qty"] == 10080.0
        assert env.tables["BOQ Item Stage"]["STG-FOUND"]["planned_qty"] == 2880.0
        assert _effective(service, "PLOC-001")["effective_qty"] == "50.00"
        assert _effective(service, "PLOC-002")["effective_qty"] == "30.00"


def test_t06_repeated_approval_has_one_effect():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        created = _make_exception(
            env,
            service,
            exception_type="Zero-Net Redistribution",
            lines=[
                {"project_location": "PLOC-001", "delta_qty": "5.00"},
                {"project_location": "PLOC-002", "delta_qty": "-5.00"},
            ],
        )
        service.approve_location_unit_exception(created["name"])
        first = service.apply_location_unit_exception(created["name"])
        second = service.apply_location_unit_exception(created["name"])
        assert first["already_applied"] is False
        assert second["already_applied"] is True
        assert _effective(service, "PLOC-001")["effective_qty"] == "45.00"
        assert _effective(service, "PLOC-001")["exceptions"][0]["delta_qty"] == "5.00"
        assert len(env.tables["Location Unit Exception"]) == 1
        assert not env.revision_calls


def test_t06_exact_create_retry_returns_existing_exception():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        first = _make_exception(env, service, lines=[{"project_location": "PLOC-040", "delta_qty": "10.00"}])
        second = _make_exception(env, service, lines=[{"project_location": "PLOC-040", "delta_qty": "10.00"}])
        assert first["already_exists"] is False
        assert second["already_exists"] is True
        assert second["name"] == first["name"]
        assert len(env.tables["Location Unit Exception"]) == 1
        changed = _make_exception(
            env, service, lines=[{"project_location": "PLOC-040", "delta_qty": "11.00"}]
        )
        assert changed["name"] != first["name"]
        assert len(env.tables["Location Unit Exception"]) == 2


def test_t06_idempotent_scope_change_retry():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        created = _make_exception(
            env,
            service,
            lines=[{"project_location": "PLOC-025", "delta_qty": "15.00"}],
        )
        service.approve_location_unit_exception(created["name"])
        first = service.apply_location_unit_exception(created["name"])
        second = service.apply_location_unit_exception(created["name"])
        assert first["already_applied"] is False and second["already_applied"] is True
        assert len(env.revision_calls) == 1
        assert len(env.stage_calls) == 1
        assert env.tables["BOQ Item"]["ITEM-CONC"]["current_revised_qty"] == 10095.0
        assert env.tables["BOQ Item Stage"]["STG-FOUND"]["planned_qty"] == 2895.0


def test_t06_below_accepted_work_stops_before_writes():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        env.accepted_source_available = True
        env.accepted_floors[("ITEM-CONC", "STG-FOUND", "PLOC-040")] = "35.00"
        created = _make_exception(
            env,
            service,
            lines=[{"project_location": "PLOC-040", "delta_qty": "-10.00"}],
        )
        service.approve_location_unit_exception(created["name"])
        env.capture_snapshot()
        with pytest.raises(Exception, match=r"below accepted/certified work|stops below") as exc_info:
            service.apply_location_unit_exception(created["name"])
        assert "PLOC-040: 30.00 < accepted 35.00 / certified 0.00" in str(exc_info.value)
        assert not env.revision_calls and not env.stage_calls
        assert env.tables["BOQ Item"]["ITEM-CONC"]["current_revised_qty"] == 10080.0
        assert env.tables["Location Unit Exception"][created["name"]]["status"] == "Approved"
        assert (
            env.tables["Location Unit Exception Line"][f"Location Unit Exception Line-{created['name']}-1"][
                "revised_effective_qty"
            ]
            == 30.0
        )


def test_t06_below_certified_work_stops():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        # No reliable per-unit certification source exists; aggregate certified
        # exposure must fail closed on any negative leg (including zero-net).
        env.tables["BOQ Item Stage"]["STG-FOUND"]["certified_qty"] = 31.0
        created = _make_exception(
            env,
            service,
            lines=[{"project_location": "PLOC-040", "delta_qty": "-10.00"}],
        )
        service.approve_location_unit_exception(created["name"])
        with pytest.raises(Exception, match=r"certified work|per-unit certification"):
            service.apply_location_unit_exception(created["name"])
        assert not env.revision_calls and not env.stage_calls


def test_legacy_aggregate_without_per_unit_facts_blocks_deduction():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        # Legacy aggregate measured work exists, but no F3 per-unit source.
        env.tables["BOQ Item Stage"]["STG-FOUND"]["measured_executed_qty"] = 500.0
        created = _make_exception(
            env,
            service,
            lines=[{"project_location": "PLOC-040", "delta_qty": "-10.00"}],
        )
        service.approve_location_unit_exception(created["name"])
        with pytest.raises(Exception, match=r"requires reconciliation|per-unit acceptance"):
            service.apply_location_unit_exception(created["name"])
        assert not env.revision_calls


def test_increase_is_allowed_even_when_legacy_aggregate_work_exists():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        env.tables["BOQ Item Stage"]["STG-FOUND"]["measured_executed_qty"] = 500.0
        created = _make_exception(
            env,
            service,
            lines=[{"project_location": "PLOC-040", "delta_qty": "10.00"}],
        )
        service.approve_location_unit_exception(created["name"])
        result = service.apply_location_unit_exception(created["name"])
        assert result["status"] == "Applied"


def test_changed_payload_after_approval_is_rejected():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        created = _make_exception(
            env,
            service,
            lines=[{"project_location": "PLOC-040", "delta_qty": "10.00"}],
        )
        service.approve_location_unit_exception(created["name"])
        # Simulate a direct line mutation that bypasses the controller.
        line = env.tables["Location Unit Exception Line"][f"Location Unit Exception Line-{created['name']}-1"]
        line["delta_qty"] = 20.0
        with pytest.raises(Exception, match="payload changed"):
            service.apply_location_unit_exception(created["name"])
        assert not env.revision_calls


def test_transaction_failure_rolls_back_exception_and_revisions():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        created = _make_exception(
            env,
            service,
            lines=[{"project_location": "PLOC-025", "delta_qty": "15.00"}],
        )
        service.approve_location_unit_exception(created["name"])
        env.fail_stage = True
        env.capture_snapshot()
        with pytest.raises(RuntimeError, match="forced stage plan failure"):
            service.apply_location_unit_exception(created["name"])
        # The savepoint restores the BOQ revision and any stage write.
        assert env.tables["BOQ Item"]["ITEM-CONC"]["current_revised_qty"] == 10080.0
        assert env.tables["BOQ Item Stage"]["STG-FOUND"]["planned_qty"] == 2880.0
        assert env.tables["Location Unit Exception"][created["name"]]["status"] == "Approved"


def test_stale_basis_after_plan_change_is_refused():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        created = _make_exception(
            env,
            service,
            lines=[{"project_location": "PLOC-040", "delta_qty": "-10.00"}],
        )
        # Approve against the 40.00 basis, then change the standard before apply.
        service.approve_location_unit_exception(created["name"])
        standard = next(
            row
            for row in env.tables["Location Plan Standard"].values()
            if row["boq_item_stage"] == "STG-FOUND"
        )
        standard["standard_qty_per_unit"] = "41.00"
        with pytest.raises(Exception, match=r"plan basis .* changed|fresh exception"):
            service.apply_location_unit_exception(created["name"])
        assert not env.revision_calls


# ---------------------------------------------------------------------------
# Scope, role and F1 operating-state enforcement
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("user", ["qs@example.test", "site@example.test"])
def test_site_and_qs_cannot_approve_or_apply(user):
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        created = _make_exception(
            env, service, lines=[{"project_location": "PLOC-040", "delta_qty": "10.00"}]
        )
        env.user = user
        with pytest.raises(Exception, match=r"Commercial/Contracts|Not permitted"):
            service.approve_location_unit_exception(created["name"])
        env.user = "pm@example.test"
        service.approve_location_unit_exception(created["name"])
        env.user = user
        with pytest.raises(Exception, match=r"Commercial/Contracts|Not permitted"):
            service.apply_location_unit_exception(created["name"])


def test_contracts_manager_can_apply_zero_net_redistribution():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        created = _make_exception(
            env,
            service,
            exception_type="Zero-Net Redistribution",
            lines=[
                {"project_location": "PLOC-001", "delta_qty": "10.00"},
                {"project_location": "PLOC-002", "delta_qty": "-10.00"},
            ],
        )
        env.user = "contracts@example.test"
        service.approve_location_unit_exception(created["name"])
        result = service.apply_location_unit_exception(created["name"])
        assert result["status"] == "Applied"
        assert not env.revision_calls


def test_contracts_manager_cannot_complete_scope_change_without_revision_authority():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        created = _make_exception(
            env, service, lines=[{"project_location": "PLOC-040", "delta_qty": "10.00"}]
        )
        env.user = "contracts@example.test"
        service.approve_location_unit_exception(created["name"])
        with pytest.raises(Exception, match="existing BOQ revision authority"):
            service.apply_location_unit_exception(created["name"])
        assert not env.revision_calls


def test_wrong_project_header_and_unit_are_rejected():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        with pytest.raises(Exception, match="does not belong"):
            service.resolve_unit_effective_plan("TA", "ITEM-CONC", "STG-FOUND", "PLOC-001")
        env.add_unit("PLOC-X", "TA-001", header="TA")
        with pytest.raises(Exception, match="different BOQ Header"):
            _make_exception(env, service, lines=[{"project_location": "PLOC-X", "delta_qty": "1.00"}])
        env.add_header("TA", status="Locked")
        with pytest.raises(Exception, match=r"different BOQ Header|another project or BOQ Header"):
            _make_exception(env, service, lines=[{"project_location": "PLOC-X", "delta_qty": "1.00"}])


def test_suspended_header_blocks_writes_but_reads_resolve():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        created = _make_exception(
            env, service, lines=[{"project_location": "PLOC-040", "delta_qty": "10.00"}]
        )
        env.locations_state = "suspended"
        assert _effective(service, "PLOC-001")["effective_qty"] == "40.00"
        with pytest.raises(Exception, match="suspended"):
            service.approve_location_unit_exception(created["name"])
        env.locations_state = "enabled"
        service.approve_location_unit_exception(created["name"])
        env.locations_state = "suspended"
        with pytest.raises(Exception, match="suspended"):
            service.apply_location_unit_exception(created["name"])


def test_restricted_visibility_uses_visible_subtotal():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        env.user = "site@example.test"
        env.visible_names[("site@example.test", "SA")] = {"PLOC-001", "PLOC-002"}
        summary = service.get_location_plan_summary("SA", "ITEM-CONC", "STG-FOUND")
        assert summary["visible_subtotal"] is True
        assert summary["complete"] is False
        assert {row["project_location"] for row in summary["units"]} == {"PLOC-001", "PLOC-002"}
        assert summary["total_qty"] == "80.00"
        # F1-R02: partial users never receive full-header aggregate facts.
        assert summary["aggregate_qty"] is None
        assert summary["variance_qty"] is None
        assert summary["balanced"] is None
        # A hidden villa cannot be resolved by guessing its identity.
        with pytest.raises(Exception, match="Not permitted"):
            _effective(service, "PLOC-003")


def test_lock_order_is_project_location_item_header_stage():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        env.lock_log.clear()
        created = _make_exception(
            env, service, lines=[{"project_location": "PLOC-040", "delta_qty": "10.00"}]
        )
        env.lock_log.clear()
        service.approve_location_unit_exception(created["name"])
        first_seen = []
        for table in env.lock_log:
            if table not in first_seen:
                first_seen.append(table)
        for required in (
            "Project",
            "Project Location",
            "BOQ Item",
            "BOQ Header",
            "BOQ Item Stage",
            "Location Plan Standard",
            "Location Unit Exception",
        ):
            assert required in first_seen
        assert first_seen.index("Project") < first_seen.index("Execution Breakdown Node")
        assert first_seen.index("Execution Breakdown Node") < first_seen.index("Project Location")
        assert first_seen.index("BOQ Header") < first_seen.index("Distribution lock")
        assert first_seen.index("Distribution lock") < first_seen.index("BOQ Quantity Revision")
        assert first_seen.index("BOQ Quantity Revision") < first_seen.index("BOQ Item Stage")
        assert first_seen.index("Project Location") < first_seen.index("BOQ Item")
        assert first_seen.index("BOQ Item") < first_seen.index("BOQ Header")
        assert first_seen.index("BOQ Header") < first_seen.index("BOQ Item Stage")
        assert first_seen.index("BOQ Item Stage") < first_seen.index("Location Plan Standard")
        assert first_seen.index("Location Plan Standard") < first_seen.index("Location Unit Exception")


def test_post_lock_scope_and_state_rechecks_use_current_locking_reads():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        # Approval checks the operating state through locking reads after locks.
        assert env.location_checks and all(env.location_checks)
        env.access_checks.clear()
        created = _make_exception(
            env, service, lines=[{"project_location": "PLOC-040", "delta_qty": "10.00"}]
        )
        service.approve_location_unit_exception(created["name"])
        service.apply_location_unit_exception(created["name"])
        # Post-lock authority rechecks pass locking=True; pre-lock checks do not.
        post_lock = [check for check in env.access_checks if check[2]]
        assert post_lock, env.access_checks
        assert all(check[0] == "read" for check in post_lock)


def test_direct_item_plan_without_stage():
    with _runtime_context() as (env, service):
        _seed(env, stages=False)
        env.add_item("ITEM-DIRECT", header="SA", unit="m", quantity=720, current=720, has_stages=0)
        for index in range(1, 73):
            if index <= 72:
                pass
        doc = env_doc(
            env,
            {
                "doctype": "Location Plan Standard",
                "project": "PRJ-1",
                "boq_header": "SA",
                "boq_item": "ITEM-DIRECT",
                "boq_item_stage": None,
                "standard_qty_per_unit": "10.00",
                "roster_mode": "All Active Units",
                "effective_date": "2026-12-14",
                "status": "Draft",
            },
        )
        doc.insert()
        result = service.approve_location_plan_standard(doc.name)
        assert result["status"] == "Approved"
        plan = service.resolve_unit_effective_plan("SA", "ITEM-DIRECT", None, "PLOC-001")
        assert plan["effective_qty"] == "10.00"
        env.add_item("ITEM-OTHER", header="SA", unit="m", quantity=10, current=10, has_stages=1)
        env.add_stage("STG-ONLY", "ITEM-OTHER", 5)
        with pytest.raises(Exception, match="staged"):
            bad = env_doc(
                env,
                {
                    "doctype": "Location Plan Standard",
                    "project": "PRJ-1",
                    "boq_header": "SA",
                    "boq_item": "ITEM-OTHER",
                    "boq_item_stage": None,
                    "standard_qty_per_unit": "1.00",
                    "roster_mode": "All Active Units",
                    "effective_date": "2026-12-14",
                    "status": "Draft",
                },
            )
            bad.insert()
            service.approve_location_plan_standard(bad.name)


def test_explicit_roster_excludes_units_and_rejects_exceptions_outside_it():
    with _runtime_context() as (env, service):
        _seed(env)
        # Approve Foundations against an explicit roster of 71 units at 40.00
        # plus SA-072 at 40.00 would violate the aggregate; use the full roster.
        doc = env_doc(
            env,
            {
                "doctype": "Location Plan Standard",
                "project": "PRJ-1",
                "boq_header": "SA",
                "boq_item": "ITEM-CONC",
                "boq_item_stage": "STG-FOUND",
                "standard_qty_per_unit": "40.00",
                "roster_mode": "Explicit Roster",
                "effective_date": "2026-12-14",
                "status": "Draft",
                "applicable_units": [
                    {"project_location": f"PLOC-{index:03d}", "included": 1} for index in range(1, 73)
                ],
            },
        )
        doc.insert()
        service.approve_location_plan_standard(doc.name)
        # Excluding a unit from the roster would break the exact aggregate, so
        # the invariant refuses a smaller explicit roster.
        short = env_doc(
            env,
            {
                "doctype": "Location Plan Standard",
                "project": "PRJ-1",
                "boq_header": "SA",
                "boq_item": "ITEM-CONC",
                "boq_item_stage": "STG-FOUND",
                "standard_qty_per_unit": "40.00",
                "roster_mode": "Explicit Roster",
                "effective_date": "2026-12-15",
                "status": "Draft",
                "applicable_units": [
                    {"project_location": f"PLOC-{index:03d}", "included": 1} for index in range(1, 72)
                ],
            },
        )
        short.insert()
        with pytest.raises(Exception, match=r"variance|total"):
            service.approve_location_plan_standard(short.name)


def test_explicit_roster_excludes_unit_from_plan_and_exception():
    with _runtime_context() as (env, service):
        _seed(env, stages=False)
        env.add_item("ITEM-ZERO", header="SA", unit="m", quantity=0, current=0, has_stages=0)
        doc = env_doc(
            env,
            {
                "doctype": "Location Plan Standard",
                "project": "PRJ-1",
                "boq_header": "SA",
                "boq_item": "ITEM-ZERO",
                "boq_item_stage": None,
                "standard_qty_per_unit": "0.00",
                "roster_mode": "Explicit Roster",
                "effective_date": "2026-12-14",
                "status": "Draft",
                "applicable_units": [{"project_location": "PLOC-001", "included": 1}],
            },
        )
        doc.insert()
        service.approve_location_plan_standard(doc.name)
        excluded = service.resolve_unit_effective_plan("SA", "ITEM-ZERO", None, "PLOC-002")
        assert excluded["applicable"] is False
        assert excluded["reason"] == "not_in_roster"
        assert excluded["effective_qty"] == "0.00"
        with pytest.raises(Exception, match="not in the applicable roster"):
            _make_exception(
                env,
                service,
                exception_type="Contractual Scope Change",
                stage=None,
                item="ITEM-ZERO",
                lines=[{"project_location": "PLOC-002", "delta_qty": "1.00"}],
            )


def test_stage_adjustment_lines_keep_every_active_stage():
    stages = [
        {"name": "STG-1", "planned_qty": 100, "stage_plan_status": "Active"},
        {"name": "STG-2", "planned_qty": 40, "stage_plan_status": "Active"},
        {"name": "STG-3", "planned_qty": 60, "stage_plan_status": "Omitted / Closed"},
    ]
    built = rules.build_stage_adjustment_lines(stages, "STG-2", "15.00")
    assert [row["boq_item_stage"] for row in built["lines"]] == ["STG-1", "STG-2"]
    target = next(row for row in built["lines"] if row["boq_item_stage"] == "STG-2")
    assert target["action"] == "Adjust Qty" and target["new_planned_qty"] == 55.0
    assert built["proposed_total"] == Decimal("155.00")
    with pytest.raises(rules.PlanRuleError, match="negative"):
        rules.build_stage_adjustment_lines(stages, "STG-2", "-41.00")
    with pytest.raises(rules.PlanRuleError, match="not an active stage"):
        rules.build_stage_adjustment_lines(stages, "STG-3", "1.00")


# ---------------------------------------------------------------------------
# F2 review follow-up: effective-dated history, frozen rosters, floor facts
# ---------------------------------------------------------------------------


def _approve_all_on(env, service, effective_date):
    for stage, qty in (
        ("STG-FOUND", "40.00"),
        ("STG-GF-COL", "20.00"),
        ("STG-GF-SLAB", "30.00"),
        ("STG-FF-COL", "20.00"),
        ("STG-FF-SLAB", "30.00"),
    ):
        name = _make_standard(env, service, stage, qty, effective_date=effective_date)
        service.approve_location_plan_standard(name)


def test_standard_future_revision_history_and_frozen_roster_staged():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all_on(env, service, "2026-12-13")
        old = next(
            HEADER
            for HEADER in env.tables["Location Plan Standard"].values()
            if HEADER["boq_item_stage"] == "STG-FOUND"
        )
        revised = service.revise_location_plan_standard(old["name"], effective_date="2026-12-20")
        service.approve_location_plan_standard(revised["name"])
        # Future revision is invisible before its effective date; old superseded
        # standard still resolves and the new one resolves on/after 12-20.
        before = service.resolve_unit_effective_plan("SA", "ITEM-CONC", "STG-FOUND", "PLOC-001", "2026-12-19")
        assert before["standard_name"] == old["name"]
        on_effective = service.resolve_unit_effective_plan(
            "SA", "ITEM-CONC", "STG-FOUND", "PLOC-001", "2026-12-20"
        )
        assert on_effective["standard_name"] == revised["name"]
        # Approval froze the applicable roster at 72 units. Adding a unit later
        # does not join the approved standard.
        env.add_unit("PLOC-073", "SA-073", header="SA")
        added = service.resolve_unit_effective_plan("SA", "ITEM-CONC", "STG-FOUND", "PLOC-073", "2026-12-21")
        assert added["applicable"] is False
        assert added["reason"] == "not_in_roster"
        assert added["effective_qty"] == "0.00"
        assert (
            service.resolve_unit_effective_plan("SA", "ITEM-CONC", "STG-FOUND", "PLOC-001", "2026-12-21")[
                "effective_qty"
            ]
            == "40.00"
        )
        # Deactivation remains effective-dated: prior dates preserve history,
        # later dates resolve inactive/outside-window.
        env.tables["Project Location"]["PLOC-001"]["status"] = "Inactive"
        env.tables["Project Location"]["PLOC-001"]["effective_to"] = "2026-12-20"
        active_before = service.resolve_unit_effective_plan(
            "SA", "ITEM-CONC", "STG-FOUND", "PLOC-001", "2026-12-20"
        )
        assert active_before["applicable"] is True
        inactive_after = service.resolve_unit_effective_plan(
            "SA", "ITEM-CONC", "STG-FOUND", "PLOC-001", "2026-12-21"
        )
        assert inactive_after["applicable"] is False
        assert inactive_after["reason"] == "inactive_or_outside_window"
        # Backdating is rejected after the future revision exists.
        with pytest.raises(Exception, match="Backdating conflict"):
            service.revise_location_plan_standard(old["name"], effective_date="2026-12-19")


def test_direct_item_standard_freezes_roster_and_effective_dates():
    with _runtime_context() as (env, service):
        _seed(env, stages=False)
        env.add_item("ITEM-DIRECT", header="SA", unit="m", quantity=720, current=720, has_stages=0)
        doc = env_doc(
            env,
            {
                "doctype": "Location Plan Standard",
                "project": "PRJ-1",
                "boq_header": "SA",
                "boq_item": "ITEM-DIRECT",
                "boq_item_stage": None,
                "standard_qty_per_unit": "10.00",
                "roster_mode": "All Active Units",
                "effective_date": "2026-12-14",
                "status": "Draft",
            },
        )
        doc.insert()
        service.approve_location_plan_standard(doc.name)
        env.add_unit("PLOC-073", "SA-073", header="SA")
        added = service.resolve_unit_effective_plan("SA", "ITEM-DIRECT", None, "PLOC-073", "2026-12-15")
        assert added["applicable"] is False
        assert added["effective_qty"] == "0.00"
        assert (
            service.resolve_unit_effective_plan("SA", "ITEM-DIRECT", None, "PLOC-001", "2026-12-15")[
                "effective_qty"
            ]
            == "10.00"
        )
        env.tables["Project Location"]["PLOC-001"]["status"] = "Inactive"
        env.tables["Project Location"]["PLOC-001"]["effective_to"] = "2026-12-20"
        assert (
            service.resolve_unit_effective_plan("SA", "ITEM-DIRECT", None, "PLOC-001", "2026-12-20")[
                "applicable"
            ]
            is True
        )
        assert (
            service.resolve_unit_effective_plan("SA", "ITEM-DIRECT", None, "PLOC-001", "2026-12-21")[
                "applicable"
            ]
            is False
        )
        # New revision versions roster membership after approval.
        revised = service.revise_location_plan_standard(doc.name, effective_date="2026-12-22")
        assert (
            service.resolve_unit_effective_plan("SA", "ITEM-DIRECT", None, "PLOC-001", "2026-12-22")[
                "standard_name"
            ]
            == doc.name
        )
        assert env.tables["Location Plan Standard"][revised["name"]]["status"] == "Draft"


def test_e02_historical_totals_before_after_and_across_standard_revision():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all_on(env, service, "2026-12-13")
        created = _make_exception(
            env,
            service,
            lines=[
                {"project_location": "PLOC-025", "delta_qty": "15.00"},
                {"project_location": "PLOC-040", "delta_qty": "-10.00"},
            ],
        )
        service.approve_location_unit_exception(created["name"])
        service.apply_location_unit_exception(created["name"])
        before = service.get_location_plan_summary("SA", "ITEM-CONC", "STG-FOUND", "2026-12-13")
        assert before["aggregate_qty"] == "2880.00"
        assert before["total_qty"] == "2880.00"
        assert before["variance_qty"] == "0.00"
        assert before["balanced"] is True
        assert (
            service.resolve_unit_effective_plan("SA", "ITEM-CONC", "STG-FOUND", "PLOC-025", "2026-12-13")[
                "effective_qty"
            ]
            == "40.00"
        )
        after = service.get_location_plan_summary("SA", "ITEM-CONC", "STG-FOUND", "2026-12-14")
        assert after["aggregate_qty"] == "2885.00"
        assert after["total_qty"] == "2885.00"
        assert after["variance_qty"] == "0.00"
        assert after["balanced"] is True
        row = {entry["project_location"]: entry for entry in after["units"]}
        assert row["PLOC-025"]["effective_qty"] == "55.00"
        assert len(row["PLOC-025"]["exceptions"]) == 1
        assert row["PLOC-040"]["effective_qty"] == "30.00"
        # Replace the standard after E02. Historical dates use the right
        # effective standard and signed deltas are applied exactly once.
        old = next(
            plan
            for plan in env.tables["Location Plan Standard"].values()
            if plan["boq_item_stage"] == "STG-FOUND"
        )
        revised = service.revise_location_plan_standard(old["name"], effective_date="2026-12-15")
        service.approve_location_plan_standard(revised["name"])
        for as_of, expected_name in (("2026-12-14", old["name"]), ("2026-12-15", revised["name"])):
            plan_25 = service.resolve_unit_effective_plan("SA", "ITEM-CONC", "STG-FOUND", "PLOC-025", as_of)
            plan_40 = service.resolve_unit_effective_plan("SA", "ITEM-CONC", "STG-FOUND", "PLOC-040", as_of)
            assert plan_25["standard_name"] == expected_name
            assert plan_25["effective_qty"] == "55.00"
            assert len(plan_25["exceptions"]) == 1
            assert plan_40["effective_qty"] == "30.00"
            assert len(plan_40["exceptions"]) == 1
            summary = service.get_location_plan_summary("SA", "ITEM-CONC", "STG-FOUND", as_of)
            assert summary["aggregate_qty"] == "2885.00"
            assert summary["total_qty"] == "2885.00"
            assert summary["variance_qty"] == "0.00"
            assert summary["balanced"] is True


def test_backdating_conflicts_for_standard_and_exception():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all_on(env, service, "2026-12-13")
        created = _make_exception(
            env,
            service,
            lines=[{"project_location": "PLOC-040", "delta_qty": "5.00"}],
        )
        # exception helper uses effective_date 2026-12-14
        service.approve_location_unit_exception(created["name"])
        service.apply_location_unit_exception(created["name"])
        old = next(
            plan
            for plan in env.tables["Location Plan Standard"].values()
            if plan["boq_item_stage"] == "STG-FOUND"
        )
        with pytest.raises(Exception, match="Backdating conflict"):
            service.revise_location_plan_standard(old["name"], effective_date="2026-12-13")
        with pytest.raises(Exception, match="Backdating conflict"):
            _make_exception(
                env,
                service,
                lines=[{"project_location": "PLOC-040", "delta_qty": "1.00"}],
                effective_date="2026-12-13",
            )
        # effective date 2026-12-14 same day is not a backdating conflict; a
        # later standard revision is allowed after the applied exception.
        revised = service.revise_location_plan_standard(old["name"], effective_date="2026-12-15")
        assert revised["revision_no"] == 2


def test_accepted_floor_uses_period_deltas_not_cumulative():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        env.accepted_source_available = True
        # Actual accepted deltas 20 + 15 = 35, while a cumulative value would
        # have been 35 as well only if not summed; add a reversal delta too.
        env.accepted_rows = [
            {
                "boq_item": "ITEM-CONC",
                "boq_item_stage": "STG-FOUND",
                "project_location": "PLOC-040",
                "period_qty_delta": "50.00",
                "resulting_cumulative_qty": "50.00",
            },
            {
                "boq_item": "ITEM-CONC",
                "boq_item_stage": "STG-FOUND",
                "project_location": "PLOC-040",
                "period_qty_delta": "-15.00",
                "resulting_cumulative_qty": "35.00",
            },
        ]
        env.tables["BOQ Item Stage"]["STG-FOUND"]["measured_executed_qty"] = 35.0
        created = _make_exception(
            env,
            service,
            lines=[{"project_location": "PLOC-040", "delta_qty": "-10.00"}],
        )
        service.approve_location_unit_exception(created["name"])
        # revised 30 < accepted 35 stops; summing cumulative would have been 85.
        with pytest.raises(Exception, match="below accepted/certified work"):
            service.apply_location_unit_exception(created["name"])
        assert not env.revision_calls and not env.stage_calls


def test_accepted_floor_fails_closed_on_mixed_or_unreconciled_work():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        env.accepted_source_available = True
        env.accepted_rows = [
            {
                "boq_item": "ITEM-CONC",
                "boq_item_stage": "STG-FOUND",
                "project_location": "PLOC-040",
                "period_qty_delta": "20.00",
            },
            {
                "boq_item": "ITEM-CONC",
                "boq_item_stage": "STG-FOUND",
                "project_location": "",
                "period_qty_delta": "10.00",
            },
        ]
        env.tables["BOQ Item Stage"]["STG-FOUND"]["measured_executed_qty"] = 30.0
        created = _make_exception(
            env,
            service,
            lines=[{"project_location": "PLOC-040", "delta_qty": "-5.00"}],
        )
        service.approve_location_unit_exception(created["name"])
        with pytest.raises(Exception, match="per-unit acceptance is not reliably available"):
            service.apply_location_unit_exception(created["name"])
        # Reliable fully attributed lines must reconcile to aggregate measured.
        env.accepted_rows = [
            {
                "boq_item": "ITEM-CONC",
                "boq_item_stage": "STG-FOUND",
                "project_location": "PLOC-040",
                "period_qty_delta": "20.00",
            }
        ]
        with pytest.raises(Exception, match="aggregate measured quantity"):
            service.apply_location_unit_exception(created["name"])
        assert not env.revision_calls


def test_zero_net_negative_leg_blocked_on_unallocated_measured_or_certified():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        env.tables["BOQ Item Stage"]["STG-FOUND"]["measured_executed_qty"] = 500.0
        zero = _make_exception(
            env,
            service,
            exception_type="Zero-Net Redistribution",
            lines=[
                {"project_location": "PLOC-001", "delta_qty": "10.00"},
                {"project_location": "PLOC-002", "delta_qty": "-10.00"},
            ],
        )
        service.approve_location_unit_exception(zero["name"])
        with pytest.raises(Exception, match=r"measured work|per-unit acceptance"):
            service.apply_location_unit_exception(zero["name"])
        env.tables["BOQ Item Stage"]["STG-FOUND"]["measured_executed_qty"] = 0.0
        env.tables["BOQ Item Stage"]["STG-FOUND"]["certified_qty"] = 12.0
        with pytest.raises(Exception, match=r"certified work|per-unit certification"):
            service.apply_location_unit_exception(zero["name"])
        assert not env.revision_calls and not env.stage_calls


def test_item_only_ipc_certification_blocks_staged_negative_leg():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        # The IPC rollup stamps BOQ Item.quantity_certified without a stage split.
        env.tables["BOQ Item"]["ITEM-CONC"]["quantity_certified"] = 12.0
        change = _make_exception(env, service, lines=[{"project_location": "PLOC-025", "delta_qty": "-1.00"}])
        service.approve_location_unit_exception(change["name"])
        with pytest.raises(Exception, match="certified work"):
            service.apply_location_unit_exception(change["name"])
        assert not env.revision_calls and not env.stage_calls


def test_retry_after_later_scope_change_keeps_both_historical_totals():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all_on(env, service, "2026-12-13")
        results = []
        for day, delta in (("2026-12-14", "15.00"), ("2026-12-15", "5.00")):
            change = _make_exception(
                env,
                service,
                effective_date=day,
                lines=[{"project_location": "PLOC-025", "delta_qty": delta}],
            )
            service.approve_location_unit_exception(change["name"])
            results.append(service.apply_location_unit_exception(change["name"]))
        retry = service.apply_location_unit_exception(results[0]["name"])
        assert retry["already_applied"] is True
        assert retry["linked_quantity_revision"] == results[0]["linked_quantity_revision"]
        assert len(env.revision_calls) == len(env.stage_calls) == 2
        for day, qty in (("13", "2880.00"), ("14", "2895.00"), ("15", "2900.00")):
            summary = service.get_location_plan_summary("SA", "ITEM-CONC", "STG-FOUND", "2026-12-" + day)
            assert summary["total_qty"] == summary["aggregate_qty"] == qty


def test_direct_item_certified_exposure_and_ipc_snapshot_not_certified():
    with _runtime_context() as (env, service):
        _seed(env, stages=False)
        env.add_item("ITEM-DIRECT", header="SA", unit="m", quantity=720, current=720, has_stages=0)
        doc = env_doc(
            env,
            {
                "doctype": "Location Plan Standard",
                "project": "PRJ-1",
                "boq_header": "SA",
                "boq_item": "ITEM-DIRECT",
                "boq_item_stage": None,
                "standard_qty_per_unit": "10.00",
                "roster_mode": "All Active Units",
                "effective_date": "2026-12-14",
                "status": "Draft",
            },
        )
        doc.insert()
        service.approve_location_plan_standard(doc.name)
        created = _make_exception(
            env,
            service,
            stage=None,
            item="ITEM-DIRECT",
            lines=[{"project_location": "PLOC-040", "delta_qty": "-5.00"}],
        )
        service.approve_location_unit_exception(created["name"])
        # Direct item measured exposure also fails closed without attributed data.
        env.tables["BOQ Item"]["ITEM-DIRECT"]["quantity_executed"] = 20.0
        with pytest.raises(Exception, match=r"measured work|per-unit acceptance"):
            service.apply_location_unit_exception(created["name"])
        env.tables["BOQ Item"]["ITEM-DIRECT"]["quantity_executed"] = 0.0
        # BOQ Item stores certified exposure in quantity_certified, not certified_qty.
        env.tables["BOQ Item"]["ITEM-DIRECT"]["quantity_certified"] = 12.0
        with pytest.raises(Exception, match=r"certified work|per-unit certification"):
            service.apply_location_unit_exception(created["name"])
        # An IPC snapshot column and cum_accepted_qty are not per-unit certified
        # quantities and must not satisfy the certified floor.
        env.certified_source_available = True
        env.certified_floors[("ITEM-DIRECT", "", "PLOC-040")] = "99.00"
        floors = service._unit_floor_facts("ITEM-DIRECT", None, "PLOC-040")
        assert floors["certified_available"] is False
        assert floors["certified_qty"] is None
        with pytest.raises(Exception, match=r"certified work|per-unit certification"):
            service.apply_location_unit_exception(created["name"])


def test_apply_verifies_native_persisted_target_and_links():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        created = _make_exception(
            env,
            service,
            lines=[{"project_location": "PLOC-025", "delta_qty": "15.00"}],
        )
        service.approve_location_unit_exception(created["name"])
        env.corrupt_native_target = True
        with pytest.raises(
            Exception, match=r"persisted BOQ Item target|expected aggregate target|returned an unexpected"
        ):
            service.apply_location_unit_exception(created["name"])
        assert env.tables["Location Unit Exception"][created["name"]]["status"] == "Approved"
        assert env.tables["BOQ Item"]["ITEM-CONC"]["current_revised_qty"] == 10080.0
        env.corrupt_native_target = False
        env.drop_native_revision_link = True
        with pytest.raises(Exception, match="linked BOQ Quantity Revision is missing"):
            service.apply_location_unit_exception(created["name"])
        assert env.tables["Location Unit Exception"][created["name"]]["status"] == "Approved"
        assert env.tables["BOQ Item"]["ITEM-CONC"]["current_revised_qty"] == 10080.0


def test_disabled_switch_rolls_back_quantity_revision_and_application():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        created = _make_exception(
            env,
            service,
            lines=[{"project_location": "PLOC-025", "delta_qty": "15.00"}],
        )
        service.approve_location_unit_exception(created["name"])
        env.stage_disabled = True
        with pytest.raises(Exception, match="disabled in Construction Settings"):
            service.apply_location_unit_exception(created["name"])
        assert env.tables["Location Unit Exception"][created["name"]]["status"] == "Approved"
        assert env.tables["BOQ Item"]["ITEM-CONC"]["current_revised_qty"] == 10080.0
        assert env.tables["BOQ Item Stage"]["STG-FOUND"]["planned_qty"] == 2880.0
        assert not env.tables["BOQ Quantity Revision"]
        assert not env.tables["Stage Plan Revision"]


def test_applied_retry_uses_locked_children_and_verifies_native_effects():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        created = _make_exception(
            env,
            service,
            lines=[{"project_location": "PLOC-025", "delta_qty": "15.00"}],
        )
        service.approve_location_unit_exception(created["name"])
        first = service.apply_location_unit_exception(created["name"])
        second = service.apply_location_unit_exception(created["name"])
        assert first["already_applied"] is False
        assert second["already_applied"] is True
        assert second["linked_quantity_revision"] == first["linked_quantity_revision"]
        # Tampering with a child line after apply makes the locked retry see the
        # current child payload and reject the digest mismatch.
        line = next(
            row
            for row in env.tables["Location Unit Exception Line"].values()
            if row.get("parent") == created["name"]
        )
        original_delta = line["delta_qty"]
        line["delta_qty"] = 16.0
        with pytest.raises(Exception, match="payload changed"):
            service.apply_location_unit_exception(created["name"])
        line["delta_qty"] = original_delta
        # Corrupted linked native revision effect also refuses the retry.
        revision = env.tables["BOQ Quantity Revision"][first["linked_quantity_revision"]]
        revision["revised_qty"] = 10086.0
        with pytest.raises(Exception, match=r"delta does not match|quantities do not match"):
            service.apply_location_unit_exception(created["name"])


def test_restricted_exception_preview_denies_before_reading_unit_labels():
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        created = _make_exception(
            env,
            service,
            lines=[{"project_location": "PLOC-001", "delta_qty": "5.00"}],
        )
        doc = env_doc.__globals__["_runtime"].frappe.get_doc("Location Unit Exception", created["name"])
        env.user = "site@example.test"
        env.visible_names[("site@example.test", "SA")] = {"PLOC-001", "PLOC-002"}
        with pytest.raises(Exception, match="Not permitted") as ctx:
            service.compute_exception_preview(doc)
        assert "PLOC-001" not in str(ctx.value)


def test_restricted_summary_no_standard_hides_aggregate_and_hidden_oracle():
    with _runtime_context() as (env, service):
        _seed(env)
        env.user = "site@example.test"
        env.visible_names[("site@example.test", "SA")] = {"PLOC-001", "PLOC-002"}
        summary = service.get_location_plan_summary("SA", "ITEM-CONC", "STG-FOUND")
        assert summary["reason"] == "no_standard"
        assert summary["visible_subtotal"] is True
        assert summary["total_qty"] == "0.00"
        assert summary["aggregate_qty"] is None
        assert summary["variance_qty"] is None
        assert summary["balanced"] is None
        env.user = "pm@example.test"
        full = service.get_location_plan_summary("SA", "ITEM-CONC", "STG-FOUND")
        assert full["aggregate_qty"] == "2880.00"
        assert full["variance_qty"] == "-2880.00"
        env.user = "site@example.test"
        with pytest.raises(Exception, match="Not permitted") as hidden_ctx:
            service.resolve_unit_effective_plan("SA", "ITEM-CONC", "STG-FOUND", "PLOC-003", "2026-12-14")
        assert "PLOC-003" not in str(hidden_ctx.value)
        with pytest.raises(Exception, match="Not permitted") as missing_ctx:
            service.resolve_unit_effective_plan("SA", "ITEM-CONC", "STG-FOUND", "PLOC-999", "2026-12-14")
        assert "PLOC-999" not in str(missing_ctx.value)


# ---------------------------------------------------------------------------
# Schema / hook / localization wiring
# ---------------------------------------------------------------------------


def _json(path):
    return json.loads((ROOT / path).read_text())


def test_schema_contract_for_location_plan_standards():
    schema = _json("construction/construction/doctype/location_plan_standard/location_plan_standard.json")
    fields = {field["fieldname"]: field for field in schema["fields"]}
    assert schema["autoname"] == "LPS-.#####"
    assert schema["allow_rename"] == 0 and schema["track_changes"] == 1
    for name in ("project", "boq_header", "boq_item", "effective_date", "standard_qty_per_unit"):
        assert fields[name].get("reqd") == 1
    for name in ("project", "company", "cost_center", "boq_header", "boq_item", "boq_item_stage"):
        assert fields[name].get("in_standard_filter", 0) == 0
    assert fields["company"]["read_only"] == 1
    assert fields["cost_center"]["read_only"] == 1
    assert fields["uom"]["read_only"] == 1 and fields["uom"]["fetch_from"] == "boq_item.unit"
    assert fields["revision_no"]["read_only"] == 1
    assert fields["status"]["options"] == "Draft\nApproved\nSuperseded"
    assert fields["roster_mode"]["options"] == "All Active Units\nExplicit Roster"
    assert fields["applicable_units"]["options"] == "Location Plan Standard Unit"
    child = _json(
        "construction/construction/doctype/location_plan_standard_unit/location_plan_standard_unit.json"
    )
    assert child["istable"] == 1
    child_fields = {field["fieldname"]: field for field in child["fields"]}
    assert child_fields["project_location"]["options"] == "Project Location"
    assert child_fields["included"]["default"] == "1"


def test_schema_contract_for_location_unit_exceptions():
    schema = _json("construction/construction/doctype/location_unit_exception/location_unit_exception.json")
    fields = {field["fieldname"]: field for field in schema["fields"]}
    assert schema["autoname"] == "LUE-.#####"
    assert schema["allow_rename"] == 0 and schema["track_changes"] == 1
    for name in ("project", "boq_header", "boq_item", "exception_type", "effective_date", "reason"):
        assert fields[name].get("reqd") == 1
    for name in ("project", "company", "cost_center", "boq_header", "boq_item", "boq_item_stage"):
        assert fields[name].get("in_standard_filter", 0) == 0
    assert fields["company"]["read_only"] == 1
    assert fields["status"]["options"] == "Draft\nApproved\nApplied"
    assert fields["exception_type"]["options"] == "Zero-Net Redistribution\nContractual Scope Change"
    assert fields["idempotency_key"]["unique"] == 1
    assert fields["idempotency_key"]["read_only"] == 1
    assert fields["linked_quantity_revision"]["read_only"] == 1
    assert fields["linked_stage_plan_revision"]["read_only"] == 1
    assert fields["lines"]["options"] == "Location Unit Exception Line"
    child = _json(
        "construction/construction/doctype/location_unit_exception_line/location_unit_exception_line.json"
    )
    assert child["istable"] == 1
    child_fields = {field["fieldname"]: field for field in child["fields"]}
    for name in (
        "prior_effective_qty",
        "revised_effective_qty",
        "accepted_qty_snapshot",
        "certified_qty_snapshot",
    ):
        assert child_fields[name]["read_only"] == 1
    assert child_fields["delta_qty"].get("reqd") == 1


def test_hook_wiring_and_pin_match():
    hooks = (ROOT / "construction/hooks.py").read_text()
    permissions = (ROOT / "construction/overrides/boq_permissions.py").read_text()
    access_source = (ROOT / "construction/services/project_location_access.py").read_text()
    for doctype in (
        "Location Plan Standard",
        "Location Plan Standard Unit",
        "Location Unit Exception",
        "Location Unit Exception Line",
    ):
        assert f'"{doctype}"' in hooks
        assert f'"{doctype}"' in access_source or doctype in (
            "Location Plan Standard",
            "Location Unit Exception",
        )
    for doctype in ("Location Plan Standard", "Location Unit Exception"):
        assert f'"{doctype}"' in permissions
    assert '"Location Plan Standard": "public/js/location_plan_standard.js"' in hooks
    assert '"Location Unit Exception": "public/js/location_unit_exception.js"' in hooks
    assert '"Location Unit Exception": {' in hooks
    assert "project_location_access.plan_document_query_conditions" in hooks
    assert "project_location_access.plan_document_has_permission" in hooks
    assert "def plan_document_has_permission" in access_source
    assert "full_header" in access_source
    api_source = (ROOT / "construction/api/location_plan_api.py").read_text()
    assert "assert_plan_full_header_access" in api_source
    pin_source = (ROOT / "construction/services/execution_tree_access.py").read_text()
    assert hashlib.sha256((ROOT / "construction/hooks.py").read_bytes()).hexdigest() in pin_source


def test_every_f2_doctype_folder_has_its_own_controller_module():
    """Frappe sync imports <snake_name>.py for every DocType; missing child
    controllers abort migrate on on_doctype_update."""
    expected = {
        "location_plan_standard": "LocationPlanStandard",
        "location_plan_standard_unit": "LocationPlanStandardUnit",
        "location_unit_exception": "LocationUnitException",
        "location_unit_exception_line": "LocationUnitExceptionLine",
    }
    for folder, class_name in expected.items():
        base = ROOT / "construction/construction/doctype" / folder
        assert (base / "__init__.py").is_file(), folder
        controller = base / f"{folder}.py"
        assert controller.is_file(), f"missing controller module for {folder}"
        source = controller.read_text()
        assert "from frappe.model.document import Document" in source
        assert f"class {class_name}(Document):" in source


def test_controllers_require_governed_lifecycle_and_immutability():
    plan_controller = (
        ROOT / "construction/construction/doctype/location_plan_standard/location_plan_standard.py"
    ).read_text()
    exception_controller = (
        ROOT / "construction/construction/doctype/location_unit_exception/location_unit_exception.py"
    ).read_text()
    service_source = (ROOT / "construction/services/location_plans.py").read_text()
    for source in (plan_controller, exception_controller):
        assert "is_governed_lifecycle" in source
        assert "before_rename" in source
        assert "on_trash" in source
    assert "savepoint" in service_source
    assert "FOR UPDATE" in service_source
    assert "payload_digest" in service_source
    assert "changed_payload" in service_source
    assert "apply_contract_scope_quantity_change" in service_source
    assert "apply_contract_scope_stage_adjustment" in service_source


def test_localization_entries_present_for_new_actions_and_messages():
    po = (ROOT / "construction/locale/ar.po").read_text()
    for message in (
        "Approve Plan",
        "Revise Plan",
        "Approve Exception",
        "Apply Exception",
        "Net Delta Qty",
        "Location Plan Standard",
        "Location Unit Exception",
        "Standard Qty Per Unit",
        "Exception Type",
        "Zero-Net Redistribution",
        "Contractual Scope Change",
    ):
        assert f'msgid "{message}"' in po


def test_integration_cases_are_gated():
    source = (ROOT / "construction/tests/test_fd21_integration.py").read_text()
    assert "FD21_RUN_INTEGRATION" in source
    assert "TestFD21LocationPlans" in source
    # Both F1 and F2 integration classes must remain skip-gated.
    assert source.count("@unittest.skipUnless(") >= 2
    assert source.count("FD-21 F2 database integration is gated") == 1
    for marker in (
        "test_t04_e01_five_stages_360_cells_and_10080",
        "test_t05_e02_signed_exception_updates_aggregate_atomically",
        "test_t06_zero_net_idempotent_retry_and_below_floor_stop",
        "test_f2_plan_and_exception_documents_require_full_header_scope",
    ):
        assert marker in source


def test_f3_accepted_unit_evidence_feeds_f2_floor_guard():
    """F3 accepted per-unit period deltas (including Evidence Only zero rows)
    feed the F2 deductive floor guard without inventing or auto-dividing facts."""
    with _runtime_context() as (env, service):
        _seed(env)
        _approve_all(env, service)
        env.accepted_source_available = True
        env.accepted_rows = [
            {
                "boq_item": "ITEM-CONC",
                "boq_item_stage": "STG-FOUND",
                "project_location": "PLOC-040",
                "period_qty_delta": "50.00",
            },
            {
                "boq_item": "ITEM-CONC",
                "boq_item_stage": "STG-FOUND",
                "project_location": "PLOC-040",
                "period_qty_delta": "-5.00",
            },
            {
                "boq_item": "ITEM-CONC",
                "boq_item_stage": "STG-FOUND",
                "project_location": "PLOC-041",
                "period_qty_delta": "0.00",
            },
        ]
        env.tables["BOQ Item Stage"]["STG-FOUND"]["measured_executed_qty"] = 45.0
        created = _make_exception(
            env,
            service,
            lines=[{"project_location": "PLOC-040", "delta_qty": "-10.00"}],
        )
        service.approve_location_unit_exception(created["name"])
        # revised 30 < per-unit accepted 45 stops; Evidence Only zero does not distort floors.
        with pytest.raises(Exception, match="below accepted/certified work"):
            service.apply_location_unit_exception(created["name"])
        assert not env.revision_calls and not env.stage_calls
