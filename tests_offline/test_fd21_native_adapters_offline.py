"""FD-21 F2 native adapter boundary tests (offline).

The F2 acceptance suite replaces ``quantity_revisions`` and
``stage_plan_revisions`` with recording collaborators. These cases load the
real production modules and execute the new adapter function bodies against a
minimal framework boundary so schema/signature drift, statuses, disabled-switch
behaviour and native authorization are exercised without a site.
"""

from __future__ import annotations

import contextlib
import importlib.util
import inspect
import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RULES_PATH = ROOT / "construction/services/location_plan_rules.py"
QTY_PATH = ROOT / "construction/services/quantity_revisions.py"
STAGE_PATH = ROOT / "construction/services/stage_plan_revisions.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class _Row(dict):
    def __getattr__(self, key):
        try:
            return self[key]
        except KeyError as exc:
            raise AttributeError(key) from exc


class _FakeDoc:
    def __init__(self, env, payload):
        self.env = env
        self.payload = dict(payload)
        self.name = None

    def insert(self, **kwargs):
        self.env.seq += 1
        self.name = f"SPR-{self.env.seq:05d}"
        self.payload["name"] = self.name
        self.env.stage_revisions[self.name] = self.payload
        self.env.stage_drafts[self.name] = {
            **self.payload,
            "lines": [dict(row) for row in self.payload.get("lines") or []],
        }
        return self


class AdapterEnv:
    def __init__(self):
        self.user = "pm@example.test"
        self.roles_by_user = {"pm@example.test": ["Project Manager"], "site@example.test": ["Site Engineer"]}
        self.flags = {"enable_stage_plan_revisions": True}
        self.header = {
            "name": "SA",
            "project": "PRJ-1",
            "status": "Locked",
            "contract_mode": "Private Fixed BOQ",
        }
        self.item = {
            "name": "ITEM-1",
            "boq_header": "SA",
            "structure": "STR-1",
            "current_revised_qty": 10080.0,
            "quantity": 10080.0,
            "current_revised_unit_price": 1300.0,
            "contract_unit_price": 1300.0,
        }
        self.quantity_revisions = {}
        self.stage_revisions = {}
        self.stage_drafts = {}
        self.create_calls = []
        self.approve_calls = []
        self.lock_calls = []
        self.apply_calls = []
        self.locked_sql = []
        self.seq = 0
        self.authority_denied = False
        self.apply_stage_denied = False
        self.has_permission_allowed = True
        self.scope = None
        self.scope_enabled = 0

    def sql(self, query, values=(), as_dict=False, **kwargs):
        q = " ".join(str(query).split())
        self.locked_sql.append(q)
        if "FROM `tabBOQ Item`" in q:
            if values and values[0] in (self.item["name"], "ITEM-1"):
                return [_Row(self.item)]
            return []
        if "FROM `tabBOQ Header`" in q:
            if values and values[0] == self.header["name"]:
                return [_Row(self.header)]
            return []
        raise AssertionError(f"unhandled adapter SQL: {q}")

    def get_doc(self, arg, name=None, **kwargs):
        if isinstance(arg, dict):
            return _FakeDoc(self, arg)
        raise AssertionError(f"unexpected get_doc: {arg} {name}")


