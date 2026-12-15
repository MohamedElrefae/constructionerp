"""Whitelisted Slice 3C stage-two treasury actions for Desk and governed integrations."""

from __future__ import annotations

import json

import frappe
from frappe import _

from construction.services import ipc_bank_guarantee_service as service


def _doc_dict(doc) -> dict:
    data = doc.as_dict()
    data.pop("_user_tags", None)
    data.pop("_comments", None)
    data.pop("_assign", None)
    data.pop("_liked_by", None)
    return data


@frappe.whitelist(methods=["POST"])
def create_bank_credit_facility(
    company: str,
    issuing_bank: str,
    bank_account: str,
    facility_reference: str,
    currency: str,
    total_lg_facility_limit,
    default_cash_margin_pct=0,
    default_quarterly_commission_pct=0,
    notes: str = "",
):
    return _doc_dict(
        service.create_bank_credit_facility(
            company=company,
            issuing_bank=issuing_bank,
            bank_account=bank_account,
            facility_reference=facility_reference,
            currency=currency,
            total_lg_facility_limit=total_lg_facility_limit,
            default_cash_margin_pct=default_cash_margin_pct,
            default_quarterly_commission_pct=default_quarterly_commission_pct,
            notes=notes,
        )
    )


@frappe.whitelist(methods=["POST"])
def activate_bank_credit_facility(facility_name: str, total_lg_facility_limit=None):
    return _doc_dict(
        service.activate_bank_credit_facility(facility_name, total_lg_facility_limit=total_lg_facility_limit)
    )


@frappe.whitelist(methods=["GET"])
def get_facility_capacity(facility_name: str):
    return service.get_facility_capacity(facility_name)


@frappe.whitelist(methods=["POST"])
def create_contract_bank_guarantee(
    bank_guarantee: str,
    company: str,
    project: str,
    customer: str,
    commercial_profile: str,
    bank_credit_facility: str,
    bank_lg_number: str,
    lg_type: str,
    currency: str,
    original_face_value,
    issue_date: str,
    expiry_date: str,
    contract_reference: str,
    issuing_bank: str,
    cost_center: str | None = None,
    boq_header: str | None = None,
    advance_recovery_policy: str | None = None,
    advance_coverage_ratio=1,
    advance_floor_amount=0,
    cash_margin_pct=None,
    margin_account: str | None = None,
    margin_classification: str | None = None,
    bank_account: str | None = None,
    exchange_rate=None,
    exchange_rate_reference: str = "",
    accepted_by_employer: int = 0,
    alert_days_before_expiry: int = 30,
    commission_rate_pct_per_quarter=0,
    lg_scan: str | None = None,
    lg_scan_sha256: str = "",
    notes: str = "",
):
    return _doc_dict(
        service.create_contract_bank_guarantee(
            bank_guarantee=bank_guarantee,
            company=company,
            project=project,
            customer=customer,
            commercial_profile=commercial_profile,
            bank_credit_facility=bank_credit_facility,
            bank_lg_number=bank_lg_number,
            lg_type=lg_type,
            currency=currency,
            original_face_value=original_face_value,
            issue_date=issue_date,
            expiry_date=expiry_date,
            contract_reference=contract_reference,
            issuing_bank=issuing_bank,
            cost_center=cost_center,
            boq_header=boq_header,
            advance_recovery_policy=advance_recovery_policy,
            advance_coverage_ratio=advance_coverage_ratio,
            advance_floor_amount=advance_floor_amount,
            cash_margin_pct=cash_margin_pct,
            margin_account=margin_account,
            margin_classification=margin_classification,
            bank_account=bank_account,
            exchange_rate=exchange_rate,
            exchange_rate_reference=exchange_rate_reference,
            accepted_by_employer=accepted_by_employer,
            alert_days_before_expiry=alert_days_before_expiry,
            commission_rate_pct_per_quarter=commission_rate_pct_per_quarter,
            lg_scan=lg_scan,
            lg_scan_sha256=lg_scan_sha256,
            notes=notes,
        )
    )


@frappe.whitelist(methods=["POST"])
def verify_contract_bank_guarantee(
    guarantee_name: str, margin_account: str | None = None, margin_classification: str | None = None
):
    return _doc_dict(
        service.verify_contract_bank_guarantee(
            guarantee_name,
            margin_account=margin_account,
            margin_classification=margin_classification,
        )
    )


