"""Whitelisted POST-only API endpoints for Progress Measurement workflow & cutover maintenance."""

import frappe

from construction.services import progress_measurement as pm_service


@frappe.whitelist(methods=["POST"])
def submit_progress_measurement(name: str):
    return pm_service.submit_progress_measurement(name)


@frappe.whitelist(methods=["POST"])
def accept_progress_measurement(name: str):
    return pm_service.accept_progress_measurement(name)


@frappe.whitelist(methods=["POST"])
def reject_progress_measurement(name: str, reason: str):
    return pm_service.reject_progress_measurement(name, reason=reason)


@frappe.whitelist(methods=["POST"])
def activate_progress_measurement_ledger(cutover_date: str | None = None):
    return pm_service.activate_progress_measurement_ledger(cutover_date=cutover_date)


@frappe.whitelist(methods=["POST"])
def reconcile_opening_measurements(boq_header: str | None = None, cutover_date: str | None = None):
    return pm_service.reconcile_and_create_opening_measurements(
        boq_header=boq_header, cutover_date=cutover_date, strict=True
    )


@frappe.whitelist(methods=["POST"])
def reconcile_ledger_cached_totals(boq_header: str | None = None):
    return pm_service.reconcile_ledger_cached_totals(boq_header=boq_header)
