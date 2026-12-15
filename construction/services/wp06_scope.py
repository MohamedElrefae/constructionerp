"""WP06 scoped delivery guards and deterministic field filtering helpers.

WP06 sits on top of the correlated mandate evaluator (WP03) and the restricted
projection policy (WP05).  It closes pre-aggregation rake/field leaks in custom
report, BOQ, export and link-search endpoints without weakening the native
WP05 restrictions or the mandate policy itself.

The helpers are deliberately fail-closed:
  * ``mandate_probe(user)`` returns False only when the user is positively not
    a mandate user (Administrator, System Manager or no Correlated Mandate row);
  * True means a mandate user and every restricted output/rate path still needs
    an explicit single-mandate decision;
  * None (evaluator/database failure) denies protected output instead of
    widening it.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import frappe
from frappe import _

from construction.services import wp05_policy as policy

_FALLBACK = {"loaded": False, "module": None}

# Fields that carry commercial rates, cost, margin or BOQ financial totals.
# They are removed from custom BOQ/API payloads unless the covering mandate's
# role template explicitly grants the corresponding rate field.
PROTECTED_AMOUNT_FIELDS = frozenset(
    {
        # BOQ Header / BOQ Structure totals
        "total_contract_value",
        "total_estimated_value",
        "total_budgeted_cost",
        "total_revised_budget_cost",
        "total_revised_value",
        "total_certified_value",
        "rate_change_threshold_pct",
        "total_delta",
        "vo_value_delta",
        # BOQ Item rates / costs / margins / derived values
        "contract_unit_price",
        "est_unit_cost",
        "est_unit_price",
        "current_revised_unit_price",
        "current_revised_value",
        "line_total",
        "contract_line_value",
        "revised_line_value",
        "revised_value",
        "calculated_sell_price",
        "est_line_total",
        "overhead_pct",
        "profit_pct",
        "overhead_amount",
        "profit_amount",
        "tender_tax_pct",
        "tender_tax_amount",
        "current_rate_bands_json",
        "half_rate",
        "manual_cost_snapshot",
        "active_cost_analysis",
        "cost_basis",
        "revised_unit_price",
        "contract_value",
        "cost_value",
        "sell_value",
    }
)

# Aliases in custom BOQ responses map to the canonical template rate field.
_FIELD_PERMISSION_ALIASES = {
    "contract_line_value": "line_total",
    "revised_value": "total_revised_value",
    "revised_unit_price": "current_revised_unit_price",
    "total_delta": "total_contract_value",
    "vo_value_delta": "total_revised_value",
}


def _load_evaluator():
    try:
        from construction.services import mandate_evaluator

        return mandate_evaluator
    except Exception:
        pass
    if _FALLBACK["loaded"]:
        return _FALLBACK["module"]
    module = None
    try:
        path = Path(__file__).resolve().parent / "mandate_evaluator.py"
        spec = importlib.util.spec_from_file_location("mandate_evaluator_wp06_fallback", path)
        if spec is not None and spec.loader is not None:
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
    except Exception:
        module = None
    _FALLBACK.update({"loaded": True, "module": module})
    return module


def _audit_denial(user, action, target_doctype=None, target_name=None):
    ev = _load_evaluator()
    if ev is None:
        return
    try:
        ev.record_event(
            actor_user=user,
            event_type="ExportAttempt",
            result="Deny",
            reason_code="template_does_not_grant_output",
            action=action,
            target_user=user,
            target_doctype=target_doctype,
            target_name=target_name,
            commit=True,
        )
    except Exception:
        pass


def mandate_probe(user=None):
    """True/False/None mandate-user state (None = evaluator unavailable)."""
    user = user or (getattr(getattr(frappe, "session", None), "user", None))
    if not user or user in ("Guest", "Administrator"):
        return False
    try:
        if "System Manager" in frappe.get_roles(user):
            return False
    except Exception:
        return None
    ev = _load_evaluator()
    if ev is None:
        return None
    try:
        return ev.mandate_user_probe(user)
    except Exception:
        return None


def is_mandate_user(user=None):
    return mandate_probe(user) is True


def deny_unavailable(message=None):
    frappe.throw(_(message or policy.GENERIC_DENIAL_EN), frappe.PermissionError)


def deny_restricted_output(user=None, *, action="export_data", target_doctype=None, target_name=None):
    """Deny report/export/custom-output routes for mandate (and unknown) users.

    Non-mandate users return False and continue through the existing native
    permission checks.  Administrator/System Manager probe False and remain
    available for administrative operations.
    """
    user = user or getattr(getattr(frappe, "session", None), "user", None)
    state = mandate_probe(user)
    if state is False:
        return False
    if state is True:
        _audit_denial(user, action, target_doctype, target_name)
    deny_unavailable()


def header_target_dims(boq_header):
    if not boq_header:
        return {}
    ev = _load_evaluator()
    if ev is None:
        return {}
    try:
        project = frappe.db.get_value("BOQ Header", boq_header, "project")
        if not project:
            return {}
        return ev.target_dims_from_values(
            {"name": boq_header, "boq_header": boq_header, "project": project},
            doctype="BOQ Header",
        )
    except Exception:
        return {}


def _user_enabled(user):
    try:
        return bool(frappe.db.get_value("User", user, "enabled"))
    except Exception:
        return False


def _mandate_allows(ev, mandate, user, action, target_dims):
    if not ev.mandate_covers_dims(mandate, target_dims):
        return False
    try:
        decision = ev.evaluate_against(
            [mandate],
            user=user,
            action=action,
            target_dims=target_dims,
            current_policy_revision=ev.current_policy_revision(),
            now=ev._now(),
            user_enabled=_user_enabled(user),
        )
    except Exception:
        return False
    return bool(decision.get("allowed") and decision.get("delivery") == "allow")


def require_commercial_rates_access(user, target_dims):
    """Require one active mandate granting commercial rate/cost visibility.

    Non-mandate users return True unchanged (existing native checks still run).
    Mandate users need a single covering mandate with the
    ``view_commercial_rates_costs`` allow grant; mixed/absent scope denies
    generically.
    """
    state = mandate_probe(user)
    if state is False:
        return True
    if state is not True:
        deny_unavailable()
    ev = _load_evaluator()
    if ev is None or not target_dims:
        deny_unavailable()
    try:
        for mandate in sorted(
            ev.active_mandates(user), key=lambda m: str(m.get("mandate_id") or m.get("name") or "")
        ):
            grants = ev.TEMPLATE_ACTION_GRANTS.get(mandate.get("template_id") or "", {})
            if "view_commercial_rates_costs" not in (grants.get("allow") or []):
                continue
            if _mandate_allows(ev, mandate, user, "view_commercial_rates_costs", target_dims):
                return True
    except Exception:
        pass
    _audit_denial(user, "report_view", "Report", "commercial_rates")
    deny_unavailable()


def header_rate_fields(user, boq_header):
    """Return the allowed rate fields from one active covering mandate.

    Returns None for a positively non-mandate user (no filtering), or a
    frozenset (possibly empty) for a mandate user.  An evaluator failure raises
    generic denial (fail closed).
    """
    state = mandate_probe(user)
    if state is False:
        return None
    if state is not True:
        deny_unavailable()
    ev = _load_evaluator()
    dims = header_target_dims(boq_header)
    if ev is None or not dims:
        deny_unavailable()
    best = frozenset()
    try:
        for mandate in sorted(
            ev.active_mandates(user), key=lambda m: str(m.get("mandate_id") or m.get("name") or "")
        ):
            template = mandate.get("template_id") or ""
            # A mandate must authorize native operational detail on this header.
            if not (
                _mandate_allows(ev, mandate, user, "view_operational_detail", dims)
                or _mandate_allows(ev, mandate, user, "view_commercial_rates_costs", dims)
            ):
                continue
            fields = frozenset(policy.template_rate_fields(template))
            if len(fields) > len(best):
                best = fields
    except Exception:
        deny_unavailable()
    return best


def filter_boq_payload(payload, boq_header, user=None):
    """Strip restricted rate/cost/total fields from a custom BOQ API payload."""
    user = user or getattr(getattr(frappe, "session", None), "user", None)
    allowed = header_rate_fields(user, boq_header)
    if allowed is None:
        return payload

    def clean(value):
        if isinstance(value, dict):
            out = {}
            for key, item in value.items():
                if key in PROTECTED_AMOUNT_FIELDS:
                    permission_field = _FIELD_PERMISSION_ALIASES.get(key, key)
                    if permission_field not in allowed:
                        continue
                out[key] = clean(item)
            return out
        if isinstance(value, list | tuple):
            return [clean(item) for item in value]
        return value

    return clean(payload)


def _commercial_rate_mandates(user):
    """Return active mandates whose template grants commercial rate/cost view.

    None means the caller is positively non-mandate (no filtering).  Any
    evaluator failure denies generically.
    """
    state = mandate_probe(user)
    if state is False:
        return None
    if state is not True or not _user_enabled(user):
        deny_unavailable()
    ev = _load_evaluator()
    if ev is None:
        deny_unavailable()
    try:
        mandates = []
        for mandate in sorted(
            ev.active_mandates(user), key=lambda m: str(m.get("mandate_id") or m.get("name") or "")
        ):
            grants = ev.TEMPLATE_ACTION_GRANTS.get(mandate.get("template_id") or "", {})
            if "view_commercial_rates_costs" in (grants.get("allow") or []):
                mandates.append(mandate)
        return mandates
    except Exception:
        deny_unavailable()


_PRICE_HISTORY_DIRECT_FIELDS = (
    "company",
    "project",
    "boq_header",
    "boq_structure",
    "boq_item",
    "boq_item_stage",
    "package",
    "zone",
    "execution_node",
    "department",
    "cost_center",
    "account_scope",
    "supplier_scope",
)
_BOQ_HEADER_DIM_FIELDS = (
    "project",
    "package",
    "zone",
    "execution_node",
    "department",
    "cost_center",
    "account_scope",
    "supplier_scope",
)
_PRICE_HISTORY_SOURCE_CHILD_MAP = {
    "Purchase Invoice": "Purchase Invoice Item",
    "Purchase Order": "Purchase Order Item",
    "Sales Invoice": "Sales Invoice Item",
    "Sales Order": "Sales Order Item",
    "Material Request": "Material Request Item",
    "Purchase Receipt": "Purchase Receipt Item",
    "Stock Entry": "Stock Entry Detail",
    "Journal Entry": "Journal Entry Account",
}


def _has_value(value):
    return value not in (None, "", [], ())


def _norm_collection(value):
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except Exception:
                parsed = None
            if isinstance(parsed, list):
                return tuple(sorted(str(item).strip() for item in parsed if _has_value(item)))
        return (text,)
    if isinstance(value, list | tuple | set):
        return tuple(sorted(str(item).strip() for item in value if _has_value(item)))
    return (str(value).strip(),)


def _merge_dim(dims, dim, value):
    """Merge one authoritative dimension value; return False on ambiguity."""
    if not _has_value(value):
        return True
    if dim not in dims or not _has_value(dims.get(dim)):
        dims[dim] = value
        return True
    if dim in ("account_scope", "supplier_scope"):
        old = _norm_collection(dims[dim])
        new = _norm_collection(value)
        if not old:
            dims[dim] = value
            return True
        if not new:
            return True
        if old == new:
            return True
        if len(old) == 1 and len(new) > 1:
            if old[0] in new:
                dims[dim] = old[0]
                return True
            return False
        if len(new) == 1 and len(old) > 1:
            if new[0] in old:
                dims[dim] = new[0]
                return True
            return False
        return False
    if str(dims[dim]).strip() != str(value).strip():
        return False
    return True


def _safe_fields(doctype, fields):
    try:
        has_column = getattr(frappe.db, "has_column", None)
        if callable(has_column):
            return [field for field in fields if has_column(doctype, field)]
    except Exception:
        return []
    return list(fields)


def _read_record_fields(doctype, name, fields):
    if not doctype or not name:
        return None
    allowed = _safe_fields(doctype, fields)
    if not allowed:
        return None
    raw = None
    try:
        raw = frappe.db.get_value(doctype, name, list(allowed), as_dict=True)
    except Exception:
        raw = None
    if isinstance(raw, dict):
        found = {field: raw.get(field) for field in allowed if _has_value(raw.get(field))}
        if found:
            return found
    # Some isolated harnesses expose only scalar get_value; keep the same
    # authoritative reads through that shape when the dict read is unavailable.
    out = {}
    for field in allowed:
        try:
            value = frappe.db.get_value(doctype, name, field)
        except Exception:
            value = None
        if _has_value(value):
            out[field] = value
    return out or None


def _cached_resolve(cache, key, resolver):
    if cache is not None and key in cache:
        return cache[key]
    value = resolver()
    if cache is not None:
        cache[key] = value
    return value


def _resolve_project_dims(project, cache=None):
    if not project:
        return None
    return _cached_resolve(
        cache, ("project", project), lambda: _resolve_project_dims_uncached(project, cache)
    )


def _resolve_project_dims_uncached(project, cache=None):
    record = _read_record_fields("Project", project, ("company", "cost_center", "department"))
    if not record:
        return None
    dims = {"project": project}
    for dim in ("company", "cost_center", "department"):
        value = record.get(dim)
        if _has_value(value) and not _merge_dim(dims, dim, value):
            return None
    return dims


def _resolve_boq_header_dims(boq_header, cache=None):
    if not boq_header:
        return None
    return _cached_resolve(
        cache,
        ("boq_header", boq_header),
        lambda: _resolve_boq_header_dims_uncached(boq_header, cache),
    )


def _resolve_boq_header_dims_uncached(boq_header, cache=None):
    record = _read_record_fields("BOQ Header", boq_header, ("project", *_BOQ_HEADER_DIM_FIELDS))
    if not record or not record.get("project"):
        return None
    dims = {"boq_header": boq_header}
    for dim in _BOQ_HEADER_DIM_FIELDS:
        value = record.get(dim)
        if _has_value(value) and not _merge_dim(dims, dim, value):
            return None
    project_dims = _resolve_project_dims(record.get("project"), cache=cache)
    if project_dims is None:
        return None
    for dim, value in project_dims.items():
        if not _merge_dim(dims, dim, value):
            return None
    return dims


def _resolve_boq_structure_dims(boq_structure, cache=None):
    if not boq_structure:
        return None
    return _cached_resolve(
        cache,
        ("boq_structure", boq_structure),
        lambda: _resolve_boq_structure_dims_uncached(boq_structure, cache),
    )


def _resolve_boq_structure_dims_uncached(boq_structure, cache=None):
    record = _read_record_fields("BOQ Structure", boq_structure, ("boq_header",))
    if not record or not record.get("boq_header"):
        return None
    return _resolve_boq_header_dims(record.get("boq_header"), cache=cache)


def _resolve_boq_item_dims(boq_item, cache=None):
    if not boq_item:
        return None
    return _cached_resolve(
        cache,
        ("boq_item", boq_item),
        lambda: _resolve_boq_item_dims_uncached(boq_item, cache),
    )


def _resolve_boq_item_dims_uncached(boq_item, cache=None):
    record = _read_record_fields("BOQ Item", boq_item, ("boq_header",))
    if not record or not record.get("boq_header"):
        return None
    return _resolve_boq_header_dims(record.get("boq_header"), cache=cache)


def _resolve_cost_analysis_dims(cost_analysis, cache=None):
    if not cost_analysis:
        return None
    return _cached_resolve(
        cache,
        ("boq_cost_analysis", cost_analysis),
        lambda: _resolve_cost_analysis_dims_uncached(cost_analysis, cache),
    )


def _resolve_cost_analysis_dims_uncached(cost_analysis, cache=None):
    record = _read_record_fields("BOQ Cost Analysis", cost_analysis, ("boq_item",))
    if not record or not record.get("boq_item"):
        return None
    return _resolve_boq_item_dims(record.get("boq_item"), cache=cache)


def _resolve_source_dims(source_doctype, source_name, source_row, depth=0, cache=None):
    if depth > 4 or not source_doctype or not source_name:
        return None
    doctype = str(source_doctype).strip()
    name = str(source_name).strip()
    row_ref = str(source_row or "").strip()
    cache_key = ("source", doctype, name, row_ref, depth)
    return _cached_resolve(
        cache,
        cache_key,
        lambda: _resolve_source_dims_uncached(doctype, name, row_ref, depth, cache),
    )


def _resolve_source_dims_uncached(doctype, name, row_ref, depth, cache):
    if doctype == "BOQ Header":
        return None if row_ref else _resolve_boq_header_dims(name, cache=cache)
    if doctype == "BOQ Structure":
        return None if row_ref else _resolve_boq_structure_dims(name, cache=cache)
    if doctype == "BOQ Item":
        return None if row_ref else _resolve_boq_item_dims(name, cache=cache)
    if doctype == "BOQ Cost Analysis":
        return None if row_ref else _resolve_cost_analysis_dims(name, cache=cache)
    if doctype == "BOQ Cost Analysis Detail":
        if row_ref:
            return None
        record = _read_record_fields(doctype, name, ("parent", "parenttype"))
        if not record or not _has_value(record.get("parent")):
            return None
        if str(record.get("parenttype") or "").strip() != "BOQ Cost Analysis":
            return None
        return _resolve_cost_analysis_dims(record.get("parent"), cache=cache)
    if doctype == "Project":
        return None if row_ref else _resolve_project_dims(name, cache=cache)
    if doctype == "Company":
        # Company alone cannot prove a required BOQ/package scope; still return
        # the verified dimension so strict mandate evaluation decides fail-closed.
        if row_ref or not _read_record_fields("Company", name, ("name",)):
            return None
        return {"company": name}

    header_record = _read_record_fields(
        doctype,
        name,
        (
            "company",
            "project",
            "supplier",
            "cost_center",
            "department",
            "boq_header",
            "boq_structure",
            "boq_item",
        ),
    )
    if not header_record:
        return None
    values = dict(header_record)
    if row_ref:
        child_doctype = _PRICE_HISTORY_SOURCE_CHILD_MAP.get(doctype)
        if not child_doctype:
            return None
        child_record = _read_record_fields(
            child_doctype,
            row_ref,
            (
                "parent",
                "parenttype",
                "project",
                "cost_center",
                "department",
                "boq_header",
                "boq_structure",
                "boq_item",
                "boq_item_stage",
            ),
        )
        if not child_record:
            return None
        parent = str(child_record.get("parent") or "").strip()
        parenttype = str(child_record.get("parenttype") or "").strip()
        if not parent or parent != name:
            return None
        if parenttype != doctype:
            return None
        for key, value in child_record.items():
            if key in ("parent", "parenttype") or not _has_value(value):
                continue
            if (
                key in values
                and _has_value(values.get(key))
                and str(values[key]).strip() != str(value).strip()
            ):
                return None
            values[key] = value

    dims = {}
    for dim in ("company", "project", "cost_center", "department"):
        if _has_value(values.get(dim)) and not _merge_dim(dims, dim, values[dim]):
            return None
    if _has_value(values.get("supplier")):
        if not _merge_dim(dims, "supplier_scope", values["supplier"]):
            return None

    boq_header = values.get("boq_header")
    if not _has_value(boq_header) and _has_value(values.get("boq_item")):
        item_record = _read_record_fields("BOQ Item", values["boq_item"], ("boq_header",))
        if not item_record or not item_record.get("boq_header"):
            return None
        boq_header = item_record.get("boq_header")
    if not _has_value(boq_header) and _has_value(values.get("boq_structure")):
        structure_record = _read_record_fields("BOQ Structure", values["boq_structure"], ("boq_header",))
        if not structure_record or not structure_record.get("boq_header"):
            return None
        boq_header = structure_record.get("boq_header")
    if _has_value(boq_header):
        header_dims = _resolve_boq_header_dims(boq_header, cache=cache)
        if header_dims is None:
            return None
        for dim, value in header_dims.items():
            if not _merge_dim(dims, dim, value):
                return None
    if _has_value(values.get("project")):
        project_dims = _resolve_project_dims(values["project"], cache=cache)
        if project_dims is None:
            return None
        for dim, value in project_dims.items():
            if not _merge_dim(dims, dim, value):
                return None
    return dims or None


# Current Resource Price History columns that define its own scope/provenance.
# The report projection selects only a subset (notably omitting source_row), so
# the filter also reads the full authoritative RPH record before resolving its
# linked source document/child row.
_RPH_AUTHORITATIVE_FIELDS = (
    "company",
    "project",
    "supplier",
    "source_doctype",
    "source_name",
    "source_row",
)
_RPH_RECORD_FIELDS = (
    "name",
    *_RPH_AUTHORITATIVE_FIELDS,
    *(field for field in _PRICE_HISTORY_DIRECT_FIELDS if field not in _RPH_AUTHORITATIVE_FIELDS),
)


def _price_history_record(row, cache=None):
    """Return the full authoritative RPH row when readable, else the projection.

    ``row`` is the server-side projection returned by the report service (or an
    offline harness fixture).  If the isolated/real runtime exposes the RPH
    record, those authoritative columns override the projection and clear any
    projection value the record proves empty; otherwise the projection itself
    remains the authoritative source for its own selected fields.
    """
    if not isinstance(row, dict):
        return None
    name = str(row.get("name") or "").strip()
    if not name:
        return None

    def _load():
        try:
            return _read_record_fields("Resource Price History", name, _RPH_RECORD_FIELDS)
        except Exception:
            return None

    record = _cached_resolve(cache, ("rph_record", name), _load)
    if not record:
        return dict(row)
    merged = dict(row)
    allowed = set(_safe_fields("Resource Price History", _RPH_RECORD_FIELDS))
    for field in allowed:
        if field == "name":
            continue
        value = record.get(field)
        if _has_value(value):
            merged[field] = value
        elif field in _RPH_AUTHORITATIVE_FIELDS:
            merged.pop(field, None)
    return merged


def _resolve_price_history_dims(row, cache=None):
    """Resolve one RPH row's full trusted scope or return None (withhold)."""
    record = _price_history_record(row, cache=cache)
    if not isinstance(record, dict):
        return None
    dims = {}
    for field in _PRICE_HISTORY_DIRECT_FIELDS:
        value = record.get(field)
        if _has_value(value) and not _merge_dim(dims, field, value):
            return None
    if _has_value(record.get("supplier")):
        if not _merge_dim(dims, "supplier_scope", record.get("supplier")):
            return None

    # Direct BOQ links (offline/test projections or future fields) must resolve.
    for field, resolver in (
        ("boq_item", _resolve_boq_item_dims),
        ("boq_structure", _resolve_boq_structure_dims),
        ("boq_header", _resolve_boq_header_dims),
    ):
        value = record.get(field)
        if _has_value(value):
            resolved = resolver(value, cache=cache)
            if resolved is None:
                return None
            for dim, dim_value in resolved.items():
                if not _merge_dim(dims, dim, dim_value):
                    return None

    if _has_value(record.get("project")):
        project_dims = _resolve_project_dims(record.get("project"), cache=cache)
        if project_dims is None:
            return None
        for dim, dim_value in project_dims.items():
            if not _merge_dim(dims, dim, dim_value):
                return None

    source_doctype = str(record.get("source_doctype") or "").strip()
    source_name = str(record.get("source_name") or "").strip()
    source_row = str(record.get("source_row") or "").strip()
    if source_doctype or source_name or source_row:
        if source_doctype.lower() in ("import", "manual"):
            # Import/Manual provenance is not a verifiable document link. A
            # source name/row on it is ambiguous; a bare provenance marker is
            # not a parent link and the direct RPH scope still has to satisfy
            # one strict mandate on its own.
            if source_name or source_row:
                return None
        elif not source_doctype or not source_name:
            # Partial source link (either side missing) is ambiguous.
            return None
        else:
            source_dims = _resolve_source_dims(source_doctype, source_name, source_row, cache=cache)
            if source_dims is None:
                return None
            for dim, dim_value in source_dims.items():
                if not _merge_dim(dims, dim, dim_value):
                    return None
    return dims or None