@frappe.whitelist(methods=["POST"])
def post_guarantee_event(
    guarantee_name: str,
    event_type: str,
    bank_reference: str,
    evidence_reference: str,
    effective_date: str,
    amount=0,
    margin_amount=0,
    commission_amount=0,
    called_amount=0,
    shortfall_amount=0,
    new_expiry: str | None = None,
    posting_date: str | None = None,
    evidence_sha256: str = "",
    reduction_request: str | None = None,
    bank_confirmed: int = 1,
    supporting_evidence: str | None = None,
    notes: str = "",
):
    return _doc_dict(
        service.post_guarantee_event(
            guarantee_name,
            event_type,
            bank_reference=bank_reference,
            evidence_reference=evidence_reference,
            effective_date=effective_date,
            amount=amount,
            margin_amount=margin_amount,
            commission_amount=commission_amount,
            called_amount=called_amount,
            shortfall_amount=shortfall_amount,
            new_expiry=new_expiry,
            posting_date=posting_date,
            evidence_sha256=evidence_sha256,
            reduction_request=reduction_request,
            bank_confirmed=bank_confirmed,
            supporting_evidence=supporting_evidence,
            notes=notes,
        )
    )


@frappe.whitelist(methods=["POST"])
def renew_guarantee(
    guarantee_name: str,
    new_expiry: str,
    bank_reference: str,
    evidence_reference: str,
    effective_date: str,
    commission_amount=0,
    posting_date: str | None = None,
    evidence_sha256: str = "",
):
    return _doc_dict(
        service.renew_guarantee(
            guarantee_name,
            new_expiry=new_expiry,
            commission_amount=commission_amount,
            bank_reference=bank_reference,
            evidence_reference=evidence_reference,
            effective_date=effective_date,
            posting_date=posting_date,
            evidence_sha256=evidence_sha256,
        )
    )


@frappe.whitelist(methods=["POST"])
def confirm_margin_refund(
    guarantee_name: str,
    amount,
    bank_reference: str,
    evidence_reference: str,
    effective_date: str,
    posting_date: str | None = None,
    evidence_sha256: str = "",
):
    return _doc_dict(
        service.confirm_margin_refund(
            guarantee_name,
            amount=amount,
            bank_reference=bank_reference,
            evidence_reference=evidence_reference,
            effective_date=effective_date,
            posting_date=posting_date,
            evidence_sha256=evidence_sha256,
        )
    )


@frappe.whitelist(methods=["POST"])
def confirm_reduction(
    guarantee_name: str,
    amount,
    bank_reference: str,
    evidence_reference: str,
    effective_date: str,
    posting_date: str | None = None,
    evidence_sha256: str = "",
    reduction_request: str | None = None,
):
    return _doc_dict(
        service.confirm_reduction(
            guarantee_name,
            amount=amount,
            bank_reference=bank_reference,
            evidence_reference=evidence_reference,
            effective_date=effective_date,
            posting_date=posting_date,
            evidence_sha256=evidence_sha256,
            reduction_request=reduction_request,
        )
    )


@frappe.whitelist(methods=["POST"])
def confirm_return(
    guarantee_name: str,
    bank_reference: str,
    evidence_reference: str,
    effective_date: str,
    posting_date: str | None = None,
    evidence_sha256: str = "",
):
    return _doc_dict(
        service.confirm_return(
            guarantee_name,
            bank_reference=bank_reference,
            evidence_reference=evidence_reference,
            effective_date=effective_date,
            posting_date=posting_date,
            evidence_sha256=evidence_sha256,
        )
    )


@frappe.whitelist(methods=["POST"])
def liquidate_guarantee(
    guarantee_name: str,
    called_amount,
    margin_applied,
    bank_reference: str,
    evidence_reference: str,
    effective_date: str,
    posting_date: str | None = None,
    evidence_sha256: str = "",
):
    return _doc_dict(
        service.liquidate_guarantee(
            guarantee_name,
            called_amount=called_amount,
            margin_applied=margin_applied,
            bank_reference=bank_reference,
            evidence_reference=evidence_reference,
            effective_date=effective_date,
            posting_date=posting_date,
            evidence_sha256=evidence_sha256,
        )
    )


@frappe.whitelist(methods=["POST"])
def record_expiry_lapse(guarantee_name: str, bank_reference: str, effective_date: str | None = None):
    return _doc_dict(
        service.record_expiry_lapse(
            guarantee_name, bank_reference=bank_reference, effective_date=effective_date
        )
    )


