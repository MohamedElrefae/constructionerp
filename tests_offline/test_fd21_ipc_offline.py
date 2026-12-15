"""FD-21 F4 offline acceptance: IPC cutoff reconciliation, certification continuity,
conditional hashes, combined certificate tracing and settlement/financial regression.

Executes the real IPC services, controllers, invoice bridge, print/workbench and
settlement paths against isolated in-memory Frappe surfaces.  Real MariaDB
concurrency, DocPerm/User Permission runtime, Desk browser interaction and live
site checks remain authored in the gated integration/concurrency suites.
"""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import json
import sys
import types
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


fd21m = _load_module("fd21m_for_ipc_tests", HERE / "test_fd21_measurement_offline.py")

_spec_2c = importlib.util.spec_from_file_location(
    "slice2c_harness_for_fd21", HERE / "test_ipc_slice_2c_offline.py"
)
slice2c = importlib.util.module_from_spec(_spec_2c)
assert _spec_2c.loader is not None
_spec_2c.loader.exec_module(slice2c)
_DictObj = slice2c._DictObj


def _location_sql(env, q: str, params: list):
    """In-memory SQL handler for new location-evidence queries."""
    if "FROM `tabLocation Measurement Policy`" in q:
        rows = [
            copy.deepcopy(row)
            for row in env.tables.get("Location Measurement Policy", {}).values()
            if str(row.get("boq_header") or "") == str(params[0])
        ]
        if "`name` = %s" in q and len(params) > 1:
            rows = [row for row in rows if row.get("name") == params[1]]
        rows.sort(key=lambda row: str(row.get("name") or ""))
        return rows
    if "FROM `tabProject Location Audit`" in q:
        rows = [
            copy.deepcopy(row)
            for row in env.tables.get("Project Location Audit", {}).values()
            if str(row.get("project") or "") == str(params[0])
        ]
        rows.sort(key=lambda row: (str(row.get("changed_on") or ""), str(row.get("name") or "")))
        return rows
    if "FROM `tabProject Location`" in q:
        rows = [
            copy.deepcopy(row)
            for row in env.tables.get("Project Location", {}).values()
            if str(row.get("project") or "") == str(params[0])
        ]
        if "`name` = %s" in q and len(params) > 1:
            rows = [row for row in rows if row.get("name") == params[1]]
        deps = str(params[0])
        # `project` column filter is the only resolver query; lock helper returns rows ignored.
        rows = [
            row for row in rows if str(row.get("project") or "") == deps or str(row.get("name") or "") == deps
        ]
        rows.sort(key=lambda row: str(row.get("name") or ""))
        return rows
    if "FROM `tabLocation Plan Standard Unit`" in q:
        header = str(params[0])
        parents = {
            row.get("name")
            for row in env.tables.get("Location Plan Standard", {}).values()
            if str(row.get("boq_header") or "") == header
        }
        rows = [
            copy.deepcopy(row)
            for row in env.tables.get("Location Plan Standard Unit", {}).values()
            if str(row.get("parent") or "") in parents
        ]
        rows.sort(key=lambda row: str(row.get("name") or ""))
        return rows
    if "FROM `tabLocation Plan Standard`" in q:
        rows = [
            copy.deepcopy(row)
            for row in env.tables.get("Location Plan Standard", {}).values()
            if str(row.get("boq_header") or "") == str(params[0])
        ]
        rows.sort(key=lambda row: str(row.get("name") or ""))
        return rows
    if "FROM `tabLocation Unit Exception Line`" in q:
        header = str(params[0])
        parents = {
            row.get("name")
            for row in env.tables.get("Location Unit Exception", {}).values()
            if str(row.get("boq_header") or "") == header
        }
        rows = [
            copy.deepcopy(row)
            for row in env.tables.get("Location Unit Exception Line", {}).values()
            if str(row.get("parent") or "") in parents
        ]
        rows.sort(key=lambda row: str(row.get("name") or ""))
        return rows
    if "FROM `tabLocation Unit Exception`" in q:
        rows = [
            copy.deepcopy(row)
            for row in env.tables.get("Location Unit Exception", {}).values()
            if str(row.get("boq_header") or "") == str(params[0])
        ]
        rows.sort(key=lambda row: str(row.get("name") or ""))
        return rows
    if q.startswith("SELECT pm.* FROM `tabProgress Measurement` pm"):
        header = str(params[0])
        rows = [
            copy.deepcopy(row)
            for row in env.tables.get("Progress Measurement", {}).values()
            if str(row.get("boq_header") or "") == header
        ]
        rows.sort(key=lambda row: str(row.get("name") or ""))
        return rows
    if q.startswith("SELECT line.* FROM `tabProgress Measurement Line` line"):
        header = str(params[0])
        rows = []
        for pm in sorted(
            env.tables.get("Progress Measurement", {}).values(),
            key=lambda row: str(row.get("name") or ""),
        ):
            if str(pm.get("boq_header") or "") != header:
                continue
            for idx, line in enumerate(pm.get("lines") or (), start=1):
                item = copy.deepcopy(dict(line))
                item.setdefault("name", f"{pm.get('name')}-L{idx}")
                item.setdefault("parent", pm.get("name"))
                item.setdefault("parenttype", "Progress Measurement")
                item.setdefault("idx", idx)
                rows.append(item)
        rows.sort(key=lambda row: str(row.get("name") or ""))
        return rows
    return None


@contextlib.contextmanager
def _f4_runtime():
    with slice2c._slice2c_runtime() as rt:
        env, frappe = rt.env, rt.frappe
        if not hasattr(frappe, "_dict"):
            frappe._dict = lambda data=None, **kwargs: _DictObj(data or kwargs)
        if not hasattr(frappe.db, "get_single_value"):
            frappe.db.get_single_value = lambda doctype, field: None
        env.f4_legacy_reader_override = None
        pm_mod = sys.modules.get("construction.services.progress_measurement")
        if pm_mod is not None and not hasattr(pm_mod, "get_accepted_progress_as_of_for_ipc"):

            def _offline_legacy_reader(header, cutoff, *, locking=False):
                override = getattr(env, "f4_legacy_reader_override", None)
                if callable(override):
                    return override(header, cutoff, locking=locking)
                hoff_mod = sys.modules.get("construction.services.ipc_handoff")
                return copy.deepcopy(hoff_mod.get_ipc_handoff_snapshot(header, cutoff, locking=locking))

            pm_mod.get_accepted_progress_as_of_for_ipc = _offline_legacy_reader
            pm_mod.get_accepted_progress_as_of = _offline_legacy_reader
            rt.pm = pm_mod
        access_stub = types.ModuleType("construction.services.project_location_access")
        access_stub.resolve_location_access = lambda project, boq_header, ptype, user=None, locking=False: {
            "allowed": True,
            "full_header": True,
            "reason": "test",
            "visible_names": None,
            "locking": locking,
        }
        old_access = sys.modules.get("construction.services.project_location_access")
        sys.modules["construction.services.project_location_access"] = access_stub
        orig_sql = frappe.db.sql

        def wrapped_sql(query, values=(), as_dict=False, **kwargs):
            import re

            q = " ".join(str(query).split())
            raw = q.replace("%s", " ? ")
            # Parameter capture is explicit in expected branches; only positional values are used.
            params = list(values) if isinstance(values, list | tuple) else [values]
            if "FOR UPDATE" in q and q.startswith("SELECT `name`"):
                # Lock helper reads only serialize; handoff/resolver field reads use select * or fields.
                if not any(
                    marker in q
                    for marker in (
                        "`measurement_mode`",
                        "`location_code`",
                        "`standard_qty_per_unit`",
                        "`boq_item_stage`, `exception_type`",
                        "`project_location`, `included`",
                        "`delta_qty`",
                        "`old_value`",
                        "`project`, `status`",
                        "`contract_mode`",
                        "`retention_is_explicit`",
                    )
                ):
                    return []
            rows = _location_sql(env, q, params)
            if rows is not None:
                return [_DictObj(row) for row in rows]
            try:
                return orig_sql(query, values, as_dict=as_dict)
            except Exception:
                if "FOR UPDATE" in q:
                    return []
                if "SELECT pm.* FROM" in q or "SELECT line.* FROM `tabProgress Measurement Line`" in q:
                    rows = _location_sql(env, q, params)
                    if rows is not None:
                        return rows
                raise

        frappe.db.sql = wrapped_sql
        try:
            yield rt
        finally:
            if old_access is None:
                sys.modules.pop("construction.services.project_location_access", None)
            else:
                sys.modules["construction.services.project_location_access"] = old_access


def _seed_roles(env):
    env.add_user("qs@test.local", ["QS Engineer"], full_name="Omar QS")
    env.add_user("pm@test.local", ["Project Manager"], full_name="Youssef PM")
    env.add_user("finance@test.local", ["Accountant"], full_name="Heba Accountant")
    env.add_user("mgr@test.local", ["Accounts Manager"], full_name="Mona Accounts Mgr")
    env.add_user("comm@test.local", ["Contracts Manager"], full_name="Karim Contracts")
    env.add_user("owner@test.local", ["Construction Owner"], full_name="Tarek Owner")
    env.insert_raw(
        "Company",
        {
            "name": "NM Contracting",
            "company_name_ar": "شركة المقاولات",
            "default_currency": "EGP",
            "reconciliation_takes_effect_on": "Oldest Of Invoice Or Advance",
            "book_advance_payments_in_separate_party_account": 0,
        },
    )
    env.insert_raw(
        "Customer",
        {
            "name": "NUCA Client",
            "customer_name": "NUCA",
            "customer_name_in_arabic": "هيئة المجتمعات العمرانية",
        },
    )
    env.insert_raw(
        "Project",
        {
            "name": "PROJ-NM",
            "project_name": "New Mansoura",
            "project_name_ar": "المنصورة الجديدة",
            "company": "NM Contracting",
        },
    )
    env.insert_raw("UOM", {"name": "m", "uom_name_ar": "م"})
    env.insert_raw("UOM", {"name": "m3", "uom_name_ar": "م3"})


def _seed_profile(
    env, header: str, *, deduction_mode="weighted", vat_rate="0", contract_ref=None, profile_name=None
):
    env.insert_raw(
        "Contract Commercial Profile",
        {
            "name": profile_name or f"PROF-{header}",
            "boq_header": header,
            "project": "PROJ-NM",
            "contract_reference": contract_ref or f"CTR-{header}",
            "company": "NM Contracting",
            "customer": "NUCA Client",
            "currency": "EGP",
            "deduction_mode": deduction_mode,
            "prices_include_vat": 0,
            "vat_rate_pct": vat_rate,
            "vat_withholding_applies": 0,
            "vat_regime": "Exempt / Other",
            "vat_withholding_regime": "None",
            "negative_ipc_invoicing_enabled": 0,
            "ipc_numbering_policy": "IPC-{boq_header}-{###}",
            "rounding_precision": 2,
            "rounding_mode": "ROUND_HALF_UP",
            "rounding_tolerance": "0.01",
            "approval_state": "Active",
        },
    )


def _seed_location_header(
    rt,
    *,
    header="BOQ-F4",
    item="ITEM-LINE",
    stage="STG-LINE",
    item_qty="120",
    rate="1200",
    units=(
        ("PLOC-001", "SA-001", "Villa 1"),
        ("PLOC-002", "SA-002", "Villa 2"),
        ("PLOC-003", "SA-003", "Villa 3"),
    ),
    standard_qty="40.00",
    policy_mode="Location Based",
    effective_date="2026-10-01",
    policy_version=1,
    policy_status="Active",
    exceptions=(),
    contract_ref=None,
    header_title=None,
    deduction_mode="weighted",
):
    env = rt.env
    if "PROJ-NM" not in env.tables["Project"]:
        _seed_roles(env)
    contract_ref = contract_ref or f"CTR-{header}"
    env.insert_raw(
        "BOQ Header",
        {
            "name": header,
            "title": header_title or f"Location BOQ {header}",
            "project": "PROJ-NM",
            "status": "Locked",
            "contract_mode": "Private Fixed BOQ",
        },
    )
    env.insert_raw(
        "BOQ Structure",
        {
            "name": f"STR-{header}",
            "boq_header": header,
            "wbs_code": "1.1",
            "title": f"Civil {header}",
        },
    )
    env.insert_raw(
        "BOQ Item",
        {
            "name": item,
            "boq_header": header,
            "structure": f"STR-{header}",
            "cost_item": item,
            "unit": "m",
            "quantity": item_qty,
            "original_qty": item_qty,
            "current_revised_qty": item_qty,
            "contract_unit_price": rate,
            "factor": "1",
            "is_variation_item": 0,
            "quantity_certified": "0",
        },
    )
    if stage:
        env.insert_raw(
            "BOQ Item Stage",
            {
                "name": stage,
                "boq_item": item,
                "boq_header": header,
                "stage_code": "S1",
                "stage_name": "Linear Stage",
                "planned_qty": item_qty,
                "measured_executed_qty": "0",
                "certified_qty": "0",
                "stage_status": "Not Started",
                "execution_node": None,
                "stage_plan_status": "Active",
                "plan_effective_date": effective_date,
            },
        )
    for idx, (ploc, code, title) in enumerate(units, start=1):
        env.insert_raw(
            "Project Location",
            {
                "name": ploc,
                "project": "PROJ-NM",
                "company": "NM Contracting",
                "cost_center": None,
                "boq_header": header,
                "location_code": code,
                "normalized_location_code": code.lower(),
                "actual_villa_no": code,
                "plot_no": f"P-{idx:03d}",
                "zone": "Z1",
                "title_en": title,
                "title_ar": f"فيلا {idx}",
                "status": "Active",
                "effective_from": "",
                "effective_to": "",
                "is_referenced": 1,
            },
        )
    env.insert_raw(
        "Location Measurement Policy",
        {
            "name": f"LMP-{header}-{policy_version}",
            "project": "PROJ-NM",
            "company": "NM Contracting",
            "cost_center": None,
            "boq_header": header,
            "boq_item": item,
            "boq_item_stage": stage,
            "measurement_mode": policy_mode,
            "policy_version": policy_version,
            "effective_date": effective_date,
            "status": policy_status,
            "cutover_reconciliation_ref": "",
            "proposed_by": "qs@test.local",
            "approved_by": "comm@test.local" if policy_status in ("Active", "Superseded") else None,
            "approved_on": "2026-10-01 08:00:00" if policy_status in ("Active", "Superseded") else None,
        },
    )
    standard_name = f"LPS-{header}"
    env.insert_raw(
        "Location Plan Standard",
        {
            "name": standard_name,
            "project": "PROJ-NM",
            "boq_header": header,
            "boq_item": item,
            "boq_item_stage": stage,
            "uom": "m",
            "standard_qty_per_unit": standard_qty,
            "roster_mode": "All Active Units",
            "effective_date": effective_date,
            "revision_no": 1,
            "status": "Approved",
            "approved_by": "comm@test.local",
            "approved_on": "2026-10-01 08:00:00",
        },
    )
    for idx, (ploc, _code, _title) in enumerate(units, start=1):
        env.insert_raw(
            "Location Plan Standard Unit",
            {
                "name": f"LPSU-{header}-{idx}",
                "parent": standard_name,
                "parenttype": "Location Plan Standard",
                "parentfield": "applicable_units",
                "idx": idx,
                "project_location": ploc,
                "included": 1,
            },
        )
    for ex_idx, exception in enumerate(exceptions, start=1):
        ex_name = exception.get("name") or f"LUE-{header}-{ex_idx}"
        env.insert_raw(
            "Location Unit Exception",
            {
                "name": ex_name,
                "project": "PROJ-NM",
                "boq_header": header,
                "boq_item": item,
                "boq_item_stage": stage,
                "exception_type": exception.get("exception_type", "Zero-Net Redistribution"),
                "effective_date": exception.get("effective_date", effective_date),
                "reason": exception.get("reason", "Approved signed exception"),
                "status": exception.get("status", "Applied"),
                "idempotency_key": exception.get("idempotency_key", ex_name),
            },
        )
        for line_idx, line in enumerate(exception.get("lines") or (), start=1):
            env.insert_raw(
                "Location Unit Exception Line",
                {
                    "name": f"{ex_name}-L{line_idx}",
                    "parent": ex_name,
                    "parenttype": "Location Unit Exception",
                    "idx": line_idx,
                    "project_location": line["project_location"],
                    "delta_qty": line["delta_qty"],
                },
            )
    _seed_profile(env, header, contract_ref=contract_ref, deduction_mode=deduction_mode)
    return standard_name


