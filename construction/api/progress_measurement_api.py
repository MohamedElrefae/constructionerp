"""Whitelisted API endpoints for Progress Measurement workflow, bulk location entry, cutoff handoff & cutover."""

import frappe

from construction.services import progress_measurement as pm_service


@frappe.whitelist(methods=["GET"])
def get_stages_for_execution_location(boq_header: str, execution_node: str):
    return pm_service.get_stages_for_execution_location(boq_header=boq_header, execution_node=execution_node)


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def search_execution_location_filter(
    doctype: str,
    txt: str,
    searchfield: str,
    start: int,
    page_len: int,
    filters: dict | str | None = None,
    as_dict: bool = False,
):
    return pm_service.search_execution_location_filter(
        doctype=doctype,
        txt=txt,
        searchfield=searchfield,
        start=start,
        page_len=page_len,
        filters=filters,
        as_dict=as_dict,
    )


@frappe.whitelist(methods=["GET"])
def get_execution_locations_for_filter(project: str | None = None, boq_header: str | None = None):
    return pm_service.search_execution_location_filter(
        doctype="Execution Breakdown Node",
        txt="",
        searchfield="name",
        start=0,
        page_len=500,
        filters={"project": project or "", "boq_header": boq_header or ""},
        as_dict=True,
    )


@frappe.whitelist(methods=["GET"])
def get_accepted_progress_as_of(boq_header: str, period_cutoff_date: str):
    return pm_service.get_accepted_progress_as_of(
        boq_header=boq_header, period_cutoff_date=period_cutoff_date
    )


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


@frappe.whitelist()
def get_safe_docinfo(doc=None, doctype=None, name=None):
    """Apply measurement response privacy to independently requested Desk history."""
    from frappe.desk.form.load import get_docinfo

    supplied = frappe.parse_json(doc) if isinstance(doc, str) else doc
    supplied_doctype = supplied.get("doctype") if supplied else doctype
    if supplied_doctype in ("IPC Calculation", "IPC Contract Certificate"):
        docname = supplied.get("name") if supplied else name
        ipc = frappe.get_doc(supplied_doctype, docname)
        ipc.check_permission("read")
        return get_docinfo(doc=ipc)
    if supplied_doctype != "Progress Measurement":
        return get_docinfo(doc=doc, doctype=doctype, name=name)

    docname = supplied.get("name") if supplied else name
    measurement = frappe.get_doc("Progress Measurement", docname)
    measurement.check_permission("read")
    measurement.apply_fieldlevel_read_permissions()
    return get_docinfo(doc=measurement)
