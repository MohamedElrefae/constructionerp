"""Offline service-level Slice 3C stage-two tests on the isolated Frappe runtime.

They exercise the real ``ipc_bank_guarantee_service`` and the stage-one integration fixes
without a live site, migration or committed fixture:

* exact debit/credit rows for issuance, confirmed margin refund and a call shortfall;
* the native Bank Guarantee gate rejecting a supplier or purchase order;
* the retention-LG release path hash binding and cash-only shape;
* per-rule cumulative booking caps on one certificate; and
* shared-stream voucher removal using the selected allocation, not the whole GL stream.
"""

from __future__ import annotations

import importlib.util
import sys
from decimal import Decimal
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location(
    "slice2c_treasury_service_harness", HERE / "test_ipc_slice_2c_offline.py"
)
slice2c = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(slice2c)

_DictObj = slice2c._DictObj


def _load_modules(rt):
    hf = slice2c._load_pure_module(
        "construction.services.ipc_held_funds", "construction/services/ipc_held_funds.py"
    )
    sys.modules["construction.services.ipc_held_funds"] = hf
    bg = slice2c._load_pure_module(
        "construction.services.ipc_bank_guarantees",
        "construction/services/ipc_bank_guarantees.py",
    )
    sys.modules["construction.services.ipc_bank_guarantees"] = bg
    settlement = slice2c._load_pure_module(
        "construction.services.ipc_settlement", "construction/services/ipc_settlement.py"
    )
    sys.modules["construction.services.ipc_settlement"] = settlement
    guarantee_service = slice2c._load_pure_module(
        "construction.services.ipc_bank_guarantee_service",
        "construction/services/ipc_bank_guarantee_service.py",
    )
    sys.modules["construction.services.ipc_bank_guarantee_service"] = guarantee_service
    held_service = slice2c._load_pure_module(
        "construction.services.ipc_held_fund_service",
        "construction/services/ipc_held_fund_service.py",
    )
    sys.modules["construction.services.ipc_held_fund_service"] = held_service
    rt.ipc_bank_guarantees = bg
    rt.ipc_bank_guarantee_service = guarantee_service
    rt.ipc_held_funds = hf
    rt.ipc_held_fund_service = held_service
    return hf, bg, settlement, guarantee_service, held_service


def _guarantee(**overrides):
    data = {
        "name": "CBG-1",
        "company": "NM Contracting",
        "company_currency": "EGP",
        "project": "PROJ-NM",
        "cost_center": "CC-1",
        "customer": "NUCA Client",
        "currency": "EGP",
        "bank_account": "Bank - NM",
        "margin_account": "Margin with Banks - NM",
        "status": "Issued",
        "current_active_face_value": "100000",
        "current_cash_margin_held": "25000",
        "cash_margin_pct": "25",
        "initial_cash_margin_company_amount": "25000",
        "exchange_rate": "1",
        "bank_credit_facility": "BCF-1",
        "original_face_value": "100000",
        "called_amount": "0",
        "called_shortfall_amount": "0",
        "margin_refunded": "0",
        "margin_applied_on_call": "0",
        "cumulative_commissions_charged": "0",
    }
    data.update(overrides)
    return _DictObj(data)


def _install_account_stubs(service, calls):
    accounts = {
        service.MARGIN_ROLE: "Margin with Banks - NM",
        service.COMMISSION_ROLE: "LG Commission Expense - NM",
        service.CALL_LOSS_ROLE: "LG Call Loss - NM",
    }

    def treasury(company, component):
        return accounts[component], "CC-1"

    def assert_account(
        account, company, *, company_currency, root_type=None, allow_bank_cash=False, label="Account"
    ):
        calls.append(("account", account, root_type))

    def assert_bank(account, company, currency):
        calls.append(("bank", account))

    service._treasury_account = treasury
    service._assert_account = assert_account
    service._assert_bank_account = assert_bank
    service._assert_margin_account = lambda account, company, currency: calls.append(("margin", account))


def test_issuance_voucher_rows_are_balanced_and_exact():
    with slice2c._slice2c_runtime() as rt:
        _hf, bg, _settlement, service, _held = _load_modules(rt)
        calls = []
        _install_account_stubs(service, calls)
        effect = {
            "margin_delta": Decimal("25000"),
            "called_amount": Decimal("0"),
            "margin_applied_on_call": Decimal("0"),
            "shortfall_amount": Decimal("0"),
        }
        rows = service._event_cash_rows(_guarantee(), bg.EVENT_ISSUANCE, effect, Decimal("250"))
        assert [(r["side"], r["account"], r["amount"]) for r in rows] == [
            ("debit", "Margin with Banks - NM", Decimal("25000")),
            ("debit", "LG Commission Expense - NM", Decimal("250")),
            ("credit", "Bank - NM", Decimal("25250")),
        ]
        assert sum(r["amount"] for r in rows if r["side"] == "debit") == Decimal("25250")
        assert sum(r["amount"] for r in rows if r["side"] == "credit") == Decimal("25250")