def _add_pm(
    rt,
    name,
    header,
    *,
    measurement_type,
    measurement_date,
    period_cutoff_date,
    qs_accepted_on,
    lines,
    is_system_opening=0,
):
    rt.env.insert_raw(
        "Progress Measurement",
        {
            "name": name,
            "boq_header": header,
            "project": "PROJ-NM",
            "status": "Accepted",
            "measurement_type": measurement_type,
            "measurement_date": measurement_date,
            "period_cutoff_date": period_cutoff_date,
            "qs_accepted_on": qs_accepted_on,
            "imported_on": qs_accepted_on,
            "is_system_opening": is_system_opening,
            "lines": lines,
        },
    )


def _pm_line(
    name,
    item,
    stage,
    ploc,
    delta,
    *,
    code="",
    retention=None,
    retention_is_explicit=None,
    policy_version=1,
    entry_mode="Cumulative",
    idx=1,
):
    if retention_is_explicit is None:
        retention_is_explicit = 1 if retention is not None else 0
    return {
        "name": name,
        "boq_item": item,
        "boq_item_stage": stage,
        "project_location": ploc,
        "location_ref": code,
        "period_qty_delta": delta,
        "previous_accepted_qty": "0",
        "resulting_cumulative_qty": delta,
        "entered_value_raw": str(delta),
        "entered_value": delta,
        "entry_mode": entry_mode,
        "is_explicit_zero": 1 if Decimal(str(delta)) == 0 else 0,
        "measurement_policy_version": policy_version,
        "basis_qty_snapshot": "0",
        "percent_retention": retention,
        "retention_is_explicit": retention_is_explicit,
        "reference_rate": None,
        "reference_rate_is_explicit": 0,
        "idx": idx,
    }


def _open_baseline(rt, header, item, qty, opening_date="2026-11-01"):
    svc = rt.ipc_service
    rt.frappe.session.user = "qs@test.local"
    ipc0 = svc.create_opening_baseline_ipc(
        header,
        opening_date,
        items_payload=[{"boq_item": item, "current_certified_cum_qty": qty}],
    )
    rt.frappe.session.user = "finance@test.local"
    svc.verify_opening_baseline_finance(ipc0.name)
    rt.frappe.session.user = "comm@test.local"
    return svc.lock_opening_baseline_ipc(ipc0.name)


def _e04_fixture(rt, *, header="BOQ-F4", item="ITEM-LINE", stage="STG-LINE"):
    _seed_location_header(
        rt, header=header, item=item, stage=stage, item_qty="120", rate="1200", standard_qty="40.00"
    )
    _add_pm(
        rt,
        f"PM-{header}-OPEN",
        header,
        measurement_type="Opening Measurement",
        measurement_date="2026-11-01",
        period_cutoff_date="2026-11-01",
        qs_accepted_on=None,
        is_system_opening=1,
        lines=[
            _pm_line(f"L-{header}-O1", item, stage, "PLOC-001", "30", code="SA-001", retention="0", idx=1),
            _pm_line(f"L-{header}-O2", item, stage, "PLOC-002", "40", code="SA-002", retention="0", idx=2),
            _pm_line(f"L-{header}-O3", item, stage, "PLOC-003", "20", code="SA-003", retention="0", idx=3),
        ],
    )
    _add_pm(
        rt,
        f"PM-{header}-PERIOD",
        header,
        measurement_type="Period Measurement",
        measurement_date="2026-12-10",
        period_cutoff_date="2026-12-14",
        qs_accepted_on="2026-12-14 10:00:00",
        lines=[
            _pm_line(f"L-{header}-P1", item, stage, "PLOC-001", "10", code="SA-001", retention="0", idx=1),
            _pm_line(f"L-{header}-P2", item, stage, "PLOC-002", "15", code="SA-002", retention="0", idx=2),
            _pm_line(f"L-{header}-P3", item, stage, "PLOC-003", "-2", code="SA-003", retention="0", idx=3),
        ],
    )
    return _open_baseline(rt, header, item, "90")


def _finance_admin(rt, doctype, name):
    previous = rt.frappe.session.user
    rt.frappe.session.user = "finance@test.local"
    try:
        return rt.ipc_service.verify_ipc_finance(doctype, name)
    finally:
        rt.frappe.session.user = previous


def _approve_standalone(rt, ipc, *, summary_overrides=None, item_overrides=None, pdf=True):
    env, svc = rt.env, rt.ipc_service
    rt.frappe.session.user = "pm@test.local"
    pdf_name = None
    if pdf:
        fdoc = env.add_private_pdf(
            "IPC Calculation", ipc.name, f"{ipc.name}.pdf", b"%PDF-1.4\n" + ipc.name.encode()
        )
        pdf_name = fdoc["file_url"]
    current_doc = rt.frappe.get_doc("IPC Calculation", ipc.name)
    if current_doc.status == "Draft":
        svc.submit_ipc_for_certification(ipc.name)
    _finance_admin(rt, "IPC Calculation", ipc.name)
    rt.frappe.session.user = "pm@test.local"
    svc.record_consultant_certification(
        ipc.name,
        certification_basis="External Signed Document" if pdf_name else "Internal Only",
        owner_ipc_reference=f"OWN-{ipc.name}",
        owner_ipc_document=pdf_name,
        consultant_certified_date="2026-12-15",
        item_overrides=item_overrides,
        summary_overrides=summary_overrides,
        net_override_reason_code="CONTRACT_DEDUCTIONS" if summary_overrides else None,
        net_override_reason="Apply contract summary overrides" if summary_overrides else None,
    )
    rt.frappe.session.user = "finance@test.local"
    svc.verify_ipc_finance("IPC Calculation", ipc.name)
    rt.frappe.session.user = "comm@test.local"
    return svc.approve_ipc_commercial(ipc.name)


# ---------------------------------------------------------------------------
# F4 tests (initial T12/T14/T15/T16/T17/T18/T19)
# ---------------------------------------------------------------------------


def test_t12_both_cutoff_readers_align_and_reconcile_e04_113():
    with fd21m._runtime_context() as rt:
        env = rt.env
        fd21m._seed_e04(env, rt)
        env.tables["BOQ Item"]["ITEM-LINE"]["quantity"] = 120
        env.tables["BOQ Item"]["ITEM-LINE"]["original_qty"] = 120
        env.tables["BOQ Item"]["ITEM-LINE"]["current_revised_qty"] = 120
        env.tables["BOQ Item"]["ITEM-LINE"]["contract_unit_price"] = 1200
        env.tables["BOQ Item Stage"]["STG-LINE"]["planned_qty"] = 120
        env.tables["BOQ Item Stage"]["STG-LINE"]["boq_header"] = "SA"
        env.tables["Location Plan Standard"]["LPS-E04"] = {
            "name": "LPS-E04",
            "project": "PRJ-1",
            "boq_header": "SA",
            "boq_item": "ITEM-LINE",
            "boq_item_stage": "STG-LINE",
            "standard_qty_per_unit": "40.00",
            "roster_mode": "All Active Units",
            "effective_date": "2026-10-01",
            "revision_no": 1,
            "status": "Approved",
        }
        for idx, loc in enumerate(("PLOC-001", "PLOC-002", "PLOC-003"), start=1):
            env.tables["Location Plan Standard Unit"][f"LPSU-E04-{idx}"] = {
                "name": f"LPSU-E04-{idx}",
                "parent": "LPS-E04",
                "project_location": loc,
                "included": 1,
            }
            env.tables["Project Location"][loc]["boq_header"] = "SA"
            env.tables["Project Location"][loc]["actual_villa_no"] = f"SA-00{idx}"
        env.tables["Location Measurement Policy"]["LMP-00001"]["effective_date"] = "2026-10-01"
        env.add_opening_line(
            "PM-OPEN-1", "ITEM-LINE", "STG-LINE", "PLOC-001", "30.00", measurement_date="2026-11-01"
        )
        env.add_opening_line(
            "PM-OPEN-2", "ITEM-LINE", "STG-LINE", "PLOC-002", "40.00", measurement_date="2026-11-01"
        )
        env.add_opening_line(
            "PM-OPEN-3", "ITEM-LINE", "STG-LINE", "PLOC-003", "20.00", measurement_date="2026-11-01"
        )
        for pm_name in ("PM-OPEN-1", "PM-OPEN-2", "PM-OPEN-3"):
            env.tables["Progress Measurement"][pm_name]["is_system_opening"] = 1
            env.tables["Progress Measurement"][pm_name]["qs_accepted_on"] = None
            env.tables["Progress Measurement"][pm_name]["imported_on"] = None
        env.tables["Progress Measurement"]["PM-PERIOD"] = {
            "name": "PM-PERIOD",
            "project": "PRJ-1",
            "boq_header": "SA",
            "measurement_type": "Period Measurement",
            "measurement_date": "2026-12-10",
            "period_cutoff_date": "2026-12-14",
            "status": "Accepted",
            "is_system_opening": 0,
            "qs_accepted_on": "2026-12-14 10:00:00",
            "creation": "2026-12-14 10:00:00",
        }
        for idx, (loc, delta, code) in enumerate(
            (
                ("PLOC-001", "10.00", "SA-001"),
                ("PLOC-002", "15.00", "SA-002"),
                ("PLOC-003", "-2.00", "SA-003"),
            ),
            start=1,
        ):
            env.tables["Progress Measurement Line"][f"PML-PERIOD-{idx}"] = {
                "name": f"PML-PERIOD-{idx}",
                "parent": "PM-PERIOD",
                "parenttype": "Progress Measurement",
                "idx": idx,
                "boq_item": "ITEM-LINE",
                "boq_item_stage": "STG-LINE",
                "project_location": loc,
                "location_ref": code,
                "period_qty_delta": float(delta),
                "measurement_policy_version": 1,
                "basis_qty_snapshot": 0.0,
                "entered_value_raw": delta,
                "entry_mode": "Cumulative",
                "is_explicit_zero": 0,
                "percent_retention": "0",
                "reference_rate": None,
                "reference_rate_is_explicit": 0,
            }
        handoff, _eng = fd21m._load_ipc_handoff_for_offline(rt)
        try:
            env.user = "Administrator"
            payload = handoff.get_ipc_handoff_snapshot("SA", "2026-12-14")
            legacy = rt.pm.get_accepted_progress_as_of("SA", "2026-12-14")
            assert Decimal(payload["items"][0]["cum_accepted_measured_qty"]) == Decimal("113")
            assert payload["items"][0]["evidence_nodes"]
            by_ploc = {
                node["project_location"]: node
                for node in payload["items"][0]["evidence_nodes"]
                if node["project_location"]
            }
            assert Decimal(by_ploc["PLOC-001"]["cum_accepted_measured_qty"]) == Decimal("40")
            assert by_ploc["PLOC-001"]["planned_qty"] == "40"
            assert Decimal(by_ploc["PLOC-001"]["unit_effective_planned_qty"]) == Decimal("40")
            assert Decimal(by_ploc["PLOC-001"]["percent_complete"]) == Decimal("100")
            assert by_ploc["PLOC-001"]["location_code_snapshot"] == "SA-001"
            assert by_ploc["PLOC-001"]["location_title_snapshot"] == "Villa 1"
            assert by_ploc["PLOC-001"]["policy_version_snapshot"] == 1
            # Independent SQL reconciliation ties exact 2dp and both readers agree.
            summary = handoff.reconcile_location_ledger_to_item_totals("SA", "2026-12-14", payload)
            assert summary["item_totals"]["ITEM-LINE"] == "113.00"
            aligned = handoff._location_evidence.compare_cutoff_reader_payloads(payload, legacy)
            assert aligned["aligned"] is True
            locked = handoff._location_evidence.assert_cutoff_readers_agree(
                "SA", "2026-12-14", payload, locking=True, governed=True
            )
            assert locked["aligned"] is True
            # Tamper 113.00 -> 113.01 / 113.50 must block at reconciliation.
            for bad in ("113.01", "113.50"):
                tampered = copy.deepcopy(payload)
                tampered["items"][0]["cum_accepted_measured_qty"] = bad
                with pytest.raises(rt.frappe.ValidationError, match=r"113\.00"):
                    handoff.reconcile_location_ledger_to_item_totals("SA", "2026-12-14", tampered)
            # Unit-level offsetting change with same item total is rejected.
            tampered_units = copy.deepcopy(payload)
            by_ploc_t = {
                node["project_location"]: node
                for node in tampered_units["items"][0]["evidence_nodes"]
                if node["project_location"]
            }
            by_ploc_t["PLOC-001"]["cum_accepted_measured_qty"] = "50"
            by_ploc_t["PLOC-003"]["cum_accepted_measured_qty"] = "8"
            tampered_units["items"][0]["cum_accepted_measured_qty"] = "113"
            with pytest.raises(
                rt.frappe.ValidationError, match="item 'ITEM-LINE', stage 'STG-LINE', unit 'PLOC-001'"
            ):
                handoff.reconcile_location_ledger_to_item_totals("SA", "2026-12-14", tampered_units)
            # Duplicate source line identity is refused even if totals are offset elsewhere.
            dup = copy.deepcopy(payload)
            dup["included_pm_line_ids"].append(dup["included_pm_line_ids"][0])
            with pytest.raises(rt.frappe.ValidationError, match="duplicate source line"):
                handoff.reconcile_location_ledger_to_item_totals("SA", "2026-12-14", dup)
            # Omitted line evidence is refused even when numeric totals still tie.
            omitted = copy.deepcopy(payload)
            omitted["included_pm_line_ids"].pop()
            with pytest.raises(rt.frappe.ValidationError, match="completeness/uniqueness"):
                handoff.reconcile_location_ledger_to_item_totals("SA", "2026-12-14", omitted)
            # Per-stage shift with unchanged item total is refused.
            stage_shift = copy.deepcopy(payload)
            stage_shift["items"][0]["stage_breakdown"][0]["cum_accepted_measured_qty"] = "114"
            with pytest.raises(rt.frappe.ValidationError, match="stage 'STG-LINE'"):
                handoff.reconcile_location_ledger_to_item_totals("SA", "2026-12-14", stage_shift)
            # Duplicate source line index in the independent ledger is refused.
            env.tables["Progress Measurement Line"]["PML-DUP-INDEX"] = {
                "name": "PML-DUP-INDEX",
                "parent": "PM-PERIOD",
                "parenttype": "Progress Measurement",
                "idx": 1,
                "boq_item": "ITEM-LINE",
                "boq_item_stage": "STG-LINE",
                "project_location": "PLOC-001",
                "location_ref": "SA-001",
                "period_qty_delta": 0.0,
                "measurement_policy_version": 1,
                "basis_qty_snapshot": 0.0,
                "entered_value_raw": "0.00",
                "entry_mode": "Cumulative",
                "is_explicit_zero": 0,
                "percent_retention": "0",
                "reference_rate": None,
                "reference_rate_is_explicit": 0,
            }
            try:
                with pytest.raises(rt.frappe.ValidationError, match="Duplicate source line index"):
                    handoff.reconcile_location_ledger_to_item_totals("SA", "2026-12-14", payload)
            finally:
                env.tables["Progress Measurement Line"].pop("PML-DUP-INDEX", None)
        finally:
            sys.modules.pop("construction.services.ipc_engine", None)
            sys.modules.pop("construction.services.location_ipc_evidence", None)


