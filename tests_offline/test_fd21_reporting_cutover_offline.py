"""FD-21 F5 offline acceptance: scoped reporting, exports, audit and cutover.

Exercises the real production services/API against the isolated in-memory
Frappe surface: location_matrix, location_matrix_api, boq_rollup_audit,
boq_export_service, location_cutover, real project_location_access and the
File download permission guard.  Live MariaDB/DocPerm/Desk browser checks and
native reportview/HTTP download paths remain authored in the gated integration
suite and were not executed here.
"""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import json
import os
import sys
import tempfile
import types
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


fd21m = _load_module("fd21m_for_f5_tests", HERE / "test_fd21_measurement_offline.py")

ROLLUP_AUDIT_PATH = ROOT / "construction/services/boq_rollup_audit.py"
CUTOVER_PATH = ROOT / "construction/services/location_cutover.py"
EXPORT_SERVICE_PATH = ROOT / "construction/services/boq_export_service.py"
SANITIZER_PATH = ROOT / "construction/construction/utils/export_sanitizer.py"
PRICING_PATH = ROOT / "construction/services/boq_pricing.py"
ACCESS_PATH = ROOT / "construction/services/project_location_access.py"
RULES_PATH = ROOT / "construction/services/project_location_rules.py"
FILE_PERMISSIONS_PATH = ROOT / "construction/overrides/file_permissions.py"

_EXTRA_MODULES = (
    "construction.services.boq_rollup_audit",
    "construction.services.location_cutover",
    "construction.services.boq_export_service",
    "construction.services.project_location_rules",
    "construction.services.project_location_access",
    "construction.services.boq_pricing",
    "construction.construction.utils",
    "construction.construction.utils.export_sanitizer",
    "construction.overrides",
    "construction.overrides.boq_permissions",
    "construction.overrides.file_permissions",
)


def _project_company(env, project):
    row = env.tables.get("Project", {}).get(project, {})
    return row.get("company")


def _scope_allows(env, project, user):
    if user == "Administrator":
        return True
    roles = set(env.roles_by_user.get(user, []))
    if "System Manager" in roles:
        return True
    if not env.settings.get("enable_scope_context"):
        return True
    scope = env.scope_context_by_user.get(user)
    if not scope:
        return False
    if getattr(scope, "project", None) and scope.project != project:
        return False
    company = _project_company(env, project)
    if getattr(scope, "company", None) and company and scope.company != company:
        return False
    return True


@contextlib.contextmanager
def _f5_runtime():
    with fd21m._runtime_context() as rt:
        env = rt.env
        frappe = rt.frappe
        env.tables.setdefault("File", {})
        if not hasattr(frappe, "_dict"):
            frappe._dict = lambda data=None, **kwargs: fd21m._Doc(data or kwargs)
        env.scope_context_by_user = {}
        env.ebs_permissions = {}
        env.denied_parent = set()
        env.active_export_files = []
        tmpdir = tempfile.mkdtemp(prefix="fd21-f5-offline-")
        orig_get_doc = frappe.get_doc

        def _scope_context(user=None):
            return env.scope_context_by_user.get(user or frappe.session.user)

        scope_api = sys.modules.get("construction.api.scope_context_api")
        if scope_api is not None:
            scope_api.get_user_scope_context = _scope_context
        rt.pm.get_user_scope_context = _scope_context

        def has_permission(doctype, ptype="read", doc=None, user=None, throw=False, **kwargs):
            user = user or frappe.session.user
            allowed = True
            if user == "Guest":
                allowed = False
            elif user != "Administrator":
                roles = set(env.roles_by_user.get(user, []))
                if doctype in env.failed_permissions:
                    allowed = False
                if (user, doctype) in env.failed_permissions:
                    allowed = False
                if doctype in ("Project", "BOQ Header"):
                    name = doc.get("name") if hasattr(doc, "get") else doc
                    project = name if doctype == "Project" else None
                    if doctype == "BOQ Header":
                        row = env.tables.get("BOQ Header", {}).get(name)
                        project = row.get("project") if row else None
                    if not project or not _scope_allows(env, project, user):
                        allowed = False
                if doctype == "BOQ Header" and ptype == "export":
                    if not roles.intersection(
                        {
                            "Site Engineer",
                            "QS Engineer",
                            "Project Manager",
                            "Construction Owner",
                            "Contracts Manager",
                            "Accountant",
                            "Accounts Manager",
                            "System Manager",
                        }
                    ):
                        allowed = False
            if not allowed and throw:
                raise frappe.PermissionError("Not permitted.")
            return allowed

        frappe.has_permission = has_permission
        frappe.permissions = types.SimpleNamespace(
            get_user_permissions=lambda user=None: (
                {
                    "Execution Breakdown Node": [
                        {"doc": node, "applicable_for": None}
                        for node in sorted(env.ebs_permissions[user or frappe.session.user])
                    ]
                }
                if (user or frappe.session.user) in env.ebs_permissions
                else {}
            )
        )

        child_field_map = {
            "IPC Calculation": {
                "items": "IPC Calculation Item",
                "financial_summary": "IPC Financial Summary",
                "measurement_snapshots": "IPC Measurement Snapshot",
                "deduction_lines": "IPC Deduction Line",
                "invoice_link_audit": "IPC Invoice Link Audit",
            },
            "IPC Contract Certificate": {
                "members": "IPC Contract Certificate Member",
                "financial_summary": "IPC Financial Summary",
                "deduction_lines": "IPC Deduction Line",
            },
            "Payment Entry": {
                "references": "Payment Entry Reference",
                "deductions": "Payment Entry Deduction",
            },
            "Sales Invoice": {"ipc_summary": "Sales Invoice IPC Summary"},
        }

        def get_doc(arg, name=None, for_update=False, **kwargs):
            if isinstance(arg, dict):
                data = dict(arg)
                if data.get("doctype") == "File":
                    data.setdefault("owner", env.user)
                return orig_get_doc(data)
            doc = orig_get_doc(arg, name=name, for_update=for_update, **kwargs)
            if arg in child_field_map and name:
                for field, child_doctype in child_field_map[arg].items():
                    rows = [
                        copy.deepcopy(dict(row))
                        for row in env.tables.get(child_doctype, {}).values()
                        if row.get("parent") == name
                        and (not row.get("parenttype") or row.get("parenttype") == arg)
                    ]
                    rows.sort(key=lambda row: (int(row.get("idx") or 0), str(row.get("name") or "")))
                    setattr(
                        doc,
                        field,
                        [fd21m._FakeChild(env, row) for row in rows],
                    )
            return doc

        frappe.get_doc = get_doc
        frappe.get_site_path = lambda *parts: os.path.join(tmpdir, *parts)
        env.local.lang = "en"
        env.local.response = {}
        frappe.response = env.local.response

        construction = sys.modules["construction"]
        services = sys.modules["construction.services"]
        overrides = types.ModuleType("construction.overrides")
        overrides.__path__ = []
        boq_permissions = types.ModuleType("construction.overrides.boq_permissions")

        def has_boq_parent_permission(doc, ptype, user=None, **kwargs):
            user = user or frappe.session.user
            if user == "Administrator":
                return True
            header = doc.get("boq_header") if hasattr(doc, "get") else None
            if doc.doctype == "BOQ Header":
                header = doc.get("name")
            project = doc.get("project") if hasattr(doc, "get") else None
            row = env.tables.get("BOQ Header", {}).get(header)
            if not row:
                return False
            project = row.get("project")
            if not project:
                return False
            if (user, header, ptype) in env.denied_parent:
                return False
            return _scope_allows(env, project, user)

        boq_permissions.has_boq_parent_permission = has_boq_parent_permission
        boq_permissions.boq_parent_query_conditions = lambda user, doctype=None: ""
        boq_permissions.scope_allows_project = lambda project, user=None: _scope_allows(
            env, project, user or frappe.session.user
        )
        boq_permissions._scope_allows = lambda headers, user=None: all(
            _scope_allows(env, header, user or frappe.session.user) for header in headers or ()
        )
        boq_permissions._has_whole_ipc_wbs_visibility = lambda doc, headers, user=None: True
        boq_permissions._cached_scope_dims = lambda user=None: {}
        construction.overrides = overrides
        for name, module in {
            "construction.overrides": overrides,
            "construction.overrides.boq_permissions": boq_permissions,
        }.items():
            sys.modules[name] = module

        rules_mod = _load_module("fd21_f5_location_rules", RULES_PATH)
        sys.modules["construction.services.project_location_rules"] = rules_mod
        access_mod = _load_module("fd21_f5_access", ACCESS_PATH)
        sys.modules["construction.services.project_location_access"] = access_mod
        services.project_location_access = access_mod
        rt.matrix.access = access_mod
        rt.access = access_mod

        # Export/download guard loads the real module.
        file_perm_mod = _load_module("fd21_f5_file_permissions", FILE_PERMISSIONS_PATH)
        sys.modules["construction.overrides.file_permissions"] = file_perm_mod

        # Load real BOQ audit, cutover, pricing, sanitizer and export service.
        valuation_stub = sys.modules.get("construction.services.boq_valuation")
        if valuation_stub is not None:
            valuation_stub.evaluate_item_revised_value = lambda item: 0
        rollup_mod = _load_module("fd21_f5_rollup_audit", ROLLUP_AUDIT_PATH)
        sys.modules["construction.services.boq_rollup_audit"] = rollup_mod
        cutover_mod = _load_module("fd21_f5_location_cutover", CUTOVER_PATH)
        sys.modules["construction.services.location_cutover"] = cutover_mod

        utils_pkg = types.ModuleType("construction.construction.utils")
        utils_pkg.__path__ = []
        sys.modules.setdefault("construction.construction", types.ModuleType("construction.construction"))
        sys.modules["construction.construction.utils"] = utils_pkg
        sanitizer_mod = _load_module("fd21_f5_sanitizer", SANITIZER_PATH)
        sys.modules["construction.construction.utils.export_sanitizer"] = sanitizer_mod
        pricing_mod = _load_module("fd21_f5_boq_pricing", PRICING_PATH)
        sys.modules["construction.services.boq_pricing"] = pricing_mod
        export_mod = _load_module("fd21_f5_export_service", EXPORT_SERVICE_PATH)
        sys.modules["construction.services.boq_export_service"] = export_mod

        ipc_loaded_modules = []

        def _load_real_ipc_module(module_name, relative_path):
            spec = importlib.util.spec_from_file_location(module_name, ROOT / relative_path)
            module = importlib.util.module_from_spec(spec)
            assert spec.loader is not None
            sys.modules[module_name] = module
            ipc_loaded_modules.append(module_name)
            spec.loader.exec_module(module)
            return module

        real_valuation = _load_real_ipc_module(
            "construction.services.boq_valuation", "construction/services/boq_valuation.py"
        )
        real_valuation.evaluate_item_revised_value = lambda item: 0
        services.boq_valuation = real_valuation
        real_engine = _load_real_ipc_module(
            "construction.services.ipc_engine", "construction/services/ipc_engine.py"
        )
        services.ipc_engine = real_engine
        quantity_revisions_stub = types.ModuleType("construction.services.quantity_revisions")
        quantity_revisions_stub.compute_file_sha256 = lambda *a, **k: "0" * 64
        quantity_revisions_stub.validate_private_pdf_attachment = lambda *a, **k: None
        sys.modules["construction.services.quantity_revisions"] = quantity_revisions_stub
        ipc_loaded_modules.append("construction.services.quantity_revisions")
        services.quantity_revisions = quantity_revisions_stub
        boq_transactions_stub = sys.modules.get("construction.services.boq_transactions")
        if boq_transactions_stub is not None and not hasattr(boq_transactions_stub, "lock_boq_header"):
            boq_transactions_stub.lock_boq_header = lambda *a, **k: None
        _load_real_ipc_module(
            "construction.services.ipc_deductions", "construction/services/ipc_deductions.py"
        )
        _load_real_ipc_module(
            "construction.services.location_ipc_evidence",
            "construction/services/location_ipc_evidence.py",
        )
        _load_real_ipc_module("construction.services.ipc_handoff", "construction/services/ipc_handoff.py")
        real_ipc_service = _load_real_ipc_module(
            "construction.services.ipc_service", "construction/services/ipc_service.py"
        )
        services.ipc_service = real_ipc_service
        _load_real_ipc_module(
            "construction.services.ipc_invoice_bridge",
            "construction/services/ipc_invoice_bridge.py",
        )
        _load_real_ipc_module("construction.services.ipc_print", "construction/services/ipc_print.py")
        real_ipc_register = _load_real_ipc_module(
            "construction.services.ipc_register", "construction/services/ipc_register.py"
        )
        services.ipc_register = real_ipc_register

        workspace = {
            "env": env,
            "frappe": frappe,
            "matrix": rt.matrix,
            "matrix_api": rt.matrix_api,
            "pm": rt.pm,
            "policy": rt.policy,
            "access": access_mod,
            "rules": rules_mod,
            "audit": rollup_mod,
            "cutover": cutover_mod,
            "export": export_mod,
            "file_permissions": file_perm_mod,
            "ipc_service": real_ipc_service,
            "ipc_register": real_ipc_register,
            "tmpdir": tmpdir,
        }
        try:
            yield types.SimpleNamespace(**workspace)
        finally:
            for name in _EXTRA_MODULES:
                sys.modules.pop(name, None)
            for name in ipc_loaded_modules:
                sys.modules.pop(name, None)
            for name in ("construction.construction.utils.export_sanitizer",):
                sys.modules.pop(name, None)


def _reset_access(runtime):
    runtime.access.clear_request_cache()
    if hasattr(runtime.frappe.local, "_boq_perm_scope_dims"):
        delattr(runtime.frappe.local, "_boq_perm_scope_dims")


def _file_doc_stub(row):
    class _DocStub(dict):
        def __getattr__(self, key):
            if key == "is_new":
                return lambda: False
            if key in self:
                return self[key]
            raise AttributeError(key)

        def get(self, key, default=None):
            return super().get(key, default)

        def is_new(self):
            return False

    return _DocStub(row)


def _allow_scope(runtime, *users, project="PRJ-1", company="CO-1"):
    for user in users:
        runtime.env.scope_context_by_user[user] = types.SimpleNamespace(project=project, company=company)


def _add_location_permissions(env, user, unit_names):
    for name in unit_names:
        env.tables["User Permission"][f"{user}-{name}"] = {
            "name": f"UP-{user}-{name}",
            "user": user,
            "allow": "Project Location",
            "for_value": name,
            "applicable_for": None,
        }


def _revoke_location_permission(env, user, unit_name):
    env.tables["User Permission"].pop(f"{user}-{unit_name}", None)


def _add_identity_users(runtime):
    env = runtime.env
    env.add_user("qs@example.test", "QS Engineer", qs_project="PRJ-1")
    env.add_user("qs_partial@example.test", "QS Engineer", qs_project="PRJ-1")
    env.add_user("finance@example.test", "Accountant")
    env.add_user("site_a@example.test", "Site Engineer")
    env.add_user("site_b@example.test", "Site Engineer")
    env.add_user("site_partial@example.test", "Site Engineer")
    env.add_user("contracts@example.test", "Contracts Manager")
    _allow_scope(
        runtime,
        "qs@example.test",
        "qs_partial@example.test",
        "finance@example.test",
        "site_a@example.test",
        "site_b@example.test",
        "site_partial@example.test",
        "contracts@example.test",
    )


def _seed_91_project(runtime, *, enable_scope=False, with_ebs=False):
    env = runtime.env
    env.settings["enable_scope_context"] = 1 if enable_scope else 0
    env.add_project("PRJ-1", company="CO-1")
    _add_identity_users(runtime)
    for header in ("SA", "TA", "TB"):
        env.add_header(header, project="PRJ-1", status="Locked", enabled=1)
    env.tables["BOQ Header"]["SA"]["expected_physical_unit_count"] = 72
    env.tables["BOQ Header"]["TA"]["expected_physical_unit_count"] = 9
    env.tables["BOQ Header"]["TB"]["expected_physical_unit_count"] = 10
    for key, header, unit_count, item_name, item_uom, stage, plan in (
        ("SA", "SA", 72, "ITEM-SA", "m3", "STG-SA", "2.00"),
        ("TA", "TA", 9, "ITEM-TA", "m3", "STG-TA", "5.00"),
        ("TB", "TB", 10, "ITEM-TB", "m2", "STG-TB", "3.00"),
    ):
        env.add_item(item_name, header=header, unit=item_uom, quantity="200", has_stages=1)
        env.tables["BOQ Item"][item_name]["cost_item"] = f"{key} concrete"
        env.add_stage(stage, item_name, "200", code=f"{key} stage")
        if with_ebs:
            node = f"EBS-{key}"
            env.tables["Execution Breakdown Node"][node] = {
                "name": node,
                "project": "PRJ-1",
                "title": f"{key} EBS",
                "ebs_code": f"EB-{key}",
                "parent_node": None,
                "is_group": 0,
                "disabled": 0,
            }
            env.tables["BOQ Item Stage"][stage]["execution_node"] = node
        policy = f"LMP-{key}"
        env.add_policy(
            policy,
            header,
            item_name,
            stage,
            "Location Based",
            version=1,
            status="Active",
            effective_date="2026-12-01",
        )
        for idx in range(1, unit_count + 1):
            loc_name = f"PLOC-{key}-{idx:03d}"
            code = f"{key}-{idx:03d}"
            env.add_unit(
                loc_name,
                code,
                header=header,
                title_en=f"{key} Villa {idx}",
                title_ar=f"فيلا {key} {idx}",
            )
            env.unit_plans[(item_name, stage, loc_name)] = plan
    return {
        "SA": ("ITEM-SA", "STG-SA"),
        "TA": ("ITEM-TA", "STG-TA"),
        "TB": ("ITEM-TB", "STG-TB"),
    }


def _add_accepted_pm(
    runtime,
    header,
    item,
    stage,
    rows,
    *,
    date_value="2026-12-14",
    accepted_on="2026-12-14 12:00:00",
    status="Accepted",
    measurement_type="Regular Period",
    pm_name=None,
    cutoff=None,
):
    env = runtime.env
    env.seq += 1
    name = pm_name or f"PM-{header}-{env.seq:05d}"
    env.tables["Progress Measurement"][name] = {
        "name": name,
        "doctype": "Progress Measurement",
        "project": "PRJ-1",
        "boq_header": header,
        "measurement_type": measurement_type,
        "measurement_date": date_value,
        "period_cutoff_date": cutoff or date_value,
        "status": status,
        "is_system_opening": 0,
        "imported_on": None,
        "qs_accepted_on": accepted_on if status == "Accepted" else None,
        "creation": date_value + " 08:00:00",
        "modified": date_value + " 08:00:00",
        "notes": "",
    }
    for idx, row in enumerate(rows, start=1):
        env.seq += 1
        line_name = row.get("line_name") or f"PML-{env.seq:05d}"
        qty = str(row.get("qty", "0.00"))
        env.tables["Progress Measurement Line"][line_name] = {
            "name": line_name,
            "parent": name,
            "parenttype": "Progress Measurement",
            "parentfield": "lines",
            "doctype": "Progress Measurement Line",
            "idx": idx,
            "boq_item": item,
            "boq_item_stage": stage,
            "project_location": row.get("location"),
            "location_ref": row.get("location_ref", ""),
            "execution_node": row.get("execution_node"),
            "entry_mode": row.get("entry_mode", "Cumulative"),
            "entered_value": float(qty),
            "entered_value_raw": row.get("raw", qty),
            "is_explicit_zero": 1 if Decimal(qty) == 0 else 0,
            "previous_accepted_qty": float(row.get("previous", "0.00")),
            "period_qty_delta": float(qty),
            "resulting_cumulative_qty": float(row.get("resulting", qty)),
            "measurement_policy_version": row.get("policy_version", 1),
            "percent_retention": row.get("percent_retention", 0),
            "retention_is_explicit": 0,
            "retention_note_ref": row.get("retention_note_ref", ""),
            "remarks": row.get("remarks", ""),
        }
    return name


