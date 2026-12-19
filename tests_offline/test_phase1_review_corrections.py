"""Offline regression vectors for the six pre-application review corrections.

Covers: reconciled parent/replacement scope coverage, period-allocated GM
summary completeness, safe custom-field migration, mandatory WP05 guard
installation, UTC/ordered-transfer cache/session helpers and the atomic
versioned review source contract.
"""

from __future__ import annotations

import ast
import importlib.util
import sys
import types
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]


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


def _frappe_module():
    stub = types.ModuleType("frappe")
    stub.session = SimpleNamespace(user="review-user@example.invalid")
    stub.PermissionError = type("PermissionError", (Exception,), {})
    stub.ValidationError = type("ValidationError", (Exception,), {})
    stub.TimestampMismatchError = type("TimestampMismatchError", (Exception,), {})
    stub._ = lambda message: message
    stub.throw = lambda message, exc=Exception: (_ for _ in ()).throw(exc(message))
    stub.whitelisted = set()
    stub.guest_methods = set()
    stub.xss_safe_methods = set()
    stub.allowed_http_methods_for_whitelisted_func = {}
    stub.flags = SimpleNamespace()
    stub.local = SimpleNamespace()
    stub.log_error = lambda *a, **k: None
    stub.logger = lambda *a, **k: SimpleNamespace(error=lambda *a, **k: None)
    return stub


# ---------------------------------------------------------------------------
# Correction 1: reconciled parent coverage, stored view and replacement chains
# ---------------------------------------------------------------------------


def _load_boq_permissions():
    stub = _frappe_module()
    stub.db = SimpleNamespace(get_value=lambda *a, **k: None, table_exists=lambda *a: True)
    stub.get_all = lambda *a, **k: []
    stub.get_doc = lambda *a, **k: None
    stub.has_permission = lambda *a, **k: True
    stub.get_roles = lambda *a: []
    with _modules({"frappe": stub}):
        module = _load("boq_permissions_review", "construction/overrides/boq_permissions.py")
    module.frappe = stub
    return module, stub


def test_current_and_replacement_parent_chains_are_all_collected():
    module, stub = _load_boq_permissions()
    values = {
        ("IPC Calculation", "IPC-ORIG", "boq_header"): "H-ORIG-IPC",
        ("IPC Calculation", "IPC-REPL", "boq_header"): "H-REPL-IPC",
        ("IPC Contract Certificate", "CERT-ORIG", "lead_boq_header"): "H-ORIG-LEAD",
        ("IPC Contract Certificate", "CERT-REPL", "lead_boq_header"): "H-REPL-LEAD",
        ("BOQ Item", "ITEM-1", "boq_header"): "H-ITEM",
        ("BOQ Structure", "STRUCT-1", "boq_header"): "H-STRUCT",
    }
    members = {
        "CERT-ORIG": [{"boq_header": "H-ORIG-MEMBER"}],
        "CERT-REPL": [{"boq_header": "H-REPL-MEMBER"}],
    }
    stub.db.get_value = lambda dt, name, field, *a, **k: values.get((dt, name, field))

    def get_all(dt, **k):
        rows = members.get(k.get("filters", {}).get("parent"), [])
        if k.get("pluck") == "boq_header":
            return [row["boq_header"] for row in rows]
        return rows

    stub.get_all = get_all

    class Doc:
        doctype = "IPC Adjustment"
        boq_header = "H-DIRECT"
        original_contract_certificate = "CERT-ORIG"
        original_ipc_calculation = "IPC-ORIG"
        replacement_contract_certificate = "CERT-REPL"
        replacement_ipc_calculation = "IPC-REPL"
        affected_boq_items = [{"boq_header": "H-AFFECTED"}]
        boq_item = "ITEM-1"
        structure = "STRUCT-1"

        def get(self, key, default=None):
            return getattr(self, key, default)

    doc = Doc()
    assert module._headers(doc) == {
        "H-DIRECT",
        "H-ORIG-LEAD",
        "H-ORIG-MEMBER",
        "H-ORIG-IPC",
        "H-REPL-LEAD",
        "H-REPL-MEMBER",
        "H-REPL-IPC",
        "H-AFFECTED",
        "H-ITEM",
        "H-STRUCT",
    }


def test_stored_parent_coverage_and_mixed_scope_deny_with_locking_read():
    module, stub = _load_boq_permissions()

    class StoredDoc:
        doctype = "IPC Adjustment"

        def __init__(self, **fields):
            for key, value in fields.items():
                setattr(self, key, value)

        def get(self, key, default=None):
            return getattr(self, key, default)

        def is_new(self):
            return False

    stored_docs = {
        "ADJ": StoredDoc(
            boq_header="H-STORED",
            replacement_contract_certificate="CERT-REPL",
        )
    }
    calls = {"get_doc": [], "headers": [], "permissions": []}

    class Doc:
        doctype = "IPC Adjustment"
        name = "ADJ"
        boq_header = "H-DIRECT"
        original_contract_certificate = "CERT-ORIG"

        def __init__(self, flags):
            self.flags = flags

        def is_new(self):
            return False

        def get(self, key, default=None):
            return getattr(self, key, default)

    def get_doc(doctype, name, **kwargs):
        calls["get_doc"].append((doctype, name, kwargs))
        return stored_docs[name]

    stub.get_doc = get_doc
    stub.db.get_value = lambda dt, name, field, *a, **k: {
        ("IPC Contract Certificate", "CERT-ORIG", "lead_boq_header"): "H-ORIG-LEAD",
        ("IPC Contract Certificate", "CERT-REPL", "lead_boq_header"): "H-REPL-LEAD",
    }.get((dt, name, field))

    def get_all(dt, **k):
        rows = [{"boq_header": "H-REPL-MEMBER"}] if k.get("filters", {}).get("parent") == "CERT-REPL" else []
        if k.get("pluck") == "boq_header":
            return [row["boq_header"] for row in rows]
        return rows

    stub.get_all = get_all
    module._mandate_probe = lambda user: (None, False)
    module._scope_allows = lambda headers, user: calls["headers"].append(set(headers)) or True
    module._has_whole_ipc_wbs_visibility = lambda doc, headers, user: True

    allowed = {"H-DIRECT", "H-ORIG-LEAD", "H-STORED", "H-REPL-LEAD", "H-REPL-MEMBER"}

    def has_permission(doctype, ptype, doc=None, user=None):
        calls["permissions"].append((ptype, doc))
        return doc in allowed

    stub.has_permission = has_permission
    doc = Doc(SimpleNamespace(for_update=True))
    assert module.has_boq_parent_permission(doc, "read", user="u@example.invalid") is True
    assert calls["get_doc"][0][2].get("for_update") is True
    assert {"H-DIRECT", "H-ORIG-LEAD", "H-STORED", "H-REPL-LEAD", "H-REPL-MEMBER"} <= calls["headers"][0]
    assert {d for _p, d in calls["permissions"]} == {
        "H-DIRECT",
        "H-ORIG-LEAD",
        "H-STORED",
        "H-REPL-LEAD",
        "H-REPL-MEMBER",
    }

    # Concurrent committed reassignment: the stored/locked view has a new
    # parent header the caller cannot read, so the whole mixed chain denies.
    allowed = {"H-DIRECT", "H-ORIG-LEAD", "H-REPL-LEAD"}
    stored_docs["ADJ"] = StoredDoc(boq_header="H-REASSIGNED")
    calls["permissions"].clear()
    assert module.has_boq_parent_permission(doc, "read", user="u@example.invalid") is False
    assert "H-REASSIGNED" in {d for _p, d in calls["permissions"]}


