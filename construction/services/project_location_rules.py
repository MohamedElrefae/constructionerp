"""Pure FD-21 Project Location rules.

This module deliberately imports nothing from Frappe. It owns the deterministic
parts of roster setup -- code normalization, generated/imported row
canonicalization, preview classification, roster fingerprints, lock ordering,
access decisions and operating-state resolution -- so the offline suite can
exercise the real production rules without a database.

The database-facing service (``project_locations``) and resolver
(``project_location_access``) call these helpers; controllers must not
duplicate the rules.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import date

LOCATION_STATUSES = ("Active", "Inactive")
MAX_ROWS = 1000
MAX_TEXT_LENGTH = 140
MAX_REASON_LENGTH = 1000
MAX_CONTENT_BYTES = 1024 * 1024
MAX_HEADERS = 10

WRITE_PTYPES = frozenset({"write", "create", "delete", "submit", "cancel", "amend"})

READ_ROLES = frozenset(
    {
        "Project Manager",
        "Site Engineer",
        "QS Engineer",
        "Construction Owner",
        "Contracts Manager",
        "Accountant",
        "Accounts Manager",
        "Read-Only",
        "System Manager",
    }
)
WRITE_ROLES = frozenset({"Project Manager", "Construction Owner", "System Manager"})
# Roles that must retain the complete BOQ Header read scope (FD21-REV-03).
# Read-Only is included so the list/direct/query boundaries agree: a partial
# villa assignment on any whole-header role fails closed instead of silently
# under-reporting cutoff totals.
FULL_HEADER_ROLES = frozenset(
    {
        "Project Manager",
        "QS Engineer",
        "Construction Owner",
        "Contracts Manager",
        "Accountant",
        "Accounts Manager",
        "Read-Only",
        "System Manager",
    }
)
SITE_SCOPED_ROLES = frozenset({"Site Engineer"})

KNOWN_IMPORT_COLUMNS = frozenset(
    {
        "boq_header",
        "location_code",
        "actual_villa_no",
        "plot_no",
        "zone",
        "title_en",
        "title_ar",
        "status",
        "effective_from",
        "effective_to",
    }
)
_UPLOAD_COLUMN_ALIASES = {
    "boq header": "boq_header",
    "location code": "location_code",
    "actual villa no": "actual_villa_no",
    "villa no": "actual_villa_no",
    "plot no": "plot_no",
    "title en": "title_en",
    "title ar": "title_ar",
    "effective from": "effective_from",
    "effective to": "effective_to",
}

_CONTROL_RE = re.compile("[\x00-\x1f\x7f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_TEMPLATE_TOKEN_RE = re.compile(r"\{([a-z_]+)\}")
_TEMPLATE_TOKENS = frozenset({"code", "seq", "prefix", "villa", "plot", "number"})

# Facts that must stay stable for a confirmed preview to remain valid.
_IDENTITY_FACTS = (
    "boq_header",
    "actual_villa_no",
    "plot_no",
    "zone",
    "title_en",
    "title_ar",
    "status",
    "effective_from",
    "effective_to",
)


class LocationRuleError(Exception):
    """Deterministic rule refusal with a stable machine code."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


def normalize_location_code(value) -> str:
    """Canonical duplicate guard: server-side ``strip().lower()``."""
    return str(value or "").strip().lower()


def clean_text(
    value,
    *,
    field: str,
    required: bool = False,
    max_length: int = MAX_TEXT_LENGTH,
) -> str:
    text = "" if value is None else str(value).strip()
    if not text:
        if required:
            raise LocationRuleError("required", f"{field} is required.")
        return ""
    if _CONTROL_RE.search(text):
        raise LocationRuleError("control_characters", f"{field} contains rejected control characters.")
    if len(text) > max_length:
        raise LocationRuleError("too_long", f"{field} must be at most {max_length} characters.")
    return text