@frappe.whitelist(methods=["POST"])
def retire_settled_retention_cover(
    guarantee_name: str,
    release_names,
    employer_completion_reference: str,
    bank_advice_reference: str,
    evidence_reference: str,
    retirement_date: str,
    commercial_approver: str = "",
    reason: str = "",
):
    parsed_releases = release_names
    if isinstance(release_names, str):
        parsed_releases = json.loads(release_names)
    return service.retire_settled_retention_cover(
        guarantee_name,
        release_names=parsed_releases,
        employer_completion_reference=employer_completion_reference,
        bank_advice_reference=bank_advice_reference,
        evidence_reference=evidence_reference,
        retirement_date=retirement_date,
        commercial_approver=commercial_approver,
        reason=reason,
    )


@frappe.whitelist(methods=["POST"])
def reverse_guarantee_event(event_name: str, reason: str):
    return _doc_dict(service.reverse_guarantee_event(event_name, reason=reason))


@frappe.whitelist(methods=["POST"])
def create_reduction_request(
    guarantee_name: str,
    certificate_type: str,
    certificate: str,
    requested_amount=None,
    bank_request_reference: str = "",
    evidence_reference: str = "",
    effective_date: str | None = None,
):
    return _doc_dict(
        service.create_reduction_request(
            guarantee_name,
            certificate_type=certificate_type,
            certificate=certificate,
            requested_amount=requested_amount,
            bank_request_reference=bank_request_reference,
            evidence_reference=evidence_reference,
            effective_date=effective_date,
        )
    )


@frappe.whitelist(methods=["POST"])
def endorse_reduction_request(
    request_name: str,
    amount,
    bank_reference: str,
    evidence_reference: str,
    effective_date: str,
    posting_date: str | None = None,
    evidence_sha256: str = "",
):
    return _doc_dict(
        service.endorse_reduction_request(
            request_name,
            amount=amount,
            bank_reference=bank_reference,
            evidence_reference=evidence_reference,
            effective_date=effective_date,
            posting_date=posting_date,
            evidence_sha256=evidence_sha256,
        )
    )


@frappe.whitelist(methods=["GET"])
def get_guarantee_exposure_disclosure(company: str | None = None, project: str | None = None):
    return service.get_guarantee_exposure_disclosure(company=company, project=project)


@frappe.whitelist(methods=["GET"])
def get_expiring_guarantees(days_before: int | None = None):
    return service.get_expiring_guarantees(days_before=days_before)


@frappe.whitelist(methods=["GET"])
def get_guarantee_detail(guarantee_name: str):
    user = service._current_user()
    # Authorize the role before touching the named record, and return the same
    # generic unavailable response for missing and out-of-scope records.
    service._require_role(
        user,
        service.FINANCE_VERIFIER_ROLES | service.TREASURY_ROLES | service.COMMERCIAL_APPROVER_ROLES,
        "read a contract bank guarantee",
    )
    try:
        if not guarantee_name or not frappe.db.exists(service.GUARANTEE_DOCTYPE, guarantee_name):
            raise frappe.DoesNotExistError(guarantee_name)
        guarantee = frappe.get_doc(service.GUARANTEE_DOCTYPE, guarantee_name)
        service._enforce_scope(guarantee.project, guarantee.boq_header)
    except frappe.DoesNotExistError:
        frappe.throw(_("This record or action is unavailable."), frappe.PermissionError)
    except frappe.PermissionError:
        frappe.throw(_("This record or action is unavailable."), frappe.PermissionError)
    events = frappe.get_all(
        service.EVENT_DOCTYPE,
        filters={"guarantee": guarantee.name},
        fields=[
            "name",
            "event_type",
            "status",
            "bank_reference",
            "effective_date",
            "face_before",
            "face_after",
            "margin_before",
            "margin_after",
            "commission_amount",
            "called_amount",
            "called_margin_applied",
            "called_shortfall_amount",
            "journal_entry",
            "event_hash",
            "prior_event_hash",
        ],
        order_by="creation asc, name asc",
        ignore_permissions=True,
    )
    requests = frappe.get_all(
        service.REQUEST_DOCTYPE,
        filters={"guarantee": guarantee.name},
        fields=[
            "name",
            "status",
            "certificate",
            "requested_amount",
            "endorsed_amount",
            "remaining_principal",
            "required_cover",
            "eligible_recoveries",
            "outstanding_requests",
        ],
        order_by="creation asc, name asc",
        ignore_permissions=True,
    )
    balances = service.recompute_guarantee_balances(guarantee.name)
    return {
        "guarantee": _doc_dict(guarantee),
        "events": events,
        "reduction_requests": requests,
        "balances": {
            key: (str(value) if hasattr(value, "as_tuple") else value) for key, value in balances.items()
        },
    }