# ---------------------------------------------------------------------------
# Correction 2: period-specific, allocated, complete GM summary
# ---------------------------------------------------------------------------


def _load_gm_function():
    policy = _load("wp05_policy_review", "construction/services/wp05_policy.py")
    source = (ROOT / "construction/api/wp05_api.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "get_gm_summary")
    fn.decorator_list = []
    audits = []
    ev = SimpleNamespace(
        active_mandates=lambda user: [{"template_id": "owner-gm-oversight", "mandate_id": "M"}],
        mandate_covers_dims=lambda *a, **k: True,
        evaluate_against=lambda *a, **k: {"allowed": True},
        current_policy_revision=lambda: 1,
        _now=lambda: "2026-12-15 12:00:00",
    )
    namespace = {
        "Decimal": Decimal,
        "InvalidOperation": __import__("decimal").InvalidOperation,
        "policy": policy,
        "_no_store": lambda: None,
        "_require_evaluator": lambda: ev,
        "_deny_audited": lambda *a, **k: (_ for _ in ()).throw(AssertionError(a)),
        "_single_mandate_decision": lambda *a, **k: {"allowed": True},
        "_audit": lambda *a, **k: audits.append((a, k)),
        "_approved_progress_pct": lambda project, period_end=None: 62.5,
        "frappe": None,
    }
    exec(
        compile(ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[])), "gm_summary", "exec"),
        namespace,
    )
    return namespace["get_gm_summary"], audits


class _GMData:
    def __init__(self):
        self.headers = {"H-A": "A", "H-B": "B"}
        self.projects = {"A": "X", "B": "X"}
        self.companies = {"X": "EGP"}
        self.certs = {}
        self.invoices = {}
        self.payments = {}
        self.releases = {}

    def add_cert(self, name, **over):
        cert = {
            "name": name,
            "project": "A",
            "company": "X",
            "status": "Commercial Approved",
            "ipc_period_start": "2026-02-01",
            "ipc_period_end": "2026-02-28",
            "closing_balances_snapshotted": 1,
            "approved_net_payable": 158200,
            "closing_initial_retention_balance_snapshot": 10000,
            "closing_advance_balance_snapshot": 4000,
            "invoicing_status": "Invoiced",
            "linked_sales_invoice": f"SI-{name}",
            "customer": "CUST-A",
            "currency": "EGP",
            "financial_summary": [
                {"component_type": "Gross Certified Work (Original)", "approved_amount": 180000},
                {"component_type": "Gross Certified Work (Variations)", "approved_amount": 0},
                {"component_type": "Gross Certified Value (Total)", "approved_amount": 180000},
            ],
            "_members": [{"boq_header": "H-A", "ipc_calculation": f"IPC-{name}"}],
        }
        cert.update(over)
        self.certs[name] = cert
        return cert

    def add_invoice(self, name, **over):
        doc = {
            "name": name,
            "docstatus": 1,
            "status": "Paid",
            "company": "X",
            "project": "A",
            "customer": "CUST-A",
            "currency": "EGP",
            "grand_total": 205200,
        }
        doc.update(over)
        self.invoices[name] = doc
        return doc

    def add_payment(self, name, references, **over):
        doc = {
            "name": name,
            "docstatus": 1,
            "status": "Submitted",
            "payment_type": "Receive",
            "party_type": "Customer",
            "party": "CUST-A",
            "paid_from_account_currency": "EGP",
            "paid_to_account_currency": "EGP",
            "posting_date": "2026-02-03",
            "paid_amount": 100000,
            "project": "A",
            "company": "X",
            "references": references,
        }
        doc.update(over)
        self.payments[name] = doc
        return doc

    def add_release(self, name, **over):
        doc = {
            "name": name,
            "project": "A",
            "company": "X",
            "status": "Approved",
            "settlement_state": "Not Settled",
            "release_amount": 4000,
            "posting_date": "2026-02-28",
            "eligibility_date": "2026-02-28",
            "currency": "EGP",
        }
        doc.update(over)
        self.releases[name] = doc
        return doc

    def frappe_stub(self):
        data = self
        stub = _frappe_module()
        stub.session = SimpleNamespace(user="syn-owner-gm-01@example.invalid")

        def exists(dt, name):
            if dt in ("Project", "BOQ Header"):
                return True
            if dt == "Sales Invoice":
                return name in data.invoices
            return True

        def get_value(dt, name, field, *a, **k):
            if dt == "Project":
                return data.projects.get(name)
            if dt == "BOQ Header":
                return data.headers.get(name)
            if dt == "Company":
                return data.companies.get(name)
            return None

        def get_doc(dt, name, **k):
            if dt == "IPC Contract Certificate":
                return data.certs[name]
            if dt == "Sales Invoice":
                return data.invoices[name]
            raise AssertionError((dt, name))

        def match(row, filters):
            for key, value in (filters or {}).items():
                if isinstance(value, list) and value and value[0] == "in":
                    if row.get(key) not in value[1]:
                        return False
                elif row.get(key) != value:
                    return False
            return True

        def get_all(dt, filters=None, fields=None, **k):
            if dt == "IPC Contract Certificate":
                return [dict(c) for c in data.certs.values() if match(c, filters)]
            if dt == "IPC Contract Certificate Member":
                parent = (filters or {}).get("parent")
                cert = data.certs.get(parent)
                return list(cert["_members"]) if cert else []
            if dt == "Payment Entry":
                return [dict(p) for p in data.payments.values() if match(p, filters)]
            if dt == "Payment Entry Reference":
                parent = (filters or {}).get("parent")
                return list(data.payments[parent].get("references") or [])
            if dt == "Contract Held-Fund Release":
                return [dict(r) for r in data.releases.values() if match(r, filters)]
            raise AssertionError(dt)

        stub.db = SimpleNamespace(exists=exists, get_value=get_value)
        stub.get_doc = get_doc
        stub.get_all = get_all
        return stub


def _gm_call():
    fn, audits = _load_gm_function()
    data = _GMData()
    data.add_cert("CERT-A")
    data.add_invoice("SI-CERT-A", grand_total=205200)
    data.add_payment(
        "PE-A",
        [{"reference_doctype": "Sales Invoice", "reference_name": "SI-CERT-A", "allocated_amount": 100000}],
    )
    data.add_release("REL-A")
    return fn, audits, data


