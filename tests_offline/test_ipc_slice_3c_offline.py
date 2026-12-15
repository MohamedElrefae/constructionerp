"""Offline Slice 3C stage-one tests: pure held-fund pool/release/offset arithmetic.

These tests exercise the real ``construction/services/ipc_held_funds.py`` Decimal module
through ``importlib``.  They cover the money contract, reservation state machine,
idempotency fingerprints, split cash/forfeit settlement and certified-vs-booked separation
before any live MariaDB voucher test is authorized.
"""

from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location(
        "ipc_held_funds", ROOT / "construction/services/ipc_held_funds.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


hf = _load()


def _dec(value):
    return Decimal(str(value))


def _pool_key(**overrides):
    data = {
        "company": "NM Contracting",
        "project": "PROJ-NM",
        "customer": "NUCA Client",
        "contract_reference": "CT-001",
        "currency": "EGP",
        "pool_code": "INIT-RET",
    }
    data.update(overrides)
    return hf.canonical_pool_key(**data)


def test_pool_key_is_stable_and_dimension_bounded():
    key = _pool_key()
    assert key == "NM Contracting::PROJ-NM::NUCA Client::CT-001::EGP::INIT-RET"
    assert key == _pool_key()
    assert _pool_key(pool_code="FINAL-RET") != key
    with pytest.raises(hf.HeldFundError) as exc:
        _pool_key(contract_reference="CT::001")
    assert exc.value.code == "invalid_pool_key"
    with pytest.raises(hf.HeldFundError):
        _pool_key(project="")


def test_only_releasable_deduction_buckets_can_own_a_pool():
    assert (
        hf.validate_pool_bucket("Initial Retention", hf.RELEASABLE_ACCOUNTING_CLASS, is_releasable=1)
        == "Initial Retention"
    )
    assert (
        hf.validate_pool_bucket(
            "Insurance / Social Insurance", hf.RELEASABLE_ACCOUNTING_CLASS, is_releasable=1
        )
        == "Insurance / Social Insurance"
    )
    with pytest.raises(hf.HeldFundError) as exc:
        hf.validate_pool_bucket("Initial Retention", "Non-Refundable Backcharge / Expense", is_releasable=1)
    assert exc.value.code == "not_releasable"
    with pytest.raises(hf.HeldFundError) as exc:
        hf.validate_pool_bucket("Initial Retention", hf.RELEASABLE_ACCOUNTING_CLASS, is_releasable=0)
    assert exc.value.code == "not_releasable"
    with pytest.raises(hf.HeldFundError) as exc:
        hf.validate_pool_bucket("VAT Withheld", hf.RELEASABLE_ACCOUNTING_CLASS, is_releasable=1)
    assert exc.value.code == "unsupported_pool_bucket"


def test_mixed_schedule_skips_non_releasable_rules_but_rejects_flagged_ones():
    # §4.2 also contains stockpiles, advance recovery, taxes and non-refundable charges.
    for bucket, accounting_class in (
        ("Stockpiled Materials (Net)", "Contractual Addition"),
        ("Advance Recovery", "Advance Amortization"),
        ("VAT Withheld", "Tax / Authority Remittance Clearing"),
        ("Penalty / Liquidated Damages", "Non-Refundable Backcharge / Expense"),
    ):
        assert hf.releasable_rule_bucket(bucket, accounting_class, is_releasable=0) is None
    assert (
        hf.releasable_rule_bucket("Initial Retention", hf.RELEASABLE_ACCOUNTING_CLASS, is_releasable=1)
        == "Initial Retention"
    )
    with pytest.raises(hf.HeldFundError) as exc:
        hf.releasable_rule_bucket("VAT Withheld", hf.RELEASABLE_ACCOUNTING_CLASS, is_releasable=1)
    assert exc.value.code == "unsupported_pool_bucket"


def test_rule_token_is_parsed_and_removed_from_component_detail():
    raw = "IPC-INVOICE::SI-1::IPC-COMPONENT::Initial Retention::IPC-RULE::R-40"
    assert hf.parse_rule_token(raw) == "R-40"
    assert hf.strip_rule_token(raw) == "IPC-INVOICE::SI-1::IPC-COMPONENT::Initial Retention"
    assert hf.parse_rule_token("IPC-COMPONENT::Initial Retention") is None
    assert hf.parse_rule_token("") is None
    assert hf.strip_rule_token("plain note") == "plain note"


def test_booked_row_ownership_prefers_explicit_rule_and_fails_closed_without_one():
    assert hf.booked_row_owned(rule_code="R-40", pool_rule_code="R-40", sibling_count=2)
    assert not hf.booked_row_owned(rule_code="R-50", pool_rule_code="R-40", sibling_count=2)
    # Legacy single-rule component token still works.
    assert hf.booked_row_owned(rule_code=None, pool_rule_code="R-40", sibling_count=1)
    # Two rules share the bucket but the voucher has no rule detail: ambiguous, no owner.
    assert not hf.booked_row_owned(rule_code=None, pool_rule_code="R-40", sibling_count=2)


def test_cash_release_and_documented_split_are_balanced():
    cash = hf.validate_release_amounts(
        settlement_path=hf.PATH_CASH,
        release_amount="20000",
        cash_amount="20000",
        offset_amount="0",
    )
    assert cash["release_amount"] == _dec("20000")
    assert cash["is_split"] is False

    split = hf.validate_release_amounts(
        settlement_path=hf.PATH_OFFSET,
        release_amount="20000",
        cash_amount="12500.00",
        offset_amount="7500.00",
    )
    assert split["cash_amount"] == _dec("12500.00")
    assert split["offset_amount"] == _dec("7500.00")
    assert split["is_split"] is True

    all_offset = hf.validate_release_amounts(
        settlement_path=hf.PATH_OFFSET,
        release_amount="20000",
        cash_amount="0",
        offset_amount="20000",
    )
    assert all_offset["has_cash"] is False and all_offset["has_offset"] is True


def test_invalid_splits_fail_closed():
    with pytest.raises(hf.HeldFundError) as exc:
        hf.validate_release_amounts(
            settlement_path=hf.PATH_CASH, release_amount="20000", cash_amount="19000", offset_amount="1000"
        )
    assert exc.value.code == "cash_release_split"
    with pytest.raises(hf.HeldFundError) as exc:
        hf.validate_release_amounts(
            settlement_path=hf.PATH_OFFSET, release_amount="20000", cash_amount="20000", offset_amount="0"
        )
    assert exc.value.code == "offset_required"
    with pytest.raises(hf.HeldFundError) as exc:
        hf.validate_release_amounts(
            settlement_path=hf.PATH_OFFSET, release_amount="20000", cash_amount="10000", offset_amount="9000"
        )
    assert exc.value.code == "split_mismatch"
    with pytest.raises(hf.HeldFundError) as exc:
        hf.validate_release_amounts(
            settlement_path=hf.PATH_CASH, release_amount="-1", cash_amount="-1", offset_amount="0"
        )
    assert exc.value.code == "invalid_amount"
    with pytest.raises(hf.HeldFundError) as exc:
        hf.validate_release_amounts(
            settlement_path=hf.PATH_CASH, release_amount=20000.0, cash_amount=20000.0, offset_amount=0
        )
    assert exc.value.code == "invalid_amount"


def test_stage_two_retention_lg_path_is_cash_only():
    lg = hf.validate_release_amounts(
        settlement_path=hf.PATH_LG,
        release_amount="20000",
        cash_amount="20000",
        offset_amount="0",
    )
    assert lg["has_cash"] is True and lg["has_offset"] is False
    with pytest.raises(hf.HeldFundError) as exc:
        hf.validate_release_amounts(
            settlement_path=hf.PATH_LG,
            release_amount="20000",
            cash_amount="19000",
            offset_amount="1000",
        )
    assert exc.value.code == "lg_release_split"


def test_two_requests_against_31000_leave_balances_intact_on_rejection():
    initial = hf.pool_balances(
        opening_booked_balance="31000",
        booked_withholdings="0",
        settled_releases="0",
        active_reservations="0",
    )
    assert initial["available_amount"] == _dec("31000")

    first = hf.ensure_release_fits(available_amount=initial["available_amount"], requested_amount="20000")
    assert first["available_after"] == _dec("11000")
    reserved = hf.pool_balances(
        opening_booked_balance="31000",
        booked_withholdings="0",
        settled_releases="0",
        active_reservations="20000",
    )
    assert reserved["available_amount"] == _dec("11000")

    with pytest.raises(hf.HeldFundError) as exc:
        hf.ensure_release_fits(available_amount=reserved["available_amount"], requested_amount="20000")
    assert exc.value.code == "insufficient_available"
    # The rejected second request did not mutate the pool.
    assert reserved["available_amount"] == _dec("11000")
    assert reserved["active_reservations"] == _dec("20000")


def test_negative_pool_components_are_not_silently_clamped():
    with pytest.raises(hf.HeldFundError) as exc:
        hf.pool_balances(
            opening_booked_balance="31000",
            booked_withholdings="-1",
            settled_releases="0",
            active_reservations="0",
        )
    assert exc.value.code == "negative_pool_component"


def test_release_state_machine_reservation_is_consumed_once():
    approved = hf.reservation_effect(
        status=hf.STATUS_FINANCE_VERIFIED,
        settlement_state=hf.SETTLEMENT_NOT_SETTLED,
        reservation_active=0,
        event=hf.EVENT_APPROVE,
    )
    assert approved == {
        "status": hf.STATUS_APPROVED,
        "settlement_state": hf.SETTLEMENT_NOT_SETTLED,
        "reservation_active": 1,
    }
    settled = hf.reservation_effect(
        status=approved["status"],
        settlement_state=approved["settlement_state"],
        reservation_active=approved["reservation_active"],
        event=hf.EVENT_SETTLE,
    )
    assert settled == {
        "status": hf.STATUS_SETTLED,
        "settlement_state": hf.SETTLEMENT_SETTLED,
        "reservation_active": 0,
    }
    reversed_state = hf.reservation_effect(
        status=settled["status"],
        settlement_state=settled["settlement_state"],
        reservation_active=settled["reservation_active"],
        event=hf.EVENT_REVERSE,
    )
    assert reversed_state == {
        "status": hf.STATUS_APPROVED,
        "settlement_state": hf.SETTLEMENT_REVERSED,
        "reservation_active": 1,
    }
    cancelled = hf.reservation_effect(
        status=reversed_state["status"],
        settlement_state=reversed_state["settlement_state"],
        reservation_active=reversed_state["reservation_active"],
        event=hf.EVENT_CANCEL,
    )
    assert cancelled["status"] == hf.STATUS_CANCELLED
    assert cancelled["reservation_active"] == 0


def test_invalid_release_transitions_are_refused():
    with pytest.raises(hf.HeldFundError) as exc:
        hf.validate_transition(status=hf.STATUS_DRAFT, event=hf.EVENT_APPROVE)
    assert exc.value.code == "invalid_transition"
    with pytest.raises(hf.HeldFundError) as exc:
        hf.validate_transition(
            status=hf.STATUS_APPROVED,
            event=hf.EVENT_SETTLE,
            settlement_state=hf.SETTLEMENT_NOT_SETTLED,
            reservation_active=0,
        )
    assert exc.value.code == "reservation_missing"
    with pytest.raises(hf.HeldFundError) as exc:
        hf.validate_transition(
            status=hf.STATUS_SETTLED,
            event=hf.EVENT_SETTLE,
            settlement_state=hf.SETTLEMENT_SETTLED,
            reservation_active=0,
        )
    assert exc.value.code == "already_settled"
    with pytest.raises(hf.HeldFundError) as exc:
        hf.validate_transition(
            status=hf.STATUS_SETTLED,
            event=hf.EVENT_CANCEL,
            settlement_state=hf.SETTLEMENT_SETTLED,
            reservation_active=0,
        )
    assert exc.value.code == "settlement_posted"


def test_certified_awaiting_booking_is_distinct_from_available():
    result = hf.certified_awaiting_booking(
        certified_cumulative="31000", opening_certified="20000", booked_withholdings="6000"
    )
    assert result["certified_since_cutover"] == _dec("11000")
    assert result["certified_awaiting_booking"] == _dec("5000")
    assert result["certified_over_booked"] == _dec("0")
    over = hf.certified_awaiting_booking(
        certified_cumulative="31000", opening_certified="20000", booked_withholdings="12000"
    )
    assert over["certified_awaiting_booking"] == _dec("0")
    assert over["certified_over_booked"] == _dec("1000")


def test_release_and_approval_hashes_are_stable_and_change_with_economics():
    payload = {
        "pool_key": _pool_key(),
        "release_amount": "20000",
        "cash_amount": "20000",
        "offset_amount": "0",
        "settlement_path": hf.PATH_CASH,
        "release_trigger": hf.TRIGGER_INITIAL_HANDOVER,
        "tranche_reference": "TR-1",
        "evidence_sha256": "a" * 64,
        "offset_expense_account": "",
        "bank_account": "Bank - NM",
        "posting_date": "2026-12-15",
    }
    assert hf.release_payload_hash(**payload) == hf.release_payload_hash(**payload)
    changed = dict(payload, release_amount="20001")
    assert hf.release_payload_hash(**changed) != hf.release_payload_hash(**payload)
    changed = dict(payload, evidence_sha256="b" * 64)
    assert hf.release_payload_hash(**changed) != hf.release_payload_hash(**payload)

    approval = hf.approval_hash(
        **payload,
        prepared_by="qs@test.local",
        finance_verified_by="finance@test.local",
        commercial_approved_by="commercial@test.local",
        approval_time="2026-12-15 09:00:00",
    )
    assert approval == hf.approval_hash(
        **payload,
        prepared_by="qs@test.local",
        finance_verified_by="finance@test.local",
        commercial_approved_by="commercial@test.local",
        approval_time="2026-12-15 09:00:00",
    )
    assert approval != hf.approval_hash(
        **payload,
        prepared_by="qs@test.local",
        finance_verified_by="finance@test.local",
        commercial_approved_by="other@test.local",
        approval_time="2026-12-15 09:00:00",
    )


def test_release_idempotency_fingerprint_reuses_or_rejects():
    kwargs = {
        "pool_key": _pool_key(),
        "release_amount": "20000",
        "cash_amount": "20000",
        "offset_amount": "0",
        "settlement_path": hf.PATH_CASH,
        "release_trigger": hf.TRIGGER_INITIAL_HANDOVER,
        "tranche_reference": "TR-1",
        "evidence_sha256": "a" * 64,
        "offset_expense_account": "",
        "bank_account": "Bank - NM",
        "posting_date": "2026-12-15",
    }
    first = hf.release_operation_fingerprint(**kwargs)
    assert first == hf.release_operation_fingerprint(**kwargs)
    reject = dict(kwargs, release_amount="21000")
    assert first != hf.release_operation_fingerprint(**reject)


def test_settlement_request_identity_is_not_the_voucher_hash():
    request = hf.settlement_operation_fingerprint(
        release_name="CHFR-1",
        pool_key=_pool_key(),
        release_amount="20000",
        settlement_path=hf.PATH_CASH,
        cash_amount="20000",
        offset_amount="0",
        bank_account="Bank - NM",
        offset_expense_account="",
        posting_date="2026-12-15",
    )
    voucher = hf.settlement_hash(
        release_name="CHFR-1",
        pool_key=_pool_key(),
        release_amount="20000",
        settlement_voucher_type="Journal Entry",
        settlement_voucher_no="JV-1",
        posting_date="2026-12-15",
    )
    assert request == hf.settlement_operation_fingerprint(
        release_name="CHFR-1",
        pool_key=_pool_key(),
        release_amount="20000",
        settlement_path=hf.PATH_CASH,
        cash_amount="20000",
        offset_amount="0",
        bank_account="Bank - NM",
        offset_expense_account="",
        posting_date="2026-12-15",
    )
    assert request != voucher
    # A retry after reversal is a new voucher, so only the request identity is stable.
    second_voucher = hf.settlement_hash(
        release_name="CHFR-1",
        pool_key=_pool_key(),
        release_amount="20000",
        settlement_voucher_type="Journal Entry",
        settlement_voucher_no="JV-2",
        posting_date="2026-12-15",
    )
    assert voucher != second_voucher


def test_settlement_rows_are_balanced_for_cash_and_split():
    cash_rows = hf.build_settlement_rows(
        release_amount="20000",
        cash_amount="20000",
        offset_amount="0",
        settlement_path=hf.PATH_CASH,
        bank_account="Bank - NM",
        offset_expense_account="",
    )
    assert [row["side"] for row in cash_rows] == ["debit", "credit"]
    assert sum(row["amount"] for row in cash_rows if row["side"] == "debit") == _dec("20000")
    assert sum(row["amount"] for row in cash_rows if row["side"] == "credit") == _dec("20000")

    split_rows = hf.build_settlement_rows(
        release_amount="20000",
        cash_amount="12500",
        offset_amount="7500",
        settlement_path=hf.PATH_OFFSET,
        bank_account="Bank - NM",
        offset_expense_account="Penalty Expense - NM",
    )
    assert {row["kind"] for row in split_rows} == {"cash", "offset", "pool"}
    assert sum(row["amount"] for row in split_rows if row["side"] == "debit") == _dec("20000")
    assert sum(row["amount"] for row in split_rows if row["side"] == "credit") == _dec("20000")

    with pytest.raises(hf.HeldFundError) as exc:
        hf.build_settlement_rows(
            release_amount="20000",
            cash_amount="20000",
            offset_amount="0",
            settlement_path=hf.PATH_CASH,
            bank_account="",
            offset_expense_account="",
        )
    assert exc.value.code == "bank_account_required"
    with pytest.raises(hf.HeldFundError) as exc:
        hf.build_settlement_rows(
            release_amount="20000",
            cash_amount="0",
            offset_amount="20000",
            settlement_path=hf.PATH_OFFSET,
            bank_account="",
            offset_expense_account="",
        )
    assert exc.value.code == "offset_account_required"
