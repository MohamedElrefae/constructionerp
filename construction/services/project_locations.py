"""FD-21 F1 Project Location roster service.

Owns preview/confirm generation and CSV/JSON import, governed identity
corrections, label updates, safe deactivation and the per-header operating
state resolver. All roster writers serialize on the project row first, then the
project's location rows, then the sorted BOQ Headers (FD-21 §3.4 subset), so a
confirmed batch is all-or-nothing and concurrent retries cannot duplicate
identities.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

import frappe
from frappe import _
from frappe.utils import cint, now_datetime, nowdate

from construction.services import project_location_access as access
from construction.services import project_location_rules as rules
from construction.services.boq_transactions import current_boq_sql
from construction.services.feature_flags import is_enabled

LOCATION_DOCTYPE = "Project Location"
AUDIT_DOCTYPE = "Project Location Audit"
UNIQUE_CONSTRAINT = "uniq_project_location_normalized_code"
PREVIEW_CACHE_PREFIX = "fd21:project_location_preview:"
PREVIEW_TTL_SECONDS = 60 * 60
PREVIEW_SCHEMA = "fd21-project-location-preview/v1"

_IDENTITY_CHANGE_GUARD: ContextVar[bool] = ContextVar("fd21_identity_change_guard", default=False)
_REFERENCE_MARKER_GUARD: ContextVar[set[str] | None] = ContextVar("fd21_reference_marker_guard", default=None)
_ROSTER_INSERT_GUARD: ContextVar[dict | None] = ContextVar("fd21_roster_insert_guard", default=None)
_DEACTIVATION_GUARD: ContextVar[bool] = ContextVar("fd21_deactivation_guard", default=False)


def is_governed_identity_change() -> bool:
    return bool(_IDENTITY_CHANGE_GUARD.get())


def is_governed_reference_update(name: str | None) -> bool:
    guard = _REFERENCE_MARKER_GUARD.get()
    return bool(guard and name and name in guard)


def is_governed_roster_insert(project: str | None, boq_header: str | None) -> bool:
    """True only inside a confirmed roster batch for this project/header."""
    guard = _ROSTER_INSERT_GUARD.get()
    if not guard or not project or not boq_header:
        return False
    return guard.get("project") == project and boq_header in (guard.get("headers") or set())


def is_governed_deactivation() -> bool:
    return bool(_DEACTIVATION_GUARD.get())


@contextmanager
def governed_identity_change():
    token = _IDENTITY_CHANGE_GUARD.set(True)
    try:
        yield
    finally:
        _IDENTITY_CHANGE_GUARD.reset(token)


@contextmanager
def governed_reference_update(name: str):
    guard = set(_REFERENCE_MARKER_GUARD.get() or set())
    guard.add(name)
    token = _REFERENCE_MARKER_GUARD.set(guard)
    try:
        yield
    finally:
        _REFERENCE_MARKER_GUARD.reset(token)


@contextmanager
def governed_roster_insert(project: str, headers):
    guard = {"project": project, "headers": {header for header in headers if header}}
    token = _ROSTER_INSERT_GUARD.set(guard)
    try:
        yield
    finally:
        _ROSTER_INSERT_GUARD.reset(token)


@contextmanager
def governed_deactivation():
    token = _DEACTIVATION_GUARD.set(True)
    try:
        yield
    finally:
        _DEACTIVATION_GUARD.reset(token)


def _rule_error(exc: rules.LocationRuleError):
    frappe.throw(_(exc.message), frappe.ValidationError)


def _clean(value, *, field: str, required: bool = False, max_length: int = rules.MAX_TEXT_LENGTH) -> str:
    try:
        return rules.clean_text(value, field=field, required=required, max_length=max_length)
    except rules.LocationRuleError as exc:
        _rule_error(exc)


def _clean_date(value, *, field: str) -> str:
    text = _clean(value, field=field)
    if not text:
        return ""
    try:
        return rules.canonical_date(text, field)
    except rules.LocationRuleError as exc:
        _rule_error(exc)


def header_facts(project: str, boq_header: str) -> dict:
    project_name = _clean(project, field="Project", required=True)
    header_name = _clean(boq_header, field="BOQ Header", required=True)
    project_row = frappe.db.get_value(
        "Project", project_name, ["name", "company", "cost_center"], as_dict=True
    )
    if not project_row:
        frappe.throw(_("Project {0} does not exist.").format(project_name), frappe.DoesNotExistError)
    header_row = frappe.db.get_value(
        "BOQ Header",
        header_name,
        [
            "name",
            "project",
            "physical_unit_roster_enabled",
            "expected_physical_unit_count",
        ],
        as_dict=True,
    )
    if not header_row:
        frappe.throw(_("BOQ Header {0} does not exist.").format(header_name), frappe.DoesNotExistError)
    if header_row.get("project") != project_name:
        frappe.throw(_("BOQ Header does not belong to the selected Project."), frappe.ValidationError)
    return {
        "name": header_name,
        "project": project_name,
        "company": project_row.get("company"),
        "cost_center": project_row.get("cost_center"),
        "roster_enabled": cint(header_row.get("physical_unit_roster_enabled")),
        "expected_count": cint(header_row.get("expected_physical_unit_count")),
    }


def _roster_settings(headers: list[str], facts: dict, site_flag: bool) -> dict:
    return {
        "site_flag": bool(site_flag),
        "headers": {
            header: {
                "company": facts[header]["company"],
                "cost_center": facts[header]["cost_center"],
                "roster_enabled": facts[header]["roster_enabled"],
                "expected_count": facts[header]["expected_count"],
            }
            for header in sorted(headers)
        },
    }


def load_base_roster(project: str) -> list[dict]:
    """Read the project-wide roster, including units the caller cannot see.

    The rows are never returned to a restricted caller directly; they feed
    conflict detection and the preview fingerprint.
    """
    rows = frappe.get_all(
        LOCATION_DOCTYPE,
        filters={"project": project},
        fields=[
            "name",
            "project",
            "boq_header",
            "location_code",
            "normalized_location_code",
            "actual_villa_no",
            "plot_no",
            "zone",
            "title_en",
            "title_ar",
            "status",
            "effective_from",
            "effective_to",
            "is_referenced",
        ],
        order_by="normalized_location_code asc, name asc",
        limit_page_length=0,
    )
    return [dict(row) for row in rows]


def _visible_names(project: str, headers: list[str], user: str) -> set[str] | None:
    visible: set[str] = set()
    restricted = False
    for header in sorted(set(headers)):
        names = access.visible_location_names(user, project, header)
        if names is None:
            continue
        restricted = True
        visible |= names
    return visible if restricted else None


def _preview_state(project: str, headers: list[str]) -> tuple[bool, dict]:
    site_flag = bool(is_enabled("enable_project_locations"))
    facts = {header: header_facts(project, header) for header in sorted(set(headers))}
    for header in sorted(facts):
        state = resolve_location_operating_state(project, header)
        if state["state"] == "enabled":
            continue
        if state["state"] == "disabled":
            frappe.throw(
                _("Project Locations are disabled for BOQ Header {0}.").format(header),
                frappe.ValidationError,
            )
        if state["state"] == "suspended":
            frappe.throw(
                _(
                    "Project Locations are suspended for BOQ Header {0}; history is preserved but "
                    "new roster work is blocked."
                ).format(header),
                frappe.ValidationError,
            )
        frappe.throw(
            _(
                "Location history for BOQ Header {0} could not be determined; roster writes "
                "are blocked pending review."
            ).format(header),
            frappe.ValidationError,
        )
    return site_flag, facts


def _cache_key(token: str) -> str:
    return f"{PREVIEW_CACHE_PREFIX}{token}"


def _cache():
    return frappe.cache()


def _validate_row_headers(project: str, rows: list[dict], headers: list[str]):
    """Reject rows whose BOQ Header is missing or belongs to another project."""
    valid: list[dict] = []
    errors: list[dict] = []
    valid_headers: set[str] = set()
    for header in headers:
        stored = frappe.db.get_value("BOQ Header", header, ["project"], as_dict=True) if header else None
        if stored and stored.get("project") == project:
            valid_headers.add(header)
    for index, row in enumerate(rows, start=1):
        header = row.get("boq_header")
        stored = frappe.db.get_value("BOQ Header", header, ["project"], as_dict=True) if header else None
        if not stored or stored.get("project") != project:
            errors.append(
                {
                    "row": index,
                    "location_code": row.get("location_code") or "",
                    "reason": "wrong_project_or_header",
                    "message": _("The BOQ Header does not belong to the selected Project."),
                }
            )
            continue
        valid.append(row)
        valid_headers.add(header)
    return valid, errors, sorted(header for header in valid_headers if header)


def _build_preview(
    *,
    project: str,
    operation: str,
    settings: dict,
    canonical_rows: list[dict],
    headers: list[str],
    row_errors: list[dict] | None = None,
) -> dict:
    user = frappe.session.user
    headers = sorted({header for header in headers if header})
    valid_rows, header_errors, headers = _validate_row_headers(project, canonical_rows, headers)
    canonical_rows = valid_rows
    row_errors = list(row_errors or []) + header_errors
    if not headers:
        frappe.throw(_("At least one BOQ Header is required."), frappe.ValidationError)
    if len(headers) > rules.MAX_HEADERS:
        frappe.throw(_("A roster batch may touch at most {0} BOQ Headers.").format(rules.MAX_HEADERS))
    access.assert_header_roster_write(project, headers, user)
    site_flag, facts = _preview_state(project, headers)

    base_roster = load_base_roster(project)
    visible_names = _visible_names(project, headers, user)
    try:
        classification = rules.classify_rows(canonical_rows, base_roster, visible_names=visible_names)
    except rules.LocationRuleError as exc:
        _rule_error(exc)
    conflicts = list(row_errors or []) + classification["conflicts"]
    used_headers = sorted({row["boq_header"] for row in canonical_rows})
    expected = rules.expected_count_check(
        {header: facts[header]["expected_count"] for header in used_headers},
        base_roster,
        classification["additions"],
    )
    if expected["mismatch"]:
        for header, detail in expected["headers"].items():
            if not detail["ok"]:
                conflicts.append(
                    {
                        "row": 0,
                        "location_code": "",
                        "reason": "expected_count_mismatch",
                        "boq_header": header,
                        "expected": detail["expected"],
                        "proposed_active": detail["proposed_active"],
                    }
                )

    roster_settings = _roster_settings(headers, facts, site_flag)
    fingerprint = rules.roster_fingerprint(
        project=project,
        operation=operation,
        settings={"operation": settings, "roster": roster_settings},
        base_roster=base_roster,
        input_rows=canonical_rows,
    )
    base_digest = rules.base_roster_digest(base_roster)
    token = rules.sha256_hex(
        rules.canonical_json(
            {
                "schema": PREVIEW_SCHEMA,
                "actor": user,
                "project": project,
                "operation": operation,
                "headers": headers,
                "settings": {"operation": settings, "roster": roster_settings},
                "base_digest": base_digest,
                "rows": canonical_rows,
                "row_errors": row_errors or [],
                "fingerprint": fingerprint,
            }
        )
    )
    payload = {
        "schema": PREVIEW_SCHEMA,
        "actor": user,
        "project": project,
        "operation": operation,
        "headers": headers,
        "settings": {"operation": settings, "roster": roster_settings},
        "base_roster": base_roster,
        "base_digest": base_digest,
        "rows": canonical_rows,
        "row_errors": row_errors or [],
        "fingerprint": fingerprint,
        "token": token,
    }
    _cache().set_value(_cache_key(token), payload, expires_in_sec=PREVIEW_TTL_SECONDS)

    return {
        "preview_token": token,
        "operation": operation,
        "project": project,
        "headers": headers,
        "counts": {
            "requested": len(canonical_rows) + len(row_errors or []),
            "to_create": len(classification["additions"]),
            "unchanged": len(classification["unchanged"]),
            "conflicts": len(conflicts),
        },
        "additions": classification["additions"],
        "unchanged": classification["unchanged"],
        "conflicts": conflicts,
        "expected_count": expected["headers"],
        "roster_fingerprint": fingerprint,
    }


def preview_generate_locations(
    project,
    boq_header,
    prefix,
    start_number,
    end_number,
    code_padding=3,
    actual_villa_start=None,
    plot_start=None,
    zone=None,
    effective_from=None,
    effective_to=None,
    title_en_template=None,
    title_ar_template=None,
):
    try:
        built = rules.build_generated_rows(
            project=project,
            boq_header=boq_header,
            prefix=prefix,
            start_number=start_number,
            end_number=end_number,
            code_padding=code_padding,
            actual_villa_start=actual_villa_start,
            plot_start=plot_start,
            zone=zone,
            effective_from=effective_from,
            effective_to=effective_to,
            title_en_template=title_en_template or "{code}",
            title_ar_template=title_ar_template or "{code}",
        )
    except rules.LocationRuleError as exc:
        _rule_error(exc)
    return _build_preview(
        project=built["project"],
        operation="generate",
        settings=built["settings"],
        canonical_rows=built["rows"],
        headers=built["headers"],
    )


def preview_import_locations(project, content, file_format, default_boq_header=None):
    try:
        raw_rows = rules.parse_import_content(content, file_format)
    except rules.LocationRuleError as exc:
        _rule_error(exc)
    project = _clean(project, field="Project", required=True)
    default_header = _clean(default_boq_header, field="BOQ Header")
    canonical_rows: list[dict] = []
    row_errors: list[dict] = []
    headers: list[str] = [default_header] if default_header else []
    for index, raw in enumerate(raw_rows, start=1):
        try:
            row = rules.canonical_row(raw, project=project, default_boq_header=default_header)
        except rules.LocationRuleError as exc:
            row_errors.append(
                {
                    "row": index,
                    "location_code": str(raw.get("location_code") or raw.get("location code") or ""),
                    "reason": exc.code,
                    "message": exc.message,
                }
            )
            continue
        canonical_rows.append(row)
        headers.append(row["boq_header"])
    if not headers:
        headers = [default_header] if default_header else []
    if not headers:
        frappe.throw(_("BOQ Header is required for roster import."), frappe.ValidationError)
    return _build_preview(
        project=project,
        operation="import",
        settings={"file_format": str(file_format or "").strip().lower()},
        canonical_rows=canonical_rows,
        headers=headers,
        row_errors=row_errors,
    )


def _load_preview(token: str) -> dict:
    token = _clean(token, field="Preview Token", required=True, max_length=64)
    payload = _cache().get_value(_cache_key(token))
    if not payload or payload.get("schema") != PREVIEW_SCHEMA:
        frappe.throw(
            _("This roster preview has expired or was not created by the server. Take a fresh preview."),
            frappe.ValidationError,
        )
    if payload.get("actor") != frappe.session.user:
        frappe.throw(_("This roster preview belongs to another user."), frappe.PermissionError)
    return payload


_ROSTER_COLUMNS = (
    "`name`",
    "`project`",
    "`boq_header`",
    "`location_code`",
    "`normalized_location_code`",
    "`actual_villa_no`",
    "`plot_no`",
    "`zone`",
    "`title_en`",
    "`title_ar`",
    "`status`",
    "`effective_from`",
    "`effective_to`",
    "`is_referenced`",
)


def _lock_project_row(project: str) -> dict:
    """Lock the project and return its current committed facts.

    A plain read after a locking read still returns the transaction's original
    REPEATABLE READ snapshot, so every authoritative fact is fetched through a
    locking read.
    """
    rows = current_boq_sql(
        "SELECT `name`, `company`, `cost_center` FROM `tabProject` WHERE `name` = %s FOR UPDATE",
        (project,),
        as_dict=True,
    )
    if not rows:
        frappe.throw(_("Project {0} does not exist.").format(project), frappe.DoesNotExistError)
    return dict(rows[0])


def _lock_roster_rows(project: str) -> list[dict]:
    rows = current_boq_sql(
        "SELECT " + ", ".join(_ROSTER_COLUMNS) + " FROM `tabProject Location` "
        "WHERE `project` = %s ORDER BY `name` ASC FOR UPDATE",
        (project,),
        as_dict=True,
    )
    return [dict(row) for row in rows]


def _lock_header_rows(headers) -> dict[str, dict]:
    facts: dict[str, dict] = {}
    for header in sorted({header for header in headers if header}):
        rows = current_boq_sql(
            "SELECT `name`, `project`, `physical_unit_roster_enabled`, "
            "`expected_physical_unit_count` FROM `tabBOQ Header` "
            "WHERE `name` = %s FOR UPDATE WAIT 5",
            (header,),
            as_dict=True,
        )
        if not rows:
            frappe.throw(_("BOQ Header {0} does not exist.").format(header), frappe.DoesNotExistError)
        facts[header] = dict(rows[0])
    return facts


def _lock_site_flag() -> bool:
    rows = current_boq_sql(
        "SELECT `value` FROM `tabSingles` WHERE `doctype` = %s AND `field` = %s LOCK IN SHARE MODE",
        ("Construction Settings", "enable_project_locations"),
        as_dict=True,
    )
    return bool(rows and cint(rows[0].get("value")))


def _header_fact_dict(project: str, header: str, row: dict) -> dict:
    return {
        "name": header,
        "project": project,
        "company": None,
        "cost_center": None,
        "roster_enabled": cint(row.get("physical_unit_roster_enabled")),
        "expected_count": cint(row.get("expected_physical_unit_count")),
    }


def _lock_roster(project: str, headers: list[str]) -> dict:
    """Acquire the canonical F1 lock subset and return current committed facts.

    Order: Project -> Construction Settings row -> every Project Location row
    of the project -> sorted BOQ Headers (FD-21 §3.4; the settings single is
    read immediately after the project). Locations are locked even when the
    roster is empty so every writer serializes on the project. Returns the site
    flag, header facts and the complete authoritative roster from those same
    locking reads.
    """
    plan = rules.plan_lock_order(project, headers)
    locked_project = plan[0][1][0]
    project_row = _lock_project_row(locked_project)
    site_flag = _lock_site_flag()
    roster = _lock_roster_rows(locked_project)
    header_rows = _lock_header_rows(plan[2][1])
    facts = {}
    for header, row in header_rows.items():
        if row.get("project") != locked_project:
            frappe.throw(_("BOQ Header does not belong to the selected Project."), frappe.ValidationError)
        fact = _header_fact_dict(locked_project, header, row)
        fact["company"] = project_row.get("company")
        fact["cost_center"] = project_row.get("cost_center")
        facts[header] = fact
    return {
        "project": locked_project,
        "project_row": project_row,
        "site_flag": site_flag,
        "headers": facts,
        "roster": roster,
    }


def _access_signature(project: str, headers, user: str, *, locking: bool = False) -> tuple:
    signature = []
    for header in sorted({header for header in headers if header}):
        decision = access.resolve_location_access(project, header, "write", user, locking=locking)
        signature.append(
            (
                header,
                bool(decision.get("allowed")),
                bool(decision.get("full_header")),
                decision.get("reason"),
            )
        )
    return tuple(signature)


def assert_unique_index_installed():
    if getattr(frappe.local, "_fd21_unique_index_checked", False):
        return
    rows = frappe.db.sql(
        "SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s "
        "AND CONSTRAINT_TYPE = 'UNIQUE' AND CONSTRAINT_NAME = %s",
        ("tabProject Location", UNIQUE_CONSTRAINT),
        as_dict=True,
    )
    if not rows:
        frappe.throw(
            _(
                "The project-wide Project Location code index is missing. Run migration before "
                "confirming a roster."
            ),
            frappe.ValidationError,
        )
    frappe.local._fd21_unique_index_checked = True


def _insert_batch(rows: list[dict], reason: str, project: str) -> list[str]:
    if not rows:
        return []
    headers = {row.get("boq_header") for row in rows if row.get("boq_header")}
    savepoint = "fd21_project_location_batch"
    frappe.db.savepoint(savepoint)
    created: list[str] = []
    try:
        with governed_roster_insert(project, headers):
            for row in rows:
                doc = frappe.get_doc({"doctype": LOCATION_DOCTYPE, "project": project, **row})
                doc.flags.fd21_audit_reason = reason
                doc.insert()
                created.append(doc.name)
    except Exception:
        frappe.db.rollback(save_point=savepoint)
        raise
    return created


def commit_preview(token):
    payload = _load_preview(token)
    if payload.get("row_errors"):
        frappe.throw(
            _("This roster preview contains rejected rows. Take a fresh preview after resolving them."),
            frappe.ValidationError,
        )
    user = frappe.session.user
    project = payload["project"]
    headers = payload["headers"]
    # A confirmation rechecks authority from scratch; do not reuse a decision
    # cached earlier in this process/request.
    access.clear_request_cache()
    # Pre-lock authority is only used for an early refusal; it is rechecked
    # against current data once the canonical locks are held.
    access.assert_header_roster_write(project, headers, user)
    pre_access = _access_signature(project, headers, user)
    _preview_state(project, headers)

    locked = _lock_roster(project, headers)
    assert_unique_index_installed()
    site_flag = locked["site_flag"]
    facts = locked["headers"]
    current_roster = locked["roster"]

    access.clear_request_cache()
    post_access = _access_signature(project, headers, user, locking=True)
    if post_access != pre_access:
        frappe.throw(
            _("Authority to set up units changed while this confirmation was waiting. Take a fresh preview."),
            frappe.PermissionError,
        )
    if not all(item[1] for item in post_access):
        frappe.throw(_("Not permitted to set up units for this BOQ Header."), frappe.PermissionError)
    _assert_enabled_states(project, facts, site_flag, current_roster)
    current_digest = rules.base_roster_digest(current_roster)
    preview_additions = rules.classify_rows(payload["rows"], payload["base_roster"])["additions"]
    # Settings, header switches, expected counts and the preview's *base* roster
    # are fingerprinted; checking this before the already-applied early return
    # prevents a concurrent settings change from being reported as a no-op.
    settings = {
        "operation": payload["settings"]["operation"],
        "roster": _roster_settings(headers, facts, site_flag),
    }
    settings_fingerprint = rules.roster_fingerprint(
        project=project,
        operation=payload["operation"],
        settings=settings,
        base_roster=payload["base_roster"],
        input_rows=payload["rows"],
    )
    if settings_fingerprint != payload["fingerprint"]:
        frappe.throw(
            _("Roster settings changed after this preview. Take a fresh preview before confirming."),
            frappe.ValidationError,
        )
    if current_digest != payload["base_digest"]:
        if rules.is_applied_retry(payload["base_roster"], preview_additions, current_roster):
            return {
                "created": 0,
                "already_applied": True,
                "preview_token": payload["token"],
                "roster_fingerprint": payload["fingerprint"],
                "ids": [],
            }
        frappe.throw(
            _("The roster changed after this preview. Take a fresh preview before confirming."),
            frappe.ValidationError,
        )

    try:
        classification = rules.classify_rows(payload["rows"], current_roster)
    except rules.LocationRuleError as exc:
        _rule_error(exc)
    if classification["conflicts"]:
        frappe.throw(
            _("The roster changed after this preview. Take a fresh preview before confirming."),
            frappe.ValidationError,
        )
    used_headers = sorted({row["boq_header"] for row in payload["rows"]})
    expected = rules.expected_count_check(
        {header: facts[header]["expected_count"] for header in used_headers},
        current_roster,
        classification["additions"],
    )
    if expected["mismatch"]:
        frappe.throw(
            _(
                "The active roster count does not match the BOQ Header expected count. Review the roster first."
            ),
            frappe.ValidationError,
        )

    reason = _("Generated roster") if payload["operation"] == "generate" else _("Imported roster")
    created = _insert_batch(classification["additions"], reason, project)
    return {
        "created": len(created),
        "already_applied": False,
        "preview_token": payload["token"],
        "roster_fingerprint": settings_fingerprint,
        "ids": created,
        "headers": headers,
    }


def assert_roster_writable(project, headers, site_flag, current_roster=None):
    """Validate current state for every affected header, including a move's source."""
    facts = {key: _header_fact_dict(project, key, row) for key, row in headers.items()}
    _assert_enabled_states(project, facts, site_flag, current_roster)