def validate_effective_window(effective_from, effective_to) -> None:
    def as_text(value) -> str:
        isoformat = getattr(value, "isoformat", None)
        return (isoformat()[:10] if callable(isoformat) else str(value or "")).strip()

    start, end = as_text(effective_from), as_text(effective_to)
    for label, value in (("Effective From", start), ("Effective To", end)):
        if not value:
            continue
        try:
            date.fromisoformat(value)
        except ValueError as exc:
            raise LocationRuleError("invalid_date", f"{label} must be an ISO date (YYYY-MM-DD).") from exc
    if start and end and start > end:
        raise LocationRuleError("invalid_window", "Effective From cannot be after Effective To.")


def _canonical_date(value, field: str) -> str:
    text = clean_text(value, field=field)
    if not text:
        return ""
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as exc:
        raise LocationRuleError("invalid_date", f"{field} must be an ISO date (YYYY-MM-DD).") from exc


def canonical_date(value, field: str) -> str:
    """Public ISO-date boundary used by the service and controllers."""
    return _canonical_date(value, field)


def _canonical_status(value) -> str:
    text = clean_text(value, field="Status") or "Active"
    if text not in LOCATION_STATUSES:
        raise LocationRuleError("invalid_status", "Status must be Active or Inactive.")
    return text


def canonical_row(
    raw,
    *,
    project: str = "",
    default_boq_header: str = "",
    allow_inactive: bool = False,
) -> dict:
    """Canonicalize one import/generated row.

    Labels default to the location code so a generated roster is immediately
    usable; operators edit the bilingual labels afterwards without changing
    identity. New rows must be Active so deactivation always leaves an audit
    trail (import never reactivates or creates silent inactive units).
    """
    if not isinstance(raw, dict):
        raise LocationRuleError("invalid_row", "Each roster row must be an object.")
    normalized_raw = {}
    for key, value in raw.items():
        column = str(key or "").strip().lower().replace("-", " ").replace("_", " ")
        column = _UPLOAD_COLUMN_ALIASES.get(column, column.replace(" ", "_"))
        if column not in KNOWN_IMPORT_COLUMNS:
            raise LocationRuleError("unknown_column", f"Unknown roster column: {key}.")
        if column in normalized_raw:
            raise LocationRuleError("duplicate_column", f"Duplicate roster column: {key}.")
        normalized_raw[column] = value

    code = clean_text(normalized_raw.get("location_code"), field="Location Code", required=True)
    normalized_code = normalize_location_code(code)
    if not normalized_code:
        raise LocationRuleError("required", "Location Code is required.")

    boq_header = clean_text(
        normalized_raw.get("boq_header") or default_boq_header,
        field="BOQ Header",
        required=True,
    )
    title_en = clean_text(normalized_raw.get("title_en") or "", field="Title En") or code
    title_ar = clean_text(normalized_raw.get("title_ar") or "", field="Title Ar") or code
    status = _canonical_status(normalized_raw.get("status"))
    if status != "Active" and not allow_inactive:
        raise LocationRuleError(
            "inactive_new_row",
            "New roster units must be Active; create then deactivate to keep an audit trail.",
        )
    effective_from = _canonical_date(normalized_raw.get("effective_from"), "Effective From")
    effective_to = _canonical_date(normalized_raw.get("effective_to"), "Effective To")
    validate_effective_window(effective_from, effective_to)

    return {
        "project": clean_text(project, field="Project"),
        "boq_header": boq_header,
        "location_code": code,
        "normalized_location_code": normalized_code,
        "actual_villa_no": clean_text(normalized_raw.get("actual_villa_no"), field="Actual Villa No"),
        "plot_no": clean_text(normalized_raw.get("plot_no"), field="Plot No"),
        "zone": clean_text(normalized_raw.get("zone"), field="Zone"),
        "title_en": title_en,
        "title_ar": title_ar,
        "status": status,
        "effective_from": effective_from,
        "effective_to": effective_to,
    }