def filter_price_history_rows(rows, company=None, user=None):
    """Strict row-level mandate/scope filter for price history reports.

    Every returned mandate-user row must resolve full required scope from its
    own authoritative fields and trusted source parents, and one active mandate
    must strictly cover those dimensions with the commercial-rate action.
    Missing, contradictory or unresolvable source links are withheld.  The
    request ``company`` is only an equality filter; it is never used as a
    substitute for missing row scope.  Non-mandate callers keep the existing
    permission-filtered rows unchanged.
    """
    user = user or getattr(getattr(frappe, "session", None), "user", None)
    mandates = _commercial_rate_mandates(user)
    if mandates is None:
        return rows
    if not mandates:
        _audit_denial(user, "report_view", "Report", "price_history")
        deny_unavailable()
    ev = _load_evaluator()
    if ev is None:
        deny_unavailable()
    requested_company = str(company).strip() if company not in (None, "") else None
    out = []
    cache = {}
    for row in rows or ():
        try:
            dims = _resolve_price_history_dims(row, cache=cache)
        except Exception:
            dims = None
        if not dims:
            continue
        row_company = str(dims.get("company") or "").strip()
        if not row_company:
            continue
        if requested_company is not None and row_company != requested_company:
            continue
        allowed = False
        for mandate in mandates:
            try:
                if _mandate_allows(ev, mandate, user, "view_commercial_rates_costs", dims):
                    allowed = True
                    break
            except Exception:
                continue
        if allowed:
            out.append(row)
    return out
