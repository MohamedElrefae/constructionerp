"""WP01 (Phase 1 foundation) offline regressions, reconciled dual-profile.

Covers the fail-closed repairs from the Phase 1 plan WP01 / tests T01+T13,
rebased onto the bench dual-vendor-profile design (F1) and extended for the
independent-review findings:
- execution_tree_access._table_present must query ``tab<DocType>`` tables
  (bare names silently skipped the Server Script / Workflow / Custom DocPerm
  guards -- fail-open); F7 lowercase-``tab`` names are not stripped;
- fix_select_permissions (and fix_system_manager_permissions, F3) must
  exclude the protected execution-tree DocTypes, resolved from the single
  source of truth in execution_tree_rules (F9);
- only the exact framework-auto-created System Manager DocPerm fingerprint
  may be auto-cleaned, every other DocPerm row fails closed; the ``parent``
  column is compared (F6) and every deletion is audit-logged (F3);
- pre-sync protected-definition compatibility is additive-only (a reviewed
  candidate may add fields, never remove/reorder/redefine), while the exact
  check remains the post-sync default; required-field additions are denied
  without a reviewed backfill (F5);
- vendor wildcard permission hooks are accepted only for the exact reviewed
  ERPNext 16.63 stock company-restriction inherited handlers (F2 mirror is
  exercised integrated; the old 16.50 profile installs no wildcard hook).
"""

from __future__ import annotations

import contextlib
import importlib.util
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_module(name, relative):
    path = ROOT / relative
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rules = _load_module("wp01_rules", "construction/services/execution_tree_rules.py")


def _frappe_stub():
    stub = types.ModuleType("frappe")
    stub.session = types.SimpleNamespace(user="offline@example.test")
    stub.PermissionError = type("PermissionError", (Exception,), {})
    stub.ValidationError = type("ValidationError", (Exception,), {})
    stub._ = lambda message: message
    stub.get_app_path = lambda app: str(ROOT / "construction")
    return stub


@contextlib.contextmanager
def _stubbed_modules():
    frappe_stub = _frappe_stub()
    construction = types.ModuleType("construction")
    construction.__path__ = []
    services = types.ModuleType("construction.services")
    services.__path__ = []
    services.execution_tree_rules = rules
    setup_package = types.ModuleType("construction.setup")
    setup_package.__path__ = []
    saved = {}
    for name, module in {
        "frappe": frappe_stub,
        "construction": construction,
        "construction.services": services,
        "construction.services.execution_tree_rules": rules,
        "construction.setup": setup_package,
    }.items():
        saved[name] = sys.modules.get(name)
        sys.modules[name] = module
    try:
        yield frappe_stub
    finally:
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous


def _load_access():
    with _stubbed_modules():
        return _load_module("wp01_access", "construction/services/execution_tree_access.py")


def _load_schema():
    with _stubbed_modules() as frappe_stub:
        module = _load_module("wp01_schema", "construction/setup/execution_tree_schema.py")
        module.frappe = frappe_stub
        return module


def _load_install():
    with _stubbed_modules() as frappe_stub:
        module = _load_module("wp01_install", "construction/install.py")
        module.frappe = frappe_stub
        return module


access = _load_access()
schema = _load_schema()


def _noop_one(sql, params=None):
    return None


def _noop_query(sql, params=None):
    return []


class FakeReader:
    def __init__(self, *, one=None, query=None):
        self._one = one or _noop_one
        self._query = query or _noop_query
        self.calls = []

    def one(self, sql, params=None):
        self.calls.append(("one", sql, params))
        return self._one(sql, params)

    def query(self, sql, params=None):
        self.calls.append(("query", sql, params))
        return self._query(sql, params)


# ---------------------------------------------------------------------------
# _table_present / server-script / workflow / protected-metadata guards
# ---------------------------------------------------------------------------


