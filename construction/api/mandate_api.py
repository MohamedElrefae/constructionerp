"""WP03 first-vertical-slice mandate APIs.

Ordinary authenticated sessions only. Every protected endpoint re-checks the
correlated mandate on the current request (server UTC, current policy
revision, account enabled) and returns the identical generic denial for
missing and unauthorized records (BD-16). Responses are server projections:
picked operational fields only, never commercial rates, bank or HR data.
QS review records an attestation (``qs_reviewed_by/on``); acceptance posting
and rollups remain the existing Progress Measurement service (WP08) and are
not invoked by this slice.
"""

from __future__ import annotations

import uuid

import frappe
from frappe import _

_GENERIC_DENIAL_EN = "This record or action is unavailable."
_GENERIC_DENIAL_AR = "هذا السجل أو الإجراء غير متاح."
_EVALUATOR_FALLBACK = {"loaded": False, "module": None}


def _load_evaluator():
    """Load the evaluator, including a by-path fallback, or return None."""
    try:
        from construction.services import mandate_evaluator as _ev

        return _ev
    except Exception:
        pass
    if _EVALUATOR_FALLBACK["loaded"]:
        return _EVALUATOR_FALLBACK["module"]
    module = None
    try:
        import importlib.util
        from pathlib import Path

        path = Path(__file__).resolve().parents[1] / "services" / "mandate_evaluator.py"
        spec = importlib.util.spec_from_file_location("mandate_evaluator_api_fallback", path)
        if spec is not None and spec.loader is not None:
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
    except Exception:
        module = None
    _EVALUATOR_FALLBACK.update({"loaded": True, "module": module})
    return module


class _UnavailableEvaluator:
    """Fail-closed stand-in: any evaluator call is a generic 403 denial."""

    GENERIC_DENIAL_EN = _GENERIC_DENIAL_EN
    GENERIC_DENIAL_AR = _GENERIC_DENIAL_AR

    def __getattr__(self, name):
        _deny()


ev = _load_evaluator() or _UnavailableEvaluator()


def _require_evaluator():
    module = _load_evaluator()
    if module is None:
        _deny()
    return module


_PM_DETAIL_FIELDS = (
    "name",
    "project",
    "boq_header",
    "measurement_type",
    "measurement_date",
    "period_cutoff_date",
    "status",
    "submitted_by",
    "submitted_on",
    "qs_reviewed_by",
    "qs_reviewed_on",
    "rejection_reason",
)
_PM_LINE_FIELDS = (
    "boq_item",
    "execution_node",
    "entered_value",
    "period_qty_delta",
    "resulting_cumulative_qty",
)


def _generic_message():
    try:
        lang = (frappe.local.lang or "") if hasattr(frappe.local, "lang") else ""
        if str(lang).startswith("ar"):
            return _GENERIC_DENIAL_AR
    except Exception:
        pass
    return _GENERIC_DENIAL_EN


def _deny():
    frappe.throw(_(_generic_message()), frappe.PermissionError)


def _no_store():
    try:
        frappe.local.response_headers.set("Cache-Control", "no-store,no-cache,must-revalidate,max-age=0")
        frappe.local.response_headers.set("Pragma", "no-cache")
    except Exception:
        pass


def _require_admin():
    user = frappe.session.user
    if user == "Administrator" or "System Manager" in frappe.get_roles(user):
        return user
    _deny()


def _load_pm(name):
    if not name or not frappe.db.exists("Progress Measurement", name):
        return None
    return frappe.get_doc("Progress Measurement", name, ignore_permissions=True)


def _pm_dims(pm):
    dims = ev.target_dims_from_values(pm, doctype="Progress Measurement")
    return dims


def _scope_version():
    doc_name = frappe.db.get_value("User Scope Context", {"user": frappe.session.user}, "scope_version")
    return int(doc_name or 0)


def _check_stale(expected_scope_version, expected_policy_revision):
    """Stale-tab / stale-policy guard. Returns a reason code or None."""
    if expected_policy_revision not in (None, ""):
        try:
            if int(expected_policy_revision) != int(ev.current_policy_revision() or -1):
                return "stale_policy_revision"
        except (TypeError, ValueError):
            return "stale_policy_revision"
    if expected_scope_version not in (None, ""):
        try:
            if int(expected_scope_version) != _scope_version():
                return "stale_scope_context"
        except (TypeError, ValueError):
            return "stale_scope_context"
    return None


