"""Offline service-level Slice 3C tests on the isolated in-memory Frappe runtime.

These exercise the real ``ipc_held_fund_service`` functions (not just the pure Decimal
helpers) for:

* booked-versus-certified separation and locking current reads;
* explicit rule/pool attribution when two rules share a canonical summary bucket;
* creation of real pools from a mixed §4.2 schedule that also contains stockpiles,
  advance recovery, taxes and non-refundable charges.

No live site, migration or committed fixture is used.
"""

from __future__ import annotations

import importlib.util
import sys
from decimal import Decimal
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location(
    "slice2c_3c_service_harness", HERE / "test_ipc_slice_2c_offline.py"
)
slice2c = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(slice2c)

_DictObj = slice2c._DictObj


def _load_3c(rt):
    hf = slice2c._load_pure_module(
        "construction.services.ipc_held_funds", "construction/services/ipc_held_funds.py"
    )
    sys.modules["construction.services.ipc_held_funds"] = hf
    settlement = slice2c._load_pure_module(
        "construction.services.ipc_settlement", "construction/services/ipc_settlement.py"
    )
    sys.modules["construction.services.ipc_settlement"] = settlement
    service = slice2c._load_pure_module(
        "construction.services.ipc_held_fund_service",
        "construction/services/ipc_held_fund_service.py",
    )
    sys.modules["construction.services.ipc_held_fund_service"] = service
    rt.ipc_held_funds = hf
    rt.ipc_settlement = settlement
    rt.ipc_held_fund_service = service
    return hf, settlement, service


def _pool(**overrides):
    data = {
        "name": "HFP-0001",
        "status": "Active",
        "company": "NM Contracting",
        "project": "PROJ-NM",
        "customer": "NUCA Client",
        "boq_header": "BOQ-1",
        "commercial_profile": "CCP-TEST",
        "contract_reference": "CT-001",
        "currency": "EGP",
        "company_currency": "EGP",
        "rule_code": "R-40",
        "deduction_type": "DT-INIT",
        "summary_bucket": "Initial Retention",
        "pool_code": "DT-INIT-R-40",
        "pool_key": "NM Contracting::PROJ-NM::NUCA Client::CT-001::EGP::DT-INIT-R-40",
        "receivable_account": "Retention Asset",
        "cost_center": "CC-1",
        "opening_booked_balance": "31000",
        "opening_certified_balance": "0",
        "opening_as_of_date": "2026-01-01",
    }
    data.update(overrides)
    return _DictObj(data)


def test_compute_pool_ledger_separates_booked_and_certified_and_locks():
    with slice2c._slice2c_runtime() as rt:
        _hf, _settlement, service = _load_3c(rt)
        pool = _pool()
        calls = {}

        def fake_gl_rows(current_pool, as_of=None, *, current=False):
            calls["gl_current"] = current
            return [
                _DictObj(
                    {
                        "voucher_type": "Journal Entry",
                        "voucher_no": "JE-OPEN",
                        "posting_date": "2026-01-01",
                        "debit": "31000",
                        "credit": "0",
                    }
                ),
                _DictObj(
                    {
                        "voucher_type": "Payment Entry",
                        "voucher_no": "PE-BOOK",
                        "posting_date": "2026-02-01",
                        "debit": "5000",
                        "credit": "0",
                    }
                ),
            ]

        def fake_index(current_pool, *, current=False, pool_names=None):
            calls["index_current"] = current
            return {}

        def fake_classify(current_pool, row, index, precision, *, current=False):
            calls["classify_current"] = current
            if row.get("voucher_no") == "PE-BOOK":
                return "booked", Decimal("5000")
            return "unclassified", Decimal("0")

        def fake_reservations(current_pool, *, lock_releases=False, current=False):
            calls["reservations_lock"] = lock_releases
            calls["reservations_current"] = current
            return Decimal("2000")

        service._pool_stream = lambda current_pool, *, current=False: [current_pool]
        service._gl_rows = fake_gl_rows
        service._release_settlement_index = fake_index
        service._classify_gl_row = fake_classify
        service._active_reservations = fake_reservations
        service._latest_certified_cumulative = lambda current_pool: Decimal("6000")

        ledger = service._compute_pool_ledger(pool, strict=False, lock=True)

        assert ledger["booked_withholdings"] == Decimal("5000")
        assert ledger["settled_releases"] == Decimal("0")
        assert ledger["active_reservations"] == Decimal("2000")
        assert ledger["available_amount"] == Decimal("34000")
        assert ledger["certified_cumulative"] == Decimal("6000")
        assert ledger["certified_awaiting_booking"] == Decimal("1000")
        # Every contested read must be a locking current read, not a stale snapshot.
        assert calls == {
            "gl_current": True,
            "index_current": True,
            "classify_current": True,
            "reservations_lock": True,
            "reservations_current": True,
        }


