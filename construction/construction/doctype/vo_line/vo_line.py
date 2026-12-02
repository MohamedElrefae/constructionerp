import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt

from construction.services.boq_lookups import is_omitted_boq_item
from construction.services.boq_pricing import positive_factor
from construction.services.boq_valuation import (
    RATE_BASIS_UNCHANGED,
    RATE_BASIS_WHOLE,
    compute_revision_valuation,
)


class VOLine(Document):
    def validate_against_parent(self, parent):
        self.fetch_and_validate_scope(parent)
        self.calculate_quantities_and_values(parent)
        self.validate_rate_change_rule()

    def fetch_and_validate_scope(self, parent):
        if self.line_type in ("Quantity Change", "Omission"):
            # Auto-fill boq_item from boq_structure if boq_structure is set but boq_item is not
            if self.boq_structure and not self.boq_item:
                self.boq_item = frappe.db.get_value("BOQ Item", {"structure": self.boq_structure}, "name")

            if not self.boq_item:
                frappe.throw(_("BOQ Item is required for VO line type {0}.").format(self.line_type))
            item_fields = [
                "boq_header",
                "structure",
                "quantity",
                "original_qty",
                "current_revised_qty",
                "unit",
                "contract_unit_price",
                "current_revised_unit_price",
                "factor",
            ]
            if frappe.db.has_column("BOQ Item", "current_rate_bands_json"):
                item_fields.append("current_rate_bands_json")
            item = frappe.db.get_value(
                "BOQ Item",
                self.boq_item,
                item_fields,
                as_dict=True,
            )
            if not item:
                frappe.throw(_("BOQ Item {0} does not exist.").format(self.boq_item))
            if item.boq_header != parent.boq_header:
                frappe.throw(_("VO Line BOQ Item must belong to the selected BOQ Header."))
            if is_omitted_boq_item(item):
                frappe.throw(_("Omitted BOQ Items cannot be selected for a new Variation Order line."))

            structure = frappe.db.get_value(
                "BOQ Structure", item.structure, ["name", "title", "wbs_code", "is_group"], as_dict=True
            )
            if not structure:
                frappe.throw(_("Structure linked to BOQ Item {0} does not exist.").format(self.boq_item))
            if structure.is_group:
                frappe.throw(_("VO Line leaf structure cannot be a group node."))

            self.boq_structure = structure.name
            self.wbs_code = structure.wbs_code
            self.title = structure.title
            self.unit = item.unit
            self.contract_qty = flt(item.original_qty if item.original_qty is not None else item.quantity)
            self.previous_qty = flt(
                item.current_revised_qty if item.current_revised_qty is not None else item.quantity
            )
            self.previous_unit_price = flt(
                item.current_revised_unit_price
                if item.current_revised_unit_price is not None
                else item.contract_unit_price
            )
            self.pricing_factor = positive_factor(item.factor)
            self.contract_unit_price = flt(item.contract_unit_price)
            self._previous_rate_bands_json = item.get("current_rate_bands_json") or ""
            if self.line_type == "Omission":
                self.revised_qty = 0

        elif self.line_type == "New Item":
            if self.boq_item:
                frappe.throw(_("BOQ Item must be empty for New Item VO lines."))
            if self.boq_structure:
                struct = frappe.db.get_value(
                    "BOQ Structure", self.boq_structure, ["boq_header", "is_group"], as_dict=True
                )
                if not struct:
                    frappe.throw(_("Parent Structure {0} does not exist.").format(self.boq_structure))
                if struct.boq_header != parent.boq_header:
                    frappe.throw(_("Parent Structure must belong to the selected BOQ Header."))
                if not struct.is_group:
                    frappe.throw(_("Parent Structure must be a group node for New Items."))
            else:
                frappe.throw(_("Parent Structure is required for New Item VO lines."))

            # item_code removed - not required
            if not self.title:
                frappe.throw(_("Title is required for New Item VO lines."))
            if not self.unit:
                frappe.throw(_("Unit is required for New Item VO lines."))
            if flt(self.revised_qty) <= 0:
                frappe.throw(_("New Item VO lines require a positive quantity."))
            if flt(self.revised_unit_price) <= 0:
                frappe.throw(_("New Item VO lines require an agreed unit price."))
            self.contract_qty = 0
            self.previous_qty = 0
            self.contract_unit_price = 0
            self.previous_unit_price = 0
            self.pricing_factor = 1  # New Item VOs create unit-factor BOQ Items.
            self.rate_change_triggered = 1
            self._previous_rate_bands_json = ""
            self.wbs_code = self.wbs_code or self.get_next_new_item_wbs(parent)
        else:
            frappe.throw(_("Invalid VO line type: {0}.").format(self.line_type))

    def calculate_quantities_and_values(self, parent=None):
        # Primary input is revised_qty
        # Compute delta_qty from revised_qty
        header_threshold = 25.0
        contract_mode = "Private Fixed BOQ"
        if parent and getattr(parent, "boq_header", None):
            header_fields = []
            if frappe.db.has_column("BOQ Header", "rate_change_threshold_pct"):
                header_fields.append("rate_change_threshold_pct")
            if frappe.db.has_column("BOQ Header", "contract_mode"):
                header_fields.append("contract_mode")
            if header_fields:
                hdr = frappe.db.get_value("BOQ Header", parent.boq_header, header_fields, as_dict=True) or {}
                if hdr.get("rate_change_threshold_pct") is not None:
                    header_threshold = flt(hdr.get("rate_change_threshold_pct"))
                if hdr.get("contract_mode"):
                    contract_mode = hdr.get("contract_mode")

        explicit_basis = (self.get("rate_application_basis") or "").strip()

        if self.line_type in ("Quantity Change", "Omission"):
            # Compute delta from previous_qty (reference)
            self.delta_qty = flt(self.revised_qty) - flt(self.previous_qty)
            # Compute delta from contract
            self.delta_from_contract_qty = flt(self.revised_qty) - flt(self.contract_qty)

            # FIDIC rule: change % from original contract quantity
            if flt(self.contract_qty) > 0:
                self.change_pct_from_contract = (
                    abs(flt(self.delta_from_contract_qty)) / flt(self.contract_qty) * 100
                )
            else:
                # For variation items or zero contract qty
                self.change_pct_from_contract = 100 if self.revised_qty > 0 else 0

            # Rate change triggered based on contract threshold (default > 25% from contract)
            self.rate_change_triggered = 1 if self.change_pct_from_contract > header_threshold else 0

            # In Private Fixed BOQ mode, lock rate to contract price when threshold is not exceeded
            # unless an explicit government/re-pricing basis was chosen on Government Direct mode.
            allow_untriggered_rate_change = contract_mode == "Government Direct (Indicative BOQ)" and (
                explicit_basis and explicit_basis != RATE_BASIS_UNCHANGED
            )
            if (
                not self.rate_change_triggered
                and self.line_type != "Omission"
                and not allow_untriggered_rate_change
            ):
                self.revised_unit_price = self.contract_unit_price
                effective_basis = RATE_BASIS_UNCHANGED
            elif self.line_type == "Omission":
                effective_basis = RATE_BASIS_UNCHANGED
            else:
                if explicit_basis and explicit_basis != RATE_BASIS_UNCHANGED:
                    effective_basis = explicit_basis
                elif abs(flt(self.revised_unit_price) - flt(self.contract_unit_price)) > 0.000001:
                    effective_basis = RATE_BASIS_WHOLE
                else:
                    effective_basis = RATE_BASIS_UNCHANGED
            self.rate_application_basis = effective_basis

        elif self.line_type == "New Item":
            self.delta_qty = flt(self.revised_qty)  # From 0 to revised_qty
            self.delta_from_contract_qty = flt(self.revised_qty)  # From 0 to revised_qty
            self.change_pct_from_contract = 100  # Always 100% for new items
            self.rate_change_triggered = 1
            self.rate_application_basis = RATE_BASIS_WHOLE
            effective_basis = RATE_BASIS_WHOLE

        if flt(self.revised_qty) < 0:
            frappe.throw(_("Revised quantity cannot be negative."))

        factor = positive_factor(self.pricing_factor)
        try:
            valuation = compute_revision_valuation(
                original_qty=self.contract_qty,
                previous_qty=self.previous_qty,
                revised_qty=self.revised_qty,
                contract_unit_price=self.contract_unit_price,
                previous_unit_price=self.previous_unit_price,
                revised_unit_price=self.revised_unit_price,
                factor=factor,
                rate_application_basis=effective_basis,
                rate_threshold_qty=self.get("rate_threshold_qty") or 0,
                threshold_pct=header_threshold,
                effective_qty=self.get("effective_qty"),
                previous_bands=getattr(self, "_previous_rate_bands_json", ""),
                is_omission=self.line_type == "Omission",
            )
        except ValueError as exc:
            frappe.throw(_(str(exc)), frappe.ValidationError)

        self.financial_rule_version = valuation["financial_rule_version"]
        self.rate_bands_json = valuation["bands_json"]
        self.contract_line_value = flt(self.contract_qty) * flt(self.contract_unit_price) * factor
        self.previous_line_value = float(valuation["previous_value"])
        self.revised_line_value = float(valuation["revised_value"])
        self.line_delta_value = float(valuation["delta_value"])

        # Legacy field for compatibility
        self.abs_change_pct = self.change_pct_from_contract

    def validate_rate_change_rule(self):
        if self.rate_change_triggered:
            if flt(self.revised_unit_price) <= 0 and self.line_type != "Omission":
                frappe.throw(_("Revised unit price is required when the VO rate change rule is triggered."))
            if not self.rate_change_justification and self.line_type != "Omission":
                frappe.throw(
                    _(
                        "Rate change justification is required when quantity changes by more than 25 percent from contract."
                    )
                )

        if self.line_type == "Omission":
            self.revised_unit_price = 0
            self.revised_line_value = 0
            self.line_delta_value = -1 * flt(self.previous_line_value)

    def get_next_new_item_wbs(self, parent):
        vo_prefix = parent.vo_number or "VO-000"
        if self.boq_structure:
            parent_wbs = frappe.db.get_value("BOQ Structure", self.boq_structure, "wbs_code")
            if not parent_wbs:
                parent_wbs = "00"
            prefix = f"{parent_wbs}.{vo_prefix}"
        else:
            prefix = vo_prefix

        max_seq = 0
        for line in parent.lines:
            if line.name == self.name:
                continue
            code = str(line.wbs_code or "")
            if not code.startswith(f"{prefix}-"):
                continue
            suffix = code.rsplit("-", 1)[-1]
            if suffix.isdigit():
                max_seq = max(max_seq, int(suffix))
        return f"{prefix}-{max_seq + 1:02d}"