def test_gm_summary_exact_period_allocated_row_and_exclusions():
    fn, audits, data = _gm_call()
    stub = data.frappe_stub()
    namespace = fn.__globals__
    namespace["frappe"] = stub
    row = fn("A", "2026-02-01", "2026-02-28")["rows"][0]
    assert row["complete"] is True
    assert row["certified_gross_work"] == 180000.0
    assert row["billed_incl_tax"] == 205200.0
    assert row["net_payable"] == 158200.0
    assert row["collected_cash"] == 100000.0
    assert row["net_payable_outstanding"] == 58200.0
    assert row["retention_held_pool_closing"] == 10000.0
    assert row["unrecovered_advance_remaining"] == 4000.0
    assert row["retention_released_pending"] == 4000.0
    assert row["retention_released_collected"] == 0.0

    # Draft supplier payment outside the period cannot change totals.
    data.add_payment(
        "PE-DRAFT-PAY",
        [],
        paid_amount=9000,
        docstatus=0,
        status="Draft",
        payment_type="Pay",
        party_type="Supplier",
        posting_date="2026-01-05",
    )
    # Unallocated customer receipt, unrelated invoice allocation and out-of-period
    # receipt are all excluded.
    data.add_payment("PE-UNALLOC", [], paid_amount=7000)
    data.add_invoice("SI-OTHER", grand_total=50000)
    data.add_payment(
        "PE-UNRELATED",
        [{"reference_doctype": "Sales Invoice", "reference_name": "SI-OTHER", "allocated_amount": 7000}],
    )
    data.add_payment(
        "PE-OLD",
        [{"reference_doctype": "Sales Invoice", "reference_name": "SI-CERT-A", "allocated_amount": 5000}],
        posting_date="2026-01-15",
    )
    # Retention release outside the period is excluded; a settled in-period
    # release is reported separately, never merged into customer cash.
    data.add_release("REL-OLD", posting_date="2026-01-20", eligibility_date="2026-01-20", release_amount=999)
    data.add_release("REL-SETTLED", settlement_state="Settled", release_amount=500)
    row2 = fn("A", "2026-02-01", "2026-02-28")["rows"][0]
    assert row2["complete"] is True
    for field in (
        "certified_gross_work",
        "billed_incl_tax",
        "net_payable",
        "collected_cash",
        "net_payable_outstanding",
        "retention_held_pool_closing",
        "unrecovered_advance_remaining",
    ):
        assert row2[field] == row[field], field
    assert row2["retention_released_pending"] == 4000.0
    assert row2["retention_released_collected"] == 500.0


def test_gm_summary_multiple_certificates_and_incomplete_withholds():
    fn, audits, data = _gm_call()
    stub = data.frappe_stub()
    fn.__globals__["frappe"] = stub
    # Second eligible certificate for the same project/period.
    data.add_cert(
        "CERT-B",
        approved_net_payable=79100,
        closing_initial_retention_balance_snapshot=4500,
        closing_advance_balance_snapshot=2000,
        linked_sales_invoice="SI-CERT-B",
        financial_summary=[{"component_type": "Gross Certified Value (Total)", "approved_amount": 90000}],
    )
    data.add_invoice("SI-CERT-B", grand_total=102600)
    data.add_payment(
        "PE-B",
        [{"reference_doctype": "Sales Invoice", "reference_name": "SI-CERT-B", "allocated_amount": 50000}],
    )
    # Mixed-scope certificate is not eligible and must not poison the row.
    data.add_cert(
        "CERT-MIXED",
        _members=[
            {"boq_header": "H-A", "ipc_calculation": "IPC-M"},
            {"boq_header": "H-B", "ipc_calculation": "IPC-M2"},
        ],
        linked_sales_invoice="SI-MIXED",
        financial_summary=[{"component_type": "Gross Certified Value (Total)", "approved_amount": 270000}],
    )
    data.add_invoice("SI-MIXED")
    row = fn("A", "2026-02-01", "2026-02-28")["rows"][0]
    assert row["complete"] is True
    assert row["certified_gross_work"] == 270000.0
    assert row["billed_incl_tax"] == 307800.0
    assert row["net_payable"] == 237300.0
    assert row["collected_cash"] == 150000.0
    assert row["net_payable_outstanding"] == 87300.0
    assert row["retention_held_pool_closing"] == 14500.0
    assert row["unrecovered_advance_remaining"] == 6000.0

    # Any missing snapshot/movement proof withholds every total.
    data.certs["CERT-B"]["closing_balances_snapshotted"] = 0
    incomplete = fn("A", "2026-02-01", "2026-02-28")["rows"][0]
    assert incomplete["complete"] is False and incomplete["retry_required"] is True
    for field in (
        "certified_gross_work",
        "billed_incl_tax",
        "net_payable",
        "collected_cash",
        "net_payable_outstanding",
        "retention_held_pool_closing",
        "unrecovered_advance_remaining",
    ):
        assert field not in incomplete
    data.certs["CERT-B"]["closing_balances_snapshotted"] = 1
    data.payments["PE-A"]["docstatus"] = 0  # draft receipt no longer counts
    data.payments["PE-B"]["docstatus"] = 0
    del data.certs["CERT-B"]
    incomplete = fn("A", "2026-02-01", "2026-02-28")["rows"][0]
    assert incomplete["complete"] is False


def test_gm_summary_requires_invoice_evidence_not_default_vat_rate():
    fn, audits, data = _gm_call()
    stub = data.frappe_stub()
    fn.__globals__["frappe"] = stub
    # Actual billed invoice total is used, not gross * 14%.
    data.invoices["SI-CERT-A"]["grand_total"] = 210000
    row = fn("A", "2026-02-01", "2026-02-28")["rows"][0]
    assert row["complete"] is True and row["billed_incl_tax"] == 210000.0
    # Missing invoice link for an "Invoiced" certificate withholds rather than
    # inferring a 14% rate.
    data.certs["CERT-A"]["linked_sales_invoice"] = None
    data.certs["CERT-A"]["vat_rate_pct_snapshot"] = 14
    incomplete = fn("A", "2026-02-01", "2026-02-28")["rows"][0]
    assert incomplete["complete"] is False
    # Draft linked invoice is not billed evidence.
    data.certs["CERT-A"]["linked_sales_invoice"] = "SI-CERT-A"
    data.invoices["SI-CERT-A"]["docstatus"] = 0
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    # Missing period movement / no eligible certificate withholds.
    assert fn("A", "2026-03-01", "2026-03-31")["rows"][0]["complete"] is False


def test_gm_summary_duplicate_shared_invoice_evidence_withholds():
    fn, audits, data = _gm_call()
    stub = data.frappe_stub()
    fn.__globals__["frappe"] = stub
    # A second eligible certificate pointing at the same submitted invoice is
    # duplicate/shared evidence: fail closed instead of double-counting billed.
    data.add_cert(
        "CERT-B",
        linked_sales_invoice="SI-CERT-A",
        approved_net_payable=79100,
        closing_initial_retention_balance_snapshot=4500,
        closing_advance_balance_snapshot=2000,
        financial_summary=[{"component_type": "Gross Certified Value (Total)", "approved_amount": 90000}],
    )
    incomplete = fn("A", "2026-02-01", "2026-02-28")["rows"][0]
    assert incomplete["complete"] is False
    assert "billed_incl_tax" not in incomplete
    assert "certified_gross_work" not in incomplete


