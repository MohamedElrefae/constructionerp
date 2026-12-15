"""Permanent WP03/WP05 trusted-dimension schema provisioning.

The original WP03 slice relied on an isolated runtime-only Custom Field
(``BOQ Header.package``).  WP03 follow-up gap #1 requires the trusted package
and other dimension columns to be permanent application schema with a safe,
repeatable migration.

The fields live on construction-owned BOQ Header (no vendor core edits) and
are created/updated idempotently by the existing after_install/after_migrate
``setup_boq_integration`` hook (hooks.py itself is WP01-pinned and untouched).
A one-shot patch in ``patches.txt`` invokes the same idempotent function for
existing sites.  Migration never guesses values: a missing dimension stays
blank and strict BD-15 authorization fails closed until an authorised source
records the value.
"""

from __future__ import annotations

PHASE1_BOQ_HEADER_FIELDS = (
    {
        "fieldname": "package",
        "fieldtype": "Data",
        "label": "Package Alias",
        "insert_after": "title",
        "no_copy": 1,
    },
    {
        "fieldname": "zone",
        "fieldtype": "Data",
        "label": "Zone Alias",
        "insert_after": "package",
        "no_copy": 1,
    },
    {
        "fieldname": "execution_node",
        "fieldtype": "Data",
        "label": "Execution Node Alias",
        "insert_after": "zone",
        "no_copy": 1,
    },
    {
        "fieldname": "department",
        "fieldtype": "Link",
        "options": "Department",
        "label": "Department",
        "insert_after": "execution_node",
    },
    {
        "fieldname": "cost_center",
        "fieldtype": "Link",
        "options": "Cost Center",
        "label": "Cost Center",
        "insert_after": "department",
    },
    {
        "fieldname": "account_scope",
        "fieldtype": "Small Text",
        "label": "Trusted Account Scope Aliases (JSON)",
        "insert_after": "cost_center",
        "no_copy": 1,
    },
    {
        "fieldname": "supplier_scope",
        "fieldtype": "Small Text",
        "label": "Trusted Supplier Scope Aliases (JSON)",
        "insert_after": "account_scope",
        "no_copy": 1,
    },
)

TRUSTED_DIMENSION_FIELDS = {
    "BOQ Header": PHASE1_BOQ_HEADER_FIELDS,
}


OWNER_MODULE = "construction"


class Phase1DimensionConflict(RuntimeError):
    """Raised when a required dimension field cannot be provisioned safely.

    A name collision with an unowned Custom Field, an incompatible existing
    Custom Field, or an incompatible native DocField is never overwritten:
    migration stops before mutating anything and leaves existing metadata and
    business values untouched.
    """


def _desired_field(field_def):
    desired = dict(field_def)
    desired.setdefault("module", OWNER_MODULE)
    return desired


def _field_attr(field, key, default=None):
    if hasattr(field, "get"):
        try:
            return field.get(key, default)
        except Exception:
            pass
    return getattr(field, key, default)


def _native_field(meta, fieldname):
    for field in getattr(meta, "fields", None) or ():
        if _field_attr(field, "fieldname") == fieldname:
            return field
    return None


def _fieldtype_compatible(existing_type, desired):
    return str(existing_type or "") == str(desired.get("fieldtype") or "")


def _options_compatible(existing_options, desired):
    if str(desired.get("fieldtype") or "") != "Link":
        return True
    return str(existing_options or "") == str(desired.get("options") or "")


def _assert_custom_field_safe(doc, doctype, desired):
    doc_dt = getattr(doc, "dt", None)
    doc_fieldname = getattr(doc, "fieldname", None)
    if doc_dt not in (None, doctype) or doc_fieldname not in (None, desired["fieldname"]):
        raise Phase1DimensionConflict(
            f"Ambiguous Custom Field identity for {doctype}.{desired['fieldname']}: "
            f"existing dt={doc_dt!r} fieldname={doc_fieldname!r}."
        )
    owner = getattr(doc, "module", None)
    if owner != OWNER_MODULE:
        raise Phase1DimensionConflict(
            f"Custom Field {doctype}.{desired['fieldname']} is not owned by "
            f"{OWNER_MODULE} (module={owner!r}); refusing to overwrite it."
        )
    existing_type = getattr(doc, "fieldtype", None)
    if not _fieldtype_compatible(existing_type, desired):
        raise Phase1DimensionConflict(
            f"Custom Field {doctype}.{desired['fieldname']} type mismatch: "
            f"existing {existing_type!r}, required {desired.get('fieldtype')!r}."
        )
    existing_options = getattr(doc, "options", None)
    if not _options_compatible(existing_options, desired):
        raise Phase1DimensionConflict(
            f"Custom Field {doctype}.{desired['fieldname']} options mismatch: "
            f"existing {existing_options!r}, required {desired.get('options')!r}."
        )


