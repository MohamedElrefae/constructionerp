import frappe
from frappe import _
from frappe.utils import flt

from construction.services.boq_lookups import get_stages_for_item

TOLERANCE = 0.001


def validate_stage_quantities(doc):
    for fieldname in ("planned_qty", "measured_executed_qty", "certified_qty"):
        value = flt(doc.get(fieldname))
        if value < 0:
            frappe.throw(_("Field '{0}' must be non-negative").format(doc.meta.get_label(fieldname)))

    if flt(doc.certified_qty) > flt(doc.measured_executed_qty):
        frappe.throw(_("Certified quantity cannot exceed measured executed quantity"))

    percent_complete = flt(doc.percent_complete)
    if percent_complete < 0 or percent_complete > 100:
        frappe.throw(_("Percent complete must be between 0 and 100"))

    _validate_planned_distribution(doc)


def validate_boq_item_stage_distribution(boq_item):
    if not boq_item.get("has_stages") or not boq_item.name:
        return

    header_status = frappe.db.get_value("BOQ Header", boq_item.boq_header, "status")
    if header_status == "Locked":
        # Routine saves on a Locked BOQ must not deadlock when an approved
        # variation or scope revision changes the item quantity ahead of
        # Planning's Stage Plan Revision.
        return

    parent_qty = _get_parent_quantity_for_stage_distribution(boq_item.name)
    total_planned = sum(flt(stage.planned_qty) for stage in _get_active_stages_for_item(boq_item.name))
    _enforce_distribution_rule(total_planned, parent_qty, header_status)


def _validate_planned_distribution(doc):
    from construction.services.stage_plan_revisions import is_stage_plan_apply_guard

    if is_stage_plan_apply_guard(doc.boq_item):
        # Atomic batch apply validates the full active-stage sum under lock before
        # writing individual stage rows inside one savepoint.
        return

    header_status = frappe.db.get_value("BOQ Header", doc.boq_header, "status")
    if header_status == "Locked" and not doc.is_new():
        # Routine saves of existing stages (e.g. measurement/status updates)
        # on a Locked BOQ never alter planned_qty (enforced by
        # FROZEN_LOCKED_IMMUTABLE_FIELDS) and must not fail when an approved
        # VO or drawing revision created an open planning variance.
        return

    _acquire_stage_distribution_lock(doc.boq_item)
    parent_qty = _get_parent_quantity_for_stage_distribution(doc.boq_item)

    frappe.db.sql(
        "SELECT name, quantity FROM `tabBOQ Item` WHERE name = %s FOR UPDATE",
        (doc.boq_item,),
    )

    params = {"boq_item": doc.boq_item, "name": doc.name or ""}
    has_plan_status = frappe.db.has_column("BOQ Item Stage", "stage_plan_status")
    active_clause = (
        "AND COALESCE(stage_plan_status, 'Active') != 'Omitted / Closed'" if has_plan_status else ""
    )
    total_planned = sum(
        flt(row.planned_qty)
        # SQL fragments are fixed schema-dependent constants; values use bound parameters.
        for row in frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
            f"""
            SELECT name, planned_qty
            FROM `tabBOQ Item Stage`
            WHERE boq_item = %(boq_item)s
              AND name != %(name)s
              {active_clause}
            FOR UPDATE
            """,
            params,
            as_dict=True,
        )
    )
    if not has_plan_status or (doc.get("stage_plan_status") or "Active") != "Omitted / Closed":
        total_planned += flt(doc.planned_qty)

    _enforce_distribution_rule(total_planned, parent_qty, header_status)


def _get_active_stages_for_item(boq_item_name, exclude_name=None):
    has_plan_status = frappe.db.has_column("BOQ Item Stage", "stage_plan_status")
    stages = get_stages_for_item(boq_item_name, exclude_name=exclude_name)
    if not has_plan_status or not stages:
        return stages
    names = [row.name for row in stages]
    statuses = {
        row.name: (row.stage_plan_status or "Active")
        for row in frappe.get_all(
            "BOQ Item Stage",
            filters={"name": ("in", names)},
            fields=["name", "stage_plan_status"],
        )
    }
    return [row for row in stages if statuses.get(row.name, "Active") != "Omitted / Closed"]


