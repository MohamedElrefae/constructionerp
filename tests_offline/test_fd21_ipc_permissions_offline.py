"""FD-21 F4 whole-IPC permission regressions (offline).

Confirms that governed IPC documents (Calculation, Adjustment, combined
Contract Certificate, members and snapshots via their parents) require full
villa scope in addition to WBS/header/scope permissions.  Exercises the real
``boq_permissions`` and ``project_location_access`` modules against the location
in-memory framework surface.
"""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


locmod = _load("fd21_locations_for_ipc_permissions", HERE / "test_fd21_locations_offline.py")

BOQ_PERMISSIONS_PATH = ROOT / "construction/overrides/boq_permissions.py"
ACCESS_PATH = ROOT / "construction/services/project_location_access.py"

_CLEANUP = (
    "frappe",
    "frappe.utils",
    "frappe.model",
    "frappe.model.db_query",
    "construction",
    "construction.services",
    "construction.services.project_location_rules",
    "construction.services.project_location_access",
    "construction.services.location_ipc_evidence",
    "construction.services.progress_measurement",
    "construction.services.feature_flags",
    "construction.services.boq_transactions",
    "construction.api",
    "construction.api.scope_context_api",
    "construction.overrides",
    "construction.overrides.boq_permissions",
)


class _IpcDoc(dict):
    def __init__(self, doctype: str, data: dict, *, is_new: bool = False):
        super().__init__(data)
        self.doctype = doctype
        self._is_new = is_new

    def __getattr__(self, key):
        if key.startswith("_"):
            raise AttributeError(key)
        if key == "doctype":
            return self.doctype
        return self.get(key)

    def is_new(self):
        return self._is_new

    def get(self, key, default=None):
        if key == "doctype":
            return self.doctype
        return super().get(key, default)