def _pm_projection(pm, delivery):
    row = {f: pm.get(f) for f in _PM_DETAIL_FIELDS}
    row["delivery"] = delivery
    row["lines"] = [{f: line.get(f) for f in _PM_LINE_FIELDS} for line in (pm.get("lines") or [])]
    return row


@frappe.whitelist()
def get_my_mandates():
    _require_evaluator()
    user = frappe.session.user
    try:
        enabled = bool(frappe.db.get_value("User", user, "enabled")) if user else False
    except Exception:
        enabled = False
    if not enabled:
        ev.record_event(
            actor_user=user,
            event_type="Authorization",
            result="Deny",
            reason_code="user_disabled",
            action="view_operational_detail",
            target_user=user,
            target_doctype="Correlated Mandate",
        )
        _deny()
    rows = frappe.get_all(
        "Correlated Mandate",
        filters={"user": user},
        fields=[
            "mandate_id",
            "template_id",
            "company",
            "project",
            "boq_header",
            "state",
            "starts_at",
            "ends_at",
            "policy_revision",
            "currency",
            "monetary_limit",
        ],
        ignore_permissions=True,
        order_by="mandate_id asc",
    )
    return {"user": user, "mandates": rows or []}


@frappe.whitelist()
def get_scoped_inbox():
    _require_evaluator()
    user = frappe.session.user
    active = ev.active_mandates(user)
    # Strict BD-15: there is no empty-dimension probe. Each entry below
    # is admitted only when its OWN mandate grants the action and covers
    # the entry's trusted dimensions (record/parent-resolved); the
    # disable/enable state is re-checked on this request.
    try:
        user_enabled = bool(frappe.db.get_value("User", user, "enabled")) if user else False
    except Exception:
        user_enabled = False
    if not user_enabled:
        ev.record_event(
            actor_user=user,
            event_type="Authorization",
            result="Deny",
            reason_code="user_disabled",
            action="view_operational_detail",
            target_user=user,
            target_doctype="Progress Measurement",
        )
        _deny()
    if not active:
        ev.record_event(
            actor_user=user,
            event_type="Authorization",
            result="Deny",
            reason_code="no_active_mandate",
            action="view_operational_detail",
            target_user=user,
            target_doctype="Progress Measurement",
        )
        _deny()
    entries = []
    for mandate in active:
        grants = ev.TEMPLATE_ACTION_GRANTS.get(mandate.get("template_id") or "", {})
        if "view_operational_detail" in grants.get("allow", []):
            delivery = "allow"
        elif "view_operational_detail" in grants.get("projection", []):
            delivery = "projection"
        else:
            continue
        filters = {"status": "Submitted"}
        if mandate.get("project"):
            filters["project"] = mandate["project"]
        if ev.mandate_dim_mode(mandate, "boq_header") == "required" and mandate.get("boq_header"):
            filters["boq_header"] = mandate["boq_header"]
        names = frappe.get_all(
            "Progress Measurement",
            filters=filters,
            pluck="name",
            ignore_permissions=True,
            order_by="measurement_date asc, name asc",
        )
        for name in names or []:
            pm = _load_pm(name)
            if pm and ev.mandate_covers_dims(mandate, _pm_dims(pm)):
                row = _pm_projection(pm, delivery)
                for drop in (
                    "lines",
                    "submitted_on",
                    "qs_reviewed_on",
                    "rejection_reason",
                    "period_cutoff_date",
                    "measurement_type",
                ):
                    row.pop(drop, None)
                row["mandate_id"] = mandate.get("mandate_id")
                row["reviewable"] = delivery == "allow" and bool(
                    grants.get("conditional") and "review_measurement" in grants["conditional"]
                )
                entries.append(row)
    if entries:
        ev.record_event(
            actor_user=user,
            event_type="Authorization",
            result="Allow",
            reason_code="mandate_covers_action_and_scope",
            action="view_operational_detail",
            target_user=user,
            target_doctype="Progress Measurement",
        )
        return {"entries": entries}
    ev.record_event(
        actor_user=user,
        event_type="Authorization",
        result="Deny",
        reason_code="dimension_mismatch",
        action="view_operational_detail",
        target_user=user,
        target_doctype="Progress Measurement",
    )
    _deny()


