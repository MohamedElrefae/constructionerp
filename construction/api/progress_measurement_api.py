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


def _sanitize_docinfo_for_mandate(target_doctype):
    """Strip protected native fields from history/versions before delivery."""
    try:
        from construction.services import wp05_guards
        from construction.services import wp05_policy as policy
    except Exception:
        return

    user = frappe.session.user
    if not wp05_guards._restricted(user):
        return
    docinfo = (frappe.response or {}).get("docinfo")
    if not isinstance(docinfo, dict):
        return
    if target_doctype in policy.PROJECTION_ONLY_NATIVE_DOCTYPES:
        docinfo["versions"] = []
    else:
        strip = set(policy.NATIVE_STRIP_FIELDS.get(target_doctype) or ())
        if not strip:
            return
        for version in docinfo.get("versions") or []:
            raw = version.get("data")
            if not raw:
                continue
            try:
                payload = frappe.parse_json(raw) if isinstance(raw, str) else raw
            except Exception:
                version["data"] = "{}"
                continue
            if isinstance(payload, dict):
                for section in ("changed", "added", "removed"):
                    rows = payload.get(section)
                    if isinstance(rows, list):
                        payload[section] = [
                            row
                            for row in rows
                            if not (isinstance(row, list) and row and str(row[0]) in strip)
                        ]
                version["data"] = frappe.as_json(payload)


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
        result = get_docinfo(doc=ipc)
        _sanitize_docinfo_for_mandate(supplied_doctype)
        return result
    if supplied_doctype != "Progress Measurement":
        result = get_docinfo(doc=doc, doctype=doctype, name=name)
        target_doctype = supplied_doctype
        if not target_doctype and isinstance(frappe.response, dict):
            info = frappe.response.get("docinfo") or {}
            target_doctype = info.get("doctype")
        _sanitize_docinfo_for_mandate(target_doctype)
        return result

    docname = supplied.get("name") if supplied else name
    measurement = frappe.get_doc("Progress Measurement", docname)
    measurement.check_permission("read")
    measurement.apply_fieldlevel_read_permissions()
    result = get_docinfo(doc=measurement)
    _sanitize_docinfo_for_mandate("Progress Measurement")
    return result