def render_label_template(template: str, values: dict, *, field: str) -> str:
    pattern = clean_text(template, field=field) or "{code}"
    unknown = sorted(set(_TEMPLATE_TOKEN_RE.findall(pattern)) - _TEMPLATE_TOKENS)
    if unknown:
        raise LocationRuleError("unknown_template_token", f"{field} uses unknown token: {unknown[0]}")
    try:
        rendered = pattern.format(**values)
    except (KeyError, IndexError, ValueError) as exc:
        raise LocationRuleError("invalid_template", f"{field} is not a valid label template.") from exc
    return clean_text(rendered, field=field, required=True)


def build_generated_rows(
    *,
    project: str,
    boq_header: str,
    prefix: str,
    start_number,
    end_number,
    code_padding=3,
    actual_villa_start=None,
    plot_start=None,
    zone: str = "",
    effective_from: str = "",
    effective_to: str = "",
    title_en_template: str = "{code}",
    title_ar_template: str = "{code}",
) -> dict:
    """Build the deterministic generated roster without writing anything."""
    project = clean_text(project, field="Project", required=True)
    boq_header = clean_text(boq_header, field="BOQ Header", required=True)
    prefix = clean_text(prefix, field="Model Prefix", required=True, max_length=40)
    try:
        start = int(start_number)
        end = int(end_number)
        padding = int(code_padding)
    except (TypeError, ValueError) as exc:
        raise LocationRuleError("invalid_sequence", "Sequence values must be whole numbers.") from exc
    if start < 1 or end < 1 or end < start:
        raise LocationRuleError("invalid_sequence", "End Number must be at least Start Number (1 or more).")
    if padding < 1 or padding > 8:
        raise LocationRuleError("invalid_padding", "Code Padding must be between 1 and 8.")
    count = end - start + 1
    if count > MAX_ROWS:
        raise LocationRuleError("too_many_rows", f"A roster batch may contain at most {MAX_ROWS} rows.")

    villa_start = _optional_int(actual_villa_start, "Actual Villa Start")
    plot_start_value = _optional_int(plot_start, "Plot Start")
    effective_from = _canonical_date(effective_from, "Effective From")
    effective_to = _canonical_date(effective_to, "Effective To")
    validate_effective_window(effective_from, effective_to)
    zone = clean_text(zone, field="Zone")

    rows = []
    seen = set()
    for offset, sequence in enumerate(range(start, end + 1)):
        number = str(sequence).zfill(padding)
        code = f"{prefix}-{number}" if not prefix.endswith("-") else f"{prefix}{number}"
        normalized = normalize_location_code(code)
        if normalized in seen:
            raise LocationRuleError("duplicate_code", f"Generated code repeats: {code}.")
        seen.add(normalized)
        values = {
            "code": code,
            "seq": sequence,
            "number": number,
            "prefix": prefix,
            "villa": villa_start + offset if villa_start is not None else "",
            "plot": plot_start_value + offset if plot_start_value is not None else "",
        }
        rows.append(
            {
                "project": project,
                "boq_header": boq_header,
                "location_code": code,
                "normalized_location_code": normalized,
                "actual_villa_no": str(values["villa"]) if values["villa"] != "" else "",
                "plot_no": str(values["plot"]) if values["plot"] != "" else "",
                "zone": zone,
                "title_en": render_label_template(title_en_template, values, field="Title En Template"),
                "title_ar": render_label_template(title_ar_template, values, field="Title Ar Template"),
                "status": "Active",
                "effective_from": effective_from,
                "effective_to": effective_to,
            }
        )
    return {
        "project": project,
        "operation": "generate",
        "headers": [boq_header],
        "rows": rows,
        "settings": {
            "prefix": prefix,
            "start_number": start,
            "end_number": end,
            "code_padding": padding,
            "actual_villa_start": villa_start,
            "plot_start": plot_start_value,
            "zone": zone,
            "effective_from": effective_from,
            "effective_to": effective_to,
            "title_en_template": clean_text(title_en_template, field="Title En Template"),
            "title_ar_template": clean_text(title_ar_template, field="Title Ar Template"),
        },
    }