@frappe.whitelist()
def get_scoped_measurement(name):
    _require_evaluator()
    user = frappe.session.user
    pm = _load_pm(name)
    if not pm:
        ev.record_event(
            actor_user=user,
            event_type="Authorization",
            result="Deny",
            reason_code="record_unavailable",
            action="view_operational_detail",
            target_doctype="Progress Measurement",
            target_name=name,
        )
        _deny()
    decision = ev.authorize(
        user,
        "view_operational_detail",
        _pm_dims(pm),
        target_doctype="Progress Measurement",
        target_name=name,
    )
    if not decision["allowed"]:
        _deny()
    return _pm_projection(pm, decision["delivery"])


@frappe.whitelist(methods=["POST"])
def review_measurement(name, expected_scope_version=None, expected_policy_revision=None):
    _require_evaluator()
    user = frappe.session.user
    correlation_id = uuid.uuid4().hex

    def _deny_review(reason, mandate_id=None):
        try:
            frappe.db.rollback()
        except Exception:
            pass
        try:
            ev.record_event(
                actor_user=user,
                event_type="Authorization",
                result="Deny",
                reason_code=reason,
                action="review_measurement",
                target_user=user,
                mandate_id=mandate_id,
                target_doctype="Progress Measurement",
                target_name=name,
                correlation_id=correlation_id,
            )
        except Exception:
            pass
        _deny()

    if expected_scope_version in (None, "") or expected_policy_revision in (None, ""):
        _deny_review("missing_review_version")

    def _as_version_int(value):
        if isinstance(value, bool):
            return None
        text = str(value).strip()
        if not text or not text.isdigit():
            return None
        return int(text)

    expected_scope = _as_version_int(expected_scope_version)
    expected_policy = _as_version_int(expected_policy_revision)
    if expected_scope is None or expected_policy is None:
        _deny_review("invalid_review_version")

    pm_pre = _load_pm(name)
    if not pm_pre:
        _deny_review("record_unavailable")

    def _fingerprint(pm):
        lines = []
        for line in pm.get("lines") or []:
            lines.append(
                (
                    line.get("boq_item"),
                    line.get("execution_node"),
                    line.get("period_qty_delta"),
                    line.get("resulting_cumulative_qty"),
                )
            )
        return (
            pm.get("name"),
            pm.get("project"),
            pm.get("boq_header"),
            pm.get("submitted_by"),
            pm.get("status"),
            str(pm.get("modified") or ""),
            tuple(lines),
        )

    # Lock the measurement row, then verify nothing changed between the
    # initial read and the locked read (concurrent reassignment).
    try:
        pm = frappe.get_doc("Progress Measurement", name, for_update=True)
    except Exception:
        _deny_review("record_unavailable")
    if not pm or _fingerprint(pm) != _fingerprint(pm_pre):
        _deny_review("concurrent_reassignment")

    # Lock the user's scope context row and re-check both supplied versions
    # inside the same transaction as the write.
    try:
        scope_name = frappe.db.get_value("User Scope Context", {"user": user}, "name", for_update=True)
        scope_version = 0
        if scope_name:
            scope_doc = frappe.get_doc("User Scope Context", scope_name, for_update=True)
            scope_version = int(scope_doc.get("scope_version") or 0)
    except Exception:
        _deny_review("stale_scope_context")
    if scope_version != expected_scope:
        _deny_review("stale_scope_context")

    try:
        current_revision = ev.current_policy_revision()
        if current_revision is None or int(current_revision) != expected_policy:
            _deny_review("stale_policy_revision")
    except Exception:
        _deny_review("stale_policy_revision")

    try:
        user_enabled = bool(frappe.db.get_value("User", user, "enabled")) if user else False
    except Exception:
        user_enabled = False
    if not user_enabled:
        _deny_review("user_disabled")

    context = {"actor_is_submitter": bool(pm.get("submitted_by") and pm.get("submitted_by") == user)}
    decision = ev.evaluate(user, "review_measurement", _pm_dims(pm), context)
    if not decision.get("allowed"):
        _deny_review(decision.get("reason_code") or "denied", decision.get("mandate_id"))

    if str(pm.get("status") or "") != "Submitted":
        _deny_review("invalid_review_status", decision.get("mandate_id"))
    if pm.get("qs_reviewed_by") or pm.get("qs_reviewed_on"):
        _deny_review("duplicate_review", decision.get("mandate_id"))

    now = ev._now()
    updated = False
    try:
        frappe.db.sql(
            """
            UPDATE `tabProgress Measurement`
            SET `qs_reviewed_by`=%s, `qs_reviewed_on`=%s,
                `modified`=%s, `modified_by`=%s
            WHERE `name`=%s AND `status`=%s
              AND (`qs_reviewed_by` IS NULL OR `qs_reviewed_by`='')
              AND (`qs_reviewed_on` IS NULL OR `qs_reviewed_on`='')
              AND `project`=%s AND `boq_header`=%s
            """,
            (
                user,
                now,
                now,
                user,
                name,
                "Submitted",
                pm.get("project"),
                pm.get("boq_header"),
            ),
        )
        rows = frappe.db.sql(
            "SELECT `qs_reviewed_by`, `qs_reviewed_on` FROM `tabProgress Measurement` WHERE `name`=%s",
            (name,),
            as_dict=True,
        )
        lock_row = rows[0] if rows else {}
        updated = (
            str(lock_row.get("qs_reviewed_by") or "") == str(user or "")
            and lock_row.get("qs_reviewed_on") is not None
        )
    except Exception:
        updated = False
    if not updated:
        _deny_review("duplicate_review", decision.get("mandate_id"))

    # The attestation and its allow-audit commit atomically in one transaction.
    try:
        audited = ev.record_event(
            actor_user=user,
            event_type="Authorization",
            result="Allow",
            reason_code="mandate_covers_action_and_scope",
            action="review_measurement",
            target_user=user,
            mandate_id=decision.get("mandate_id"),
            template_id=decision.get("template_id"),
            target_doctype="Progress Measurement",
            target_name=name,
            correlation_id=correlation_id,
            commit=False,
        )
    except Exception:
        audited = False
    if not audited:
        _deny_review("audit_unavailable", decision.get("mandate_id"))
    try:
        frappe.db.commit()
    except Exception:
        _deny_review("review_commit_failed", decision.get("mandate_id"))

    return {
        "name": name,
        "qs_reviewed_by": user,
        "qs_reviewed_on": str(now),
        "status": pm.get("status"),
        "mandate_id": decision.get("mandate_id"),
    }