def _assert_enabled_states(project, facts, site_flag, current_roster):
    for header in sorted(facts):
        state = _resolve_state_from_facts(
            project, header, facts[header], site_flag, current_roster, locking=True
        )
        if state["state"] != "enabled":
            frappe.throw(
                _("Project Locations are not enabled for BOQ Header {0}. Roster writes are blocked.").format(
                    header
                ),
                frappe.ValidationError,
            )


def _lock_location(name: str, *, destination=None) -> dict:
    """Lock project then the location row and return **current** row data.

    The project lookup before the lock may come from the transaction's older
    snapshot, but a unit's project is immutable, so it only selects the lock
    target. The returned row is always from a locking read.
    """
    project = frappe.db.get_value(LOCATION_DOCTYPE, name, "project")
    if not project:
        frappe.throw(_("Project Location {0} does not exist.").format(name), frappe.DoesNotExistError)
    _lock_project_row(project)
    site_flag = _lock_site_flag()
    rows = current_boq_sql(
        "SELECT " + ", ".join(_ROSTER_COLUMNS) + " FROM `tabProject Location` WHERE `name` = %s FOR UPDATE",
        (name,),
        as_dict=True,
    )
    if not rows:
        frappe.throw(_("Project Location {0} does not exist.").format(name), frappe.DoesNotExistError)
    stored = dict(rows[0])
    headers = _lock_headers_sorted(project, [stored["boq_header"], destination])
    assert_roster_writable(project, headers, site_flag)
    return stored