def test_t12_prepare_submit_tamper_stale_and_override_gates_block():
    with _f4_runtime() as rt:
        header, item, stage = "BOQ-F4", "ITEM-LINE", "STG-LINE"
        _e04_fixture(rt)
        svc = rt.ipc_service
        rt.frappe.session.user = "qs@test.local"
        ipc = svc.prepare_ipc_calculation(header, "2026-11-02", "2026-12-14", cutoff_date="2026-12-14")
        assert Decimal(str(ipc.items[0].accepted_measured_cum_qty)) == Decimal("113")
        assert Decimal(str(ipc.items[0].period_certified_qty)) == Decimal("23")
        assert Decimal(str(ipc.approved_net_payable)) == Decimal("27600")
        snap_by_ploc = {snap.project_location: snap for snap in ipc.measurement_snapshots}
        assert Decimal(str(snap_by_ploc["PLOC-001"].cum_accepted_qty)) == Decimal("40")
        assert Decimal(str(snap_by_ploc["PLOC-001"].unit_effective_planned_qty)) == Decimal("40")
        assert Decimal(str(snap_by_ploc["PLOC-001"].percent_complete)) == Decimal("100")
        assert snap_by_ploc["PLOC-001"].location_code_snapshot == "SA-001"

        # Override cannot bypass a measurement mismatch in the source ledger.
        # Tamper the stored prepared item to 113.01 -> submit blocks stale/tampered.
        rt.env.tables["IPC Calculation"][ipc.name]["items"][0]["accepted_measured_cum_qty"] = "113.01"
        with pytest.raises(rt.frappe.ValidationError, match=r"113\.00|113\.01|stale|tamper"):
            svc.submit_ipc_for_certification(ipc.name)
        rt.env.tables["IPC Calculation"][ipc.name]["items"][0]["accepted_measured_cum_qty"] = "113"

        # Tamper only a unit snapshot -> submit blocks.
        snap_row = rt.env.tables["IPC Calculation"][ipc.name]["measurement_snapshots"][0]
        original_cum = snap_row["cum_accepted_qty"]
        snap_row["cum_accepted_qty"] = "50"
        with pytest.raises(rt.frappe.ValidationError, match=r"snapshot|reconciliation|changed"):
            svc.submit_ipc_for_certification(ipc.name)
        snap_row["cum_accepted_qty"] = original_cum

        # Tamper the stored source snapshot hash -> submit blocks.
        stored_snapshot = rt.env.tables["IPC Calculation"][ipc.name]["source_response_snapshot"]
        parsed_snapshot = json.loads(stored_snapshot)
        parsed_snapshot["items"][0]["cum_accepted_measured_qty"] = "113.01"
        rt.env.tables["IPC Calculation"][ipc.name]["source_response_snapshot"] = json.dumps(parsed_snapshot)
        with pytest.raises(rt.frappe.ValidationError, match=r"hash|changed|tamper"):
            svc.submit_ipc_for_certification(ipc.name)
        rt.env.tables["IPC Calculation"][ipc.name]["source_response_snapshot"] = stored_snapshot

        # A new accepted measurement within the cutoff after preparation makes the draft stale.
        _add_pm(
            rt,
            "PM-LATE-PREP",
            header,
            measurement_type="Period Measurement",
            measurement_date="2026-12-12",
            period_cutoff_date="2026-12-14",
            qs_accepted_on="2026-12-14 12:00:00",
            lines=[_pm_line("L-STALE-1", item, stage, "PLOC-001", "1.00", code="SA-001", retention="0")],
        )
        with pytest.raises(rt.frappe.ValidationError, match=r"changed|refresh|reconciliation"):
            svc.submit_ipc_for_certification(ipc.name)
        # restore ledger to 113 for subsequent steps
        rt.env.tables["Progress Measurement"].pop("PM-LATE-PREP")
        rt.env.tables["Progress Measurement"].pop("PM-LATE-PREP", None)
        # remove stale extra pm line stored inside embedded? slice2c stores embedded; pop removes.

        # Remove the blocked draft, then inject assembled drift 113.01 / 113.50 at prepare.
        rt.env.tables["IPC Calculation"].pop(ipc.name)
        line = rt.env.tables["Progress Measurement"]["PM-BOQ-F4-PERIOD"]["lines"][0]
        original_handoff = svc.get_ipc_handoff_snapshot
        for bad in ("113.01", "113.50"):

            def _drifted_handoff(boq_header, cutoff, *, locking=False, _bad=bad):
                payload = copy.deepcopy(original_handoff(boq_header, cutoff, locking=locking))
                payload["items"][0]["cum_accepted_measured_qty"] = _bad
                return payload

            svc.get_ipc_handoff_snapshot = _drifted_handoff
            with pytest.raises(rt.frappe.ValidationError, match=r"113\.00|113\.01|113\.50|reconciliation"):
                svc.prepare_ipc_calculation(header, "2026-11-02", "2026-12-14", cutoff_date="2026-12-14")
        svc.get_ipc_handoff_snapshot = original_handoff
        # Fresh prepare/submission path now works; consultant override cannot bypass changed source.
        ipc2 = svc.prepare_ipc_calculation(header, "2026-11-02", "2026-12-14", cutoff_date="2026-12-14")
        rt.frappe.session.user = "pm@test.local"
        svc.submit_ipc_for_certification(ipc2.name)
        _finance_admin(rt, "IPC Calculation", ipc2.name)
        # Change source ledger after submit, then attempt a consultant override -> blocked.
        line2 = rt.env.tables["Progress Measurement"]["PM-BOQ-F4-PERIOD"]["lines"][0]
        line2["period_qty_delta"] = "10.01"
        with pytest.raises(rt.frappe.ValidationError, match=r"113\.00|113\.01|reconciliation"):
            svc.record_consultant_certification(
                ipc2.name,
                certification_basis="Internal Only",
                item_overrides=[
                    {
                        "boq_item": item,
                        "current_certified_cum_qty": "113.01",
                        "override_reason_code": "Consultant Disputed Qty",
                        "override_reason": "Attempt to override source mismatch",
                        "supporting_evidence": "/private/files/evidence.pdf",
                    }
                ],
            )
        line2["period_qty_delta"] = "10"


def test_t14_e05_three_certification_branches_total_68_and_81600_each():
    results = []
    for branch, first_override in (("A", None), ("B", "100"), ("C", "120")):
        with _f4_runtime() as rt:
            header = f"BOQ-E05-{branch}"
            item = f"ITEM-E05-{branch}"
            stage = f"STG-E05-{branch}"
            _seed_location_header(
                rt,
                header=header,
                item=item,
                stage=stage,
                item_qty="200",
                rate="1200",
                standard_qty="60.00",
                contract_ref=f"CTR-E05-{branch}",
            )
            # opening baseline 90 and opening measurements 30/40/20
            _add_pm(
                rt,
                f"PM-{header}-OPEN",
                header,
                measurement_type="Opening Measurement",
                measurement_date="2026-11-01",
                period_cutoff_date="2026-11-01",
                qs_accepted_on=None,
                is_system_opening=1,
                lines=[
                    _pm_line(
                        f"O1-{branch}", item, stage, "PLOC-001", "30", code="SA-001", retention="0", idx=1
                    ),
                    _pm_line(
                        f"O2-{branch}", item, stage, "PLOC-002", "40", code="SA-002", retention="0", idx=2
                    ),
                    _pm_line(
                        f"O3-{branch}", item, stage, "PLOC-003", "20", code="SA-003", retention="0", idx=3
                    ),
                ],
            )
            _open_baseline(rt, header, item, "90", opening_date="2026-11-01")
            _add_pm(
                rt,
                f"PM-{header}-1",
                header,
                measurement_type="Period Measurement",
                measurement_date="2026-12-10",
                period_cutoff_date="2026-12-14",
                qs_accepted_on="2026-12-14 10:00:00",
                lines=[
                    _pm_line(
                        f"P1-{branch}", item, stage, "PLOC-001", "10", code="SA-001", retention="0", idx=1
                    ),
                    _pm_line(
                        f"P2-{branch}", item, stage, "PLOC-002", "15", code="SA-002", retention="0", idx=2
                    ),
                    _pm_line(
                        f"P3-{branch}", item, stage, "PLOC-003", "-2", code="SA-003", retention="0", idx=3
                    ),
                ],
            )
            svc = rt.ipc_service
            rt.frappe.session.user = "qs@test.local"
            ipc1 = svc.prepare_ipc_calculation(header, "2026-11-02", "2026-12-14", cutoff_date="2026-12-14")
            item_overrides = None
            if first_override:
                item_overrides = [
                    {
                        "boq_item": item,
                        "current_certified_cum_qty": first_override,
                        "override_reason_code": "CONSULTANT_VARIANCE",
                        "override_reason": f"Branch {branch} certification variance at item level",
                        "supporting_evidence": "/private/files/e05-support.pdf" if branch == "C" else "",
                    }
                ]
            approved1 = _approve_standalone(rt, ipc1, item_overrides=item_overrides)
            row1 = approved1.items[0]
            if branch == "A":
                assert Decimal(str(row1.current_certified_cum_qty)) == Decimal("113")
                assert Decimal(str(row1.period_certified_qty)) == Decimal("23")
                assert Decimal(str(row1.period_approved_value)) == Decimal("27600")
                assert Decimal(str(row1.uncertified_wip_qty)) == Decimal("0")
            elif branch == "B":
                assert Decimal(str(row1.current_certified_cum_qty)) == Decimal("100")
                assert Decimal(str(row1.period_certified_qty)) == Decimal("10")
                assert Decimal(str(row1.period_approved_value)) == Decimal("12000")
                assert Decimal(str(row1.uncertified_wip_qty)) == Decimal("13")
                assert Decimal(str(row1.uncertified_wip_qty)) * Decimal(str(row1.applicable_rate)) == Decimal(
                    "15600"
                )
                # Item-level variance only; unit evidence remains accepted measured 113.
                assert sum(
                    Decimal(str(s.cum_accepted_qty)) for s in approved1.measurement_snapshots
                ) == Decimal("113")
            else:
                assert Decimal(str(row1.current_certified_cum_qty)) == Decimal("120")
                assert Decimal(str(row1.period_certified_qty)) == Decimal("30")
                assert Decimal(str(row1.period_approved_value)) == Decimal("36000")
                assert Decimal(str(row1.uncertified_wip_qty)) == Decimal("0")
                excess_qty = Decimal(str(row1.current_certified_cum_qty)) - Decimal(
                    str(row1.accepted_measured_cum_qty)
                )
                assert excess_qty == Decimal("7")
                assert excess_qty * Decimal(str(row1.applicable_rate)) == Decimal("8400")
            # Next period measured work reaches 158 (+15 per unit).
            _add_pm(
                rt,
                f"PM-{header}-2",
                header,
                measurement_type="Period Measurement",
                measurement_date="2027-01-10",
                period_cutoff_date="2027-01-31",
                qs_accepted_on="2027-01-31 10:00:00",
                lines=[
                    _pm_line(
                        f"N1-{branch}", item, stage, "PLOC-001", "15", code="SA-001", retention="0", idx=1
                    ),
                    _pm_line(
                        f"N2-{branch}", item, stage, "PLOC-002", "15", code="SA-002", retention="0", idx=2
                    ),
                    _pm_line(
                        f"N3-{branch}", item, stage, "PLOC-003", "15", code="SA-003", retention="0", idx=3
                    ),
                ],
            )
            rt.frappe.session.user = "qs@test.local"
            ipc2 = svc.prepare_ipc_calculation(header, "2026-12-15", "2027-01-31", cutoff_date="2027-01-31")
            approved2 = _approve_standalone(rt, ipc2)
            row2 = approved2.items[0]
            assert Decimal(str(row2.current_certified_cum_qty)) == Decimal("158")
            expected_next = {"A": "45", "B": "58", "C": "38"}[branch]
            expected_value = {"A": "54000", "B": "69600", "C": "45600"}[branch]
            assert Decimal(str(row2.period_certified_qty)) == Decimal(expected_next)
            assert Decimal(str(row2.period_approved_value)) == Decimal(expected_value)
            total_qty = Decimal(str(row1.period_certified_qty)) + Decimal(str(row2.period_certified_qty))
            total_val = Decimal(str(row1.period_approved_value)) + Decimal(str(row2.period_approved_value))
            assert total_qty == Decimal("68")
            assert total_val == Decimal("81600")
            results.append((branch, total_qty, total_val))
    assert len(results) == 3