def test_table_present_queries_tab_prefixed_table_name():
    seen = []

    def one(sql, params=None):
        seen.append(params)
        return {"total": 1}

    reader = FakeReader(one=one)
    assert access._table_present(reader, "Server Script") is True
    assert seen == [("tabServer Script",)]
    # Already-prefixed physical name: exactly one "tab" is stripped (F7).
    assert access._table_present(reader, "tabWorkflow") is True
    assert seen[-1] == ("tabWorkflow",)
    # F7: a bare name merely beginning with lowercase "tab" must not be
    # mistaken for a prefixed name.
    assert access._table_present(reader, "tablet") is True
    assert seen[-1] == ("tabtablet",)


def test_enabled_server_script_guard_denies_via_tab_table():
    def one(sql, params=None):
        if "information_schema.TABLES" in sql:
            return {"total": 1}
        return None

    def query(sql, params=None):
        assert "`tabServer Script`" in sql
        assert "disabled=0" in sql
        return [{"name": "rogue-script"}]

    with pytest.raises(access.UnsupportedProfile):
        access._assert_no_enabled_server_scripts(FakeReader(one=one, query=query))


def test_active_workflow_guard_denies_via_tab_table():
    def one(sql, params=None):
        if "information_schema.TABLES" in sql:
            return {"total": 1}
        return None

    def query(sql, params=None):
        assert "`tabWorkflow`" in sql
        return [{"name": "rogue-workflow"}]

    with pytest.raises(access.UnsupportedProfile):
        access._assert_no_active_workflows(FakeReader(one=one, query=query))


def test_protected_metadata_guard_denies_custom_docperm():
    def one(sql, params=None):
        if "information_schema.TABLES" in sql:
            return {"total": 1}
        if "COUNT(*)" in sql:
            return {"total": 1}
        return None

    with pytest.raises(access.UnsupportedProfile):
        access._assert_no_protected_metadata(FakeReader(one=one))


def test_guards_pass_when_tables_absent():
    reader = FakeReader(one=lambda sql, params=None: {"total": 0})
    assert access._assert_no_enabled_server_scripts(reader) is None
    assert access._assert_no_active_workflows(reader) is None
    assert access._assert_no_protected_metadata(reader) is None


def test_disabled_server_script_passes_when_table_present():
    # Disabled-script control: the table exists but no enabled row denies.
    def one(sql, params=None):
        if "information_schema.TABLES" in sql:
            return {"total": 1}
        return None

    reader = FakeReader(one=one, query=lambda sql, params=None: [])
    assert access._assert_no_enabled_server_scripts(reader) is None


def test_loaded_doc_events_malformed_keys_deny():
    with pytest.raises(access.UnsupportedProfile):
        access._expand_loaded_doc_events({123: {"validate": "vendor.handler"}})
    with pytest.raises(access.UnsupportedProfile):
        access._expand_loaded_doc_events({"Project": "not-a-dict"})
    with pytest.raises(access.UnsupportedProfile):
        access._expand_loaded_doc_events({("Item", 7): {"validate": "vendor.handler"}})


def test_loaded_vendor_doc_events_expand_tuple_keys():
    projections = {
        "erpnext": {
            "has_permission": {},
            "permission_query_conditions": {},
            "override_doctype_class": {},
            "extend_doctype_class": {},
            "get_child_provider": {},
            "doc_events": {},
        }
    }
    dispatch = {"erpnext": {"Customer": {"validate": ["vendor.handler"]}}}
    loaded = {
        "has_permission": {},
        "permission_query_conditions": {},
        "override_doctype_class": {},
        "extend_doctype_class": {},
        "get_child_provider": {},
        "doc_events": {("Item", "Customer"): {"validate": "vendor.handler"}},
    }
    access.frappe.get_hooks = lambda hook, app_name=None: loaded.get(hook, [])
    access._assert_loaded_hooks_match(["erpnext"], projections, dispatch)
    loaded["doc_events"] = {("Item", "Customer"): {"validate": "vendor.evil"}}
    with pytest.raises(access.UnsupportedProfile):
        access._assert_loaded_hooks_match(["erpnext"], projections, dispatch)