@frappe.whitelist()
def get_scoped_certificate_summary(boq_header=None, project=None):
    _require_evaluator()
    user = frappe.session.user
    dims = {}
    if boq_header:
        header_project = frappe.db.get_value("BOQ Header", boq_header, "project")
        # Trusted parent resolution (company via Project, package via
        # the BOQ Header record when it carries it); strict BD-15
        # denies when a required dimension is missing/mismatched.
        dims = ev.target_dims_from_values(
            {"name": boq_header, "boq_header": boq_header, "project": header_project},
            doctype="BOQ Header",
        )
    elif project:
        dims = ev.target_dims_from_values({"project": project})
    decision = ev.authorize(
        user,
        "view_certified_summary_projection",
        dims,
        target_doctype="BOQ Header",
        target_name=boq_header,
    )
    if not decision["allowed"]:
        _deny()
    mandate = None
    for row in ev.active_mandates(user):
        if (row.get("mandate_id") or row.get("name")) == decision.get("mandate_id"):
            mandate = row
            break
    filters = {}
    if project or dims.get("project"):
        filters["project"] = dims["project"]
    if boq_header:
        filters["boq_header"] = boq_header
    names = frappe.get_all(
        "Progress Measurement",
        filters=filters,
        pluck="name",
        ignore_permissions=True,
    )
    total_qty = 0.0
    accepted_qty = 0.0
    line_count = 0
    status_counts = {}
    for name in names or []:
        pm = _load_pm(name)
        if not pm or (mandate and not ev.mandate_covers_dims(mandate, _pm_dims(pm))):
            continue
        status = pm.get("status") or ""
        status_counts[status] = status_counts.get(status, 0) + 1
        for line in pm.get("lines") or []:
            line_count += 1
            try:
                total_qty += float(line.get("period_qty_delta") or 0)
            except (TypeError, ValueError):
                pass
            if status == "Accepted":
                try:
                    accepted_qty += float(line.get("resulting_cumulative_qty") or 0)
                except (TypeError, ValueError):
                    pass
    return {
        "company": dims.get("company"),
        "project": dims.get("project"),
        "boq_header": boq_header,
        "delivery": decision["delivery"],
        "measurement_count": len(names or []),
        "line_count": line_count,
        "total_period_qty": total_qty,
        "accepted_cumulative_qty": accepted_qty,
        "status_counts": status_counts,
    }