@contextlib.contextmanager
def _adapter_context():
    env = AdapterEnv()
    frappe = types.ModuleType("frappe")

    class ValidationError(Exception):
        pass

    class PermissionError(Exception):
        pass

    class DoesNotExistError(Exception):
        pass

    frappe.ValidationError = ValidationError
    frappe.PermissionError = PermissionError
    frappe.DoesNotExistError = DoesNotExistError
    frappe.session = types.SimpleNamespace(user=env.user)
    frappe.local = types.SimpleNamespace()
    frappe.flags = types.SimpleNamespace()
    frappe._ = lambda message: message
    frappe.throw = lambda message, exc=None: (_ for _ in ()).throw((exc or ValidationError)(message))
    frappe.log_error = lambda *a, **k: None
    frappe.generate_hash = lambda length=8: "0" * length
    frappe.get_roles = lambda user=None: list(env.roles_by_user.get(user or frappe.session.user, []))
    frappe.has_permission = lambda *a, **k: env.has_permission_allowed
    frappe.get_doc = env.get_doc
    frappe.get_all = lambda *a, **k: []
    frappe.utils = types.SimpleNamespace(
        nowdate=lambda: "2026-12-14",
        now=lambda: "2026-12-14 09:00:00",
        now_datetime=lambda: "2026-12-14 09:00:00",
        cint=lambda value: int(value or 0),
        flt=lambda value, precision=None: float(value or 0),
        get_datetime=lambda value: value,
        getdate=lambda value: value,
    )

    class DB:
        def __init__(self):
            self.db_type = "mariadb"

        def sql(self, query, values=(), as_dict=False, **kwargs):
            return env.sql(query, values, as_dict=as_dict)

        def get_value(self, doctype, name, fields="name", as_dict=False, **kwargs):
            if doctype == "BOQ Header":
                row = env.header
            elif doctype == "BOQ Item":
                row = env.item
            else:
                return None
            if isinstance(fields, list | tuple):
                payload = _Row({field: row.get(field) for field in fields})
                return payload if as_dict else [row.get(field) for field in fields]
            return _Row({fields: row.get(fields)}) if as_dict else row.get(fields)

        def get_single_value(self, doctype, field):
            if field == "enable_scope_context":
                return env.scope_enabled
            return env.flags.get(field, 0)

        def set_value(self, *a, **k):
            return None

        def has_column(self, *a, **k):
            return False

    frappe.db = DB()

    def current_boq_sql(query, values, **kwargs):
        return env.sql(query, values, **kwargs)

    def lock_boq_item_header(boq_item):
        env.lock_calls.append(boq_item)
        return env.header["name"]

    def lock_boq_header(boq_header):
        env.lock_calls.append(boq_header)
        return dict(env.header)

    def is_enabled(flag_name):
        return bool(env.flags.get(flag_name, False))

    # Package/module stubs needed by both real modules.
    def mod(name, **attrs):
        module = types.ModuleType(name)
        module.__path__ = []
        for key, value in attrs.items():
            setattr(module, key, value)
        sys.modules[name] = module
        return module

    construction = mod("construction")
    services = mod("construction.services")
    construction.services = services
    api = mod("construction.api")
    construction.api = api
    scope_api = mod(
        "construction.api.scope_context_api",
        get_user_scope_context=lambda user=None: env.scope,
    )
    api.scope_context_api = scope_api

    boq_operational = mod(
        "construction.services.boq_operational",
        TOLERANCE=0.001,
        recompute_item_stage_reconciliation=lambda *a, **k: {"status": "Balanced"},
        resolve_item_stage_reconciliation=lambda *a, **k: {"target_qty": 10080.0},
        _acquire_stage_distribution_lock=lambda *a, **k: None,
    )
    boq_pricing = mod("construction.services.boq_pricing", positive_factor=lambda value: float(value or 1))
    boq_transactions = mod(
        "construction.services.boq_transactions",
        current_boq_sql=current_boq_sql,
        lock_boq_header=lock_boq_header,
        lock_boq_item_header=lock_boq_item_header,
        read_boq_totals=lambda *a, **k: {},
        rebuild_boq_structure_tree_locked=lambda *a, **k: None,
    )
    boq_valuation = mod(
        "construction.services.boq_valuation",
        RATE_BASIS_UNCHANGED="Contract Rate Unchanged",
        RATE_BASIS_WHOLE="Whole Quantity (Retroactive)",
        compute_revision_valuation=lambda **kwargs: {
            "previous_value": 0.0,
            "revised_value": 0.0,
            "delta_value": 0.0,
            "bands_json": "[]",
            "financial_rule_version": "test",
        },
        item_revised_value_sql=lambda alias="": "0",
        parse_bands=lambda *a, **k: [],
    )
    feature_flags = mod("construction.services.feature_flags", is_enabled=is_enabled)
    execution_mapping = mod("construction.services.execution_mapping")
    execution_tree_access = mod(
        "construction.services.execution_tree_access",
        AccessDenied=type("AccessDenied", (Exception,), {}),
        UnsupportedProfile=type("UnsupportedProfile", (Exception,), {}),
        IntegrityFailure=type("IntegrityFailure", (Exception,), {}),
        authorize=lambda project, ptype: None,
    )
    execution_tree_rules = mod(
        "construction.services.execution_tree_rules",
        RuleViolation=type("RuleViolation", (Exception,), {}),
        validate_eligible_execution_leaf=lambda *a, **k: None,
        index_nodes_by_name=lambda rows: {row.get("name"): row for row in rows},
    )

    # Load the real rules module into its canonical import name so both real
    # adapter function bodies import it cleanly.
    rules = _load_module("construction.services.location_plan_rules", RULES_PATH)
    sys.modules["construction.services.location_plan_rules"] = rules
    services.location_plan_rules = rules

    names_to_restore = {}
    for name in (
        "frappe",
        "frappe.utils",
        "construction",
        "construction.services",
        "construction.api",
        "construction.api.scope_context_api",
        "construction.services.boq_operational",
        "construction.services.boq_pricing",
        "construction.services.boq_transactions",
        "construction.services.boq_valuation",
        "construction.services.feature_flags",
        "construction.services.execution_mapping",
        "construction.services.execution_tree_access",
        "construction.services.execution_tree_rules",
        "construction.services.location_plan_rules",
    ):
        names_to_restore[name] = sys.modules.get(name)
    # Re-register after capturing old state.
    sys.modules.update(
        {
            "frappe": frappe,
            "frappe.utils": frappe.utils,
            "construction": construction,
            "construction.services": services,
            "construction.api": api,
            "construction.api.scope_context_api": scope_api,
            "construction.services.boq_operational": boq_operational,
            "construction.services.boq_pricing": boq_pricing,
            "construction.services.boq_transactions": boq_transactions,
            "construction.services.boq_valuation": boq_valuation,
            "construction.services.feature_flags": feature_flags,
            "construction.services.execution_mapping": execution_mapping,
            "construction.services.execution_tree_access": execution_tree_access,
            "construction.services.execution_tree_rules": execution_tree_rules,
            "construction.services.location_plan_rules": rules,
        }
    )
    qty = _load_module("fd21_real_quantity_revisions", QTY_PATH)
    stage = _load_module("fd21_real_stage_plan_revisions", STAGE_PATH)
    try:
        yield env, qty, stage, frappe
    finally:
        for name, previous in names_to_restore.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous


def _wire_quantity_fakes(env, qty, frappe):
    create_sig = inspect.signature(qty.create_quantity_revision)
    approve_sig = inspect.signature(qty.approve_quantity_revision)

    def create_quantity_revision(**kwargs):
        create_sig.bind(**kwargs)
        env.create_calls.append(dict(kwargs))
        env.seq += 1
        name = f"REV-{env.seq:05d}"
        env.quantity_revisions[name] = dict(kwargs, name=name)
        return types.SimpleNamespace(name=name)

    def approve_quantity_revision(revision_name):
        approve_sig.bind(revision_name)
        env.approve_calls.append(revision_name)
        if env.authority_denied:
            raise frappe.PermissionError("You cannot approve BOQ revisions.")
        env.quantity_revisions[revision_name]["status"] = "Approved"
        return {"success": True, "revision": revision_name}

    qty.create_quantity_revision = create_quantity_revision
    qty.approve_quantity_revision = approve_quantity_revision


def _wire_stage_fake(env, stage, frappe):
    apply_sig = inspect.signature(stage.apply_stage_plan_revision)

    def apply_stage_plan_revision(name):
        apply_sig.bind(name)
        env.apply_calls.append(name)
        if env.apply_stage_denied:
            raise frappe.PermissionError("Only Project Manager, Construction Owner, or System Manager")
        env.stage_revisions[name]["status"] = "Applied"
        return {
            "stage_plan_revision": name,
            "proposed_allocated_qty": env.stage_revisions[name].get("target_total_qty"),
        }

    stage.apply_stage_plan_revision = apply_stage_plan_revision