def test_t14_override_evidence_and_independent_approval_gates():
    with _f4_runtime() as rt:
        header, item, stage = "BOQ-GATE", "ITEM-GATE", "STG-GATE"
        _seed_location_header(
            rt, header=header, item=item, stage=stage, item_qty="200", rate="1200", standard_qty="80.00"
        )
        _add_pm(
            rt,
            f"PM-{header}-OPEN",
            header,
            measurement_type="Opening Measurement",
            measurement_date="2026-11-01",
            period_cutoff_date="2026-11-01",
            qs_accepted_on=None,
            is_system_opening=1,
            lines=[
                _pm_line("O1", item, stage, "PLOC-001", "30", code="SA-001", retention="0", idx=1),
                _pm_line("O2", item, stage, "PLOC-002", "40", code="SA-002", retention="0", idx=2),
                _pm_line("O3", item, stage, "PLOC-003", "20", code="SA-003", retention="0", idx=3),
            ],
        )
        _open_baseline(rt, header, item, "90", opening_date="2026-11-01")
        _add_pm(
            rt,
            f"PM-{header}-1",
            header,
            measurement_type="Period Measurement",
            measurement_date="2026-12-10",
            period_cutoff_date="2026-12-14",
            qs_accepted_on="2026-12-14 10:00:00",
            lines=[
                _pm_line("P1", item, stage, "PLOC-001", "10", code="SA-001", retention="0", idx=1),
                _pm_line("P2", item, stage, "PLOC-002", "15", code="SA-002", retention="0", idx=2),
                _pm_line("P3", item, stage, "PLOC-003", "-2", code="SA-003", retention="0", idx=3),
            ],
        )
        svc = rt.ipc_service
        rt.frappe.session.user = "qs@test.local"
        ipc = svc.prepare_ipc_calculation(header, "2026-11-02", "2026-12-14", cutoff_date="2026-12-14")
        rt.frappe.session.user = "pm@test.local"
        svc.submit_ipc_for_certification(ipc.name)
        _finance_admin(rt, "IPC Calculation", ipc.name)
        # Excess certification without supporting evidence is rejected.
        with pytest.raises(rt.frappe.ValidationError, match="supporting evidence"):
            svc.record_consultant_certification(
                ipc.name,
                certification_basis="Internal Only",
                item_overrides=[
                    {
                        "boq_item": item,
                        "current_certified_cum_qty": "120",
                        "override_reason_code": "EXCESS",
                        "override_reason": "Excess certification without evidence",
                    }
                ],
            )
        # Missing reason code/narrative rejected for excess too.
        with pytest.raises(rt.frappe.ValidationError, match="reason"):
            svc.record_consultant_certification(
                ipc.name,
                certification_basis="Internal Only",
                item_overrides=[
                    {
                        "boq_item": item,
                        "current_certified_cum_qty": "120",
                        "supporting_evidence": "/private/files/e05.pdf",
                    }
                ],
            )
        # Explicit owner/approved variance requires supporting evidence even with reason.
        with pytest.raises(rt.frappe.ValidationError, match="supporting evidence"):
            svc.record_consultant_certification(
                ipc.name,
                certification_basis="Internal Only",
                item_overrides=[
                    {
                        "boq_item": item,
                        "owner_certified_qty": "112",
                        "approved_qty": "110",
                        "override_reason_code": "CONSULTANT_DISPUTE",
                        "override_reason": "Independent consultant measured variance",
                    }
                ],
            )
        # Valid explicit owner override with reason + evidence succeeds.
        rt.frappe.session.user = "pm@test.local"
        recorded = svc.record_consultant_certification(
            ipc.name,
            certification_basis="Internal Only",
            item_overrides=[
                {
                    "boq_item": item,
                    "owner_certified_qty": "112",
                    "approved_qty": "110",
                    "override_reason_code": "CONSULTANT_DISPUTE",
                    "override_reason": "Independent consultant measured variance",
                    "supporting_evidence": "/private/files/e05.pdf",
                }
            ],
        )
        assert Decimal(str(recorded.items[0].current_certified_cum_qty)) == Decimal("110")
        # Commercial approval requires independent actor (same consultant/pm cannot approve).
        rt.frappe.session.user = "finance@test.local"
        svc.verify_ipc_finance("IPC Calculation", ipc.name)
        rt.frappe.session.user = "pm@test.local"
        with pytest.raises(rt.frappe.PermissionError):
            svc.approve_ipc_commercial(ipc.name)
        rt.frappe.session.user = "comm@test.local"
        approved = svc.approve_ipc_commercial(ipc.name)
        assert approved.status == "Commercial Approved"
        assert approved.items[0].override_approver == "comm@test.local"


def test_t15_e06_weighted_qs_deduction_36400_once_and_missing_vs_zero():
    with _f4_runtime() as rt:
        header, item, stage = "BOQ-E06", "ITEM-E06", "STG-E06"
        units = (
            ("PLOC-101", "SA-101", "Villa 101"),
            ("PLOC-102", "SA-102", "Villa 102"),
            ("PLOC-103", "SA-103", "Villa 103"),
            ("PLOC-104", "SA-104", "Villa 104"),
            ("PLOC-105", "SA-105", "Villa 105"),
        )
        _seed_location_header(
            rt,
            header=header,
            item=item,
            stage=stage,
            item_qty="400",
            rate="1300",
            standard_qty="100.00",
            units=units,
            contract_ref=f"CTR-{header}",
        )
        # explicit 0%, 10%, 20%, 5%; fifth unit has missing note and zero executed.
        _add_pm(
            rt,
            f"PM-{header}-1",
            header,
            measurement_type="Opening Measurement",
            measurement_date="2026-11-01",
            period_cutoff_date="2026-11-01",
            qs_accepted_on=None,
            is_system_opening=1,
            lines=[
                _pm_line("E06-1", item, stage, "PLOC-101", "140", code="SA-101", retention="0", idx=1),
                _pm_line("E06-2", item, stage, "PLOC-102", "120", code="SA-102", retention="15", idx=2),
                _pm_line("E06-3", item, stage, "PLOC-103", "70", code="SA-103", retention="20", idx=3),
                _pm_line("E06-4", item, stage, "PLOC-104", "40", code="SA-104", retention="5", idx=4),
                _pm_line(
                    "E06-5",
                    item,
                    stage,
                    "PLOC-105",
                    "0",
                    code="SA-105",
                    retention=Decimal("0.000000000"),
                    retention_is_explicit=0,
                    idx=5,
                ),
            ],
        )
        _open_baseline(rt, header, item, "0", opening_date="2026-11-01")
        # Latest note at cutoff wins: accepted line before cutoff changes SA-102 15 -> 10,
        # and a late accepted line after cutoff (30%) must not change the cutoff note.
        _add_pm(
            rt,
            f"PM-{header}-NOTE",
            header,
            measurement_type="Period Measurement",
            measurement_date="2026-11-15",
            period_cutoff_date="2026-11-15",
            qs_accepted_on="2026-11-15 10:00:00",
            lines=[
                _pm_line("E06-NOTE", item, stage, "PLOC-102", "0", code="SA-102", retention="10", idx=1),
            ],
        )
        _add_pm(
            rt,
            f"PM-{header}-LATE",
            header,
            measurement_type="Period Measurement",
            measurement_date="2026-12-14",
            period_cutoff_date="2026-12-14",
            qs_accepted_on="2026-12-15 10:00:00",
            lines=[
                _pm_line("E06-LATE", item, stage, "PLOC-102", "0", code="SA-102", retention="30", idx=1),
            ],
        )
        svc = rt.ipc_service
        rt.frappe.session.user = "qs@test.local"
        ipc = svc.prepare_ipc_calculation(header, "2026-11-02", "2026-12-14", cutoff_date="2026-12-14")
        row = ipc.items[0]
        assert Decimal(str(row.accepted_measured_cum_qty)) == Decimal("370")
        assert Decimal(str(row.gross_certified_value)) == Decimal("481000")
        assert Decimal(str(row.progress_retention_pct)) == Decimal("7.567567567567567567567567568")
        assert Decimal(str(row.deduction_value)) == Decimal("36400")
        assert Decimal(str(row.net_value_after_deduction)) == Decimal("444600")
        # No second/reused-retention deduction or formal retention pool double count.
        assert Decimal(str(row.deduction_value)) == Decimal("36400.00")
        snaps = {snap.project_location: snap for snap in ipc.measurement_snapshots}
        assert snaps["PLOC-101"].retention_is_explicit == 1
        assert Decimal(str(snaps["PLOC-101"].percent_retention)) == Decimal("0")
        assert snaps["PLOC-105"].retention_is_explicit == 0
        assert Decimal(str(snaps["PLOC-105"].percent_retention)) == Decimal("0")
        assert Decimal(str(snaps["PLOC-102"].percent_retention)) == Decimal("10")
        approved = _approve_standalone(rt, ipc)
        assert Decimal(str(approved.approved_net_payable)) == Decimal("444600")
        assert Decimal(str(approved.items[0].deduction_value)) == Decimal("36400")


def test_t16_conditional_hashes_finance_invalidation_and_legacy_byte_identical():
    with _f4_runtime() as rt:
        header, item, stage = "BOQ-HASH", "ITEM-HASH", "STG-HASH"
        _e04_fixture(rt, header=header, item=item, stage=stage)
        svc = rt.ipc_service
        rt.frappe.session.user = "qs@test.local"
        ipc = svc.prepare_ipc_calculation(header, "2026-11-02", "2026-12-14", cutoff_date="2026-12-14")
        rt.frappe.session.user = "pm@test.local"
        svc.submit_ipc_for_certification(ipc.name)
        _finance_admin(rt, "IPC Calculation", ipc.name)
        rt.frappe.session.user = "finance@test.local"
        verified = svc.verify_ipc_finance("IPC Calculation", ipc.name)
        hash_before = verified.finance_verification_hash
        assert hash_before
        # Unchanged payload preserves Finance verification.
        doc = rt.frappe.get_doc("IPC Calculation", ipc.name)
        assert svc._compute_finance_verification_hash(doc) == hash_before
        svc.assert_ipc_finance_verified(doc)
        # Changing a location snapshot field invalidates Finance verification.
        snapshot_row = rt.env.tables["IPC Calculation"][ipc.name]["measurement_snapshots"][0]
        original_title = snapshot_row["location_title_snapshot"]
        snapshot_row["location_title_snapshot"] = "Tampered Villa Label"
        doc = rt.frappe.get_doc("IPC Calculation", ipc.name)
        with pytest.raises(rt.frappe.ValidationError, match="out of date"):
            svc.assert_ipc_finance_verified(doc)
        snapshot_row["location_title_snapshot"] = original_title
        doc = rt.frappe.get_doc("IPC Calculation", ipc.name)
        svc.assert_ipc_finance_verified(doc)
        approved = _approve_standalone(rt, ipc)
        approved_hash = approved.approved_snapshot_sha256
        # Approved hash binds unit snapshot content and reverify fails on changed content.
        approved_doc = rt.frappe.get_doc("IPC Calculation", ipc.name)
        assert svc._verify_approved_snapshot_hash(approved_doc, is_contract_cert=False)
        snapshot_row = rt.env.tables["IPC Calculation"][ipc.name]["measurement_snapshots"][0]
        original_cum = snapshot_row["cum_accepted_qty"]
        snapshot_row["cum_accepted_qty"] = "99"
        changed_doc = rt.frappe.get_doc("IPC Calculation", ipc.name)
        assert svc._verify_approved_snapshot_hash(changed_doc, is_contract_cert=False) is None
        snapshot_row["cum_accepted_qty"] = original_cum
        assert (
            svc._verify_approved_snapshot_hash(
                rt.frappe.get_doc("IPC Calculation", ipc.name), is_contract_cert=False
            )
            == approved_hash
        )
        # Legacy units (no project_location snapshot rows) remain byte-identical with the
        # pre-F4 payload formula, which did not include measurement_snapshots at all.
        legacy_doc = rt.frappe.get_doc("IPC Calculation", ipc.name)
        legacy_doc.measurement_snapshots = []
        legacy_doc.closing_balances_snapshotted = 0
        legacy_doc.closing_advance_balance_snapshot = "0"
        legacy_doc.closing_initial_retention_balance_snapshot = "0"
        legacy_doc.closing_final_retention_balance_snapshot = "0"
        legacy_doc.certification_basis = None
        legacy_doc.finance_verification_hash = None
        legacy_hash = svc._compute_approved_snapshot_hash(legacy_doc)
        payload = {
            "name": legacy_doc.name,
            "boq_header": legacy_doc.boq_header,
            "ipc_number": legacy_doc.ipc_number,
            "sequence_no": int(legacy_doc.sequence_no or 0),
            "is_opening_baseline": int(legacy_doc.is_opening_baseline or 0),
            "cutoff_date": str(legacy_doc.cutoff_date or ""),
            "source_response_hash": legacy_doc.source_response_hash or "",
            "evidence_manifest_hash": legacy_doc.evidence_manifest_hash or "",
            "owner_ipc_document_hash": legacy_doc.owner_ipc_document_hash or "",
            "approved_net_payable": svc.dec_str(svc.to_decimal(legacy_doc.approved_net_payable)),
            "items": [
                {
                    "boq_item": r.boq_item,
                    "current_certified_cum_qty": svc.dec_str(svc.to_decimal(r.current_certified_cum_qty)),
                    "approved_value": svc.dec_str(svc.to_decimal(r.approved_value)),
                    "progress_retention_pct": svc.dec_str(svc.to_decimal(r.progress_retention_pct)),
                    "deduction_value": svc.dec_str(svc.to_decimal(r.deduction_value)),
                    "net_value_after_deduction": svc.dec_str(svc.to_decimal(r.net_value_after_deduction)),
                }
                for r in (legacy_doc.items or ())
            ],
            "financial_summary": [
                {
                    "component_type": r.component_type,
                    "approved_amount": svc.dec_str(svc.to_decimal(r.approved_amount)),
                    "cumulative_current_amount": svc.dec_str(svc.to_decimal(r.cumulative_current_amount)),
                }
                for r in (legacy_doc.financial_summary or ())
            ],
        }
        assert legacy_hash == svc.compute_canonical_sha256(payload)