@frappe.whitelist()
def download_scoped_attachment(file_name):
    _require_evaluator()
    _no_store()
    user = frappe.session.user
    from construction.services import wp05_policy as policy

    if not file_name or not frappe.db.exists("File", file_name):
        ev.record_event(
            actor_user=user,
            event_type="Authorization",
            result="Deny",
            reason_code="record_unavailable",
            action="download_private_attachment",
            target_doctype="File",
            target_name=file_name,
        )
        _deny()
    file_doc = frappe.get_doc("File", file_name, ignore_permissions=True)

    # Duplicate file references (same file_url or content_hash) are withheld
    # unless EVERY parent reference is inside the same authorized mandate.
    if file_doc.get("is_private"):
        _dupes = frappe.get_all(
            "File",
            filters={"file_url": file_doc.get("file_url")},
            fields=["name", "attached_to_doctype", "attached_to_name", "attached_to_field"],
            ignore_permissions=True,
        )
        if len(_dupes or []) > 1:
            ev.record_event(
                actor_user=user,
                event_type="Authorization",
                result="Deny",
                reason_code="duplicate_file_reference_withheld",
                action="download_private_attachment",
                target_user=user,
                target_doctype="File",
                target_name=file_name,
                commit=True,
            )
            _deny()

    parent = None
    parent_doctype = file_doc.get("attached_to_doctype")
    parent_name = file_doc.get("attached_to_name")
    dims = {}
    if parent_doctype == "Progress Measurement" and parent_name:
        parent = _load_pm(parent_name)
        if not parent:
            _deny()
        dims = _pm_dims(parent)
    elif parent_doctype == "IPC Contract Certificate" and parent_name:
        if not frappe.db.exists(parent_doctype, parent_name):
            _deny()
        cert = frappe.get_doc(parent_doctype, parent_name, ignore_permissions=True)
        headers = set()
        if cert.get("lead_boq_header"):
            headers.add(cert.get("lead_boq_header"))
        for row in cert.get("members") or []:
            if row.get("boq_header"):
                headers.add(row.get("boq_header"))
        if not headers:
            _deny()
        # Whole-certificate requirement: every member header must match the
        # one covering mandate; mixed-scope attachment is withheld.
        parent = cert
        dims = ev.target_dims_from_values(cert, doctype="IPC Contract Certificate")
        if cert.get("project"):
            dims["project"] = cert.get("project")
        if len(headers) > 1:
            # Multi-member certificate: target each header under the same
            # mandate in the authorization check below via cert dims only if
            # one mandate covers all; otherwise deny.
            active = ev.active_mandates(user)
            covered = []
            for mandate in active:
                if all(
                    ev.mandate_covers_dims(
                        mandate,
                        ev.target_dims_from_values(
                            {
                                "name": h,
                                "boq_header": h,
                                "project": frappe.db.get_value("BOQ Header", h, "project")
                                or cert.get("project"),
                            },
                            doctype="BOQ Header",
                        ),
                    )
                    for h in headers
                ):
                    covered.append(mandate)
            if not covered:
                ev.record_event(
                    actor_user=user,
                    event_type="Authorization",
                    result="Deny",
                    reason_code="mixed_scope_certificate_withheld",
                    action="download_private_attachment",
                    target_user=user,
                    target_doctype="IPC Contract Certificate",
                    target_name=parent_name,
                )
                _deny()

    classification = policy.classify_attachment(
        parent_doctype, file_doc.get("attached_to_field"), file_doc.get("file_name")
    )
    if parent_doctype not in (None, "") and parent is None:
        # Any other attached pilot record is handled by the finance/other
        # projections; direct file download is denied by default.
        _deny()
    decision = ev.authorize(
        user,
        "download_private_attachment",
        dims,
        target_doctype="File",
        target_name=file_name,
    )
    if not decision["allowed"]:
        _deny()
    mandate = None
    for row in ev.active_mandates(user):
        if (row.get("mandate_id") or row.get("name")) == decision.get("mandate_id"):
            mandate = row
            break
    template = (mandate or {}).get("template_id")
    if not policy.file_action_allowed(template, classification, "download"):
        ev.record_event(
            actor_user=user,
            event_type="Authorization",
            result="Deny",
            reason_code="file_classification_denies_download",
            action="download_private_attachment",
            target_user=user,
            mandate_id=decision.get("mandate_id"),
            target_doctype="File",
            target_name=file_name,
            commit=True,
        )
        _deny()
    try:
        content = file_doc.get_content()
    except Exception:
        _deny()
    if isinstance(content, bytes):
        try:
            content = content.decode("utf-8")
        except UnicodeDecodeError:
            _deny()
    _no_store()
    return {"file_name": file_name, "classification": classification, "content": content}