def test_margin_refund_voucher_is_cash_only():
    with slice2c._slice2c_runtime() as rt:
        _hf, bg, _settlement, service, _held = _load_modules(rt)
        calls = []
        _install_account_stubs(service, calls)
        effect = {
            "margin_delta": Decimal("-3750"),
            "called_amount": Decimal("0"),
            "margin_applied_on_call": Decimal("0"),
            "shortfall_amount": Decimal("0"),
        }
        rows = service._event_cash_rows(_guarantee(), bg.EVENT_MARGIN_REFUND, effect, Decimal("0"))
        assert [(r["side"], r["account"], r["amount"]) for r in rows] == [
            ("debit", "Bank - NM", Decimal("3750")),
            ("credit", "Margin with Banks - NM", Decimal("3750")),
        ]
        # An endorsement never produces a cash voucher.
        assert (
            service._event_cash_rows(
                _guarantee(),
                bg.EVENT_REDUCTION,
                {
                    "margin_delta": Decimal("0"),
                    "called_amount": Decimal("0"),
                    "margin_applied_on_call": Decimal("0"),
                    "shortfall_amount": Decimal("0"),
                },
                Decimal("0"),
            )
            == []
        )


def test_liquidation_voucher_uses_margin_and_bank_shortfall():
    with slice2c._slice2c_runtime() as rt:
        _hf, bg, _settlement, service, _held = _load_modules(rt)
        calls = []
        _install_account_stubs(service, calls)
        effect = {
            "margin_delta": Decimal("-21250"),
            "called_amount": Decimal("30000"),
            "margin_applied_on_call": Decimal("21250"),
            "shortfall_amount": Decimal("8750"),
        }
        rows = service._event_cash_rows(_guarantee(), bg.EVENT_LIQUIDATION, effect, Decimal("0"))
        assert [(r["side"], r["account"], r["amount"]) for r in rows] == [
            ("debit", "LG Call Loss - NM", Decimal("30000")),
            ("credit", "Margin with Banks - NM", Decimal("21250")),
            ("credit", "Bank - NM", Decimal("8750")),
        ]
        assert sum(r["amount"] for r in rows if r["side"] == "credit") == Decimal("30000")


def test_native_guarantee_rejects_supplier_and_purchase_order():
    with slice2c._slice2c_runtime() as rt:
        _hf, _bg, _settlement, service, _held = _load_modules(rt)
        native = _DictObj(
            {
                "name": "BG-1",
                "bg_type": "Providing",
                "reference_doctype": None,
                "supplier": None,
                "customer": "NUCA Client",
                "company": "NM Contracting",
                "bank": "National Bank",
                "amount": "100000",
                "start_date": "2026-01-01",
                "end_date": "2027-01-01",
                "docstatus": 1,
            }
        )
        guarantee = _guarantee(
            bank_guarantee="BG-1",
            issuing_bank="National Bank",
            issue_date="2026-01-01",
            expiry_date="2027-01-01",
        )
        original_get = service.frappe.get_doc
        original_exists = service.frappe.db.exists
        try:
            service.frappe.db.exists = lambda doctype, name=None: True
            service.frappe.get_doc = lambda doctype, name=None, **kwargs: native
            assert service._validate_native_instrument(guarantee) is native

            native["reference_doctype"] = "Purchase Order"
            with pytest.raises(rt.frappe.ValidationError):
                service._validate_native_instrument(guarantee)

            native["reference_doctype"] = None
            native["supplier"] = "Fictitious Supplier"
            with pytest.raises(rt.frappe.ValidationError):
                service._validate_native_instrument(guarantee)

            native["supplier"] = None
            native["amount"] = "100001"
            with pytest.raises(rt.frappe.ValidationError):
                service._validate_native_instrument(guarantee)
        finally:
            service.frappe.get_doc = original_get
            service.frappe.db.exists = original_exists


def test_retention_lg_release_hash_binds_guarantee_and_cover():
    with slice2c._slice2c_runtime() as rt:
        hf, _bg, _settlement, _service, _held = _load_modules(rt)
        base = {
            "pool_key": "NM::PROJ::CUST::CT::EGP::RET",
            "release_amount": "20000",
            "cash_amount": "20000",
            "offset_amount": "0",
            "settlement_path": hf.PATH_LG,
            "release_trigger": hf.TRIGGER_INITIAL_HANDOVER,
            "tranche_reference": "TR-1",
            "evidence_sha256": "a" * 64,
            "offset_expense_account": "",
            "bank_account": "Bank - NM",
            "posting_date": "2026-12-15",
        }
        first = hf.release_operation_fingerprint(
            **base, retention_guarantee="CBG-1", lg_cover_reserved_amount="20000"
        )
        second = hf.release_operation_fingerprint(
            **base, retention_guarantee="CBG-2", lg_cover_reserved_amount="20000"
        )
        assert first != second
        assert first == hf.release_operation_fingerprint(
            **base, retention_guarantee="CBG-1", lg_cover_reserved_amount="20000"
        )
        # The cash/offset payload is unchanged by the stage-two keys, so old hashes remain.
        cash_payload = hf._release_payload(**{**base, "settlement_path": hf.PATH_CASH})
        assert "retention_guarantee" not in cash_payload
        assert "lg_cover_reserved_amount" not in cash_payload
        lg_payload = hf._release_payload(
            **base, retention_guarantee="CBG-1", lg_cover_reserved_amount="20000"
        )
        assert lg_payload["retention_guarantee"] == "CBG-1"


