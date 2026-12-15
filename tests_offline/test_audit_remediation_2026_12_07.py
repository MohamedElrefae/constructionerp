"""Offline regression tests for the 2026-12-07 audit remediation (SEC-01..SEC-11, F-02..F-13)."""

from __future__ import annotations

import contextlib
import importlib.util
import inspect
import json
import sys
import types
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_ORIGINAL_HOOK_ENV = (
    "Quotation",
    "Sales Order",
    "Delivery Note",
    "Sales Invoice",
    "Material Request",
    "Request for Quotation",
    "Supplier Quotation",
    "Purchase Order",
    "Purchase Receipt",
    "Purchase Invoice",
    "Stock Entry",
    "Stock Reconciliation",
    "Pick List",
    "Work Order",
    "Job Card",
    "Journal Entry",
    "Payment Entry",
    "Payment Request",
    "Asset",
    "Asset Movement",
    "Budget",
    "Task",
    "Timesheet",
    "Employee",
    "Expense Claim",
    "Subcontracting Order",
    "Subcontracting Receipt",
)


class _AttrDict(dict):
    def __getattr__(self, key):
        if key.startswith("__") and key.endswith("__"):
            raise AttributeError(key)
        return self.get(key)


def _pkg(name: str) -> types.ModuleType:
    mod = types.ModuleType(name)
    mod.__path__ = []
    return mod


def _load_real(name: str, rel_path: str) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class _PermissionError(Exception):
    pass


class _ValidationError(Exception):
    pass


def _make_frappe_stub(user: str = "user@example.com"):
    frappe_mod = _pkg("frappe")
    frappe_mod.PermissionError = _PermissionError
    frappe_mod.ValidationError = _ValidationError
    frappe_mod.session = types.SimpleNamespace(user=user)
    frappe_mod.local = types.SimpleNamespace(flags=types.SimpleNamespace())
    frappe_mod.flags = types.SimpleNamespace(in_migrate=False, in_install=False, in_patch=False)
    frappe_mod._dict = _AttrDict
    frappe_mod._ = lambda text, *a, **kw: text
    frappe_mod.get_roles = lambda u=None: []
    frappe_mod.has_permission = lambda *a, **kw: True
    frappe_mod.parse_json = lambda raw: json.loads(raw) if isinstance(raw, str) else raw

    def _decorator(*dargs, **dkwargs):
        if len(dargs) == 1 and callable(dargs[0]) and not dkwargs:
            return dargs[0]
        return lambda fn: fn

    frappe_mod.whitelist = _decorator
    frappe_mod.validate_and_sanitize_search_inputs = _decorator
    frappe_mod.logger = lambda *a, **kw: types.SimpleNamespace(
        error=lambda *x, **y: None,
        info=lambda *x, **y: None,
        warning=lambda *x, **y: None,
    )
    frappe_mod.log_error = lambda *a, **kw: None
    frappe_mod.get_single = lambda doctype: types.SimpleNamespace(
        enable_scope_context=0,
        enable_option_b_report_access_bypass=0,
    )
    frappe_mod.get_all = lambda *a, **kw: []
    frappe_mod.get_list = lambda *a, **kw: []
    frappe_mod.get_meta = lambda doctype: types.SimpleNamespace(has_field=lambda field: False)

    def _throw(msg, exc=None, **kw):
        raise (exc or _ValidationError)(msg)

    frappe_mod.throw = _throw
    frappe_mod.db = types.SimpleNamespace(
        exists=lambda *a, **kw: False,
        get_single_value=lambda *a, **kw: 0,
        set_single_value=lambda *a, **kw: None,
        get_value=lambda *a, **kw: None,
        has_column=lambda *a, **kw: False,
        sql=lambda *a, **kw: [],
        escape=lambda v: "'" + str(v).replace("'", "''") + "'",
    )
    frappe_mod.defaults = types.SimpleNamespace(get_user_default=lambda *a, **kw: None)
    frappe_mod.cache = lambda: types.SimpleNamespace(
        get_value=lambda *a, **kw: None,
        set_value=lambda *a, **kw: None,
        delete_value=lambda *a, **kw: None,
        delete_keys=lambda *a, **kw: None,
    )

    utils_mod = _pkg("frappe.utils")
    utils_mod.cint = lambda v: int(v or 0)
    utils_mod.getdate = lambda v=None: v
    utils_mod.today = lambda: "2026-12-08"

    model_mod = _pkg("frappe.model")
    db_query_mod = _pkg("frappe.model.db_query")
    db_query_mod.DatabaseQuery = lambda doctype, user=None: types.SimpleNamespace(
        build_match_conditions=lambda: ""
    )

    desk_mod = _pkg("frappe.desk")
    query_report_mod = _pkg("frappe.desk.query_report")
    query_report_mod.get_report_doc = lambda name: types.SimpleNamespace(name=name)
    query_report_mod.validate_filters_permissions = lambda *a, **kw: None

    frappe_mod.utils = utils_mod
    frappe_mod.model = model_mod
    frappe_mod.desk = desk_mod
    model_mod.db_query = db_query_mod
    desk_mod.query_report = query_report_mod
    return {
        "frappe": frappe_mod,
        "frappe.utils": utils_mod,
        "frappe.model": model_mod,
        "frappe.model.db_query": db_query_mod,
        "frappe.desk": desk_mod,
        "frappe.desk.query_report": query_report_mod,
    }