def _mandate_doc_by_ref(mandate_id, for_update=False):
    name = frappe.db.get_value("Correlated Mandate", mandate_id, "name") or frappe.db.get_value(
        "Correlated Mandate", {"mandate_id": mandate_id}, "name"
    )
    if not name:
        _deny()
    return frappe.get_doc("Correlated Mandate", name, for_update=for_update)


def _admin_transition(mandate_id, event_type, action=None, reason_code=None, **values):
    _require_evaluator()
    _require_admin()
    doc = _mandate_doc_by_ref(mandate_id, for_update=True)
    target_user = doc.user
    for key, value in values.items():
        setattr(doc, key, value)
    doc.flags.construction_lifecycle_event = event_type
    doc.flags.construction_lifecycle_action = action or {
        "Revoke": "mandate_revoke",
        "Suspension": "mandate_suspend",
        "Expiry": "mandate_expire",
        "Renewal": "mandate_renew",
    }.get(event_type, event_type.lower())
    doc.flags.construction_lifecycle_reason = reason_code or event_type.lower()
    doc.save(ignore_permissions=True)
    # nosemgrep: frappe-manual-commit -- mandate state transition must commit durably before cache invalidation
    frappe.db.commit()
    ev.invalidate_user_caches(target_user)
    return {"mandate_id": doc.get("mandate_id") or mandate_id, "event_type": event_type}


@frappe.whitelist(methods=["POST"])
def revoke_mandate(mandate_id):
    return _admin_transition(mandate_id, "Revoke", state="Revoked")


@frappe.whitelist(methods=["POST"])
def suspend_mandate(mandate_id):
    return _admin_transition(mandate_id, "Suspension", state="Suspended")


@frappe.whitelist(methods=["POST"])
def expire_mandate(mandate_id):
    return _admin_transition(
        mandate_id,
        "Expiry",
        ends_at=_require_evaluator()._now(),
    )


@frappe.whitelist(methods=["POST"])
def restore_mandate(mandate_id, ends_at=None):
    values = {"state": "Active"}
    if ends_at:
        values["ends_at"] = ends_at
    return _admin_transition(mandate_id, "Renewal", **values)


_TRANSFER_CLONE_FIELDS = (
    "user",
    "template_id",
    "persona",
    "company",
    "project",
    "department",
    "package",
    "zone",
    "boq_header",
    "execution_node",
    "cost_center",
    "warehouse_scope",
    "account_scope",
    "supplier_scope",
    "dimensions_json",
    "currency",
    "monetary_limit",
    "starts_at",
    "ends_at",
    "policy_revision",
    "source",
    "requested_by",
    "approved_by",
)


def _record_transfer_stage(
    ev, actor, event_type, action, reason, old, replacement, correlation_id, target_user=None
):
    written = ev.record_event(
        actor_user=actor,
        event_type=event_type,
        result="Info",
        reason_code=reason,
        action=action,
        target_user=target_user or old.get("user"),
        mandate_id=old.get("mandate_id"),
        template_id=old.get("template_id"),
        target_doctype="Correlated Mandate",
        target_name=old.get("name"),
        correlation_id=correlation_id,
        commit=True,
    )
    if not written:
        raise RuntimeError("Ordered transfer audit event could not be persisted.")