def test_per_rule_cumulative_booking_cap():
    with slice2c._slice2c_runtime() as rt:
        _hf, _bg, _settlement, _service, held = _load_modules(rt)
        certificate = _DictObj(
            {
                "name": "IPC-1",
                "deduction_lines": [_DictObj({"rule_code": "R-40", "period_approved_amount": "10000"})],
                "financial_summary": [],
            }
        )
        pool = _DictObj(
            {
                "name": "HFP-1",
                "rule_code": "R-40",
                "summary_bucket": "Initial Retention",
            }
        )
        # One 6000 row alone fits the 10000 rule; a previous 5000 row makes it 11000.
        held._assert_booked_component(certificate, pool, Decimal("6000"), "R-40", 2)
        with pytest.raises(held.hf.HeldFundError) as exc:
            held._assert_booked_component(
                certificate,
                pool,
                Decimal("6000"),
                "R-40",
                2,
                posted_before=Decimal("5000"),
            )
        assert exc.value.code == "booking_voucher"


def test_shared_stream_voucher_removal_uses_selected_allocation():
    with slice2c._slice2c_runtime() as rt:
        _hf, _bg, _settlement, _service, held = _load_modules(rt)
        pool = _DictObj(
            {
                "name": "HFP-1",
                "company": "NM Contracting",
                "project": "PROJ-NM",
                "receivable_account": "Retention Asset",
                "cost_center": "CC-1",
                "rule_code": "R-40",
                "summary_bucket": "Initial Retention",
            }
        )
        sibling = _DictObj(
            {**pool, "name": "HFP-2", "rule_code": "R-50", "summary_bucket": "Final Retention"}
        )
        held._pool_stream = lambda current_pool: [pool, sibling]
        held._find_release_token = lambda doc: None
        held.frappe.db.sql = lambda *a, **k: [
            _DictObj(
                {
                    "voucher_detail_no": "D-1",
                    "account": "Retention Asset",
                    "debit": "5000",
                    "credit": "0",
                }
            ),
            _DictObj(
                {
                    "voucher_detail_no": "D-2",
                    "account": "Retention Asset",
                    "debit": "7000",
                    "credit": "0",
                }
            ),
        ]

        def detail(voucher_type, row):
            if row.get("voucher_detail_no") == "D-1":
                return "IPC-INVOICE::SI-1::IPC-COMPONENT::Initial Retention::IPC-RULE::R-40"
            return "IPC-INVOICE::SI-1::IPC-COMPONENT::Final Retention::IPC-RULE::R-50"

        held._booking_detail_text = detail
        assert held._voucher_booked_on_pool(pool, "Payment Entry", "PE-1") == Decimal("5000")
        assert held._voucher_booked_on_pool(sibling, "Payment Entry", "PE-1") == Decimal("7000")


def test_opening_uses_independent_gl_not_the_supplied_balance():
    with slice2c._slice2c_runtime() as rt:
        _hf, _bg, _settlement, _service, held = _load_modules(rt)
        pool = _DictObj(
            {
                "name": "HFP-1",
                "status": "Active",
                "company": "NM Contracting",
                "project": "PROJ-NM",
                "customer": "NUCA Client",
                "commercial_profile": "CCP-1",
                "currency": "EGP",
                "company_currency": "EGP",
                "receivable_account": "Retention Asset",
                "cost_center": "CC-1",
                "opening_booked_balance": "30000",
                "opening_as_of_date": "2026-01-01",
            }
        )
        held._pool_stream = lambda current_pool, *, current=False: [current_pool]
        held._gl_rows = lambda current_pool, as_of=None, **kwargs: [
            _DictObj(
                {
                    "voucher_type": "Journal Entry",
                    "voucher_no": "JE-OPEN",
                    "posting_date": "2026-01-01",
                    "debit": "31000",
                    "credit": "0",
                }
            )
        ]
        held._release_settlement_index = lambda *a, **k: {}
        with pytest.raises(held.hf.HeldFundError) as exc:
            held._compute_pool_ledger(pool, strict=True)
        assert exc.value.code == "opening_gl_mismatch"


def test_guarantee_event_journal_entry_hook_refuses_direct_and_tampered_posts():
    with slice2c._slice2c_runtime() as rt:
        _hf, bg, _settlement, service, _held = _load_modules(rt)
        event = _DictObj(
            {
                "name": "CLGA-1",
                "guarantee": "CBG-1",
                "company": "NM Contracting",
                "project": "PROJ-NM",
                "cost_center": "CC-1",
                "event_type": bg.EVENT_MARGIN_REFUND,
                "posting_date": "2026-12-15",
                "margin_delta": "-3750",
                "commission_amount": "0",
                "called_amount": "0",
                "called_margin_applied": "0",
                "called_shortfall_amount": "0",
            }
        )
        guarantee = _guarantee()
        doc = _DictObj(
            {
                "name": "JV-1",
                "company": "NM Contracting",
                "posting_date": "2026-12-15",
                "cheque_no": "CLGA-1",
                "accounts": [
                    _DictObj(
                        {
                            "account": "Bank - NM",
                            "debit_in_account_currency": "3750",
                            "credit_in_account_currency": "0",
                            "project": "PROJ-NM",
                            "user_remark": "CONTRACT-LG-EVENT::CLGA-1 bank",
                        }
                    ),
                    _DictObj(
                        {
                            "account": "Margin with Banks - NM",
                            "debit_in_account_currency": "0",
                            "credit_in_account_currency": "3750",
                            "project": "PROJ-NM",
                            "user_remark": "CONTRACT-LG-EVENT::CLGA-1 margin",
                        }
                    ),
                ],
            }
        )
        original_get = service.frappe.get_doc
        original_exists = service.frappe.db.exists
        try:
            _install_account_stubs(service, [])
            service.frappe.db.exists = lambda doctype, name=None: True
            service.frappe.get_doc = lambda doctype, name=None, **kwargs: (
                event if doctype == service.EVENT_DOCTYPE else guarantee
            )
            service._require_finance = lambda *a, **k: None
            service.is_event_journal_guard = lambda name: False
            with pytest.raises(rt.frappe.PermissionError):
                service.validate_event_journal_entry(doc)

            service.is_event_journal_guard = lambda name: True
            service.validate_event_journal_entry(doc)

            doc["accounts"][0]["debit_in_account_currency"] = "3749"
            with pytest.raises(rt.frappe.ValidationError):
                service.validate_event_journal_entry(doc)
        finally:
            service.frappe.get_doc = original_get
            service.frappe.db.exists = original_exists


