"""Repeat-safe Phase 1B-1 migration patch.

1. Seeds the ``QS Engineer`` role (idempotent).
2. Captures one-time read-only legacy measurement/certification snapshots on
   ``BOQ Item Stage`` (evidence only — never overwrites existing snapshots).
3. If ``enable_progress_measurement_ledger`` is already enabled, runs the
   idempotent opening-balance cutover reconciliation so retries count legacy
   measurements exactly once.
"""

import frappe
from frappe.utils import flt

from construction.install import seed_construction_roles
from construction.services.progress_measurement import TOLERANCE, _opening_target_key


def _get_persisted_cutover_identities() -> tuple[set[str], set[str]]:
    """Return ``(captured_opening_keys, accepted_ledger_stages)`` from persisted
    Accepted Progress Measurement lines.

    Presence of a target's ``opening_target_key`` proves its legacy measured and
    certified snapshots (including a genuine numeric ``0``) were already captured
    at cutover and must never be overwritten on migration reruns.
    """
    if not (
        frappe.db.exists("DocType", "Progress Measurement")
        and frappe.db.table_exists("Progress Measurement")
        and frappe.db.table_exists("Progress Measurement Line")
    ):
        return set(), set()

    captured_keys: set[str] = set()
    opening_rows = frappe.db.sql(
        """
        SELECT pm.boq_header, line.boq_item, line.boq_item_stage, line.opening_target_key
        FROM `tabProgress Measurement Line` line
        INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
        WHERE pm.measurement_type = 'Opening Measurement'
          AND pm.status = 'Accepted'
        """,
        as_dict=True,
    )
    for row in opening_rows:
        if row.opening_target_key:
            captured_keys.add(row.opening_target_key)
        if row.boq_header and row.boq_item:
            captured_keys.add(_opening_target_key(row.boq_header, row.boq_item, row.boq_item_stage or None))

    accepted_stage_rows = frappe.db.sql(
        """
        SELECT DISTINCT line.boq_item_stage
        FROM `tabProgress Measurement Line` line
        INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent
        WHERE pm.status = 'Accepted'
          AND line.boq_item_stage IS NOT NULL
          AND line.boq_item_stage != ''
        """,
        as_dict=True,
    )
    accepted_stages = {row.boq_item_stage for row in accepted_stage_rows}
    return captured_keys, accepted_stages


def execute():
    seed_construction_roles()

    if frappe.db.exists("DocType", "BOQ Item Stage") and frappe.db.table_exists("BOQ Item Stage"):
        has_legacy_m = frappe.db.has_column("BOQ Item Stage", "legacy_measured_qty")
        has_legacy_c = frappe.db.has_column("BOQ Item Stage", "legacy_certified_qty")
        if has_legacy_m or has_legacy_c:
            captured_keys, accepted_stages = _get_persisted_cutover_identities()
            cols = ["name", "boq_header", "boq_item", "measured_executed_qty", "certified_qty"]
            if has_legacy_m:
                cols.append("legacy_measured_qty")
            if has_legacy_c:
                cols.append("legacy_certified_qty")
            for st in frappe.get_all("BOQ Item Stage", fields=cols):
                tkey = (
                    _opening_target_key(st.boq_header, st.boq_item, st.name)
                    if st.get("boq_header") and st.get("boq_item")
                    else None
                )
                if (tkey and tkey in captured_keys) or st.name in accepted_stages:
                    # Already cut over or has accepted ledger postings — preserve
                    # original captured snapshot values (including genuine 0).
                    continue
                updates = {}
                if has_legacy_m and (
                    st.get("legacy_measured_qty") is None
                    or abs(flt(st.get("legacy_measured_qty")) - flt(st.measured_executed_qty)) > TOLERANCE
                ):
                    updates["legacy_measured_qty"] = flt(st.measured_executed_qty)
                if has_legacy_c and (
                    st.get("legacy_certified_qty") is None
                    or abs(flt(st.get("legacy_certified_qty")) - flt(st.certified_qty)) > TOLERANCE
                ):
                    updates["legacy_certified_qty"] = flt(st.certified_qty)
                if updates:
                    frappe.db.set_value("BOQ Item Stage", st.name, updates, update_modified=False)

    if (
        frappe.db.exists("DocType", "Progress Measurement")
        and frappe.db.table_exists("Progress Measurement")
        and frappe.db.get_single_value("Construction Settings", "enable_progress_measurement_ledger")
    ):
        from construction.services.progress_measurement import reconcile_and_create_opening_measurements

        reconcile_and_create_opening_measurements(strict=False)
