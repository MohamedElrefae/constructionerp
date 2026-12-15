"""Bilingual EN/AR RTL IPC Certificate Print Package Context Service (Slice 2B).

Enforces:
- Whole-IPC fail-closed §15 authorization via caller session (`frappe.has_permission`).
- Pure `Decimal` formatting and EN/AR amount-in-words (zero binary `flt()`/`float()`).
- Owner schedule A-R mapping (`FD-08` / §17.1), Financial Bridge & Balances (`AD-07` / `FD-07`),
  multi-party signature blocks, Measurement Evidence Index, and toggleable Reconciliation
  & Override Audit Appendix (`AD-06` / Engines B/C / SHA-256 digests).
"""

from __future__ import annotations

import json
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import cint

from construction.services.ipc_engine import (
    ZERO,
    compute_ipc_invoice_bridge_totals,
    dec_str,
    invoice_base_tax_adjustment_amount,
    round_currency,
    to_decimal,
)
from construction.services.ipc_service import (
    APPROVED_IPC_STATUSES,
    _compute_closing_policy_balances,
)

UNAVAILABLE_BALANCE_DISPLAY = "Unavailable (not snapshotted)"

_EN_ONES = (
    "",
    "One",
    "Two",
    "Three",
    "Four",
    "Five",
    "Six",
    "Seven",
    "Eight",
    "Nine",
    "Ten",
    "Eleven",
    "Twelve",
    "Thirteen",
    "Fourteen",
    "Fifteen",
    "Sixteen",
    "Seventeen",
    "Eighteen",
    "Nineteen",
)
_EN_TENS = ("", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety")
_EN_SCALES = ("", "Thousand", "Million", "Billion", "Trillion")

_AR_ONES = (
    "",
    "واحد",
    "اثنان",
    "ثلاثة",
    "أربعة",
    "خمسة",
    "ستة",
    "سبعة",
    "ثمانية",
    "تسعة",
    "عشرة",
    "أحد عشر",
    "اثنا عشر",
    "ثلاثة عشر",
    "أربعة عشر",
    "خمسة عشر",
    "ستة عشر",
    "سبعة عشر",
    "ثمانية عشر",
    "تسعة عشر",
)
_AR_TENS = ("", "", "عشرون", "ثلاثون", "أربعون", "خمسون", "ستون", "سبعون", "ثمانون", "تسعون")
_AR_HUNDREDS = (
    "",
    "مائة",
    "مائتان",
    "ثلاثمائة",
    "أربعمائة",
    "خمسمائة",
    "ستمائة",
    "سبعمائة",
    "ثمانمائة",
    "تسعمائة",
)

_CURRENCY_LABELS = {
    "EGP": (
        "Egyptian Pound",
        "Egyptian Pounds",
        "Piaster",
        "Piasters",
        "جنيه مصري",
        "جنيهات مصرية",
        "جنيهاً مصرياً",
        "قرش",
        "قروش",
        "قرشاً",
    ),
    "SAR": (
        "Saudi Riyal",
        "Saudi Riyals",
        "Halala",
        "Halalas",
        "ريال سعودي",
        "ريالات سعودية",
        "ريالاً سعودياً",
        "هللة",
        "هللات",
        "هللة",
    ),
    "USD": (
        "US Dollar",
        "US Dollars",
        "Cent",
        "Cents",
        "دولار أمريكي",
        "دولارات أمريكية",
        "دولاراً أمريكياً",
        "سنت",
        "سنتات",
        "سنتاً",
    ),
    "EUR": (
        "Euro",
        "Euros",
        "Cent",
        "Cents",
        "يورو",
        "يورو",
        "يورو",
        "سنت",
        "سنتات",
        "سنتاً",
    ),
    "AED": (
        "UAE Dirham",
        "UAE Dirhams",
        "Fils",
        "Fils",
        "درهم إماراتي",
        "دراهم إماراتية",
        "درهماً إماراتياً",
        "فلس",
        "فلوس",
        "فلساً",
    ),
}

_COMPONENT_LABELS = {
    "Gross Certified Work (Original)": (
        "Gross Certified Work (Original)",
        "إجمالي الأعمال المعتمدة (التعاقدية)",
    ),
    "Gross Certified Work (Variations)": (
        "Gross Certified Work (Variations)",
        "إجمالي الأعمال المعتمدة (أوامر التغيير)",
    ),
    "Gross Certified Value (Total)": ("Gross Certified Value (Total)", "إجمالي قيمة الأعمال المعتمدة"),
    "Stockpiled Materials (Net)": ("Stockpiled Materials (Net)", "صافي التشوينات (إضافة / خصم)"),
    "Materials Price Differences": ("Materials Price Differences", "فروق أسعار مواد البناء المستحقة"),
    "VAT Added": ("VAT Added", "ضريبة القيمة المضافة (مضافة)"),
    "VAT Withheld": ("VAT Withheld", "ضريبة القيمة المضافة المستقطعة (توريد مباشر / خصم)"),
    "Advance Recovery": ("Advance Recovery", "استرداد الدفعة المقدمة"),
    "Initial Retention": ("Initial Retention", "الاستبقاء الأولي (ضمان أعمال)"),
    "Final Retention": ("Final Retention", "الاستبقاء النهائي (فترة الصيانة)"),
    "Insurance / Social Insurance": (
        "Insurance / Social Insurance",
        "التأمينات الاجتماعية / الاستقطاعات التأمينية",
    ),
    "Tax Withholding": ("1% Tax Withholding", "ضريبة الخصم والتحصيل تحت حساب الضريبة (1%)"),
    "Penalty / Liquidated Damages": ("Penalty / Liquidated Damages", "غرامات التأخير / التعويضات"),
    "Commercial Adjustment": ("Commercial Adjustment", "تسوية تجارية"),
    "Other Deductions / Additions": ("Other Deductions / Additions", "استقطاعات / إضافات أخرى"),
    "Tax Adjustment / Reference": ("Tax Adjustment / Reference", "تسوية / مرجع ضريبي"),
    "Approved Net Payable": ("Approved Net Payable (Cash Due)", "صافي المستحق المعتمد للدفع"),
}


def _int_to_words_en(num: int) -> str:
    if num == 0:
        return "Zero"
    parts: list[str] = []
    scale_idx = 0
    while num > 0:
        chunk = num % 1000
        if chunk:
            words: list[str] = []
            h, rem = divmod(chunk, 100)
            if h:
                words.append(f"{_EN_ONES[h]} Hundred")
            if rem:
                if rem < 20:
                    words.append(_EN_ONES[rem])
                else:
                    t, o = divmod(rem, 10)
                    words.append(f"{_EN_TENS[t]}-{_EN_ONES[o]}" if o else _EN_TENS[t])
            chunk_str = " ".join(words)
            if _EN_SCALES[scale_idx]:
                chunk_str = f"{chunk_str} {_EN_SCALES[scale_idx]}"
            parts.append(chunk_str)
        num //= 1000
        scale_idx += 1
    return " ".join(reversed(parts))


def _chunk_to_words_ar(chunk: int) -> str:
    words: list[str] = []
    h, rem = divmod(chunk, 100)
    if h:
        words.append(_AR_HUNDREDS[h])
    if rem:
        if rem < 20:
            words.append(_AR_ONES[rem])
        else:
            t, o = divmod(rem, 10)
            words.append(f"{_AR_ONES[o]} و{_AR_TENS[t]}" if o else _AR_TENS[t])
    return " و".join(words)


def _int_to_words_ar(num: int) -> str:
    if num == 0:
        return "صفر"
    scale_pairs = (
        ("", ""),
        ("ألف", "آلاف"),
        ("مليون", "ملايين"),
        ("مليار", "مليارات"),
        ("تريليون", "تريليونات"),
    )
    parts: list[str] = []
    idx = 0
    while num > 0:
        chunk = num % 1000
        if chunk:
            s_sing, s_pl = scale_pairs[idx]
            if idx == 0:
                parts.append(_chunk_to_words_ar(chunk))
            elif chunk == 1:
                parts.append(s_sing)
            elif chunk == 2:
                parts.append(f"{s_sing}ان")
            elif 3 <= chunk <= 10:
                parts.append(f"{_chunk_to_words_ar(chunk)} {s_pl}")
            else:
                parts.append(f"{_chunk_to_words_ar(chunk)} {s_sing}")
        num //= 1000
        idx += 1
    return " و".join(reversed(parts))


def amount_to_words_en_ar(amount, currency: str = "EGP") -> dict[str, str]:
    """Convert an exact Decimal currency amount to English and Arabic legal words (zero ``flt``)."""
    val = round_currency(to_decimal(amount), precision=2, rounding_mode="ROUND_HALF_UP")
    is_neg = val < ZERO
    abs_val = -val if is_neg else val
    whole = int(abs_val)
    cents = int(((abs_val - Decimal(whole)) * Decimal("100")).quantize(Decimal("1")))
    cur_code = (currency or "EGP").strip().upper()
    en_s, en_p, en_fs, en_fp, ar_s, ar_pl3_10, ar_acc11_99, ar_fs, ar_fpl3_10, ar_facc11_99 = (
        _CURRENCY_LABELS.get(
            cur_code,
            (cur_code, cur_code, "Cent", "Cents", cur_code, cur_code, cur_code, "جزء", "أجزاء", "جزءاً"),
        )
    )

    en_main_unit = en_s if whole == 1 else en_p
    en_text = f"{_int_to_words_en(whole)} {en_main_unit}"
    if cents:
        en_sub_unit = en_fs if cents == 1 else en_fp
        en_text = f"{en_text} and {_int_to_words_en(cents)} {en_sub_unit}"
    en_text = f"{'Minus ' if is_neg else ''}{en_text} Only"

    whole_rem = whole % 100
    if 3 <= whole_rem <= 10:
        ar_main_unit = ar_pl3_10
    elif 11 <= whole_rem <= 99:
        ar_main_unit = ar_acc11_99
    else:
        ar_main_unit = ar_s
    ar_text = f"{_int_to_words_ar(whole)} {ar_main_unit}"
    if cents:
        if 3 <= cents <= 10:
            ar_sub_unit = ar_fpl3_10
        elif 11 <= cents <= 99:
            ar_sub_unit = ar_facc11_99
        else:
            ar_sub_unit = ar_fs
        ar_text = f"{ar_text} و{_int_to_words_ar(cents)} {ar_sub_unit}"
    ar_text = f"{'سالب ' if is_neg else ''}فقط {ar_text} لا غير"

    return {"en": en_text, "ar": ar_text}


def format_decimal_str(value, precision: int = 2, rounding_mode: str = "ROUND_HALF_UP") -> str:
    val = round_currency(to_decimal(value), precision=precision, rounding_mode=rounding_mode)
    return f"{val:,.{precision}f}"


def _safe_meta_has_field(doctype: str, fieldname: str) -> bool:
    try:
        meta = frappe.get_meta(doctype)
        return bool(meta and meta.has_field(fieldname))
    except Exception:
        return False


def _safe_db_field(doctype: str, name: str | None, fieldname: str) -> str:
    if not name or not _safe_meta_has_field(doctype, fieldname):
        return ""
    if not frappe.db.exists(doctype, name):
        return ""
    return str(frappe.db.get_value(doctype, name, fieldname) or "")


def _format_user_label(user_id: str | None) -> str:
    if not user_id:
        return "—"
    full_name = _safe_db_field("User", user_id, "full_name")
    return f"{full_name} ({user_id})" if full_name and full_name != user_id else user_id


def _load_member_ipc_docs_for_print(doc, user: str) -> list:
    if doc.doctype == "IPC Calculation":
        return [doc]
    members = []
    for row in doc.get("members") or ():
        m_doc = frappe.get_doc("IPC Calculation", row.ipc_calculation)
        if not frappe.has_permission("IPC Calculation", "read", doc=m_doc, user=user):
            frappe.throw(_("Not permitted to print IPC certificates."), frappe.PermissionError)
        members.append(m_doc)
    return members


def _parse_json_list_len(raw: str | None) -> list:
    if not raw:
        return []
    try:
        val = json.loads(raw)
        return val if isinstance(val, list) else []
    except (TypeError, ValueError):
        return []


def _resolve_print_policy_balances(
    doc,
    *,
    is_contract_cert: bool,
    profile,
    precision: int,
    rounding_mode: str,
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    """Return closing Advance Remaining and Initial/Final Retention as of this certificate."""
    # Tier 1: Immutable snapshotted balances captured when certificate was locked/approved
    if cint(doc.get("closing_balances_snapshotted")) == 1:
        return (
            to_decimal(doc.get("closing_advance_balance_snapshot")),
            to_decimal(doc.get("closing_initial_retention_balance_snapshot")),
            to_decimal(doc.get("closing_final_retention_balance_snapshot")),
        )

    # Tier 2: Pre-snapshot approved/locked fallback — NEVER read mutable live policy records
    if doc.get("status") in APPROVED_IPC_STATUSES:
        parent_cert = None
        if not is_contract_cert and (doc.get("contract_certificate") or "").strip():
            cert_name = str(doc.contract_certificate).strip()
            if frappe.db.exists("IPC Contract Certificate", cert_name):
                parent_cert = frappe.get_doc("IPC Contract Certificate", cert_name)
                if cint(parent_cert.get("closing_balances_snapshotted")) == 1:
                    return (
                        to_decimal(parent_cert.get("closing_advance_balance_snapshot")),
                        to_decimal(parent_cert.get("closing_initial_retention_balance_snapshot")),
                        to_decimal(parent_cert.get("closing_final_retention_balance_snapshot")),
                    )

        summary_rows = (
            parent_cert.get("financial_summary")
            if parent_cert and not (doc.get("financial_summary") or ())
            else doc.get("financial_summary")
        )
        summary_by_comp = {}
        for sr in summary_rows or ():
            comp = sr.get("component_type") if hasattr(sr, "get") else getattr(sr, "component_type", None)
            if comp:
                summary_by_comp[str(comp)] = sr

        def _cum_curr(comp_name: str) -> Decimal:
            sr = summary_by_comp[comp_name]
            raw = (
                sr.get("cumulative_current_amount")
                if hasattr(sr, "get")
                else getattr(sr, "cumulative_current_amount", ZERO)
            )
            return to_decimal(raw)

        init_held = (
            round_currency(_cum_curr("Initial Retention"), precision=precision, rounding_mode=rounding_mode)
            if "Initial Retention" in summary_by_comp
            else None
        )
        final_held = (
            round_currency(_cum_curr("Final Retention"), precision=precision, rounding_mode=rounding_mode)
            if "Final Retention" in summary_by_comp
            else None
        )
        # Slice 2A certificates did not freeze original_advance_amount or closing advance balance.
        return None, init_held, final_held

    # Tier 3: Unapproved draft/submitted/reconciled certificate — projected closing balances
    adv_policy_name = (
        doc.get("advance_recovery_policy")
        if is_contract_cert
        else (profile.get("advance_recovery_policy_reference") if profile else None)
    )
    init_policy_name = (
        doc.get("initial_retention_policy")
        if is_contract_cert
        else (profile.get("initial_retention_policy_reference") if profile else None)
    )
    final_policy_name = (
        doc.get("final_retention_policy")
        if is_contract_cert
        else (profile.get("final_retention_policy_reference") if profile else None)
    )
    adv_pol = (
        frappe.get_doc("Advance Recovery Policy", adv_policy_name)
        if adv_policy_name and frappe.db.exists("Advance Recovery Policy", adv_policy_name)
        else None
    )
    init_pol = (
        frappe.get_doc("Retention Policy", init_policy_name)
        if init_policy_name and frappe.db.exists("Retention Policy", init_policy_name)
        else None
    )
    final_pol = (
        frappe.get_doc("Retention Policy", final_policy_name)
        if final_policy_name and frappe.db.exists("Retention Policy", final_policy_name)
        else None
    )
    closing = _compute_closing_policy_balances(
        adv_policy=adv_pol,
        init_ret_policy=init_pol,
        final_ret_policy=final_pol,
        summary_rows=doc.get("financial_summary") or (),
        precision=precision,
        rounding_mode=rounding_mode,
    )
    return (
        closing["closing_advance_balance"],
        closing["closing_initial_retention_balance"],
        closing["closing_final_retention_balance"],
    )


def build_ipc_print_context(doc, *, include_audit_appendix: bool = False) -> dict:
    """Build Section-15 authorized EN/AR RTL print context for IPC Calculation or Contract Certificate."""
    user = (getattr(frappe.session, "user", None) or "").strip()
    if not user or user == "Guest":
        frappe.throw(_("Authentication is required to print IPC certificates."), frappe.PermissionError)

    if not frappe.has_permission(doc.doctype, "read", doc=doc, user=user):
        frappe.throw(_("Not permitted to print IPC certificates."), frappe.PermissionError)
    member_docs = _load_member_ipc_docs_for_print(doc, user)

    is_contract_cert = doc.doctype == "IPC Contract Certificate"
    precision = cint(doc.get("rounding_precision_snapshot") or 2)
    rounding_mode = doc.get("rounding_mode_snapshot") or "ROUND_HALF_UP"
    currency = doc.get("currency") or "EGP"

    prof_name = doc.get("lead_commercial_profile") if is_contract_cert else doc.get("commercial_profile")
    profile = (
        frappe.get_doc("Contract Commercial Profile", prof_name)
        if prof_name and frappe.db.exists("Contract Commercial Profile", prof_name)
        else None
    )

    bridge_totals = compute_ipc_invoice_bridge_totals(
        doc.get("financial_summary") or (),
        precision=precision,
        rounding_mode=rounding_mode,
        d03_invoice_base_amount=invoice_base_tax_adjustment_amount(doc),
    )

    summary_rows = []
    for srow in doc.get("financial_summary") or ():
        comp = srow.get("component_type") or ""
        lbl_en, lbl_ar = _COMPONENT_LABELS.get(comp, (comp, comp))
        prev_amt = to_decimal(srow.get("cumulative_previous_amount"))
        period_amt = to_decimal(srow.get("approved_amount"))
        curr_amt = to_decimal(srow.get("cumulative_current_amount"))
        owner_amt = to_decimal(srow.get("owner_certified_amount"))
        sys_amt = to_decimal(srow.get("system_calculated_amount"))
        var_amt = to_decimal(srow.get("variance_amount"))
        summary_rows.append(
            {
                "component_type": comp,
                "label_en": lbl_en,
                "label_ar": lbl_ar,
                "direction": srow.get("direction") or "",
                "cumulative_previous": format_decimal_str(prev_amt, precision, rounding_mode),
                "period_approved": format_decimal_str(period_amt, precision, rounding_mode),
                "cumulative_current": format_decimal_str(curr_amt, precision, rounding_mode),
                "system_calculated": format_decimal_str(sys_amt, precision, rounding_mode),
                "owner_certified": format_decimal_str(owner_amt, precision, rounding_mode),
                "variance": format_decimal_str(var_amt, precision, rounding_mode),
                "variance_reason_code": srow.get("variance_reason_code") or "",
                "variance_reason": srow.get("variance_reason") or "",
                "approval_status": srow.get("approval_status") or "",
            }
        )

    # Contract-level policy balances as of this certificate (immutable once approved/locked)
    adv_remaining, init_ret_held, final_ret_held = _resolve_print_policy_balances(
        doc,
        is_contract_cert=is_contract_cert,
        profile=profile,
        precision=precision,
        rounding_mode=rounding_mode,
    )

    # A-R Schedule rows grouped per BOQ Header + Audit Rows + Measurement Evidence Index
    header_sections = []
    flat_schedule_rows = []
    audit_item_rows = []
    evidence_index_rows = []
    struct_cache: dict[str, dict] = {}
    item_cache: dict[str, dict] = {}
    uom_ar_cache: dict[str, str] = {}

    row_seq = 0
    for m_doc in member_docs:
        hdr_name = m_doc.boq_header
        hdr_title = _safe_db_field("BOQ Header", hdr_name, "title") or hdr_name
        hdr_rows = []
        hdr_subtotal_l = ZERO
        hdr_subtotal_n = ZERO
        hdr_subtotal_p = ZERO

        for it in m_doc.get("items") or ():
            row_seq += 1
            boq_item_id = it.boq_item
            if boq_item_id not in item_cache:
                item_cache[boq_item_id] = {
                    "owner_ref_no": _safe_db_field("BOQ Item", boq_item_id, "owner_ref_no"),
                    "cost_item": _safe_db_field("BOQ Item", boq_item_id, "cost_item"),
                }
            struct_id = it.get("boq_structure") or ""
            if struct_id and struct_id not in struct_cache:
                struct_cache[struct_id] = {
                    "title": _safe_db_field("BOQ Structure", struct_id, "title"),
                    "wbs_code": _safe_db_field("BOQ Structure", struct_id, "wbs_code"),
                    "description": _safe_db_field("BOQ Structure", struct_id, "description"),
                    "description_ar": _safe_db_field("BOQ Structure", struct_id, "description_ar"),
                }
            st_meta = struct_cache.get(struct_id, {})
            it_meta = item_cache.get(boq_item_id, {})
            uom = it.get("uom") or ""
            if uom and uom not in uom_ar_cache:
                uom_ar_cache[uom] = _safe_db_field("UOM", uom, "uom_name_ar")

            desc_en = (
                st_meta.get("description") or st_meta.get("title") or it_meta.get("cost_item") or boq_item_id
            )
            desc_ar = st_meta.get("description_ar") or ""
            ref_code = it_meta.get("owner_ref_no") or st_meta.get("wbs_code") or boq_item_id

            l_val = to_decimal(it.get("gross_certified_value"))
            n_val = to_decimal(it.get("deduction_value"))
            p_val = to_decimal(it.get("net_value_after_deduction"))
            hdr_subtotal_l = round_currency(
                hdr_subtotal_l + l_val, precision=precision, rounding_mode=rounding_mode
            )
            hdr_subtotal_n = round_currency(
                hdr_subtotal_n + n_val, precision=precision, rounding_mode=rounding_mode
            )
            hdr_subtotal_p = round_currency(
                hdr_subtotal_p + p_val, precision=precision, rounding_mode=rounding_mode
            )

            sched_entry = {
                "col_a_no": row_seq,
                "boq_header": hdr_name,
                "boq_item": boq_item_id,
                "col_b_ref": ref_code,
                "col_c_desc_en": desc_en,
                "col_c_desc_ar": desc_ar,
                "col_d_uom": uom,
                "col_d_uom_ar": uom_ar_cache.get(uom, ""),
                "col_e_unit_qty": dec_str(to_decimal(it.get("unit_quantity"))),
                "unit_count": cint(it.get("unit_count") or 1),
                "col_f_contract_qty": dec_str(to_decimal(it.get("contractual_total_qty"))),
                "col_g_unit_rate": format_decimal_str(it.get("applicable_rate"), precision, rounding_mode),
                "col_h_contract_value": format_decimal_str(
                    it.get("contractual_total_value"), precision, rounding_mode
                ),
                "col_i_prior_cum_qty": dec_str(to_decimal(it.get("prior_certified_cum_qty"))),
                "col_j_period_qty": dec_str(to_decimal(it.get("period_certified_qty"))),
                "col_k_current_cum_qty": dec_str(to_decimal(it.get("current_certified_cum_qty"))),
                "col_l_gross_value": format_decimal_str(l_val, precision, rounding_mode),
                "col_m_deduction_pct": dec_str(to_decimal(it.get("progress_retention_pct"))),
                "col_n_deduction_value": format_decimal_str(n_val, precision, rounding_mode),
                "col_o_owner_note_no": it.get("owner_note_no") or "",
                "col_p_net_value": format_decimal_str(p_val, precision, rounding_mode),
                "col_q_book_no": it.get("measurement_book_no") or "",
                "col_r_page_no": it.get("measurement_page") or "",
                "vo_attention_required": cint(it.get("vo_attention_required")),
                "vo_attention_status": it.get("vo_attention_status") or "None",
                "committee_cap_applied": cint(it.get("committee_cap_applied")),
                "committee_cap_qty": dec_str(to_decimal(it.get("committee_cap_qty"))),
            }
            hdr_rows.append(sched_entry)
            flat_schedule_rows.append(sched_entry)

            audit_item_rows.append(
                {
                    "boq_header": hdr_name,
                    "boq_item": boq_item_id,
                    "col_b_ref": ref_code,
                    "accepted_measured_cum_qty": dec_str(to_decimal(it.get("accepted_measured_cum_qty"))),
                    "current_certified_cum_qty": dec_str(to_decimal(it.get("current_certified_cum_qty"))),
                    "uncertified_wip_qty": dec_str(to_decimal(it.get("uncertified_wip_qty"))),
                    "system_calculated_value": format_decimal_str(
                        it.get("system_calculated_value"), precision, rounding_mode
                    ),
                    "owner_certified_value": format_decimal_str(
                        it.get("owner_certified_value"), precision, rounding_mode
                    ),
                    "approved_value": format_decimal_str(it.get("approved_value"), precision, rounding_mode),
                    "variance_qty": dec_str(to_decimal(it.get("variance_qty"))),
                    "variance_value": format_decimal_str(it.get("variance_value"), precision, rounding_mode),
                    "override_reason_code": it.get("override_reason_code") or "",
                    "override_reason": it.get("override_reason") or "",
                    "override_approver": _format_user_label(it.get("override_approver")),
                    "uncapped_net_b": format_decimal_str(it.get("uncapped_net_b"), precision, rounding_mode),
                    "capped_net_b": format_decimal_str(it.get("capped_net_b"), precision, rounding_mode),
                    "cap_artifact": format_decimal_str(it.get("cap_artifact"), precision, rounding_mode),
                    "rate_mix_signal": format_decimal_str(
                        it.get("rate_mix_signal"), precision, rounding_mode
                    ),
                    "total_variance": format_decimal_str(it.get("total_variance"), precision, rounding_mode),
                    "m_effective": (
                        f"{dec_str(to_decimal(it.get('m_effective')))}%"
                        if cint(it.get("m_effective_undefined")) == 0
                        and it.get("m_effective") not in (None, "")
                        else "Undefined (L=0)"
                    ),
                }
            )

        for snap in m_doc.get("measurement_snapshots") or ():
            pm_ids = _parse_json_list_len(snap.get("progress_measurement_ids"))
            pm_line_ids = _parse_json_list_len(snap.get("measurement_line_ids"))
            rev_ids = _parse_json_list_len(snap.get("revision_ids"))
            evidence_index_rows.append(
                {
                    "boq_header": hdr_name,
                    "boq_item": snap.get("boq_item") or "",
                    "node_type": snap.get("node_type") or "",
                    "boq_item_stage": snap.get("boq_item_stage") or "",
                    "location_ref": snap.get("location_ref") or "",
                    "project_location": snap.get("project_location") or "",
                    "location_code_snapshot": snap.get("location_code_snapshot") or "",
                    "location_title_snapshot": snap.get("location_title_snapshot") or "",
                    "location_title_ar_snapshot": snap.get("location_title_ar_snapshot") or "",
                    "location_villa_no_snapshot": snap.get("location_villa_no_snapshot") or "",
                    "policy_version_snapshot": cint(snap.get("policy_version_snapshot")),
                    "measurement_mode_snapshot": snap.get("measurement_mode_snapshot") or "",
                    "unit_effective_planned_qty": dec_str(to_decimal(snap.get("unit_effective_planned_qty"))),
                    "wbs_path_snapshot": snap.get("wbs_path_snapshot") or "",
                    "cum_accepted_qty": dec_str(to_decimal(snap.get("cum_accepted_qty"))),
                    "percent_complete": dec_str(to_decimal(snap.get("percent_complete"))),
                    "percent_retention": dec_str(to_decimal(snap.get("percent_retention"))),
                    "pm_ids": ", ".join(str(x) for x in pm_ids) or "—",
                    "pm_line_count": len(pm_line_ids),
                    "revision_ids": ", ".join(str(x) for x in rev_ids) or "—",
                }
            )

        header_sections.append(
            {
                "boq_header": hdr_name,
                "boq_header_title": hdr_title,
                "ipc_calculation": m_doc.name,
                "deduction_mode": m_doc.get("deduction_mode_snapshot") or "none",
                "rows": hdr_rows,
                "subtotal_l": format_decimal_str(hdr_subtotal_l, precision, rounding_mode),
                "subtotal_n": format_decimal_str(hdr_subtotal_n, precision, rounding_mode),
                "subtotal_p": format_decimal_str(hdr_subtotal_p, precision, rounding_mode),
            }
        )

    company = doc.get("company") or ""
    customer = doc.get("customer") or ""
    project = doc.get("project") or ""
    lead_hdr = doc.get("lead_boq_header") if is_contract_cert else doc.get("boq_header")

    cover = {
        "doctype": doc.doctype,
        "name": doc.name,
        "certificate_number": doc.get("certificate_number") if is_contract_cert else doc.get("ipc_number"),
        "sequence_no": cint(doc.get("sequence_no")),
        "is_opening_baseline": cint(doc.get("is_opening_baseline")),
        "company_en": company,
        "company_ar": _safe_db_field("Company", company, "company_name_ar"),
        "customer_en": _safe_db_field("Customer", customer, "customer_name") or customer,
        "customer_ar": _safe_db_field("Customer", customer, "customer_name_in_arabic"),
        "project_en": _safe_db_field("Project", project, "project_name") or project,
        "project_ar": _safe_db_field("Project", project, "project_name_ar"),
        "project_id": project,
        "contract_reference": (
            doc.get("contract_reference")
            if is_contract_cert
            else ((profile.get("contract_reference") or "").strip() if profile else "") or lead_hdr
        ),
        "boq_headers_display": ", ".join(sec["boq_header"] for sec in header_sections),
        "employer_authority_name": _safe_db_field("BOQ Header", lead_hdr, "employer_authority_name"),
        "ipc_period_start": str(doc.get("ipc_period_start") or ""),
        "ipc_period_end": str(doc.get("ipc_period_end") or ""),
        "cutoff_date": str(doc.get("cutoff_date") or ""),
        "currency": currency,
        "status": doc.get("status") or "",
        "invoicing_status": doc.get("invoicing_status") or "",
        "linked_sales_invoice": doc.get("linked_sales_invoice") or "—",
        "owner_ipc_reference": doc.get("owner_ipc_reference") or "—",
        "consultant_certified_date": str(doc.get("consultant_certified_date") or "—"),
        "vat_regime": doc.get("vat_regime_snapshot")
        or (profile.get("vat_regime") if profile else "")
        or "Historical 5% Schedule Tax",
        "vat_withholding_regime": doc.get("vat_withholding_regime_snapshot")
        or (profile.get("vat_withholding_regime") if profile else "")
        or "None",
        "tax_policy_reference": (profile.get("tax_policy_reference") if profile else "") or "—",
        "prices_include_vat": cint(doc.get("prices_include_vat_snapshot")),
        "vat_rate_pct": dec_str(to_decimal(doc.get("vat_rate_pct_snapshot"))),
        "prior_cum_net_work": format_decimal_str(
            doc.get("prior_cumulative_net_certified_work"), precision, rounding_mode
        ),
        "curr_cum_net_work": format_decimal_str(
            doc.get("cumulative_net_certified_work"), precision, rounding_mode
        ),
        "period_net_work": format_decimal_str(doc.get("period_net_certified_work"), precision, rounding_mode),
        "gross_due_incl_vat": format_decimal_str(
            bridge_totals["expected_invoice_grand_total"], precision, rounding_mode
        ),
        "approved_net_payable": format_decimal_str(
            bridge_totals["approved_net_payable"], precision, rounding_mode
        ),
    }

    words = amount_to_words_en_ar(bridge_totals["approved_net_payable"], currency)

    signatures = {
        "prepared_by": _format_user_label(doc.get("prepared_by")),
        "submitted_by": _format_user_label(doc.get("submitted_by")),
        "consultant_recorded_by": _format_user_label(doc.get("consultant_recorded_by")),
        "owner_ipc_reference": doc.get("owner_ipc_reference") or "—",
        "consultant_certified_date": str(doc.get("consultant_certified_date") or "—"),
        "commercial_approver": _format_user_label(doc.get("commercial_approver")),
        "commercial_approval_time": str(doc.get("commercial_approval_time") or "—"),
        "finance_verified_by": _format_user_label(doc.get("finance_verified_by")),
        "finance_verified_on": str(doc.get("finance_verified_on") or "—"),
        "linked_sales_invoice": doc.get("linked_sales_invoice") or "—",
    }

    balances = {
        "remaining_advance_balance": (
            format_decimal_str(adv_remaining, precision, rounding_mode)
            if adv_remaining is not None
            else UNAVAILABLE_BALANCE_DISPLAY
        ),
        "remaining_advance_balance_available": adv_remaining is not None,
        "initial_retention_held": (
            format_decimal_str(init_ret_held, precision, rounding_mode)
            if init_ret_held is not None
            else UNAVAILABLE_BALANCE_DISPLAY
        ),
        "initial_retention_held_available": init_ret_held is not None,
        "final_retention_held": (
            format_decimal_str(final_ret_held, precision, rounding_mode)
            if final_ret_held is not None
            else UNAVAILABLE_BALANCE_DISPLAY
        ),
        "final_retention_held_available": final_ret_held is not None,
        "cumulative_prior_net_payable": format_decimal_str(
            doc.get("cumulative_prior_net_payable"), precision, rounding_mode
        ),
        "cumulative_current_net_payable": format_decimal_str(
            doc.get("cumulative_current_net_payable"), precision, rounding_mode
        ),
    }

    audit_meta = {
        "system_calculated_net_payable": format_decimal_str(
            doc.get("system_calculated_net_payable"), precision, rounding_mode
        ),
        "owner_certified_net_payable": format_decimal_str(
            doc.get("owner_certified_net_payable"), precision, rounding_mode
        ),
        "approved_net_payable": format_decimal_str(doc.get("approved_net_payable"), precision, rounding_mode),
        "net_override_amount": format_decimal_str(doc.get("net_override_amount"), precision, rounding_mode),
        "net_override_reason_code": doc.get("net_override_reason_code") or "—",
        "net_override_reason": doc.get("net_override_reason") or "—",
        "evidence_manifest_hash": doc.get("evidence_manifest_hash") or "—",
        "owner_ipc_document_hash": doc.get("owner_ipc_document_hash") or "—",
        "approved_snapshot_sha256": doc.get("approved_snapshot_sha256") or "—",
    }

    return {
        "include_audit_appendix": bool(include_audit_appendix),
        "cover": cover,
        "financial_bridge": summary_rows,
        "balances": balances,
        "amount_in_words": words,
        "signatures": signatures,
        "header_sections": header_sections,
        "schedule_rows": flat_schedule_rows,
        "audit_appendix": {
            "summary": audit_meta,
            "items": audit_item_rows,
        },
        "evidence_index": evidence_index_rows,
        "invoice_link_audit": [
            {
                "event_type": row.get("event_type") or "",
                "sales_invoice": row.get("sales_invoice") or "",
                "actor": _format_user_label(row.get("actor")),
                "event_timestamp": str(row.get("event_timestamp") or ""),
                "invoice_grand_total": format_decimal_str(
                    row.get("invoice_grand_total"), precision, rounding_mode
                ),
                "reason": row.get("reason") or "",
            }
            for row in (doc.get("invoice_link_audit") or ())
        ],
    }


def get_ipc_print_context(doc, include_audit_appendix=None) -> dict:
    """Jinja entrypoint for bilingual EN/AR RTL Print Formats."""
    if include_audit_appendix is None:
        raw_flag = (getattr(frappe, "form_dict", None) or {}).get("include_audit_appendix")
        flag = bool(cint(raw_flag))
    else:
        flag = bool(cint(include_audit_appendix))
    return build_ipc_print_context(doc, include_audit_appendix=flag)


def get_api_ipc_print_context(doctype: str, docname: str, include_audit_appendix: int = 0) -> dict:
    """Authorized API wrapper returning bilingual EN/AR RTL print context payload."""
    user = (getattr(frappe.session, "user", None) or "").strip()
    if not user or user == "Guest":
        frappe.throw(_("Authentication is required."), frappe.PermissionError)
    if doctype not in ("IPC Contract Certificate", "IPC Calculation"):
        frappe.throw(
            _("Print context supports only 'IPC Contract Certificate' or 'IPC Calculation'."),
            frappe.ValidationError,
        )
    doc = frappe.get_doc(doctype, docname)
    return build_ipc_print_context(doc, include_audit_appendix=bool(cint(include_audit_appendix)))
