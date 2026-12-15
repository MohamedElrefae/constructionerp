# F19 report views: permission-aware adapter over existing estimation services.
#
# The five helpers in ``boq_report_service`` are internal: raw SQL without
# caller authorization, unbounded result sets. This adapter is the only
# customer RPC boundary for the F19 views: allowlisted report identifier,
# scalar filters, explicit Company scope, per-row document authorization,
# bounded paging and exports. Finance ledgers are NOT included (finance-only
# boundary); the integrity view passes through the Administrator-only audit.

import uuid

import frappe
from frappe import _

from construction.services import wp06_scope

REPORTS = (
    "analysis_summary",
    "cost_vs_contract",
    "resource_requirements",
    "price_history",
    "missing_analysis",
)

PAGE_DEFAULT = 50
PAGE_MAX = 200
EXPORT_MAX = 2000


def _putlist(value, cap):
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = cap if cap == PAGE_DEFAULT else 0
    return max(1, min(n, cap))


def _export_token():
    """Per-export unique suffix so same-second permitted exports never collide."""
    return uuid.uuid4().hex[:12]


def _cleanup_failed_export_file(file_doc):
    """Remove a private file written by a File insert that did not complete.

    File.before_insert writes the file before the DB row is committed.  Prefer
    Frappe's own rollback cleanup, then fall back to removing the unreferenced
    private path when the insert failed before its rollback flags were set.
    """
    if file_doc is None:
        return
    flags = getattr(file_doc, "flags", None)
    on_rollback = getattr(file_doc, "on_rollback", None)
    if flags is not None and getattr(flags, "new_file", False) and callable(on_rollback):
        try:
            on_rollback()
            return
        except Exception:
            pass
    url = getattr(file_doc, "file_url", None) or ""
    leaf = ""
    if url.startswith("/private/files/"):
        leaf = url.split("/private/files/", 1)[1].split("/", 1)[0]
    if not leaf:
        leaf = getattr(file_doc, "file_name", None) or ""
    if not leaf or "/" in leaf or ".." in leaf:
        return
    try:
        if url and frappe.db.exists("File", {"file_url": url}):
            return
        if frappe.db.exists("File", {"file_name": leaf}):
            return
        from pathlib import Path

        target = Path(frappe.get_site_path("private", "files", leaf))
        if target.exists():
            target.unlink()
    except Exception:
        pass