@contextlib.contextmanager
def _isolated_modules(extra_modules: dict[str, types.ModuleType] | None = None):
    saved = sys.modules.copy()
    try:
        base = {
            "construction": _pkg("construction"),
            "construction.api": _pkg("construction.api"),
            "construction.overrides": _pkg("construction.overrides"),
            "construction.services": _pkg("construction.services"),
            "construction.construction": _pkg("construction.construction"),
            "construction.construction.utils": _pkg("construction.construction.utils"),
        }
        sys.modules.update(base)
        if extra_modules:
            sys.modules.update(extra_modules)
        yield
    finally:
        for key in list(sys.modules):
            if key not in saved:
                del sys.modules[key]
        sys.modules.update(saved)


class AuditRemediation20261207Tests(unittest.TestCase):
    def test_sec_01_option_b_default_zero_patch_and_option_a_plus_gate(self):
        settings_json = json.loads(
            (
                ROOT
                / "construction"
                / "construction"
                / "doctype"
                / "construction_settings"
                / "construction_settings.json"
            ).read_text(encoding="utf-8")
        )
        bypass_field = next(
            f for f in settings_json["fields"] if f.get("fieldname") == "enable_option_b_report_access_bypass"
        )
        self.assertEqual(bypass_field.get("default"), "0")

        patches_txt = (ROOT / "construction" / "patches.txt").read_text(encoding="utf-8")
        self.assertIn(
            'execute:frappe.get_attr("construction.overrides.scope_report.disable_option_b_report_bypass_default")()',
            patches_txt,
        )

        fmap = _make_frappe_stub("scoped@example.com")
        frappe_mod = fmap["frappe"]
        settings_state = types.SimpleNamespace(
            enable_scope_context=1,
            enable_option_b_report_access_bypass=0,
        )
        written_settings = []
        frappe_mod.get_single = lambda dt: settings_state
        frappe_mod.db.exists = lambda dt, name=None: (dt, name) == ("DocType", "Construction Settings")
        frappe_mod.db.set_single_value = lambda dt, f, val: written_settings.append((dt, f, val))
        frappe_mod.get_roles = lambda u=None: ["Accounts User"]
        scope_map = {
            "scoped@example.com": types.SimpleNamespace(
                company="Elrefae", project=None, cost_center=None, department=None
            )
        }

        scope_api_stub = types.ModuleType("construction.api.scope_context_api")
        scope_api_stub.get_user_scope_context = lambda u=None: scope_map.get(u)
        scope_api_stub.get_user_scope_hierarchy = lambda u=None: {
            "companies": ["Elrefae"],
            "cost_centers": [],
            "projects": [],
            "departments": [],
        }

        captured_runs = []

        def orig_run(report_name, filters=None, user=None):
            captured_runs.append((report_name, dict(filters or {}), user))
            return {"result": [], "filters": filters}

        report_guard_stub = types.ModuleType("construction.overrides.report_guard")
        report_guard_stub.ALLOWED_REPORTS = frozenset({"Trial Balance"})
        report_guard_stub.DASHBOARD_REPORTS = frozenset()
        report_guard_stub.FINANCIAL_REPORTS = frozenset({"Trial Balance"})
        report_guard_stub.get_original_run = lambda: orig_run
        report_guard_stub.get_original_run_sig = lambda r: inspect.signature(orig_run)
        report_guard_stub.is_guard_active = lambda: False
        report_guard_stub.restore_fail_closed_guard = lambda: None
        report_guard_stub.resolve_report_name = lambda a, k: k.get("report_name") or (a[0] if a else None)

        with _isolated_modules(
            {
                **fmap,
                "construction.api.scope_context_api": scope_api_stub,
                "construction.overrides.report_guard": report_guard_stub,
            }
        ):
            sr = _load_real("construction.overrides.scope_report", "construction/overrides/scope_report.py")
            sr._ORIGINAL_RUN = orig_run
            sr._ORIGINAL_RUN_SIG = inspect.signature(orig_run)

            sr.disable_option_b_report_bypass_default()
            self.assertEqual(
                written_settings,
                [("Construction Settings", "enable_option_b_report_access_bypass", 0)],
            )

            self.assertTrue(sr._user_has_active_scope("scoped@example.com"))
            self.assertFalse(sr._user_has_active_scope_context("scoped@example.com"))

            bypass_calls = []
            sr.set_bypass_context = lambda **kw: bypass_calls.append(kw)
            sr.clear_bypass_context = lambda: None

            sr._scope_aware_run("Trial Balance", filters={})
            self.assertEqual(bypass_calls, [])
            self.assertEqual(captured_runs[-1][1].get("company"), "Elrefae")

            frappe_mod.session.user = "noscope@example.com"
            with self.assertRaises(_PermissionError):
                sr._scope_aware_run("Trial Balance", filters={})

    def test_sec_02_bilingual_reports_enforces_active_scope(self):
        fmap = _make_frappe_stub("acct@example.com")
        frappe_mod = fmap["frappe"]
        settings_state = types.SimpleNamespace(
            enable_scope_context=1,
            enable_option_b_report_access_bypass=0,
        )
        frappe_mod.get_single = lambda dt: settings_state
        frappe_mod.db.get_single_value = lambda dt, f: 1 if f == "enable_scope_context" else None
        frappe_mod.get_roles = lambda u=None: ["Accounts User"]
        frappe_mod.get_doc = lambda dt, name=None: types.SimpleNamespace(check_permission=lambda p: None)

        scope_map = {}
        scope_api_stub = types.ModuleType("construction.api.scope_context_api")
        scope_api_stub.get_user_scope_context = lambda u=None: scope_map.get(u)
        scope_api_stub.get_user_scope_hierarchy = lambda u=None: {
            "companies": ["Elrefae"],
            "cost_centers": [],
            "projects": [],
            "departments": [],
        }

        report_guard_stub = types.ModuleType("construction.overrides.report_guard")
        report_guard_stub.ALLOWED_REPORTS = frozenset({"Trial Balance"})
        report_guard_stub.DASHBOARD_REPORTS = frozenset()
        report_guard_stub.FINANCIAL_REPORTS = frozenset({"Trial Balance"})
        report_guard_stub.get_original_run = lambda: lambda *a, **kw: None
        report_guard_stub.get_original_run_sig = lambda r: None
        report_guard_stub.is_guard_active = lambda: False
        report_guard_stub.restore_fail_closed_guard = lambda: None
        report_guard_stub.resolve_report_name = lambda a, k: None

        rbe_stub = types.ModuleType("construction.services.report_bilingual_extension")
        rbe_stub.load_account_arabic_mapping = lambda *a, **kw: {}
        rbe_stub.normalize_mode = lambda m: m
        rbe_stub.transform_report = lambda r, **kw: r

        with _isolated_modules(
            {
                **fmap,
                "construction.api.scope_context_api": scope_api_stub,
                "construction.overrides.report_guard": report_guard_stub,
                "construction.services.report_bilingual_extension": rbe_stub,
            }
        ):
            _load_real("construction.overrides.scope_report", "construction/overrides/scope_report.py")
            br = _load_real("construction.api.bilingual_reports", "construction/api/bilingual_reports.py")

            with self.assertRaises(_PermissionError):
                br._check_report_access("Trial Balance", {})

            scope_map["acct@example.com"] = types.SimpleNamespace(
                company="Elrefae", project=None, cost_center=None, department=None
            )
            with self.assertRaises(_PermissionError):
                br._check_report_access("Trial Balance", {"company": "Other Co"})

            req_filters = {}
            br._check_report_access("Trial Balance", req_filters)
            self.assertEqual(req_filters["company"], "Elrefae")

            frappe_mod.session.user = "Administrator"
            admin_filters = {"company": "Other Co"}
            br._check_report_access("Trial Balance", admin_filters)
            self.assertEqual(admin_filters["company"], "Other Co")

    def test_sec_03_and_sec_09_boq_link_queries_permissions_and_project_lookup(self):
        fmap = _make_frappe_stub("qs@example.com")
        frappe_mod = fmap["frappe"]
        sql_calls = []
        frappe_mod.db.sql = lambda q, v=None: sql_calls.append((q, v)) or [("ROW-1",)]

        bilingual_stub = types.ModuleType("construction.services.bilingual_service")
        bilingual_stub.normalize_arabic = lambda s: s

        boq_filters_stub = types.ModuleType("construction.services.boq_scope_filters")
        boq_filters_stub.ALLOWED_TRANSACTION_BOQ_STATUSES = ("Locked",)
        boq_filters_stub.append_allowed_status_filter = lambda *a, **kw: None
        boq_filters_stub.apply_header_filters = lambda *a, **kw: False
        boq_filters_stub.apply_header_scope = lambda cond, vals, sc, alias: (
            cond.append(alias + ".project = %(scope_proj)s") or vals.update({"scope_proj": sc.project})
        )
        boq_filters_stub.get_scope_payload = lambda sc: {}
        boq_filters_stub.resolve_query_scope = lambda es: None

        active_scope = types.SimpleNamespace(
            project="PROJ-1", company="Elrefae", is_empty=False, source="user_scope"
        )
        scope_res_stub = types.ModuleType("construction.services.scope_resolution")
        scope_res_stub.get_scope_token = lambda sc: "tok"
        scope_res_stub.resolve_user_scope = lambda u=None: active_scope

        endpoints = (
            "get_boq_headers",
            "get_boq_structures",
            "get_boq_items",
            "get_boq_item_stages",
            "get_variation_orders",
            "get_vo_line_boq_items",
            "get_variation_structures",
        )

        with _isolated_modules(
            {
                **fmap,
                "construction.services.bilingual_service": bilingual_stub,
                "construction.services.boq_scope_filters": boq_filters_stub,
                "construction.services.scope_resolution": scope_res_stub,
            }
        ):
            blq = _load_real("construction.api.boq_link_queries", "construction/api/boq_link_queries.py")

            # Missing select permission must block every endpoint without running SQL
            frappe_mod.has_permission = lambda *a, **kw: False
            for fn_name in endpoints:
                self.assertEqual(getattr(blq, fn_name)("Doc", "", "name", 0, 10, {}), [])
            self.assertEqual(sql_calls, [])

            # Permitted user gets DatabaseQuery match conditions + scope filter
            frappe_mod.has_permission = lambda *a, **kw: True
            frappe_mod.db.get_single_value = lambda dt, f: 1
            fmap["frappe.model.db_query"].DatabaseQuery = lambda doctype, user=None: types.SimpleNamespace(
                build_match_conditions=lambda: "`tabBOQ Header`.`owner` = 'qs@example.com'"
            )
            res = blq.get_boq_headers("BOQ Header", "", "name", 0, 10, {})
            self.assertEqual(res, [("ROW-1",)])
            self.assertIn("`tabBOQ Header`.`owner` = 'qs@example.com'", sql_calls[0][0])

            # SEC-09: Without Project select perm, requested other project returns [], active_project allowed
            get_list_calls = []
            get_all_calls = []
            frappe_mod.has_permission = lambda dt, ptype="read", **kw: dt != "Project"
            frappe_mod.get_list = lambda *a, **kw: get_list_calls.append(a) or [
                types.SimpleNamespace(name="PROJ-1", project_name="Project 1")
            ]
            frappe_mod.get_all = lambda *a, **kw: get_all_calls.append(a) or [
                types.SimpleNamespace(name="PROJ-1", project_name="Project 1")
            ]

            self.assertEqual(blq.get_scope_projects("Project", "", "name", 0, 10, {"project": "PROJ-9"}), [])
            self.assertEqual(get_all_calls, [])
            self.assertEqual(
                blq.get_scope_projects("Project", "", "name", 0, 10, {"project": "PROJ-1"}),
                [("PROJ-1", "Project 1")],
            )
            self.assertEqual(len(get_all_calls), 1)

            frappe_mod.has_permission = lambda dt, ptype="read", **kw: True
            self.assertEqual(
                blq.get_scope_projects("Project", "", "name", 0, 10, {"project": "PROJ-2"}),
                [("PROJ-1", "Project 1")],
            )
            self.assertEqual(len(get_list_calls), 1)
            # Project select permission permits the scoped get_list query, and the
            # System Manager role path stays authorized without that permission.
            frappe_mod.has_permission = lambda dt, ptype="read", **kw: dt != "Project"
            frappe_mod.get_roles = lambda u=None: ["System Manager"]
            self.assertEqual(
                blq.get_scope_projects("Project", "", "name", 0, 10, {"project": "PROJ-2"}),
                [("PROJ-1", "Project 1")],
            )
            self.assertEqual(len(get_list_calls), 2)
            frappe_mod.get_roles = lambda u=None: []
            self.assertEqual(blq.get_scope_projects("Project", "", "name", 0, 10, {"project": "PROJ-2"}), [])
            self.assertEqual(len(get_list_calls), 2)

    def test_sec_04_and_sec_10_has_scope_permission_hooks_and_department_validate(self):
        with _isolated_modules():
            etr = _load_real(
                "construction.services.execution_tree_rules", "construction/services/execution_tree_rules.py"
            )
            proj = etr.extract_hook_projection(
                (ROOT / "construction" / "hooks.py").read_text(encoding="utf-8"),
                filename="construction/hooks.py",
            )
            etr.validate_hook_projection("construction", proj)

        hp = proj["has_permission"]
        self.assertNotIn("*", hp)
        self.assertNotIn("Project", hp)
        for dt in _ORIGINAL_HOOK_ENV:
            self.assertEqual(hp.get(dt), "construction.overrides.scope_enforcement.has_scope_permission")

        fmap = _make_frappe_stub("worker@example.com")
        frappe_mod = fmap["frappe"]
        frappe_mod.db.get_single_value = lambda dt, f: 1 if f == "enable_scope_context" else None
        frappe_mod.get_roles = lambda u=None: ["Projects User"]

        stored_rows = {}
        cc_bounds = {
            "CC-ROOT": {"lft": 1, "rgt": 10},
            "CC-CHILD": {"lft": 2, "rgt": 5},
            "CC-OTHER": {"lft": 11, "rgt": 20},
        }
        proj_companies = {"PROJ-1": "Elrefae", "PROJ-2": "OtherCo"}

        def fake_get_value(dt, name, field, as_dict=False):
            if dt == "Project":
                return proj_companies.get(name)
            if dt == "Cost Center":
                return cc_bounds.get(name)
            if dt == "Branch":
                return "Elrefae"
            return stored_rows.get((dt, name))

        frappe_mod.db.get_value = fake_get_value
        frappe_mod.db.has_column = lambda dt, col: col in ("company", "project", "cost_center", "department")

        scope_doc = types.SimpleNamespace(
            company="Elrefae",
            project="PROJ-1",
            cost_center="CC-ROOT",
            department="Civil",
        )
        scope_api_stub = types.ModuleType("construction.api.scope_context_api")
        scope_api_stub.get_user_scope_context = lambda u=None: scope_doc
        scope_api_stub.get_allowed_scope_dimensions = lambda u=None: {}

        with _isolated_modules({**fmap, "construction.api.scope_context_api": scope_api_stub}):
            _load_real("construction.overrides.scope_query", "construction/overrides/scope_query.py")
            se = _load_real(
                "construction.overrides.scope_enforcement", "construction/overrides/scope_enforcement.py"
            )

            self.assertTrue(se.has_scope_permission(None, "read", "worker@example.com"))

            good_doc = types.SimpleNamespace(
                doctype="Sales Order",
                name="SO-1",
                company="Elrefae",
                project="PROJ-1",
                cost_center="CC-CHILD",
                department="Civil",
                is_new=lambda: False,
            )
            self.assertTrue(se.has_scope_permission(good_doc, "read", "worker@example.com"))

            bad_dept = types.SimpleNamespace(**{**good_doc.__dict__, "department": "MEP"})
            self.assertFalse(se.has_scope_permission(bad_dept, "read", "worker@example.com"))

            bad_cc = types.SimpleNamespace(**{**good_doc.__dict__, "cost_center": "CC-OTHER"})
            self.assertFalse(se.has_scope_permission(bad_cc, "read", "worker@example.com"))

            # Tampered in-memory doc (fields blank) must still fail via stored DB scope values
            stored_rows[("Sales Order", "SO-TAMPER")] = {"company": "OtherCo"}
            tampered = types.SimpleNamespace(doctype="Sales Order", name="SO-TAMPER", is_new=lambda: False)
            self.assertFalse(se.has_scope_permission(tampered, "read", "worker@example.com"))
            for ptype in ("write", "delete", "cancel"):
                self.assertFalse(se.has_scope_permission(bad_dept, ptype, "worker@example.com"))

            # Unsaved creates defer to validate() for localized PermissionError messages
            new_bad = types.SimpleNamespace(**{**bad_dept.__dict__, "is_new": lambda: True})
            self.assertTrue(se.has_scope_permission(new_bad, "create", "worker@example.com"))
            self.assertFalse(se.has_scope_permission(new_bad, "read", "worker@example.com"))

            # SEC-10: validate enforces department boundary
            with self.assertRaises(_PermissionError):
                se.validate(bad_dept, "validate")

    def test_sec_05_wbs_health_check_requires_authorization(self):
        fmap = _make_frappe_stub("Guest")
        frappe_mod = fmap["frappe"]

        with _isolated_modules(fmap):
            health = _load_real(
                "construction.services.boq_wbs_health", "construction/services/boq_wbs_health.py"
            )

            with self.assertRaises(_PermissionError):
                health.run_wbs_health_check()

            frappe_mod.session.user = "engineer@example.com"
            frappe_mod.get_roles = lambda u=None: ["Site Engineer"]
            frappe_mod.has_permission = lambda *a, **kw: False
            with self.assertRaises(_PermissionError):
                health.run_wbs_health_check()
            with self.assertRaises(_PermissionError):
                health.run_wbs_health_check(boq_header="BOQ-1")

            frappe_mod.has_permission = lambda dt, ptype="read", doc=None, user=None: (
                dt == "BOQ Header" and doc == "BOQ-1"
            )
            res = health.run_wbs_health_check(boq_header="BOQ-1")
            self.assertEqual(res["boq_header"], "BOQ-1")

            frappe_mod.get_roles = lambda u=None: ["System Manager"]
            frappe_mod.has_permission = lambda *a, **kw: False
            res_sm = health.run_wbs_health_check()
            self.assertTrue(res_sm["healthy"])

    def test_sec_06_boq_permissions_blank_company_fails_closed(self):
        fmap = _make_frappe_stub("qs@example.com")
        frappe_mod = fmap["frappe"]
        frappe_mod.db.get_single_value = lambda dt, f: 1
        frappe_mod.db.get_value = lambda dt, name, field, as_dict=False: (
            "PROJ-1" if dt == "BOQ Header" else None
        )
        scope_api_stub = types.ModuleType("construction.api.scope_context_api")
        scope_api_stub.get_user_scope_context = lambda u=None: types.SimpleNamespace(
            company="Elrefae", project=None
        )

        with _isolated_modules({**fmap, "construction.api.scope_context_api": scope_api_stub}):
            bp = _load_real(
                "construction.overrides.boq_permissions", "construction/overrides/boq_permissions.py"
            )
            self.assertFalse(bp._scope_allows(["BOQ-1"], "qs@example.com"))
            self.assertFalse(bp._scope_allows_header("PROJ-1", "qs@example.com"))

    def test_sec_07_and_sec_11_request_local_caches_and_boq_header_subquery(self):
        fmap = _make_frappe_stub("qs@example.com")
        frappe_mod = fmap["frappe"]
        col_calls = []
        frappe_mod.db.has_column = lambda dt, col: (
            col_calls.append((dt, col)) or (dt == "BOQ Header" and col == "project")
        )
        frappe_mod.db.get_single_value = lambda dt, f: 1 if f == "enable_scope_context" else None
        scope_api_stub = types.ModuleType("construction.api.scope_context_api")
        scope_api_stub.get_user_scope_context = lambda u=None: types.SimpleNamespace(
            company="Elrefae", cost_center=None, project=None, department=None
        )

        with _isolated_modules({**fmap, "construction.api.scope_context_api": scope_api_stub}):
            sq = _load_real("construction.overrides.scope_query", "construction/overrides/scope_query.py")

            # SEC-07: caches live on frappe.local, isolated when frappe.local changes
            sq._has_column("BOQ Header", "project")
            sq._has_column("BOQ Header", "project")
            self.assertEqual(len(col_calls), 1)
            frappe_mod.local = types.SimpleNamespace()
            sq._has_column("BOQ Header", "project")
            self.assertEqual(len(col_calls), 2)

            # SEC-11: BOQ Header without company column gets Project company subquery
            cond = sq.add_scope_conditions("qs@example.com", "BOQ Header")
            self.assertIn(
                "`tabBOQ Header`.`project` IN (SELECT `name` FROM `tabProject` WHERE `company` = 'Elrefae')",
                cond,
            )

    def test_sec_08_user_permission_cache_invalidation_hook_and_handler(self):
        with _isolated_modules():
            etr = _load_real(
                "construction.services.execution_tree_rules", "construction/services/execution_tree_rules.py"
            )
            proj = etr.extract_hook_projection(
                (ROOT / "construction" / "hooks.py").read_text(encoding="utf-8"),
                filename="construction/hooks.py",
                mode="events",
            )
        up_events = proj["doc_events"]["User Permission"]
        for ev in ("after_insert", "on_update", "on_trash"):
            self.assertEqual(up_events[ev], "construction.api.scope_context_api.on_user_permission_change")

        fmap = _make_frappe_stub("Administrator")
        frappe_mod = fmap["frappe"]
        deleted_vals = []
        deleted_prefixes = []
        frappe_mod.cache = lambda: types.SimpleNamespace(
            delete_value=lambda k: deleted_vals.append(k),
            delete_keys=lambda p: deleted_prefixes.append(p),
        )
        scope_val_stub = types.ModuleType("construction.construction.utils.scope_validation")
        scope_val_stub.validate_scope_dimensions = lambda *a, **kw: None

        with _isolated_modules({**fmap, "construction.construction.utils.scope_validation": scope_val_stub}):
            sca = _load_real("construction.api.scope_context_api", "construction/api/scope_context_api.py")
            doc = types.SimpleNamespace(
                user="new_user@example.com",
                get_doc_before_save=lambda: types.SimpleNamespace(user="old_user@example.com"),
            )
            sca.on_user_permission_change(doc, "on_update")
            self.assertIn("scope_hierarchy:new_user@example.com", deleted_vals)
            self.assertIn("scope_hierarchy:old_user@example.com", deleted_vals)
            self.assertTrue(deleted_prefixes)

    def test_f02_f03_f13_docstrings_comments_and_dynamic_date_default(self):
        reg_text = (ROOT / "construction" / "services" / "ipc_register.py").read_text(encoding="utf-8")
        self.assertIn("only legacy/opening certificates without item snapshot rows fall", reg_text)
        self.assertIn("Legacy or opening certificates that carry no item snapshot rows fall back", reg_text)

        hooks_text = (ROOT / "construction" / "hooks.py").read_text(encoding="utf-8")
        self.assertIn(
            '# VFC debug log gating — must load BEFORE vite_layout_controls and vfc_layout_engine\n    "/assets/construction/js/vfc_config.js?v=2"',
            hooks_text,
        )
        self.assertIn(
            '# Scope Context — report filter lock and dynamic sync\n    "/assets/construction/js/scope_context_report_filters.js?v=4"',
            hooks_text,
        )

        viewer_text = (
            ROOT
            / "construction"
            / "construction"
            / "page"
            / "bilingual_report_viewer"
            / "bilingual_report_viewer.js"
        ).read_text(encoding="utf-8")
        self.assertNotIn('"2026-01-01"', viewer_text)
        self.assertIn("default_from_date", viewer_text)

    def test_f09_ipc_api_parse_json_arg_throws_validation_error(self):
        fmap = _make_frappe_stub("qs@example.com")
        services_mod = types.ModuleType("construction.services")
        for sub in ("ipc_handoff", "ipc_invoice_bridge", "ipc_print", "ipc_service"):
            setattr(services_mod, sub, types.ModuleType("construction.services." + sub))

        with _isolated_modules(
            {
                **fmap,
                "construction.services": services_mod,
                "construction.services.ipc_handoff": services_mod.ipc_handoff,
                "construction.services.ipc_invoice_bridge": services_mod.ipc_invoice_bridge,
                "construction.services.ipc_print": services_mod.ipc_print,
                "construction.services.ipc_service": services_mod.ipc_service,
            }
        ):
            api = _load_real("construction.api.ipc_api", "construction/api/ipc_api.py")
            self.assertEqual(api._parse_json_arg('{"k": 1}'), {"k": 1})
            self.assertIsNone(api._parse_json_arg("   "))
            with self.assertRaises(_ValidationError) as ctx:
                api._parse_json_arg("{not valid json")
            self.assertIn("Invalid request parameters.", str(ctx.exception))

    def test_f10_tolerance_engine_raises_ipc_validation_error(self):
        with _isolated_modules():
            eng = _load_real("construction.services.ipc_engine", "construction/services/ipc_engine.py")

        cases = [
            (
                {"tolerance_reference_qty": "Bad Basis"},
                1,
                "unsupported_tolerance_reference_basis",
            ),
            (
                {},
                0,
                "non_positive_pricing_factor",
            ),
            (
                {"rate_treatment_beyond_tolerance": "Bad Treatment"},
                1,
                "unsupported_beyond_tolerance_rate_treatment",
            ),
            (
                {"increase_tolerance_pct": -5},
                1,
                "negative_tolerance_percentage",
            ),
        ]
        for policy, factor, expected_code in cases:
            with self.subTest(expected_code=expected_code):
                with self.assertRaises(eng.IPCValidationError) as ctx:
                    eng.evaluate_tolerance_ad04(
                        policy=policy,
                        original_qty=10,
                        baseline_lock_qty=10,
                        revised_approved_qty=10,
                        accepted_measured_cum_qty=10,
                        target_certified_cum_qty=10,
                        contract_unit_price=100,
                        factor=factor,
                    )
                self.assertEqual(ctx.exception.code, expected_code)

    def test_f11_financial_summary_bridge_requires_single_net_total_row(self):
        with _isolated_modules():
            eng = _load_real("construction.services.ipc_engine", "construction/services/ipc_engine.py")

        gross_row = {
            "component_type": "Gross Certified Work (Original)",
            "system_calculated_amount": "100.00",
            "owner_certified_amount": "100.00",
            "approved_amount": "100.00",
        }
        missing = eng.validate_financial_summary_bridge([gross_row])
        self.assertFalse(missing["has_net_total_row"])
        self.assertIsNone(missing["net_variance"])
        self.assertFalse(missing["is_balanced"])

        net_row = {
            "component_type": "Approved Net Payable",
            "system_calculated_amount": "0",
            "owner_certified_amount": "100.00",
            "approved_amount": "100.00",
        }
        balanced = eng.validate_financial_summary_bridge([gross_row, net_row])
        self.assertTrue(balanced["has_net_total_row"])
        self.assertEqual(balanced["net_variance"], Decimal("0.00"))
        self.assertTrue(balanced["is_balanced"])

        with self.assertRaises(eng.IPCValidationError) as ctx:
            eng.validate_financial_summary_bridge([gross_row, net_row, dict(net_row)])
        self.assertEqual(ctx.exception.code, "duplicate_net_total_row")

    def test_f12_ipc_register_redacts_sales_invoice_when_read_denied(self):
        fmap = _make_frappe_stub("cm@example.com")
        frappe_mod = fmap["frappe"]

        si_row_data = {
            "name": "SINV-001",
            "docstatus": 1,
            "posting_date": "2026-12-01",
            "company": "Elrefae",
            "customer": "Cust-1",
            "currency": "EGP",
            "party_account_currency": "EGP",
            "conversion_rate": "1",
            "grand_total": "1140.00",
            "base_grand_total": "1140.00",
            "net_total": "1000.00",
            "total_taxes_and_charges": "140.00",
            "disable_rounded_total": 1,
            "outstanding_amount": "500.00",
            "status": "Unpaid",
            "is_return": 0,
            "active_ipc_lock": "IPC Contract Certificate::IPCC-001",
        }
        cert_doc = _AttrDict(
            {
                "doctype": "IPC Contract Certificate",
                "name": "IPCC-001",
                "company": "Elrefae",
                "project": "PROJ-1",
                "customer": "Cust-1",
                "currency": "EGP",
                "contract_reference": "CR-1",
                "lead_commercial_profile": "PROF-1",
                "lead_boq_header": "BOQ-1",
                "sequence_no": 1,
                "certificate_number": "IPC-001",
                "period_start": "2026-12-01",
                "period_end": "2026-12-31",
                "cutoff_date": "2026-12-31",
                "status": "Commercial Approved",
                "invoicing_status": "Invoiced",
                "is_opening_baseline": 0,
                "linked_sales_invoice": "SINV-001",
                "active_invoice_lock": "SINV-001",
                "approved_net_payable": "1140.00",
                "prices_include_vat_snapshot": 0,
                "rounding_precision_snapshot": 2,
                "rounding_mode_snapshot": "ROUND_HALF_UP",
                "members": [],
                "financial_summary": [
                    _AttrDict(
                        {
                            "component_type": "Gross Certified Work (Original)",
                            "direction": "Addition",
                            "approved_amount": "1000.00",
                        }
                    ),
                    _AttrDict(
                        {
                            "component_type": "VAT Added",
                            "direction": "Addition",
                            "approved_amount": "140.00",
                        }
                    ),
                    _AttrDict(
                        {
                            "component_type": "Approved Net Payable",
                            "direction": "Net Total",
                            "approved_amount": "1140.00",
                        }
                    ),
                ],
            }
        )
        profile_doc = _AttrDict(
            {
                "name": "PROF-1",
                "contract_type": "Standard",
                "rounding_precision": 2,
                "rounding_mode": "ROUND_HALF_UP",
                "negative_ipc_invoicing_enabled": 0,
                "rounding_tolerance": "0",
            }
        )

        get_all_si_calls = []

        def fake_has_permission(dt, ptype="read", doc=None, user=None):
            if dt == "Sales Invoice":
                return (user or frappe_mod.session.user) == "fin@example.com"
            return True

        frappe_mod.has_permission = fake_has_permission
        frappe_mod.db.exists = lambda dt, name=None: (
            dt == "Contract Commercial Profile" and name == "PROF-1"
        )
        frappe_mod.db.get_value = lambda dt, name, field=None, as_dict=False: (
            dict(si_row_data)
            if dt == "Sales Invoice" and name == "SINV-001"
            else (
                {"total_contract_value": "1000.00", "total_revised_value": "1000.00"}
                if dt == "BOQ Header"
                else None
            )
        )
        frappe_mod.get_list = lambda dt, **kw: ["IPCC-001"] if dt == "IPC Contract Certificate" else []
        frappe_mod.get_doc = lambda dt, name=None: (
            cert_doc if dt == "IPC Contract Certificate" else profile_doc
        )
        frappe_mod.get_all = lambda dt, **kw: (
            get_all_si_calls.append(dt)
            or (
                [{"name": "SINV-001", "active_ipc_lock": "IPC Contract Certificate::IPCC-001"}]
                if dt == "Sales Invoice"
                else []
            )
        )

        bp_stub = types.ModuleType("construction.overrides.boq_permissions")
        bp_stub._cached_scope_dims = lambda u: {"company": "Elrefae", "project": "PROJ-1"}
        bp_stub._scope_allows = lambda h, u: True
        bp_stub._has_whole_ipc_wbs_visibility = lambda dt, d, u: True

        ip_stub = types.ModuleType("construction.services.ipc_print")
        ip_stub._resolve_print_policy_balances = lambda *a, **kw: (None, None, None)

        is_stub = types.ModuleType("construction.services.ipc_service")
        is_stub.APPROVED_IPC_STATUSES = frozenset({"Commercial Approved"})
        is_stub._enforce_authenticated_active_user = lambda: frappe_mod.session.user

        iib_stub = types.ModuleType("construction.services.ipc_invoice_bridge")
        iib_stub.format_ipc_tieout_reasons = lambda t: []

        with _isolated_modules(
            {
                **fmap,
                "construction.overrides.boq_permissions": bp_stub,
                "construction.services.ipc_print": ip_stub,
                "construction.services.ipc_service": is_stub,
                "construction.services.ipc_invoice_bridge": iib_stub,
            }
        ):
            _load_real("construction.services.ipc_engine", "construction/services/ipc_engine.py")
            reg = _load_real("construction.services.ipc_register", "construction/services/ipc_register.py")

            si, denied = reg._fetch_sales_invoice_snapshot("SINV-001", user="cm@example.com")
            self.assertIsNone(si)
            self.assertTrue(denied)

            payload_cm = reg.get_ipc_register_report_payload({"company": "Elrefae"})
            row_cm = payload_cm["rows"][0]
            self.assertEqual(get_all_si_calls, [])
            self.assertEqual(row_cm["ar_reconciliation_code"], "restricted")
            self.assertEqual(row_cm["ar_reconciliation_status"], "Permission Required")
            self.assertEqual(row_cm["reconciliation_notes"], "Not authorized")
            self.assertEqual(row_cm["has_reconciliation_mismatch"], 0)
            self.assertIsNone(row_cm["invoice_grand_total"])
            self.assertIsNone(row_cm["ar_invoice_total"])
            self.assertIsNone(row_cm["paid_amount"])
            self.assertIsNone(row_cm["outstanding_amount"])

            frappe_mod.session.user = "fin@example.com"
            payload_fin = reg.get_ipc_register_report_payload({"company": "Elrefae"})
            row_fin = payload_fin["rows"][0]
            self.assertEqual(row_fin["ar_reconciliation_code"], "reconciled")
            self.assertEqual(row_fin["invoice_grand_total"], "1140")
            self.assertEqual(row_fin["outstanding_amount"], "500")


if __name__ == "__main__":
    unittest.main(verbosity=2)