def _assert_cache_purged(user):
    if not user:
        return
    try:
        cache = frappe.cache()
        if cache.hget("bootinfo", user):
            raise RuntimeError(f"bootinfo cache still present for {user}")
        for key in ("has_role:Page", "has_role:Report", "allowed_dashboards"):
            if cache.get_value(key, user=user, use_local_cache=False) is not None:
                raise RuntimeError(f"{key} cache still present for {user}")
        if cache.get_value(f"scope_hierarchy:{user}", use_local_cache=False) is not None:
            raise RuntimeError(f"scope hierarchy cache still present for {user}")
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(f"Cache purge verification failed for {user}: {exc}") from exc


@frappe.whitelist(methods=["POST"])
def transfer_mandate(mandate_id, replacement_mandate_id=None, **replacement_fields):
    """Ordered mandate transfer (BD-15).

    Required order: suspend previous mandate -> terminate active sessions ->
    purge bootinfo/DeskViews/Workspace/scope caches and verify purge -> then
    create/activate replacement rights.  Every stage is audited under one
    correlation id; any failure before activation leaves replacement inactive.
    """
    _require_evaluator()
    actor = _require_admin()
    correlation_id = uuid.uuid4().hex
    old = _mandate_doc_by_ref(mandate_id, for_update=True)
    if str(old.get("state") or "") != "Active":
        _deny()
    old_user = old.get("user")
    replacement = None
    fields = {}
    if replacement_mandate_id:
        replacement = _mandate_doc_by_ref(replacement_mandate_id, for_update=True)
        if replacement.name == old.name:
            _deny()
        if str(replacement.get("state") or "") == "Revoked":
            _deny()
        new_user = replacement.get("user")
    else:
        fields = {
            key: value
            for key, value in replacement_fields.items()
            if key in _TRANSFER_CLONE_FIELDS and key not in ("state",)
        }
        new_user = fields.get("user") or old_user

    # 0. If an existing replacement already held Active rights, suspend it
    #    first so no replacement rights overlap the previous mandate.
    if replacement is not None and str(replacement.get("state") or "") == "Active":
        replacement.state = "Suspended"
        replacement.flags.construction_ordered_transfer = True
        replacement.flags.construction_lifecycle_event = "Suspension"
        replacement.flags.construction_lifecycle_action = "transfer_suspend_replacement"
        replacement.flags.construction_lifecycle_reason = "ordered_transfer_suspend_replacement"
        replacement.flags.construction_transfer_correlation_id = correlation_id
        replacement.save(ignore_permissions=True)
        # nosemgrep: frappe-manual-commit -- BD-15 ordered transfer requires durable suspension before session/cache purge
        frappe.db.commit()

    # 1. Suspend the previous mandate and commit BEFORE any session purge or
    #    replacement activation.
    old.state = "Suspended"
    old.flags.construction_lifecycle_event = "Suspension"
    old.flags.construction_lifecycle_action = "transfer_suspend_previous"
    old.flags.construction_lifecycle_reason = "ordered_transfer_suspend_previous"
    old.flags.construction_transfer_correlation_id = correlation_id
    old.save(ignore_permissions=True)
    # nosemgrep: frappe-manual-commit -- BD-15 ordered transfer requires durable prior-mandate suspension before session termination
    frappe.db.commit()
    _record_transfer_stage(
        ev,
        actor,
        "Transfer",
        "transfer_suspend_previous_committed",
        "previous_mandate_suspended",
        old,
        replacement,
        correlation_id,
    )

    # 2. Terminate all active sessions for affected users and verify none remain.
    affected_users = []
    for user in (old_user, new_user):
        if user and user not in affected_users:
            affected_users.append(user)
    terminated = {}
    for user in affected_users:
        terminated[user] = ev.terminate_user_sessions(user, reason="Mandate Transfer")
    _record_transfer_stage(
        ev,
        actor,
        "Transfer",
        "transfer_sessions_terminated",
        f"terminated_{sum(terminated.values())}_sessions",
        old,
        replacement,
        correlation_id,
    )

    # 3. Purge and verify per-user bootinfo/DeskViews/Workspace caches before
    #    activating replacement rights.
    purged = {}
    for user in affected_users:
        purged[user] = ev.invalidate_user_caches(user)
        _assert_cache_purged(user)
    _record_transfer_stage(
        ev,
        actor,
        "Transfer",
        "transfer_caches_purged",
        f"purged_{sum(len(v) for v in purged.values())}_cache_actions",
        old,
        replacement,
        correlation_id,
    )

    # 4. Create replacement (if requested) suspended; grant audit is recorded
    #    by the controller.  It is not Active yet.
    if replacement is None:
        base = {field: old.get(field) for field in _TRANSFER_CLONE_FIELDS}
        base.update(fields)
        new_mandate_id = (
            replacement_fields.get("mandate_id")
            or f"{old.get('mandate_id') or old.name}-T-{correlation_id[:8]}"
        )
        base.update(
            {
                "doctype": "Correlated Mandate",
                "mandate_id": new_mandate_id,
                "state": "Suspended",
                "source": fields.get("source") or "ordered-transfer",
            }
        )
        replacement = frappe.get_doc(base)
        replacement.flags.construction_transfer_correlation_id = correlation_id
        replacement.flags.construction_lifecycle_event = "Grant"
        replacement.flags.construction_lifecycle_action = "transfer_create_replacement"
        replacement.flags.construction_lifecycle_reason = "ordered_transfer_replacement_created_suspended"
        replacement.insert(ignore_permissions=True)
        # nosemgrep: frappe-manual-commit -- BD-15 ordered transfer commits suspended replacement before activation stage
        frappe.db.commit()

    # 5. Activate replacement only after suspension, session termination and
    #    cache purge have completed and been verified.
    replacement = frappe.get_doc("Correlated Mandate", replacement.name, for_update=True)
    replacement.state = "Active"
    replacement.flags.construction_ordered_transfer = True
    replacement.flags.construction_lifecycle_event = "Transfer"
    replacement.flags.construction_lifecycle_action = "transfer_activate_replacement"
    replacement.flags.construction_lifecycle_reason = (
        "ordered_transfer_activated_after_suspend_terminate_purge"
    )
    replacement.flags.construction_transfer_correlation_id = correlation_id
    replacement.save(ignore_permissions=True)
    # nosemgrep: frappe-manual-commit -- BD-15 ordered transfer commits replacement activation before final transfer audit event
    frappe.db.commit()

    _record_transfer_stage(
        ev,
        actor,
        "Transfer",
        "transfer_complete",
        "ordered_transfer_complete",
        old,
        replacement,
        correlation_id,
        target_user=replacement.get("user"),
    )
    return {
        "mandate_id": old.get("mandate_id") or mandate_id,
        "old_state": old.get("state"),
        "replacement_mandate_id": replacement.get("mandate_id") or replacement.name,
        "replacement_state": replacement.get("state"),
        "sessions_terminated": sum(terminated.values()),
        "caches_purged": sum(len(v) for v in purged.values()),
        "correlation_id": correlation_id,
    }