def test_gm_summary_financial_summary_components_must_reconcile_to_total():
    fn, audits, data = _gm_call()
    stub = data.frappe_stub()
    fn.__globals__["frappe"] = stub
    base_summary = [
        {"component_type": "Gross Certified Work (Original)", "approved_amount": 180000},
        {"component_type": "Gross Certified Work (Variations)", "approved_amount": 0},
        {"component_type": "Gross Certified Value (Total)", "approved_amount": 180000},
    ]
    # Reviewer reproducer: original=1 while total remains 180000 must withhold.
    data.certs["CERT-A"]["financial_summary"] = [
        {"component_type": "Gross Certified Work (Original)", "approved_amount": 1},
        {"component_type": "Gross Certified Work (Variations)", "approved_amount": 0},
        {"component_type": "Gross Certified Value (Total)", "approved_amount": 180000},
    ]
    incomplete = fn("A", "2026-02-01", "2026-02-28")["rows"][0]
    assert incomplete["complete"] is False and "certified_gross_work" not in incomplete

    # Components without a total row withhold; duplicate component rows withhold.
    data.certs["CERT-A"]["financial_summary"] = base_summary[:2]
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.certs["CERT-A"]["financial_summary"] = [
        *base_summary,
        {"component_type": "Gross Certified Value (Total)", "approved_amount": 180000},
    ]
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.certs["CERT-A"]["financial_summary"] = [
        *base_summary,
        {"component_type": "VAT Added", "approved_amount": 25200},
        {"component_type": "VAT Added", "approved_amount": 25200},
    ]
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False

    # A contradictory Approved Net Payable row also withholds.
    data.certs["CERT-A"]["financial_summary"] = [
        {"component_type": "Gross Certified Work (Original)", "approved_amount": 180000},
        {"component_type": "Gross Certified Work (Variations)", "approved_amount": 0},
        {"component_type": "Gross Certified Value (Total)", "approved_amount": 180000},
        {"component_type": "Approved Net Payable", "approved_amount": 999},
    ]
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False

    # Reconciled component evidence is accepted; original+total with no
    # variations also reconciles when the amounts agree.
    data.certs["CERT-A"]["financial_summary"] = [
        {"component_type": "Gross Certified Work (Original)", "approved_amount": 170000},
        {"component_type": "Gross Certified Work (Variations)", "approved_amount": 10000},
        {"component_type": "Gross Certified Value (Total)", "approved_amount": 180000},
        {"component_type": "Approved Net Payable", "approved_amount": 158200},
    ]
    row = fn("A", "2026-02-01", "2026-02-28")["rows"][0]
    assert row["complete"] is True and row["certified_gross_work"] == 180000.0
    data.certs["CERT-A"]["financial_summary"] = [
        {"component_type": "Gross Certified Work (Original)", "approved_amount": 180000},
        {"component_type": "Gross Certified Value (Total)", "approved_amount": 180000},
    ]
    row = fn("A", "2026-02-01", "2026-02-28")["rows"][0]
    assert row["complete"] is True and row["certified_gross_work"] == 180000.0


def test_gm_summary_verifies_payment_allocation_party_and_currency():
    fn, audits, data = _gm_call()
    stub = data.frappe_stub()
    fn.__globals__["frappe"] = stub
    # Wrong party on an allocated submitted receipt must fail closed.
    data.payments["PE-A"]["party"] = "CUST-B"
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.payments["PE-A"]["party"] = "CUST-A"
    # Wrong, missing or contradictory receivable currency must fail closed.
    data.payments["PE-A"]["paid_from_account_currency"] = "USD"
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.payments["PE-A"]["paid_from_account_currency"] = ""
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.payments["PE-A"]["paid_from_account_currency"] = "EGP"
    data.payments["PE-A"]["currency"] = "USD"
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.payments["PE-A"].pop("currency", None)
    # Invoice/certificate currency and party contradictions or missing evidence withhold.
    original_currency = data.invoices["SI-CERT-A"]["currency"]
    data.invoices["SI-CERT-A"]["currency"] = ""
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.invoices["SI-CERT-A"]["currency"] = "USD"
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.invoices["SI-CERT-A"]["currency"] = original_currency
    data.invoices["SI-CERT-A"]["party_account_currency"] = "USD"
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.invoices["SI-CERT-A"].pop("party_account_currency", None)
    data.certs["CERT-A"]["currency"] = "USD"
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.certs["CERT-A"]["currency"] = ""
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.certs["CERT-A"]["currency"] = original_currency
    original_customer = data.invoices["SI-CERT-A"]["customer"]
    data.invoices["SI-CERT-A"]["customer"] = ""
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.invoices["SI-CERT-A"]["customer"] = original_customer
    cert_customer = data.certs["CERT-A"]["customer"]
    data.certs["CERT-A"]["customer"] = ""
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.certs["CERT-A"]["customer"] = cert_customer
    # Duplicate allocation rows to the same invoice within one receipt withhold.
    data.payments["PE-A"]["references"].append(
        {"reference_doctype": "Sales Invoice", "reference_name": "SI-CERT-A", "allocated_amount": 1}
    )
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.payments["PE-A"]["references"].pop()
    # Unrelated allocations with another party/currency stay excluded.
    data.add_invoice("SI-OTHER", grand_total=50000)
    data.add_payment(
        "PE-UNRELATED-MISMATCH",
        [{"reference_doctype": "Sales Invoice", "reference_name": "SI-OTHER", "allocated_amount": 7000}],
        party="CUST-B",
        paid_from_account_currency="USD",
    )
    row = fn("A", "2026-02-01", "2026-02-28")["rows"][0]
    assert row["complete"] is True and row["collected_cash"] == 100000.0