def test_native_bank_guarantee_hook_protects_issued_facts():
    with slice2c._slice2c_runtime() as rt:
        _hf, bg, _settlement, service, _held = _load_modules(rt)
        previous = _DictObj(
            {
                "amount": "100000",
                "start_date": "2026-01-01",
                "end_date": "2027-01-01",
                "customer": "NUCA Client",
                "bank": "National Bank",
                "bg_type": "Providing",
            }
        )
        current = _DictObj({**previous, "amount": "120000"})
        current.get_doc_before_save = lambda: previous
        guarantee = _guarantee(status=bg.GUARANTEE_ISSUED)
        original_get_value = service.frappe.db.get_value
        original_get_doc = service.frappe.get_doc
        try:
            service.frappe.db.get_value = lambda *a, **k: "CBG-1"
            service.frappe.get_doc = lambda doctype, name=None, **kwargs: guarantee
            with pytest.raises(rt.frappe.PermissionError):
                service.validate_native_bank_guarantee(current)
        finally:
            service.frappe.db.get_value = original_get_value
            service.frappe.get_doc = original_get_doc


# ---------------------------------------------------------------------------
# Slice 3C treasury review regressions (real service, offline runtime)
# ---------------------------------------------------------------------------


def _make_facility(rt, *, name="BCF-1", limit="500000"):
    return rt.env.insert_raw(
        "Bank Credit Facility",
        {
            "name": name,
            "facility_key": f"NM Contracting::National Bank::{name}::EGP",
            "company": "NM Contracting",
            "company_currency": "EGP",
            "issuing_bank": "National Bank",
            "bank_account": "Bank - NM",
            "facility_reference": name,
            "currency": "EGP",
            "total_lg_facility_limit": limit,
            "utilized_lg_exposure": "0",
            "available_lg_capacity": limit,
            "default_cash_margin_pct": "25",
            "status": "Active",
        },
    )


def _money(value):
    return str(Decimal(str(value)).quantize(Decimal("0.01")))


def _make_guarantee(
    rt,
    *,
    name="CBG-1",
    facility="BCF-1",
    face="200000",
    margin="50000",
    reserved="0",
    seed_issuance=True,
):
    face = _money(face)
    margin = _money(margin)
    reserved = _money(reserved)
    rt.env.insert_raw(
        "Contract Bank Guarantee",
        {
            "name": name,
            "guarantee_key": f"NM Contracting::PROJ-NM::NUCA Client::CT-001::EGP::{name}",
            "bank_guarantee": f"BG-{name}",
            "company": "NM Contracting",
            "company_currency": "EGP",
            "facility_currency": "EGP",
            "project": "PROJ-NM",
            "cost_center": "CC-1",
            "customer": "NUCA Client",
            "contract_reference": "CT-001",
            "bank_credit_facility": facility,
            "bank_lg_number": f"LG-{name}",
            "lg_type": "Advance Payment Guarantee",
            "currency": "EGP",
            "status": "Issued",
            "issue_date": "2026-01-01",
            "expiry_date": "2027-01-01",
            "original_face_value": face,
            "current_active_face_value": face,
            "current_cash_margin_held": margin,
            "initial_cash_margin_amount": margin,
            "initial_cash_margin_company_amount": margin,
            "cash_margin_pct": "25",
            "exchange_rate": "1",
            "bank_account": "Bank - NM",
            "margin_account": "Margin with Banks - NM",
            "margin_classification": "Current Asset",
            "called_amount": "0.00",
            "called_shortfall_amount": "0.00",
            "margin_refunded": "0.00",
            "margin_applied_on_call": "0.00",
            "cumulative_commissions_charged": "0.00",
            "reserved_cover_amount": reserved,
            "last_event_hash": "",
        },
    )
    guarantee = rt.env.tables["Contract Bank Guarantee"][name]
    if seed_issuance:
        event_hash = f"ISSUE-HASH-{name}"
        rt.env.insert_raw(
            "Contract LG Amendment",
            {
                "name": f"CLGA-ISSUE-{name}",
                "event_key": f"issuance-{name}",
                "guarantee": name,
                "bank_credit_facility": facility,
                "company": "NM Contracting",
                "project": "PROJ-NM",
                "currency": "EGP",
                "company_currency": "EGP",
                "event_type": "Issuance",
                "status": "Posted",
                "bank_reference": f"ISSUE-{name}",
                "effective_date": "2026-01-01",
                "posting_date": "2026-01-01",
                "face_before": "0.00",
                "face_after": face,
                "face_delta": face,
                "margin_before": "0.00",
                "margin_after": margin,
                "margin_delta": margin,
                "commission_amount": "0.00",
                "called_amount": "0.00",
                "called_margin_applied": "0.00",
                "called_shortfall_amount": "0.00",
                "expiry_before": "",
                "expiry_after": "2027-01-01",
                "status_before": "Draft",
                "status_after": "Issued",
                "called_total_before": "0.00",
                "margin_refunded_before": "0.00",
                "commissions_before": "0.00",
                "event_hash": event_hash,
                "prior_event_hash": "",
            },
        )
        guarantee["last_event_hash"] = event_hash
    return guarantee


