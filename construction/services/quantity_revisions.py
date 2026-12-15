import hashlib
import os
from contextlib import contextmanager
from contextvars import ContextVar

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime

from construction.services.boq_operational import recompute_item_stage_reconciliation
from construction.services.boq_pricing import positive_factor
from construction.services.boq_transactions import (
    current_boq_sql,
    lock_boq_header,
    lock_boq_item_header,
    read_boq_totals,
    rebuild_boq_structure_tree_locked,
)
from construction.services.boq_valuation import (
    RATE_BASIS_UNCHANGED,
    RATE_BASIS_WHOLE,
    compute_revision_valuation,
)
from construction.services.feature_flags import is_enabled

APPROVED_STATUS = "Approved"
GOVERNMENT_DRAWING_ROLES = frozenset({"Project Manager", "Construction Owner"})
_baseline_header = ContextVar("boq_baseline_header", default=None)
_new_projection = ContextVar("boq_new_approval_projection", default=None)
_scope_projection = ContextVar("boq_scope_approval_projection", default=None)


def _normalize_key_part(value):
    return " ".join(str(value or "").strip().lower().split())


def derive_instruction_key(
    *,
    source_instruction_key=None,
    parent_structure=None,
    drawing_no=None,
    drawing_revision=None,
    authority_approval_ref=None,
    instruction_line_no=None,
    title=None,
):
    """Return an explicit or deterministic canonical instruction-line identity."""
    explicit = (source_instruction_key or "").strip()
    if explicit:
        return explicit
    line_part = _normalize_key_part(instruction_line_no) or _normalize_key_part(title)
    parts = [
        _normalize_key_part(parent_structure),
        _normalize_key_part(drawing_no),
        _normalize_key_part(drawing_revision),
        _normalize_key_part(authority_approval_ref),
        line_part,
    ]
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:24]
    return f"dwg-auto:{digest}"


def enforce_government_drawing_authority(boq_header, *, require_item_create=False):
    """Enforce rollout flag, contract mode, Locked status, PM/Owner role, and project scope.

    Used consistently by BOTH direct BOQ Quantity Revision writes and
    ``create_new_drawing_work_item``. Plain System Manager without Project Manager
    or Construction Owner is NOT admitted.
    """
    from construction.api.scope_context_api import get_user_scope_context

    if not is_enabled("enable_stage_plan_revisions"):
        frappe.throw(
            _("Government drawing and stage plan revisions are disabled in Construction Settings."),
            frappe.ValidationError,
        )

    header = frappe.db.get_value(
        "BOQ Header", boq_header, ["name", "project", "status", "contract_mode"], as_dict=True
    )
    if not header:
        frappe.throw(_("BOQ Header {0} does not exist.").format(boq_header), frappe.DoesNotExistError)
    if header.status != "Locked":
        frappe.throw(
            _("Drawing revisions and new drawing work items require a Locked BOQ Header."),
            frappe.ValidationError,
        )
    if header.contract_mode != "Government Direct (Indicative BOQ)":
        frappe.throw(
            _(
                "Drawing revisions and new drawing work items require Contract Mode 'Government Direct (Indicative BOQ)'."
            ),
            frappe.ValidationError,
        )

    user = frappe.session.user
    if user != "Administrator":
        roles = set(frappe.get_roles(user))
        if not roles.intersection(GOVERNMENT_DRAWING_ROLES):
            frappe.throw(
                _("Only Project Manager or Construction Owner may record government drawing revisions."),
                frappe.PermissionError,
            )
        frappe.has_permission("BOQ Header", "write", doc=boq_header, throw=True)
        if require_item_create:
            frappe.has_permission("BOQ Item", "create", throw=True)

        scope = get_user_scope_context(user)
        try:
            scope_enabled = bool(
                frappe.db.get_single_value("Construction Settings", "enable_scope_context") or False
            )
        except Exception:
            scope_enabled = False

        if scope_enabled:
            if not scope or not (scope.company or scope.project):
                frappe.throw(
                    _("An active project Scope Context is required for drawing revisions."),
                    frappe.PermissionError,
                )
            if scope.project and scope.project != header.project:
                frappe.throw(
                    _("BOQ Header Project '{0}' is outside your active Scope Context '{1}'.").format(
                        header.project, scope.project
                    ),
                    frappe.PermissionError,
                )
            if scope.company and header.project:
                proj_company = frappe.db.get_value("Project", header.project, "company")
                if proj_company and proj_company != scope.company:
                    frappe.throw(
                        _("BOQ Header Project '{0}' is outside your active Company Scope '{1}'.").format(
                            header.project, scope.company
                        ),
                        frappe.PermissionError,
                    )
        elif scope and scope.project and scope.project != header.project:
            frappe.throw(
                _("BOQ Header Project '{0}' is outside your active Scope Context '{1}'.").format(
                    header.project, scope.project
                ),
                frappe.PermissionError,
            )

    return header


@contextmanager
def _baseline_creation(boq_header):
    token = _baseline_header.set(boq_header)
    try:
        yield
    finally:
        _baseline_header.reset(token)


def _is_baseline_creation(boq_header):
    return _baseline_header.get() == boq_header


def _project_new_approval(revision):
    """Called only by the document's first commercial approval lifecycle, never an RPC."""
    token = _new_projection.set(revision.name)
    try:
        apply_approved_revision(revision)
    finally:
        _new_projection.reset(token)


def _project_scope_approval(revision):
    """Project scope-only approval (e.g. Pending Pricing drawing revision) without touching recognized value."""
    token = _scope_projection.set(revision.name)
    try:
        apply_scope_approved_revision(revision)
    finally:
        _scope_projection.reset(token)


