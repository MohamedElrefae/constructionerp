"""WP03 correlated mandate store evaluator (first vertical slice).

One complete, effective-dated mandate must cover every required dimension of
an action. Dimensions are never combined across mandates, a missing required
dimension never means "all", expired/revoked/suspended mandates never
authorize, and a stale policy revision never authorizes. Native DocShare is
forbidden for pilot records and no template grants print, export, DocShare or
self-approval.

Sources (isolated synthetic testing only):
  * Action grants: WP02 role templates / expected matrix (v3).
  * Enforceable dimension modes: WP02 specialist pack BD-15 matrix
    (Req/Opt/Inapp). Where the earlier WP02 template modes required a
    dimension that BD-15 marks Opt (e.g. QS department), BD-15 governs; the
    stored mandate still carries the WP02 assignment value.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

try:  # frappe-free import keeps the pure core offline-testable
    import frappe
except Exception:  # pragma: no cover
    frappe = None

GENERIC_DENIAL_EN = "This record or action is unavailable."
GENERIC_DENIAL_AR = "هذا السجل أو الإجراء غير متاح."

DIMENSIONS = (
    "company",
    "project",
    "department",
    "package",
    "zone",
    "boq_header",
    "execution_node",
    "cost_center",
    "warehouse_purpose",
    "account_scope",
    "supplier_scope",
)

# BD-15 specialist dimension modes: Req / Opt / Inapp per template.
TEMPLATE_DIMENSION_MODES = {
    "site-engineer": {
        "company": "required",
        "project": "required",
        "department": "optional",
        "package": "optional",
        "zone": "required",
        "boq_header": "optional",
        "execution_node": "required",
        "cost_center": "inapplicable",
        "warehouse_purpose": "inapplicable",
        "account_scope": "inapplicable",
        "supplier_scope": "inapplicable",
    },
    "qs-reviewer": {
        "company": "required",
        "project": "required",
        "department": "optional",
        "package": "required",
        "zone": "optional",
        "boq_header": "required",
        "execution_node": "optional",
        "cost_center": "inapplicable",
        "warehouse_purpose": "inapplicable",
        "account_scope": "inapplicable",
        "supplier_scope": "inapplicable",
    },
    "qs-observer": {
        "company": "required",
        "project": "required",
        "department": "optional",
        "package": "required",
        "zone": "optional",
        "boq_header": "required",
        "execution_node": "optional",
        "cost_center": "inapplicable",
        "warehouse_purpose": "inapplicable",
        "account_scope": "inapplicable",
        "supplier_scope": "inapplicable",
    },
    "project-manager": {
        "company": "required",
        "project": "required",
        "department": "optional",
        "package": "inapplicable",
        "zone": "inapplicable",
        "boq_header": "optional",
        "execution_node": "inapplicable",
        "cost_center": "required",
        "warehouse_purpose": "inapplicable",
        "account_scope": "inapplicable",
        "supplier_scope": "inapplicable",
    },
    "contracts-manager": {
        "company": "required",
        "project": "required",
        "department": "inapplicable",
        "package": "inapplicable",
        "zone": "inapplicable",
        "boq_header": "required",
        "execution_node": "inapplicable",
        "cost_center": "optional",
        "warehouse_purpose": "inapplicable",
        "account_scope": "optional",
        "supplier_scope": "inapplicable",
    },
    "project-accountant-preparer": {
        "company": "required",
        "project": "required",
        "department": "inapplicable",
        "package": "inapplicable",
        "zone": "inapplicable",
        "boq_header": "optional",
        "execution_node": "inapplicable",
        "cost_center": "optional",
        "warehouse_purpose": "inapplicable",
        "account_scope": "required",
        "supplier_scope": "optional",
    },
    "finance-checker": {
        "company": "required",
        "project": "required",
        "department": "inapplicable",
        "package": "inapplicable",
        "zone": "inapplicable",
        "boq_header": "optional",
        "execution_node": "inapplicable",
        "cost_center": "optional",
        "warehouse_purpose": "inapplicable",
        "account_scope": "required",
        "supplier_scope": "optional",
    },
    "purchase-officer-preparer": {
        "company": "required",
        "project": "required",
        "department": "inapplicable",
        "package": "inapplicable",
        "zone": "inapplicable",
        "boq_header": "optional",
        "execution_node": "inapplicable",
        "cost_center": "inapplicable",
        "warehouse_purpose": "inapplicable",
        "account_scope": "inapplicable",
        "supplier_scope": "required",
    },
    "storekeeper": {
        "company": "required",
        "project": "required",
        "department": "inapplicable",
        "package": "inapplicable",
        "zone": "optional",
        "boq_header": "inapplicable",
        "execution_node": "inapplicable",
        "cost_center": "inapplicable",
        "warehouse_purpose": "required",
        "account_scope": "inapplicable",
        "supplier_scope": "inapplicable",
    },
    "owner-gm-oversight": {
        "company": "required",
        "project": "required",
        "department": "inapplicable",
        "package": "inapplicable",
        "zone": "inapplicable",
        "boq_header": "inapplicable",
        "execution_node": "inapplicable",
        "cost_center": "inapplicable",
        "warehouse_purpose": "inapplicable",
        "account_scope": "inapplicable",
        "supplier_scope": "inapplicable",
    },
}

# WP02 v3 template grants. "projection" delivery is a server projection only
# (no native detail/write). No template grants print_document, export_data,
# share_record_via_docshare or approve_own_work.
TEMPLATE_ACTION_GRANTS = {
    "site-engineer": {
        "allow": ["view_operational_detail", "create_or_edit_field_record"],
        "conditional": [],
        "projection": [],
    },
    "qs-reviewer": {
        "allow": ["view_operational_detail"],
        "conditional": ["review_measurement", "download_private_attachment"],
        "projection": ["view_certified_summary_projection"],
    },
    "qs-observer": {
        "allow": [],
        "conditional": [],
        "projection": [
            "view_operational_detail",
            "view_certified_summary_projection",
            "download_private_attachment",
        ],
    },
    "project-manager": {
        "allow": ["view_operational_detail"],
        "conditional": [
            "decide_material_request",
            "approve_purchase_order",
            "view_certified_summary_projection",
            "download_private_attachment",
        ],
        "projection": [],
    },
    "contracts-manager": {
        "allow": ["view_operational_detail", "view_commercial_rates_costs"],
        "conditional": ["certify_ipc_whole_certificate", "download_private_attachment"],
        "projection": [],
    },
    "project-accountant-preparer": {
        "allow": ["view_certified_summary_projection"],
        "conditional": ["prepare_invoice_or_journal_draft", "download_private_attachment"],
        "projection": ["view_operational_detail"],
    },
    "finance-checker": {
        "allow": ["view_certified_summary_projection", "view_commercial_rates_costs"],
        "conditional": ["verify_and_post_invoice_or_journal", "download_private_attachment"],
        "projection": ["view_operational_detail"],
    },
    "purchase-officer-preparer": {
        "allow": ["view_operational_detail"],
        "conditional": ["prepare_purchase_order", "download_private_attachment"],
        "projection": [],
    },
    "storekeeper": {
        "allow": [],
        "conditional": ["receive_goods_accepted", "record_rejected_to_quarantine"],
        "projection": ["view_operational_detail"],
    },
    "owner-gm-oversight": {
        "allow": [],
        "conditional": [],
        "projection": ["view_certified_summary_projection"],
    },
}

# Actions whose conditional grant is capped by the mandate monetary limit.
CEILING_ACTIONS = {
    "decide_material_request",
    "approve_purchase_order",
    "prepare_purchase_order",
    "certify_ipc_whole_certificate",
    "prepare_invoice_or_journal_draft",
    "verify_and_post_invoice_or_journal",
}

MANDATE_FIELDS = [
    "name",
    "mandate_id",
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
    "state",
    "policy_revision",
    "source",
]


def _parse_json_list(value):
    if value in (None, ""):
        return []
    if isinstance(value, list):
        return value
    try:
        parsed = json.loads(value)
    except Exception:
        return [value]
    return parsed if isinstance(parsed, list) else [parsed]


def _parse_modes(mandate):
    raw = mandate.get("dimensions_json") if isinstance(mandate, dict) else None
    if raw:
        try:
            parsed = json.loads(raw) if isinstance(raw, str) else raw
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {}


def mandate_dim_mode(mandate, dim):
    modes = _parse_modes(mandate)
    if dim in modes:
        return modes[dim]
    template_modes = TEMPLATE_DIMENSION_MODES.get(mandate.get("template_id") or "", {})
    return template_modes.get(dim, "inapplicable")


def mandate_dim_value(mandate, dim):
    """Stored mandate value(s) for a dimension. Lists for scoped collections."""
    if dim == "warehouse_purpose":
        bindings = _parse_json_list(mandate.get("warehouse_scope"))
        warehouses = [b.get("warehouse") for b in bindings if isinstance(b, dict) and b.get("warehouse")]
        purposes = [b.get("purpose") for b in bindings if isinstance(b, dict) and b.get("purpose")]
        value = mandate.get("warehouse_purpose") or purposes
        return {"warehouses": warehouses, "purposes": value}
    if dim in ("account_scope", "supplier_scope"):
        return _parse_json_list(mandate.get(dim))
    return mandate.get(dim)


def _value_matches(mandate_value, target_value):
    """Match one mandate dimension value against a target value or set.

    Collection dimensions (account/supplier/warehouse) may arrive as a list
    of authoritative target aliases (e.g. all accounts on a Journal Entry).
    Every target alias must be inside the mandate's explicit allowed list;
    a scalar mandate value never matches a multi-value target unless all
    target values are identical to it.
    """
    if isinstance(mandate_value, list):
        if isinstance(target_value, list | tuple | set):
            return bool(target_value) and all(value in mandate_value for value in target_value)
        return target_value in mandate_value
    if isinstance(target_value, list | tuple | set):
        return bool(target_value) and all(str(mandate_value) == str(value) for value in target_value)
    return str(mandate_value) == str(target_value)


def mandate_covers_dims(mandate, target_dims, *, require_present_required=True):
    """True when ONE mandate covers every required target dimension.

    BD-15 (strict): for each dimension the mandate's template marks
    ``required``, the mandate value must be present (blank never means
    "all") AND the target value must be present in ``target_dims`` and
    match the mandate value. ``target_dims`` must be resolved by the
    caller from the trusted record or its trusted parent (see
    ``target_dims_from_values``); a required dimension that neither the
    record nor any trusted parent carries is missing and denies.
    Callers that only check a supplied boundary combination (not a
    record authorization) pass ``require_present_required=False``.

    Optional dims: equal when both supplied. Inapplicable dims never
    constrain.
    """
    for dim in DIMENSIONS:
        mode = mandate_dim_mode(mandate, dim)
        if mode == "inapplicable":
            continue
        m_value = mandate_dim_value(mandate, dim)
        t_value = (target_dims or {}).get(dim)
        if dim == "warehouse_purpose":
            bindings = [b for b in _parse_json_list(mandate.get("warehouse_scope")) if isinstance(b, dict)]
            warehouses = m_value.get("warehouses") or []
            purposes = m_value.get("purposes") or []
            t_wh = (target_dims or {}).get("warehouse")
            t_purpose = t_value
            if mode == "required":
                if not warehouses and not purposes and not bindings:
                    return False
                if require_present_required and (t_wh in (None, "") or t_purpose in (None, "")):
                    return False
                if t_wh not in (None, "") and warehouses and t_wh not in warehouses:
                    return False
                # When explicit warehouse/purpose bindings are stored they are
                # paired: an accepted warehouse cannot be crossed with the
                # quarantine purpose (and vice versa).
                if t_wh not in (None, "") and bindings:
                    bound = next((b for b in bindings if b.get("warehouse") == t_wh), None)
                    if bound is None:
                        return False
                    if require_present_required and t_purpose not in (None, ""):
                        if str(bound.get("purpose")) != str(t_purpose):
                            return False
                elif t_purpose not in (None, "") and purposes and t_purpose not in purposes:
                    return False
            else:  # optional
                if t_wh is not None and t_wh != "" and warehouses and t_wh not in warehouses:
                    return False
                if t_wh not in (None, "") and bindings and t_purpose not in (None, ""):
                    bound = next((b for b in bindings if b.get("warehouse") == t_wh), None)
                    if bound is not None and str(bound.get("purpose")) != str(t_purpose):
                        return False
                if t_purpose is not None and t_purpose != "" and purposes and t_purpose not in purposes:
                    return False
            continue
        if mode == "required":
            if m_value in (None, "", []):
                return False
            if t_value in (None, "", []):
                if require_present_required:
                    return False
                continue
            if not _value_matches(m_value, t_value):
                return False
        elif mode == "optional":
            if m_value not in (None, "", []) and t_value not in (None, ""):
                if not _value_matches(m_value, t_value):
                    return False
    return True


def utc_now():
    """Current UTC datetime as naive UTC (Frappe stores naive UTC datetimes)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_utc(value):
    """Normalize a datetime/ISO string to naive UTC; None when unreadable."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            try:
                parsed = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _is_active(mandate, now, current_policy_revision):
    if (mandate.get("state") or "") != "Active":
        return False
    try:
        if int(mandate.get("policy_revision") or 0) != int(current_policy_revision or 0):
            return False
    except (TypeError, ValueError):
        return False
    now_dt = _parse_utc(now)
    if now_dt is None:
        return False
    starts_at, ends_at = mandate.get("starts_at"), mandate.get("ends_at")
    if starts_at is not None:
        start_dt = _parse_utc(starts_at)
        if start_dt is None or now_dt < start_dt:
            return False
    if ends_at is not None:
        end_dt = _parse_utc(ends_at)
        if end_dt is None or not (now_dt < end_dt):
            return False
    return True


def evaluate_against(
    mandates,
    *,
    user,
    action,
    target_dims,
    context=None,
    current_policy_revision,
    now,
    user_enabled=True,
    privileged=False,
):
    """Pure authorization core. Returns a decision dict; never raises."""
    context = context or {}
    base = {
        "allowed": False,
        "delivery": "deny",
        "reason_code": "denied",
        "mandate_id": None,
        "template_id": None,
    }
    if privileged:
        return {**base, "allowed": True, "delivery": "allow", "reason_code": "privileged_bypass"}
    if not user or user == "Guest":
        return {**base, "reason_code": "guest"}
    if not user_enabled:
        return {**base, "reason_code": "user_disabled"}
    if not mandates:
        return {**base, "reason_code": "no_mandate"}
    candidates = [m for m in mandates if _is_active(m, now, current_policy_revision)]
    if not candidates:
        # Distinguish expiry for the audit trail (external reply stays generic).
        def _expired(m):
            ends = m.get("ends_at")
            if ends is None:
                return False
            return (str(now) >= str(ends)) if isinstance(ends, str) else (now >= ends)

        reason = "mandate_expired" if any(_expired(m) for m in mandates) else "no_active_mandate"
        if any((m.get("state") or "") == "Revoked" for m in mandates):
            reason = "mandate_revoked"
        return {**base, "reason_code": reason}

    saw_template_grant = False
    for mandate in candidates:
        template_id = mandate.get("template_id") or ""
        grants = TEMPLATE_ACTION_GRANTS.get(template_id)
        if not grants:
            continue
        if action in grants["allow"]:
            delivery = "allow"
        elif action in grants.get("conditional", []):
            delivery = "allow"
        elif action in grants.get("projection", []):
            delivery = "projection"
        else:
            continue
        saw_template_grant = True
        if not mandate_covers_dims(mandate, target_dims or {}):
            continue
        # Segregation of duties supplied by the caller (server-side facts).
        if (
            context.get("actor_is_preparer")
            or context.get("actor_is_maker")
            or context.get("actor_is_submitter")
        ):
            if action in (
                "review_measurement",
                "certify_ipc_whole_certificate",
                "verify_and_post_invoice_or_journal",
                "decide_material_request",
                "approve_purchase_order",
                "approve_own_work",
            ):
                continue
        if action == "certify_ipc_whole_certificate" and not context.get("whole_certificate"):
            continue
        if action in CEILING_ACTIONS:
            amount = context.get("amount")
            currency = context.get("currency")
            limit_raw = mandate.get("monetary_limit")
            if limit_raw in (None, ""):
                continue
            try:
                limit = Decimal(str(limit_raw))
            except (InvalidOperation, ValueError):
                continue
            if currency and mandate.get("currency") and str(currency) != str(mandate.get("currency")):
                continue
            if amount is not None:
                try:
                    if Decimal(str(amount)) > limit:
                        continue
                except (InvalidOperation, ValueError):
                    continue
            elif limit <= 0:
                continue
        return {
            **base,
            "allowed": True,
            "delivery": delivery,
            "reason_code": "mandate_covers_action_and_scope",
            "mandate_id": mandate.get("mandate_id") or mandate.get("name"),
            "template_id": template_id,
        }
    reason = "template_does_not_grant_action" if not saw_template_grant else "dimension_mismatch"
    return {**base, "reason_code": reason}


# ─── DB-backed wrappers ────────────────────────────────────────────────────


def _request_cache():
    try:
        cache = getattr(frappe.local, "_construction_mandate_cache", None)
        if cache is None:
            cache = frappe.local._construction_mandate_cache = {}
        return cache
    except Exception:
        return {}


def current_policy_revision():
    """Current policy revision from the Correlated Mandate Policy single.

    Fail-closed: any read failure returns None, which no mandate matches.
    """
    try:
        # NB: Single DocTypes store values in tabSingles; there is no
        # ``tabCorrelated Mandate Policy`` table to probe.
        enabled = frappe.db.get_single_value("Correlated Mandate Policy", "enabled")
        if enabled is not None and not int(enabled or 0):
            return None
        value = frappe.db.get_single_value("Correlated Mandate Policy", "policy_revision")
        return int(value) if value is not None else None
    except Exception:
        return None


def load_mandates(user):
    cache = _request_cache()
    if user in cache:
        return cache[user]
    try:
        rows = frappe.get_all(
            "Correlated Mandate",
            filters={"user": user},
            fields=MANDATE_FIELDS,
            ignore_permissions=True,
            limit_page_length=0,
        )
        mandates = [dict(r) for r in (rows or [])]
    except Exception:
        mandates = None  # sentinel: load failure must fail closed upstream
    cache[user] = mandates
    return mandates


def mandate_user_probe(user):
    """Probe mandate-user status without ever guessing on failure.

    Returns True/False when the evaluator could positively determine the
    answer, or None when the evaluator is unavailable (module/DB/role
    lookup failure). Security paths must treat None as fail-closed for
    protected records, never as "not a mandate user".
    """
    if not user or user in ("Guest", "Administrator"):
        return False
    if not frappe:
        return None
    try:
        if "System Manager" in frappe.get_roles(user):
            return False
    except Exception:
        return None
    cache = _request_cache()
    key = ("is_mandate_user", user)
    if key in cache:
        return cache[key]
    try:
        result = bool(frappe.db.exists("Correlated Mandate", {"user": user}))
    except Exception:
        return None
    cache[key] = result
    return result


def is_mandate_user(user):
    """Boolean convenience wrapper (True only on a positive probe).

    Retained for non-security display helpers; protected list/detail and
    write paths must use ``mandate_user_probe`` so an unavailable
    evaluator never reads as "not a mandate user".
    """
    return mandate_user_probe(user) is True


def _now():
    """Mandate/audit clock is server UTC, independent of site timezone."""
    return utc_now()


def evaluate(user, action, target_dims, context=None):
    """DB-backed decision for one request. Load failure denies."""
    try:
        privileged = bool(
            user == "Administrator"
            or (user and frappe is not None and "System Manager" in frappe.get_roles(user))
        )
    except Exception:
        privileged = bool(user == "Administrator")
    if privileged:
        return evaluate_against(
            [],
            user=user,
            action=action,
            target_dims=target_dims,
            context=context,
            current_policy_revision=None,
            now=None,
            privileged=True,
        )
    try:
        enabled = bool(frappe.db.get_value("User", user, "enabled")) if user else False
    except Exception:
        enabled = False
    mandates = load_mandates(user)
    if mandates is None:
        return {
            "allowed": False,
            "delivery": "deny",
            "reason_code": "mandate_load_failed",
            "mandate_id": None,
            "template_id": None,
        }
    return evaluate_against(
        mandates,
        user=user,
        action=action,
        target_dims=target_dims,
        context=context,
        current_policy_revision=current_policy_revision(),
        now=_now(),
        user_enabled=enabled,
    )


def active_mandates(user):
    mandates = load_mandates(user)
    if not mandates:
        return []
    revision = current_policy_revision()
    now = _now()
    return [m for m in mandates if _is_active(m, now, revision)]


def mandate_dimension_values(user):
    """Union of active-mandate values per scope dimension (never role-wide)."""
    values = {"company": set(), "project": set(), "department": set(), "cost_center": set()}
    for mandate in active_mandates(user):
        for dim in values:
            if mandate_dim_mode(mandate, dim) == "inapplicable":
                continue
            value = mandate.get(dim)
            if value:
                values[dim].add(value)
    return values


def mandate_covers_scope(user, company=None, project=None, department=None, cost_center=None):
    """One active mandate must cover the whole chosen scope combination."""
    target = {}
    for dim, value in (
        ("company", company),
        ("project", project),
        ("department", department),
        ("cost_center", cost_center),
    ):
        if value:
            # A dimension the covering mandate marks inapplicable cannot be
            # satisfied by that mandate; enforced per-mandate below.
            target[dim] = value
    for mandate in active_mandates(user):
        ok = True
        for dim, value in target.items():
            mode = mandate_dim_mode(mandate, dim)
            if mode == "inapplicable":
                ok = False
                break
            m_value = mandate.get(dim)
            if mode == "required" and not m_value:
                ok = False
                break
            if m_value and str(m_value) != str(value):
                ok = False
                break
        if ok:
            return True
    return False


_NAME_CARRIER_DIMS = {
    "Company": "company",
    "Project": "project",
    "Department": "department",
    "Cost Center": "cost_center",
    "BOQ Header": "boq_header",
}


def _parent_value(doctype, name, field):
    """Trusted parent field value, or None when unavailable/unreadable."""
    if not doctype or not name or not frappe:
        return None
    try:
        if not frappe.db.has_column(doctype, field):
            return None
        return frappe.db.get_value(doctype, name, field)
    except Exception:
        return None


def target_dims_from_values(doc_like, doctype=None):
    """Authoritative target dimensions from a trusted record or parent.

    Resolution order: the record itself, then its trusted parents
    (BOQ Header for boq/package/zone/node/department/cost-center fields
    it actually carries, Project for company/cost-center it carries).
    A dimension no trusted source carries stays absent, so strict
    required-dimension checks deny instead of guessing.
    """

    def _get(field):
        if doc_like is None:
            return None
        if hasattr(doc_like, "get"):
            try:
                return doc_like.get(field)
            except Exception:
                pass
        return getattr(doc_like, field, None)

    dims = {}
    for dim in (
        "company",
        "project",
        "department",
        "boq_header",
        "cost_center",
        "package",
        "zone",
        "execution_node",
        "warehouse_purpose",
        "account_scope",
        "supplier_scope",
        "warehouse",
        "to_warehouse",
        "from_warehouse",
        "set_warehouse",
    ):
        value = _get(dim)
        if value not in (None, ""):
            if dim in ("account_scope", "supplier_scope") and isinstance(value, str):
                value = _parse_json_list(value) if value.strip().startswith("[") else value
            if dim in ("to_warehouse", "from_warehouse", "set_warehouse"):
                dims["warehouse"] = value
            else:
                dims[dim] = value
    carrier = _NAME_CARRIER_DIMS.get(doctype or "")
    if carrier and not dims.get(carrier):
        name = _get("name")
        if name:
            dims[carrier] = name
    # BOQ Item -> its header (trusted parent link on the record itself).
    if not dims.get("boq_header") and _get("boq_item"):
        value = _parent_value("BOQ Item", _get("boq_item"), "boq_header")
        if value:
            dims["boq_header"] = value
    if not dims.get("boq_header") and _get("boq_structure"):
        value = _parent_value("BOQ Structure", _get("boq_structure"), "boq_header")
        if value:
            dims["boq_header"] = value
    # IPC/contract records carry their BOQ parent as lead_boq_header or
    # member rows; resolve the trusted BOQ Header before parent expansion.
    if not dims.get("boq_header") and _get("lead_boq_header"):
        dims["boq_header"] = _get("lead_boq_header")
    if doctype in ("IPC Contract Certificate", "IPC Calculation", "IPC Adjustment"):
        member_headers = set()
        if _get("boq_header"):
            member_headers.add(_get("boq_header"))
        if _get("lead_boq_header"):
            member_headers.add(_get("lead_boq_header"))
        for row in _get("members") or []:
            hdr = row.get("boq_header") if hasattr(row, "get") else getattr(row, "boq_header", None)
            if hdr:
                member_headers.add(hdr)
        if member_headers and not dims.get("boq_header"):
            dims["boq_header"] = sorted(member_headers)[0]
    # BOQ Header parent: project plus permanent trusted BD-15 dimension
    # columns (package/zone/execution_node/department/cost_center/account/
    # supplier scope).  The fields are provisioned idempotently by
    # construction.setup.phase1_dimensions and read only when present.
    if dims.get("boq_header"):
        for field in (
            "project",
            "package",
            "zone",
            "execution_node",
            "department",
            "cost_center",
            "account_scope",
            "supplier_scope",
        ):
            if dims.get(field) in (None, ""):
                value = _parent_value("BOQ Header", dims["boq_header"], field)
                if value not in (None, ""):
                    if field in ("account_scope", "supplier_scope") and isinstance(value, str):
                        value = _parse_json_list(value) if value.strip().startswith("[") else value
                    dims[field] = value
    # Project parent: company (and cost center/department where Project carries them).
    if dims.get("project"):
        for field in ("company", "cost_center", "department"):
            if dims.get(field) in (None, ""):
                value = _parent_value("Project", dims["project"], field)
                if value not in (None, ""):
                    dims[field] = value
    # Measurement lines: a single distinct execution node is trusted; a
    # trusted BOQ Header execution node above wins.  Several distinct node
    # values on lines are represented as a list so one scalar mandate value
    # cannot match them (strict no-combining / whole-record rule).
    if not dims.get("execution_node"):
        try:
            lines = _get("lines") or []
            nodes = {
                (row.get("execution_node") if hasattr(row, "get") else getattr(row, "execution_node", None))
                for row in lines
            }
            nodes.discard(None)
            nodes.discard("")
            if len(nodes) == 1:
                dims["execution_node"] = next(iter(nodes))
            elif len(nodes) > 1:
                dims["execution_node"] = sorted(nodes)
        except Exception:
            pass
    # Child-row transaction lines (Journal Entry accounts, invoice items):
    # resolve trusted project/BOQ/cost-center/account-scope values only when
    # every row agrees or every account alias is explicitly authorized.  A
    # mixed-project journal cannot be covered by one scalar-project mandate.
    try:
        rows = None
        for child_field in ("accounts", "items"):
            candidate = _get(child_field)
            if candidate:
                rows = candidate
                break
        if rows:
            for field in ("project", "boq_header", "cost_center", "department"):
                values = {
                    (row.get(field) if hasattr(row, "get") else getattr(row, field, None)) for row in rows
                }
                values = {v for v in values if v not in (None, "")}
                if len(values) == 1:
                    dims.setdefault(field, next(iter(values)))
                elif len(values) > 1 and field not in dims:
                    dims[field] = sorted(values)
            account_aliases = set()
            account_fields = set()
            for row in rows:
                account = row.get("account") if hasattr(row, "get") else getattr(row, "account", None)
                if not account:
                    continue
                alias = _parent_value("Account", account, "account_name") or account
                if alias:
                    account_aliases.add(str(alias))
                    account_fields.add(str(alias))
            if account_aliases and not dims.get("account_scope"):
                dims["account_scope"] = sorted(account_aliases)
    except Exception:
        pass
    # Direct account/supplier reference resolution (e.g. held-fund pool,
    # payment entry) uses the authoritative Account.account_name alias.
    if not dims.get("account_scope"):
        for candidate_field in ("accounts",):
            pass
        for field in ("receivable_account", "paid_from", "paid_to", "debit_to", "bank_account"):
            account = _get(field)
            if account:
                alias = _parent_value("Account", account, "account_name") or account
                if alias:
                    dims.setdefault("account_scope", [])
                    values = dims["account_scope"]
                    if not isinstance(values, list):
                        values = [values]
                    if str(alias) not in [str(v) for v in values]:
                        values.append(str(alias))
                    dims["account_scope"] = values
        if (
            dims.get("account_scope")
            and isinstance(dims["account_scope"], list)
            and len(dims["account_scope"]) == 1
        ):
            dims["account_scope"] = dims["account_scope"][0]
    # Supplier scope from the record's authoritative Supplier link.
    if not dims.get("supplier_scope") and _get("supplier"):
        supplier = _get("supplier")
        value = _parent_value("Supplier", supplier, "supplier_name") or supplier
        if value:
            dims["supplier_scope"] = value
    # Warehouse purpose inferred from authoritative Warehouse flag only when
    # the record carries a warehouse but no explicit purpose column.
    if dims.get("warehouse") and not dims.get("warehouse_purpose"):
        try:
            rejected = _parent_value("Warehouse", dims["warehouse"], "is_rejected_warehouse")
            dims["warehouse_purpose"] = "QuarantineCustodyOnly" if int(rejected or 0) else "Accepted"
        except Exception:
            pass
    return dims


def _audit_name():
    for _ in range(5):
        name = uuid.uuid4().hex[:10]
        try:
            if not frappe.db.exists("Mandate Audit Event", name):
                return name
        except Exception:
            return name
    return uuid.uuid4().hex[:10]


def _insert_audit_on_separate_connection(values):
    """Insert+commit the audit row on its OWN DB connection.

    ``frappe.db.commit()`` commits the caller's whole transaction, which
    would also persist any unrelated pending business write in that
    transaction. A separate connection commits only the audit row; the
    caller's transaction stays pending (and may still roll back).
    Returns True only when the row is committed.
    """
    get_conn = getattr(frappe.db, "get_connection", None) or getattr(frappe.db, "create_connection", None)
    if not callable(get_conn):
        return False
    conn = get_conn()
    try:
        columns = (
            "name",
            "owner",
            "creation",
            "modified",
            "modified_by",
            "docstatus",
            "idx",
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
        )
        sql = "INSERT INTO `tabMandate Audit Event` ({}) VALUES ({})".format(
            ", ".join(f"`{c}`" for c in columns),
            ", ".join("%s" for _ in columns),
        )
        cursor = conn.cursor()
        try:
            cursor.execute(sql, [values.get(c) for c in columns])
            conn.commit()
        finally:
            cursor.close()
        return True
    finally:
        conn.close()


def record_event(
    *,
    actor_user,
    event_type,
    result,
    reason_code=None,
    action=None,
    target_user=None,
    mandate_id=None,
    template_id=None,
    target_doctype=None,
    target_name=None,
    correlation_id=None,
    commit=True,
):
    """Append one restricted audit-history row. Returns True when written.

    With ``commit=True`` the row is inserted and committed on a separate
    DB connection (see ``_insert_audit_on_separate_connection``), so the
    audit commit can never persist unrelated pending business writes in
    the caller's transaction, and the row survives the caller's later
    rollback (GET/denied requests) as BD-16 requires. If a separate
    connection is unavailable this returns False (fail closed upstream)
    rather than committing the caller's transaction. With
    ``commit=False`` the row is inserted in the caller's transaction
    (best-effort print/export attempts) and shares its fate.
    """
    try:
        now = _now()
        values = {
            "event_type": event_type,
            "event_time": now,
            "actor_user": actor_user if actor_user != "Guest" else None,
            "target_user": target_user,
            "mandate_id": mandate_id,
            "template_id": template_id,
            "action": action,
            "result": result,
            "reason_code": reason_code,
            "target_doctype": target_doctype,
            "target_name": (str(target_name)[:140] if target_name else None),
            "policy_revision": current_policy_revision(),
            "correlation_id": correlation_id or uuid.uuid4().hex,
        }
        if commit:
            owner = frappe.session.user if hasattr(frappe, "session") else None
            values.update(
                {
                    "name": _audit_name(),
                    "owner": owner or actor_user or "Administrator",
                    "creation": now,
                    "modified": now,
                    "modified_by": owner or actor_user or "Administrator",
                    "docstatus": 0,
                    "idx": 0,
                }
            )
            return _insert_audit_on_separate_connection(values)
        doc = frappe.get_doc({"doctype": "Mandate Audit Event", **values})
        doc.insert(ignore_permissions=True, ignore_mandatory=True)
        return True
    except Exception:
        try:
            frappe.logger("mandate_evaluator").error("Mandate audit insert failed")
        except Exception:
            pass
        return False


def authorize(user, action, target_dims, context=None, *, target_doctype=None, target_name=None, audit=True):
    """Evaluate and (by default) audit one explicit authorization decision."""
    decision = evaluate(user, action, target_dims, context)
    correlation_id = uuid.uuid4().hex
    decision["correlation_id"] = correlation_id
    if audit:
        written = record_event(
            actor_user=user,
            event_type="Authorization",
            result="Allow" if decision["allowed"] else "Deny",
            reason_code=decision["reason_code"],
            action=action,
            target_user=user,
            mandate_id=decision.get("mandate_id"),
            template_id=decision.get("template_id"),
            target_doctype=target_doctype,
            target_name=target_name,
            correlation_id=correlation_id,
        )
        if not written:
            # Fail closed: an unauditable allow is not an allow.
            decision = {**decision, "allowed": False, "delivery": "deny", "reason_code": "audit_unavailable"}
    return decision


def terminate_user_sessions(user, reason="Mandate Transfer"):
    """Delete every active Frappe session for ``user`` and verify none remain.

    Raises on failure so an ordered transfer cannot activate replacement
    rights while a previous session is still live.
    """
    if not user:
        return 0
    try:
        from frappe import sessions as session_utils
    except Exception as exc:  # pragma: no cover - runtime failure path
        raise RuntimeError(f"Session subsystem unavailable: {exc}") from exc
    rows = []
    try:
        rows = frappe.db.sql("SELECT `sid` FROM `tabSessions` WHERE `user`=%s", (user,)) or []
    except Exception as exc:
        raise RuntimeError(f"Could not read active sessions for {user}: {exc}") from exc
    sid_hashes = []
    for row in rows:
        if isinstance(row, dict):
            sid_hashes.append(row.get("sid"))
        elif isinstance(row, list | tuple):
            sid_hashes.append(row[0] if row else None)
        else:
            sid_hashes.append(row)
    sid_hashes = [sid for sid in sid_hashes if sid]
    for sid_hash in sid_hashes:
        session_utils.delete_session(sid_hash=sid_hash, user=user, reason=reason)
    remaining = frappe.db.sql("SELECT COUNT(*) FROM `tabSessions` WHERE `user`=%s", (user,))
    remaining_count = 0
    if remaining:
        first = remaining[0]
        remaining_count = int(first[0] if isinstance(first, list | tuple) else first)
    if remaining_count:
        raise RuntimeError(
            f"Session termination incomplete for {user}: {remaining_count} active session(s) remain"
        )
    try:
        frappe.cache().hdel("session", sid_hashes)
    except Exception:
        pass
    return len(sid_hashes)


def invalidate_user_caches(user):
    """Purge mandate, bootinfo, DeskViews and Workspace per-user caches.

    Returns the list of purge actions performed so ordered transfer evidence
    can demonstrate that the cache purge completed before replacement rights.
    """
    purged = []
    if not user:
        return purged

    def _mark(label):
        purged.append(label)

    cache = None
    try:
        cache = frappe.cache()
    except Exception:
        cache = None
    if cache is not None:
        for key in (f"scope_hierarchy:{user}",):
            try:
                cache.delete_value(key)
                _mark(key)
            except Exception:
                pass
        try:
            cache.delete_keys("scope_hierarchy:xuser:")
            _mark("scope_hierarchy:xuser")
        except Exception:
            pass
        try:
            cache.hdel("bootinfo", user)
            _mark(f"bootinfo:{user}")
        except Exception:
            pass
        for key in (
            "has_role:Page",
            "has_role:Report",
            "allowed_dashboards",
            "allowed_pages",
            "allowed_reports",
            "user_recent",
        ):
            try:
                cache.delete_value(key, user=user)
                _mark(f"user:{user}:{key}")
            except Exception:
                pass
        try:
            cache.delete_keys(f"user:{user}")
            _mark(f"user:{user}:*")
        except Exception:
            pass
    try:
        frappe.clear_cache(user=user)
        _mark(f"clear_cache:{user}")
    except Exception:
        pass
    try:
        cache = cache or frappe.cache()
        cache.hdel("bootinfo", user)
    except Exception:
        pass
    try:
        local_cache = getattr(getattr(frappe, "local", None), "cache", None)
        if isinstance(local_cache, dict):
            marker = f"user:{user}".encode()
            for key in list(local_cache.keys()):
                try:
                    if marker in (key if isinstance(key, bytes) else str(key).encode()):
                        local_cache.pop(key, None)
                except Exception:
                    pass
    except Exception:
        pass
    _request_cache().pop(user, None)
    _request_cache().pop(("is_mandate_user", user), None)
    return purged