def test_booked_attribution_requires_rule_when_bucket_has_sibling_pools():
    with slice2c._slice2c_runtime() as rt:
        _hf, _settlement, service = _load_3c(rt)
        pool = _pool()
        row = _DictObj(
            {
                "voucher_type": "Payment Entry",
                "voucher_no": "PE-1",
                "voucher_detail_no": "DED-1",
                "account": "Retention Asset",
                "debit": "5000",
                "credit": "0",
            }
        )
        service._pe_booking = lambda *a, **k: Decimal("5000")
        service._bucket_sibling_count = lambda current_pool: 2
        service._booking_detail_text = lambda voucher_type, detail: (
            "IPC-INVOICE::SI-1::IPC-COMPONENT::Initial Retention"
        )
        assert service._classify_gl_row(pool, row, {}, 2) == ("unclassified", Decimal("0"))

        service._booking_detail_text = lambda voucher_type, detail: (
            "IPC-INVOICE::SI-1::IPC-COMPONENT::Initial Retention::IPC-RULE::R-40"
        )
        assert service._classify_gl_row(pool, row, {}, 2) == ("booked", Decimal("5000"))

        service._booking_detail_text = lambda voucher_type, detail: (
            "IPC-INVOICE::SI-1::IPC-COMPONENT::Initial Retention::IPC-RULE::R-50"
        )
        assert service._classify_gl_row(pool, row, {}, 2) == ("unclassified", Decimal("0"))

        # Safe legacy fallback: one pool on the stream keeps the component-only token.
        service._bucket_sibling_count = lambda current_pool: 1
        service._booking_detail_text = lambda voucher_type, detail: (
            "IPC-INVOICE::SI-1::IPC-COMPONENT::Initial Retention"
        )
        assert service._classify_gl_row(pool, row, {}, 2) == ("booked", Decimal("5000"))


def test_stream_row_owner_uses_rule_then_component_then_fails_closed():
    with slice2c._slice2c_runtime() as rt:
        _hf, _settlement, service = _load_3c(rt)
        initial = _pool()
        final = _pool(
            name="HFP-0002",
            rule_code="R-50",
            deduction_type="DT-FINAL",
            summary_bucket="Final Retention",
            pool_code="DT-FINAL-R-50",
        )
        stream = [initial, final]
        row = _DictObj(
            {
                "voucher_type": "Payment Entry",
                "voucher_no": "PE-1",
                "voucher_detail_no": "DED-1",
                "account": "Retention Asset",
            }
        )
        service._booking_detail_text = lambda voucher_type, detail: (
            "IPC-INVOICE::SI-1::IPC-COMPONENT::Final Retention::IPC-RULE::R-50"
        )
        assert service._stream_row_owner(stream, row, {}) is final
        service._booking_detail_text = lambda voucher_type, detail: (
            "IPC-INVOICE::SI-1::IPC-COMPONENT::Final Retention"
        )
        assert service._stream_row_owner(stream, row, {}) is final
        service._booking_detail_text = lambda voucher_type, detail: (
            "IPC-INVOICE::SI-1::IPC-COMPONENT::Initial Retention"
        )
        assert service._stream_row_owner(stream, row, {}) is initial
        service._booking_detail_text = lambda voucher_type, detail: "no detail"
        assert service._stream_row_owner(stream, row, {}) is None