def get_latest_effective_scope_revision(boq_item, *, as_of_date=None):
    """Return the latest effective scope-approved non-baseline revision for ``boq_item``, or ``None``.

    Distinguishes an absent scope revision (returns ``None``) from an explicit
    approved omission (returns the revision row with ``revised_qty == 0``), and
    respects ``effective_date <= cutoff`` so future-effective instructions only
    take effect on their specified date.
    """
    if not boq_item or not frappe.db.table_exists("BOQ Quantity Revision"):
        return None
    if not frappe.db.has_column("BOQ Quantity Revision", "scope_status"):
        return None

    cutoff = str(as_of_date or frappe.utils.nowdate())
    has_eff = frappe.db.has_column("BOQ Quantity Revision", "effective_date")
    has_scope_on = frappe.db.has_column("BOQ Quantity Revision", "scope_approved_on")
    eff_expr = "COALESCE(effective_date, revision_date)" if has_eff else "revision_date"
    order_ts = (
        "COALESCE(scope_approved_on, approved_on, modified)"
        if has_scope_on
        else "COALESCE(approved_on, modified)"
    )

    # SQL fragments are fixed schema-dependent constants; values use bound parameters.
    rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
        f"""
        SELECT name, revised_qty, {eff_expr} AS effective_date, status, scope_status, pricing_status
        FROM `tabBOQ Quantity Revision`
        WHERE boq_item = %s
          AND scope_status = 'Scope Approved'
          AND revision_type != 'Original Lock'
          AND status != 'Rejected'
          AND {eff_expr} <= %s
        ORDER BY {eff_expr} DESC, {order_ts} DESC, creation DESC, name DESC
        LIMIT 1
        """,
        (boq_item, cutoff),
        as_dict=True,
    )
    return rows[0] if rows else None


def _get_prior_effective_planning_qty(boq_item, *, as_of_date=None):
    """Return the prior effective planning quantity when no non-baseline scope revision is effective yet.

    If a future-effective revision already exists (even if Commercial has already approved
    its price and updated ``current_revised_qty``), preserve the prior baseline quantity
    (``Original Lock`` revision or ``original_qty``) until that future ``effective_date`` arrives.
    Otherwise (e.g. migrated/legacy BOQs with no future revisions), fall back to
    ``_get_parent_quantity_for_stage_distribution``.
    """
    if (
        boq_item
        and frappe.db.table_exists("BOQ Quantity Revision")
        and frappe.db.has_column("BOQ Quantity Revision", "scope_status")
    ):
        cutoff = str(as_of_date or frappe.utils.nowdate())
        has_eff = frappe.db.has_column("BOQ Quantity Revision", "effective_date")
        eff_expr = "COALESCE(effective_date, revision_date)" if has_eff else "revision_date"
        # SQL fragments are fixed schema-dependent constants; values use bound parameters.
        future_rev = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
            f"""
            SELECT name
            FROM `tabBOQ Quantity Revision`
            WHERE boq_item = %s
              AND revision_type != 'Original Lock'
              AND status != 'Rejected'
              AND (scope_status = 'Scope Approved' OR status = 'Approved')
              AND {eff_expr} > %s
            LIMIT 1
            """,
            (boq_item, cutoff),
        )
        if future_rev:
            baseline = frappe.db.sql(
                """
                SELECT revised_qty
                FROM `tabBOQ Quantity Revision`
                WHERE boq_item = %s
                  AND revision_type = 'Original Lock'
                  AND status != 'Rejected'
                ORDER BY creation DESC, name DESC
                LIMIT 1
                """,
                (boq_item,),
                as_dict=True,
            )
            if baseline:
                return flt(baseline[0].revised_qty)
            row = frappe.db.get_value("BOQ Item", boq_item, ["original_qty", "quantity"], as_dict=True)
            if row:
                return flt(row.original_qty if row.original_qty is not None else row.quantity)
            return 0.0

    return _get_parent_quantity_for_stage_distribution(boq_item)


def _resolve_effective_scope_and_target(boq_item, *, as_of_date=None):
    scope_rev = get_latest_effective_scope_revision(boq_item, as_of_date=as_of_date)
    if scope_rev is not None:
        return scope_rev, flt(scope_rev.revised_qty)
    return None, _get_prior_effective_planning_qty(boq_item, as_of_date=as_of_date)


def get_effective_planning_qty(boq_item, *, as_of_date=None):
    """Return authoritative planning target quantity for a BOQ Item as of ``as_of_date``.

    Uses revision provenance (``get_latest_effective_scope_revision``) so an
    absent drawing never produces a false zero target from Frappe's Float default,
    an explicit approved omission returns ``0.0``, and future-effective scope
    revisions take effect strictly on their ``effective_date`` even if Commercial
    has already approved the future price.
    """
    _, target_qty = _resolve_effective_scope_and_target(boq_item, as_of_date=as_of_date)
    return target_qty


