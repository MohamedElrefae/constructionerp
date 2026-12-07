"""Whitelisted API endpoints for Slice 2A & Slice 2B Core IPC Engine, Invoicing & Print."""

from __future__ import annotations

import json

import frappe

from construction.services import ipc_handoff, ipc_invoice_bridge, ipc_print, ipc_service


def _parse_json_arg(value):
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except (ValueError, TypeError):
            frappe.throw(frappe._("Invalid request parameters."), frappe.ValidationError)
    return value


@frappe.whitelist(methods=["GET"])
def get_ipc_handoff_snapshot(boq_header: str, period_cutoff_date: str):
    return ipc_handoff.get_ipc_handoff_snapshot(boq_header=boq_header, period_cutoff_date=period_cutoff_date)


@frappe.whitelist(methods=["POST"])
def activate_commercial_profile(profile_name: str, finance_review: int = 0):
    return ipc_service.activate_commercial_profile(
        profile_name=profile_name, finance_review=bool(int(finance_review or 0))
    ).as_dict()


@frappe.whitelist(methods=["POST"])
def create_opening_baseline_ipc(
    boq_header: str,
    opening_date: str,
    items_payload: str | list | None = None,
    financial_summary_payload: str | list | None = None,
    opening_reference: str | None = None,
):
    return ipc_service.create_opening_baseline_ipc(
        boq_header=boq_header,
        opening_date=opening_date,
        items_payload=_parse_json_arg(items_payload),
        financial_summary_payload=_parse_json_arg(financial_summary_payload),
        opening_reference=opening_reference,
    ).as_dict()


@frappe.whitelist(methods=["POST"])
def verify_opening_baseline_finance(ipc_name: str):
    return ipc_service.verify_opening_baseline_finance(ipc_name=ipc_name).as_dict()


@frappe.whitelist(methods=["POST"])
def lock_opening_baseline_ipc(ipc_name: str):
    return ipc_service.lock_opening_baseline_ipc(ipc_name=ipc_name).as_dict()


@frappe.whitelist(methods=["POST"])
def prepare_ipc_calculation(
    boq_header: str,
    ipc_period_start: str,
    ipc_period_end: str,
    cutoff_date: str | None = None,
    committee_caps: str | dict | None = None,
    cap_at_contract_qty: int = 0,
):
    return ipc_service.prepare_ipc_calculation(
        boq_header=boq_header,
        ipc_period_start=ipc_period_start,
        ipc_period_end=ipc_period_end,
        cutoff_date=cutoff_date,
        committee_caps=_parse_json_arg(committee_caps),
        cap_at_contract_qty=bool(int(cap_at_contract_qty or 0)),
    ).as_dict()


@frappe.whitelist(methods=["POST"])
def refresh_draft_ipc(
    ipc_name: str,
    committee_caps: str | dict | None = None,
    cap_at_contract_qty: int = 0,
):
    return ipc_service.refresh_draft_ipc(
        ipc_name=ipc_name,
        committee_caps=_parse_json_arg(committee_caps),
        cap_at_contract_qty=bool(int(cap_at_contract_qty or 0)),
    ).as_dict()


@frappe.whitelist(methods=["POST"])
def submit_ipc_for_certification(ipc_name: str):
    return ipc_service.submit_ipc_for_certification(ipc_name=ipc_name).as_dict()


@frappe.whitelist(methods=["POST"])
def return_ipc_to_draft(ipc_name: str, reason: str):
    return ipc_service.return_ipc_to_draft(ipc_name=ipc_name, reason=reason).as_dict()


@frappe.whitelist(methods=["POST"])
def record_consultant_certification(
    ipc_name: str,
    owner_ipc_reference: str,
    owner_ipc_document: str,
    consultant_certified_date: str,
    item_overrides: str | list | None = None,
    summary_overrides: str | list | None = None,
    net_override_reason_code: str | None = None,
    net_override_reason: str | None = None,
):
    return ipc_service.record_consultant_certification(
        ipc_name=ipc_name,
        owner_ipc_reference=owner_ipc_reference,
        owner_ipc_document=owner_ipc_document,
        consultant_certified_date=consultant_certified_date,
        item_overrides=_parse_json_arg(item_overrides),
        summary_overrides=_parse_json_arg(summary_overrides),
        net_override_reason_code=net_override_reason_code,
        net_override_reason=net_override_reason,
    ).as_dict()


