"""WP05 restricted server projections (complete certificates, journal,
finance, 8-field GM summary, rates, file metadata).

All endpoints are ordinary authenticated sessions.  Authorization is checked
on the current request against the correlated mandates (server UTC, policy
revision, account enabled) and returns the identical generic denial for
unauthorized or nonexistent targets.  Fields are selected server-side before
serialization; no raw source record or unapproved field is delivered.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

import frappe

from construction.api.mandate_api import _deny, _no_store, _require_evaluator
from construction.services import wp05_policy as policy


def _audit(
    ev, user, action, result, reason_code, target_doctype=None, target_name=None, mandate=None, commit=True
):
    try:
        ev.record_event(
            actor_user=user,
            event_type="Authorization",
            result=result,
            reason_code=reason_code,
            action=action,
            target_user=user,
            mandate_id=(mandate or {}).get("mandate_id") if isinstance(mandate, dict) else None,
            template_id=(mandate or {}).get("template_id") if isinstance(mandate, dict) else None,
            target_doctype=target_doctype,
            target_name=target_name,
            commit=commit,
        )
    except Exception:
        pass


def _deny_audited(ev, user, action, reason, doctype=None, name=None):
    _audit(ev, user, action, "Deny", reason, doctype, name)
    _deny()


def _single_mandate_decision(ev, mandate, user, action, target_dims):
    try:
        user_enabled = bool(frappe.db.get_value("User", user, "enabled")) if user else False
    except Exception:
        user_enabled = False
    if not user_enabled:
        return {
            "allowed": False,
            "delivery": "deny",
            "reason_code": "user_disabled",
            "mandate_id": None,
            "template_id": None,
        }
    return ev.evaluate_against(
        [mandate],
        user=user,
        action=action,
        target_dims=target_dims,
        context=None,
        current_policy_revision=ev.current_policy_revision(),
        now=ev._now(),
        user_enabled=user_enabled,
    )


def _header_dims(ev, header, fallback_project=None):
    project = frappe.db.get_value("BOQ Header", header, "project") or fallback_project
    return ev.target_dims_from_values(
        {"name": header, "boq_header": header, "project": project},
        doctype="BOQ Header",
    )


def _float(value, default=0.0):
    try:
        if value in (None, ""):
            return default
        return float(Decimal(str(value)))
    except (InvalidOperation, ValueError, TypeError):
        return default


# ─── complete certificate projection ───────────────────────────────────────


@frappe.whitelist()
def get_scoped_certificate(name):
    _no_store()
    ev = _require_evaluator()
    user = frappe.session.user
    action = "view_certified_summary_projection"
    if not name or not frappe.db.exists("IPC Contract Certificate", name):
        _deny_audited(ev, user, action, "record_unavailable", "IPC Contract Certificate", name)
    cert = frappe.get_doc("IPC Contract Certificate", name, ignore_permissions=True)
    headers = set()
    if cert.get("lead_boq_header"):
        headers.add(cert.get("lead_boq_header"))
    members = cert.get("members") or []
    for row in members:
        if not row.get("boq_header") or not row.get("ipc_calculation"):
            _deny_audited(ev, user, action, "incomplete_certificate", "IPC Contract Certificate", name)
        headers.add(row.get("boq_header"))
    # Stored member headers must all exist and be readable as a complete set.
    if cert.get("name") and not cert.get("is_new") and frappe.db.exists("IPC Contract Certificate", name):
        stored_headers = frappe.get_all(
            "IPC Contract Certificate Member",
            filters={"parent": name, "parenttype": "IPC Contract Certificate"},
            pluck="boq_header",
            ignore_permissions=True,
        )
        if stored_headers:
            headers.update(h for h in stored_headers if h)
    if not headers or not members:
        _deny_audited(ev, user, action, "incomplete_certificate", "IPC Contract Certificate", name)
    if any(not frappe.db.exists("BOQ Header", h) for h in headers):
        _deny_audited(ev, user, action, "incomplete_certificate", "IPC Contract Certificate", name)
    project = cert.get("project")
    if not project:
        _deny_audited(ev, user, action, "incomplete_certificate", "IPC Contract Certificate", name)
    project_company = frappe.db.get_value("Project", project, "company")
    company = cert.get("company") or project_company
    if not company or (project_company and company != project_company):
        _deny_audited(ev, user, action, "incomplete_certificate", "IPC Contract Certificate", name)

    header_dim_list = [_header_dims(ev, h, project) for h in headers]
    doc_dims = ev.target_dims_from_values(cert, doctype="IPC Contract Certificate")
    doc_dims["company"] = company
    doc_dims["project"] = project
    doc_dims["boq_header"] = cert.get("lead_boq_header") or sorted(headers)[0]

    selected = None
    for mandate in ev.active_mandates(user):
        template = mandate.get("template_id") or ""
        if template not in policy.CERTIFICATE_PROJECTION_TEMPLATES:
            continue
        if (
            template == "project-accountant-preparer"
            and cert.get("status") not in policy.APPROVED_CERT_STATUSES
        ):
            continue
        # One single mandate must cover the whole certificate: every member
        # BOQ Header AND the certificate's own project/company dimensions.
        if not all(ev.mandate_covers_dims(mandate, dims) for dims in header_dim_list):
            continue
        if not ev.mandate_covers_dims(mandate, doc_dims):
            continue
        grant_action = "view_operational_detail" if template == "contracts-manager" else action
        decision = _single_mandate_decision(ev, mandate, user, grant_action, doc_dims)
        if not decision["allowed"]:
            continue
        selected = (mandate, decision)
        break
    if not selected:
        _deny_audited(ev, user, action, "mixed_scope_or_template_denies", "IPC Contract Certificate", name)
    mandate, decision = selected
    template = mandate.get("template_id") or ""
    allowed = policy.template_certificate_fields(template)
    row = {field: cert.get(field) for field in allowed}
    row["delivery"] = "projection"
    row["template_id"] = template
    if template == "qs-observer":
        row["view"] = "summary"
    elif template == "project-accountant-preparer":
        row["view"] = "approved_summary"
    else:
        row["view"] = "certificate"
        if template != "qs-observer":
            row["members"] = [{f: m.get(f) for f in policy.CERT_MEMBER_FIELDS} for m in members]
            if template in ("contracts-manager", "finance-checker"):
                row["financial_summary"] = [
                    {
                        f: r.get(f)
                        for f in (
                            "component_type",
                            "direction",
                            "system_calculated_amount",
                            "owner_certified_amount",
                            "approved_amount",
                            "approval_status",
                        )
                    }
                    for r in (cert.get("financial_summary") or [])
                ]
                row["deduction_lines"] = [
                    {
                        f: r.get(f)
                        for f in (
                            "summary_bucket",
                            "period_approved_amount",
                            "approved_cum_amount",
                            "rule_code",
                            "triggered",
                        )
                    }
                    for r in (cert.get("deduction_lines") or [])
                ]
    _audit(
        ev,
        user,
        action,
        "Allow",
        "mandate_covers_action_and_scope",
        "IPC Contract Certificate",
        name,
        mandate,
    )
    return row


# ─── rates projection ───────────────────────────────────────────────────────

_ITEM_IDENTITY_FIELDS = (
    "name",
    "boq_header",
    "structure",
    "quantity",
    "unit",
    "quantity_executed",
    "quantity_certified",
    "pricing_status",
    "budget_status",
)


@frappe.whitelist()
def get_scoped_rates(boq_header=None, boq_item=None):
    _no_store()
    ev = _require_evaluator()
    user = frappe.session.user
    action = "view_operational_detail"
    if boq_item:
        if not frappe.db.exists("BOQ Item", boq_item):
            _deny_audited(ev, user, action, "record_unavailable", "BOQ Item", boq_item)
        boq_header = frappe.db.get_value("BOQ Item", boq_item, "boq_header")
    if not boq_header or not frappe.db.exists("BOQ Header", boq_header):
        _deny_audited(ev, user, action, "record_unavailable", "BOQ Header", boq_header)
    dims = _header_dims(ev, boq_header)
    selected = None
    for mandate in ev.active_mandates(user):
        template = mandate.get("template_id") or ""
        fields_allowed = policy.template_rate_fields(template)
        if not fields_allowed:
            continue
        if not ev.mandate_covers_dims(mandate, dims):
            continue
        if not _single_mandate_decision(ev, mandate, user, action, dims)["allowed"]:
            continue
        selected = (mandate, fields_allowed)
        break
    if not selected:
        _deny_audited(ev, user, action, "rate_projection_denied", "BOQ Header", boq_header)
    mandate, allowed = selected
    template = mandate.get("template_id") or ""
    header_fields = [
        f
        for f in (
            "name",
            "project",
            "title",
            "status",
            "package",
            "zone",
            "execution_node",
            "department",
            "cost_center",
            "total_contract_value",
            "total_estimated_value",
            "total_budgeted_cost",
            "total_revised_budget_cost",
            "total_revised_value",
            "total_certified_value",
        )
        if f in allowed
        or f
        in (
            "name",
            "project",
            "title",
            "status",
            "package",
            "zone",
            "execution_node",
            "department",
            "cost_center",
        )
    ]
    header_projection = {f: frappe.db.get_value("BOQ Header", boq_header, f) for f in header_fields}
    item_fields = list(_ITEM_IDENTITY_FIELDS) + sorted(allowed)
    items = []
    rows = frappe.get_all(
        "BOQ Item",
        filters={"boq_header": boq_header},
        fields=[f for f in item_fields if frappe.db.has_column("BOQ Item", f)],
        ignore_permissions=True,
        order_by="name asc",
    )
    for r in rows or []:
        items.append({f: r.get(f) for f in item_fields if f in r})
    _audit(ev, user, action, "Allow", "mandate_covers_action_and_scope", "BOQ Header", boq_header, mandate)
    return {
        "delivery": "projection",
        "template_id": template,
        "boq_header": boq_header,
        "company": dims.get("company"),
        "project": dims.get("project"),
        "fields_delivered": sorted(allowed),
        "header": header_projection,
        "items": items,
    }


# ─── journal projection ─────────────────────────────────────────────────────


def _journal_projection(doc, template):
    row = {f: doc.get(f) for f in policy.JOURNAL_FIELDS}
    accounts = []
    for line in doc.get("accounts") or []:
        accounts.append(
            {
                f: line.get(f)
                for f in policy.JOURNAL_ACCOUNT_FIELDS
                if f not in policy.JOURNAL_ACCOUNT_DENY_FIELDS
            }
        )
    row["accounts"] = accounts
    row["delivery"] = "projection"
    row["template_id"] = template
    return row


def _journal_for_mandate(ev, mandate, user, doc):
    template = mandate.get("template_id") or ""
    if template not in policy.JOURNAL_PROJECTION_TEMPLATES:
        return None
    dims = ev.target_dims_from_values(doc, doctype="Journal Entry")
    if not dims.get("company") or not dims.get("project"):
        return None
    if not ev.mandate_covers_dims(mandate, dims):
        return None
    decision = _single_mandate_decision(ev, mandate, user, "view_operational_detail", dims)
    if not decision["allowed"]:
        return None
    return dims


@frappe.whitelist()
def get_scoped_journal(name=None):
    _no_store()
    ev = _require_evaluator()
    user = frappe.session.user
    action = "view_operational_detail"
    active = ev.active_mandates(user)
    has_template = any((m.get("template_id") or "") in policy.JOURNAL_PROJECTION_TEMPLATES for m in active)
    if not has_template:
        _deny_audited(ev, user, action, "template_does_not_grant_action", "Journal Entry", name)
    if name:
        if not frappe.db.exists("Journal Entry", name):
            _deny_audited(ev, user, action, "record_unavailable", "Journal Entry", name)
        doc = frappe.get_doc("Journal Entry", name, ignore_permissions=True)
        for mandate in active:
            if _journal_for_mandate(ev, mandate, user, doc):
                _audit(
                    ev,
                    user,
                    action,
                    "Allow",
                    "mandate_covers_action_and_scope",
                    "Journal Entry",
                    name,
                    mandate,
                )
                return _journal_projection(doc, mandate.get("template_id"))
        _deny_audited(ev, user, action, "mixed_scope_or_template_denies", "Journal Entry", name)
    entries = []
    for je_name in frappe.get_all(
        "Journal Entry", pluck="name", ignore_permissions=True, order_by="name asc"
    ):
        doc = frappe.get_doc("Journal Entry", je_name, ignore_permissions=True)
        for mandate in active:
            dims = _journal_for_mandate(ev, mandate, user, doc)
            if dims:
                proj = _journal_projection(doc, mandate.get("template_id"))
                proj.pop("accounts", None)
                entries.append(proj)
                break
    return {"entries": entries, "delivery": "projection", "count": len(entries)}


# ─── finance projection ─────────────────────────────────────────────────────

_FINANCE_DOCTYPES = (
    "Contract Held-Fund Pool",
    "Contract Held-Fund Release",
    "Payment Entry",
    "Sales Invoice",
)


def _finance_for_mandate(ev, mandate, user, doctype, doc):
    template = mandate.get("template_id") or ""
    if template not in policy.FINANCE_PROJECTION_TEMPLATES:
        return None
    if template == "contracts-manager" and doctype not in (
        "Contract Held-Fund Pool",
        "Contract Held-Fund Release",
    ):
        return None
    dims = ev.target_dims_from_values(doc, doctype=doctype)
    # Parent/authoritative project/company fields on the finance record.
    if doc.get("project"):
        dims["project"] = doc.get("project")
    if doc.get("company"):
        dims["company"] = doc.get("company")
    if doc.get("boq_header"):
        dims["boq_header"] = doc.get("boq_header")
    if not dims.get("company") or not dims.get("project"):
        return None
    if not ev.mandate_covers_dims(mandate, dims):
        return None
    decision = _single_mandate_decision(ev, mandate, user, "view_operational_detail", dims)
    if not decision["allowed"]:
        return None
    return dims


@frappe.whitelist()
def get_scoped_finance(doctype=None, name=None):
    _no_store()
    ev = _require_evaluator()
    user = frappe.session.user
    action = "view_operational_detail"
    if not doctype or doctype not in _FINANCE_DOCTYPES:
        _deny_audited(ev, user, action, "record_unavailable", doctype, name)
    active = ev.active_mandates(user)
    if not any((m.get("template_id") or "") in policy.FINANCE_PROJECTION_TEMPLATES for m in active):
        _deny_audited(ev, user, action, "template_does_not_grant_action", doctype, name)
    if name:
        if not frappe.db.exists(doctype, name):
            _deny_audited(ev, user, action, "record_unavailable", doctype, name)
        doc = frappe.get_doc(doctype, name, ignore_permissions=True)
        for mandate in active:
            if _finance_for_mandate(ev, mandate, user, doctype, doc):
                _audit(ev, user, action, "Allow", "mandate_covers_action_and_scope", doctype, name, mandate)
                row = {f: doc.get(f) for f in policy.FINANCE_FIELDS.get(doctype, ())}
                if doctype == "Contract Held-Fund Release":
                    # Bank/account identifiers are finance-only; contracts
                    # manager gets contract terms without bank details.
                    if mandate.get("template_id") == "contracts-manager":
                        for field in ("bank_account", "cash_amount", "offset_amount"):
                            row.pop(field, None)
                row["delivery"] = "projection"
                row["template_id"] = mandate.get("template_id")
                return row
        _deny_audited(ev, user, action, "mixed_scope_or_template_denies", doctype, name)
    rows = []
    for doc_name in frappe.get_all(doctype, pluck="name", ignore_permissions=True, order_by="name asc"):
        doc = frappe.get_doc(doctype, doc_name, ignore_permissions=True)
        for mandate in active:
            if _finance_for_mandate(ev, mandate, user, doctype, doc):
                row = {f: doc.get(f) for f in policy.FINANCE_FIELDS.get(doctype, ())}
                row["delivery"] = "projection"
                row["template_id"] = mandate.get("template_id")
                rows.append(row)
                break
    return {"entries": rows, "delivery": "projection", "count": len(rows), "doctype": doctype}


# ─── 8-field GM summary ─────────────────────────────────────────────────────


def _approved_progress_pct(project, period_end=None):
    """Approved measured quantity / planned BOQ quantity as of a cutoff.

    Reads the accepted measurement ledger up to ``period_end`` in a
    deterministic order and sums signed ``period_qty_delta`` values so a
    downward correction reduces approved quantity instead of being hidden by
    a per-item maximum. Future measurements beyond the requested period cutoff
    are excluded. BOQ quantities with different units are never blended into
    one physical percentage without governed weights (the schema has none), so
    heterogeneous or ambiguous units fail closed.
    """
    from datetime import date

    def _val(row, field):
        if isinstance(row, dict):
            return row.get(field)
        if hasattr(row, "get"):
            try:
                return row.get(field)
            except Exception:
                pass
        return getattr(row, field, None)

    def _to_dec(value):
        if value in (None, "") or isinstance(value, bool):
            return None
        try:
            parsed = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError):
            return None
        return parsed if parsed.is_finite() else None

    try:
        headers = (
            frappe.get_all(
                "BOQ Header",
                filters={"project": project},
                pluck="name",
                ignore_permissions=True,
            )
            or []
        )
    except Exception:
        return None
    if not headers:
        return None

    item_qty = {}
    item_units = set()
    planned_total = Decimal("0")
    try:
        item_rows = (
            frappe.get_all(
                "BOQ Item",
                filters={"boq_header": ["in", headers]},
                fields=["name", "quantity", "unit"],
                ignore_permissions=True,
            )
            or []
        )
    except Exception:
        return None
    for item in item_rows:
        item_name = str(_val(item, "name") or "").strip()
        if not item_name or item_name in item_qty:
            return None
        raw_quantity = _val(item, "quantity")
        if raw_quantity in (None, ""):
            qty = Decimal("0")
        else:
            qty = _to_dec(raw_quantity)
            if qty is None or qty < 0:
                return None
        item_qty[item_name] = qty
        planned_total += qty
        if qty > 0:
            item_units.add(str(_val(item, "unit") or "").strip())
    if planned_total <= 0 or len(item_units) > 1:
        return None

    cutoff_date = None
    if period_end not in (None, ""):
        try:
            cutoff_date = date.fromisoformat(str(period_end)[:10])
        except (TypeError, ValueError):
            return None

    try:
        pm_rows = (
            frappe.get_all(
                "Progress Measurement",
                filters={"project": project, "status": "Accepted"},
                fields=[
                    "name",
                    "measurement_date",
                    "period_cutoff_date",
                    "qs_accepted_on",
                    "imported_on",
                    "creation",
                ],
                ignore_permissions=True,
            )
            or []
        )
    except Exception:
        return None

    def _pm_sort_key(row):
        return (
            str(_val(row, "period_cutoff_date") or _val(row, "measurement_date") or "")[:10],
            str(_val(row, "measurement_date") or "")[:10],
            str(_val(row, "qs_accepted_on") or _val(row, "imported_on") or _val(row, "creation") or ""),
            str(_val(row, "name") or ""),
        )

    accepted = {}
    found = False
    seen_pm_names = set()
    for pm_row in sorted(pm_rows, key=_pm_sort_key):
        pm_name = str(_val(pm_row, "name") or "").strip()
        if not pm_name or pm_name in seen_pm_names:
            return None
        seen_pm_names.add(pm_name)
        measurement_text = str(_val(pm_row, "measurement_date") or "")[:10]
        cutoff_text = str(_val(pm_row, "period_cutoff_date") or "")[:10]
        if not measurement_text:
            measurement_text = cutoff_text
        if not cutoff_text:
            cutoff_text = measurement_text
        if not measurement_text or not cutoff_text:
            return None
        try:
            measurement_date = date.fromisoformat(measurement_text)
            row_cutoff_date = date.fromisoformat(cutoff_text)
        except (TypeError, ValueError):
            return None
        if measurement_date > row_cutoff_date:
            return None
        if cutoff_date is not None and (row_cutoff_date > cutoff_date or measurement_date > cutoff_date):
            # Future measurements beyond the requested period cutoff are excluded.
            continue
        try:
            lines = (
                frappe.get_all(
                    "Progress Measurement Line",
                    filters={"parent": pm_name, "parenttype": "Progress Measurement"},
                    fields=["boq_item", "resulting_cumulative_qty", "period_qty_delta", "idx", "name"],
                    ignore_permissions=True,
                )
                or []
            )
        except Exception:
            return None

        def _line_sort_key(line):
            try:
                idx = int(_val(line, "idx") or 0)
            except (TypeError, ValueError):
                idx = 0
            return (idx, str(_val(line, "name") or ""), str(_val(line, "boq_item") or ""))

        for line in sorted(lines, key=_line_sort_key):
            item_name = str(_val(line, "boq_item") or "").strip()
            if not item_name or item_name not in item_qty:
                return None
            found = True
            raw_delta = _val(line, "period_qty_delta")
            if raw_delta not in (None, ""):
                delta = _to_dec(raw_delta)
                if delta is None:
                    return None
                accepted[item_name] = accepted.get(item_name, Decimal("0")) + delta
            else:
                raw_result = _val(line, "resulting_cumulative_qty")
                if raw_result in (None, ""):
                    return None
                resulting = _to_dec(raw_result)
                if resulting is None:
                    return None
                accepted[item_name] = resulting
    if not found:
        return None

    measured = Decimal("0")
    for item_name, planned in item_qty.items():
        approved_qty = accepted.get(item_name, Decimal("0"))
        if approved_qty < 0:
            approved_qty = Decimal("0")
        if approved_qty > planned:
            approved_qty = planned
        measured += approved_qty
    return round(float((measured / planned_total) * Decimal("100")), 2)


@frappe.whitelist()
def get_gm_summary(project=None, period_start=None, period_end=None):
    _no_store()
    ev = _require_evaluator()
    user = frappe.session.user
    action = "view_certified_summary_projection"
    if not project or not frappe.db.exists("Project", project):
        _deny_audited(ev, user, action, "record_unavailable", "Project", project)
    company = frappe.db.get_value("Project", project, "company")
    dims = {"company": company, "project": project}
    selected = None
    for mandate in ev.active_mandates(user):
        if (mandate.get("template_id") or "") != "owner-gm-oversight":
            continue
        if not ev.mandate_covers_dims(mandate, dims):
            continue
        decision = _single_mandate_decision(ev, mandate, user, action, dims)
        if decision["allowed"]:
            selected = mandate
            break
    if not selected:
        _deny_audited(ev, user, action, "template_does_not_grant_action", "Project", project)

    from datetime import date

    def _dec(value):
        if value is None or value == "" or isinstance(value, bool):
            return None
        try:
            parsed = Decimal(str(value))
            return parsed if parsed.is_finite() else None
        except (InvalidOperation, ValueError, TypeError):
            return None

    def _as_date(value):
        text = str(value or "")[:10]
        if not text:
            return None
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None

    def _row_get(row, field):
        if isinstance(row, dict):
            return row.get(field)
        if hasattr(row, "get"):
            try:
                return row.get(field)
            except Exception:
                pass
        return getattr(row, field, None)

    def _member_rows(rows):
        out = []
        for row in rows or []:
            if isinstance(row, str):
                out.append({"boq_header": row, "ipc_calculation": row})
            else:
                out.append(
                    {
                        "boq_header": _row_get(row, "boq_header"),
                        "ipc_calculation": _row_get(row, "ipc_calculation"),
                    }
                )
        return out

    period_start_text = str(period_start or "")[:10]
    period_end_text = str(period_end or "")[:10]
    period = (
        f"{period_start_text}..{period_end_text}" if period_start_text or period_end_text else "unspecified"
    )

    def _incomplete(reason_code="incomplete_totals_withheld"):
        row = policy.gm_summary_complete_row(
            company,
            project,
            period,
            period_start_text or None,
            period_end_text or None,
            {},
        )
        _audit(ev, user, action, "Deny", reason_code, "Project", project, selected)
        return {
            "rows": [row],
            "fields": list(policy.GM_SUMMARY_FIELDS),
            "delivery": "projection",
            "template_id": selected.get("template_id"),
        }

    if not period_start_text or not period_end_text:
        return _incomplete("gm_period_missing")
    period_start_date = _as_date(period_start_text)
    period_end_date = _as_date(period_end_text)
    if not period_start_date or not period_end_date or period_start_date > period_end_date:
        return _incomplete("gm_period_invalid")
    if not company:
        return _incomplete("gm_company_missing")

    # Single governed project reporting currency: the project's company
    # default currency. All aggregated money (certificates, invoices,
    # allocated receipts and retention releases) must use exactly this
    # currency. No FX conversion or mixed-currency summation is permitted;
    # missing, malformed or mismatched evidence fails closed.
    try:
        reporting_raw = frappe.db.get_value("Company", company, "default_currency")
    except Exception:
        return _incomplete("gm_reporting_currency_unavailable")
    if not isinstance(reporting_raw, str):
        return _incomplete("gm_reporting_currency_missing")
    reporting_currency = reporting_raw.strip()
    if not reporting_currency:
        return _incomplete("gm_reporting_currency_missing")

    # All eligible approved certificates for this project/company/period are
    # included.  Mixed-scope certificates are not eligible evidence for a
    # single-project summary; malformed single-project evidence withholds
    # every total instead of supplying partial sums.
    try:
        cert_rows = (
            frappe.get_all(
                "IPC Contract Certificate",
                filters={"project": project, "company": company},
                fields=[
                    "name",
                    "status",
                    "ipc_period_start",
                    "ipc_period_end",
                    "closing_balances_snapshotted",
                ],
                ignore_permissions=True,
                order_by="name asc",
            )
            or []
        )
    except Exception:
        return _incomplete("gm_certificate_evidence_unavailable")

    eligible = []
    for cert_row in cert_rows:
        if _row_get(cert_row, "status") not in policy.APPROVED_CERT_STATUSES:
            continue
        if str(_row_get(cert_row, "ipc_period_start") or "")[:10] != period_start_text:
            continue
        if str(_row_get(cert_row, "ipc_period_end") or "")[:10] != period_end_text:
            continue
        cert_name = _row_get(cert_row, "name")
        try:
            cert_doc = frappe.get_doc("IPC Contract Certificate", cert_name, ignore_permissions=True)
            stored_members = (
                frappe.get_all(
                    "IPC Contract Certificate Member",
                    filters={"parent": cert_name, "parenttype": "IPC Contract Certificate"},
                    fields=["boq_header", "ipc_calculation"],
                    ignore_permissions=True,
                )
                or []
            )
        except Exception:
            return _incomplete("gm_certificate_member_evidence_unavailable")
        members = _member_rows(stored_members)
        if not members:
            return _incomplete("gm_certificate_members_missing")
        member_headers = set()
        for member in members:
            header = member.get("boq_header")
            calc = member.get("ipc_calculation")
            if not header or not calc:
                return _incomplete("gm_certificate_members_incomplete")
            if not frappe.db.exists("BOQ Header", header):
                return _incomplete("gm_certificate_member_header_missing")
            header_project = frappe.db.get_value("BOQ Header", header, "project")
            if not header_project:
                return _incomplete("gm_certificate_member_project_missing")
            header_company = frappe.db.get_value("Project", header_project, "company")
            if header_project != project or (header_company and header_company != company):
                # Mixed-scope certificates never feed a single-project row.
                member_headers = None
                break
            member_headers.add(header)
        if member_headers is None:
            continue
        if not member_headers:
            return _incomplete("gm_certificate_members_missing")
        cert_project = _row_get(cert_doc, "project")
        cert_company = _row_get(cert_doc, "company")
        if cert_project != project or cert_company != company:
            return _incomplete("gm_certificate_scope_mismatch")
        eligible.append((cert_doc, sorted(member_headers)))

    if not eligible:
        return _incomplete("gm_no_eligible_certificate")

    # Pass the requested period cutoff to the progress projection while
    # remaining compatible with legacy one-argument test stubs.
    import inspect

    try:
        _progress_params = inspect.signature(_approved_progress_pct).parameters
        _progress_accepts_cutoff = (
            "period_end" in _progress_params
            or len(_progress_params) >= 2
            or any(p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD) for p in _progress_params.values())
        )
    except (TypeError, ValueError):
        _progress_accepts_cutoff = True
    progress = (
        _approved_progress_pct(project, period_end_date.isoformat())
        if _progress_accepts_cutoff
        else _approved_progress_pct(project)
    )
    if progress is None:
        return _incomplete("gm_progress_evidence_missing")

    total_gross = Decimal("0")
    total_billed = Decimal("0")
    total_net = Decimal("0")
    total_retention = Decimal("0")
    total_advance = Decimal("0")
    target_invoices = set()
    target_invoice_evidence = {}
    seen_cert_names = set()
    tolerance = Decimal("0.01")
    gross_component_types = {
        "Gross Certified Work (Original)",
        "Gross Certified Work (Variations)",
    }
    known_summary_components = gross_component_types | {
        "Gross Certified Value (Total)",
        "Approved Net Payable",
    }
    for cert_doc, _headers in eligible:
        cert_name = str(_row_get(cert_doc, "name") or "").strip()
        if cert_name:
            if cert_name in seen_cert_names:
                return _incomplete("gm_duplicate_certificate_evidence")
            seen_cert_names.add(cert_name)
        if int(_row_get(cert_doc, "closing_balances_snapshotted") or 0) != 1:
            return _incomplete("gm_certificate_snapshot_incomplete")
        cert_currency = str(_row_get(cert_doc, "currency") or "").strip()
        if not cert_currency:
            return _incomplete("gm_certificate_currency_missing")
        if cert_currency != reporting_currency:
            return _incomplete("gm_certificate_reporting_currency_mismatch")

        # Period gross comes from approved period financial-summary rows.
        # Never infer gross or billed amounts from a default VAT rate. Every
        # summary component must be unique/numeric/proportional; duplicate or
        # contradictory evidence fails closed instead of returning partial sums.
        summary_rows = _row_get(cert_doc, "financial_summary") or []
        gross_components = {}
        total_gross_component = None
        net_payable_component = None
        malformed_summary = False
        duplicate_summary_component = False
        seen_summary_components = set()
        for row in summary_rows:
            component = str(_row_get(row, "component_type") or "").strip()
            if not component:
                continue
            if component in seen_summary_components:
                duplicate_summary_component = True
                continue
            seen_summary_components.add(component)
            if component not in known_summary_components:
                continue
            amount = _dec(_row_get(row, "approved_amount"))
            if amount is None:
                malformed_summary = True
                continue
            if component in gross_component_types:
                gross_components[component] = amount
            elif component == "Gross Certified Value (Total)":
                total_gross_component = amount
            elif component == "Approved Net Payable":
                net_payable_component = amount
        if duplicate_summary_component:
            return _incomplete("gm_financial_summary_duplicate")
        if malformed_summary:
            return _incomplete("gm_gross_evidence_incomplete")
        if gross_components:
            if total_gross_component is None:
                return _incomplete("gm_gross_total_missing")
            components_total = sum(gross_components.values(), Decimal("0"))
            if abs(components_total - total_gross_component) > tolerance:
                return _incomplete("gm_gross_components_contradictory")
            period_gross = total_gross_component
        elif total_gross_component is not None:
            period_gross = total_gross_component
        else:
            return _incomplete("gm_gross_evidence_missing")

        net_payable = _dec(_row_get(cert_doc, "approved_net_payable"))
        retention = _dec(_row_get(cert_doc, "closing_initial_retention_balance_snapshot"))
        advance = _dec(_row_get(cert_doc, "closing_advance_balance_snapshot"))
        if any(value is None for value in (net_payable, retention, advance)):
            return _incomplete("gm_certificate_financial_evidence_missing")
        if net_payable_component is not None and abs(net_payable_component - net_payable) > tolerance:
            return _incomplete("gm_net_payable_contradictory")

        invoicing_status = str(_row_get(cert_doc, "invoicing_status") or "").strip()
        linked_invoice = str(_row_get(cert_doc, "linked_sales_invoice") or "").strip()
        billed = Decimal("0")
        if linked_invoice:
            if linked_invoice in target_invoices:
                return _incomplete("gm_duplicate_invoice_evidence")
            try:
                if not frappe.db.exists("Sales Invoice", linked_invoice):
                    return _incomplete("gm_linked_invoice_missing")
                invoice_doc = frappe.get_doc("Sales Invoice", linked_invoice, ignore_permissions=True)
            except Exception:
                return _incomplete("gm_linked_invoice_unavailable")
            if int(_row_get(invoice_doc, "docstatus") or 0) != 1:
                return _incomplete("gm_linked_invoice_not_submitted")
            if str(_row_get(invoice_doc, "status") or "") == "Cancelled":
                return _incomplete("gm_linked_invoice_cancelled")
            if str(_row_get(invoice_doc, "company") or "") != str(company):
                return _incomplete("gm_linked_invoice_company_mismatch")
            if str(_row_get(invoice_doc, "project") or "") != str(project):
                return _incomplete("gm_linked_invoice_project_mismatch")
            cert_customer = str(_row_get(cert_doc, "customer") or "").strip()
            invoice_customer = str(_row_get(invoice_doc, "customer") or "").strip()
            if not cert_customer:
                return _incomplete("gm_certificate_party_missing")
            if not invoice_customer:
                return _incomplete("gm_linked_invoice_party_missing")
            if cert_customer != invoice_customer:
                return _incomplete("gm_linked_invoice_customer_mismatch")
            invoice_currency = str(_row_get(invoice_doc, "currency") or "").strip()
            if not invoice_currency:
                return _incomplete("gm_linked_invoice_currency_missing")
            if invoice_currency != reporting_currency:
                return _incomplete("gm_linked_invoice_reporting_currency_mismatch")
            if cert_currency != invoice_currency:
                return _incomplete("gm_linked_invoice_currency_mismatch")
            party_currency = str(_row_get(invoice_doc, "party_account_currency") or "").strip()
            if party_currency and party_currency != invoice_currency:
                return _incomplete("gm_linked_invoice_party_currency_mismatch")
            grand_total = _dec(_row_get(invoice_doc, "grand_total"))
            if grand_total is None or grand_total < 0:
                return _incomplete("gm_linked_invoice_total_missing")
            billed = grand_total
            target_invoices.add(linked_invoice)
            target_invoice_evidence[linked_invoice] = {
                "customer": invoice_customer,
                "currency": invoice_currency,
                "grand_total": grand_total,
            }
        elif invoicing_status in ("Pending Invoice", "Zero-Net Closed", "Not Applicable (Opening)"):
            billed = Decimal("0")
        else:
            return _incomplete("gm_billed_evidence_missing")

        total_gross += period_gross
        total_billed += billed
        total_net += net_payable
        total_retention += retention
        total_advance += advance

    # Customer cash receipts: submitted, Receive/Customer Payment Entries in
    # this period, allocated in Payment Entry Reference to an eligible
    # certificate's linked Sales Invoice. Drafts, supplier/Pay entries,
    # out-of-period entries and unallocated or unrelated allocations are
    # excluded. Allocations to eligible invoices must match invoice party and
    # currency and cannot duplicate/exceed the invoice evidence.
    collected = Decimal("0")
    receipt_allocated_seen = False
    seen_payment_names = set()
    collected_by_invoice = {}
    try:
        payment_rows = (
            frappe.get_all(
                "Payment Entry",
                filters={"project": project, "company": company},
                fields=[
                    "name",
                    "posting_date",
                    "payment_type",
                    "party_type",
                    "party",
                    "paid_from_account_currency",
                    "paid_to_account_currency",
                    "docstatus",
                    "status",
                    "paid_amount",
                    "received_amount",
                ],
                ignore_permissions=True,
                order_by="name asc",
            )
            or []
        )
    except Exception:
        return _incomplete("gm_receipt_evidence_unavailable")
    for payment in payment_rows:
        if int(_row_get(payment, "docstatus") or 0) != 1:
            continue
        if str(_row_get(payment, "status") or "") in ("Draft", "Cancelled"):
            continue
        if str(_row_get(payment, "payment_type") or "") != "Receive":
            continue
        if str(_row_get(payment, "party_type") or "") != "Customer":
            continue
        posting_date = _as_date(_row_get(payment, "posting_date"))
        if not posting_date or posting_date < period_start_date or posting_date > period_end_date:
            continue
        paid_amount = _dec(_row_get(payment, "paid_amount"))
        if paid_amount is None or paid_amount <= 0:
            return _incomplete("gm_receipt_amount_missing")
        payment_name = str(_row_get(payment, "name") or "").strip()
        if payment_name:
            if payment_name in seen_payment_names:
                return _incomplete("gm_duplicate_receipt_evidence")
            seen_payment_names.add(payment_name)
        try:
            references = (
                frappe.get_all(
                    "Payment Entry Reference",
                    filters={"parent": payment_name, "parenttype": "Payment Entry"},
                    fields=["reference_doctype", "reference_name", "allocated_amount"],
                    ignore_permissions=True,
                )
                or []
            )
        except Exception:
            return _incomplete("gm_receipt_allocation_unavailable")
        allocated = Decimal("0")
        relevant = False
        payment_party = str(_row_get(payment, "party") or "").strip()
        paid_from_currency = str(_row_get(payment, "paid_from_account_currency") or "").strip()
        payment_currency_alias = str(_row_get(payment, "currency") or "").strip()
        payment_currency = paid_from_currency or payment_currency_alias
        paid_to_currency = str(_row_get(payment, "paid_to_account_currency") or "").strip()
        seen_references = set()
        for reference in references:
            if str(_row_get(reference, "reference_doctype") or "") != "Sales Invoice":
                continue
            reference_name = str(_row_get(reference, "reference_name") or "").strip()
            if reference_name not in target_invoices:
                continue
            if reference_name in seen_references:
                return _incomplete("gm_receipt_duplicate_allocation")
            seen_references.add(reference_name)
            invoice_evidence = target_invoice_evidence.get(reference_name) or {}
            if not payment_party or payment_party != invoice_evidence.get("customer"):
                return _incomplete("gm_receipt_party_mismatch")
            if paid_from_currency and payment_currency_alias and paid_from_currency != payment_currency_alias:
                return _incomplete("gm_receipt_currency_contradictory")
            if not payment_currency or payment_currency != reporting_currency:
                return _incomplete("gm_receipt_reporting_currency_mismatch")
            if payment_currency != invoice_evidence.get("currency"):
                return _incomplete("gm_receipt_currency_mismatch")
            if not paid_to_currency or paid_to_currency != reporting_currency:
                return _incomplete("gm_receipt_paid_to_currency_mismatch")
            allocated_amount = _dec(_row_get(reference, "allocated_amount"))
            if allocated_amount is None or allocated_amount < 0:
                return _incomplete("gm_receipt_allocation_invalid")
            allocated += allocated_amount
            collected_by_invoice[reference_name] = (
                collected_by_invoice.get(reference_name, Decimal("0")) + allocated_amount
            )
            invoice_total = invoice_evidence.get("grand_total")
            if invoice_total is not None and collected_by_invoice[reference_name] > invoice_total + tolerance:
                return _incomplete("gm_receipt_exceeds_invoice_total")
            relevant = True
        if not relevant or allocated <= 0:
            continue
        if allocated > paid_amount + tolerance:
            return _incomplete("gm_receipt_over_allocated")
        collected += allocated
        receipt_allocated_seen = True
    if total_net > 0 and not receipt_allocated_seen:
        return _incomplete("gm_receipt_evidence_missing")

    # Retention release status is kept separate from customer cash and is
    # filtered to the requested period's effective release date.
    released_collected = Decimal("0")
    released_pending = Decimal("0")
    seen_release_names = set()
    try:
        release_rows = (
            frappe.get_all(
                "Contract Held-Fund Release",
                filters={"project": project, "company": company},
                fields=[
                    "name",
                    "status",
                    "settlement_state",
                    "release_amount",
                    "posting_date",
                    "eligibility_date",
                    "currency",
                ],
                ignore_permissions=True,
                order_by="name asc",
            )
            or []
        )
    except Exception:
        return _incomplete("gm_release_evidence_unavailable")
    for release in release_rows:
        release_name = str(_row_get(release, "name") or "").strip()
        if release_name:
            if release_name in seen_release_names:
                return _incomplete("gm_duplicate_release_evidence")
            seen_release_names.add(release_name)
        release_status = str(_row_get(release, "status") or "")
        settlement_state = str(_row_get(release, "settlement_state") or "")
        if release_status == "Cancelled" or settlement_state == "Reversed":
            continue
        if release_status not in ("Approved", "Settled"):
            continue
        effective_date = _as_date(_row_get(release, "posting_date") or _row_get(release, "eligibility_date"))
        if not effective_date:
            return _incomplete("gm_release_date_missing")
        if effective_date < period_start_date or effective_date > period_end_date:
            continue
        release_currency = str(_row_get(release, "currency") or "").strip()
        if not release_currency:
            return _incomplete("gm_release_currency_missing")
        if release_currency != reporting_currency:
            return _incomplete("gm_release_reporting_currency_mismatch")
        release_amount = _dec(_row_get(release, "release_amount"))
        if release_amount is None or release_amount < 0:
            return _incomplete("gm_release_amount_missing")
        if settlement_state == "Settled" or release_status == "Settled":
            released_collected += release_amount
        elif settlement_state in ("Not Settled", ""):
            released_pending += release_amount
        else:
            return _incomplete("gm_release_settlement_unknown")

    outstanding = (total_net - collected).quantize(Decimal("0.01"))
    values = {
        "approved_progress_pct": progress,
        "certified_gross_work": float(total_gross.quantize(Decimal("0.01"))),
        "billed_incl_tax": float(total_billed.quantize(Decimal("0.01"))),
        "net_payable": float(total_net.quantize(Decimal("0.01"))),
        "collected_cash": float(collected.quantize(Decimal("0.01"))),
        "net_payable_outstanding": float(outstanding),
        "retention_held_pool_closing": float(total_retention.quantize(Decimal("0.01"))),
        "unrecovered_advance_remaining": float(total_advance.quantize(Decimal("0.01"))),
    }
    row = policy.gm_summary_complete_row(
        company,
        project,
        period,
        period_start_text,
        period_end_text,
        values,
        float(released_collected.quantize(Decimal("0.01"))),
        float(released_pending.quantize(Decimal("0.01"))),
    )
    _audit(ev, user, action, "Allow", "mandate_covers_action_and_scope", "Project", project, selected)
    return {
        "rows": [row],
        "fields": list(policy.GM_SUMMARY_FIELDS),
        "delivery": "projection",
        "template_id": selected.get("template_id"),
    }


# ─── files metadata projection ──────────────────────────────────────────────


@frappe.whitelist()
def get_scoped_files(attached_to_doctype=None, attached_to_name=None):
    _no_store()
    ev = _require_evaluator()
    user = frappe.session.user
    action = "view_operational_detail"
    if attached_to_doctype != "Progress Measurement" or not attached_to_name:
        _deny_audited(ev, user, action, "record_unavailable", attached_to_doctype, attached_to_name)
    if not frappe.db.exists("Progress Measurement", attached_to_name):
        _deny_audited(ev, user, action, "record_unavailable", attached_to_doctype, attached_to_name)
    pm = frappe.get_doc("Progress Measurement", attached_to_name, ignore_permissions=True)
    dims = ev.target_dims_from_values(pm, doctype="Progress Measurement")
    selected = None
    for mandate in ev.active_mandates(user):
        if not ev.mandate_covers_dims(mandate, dims):
            continue
        if not _single_mandate_decision(ev, mandate, user, action, dims)["allowed"]:
            continue
        template = mandate.get("template_id") or ""
        if policy.file_action_allowed(template, policy.FIELD_EVIDENCE, "preview"):
            selected = mandate
            break
    if not selected:
        _deny_audited(
            ev, user, action, "file_classification_denies_preview", attached_to_doctype, attached_to_name
        )
    files = (
        frappe.get_all(
            "File",
            filters={"attached_to_doctype": attached_to_doctype, "attached_to_name": attached_to_name},
            fields=[
                "name",
                "file_name",
                "file_type",
                "file_size",
                "is_private",
                "attached_to_doctype",
                "attached_to_name",
                "attached_to_field",
            ],
            ignore_permissions=True,
        )
        or []
    )
    template = selected.get("template_id") or ""
    out = []
    for f in files:
        classification = policy.classify_attachment(
            f.get("attached_to_doctype"), f.get("attached_to_field"), f.get("file_name")
        )
        out.append(
            {
                **f,
                "classification": classification,
                "download_allowed": policy.file_action_allowed(template, classification, "download"),
                "preview_allowed": policy.file_action_allowed(template, classification, "preview"),
            }
        )
    _audit(
        ev,
        user,
        action,
        "Allow",
        "mandate_covers_action_and_scope",
        attached_to_doctype,
        attached_to_name,
        selected,
    )
    return {"files": out, "delivery": "projection", "template_id": template}


# ─── warehouse receipt projection (Storekeeper positive channel) ────────────

_RECEIPT_DOCTYPES = ("Purchase Receipt", "Stock Entry")
_RECEIPT_FIELDS = (
    "name",
    "posting_date",
    "company",
    "project",
    "cost_center",
    "status",
    "docstatus",
    "set_warehouse",
    "from_warehouse",
    "to_warehouse",
    "purpose",
    "supplier",
)
_RECEIPT_ITEM_FIELDS = (
    "item_code",
    "item_name",
    "qty",
    "received_qty",
    "rejected_qty",
    "warehouse",
    "project",
    "cost_center",
    "boq_header",
)


def _receipt_projection(doc, template):
    row = {f: doc.get(f) for f in _RECEIPT_FIELDS}
    row["items"] = [
        {f: item.get(f) for f in _RECEIPT_ITEM_FIELDS if f != "supplier"} for item in (doc.get("items") or [])
    ]
    row["delivery"] = "projection"
    row["template_id"] = template
    return row


@frappe.whitelist()
def get_scoped_receipt(name=None, doctype="Purchase Receipt"):
    """Storekeeper quantity-only receipt projection (no rates/prices)."""
    _no_store()
    ev = _require_evaluator()
    user = frappe.session.user
    action = "view_operational_detail"
    if doctype not in _RECEIPT_DOCTYPES:
        _deny_audited(ev, user, action, "record_unavailable", doctype, name)
    active = ev.active_mandates(user)
    if not any((m.get("template_id") or "") == "storekeeper" for m in active):
        _deny_audited(ev, user, action, "template_does_not_grant_action", doctype, name)
    if name:
        if not frappe.db.exists(doctype, name):
            _deny_audited(ev, user, action, "record_unavailable", doctype, name)
        doc = frappe.get_doc(doctype, name, ignore_permissions=True)
        dims = ev.target_dims_from_values(doc, doctype=doctype)
        for mandate in active:
            if (mandate.get("template_id") or "") != "storekeeper":
                continue
            if not ev.mandate_covers_dims(mandate, dims):
                continue
            if not _single_mandate_decision(ev, mandate, user, action, dims)["allowed"]:
                continue
            _audit(ev, user, action, "Allow", "mandate_covers_action_and_scope", doctype, name, mandate)
            return _receipt_projection(doc, "storekeeper")
        _deny_audited(ev, user, action, "mixed_scope_or_template_denies", doctype, name)
    entries = []
    for doc_name in frappe.get_all(doctype, pluck="name", ignore_permissions=True, order_by="name asc"):
        doc = frappe.get_doc(doctype, doc_name, ignore_permissions=True)
        dims = ev.target_dims_from_values(doc, doctype=doctype)
        for mandate in active:
            if (mandate.get("template_id") or "") != "storekeeper":
                continue
            if not ev.mandate_covers_dims(mandate, dims):
                continue
            if not _single_mandate_decision(ev, mandate, user, action, dims)["allowed"]:
                continue
            entries.append(_receipt_projection(doc, "storekeeper"))
            break
    return {"entries": entries, "delivery": "projection", "count": len(entries), "doctype": doctype}