def _seed_mixed_schedule(rt):
    env = rt.env
    company = "NM Contracting"
    env.insert_raw(
        "Contract Commercial Profile",
        {
            "name": "CCP-TEST",
            "company": company,
            "project": "PROJ-NM",
            "customer": "NUCA Client",
            "boq_header": "BOQ-1",
            "contract_reference": "CT-001",
            "currency": "EGP",
            "approval_state": "Active",
            "deduction_activation_cutover": "CUT-1",
        },
    )
    env.insert_raw(
        "Contract Deduction Cutover",
        {
            "name": "CUT-1",
            "status": "Applied",
            "cutover_date": "2026-01-01",
            "finance_verification_hash": "FIN-HASH",
            "schedule_hash": "SCHED-HASH",
            "cutover_reference": "CUT-REF",
            "openings": [
                {"rule_code": "R-40", "opening_cum_amount": "10000"},
                {"rule_code": "R-50", "opening_cum_amount": "10000"},
                {"rule_code": "R-60", "opening_cum_amount": "10000"},
                {"rule_code": "R-70", "opening_cum_amount": "0"},
            ],
        },
    )
    types = {
        "DT-STOCK": ("Stockpiled Materials (Net)", "Contractual Addition", 0),
        "DT-ADV": ("Advance Recovery", "Advance Amortization", 0),
        "DT-INIT": ("Initial Retention", "Refundable / Releasable Held Fund", 1),
        "DT-FINAL": ("Final Retention", "Refundable / Releasable Held Fund", 1),
        "DT-SOCIAL": ("Insurance / Social Insurance", "Refundable / Releasable Held Fund", 1),
        "DT-UTIL": ("Penalty / Liquidated Damages", "Non-Refundable Backcharge / Expense", 0),
        "DT-VAT": ("VAT Withheld", "Refundable / Releasable Held Fund", 1),
    }
    for name, (bucket, accounting_class, releasable) in types.items():
        env.insert_raw(
            "Contract Deduction Type",
            {
                "name": name,
                "deduction_name_en": name,
                "summary_bucket": bucket,
                "accounting_class": accounting_class,
                "is_releasable": releasable,
            },
        )
    rules = [
        {
            "rule_code": "R-10",
            "deduction_type": "DT-STOCK",
            "summary_bucket": "Stockpiled Materials (Net)",
        },
        {
            "rule_code": "R-30",
            "deduction_type": "DT-ADV",
            "summary_bucket": "Advance Recovery",
        },
        {
            "rule_code": "R-40",
            "deduction_type": "DT-INIT",
            "summary_bucket": "Initial Retention",
        },
        {
            "rule_code": "R-50",
            "deduction_type": "DT-FINAL",
            "summary_bucket": "Final Retention",
        },
        {
            "rule_code": "R-60",
            "deduction_type": "DT-SOCIAL",
            "summary_bucket": "Insurance / Social Insurance",
        },
        {
            "rule_code": "R-70",
            "deduction_type": "DT-UTIL",
            "summary_bucket": "Penalty / Liquidated Damages",
        },
    ]
    return rules


def _patch_creation(rt, service, rules, *, gl_net="30000"):
    rt.frappe._dict = _DictObj
    service._current_sql = lambda query, values, *, as_dict=True: [_DictObj({"name": values})]
    service._current_user = lambda: "Administrator"
    service._require_role = lambda *a, **k: None
    service._enforce_ipc_project_access = lambda *a, **k: None
    service._is_assisted_deductions = lambda profile: True
    service._rule_schedule_payload = lambda profile: list(rules)
    service._company_currency = lambda company: "EGP"
    service._resolve_pool_account = lambda profile, rule, currency: ("Retention Asset", "CC-1")
    service._assert_pool_stream_scope = lambda *a, **k: None
    service._gl_rows = lambda probe, as_of=None, **kwargs: []
    service._gl_net = lambda rows, cutoff=None: Decimal(gl_net)
    rt.ipc_service._compute_cutover_verification_hash = lambda cut: cut.get("finance_verification_hash")


def test_create_pools_from_mixed_section_4_2_schedule():
    with slice2c._slice2c_runtime() as rt:
        _hf, _settlement, service = _load_3c(rt)
        rules = _seed_mixed_schedule(rt)
        _patch_creation(rt, service, rules)
        openings = [
            {
                "rule_code": "R-40",
                "opening_booked_balance": "10000",
                "opening_reconciliation_reference": "OPEN-R40",
            },
            {
                "rule_code": "R-50",
                "opening_booked_balance": "10000",
                "opening_reconciliation_reference": "OPEN-R50",
            },
            {
                "rule_code": "R-60",
                "opening_booked_balance": "10000",
                "opening_reconciliation_reference": "OPEN-R60",
            },
        ]
        pools = service.create_held_fund_pools(
            "CCP-TEST", cutover_name="CUT-1", openings=openings, opening_as_of_date="2026-01-01"
        )
        assert sorted(pool.rule_code for pool in pools) == ["R-40", "R-50", "R-60"]
        stored = rt.env.tables["Contract Held-Fund Pool"]
        assert len(stored) == 3
        assert all(row.get("cost_center") == "CC-1" for row in stored.values())
        assert all(row.get("summary_bucket") for row in stored.values())

        # The explicit per-rule split must still add up to the shared stream's GL opening.
        with pytest.raises(rt.frappe.ValidationError):
            service.create_held_fund_pools(
                "CCP-TEST",
                cutover_name="CUT-1",
                openings=openings[:1],
                opening_as_of_date="2026-01-01",
            )

        # A rule that flags itself releasable but writes a non-pool bucket must still fail.
        rules.append(
            {
                "rule_code": "R-80",
                "deduction_type": "DT-VAT",
                "summary_bucket": "VAT Withheld",
            }
        )
        with pytest.raises(service.hf.HeldFundError) as exc:
            service.create_held_fund_pools(
                "CCP-TEST",
                cutover_name="CUT-1",
                openings=openings,
                opening_as_of_date="2026-01-01",
            )
        assert exc.value.code == "unsupported_pool_bucket"
