"""Whitelisted FD-21 F3 Site Progress Matrix and measurement-policy endpoints.

Reads are scoped server-side before aggregation and never expose hidden villa
identifiers, counts or totals.  Mutations are POST-only and delegate to the
governed services/controllers; the matrix write endpoint creates a normal Draft
Progress Measurement through the document controller.
"""

from __future__ import annotations

from urllib.parse import urlencode

import frappe
from frappe import _

from construction.services import location_matrix as matrix
from construction.services import location_measurement_policy as policy_service


def _parse_json_arg(value):
    if value is None or value == "":
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return frappe.parse_json(text)
        except Exception:
            frappe.throw(_("Invalid request parameters."), frappe.ValidationError)
    return value


@frappe.whitelist(methods=["GET"])
def get_location_matrix(
    project,
    boq_header,
    boq_item,
    boq_item_stage=None,
    measurement_date=None,
    execution_breakdown=None,
    project_location=None,
    uom=None,
):
    """Return a bilingual, scoped Site x Stage x Villa progress matrix."""
    return matrix.get_location_matrix(
        project,
        boq_header,
        boq_item,
        boq_item_stage=boq_item_stage,
        measurement_date=measurement_date,
        execution_breakdown=execution_breakdown,
        project_location=project_location,
        uom=uom,
    )


@frappe.whitelist(methods=["GET"])
def get_location_matrix_filters(project, boq_header, boq_item=None):
    """Return separate EBS, villa and stage selector data, already scoped."""
    return matrix.get_location_matrix_filters(project, boq_header, boq_item)


@frappe.whitelist(methods=["POST"])
def save_location_matrix_draft(
    project,
    boq_header,
    boq_item,
    rows,
    measurement_date=None,
    period_cutoff_date=None,
    measurement_type="Regular Period",
    notes=None,
    supporting_evidence=None,
    boq_item_stage=None,
    execution_breakdown=None,
    project_location=None,
    uom=None,
):
    """Create a Draft Progress Measurement from explicit matrix cell entries."""
    return matrix.save_location_matrix_draft(
        project,
        boq_header,
        boq_item,
        rows,
        measurement_date=measurement_date,
        period_cutoff_date=period_cutoff_date,
        measurement_type=measurement_type,
        notes=notes,
        supporting_evidence=supporting_evidence,
        boq_item_stage=boq_item_stage,
        execution_breakdown=execution_breakdown,
        project_location=project_location,
        uom=uom,
    )


@frappe.whitelist(methods=["GET"])
def list_location_measurement_policies(project, boq_header, boq_item=None):
    """List policies in the caller's full-header scope."""
    return policy_service.list_policies(project, boq_header, boq_item)


@frappe.whitelist(methods=["GET"])
def get_location_measurement_policy(name):
    """Return one policy after explicit full-header authorization."""
    if not name or not frappe.db.exists(policy_service.POLICY_DOCTYPE, name):
        frappe.throw(
            _("Location Measurement Policy {0} does not exist.").format(name),
            frappe.DoesNotExistError,
        )
    row = policy_service._load_policy_row(str(name).strip())
    policy_service.assert_policy_access(row["project"], row["boq_header"], "read", name=row["name"])
    return {field: row.get(field) for field in policy_service.POLICY_FIELDS}


@frappe.whitelist(methods=["POST"])
def propose_location_measurement_policy(
    project,
    boq_header,
    boq_item,
    measurement_mode,
    effective_date,
    boq_item_stage=None,
    cutover_reconciliation_ref=None,
):
    """Create a Draft policy; QS proposes and Commercial approves separately."""
    return policy_service.propose_location_measurement_policy(
        project,
        boq_header,
        boq_item,
        measurement_mode,
        effective_date,
        boq_item_stage=boq_item_stage,
        cutover_reconciliation_ref=cutover_reconciliation_ref,
    )


@frappe.whitelist(methods=["POST"])
def approve_location_measurement_policy(name):
    """Approve a Draft policy and supersede any previous Active policy atomically."""
    return policy_service.approve_location_measurement_policy(name)


@frappe.whitelist(methods=["POST"])
def withdraw_location_measurement_policy(name):
    """Withdraw an Active policy; F1 suspension preserves scoped history."""
    return policy_service.withdraw_location_measurement_policy(name)


# ---------------------------------------------------------------------------
# FD-21 F5 scoped reporting, exports, discrepancy audit and legacy cutover
# ---------------------------------------------------------------------------


def _location_download_url(kind: str, **params) -> str:
    clean = {"kind": str(kind or "").upper()}
    for key, value in params.items():
        if value in (None, ""):
            continue
        clean[key] = str(value)
    return "/api/method/construction.api.location_matrix_api.download_location_export?" + urlencode(
        clean, doseq=True
    )