def test_seal_class_ignores_compiler_annotate_but_not_method_drift():
    import types as _types

    source = (
        "class Base:\n"
        "    y: int\n"
        "    def validate(self):\n"
        "        return 0\n"
        "class Sub(Base):\n"
        "    from typing import TYPE_CHECKING\n"
        "    if TYPE_CHECKING:\n"
        "        x: int\n"
        "    def validate(self):\n"
        "        return 1\n"
    )
    namespace = {}
    exec(compile(source, "<seal-test>", "exec"), namespace)
    sub = namespace["Sub"]
    assert "__annotate__" not in sub.__dict__

    def class_code(code, name):
        for const in code.co_consts:
            if isinstance(const, _types.CodeType) and const.co_name == name:
                return const
        raise AssertionError(name)

    compiled = compile(source, "<seal-test>", "exec")
    access._seal_class(class_code(compiled, "Sub"), sub)
    drifted = source.replace("return 1", "return 2")
    with pytest.raises(access.UnsupportedProfile):
        access._seal_class(class_code(compile(drifted, "<seal-test>", "exec"), "Sub"), sub)


# ---------------------------------------------------------------------------
# Framework-auto DocPerm fingerprint (narrow cleanup, fail closed otherwise)
# ---------------------------------------------------------------------------


def _auto_row(doctype, **overrides):
    row = {
        "parent": doctype,
        "parenttype": "DocType",
        "parentfield": "permissions",
        "role": "System Manager",
        "permlevel": 0,
        "read": 1,
        "write": 1,
        "create": 1,
        "delete": 1,
        "submit": 0,
        "cancel": 0,
        "amend": 0,
        "report": 1,
        "export": 1,
        "print": 1,
        "email": 1,
        "share": 1,
        "select": 0,
        "import": 0,
        "if_owner": 0,
    }
    row.update(overrides)
    return row


def test_framework_auto_docperm_fingerprint_is_exact():
    for doctype in rules.PROTECTED_DOCTYPES:
        fingerprint = schema._framework_auto_docperm_fingerprint(doctype)
        assert schema._is_framework_auto_docperm(_auto_row(doctype), fingerprint) is True
        # select=1 is the legacy fix_select_permissions state of the same row.
        assert schema._is_framework_auto_docperm(_auto_row(doctype, select=1), fingerprint) is True
        for overrides in (
            {"role": "Projects Manager"},
            {"write": 0},
            {"read": 0},
            {"submit": 1},
            {"permlevel": 1},
            {"import": 1},
            {"parentfield": "other"},
            # F6: parent is compared by the predicate itself.
            {"parent": "Some Other DocType"},
            {"parenttype": "Custom DocType"},
            {"select": 2},
            {"select": -1},
            {"cancel": 1},
            {"amend": 1},
            {"report": 0},
            {"export": 0},
            {"print": 0},
            {"email": 0},
            {"share": 0},
            {"if_owner": 1},
            {"create": 0},
            {"delete": 0},
        ):
            assert schema._is_framework_auto_docperm(_auto_row(doctype, **overrides), fingerprint) is False


def test_framework_auto_docperm_submittable_branch(monkeypatch):
    # Submittable-candidate branch: fingerprint submit follows is_submittable.
    for doctype in rules.PROTECTED_DOCTYPES:
        monkeypatch.setattr(schema, "candidate_protected_definition", lambda dt: {"is_submittable": 1})
        fingerprint = schema._framework_auto_docperm_fingerprint(doctype)
        assert fingerprint["submit"] == 1
        assert schema._is_framework_auto_docperm(_auto_row(doctype, submit=1), fingerprint) is True
        assert schema._is_framework_auto_docperm(_auto_row(doctype, submit=0), fingerprint) is False