def test_t19_historical_changes_preserve_approved_bytes_hashes_and_cutoff_evidence():
    with _f4_runtime() as rt:
        header, item, stage = "BOQ-T19", "ITEM-T19", "STG-T19"
        _e04_fixture(rt, header=header, item=item, stage=stage)
        svc = rt.ipc_service
        rt.frappe.session.user = "qs@test.local"
        ipc = svc.prepare_ipc_calculation(header, "2026-11-02", "2026-12-14", cutoff_date="2026-12-14")
        approved = _approve_standalone(rt, ipc)
        snapshot_bytes = json.dumps(
            [dict(row) for row in rt.env.tables["IPC Calculation"][ipc.name]["measurement_snapshots"]],
            sort_keys=True,
            default=str,
        )
        approved_hash = approved.approved_snapshot_sha256
        finance_hash = rt.env.tables["IPC Calculation"][ipc.name]["finance_verification_hash"]
        labels_before = {
            row["project_location"]: (
                row["location_code_snapshot"],
                row["location_title_snapshot"],
                row["location_villa_no_snapshot"],
            )
            for row in rt.env.tables["IPC Calculation"][ipc.name]["measurement_snapshots"]
            if row.get("project_location")
        }
        # 1. Rename labels after approval (with audit row) -> frozen approved bytes unchanged.
        env = rt.env
        env.tables["Project Location Audit"]["AUD-1"] = {
            "name": "AUD-1",
            "project": "PROJ-NM",
            "project_location": "PLOC-001",
            "action": "Label Updated",
            "fieldname": "title_en",
            "old_value": "Villa 1",
            "new_value": "Renamed Villa 1",
            "changed_on": "2026-12-16 10:00:00",
            "creation": "2026-12-16 10:00:00",
        }
        env.tables["Project Location Audit"]["AUD-2"] = {
            "name": "AUD-2",
            "project": "PROJ-NM",
            "project_location": "PLOC-001",
            "action": "Label Updated",
            "fieldname": "actual_villa_no",
            "old_value": "SA-001",
            "new_value": "SA-999",
            "changed_on": "2026-12-16 10:01:00",
            "creation": "2026-12-16 10:01:00",
        }
        env.tables["Project Location"]["PLOC-001"]["title_en"] = "Renamed Villa 1"
        env.tables["Project Location"]["PLOC-001"]["actual_villa_no"] = "SA-999"
        # 2. Stage/EBS node move and 3. rate revision effective after cutoff.
        env.tables["BOQ Item"]["ITEM-T19"]["planned_execution_node"] = "EBS-NEW"
        env.insert_raw(
            "BOQ Quantity Revision",
            {
                "name": "REV-T19-RATE",
                "boq_header": header,
                "boq_item": item,
                "revision_type": "Rate Revision",
                "revision_date": "2026-12-20",
                "effective_date": "2026-12-20",
                "status": "Approved",
                "approved_on": "2026-12-20 08:00:00",
                "scope_status": "Scope Approved",
                "revised_qty": "120",
                "contract_unit_price": "1200",
                "revised_unit_price": "1500",
            },
        )
        # 4. Late acceptance/reversal after cutoff must not change historical cutoff evidence.
        _add_pm(
            rt,
            "PM-T19-LATE",
            header,
            measurement_type="Period Measurement",
            measurement_date="2026-12-14",
            period_cutoff_date="2026-12-14",
            qs_accepted_on="2026-12-16 10:00:00",
            lines=[_pm_line("L-T19-LATE", item, stage, "PLOC-002", "5", code="SA-002", retention="0")],
        )
        _add_pm(
            rt,
            "PM-T19-REV",
            header,
            measurement_type="Dated Adjustment / Correction",
            measurement_date="2026-12-17",
            period_cutoff_date="2026-12-17",
            qs_accepted_on="2026-12-17 10:00:00",
            lines=[_pm_line("L-T19-REV", item, stage, "PLOC-003", "-1", code="SA-003", retention="0")],
        )
        # Approved bytes and hashes remain exactly intact.
        after_row = rt.env.tables["IPC Calculation"][ipc.name]
        assert json.dumps(after_row["measurement_snapshots"], sort_keys=True, default=str) == snapshot_bytes
        assert after_row["approved_snapshot_sha256"] == approved_hash
        assert after_row["finance_verification_hash"] == finance_hash
        current_doc = rt.frappe.get_doc("IPC Calculation", ipc.name)
        assert svc._verify_approved_snapshot_hash(current_doc, is_contract_cert=False) == approved_hash
        svc.assert_ipc_finance_verified(current_doc)
        # Re-running approval is idempotent and returns the unchanged hash.
        rt.frappe.session.user = "comm@test.local"
        assert svc.approve_ipc_commercial(ipc.name).approved_snapshot_sha256 == approved_hash
        # Re-reading the original cutoff still freezes the old labels and effective plan/rate
        # while exposing the late activity separately.
        rt.frappe.session.user = "qs@test.local"
        handoff_mod = sys.modules["construction.services.ipc_handoff"]
        handoff = handoff_mod.get_ipc_handoff_snapshot(header, "2026-12-14")
        node = next(
            n for n in handoff["items"][0]["evidence_nodes"] if n.get("project_location") == "PLOC-001"
        )
        assert (
            node["location_code_snapshot"],
            node["location_title_snapshot"],
            node["location_villa_no_snapshot"],
        ) == labels_before["PLOC-001"]
        assert Decimal(handoff["items"][0]["cum_accepted_measured_qty"]) == Decimal("113")
        assert handoff["late_activity"]
        assert any(entry["progress_measurement"] == "PM-T19-LATE" for entry in handoff["late_activity"])
        assert "L-T19-LATE" not in handoff["included_pm_line_ids"]
        assert "L-T19-REV" not in handoff["included_pm_line_ids"]


def test_t17_combined_sa_ta_tb_single_invoice_trace_and_no_villa_cash():
    with _f4_runtime() as rt:
        env = rt.env
        headers = ["BOQ-SA-C", "BOQ-TA-C", "BOQ-TB-C"]
        items = {}
        for idx, hdr in enumerate(headers, start=1):
            item = f"ITEM-{hdr}"
            stage = f"STG-{hdr}"
            items[hdr] = (item, stage)
            _seed_location_header(
                rt,
                header=hdr,
                item=item,
                stage=stage,
                item_qty="100",
                rate="1000",
                standard_qty="20.00",
                units=(
                    (f"PLOC-{hdr}-1", f"{hdr}-001", f"Villa {hdr}-1"),
                    (f"PLOC-{hdr}-2", f"{hdr}-002", f"Villa {hdr}-2"),
                ),
                contract_ref="CTR-COMBINED",
            )
            # Opening baseline member item 10 and period movement 10 (5 per unit)
            _add_pm(
                rt,
                f"PM-{hdr}-OPEN",
                hdr,
                measurement_type="Opening Measurement",
                measurement_date="2026-11-01",
                period_cutoff_date="2026-11-01",
                qs_accepted_on=None,
                is_system_opening=1,
                lines=[
                    _pm_line(
                        f"{hdr}-O1",
                        item,
                        stage,
                        f"PLOC-{hdr}-1",
                        "10",
                        code=f"{hdr}-001",
                        retention="0",
                        idx=1,
                    ),
                ],
            )
            _add_pm(
                rt,
                f"PM-{hdr}-1",
                hdr,
                measurement_type="Period Measurement",
                measurement_date="2026-12-10",
                period_cutoff_date="2026-12-14",
                qs_accepted_on="2026-12-14 10:00:00",
                lines=[
                    _pm_line(
                        f"{hdr}-P1",
                        item,
                        stage,
                        f"PLOC-{hdr}-1",
                        "5",
                        code=f"{hdr}-001",
                        retention="0",
                        idx=1,
                    ),
                    _pm_line(
                        f"{hdr}-P2",
                        item,
                        stage,
                        f"PLOC-{hdr}-2",
                        "5",
                        code=f"PLOC-{hdr}-2",
                        retention="0",
                        idx=2,
                    ),
                ],
            )
            # fix second line code to frozen unit code
            env.tables["Progress Measurement"][f"PM-{hdr}-1"]["lines"][1]["location_ref"] = f"{hdr}-002"
        # shared advance/retention policies across contract
        env.insert_raw(
            "Advance Recovery Policy",
            {
                "name": "ADV-COMB",
                "project": "PROJ-NM",
                "boq_header": headers[0],
                "commercial_profile": f"PROF-{headers[0]}",
                "contract_reference": "CTR-COMBINED",
                "original_advance_amount": "0",
                "opening_recovered_amount": "0",
                "remaining_advance_balance": "0",
                "recovery_percentage": "0",
            },
        )
        env.insert_raw(
            "Retention Policy",
            {
                "name": "RET-INIT-COMB",
                "project": "PROJ-NM",
                "boq_header": headers[0],
                "commercial_profile": f"PROF-{headers[0]}",
                "contract_reference": "CTR-COMBINED",
                "retention_type": "Initial Retention",
                "percentage": "0",
                "cumulative_balance": "0",
            },
        )
        env.insert_raw(
            "Retention Policy",
            {
                "name": "RET-FINAL-COMB",
                "project": "PROJ-NM",
                "boq_header": headers[0],
                "commercial_profile": f"PROF-{headers[0]}",
                "contract_reference": "CTR-COMBINED",
                "retention_type": "Final Retention",
                "percentage": "0",
                "cumulative_balance": "0",
            },
        )
        for hdr in headers:
            prof = env.tables["Contract Commercial Profile"][f"PROF-{hdr}"]
            prof["advance_recovery_policy_reference"] = "ADV-COMB"
            prof["initial_retention_policy_reference"] = "RET-INIT-COMB"
            prof["final_retention_policy_reference"] = "RET-FINAL-COMB"
        svc = rt.ipc_service
        rt.frappe.session.user = "qs@test.local"
        ipcc0 = svc.create_contract_opening_certificate(
            headers,
            "2026-11-01",
            lead_boq_header=headers[0],
            contract_reference="CTR-COMBINED",
            items_payload_by_header={
                hdr: [{"boq_item": items[hdr][0], "current_certified_cum_qty": "10"}] for hdr in headers
            },
        )
        env.add_private_pdf("IPC Contract Certificate", ipcc0.name, "open-ct.pdf", b"%PDF-1.4\nopen")
        rt.frappe.session.user = "finance@test.local"
        svc.verify_contract_certificate_finance(ipcc0.name)
        rt.frappe.session.user = "comm@test.local"
        svc.lock_contract_opening_certificate(ipcc0.name)
        rt.frappe.session.user = "qs@test.local"
        ipcc = svc.prepare_contract_certificate(
            headers,
            "2026-11-02",
            "2026-12-14",
            cutoff_date="2026-12-14",
            lead_boq_header=headers[0],
            contract_reference="CTR-COMBINED",
        )
        assert len(ipcc.members) == 3
        # All 3 member IPCs carry frozen unit evidence; no member accepted total differs.
        for m in ipcc.members:
            mdoc = rt.frappe.get_doc("IPC Calculation", m.ipc_calculation)
            assert len([s for s in mdoc.measurement_snapshots if s.project_location]) == 2
        pdf = env.add_private_pdf("IPC Contract Certificate", ipcc.name, "ct.pdf", b"%PDF-1.4\nct")
        # Consolidated member dual-reader disagreement blocks submission and revalidation.
        env.f4_legacy_reader_override = _drifted_legacy_reader
        with pytest.raises(rt.frappe.ValidationError, match="cutoff reader mismatch"):
            svc.submit_contract_certificate(ipcc.name)
        assert env.tables["IPC Contract Certificate"][ipcc.name]["status"] == "Draft"
        env.f4_legacy_reader_override = None
        svc.submit_contract_certificate(ipcc.name)
        _finance_admin(rt, "IPC Contract Certificate", ipcc.name)
        rt.frappe.session.user = "pm@test.local"
        env.f4_legacy_reader_override = _drifted_legacy_reader
        with pytest.raises(rt.frappe.ValidationError, match="cutoff reader mismatch"):
            svc.record_contract_consultant_certification(
                ipcc.name,
                certification_basis="External Signed Document",
                owner_ipc_reference="OWN-COMB",
                owner_ipc_document=pdf["file_url"],
                consultant_certified_date="2026-12-15",
            )
        env.f4_legacy_reader_override = None
        svc.record_contract_consultant_certification(
            ipcc.name,
            certification_basis="External Signed Document",
            owner_ipc_reference="OWN-COMB",
            owner_ipc_document=pdf["file_url"],
            consultant_certified_date="2026-12-15",
        )
        rt.frappe.session.user = "finance@test.local"
        svc.verify_ipc_finance("IPC Contract Certificate", ipcc.name)
        rt.frappe.session.user = "comm@test.local"
        ipcc = svc.approve_contract_certificate_commercial(ipcc.name)
        assert ipcc.status == "Commercial Approved"
        # Make one invoice only for combined certificate.
        rt.frappe.session.user = "finance@test.local"
        settlement_mod = slice2c._load_pure_module(
            "construction.services.ipc_settlement", "construction/services/ipc_settlement.py"
        )
        from tests_offline.test_ipc_slice_3a_settlement_offline import (
            _make_ipc_si,
            _seed_settlement_accounts,
        )

        _seed_settlement_accounts(rt)
        si = _make_ipc_si(rt, ipcc)
        cert_after = rt.frappe.get_doc("IPC Contract Certificate", ipcc.name)
        assert cert_after.invoicing_status == "Invoiced"
        assert cert_after.linked_sales_invoice == si.name
        assert cert_after.active_invoice_lock == si.name
        for m in cert_after.members:
            mdoc = rt.frappe.get_doc("IPC Calculation", m.ipc_calculation)
            assert mdoc.linked_sales_invoice == si.name
            assert not mdoc.active_invoice_lock
        # A second active invoice for the combined certificate is refused (no double billing).
        with pytest.raises(rt.frappe.ValidationError, match=r"DEC-01|invalid invoicing status"):
            _make_ipc_si(rt, ipcc, name="SI-COMBINED-2")
        # Member IPC cannot be invoiced standalone.
        first_member = cert_after.members[0]
        member_doc = rt.frappe.get_doc("IPC Calculation", first_member.ipc_calculation)
        with pytest.raises(rt.frappe.ValidationError, match="Contract Certificate"):
            _make_ipc_si(rt, member_doc, name="SI-MEMBER-ONLY")
        # Trace invoice/certificate -> member header -> frozen villa evidence, no cash per villa.
        trace = svc.trace_ipc_evidence("Sales Invoice", si.name)
        assert trace["invoices"][0]["name"] == si.name
        assert len(trace["certificates"]) == 1
        cert_trace = trace["certificates"][0]
        assert len(cert_trace["members"]) == 3
        by_header = {m["boq_header"]: m for m in cert_trace["members"]}
        for hdr in headers:
            units = by_header[hdr]["items"][0]["unit_evidence"]
            assert {u["project_location"] for u in units} == {f"PLOC-{hdr}-1", f"PLOC-{hdr}-2"}
            for unit in units:
                assert "cash" not in json.dumps(unit).lower()
                assert "payment" not in json.dumps(unit).lower()
        assert "no villa cash allocation" in trace["cash_attribution"].lower()