@contextlib.contextmanager
def _ipc_permission_runtime():
    env = locmod.Env()
    env.tables.update(
        {
            "IPC Calculation": {},
            "IPC Calculation Item": {},
            "IPC Adjustment": {},
            "IPC Adjustment Item": {},
            "IPC Contract Certificate": {},
            "IPC Contract Certificate Member": {},
            "IPC Measurement Snapshot": {},
        }
    )
    env.governed_headers = set()
    env.allowed_nodes_by_user = {}
    env.flags["enable_scope_context"] = 0
    runtime = locmod._Runtime(env)
    frappe = runtime.frappe
    frappe.db.get_single_value = lambda doctype, field: env.flags.get(field, 0)

    def get_value(doctype, name, fields="name", as_dict=False, **kwargs):
        if isinstance(name, str) and name in env.tables.get(doctype, {}):
            row = env.tables[doctype][name]
        elif isinstance(name, dict):
            rows = [r for r in env.tables.get(doctype, {}).values() if locmod._match(r, name)]
            row = rows[0] if rows else None
        else:
            row = None
        if not row:
            return None
        if isinstance(fields, list | tuple):
            payload = {field: row.get(field) for field in fields}
            return locmod._Doc(payload) if as_dict else [row.get(field) for field in fields]
        return row.get(fields) if not as_dict else locmod._Doc({fields: row.get(fields)})

    frappe.db.get_value = get_value

    def has_permission(doctype, ptype="read", doc=None, user=None, throw=False, **kwargs):
        user = user or frappe.session.user
        if user == "Administrator":
            return True
        name = doc.get("name") if hasattr(doc, "get") else (doc if isinstance(doc, str) else "")
        if doctype == "BOQ Header":
            allowed = bool(env.parent_allowed.get((user, name, ptype)))
        else:
            allowed = True
        if not allowed and throw:
            raise frappe.PermissionError("Not permitted.")
        return allowed

    frappe.has_permission = has_permission

    def get_doc(arg, name=None, for_update=False, **kwargs):
        if isinstance(arg, dict):
            doctype = arg.get("doctype")
            return _IpcDoc(doctype, arg, is_new=not bool(arg.get("name")))
        row = env.tables.get(arg, {}).get(name)
        if row is None:
            raise frappe.DoesNotExistError(f"{arg} {name}")
        return _IpcDoc(arg, copy.deepcopy(row), is_new=False)

    frappe.get_doc = get_doc

    construction = types.ModuleType("construction")
    construction.__path__ = []
    services = types.ModuleType("construction.services")
    services.__path__ = []
    api_pkg = types.ModuleType("construction.api")
    api_pkg.__path__ = []
    overrides = types.ModuleType("construction.overrides")
    overrides.__path__ = []
    frappe_model = types.ModuleType("frappe.model")
    frappe_model.__path__ = []
    frappe_db_query = types.ModuleType("frappe.model.db_query")

    class _DatabaseQuery:
        def __init__(self, doctype, user=None):
            self.doctype = doctype
            self.user = user or frappe.session.user

        def build_match_conditions(self):
            return ""

    frappe_db_query.DatabaseQuery = _DatabaseQuery
    frappe_model.db_query = frappe_db_query

    scope_api = types.ModuleType("construction.api.scope_context_api")
    scope_api.get_user_scope_context = lambda user=None: None
    feature_flags = types.ModuleType("construction.services.feature_flags")
    feature_flags.is_enabled = lambda name: bool(env.flags.get(name, 0))
    boq_transactions = types.ModuleType("construction.services.boq_transactions")
    boq_transactions.current_boq_sql = lambda query, values, **kwargs: frappe.db.sql(query, values, **kwargs)
    pm_stub = types.ModuleType("construction.services.progress_measurement")
    pm_stub._get_allowed_execution_nodes_for_user = lambda user: env.allowed_nodes_by_user.get(user)
    evidence_stub = types.ModuleType("construction.services.location_ipc_evidence")
    evidence_stub.governance_state = lambda header, locking=False: {
        "governed": header in env.governed_headers,
        "has_policy_history": header in env.governed_headers,
    }
    evidence_stub.is_governed_header = lambda header, locking=False: header in env.governed_headers

    modules = {
        "frappe": frappe,
        "frappe.utils": frappe.utils,
        "frappe.model": frappe_model,
        "frappe.model.db_query": frappe_db_query,
        "construction": construction,
        "construction.services": services,
        "construction.api": api_pkg,
        "construction.api.scope_context_api": scope_api,
        "construction.services.project_location_rules": locmod.rules,
        "construction.services.feature_flags": feature_flags,
        "construction.services.boq_transactions": boq_transactions,
        "construction.services.progress_measurement": pm_stub,
        "construction.services.location_ipc_evidence": evidence_stub,
        "construction.overrides": overrides,
    }
    for name, module in modules.items():
        if module is not None:
            sys.modules[name] = module
    try:
        boq_perm = _load("construction.overrides.boq_permissions", BOQ_PERMISSIONS_PATH)
        sys.modules["construction.overrides.boq_permissions"] = boq_perm
        access = _load("construction.services.project_location_access", ACCESS_PATH)
        sys.modules["construction.services.project_location_access"] = access
        services.project_location_access = access
        yield env, frappe, boq_perm, access
    finally:
        for name in _CLEANUP:
            sys.modules.pop(name, None)


def _seed(
    env,
    *,
    governed=("SA",),
    headers=("SA", "TA"),
    units=(("PLOC-SA-1", "SA-001", "SA"), ("PLOC-SA-2", "SA-002", "SA")),
):
    env.add_project()
    for header in headers:
        env.add_header(header)
        env.parent_allowed[("pm@example.test", header, "read")] = True
    for unit, code, header in units:
        env.add_unit(unit, code, header=header)
    env.governed_headers = set(governed)
    env.add_role("qs@example.test", "QS Engineer")
    env.add_role("pm@example.test", "Project Manager")
    env.add_role("site@example.test", "Site Engineer")
    env.add_role("finance@example.test", "Accountant")
    env.add_role("commercial@example.test", "Contracts Manager")
    for user in (
        "qs@example.test",
        "pm@example.test",
        "site@example.test",
        "finance@example.test",
        "commercial@example.test",
    ):
        for header in headers:
            env.parent_allowed[(user, header, "read")] = True


def _ipc_calc(env, name="IPC-SA-1", header="SA", *, snapshots=True, cert=None):
    env.tables["IPC Calculation"][name] = {
        "name": name,
        "doctype": "IPC Calculation",
        "boq_header": header,
        "project": "PRJ-1",
        "status": "Commercial Approved",
        "contract_certificate": cert,
    }
    if snapshots:
        env.tables["IPC Measurement Snapshot"][f"{name}-S1"] = {
            "name": f"{name}-S1",
            "parent": name,
            "parenttype": "IPC Calculation",
            "parentfield": "measurement_snapshots",
            "boq_item": "ITEM-1",
            "project_location": "PLOC-SA-1",
            "location_code_snapshot": "SA-001",
            "location_title_snapshot": "Villa 1",
            "execution_breakdown_node_id": None,
        }
    return _IpcDoc("IPC Calculation", env.tables["IPC Calculation"][name])