def test_gm_summary_enforces_single_governed_reporting_currency():
    fn, audits, data = _gm_call()
    stub = data.frappe_stub()
    fn.__globals__["frappe"] = stub
    incomplete_fields = (
        "billed_incl_tax",
        "certified_gross_work",
        "net_payable",
        "collected_cash",
        "net_payable_outstanding",
        "retention_held_pool_closing",
        "unrecovered_advance_remaining",
        "retention_released_collected",
        "retention_released_pending",
    )

    # Reviewer reproducer: an eligible USD certificate/invoice mixed with the
    # EGP project must withhold rather than sum 205200 + 205200 = 410400.
    data.add_cert(
        "CERT-B",
        currency="USD",
        linked_sales_invoice="SI-CERT-B",
        financial_summary=[{"component_type": "Gross Certified Value (Total)", "approved_amount": 180000}],
    )
    data.add_invoice("SI-CERT-B", currency="USD", party_account_currency="USD", grand_total=205200)
    mixed = fn("A", "2026-02-01", "2026-02-28")["rows"][0]
    assert mixed["complete"] is False and mixed["retry_required"] is True
    for field in incomplete_fields:
        assert field not in mixed, field
    del data.certs["CERT-B"]
    del data.invoices["SI-CERT-B"]

    # Missing/ambiguous governed reporting currency withholds.
    for bad in (None, "", "  "):
        data.companies["X"] = bad
        missing = fn("A", "2026-02-01", "2026-02-28")["rows"][0]
        assert missing["complete"] is False and "billed_incl_tax" not in missing
    data.companies["X"] = "EGP"

    # Certificate currency must match the governed reporting currency.
    data.certs["CERT-A"]["currency"] = "USD"
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.certs["CERT-A"]["currency"] = "EGP"

    # Invoice currency must match the governed reporting currency.
    data.invoices["SI-CERT-A"]["currency"] = "USD"
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.invoices["SI-CERT-A"]["currency"] = "EGP"

    # Allocated payment receivable and settlement currencies must both match
    # the governed reporting currency (no FX conversion).
    data.payments["PE-A"]["paid_from_account_currency"] = "USD"
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.payments["PE-A"]["paid_from_account_currency"] = "EGP"
    data.payments["PE-A"]["paid_to_account_currency"] = "USD"
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.payments["PE-A"]["paid_to_account_currency"] = "EGP"

    # Retention release currency must be present and match reporting currency.
    release_currency = data.releases["REL-A"].pop("currency")
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.releases["REL-A"]["currency"] = "USD"
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is False
    data.releases["REL-A"]["currency"] = release_currency

    # A different governed reporting currency (USD) succeeds when every
    # aggregated document uses that same currency; no hardcoded EGP.
    data.companies["X"] = "USD"
    data.certs["CERT-A"]["currency"] = "USD"
    data.invoices["SI-CERT-A"]["currency"] = "USD"
    data.payments["PE-A"]["paid_from_account_currency"] = "USD"
    data.payments["PE-A"]["paid_to_account_currency"] = "USD"
    data.releases["REL-A"]["currency"] = "USD"
    usd = fn("A", "2026-02-01", "2026-02-28")["rows"][0]
    assert usd["complete"] is True
    assert usd["certified_gross_work"] == 180000.0
    assert usd["billed_incl_tax"] == 205200.0
    assert usd["collected_cash"] == 100000.0
    assert usd["net_payable_outstanding"] == 58200.0
    assert usd["retention_held_pool_closing"] == 10000.0


def test_gm_summary_passes_period_cutoff_and_legacy_stub_compatibility():
    fn, audits, data = _gm_call()
    stub = data.frappe_stub()
    fn.__globals__["frappe"] = stub
    calls = []
    fn.__globals__["_approved_progress_pct"] = (
        lambda project, period_end=None: calls.append((project, period_end)) or 62.5
    )
    row = fn("A", "2026-02-01", "2026-02-28")["rows"][0]
    assert row["complete"] is True and calls == [("A", "2026-02-28")]
    # Existing one-argument stubs remain compatible.
    fn.__globals__["_approved_progress_pct"] = lambda project: 62.5
    assert fn("A", "2026-02-01", "2026-02-28")["rows"][0]["complete"] is True
    fn.__globals__["_approved_progress_pct"] = lambda project, period_end=None: None
    incomplete = fn("A", "2026-02-01", "2026-02-28")["rows"][0]
    assert incomplete["complete"] is False and "certified_gross_work" not in incomplete


# ---------------------------------------------------------------------------
# Correction 2b: cutoff-aware, ordered, unit-safe approved progress
# ---------------------------------------------------------------------------


def _load_progress_function():
    source = (ROOT / "construction/api/wp05_api.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    functions = [
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name in ("_float", "_approved_progress_pct")
    ]
    for fn in functions:
        fn.decorator_list = []
    namespace = {
        "Decimal": Decimal,
        "InvalidOperation": __import__("decimal").InvalidOperation,
        "frappe": None,
    }
    exec(
        compile(ast.fix_missing_locations(ast.Module(body=functions, type_ignores=[])), "progress", "exec"),
        namespace,
    )
    return namespace["_approved_progress_pct"]


class _ProgressData:
    def __init__(self):
        self.headers = ["H-A"]
        self.items = [{"name": "I1", "boq_header": "H-A", "quantity": 100.0, "unit": "m"}]
        self.measurements = []
        self.lines = {}

    def add_pm(self, name, measurement_date, cutoff=None, **over):
        row = {
            "name": name,
            "measurement_date": measurement_date,
            "period_cutoff_date": cutoff or measurement_date,
            "qs_accepted_on": None,
            "imported_on": None,
            "creation": "2026-12-15 12:00:00",
        }
        row.update(over)
        self.measurements.append(row)
        return row

    def set_lines(self, parent, lines):
        cooked = []
        for idx, line in enumerate(lines, 1):
            item = {"idx": idx, **line}
            cooked.append(item)
        self.lines[parent] = cooked

    def frappe_stub(self):
        data = self
        stub = _frappe_module()

        def get_all(dt, filters=None, fields=None, pluck=None, **kwargs):
            filters = filters or {}
            if dt == "BOQ Header":
                names = data.headers if filters.get("project") == "A" else []
                return names if pluck else [{"name": n} for n in names]
            if dt == "BOQ Item":
                headers = filters.get("boq_header")
                if isinstance(headers, list) and headers and headers[0] == "in":
                    headers = headers[1]
                rows = [dict(i) for i in data.items if i.get("boq_header") in (headers or [])]
                return rows
            if dt == "Progress Measurement":
                return [
                    dict(m)
                    for m in data.measurements
                    if filters.get("status", "Accepted") == "Accepted" and filters.get("project", "A") == "A"
                ]
            if dt == "Progress Measurement Line":
                parent = filters.get("parent")
                return [dict(l) for l in data.lines.get(parent, [])]
            raise AssertionError(dt)

        stub.get_all = get_all
        return stub


def test_approved_progress_respects_cutoff_and_downward_corrections_deterministically():
    fn = _load_progress_function()
    data = _ProgressData()
    data.add_pm("PM-BASE", "2026-02-15")
    data.set_lines("PM-BASE", [{"boq_item": "I1", "period_qty_delta": 40, "resulting_cumulative_qty": 40}])
    fn.__globals__["frappe"] = data.frappe_stub()
    assert fn("A", "2026-02-28") == 40.0

    # Future accepted measurement is excluded from the requested cutoff.
    data.add_pm("PM-FUTURE", "2026-03-10")
    data.set_lines("PM-FUTURE", [{"boq_item": "I1", "period_qty_delta": 30, "resulting_cumulative_qty": 70}])
    assert fn("A", "2026-02-28") == 40.0
    assert fn("A", "2026-03-31") == 70.0

    # Downward correction reduces approved progress (never max-resulting only).
    data.add_pm("PM-CORR", "2026-02-20", cutoff="2026-02-28")
    data.set_lines("PM-CORR", [{"boq_item": "I1", "period_qty_delta": -15, "resulting_cumulative_qty": 25}])
    assert fn("A", "2026-02-28") == 25.0
    data.measurements.reverse()
    assert fn("A", "2026-02-28") == 25.0

    # Same-date records resolve deterministically by cutoff/date/name.
    data.add_pm("PM-DELTA-A", "2026-02-20", cutoff="2026-02-28")
    data.set_lines("PM-DELTA-A", [{"boq_item": "I1", "period_qty_delta": 10, "resulting_cumulative_qty": 35}])
    data.add_pm("PM-DELTA-B", "2026-02-20", cutoff="2026-02-28")
    data.set_lines("PM-DELTA-B", [{"boq_item": "I1", "period_qty_delta": -5, "resulting_cumulative_qty": 30}])
    assert fn("A", "2026-02-28") == 30.0
    data.measurements.reverse()
    assert fn("A", "2026-02-28") == 30.0
    data.measurements[:] = [m for m in data.measurements if m["name"] not in ("PM-DELTA-A", "PM-DELTA-B")]

    # Legacy rows carrying only resulting_cumulative_qty reconcile sequentially
    # in deterministic cutoff/date/name order.
    data.set_lines("PM-BASE", [{"boq_item": "I1", "resulting_cumulative_qty": 40}])
    data.set_lines("PM-CORR", [{"boq_item": "I1", "resulting_cumulative_qty": 25}])
    data.set_lines("PM-FUTURE", [{"boq_item": "I1", "resulting_cumulative_qty": 55}])
    assert fn("A", "2026-02-28") == 25.0
    # Duplicate measurement rows fail closed.
    duplicate = dict(data.measurements[0])
    data.measurements.append(duplicate)
    assert fn("A", "2026-02-28") is None