def _seed_91_measurements(runtime, mapping):
    env = runtime.env
    sa_item, sa_stage = mapping["SA"]
    ta_item, ta_stage = mapping["TA"]
    tb_item, tb_stage = mapping["TB"]
    sa_rows = [
        {"location": f"PLOC-SA-{idx:03d}", "qty": "1.00", "location_ref": f"SA-{idx:03d}"}
        for idx in range(1, 6)
    ]
    _add_accepted_pm(runtime, "SA", sa_item, sa_stage, sa_rows, pm_name="PM-SA-REG")
    _add_accepted_pm(
        runtime,
        "TA",
        ta_item,
        ta_stage,
        [
            {"location": "PLOC-TA-001", "qty": "5.00", "location_ref": "TA-001"},
            {"location": "PLOC-TA-002", "qty": "5.00", "location_ref": "TA-002"},
        ],
        pm_name="PM-TA-REG",
    )
    _add_accepted_pm(
        runtime,
        "TB",
        tb_item,
        tb_stage,
        [{"location": "PLOC-TB-001", "qty": "3.00", "location_ref": "TB-001"}],
        pm_name="PM-TB-REG",
    )
    env.tables["BOQ Item"][sa_item]["quantity_executed"] = 5.0
    env.tables["BOQ Item"][ta_item]["quantity_executed"] = 10.0
    env.tables["BOQ Item"][tb_item]["quantity_executed"] = 3.0
    env.tables["BOQ Item Stage"][sa_stage]["measured_executed_qty"] = 5.0
    env.tables["BOQ Item Stage"][ta_stage]["measured_executed_qty"] = 10.0
    env.tables["BOQ Item Stage"][tb_stage]["measured_executed_qty"] = 3.0
    for line in env.tables["Progress Measurement Line"].values():
        line["resulting_cumulative_qty"] = line["period_qty_delta"]


def _assign_site_scopes(env):
    sa_units = [f"PLOC-SA-{idx:03d}" for idx in range(1, 73)]
    _add_location_permissions(env, "site_a@example.test", sa_units[:20])
    _add_location_permissions(env, "site_b@example.test", sa_units[20:72])
    _add_location_permissions(env, "site_partial@example.test", sa_units[:3])
    _add_location_permissions(env, "qs_partial@example.test", sa_units[:1])


def _inventory_at(rt, as_of_date="2026-12-15"):
    return rt.matrix_api.get_location_cutover_inventory("PRJ-1", "SA", as_of_date=as_of_date)


def _confirmation_for(
    rt,
    mappings,
    *,
    as_of_date="2026-12-15",
    confirmed_by="qs@example.test",
    confirmed_at="2026-12-15 09:00:00",
):
    inventory = _inventory_at(rt, as_of_date)
    return {
        "project": "PRJ-1",
        "boq_header": "SA",
        "as_of_date": as_of_date,
        "inventory_sha256": rt.cutover._inventory_digest(inventory),
        "confirmed": True,
        "confirmed_by": confirmed_by,
        "confirmed_at": confirmed_at,
        "reason": "Reviewed legacy opening sheet",
        "evidence_ref": "SIGNED-OPENING-001",
        "mappings": mappings,
    }


def _valid_signatures(signed_at="2026-12-15 10:00:00"):
    return [
        {
            "signed_by": "qs@example.test",
            "role": "QS Engineer",
            "signed_at": signed_at,
            "evidence_ref": "SIG-QS",
        },
        {
            "signed_by": "finance@example.test",
            "role": "Accountant",
            "signed_at": signed_at,
            "evidence_ref": "SIG-FIN",
        },
    ]


def _add_ipc_bundle(
    runtime,
    *,
    project,
    header,
    ipc_name,
    invoice_name,
    period_start,
    period_end,
    sequence,
    gross,
    deduction,
    net,
    snapshot_qty,
    item,
    stage,
    unit,
    location_ref,
    posting_date,
    item_rate=500,
    deduction_component="Advance Recovery",
    company="CO-1",
    customer="CUST-1",
):
    env = runtime.env
    env.tables.setdefault("IPC Calculation Item", {})
    env.tables.setdefault("IPC Financial Summary", {})
    env.tables.setdefault("IPC Measurement Snapshot", {})
    env.tables.setdefault("Sales Invoice", {})
    env.tables.setdefault("Sales Invoice IPC Summary", {})
    env.tables.setdefault("GL Entry", {})
    env.tables.setdefault("Payment Entry", {})
    env.tables.setdefault("Payment Entry Reference", {})
    env.tables.setdefault("Payment Entry Deduction", {})
    env.tables["IPC Calculation"][ipc_name] = {
        "name": ipc_name,
        "project": project,
        "boq_header": header,
        "company": company,
        "customer": customer,
        "currency": "EGP",
        "status": "Commercial Approved",
        "invoicing_status": "Invoiced",
        "ipc_period_start": period_start,
        "ipc_period_end": period_end,
        "approved_net_payable": float(net),
        "linked_sales_invoice": invoice_name,
        "active_invoice_lock": invoice_name,
        "approved_snapshot_sha256": "",
        "source_response_hash": "c" * 64,
        "evidence_manifest_hash": "d" * 64,
        "deduction_schedule_hash": "e" * 64,
        "contract_certificate": None,
        "cutoff_date": period_end,
        "sequence_no": sequence,
        "ipc_number": ipc_name,
        "is_opening_baseline": 0,
        "prices_include_vat_snapshot": 0,
        "rounding_precision_snapshot": 2,
        "rounding_mode_snapshot": "ROUND_HALF_UP",
        "closing_balances_snapshotted": 0,
        "closing_advance_balance_snapshot": 0,
        "closing_initial_retention_balance_snapshot": 0,
        "closing_final_retention_balance_snapshot": 0,
        "owner_ipc_document_hash": "",
        "certification_basis": "",
        "finance_verification_hash": "",
    }
    env.tables["IPC Calculation Item"][f"{ipc_name}-ITEM-1"] = {
        "name": f"{ipc_name}-ITEM-1",
        "parent": ipc_name,
        "parenttype": "IPC Calculation",
        "parentfield": "items",
        "idx": 1,
        "boq_item": item,
        "current_certified_cum_qty": float(snapshot_qty),
        "accepted_measured_cum_qty": float(snapshot_qty),
        "approved_qty": float(snapshot_qty),
        "approved_value": float(gross),
        "owner_certified_value": float(gross),
        "system_calculated_value": float(gross),
        "gross_certified_value": float(gross),
        "period_approved_value": float(gross),
        "progress_retention_pct": 0,
        "deduction_value": 0,
        "net_value_after_deduction": float(gross),
        "applicable_rate": item_rate,
        "factor": 1,
        "original_qty": 500,
        "contractual_total_qty": 500,
        "contractual_total_value": float(item_rate) * 500,
        "variance_value": 0,
        "rate_bands_snapshot": "",
    }
    summary_rows = [
        (
            "Gross Certified Work (Original)",
            "Addition",
            gross,
            gross,
        )
    ]
    if deduction:
        summary_rows.append((deduction_component, "Deduction", deduction, deduction))
    summary_rows.append(("Approved Net Payable", "Net Total", net, net))
    for idx, (component, direction, amount, cumulative) in enumerate(summary_rows, start=1):
        env.tables["IPC Financial Summary"][f"{ipc_name}-FS-{idx}"] = {
            "name": f"{ipc_name}-FS-{idx}",
            "parent": ipc_name,
            "parenttype": "IPC Calculation",
            "parentfield": "financial_summary",
            "idx": idx,
            "component_type": component,
            "direction": direction,
            "approved_amount": float(amount),
            "system_calculated_amount": float(amount),
            "owner_certified_amount": float(amount),
            "cumulative_previous_amount": 0,
            "cumulative_current_amount": float(cumulative),
            "approval_status": "Approved",
        }
    env.tables["IPC Measurement Snapshot"][f"IPCS-{ipc_name}"] = {
        "name": f"IPCS-{ipc_name}",
        "parent": ipc_name,
        "parenttype": "IPC Calculation",
        "parentfield": "measurement_snapshots",
        "idx": 1,
        "boq_item": item,
        "node_type": "Stage",
        "boq_item_stage": stage,
        "project_location": unit,
        "location_ref": location_ref,
        "cum_accepted_qty": float(snapshot_qty),
    }
    lock_key = f"IPC Calculation::{ipc_name}"
    env.tables["Sales Invoice"][invoice_name] = {
        "name": invoice_name,
        "docstatus": 1,
        "project": project,
        "currency": "EGP",
        "grand_total": float(gross),
        "net_total": float(gross),
        "total_taxes_and_charges": 0.0,
        "outstanding_amount": 0.0,
        "status": "Paid",
        "company": company,
        "customer": customer,
        "posting_date": posting_date,
        "disable_rounded_total": 1,
        "is_return": 0,
        "active_ipc_lock": lock_key,
        "party_account_currency": "EGP",
        "conversion_rate": 1,
        "base_grand_total": float(gross),
    }
    env.tables["Sales Invoice IPC Summary"][f"SUMMARY-{invoice_name}"] = {
        "name": f"SUMMARY-{invoice_name}",
        "parent": invoice_name,
        "parenttype": "Sales Invoice",
        "parentfield": "custom_ipc_summary",
        "idx": 1,
        "source_certificate_type": "IPC Calculation",
        "ipc_calculation": ipc_name,
        "ipc_contract_certificate": None,
        "ipc_period_start": period_start,
        "ipc_period_end": period_end,
        "boq_header": header,
        "project": project,
        "gross_due_incl_vat": float(gross),
        "approved_net_payable": float(net),
        "commercial_approval_status": "Approved",
        "approved_snapshot_sha256": "",
    }
    env.tables["GL Entry"][f"GL-{invoice_name}-AR"] = {
        "name": f"GL-{invoice_name}-AR",
        "voucher_type": "Sales Invoice",
        "voucher_no": invoice_name,
        "is_cancelled": 0,
        "posting_date": posting_date,
        "account": f"Debtors - {company}",
        "debit": float(gross),
        "credit": 0.0,
    }
    env.tables["GL Entry"][f"GL-{invoice_name}-REV"] = {
        "name": f"GL-{invoice_name}-REV",
        "voucher_type": "Sales Invoice",
        "voucher_no": invoice_name,
        "is_cancelled": 0,
        "posting_date": posting_date,
        "account": f"Construction Revenue - {company}",
        "debit": 0.0,
        "credit": float(gross),
    }
    pe_name = f"PE-{invoice_name}"
    env.tables["Payment Entry"][pe_name] = {
        "name": pe_name,
        "docstatus": 1,
        "posting_date": posting_date,
        "company": company,
        "party_type": "Customer",
        "party": customer,
        "project": project,
        "paid_amount": float(net),
        "received_amount": float(net),
        "payment_type": "Receive",
        "paid_from_account_currency": "EGP",
        "paid_to_account_currency": "EGP",
    }
    env.tables["Payment Entry Reference"][f"{pe_name}-REF-1"] = {
        "name": f"{pe_name}-REF-1",
        "parent": pe_name,
        "parenttype": "Payment Entry",
        "parentfield": "references",
        "idx": 1,
        "reference_doctype": "Sales Invoice",
        "reference_name": invoice_name,
        "allocated_amount": float(gross),
    }
    if deduction:
        env.tables["Payment Entry Deduction"][f"{pe_name}-DED-1"] = {
            "name": f"{pe_name}-DED-1",
            "parent": pe_name,
            "parenttype": "Payment Entry",
            "parentfield": "deductions",
            "idx": 1,
            "account": f"{deduction_component} - {company}",
            "amount": float(deduction),
            "is_exchange_gain_loss": 0,
            "description": deduction_component,
        }
    doc = runtime.frappe.get_doc("IPC Calculation", ipc_name)
    approved_hash = runtime.ipc_service._compute_approved_snapshot_hash(doc)
    env.tables["IPC Calculation"][ipc_name]["approved_snapshot_sha256"] = approved_hash
    env.tables["Sales Invoice IPC Summary"][f"SUMMARY-{invoice_name}"]["approved_snapshot_sha256"] = (
        approved_hash
    )


def _parity_fixture(runtime):
    """Independent two-period target fixture with unrelated contract amounts (EGP)."""
    env = runtime.env
    for table in (
        "Sales Invoice",
        "Sales Invoice IPC Summary",
        "GL Entry",
        "Contract Held-Fund Pool",
        "Contract Held-Fund Release",
        "IPC Calculation Item",
        "IPC Financial Summary",
        "Payment Entry",
        "Payment Entry Reference",
        "Payment Entry Deduction",
    ):
        env.tables.setdefault(table, {})
    env.add_project("PRJ-1", company="CO-1")
    _add_identity_users(runtime)
    env.add_header("SA", project="PRJ-1", status="Locked", enabled=1)
    env.add_item("ITEM-SA", header="SA", unit="m3", quantity="500", has_stages=1)
    env.tables["BOQ Item"]["ITEM-SA"]["cost_item"] = "Concrete"
    env.add_stage("STG-SA", "ITEM-SA", "500", code="Stage A")
    env.tables["BOQ Item Stage"]["STG-SA"]["execution_node"] = "EBS-SA"
    env.tables["Execution Breakdown Node"]["EBS-SA"] = {
        "name": "EBS-SA",
        "project": "PRJ-1",
        "title": "SA EBS",
        "ebs_code": "EB-SA",
        "parent_node": None,
        "is_group": 0,
        "disabled": 0,
    }
    env.add_unit("PLOC-025", "SA-025", header="SA", title_en="Villa 25", title_ar="فيلا 25")
    env.add_unit("PLOC-040", "SA-040", header="SA", title_en="Villa 40", title_ar="فيلا 40")
    env.tables["Project Location"]["PLOC-025"]["actual_villa_no"] = "25"
    env.tables["Project Location"]["PLOC-040"]["actual_villa_no"] = "40"
    # Accepted reference ledger: 113.00 by P1 cutoff; cumulative 158.00 by P2 cutoff.
    _add_accepted_pm(
        runtime,
        "SA",
        "ITEM-SA",
        "STG-SA",
        [{"location": "PLOC-025", "qty": "113.00", "location_ref": "SA-025", "policy_version": 0}],
        date_value="2026-01-10",
        accepted_on="2026-01-10 10:00:00",
        pm_name="PM-P1",
    )
    _add_accepted_pm(
        runtime,
        "SA",
        "ITEM-SA",
        "STG-SA",
        [{"location": "PLOC-025", "qty": "45.00", "location_ref": "SA-025", "policy_version": 0}],
        date_value="2026-02-10",
        accepted_on="2026-02-10 10:00:00",
        pm_name="PM-P2",
    )
    _add_ipc_bundle(
        runtime,
        project="PRJ-1",
        header="SA",
        ipc_name="IPC-001",
        invoice_name="INV-001",
        period_start="2026-01-01",
        period_end="2026-01-31",
        sequence=1,
        gross="56500.00",
        deduction="6500.00",
        net="50000.00",
        snapshot_qty="113.00",
        item="ITEM-SA",
        stage="STG-SA",
        unit="PLOC-025",
        location_ref="SA-025",
        posting_date="2026-01-25",
        item_rate=500,
    )
    _add_ipc_bundle(
        runtime,
        project="PRJ-1",
        header="SA",
        ipc_name="IPC-002",
        invoice_name="INV-002",
        period_start="2026-02-01",
        period_end="2026-02-28",
        sequence=2,
        gross="22500.00",
        deduction="1500.00",
        net="21000.00",
        snapshot_qty="158.00",
        item="ITEM-SA",
        stage="STG-SA",
        unit="PLOC-025",
        location_ref="SA-025",
        posting_date="2026-02-25",
        item_rate=500,
    )
    env.tables["Contract Held-Fund Pool"]["CHFP-1"] = {
        "name": "CHFP-1",
        "pool_key": "POOL-1",
        "status": "Active",
        "project": "PRJ-1",
        "boq_header": "SA",
        "currency": "EGP",
        "company": "CO-1",
        "customer": "CUST-1",
        "receivable_account": "Held Funds - CO-1",
        "cost_center": "CC-1",
        "opening_as_of_date": "2026-01-01",
        "opening_booked_balance": 0.0,
        "booked_withholdings": 5000.0,
        "settled_releases": 1000.0,
        "active_reservations": 500.0,
        "available_amount": 3500.0,
    }
    env.tables["GL Entry"]["GL-POOL-BOOK"] = {
        "name": "GL-POOL-BOOK",
        "voucher_type": "Journal Entry",
        "voucher_no": "JE-POOL-BOOK",
        "is_cancelled": 0,
        "posting_date": "2026-01-15",
        "company": "CO-1",
        "account": "Held Funds - CO-1",
        "project": "PRJ-1",
        "cost_center": "CC-1",
        "debit": 5000.0,
        "credit": 0.0,
    }
    env.tables["GL Entry"]["GL-POOL-SETTLE"] = {
        "name": "GL-POOL-SETTLE",
        "voucher_type": "Journal Entry",
        "voucher_no": "JE-POOL-SETTLE",
        "is_cancelled": 0,
        "posting_date": "2026-01-20",
        "company": "CO-1",
        "account": "Held Funds - CO-1",
        "project": "PRJ-1",
        "cost_center": "CC-1",
        "debit": 0.0,
        "credit": 1000.0,
    }
    env.tables["Contract Held-Fund Release"]["CHFR-1"] = {
        "name": "CHFR-1",
        "pool": "CHFP-1",
        "docstatus": 1,
        "status": "Settled",
        "settlement_state": "Settled",
        "reservation_active": 0,
        "reserved_amount": 1000.0,
        "settled_amount": 1000.0,
        "cash_amount": 1000.0,
        "offset_amount": 0.0,
        "posting_date": "2026-01-20",
        "settlement_posting_date": "2026-01-20",
        "commercial_approved_on": "2026-01-18 10:00:00",
        "prepared_on": "2026-01-17 10:00:00",
        "eligibility_date": "2026-01-20",
    }
    env.tables["Contract Held-Fund Release"]["CHFR-2"] = {
        "name": "CHFR-2",
        "pool": "CHFP-1",
        "docstatus": 1,
        "status": "Approved",
        "settlement_state": "Not Settled",
        "reservation_active": 1,
        "reserved_amount": 500.0,
        "settled_amount": 0.0,
        "cash_amount": 0.0,
        "offset_amount": 0.0,
        "posting_date": "2026-01-22",
        "settlement_posting_date": "",
        "commercial_approved_on": "2026-01-22 10:00:00",
        "prepared_on": "2026-01-21 10:00:00",
        "eligibility_date": "2026-01-22",
    }
    return env