def lock_location_row_for_delete(name: str) -> dict:
    """Lock only the unit row for deletion and return current data.

    Frappe's delete flow already locked the row with NOWAIT before ``on_trash``.
    Taking the project lock first here would invert the canonical order; the
    caller locks the header next, then reference sources.
    """
    name = _clean(name, field="Project Location", required=True)
    rows = current_boq_sql(
        "SELECT " + ", ".join(_ROSTER_COLUMNS) + " FROM `tabProject Location` WHERE `name` = %s FOR UPDATE",
        (name,),
        as_dict=True,
    )
    if not rows:
        frappe.throw(_("Project Location {0} does not exist.").format(name), frappe.DoesNotExistError)
    return dict(rows[0])


def _lock_headers_sorted(project: str, headers) -> dict[str, dict]:
    """Lock the sorted header set and verify project ownership from the lock."""
    rows = _lock_header_rows(headers)
    for header, row in rows.items():
        if row.get("project") != project:
            frappe.throw(_("BOQ Header does not belong to the selected Project."), frappe.ValidationError)
    return rows


def update_location_labels(
    name,
    title_en=None,
    title_ar=None,
    actual_villa_no=None,
    plot_no=None,
    zone=None,
    reason=None,
):
    name = _clean(name, field="Project Location", required=True)
    user = frappe.session.user
    previous_scope = frappe.db.get_value(LOCATION_DOCTYPE, name, ["project", "boq_header"], as_dict=True)
    if not previous_scope:
        frappe.throw(_("Project Location {0} does not exist.").format(name), frappe.DoesNotExistError)
    pre_access = _access_signature(previous_scope["project"], [previous_scope["boq_header"]], user)
    access.assert_location_write(name)
    stored = _lock_location(name)
    if (
        stored.get("project") != previous_scope["project"]
        or stored.get("boq_header") != previous_scope["boq_header"]
    ):
        frappe.throw(
            _("This unit changed while you were editing it. Reload and retry the operation."),
            frappe.ValidationError,
        )
    access.clear_request_cache()
    post_access = _access_signature(stored.get("project"), [stored.get("boq_header")], user, locking=True)
    if post_access != pre_access or not post_access[0][1]:
        frappe.throw(_("Not permitted."), frappe.PermissionError)
    # for_update=True loads the current committed row; a plain get_doc here
    # would return the transaction's pre-lock snapshot and could overwrite a
    # concurrent label edit.
    doc = frappe.get_doc(LOCATION_DOCTYPE, name, for_update=True)
    changes = {}
    values = {
        "title_en": title_en,
        "title_ar": title_ar,
        "actual_villa_no": actual_villa_no,
        "plot_no": plot_no,
        "zone": zone,
    }
    for field, value in values.items():
        if value is None:
            continue
        label = field.replace("_", " ").title()
        cleaned = _clean(value, field=label, required=field.startswith("title_"))
        if str(doc.get(field) or "") != cleaned:
            changes[field] = {"old": doc.get(field) or "", "new": cleaned}
            doc.set(field, cleaned)
    if not changes:
        return {"updated": False, "name": name, "project": stored.get("project"), "changes": {}}
    doc.flags.fd21_audit_reason = _clean(reason, field="Reason", max_length=rules.MAX_REASON_LENGTH)
    doc.flags.fd21_audit_action = "Label Updated"
    doc.save()
    return {"updated": True, "name": name, "project": stored.get("project"), "changes": changes}