def _make_request(rt, *, name="CLGR-1", guarantee="CBG-1", amount="15000", **overrides):
    amount = _money(amount)
    data = {
        "name": name,
        "guarantee": guarantee,
        "company": "NM Contracting",
        "project": "PROJ-NM",
        "currency": "EGP",
        "status": "Requested",
        "certificate_type": "IPC Contract Certificate",
        "certificate": "ICC-1",
        "requested_amount": amount,
        "endorsed_amount": "0.00",
        "remaining_principal": amount,
        "required_cover": "0.00",
        "eligible_recoveries": amount,
        "outstanding_requests": "0.00",
        "bank_request_reference": "BANK-REQ-1",
        "evidence_reference": "request-advice",
        "effective_date": "2026-12-01",
        "prepared_by": "preparer@example.com",
        "prepared_on": "2026-12-01 09:00:00",
    }
    data.update(overrides)
    return rt.env.insert_raw("Contract LG Reduction Request", data)


def _configure_service(service, rt):
    service._current_user = lambda: "finance@example.com"
    service._require_finance = lambda user, label: None
    service._require_role = lambda user, roles, label: None
    service._enforce_scope = lambda project, boq: None
    _install_account_stubs(service, [])


def _load_request(rt, name="CLGR-1"):
    return rt.env.tables["Contract LG Reduction Request"][name]


def _load_events(rt, guarantee="CBG-1", event_type=None):
    return [
        row
        for row in rt.env.tables.get("Contract LG Amendment", {}).values()
        if row.get("guarantee") == guarantee and (event_type is None or row.get("event_type") == event_type)
    ]


def _endorse(service, request="CLGR-1", amount="5000", reference="ADV-1", evidence="advice-1", **kwargs):
    return service.endorse_reduction_request(
        request,
        amount=amount,
        bank_reference=reference,
        evidence_reference=evidence,
        effective_date=kwargs.pop("effective_date", "2026-12-15"),
        posting_date=kwargs.pop("posting_date", "2026-12-15"),
        **kwargs,
    )


def test_endorse_partial_and_full_retry_is_exact_idempotent_replay():
    with slice2c._slice2c_runtime() as rt:
        _hf, bg, _settlement, service, _held = _load_modules(rt)
        _configure_service(service, rt)
        _make_facility(rt)
        _make_guarantee(rt, face="200000")
        _make_request(rt, amount="15000")

        first = _endorse(service, amount="5000", reference="ADV-1")
        request = _load_request(rt)
        guarantee = rt.env.tables["Contract Bank Guarantee"]["CBG-1"]
        assert request["endorsed_amount"] == "5000"
        assert request["status"] == bg.REQUEST_PARTIALLY_ENDORSED
        assert request["last_event"] == first.name
        assert guarantee["current_active_face_value"] == "195000"
        assert len(_load_events(rt, event_type=bg.EVENT_REDUCTION)) == 1

        replay = _endorse(service, amount="5000", reference="ADV-1")
        assert replay.name == first.name
        request = _load_request(rt)
        guarantee = rt.env.tables["Contract Bank Guarantee"]["CBG-1"]
        assert request["endorsed_amount"] == "5000"
        assert request["status"] == bg.REQUEST_PARTIALLY_ENDORSED
        assert guarantee["current_active_face_value"] == "195000"
        assert len(_load_events(rt, event_type=bg.EVENT_REDUCTION)) == 1

        second = _endorse(service, amount="10000", reference="ADV-2", evidence="advice-2")
        request = _load_request(rt)
        guarantee = rt.env.tables["Contract Bank Guarantee"]["CBG-1"]
        assert request["endorsed_amount"] == "15000"
        assert request["status"] == bg.REQUEST_ENDORSED
        assert request["last_event"] == second.name
        assert guarantee["current_active_face_value"] == "185000"

        # Replaying an earlier partial after the request is fully endorsed must not
        # reopen it, double-count the amount or move face again.
        replay_first = _endorse(service, amount="5000", reference="ADV-1")
        assert replay_first.name == first.name
        request = _load_request(rt)
        guarantee = rt.env.tables["Contract Bank Guarantee"]["CBG-1"]
        assert request["endorsed_amount"] == "15000"
        assert request["status"] == bg.REQUEST_ENDORSED
        assert request["last_event"] == second.name
        assert guarantee["current_active_face_value"] == "185000"
        assert len(_load_events(rt, event_type=bg.EVENT_REDUCTION)) == 2