def test_remove_framework_auto_docperms_logs_and_preserves_customizations(monkeypatch):
    # F3: exact rows are deleted and audit-logged with full pre-delete
    # values; a non-fingerprint row survives untouched (fail-closed later).
    log_records = []
    deleted = []

    class _Logger:
        def warning(self, message, *args):
            log_records.append(message % args if args else message)

        def info(self, message, *args):
            log_records.append(message % args if args else message)

    rows_by_doctype = {
        doctype: [dict(_auto_row(doctype, name=f"auto-{i}"), name=f"auto-{doctype}-{i}")]
        for i, doctype in enumerate(rules.PROTECTED_DOCTYPES)
    }
    rogue = dict(_auto_row(rules.PROTECTED_DOCTYPES[0], name="rogue-row"), role="Projects Manager")
    rows_by_doctype[rules.PROTECTED_DOCTYPES[0]].append(rogue)
    expected_removed = {
        row["name"] for rows in rows_by_doctype.values() for row in rows if row["name"] != "rogue-row"
    }

    class _DB:
        @staticmethod
        def table_exists(doctype):
            return True

        @staticmethod
        def get_all(doctype, filters=None, fields=None, limit_page_length=None):
            parent = (filters or {}).get("parent")
            return [dict(row) for row in rows_by_doctype.get(parent, [])]

        @staticmethod
        def delete(doctype, filters):
            deleted.append(filters["name"])
            for rows in rows_by_doctype.values():
                rows[:] = [row for row in rows if row["name"] != filters["name"]]

    fake_frappe = types.SimpleNamespace(
        db=_DB,
        logger=lambda name: _Logger(),
        clear_cache=lambda doctype=None: None,
        get_app_path=lambda app: str(ROOT / "construction"),
    )
    monkeypatch.setattr(schema, "frappe", fake_frappe)
    removed = schema._remove_framework_auto_docperms()
    assert set(removed) == expected_removed
    assert set(deleted) == expected_removed
    surviving = [row["name"] for rows in rows_by_doctype.values() for row in rows]
    assert surviving == ["rogue-row"]
    assert "rogue-row" not in deleted
    # Every deletion was audit-logged with doctype, name and full values.
    joined = "\n".join(log_records)
    for doctype in rules.PROTECTED_DOCTYPES:
        assert doctype in joined
    assert "rogue-row" not in joined
    assert "framework-auto DocPerm row" in joined
    assert f"removed {len(deleted)}" in joined


# ---------------------------------------------------------------------------
# fix_select_permissions exclusion
# ---------------------------------------------------------------------------


def test_fix_select_permissions_excludes_protected_doctypes():
    install = _load_install()
    captured = {}

    class _DB:
        @staticmethod
        def sql(query, values=None):
            captured["query"] = query
            captured["values"] = values

    install.frappe.db = _DB
    install.frappe.clear_cache = lambda *args, **kwargs: None
    # Lazy rules import resolves through the stubbed package (F9).
    with _stubbed_modules():
        install.fix_select_permissions()
    assert "NOT IN" in captured["query"]
    assert set(captured["values"]["protected"]) == set(rules.PROTECTED_DOCTYPES)


def test_fix_system_manager_permissions_excludes_protected_doctypes():
    # F3: import-flag repair must not normalise a protected customization
    # into fingerprint shape before ensure runs.
    install = _load_install()
    captured = {}

    class _DB:
        @staticmethod
        def sql(query, values=None):
            captured["query"] = query
            captured["values"] = values

    install.frappe.db = _DB
    install.frappe.clear_cache = lambda *args, **kwargs: None
    with _stubbed_modules():
        install.fix_system_manager_permissions()
    assert "NOT IN" in captured["query"]
    assert set(captured["values"]["protected"]) == set(rules.PROTECTED_DOCTYPES)


# ---------------------------------------------------------------------------
# Additive protected-definition upgrades
# ---------------------------------------------------------------------------


def _candidate():
    return {
        "module": "construction",
        "field_order": ["project", "last_issued", "wp01_note"],
        "fields": [
            {"fieldname": "project", "fieldtype": "Link", "options": "Project", "reqd": 1},
            {"fieldname": "last_issued", "fieldtype": "Long Int", "reqd": 1},
            {"fieldname": "wp01_note", "fieldtype": "Data"},
        ],
    }


_META = {"module": "construction", "custom": 0, "istable": 0, "issingle": 0, "is_tree": 0, "is_virtual": 0}
_OLD_ROWS = [
    {"fieldname": "project", "fieldtype": "Link", "options": "Project", "reqd": 1},
    {"fieldname": "last_issued", "fieldtype": "Long Int", "reqd": 1},
]