def test_whole_ipc_requires_full_villa_scope_for_partial_qs_and_restricted_site():
    with _ipc_permission_runtime() as (env, _frappe, boq_perm, access):
        _seed(env)
        doc = _ipc_calc(env)

        # Partial QS with unrestricted WBS must be denied the entire governed IPC.
        env.add_location_permission("qs@example.test", "PLOC-SA-1")
        access.clear_request_cache()
        assert env.allowed_nodes_by_user.get("qs@example.test") is None
        assert not boq_perm.has_boq_parent_permission(doc, "read", user="qs@example.test")
        assert not boq_perm._has_whole_ipc_wbs_visibility(doc, ["SA"], "qs@example.test")
        condition = boq_perm.boq_parent_query_conditions("qs@example.test", "IPC Calculation")
        assert "'SA'" not in condition
        assert "SA-001" not in condition and "Villa 1" not in condition
        assert "'TA'" in condition  # legitimate un-governed legacy header stays visible

        # Complete-header QS (all units assigned) regains full scope.
        env.add_location_permission("qs@example.test", "PLOC-SA-2")
        access.clear_request_cache()
        assert boq_perm.has_boq_parent_permission(doc, "read", user="qs@example.test")
        assert "'SA'" in boq_perm.boq_parent_query_conditions("qs@example.test", "IPC Calculation")

        # Revocation (removing one unit permission) closes access again.
        env.tables["User Permission"].pop("qs@example.test-PLOC-SA-2", None)
        access.clear_request_cache()
        assert not boq_perm.has_boq_parent_permission(doc, "read", user="qs@example.test")
        condition = boq_perm.boq_parent_query_conditions("qs@example.test", "IPC Calculation")
        assert "'SA'" not in condition

        # Restricted Site Engineer with one villa is denied whole governed IPC.
        env.add_location_permission("site@example.test", "PLOC-SA-1")
        access.clear_request_cache()
        assert not boq_perm.has_boq_parent_permission(doc, "read", user="site@example.test")


def test_combined_certificate_denies_when_one_member_header_is_inaccessible():
    with _ipc_permission_runtime() as (env, _frappe, boq_perm, access):
        _seed(
            env,
            governed=("SA", "TA"),
            headers=("SA", "TA"),
            units=(
                ("PLOC-SA-1", "SA-001", "SA"),
                ("PLOC-SA-2", "SA-002", "SA"),
                ("PLOC-TA-1", "TA-001", "TA"),
            ),
        )
        sa = _ipc_calc(env, "IPC-SA-1", "SA", cert="IPCC-1")
        ta = _ipc_calc(env, "IPC-TA-1", "TA", cert="IPCC-1")
        env.tables["IPC Contract Certificate"]["IPCC-1"] = {
            "name": "IPCC-1",
            "doctype": "IPC Contract Certificate",
            "project": "PRJ-1",
            "lead_boq_header": "SA",
            "contract_reference": "CTR-1",
            "status": "Commercial Approved",
        }
        env.tables["IPC Contract Certificate Member"]["IPCC-1-1"] = {
            "name": "IPCC-1-1",
            "parent": "IPCC-1",
            "parenttype": "IPC Contract Certificate",
            "parentfield": "members",
            "boq_header": "SA",
            "ipc_calculation": "IPC-SA-1",
        }
        env.tables["IPC Contract Certificate Member"]["IPCC-1-2"] = {
            "name": "IPCC-1-2",
            "parent": "IPCC-1",
            "parenttype": "IPC Contract Certificate",
            "parentfield": "members",
            "boq_header": "TA",
            "ipc_calculation": "IPC-TA-1",
        }
        cert = _IpcDoc("IPC Contract Certificate", env.tables["IPC Contract Certificate"]["IPCC-1"])

        # QS complete on SA, partial on TA -> combined certificate and TA member denied.
        env.add_location_permission("qs@example.test", *["PLOC-SA-1", "PLOC-SA-2"])
        env.add_location_permission("qs@example.test", "PLOC-TA-1")
        # Still partial on SA? No: SA complete, TA missing one of two? TA has only one unit; treat
        # partial by adding a second inaccessible TA unit.
        env.add_unit("PLOC-TA-2", "TA-002", header="TA")
        access.clear_request_cache()
        assert boq_perm.has_boq_parent_permission(sa, "read", user="qs@example.test")
        assert not boq_perm.has_boq_parent_permission(ta, "read", user="qs@example.test")
        assert not boq_perm.has_boq_parent_permission(cert, "read", user="qs@example.test")
        condition = boq_perm.boq_parent_query_conditions("qs@example.test", "IPC Contract Certificate")
        assert "TA" not in condition
        assert "TA-001" not in condition and "PLOC-TA-1" not in condition
        # Snapshot permission routes through parent calculation -> denied for hidden TA member.
        snapshot = env.tables["IPC Measurement Snapshot"]["IPC-TA-1-S1"]
        assert snapshot["parent"] == "IPC-TA-1"
        assert not boq_perm.has_boq_parent_permission(ta, "read", user="qs@example.test")