@frappe.whitelist(methods=["GET"])
def download_location_export(
    kind,
    project,
    boq_header=None,
    boq_item=None,
    boq_item_stage=None,
    execution_breakdown=None,
    project_location=None,
    measurement_date=None,
    uom=None,
    search=None,
    as_of_date=None,
):
    """Stream a freshly generated scoped workbook after live authorization.

    No File row or /private/files artifact is created.  Every request
    re-authenticates the current actor and rechecks project, BOQ Header,
    location scope, EBS visibility, roles and export permission before
    building the workbook bytes in memory.
    """
    from construction.services.boq_export_service import BOQExportService

    export_kind = str(kind or "").strip().upper()
    if export_kind == "REPORT":
        result = BOQExportService.export_location_progress_report_to_excel(
            project,
            boq_header,
            boq_item,
            boq_item_stage=boq_item_stage,
            execution_breakdown=execution_breakdown,
            project_location=project_location,
            measurement_date=measurement_date,
            uom=uom,
            search=search,
            include_bytes=True,
        )
    elif export_kind == "MATRIX":
        result = BOQExportService.export_location_matrix_to_excel(
            project,
            boq_header,
            boq_item,
            boq_item_stage=boq_item_stage,
            execution_breakdown=execution_breakdown,
            project_location=project_location,
            measurement_date=measurement_date,
            uom=uom,
            include_bytes=True,
        )
    elif export_kind == "AUDIT":
        result = BOQExportService.export_location_quantity_audit_to_excel(
            project,
            boq_header,
            boq_item=boq_item,
            boq_item_stage=boq_item_stage,
            execution_breakdown=execution_breakdown,
            as_of_date=as_of_date,
            include_bytes=True,
        )
    else:
        frappe.throw(_("Unsupported location export kind."), frappe.ValidationError)
    file_bytes = result.pop("file_bytes")
    response = frappe.local.response
    response["type"] = "download"
    response["filename"] = result["file_name"]
    response["filecontent"] = file_bytes
    response["content_type"] = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    response["display_content_as"] = "attachment"
    return None


@frappe.whitelist(methods=["GET"])
def get_location_progress_report(
    project,
    boq_header=None,
    boq_item=None,
    boq_item_stage=None,
    execution_breakdown=None,
    project_location=None,
    measurement_date=None,
    uom=None,
    search=None,
    page=1,
    page_size=50,
):
    """Return the scoped bilingual project/unit location progress report."""
    return matrix.get_location_progress_report(
        project,
        boq_header,
        boq_item,
        boq_item_stage=boq_item_stage,
        execution_breakdown=execution_breakdown,
        project_location=project_location,
        measurement_date=measurement_date,
        uom=uom,
        search=search,
        page=page,
        page_size=page_size,
    )


@frappe.whitelist(methods=["POST"])
def export_location_progress_report(
    project,
    boq_header=None,
    boq_item=None,
    boq_item_stage=None,
    execution_breakdown=None,
    project_location=None,
    measurement_date=None,
    uom=None,
    search=None,
):
    """Export the scoped bilingual location progress report to private Excel."""
    from construction.services.boq_export_service import BOQExportService

    result = BOQExportService.export_location_progress_report_to_excel(
        project,
        boq_header,
        boq_item,
        boq_item_stage=boq_item_stage,
        execution_breakdown=execution_breakdown,
        project_location=project_location,
        measurement_date=measurement_date,
        uom=uom,
        search=search,
    )
    result["file_url"] = _location_download_url(
        "REPORT",
        project=project,
        boq_header=boq_header,
        boq_item=boq_item,
        boq_item_stage=boq_item_stage,
        execution_breakdown=execution_breakdown,
        project_location=project_location,
        measurement_date=measurement_date,
        uom=uom,
        search=search,
    )
    return result


@frappe.whitelist(methods=["POST"])
def export_location_matrix(
    project,
    boq_header,
    boq_item,
    boq_item_stage=None,
    execution_breakdown=None,
    project_location=None,
    measurement_date=None,
    uom=None,
):
    """Export the scoped bilingual Site x Stage x Villa matrix to private Excel."""
    from construction.services.boq_export_service import BOQExportService

    result = BOQExportService.export_location_matrix_to_excel(
        project,
        boq_header,
        boq_item,
        boq_item_stage=boq_item_stage,
        execution_breakdown=execution_breakdown,
        project_location=project_location,
        measurement_date=measurement_date,
        uom=uom,
    )
    result["file_url"] = _location_download_url(
        "MATRIX",
        project=project,
        boq_header=boq_header,
        boq_item=boq_item,
        boq_item_stage=boq_item_stage,
        execution_breakdown=execution_breakdown,
        project_location=project_location,
        measurement_date=measurement_date,
        uom=uom,
    )
    return result