def test_additive_upgrade_passes_only_in_additive_mode():
    candidate = _candidate()
    assert (
        rules.validate_protected_definition(
            "Execution Code Counter", _META, _OLD_ROWS, candidate, allow_additive=True
        )
        is True
    )
    with pytest.raises(rules.RuleViolation):
        rules.validate_protected_definition("Execution Code Counter", _META, _OLD_ROWS, candidate)


def test_additive_mode_denies_required_field_addition():
    # F5: a required addition would land empty on existing rows.
    candidate = _candidate()
    candidate["fields"][2] = {"fieldname": "wp01_note", "fieldtype": "Data", "reqd": 1}
    with pytest.raises(rules.RuleViolation):
        rules.validate_protected_definition(
            "Execution Code Counter", _META, _OLD_ROWS, candidate, allow_additive=True
        )


def test_additive_mode_allows_nonrequired_mid_order_insertion():
    # F5 documented case: mid-order insertion of a non-required field is an
    # exact subsequence and remains accepted in additive (pre-sync) mode;
    # exact mode still denies it, and post-sync ensure re-validates exactly.
    candidate = {
        "module": "construction",
        "field_order": ["project", "wp01_note", "last_issued"],
        "fields": [
            {"fieldname": "project", "fieldtype": "Link", "options": "Project", "reqd": 1},
            {"fieldname": "wp01_note", "fieldtype": "Data"},
            {"fieldname": "last_issued", "fieldtype": "Long Int", "reqd": 1},
        ],
    }
    assert (
        rules.validate_protected_definition(
            "Execution Code Counter", _META, _OLD_ROWS, candidate, allow_additive=True
        )
        is True
    )
    with pytest.raises(rules.RuleViolation):
        rules.validate_protected_definition("Execution Code Counter", _META, _OLD_ROWS, candidate)


def test_additive_mode_still_denies_alter_remove_and_reorder():
    candidate = _candidate()
    altered = [dict(row) for row in _OLD_ROWS]
    altered[1]["fieldtype"] = "Int"
    with pytest.raises(rules.RuleViolation):
        rules.validate_protected_definition(
            "Execution Code Counter", _META, altered, candidate, allow_additive=True
        )
    reordered = [dict(row) for row in reversed(_OLD_ROWS)]
    with pytest.raises(rules.RuleViolation):
        rules.validate_protected_definition(
            "Execution Code Counter", _META, reordered, candidate, allow_additive=True
        )
    extra_existing = [*_OLD_ROWS, {"fieldname": "customer_note", "fieldtype": "Data"}]
    with pytest.raises(rules.RuleViolation):
        rules.validate_protected_definition(
            "Execution Code Counter", _META, extra_existing, candidate, allow_additive=True
        )


def test_preflight_schema_tolerates_redundant_nonunique_index_beside_unique(monkeypatch):
    class _DB:
        @staticmethod
        def sql(*args, **kwargs):
            return []

    monkeypatch.setattr(schema, "_table_exists", lambda table: True)
    monkeypatch.setattr(
        schema,
        "_columns",
        lambda table: {
            name: {"COLUMN_NAME": name, "COLUMN_TYPE": "varchar(140)", "DATA_TYPE": "varchar"}
            for name in ("name", "project", "ebs_code")
        },
    )
    schema.frappe = types.SimpleNamespace(db=_DB)

    def indexes_with_unique(table):
        if table == schema.COUNTER_TABLE:
            return {
                "project": {"unique": True, "columns": ["project"]},
                "project_index": {"unique": False, "columns": ["project"]},
            }
        return {
            "execution_node_project_code_unique": {
                "unique": True,
                "columns": ["project", "ebs_code"],
            }
        }

    monkeypatch.setattr(schema, "_indexes", indexes_with_unique)
    assert schema._preflight_schema() is None

    def indexes_without_unique(table):
        if table == schema.COUNTER_TABLE:
            return {"project_index": {"unique": False, "columns": ["project"]}}
        return {}

    monkeypatch.setattr(schema, "_indexes", indexes_without_unique)
    with pytest.raises(schema.SchemaConflict):
        schema._preflight_schema()