def correct_unused_location(name, boq_header=None, location_code=None, reason=None):
    name = _clean(name, field="Project Location", required=True)
    reason = _clean(reason, field="Reason", required=True, max_length=rules.MAX_REASON_LENGTH)
    requested_header = _clean(boq_header, field="BOQ Header")
    user = frappe.session.user
    previous_scope = frappe.db.get_value(LOCATION_DOCTYPE, name, ["project", "boq_header"], as_dict=True)
    if not previous_scope:
        frappe.throw(_("Project Location {0} does not exist.").format(name), frappe.DoesNotExistError)
    pre_project = previous_scope["project"]
    pre_old_header = previous_scope["boq_header"]
    pre_new_header = requested_header or pre_old_header
    pre_access = _access_signature(pre_project, [pre_old_header, pre_new_header], user)
    access.assert_location_write(name)
    access.assert_header_roster_write(pre_project, [pre_old_header, pre_new_header])
    stored = _lock_location(name, destination=requested_header)
    project = stored.get("project")
    old_header = stored.get("boq_header")
    old_code = stored.get("location_code")
    if project != pre_project or old_header != pre_old_header:
        frappe.throw(
            _("This unit changed while you were editing it. Reload and retry the operation."),
            frappe.ValidationError,
        )
    new_header = requested_header or old_header
    new_code = _clean(location_code, field="Location Code") or old_code
    header_facts(project, new_header)
    # Both affected headers are locked (sorted) before reference sources, then
    # authority is rechecked on the current rows before anything is written.
    locked_headers = _lock_headers_sorted(project, [old_header, new_header])
    if cint(stored.get("is_referenced")) or derive_reference_status(name, locking=True):
        frappe.throw(
            _("A referenced unit cannot change identity. Create a distinct replacement identity."),
            frappe.ValidationError,
        )
    doc = frappe.get_doc(LOCATION_DOCTYPE, name, for_update=True)
    access.clear_request_cache()
    post_access = _access_signature(project, [old_header, new_header], user, locking=True)
    if post_access != pre_access or not all(item[1] for item in post_access):
        frappe.throw(_("Not permitted."), frappe.PermissionError)
    if locked_headers.get(old_header, {}).get("project") != project:
        frappe.throw(_("BOQ Header does not belong to the selected Project."), frappe.ValidationError)
    if new_header == old_header and new_code == doc.location_code:
        return {
            "updated": False,
            "name": name,
            "before": {"boq_header": old_header, "location_code": doc.location_code},
            "after": {"boq_header": new_header, "location_code": new_code},
        }
    assert_code_available(project, rules.normalize_location_code(new_code), exclude=name)
    with governed_identity_change():
        doc.boq_header = new_header
        doc.location_code = new_code
        doc.identity_version = cint(doc.identity_version) + 1
        doc.last_identity_change_by = frappe.session.user
        doc.last_identity_change_on = now_datetime()
        doc.last_identity_change_reason = reason
        doc.flags.fd21_audit_reason = reason
        doc.flags.fd21_audit_action = "Identity Corrected"
        doc.save()
    return {
        "updated": True,
        "name": name,
        "before": {"boq_header": old_header, "location_code": old_code},
        "after": {"boq_header": new_header, "location_code": new_code},
    }