def test_reused_bank_reference_refuses_changed_amount_request_or_evidence():
    with slice2c._slice2c_runtime() as rt:
        _hf, bg, _settlement, service, _held = _load_modules(rt)
        _configure_service(service, rt)
        _make_facility(rt)
        _make_guarantee(rt, face="200000")
        _make_request(rt, name="CLGR-1", amount="15000")
        _make_request(rt, name="CLGR-2", amount="5000")
        _endorse(service, request="CLGR-1", amount="5000", reference="ADV-1", evidence="advice-1")

        with pytest.raises(rt.frappe.ValidationError):
            _endorse(service, request="CLGR-1", amount="4000", reference="ADV-1")
        with pytest.raises(rt.frappe.ValidationError):
            _endorse(service, request="CLGR-1", amount="5000", reference="ADV-1", evidence="advice-2")
        # A second request cannot silently reuse the first request's bank reference.
        with pytest.raises(rt.frappe.ValidationError):
            _endorse(service, request="CLGR-2", amount="5000", reference="ADV-1")

        assert _load_request(rt, "CLGR-1")["endorsed_amount"] == "5000"
        assert _load_request(rt, "CLGR-2")["endorsed_amount"] == "0.00"
        assert rt.env.tables["Contract Bank Guarantee"]["CBG-1"]["current_active_face_value"] == "195000"
        assert len(_load_events(rt, event_type=bg.EVENT_REDUCTION)) == 1


def test_endorsement_relocks_request_before_using_its_state():
    with slice2c._slice2c_runtime() as rt:
        _hf, bg, _settlement, service, _held = _load_modules(rt)
        _configure_service(service, rt)
        _make_facility(rt)
        _make_guarantee(rt, face="200000")
        _make_request(rt, amount="15000")

        lock_order = []
        original_lock = service._lock_row

        def recording_lock(doctype, name):
            lock_order.append(doctype)
            return original_lock(doctype, name)

        service._lock_row = recording_lock

        original_lock_pair = service._lock_facility_and_guarantee

        def advance_request_after_locking(name):
            result = original_lock_pair(name)
            # Simulate a concurrent transaction that committed a full endorsement while
            # this request waited for the guarantee lock.  The request must be re-read
            # under its own lock, not trusted from the pre-lock document.
            rt.env.tables["Contract LG Reduction Request"]["CLGR-1"]["status"] = bg.REQUEST_ENDORSED
            rt.env.tables["Contract LG Reduction Request"]["CLGR-1"]["endorsed_amount"] = "15000"
            return result

        service._lock_facility_and_guarantee = advance_request_after_locking
        with pytest.raises(rt.frappe.ValidationError):
            _endorse(service, amount="5000", reference="ADV-CONCURRENT")

        assert lock_order[:3] == [
            "Bank Credit Facility",
            "Contract Bank Guarantee",
            "Contract LG Reduction Request",
        ]
        assert _load_events(rt, event_type=bg.EVENT_REDUCTION) == []


def test_reversal_after_multiple_endorsements_restores_exact_request_state():
    with slice2c._slice2c_runtime() as rt:
        _hf, bg, _settlement, service, _held = _load_modules(rt)
        _configure_service(service, rt)
        _make_facility(rt)
        _make_guarantee(rt, face="200000")
        _make_request(rt, amount="15000")

        first = _endorse(service, amount="5000", reference="ADV-1", evidence="advice-1")
        second = _endorse(service, amount="10000", reference="ADV-2", evidence="advice-2")
        request = _load_request(rt)
        assert request["endorsed_amount"] == "15000"
        assert request["status"] == bg.REQUEST_ENDORSED
        assert request["last_event"] == second.name
        assert request["bank_reference"] == "ADV-2"

        service.reverse_guarantee_event(second.name, reason="Bank corrected the second advice")
        request = _load_request(rt)
        guarantee = rt.env.tables["Contract Bank Guarantee"]["CBG-1"]
        assert request["endorsed_amount"] == "5000"
        assert request["status"] == bg.REQUEST_PARTIALLY_ENDORSED
        assert request["last_event"] == first.name
        assert request["bank_reference"] == "ADV-1"
        assert guarantee["current_active_face_value"] == "195000"
        assert guarantee["status"] == bg.GUARANTEE_PARTIALLY_REDUCED

        service.reverse_guarantee_event(first.name, reason="Bank cancelled the remaining advice")
        request = _load_request(rt)
        guarantee = rt.env.tables["Contract Bank Guarantee"]["CBG-1"]
        assert request["endorsed_amount"] == "0"
        assert request["status"] == bg.REQUEST_REQUESTED
        assert not request["last_event"]
        assert request["bank_reference"] == ""
        assert guarantee["current_active_face_value"] == "200000"
        assert guarantee["status"] == bg.GUARANTEE_ISSUED
        assert {row["status"] for row in _load_events(rt, event_type=bg.EVENT_REDUCTION)} == {"Reversed"}


def test_generic_event_path_cannot_link_a_reduction_request():
    with slice2c._slice2c_runtime() as rt:
        _hf, bg, _settlement, service, _held = _load_modules(rt)
        _configure_service(service, rt)
        _make_facility(rt)
        _make_guarantee(rt, face="200000")
        _make_request(rt, amount="15000")

        with pytest.raises(rt.frappe.PermissionError):
            service.post_guarantee_event(
                "CBG-1",
                bg.EVENT_REDUCTION,
                amount="5000",
                bank_reference="ADV-BYPASS",
                evidence_reference="advice-bypass",
                effective_date="2026-12-15",
                reduction_request="CLGR-1",
            )
        with pytest.raises(rt.frappe.PermissionError):
            service.confirm_reduction(
                "CBG-1",
                amount="5000",
                bank_reference="ADV-BYPASS-2",
                evidence_reference="advice-bypass",
                effective_date="2026-12-15",
                reduction_request="CLGR-1",
            )
        assert _load_request(rt)["endorsed_amount"] == "0.00"
        assert _load_events(rt, event_type=bg.EVENT_REDUCTION) == []
        assert rt.env.tables["Contract Bank Guarantee"]["CBG-1"]["current_active_face_value"] == "200000.00"