def _three_b_fixture(runtime):
    env = runtime.env
    for table in (
        "Sales Invoice",
        "Sales Invoice IPC Summary",
        "GL Entry",
        "IPC Calculation Item",
        "IPC Financial Summary",
        "IPC Measurement Snapshot",
        "Payment Entry",
        "Payment Entry Reference",
        "Payment Entry Deduction",
    ):
        env.tables.setdefault(table, {})
    env.add_project("PRJ-3B", company="CO-1")
    _add_identity_users(runtime)
    env.add_header("H3B", project="PRJ-3B", status="Locked", enabled=1)
    env.add_item("ITEM-3B", header="H3B", unit="m3", quantity="500", has_stages=1)
    env.tables["BOQ Item"]["ITEM-3B"]["cost_item"] = "Concrete 3B"
    env.add_stage("STG-3B", "ITEM-3B", "500", code="Stage 3B")
    env.add_unit("PLOC-3B-1", "3B-001", header="H3B", title_en="3B Villa 1", title_ar="فيلا 3B 1")
    _add_ipc_bundle(
        runtime,
        project="PRJ-3B",
        header="H3B",
        ipc_name="IPC-3B-001",
        invoice_name="INV-3B-001",
        period_start="2026-01-02",
        period_end="2026-02-28",
        sequence=1,
        gross="131100.00",
        deduction="30520.00",
        net="100580.00",
        snapshot_qty="113.00",
        item="ITEM-3B",
        stage="STG-3B",
        unit="PLOC-3B-1",
        location_ref="3B-001",
        posting_date="2026-03-05",
        item_rate=1000,
    )
    _add_ipc_bundle(
        runtime,
        project="PRJ-3B",
        header="H3B",
        ipc_name="IPC-3B-002",
        invoice_name="INV-3B-002",
        period_start="2026-03-01",
        period_end="2026-03-31",
        sequence=2,
        gross="129960.00",
        deduction="37472.00",
        net="92488.00",
        snapshot_qty="158.00",
        item="ITEM-3B",
        stage="STG-3B",
        unit="PLOC-3B-1",
        location_ref="3B-001",
        posting_date="2026-04-02",
        item_rate=1000,
    )
    return env


def _sealed_pack(runtime, *, period_id, period, side, derived, captured_at):
    pack = {
        "period_id": period_id,
        "source": derived["source"],
        "evidence_id": f"{side.upper()}-{period_id}",
        "provenance": copy.deepcopy(derived["provenance"]),
        "captured_at": captured_at,
        "captured_by": "qs@example.test" if side == "reference" else "finance@example.test",
        "project": "PRJ-1",
        "boq_header": "SA",
        "currency": "EGP",
        "period_start": period[0],
        "period_end": period[1],
        "accepted_totals": copy.deepcopy(derived["accepted_totals"]),
        "invoice": copy.deepcopy(derived["invoice"]),
        "register": copy.deepcopy(derived["register"]),
        "gl": copy.deepcopy(derived["gl"]),
        "holdings": copy.deepcopy(derived["holdings"]),
        "hashes": copy.deepcopy(derived["hashes"]),
    }
    return runtime.cutover.seal_evidence_pack(pack)


def _valid_parity_evidence(runtime, *, mutate_authority=None):
    """Build sealed evidence from independent stored authority derivations."""
    env = runtime.env
    items, stages, units = runtime.cutover._load_header_scope("PRJ-1", "SA")
    periods = [
        ("P1", "2026-01-01", "2026-01-31", "2026-02-02T10:00:00", "2026-02-02T11:00:00"),
        ("P2", "2026-02-01", "2026-02-28", "2026-03-02T10:00:00", "2026-03-02T11:00:00"),
    ]
    out_periods = []
    for period_id, start, end, ref_captured, auth_captured in periods:
        start_d, end_d = (
            __import__("datetime").date.fromisoformat(start),
            __import__("datetime").date.fromisoformat(end),
        )
        derived = runtime.cutover._derive_period_authority(
            "PRJ-1",
            "SA",
            "EGP",
            period_id,
            start_d,
            end_d,
            items,
            stages,
            units,
        )
        assert not derived["blockers"], (period_id, derived["blockers"])
        ref = derived["reference"]
        auth = derived["authoritative"]
        if mutate_authority:
            ref, auth = mutate_authority(period_id, ref, auth)
        out_periods.append(
            {
                "period_id": period_id,
                "period_start": start,
                "period_end": end,
                "reference": _sealed_pack(
                    runtime,
                    period_id=period_id,
                    period=(start, end),
                    side="reference",
                    derived=ref,
                    captured_at=ref_captured,
                ),
                "authoritative": _sealed_pack(
                    runtime,
                    period_id=period_id,
                    period=(start, end),
                    side="authoritative",
                    derived=auth,
                    captured_at=auth_captured,
                ),
            }
        )
    return {
        "project": "PRJ-1",
        "boq_header": "SA",
        "currency": "EGP",
        "periods": out_periods,
    }


# ---------------------------------------------------------------------------
# T20 — scoped bilingual reporting/exports, permissions, UOM, audit trail
# ---------------------------------------------------------------------------


def test_t20_project_report_91_units_site_20_52_full_header_and_filters():
    with _f5_runtime() as rt:
        env = rt.env
        mapping = _seed_91_project(rt)
        _seed_91_measurements(rt, mapping)
        _assign_site_scopes(env)

        # Full-header QS sees all 91 units across SA 72 + TA 9 + TB 10.
        env.user = "qs@example.test"
        _reset_access(rt)
        report = rt.matrix_api.get_location_progress_report("PRJ-1")
        assert report["row_count"] == 91
        assert report["subtotal"]["accessible_unit_count"] == 91
        assert report["complete"] is True and report["visible_subtotal"] is True
        assert set(report["subtotal"]["by_uom"]) == {"m2", "m3"}
        assert report["subtotal"]["accepted_total_qty"] is None
        assert report["subtotal"]["by_uom"]["m3"]["accepted_total_qty"] == "15.00"
        assert report["subtotal"]["by_uom"]["m2"]["accepted_total_qty"] == "3.00"
        assert report["subtotal"]["label"] == "Visible subtotal"
        assert report["villa_cash_attribution"] is False
        # No cross-UOM combined total; each UOM subtotal is independent.
        assert report["subtotal"]["by_uom"]["m3"]["unit_count"] == 81
        assert report["subtotal"]["by_uom"]["m2"]["unit_count"] == 10
        assert "accepted_total_qty" in report["subtotal"]
        assert report["subtotal"]["accepted_total_qty"] is None

        # Header + UOM + item filters plus pagination/counts.
        sa_report = rt.matrix_api.get_location_progress_report("PRJ-1", boq_header="SA", page=2, page_size=10)
        assert sa_report["row_count"] == 72
        assert len(sa_report["rows"]) == 10
        assert sa_report["page"] == 2 and sa_report["has_more"] is True
        assert sa_report["subtotal"]["accepted_total_qty"] == "5.00"
        assert sa_report["subtotal"]["by_uom"]["m3"]["accepted_total_qty"] == "5.00"

        # Historical as-of excludes a future accepted sheet.
        _add_accepted_pm(
            rt,
            "SA",
            "ITEM-SA",
            "STG-SA",
            [{"location": "PLOC-SA-001", "qty": "1.00", "location_ref": "SA-001"}],
            date_value="2026-12-20",
            accepted_on="2026-12-20 10:00:00",
            pm_name="PM-SA-FUTURE",
        )
        historical = rt.matrix_api.get_location_progress_report(
            "PRJ-1", boq_header="SA", measurement_date="2026-12-14"
        )
        assert historical["subtotal"]["accepted_total_qty"] == "5.00"
        # Drilldown/audit trail identifies accepted measurement references.
        row = next(row for row in historical["rows"] if row["name"] == "PLOC-SA-001")
        trail = row["items"][0]["stages"][0]["audit_trail"]
        assert trail and trail[0]["progress_measurement"] == "PM-SA-REG"
        assert trail[0]["measurement_line"]
        assert historical["drilldown"]["available"] is True

        # Aggregate items are separate and never attributed to villas.
        _add_accepted_pm(
            rt,
            "SA",
            "ITEM-SA",
            "STG-SA",
            [{"location": None, "qty": "7.00", "location_ref": ""}],
            pm_name="PM-SA-AGG",
        )
        with_agg = rt.matrix_api.get_location_progress_report("PRJ-1", boq_header="SA")
        assert with_agg["aggregate_items"]
        agg = next(row for row in with_agg["aggregate_items"] if row["boq_item"] == "ITEM-SA")
        assert agg["accepted_total_qty"] == "7.00"
        assert agg["villa_attributed"] is False
        assert all(unit["name"] != "PLOC-SA-AGG" for unit in with_agg["rows"])
        assert with_agg["subtotal"]["accepted_total_qty"] == "5.00"

        # Site A sees exactly 20 SA units; Site B exactly 52; hidden IDs/totals absent.
        env.user = "site_a@example.test"
        _reset_access(rt)
        site_a = rt.matrix_api.get_location_progress_report("PRJ-1")
        assert site_a["row_count"] == 20
        assert site_a["complete"] is False
        assert {row["name"] for row in site_a["rows"]} == {f"PLOC-SA-{idx:03d}" for idx in range(1, 21)}
        serialized = json.dumps(site_a)
        assert "PLOC-SA-021" not in serialized and "SA-021" not in serialized
        assert "PLOC-TA-001" not in serialized
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.get_location_progress_report("PRJ-1", project_location="PLOC-SA-021")
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.get_location_progress_report("PRJ-1", boq_header="TA")

        env.user = "site_b@example.test"
        _reset_access(rt)
        site_b = rt.matrix_api.get_location_progress_report("PRJ-1", page_size=100)
        assert site_b["row_count"] == 52
        assert {row["name"] for row in site_b["rows"]} == {f"PLOC-SA-{idx:03d}" for idx in range(21, 73)}
        assert "PLOC-SA-001" not in json.dumps(site_b)

        # Full-header Finance reads the same scoped report.
        env.user = "finance@example.test"
        _reset_access(rt)
        finance = rt.matrix_api.get_location_progress_report("PRJ-1")
        assert finance["row_count"] == 91

        # Partial QS is denied (whole-header cutoff roles fail closed, no leak).
        env.user = "qs_partial@example.test"
        _reset_access(rt)
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.get_location_progress_report("PRJ-1")
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.get_location_progress_report("PRJ-1", boq_header="SA")


def test_t20_exports_safe_names_cells_scoped_totals_and_revocation():
    with _f5_runtime() as rt:
        env = rt.env
        mapping = _seed_91_project(rt)
        _seed_91_measurements(rt, mapping)
        _assign_site_scopes(env)
        # Malicious spreadsheet/HTML content in a visible unit.
        env.tables["Project Location"]["PLOC-SA-001"]["title_en"] = '=HYPERLINK("http://evil","x")'
        env.tables["Project Location"]["PLOC-SA-001"]["title_ar"] = "<script>alert(1)</script>"
        env.tables["BOQ Item"]["ITEM-SA"]["cost_item"] = "=1+1"
        env.local.lang = "en"

        env.user = "qs@example.test"
        _reset_access(rt)
        exported = rt.matrix_api.export_location_progress_report("PRJ-1", boq_header="SA")
        assert exported["success"] is True
        assert exported["row_count"] == 72
        assert exported["no_villa_cash_attribution"] is True
        assert exported["ledger_posting"] is False
        assert exported["persistent_file"] is False
        assert exported["file_name"].startswith("FD21_LOCATION_REPORT_PRJ-1_SA_")
        assert "/" not in exported["file_name"] and ".." not in exported["file_name"]
        assert exported["file_url"].startswith(
            "/api/method/construction.api.location_matrix_api.download_location_export?"
        )
        assert "/private/files/" not in exported["file_url"]
        parsed = rt.matrix.parse_location_export_file_name(exported["file_name"])
        assert parsed and parsed["kind"] == "REPORT"
        # No File row, no static private file artifact, no upload in tmpdir.
        assert env.tables["File"] == {}
        assert not any(
            str(path).startswith("FD21_LOCATION_")
            for _root, _dirs, files in os.walk(rt.tmpdir)
            for path in files
        )

        # The authenticated streaming endpoint rechecks scope and streams XLSX bytes.
        download = rt.matrix_api.download_location_export("REPORT", "PRJ-1", boq_header="SA")
        assert download is None
        response = env.local.response
        assert response["type"] == "download"
        assert response["filename"] == exported["file_name"]
        assert response["content_type"] == (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        import io

        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(response["filecontent"]))
        values = [
            cell.value
            for sheet in wb.worksheets
            for row in sheet.iter_rows()
            for cell in row
            if cell.value is not None
        ]
        assert not any(isinstance(value, str) and value.startswith(("=", "+", "@")) for value in values)
        assert '\'=HYPERLINK("http://evil","x")' in values
        assert "Visible subtotal" in values
        assert "SA-072" in values
        assert env.tables["File"] == {}

        # Mixed-UOM project export keeps UOMs separated and labels Visible subtotal.
        mixed_export = rt.matrix_api.export_location_progress_report("PRJ-1")
        assert mixed_export["uom"] is None
        rt.matrix_api.download_location_export("REPORT", "PRJ-1")
        mixed_wb = openpyxl.load_workbook(io.BytesIO(env.local.response["filecontent"]))
        mixed_values = [
            cell.value
            for sheet in mixed_wb.worksheets
            for row in sheet.iter_rows()
            for cell in row
            if cell.value is not None
        ]
        assert "m2" in mixed_values and "m3" in mixed_values
        assert "Visible subtotal" in mixed_values

        # Filename tokens are sanitized against path traversal/separators.
        safe_name = rt.matrix.build_location_export_file_name(
            "REPORT",
            "../evil/project",
            "SA/../../x",
            "abcdef0123456789",
            timestamp="20261215090000",
        )
        assert "/" not in safe_name and ".." not in safe_name and "\\" not in safe_name
        assert rt.matrix.parse_location_export_file_name(safe_name)["kind"] == "REPORT"

        # Restricted Site export includes only 20 units and no hidden IDs/totals.
        env.user = "site_a@example.test"
        _reset_access(rt)
        site_export = rt.matrix_api.export_location_progress_report("PRJ-1")
        assert site_export["success"] is True
        assert site_export["row_count"] == 20
        rt.matrix_api.download_location_export("REPORT", "PRJ-1")
        site_wb = openpyxl.load_workbook(io.BytesIO(env.local.response["filecontent"]))
        site_text = json.dumps(
            [
                cell.value
                for sheet in site_wb.worksheets
                for row in sheet.iter_rows()
                for cell in row
                if cell.value is not None
            ],
            ensure_ascii=False,
        )
        assert "SA-021" not in site_text and "PLOC-SA-021" not in site_text
        assert "PLOC-TA-001" not in site_text
        assert "Visible subtotal" in site_text

        # Matrix and audit exports are also streamed, scoped and safe.
        env.user = "qs@example.test"
        _reset_access(rt)
        matrix_export = rt.matrix_api.export_location_matrix("PRJ-1", "SA", "ITEM-SA")
        assert matrix_export["success"] is True
        assert matrix_export["persistent_file"] is False
        assert matrix_export["file_name"].startswith("FD21_LOCATION_MATRIX_PRJ-1_SA_")
        rt.matrix_api.download_location_export("MATRIX", "PRJ-1", "SA", "ITEM-SA")
        assert env.local.response["filename"] == matrix_export["file_name"]
        openpyxl.load_workbook(io.BytesIO(env.local.response["filecontent"]))
        audit_export = rt.matrix_api.export_location_quantity_audit("PRJ-1", "SA")
        assert audit_export["success"] is True
        assert audit_export["persistent_file"] is False
        assert audit_export["file_name"].startswith("FD21_LOCATION_AUDIT_PRJ-1_SA_")
        rt.matrix_api.download_location_export("AUDIT", "PRJ-1", "SA")
        assert env.local.response["filename"] == audit_export["file_name"]
        openpyxl.load_workbook(io.BytesIO(env.local.response["filecontent"]))
        assert env.tables["File"] == {}

        # Site Engineer cannot export a hidden header or use audit/cutover.
        env.user = "site_a@example.test"
        _reset_access(rt)
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.export_location_progress_report("PRJ-1", boq_header="TA")
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.download_location_export("REPORT", "PRJ-1", boq_header="TA")
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.download_location_export("REPORT", "PRJ-1", project_location="PLOC-SA-021")
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.get_location_quantity_audit("PRJ-1", "SA")
        env.user = "Guest"
        _reset_access(rt)
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.download_location_export("REPORT", "PRJ-1")
        env.user = "site_a@example.test"
        _reset_access(rt)

        # Revocation changes the live download scope fail-closed; hidden data never leaks.
        _revoke_location_permission(env, "site_a@example.test", "PLOC-SA-001")
        _reset_access(rt)
        env.local.response.clear()
        rt.matrix_api.download_location_export("REPORT", "PRJ-1")
        after_wb = openpyxl.load_workbook(io.BytesIO(env.local.response["filecontent"]))
        after_text = json.dumps(
            [
                cell.value
                for sheet in after_wb.worksheets
                for row in sheet.iter_rows()
                for cell in row
                if cell.value is not None
            ],
            ensure_ascii=False,
        )
        assert "PLOC-SA-001" not in after_text and "SA-001" not in after_text
        assert "PLOC-SA-002" in after_text
        # Revocation of scope context (or removal of all read rights) denies the endpoint.
        env.settings["enable_scope_context"] = 1
        env.scope_context_by_user["site_a@example.test"] = types.SimpleNamespace(
            project="PRJ-OTHER", company="CO-1"
        )
        _reset_access(rt)
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.download_location_export("REPORT", "PRJ-1")
        env.scope_context_by_user["site_a@example.test"] = types.SimpleNamespace(
            project="PRJ-1", company="CO-1"
        )
        env.user = "site_a@example.test"
        _reset_access(rt)
        after_revoke = rt.matrix_api.get_location_progress_report("PRJ-1")
        assert after_revoke["row_count"] == 19
        assert "PLOC-SA-001" not in json.dumps(after_revoke)