def test_t18_e07_receipts_retention_and_payment_denials():
    with _f4_runtime() as rt:
        header, item, stage = "BOQ-E07", "ITEM-E07", "STG-E07"
        env = rt.env
        _seed_location_header(
            rt,
            header=header,
            item=item,
            stage=stage,
            item_qty="150",
            rate="1200",
            standard_qty="50.00",
            contract_ref=f"CTR-{header}",
            deduction_mode="weighted",
        )
        # prior certified 90, period movement +23 = 113 gross 27,600; retention 5% = 1,380.
        env.insert_raw(
            "Retention Policy",
            {
                "name": "RET-INIT-E07",
                "project": "PROJ-NM",
                "boq_header": header,
                "commercial_profile": f"PROF-{header}",
                "retention_type": "Initial Retention",
                "percentage": "5",
                "cumulative_balance": "0",
            },
        )
        env.tables["Contract Commercial Profile"][f"PROF-{header}"]["initial_retention_policy_reference"] = (
            "RET-INIT-E07"
        )
        _add_pm(
            rt,
            "PM-E07-OPEN",
            header,
            measurement_type="Opening Measurement",
            measurement_date="2026-11-01",
            period_cutoff_date="2026-11-01",
            qs_accepted_on=None,
            is_system_opening=1,
            lines=[
                _pm_line("E07-O1", item, stage, "PLOC-001", "30", code="SA-001", retention="0", idx=1),
                _pm_line("E07-O2", item, stage, "PLOC-002", "40", code="SA-002", retention="0", idx=2),
                _pm_line("E07-O3", item, stage, "PLOC-003", "20", code="SA-003", retention="0", idx=3),
            ],
        )
        _open_baseline(rt, header, item, "90", opening_date="2026-11-01")
        _add_pm(
            rt,
            "PM-E07-1",
            header,
            measurement_type="Period Measurement",
            measurement_date="2026-12-10",
            period_cutoff_date="2026-12-14",
            qs_accepted_on="2026-12-14 10:00:00",
            lines=[
                _pm_line("E07-P1", item, stage, "PLOC-001", "10", code="SA-001", retention="0", idx=1),
                _pm_line("E07-P2", item, stage, "PLOC-002", "15", code="SA-002", retention="0", idx=2),
                _pm_line("E07-P3", item, stage, "PLOC-003", "-2", code="SA-003", retention="0", idx=3),
            ],
        )
        svc = rt.ipc_service
        rt.frappe.session.user = "qs@test.local"
        ipc = svc.prepare_ipc_calculation(header, "2026-11-02", "2026-12-14", cutoff_date="2026-12-14")
        assert Decimal(str(ipc.items[0].period_approved_value)) == Decimal("27600")
        approved = _approve_standalone(
            rt,
            ipc,
            summary_overrides=[
                {
                    "component_type": "Initial Retention",
                    "owner_certified_amount": "1380.00",
                    "approved_amount": "1380.00",
                }
            ],
        )
        assert Decimal(str(approved.approved_net_payable)) == Decimal("26220")
        # invoice + mapped retention settlement path
        rt.frappe.session.user = "finance@test.local"
        settlement = slice2c._load_pure_module(
            "construction.services.ipc_settlement", "construction/services/ipc_settlement.py"
        )
        from tests_offline.test_ipc_slice_3a_settlement_offline import (
            _ded,
            _make_ipc_si,
            _pe,
            _seed_settlement_accounts,
        )

        account_map, _profile = _seed_settlement_accounts(rt)
        si = _make_ipc_si(rt, approved)
        assert Decimal(str(si.grand_total)) == Decimal("27600")
        # Prior-date payment rejected: approval time is 2026-04-01-ish, use earlier date.
        approval_date = str(approved.commercial_approval_time)[:10]
        prior_date = "2026-03-01" if approval_date > "2026-03-01" else "2000-01-01"
        prior_pe = _pe(
            name="PE-E07-EARLY",
            references=[(si.name, "11380")],
            deductions=[_ded("1380", "Initial Retention", account_map["Initial Retention"])],
            posting_date=prior_date,
        )
        with pytest.raises(rt.frappe.ValidationError, match="precedes final Commercial Approval"):
            settlement.validate_payment_entry(prior_pe)
        # First receipt: 10,000 cash + 1,380 booked retention = allocated 11,380; AR 16,220.
        first = _pe(
            name="PE-E07-1",
            references=[(si.name, "11380")],
            deductions=[_ded("1380", "Initial Retention", account_map["Initial Retention"])],
            posting_date=approval_date,
        )
        settlement.validate_payment_entry(first)
        # Simulate native posted first receipt and invoice outstanding update.
        env.insert_raw(
            "Payment Entry",
            {
                "name": "PE-E07-1",
                "docstatus": 1,
                "posting_date": approval_date,
                "company": "NM Contracting",
                "party_type": "Customer",
                "party": "NUCA Client",
                "project": "PROJ-NM",
                "paid_amount": "10000",
                "paid_from_account_currency": "EGP",
                "references": [
                    {
                        "name": "PE-E07-1-REF",
                        "reference_doctype": "Sales Invoice",
                        "reference_name": si.name,
                        "allocated_amount": "11380",
                    }
                ],
                "deductions": [
                    {
                        "name": "PE-E07-1-DED",
                        "is_exchange_gain_loss": 0,
                        "amount": "1380",
                        "account": account_map["Initial Retention"],
                        "description": "IPC-COMPONENT::Initial Retention",
                    }
                ],
            },
        )
        env.insert_raw(
            "Payment Ledger Entry",
            {
                "name": "PLE-E07-1",
                "company": "NM Contracting",
                "voucher_type": "Payment Entry",
                "voucher_no": "PE-E07-1",
                "voucher_detail_no": "PE-E07-1-REF",
                "against_voucher_type": "Sales Invoice",
                "against_voucher_no": si.name,
                "posting_date": approval_date,
                "amount": "-11380",
                "amount_in_account_currency": "-11380",
                "delinked": 0,
            },
        )
        env.tables["Sales Invoice"][si.name]["outstanding_amount"] = "16220"
        # Over-allocation and over-payment denials.
        over = _pe(
            name="PE-E07-OVER",
            references=[(si.name, "16221")],
            deductions=[],
            posting_date=approval_date,
        )
        with pytest.raises(rt.frappe.ValidationError, match="exceeds invoice outstanding"):
            settlement.validate_payment_entry(over)
        over_cash = _pe(
            name="PE-E07-OVER-CASH",
            references=[(si.name, "17000")],
            deductions=[],
            posting_date=approval_date,
        )
        env.tables["Sales Invoice"][si.name]["outstanding_amount"] = "20000"
        with pytest.raises(
            rt.frappe.ValidationError, match=r"Cumulative settlement exceeds|Cumulative cash settlement"
        ):
            settlement.validate_payment_entry(over_cash)
        env.tables["Sales Invoice"][si.name]["outstanding_amount"] = "16220"
        # Final receipt clears remaining 16,220 -> 0 outstanding.
        final = _pe(
            name="PE-E07-2",
            references=[(si.name, "16220")],
            deductions=[],
            posting_date=approval_date,
        )
        settlement.validate_payment_entry(final)
        # Final settlement cannot exceed the approved net payable even with higher outstanding.
        env.tables["Sales Invoice"][si.name]["outstanding_amount"] = "20000"
        with pytest.raises(
            rt.frappe.ValidationError, match=r"Cumulative settlement exceeds|Cumulative cash settlement"
        ):
            settlement.validate_payment_entry(
                _pe(
                    name="PE-E07-OVER-NET",
                    references=[(si.name, "17000")],
                    deductions=[],
                    posting_date=approval_date,
                )
            )
        # Approved certificate trace contains no per-villa cash keys.
        trace = svc.trace_ipc_evidence("IPC Calculation", approved.name)
        for item in trace["certificates"][0]["members"][0]["items"]:
            for unit in item["unit_evidence"]:
                assert "cash" not in json.dumps(unit).lower()
        # Voucher -> invoice -> certificate -> BOQ item -> villa evidence trace.
        voucher_trace = svc.trace_ipc_evidence("Payment Entry", "PE-E07-1")
        assert voucher_trace["voucher"]["name"] == "PE-E07-1"
        assert voucher_trace["invoices"][0]["name"] == si.name
        assert voucher_trace["certificates"][0]["members"][0]["items"][0]["unit_evidence"]
        assert "no villa cash allocation" in voucher_trace["cash_attribution"].lower()


def test_t12_readers_align_on_late_correction_openings_evidence_only_and_exceptions():
    with fd21m._runtime_context() as rt:
        env = rt.env
        fd21m._seed_e04(env, rt)
        env.tables["BOQ Item"]["ITEM-LINE"]["quantity"] = 120
        env.tables["BOQ Item"]["ITEM-LINE"]["original_qty"] = 120
        env.tables["BOQ Item"]["ITEM-LINE"]["current_revised_qty"] = 120
        env.tables["BOQ Item"]["ITEM-LINE"]["contract_unit_price"] = 1200
        env.tables["BOQ Item Stage"]["STG-LINE"]["planned_qty"] = 120
        env.tables["BOQ Item Stage"]["STG-LINE"]["boq_header"] = "SA"
        # direct Evidence Only item
        env.add_item("ITEM-EV", header="SA", unit="m", quantity="50", has_stages=0)
        env.add_policy(
            "LMP-EV",
            "SA",
            "ITEM-EV",
            None,
            "Evidence Only",
            version=1,
            status="Active",
            effective_date="2026-10-01",
        )
        # prior superseded policy + active v1 for the staged item
        env.add_policy(
            "LMP-00001-OLD",
            "SA",
            "ITEM-LINE",
            "STG-LINE",
            "Location Based",
            version=1,
            status="Superseded",
            effective_date="2026-09-01",
        )
        env.tables["Location Measurement Policy"]["LMP-00001"]["effective_date"] = "2026-10-01"
        env.tables["Location Measurement Policy"]["LMP-00001"]["policy_version"] = 2
        env.tables["Location Plan Standard"]["LPS-E04"] = {
            "name": "LPS-E04",
            "project": "PRJ-1",
            "boq_header": "SA",
            "boq_item": "ITEM-LINE",
            "boq_item_stage": "STG-LINE",
            "standard_qty_per_unit": "40.00",
            "roster_mode": "All Active Units",
            "effective_date": "2026-10-01",
            "revision_no": 1,
            "status": "Approved",
        }
        for idx, loc in enumerate(("PLOC-001", "PLOC-002", "PLOC-003"), start=1):
            env.tables["Location Plan Standard Unit"][f"LPSU-E04-{idx}"] = {
                "name": f"LPSU-E04-{idx}",
                "parent": "LPS-E04",
                "project_location": loc,
                "included": 1,
            }
            env.tables["Project Location"][loc]["boq_header"] = "SA"
            env.tables["Project Location"][loc]["actual_villa_no"] = f"SA-00{idx}"
        env.tables["Location Unit Exception"]["LUE-E04"] = {
            "name": "LUE-E04",
            "project": "PRJ-1",
            "boq_header": "SA",
            "boq_item": "ITEM-LINE",
            "boq_item_stage": "STG-LINE",
            "exception_type": "Contractual Scope Change",
            "effective_date": "2026-10-02",
            "status": "Applied",
        }
        env.tables["Location Unit Exception Line"]["LUE-E04-L1"] = {
            "name": "LUE-E04-L1",
            "parent": "LUE-E04",
            "project_location": "PLOC-001",
            "delta_qty": "5.00",
        }
        # unit openings (genuine system openings before cutoff)
        for idx, (loc, qty) in enumerate(
            (("PLOC-001", "30.00"), ("PLOC-002", "40.00"), ("PLOC-003", "20.00")), start=1
        ):
            env.add_opening_line(
                f"PM-OPEN-{idx}", "ITEM-LINE", "STG-LINE", loc, qty, measurement_date="2026-11-01"
            )
            env.tables["Progress Measurement"][f"PM-OPEN-{idx}"]["is_system_opening"] = 1
            env.tables["Progress Measurement"][f"PM-OPEN-{idx}"]["qs_accepted_on"] = None
            env.tables["Progress Measurement"][f"PM-OPEN-{idx}"]["imported_on"] = None
            env.tables["Progress Measurement Line"][
                next(
                    k
                    for k, row in env.tables["Progress Measurement Line"].items()
                    if row.get("parent") == f"PM-OPEN-{idx}"
                )
            ]["measurement_policy_version"] = 2
        # period accepted 113 total then a linked dated correction -3 and late +5
        env.tables["Progress Measurement"]["PM-PERIOD"] = {
            "name": "PM-PERIOD",
            "project": "PRJ-1",
            "boq_header": "SA",
            "measurement_type": "Period Measurement",
            "measurement_date": "2026-12-10",
            "period_cutoff_date": "2026-12-14",
            "status": "Accepted",
            "is_system_opening": 0,
            "qs_accepted_on": "2026-12-14 09:00:00",
            "creation": "2026-12-14 09:00:00",
        }
        for idx, (loc, delta, code) in enumerate(
            (
                ("PLOC-001", "10.00", "SA-001"),
                ("PLOC-002", "15.00", "SA-002"),
                ("PLOC-003", "-2.00", "SA-003"),
            ),
            start=1,
        ):
            env.tables["Progress Measurement Line"][f"PML-P-{idx}"] = {
                "name": f"PML-P-{idx}",
                "parent": "PM-PERIOD",
                "parenttype": "Progress Measurement",
                "idx": idx,
                "boq_item": "ITEM-LINE",
                "boq_item_stage": "STG-LINE",
                "project_location": loc,
                "location_ref": code,
                "period_qty_delta": float(delta),
                "measurement_policy_version": 2,
                "basis_qty_snapshot": 0.0,
                "entered_value_raw": delta,
                "entry_mode": "Cumulative",
                "is_explicit_zero": 0,
                "percent_retention": "0",
                "reference_rate": None,
                "reference_rate_is_explicit": 0,
            }
        env.tables["Progress Measurement"]["PM-CORR"] = {
            "name": "PM-CORR",
            "project": "PRJ-1",
            "boq_header": "SA",
            "measurement_type": "Dated Adjustment / Correction",
            "measurement_date": "2026-12-13",
            "period_cutoff_date": "2026-12-14",
            "status": "Accepted",
            "is_system_opening": 0,
            "qs_accepted_on": "2026-12-14 11:00:00",
            "creation": "2026-12-14 11:00:00",
        }
        env.tables["Progress Measurement Line"]["PML-CORR-1"] = {
            "name": "PML-CORR-1",
            "parent": "PM-CORR",
            "parenttype": "Progress Measurement",
            "idx": 1,
            "boq_item": "ITEM-LINE",
            "boq_item_stage": "STG-LINE",
            "project_location": "PLOC-002",
            "location_ref": "SA-002",
            "period_qty_delta": -3.0,
            "measurement_policy_version": 2,
            "basis_qty_snapshot": 0.0,
            "entered_value_raw": "-3.00",
            "entry_mode": "Incremental",
            "is_explicit_zero": 0,
            "percent_retention": "0",
            "reference_rate": None,
            "reference_rate_is_explicit": 0,
        }
        env.tables["Progress Measurement"]["PM-LATE"] = {
            "name": "PM-LATE",
            "project": "PRJ-1",
            "boq_header": "SA",
            "measurement_type": "Period Measurement",
            "measurement_date": "2026-12-14",
            "period_cutoff_date": "2026-12-14",
            "status": "Accepted",
            "is_system_opening": 0,
            "qs_accepted_on": "2026-12-15 10:00:00",
            "creation": "2026-12-15 10:00:00",
        }
        env.tables["Progress Measurement Line"]["PML-LATE-1"] = {
            "name": "PML-LATE-1",
            "parent": "PM-LATE",
            "parenttype": "Progress Measurement",
            "idx": 1,
            "boq_item": "ITEM-LINE",
            "boq_item_stage": "STG-LINE",
            "project_location": "PLOC-001",
            "location_ref": "SA-001",
            "period_qty_delta": 5.0,
            "measurement_policy_version": 2,
            "basis_qty_snapshot": 0.0,
            "entered_value_raw": "5.00",
            "entry_mode": "Incremental",
            "is_explicit_zero": 0,
            "percent_retention": "0",
            "reference_rate": None,
            "reference_rate_is_explicit": 0,
        }
        # Evidence Only accepted reference row (zero financial contribution).
        env.tables["Progress Measurement"]["PM-EV"] = {
            "name": "PM-EV",
            "project": "PRJ-1",
            "boq_header": "SA",
            "measurement_type": "Period Measurement",
            "measurement_date": "2026-12-10",
            "period_cutoff_date": "2026-12-14",
            "status": "Accepted",
            "is_system_opening": 0,
            "qs_accepted_on": "2026-12-14 09:00:00",
            "creation": "2026-12-14 09:00:00",
        }
        env.tables["Progress Measurement Line"]["PML-EV-1"] = {
            "name": "PML-EV-1",
            "parent": "PM-EV",
            "parenttype": "Progress Measurement",
            "idx": 1,
            "boq_item": "ITEM-EV",
            "boq_item_stage": None,
            "project_location": None,
            "location_ref": "",
            "period_qty_delta": 0.0,
            "measurement_policy_version": 1,
            "basis_qty_snapshot": 0.0,
            "entered_value_raw": "0.00",
            "entry_mode": "Cumulative",
            "is_explicit_zero": 1,
            "percent_retention": None,
            "reference_rate": None,
            "reference_rate_is_explicit": 0,
        }
        handoff, _eng = fd21m._load_ipc_handoff_for_offline(rt)
        try:
            env.user = "Administrator"
            for cutoff, expected_main, expected_late in (
                ("2026-12-14", "110", "5"),
                ("2026-12-15", "115", "0"),
            ):
                payload = handoff.get_ipc_handoff_snapshot("SA", cutoff)
                legacy = rt.pm.get_accepted_progress_as_of("SA", cutoff)
                by_item = {row["boq_item"]: row for row in payload["items"]}
                assert Decimal(by_item["ITEM-LINE"]["cum_accepted_measured_qty"]) == Decimal(expected_main)
                assert Decimal(by_item["ITEM-LINE"]["late_accepted_qty"]) == Decimal(expected_late)
                assert Decimal(by_item["ITEM-EV"]["cum_accepted_measured_qty"]) == Decimal("0")
                main_nodes = {
                    n["project_location"]: n
                    for n in by_item["ITEM-LINE"]["evidence_nodes"]
                    if n.get("project_location")
                }
                assert Decimal(main_nodes["PLOC-001"]["planned_qty"]) == Decimal("45")
                assert Decimal(main_nodes["PLOC-001"]["cum_accepted_measured_qty"]) == Decimal(
                    "40" if cutoff == "2026-12-14" else "45"
                )
                assert main_nodes["PLOC-001"]["policy_version_snapshot"] == 2
                ev_node = by_item["ITEM-EV"]["evidence_nodes"][0]
                assert ev_node["measurement_mode_snapshot"] == "Evidence Only"
                assert Decimal(ev_node["cum_accepted_measured_qty"]) == Decimal("0")
                handoff.reconcile_location_ledger_to_item_totals("SA", cutoff, payload)
                aligned = handoff._location_evidence.compare_cutoff_reader_payloads(payload, legacy)
                assert aligned["aligned"] is True
                if cutoff == "2026-12-14":
                    # Historical late activity must not be folded into the cutoff cumulative.
                    late_tamper = copy.deepcopy(payload)
                    for row in late_tamper["items"]:
                        if row["boq_item"] == "ITEM-LINE":
                            row["cum_accepted_measured_qty"] = "115"
                    with pytest.raises(rt.frappe.ValidationError, match=r"110\.00"):
                        handoff.reconcile_location_ledger_to_item_totals("SA", cutoff, late_tamper)
                    # Evidence Only (nonpayable) scope cannot carry financial quantity.
                    ev_tamper = copy.deepcopy(payload)
                    for row in ev_tamper["items"]:
                        if row["boq_item"] == "ITEM-EV":
                            row["cum_accepted_measured_qty"] = "1"
                    with pytest.raises(rt.frappe.ValidationError, match=r"0\.00|Evidence Only"):
                        handoff.reconcile_location_ledger_to_item_totals("SA", cutoff, ev_tamper)
        finally:
            sys.modules.pop("construction.services.ipc_engine", None)
            sys.modules.pop("construction.services.location_ipc_evidence", None)


