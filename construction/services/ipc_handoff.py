"""Phase 2 Decimal & Evidence-Manifest Handoff Adapter (Slice 2A).

Wraps Phase 1 cutoff semantics strictly under the caller's ``frappe.session.user``
identity (zero service-account escalation) and returns exact ``Decimal`` strings,
complete ``Progress Measurement`` / line / revision evidence manifests, frozen
contract commercial context, and canonical SHA-256 digests.

Rules:
- Zero binary ``flt()`` or ``float()`` arithmetic.
- Zero f-string SQL interpolation (static parameterized SQL queries only).
- Does NOT modify ``execution_tree_rules.BROWSE_ROLES``; uses ``IPC_HANDOFF_READ_ROLES``.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import frappe
from frappe import _
from frappe.utils import cint, get_datetime, get_system_timezone, getdate, now_datetime

from construction.services.boq_transactions import current_boq_sql
from construction.services.boq_valuation import (
    RATE_BASIS_UNCHANGED,
    RULE_VERSION_V1,
    RULE_VERSION_V2,
    parse_bands,
)
from construction.services.execution_tree_rules import BROWSE_ROLES
from construction.services.ipc_engine import (
    ONE,
    ZERO,
    compute_canonical_sha256,
    dec_str,
    to_decimal,
)
from construction.services.progress_measurement import (
    _build_historical_mapping_index,
    _build_historical_node_map,
    _check_scope_context_for_user,
    _get_allowed_execution_nodes_for_user,
    _resolve_target_location_at_cutoff,
)

IPC_HANDOFF_READ_ROLES = frozenset(
    {
        "QS Engineer",
        "Project Manager",
        "Construction Owner",
        "Contracts Manager",
        "Accountant",
        "Accounts Manager",
        "System Manager",
    }
)
DECIMAL_TOLERANCE = Decimal("0.000001")


def _load_location_ipc_evidence():
    """Load the FD-21 F4 cutoff evidence helper safely in both Frappe and offline tests."""
    try:
        from construction.services import location_ipc_evidence as mod

        return mod
    except (ImportError, AssertionError):
        cached = sys.modules.get("construction.services.location_ipc_evidence")
        if cached is not None:
            return cached
        path = Path(__file__).resolve().with_name("location_ipc_evidence.py")
        spec = importlib.util.spec_from_file_location("construction.services.location_ipc_evidence", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["construction.services.location_ipc_evidence"] = mod
        spec.loader.exec_module(mod)
        return mod


_location_evidence = _load_location_ipc_evidence()


def _enforce_ipc_handoff_authority(boq_header: str, *, locking: bool = False):
    """Authorize complete BOQ handoff read strictly under ``frappe.session.user``."""
    user = frappe.session.user
    if not user or user == "Guest":
        frappe.throw(_("Authentication is required."), frappe.PermissionError)

    if locking:
        rows = current_boq_sql(
            "SELECT `name`, `project`, `status`, `contract_mode` FROM `tabBOQ Header` "
            "WHERE `name` = %s FOR UPDATE WAIT 5",
            (boq_header,),
            as_dict=True,
        )
        header = rows[0] if rows else None
    else:
        header = frappe.db.get_value(
            "BOQ Header", boq_header, ["name", "project", "status", "contract_mode"], as_dict=True
        )
    if not header:
        frappe.throw(_("BOQ Header {0} does not exist.").format(boq_header), frappe.DoesNotExistError)

    if user != "Administrator":
        if not frappe.db.get_value("User", user, "enabled"):
            frappe.throw(_("User account is disabled."), frappe.PermissionError)
        roles = set(frappe.get_roles(user))
        if not roles.intersection(IPC_HANDOFF_READ_ROLES):
            frappe.throw(
                _("You do not have permission to read Progress Measurement history for IPC preparation."),
                frappe.PermissionError,
            )
        frappe.has_permission("Project", "read", doc=header.project, user=user, throw=True)
        frappe.has_permission("BOQ Header", "read", doc=header.name, user=user, throw=True)
        frappe.has_permission("BOQ Item", "read", throw=True)
        frappe.has_permission("BOQ Item Stage", "read", throw=True)
        frappe.has_permission("Progress Measurement", "read", throw=True)
        _check_scope_context_for_user(user, header.project, allow_system_manager_bypass=True)

    return header


def _serialize_decimal_bands(
    bands_json: str | None, qty: Decimal, unit_price: Decimal
) -> tuple[list[dict], str]:
    parsed = parse_bands(bands_json) if bands_json else []
    if parsed:
        return [
            {
                "from_qty": dec_str(b["from_qty"]),
                "to_qty": dec_str(b["to_qty"]),
                "qty": dec_str(b["qty"]),
                "rate": dec_str(b["rate"]),
            }
            for b in parsed
        ], RULE_VERSION_V2
    if qty > DECIMAL_TOLERANCE:
        return [
            {
                "from_qty": "0",
                "to_qty": dec_str(qty),
                "qty": dec_str(qty),
                "rate": dec_str(unit_price),
            }
        ], RULE_VERSION_V1
    return [], RULE_VERSION_V1


def _build_historical_stage_plan_decimal_map(
    boq_header: str, cutoff_date_str: str, cutoff_end_str: str, stages: list
) -> tuple[dict[str, dict], dict[str, list[str]]]:
    """Reconstruct stage existence, ``planned_qty`` (Decimal), and applied SPR IDs as of cutoff."""
    state = {
        st.name: {
            "existed": True,
            "planned_qty": to_decimal(st.planned_qty, label="Stage planned_qty"),
            "stage_plan_status": st.get("stage_plan_status") or "Active",
        }
        for st in stages
    }
    spr_ids_by_stage: dict[str, list[str]] = {}
    if not state or not frappe.db.table_exists("Stage Plan Revision"):
        return state, spr_ids_by_stage

    post_rows = frappe.db.sql(
        """
        SELECT line.boq_item_stage, line.action, line.previous_planned_qty
        FROM `tabStage Plan Revision Line` line
        INNER JOIN `tabStage Plan Revision` spr ON spr.name = line.parent
        WHERE spr.boq_header = %s
          AND spr.status = 'Applied'
          AND (
              COALESCE(spr.approved_on, spr.modified, spr.creation) > %s
              OR (spr.plan_effective_date IS NOT NULL AND spr.plan_effective_date > %s)
          )
          AND line.boq_item_stage IS NOT NULL
          AND line.boq_item_stage != ''
        ORDER BY COALESCE(spr.approved_on, spr.modified, spr.creation) DESC,
                 spr.creation DESC, spr.name DESC, line.idx DESC
        """,
        (boq_header, cutoff_end_str, cutoff_date_str),
        as_dict=True,
    )
    for row in post_rows:
        entry = state.get(row.boq_item_stage)
        if not entry:
            continue
        if row.action in ("Adjust Qty", "Keep"):
            entry["planned_qty"] = to_decimal(row.previous_planned_qty, label="Previous planned qty")
        elif row.action == "Mark Omitted":
            entry["planned_qty"] = to_decimal(row.previous_planned_qty, label="Previous planned qty")
            entry["stage_plan_status"] = "Active"
        elif row.action == "Add New Stage":
            entry["existed"] = False
            entry["planned_qty"] = ZERO

    visible_rows = frappe.db.sql(
        """
        SELECT DISTINCT spr.name AS spr_name, line.boq_item_stage
        FROM `tabStage Plan Revision Line` line
        INNER JOIN `tabStage Plan Revision` spr ON spr.name = line.parent
        WHERE spr.boq_header = %s
          AND spr.status = 'Applied'
          AND COALESCE(spr.approved_on, spr.modified, spr.creation) <= %s
          AND (spr.plan_effective_date IS NULL OR spr.plan_effective_date <= %s)
          AND line.boq_item_stage IS NOT NULL
          AND line.boq_item_stage != ''
        ORDER BY spr.name ASC
        """,
        (boq_header, cutoff_end_str, cutoff_date_str),
        as_dict=True,
    )
    for row in visible_rows:
        spr_ids_by_stage.setdefault(row.boq_item_stage, []).append(row.spr_name)

    return state, spr_ids_by_stage


def _load_commercial_context(header_doc) -> dict:
    """Load Contract Commercial Profile context (or Project fallback if profile not yet created)."""
    project_company = frappe.db.get_value("Project", header_doc.project, "company")
    default_currency = (
        frappe.db.get_value("Company", project_company, "default_currency") if project_company else None
    ) or "EGP"
    profile = None
    if frappe.db.table_exists("Contract Commercial Profile"):
        profile_fields = [
            "name",
            "company",
            "customer",
            "currency",
            "contract_type",
            "priced_per_unit",
            "unit_count",
            "deduction_mode",
            "prices_include_vat",
            "vat_rate_pct",
            "vat_withholding_applies",
            "rounding_precision",
            "rounding_mode",
            "rounding_tolerance",
            "approval_state",
        ]
        if frappe.db.has_column("Contract Commercial Profile", "contract_reference"):
            profile_fields.append("contract_reference")
        profile = frappe.db.get_value(
            "Contract Commercial Profile",
            {"boq_header": header_doc.name},
            profile_fields,
            as_dict=True,
        )
    if profile:
        return {
            "commercial_profile": profile.name,
            "contract_reference": (profile.get("contract_reference") or "").strip() or header_doc.name,
            "company": profile.company or project_company or "",
            "customer": profile.customer or "",
            "currency": profile.currency or default_currency,
            "contract_type": profile.contract_type or header_doc.contract_mode,
            "priced_per_unit": cint(profile.priced_per_unit),
            "unit_count": max(1, cint(profile.unit_count)),
            "deduction_mode": profile.deduction_mode or "none",
            "prices_include_vat": cint(profile.prices_include_vat),
            "vat_rate_pct": dec_str(to_decimal(profile.vat_rate_pct, label="VAT rate %")),
            "vat_withholding_applies": cint(profile.vat_withholding_applies),
            "rounding_precision": cint(profile.rounding_precision or 2),
            "rounding_mode": profile.rounding_mode or "ROUND_HALF_UP",
            "rounding_tolerance": dec_str(to_decimal(profile.rounding_tolerance, label="Rounding tolerance")),
            "approval_state": profile.approval_state or "Draft",
        }
    return {
        "commercial_profile": None,
        "contract_reference": header_doc.name,
        "company": project_company or "",
        "customer": "",
        "currency": default_currency,
        "contract_type": header_doc.contract_mode,
        "priced_per_unit": 0,
        "unit_count": 1,
        "deduction_mode": "none",
        "prices_include_vat": 0,
        "vat_rate_pct": "0",
        "vat_withholding_applies": 0,
        "rounding_precision": 2,
        "rounding_mode": "ROUND_HALF_UP",
        "rounding_tolerance": "0",
        "approval_state": "Draft",
    }


def _assert_location_handoff_supported(boq_header: str, *, locking: bool = False) -> bool:
    """Return True when governed FD-21 location history is supported by F4.

    Legacy aggregate headers (including a Draft-only policy with no governed
    location history) remain on the original aggregate path.  Governed history
    now flows through unit-effective cutoff snapshots and independent SQL
    reconciliation; unsafe/incomplete governed state still fails closed.
    """
    state = _location_evidence.governance_state(boq_header, locking=locking)
    if not state.get("governed"):
        return False
    _location_evidence.assert_governed_schema_ready(boq_header)
    return True


def get_ipc_handoff_snapshot(boq_header: str, period_cutoff_date: str, *, locking: bool = False) -> dict:
    """Return a fail-closed, exact-Decimal cutoff handoff payload with full evidence manifest.

    Executes strictly under ``frappe.session.user`` (never escalates privileges).
    Under ``locking=True`` header, governance, scope, policy/measurement rows and
    all frontier reads are current locking reads, not a stale REPEATABLE READ
    snapshot.
    """
    if not boq_header or not str(boq_header).strip():
        frappe.throw(_("BOQ Header is required."), frappe.ValidationError)
    if not period_cutoff_date or not str(period_cutoff_date).strip():
        frappe.throw(_("Period Cutoff Date is required."), frappe.ValidationError)

    header = _enforce_ipc_handoff_authority(str(boq_header).strip(), locking=locking)
    governed = _assert_location_handoff_supported(header.name, locking=locking)
    user = frappe.session.user
    if governed:
        _location_evidence.assert_full_header_scope(header.project, header.name, user, locking=locking)

    def _run_sql(sql: str, values, *, as_dict: bool = True):
        query = sql
        if locking and "FOR UPDATE" not in query:
            query = query.rstrip() + " FOR UPDATE"
        return frappe.db.sql(query, values, as_dict=as_dict)

    cutoff_date = getdate(period_cutoff_date)
    cutoff_date_str = cutoff_date.isoformat()
    cutoff_end_dt = datetime(cutoff_date.year, cutoff_date.month, cutoff_date.day, 23, 59, 59, 999999)
    cutoff_end_str = cutoff_end_dt.strftime("%Y-%m-%d %H:%M:%S.%f")
    site_tz = get_system_timezone()
    observed_at_str = str(now_datetime())
    allowed_nodes = _get_allowed_execution_nodes_for_user(user)
    contract_context = _load_commercial_context(header)

    def _deny_unpermitted_handoff():
        frappe.throw(
            _("Not permitted to read complete Progress Measurement handoff for BOQ Header '{0}'.").format(
                header.name
            ),
            frappe.PermissionError,
        )

    # 1. Load BOQ Items using static SQL (zero f-string interpolation)
    raw_items = _run_sql(
        """
        SELECT it.name, it.structure, it.cost_item, it.unit, it.quantity, it.original_qty,
               it.contract_unit_price, it.factor, it.planned_execution_node,
               it.pricing_status, it.is_variation_item, it.import_mode,
               bs.title AS structure_title, bs.is_variation_item AS structure_is_variation_item
        FROM `tabBOQ Item` it
        LEFT JOIN `tabBOQ Structure` bs ON bs.name = it.structure
        WHERE it.boq_header = %s
        ORDER BY it.name ASC
        """,
        (header.name,),
        as_dict=True,
    )
    all_item_ids = [it.name for it in raw_items]

    # 2. Load BOQ Item Stages
    if all_item_ids:
        raw_stages = _run_sql(
            """
            SELECT name, boq_item, stage_code, stage_name, planned_qty, execution_node,
                   COALESCE(stage_plan_status, 'Active') AS stage_plan_status
            FROM `tabBOQ Item Stage`
            WHERE boq_header = %s
              AND boq_item IN %s
            ORDER BY boq_item ASC, stage_code ASC, name ASC
            """,
            (header.name, tuple(all_item_ids)),
            as_dict=True,
        )
    else:
        raw_stages = []

    # 3. Load BOQ Quantity Revisions
    revs_by_item: dict[str, list] = {}
    rev_rate_by_id: dict[str, Decimal] = {}
    if all_item_ids and frappe.db.table_exists("BOQ Quantity Revision"):
        rev_rows = _run_sql(
            """
            SELECT name, boq_item, revision_type, revision_date, status, revised_qty,
                   contract_unit_price, revised_unit_price, approved_on, creation, modified,
                   effective_date, scope_status, scope_approved_on, pricing_status,
                   rate_application_basis, rate_bands_json, pricing_factor
            FROM `tabBOQ Quantity Revision`
            WHERE boq_header = %s
              AND boq_item IN %s
              AND status != 'Rejected'
            ORDER BY creation ASC, name ASC
            """,
            (header.name, tuple(all_item_ids)),
            as_dict=True,
        )
        for rev in rev_rows:
            revs_by_item.setdefault(rev.boq_item, []).append(rev)
            rev_price = to_decimal(rev.revised_unit_price, label="Revision unit price", allow_none=True)
            base_price = to_decimal(rev.contract_unit_price, label="Contract unit price", allow_none=True)
            eff_rev_price = rev_price if rev_price is not None and rev_price > ZERO else base_price
            if eff_rev_price is not None:
                rev_rate_by_id[rev.name] = eff_rev_price

    # 4. Reconstruct historical WBS nodes, mapping audit, and Decimal stage plans
    hist_nodes, hist_paths = _build_historical_node_map(
        header.project, cutoff_end_str, allowed_nodes=allowed_nodes
    )
    mapping_index = _build_historical_mapping_index(header.name, cutoff_end_dt)
    stage_plan_map, spr_ids_by_stage = _build_historical_stage_plan_decimal_map(
        header.name, cutoff_date_str, cutoff_end_str, raw_stages
    )

    # 5. Load Accepted Progress Measurement lines (static SQL)
    has_ret_cols = _location_evidence._has_column("Progress Measurement Line", "percent_retention")
    has_ret_explicit_col = _location_evidence._has_column(
        "Progress Measurement Line", "retention_is_explicit"
    )
    has_ref_rate_col = _location_evidence._has_column("Progress Measurement Line", "reference_rate")
    has_ref_rate_flag_col = _location_evidence._has_column(
        "Progress Measurement Line", "reference_rate_is_explicit"
    )
    has_loc_cols = all(
        _location_evidence._has_column("Progress Measurement Line", column)
        for column in (
            "project_location",
            "measurement_policy_version",
            "basis_qty_snapshot",
            "entry_mode",
            "is_explicit_zero",
            "entered_value_raw",
        )
    )
    if has_ret_cols and has_ref_rate_col and has_ref_rate_flag_col and has_loc_cols:
        pm_rows = _run_sql(
            """
            SELECT line.name AS line_name, pm.name AS pm_name, pm.measurement_type,
                   pm.measurement_date, pm.period_cutoff_date, pm.qs_accepted_on,
                   pm.imported_on, pm.is_system_opening, pm.creation AS pm_creation,
                   line.boq_item, line.boq_item_stage, line.execution_node,
                   line.period_qty_delta, line.idx, line.pricing_revision_snapshot,
                   line.location_ref, line.percent_retention, line.retention_note_ref,
                   line.reference_rate, line.reference_rate_is_explicit,
                   line.project_location, line.measurement_policy_version,
                   line.basis_qty_snapshot, line.entry_mode, line.is_explicit_zero,
                   line.entered_value_raw
            FROM `tabProgress Measurement Line` line
            INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
            WHERE pm.boq_header = %s
              AND pm.status = 'Accepted'
            ORDER BY pm.period_cutoff_date ASC, pm.measurement_date ASC,
                     COALESCE(pm.qs_accepted_on, pm.imported_on, pm.creation) ASC,
                     pm.name ASC, line.idx ASC
            """,
            (header.name,),
            as_dict=True,
        )
    elif has_ret_cols and has_ref_rate_col and has_ref_rate_flag_col:
        pm_rows = _run_sql(
            """
            SELECT line.name AS line_name, pm.name AS pm_name, pm.measurement_type,
                   pm.measurement_date, pm.period_cutoff_date, pm.qs_accepted_on,
                   pm.imported_on, pm.is_system_opening, pm.creation AS pm_creation,
                   line.boq_item, line.boq_item_stage, line.execution_node,
                   line.period_qty_delta, line.idx, line.pricing_revision_snapshot,
                   line.location_ref, line.percent_retention, line.retention_note_ref,
                   line.reference_rate, line.reference_rate_is_explicit
            FROM `tabProgress Measurement Line` line
            INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
            WHERE pm.boq_header = %s
              AND pm.status = 'Accepted'
            ORDER BY pm.period_cutoff_date ASC, pm.measurement_date ASC,
                     COALESCE(pm.qs_accepted_on, pm.imported_on, pm.creation) ASC,
                     pm.name ASC, line.idx ASC
            """,
            (header.name,),
            as_dict=True,
        )
    elif has_ret_cols and has_ref_rate_col:
        pm_rows = _run_sql(
            """
            SELECT line.name AS line_name, pm.name AS pm_name, pm.measurement_type,
                   pm.measurement_date, pm.period_cutoff_date, pm.qs_accepted_on,
                   pm.imported_on, pm.is_system_opening, pm.creation AS pm_creation,
                   line.boq_item, line.boq_item_stage, line.execution_node,
                   line.period_qty_delta, line.idx, line.pricing_revision_snapshot,
                   line.location_ref, line.percent_retention, line.retention_note_ref,
                   line.reference_rate
            FROM `tabProgress Measurement Line` line
            INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
            WHERE pm.boq_header = %s
              AND pm.status = 'Accepted'
            ORDER BY pm.period_cutoff_date ASC, pm.measurement_date ASC,
                     COALESCE(pm.qs_accepted_on, pm.imported_on, pm.creation) ASC,
                     pm.name ASC, line.idx ASC
            """,
            (header.name,),
            as_dict=True,
        )
    elif has_ret_cols:
        pm_rows = _run_sql(
            """
            SELECT line.name AS line_name, pm.name AS pm_name, pm.measurement_type,
                   pm.measurement_date, pm.period_cutoff_date, pm.qs_accepted_on,
                   pm.imported_on, pm.is_system_opening, pm.creation AS pm_creation,
                   line.boq_item, line.boq_item_stage, line.execution_node,
                   line.period_qty_delta, line.idx, line.pricing_revision_snapshot,
                   line.location_ref, line.percent_retention, line.retention_note_ref
            FROM `tabProgress Measurement Line` line
            INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
            WHERE pm.boq_header = %s
              AND pm.status = 'Accepted'
            ORDER BY pm.period_cutoff_date ASC, pm.measurement_date ASC,
                     COALESCE(pm.qs_accepted_on, pm.imported_on, pm.creation) ASC,
                     pm.name ASC, line.idx ASC
            """,
            (header.name,),
            as_dict=True,
        )
    else:
        pm_rows = _run_sql(
            """
            SELECT line.name AS line_name, pm.name AS pm_name, pm.measurement_type,
                   pm.measurement_date, pm.period_cutoff_date, pm.qs_accepted_on,
                   pm.imported_on, pm.is_system_opening, pm.creation AS pm_creation,
                   line.boq_item, line.boq_item_stage, line.execution_node,
                   line.period_qty_delta, line.idx, line.pricing_revision_snapshot
            FROM `tabProgress Measurement Line` line
            INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
            WHERE pm.boq_header = %s
              AND pm.status = 'Accepted'
            ORDER BY pm.period_cutoff_date ASC, pm.measurement_date ASC,
                     COALESCE(pm.qs_accepted_on, pm.imported_on, pm.creation) ASC,
                     pm.name ASC, line.idx ASC
            """,
            (header.name,),
            as_dict=True,
        )

    if has_ret_explicit_col and pm_rows:
        ret_flag_rows = _run_sql(
            """
            SELECT line.name AS line_name, line.retention_is_explicit
            FROM `tabProgress Measurement Line` line
            INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
            WHERE pm.boq_header = %s
              AND pm.status = 'Accepted'
            """,
            (header.name,),
            as_dict=True,
        )
        ret_flags = {
            str(row.get("line_name") or row.get("name") or ""): cint(row.get("retention_is_explicit"))
            for row in (ret_flag_rows or ())
        }
        for row in pm_rows:
            row["retention_is_explicit"] = ret_flags.get(str(row.line_name), 0)

    resolver = None
    if governed:
        resolver = _location_evidence.CutoffLocationResolver(
            header.name,
            header.project,
            cutoff_date_str,
            cutoff_end_dt,
            pm_rows=pm_rows,
            locking=locking,
        )

    cum_by_target: dict[tuple[str, str | None, str], Decimal] = {}
    opening_by_target: dict[tuple[str, str | None, str], Decimal] = {}
    late_by_target: dict[tuple[str, str | None, str], Decimal] = {}
    latest_ret_by_target: dict[tuple[str, str | None, str], tuple[Decimal, str]] = {}
    latest_ref_rate_by_target: dict[tuple[str, str | None, str], tuple[Decimal, str, str]] = {}
    pm_ids_by_target: dict[tuple[str, str | None, str], set[str]] = {}
    line_ids_by_target: dict[tuple[str, str | None, str], list[str]] = {}
    m_dates_by_target: dict[tuple[str, str | None, str], set[str]] = {}
    acc_dates_by_target: dict[tuple[str, str | None, str], set[str]] = {}
    locations_by_pair: dict[tuple[str, str | None], set[str]] = {}

    evidence_node_by_pair: dict[tuple[str, str | None], str] = {}
    opening_date_by_pair: dict[tuple[str, str | None], str] = {}
    pre_opening_unavail_by_pair: dict[tuple[str, str | None], str] = {}
    cutoff_existence_pms_by_pair: dict[tuple[str, str | None], set[str]] = {}
    pre_opening_pms_by_pair: dict[tuple[str, str | None], set[str]] = {}
    late_activity_entries: list[tuple[tuple[str, str | None], dict]] = []

    all_item_id_set = set(all_item_ids)
    all_stage_id_set = {st.name for st in raw_stages}

    def _record_line_rate(target_key, pm_line) -> None:
        raw_rate = pm_line.get("reference_rate")
        rate_dec = (
            to_decimal(raw_rate, label="Node reference rate")
            if raw_rate is not None and raw_rate != ""
            else None
        )
        if has_ref_rate_flag_col:
            is_explicit = cint(pm_line.get("reference_rate_is_explicit")) == 1 and rate_dec is not None
        else:
            is_explicit = rate_dec is not None and rate_dec > ZERO

        if is_explicit and rate_dec is not None:
            latest_ref_rate_by_target[target_key] = (
                rate_dec,
                "Measurement Line",
                pm_line.line_name,
            )
        elif pm_line.get("pricing_revision_snapshot") and pm_line.pricing_revision_snapshot in rev_rate_by_id:
            prev_rate_entry = latest_ref_rate_by_target.get(target_key)
            if prev_rate_entry is None or prev_rate_entry[1] != "Measurement Line":
                latest_ref_rate_by_target[target_key] = (
                    rev_rate_by_id[pm_line.pricing_revision_snapshot],
                    "Pricing Revision Snapshot",
                    pm_line.pricing_revision_snapshot,
                )

    for row in pm_rows:
        if row.boq_item not in all_item_id_set:
            continue
        st_id = (row.boq_item_stage or "").strip() or None
        if st_id and st_id not in all_stage_id_set:
            continue
        m_date = getdate(row.measurement_date)
        p_date = getdate(row.period_cutoff_date)
        if m_date > p_date:
            continue

        raw_loc_ref = (row.get("location_ref") or "").strip()
        if governed:
            line_meta = resolver.classify_line(row)
            identity_key = line_meta["identity_key"]
            loc_ref = line_meta.get("location_ref") or raw_loc_ref
            delta = line_meta["contribution"]
        else:
            line_meta = None
            identity_key = ("REF", raw_loc_ref)
            loc_ref = raw_loc_ref
            delta = to_decimal(row.period_qty_delta, label="Period qty delta")
        pair_key = (row.boq_item, st_id)
        tkey = (row.boq_item, st_id, identity_key)

        is_genuine_system_opening = (
            row.measurement_type == "Opening Measurement"
            and cint(row.is_system_opening) == 1
            and not row.qs_accepted_on
        )
        if is_genuine_system_opening:
            p_iso = p_date.isoformat()
            if p_date <= cutoff_date:
                prev_open = opening_date_by_pair.get(pair_key)
                if prev_open is None or p_iso < prev_open:
                    opening_date_by_pair[pair_key] = p_iso
                cutoff_existence_pms_by_pair.setdefault(pair_key, set()).add(row.pm_name)
                locations_by_pair.setdefault(pair_key, set()).add(identity_key)
                cum_by_target[tkey] = cum_by_target.get(tkey, ZERO) + delta
                opening_by_target[tkey] = opening_by_target.get(tkey, ZERO) + delta
                pm_ids_by_target.setdefault(tkey, set()).add(row.pm_name)
                line_ids_by_target.setdefault(tkey, []).append(row.line_name)
                m_dates_by_target.setdefault(tkey, set()).add(m_date.isoformat())
                if row.execution_node:
                    evidence_node_by_pair[pair_key] = row.execution_node
                raw_ret = row.get("percent_retention")
                if _location_evidence.retention_is_explicit(row, has_flag_col=has_ret_explicit_col):
                    latest_ret_by_target[tkey] = (
                        to_decimal(raw_ret, label="Percent retention"),
                        row.line_name,
                    )
                _record_line_rate(tkey, row)
            elif delta > DECIMAL_TOLERANCE:
                prev_open = opening_date_by_pair.get(pair_key)
                if prev_open is None or p_iso < prev_open:
                    opening_date_by_pair[pair_key] = p_iso
                prev_unavail = pre_opening_unavail_by_pair.get(pair_key)
                if prev_unavail is None or p_iso < prev_unavail:
                    pre_opening_unavail_by_pair[pair_key] = p_iso
                pre_opening_pms_by_pair.setdefault(pair_key, set()).add(row.pm_name)
            continue

        if m_date > cutoff_date or p_date > cutoff_date:
            continue

        cutoff_existence_pms_by_pair.setdefault(pair_key, set()).add(row.pm_name)
        acc_dt = get_datetime(row.qs_accepted_on) if row.qs_accepted_on else None
        if acc_dt is not None and acc_dt <= cutoff_end_dt:
            locations_by_pair.setdefault(pair_key, set()).add(identity_key)
            cum_by_target[tkey] = cum_by_target.get(tkey, ZERO) + delta
            if row.measurement_type == "Opening Measurement":
                opening_by_target[tkey] = opening_by_target.get(tkey, ZERO) + delta
            pm_ids_by_target.setdefault(tkey, set()).add(row.pm_name)
            line_ids_by_target.setdefault(tkey, []).append(row.line_name)
            m_dates_by_target.setdefault(tkey, set()).add(m_date.isoformat())
            acc_dates_by_target.setdefault(tkey, set()).add(str(acc_dt))
            if row.execution_node:
                evidence_node_by_pair[pair_key] = row.execution_node
            raw_ret = row.get("percent_retention")
            if _location_evidence.retention_is_explicit(row, has_flag_col=has_ret_explicit_col):
                latest_ret_by_target[tkey] = (to_decimal(raw_ret, label="Percent retention"), row.line_name)
            _record_line_rate(tkey, row)
        else:
            late_by_target[tkey] = late_by_target.get(tkey, ZERO) + delta
            if governed:
                locations_by_pair.setdefault(pair_key, set()).add(identity_key)
            late_entry = {
                "progress_measurement": row.pm_name,
                "measurement_line": row.line_name,
                "measurement_type": row.measurement_type,
                "measurement_date": m_date.isoformat(),
                "period_cutoff_date": p_date.isoformat(),
                "qs_accepted_on": str(row.qs_accepted_on) if row.qs_accepted_on else None,
                "observed_at": observed_at_str,
                "boq_item": row.boq_item,
                "boq_item_stage": st_id,
                "location_ref": loc_ref,
                "period_qty_delta": dec_str(delta),
            }
            if governed and line_meta:
                late_entry.update(
                    {
                        "project_location": line_meta.get("project_location") or "",
                        "location_code_snapshot": (line_meta.get("labels") or {}).get(
                            "location_code_snapshot", ""
                        ),
                        "location_title_snapshot": (line_meta.get("labels") or {}).get(
                            "location_title_snapshot", ""
                        ),
                        "location_villa_no_snapshot": (line_meta.get("labels") or {}).get(
                            "location_villa_no_snapshot", ""
                        ),
                    }
                )
            late_activity_entries.append((pair_key, late_entry))

    def _rev_effective_date(rev):
        return getdate(rev.get("effective_date") or rev.get("revision_date"))

    def _rev_visible_at_cutoff(rev) -> bool:
        if _rev_effective_date(rev) > cutoff_date:
            return False
        scope_ok = rev.get("scope_status") == "Scope Approved" and (
            rev.get("scope_approved_on") is None
            or get_datetime(rev.get("scope_approved_on")) <= cutoff_end_dt
        )
        price_ok = rev.status == "Approved" and (
            rev.get("approved_on") is None or get_datetime(rev.get("approved_on")) <= cutoff_end_dt
        )
        return bool(scope_ok or price_ok)

    # 6. Reconstruct cutoff-existent items and stages
    items_with_cutoff_pms = {it_id for (it_id, _st_id) in cutoff_existence_pms_by_pair}
    existent_items = []
    for it in raw_items:
        it_revs = revs_by_item.get(it.name, [])
        has_orig_lock = any(r.revision_type == "Original Lock" for r in it_revs)
        is_post_lock_addition = (not has_orig_lock) and (
            cint(it.get("is_variation_item")) == 1
            or cint(it.get("structure_is_variation_item")) == 1
            or (it.get("import_mode") or "") == "Variation"
            or any(r.revision_type in ("New Drawing Work Item", "New Item") for r in it_revs)
        )
        if is_post_lock_addition:
            existed_at_cutoff = (it.name in items_with_cutoff_pms) or any(
                _rev_visible_at_cutoff(r) for r in it_revs
            )
            if not existed_at_cutoff:
                continue
        existent_items.append(it)

    existent_item_ids = {it.name for it in existent_items}
    stages_by_item: dict[str, list] = {}
    existent_stages = []
    existent_stage_ids: set[str] = set()
    for st in raw_stages:
        if st.boq_item not in existent_item_ids:
            continue
        st_plan_state = stage_plan_map.get(st.name) or {"existed": True}
        st_has_cutoff_pm = (st.boq_item, st.name) in cutoff_existence_pms_by_pair
        if not st_plan_state.get("existed", True) and not st_has_cutoff_pm:
            continue
        existent_stages.append(st)
        existent_stage_ids.add(st.name)
        stages_by_item.setdefault(st.boq_item, []).append(st)

    # 7. Fail-closed visibility enforcement across items, stages, WBS nodes, and PM sheets
    resolved_direct_nodes: dict[str, tuple[str | None, str, str, str]] = {}
    for it in existent_items:
        if user != "Administrator" and not frappe.has_permission("BOQ Item", "read", doc=it.name):
            _deny_unpermitted_handoff()
        direct_loc = _resolve_target_location_at_cutoff(
            "BOQ Item",
            it.name,
            it.planned_execution_node,
            evidence_node_by_pair.get((it.name, None)),
            mapping_index,
            hist_nodes,
            hist_paths,
        )
        if allowed_nodes is not None and direct_loc[0] and direct_loc[0] not in allowed_nodes:
            _deny_unpermitted_handoff()
        resolved_direct_nodes[it.name] = direct_loc

    resolved_stage_nodes: dict[str, tuple[str | None, str, str, str]] = {}
    for st in existent_stages:
        if user != "Administrator" and not frappe.has_permission("BOQ Item Stage", "read", doc=st.name):
            _deny_unpermitted_handoff()
        st_loc = _resolve_target_location_at_cutoff(
            "BOQ Item Stage",
            st.name,
            st.execution_node,
            evidence_node_by_pair.get((st.boq_item, st.name)),
            mapping_index,
            hist_nodes,
            hist_paths,
        )
        if allowed_nodes is not None and st_loc[0] and st_loc[0] not in allowed_nodes:
            _deny_unpermitted_handoff()
        resolved_stage_nodes[st.name] = st_loc

    if user != "Administrator":
        permitted_pms: set[str] = set()
        for pm_map in (cutoff_existence_pms_by_pair, pre_opening_pms_by_pair):
            for (item_id, st_id), pm_names in pm_map.items():
                if item_id not in existent_item_ids:
                    continue
                if st_id is not None and st_id not in existent_stage_ids:
                    continue
                for pm_name in pm_names:
                    if pm_name not in permitted_pms:
                        # Under locking reads the manifest may include a sheet
                        # committed after a stale REPEATABLE READ snapshot opened;
                        # load the current row so permission checking does not
                        # mistake it for a missing document.
                        pm_doc = (
                            frappe.get_doc("Progress Measurement", pm_name, for_update=True)
                            if locking
                            else pm_name
                        )
                        if not frappe.has_permission("Progress Measurement", "read", doc=pm_doc):
                            _deny_unpermitted_handoff()
                        permitted_pms.add(pm_name)

    late_activity = [
        entry
        for (item_id, st_id), entry in late_activity_entries
        if item_id in existent_item_ids and (st_id is None or st_id in existent_stage_ids)
    ]

    # 8. Exact Decimal scope/pricing resolution per item
    def _resolve_item_scope_and_pricing_decimal(item):
        revs = revs_by_item.get(item.name, [])
        baselines = [r for r in revs if r.revision_type == "Original Lock"]
        baseline = baselines[-1] if baselines else None

        if baseline is not None:
            original_qty = to_decimal(baseline.revised_qty, label="Baseline revised_qty")
            rev_price_b = to_decimal(
                baseline.revised_unit_price, label="Baseline unit price", allow_none=True
            )
            if rev_price_b is not None and rev_price_b > ZERO:
                original_unit_price = rev_price_b
            else:
                original_unit_price = to_decimal(
                    baseline.contract_unit_price or item.contract_unit_price,
                    label="Contract unit price",
                )
            original_factor = to_decimal(
                baseline.get("pricing_factor") or item.factor or ONE,
                label="Baseline factor",
            )
        else:
            raw_orig = item.original_qty if item.original_qty is not None else item.quantity
            original_qty = to_decimal(raw_orig, label="Original qty")
            original_unit_price = to_decimal(item.contract_unit_price, label="Contract unit price")
            original_factor = to_decimal(item.factor or ONE, label="Item factor")

        eligible_scope = []
        eligible_priced = []
        visible_revision_ids: set[str] = set()
        if baseline is not None:
            visible_revision_ids.add(baseline.name)
        for rev in revs:
            if rev.revision_type == "Original Lock":
                continue
            if _rev_effective_date(rev) > cutoff_date:
                continue
            if rev.get("scope_status") == "Scope Approved":
                s_ts = rev.get("scope_approved_on") or rev.get("approved_on")
                if s_ts is None or get_datetime(s_ts) <= cutoff_end_dt:
                    eligible_scope.append(rev)
                    visible_revision_ids.add(rev.name)
            if rev.status == "Approved" and (rev.get("pricing_status") or "Priced") != "Pending Pricing":
                p_ts = rev.get("approved_on")
                if p_ts is None or get_datetime(p_ts) <= cutoff_end_dt:
                    eligible_priced.append(rev)
                    visible_revision_ids.add(rev.name)

        scope_rev = None
        if eligible_scope:
            eligible_scope.sort(
                key=lambda r: (
                    _rev_effective_date(r),
                    get_datetime(
                        r.get("scope_approved_on") or r.get("approved_on") or r.modified or r.creation
                    ),
                    get_datetime(r.creation),
                    r.name,
                ),
                reverse=True,
            )
            scope_rev = eligible_scope[0]

        priced_rev = None
        if eligible_priced:
            eligible_priced.sort(
                key=lambda r: (
                    _rev_effective_date(r),
                    get_datetime(r.get("approved_on") or r.modified or r.creation),
                    get_datetime(r.creation),
                    r.name,
                ),
                reverse=True,
            )
            priced_rev = eligible_priced[0]

        drawing_revised_qty = (
            to_decimal(scope_rev.revised_qty, label="Drawing revised qty") if scope_rev is not None else None
        )
        current_revised_qty = (
            to_decimal(priced_rev.revised_qty, label="Current revised qty")
            if priced_rev is not None
            else original_qty
        )
        effective_approved_qty = (
            drawing_revised_qty if drawing_revised_qty is not None else current_revised_qty
        )

        if scope_rev is not None:
            scope_is_priced = bool(priced_rev is not None and priced_rev.name == scope_rev.name) or bool(
                scope_rev.status == "Approved"
                and (scope_rev.get("pricing_status") or "Commercially Approved") != "Pending Pricing"
                and (
                    scope_rev.get("approved_on") is None
                    or get_datetime(scope_rev.get("approved_on")) <= cutoff_end_dt
                )
            )
            if scope_is_priced:
                raw_ps = (scope_rev.get("pricing_status") or "").strip()
                pricing_status = (
                    raw_ps
                    if raw_ps in ("Provisional Rate", "Commercially Approved")
                    else "Commercially Approved"
                )
            else:
                pricing_status = "Pending Pricing"
        elif priced_rev is not None:
            raw_ps = (priced_rev.get("pricing_status") or "").strip()
            pricing_status = (
                raw_ps if raw_ps in ("Provisional Rate", "Commercially Approved") else "Commercially Approved"
            )
        elif baseline is not None:
            pricing_status = "Contract Priced"
        else:
            pricing_status = item.get("pricing_status") or "Contract Priced"

        pricing_source = priced_rev or baseline
        if pricing_source is not None:
            rate_basis = (pricing_source.get("rate_application_basis") or RATE_BASIS_UNCHANGED).strip()
            rev_price = to_decimal(
                pricing_source.get("revised_unit_price"), label="Revised unit price", allow_none=True
            )
            if rev_price is not None and (rev_price > ZERO or rate_basis != RATE_BASIS_UNCHANGED):
                eff_price = rev_price
            else:
                eff_price = to_decimal(
                    pricing_source.get("contract_unit_price") or original_unit_price,
                    label="Effective unit price",
                )
            eff_factor = to_decimal(pricing_source.get("pricing_factor") or original_factor, label="Factor")
            bands, band_ver = _serialize_decimal_bands(
                pricing_source.get("rate_bands_json"), current_revised_qty, eff_price
            )
        else:
            rate_basis = RATE_BASIS_UNCHANGED
            eff_price = original_unit_price
            eff_factor = original_factor
            bands, band_ver = _serialize_decimal_bands(None, current_revised_qty, eff_price)

        return {
            "original_qty": original_qty,
            "baseline_lock_qty": to_decimal(baseline.revised_qty, label="Baseline qty")
            if baseline
            else original_qty,
            "drawing_revised_qty": drawing_revised_qty,
            "current_revised_qty": current_revised_qty,
            "effective_approved_qty": effective_approved_qty,
            "effective_scope_revision": scope_rev.name if scope_rev is not None else None,
            "effective_pricing_revision": pricing_source.name if pricing_source is not None else None,
            "visible_revision_ids": sorted(visible_revision_ids),
            "pricing_status": pricing_status,
            "effective_unit_price": eff_price,
            "rate_application_basis": rate_basis,
            "rate_bands": bands,
            "rate_band_version": band_ver,
            "factor": eff_factor,
        }

    # 9. Assemble items + full evidence manifest
    result_items: list[dict] = []
    any_pre_opening_unavailable = False
    header_opening_dates: list[str] = []
    all_pm_ids: set[str] = set()
    all_line_ids: set[str] = set()
    all_stage_ids: set[str] = set()
    all_node_ids: set[str] = set()
    all_revision_ids: set[str] = set()

    for item in existent_items:
        sp = _resolve_item_scope_and_pricing_decimal(item)
        all_revision_ids.update(sp["visible_revision_ids"])
        is_var = (
            cint(item.get("is_variation_item")) == 1 or cint(item.get("structure_is_variation_item")) == 1
        )

        item_stages = stages_by_item.get(item.name, ())
        has_stages = bool(item_stages)
        direct_node_id, direct_node_title, direct_node_code, direct_node_path = resolved_direct_nodes[
            item.name
        ]
        if direct_node_id:
            all_node_ids.add(direct_node_id)

        item_cum = ZERO
        item_opening = ZERO
        item_late = ZERO
        item_unavail_dates: list[str] = []
        item_open_dates: list[str] = []
        item_nodes_payload: list[dict] = []
        item_spr_ids: set[str] = set()

        # Direct targets (un-staged item or pre-stage direct evidence)
        direct_pair = (item.name, None)
        if pre_opening_unavail_by_pair.get(direct_pair):
            item_unavail_dates.append(pre_opening_unavail_by_pair[direct_pair])
        if opening_date_by_pair.get(direct_pair):
            item_open_dates.append(opening_date_by_pair[direct_pair])

        direct_locs = sorted(locations_by_pair.get(direct_pair, set()))
        if not has_stages and not direct_locs:
            direct_locs = [("REF", "")]
        for identity_key in direct_locs:
            loc_meta = resolver.metadata_for_identity(item.name, None, identity_key) if governed else None
            loc_ref = (
                loc_meta["location_code_snapshot"]
                if loc_meta and loc_meta.get("project_location")
                else identity_key[1]
            )
            tkey = (item.name, None, identity_key)
            d_cum = cum_by_target.get(tkey, ZERO)
            d_open = opening_by_target.get(tkey, ZERO)
            d_late = late_by_target.get(tkey, ZERO)
            ret_entry = latest_ret_by_target.get(tkey)
            rate_entry = latest_ref_rate_by_target.get(tkey)
            pm_ids = sorted(pm_ids_by_target.get(tkey, set()))
            line_ids = list(line_ids_by_target.get(tkey, ()))
            m_dates = sorted(m_dates_by_target.get(tkey, set()))
            acc_dates = sorted(acc_dates_by_target.get(tkey, set()))

            all_pm_ids.update(pm_ids)
            all_line_ids.update(line_ids)
            item_cum += d_cum
            item_opening += d_open
            item_late += d_late

            planned_qty = (
                loc_meta["unit_effective_planned_qty"]
                if loc_meta and loc_meta.get("project_location")
                else dec_str(sp["effective_approved_qty"])
            )
            item_nodes_payload.append(
                _location_evidence.build_evidence_node(
                    node_type="BOQ Item",
                    boq_item_stage=None,
                    stage_code="",
                    stage_name="",
                    stage_plan_status="Active",
                    planned_qty=planned_qty,
                    execution_node=direct_node_id,
                    execution_node_title=direct_node_title,
                    execution_node_ebs_code=direct_node_code,
                    execution_node_path=direct_node_path,
                    location_ref=loc_ref,
                    cum_accepted_measured_qty=dec_str(d_cum),
                    opening_balance_qty=dec_str(d_open),
                    late_accepted_qty=dec_str(d_late),
                    percent_retention=dec_str(ret_entry[0]) if ret_entry is not None else None,
                    retention_is_explicit=ret_entry is not None,
                    effective_retention_line_id=ret_entry[1] if ret_entry is not None else None,
                    reference_rate=dec_str(rate_entry[0]) if rate_entry is not None else None,
                    reference_rate_is_explicit=rate_entry is not None,
                    reference_rate_source=rate_entry[1] if rate_entry is not None else "",
                    effective_rate_source_ref=rate_entry[2] if rate_entry is not None else None,
                    progress_measurement_ids=pm_ids,
                    measurement_line_ids=line_ids,
                    measurement_dates=m_dates,
                    qs_acceptance_dates=acc_dates,
                    location_meta=loc_meta,
                )
            )

        item_stage_rows: list[dict] = []
        for st in item_stages:
            all_stage_ids.add(st.name)
            st_pair = (item.name, st.name)
            if pre_opening_unavail_by_pair.get(st_pair):
                item_unavail_dates.append(pre_opening_unavail_by_pair[st_pair])
            if opening_date_by_pair.get(st_pair):
                item_open_dates.append(opening_date_by_pair[st_pair])

            st_node_id, st_node_title, st_node_code, st_node_path = resolved_stage_nodes[st.name]
            if st_node_id:
                all_node_ids.add(st_node_id)
            st_sprs = spr_ids_by_stage.get(st.name, [])
            item_spr_ids.update(st_sprs)
            all_revision_ids.update(st_sprs)

            st_plan_state = stage_plan_map.get(st.name) or {
                "planned_qty": to_decimal(st.planned_qty, label="Stage planned qty"),
                "stage_plan_status": st.get("stage_plan_status") or "Active",
            }
            st_planned_qty = st_plan_state["planned_qty"]

            st_locs = sorted(locations_by_pair.get(st_pair, set())) or [("REF", "")]
            st_total_cum = ZERO
            st_total_open = ZERO
            st_total_late = ZERO

            for identity_key in st_locs:
                loc_meta = (
                    resolver.metadata_for_identity(item.name, st.name, identity_key) if governed else None
                )
                loc_ref = (
                    loc_meta["location_code_snapshot"]
                    if loc_meta and loc_meta.get("project_location")
                    else identity_key[1]
                )
                tkey = (item.name, st.name, identity_key)
                l_cum = cum_by_target.get(tkey, ZERO)
                l_open = opening_by_target.get(tkey, ZERO)
                l_late = late_by_target.get(tkey, ZERO)
                ret_entry = latest_ret_by_target.get(tkey)
                rate_entry = latest_ref_rate_by_target.get(tkey)
                pm_ids = sorted(pm_ids_by_target.get(tkey, set()))
                line_ids = list(line_ids_by_target.get(tkey, ()))
                m_dates = sorted(m_dates_by_target.get(tkey, set()))
                acc_dates = sorted(acc_dates_by_target.get(tkey, set()))

                all_pm_ids.update(pm_ids)
                all_line_ids.update(line_ids)
                st_total_cum += l_cum
                st_total_open += l_open
                st_total_late += l_late

                planned_qty = (
                    loc_meta["unit_effective_planned_qty"]
                    if loc_meta and loc_meta.get("project_location")
                    else dec_str(st_planned_qty)
                )
                item_nodes_payload.append(
                    _location_evidence.build_evidence_node(
                        node_type="Stage",
                        boq_item_stage=st.name,
                        stage_code=st.stage_code or "",
                        stage_name=st.stage_name or "",
                        stage_plan_status=st_plan_state["stage_plan_status"],
                        planned_qty=planned_qty,
                        execution_node=st_node_id,
                        execution_node_title=st_node_title,
                        execution_node_ebs_code=st_node_code,
                        execution_node_path=st_node_path,
                        location_ref=loc_ref,
                        cum_accepted_measured_qty=dec_str(l_cum),
                        opening_balance_qty=dec_str(l_open),
                        late_accepted_qty=dec_str(l_late),
                        percent_retention=dec_str(ret_entry[0]) if ret_entry is not None else None,
                        retention_is_explicit=ret_entry is not None,
                        effective_retention_line_id=ret_entry[1] if ret_entry is not None else None,
                        reference_rate=dec_str(rate_entry[0]) if rate_entry is not None else None,
                        reference_rate_is_explicit=rate_entry is not None,
                        reference_rate_source=rate_entry[1] if rate_entry is not None else "",
                        effective_rate_source_ref=rate_entry[2] if rate_entry is not None else None,
                        progress_measurement_ids=pm_ids,
                        measurement_line_ids=line_ids,
                        measurement_dates=m_dates,
                        qs_acceptance_dates=acc_dates,
                        location_meta=loc_meta,
                    )
                )

            item_cum += st_total_cum
            item_opening += st_total_open
            item_late += st_total_late
            item_stage_rows.append(
                {
                    "boq_item_stage": st.name,
                    "stage_code": st.stage_code or "",
                    "stage_name": st.stage_name or "",
                    "stage_plan_status": st_plan_state["stage_plan_status"],
                    "planned_qty": dec_str(st_planned_qty),
                    "execution_node": st_node_id,
                    "execution_node_title": st_node_title,
                    "execution_node_ebs_code": st_node_code,
                    "execution_node_path": st_node_path,
                    "cum_accepted_measured_qty": dec_str(st_total_cum),
                    "opening_balance_qty": dec_str(st_total_open),
                    "late_accepted_qty": dec_str(st_total_late),
                    "pre_opening_history_unavailable": bool(pre_opening_unavail_by_pair.get(st_pair)),
                    "opening_cutover_date": opening_date_by_pair.get(st_pair),
                }
            )

        item_pre_opening_unavailable = bool(item_unavail_dates)
        if item_pre_opening_unavailable:
            any_pre_opening_unavailable = True
        if item_open_dates:
            header_opening_dates.extend(item_open_dates)

        eff_approved = sp["effective_approved_qty"]
        exceeds_qty = item_cum - eff_approved
        if exceeds_qty <= DECIMAL_TOLERANCE:
            exceeds_qty = ZERO

        item_revision_ids = sorted(set(sp["visible_revision_ids"]) | item_spr_ids)
        result_items.append(
            {
                "boq_item": item.name,
                "boq_structure": item.structure,
                "title": item.structure_title or item.cost_item or item.name,
                "uom": item.unit,
                "is_variation_item": 1 if is_var else 0,
                "factor": dec_str(sp["factor"]),
                "original_qty": dec_str(sp["original_qty"]),
                "baseline_lock_qty": dec_str(sp["baseline_lock_qty"]),
                "drawing_revised_qty": (
                    dec_str(sp["drawing_revised_qty"]) if sp["drawing_revised_qty"] is not None else None
                ),
                "current_revised_qty": dec_str(sp["current_revised_qty"]),
                "effective_approved_qty": dec_str(eff_approved),
                "effective_scope_revision": sp["effective_scope_revision"],
                "effective_pricing_revision": sp["effective_pricing_revision"],
                "revision_ids": item_revision_ids,
                "pricing_status": sp["pricing_status"],
                "effective_unit_price": dec_str(sp["effective_unit_price"]),
                "rate_application_basis": sp["rate_application_basis"],
                "rate_bands": sp["rate_bands"],
                "rate_band_version": sp["rate_band_version"],
                "cum_accepted_measured_qty": dec_str(item_cum),
                "opening_balance_qty": dec_str(item_opening),
                "late_accepted_qty": dec_str(item_late),
                "exceeds_approved_scope_qty": dec_str(exceeds_qty),
                "pre_opening_history_unavailable": item_pre_opening_unavailable,
                "opening_cutover_date": min(item_open_dates) if item_open_dates else None,
                "direct_execution_node": direct_node_id,
                "direct_execution_node_path": direct_node_path,
                "stage_breakdown": item_stage_rows,
                "evidence_nodes": item_nodes_payload,
            }
        )

    evidence_manifest = {
        "boq_header": header.name,
        "period_cutoff_date": cutoff_date_str,
        "cutoff_end_timestamp": cutoff_end_str,
        "included_pm_ids": sorted(all_pm_ids),
        "included_pm_line_ids": sorted(all_line_ids),
        "included_stage_ids": sorted(all_stage_ids),
        "included_execution_node_ids": sorted(all_node_ids),
        "included_revision_ids": sorted(all_revision_ids),
    }
    evidence_manifest_hash = compute_canonical_sha256(evidence_manifest)

    payload = {
        "boq_header": header.name,
        "project": header.project,
        "contract_mode": header.contract_mode,
        "contract_context": contract_context,
        "company": contract_context["company"],
        "customer": contract_context["customer"],
        "currency": contract_context["currency"],
        "period_cutoff_date": cutoff_date_str,
        "cutoff_end_timestamp": cutoff_end_str,
        "site_timezone": site_tz,
        "observed_at": observed_at_str,
        "is_complete_boq_handoff": True,
        "pre_opening_history_unavailable": any_pre_opening_unavailable,
        "opening_cutover_date": min(header_opening_dates) if header_opening_dates else None,
        "late_activity": late_activity,
        "included_pm_ids": evidence_manifest["included_pm_ids"],
        "included_pm_line_ids": evidence_manifest["included_pm_line_ids"],
        "included_stage_ids": evidence_manifest["included_stage_ids"],
        "included_execution_node_ids": evidence_manifest["included_execution_node_ids"],
        "included_revision_ids": evidence_manifest["included_revision_ids"],
        "evidence_manifest_hash": evidence_manifest_hash,
        "items": result_items,
    }
    if governed:
        payload["location_governed"] = True
        payload["ledger_state_hash"] = _location_evidence.canonical_handoff_state_hash(payload)
    payload["source_response_hash"] = compute_canonical_sha256(payload)
    return payload


def reconcile_location_ledger_to_item_totals(
    boq_header: str, period_cutoff_date, handoff_payload: dict, *, locking: bool = False
) -> dict:
    return _location_evidence.reconcile_location_ledger_to_item_totals(
        boq_header, period_cutoff_date, handoff_payload, locking=locking
    )