def test_t20_ebs_scope_context_and_location_permissions_independent():
    with _f5_runtime() as rt:
        env = rt.env
        mapping = _seed_91_project(rt, enable_scope=True, with_ebs=True)
        _seed_91_measurements(rt, mapping)
        _assign_site_scopes(env)
        # QS full-header with EBS permission only for SA node.
        env.ebs_permissions["qs@example.test"] = {"EBS-SA"}
        env.user = "qs@example.test"
        _reset_access(rt)
        ebs_report = rt.matrix_api.get_location_progress_report("PRJ-1", page_size=100)
        assert ebs_report["row_count"] == 91
        assert "EBS-TA" not in json.dumps(ebs_report)
        assert "EBS-TB" not in json.dumps(ebs_report)
        assert ebs_report["subtotal"]["by_uom"]["m3"]["accepted_total_qty"] == "5.00"
        assert ebs_report["subtotal"]["by_uom"].get("m2", {}).get("accepted_total_qty") == "0.00"
        assert ebs_report["complete"] is False
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.get_location_progress_report("PRJ-1", execution_breakdown="EBS-TA")
        # Quantity audit requires complete EBS visibility for the selected header.
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.get_location_quantity_audit("PRJ-1", "TA")
        # SA itself is inside allowed EBS node.
        sa_audit = rt.matrix_api.get_location_quantity_audit("PRJ-1", "SA")
        assert sa_audit["read_only"] is True

        # Scope Context mismatch independently denies report/audit/export even with full header.
        env.scope_context_by_user["finance@example.test"] = types.SimpleNamespace(
            project="PRJ-OTHER", company="CO-1"
        )
        env.user = "finance@example.test"
        _reset_access(rt)
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.get_location_progress_report("PRJ-1")
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.get_location_quantity_audit("PRJ-1", "SA")
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.export_location_progress_report("PRJ-1", boq_header="SA")

        # Correct scope restores Finance full-header access.
        env.scope_context_by_user["finance@example.test"] = types.SimpleNamespace(
            project="PRJ-1", company="CO-1"
        )
        _reset_access(rt)
        assert rt.matrix_api.get_location_progress_report("PRJ-1")["row_count"] == 91
        assert rt.matrix_api.get_location_quantity_audit("PRJ-1", "SA")["summary"]["item_count"] == 1
        assert rt.matrix_api.export_location_progress_report("PRJ-1", boq_header="SA")["success"]

        # Location permission conflict: full-header QS with partial villa assignment is denied.
        env.user = "qs@example.test"
        _add_location_permissions(env, "qs@example.test", ["PLOC-SA-001"])
        _reset_access(rt)
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.get_location_progress_report("PRJ-1")
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.get_location_quantity_audit("PRJ-1", "SA")
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.export_location_progress_report("PRJ-1", boq_header="SA")


# ---------------------------------------------------------------------------
# QS/Finance independent discrepancy audit
# ---------------------------------------------------------------------------


def test_location_quantity_audit_clean_discrepancy_precision_evidence_and_no_writes():
    with _f5_runtime() as rt:
        env = rt.env
        env.add_project("PRJ-1", company="CO-1")
        _add_identity_users(rt)
        env.add_header("SA", project="PRJ-1", status="Locked", enabled=1)
        env.add_item("ITEM-SA", header="SA", unit="m3", quantity="200", has_stages=1)
        env.tables["BOQ Item"]["ITEM-SA"]["cost_item"] = "Concrete"
        env.add_stage("STG-SA", "ITEM-SA", "200", code="Stage A")
        env.add_policy(
            "LMP-SA", "SA", "ITEM-SA", "STG-SA", "Location Based", version=1, effective_date="2026-12-01"
        )
        env.add_unit("PLOC-1", "SA-001", header="SA", title_en="Villa 1", title_ar="فيلا 1")
        env.add_unit("PLOC-2", "SA-002", header="SA", title_en="Villa 2", title_ar="فيلا 2")
        _add_location_permissions(env, "qs_partial@example.test", ["PLOC-1"])
        _add_accepted_pm(
            rt,
            "SA",
            "ITEM-SA",
            "STG-SA",
            [
                {"location": "PLOC-1", "qty": "40.00", "location_ref": "SA-001"},
                {"location": "PLOC-2", "qty": "30.00", "location_ref": "SA-002"},
            ],
            pm_name="PM-SA-ACCEPT",
        )
        env.tables["BOQ Item"]["ITEM-SA"]["quantity_executed"] = 70.0
        env.tables["BOQ Item Stage"]["STG-SA"]["measured_executed_qty"] = 70.0
        before = copy.deepcopy(env.tables)

        env.user = "qs@example.test"
        _reset_access(rt)
        audit = rt.matrix_api.get_location_quantity_audit("PRJ-1", "SA")
        assert audit["read_only"] is True and audit["mutations_permitted"] is False
        assert audit["financial_attribution"] is False
        assert audit["villa_cash_attribution"] is False
        assert audit["ledger_posting"] is False
        assert audit["summary"]["clean"] is True
        assert audit["summary"]["discrepancy_count"] == 0
        assert audit["summary"]["by_uom"]["m3"]["accepted_total_qty"] == "70.00"
        assert env.tables == before  # no writes

        # Tampered cached rollup is reported exactly, without repair.
        env.tables["BOQ Item Stage"]["STG-SA"]["measured_executed_qty"] = 70.01
        tampered = rt.matrix_api.get_location_quantity_audit("PRJ-1", "SA", as_of_date="2026-12-14")
        assert tampered["summary"]["clean"] is False
        disc = next(
            d for d in tampered["discrepancies"] if d["discrepancy_type"] == "boq_item_stage_quantity"
        )
        assert (disc["stored_qty"], disc["independent_qty"], disc["variance"]) == (
            "70.01",
            "70.00",
            "-0.01",
        )
        assert env.tables["BOQ Item Stage"]["STG-SA"]["measured_executed_qty"] == 70.01
        env.tables["BOQ Item Stage"]["STG-SA"]["measured_executed_qty"] = 70.0

        # Historical as-of excludes future accepted work.
        _add_accepted_pm(
            rt,
            "SA",
            "ITEM-SA",
            "STG-SA",
            [{"location": "PLOC-1", "qty": "10.00", "location_ref": "SA-001"}],
            date_value="2026-12-20",
            accepted_on="2026-12-20 10:00:00",
            pm_name="PM-FUTURE",
        )
        historical = rt.matrix_api.get_location_quantity_audit("PRJ-1", "SA", as_of_date="2026-12-14")
        assert historical["summary"]["by_uom"]["m3"]["accepted_total_qty"] == "70.00"
        env.tables["Progress Measurement"]["PM-FUTURE"]["status"] = "Rejected"

        # Evidence Only contributes zero and nonzero stored delta is an anomaly.
        env.add_policy(
            "LMP-EV", "SA", "ITEM-SA", "STG-SA", "Evidence Only", version=2, effective_date="2026-12-14"
        )
        env.tables["Location Measurement Policy"]["LMP-SA"]["status"] = "Superseded"
        env.add_unit("PLOC-3", "SA-003", header="SA")
        _add_accepted_pm(
            rt,
            "SA",
            "ITEM-SA",
            "STG-SA",
            [
                {
                    "location": "PLOC-3",
                    "qty": "5.00",
                    "location_ref": "SA-003",
                    "policy_version": 2,
                }
            ],
            pm_name="PM-EV",
        )
        ev_audit = rt.matrix_api.get_location_quantity_audit("PRJ-1", "SA")
        assert ev_audit["summary"]["by_uom"]["m3"]["accepted_total_qty"] == "70.00"
        assert ev_audit["summary"]["evidence_only_anomaly_count"] == 1

        # Legacy 3dp accepted history is reported read-only, never rounded.
        _add_accepted_pm(
            rt,
            "SA",
            "ITEM-SA",
            "STG-SA",
            [
                {
                    "location": "PLOC-1",
                    "qty": "1.005",
                    "raw": "1.005",
                    "location_ref": "SA-001",
                    "policy_version": 0,
                }
            ],
            pm_name="PM-LEGACY-3DP",
        )
        # Foreign project_location line is reported without including its total.
        _add_accepted_pm(
            rt,
            "SA",
            "ITEM-SA",
            "STG-SA",
            [
                {
                    "location": "PLOC-FOREIGN",
                    "qty": "9.00",
                    "raw": "9.00",
                    "location_ref": "FOREIGN",
                    "policy_version": 1,
                }
            ],
            pm_name="PM-FOREIGN",
        )
        mixed = rt.matrix_api.get_location_quantity_audit("PRJ-1", "SA")
        assert mixed["summary"]["precision_exception_count"] >= 1
        legacy = next(row for row in mixed["precision_exceptions"] if row["raw_value"] == "1.005")
        assert legacy["classification"] == "legacy_3dp_read_only"
        assert legacy["read_only"] is True and legacy["rounded"] is False
        assert mixed["summary"]["foreign_location_count"] == 1
        assert mixed["summary"]["by_uom"]["m3"]["accepted_total_qty"] == "71.005"

        # Permission denials: Site, partial QS; Finance full-header allowed.
        env.user = "site_partial@example.test"
        _reset_access(rt)
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.get_location_quantity_audit("PRJ-1", "SA")
        env.user = "qs_partial@example.test"
        _reset_access(rt)
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.get_location_quantity_audit("PRJ-1", "SA")
        env.user = "finance@example.test"
        _reset_access(rt)
        finance_audit = rt.matrix_api.get_location_quantity_audit("PRJ-1", "SA")
        assert finance_audit["read_only"] is True


def test_existing_aggregate_rollup_audit_remains_admin_only():
    with _f5_runtime() as rt:
        env = rt.env
        env.add_project("PRJ-1")
        _add_identity_users(rt)
        env.add_header("SA", project="PRJ-1", status="Locked", enabled=1)
        env.user = "qs@example.test"
        with pytest.raises(rt.frappe.PermissionError):
            rt.audit.audit_boq_rollups("SA")


# ---------------------------------------------------------------------------
# Q06 — legacy location_ref inventory, human confirmation and signed splits
# ---------------------------------------------------------------------------


def _cutover_fixture(runtime):
    env = runtime.env
    env.add_project("PRJ-1", company="CO-1")
    _add_identity_users(runtime)
    env.add_header("SA", project="PRJ-1", status="Locked", enabled=1)
    env.add_item("ITEM-SA", header="SA", unit="m3", quantity="200", has_stages=1)
    env.add_stage("STG-SA", "ITEM-SA", "200", code="Stage A")
    env.tables["BOQ Item Stage"]["STG-SA"]["execution_node"] = "EBS-SA"
    env.tables["Execution Breakdown Node"]["EBS-SA"] = {
        "name": "EBS-SA",
        "project": "PRJ-1",
        "title": "SA EBS",
        "ebs_code": "EB-SA",
        "parent_node": None,
        "is_group": 0,
        "disabled": 0,
    }
    env.tables["Project Location"]["PLOC-025"] = {
        "name": "PLOC-025",
        "project": "PRJ-1",
        "boq_header": "SA",
        "location_code": "SA-025",
        "actual_villa_no": "25",
        "plot_no": "108",
        "zone": "A",
        "title_en": "Villa 25",
        "title_ar": "فيلا 25",
        "status": "Active",
        "effective_from": "",
        "effective_to": "",
        "is_referenced": 0,
    }
    env.tables["Project Location"]["PLOC-040"] = {
        "name": "PLOC-040",
        "project": "PRJ-1",
        "boq_header": "SA",
        "location_code": "SA-040",
        "actual_villa_no": "40",
        "plot_no": "120",
        "zone": "A",
        "title_en": "Villa 40",
        "title_ar": "فيلا 40",
        "status": "Active",
        "effective_from": "",
        "effective_to": "",
        "is_referenced": 0,
    }
    # Legacy history: alias text, blank ref, EBS association, approved + draft.
    _add_accepted_pm(
        runtime,
        "SA",
        "ITEM-SA",
        "STG-SA",
        [
            {
                "location": None,
                "qty": "30.000",
                "raw": "30.000",
                "location_ref": "villa 25",
                "execution_node": "EBS-SA",
                "policy_version": 0,
            },
            {
                "location": None,
                "qty": "20.000",
                "raw": "20.000",
                "location_ref": "SA-040",
                "execution_node": "EBS-SA",
                "policy_version": 0,
            },
            {
                "location": None,
                "qty": "0.000",
                "raw": "0.000",
                "location_ref": "",
                "execution_node": "EBS-SA",
                "policy_version": 0,
            },
        ],
        pm_name="PM-LEGACY-ACCEPTED",
        measurement_type="Opening Measurement",
    )
    _add_accepted_pm(
        runtime,
        "SA",
        "ITEM-SA",
        "STG-SA",
        [
            {
                "location": None,
                "qty": "63.005",
                "raw": "63.005",
                "location_ref": "SA 025",
                "execution_node": "EBS-SA",
                "policy_version": 0,
            }
        ],
        pm_name="PM-LEGACY-DRAFT",
        status="Draft",
        accepted_on=None,
    )
    return env


def test_cutover_inventory_aliases_blanks_ebs_approved_history_and_no_auto_mapping():
    with _f5_runtime() as rt:
        env = _cutover_fixture(rt)
        before = copy.deepcopy(env.tables)
        env.user = "qs@example.test"
        _reset_access(rt)
        inventory = rt.matrix_api.get_location_cutover_inventory("PRJ-1", "SA")
        assert inventory["read_only"] is True and inventory["mutations_permitted"] is False
        assert inventory["auto_mapping_permitted"] is False
        assert inventory["requires_human_confirmation"] is True
        assert inventory["approved_history_line_count"] == 3
        assert inventory["blank_location_ref_count"] == 1
        groups = {g["normalized_location_ref"]: g for g in inventory["groups"]}
        assert "" in groups and groups[""]["blank"] is True
        alias_group = groups["villa 25"]
        assert alias_group["auto_mapped"] is False
        assert alias_group["approved_line_count"] == 1
        assert alias_group["requires_human_confirmation"] is True
        assert "EBS-SA" in alias_group["ebs_nodes"]
        assert alias_group["alias_candidates"]
        assert alias_group["alias_candidates"][0]["project_location"] == "PLOC-025"
        assert alias_group["line_references"][0]["measurement_line"]
        # Alias text "SA 025" candidates resolve to SA-025 but remain unapplied.
        assert groups["sa 025"]["alias_candidates"]
        assert groups["sa 025"]["candidate_status"] == "alias_candidates"
        assert env.tables == before

        # Project/header validation + role/location scope boundaries.
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.get_location_cutover_inventory("PRJ-OTHER", "SA")
        env.user = "site_a@example.test"
        _reset_access(rt)
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.get_location_cutover_inventory("PRJ-1", "SA")
        env.user = "finance@example.test"
        _reset_access(rt)
        assert rt.matrix_api.get_location_cutover_inventory("PRJ-1", "SA")["read_only"] is True


def test_cutover_human_confirmation_and_signed_split_validation():
    with _f5_runtime() as rt:
        env = _cutover_fixture(rt)
        before = copy.deepcopy(env.tables)
        env.user = "qs@example.test"
        _reset_access(rt)
        mappings = [
            {"location_ref": "villa 25", "project_location": "PLOC-025"},
            {"location_ref": "SA 025", "project_location": "PLOC-025"},
            {"location_ref": "SA-040", "project_location": "PLOC-040"},
        ]
        confirmation = _confirmation_for(rt, mappings)
        validated = rt.matrix_api.validate_location_cutover_confirmation(
            "PRJ-1", "SA", confirmation, as_of_date="2026-12-15"
        )
        assert validated["validated"] is True
        assert validated["applied"] is False and validated["mutations_permitted"] is False
        assert validated["mapping_count"] == 3
        assert validated["inventory_sha256"] == confirmation["inventory_sha256"]
        assert validated["confirmation_fingerprint"]
        bad_cases = [
            {**confirmation, "confirmed": False},
            {**confirmation, "confirmed": "yes"},
            {**confirmation, "confirmed_by": "system"},
            {**confirmation, "confirmed_by": "ghost@example.test"},
            {**confirmation, "confirmed_by": "site_a@example.test"},
            {**confirmation, "project": "PRJ-OTHER"},
            {**confirmation, "boq_header": "TA"},
            {**confirmation, "as_of_date": "2026-12-14"},
            {**confirmation, "confirmed_at": "2026-12-14 09:00:00"},
            {**confirmation, "inventory_sha256": "0" * 64},
            {
                **confirmation,
                "mappings": [{"location_ref": "villa 25", "project_location": "PLOC-025"}],
            },
            {
                **confirmation,
                "mappings": [
                    {"location_ref": "villa 25", "project_location": "PLOC-025", "inferred": True},
                    {"location_ref": "SA 025", "project_location": "PLOC-025"},
                    {"location_ref": "SA-040", "project_location": "PLOC-040"},
                ],
            },
            {
                **confirmation,
                "mappings": [
                    {"location_ref": "villa 25", "project_location": "PLOC-025"},
                    {"location_ref": "villa 25 ", "project_location": "PLOC-040"},
                    {"location_ref": "SA 025", "project_location": "PLOC-025"},
                    {"location_ref": "SA-040", "project_location": "PLOC-040"},
                ],
            },
            {
                **confirmation,
                "mappings": [
                    {"location_ref": "villa 25", "project_location": "PLOC-FOREIGN"},
                    {"location_ref": "SA 025", "project_location": "PLOC-025"},
                    {"location_ref": "SA-040", "project_location": "PLOC-040"},
                ],
            },
            {**confirmation, "mappings": mappings, "verified": True},
        ]
        for bad in bad_cases:
            with pytest.raises(rt.frappe.ValidationError):
                rt.cutover.validate_human_confirmation("PRJ-1", "SA", bad, as_of_date="2026-12-15")

        split = {
            "project": "PRJ-1",
            "boq_header": "SA",
            "boq_item": "ITEM-SA",
            "boq_item_stage": "STG-SA",
            "legacy_total": "50.000",
            "as_of_date": "2026-12-15",
            "source_evidence": "SIGNED-LEGACY-SUMMARY",
            "signatures": _valid_signatures("2026-12-15 10:00:00"),
            "splits": [
                {
                    "project_location": "PLOC-025",
                    "qty": "30.000",
                    "source_basis": "signed field measure",
                    "signed_by": "qs@example.test",
                    "signed_at": "2026-12-15 09:10:00",
                    "evidence_ref": "ROW-025",
                },
                {
                    "project_location": "PLOC-040",
                    "qty": "20.000",
                    "source_basis": "signed field measure",
                    "signed_by": "qs@example.test",
                    "signed_at": "2026-12-15 09:11:00",
                    "evidence_ref": "ROW-040",
                },
            ],
        }
        split_ok = rt.matrix_api.validate_location_cutover_split("PRJ-1", "SA", split)
        assert split_ok["validated"] is True
        assert split_ok["reconciled"] is True
        assert split_ok["auto_divided"] is False
        assert split_ok["mutations_permitted"] is False
        assert split_ok["split_total"] == "50.000"
        assert split_ok["legacy_total"] == "50.000"
        assert split_ok["ledger_total"] == "50.00"
        with pytest.raises(rt.frappe.ValidationError):
            rt.matrix_api.validate_location_cutover_split("PRJ-1", "SA", {**split, "legacy_total": "113.005"})
        bad_splits = [
            {**split, "auto_divided": True},
            {**split, "verified": True},
            {**split, "splits": []},
            {**split, "splits": None},
            {**split, "splits": [{**split["splits"][0], "project_location": "PLOC-040"}]},
            {**split, "splits": [{**split["splits"][0], "qty": "30.001"}, split["splits"][1]]},
            {
                **split,
                "signatures": [split["signatures"][0]],
            },
            {
                **split,
                "signatures": [
                    _valid_signatures()[0],
                    {**_valid_signatures()[1], "signed_by": "qs@example.test"},
                ],
            },
            {
                **split,
                "signatures": [
                    {
                        "signed_by": "ghost@example.test",
                        "role": "QS Engineer",
                        "signed_at": "2026-12-15 10:00:00",
                        "evidence_ref": "SIG-QS",
                    },
                    _valid_signatures()[1],
                ],
            },
            {
                **split,
                "signatures": [
                    {
                        "signed_by": "contracts@example.test",
                        "role": "QS Engineer",
                        "signed_at": "2026-12-15 10:00:00",
                        "evidence_ref": "SIG-QS",
                    },
                    _valid_signatures()[1],
                ],
            },
            {
                **split,
                "signatures": [
                    {**_valid_signatures()[0], "inferred": True},
                    _valid_signatures()[1],
                ],
            },
            {**split, "project": "PRJ-OTHER"},
            {**split, "boq_item": "ITEM-FOREIGN"},
            {**split, "as_of_date": "2026-12-13"},
            {
                **split,
                "splits": [{**split["splits"][0], "project_location": "PLOC-FOREIGN"}],
            },
        ]
        for bad in bad_splits:
            with pytest.raises(rt.frappe.ValidationError):
                rt.cutover.validate_signed_unit_split("PRJ-1", "SA", bad)
        assert env.tables == before