def resolve_item_stage_reconciliation(boq_item, *, as_of_date=None):
    """Read-only date-aware planning state for a BOQ Item (does not mutate DB)."""
    if not boq_item or not frappe.db.exists("BOQ Item", boq_item):
        return None

    cutoff = str(as_of_date or frappe.utils.nowdate())
    active_stages = _get_active_stages_for_item(boq_item)
    scope_rev, target_qty = _resolve_effective_scope_and_target(boq_item, as_of_date=cutoff)
    allocated = sum(flt(stage.planned_qty) for stage in active_stages)

    if not active_stages:
        status = "Not Applicable (Un-Staged)"
        variance = 0.0
    else:
        variance = flt(target_qty) - flt(allocated)
        if abs(variance) <= TOLERANCE:
            status = "Balanced"
            variance = 0.0
        elif variance > TOLERANCE:
            status = "Unallocated Surplus"
        else:
            status = "Over-Allocated"

    return {
        "boq_item": boq_item,
        "as_of_date": cutoff,
        "status": status,
        "variance": variance,
        "allocated_qty": allocated,
        "active_stages": len(active_stages),
        "last_scope_revision": scope_rev.name if scope_rev else None,
        "drawing_revised_qty": flt(scope_rev.revised_qty) if scope_rev else 0.0,
        "target_qty": target_qty,
    }


def recompute_item_stage_reconciliation(boq_item, *, sync_has_stages=True, as_of_date=None):
    """Recompute and persist cached BOQ Item scope provenance, reconciliation status, and variance."""
    if not boq_item or not frappe.db.exists("BOQ Item", boq_item):
        return None
    if not frappe.db.has_column("BOQ Item", "stage_plan_reconciliation_status"):
        return None

    resolved = resolve_item_stage_reconciliation(boq_item, as_of_date=as_of_date)
    boq_header = frappe.db.get_value("BOQ Item", boq_item, "boq_header")
    header_status = frappe.db.get_value("BOQ Header", boq_header, "status") if boq_header else None

    updates = {}
    if frappe.db.has_column("BOQ Item", "last_scope_revision"):
        updates["last_scope_revision"] = resolved["last_scope_revision"]
    if frappe.db.has_column("BOQ Item", "drawing_revised_qty"):
        updates["drawing_revised_qty"] = resolved["drawing_revised_qty"]

    if resolved["active_stages"] == 0:
        if sync_has_stages and header_status == "Locked":
            updates["has_stages"] = 0
    else:
        if sync_has_stages:
            updates["has_stages"] = 1

    updates["stage_plan_reconciliation_status"] = resolved["status"]
    updates["stage_plan_variance_qty"] = resolved["variance"]
    frappe.db.set_value("BOQ Item", boq_item, updates, update_modified=False)
    return resolved


def _get_parent_quantity_for_stage_distribution(boq_item):
    try:
        from construction.services.variation_orders import get_revised_qty

        return flt(get_revised_qty(boq_item))
    except Exception:
        return flt(frappe.db.get_value("BOQ Item", boq_item, "quantity"))


def _acquire_stage_distribution_lock(boq_item: str):
    if not boq_item:
        return

    lock_name = f"construction:boq_stage_distribution:{boq_item}"
    held_locks = getattr(frappe.flags, "boq_stage_distribution_locks", None) or set()
    if lock_name in held_locks:
        return

    result = frappe.db.sql("SELECT GET_LOCK(%s, 10)", lock_name)
    if not result or result[0][0] != 1:
        frappe.throw(_("Could not acquire BOQ Item Stage distribution lock. Please retry."))

    held_locks.add(lock_name)
    frappe.flags.boq_stage_distribution_locks = held_locks

    def release_lock():
        try:
            frappe.db.sql("SELECT RELEASE_LOCK(%s)", lock_name)
        finally:
            locks = getattr(frappe.flags, "boq_stage_distribution_locks", None) or set()
            locks.discard(lock_name)
            frappe.flags.boq_stage_distribution_locks = locks

    frappe.db.after_commit.add(release_lock)
    frappe.db.after_rollback.add(release_lock)


def _enforce_distribution_rule(total_planned, parent_qty, header_status):
    if header_status in ("Draft", "Pricing"):
        if total_planned > parent_qty:
            frappe.throw(
                _("Total planned quantity ({0}) exceeds BOQ Item quantity ({1})").format(
                    total_planned, parent_qty
                )
            )
    elif header_status in ("Frozen", "Locked"):
        if abs(total_planned - parent_qty) > TOLERANCE:
            frappe.throw(
                _("Frozen/Locked BOQ requires exact stage distribution. Total: {0}, Expected: {1}").format(
                    total_planned, parent_qty
                )
            )