def test_approved_progress_refuses_heterogeneous_units_without_governed_weights():
    fn = _load_progress_function()
    data = _ProgressData()
    data.items = [
        {"name": "I1", "boq_header": "H-A", "quantity": 100.0, "unit": "m"},
        {"name": "I2", "boq_header": "H-A", "quantity": 100.0, "unit": "m2"},
    ]
    data.add_pm("PM-BASE", "2026-02-15")
    data.set_lines(
        "PM-BASE",
        [
            {"boq_item": "I1", "period_qty_delta": 50, "resulting_cumulative_qty": 50},
            {"boq_item": "I2", "period_qty_delta": 25, "resulting_cumulative_qty": 25},
        ],
    )
    fn.__globals__["frappe"] = data.frappe_stub()
    assert fn("A", "2026-02-28") is None
    # Blank vs resolved unit is also ambiguous without governed weights.
    data.items[1]["unit"] = ""
    assert fn("A", "2026-02-28") is None
    # Homogeneous units still compute the quantity percentage.
    data.items[1]["unit"] = "m"
    assert fn("A", "2026-02-28") == 37.5


# ---------------------------------------------------------------------------
# Correction 3: custom-field ownership/type safety and idempotent migration
# ---------------------------------------------------------------------------


class _FieldStore:
    def __init__(self, native_fields=()):
        self.docs = {}
        self.native = {
            name: SimpleNamespace(fieldname=name, **meta) for name, meta in dict(native_fields).items()
        }
        self.created = []
        self.saved = []

    def add(self, dt, fieldname, **attrs):
        doc = SimpleNamespace(
            dt=dt,
            fieldname=fieldname,
            fieldtype="Data",
            label=fieldname,
            options=None,
            insert_after=None,
            no_copy=0,
            module=None,
            save=self._saver(doc_holder := [None]),
        )
        doc._name = f"{dt}-{fieldname}"
        for k, v in attrs.items():
            setattr(doc, k, v)
        doc._save = lambda: self.saved.append(doc._name)
        doc.save = lambda **kw: self._save_doc(doc)
        doc_holder[0] = doc
        self.docs[doc._name] = doc
        return doc

    def _saver(self, holder):
        return lambda **kw: self._save_doc(holder[0])

    def _save_doc(self, doc):
        self.saved.append(doc._name)

    def metadata(self):
        return sorted(
            (
                d.dt,
                d.fieldname,
                d.fieldtype,
                d.label,
                d.options,
                d.insert_after,
                int(d.no_copy or 0),
                d.module,
            )
            for d in self.docs.values()
        )


def _load_dimensions(store, native_fields=()):
    stub = _frappe_module()
    stub.db = SimpleNamespace(
        exists=lambda dt, name=None: (
            (dt == "DocType" and name in ("Custom Field", "BOQ Header"))
            or (dt in ("Custom Field", "BOQ Header"))
        ),
    )
    meta = SimpleNamespace(
        has_field=lambda fieldname: fieldname in store.native,
        fields=list(store.native.values()),
    )
    stub.get_meta = lambda dt, cached=False: meta
    stub.clear_cache = lambda **k: None

    def tripwire_get_value(dt, filters, field="name"):
        return next(
            (
                n
                for n, d in store.docs.items()
                if d.dt == filters.get("dt") and d.fieldname == filters.get("fieldname")
            ),
            None,
        )

    stub.db.get_value = tripwire_get_value

    def create_custom_field(doctype, df, ignore_validate=False):
        name = f"{doctype}-{df['fieldname']}"
        store.created.append(name)
        doc = store.add(
            doctype, df["fieldname"], **{k: v for k, v in df.items() if k not in ("dt", "fieldname")}
        )
        doc.dt = doctype
        return doc

    custom_module = types.ModuleType("frappe.custom.doctype.custom_field.custom_field")
    custom_module.create_custom_field = create_custom_field
    with _modules(
        {
            "frappe": stub,
            "frappe.custom": types.ModuleType("frappe.custom"),
            "frappe.custom.doctype": types.ModuleType("frappe.custom.doctype"),
            "frappe.custom.doctype.custom_field": types.ModuleType("frappe.custom.doctype.custom_field"),
            "frappe.custom.doctype.custom_field.custom_field": custom_module,
        }
    ):
        module = _load("phase1_dimensions_review", "construction/setup/phase1_dimensions.py")
    module.frappe_db_value = lambda dt, fn: next(
        (n for n, d in store.docs.items() if d.dt == dt and d.fieldname == fn), None
    )
    module.frappe_get_custom_field = lambda name: store.docs[name]
    module_map = {
        "frappe": stub,
        "frappe.custom": types.ModuleType("frappe.custom"),
        "frappe.custom.doctype": types.ModuleType("frappe.custom.doctype"),
        "frappe.custom.doctype.custom_field": types.ModuleType("frappe.custom.doctype.custom_field"),
        "frappe.custom.doctype.custom_field.custom_field": custom_module,
    }
    store.module_map = module_map
    return module, stub, {"create_custom_field": create_custom_field, "modules": module_map}


def test_custom_field_ownership_and_type_conflicts_stop_without_write():
    store = _FieldStore()
    local = store.add("BOQ Header", "package", fieldtype="Link", options="Item", label="Local")
    module, stub, api = _load_dimensions(store)
    field = dict(module.PHASE1_BOQ_HEADER_FIELDS[0])
    with _modules(store.module_map):
        with pytest.raises(module.Phase1DimensionConflict):
            module._sync_custom_field("BOQ Header", field, api["create_custom_field"])
    assert local.label == "Local" and local.fieldtype == "Link" and local.options == "Item"
    assert store.saved == [] and store.created == []

    # Owned but incompatible type/options is ambiguous too.
    owned = store.add(
        "BOQ Header",
        "package",
        fieldtype="Link",
        options="Item",
        label="Package Alias",
        module="construction",
    )
    with _modules(store.module_map):
        with pytest.raises(module.Phase1DimensionConflict):
            module._sync_custom_field("BOQ Header", field, api["create_custom_field"])
    assert owned.fieldtype == "Link" and store.saved == []

    # Native incompatible field stops; compatible native is accepted as-is.
    store2 = _FieldStore(native_fields=(("package", {"fieldtype": "Link", "options": "Item"}),))
    module2, stub2, api2 = _load_dimensions(store2)
    with _modules(store2.module_map):
        with pytest.raises(module2.Phase1DimensionConflict):
            module2._sync_custom_field("BOQ Header", field, api2["create_custom_field"])
    store3 = _FieldStore(native_fields=(("package", {"fieldtype": "Data", "options": None}),))
    module3, stub3, api3 = _load_dimensions(store3)
    with _modules(store3.module_map):
        assert module3._sync_custom_field("BOQ Header", field, api3["create_custom_field"]) == "native"
    assert store3.created == []


