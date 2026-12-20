"""WP05 query-engine wrapper: offline regression vectors.

The wrapper only probes mandate/role restrictions after establishing that a
query is a protected native lookup with permissions applied.  Internal role
and mandate resolution queries must bypass that probe to avoid re-entering
restricted-role resolution, while protected denied/permitted and fail-closed
evaluator behavior stays unchanged.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
USER = "syn-qs-01@example.invalid"


def _load(name, relative):
    path = ROOT / relative
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@contextmanager
def _modules(mapping):
    saved = {name: sys.modules.get(name) for name in mapping}
    try:
        sys.modules.update(mapping)
        yield
    finally:
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous


class _Evaluator:
    def __init__(self, probe=True, error=None):
        self.probe = probe
        self.error = error
        self.audits = []

    def mandate_user_probe(self, user):
        if self.error is not None:
            raise self.error
        return self.probe

    def record_event(self, **kwargs):
        self.audits.append(kwargs)
        return True


def _make_query_guard(calls, roles):
    policy = _load("wp05_policy_query_guard", "construction/services/wp05_policy.py")
    stub = types.ModuleType("frappe")
    stub.session = SimpleNamespace(user=USER)
    stub.PermissionError = type("PermissionError", (Exception,), {})
    stub._ = lambda message: message

    def throw(message, exc=Exception):
        raise exc(message)

    stub.throw = throw
    stub.whitelisted = set()
    stub.guest_methods = set()
    stub.xss_safe_methods = set()
    stub.allowed_http_methods_for_whitelisted_func = {}
    stub.flags = SimpleNamespace()
    stub.local = SimpleNamespace(site="query-guard.local")
    stub.db = SimpleNamespace()
    stub.get_roles = roles

    client = types.ModuleType("frappe.client")
    client.get_list = lambda *a, **k: []
    client.get_value = lambda *a, **k: None
    database = types.ModuleType("frappe.database")
    query = types.ModuleType("frappe.database.query")

    class Engine:
        def get_query(self, table, fields=None, *args, **kwargs):
            calls.append((table, fields, args, kwargs))
            return "original-query"

    query.Engine = Engine
    database.query = query
    stub.client = client
    stub.database = database

    construction = types.ModuleType("construction")
    construction.__path__ = []
    services = types.ModuleType("construction.services")
    services.__path__ = []
    with _modules(
        {
            "frappe": stub,
            "frappe.client": client,
            "frappe.database": database,
            "frappe.database.query": query,
            "construction": construction,
            "construction.services": services,
            "construction.services.wp05_policy": policy,
        }
    ):
        module = _load("wp05_guards_query_guard", "construction/services/wp05_guards.py")
        module._install_native_list_guard()
    return module, stub, Engine


def test_non_protected_and_internal_queries_skip_restricted_probe():
    calls = []
    role_calls = []

    def roles(user):
        role_calls.append(user)
        return ["QS Reviewer"]

    module, _stub, Engine = _make_query_guard(calls, roles)
    module._restricted = lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("restricted probe must not run for applicable-skip queries")
    )
    engine = Engine()
    marker_table = object()

    assert engine.get_query("Has Role", ["role"], ignore_permissions=False) == "original-query"
    assert engine.get_query("BOQ Header", ["total_contract_value"]) == "original-query"
    assert engine.get_query("Sales Invoice", ["grand_total"], ignore_permissions=True) == "original-query"
    assert engine.get_query(marker_table, ["name"], ignore_permissions=False) == "original-query"
    assert calls == [
        ("Has Role", ["role"], (), {"ignore_permissions": False}),
        ("BOQ Header", ["total_contract_value"], (), {}),
        ("Sales Invoice", ["grand_total"], (), {"ignore_permissions": True}),
        (marker_table, ["name"], (), {"ignore_permissions": False}),
    ]
    assert role_calls == []


def test_role_and_mandate_lookup_queries_do_not_recurse_into_restricted_probe():
    calls = []
    role_calls = []
    engine_holder = {}

    def roles(user):
        role_calls.append(user)
        assert engine_holder["engine"].get_query("Has Role", ["role"]) == "original-query"
        return ["QS Reviewer"]

    module, stub, Engine = _make_query_guard(calls, roles)
    engine = Engine()
    engine_holder["engine"] = engine

    class _RecursiveEvaluator:
        def __init__(self):
            self.audits = []

        def mandate_user_probe(self, user):
            stub.get_roles(user)
            assert engine.get_query("Correlated Mandate", ["name"]) == "original-query"
            return True

        def record_event(self, **kwargs):
            self.audits.append(kwargs)
            return True

    ev = _RecursiveEvaluator()
    module._evaluator = lambda: ev
    assert engine.get_query("BOQ Header", ["name", "project"], ignore_permissions=False) == "original-query"
    assert role_calls == [USER, USER]
    assert calls == [
        ("Has Role", ["role"], (), {}),
        ("Has Role", ["role"], (), {}),
        ("Correlated Mandate", ["name"], (), {}),
        ("BOQ Header", ["name", "project"], (), {"ignore_permissions": False}),
    ]
    assert ev.audits == []


def test_protected_queries_deny_restricted_projection_and_forbidden_fields():
    calls = []
    module, stub, Engine = _make_query_guard(calls, lambda user: ["QS Reviewer"])
    ev = _Evaluator(probe=True)
    module._evaluator = lambda: ev
    engine = Engine()

    with pytest.raises(stub.PermissionError):
        engine.get_query("Sales Invoice", ["name"], ignore_permissions=False)
    assert ev.audits[-1]["event_type"] == "Authorization"
    assert ev.audits[-1]["reason_code"] == "restricted_projection_route_required"
    assert ev.audits[-1]["target_doctype"] == "Sales Invoice"
    assert ev.audits[-1]["action"] == "view_operational_detail"

    with pytest.raises(stub.PermissionError):
        engine.get_query("BOQ Header", ["name", "total_contract_value"], ignore_permissions=False)
    assert ev.audits[-1]["event_type"] == "Authorization"
    assert ev.audits[-1]["reason_code"] == "native_rate_field_denied"
    assert ev.audits[-1]["target_doctype"] == "BOQ Header"
    assert ev.audits[-1]["action"] == "view_operational_detail"

    with pytest.raises(stub.PermissionError):
        engine.get_query("BOQ Header", "*", ignore_permissions=False)
    assert ev.audits[-1]["reason_code"] == "native_rate_field_denied"
    assert calls == []


def test_protected_queries_permit_safe_fields_and_unrestricted_users():
    calls = []
    module, _stub, Engine = _make_query_guard(calls, lambda user: ["QS Reviewer"])
    module._evaluator = lambda: _Evaluator(probe=True)
    engine = Engine()

    assert engine.get_query("BOQ Header", ["name", "project"], ignore_permissions=False) == "original-query"
    assert calls[-1] == ("BOQ Header", ["name", "project"], (), {"ignore_permissions": False})

    # Non-mandate users retain full native access for strip and projection-only doctypes.
    module.frappe.get_roles = lambda user: ["QS Observer"]
    module._evaluator = lambda: _Evaluator(probe=False)
    assert (
        engine.get_query("BOQ Header", ["name", "total_contract_value"], ignore_permissions=False)
        == "original-query"
    )
    assert calls[-1] == (
        "BOQ Header",
        ["name", "total_contract_value"],
        (),
        {"ignore_permissions": False},
    )
    assert (
        engine.get_query("Sales Invoice", ["name", "grand_total"], ignore_permissions=False)
        == "original-query"
    )
    assert calls[-1] == (
        "Sales Invoice",
        ["name", "grand_total"],
        (),
        {"ignore_permissions": False},
    )

    # Administrator bypass does not depend on evaluator availability.
    module.frappe.session.user = "Administrator"
    module._evaluator = lambda: (_ for _ in ()).throw(
        AssertionError("evaluator must not run for Administrator")
    )
    assert engine.get_query("Sales Invoice", ["grand_total"], ignore_permissions=False) == "original-query"
    assert calls[-1] == ("Sales Invoice", ["grand_total"], (), {"ignore_permissions": False})


@pytest.mark.parametrize("failure", ["evaluator_missing", "probe_raises", "roles_raise"])
def test_protected_queries_fail_closed_when_evaluator_or_roles_unavailable(failure):
    calls = []

    def roles(user):
        if failure == "roles_raise":
            raise RuntimeError("role lookup failed")
        return ["QS Reviewer"]

    module, stub, Engine = _make_query_guard(calls, roles)
    if failure == "evaluator_missing":
        module._evaluator = lambda: None
    else:
        ev = _Evaluator(
            probe=True,
            error=RuntimeError("mandate lookup failed") if failure == "probe_raises" else None,
        )
        module._evaluator = lambda: ev
    engine = Engine()

    with pytest.raises(stub.PermissionError):
        engine.get_query("Sales Invoice", ["name"], ignore_permissions=False)
    if failure == "evaluator_missing":
        with pytest.raises(stub.PermissionError):
            engine.get_query("BOQ Header", ["name", "total_contract_value"], ignore_permissions=False)
    assert calls == []
    assert module._restricted(USER) is True