def deactivate_project_location(name, reason=None, effective_to=None):
    name = _clean(name, field="Project Location", required=True)
    user = frappe.session.user
    previous_scope = frappe.db.get_value(LOCATION_DOCTYPE, name, ["project", "boq_header"], as_dict=True)
    if not previous_scope:
        frappe.throw(_("Project Location {0} does not exist.").format(name), frappe.DoesNotExistError)
    pre_access = _access_signature(previous_scope["project"], [previous_scope["boq_header"]], user)
    access.assert_location_write(name)
    stored = _lock_location(name)
    if (
        stored.get("project") != previous_scope["project"]
        or stored.get("boq_header") != previous_scope["boq_header"]
    ):
        frappe.throw(
            _("This unit changed while you were editing it. Reload and retry the operation."),
            frappe.ValidationError,
        )
    access.clear_request_cache()
    post_access = _access_signature(stored.get("project"), [stored.get("boq_header")], user, locking=True)
    if post_access != pre_access or not post_access[0][1]:
        frappe.throw(_("Not permitted."), frappe.PermissionError)
    doc = frappe.get_doc(LOCATION_DOCTYPE, name, for_update=True)
    if doc.status == "Inactive":
        return {"updated": False, "name": name, "status": "Inactive"}
    reason = _clean(reason, field="Reason", required=True, max_length=rules.MAX_REASON_LENGTH)
    end_date = _clean_date(effective_to, field="Effective To") or nowdate()
    if doc.effective_from and end_date < doc.effective_from:
        frappe.throw(_("Effective To cannot be before Effective From."), frappe.ValidationError)
    doc.status = "Inactive"
    doc.effective_to = end_date
    doc.deactivated_by = frappe.session.user
    doc.deactivated_on = now_datetime()
    doc.deactivation_reason = reason
    doc.flags.fd21_audit_reason = reason
    doc.flags.fd21_audit_action = "Deactivated"
    with governed_deactivation():
        doc.save()
    return {"updated": True, "name": name, "status": "Inactive", "effective_to": end_date}