def test_ensure_unique_tolerates_nonunique_beside_unique(monkeypatch):
    # Direct _ensure_unique tolerance (not only _preflight_schema).
    ddl_calls = []

    class _DB:
        @staticmethod
        def sql(*args, **kwargs):
            return []

        @staticmethod
        def sql_ddl(query):
            ddl_calls.append(query)

    monkeypatch.setattr(schema, "frappe", types.SimpleNamespace(db=_DB))
    monkeypatch.setattr(
        schema,
        "_indexes",
        lambda table: {
            "project": {"unique": True, "columns": ["project"]},
            "project_index": {"unique": False, "columns": ["project"]},
        },
    )
    assert schema._ensure_unique(schema.COUNTER_TABLE, schema.COUNTER_PROJECT_INDEX, ("project",)) is None
    assert ddl_calls == []

    monkeypatch.setattr(
        schema,
        "_indexes",
        lambda table: {"project_index": {"unique": False, "columns": ["project"]}},
    )
    with pytest.raises(schema.SchemaConflict):
        schema._ensure_unique(schema.COUNTER_TABLE, schema.COUNTER_PROJECT_INDEX, ("project",))
    assert ddl_calls == []


# ---------------------------------------------------------------------------
# Vendor wildcard hook boundary (exact stock handlers only)
# ---------------------------------------------------------------------------


def _projection(**overrides):
    projection = {
        "has_permission": {},
        "permission_query_conditions": {},
        "override_doctype_class": {},
        "extend_doctype_class": {},
        "get_child_provider": {},
        "doc_events": {},
    }
    projection.update(overrides)
    return projection


def test_exact_stock_erpnext_wildcards_are_accepted():
    # Bench dual-profile form: exact ERPNext 16.63 handler strings (F2 mirror
    # covers the custom authorize() path for this accepted wildcard).
    projection = _projection(
        has_permission={"*": rules.ERP_COMPANY_RESTRICTION_HAS_PERMISSION},
        permission_query_conditions={"*": rules.ERP_COMPANY_RESTRICTION_QUERY_CONDITIONS},
    )
    assert rules.validate_hook_projection("erpnext", projection) is None


def test_any_other_vendor_wildcard_is_denied():
    for app in ("frappe", "erpnext"):
        with pytest.raises(rules.UnsupportedProfile):
            rules.validate_hook_projection(app, _projection(has_permission={"*": "x"}))
        with pytest.raises(rules.UnsupportedProfile):
            rules.validate_hook_projection(app, _projection(permission_query_conditions={"*": "x"}))
    # Even the stock ERPNext handler is denied for other apps.
    with pytest.raises(rules.UnsupportedProfile):
        rules.validate_hook_projection(
            "frappe",
            _projection(has_permission={"*": rules.ERP_COMPANY_RESTRICTION_HAS_PERMISSION}),
        )
    # Exact-plus-extra and tuple/list forms deny (fail-closed stricter form).
    with pytest.raises(rules.UnsupportedProfile):
        rules.validate_hook_projection(
            "erpnext",
            _projection(
                has_permission={
                    "*": [
                        rules.ERP_COMPANY_RESTRICTION_HAS_PERMISSION,
                        "erpnext.stock.doctype.company_restriction.company_restriction.has_permission",
                    ]
                }
            ),
        )
    with pytest.raises(rules.UnsupportedProfile):
        rules.validate_hook_projection(
            "erpnext",
            _projection(
                permission_query_conditions={
                    "*": [
                        rules.ERP_COMPANY_RESTRICTION_QUERY_CONDITIONS,
                        "erpnext.stock.doctype.company_restriction.company_restriction.get_permission_query_conditions",
                    ]
                }
            ),
        )
    # Construction has_permission wildcard stays denied (WP03 gate closed),
    # even carrying the stock ERPNext handler string.
    with pytest.raises(rules.UnsupportedProfile):
        rules.validate_hook_projection(
            "construction",
            _projection(
                has_permission={"*": rules.ERP_COMPANY_RESTRICTION_HAS_PERMISSION},
                permission_query_conditions={"*": rules.EXPECTED_WILDCARD_QUERY_HOOK},
            ),
        )