@frappe.whitelist()
def report_view(
    report,
    company=None,
    boq_header=None,
    item_code=None,
    supplier=None,
    region=None,
    from_date=None,
    to_date=None,
    page=1,
    page_size=PAGE_DEFAULT,
):
    """Read-only, permission-checked projection of one existing estimation service."""
    if report not in REPORTS:
        frappe.throw(_("Unknown report '{0}'.").format(report), frappe.ValidationError)
    user = frappe.session.user
    mandate_state = wp06_scope.mandate_probe(user)
    if mandate_state is not False:
        # Mandate users receive no existence oracle and no raw commercial report
        # unless one active mandate covers the requested scope and grants it.
        if not company or not frappe.db.exists("Company", company):
            wp06_scope.deny_unavailable()
        if report == "price_history":
            mandates = wp06_scope._commercial_rate_mandates(user)
            requested_company = str(company or "").strip()
            if not mandates or not any(
                str(m.get("company") or "").strip() == requested_company for m in mandates
            ):
                wp06_scope.deny_unavailable()
        else:
            if not boq_header or not frappe.db.exists("BOQ Header", boq_header):
                wp06_scope.deny_unavailable()
            header_project = frappe.db.get_value("BOQ Header", boq_header, "project")
            header_company = (
                frappe.db.get_value("Project", header_project, "company") if header_project else None
            )
            if not header_project or (header_company and header_company != company):
                wp06_scope.deny_unavailable()
            wp06_scope.require_commercial_rates_access(user, wp06_scope.header_target_dims(boq_header))
    if not company or not frappe.db.exists("Company", company):
        frappe.throw(_("A valid company filter is required."))
    # Keep the native Company permission/scope gate for every caller (including
    # mandate users); mandate policy is additive, never a native bypass.
    frappe.has_permission("Company", "read", doc=company, throw=True)
    from construction.overrides.boq_permissions import scope_company_allows

    if not scope_company_allows(company):
        frappe.throw(_("The selected scope does not permit this company."), frappe.PermissionError)
    if boq_header:
        if not frappe.db.exists("BOQ Header", boq_header):
            frappe.throw(_("BOQ Header {0} was not found.").format(boq_header))
        frappe.has_permission("BOQ Header", "read", doc=boq_header, throw=True)
        header_project = frappe.db.get_value("BOQ Header", boq_header, "project")
        header_company = frappe.db.get_value("Project", header_project, "company") if header_project else None
        if header_company and header_company != company:
            frappe.throw(_("Header company does not match the requested company."), frappe.PermissionError)

    from construction.services import boq_report_service as svc

    if report == "analysis_summary":
        rows = svc.get_boq_cost_analysis_summary(boq_header)
        rows = [r for r in rows if _readable("BOQ Cost Analysis", r.get("analysis_name"))]
        basis = "Submitted (docstatus 1) analyses including Superseded history; filter the analysis_status column for the current Approved view. Every returned row is separately permission-checked."
    elif report == "cost_vs_contract":
        rows = svc.get_boq_item_cost_vs_contract(boq_header)
        rows = [r for r in rows if _readable_item(r.get("boq_item"))]
        basis = "Current estimated direct cost vs contract rate; margin_pct is markup on direct cost % (undefined when cost is zero)."
    elif report == "resource_requirements":
        # Authorization is resolved BEFORE aggregation: the service only
        # aggregates contributions from BOQ Items the caller may read. The
        # aggregate query groups by stream/resource/UOM and therefore has no
        # single boq_item identity to filter on afterwards.
        authorized_items = []
        if boq_header:
            authorized_items = [
                it.name
                for it in frappe.get_all("BOQ Item", filters={"boq_header": boq_header}, fields=["name"])
                if _readable_item(it.name)
            ]
        rows = svc.get_resource_requirement_summary(boq_header, authorized_items=authorized_items)
        basis = "Contract-quantity resource plan (contract qty x factor x wastage / analysis qty); not a revised-quantity forecast."
    elif report == "price_history":
        rows = svc.get_resource_price_history(
            item_code=item_code or None,
            supplier=supplier or None,
            region=region or None,
            from_date=from_date,
            to_date=to_date,
        )
        if mandate_state is False:
            rows = [r for r in rows if (r.get("company") or company) == company]
        else:
            rows = wp06_scope.filter_price_history_rows(rows, company=company, user=user) or []
        # Keep native per-row document permission checks after the strict scope
        # filter; never trust a mandate decision as a substitute for DocPerm.
        rows = [r for r in rows if _readable_rph(r)]
        basis = "Active price history rows only, recorded currency/UOM shown; no cross-currency aggregation."
    else:
        rows = svc.get_boq_items_missing_analysis(boq_header)
        rows = [r for r in rows if _readable_item(r.get("boq_item"))]
        basis = "Items with no current approved analysis; no-analysis is not zero cost."

    total = len(rows)
    page = _putlist(page, 10**6)
    size = _putlist(page_size, PAGE_MAX)
    start = (page - 1) * size
    return {
        "report": report,
        "basis": basis,
        "effective_filters": {"company": company, "boq_header": boq_header},
        "columns": sorted({k for r in rows for k in r.keys()}) if rows else [],
        "rows": rows[start : start + size],
        "page": page,
        "page_size": size,
        "row_count": total,
        "has_more": start + size < total,
    }


