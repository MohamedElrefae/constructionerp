"""WP06 offline vectors: scoped delivery, label permissions and deterministic order.

These tests load the real WP03/WP05/WP06 modules with small in-memory Frappe
surfaces, matching the rest of the offline suite (no application imports).
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import sys
import types
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def _load(name, relative, package=None):
    path = ROOT / relative
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    if package is not None:
        package.__dict__[name.rsplit(".", 1)[-1]] = module
    return module


def _pkg(name):
    module = types.ModuleType(name)
    module.__path__ = []
    return module


@contextlib.contextmanager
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


def _mandate(mid, template, project, boq, *, package=None, company="SYN-COMPANY-A", now=None):
    now = now or _utc_now()
    letter = boq.split("-")[-1] if boq else ""
    return {
        "mandate_id": mid,
        "name": mid,
        "user": "user@example.invalid",
        "template_id": template,
        "persona": template,
        "company": company,
        "project": project,
        "department": "SYN-DEPT-CIVIL",
        "package": package if package is not None else (f"SYN-PKG-{letter}1" if boq else None),
        "zone": f"SYN-ZONE-{letter}1" if boq else None,
        "boq_header": boq,
        "execution_node": f"SYN-EBN-{letter}1" if boq else None,
        "cost_center": "SYN-CC-A1" if project.endswith("A") else "SYN-CC-B1",
        "warehouse_scope": None,
        "account_scope": None,
        "supplier_scope": None,
        "dimensions_json": None,
        "currency": "EGP",
        "monetary_limit": 0,
        "starts_at": now - timedelta(days=1),
        "ends_at": now + timedelta(days=180),
        "state": "Active",
        "policy_revision": 1,
        "source": "offline-wp06",
    }


def _utc_now():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).replace(tzinfo=None)


@contextlib.contextmanager
def _wp06_stack(mandates, *, user="user@example.invalid", enabled=True, headers=None, rph_records=None):
    """Load real mandate_evaluator + wp05_policy + wp06_scope with a stub Frappe."""
    headers = headers or {
        "H-A": {
            "project": "SYN-PROJECT-A",
            "package": "SYN-PKG-A1",
            "zone": "SYN-ZONE-A1",
            "execution_node": "SYN-EBN-A1",
            "company": "SYN-COMPANY-A",
            "boq_header": "H-A",
        },
        "H-B": {
            "project": "SYN-PROJECT-B",
            "package": "SYN-PKG-B1",
            "zone": "SYN-ZONE-B1",
            "execution_node": "SYN-EBN-B1",
            "company": "SYN-COMPANY-A",
            "boq_header": "H-B",
        },
        "H-C": {
            "project": "SYN-PROJECT-C",
            "package": "SYN-PKG-C1",
            "zone": "SYN-ZONE-C1",
            "execution_node": "SYN-EBN-C1",
            "company": "SYN-COMPANY-A",
            "boq_header": "H-C",
        },
    }
    project_company = {
        "SYN-PROJECT-A": "SYN-COMPANY-A",
        "SYN-PROJECT-B": "SYN-COMPANY-A",
        "SYN-PROJECT-C": "SYN-COMPANY-A",
    }
    frappe_mod = types.ModuleType("frappe")
    frappe_mod._ = lambda text, *a, **kw: text
    frappe_mod.session = SimpleNamespace(user=user, lang="en")
    frappe_mod.PermissionError = type("PermissionError", (Exception,), {})
    frappe_mod.ValidationError = type("ValidationError", (Exception,), {})
    frappe_mod.DoesNotExistError = type("DoesNotExistError", (Exception,), {})
    frappe_mod.local = SimpleNamespace()
    frappe_mod.flags = SimpleNamespace()

    def _throw(message, exc=None, **kwargs):
        raise (exc or frappe_mod.ValidationError)(message)

    frappe_mod.throw = _throw
    frappe_mod.get_roles = lambda u=None: []
    frappe_mod.get_all = lambda doctype, filters=None, fields=None, **kw: (
        [dict(m) for m in mandates if isinstance(filters, dict) and m.get("user") == filters.get("user")]
        if doctype == "Correlated Mandate"
        else []
    )

    def _get_value(doctype, name, fields=None, as_dict=False, **kw):
        if doctype == "User" and fields == "enabled":
            return 1 if enabled else 0
        if doctype == "Resource Price History":
            row = (rph_records or {}).get(name)
            if not row:
                return None
            if isinstance(fields, list):
                return {f: row.get(f) for f in fields}
            return row.get(fields)
        if doctype == "BOQ Header":
            row = headers.get(name) or {}
            if isinstance(fields, list):
                return {f: row.get(f) for f in fields}
            return row.get(fields)
        if doctype == "Project" and fields == "company":
            return project_company.get(name)
        return None

    frappe_mod.db = SimpleNamespace(
        get_value=_get_value,
        exists=lambda doctype, filters=None: bool(
            doctype == "Correlated Mandate"
            and any(m.get("user") == (filters or {}).get("user") for m in mandates)
        ),
        get_single_value=lambda doctype, field: 1 if field in ("enabled", "policy_revision") else None,
        has_column=lambda doctype, field: True,
    )
    services = _pkg("construction.services")
    construction = _pkg("construction")
    construction.services = services
    mapping = {
        "construction": construction,
        "construction.services": services,
        "frappe": frappe_mod,
    }
    with _modules(mapping):
        ev = _load("mandate_evaluator", "construction/services/mandate_evaluator.py", package=services)
        policy = _load("wp05_policy", "construction/services/wp05_policy.py", package=services)
        sys.modules["construction.services.mandate_evaluator"] = ev
        sys.modules["construction.services.wp05_policy"] = policy
        sys.modules["construction.services"] = services
        services.mandate_evaluator = ev
        services.wp05_policy = policy
        scope = _load("wp06_scope", "construction/services/wp06_scope.py", package=services)
        sys.modules["construction.services.wp06_scope"] = scope
        services.wp06_scope = scope
        yield SimpleNamespace(frappe=frappe_mod, ev=ev, policy=policy, scope=scope, services=services)


def test_wp06_boq_payload_filters_rates_by_covering_template_and_denies_excluded_project():
    now = _utc_now()
    cm = _mandate("M-CM-A", "contracts-manager", "SYN-PROJECT-A", "H-A", package=None, now=now)
    qs = _mandate("M-QS-A", "qs-reviewer", "SYN-PROJECT-A", "H-A", package="SYN-PKG-A1", now=now)
    observer = _mandate("M-QS-B", "qs-observer", "SYN-PROJECT-B", "H-B", package="SYN-PKG-B1", now=now)
    for mandate in (cm, qs, observer):
        mandate["user"] = "user@example.invalid"

    payload = [
        {
            "name": "ITEM-1",
            "quantity": 10,
            "contract_unit_price": 777.77,
            "est_unit_cost": 555.55,
            "line_total": 7777.0,
            "total_contract_value": 77777.0,
            "total_budgeted_cost": 55555.0,
            "total_delta": 1234.0,
        }
    ]
    cm["user"] = "cm@example.invalid"
    with _wp06_stack([cm], user="cm@example.invalid") as rt:
        out = rt.scope.filter_boq_payload(payload, "H-A", user="cm@example.invalid")
        assert out[0]["contract_unit_price"] == 777.77
        assert out[0]["total_contract_value"] == 77777.0
        assert out[0]["est_unit_cost"] == 555.55
        # Excluded project C is never covered by the A mandate.
        try:
            rt.scope.require_commercial_rates_access(
                "cm@example.invalid",
                {
                    "company": "SYN-COMPANY-A",
                    "project": "SYN-PROJECT-C",
                    "boq_header": "H-C",
                    "package": "SYN-PKG-C1",
                },
            )
            raise AssertionError("excluded project C must deny")
        except rt.frappe.PermissionError:
            pass
        # Strict price-history scope: partial/missing/conflicting/excluded rows
        # are withheld; only full authoritative scope covered by one mandate
        # survives, including a resolvable BOQ Header source parent.
        rows = [
            {"name": "RPH-EMPTY"},
            {"name": "RPH-CP", "company": "SYN-COMPANY-A", "project": "SYN-PROJECT-A"},
            {
                "name": "RPH-WRONG-BOQ",
                "company": "SYN-COMPANY-A",
                "project": "SYN-PROJECT-A",
                "boq_header": "H-B",
            },
            {"name": "RPH-C", "company": "SYN-COMPANY-A", "project": "SYN-PROJECT-C", "boq_header": "H-C"},
            {"name": "RPH-D", "company": "SYN-COMPANY-D", "project": "SYN-PROJECT-A", "boq_header": "H-A"},
            {"name": "RPH-A", "company": "SYN-COMPANY-A", "project": "SYN-PROJECT-A", "boq_header": "H-A"},
            {"name": "RPH-B", "company": "SYN-COMPANY-A", "project": "SYN-PROJECT-B", "boq_header": "H-B"},
            {
                "name": "RPH-SRC-A",
                "company": "SYN-COMPANY-A",
                "project": "SYN-PROJECT-A",
                "source_doctype": "BOQ Header",
                "source_name": "H-A",
            },
            {
                "name": "RPH-SRC-MISSING",
                "company": "SYN-COMPANY-A",
                "project": "SYN-PROJECT-A",
                "source_doctype": "BOQ Header",
                "source_name": "H-MISSING",
            },
            {
                "name": "RPH-SRC-CONFLICT",
                "company": "SYN-COMPANY-A",
                "project": "SYN-PROJECT-A",
                "source_doctype": "BOQ Header",
                "source_name": "H-B",
            },
            {
                "name": "RPH-SRC-ROW",
                "company": "SYN-COMPANY-A",
                "project": "SYN-PROJECT-A",
                "source_doctype": "BOQ Header",
                "source_name": "H-A",
                "source_row": "ROW-1",
            },
        ]
        kept = rt.scope.filter_price_history_rows(rows, company="SYN-COMPANY-A", user="cm@example.invalid")
        assert [r["name"] for r in kept] == ["RPH-A", "RPH-SRC-A"]
        # Same project but a different BOQ Header (H-A2 under PROJ-A) is
        # withheld because the active mandate requires BOQ Header H-A.
        custom_headers = {
            "H-A": {
                "project": "SYN-PROJECT-A",
                "package": "SYN-PKG-A1",
                "zone": "SYN-ZONE-A1",
                "execution_node": "SYN-EBN-A1",
                "company": "SYN-COMPANY-A",
                "boq_header": "H-A",
            },
            "H-A2": {
                "project": "SYN-PROJECT-A",
                "package": "SYN-PKG-A1",
                "zone": "SYN-ZONE-A1",
                "execution_node": "SYN-EBN-A1",
                "company": "SYN-COMPANY-A",
                "boq_header": "H-A2",
            },
            "H-B": {
                "project": "SYN-PROJECT-B",
                "package": "SYN-PKG-B1",
                "zone": "SYN-ZONE-B1",
                "execution_node": "SYN-EBN-B1",
                "company": "SYN-COMPANY-A",
                "boq_header": "H-B",
            },
        }
        with _wp06_stack([cm], user="cm@example.invalid", headers=custom_headers) as rt2:
            same_project_other_boq = [
                {
                    "name": "RPH-A",
                    "company": "SYN-COMPANY-A",
                    "project": "SYN-PROJECT-A",
                    "boq_header": "H-A",
                },
                {
                    "name": "RPH-A2",
                    "company": "SYN-COMPANY-A",
                    "project": "SYN-PROJECT-A",
                    "boq_header": "H-A2",
                },
                {
                    "name": "RPH-A2-SRC",
                    "company": "SYN-COMPANY-A",
                    "project": "SYN-PROJECT-A",
                    "source_doctype": "BOQ Header",
                    "source_name": "H-A2",
                },
            ]
            kept_same = rt2.scope.filter_price_history_rows(
                same_project_other_boq, company="SYN-COMPANY-A", user="cm@example.invalid"
            )
            assert [r["name"] for r in kept_same] == ["RPH-A"]

    qs["user"] = "qs@example.invalid"
    observer["user"] = "qs@example.invalid"
    with _wp06_stack([qs, observer], user="qs@example.invalid") as rt:
        out = rt.scope.filter_boq_payload(payload, "H-A", user="qs@example.invalid")
        assert out[0]["contract_unit_price"] == 777.77
        assert "total_contract_value" not in out[0]
        assert "total_budgeted_cost" not in out[0]
        assert "est_unit_cost" not in out[0]
        assert "line_total" not in out[0]
        assert "total_delta" not in out[0]
        # QS observer on B is projection-only: no protected rate/cost fields.
        obs = rt.scope.filter_boq_payload(payload, "H-B", user="qs@example.invalid")
        assert "contract_unit_price" not in obs[0]
        assert obs[0]["quantity"] == 10
        # QS does not hold the commercial-rate action grant.
        try:
            rt.scope.require_commercial_rates_access(
                "qs@example.invalid",
                {
                    "company": "SYN-COMPANY-A",
                    "project": "SYN-PROJECT-A",
                    "boq_header": "H-A",
                    "package": "SYN-PKG-A1",
                },
            )
            raise AssertionError("QS commercial report must deny")
        except rt.frappe.PermissionError:
            pass

    with _wp06_stack([], user="ordinary@example.invalid") as rt:
        # Non-mandate users pass through unchanged.
        assert rt.scope.filter_boq_payload(payload, "H-A", user="ordinary@example.invalid") == payload
        assert rt.scope.deny_restricted_output("ordinary@example.invalid", action="export_data") is False

    with _wp06_stack([cm], user="cm@example.invalid") as rt:
        try:
            rt.scope.deny_restricted_output("cm@example.invalid", action="export_data")
            raise AssertionError("mandate export must deny")
        except rt.frappe.PermissionError as exc:
            assert "unavailable" in str(exc).lower()


def test_wp06_price_history_strict_scope_withholds_partial_and_conflicting_rows():
    """Independent strict-scope probe: request company is never a scope fallback."""
    now = _utc_now()
    cm = _mandate("M-CM-A", "contracts-manager", "SYN-PROJECT-A", "H-A", package=None, now=now)
    cm["user"] = "cm@example.invalid"
    partial_rows = [
        {"name": "test"},
        {"name": "test", "company": "SYN-COMPANY-A", "project": "SYN-PROJECT-A"},
        {"name": "test", "company": "SYN-COMPANY-A", "project": "SYN-PROJECT-A", "boq_header": "H-B"},
    ]
    with _wp06_stack([cm], user=cm["user"]) as rt:
        for dims in (
            {},
            {"company": "SYN-COMPANY-A", "project": "SYN-PROJECT-A"},
            {"company": "SYN-COMPANY-A", "project": "SYN-PROJECT-A", "boq_header": "H-B"},
        ):
            row = [dict(name="test", **dims)]
            kept = rt.scope.filter_price_history_rows(row, company="SYN-COMPANY-A", user=cm["user"])
            assert kept == [], (dims, kept)
            assert not rt.scope._mandate_allows(
                rt.ev,
                cm,
                cm["user"],
                "view_commercial_rates_costs",
                dims or {"company": "SYN-COMPANY-A"},
            )
        assert (
            rt.scope.filter_price_history_rows(partial_rows, company="SYN-COMPANY-A", user=cm["user"]) == []
        )

    # Authoritative RPH record fields (including source_row omitted from the
    # report projection) override the projection; ambiguous links withhold.
    projection = [
        {
            "name": "RPH-DB-SRC",
            "company": "SYN-COMPANY-A",
            "project": "SYN-PROJECT-A",
            "source_doctype": "BOQ Header",
            "source_name": "H-A",
        }
    ]
    with _wp06_stack(
        [cm],
        user=cm["user"],
        rph_records={
            "RPH-DB-SRC": {
                **projection[0],
                "source_row": "ROW-1",
            }
        },
    ) as rt:
        assert rt.scope.filter_price_history_rows(projection, company="SYN-COMPANY-A", user=cm["user"]) == []
    with _wp06_stack(
        [cm],
        user=cm["user"],
        rph_records={"RPH-DB-SRC": dict(projection[0])},
    ) as rt:
        assert [
            r["name"]
            for r in rt.scope.filter_price_history_rows(projection, company="SYN-COMPANY-A", user=cm["user"])
        ] == ["RPH-DB-SRC"]
    # Partial/ambiguous source references are withheld even with direct dims.
    with _wp06_stack([cm], user=cm["user"]) as rt:
        rows = [
            {
                "name": "RPH-SRC-NAME-ONLY",
                "company": "SYN-COMPANY-A",
                "project": "SYN-PROJECT-A",
                "boq_header": "H-A",
                "source_name": "H-A",
            },
            {
                "name": "RPH-SRC-ROW-ONLY",
                "company": "SYN-COMPANY-A",
                "project": "SYN-PROJECT-A",
                "boq_header": "H-A",
                "source_row": "ROW-1",
            },
            {
                "name": "RPH-SRC-IMPORT-ROW",
                "company": "SYN-COMPANY-A",
                "project": "SYN-PROJECT-A",
                "boq_header": "H-A",
                "source_doctype": "Import",
                "source_row": "ROW-1",
            },
        ]
        assert rt.scope.filter_price_history_rows(rows, company="SYN-COMPANY-A", user=cm["user"]) == []


def test_wp06_report_service_sql_queries_have_stable_tie_breakers():
    sql_calls = []
    frappe_mod = types.ModuleType("frappe")
    frappe_mod.__path__ = []
    frappe_mod._ = lambda text, *a, **kw: text
    frappe_mod.db = SimpleNamespace(
        sql=lambda query, values=None, as_dict=False: sql_calls.append((query, values)) or []
    )
    utils_mod = types.ModuleType("frappe.utils")
    utils_mod.flt = lambda value: float(value or 0)

    pricing = types.ModuleType("construction.services.boq_pricing")
    pricing.positive_factor = lambda value: float(value or 1)
    revisions = types.ModuleType("construction.services.revised_boq_queries")
    revisions.validate_report_factors = lambda boq_header: None
    services = _pkg("construction.services")
    mapping = {
        "frappe": frappe_mod,
        "frappe.utils": utils_mod,
        "construction": _pkg("construction"),
        "construction.services": services,
        "construction.services.boq_pricing": pricing,
        "construction.services.revised_boq_queries": revisions,
    }
    with _modules(mapping):
        svc = _load("boq_report_service", "construction/services/boq_report_service.py", package=services)
        svc.get_boq_cost_analysis_summary("H-A")
        svc.get_boq_item_cost_vs_contract("H-A")
        svc.get_resource_requirement_summary("H-A")
        svc.get_boq_items_missing_analysis("H-A")
    queries = [q for q, _values in sql_calls]
    assert any("ORDER BY bi.idx, bi.name, bca.name" in q for q in queries)
    assert any("ORDER BY bi.idx, bi.name" in q and "NOT EXISTS" in q for q in queries)
    assert any(
        "ORDER BY bcd.cost_stream, total_resource_cost DESC, bcd.item_code, bcd.item_name, bcd.resource_uom"
        in q
        for q in queries
    )
    assert all(values and values.get("boq_header") == "H-A" for _q, values in sql_calls)


def test_wp06_transaction_link_search_labels_use_permission_enforcing_get_list():
    calls = {"get_list": [], "get_all": 0}

    class PermissionError_(Exception):
        pass

    frappe_mod = types.ModuleType("frappe")
    frappe_mod._ = lambda text, *a, **kw: text
    frappe_mod.PermissionError = PermissionError_
    frappe_mod.get_roles = lambda u=None: []
    frappe_mod.session = SimpleNamespace(user="user@example.invalid")
    frappe_mod.parse_json = lambda raw: json.loads(raw) if isinstance(raw, str) else raw

    def _decorator(*dargs, **dkwargs):
        if dargs and callable(dargs[0]):
            return dargs[0]
        return lambda fn: fn

    frappe_mod.whitelist = _decorator

    def _get_list(doctype, filters=None, fields=None, **kw):
        calls["get_list"].append((doctype, filters, fields, kw))
        if doctype == "Customer":
            raise PermissionError_("no Customer label permission")
        return []

    def _get_all(*a, **kw):
        calls["get_all"] += 1
        raise AssertionError("transaction link search must not use get_all for labels")

    frappe_mod.get_list = _get_list
    frappe_mod.get_all = _get_all
    frappe_mod.db = SimpleNamespace()
    search_mod = types.ModuleType("construction.searchable_dropdown.api.search")
    search_mod.searchable_link_search = lambda **kw: []
    services = _pkg("construction.services")
    bilingual = types.ModuleType("construction.services.bilingual_service")
    bilingual.get_mapping = lambda doctype: {"resolved": {"arabic_field": "customer_name_in_arabic"}}
    services.bilingual_service = bilingual
    mapping = {
        "frappe": frappe_mod,
        "construction": _pkg("construction"),
        "construction.services": services,
        "construction.services.bilingual_service": bilingual,
        "construction.searchable_dropdown": _pkg("construction.searchable_dropdown"),
        "construction.searchable_dropdown.api": _pkg("construction.searchable_dropdown.api"),
        "construction.searchable_dropdown.api.search": search_mod,
    }
    with _modules(mapping):
        mod = _load(
            "transaction_link_search",
            "construction/services/transaction_link_search.py",
            package=services,
        )
        assert mod._arabic_label_map("Customer", ["CUST-1"]) == {}
        results = [{"value": "SO-1", "label": "SO-1"}]
        assert mod._enrich(results, "Sales Order", "customer", "Customer") == results
        # Projection-only/unknown mandate users are denied master labels.
        wp06_stub = types.ModuleType("construction.services.wp06_scope")
        wp06_stub.mandate_probe = lambda user: True
        wp06_stub._load_evaluator = lambda: None
        with _modules({"construction.services.wp06_scope": wp06_stub}):
            assert mod._arabic_label_map("Customer", ["CUST-1"]) == {}
    assert calls["get_all"] == 0
    assert calls["get_list"]
    assert all(
        kw.get("order_by") == "name asc" and kw.get("limit_page_length") == 0
        for _dt, _f, _fields, kw in calls["get_list"]
    )


def test_wp06_boq_link_queries_order_and_scope_drift_guard():
    from unittest.mock import MagicMock

    sql_calls = []
    translations = {"_": lambda text: text}

    class PermissionError_(Exception):
        pass

    class ValidationError_(Exception):
        pass

    frappe_mod = types.ModuleType("frappe")
    frappe_mod._ = translations["_"]
    frappe_mod.PermissionError = PermissionError_
    frappe_mod.ValidationError = ValidationError_
    frappe_mod.session = SimpleNamespace(user="Administrator")
    frappe_mod.local = SimpleNamespace(response={})
    frappe_mod.throw = lambda msg, exc=None, **kw: (_ for _ in ()).throw((exc or ValidationError_)(msg))
    frappe_mod.log_error = MagicMock()
    frappe_mod.get_roles = lambda u=None: []
    frappe_mod.has_permission = lambda *a, **kw: True
    frappe_mod.parse_json = lambda raw: json.loads(raw) if isinstance(raw, str) else (raw or {})
    frappe_mod.db = SimpleNamespace(
        sql=lambda query, values=None: sql_calls.append((query, values)) or [],
        has_column=lambda *a: False,
        get_single_value=lambda *a: 0,
        escape=lambda value: "'" + str(value).replace("'", "''") + "'",
    )

    def _decorator(*dargs, **dkwargs):
        if dargs and callable(dargs[0]):
            return dargs[0]
        return lambda fn: fn

    frappe_mod.whitelist = _decorator
    frappe_mod.validate_and_sanitize_search_inputs = _decorator
    bilingual = types.ModuleType("construction.services.bilingual_service")
    bilingual.normalize_arabic = lambda s: s
    filters_mod = types.ModuleType("construction.services.boq_scope_filters")
    filters_mod.ALLOWED_TRANSACTION_BOQ_STATUSES = ["Locked", "Frozen"]
    filters_mod.append_allowed_status_filter = lambda *a, **kw: None
    filters_mod.apply_header_filters = lambda *a, **kw: False
    filters_mod.apply_header_scope = lambda *a, **kw: False
    filters_mod.get_scope_payload = lambda *a, **kw: {}
    filters_mod.resolve_query_scope = lambda *a, **kw: None
    resolution = types.ModuleType("construction.services.scope_resolution")
    resolution.get_scope_token = lambda *a, **kw: "tok"
    resolution.resolve_user_scope = lambda *a, **kw: SimpleNamespace(
        project=None, company=None, cost_center=None, is_empty=True, scope_type=None
    )
    services = _pkg("construction.services")
    services.bilingual_service = bilingual
    services.boq_scope_filters = filters_mod
    services.scope_resolution = resolution
    mapping = {
        "frappe": frappe_mod,
        "construction": _pkg("construction"),
        "construction.api": _pkg("construction.api"),
        "construction.services": services,
        "construction.services.bilingual_service": bilingual,
        "construction.services.boq_scope_filters": filters_mod,
        "construction.services.scope_resolution": resolution,
    }
    with _modules(mapping):
        api = _load("boq_link_queries", "construction/api/boq_link_queries.py")
        expected = {
            "get_boq_headers": "h.name ASC",
            "get_boq_structures": "s.name ASC",
            "get_boq_items": "i.name ASC",
            "get_boq_item_stages": "st.name ASC",
            "get_variation_orders": "vo.name ASC",
            "get_vo_line_boq_items": "i.name ASC",
            "get_variation_structures": "s.name ASC",
        }
        for name, needle in expected.items():
            sql_calls.clear()
            getattr(api, name)("Doc", "SYN", "name", 0, 20, {})
            assert sql_calls, name
            assert needle in sql_calls[-1][0], (name, sql_calls[-1][0])

        frappe_mod.session.user = "Guest"
        try:
            api.log_boq_scope_drift("BOQ Header", "H-1", "a", "b")
            raise AssertionError("guest drift log must deny")
        except PermissionError_:
            pass
        frappe_mod.session.user = "user@example.invalid"
        try:
            api.log_boq_scope_drift("BOQ Header", "H-1", "a" * 600, "b")
            raise AssertionError("oversized drift log payload must reject")
        except ValidationError_:
            pass
        api.log_boq_scope_drift("BOQ Header", "H-1", "old", "new")
        frappe_mod.log_error.assert_called_once()


def test_wp06_ipc_settlement_evidence_order_and_duplicate_ties():
    import importlib

    harness_spec = importlib.util.spec_from_file_location(
        "wp06_slice2c_harness", str(ROOT / "tests_offline" / "test_ipc_slice_2c_offline.py")
    )
    harness = importlib.util.module_from_spec(harness_spec)
    assert harness_spec.loader is not None
    harness_spec.loader.exec_module(harness)
    with harness._slice2c_runtime() as rt:
        settlement = harness._load_pure_module(
            "construction.services.ipc_settlement", "construction/services/ipc_settlement.py"
        )
        rows = [
            {
                "name": "E2",
                "creation": "2026-01-02",
                "voucher_type": "Payment Entry",
                "voucher_no": "PE-1",
                "voucher_detail_no": "D-1",
                "classification": "Cash",
                "source_voucher_type": "",
                "source_voucher_no": "",
                "amount": "10",
            },
            {
                "name": "E1",
                "creation": "2026-01-01",
                "voucher_type": "Payment Entry",
                "voucher_no": "PE-1",
                "voucher_detail_no": "D-1",
                "classification": "Order Advance",
                "source_voucher_type": "Sales Order",
                "source_voucher_no": "SO-1",
                "amount": "10",
            },
        ]
        index = settlement._evidence_index(rows)
        assert settlement._select_evidence(index, "Payment Entry", "PE-1", "D-1", 10) is None

        candidates = [
            {
                "name": "E1",
                "creation": "2026-01-01",
                "voucher_type": "Payment Entry",
                "voucher_no": "PE-2",
                "voucher_detail_no": "D-2",
                "classification": "Cash",
                "source_voucher_type": "",
                "source_voucher_no": "",
                "amount": "10",
            },
            {
                "name": "E2",
                "creation": "2026-01-02",
                "voucher_type": "Payment Entry",
                "voucher_no": "PE-2",
                "voucher_detail_no": "D-3",
                "classification": "Order Advance",
                "source_voucher_type": "Sales Order",
                "source_voucher_no": "SO-1",
                "amount": "10",
            },
        ]
        index2 = settlement._evidence_index(candidates)
        assert settlement._select_evidence(index2, "Payment Entry", "PE-2", "", 10) is None

        same_basis = [
            {
                "name": "E2",
                "creation": "2026-01-02",
                "voucher_type": "Payment Entry",
                "voucher_no": "PE-3",
                "voucher_detail_no": "D-5",
                "classification": "Order Advance",
                "source_voucher_type": "Sales Order",
                "source_voucher_no": "SO-1",
                "amount": "10",
            },
            {
                "name": "E1",
                "creation": "2026-01-01",
                "voucher_type": "Payment Entry",
                "voucher_no": "PE-3",
                "voucher_detail_no": "D-4",
                "classification": "Order Advance",
                "source_voucher_type": "Sales Order",
                "source_voucher_no": "SO-1",
                "amount": "10",
            },
        ]
        index3 = settlement._evidence_index(same_basis)
        picked = settlement._select_evidence(index3, "Payment Entry", "PE-3", "", 10)
        assert picked and picked["name"] == "E1"

        rt.env.sql_log.clear()
        settlement._active_advance_ledger_rows("Payment Entry", "PE-1", "COMP-1")
        settlement._submitted_payment_entries_for_invoice("SI-1")
        settlement._submitted_journal_entries_for_invoice("SI-1")
        joined = "\n".join(rt.env.sql_log)
        assert "ORDER BY aple.creation ASC, aple.name ASC" in joined
        assert "ORDER BY pe.name ASC" in joined
        assert "ORDER BY je.name ASC" in joined


def test_wp06_translation_read_endpoints_require_system_manager():
    class PermissionError_(Exception):
        pass

    calls = {"sql": 0}

    class _Whitelist:
        def __call__(self, *args, **kwargs):
            if args and callable(args[0]):
                return args[0]
            return lambda fn: fn

    frappe_mod = SimpleNamespace(
        _=lambda text: text,
        whitelist=_Whitelist(),
        only_for=lambda *roles: (_ for _ in ()).throw(PermissionError_("System Manager only")),
        db=SimpleNamespace(sql=lambda *a, **kw: calls.__setitem__("sql", calls["sql"] + 1) or []),
    )
    translate_mod = SimpleNamespace(
        MERGED_TRANSLATION_KEY="merged", USER_TRANSLATION_KEY="user", strip_html_tags=lambda v: v
    )
    utils_mod = SimpleNamespace(cint=lambda v: int(v or 0))
    mapping = {
        "frappe": frappe_mod,
        "frappe.translate": translate_mod,
        "frappe.utils": utils_mod,
    }
    with _modules(mapping):
        module = _load("translation_tools_wp06", "construction/api/translation_tools.py")
        module.frappe = frappe_mod
        for name in (
            "seed_missing_arabic_translations",
            "get_missing_arabic_translation_sources",
            "get_placeholder_arabic_translation_sources",
        ):
            try:
                getattr(module, name)(limit=5)
                raise AssertionError(f"{name} must require System Manager")
            except PermissionError_:
                pass
        assert calls["sql"] == 0


def test_wp06_construction_reports_scoping_pagination_and_no_export_file():
    now = _utc_now()
    cm = _mandate("M-CM-A", "contracts-manager", "SYN-PROJECT-A", "H-A", package=None, now=now)
    qs = _mandate("M-QS-A", "qs-reviewer", "SYN-PROJECT-A", "H-A", package="SYN-PKG-A1", now=now)
    qs["user"] = "qs@example.invalid"
    cm["user"] = "cm@example.invalid"

    class PermissionError_(Exception):
        pass

    frappe_mod = types.ModuleType("frappe")
    frappe_mod._ = lambda text, *a, **kw: text
    frappe_mod.PermissionError = PermissionError_
    frappe_mod.ValidationError = type("ValidationError", (Exception,), {})
    frappe_mod.session = SimpleNamespace(user="cm@example.invalid", lang="en")
    frappe_mod.throw = lambda msg, exc=None, **kw: (_ for _ in ()).throw((exc or Exception)(msg))
    frappe_mod.has_permission = lambda *a, **kw: True
    header_fields = {
        "project": "SYN-PROJECT-A",
        "package": "SYN-PKG-A1",
        "zone": "SYN-ZONE-A1",
        "execution_node": "SYN-EBN-A1",
        "department": "SYN-DEPT-CIVIL",
        "cost_center": "SYN-CC-A1",
        "account_scope": None,
        "supplier_scope": None,
    }

    def _get_value(doctype, name=None, field=None, **kw):
        if doctype == "BOQ Header" and name == "H-A":
            return header_fields.get(field)
        if doctype == "Project" and name == "SYN-PROJECT-A" and field == "company":
            return "SYN-COMPANY-A"
        if doctype == "User" and field == "enabled":
            return 1
        return None

    frappe_mod.db = SimpleNamespace(
        exists=lambda doctype, name=None: (
            doctype == "Correlated Mandate"
            and any(m.get("user") == (name or {}).get("user") for m in (cm, qs))
        )
        or (doctype in ("Company", "BOQ Header") and name in ("SYN-COMPANY-A", "H-A")),
        get_value=_get_value,
        get_single_value=lambda doctype, field: 1 if field in ("enabled", "policy_revision") else None,
        has_column=lambda *a, **kw: True,
    )
    frappe_mod.get_roles = lambda u=None: []
    frappe_mod.local = SimpleNamespace()
    frappe_mod.flags = SimpleNamespace()

    def _decorator(*dargs, **dkwargs):
        if dargs and callable(dargs[0]):
            return dargs[0]
        return lambda fn: fn

    frappe_mod.whitelist = _decorator
    frappe_mod.get_all = lambda doctype, filters=None, fields=None, **kw: (
        [dict(m) for m in (cm, qs) if m.get("user") == (filters or {}).get("user")]
        if doctype == "Correlated Mandate"
        else []
    )
    services = _pkg("construction.services")
    overrides = _pkg("construction.overrides")
    boq_perm = types.ModuleType("construction.overrides.boq_permissions")
    boq_perm.scope_company_allows = lambda company: True
    svc_calls = []

    def _rows(boq_header):
        svc_calls.append(boq_header)
        return [
            {"analysis_name": "AN-1", "boq_item": "ITEM-1", "total_direct_cost": 10.0},
            {"analysis_name": "AN-2", "boq_item": "ITEM-2", "total_direct_cost": 20.0},
            {"analysis_name": "AN-3", "boq_item": "ITEM-3", "total_direct_cost": 30.0},
        ]

    report_svc = types.ModuleType("construction.services.boq_report_service")
    report_svc.get_boq_cost_analysis_summary = _rows
    report_svc.get_resource_requirement_summary = lambda *a, **kw: []
    report_svc.get_boq_item_cost_vs_contract = lambda *a, **kw: []
    report_svc.get_resource_price_history = lambda *a, **kw: []
    report_svc.get_boq_items_missing_analysis = lambda *a, **kw: []
    construction = _pkg("construction")
    construction.services = services
    construction.overrides = overrides
    services.boq_report_service = report_svc
    overrides.boq_permissions = boq_perm
    mapping = {
        "frappe": frappe_mod,
        "construction": construction,
        "construction.services": services,
        "construction.services.boq_report_service": report_svc,
        "construction.overrides": overrides,
        "construction.overrides.boq_permissions": boq_perm,
    }
    with _modules(mapping):
        ev = _load("mandate_evaluator", "construction/services/mandate_evaluator.py", package=services)
        policy = _load("wp05_policy", "construction/services/wp05_policy.py", package=services)
        mapping.update(
            {"construction.services.mandate_evaluator": ev, "construction.services.wp05_policy": policy}
        )
        sys.modules.update(
            {"construction.services.mandate_evaluator": ev, "construction.services.wp05_policy": policy}
        )
        sys.modules["construction.services"] = services
        scope = _load("wp06_scope", "construction/services/wp06_scope.py", package=services)
        sys.modules["construction.services.wp06_scope"] = scope
        services.wp06_scope = scope
        reports = _load("construction_reports", "construction/api/construction_reports.py")

        # QS cannot read commercial cost/margin reports.
        frappe_mod.session.user = "qs@example.invalid"
        try:
            reports.report_view("analysis_summary", company="SYN-COMPANY-A", boq_header="H-A")
            raise AssertionError("QS report_view must deny")
        except PermissionError_:
            pass

        # Contracts Manager permitted control with deterministic pagination.
        frappe_mod.session.user = "cm@example.invalid"
        page1 = reports.report_view(
            "analysis_summary", company="SYN-COMPANY-A", boq_header="H-A", page=1, page_size=2
        )
        assert page1["row_count"] == 3 and len(page1["rows"]) == 2 and page1["has_more"] is True
        page2 = reports.report_view(
            "analysis_summary", company="SYN-COMPANY-A", boq_header="H-A", page=2, page_size=2
        )
        assert [r["analysis_name"] for r in page2["rows"]] == ["AN-3"]
        assert page2["has_more"] is False

        # No exports/file creation for mandate users.
        try:
            reports.report_export("analysis_summary", company="SYN-COMPANY-A", boq_header="H-A")
            raise AssertionError("mandate report_export must deny")
        except PermissionError_:
            pass
        assert svc_calls == ["H-A", "H-A"]


def test_wp06_price_history_totals_pagination_and_export_limit(tmp_path):
    """Interactive totals must not inherit the 2000-row export cap."""
    import json

    class PermissionError_(Exception):
        pass

    all_rows = [
        {
            "name": f"RPH-{i:04d}",
            "company": "SYN-COMPANY-A",
            "project": "SYN-PROJECT-A",
            "rate": float(i),
            "price_date": "2026-02-01",
        }
        for i in range(1, 2006)
    ]
    frappe_mod = types.ModuleType("frappe")
    frappe_mod._ = lambda text, *a, **kw: text
    frappe_mod.PermissionError = PermissionError_
    frappe_mod.ValidationError = type("ValidationError", (Exception,), {})
    frappe_mod.session = SimpleNamespace(user="ordinary@example.invalid", lang="en")
    frappe_mod.throw = lambda msg, exc=None, **kw: (_ for _ in ()).throw((exc or Exception)(msg))
    frappe_mod.get_roles = lambda u=None: []
    frappe_mod.local = SimpleNamespace()
    frappe_mod.flags = SimpleNamespace()
    frappe_mod.db = SimpleNamespace(
        exists=lambda doctype, name=None: doctype == "Company" and name == "SYN-COMPANY-A",
        get_value=lambda *a, **kw: 1,
        get_single_value=lambda *a, **kw: 1,
        has_column=lambda *a, **kw: True,
    )
    native = {"rph": True}
    frappe_mod.has_permission = lambda doctype, ptype="read", doc=None, user=None, throw=False: (
        native["rph"] if doctype == "Resource Price History" else True
    )

    class _Whitelist:
        def __call__(self, *args, **kwargs):
            if args and callable(args[0]):
                return args[0]
            return lambda fn: fn

    frappe_mod.whitelist = _Whitelist()
    files_dir = tmp_path / "private" / "files"
    files_dir.mkdir(parents=True)
    frappe_mod.get_site_path = lambda *parts: str(tmp_path.joinpath(*parts))
    created_file = {}

    def _get_doc(data):
        payload = data or {}
        created_file.clear()
        created_file.update(payload)
        fname = payload.get("file_name")
        file_url = payload.get("file_url") or (f"/private/files/{fname}" if fname else None)
        if "content" in payload and fname:
            (files_dir / fname).write_text(payload["content"], encoding="utf-8")
        return SimpleNamespace(insert=lambda **kw: None, file_url=file_url, file_name=fname)

    frappe_mod.get_doc = _get_doc
    frappe_mod.utils = SimpleNamespace(
        now_datetime=lambda: SimpleNamespace(strftime=lambda fmt: "20260201_000000")
    )
    frappe_mod.get_all = lambda *a, **kw: []

    svc = types.ModuleType("construction.services.boq_report_service")
    svc.get_resource_price_history = lambda **kw: [dict(row) for row in all_rows]
    svc.get_boq_cost_analysis_summary = lambda *a, **kw: []
    svc.get_resource_requirement_summary = lambda *a, **kw: []
    svc.get_boq_item_cost_vs_contract = lambda *a, **kw: []
    svc.get_boq_items_missing_analysis = lambda *a, **kw: []
    services = _pkg("construction.services")
    overrides = _pkg("construction.overrides")
    boq_perm = types.ModuleType("construction.overrides.boq_permissions")
    boq_perm.scope_company_allows = lambda company: True
    scope = types.ModuleType("construction.services.wp06_scope")
    scope.mandate_probe = lambda user=None: False
    scope.deny_unavailable = lambda message=None: (_ for _ in ()).throw(
        PermissionError_(message or "unavailable")
    )
    scope.deny_restricted_output = lambda *a, **kw: False
    scope.filter_price_history_rows = lambda rows, company=None, user=None: rows
    construction = _pkg("construction")
    construction.services = services
    construction.overrides = overrides
    services.boq_report_service = svc
    services.wp06_scope = scope
    overrides.boq_permissions = boq_perm
    mapping = {
        "frappe": frappe_mod,
        "construction": construction,
        "construction.services": services,
        "construction.services.boq_report_service": svc,
        "construction.services.wp06_scope": scope,
        "construction.overrides": overrides,
        "construction.overrides.boq_permissions": boq_perm,
    }
    with _modules(mapping):
        reports = _load("construction_reports_limits", "construction/api/construction_reports.py")
        p1 = reports.report_view("price_history", company="SYN-COMPANY-A", page=1, page_size=2000)
        assert p1["row_count"] == 2005, p1["row_count"]
        assert len(p1["rows"]) == 200 and p1["page_size"] == 200 and p1["has_more"] is True
        p11 = reports.report_view("price_history", company="SYN-COMPANY-A", page=11, page_size=200)
        assert [r["name"] for r in p11["rows"]] == [f"RPH-{i:04d}" for i in range(2001, 2006)]
        assert p11["row_count"] == 2005 and p11["has_more"] is False
        # Export limit is separate: at most 2000 rows, truncated true, total intact.
        exported = reports.report_export("price_history", company="SYN-COMPANY-A")
        assert exported["row_count"] == 2000 and exported["truncated"] is True
        body = json.loads(Path(files_dir / exported["file_name"]).read_text())
        assert len(body["rows"]) == 2000
        assert body["rows"][0]["name"] == "RPH-0001" and body["rows"][-1]["name"] == "RPH-2000"
        # Native per-row permission check is still applied after scope filtering.
        native["rph"] = False
        denied = reports.report_view("price_history", company="SYN-COMPANY-A")
        assert denied["row_count"] == 0 and denied["rows"] == [] and denied["columns"] == []


@contextlib.contextmanager
def _price_history_reports_stack(tmp_path, rows, get_doc_factory):
    """Minimal offline Frappe surface for report_export concurrency/cleanup tests."""
    from pathlib import Path

    class PermissionError_(Exception):
        pass

    files_dir = tmp_path / "private" / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    file_records = {}
    frappe_mod = types.ModuleType("frappe")
    frappe_mod._ = lambda text, *a, **kw: text
    frappe_mod.PermissionError = PermissionError_
    frappe_mod.ValidationError = type("ValidationError", (Exception,), {})
    frappe_mod.session = SimpleNamespace(user="ordinary@example.invalid", lang="en")
    frappe_mod.throw = lambda msg, exc=None, **kw: (_ for _ in ()).throw((exc or Exception)(msg))
    frappe_mod.get_roles = lambda u=None: []
    frappe_mod.local = SimpleNamespace()
    frappe_mod.flags = SimpleNamespace()

    def _exists(doctype, filters=None):
        if doctype == "Company":
            return filters in ("SYN-COMPANY-A", {"name": "SYN-COMPANY-A"})
        if doctype == "File":
            if isinstance(filters, dict):
                return any(
                    all(record.get(key) == value for key, value in filters.items())
                    for record in file_records.values()
                )
            return filters in file_records
        return False

    frappe_mod.db = SimpleNamespace(
        exists=_exists,
        get_value=lambda *a, **kw: 1,
        get_single_value=lambda *a, **kw: 1,
        has_column=lambda *a, **kw: True,
    )
    frappe_mod.has_permission = lambda *a, **kw: True

    class _Whitelist:
        def __call__(self, *args, **kwargs):
            if args and callable(args[0]):
                return args[0]
            return lambda fn: fn

    frappe_mod.whitelist = _Whitelist()
    frappe_mod.get_site_path = lambda *parts: str(tmp_path.joinpath(*parts))
    frappe_mod.get_doc = get_doc_factory(files_dir, file_records)
    frappe_mod.utils = SimpleNamespace(
        now_datetime=lambda: SimpleNamespace(strftime=lambda fmt: "20260201_000000")
    )
    frappe_mod.get_all = lambda *a, **kw: []

    svc = types.ModuleType("construction.services.boq_report_service")
    svc.get_resource_price_history = lambda **kw: [
        dict(row) for row in rows if not kw.get("item_code") or row.get("item_code") == kw.get("item_code")
    ]
    svc.get_boq_cost_analysis_summary = lambda *a, **kw: []
    svc.get_resource_requirement_summary = lambda *a, **kw: []
    svc.get_boq_item_cost_vs_contract = lambda *a, **kw: []
    svc.get_boq_items_missing_analysis = lambda *a, **kw: []
    services = _pkg("construction.services")
    overrides = _pkg("construction.overrides")
    boq_perm = types.ModuleType("construction.overrides.boq_permissions")
    boq_perm.scope_company_allows = lambda company: True
    scope = types.ModuleType("construction.services.wp06_scope")
    scope.mandate_probe = lambda user=None: False
    scope.deny_unavailable = lambda message=None: (_ for _ in ()).throw(
        PermissionError_(message or "unavailable")
    )
    scope.deny_restricted_output = lambda *a, **kw: False
    scope.filter_price_history_rows = lambda rows, company=None, user=None: rows
    construction = _pkg("construction")
    construction.services = services
    construction.overrides = overrides
    services.boq_report_service = svc
    services.wp06_scope = scope
    overrides.boq_permissions = boq_perm
    mapping = {
        "frappe": frappe_mod,
        "construction": construction,
        "construction.services": services,
        "construction.services.boq_report_service": svc,
        "construction.services.wp06_scope": scope,
        "construction.overrides": overrides,
        "construction.overrides.boq_permissions": boq_perm,
    }
    with _modules(mapping):
        reports = _load("construction_reports_export", "construction/api/construction_reports.py")
        yield reports, frappe_mod, Path(files_dir), file_records


def test_wp06_price_history_overlapping_exports_keep_distinct_private_files_and_payloads(tmp_path):
    """Same report/second exports overlap at File insert without sharing staging."""
    import json
    import threading
    from concurrent.futures import ThreadPoolExecutor

    rows = [
        {
            "name": "RPH-A",
            "item_code": "ITEM-A",
            "company": "SYN-COMPANY-A",
            "project": "SYN-PROJECT-A",
            "rate": 111.0,
            "price_date": "2026-02-01",
        },
        {
            "name": "RPH-B",
            "item_code": "ITEM-B",
            "company": "SYN-COMPANY-A",
            "project": "SYN-PROJECT-A",
            "rate": 222.0,
            "price_date": "2026-02-01",
        },
    ]

    def factory(files_dir, file_records):
        lock = threading.Lock()
        barrier = threading.Barrier(2)
        counter = {"n": 0}

        class _FakePrivateFileDoc:
            def __init__(self, data):
                self.data = dict(data or {})
                self.file_name = self.data.get("file_name")
                self.file_url = None
                self.flags = SimpleNamespace()

            def insert(self, **kw):
                barrier.wait(timeout=5)
                fname = self.file_name
                content = self.data.get("content")
                assert content is not None and "file_url" not in self.data
                target = files_dir / fname
                if target.exists():
                    raise FileExistsError(fname)
                target.write_text(content, encoding="utf-8")
                self.file_url = f"/private/files/{fname}"
                with lock:
                    counter["n"] += 1
                    file_records[fname] = {
                        "name": f"file-{counter['n']}",
                        "file_name": fname,
                        "file_url": self.file_url,
                        "content_hash": f"hash-{fname}",
                    }

        return lambda data: _FakePrivateFileDoc(data)

    with _price_history_reports_stack(tmp_path, rows, factory) as (reports, _frappe, files_dir, records):
        tokens = iter(["aaaa11112222", "bbbb33334444"])
        token_lock = threading.Lock()

        def _next_token():
            with token_lock:
                return next(tokens)

        reports._export_token = _next_token
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(
                reports.report_export, "price_history", company="SYN-COMPANY-A", item_code="ITEM-A"
            )
            second = pool.submit(
                reports.report_export, "price_history", company="SYN-COMPANY-A", item_code="ITEM-B"
            )
            out_a = first.result(timeout=10)
            out_b = second.result(timeout=10)

        assert out_a["success"] and out_b["success"]
        assert out_a["file_name"] != out_b["file_name"]
        assert out_a["file_url"] != out_b["file_url"]
        assert out_a["file_name"].startswith("F19_price_history_20260201_000000_")
        assert out_b["file_name"].startswith("F19_price_history_20260201_000000_")
        assert set(records) == {out_a["file_name"], out_b["file_name"]}
        assert sorted(p.name for p in files_dir.iterdir()) == sorted(records)
        body_a = json.loads((files_dir / out_a["file_name"]).read_text(encoding="utf-8"))
        body_b = json.loads((files_dir / out_b["file_name"]).read_text(encoding="utf-8"))
        assert [r["name"] for r in body_a["rows"]] == ["RPH-A"]
        assert [r["name"] for r in body_b["rows"]] == ["RPH-B"]
        assert "RPH-B" not in (files_dir / out_a["file_name"]).read_text(encoding="utf-8")
        assert "RPH-A" not in (files_dir / out_b["file_name"]).read_text(encoding="utf-8")
        # Deleting one export's private file/record does not touch the other.
        (files_dir / out_a["file_name"]).unlink()
        records.pop(out_a["file_name"])
        assert (files_dir / out_b["file_name"]).exists()
        assert (
            json.loads((files_dir / out_b["file_name"]).read_text(encoding="utf-8"))["rows"][0]["name"]
            == "RPH-B"
        )


def test_wp06_price_history_export_failure_cleans_unreferenced_private_file(tmp_path):
    """A failed private File insert leaves no orphan file and re-raises."""
    rows = [
        {
            "name": "RPH-FAIL",
            "item_code": "ITEM-FAIL",
            "company": "SYN-COMPANY-A",
            "project": "SYN-PROJECT-A",
            "rate": 333.0,
            "price_date": "2026-02-01",
        },
    ]
    state = {"use_rollback": True}

    def factory(files_dir, file_records):
        class _FailingPrivateFileDoc:
            def __init__(self, data):
                self.data = dict(data or {})
                self.file_name = self.data.get("file_name")
                self.file_url = None
                self.flags = SimpleNamespace(new_file=False)
                self.on_rollback = self._rollback if state["use_rollback"] else None

            def _rollback(self):
                if self.flags.new_file:
                    leaf = self.file_url.split("/private/files/", 1)[1]
                    (files_dir / leaf).unlink(missing_ok=True)
                    self.flags.new_file = False

            def insert(self, **kw):
                content = self.data.get("content")
                assert content is not None and "file_url" not in self.data
                target = files_dir / self.file_name
                target.write_text(content, encoding="utf-8")
                self.file_url = f"/private/files/{self.file_name}"
                self.flags.new_file = True
                if not state["use_rollback"]:
                    # Simulate failure before File saved its rollback flag/method.
                    self.flags.new_file = False
                raise RuntimeError("simulated File insert failure")

        return lambda data: _FailingPrivateFileDoc(data)

    with _price_history_reports_stack(tmp_path, rows, factory) as (reports, _frappe, files_dir, records):
        tokens = iter(["fail1111aaaa", "fail2222bbbb"])
        reports._export_token = lambda: next(tokens)
        # Path 1: File's own on_rollback removes the newly written blob.
        try:
            reports.report_export("price_history", company="SYN-COMPANY-A", item_code="ITEM-FAIL")
            raise AssertionError("failed File insert must propagate")
        except RuntimeError as exc:
            assert "simulated File insert failure" in str(exc)
        assert list(files_dir.iterdir()) == [] and records == {}
        # Path 2: insert fails before rollback flags exist; fallback removes
        # only the unreferenced private path.
        state["use_rollback"] = False
        try:
            reports.report_export("price_history", company="SYN-COMPANY-A", item_code="ITEM-FAIL")
            raise AssertionError("failed File insert must propagate")
        except RuntimeError as exc:
            assert "simulated File insert failure" in str(exc)
        assert list(files_dir.iterdir()) == [] and records == {}