def assert_code_available(project: str, normalized_code: str, *, exclude: str | None = None):
    if not normalized_code:
        frappe.throw(_("Location Code is required."), frappe.ValidationError)
    filters = {"project": project, "normalized_location_code": normalized_code}
    if exclude:
        filters["name"] = ["!=", exclude]
    if frappe.db.exists(LOCATION_DOCTYPE, filters):
        frappe.throw(_("This location code is already used in the project."), frappe.ValidationError)


def _history_query(query: str, values, *, locking: bool):
    if locking:
        return current_boq_sql(query + " FOR UPDATE", values, as_dict=True)
    return frappe.db.sql(query, values, as_dict=True)


def detect_governed_location_history(
    project: str,
    boq_header: str,
    *,
    locking: bool = False,
    roster: list[dict] | None = None,
) -> tuple[bool | None, str | None]:
    """Detect persisted governed location use for one header.

    Roster setup alone is not history. Missing F2-F4 tables/columns are skipped;
    any failure to read an existing source returns ``None`` (unknown) so writes
    fail closed pending review.

    ``locking=True`` uses locking reads and must only be called while holding
    the canonical project/location/header locks. A plain read after those locks
    would still return the transaction's original REPEATABLE READ snapshot and
    could miss a concurrent reference that occurred after the preview.
    """
    try:
        if roster is not None:
            if any(cint(row.get("is_referenced")) and row.get("boq_header") == boq_header for row in roster):
                return True, None
        else:
            rows = _history_query(
                "SELECT 1 FROM `tabProject Location` WHERE `project` = %s "
                "AND `boq_header` = %s AND `is_referenced` = 1 LIMIT 1",
                (project, boq_header),
                locking=locking,
            )
            if rows:
                return True, None
        if frappe.db.table_exists("Location Plan Standard"):
            rows = _history_query(
                "SELECT 1 FROM `tabLocation Plan Standard` WHERE `boq_header` = %s "
                "AND `status` = 'Approved' LIMIT 1",
                (boq_header,),
                locking=locking,
            )
            if rows:
                return True, None
        if frappe.db.table_exists("Location Unit Exception"):
            rows = _history_query(
                "SELECT 1 FROM `tabLocation Unit Exception` WHERE `boq_header` = %s "
                "AND `status` = 'Applied' LIMIT 1",
                (boq_header,),
                locking=locking,
            )
            if rows:
                return True, None
        if frappe.db.table_exists("Progress Measurement Line") and frappe.db.has_column(
            "Progress Measurement Line", "project_location"
        ):
            rows = _history_query(
                "SELECT 1 FROM `tabProgress Measurement Line` line "
                "INNER JOIN `tabProgress Measurement` pm ON pm.`name` = line.`parent` "
                "WHERE pm.`boq_header` = %s AND line.`project_location` IS NOT NULL "
                "AND line.`project_location` != '' "
                "AND COALESCE(pm.`status`, '') NOT IN ('Rejected', 'Cancelled') LIMIT 1",
                (boq_header,),
                locking=locking,
            )
            if rows:
                return True, None
        if frappe.db.table_exists("IPC Measurement Snapshot") and frappe.db.has_column(
            "IPC Measurement Snapshot", "project_location"
        ):
            rows = _history_query(
                "SELECT 1 FROM `tabIPC Measurement Snapshot` snap "
                "INNER JOIN `tabIPC Calculation` ipc ON ipc.`name` = snap.`parent` "
                "WHERE ipc.`boq_header` = %s AND snap.`project_location` IS NOT NULL "
                "AND snap.`project_location` != '' LIMIT 1",
                (boq_header,),
                locking=locking,
            )
            if rows:
                return True, None
        return False, None
    except Exception as exc:  # fail closed: unknown history blocks writes
        frappe.log_error(
            title="FD-21 location history check failed",
            message=f"{boq_header}: {type(exc).__name__}: {exc}",
        )
        return None, f"{type(exc).__name__}: {exc}"


def _policy_withdrawn_after_use(boq_header: str, *, locking: bool = False) -> bool:
    if not frappe.db.table_exists("Location Measurement Policy"):
        return False
    if locking:
        rows = current_boq_sql(
            "SELECT `status` FROM `tabLocation Measurement Policy` WHERE `boq_header` = %s "
            "ORDER BY `name` ASC FOR UPDATE",
            (boq_header,),
            as_dict=True,
        )
        if not rows:
            return False
        statuses = {row.get("status") for row in rows}
        # A Draft-only row is a pending proposal, not a withdrawn policy. Only
        # approved history (Active/Superseded) with no Active row means the
        # governing policy was withdrawn after governed use.
        return "Superseded" in statuses and "Active" not in statuses
    if not frappe.db.exists("Location Measurement Policy", {"boq_header": boq_header}):
        return False
    if not frappe.db.exists(
        "Location Measurement Policy", {"boq_header": boq_header, "status": "Superseded"}
    ):
        return False
    return not frappe.db.exists("Location Measurement Policy", {"boq_header": boq_header, "status": "Active"})


def _resolve_state_from_facts(
    project: str,
    boq_header: str,
    facts: dict,
    site_flag: bool,
    roster: list[dict] | None,
    *,
    locking: bool,
) -> dict:
    header_switch = bool(facts["roster_enabled"])
    history, error = detect_governed_location_history(project, boq_header, locking=locking, roster=roster)
    withdrawn = _policy_withdrawn_after_use(boq_header, locking=locking) if history else False
    state = rules.resolve_operating_state(
        site_flag=site_flag,
        header_switch=header_switch,
        history=bool(history),
        policy_withdrawn=withdrawn,
        history_error=error is not None,
    )
    return {
        "state": state,
        "project": project,
        "boq_header": boq_header,
        "site_flag": site_flag,
        "header_switch": header_switch,
        "history": bool(history),
        "history_error": error,
        "policy_withdrawn": withdrawn,
    }