def test_cutover_precision_audit_and_explicit_precision_exceptions():
    with _f5_runtime() as rt:
        env = _cutover_fixture(rt)
        env.user = "qs@example.test"
        _reset_access(rt)
        audit = rt.matrix_api.get_location_legacy_precision_audit("PRJ-1", "SA", as_of_date="2026-12-15")
        assert audit["read_only"] is True and audit["auto_round_permitted"] is False
        assert audit["historical_bytes_preserved"] is True
        legacy_rows = audit["legacy_3dp_read_only"]
        assert len(legacy_rows) >= 2
        values = {row["raw_value"] for row in legacy_rows}
        assert "30.000" in values
        assert all(row["rounded"] is False and row["read_only"] is True for row in legacy_rows)
        assert audit["summary"]["draft_precision_review_count"] >= 1

        def exception_for(row, **overrides):
            item = {
                "progress_measurement": row["progress_measurement"],
                "measurement_line": row["measurement_line"],
                "field": row["field"],
                "raw_value": row["raw_value"],
                "classification": "legacy_3dp_read_only",
                "keep_original_bytes": True,
                "auto_round": False,
                "approved_by": "contracts@example.test",
                "approved_role": "Contracts Manager",
                "approved_at": "2026-12-15 10:00:00",
                "reason": "Preserve signed historical bytes",
                "evidence_ref": "PREC-EX-001",
            }
            item.update(overrides)
            return item

        exceptions = [exception_for(row) for row in legacy_rows]
        validated = rt.matrix_api.validate_location_cutover_precision_exceptions(
            "PRJ-1", "SA", exceptions, as_of_date="2026-12-15"
        )
        assert validated["validated"] is True
        assert validated["applied"] is False and validated["auto_round"] is False
        assert validated["complete"] is True
        assert validated["exception_count"] == len(legacy_rows)
        # Incomplete coverage is rejected, not silently ignored.
        with pytest.raises(rt.frappe.ValidationError):
            rt.cutover.validate_precision_exceptions("PRJ-1", "SA", exceptions[:-1], as_of_date="2026-12-15")
        base = exception_for(legacy_rows[0])
        for bad in (
            {**base, "auto_round": True},
            {**base, "auto_round": None},
            {**base, "keep_original_bytes": False},
            {**base, "approved_by": "auto"},
            {**base, "approved_by": "ghost@example.test"},
            {**base, "approved_by": "contracts@example.test", "approved_role": "Accountant"},
            {**base, "approved_at": "2026-12-14 10:00:00"},
            {**base, "approved_role": "Site Engineer"},
            {**base, "raw_value": "99.999"},
            {**base, "classification": "new_precision_violation"},
            {**base, "measurement_policy_version": 1},
            {**base, "verified": True},
        ):
            bad_list = [bad] + [exception_for(row) for row in legacy_rows[1:]]
            with pytest.raises(rt.frappe.ValidationError):
                rt.cutover.validate_precision_exceptions("PRJ-1", "SA", bad_list, as_of_date="2026-12-15")

        # New governed 3dp entry is a strict 2dp violation, not a legacy exception.
        _add_accepted_pm(
            rt,
            "SA",
            "ITEM-SA",
            "STG-SA",
            [
                {
                    "location": None,
                    "qty": "10.005",
                    "raw": "10.005",
                    "location_ref": "SA-025",
                    "policy_version": 1,
                    "execution_node": "EBS-SA",
                }
            ],
            pm_name="PM-NEW-3DP",
        )
        audit_new = rt.matrix_api.get_location_legacy_precision_audit("PRJ-1", "SA", as_of_date="2026-12-15")
        violation = next(row for row in audit_new["new_precision_violations"] if row["raw_value"] == "10.005")
        assert violation["classification"] == "new_precision_violation"
        assert violation["auto_round_permitted"] is False
        governed = {
            **base,
            "progress_measurement": "PM-NEW-3DP",
            "measurement_line": next(
                key
                for key, row in env.tables["Progress Measurement Line"].items()
                if row.get("parent") == "PM-NEW-3DP"
            ),
            "raw_value": "10.005",
        }
        governed_list = [governed] + [exception_for(row) for row in legacy_rows[1:]]
        with pytest.raises(rt.frappe.ValidationError):
            rt.cutover.validate_precision_exceptions("PRJ-1", "SA", governed_list, as_of_date="2026-12-15")


def test_cutover_mapping_incomplete_blank_truncated_and_duplicate_alias_controls():
    with _f5_runtime() as rt:
        env = _cutover_fixture(rt)
        env.user = "qs@example.test"
        _reset_access(rt)
        # Blank legacy ref with accepted quantity cannot be silently ignored or mapped.
        _add_accepted_pm(
            rt,
            "SA",
            "ITEM-SA",
            "STG-SA",
            [
                {
                    "location": None,
                    "qty": "5.000",
                    "raw": "5.000",
                    "location_ref": "   ",
                    "policy_version": 0,
                }
            ],
            date_value="2026-12-14",
            accepted_on="2026-12-14 12:00:00",
            pm_name="PM-BLANK-QTY",
        )
        confirmation = _confirmation_for(
            rt,
            [
                {"location_ref": "villa 25", "project_location": "PLOC-025"},
                {"location_ref": "SA 025", "project_location": "PLOC-025"},
                {"location_ref": "SA-040", "project_location": "PLOC-040"},
            ],
        )
        with pytest.raises(rt.frappe.ValidationError):
            rt.cutover.validate_human_confirmation("PRJ-1", "SA", confirmation)
        env.tables["Progress Measurement"]["PM-BLANK-QTY"]["status"] = "Rejected"

        # Truncated inventory cannot establish complete mapping.
        orig_limit = rt.cutover.MAX_INVENTORY_LINES
        rt.cutover.MAX_INVENTORY_LINES = 1
        try:
            with pytest.raises(rt.frappe.ValidationError):
                rt.cutover.validate_human_confirmation(
                    "PRJ-1",
                    "SA",
                    _confirmation_for(
                        rt,
                        [
                            {"location_ref": "villa 25", "project_location": "PLOC-025"},
                            {"location_ref": "SA 025", "project_location": "PLOC-025"},
                            {"location_ref": "SA-040", "project_location": "PLOC-040"},
                        ],
                    ),
                )
        finally:
            rt.cutover.MAX_INVENTORY_LINES = orig_limit

        # Ambiguous alias candidate is reported but never auto-mapped.
        env.tables["Project Location"]["PLOC-040"]["title_en"] = "Villa 25"
        inventory = _inventory_at(rt, "2026-12-15")
        groups = {row["normalized_location_ref"]: row for row in inventory["groups"]}
        assert groups["villa 25"]["candidate_status"] == "ambiguous_alias"
        assert groups["villa 25"]["auto_mapped"] is False
        assert len(groups["villa 25"]["alias_candidates"]) == 2


# ---------------------------------------------------------------------------
# Q06 — fail-closed two-period parity and read-only dry run
# ---------------------------------------------------------------------------


def test_two_period_parity_valid_fail_closed_and_authority_gates():
    with _f5_runtime() as rt:
        env = _parity_fixture(rt)
        env.user = "finance@example.test"
        _reset_access(rt)
        valid_evidence = _valid_parity_evidence(rt)
        before = copy.deepcopy(env.tables)
        parity = rt.matrix_api.compare_location_cutover_periods(
            "PRJ-1", "SA", valid_evidence, as_of_date="2026-03-05"
        )
        assert parity["read_only"] is True and parity["dry_run"] is True
        assert parity["mutations_permitted"] is False and parity["cutover_authorized"] is False
        assert parity["passed"] is True and parity["cutover_ready"] is False
        assert parity["authority_verified"] is True
        assert parity["verification_status"] == "verified"
        assert parity["three_b_proof"]["separate_regression_fixture_required"] is True
        assert parity["three_b_proof"]["verified_here"] is False
        assert len(parity["periods"]) == 2
        assert all(period["parity_passed"] for period in parity["periods"])
        assert parity["periods"][0]["reference_provenance"]["doctype"] == "Progress Measurement"
        assert parity["periods"][0]["authoritative_provenance"]["doctype"] == "IPC Calculation"
        # Target contract amounts are unrelated to the separate 3B regression fixture.
        assert parity["periods"][0]["invoice"]["amount"] == "56500.00"
        assert parity["periods"][0]["invoice"]["approved_net_payable"] == "50000.00"
        assert parity["periods"][0]["register"]["mismatch_count"] == 0
        assert parity["periods"][0]["reference_receipts"]["cash_total"] == "50000.00"
        assert parity["periods"][0]["gl"]["balanced"] is True
        assert parity["periods"][0]["holdings"]["available_total"] == "3500.00"
        assert env.tables == before

        # Financial drift in the accepted ledger yields comparison differences.
        p1_line_key = next(
            key
            for key, row in env.tables["Progress Measurement Line"].items()
            if row.get("parent") == "PM-P1"
        )
        p1_line = env.tables["Progress Measurement Line"][p1_line_key]
        p1_line_original = p1_line["period_qty_delta"]
        p1_line["period_qty_delta"] = 113.01
        mismatch_evidence = _valid_parity_evidence(rt)
        mismatch_result = rt.matrix_api.compare_location_cutover_periods(
            "PRJ-1", "SA", mismatch_evidence, as_of_date="2026-03-05"
        )
        assert mismatch_result["authority_verified"] is True
        assert mismatch_result["passed"] is False
        assert mismatch_result["cutover_ready"] is False
        assert mismatch_result["verification_status"] == "verified_with_differences"
        assert any(d["field"] == "accepted_totals" for d in mismatch_result["differences"])
        p1_line["period_qty_delta"] = p1_line_original

        # Tampering with a frozen approved snapshot without re-approval blocks verification.
        env.tables["IPC Measurement Snapshot"]["IPCS-IPC-001"]["cum_accepted_qty"] = 113.01
        snapshot_mutation = rt.matrix_api.compare_location_cutover_periods(
            "PRJ-1", "SA", valid_evidence, as_of_date="2026-03-05"
        )
        assert snapshot_mutation["authority_verified"] is False
        assert snapshot_mutation["verification_status"] == "blocked"
        assert snapshot_mutation["passed"] is False and snapshot_mutation["cutover_ready"] is False
        assert any("approved snapshot" in reason for reason in snapshot_mutation["blockers"])
        env.tables["IPC Measurement Snapshot"]["IPCS-IPC-001"]["cum_accepted_qty"] = 113.0

        # Missing stored authority returns blocked/unverified, never ready.
        saved_ipc = env.tables["IPC Calculation"].pop("IPC-001")
        blocked = rt.matrix_api.compare_location_cutover_periods(
            "PRJ-1", "SA", valid_evidence, as_of_date="2026-03-05"
        )
        assert blocked["authority_verified"] is False
        assert blocked["verification_status"] == "blocked"
        assert blocked["passed"] is False and blocked["cutover_ready"] is False
        assert blocked["blockers"]
        env.tables["IPC Calculation"]["IPC-001"] = saved_ipc

        def expect_fail(mutator):
            evidence = copy.deepcopy(valid_evidence)
            mutator(evidence)
            with pytest.raises(rt.frappe.ValidationError):
                rt.matrix_api.compare_location_cutover_periods(
                    "PRJ-1", "SA", evidence, as_of_date="2026-03-05"
                )

        def update_pack(evidence, period_idx, side, **updates):
            pack = copy.deepcopy(evidence["periods"][period_idx][side])
            pack.update(updates)
            evidence["periods"][period_idx][side] = rt.cutover.seal_evidence_pack(pack)

        # Fabricated but internally valid and equal on both sides is rejected against DB.
        expect_fail(
            lambda e: [
                update_pack(
                    e,
                    0,
                    side,
                    accepted_totals=[
                        {
                            "boq_item": "ITEM-SA",
                            "boq_item_stage": "STG-SA",
                            "project_location": "PLOC-025",
                            "uom": "m3",
                            "qty": "999.00",
                        }
                    ],
                )
                for side in ("reference", "authoritative")
            ]
        )
        # Resealed arbitrary hash text is rejected against stored approved source hashes.
        expect_fail(
            lambda e: [
                update_pack(
                    e,
                    0,
                    side,
                    hashes={key: "f" * 64 for key in e["periods"][0][side]["hashes"]},
                )
                for side in ("reference", "authoritative")
            ]
        )
        # Caller-supplied source labels and provenance are not authority.
        expect_fail(lambda e: update_pack(e, 0, "reference", source="authoritative_ledger"))
        expect_fail(
            lambda e: update_pack(
                e,
                0,
                "reference",
                provenance={
                    "doctype": "Progress Measurement",
                    "record_ids": ["PM-FAKE"],
                    "sha256": "0" * 64,
                },
            )
        )
        expect_fail(
            lambda e: update_pack(
                e,
                0,
                "reference",
                accepted_totals=[
                    {
                        "boq_item": "ITEM-SA",
                        "boq_item_stage": "STG-SA",
                        "project_location": "PLOC-025",
                        "uom": "m3",
                        "qty": "113.01",
                    }
                ],
            )
        )
        expect_fail(lambda e: update_pack(e, 0, "reference", captured_by="ghost@example.test"))
        expect_fail(lambda e: update_pack(e, 0, "reference", captured_at="2026-01-31T10:00:00"))
        expect_fail(lambda e: update_pack(e, 0, "reference", captured_at="2026-03-06T10:00:00"))
        expect_fail(
            lambda e: update_pack(
                e,
                0,
                "reference",
                invoice={**e["periods"][0]["reference"]["invoice"], "amount": "1.00"},
            )
        )
        expect_fail(
            lambda e: update_pack(
                e,
                0,
                "authoritative",
                evidence_id=e["periods"][0]["reference"]["evidence_id"],
            )
        )

        # Relabeled self-comparison: copy the approved side as reference.
        def self_compare(e):
            copied = copy.deepcopy(e["periods"][0]["authoritative"])
            copied["evidence_id"] = "REFORGED-1"
            copied = rt.cutover.seal_evidence_pack(copied)
            e["periods"][0]["reference"] = copied

        expect_fail(self_compare)
        # Missing schema field / tamper after seal / 3B checkpoints not allowed in target packs.
        expect_fail(lambda e: e["periods"][0]["reference"].pop("gl"))
        expect_fail(lambda e: e["periods"][0]["reference"]["invoice"].update({"amount": "1.00"}))
        expect_fail(
            lambda e: update_pack(
                e,
                0,
                "reference",
                checkpoints={
                    "ipc_001": {
                        "currency": "EGP",
                        "invoice": "131100.00",
                        "deductions": "30520.00",
                        "cash": "100580.00",
                    }
                },
            )
        )

        def non_consecutive(e):
            e["periods"][1]["period_start"] = "2026-02-02"
            for side in ("reference", "authoritative"):
                e["periods"][1][side] = rt.cutover.seal_evidence_pack(
                    {**e["periods"][1][side], "period_start": "2026-02-02"}
                )

        expect_fail(non_consecutive)

        # Unauthorized Site Engineer denied.
        env.user = "site_a@example.test"
        _reset_access(rt)
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.compare_location_cutover_periods(
                "PRJ-1", "SA", valid_evidence, as_of_date="2026-03-05"
            )


def test_cutover_complete_split_targets_and_unit_ledger_controls():
    with _f5_runtime() as rt:
        env = _parity_fixture(rt)
        env.user = "qs@example.test"
        _reset_access(rt)
        cutoff = "2026-03-05"
        confirmation = _confirmation_for(
            rt,
            [{"location_ref": "SA-025", "project_location": "PLOC-025"}],
            as_of_date=cutoff,
            confirmed_at="2026-03-05 09:00:00",
        )
        split = {
            "project": "PRJ-1",
            "boq_header": "SA",
            "boq_item": "ITEM-SA",
            "boq_item_stage": "STG-SA",
            "legacy_total": "158.00",
            "as_of_date": cutoff,
            "source_evidence": "SIGNED-LEGACY-SUMMARY",
            "signatures": _valid_signatures("2026-03-05 10:00:00"),
            "splits": [
                {
                    "project_location": "PLOC-025",
                    "qty": "158.00",
                    "source_basis": "signed field measure",
                    "signed_by": "qs@example.test",
                    "signed_at": "2026-03-05 09:10:00",
                    "evidence_ref": "ROW-025",
                }
            ],
        }
        # Add a second payable item/stage target to prove complete target coverage.
        env.add_item("ITEM-SA2", header="SA", unit="m3", quantity="50", has_stages=1)
        env.add_stage("STG-SA2", "ITEM-SA2", "50", code="Stage B")
        _add_accepted_pm(
            rt,
            "SA",
            "ITEM-SA2",
            "STG-SA2",
            [{"location": "PLOC-040", "qty": "12.00", "location_ref": "SA-040", "policy_version": 0}],
            date_value="2026-02-11",
            accepted_on="2026-02-11 10:00:00",
            pm_name="PM-P2-EXTRA",
        )
        second_confirmation = _confirmation_for(
            rt,
            [
                {"location_ref": "SA-025", "project_location": "PLOC-025"},
                {"location_ref": "SA-040", "project_location": "PLOC-040"},
            ],
            as_of_date=cutoff,
            confirmed_at="2026-03-05 09:00:00",
        )
        parity = _valid_parity_evidence(rt)
        partial = rt.matrix_api.run_location_cutover_dry_run(
            "PRJ-1",
            "SA",
            as_of_date=cutoff,
            mapping_confirmation=second_confirmation,
            unit_split=split,
            parity_evidence=parity,
        )
        assert partial["ready_for_owner_review"] is False
        assert partial["verification_status"] == "blocked"
        assert any("payable item/stage targets" in reason for reason in partial["blocking_reasons"])

        split2 = {
            **split,
            "boq_item": "ITEM-SA2",
            "boq_item_stage": "STG-SA2",
            "legacy_total": "12.00",
            "splits": [
                {
                    **split["splits"][0],
                    "project_location": "PLOC-040",
                    "qty": "12.00",
                    "evidence_ref": "ROW-040",
                }
            ],
        }
        complete = rt.matrix_api.validate_location_cutover_split(
            "PRJ-1", "SA", [split, split2], as_of_date=cutoff
        )
        assert complete["validated"] is True and complete["target_count"] == 2
        # Per-unit split must tie to the mapped accepted ledger at the same cutoff.
        wrong_unit = copy.deepcopy(split)
        wrong_unit["splits"][0]["qty"] = "157.99"
        wrong_unit["splits"].append(
            {
                **split["splits"][0],
                "project_location": "PLOC-040",
                "qty": "0.01",
                "evidence_ref": "ROW-040",
            }
        )
        with pytest.raises(rt.frappe.ValidationError):
            rt.cutover.validate_signed_unit_split(
                "PRJ-1", "SA", wrong_unit, as_of_date=cutoff, mapping=second_confirmation["mappings"]
            )
        # Mapping omission / stale content in dry run is blocked, not ready.
        stale = copy.deepcopy(second_confirmation)
        stale["inventory_sha256"] = "0" * 64
        stale_result = rt.matrix_api.run_location_cutover_dry_run(
            "PRJ-1", "SA", as_of_date=cutoff, mapping_confirmation=stale, unit_split=split
        )
        assert stale_result["ready_for_owner_review"] is False
        assert stale_result["verification_status"] == "blocked"