def _plan_dimension_field(doctype, field_def):
    """Inspect one required field without mutating anything.

    Returns ``(action, target)`` where action is one of ``create``,
    ``update``, ``native`` or ``unchanged``. Raises
    ``Phase1DimensionConflict`` on any unsafe collision.
    """
    desired = _desired_field(field_def)
    fieldname = desired["fieldname"]
    existing = frappe_db_value(doctype, fieldname)
    if existing:
        doc = frappe_get_custom_field(existing)
        _assert_custom_field_safe(doc, doctype, desired)
        changed = any(getattr(doc, key, None) != value for key, value in desired.items())
        return ("update" if changed else "unchanged"), doc

    meta = None
    try:
        import frappe

        meta = frappe.get_meta(doctype, cached=False)
    except Exception:
        meta = None
    if meta is not None and meta.has_field(fieldname):
        native = _native_field(meta, fieldname)
        if native is None:
            raise Phase1DimensionConflict(
                f"DocType {doctype} reports native field {fieldname} but metadata cannot be inspected."
            )
        existing_type = _field_attr(native, "fieldtype")
        existing_options = _field_attr(native, "options")
        if not _fieldtype_compatible(existing_type, desired) or not _options_compatible(
            existing_options, desired
        ):
            raise Phase1DimensionConflict(
                f"Native field {doctype}.{fieldname} is incompatible "
                f"(fieldtype={existing_type!r}, options={existing_options!r}); "
                f"required fieldtype={desired.get('fieldtype')!r}, options={desired.get('options')!r}."
            )
        return "native", native
    return "create", desired


def _sync_custom_field(doctype, field_def, create_custom_field):
    """Create/update one app-owned field after ownership/type verification."""
    desired = _desired_field(field_def)
    action, target = _plan_dimension_field(doctype, field_def)
    if action == "native":
        return "native"
    if action == "unchanged":
        return "custom"
    if action == "create":
        create_custom_field(doctype, target, ignore_validate=True)
        return "custom"
    doc = target
    for key, value in desired.items():
        if getattr(doc, key, None) != value:
            setattr(doc, key, value)
    doc.save(ignore_permissions=True)
    return "custom"


def frappe_db_value(doctype, fieldname):
    import frappe

    return frappe.db.get_value("Custom Field", {"dt": doctype, "fieldname": fieldname}, "name")


def frappe_get_custom_field(name):
    import frappe

    return frappe.get_doc("Custom Field", name)


def ensure_phase1_dimensions(commit: bool = False):
    """Idempotently provision permanent trusted dimension fields.

    Safe to run on every migrate/after_install:
      * only construction-owned Custom Fields are created/updated;
      * existing customisations and values are preserved;
      * existing DocType-native fields with the same name are left alone;
      * no business values are fabricated/backfilled.
    Returns a sanitized summary of provisioned columns.
    """
    import frappe

    if not frappe.db.exists("DocType", "Custom Field"):
        return {"provisioned": False, "reason": "custom_field_doctype_missing", "columns": []}

    from frappe.custom.doctype.custom_field.custom_field import create_custom_field

    # Preflight every required field before creating or saving anything so a
    # collision stops migration without partial mutation.
    plans = []
    for doctype, fields in TRUSTED_DIMENSION_FIELDS.items():
        if not frappe.db.exists("DocType", doctype):
            continue
        for field_def in fields:
            action, target = _plan_dimension_field(doctype, field_def)
            plans.append((doctype, field_def, action, target))

    provisioned = []
    for doctype, field_def, action, _target in plans:
        fieldname = field_def["fieldname"]
        if action == "native":
            provisioned.append(f"{doctype}.{fieldname}:native")
            continue
        _sync_custom_field(doctype, field_def.copy(), create_custom_field)
        frappe.clear_cache(doctype=doctype)
        provisioned.append(f"{doctype}.{fieldname}:custom")
    if commit:
        # nosemgrep: frappe-manual-commit -- explicit caller opt-in commit=True; migrate/install callers pass commit=False
        frappe.db.commit()
    return {"provisioned": True, "columns": provisioned}