def resolve_location_operating_state(project: str, boq_header: str, *, locking: bool = False) -> dict:
    """Resolve the FD-21 operating state, optionally through current locking reads.

    ``locking=True`` is used by F3 acceptance after the canonical locks are
    held so a switch/history/policy change committed while waiting is visible
    under REPEATABLE READ.
    """
    if locking:
        project_row = _lock_project_row(project)
        site_flag = _lock_site_flag()
        header_rows = _lock_header_rows([boq_header])
        header_row = header_rows.get(boq_header)
        if not header_row:
            frappe.throw(_("BOQ Header {0} does not exist.").format(boq_header), frappe.DoesNotExistError)
        if header_row.get("project") != project:
            frappe.throw(_("BOQ Header does not belong to the selected Project."), frappe.ValidationError)
        fact = _header_fact_dict(project, boq_header, header_row)
        fact["company"] = project_row.get("company")
        fact["cost_center"] = project_row.get("cost_center")
        return _resolve_state_from_facts(
            fact["project"],
            fact["name"],
            fact,
            site_flag,
            roster=None,
            locking=True,
        )
    facts = header_facts(project, boq_header)
    site_flag = bool(is_enabled("enable_project_locations"))
    return _resolve_state_from_facts(
        facts["project"],
        facts["name"],
        facts,
        site_flag,
        roster=None,
        locking=False,
    )


def assert_new_location_work_allowed(
    project: str,
    boq_header: str,
    boq_item: str | None = None,
    boq_item_stage: str | None = None,
    *,
    locking: bool = False,
) -> dict:
    """Guard for FD-21 writes with an optional post-lock current recheck.

    ``locking=True`` re-reads the site flag, header switch and persisted history
    through locking reads so a switch/history change committed while waiting is
    not hidden by the transaction's older REPEATABLE READ snapshot.
    """
    if locking:
        project_row = _lock_project_row(project)
        site_flag = _lock_site_flag()
        header_rows = _lock_header_rows([boq_header])
        header_row = header_rows.get(boq_header)
        if not header_row:
            frappe.throw(_("BOQ Header {0} does not exist.").format(boq_header), frappe.DoesNotExistError)
        if header_row.get("project") != project:
            frappe.throw(_("BOQ Header does not belong to the selected Project."), frappe.ValidationError)
        fact = _header_fact_dict(project, boq_header, header_row)
        fact["company"] = project_row.get("company")
        fact["cost_center"] = project_row.get("cost_center")
        state = _resolve_state_from_facts(project, boq_header, fact, site_flag, None, locking=True)
    else:
        state = resolve_location_operating_state(project, boq_header)
    if state["state"] == "suspended":
        frappe.throw(
            _(
                "Project Locations are suspended for this BOQ Header. Scoped history is readable, "
                "but new location work is blocked."
            ),
            frappe.ValidationError,
        )
    if state["state"] == "unknown":
        frappe.throw(
            _("Location history could not be determined; new location work is blocked pending review."),
            frappe.ValidationError,
        )
    if state["state"] != "enabled":
        frappe.throw(_("Project Locations are disabled for this BOQ Header."), frappe.ValidationError)
    return state


def _item_has_location_history(
    boq_header: str, boq_item: str, boq_item_stage: str | None, *, locking: bool = False
) -> bool | None:
    checked_any = False
    try:
        if frappe.db.table_exists("Progress Measurement Line") and frappe.db.has_column(
            "Progress Measurement Line", "project_location"
        ):
            checked_any = True
            if locking:
                params = [boq_item]
                stage_clause = ""
                if boq_item_stage:
                    stage_clause = " AND `boq_item_stage` = %s"
                    params.append(boq_item_stage)
                rows = current_boq_sql(
                    "SELECT 1 FROM `tabProgress Measurement Line` "
                    "WHERE `parenttype` = 'Progress Measurement' AND `boq_item` = %s "
                    "AND `project_location` IS NOT NULL AND `project_location` != ''"
                    + stage_clause
                    + " LIMIT 1 FOR UPDATE",
                    tuple(params),
                    as_dict=True,
                )
                if rows:
                    return True
            else:
                filters = {
                    "parenttype": "Progress Measurement",
                    "boq_item": boq_item,
                    "project_location": ["!=", ""],
                }
                if boq_item_stage:
                    filters["boq_item_stage"] = boq_item_stage
                if frappe.db.exists("Progress Measurement Line", filters):
                    return True
        if frappe.db.table_exists("Location Unit Exception Line"):
            checked_any = True
            if locking:
                params = [boq_item]
                stage_clause = ""
                if boq_item_stage:
                    stage_clause = " AND parent.`boq_item_stage` = %s"
                    params.append(boq_item_stage)
                rows = current_boq_sql(
                    "SELECT 1 FROM `tabLocation Unit Exception Line` line "
                    "INNER JOIN `tabLocation Unit Exception` parent ON parent.`name` = line.`parent` "
                    "WHERE line.`parenttype` = 'Location Unit Exception' AND parent.`boq_item` = %s"
                    + stage_clause
                    + " LIMIT 1 FOR UPDATE",
                    tuple(params),
                    as_dict=True,
                )
                if rows:
                    return True
            else:
                parents = frappe.get_all(
                    "Location Unit Exception",
                    filters={
                        "boq_item": boq_item,
                        **({"boq_item_stage": boq_item_stage} if boq_item_stage else {}),
                    },
                    pluck="name",
                    limit_page_length=0,
                )
                if parents:
                    rows = frappe.db.sql(
                        "SELECT 1 FROM `tabLocation Unit Exception Line` "
                        "WHERE `parenttype` = 'Location Unit Exception' AND `parent` IN %s LIMIT 1",
                        (tuple(parents),),
                    )
                    if rows:
                        return True
        if frappe.db.table_exists("Location Plan Standard"):
            checked_any = True
            if locking:
                if boq_item_stage:
                    rows = current_boq_sql(
                        "SELECT 1 FROM `tabLocation Plan Standard` WHERE `boq_header` = %s "
                        "AND `boq_item` = %s AND `boq_item_stage` = %s AND `status` = 'Approved' "
                        "LIMIT 1 FOR UPDATE",
                        (boq_header, boq_item, boq_item_stage),
                        as_dict=True,
                    )
                else:
                    rows = current_boq_sql(
                        "SELECT 1 FROM `tabLocation Plan Standard` WHERE `boq_header` = %s "
                        "AND `boq_item` = %s AND `status` = 'Approved' LIMIT 1 FOR UPDATE",
                        (boq_header, boq_item),
                        as_dict=True,
                    )
                if rows:
                    return True
            else:
                filters = {"boq_header": boq_header, "boq_item": boq_item, "status": "Approved"}
                if boq_item_stage:
                    filters["boq_item_stage"] = boq_item_stage
                if frappe.db.exists("Location Plan Standard", filters):
                    return True
        if not checked_any:
            # No F2-F4 item-level source exists in this deployment; the header
            # already shows governed history, so item scope is indeterminate.
            return None
        return False
    except Exception as exc:
        frappe.log_error(
            title="FD-21 item location history check failed",
            message=f"{boq_item}: {type(exc).__name__}: {exc}",
        )
        return None