def test_return_retry_is_idempotent_after_the_face_is_released():
    with slice2c._slice2c_runtime() as rt:
        _hf, bg, _settlement, service, _held = _load_modules(rt)
        _configure_service(service, rt)
        _make_facility(rt)
        _make_guarantee(rt, face="100000", margin="25000", reserved="0")

        first = service.confirm_return(
            "CBG-1",
            bank_reference="ADV-RETURN-1",
            evidence_reference="advice-return-1",
            effective_date="2026-12-15",
        )
        assert first.status == "Posted"
        assert first.face_delta == "-100000"
        assert rt.env.tables["Contract Bank Guarantee"]["CBG-1"]["status"] == bg.GUARANTEE_RETURNED

        replay = service.confirm_return(
            "CBG-1",
            bank_reference="ADV-RETURN-1",
            evidence_reference="advice-return-1",
            effective_date="2026-12-15",
        )
        assert replay.name == first.name
        assert rt.env.tables["Contract Bank Guarantee"]["CBG-1"]["current_active_face_value"] == "0"
        assert len(_load_events(rt, event_type=bg.EVENT_RETURN)) == 1


def test_voluntary_reduction_and_return_cannot_strand_reserved_cover():
    with slice2c._slice2c_runtime() as rt:
        _hf, bg, _settlement, service, _held = _load_modules(rt)
        _configure_service(service, rt)
        _make_facility(rt)
        _make_guarantee(rt, face="100000", margin="25000", reserved="60000")

        with pytest.raises(rt.frappe.ValidationError):
            service.confirm_reduction(
                "CBG-1",
                amount="50000",
                bank_reference="ADV-STRAND",
                evidence_reference="advice-strand",
                effective_date="2026-12-15",
            )
        assert _load_events(rt, event_type=bg.EVENT_REDUCTION) == []
        assert rt.env.tables["Contract Bank Guarantee"]["CBG-1"]["current_active_face_value"] == "100000.00"

        # A reduction that still leaves the full reservation covered is allowed.
        allowed = service.confirm_reduction(
            "CBG-1",
            amount="40000",
            bank_reference="ADV-COVERED",
            evidence_reference="advice-covered",
            effective_date="2026-12-15",
        )
        assert allowed.status == "Posted"
        assert rt.env.tables["Contract Bank Guarantee"]["CBG-1"]["current_active_face_value"] == "60000"

        # Returning the remaining face would wipe out reserved cover.
        with pytest.raises(rt.frappe.ValidationError):
            service.confirm_return(
                "CBG-1",
                bank_reference="ADV-RETURN",
                evidence_reference="advice-return",
                effective_date="2026-12-15",
            )
        assert rt.env.tables["Contract Bank Guarantee"]["CBG-1"]["current_active_face_value"] == "60000"


def test_bank_call_over_impaired_reserved_cover_is_recorded_with_audit_note():
    with slice2c._slice2c_runtime() as rt:
        _hf, bg, _settlement, service, _held = _load_modules(rt)
        _configure_service(service, rt)
        _make_facility(rt)
        _make_guarantee(rt, face="100000", margin="25000", reserved="60000")

        event = service.liquidate_guarantee(
            "CBG-1",
            called_amount="50000",
            margin_applied="10000",
            bank_reference="ADV-CALL",
            evidence_reference="bank-call-advice",
            effective_date="2026-12-15",
        )
        guarantee = rt.env.tables["Contract Bank Guarantee"]["CBG-1"]
        assert event.status == "Posted"
        assert event.face_delta == "-50000"
        assert "Reserved retention-LG cover impaired by bank call" in event.notes
        assert "reserved 60000" in event.notes
        assert "face after 50000" in event.notes
        assert guarantee["current_active_face_value"] == "50000"
        assert guarantee["current_cash_margin_held"] == "15000"
        assert guarantee["status"] == bg.GUARANTEE_LIQUIDATED


def test_issuance_reversal_cannot_strand_reserved_cover():
    with slice2c._slice2c_runtime() as rt:
        _hf, bg, _settlement, service, _held = _load_modules(rt)
        _configure_service(service, rt)
        _make_facility(rt)
        _make_guarantee(rt, face="100000", margin="25000", reserved="60000", seed_issuance=False)
        guarantee = rt.env.tables["Contract Bank Guarantee"]["CBG-1"]
        guarantee["last_event_hash"] = "EVENT-HASH-1"
        rt.env.insert_raw(
            "Contract LG Amendment",
            {
                "name": "CLGA-1",
                "event_key": "event-key-1",
                "guarantee": "CBG-1",
                "bank_credit_facility": "BCF-1",
                "company": "NM Contracting",
                "project": "PROJ-NM",
                "currency": "EGP",
                "company_currency": "EGP",
                "event_type": bg.EVENT_ISSUANCE,
                "status": "Posted",
                "bank_reference": "ISSUE-1",
                "effective_date": "2026-01-01",
                "posting_date": "2026-01-01",
                "face_before": "0",
                "face_after": "100000",
                "face_delta": "100000",
                "margin_before": "0",
                "margin_after": "25000",
                "margin_delta": "25000",
                "commission_amount": "0",
                "called_amount": "0",
                "called_margin_applied": "0",
                "called_shortfall_amount": "0",
                "expiry_before": "",
                "expiry_after": "2027-01-01",
                "status_before": "Draft",
                "status_after": "Issued",
                "called_total_before": "0",
                "margin_refunded_before": "0",
                "commissions_before": "0",
                "event_hash": "EVENT-HASH-1",
                "prior_event_hash": "",
            },
        )
        with pytest.raises(rt.frappe.ValidationError):
            service.reverse_guarantee_event("CLGA-1", reason="Test issuance reversal")
        assert rt.env.tables["Contract Bank Guarantee"]["CBG-1"]["status"] == bg.GUARANTEE_ISSUED
        assert rt.env.tables["Contract Bank Guarantee"]["CBG-1"]["reserved_cover_amount"] == "60000.00"
        assert rt.env.tables["Contract LG Amendment"]["CLGA-1"]["status"] == "Posted"