@frappe.whitelist(methods=["POST"])
def record_negative_reconciliation_stamp(ipc_name: str, role_type: str):
    return ipc_service.record_negative_reconciliation_stamp(ipc_name=ipc_name, role_type=role_type).as_dict()


@frappe.whitelist(methods=["POST"])
def approve_ipc_commercial(ipc_name: str):
    return ipc_service.approve_ipc_commercial(ipc_name=ipc_name).as_dict()


@frappe.whitelist(methods=["POST"])
def reject_ipc_calculation(ipc_name: str, reason: str):
    return ipc_service.reject_ipc_calculation(ipc_name=ipc_name, reason=reason).as_dict()


@frappe.whitelist(methods=["POST"])
def create_contract_opening_certificate(
    boq_headers: str | list,
    opening_date: str,
    items_payload_by_header: str | dict | None = None,
    financial_summary_payload: str | list | None = None,
    opening_reference: str | None = None,
    lead_boq_header: str | None = None,
    contract_reference: str | None = None,
    advance_recovery_policy: str | None = None,
    initial_retention_policy: str | None = None,
    final_retention_policy: str | None = None,
):
    return ipc_service.create_contract_opening_certificate(
        boq_headers=_parse_json_arg(boq_headers) or [],
        opening_date=opening_date,
        items_payload_by_header=_parse_json_arg(items_payload_by_header),
        financial_summary_payload=_parse_json_arg(financial_summary_payload),
        opening_reference=opening_reference,
        lead_boq_header=lead_boq_header,
        contract_reference=contract_reference,
        advance_recovery_policy=advance_recovery_policy,
        initial_retention_policy=initial_retention_policy,
        final_retention_policy=final_retention_policy,
    ).as_dict()


@frappe.whitelist(methods=["POST"])
def verify_contract_certificate_finance(cert_name: str):
    return ipc_service.verify_contract_certificate_finance(cert_name=cert_name).as_dict()


@frappe.whitelist(methods=["POST"])
def lock_contract_opening_certificate(cert_name: str):
    return ipc_service.lock_contract_opening_certificate(cert_name=cert_name).as_dict()


@frappe.whitelist(methods=["POST"])
def prepare_contract_certificate(
    boq_headers: str | list,
    ipc_period_start: str,
    ipc_period_end: str,
    cutoff_date: str | None = None,
    committee_caps_by_header: str | dict | None = None,
    cap_at_contract_qty: int = 0,
    lead_boq_header: str | None = None,
    contract_reference: str | None = None,
):
    return ipc_service.prepare_contract_certificate(
        boq_headers=_parse_json_arg(boq_headers) or [],
        ipc_period_start=ipc_period_start,
        ipc_period_end=ipc_period_end,
        cutoff_date=cutoff_date,
        committee_caps_by_header=_parse_json_arg(committee_caps_by_header),
        cap_at_contract_qty=bool(int(cap_at_contract_qty or 0)),
        lead_boq_header=lead_boq_header,
        contract_reference=contract_reference,
    ).as_dict()


@frappe.whitelist(methods=["POST"])
def submit_contract_certificate(cert_name: str):
    return ipc_service.submit_contract_certificate(cert_name=cert_name).as_dict()


@frappe.whitelist(methods=["POST"])
def return_contract_certificate_to_draft(cert_name: str, reason: str):
    return ipc_service.return_contract_certificate_to_draft(cert_name=cert_name, reason=reason).as_dict()


@frappe.whitelist(methods=["POST"])
def record_contract_consultant_certification(
    cert_name: str,
    owner_ipc_reference: str,
    owner_ipc_document: str,
    consultant_certified_date: str,
    item_overrides_by_header: str | dict | None = None,
    summary_overrides: str | list | None = None,
    net_override_reason_code: str | None = None,
    net_override_reason: str | None = None,
):
    return ipc_service.record_contract_consultant_certification(
        cert_name=cert_name,
        owner_ipc_reference=owner_ipc_reference,
        owner_ipc_document=owner_ipc_document,
        consultant_certified_date=consultant_certified_date,
        item_overrides_by_header=_parse_json_arg(item_overrides_by_header),
        summary_overrides=_parse_json_arg(summary_overrides),
        net_override_reason_code=net_override_reason_code,
        net_override_reason=net_override_reason,
    ).as_dict()


@frappe.whitelist(methods=["POST"])
def record_contract_negative_reconciliation_stamp(cert_name: str, role_type: str):
    return ipc_service.record_contract_negative_reconciliation_stamp(
        cert_name=cert_name, role_type=role_type
    ).as_dict()