@frappe.whitelist(methods=["GET"])
def get_location_quantity_audit(
    project,
    boq_header,
    boq_item=None,
    boq_item_stage=None,
    execution_breakdown=None,
    as_of_date=None,
):
    """Scoped QS/Finance independent quantity/location discrepancy audit."""
    from construction.services import boq_rollup_audit

    return boq_rollup_audit.audit_boq_location_quantities(
        project,
        boq_header,
        boq_item=boq_item,
        boq_item_stage=boq_item_stage,
        execution_breakdown=execution_breakdown,
        as_of_date=as_of_date,
    )


@frappe.whitelist(methods=["POST"])
def export_location_quantity_audit(
    project,
    boq_header,
    boq_item=None,
    boq_item_stage=None,
    execution_breakdown=None,
    as_of_date=None,
):
    """Export the scoped quantity/location audit to private Excel."""
    from construction.services.boq_export_service import BOQExportService

    result = BOQExportService.export_location_quantity_audit_to_excel(
        project,
        boq_header,
        boq_item=boq_item,
        boq_item_stage=boq_item_stage,
        execution_breakdown=execution_breakdown,
        as_of_date=as_of_date,
    )
    result["file_url"] = _location_download_url(
        "AUDIT",
        project=project,
        boq_header=boq_header,
        boq_item=boq_item,
        boq_item_stage=boq_item_stage,
        execution_breakdown=execution_breakdown,
        as_of_date=as_of_date,
    )
    return result


@frappe.whitelist(methods=["GET"])
def get_location_cutover_inventory(project, boq_header, as_of_date=None):
    """Read-only legacy location_ref inventory with aliases, blanks and EBS."""
    from construction.services import location_cutover

    return location_cutover.inventory_legacy_location_refs(project, boq_header, as_of_date=as_of_date)


@frappe.whitelist(methods=["GET"])
def get_location_legacy_precision_audit(project, boq_header, as_of_date=None):
    """Read-only exact 3dp legacy versus strict 2dp Decimal audit."""
    from construction.services import location_cutover

    return location_cutover.audit_legacy_precision(project, boq_header, as_of_date=as_of_date)


@frappe.whitelist(methods=["POST"])
def validate_location_cutover_confirmation(project, boq_header, confirmation, as_of_date=None):
    """Validate explicit project/header/date/content-bound human confirmation; never applies."""
    from construction.services import location_cutover

    return location_cutover.validate_human_confirmation(
        project,
        boq_header,
        _parse_json_arg(confirmation),
        as_of_date=as_of_date,
    )


@frappe.whitelist(methods=["POST"])
def validate_location_cutover_split(project, boq_header, split, as_of_date=None):
    """Validate separately signed reconciled unit splits; never auto-divides."""
    from construction.services import location_cutover

    payload = _parse_json_arg(split)
    if isinstance(payload, list):
        return location_cutover.validate_complete_signed_splits(
            project,
            boq_header,
            payload,
            as_of_date=as_of_date,
        )
    return location_cutover.validate_signed_unit_split(
        project,
        boq_header,
        payload,
        as_of_date=as_of_date,
    )


@frappe.whitelist(methods=["POST"])
def validate_location_cutover_precision_exceptions(project, boq_header, exceptions, as_of_date=None):
    """Validate explicit read-only legacy 3dp precision exceptions."""
    from construction.services import location_cutover

    return location_cutover.validate_precision_exceptions(
        project,
        boq_header,
        _parse_json_arg(exceptions),
        as_of_date=as_of_date,
    )


@frappe.whitelist(methods=["POST"])
def compare_location_cutover_periods(
    project,
    boq_header,
    evidence,
    as_of_date=None,
):
    """Fail-closed two-consecutive-period independent parity dry run."""
    from construction.services import location_cutover

    return location_cutover.validate_two_period_parity(
        project,
        boq_header,
        _parse_json_arg(evidence),
        as_of_date=as_of_date,
        currency="EGP",
    )


@frappe.whitelist(methods=["POST"])
def verify_location_cutover_three_b_proof(
    project,
    boq_header,
    as_of_date=None,
):
    """Read-only separately scoped historical 3B proof verification."""
    from construction.services import location_cutover

    return location_cutover.verify_three_b_history_proof(
        project,
        boq_header,
        currency="EGP",
        as_of_date=as_of_date,
    )


@frappe.whitelist(methods=["POST"])
def run_location_cutover_dry_run(
    project,
    boq_header,
    as_of_date=None,
    mapping_confirmation=None,
    unit_split=None,
    precision_exceptions=None,
    parity_evidence=None,
    three_b_scope=None,
):
    """Assemble read-only cutover dry runs; never mutates or activates."""
    from construction.services import location_cutover

    return location_cutover.run_location_cutover_dry_run(
        project,
        boq_header,
        as_of_date=as_of_date,
        mapping_confirmation=_parse_json_arg(mapping_confirmation),
        unit_split=_parse_json_arg(unit_split),
        precision_exceptions=_parse_json_arg(precision_exceptions),
        parity_evidence=_parse_json_arg(parity_evidence),
        three_b_scope=_parse_json_arg(three_b_scope),
    )
