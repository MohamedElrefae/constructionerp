"""FD-21 F1 offline acceptance: Project Location roster rules, service, access.

The deterministic rules are exercised directly. The preview/commit service and
the villa access resolver are executed as the real production modules against an
isolated in-memory Frappe surface, so classification, fingerprints, lock order,
all-or-nothing insertion, stale-preview rejection and hidden-villa redaction are
real code paths rather than restated constants.

Database-only claims (two real transactions, native Desk/REST permission
behavior, installed unique index) are authored in
``construction/tests/test_fd21_integration.py`` and are not executed here.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

RULES_PATH = ROOT / "construction/services/project_location_rules.py"
ACCESS_PATH = ROOT / "construction/services/project_location_access.py"
SERVICE_PATH = ROOT / "construction/services/project_locations.py"

_STUB_NAMES = (
    "frappe",
    "frappe.utils",
    "frappe.model",
    "frappe.model.document",
    "construction",
    "construction.services",
    "construction.services.project_location_rules",
    "construction.services.project_location_access",
    "construction.services.project_locations",
    "construction.services.feature_flags",
    "construction.services.boq_transactions",
    "construction.overrides",
    "construction.overrides.boq_permissions",
)


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


rules = _load_module("fd21_location_rules", RULES_PATH)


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
            else:
                raise AssertionError(f"unsupported filter {operator}")
        elif current != value:
            return False
    return True


class _FakeDoc:
    def __init__(self, env, data, existing_name=None):
        object.__setattr__(self, "_env", env)
        object.__setattr__(self, "_data", dict(data))
        object.__setattr__(self, "name", existing_name or data.get("name"))
        object.__setattr__(self, "_is_new", existing_name is None and not data.get("name"))
        object.__setattr__(self, "flags", types.SimpleNamespace())
        object.__setattr__(self, "flags", types.SimpleNamespace())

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

    def insert(self, **kwargs):
        env = self._env
        data = dict(self._data)
        doctype = data.get("doctype") or "Project Location"
        code = data.get("location_code")
        if doctype == "Project Location" and env.fail_insert_on and code == env.fail_insert_on:
            raise RuntimeError(f"forced insert failure for {code}")
        env.seq += 1
        prefix = "PLA" if doctype == "Project Location Audit" else "PLOC"
        name = f"{prefix}-{env.seq:05d}"
        data["name"] = name
        data.setdefault("doctype", doctype)
        env.tables.setdefault(doctype, {})[name] = copy.deepcopy(data)
        if doctype == "Project Location Audit":
            env.audit_rows.append(copy.deepcopy(data))
        else:
            env.inserted.append(name)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "_is_new", False)
        return self

    def save(self, **kwargs):
        env = self._env
        doctype = self._data.get("doctype") or "Project Location"
        env.tables[doctype][self.name] = copy.deepcopy(self._data)
        return self


class _Cache:
    def __init__(self):
        self.values: dict[str, object] = {}

    def get_value(self, key, **kwargs):
        return self.values.get(key)

    def set_value(self, key, value, expires_in_sec=None, **kwargs):
        self.values[key] = copy.deepcopy(value)
        return 0

    def delete_value(self, key, **kwargs):
        self.values.pop(key, None)


class Env:
    def __init__(self):
        self.user = "pm@example.test"
        self.seq = 0
        self.tables: dict[str, dict[str, dict]] = {
            "Project": {},
            "BOQ Header": {},
            "Project Location": {},
            "Project Location Audit": {},
            "User Permission": {},
            "Has Role": {},
            "User": {},
            "Location Measurement Policy": {},
        }
        self.roles_by_user: dict[str, list[str]] = {}
        self.parent_allowed: dict[tuple, bool] = {}
        self.query_condition = "`tabProject Location`.`boq_header` IN (SELECT `name` FROM `tabBOQ Header`)"
        self.flags = {"enable_project_locations": 1}
        self.unique_index = True
        self.fail_insert_on = None
        self.fail_lock = False
        self.cache = _Cache()
        self.savepoints: dict[str, dict] = {}
        self.inserted: list[str] = []
        self.lock_log: list[tuple] = []
        self.local = types.SimpleNamespace()
        self.history_headers: set[str] = set()
        self.audit_rows: list[dict] = []
        # When set, ordinary (non-locking) reads use this REPEATABLE READ
        # snapshot while locking reads still observe committed/live rows.
        self.snapshot: dict[str, dict] | None = None

    # transaction view -----------------------------------------------------
    def read_tables(self):
        return self.snapshot if self.snapshot is not None else self.tables

    def capture_snapshot(self):
        self.snapshot = copy.deepcopy(self.tables)

    def release_snapshot(self):
        self.snapshot = None

    # fixtures -------------------------------------------------------------
    def add_project(self, name="PRJ-1", company="CO-1", cost_center=None):
        self.tables["Project"][name] = {
            "name": name,
            "company": company,
            "cost_center": cost_center,
        }

    def add_header(self, name, project="PRJ-1", enabled=1, expected=0):
        self.tables["BOQ Header"][name] = {
            "name": name,
            "project": project,
            "physical_unit_roster_enabled": enabled,
            "expected_physical_unit_count": expected,
        }

    def add_role(self, user, *roles):
        self.roles_by_user.setdefault(user, []).extend(roles)
        for role in roles:
            self.tables["Has Role"][f"{user}-{role}"] = {
                "parent": user,
                "parenttype": "User",
                "role": role,
            }

    def allow_parent(self, user, header, ptype="read"):
        self.parent_allowed[(user, header, ptype)] = True

    def add_unit(
        self,
        name,
        code,
        header="SA",
        project="PRJ-1",
        status="Active",
        title_en=None,
        actual_villa_no="",
        is_referenced=0,
    ):
        self.tables["Project Location"][name] = {
            "name": name,
            "project": project,
            "boq_header": header,
            "location_code": code,
            "normalized_location_code": rules.normalize_location_code(code),
            "actual_villa_no": actual_villa_no,
            "plot_no": "",
            "zone": "",
            "title_en": title_en or code,
            "title_ar": title_en or code,
            "status": status,
            "effective_from": "",
            "effective_to": "",
            "is_referenced": is_referenced,
        }

    def add_location_permission(self, user, *names):
        for name in names:
            self.tables["User Permission"][f"{user}-{name}"] = {
                "user": user,
                "allow": "Project Location",
                "for_value": name,
                "applicable_for": None,
            }


class _DB:
    def __init__(self, env: Env):
        self.env = env

    def get_value(self, doctype, name, fields="name", as_dict=False, **kwargs):
        tables = self.env.tables if kwargs.get("for_update") else self.env.read_tables()
        if isinstance(name, dict):
            rows = [r for r in tables.get(doctype, {}).values() if _match(r, name)]
        else:
            row = tables.get(doctype, {}).get(name)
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
        tables = self.env.read_tables()
        if isinstance(filters, dict):
            return any(_match(row, filters) for row in tables.get(doctype, {}).values())
        return filters in tables.get(doctype, {})

    def count(self, doctype, filters=None):
        return sum(1 for row in self.env.read_tables().get(doctype, {}).values() if _match(row, filters))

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
        rows = self.env.tables.get(doctype) or {}
        return any(field in row for row in rows.values())

    def escape(self, value):
        return "'" + str(value).replace("'", "''") + "'"

    def sql(self, query, values=(), as_dict=False, **kwargs):
        q = " ".join(str(query).split())
        env = self.env
        params = values if isinstance(values, tuple | list) else (values,)
        # Locking reads always observe live (committed) rows, matching MariaDB
        # REPEATABLE READ semantics used by the stale-read simulations.
        if "information_schema.TABLE_CONSTRAINTS" in q:
            return [{"CONSTRAINT_NAME": "uniq"}] if env.unique_index else []
        if "FROM `tabUser Permission`" in q:
            rows = [
                copy.deepcopy(row)
                for row in env.tables.get("User Permission", {}).values()
                if row.get("user") == params[0] and row.get("allow") == params[1]
            ]
            return rows
        if "FROM `tabSingles`" in q:
            if params and tuple(params[:2]) == ("Construction Settings", "enable_project_locations"):
                return [{"value": env.flags.get("enable_project_locations", 0)}]
            return []
        if "FROM `tabProgress Measurement Line`" in q or "FROM `tabIPC Measurement Snapshot`" in q:
            if "`project_location` = %s" in q:
                return []
            return [{"found": 1}] if params and params[0] in env.history_headers else []
        if "FROM `tabProject` WHERE `name` = %s" in q:
            row = env.tables["Project"].get(params[0])
            if not row:
                return []
            return [
                {
                    "name": row["name"],
                    "company": row.get("company"),
                    "cost_center": row.get("cost_center"),
                }
            ]
        if "FROM `tabProject Location`" in q:
            if env.fail_lock:
                raise _runtime.frappe.QueryTimeoutError("locked")
            if q.startswith("SELECT COUNT(*) AS total"):
                total = sum(
                    1
                    for row in env.tables["Project Location"].values()
                    if row.get("project") == params[0] and row.get("boq_header") == params[1]
                )
                return [{"total": total}]
            if "`boq_header` = %s AND `name` IN (" in q:
                allowed = set(params[2:])
                rows = [
                    {"name": row["name"]}
                    for row in env.tables["Project Location"].values()
                    if row.get("project") == params[0]
                    and row.get("boq_header") == params[1]
                    and row.get("name") in allowed
                ]
                return sorted(rows, key=lambda row: row["name"])
            if "WHERE l.`name` IN (" in q:
                names = set(params)
                counts: dict[tuple, int] = {}
                for row in env.read_tables()["Project Location"].values():
                    if row.get("name") in names and row.get("boq_header"):
                        key = (row.get("project"), row.get("boq_header"))
                        counts[key] = counts.get(key, 0) + 1
                return [
                    {"project": project, "header": header, "assigned": count}
                    for (project, header), count in sorted(counts.items(), key=lambda item: str(item[0]))
                ]
            if "WHERE `name` = %s" in q:
                row = env.tables["Project Location"].get(params[0])
                return [copy.deepcopy(row)] if row else []
            if "`is_referenced` = 1" in q:
                rows = [
                    r
                    for r in env.tables["Project Location"].values()
                    if r.get("project") == params[0]
                    and r.get("boq_header") == params[1]
                    and int(r.get("is_referenced") or 0) == 1
                ]
                return [copy.deepcopy(rows[0])] if rows else []
            if "WHERE `project` = %s" in q:
                rows = sorted(
                    (r for r in env.tables["Project Location"].values() if r.get("project") == params[0]),
                    key=lambda r: r["name"],
                )
                return [copy.deepcopy(r) for r in rows]
        if "FROM `tabBOQ Header` WHERE `name` = %s" in q:
            row = env.tables["BOQ Header"].get(params[0])
            return [copy.deepcopy(row)] if row else []
        if "FROM `tabLocation Measurement Policy`" in q:
            rows = [
                row
                for row in env.tables.get("Location Measurement Policy", {}).values()
                if row.get("boq_header") == params[0]
            ]
            rows.sort(key=lambda row: str(row.get("name") or ""))
            return copy.deepcopy(rows)
        if "FROM `tabLocation Plan Standard`" in q or "FROM `tabLocation Unit Exception`" in q:
            return []
        raise AssertionError(f"unhandled SQL: {q}")


class _Runtime:
    def __init__(self, env: Env):
        self.env = env
        self.frappe = self._build_frappe()

    def _build_frappe(self):
        env = self.env
        frappe = types.ModuleType("frappe")
        frappe.session = types.SimpleNamespace(user=env.user)
        frappe.local = env.local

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
        frappe.db = _DB(env)
        frappe.cache = lambda: env.cache
        frappe.get_roles = lambda user=None: list(env.roles_by_user.get(user or env.session.user, []))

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
                copy.deepcopy(r) for r in env.read_tables().get(doctype, {}).values() if _match(r, filters)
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
            if limit_page_length == 0:
                return rows
            return rows[start:]

        frappe.get_all = get_all
        frappe.get_list = get_all

        def get_doc(arg, name=None, for_update=False, **kwargs):
            if isinstance(arg, dict):
                return _FakeDoc(env, arg)
            tables = env.tables if for_update else env.read_tables()
            row = tables.get(arg, {}).get(name)
            if row is None:
                raise DoesNotExistError(f"{arg} {name}")
            return _FakeDoc(env, copy.deepcopy(row), existing_name=name)

        frappe.get_doc = get_doc
        frappe.utils = types.SimpleNamespace(
            nowdate=lambda: "2026-12-14",
            now_datetime=lambda: "2026-12-14 09:00:00",
            cint=lambda value: int(value or 0),
        )
        return frappe


_runtime = None


@contextlib.contextmanager
def _runtime_context():
    """Load the real access/service modules against a fake framework surface."""
    global _runtime
    env = Env()
    runtime = _Runtime(env)
    frappe = runtime.frappe

    construction = types.ModuleType("construction")
    construction.__path__ = []
    services = types.ModuleType("construction.services")
    services.__path__ = []
    overrides = types.ModuleType("construction.overrides")
    overrides.__path__ = []
    boq_permissions = types.ModuleType("construction.overrides.boq_permissions")
    boq_permissions.has_boq_parent_permission = lambda doc, ptype, user=None, **kwargs: (
        env.parent_allowed.get((user, doc.get("boq_header"), ptype), False)
    )
    boq_permissions.boq_parent_query_conditions = lambda user, doctype=None: env.query_condition
    feature_flags = types.ModuleType("construction.services.feature_flags")
    feature_flags.is_enabled = lambda name: bool(env.flags.get(name, 0))
    boq_transactions = types.ModuleType("construction.services.boq_transactions")

    def current_boq_sql(query, values, **kwargs):
        env.lock_log.append((query, values))
        return frappe.db.sql(query, values, **kwargs)

    boq_transactions.current_boq_sql = current_boq_sql
    utils_module = types.ModuleType("frappe.utils")
    utils_module.nowdate = lambda: "2026-12-14"
    utils_module.now_datetime = lambda: "2026-12-14 09:00:00"
    utils_module.cint = lambda value: int(value or 0)
    utils_module.flt = lambda value, precision=None: float(value or 0)
    frappe.utils = utils_module

    modules = {
        "frappe": frappe,
        "frappe.utils": utils_module,
        "construction": construction,
        "construction.services": services,
        "construction.services.project_location_rules": rules,
        "construction.services.feature_flags": feature_flags,
        "construction.services.boq_transactions": boq_transactions,
        "construction.overrides": overrides,
        "construction.overrides.boq_permissions": boq_permissions,
    }
    for name, module in modules.items():
        sys.modules[name] = module
    try:
        access = _load_module("fd21_location_access_under_test", ACCESS_PATH)
        sys.modules["construction.services.project_location_access"] = access
        services.project_location_access = access
        service = _load_module("fd21_location_service_under_test", SERVICE_PATH)
        services.project_locations = service
        _runtime = runtime
        yield env, access, service
    finally:
        _runtime = None
        for name in _STUB_NAMES:
            sys.modules.pop(name, None)


def _seed_project(env, headers=("SA",), expected=None):
    env.add_project()
    for index, header in enumerate(headers):
        env.add_header(header, expected=(expected or {}).get(header, 0))
    env.add_role("pm@example.test", "Project Manager")
    for header in headers:
        env.allow_parent("pm@example.test", header, "read")
        env.allow_parent("pm@example.test", header, "write")


# ---------------------------------------------------------------------------
# Pure rule vectors
# ---------------------------------------------------------------------------


def test_normalize_rejects_case_and_whitespace_variants():
    assert rules.normalize_location_code("  SA-025 ") == "sa-025"
    assert rules.normalize_location_code("sa-025") == rules.normalize_location_code("SA-025")
    with pytest.raises(rules.LocationRuleError):
        rules.clean_text("bad\x00code", field="Location Code")


def test_generator_counts_padding_and_independent_headers():
    sa = rules.build_generated_rows(
        project="PRJ", boq_header="SA", prefix="SA", start_number=1, end_number=72
    )
    ta = rules.build_generated_rows(project="PRJ", boq_header="TA", prefix="TA", start_number=1, end_number=9)
    tb = rules.build_generated_rows(
        project="PRJ", boq_header="TB", prefix="TB", start_number=1, end_number=10
    )
    assert len(sa["rows"]) == 72
    assert len(ta["rows"]) == 9
    assert len(tb["rows"]) == 10
    assert sa["rows"][0]["location_code"] == "SA-001"
    assert sa["rows"][-1]["location_code"] == "SA-072"
    assert {row["boq_header"] for row in sa["rows"]} == {"SA"}
    assert len({row["normalized_location_code"] for row in sa["rows"]}) == 72


def test_duplicate_input_codes_are_rejected_in_one_batch():
    first = rules.canonical_row({"location_code": "SA-001", "boq_header": "SA"})
    second = rules.canonical_row({"location_code": " sa-001 ", "boq_header": "TA"})
    result = rules.classify_rows([first, second], [])
    assert result["additions"] == [first]
    assert result["conflicts"][0]["reason"] == "duplicate_input"


def test_import_parser_rejects_unknown_columns_and_bad_rows():
    good = "location_code,boq_header,actual_villa_no\nSA-001,SA,1\n"
    rows = rules.parse_import_content(good, "csv")
    assert rows[0]["location_code"] == "SA-001"
    with pytest.raises(rules.LocationRuleError):
        rules.canonical_row({"location_code": "SA-001", "unexpected": "x"})
    with pytest.raises(rules.LocationRuleError):
        rules.canonical_row({"location_code": "SA-001", "status": "Inactive"})
    with pytest.raises(rules.LocationRuleError):
        rules.parse_import_content("[]", "json")


def test_database_dates_classify_as_unchanged():
    from datetime import date

    input_row = rules.canonical_row(
        {
            "location_code": "SA-001",
            "boq_header": "SA",
            "effective_from": "2026-01-01",
            "effective_to": "2026-12-31",
        }
    )
    existing = [
        {
            **input_row,
            "name": "PLOC-1",
            "is_referenced": 0,
            "effective_from": date(2026, 1, 1),
            "effective_to": date(2026, 12, 31),
        }
    ]
    result = rules.classify_rows([input_row], existing)
    assert result["conflicts"] == []
    assert result["unchanged"][0]["name"] == "PLOC-1"
    assert rules.base_roster_digest(existing)


def test_fingerprint_changes_with_roster_and_settings():
    row = {
        "boq_header": "SA",
        "location_code": "SA-001",
        "normalized_location_code": "sa-001",
        "status": "Active",
        "title_en": "SA-001",
        "title_ar": "SA-001",
    }
    base = [dict(row, name="PLOC-1", is_referenced=0)]
    first = rules.roster_fingerprint(
        project="P", operation="generate", settings={"site_flag": True}, base_roster=base, input_rows=[row]
    )
    second = rules.roster_fingerprint(
        project="P", operation="generate", settings={"site_flag": False}, base_roster=base, input_rows=[row]
    )
    assert first != second


def test_lock_plan_order_and_header_sorting():
    plan = rules.plan_lock_order("PRJ", ["TB", "SA", "TA"])
    assert [item[0] for item in plan] == ["Project", "Project Location", "BOQ Header"]
    assert plan[2][1] == ["SA", "TA", "TB"]


def test_operating_state_matrix():
    assert rules.resolve_operating_state(site_flag=True, header_switch=True, history=False) == "enabled"
    assert rules.resolve_operating_state(site_flag=False, header_switch=False, history=False) == "disabled"
    assert rules.resolve_operating_state(site_flag=False, header_switch=True, history=True) == "suspended"
    assert (
        rules.resolve_operating_state(site_flag=True, header_switch=True, history=True, policy_withdrawn=True)
        == "suspended"
    )
    assert (
        rules.resolve_operating_state(site_flag=True, header_switch=True, history=False, history_error=True)
        == "unknown"
    )


def test_access_decision_full_header_requires_no_partial_assignment():
    allowed, full, reason = rules.resolve_access_decision(
        roles={"QS Engineer"},
        ptype="read",
        parent_allowed=True,
        location_permission_present=True,
        visible_count=20,
    )
    assert not allowed and reason == "location_scope_conflict"
    allowed, full, reason = rules.resolve_access_decision(
        roles={"Site Engineer"},
        ptype="read",
        parent_allowed=True,
        location_permission_present=True,
        visible_count=0,
    )
    assert not allowed and reason == "empty_assignment"
    allowed, full, reason = rules.resolve_access_decision(
        roles={"Project Manager"},
        ptype="write",
        parent_allowed=True,
        location_permission_present=False,
        visible_count=0,
    )
    assert allowed and full and reason == "full_header"


# ---------------------------------------------------------------------------
# F2 plan document native visibility hooks
# ---------------------------------------------------------------------------


def test_plan_and_exception_documents_require_full_header_visibility():
    with _runtime_context() as (env, access, _service):
        _seed_project(env, headers=("SA",))
        env.add_unit("PLOC-1", "SA-001")
        env.add_unit("PLOC-2", "SA-002")
        env.add_role("site@example.test", "Site Engineer")
        env.add_role("pm@example.test", "Project Manager")
        env.allow_parent("site@example.test", "SA", "read")
        env.allow_parent("pm@example.test", "SA", "read")
        env.add_location_permission("site@example.test", "PLOC-1")
        env.tables.setdefault("Location Plan Standard", {})["LPS-1"] = {
            "name": "LPS-1",
            "project": "PRJ-1",
            "boq_header": "SA",
        }
        env.tables.setdefault("Location Plan Standard Unit", {})["LPSU-1"] = {
            "name": "LPSU-1",
            "parent": "LPS-1",
            "parenttype": "Location Plan Standard",
            "project_location": "PLOC-1",
        }

        class _PlanDoc:
            def __init__(self, doctype, **data):
                self.doctype = doctype
                self._data = data

            def get(self, key, default=None):
                return self._data.get(key, default)

            def is_new(self):
                return not bool(self._data.get("name"))

        standard = _PlanDoc("Location Plan Standard", name="LPS-1", project="PRJ-1", boq_header="SA")
        child = _PlanDoc("Location Plan Standard Unit", parent="LPS-1", parenttype="Location Plan Standard")
        access.clear_request_cache()
        assert access.plan_document_has_permission(standard, "read", "pm@example.test") is True
        assert access.plan_document_has_permission(child, "read", "pm@example.test") is True
        assert access.plan_document_has_permission(standard, "read", "site@example.test") is False
        assert access.plan_document_has_permission(child, "read", "site@example.test") is False
        assert access.plan_document_query_conditions("site@example.test", "Location Plan Standard") == "1=0"
        site_child_condition = access.plan_document_query_conditions(
            "site@example.test", "Location Plan Standard Unit"
        )
        assert site_child_condition == "1=0"
        pm_condition = access.plan_document_query_conditions("pm@example.test", "Location Plan Standard")
        assert "`tabLocation Plan Standard`.`boq_header` IN ('SA')" in pm_condition
        pm_child_condition = access.plan_document_query_conditions(
            "pm@example.test", "Location Plan Standard Unit"
        )
        assert "`tabLocation Plan Standard Unit`.`parent` IN (SELECT" in pm_child_condition
        # Missing/unresolved parent scope fails closed.
        orphan = _PlanDoc("Location Unit Exception Line", parent="", parenttype="Location Unit Exception")
        assert access.plan_document_has_permission(orphan, "read", "pm@example.test") is False


# ---------------------------------------------------------------------------
# Service production paths
# ---------------------------------------------------------------------------


def test_preview_writes_nothing_and_second_preview_is_idempotent():
    with _runtime_context() as (env, _access, service):
        _seed_project(env, expected={"SA": 72})
        first = service.preview_generate_locations(
            project="PRJ-1", boq_header="SA", prefix="SA", start_number=1, end_number=72
        )
        assert first["counts"] == {
            "requested": 72,
            "to_create": 72,
            "unchanged": 0,
            "conflicts": 0,
        }
        assert env.tables["Project Location"] == {}
        second = service.preview_generate_locations(
            project="PRJ-1", boq_header="SA", prefix="SA", start_number=1, end_number=72
        )
        assert second["counts"]["to_create"] == 72
        assert len(second["preview_token"]) == 64


def test_commit_creates_exactly_once_and_retry_returns_zero():
    with _runtime_context() as (env, _access, service):
        _seed_project(env, expected={"SA": 72})
        preview = service.preview_generate_locations(
            project="PRJ-1", boq_header="SA", prefix="SA", start_number=1, end_number=72
        )
        first = service.commit_preview(preview["preview_token"])
        assert first["created"] == 72
        assert len(env.tables["Project Location"]) == 72
        ids = sorted(env.tables["Project Location"])
        retry = service.commit_preview(preview["preview_token"])
        assert retry["created"] == 0 and retry["already_applied"] is True
        assert sorted(env.tables["Project Location"]) == ids
        again = service.preview_generate_locations(
            project="PRJ-1", boq_header="SA", prefix="SA", start_number=1, end_number=72
        )
        assert again["counts"]["to_create"] == 0
        assert again["counts"]["unchanged"] == 72


def test_stale_preview_is_refused_after_roster_change():
    with _runtime_context() as (env, _access, service):
        _seed_project(env, expected={"SA": 72})
        preview = service.preview_generate_locations(
            project="PRJ-1", boq_header="SA", prefix="SA", start_number=1, end_number=72
        )
        env.add_unit("PLOC-999", "SA-999")
        with pytest.raises(_framework_error()):
            service.commit_preview(preview["preview_token"])
        assert len(env.tables["Project Location"]) == 1
        assert "SA-999" in {row["location_code"] for row in env.tables["Project Location"].values()}


def test_mid_batch_failure_rolls_back_every_row():
    with _runtime_context() as (env, _access, service):
        _seed_project(env, expected={"SA": 72})
        env.fail_insert_on = "SA-030"
        preview = service.preview_generate_locations(
            project="PRJ-1", boq_header="SA", prefix="SA", start_number=1, end_number=72
        )
        with pytest.raises(RuntimeError):
            service.commit_preview(preview["preview_token"])
        assert env.tables["Project Location"] == {}
        assert all(name not in env.tables["Project Location"] for name in env.inserted)


def test_commit_locks_project_then_locations_then_sorted_headers():
    with _runtime_context() as (env, _access, service):
        _seed_project(env, expected={"SA": 1})
        preview = service.preview_generate_locations(
            project="PRJ-1", boq_header="SA", prefix="SA", start_number=1, end_number=1
        )
        service.commit_preview(preview["preview_token"])
        queries = [query for query, _values in env.lock_log]
        project_at = next(i for i, q in enumerate(queries) if "FROM `tabProject`" in q)
        locations_at = next(i for i, q in enumerate(queries) if "FROM `tabProject Location`" in q)
        header_at = next(i for i, q in enumerate(queries) if "FROM `tabBOQ Header`" in q)
        flag_at = next(i for i, q in enumerate(queries) if "FROM `tabSingles`" in q)
        assert project_at < flag_at < locations_at < header_at
        # Roster batches may share the settings read lock, but a flag change must wait.
        for query in queries:
            if "FROM `tabSingles`" in query:
                assert "LOCK IN SHARE MODE" in query
            else:
                assert "FOR UPDATE" in query


def test_roster_insert_and_deactivation_guards_are_scoped():
    with _runtime_context() as (_env, _access, service):
        assert not service.is_governed_roster_insert("PRJ-1", "SA")
        with service.governed_roster_insert("PRJ-1", ["SA"]):
            assert service.is_governed_roster_insert("PRJ-1", "SA")
            assert not service.is_governed_roster_insert("PRJ-1", "TA")
            assert not service.is_governed_roster_insert("PRJ-2", "SA")
        assert not service.is_governed_roster_insert("PRJ-1", "SA")
        assert not service.is_governed_deactivation()
        with service.governed_deactivation():
            assert service.is_governed_deactivation()
        assert not service.is_governed_deactivation()


def test_locked_state_recheck_sees_current_switch_after_snapshot():
    with _runtime_context() as (env, _access, service):
        _seed_project(env)
        env.add_role("pm@example.test", "Project Manager")
        env.allow_parent("pm@example.test", "SA", "write")
        env.capture_snapshot()
        # A concurrent committed switch-off is hidden from plain reads but a
        # locking recheck must see it and block new location work.
        env.tables["BOQ Header"]["SA"]["physical_unit_roster_enabled"] = 0
        ordinary = service.resolve_location_operating_state("PRJ-1", "SA")
        assert ordinary["state"] == "enabled"
        # The ordinary read is stale; the locking assertion uses the live row.
        with pytest.raises(_framework_error(), match="not enabled|disabled"):
            service.assert_new_location_work_allowed("PRJ-1", "SA", locking=True)
        env.release_snapshot()


def test_stale_snapshot_harness_models_repeatable_read():
    """Guard the simulation itself: plain reads keep the old view, SQL does not."""
    with _runtime_context() as (env, _access, service):
        _seed_project(env)
        env.capture_snapshot()
        env.add_unit("PLOC-999", "SA-999")
        assert service.load_base_roster("PRJ-1") == []
        assert any(row.get("location_code") == "SA-999" for row in service._lock_roster_rows("PRJ-1"))


def test_commit_refuses_roster_change_hidden_by_repeatable_read_snapshot():
    """A concurrent committed roster change must be read through the locks.

    The plain snapshot is captured before another transaction's commit, so the
    pre-fix code compared the stale snapshot with itself, saw an unchanged
    digest and inserted a duplicate batch.
    """
    with _runtime_context() as (env, _access, service):
        _seed_project(env, expected={"SA": 72})
        preview = service.preview_generate_locations(
            project="PRJ-1", boq_header="SA", prefix="SA", start_number=1, end_number=72
        )
        env.capture_snapshot()
        env.add_unit("PLOC-999", "SA-999")
        with pytest.raises(_framework_error()):
            service.commit_preview(preview["preview_token"])
        assert "PLOC-999" in env.tables["Project Location"]
        assert len(env.tables["Project Location"]) == 1


def test_commit_refuses_authority_change_hidden_by_snapshot():
    """Authority is re-read under the locks; a new partial assignment denies.

    The pre-lock ordinary read uses the old snapshot (no assignment, full
    header). The post-lock locking read sees the partial assignment and the
    confirmation is refused instead of proceeding with full-header authority.
    """
    with _runtime_context() as (env, _access, service):
        _seed_project(env, expected={"SA": 72})
        preview = service.preview_generate_locations(
            project="PRJ-1", boq_header="SA", prefix="SA", start_number=1, end_number=72
        )
        env.capture_snapshot()
        env.add_location_permission("pm@example.test", "PLOC-999")
        with pytest.raises(_runtime.frappe.PermissionError):
            service.commit_preview(preview["preview_token"])
        assert not env.inserted


def test_commit_rechecks_settings_before_already_applied_retry():
    """A changed expected count must refuse the retry, not report a no-op.

    The roster digest is unchanged in the stale snapshot, so the pre-fix
    already-applied branch returned zero before comparing the settings
    fingerprint.
    """
    with _runtime_context() as (env, _access, service):
        _seed_project(env, expected={"SA": 72})
        preview = service.preview_generate_locations(
            project="PRJ-1", boq_header="SA", prefix="SA", start_number=1, end_number=72
        )
        assert service.commit_preview(preview["preview_token"])["created"] == 72
        env.capture_snapshot()
        env.tables["BOQ Header"]["SA"]["expected_physical_unit_count"] = 73
        with pytest.raises(_framework_error()):
            service.commit_preview(preview["preview_token"])
        assert len(env.tables["Project Location"]) == 72


def test_identity_correction_reads_current_reference_status_under_lock():
    """A concurrent reference commit must block identity correction.

    The pre-fix pre-lock ordinary read returned the stale ``is_referenced=0``.
    """
    with _runtime_context() as (env, _access, service):
        _seed_project(env)
        env.add_unit("PLOC-1", "SA-001")
        env.capture_snapshot()
        env.tables["Project Location"]["PLOC-1"]["is_referenced"] = 1
        with pytest.raises(_framework_error()):
            service.correct_unused_location("PLOC-1", location_code="SA-900", reason="typo")
        assert env.tables["Project Location"]["PLOC-1"]["location_code"] == "SA-001"


def test_label_edit_refuses_authority_change_hidden_by_snapshot():
    with _runtime_context() as (env, _access, service):
        _seed_project(env)
        env.add_unit("PLOC-1", "SA-001")
        env.capture_snapshot()
        env.add_location_permission("pm@example.test", "PLOC-1")
        with pytest.raises(_runtime.frappe.PermissionError):
            service.update_location_labels("PLOC-1", title_en="Mine", reason="owner label")
        assert env.tables["Project Location"]["PLOC-1"]["title_en"] == "SA-001"


def test_label_edit_uses_current_locked_row_not_the_old_snapshot():
    with _runtime_context() as (env, _access, service):
        _seed_project(env)
        env.add_unit("PLOC-1", "SA-001", title_en="Original")
        env.capture_snapshot()
        env.tables["Project Location"]["PLOC-1"]["title_en"] = "Concurrent"
        result = service.update_location_labels("PLOC-1", title_en="Mine", reason="owner label")
        assert result["changes"]["title_en"] == {"old": "Concurrent", "new": "Mine"}
        assert env.tables["Project Location"]["PLOC-1"]["title_en"] == "Mine"


def test_two_previews_of_same_roster_only_one_batch_applies():
    with _runtime_context() as (env, _access, service):
        _seed_project(env, expected={"SA": 72})
        args = dict(project="PRJ-1", boq_header="SA", prefix="SA", start_number=1, end_number=72)
        first = service.preview_generate_locations(**args)
        second = service.preview_generate_locations(**args)
        assert service.commit_preview(first["preview_token"])["created"] == 72
        retry = service.commit_preview(second["preview_token"])
        assert retry["created"] == 0 and retry["already_applied"] is True
        assert len(env.tables["Project Location"]) == 72
        assert len({row["location_code"] for row in env.tables["Project Location"].values()}) == 72


def test_expected_count_mismatch_blocks_confirmation():
    with _runtime_context() as (env, _access, service):
        _seed_project(env, expected={"SA": 73})
        preview = service.preview_generate_locations(
            project="PRJ-1", boq_header="SA", prefix="SA", start_number=1, end_number=72
        )
        assert preview["counts"]["conflicts"] == 1
        assert preview["conflicts"][0]["reason"] == "expected_count_mismatch"


def test_import_detects_cross_header_case_and_whitespace_duplicates_in_one_project():
    with _runtime_context() as (env, _access, service):
        _seed_project(env, headers=("SA", "TA"))
        env.add_unit("PLOC-100", " sa-001 ", header="SA")
        preview = service.preview_import_locations(
            project="PRJ-1",
            default_boq_header="TA",
            file_format="csv",
            content="location_code,boq_header\nSA-001,TA\nSA-002,TA\n",
        )
        reasons = {conflict["reason"] for conflict in preview["conflicts"]}
        assert "code_in_other_header" in reasons
        assert preview["counts"]["to_create"] == 1


def test_import_rejects_a_header_from_another_project_as_a_row_conflict():
    with _runtime_context() as (env, _access, service):
        _seed_project(env)
        preview = service.preview_import_locations(
            project="PRJ-1",
            default_boq_header="SA",
            file_format="json",
            content=json.dumps([{"location_code": "SA-001", "boq_header": "BOQ-OTHER"}]),
        )
        assert preview["counts"]["to_create"] == 0
        assert preview["conflicts"][0]["reason"] == "wrong_project_or_header"


def test_import_never_reactivates_or_edits_existing_identity():
    with _runtime_context() as (env, _access, service):
        _seed_project(env, expected={"SA": 1})
        env.add_unit("PLOC-1", "SA-001", status="Inactive", title_en="Old label")
        preview = service.preview_import_locations(
            project="PRJ-1",
            default_boq_header="SA",
            file_format="json",
            content=json.dumps([{"location_code": "SA-001", "title_en": "New label"}]),
        )
        assert preview["counts"]["to_create"] == 0
        assert preview["conflicts"][0]["reason"] == "identity_mismatch"
        assert env.tables["Project Location"]["PLOC-1"]["status"] == "Inactive"
        assert env.tables["Project Location"]["PLOC-1"]["title_en"] == "Old label"


def test_label_update_keeps_identity_and_changes_only_labels():
    with _runtime_context() as (env, _access, service):
        _seed_project(env)
        env.add_unit("PLOC-1", "SA-001")
        result = service.update_location_labels(
            "PLOC-1", title_ar="فيلا 101", actual_villa_no="101", reason="owner label"
        )
        assert result["updated"] is True
        row = env.tables["Project Location"]["PLOC-1"]
        assert row["name"] == "PLOC-1"
        assert row["location_code"] == "SA-001"
        assert row["normalized_location_code"] == "sa-001"
        assert row["title_ar"] == "فيلا 101"
        assert row["actual_villa_no"] == "101"


def test_referenced_unit_cannot_change_identity_and_deactivation_preserves_history():
    with _runtime_context() as (env, _access, service):
        _seed_project(env)
        env.add_unit("PLOC-1", "SA-001")
        service.mark_location_referenced("PLOC-1", reason="accepted work")
        assert env.tables["Project Location"]["PLOC-1"]["is_referenced"] == 1
        with pytest.raises(_framework_error()):
            service.correct_unused_location("PLOC-1", location_code="SA-900", reason="fix")
        result = service.deactivate_project_location("PLOC-1", reason="completed")
        assert result["status"] == "Inactive"
        assert env.tables["Project Location"]["PLOC-1"]["status"] == "Inactive"
        assert env.tables["Project Location"]["PLOC-1"]["is_referenced"] == 1
        assert any(row["action"] == "Referenced" for row in env.tables["Project Location Audit"].values())


def _framework_error():
    global _runtime
    return _runtime.frappe.ValidationError


def test_wrong_model_and_inactive_unit_are_rejected():
    with _runtime_context() as (env, _access, service):
        _seed_project(env, headers=("SA", "TA"))
        env.add_unit("PLOC-1", "SA-001", header="SA")
        env.add_unit("PLOC-2", "TA-001", header="TA", status="Inactive")
        with pytest.raises(_framework_error()):
            service.assert_unit_matches_header("PLOC-2", "SA")
        with pytest.raises(_framework_error()):
            service.assert_unit_matches_header("PLOC-2", "TA")


def test_suspension_blocks_new_location_work_and_aggregate_fallback():
    with _runtime_context() as (env, _access, service):
        _seed_project(env)
        env.add_unit("PLOC-1", "SA-001", is_referenced=1)
        env.flags["enable_project_locations"] = 0
        state = service.resolve_location_operating_state("PRJ-1", "SA")
        assert state["state"] == "suspended"
        with pytest.raises(_framework_error()):
            service.assert_new_location_work_allowed("PRJ-1", "SA")
        with pytest.raises(_framework_error()):
            service.assert_aggregate_fallback_allowed("PRJ-1", "SA", "ITEM-1", None)
        env.flags["enable_project_locations"] = 1
        env.tables["BOQ Header"]["SA"]["physical_unit_roster_enabled"] = 0
        assert service.resolve_location_operating_state("PRJ-1", "SA")["state"] == "suspended"


def test_legacy_header_without_history_is_disabled_and_untouched():
    with _runtime_context() as (env, _access, service):
        _seed_project(env)
        env.flags["enable_project_locations"] = 0
        state = service.resolve_location_operating_state("PRJ-1", "SA")
        assert state["state"] == "disabled"
        assert service.assert_aggregate_fallback_allowed("PRJ-1", "SA")["state"] == "disabled"


def test_draft_only_policy_does_not_mark_governed_history_withdrawn():
    with _runtime_context() as (env, _access, service):
        _seed_project(env)
        # Approved F2 plan/unit history exists independently of the first
        # policy proposal (e.g. approved Location Plan Standard or accepted
        # per-unit opening/measurement evidence).
        env.add_unit("PLOC-1", "SA-001", is_referenced=1)
        env.tables["Location Measurement Policy"]["LMP-1"] = {
            "name": "LMP-1",
            "boq_header": "SA",
            "status": "Draft",
        }
        state = service.resolve_location_operating_state("PRJ-1", "SA")
        assert state["state"] == "enabled"
        assert state["policy_withdrawn"] is False
        assert service.assert_new_location_work_allowed("PRJ-1", "SA")["state"] == "enabled"
        locked = service.resolve_location_operating_state("PRJ-1", "SA", locking=True)
        assert locked["state"] == "enabled"
        assert locked["policy_withdrawn"] is False
        assert service.assert_new_location_work_allowed("PRJ-1", "SA", locking=True)["state"] == "enabled"

        env.tables["Location Measurement Policy"]["LMP-1"]["status"] = "Active"
        assert service.resolve_location_operating_state("PRJ-1", "SA")["state"] == "enabled"

        # Approved policy withdrawn (Superseded with no Active) suspends new work.
        env.tables["Location Measurement Policy"]["LMP-1"]["status"] = "Superseded"
        for locking in (False, True):
            state = service.resolve_location_operating_state("PRJ-1", "SA", locking=locking)
            assert state["state"] == "suspended"
            assert state["policy_withdrawn"] is True
            with pytest.raises(_framework_error()):
                service.assert_new_location_work_allowed("PRJ-1", "SA", locking=locking)

        # Adding a replacement Draft proposal does not un-suspend until approved.
        env.tables["Location Measurement Policy"]["LMP-2"] = {
            "name": "LMP-2",
            "boq_header": "SA",
            "status": "Draft",
        }
        for locking in (False, True):
            state = service.resolve_location_operating_state("PRJ-1", "SA", locking=locking)
            assert state["state"] == "suspended"
            assert state["policy_withdrawn"] is True


# ---------------------------------------------------------------------------
# Access resolver vectors (hidden villas, full-header roles)
# ---------------------------------------------------------------------------


def test_restricted_site_engineer_sees_only_assigned_units():
    with _runtime_context() as (env, access, _service):
        _seed_project(env, headers=("SA", "TA", "TB"))
        for index in range(72):
            env.add_unit(f"PLOC-SA-{index}", f"SA-{index + 1:03d}", header="SA")
        for index in range(9):
            env.add_unit(f"PLOC-TA-{index}", f"TA-{index + 1:03d}", header="TA")
        for index in range(10):
            env.add_unit(f"PLOC-TB-{index}", f"TB-{index + 1:03d}", header="TB")
        env.add_role("site-a@example.test", "Site Engineer")
        env.add_role("site-b@example.test", "Site Engineer")
        env.add_role("qs@example.test", "QS Engineer")
        for header in ("SA", "TA", "TB"):
            env.allow_parent("site-a@example.test", header, "read")
            env.allow_parent("site-b@example.test", header, "read")
            env.allow_parent("qs@example.test", header, "read")
        env.add_location_permission("site-a@example.test", *[f"PLOC-SA-{i}" for i in range(20)])
        env.add_location_permission("site-b@example.test", *[f"PLOC-SA-{i}" for i in range(52)])
        context = access.resolve_location_access("PRJ-1", "SA", "read", "site-a@example.test")
        assert context["allowed"] and not context["full_header"]
        assert len(context["visible_names"]) == 20
        hidden = env.tables["Project Location"]["PLOC-SA-50"]
        assert not access.has_permission(
            types.SimpleNamespace(doctype="Project Location", **hidden, get=hidden.get, is_new=lambda: False),
            "read",
            "site-a@example.test",
        )
        site_b = access.resolve_location_access("PRJ-1", "SA", "read", "site-b@example.test")
        assert site_b["allowed"] and len(site_b["visible_names"]) == 52
        qs = access.resolve_location_access("PRJ-1", "SA", "read", "qs@example.test")
        assert qs["allowed"] and qs["full_header"]
        pm = access.resolve_location_access("PRJ-1", "SA", "read", "pm@example.test")
        assert pm["allowed"] and pm["full_header"]
        assert len(env.tables["Project Location"]) == 91


def test_full_header_role_with_location_permission_fails_closed():
    with _runtime_context() as (env, access, _service):
        _seed_project(env)
        for index in range(3):
            env.add_unit(f"PLOC-{index}", f"SA-{index + 1:03d}", header="SA")
        env.add_role("qs@example.test", "QS Engineer")
        env.allow_parent("qs@example.test", "SA", "read")
        env.add_location_permission("qs@example.test", "PLOC-0")
        context = access.resolve_location_access("PRJ-1", "SA", "read", "qs@example.test")
        assert not context["allowed"] and context["reason"] == "location_scope_conflict"


def test_site_engineer_zero_assignments_fails_closed():
    with _runtime_context() as (env, access, _service):
        _seed_project(env)
        env.add_unit("PLOC-1", "SA-001")
        env.add_role("site@example.test", "Site Engineer")
        env.allow_parent("site@example.test", "SA", "read")
        context = access.resolve_location_access("PRJ-1", "SA", "read", "site@example.test")
        assert not context["allowed"] and context["reason"] == "unassigned_site"
        assert access.query_conditions("site@example.test", "Project Location") == "1=0"
        # Assign then remove the last grant: still fail closed, not unrestricted.
        env.add_location_permission("site@example.test", "PLOC-1")
        access.clear_request_cache()
        assert access.resolve_location_access("PRJ-1", "SA", "read", "site@example.test")["allowed"]
        del env.tables["User Permission"]["site@example.test-PLOC-1"]
        access.clear_request_cache()
        context = access.resolve_location_access("PRJ-1", "SA", "read", "site@example.test")
        assert not context["allowed"] and context["reason"] == "unassigned_site"
        assert access.query_conditions("site@example.test", "Project Location") == "1=0"


def test_whole_header_role_assigned_all_units_keeps_full_header():
    with _runtime_context() as (env, access, _service):
        _seed_project(env)
        for index in range(3):
            env.add_unit(f"PLOC-{index}", f"SA-{index + 1:03d}")
        env.add_role("qs@example.test", "QS Engineer")
        env.allow_parent("qs@example.test", "SA", "read")
        env.add_location_permission("qs@example.test", *[f"PLOC-{i}" for i in range(2)])
        access.clear_request_cache()
        partial = access.resolve_location_access("PRJ-1", "SA", "read", "qs@example.test")
        assert not partial["allowed"] and partial["reason"] == "location_scope_conflict"
        assert access.query_conditions("qs@example.test", "Project Location") == "1=0"
        env.add_location_permission("qs@example.test", "PLOC-2")
        access.clear_request_cache()
        covered = access.resolve_location_access("PRJ-1", "SA", "read", "qs@example.test")
        assert covered["allowed"] and covered["full_header"]
        assert covered["reason"] == "assigned_all_units"


def test_mixed_project_header_pair_is_denied_everywhere():
    with _runtime_context() as (env, access, _service):
        _seed_project(env)
        env.add_header("OTHER", project="PRJ-2")
        env.add_role("site@example.test", "Site Engineer")
        env.allow_parent("site@example.test", "SA", "read")
        env.add_location_permission("site@example.test", "PLOC-1")
        context = access.resolve_location_access("PRJ-1", "OTHER", "read", "site@example.test")
        assert not context["allowed"] and context["reason"] == "scope_mismatch"
        with pytest.raises(_runtime.frappe.PermissionError):
            access.assert_header_read("PRJ-1", "OTHER", "site@example.test")


def test_privileged_role_does_not_bypass_native_villa_scope():
    with _runtime_context() as (env, access, _service):
        _seed_project(env)
        for index in range(3):
            env.add_unit(f"PLOC-{index}", f"SA-{index + 1:03d}")
        env.add_role("sm@example.test", "System Manager")
        env.allow_parent("sm@example.test", "SA", "read")
        env.add_location_permission("sm@example.test", "PLOC-0")
        context = access.resolve_location_access("PRJ-1", "SA", "read", "sm@example.test")
        # System Manager is a whole-header role: partial assignments fail closed
        # rather than silently showing a subset because of the privileged role.
        assert not context["allowed"] and context["reason"] == "location_scope_conflict"
        assert access.query_conditions("sm@example.test", "Project Location") == "1=0"


def test_query_conditions_for_audit_stay_syntactically_valid():
    with _runtime_context() as (env, access, _service):
        _seed_project(env)
        env.add_unit("PLOC-1", "SA-001")
        env.add_role("qs@example.test", "QS Engineer")
        env.allow_parent("qs@example.test", "SA", "read")
        env.query_condition = ""
        assert access.query_conditions("qs@example.test", "Project Location") == ""
        # An empty predicate must not produce "WHERE )" for the audit table.
        assert access.query_conditions("qs@example.test", "Project Location Audit") == ""


def test_query_conditions_never_return_empty_for_restricted_user():
    with _runtime_context() as (env, access, _service):
        _seed_project(env)
        env.add_unit("PLOC-1", "SA-001")
        env.add_role("site@example.test", "Site Engineer")
        env.allow_parent("site@example.test", "SA", "read")
        env.add_location_permission("site@example.test", "PLOC-1")
        env.query_condition = ""
        condition = access.query_conditions("site@example.test", "Project Location")
        assert "PLOC-1" in condition
        audit_condition = access.query_conditions("site@example.test", "Project Location Audit")
        assert "PLOC-1" in audit_condition and "WHERE )" not in audit_condition


def test_query_conditions_restrict_restricted_users_and_allow_full_roles():
    with _runtime_context() as (env, access, _service):
        _seed_project(env)
        env.add_unit("PLOC-1", "SA-001")
        env.add_role("site@example.test", "Site Engineer")
        env.allow_parent("site@example.test", "SA", "read")
        env.add_location_permission("site@example.test", "PLOC-1")
        condition = access.query_conditions("site@example.test", "Project Location")
        assert "PLOC-1" in condition
        assert condition.startswith("(")
        env.add_role("qs@example.test", "QS Engineer")
        env.allow_parent("qs@example.test", "SA", "read")
        assert "name` IN" not in access.query_conditions("qs@example.test", "Project Location")


# ---------------------------------------------------------------------------
# Schema / hook / localization wiring
# ---------------------------------------------------------------------------


def test_schema_contract_for_project_location():
    schema = json.loads(
        (ROOT / "construction/construction/doctype/project_location/project_location.json").read_text()
    )
    fields = {field["fieldname"]: field for field in schema["fields"]}
    assert schema["autoname"] == "PLOC-.#####"
    assert schema["allow_rename"] == 0 and schema["track_changes"] == 1
    for name in ("project", "boq_header", "location_code", "title_en", "title_ar"):
        assert fields[name].get("reqd") == 1
    for name in ("project", "company", "cost_center", "boq_header"):
        assert fields[name].get("in_standard_filter", 0) == 0
    assert fields["company"]["read_only"] == 1 and fields["company"]["fetch_from"] == "project.company"
    assert fields["normalized_location_code"]["hidden"] == 1
    assert fields["normalized_location_code"]["read_only"] == 1
    assert fields["status"]["options"] == "Active\nInactive"
    controller = (ROOT / "construction/construction/doctype/project_location/project_location.py").read_text()
    assert "add_unique(" in controller
    service_source = (ROOT / "construction/services/project_locations.py").read_text()
    assert "uniq_project_location_normalized_code" in service_source
    # Direct writes must pass through the governed gates, not only native roles.
    for marker in (
        "is_governed_roster_insert",
        "is_governed_deactivation",
        "is_governed_identity_change",
        "FOR UPDATE",
    ):
        assert marker in controller
    for marker in ("governed_roster_insert", "governed_deactivation", "FOR UPDATE"):
        assert marker in service_source


def test_doctype_update_hooks_only_index_their_own_table():
    """``sync_all`` imports DocTypes alphabetically, in filename order.

    ``Project Location`` is imported before ``Project Location Audit``, so the
    parent controller must not touch the audit table: the audit index has to be
    installed from the audit controller once that table exists. This regression
    pins that ownership because the failed 2026-12-14 pilot migration proved a
    cross-table index here aborts the whole migration.
    """
    import ast

    for relative, doctype in (
        (
            "construction/construction/doctype/project_location/project_location.py",
            "Project Location",
        ),
        (
            "construction/construction/doctype/project_location_audit/project_location_audit.py",
            "Project Location Audit",
        ),
    ):
        tree = ast.parse((ROOT / relative).read_text())
        hooks = [
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "on_doctype_update"
        ]
        assert hooks, f"{doctype} must install its own indexes"
        referenced = {
            node.value
            for hook in hooks
            for node in ast.walk(hook)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        foreign = {"Project Location", "Project Location Audit"} - {doctype}
        assert not (referenced & foreign), f"{doctype} on_doctype_update touches {referenced & foreign}"


def test_rollout_flags_and_header_switches_exist():
    settings = json.loads(
        (
            ROOT / "construction/construction/doctype/construction_settings/construction_settings.json"
        ).read_text()
    )
    flags = {field["fieldname"]: field for field in settings["fields"]}
    assert flags["enable_project_locations"]["default"] == "0"
    header = json.loads((ROOT / "construction/construction/doctype/boq_header/boq_header.json").read_text())
    header_fields = {field["fieldname"]: field for field in header["fields"]}
    assert header_fields["physical_unit_roster_enabled"]["default"] == "0"
    assert header_fields["expected_physical_unit_count"]["default"] == "0"


def test_hook_wiring_and_pin_match():
    hooks = (ROOT / "construction/hooks.py").read_text()
    assert '"Project Location": "public/js/project_location.js"' in hooks
    assert '"Project Location": "public/js/project_location_list.js"' in hooks
    assert "project_location_access.query_conditions" in hooks
    assert "project_location_access.has_permission" in hooks
    pin_source = (ROOT / "construction/services/execution_tree_access.py").read_text()
    assert hashlib.sha256((ROOT / "construction/hooks.py").read_bytes()).hexdigest() in pin_source


@pytest.mark.parametrize("switch", ["site", "header"])
def test_existing_roster_writes_recheck_suspension_after_preview(switch):
    with _runtime_context() as (env, _access, service):
        _seed_project(env, headers=("SA", "TA"))
        env.add_unit("PLOC-1", "SA-001", header="SA")
        env.add_unit("PLOC-2", "SA-002", header="SA", is_referenced=1)
        env.capture_snapshot()
        if switch == "site":
            env.flags["enable_project_locations"] = 0
        else:
            env.tables["BOQ Header"]["SA"]["physical_unit_roster_enabled"] = 0
        with pytest.raises(_framework_error(), match="Roster writes are blocked"):
            service.update_location_labels("PLOC-1", title_en="Changed", reason="rename")
        with pytest.raises(_framework_error(), match="Roster writes are blocked"):
            service.deactivate_project_location("PLOC-1", reason="close")
        with pytest.raises(_framework_error(), match="Roster writes are blocked"):
            service.correct_unused_location("PLOC-1", boq_header="TA", reason="transfer")
        row = env.tables["Project Location"]["PLOC-1"]
        assert (row["title_en"], row["status"], row["boq_header"]) == ("SA-001", "Active", "SA")