def test_dimension_migration_preflights_all_fields_and_is_idempotent_twice():
    # Conflict on the last required field prevents any earlier creation.
    store = _FieldStore()
    local = store.add("BOQ Header", "supplier_scope", fieldtype="Data", label="Local", module=None)
    module, stub, api = _load_dimensions(store)
    with _modules(store.module_map):
        with pytest.raises(module.Phase1DimensionConflict):
            module.ensure_phase1_dimensions()
    assert store.created == [] and store.saved == []
    assert local.label == "Local"

    # Clean fixture: two migrations produce identical metadata and no value writes.
    store = _FieldStore()
    module, stub, api = _load_dimensions(store)
    with _modules(store.module_map):
        first = module.ensure_phase1_dimensions()
        meta1 = store.metadata()
        second = module.ensure_phase1_dimensions()
        meta2 = store.metadata()
    assert len(first["columns"]) == 7 and first == second
    assert meta1 == meta2
    assert all(d.module == "construction" for d in store.docs.values())
    assert store.saved == []

    # Customized fixture: unrelated local field survives; owned compatible field
    # is compared/synchronized idempotently; two migrations identical.
    store = _FieldStore()
    local = store.add(
        "BOQ Header",
        "local_package",
        fieldtype="Link",
        options="Item",
        label="Local package",
        module="Local Custom",
    )
    module, stub, api = _load_dimensions(store)
    with _modules(store.module_map):
        module.ensure_phase1_dimensions()
        meta1 = store.metadata()
        module.ensure_phase1_dimensions()
        meta2 = store.metadata()
    assert meta1 == meta2
    assert local in store.docs.values() and store.docs["BOQ Header-local_package"].label == "Local package"


# ---------------------------------------------------------------------------
# Correction 4: mandatory guard installation is fail-closed
# ---------------------------------------------------------------------------


def _load_output_guards():
    policy = _load("wp05_policy_guard_review", "construction/services/wp05_policy.py")
    stub = _frappe_module()
    stub.utils = SimpleNamespace()
    construction = types.ModuleType("construction")
    construction.__path__ = []
    services = types.ModuleType("construction.services")
    services.__path__ = []
    with _modules(
        {
            "frappe": stub,
            "construction": construction,
            "construction.services": services,
            "construction.services.wp05_policy": policy,
        }
    ):
        module = _load("wp05_guards_review", "construction/services/wp05_guards.py")

    return module


def test_print_context_dispatch_preserves_context_and_authorization():
    import inspect

    module = _load_output_guards()
    module.frappe.form_dict = {"doctype": "IPC Calculation", "name": "IPC-001"}
    original = mock.Mock(return_value="rendered")
    context = object()
    guarded = module._print_context(original)
    # TemplatePage.run_pymodule_method uses this exact introspection API.
    assert inspect.getfullargspec(guarded).args == ["context"]
    with mock.patch.object(module, "_deny_output") as check:
        assert guarded(context) == "rendered"
        assert check.call_args.kwargs["target_doctype"] == "IPC Calculation"
        assert check.call_args.kwargs["target_name"] == "IPC-001"
        check.side_effect = PermissionError
        with pytest.raises(PermissionError):
            guarded(context)
    original.assert_called_once_with(context)


def test_guard_install_requires_checked_mandatory_list_and_init_is_fatal():
    module = _load_output_guards()

    assert "frappe.utils.response.download_private_file" in module.MANDATORY_WRAPPERS
    assert "frappe.desk.reportview.export_query" in module.MANDATORY_WRAPPERS
    assert "frappe.desk.query_report.run" in module.MANDATORY_WRAPPERS
    assert "frappe.www.printview.get_context" in module.MANDATORY_WRAPPERS
    assert "frappe.utils.print_format.download_multi_pdf" in module.MANDATORY_WRAPPERS

    # Missing target fails closed and never marks installed.
    module._install_native_document_mask = lambda: (_ for _ in ()).throw(
        module.WP05GuardInstallationError("missing target")
    )
    with pytest.raises(module.WP05GuardInstallationError):
        module.install()
    assert module.health()["installed"] is False
    assert module.health()["complete"] is False
    assert "missing target" in (module.health()["error"] or "")

    # A no-op installer cannot fake completeness.
    module._GUARDS["wrappers"] = []
    module._install_native_document_mask = lambda: None
    module._install_native_list_guard = lambda: None
    module._install_output_guards = lambda: None
    module._install_private_file_guard = lambda: None
    with pytest.raises(module.WP05GuardInstallationError):
        module.install()
    assert module.health()["complete"] is False

    init_source = (ROOT / "construction/__init__.py").read_text(encoding="utf-8")
    assert "raise WP05GuardEnforcementError" in init_source
    assert "WP05GuardEnforcementError(" in init_source


# ---------------------------------------------------------------------------
# Correction 5: UTC clock and cache/session purge helpers
# ---------------------------------------------------------------------------


def test_utc_clock_boundaries_ignore_site_timezone_and_cache_purge():
    ev = _load("mandate_evaluator_review", "construction/services/mandate_evaluator.py")
    local_fake = datetime(2026, 1, 1, 15, 0, 0)  # non-UTC wall clock
    ev.frappe = SimpleNamespace(utils=SimpleNamespace(now_datetime=lambda: local_fake))
    now = ev._now()
    real = datetime.now(timezone.utc).replace(tzinfo=None)
    assert abs((now - real).total_seconds()) < 5
    assert now != local_fake

    mandate = {
        "state": "Active",
        "policy_revision": 1,
        "starts_at": "2026-01-01 00:00:00+00:00",
        "ends_at": "2026-01-01 03:00:00+02:00",
    }
    assert ev._is_active(mandate, "2026-01-01 00:00:00", 1) is True
    assert ev._is_active(mandate, "2025-12-31 23:59:59", 1) is False
    assert ev._is_active(mandate, "2026-01-01 00:00:00+03:00", 1) is False
    assert ev._is_active(mandate, datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc), 1) is True

    calls = []
    cache = SimpleNamespace(
        delete_value=lambda *a, **k: calls.append(("delete_value", a, k)),
        delete_keys=lambda *a, **k: calls.append(("delete_keys", a, k)),
        hdel=lambda *a, **k: calls.append(("hdel", a, k)),
    )
    fake = SimpleNamespace(
        cache=lambda: cache,
        clear_cache=lambda **k: calls.append(("clear_cache", (), k)),
        local=SimpleNamespace(cache={}),
    )
    ev.frappe = fake
    purged = ev.invalidate_user_caches("u@example.invalid")
    assert calls
    assert any(c[0] == "hdel" and c[1][:2] == ("bootinfo", "u@example.invalid") for c in calls)
    assert any(
        c[0] == "delete_value"
        and c[2].get("user") == "u@example.invalid"
        and c[1][0] in ("has_role:Page", "has_role:Report", "allowed_dashboards")
        for c in calls
    )
    assert any(c[0] == "clear_cache" and c[2].get("user") == "u@example.invalid" for c in calls)
    assert any("scope_hierarchy:u@example.invalid" in str(c[1]) for c in calls)
    assert len(purged) > 0

    # Session termination verifies zero remaining and deletes every sid hash.
    deleted = []
    count_calls = {"n": 0}

    def sql(query, params=(), **k):
        if query.strip().startswith("SELECT `sid`"):
            return [("sid-hash-1",)]
        if query.strip().startswith("SELECT COUNT"):
            count_calls["n"] += 1
            return [(0,)]
        raise AssertionError(query)

    sessions_mod = types.ModuleType("frappe.sessions")
    sessions_mod.delete_session = lambda **k: deleted.append(k)
    fake.db = SimpleNamespace(sql=sql)
    fake.sessions = sessions_mod
    with _modules({"frappe": fake, "frappe.sessions": sessions_mod}):
        assert ev.terminate_user_sessions("u@example.invalid") == 1
    assert deleted and deleted[0]["sid_hash"] == "sid-hash-1"
    assert count_calls["n"] == 1