def test_gl_queries_select_the_fields_booking_attribution_reads():
    """Regression: attribution reads GL ``account`` and voucher identity.

    Live vouchers exposed two silent failures: ``_gl_rows`` omitted ``gl.account`` so
    ``_booking_detail_text`` could never find the deduction row, and
    ``_voucher_booked_on_pool`` omitted ``gl.voucher_type``/``gl.voucher_no`` so the same
    lookup always returned an empty detail and the removal guard saw zero booked funds.
    """
    with slice2c._slice2c_runtime() as rt:
        _hf, _bg, _settlement, _service, held = _load_modules(rt)
        pool = _DictObj(
            {
                "name": "HFP-1",
                "company": "NM Contracting",
                "project": "PROJ-NM",
                "receivable_account": "Retention Asset",
                "cost_center": "CC-1",
                "rule_code": "R-40",
                "summary_bucket": "Initial Retention",
            }
        )
        held._account_snapshot = lambda account: {}
        held._pool_stream = lambda current_pool, *, current=False: [current_pool]
        held._booking_detail_text = lambda voucher_type, row: ""
        captured = []

        def fake_sql(query, values=None, as_dict=True, **kwargs):
            captured.append(query)
            return []

        held.frappe.db.sql = fake_sql
        held._gl_rows(pool)
        assert "gl.account" in captured[-1]

        held._voucher_booked_on_pool(pool, "Payment Entry", "PE-1")
        query = captured[-1]
        assert "gl.voucher_type" in query
        assert "gl.voucher_no" in query


def test_mixed_invoice_deduction_rows_pair_with_native_gl_order():
    """Regression: native deduction GL rows carry no ``voucher_detail_no``.

    A mixed-invoice Payment Entry can have several deductions on the same account with
    identical amounts.  The service must pair the GL rows with the child deduction rows
    in native creation order (and account/amount), not return the first account match, or
    every shared-stream row is attributed to the first rule/invoice.
    """
    with slice2c._slice2c_runtime() as rt:
        _hf, _bg, _settlement, _service, held = _load_modules(rt)
        account = "Initial Retention Receivable"
        pe = _DictObj(
            {
                "name": "PE-MIXED",
                "deductions": [
                    {
                        "name": "D1",
                        "account": account,
                        "amount": "2000",
                        "is_exchange_gain_loss": 0,
                        "description": "IPC-INVOICE::SI-1::IPC-COMPONENT::Initial Retention::IPC-RULE::40",
                    },
                    {
                        "name": "D2",
                        "account": account,
                        "amount": "2000",
                        "is_exchange_gain_loss": 0,
                        "description": "IPC-INVOICE::SI-1::IPC-COMPONENT::Initial Retention::IPC-RULE::45",
                    },
                    {
                        "name": "D3",
                        "account": account,
                        "amount": "2000",
                        "is_exchange_gain_loss": 0,
                        "description": "IPC-INVOICE::SI-2::IPC-COMPONENT::Initial Retention::IPC-RULE::40",
                    },
                    {
                        "name": "D4",
                        "account": account,
                        "amount": "2000",
                        "is_exchange_gain_loss": 0,
                        "description": "IPC-INVOICE::SI-2::IPC-COMPONENT::Initial Retention::IPC-RULE::45",
                    },
                ],
            }
        )
        gl_rows = [
            _DictObj({"name": "GL-OTHER", "account": "Other Account", "debit": "9999", "credit": "0"})
        ] + [
            _DictObj({"name": f"GL-{index}", "account": account, "debit": "2000", "credit": "0"})
            for index in range(1, 5)
        ]
        sql_calls = []

        def fake_sql(query, values=None, as_dict=True, **kwargs):
            sql_calls.append((query, values))
            return gl_rows

        held.frappe.get_doc = lambda *args, **kwargs: pe
        held.frappe.db.sql = fake_sql

        for index, expected in enumerate(("40", "45", "40", "45"), start=1):
            detail = _DictObj(
                {
                    "name": f"GL-{index}",
                    "voucher_type": "Payment Entry",
                    "voucher_no": "PE-MIXED",
                    "voucher_detail_no": None,
                    "account": account,
                    "debit": "2000",
                    "credit": "0",
                }
            )
            text = held._booking_detail_text("Payment Entry", detail)
            assert held._parse_rule_token(text) == expected
            assert held._pe_deduction_row_for_gl(pe, detail).get("name") == f"D{index}"
        assert sql_calls
        assert all(values == ("PE-MIXED",) for _query, values in sql_calls)
        assert all(" IN (" not in query for query, _values in sql_calls)