def test_finance_commercial_and_legacy_paths_preserved():
    with _ipc_permission_runtime() as (env, _frappe, boq_perm, access):
        _seed(env, governed=("SA",), headers=("SA", "TA"))
        governed_doc = _ipc_calc(env, "IPC-SA-1", "SA")
        for user in ("finance@example.test", "commercial@example.test", "pm@example.test"):
            access.clear_request_cache()
            assert boq_perm.has_boq_parent_permission(governed_doc, "read", user=user)
            assert "SA" in boq_perm.boq_parent_query_conditions(user, "IPC Calculation")

        # Truly legacy (un-governed, no location snapshots) IPC keeps prior access.
        env.governed_headers = set()
        legacy = _ipc_calc(env, "IPC-LEGACY", "TA", snapshots=False)
        env.add_location_permission("qs@example.test", "PLOC-SA-1")
        access.clear_request_cache()
        assert boq_perm.has_boq_parent_permission(legacy, "read", user="qs@example.test")


def test_adjustment_query_predicate_checks_original_and_replacement_references():
    with _ipc_permission_runtime() as (env, _frappe, boq_perm, access):
        _seed(env, governed=("SA", "TA"), headers=("SA", "TA"))
        env.add_location_permission("qs@example.test", "PLOC-SA-1")
        access.clear_request_cache()
        condition = boq_perm.boq_parent_query_conditions("qs@example.test", "IPC Adjustment")
        assert condition == "1=0"
        env.add_location_permission("qs@example.test", "PLOC-SA-2")
        access.clear_request_cache()
        condition = boq_perm.boq_parent_query_conditions("qs@example.test", "IPC Adjustment")
        assert "SA" in condition and "TA" not in condition
        assert "original_contract_certificate" in condition
        assert "replacement_ipc_calculation" in condition


def test_stored_parent_guard_uses_locked_current_read_for_current_documents():
    """A service-loaded locking doc must keep its stored-row re-read current.

    Under a stale REPEATABLE READ snapshot a newly committed Progress
    Measurement could otherwise appear missing during permission evaluation;
    the guard must forward for_update from the loaded document flags.
    """
    with _ipc_permission_runtime() as (env, frappe, boq_perm, access):
        _seed(env, governed=("SA",), headers=("SA",))
        env.add_location_permission("qs@example.test", "PLOC-SA-1")
        env.add_location_permission("qs@example.test", "PLOC-SA-2")
        doc = _ipc_calc(env, "IPC-SA-1", "SA", snapshots=False)
        doc.flags = types.SimpleNamespace(for_update=True)
        calls = []
        original_get_doc = frappe.get_doc

        def capture_get_doc(arg, name=None, for_update=False, **kwargs):
            calls.append((arg, name, for_update))
            return original_get_doc(arg, name, for_update=for_update, **kwargs)

        frappe.get_doc = capture_get_doc
        try:
            access.clear_request_cache()
            assert boq_perm.has_boq_parent_permission(doc, "read", user="qs@example.test")
            assert ("IPC Calculation", "IPC-SA-1", True) in calls
            calls.clear()
            doc.flags = types.SimpleNamespace(for_update=False)
            assert boq_perm.has_boq_parent_permission(doc, "read", user="qs@example.test")
            assert ("IPC Calculation", "IPC-SA-1", False) in calls
        finally:
            frappe.get_doc = original_get_doc