def _optional_int(value, field: str):
    if value in (None, ""):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise LocationRuleError("invalid_number", f"{field} must be a whole number.") from exc
    if number < 0:
        raise LocationRuleError("invalid_number", f"{field} must not be negative.")
    return number


def _decode_content(content) -> str:
    if isinstance(content, bytes):
        try:
            content = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise LocationRuleError("invalid_encoding", "Roster files must be UTF-8 encoded.") from exc
    if not isinstance(content, str):
        raise LocationRuleError("invalid_content", "Roster content must be text.")
    if len(content.encode("utf-8")) > MAX_CONTENT_BYTES:
        raise LocationRuleError(
            "content_too_large", f"Roster content exceeds the {MAX_CONTENT_BYTES // 1024} KiB limit."
        )
    if "\x00" in content:
        raise LocationRuleError("invalid_content", "Roster content contains a NUL byte.")
    return content


def parse_import_content(content, file_format: str) -> list[dict]:
    """Parse bounded CSV/JSON roster content into raw row dicts."""
    text = _decode_content(content)
    fmt = clean_text(file_format, field="File Format").lower()
    if fmt in ("csv", "text/csv"):
        return _parse_csv(text)
    if fmt in ("json", "application/json"):
        return _parse_json(text)
    raise LocationRuleError("invalid_format", "File Format must be CSV or JSON.")


def _parse_csv(text: str) -> list[dict]:
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise LocationRuleError("empty_file", "The CSV file has no header row.")
    seen_headers = set()
    for name in reader.fieldnames:
        normalized = str(name or "").strip().lower()
        if not normalized:
            raise LocationRuleError("invalid_header", "Every CSV column must have a name.")
        if normalized in seen_headers:
            raise LocationRuleError("duplicate_column", f"Duplicate CSV column: {name}.")
        seen_headers.add(normalized)
    rows = []
    for index, raw in enumerate(reader, start=1):
        if index > MAX_ROWS:
            raise LocationRuleError("too_many_rows", f"A roster batch may contain at most {MAX_ROWS} rows.")
        if raw is None:
            continue
        if all(not str(value or "").strip() for value in raw.values()):
            continue
        rows.append({key: value for key, value in raw.items() if key is not None})
    if not rows:
        raise LocationRuleError("empty_file", "The roster file contains no data rows.")
    return rows


def _parse_json(text: str) -> list[dict]:
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise LocationRuleError("invalid_json", "The roster JSON is not valid.") from exc
    if isinstance(payload, dict):
        if set(payload) - {"rows"}:
            raise LocationRuleError("invalid_json", "JSON roster objects may only contain a rows array.")
        payload = payload.get("rows")
    if not isinstance(payload, list):
        raise LocationRuleError("invalid_json", "JSON roster content must be an array of rows.")
    if not payload:
        raise LocationRuleError("empty_file", "The roster file contains no data rows.")
    if len(payload) > MAX_ROWS:
        raise LocationRuleError("too_many_rows", f"A roster batch may contain at most {MAX_ROWS} rows.")
    rows = []
    for index, row in enumerate(payload, start=1):
        if not isinstance(row, dict):
            raise LocationRuleError("invalid_row", f"Row {index} must be an object.")
        rows.append(row)
    return rows


def canonical_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _text(value) -> str:
    """Stable text for DB date objects, strings, numbers and NULL."""
    if value is None:
        return ""
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        return isoformat()
    return str(value)


def _fact_tuple(row: dict) -> tuple:
    return (
        _text(row.get("boq_header")),
        _text(row.get("actual_villa_no")),
        _text(row.get("plot_no")),
        _text(row.get("zone")),
        _text(row.get("title_en")),
        _text(row.get("title_ar")),
        _text(row.get("status")) or "Active",
        _text(row.get("effective_from")),
        _text(row.get("effective_to")),
    )


def roster_facts(row: dict) -> dict:
    facts = {
        "name": _text(row.get("name")),
        "normalized_location_code": normalize_location_code(
            row.get("normalized_location_code") or row.get("location_code")
        ),
        "is_referenced": int(row.get("is_referenced") or 0),
    }
    for field in _IDENTITY_FACTS:
        facts[field] = _text(row.get(field))
    return facts