def test_quantity_adapter_real_body_signature_status_and_native_approval():
    with _adapter_context() as (env, qty, _stage, _frappe):
        _wire_quantity_fakes(env, qty, _frappe)
        result = qty.apply_contract_scope_quantity_change(
            boq_item="ITEM-1",
            delta_qty="15.00",
            effective_date="2026-12-14",
            reason="Signed scope change",
            exception_name="LUE-1",
        )
        assert result["revision"] == "REV-00001"
        assert result["previous_qty"] == 10080.0
        assert result["revised_qty"] == 10095.0
        assert env.lock_calls == ["ITEM-1"]
        call = env.create_calls[0]
        assert call["status"] == "Draft"
        assert call["revision_source_type"] == "Standalone Correction"
        assert call["effective_date"] == "2026-12-14"
        assert call["previous_qty"] == 10080.0
        assert call["revised_qty"] == 10095.0
        assert env.approve_calls == ["REV-00001"]
        assert env.quantity_revisions["REV-00001"]["status"] == "Approved"
        # Schema fields consumed by the adapter actually exist on the DocType.
        schema = json.loads(
            (
                ROOT / "construction/construction/doctype/boq_quantity_revision/boq_quantity_revision.json"
            ).read_text()
        )
        fields = {field["fieldname"] for field in schema["fields"]}
        for field in (
            "boq_item",
            "previous_qty",
            "revised_qty",
            "status",
            "revision_source_type",
            "effective_date",
            "reason",
        ):
            assert field in fields


def test_quantity_adapter_disabled_switch_negative_and_locked_header():
    with _adapter_context() as (env, qty, _stage, _frappe):
        _wire_quantity_fakes(env, qty, _frappe)
        env.flags["enable_stage_plan_revisions"] = False
        with pytest.raises(_frappe.ValidationError, match="enabled"):
            qty.apply_contract_scope_quantity_change(
                boq_item="ITEM-1", delta_qty="15", effective_date="2026-12-14", reason="r", exception_name="L"
            )
        assert not env.create_calls and not env.approve_calls
        env.flags["enable_stage_plan_revisions"] = True
        env.item["current_revised_qty"] = 5.0
        with pytest.raises(_frappe.ValidationError, match="negative"):
            qty.apply_contract_scope_quantity_change(
                boq_item="ITEM-1",
                delta_qty="-10",
                effective_date="2026-12-14",
                reason="r",
                exception_name="L",
            )
        assert not env.create_calls
        env.item["current_revised_qty"] = 10080.0
        env.header["status"] = "Draft"
        with pytest.raises(_frappe.ValidationError, match="Locked BOQ Header"):
            qty.apply_contract_scope_quantity_change(
                boq_item="ITEM-1", delta_qty="10", effective_date="2026-12-14", reason="r", exception_name="L"
            )
        assert not env.create_calls


def test_quantity_adapter_propagates_native_authorization_failure():
    with _adapter_context() as (env, qty, _stage, _frappe):
        _wire_quantity_fakes(env, qty, _frappe)
        env.authority_denied = True
        with pytest.raises(_frappe.PermissionError, match="cannot approve"):
            qty.apply_contract_scope_quantity_change(
                boq_item="ITEM-1", delta_qty="15", effective_date="2026-12-14", reason="r", exception_name="L"
            )
        # The adapter created only a Draft and never bypassed the native approve.
        assert env.create_calls[0]["status"] == "Draft"
        assert env.quantity_revisions["REV-00001"]["status"] == "Draft"


