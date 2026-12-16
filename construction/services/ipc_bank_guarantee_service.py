"""Slice 3C stage-two bank facilities, guarantees, events and retention-LG cover.

The module is the governed service for:

* company/bank/currency ``Bank Credit Facility`` limits and recomputed exposure;
* one-to-one ``Contract Bank Guarantee`` extensions of submitted native ERPNext
  ``Bank Guarantee`` instruments, with a customer beneficiary and no purchase order;
* an immutable, hash-chained ``Contract LG Amendment`` event ledger for issuance,
  renewal, endorsements, confirmed margin refunds, returns, calls and expiry alerts;
* pending advance-guarantee reduction requests bounded by the written coverage terms,
  remaining advance principal and eligible unapplied recoveries;
* balanced Finance-reviewed Journal Entries for margin, commission, refund and call
  shortfall, with reversal restoring the guarantee and facility exposure exactly once;
* D-05 cash release against an accepted retention LG, using one reserved unused cover;
* D-06 subledger/exposure disclosure without a memo GL posting; and
* D-07 restricted margin classification and account evidence.

Direct Desk/REST writes cannot post an event, change a live guarantee or edit a posted
voucher; the DocType controllers and Journal Entry hooks enforce the guards.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import add_days, cint, getdate, now_datetime, nowdate

from construction.services import ipc_bank_guarantees as bg
from construction.services.ipc_engine import ZERO, dec_str, to_decimal
from construction.services.ipc_service import (
    COMMERCIAL_APPROVER_ROLES,
    FINANCE_VERIFIER_ROLES,
    _enforce_authenticated_active_user,
    _enforce_ipc_project_access,
    _has_explicit_role,
)
from construction.services.ipc_settlement import (
    _account_snapshot,
    _current_sql,
    _load_account_profile,
    _tolerance,
)
from construction.services.quantity_revisions import (
    compute_file_sha256,
    validate_private_pdf_attachment,
)

FACILITY_DOCTYPE = "Bank Credit Facility"
GUARANTEE_DOCTYPE = "Contract Bank Guarantee"
EVENT_DOCTYPE = "Contract LG Amendment"
REQUEST_DOCTYPE = "Contract LG Reduction Request"
JOURNAL_ENTRY = "Journal Entry"
NATIVE_BG = "Bank Guarantee"

FACILITY_ROLES = frozenset(FINANCE_VERIFIER_ROLES)
TREASURY_ROLES = frozenset({"Accounts Manager", "Project Manager", "Contracts Manager", "Construction Owner"})
GUARANTEE_ROLES = frozenset(TREASURY_ROLES | FINANCE_VERIFIER_ROLES)
EVENT_ROLES = frozenset(FINANCE_VERIFIER_ROLES)

MARGIN_ROLE = "Margin with Banks (Restricted)"
COMMISSION_ROLE = "Bank LG Commissions Expense"
CALL_LOSS_ROLE = "Bank LG Liquidation Shortfall"
ROLE_COMPONENTS = (MARGIN_ROLE, COMMISSION_ROLE, CALL_LOSS_ROLE)

EVENT_TOKEN = "CONTRACT-LG-EVENT::"

_FACILITY_GUARD: ContextVar[str | None] = ContextVar("bank_facility_guard", default=None)
_GUARANTEE_GUARD: ContextVar[str | None] = ContextVar("contract_guarantee_guard", default=None)
_EVENT_GUARD: ContextVar[str | None] = ContextVar("lg_event_guard", default=None)
_EVENT_JE_GUARD: ContextVar[str | None] = ContextVar("lg_event_je_guard", default=None)
_REQUEST_GUARD: ContextVar[str | None] = ContextVar("lg_reduction_request_guard", default=None)


@contextmanager
def _guard(var: ContextVar, name: str):
    token = var.set(name)
    try:
        yield
    finally:
        var.reset(token)


@contextmanager
def _request_guard(name: str):
    """Mark the governed reduction-request endorsement path.

    A bank reference may only be linked to a reduction request through
    ``endorse_reduction_request``; the generic event endpoint must not be able to post
    the face movement without updating the request state.
    """
    token = _REQUEST_GUARD.set(name)
    try:
        yield
    finally:
        _REQUEST_GUARD.reset(token)


def is_facility_guard(name: str | None) -> bool:
    return bool(name and _FACILITY_GUARD.get() == name)


def is_guarantee_guard(name: str | None) -> bool:
    return bool(name and _GUARANTEE_GUARD.get() == name)


def is_event_guard(name: str | None) -> bool:
    return bool(name and _EVENT_GUARD.get() == name)


def is_event_journal_guard(name: str | None) -> bool:
    return bool(name and _EVENT_JE_GUARD.get() == name)


def _current_user() -> str:
    return _enforce_authenticated_active_user()


def _require_role(user: str, roles: frozenset[str], label: str) -> None:
    if not _has_explicit_role(user, roles):
        frappe.throw(_("Not permitted to {0}.").format(label), frappe.PermissionError)


def _require_finance(user: str, label: str) -> None:
    _require_role(user, FINANCE_VERIFIER_ROLES, label)


def _company_currency(company: str) -> str:
    currency = frappe.db.get_value("Company", company, "default_currency")
    if not currency:
        frappe.throw(_("Company '{0}' has no default currency.").format(company))
    return str(currency)


def _precision(commercial_profile: str | None = None) -> int:
    if commercial_profile:
        value = frappe.db.get_value("Contract Commercial Profile", commercial_profile, "rounding_precision")
        if value:
            return cint(value)
    return 2


def _enforce_scope(project: str, boq_header: str | None) -> None:
    _enforce_ipc_project_access(_current_user(), project, boq_header)


# ---------------------------------------------------------------------------
# Account resolution (D-07)
# ---------------------------------------------------------------------------


def _treasury_account(company: str, component: str) -> tuple[str, str]:
    profile, _mapping = _load_account_profile(company)
    for row in profile.get("accounts") or ():
        if (row.get("component_type") or "").strip() == component:
            account = (row.get("account") or "").strip()
            if account:
                return account, (row.get("cost_center") or "").strip()
    frappe.throw(
        _("Finance must map treasury role '{0}' on the IPC Financial Account Profile.").format(component),
        frappe.ValidationError,
    )


def _assert_account(
    account: str,
    company: str,
    *,
    company_currency: str,
    root_type: str | None = None,
    allow_bank_cash: bool = False,
    label: str = "Account",
) -> dict:
    snapshot = _account_snapshot(account)
    if not snapshot:
        frappe.throw(_("{0} '{1}' does not exist.").format(label, account))
    if (snapshot.get("company") or "") != company:
        frappe.throw(_("{0} '{1}' belongs to another company.").format(label, account))
    if cint(snapshot.get("is_group")):
        frappe.throw(_("{0} '{1}' is a group account.").format(label, account))
    account_type = snapshot.get("account_type") or ""
    if not allow_bank_cash and account_type in ("Bank", "Cash"):
        frappe.throw(_("{0} '{1}' cannot be a bank/cash account.").format(label, account))
    if snapshot.get("account_currency") not in ("", company_currency):
        frappe.throw(_("{0} '{1}' must use the company currency.").format(label, account))
    if root_type:
        actual = frappe.db.get_value("Account", account, "root_type")
        if actual != root_type:
            frappe.throw(_("{0} '{1}' must be a {2} account.").format(label, account, root_type))
    return dict(snapshot)


def _assert_bank_account(account: str, company: str, company_currency: str) -> dict:
    snapshot = _assert_account(
        account,
        company,
        company_currency=company_currency,
        allow_bank_cash=True,
        label="Bank/cash account",
    )
    if (snapshot.get("account_type") or "") not in ("Bank", "Cash"):
        frappe.throw(_("Account '{0}' is not a Bank or Cash account.").format(account))
    return snapshot


def _assert_margin_account(account: str, company: str, company_currency: str) -> dict:
    snapshot = _assert_account(
        account,
        company,
        company_currency=company_currency,
        root_type="Asset",
        label="Restricted margin account",
    )
    mapped, _cost_center = _treasury_account(company, MARGIN_ROLE)
    if account != mapped:
        frappe.throw(
            _(
                "Restricted margin account '{0}' must equal the Finance-approved mapping '{1}' for '{2}'."
            ).format(account, mapped, MARGIN_ROLE),
            frappe.ValidationError,
        )
    return snapshot


# ---------------------------------------------------------------------------
# Deterministic locks and recomputation
# ---------------------------------------------------------------------------


def _lock_row(doctype: str, name: str) -> None:
    rows = _current_sql(
        f"SELECT `name` FROM `tab{doctype}` WHERE `name` = %s FOR UPDATE NOWAIT",
        name,
        as_dict=False,
    )
    if not rows:
        frappe.throw(_("{0} {1} does not exist.").format(doctype, name))


def _normalize_money_fields(doc):
    """Convert Frappe Currency/Percent document values to decimal strings.

    Frappe loads numeric fields as binary floats; the pure treasury rules deliberately
    reject floats for money and ratios, so the governed service normalizes once at its
    boundary.
    """
    for df in getattr(getattr(doc, "meta", None), "fields", None) or ():
        if df.fieldtype in ("Currency", "Percent", "Float"):
            value = doc.get(df.fieldname)
            if value not in (None, ""):
                setattr(doc, df.fieldname, dec_str(to_decimal(value)))
    return doc


def _lock_facility(facility_name: str):
    if not facility_name:
        frappe.throw(_("A bank credit facility is required."))
    _lock_row(FACILITY_DOCTYPE, facility_name)
    facility = frappe.get_doc(FACILITY_DOCTYPE, facility_name, for_update=True)
    return _normalize_money_fields(facility)


def _lock_facility_and_guarantee(guarantee_name: str):
    """Global lock order: facility, then guarantee, then pool, then release."""
    seed = frappe.db.get_value(
        GUARANTEE_DOCTYPE, guarantee_name, ["bank_credit_facility", "company"], as_dict=True
    )
    if not seed:
        frappe.throw(_("Contract guarantee {0} does not exist.").format(guarantee_name))
    facility = _lock_facility(seed.get("bank_credit_facility"))
    _lock_row(GUARANTEE_DOCTYPE, guarantee_name)
    guarantee = frappe.get_doc(GUARANTEE_DOCTYPE, guarantee_name, for_update=True)
    _normalize_money_fields(guarantee)
    if (guarantee.bank_credit_facility or "") != facility.name:
        frappe.throw(
            _("The guarantee facility changed concurrently. Retry the operation."),
            frappe.ValidationError,
        )
    return facility, guarantee


def _guarantee_rows_for_facility(facility_name: str, *, lock: bool = False) -> list:
    suffix = " FOR UPDATE" if lock else ""
    rows = (
        _current_sql(
            f"""
        SELECT `name` FROM `tab{GUARANTEE_DOCTYPE}`
        WHERE `bank_credit_facility` = %s
        ORDER BY `name` ASC{suffix}
        """,
            facility_name,
            as_dict=True,
        )
        if lock
        else frappe.get_all(
            GUARANTEE_DOCTYPE,
            filters={"bank_credit_facility": facility_name},
            fields=["name"],
            order_by="name asc",
            ignore_permissions=True,
        )
    )
    return [frappe.get_doc(GUARANTEE_DOCTYPE, row["name"], for_update=lock) for row in rows or ()]


def recompute_facility_exposure(facility_name: str, *, lock: bool = False):
    facility = (
        frappe.get_doc(FACILITY_DOCTYPE, facility_name, for_update=True)
        if lock
        else frappe.get_doc(FACILITY_DOCTYPE, facility_name)
    )
    _normalize_money_fields(facility)
    guarantees = _guarantee_rows_for_facility(facility_name, lock=lock)
    exposure = bg.facility_exposure_from_guarantees(
        [
            {
                "status": row.status,
                "currency": row.currency,
                "exchange_rate": row.exchange_rate,
                "current_active_face_value": dec_str(to_decimal(row.current_active_face_value)),
            }
            for row in guarantees
        ],
        facility_currency=facility.currency,
    )
    capacity = bg.facility_capacity(
        facility_limit=facility.total_lg_facility_limit,
        utilized_exposure=exposure["utilized_exposure"],
    )
    with _guard(_FACILITY_GUARD, facility.name):
        facility.utilized_lg_exposure = dec_str(exposure["utilized_exposure"])
        facility.available_lg_capacity = dec_str(capacity["available_capacity"])
        facility.last_recomputed_on = str(now_datetime())
        facility.save(ignore_permissions=True)
    return facility


# ---------------------------------------------------------------------------
# Facility lifecycle
# ---------------------------------------------------------------------------


def create_bank_credit_facility(**payload):
    user = _current_user()
    _require_finance(user, "create a bank credit facility")
    data = dict(payload or {})
    company = (data.get("company") or "").strip()
    bank = (data.get("issuing_bank") or "").strip()
    currency = (data.get("currency") or "").strip()
    reference = (data.get("facility_reference") or "").strip()
    if not company or not bank or not currency or not reference:
        frappe.throw(_("Company, issuing bank, facility reference and currency are required."))
    if not frappe.db.exists("Company", company):
        frappe.throw(_("Company '{0}' does not exist.").format(company))
    if not frappe.db.exists("Bank", bank):
        frappe.throw(_("Bank '{0}' does not exist.").format(bank))
    company_currency = _company_currency(company)
    if (data.get("company_currency") or company_currency) != company_currency:
        frappe.throw(_("Facility company currency must match the company default."))
    _assert_bank_account((data.get("bank_account") or "").strip(), company, company_currency)
    key = bg.canonical_facility_key(
        company=company, issuing_bank=bank, facility_reference=reference, currency=currency
    )
    if frappe.db.get_value(FACILITY_DOCTYPE, {"facility_key": key}, "name"):
        frappe.throw(_("A facility with this company, bank, reference and currency already exists."))
    doc = frappe.get_doc(
        {
            "doctype": FACILITY_DOCTYPE,
            **data,
            "facility_key": key,
            "company_currency": company_currency,
            "status": bg.FACILITY_DRAFT,
            "prepared_by": user,
            "prepared_on": str(now_datetime()),
        }
    )
    _normalize_money_fields(doc)
    with _guard(_FACILITY_GUARD, "__new__"):
        doc.insert(ignore_permissions=True)
    return doc


def activate_bank_credit_facility(facility_name: str, *, total_lg_facility_limit=None):
    user = _current_user()
    _require_finance(user, "activate a bank credit facility")
    facility = _lock_facility(facility_name)
    if facility.status == bg.FACILITY_ACTIVE:
        expected = bg.facility_hash(facility)
        if (facility.facility_hash or "") == expected:
            return facility
    if facility.status != bg.FACILITY_DRAFT:
        frappe.throw(_("Only a Draft facility can be activated."))
    if (facility.prepared_by or "") == user:
        frappe.throw(
            _("Segregation of Duties violation: the facility preparer cannot activate it."),
            frappe.PermissionError,
        )
    if total_lg_facility_limit is not None:
        facility.total_lg_facility_limit = total_lg_facility_limit
    if to_decimal(facility.total_lg_facility_limit) <= ZERO:
        frappe.throw(_("A facility requires a positive total LG limit."))
    _assert_bank_account(facility.bank_account, facility.company, facility.company_currency)
    approved_on = str(now_datetime())
    with _guard(_FACILITY_GUARD, facility.name):
        facility.status = bg.FACILITY_ACTIVE
        facility.approved_by = user
        facility.approved_on = approved_on
        facility.facility_hash = bg.facility_hash(facility, approved_by=user, approved_on=approved_on)
        facility.save(ignore_permissions=True)
    return recompute_facility_exposure(facility.name, lock=True)


def get_facility_capacity(facility_name: str):
    user = _current_user()
    _require_role(
        user,
        FACILITY_ROLES | TREASURY_ROLES | COMMERCIAL_APPROVER_ROLES,
        "read a bank credit facility",
    )
    try:
        if not facility_name or not frappe.db.exists(FACILITY_DOCTYPE, facility_name):
            raise frappe.DoesNotExistError(facility_name)
        facility = frappe.get_doc(FACILITY_DOCTYPE, facility_name)
    except frappe.DoesNotExistError:
        frappe.throw(_("This record or action is unavailable."), frappe.PermissionError)
    exposure = bg.facility_capacity(
        facility_limit=facility.total_lg_facility_limit,
        utilized_exposure=facility.utilized_lg_exposure,
    )
    return {
        "facility": facility.name,
        "status": facility.status,
        "company": facility.company,
        "currency": facility.currency,
        **{key: dec_str(value) if isinstance(value, Decimal) else value for key, value in exposure.items()},
    }


# ---------------------------------------------------------------------------
# Guarantee preparation and D-07 verification
# ---------------------------------------------------------------------------


def _validate_native_instrument(guarantee):
    native_name = (guarantee.get("bank_guarantee") or "").strip()
    if not native_name or not frappe.db.exists(NATIVE_BG, native_name):
        frappe.throw(_("A submitted native Bank Guarantee is required."))
    native = frappe.get_doc(NATIVE_BG, native_name)
    if (native.get("bg_type") or "") != "Providing":
        frappe.throw(_("A contract guarantee must link a Providing Bank Guarantee."))
    if (native.get("reference_doctype") or "") == "Purchase Order":
        frappe.throw(
            _("A customer bank guarantee cannot be linked to a purchase order."),
            frappe.ValidationError,
        )
    if (native.get("supplier") or "").strip():
        frappe.throw(_("A customer bank guarantee must not carry a supplier."), frappe.ValidationError)
    if (native.get("company") or "") and native.get("company") != guarantee.get("company"):
        frappe.throw(_("The native Bank Guarantee belongs to another company."))
    if (native.get("customer") or "") and native.get("customer") != guarantee.get("customer"):
        frappe.throw(_("The native Bank Guarantee beneficiary does not match the customer."))
    if (native.get("bank") or "") and native.get("bank") != guarantee.get("issuing_bank"):
        frappe.throw(_("The native Bank Guarantee issuing bank does not match."))
    if abs(to_decimal(native.get("amount")) - to_decimal(guarantee.get("original_face_value"))) > _tolerance(
        2
    ):
        frappe.throw(_("The original face value must equal the native Bank Guarantee amount."))
    if (
        native.get("start_date")
        and str(native.get("start_date"))[:10] != str(guarantee.get("issue_date"))[:10]
    ):
        frappe.throw(_("The issue date must equal the native Bank Guarantee start date."))
    if native.get("end_date") and str(native.get("end_date"))[:10] != str(guarantee.get("expiry_date"))[:10]:
        frappe.throw(_("The expiry date must equal the native Bank Guarantee end date."))
    if not native.get("end_date") and native.get("validity") and native.get("start_date"):
        computed = str(add_days(native.get("start_date"), cint(native.get("validity"))))[:10]
        if computed != str(guarantee.get("expiry_date"))[:10]:
            frappe.throw(_("The expiry date does not match the native validity."))
    if cint(native.get("docstatus")) not in (0, 1):
        frappe.throw(_("The native Bank Guarantee is cancelled."))
    return native


def create_contract_bank_guarantee(**payload):
    user = _current_user()
    _require_role(user, GUARANTEE_ROLES, "prepare a contract bank guarantee")
    data = dict(payload or {})
    company = (data.get("company") or "").strip()
    project = (data.get("project") or "").strip()
    customer = (data.get("customer") or "").strip()
    profile = (data.get("commercial_profile") or "").strip()
    if not company or not project or not customer or not profile:
        frappe.throw(_("Company, project, customer and commercial profile are required."))
    _enforce_scope(project, data.get("boq_header"))
    profile_doc = frappe.get_doc("Contract Commercial Profile", profile)
    for field in ("company", "project", "customer", "contract_reference", "currency"):
        if (data.get(field) or "") != (profile_doc.get(field) or ""):
            frappe.throw(_("Guarantee {0} must match the commercial profile.").format(field))
    facility_name = (data.get("bank_credit_facility") or "").strip()
    facility = frappe.get_doc(FACILITY_DOCTYPE, facility_name)
    if facility.status != bg.FACILITY_ACTIVE:
        frappe.throw(_("The linked bank credit facility must be Active."))
    company_currency = _company_currency(company)
    facility_currency = facility.currency
    currency = (data.get("currency") or "").strip()
    if currency != facility_currency:
        rate = data.get("exchange_rate")
        if not rate:
            frappe.throw(
                _("A guarantee in {0} against a {1} facility requires the bank exchange rate.").format(
                    currency, facility_currency
                )
            )
    else:
        rate = data.get("exchange_rate") or 1
    native_name = (data.get("bank_guarantee") or "").strip()
    if frappe.db.get_value(GUARANTEE_DOCTYPE, {"bank_guarantee": native_name}, "name"):
        frappe.throw(_("The native Bank Guarantee is already linked to a construction guarantee."))
    lg_type = bg.validate_lg_type(
        data.get("lg_type"),
        has_advance_policy=1 if data.get("advance_recovery_policy") else 0,
    )
    if lg_type == bg.LG_ADVANCE and not (data.get("advance_recovery_policy") or "").strip():
        frappe.throw(_("An Advance Payment Guarantee requires the advance recovery policy."))
    if lg_type == bg.LG_ADVANCE and currency != (profile_doc.currency or ""):
        frappe.throw(
            _("An Advance Payment Guarantee must use the contract currency."),
            frappe.ValidationError,
        )
    margin_pct_raw = data.get("cash_margin_pct")
    margin_pct = to_decimal(
        facility.default_cash_margin_pct if margin_pct_raw in (None, "") else margin_pct_raw
    )
    if margin_pct < ZERO or margin_pct > 100:
        frappe.throw(_("Cash margin percentage must be between 0 and 100."))
    face = to_decimal(data.get("original_face_value"))
    if face <= ZERO:
        frappe.throw(_("The original face value must be positive."))
    margin_native = bg.round_currency(face * margin_pct / Decimal(100))
    margin_company = bg.convert_to_facility_currency(
        amount=margin_native,
        exchange_rate=rate,
        precision=_precision(profile),
    )
    margin_account = (data.get("margin_account") or "").strip()
    if not margin_account:
        margin_account, _cc = _treasury_account(company, MARGIN_ROLE)
    _assert_margin_account(margin_account, company, company_currency)
    classification = (data.get("margin_classification") or "").strip()
    if classification and classification not in bg.MARGIN_CLASSIFICATIONS:
        frappe.throw(_("Margin classification must be Current or Non-current Asset."))
    key = bg.canonical_guarantee_key(
        company=company,
        project=project,
        customer=customer,
        contract_reference=profile_doc.contract_reference,
        currency=currency,
        bank_lg_number=data.get("bank_lg_number"),
    )
    doc = frappe.get_doc(
        {
            "doctype": GUARANTEE_DOCTYPE,
            **data,
            "guarantee_key": key,
            "status": bg.GUARANTEE_DRAFT,
            "company_currency": company_currency,
            "facility_currency": facility_currency,
            "exchange_rate": rate,
            "cash_margin_pct": dec_str(margin_pct),
            "initial_cash_margin_amount": dec_str(margin_native),
            "initial_cash_margin_company_amount": dec_str(margin_company),
            # No cash is held until the bank-confirmed issuance event.
            "current_cash_margin_held": 0,
            "margin_account": margin_account,
            "margin_classification": classification,
            "bank_account": (data.get("bank_account") or "").strip() or facility.bank_account,
            "current_active_face_value": 0,
            "reserved_cover_amount": 0,
            "prepared_by": user,
            "prepared_on": str(now_datetime()),
            "last_event_hash": "",
        }
    )
    _validate_native_instrument(doc)
    _normalize_money_fields(doc)
    doc.guarantee_hash = bg.guarantee_hash(doc)
    with _guard(_GUARANTEE_GUARD, "__new__"):
        doc.insert(ignore_permissions=True)
    if (data.get("lg_scan") or "").strip():
        file_doc = validate_private_pdf_attachment(
            data.get("lg_scan"),
            GUARANTEE_DOCTYPE,
            doc.name,
            require_present=True,
            allowed_parents=[(GUARANTEE_DOCTYPE, doc.name)],
            label=_("LG scan"),
        )
        with _guard(_GUARANTEE_GUARD, doc.name):
            doc.lg_scan = file_doc.file_url or file_doc.name
            doc.lg_scan_sha256 = compute_file_sha256(file_doc)
            doc.save(ignore_permissions=True)
    return doc


def verify_contract_bank_guarantee(
    guarantee_name: str, *, margin_account: str | None = None, margin_classification: str | None = None
):
    """Finance verifies D-07 margin classification and the linked native instrument."""
    user = _current_user()
    _require_finance(user, "Finance verify a contract bank guarantee")
    _validate_facility, guarantee = _lock_facility_and_guarantee(guarantee_name)
    if guarantee.status != bg.GUARANTEE_DRAFT:
        if guarantee.finance_verified_by and (guarantee.finance_verification_hash or ""):
            expected = bg.guarantee_hash(guarantee)
            if guarantee.finance_verification_hash == expected:
                return guarantee
        frappe.throw(_("Only a Draft guarantee can be Finance verified."))
    if (guarantee.prepared_by or "") == user:
        frappe.throw(
            _("Segregation of Duties violation: the preparer cannot Finance verify the guarantee."),
            frappe.PermissionError,
        )
    account = (margin_account or guarantee.margin_account or "").strip()
    classification = (margin_classification or guarantee.margin_classification or "").strip()
    if classification not in bg.MARGIN_CLASSIFICATIONS:
        frappe.throw(_("Finance must classify the restricted margin as Current or Non-current Asset."))
    _assert_margin_account(account, guarantee.company, guarantee.company_currency)
    _validate_native_instrument(guarantee)
    with _guard(_GUARANTEE_GUARD, guarantee.name):
        guarantee.margin_account = account
        guarantee.margin_classification = classification
        guarantee.margin_classification_approved_by = user
        guarantee.margin_classification_approved_on = str(now_datetime())
        guarantee.finance_verified_by = user
        guarantee.finance_verified_on = str(now_datetime())
        guarantee.finance_verification_hash = bg.guarantee_hash(
            guarantee,
            finance_verified_by=user,
            finance_verified_on=guarantee.finance_verified_on,
        )
        guarantee.save(ignore_permissions=True)
    return guarantee


def _assert_guarantee_verified(guarantee) -> None:
    if not guarantee.finance_verified_by or not guarantee.finance_verification_hash:
        frappe.throw(_("The guarantee has not been Finance verified."))
    expected = bg.guarantee_hash(
        guarantee,
        finance_verified_by=guarantee.finance_verified_by,
        finance_verified_on=str(guarantee.finance_verified_on or ""),
    )
    if guarantee.finance_verification_hash != expected:
        frappe.throw(
            _("The guarantee Finance verification hash no longer verifies."),
            frappe.ValidationError,
        )


# ---------------------------------------------------------------------------
# Event ledger and vouchers
# ---------------------------------------------------------------------------


def _find_event_token(doc) -> str | None:
    values = [doc.get("user_remark"), doc.get("cheque_no")]
    for row in doc.get("accounts") or ():
        values.append(row.get("user_remark"))
    for value in values:
        text = str(value or "")
        index = text.find(EVENT_TOKEN)
        if index >= 0:
            return text[index + len(EVENT_TOKEN) :].split()[0].strip()
    return None


def _event_token(event_name: str) -> str:
    return f"{EVENT_TOKEN}{event_name}"


def _current_event_rows(guarantee_name: str, *, lock: bool = False) -> list:
    """Current (locking) event read in the shared facility -> guarantee -> request order.

    A plain ``get_all`` observes the transaction's original REPEATABLE READ snapshot, so
    an event committed while this transaction waited for the guarantee lock could be
    missed.  The ledger therefore uses a ``FOR UPDATE`` read at posting/reversal time.
    """
    suffix = " FOR UPDATE" if lock else ""
    return (
        _current_sql(
            f"""
        SELECT `name`, `event_key`, `event_hash`, `face_after`, `margin_after`,
               `face_delta`, `bank_reference`, `reduction_request`, `status`,
               `event_type`, `creation`
        FROM `tab{EVENT_DOCTYPE}`
        WHERE `guarantee` = %s
        ORDER BY `creation` ASC, `name` ASC{suffix}
        """,
            guarantee_name,
            as_dict=True,
        )
        or []
    )


def _current_request_rows(guarantee_name: str, *, lock: bool = True) -> list:
    """Current (locking) reduction-request read for one guarantee."""
    suffix = " FOR UPDATE" if lock else ""
    return (
        _current_sql(
            f"""
        SELECT `name`, `guarantee`, `certificate`, `status`, `requested_amount`,
               `endorsed_amount`, `creation`
        FROM `tab{REQUEST_DOCTYPE}`
        WHERE `guarantee` = %s
        ORDER BY `creation` ASC, `name` ASC{suffix}
        """,
            guarantee_name,
            as_dict=True,
        )
        or []
    )


def _previous_event_hash(guarantee, event_name: str | None = None) -> str:
    rows = [
        row for row in _current_event_rows(guarantee.name, lock=True) if (row.get("status") or "") == "Posted"
    ]
    if not rows:
        return ""
    if event_name and rows[-1].get("name") == event_name:
        return ""
    return rows[-1].get("event_hash") or ""


def _event_cash_rows(guarantee, event_type: str, effect: dict, commission: Decimal) -> list[dict]:
    company = guarantee.company
    company_currency = guarantee.company_currency
    rows = []
    if event_type == bg.EVENT_ISSUANCE:
        margin = to_decimal(effect["margin_delta"])
        if margin > ZERO:
            account, _cc = _treasury_account(company, MARGIN_ROLE)
            _assert_margin_account(account, company, company_currency)
            rows.append({"kind": "margin", "side": "debit", "account": account, "amount": margin})
        if commission > ZERO:
            account, _cc = _treasury_account(company, COMMISSION_ROLE)
            _assert_account(account, company, company_currency=company_currency, root_type="Expense")
            rows.append({"kind": "commission", "side": "debit", "account": account, "amount": commission})
        total = sum((row["amount"] for row in rows), ZERO)
        if total > ZERO:
            _assert_bank_account(guarantee.bank_account, company, company_currency)
            rows.append(
                {
                    "kind": "bank",
                    "side": "credit",
                    "account": guarantee.bank_account,
                    "amount": total,
                }
            )
    elif event_type == bg.EVENT_RENEWAL:
        if commission > ZERO:
            account, _cc = _treasury_account(company, COMMISSION_ROLE)
            _assert_account(account, company, company_currency=company_currency, root_type="Expense")
            _assert_bank_account(guarantee.bank_account, company, company_currency)
            rows = [
                {"kind": "commission", "side": "debit", "account": account, "amount": commission},
                {
                    "kind": "bank",
                    "side": "credit",
                    "account": guarantee.bank_account,
                    "amount": commission,
                },
            ]
    elif event_type == bg.EVENT_MARGIN_REFUND:
        refund = to_decimal(effect["margin_delta"]) * Decimal(-1)
        if refund > ZERO:
            _assert_margin_account(guarantee.margin_account, company, company_currency)
            _assert_bank_account(guarantee.bank_account, company, company_currency)
            rows = [
                {
                    "kind": "bank",
                    "side": "debit",
                    "account": guarantee.bank_account,
                    "amount": refund,
                },
                {
                    "kind": "margin",
                    "side": "credit",
                    "account": guarantee.margin_account,
                    "amount": refund,
                },
            ]
    elif event_type == bg.EVENT_LIQUIDATION:
        called = to_decimal(effect["called_amount"])
        applied = to_decimal(effect["margin_applied_on_call"])
        shortfall = to_decimal(effect["shortfall_amount"])
        loss_account, _cc = _treasury_account(company, CALL_LOSS_ROLE)
        _assert_account(loss_account, company, company_currency=company_currency, root_type="Expense")
        rows.append({"kind": "loss", "side": "debit", "account": loss_account, "amount": called})
        if applied > ZERO:
            _assert_margin_account(guarantee.margin_account, company, company_currency)
            rows.append(
                {
                    "kind": "margin",
                    "side": "credit",
                    "account": guarantee.margin_account,
                    "amount": applied,
                }
            )
        if shortfall > ZERO:
            _assert_bank_account(guarantee.bank_account, company, company_currency)
            rows.append(
                {
                    "kind": "bank",
                    "side": "credit",
                    "account": guarantee.bank_account,
                    "amount": shortfall,
                }
            )
    debits = sum((row["amount"] for row in rows if row["side"] == "debit"), ZERO)
    credits = sum((row["amount"] for row in rows if row["side"] == "credit"), ZERO)
    if abs(debits - credits) > _tolerance(2):
        raise bg.BankGuaranteeError("unbalanced_event", "Guarantee event voucher rows are not balanced.")
    return rows


def _build_event_journal_entry(event, guarantee, rows):
    accounts = []
    for row in rows:
        entry = {
            "account": row["account"],
            "project": guarantee.project,
            "cost_center": guarantee.cost_center,
            "user_remark": f"{_event_token(event.name)} {row['kind']}",
        }
        if row["side"] == "debit":
            entry["debit_in_account_currency"] = dec_str(row["amount"])
        else:
            entry["credit_in_account_currency"] = dec_str(row["amount"])
        accounts.append(entry)
    return frappe.get_doc(
        {
            "doctype": JOURNAL_ENTRY,
            "voucher_type": JOURNAL_ENTRY,
            "company": guarantee.company,
            "posting_date": str(event.posting_date)[:10],
            "user_remark": f"{_event_token(event.name)} {event.event_type}",
            "cheque_no": event.name,
            "cheque_date": str(event.posting_date)[:10],
            "accounts": accounts,
        }
    )


def recompute_guarantee_balances(
    guarantee_name: str,
    *,
    assert_current: bool = True,
    guarantee=None,
    lock: bool = False,
):
    """Recompute face and margin from the latest posted event, not a cached field.

    The latest non-reversed event carries the authoritative ``face_after``/``margin_after``
    written under the guarantee lock.  A mismatch means a direct write or a lost reversal;
    it fails closed before any further capacity or margin check.
    """
    rows = [
        row for row in _current_event_rows(guarantee_name, lock=lock) if (row.get("status") or "") == "Posted"
    ]
    face = to_decimal(rows[-1].get("face_after")) if rows else ZERO
    margin = to_decimal(rows[-1].get("margin_after")) if rows else ZERO
    if assert_current:
        current = (
            guarantee
            if guarantee is not None
            else frappe.db.get_value(
                GUARANTEE_DOCTYPE,
                guarantee_name,
                ["current_active_face_value", "current_cash_margin_held"],
                as_dict=True,
            )
        )
        if current:
            if abs(to_decimal(current.get("current_active_face_value")) - face) > _tolerance(2):
                frappe.throw(
                    _("Guarantee face does not reconcile to its posted event ledger."),
                    frappe.ValidationError,
                )
            if abs(to_decimal(current.get("current_cash_margin_held")) - margin) > _tolerance(2):
                frappe.throw(
                    _("Guarantee margin does not reconcile to its posted event ledger."),
                    frappe.ValidationError,
                )
    return {"face": face, "margin": margin, "last_event": rows[-1].get("name") if rows else None}


def _find_existing_event(guarantee_name: str, bank_reference: str):
    key = bg.event_key(guarantee=guarantee_name, bank_reference=bank_reference)
    for row in _current_event_rows(guarantee_name, lock=True):
        if (row.get("event_key") or "") == key:
            return frappe.get_doc(EVENT_DOCTYPE, row.get("name"), for_update=True)
    return None


def _date_text(value) -> str:
    return str(value or "")[:10]


def _same_amount(actual, expected) -> bool:
    return abs(to_decimal(actual) - to_decimal(expected)) <= _tolerance(2)


def _cover_impairment_note(notes, reserved, face_after) -> str:
    marker = (
        "Reserved retention-LG cover impaired by bank call: "
        f"reserved {dec_str(reserved)}, face after {dec_str(face_after)}."
    )
    existing = (notes or "").strip()
    return f"{existing}\n{marker}" if existing else marker


def _assert_retry_matches(
    existing,
    *,
    event_type: str,
    amount,
    margin_amount,
    commission_amount,
    called_amount,
    shortfall_amount,
    new_expiry,
    reduction_request,
    evidence_reference: str,
    evidence_sha256: str,
    effective_date: str | None,
    posting_date: str | None,
) -> None:
    """Refuse reuse of a bank reference for a different operation identity."""

    def conflict():
        frappe.throw(
            _(
                "Bank reference '{0}' was already posted with a different amount, request, "
                "evidence or event identity. Use the original payload or a new bank advice "
                "reference."
            ).format(existing.get("bank_reference") or ""),
            frappe.ValidationError,
        )

    if (existing.get("event_type") or "") != event_type:
        conflict()
    expected_face_delta = ZERO
    expected_margin_delta = ZERO
    expected_called = ZERO
    expected_applied = ZERO
    expected_shortfall = ZERO
    if event_type == bg.EVENT_ISSUANCE:
        expected_face_delta = to_decimal(amount)
        expected_margin_delta = to_decimal(margin_amount)
    elif event_type in (bg.EVENT_REDUCTION, bg.EVENT_RETURN):
        expected_face_delta = to_decimal(amount) * Decimal(-1)
    elif event_type == bg.EVENT_MARGIN_REFUND:
        expected_margin_delta = to_decimal(margin_amount) * Decimal(-1)
    elif event_type == bg.EVENT_LIQUIDATION:
        expected_face_delta = to_decimal(called_amount) * Decimal(-1)
        expected_margin_delta = to_decimal(margin_amount) * Decimal(-1)
        expected_called = to_decimal(called_amount)
        expected_applied = to_decimal(margin_amount)
        expected_shortfall = to_decimal(shortfall_amount)
    for field, expected in (
        ("face_delta", expected_face_delta),
        ("margin_delta", expected_margin_delta),
        ("commission_amount", commission_amount),
        ("called_amount", expected_called),
        ("called_margin_applied", expected_applied),
        ("called_shortfall_amount", expected_shortfall),
    ):
        if not _same_amount(existing.get(field), expected):
            conflict()
    if event_type == bg.EVENT_RENEWAL and _date_text(existing.get("expiry_after")) != _date_text(new_expiry):
        conflict()
    if (existing.get("reduction_request") or "") != (reduction_request or ""):
        conflict()
    if (existing.get("evidence_reference") or "") != (evidence_reference or ""):
        conflict()
    if evidence_sha256 and (existing.get("evidence_sha256") or "").lower() != evidence_sha256.lower():
        conflict()
    if _date_text(existing.get("effective_date")) != _date_text(effective_date or nowdate()):
        conflict()
    if _date_text(existing.get("posting_date")) != _date_text(posting_date or effective_date or nowdate()):
        conflict()


def _assert_can_reduce_face(guarantee, event_type: str, effect: dict, notes: str) -> str:
    """Refuse voluntary movement that would silently strand reserved retention cover.

    A bank-confirmed call is a fact and may impair the reservation; it is posted with a
    deterministic audit note so the shortfall in reserved cover remains visible.
    """
    reserved = to_decimal(guarantee.get("reserved_cover_amount"))
    face_after = effect["face_after"]
    if reserved <= ZERO or face_after + _tolerance(2) >= reserved:
        return notes
    if event_type == bg.EVENT_LIQUIDATION:
        return _cover_impairment_note(notes, reserved, face_after)
    if event_type in (bg.EVENT_REDUCTION, bg.EVENT_RETURN):
        frappe.throw(
            _(
                "The guarantee still has {0} of reserved retention-LG cover. A voluntary "
                "reduction or return that leaves only {1} of face would strand that cover; "
                "cancel or reassign the linked release first."
            ).format(dec_str(reserved), dec_str(face_after)),
            frappe.ValidationError,
        )
    return notes


def _post_event_locked(
    facility,
    guarantee,
    *,
    event_type: str,
    bank_reference: str,
    bank_confirmed: bool,
    evidence_reference: str,
    evidence_sha256: str = "",
    effective_date: str | None = None,
    posting_date: str | None = None,
    amount=0,
    margin_amount=0,
    commission_amount=0,
    called_amount=0,
    shortfall_amount=0,
    new_expiry=None,
    reduction_request: str | None = None,
    notes: str = "",
    supporting_evidence: str | None = None,
    prepared_by: str | None = None,
):
    user = prepared_by or _current_user()
    reference = bg.assert_bank_confirmation(
        event_type=event_type,
        bank_reference=bank_reference,
        bank_confirmed=bank_confirmed,
        evidence_reference=evidence_reference,
    )
    amount = to_decimal(amount)
    margin_amount = to_decimal(margin_amount)
    commission_amount = to_decimal(commission_amount)
    called_amount = to_decimal(called_amount)
    shortfall_amount = to_decimal(shortfall_amount)
    return_derived = event_type == bg.EVENT_RETURN and amount <= ZERO
    if return_derived:
        amount = to_decimal(guarantee.current_active_face_value)
    if reduction_request and _REQUEST_GUARD.get() != reduction_request:
        frappe.throw(
            _(
                "A bank reduction linked to a reduction request must be posted through "
                "endorse_reduction_request so the request state and amount stay synchronized."
            ),
            frappe.PermissionError,
        )
    if event_type == bg.EVENT_ISSUANCE:
        amount = guarantee.original_face_value
        if to_decimal(margin_amount) <= ZERO:
            margin_amount = guarantee.initial_cash_margin_company_amount
    existing = _find_existing_event(guarantee.name, reference)
    if existing:
        if (existing.status or "") == "Reversed":
            frappe.throw(
                _(
                    "Bank reference '{0}' belongs to a reversed event; use the new bank advice reference."
                ).format(reference),
                frappe.ValidationError,
            )
        if (existing.status or "") != "Posted":
            frappe.throw(
                _(
                    "Bank reference '{0}' belongs to an event that is not posted; complete or "
                    "reverse it before retrying."
                ).format(reference),
                frappe.ValidationError,
            )
        if return_derived:
            amount = abs(to_decimal(existing.get("face_delta")))
        _assert_retry_matches(
            existing,
            event_type=event_type,
            amount=amount,
            margin_amount=margin_amount,
            commission_amount=commission_amount,
            called_amount=called_amount,
            shortfall_amount=shortfall_amount,
            new_expiry=new_expiry,
            reduction_request=reduction_request,
            evidence_reference=evidence_reference,
            evidence_sha256=evidence_sha256,
            effective_date=effective_date,
            posting_date=posting_date,
        )
        return existing
    recompute_guarantee_balances(guarantee.name, guarantee=guarantee, lock=True)
    bg.validate_guarantee_transition(guarantee.status, event_type)
    precision = bg.DEFAULT_PRECISION
    effect = bg.event_effect(
        event_type=event_type,
        active_face=guarantee.current_active_face_value,
        margin_held=guarantee.current_cash_margin_held,
        amount=amount,
        margin_amount=margin_amount,
        commission_amount=commission_amount,
        called_amount=called_amount,
        shortfall_amount=shortfall_amount,
        old_expiry=guarantee.expiry_date,
        new_expiry=new_expiry,
        precision=precision,
    )
    notes = _assert_can_reduce_face(guarantee, event_type, effect, notes)
    if event_type == bg.EVENT_ISSUANCE:
        _assert_guarantee_verified(guarantee)
        native = _validate_native_instrument(guarantee)
        if cint(native.docstatus) != 1:
            frappe.throw(
                _("Submit the native Bank Guarantee before recording the issuance event."),
                frappe.ValidationError,
            )
    if event_type in (bg.EVENT_ISSUANCE,):
        converted = bg.convert_to_facility_currency(
            amount=effect["face_after"],
            exchange_rate=guarantee.exchange_rate,
            precision=precision,
        )
        other_exposure = bg.facility_exposure_from_guarantees(
            [
                {
                    "status": row.status,
                    "currency": row.currency,
                    "exchange_rate": row.exchange_rate,
                    "current_active_face_value": dec_str(to_decimal(row.current_active_face_value)),
                }
                for row in _guarantee_rows_for_facility(facility.name, lock=True)
                if row.name != guarantee.name
            ],
            facility_currency=facility.currency,
        )["utilized_exposure"]
        try:
            bg.ensure_facility_capacity(
                facility_limit=dec_str(to_decimal(facility.total_lg_facility_limit)),
                utilized_exposure=other_exposure,
                requested_exposure=converted,
                precision=precision,
            )
        except bg.BankGuaranteeError as exc:
            frappe.throw(_(exc.message), frappe.ValidationError)
    status_before = guarantee.status
    status_after = bg.next_guarantee_status(
        guarantee.status, event_type, face_after=effect["face_after"], precision=precision
    )
    prior_hash = _previous_event_hash(guarantee)
    event = frappe.get_doc(
        {
            "doctype": EVENT_DOCTYPE,
            "guarantee": guarantee.name,
            "bank_credit_facility": guarantee.bank_credit_facility,
            "company": guarantee.company,
            "project": guarantee.project,
            "currency": guarantee.currency,
            "company_currency": guarantee.company_currency,
            "event_type": event_type,
            "status": "Draft",
            "bank_reference": reference,
            "event_key": bg.event_key(guarantee=guarantee.name, bank_reference=reference),
            "effective_date": str(effective_date or nowdate())[:10],
            "posting_date": str(posting_date or effective_date or nowdate())[:10],
            "face_before": dec_str(effect["face_before"]),
            "face_after": dec_str(effect["face_after"]),
            "face_delta": dec_str(effect["face_delta"]),
            "margin_before": dec_str(effect["margin_before"]),
            "margin_after": dec_str(effect["margin_after"]),
            "margin_delta": dec_str(effect["margin_delta"]),
            "commission_amount": dec_str(commission_amount),
            "called_amount": dec_str(called_amount),
            "called_margin_applied": dec_str(effect["margin_applied_on_call"]),
            "called_shortfall_amount": dec_str(effect["shortfall_amount"]),
            "expiry_before": str(guarantee.expiry_date or "")[:10],
            "expiry_after": str(new_expiry or guarantee.expiry_date or "")[:10],
            "status_before": status_before,
            "status_after": status_after,
            "called_total_before": dec_str(to_decimal(guarantee.called_amount)),
            "margin_refunded_before": dec_str(to_decimal(guarantee.margin_refunded)),
            "commissions_before": dec_str(to_decimal(guarantee.cumulative_commissions_charged)),
            "prior_event_hash": prior_hash,
            "evidence_reference": evidence_reference,
            "evidence_sha256": (evidence_sha256 or "").lower(),
            "reduction_request": reduction_request or None,
            "prepared_by": user,
            "prepared_on": str(now_datetime()),
            "notes": notes,
        }
    )
    with _guard(_EVENT_GUARD, "__new__"):
        event.insert(ignore_permissions=True)
    if (supporting_evidence or "").strip():
        file_doc = validate_private_pdf_attachment(
            supporting_evidence,
            EVENT_DOCTYPE,
            event.name,
            require_present=True,
            allowed_parents=[(EVENT_DOCTYPE, event.name)],
            label=_("Bank advice evidence"),
        )
        with _guard(_EVENT_GUARD, event.name):
            event.supporting_evidence = file_doc.file_url or file_doc.name
            event.evidence_sha256 = compute_file_sha256(file_doc)
            event.save(ignore_permissions=True)
    rows = _event_cash_rows(guarantee, event_type, effect, to_decimal(commission_amount))
    je_name = ""
    if rows:
        je = _build_event_journal_entry(event, guarantee, rows)
        with _guard(_EVENT_JE_GUARD, event.name):
            je.insert(ignore_permissions=True)
            je.submit()
        je_name = je.name
    with _guard(_EVENT_GUARD, event.name):
        event.status = "Posted"
        event.journal_entry = je_name or None
        event.event_hash = bg.event_hash(
            {
                **event.as_dict(),
                "face_delta": dec_str(effect["face_delta"]),
                "margin_delta": dec_str(effect["margin_delta"]),
                "journal_entry": je_name,
            },
            prior_hash=prior_hash,
        )
        event.save(ignore_permissions=True)
    with _guard(_GUARANTEE_GUARD, guarantee.name):
        guarantee.current_active_face_value = dec_str(effect["face_after"])
        guarantee.current_cash_margin_held = dec_str(effect["margin_after"])
        guarantee.called_amount = dec_str(to_decimal(guarantee.called_amount) + to_decimal(called_amount))
        guarantee.called_shortfall_amount = dec_str(
            to_decimal(guarantee.called_shortfall_amount) + to_decimal(effect["shortfall_amount"])
        )
        guarantee.margin_applied_on_call = dec_str(
            to_decimal(guarantee.margin_applied_on_call) + to_decimal(effect["margin_applied_on_call"])
        )
        if event_type == bg.EVENT_MARGIN_REFUND:
            guarantee.margin_refunded = dec_str(
                to_decimal(guarantee.margin_refunded) + to_decimal(effect["margin_delta"]) * Decimal(-1)
            )
        if event_type == bg.EVENT_RENEWAL and new_expiry:
            guarantee.expiry_date = str(new_expiry)[:10]
        if event_type in (bg.EVENT_RENEWAL, bg.EVENT_ISSUANCE):
            guarantee.cumulative_commissions_charged = dec_str(
                to_decimal(guarantee.cumulative_commissions_charged) + to_decimal(commission_amount)
            )
        if event_type == bg.EVENT_EXPIRY:
            guarantee.last_expiry_alert_on = str(now_datetime())
            guarantee.expiry_notice_state = "Bank Confirmation Pending"
        guarantee.status = status_after
        guarantee.last_event_hash = event.event_hash
        guarantee.last_event_on = str(now_datetime())
        guarantee.save(ignore_permissions=True)
    recompute_facility_exposure(facility.name, lock=True)
    return event


def post_guarantee_event(guarantee_name: str, event_type: str, **payload):
    user = _current_user()
    if payload.get("reduction_request"):
        frappe.throw(
            _(
                "A bank reduction linked to a reduction request must be posted through "
                "endorse_reduction_request."
            ),
            frappe.PermissionError,
        )
    if event_type == bg.EVENT_EXPIRY:
        # Expiry is an operational reminder, not a financial posting; Treasury may record it.
        _require_role(
            user,
            TREASURY_ROLES | FINANCE_VERIFIER_ROLES,
            "record a guarantee expiry reminder",
        )
    else:
        _require_finance(user, "post a bank guarantee event")
    facility, guarantee = _lock_facility_and_guarantee(guarantee_name)
    _enforce_scope(guarantee.project, guarantee.boq_header)
    if guarantee.status == bg.GUARANTEE_DRAFT and event_type != bg.EVENT_ISSUANCE:
        frappe.throw(_("A Draft guarantee can only receive its issuance event."))
    event = _post_event_locked(
        facility,
        guarantee,
        event_type=event_type,
        bank_reference=payload.get("bank_reference"),
        bank_confirmed=payload.get("bank_confirmed", 1),
        evidence_reference=payload.get("evidence_reference"),
        evidence_sha256=payload.get("evidence_sha256", ""),
        effective_date=payload.get("effective_date"),
        posting_date=payload.get("posting_date"),
        amount=payload.get("amount") or 0,
        margin_amount=payload.get("margin_amount") or 0,
        commission_amount=payload.get("commission_amount") or 0,
        called_amount=payload.get("called_amount") or 0,
        shortfall_amount=payload.get("shortfall_amount") or 0,
        new_expiry=payload.get("new_expiry"),
        reduction_request=payload.get("reduction_request"),
        notes=payload.get("notes", ""),
        supporting_evidence=payload.get("supporting_evidence"),
    )
    return event


def record_expiry_lapse(guarantee_name: str, *, bank_reference: str, effective_date: str | None = None):
    """Alert only: expiry never releases face or margin without bank confirmation."""
    return post_guarantee_event(
        guarantee_name,
        bg.EVENT_EXPIRY,
        bank_reference=bank_reference,
        bank_confirmed=0,
        evidence_reference="Expiry reminder",
        effective_date=effective_date,
    )


def confirm_margin_refund(
    guarantee_name: str,
    *,
    amount,
    bank_reference: str,
    evidence_reference: str,
    effective_date: str,
    posting_date: str | None = None,
    evidence_sha256: str = "",
):
    """A confirmed bank refund is the only event allowed to reduce held margin."""
    return post_guarantee_event(
        guarantee_name,
        bg.EVENT_MARGIN_REFUND,
        amount=0,
        margin_amount=amount,
        bank_reference=bank_reference,
        bank_confirmed=1,
        evidence_reference=evidence_reference,
        effective_date=effective_date,
        posting_date=posting_date,
        evidence_sha256=evidence_sha256,
    )


def liquidate_guarantee(
    guarantee_name: str,
    *,
    called_amount,
    margin_applied,
    bank_reference: str,
    evidence_reference: str,
    effective_date: str,
    posting_date: str | None = None,
    evidence_sha256: str = "",
):
    called = to_decimal(called_amount)
    applied = to_decimal(margin_applied)
    return post_guarantee_event(
        guarantee_name,
        bg.EVENT_LIQUIDATION,
        called_amount=called,
        margin_amount=applied,
        shortfall_amount=called - applied,
        bank_reference=bank_reference,
        bank_confirmed=1,
        evidence_reference=evidence_reference,
        effective_date=effective_date,
        posting_date=posting_date,
        evidence_sha256=evidence_sha256,
    )


def confirm_return(
    guarantee_name: str,
    *,
    bank_reference: str,
    evidence_reference: str,
    effective_date: str,
    posting_date: str | None = None,
    evidence_sha256: str = "",
):
    return post_guarantee_event(
        guarantee_name,
        bg.EVENT_RETURN,
        amount=0,
        bank_reference=bank_reference,
        bank_confirmed=1,
        evidence_reference=evidence_reference,
        effective_date=effective_date,
        posting_date=posting_date,
        evidence_sha256=evidence_sha256,
    )


def confirm_reduction(
    guarantee_name: str,
    *,
    amount,
    bank_reference: str,
    evidence_reference: str,
    effective_date: str,
    posting_date: str | None = None,
    evidence_sha256: str = "",
    reduction_request: str | None = None,
):
    """A bank-endorsed partial reduction changes face only."""
    return post_guarantee_event(
        guarantee_name,
        bg.EVENT_REDUCTION,
        amount=amount,
        bank_reference=bank_reference,
        bank_confirmed=1,
        evidence_reference=evidence_reference,
        effective_date=effective_date,
        posting_date=posting_date,
        evidence_sha256=evidence_sha256,
        reduction_request=reduction_request,
    )


def renew_guarantee(
    guarantee_name: str,
    *,
    new_expiry: str,
    commission_amount=0,
    bank_reference: str,
    evidence_reference: str,
    effective_date: str,
    posting_date: str | None = None,
    evidence_sha256: str = "",
):
    return post_guarantee_event(
        guarantee_name,
        bg.EVENT_RENEWAL,
        new_expiry=new_expiry,
        commission_amount=commission_amount,
        bank_reference=bank_reference,
        bank_confirmed=1,
        evidence_reference=evidence_reference,
        effective_date=effective_date,
        posting_date=posting_date,
        evidence_sha256=evidence_sha256,
    )


# ---------------------------------------------------------------------------
# Advance reduction requests
# ---------------------------------------------------------------------------


def _certificate_advance_recovery(certificate_type: str, certificate: str) -> Decimal:
    doc = frappe.get_doc(certificate_type, certificate)
    if (doc.get("status") or "") != "Commercial Approved":
        frappe.throw(_("The linked certificate is not commercially approved."))
    lines = list(doc.get("deduction_lines") or ())
    for line in lines:
        if (line.get("summary_bucket") or "") == "Advance Recovery":
            return to_decimal(line.get("period_approved_amount"))
    for row in doc.get("financial_summary") or ():
        if (row.get("component_type") or "") == "Advance Recovery":
            for field in ("approved_amount", "period_approved_amount"):
                if row.get(field) not in (None, ""):
                    return to_decimal(row.get(field))
    return ZERO


def _outstanding_reduction_requests(guarantee_name: str, *, rows=None) -> Decimal:
    if rows is None:
        rows = _current_request_rows(guarantee_name, lock=True)
    total = ZERO
    for row in rows or ():
        if (row.get("status") or "") not in (
            bg.REQUEST_REQUESTED,
            bg.REQUEST_PARTIALLY_ENDORSED,
        ):
            continue
        total += max(
            ZERO,
            to_decimal(row.get("requested_amount")) - to_decimal(row.get("endorsed_amount")),
        )
    return total


def create_reduction_request(
    guarantee_name: str,
    *,
    certificate_type: str,
    certificate: str,
    requested_amount=None,
    bank_request_reference: str = "",
    evidence_reference: str = "",
    effective_date: str | None = None,
):
    user = _current_user()
    _require_role(user, GUARANTEE_ROLES, "request an advance guarantee reduction")
    _facility, guarantee = _lock_facility_and_guarantee(guarantee_name)
    _enforce_scope(guarantee.project, guarantee.boq_header)
    if (guarantee.lg_type or "") != bg.LG_ADVANCE:
        frappe.throw(_("Only an Advance Payment Guarantee supports progressive reduction."))
    if guarantee.status not in bg.LIVE_GUARANTEE_STATUSES:
        frappe.throw(_("The advance guarantee is not live."))
    policy_name = (guarantee.advance_recovery_policy or "").strip()
    if not policy_name:
        frappe.throw(_("The advance guarantee has no recovery policy."))
    policy = frappe.get_doc("Advance Recovery Policy", policy_name)
    remaining_principal = to_decimal(policy.remaining_advance_balance)
    certificate_eligible = _certificate_advance_recovery(certificate_type, certificate)
    request_rows = _current_request_rows(guarantee.name, lock=True)
    already_requested_here = ZERO
    for row in request_rows:
        if (row.get("certificate") or "") != certificate:
            continue
        if (row.get("status") or "") in (bg.REQUEST_REJECTED, bg.REQUEST_CANCELLED):
            continue
        already_requested_here += to_decimal(row.get("requested_amount"))
    eligible_recoveries = max(ZERO, certificate_eligible - already_requested_here)
    try:
        info = bg.advance_reduction_request(
            endorsed_face=guarantee.current_active_face_value,
            remaining_principal=remaining_principal,
            coverage_ratio=(
                bg.DEFAULT_COVERAGE_RATIO
                if guarantee.advance_coverage_ratio in (None, "")
                else guarantee.advance_coverage_ratio
            ),
            floor_amount=guarantee.advance_floor_amount or 0,
            eligible_unapplied_recoveries=eligible_recoveries,
            outstanding_requests=_outstanding_reduction_requests(guarantee.name, rows=request_rows),
            requested_amount=requested_amount,
        )
    except bg.BankGuaranteeError as exc:
        frappe.throw(_(exc.message), frappe.ValidationError)
    if info["request_amount"] <= ZERO:
        frappe.throw(
            _("No eligible advance-guarantee reduction is available for this certificate."),
            frappe.ValidationError,
        )
    doc = frappe.get_doc(
        {
            "doctype": REQUEST_DOCTYPE,
            "guarantee": guarantee.name,
            "company": guarantee.company,
            "project": guarantee.project,
            "currency": guarantee.currency,
            "status": bg.REQUEST_REQUESTED,
            "certificate_type": certificate_type,
            "certificate": certificate,
            "requested_amount": dec_str(info["request_amount"]),
            "endorsed_amount": 0,
            "remaining_principal": dec_str(info["remaining_principal"]),
            "required_cover": dec_str(info["required_cover"]),
            "eligible_recoveries": dec_str(info["eligible_unapplied_recoveries"]),
            "outstanding_requests": dec_str(info["outstanding_requests"]),
            "bank_request_reference": bank_request_reference,
            "evidence_reference": evidence_reference,
            "effective_date": str(effective_date or nowdate())[:10],
            "prepared_by": user,
            "prepared_on": str(now_datetime()),
        }
    )
    with _guard(_GUARANTEE_GUARD, guarantee.name):
        doc.insert(ignore_permissions=True)
    return doc


def _sync_reduction_request_locked(request, guarantee) -> None:
    """Restore the request from its posted/reversed linked endorsement ledger.

    The event ledger is authoritative under the guarantee lock.  Recomputing instead of
    adding/subtracting the latest delta makes a retry or a reversal after several partial
    endorsements restore the exact prior amount, status and latest event.
    """
    rows = [
        row
        for row in _current_event_rows(guarantee.name, lock=True)
        if (row.get("status") or "") == "Posted" and (row.get("reduction_request") or "") == request.name
    ]
    endorsed = ZERO
    for row in rows:
        endorsed += max(ZERO, to_decimal(row.get("face_delta")) * Decimal(-1))
    requested = to_decimal(request.requested_amount)
    if endorsed <= _tolerance(2):
        endorsed = ZERO
        status = bg.REQUEST_REQUESTED
    elif endorsed >= requested - _tolerance(2):
        status = bg.REQUEST_ENDORSED
    else:
        status = bg.REQUEST_PARTIALLY_ENDORSED
    latest = rows[-1] if rows else None
    with _guard(_GUARANTEE_GUARD, guarantee.name):
        request.endorsed_amount = dec_str(endorsed)
        request.status = status
        request.last_event = latest.get("name") if latest else None
        request.bank_reference = (latest.get("bank_reference") or "") if latest else ""
        request.save(ignore_permissions=True)


def endorse_reduction_request(
    request_name: str,
    *,
    amount,
    bank_reference: str,
    evidence_reference: str,
    effective_date: str,
    posting_date: str | None = None,
    evidence_sha256: str = "",
):
    user = _current_user()
    _require_finance(user, "endorse an advance guarantee reduction request")
    seed = frappe.db.get_value(REQUEST_DOCTYPE, request_name, "guarantee")
    if not seed:
        frappe.throw(_("Reduction request {0} does not exist.").format(request_name))
    facility, guarantee = _lock_facility_and_guarantee(seed)
    # Global lock order: facility -> guarantee -> request -> event.
    _lock_row(REQUEST_DOCTYPE, request_name)
    request = frappe.get_doc(REQUEST_DOCTYPE, request_name, for_update=True)
    if (request.guarantee or "") != guarantee.name:
        frappe.throw(
            _("The reduction request changed concurrently. Retry the operation."),
            frappe.ValidationError,
        )
    if (request.prepared_by or "") == user:
        frappe.throw(
            _("Segregation of Duties violation: the requester cannot post the bank endorsement."),
            frappe.PermissionError,
        )
    endorsed = to_decimal(amount)
    if endorsed <= ZERO:
        frappe.throw(
            _("The endorsed amount must be positive and cannot exceed the remaining request."),
            frappe.ValidationError,
        )
    existing = _find_existing_event(guarantee.name, bank_reference)
    if existing is None:
        if request.status not in (bg.REQUEST_REQUESTED, bg.REQUEST_PARTIALLY_ENDORSED):
            frappe.throw(_("The reduction request is not open."))
        remaining = to_decimal(request.requested_amount) - to_decimal(request.endorsed_amount)
        if endorsed > remaining + _tolerance(2):
            frappe.throw(
                _("The endorsed amount must be positive and cannot exceed the remaining request."),
                frappe.ValidationError,
            )
    with _request_guard(request.name):
        event = _post_event_locked(
            facility,
            guarantee,
            event_type=bg.EVENT_REDUCTION,
            bank_reference=bank_reference,
            bank_confirmed=1,
            evidence_reference=evidence_reference,
            evidence_sha256=evidence_sha256,
            effective_date=effective_date,
            posting_date=posting_date,
            amount=endorsed,
            reduction_request=request.name,
            prepared_by=user,
        )
    _sync_reduction_request_locked(request, guarantee)
    return event


# ---------------------------------------------------------------------------
# Retention LG cover (D-05)
# ---------------------------------------------------------------------------


def assert_retention_cover_for_release(
    guarantee_name: str,
    *,
    release_amount,
    release_date: str,
    beneficiary: str,
    company: str,
    contract_reference: str,
    currency: str,
    own_reserved_amount=0,
):
    guarantee = frappe.get_doc(GUARANTEE_DOCTYPE, guarantee_name)
    reserved = to_decimal(guarantee.reserved_cover_amount) - to_decimal(own_reserved_amount)
    try:
        return bg.assert_retention_lg_cover(
            lg_type=guarantee.lg_type,
            guarantee_status=guarantee.status,
            accepted_by_employer=guarantee.accepted_by_employer,
            beneficiary=guarantee.customer,
            company=guarantee.company,
            contract_reference=guarantee.contract_reference,
            currency=guarantee.currency,
            expiry_date=str(guarantee.expiry_date or "")[:10],
            release_date=str(release_date)[:10],
            active_face=dec_str(to_decimal(guarantee.current_active_face_value)),
            reserved_cover=dec_str(reserved),
            requested_amount=dec_str(to_decimal(release_amount)),
        )
    except bg.BankGuaranteeError as exc:
        frappe.throw(_(exc.message), frappe.ValidationError)


def reserve_retention_cover(
    guarantee_name: str,
    *,
    release: str,
    pool_key: str,
    amount,
    release_date: str,
    beneficiary: str,
    company: str,
    contract_reference: str,
    currency: str,
):
    """Reserve unused retention-LG cover once, under facility -> guarantee locks."""
    user = _current_user()
    _require_role(user, GUARANTEE_ROLES, "reserve retention LG cover")
    _facility, guarantee = _lock_facility_and_guarantee(guarantee_name)
    info = assert_retention_cover_for_release(
        guarantee.name,
        release_amount=amount,
        release_date=release_date,
        beneficiary=beneficiary,
        company=company,
        contract_reference=contract_reference,
        currency=currency,
    )
    if info["available_after"] < ZERO - _tolerance(2):
        frappe.throw(_("Retention LG cover is insufficient."), frappe.ValidationError)
    new_reserved = to_decimal(guarantee.reserved_cover_amount) + to_decimal(amount)
    cover_hash = bg.cover_reservation_hash(
        release=release,
        guarantee=guarantee.name,
        pool_key=pool_key,
        amount=amount,
        release_date=release_date,
        beneficiary=beneficiary,
        company=company,
        contract_reference=contract_reference,
        currency=currency,
    )
    with _guard(_GUARANTEE_GUARD, guarantee.name):
        guarantee.reserved_cover_amount = dec_str(new_reserved)
        guarantee.last_cover_reserved_on = str(now_datetime())
        guarantee.last_cover_release = release
        guarantee.save(ignore_permissions=True)
    return {"guarantee": guarantee.name, "cover_hash": cover_hash, "info": info}


def release_retention_cover(
    guarantee_name: str, *, release: str, amount, release_date: str, reason: str = ""
):
    """Free a cancelled release's cover; a reversed settlement keeps cover reserved."""
    user = _current_user()
    _require_role(user, GUARANTEE_ROLES, "release retention LG cover")
    _facility, guarantee = _lock_facility_and_guarantee(guarantee_name)
    reserved = to_decimal(guarantee.reserved_cover_amount)
    amount = to_decimal(amount)
    if amount <= ZERO:
        return guarantee
    if amount > reserved + _tolerance(2):
        frappe.throw(_("The cover release exceeds the reserved amount."), frappe.ValidationError)
    with _guard(_GUARANTEE_GUARD, guarantee.name):
        guarantee.reserved_cover_amount = dec_str(reserved - amount)
        guarantee.last_cover_released_on = str(now_datetime())
        guarantee.last_cover_release = release
        guarantee.save(ignore_permissions=True)
    return guarantee