def base_roster_digest(base_roster: list[dict]) -> str:
    facts = sorted(
        (roster_facts(row) for row in base_roster),
        key=lambda row: (row["normalized_location_code"], row["name"]),
    )
    return sha256_hex(canonical_json({"roster": facts}))


def roster_fingerprint(
    *,
    project: str,
    operation: str,
    settings: dict,
    base_roster: list[dict],
    input_rows: list[dict],
) -> str:
    payload = {
        "project": project,
        "operation": operation,
        "settings": settings,
        "roster": sorted(
            (roster_facts(row) for row in base_roster),
            key=lambda row: (row["normalized_location_code"], row["name"]),
        ),
        "input": sorted(
            (roster_facts(row) for row in input_rows),
            key=lambda row: (row["normalized_location_code"], row["boq_header"]),
        ),
    }
    return sha256_hex(canonical_json(payload))


def classify_rows(
    input_rows: list[dict],
    existing_roster: list[dict],
    *,
    visible_names=None,
) -> dict:
    """Split canonical input rows into additions, unchanged rows and conflicts.

    A hidden existing unit never becomes an "unchanged" match for a restricted
    actor: it is reported as a generic unavailable code so neither its identity
    nor its header/status leaks.
    """
    existing = {
        normalize_location_code(row.get("normalized_location_code") or row.get("location_code")): row
        for row in existing_roster
    }
    if len(existing) != len(existing_roster):
        raise LocationRuleError("roster_integrity", "Existing roster contains duplicate normalized codes.")
    visible = None if visible_names is None else set(visible_names)
    additions, unchanged, conflicts = [], [], []
    seen = set()
    for index, row in enumerate(input_rows, start=1):
        normalized = row["normalized_location_code"]
        if normalized in seen:
            conflicts.append(
                {
                    "row": index,
                    "location_code": row["location_code"],
                    "reason": "duplicate_input",
                }
            )
            continue
        seen.add(normalized)
        found = existing.get(normalized)
        if found is None:
            additions.append(row)
            continue
        is_visible = visible is None or found.get("name") in visible
        if not is_visible:
            conflicts.append(
                {
                    "row": index,
                    "location_code": row["location_code"],
                    "reason": "code_unavailable",
                }
            )
            continue
        if found.get("boq_header") != row["boq_header"]:
            conflicts.append(
                {
                    "row": index,
                    "location_code": row["location_code"],
                    "reason": "code_in_other_header",
                    "existing_name": found.get("name"),
                    "existing_header": found.get("boq_header"),
                }
            )
            continue
        if _fact_tuple(found) != _fact_tuple(row):
            conflicts.append(
                {
                    "row": index,
                    "location_code": row["location_code"],
                    "reason": "identity_mismatch",
                    "existing_name": found.get("name"),
                    "existing_header": found.get("boq_header"),
                }
            )
            continue
        unchanged.append(
            {
                "row": index,
                "name": found.get("name"),
                "location_code": found.get("location_code") or row["location_code"],
                "boq_header": found.get("boq_header") or row["boq_header"],
            }
        )
    return {
        "additions": additions,
        "unchanged": unchanged,
        "conflicts": conflicts,
    }


def expected_count_check(
    expected_by_header: dict,
    existing_roster: list[dict],
    additions: list[dict],
) -> dict:
    counts: dict[str, int] = {}
    for row in existing_roster:
        if row.get("status", "Active") == "Active":
            header = row.get("boq_header") or ""
            counts[header] = counts.get(header, 0) + 1
    for row in additions:
        header = row.get("boq_header") or ""
        counts[header] = counts.get(header, 0) + 1
    result = {}
    mismatch = False
    for header in sorted(set(expected_by_header) | set(counts)):
        expected = int(expected_by_header.get(header) or 0)
        proposed = counts.get(header, 0)
        ok = expected <= 0 or proposed == expected
        mismatch = mismatch or not ok
        result[header] = {"expected": expected, "proposed_active": proposed, "ok": ok}
    return {"headers": result, "mismatch": mismatch}