def test_cutover_dry_run_is_read_only_blocks_missing_and_reports_rollback_guidance():
    with _f5_runtime() as rt:
        env = _parity_fixture(rt)
        cutoff = "2026-03-05"
        before = copy.deepcopy(env.tables)
        env.user = "qs@example.test"
        _reset_access(rt)
        empty = rt.matrix_api.run_location_cutover_dry_run("PRJ-1", "SA", as_of_date=cutoff)
        assert empty["dry_run"] is True and empty["read_only"] is True
        assert empty["mutations_permitted"] is False
        assert empty["cutover_performed"] is False
        assert empty["cutover_authorized"] is False
        assert empty["legacy_cutover_applied"] is False
        assert empty["ready_for_owner_review"] is False
        assert empty["verification_status"] == "blocked"
        assert len(empty["blocking_reasons"]) >= 3
        assert empty["rollback_guidance"]["mode"] == "non_destructive_suspend_and_restore"
        assert empty["rollback_guidance"]["destructive_actions_permitted"] is False
        assert empty["inventory"]["read_only"] is True
        assert empty["precision_audit"]["read_only"] is True
        assert env.tables == before

        # Supply complete, independently verifiable evidence; dry run still writes nothing.
        confirmation = _confirmation_for(
            rt,
            [{"location_ref": "SA-025", "project_location": "PLOC-025"}],
            as_of_date=cutoff,
            confirmed_at="2026-03-05 09:00:00",
        )
        split = {
            "project": "PRJ-1",
            "boq_header": "SA",
            "boq_item": "ITEM-SA",
            "boq_item_stage": "STG-SA",
            "legacy_total": "158.00",
            "as_of_date": cutoff,
            "source_evidence": "SIGNED-LEGACY-SUMMARY",
            "signatures": _valid_signatures("2026-03-05 10:00:00"),
            "splits": [
                {
                    "project_location": "PLOC-025",
                    "qty": "158.00",
                    "source_basis": "signed field measure",
                    "signed_by": "qs@example.test",
                    "signed_at": "2026-03-05 09:10:00",
                    "evidence_ref": "ROW-025",
                }
            ],
        }
        parity = _valid_parity_evidence(rt)
        complete = rt.matrix_api.run_location_cutover_dry_run(
            "PRJ-1",
            "SA",
            as_of_date=cutoff,
            mapping_confirmation=confirmation,
            unit_split=split,
            parity_evidence=parity,
        )
        # Even a complete target comparison cannot replace the separate 3B proof.
        assert complete["ready_for_owner_review"] is False
        assert complete["verification_status"] == "blocked"
        assert complete["authority_verified"] is False
        assert complete["three_b_proof"]["verified"] is False
        assert complete["blocking_reasons"] == complete["three_b_proof"]["blockers"]
        assert complete["mapping_confirmation"]["validated"] is True
        assert complete["unit_split"]["validated"] is True
        assert complete["unit_split"]["targets"][0]["unit_ledger_verified"] is True
        assert complete["two_period_parity"]["passed"] is True
        assert complete["two_period_parity"]["authority_verified"] is True
        assert complete["candidate_totals"]["connected"] is True
        assert (
            complete["candidate_totals"]["mapping_fingerprint"]
            == complete["mapping_confirmation"]["confirmation_fingerprint"]
        )
        assert (
            complete["candidate_totals"]["split_fingerprint"] == complete["unit_split"]["splits_fingerprint"]
        )
        assert complete["candidate_totals"]["signed_split_totals"] == {"ITEM-SA/STG-SA": "158.00"}
        assert complete["candidate_totals"]["ledger_totals"] == {"ITEM-SA/STG-SA": "158.00"}
        assert complete["candidate_totals"]["parity_latest_reference_totals"] == {"ITEM-SA/STG-SA": "158.00"}
        assert complete["candidate_totals"]["signed_unit_totals"] == {"ITEM-SA/STG-SA/PLOC-025": "158.00"}
        assert complete["candidate_totals"]["mapped_ledger_unit_totals"] == {
            "ITEM-SA/STG-SA/PLOC-025": "158.00"
        }
        assert complete["candidate_totals"]["mapping_unmapped_count"] == 0
        assert complete["cutover_performed"] is False
        assert complete["mutations_permitted"] is False
        assert complete["legacy_cutover_applied"] is False
        assert complete["manual_owner_authorization_required"] is True
        assert env.tables == before

        # Fabricated parity evidence is blocked/unverified in dry run, never ready.
        bad_parity = copy.deepcopy(parity)
        for side in ("reference", "authoritative"):
            pack = copy.deepcopy(bad_parity["periods"][0][side])
            pack["accepted_totals"] = [
                {
                    "boq_item": "ITEM-SA",
                    "boq_item_stage": "STG-SA",
                    "project_location": "PLOC-025",
                    "uom": "m3",
                    "qty": "999.00",
                }
            ]
            bad_parity["periods"][0][side] = rt.cutover.seal_evidence_pack(pack)
        fabricated = rt.matrix_api.run_location_cutover_dry_run(
            "PRJ-1",
            "SA",
            as_of_date=cutoff,
            mapping_confirmation=confirmation,
            unit_split=split,
            parity_evidence=bad_parity,
        )
        assert fabricated["ready_for_owner_review"] is False
        assert fabricated["verification_status"] == "unverified"
        assert fabricated["cutover_performed"] is False


def test_historical_audit_avoids_live_caches_and_orders_late_backdated_basis():
    with _f5_runtime() as rt:
        env = rt.env
        env.today = "2026-12-25"
        env.now = "2026-12-25 09:00:00"
        env.add_project("PRJ-1", company="CO-1")
        _add_identity_users(rt)
        env.add_header("SA", project="PRJ-1", status="Locked", enabled=1)
        env.add_item("ITEM-SA", header="SA", unit="m3", quantity="200", has_stages=1)
        env.tables["BOQ Item"]["ITEM-SA"]["cost_item"] = "Concrete"
        env.add_stage("STG-SA", "ITEM-SA", "200", code="Stage A")
        env.add_policy(
            "LMP-SA", "SA", "ITEM-SA", "STG-SA", "Location Based", version=1, effective_date="2026-12-01"
        )
        env.add_unit("PLOC-1", "SA-001", header="SA", title_en="Villa 1", title_ar="فيلا 1")
        _add_accepted_pm(
            rt,
            "SA",
            "ITEM-SA",
            "STG-SA",
            [{"location": "PLOC-1", "qty": "40.00", "location_ref": "SA-001", "policy_version": 1}],
            date_value="2026-12-10",
            accepted_on="2026-12-10 10:00:00",
            pm_name="PM-BASE",
        )
        base_line = next(
            row for row in env.tables["Progress Measurement Line"].values() if row.get("parent") == "PM-BASE"
        )
        base_line["resulting_cumulative_qty"] = 39.5
        _add_accepted_pm(
            rt,
            "SA",
            "ITEM-SA",
            "STG-SA",
            [{"location": "PLOC-1", "qty": "20.00", "location_ref": "SA-001", "policy_version": 1}],
            date_value="2026-12-20",
            accepted_on="2026-12-20 10:00:00",
            pm_name="PM-LATER",
        )
        later_line = next(
            row for row in env.tables["Progress Measurement Line"].values() if row.get("parent") == "PM-LATER"
        )
        later_line["resulting_cumulative_qty"] = 60.0
        env.tables["BOQ Item"]["ITEM-SA"]["quantity_executed"] = 60.0
        env.tables["BOQ Item Stage"]["STG-SA"]["measured_executed_qty"] = 60.0
        env.user = "finance@example.test"
        _reset_access(rt)
        historical = rt.matrix_api.get_location_quantity_audit("PRJ-1", "SA", as_of_date="2026-12-15")
        assert historical["historical_cutoff"] is True
        assert historical["stored_cache_comparison_applied"] is False
        assert historical["summary"]["by_uom"]["m3"]["accepted_total_qty"] == "40.00"
        # Today's 60.00 cache is not compared with the 40.00 historical cutoff.
        assert not any(
            row["discrepancy_type"] in ("boq_item_quantity", "boq_item_stage_quantity")
            for row in historical["discrepancies"]
        )
        # Independent line-level discrepancy at the same cutoff is still reported.
        unit_disc = next(
            row
            for row in historical["discrepancies"]
            if row["discrepancy_type"] == "unit_cumulative_quantity"
        )
        assert (unit_disc["stored_qty"], unit_disc["independent_qty"], unit_disc["variance"]) == (
            "39.50",
            "40.00",
            "0.50",
        )
        # Current cutoff compares live caches and is clean after the future line.
        current = rt.matrix_api.get_location_quantity_audit("PRJ-1", "SA", as_of_date="2026-12-25")
        assert current["historical_cutoff"] is False
        assert current["stored_cache_comparison_applied"] is True
        assert current["summary"]["by_uom"]["m3"]["accepted_total_qty"] == "60.00"
        assert current["summary"]["clean"] is True

        # Late/backdated acceptance: canonical order is period_cutoff, measurement_date,
        # acceptance timestamp, parent, idx, line.  The later-period backdated row is
        # the latest accepted unit basis even though its measurement_date is earlier.
        _add_accepted_pm(
            rt,
            "SA",
            "ITEM-SA",
            "STG-SA",
            [
                {
                    "location": "PLOC-1",
                    "qty": "-5.00",
                    "location_ref": "SA-001",
                    "policy_version": 1,
                    "previous": "50.00",
                    "resulting": "45.00",
                    "raw": "backdated-late",
                    "remarks": "backdated accepted later",
                }
            ],
            date_value="2026-12-05",
            accepted_on="2026-12-24 10:00:00",
            pm_name="PM-BACKDATED-LATE",
            cutoff="2026-12-20",
        )
        # Make the other latest line carry earlier period_cutoff/acceptance markers.
        env.tables["Progress Measurement"]["PM-BASE"]["measurement_date"] = "2026-12-10"
        env.tables["Progress Measurement"]["PM-BASE"]["period_cutoff_date"] = "2026-12-10"
        env.tables["Progress Measurement"]["PM-BASE"]["qs_accepted_on"] = "2026-12-10 10:00:00"
        env.tables["Progress Measurement"]["PM-LATER"]["measurement_date"] = "2026-12-15"
        env.tables["Progress Measurement"]["PM-LATER"]["period_cutoff_date"] = "2026-12-15"
        env.tables["Progress Measurement"]["PM-LATER"]["qs_accepted_on"] = "2026-12-15 09:00:00"
        matrix = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-SA", measurement_date="2026-12-31")
        cell = matrix["rows"][0]["cells"]["STG-SA"]
        assert cell["latest_progress_measurement"] == "PM-BACKDATED-LATE"
        assert cell["entered_value_raw"] == "backdated-late"
        assert cell["previous_accepted_qty"] == "50.00"
        assert matrix["rows"][0]["accepted_total_qty"] == "55.00"

        # Historical effective plan resolves at the requested historical date.
        lp = sys.modules["construction.services.location_plans"]
        original_resolve = lp.resolve_unit_effective_plan
        seen_dates = []

        def dated_plan(boq_header, boq_item, stage, loc, as_of_date=None, *, locking=False):
            seen_dates.append(as_of_date)
            effective = "10.00" if as_of_date == "2026-12-10" else "20.00"
            return {
                "applicable": True,
                "reason": "applicable",
                "effective_qty": effective,
                "standard_qty": effective,
                "exception_qty": "0.00",
                "standard_name": f"LPS-{as_of_date}",
            }

        lp.resolve_unit_effective_plan = dated_plan
        try:
            early = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-SA", measurement_date="2026-12-10")
            late = rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-SA", measurement_date="2026-12-31")
        finally:
            lp.resolve_unit_effective_plan = original_resolve
        assert early["rows"][0]["cells"]["STG-SA"]["effective_plan_qty"] == "10.00"
        assert late["rows"][0]["cells"]["STG-SA"]["effective_plan_qty"] == "20.00"
        assert "2026-12-10" in seen_dates and "2026-12-31" in seen_dates


def test_parity_unrelated_target_and_separate_three_b_proof():
    with _f5_runtime() as rt:
        env = _parity_fixture(rt)
        _three_b_fixture(rt)
        env.user = "finance@example.test"
        _reset_access(rt)
        target_evidence = _valid_parity_evidence(rt)
        target = rt.matrix_api.compare_location_cutover_periods(
            "PRJ-1", "SA", target_evidence, as_of_date="2026-03-05"
        )
        assert target["passed"] is True and target["cutover_ready"] is False
        assert target["periods"][0]["invoice"]["number"] == "INV-001"
        assert target["periods"][1]["invoice"]["number"] == "INV-002"
        target_amounts = {period["invoice"]["amount"] for period in target["periods"]}
        assert target_amounts == {"56500.00", "22500.00"}
        assert not target_amounts & {"131100.00", "129960.00"}

        # The unrelated target contract does not require 3B invoices in its own scope.
        target_three_b = rt.matrix_api.verify_location_cutover_three_b_proof(
            "PRJ-1", "SA", as_of_date="2026-04-05"
        )
        assert target_three_b["verified"] is False
        assert target_three_b["authority_verified"] is False
        assert target_three_b["verification_status"] == "blocked"
        assert target_three_b["passed"] is False and target_three_b["cutover_ready"] is False
        assert target_three_b["checkpoints"] == {}
        assert target_three_b["blockers"]

        # The separate 3B regression fixture verifies with actual cash receipts,
        # real register zero variance, and recomputed approved hashes.
        before_three_b_verify = copy.deepcopy(env.tables)
        proof = rt.matrix_api.verify_location_cutover_three_b_proof("PRJ-3B", "H3B", as_of_date="2026-04-05")
        assert proof["verified"] is True and proof["passed"] is True
        assert proof["authority_verified"] is True
        assert proof["verification_status"] == "verified"
        assert proof["read_only"] is True and proof["mutations_permitted"] is False
        assert proof["checkpoints"]["ipc_001"] == {
            "currency": "EGP",
            "invoice": "131100.00",
            "deductions": "30520.00",
            "cash": "100580.00",
        }
        assert proof["checkpoints"]["ipc_002"] == {
            "currency": "EGP",
            "invoice": "129960.00",
            "deductions": "37472.00",
            "cash": "92488.00",
        }
        assert proof["register_mismatch_count"] == 0
        assert sorted(row["paid_amount"] for row in proof["actual_cash_receipts"]) == [
            "100580.00",
            "92488.00",
        ]
        assert sorted(row["allocated_amount"] for row in proof["actual_cash_receipts"]) == [
            "129960.00",
            "131100.00",
        ]
        for key in ("ipc_001", "ipc_002"):
            prov = proof["provenance"][key]
            assert prov["register_mismatch_count"] == 0
            assert len(prov["approved_snapshot_sha256"]) == 64
            assert prov["ipc_calculation"].startswith("IPC-3B-")
            assert prov["sales_invoice"].startswith("INV-3B-")
            assert prov["receipts"]
        assert env.tables == before_three_b_verify

        # The target dry run may verify the separately scoped 3B fixture without
        # requiring 3B amounts in its own target contract.
        cutoff = "2026-04-05"
        confirmation = _confirmation_for(
            rt,
            [{"location_ref": "SA-025", "project_location": "PLOC-025"}],
            as_of_date=cutoff,
            confirmed_at=f"{cutoff} 09:00:00",
        )
        split = {
            "project": "PRJ-1",
            "boq_header": "SA",
            "boq_item": "ITEM-SA",
            "boq_item_stage": "STG-SA",
            "legacy_total": "158.00",
            "as_of_date": cutoff,
            "source_evidence": "SIGNED-LEGACY-SUMMARY",
            "signatures": _valid_signatures(f"{cutoff} 10:00:00"),
            "splits": [
                {
                    "project_location": "PLOC-025",
                    "qty": "158.00",
                    "source_basis": "signed field measure",
                    "signed_by": "qs@example.test",
                    "signed_at": f"{cutoff} 09:10:00",
                    "evidence_ref": "ROW-025",
                }
            ],
        }
        dry = rt.matrix_api.run_location_cutover_dry_run(
            "PRJ-1",
            "SA",
            as_of_date=cutoff,
            mapping_confirmation=confirmation,
            unit_split=split,
            parity_evidence=target_evidence,
            three_b_scope={"project": "PRJ-3B", "boq_header": "H3B"},
        )
        assert dry["ready_for_owner_review"] is True, dry["blocking_reasons"]
        assert dry["verification_status"] == "verified"
        assert dry["candidate_totals"]["connected"] is True
        assert dry["three_b_proof"]["verified"] is True
        assert dry["three_b_proof"]["project"] == "PRJ-3B"

        base_tables = copy.deepcopy(env.tables)

        def reset():
            env.tables = copy.deepcopy(base_tables)

        def blocked_three_b():
            result = rt.matrix_api.verify_location_cutover_three_b_proof(
                "PRJ-3B", "H3B", as_of_date="2026-04-05"
            )
            assert result["verified"] is False
            assert result["authority_verified"] is False
            assert result["verification_status"] == "blocked"
            assert result["passed"] is False and result["cutover_ready"] is False
            assert result["blockers"]
            return result

        # Missing actual cash receipt blocks the separate proof.
        saved_pe = env.tables["Payment Entry"].pop("PE-INV-3B-001")
        blocked_three_b()
        env.tables["Payment Entry"]["PE-INV-3B-001"] = saved_pe
        reset()

        # Wrong actual cash receipt amount blocks the separate proof.
        env.tables["Payment Entry"]["PE-INV-3B-001"]["paid_amount"] = 90000.0
        blocked_three_b()
        reset()

        # Nonzero real register reconciliation blocks the separate proof.
        env.tables["IPC Calculation"]["IPC-3B-001"]["invoicing_status"] = "Pending Invoice"
        blocked_three_b()
        reset()

        # Settlement mismatch in stored invoice AR blocks the separate proof.
        env.tables["Sales Invoice"]["INV-3B-001"]["outstanding_amount"] = 100.0
        blocked_three_b()
        reset()

        # Tampered/missing approved hash blocks the separate proof.
        env.tables["IPC Calculation"]["IPC-3B-002"]["approved_snapshot_sha256"] = "f" * 64
        blocked_three_b()
        reset()

        # Unauthorized role cannot run the separate proof.
        env.user = "site_a@example.test"
        _reset_access(rt)
        with pytest.raises(rt.frappe.PermissionError):
            rt.matrix_api.verify_location_cutover_three_b_proof("PRJ-3B", "H3B", as_of_date="2026-04-05")