def test_document_lifecycle_controller_audits_and_blocks_unaudited_transfer():
    source = (ROOT / "construction/construction/doctype/correlated_mandate/correlated_mandate.py").read_text()
    for token in (
        "after_insert",
        "on_update",
        "_write_lifecycle_audit",
        "Suspension",
        "Transfer",
        "Renewal",
        "Grant",
        "construction_ordered_transfer",
        "validate",
    ):
        assert token in source
    api_source = (ROOT / "construction/api/mandate_api.py").read_text()
    for token in (
        "def transfer_mandate",
        "terminate_user_sessions",
        "invalidate_user_caches",
        "_assert_cache_purged",
        "transfer_suspend_previous",
        "transfer_sessions_terminated",
        "transfer_caches_purged",
        "transfer_activate_replacement",
        "ordered_transfer_complete",
    ):
        assert token in api_source
    assert (
        "now_datetime()"
        not in api_source.split("def expire_mandate", 1)[1].split("def restore_mandate", 1)[0]
    )
    assert "_require_evaluator()._now()" in api_source


def test_mandate_scope_changes_blocked_in_every_state_while_normal_renewal_works():
    stub = _frappe_module()

    class Document:
        pass

    document_mod = types.ModuleType("frappe.model.document")
    document_mod.Document = Document
    model_mod = types.ModuleType("frappe.model")
    model_mod.document = document_mod
    events = []
    ev_mod = types.ModuleType("construction.services.mandate_evaluator")

    def record_event(**kwargs):
        events.append(kwargs)
        return True

    ev_mod.record_event = record_event
    construction_mod = types.ModuleType("construction")
    construction_mod.__path__ = []
    services_mod = types.ModuleType("construction.services")
    services_mod.__path__ = []
    mapping = {
        "frappe": stub,
        "frappe.model": model_mod,
        "frappe.model.document": document_mod,
        "construction": construction_mod,
        "construction.services": services_mod,
        "construction.services.mandate_evaluator": ev_mod,
    }
    with _modules(mapping):
        module = _load(
            "correlated_mandate_review",
            "construction/construction/doctype/correlated_mandate/correlated_mandate.py",
        )
        base = {
            "mandate_id": "M-1",
            "user": "u@example.invalid",
            "template_id": "qs-reviewer",
            "persona": None,
            "company": "C1",
            "project": "P-A",
            "department": None,
            "package": "PKG-A",
            "zone": "Z-A",
            "boq_header": "H-A",
            "execution_node": None,
            "cost_center": None,
            "warehouse_scope": None,
            "account_scope": None,
            "supplier_scope": None,
            "dimensions_json": None,
            "currency": "EGP",
            "monetary_limit": 0,
            "state": "Active",
            "starts_at": "2026-01-01 00:00:00",
            "ends_at": "2026-12-31 00:00:00",
            "policy_revision": 1,
            "requested_by": None,
            "approved_by": None,
            "source": None,
        }

        def build(before, ordered=False, **changes):
            doc = object.__new__(module.CorrelatedMandate)
            values = dict(before)
            values.update(changes)
            for key, value in values.items():
                setattr(doc, key, value)
            doc.name = "M-DOC-1"
            doc.owner = "Administrator"
            doc.flags = SimpleNamespace()
            if ordered:
                doc.flags.construction_ordered_transfer = True
            doc.get = lambda key, default=None: getattr(doc, key, default)
            doc.get_doc_before_save = lambda: before
            doc.is_new = lambda: False
            return doc

        active = dict(base, state="Active")
        blocked = (
            ("active_scope", active, {"project": "P-B"}),
            ("active_to_suspended_scope", active, {"project": "P-B", "state": "Suspended"}),
            ("suspended_scope", dict(base, state="Suspended"), {"project": "P-B"}),
            (
                "suspended_to_active_scope",
                dict(base, state="Suspended"),
                {"project": "P-B", "state": "Active"},
            ),
            ("revoked_scope", dict(base, state="Revoked"), {"boq_header": "H-B", "state": "Suspended"}),
            ("identity_currency_change", active, {"currency": "USD", "state": "Suspended"}),
        )
        for label, before, changes in blocked:
            events.clear()
            doc = build(before, **changes)
            with pytest.raises(stub.PermissionError):
                doc.validate()
            assert events and events[-1]["event_type"] == "Transfer", label
            assert events[-1]["result"] == "Deny", label
            assert events[-1]["reason_code"] == "ordered_transfer_required", label
            assert events[-1]["action"] == "mandate_transfer_blocked", label

        # Only the explicit ordered-transfer flag permits a scope change.
        events.clear()
        build(dict(base, state="Suspended"), ordered=True, project="P-B", state="Active").validate()
        assert events == []

        # Ordinary lifecycle transitions without scope/identity edits still
        # work: suspend, normal renewal/reactivation, revoke.
        events.clear()
        build(dict(base, state="Active"), state="Suspended").validate()
        build(dict(base, state="Suspended"), state="Active", ends_at="2027-06-30 00:00:00").validate()
        build(dict(base, state="Active"), state="Revoked").validate()
        assert events == []


# ---------------------------------------------------------------------------
# Correction 6: atomic versioned review contract
# ---------------------------------------------------------------------------


def test_review_is_versioned_locked_atomic_and_duplicate_checked():
    source = (ROOT / "construction/api/mandate_api.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "review_measurement")
    text = ast.get_source_segment(source, fn)
    for token in (
        "missing_review_version",
        "invalid_review_version",
        "for_update=True",
        "concurrent_reassignment",
        "stale_scope_context",
        "stale_policy_revision",
        "duplicate_review",
        "frappe.db.rollback",
        "commit=False",
        "UPDATE `tabProgress Measurement`",
        "qs_reviewed_by`=''",
    ):
        assert token in text, token
