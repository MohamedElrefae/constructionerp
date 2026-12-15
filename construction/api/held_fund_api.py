"""Whitelisted Slice 3C stage-one held-fund actions for Desk and governed integrations."""

from __future__ import annotations

from decimal import Decimal

import frappe
from frappe import _

from construction.api.ipc_api import _parse_json_arg
from construction.services import ipc_held_fund_service as service


def _doc_dict(doc) -> dict:
    data = doc.as_dict()
    data.pop("_user_tags", None)
    return data


@frappe.whitelist(methods=["GET"])
def get_held_fund_pool_ledger(pool_name: str, as_of_date: str | None = None):
    return service.get_held_fund_pool_ledger(pool_name, as_of_date=as_of_date)


@frappe.whitelist(methods=["POST"])
def create_held_fund_pools(
    profile_name: str,
    cutover_name: str,
    openings: str | list | None = None,
    opening_as_of_date: str | None = None,
):
    pools = service.create_held_fund_pools(
        profile_name,
        cutover_name=cutover_name,
        openings=_parse_json_arg(openings),
        opening_as_of_date=opening_as_of_date,
    )
    return [_doc_dict(pool) for pool in pools]


@frappe.whitelist(methods=["POST"])
def verify_held_fund_pool(pool_name: str, opening_evidence: str):
    return _doc_dict(service.verify_held_fund_pool(pool_name, opening_evidence=opening_evidence))


@frappe.whitelist(methods=["POST"])
def reconcile_held_fund_pool(pool_name: str, as_of_date: str | None = None):
    ledger = service.reconcile_held_fund_pool(pool_name, as_of_date=as_of_date)
    return {
        key: (str(value) if hasattr(value, "as_tuple") else value)
        for key, value in ledger.items()
        if key != "unclassified_rows"
    }


@frappe.whitelist(methods=["POST"])
def create_held_fund_release(
    pool: str,
    release_reference: str,
    idempotency_key: str,
    release_trigger: str,
    tranche_reference: str,
    settlement_path: str,
    release_amount: str | int | Decimal,
    cash_amount: str | int | Decimal,
    offset_amount: str | int | Decimal,
    eligibility_date: str,
    eligibility_reference: str,
    posting_date: str,
    evidence_reference: str,
    evidence_date: str,
    bank_account: str | None = None,
    offset_expense_account: str | None = None,
    retention_guarantee: str | None = None,
    supporting_evidence: str | None = None,
    tranche_number: int | None = None,
    notes: str = "",
):
    doc = service.create_held_fund_release(
        pool=pool,
        release_reference=release_reference,
        idempotency_key=idempotency_key,
        release_trigger=release_trigger,
        tranche_reference=tranche_reference,
        tranche_number=tranche_number or 0,
        settlement_path=settlement_path,
        release_amount=release_amount,
        cash_amount=cash_amount,
        offset_amount=offset_amount,
        eligibility_date=eligibility_date,
        eligibility_reference=eligibility_reference,
        posting_date=posting_date,
        evidence_reference=evidence_reference,
        evidence_date=evidence_date,
        bank_account=bank_account,
        offset_expense_account=offset_expense_account,
        retention_guarantee=retention_guarantee,
        supporting_evidence=supporting_evidence,
        notes=notes,
    )
    return _doc_dict(doc)


@frappe.whitelist(methods=["POST"])
def verify_held_fund_release(release_name: str):
    return _doc_dict(service.verify_held_fund_release(release_name))


@frappe.whitelist(methods=["POST"])
def approve_held_fund_release(release_name: str):
    return _doc_dict(service.approve_held_fund_release(release_name))


@frappe.whitelist(methods=["POST"])
def settle_held_fund_release(
    release_name: str,
    posting_date: str | None = None,
    bank_account: str | None = None,
    offset_expense_account: str | None = None,
    notes: str = "",
):
    return _doc_dict(
        service.settle_held_fund_release(
            release_name,
            posting_date=posting_date,
            bank_account=bank_account,
            offset_expense_account=offset_expense_account,
            notes=notes,
        )
    )


@frappe.whitelist(methods=["POST"])
def cancel_held_fund_release(release_name: str, reason: str):
    return _doc_dict(service.cancel_held_fund_release(release_name, reason=reason))


@frappe.whitelist(methods=["GET"])
def get_held_fund_release_context(release_name: str):
    user = service._current_user()
    service._require_role(
        user,
        service.PREPARER_ROLES | service.FINANCE_VERIFIER_ROLES | service.COMMERCIAL_APPROVER_ROLES,
        "read a held-fund release",
    )
    try:
        if not release_name or not frappe.db.exists(service.RELEASE_DOCTYPE, release_name):
            raise frappe.DoesNotExistError(release_name)
        release = frappe.get_doc(service.RELEASE_DOCTYPE, release_name)
        service._enforce_release_scope(release)
    except frappe.DoesNotExistError:
        frappe.throw(_("This record or action is unavailable."), frappe.PermissionError)
    except frappe.PermissionError:
        frappe.throw(_("This record or action is unavailable."), frappe.PermissionError)
    pool = frappe.get_doc(service.POOL_DOCTYPE, release.pool)
    ledger = service._compute_pool_ledger(pool, strict=False)
    info = service.hf.certified_awaiting_booking(
        certified_cumulative=ledger["certified_cumulative"],
        opening_certified=service.to_decimal(pool.opening_certified_balance),
        booked_withholdings=ledger["booked_withholdings"],
    )
    return {
        "release": _doc_dict(release),
        "pool": _doc_dict(pool),
        "ledger": {
            key: (str(value) if hasattr(value, "as_tuple") else value)
            for key, value in ledger.items()
            if key != "unclassified_rows"
        },
        "certified": {key: str(value) for key, value in info.items()},
    }