def retire_settled_retention_cover(
    guarantee_name: str,
    *,
    release_names: list[str] | tuple[str, ...],
    employer_completion_reference: str,
    bank_advice_reference: str,
    evidence_reference: str,
    retirement_date: str,
    commercial_approver: str = "",
    reason: str = "",
) -> dict:
    """Retire reserved retention-LG cover for settled releases upon DLP/taking-over and bank advice.

    Enforces FD-11 Decision 2:
    - Finance/Treasury role authorization and Segregation of Duties (cannot self-retire own
      prepared release or match the commercial approver).
    - Requires explicit Employer completion/DLP reference, bank advice reference, supporting
      evidence reference, and retirement date.
    - Follows canonical lock order: facility -> guarantee -> pools (sorted) -> releases (sorted).
    - Every release must be Settled with active, unretired retention LG cover on this guarantee.
    """
    from construction.services import ipc_held_fund_service as hf_service
    from construction.services import ipc_held_funds as hf
    from construction.services.feature_flags import is_enabled

    user = _current_user()
    if not is_enabled("enable_ipc_certification"):
        frappe.throw(
            _(
                "Enable IPC Certification in Construction Settings before retiring settled retention LG cover."
            ),
            frappe.ValidationError,
        )
    _require_finance(user, "retire settled retention LG cover")
    completion_ref = (employer_completion_reference or "").strip()
    bank_ref = (bank_advice_reference or "").strip()
    ev_ref = (evidence_reference or "").strip()
    retire_date = str(retirement_date or "").strip()[:10]
    comm_approver = (commercial_approver or "").strip()
    if not completion_ref:
        frappe.throw(_("Employer completion or DLP certificate reference is required."))
    if not bank_ref:
        frappe.throw(_("Bank LG reduction or return advice reference is required."))
    if not ev_ref:
        frappe.throw(_("Supporting retirement evidence reference is required."))
    if not retire_date:
        frappe.throw(_("Retirement date is required."))
    if comm_approver and comm_approver == user:
        frappe.throw(
            _("Segregation of Duties violation: Finance and Commercial approvers must differ."),
            frappe.PermissionError,
        )

    cleaned_names = sorted(
        {str(name or "").strip() for name in (release_names or ()) if str(name or "").strip()}
    )
    if not cleaned_names:
        frappe.throw(_("At least one settled held-fund release is required to retire LG cover."))

    # Canonical global lock order: facility -> guarantee -> pools -> releases.
    _facility, guarantee = _lock_facility_and_guarantee(guarantee_name)
    _enforce_scope(guarantee.project, guarantee.boq_header)
    if (guarantee.lg_type or "") != bg.LG_RETENTION:
        frappe.throw(_("Only Retention bank guarantees hold reservable retention cover."))

    pool_names: set[str] = set()
    for rel_name in cleaned_names:
        pool_name = frappe.db.get_value(hf_service.RELEASE_DOCTYPE, rel_name, "pool")
        if not pool_name:
            frappe.throw(_("Held-fund release {0} does not exist.").format(rel_name))
        pool_names.add(str(pool_name))
    for pool_name in sorted(pool_names):
        _lock_row(hf_service.POOL_DOCTYPE, pool_name)

    releases = []
    total_retire = ZERO
    for rel_name in cleaned_names:
        _lock_row(hf_service.RELEASE_DOCTYPE, rel_name)
        rel = frappe.get_doc(hf_service.RELEASE_DOCTYPE, rel_name, for_update=True)
        if (rel.retention_guarantee or "") != guarantee.name:
            frappe.throw(
                _("Held-fund release {0} is not backed by guarantee {1}.").format(rel.name, guarantee.name),
                frappe.ValidationError,
            )
        if (rel.status or "") != hf.STATUS_SETTLED or (rel.settlement_state or "") != hf.SETTLEMENT_SETTLED:
            frappe.throw(
                _(
                    "Held-fund release {0} must be settled before its retention LG cover can be retired."
                ).format(rel.name),
                frappe.ValidationError,
            )
        if not int(rel.get("lg_cover_reserved") or 0):
            frappe.throw(
                _("Held-fund release {0} has no reserved retention LG cover.").format(rel.name),
                frappe.ValidationError,
            )
        if int(rel.get("lg_cover_retired") or 0):
            frappe.throw(
                _("Retention LG cover for release {0} has already been retired.").format(rel.name),
                frappe.ValidationError,
            )
        if (rel.get("prepared_by") or "") == user:
            frappe.throw(
                _("Segregation of Duties violation: the release preparer cannot retire its LG cover."),
                frappe.PermissionError,
            )
        rel_amount = to_decimal(rel.get("lg_cover_reserved_amount"))
        if rel_amount <= ZERO:
            frappe.throw(
                _("Held-fund release {0} has no reserved retention LG cover.").format(rel.name),
                frappe.ValidationError,
            )
        total_retire += rel_amount
        releases.append((rel, rel_amount))

    reserved_before = to_decimal(guarantee.reserved_cover_amount)
    if total_retire > reserved_before + _tolerance(2):
        frappe.throw(_("The cover release exceeds the reserved amount."), frappe.ValidationError)

    retired_on = str(now_datetime())
    reserved_after = max(ZERO, reserved_before - total_retire)
    retirement_payload = {
        "guarantee": guarantee.name,
        "releases": [{"name": rel.name, "amount": dec_str(amt)} for rel, amt in releases],
        "retired_amount": dec_str(total_retire),
        "employer_completion_reference": completion_ref,
        "bank_advice_reference": bank_ref,
        "evidence_reference": ev_ref,
        "retirement_date": retire_date,
        "commercial_approver": comm_approver,
        "retired_by": user,
        "reason": (reason or "").strip(),
    }
    retirement_hash = hashlib.sha256(
        json.dumps(retirement_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    for rel, rel_amount in releases:
        with hf_service._release_guard(rel.name):
            rel.lg_cover_retired = 1
            rel.lg_cover_retired_amount = dec_str(rel_amount)
            rel.lg_cover_retired_on = retired_on
            rel.lg_cover_retired_by = user
            rel.lg_cover_retirement_ref = completion_ref
            rel.lg_cover_retirement_bank_ref = bank_ref
            rel.lg_cover_retirement_hash = retirement_hash
            rel.save(ignore_permissions=True)

    with _guard(_GUARANTEE_GUARD, guarantee.name):
        guarantee.reserved_cover_amount = dec_str(reserved_after)
        guarantee.last_cover_released_on = retired_on
        guarantee.last_cover_release = ",".join(rel.name for rel, _amt in releases)
        guarantee.save(ignore_permissions=True)

    return {
        "guarantee": guarantee.name,
        "retired_releases": [rel.name for rel, _amt in releases],
        "retired_amount": dec_str(total_retire),
        "reserved_cover_before": dec_str(reserved_before),
        "reserved_cover_after": dec_str(reserved_after),
        "retirement_hash": retirement_hash,
        "employer_completion_reference": completion_ref,
        "bank_advice_reference": bank_ref,
        "evidence_reference": ev_ref,
        "retirement_date": retire_date,
        "retired_by": user,
    }


# ---------------------------------------------------------------------------
# Reversal and Journal Entry guards
# ---------------------------------------------------------------------------


def reverse_guarantee_event(event_name: str, *, reason: str = ""):
    user = _current_user()
    _require_finance(user, "reverse a bank guarantee event")
    seed = frappe.get_doc(EVENT_DOCTYPE, event_name)
    facility, guarantee = _lock_facility_and_guarantee(seed.guarantee)
    request = None
    if seed.reduction_request:
        # Global lock order: facility -> guarantee -> request -> event.
        _lock_row(REQUEST_DOCTYPE, seed.reduction_request)
        request = frappe.get_doc(REQUEST_DOCTYPE, seed.reduction_request, for_update=True)
        if (request.guarantee or "") != guarantee.name:
            frappe.throw(
                _("The linked reduction request changed concurrently. Retry the operation."),
                frappe.ValidationError,
            )
    _lock_row(EVENT_DOCTYPE, event_name)
    event = frappe.get_doc(EVENT_DOCTYPE, event_name, for_update=True)
    if (event.reduction_request or "") != (seed.reduction_request or ""):
        frappe.throw(
            _("The guarantee event changed concurrently. Retry the operation."),
            frappe.ValidationError,
        )
    if event.status == "Reversed":
        if request is not None:
            _sync_reduction_request_locked(request, guarantee)
        return event
    if event.status != "Posted":
        frappe.throw(_("Only a posted event can be reversed."))
    if (guarantee.last_event_hash or "") != (event.event_hash or ""):
        frappe.throw(
            _("Only the latest posted event can be reversed; reverse later events first."),
            frappe.ValidationError,
        )
    if not (reason or "").strip():
        frappe.throw(_("A reversal reason is required."))
    reserved = to_decimal(guarantee.reserved_cover_amount)
    if event.event_type == bg.EVENT_ISSUANCE and reserved > _tolerance(2):
        frappe.throw(
            _(
                "Cannot reverse the issuance while {0} of reserved retention-LG cover remains. "
                "Cancel or reassign the linked release first."
            ).format(dec_str(reserved)),
            frappe.ValidationError,
        )
    if event.journal_entry:
        je = frappe.get_doc(JOURNAL_ENTRY, event.journal_entry, for_update=True)
        if cint(je.docstatus) == 1:
            with _guard(_EVENT_JE_GUARD, event.name):
                je.cancel()
        elif cint(je.docstatus) != 2:
            frappe.throw(_("The event voucher is not submitted."))
    with _guard(_EVENT_GUARD, event.name):
        event.status = "Reversed"
        event.reversed_by = user
        event.reversed_on = str(now_datetime())
        event.reversal_reason = reason
        event.save(ignore_permissions=True)
    restored_face = to_decimal(event.face_before)
    if restored_face > to_decimal(guarantee.current_active_face_value):
        converted = bg.convert_to_facility_currency(
            amount=restored_face,
            exchange_rate=guarantee.exchange_rate,
            precision=2,
        )
        other_exposure = bg.facility_exposure_from_guarantees(
            [
                {
                    "status": row.status,
                    "currency": row.currency,
                    "exchange_rate": row.exchange_rate,
                    "current_active_face_value": dec_str(to_decimal(row.current_active_face_value)),
                }
                for row in _guarantee_rows_for_facility(facility.name, lock=True)
                if row.name != guarantee.name
            ],
            facility_currency=facility.currency,
        )["utilized_exposure"]
        try:
            bg.ensure_facility_capacity(
                facility_limit=dec_str(to_decimal(facility.total_lg_facility_limit)),
                utilized_exposure=other_exposure,
                requested_exposure=converted,
                precision=2,
            )
        except bg.BankGuaranteeError as exc:
            frappe.throw(_(exc.message), frappe.ValidationError)
    with _guard(_GUARANTEE_GUARD, guarantee.name):
        guarantee.current_active_face_value = dec_str(restored_face)
        guarantee.current_cash_margin_held = dec_str(to_decimal(event.margin_before))
        guarantee.called_amount = dec_str(to_decimal(event.called_total_before))
        guarantee.called_shortfall_amount = dec_str(
            max(
                ZERO,
                to_decimal(guarantee.called_shortfall_amount) - to_decimal(event.called_shortfall_amount),
            )
        )
        guarantee.margin_refunded = dec_str(to_decimal(event.margin_refunded_before))
        guarantee.margin_applied_on_call = dec_str(
            max(
                ZERO,
                to_decimal(guarantee.margin_applied_on_call) - to_decimal(event.called_margin_applied),
            )
        )
        guarantee.cumulative_commissions_charged = dec_str(to_decimal(event.commissions_before))
        if event.expiry_before:
            guarantee.expiry_date = str(event.expiry_before)[:10]
        guarantee.status = event.status_before
        guarantee.last_event_hash = event.prior_event_hash
        guarantee.last_event_on = str(now_datetime())
        guarantee.save(ignore_permissions=True)
    if request is not None:
        _sync_reduction_request_locked(request, guarantee)
    recompute_facility_exposure(facility.name, lock=True)
    return event


def validate_event_journal_entry(doc, method=None):
    event_name = _find_event_token(doc)
    if not event_name:
        return
    user = _current_user()
    _require_finance(user, "post a guarantee event Journal Entry")
    if not is_event_journal_guard(event_name):
        frappe.throw(
            _("Guarantee event vouchers must be posted through the governed treasury service."),
            frappe.PermissionError,
        )
    if not frappe.db.exists(EVENT_DOCTYPE, event_name):
        frappe.throw(_("Guarantee event '{0}' does not exist.").format(event_name))
    event = frappe.get_doc(EVENT_DOCTYPE, event_name)
    if (doc.get("company") or "") != event.company:
        frappe.throw(_("The event voucher company does not match the guarantee."))
    if str(doc.get("posting_date"))[:10] != str(event.posting_date)[:10]:
        frappe.throw(_("The event voucher posting date does not match the event."))
    if (doc.get("cheque_no") or "") != event.name:
        frappe.throw(_("The event voucher reference does not match the event."))
    guarantee = frappe.get_doc(GUARANTEE_DOCTYPE, event.guarantee)
    effect = {
        "margin_delta": to_decimal(event.margin_delta),
        "called_amount": to_decimal(event.called_amount),
        "margin_applied_on_call": to_decimal(event.called_margin_applied),
        "shortfall_amount": to_decimal(event.called_shortfall_amount),
    }
    rows = _event_cash_rows(guarantee, event.event_type, effect, to_decimal(event.commission_amount))
    token_rows = [
        row for row in doc.get("accounts") or () if EVENT_TOKEN in str(row.get("user_remark") or "")
    ]
    if len(token_rows) != len(rows):
        frappe.throw(_("Unexpected account row in a guarantee event Journal Entry."))
    for expected, row in zip(rows, token_rows, strict=True):
        if (row.get("account") or "") != expected["account"]:
            frappe.throw(_("Guarantee event voucher account does not match."))
        debit = to_decimal(row.get("debit_in_account_currency"))
        credit = to_decimal(row.get("credit_in_account_currency"))
        actual = debit if expected["side"] == "debit" else credit
        if abs(actual - expected["amount"]) > _tolerance(2):
            frappe.throw(_("Guarantee event voucher amount does not match."))
        if (row.get("project") or "") != guarantee.project:
            frappe.throw(_("Guarantee event voucher project does not match."))


def before_cancel_event_journal_entry(doc, method=None):
    event_name = _find_event_token(doc)
    if not event_name:
        return
    user = _current_user()
    _require_finance(user, "cancel a guarantee event Journal Entry")
    event = frappe.get_doc(EVENT_DOCTYPE, event_name)
    if event.status != "Posted" or (event.journal_entry or "") != (doc.get("name") or ""):
        frappe.throw(_("The Journal Entry does not match a posted guarantee event."))
    guarantee = frappe.get_doc(GUARANTEE_DOCTYPE, event.guarantee)
    if (guarantee.last_event_hash or "") != (event.event_hash or ""):
        frappe.throw(_("Only the latest guarantee event can be reversed."), frappe.ValidationError)


def before_update_after_submit_event_journal_entry(doc, method=None):
    if _find_event_token(doc):
        frappe.throw(
            _("A posted guarantee event Journal Entry cannot be edited; reverse it and post a new event."),
            frappe.PermissionError,
        )


def on_cancel_event_journal_entry(doc, method=None):
    event_name = _find_event_token(doc)
    if not event_name:
        return
    if is_event_journal_guard(event_name):
        # The governed reversal is already cancelling this voucher and will update the
        # event and guarantee once, in the same transaction.
        return
    event = frappe.get_doc(EVENT_DOCTYPE, event_name)
    if event.status == "Posted" and (event.journal_entry or "") == (doc.get("name") or ""):
        # Native cancellation of the exact latest event restores the guarantee atomically.
        reverse_guarantee_event(event.name, reason="Native Journal Entry cancellation")


def validate_native_bank_guarantee(doc, method=None):
    """Protect the linked native instrument facts once a construction guarantee is live."""
    link = frappe.db.get_value(GUARANTEE_DOCTYPE, {"bank_guarantee": doc.name}, "name")
    if not link:
        return
    guarantee = frappe.get_doc(GUARANTEE_DOCTYPE, link)
    if guarantee.status == bg.GUARANTEE_DRAFT:
        return
    previous = doc.get_doc_before_save() if hasattr(doc, "get_doc_before_save") else None
    if previous is None:
        return
    for field in ("amount", "start_date", "end_date", "customer", "bank", "bg_type"):
        if (previous.get(field) or "") != (doc.get(field) or ""):
            frappe.throw(
                _("The linked native Bank Guarantee facts are immutable after issuance."),
                frappe.PermissionError,
            )


def before_cancel_native_bank_guarantee(doc, method=None):
    link = frappe.db.get_value(GUARANTEE_DOCTYPE, {"bank_guarantee": doc.name}, "name")
    if not link:
        return
    guarantee = frappe.get_doc(GUARANTEE_DOCTYPE, link)
    if guarantee.status not in (bg.GUARANTEE_DRAFT, bg.GUARANTEE_CANCELLED):
        frappe.throw(
            _("Cancel the construction guarantee events before cancelling the native instrument."),
            frappe.ValidationError,
        )


# ---------------------------------------------------------------------------
# D-06 disclosure and expiry reminders
# ---------------------------------------------------------------------------


def get_guarantee_exposure_disclosure(company: str | None = None, project: str | None = None):
    user = _current_user()
    _require_role(
        user,
        FINANCE_VERIFIER_ROLES | TREASURY_ROLES | COMMERCIAL_APPROVER_ROLES,
        "read guarantee exposure",
    )
    filters = {}
    if company:
        filters["company"] = company
    if project:
        _enforce_scope(project, None)
        filters["project"] = project
    rows = frappe.get_all(
        GUARANTEE_DOCTYPE,
        filters=filters,
        fields=[
            "name",
            "company",
            "project",
            "currency",
            "lg_type",
            "status",
            "current_active_face_value",
            "current_cash_margin_held",
            "called_amount",
            "called_shortfall_amount",
            "margin_classification",
        ],
        order_by="company asc, project asc, name asc",
        ignore_permissions=True,
    )
    for row in rows or ():
        if not project:
            doc = frappe.get_doc(GUARANTEE_DOCTYPE, row["name"])
            _enforce_scope(doc.project, doc.boq_header)
    facility_rows = frappe.get_all(
        FACILITY_DOCTYPE,
        filters={"company": company} if company else {},
        fields=[
            "name",
            "company",
            "issuing_bank",
            "currency",
            "total_lg_facility_limit",
            "utilized_lg_exposure",
            "available_lg_capacity",
            "status",
        ],
        order_by="name asc",
        ignore_permissions=True,
    )
    for row in rows or ():
        for fieldname in (
            "current_active_face_value",
            "current_cash_margin_held",
            "called_amount",
            "called_shortfall_amount",
        ):
            row[fieldname] = dec_str(to_decimal(row.get(fieldname)))
    for row in facility_rows or ():
        for fieldname in ("total_lg_facility_limit", "utilized_lg_exposure", "available_lg_capacity"):
            row[fieldname] = dec_str(to_decimal(row.get(fieldname)))
    disclosure = bg.exposure_disclosure(rows, facility_rows=facility_rows)
    return {
        key: (
            {inner: dec_str(value) for inner, value in data.items()}
            if isinstance(data, dict)
            else (dec_str(data) if isinstance(data, Decimal) else data)
        )
        for key, data in disclosure.items()
    }


def get_expiring_guarantees(*, days_before: int | None = None):
    """Return live guarantees needing a Treasury renewal reminder."""
    user = _current_user()
    _require_role(user, FINANCE_VERIFIER_ROLES | TREASURY_ROLES, "read guarantee expiry reminders")
    today = getdate(nowdate())
    rows = frappe.get_all(
        GUARANTEE_DOCTYPE,
        filters={"status": ["in", tuple(bg.LIVE_GUARANTEE_STATUSES)]},
        fields=[
            "name",
            "company",
            "project",
            "customer",
            "currency",
            "lg_type",
            "expiry_date",
            "alert_days_before_expiry",
            "current_active_face_value",
            "expiry_notice_state",
        ],
        order_by="expiry_date asc",
        ignore_permissions=True,
    )
    reminders = []
    for row in rows or ():
        doc = frappe.get_doc(GUARANTEE_DOCTYPE, row["name"])
        _enforce_scope(doc.project, doc.boq_header)
        threshold = cint(
            days_before if days_before is not None else (row.get("alert_days_before_expiry") or 30)
        )
        if not row.get("expiry_date"):
            continue
        remaining = (getdate(row["expiry_date"]) - today).days
        if remaining <= threshold:
            reminders.append({**row, "days_remaining": remaining})
    return reminders


def daily_expiry_reminders():
    """Create Desk notification-log reminders before a guarantee's contractual expiry.

    Expiry is only a reminder: it never changes face, margin or facility exposure.  The
    scheduler is registered in ``hooks.py``; a live run still requires the authorized site
    migration and scheduler activation.
    """
    today = getdate(nowdate())
    rows = frappe.get_all(
        GUARANTEE_DOCTYPE,
        filters={"status": ["in", tuple(bg.LIVE_GUARANTEE_STATUSES)]},
        fields=[
            "name",
            "company",
            "project",
            "customer",
            "currency",
            "lg_type",
            "expiry_date",
            "alert_days_before_expiry",
            "current_active_face_value",
            "last_expiry_alert_on",
        ],
        order_by="expiry_date asc",
        ignore_permissions=True,
    )
    recipients = set()
    for role in ("Accounts Manager", "Accountant", "Project Manager", "Contracts Manager"):
        for user in (
            frappe.get_all(
                "Has Role",
                filters={"role": role, "parenttype": "User"},
                pluck="parent",
                ignore_permissions=True,
            )
            or ()
        ):
            if frappe.db.get_value("User", user, "enabled"):
                recipients.add(user)
    reminders = 0
    for row in rows or ():
        if not row.get("expiry_date"):
            continue
        remaining = (getdate(row["expiry_date"]) - today).days
        threshold = cint(row.get("alert_days_before_expiry") or 30)
        if remaining > threshold:
            continue
        if row.get("last_expiry_alert_on") and str(row["last_expiry_alert_on"])[:10] == str(today):
            continue
        guarantee = frappe.get_doc(GUARANTEE_DOCTYPE, row["name"])
        message = _(
            "Bank guarantee {0} ({1}, {2}) expires on {3}; {4} day(s) remain. Record the bank-confirmed renewal or return; expiry alone does not release cover."
        ).format(
            guarantee.name,
            guarantee.lg_type,
            guarantee.customer,
            guarantee.expiry_date,
            remaining,
        )
        for user in sorted(recipients):
            frappe.get_doc(
                {
                    "doctype": "Notification Log",
                    "subject": _("Bank guarantee expiry reminder"),
                    "email_content": message,
                    "for_user": user,
                    "type": "Alert",
                    "document_type": GUARANTEE_DOCTYPE,
                    "document_name": guarantee.name,
                }
            ).insert(ignore_permissions=True)
        with _guard(_GUARANTEE_GUARD, guarantee.name):
            guarantee.last_expiry_alert_on = str(now_datetime())
            guarantee.expiry_notice_state = "Reminder Sent"
            guarantee.save(ignore_permissions=True)
        reminders += 1
    return reminders
