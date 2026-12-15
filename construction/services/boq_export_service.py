import io
import math
import os
from typing import Any, Dict, List, Optional

import frappe
from frappe import _

from construction.construction.utils.export_sanitizer import sanitize_spreadsheet_value
from construction.services.boq_pricing import positive_factor


class BOQExportService:
    """BOQ export service for PDF and Excel exports."""

    AR_LABELS = {
        "BOQ": "جدول الكميات",
        "BOQ Header": "رأس جدول الكميات",
        "BOQ ID": "رقم جدول الكميات",
        "BOQ Item": "بند جدول الكميات",
        "BOQ Item Stage": "مرحلة بند جدول الكميات",
        "BOQ Scope Registry": "سجل نطاق جدول الكميات",
        "BOQ Structure": "هيكل جدول الكميات",
        "Bill of Quantities": "جدول الكميات",
        "BOQ Type": "نوع جدول الكميات",
        "Certified": "معتمد",
        "Certified Qty": "الكمية المعتمدة",
        "Certification": "الاعتماد",
        "Company": "الشركة",
        "Cost Center": "مركز التكلفة",
        "Created On": "تاريخ الإنشاء",
        "Department": "القسم",
        "Export Date": "تاريخ التصدير",
        "Factor": "المعامل",
        "GRAND TOTAL": "الإجمالي الكلي",
        "Grand Total": "الإجمالي الكلي",
        "Has Stages": "له مراحل",
        "Line Total": "إجمالي البند",
        "Measured Executed Qty": "الكمية المنفذة المقاسة",
        "Measurement": "القياس",
        "Modified On": "تاريخ التعديل",
        "Parent WBS": "كود الأب",
        "Percent Complete": "نسبة الإنجاز",
        "Planned Qty": "الكمية المخططة",
        "Project": "المشروع",
        "Quantity": "الكمية",
        "Revised Qty": "الكمية المعدلة",
        "VO Qty Delta": "فرق كمية أمر التغيير",
        "VO Value Delta": "فرق قيمة أمر التغيير",
        "Revised Value": "القيمة المعدلة",
        "Quantity Certified": "الكمية المعتمدة",
        "Ref": "المرجع",
        "Scope": "النطاق",
        "Scope Context": "سياق النطاق",
        "Scope Type": "نوع النطاق",
        "Section": "قسم",
        "Stage Code": "كود المرحلة",
        "Stage Measurement": "قياس المرحلة",
        "Stage Name": "اسم المرحلة",
        "Stage Status": "حالة المرحلة",
        "Status": "الحالة",
        "Title": "العنوان",
        "Title / Description": "الوصف",
        "Total Budgeted Cost": "إجمالي التكلفة التقديرية",
        "Total Contract Value": "إجمالي قيمة التعاقد",
        "Type": "النوع",
        "Unit": "الوحدة",
        "Unit Price": "سعر الوحدة",
        "Version": "الإصدار",
        "WBS Code": "كود البند",
        "Item": "بند",
        "Location Progress Report": "تقرير تقدم المواقع",
        "Location Progress Matrix": "مصفوفة تقدم المواقع",
        "Location Quantity Audit": "تدقيق كميات المواقع",
        "Villa / unit": "الفيلا / الوحدة",
        "Location Code": "رمز الموقع",
        "Title (English)": "العنوان (إنجليزي)",
        "Title (Arabic)": "العنوان (عربي)",
        "Actual Villa No": "رقم الفيلا الفعلي",
        "Plot No": "رقم القطعة",
        "Accepted Qty": "الكمية المعتمدة",
        "Effective Plan Qty": "الكمية المخططة الفعلية",
        "Executed %": "نسبة التنفيذ %",
        "Visible subtotal": "الإجمالي الظاهر",
        "Visible subtotal only": "الإجمالي الظاهر فقط",
        "Complete view": "عرض كامل",
        "Aggregate items are not attributed to villas.": "البنود الإجمالية لا تنسب إلى الفيلات.",
        "Location Drilldown": "تفاصيل المواقع",
        "Quantity Audit Discrepancies": "فروقات تدقيق الكميات",
        "Precision Exceptions": "استثناءات الدقة",
        "Evidence exists in the workbook; no villa cash attribution or ledger posting is created.": "توجد الأدلة في المصنف؛ لا يتم إنشاء نسب نقدية للفيلات أو قيود دفترية.",
        "Workbook rows are formula-sanitized.": "صفوف المصنف محمية من الصيغ.",
        "Evidence Only — reference only": "دليل فقط — مرجعي فقط",
        "Stage": "المرحلة",
        "Policy Mode": "وضع السياسة",
        "QS Note %": "ملاحظة حصر الكميات %",
        "QS Note Ref": "مرجع ملاحظة حصر الكميات",
        "Progress Measurement": "حصر الأعمال",
        "Measurement Line": "سطر القياس",
        "Measurement Date": "تاريخ القياس",
        "Measurement Type": "نوع القياس",
        "QS Accepted On": "تاريخ اعتماد حصر الكميات",
        "Period Delta": "فرق الفترة",
        "Discrepancy Type": "نوع الفرق",
        "Stored Qty": "الكمية المخزنة",
        "Independent Qty": "الكمية المستقلة",
        "Variance": "الفرق",
        "Raw Value": "القيمة الخام",
        "Classification": "التصنيف",
        "Read Only": "للقراءة فقط",
    }

    @staticmethod
    def apply_column_config(default_columns: List[Dict], column_config_json: Any = None) -> List[Dict]:
        """
        Merge user column_config with default columns.
        Returns ordered list of {key, label, width} dicts.
        Skips unknown keys with a warning log.
        Falls back to default_columns when column_config_json is None or invalid.
        """
        sanitized_defaults = []
        for col in default_columns:
            raw_w = col.get("width", 10)
            try:
                nw = float(raw_w)
                if not (0 < nw <= 100) or math.isnan(nw) or math.isinf(nw):
                    nw = 10.0
            except (ValueError, TypeError):
                nw = 10.0
            sanitized_defaults.append({**col, "width": round(nw, 2)})

        if column_config_json is None:
            return sanitized_defaults

        if isinstance(column_config_json, list | tuple):
            column_config = column_config_json
        else:
            try:
                column_config = frappe.parse_json(column_config_json)
            except Exception:
                frappe.log_error("Invalid column_config JSON, falling back to defaults", "BOQ Export")
                return sanitized_defaults

        if not isinstance(column_config, list | tuple):
            return sanitized_defaults

        # Build lookup of default columns by key
        defaults_map = {col.get("key") or col.get("field_key"): col for col in sanitized_defaults}

        # Filter visible, sort by sort_order, map to output format
        visible = [c for c in column_config if c.get("visible", True)]
        visible.sort(key=lambda c: c.get("sort_order", 0))

        result = []
        for col in visible:
            field_key = col.get("field_key") or col.get("key")
            if field_key not in defaults_map:
                frappe.log_error(f"Unknown field_key '{field_key}' in column_config, skipping", "BOQ Export")
                continue
            default = defaults_map[field_key]
            raw_width = col.get("width", default.get("width", 10))
            try:
                numeric_width = float(raw_width)
                if not (0 < numeric_width <= 100) or math.isnan(numeric_width) or math.isinf(numeric_width):
                    numeric_width = float(default.get("width", 10))
            except (ValueError, TypeError):
                numeric_width = float(default.get("width", 10))

            label = col.get("label") or default.get("label") or field_key
            result.append({"key": field_key, "label": label, "width": round(numeric_width, 2)})

        return result

    @staticmethod
    def _is_arabic_mode() -> bool:
        return getattr(frappe.local, "lang", None) == "ar"

    @staticmethod
    def _label(label: str) -> str:
        if BOQExportService._is_arabic_mode():
            return BOQExportService.AR_LABELS.get(label, _(label))
        return _(label)

    @staticmethod
    def _worksheet_title(title: str) -> str:
        if BOQExportService._is_arabic_mode():
            return BOQExportService.AR_LABELS.get(title, title)[:31]
        return title[:31]

    @staticmethod
    def _apply_excel_direction(ws) -> None:
        if BOQExportService._is_arabic_mode():
            ws.sheet_view.rightToLeft = True

    @staticmethod
    def _text_alignment() -> str:
        return "right" if BOQExportService._is_arabic_mode() else "left"

    @staticmethod
    def _print_context() -> Dict[str, Any]:
        from construction.services.feature_flags import is_enabled

        is_bilingual_print = is_enabled("enable_bilingual_boq_print")
        is_arabic = BOQExportService._is_arabic_mode()
        return {
            "is_arabic": is_arabic,
            "is_bilingual_print": is_bilingual_print,
            "direction": "rtl" if is_arabic else "ltr",
            "text_align": "right" if is_arabic else "left",
            "opposite_align": "left" if is_arabic else "right",
            "labels": {
                key: BOQExportService._label(key)
                for key in (
                    "BOQ ID",
                    "BOQ Type",
                    "Company",
                    "Bill of Quantities",
                    "BOQ Header",
                    "Created On",
                    "Export Date",
                    "Factor",
                    "GRAND TOTAL",
                    "Grand Total",
                    "Item",
                    "Line Total",
                    "Modified On",
                    "Project",
                    "Quantity",
                    "Ref",
                    "Section",
                    "Status",
                    "Title",
                    "Title / Description",
                    "Total Budgeted Cost",
                    "Total Contract Value",
                    "Type",
                    "Unit",
                    "Unit Price",
                    "Version",
                    "WBS Code",
                )
            },
        }

    @staticmethod
    def get_boq_header_data(boq_header: str) -> Dict:
        """Get BOQ Header information."""
        boq = frappe.get_doc("BOQ Header", boq_header)
        project = frappe.get_doc("Project", boq.project) if boq.project else None

        return {
            "name": boq.name,
            "title": boq.title or boq.name,
            "title_ar": boq.get("title_ar") or "",
            "project": boq.project,
            "project_name": project.project_name if project else boq.project,
            "project_name_ar": (project.get("project_name_ar") or "") if project else "",
            "boq_type": boq.boq_type,
            "status": boq.status,
            "version": boq.version,
            "total_contract_value": boq.total_contract_value or 0,
            "total_budgeted_cost": boq.total_budgeted_cost or 0,
            "created_on": boq.creation,
            "modified_on": boq.modified,
        }

    @staticmethod
    def get_tree_data(boq_header: str) -> List[Dict]:
        """Get complete tree data for export including all BOQ Structure and Items."""
        # Get all BOQ Structure nodes for this header
        structures = frappe.get_all(
            "BOQ Structure",
            filters={"boq_header": boq_header},
            fields=[
                "name",
                "wbs_code",
                "title",
                "title_ar",
                "is_group",
                "parent_structure",
                "lft",
                "rgt",
                "description",
                "owner_page",
                "owner_ref_no",
                "owner_file_ref",
                "is_variation_item",
            ],
            order_by="lft asc, name asc",
        )

        # Get BOQ Items for leaf nodes
        items = frappe.get_all(
            "BOQ Item",
            filters={"boq_header": boq_header},
            fields=[
                "structure",
                "name",
                "quantity",
                "unit",
                "contract_unit_price",
                "line_total",
                "factor",
                "owner_page",
                "owner_ref_no",
                "owner_file_ref",
                "is_variation_item",
            ],
            order_by="name asc",
        )
        from construction.services.variation_orders import get_revised_boq_rows

        for item in items:
            item["factor"] = positive_factor(item.get("factor"))

        revised_map = {
            row["boq_item"]: row for row in get_revised_boq_rows(boq_header, include_variation=True)
        }

        # Create a map of structure to items
        item_map = {}
        for item in items:
            if item["structure"] not in item_map:
                item_map[item["structure"]] = []
            item_map[item["structure"]].append(item)

        depth_by_structure = BOQExportService._calculate_depth_map(structures)

        # Build tree structure with precomputed depth values
        tree_data = []
        for structure in structures:
            depth = depth_by_structure.get(structure["name"], 0)
            indent = "  " * depth

            node_data = {
                "name": structure["name"],
                "wbs_code": structure.get("wbs_code", ""),
                "title": structure.get("title", ""),
                "title_ar": structure.get("title_ar", ""),
                "is_group": structure.get("is_group", 0),
                "description": structure.get("description", ""),
                "depth": depth,
                "indent": indent,
                "owner_page": structure.get("owner_page", ""),
                "owner_ref_no": structure.get("owner_ref_no", ""),
                "owner_file_ref": structure.get("owner_file_ref", ""),
                "items": [],
            }

            # Add items for leaf nodes
            if not structure.get("is_group") and structure["name"] in item_map:
                node_data["items"] = item_map[structure["name"]]
                # If single item, merge into node for cleaner display
                if len(node_data["items"]) == 1:
                    item = node_data["items"][0]
                    node_data["quantity"] = item.get("quantity")
                    node_data["unit"] = item.get("unit")
                    node_data["contract_unit_price"] = item.get("contract_unit_price")
                    node_data["line_total"] = item.get("line_total")
                    node_data["factor"] = item["factor"]
                    node_data["is_variation_item"] = item.get("is_variation_item") or structure.get(
                        "is_variation_item"
                    )
                    revised = revised_map.get(item.get("name")) or {}
                    node_data["contract_qty"] = revised.get("contract_qty", item.get("quantity"))
                    node_data["vo_qty_delta"] = revised.get("vo_qty_delta", 0)
                    node_data["revised_qty"] = revised.get("revised_qty", item.get("quantity"))
                    node_data["contract_line_value"] = revised.get(
                        "contract_line_value", item.get("line_total") or 0
                    )
                    node_data["vo_value_delta"] = revised.get("vo_value_delta", 0)
                    node_data["revised_value"] = revised.get("revised_value", item.get("line_total") or 0)
                    node_data["measured_qty"] = revised.get("measured_qty", 0)
                    node_data["certified_qty"] = revised.get("certified_qty", 0)
                    # Merge owner fields from item (item values override structure values)
                    if item.get("owner_ref_no"):
                        node_data["owner_ref_no"] = item.get("owner_ref_no")
                    if item.get("owner_page"):
                        node_data["owner_page"] = item.get("owner_page")
                    if item.get("owner_file_ref"):
                        node_data["owner_file_ref"] = item.get("owner_file_ref")

            tree_data.append(node_data)

        return tree_data

    @staticmethod
    def _calculate_depth_map(structures: List[Dict]) -> Dict[str, int]:
        parent_by_name = {row["name"]: row.get("parent_structure") for row in structures}
        depth_by_name = {}

        def resolve_depth(name: str, visiting: set[str] | None = None) -> int:
            if name in depth_by_name:
                return depth_by_name[name]
            visiting = visiting or set()
            if name in visiting:
                depth_by_name[name] = 0
                return 0
            visiting.add(name)
            parent = parent_by_name.get(name)
            if not parent or parent not in parent_by_name:
                depth = 0
            else:
                depth = resolve_depth(parent, visiting) + 1
            depth_by_name[name] = depth
            visiting.remove(name)
            return depth

        for structure_name in parent_by_name:
            resolve_depth(structure_name)

        return depth_by_name

    @staticmethod
    def _calculate_depth(structure_name: str) -> int:
        """Calculate the depth of a node in the tree."""
        depth = 0
        current = structure_name
        visited = set()

        while current and current not in visited:
            visited.add(current)
            parent = frappe.db.get_value("BOQ Structure", current, "parent_structure")
            if parent:
                depth += 1
                current = parent
            else:
                break

        return depth

    @staticmethod
    def export_header_to_excel(boq_header: str, column_config: str | None = None) -> Dict:
        """Export BOQ Header information only (summary view like print format)."""
        try:
            from construction.services import wp06_scope
        except (ImportError, AssertionError):
            wp06_scope = None
        if wp06_scope is not None:
            wp06_scope.deny_restricted_output(
                action="export_data", target_doctype="BOQ Header", target_name=boq_header
            )
        try:
            import openpyxl
            from openpyxl.styles import Alignment, Font, PatternFill

            # Default columns for header-only export — each key maps to a header data field
            default_columns = [
                {"key": "name", "label": BOQExportService._label("BOQ ID"), "width": 15},
                {"key": "title", "label": BOQExportService._label("Title"), "width": 20},
                {"key": "project_name", "label": BOQExportService._label("Project"), "width": 20},
                {"key": "boq_type", "label": BOQExportService._label("BOQ Type"), "width": 10},
                {"key": "status", "label": BOQExportService._label("Status"), "width": 10},
                {"key": "version", "label": BOQExportService._label("Version"), "width": 8},
                {
                    "key": "total_contract_value",
                    "label": BOQExportService._label("Total Contract Value"),
                    "width": 15,
                },
                {
                    "key": "total_budgeted_cost",
                    "label": BOQExportService._label("Total Budgeted Cost"),
                    "width": 15,
                },
                {"key": "created_on", "label": BOQExportService._label("Created On"), "width": 12},
                {"key": "modified_on", "label": BOQExportService._label("Modified On"), "width": 12},
            ]
            effective_columns = BOQExportService.apply_column_config(default_columns, column_config)

            # Get BOQ Header data
            header_data = BOQExportService.get_boq_header_data(boq_header)

            # Create workbook
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = BOQExportService._worksheet_title("BOQ Header")
            BOQExportService._apply_excel_direction(ws)

            # Define styles
            label_font = Font(bold=True, size=11)
            title_font = Font(bold=True, size=14)
            label_fill = PatternFill(start_color="D3D3D3", end_color="D3D3D3", fill_type="solid")

            # Set column widths
            ws.column_dimensions["A"].width = 25
            ws.column_dimensions["B"].width = 35

            # Title
            ws.merge_cells("A1:B1")
            title_cell = ws.cell(
                row=1,
                column=1,
                value=f"{BOQExportService._label('BOQ Header')}: {sanitize_spreadsheet_value(header_data['title'])}",
            )
            title_cell.font = title_font
            title_cell.alignment = Alignment(horizontal="center", vertical="center")
            ws.row_dimensions[1].height = 25

            # Empty row
            row_idx = 3

            # Currency fields for formatting
            currency_keys = {"total_contract_value", "total_budgeted_cost"}

            # Build data rows from effective_columns — only show fields the user selected
            for col in effective_columns:
                key = col["key"]
                label = col["label"] + ":"

                # Look up value from header_data, with fallback for project_name
                if key == "project_name":
                    value = header_data.get("project_name", header_data.get("project", ""))
                else:
                    value = header_data.get(key, "")

                if key not in currency_keys:
                    value = sanitize_spreadsheet_value(value)

                # Label cell
                label_cell = ws.cell(row=row_idx, column=1, value=label)
                label_cell.font = label_font
                label_cell.fill = label_fill
                label_cell.alignment = Alignment(
                    horizontal=BOQExportService._text_alignment(), vertical="center"
                )

                # Value cell
                value_cell = ws.cell(row=row_idx, column=2, value=value)
                value_cell.alignment = Alignment(
                    horizontal=BOQExportService._text_alignment(), vertical="center"
                )

                # Format currency fields
                if key in currency_keys:
                    value_cell.number_format = "#,##0.00"

                row_idx += 1

            # Save file
            from frappe.utils import now_datetime

            file_name = f"BOQ_Header_{boq_header}_{now_datetime().strftime('%Y%m%d_%H%M%S')}.xlsx"
            file_path = BOQExportService._private_export_path(file_name)

            wb.save(file_path)

            file_doc = BOQExportService._register_private_export_file(file_name, file_path, boq_header)

            return {
                "success": True,
                "message": "BOQ Header Excel file generated successfully",
                "file_url": file_doc.file_url,
                "file_name": file_name,
            }

        except Exception as e:
            frappe.log_error(f"Excel export error: {str(e)}", "BOQ Export")
            return {"success": False, "error": str(e)}

    @staticmethod
    def export_to_excel(boq_header: str, column_config: str | None = None) -> Dict:
        """Export complete BOQ (Header + Structure + Items) to Excel format."""
        try:
            from construction.services import wp06_scope
        except (ImportError, AssertionError):
            wp06_scope = None
        if wp06_scope is not None:
            wp06_scope.deny_restricted_output(
                action="export_data", target_doctype="BOQ Header", target_name=boq_header
            )
        try:
            import openpyxl
            from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
            from openpyxl.utils import get_column_letter

            # Default columns for full BOQ export
            default_columns = [
                {"key": "wbs_code", "label": BOQExportService._label("WBS Code"), "width": 12},
                {"key": "title", "label": BOQExportService._label("Title / Description"), "width": 30},
                {"key": "type", "label": BOQExportService._label("Type"), "width": 6},
                {"key": "unit", "label": BOQExportService._label("Unit"), "width": 5},
                {"key": "quantity", "label": BOQExportService._label("Quantity"), "width": 8},
                {"key": "vo_qty_delta", "label": BOQExportService._label("VO Qty Delta"), "width": 8},
                {"key": "revised_qty", "label": BOQExportService._label("Revised Qty"), "width": 8},
                {"key": "contract_unit_price", "label": BOQExportService._label("Unit Price"), "width": 10},
                {"key": "factor", "label": BOQExportService._label("Factor"), "width": 5},
                {"key": "line_total", "label": BOQExportService._label("Line Total"), "width": 10},
                {"key": "vo_value_delta", "label": BOQExportService._label("VO Value Delta"), "width": 10},
                {"key": "revised_value", "label": BOQExportService._label("Revised Value"), "width": 10},
                {"key": "owner_ref_no", "label": BOQExportService._label("Ref"), "width": 9},
            ]
            effective_columns = BOQExportService.apply_column_config(default_columns, column_config)

            # Get BOQ Header data
            header_data = BOQExportService.get_boq_header_data(boq_header)

            # Get tree data
            tree_data = BOQExportService.get_tree_data(boq_header)

            # Create workbook
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = BOQExportService._worksheet_title("BOQ")
            BOQExportService._apply_excel_direction(ws)

            # Define styles
            header_font = Font(bold=True, size=12)
            title_font = Font(bold=True, size=14)
            section_font = Font(bold=True)
            thin_border = Border(
                left=Side(style="thin"),
                right=Side(style="thin"),
                top=Side(style="thin"),
                bottom=Side(style="thin"),
            )
            header_fill = PatternFill(start_color="CCCCCC", end_color="CCCCCC", fill_type="solid")
            section_fill = PatternFill(start_color="E6E6E6", end_color="E6E6E6", fill_type="solid")

            # Write BOQ Header info
            last_col_letter = get_column_letter(len(effective_columns)) if effective_columns else "K"
            ws.merge_cells(f"A1:{last_col_letter}1")
            ws.cell(
                row=1,
                column=1,
                value=f"{BOQExportService._label('Bill of Quantities')}: {sanitize_spreadsheet_value(header_data['title'])}",
            )
            ws.cell(row=1, column=1).font = title_font
            ws.cell(row=1, column=1).alignment = Alignment(horizontal="center")

            ws.cell(row=2, column=1, value=f"{BOQExportService._label('Project')}:")
            ws.cell(
                row=2,
                column=2,
                value=sanitize_spreadsheet_value(
                    header_data.get("project_name", header_data.get("project", ""))
                ),
            )
            ws.cell(row=2, column=4, value=f"{BOQExportService._label('BOQ Type')}:")
            ws.cell(row=2, column=5, value=sanitize_spreadsheet_value(header_data.get("boq_type", "")))
            ws.cell(row=2, column=7, value=f"{BOQExportService._label('Status')}:")
            ws.cell(row=2, column=8, value=sanitize_spreadsheet_value(header_data.get("status", "")))

            ws.cell(row=3, column=1, value=f"{BOQExportService._label('Version')}:")
            ws.cell(row=3, column=2, value=header_data.get("version", 1))
            ws.cell(row=3, column=4, value=f"{BOQExportService._label('Total Contract Value')}:")
            ws.cell(row=3, column=5, value=header_data.get("total_contract_value", 0))
            ws.cell(row=3, column=5).number_format = "#,##0.00"
            for label_cell in ("A2", "D2", "G2", "A3", "D3"):
                ws[label_cell].alignment = Alignment(horizontal=BOQExportService._text_alignment())

            # Empty row
            row_idx = 5

            # Build column headers from effective columns
            num_cols = len(effective_columns)

            # Map column keys to data accessors and formatting
            currency_keys = {"contract_unit_price", "line_total", "vo_value_delta", "revised_value"}
            factor_keys = {"factor"}

            # Write column headers
            for col_idx, col in enumerate(effective_columns, start=1):
                col_letter = get_column_letter(col_idx)
                cell = ws.cell(row=row_idx, column=col_idx, value=col["label"])
                cell.font = header_font
                cell.alignment = Alignment(horizontal="center")
                cell.border = thin_border
                cell.fill = header_fill
                ws.column_dimensions[col_letter].width = col["width"]

            row_idx += 1

            # Write data rows
            grand_total = 0

            for node in tree_data:
                node_type = BOQExportService._label("Section" if node.get("is_group") else "Item")
                indent = node.get("indent", "")

                # Build a data dict for this node to look up by column key
                node_values = {
                    "wbs_code": sanitize_spreadsheet_value(node.get("wbs_code", "")),
                    "title": f"{indent}{sanitize_spreadsheet_value(node.get('title', ''))}",
                    "type": node_type,
                    "unit": sanitize_spreadsheet_value(node.get("unit", "")),
                    "quantity": node.get("quantity"),
                    "vo_qty_delta": node.get("vo_qty_delta", 0),
                    "revised_qty": node.get("revised_qty"),
                    "contract_unit_price": node.get("contract_unit_price"),
                    "factor": node.get("factor", 1.0),
                    "line_total": node.get("line_total") or 0,
                    "vo_value_delta": node.get("vo_value_delta", 0),
                    "revised_value": node.get("revised_value", node.get("line_total") or 0),
                    "owner_ref_no": sanitize_spreadsheet_value(node.get("owner_ref_no", "")),
                    "owner_page": sanitize_spreadsheet_value(node.get("owner_page", "")),
                    "owner_file_ref": sanitize_spreadsheet_value(node.get("owner_file_ref", "")),
                }

                if not node.get("is_group"):
                    grand_total += node_values["line_total"]

                for col_idx, col in enumerate(effective_columns, start=1):
                    key = col["key"]
                    if node.get("is_group") and key not in ("wbs_code", "title", "type"):
                        value = ""
                    else:
                        value = node_values.get(key, "")

                    cell = ws.cell(row=row_idx, column=col_idx, value=value)
                    cell.border = thin_border
                    if key in {"title", "type", "unit", "owner_ref_no", "wbs_code"}:
                        cell.alignment = Alignment(horizontal=BOQExportService._text_alignment())

                    if node.get("is_group"):
                        cell.fill = section_fill
                        if key == "title":
                            cell.font = section_font
                    else:
                        if key in currency_keys:
                            cell.number_format = "#,##0.00"
                        elif key in factor_keys:
                            cell.number_format = "0.00"
                        elif key in {"quantity", "vo_qty_delta", "revised_qty"}:
                            cell.number_format = "#,##0.00"

                row_idx += 1

            # Grand total row
            row_idx += 1
            last_col = len(effective_columns)
            # Find the line_total column index (if present)
            line_total_col_idx = None
            for col_idx, col in enumerate(effective_columns, start=1):
                if col["key"] == "line_total":
                    line_total_col_idx = col_idx
                    break

            if line_total_col_idx and line_total_col_idx > 1:
                merge_end = line_total_col_idx - 1
                ws.merge_cells(start_row=row_idx, start_column=1, end_row=row_idx, end_column=merge_end)
            cell = ws.cell(row=row_idx, column=1, value=BOQExportService._label("GRAND TOTAL"))
            cell.font = Font(bold=True, size=12)
            cell.alignment = Alignment(horizontal=BOQExportService._text_alignment())

            if line_total_col_idx:
                cell = ws.cell(row=row_idx, column=line_total_col_idx, value=grand_total)
                cell.font = Font(bold=True, size=12)
                cell.number_format = "#,##0.00"
                cell.border = thin_border

            # Save file
            from frappe.utils import now_datetime

            file_name = f"BOQ_{boq_header}_{now_datetime().strftime('%Y%m%d_%H%M%S')}.xlsx"
            file_path = BOQExportService._private_export_path(file_name)

            wb.save(file_path)

            file_doc = BOQExportService._register_private_export_file(file_name, file_path, boq_header)

            return {
                "success": True,
                "message": "Excel file generated successfully",
                "file_url": file_doc.file_url,
                "file_name": file_name,
            }

        except Exception as e:
            frappe.log_error(f"Excel export error: {str(e)}", "BOQ Export")
            return {"success": False, "error": str(e)}

    @staticmethod
    def _render_template(template_name: str, context: dict) -> str:
        """Render a Jinja template from the app's templates directory."""
        import os

        # Get the absolute path to the templates directory
        app_path = frappe.get_app_path("construction")
        # Defense-in-depth: reject path traversal in template_name
        if not template_name or "/" in template_name or "\\" in template_name or ".." in template_name:
            frappe.throw(_("Invalid template name: {0}").format(template_name), frappe.ValidationError)
        template_path = os.path.join(app_path, "templates", template_name)
        with open(template_path, "r") as f:
            template_str = f.read()
        # The body comes from a repository template after rejecting path separators and traversal.
        # nosemgrep: frappe-ssti -- audited repository template source
        return frappe.render_template(template_str, context)

    @staticmethod
    def export_to_pdf(boq_header: str, column_config: str | None = None) -> Dict:
        """Export complete BOQ to PDF."""
        try:
            from construction.services import wp06_scope
        except (ImportError, AssertionError):
            wp06_scope = None
        if wp06_scope is not None:
            wp06_scope.deny_restricted_output(
                action="export_data", target_doctype="BOQ Header", target_name=boq_header
            )
        try:
            from frappe.utils import now_datetime
            from frappe.utils.pdf import get_pdf

            # Default columns for full BOQ export
            default_columns = [
                {"key": "wbs_code", "label": "WBS Code", "width": 12},
                {"key": "title", "label": "Title / Description", "width": 30},
                {"key": "type", "label": "Type", "width": 6},
                {"key": "unit", "label": "Unit", "width": 5},
                {"key": "quantity", "label": "Quantity", "width": 8},
                {"key": "vo_qty_delta", "label": "VO Qty Delta", "width": 8},
                {"key": "revised_qty", "label": "Revised Qty", "width": 8},
                {"key": "contract_unit_price", "label": "Unit Price", "width": 10},
                {"key": "factor", "label": "Factor", "width": 5},
                {"key": "line_total", "label": "Line Total", "width": 10},
                {"key": "vo_value_delta", "label": "VO Value Delta", "width": 10},
                {"key": "revised_value", "label": "Revised Value", "width": 10},
                {"key": "owner_ref_no", "label": "Ref", "width": 9},
            ]
            effective_columns = BOQExportService.apply_column_config(default_columns, column_config)
            for col in effective_columns:
                col["label"] = BOQExportService._label(col["label"])

            header_data = BOQExportService.get_boq_header_data(boq_header)
            tree_data = BOQExportService.get_tree_data(boq_header)
            grand_total = sum(
                node.get("line_total", 0) or 0 for node in tree_data if not node.get("is_group")
            )
            context = {
                "header": header_data,
                "items": tree_data,
                "grand_total": grand_total,
                "columns": effective_columns,
                "export_date": now_datetime().strftime("%Y-%m-%d %H:%M"),
                "company": frappe.defaults.get_user_default("Company") or "Company",
                **BOQExportService._print_context(),
            }
            html = BOQExportService._render_template("boq_print_format.html", context)
            pdf_data = get_pdf(html)

            file_name = f"BOQ_{boq_header}_{now_datetime().strftime('%Y%m%d_%H%M%S')}.pdf"
            file_path = BOQExportService._private_export_path(file_name)
            with open(file_path, "wb") as f:
                f.write(pdf_data)

            file_doc = BOQExportService._register_private_export_file(file_name, file_path, boq_header)

            return {
                "success": True,
                "message": "BOQ PDF exported successfully",
                "file_url": file_doc.file_url,
                "file_name": file_name,
            }

        except Exception as e:
            frappe.log_error(f"PDF export error: {str(e)}", "BOQ Export")
            return {"success": False, "error": str(e)}

    @staticmethod
    def export_header_to_pdf(boq_header: str, column_config: str | None = None) -> Dict:
        """Export BOQ Header summary to PDF."""
        try:
            from construction.services import wp06_scope
        except (ImportError, AssertionError):
            wp06_scope = None
        if wp06_scope is not None:
            wp06_scope.deny_restricted_output(
                action="export_data", target_doctype="BOQ Header", target_name=boq_header
            )
        try:
            from frappe.utils import now_datetime
            from frappe.utils.pdf import get_pdf

            # Default columns for header-only export
            default_columns = [
                {"key": "name", "label": "BOQ ID", "width": 15},
                {"key": "title", "label": "Title", "width": 20},
                {"key": "project_name", "label": "Project", "width": 20},
                {"key": "boq_type", "label": "BOQ Type", "width": 10},
                {"key": "status", "label": "Status", "width": 10},
                {"key": "version", "label": "Version", "width": 8},
                {"key": "total_contract_value", "label": "Total Contract Value", "width": 15},
                {"key": "total_budgeted_cost", "label": "Total Budgeted Cost", "width": 15},
                {"key": "created_on", "label": "Created On", "width": 12},
                {"key": "modified_on", "label": "Modified On", "width": 12},
            ]
            effective_columns = BOQExportService.apply_column_config(default_columns, column_config)
            for col in effective_columns:
                col["label"] = BOQExportService._label(col["label"])

            header_data = BOQExportService.get_boq_header_data(boq_header)
            context = {
                "header": header_data,
                "columns": effective_columns,
                "export_date": now_datetime().strftime("%Y-%m-%d %H:%M"),
                "company": frappe.defaults.get_user_default("Company") or "Company",
                **BOQExportService._print_context(),
            }
            html = BOQExportService._render_template("boq_header_print.html", context)
            pdf_data = get_pdf(html)

            file_name = f"BOQ_Header_{boq_header}_{now_datetime().strftime('%Y%m%d_%H%M%S')}.pdf"
            file_path = BOQExportService._private_export_path(file_name)
            with open(file_path, "wb") as f:
                f.write(pdf_data)

            file_doc = BOQExportService._register_private_export_file(file_name, file_path, boq_header)

            return {
                "success": True,
                "message": "BOQ Header PDF exported successfully",
                "file_url": file_doc.file_url,
                "file_name": file_name,
            }

        except Exception as e:
            frappe.log_error(f"PDF export error: {str(e)}", "BOQ Export")
            return {"success": False, "error": str(e)}

    @staticmethod
    def _private_export_path(file_name: str) -> str:
        private_dir = frappe.get_site_path("private", "files")
        os.makedirs(private_dir, exist_ok=True)
        return os.path.join(private_dir, file_name)

    @staticmethod
    def _register_private_export_file(file_name: str, file_path: str, boq_header: str):
        file_doc = frappe.get_doc(
            {
                "doctype": "File",
                "file_name": file_name,
                "file_url": f"/private/files/{file_name}",
                "attached_to_doctype": "BOQ Header",
                "attached_to_name": boq_header,
                "folder": "Home/Attachments",
                "is_private": 1,
            }
        )
        file_doc.insert(ignore_permissions=True)
        stored_path = frappe.get_site_path(file_doc.file_url.lstrip("/"))
        if file_path != stored_path and os.path.exists(file_path):
            os.remove(file_path)
        return file_doc

    @staticmethod
    def _f5_safe_text(value):
        if value is None:
            return ""
        return sanitize_spreadsheet_value(str(value))

    @staticmethod
    def _f5_number_or_text(value):
        if value is None or str(value).strip() == "":
            return ""
        try:
            from decimal import Decimal

            return float(Decimal(str(value)))
        except Exception:
            return BOQExportService._f5_safe_text(value)

    @staticmethod
    def _f5_set_cell(ws, row, column, value, *, bold=False, fill=None, border=None, number_format=None):
        from openpyxl.styles import Alignment, Font

        cell = ws.cell(row=row, column=column, value=value)
        if bold or fill or border or number_format:
            if bold:
                cell.font = Font(bold=True)
            if fill is not None:
                cell.fill = fill
            if border is not None:
                cell.border = border
            if number_format:
                cell.number_format = number_format
            cell.alignment = Alignment(horizontal=BOQExportService._text_alignment(), vertical="center")
        return cell

    @staticmethod
    def _f5_check_export_permissions(headers, user=None):
        user = user or frappe.session.user
        if not headers:
            if user != "Administrator":
                frappe.throw(_("Not permitted."), frappe.PermissionError)
            return
        for header in headers:
            frappe.has_permission("BOQ Header", "export", doc=header, user=user, throw=True)

    @staticmethod
    def export_location_progress_report_to_excel(
        project: str,
        boq_header: str | None = None,
        boq_item: str | None = None,
        *,
        boq_item_stage: str | None = None,
        execution_breakdown: str | None = None,
        project_location: str | None = None,
        measurement_date=None,
        uom: str | None = None,
        search: str | None = None,
        user: str | None = None,
        include_bytes: bool = False,
    ) -> Dict:
        """Build the scoped bilingual location progress report Excel workbook in memory."""
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill

        from construction.services import location_matrix as matrix

        user = user or frappe.session.user
        try:
            from construction.services import wp06_scope
        except (ImportError, AssertionError):
            wp06_scope = None
        if wp06_scope is not None:
            wp06_scope.deny_restricted_output(
                action="export_data",
                target_doctype="BOQ Header",
                target_name=boq_header,
                user=user,
            )
        payload = matrix.get_location_progress_report(
            project,
            boq_header,
            boq_item,
            boq_item_stage=boq_item_stage,
            execution_breakdown=execution_breakdown,
            project_location=project_location,
            measurement_date=measurement_date,
            uom=uom,
            search=search,
            page=1,
            page_size=matrix.MAX_REPORT_EXPORT_ROWS,
            allow_export=True,
        )
        headers = [row.get("name") for row in payload.get("headers") or [] if row.get("name")]
        BOQExportService._f5_check_export_permissions(headers, user=user)

        wb = Workbook()
        ws = wb.active
        ws.title = BOQExportService._worksheet_title("Location Progress Report")
        BOQExportService._apply_excel_direction(ws)
        title_font = Font(bold=True, size=14)
        header_font = Font(bold=True, size=11)
        header_fill = PatternFill(start_color="CCCCCC", end_color="CCCCCC", fill_type="solid")
        label_fill = PatternFill(start_color="D3D3D3", end_color="D3D3D3", fill_type="solid")

        ws.cell(row=1, column=1, value=BOQExportService._label("Location Progress Report")).font = title_font
        ws.cell(row=2, column=1, value=f"{BOQExportService._label('Project')}:")
        ws.cell(row=2, column=2, value=BOQExportService._f5_safe_text(payload.get("project_name")))
        ws.cell(row=2, column=4, value=f"{BOQExportService._label('BOQ Header')}:")
        ws.cell(row=2, column=5, value=BOQExportService._f5_safe_text(boq_header or ""))
        ws.cell(row=2, column=7, value=f"{BOQExportService._label('Measurement Date')}:")
        ws.cell(row=2, column=8, value=BOQExportService._f5_safe_text(payload.get("measurement_date")))
        ws.cell(row=3, column=1, value=f"{BOQExportService._label('Unit')}:")
        ws.cell(row=3, column=2, value=BOQExportService._f5_safe_text(payload.get("uom") or ""))
        ws.cell(row=3, column=4, value=f"{BOQExportService._label('Complete view')}:")
        ws.cell(
            row=3,
            column=5,
            value=BOQExportService._f5_safe_text(
                "Yes" if payload.get("complete") else BOQExportService._label("Visible subtotal only")
            ),
        )
        ws.cell(row=4, column=1, value=BOQExportService._label("Visible subtotal"))
        ws.cell(row=4, column=2, value=BOQExportService._f5_safe_text(payload.get("reason") or ""))
        ws.cell(
            row=4,
            column=4,
            value=BOQExportService._f5_safe_text(
                BOQExportService._label(
                    "Evidence exists in the workbook; no villa cash attribution or ledger posting is created."
                )
            ),
        )
        ws.cell(
            row=4,
            column=9,
            value=BOQExportService._f5_safe_text(
                BOQExportService._label("Workbook rows are formula-sanitized.")
            ),
        )

        columns = [
            ("Location Code", "location_code", 16),
            ("Villa / unit", "name", 16),
            ("Title (English)", "title_en", 26),
            ("Title (Arabic)", "title_ar", 26),
            ("Actual Villa No", "actual_villa_no", 14),
            ("Plot No", "plot_no", 12),
            ("Zone", "zone", 12),
            ("BOQ Header", "boq_header", 16),
            ("Unit", "uom", 8),
            ("Accepted Qty", "accepted_total_qty", 14),
            ("Effective Plan Qty", "effective_plan_total_qty", 18),
            ("Executed %", "executed_percent", 12),
            ("Totals by UOM", "totals_by_uom_text", 28),
        ]
        row_idx = 6
        for col_idx, (label, _key, width) in enumerate(columns, start=1):
            cell = BOQExportService._f5_set_cell(
                ws,
                row_idx,
                col_idx,
                BOQExportService._label(label),
                bold=True,
                fill=header_fill,
                border=None,
            )
            cell.font = header_font
            cell.fill = header_fill
            column_letter = ws.cell(row=1, column=col_idx).column_letter
            ws.column_dimensions[column_letter].width = width
        row_idx += 1
        for unit in payload.get("rows") or []:
            totals_by_uom = unit.get("totals_by_uom") or {}
            totals_text = "; ".join(
                f"{key}: {value.get('accepted_total_qty', '')} / {value.get('effective_plan_total_qty', '')}"
                for key, value in sorted(totals_by_uom.items())
            )
            for col_idx, (_label, key, _width) in enumerate(columns, start=1):
                if key == "totals_by_uom_text":
                    value = BOQExportService._f5_safe_text(totals_text)
                elif key in ("accepted_total_qty", "effective_plan_total_qty"):
                    value = BOQExportService._f5_number_or_text(unit.get(key))
                elif key == "executed_percent":
                    value = BOQExportService._f5_safe_text(unit.get(key))
                else:
                    value = BOQExportService._f5_safe_text(unit.get(key))
                BOQExportService._f5_set_cell(ws, row_idx, col_idx, value)
            row_idx += 1

        row_idx += 1
        subtotal = payload.get("subtotal") or {}
        ws.cell(row=row_idx, column=1, value=BOQExportService._label("Visible subtotal")).font = Font(
            bold=True, size=12
        )
        for col_idx, (label, _key, _width) in enumerate(columns, start=1):
            ws.cell(row=row_idx, column=col_idx).fill = label_fill
            ws.cell(row=row_idx, column=col_idx).font = Font(bold=True)
        row_idx += 1
        by_uom = subtotal.get("by_uom") or {}
        for uom_key in sorted(by_uom):
            bucket = by_uom[uom_key]
            ws.cell(row=row_idx, column=1, value=BOQExportService._f5_safe_text(uom_key))
            ws.cell(row=row_idx, column=9, value=BOQExportService._f5_safe_text(uom_key))
            ws.cell(
                row=row_idx,
                column=10,
                value=BOQExportService._f5_number_or_text(bucket.get("accepted_total_qty")),
            )
            ws.cell(
                row=row_idx,
                column=11,
                value=BOQExportService._f5_number_or_text(bucket.get("effective_plan_total_qty")),
            )
            ws.cell(
                row=row_idx, column=12, value=BOQExportService._f5_safe_text(bucket.get("executed_percent"))
            )
            row_idx += 1
        if not by_uom:
            ws.cell(
                row=row_idx,
                column=10,
                value=BOQExportService._f5_number_or_text(subtotal.get("accepted_total_qty")),
            )
            ws.cell(
                row=row_idx,
                column=11,
                value=BOQExportService._f5_number_or_text(subtotal.get("effective_plan_total_qty")),
            )
            ws.cell(
                row=row_idx, column=12, value=BOQExportService._f5_safe_text(subtotal.get("executed_percent"))
            )
            row_idx += 1

        # Drilldown / audit trail sheet.
        detail_ws = wb.create_sheet(BOQExportService._worksheet_title("Location Drilldown"))
        BOQExportService._apply_excel_direction(detail_ws)
        detail_columns = [
            "BOQ Header",
            "Location Code",
            "Villa / unit",
            "Title (English)",
            "Title (Arabic)",
            "BOQ Item",
            "BOQ Item Stage",
            "Stage",
            "Policy Mode",
            "Stage",
            "QS Note %",
            "QS Note Ref",
            "Progress Measurement",
            "Measurement Line",
            "Measurement Date",
            "Measurement Type",
            "QS Accepted On",
            "Period Delta",
        ]
        detail_idx = 1
        for col_idx, label in enumerate(detail_columns, start=1):
            cell = detail_ws.cell(row=detail_idx, column=col_idx, value=BOQExportService._label(label))
            cell.font = header_font
            cell.fill = header_fill
        detail_idx += 1
        for unit in payload.get("rows") or []:
            for item in unit.get("items") or []:
                for stage in item.get("stages") or []:
                    stage_audit = stage.get("audit_trail") or []
                    base = {
                        "BOQ Header": unit.get("boq_header"),
                        "Location Code": unit.get("location_code"),
                        "Villa / unit": unit.get("name"),
                        "Title (English)": unit.get("title_en"),
                        "Title (Arabic)": unit.get("title_ar"),
                        "BOQ Item": item.get("boq_item"),
                        "BOQ Item Stage": stage.get("boq_item_stage"),
                        "Stage": stage.get("stage_name") or stage.get("stage_code"),
                        "Policy Mode": stage.get("policy_mode"),
                        "QS Note %": (stage.get("qs_note") or {}).get("percent_retention"),
                        "QS Note Ref": (stage.get("qs_note") or {}).get("retention_note_ref"),
                    }
                    if not stage_audit:
                        values = [BOQExportService._f5_safe_text(base.get(label)) for label in detail_columns]
                        for col_idx, value in enumerate(values, start=1):
                            BOQExportService._f5_set_cell(detail_ws, detail_idx, col_idx, value)
                        detail_idx += 1
                    for audit in stage_audit:
                        row_values = {
                            **base,
                            "Progress Measurement": audit.get("progress_measurement"),
                            "Measurement Line": audit.get("measurement_line"),
                            "Measurement Date": audit.get("measurement_date"),
                            "Measurement Type": audit.get("measurement_type"),
                            "QS Accepted On": audit.get("qs_accepted_on"),
                            "Period Delta": audit.get("period_qty_delta"),
                        }
                        for col_idx, label in enumerate(detail_columns, start=1):
                            BOQExportService._f5_set_cell(
                                detail_ws,
                                detail_idx,
                                col_idx,
                                BOQExportService._f5_safe_text(row_values.get(label)),
                            )
                        detail_idx += 1
        for col_idx, width in enumerate(
            (16, 14, 16, 22, 22, 16, 16, 18, 16, 18, 12, 16, 18, 16, 14, 18, 18, 12), start=1
        ):
            detail_ws.column_dimensions[detail_ws.cell(row=1, column=col_idx).column_letter].width = width

        # Aggregate items are separate and never attributed to villas.
        if payload.get("aggregate_items"):
            agg_ws = wb.create_sheet(BOQExportService._worksheet_title("Aggregate Items"))
            BOQExportService._apply_excel_direction(agg_ws)
            agg_columns = [
                "BOQ Header",
                "BOQ Item",
                "Title / Description",
                "BOQ Item Stage",
                "Unit",
                "Policy Mode",
                "Accepted Qty",
                "Progress Measurement",
                "Measurement Line",
                "Period Delta",
                "Villa / unit",
            ]
            for col_idx, label in enumerate(agg_columns, start=1):
                cell = agg_ws.cell(row=1, column=col_idx, value=BOQExportService._label(label))
                cell.font = header_font
                cell.fill = header_fill
            agg_ws.cell(
                row=2,
                column=1,
                value=BOQExportService._label("Aggregate items are not attributed to villas."),
            )
            agg_idx = 3
            for agg in payload.get("aggregate_items") or []:
                for audit in agg.get("audit_trail") or [None]:
                    row_values = {
                        "BOQ Header": agg.get("boq_header"),
                        "BOQ Item": agg.get("boq_item"),
                        "Title / Description": agg.get("boq_item_title"),
                        "BOQ Item Stage": agg.get("boq_item_stage"),
                        "Unit": agg.get("uom"),
                        "Policy Mode": agg.get("policy_mode"),
                        "Accepted Qty": agg.get("accepted_total_qty"),
                        "Progress Measurement": (audit or {}).get("progress_measurement"),
                        "Measurement Line": (audit or {}).get("measurement_line"),
                        "Period Delta": (audit or {}).get("period_qty_delta"),
                        "Villa / unit": "",
                    }
                    for col_idx, label in enumerate(agg_columns, start=1):
                        BOQExportService._f5_set_cell(
                            agg_ws,
                            agg_idx,
                            col_idx,
                            BOQExportService._f5_safe_text(row_values.get(label)),
                        )
                    agg_idx += 1

        file_name = matrix.build_location_export_file_name(
            "REPORT",
            project,
            boq_header,
            payload.get("scope_fingerprint") or matrix.export_scope_fingerprint(project, boq_header, user),
            extension=".xlsx",
        )
        buffer = io.BytesIO()
        wb.save(buffer)
        result = {
            "success": True,
            "message": "Location progress report Excel file generated successfully",
            "file_name": file_name,
            "row_count": payload.get("row_count", 0),
            "truncated": bool(payload.get("truncated")),
            "complete": bool(payload.get("complete")),
            "visible_subtotal": True,
            "uom": payload.get("uom"),
            "scope_fingerprint": payload.get("scope_fingerprint"),
            "no_villa_cash_attribution": True,
            "ledger_posting": False,
            "persistent_file": False,
        }
        if include_bytes:
            result["file_bytes"] = buffer.getvalue()
        return result

    @staticmethod
    def export_location_matrix_to_excel(
        project: str,
        boq_header: str,
        boq_item: str,
        *,
        boq_item_stage: str | None = None,
        execution_breakdown: str | None = None,
        project_location: str | None = None,
        measurement_date=None,
        uom: str | None = None,
        user: str | None = None,
        include_bytes: bool = False,
    ) -> Dict:
        """Build the scoped bilingual Site x Stage x Villa matrix workbook in memory."""
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill

        from construction.services import location_matrix as matrix

        user = user or frappe.session.user
        try:
            from construction.services import wp06_scope
        except (ImportError, AssertionError):
            wp06_scope = None
        if wp06_scope is not None:
            wp06_scope.deny_restricted_output(
                action="export_data",
                target_doctype="BOQ Header",
                target_name=boq_header,
                user=user,
            )
        payload = matrix.get_location_matrix(
            project,
            boq_header,
            boq_item,
            boq_item_stage=boq_item_stage,
            measurement_date=measurement_date,
            execution_breakdown=execution_breakdown,
            project_location=project_location,
            uom=uom,
        )
        BOQExportService._f5_check_export_permissions([boq_header], user=user)
        scope_fp = matrix.export_scope_fingerprint(project, boq_header, user)
        wb = Workbook()
        ws = wb.active
        ws.title = BOQExportService._worksheet_title("Location Progress Matrix")
        BOQExportService._apply_excel_direction(ws)
        title_font = Font(bold=True, size=14)
        header_font = Font(bold=True, size=11)
        header_fill = PatternFill(start_color="CCCCCC", end_color="CCCCCC", fill_type="solid")
        label_fill = PatternFill(start_color="D3D3D3", end_color="D3D3D3", fill_type="solid")

        ws.cell(row=1, column=1, value=BOQExportService._label("Location Progress Matrix")).font = title_font
        ws.cell(row=2, column=1, value=f"{BOQExportService._label('Project')}:")
        ws.cell(row=2, column=2, value=BOQExportService._f5_safe_text(project))
        ws.cell(row=2, column=4, value=f"{BOQExportService._label('BOQ Header')}:")
        ws.cell(row=2, column=5, value=BOQExportService._f5_safe_text(boq_header))
        ws.cell(row=2, column=7, value=f"{BOQExportService._label('BOQ Item')}:")
        ws.cell(row=2, column=8, value=BOQExportService._f5_safe_text(payload.get("boq_item_title")))
        ws.cell(row=3, column=1, value=f"{BOQExportService._label('Unit')}:")
        ws.cell(row=3, column=2, value=BOQExportService._f5_safe_text(payload.get("uom")))
        ws.cell(row=3, column=4, value=f"{BOQExportService._label('Measurement Date')}:")
        ws.cell(row=3, column=5, value=BOQExportService._f5_safe_text(payload.get("measurement_date")))
        ws.cell(row=3, column=7, value=BOQExportService._label("Visible subtotal"))
        ws.cell(
            row=3,
            column=8,
            value=BOQExportService._f5_safe_text(
                "Yes" if payload.get("complete") else BOQExportService._label("Visible subtotal only")
            ),
        )
        ws.cell(
            row=4,
            column=1,
            value=BOQExportService._f5_safe_text(
                BOQExportService._label(
                    "Evidence exists in the workbook; no villa cash attribution or ledger posting is created."
                )
            ),
        )

        stages = payload.get("stages") or []
        columns = [
            ("Location Code", 16),
            ("Villa / unit", 16),
            ("Title (English)", 24),
            ("Title (Arabic)", 24),
            ("Actual Villa No", 14),
            ("Plot No", 12),
        ]
        for stage in stages:
            stage_label = stage.get("stage_name") or stage.get("stage_code") or stage.get("name")
            columns.append((f"{stage_label} ({stage.get('policy_mode') or ''})".strip(), 18))
        columns.extend(
            [
                ("Accepted Qty", 14),
                ("Effective Plan Qty", 18),
                ("Executed %", 12),
            ]
        )
        row_idx = 6
        for col_idx, (label, width) in enumerate(columns, start=1):
            cell = ws.cell(row=row_idx, column=col_idx, value=BOQExportService._label(label))
            cell.font = header_font
            cell.fill = header_fill
            ws.column_dimensions[cell.column_letter].width = width
        row_idx += 1
        for row in payload.get("rows") or []:
            cells = row.get("cells") or {}
            values = [
                BOQExportService._f5_safe_text(row.get("location_code")),
                BOQExportService._f5_safe_text(row.get("name")),
                BOQExportService._f5_safe_text(row.get("title_en")),
                BOQExportService._f5_safe_text(row.get("title_ar")),
                BOQExportService._f5_safe_text(row.get("actual_villa_no")),
                BOQExportService._f5_safe_text(row.get("plot_no")),
            ]
            for stage in stages:
                cell_data = cells.get(stage.get("name")) or {}
                values.append(BOQExportService._f5_number_or_text(cell_data.get("prior_accepted_qty")))
            values.extend(
                [
                    BOQExportService._f5_number_or_text(row.get("accepted_total_qty")),
                    BOQExportService._f5_number_or_text(row.get("effective_plan_total_qty")),
                    BOQExportService._f5_safe_text(row.get("executed_percent")),
                ]
            )
            for col_idx, value in enumerate(values, start=1):
                BOQExportService._f5_set_cell(ws, row_idx, col_idx, value)
            row_idx += 1

        row_idx += 1
        subtotal = payload.get("subtotal") or {}
        for col_idx in range(1, len(columns) + 1):
            ws.cell(row=row_idx, column=col_idx).fill = label_fill
        ws.cell(row=row_idx, column=1, value=BOQExportService._label("Visible subtotal")).font = Font(
            bold=True, size=12
        )
        for stage in stages:
            col_idx = 7 + stages.index(stage)
            stage_total = (subtotal.get("by_stage") or {}).get(stage.get("name")) or {}
            ws.cell(
                row=row_idx,
                column=col_idx,
                value=BOQExportService._f5_number_or_text(stage_total.get("accepted_qty")),
            ).font = Font(bold=True)
        total_col = 7 + len(stages)
        ws.cell(
            row=row_idx,
            column=total_col,
            value=BOQExportService._f5_number_or_text(subtotal.get("accepted_total_qty")),
        ).font = Font(bold=True)
        ws.cell(
            row=row_idx,
            column=total_col + 1,
            value=BOQExportService._f5_number_or_text(subtotal.get("effective_plan_total_qty")),
        ).font = Font(bold=True)
        ws.cell(
            row=row_idx,
            column=total_col + 2,
            value=BOQExportService._f5_safe_text(subtotal.get("executed_percent")),
        ).font = Font(bold=True)

        detail_ws = wb.create_sheet(BOQExportService._worksheet_title("Location Drilldown"))
        BOQExportService._apply_excel_direction(detail_ws)
        audit_columns = [
            "Location Code",
            "Villa / unit",
            "BOQ Item",
            "Stage",
            "Policy Mode",
            "Progress Measurement",
            "Measurement Line",
            "Measurement Type",
            "Measurement Date",
            "QS Accepted On",
            "Period Delta",
            "QS Note %",
            "QS Note Ref",
        ]
        for col_idx, label in enumerate(audit_columns, start=1):
            cell = detail_ws.cell(row=1, column=col_idx, value=BOQExportService._label(label))
            cell.font = header_font
            cell.fill = header_fill
            detail_ws.column_dimensions[cell.column_letter].width = 18
        audit_idx = 2
        for row in payload.get("rows") or []:
            for stage_id, cell_data in (row.get("cells") or {}).items():
                audits = cell_data.get("audit_trail") or []
                stage_meta = next((s for s in stages if s.get("name") == stage_id), {})
                base = {
                    "Location Code": row.get("location_code"),
                    "Villa / unit": row.get("name"),
                    "BOQ Item": payload.get("boq_item"),
                    "Stage": stage_meta.get("stage_name") or stage_meta.get("stage_code") or stage_id,
                    "Policy Mode": cell_data.get("policy_mode"),
                    "QS Note %": (cell_data.get("qs_note") or {}).get("percent_retention"),
                    "QS Note Ref": (cell_data.get("qs_note") or {}).get("retention_note_ref"),
                }
                if not audits:
                    values = [BOQExportService._f5_safe_text(base.get(label)) for label in audit_columns]
                    for col_idx, value in enumerate(values, start=1):
                        BOQExportService._f5_set_cell(detail_ws, audit_idx, col_idx, value)
                    audit_idx += 1
                for audit in audits:
                    row_values = {
                        **base,
                        "Progress Measurement": audit.get("progress_measurement"),
                        "Measurement Line": audit.get("measurement_line"),
                        "Measurement Type": audit.get("measurement_type"),
                        "Measurement Date": audit.get("measurement_date"),
                        "QS Accepted On": audit.get("qs_accepted_on"),
                        "Period Delta": audit.get("period_qty_delta"),
                    }
                    for col_idx, label in enumerate(audit_columns, start=1):
                        BOQExportService._f5_set_cell(
                            detail_ws,
                            audit_idx,
                            col_idx,
                            BOQExportService._f5_safe_text(row_values.get(label)),
                        )
                    audit_idx += 1

        file_name = matrix.build_location_export_file_name(
            "MATRIX", project, boq_header, scope_fp, extension=".xlsx"
        )
        buffer = io.BytesIO()
        wb.save(buffer)
        result = {
            "success": True,
            "message": "Location matrix Excel file generated successfully",
            "file_name": file_name,
            "row_count": len(payload.get("rows") or []),
            "truncated": False,
            "complete": bool(payload.get("complete")),
            "visible_subtotal": True,
            "uom": payload.get("uom"),
            "scope_fingerprint": scope_fp,
            "no_villa_cash_attribution": True,
            "ledger_posting": False,
            "persistent_file": False,
        }
        if include_bytes:
            result["file_bytes"] = buffer.getvalue()
        return result

    @staticmethod
    def export_location_quantity_audit_to_excel(
        project: str,
        boq_header: str,
        *,
        boq_item: str | None = None,
        boq_item_stage: str | None = None,
        execution_breakdown: str | None = None,
        as_of_date=None,
        user: str | None = None,
        include_bytes: bool = False,
    ) -> Dict:
        """Build the scoped QS/Finance quantity/location audit workbook in memory."""
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill

        from construction.services import boq_rollup_audit as audit
        from construction.services import location_matrix as matrix

        user = user or frappe.session.user
        try:
            from construction.services import wp06_scope
        except (ImportError, AssertionError):
            wp06_scope = None
        if wp06_scope is not None:
            wp06_scope.deny_restricted_output(
                action="export_data",
                target_doctype="BOQ Header",
                target_name=boq_header,
                user=user,
            )
        payload = audit.audit_boq_location_quantities(
            project,
            boq_header,
            boq_item=boq_item,
            boq_item_stage=boq_item_stage,
            execution_breakdown=execution_breakdown,
            as_of_date=as_of_date,
            user=user,
        )
        BOQExportService._f5_check_export_permissions([boq_header], user=user)
        scope_fp = matrix.export_scope_fingerprint(project, boq_header, user)
        wb = Workbook()
        ws = wb.active
        ws.title = BOQExportService._worksheet_title("Location Quantity Audit")
        BOQExportService._apply_excel_direction(ws)
        title_font = Font(bold=True, size=14)
        header_font = Font(bold=True, size=11)
        header_fill = PatternFill(start_color="CCCCCC", end_color="CCCCCC", fill_type="solid")
        ws.cell(row=1, column=1, value=BOQExportService._label("Location Quantity Audit")).font = title_font
        ws.cell(row=2, column=1, value=f"{BOQExportService._label('Project')}:")
        ws.cell(row=2, column=2, value=BOQExportService._f5_safe_text(project))
        ws.cell(row=2, column=4, value=f"{BOQExportService._label('BOQ Header')}:")
        ws.cell(row=2, column=5, value=BOQExportService._f5_safe_text(boq_header))
        ws.cell(row=2, column=7, value=f"{BOQExportService._label('Measurement Date')}:")
        ws.cell(row=2, column=8, value=BOQExportService._f5_safe_text(payload.get("as_of_date")))
        ws.cell(row=3, column=1, value=BOQExportService._label("Quantity Audit Discrepancies"))
        discrepancies = payload.get("discrepancies") or []
        disc_columns = [
            "Discrepancy Type",
            "BOQ Item",
            "BOQ Item Stage",
            "Villa / unit",
            "Location Code",
            "Title (English)",
            "Title (Arabic)",
            "Unit",
            "Stored Qty",
            "Independent Qty",
            "Variance",
        ]
        row_idx = 5
        for col_idx, label in enumerate(disc_columns, start=1):
            cell = ws.cell(row=row_idx, column=col_idx, value=BOQExportService._label(label))
            cell.font = header_font
            cell.fill = header_fill
            ws.column_dimensions[cell.column_letter].width = 18
        row_idx += 1
        for item in discrepancies:
            row_values = [
                item.get("discrepancy_type"),
                item.get("boq_item"),
                item.get("boq_item_stage"),
                item.get("project_location"),
                item.get("location_code"),
                item.get("title_en"),
                item.get("title_ar"),
                item.get("uom"),
                item.get("stored_qty"),
                item.get("independent_qty"),
                item.get("variance"),
            ]
            for col_idx, value in enumerate(row_values, start=1):
                BOQExportService._f5_set_cell(ws, row_idx, col_idx, BOQExportService._f5_safe_text(value))
            row_idx += 1
        if not discrepancies:
            ws.cell(
                row=row_idx,
                column=1,
                value=BOQExportService._f5_safe_text(payload.get("summary", {}).get("clean")),
            )
            row_idx += 1

        precision_ws = wb.create_sheet(BOQExportService._worksheet_title("Precision Exceptions"))
        BOQExportService._apply_excel_direction(precision_ws)
        precision_columns = [
            "Progress Measurement",
            "Measurement Line",
            "Measurement Date",
            "BOQ Item",
            "BOQ Item Stage",
            "Villa / unit",
            "Raw Value",
            "Classification",
            "Read Only",
        ]
        for col_idx, label in enumerate(precision_columns, start=1):
            cell = precision_ws.cell(row=1, column=col_idx, value=BOQExportService._label(label))
            cell.font = header_font
            cell.fill = header_fill
            precision_ws.column_dimensions[cell.column_letter].width = 18
        p_idx = 2
        for row in (payload.get("precision_exceptions") or []) + (
            payload.get("new_precision_violations") or []
        ):
            row_values = {
                "Progress Measurement": row.get("progress_measurement"),
                "Measurement Line": row.get("measurement_line"),
                "Measurement Date": row.get("measurement_date"),
                "BOQ Item": row.get("boq_item"),
                "BOQ Item Stage": row.get("boq_item_stage"),
                "Villa / unit": row.get("project_location"),
                "Raw Value": row.get("raw_value"),
                "Classification": row.get("classification"),
                "Read Only": "Yes" if row.get("read_only") else "No",
            }
            for col_idx, label in enumerate(precision_columns, start=1):
                BOQExportService._f5_set_cell(
                    precision_ws,
                    p_idx,
                    col_idx,
                    BOQExportService._f5_safe_text(row_values.get(label)),
                )
            p_idx += 1

        file_name = matrix.build_location_export_file_name(
            "AUDIT", project, boq_header, scope_fp, extension=".xlsx"
        )
        buffer = io.BytesIO()
        wb.save(buffer)
        result = {
            "success": True,
            "message": "Location quantity audit Excel file generated successfully",
            "file_name": file_name,
            "discrepancy_count": len(discrepancies),
            "clean": bool(payload.get("summary", {}).get("clean")),
            "scope_fingerprint": scope_fp,
            "no_villa_cash_attribution": True,
            "ledger_posting": False,
            "persistent_file": False,
        }
        if include_bytes:
            result["file_bytes"] = buffer.getvalue()
        return result

    @staticmethod
    def get_section_rollup(structure_name: str) -> float:
        """Calculate rollup total for a section."""
        try:
            # Get the structure
            structure = frappe.get_doc("BOQ Structure", structure_name)

            # Get all descendants using lft/rgt
            descendants = frappe.get_all(
                "BOQ Structure",
                filters={
                    "boq_header": structure.boq_header,
                    "lft": [">=", structure.lft],
                    "rgt": ["<=", structure.rgt],
                },
                fields=["name"],
            )

            descendant_names = [d["name"] for d in descendants]

            if not descendant_names:
                return 0

            # Get total from BOQ Items for these structures
            total = frappe.db.sql(
                """
				SELECT COALESCE(SUM(line_total), 0) as total
				FROM `tabBOQ Item`
				WHERE structure IN %(structures)s
			""",
                {"structures": tuple(descendant_names)},
            )

            return total[0][0] if total else 0

        except Exception as e:
            frappe.log_error(f"Rollup calculation error: {str(e)}", "BOQ Export")
            return 0