@frappe.whitelist()
def report_export(
    report,
    company=None,
    boq_header=None,
    item_code=None,
    supplier=None,
    region=None,
    from_date=None,
    to_date=None,
):
    """Same boundary as the view; at most EXPORT_MAX rows, private download."""
    wp06_scope.deny_restricted_output(
        action="export_data", target_doctype="BOQ Header", target_name=boq_header
    )
    first = report_view(
        report,
        company=company,
        boq_header=boq_header,
        item_code=item_code,
        supplier=supplier,
        region=region,
        from_date=from_date,
        to_date=to_date,
        page=1,
        page_size=PAGE_MAX,
    )
    # Interactive totals are computed over the full eligible, filtered set by
    # report_view; exports collect their own bounded EXPORT_MAX rows (up to
    # 2000) through stable PAGE_MAX pages instead of inheriting the 200-row
    # interactive page cap or a 2000-row pre-total silent truncation.
    export_rows = list(first["rows"])
    total = int(first["row_count"] or 0)
    page = 2
    while len(export_rows) < EXPORT_MAX and len(export_rows) < total:
        nxt = report_view(
            report,
            company=company,
            boq_header=boq_header,
            item_code=item_code,
            supplier=supplier,
            region=region,
            from_date=from_date,
            to_date=to_date,
            page=page,
            page_size=PAGE_MAX,
        )
        chunk = list(nxt["rows"] or [])
        if not chunk:
            break
        export_rows.extend(chunk[: EXPORT_MAX - len(export_rows)])
        page += 1
    import json as _json

    content = _json.dumps(
        {
            "report": report,
            "basis": first["basis"],
            "filters": first["effective_filters"],
            "rows": export_rows,
        },
        default=str,
    )
    stamp = frappe.utils.now_datetime().strftime("%Y%m%d_%H%M%S")
    fname = f"F19_{report}_{stamp}_{_export_token()}.json"
    # Use the private File content API: Frappe writes one unique hashed file
    # per export from the in-request content without a shared staging path.
    file_doc = frappe.get_doc(
        {
            "doctype": "File",
            "file_name": fname,
            "attached_to_doctype": "BOQ Header" if boq_header else None,
            "attached_to_name": boq_header,
            "is_private": 1,
            "content": content,
        }
    )
    try:
        file_doc.insert(ignore_permissions=True)
    except Exception:
        _cleanup_failed_export_file(file_doc)
        raise
    actual_name = getattr(file_doc, "file_name", None) or fname
    actual_url = getattr(file_doc, "file_url", None) or f"/private/files/{actual_name}"
    return {
        "success": True,
        "file_url": actual_url,
        "file_name": actual_name,
        "row_count": len(export_rows),
        "truncated": total > len(export_rows),
    }


@frappe.whitelist()
def integrity_view(boq_header):
    """Restricted read-only view of the rollup audit. Administrator only (service-enforced)."""
    wp06_scope.deny_restricted_output(
        action="report_view", target_doctype="BOQ Header", target_name=boq_header
    )
    from construction.services.boq_rollup_audit import audit_boq_rollups

    result = audit_boq_rollups(boq_header)
    return {
        "boq_header": result.get("boq_header"),
        "stored": result.get("header", {}).get("stored") if isinstance(result.get("header"), dict) else None,
        "computed": result.get("header", {}).get("computed")
        if isinstance(result.get("header"), dict)
        else None,
        "mismatched_fields": result.get("header", {}).get("mismatched_fields")
        if isinstance(result.get("header"), dict)
        else None,
        "structures": result.get("structures", []),
        "aggregation_limit": result.get("aggregation_limit"),
        "note": "Read-only. Discrepancies are investigation inputs; no repair action is included.",
        "raw": result,
    }


def _readable(doctype, name):
    if not name:
        return False
    try:
        return bool(frappe.has_permission(doctype, "read", doc=name))
    except Exception:
        return False


def _readable_item(name):
    return _readable("BOQ Item", name)


def _readable_rph(row):
    name = row.get("name")
    if not name:
        # No identity means the row cannot be authorized, so it does not pass. The old
        # `return True` here let any nameless row through, which is how price history reached
        # personas with no Resource Price History rights before the service selected `name`
        # (F21-D002).
        return False
    return _readable("Resource Price History", name)