def test_three_b_proof_reconciles_split_advance_and_settlement_receipts():
    with _f5_runtime() as rt:
        env = rt.env
        _parity_fixture(rt)
        _three_b_fixture(rt)
        env.user = "finance@example.test"
        _reset_access(rt)
        # Match the retained live 3B pattern: one earlier advance/partial receipt allocated to
        # invoice 1, then a final settlement receipt with non-cash deductions.
        env.tables["Payment Entry Reference"]["PE-INV-3B-001-REF-1"]["allocated_amount"] = 116100.0
        env.tables["Payment Entry Deduction"]["PE-INV-3B-001-DED-1"]["amount"] = 15520.0
        env.tables["Payment Entry"]["PE-INV-3B-001"]["paid_amount"] = 100580.0
        env.tables["Payment Entry"]["PE-INV-3B-001"]["received_amount"] = 100580.0
        env.tables["Payment Entry"]["PE-INV-3B-001-ADV"] = {
            "name": "PE-INV-3B-001-ADV",
            "docstatus": 1,
            "posting_date": "2026-03-05",
            "company": "CO-1",
            "party_type": "Customer",
            "party": "CUST-1",
            "project": "PRJ-3B",
            "paid_amount": 15000.0,
            "received_amount": 15000.0,
            "payment_type": "Receive",
            "paid_from_account_currency": "EGP",
            "paid_to_account_currency": "EGP",
        }
        env.tables["Payment Entry Reference"]["PE-INV-3B-001-ADV-REF-1"] = {
            "name": "PE-INV-3B-001-ADV-REF-1",
            "parent": "PE-INV-3B-001-ADV",
            "parenttype": "Payment Entry",
            "parentfield": "references",
            "idx": 1,
            "reference_doctype": "Sales Invoice",
            "reference_name": "INV-3B-001",
            "allocated_amount": 15000.0,
        }
        proof = rt.matrix_api.verify_location_cutover_three_b_proof("PRJ-3B", "H3B", as_of_date="2026-04-05")
        assert proof["verified"] is True and proof["passed"] is True
        assert proof["checkpoints"]["ipc_001"] == {
            "currency": "EGP",
            "invoice": "131100.00",
            "deductions": "30520.00",
            "cash": "100580.00",
        }
        prov = proof["provenance"]["ipc_001"]
        assert prov["settlement_cash_total"] == "100580.00"
        assert prov["settlement_deductions_total"] == "15520.00"
        assert prov["prior_allocations_total"] == "15000.00"
        assert prov["actual_cash_total"] == "115580.00"
        roles = {row["payment_entry"]: row["role"] for row in prov["receipts"]}
        assert roles == {
            "PE-INV-3B-001": "settlement",
            "PE-INV-3B-001-ADV": "prior_allocation",
        }
        assert sorted(row["paid_amount"] for row in proof["actual_cash_receipts"]) == [
            "100580.00",
            "15000.00",
            "92488.00",
        ]
        assert {row["payment_entry"]: row["role"] for row in proof["actual_cash_receipts"]} == {
            "PE-INV-3B-001": "settlement",
            "PE-INV-3B-001-ADV": "prior_allocation",
            "PE-INV-3B-002": "settlement",
        }

        base_tables = copy.deepcopy(env.tables)

        def blocked():
            result = rt.matrix_api.verify_location_cutover_three_b_proof(
                "PRJ-3B", "H3B", as_of_date="2026-04-05"
            )
            assert result["verified"] is False and result["verification_status"] == "blocked"
            assert result["blockers"]
            return result

        # Tampered prior receipt cash is rejected.
        env.tables["Payment Entry"]["PE-INV-3B-001-ADV"]["paid_amount"] = 15001.0
        blocked()
        env.tables = copy.deepcopy(base_tables)
        # Missing prior advance allocation makes invoice allocations incomplete.
        env.tables["Payment Entry"].pop("PE-INV-3B-001-ADV")
        blocked()
        env.tables = copy.deepcopy(base_tables)
        # Tampered settlement deduction is rejected.
        env.tables["Payment Entry Deduction"]["PE-INV-3B-001-DED-1"]["amount"] = 15521.0
        blocked()
        env.tables = copy.deepcopy(base_tables)
        # Extra unexplained cash-only allocation is rejected by total allocation tie-out.
        env.tables["Payment Entry"]["PE-INV-3B-001-EXTRA"] = {
            **env.tables["Payment Entry"]["PE-INV-3B-001-ADV"],
            "name": "PE-INV-3B-001-EXTRA",
            "paid_amount": 1.0,
            "received_amount": 1.0,
        }
        env.tables["Payment Entry Reference"]["PE-INV-3B-001-EXTRA-REF"] = {
            **env.tables["Payment Entry Reference"]["PE-INV-3B-001-ADV-REF-1"],
            "name": "PE-INV-3B-001-EXTRA-REF",
            "parent": "PE-INV-3B-001-EXTRA",
            "allocated_amount": 1.0,
        }
        blocked()


def test_parity_financial_corruption_and_nonzero_register_fail():
    with _f5_runtime() as rt:
        env = _parity_fixture(rt)
        env.user = "finance@example.test"
        _reset_access(rt)
        valid_evidence = _valid_parity_evidence(rt)
        base_tables = copy.deepcopy(env.tables)

        def reset():
            env.tables = copy.deepcopy(base_tables)

        def compare_fresh():
            evidence = _valid_parity_evidence(rt)
            return rt.matrix_api.compare_location_cutover_periods(
                "PRJ-1", "SA", evidence, as_of_date="2026-03-05"
            )

        # Balanced GL corruption is detected against independent invoice replay.
        env.tables["GL Entry"]["GL-INV-001-AR"]["debit"] = 57500.0
        env.tables["GL Entry"]["GL-INV-001-REV"]["credit"] = 57500.0
        gl_result = compare_fresh()
        assert gl_result["authority_verified"] is True
        assert gl_result["passed"] is False and gl_result["cutover_ready"] is False
        assert gl_result["verification_status"] == "verified_with_differences"
        assert any(d["field"] == "gl" for d in gl_result["differences"])
        reset()

        # Stored invoice corruption drifts reference and real register from IPC bridge.
        env.tables["Sales Invoice"]["INV-001"]["grand_total"] = 57500.0
        env.tables["Sales Invoice"]["INV-001"]["net_total"] = 57500.0
        invoice_result = compare_fresh()
        assert invoice_result["authority_verified"] is True
        assert invoice_result["passed"] is False and invoice_result["cutover_ready"] is False
        difference_fields = {d["field"] for d in invoice_result["differences"]}
        assert {"invoice", "register", "register_reconciliation"} <= difference_fields
        reset()

        # A real register reconciliation mismatch alone is never a pass.
        env.tables["IPC Calculation"]["IPC-001"]["invoicing_status"] = "Pending Invoice"
        register_result = compare_fresh()
        assert register_result["authority_verified"] is True
        assert register_result["passed"] is False and register_result["cutover_ready"] is False
        assert register_result["verification_status"] == "verified_with_differences"
        assert any(d["field"] == "register_reconciliation" for d in register_result["differences"])
        register_diff = next(d for d in register_result["differences"] if d["field"] == "register")
        assert register_diff["authoritative_value"]["mismatch_count"] == 1
        assert register_diff["reference_value"]["mismatch_count"] == 0
        # Old sealed packs are stale against changed stored authority and are rejected.
        with pytest.raises(rt.frappe.ValidationError):
            rt.matrix_api.compare_location_cutover_periods(
                "PRJ-1", "SA", valid_evidence, as_of_date="2026-03-05"
            )
        reset()

        # Stored AR outstanding drift fails parity.
        env.tables["Sales Invoice"]["INV-001"]["outstanding_amount"] = 1000.0
        ar_result = compare_fresh()
        assert ar_result["authority_verified"] is True
        assert ar_result["passed"] is False and ar_result["cutover_ready"] is False
        assert any(d["field"] in ("register", "register_reconciliation") for d in ar_result["differences"])
        reset()

        # Actual cash receipt corruption fails reference reconciliation.
        env.tables["Payment Entry"]["PE-INV-001"]["paid_amount"] = 40000.0
        receipt_result = compare_fresh()
        assert receipt_result["authority_verified"] is True
        assert receipt_result["passed"] is False and receipt_result["cutover_ready"] is False
        assert any(
            d["field"] in ("register", "register_reconciliation") for d in receipt_result["differences"]
        )
        reset()

        # Reconciling but wrong stored pool balances drift from movement replay.
        env.tables["Contract Held-Fund Pool"]["CHFP-1"]["booked_withholdings"] = 6000.0
        env.tables["Contract Held-Fund Pool"]["CHFP-1"]["available_amount"] = 4500.0
        pool_result = compare_fresh()
        assert pool_result["authority_verified"] is True
        assert pool_result["passed"] is False and pool_result["cutover_ready"] is False
        assert any(d["field"] == "holdings" for d in pool_result["differences"])
        reset()

        # Non-reconciling stored pool evidence blocks/unverifies rather than passes.
        env.tables["Contract Held-Fund Pool"]["CHFP-1"]["available_amount"] = 9999.0
        blocked = rt.matrix_api.compare_location_cutover_periods(
            "PRJ-1", "SA", valid_evidence, as_of_date="2026-03-05"
        )
        assert blocked["authority_verified"] is False
        assert blocked["verification_status"] == "blocked"
        assert blocked["passed"] is False and blocked["cutover_ready"] is False
        assert any("pool" in reason.lower() for reason in blocked["blockers"])
        reset()


def test_parity_cutoff_excludes_post_period_movements_and_detects_stored_drift():
    with _f5_runtime() as rt:
        env = _parity_fixture(rt)
        env.user = "finance@example.test"
        _reset_access(rt)
        _add_accepted_pm(
            rt,
            "SA",
            "ITEM-SA",
            "STG-SA",
            [{"location": "PLOC-040", "qty": "10.00", "location_ref": "SA-040", "policy_version": 0}],
            date_value="2026-03-10",
            accepted_on="2026-03-10 10:00:00",
            pm_name="PM-P3-AFTER",
        )
        env.tables["GL Entry"]["GL-POOL-LATE"] = {
            "name": "GL-POOL-LATE",
            "voucher_type": "Journal Entry",
            "voucher_no": "JE-POOL-LATE",
            "is_cancelled": 0,
            "posting_date": "2026-03-10",
            "company": "CO-1",
            "account": "Held Funds - CO-1",
            "project": "PRJ-1",
            "cost_center": "CC-1",
            "debit": 200.0,
            "credit": 0.0,
        }
        # A verified current summary must include the later posted movement.
        base_pool = copy.deepcopy(env.tables["Contract Held-Fund Pool"]["CHFP-1"])
        env.tables["Contract Held-Fund Pool"]["CHFP-1"]["booked_withholdings"] = 5200.0
        env.tables["Contract Held-Fund Pool"]["CHFP-1"]["available_amount"] = 3700.0
        evidence = _valid_parity_evidence(rt)
        result = rt.matrix_api.compare_location_cutover_periods(
            "PRJ-1", "SA", evidence, as_of_date="2026-03-15"
        )
        assert result["passed"] is True and result["cutover_ready"] is False
        # Post-cutoff accepted work and pool GL movement are reversed/excluded from both periods.
        assert result["periods"][1]["accepted_totals"] == [
            {
                "boq_item": "ITEM-SA",
                "boq_item_stage": "STG-SA",
                "project_location": "PLOC-025",
                "uom": "m3",
                "qty": "158.00",
            }
        ]
        assert result["periods"][0]["holdings"]["available_total"] == "3500.00"
        assert result["periods"][1]["holdings"]["available_total"] == "3500.00"
        assert all(
            row["posting_date"] <= "2026-02-28" for row in result["periods"][1]["reference_receipts"]["rows"]
        )

        # A stale current summary omitting the later posted movement is genuine drift.
        env.tables["Contract Held-Fund Pool"]["CHFP-1"] = copy.deepcopy(base_pool)
        stale_evidence = _valid_parity_evidence(rt)
        stale = rt.matrix_api.compare_location_cutover_periods(
            "PRJ-1", "SA", stale_evidence, as_of_date="2026-03-15"
        )
        assert stale["authority_verified"] is True
        assert stale["passed"] is False and stale["cutover_ready"] is False
        assert any(d["field"] == "holdings" for d in stale["differences"])

        # If that movement is posted before the period cutoff while the summary is stale,
        # stored pool drift is still detected rather than masked.
        env.tables["GL Entry"]["GL-POOL-LATE"]["posting_date"] = "2026-02-20"
        drifted_evidence = _valid_parity_evidence(rt)
        drifted = rt.matrix_api.compare_location_cutover_periods(
            "PRJ-1", "SA", drifted_evidence, as_of_date="2026-03-15"
        )
        assert drifted["authority_verified"] is True
        assert drifted["passed"] is False and drifted["cutover_ready"] is False
        assert any(d["field"] == "holdings" for d in drifted["differences"])


def test_parity_historical_holdings_changed_balances_reconcile_independently():
    with _f5_runtime() as rt:
        env = _parity_fixture(rt)
        env.user = "finance@example.test"
        _reset_access(rt)
        # Later posting (P2) and subsequent reservation (P2) change current holdings.
        env.tables["GL Entry"]["GL-POOL-P2-BOOK"] = {
            "name": "GL-POOL-P2-BOOK",
            "voucher_type": "Journal Entry",
            "voucher_no": "JE-POOL-P2-BOOK",
            "is_cancelled": 0,
            "posting_date": "2026-02-10",
            "company": "CO-1",
            "account": "Held Funds - CO-1",
            "project": "PRJ-1",
            "cost_center": "CC-1",
            "debit": 2000.0,
            "credit": 0.0,
        }
        env.tables["Contract Held-Fund Release"]["CHFR-P2-RESERVE"] = {
            "name": "CHFR-P2-RESERVE",
            "pool": "CHFP-1",
            "docstatus": 1,
            "status": "Approved",
            "settlement_state": "Not Settled",
            "reservation_active": 1,
            "reserved_amount": 300.0,
            "settled_amount": 0.0,
            "cash_amount": 0.0,
            "offset_amount": 0.0,
            "posting_date": "2026-02-12",
            "settlement_posting_date": "",
            "commercial_approved_on": "2026-02-11 10:00:00",
            "prepared_on": "2026-02-10 10:00:00",
            "eligibility_date": "2026-02-12",
        }
        env.tables["Contract Held-Fund Pool"]["CHFP-1"].update(
            {
                "booked_withholdings": 7000.0,
                "settled_releases": 1000.0,
                "active_reservations": 800.0,
                "available_amount": 5200.0,
            }
        )
        evidence = _valid_parity_evidence(rt)
        result = rt.matrix_api.compare_location_cutover_periods(
            "PRJ-1", "SA", evidence, as_of_date="2026-03-05"
        )
        assert result["authority_verified"] is True and result["passed"] is True
        p1, p2 = result["periods"]
        assert p1["holdings"]["available_total"] == "3500.00"
        assert p1["holdings"]["booked_total"] == "5000.00"
        assert p1["holdings"]["reservations_total"] == "500.00"
        assert p2["holdings"]["available_total"] == "5200.00"
        assert p2["holdings"]["booked_total"] == "7000.00"
        assert p2["holdings"]["reservations_total"] == "800.00"
        assert p1["holdings"] != p2["holdings"]
        assert all(period["parity_passed"] for period in result["periods"])


def test_parity_holdings_settlement_of_earlier_reservation_reconciles_both_periods():
    with _f5_runtime() as rt:
        env = _parity_fixture(rt)
        env.user = "finance@example.test"
        _reset_access(rt)
        env.tables["Contract Held-Fund Release"]["CHFR-P1-RES-P2-SETTLE"] = {
            "name": "CHFR-P1-RES-P2-SETTLE",
            "pool": "CHFP-1",
            "docstatus": 1,
            "status": "Settled",
            "settlement_state": "Settled",
            "reservation_active": 0,
            "reserved_amount": 400.0,
            "settled_amount": 400.0,
            "cash_amount": 400.0,
            "offset_amount": 0.0,
            "posting_date": "2026-01-25",
            "settlement_posting_date": "2026-02-15",
            "commercial_approved_on": "2026-01-25 10:00:00",
            "prepared_on": "2026-01-24 10:00:00",
            "eligibility_date": "2026-01-25",
        }
        env.tables["GL Entry"]["GL-POOL-P2-SETTLE"] = {
            "name": "GL-POOL-P2-SETTLE",
            "voucher_type": "Journal Entry",
            "voucher_no": "JE-POOL-P2-SETTLE",
            "is_cancelled": 0,
            "posting_date": "2026-02-15",
            "company": "CO-1",
            "account": "Held Funds - CO-1",
            "project": "PRJ-1",
            "cost_center": "CC-1",
            "debit": 0.0,
            "credit": 400.0,
        }
        env.tables["Contract Held-Fund Pool"]["CHFP-1"].update(
            {
                "booked_withholdings": 5000.0,
                "settled_releases": 1400.0,
                "active_reservations": 500.0,
                "available_amount": 3100.0,
            }
        )
        evidence = _valid_parity_evidence(rt)
        result = rt.matrix_api.compare_location_cutover_periods(
            "PRJ-1", "SA", evidence, as_of_date="2026-03-05"
        )
        assert result["authority_verified"] is True and result["passed"] is True
        p1, p2 = result["periods"]
        # At P1 the release was an active reservation; at P2 it was settled.
        assert p1["holdings"]["settled_total"] == "1000.00"
        assert p1["holdings"]["reservations_total"] == "900.00"
        assert p1["holdings"]["available_total"] == "3100.00"
        assert p2["holdings"]["settled_total"] == "1400.00"
        assert p2["holdings"]["reservations_total"] == "500.00"
        assert p2["holdings"]["available_total"] == "3100.00"
        assert all(period["parity_passed"] for period in result["periods"])


def test_parity_holdings_subsequent_reservation_after_periods_is_reversed_out():
    with _f5_runtime() as rt:
        env = _parity_fixture(rt)
        env.user = "finance@example.test"
        _reset_access(rt)
        env.tables["Contract Held-Fund Release"]["CHFR-LATER-RESERVE"] = {
            "name": "CHFR-LATER-RESERVE",
            "pool": "CHFP-1",
            "docstatus": 1,
            "status": "Approved",
            "settlement_state": "Not Settled",
            "reservation_active": 1,
            "reserved_amount": 300.0,
            "settled_amount": 0.0,
            "cash_amount": 0.0,
            "offset_amount": 0.0,
            "posting_date": "2026-03-08",
            "settlement_posting_date": "",
            "commercial_approved_on": "2026-03-07 10:00:00",
            "prepared_on": "2026-03-06 10:00:00",
            "eligibility_date": "2026-03-08",
        }
        env.tables["Contract Held-Fund Pool"]["CHFP-1"].update(
            {
                "booked_withholdings": 5000.0,
                "settled_releases": 1000.0,
                "active_reservations": 800.0,
                "available_amount": 3200.0,
            }
        )
        evidence = _valid_parity_evidence(rt)
        result = rt.matrix_api.compare_location_cutover_periods(
            "PRJ-1", "SA", evidence, as_of_date="2026-03-15"
        )
        assert result["authority_verified"] is True and result["passed"] is True
        assert [period["holdings"]["available_total"] for period in result["periods"]] == [
            "3500.00",
            "3500.00",
        ]
        assert [period["holdings"]["reservations_total"] for period in result["periods"]] == [
            "500.00",
            "500.00",
        ]