def assert_aggregate_fallback_allowed(
    project: str,
    boq_header: str,
    boq_item: str | None = None,
    boq_item_stage: str | None = None,
    *,
    locking: bool = False,
) -> dict:
    """F1 state contract for F3-F4 aggregate/measurement write boundaries."""
    state = resolve_location_operating_state(project, boq_header, locking=locking)
    if state["state"] == "disabled":
        return state
    if state["state"] == "unknown":
        frappe.throw(
            _("Location history could not be determined; writes are blocked pending review."),
            frappe.ValidationError,
        )
    if state["state"] == "enabled":
        return state
    if not boq_item:
        frappe.throw(
            _("Project Locations are suspended for this BOQ Header; aggregate fallback is blocked."),
            frappe.ValidationError,
        )
    history = _item_has_location_history(boq_header, boq_item, boq_item_stage, locking=locking)
    if history is None:
        frappe.throw(
            _("Location history could not be determined for this item; writes are blocked pending review."),
            frappe.ValidationError,
        )
    if history:
        frappe.throw(
            _(
                "This item has governed location history; aggregate fallback is blocked while "
                "Project Locations are suspended."
            ),
            frappe.ValidationError,
        )
    return state


def assert_unit_matches_header(location: str, boq_header: str) -> dict:
    """Reject wrong-model selections and inactive units (F3+ write boundary)."""
    row = frappe.db.get_value(
        LOCATION_DOCTYPE, location, ["name", "project", "boq_header", "status"], as_dict=True
    )
    if not row:
        frappe.throw(_("Project Location {0} does not exist.").format(location), frappe.DoesNotExistError)
    if row.get("boq_header") != boq_header:
        frappe.throw(_("The selected unit belongs to a different BOQ Header/model."), frappe.ValidationError)
    if row.get("status") != "Active":
        frappe.throw(_("The selected unit is inactive."), frappe.ValidationError)
    return row


def write_audit_row(
    *,
    project_location: str,
    project: str,
    boq_header: str,
    action: str,
    fieldname: str = "",
    old_value: str = "",
    new_value: str = "",
    reason: str = "",
):
    frappe.get_doc(
        {
            "doctype": AUDIT_DOCTYPE,
            "project_location": project_location,
            "project": project,
            "boq_header": boq_header,
            "action": action,
            "fieldname": fieldname,
            "old_value": str(old_value or "")[:1000],
            "new_value": str(new_value or "")[:1000],
            "reason": str(reason or "")[: rules.MAX_REASON_LENGTH],
            "changed_by": frappe.session.user,
            "changed_on": now_datetime(),
        }
    ).insert(ignore_permissions=True)


def mark_location_referenced(name: str, reason: str = "") -> bool:
    """Persist the reference marker once the unit is used by governed work."""
    name = _clean(name, field="Project Location", required=True)
    row = _lock_location(name)
    if cint(row.get("is_referenced")):
        return False
    with governed_reference_update(name):
        frappe.db.set_value(LOCATION_DOCTYPE, name, "is_referenced", 1)
    write_audit_row(
        project_location=name,
        project=row.get("project"),
        boq_header=row.get("boq_header"),
        action="Referenced",
        fieldname="is_referenced",
        old_value="0",
        new_value="1",
        reason=reason,
    )
    return True


def _reference_source_exists(doctype: str, filters: dict, *, locking: bool) -> bool:
    if not frappe.db.table_exists(doctype):
        return False
    if locking:
        conditions = " AND ".join(f"`{field}` = %s" for field in filters)
        rows = current_boq_sql(
            f"SELECT 1 FROM `tab{doctype}` WHERE {conditions} LIMIT 1 FOR UPDATE",
            tuple(filters.values()),
            as_dict=True,
        )
        return bool(rows)
    return bool(frappe.db.exists(doctype, filters))


def derive_reference_status(name: str, *, locking: bool = False) -> bool:
    """Server-derived reference status from the marker and available sources.

    ``locking=True`` is used by destructive/identity guards while holding the
    canonical locks so a concurrent reference committed after the preview is
    visible instead of being hidden by the older REPEATABLE READ snapshot.
    """
    if locking:
        # Called only from flows that already hold the document row lock and
        # the header lock; do not invert project -> location ordering here.
        row = lock_location_row_for_delete(name)
    else:
        row = frappe.db.get_value(
            LOCATION_DOCTYPE, name, ["project", "boq_header", "is_referenced"], as_dict=True
        )
    if not row:
        return False
    if cint(row.get("is_referenced")):
        return True
    try:
        used = False
        if frappe.db.table_exists("Progress Measurement Line") and frappe.db.has_column(
            "Progress Measurement Line", "project_location"
        ):
            used = _reference_source_exists(
                "Progress Measurement Line", {"project_location": name}, locking=locking
            )
        if not used:
            used = _reference_source_exists(
                "Location Unit Exception Line", {"project_location": name}, locking=locking
            )
        if not used:
            used = _reference_source_exists(
                "Location Plan Standard Unit", {"project_location": name}, locking=locking
            )
        if (
            not used
            and frappe.db.table_exists("IPC Measurement Snapshot")
            and frappe.db.has_column("IPC Measurement Snapshot", "project_location")
        ):
            used = _reference_source_exists(
                "IPC Measurement Snapshot", {"project_location": name}, locking=locking
            )
        if used and not locking:
            # A locking guard is already refusing the operation; persisting the
            # marker here would invert the canonical project -> location lock
            # order while the document row lock is held by the save flow.
            mark_location_referenced(name, reason=_("Derived from existing work references"))
        return bool(used)
    except Exception as exc:
        frappe.log_error(
            title="FD-21 reference status check failed",
            message=f"{name}: {type(exc).__name__}: {exc}",
        )
        # Unknown reference state must behave as referenced for destructive guards.
        return True