def test_t16_consolidated_member_location_hash_and_finance_invalidation():
    # Covered in the combined certificate fixture below by mutation after approval/finance.
    with _f4_runtime() as rt:
        env = rt.env
        headers = ["BOQ-HSA", "BOQ-HTA"]
        items = {}
        for hdr in headers:
            item, stage = f"ITEM-{hdr}", f"STG-{hdr}"
            items[hdr] = (item, stage)
            _seed_location_header(
                rt,
                header=hdr,
                item=item,
                stage=stage,
                item_qty="40",
                rate="1000",
                standard_qty="20.00",
                units=((f"PLOC-{hdr}-1", f"{hdr}-001", f"Villa {hdr}-1"),),
                contract_ref="CTR-HASH",
            )
            _add_pm(
                rt,
                f"PM-{hdr}-OPEN",
                hdr,
                measurement_type="Opening Measurement",
                measurement_date="2026-11-01",
                period_cutoff_date="2026-11-01",
                qs_accepted_on=None,
                is_system_opening=1,
                lines=[
                    _pm_line(f"{hdr}-O", item, stage, f"PLOC-{hdr}-1", "5", code=f"{hdr}-001", retention="0")
                ],
            )
            _add_pm(
                rt,
                f"PM-{hdr}-1",
                hdr,
                measurement_type="Period Measurement",
                measurement_date="2026-12-10",
                period_cutoff_date="2026-12-14",
                qs_accepted_on="2026-12-14 10:00:00",
                lines=[
                    _pm_line(f"{hdr}-P", item, stage, f"PLOC-{hdr}-1", "5", code=f"{hdr}-001", retention="0")
                ],
            )
        env.insert_raw(
            "Advance Recovery Policy",
            {
                "name": "ADV-H",
                "project": "PROJ-NM",
                "boq_header": headers[0],
                "commercial_profile": f"PROF-{headers[0]}",
                "contract_reference": "CTR-HASH",
                "original_advance_amount": "0",
                "opening_recovered_amount": "0",
                "remaining_advance_balance": "0",
                "recovery_percentage": "0",
            },
        )
        for ret_name, ret_type in (("RET-I-H", "Initial Retention"), ("RET-F-H", "Final Retention")):
            env.insert_raw(
                "Retention Policy",
                {
                    "name": ret_name,
                    "project": "PROJ-NM",
                    "boq_header": headers[0],
                    "commercial_profile": f"PROF-{headers[0]}",
                    "contract_reference": "CTR-HASH",
                    "retention_type": ret_type,
                    "percentage": "0",
                    "cumulative_balance": "0",
                },
            )
        for hdr in headers:
            prof = env.tables["Contract Commercial Profile"][f"PROF-{hdr}"]
            prof["advance_recovery_policy_reference"] = "ADV-H"
            prof["initial_retention_policy_reference"] = "RET-I-H"
            prof["final_retention_policy_reference"] = "RET-F-H"
        svc = rt.ipc_service
        rt.frappe.session.user = "qs@test.local"
        ipcc0 = svc.create_contract_opening_certificate(
            headers,
            "2026-11-01",
            lead_boq_header=headers[0],
            contract_reference="CTR-HASH",
            items_payload_by_header={
                hdr: [{"boq_item": items[hdr][0], "current_certified_cum_qty": "5"}] for hdr in headers
            },
        )
        env.add_private_pdf("IPC Contract Certificate", ipcc0.name, "open.pdf", b"%PDF-1.4\nopen")
        rt.frappe.session.user = "finance@test.local"
        svc.verify_contract_certificate_finance(ipcc0.name)
        rt.frappe.session.user = "comm@test.local"
        svc.lock_contract_opening_certificate(ipcc0.name)
        rt.frappe.session.user = "qs@test.local"
        ipcc = svc.prepare_contract_certificate(
            headers,
            "2026-11-02",
            "2026-12-14",
            cutoff_date="2026-12-14",
            lead_boq_header=headers[0],
            contract_reference="CTR-HASH",
        )
        pdf = env.add_private_pdf("IPC Contract Certificate", ipcc.name, "ct.pdf", b"%PDF-1.4\nct")
        svc.submit_contract_certificate(ipcc.name)
        _finance_admin(rt, "IPC Contract Certificate", ipcc.name)
        rt.frappe.session.user = "finance@test.local"
        verified = svc.verify_ipc_finance("IPC Contract Certificate", ipcc.name)
        cert_finance_hash = verified.finance_verification_hash
        member_name = ipcc.members[0].ipc_calculation
        member_snapshot = rt.env.tables["IPC Calculation"][member_name]["measurement_snapshots"][0]
        orig_cum = member_snapshot["cum_accepted_qty"]
        member_snapshot["cum_accepted_qty"] = "99"
        rt.frappe.session.user = "pm@test.local"
        with pytest.raises(rt.frappe.ValidationError, match=r"out of date|reconciliation|changed"):
            svc.record_contract_consultant_certification(
                ipcc.name,
                certification_basis="External Signed Document",
                owner_ipc_reference="OWN-HASH",
                owner_ipc_document=pdf["file_url"],
                consultant_certified_date="2026-12-15",
            )
        member_snapshot["cum_accepted_qty"] = orig_cum
        rt.frappe.session.user = "finance@test.local"
        svc.verify_ipc_finance("IPC Contract Certificate", ipcc.name)
        rt.frappe.session.user = "pm@test.local"
        svc.record_contract_consultant_certification(
            ipcc.name,
            certification_basis="External Signed Document",
            owner_ipc_reference="OWN-HASH",
            owner_ipc_document=pdf["file_url"],
            consultant_certified_date="2026-12-15",
        )
        rt.frappe.session.user = "finance@test.local"
        svc.verify_ipc_finance("IPC Contract Certificate", ipcc.name)
        rt.frappe.session.user = "comm@test.local"
        cert = svc.approve_contract_certificate_commercial(ipcc.name)
        cert_hash = cert.approved_snapshot_sha256
        assert cert_hash
        assert svc._verify_approved_snapshot_hash(
            rt.frappe.get_doc("IPC Contract Certificate", cert.name), is_contract_cert=True
        )
        member_snapshot = rt.env.tables["IPC Calculation"][member_name]["measurement_snapshots"][0]
        member_snapshot["location_title_snapshot"] = "Tampered"
        assert (
            svc._verify_approved_snapshot_hash(
                rt.frappe.get_doc("IPC Contract Certificate", cert.name), is_contract_cert=True
            )
            is None
        )
        member_snapshot["location_title_snapshot"] = "Villa BOQ-HSA-1"
        assert (
            svc._verify_approved_snapshot_hash(
                rt.frappe.get_doc("IPC Contract Certificate", cert.name), is_contract_cert=True
            )
            == cert_hash
        )
        # Legacy consolidated rows without project_location keep the pre-F4 byte-identical hash.
        cert_doc = rt.frappe.get_doc("IPC Contract Certificate", cert.name)
        originals = {}
        for member_row in cert_doc.members or ():
            row = env.tables["IPC Calculation"][member_row.ipc_calculation]
            originals[member_row.ipc_calculation] = copy.deepcopy(row["measurement_snapshots"])
            row["measurement_snapshots"] = []
        try:
            legacy_hash = svc._compute_contract_cert_approved_snapshot_hash(cert_doc)
            for member_name, rows in originals.items():
                legacy_rows = []
                for row in rows:
                    clean = dict(row)
                    clean["project_location"] = ""
                    legacy_rows.append(clean)
                env.tables["IPC Calculation"][member_name]["measurement_snapshots"] = legacy_rows
            restored_doc = rt.frappe.get_doc("IPC Contract Certificate", cert.name)
            assert svc._compute_contract_cert_approved_snapshot_hash(restored_doc) == legacy_hash
        finally:
            for member_name, rows in originals.items():
                env.tables["IPC Calculation"][member_name]["measurement_snapshots"] = rows


def test_t19_3b_checkpoints_100580_92488_register_ties():
    with _f4_runtime() as rt:
        spec = importlib.util.spec_from_file_location(
            "slice3b_for_fd21", HERE / "test_ipc_slice_3b_offline.py"
        )
        slice3b = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(slice3b)
        slice3b._seed_assisted_standalone(rt)
        rt.frappe.session.user = "qs@test.local"
        ipc1 = rt.ipc_service.prepare_ipc_calculation(
            "BOQ-ST",
            "2026-01-02",
            "2026-02-28",
            cutoff_date="2026-02-28",
            deduction_inputs={"10": {"cum_amount": "10000"}, "20": {"cum_amount": "5000"}},
        )
        ipc1 = slice3b._approve(rt, ipc1)
        assert Decimal(str(ipc1.approved_net_payable)) == Decimal("100580")
        rt.env.insert_raw(
            "Progress Measurement",
            {
                "name": "PM-ST-2",
                "boq_header": "BOQ-ST",
                "project": "PROJ-NM",
                "status": "Accepted",
                "measurement_type": "Period Measurement",
                "measurement_date": "2026-03-31",
                "period_cutoff_date": "2026-03-31",
                "qs_accepted_on": "2026-03-31 10:00:00",
                "lines": [{"name": "PM-ST-2-L1", "boq_item": "ITEM-ST-1", "period_qty_delta": "120"}],
            },
        )
        rt.frappe.session.user = "qs@test.local"
        ipc2 = rt.ipc_service.prepare_ipc_calculation(
            "BOQ-ST",
            "2026-03-01",
            "2026-03-31",
            cutoff_date="2026-03-31",
            deduction_inputs={
                "10": {"cum_amount": "4000"},
                "20": {"cum_amount": "5000"},
                "70": {"period_amount": "-2000"},
            },
        )
        ipc2 = slice3b._approve(rt, ipc2)
        assert Decimal(str(ipc2.approved_net_payable)) == Decimal("92488")
        # Register report ties both approved net payables and shows zero reconciliation mismatch.
        reg_mod = slice2c._load_pure_module(
            "construction.services.ipc_register", "construction/services/ipc_register.py"
        )
        rt.ipc_register = reg_mod
        rt.frappe.session.user = "comm@test.local"
        payload = reg_mod.get_ipc_register_report_payload(
            {"certificate_scope": "Standalone IPCs Only", "project": "PROJ-NM"}
        )
        by_name = {row.get("name") or row.get("ipc_calculation"): row for row in payload["rows"]}
        amounts = sorted(Decimal(str(row["approved_net_payable"])) for row in payload["rows"])
        assert Decimal("92488") in amounts
        assert Decimal("100580") in amounts
        assert payload["mismatch_count"] == 0