def test_stage_adapter_real_body_builds_active_lines_and_calls_native_apply():
    with _adapter_context() as (env, _qty, stage, _frappe):
        _wire_stage_fake(env, stage, _frappe)
        stage_rows = [
            {
                "name": "STG-1",
                "stage_code": "F",
                "stage_name": "Found",
                "planned_qty": 100.0,
                "execution_node": None,
                "stage_plan_status": "Active",
            },
            {
                "name": "STG-2",
                "stage_code": "C",
                "stage_name": "Cols",
                "planned_qty": 40.0,
                "execution_node": "NODE-1",
                "stage_plan_status": "Active",
            },
            {
                "name": "STG-3",
                "stage_code": "OM",
                "stage_name": "Old",
                "planned_qty": 60.0,
                "execution_node": None,
                "stage_plan_status": "Omitted / Closed",
            },
        ]
        result = stage.apply_contract_scope_stage_adjustment(
            boq_item="ITEM-1",
            boq_item_stage="STG-2",
            delta_qty="15",
            effective_date="2026-12-14",
            reason="Signed scope change",
            exception_name="LUE-1",
            stage_rows=stage_rows,
            item_target_qty=10085.0,
            stage_planned_qty=40.0,
        )
        assert result["stage_plan_revision"] == "SPR-00001"
        assert env.apply_calls == ["SPR-00001"]
        payload = env.stage_drafts["SPR-00001"]
        assert payload["status"] == "Draft"
        assert env.stage_revisions["SPR-00001"]["status"] == "Applied"
        assert payload["project"] == "PRJ-1"
        assert payload["boq_header"] == "SA"
        assert payload["plan_effective_date"] == "2026-12-14"
        assert payload["target_total_qty"] == 10085.0
        assert payload["reason"] == "Signed scope change"
        lines = payload["lines"]
        assert [row["boq_item_stage"] for row in lines] == ["STG-1", "STG-2"]
        target = next(row for row in lines if row["boq_item_stage"] == "STG-2")
        assert target["action"] == "Adjust Qty" and target["new_planned_qty"] == 55.0
        assert target["previous_planned_qty"] == 40.0
        # Payload keys exist on the real Stage Plan Revision/Line schemas.
        schema = json.loads(
            (
                ROOT / "construction/construction/doctype/stage_plan_revision/stage_plan_revision.json"
            ).read_text()
        )
        parent_fields = {field["fieldname"] for field in schema["fields"]}
        for field in (
            "project",
            "boq_header",
            "boq_item",
            "plan_effective_date",
            "target_total_qty",
            "reason",
            "status",
            "lines",
        ):
            assert field in parent_fields
        line_schema = json.loads(
            (
                ROOT
                / "construction/construction/doctype/stage_plan_revision_line/stage_plan_revision_line.json"
            ).read_text()
        )
        line_fields = {field["fieldname"] for field in line_schema["fields"]}
        for field in (
            "action",
            "boq_item_stage",
            "stage_code",
            "stage_name",
            "previous_execution_node",
            "execution_node",
            "previous_planned_qty",
            "new_planned_qty",
        ):
            assert field in line_fields


def test_stage_adapter_disabled_switch_and_native_authority():
    with _adapter_context() as (env, _qty, stage, _frappe):
        _wire_stage_fake(env, stage, _frappe)
        env.flags["enable_stage_plan_revisions"] = False
        with pytest.raises(_frappe.ValidationError, match="disabled"):
            stage.apply_contract_scope_stage_adjustment(
                boq_item="ITEM-1",
                boq_item_stage="STG-2",
                delta_qty="15",
                effective_date="2026-12-14",
                reason="r",
                exception_name="L",
                stage_rows=[{"name": "STG-2", "planned_qty": 40.0, "stage_plan_status": "Active"}],
                item_target_qty=10085.0,
            )
        assert not env.stage_revisions and not env.apply_calls
        # Real native stage authority: disabled, unlocked, non-planner, planner.
        with pytest.raises(_frappe.ValidationError, match="disabled"):
            stage.enforce_stage_plan_authority("SA", "PRJ-1")
        env.flags["enable_stage_plan_revisions"] = True
        env.header["status"] = "Draft"
        with pytest.raises(_frappe.ValidationError, match="Locked BOQ Header"):
            stage.enforce_stage_plan_authority("SA", "PRJ-1")
        env.header["status"] = "Locked"
        env.user = "site@example.test"
        _frappe.session.user = "site@example.test"
        with pytest.raises(_frappe.PermissionError, match="Project Manager"):
            stage.enforce_stage_plan_authority("SA", "PRJ-1")
        env.user = "pm@example.test"
        _frappe.session.user = "pm@example.test"
        header = stage.enforce_stage_plan_authority("SA", "PRJ-1")
        assert header["name"] == "SA"
        # Native apply failure propagates and leaves the draft visible to the
        # caller's transaction savepoint for rollback.
        env.apply_stage_denied = True
        with pytest.raises(_frappe.PermissionError):
            stage.apply_contract_scope_stage_adjustment(
                boq_item="ITEM-1",
                boq_item_stage="STG-2",
                delta_qty="15",
                effective_date="2026-12-14",
                reason="r",
                exception_name="L",
                stage_rows=[{"name": "STG-2", "planned_qty": 40.0, "stage_plan_status": "Active"}],
                item_target_qty=10085.0,
            )
        assert len(env.stage_revisions) == 1