def compute_file_sha256(file_doc):
    """Return the stable SHA-256 hex digest of a verified File attachment's raw bytes."""
    file_path = file_doc.get_full_path()
    if not file_path or not os.path.exists(file_path):
        frappe.throw(
            _("Supporting document file content could not be found on the server."),
            frappe.ValidationError,
        )
    digest = hashlib.sha256()
    with open(file_path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_private_pdf_attachment(
    file_ref,
    attached_doctype,
    attached_name,
    *,
    require_present=False,
    allow_header_or_unattached=False,
    allowed_parents=None,
    label=None,
):
    """Validate that ``file_ref`` is a private, readable, structurally valid PDF attached to an allowed BOQ doc."""
    label = label or _("Supporting document")
    doc_str = str(file_ref or "").strip()
    if not doc_str:
        if require_present:
            frappe.throw(_("{0} (private PDF) is required.").format(label), frappe.ValidationError)
        return None

    valid_parents = set(allowed_parents or ())
    if attached_doctype and attached_name:
        valid_parents.add((attached_doctype, attached_name))

    file_name = None
    if attached_doctype and attached_name:
        if frappe.db.exists(
            "File",
            {"name": doc_str, "attached_to_doctype": attached_doctype, "attached_to_name": attached_name},
        ):
            file_name = doc_str
        elif frappe.db.exists(
            "File",
            {"file_url": doc_str, "attached_to_doctype": attached_doctype, "attached_to_name": attached_name},
        ):
            file_name = frappe.db.get_value(
                "File",
                {
                    "file_url": doc_str,
                    "attached_to_doctype": attached_doctype,
                    "attached_to_name": attached_name,
                },
                "name",
            )

    if not file_name:
        for parent_dt, parent_dn in valid_parents:
            if not (parent_dt and parent_dn):
                continue
            if frappe.db.exists(
                "File",
                {"name": doc_str, "attached_to_doctype": parent_dt, "attached_to_name": parent_dn},
            ):
                file_name = doc_str
                break
            match_name = frappe.db.get_value(
                "File",
                {"file_url": doc_str, "attached_to_doctype": parent_dt, "attached_to_name": parent_dn},
                "name",
            )
            if match_name:
                file_name = match_name
                break

    if not file_name:
        if frappe.db.exists("File", doc_str):
            file_name = doc_str
        elif frappe.db.exists("File", {"file_url": doc_str}):
            file_name = frappe.db.get_value("File", {"file_url": doc_str}, "name")

    if not file_name:
        frappe.throw(
            _("{0} '{1}' is not a registered File attachment.").format(label, doc_str),
            frappe.ValidationError,
        )

    file_doc = frappe.get_doc("File", file_name)
    if not file_doc.is_private:
        frappe.throw(
            _("{0} must be a private file. Mark the attachment private and retry.").format(label),
            frappe.ValidationError,
        )
    if not str(file_doc.file_name or "").lower().endswith(".pdf") and not doc_str.lower().endswith(".pdf"):
        frappe.throw(_("{0} must be a PDF file (.pdf).").format(label), frappe.ValidationError)

    file_parent = (file_doc.attached_to_doctype or "", file_doc.attached_to_name or "")
    is_unattached = not file_parent[0] and not file_parent[1]
    if is_unattached:
        if not allow_header_or_unattached:
            frappe.throw(
                _("{0} '{1}' must be attached to the target BOQ document.").format(label, doc_str),
                frappe.PermissionError,
            )
    elif valid_parents and file_parent not in valid_parents:
        frappe.throw(
            _("{0} '{1}' is not attached to an authorized BOQ document.").format(label, doc_str),
            frappe.PermissionError,
        )

    frappe.has_permission("File", "read", doc=file_doc, throw=True)
    file_path = file_doc.get_full_path()
    if not os.path.exists(file_path):
        frappe.throw(
            _("{0} file content could not be found on the server.").format(label), frappe.ValidationError
        )

    try:
        with open(file_path, "rb") as handle:
            if not handle.read(5).startswith(b"%PDF-"):
                frappe.throw(
                    _("Invalid PDF file: Missing %PDF- file signature header."),
                    frappe.ValidationError,
                )
        from pypdf import PdfReader

        reader = PdfReader(file_path)
        if len(reader.pages) < 1:
            frappe.throw(_("Invalid PDF file: PDF document contains no pages."), frappe.ValidationError)
    except Exception as exc:
        if isinstance(exc, frappe.ValidationError | frappe.PermissionError):
            raise
        frappe.throw(
            _("Failed to verify PDF attachment structure: {0}").format(str(exc)), frappe.ValidationError
        )

    return file_doc


def compute_reduction_exposure(boq_item):
    """Return executed quantity and open Purchase Order exposure for a BOQ Item."""
    stage_sum = flt(
        frappe.db.sql(
            "SELECT COALESCE(SUM(measured_executed_qty), 0) FROM `tabBOQ Item Stage` WHERE boq_item = %s",
            (boq_item,),
        )[0][0]
    )
    item_exec = flt(frappe.db.get_value("BOQ Item", boq_item, "quantity_executed") or 0)
    executed_qty = max(stage_sum, item_exec)

    open_po_exposure = False
    if frappe.db.exists("DocType", "Purchase Order Item") and frappe.get_meta(
        "Purchase Order Item"
    ).has_field("boq_item"):
        po_rows = frappe.db.sql(
            """
            SELECT poi.name
            FROM `tabPurchase Order Item` poi
            INNER JOIN `tabPurchase Order` po ON po.name = poi.parent
            WHERE poi.boq_item = %s
              AND po.docstatus = 1
              AND COALESCE(po.status, '') NOT IN ('Closed', 'Cancelled', 'Completed')
            LIMIT 1
            """,
            (boq_item,),
        )
        open_po_exposure = bool(po_rows)

    return {"executed_qty": executed_qty, "open_po_exposure": open_po_exposure}


def create_lock_baseline(boq_header):
    """Create baseline quantity revisions for all contract BOQ Items under a header.

    Idempotent & savepoint-atomic: creates missing per-item Original Lock revisions
    even if individual items had pre-lock approved revisions, while preserving those
    prior approved commercial projections and skipping variation items.
    """
    lock_boq_header(boq_header)
    has_var_col = frappe.db.has_column("BOQ Item", "is_variation_item")
    items_query = (
        "SELECT name, structure, quantity, contract_unit_price, factor, "
        "last_quantity_revision, is_variation_item "
        "FROM `tabBOQ Item` WHERE boq_header = %s AND docstatus < 2 ORDER BY name FOR UPDATE NOWAIT"
        if has_var_col
        else "SELECT name, structure, quantity, contract_unit_price, factor, "
        "last_quantity_revision FROM `tabBOQ Item` WHERE boq_header = %s AND docstatus < 2 ORDER BY name FOR UPDATE NOWAIT"
    )
    all_items = current_boq_sql(items_query, boq_header, as_dict=True)

    if not all_items:
        frappe.log_error(f"No BOQ Items found for header {boq_header}", "create_lock_baseline")
        return {"success": False, "message": "No BOQ Items found", "created": 0}

    contract_items = [it for it in all_items if not cint(it.get("is_variation_item"))]
    if not contract_items:
        frappe.log_error(f"No contract BOQ Items found for header {boq_header}", "create_lock_baseline")
        return {"success": False, "message": "No BOQ Items found", "created": 0}

    existing_baselines = set(
        current_boq_sql(
            "SELECT boq_item FROM `tabBOQ Quantity Revision` "
            "WHERE boq_header = %s AND revision_type = 'Original Lock' FOR UPDATE NOWAIT",
            boq_header,
            pluck="boq_item",
        )
        or ()
    )
    missing_items = [it for it in contract_items if it.name not in existing_baselines]
    if not missing_items:
        return {"success": True, "message": "Baseline already exists.", "created": 0}

    items_with_prior_approval = set(
        current_boq_sql(
            "SELECT DISTINCT boq_item FROM `tabBOQ Quantity Revision` "
            "WHERE boq_header = %s AND status = 'Approved' AND revision_type != 'Original Lock' "
            "FOR UPDATE NOWAIT",
            boq_header,
            pluck="boq_item",
        )
        or ()
    )

    has_bands_col = frappe.db.has_column("BOQ Item", "current_rate_bands_json")
    has_val_col = frappe.db.has_column("BOQ Item", "current_revised_value")
    save_point = f"lock_baseline_{frappe.generate_hash(length=8)}"
    frappe.db.savepoint(save_point)
    try:
        created = 0
        for item in missing_items:
            factor = positive_factor(item.factor)
            val = compute_revision_valuation(
                original_qty=item.quantity,
                previous_qty=0,
                revised_qty=item.quantity,
                contract_unit_price=item.contract_unit_price,
                previous_unit_price=0,
                revised_unit_price=item.contract_unit_price,
                factor=factor,
                rate_application_basis=RATE_BASIS_WHOLE,
            )

            has_prior_approval = item.name in items_with_prior_approval
            if has_prior_approval:
                updates = {"original_qty": item.quantity}
            else:
                updates = {
                    "original_qty": item.quantity,
                    "current_revised_qty": item.quantity,
                    "current_revised_unit_price": item.contract_unit_price,
                }
                if has_val_col:
                    updates["current_revised_value"] = float(val["revised_value"])
                if has_bands_col:
                    updates["current_rate_bands_json"] = val["bands_json"]

            frappe.db.set_value("BOQ Item", item.name, updates, update_modified=False)

            revision = frappe.get_doc(
                {
                    "doctype": "BOQ Quantity Revision",
                    "boq_header": boq_header,
                    "boq_structure": item.structure,
                    "boq_item": item.name,
                    "revision_source_type": "Original Lock",
                    "revision_date": frappe.utils.nowdate(),
                    "effective_date": frappe.utils.nowdate(),
                    "revision_type": "Original Lock",
                    "scope_status": "Scope Approved",
                    "pricing_status": "Not Required",
                    "previous_qty": 0,
                    "revised_qty": item.quantity,
                    "contract_unit_price": item.contract_unit_price,
                    "revised_unit_price": item.contract_unit_price,
                    "rate_application_basis": RATE_BASIS_WHOLE,
                    "status": "Approved",
                    "scope_approved_by": frappe.session.user,
                    "scope_approved_on": frappe.utils.now(),
                    "approved_by": frappe.session.user,
                    "approved_on": frappe.utils.now(),
                }
            )
            if has_prior_approval:
                revision.flags.skip_baseline_projection = True
            with _baseline_creation(boq_header):
                revision.insert(ignore_permissions=True)

            if not has_prior_approval:
                frappe.db.set_value(
                    "BOQ Item",
                    item.name,
                    "last_quantity_revision",
                    revision.name,
                    update_modified=False,
                )
            recompute_item_stage_reconciliation(item.name)
            created += 1

        update_boq_header_totals(boq_header)
        return {"success": True, "created": created}
    except Exception:
        frappe.db.rollback(save_point=save_point)
        raise


def get_current_qty(boq_item):
    """Return the current approved quantity for a BOQ Item."""
    return flt(frappe.db.get_value("BOQ Item", boq_item, "current_revised_qty"))


def get_current_unit_price(boq_item):
    """Return the current approved unit price for a BOQ Item."""
    return flt(frappe.db.get_value("BOQ Item", boq_item, "current_revised_unit_price"))


def create_quantity_revision(
    boq_item,
    previous_qty,
    revised_qty,
    contract_unit_price,
    revised_unit_price,
    variation_order=None,
    reason=None,
    rate_change_justification=None,
    owner_refs=None,
    status="Draft",
    *,
    revision_source_type=None,
    drawing_no=None,
    drawing_revision=None,
    supersedes_drawing_revision=None,
    authority_name=None,
    authority_approval_ref=None,
    authority_approval_date=None,
    effective_date=None,
    effective_qty=None,
    supporting_document=None,
    supporting_document_sha256=None,
    planned_execution_node=None,
    scope_status=None,
    pricing_status=None,
    rate_application_basis=None,
    rate_threshold_qty=0,
    source_instruction_key=None,
    revision_type=None,
):
    """Create a new BOQ Quantity Revision record."""
    item = frappe.db.get_value("BOQ Item", boq_item, ["boq_header", "structure"], as_dict=True)
    if not item:
        frappe.throw(_("BOQ Item {0} does not exist.").format(boq_item))

    resolved_source = revision_source_type or (
        "Variation Order" if variation_order else "Standalone Correction"
    )
    resolved_scope = scope_status or ("Scope Approved" if status == "Approved" else "Draft")
    resolved_pricing = pricing_status or (
        "Commercially Approved"
        if (status == "Approved" and abs(flt(revised_unit_price) - flt(contract_unit_price)) > 0.000001)
        else "Not Required"
    )

    payload = {
        "doctype": "BOQ Quantity Revision",
        "boq_header": item.boq_header,
        "boq_structure": item.structure,
        "boq_item": boq_item,
        "variation_order": variation_order,
        "revision_source_type": resolved_source,
        "source_instruction_key": source_instruction_key,
        "drawing_no": drawing_no,
        "drawing_revision": drawing_revision,
        "supersedes_drawing_revision": supersedes_drawing_revision,
        "authority_name": authority_name,
        "authority_approval_ref": authority_approval_ref,
        "authority_approval_date": authority_approval_date,
        "supporting_document": supporting_document,
        "supporting_document_sha256": supporting_document_sha256,
        "planned_execution_node": planned_execution_node,
        "revision_date": frappe.utils.nowdate(),
        "effective_date": effective_date or frappe.utils.nowdate(),
        "revision_type": revision_type or "Increase Within 25%",
        "scope_status": resolved_scope,
        "pricing_status": resolved_pricing,
        "previous_qty": previous_qty,
        "revised_qty": revised_qty,
        "contract_unit_price": contract_unit_price,
        "revised_unit_price": revised_unit_price,
        "rate_application_basis": rate_application_basis or RATE_BASIS_UNCHANGED,
        "rate_threshold_qty": rate_threshold_qty or 0,
        "effective_qty": effective_qty,
        "status": status,
        "reason": reason,
        "rate_change_justification": rate_change_justification,
    }
    revision = frappe.get_doc(payload)

    if owner_refs:
        revision.owner_page = owner_refs.get("owner_page")
        revision.owner_ref_no = owner_refs.get("owner_ref_no")
        revision.owner_file_ref = owner_refs.get("owner_file_ref")

    revision.insert(ignore_permissions=True)
    return revision


def approve_quantity_revision(revision_name):
    """Approve a quantity revision commercially and apply it to the BOQ Item."""
    revision = frappe.get_doc("BOQ Quantity Revision", revision_name, for_update=True)

    if revision.status == APPROVED_STATUS:
        return {"success": True, "message": "Already approved."}

    if revision.get("pricing_status") == "Pending Pricing":
        revision.pricing_status = "Commercially Approved"
    revision.scope_status = "Scope Approved"
    revision.status = APPROVED_STATUS
    revision.approved_by = frappe.session.user
    revision.approved_on = frappe.utils.now()
    revision.save(ignore_permissions=True)

    apply_approved_revision(revision)
    return {"success": True, "revision": revision.name}


def apply_scope_approved_revision(revision):
    """Project a scope-approved (Pending Pricing) revision via revision provenance.

    Contributes ZERO new recognized commercial value; preserves previously approved
    current_revised_qty and current_revised_value until commercial approval.
    Delegates ``last_scope_revision`` and ``drawing_revised_qty`` strictly to
    ``recompute_item_stage_reconciliation`` so future-effective revisions never
    take effect early and newer scope revisions are never overwritten.
    """
    actual_header = lock_boq_item_header(revision.boq_item)
    if actual_header != revision.boq_header:
        frappe.throw(_("Revision BOQ Header does not match its item."))

    if _scope_projection.get() != revision.name:
        return

    updates = {}
    if (
        frappe.db.has_column("BOQ Item", "pricing_status")
        and revision.get("pricing_status") == "Pending Pricing"
    ):
        item_pricing = frappe.db.get_value("BOQ Item", revision.boq_item, "pricing_status")
        if item_pricing in (None, "", "Pending Pricing"):
            updates["pricing_status"] = "Pending Pricing"
    if updates:
        frappe.db.set_value("BOQ Item", revision.boq_item, updates, update_modified=False)

    recompute_item_stage_reconciliation(revision.boq_item)


def apply_approved_revision(revision):
    """Apply an approved revision to update BOQ Item current quantities, banded valuation, and rollups.

    Does NOT blindly overwrite ``drawing_revised_qty``; delegates planning-target
    provenance to ``recompute_item_stage_reconciliation`` so newer approved scope
    and future effective dates are always respected.
    """
    actual_header = lock_boq_item_header(revision.boq_item)
    if actual_header != revision.boq_header:
        frappe.throw(_("Revision BOQ Header does not match its item."))

    cols = [
        "status",
        "boq_item",
        "boq_header",
        "revised_qty",
        "revised_unit_price",
        "revised_value",
        "revision_type",
        "approved_on",
        "creation",
    ]
    if frappe.db.has_column("BOQ Quantity Revision", "rate_bands_json"):
        cols.append("rate_bands_json")
    if frappe.db.has_column("BOQ Quantity Revision", "pricing_status"):
        cols.append("pricing_status")

    stored = current_boq_sql(
        f"""SELECT {", ".join(cols)}
        FROM `tabBOQ Quantity Revision` WHERE name = %s FOR UPDATE NOWAIT""",
        revision.name,
        as_dict=True,
    )
    if not stored or stored[0].status != APPROVED_STATUS:
        frappe.throw(_("Only an approved revision can change current BOQ quantities."))
    evidence = stored[0]
    if evidence.boq_item != revision.boq_item or evidence.boq_header != actual_header:
        frappe.throw(_("Revision identity does not match its stored approval."))
    pointer = current_boq_sql(
        "SELECT last_quantity_revision FROM `tabBOQ Item` WHERE name = %s FOR UPDATE NOWAIT",
        revision.boq_item,
    )[0][0]
    if _new_projection.get() != revision.name:
        if pointer != revision.name:
            frappe.throw(_("Historical approval cannot be reapplied. Create a new correction revision."))
        return
    if pointer and pointer != revision.name and evidence.get("revision_type") != "Original Lock":
        pointer_rev = current_boq_sql(
            "SELECT name, revision_type, approved_on, creation "
            "FROM `tabBOQ Quantity Revision` WHERE name = %s FOR UPDATE NOWAIT",
            pointer,
            as_dict=True,
        )
        if pointer_rev and pointer_rev[0].revision_type != "Original Lock" and evidence.get("creation"):
            ptr_ts = get_datetime(pointer_rev[0].approved_on or pointer_rev[0].creation)
            ptr_created = get_datetime(pointer_rev[0].creation)
            ev_created = get_datetime(evidence.creation)
            if ptr_ts > ev_created or ptr_created > ev_created:
                frappe.throw(
                    _("Historical approval cannot be reapplied. Create a new correction revision."),
                    frappe.ValidationError,
                )

    updates = {
        "current_revised_qty": evidence.revised_qty,
        "current_revised_unit_price": evidence.revised_unit_price,
        "last_quantity_revision": revision.name,
    }
    if frappe.db.has_column("BOQ Item", "current_revised_value"):
        updates["current_revised_value"] = flt(evidence.revised_value)
    if frappe.db.has_column("BOQ Item", "current_rate_bands_json"):
        updates["current_rate_bands_json"] = evidence.get("rate_bands_json") or ""
    if frappe.db.has_column("BOQ Item", "pricing_status"):
        updates["pricing_status"] = (
            "Commercially Approved"
            if evidence.get("pricing_status") == "Commercially Approved"
            else "Contract Priced"
        )

    frappe.db.set_value("BOQ Item", revision.boq_item, updates, update_modified=False)
    recompute_item_stage_reconciliation(revision.boq_item)
    update_boq_header_totals(revision.boq_header)


def create_variation_item_revision(
    boq_item,
    quantity,
    unit_price,
    variation_order,
    owner_refs=None,
    rate_change_justification=None,
    source_instruction_key=None,
):
    """Shortcut for creating an approved New Variation Item revision (previous_qty = 0)."""
    return create_quantity_revision(
        boq_item=boq_item,
        previous_qty=0,
        revised_qty=quantity,
        contract_unit_price=0,
        revised_unit_price=unit_price,
        variation_order=variation_order,
        owner_refs=owner_refs,
        status="Approved",
        revision_source_type="Variation Order",
        scope_status="Scope Approved",
        pricing_status="Commercially Approved",
        rate_application_basis=RATE_BASIS_WHOLE,
        rate_change_justification=rate_change_justification,
        source_instruction_key=source_instruction_key,
        revision_type="New Variation Item",
    )


def _check_existing_drawing_payload_conflicts(
    existing_rev,
    *,
    dedup_key,
    parent_structure,
    title,
    unit,
    quantity,
    drawing_no,
    drawing_revision,
    authority_approval_ref,
    authority_approval_date,
    effective_date,
    planned_execution_node,
    incoming_pdf_sha256,
):
    """Reject a retry on an existing instruction identity when any substantive field conflicts.

    Compares requested execution location and content-addressed evidence identity (SHA-256)
    against the original registration so copying a PDF onto the revision never causes an
    identical retry to fail, while location or evidence conflicts are strictly rejected.
    """
    from frappe.utils import getdate

    existing_struct = (
        frappe.db.get_value(
            "BOQ Structure",
            existing_rev.boq_structure,
            ["parent_structure", "title"],
            as_dict=True,
        )
        or frappe._dict()
    )
    item_fields = ["unit"]
    if frappe.db.has_column("BOQ Item", "planned_execution_node"):
        item_fields.append("planned_execution_node")
    existing_item = (
        frappe.db.get_value(
            "BOQ Item",
            existing_rev.boq_item,
            item_fields,
            as_dict=True,
        )
        or frappe._dict()
    )

    mismatches = []
    if (existing_struct.get("parent_structure") or "") != (parent_structure or ""):
        mismatches.append("parent_structure")
    if (existing_struct.get("title") or "").strip() != (title or "").strip():
        mismatches.append("title")
    if (existing_item.get("unit") or "").strip() != (unit or "").strip():
        mismatches.append("unit")
    if abs(flt(existing_rev.revised_qty) - flt(quantity)) > 0.0001:
        mismatches.append("quantity")
    if (existing_rev.get("drawing_no") or "").strip() != (drawing_no or "").strip():
        mismatches.append("drawing_no")
    if (existing_rev.get("drawing_revision") or "").strip() != (drawing_revision or "").strip():
        mismatches.append("drawing_revision")
    if (existing_rev.get("authority_approval_ref") or "").strip() != (authority_approval_ref or "").strip():
        mismatches.append("authority_approval_ref")

    existing_auth_date = (
        str(getdate(existing_rev.authority_approval_date))
        if existing_rev.get("authority_approval_date")
        else ""
    )
    incoming_auth_date = str(getdate(authority_approval_date)) if authority_approval_date else ""
    if existing_auth_date != incoming_auth_date:
        mismatches.append("authority_approval_date")

    if effective_date:
        existing_eff_date = (
            str(getdate(existing_rev.effective_date)) if existing_rev.get("effective_date") else ""
        )
        incoming_eff_date = str(getdate(effective_date))
        if existing_eff_date != incoming_eff_date:
            mismatches.append("effective_date")

    has_rev_node_col = frappe.db.has_column("BOQ Quantity Revision", "planned_execution_node")
    original_node = (
        existing_rev.get("planned_execution_node")
        if has_rev_node_col
        else existing_item.get("planned_execution_node")
    )
    if (original_node or "").strip() != (planned_execution_node or "").strip():
        mismatches.append("planned_execution_node")

    original_sha256 = (existing_rev.get("supporting_document_sha256") or "").strip().lower()
    if not original_sha256 and existing_rev.get("supporting_document"):
        existing_file_ref = existing_rev.supporting_document
        if frappe.db.exists("File", existing_file_ref):
            original_sha256 = compute_file_sha256(frappe.get_doc("File", existing_file_ref)).lower()
        else:
            file_by_url = frappe.db.get_value("File", {"file_url": existing_file_ref}, "name")
            if file_by_url:
                original_sha256 = compute_file_sha256(frappe.get_doc("File", file_by_url)).lower()
    if not original_sha256 or original_sha256 != (incoming_pdf_sha256 or "").strip().lower():
        mismatches.append("supporting_document")

    if mismatches:
        frappe.throw(
            _("Conflicting payload for existing drawing instruction '{0}' (revision {1}): {2}.").format(
                dedup_key, existing_rev.name, ", ".join(mismatches)
            ),
            frappe.ValidationError,
        )


def create_new_drawing_work_item(
    *,
    boq_header,
    parent_structure,
    title,
    unit,
    quantity,
    drawing_no=None,
    drawing_revision=None,
    authority_name=None,
    authority_approval_ref=None,
    authority_approval_date=None,
    effective_date=None,
    supporting_document=None,
    planned_execution_node=None,
    source_instruction_key=None,
    instruction_line_no=None,
    wbs_code=None,
    reason=None,
):
    """P1-Q3: Register an unpriced New Drawing Work Item on a Locked Government Direct BOQ.

    - Enforces rollout flag ``enable_stage_plan_revisions``, Locked + Government Direct mode,
      scoped Project Manager / Construction Owner authority, and dated private PDF evidence.
    - Derives a deterministic canonical instruction-line identity when ``source_instruction_key``
      is omitted; under header lock, validates retry evidence and compares execution location
      and evidence SHA-256 against the original registration before returning ``deduplicated=True``.
    - Initializes original_qty = 0, original_value = 0, current_revised_qty = 0,
      current_revised_value = 0, pricing_status = 'Pending Pricing', budget_status = 'Budget Pending',
      and lets ``recompute_item_stage_reconciliation`` project ``last_scope_revision`` and
      ``drawing_revised_qty`` strictly according to ``effective_date``.
    """
    from construction.construction.doctype.boq_item.boq_item import allow_boq_item_valuation_write

    if not boq_header or not parent_structure:
        frappe.throw(_("BOQ Header and Parent Structure are required."), frappe.ValidationError)
    if not (title or "").strip() or not (unit or "").strip():
        frappe.throw(_("Title and Unit are required for New Drawing Work Item."), frappe.ValidationError)
    if flt(quantity) <= 0:
        frappe.throw(_("New Drawing Work Item requires a positive quantity."), frappe.ValidationError)
    if not ((drawing_no or "").strip() or (authority_approval_ref or "").strip()):
        frappe.throw(
            _("New Drawing Work Item requires a Drawing No or Authority Approval Ref."),
            frappe.ValidationError,
        )
    if not (authority_approval_date or effective_date):
        frappe.throw(
            _("New Drawing Work Item requires an Authority Approval Date or Effective Date."),
            frappe.ValidationError,
        )

    lock_boq_header(boq_header)
    header = enforce_government_drawing_authority(boq_header, require_item_create=True)

    parent_row = frappe.db.get_value(
        "BOQ Structure", parent_structure, ["name", "boq_header", "is_group", "wbs_code"], as_dict=True
    )
    if not parent_row or parent_row.boq_header != boq_header or not parent_row.is_group:
        frappe.throw(
            _("Parent Structure must be a group node belonging to the selected BOQ Header."),
            frappe.ValidationError,
        )

    # Always resolve a deterministic instruction-line identity under header lock.
    dedup_key = derive_instruction_key(
        source_instruction_key=source_instruction_key,
        parent_structure=parent_structure,
        drawing_no=drawing_no,
        drawing_revision=drawing_revision,
        authority_approval_ref=authority_approval_ref,
        instruction_line_no=instruction_line_no,
        title=title,
    )
    existing_rev = []
    if frappe.db.has_column("BOQ Quantity Revision", "source_instruction_key"):
        rev_cols = [
            "name",
            "boq_item",
            "boq_structure",
            "revised_qty",
            "drawing_no",
            "drawing_revision",
            "authority_approval_ref",
            "authority_approval_date",
            "effective_date",
            "supporting_document",
        ]
        if frappe.db.has_column("BOQ Quantity Revision", "planned_execution_node"):
            rev_cols.append("planned_execution_node")
        if frappe.db.has_column("BOQ Quantity Revision", "supporting_document_sha256"):
            rev_cols.append("supporting_document_sha256")
        existing_rev = current_boq_sql(
            f"""
            SELECT {", ".join(rev_cols)}
            FROM `tabBOQ Quantity Revision`
            WHERE boq_header = %s
              AND source_instruction_key = %s
              AND status != 'Rejected'
              AND COALESCE(scope_status, 'Draft') != 'Rejected'
            LIMIT 1
            FOR UPDATE NOWAIT
            """,
            (boq_header, dedup_key),
            as_dict=True,
        )

    # Always validate incoming private PDF evidence under the header lock (including retries)
    allowed_pdf_parents = {("BOQ Header", boq_header)}
    if existing_rev:
        allowed_pdf_parents.add(("BOQ Quantity Revision", existing_rev[0].name))
        allowed_pdf_parents.add(("BOQ Item", existing_rev[0].boq_item))
    pdf_file = validate_private_pdf_attachment(
        supporting_document,
        None,
        None,
        require_present=True,
        allow_header_or_unattached=True,
        allowed_parents=allowed_pdf_parents,
        label=_("Approved drawing or instruction PDF"),
    )
    incoming_pdf_sha256 = compute_file_sha256(pdf_file)

    if existing_rev:
        _check_existing_drawing_payload_conflicts(
            existing_rev[0],
            dedup_key=dedup_key,
            parent_structure=parent_structure,
            title=title,
            unit=unit,
            quantity=quantity,
            drawing_no=drawing_no,
            drawing_revision=drawing_revision,
            authority_approval_ref=authority_approval_ref,
            authority_approval_date=authority_approval_date,
            effective_date=effective_date,
            planned_execution_node=planned_execution_node,
            incoming_pdf_sha256=incoming_pdf_sha256,
        )
        return {
            "success": True,
            "deduplicated": True,
            "boq_structure": existing_rev[0].boq_structure,
            "boq_item": existing_rev[0].boq_item,
            "revision": existing_rev[0].name,
        }

    save_point = f"new_dwg_item_{frappe.generate_hash(length=8)}"
    frappe.db.savepoint(save_point)
    try:
        resolved_wbs = (wbs_code or "").strip()
        if not resolved_wbs:
            prefix = f"{parent_row.wbs_code or '00'}.DWG"
            existing_codes = frappe.get_all(
                "BOQ Structure",
                filters={"boq_header": boq_header, "wbs_code": ("like", f"{prefix}-%")},
                pluck="wbs_code",
            )
            max_seq = 0
            for code in existing_codes:
                suffix = str(code or "").rsplit("-", 1)[-1]
                if suffix.isdigit():
                    max_seq = max(max_seq, int(suffix))
            resolved_wbs = f"{prefix}-{max_seq + 1:02d}"

        structure = frappe.new_doc("BOQ Structure")
        structure.flags.ignore_boq_status_for_variation = True
        structure.flags.ignore_wbs_generation = True
        structure.boq_header = boq_header
        structure.project = header.project
        structure.title = title.strip()
        structure.wbs_code = resolved_wbs
        structure.is_group = 0
        structure.is_variation_item = 1
        structure.parent_structure = parent_structure
        structure.import_mode = "Variation"
        structure.insert(ignore_permissions=True)

        item = frappe.get_doc("BOQ Item", {"structure": structure.name})
        item.flags.ignore_boq_status_for_variation = True
        item.is_variation_item = 1
        item.quantity = 0
        item.original_qty = 0
        item.current_revised_qty = 0
        item.current_revised_unit_price = 0
        item.current_revised_value = 0
        item.current_rate_bands_json = "[]"
        item.drawing_revised_qty = 0
        item.pricing_status = "Pending Pricing"
        item.budget_status = "Budget Pending"
        item.unit = unit.strip()
        item.contract_unit_price = 0
        item.import_mode = "Variation"
        with allow_boq_item_valuation_write(item.name):
            item.save(ignore_permissions=True)

        if planned_execution_node:
            from construction.services.execution_mapping import set_item_planned_execution_node

            set_item_planned_execution_node(
                item.name,
                execution_node=planned_execution_node,
                reason=_("Initial execution location for New Drawing Work Item"),
                expected_modified=str(item.modified),
            )

        # Create Draft revision first, then link private PDF attachment and scope-approve.
        revision = create_quantity_revision(
            boq_item=item.name,
            previous_qty=0,
            revised_qty=flt(quantity),
            contract_unit_price=0,
            revised_unit_price=0,
            reason=reason or _("New Drawing Work Item registered pending commercial pricing."),
            status="Draft",
            revision_source_type="Drawing Revision" if drawing_no else "Consultant Instruction",
            drawing_no=drawing_no,
            drawing_revision=drawing_revision,
            authority_name=authority_name,
            authority_approval_ref=authority_approval_ref,
            authority_approval_date=authority_approval_date,
            effective_date=effective_date or authority_approval_date or frappe.utils.nowdate(),
            supporting_document_sha256=incoming_pdf_sha256,
            planned_execution_node=(planned_execution_node or None),
            scope_status="Draft",
            pricing_status="Pending Pricing",
            source_instruction_key=dedup_key,
            revision_type="New Drawing Work Item",
        )

        # Register linked File attachment on the revision referencing the verified private PDF content
        if (
            pdf_file.attached_to_doctype == "BOQ Quantity Revision"
            and pdf_file.attached_to_name == revision.name
        ):
            rev_file_name = pdf_file.name
        else:
            with open(pdf_file.get_full_path(), "rb") as handle:
                content = handle.read()
            linked_file = frappe.get_doc(
                {
                    "doctype": "File",
                    "file_name": pdf_file.file_name,
                    "attached_to_doctype": "BOQ Quantity Revision",
                    "attached_to_name": revision.name,
                    "is_private": 1,
                    "content": content,
                }
            ).insert(ignore_permissions=True)
            rev_file_name = linked_file.name

        revision.supporting_document = rev_file_name
        revision.supporting_document_sha256 = incoming_pdf_sha256
        revision.scope_status = "Scope Approved"
        revision.save(ignore_permissions=True)

        rebuild_boq_structure_tree_locked()
        update_boq_header_totals(boq_header)

        return {
            "success": True,
            "deduplicated": False,
            "boq_structure": structure.name,
            "boq_item": item.name,
            "revision": revision.name,
            "source_instruction_key": dedup_key,
        }
    except Exception:
        frappe.db.rollback(save_point=save_point)
        raise


def update_boq_header_totals(boq_header):
    """Recompute BOQ Header total_revised_value, total_revised_budget_cost, and BOQ Structure rollups."""
    totals = read_boq_totals(boq_header)
    updates = {"total_revised_value": totals[3]}
    if frappe.db.has_column("BOQ Header", "total_revised_budget_cost") and len(totals) > 4:
        updates["total_revised_budget_cost"] = totals[4]
    frappe.db.set_value("BOQ Header", boq_header, updates, update_modified=False)
    header = frappe.get_doc("BOQ Header", boq_header)
    header.recalculate_structure_rollups()


def process_approved_vo_lines(vo):
    """Process all VO lines atomically on Client Approval.

    Idempotent: skips lines that already have created_quantity_revision.
    Two-pass design + savepoint ensures NO partial approval survives an error.
    """
    from construction.construction.doctype.variation_order.variation_order import (
        create_variation_structure_and_item,
    )

    if frappe.session.user != "Administrator":
        frappe.has_permission("Variation Order", "write", doc=vo, throw=True)

    lock_boq_header(vo.boq_header)

    existing_items = set()
    for line in vo.lines:
        if line.created_quantity_revision:
            continue
        if line.line_type in ("Quantity Change", "Omission"):
            if not line.boq_item:
                frappe.throw(
                    _("Row {0}: Linked BOQ Item is required for {1}.").format(line.idx, line.line_type)
                )
            if line.boq_item in existing_items:
                frappe.throw(
                    _(
                        "Duplicate BOQ Item '{0}' in Variation Order lines. Combine changes for one item into a single line."
                    ).format(line.boq_item),
                    frappe.ValidationError,
                )
            existing_items.add(line.boq_item)
    for item_name in sorted(existing_items):
        locked = current_boq_sql(
            "SELECT name, boq_header FROM `tabBOQ Item` WHERE name = %s FOR UPDATE NOWAIT",
            item_name,
            as_dict=True,
        )
        if not locked:
            frappe.throw(_("BOQ Item {0} not found.").format(item_name))
        if locked[0].boq_header != vo.boq_header:
            frappe.throw(_("Variation Order item belongs to another BOQ Header."))

    save_point = f"vo_approval_{frappe.generate_hash(length=8)}"
    frappe.db.savepoint(save_point)

    try:
        for line in vo.lines:
            if line.created_quantity_revision:
                continue

            instruction_key = f"VO:{vo.name}:{line.name}"

            if line.line_type == "New Item":
                if line.created_boq_item:
                    existing_rev = frappe.db.get_value(
                        "BOQ Quantity Revision",
                        {"variation_order": vo.name, "boq_item": line.created_boq_item},
                    )
                    if existing_rev:
                        line.db_set("created_quantity_revision", existing_rev, update_modified=False)
                        continue

                structure = create_variation_structure_and_item(vo, line)
                item_name = frappe.db.get_value("BOQ Item", {"structure": structure.name}, "name")

                new_item_updates = {
                    "original_qty": 0,
                    "current_revised_qty": line.revised_qty,
                    "current_revised_unit_price": line.revised_unit_price,
                }
                if frappe.db.has_column("BOQ Item", "budget_status"):
                    new_item_updates["budget_status"] = "Budget Pending"
                if frappe.db.has_column("BOQ Item", "pricing_status"):
                    new_item_updates["pricing_status"] = "Commercially Approved"
                frappe.db.set_value("BOQ Item", item_name, new_item_updates, update_modified=False)

                revision = create_variation_item_revision(
                    boq_item=item_name,
                    quantity=line.revised_qty,
                    unit_price=line.revised_unit_price,
                    variation_order=vo.name,
                    owner_refs={
                        "owner_page": line.owner_page,
                        "owner_ref_no": line.owner_ref_no,
                        "owner_file_ref": line.owner_file_ref,
                    },
                    rate_change_justification=line.rate_change_justification,
                    source_instruction_key=instruction_key,
                )

                line.db_set("created_boq_structure", structure.name, update_modified=False)
                line.db_set("created_boq_item", item_name, update_modified=False)
                line.db_set("created_quantity_revision", revision.name, update_modified=False)

            elif line.line_type in ("Quantity Change", "Omission"):
                existing_rev = frappe.db.get_value(
                    "BOQ Quantity Revision", {"variation_order": vo.name, "boq_item": line.boq_item}
                )
                if existing_rev:
                    line.db_set("created_quantity_revision", existing_rev, update_modified=False)
                    continue

                actual = frappe.db.sql(
                    "SELECT current_revised_qty, current_revised_unit_price, original_qty FROM `tabBOQ Item` WHERE name = %s FOR UPDATE",
                    line.boq_item,
                    as_dict=True,
                )[0]

                revision = create_quantity_revision(
                    boq_item=line.boq_item,
                    previous_qty=actual.current_revised_qty,
                    revised_qty=line.revised_qty,
                    contract_unit_price=actual.current_revised_unit_price,
                    revised_unit_price=line.revised_unit_price,
                    variation_order=vo.name,
                    reason=line.notes,
                    rate_change_justification=line.rate_change_justification,
                    status="Approved",
                    revision_source_type="Variation Order",
                    effective_date=vo.client_approval_date or vo.vo_date or frappe.utils.nowdate(),
                    scope_status="Scope Approved",
                    pricing_status=(
                        "Commercially Approved"
                        if (
                            line.line_type == "Quantity Change"
                            and (line.get("rate_application_basis") or RATE_BASIS_UNCHANGED)
                            != RATE_BASIS_UNCHANGED
                        )
                        else "Not Required"
                    ),
                    rate_application_basis=line.get("rate_application_basis") or RATE_BASIS_UNCHANGED,
                    rate_threshold_qty=line.get("rate_threshold_qty") or 0,
                    effective_qty=line.get("effective_qty"),
                    source_instruction_key=instruction_key,
                )

                apply_approved_revision(revision)
                line.db_set("created_quantity_revision", revision.name, update_modified=False)

        update_boq_header_totals(vo.boq_header)

    except Exception as exc:
        frappe.db.rollback(save_point=save_point)
        frappe.log_error(f"VO approval aborted and rolled back: {str(exc)}", "VO Approval")
        raise

    return {"success": True}


def apply_contract_scope_quantity_change(
    *,
    boq_item: str,
    delta_qty,
    effective_date,
    reason,
    exception_name: str,
):
    """Create and approve one signed contractual scope revision for FD-21 F2.

    Only the FD-21 atomic exception service calls this after it has resolved the
    FD-21 approval role, the F1 operating state and the signed unit deltas under
    the canonical lock order. The normal revision lifecycle, approver permission
    and BOQ Item/Header integrity checks still run unchanged.
    """
    from construction.services import location_plan_rules as plan_rules

    if not is_enabled("enable_stage_plan_revisions"):
        frappe.throw(
            _("Contractual scope changes require Stage Plan Revisions to be enabled."),
            frappe.ValidationError,
        )
    delta = plan_rules.decimal_2dp(delta_qty, "Contractual scope delta")
    if delta == plan_rules.ZERO:
        frappe.throw(_("A contractual scope revision requires a non-zero delta."), frappe.ValidationError)
    header = lock_boq_item_header(boq_item)
    header_rows = current_boq_sql(
        "SELECT `status` FROM `tabBOQ Header` WHERE `name` = %s FOR UPDATE WAIT 5",
        (header,),
        as_dict=True,
    )
    header_status = header_rows[0].get("status") if header_rows else None
    if header_status != "Locked":
        frappe.throw(_("Contractual scope changes require a Locked BOQ Header."), frappe.ValidationError)
    rows = current_boq_sql(
        "SELECT name, current_revised_qty, quantity, current_revised_unit_price, contract_unit_price "
        "FROM `tabBOQ Item` WHERE name = %s FOR UPDATE WAIT 5",
        (boq_item,),
        as_dict=True,
    )
    if not rows:
        frappe.throw(_("BOQ Item {0} does not exist.").format(boq_item), frappe.DoesNotExistError)
    item = rows[0]
    previous = plan_rules.database_2dp(
        item.current_revised_qty if item.current_revised_qty is not None else item.quantity,
        "Current BOQ Item quantity",
    )
    revised = (previous + delta).quantize(plan_rules.TWO_PLACES)
    if revised < plan_rules.ZERO:
        frappe.throw(
            _("The contractual scope revision would make the BOQ Item quantity negative."),
            frappe.ValidationError,
        )
    unit_price = (
        item.current_revised_unit_price
        if item.current_revised_unit_price is not None
        else item.contract_unit_price
    )
    revision = create_quantity_revision(
        boq_item=boq_item,
        previous_qty=float(previous),
        revised_qty=float(revised),
        contract_unit_price=flt(unit_price),
        revised_unit_price=flt(unit_price),
        reason=reason or _("FD-21 location unit exception"),
        status="Draft",
        revision_source_type="Standalone Correction",
        effective_date=str(effective_date)[:10],
    )
    approve_quantity_revision(revision.name)
    return {
        "revision": revision.name,
        "previous_qty": float(previous),
        "revised_qty": float(revised),
        "delta_qty": float(delta),
        "exception_name": exception_name,
    }
