"""Offline Slice 3C stage-two tests: facilities, guarantees, events and LG cover.

These tests exercise the real ``construction/services/ipc_bank_guarantees.py`` Decimal
module.  They cover the money contract, endorsement-versus-refund separation, liquidation
shortfall, advance reduction eligibility, retention-LG cover reservation and the D-06
disclosure before any live site or migration is authorized.
"""

from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location(
        "ipc_bank_guarantees", ROOT / "construction/services/ipc_bank_guarantees.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


bg = _load()


def _dec(value):
    return Decimal(str(value))


def _guarantee(**overrides):
    data = {
        "guarantee_key": "C::P::CUST::CT::EGP::LG-1",
        "bank_guarantee": "BG-1",
        "company": "NM Contracting",
        "project": "PROJ-NM",
        "customer": "NUCA Client",
        "contract_reference": "CT-001",
        "currency": "EGP",
        "lg_type": bg.LG_RETENTION,
        "bank_lg_number": "LG-1",
        "bank_credit_facility": "BCF-1",
        "original_face_value": "100000",
        "cash_margin_pct": "25",
        "initial_cash_margin_amount": "25000",
        "issue_date": "2026-01-01",
        "expiry_date": "2027-01-01",
        "margin_account": "Margin with Banks - NM",
        "margin_classification": bg.MARGIN_CURRENT,
    }
    data.update(overrides)
    return data


def test_facility_key_and_capacity_are_dimension_bounded():
    key = bg.canonical_facility_key(
        company="NM Contracting",
        issuing_bank="National Bank",
        facility_reference="FAC-9",
        currency="EGP",
    )
    assert key == "NM Contracting::National Bank::FAC-9::EGP"
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.canonical_facility_key(
            company="NM Contracting",
            issuing_bank="National Bank",
            facility_reference="FAC::9",
            currency="EGP",
        )
    assert exc.value.code == "invalid_facility_key"

    capacity = bg.facility_capacity(facility_limit="1000000", utilized_exposure="750000")
    assert capacity["available_capacity"] == _dec("250000")
    assert bg.ensure_facility_capacity(
        facility_limit="1000000", utilized_exposure="900000", requested_exposure="100000"
    )["available_after"] == _dec("0")
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.ensure_facility_capacity(
            facility_limit="1000000", utilized_exposure="900000", requested_exposure="100000.01"
        )
    assert exc.value.code == "facility_over_limit"


def test_foreign_currency_commitment_uses_recorded_rate():
    converted = bg.convert_to_facility_currency(amount="100000", exchange_rate="48.5")
    assert converted == _dec("4850000")
    with pytest.raises(bg.BankGuaranteeError):
        bg.convert_to_facility_currency(amount="100000", exchange_rate="0")
    exposure = bg.facility_exposure_from_guarantees(
        [
            {
                "status": bg.GUARANTEE_ISSUED,
                "currency": "USD",
                "exchange_rate": "48.5",
                "current_active_face_value": "1000",
            },
            {
                "status": bg.GUARANTEE_RETURNED,
                "currency": "USD",
                "exchange_rate": "48.5",
                "current_active_face_value": "5000",
            },
        ],
        facility_currency="EGP",
    )
    assert exposure["utilized_exposure"] == _dec("48500")
    assert exposure["by_currency"] == {"USD": _dec("1000")}
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.facility_exposure_from_guarantees(
            [
                {
                    "status": bg.GUARANTEE_ISSUED,
                    "currency": "USD",
                    "exchange_rate": None,
                    "current_active_face_value": "1000",
                }
            ],
            facility_currency="EGP",
        )
    assert exc.value.code == "missing_exchange_rate"


def test_exposure_rejects_over_release_and_over_refund():
    state = bg.guarantee_exposure(
        original_face_value="100000",
        confirmed_reductions="20000",
        called_amount="0",
        initial_cash_margin="25000",
        margin_refunds="5000",
        margin_applied_on_call="0",
    )
    assert state["active_face_value"] == _dec("80000")
    assert state["cash_margin_held"] == _dec("20000")
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.guarantee_exposure(
            original_face_value="100000",
            confirmed_reductions="90000",
            called_amount="20000",
            initial_cash_margin="25000",
            margin_refunds="0",
            margin_applied_on_call="0",
        )
    assert exc.value.code == "face_over_released"
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.guarantee_exposure(
            original_face_value="100000",
            confirmed_reductions="0",
            called_amount="0",
            initial_cash_margin="25000",
            margin_refunds="20000",
            margin_applied_on_call="10000",
        )
    assert exc.value.code == "margin_over_released"


def test_issuance_and_bank_endorsement_never_move_margin():
    issued = bg.event_effect(
        event_type=bg.EVENT_ISSUANCE,
        active_face=0,
        margin_held=0,
        amount="100000",
        margin_amount="25000",
        commission_amount="250",
    )
    assert issued["face_after"] == _dec("100000")
    assert issued["margin_after"] == _dec("25000")

    reduced = bg.event_effect(
        event_type=bg.EVENT_REDUCTION,
        active_face="100000",
        margin_held="25000",
        amount="15000",
    )
    assert reduced["face_after"] == _dec("85000")
    assert reduced["margin_after"] == _dec("25000")
    assert reduced["margin_delta"] == _dec("0")

    # An endorsement cannot smuggle a margin refund.
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.event_effect(
            event_type=bg.EVENT_REDUCTION,
            active_face="100000",
            margin_held="25000",
            amount="15000",
            margin_amount="3750",
        )
    assert exc.value.code == "endorsement_cash"


def test_confirmed_margin_refund_is_a_distinct_event():
    refund = bg.event_effect(
        event_type=bg.EVENT_MARGIN_REFUND,
        active_face="85000",
        margin_held="25000",
        margin_amount="3750",
    )
    assert refund["face_after"] == _dec("85000")
    assert refund["margin_after"] == _dec("21250")
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.event_effect(
            event_type=bg.EVENT_MARGIN_REFUND,
            active_face="85000",
            margin_held="25000",
            amount="1000",
        )
    assert exc.value.code == "margin_refund_movement"
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.event_effect(
            event_type=bg.EVENT_MARGIN_REFUND,
            active_face="85000",
            margin_held="1000",
            margin_amount="1001",
        )
    assert exc.value.code == "margin_refund_over_held"


def test_return_requires_full_face_and_expiry_releases_nothing():
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.event_effect(
            event_type=bg.EVENT_RETURN,
            active_face="85000",
            margin_held="25000",
            amount="80000",
        )
    assert exc.value.code == "return_not_full"
    returned = bg.event_effect(
        event_type=bg.EVENT_RETURN,
        active_face="85000",
        margin_held="25000",
        amount="85000",
    )
    assert returned["face_after"] == _dec("0")
    assert returned["margin_after"] == _dec("25000")

    expired = bg.event_effect(
        event_type=bg.EVENT_EXPIRY,
        active_face="85000",
        margin_held="25000",
    )
    assert expired["face_after"] == _dec("85000")
    assert expired["margin_after"] == _dec("25000")
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.event_effect(
            event_type=bg.EVENT_EXPIRY,
            active_face="85000",
            margin_held="25000",
            amount="85000",
        )
    assert exc.value.code == "expiry_movement"


def test_liquidation_uses_actual_margin_and_shortfall():
    called = bg.event_effect(
        event_type=bg.EVENT_LIQUIDATION,
        active_face="85000",
        margin_held="25000",
        called_amount="30000",
        margin_amount="21250",
        shortfall_amount="8750",
    )
    assert called["face_after"] == _dec("55000")
    assert called["margin_after"] == _dec("3750")
    assert called["shortfall_amount"] == _dec("8750")
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.event_effect(
            event_type=bg.EVENT_LIQUIDATION,
            active_face="85000",
            margin_held="25000",
            called_amount="30000",
            margin_amount="21250",
            shortfall_amount="1000",
        )
    assert exc.value.code == "shortfall_mismatch"
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.event_effect(
            event_type=bg.EVENT_LIQUIDATION,
            active_face="85000",
            margin_held="25000",
            called_amount="30000",
            margin_amount="25001",
        )
    assert exc.value.code == "margin_applied_over_held"


def test_bank_confirmation_is_required_for_effective_events():
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.assert_bank_confirmation(
            event_type=bg.EVENT_REDUCTION,
            bank_reference="ADV-1",
            bank_confirmed=0,
            evidence_reference="advice.pdf",
        )
    assert exc.value.code == "bank_confirmation_required"
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.assert_bank_confirmation(
            event_type=bg.EVENT_REDUCTION,
            bank_reference="ADV-1",
            bank_confirmed=1,
            evidence_reference="",
        )
    assert exc.value.code == "evidence_required"
    # Expiry is a reminder, not an effective release.
    assert (
        bg.assert_bank_confirmation(event_type=bg.EVENT_EXPIRY, bank_reference="EXP-1", bank_confirmed=0)
        == "EXP-1"
    )


def test_guarantee_status_transitions():
    assert (
        bg.next_guarantee_status(bg.GUARANTEE_DRAFT, bg.EVENT_ISSUANCE, face_after="100000")
        == bg.GUARANTEE_ISSUED
    )
    assert (
        bg.next_guarantee_status(bg.GUARANTEE_ISSUED, bg.EVENT_REDUCTION, face_after="0")
        == bg.GUARANTEE_RETURNED
    )
    assert (
        bg.next_guarantee_status(bg.GUARANTEE_ISSUED, bg.EVENT_REDUCTION, face_after="50000")
        == bg.GUARANTEE_PARTIALLY_REDUCED
    )
    assert (
        bg.next_guarantee_status(bg.GUARANTEE_ISSUED, bg.EVENT_LIQUIDATION, face_after="60000")
        == bg.GUARANTEE_LIQUIDATED
    )
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.validate_guarantee_transition(bg.GUARANTEE_DRAFT, bg.EVENT_REDUCTION)
    assert exc.value.code == "not_issued"
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.validate_guarantee_transition(bg.GUARANTEE_RETURNED, bg.EVENT_REDUCTION)
    assert exc.value.code == "guarantee_returned"


def test_advance_reduction_respects_terms_and_prior_requests():
    info = bg.advance_reduction_request(
        endorsed_face="200000",
        remaining_principal="200000",
        coverage_ratio="1",
        eligible_unapplied_recoveries="15000",
        outstanding_requests="0",
    )
    assert info["required_cover"] == _dec("200000")
    assert info["eligible_request_amount"] == _dec("0")
    assert info["request_amount"] == _dec("0")

    info = bg.advance_reduction_request(
        endorsed_face="200000",
        remaining_principal="170000",
        coverage_ratio="1",
        floor_amount="0",
        eligible_unapplied_recoveries="15000",
        outstanding_requests="5000",
    )
    assert info["required_cover"] == _dec("170000")
    assert info["unrequested_face"] == _dec("25000")
    assert info["eligible_request_amount"] == _dec("15000")
    assert info["request_amount"] == _dec("15000")

    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.advance_reduction_request(
            endorsed_face="200000",
            remaining_principal="170000",
            coverage_ratio="1",
            eligible_unapplied_recoveries="15000",
            outstanding_requests="5000",
            requested_amount="15001",
        )
    assert exc.value.code == "reduction_not_eligible"

    # Written floor can bind even when the ratio would allow more face.
    floored = bg.advance_reduction_request(
        endorsed_face="200000",
        remaining_principal="100000",
        coverage_ratio="0.5",
        floor_amount="120000",
        eligible_unapplied_recoveries="80000",
        outstanding_requests="0",
    )
    assert floored["required_cover"] == _dec("120000")
    assert floored["eligible_request_amount"] == _dec("80000")


def test_retention_cover_matches_scope_currency_and_dates():
    cover = bg.assert_retention_lg_cover(
        lg_type=bg.LG_RETENTION,
        guarantee_status=bg.GUARANTEE_ISSUED,
        accepted_by_employer=1,
        beneficiary="NUCA Client",
        company="NM Contracting",
        contract_reference="CT-001",
        currency="EGP",
        expiry_date="2027-01-01",
        release_date="2026-12-15",
        active_face="31000",
        reserved_cover="0",
        requested_amount="20000",
    )
    assert cover["available_after"] == _dec("11000")
    # A second release cannot reuse the same reserved cover.
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.assert_retention_lg_cover(
            lg_type=bg.LG_RETENTION,
            guarantee_status=bg.GUARANTEE_ISSUED,
            accepted_by_employer=1,
            beneficiary="NUCA Client",
            company="NM Contracting",
            contract_reference="CT-001",
            currency="EGP",
            expiry_date="2027-01-01",
            release_date="2026-12-15",
            active_face="31000",
            reserved_cover="20000",
            requested_amount="20000",
        )
    assert exc.value.code == "retention_cover_insufficient"
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.assert_retention_lg_cover(
            lg_type=bg.LG_RETENTION,
            guarantee_status=bg.GUARANTEE_ISSUED,
            accepted_by_employer=0,
            beneficiary="NUCA Client",
            company="NM Contracting",
            contract_reference="CT-001",
            currency="EGP",
            expiry_date="2027-01-01",
            release_date="2026-12-15",
            active_face="31000",
            reserved_cover="0",
            requested_amount="20000",
        )
    assert exc.value.code == "retention_cover_not_accepted"
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.assert_retention_lg_cover(
            lg_type=bg.LG_RETENTION,
            guarantee_status=bg.GUARANTEE_ISSUED,
            accepted_by_employer=1,
            beneficiary="NUCA Client",
            company="NM Contracting",
            contract_reference="CT-001",
            currency="EGP",
            expiry_date="2026-12-01",
            release_date="2026-12-15",
            active_face="31000",
            reserved_cover="0",
            requested_amount="20000",
        )
    assert exc.value.code == "retention_cover_expired"
    with pytest.raises(bg.BankGuaranteeError) as exc:
        bg.assert_retention_lg_cover(
            lg_type=bg.LG_PERFORMANCE,
            guarantee_status=bg.GUARANTEE_ISSUED,
            accepted_by_employer=1,
            beneficiary="NUCA Client",
            company="NM Contracting",
            contract_reference="CT-001",
            currency="EGP",
            expiry_date="2027-01-01",
            release_date="2026-12-15",
            active_face="31000",
            reserved_cover="0",
            requested_amount="20000",
        )
    assert exc.value.code == "retention_cover_lg_type"


def test_hashes_are_stable_and_event_chain_changes():
    guarantee = _guarantee()
    first = bg.guarantee_hash(guarantee)
    assert first == bg.guarantee_hash(guarantee)
    assert bg.guarantee_hash(_guarantee(original_face_value="100001")) != first

    payload = {
        "guarantee": "CBG-1",
        "facility": "BCF-1",
        "event_type": bg.EVENT_ISSUANCE,
        "effective_date": "2026-01-01",
        "bank_reference": "ADV-1",
        "face_delta": "100000",
        "margin_delta": "25000",
        "commission_amount": "0",
        "called_amount": "0",
        "shortfall_amount": "0",
        "expiry_before": "",
        "expiry_after": "2027-01-01",
        "journal_entry": "JV-1",
        "evidence_sha256": "a" * 64,
    }
    event_one = bg.event_hash(payload, prior_hash="")
    assert event_one == bg.event_hash(payload, prior_hash="")
    event_two = bg.event_hash(
        {**payload, "event_type": bg.EVENT_REDUCTION, "face_delta": "-15000"},
        prior_hash=event_one,
    )
    assert event_two != event_one
    assert bg.event_key(guarantee="CBG-1", bank_reference="ADV-1") == bg.event_key(
        guarantee="CBG-1", bank_reference="ADV-1"
    )
    assert bg.event_key(guarantee="CBG-1", bank_reference="ADV-2") != bg.event_key(
        guarantee="CBG-1", bank_reference="ADV-1"
    )


def test_cover_reservation_hash_is_release_specific():
    kwargs = {
        "release": "CHFR-1",
        "guarantee": "CBG-1",
        "pool_key": "P::K",
        "amount": "20000",
        "release_date": "2026-12-15",
        "beneficiary": "NUCA Client",
        "company": "NM Contracting",
        "contract_reference": "CT-001",
        "currency": "EGP",
    }
    assert bg.cover_reservation_hash(**kwargs) == bg.cover_reservation_hash(**kwargs)
    assert bg.cover_reservation_hash(**{**kwargs, "amount": "20001"}) != bg.cover_reservation_hash(**kwargs)


def test_exposure_disclosure_is_subledger_only_and_filters_returned():
    rows = [
        {
            "company": "NM Contracting",
            "project": "PROJ-NM",
            "currency": "EGP",
            "lg_type": bg.LG_RETENTION,
            "status": bg.GUARANTEE_ISSUED,
            "current_active_face_value": "31000",
            "current_cash_margin_held": "7750",
            "called_amount": "0",
            "called_shortfall_amount": "0",
        },
        {
            "company": "NM Contracting",
            "project": "PROJ-NM",
            "currency": "EGP",
            "lg_type": bg.LG_ADVANCE,
            "status": bg.GUARANTEE_PARTIALLY_REDUCED,
            "current_active_face_value": "185000",
            "current_cash_margin_held": "46250",
            "called_amount": "0",
            "called_shortfall_amount": "0",
        },
        {
            "company": "NM Contracting",
            "project": "PROJ-OLD",
            "currency": "EGP",
            "lg_type": bg.LG_BID,
            "status": bg.GUARANTEE_RETURNED,
            "current_active_face_value": "0",
            "current_cash_margin_held": "0",
            "called_amount": "0",
            "called_shortfall_amount": "0",
        },
    ]
    disclosure = bg.exposure_disclosure(rows, facility_rows=[{"name": "BCF-1"}])
    assert disclosure["by_type"] == {
        bg.LG_ADVANCE: _dec("185000"),
        bg.LG_RETENTION: _dec("31000"),
    }
    assert disclosure["by_project"] == {"PROJ-NM": _dec("216000")}
    assert disclosure["margin_by_company"] == {"NM Contracting": _dec("54000")}
    assert disclosure["memo_posting"] is False
    assert disclosure["facilities"] == [{"name": "BCF-1"}]