def test_t15_db_shape_blank_after_valid_vs_explicit_zero_through_both_readers():
    """Frappe Percent stores NOT NULL numeric zero; durable presence must keep the latest valid note."""
    with fd21m._runtime_context() as rt:
        env = rt.env
        fd21m._seed_e04(env, rt)
        env.tables["BOQ Item"]["ITEM-LINE"]["quantity"] = 120
        env.tables["BOQ Item"]["ITEM-LINE"]["original_qty"] = 120
        env.tables["BOQ Item"]["ITEM-LINE"]["current_revised_qty"] = 120
        env.tables["BOQ Item"]["ITEM-LINE"]["contract_unit_price"] = 1200
        env.tables["BOQ Item Stage"]["STG-LINE"]["planned_qty"] = 120
        env.tables["BOQ Item Stage"]["STG-LINE"]["boq_header"] = "SA"
        env.tables["Location Plan Standard"]["LPS-E04"] = {
            "name": "LPS-E04",
            "project": "PRJ-1",
            "boq_header": "SA",
            "boq_item": "ITEM-LINE",
            "boq_item_stage": "STG-LINE",
            "standard_qty_per_unit": "40.00",
            "roster_mode": "All Active Units",
            "effective_date": "2026-10-01",
            "revision_no": 1,
            "status": "Approved",
        }
        for idx, loc in enumerate(("PLOC-001", "PLOC-002", "PLOC-003"), start=1):
            env.tables["Location Plan Standard Unit"][f"LPSU-E04-{idx}"] = {
                "name": f"LPSU-E04-{idx}",
                "parent": "LPS-E04",
                "project_location": loc,
                "included": 1,
            }
            env.tables["Project Location"][loc]["boq_header"] = "SA"
            env.tables["Project Location"][loc]["actual_villa_no"] = f"SA-00{idx}"
        env.tables["Location Measurement Policy"]["LMP-00001"]["effective_date"] = "2026-10-01"

        def _db_line(name, loc, code, delta, percent, explicit):
            return {
                "name": name,
                "boq_item": "ITEM-LINE",
                "boq_item_stage": "STG-LINE",
                "project_location": loc,
                "location_ref": code,
                "period_qty_delta": float(delta),
                "measurement_policy_version": 1,
                "basis_qty_snapshot": 0.0,
                "entered_value_raw": str(delta),
                "entry_mode": "Cumulative",
                "is_explicit_zero": 0,
                "percent_retention": percent,
                "retention_is_explicit": explicit,
                "reference_rate": None,
                "reference_rate_is_explicit": 0,
            }

        for idx, loc in enumerate(("PLOC-001", "PLOC-002", "PLOC-003"), start=1):
            pm_name = f"PM-OPEN-{idx}"
            env.tables["Progress Measurement"][pm_name] = {
                "name": pm_name,
                "project": "PRJ-1",
                "boq_header": "SA",
                "measurement_type": "Opening Measurement",
                "measurement_date": "2026-11-01",
                "period_cutoff_date": "2026-11-01",
                "status": "Accepted",
                "is_system_opening": 1,
                "qs_accepted_on": None,
                "imported_on": None,
                "creation": "2026-11-01 00:00:00",
            }
            code = f"SA-00{idx}"
            if loc in ("PLOC-001", "PLOC-002"):
                # Valid legacy/current note 10%.
                percent, explicit = "10.00", 1
            else:
                # DB-shaped blank Percent column = numeric zero, durability flag 0.
                percent, explicit = Decimal("0.000000000"), 0
            open_line = _db_line(f"PML-OPEN-{idx}", loc, code, 30, percent, explicit)
            open_line.update(
                {
                    "parent": pm_name,
                    "parenttype": "Progress Measurement",
                    "idx": 1,
                }
            )
            env.tables["Progress Measurement Line"][f"PML-OPEN-{idx}"] = open_line

        env.tables["Progress Measurement"]["PM-PERIOD"] = {
            "name": "PM-PERIOD",
            "project": "PRJ-1",
            "boq_header": "SA",
            "measurement_type": "Period Measurement",
            "measurement_date": "2026-12-10",
            "period_cutoff_date": "2026-12-14",
            "status": "Accepted",
            "is_system_opening": 0,
            "qs_accepted_on": "2026-12-14 10:00:00",
            "creation": "2026-12-14 10:00:00",
        }
        env.tables["Progress Measurement Line"]["PML-BLANK-AFTER-VALID"] = _db_line(
            "PML-BLANK-AFTER-VALID", "PLOC-001", "SA-001", 0, Decimal("0.000000000"), 0
        )
        env.tables["Progress Measurement Line"]["PML-EXPLICIT-ZERO"] = _db_line(
            "PML-EXPLICIT-ZERO", "PLOC-002", "SA-002", 0, Decimal("0.000000000"), 1
        )
        for idx, line_name in enumerate(("PML-BLANK-AFTER-VALID", "PML-EXPLICIT-ZERO"), start=1):
            line = env.tables["Progress Measurement Line"][line_name]
            line["parent"] = "PM-PERIOD"
            line["parenttype"] = "Progress Measurement"
            line["idx"] = idx

        handoff, _eng = fd21m._load_ipc_handoff_for_offline(rt)
        try:
            env.user = "Administrator"
            payload = handoff.get_ipc_handoff_snapshot("SA", "2026-12-14")
            legacy = rt.pm.get_accepted_progress_as_of("SA", "2026-12-14")
            aligned = handoff._location_evidence.compare_cutoff_reader_payloads(payload, legacy)
            assert aligned["aligned"] is True
            nodes = {
                node["project_location"]: node
                for node in payload["items"][0]["evidence_nodes"]
                if node.get("project_location")
            }
            # Blank after valid keeps the latest valid 10% note.
            assert nodes["PLOC-001"]["retention_is_explicit"] is True
            assert Decimal(str(nodes["PLOC-001"]["percent_retention"])) == Decimal("10")
            # Explicit 0 clears the note to explicit 0%.
            assert nodes["PLOC-002"]["retention_is_explicit"] is True
            assert Decimal(str(nodes["PLOC-002"]["percent_retention"])) == Decimal("0")
            # Missing from the start remains non-explicit even with numeric zero.
            assert nodes["PLOC-003"]["retention_is_explicit"] is False
            assert nodes["PLOC-003"]["percent_retention"] is None
            legacy_nodes = {
                node["project_location"]: node
                for node in legacy["items"][0]["evidence_nodes"]
                if node.get("project_location")
            }
            assert legacy_nodes["PLOC-001"]["retention_is_explicit"] is True
            assert legacy_nodes["PLOC-002"]["retention_is_explicit"] is True
            assert legacy_nodes["PLOC-003"]["retention_is_explicit"] is False
        finally:
            sys.modules.pop("construction.services.ipc_engine", None)
            sys.modules.pop("construction.services.location_ipc_evidence", None)


def _drifted_legacy_reader(
    header, cutoff, *, locking=False, field="cum_accepted_measured_qty", value="113.01"
):
    hoff_mod = sys.modules["construction.services.ipc_handoff"]
    payload = copy.deepcopy(hoff_mod.get_ipc_handoff_snapshot(header, cutoff, locking=locking))
    payload["items"][0][field] = value
    return payload


def test_t12_dual_reader_mismatch_blocks_prepare_refresh_submit_and_revalidation():
    with _f4_runtime() as rt:
        env = rt.env
        _e04_fixture(rt)
        svc = rt.ipc_service
        rt.frappe.session.user = "qs@test.local"
        env.f4_legacy_reader_override = _drifted_legacy_reader
        with pytest.raises(rt.frappe.ValidationError, match="cutoff reader mismatch"):
            svc.prepare_ipc_calculation("BOQ-F4", "2026-11-02", "2026-12-14", cutoff_date="2026-12-14")
        # Only the opening baseline exists; no draft was inserted while mismatch blocked.
        assert len(env.tables["IPC Calculation"]) == 1
        env.f4_legacy_reader_override = None
        ipc = svc.prepare_ipc_calculation("BOQ-F4", "2026-11-02", "2026-12-14", cutoff_date="2026-12-14")
        assert ipc.status == "Draft"

        env.f4_legacy_reader_override = _drifted_legacy_reader
        with pytest.raises(rt.frappe.ValidationError, match="cutoff reader mismatch"):
            svc.refresh_draft_ipc(ipc.name)
        env.f4_legacy_reader_override = None
        svc.refresh_draft_ipc(ipc.name)

        env.f4_legacy_reader_override = _drifted_legacy_reader
        with pytest.raises(rt.frappe.ValidationError, match="cutoff reader mismatch"):
            svc.submit_ipc_for_certification(ipc.name)
        assert env.tables["IPC Calculation"][ipc.name]["status"] == "Draft"
        env.f4_legacy_reader_override = None
        svc.submit_ipc_for_certification(ipc.name)

        rt.frappe.session.user = "finance@test.local"
        svc.verify_ipc_finance("IPC Calculation", ipc.name)
        rt.frappe.session.user = "pm@test.local"
        env.f4_legacy_reader_override = _drifted_legacy_reader
        with pytest.raises(rt.frappe.ValidationError, match="cutoff reader mismatch"):
            svc.record_consultant_certification(ipc.name, certification_basis="Internal Only")
        env.f4_legacy_reader_override = None
        svc.record_consultant_certification(ipc.name, certification_basis="Internal Only")

        rt.frappe.session.user = "finance@test.local"
        svc.verify_ipc_finance("IPC Calculation", ipc.name)
        rt.frappe.session.user = "comm@test.local"
        env.f4_legacy_reader_override = _drifted_legacy_reader
        with pytest.raises(rt.frappe.ValidationError, match="cutoff reader mismatch"):
            svc.approve_ipc_commercial(ipc.name)
        assert (
            env.tables["IPC Calculation"][ipc.name]["status"]
            == "Consultant Signed — Pending Commercial Approval"
        )
        env.f4_legacy_reader_override = None
        approved = svc.approve_ipc_commercial(ipc.name)
        assert approved.status == "Commercial Approved"


def test_t12_stale_governance_policy_metadata_and_draft_fail_closed():
    with _f4_runtime() as rt:
        env = rt.env
        _e04_fixture(rt)
        svc = rt.ipc_service
        rt.frappe.session.user = "qs@test.local"
        evidence = sys.modules["construction.services.location_ipc_evidence"]
        real_governance_state = evidence.governance_state

        # Metadata read failure is not treated as a legacy absence.
        real_table_exists = rt.frappe.db.table_exists

        def broken_table_exists(doctype):
            if doctype == "Location Measurement Policy":
                raise RuntimeError("metadata unavailable")
            return real_table_exists(doctype)

        rt.frappe.db.table_exists = broken_table_exists
        try:
            with pytest.raises(rt.frappe.ValidationError, match=r"metadata|state could not be verified"):
                svc.prepare_ipc_calculation("BOQ-F4", "2026-11-02", "2026-12-14", cutoff_date="2026-12-14")
        finally:
            rt.frappe.db.table_exists = real_table_exists
        assert len(env.tables["IPC Calculation"]) == 1

        # Stale pre-lock governance snapshot says legacy; post-lock locking read sees governed.
        def stale_plain_governance(header, locking=False):
            if not locking:
                return {
                    "has_policy_history": False,
                    "has_active_policy": False,
                    "has_unit_history": False,
                    "has_plan_history": False,
                    "has_exception_history": False,
                    "governed": False,
                }
            return real_governance_state(header, locking=locking)

        evidence.governance_state = stale_plain_governance
        try:
            with pytest.raises(rt.frappe.ValidationError, match="governance changed"):
                svc.prepare_ipc_calculation("BOQ-F4", "2026-11-02", "2026-12-14", cutoff_date="2026-12-14")
        finally:
            evidence.governance_state = real_governance_state
        assert len(env.tables["IPC Calculation"]) == 1

        ipc = svc.prepare_ipc_calculation("BOQ-F4", "2026-11-02", "2026-12-14", cutoff_date="2026-12-14")

        evidence.governance_state = stale_plain_governance
        try:
            with pytest.raises(rt.frappe.ValidationError, match="governance changed"):
                svc.submit_ipc_for_certification(ipc.name)
        finally:
            evidence.governance_state = real_governance_state
        assert env.tables["IPC Calculation"][ipc.name]["status"] == "Draft"

        # Policy transition between draft and submit is detected under lock (second Active policy).
        env.insert_raw(
            "Location Measurement Policy",
            {
                "name": "LMP-BOQ-F4-CONCURRENT",
                "project": "PROJ-NM",
                "company": "NM Contracting",
                "cost_center": None,
                "boq_header": "BOQ-F4",
                "boq_item": "ITEM-LINE",
                "boq_item_stage": "STG-LINE",
                "measurement_mode": "Location Based",
                "policy_version": 2,
                "effective_date": "2026-10-01",
                "status": "Active",
                "cutover_reconciliation_ref": "",
                "proposed_by": "qs@test.local",
                "approved_by": "comm@test.local",
                "approved_on": "2026-10-01 08:00:00",
            },
        )
        with pytest.raises(rt.frappe.ValidationError, match=r"Multiple active|changed|refresh|reconcil"):
            svc.submit_ipc_for_certification(ipc.name)
        env.tables["Location Measurement Policy"].pop("LMP-BOQ-F4-CONCURRENT")

        # Stale ordinary get_doc after locks must not skip the current locked draft state.
        real_get_doc = rt.frappe.get_doc
        stale_doc = real_get_doc("IPC Calculation", ipc.name)
        env.tables["IPC Calculation"][ipc.name]["status"] = "Submitted for Certification"

        def stale_plain_get_doc(doctype, name=None, *, for_update=False, **kwargs):
            if not for_update and doctype == "IPC Calculation" and name == ipc.name:
                return stale_doc
            return real_get_doc(doctype, name, for_update=for_update, **kwargs)

        rt.frappe.get_doc = stale_plain_get_doc
        try:
            with pytest.raises(rt.frappe.ValidationError, match="Only Draft"):
                svc.submit_ipc_for_certification(ipc.name)
        finally:
            rt.frappe.get_doc = real_get_doc
            env.tables["IPC Calculation"][ipc.name]["status"] = "Draft"

        # Stale parent/child draft content: only a current for_update read sees the tampered item.
        stale_doc_child = real_get_doc("IPC Calculation", ipc.name)
        env.tables["IPC Calculation"][ipc.name]["items"][0]["accepted_measured_cum_qty"] = "113.01"
        rt.frappe.get_doc = stale_plain_get_doc
        try:
            with pytest.raises(rt.frappe.ValidationError, match=r"113|tamper|reconciliation|changed"):
                svc.submit_ipc_for_certification(ipc.name)
        finally:
            rt.frappe.get_doc = real_get_doc
            env.tables["IPC Calculation"][ipc.name]["items"][0]["accepted_measured_cum_qty"] = "113"
        assert env.tables["IPC Calculation"][ipc.name]["status"] == "Draft"


def test_t12_locked_reader_type_error_never_retries_unlocked():
    with _f4_runtime() as rt:
        evidence = sys.modules["construction.services.location_ipc_evidence"]
        calls = []

        def broken_reader(header, cutoff, *, locking=False):
            calls.append(locking)
            if locking:
                raise TypeError("reader computation failed")
            return {}

        rt.env.f4_legacy_reader_override = broken_reader
        with pytest.raises(TypeError, match="reader computation failed"):
            evidence.fetch_legacy_cutoff_payload("BOQ-F4", "2026-12-14", locking=True)
        assert calls == [True]
