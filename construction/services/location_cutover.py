"""FD-21 F5 read-only, non-destructive legacy location cutover tooling (Q06).

This module never writes business records, never activates a cutover and never
rounds or rewrites historical measurements.  It provides:

* legacy ``location_ref`` inventory with aliases, blanks, EBS links and
  approved history (never auto-mapped);
* project/header-validated human confirmation of a legacy reference mapping;
* separately signed, exactly reconciled unit splits (never auto-divided and
  never inferred);
* exact read-only legacy 3dp versus strict new 2dp Decimal precision audit and
  explicitly approved precision exceptions;
* a fail-closed two-consecutive-period parallel parity checker with complete
  independent reference and authoritative inputs, accepted totals, invoice,
  register, GL, holdings, hashes and the 3B EGP 100,580 / 92,488 proof;
* non-destructive rollback guidance.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import frappe
from frappe import _
from frappe.utils import cint, get_datetime, getdate

TWO_PLACES = Decimal("0.01")
THREE_PLACES = Decimal("0.001")
ZERO = Decimal("0.00")
FLOAT_NOISE = Decimal("0.000000001")

CUTOVER_ROLES = frozenset(
    {
        "Project Manager",
        "QS Engineer",
        "Construction Owner",
        "Contracts Manager",
        "Accountant",
        "Accounts Manager",
        "System Manager",
    }
)
PRECISION_APPROVER_ROLES = frozenset(
    {
        "QS Engineer",
        "Contracts Manager",
        "Construction Owner",
        "Accountant",
        "Accounts Manager",
    }
)
SPLIT_SIGNER_ROLES = frozenset(
    {
        "QS Engineer",
        "Contracts Manager",
        "Construction Owner",
        "Accountant",
        "Accounts Manager",
    }
)
MAX_INVENTORY_LINES = 5000
MAX_MAPPING_ROWS = 2000
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
APPROVED_IPC_STATUSES = frozenset({"Commercial Approved", "Opening Locked"})
REFERENCE_SOURCE = "accepted_progress_measurement_ledger"
AUTHORITATIVE_SOURCE = "approved_ipc_calculation"
THREE_B_CHECKPOINTS = {
    "ipc_001": {
        "invoice": Decimal("131100.00"),
        "deductions": Decimal("30520.00"),
        "cash": Decimal("100580.00"),
    },
    "ipc_002": {
        "invoice": Decimal("129960.00"),
        "deductions": Decimal("37472.00"),
        "cash": Decimal("92488.00"),
    },
}


def _require_dict(value, label):
    if not isinstance(value, dict):
        frappe.throw(_("{0} must be an object.").format(label), frappe.ValidationError)
    return value


def _require_nonempty_text(value, label, max_length=500):
    text = "" if value is None else str(value).strip()
    if not text:
        frappe.throw(_("{0} is required.").format(label), frappe.ValidationError)
    if len(text) > max_length:
        frappe.throw(_("{0} is too long.").format(label), frappe.ValidationError)
    return text


def _require_date(value, label):
    text = _require_nonempty_text(value, label, 40)
    try:
        return date.fromisoformat(text[:10])
    except ValueError as exc:
        raise frappe.ValidationError(_("{0} must be a valid date.").format(label)) from exc


def _require_datetime(value, label):
    text = _require_nonempty_text(value, label, 60)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00").replace("T", " "))
    except ValueError as exc:
        raise frappe.ValidationError(_("{0} must be a valid date/time.").format(label)) from exc
    if parsed.tzinfo is not None:
        parsed = parsed.replace(tzinfo=None)
    return parsed


def _normalize_ref(value) -> str:
    return " ".join(str(value or "").strip().lower().split())


def _parse_exact_decimal(value, label, *, max_places=3, allow_negative=False):
    if value is None or str(value).strip() == "":
        frappe.throw(_("{0} is required.").format(label), frappe.ValidationError)
    if isinstance(value, bool):
        frappe.throw(_("{0} must be a decimal number.").format(label), frappe.ValidationError)
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise frappe.ValidationError(_("{0} must be a decimal number.").format(label)) from exc
    if not parsed.is_finite():
        frappe.throw(_("{0} must be a decimal number.").format(label), frappe.ValidationError)
    if parsed.as_tuple().exponent < -max_places:
        frappe.throw(
            _("{0} must not have more than {1} decimal places.").format(label, max_places),
            frappe.ValidationError,
        )
    if not allow_negative and parsed < ZERO:
        frappe.throw(_("{0} must not be negative.").format(label), frappe.ValidationError)
    return parsed


def _qty_text(dec, minimum_places=2):
    dec = dec if isinstance(dec, Decimal) else Decimal(str(dec or 0))
    text = format(dec, "f")
    if "." not in text:
        return text + "." + "0" * minimum_places
    integer, fraction = text.split(".")
    if len(fraction) < minimum_places:
        fraction = fraction.ljust(minimum_places, "0")
    return f"{integer}.{fraction}"


def _canonical_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _fingerprint(value) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _cutoff_bounds(cutoff: date) -> tuple[date, datetime]:
    return cutoff, datetime.combine(cutoff, time(23, 59, 59, 999999))


def _line_visible_at_cutoff(line: dict, cutoff_date: date) -> bool:
    measurement_date = getdate(line.get("measurement_date"))
    period_cutoff = getdate(line.get("period_cutoff_date") or line.get("measurement_date"))
    if measurement_date > period_cutoff:
        return False
    is_genuine_system_opening = (
        str(line.get("measurement_type") or "") == "Opening Measurement"
        and cint(line.get("is_system_opening")) == 1
        and not line.get("qs_accepted_on")
    )
    if is_genuine_system_opening:
        return period_cutoff <= cutoff_date
    if measurement_date > cutoff_date or period_cutoff > cutoff_date:
        return False
    accepted_on = line.get("qs_accepted_on")
    if not accepted_on:
        return False
    _day, cutoff_end_dt = _cutoff_bounds(cutoff_date)
    return _get_datetime_value(accepted_on) <= cutoff_end_dt


def _get_datetime_value(value) -> datetime:
    if isinstance(value, datetime):
        return value
    text = str(value or "").strip()
    if not text:
        frappe.throw(_("Date/time value is required."), frappe.ValidationError)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00").replace("T", " "))
    except ValueError as exc:
        raise frappe.ValidationError(_("Value must be a valid date/time.")) from exc
    if parsed.tzinfo is not None:
        parsed = parsed.replace(tzinfo=None)
    return parsed


def _actor_roles(user: str) -> set[str]:
    roles = set(frappe.get_roles(user) or ())
    if not roles:
        rows = frappe.get_all(
            "Has Role",
            filters={"parent": user, "parenttype": "User"},
            fields=["role"],
            limit_page_length=0,
        )
        roles = {str(row.get("role")) for row in rows or () if row.get("role")}
    return roles


def _verify_human_actor(user, label, *, allowed_roles=None, role=None):
    signer = _require_nonempty_text(user, label, 140)
    lowered = signer.lower()
    if lowered in {"system", "auto", "automatic", "inferred", "guest", "administrator"}:
        frappe.throw(
            _("{0} must name an explicit enabled human user.").format(label),
            frappe.ValidationError,
        )
    row = frappe.db.get_value("User", signer, ["name", "enabled"], as_dict=True)
    if not row:
        frappe.throw(_("{0} is not a stored User.").format(label), frappe.ValidationError)
    if not cint(row.get("enabled") if isinstance(row, dict) else getattr(row, "enabled", 0)):
        frappe.throw(_("{0} must reference an enabled User.").format(label), frappe.ValidationError)
    roles = _actor_roles(signer)
    if role:
        if role not in roles:
            frappe.throw(
                _("{0}: signer does not hold the recorded role {1}.").format(label, role),
                frappe.ValidationError,
            )
    elif allowed_roles and not roles.intersection(allowed_roles):
        frappe.throw(
            _("{0}: user does not hold an authorized role.").format(label),
            frappe.ValidationError,
        )
    return signer, sorted(roles)


def _inventory_digest(inventory: dict) -> str:
    groups = []
    for group in sorted(
        inventory.get("groups") or [], key=lambda row: str(row.get("normalized_location_ref") or "")
    ):
        line_refs = sorted(
            [
                {
                    "progress_measurement": ref.get("progress_measurement") or "",
                    "measurement_line": ref.get("measurement_line") or "",
                    "measurement_date": ref.get("measurement_date") or "",
                    "period_cutoff_date": ref.get("period_cutoff_date") or "",
                    "qs_accepted_on": ref.get("qs_accepted_on") or "",
                    "status": ref.get("status") or "",
                    "boq_item": ref.get("boq_item") or "",
                    "boq_item_stage": ref.get("boq_item_stage") or "",
                    "execution_node": ref.get("execution_node") or "",
                    "period_qty_delta": str(ref.get("period_qty_delta") or "0"),
                    "entered_value_raw": ref.get("entered_value_raw") or "",
                    "location_ref": ref.get("location_ref") or "",
                    "project_location": ref.get("project_location") or "",
                }
                for ref in (group.get("line_references") or ())
            ],
            key=lambda row: (
                row["progress_measurement"],
                row["measurement_line"],
                row["measurement_date"],
                row["boq_item"],
                row["boq_item_stage"],
            ),
        )
        groups.append(
            {
                "location_ref": group.get("location_ref") or "",
                "normalized_location_ref": group.get("normalized_location_ref") or "",
                "blank": bool(group.get("blank")),
                "raw_variants": sorted(group.get("raw_variants") or ()),
                "accepted_qty": str(group.get("accepted_qty") or "0"),
                "line_count": int(group.get("line_count") or 0),
                "approved_line_count": int(group.get("approved_line_count") or 0),
                "draft_line_count": int(group.get("draft_line_count") or 0),
                "alias_candidate_ids": sorted(
                    str(row.get("project_location") or "") for row in (group.get("alias_candidates") or ())
                ),
                "candidate_status": group.get("candidate_status") or "",
                "line_references": line_refs,
            }
        )
    payload = {
        "project": inventory.get("project") or "",
        "boq_header": inventory.get("boq_header") or "",
        "as_of_date": inventory.get("as_of_date") or "",
        "inventory_truncated": bool(inventory.get("inventory_truncated")),
        "unit_count": int(inventory.get("unit_count") or 0),
        "groups": groups,
    }
    return _fingerprint(payload)


def _authorize_cutover(project, boq_header, user=None):
    user = user or frappe.session.user
    if not user or user == "Guest":
        frappe.throw(_("Authentication is required."), frappe.PermissionError)
    project = _require_nonempty_text(project, _("Project"), 140)
    boq_header = _require_nonempty_text(boq_header, _("BOQ Header"), 140)
    header = frappe.db.get_value("BOQ Header", boq_header, ["name", "project", "status"], as_dict=True)
    if not header:
        frappe.throw(_("BOQ Header {0} does not exist.").format(boq_header), frappe.DoesNotExistError)
    if str(header.get("project") or "") != project:
        frappe.throw(_("Not permitted."), frappe.PermissionError)
    if user != "Administrator":
        if not frappe.db.get_value("User", user, "enabled"):
            frappe.throw(_("User account is disabled."), frappe.PermissionError)
        roles = set(frappe.get_roles(user) or ())
        if not roles.intersection(CUTOVER_ROLES):
            frappe.throw(_("Not permitted."), frappe.PermissionError)
        for doctype, doc in (
            ("Project", project),
            ("BOQ Header", boq_header),
        ):
            frappe.has_permission(doctype, "read", doc=doc, user=user, throw=True)
        frappe.has_permission("BOQ Item", "read", user=user, throw=True)
        frappe.has_permission("BOQ Item Stage", "read", user=user, throw=True)
        frappe.has_permission("Progress Measurement", "read", user=user, throw=True)
        from construction.services.project_location_access import resolve_location_access

        decision = resolve_location_access(project, boq_header, "read", user)
        if not decision.get("allowed") or not decision.get("full_header"):
            frappe.throw(_("Not permitted."), frappe.PermissionError)
        from construction.services.progress_measurement import (
            _get_allowed_execution_nodes_for_user,
        )

        allowed_nodes = _get_allowed_execution_nodes_for_user(user)
        if allowed_nodes is not None:
            stages = frappe.get_all(
                "BOQ Item Stage",
                filters={"boq_header": boq_header},
                fields=["execution_node"],
                limit_page_length=0,
            )
            items = frappe.get_all(
                "BOQ Item",
                filters={"boq_header": boq_header},
                fields=["planned_execution_node"],
                limit_page_length=0,
            )
            for row in list(stages) + list(items):
                node = row.get("execution_node") or row.get("planned_execution_node")
                if node and node not in allowed_nodes:
                    frappe.throw(_("Not permitted."), frappe.PermissionError)
    return dict(header)


def _load_header_scope(project, boq_header):
    items = {
        row["name"]: dict(row)
        for row in frappe.get_all(
            "BOQ Item",
            filters={"boq_header": boq_header},
            fields=["name", "boq_header", "unit", "cost_item"],
            limit_page_length=0,
        )
    }
    stages = {
        row["name"]: dict(row)
        for row in frappe.get_all(
            "BOQ Item Stage",
            filters={"boq_header": boq_header},
            fields=["name", "boq_item", "boq_header", "execution_node", "stage_code", "stage_name"],
            limit_page_length=0,
        )
    }
    units = {
        row["name"]: dict(row)
        for row in frappe.get_all(
            "Project Location",
            filters={"project": project, "boq_header": boq_header},
            fields=[
                "name",
                "location_code",
                "actual_villa_no",
                "plot_no",
                "zone",
                "title_en",
                "title_ar",
                "status",
            ],
            order_by="location_code asc",
            limit_page_length=0,
        )
    }
    return items, stages, units


def _load_lines(project, boq_header):
    pm_rows = frappe.get_all(
        "Progress Measurement",
        filters={"boq_header": boq_header},
        fields=[
            "name",
            "measurement_type",
            "measurement_date",
            "period_cutoff_date",
            "qs_accepted_on",
            "imported_on",
            "is_system_opening",
            "creation",
            "status",
        ],
        order_by="name asc",
        limit_page_length=0,
    )
    pm_by_name = {row.get("name"): dict(row) for row in pm_rows}
    lines = []
    if not pm_by_name:
        return pm_by_name, lines
    raw_lines = frappe.get_all(
        "Progress Measurement Line",
        filters={"parent": ["in", list(pm_by_name)]},
        fields=[
            "name",
            "parent",
            "idx",
            "boq_item",
            "boq_item_stage",
            "project_location",
            "location_ref",
            "execution_node",
            "period_qty_delta",
            "entered_value",
            "entered_value_raw",
            "previous_accepted_qty",
            "resulting_cumulative_qty",
            "measurement_policy_version",
            "entry_mode",
        ],
        order_by="name asc",
        limit_page_length=0,
    )
    for raw in raw_lines:
        line = dict(raw)
        pm = pm_by_name.get(line.get("parent"))
        if not pm:
            continue
        line["measurement_type"] = pm.get("measurement_type")
        line["measurement_date"] = pm.get("measurement_date")
        line["period_cutoff_date"] = pm.get("period_cutoff_date")
        line["qs_accepted_on"] = pm.get("qs_accepted_on")
        line["is_system_opening"] = pm.get("is_system_opening", 0)
        line["pm_status"] = pm.get("status")
        line["pm_creation"] = pm.get("creation")
        if pm.get("status"):
            line["line_status"] = pm.get("status")
        lines.append(line)
    lines.sort(
        key=lambda row: (
            str(row.get("measurement_date") or ""),
            str(row.get("parent") or ""),
            cint(row.get("idx")),
            str(row.get("name") or ""),
        )
    )
    return pm_by_name, lines


def _unit_aliases(unit: dict) -> dict[str, list[str]]:
    aliases: dict[str, list[str]] = {}

    def add(alias, reason):
        normalized = _normalize_ref(alias)
        if normalized:
            aliases.setdefault(normalized, []).append(reason)

    add(unit.get("location_code"), "location_code")
    add(unit.get("actual_villa_no"), "actual_villa_no")
    add(unit.get("plot_no"), "plot_no")
    add(unit.get("title_en"), "title_en")
    add(unit.get("title_ar"), "title_ar")
    code = str(unit.get("location_code") or "").strip()
    if code:
        add(code.replace("-", " "), "location_code_spaced")
        add(code.replace("-", ""), "location_code_compact")
        numeric = re.sub(r"^[^0-9]*", "", code)
        if numeric:
            add(numeric, "location_code_number")
            if numeric.isdigit():
                stripped = str(int(numeric))
                add(stripped, "location_code_number_unpadded")
                add(f"villa {stripped}", "villa_number_alias")
                add(f"unit {stripped}", "unit_number_alias")
                add(f"فيلا {stripped}", "villa_number_alias_ar")
    villa = str(unit.get("actual_villa_no") or "").strip()
    if villa:
        add(f"villa {villa}", "villa_number_alias")
        add(f"unit {villa}", "unit_number_alias")
        add(f"فيلا {villa}", "villa_number_alias_ar")
    return aliases


def _line_status(line: dict) -> str:
    return str(line.get("line_status") or line.get("pm_status") or "")


def inventory_legacy_location_refs(
    project,
    boq_header,
    *,
    as_of_date=None,
    user=None,
):
    """Inventory legacy ``location_ref`` text without mapping or mutating anything.

    Returns grouped refs with aliases, blanks, EBS associations, approved
    history and explicit alias candidates.  Candidates are informational only:
    ``auto_mapped`` is always false and every legacy row requires human
    confirmation.
    """
    _authorize_cutover(project, boq_header, user)
    cutoff = (
        _require_date(as_of_date, _("As-of Date"))
        if as_of_date not in (None, "")
        else getdate(frappe.utils.nowdate())
    )
    _items, stages, units = _load_header_scope(project, boq_header)
    _pm_by_name, lines = _load_lines(project, boq_header)
    alias_index: dict[str, list[dict]] = {}
    for unit in units.values():
        for normalized_alias, reasons in _unit_aliases(unit).items():
            alias_index.setdefault(normalized_alias, []).append(
                {
                    "project_location": unit["name"],
                    "location_code": unit.get("location_code") or "",
                    "actual_villa_no": unit.get("actual_villa_no") or "",
                    "plot_no": unit.get("plot_no") or "",
                    "title_en": unit.get("title_en") or "",
                    "title_ar": unit.get("title_ar") or "",
                    "match_reasons": sorted(set(reasons)),
                }
            )

    groups: dict[str, dict] = {}
    blank_count = 0
    approved_history_count = 0
    truncated = False
    included_lines = 0
    for line in lines:
        line_date = getdate(line.get("measurement_date"))
        if line_date and line_date > cutoff:
            continue
        included_lines += 1
        if included_lines > MAX_INVENTORY_LINES:
            truncated = True
            break
        raw_ref = str(line.get("location_ref") or "").strip()
        normalized = _normalize_ref(raw_ref)
        if not normalized:
            blank_count += 1
        key = normalized
        group = groups.setdefault(
            key,
            {
                "location_ref": raw_ref,
                "normalized_location_ref": normalized,
                "raw_variants": set(),
                "blank": not normalized,
                "project_locations": set(),
                "boq_items": set(),
                "boq_item_stages": set(),
                "ebs_nodes": set(),
                "measurement_types": set(),
                "statuses": set(),
                "line_count": 0,
                "approved_line_count": 0,
                "draft_line_count": 0,
                "accepted_qty": ZERO,
                "line_references": [],
            },
        )
        if raw_ref:
            group["raw_variants"].add(raw_ref)
        if line.get("project_location"):
            group["project_locations"].add(str(line.get("project_location")))
            if (
                _normalize_ref(line.get("project_location")) not in {_normalize_ref(name) for name in units}
                and str(line.get("project_location")) not in units
            ):
                group["project_locations"].add(str(line.get("project_location")))
        if line.get("boq_item"):
            group["boq_items"].add(str(line.get("boq_item")))
        if line.get("boq_item_stage"):
            group["boq_item_stages"].add(str(line.get("boq_item_stage")))
        ebs_node = line.get("execution_node") or (
            stages.get(line.get("boq_item_stage"), {}).get("execution_node")
            if line.get("boq_item_stage")
            else None
        )
        if ebs_node:
            group["ebs_nodes"].add(str(ebs_node))
        if line.get("measurement_type"):
            group["measurement_types"].add(str(line.get("measurement_type")))
        status = _line_status(line)
        if status:
            group["statuses"].add(status)
        group["line_count"] += 1
        visible_at_cutoff = status == "Accepted" and _line_visible_at_cutoff(line, cutoff)
        if visible_at_cutoff:
            group["approved_line_count"] += 1
            approved_history_count += 1
            delta_value = line.get("period_qty_delta")
            try:
                delta_dec = Decimal(str(delta_value if delta_value not in (None, "") else 0))
            except (InvalidOperation, ValueError) as exc:
                raise frappe.ValidationError(
                    _("Legacy measurement line {0} has an invalid quantity.").format(line.get("name"))
                ) from exc
            group["accepted_qty"] += delta_dec
        elif status == "Draft":
            group["draft_line_count"] += 1
        group["line_references"].append(
            {
                "progress_measurement": line.get("parent"),
                "measurement_line": line.get("name"),
                "measurement_type": line.get("measurement_type"),
                "measurement_date": str(line.get("measurement_date") or "")[:10],
                "period_cutoff_date": str(
                    line.get("period_cutoff_date") or line.get("measurement_date") or ""
                )[:10],
                "qs_accepted_on": str(line.get("qs_accepted_on") or "") or None,
                "status": status or None,
                "approved_history": status == "Accepted",
                "visible_at_cutoff": visible_at_cutoff,
                "project_location": line.get("project_location") or None,
                "location_ref": raw_ref or None,
                "execution_node": ebs_node or None,
                "boq_item": line.get("boq_item") or None,
                "boq_item_stage": line.get("boq_item_stage") or None,
                "period_qty_delta": str(
                    line.get("period_qty_delta") if line.get("period_qty_delta") not in (None, "") else 0
                ),
                "entered_value_raw": line.get("entered_value_raw") or "",
            }
        )

    output_groups = []
    for normalized in sorted(groups):
        group = groups[normalized]
        candidates = []
        if normalized:
            candidates = alias_index.get(normalized, [])
        status = (
            "blank"
            if group["blank"]
            else "alias_candidates"
            if len(candidates) == 1
            else "ambiguous_alias"
            if len(candidates) > 1
            else "unmatched"
        )
        output_groups.append(
            {
                "location_ref": group["location_ref"],
                "normalized_location_ref": normalized,
                "raw_variants": sorted(group["raw_variants"]),
                "blank": group["blank"],
                "project_locations": sorted(group["project_locations"]),
                "boq_items": sorted(group["boq_items"]),
                "boq_item_stages": sorted(group["boq_item_stages"]),
                "ebs_nodes": sorted(group["ebs_nodes"]),
                "measurement_types": sorted(group["measurement_types"]),
                "statuses": sorted(group["statuses"]),
                "line_count": group["line_count"],
                "approved_line_count": group["approved_line_count"],
                "draft_line_count": group["draft_line_count"],
                "accepted_qty": _qty_text(group["accepted_qty"], 2),
                "alias_candidates": candidates,
                "candidate_status": status,
                "requires_human_confirmation": True,
                "auto_mapped": False,
                "line_references": group["line_references"],
            }
        )
    return {
        "project": project,
        "boq_header": boq_header,
        "as_of_date": cutoff.isoformat(),
        "read_only": True,
        "mutations_permitted": False,
        "auto_mapping_permitted": False,
        "requires_human_confirmation": True,
        "unit_count": len(units),
        "inventory_line_count": min(included_lines, MAX_INVENTORY_LINES),
        "inventory_truncated": truncated,
        "blank_location_ref_count": blank_count,
        "approved_history_line_count": approved_history_count,
        "groups": output_groups,
        "summary": {
            "group_count": len(output_groups),
            "blank_groups": sum(1 for group in output_groups if group["blank"]),
            "alias_candidate_groups": sum(
                1 for group in output_groups if group["candidate_status"] == "alias_candidates"
            ),
            "ambiguous_groups": sum(
                1 for group in output_groups if group["candidate_status"] == "ambiguous_alias"
            ),
            "unmatched_groups": sum(1 for group in output_groups if group["candidate_status"] == "unmatched"),
        },
    }


def validate_human_confirmation(
    project,
    boq_header,
    confirmation,
    *,
    user=None,
    as_of_date=None,
    inventory=None,
):
    """Validate an explicit, project/header/date/content-bound human mapping."""
    _authorize_cutover(project, boq_header, user)
    confirmation = _require_dict(confirmation, _("Human confirmation"))
    allowed_keys = {
        "project",
        "boq_header",
        "as_of_date",
        "inventory_sha256",
        "confirmed",
        "confirmed_by",
        "confirmed_at",
        "reason",
        "evidence_ref",
        "mappings",
    }
    unknown = set(confirmation.keys()) - allowed_keys
    if unknown:
        frappe.throw(_("Human confirmation contains unsupported fields."), frappe.ValidationError)
    if str(confirmation.get("project") or "").strip() != str(project):
        frappe.throw(
            _("Human confirmation project does not match the requested Project."),
            frappe.ValidationError,
        )
    if str(confirmation.get("boq_header") or "").strip() != str(boq_header):
        frappe.throw(
            _("Human confirmation BOQ Header does not match the requested BOQ Header."),
            frappe.ValidationError,
        )
    cutoff = _require_date(confirmation.get("as_of_date"), _("As-of Date"))
    if as_of_date not in (None, ""):
        requested_cutoff = _require_date(as_of_date, _("As-of Date"))
        if requested_cutoff != cutoff:
            frappe.throw(
                _("Human confirmation as_of_date does not match the dry-run cutoff."),
                frappe.ValidationError,
            )
    confirmed = confirmation.get("confirmed")
    if confirmed is not True and not (
        isinstance(confirmed, int) and not isinstance(confirmed, bool) and confirmed == 1
    ):
        frappe.throw(_("Explicit human confirmation is required."), frappe.ValidationError)
    confirmed_by, _roles = _verify_human_actor(
        confirmation.get("confirmed_by"), _("Confirmed By"), allowed_roles=CUTOVER_ROLES
    )
    confirmed_at = _require_datetime(confirmation.get("confirmed_at"), _("Confirmed At"))
    if confirmed_at.date() < cutoff:
        frappe.throw(_("Human confirmation cannot predate the confirmation cutoff."), frappe.ValidationError)
    _require_nonempty_text(confirmation.get("reason"), _("Reason"), 1000)
    _require_nonempty_text(confirmation.get("evidence_ref"), _("Evidence Reference"), 500)
    server_inventory = inventory or inventory_legacy_location_refs(
        project, boq_header, as_of_date=cutoff.isoformat(), user=user
    )
    if bool(server_inventory.get("inventory_truncated")):
        frappe.throw(
            _("Legacy location inventory is truncated; complete mapping cannot be verified."),
            frappe.ValidationError,
        )
    if str(server_inventory.get("as_of_date") or "")[:10] != cutoff.isoformat():
        frappe.throw(_("Legacy location inventory cutoff does not match."), frappe.ValidationError)
    server_digest = _inventory_digest(server_inventory)
    supplied_digest = str(confirmation.get("inventory_sha256") or "").strip().lower()
    if not HEX64_RE.fullmatch(supplied_digest):
        frappe.throw(_("inventory_sha256 must be a verified SHA-256 digest."), frappe.ValidationError)
    if supplied_digest != server_digest:
        frappe.throw(
            _("Human confirmation is stale: inventory content changed since it was reviewed."),
            frappe.ValidationError,
        )
    inventory_groups = {
        str(group.get("normalized_location_ref") or ""): group
        for group in server_inventory.get("groups") or ()
    }
    for group in inventory_groups.values():
        if group.get("blank"):
            try:
                blank_qty = Decimal(str(group.get("accepted_qty") or "0"))
            except (InvalidOperation, ValueError) as exc:
                raise frappe.ValidationError(_("Invalid blank-reference accepted quantity.")) from exc
            if blank_qty != ZERO:
                frappe.throw(
                    _(
                        "Blank legacy location_ref carries accepted quantity and requires explicit unit identity."
                    ),
                    frappe.ValidationError,
                )
    raw_mappings = confirmation.get("mappings")
    if not isinstance(raw_mappings, list) or not raw_mappings:
        frappe.throw(_("At least one confirmed mapping is required."), frappe.ValidationError)
    if len(raw_mappings) > MAX_MAPPING_ROWS:
        frappe.throw(_("Too many mapping rows in one confirmation."), frappe.ValidationError)
    items, stages, units = _load_header_scope(project, boq_header)
    seen_refs = set()
    normalized = []
    allowed_row_keys = {"location_ref", "project_location", "boq_item", "boq_item_stage", "note"}
    prohibited_flags = ("inferred", "auto", "auto_mapped", "inferred_approval")
    for index, row in enumerate(raw_mappings, start=1):
        if not isinstance(row, dict):
            frappe.throw(_("Mapping row {0} must be an object.").format(index), frappe.ValidationError)
        row_keys = set(row.keys())
        for flag in prohibited_flags:
            if row.get(flag):
                frappe.throw(
                    _("Mapping row {0} cannot use inferred or automatic approval.").format(index),
                    frappe.ValidationError,
                )
        if row_keys - set(allowed_row_keys) - set(prohibited_flags):
            frappe.throw(
                _("Mapping row {0} contains unsupported fields.").format(index),
                frappe.ValidationError,
            )
        raw_ref = str(row.get("location_ref") or "").strip()
        normalized_ref = _normalize_ref(raw_ref)
        if not normalized_ref:
            frappe.throw(
                _("Mapping row {0} requires a non-blank legacy location reference.").format(index),
                frappe.ValidationError,
            )
        target = _require_nonempty_text(row.get("project_location"), _("Project Location"), 140)
        if target not in units:
            frappe.throw(
                _("Mapping row {0}: Project Location does not belong to this Project and BOQ Header.").format(
                    index
                ),
                frappe.ValidationError,
            )
        item_id = str(row.get("boq_item") or "").strip() or None
        stage_id = str(row.get("boq_item_stage") or "").strip() or None
        if item_id and item_id not in items:
            frappe.throw(
                _("Mapping row {0}: BOQ Item does not belong to this BOQ Header.").format(index),
                frappe.ValidationError,
            )
        if stage_id:
            stage = stages.get(stage_id)
            if not stage or (item_id and stage.get("boq_item") != item_id):
                frappe.throw(
                    _("Mapping row {0}: BOQ Item Stage is invalid for this scope.").format(index),
                    frappe.ValidationError,
                )
        if normalized_ref in seen_refs:
            frappe.throw(
                _("Mapping row {0}: duplicate legacy location reference.").format(index),
                frappe.ValidationError,
            )
        seen_refs.add(normalized_ref)
        normalized.append(
            {
                "location_ref": raw_ref,
                "normalized_location_ref": normalized_ref,
                "project_location": target,
                "boq_item": item_id,
                "boq_item_stage": stage_id,
                "note": str(row.get("note") or "").strip() or None,
            }
        )
    expected_refs = {ref for ref, group in inventory_groups.items() if ref and not group.get("blank")}
    missing_refs = sorted(expected_refs - seen_refs)
    unknown_refs = sorted(seen_refs - expected_refs)
    if missing_refs or unknown_refs:
        frappe.throw(
            _(
                "Confirmed mapping must cover the complete scoped inventory exactly; "
                "missing={0}, unknown={1}."
            ).format(", ".join(missing_refs[:5]) or "-", ", ".join(unknown_refs[:5]) or "-"),
            frappe.ValidationError,
        )
    for row in normalized:
        group = inventory_groups.get(row["normalized_location_ref"]) or {}
        row["candidate_status"] = group.get("candidate_status") or "unmatched"
        row["alias_candidate_ids"] = sorted(
            str(candidate.get("project_location") or "")
            for candidate in (group.get("alias_candidates") or ())
        )
    normalized.sort(key=lambda row: (row["normalized_location_ref"], row["project_location"]))
    manifest = {
        "project": project,
        "boq_header": boq_header,
        "as_of_date": cutoff.isoformat(),
        "inventory_sha256": server_digest,
        "inventory_group_count": len(inventory_groups),
        "confirmed": True,
        "confirmed_by": confirmed_by,
        "confirmed_at": str(confirmation.get("confirmed_at")),
        "reason": str(confirmation.get("reason")).strip(),
        "evidence_ref": str(confirmation.get("evidence_ref")).strip(),
        "mappings": normalized,
    }
    return {
        "validated": True,
        "applied": False,
        "read_only": True,
        "mutations_permitted": False,
        "inferred_approval": False,
        "mapping_count": len(normalized),
        "as_of_date": cutoff.isoformat(),
        "inventory_sha256": server_digest,
        "mappings": normalized,
        "confirmation_fingerprint": _fingerprint(manifest),
        "manifest": manifest,
    }


def _mapping_lookup(mapping) -> dict[str, dict]:
    if not mapping:
        return {}
    if isinstance(mapping, dict):
        return {str(key): dict(value) for key, value in mapping.items() if isinstance(value, dict)}
    if isinstance(mapping, list):
        lookup = {}
        for row in mapping:
            if not isinstance(row, dict):
                continue
            key = str(row.get("normalized_location_ref") or _normalize_ref(row.get("location_ref")))
            if key:
                lookup[key] = dict(row)
        return lookup
    return {}


def _accepted_ledger_snapshot(project, boq_header, cutoff: date):
    items, stages, units = _load_header_scope(project, boq_header)
    _pm_by_name, lines = _load_lines(project, boq_header)
    target_totals: dict[tuple[str, str | None], Decimal] = {}
    records = []
    for line in lines:
        if _line_status(line) != "Accepted":
            continue
        if not _line_visible_at_cutoff(line, cutoff):
            continue
        item_id = str(line.get("boq_item") or "").strip()
        stage_id = str(line.get("boq_item_stage") or "").strip() or None
        if item_id not in items:
            frappe.throw(
                _("Accepted measurement line references a BOQ Item outside this header."),
                frappe.ValidationError,
            )
        if stage_id:
            stage = stages.get(stage_id)
            if not stage or stage.get("boq_item") != item_id:
                frappe.throw(
                    _("Accepted measurement line references an invalid BOQ Item Stage."),
                    frappe.ValidationError,
                )
        try:
            delta = Decimal(
                str(line.get("period_qty_delta") if line.get("period_qty_delta") not in (None, "") else 0)
            )
        except (InvalidOperation, ValueError) as exc:
            raise frappe.ValidationError(_("Accepted measurement quantity is invalid.")) from exc
        if not delta.is_finite():
            raise frappe.ValidationError(_("Accepted measurement quantity is invalid."))
        location = str(line.get("project_location") or "").strip() or None
        if location and location not in units:
            frappe.throw(
                _("Accepted measurement line references a foreign Project Location."),
                frappe.ValidationError,
            )
        target = (item_id, stage_id)
        target_totals[target] = target_totals.get(target, ZERO) + delta
        records.append(
            {
                "line": line,
                "target": target,
                "delta": delta,
                "location": location,
                "location_ref": _normalize_ref(line.get("location_ref")),
            }
        )
    return items, stages, units, target_totals, records


def _mapped_unit_totals(records, mapping_lookup):
    unit_totals: dict[tuple[tuple[str, str | None], str], Decimal] = {}
    unmapped = []
    for record in records:
        location = record["location"]
        if not location:
            ref = record["location_ref"]
            mapped = mapping_lookup.get(ref) if ref else None
            if mapped:
                item_id, stage_id = record["target"]
                mapped_item = mapped.get("boq_item")
                mapped_stage = mapped.get("boq_item_stage")
                if mapped_item and mapped_item != item_id:
                    continue
                if mapped_stage and mapped_stage != stage_id:
                    continue
                location = mapped.get("project_location")
            elif record["delta"] != ZERO:
                unmapped.append(
                    {
                        "location_ref": ref,
                        "boq_item": record["target"][0],
                        "boq_item_stage": record["target"][1],
                    }
                )
                continue
        if location:
            key = (record["target"], location)
            unit_totals[key] = unit_totals.get(key, ZERO) + record["delta"]
    return unit_totals, unmapped


def _validate_split_signatures(signatures):
    if not isinstance(signatures, list) or len(signatures) < 2:
        frappe.throw(
            _("A unit split requires at least two independent explicit signatures."),
            frappe.ValidationError,
        )
    normalized = []
    seen_signers = set()
    seen_roles = set()
    allowed_keys = {"signed_by", "role", "signed_at", "evidence_ref"}
    prohibited = {"inferred", "auto", "inferred_approval", "auto_approved"}
    for index, signature in enumerate(signatures, start=1):
        if not isinstance(signature, dict):
            frappe.throw(_("Signature {0} must be an object.").format(index), frappe.ValidationError)
        for flag in prohibited:
            if signature.get(flag):
                frappe.throw(
                    _("Signature {0} cannot be inferred or automatic.").format(index),
                    frappe.ValidationError,
                )
        if set(signature.keys()) - allowed_keys - prohibited:
            frappe.throw(
                _("Signature {0} contains unsupported fields.").format(index),
                frappe.ValidationError,
            )
        role = _require_nonempty_text(signature.get("role"), _("Signer Role"), 80)
        if role not in SPLIT_SIGNER_ROLES:
            frappe.throw(
                _("Signature {0} has an unsupported signer role.").format(index),
                frappe.ValidationError,
            )
        signer, _roles = _verify_human_actor(signature.get("signed_by"), _("Signed By"), role=role)
        signed_at = _require_datetime(signature.get("signed_at"), _("Signed At"))
        _require_nonempty_text(signature.get("evidence_ref"), _("Evidence Reference"), 500)
        signer_key = signer.strip().lower()
        if signer_key in seen_signers:
            frappe.throw(_("A unit split requires distinct signer identities."), frappe.ValidationError)
        if role in seen_roles:
            frappe.throw(_("A unit split requires distinct signer roles."), frappe.ValidationError)
        seen_signers.add(signer_key)
        seen_roles.add(role)
        normalized.append(
            {
                "signed_by": signer,
                "role": role,
                "signed_at": str(signature.get("signed_at")),
                "evidence_ref": str(signature.get("evidence_ref")).strip(),
                "signed_at_value": signed_at,
            }
        )
    roles = set(seen_roles)
    if "QS Engineer" not in roles:
        frappe.throw(_("A unit split requires an explicit QS Engineer signature."), frappe.ValidationError)
    if not roles.intersection({"Contracts Manager", "Construction Owner", "Accountant", "Accounts Manager"}):
        frappe.throw(
            _("A unit split requires an independent Commercial or Finance signature."),
            frappe.ValidationError,
        )
    for row in normalized:
        row.pop("signed_at_value", None)
    return normalized


def validate_signed_unit_split(
    project,
    boq_header,
    split,
    *,
    user=None,
    as_of_date=None,
    mapping=None,
):
    """Validate a separately signed, exactly reconciled unit split (never auto-divided)."""
    _authorize_cutover(project, boq_header, user)
    split = _require_dict(split, _("Unit split"))
    prohibited = {
        "auto_divided",
        "derived_equally",
        "equal_split",
        "inferred_approval",
        "auto_approved",
    }
    for flag in prohibited:
        if split.get(flag):
            frappe.throw(
                _("Unit splits may never be auto-divided or inferred; provide separately signed splits."),
                frappe.ValidationError,
            )
    allowed_top = {
        "project",
        "boq_header",
        "boq_item",
        "boq_item_stage",
        "legacy_total",
        "as_of_date",
        "source_evidence",
        "signatures",
        "splits",
    }
    if set(split.keys()) - allowed_top - prohibited:
        frappe.throw(_("Unit split contains unsupported fields."), frappe.ValidationError)
    if str(split.get("project") or "").strip() != str(project):
        frappe.throw(_("Unit split project does not match the requested Project."), frappe.ValidationError)
    if str(split.get("boq_header") or "").strip() != str(boq_header):
        frappe.throw(
            _("Unit split BOQ Header does not match the requested BOQ Header."),
            frappe.ValidationError,
        )
    items, stages, units = _load_header_scope(project, boq_header)
    item_id = _require_nonempty_text(split.get("boq_item"), _("BOQ Item"), 140)
    if item_id not in items:
        frappe.throw(_("Unit split BOQ Item does not belong to this BOQ Header."), frappe.ValidationError)
    stage_id = str(split.get("boq_item_stage") or "").strip() or None
    if stage_id:
        stage = stages.get(stage_id)
        if not stage or stage.get("boq_item") != item_id:
            frappe.throw(
                _("Unit split BOQ Item Stage does not belong to the selected BOQ Item."),
                frappe.ValidationError,
            )
    cutoff = _require_date(split.get("as_of_date"), _("As-of Date"))
    if as_of_date not in (None, ""):
        requested_cutoff = _require_date(as_of_date, _("As-of Date"))
        if requested_cutoff != cutoff:
            frappe.throw(
                _("Unit split As-of Date does not match the dry-run cutoff."), frappe.ValidationError
            )
    source_evidence = _require_nonempty_text(split.get("source_evidence"), _("Source Evidence"), 500)
    legacy_total = _parse_exact_decimal(
        split.get("legacy_total"), _("Legacy Total"), max_places=3, allow_negative=False
    )
    _items, _stages, _units, target_totals, records = _accepted_ledger_snapshot(project, boq_header, cutoff)
    target = (item_id, stage_id)
    derived_total = target_totals.get(target, ZERO)
    if legacy_total != derived_total:
        frappe.throw(
            _("Legacy total {0} does not match the stored accepted ledger at {1} ({2}).").format(
                _qty_text(legacy_total, 3), cutoff.isoformat(), _qty_text(derived_total, 3)
            ),
            frappe.ValidationError,
        )
    raw_splits = split.get("splits")
    if not isinstance(raw_splits, list) or not raw_splits:
        frappe.throw(
            _("Explicit signed unit split rows are required; a legacy total is never auto-divided."),
            frappe.ValidationError,
        )
    if len(raw_splits) > MAX_MAPPING_ROWS:
        frappe.throw(_("Too many unit split rows."), frappe.ValidationError)
    signatures = _validate_split_signatures(split.get("signatures"))
    for signature in signatures:
        signed_at = _require_datetime(signature.get("signed_at"), _("Signed At"))
        if signed_at.date() < cutoff:
            frappe.throw(_("Unit split signatures cannot predate the split cutoff."), frappe.ValidationError)
    seen_units = set()
    normalized_splits = []
    total = ZERO
    allowed_row_keys = {
        "project_location",
        "qty",
        "source_basis",
        "basis",
        "signed_by",
        "signed_at",
        "evidence_ref",
    }
    row_flags = {"auto_divided", "derived_equally", "inferred", "auto", "inferred_approval"}
    for index, row in enumerate(raw_splits, start=1):
        if not isinstance(row, dict):
            frappe.throw(_("Split row {0} must be an object.").format(index), frappe.ValidationError)
        for flag in row_flags:
            if row.get(flag):
                frappe.throw(
                    _("Split row {0} cannot be inferred or auto-divided.").format(index),
                    frappe.ValidationError,
                )
        if set(row.keys()) - allowed_row_keys - row_flags:
            frappe.throw(
                _("Split row {0} contains unsupported fields.").format(index), frappe.ValidationError
            )
        target_unit = _require_nonempty_text(row.get("project_location"), _("Project Location"), 140)
        if target_unit not in units:
            frappe.throw(
                _("Split row {0}: Project Location does not belong to this Project and BOQ Header.").format(
                    index
                ),
                frappe.ValidationError,
            )
        if target_unit in seen_units:
            frappe.throw(
                _("Split row {0}: duplicate Project Location.").format(index),
                frappe.ValidationError,
            )
        seen_units.add(target_unit)
        qty = _parse_exact_decimal(row.get("qty"), _("Split Quantity"), max_places=3, allow_negative=False)
        basis = _require_nonempty_text(
            row.get("source_basis") or row.get("basis"), _("Split Source Basis"), 500
        )
        signed_by, _row_roles = _verify_human_actor(row.get("signed_by"), _("Signed By"))
        signed_at = _require_datetime(row.get("signed_at"), _("Signed At"))
        if signed_at.date() < cutoff:
            frappe.throw(
                _("Split row {0}: signature cannot predate the split cutoff.").format(index),
                frappe.ValidationError,
            )
        evidence_ref = _require_nonempty_text(row.get("evidence_ref"), _("Evidence Reference"), 500)
        total += qty
        normalized_splits.append(
            {
                "project_location": target_unit,
                "location_code": units[target_unit].get("location_code") or "",
                "qty": _qty_text(qty, 3 if qty.as_tuple().exponent <= -3 else 2),
                "decimal_qty": _qty_text(qty, 3 if qty.as_tuple().exponent <= -3 else 2),
                "source_basis": basis,
                "signed_by": signed_by,
                "signed_at": str(row.get("signed_at")),
                "evidence_ref": evidence_ref,
            }
        )
    if total != legacy_total:
        variance = total - legacy_total
        frappe.throw(
            _("Unit split does not reconcile to the exact legacy total; variance {0}.").format(
                _qty_text(variance, 3)
            ),
            frappe.ValidationError,
        )
    mapping_lookup = _mapping_lookup(mapping)
    unit_totals, unmapped = _mapped_unit_totals(records, mapping_lookup)
    target_records = [record for record in records if record["target"] == target]
    expected_units = {
        unit_id: value
        for (rec_target, unit_id), value in unit_totals.items()
        if rec_target == target and value != ZERO
    }
    unit_ledger_verified = False
    if mapping is not None:
        unmapped_target = [
            row for row in unmapped if row["boq_item"] == item_id and row["boq_item_stage"] == stage_id
        ]
        if unmapped_target:
            frappe.throw(
                _("Signed split target contains unmapped legacy references; complete mapping is required."),
                frappe.ValidationError,
            )
        if set(expected_units) != seen_units:
            frappe.throw(
                _("Signed split rows do not cover the complete accepted unit ledger for this target."),
                frappe.ValidationError,
            )
        for row in normalized_splits:
            expected_qty = expected_units.get(row["project_location"], ZERO)
            actual_qty = Decimal(str(row["qty"]))
            if actual_qty != expected_qty:
                frappe.throw(
                    _("Signed split for {0} does not match the stored accepted ledger at {1}.").format(
                        row["project_location"], cutoff.isoformat()
                    ),
                    frappe.ValidationError,
                )
        unit_ledger_verified = True
    elif not unmapped:
        if set(expected_units) == seen_units:
            mismatch = any(
                Decimal(str(row["qty"])) != expected_units.get(row["project_location"], ZERO)
                for row in normalized_splits
            )
            if not mismatch:
                unit_ledger_verified = True
    normalized_splits.sort(key=lambda row: row["project_location"])
    manifest = {
        "project": project,
        "boq_header": boq_header,
        "boq_item": item_id,
        "boq_item_stage": stage_id,
        "legacy_total": _qty_text(legacy_total, 3 if legacy_total.as_tuple().exponent <= -3 else 2),
        "ledger_total": _qty_text(derived_total, 3 if derived_total.as_tuple().exponent <= -3 else 2),
        "as_of_date": cutoff.isoformat(),
        "source_evidence": source_evidence,
        "splits": normalized_splits,
        "signatures": signatures,
    }
    return {
        "validated": True,
        "applied": False,
        "read_only": True,
        "mutations_permitted": False,
        "auto_divided": False,
        "inferred_approval": False,
        "reconciled": True,
        "legacy_total": manifest["legacy_total"],
        "ledger_total": manifest["ledger_total"],
        "split_total": _qty_text(total, 3 if total.as_tuple().exponent <= -3 else 2),
        "variance": _qty_text(ZERO, 3),
        "split_count": len(normalized_splits),
        "target_record_count": len(target_records),
        "unit_ledger_verified": unit_ledger_verified,
        "splits": normalized_splits,
        "signatures": signatures,
        "split_fingerprint": _fingerprint(manifest),
        "manifest": manifest,
    }


def validate_complete_signed_splits(
    project,
    boq_header,
    splits,
    *,
    user=None,
    as_of_date=None,
    mapping=None,
):
    """Validate all payable item/stage split targets against the same ledger cutoff."""
    _authorize_cutover(project, boq_header, user)
    if isinstance(splits, dict):
        raw_splits = [splits]
    elif isinstance(splits, list) and splits:
        raw_splits = splits
    else:
        frappe.throw(
            _("Complete signed unit splits are required for every payable item/stage target."),
            frappe.ValidationError,
        )
    if as_of_date not in (None, ""):
        cutoff = _require_date(as_of_date, _("As-of Date"))
    else:
        first = _require_dict(raw_splits[0], _("Unit split"))
        cutoff = _require_date(first.get("as_of_date"), _("As-of Date"))
    _items, _stages, _units, target_totals, _records = _accepted_ledger_snapshot(project, boq_header, cutoff)
    required_targets = {target for target, total in target_totals.items() if total != ZERO}
    results = []
    seen_targets = set()
    for index, split in enumerate(raw_splits, start=1):
        split = _require_dict(split, _("Unit split {0}").format(index))
        key = (
            str(split.get("boq_item") or "").strip(),
            str(split.get("boq_item_stage") or "").strip() or None,
        )
        if key in seen_targets:
            frappe.throw(_("Duplicate split target in complete unit split set."), frappe.ValidationError)
        seen_targets.add(key)
        results.append(
            validate_signed_unit_split(
                project,
                boq_header,
                split,
                user=user,
                as_of_date=cutoff,
                mapping=mapping,
            )
        )
    missing = sorted(required_targets - seen_targets)
    extra = sorted(seen_targets - required_targets)
    if missing or extra:
        frappe.throw(
            _("Signed splits must cover all payable item/stage targets; missing={0}, extra={1}.").format(
                ", ".join(f"{item}/{stage or 'DIRECT'}" for item, stage in missing) or "-",
                ", ".join(f"{item}/{stage or 'DIRECT'}" for item, stage in extra) or "-",
            ),
            frappe.ValidationError,
        )
    if mapping is not None and not all(result.get("unit_ledger_verified") for result in results):
        frappe.throw(_("Signed split unit ledger could not be verified."), frappe.ValidationError)
    results.sort(
        key=lambda result: (result["manifest"]["boq_item"], result["manifest"]["boq_item_stage"] or "")
    )
    return {
        "validated": True,
        "applied": False,
        "read_only": True,
        "mutations_permitted": False,
        "auto_divided": False,
        "reconciled": True,
        "as_of_date": cutoff.isoformat(),
        "target_count": len(results),
        "targets": results,
        "splits_fingerprint": _fingerprint([result["split_fingerprint"] for result in results]),
        "mutations_performed": False,
    }


def audit_legacy_precision(project, boq_header, *, as_of_date=None, user=None):
    """Audit exact legacy 3dp history versus strict new 2dp Decimal entries."""
    _authorize_cutover(project, boq_header, user)
    cutoff = (
        _require_date(as_of_date, _("As-of Date"))
        if as_of_date not in (None, "")
        else getdate(frappe.utils.nowdate())
    )
    _pm_by_name, lines = _load_lines(project, boq_header)
    exceptions = []
    new_violations = []
    legacy_counts = {"legacy_3dp_read_only": 0, "draft_precision_review": 0}
    scanned_lines = 0
    for line in lines:
        line_date = getdate(line.get("measurement_date"))
        if line_date and line_date > cutoff:
            continue
        scanned_lines += 1
        governed = cint(line.get("measurement_policy_version")) > 0
        status = _line_status(line)
        for field in (
            "entered_value_raw",
            "entered_value",
            "previous_accepted_qty",
            "period_qty_delta",
            "resulting_cumulative_qty",
        ):
            value = line.get(field)
            if value is None or str(value).strip() == "":
                continue
            try:
                dec_value = Decimal(str(value).strip())
            except (InvalidOperation, ValueError):
                continue
            if not dec_value.is_finite():
                continue
            quantized = dec_value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
            places = max(0, -dec_value.as_tuple().exponent)
            raw_extra_places = field == "entered_value_raw" and places > 2
            if not raw_extra_places and abs(dec_value - quantized) <= FLOAT_NOISE:
                continue
            row = {
                "progress_measurement": line.get("parent"),
                "measurement_line": line.get("name"),
                "measurement_date": str(line.get("measurement_date") or "")[:10],
                "status": status or None,
                "approved_history": status == "Accepted",
                "boq_item": line.get("boq_item") or None,
                "boq_item_stage": line.get("boq_item_stage") or None,
                "project_location": line.get("project_location") or None,
                "location_ref": line.get("location_ref") or None,
                "execution_node": line.get("execution_node") or None,
                "field": field,
                "raw_value": str(value),
                "decimal_places": places,
                "policy_version": cint(line.get("measurement_policy_version")),
                "read_only": True,
                "rounded": False,
                "auto_round_permitted": False,
            }
            if governed:
                row["classification"] = "new_precision_violation"
                new_violations.append(row)
            elif status == "Accepted":
                row["classification"] = "legacy_3dp_read_only"
                legacy_counts["legacy_3dp_read_only"] += 1
                exceptions.append(row)
            else:
                row["classification"] = "draft_precision_review"
                legacy_counts["draft_precision_review"] += 1
                exceptions.append(row)
    return {
        "project": project,
        "boq_header": boq_header,
        "as_of_date": cutoff.isoformat(),
        "read_only": True,
        "mutations_permitted": False,
        "auto_round_permitted": False,
        "historical_bytes_preserved": True,
        "strict_new_rule": {
            "decimal_places": 2,
            "arithmetic": "Decimal",
            "rounding": "ROUND_HALF_UP",
            "reject_extra_precision": True,
        },
        "legacy_rule": {
            "decimal_places": 3,
            "mode": "read-only preserve original bytes",
            "rounding_permitted": False,
        },
        "scanned_line_count": scanned_lines,
        "summary": {
            "precision_exception_count": len(exceptions),
            "new_precision_violation_count": len(new_violations),
            "legacy_3dp_read_only_count": legacy_counts["legacy_3dp_read_only"],
            "draft_precision_review_count": legacy_counts["draft_precision_review"],
            "clean": not exceptions and not new_violations,
        },
        "precision_exceptions": exceptions,
        "legacy_3dp_read_only": [
            row for row in exceptions if row["classification"] == "legacy_3dp_read_only"
        ],
        "new_precision_violations": new_violations,
    }


def validate_precision_exceptions(project, boq_header, exceptions, *, user=None, as_of_date=None):
    """Validate explicit, approved read-only legacy 3dp precision exceptions."""
    _authorize_cutover(project, boq_header, user)
    cutoff = (
        _require_date(as_of_date, _("As-of Date"))
        if as_of_date not in (None, "")
        else getdate(frappe.utils.nowdate())
    )
    if not isinstance(exceptions, list):
        frappe.throw(_("Precision exceptions must be a list."), frappe.ValidationError)
    if len(exceptions) > MAX_MAPPING_ROWS:
        frappe.throw(_("Too many precision exceptions."), frappe.ValidationError)
    _pm_by_name, lines = _load_lines(project, boq_header)
    line_index = {(line.get("parent"), line.get("name")): line for line in lines}
    allowed_fields = {
        "entered_value_raw",
        "entered_value",
        "previous_accepted_qty",
        "period_qty_delta",
        "resulting_cumulative_qty",
    }
    allowed_keys = {
        "progress_measurement",
        "measurement_line",
        "field",
        "raw_value",
        "classification",
        "keep_original_bytes",
        "auto_round",
        "approved_by",
        "approved_role",
        "approved_at",
        "reason",
        "evidence_ref",
    }
    seen = set()
    normalized = []
    for index, row in enumerate(exceptions, start=1):
        if not isinstance(row, dict):
            frappe.throw(
                _("Precision exception {0} must be an object.").format(index),
                frappe.ValidationError,
            )
        if set(row.keys()) - allowed_keys:
            frappe.throw(
                _("Precision exception {0} contains unsupported fields.").format(index),
                frappe.ValidationError,
            )
        pm_name = _require_nonempty_text(row.get("progress_measurement"), _("Progress Measurement"), 140)
        line_name = _require_nonempty_text(row.get("measurement_line"), _("Measurement Line"), 140)
        field = _require_nonempty_text(row.get("field"), _("Field"), 80)
        if field not in allowed_fields:
            frappe.throw(
                _("Precision exception {0}: field is not an audited quantity field.").format(index),
                frappe.ValidationError,
            )
        line = line_index.get((pm_name, line_name))
        if not line:
            frappe.throw(
                _("Precision exception {0}: measurement line is not in this BOQ Header.").format(index),
                frappe.ValidationError,
            )
        if _line_status(line) != "Accepted":
            frappe.throw(
                _("Precision exception {0}: only approved history is eligible.").format(index),
                frappe.ValidationError,
            )
        if cint(line.get("measurement_policy_version")) > 0:
            frappe.throw(
                _("Precision exception {0}: new governed entries must use strict 2dp Decimal.").format(index),
                frappe.ValidationError,
            )
        raw_value = str(row.get("raw_value") if row.get("raw_value") is not None else "").strip()
        if not raw_value:
            frappe.throw(
                _("Precision exception {0}: raw_value is required.").format(index),
                frappe.ValidationError,
            )
        try:
            exception_dec = Decimal(raw_value)
        except (InvalidOperation, ValueError) as exc:
            raise frappe.ValidationError(
                _("Precision exception {0}: raw_value is not a valid decimal.").format(index)
            ) from exc
        if exception_dec.as_tuple().exponent >= -2:
            frappe.throw(
                _("Precision exception {0}: raw_value is not a legacy extra-precision value.").format(index),
                frappe.ValidationError,
            )
        stored_value = line.get(field)
        if stored_value in (None, ""):
            frappe.throw(
                _("Precision exception {0}: source field is empty.").format(index),
                frappe.ValidationError,
            )
        try:
            stored_dec = Decimal(str(stored_value).strip())
        except (InvalidOperation, ValueError) as exc:
            raise frappe.ValidationError(
                _("Precision exception {0}: source field is not a valid decimal.").format(index)
            ) from exc
        if stored_dec != exception_dec:
            frappe.throw(
                _("Precision exception {0}: raw_value does not match the historical source.").format(index),
                frappe.ValidationError,
            )
        if str(row.get("classification") or "").strip() != "legacy_3dp_read_only":
            frappe.throw(
                _("Precision exception {0}: classification must be legacy_3dp_read_only.").format(index),
                frappe.ValidationError,
            )
        keep_original = row.get("keep_original_bytes")
        if keep_original is not True and not (
            isinstance(keep_original, int) and not isinstance(keep_original, bool) and keep_original == 1
        ):
            frappe.throw(
                _("Precision exception {0}: original bytes must be kept read-only.").format(index),
                frappe.ValidationError,
            )
        if row.get("auto_round") not in (False, 0, None, "0"):
            frappe.throw(
                _("Precision exception {0}: automatic rounding is prohibited.").format(index),
                frappe.ValidationError,
            )
        if row.get("auto_round") is None:
            frappe.throw(
                _("Precision exception {0}: auto_round must be explicitly false.").format(index),
                frappe.ValidationError,
            )
        role = _require_nonempty_text(row.get("approved_role"), _("Approved Role"), 80)
        if role not in PRECISION_APPROVER_ROLES:
            frappe.throw(
                _("Precision exception {0}: approver role is not permitted.").format(index),
                frappe.ValidationError,
            )
        approved_by, _roles = _verify_human_actor(row.get("approved_by"), _("Approved By"), role=role)
        approved_at = _require_datetime(row.get("approved_at"), _("Approved At"))
        if approved_at.date() < cutoff:
            frappe.throw(
                _("Precision exception {0}: approval cannot predate the cutoff.").format(index),
                frappe.ValidationError,
            )
        reason = _require_nonempty_text(row.get("reason"), _("Reason"), 1000)
        evidence_ref = _require_nonempty_text(row.get("evidence_ref"), _("Evidence Reference"), 500)
        key = (pm_name, line_name, field)
        if key in seen:
            frappe.throw(
                _("Precision exception {0}: duplicate exception for the same source field.").format(index),
                frappe.ValidationError,
            )
        seen.add(key)
        normalized.append(
            {
                "progress_measurement": pm_name,
                "measurement_line": line_name,
                "field": field,
                "raw_value": raw_value,
                "classification": "legacy_3dp_read_only",
                "keep_original_bytes": True,
                "auto_round": False,
                "approved_by": approved_by,
                "approved_role": role,
                "approved_at": str(row.get("approved_at")),
                "reason": reason,
                "evidence_ref": evidence_ref,
            }
        )
    normalized.sort(key=lambda row: (row["progress_measurement"], row["measurement_line"], row["field"]))
    audit = audit_legacy_precision(project, boq_header, as_of_date=cutoff.isoformat(), user=user)
    expected_keys = {
        (
            str(row.get("progress_measurement") or ""),
            str(row.get("measurement_line") or ""),
            str(row.get("field") or ""),
            str(row.get("raw_value") or ""),
        )
        for row in audit.get("legacy_3dp_read_only") or ()
    }
    provided_keys = {
        (row["progress_measurement"], row["measurement_line"], row["field"], row["raw_value"])
        for row in normalized
    }
    if provided_keys != expected_keys:
        missing = sorted(expected_keys - provided_keys)
        extra = sorted(provided_keys - expected_keys)
        frappe.throw(
            _(
                "Precision exceptions must cover the complete legacy precision audit exactly; "
                "missing={0}, extra_or_invalid={1}."
            ).format(len(missing), len(extra)),
            frappe.ValidationError,
        )
    manifest = {
        "project": project,
        "boq_header": boq_header,
        "as_of_date": cutoff.isoformat(),
        "exceptions": normalized,
    }
    return {
        "validated": True,
        "applied": False,
        "read_only": True,
        "mutations_permitted": False,
        "auto_round": False,
        "inferred_approval": False,
        "as_of_date": cutoff.isoformat(),
        "complete": True,
        "exception_count": len(normalized),
        "exceptions": normalized,
        "precision_fingerprint": _fingerprint(manifest),
        "manifest": manifest,
    }


def compute_evidence_content_hash(pack):
    """Return the canonical SHA-256 of an evidence pack excluding content_sha256."""
    if not isinstance(pack, dict):
        frappe.throw(_("Evidence pack must be an object."), frappe.ValidationError)
    copy_pack = copy.deepcopy(pack)
    copy_pack.pop("content_sha256", None)
    return hashlib.sha256(_canonical_json(copy_pack).encode("utf-8")).hexdigest()


def seal_evidence_pack(pack):
    """Return a copy of an evidence pack with its canonical content_sha256 set."""
    if not isinstance(pack, dict):
        frappe.throw(_("Evidence pack must be an object."), frappe.ValidationError)
    sealed = copy.deepcopy(pack)
    sealed["content_sha256"] = compute_evidence_content_hash(sealed)
    return sealed


def _require_nonempty_container(value, label):
    if not isinstance(value, dict | list) or not value:
        frappe.throw(_("{0} is required and must not be empty.").format(label), frappe.ValidationError)
    return value


def _validate_accepted_totals(rows, project, boq_header, items, stages, units):
    rows = _require_nonempty_container(rows, _("Accepted totals"))
    if not isinstance(rows, list):
        frappe.throw(_("Accepted totals must be a list of rows."), frappe.ValidationError)
    seen = set()
    normalized = []
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            frappe.throw(_("Accepted total row {0} must be an object.").format(index), frappe.ValidationError)
        allowed = {
            "boq_item",
            "boq_item_stage",
            "project_location",
            "uom",
            "qty",
            "boq_header",
            "project",
        }
        unknown = set(row.keys()) - allowed
        if unknown:
            frappe.throw(
                _("Accepted total row {0} contains unsupported fields.").format(index),
                frappe.ValidationError,
            )
        if row.get("project") not in (None, "") and str(row.get("project")).strip() != str(project):
            frappe.throw(
                _("Accepted total row {0} belongs to a foreign Project.").format(index),
                frappe.ValidationError,
            )
        if row.get("boq_header") not in (None, "") and str(row.get("boq_header")).strip() != str(boq_header):
            frappe.throw(
                _("Accepted total row {0} belongs to a foreign BOQ Header.").format(index),
                frappe.ValidationError,
            )
        item_id = _require_nonempty_text(row.get("boq_item"), _("BOQ Item"), 140)
        if items and item_id not in items:
            frappe.throw(
                _("Accepted total row {0}: BOQ Item does not belong to this BOQ Header.").format(index),
                frappe.ValidationError,
            )
        stage_id = str(row.get("boq_item_stage") or "").strip() or None
        if stage_id:
            stage = stages.get(stage_id)
            if not stage or stage.get("boq_item") != item_id:
                frappe.throw(
                    _("Accepted total row {0}: BOQ Item Stage is invalid for this scope.").format(index),
                    frappe.ValidationError,
                )
        location = str(row.get("project_location") or "").strip() or None
        if location and units and location not in units:
            frappe.throw(
                _("Accepted total row {0}: Project Location belongs to another scope.").format(index),
                frappe.ValidationError,
            )
        uom = _require_nonempty_text(row.get("uom"), _("UOM"), 80)
        if items and item_id in items and items[item_id].get("unit"):
            if str(items[item_id].get("unit")) != uom:
                frappe.throw(
                    _("Accepted total row {0}: UOM does not match the BOQ Item UOM.").format(index),
                    frappe.ValidationError,
                )
        qty = _parse_exact_decimal(row.get("qty"), _("Accepted total quantity"), max_places=3)
        key = (item_id, stage_id or "", location or "AGGREGATE", uom)
        if key in seen:
            frappe.throw(
                _("Accepted totals contain a duplicate row for {0}.").format(" / ".join(key)),
                frappe.ValidationError,
            )
        seen.add(key)
        normalized.append(
            {
                "boq_item": item_id,
                "boq_item_stage": stage_id,
                "project_location": location,
                "uom": uom,
                "qty": _qty_text(qty, 3 if qty.as_tuple().exponent <= -3 else 2),
            }
        )
    normalized.sort(
        key=lambda row: (
            row["boq_item"],
            row["boq_item_stage"] or "",
            row["project_location"] or "",
            row["uom"],
        )
    )
    return normalized


def _validate_currency_tree(value, label, path=""):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "currency" and str(item).strip() != "EGP":
                frappe.throw(
                    _("{0} evidence currency must be EGP.").format(label),
                    frappe.ValidationError,
                )
            _validate_currency_tree(item, label, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _validate_currency_tree(item, label, f"{path}[{index}]")


def _validate_three_b_checkpoints(checkpoints):
    checkpoints = _require_nonempty_container(checkpoints, _("3B checkpoints"))
    if not isinstance(checkpoints, dict):
        frappe.throw(_("3B checkpoints must be an object."), frappe.ValidationError)
    normalized = {}
    for key, expected in THREE_B_CHECKPOINTS.items():
        row = checkpoints.get(key)
        if not isinstance(row, dict):
            frappe.throw(_("3B checkpoint {0} is missing.").format(key), frappe.ValidationError)
        if set(row.keys()) != {"currency", "invoice", "deductions", "cash"}:
            frappe.throw(
                _("3B checkpoint {0} must define currency, invoice, deductions and cash.").format(key),
                frappe.ValidationError,
            )
        currency = str(row.get("currency") or "").strip()
        if currency != "EGP":
            frappe.throw(_("3B checkpoint {0} must be EGP.").format(key), frappe.ValidationError)
        invoice = _parse_exact_decimal(
            row.get("invoice"), _("3B invoice"), max_places=2, allow_negative=False
        )
        deductions = _parse_exact_decimal(
            row.get("deductions"), _("3B deductions"), max_places=2, allow_negative=False
        )
        cash = _parse_exact_decimal(row.get("cash"), _("3B cash"), max_places=2, allow_negative=False)
        if invoice - deductions != cash:
            frappe.throw(
                _("3B checkpoint {0} cash arithmetic does not reconcile.").format(key),
                frappe.ValidationError,
            )
        if invoice != expected["invoice"] or deductions != expected["deductions"] or cash != expected["cash"]:
            frappe.throw(
                _("3B checkpoint {0} does not match the EGP 100,580.00 / 92,488.00 proof.").format(key),
                frappe.ValidationError,
            )
        normalized[key] = {
            "currency": "EGP",
            "invoice": _qty_text(invoice, 2),
            "deductions": _qty_text(deductions, 2),
            "cash": _qty_text(cash, 2),
        }
    if set(checkpoints.keys()) != set(THREE_B_CHECKPOINTS.keys()):
        frappe.throw(_("Unexpected extra 3B checkpoint keys."), frappe.ValidationError)
    return normalized


def _cutover_policy_mode(line: dict, policies: list[dict]):
    item = str(line.get("boq_item") or "")
    stage = str(line.get("boq_item_stage") or "").strip()
    version = cint(line.get("measurement_policy_version"))
    matching = [
        row
        for row in policies
        if str(row.get("boq_item") or "") == item
        and str(row.get("boq_item_stage") or "").strip() == stage
        and cint(row.get("policy_version")) == version
        and row.get("status") in ("Active", "Superseded")
    ]
    if not matching and version == 0:
        return None
    if not matching:
        as_of = str(line.get("measurement_date") or "")[:10]
        matching = [
            row
            for row in policies
            if str(row.get("boq_item") or "") == item
            and str(row.get("boq_item_stage") or "").strip() == stage
            and row.get("status") in ("Active", "Superseded")
            and str(row.get("effective_date") or "")[:10] <= as_of
        ]
    if not matching:
        return None
    chosen = max(
        matching,
        key=lambda row: (
            str(row.get("effective_date") or "")[:10],
            cint(row.get("policy_version")),
            str(row.get("name") or ""),
        ),
    )
    return chosen.get("measurement_mode")


def _load_policies(boq_header):
    if not frappe.db.table_exists("Location Measurement Policy"):
        return []
    return [
        dict(row)
        for row in frappe.get_all(
            "Location Measurement Policy",
            filters={"boq_header": boq_header},
            fields=[
                "name",
                "boq_item",
                "boq_item_stage",
                "measurement_mode",
                "policy_version",
                "effective_date",
                "status",
            ],
            limit_page_length=0,
        )
        or ()
    ]


def _accepted_ledger_evidence(project, boq_header, period_start, period_end, currency, items, stages, units):
    cutoff = period_end
    _items, _stages, _units, _target_totals, records = _accepted_ledger_snapshot(project, boq_header, cutoff)
    policies = _load_policies(boq_header)
    totals: dict[tuple, Decimal] = {}
    line_ids = []
    record_ids = set()
    blocked = []
    for record in records:
        line = record["line"]
        item_id, stage_id = record["target"]
        contribution = record["delta"]
        mode = _cutover_policy_mode(line, policies)
        if mode == "Evidence Only":
            contribution = ZERO
        location = record["location"]
        uom = str(items.get(item_id, {}).get("unit") or "").strip()
        if not uom:
            blocked.append(f"BOQ Item {item_id} has no UOM for accepted-parity evidence.")
            continue
        key = (item_id, stage_id, location, uom)
        totals[key] = totals.get(key, ZERO) + contribution
        parent = str(line.get("parent") or "")
        line_name = str(line.get("name") or "")
        if parent:
            record_ids.add(parent)
        line_ids.append(
            {
                "parent": parent,
                "line": line_name,
                "measurement_date": str(line.get("measurement_date") or "")[:10],
                "period_cutoff_date": str(
                    line.get("period_cutoff_date") or line.get("measurement_date") or ""
                )[:10],
                "qs_accepted_on": str(line.get("qs_accepted_on") or "") or None,
                "boq_item": item_id,
                "boq_item_stage": stage_id,
                "project_location": location,
                "period_qty_delta": _qty_text(
                    contribution, 3 if contribution.as_tuple().exponent <= -3 else 2
                ),
            }
        )
    if not totals:
        blocked.append("No accepted Progress Measurement ledger lines exist at the period cutoff.")
    accepted_totals = []
    for (item_id, stage_id, location, uom), qty in sorted(
        totals.items(), key=lambda pair: (pair[0][0], pair[0][1] or "", pair[0][2] or "", pair[0][3])
    ):
        accepted_totals.append(
            {
                "boq_item": item_id,
                "boq_item_stage": stage_id,
                "project_location": location,
                "uom": uom,
                "qty": _qty_text(qty, 3 if qty.as_tuple().exponent <= -3 else 2),
            }
        )
    record_ids_sorted = sorted(record_ids)
    provenance_payload = {
        "doctype": "Progress Measurement",
        "project": project,
        "boq_header": boq_header,
        "period_start": period_start.isoformat(),
        "period_end": period_end.isoformat(),
        "currency": currency,
        "record_ids": record_ids_sorted,
        "lines": sorted(
            line_ids,
            key=lambda row: (
                row["parent"],
                row["line"],
                row["measurement_date"],
                row["boq_item"],
                row["boq_item_stage"] or "",
                row["project_location"] or "",
            ),
        ),
    }
    provenance = {
        "doctype": "Progress Measurement",
        "record_ids": record_ids_sorted,
        "sha256": _fingerprint(provenance_payload),
    }
    return {
        "source": REFERENCE_SOURCE,
        "provenance": provenance,
        "accepted_totals": accepted_totals,
        "blockers": blocked,
    }


def _load_sales_invoice_document(invoice_name, project, boq_header, currency, blockers, *, quiet=False):
    invoice_name = str(invoice_name or "").strip()
    if not invoice_name:
        if not quiet:
            blockers.append("Linked Sales Invoice is missing.")
        return None
    invoice_row = frappe.db.get_value(
        "Sales Invoice",
        invoice_name,
        [
            "name",
            "docstatus",
            "project",
            "currency",
            "grand_total",
            "net_total",
            "total_taxes_and_charges",
            "outstanding_amount",
            "status",
            "company",
            "customer",
            "posting_date",
            "disable_rounded_total",
            "is_return",
            "active_ipc_lock",
            "party_account_currency",
            "conversion_rate",
            "base_grand_total",
        ],
        as_dict=True,
    )
    if not invoice_row:
        if not quiet:
            blockers.append(f"Linked Sales Invoice {invoice_name} does not exist.")
        return None
    if cint(invoice_row.get("docstatus")) != 1:
        if not quiet:
            blockers.append(f"Linked Sales Invoice {invoice_name} is not submitted.")
        return None
    if str(invoice_row.get("project") or "") != str(project):
        if not quiet:
            blockers.append(f"Linked Sales Invoice {invoice_name} belongs to a foreign Project.")
        return None
    if str(invoice_row.get("currency") or "") != currency:
        if not quiet:
            blockers.append(f"Linked Sales Invoice {invoice_name} currency does not match.")
        return None
    if str(invoice_row.get("status") or "").strip().lower() == "cancelled":
        if not quiet:
            blockers.append(f"Linked Sales Invoice {invoice_name} is cancelled.")
        return None
    try:
        grand_total = _parse_exact_decimal(
            invoice_row.get("grand_total"), _("Sales Invoice grand total"), max_places=2
        )
        net_total = _parse_exact_decimal(
            invoice_row.get("net_total") if invoice_row.get("net_total") not in (None, "") else 0,
            _("Value"),
            max_places=2,
            allow_negative=True,
        )
        taxes_total = _parse_exact_decimal(
            invoice_row.get("total_taxes_and_charges")
            if invoice_row.get("total_taxes_and_charges") not in (None, "")
            else 0,
            _("Value"),
            max_places=2,
            allow_negative=True,
        )
        outstanding = _parse_exact_decimal(
            invoice_row.get("outstanding_amount")
            if invoice_row.get("outstanding_amount") not in (None, "")
            else 0,
            _("ERPNext AR Outstanding"),
            max_places=2,
            allow_negative=True,
        )
    except frappe.ValidationError:
        if not quiet:
            raise
        return None
    if grand_total <= ZERO:
        if not quiet:
            blockers.append(f"Linked Sales Invoice {invoice_name} has no positive grand total.")
        return None
    return {
        "name": invoice_name,
        "docstatus": 1,
        "project": project,
        "currency": currency,
        "grand_total": grand_total,
        "net_total": net_total,
        "taxes_total": taxes_total,
        "outstanding_amount": outstanding,
        "posting_date": str(invoice_row.get("posting_date") or "")[:10],
        "company": str(invoice_row.get("company") or "").strip(),
        "customer": str(invoice_row.get("customer") or "").strip(),
        "status": str(invoice_row.get("status") or "").strip(),
        "disable_rounded_total": cint(invoice_row.get("disable_rounded_total")),
        "is_return": cint(invoice_row.get("is_return")),
        "active_ipc_lock": str(invoice_row.get("active_ipc_lock") or "").strip(),
        "party_account_currency": str(invoice_row.get("party_account_currency") or "").strip(),
        "conversion_rate": invoice_row.get("conversion_rate"),
        "base_grand_total": invoice_row.get("base_grand_total"),
    }


def _load_si_ipc_summary_rows(invoice_name):
    if not frappe.db.table_exists("Sales Invoice IPC Summary"):
        return []
    rows = (
        frappe.get_all(
            "Sales Invoice IPC Summary",
            filters={"parent": invoice_name, "parenttype": "Sales Invoice"},
            fields=[
                "parent",
                "parenttype",
                "source_certificate_type",
                "ipc_calculation",
                "ipc_contract_certificate",
                "ipc_period_start",
                "ipc_period_end",
                "boq_header",
                "project",
                "gross_due_incl_vat",
                "approved_net_payable",
                "commercial_approval_status",
                "approved_snapshot_sha256",
            ],
            limit_page_length=0,
        )
        or []
    )
    return [dict(row) for row in rows]


def _matching_summary_row(doc, project, boq_header, period_start, period_end, currency):
    invoice_name = str(doc.get("linked_sales_invoice") or "").strip()
    cert_name = str(doc.get("contract_certificate") or "").strip()
    expected_hash = str(doc.get("approved_snapshot_sha256") or "").strip().lower()
    matches = []
    for row in _load_si_ipc_summary_rows(invoice_name):
        if str(row.get("project") or "") != str(project):
            continue
        if str(row.get("boq_header") or "") != str(boq_header):
            continue
        if str(row.get("ipc_period_start") or "")[:10] != period_start.isoformat():
            continue
        if str(row.get("ipc_period_end") or "")[:10] != period_end.isoformat():
            continue
        if cert_name:
            if str(row.get("ipc_contract_certificate") or "") != cert_name:
                continue
        elif str(row.get("ipc_calculation") or "") != str(doc.get("name") or ""):
            continue
        if str(row.get("approved_snapshot_sha256") or "").strip().lower() != expected_hash:
            continue
        matches.append(row)
    return matches


def _find_period_sales_invoice_summary(project, boq_header, period_start, period_end, currency, blockers):
    if not frappe.db.table_exists("Sales Invoice IPC Summary"):
        blockers.append("Independent Sales Invoice IPC Summary evidence is unavailable.")
        return None, None
    rows = (
        frappe.get_all(
            "Sales Invoice IPC Summary",
            filters={"project": project, "boq_header": boq_header, "parenttype": "Sales Invoice"},
            fields=[
                "parent",
                "parenttype",
                "source_certificate_type",
                "ipc_calculation",
                "ipc_contract_certificate",
                "ipc_period_start",
                "ipc_period_end",
                "boq_header",
                "project",
                "gross_due_incl_vat",
                "approved_net_payable",
                "commercial_approval_status",
                "approved_snapshot_sha256",
            ],
            limit_page_length=0,
        )
        or []
    )
    matches = []
    for row in rows:
        row = dict(row)
        if str(row.get("source_certificate_type") or "").strip() not in ("", "IPC Calculation"):
            continue
        if not str(row.get("ipc_calculation") or "").strip():
            continue
        if str(row.get("ipc_period_start") or "")[:10] != period_start.isoformat():
            continue
        if str(row.get("ipc_period_end") or "")[:10] != period_end.isoformat():
            continue
        if str(row.get("boq_header") or "") != str(boq_header):
            continue
        if str(row.get("project") or "") != str(project):
            continue
        si_doc = _load_sales_invoice_document(
            row.get("parent"), project, boq_header, currency, [], quiet=True
        )
        if not si_doc:
            continue
        matches.append((row, si_doc))
    if len(matches) != 1:
        blockers.append(
            f"Independent Sales Invoice IPC Summary evidence for period {period_start.isoformat()} to {period_end.isoformat()} is missing or ambiguous."
        )
        return None, None
    return matches[0]


def _load_approved_ipc_document(approved_name, blockers):
    try:
        doc = frappe.get_doc("IPC Calculation", approved_name)
    except Exception as exc:
        blockers.append(
            f"Approved IPC Calculation {approved_name} could not be loaded ({type(exc).__name__})."
        )
        return None
    return doc


def _verify_approved_ipc_hash(doc, blockers, label):
    stored = str(doc.get("approved_snapshot_sha256") or "").strip().lower()
    if not HEX64_RE.fullmatch(stored):
        blockers.append(f"{label} has no verifiable approved snapshot hash.")
        return None
    try:
        from construction.services import ipc_service
    except Exception as exc:
        blockers.append(
            f"{label}: approved snapshot hash verification service is unavailable ({type(exc).__name__})."
        )
        return None
    try:
        verified = ipc_service._verify_approved_snapshot_hash(doc, is_contract_cert=False)
    except Exception as exc:
        blockers.append(
            f"{label}: approved snapshot hash could not be independently recomputed ({type(exc).__name__})."
        )
        return None
    if not verified or str(verified).strip().lower() != stored:
        blockers.append(f"{label}: approved snapshot content does not match its stored approved hash.")
        return None
    cert_name = str(doc.get("contract_certificate") or "").strip()
    if cert_name:
        try:
            cert_doc = frappe.get_doc("IPC Contract Certificate", cert_name)
        except Exception as exc:
            blockers.append(
                f"{label}: linked Contract Certificate {cert_name} could not be loaded ({type(exc).__name__})."
            )
            return None
        if str(cert_doc.get("project") or "") != str(doc.get("project") or "") or str(
            cert_doc.get("currency") or ""
        ) != str(doc.get("currency") or ""):
            blockers.append(f"{label}: linked Contract Certificate scope does not match.")
            return None
        if str(cert_doc.get("status") or "") not in APPROVED_IPC_STATUSES:
            blockers.append(f"{label}: linked Contract Certificate is not approved.")
            return None
        cert_hash = str(cert_doc.get("approved_snapshot_sha256") or "").strip().lower()
        if not HEX64_RE.fullmatch(cert_hash):
            blockers.append(f"{label}: linked Contract Certificate has no verifiable approved snapshot hash.")
            return None
        try:
            verified_cert = ipc_service._verify_approved_snapshot_hash(cert_doc, is_contract_cert=True)
        except Exception as exc:
            blockers.append(
                f"{label}: linked Contract Certificate hash could not be recomputed ({type(exc).__name__})."
            )
            return None
        if not verified_cert or str(verified_cert).strip().lower() != cert_hash:
            blockers.append(f"{label}: linked Contract Certificate content does not match its stored hash.")
            return None
    return stored


def _bridge_invoice_from_approved_ipc(doc, project, boq_header, currency, approved_hash, blockers, label):
    rows = list(doc.get("financial_summary") or ())
    if not rows:
        blockers.append(
            f"{label}: frozen financial summary evidence is unavailable for independent invoice replay."
        )
        return None
    precision = cint(doc.get("rounding_precision_snapshot") or 2) or 2
    rounding_mode = str(doc.get("rounding_mode_snapshot") or "ROUND_HALF_UP")
    try:
        from construction.services import ipc_engine

        bridge = ipc_engine.compute_ipc_invoice_bridge_totals(
            [dict(row) if isinstance(row, dict) else row for row in rows],
            precision=precision,
            rounding_mode=rounding_mode,
        )
        doc_net = _parse_exact_decimal(
            doc.get("approved_net_payable"),
            _("Approved net payable"),
            max_places=2,
            allow_negative=False,
        )
    except Exception as exc:
        blockers.append(f"{label}: independent invoice replay failed ({type(exc).__name__}).")
        return None
    if bridge.get("approved_net_payable") != doc_net:
        blockers.append(f"{label}: frozen financial summary net does not reconcile to approved net payable.")
        return None
    invoice_name = str(doc.get("linked_sales_invoice") or "").strip()
    if not invoice_name:
        blockers.append(f"{label}: approved IPC has no linked Sales Invoice identifier.")
        return None
    return {
        "number": invoice_name,
        "amount": _qty_text(bridge["expected_invoice_grand_total"], 2),
        "net": _qty_text(bridge["expected_invoice_net_before_vat"], 2),
        "tax": _qty_text(bridge["vat_added"], 2),
        "currency": currency,
        "project": project,
        "boq_header": boq_header,
        "docstatus": 1,
        "approved_net_payable": _qty_text(doc_net, 2),
        "approved_snapshot_sha256": approved_hash,
    }


def _reference_invoice_from_summary(summary, si_doc, project, boq_header, currency, blockers):
    summary_hash = str(summary.get("approved_snapshot_sha256") or "").strip().lower()
    if not HEX64_RE.fullmatch(summary_hash):
        blockers.append("Sales Invoice IPC Summary has no verified approved snapshot hash.")
        return None
    try:
        summary_net = _parse_exact_decimal(
            summary.get("approved_net_payable"),
            _("Summary approved net payable"),
            max_places=2,
            allow_negative=True,
        )
        _summary_gross = _parse_exact_decimal(
            summary.get("gross_due_incl_vat"),
            _("Summary gross due"),
            max_places=2,
            allow_negative=True,
        )
    except frappe.ValidationError as exc:
        blockers.append(f"Sales Invoice IPC Summary financial evidence is invalid: {exc}")
        return None
    return {
        "number": si_doc["name"],
        "amount": _qty_text(si_doc["grand_total"], 2),
        "net": _qty_text(si_doc["net_total"], 2),
        "tax": _qty_text(si_doc["taxes_total"], 2),
        "currency": currency,
        "project": project,
        "boq_header": boq_header,
        "docstatus": 1,
        "approved_net_payable": _qty_text(summary_net, 2),
        "approved_snapshot_sha256": summary_hash,
    }


def _load_invoice_receipts(invoice_name, project, currency, cutoff, blockers, *, require_project=False):
    refs = (
        frappe.get_all(
            "Payment Entry Reference",
            filters={"reference_doctype": "Sales Invoice", "reference_name": invoice_name},
            fields=[
                "name",
                "parent",
                "parenttype",
                "reference_doctype",
                "reference_name",
                "allocated_amount",
            ],
            limit_page_length=0,
        )
        or []
    )
    refs_by_parent: dict[str, list[dict]] = {}
    for ref in refs:
        row = dict(ref)
        if str(row.get("parenttype") or "Payment Entry") != "Payment Entry":
            continue
        if str(row.get("reference_doctype") or "") != "Sales Invoice":
            continue
        if str(row.get("reference_name") or "") != invoice_name:
            continue
        parent = str(row.get("parent") or "").strip()
        if not parent:
            continue
        refs_by_parent.setdefault(parent, []).append(row)
    allocated_total = ZERO
    cash_total = ZERO
    deductions_total = ZERO
    rows = []
    mixed_invoice_receipts = []
    for pe_name in sorted(refs_by_parent):
        pe = frappe.db.get_value(
            "Payment Entry",
            pe_name,
            [
                "name",
                "docstatus",
                "posting_date",
                "company",
                "party_type",
                "party",
                "project",
                "paid_amount",
                "received_amount",
                "payment_type",
                "paid_from_account_currency",
                "paid_to_account_currency",
            ],
            as_dict=True,
        )
        if not pe:
            blockers.append(f"Payment Entry receipt {pe_name} could not be loaded.")
            return None
        if cint(pe.get("docstatus")) != 1:
            continue
        posting_date_text = str(pe.get("posting_date") or "")[:10]
        try:
            posting_date = _require_date(posting_date_text, _("Posting Date"))
        except frappe.ValidationError:
            blockers.append(f"Payment Entry receipt {pe_name} has no valid posting date.")
            return None
        if cutoff is not None and posting_date > cutoff:
            continue
        project_value = str(pe.get("project") or "").strip()
        if project_value and project_value != str(project):
            blockers.append(f"Payment Entry receipt {pe_name} belongs to a foreign Project.")
            return None
        if require_project and project_value != str(project):
            blockers.append(f"Payment Entry receipt {pe_name} has no matching scoped Project.")
            return None
        for currency_field in ("paid_from_account_currency", "paid_to_account_currency"):
            value = str(pe.get(currency_field) or "").strip()
            if value and value != currency:
                blockers.append(f"Payment Entry receipt {pe_name} currency does not match.")
                return None
        pe_refs = (
            frappe.get_all(
                "Payment Entry Reference",
                filters={"parent": pe_name, "parenttype": "Payment Entry"},
                fields=[
                    "name",
                    "reference_doctype",
                    "reference_name",
                    "allocated_amount",
                ],
                limit_page_length=0,
            )
            or []
        )
        pe_allocated_this = ZERO
        other_refs = []
        for row in pe_refs:
            row = dict(row)
            if (
                str(row.get("reference_doctype") or "") == "Sales Invoice"
                and str(row.get("reference_name") or "") == invoice_name
            ):
                try:
                    pe_allocated_this += _parse_exact_decimal(
                        row.get("allocated_amount") if row.get("allocated_amount") not in (None, "") else 0,
                        _("Value"),
                        max_places=2,
                        allow_negative=True,
                    )
                except frappe.ValidationError as exc:
                    blockers.append(f"Payment Entry receipt {pe_name} allocation is invalid: {exc}")
                    return None
            elif str(row.get("reference_doctype") or "").strip():
                other_refs.append(
                    {
                        "reference_doctype": str(row.get("reference_doctype") or ""),
                        "reference_name": str(row.get("reference_name") or ""),
                    }
                )
        if other_refs:
            mixed_invoice_receipts.append({"payment_entry": pe_name, "other_references": other_refs})
        try:
            cash_pe = _parse_exact_decimal(
                pe.get("paid_amount") if pe.get("paid_amount") not in (None, "") else 0,
                _("Paid Amount"),
                max_places=2,
                allow_negative=False,
            )
        except frappe.ValidationError as exc:
            blockers.append(f"Payment Entry receipt {pe_name} paid amount is invalid: {exc}")
            return None
        deduction_rows = (
            frappe.get_all(
                "Payment Entry Deduction",
                filters={"parent": pe_name, "parenttype": "Payment Entry"},
                fields=["name", "amount", "account", "is_exchange_gain_loss"],
                limit_page_length=0,
            )
            or []
        )
        deductions_pe = ZERO
        for row in deduction_rows:
            row = dict(row)
            if cint(row.get("is_exchange_gain_loss")) == 1:
                continue
            try:
                deductions_pe += _parse_exact_decimal(
                    row.get("amount") if row.get("amount") not in (None, "") else 0,
                    _("Value"),
                    max_places=2,
                    allow_negative=True,
                )
            except frappe.ValidationError as exc:
                blockers.append(f"Payment Entry receipt {pe_name} deduction is invalid: {exc}")
                return None
        allocated_total += pe_allocated_this
        cash_total += cash_pe
        deductions_total += deductions_pe
        rows.append(
            {
                "payment_entry": pe_name,
                "posting_date": posting_date.isoformat(),
                "project": project_value,
                "currency": currency,
                "allocated_amount": _qty_text(pe_allocated_this, 2),
                "paid_amount": _qty_text(cash_pe, 2),
                "deductions_amount": _qty_text(deductions_pe, 2),
                "reference_count": len(pe_refs),
            }
        )
    rows.sort(key=lambda row: (row["posting_date"], row["payment_entry"]))
    return {
        "rows": rows,
        "receipt_count": len(rows),
        "allocated_total": _qty_text(allocated_total, 2),
        "cash_total": _qty_text(cash_total, 2),
        "deductions_total": _qty_text(deductions_total, 2),
        "mixed_invoice_receipts": mixed_invoice_receipts,
    }


def _canonical_register_row(row):
    return {
        "name": str(row.get("certificate_name") or row.get("name") or "").strip(),
        "certificate_type": str(row.get("certificate_type") or "").strip(),
        "currency": str(row.get("currency") or "").strip(),
        "approved_net_payable": _qty_text(
            _parse_exact_decimal(
                row.get("approved_net_payable") if row.get("approved_net_payable") not in (None, "") else 0,
                _("Approved net payable"),
                max_places=2,
                allow_negative=True,
            ),
            2,
        ),
        "invoice_amount": _qty_text(
            _parse_exact_decimal(
                row.get("invoice_grand_total") if row.get("invoice_grand_total") not in (None, "") else 0,
                _("Invoice amount"),
                max_places=2,
                allow_negative=True,
            ),
            2,
        ),
        "linked_sales_invoice": str(row.get("linked_sales_invoice") or "").strip(),
        "outstanding_amount": _qty_text(
            _parse_exact_decimal(
                row.get("outstanding_amount") if row.get("outstanding_amount") not in (None, "") else 0,
                _("ERPNext AR Outstanding"),
                max_places=2,
                allow_negative=True,
            ),
            2,
        ),
        "invoice_variance": _qty_text(
            _parse_exact_decimal(
                row.get("invoice_variance") if row.get("invoice_variance") not in (None, "") else 0,
                _("Value"),
                max_places=2,
                allow_negative=True,
            ),
            2,
        ),
        "has_reconciliation_mismatch": cint(row.get("has_reconciliation_mismatch")),
    }


def _load_real_register_evidence(project, boq_header, currency, approved_doc, blockers):
    try:
        from construction.services import ipc_register
    except Exception as exc:
        blockers.append(f"Real IPC register service is unavailable ({type(exc).__name__}).")
        return None
    try:
        payload = ipc_register.get_ipc_register_report_payload(
            {
                "project": project,
                "boq_header": boq_header,
                "certificate_scope": "Include Member IPCs",
            }
        )
    except Exception as exc:
        blockers.append(f"Real IPC register evidence could not be derived ({type(exc).__name__}).")
        return None
    rows = list(payload.get("rows") or ())
    matches = [
        row
        for row in rows
        if str(row.get("certificate_name") or "") == str(approved_doc.get("name") or "")
        and str(row.get("certificate_type") or "") == "IPC Calculation"
    ]
    if len(matches) != 1:
        blockers.append(
            f"Real IPC register did not return a unique row for approved IPC {approved_doc.get('name')}."
        )
        return None
    raw_row = dict(matches[0])
    if str(raw_row.get("project") or "") != str(project):
        blockers.append("Real IPC register row belongs to a foreign Project.")
        return None
    header_values = [part.strip() for part in str(raw_row.get("boq_header") or "").split(",") if part.strip()]
    if header_values != [str(boq_header)]:
        blockers.append("Real IPC register row scope does not match the requested BOQ Header.")
        return None
    try:
        canonical = _canonical_register_row(raw_row)
    except frappe.ValidationError as exc:
        blockers.append(f"Real IPC register row contains invalid financial values: {exc}")
        return None
    header_mismatches = sum(
        cint(row.get("has_reconciliation_mismatch"))
        for row in rows
        if str(row.get("project") or "") == str(project)
    )
    evidence = {
        "rows": [canonical],
        "currency": currency,
        "row_count": 1,
        "mismatch_count": int(canonical["has_reconciliation_mismatch"]),
    }
    return {
        "evidence": evidence,
        "header_mismatch_count": header_mismatches,
        "register_payload_mismatch_count": cint(payload.get("mismatch_count")),
    }


def _reference_register_evidence(
    summary, si_doc, invoice_ref, project, boq_header, period_start, period_end, currency, cutoff, blockers
):
    cert_name = str(summary.get("ipc_calculation") or "").strip()
    if not cert_name:
        blockers.append("Sales Invoice IPC Summary has no linked IPC Calculation.")
        return None
    try:
        summary_net = _parse_exact_decimal(
            summary.get("approved_net_payable"),
            _("Summary approved net payable"),
            max_places=2,
            allow_negative=True,
        )
        summary_gross = _parse_exact_decimal(
            summary.get("gross_due_incl_vat"),
            _("Summary gross due"),
            max_places=2,
            allow_negative=True,
        )
    except frappe.ValidationError as exc:
        blockers.append(f"Sales Invoice IPC Summary financial evidence is invalid: {exc}")
        return None
    receipts = _load_invoice_receipts(
        si_doc["name"], project, currency, cutoff, blockers, require_project=False
    )
    if receipts is None:
        return None
    if receipts["mixed_invoice_receipts"]:
        blockers.append(
            "A receipt voucher mixes multiple invoices; actual cash cannot be independently allocated."
        )
        return None
    if receipts["receipt_count"] == 0 and si_doc["outstanding_amount"] < si_doc["grand_total"]:
        blockers.append(
            f"Sales Invoice {si_doc['name']} has settled AR but no independent Payment Entry receipt evidence."
        )
        return None
    allocated_total = Decimal(receipts["allocated_total"])
    cash_total = Decimal(receipts["cash_total"])
    deductions_total = Decimal(receipts["deductions_total"])
    expected_outstanding = si_doc["grand_total"] - allocated_total
    if expected_outstanding < ZERO:
        expected_outstanding = ZERO
    invoice_variance = si_doc["grand_total"] - summary_gross
    mismatch = (
        invoice_variance != ZERO
        or si_doc["outstanding_amount"] != expected_outstanding
        or allocated_total > si_doc["grand_total"]
        or cash_total + deductions_total != allocated_total
        or invoice_ref is None
    )
    row = {
        "name": cert_name,
        "certificate_type": "IPC Calculation",
        "currency": currency,
        "approved_net_payable": _qty_text(summary_net, 2),
        "invoice_amount": _qty_text(si_doc["grand_total"], 2),
        "linked_sales_invoice": si_doc["name"],
        "outstanding_amount": _qty_text(expected_outstanding, 2),
        "invoice_variance": _qty_text(invoice_variance, 2),
        "has_reconciliation_mismatch": 1 if mismatch else 0,
    }
    return {
        "evidence": {
            "rows": [row],
            "currency": currency,
            "row_count": 1,
            "mismatch_count": row["has_reconciliation_mismatch"],
        },
        "receipts": receipts,
    }


def _load_gl_evidence(invoice_name, currency, cutoff, blockers):
    rows = (
        frappe.get_all(
            "GL Entry",
            filters={"voucher_type": "Sales Invoice", "voucher_no": invoice_name, "is_cancelled": 0},
            fields=["name", "posting_date", "account", "debit", "credit"],
            limit_page_length=0,
        )
        or []
    )
    grouped: dict[str, list[Decimal]] = {}
    for row in rows:
        row = dict(row)
        posting_text = str(row.get("posting_date") or "")[:10]
        if not posting_text:
            blockers.append(f"Sales Invoice {invoice_name} has a GL Entry without a posting date.")
            return None
        try:
            posting_date = _require_date(posting_text, _("Posting Date"))
        except frappe.ValidationError:
            blockers.append(f"Sales Invoice {invoice_name} has a GL Entry with an invalid posting date.")
            return None
        if cutoff is not None and posting_date > cutoff:
            continue
        account = str(row.get("account") or "").strip()
        if not account:
            blockers.append(f"Sales Invoice {invoice_name} has a GL Entry without an account.")
            return None
        try:
            debit = _parse_exact_decimal(row.get("debit") or 0, _("GL debit"), max_places=2)
            credit = _parse_exact_decimal(row.get("credit") or 0, _("GL credit"), max_places=2)
        except frappe.ValidationError as exc:
            blockers.append(f"Sales Invoice {invoice_name} GL evidence is invalid: {exc}")
            return None
        bucket = grouped.setdefault(account, [ZERO, ZERO])
        bucket[0] += debit
        bucket[1] += credit
    if not grouped:
        blockers.append(f"Sales Invoice {invoice_name} has no posted GL Entry evidence at the period cutoff.")
        return None
    debit_total = ZERO
    credit_total = ZERO
    for account in sorted(grouped):
        debit, credit = grouped[account]
        debit_total += debit
        credit_total += credit
    if debit_total <= ZERO and credit_total <= ZERO:
        blockers.append(f"Sales Invoice {invoice_name} GL evidence has no posted amount.")
        return None
    return {
        "voucher_type": "Sales Invoice",
        "voucher_no": invoice_name,
        "currency": currency,
        "debit_total": _qty_text(debit_total, 2),
        "credit_total": _qty_text(credit_total, 2),
        "balanced": debit_total == credit_total,
    }


def _expected_gl_evidence(invoice_ref, currency):
    amount = _parse_exact_decimal(invoice_ref["amount"], _("Invoice amount"), max_places=2)
    return {
        "voucher_type": "Sales Invoice",
        "voucher_no": invoice_ref["number"],
        "currency": currency,
        "debit_total": _qty_text(amount, 2),
        "credit_total": _qty_text(amount, 2),
        "balanced": True,
    }


def _load_holdings_evidence(project, boq_header, currency, cutoff=None, blockers=None):
    """Derive historical authoritative holdings from verified current pool balances.

    The stored current pool summary is verified for arithmetic and against an
    independent current audit of dated GL movements and submitted release
    approvals/settlements.  Historical balances at ``cutoff`` are then derived
    by reversing dated post-cutoff GL movements, reservations and settlements
    (including settlement of a reservation approved before the cutoff).  Numeric
    drift in the current summary remains visible on the authoritative side and
    is never replaced with the forward reference replay.
    """
    if blockers is None and isinstance(cutoff, list):
        blockers = cutoff
        cutoff = None
    if blockers is None:
        blockers = []
    if cutoff in (None, ""):
        cutoff = getdate(frappe.utils.nowdate())
    elif not isinstance(cutoff, date):
        cutoff = _require_date(cutoff, _("As-of Date"))
    if not frappe.db.table_exists("Contract Held-Fund Pool"):
        blockers.append("Stored Contract Held-Fund Pool evidence is unavailable.")
        return None
    rows = (
        frappe.get_all(
            "Contract Held-Fund Pool",
            filters={"project": project, "boq_header": boq_header, "currency": currency},
            fields=[
                "name",
                "pool_key",
                "status",
                "currency",
                "company",
                "project",
                "receivable_account",
                "cost_center",
                "opening_as_of_date",
                "opening_booked_balance",
                "booked_withholdings",
                "settled_releases",
                "active_reservations",
                "available_amount",
            ],
            order_by="name asc",
            limit_page_length=0,
        )
        or []
    )
    normalized = []
    current_mismatches = []
    opening_total = ZERO
    booked_total = ZERO
    settled_total = ZERO
    active_total = ZERO
    available_total = ZERO
    tolerance = Decimal("0.01")
    for raw_pool in rows:
        pool = dict(raw_pool)
        status = str(pool.get("status") or "").strip()
        if status in ("Cancelled",):
            continue
        pool_name = str(pool.get("name") or "").strip()
        account = str(pool.get("receivable_account") or "").strip()
        cost_center = str(pool.get("cost_center") or "").strip()
        company = str(pool.get("company") or "").strip()
        opening_date_text = str(pool.get("opening_as_of_date") or "")[:10]
        if not pool_name or not account or not cost_center or not company or not opening_date_text:
            blockers.append(
                "Held-fund pool evidence requires a concrete account, cost center, company and opening date."
            )
            return None
        try:
            opening_date = _require_date(opening_date_text, _("Date"))
        except frappe.ValidationError as exc:
            blockers.append(f"Stored held-fund pool evidence is invalid: {exc}")
            return None
        if cutoff < opening_date:
            blockers.append(
                f"Held-fund pool {pool_name} historical cutoff precedes its opening date; history is insufficient."
            )
            return None
        try:
            opening = _parse_exact_decimal(
                pool.get("opening_booked_balance") or 0,
                _("Pool opening"),
                max_places=2,
                allow_negative=False,
            )
            booked = _parse_exact_decimal(
                pool.get("booked_withholdings") or 0,
                _("Pool booked"),
                max_places=2,
                allow_negative=False,
            )
            settled = _parse_exact_decimal(
                pool.get("settled_releases") or 0,
                _("Pool settled"),
                max_places=2,
                allow_negative=False,
            )
            active = _parse_exact_decimal(
                pool.get("active_reservations") or 0,
                _("Pool reservations"),
                max_places=2,
                allow_negative=False,
            )
            available = _parse_exact_decimal(
                pool.get("available_amount") or 0,
                _("Pool available"),
                max_places=2,
                allow_negative=True,
            )
        except frappe.ValidationError as exc:
            blockers.append(f"Stored held-fund pool evidence is invalid: {exc}")
            return None
        expected_available = opening + booked - settled - active
        if abs(expected_available - available) > tolerance:
            blockers.append(f"Stored held-fund pool {pool_name} available balance does not reconcile.")
            return None

        # Independent current audit of every dated movement for this pool.
        gl_rows = (
            frappe.get_all(
                "GL Entry",
                filters={
                    "company": company,
                    "account": account,
                    "project": project,
                    "cost_center": cost_center,
                    "is_cancelled": 0,
                },
                fields=[
                    "name",
                    "posting_date",
                    "debit",
                    "credit",
                    "voucher_type",
                    "voucher_no",
                ],
                limit_page_length=0,
            )
            or []
        )
        opening_gl = ZERO
        current_net_gl = ZERO
        post_gl_delta = ZERO
        current_gl_credits_after_opening = ZERO
        post_gl_credits = ZERO
        usable_gl_rows = 0
        for row in gl_rows:
            row = dict(row)
            voucher_type = str(row.get("voucher_type") or "").strip()
            voucher_no = str(row.get("voucher_no") or "").strip()
            posting_text = str(row.get("posting_date") or "")[:10]
            if not voucher_type or not voucher_no or not posting_text:
                blockers.append(
                    f"Held-fund pool {pool_name} has a GL movement without a native voucher identity or posting date."
                )
                return None
            try:
                posting_date = _require_date(posting_text, _("Posting Date"))
                debit = _parse_exact_decimal(
                    row.get("debit") or 0, _("GL debit"), max_places=2, allow_negative=False
                )
                credit = _parse_exact_decimal(
                    row.get("credit") or 0, _("GL credit"), max_places=2, allow_negative=False
                )
            except frappe.ValidationError as exc:
                blockers.append(f"Held-fund pool {pool_name} GL movement is invalid: {exc}")
                return None
            usable_gl_rows += 1
            delta = debit - credit
            current_net_gl += delta
            if posting_date > opening_date:
                current_gl_credits_after_opening += credit
            if posting_date <= opening_date:
                opening_gl += delta
            if posting_date > cutoff:
                post_gl_delta += delta
                post_gl_credits += credit
        if usable_gl_rows == 0:
            blockers.append(
                f"Independent held-fund GL movement evidence is unavailable for pool {pool_name}."
            )
            return None
        if abs(opening_gl - opening) > tolerance:
            blockers.append(
                f"Stored held-fund pool {pool_name} opening balance does not reconcile to GL opening."
            )
            return None

        releases = (
            frappe.get_all(
                "Contract Held-Fund Release",
                filters={"pool": pool_name},
                fields=[
                    "name",
                    "pool",
                    "docstatus",
                    "status",
                    "settlement_state",
                    "reservation_active",
                    "reserved_amount",
                    "settled_amount",
                    "cash_amount",
                    "offset_amount",
                    "posting_date",
                    "settlement_posting_date",
                    "commercial_approved_on",
                    "prepared_on",
                    "eligibility_date",
                    "creation",
                ],
                order_by="name asc",
                limit_page_length=0,
            )
            or []
        )
        current_settled_expected = ZERO
        current_active_expected = ZERO
        post_settled = ZERO
        post_active_reservations = ZERO
        settled_earlier_reservations_at_cutoff = ZERO
        for raw_release in releases:
            release = dict(raw_release)
            if cint(release.get("docstatus")) != 1:
                continue
            if str(release.get("status") or "").strip() == "Cancelled":
                continue
            release_name = str(release.get("name") or "").strip()
            state = str(release.get("settlement_state") or "").strip()
            approval_text = str(release.get("commercial_approved_on") or "").strip()
            if not approval_text:
                blockers.append(
                    f"Held-fund release {release_name} has no commercial approval date for historical movement reversal."
                )
                return None
            try:
                approval_date = _require_date(approval_text, _("Date"))
                reserved_amount = _parse_exact_decimal(
                    release.get("reserved_amount")
                    if release.get("reserved_amount") not in (None, "")
                    else "",
                    _("Value"),
                    max_places=2,
                    allow_negative=False,
                )
            except frappe.ValidationError as exc:
                blockers.append(
                    f"Held-fund release {release_name} is invalid for historical movement reversal: {exc}"
                )
                return None
            if state == "Settled":
                if cint(release.get("reservation_active")) != 0:
                    blockers.append(
                        f"Held-fund release {release_name} settled state has an inconsistent active reservation."
                    )
                    return None
                settle_text = str(release.get("settlement_posting_date") or "").strip()
                if not settle_text:
                    blockers.append(
                        f"Held-fund release {release_name} has no settlement posting date for historical movement reversal."
                    )
                    return None
                try:
                    settle_date = _require_date(settle_text, _("Posting Date"))
                    settled_amount = _parse_exact_decimal(
                        release.get("settled_amount")
                        if release.get("settled_amount") not in (None, "")
                        else "",
                        _("Value"),
                        max_places=2,
                        allow_negative=False,
                    )
                except frappe.ValidationError as exc:
                    blockers.append(
                        f"Held-fund release {release_name} is invalid for historical movement reversal: {exc}"
                    )
                    return None
                if settle_date < approval_date or reserved_amount <= ZERO or settled_amount <= ZERO:
                    blockers.append(
                        f"Held-fund release {release_name} has ambiguous reservation/settlement history."
                    )
                    return None
                if settle_date > opening_date:
                    current_settled_expected += settled_amount
                if settle_date > cutoff:
                    post_settled += settled_amount
                    if approval_date <= cutoff:
                        settled_earlier_reservations_at_cutoff += reserved_amount
            elif state in ("Not Settled", ""):
                if cint(release.get("reservation_active")) != 1 or reserved_amount <= ZERO:
                    blockers.append(
                        f"Held-fund release {release_name} has an inconsistent active reservation history."
                    )
                    return None
                current_active_expected += reserved_amount
                if approval_date > cutoff:
                    post_active_reservations += reserved_amount
            else:
                blockers.append(
                    f"Held-fund release {release_name} has ambiguous settlement history state '{state or 'blank'}'."
                )
                return None

        if abs(current_gl_credits_after_opening - current_settled_expected) > tolerance:
            blockers.append(
                f"Held-fund pool {pool_name} GL settlement postings do not reconcile to release settlements."
            )
            return None
        if abs(post_gl_credits - post_settled) > tolerance:
            blockers.append(
                f"Held-fund pool {pool_name} post-cutoff GL settlement postings do not reconcile to dated release settlements."
            )
            return None
        current_booked_expected = current_net_gl - opening_gl + current_settled_expected
        current_available_expected = (
            opening_gl + current_booked_expected - current_settled_expected - current_active_expected
        )
        current_components = (
            ("opening", opening, opening_gl),
            ("booked", booked, current_booked_expected),
            ("settled", settled, current_settled_expected),
            ("active", active, current_active_expected),
            ("available", available, current_available_expected),
        )
        mismatched = [
            label
            for label, stored_value, expected_value in current_components
            if abs(stored_value - expected_value) > tolerance
        ]
        if mismatched:
            current_mismatches.append({"pool": pool_name, "fields": mismatched})

        # Reverse dated post-cutoff movements from the stored current balances.
        historical_settled = settled - post_settled
        historical_active = active - post_active_reservations + settled_earlier_reservations_at_cutoff
        historical_booked = booked - post_gl_delta - post_settled
        historical_available = opening + historical_booked - historical_settled - historical_active
        if historical_settled < ZERO or historical_active < ZERO or historical_booked < ZERO:
            blockers.append(f"Held-fund pool {pool_name} historical reversal produced a negative component.")
            return None
        opening_total += opening
        booked_total += historical_booked
        settled_total += historical_settled
        active_total += historical_active
        available_total += historical_available
        normalized.append(
            {
                "name": pool_name,
                "pool_key": str(pool.get("pool_key") or ""),
                "status": status,
                "opening_booked_balance": _qty_text(opening, 2),
                "booked_withholdings": _qty_text(historical_booked, 2),
                "settled_releases": _qty_text(historical_settled, 2),
                "active_reservations": _qty_text(historical_active, 2),
                "available_amount": _qty_text(historical_available, 2),
            }
        )
    if not normalized:
        blockers.append("No stored held-fund/holdings evidence exists for this project and BOQ Header.")
        return None
    normalized.sort(key=lambda row: row["name"])
    result = {
        "rows": normalized,
        "currency": currency,
        "opening_total": _qty_text(opening_total, 2),
        "booked_total": _qty_text(booked_total, 2),
        "settled_total": _qty_text(settled_total, 2),
        "reservations_total": _qty_text(active_total, 2),
        "available_total": _qty_text(available_total, 2),
    }
    if current_mismatches:
        # Preserve genuine current-summary drift as a visible parity difference
        # even if a particular historical extraction would otherwise coincide.
        result["current_summary_mismatches"] = current_mismatches
    return result


def _release_effective_date(row):
    for field in ("commercial_approved_on", "prepared_on", "posting_date", "eligibility_date", "creation"):
        value = str(row.get(field) or "").strip()
        if value:
            return value[:10]
    return ""


def _load_holdings_movement_evidence(project, boq_header, currency, cutoff, blockers):
    if not frappe.db.table_exists("Contract Held-Fund Pool"):
        blockers.append("Independent held-fund pool movement evidence is unavailable.")
        return None
    pools = (
        frappe.get_all(
            "Contract Held-Fund Pool",
            filters={"project": project, "boq_header": boq_header, "currency": currency},
            fields=[
                "name",
                "pool_key",
                "status",
                "currency",
                "company",
                "project",
                "receivable_account",
                "cost_center",
                "opening_as_of_date",
                "opening_booked_balance",
                "booked_withholdings",
                "settled_releases",
                "active_reservations",
                "available_amount",
            ],
            order_by="name asc",
            limit_page_length=0,
        )
        or []
    )
    if not pools:
        blockers.append("Independent held-fund pool movement evidence is unavailable.")
        return None
    normalized = []
    opening_total = ZERO
    booked_total = ZERO
    settled_total = ZERO
    active_total = ZERO
    available_total = ZERO
    for raw_pool in pools:
        pool = dict(raw_pool)
        status = str(pool.get("status") or "").strip()
        if status in ("Cancelled",):
            continue
        pool_name = str(pool.get("name") or "").strip()
        account = str(pool.get("receivable_account") or "").strip()
        cost_center = str(pool.get("cost_center") or "").strip()
        company = str(pool.get("company") or "").strip()
        opening_date_text = str(pool.get("opening_as_of_date") or "")[:10]
        if not pool_name or not account or not cost_center or not company or not opening_date_text:
            blockers.append(
                "Held-fund pool movement evidence requires a concrete account, cost center, company and opening date."
            )
            return None
        try:
            opening_date = _require_date(opening_date_text, _("Date"))
        except frappe.ValidationError as exc:
            blockers.append(f"Held-fund pool movement evidence is invalid: {exc}")
            return None
        gl_rows = (
            frappe.get_all(
                "GL Entry",
                filters={
                    "company": company,
                    "account": account,
                    "project": project,
                    "cost_center": cost_center,
                    "is_cancelled": 0,
                },
                fields=["name", "posting_date", "debit", "credit", "voucher_type", "voucher_no"],
                limit_page_length=0,
            )
            or []
        )
        opening_gl = ZERO
        total_gl = ZERO
        gl_credits_after_opening = ZERO
        usable_gl_rows = 0
        for row in gl_rows:
            row = dict(row)
            voucher_type = str(row.get("voucher_type") or "").strip()
            voucher_no = str(row.get("voucher_no") or "").strip()
            posting_text = str(row.get("posting_date") or "")[:10]
            if not voucher_type or not voucher_no or not posting_text:
                blockers.append(
                    f"Held-fund pool {pool_name} has a GL movement without a native voucher identity or posting date."
                )
                return None
            try:
                posting_date = _require_date(posting_text, _("Posting Date"))
                debit = _parse_exact_decimal(
                    row.get("debit") or 0, _("GL debit"), max_places=2, allow_negative=False
                )
                credit = _parse_exact_decimal(
                    row.get("credit") or 0, _("GL credit"), max_places=2, allow_negative=False
                )
            except frappe.ValidationError as exc:
                blockers.append(f"Held-fund pool {pool_name} GL movement is invalid: {exc}")
                return None
            if posting_date > cutoff:
                continue
            usable_gl_rows += 1
            delta = debit - credit
            total_gl += delta
            if posting_date > opening_date:
                gl_credits_after_opening += credit
            if posting_date <= opening_date:
                opening_gl += delta
        if usable_gl_rows == 0:
            blockers.append(
                f"Independent held-fund GL movement evidence is unavailable for pool {pool_name} at the cutoff."
            )
            return None
        releases = (
            frappe.get_all(
                "Contract Held-Fund Release",
                filters={"pool": pool_name},
                fields=[
                    "name",
                    "pool",
                    "docstatus",
                    "status",
                    "settlement_state",
                    "reservation_active",
                    "reserved_amount",
                    "settled_amount",
                    "cash_amount",
                    "offset_amount",
                    "posting_date",
                    "settlement_posting_date",
                    "commercial_approved_on",
                    "prepared_on",
                    "eligibility_date",
                    "creation",
                ],
                order_by="name asc",
                limit_page_length=0,
            )
            or []
        )
        settled = ZERO
        active = ZERO
        settlement_release_events = ZERO
        for raw_release in releases:
            release = dict(raw_release)
            if cint(release.get("docstatus")) != 1:
                continue
            if str(release.get("status") or "").strip() == "Cancelled":
                continue
            release_name = str(release.get("name") or "").strip()
            state = str(release.get("settlement_state") or "").strip()
            approval_text = str(release.get("commercial_approved_on") or "").strip()
            if not approval_text:
                blockers.append(
                    f"Held-fund release {release_name} has no commercial approval date for movement replay."
                )
                return None
            try:
                approval_date = _require_date(approval_text, _("Date"))
                reserved_amount = _parse_exact_decimal(
                    release.get("reserved_amount")
                    if release.get("reserved_amount") not in (None, "")
                    else "",
                    _("Value"),
                    max_places=2,
                    allow_negative=False,
                )
            except frappe.ValidationError as exc:
                blockers.append(f"Held-fund release {release_name} is invalid: {exc}")
                return None
            if state == "Settled":
                if cint(release.get("reservation_active")) != 0:
                    blockers.append(
                        f"Held-fund release {release_name} settled state has an inconsistent active reservation."
                    )
                    return None
                settle_date_text = str(release.get("settlement_posting_date") or "").strip()
                if not settle_date_text:
                    blockers.append(
                        f"Held-fund release {release_name} has no settlement posting date for movement replay."
                    )
                    return None
                try:
                    settle_date = _require_date(settle_date_text, _("Posting Date"))
                    settled_amount = _parse_exact_decimal(
                        release.get("settled_amount")
                        if release.get("settled_amount") not in (None, "")
                        else "",
                        _("Value"),
                        max_places=2,
                        allow_negative=False,
                    )
                except frappe.ValidationError as exc:
                    blockers.append(f"Held-fund release {release_name} is invalid: {exc}")
                    return None
                if settle_date < approval_date or reserved_amount <= ZERO or settled_amount <= ZERO:
                    blockers.append(
                        f"Held-fund release {release_name} has ambiguous reservation/settlement history."
                    )
                    return None
                if settle_date <= cutoff and settle_date > opening_date:
                    settlement_release_events += settled_amount
                if settle_date <= cutoff:
                    settled += settled_amount
                elif approval_date <= cutoff:
                    # The reservation existed before cutoff and was settled later.
                    active += reserved_amount
            elif state in ("Not Settled", ""):
                if cint(release.get("reservation_active")) != 1 or reserved_amount <= ZERO:
                    blockers.append(
                        f"Held-fund release {release_name} has an inconsistent active reservation history."
                    )
                    return None
                if approval_date <= cutoff:
                    active += reserved_amount
            else:
                blockers.append(
                    f"Held-fund release {release_name} has ambiguous settlement history state '{state or 'blank'}'."
                )
                return None
        if abs(gl_credits_after_opening - settlement_release_events) > Decimal("0.01"):
            blockers.append(
                f"Held-fund pool {pool_name} GL settlement postings do not reconcile to dated release settlements at the cutoff."
            )
            return None
        booked = (total_gl - opening_gl) + settled
        available = opening_gl + booked - settled - active
        opening_total += opening_gl
        booked_total += booked
        settled_total += settled
        active_total += active
        available_total += available
        normalized.append(
            {
                "name": pool_name,
                "pool_key": str(pool.get("pool_key") or ""),
                "status": status,
                "opening_booked_balance": _qty_text(opening_gl, 2),
                "booked_withholdings": _qty_text(booked, 2),
                "settled_releases": _qty_text(settled, 2),
                "active_reservations": _qty_text(active, 2),
                "available_amount": _qty_text(available, 2),
            }
        )
    if not normalized:
        blockers.append("No independent held-fund movement evidence exists for this scope.")
        return None
    normalized.sort(key=lambda row: row["name"])
    return {
        "rows": normalized,
        "currency": currency,
        "opening_total": _qty_text(opening_total, 2),
        "booked_total": _qty_text(booked_total, 2),
        "settled_total": _qty_text(settled_total, 2),
        "reservations_total": _qty_text(active_total, 2),
        "available_total": _qty_text(available_total, 2),
    }


def _load_approved_ipc_rows(project, boq_header, currency):
    if not frappe.db.table_exists("IPC Calculation"):
        return []
    rows = (
        frappe.get_all(
            "IPC Calculation",
            filters={"project": project, "boq_header": boq_header, "currency": currency},
            fields=[
                "name",
                "project",
                "boq_header",
                "ipc_period_start",
                "ipc_period_end",
                "currency",
                "status",
                "approved_net_payable",
                "linked_sales_invoice",
                "approved_snapshot_sha256",
                "source_response_hash",
                "evidence_manifest_hash",
                "deduction_schedule_hash",
                "contract_certificate",
                "cutoff_date",
                "sequence_no",
                "ipc_number",
            ],
            order_by="name asc",
            limit_page_length=0,
        )
        or []
    )
    return [dict(row) for row in rows]


def _validate_approved_doc(row, project, boq_header, currency, period_start, period_end, blockers):
    doc = dict(row)
    if str(doc.get("project") or "") != str(project):
        blockers.append(f"Approved IPC {doc.get('name')} belongs to a foreign Project.")
        return None
    if str(doc.get("boq_header") or "") != str(boq_header):
        blockers.append(f"Approved IPC {doc.get('name')} belongs to a foreign BOQ Header.")
        return None
    if str(doc.get("currency") or "") != currency:
        blockers.append(f"Approved IPC {doc.get('name')} has a foreign currency.")
        return None
    if str(doc.get("ipc_period_start") or "")[:10] != period_start.isoformat():
        blockers.append(f"Approved IPC {doc.get('name')} period start does not match.")
        return None
    if str(doc.get("ipc_period_end") or "")[:10] != period_end.isoformat():
        blockers.append(f"Approved IPC {doc.get('name')} period end does not match.")
        return None
    stored_hash = str(doc.get("approved_snapshot_sha256") or "").strip().lower()
    if not HEX64_RE.fullmatch(stored_hash):
        blockers.append(f"Approved IPC {doc.get('name')} has no verifiable approved snapshot hash.")
        return None
    doc["approved_snapshot_sha256"] = stored_hash
    cert_name = str(doc.get("contract_certificate") or "").strip()
    if cert_name:
        cert = frappe.db.get_value(
            "IPC Contract Certificate",
            cert_name,
            [
                "name",
                "project",
                "lead_boq_header",
                "currency",
                "status",
                "approved_snapshot_sha256",
            ],
            as_dict=True,
        )
        if not cert:
            blockers.append(f"Approved IPC {doc.get('name')} links a missing Contract Certificate.")
            return None
        if str(cert.get("project") or "") != str(project) or str(cert.get("currency") or "") != currency:
            blockers.append(f"Contract Certificate {cert_name} scope does not match.")
            return None
        if str(cert.get("status") or "") not in APPROVED_IPC_STATUSES:
            blockers.append(f"Contract Certificate {cert_name} is not approved.")
            return None
        cert_hash = str(cert.get("approved_snapshot_sha256") or "").strip().lower()
        if not HEX64_RE.fullmatch(cert_hash):
            blockers.append(f"Contract Certificate {cert_name} has no verifiable approved snapshot hash.")
            return None
    return doc


def _authoritative_accepted_totals(doc, items, stages, units, blockers):
    snapshots = (
        frappe.get_all(
            "IPC Measurement Snapshot",
            filters={"parent": doc.get("name"), "parenttype": "IPC Calculation"},
            fields=[
                "name",
                "parent",
                "boq_item",
                "boq_item_stage",
                "project_location",
                "location_ref",
                "cum_accepted_qty",
            ],
            limit_page_length=0,
        )
        or []
    )
    totals: dict[tuple, Decimal] = {}
    if snapshots:
        for row in snapshots:
            item_id = str(row.get("boq_item") or "").strip()
            if item_id not in items:
                blockers.append(f"IPC snapshot row references unknown BOQ Item {item_id}.")
                return None
            stage_id = str(row.get("boq_item_stage") or "").strip() or None
            if stage_id:
                stage = stages.get(stage_id)
                if not stage or stage.get("boq_item") != item_id:
                    blockers.append("IPC snapshot row references an invalid BOQ Item Stage.")
                    return None
            location = str(row.get("project_location") or "").strip() or None
            if location and location not in units:
                blockers.append("IPC snapshot row references a foreign Project Location.")
                return None
            uom = str(items[item_id].get("unit") or "").strip()
            if not uom:
                blockers.append(f"BOQ Item {item_id} has no UOM.")
                return None
            qty = _parse_exact_decimal(
                row.get("cum_accepted_qty") if row.get("cum_accepted_qty") not in (None, "") else 0,
                _("IPC snapshot accepted quantity"),
                max_places=3,
            )
            key = (item_id, stage_id, location, uom)
            totals[key] = totals.get(key, ZERO) + qty
    else:
        item_rows = (
            frappe.get_all(
                "IPC Calculation Item",
                filters={"parent": doc.get("name"), "parenttype": "IPC Calculation"},
                fields=["name", "boq_item", "current_certified_cum_qty", "approved_qty"],
                limit_page_length=0,
            )
            or []
        )
        if not item_rows:
            blockers.append(f"Approved IPC {doc.get('name')} has no stored measurement snapshots or items.")
            return None
        for row in item_rows:
            item_id = str(row.get("boq_item") or "").strip()
            if item_id not in items:
                blockers.append(f"IPC item row references unknown BOQ Item {item_id}.")
                return None
            raw_qty = row.get("current_certified_cum_qty")
            if raw_qty in (None, ""):
                raw_qty = row.get("approved_qty")
            qty = _parse_exact_decimal(
                raw_qty if raw_qty not in (None, "") else 0,
                _("IPC item accepted quantity"),
                max_places=3,
            )
            uom = str(items[item_id].get("unit") or "").strip()
            if not uom:
                blockers.append(f"BOQ Item {item_id} has no UOM.")
                return None
            key = (item_id, None, None, uom)
            totals[key] = totals.get(key, ZERO) + qty
    rows = []
    for (item_id, stage_id, location, uom), qty in sorted(
        totals.items(), key=lambda pair: (pair[0][0], pair[0][1] or "", pair[0][2] or "", pair[0][3])
    ):
        rows.append(
            {
                "boq_item": item_id,
                "boq_item_stage": stage_id,
                "project_location": location,
                "uom": uom,
                "qty": _qty_text(qty, 3 if qty.as_tuple().exponent <= -3 else 2),
            }
        )
    return rows


def _reconcile_three_b_receipts(key, receipts, expected, blockers):
    """Reconcile actual 3B receipts without assuming one cash-only settlement voucher.

    A 3B certificate may have an earlier advance/partial receipt allocated to the invoice
    followed by the final settlement receipt carrying the non-cash deductions.  The
    checkpoint cash is the settlement cash due; the checkpoint deductions include both
    settlement deductions and prior receipt allocations (the advance component).
    """
    rows = list(receipts.get("rows") or ())
    if not rows:
        blockers.append(f"3B checkpoint {key}: actual cash receipts are missing.")
        return None
    settlement_rows = []
    prior_rows = []
    for raw_row in rows:
        row = dict(raw_row)
        try:
            paid = Decimal(str(row.get("paid_amount") or "0"))
            deductions = Decimal(str(row.get("deductions_amount") or "0"))
            allocated = Decimal(str(row.get("allocated_amount") or "0"))
        except (InvalidOperation, ValueError):
            blockers.append(f"3B checkpoint {key}: actual receipt evidence is invalid.")
            return None
        if paid < ZERO or deductions < ZERO or allocated < ZERO:
            blockers.append(f"3B checkpoint {key}: actual receipt evidence contains a negative amount.")
            return None
        if paid + deductions != allocated:
            blockers.append(
                f"3B checkpoint {key}: actual receipt cash plus deductions does not reconcile to its invoice allocation."
            )
            return None
        if deductions > ZERO or paid == expected["cash"]:
            settlement_rows.append((row, paid, deductions, allocated))
        else:
            prior_rows.append((row, paid, deductions, allocated))
    if not settlement_rows:
        blockers.append(f"3B checkpoint {key}: actual settlement cash receipt is missing.")
        return None
    settlement_cash = sum((paid for _row, paid, _deductions, _allocated in settlement_rows), ZERO)
    settlement_deductions = sum((deductions for _row, _paid, deductions, _allocated in settlement_rows), ZERO)
    prior_allocations = ZERO
    for row, paid, deductions, allocated in prior_rows:
        if deductions != ZERO or paid != allocated:
            blockers.append(
                f"3B checkpoint {key}: prior receipt {row.get('payment_entry')} does not reconcile as a prior allocation."
            )
            return None
        prior_allocations += allocated
    if settlement_cash != expected["cash"]:
        blockers.append(
            f"3B checkpoint {key}: actual settlement cash receipts do not match the expected cash proof."
        )
        return None
    if Decimal(str(receipts.get("allocated_total") or "0")) != expected["invoice"]:
        blockers.append(f"3B checkpoint {key}: actual receipt allocations do not match the invoice total.")
        return None
    if settlement_deductions + prior_allocations != expected["deductions"]:
        blockers.append(
            f"3B checkpoint {key}: actual receipt deductions plus prior advance allocations do not match the proof."
        )
        return None
    if expected["cash"] + expected["deductions"] != expected["invoice"]:
        blockers.append(f"3B checkpoint {key}: checkpoint amounts do not reconcile to the invoice.")
        return None
    classified_rows = []
    for row, _paid, _deductions, _allocated in settlement_rows:
        classified_rows.append({**row, "role": "settlement"})
    for row, _paid, _deductions, _allocated in prior_rows:
        classified_rows.append({**row, "role": "prior_allocation"})
    classified_rows.sort(key=lambda row: (row.get("posting_date") or "", row.get("payment_entry") or ""))
    return {
        "rows": classified_rows,
        "settlement_rows": [row.get("payment_entry") for row, *_rest in settlement_rows],
        "prior_rows": [row.get("payment_entry") for row, *_rest in prior_rows],
        "settlement_cash_total": _qty_text(settlement_cash, 2),
        "settlement_deductions_total": _qty_text(settlement_deductions, 2),
        "prior_allocations_total": _qty_text(prior_allocations, 2),
        "actual_cash_total": receipts.get("cash_total"),
        "actual_deductions_total": receipts.get("deductions_total"),
    }


def _derive_three_b_proof(project, boq_header, currency, blockers, *, as_of_date=None):
    approved_rows = [
        row
        for row in _load_approved_ipc_rows(project, boq_header, currency)
        if str(row.get("status") or "") in APPROVED_IPC_STATUSES
    ]
    normalized = {}
    provenance = {}
    seen_ipcs = set()
    seen_invoices = set()
    for key, expected in THREE_B_CHECKPOINTS.items():
        candidates = []
        for row in approved_rows:
            try:
                net = _parse_exact_decimal(
                    row.get("approved_net_payable"), _("Approved net payable"), max_places=2
                )
            except frappe.ValidationError:
                continue
            if net != expected["cash"]:
                continue
            start = _require_date(row.get("ipc_period_start"), _("Period Start"))
            end = _require_date(row.get("ipc_period_end"), _("Period End"))
            invoice_name = str(row.get("linked_sales_invoice") or "").strip()
            si_doc = _load_sales_invoice_document(invoice_name, project, boq_header, currency, [], quiet=True)
            if not si_doc or si_doc["grand_total"] != expected["invoice"]:
                continue
            if si_doc["grand_total"] - net != expected["deductions"]:
                continue
            candidates.append((row, start, end, si_doc))
        if len(candidates) != 1:
            blockers.append(
                f"3B checkpoint {key} could not be verified against a unique stored approved IPC/invoice pair."
            )
            return None, None
        row, start, end, si_doc = candidates[0]
        doc = _load_approved_ipc_document(str(row.get("name") or ""), blockers)
        if not doc:
            return None, None
        approved_hash = _verify_approved_ipc_hash(doc, blockers, f"Approved IPC {doc.get('name')}")
        if not approved_hash:
            return None, None
        summaries = _matching_summary_row(doc, project, boq_header, start, end, currency)
        if len(summaries) != 1:
            blockers.append(
                f"3B checkpoint {key}: linked Sales Invoice IPC Summary is missing or does not match the approved snapshot."
            )
            return None, None
        summary = summaries[0]
        try:
            summary_gross = _parse_exact_decimal(
                summary.get("gross_due_incl_vat"), _("Summary gross due"), max_places=2
            )
            summary_net = _parse_exact_decimal(
                summary.get("approved_net_payable"), _("Summary approved net payable"), max_places=2
            )
        except frappe.ValidationError as exc:
            blockers.append(f"3B checkpoint {key}: Sales Invoice IPC Summary is invalid: {exc}")
            return None, None
        if summary_gross != expected["invoice"] or summary_net != expected["cash"]:
            blockers.append(f"3B checkpoint {key}: Sales Invoice IPC Summary amounts do not reconcile.")
            return None, None
        if str(summary.get("approved_snapshot_sha256") or "").strip().lower() != approved_hash:
            blockers.append(f"3B checkpoint {key}: Sales Invoice IPC Summary approved hash does not match.")
            return None, None
        receipts = _load_invoice_receipts(
            si_doc["name"], project, currency, as_of_date, blockers, require_project=True
        )
        if receipts is None:
            return None, None
        if receipts["mixed_invoice_receipts"]:
            blockers.append(f"3B checkpoint {key}: receipt voucher mixes multiple invoices.")
            return None, None
        classified_receipts = _reconcile_three_b_receipts(key, receipts, expected, blockers)
        if classified_receipts is None:
            return None, None
        register_result = _load_real_register_evidence(project, boq_header, currency, doc, blockers)
        if not register_result:
            return None, None
        if (
            register_result["register_payload_mismatch_count"] != 0
            or register_result["header_mismatch_count"] != 0
            or int(register_result["evidence"]["mismatch_count"]) != 0
        ):
            blockers.append(f"3B checkpoint {key}: real IPC register reports a reconciliation mismatch.")
            return None, None
        register_row = register_result["evidence"]["rows"][0]
        if (
            register_row["has_reconciliation_mismatch"] != 0
            or register_row["approved_net_payable"] != _qty_text(expected["cash"], 2)
            or register_row["invoice_amount"] != _qty_text(expected["invoice"], 2)
            or register_row["invoice_variance"] != _qty_text(ZERO, 2)
            or register_row["outstanding_amount"] != _qty_text(ZERO, 2)
            or register_row["linked_sales_invoice"] != si_doc["name"]
        ):
            blockers.append(f"3B checkpoint {key}: real IPC register row does not tie to the proof.")
            return None, None
        if str(doc.get("name") or "") in seen_ipcs or si_doc["name"] in seen_invoices:
            blockers.append(
                f"3B checkpoint {key}: checkpoint evidence must use distinct approved IPC and invoice records."
            )
            return None, None
        seen_ipcs.add(str(doc.get("name") or ""))
        seen_invoices.add(si_doc["name"])
        normalized[key] = {
            "currency": "EGP",
            "invoice": _qty_text(expected["invoice"], 2),
            "deductions": _qty_text(expected["deductions"], 2),
            "cash": _qty_text(expected["cash"], 2),
        }
        provenance[key] = {
            "ipc_calculation": str(doc.get("name") or ""),
            "sales_invoice": si_doc["name"],
            "approved_snapshot_sha256": approved_hash,
            "register_mismatch_count": 0,
            "register_row_sha256": _fingerprint(register_result["evidence"]),
            "receipts_sha256": _fingerprint(classified_receipts),
            "actual_cash_total": classified_receipts["actual_cash_total"],
            "settlement_cash_total": classified_receipts["settlement_cash_total"],
            "settlement_deductions_total": classified_receipts["settlement_deductions_total"],
            "prior_allocations_total": classified_receipts["prior_allocations_total"],
            "receipts": classified_receipts["rows"],
        }
    return normalized, provenance


def verify_three_b_history_proof(
    project,
    boq_header,
    *,
    currency="EGP",
    as_of_date=None,
    user=None,
):
    """Verify the separately scoped historical 3B checkpoint proof without writes."""
    _authorize_cutover(project, boq_header, user)
    if currency != "EGP":
        frappe.throw(_("The two-period parity proof requires EGP."), frappe.ValidationError)
    review_date = _require_date(as_of_date, _("As-of Date")) if as_of_date not in (None, "") else None
    blockers = []
    try:
        checkpoints, provenance = _derive_three_b_proof(
            project, boq_header, currency, blockers, as_of_date=review_date
        )
    except frappe.ValidationError as exc:
        blockers.append(str(exc))
        checkpoints, provenance = None, None
    base = {
        "project": project,
        "boq_header": boq_header,
        "currency": "EGP",
        "as_of_date": review_date.isoformat() if review_date else None,
        "read_only": True,
        "dry_run": True,
        "mutations_permitted": False,
        "cutover_authorized": False,
        "cutover_performed": False,
        "ledger_posting": False,
    }
    if checkpoints is None:
        return {
            **base,
            "verified": False,
            "passed": False,
            "cutover_ready": False,
            "authority_verified": False,
            "verification_status": "blocked",
            "blockers": sorted(set(blockers)),
            "checkpoints": {},
            "provenance": {},
            "register_mismatch_count": None,
            "actual_cash_receipts": [],
        }
    receipts = []
    for key in sorted(provenance):
        for row in provenance[key].get("receipts") or ():
            receipts.append({"checkpoint": key, **row})
    return {
        **base,
        "verified": True,
        "passed": True,
        "cutover_ready": False,
        "authority_verified": True,
        "verification_status": "verified",
        "blockers": [],
        "checkpoints": checkpoints,
        "provenance": provenance,
        "register_mismatch_count": 0,
        "actual_cash_receipts": receipts,
    }


def _derive_period_authority(
    project,
    boq_header,
    currency,
    period_id,
    period_start,
    period_end,
    items,
    stages,
    units,
):
    blockers = []
    reference_ledger = _accepted_ledger_evidence(
        project, boq_header, period_start, period_end, currency, items, stages, units
    )
    reference_totals = reference_ledger["accepted_totals"]
    reference_provenance = reference_ledger["provenance"]
    blockers.extend(reference_ledger.pop("blockers", []))
    summary, si_doc = _find_period_sales_invoice_summary(
        project, boq_header, period_start, period_end, currency, blockers
    )
    reference_invoice = None
    reference_register = None
    reference_receipts = None
    if summary and si_doc:
        reference_invoice = _reference_invoice_from_summary(
            summary, si_doc, project, boq_header, currency, blockers
        )
        register_result = _reference_register_evidence(
            summary,
            si_doc,
            reference_invoice,
            project,
            boq_header,
            period_start,
            period_end,
            currency,
            period_end,
            blockers,
        )
        if register_result:
            reference_register = register_result["evidence"]
            reference_receipts = register_result["receipts"]
    reference_gl = (
        _expected_gl_evidence(reference_invoice, currency) if reference_invoice is not None else None
    )
    reference_holdings = _load_holdings_movement_evidence(project, boq_header, currency, period_end, blockers)

    approved_rows = [
        row
        for row in _load_approved_ipc_rows(project, boq_header, currency)
        if str(row.get("status") or "") in APPROVED_IPC_STATUSES
        and str(row.get("ipc_period_start") or "")[:10] == period_start.isoformat()
        and str(row.get("ipc_period_end") or "")[:10] == period_end.isoformat()
    ]
    approved_doc = None
    approved_hash = None
    authoritative_totals = None
    authoritative_invoice = None
    authoritative_register = None
    authoritative_gl = None
    authoritative_holdings = None
    if not approved_rows:
        blockers.append(
            f"Period {period_id}: no approved stored IPC Calculation matches project/header/period/currency."
        )
    elif len(approved_rows) > 1:
        blockers.append(f"Period {period_id}: multiple approved stored IPC Calculations are ambiguous.")
    else:
        approved_row = _validate_approved_doc(
            approved_rows[0], project, boq_header, currency, period_start, period_end, blockers
        )
        if approved_row:
            approved_doc = _load_approved_ipc_document(str(approved_row.get("name") or ""), blockers)
            if approved_doc:
                label = f"Approved IPC {approved_row.get('name')}"
                approved_hash = _verify_approved_ipc_hash(approved_doc, blockers, label)
                if approved_hash:
                    authoritative_totals = _authoritative_accepted_totals(
                        approved_doc, items, stages, units, blockers
                    )
                    authoritative_invoice = _bridge_invoice_from_approved_ipc(
                        approved_doc,
                        project,
                        boq_header,
                        currency,
                        approved_hash,
                        blockers,
                        label,
                    )
                    linked_si_name = str(approved_doc.get("linked_sales_invoice") or "").strip()
                    linked_si = _load_sales_invoice_document(
                        linked_si_name, project, boq_header, currency, blockers
                    )
                    if linked_si:
                        matching_summaries = _matching_summary_row(
                            approved_doc,
                            project,
                            boq_header,
                            period_start,
                            period_end,
                            currency,
                        )
                        if len(matching_summaries) != 1:
                            blockers.append(
                                f"{label}: linked Sales Invoice IPC Summary is missing or does not match the approved snapshot."
                            )
                    register_result = _load_real_register_evidence(
                        project, boq_header, currency, approved_doc, blockers
                    )
                    if register_result:
                        authoritative_register = register_result["evidence"]
                    authoritative_gl = _load_gl_evidence(linked_si_name, currency, period_end, blockers)
                    authoritative_holdings = _load_holdings_evidence(
                        project, boq_header, currency, period_end, blockers
                    )

    if blockers:
        return {
            "blockers": blockers,
            "reference": None,
            "authoritative": None,
        }
    if not all(
        item is not None
        for item in (
            reference_invoice,
            reference_register,
            reference_gl,
            reference_holdings,
            authoritative_totals,
            authoritative_invoice,
            authoritative_register,
            authoritative_gl,
            authoritative_holdings,
        )
    ):
        return {
            "blockers": blockers or [f"Period {period_id}: independent authority evidence is incomplete."],
            "reference": None,
            "authoritative": None,
        }

    reference_hashes = {
        "approved_snapshot_sha256": reference_invoice["approved_snapshot_sha256"],
        "invoice_sha256": _fingerprint(reference_invoice),
        "register_sha256": _fingerprint(reference_register),
        "gl_sha256": _fingerprint(reference_gl),
        "holdings_sha256": _fingerprint(reference_holdings),
        "accepted_totals_sha256": _fingerprint(reference_totals),
    }
    authoritative_hashes = {
        "approved_snapshot_sha256": approved_hash,
        "invoice_sha256": _fingerprint(authoritative_invoice),
        "register_sha256": _fingerprint(authoritative_register),
        "gl_sha256": _fingerprint(authoritative_gl),
        "holdings_sha256": _fingerprint(authoritative_holdings),
        "accepted_totals_sha256": _fingerprint(authoritative_totals),
    }
    authoritative_provenance_payload = {
        "doctype": "IPC Calculation",
        "project": project,
        "boq_header": boq_header,
        "period_id": period_id,
        "period_start": period_start.isoformat(),
        "period_end": period_end.isoformat(),
        "currency": currency,
        "record_ids": [str(approved_doc.get("name") or "")],
        "approved_snapshot_sha256": approved_hash,
    }
    reference = {
        "source": REFERENCE_SOURCE,
        "provenance": reference_provenance,
        "accepted_totals": reference_totals,
        "invoice": reference_invoice,
        "register": reference_register,
        "gl": reference_gl,
        "holdings": reference_holdings,
        "hashes": reference_hashes,
    }
    authoritative = {
        "source": AUTHORITATIVE_SOURCE,
        "provenance": {
            "doctype": "IPC Calculation",
            "record_ids": [str(approved_doc.get("name") or "")],
            "sha256": _fingerprint(authoritative_provenance_payload),
        },
        "accepted_totals": authoritative_totals,
        "invoice": authoritative_invoice,
        "register": authoritative_register,
        "gl": authoritative_gl,
        "holdings": authoritative_holdings,
        "hashes": authoritative_hashes,
    }
    return {
        "blockers": blockers,
        "reference": reference,
        "authoritative": authoritative,
        "reference_receipts": reference_receipts,
    }


def _compare_parity_field(differences, period_id, field, reference_value, authoritative_value):
    if _canonical_json(reference_value) != _canonical_json(authoritative_value):
        differences.append(
            {
                "period_id": period_id,
                "field": field,
                "reference_value": reference_value,
                "authoritative_value": authoritative_value,
            }
        )


def rollback_guidance():
    """Return non-destructive rollback guidance required by Q06."""
    return {
        "mode": "non_destructive_suspend_and_restore",
        "destructive_actions_permitted": False,
        "steps": [
            _("Preserve a verified database and files backup before any cutover activation."),
            _(
                "Retain the approved mapping manifest, signed unit splits, precision exceptions, event history and before/after counts."
            ),
            _("Stop new unit entries by suspending the operating switches; do not delete accepted work."),
            _("Reconcile post-cutover postings, register, GL, holdings and hashes before reverting scope."),
            _(
                "Never delete accepted Progress Measurement rows, frozen IPC snapshots, approved certificates or posted vouchers to restore a display."
            ),
            _("Restore original flags only after QS and Finance reconcile and confirm retained history."),
        ],
        "evidence_to_retain": [
            "mapping_manifest",
            "signed_unit_splits",
            "precision_exceptions",
            "event_history",
            "before_after_counts",
            "two_period_parity_evidence",
            "historical_hashes",
            "3b_checkpoints_100580_92488",
        ],
        "never_do": [
            "delete_accepted_measurements",
            "rewrite_frozen_snapshots",
            "delete_posted_vouchers",
            "auto_round_legacy_3dp",
            "auto_divide_legacy_totals",
        ],
    }


PACK_REQUIRED_KEYS = (
    "period_id",
    "source",
    "evidence_id",
    "provenance",
    "captured_at",
    "captured_by",
    "project",
    "boq_header",
    "currency",
    "period_start",
    "period_end",
    "accepted_totals",
    "invoice",
    "register",
    "gl",
    "holdings",
    "hashes",
    "content_sha256",
)
PACK_ALLOWED_KEYS = frozenset((*PACK_REQUIRED_KEYS, "source_document"))


def _validate_pack_shell(
    pack,
    *,
    side,
    period_id,
    project,
    boq_header,
    currency,
    period_start,
    period_end,
    as_of_date,
    items,
    stages,
    units,
    seen_evidence_ids,
):
    pack = _require_dict(pack, _("Evidence pack"))
    unknown = set(pack.keys()) - PACK_ALLOWED_KEYS
    if unknown:
        frappe.throw(
            _("{0} evidence pack contains unsupported fields.").format(side),
            frappe.ValidationError,
        )
    missing = [key for key in PACK_REQUIRED_KEYS if key not in pack or pack.get(key) in (None, "")]
    if missing:
        frappe.throw(
            _("{0} evidence pack is missing required field(s): {1}.").format(side, ", ".join(missing[:5])),
            frappe.ValidationError,
        )
    if str(pack.get("period_id") or "").strip() != str(period_id):
        frappe.throw(_("{0} evidence period_id does not match.").format(side), frappe.ValidationError)
    source = _require_nonempty_text(pack.get("source"), _("Source"), 200)
    evidence_id = _require_nonempty_text(pack.get("evidence_id"), _("Evidence ID"), 200)
    if evidence_id in seen_evidence_ids:
        frappe.throw(_("Duplicate evidence_id in two-period evidence."), frappe.ValidationError)
    seen_evidence_ids.add(evidence_id)
    _verify_human_actor(pack.get("captured_by"), _("Captured By"), allowed_roles=CUTOVER_ROLES)
    if str(pack.get("project") or "").strip() != str(project):
        frappe.throw(_("{0} evidence belongs to a foreign Project.").format(side), frappe.ValidationError)
    if str(pack.get("boq_header") or "").strip() != str(boq_header):
        frappe.throw(_("{0} evidence belongs to a foreign BOQ Header.").format(side), frappe.ValidationError)
    if str(pack.get("currency") or "").strip() != currency:
        frappe.throw(_("{0} evidence currency must be {1}.").format(side, currency), frappe.ValidationError)
    pack_start = _require_date(pack.get("period_start"), _("Period Start"))
    pack_end = _require_date(pack.get("period_end"), _("Period End"))
    if pack_start != period_start or pack_end != period_end:
        frappe.throw(
            _("{0} evidence period does not match the scoped period.").format(side),
            frappe.ValidationError,
        )
    captured_at = _require_datetime(pack.get("captured_at"), _("Captured At"))
    if captured_at <= datetime.combine(period_end, time(23, 59, 59)):
        frappe.throw(
            _("{0} evidence is stale: it was captured before the period ended.").format(side),
            frappe.ValidationError,
        )
    if as_of_date is not None and captured_at.date() > as_of_date:
        frappe.throw(
            _("{0} evidence is from the future or captured after the review date.").format(side),
            frappe.ValidationError,
        )
    declared_hash = str(pack.get("content_sha256") or "").strip().lower()
    if not HEX64_RE.fullmatch(declared_hash):
        frappe.throw(_("{0} evidence content_sha256 is invalid.").format(side), frappe.ValidationError)
    actual_hash = compute_evidence_content_hash(pack)
    if declared_hash != actual_hash:
        frappe.throw(
            _("{0} evidence content hash does not verify (tampered evidence).").format(side),
            frappe.ValidationError,
        )
    provenance = _require_dict(pack.get("provenance"), _("Provenance"))
    if set(provenance.keys()) != {"doctype", "record_ids", "sha256"}:
        frappe.throw(_("{0} evidence provenance schema is incomplete.").format(side), frappe.ValidationError)
    if not isinstance(provenance.get("record_ids"), list) or not provenance.get("record_ids"):
        frappe.throw(
            _("{0} evidence provenance requires stable record identifiers.").format(side),
            frappe.ValidationError,
        )
    accepted_totals = _validate_accepted_totals(
        pack.get("accepted_totals"), project, boq_header, items, stages, units
    )
    for label in ("invoice", "register", "gl", "holdings", "hashes"):
        _require_nonempty_container(pack.get(label), _(label.title() + " evidence"))
        _validate_currency_tree(pack.get(label), label.title())
    if not isinstance(pack.get("hashes"), dict):
        frappe.throw(_("Hashes evidence must be an object."), frappe.ValidationError)
    for key, value in pack.get("hashes").items():
        _require_nonempty_text(key, _("Hash Name"), 200)
        if not HEX64_RE.fullmatch(str(value or "").strip().lower()):
            frappe.throw(_("Hash evidence values must be verified SHA-256 digests."), frappe.ValidationError)
    return {
        "side": side,
        "source": source,
        "evidence_id": evidence_id,
        "provenance": provenance,
        "period_id": period_id,
        "captured_at": str(pack.get("captured_at")),
        "content_sha256": actual_hash,
        "accepted_totals": accepted_totals,
        "invoice": pack.get("invoice"),
        "register": pack.get("register"),
        "gl": pack.get("gl"),
        "holdings": pack.get("holdings"),
        "hashes": {str(k): str(v).strip().lower() for k, v in pack.get("hashes").items()},
        "source_document": str(pack.get("source_document") or "").strip() or None,
    }


def _assert_pack_matches_authority(shell, derived, side):
    if shell["source"] != derived["source"]:
        frappe.throw(
            _("{0} evidence source does not match its stored provenance.").format(side),
            frappe.ValidationError,
        )
    if shell["provenance"] != derived["provenance"]:
        frappe.throw(
            _("{0} evidence provenance does not match stored evidence.").format(side),
            frappe.ValidationError,
        )
    if shell["accepted_totals"] != derived["accepted_totals"]:
        frappe.throw(
            _("{0} accepted totals do not match independent stored evidence.").format(side),
            frappe.ValidationError,
        )
    for field in ("invoice", "register", "gl", "holdings", "hashes"):
        if _canonical_json(shell[field]) != _canonical_json(derived[field]):
            frappe.throw(
                _("{0} {1} evidence does not match independent stored evidence.").format(side, field),
                frappe.ValidationError,
            )


def validate_two_period_parity(
    project,
    boq_header,
    evidence,
    *,
    user=None,
    as_of_date=None,
    currency="EGP",
):
    """Validate and compare two distinct consecutive scoped periods without writes.

    Caller-supplied packs are checked structurally and then re-derived against
    independent stored Progress Measurement ledger lines, approved IPC snapshot
    hashes, linked Sales Invoice/summary, posted GL, held-fund holdings and the
    stored 3B checkpoint evidence.  Missing or unverifiable authority returns a
    blocked/unverified result (never cutover-ready); fabricated or stale packs
    fail closed with ``ValidationError``.
    """
    _authorize_cutover(project, boq_header, user)
    evidence = _require_dict(evidence, _("Parity evidence"))
    if str(evidence.get("project") or "").strip() != str(project):
        frappe.throw(_("Parity evidence project does not match."), frappe.ValidationError)
    if str(evidence.get("boq_header") or "").strip() != str(boq_header):
        frappe.throw(_("Parity evidence BOQ Header does not match."), frappe.ValidationError)
    evidence_currency = str(evidence.get("currency") or "").strip()
    if currency != "EGP" or evidence_currency != "EGP":
        frappe.throw(_("The two-period parity proof requires EGP."), frappe.ValidationError)
    review_date = _require_date(as_of_date, _("As-of Date")) if as_of_date not in (None, "") else None
    periods = evidence.get("periods")
    if not isinstance(periods, list) or len(periods) != 2:
        frappe.throw(
            _("Parity evidence requires exactly two distinct consecutive periods."),
            frappe.ValidationError,
        )
    parsed_periods = []
    seen_period_ids = set()
    for index, period in enumerate(periods, start=1):
        period = _require_dict(period, _("Period"))
        period_id = _require_nonempty_text(period.get("period_id"), _("Period ID"), 80)
        if period_id in seen_period_ids:
            frappe.throw(_("Duplicate period_id in parity evidence."), frappe.ValidationError)
        seen_period_ids.add(period_id)
        start = _require_date(period.get("period_start"), _("Period Start"))
        end = _require_date(period.get("period_end"), _("Period End"))
        if end < start:
            frappe.throw(_("Period {0} ends before it starts.").format(period_id), frappe.ValidationError)
        if review_date is not None and end > review_date:
            frappe.throw(_("Period {0} is after the review date.").format(period_id), frappe.ValidationError)
        parsed_periods.append((period_id, start, end, period))
    first = parsed_periods[0]
    second = parsed_periods[1]
    if second[1] != first[2] + timedelta(days=1):
        frappe.throw(
            _("Parity periods must be distinct, non-overlapping and consecutive."),
            frappe.ValidationError,
        )
    if second[1] <= first[1] or second[2] <= first[2]:
        frappe.throw(_("Parity periods are not ordered."), frappe.ValidationError)

    items, stages, units = _load_header_scope(project, boq_header)
    seen_evidence_ids = set()
    shells = []
    for period_id, start, end, period in parsed_periods:
        reference_raw = period.get("reference")
        authoritative_raw = period.get("authoritative")
        if reference_raw is None or authoritative_raw is None:
            frappe.throw(
                _("Period {0} requires both independent reference and authoritative evidence.").format(
                    period_id
                ),
                frappe.ValidationError,
            )
        reference_shell = _validate_pack_shell(
            reference_raw,
            side="reference",
            period_id=period_id,
            project=project,
            boq_header=boq_header,
            currency=currency,
            period_start=start,
            period_end=end,
            as_of_date=review_date,
            items=items,
            stages=stages,
            units=units,
            seen_evidence_ids=seen_evidence_ids,
        )
        authoritative_shell = _validate_pack_shell(
            authoritative_raw,
            side="authoritative",
            period_id=period_id,
            project=project,
            boq_header=boq_header,
            currency=currency,
            period_start=start,
            period_end=end,
            as_of_date=review_date,
            items=items,
            stages=stages,
            units=units,
            seen_evidence_ids=seen_evidence_ids,
        )
        if reference_shell["evidence_id"] == authoritative_shell["evidence_id"]:
            frappe.throw(
                _("Reference and authoritative evidence cannot be the same evidence record."),
                frappe.ValidationError,
            )
        if (
            reference_shell.get("source_document")
            and authoritative_shell.get("source_document")
            and reference_shell["source_document"] == authoritative_shell["source_document"]
        ):
            frappe.throw(
                _("Reference and authoritative evidence cannot self-compare the same source document."),
                frappe.ValidationError,
            )
        shells.append((period_id, start, end, reference_shell, authoritative_shell))

    authority_blockers = []
    derived_periods = []
    for period_id, start, end, reference_shell, authoritative_shell in shells:
        try:
            derived = _derive_period_authority(
                project,
                boq_header,
                currency,
                period_id,
                start,
                end,
                items,
                stages,
                units,
            )
        except frappe.ValidationError as exc:
            authority_blockers.append(f"Period {period_id}: {exc}")
            derived = {"blockers": [], "reference": None, "authoritative": None}
        authority_blockers.extend(derived.get("blockers") or [])
        derived_periods.append((period_id, start, end, reference_shell, authoritative_shell, derived))

    if authority_blockers:
        return {
            "project": project,
            "boq_header": boq_header,
            "currency": currency,
            "as_of_date": review_date.isoformat() if review_date else None,
            "read_only": True,
            "dry_run": True,
            "mutations_permitted": False,
            "cutover_authorized": False,
            "cutover_performed": False,
            "ledger_posting": False,
            "passed": False,
            "parity_passed": False,
            "cutover_ready": False,
            "authority_verified": False,
            "verification_status": "blocked",
            "blockers": sorted(set(authority_blockers)),
            "periods": [],
            "differences": [],
            "three_b_proof": {
                "separate_regression_fixture_required": True,
                "verified_here": False,
            },
            "rollback_guidance": rollback_guidance(),
        }

    differences = []
    period_results = []
    for period_id, start, end, reference_shell, authoritative_shell, derived in derived_periods:
        reference = derived["reference"]
        authoritative = derived["authoritative"]
        _assert_pack_matches_authority(reference_shell, reference, "reference")
        _assert_pack_matches_authority(authoritative_shell, authoritative, "authoritative")
        if reference_shell["provenance"]["doctype"] == authoritative_shell["provenance"]["doctype"] and set(
            reference_shell["provenance"]["record_ids"]
        ) & set(authoritative_shell["provenance"]["record_ids"]):
            frappe.throw(_("Reference and authoritative provenance cannot overlap."), frappe.ValidationError)
        if reference_shell["source"] == authoritative_shell["source"]:
            frappe.throw(
                _("Reference and authoritative evidence must come from independent sources."),
                frappe.ValidationError,
            )
        if reference_shell["content_sha256"] == authoritative_shell["content_sha256"]:
            frappe.throw(
                _("Reference and authoritative evidence cannot be byte-identical self-comparison."),
                frappe.ValidationError,
            )
        period_differences = []
        _compare_parity_field(
            period_differences,
            period_id,
            "accepted_totals",
            reference["accepted_totals"],
            authoritative["accepted_totals"],
        )
        for field in ("invoice", "register", "gl", "holdings", "hashes"):
            _compare_parity_field(
                period_differences,
                period_id,
                field,
                reference[field],
                authoritative[field],
            )
        if (
            cint(reference["register"].get("mismatch_count"))
            or cint(authoritative["register"].get("mismatch_count"))
            or any(
                cint(row.get("has_reconciliation_mismatch"))
                for row in (reference["register"].get("rows") or ())
                + (authoritative["register"].get("rows") or ())
            )
        ):
            period_differences.append(
                {
                    "period_id": period_id,
                    "field": "register_reconciliation",
                    "reference_value": {"mismatch_count": cint(reference["register"].get("mismatch_count"))},
                    "authoritative_value": {
                        "mismatch_count": cint(authoritative["register"].get("mismatch_count"))
                    },
                }
            )
        differences.extend(period_differences)
        period_results.append(
            {
                "period_id": period_id,
                "period_start": start.isoformat(),
                "period_end": end.isoformat(),
                "reference_source": reference["source"],
                "authoritative_source": authoritative["source"],
                "reference_evidence_id": reference_shell["evidence_id"],
                "authoritative_evidence_id": authoritative_shell["evidence_id"],
                "reference_content_sha256": reference_shell["content_sha256"],
                "authoritative_content_sha256": authoritative_shell["content_sha256"],
                "reference_provenance": reference["provenance"],
                "authoritative_provenance": authoritative["provenance"],
                "accepted_totals": reference["accepted_totals"],
                "invoice": reference["invoice"],
                "register": reference["register"],
                "gl": reference["gl"],
                "holdings": reference["holdings"],
                "hashes": reference["hashes"],
                "reference_receipts": derived.get("reference_receipts"),
                "parity_passed": not period_differences,
                "differences": period_differences,
            }
        )
    passed = not differences
    return {
        "project": project,
        "boq_header": boq_header,
        "currency": currency,
        "as_of_date": review_date.isoformat() if review_date else None,
        "read_only": True,
        "dry_run": True,
        "mutations_permitted": False,
        "cutover_authorized": False,
        "cutover_performed": False,
        "ledger_posting": False,
        "passed": passed,
        "parity_passed": passed,
        "cutover_ready": False,
        "authority_verified": True,
        "verification_status": "verified" if passed else "verified_with_differences",
        "blockers": [] if passed else ["Two-period parallel parity has differences."],
        "periods": period_results,
        "differences": differences,
        "three_b_proof": {
            "separate_regression_fixture_required": True,
            "verified_here": False,
        },
        "rollback_guidance": rollback_guidance(),
    }


def run_location_cutover_dry_run(
    project,
    boq_header,
    *,
    as_of_date=None,
    mapping_confirmation=None,
    unit_split=None,
    precision_exceptions=None,
    parity_evidence=None,
    three_b_scope=None,
    user=None,
):
    """Assemble a read-only legacy cutover dry run for review.  Never mutates."""
    _authorize_cutover(project, boq_header, user)
    cutoff = (
        _require_date(as_of_date, _("As-of Date"))
        if as_of_date not in (None, "")
        else getdate(frappe.utils.nowdate())
    )
    cutoff_iso = cutoff.isoformat()
    inventory = inventory_legacy_location_refs(project, boq_header, as_of_date=cutoff_iso, user=user)
    precision_audit = audit_legacy_precision(project, boq_header, as_of_date=cutoff_iso, user=user)
    blockers = []
    blocker_keys = set()

    def add_blocker(message):
        key = str(message)
        if key not in blocker_keys:
            blocker_keys.add(key)
            blockers.append(message)

    validation = {
        "mapping_confirmation": None,
        "unit_split": None,
        "precision_exceptions": None,
        "two_period_parity": None,
        "candidate_totals": None,
        "three_b_proof": None,
    }
    parity_unverified = False
    if inventory.get("inventory_truncated"):
        add_blocker(_("Legacy location inventory is truncated; complete mapping cannot be verified."))
    mapped_rows = None
    if mapping_confirmation is None:
        add_blocker(_("Human-confirmed location_ref mapping is missing."))
    else:
        try:
            confirmation = validate_human_confirmation(
                project,
                boq_header,
                mapping_confirmation,
                user=user,
                as_of_date=cutoff_iso,
                inventory=inventory,
            )
            mapped_rows = confirmation["mappings"]
            validation["mapping_confirmation"] = confirmation
        except frappe.ValidationError as exc:
            add_blocker(str(exc))
            validation["mapping_confirmation"] = {
                "validated": False,
                "status": "blocked",
                "errors": [str(exc)],
            }
    if unit_split is None:
        add_blocker(_("Separately signed reconciled unit split is missing."))
    else:
        try:
            validation["unit_split"] = validate_complete_signed_splits(
                project,
                boq_header,
                unit_split,
                user=user,
                as_of_date=cutoff_iso,
                mapping=mapped_rows,
            )
        except frappe.ValidationError as exc:
            add_blocker(str(exc))
            validation["unit_split"] = {
                "validated": False,
                "status": "blocked",
                "errors": [str(exc)],
            }
    if precision_exceptions is None:
        if precision_audit.get("precision_exceptions") or precision_audit.get("new_precision_violations"):
            add_blocker(_("Legacy precision exceptions require explicit approval."))
    else:
        try:
            validation["precision_exceptions"] = validate_precision_exceptions(
                project,
                boq_header,
                precision_exceptions,
                user=user,
                as_of_date=cutoff_iso,
            )
        except frappe.ValidationError as exc:
            add_blocker(str(exc))
            validation["precision_exceptions"] = {
                "validated": False,
                "status": "blocked",
                "errors": [str(exc)],
            }
    if precision_audit.get("new_precision_violations"):
        add_blocker(_("New governed entries with more than two decimal places must be corrected."))
    if parity_evidence is None:
        add_blocker(_("Two-period independent parity evidence is missing."))
    else:
        try:
            parity = validate_two_period_parity(
                project,
                boq_header,
                parity_evidence,
                user=user,
                as_of_date=cutoff_iso,
                currency="EGP",
            )
            validation["two_period_parity"] = parity
            if not parity.get("authority_verified"):
                parity_unverified = True
                for message in parity.get("blockers") or [_("Two-period parity authority is unverified.")]:
                    add_blocker(message)
            elif not parity.get("passed"):
                add_blocker(_("Two-period parallel parity has differences."))
        except frappe.ValidationError as exc:
            add_blocker(str(exc))
            parity_unverified = True
            validation["two_period_parity"] = {
                "validated": False,
                "status": "blocked",
                "authority_verified": False,
                "passed": False,
                "cutover_ready": False,
                "errors": [str(exc)],
            }
    split_valid = bool(validation["unit_split"] and validation["unit_split"].get("validated"))
    parity_valid = bool(
        validation["two_period_parity"]
        and validation["two_period_parity"].get("authority_verified")
        and validation["two_period_parity"].get("passed")
    )
    if split_valid and parity_valid:
        _items, _stages, _units, target_totals, records = _accepted_ledger_snapshot(
            project, boq_header, cutoff
        )
        signed_totals = {
            (
                result["manifest"]["boq_item"],
                result["manifest"]["boq_item_stage"],
            ): Decimal(str(result["manifest"]["legacy_total"]))
            for result in validation["unit_split"].get("targets") or ()
        }
        signed_unit_totals: dict[tuple, Decimal] = {}
        for result in validation["unit_split"].get("targets") or ():
            item_id = result["manifest"]["boq_item"]
            stage_id = result["manifest"]["boq_item_stage"]
            for row in result.get("splits") or ():
                key = (item_id, stage_id, row["project_location"])
                signed_unit_totals[key] = signed_unit_totals.get(key, ZERO) + Decimal(str(row["qty"]))
        mapping_confirmation = validation["mapping_confirmation"]
        mapping_lookup = (
            _mapping_lookup(mapping_confirmation.get("mappings"))
            if mapping_confirmation and mapping_confirmation.get("validated")
            else {}
        )
        unit_totals, unmapped = _mapped_unit_totals(records, mapping_lookup)
        mapped_unit_totals = {
            (target[0], target[1], location): qty
            for (target, location), qty in unit_totals.items()
            if qty != ZERO
        }
        ledger_totals = {target: total for target, total in target_totals.items() if total != ZERO}
        latest_reference_totals: dict[tuple, Decimal] = {}
        periods = validation["two_period_parity"].get("periods") or []
        if periods:
            for row in periods[-1].get("accepted_totals") or ():
                key = (row["boq_item"], row.get("boq_item_stage") or None)
                latest_reference_totals[key] = latest_reference_totals.get(key, ZERO) + Decimal(
                    str(row["qty"])
                )
        connected = (
            signed_totals == ledger_totals == latest_reference_totals
            and signed_unit_totals == mapped_unit_totals
            and not unmapped
            and bool(mapping_confirmation and mapping_confirmation.get("confirmation_fingerprint"))
            and bool(validation["unit_split"].get("splits_fingerprint"))
        )
        validation["candidate_totals"] = {
            "as_of_date": cutoff_iso,
            "mapping_fingerprint": (
                mapping_confirmation.get("confirmation_fingerprint") if mapping_confirmation else None
            ),
            "split_fingerprint": validation["unit_split"].get("splits_fingerprint"),
            "mapping_unmapped_count": len(unmapped),
            "signed_split_totals": {
                f"{item}/{stage or 'DIRECT'}": _qty_text(qty, 3 if qty.as_tuple().exponent <= -3 else 2)
                for (item, stage), qty in sorted(
                    signed_totals.items(), key=lambda pair: (pair[0][0], pair[0][1] or "")
                )
            },
            "ledger_totals": {
                f"{item}/{stage or 'DIRECT'}": _qty_text(qty, 3 if qty.as_tuple().exponent <= -3 else 2)
                for (item, stage), qty in sorted(
                    ledger_totals.items(), key=lambda pair: (pair[0][0], pair[0][1] or "")
                )
            },
            "parity_latest_reference_totals": {
                f"{item}/{stage or 'DIRECT'}": _qty_text(qty, 3 if qty.as_tuple().exponent <= -3 else 2)
                for (item, stage), qty in sorted(
                    latest_reference_totals.items(), key=lambda pair: (pair[0][0], pair[0][1] or "")
                )
            },
            "signed_unit_totals": {
                f"{item}/{stage or 'DIRECT'}/{location}": _qty_text(
                    qty, 3 if qty.as_tuple().exponent <= -3 else 2
                )
                for (item, stage, location), qty in sorted(
                    signed_unit_totals.items(),
                    key=lambda pair: (pair[0][0], pair[0][1] or "", pair[0][2] or ""),
                )
            },
            "mapped_ledger_unit_totals": {
                f"{item}/{stage or 'DIRECT'}/{location}": _qty_text(
                    qty, 3 if qty.as_tuple().exponent <= -3 else 2
                )
                for (item, stage, location), qty in sorted(
                    mapped_unit_totals.items(),
                    key=lambda pair: (pair[0][0], pair[0][1] or "", pair[0][2] or ""),
                )
            },
            "connected": connected,
        }
        if not connected:
            add_blocker(
                "Signed mapping and split candidate totals are not connected to the independent parity candidate totals."
            )
    # Standalone parity can pass independently, but Q06 requires both proofs.
    if three_b_scope is None:
        message = _("3B checkpoint {0} is missing.").format("IPC-001 / IPC-002")
        add_blocker(message)
        validation["three_b_proof"] = {
            "verified": False,
            "authority_verified": False,
            "verification_status": "blocked",
            "blockers": [message],
        }
    else:
        scope = _require_dict(three_b_scope, "3B proof scope")
        try:
            proof = verify_three_b_history_proof(
                _require_nonempty_text(scope.get("project"), _("Project"), 140),
                _require_nonempty_text(scope.get("boq_header"), _("BOQ Header"), 140),
                currency=str(scope.get("currency") or "EGP").strip() or "EGP",
                as_of_date=cutoff_iso,
                user=user,
            )
            validation["three_b_proof"] = proof
            if not proof.get("verified"):
                for message in proof.get("blockers") or ["Separate 3B history proof is unverified."]:
                    add_blocker(message)
        except frappe.ValidationError as exc:
            add_blocker(str(exc))
            validation["three_b_proof"] = {
                "verified": False,
                "authority_verified": False,
                "verification_status": "blocked",
                "blockers": [str(exc)],
            }
    ready = not blockers
    if ready:
        verification_status = "verified"
    elif parity_unverified:
        verification_status = "unverified"
    else:
        verification_status = "blocked"
    return {
        "project": project,
        "boq_header": boq_header,
        "as_of_date": inventory.get("as_of_date"),
        "dry_run": True,
        "read_only": True,
        "mutations_permitted": False,
        "cutover_performed": False,
        "cutover_authorized": False,
        "legacy_cutover_applied": False,
        "verification_status": verification_status,
        "authority_verified": ready,
        "inventory": inventory,
        "precision_audit": precision_audit,
        "mapping_confirmation": validation["mapping_confirmation"],
        "unit_split": validation["unit_split"],
        "precision_exception_validation": validation["precision_exceptions"],
        "candidate_totals": validation["candidate_totals"],
        "three_b_proof": validation["three_b_proof"],
        "two_period_parity": validation["two_period_parity"],
        "blocking_reasons": blockers,
        "ready_for_owner_review": ready,
        "manual_owner_authorization_required": True,
        "rollback_guidance": rollback_guidance(),
    }