@frappe.whitelist(methods=["POST"])
def approve_contract_certificate_commercial(cert_name: str):
    return ipc_service.approve_contract_certificate_commercial(cert_name=cert_name).as_dict()


@frappe.whitelist(methods=["POST"])
def reject_contract_certificate(cert_name: str, reason: str):
    return ipc_service.reject_contract_certificate(cert_name=cert_name, reason=reason).as_dict()


@frappe.whitelist(methods=["GET"])
def get_invoiceable_ipc_certificates(company: str, project: str, customer: str, currency: str):
    return ipc_invoice_bridge.get_invoiceable_ipc_certificates(
        company=company, project=project, customer=customer, currency=currency
    )


@frappe.whitelist(methods=["GET"])
def get_ipc_invoice_summary_payload(source_certificate_type: str, certificate_name: str):
    return ipc_invoice_bridge.build_ipc_invoice_summary_payload(
        source_certificate_type=source_certificate_type, certificate_name=certificate_name
    )


@frappe.whitelist(methods=["GET"])
def get_ipc_certificate_print_context(doctype: str, docname: str, include_audit_appendix: int = 0):
    return ipc_print.get_api_ipc_print_context(
        doctype=doctype, docname=docname, include_audit_appendix=int(include_audit_appendix or 0)
    )


@frappe.whitelist(methods=["GET"])
def get_ipc_workbench_data(doctype: str, docname: str):
    from construction.services import ipc_workbench

    return ipc_workbench.get_ipc_workbench_data(doctype=doctype, docname=docname)


@frappe.whitelist(methods=["POST"])
def save_ipc_workbench_overrides(
    doctype: str,
    docname: str,
    item_overrides: str | list | dict | None = None,
    summary_overrides: str | list | None = None,
    net_override_reason_code: str | None = None,
    net_override_reason: str | None = None,
):
    from construction.services import ipc_workbench

    return ipc_workbench.save_ipc_workbench_overrides(
        doctype=doctype,
        docname=docname,
        item_overrides=_parse_json_arg(item_overrides),
        summary_overrides=_parse_json_arg(summary_overrides),
        net_override_reason_code=net_override_reason_code,
        net_override_reason=net_override_reason,
    )


@frappe.whitelist(methods=["POST"])
def create_ipc_adjustment(
    source_certificate_type: str,
    target_certificate_name: str,
    adjustment_type: str,
    financial_effect: str,
    reason: str,
    supporting_evidence: str | None = None,
    affected_boq_items: str | list | None = None,
    adjusted_net_payable=None,
    advance_recovery_delta=0,
    initial_retention_delta=0,
    final_retention_delta=0,
):
    from construction.services import ipc_adjustment_service

    return ipc_adjustment_service.create_ipc_adjustment(
        source_certificate_type=source_certificate_type,
        target_certificate_name=target_certificate_name,
        adjustment_type=adjustment_type,
        financial_effect=financial_effect,
        reason=reason,
        supporting_evidence=supporting_evidence,
        affected_boq_items=_parse_json_arg(affected_boq_items),
        adjusted_net_payable=adjusted_net_payable,
        advance_recovery_delta=advance_recovery_delta,
        initial_retention_delta=initial_retention_delta,
        final_retention_delta=final_retention_delta,
    ).as_dict()


@frappe.whitelist(methods=["POST"])
def verify_ipc_adjustment_finance(adjustment_name: str):
    from construction.services import ipc_adjustment_service

    return ipc_adjustment_service.verify_ipc_adjustment_finance(adjustment_name=adjustment_name).as_dict()


@frappe.whitelist(methods=["POST"])
def approve_ipc_adjustment(adjustment_name: str):
    from construction.services import ipc_adjustment_service

    return ipc_adjustment_service.approve_ipc_adjustment(adjustment_name=adjustment_name).as_dict()


@frappe.whitelist(methods=["POST"])
def reject_ipc_adjustment(adjustment_name: str, reason: str):
    from construction.services import ipc_adjustment_service

    return ipc_adjustment_service.reject_ipc_adjustment(
        adjustment_name=adjustment_name, reason=reason
    ).as_dict()


@frappe.whitelist(methods=["GET"])
def get_ipc_register_report(filters: str | dict | None = None):
    from construction.services import ipc_register

    return ipc_register.get_ipc_register_report_payload(filters=_parse_json_arg(filters) or {})