@frappe.whitelist(methods=["POST"])
def bump_policy_revision(new_revision):
    _require_evaluator()
    actor = _require_admin()
    try:
        revision = int(new_revision)
    except (TypeError, ValueError):
        _deny()
    frappe.db.set_single_value("Correlated Mandate Policy", "policy_revision", revision)
    users = frappe.get_all("Correlated Mandate", pluck="user", ignore_permissions=True)
    for user in set(users or []):
        ev.invalidate_user_caches(user)
    ev.record_event(
        actor_user=actor,
        event_type="Info",
        result="Info",
        reason_code="policy_revision_bumped",
        action="bump_policy_revision",
    )
    return {"policy_revision": revision}


@frappe.whitelist()
def get_mandate_audit_events(mandate_id=None, limit=50):
    _require_evaluator()
    _require_admin()
    filters = {}
    if mandate_id:
        filters["mandate_id"] = mandate_id
    try:
        limit = max(1, min(int(limit or 50), 200))
    except (TypeError, ValueError):
        limit = 50
    return frappe.get_all(
        "Mandate Audit Event",
        filters=filters,
        fields=[
            "event_type",
            "event_time",
            "actor_user",
            "target_user",
            "mandate_id",
            "template_id",
            "action",
            "result",
            "reason_code",
            "target_doctype",
            "target_name",
            "policy_revision",
            "correlation_id",
        ],
        order_by="event_time desc, name desc",
        limit=limit,
    )