def test_parity_holdings_corrupt_or_ambiguous_current_and_historical_inputs_block():
    with _f5_runtime() as rt:
        env = _parity_fixture(rt)
        env.user = "finance@example.test"
        _reset_access(rt)
        valid_evidence = _valid_parity_evidence(rt)
        base_tables = copy.deepcopy(env.tables)

        def reset():
            env.tables = copy.deepcopy(base_tables)

        def must_block(needle=None):
            result = rt.matrix_api.compare_location_cutover_periods(
                "PRJ-1", "SA", valid_evidence, as_of_date="2026-03-05"
            )
            assert result["authority_verified"] is False
            assert result["verification_status"] == "blocked"
            assert result["passed"] is False and result["cutover_ready"] is False
            assert result["blockers"]
            if needle:
                assert any(needle in reason.lower() for reason in result["blockers"]), result["blockers"]
            return result

        # Missing historical GL posting date, voucher identity or negative amount.
        env.tables["GL Entry"]["GL-POOL-BOOK"]["posting_date"] = ""
        must_block("posting date")
        reset()
        env.tables["GL Entry"]["GL-POOL-BOOK"]["voucher_no"] = ""
        must_block("voucher")
        reset()
        env.tables["GL Entry"]["GL-POOL-BOOK"]["debit"] = -1.0
        must_block("invalid")
        reset()

        # Settled release missing settlement date, approval date or amount.
        env.tables["Contract Held-Fund Release"]["CHFR-1"]["settlement_posting_date"] = ""
        must_block("settlement posting date")
        reset()
        env.tables["Contract Held-Fund Release"]["CHFR-1"]["commercial_approved_on"] = ""
        must_block("approval date")
        reset()
        env.tables["Contract Held-Fund Release"]["CHFR-1"]["settled_amount"] = 0.0
        must_block("ambiguous")
        reset()

        # Active reservation inconsistent state or missing approval date.
        env.tables["Contract Held-Fund Release"]["CHFR-2"]["reservation_active"] = 0
        must_block("active reservation")
        reset()
        env.tables["Contract Held-Fund Release"]["CHFR-2"]["commercial_approved_on"] = ""
        must_block("approval date")
        reset()

        # Reversed release history is ambiguous for historical replay.
        env.tables["Contract Held-Fund Release"]["CHFR-1"]["settlement_state"] = "Reversed"
        env.tables["Contract Held-Fund Release"]["CHFR-1"]["reservation_active"] = 1
        must_block("ambiguous settlement history")
        reset()

        # Corrupt current stored opening summary (internally reconciling but not GL).
        env.tables["Contract Held-Fund Pool"]["CHFP-1"].update(
            {
                "opening_booked_balance": 100.0,
                "booked_withholdings": 4900.0,
                "available_amount": 3500.0,
            }
        )
        must_block("opening balance")
        reset()

        # Corrupt historical GL settlement date that disagrees with the dated
        # release settlement (both sides must not agree on a fabricated period).
        env.tables["GL Entry"]["GL-POOL-SETTLE"]["posting_date"] = "2026-02-20"
        must_block("do not reconcile")
        reset()
        env.tables["Contract Held-Fund Release"]["CHFR-1"]["settlement_posting_date"] = "2026-02-20"
        must_block("do not reconcile")
        reset()

        # Corrupt current summary internal arithmetic still blocks.
        env.tables["Contract Held-Fund Pool"]["CHFP-1"]["available_amount"] = 9999.0
        must_block("pool")


def test_parity_missing_independent_authority_blocks_or_unverifies():
    with _f5_runtime() as rt:
        env = _parity_fixture(rt)
        env.user = "finance@example.test"
        _reset_access(rt)
        valid_evidence = _valid_parity_evidence(rt)
        base_tables = copy.deepcopy(env.tables)

        def reset():
            env.tables = copy.deepcopy(base_tables)

        def blocked_result():
            result = rt.matrix_api.compare_location_cutover_periods(
                "PRJ-1", "SA", valid_evidence, as_of_date="2026-03-05"
            )
            assert result["authority_verified"] is False
            assert result["verification_status"] == "blocked"
            assert result["passed"] is False and result["cutover_ready"] is False
            assert result["blockers"]
            return result

        # Missing approved IPC authority.
        saved_ipc = env.tables["IPC Calculation"].pop("IPC-001")
        blocked_result()
        env.tables["IPC Calculation"]["IPC-001"] = saved_ipc
        reset()

        # Missing independent Sales Invoice IPC Summary evidence.
        saved_summary = env.tables["Sales Invoice IPC Summary"].pop("SUMMARY-INV-001")
        blocked_result()
        env.tables["Sales Invoice IPC Summary"]["SUMMARY-INV-001"] = saved_summary
        reset()

        # Missing actually posted GL entries for the invoice.
        saved_gl_ar = env.tables["GL Entry"].pop("GL-INV-001-AR")
        saved_gl_rev = env.tables["GL Entry"].pop("GL-INV-001-REV")
        blocked_result()
        env.tables["GL Entry"]["GL-INV-001-AR"] = saved_gl_ar
        env.tables["GL Entry"]["GL-INV-001-REV"] = saved_gl_rev
        reset()

        # Missing independent held-fund GL movement evidence.
        saved_pool_gl = env.tables["GL Entry"].pop("GL-POOL-BOOK")
        env.tables["GL Entry"].pop("GL-POOL-SETTLE")
        blocked_result()
        env.tables["GL Entry"]["GL-POOL-BOOK"] = saved_pool_gl
        reset()

        # Missing stored pool authority.
        saved_pool = env.tables["Contract Held-Fund Pool"].pop("CHFP-1")
        blocked_result()
        env.tables["Contract Held-Fund Pool"]["CHFP-1"] = saved_pool
        reset()

        # Missing submitted Payment Entry receipt when AR is settled.
        saved_pe = env.tables["Payment Entry"].pop("PE-INV-001")
        blocked_result()
        env.tables["Payment Entry"]["PE-INV-001"] = saved_pe
        reset()

        # Missing approved snapshot hash.
        env.tables["IPC Calculation"]["IPC-001"]["approved_snapshot_sha256"] = ""
        blocked_result()
        reset()


def test_parity_copied_and_resealed_packs_rejected():
    with _f5_runtime() as rt:
        env = _parity_fixture(rt)
        env.user = "finance@example.test"
        _reset_access(rt)
        valid_evidence = _valid_parity_evidence(rt)
        seal = rt.cutover.seal_evidence_pack

        def expect_fail(mutator):
            evidence = copy.deepcopy(valid_evidence)
            mutator(evidence)
            with pytest.raises(rt.frappe.ValidationError):
                rt.matrix_api.compare_location_cutover_periods(
                    "PRJ-1", "SA", evidence, as_of_date="2026-03-05"
                )

        def copy_pack(source_period, side):
            copied = copy.deepcopy(valid_evidence["periods"][source_period][side])
            copied["evidence_id"] = f"COPIED-{source_period}-{side}"
            return seal(copied)

        expect_fail(lambda e: e["periods"][0].__setitem__("reference", copy_pack(0, "authoritative")))
        expect_fail(lambda e: e["periods"][0].__setitem__("authoritative", copy_pack(0, "reference")))
        expect_fail(lambda e: e["periods"][1].__setitem__("reference", copy_pack(0, "reference")))
        # Duplicate evidence_id across periods.
        expect_fail(
            lambda e: e["periods"][1]["reference"].__setitem__(
                "evidence_id", e["periods"][0]["reference"]["evidence_id"]
            )
        )

        # Resealed pack with rewritten register amounts cannot override stored data.
        def resealed_register(e):
            pack = copy.deepcopy(e["periods"][0]["authoritative"])
            pack["register"]["rows"][0]["approved_net_payable"] = "1.00"
            e["periods"][0]["authoritative"] = seal(pack)

        expect_fail(resealed_register)


def _load_schema_fields():
    schemas = {}
    standard = {
        "name",
        "parent",
        "parenttype",
        "parentfield",
        "idx",
        "creation",
        "modified",
        "owner",
        "modified_by",
        "docstatus",
        "doctype",
        "_user_tags",
        "_comments",
        "_assign",
        "_liked_by",
    }
    roots = [
        ROOT / "construction/construction/doctype",
        ROOT.parent / "erpnext" / "erpnext" / "accounts" / "doctype",
        ROOT.parent / "erpnext" / "erpnext" / "projects" / "doctype",
        ROOT.parent / "frappe" / "frappe" / "core" / "doctype",
    ]
    for base in roots:
        if not base.exists():
            continue
        for path in base.glob("*/*.json"):
            try:
                data = json.loads(path.read_text())
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            name = data.get("name")
            if not name:
                continue
            fields = {row.get("fieldname") for row in data.get("fields", []) if row.get("fieldname")}
            schemas[name] = fields | standard
    install_source = (ROOT / "construction/install.py").read_text()
    custom_fields = {
        "Sales Invoice": {
            "is_ipc_invoice",
            "sb_ipc_summary",
            "ipc_summary",
            "ipc_cancellation_reason",
            "active_ipc_lock",
        },
    }
    for doctype, fieldnames in custom_fields.items():
        for fieldname in fieldnames:
            assert fieldname in install_source, fieldname
        schemas.setdefault(doctype, set()).update(fieldnames)
    return schemas


def test_reporting_export_sql_projections_match_real_schema():
    schemas = _load_schema_fields()
    assert {"Progress Measurement", "Progress Measurement Line", "BOQ Item", "BOQ Item Stage"} <= set(schemas)
    matrix_source = (ROOT / "construction/services/location_matrix.py").read_text()
    import re as _re

    for doctype, alias in (
        ("Progress Measurement Line", "line"),
        ("Progress Measurement", "pm"),
    ):
        referenced = set(_re.findall(rf"\b{alias}\.([a-z_][a-z0-9_]*)", matrix_source))
        referenced -= {"get", "update", "strip", "items", "values", "keys", "append", "pop"}
        assert referenced <= schemas[doctype], (doctype, sorted(referenced - schemas[doctype]))
    with _f5_runtime() as rt:
        env = _parity_fixture(rt)
        env.user = "finance@example.test"
        _reset_access(rt)
        orig_get_all = rt.frappe.get_all
        orig_get_value = rt.frappe.db.get_value
        checked = {"get_all": 0, "get_value": 0}

        def check_fields(doctype, fields, kind):
            if not fields:
                return
            names = [part.strip() for part in fields.split(",")] if isinstance(fields, str) else list(fields)
            expected = schemas.get(doctype)
            if expected is None:
                raise AssertionError(f"No schema loaded for {doctype}")
            unknown = [name for name in names if name and name != "*" and name not in expected]
            assert not unknown, (kind, doctype, unknown)

        def wrapped_get_all(doctype, filters=None, fields=None, **kwargs):
            checked["get_all"] += 1
            check_fields(doctype, fields, "get_all")
            return orig_get_all(doctype, filters=filters, fields=fields, **kwargs)

        def wrapped_get_value(doctype, name, fields="name", as_dict=False, **kwargs):
            checked["get_value"] += 1
            if isinstance(fields, list | tuple):
                check_fields(doctype, fields, "get_value")
            elif isinstance(fields, str):
                check_fields(doctype, [fields], "get_value")
            return orig_get_value(doctype, name, fields=fields, as_dict=as_dict, **kwargs)

        orig_get_list = rt.frappe.get_list

        def wrapped_get_list(doctype, filters=None, fields=None, **kwargs):
            checked["get_all"] += 1
            check_fields(doctype, fields, "get_list")
            return orig_get_list(doctype, filters=filters, fields=fields, **kwargs)

        rt.frappe.get_all = wrapped_get_all
        rt.frappe.get_list = wrapped_get_list
        rt.frappe.db.get_value = wrapped_get_value
        # Verify the fixture's own child/header projections against real schema JSON too.
        for doctype, table in env.tables.items():
            if doctype in {
                "IPC Calculation Item",
                "IPC Financial Summary",
                "IPC Measurement Snapshot",
                "Sales Invoice IPC Summary",
                "Payment Entry",
                "Payment Entry Reference",
                "Payment Entry Deduction",
                "Contract Held-Fund Pool",
                "Contract Held-Fund Release",
                "GL Entry",
            }:
                assert doctype in schemas, doctype
                for row in table.values():
                    unknown = set(row) - schemas[doctype]
                    assert not unknown, (doctype, sorted(unknown))
        try:
            rt.matrix_api.get_location_progress_report("PRJ-1", boq_header="SA")
            rt.matrix_api.get_location_matrix("PRJ-1", "SA", "ITEM-SA", measurement_date="2026-03-01")
            rt.matrix_api.get_location_quantity_audit("PRJ-1", "SA", as_of_date="2026-03-05")
            rt.matrix_api.get_location_cutover_inventory("PRJ-1", "SA", as_of_date="2026-03-05")
            rt.matrix_api.get_location_legacy_precision_audit("PRJ-1", "SA", as_of_date="2026-03-05")
            rt.matrix_api.export_location_progress_report("PRJ-1", boq_header="SA")
            evidence = _valid_parity_evidence(rt)
            rt.matrix_api.compare_location_cutover_periods("PRJ-1", "SA", evidence, as_of_date="2026-03-05")
            rt.matrix_api.run_location_cutover_dry_run("PRJ-1", "SA", as_of_date="2026-03-05")
            _three_b_fixture(rt)
            for doctype, table in env.tables.items():
                if doctype in {
                    "IPC Calculation Item",
                    "IPC Financial Summary",
                    "IPC Measurement Snapshot",
                    "Sales Invoice IPC Summary",
                    "Payment Entry",
                    "Payment Entry Reference",
                    "Payment Entry Deduction",
                    "Contract Held-Fund Pool",
                    "Contract Held-Fund Release",
                    "GL Entry",
                }:
                    assert doctype in schemas, doctype
                    for row in table.values():
                        unknown = set(row) - schemas[doctype]
                        assert not unknown, (doctype, sorted(unknown))
            proof = rt.matrix_api.verify_location_cutover_three_b_proof(
                "PRJ-3B", "H3B", as_of_date="2026-04-05"
            )
            assert proof["verified"] is True
        finally:
            rt.frappe.get_all = orig_get_all
            rt.frappe.get_list = orig_get_list
            rt.frappe.db.get_value = orig_get_value
        assert checked["get_all"] > 10 and checked["get_value"] > 5


def test_access_failure_paths_fail_closed_not_unrestricted():
    with _f5_runtime() as rt:
        env = _parity_fixture(rt)
        env.user = "qs@example.test"
        _reset_access(rt)
        # Scope/location access failure must not drop restricted headers or become unrestricted.
        original_resolve = rt.access.resolve_location_access
        rt.access.resolve_location_access = lambda *a, **k: (_ for _ in ()).throw(
            RuntimeError("scope backend failed")
        )
        try:
            with pytest.raises(RuntimeError):
                rt.matrix.export_scope_fingerprint("PRJ-1", "SA", "qs@example.test")
            with pytest.raises(RuntimeError):
                rt.matrix_api.get_location_progress_report("PRJ-1")
        finally:
            rt.access.resolve_location_access = original_resolve

        # EBS visibility failure must propagate rather than become unrestricted.
        original_nodes = rt.matrix._get_allowed_execution_nodes_for_user
        rt.matrix._get_allowed_execution_nodes_for_user = lambda *a, **k: (_ for _ in ()).throw(
            RuntimeError("EBS backend failed")
        )
        try:
            with pytest.raises(RuntimeError):
                rt.matrix.export_scope_fingerprint("PRJ-1", "SA", "qs@example.test")
        finally:
            rt.matrix._get_allowed_execution_nodes_for_user = original_nodes

        # Scope Context lookup failure must propagate from the scope snapshot.
        scope_api = sys.modules["construction.api.scope_context_api"]
        original_scope_ctx = scope_api.get_user_scope_context
        scope_api.get_user_scope_context = lambda *a, **k: (_ for _ in ()).throw(
            RuntimeError("scope context backend failed")
        )
        try:
            with pytest.raises(RuntimeError):
                rt.matrix.export_scope_fingerprint("PRJ-1", "SA", "qs@example.test")
        finally:
            scope_api.get_user_scope_context = original_scope_ctx

        # Scope Context decision failure propagates from report/export.
        boq_perm = sys.modules["construction.overrides.boq_permissions"]
        original_scope_allow = boq_perm.scope_allows_project
        boq_perm.scope_allows_project = lambda *a, **k: (_ for _ in ()).throw(
            RuntimeError("scope decision failed")
        )
        try:
            with pytest.raises(RuntimeError):
                rt.matrix_api.get_location_progress_report("PRJ-1")
        finally:
            boq_perm.scope_allows_project = original_scope_allow

        # Audit/cutover EBS helper failures fail closed too (never unrestricted).
        pm_mod = sys.modules["construction.services.progress_measurement"]
        original_allowed = pm_mod._get_allowed_execution_nodes_for_user
        pm_mod._get_allowed_execution_nodes_for_user = lambda *a, **k: (_ for _ in ()).throw(
            RuntimeError("EBS user permission backend failed")
        )
        try:
            env.user = "finance@example.test"
            _reset_access(rt)
            with pytest.raises(RuntimeError):
                rt.matrix_api.get_location_quantity_audit("PRJ-1", "SA")
            with pytest.raises(RuntimeError):
                rt.matrix_api.get_location_cutover_inventory("PRJ-1", "SA")
        finally:
            pm_mod._get_allowed_execution_nodes_for_user = original_allowed


def test_f5_hook_localization_and_js_ui_wiring_contract():
    hooks = (ROOT / "construction/hooks.py").read_text()
    permissions = (ROOT / "construction/overrides/file_permissions.py").read_text()
    download = (ROOT / "construction/overrides/file_download.py").read_text()
    list_js = (ROOT / "construction/public/js/project_location_list.js").read_text()
    report_js = (ROOT / "construction/public/js/location_progress_report.js").read_text()
    api_source = (ROOT / "construction/api/location_matrix_api.py").read_text()
    po = (ROOT / "construction/locale/ar.po").read_text()
    assert "location_progress_report.js?v=2" in hooks
    assert "is_location_export" in permissions
    assert "is_location_export" in download
    assert "Location Progress Report" in list_js
    assert "Location Quantity Audit" in list_js
    assert "Legacy Location Cutover Dry Run" in list_js
    assert "get_location_progress_report" in api_source
    assert "export_location_progress_report" in api_source
    assert "run_location_cutover_dry_run" in api_source
    assert "get_location_quantity_audit" in api_source
    for message in (
        "Location Progress Report",
        "Location Quantity Audit",
        "Legacy Location Cutover Dry Run",
        "Visible subtotal",
        "Export refused.",
        "Read Only",
    ):
        assert f'msgid "{message}"' in po, message
    assert "openReportDialog" in report_js
    assert "openCutoverDialog" in report_js
    assert "renderReport" in report_js
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    assert "test_fd21_f5_ui.js" in ci
