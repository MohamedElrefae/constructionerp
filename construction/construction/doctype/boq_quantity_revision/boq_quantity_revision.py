from decimal import Decimal, InvalidOperation

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt

from construction.services.boq_pricing import number, positive_factor
from construction.services.boq_transactions import current_boq_sql, lock_boq_header
from construction.services.boq_valuation import (
    RATE_BASIS_UNCHANGED,
    RATE_BASIS_WHOLE,
    compute_revision_valuation,
)

DRAWING_SOURCE_TYPES = frozenset({"Drawing Revision", "Consultant Instruction"})
PRICING_ONLY_EDITABLE_FIELDS = frozenset(
    {
        "revised_unit_price",
        "rate_application_basis",
        "rate_threshold_qty",
        "effective_qty",
        "rate_change_justification",
        "pricing_status",
        "status",
        "previous_value",
        "revised_value",
        "delta_value",
        "rate_bands_json",
        "financial_rule_version",
        "approved_by",
        "approved_on",
        "reason",
        "modified",
        "modified_by",
    }
)


class BOQQuantityRevision(Document):
    # Scope approval freezes source, authority, evidence, effective date and quantity.
    # Commercial approval may then supply pricing on that exact scope version.
    SCOPE_FROZEN_FIELDS = (
        "boq_header",
        "boq_structure",
        "boq_item",
        "variation_order",
        "revision_source_type",
        "source_instruction_key",
        "drawing_no",
        "drawing_revision",
        "supersedes_drawing_revision",
        "authority_name",
        "authority_approval_ref",
        "authority_approval_date",
        "supporting_document",
        "supporting_document_sha256",
        "planned_execution_node",
        "revision_date",
        "effective_date",
        "previous_qty",
        "revised_qty",
        "delta_qty",
        "delta_from_contract_qty",
        "scope_status",
        "scope_approved_by",
        "scope_approved_on",
    )

    # Commercial approval freezes all evidence, derived amounts and attribution.
    APPROVAL_FROZEN_FIELDS = (
        "boq_header",
        "boq_structure",
        "boq_item",
        "variation_order",
        "revision_source_type",
        "source_instruction_key",
        "drawing_no",
        "drawing_revision",
        "supersedes_drawing_revision",
        "authority_name",
        "authority_approval_ref",
        "authority_approval_date",
        "supporting_document",
        "supporting_document_sha256",
        "planned_execution_node",
        "revision_date",
        "effective_date",
        "revision_type",
        "scope_status",
        "pricing_status",
        "previous_qty",
        "revised_qty",
        "delta_qty",
        "delta_from_contract_qty",
        "change_pct",
        "change_pct_from_contract",
        "rate_change_triggered",
        "contract_unit_price",
        "pricing_factor",
        "financial_rule_version",
        "rate_application_basis",
        "rate_threshold_qty",
        "effective_qty",
        "revised_unit_price",
        "previous_value",
        "revised_value",
        "delta_value",
        "rate_bands_json",
        "rate_change_justification",
        "reason",
        "owner_page",
        "owner_ref_no",
        "owner_file_ref",
        "status",
        "scope_approved_by",
        "scope_approved_on",
        "approved_by",
        "approved_on",
    )

    def validate(self):
        self.validate_approval_integrity()
        if self._previously_approved():
            # Re-saving unchanged history must not recompute it from a BOQ
            # Item whose baseline or current quantities may since have changed.
            return
        self.validate_scope_freeze_integrity()
        self.validate_new_revision_context()
        self.validate_computed_fields()
        self.compute_values()
        self.compute_revision_type()
        self.validate_revision_rules()

    def before_insert(self):
        if self.revision_type == "Original Lock":
            from construction.services.quantity_revisions import _is_baseline_creation

            if not _is_baseline_creation(self.boq_header):
                frappe.throw(_("Original Lock revisions are created only by the baseline service."))
        if not self.get("effective_date"):
            self.effective_date = self.revision_date or frappe.utils.nowdate()
        if not self.get("revision_source_type"):
            if self.revision_type == "Original Lock":
                self.revision_source_type = "Original Lock"
            elif self.variation_order:
                self.revision_source_type = "Variation Order"
            else:
                self.revision_source_type = "Standalone Correction"
        self.compute_values()
        self.compute_revision_type()

    def validate_new_revision_context(self):
        from construction.services.boq_transactions import lock_boq_item_header
        from construction.services.quantity_revisions import (
            compute_file_sha256,
            compute_reduction_exposure,
            enforce_government_drawing_authority,
            validate_private_pdf_attachment,
        )

        actual_header = lock_boq_item_header(self.boq_item)
        item = frappe.get_doc("BOQ Item", self.boq_item, for_update=True)
        if self.boq_header != actual_header or self.boq_structure != item.structure:
            frappe.throw(_("Revision header and structure must match the BOQ Item."))

        for field in ("previous_qty", "revised_qty", "contract_unit_price", "revised_unit_price"):
            self.set(field, number(self.get(field), self.meta.get_label(field)))

        if not self.get("effective_date"):
            self.effective_date = self.revision_date or frappe.utils.nowdate()
        if not self.get("revision_source_type"):
            if self.revision_type == "Original Lock":
                self.revision_source_type = "Original Lock"
            elif self.variation_order:
                self.revision_source_type = "Variation Order"
            else:
                self.revision_source_type = "Standalone Correction"

        prev_doc = self.get_doc_before_save()
        prev_doc_baseline_price = prev_doc.contract_unit_price if prev_doc else None

        self.pricing_factor = positive_factor(item.factor)
        self.contract_unit_price = (
            item.current_revised_unit_price
            if item.current_revised_unit_price is not None
            else item.contract_unit_price
        )
        self._item_original_contract_rate = flt(item.contract_unit_price)
        self._item_original_qty = flt(item.original_qty if item.original_qty is not None else item.quantity)
        self._item_previous_bands_json = (
            item.get("current_rate_bands_json")
            if frappe.db.has_column("BOQ Item", "current_rate_bands_json")
            else ""
        ) or ""

        header_meta = self._read_header_commercial_meta(actual_header)
        self._header_contract_mode = header_meta["contract_mode"]
        self._header_threshold_pct = header_meta["threshold_pct"]

        is_drawing_instruction = (
            self.get("revision_source_type") in DRAWING_SOURCE_TYPES
            or self.revision_type == "New Drawing Work Item"
        )

        # Deduplicate repeated creation against the same source instruction key under header lock.
        if (self.get("source_instruction_key") or "").strip() and frappe.db.has_column(
            "BOQ Quantity Revision", "source_instruction_key"
        ):
            dup = current_boq_sql(
                """
                SELECT name FROM `tabBOQ Quantity Revision`
                WHERE boq_header = %s
                  AND source_instruction_key = %s
                  AND status != 'Rejected'
                  AND COALESCE(scope_status, 'Draft') != 'Rejected'
                  AND name != %s
                LIMIT 1
                FOR UPDATE NOWAIT
                """,
                (actual_header, self.source_instruction_key.strip(), self.name or ""),
            )
            if dup:
                frappe.throw(
                    _(
                        "Duplicate revision for source instruction '{0}' on BOQ Item {1} (existing: {2})."
                    ).format(self.source_instruction_key, self.boq_item, dup[0][0]),
                    frappe.ValidationError,
                )

        scope_now_approved = self.get("scope_status") == "Scope Approved"
        prev_scope_approved = bool(prev_doc and prev_doc.get("scope_status") == "Scope Approved")

        # P1-3: Consistent authority, contract mode, rollout flag, and dated private PDF evidence
        # across BOTH direct document writes (including initial insert) and service entry points.
        validated_pdf = None
        if is_drawing_instruction:
            enforce_government_drawing_authority(actual_header, require_item_create=False)
            if scope_now_approved or self.status == "Approved":
                if not (self.get("drawing_no") or self.get("authority_approval_ref")):
                    frappe.throw(
                        _("Drawing or instruction revisions require a Drawing No or Authority Approval Ref."),
                        frappe.ValidationError,
                    )
                if not (self.get("authority_approval_date") or self.get("effective_date")):
                    frappe.throw(
                        _("Drawing or instruction revisions require an approval date or effective date."),
                        frappe.ValidationError,
                    )
                validated_pdf = validate_private_pdf_attachment(
                    self.get("supporting_document"),
                    "BOQ Quantity Revision",
                    self.name,
                    require_present=True,
                    allow_header_or_unattached=self.is_new(),
                    allowed_parents={("BOQ Header", actual_header), ("BOQ Item", self.boq_item)},
                    label=_("Supporting document"),
                )
            elif self.get("supporting_document"):
                validated_pdf = validate_private_pdf_attachment(
                    self.get("supporting_document"),
                    "BOQ Quantity Revision",
                    self.name,
                    require_present=False,
                    allow_header_or_unattached=self.is_new(),
                    allowed_parents={("BOQ Header", actual_header), ("BOQ Item", self.boq_item)},
                    label=_("Supporting document"),
                )
        elif (scope_now_approved or self.status == "Approved") and self.get("supporting_document"):
            validated_pdf = validate_private_pdf_attachment(
                self.supporting_document,
                "BOQ Quantity Revision",
                self.name,
                require_present=True,
                allow_header_or_unattached=self.is_new(),
                allowed_parents={("BOQ Header", actual_header), ("BOQ Item", self.boq_item)},
                label=_("Supporting document"),
            )

        if (
            validated_pdf is not None
            and not prev_scope_approved
            and frappe.db.has_column("BOQ Quantity Revision", "supporting_document_sha256")
        ):
            self.supporting_document_sha256 = compute_file_sha256(validated_pdf)

        # Scope approval attribution & permission check
        if scope_now_approved and not prev_scope_approved:
            if not is_drawing_instruction:
                self._enforce_revision_approver_permission(item)
            self.scope_approved_by = frappe.session.user
            self.scope_approved_on = frappe.utils.now()
        elif not scope_now_approved and not prev_scope_approved:
            if self.get("scope_approved_by") or self.get("scope_approved_on"):
                frappe.throw(_("Scope approval attribution is managed by the approval service."))

        # Pending pricing cannot be commercially approved yet.
        if self.status == "Approved" and self.get("pricing_status") == "Pending Pricing":
            frappe.throw(
                _("Cannot commercially approve a revision while Pricing Status is Pending Pricing."),
                frappe.ValidationError,
            )

        if self.status != "Approved":
            if self.approved_by or self.approved_on:
                frappe.throw(_("Approval attribution is managed by the approval service."))
            return

        # Commercial approval gate
        if not is_drawing_instruction:
            self._enforce_revision_approver_permission(item)

        # P1-2 & BOQ-06: Reject approving/pricing an older Draft or Scope-Approved revision after a
        # newer scope or commercial revision superseded it.
        if prev_doc and self.revision_type != "Original Lock":
            self._validate_not_superseded_by_newer_scope(item, prev_doc)
            if item.last_quantity_revision and item.last_quantity_revision != self.name:
                last_rev = frappe.db.get_value(
                    "BOQ Quantity Revision",
                    item.last_quantity_revision,
                    ["name", "revision_type", "approved_on", "creation"],
                    as_dict=True,
                )
                if last_rev and last_rev.revision_type != "Original Lock" and prev_doc.get("creation"):
                    from frappe.utils import get_datetime

                    self_created = get_datetime(prev_doc.creation)
                    last_ts = get_datetime(last_rev.approved_on or last_rev.creation)
                    last_created = get_datetime(last_rev.creation)
                    if last_ts > self_created or last_created > self_created:
                        frappe.throw(
                            _(
                                "Cannot approve stale revision {0}: superseded by newer scope-approved revision {1}."
                            ).format(self.name, last_rev.name),
                            frappe.ValidationError,
                        )

        if self.revision_type not in ("Original Lock", "New Variation Item", "New Drawing Work Item"):
            current_qty = item.current_revised_qty if item.current_revised_qty is not None else item.quantity
            if flt(self.previous_qty) != flt(current_qty):
                frappe.throw(
                    _(
                        "Previous quantity has changed. Create or update the correction from current quantities."
                    )
                )
            if (
                prev_doc
                and not prev_scope_approved
                and prev_doc_baseline_price is not None
                and abs(flt(prev_doc_baseline_price) - flt(self.contract_unit_price)) > 0.000001
            ):
                frappe.throw(
                    _(
                        "Previous quantity has changed. Create or update the correction from current quantities."
                    ),
                    frappe.ValidationError,
                )
        elif (
            self.revision_type in ("New Variation Item", "New Drawing Work Item")
            and not item.is_variation_item
        ):
            frappe.throw(_("New item revisions require a variation BOQ Item."))
        elif self.revision_type == "New Drawing Work Item":
            current_qty = item.current_revised_qty if item.current_revised_qty is not None else 0
            if flt(current_qty) != 0 and flt(self.previous_qty) != flt(current_qty):
                frappe.throw(
                    _("Previous quantity has changed. Create a new revision from current quantities.")
                )

        # Ensure scope_status is marked Scope Approved on full commercial approval
        if self.get("scope_status") != "Scope Approved":
            self.scope_status = "Scope Approved"
            if not self.get("scope_approved_by"):
                self.scope_approved_by = frappe.session.user
            if not self.get("scope_approved_on"):
                self.scope_approved_on = frappe.utils.now()

        # Snapshot reduction exposure (C-3 visibility)
        if flt(self.revised_qty) < flt(self.previous_qty):
            exposure = compute_reduction_exposure(self.boq_item)
            self.executed_qty_at_revision = exposure["executed_qty"]
            self.open_po_exposure_flag = 1 if exposure["open_po_exposure"] else 0

        self.approved_by = frappe.session.user
        self.approved_on = frappe.utils.now()

    def _validate_not_superseded_by_newer_scope(self, item, prev_doc):
        """Resolve applicable scope revision strictly from locked revision history.

        Treats ``BOQ Item.last_scope_revision`` as a cached projection only so a
        future-effective revision can be priced on its effective date without any
        intervening stage save, repair patch, or manual refresh, while pricing a
        superseded revision is always rejected.
        """
        from datetime import date, datetime

        from frappe.utils import get_datetime, getdate

        eff_expr = (
            "COALESCE(effective_date, revision_date)"
            if frappe.db.has_column("BOQ Quantity Revision", "effective_date")
            else "revision_date"
        )
        scope_ts_expr = (
            "COALESCE(scope_approved_on, approved_on, modified)"
            if frappe.db.has_column("BOQ Quantity Revision", "scope_approved_on")
            else "COALESCE(approved_on, modified)"
        )
        peers = current_boq_sql(
            f"""
            SELECT name, {eff_expr} AS eff_date, {scope_ts_expr} AS scope_ts, creation
            FROM `tabBOQ Quantity Revision`
            WHERE boq_item = %s
              AND name != %s
              AND (scope_status = 'Scope Approved' OR status = 'Approved')
              AND revision_type != 'Original Lock'
              AND status != 'Rejected'
            FOR UPDATE NOWAIT
            """,
            (self.boq_item, self.name or ""),
            as_dict=True,
        )

        def _order_key(eff_val, ts_val, creation_val, name_val):
            eff_d = getdate(eff_val) if eff_val else date.min
            ts_dt = get_datetime(ts_val) if ts_val else datetime.min
            cr_dt = get_datetime(creation_val) if creation_val else datetime.min
            return (eff_d, ts_dt, cr_dt, name_val or "")

        today = getdate(frappe.utils.nowdate())
        self_key = _order_key(
            prev_doc.get("effective_date") or prev_doc.get("revision_date"),
            prev_doc.get("scope_approved_on") or prev_doc.get("creation"),
            prev_doc.get("creation"),
            self.name,
        )

        # Prefer reporting the latest already-effective superseding peer as of today;
        # otherwise report any newer scope-approved peer that supersedes this revision.
        superseding_effective = None
        superseding_any = None
        for peer in peers:
            peer_key = _order_key(peer.eff_date, peer.scope_ts, peer.creation, peer.name)
            if peer_key <= self_key:
                continue
            if peer_key[0] <= today:
                if superseding_effective is None or peer_key > superseding_effective[0]:
                    superseding_effective = (peer_key, peer.name)
            if superseding_any is None or peer_key > superseding_any[0]:
                superseding_any = (peer_key, peer.name)

        winner = superseding_effective or superseding_any
        if winner is not None:
            frappe.throw(
                _(
                    "Cannot approve stale revision {0}: superseded by newer scope-approved revision {1}."
                ).format(self.name, winner[1]),
                frappe.ValidationError,
            )

    def _enforce_revision_approver_permission(self, item):
        if frappe.session.user == "Administrator":
            return
        if not set(frappe.get_roles()).intersection(
            {"Project Manager", "Construction Owner", "System Manager"}
        ):
            frappe.throw(_("You cannot approve BOQ revisions."), frappe.PermissionError)
        frappe.has_permission("BOQ Quantity Revision", "write", doc=self, throw=True)
        frappe.has_permission("BOQ Item", "read", doc=item, throw=True)

    def _read_header_commercial_meta(self, boq_header):
        threshold = 25.0
        mode = "Private Fixed BOQ"
        if not boq_header:
            return {"contract_mode": mode, "threshold_pct": threshold}
        fields = []
        if frappe.db.has_column("BOQ Header", "rate_change_threshold_pct"):
            fields.append("rate_change_threshold_pct")
        if frappe.db.has_column("BOQ Header", "contract_mode"):
            fields.append("contract_mode")
        if fields:
            hdr = frappe.db.get_value("BOQ Header", boq_header, fields, as_dict=True) or {}
            if hdr.get("rate_change_threshold_pct") is not None:
                threshold = flt(hdr.get("rate_change_threshold_pct"))
            if hdr.get("contract_mode"):
                mode = hdr.get("contract_mode")
        return {"contract_mode": mode, "threshold_pct": threshold}

    def before_save(self):
        if self._previously_approved():
            return
        self.compute_values()
        self.compute_revision_type()

    def validate_computed_fields(self):
        # Ensure computed fields are correct
        expected_delta = flt(self.revised_qty) - flt(self.previous_qty)
        if abs(flt(self.delta_qty) - expected_delta) > 0.0001:
            self.delta_qty = expected_delta

        # Get original_qty from BOQ Item
        original_qty = self._get_item_original_qty()
        expected_delta_contract = flt(self.revised_qty) - flt(original_qty)
        if abs(flt(self.delta_from_contract_qty) - expected_delta_contract) > 0.0001:
            self.delta_from_contract_qty = expected_delta_contract

    def _get_item_original_qty(self):
        if hasattr(self, "_item_original_qty"):
            return flt(self._item_original_qty)
        row = frappe.db.get_value("BOQ Item", self.boq_item, ["original_qty", "quantity"], as_dict=True)
        if not row:
            return 0.0
        return flt(row.original_qty if row.original_qty is not None else row.quantity)

    def _get_item_valuation_context(self):
        if hasattr(self, "_item_original_contract_rate"):
            return (
                flt(self._item_original_contract_rate),
                getattr(self, "_item_previous_bands_json", ""),
                getattr(self, "_header_threshold_pct", 25.0),
            )
        fields = ["contract_unit_price", "boq_header"]
        if frappe.db.has_column("BOQ Item", "current_rate_bands_json"):
            fields.append("current_rate_bands_json")
        row = frappe.db.get_value("BOQ Item", self.boq_item, fields, as_dict=True) or {}
        hdr_meta = self._read_header_commercial_meta(row.get("boq_header") or self.boq_header)
        return (
            flt(row.get("contract_unit_price")),
            row.get("current_rate_bands_json") or "",
            hdr_meta["threshold_pct"],
        )

    def compute_values(self):
        # Delta qty
        self.delta_qty = flt(self.revised_qty) - flt(self.previous_qty)

        # Delta from contract
        original_qty = self._get_item_original_qty()
        self.delta_from_contract_qty = flt(self.revised_qty) - flt(original_qty)

        orig_contract_rate, prev_bands_json, threshold_pct = self._get_item_valuation_context()

        # Change pct from previous
        if flt(self.previous_qty) > 0:
            self.change_pct = abs(flt(self.delta_qty)) / flt(self.previous_qty) * 100
        else:
            self.change_pct = 100 if self.revised_qty > 0 else 0

        # Change pct from contract (configurable threshold, default 25%)
        if flt(original_qty) > 0:
            self.change_pct_from_contract = abs(flt(self.delta_from_contract_qty)) / flt(original_qty) * 100
        else:
            # For new variation items with original_qty = 0
            self.change_pct_from_contract = 100 if self.revised_qty > 0 else 0

        self.rate_change_triggered = 1 if self.change_pct_from_contract > threshold_pct else 0

        if not self.get("pricing_factor"):
            self.pricing_factor = positive_factor(frappe.db.get_value("BOQ Item", self.boq_item, "factor"))
        factor = positive_factor(self.get("pricing_factor"))

        # Pending pricing contributes ZERO new recognized value (preserves previous approved value).
        if self.get("pricing_status") == "Pending Pricing" and self.status != "Approved":
            prev_val = (
                float(
                    compute_revision_valuation(
                        original_qty=original_qty,
                        previous_qty=self.previous_qty,
                        revised_qty=self.previous_qty,
                        contract_unit_price=orig_contract_rate,
                        previous_unit_price=self.contract_unit_price,
                        revised_unit_price=self.contract_unit_price,
                        factor=factor,
                        rate_application_basis=RATE_BASIS_UNCHANGED,
                        previous_bands=prev_bands_json,
                        is_omission=flt(self.previous_qty) == 0,
                    )["previous_value"]
                )
                if flt(self.previous_qty) > 0
                else 0.0
            )
            self.financial_rule_version = "quantity-value-bands/v2"
            self.previous_value = prev_val
            self.revised_value = prev_val
            self.delta_value = 0.0
            self.rate_bands_json = prev_bands_json or "[]"
            return

        explicit_basis = (self.get("rate_application_basis") or "").strip()
        is_omission = self.revision_type == "Omission" or (
            self.revision_type != "Original Lock" and flt(self.revised_qty) == 0
        )

        if self.revision_type in ("Original Lock", "New Variation Item", "New Drawing Work Item"):
            basis = RATE_BASIS_WHOLE
        elif is_omission:
            basis = RATE_BASIS_UNCHANGED
        elif explicit_basis and explicit_basis != RATE_BASIS_UNCHANGED:
            basis = explicit_basis
        elif abs(flt(self.revised_unit_price) - flt(orig_contract_rate)) > 0.000001 and (
            abs(flt(self.revised_unit_price) - flt(self.contract_unit_price)) > 0.000001
            or not prev_bands_json
        ):
            # Backward-compatible default when a rate differs and caller did not choose a banded basis.
            basis = RATE_BASIS_WHOLE
        else:
            basis = RATE_BASIS_UNCHANGED

        self.rate_application_basis = basis
        try:
            valuation = compute_revision_valuation(
                original_qty=original_qty,
                previous_qty=self.previous_qty,
                revised_qty=self.revised_qty,
                contract_unit_price=orig_contract_rate
                if orig_contract_rate > 0
                else self.contract_unit_price,
                previous_unit_price=self.contract_unit_price,
                revised_unit_price=self.revised_unit_price,
                factor=factor,
                rate_application_basis=basis,
                rate_threshold_qty=self.get("rate_threshold_qty") or 0,
                threshold_pct=threshold_pct,
                effective_qty=self.get("effective_qty"),
                previous_bands=prev_bands_json,
                is_omission=is_omission,
            )
        except ValueError as exc:
            frappe.throw(_(str(exc)), frappe.ValidationError)

        self.financial_rule_version = valuation["financial_rule_version"]
        self.rate_bands_json = valuation["bands_json"]
        self.previous_value = float(valuation["previous_value"])
        self.revised_value = float(valuation["revised_value"])
        self.delta_value = float(valuation["delta_value"])

    def compute_revision_type(self):
        # Skip if explicitly set to Original Lock or New Drawing Work Item
        if self.revision_type in ("Original Lock", "New Drawing Work Item"):
            return
        threshold_pct = getattr(self, "_header_threshold_pct", 25.0)
        if flt(self.previous_qty) == 0 and flt(self.revised_qty) > 0:
            item = frappe.db.get_value(
                "BOQ Item", self.boq_item, ["is_variation_item", "original_qty"], as_dict=True
            )
            if item and item.is_variation_item and flt(item.original_qty) == 0:
                self.revision_type = (
                    "New Drawing Work Item"
                    if self.get("revision_source_type") in DRAWING_SOURCE_TYPES
                    else "New Variation Item"
                )
            else:
                self.revision_type = (
                    "Increase Above 25%"
                    if self.change_pct_from_contract > threshold_pct
                    else "Increase Within 25%"
                )
        elif flt(self.revised_qty) == 0:
            self.revision_type = "Omission"
        elif flt(self.revised_qty) > flt(self.previous_qty):
            self.revision_type = (
                "Increase Above 25%"
                if self.change_pct_from_contract > threshold_pct
                else "Increase Within 25%"
            )
        elif flt(self.revised_qty) < flt(self.previous_qty):
            self.revision_type = (
                "Decrease Above 25%"
                if self.change_pct_from_contract > threshold_pct
                else "Decrease Within 25%"
            )
        else:
            # Quantity unchanged: classify pure rate changes accurately (G-03)
            rate_changed = abs(flt(self.revised_unit_price) - flt(self.contract_unit_price)) > 0.000001 or (
                (self.get("rate_application_basis") or "") not in ("", RATE_BASIS_UNCHANGED)
            )
            self.revision_type = "Rate Change Only" if rate_changed else "Increase Within 25%"

    def validate_revision_rules(self):
        # Revised qty must be non-negative
        if flt(self.revised_qty) < 0:
            frappe.throw(_("Revised quantity cannot be negative."))

        # Omission requires revised_qty = 0
        if self.revision_type == "Omission" and flt(self.revised_qty) != 0:
            frappe.throw(_("Omission requires revised quantity to be zero."))

        # New variation/drawing item requires previous_qty = 0
        if (
            self.revision_type in ("New Variation Item", "New Drawing Work Item")
            and flt(self.previous_qty) != 0
        ):
            frappe.throw(_("{0} requires previous quantity to be zero.").format(self.revision_type))

        # Original Lock must be system-generated
        if self.revision_type == "Original Lock" and self.status != "Approved":
            frappe.throw(_("Original Lock revisions must be system-generated and approved."))

        # Prospective rate basis requires explicit effective_qty AND effective_date
        if self.get("rate_application_basis") == "Prospective From Effective Qty":
            if self.get("effective_qty") is None or self.get("effective_qty") == "":
                frappe.throw(
                    _(
                        "Effective Qty is required when Rate Application Basis is Prospective From Effective Qty."
                    ),
                    frappe.ValidationError,
                )
            if not self.get("effective_date"):
                frappe.throw(
                    _(
                        "Effective Date is required when Rate Application Basis is Prospective From Effective Qty."
                    ),
                    frappe.ValidationError,
                )

        # Rate change justification required when triggered (except pending pricing / omission)
        if (
            self.rate_change_triggered
            and not self.rate_change_justification
            and self.revision_type != "Omission"
            and self.get("pricing_status") != "Pending Pricing"
        ):
            frappe.throw(_("Rate change justification is required when change exceeds 25% from contract."))

    APPROVED_IMMUTABLE_FIELDS = APPROVAL_FROZEN_FIELDS

    def _compare_field_changed(self, fieldname, before, after):
        field = self.meta.get_field(fieldname)
        if field and field.fieldtype in ("Float", "Currency", "Percent", "Check"):
            try:
                original_number = Decimal(str(before or 0))
                candidate_number = Decimal(str(after or 0))
                if not original_number.is_finite() or not candidate_number.is_finite():
                    raise InvalidOperation
                sql_type, sql_size = frappe.db.type_map[field.fieldtype]
                if sql_type == "decimal" and "," in str(sql_size):
                    scale = int(str(sql_size).split(",")[1])
                    quantum = Decimal(1).scaleb(-scale)
                    original_number = original_number.quantize(quantum)
                    candidate_number = candidate_number.quantize(quantum)
                return original_number != candidate_number
            except (InvalidOperation, ValueError):
                frappe.throw(_("Approved revision values must remain valid numbers."))
        return str(before or "") != str(after or "")

    def validate_scope_freeze_integrity(self):
        previous = self.get_doc_before_save()
        if not previous or previous.get("scope_status") != "Scope Approved":
            return
        for fieldname in self.SCOPE_FROZEN_FIELDS:
            field = self.meta.get_field(fieldname)
            if not field and not frappe.db.has_column("BOQ Quantity Revision", fieldname):
                continue
            if self._compare_field_changed(fieldname, previous.get(fieldname), self.get(fieldname)):
                label = field.label if field else fieldname
                frappe.throw(
                    _(
                        "Scope-approved revision field {0} cannot be changed. Create a superseding revision for a scope change."
                    ).format(label),
                    frappe.ValidationError,
                )

    def validate_approval_integrity(self):
        previous = self._previously_approved()
        if not previous:
            return
        for fieldname in self.APPROVAL_FROZEN_FIELDS:
            field = self.meta.get_field(fieldname)
            if not field and not frappe.db.has_column("BOQ Quantity Revision", fieldname):
                continue
            if self._compare_field_changed(fieldname, previous.get(fieldname), self.get(fieldname)):
                label = field.label if field else fieldname
                frappe.throw(
                    _(
                        "Approved revision field {0} cannot be changed. Create a new revision for a correction."
                    ).format(label)
                )

    def _previously_approved(self):
        previous = self.get_doc_before_save()
        return previous if previous and self._has_approval_evidence(previous) else None

    @staticmethod
    def _has_approval_evidence(revision):
        return (
            revision.get("status") == "Approved"
            or bool(revision.get("approved_by"))
            or bool(revision.get("approved_on"))
        )

    def on_trash(self):
        if self.boq_header:
            lock_boq_header(self.boq_header)

        item_rows = current_boq_sql(
            "SELECT name, boq_header FROM `tabBOQ Item` WHERE name = %s FOR UPDATE NOWAIT",
            self.boq_item,
            as_dict=True,
        )
        if not item_rows:
            frappe.throw(_("The BOQ Item for this revision no longer exists."))

        cols = ["status", "approved_by", "approved_on", "boq_item", "boq_header"]
        if frappe.db.has_column("BOQ Quantity Revision", "scope_status"):
            cols.extend(["scope_status", "scope_approved_by"])
        rows = current_boq_sql(
            f"""
            SELECT {", ".join(cols)}
            FROM `tabBOQ Quantity Revision`
            WHERE name = %s
            FOR UPDATE NOWAIT
            """,
            self.name,
            as_dict=True,
        )
        if not rows:
            return

        current = rows[0]
        if (
            current.boq_item != item_rows[0].name
            or current.boq_header != item_rows[0].boq_header
            or current.boq_header != self.boq_header
        ):
            frappe.throw(_("The revision BOQ changed concurrently. Reload and retry the deletion."))
        if self._has_approval_evidence(current) or current.get("scope_status") == "Scope Approved":
            frappe.throw(
                _(
                    "Approved or scope-approved revisions cannot be deleted. Create a new revision for corrections."
                )
            )

    def on_update(self):
        from construction.services.quantity_revisions import (
            _is_baseline_creation,
            _project_new_approval,
            _project_scope_approval,
        )

        if (
            self.revision_type == "Original Lock"
            and self.flags.get("skip_baseline_projection")
            and _is_baseline_creation(self.boq_header)
        ):
            return

        if self.status == "Approved" and not self._previously_approved():
            _project_new_approval(self)
            return

        previous = self.get_doc_before_save()
        prev_scope = previous.get("scope_status") if previous else None
        if self.get("scope_status") == "Scope Approved" and prev_scope != "Scope Approved":
            _project_scope_approval(self)


def on_doctype_update():
    frappe.db.add_index("BOQ Quantity Revision", ["boq_item", "revision_date"])
    frappe.db.add_index("BOQ Quantity Revision", ["boq_header", "status"])
    frappe.db.add_index("BOQ Quantity Revision", ["variation_order", "status"])
    if frappe.db.has_column("BOQ Quantity Revision", "effective_date"):
        frappe.db.add_index("BOQ Quantity Revision", ["boq_item", "effective_date", "status"])
    if frappe.db.has_column("BOQ Quantity Revision", "source_instruction_key"):
        frappe.db.add_index("BOQ Quantity Revision", ["boq_item", "source_instruction_key"])
        frappe.db.add_index("BOQ Quantity Revision", ["boq_header", "source_instruction_key"])