def is_applied_retry(base_roster: list[dict], additions: list[dict], current_roster: list[dict]) -> bool:
    """True when current roster is exactly the preview's base plus its additions."""
    base = {
        normalize_location_code(row.get("normalized_location_code") or row.get("location_code")): row
        for row in base_roster
    }
    current = {
        normalize_location_code(row.get("normalized_location_code") or row.get("location_code")): row
        for row in current_roster
    }
    added = {row["normalized_location_code"]: row for row in additions}
    if set(current) != set(base) | set(added):
        return False
    for code, row in base.items():
        if roster_facts(current[code]) != roster_facts(row):
            return False
    for code, row in added.items():
        current_row = current[code]
        if current_row.get("boq_header") != row["boq_header"]:
            return False
        if _fact_tuple(current_row) != _fact_tuple(row):
            return False
        if int(current_row.get("is_referenced") or 0) != 0:
            return False
    return True


def plan_lock_order(project: str, headers) -> list[tuple[str, object]]:
    """Canonical F1 subset: Project -> Project Location -> BOQ Header.

    ``None`` for Project Location means "every row of the project, sorted by
    name"; the service executes that read before the sorted header locks.
    """
    ordered_headers = sorted({clean_text(header, field="BOQ Header") for header in headers})
    return [
        ("Project", [clean_text(project, field="Project", required=True)]),
        ("Project Location", None),
        ("BOQ Header", ordered_headers),
    ]


def resolve_operating_state(
    *,
    site_flag: bool,
    header_switch: bool,
    history: bool,
    policy_withdrawn: bool = False,
    history_error: bool = False,
) -> str:
    """Resolve Disabled / Enabled / Suspended / Unknown for one BOQ Header."""
    if history_error:
        return "unknown"
    if site_flag and header_switch and not (history and policy_withdrawn):
        return "enabled"
    if history:
        return "suspended"
    return "disabled"


def resolve_access_decision(
    *,
    roles,
    ptype: str,
    parent_allowed: bool,
    location_permission_present: bool,
    visible_count: int,
    header_unit_count: int = 0,
    is_admin: bool = False,
) -> tuple[bool, bool, str]:
    """Return ``(allowed, full_header, reason)`` for one location scope.

    ``parent_allowed`` is the BOQ Header parent/scope decision (role, selected
    scope and header rights). This resolver adds the FD-21 role matrix and the
    Project Location User Permission boundary.

    ``header_unit_count`` is the number of units in the header (any status).
    A whole-header role whose assignment covers every unit keeps full-header
    access; a partial assignment is denied so cutoff totals cannot silently
    under-report. A Site-only role never receives implicit full-header access:
    zero assignments deny, including after the last assignment was removed.
    """
    if is_admin:
        return True, True, "admin"
    role_set = {role for role in roles if role}
    required = WRITE_ROLES if ptype in WRITE_PTYPES else READ_ROLES
    if not role_set & required:
        return False, False, "role"
    if not parent_allowed:
        return False, False, "parent_scope"
    if role_set & FULL_HEADER_ROLES:
        if not location_permission_present:
            return True, True, "full_header"
        # A whole-header role must be assigned every unit of this header, not a
        # partial villa set, or cutoff totals are incomplete.
        if header_unit_count > 0 and visible_count >= header_unit_count:
            return True, True, "assigned_all_units"
        return False, False, "location_scope_conflict"
    if role_set & SITE_SCOPED_ROLES:
        if not location_permission_present:
            return False, False, "unassigned_site"
        if visible_count <= 0:
            return False, False, "empty_assignment"
        if header_unit_count > 0 and visible_count >= header_unit_count:
            return True, True, "assigned_all_units"
        return True, False, "restricted_site"
    return False, False, "role"


def identity_change_allowed(*, project_changed: bool, referenced: bool, governed: bool) -> bool:
    if project_changed:
        return False
    if referenced:
        return False
    return bool(governed)
