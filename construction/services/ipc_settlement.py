"""Slice 3A invoice-backed IPC settlement gate (plan §7.2 / FD-11 F-03).

Preserves ordinary ERPNext payment, journal and reconciliation flows: the guard activates only
when the voucher references a submitted Sales Invoice carrying exactly one IPC summary row.

Design notes
------------
* Certificate integrity is split into a common approved-integrity check (shared with invoicing)
  and invoicing-only lifecycle-state checks.  A normally submitted invoice has already moved the
  certificate to ``Invoiced`` and must still be settleable.
* Settlement reads the native link in three places (Sales Invoice lock, certificate backlink and
  the frozen summary row) and fails closed for any flagged IPC invoice with a missing or
  inconsistent link.
* Deduction attribution is per invoice, never per voucher.  Mixed ordinary/IPC payments require
  explicit ``IPC-INVOICE::<invoice>::IPC-COMPONENT::<component>`` detail; ambiguous vouchers are
  refused instead of consuming the whole voucher's cash and deductions.
* The lifecycle is explicit: ``validate``/``before_submit`` for new receipts, and
  ``before_update_after_submit`` for a genuinely posted voucher mutation (native Payment
  Reconciliation and the invoice's native advance application).  Frappe sets
  ``docstatus = 1`` before ``validate`` during submit, so docstatus alone never selects the
  posted-update path.
* Committed amounts come from ``Payment Ledger Entry`` (receivable allocations).  The exact
  invoice allocation is the PLE ``against_voucher_type``/``against_voucher_no`` plus its
  ``voucher_detail_no`` reference row.  ``Advance Payment Ledger Entry`` is the native source of
  ``advance_paid`` but its ``against_voucher_type``/``against_voucher_no`` point at the advance
  source (normally a Sales Order), never the invoice, and it has no detail/posting-date column.
  An APLE row is only created when the GL carries ``advance_voucher_no``; a plain unallocated
  receipt therefore has none.  Classification therefore combines the PLE allocation, the
  voucher reference/account row, the invoice's native ``advances`` rows and, only where native
  rows cannot distinguish cash from advance, persistent invoice-scoped evidence.
* A possibly stale invoice header is consulted only when no ledger row of any kind exists
  (pre-ledger data).
* Native allocation dates follow ``Payment Entry Reference.reconcile_effect_on`` and ERPNext's
  ``get_reconciliation_effect_date`` company setting instead of assuming the invoice date.
* Locked validations use ``FOR UPDATE`` current reads after taking locks in one order
  (invoice, certificate, voucher); a catchable lock failure rolls back and refuses a partial
  commit.
"""

from __future__ import annotations

import hashlib
import json
from contextvars import ContextVar
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import cint, getdate, nowdate

from construction.services.ipc_engine import (
    D03_CARRY_COMPONENT,
    FINANCIAL_COMPONENT_DIRECTIONS,
    INVOICE_BASE_ADDITION_COMPONENTS,
    ZERO,
    dec_str,
    invoice_base_tax_adjustment_amount,
    to_decimal,
)
from construction.services.ipc_invoice_bridge import (
    SOURCE_CONTRACT_CERTIFICATE,
    SOURCE_IPC_CALCULATION,
    _enforce_target_approved_integrity,
    _is_ipc_invoice_doc,
    _load_target_and_profile,
    _make_lock_key,
    _resolve_target_from_summary_row,
)
from construction.services.ipc_service import (
    FINANCE_VERIFIER_ROLES,
    _enforce_authenticated_active_user,
    _has_explicit_role,
    assert_ipc_finance_verified,
)

ADVANCE_COMPONENT = "Advance Recovery"
COMPONENT_TOKEN = "IPC-COMPONENT::"
INVOICE_TOKEN = "IPC-INVOICE::"
RULE_TOKEN = "IPC-RULE::"
_RULE_TOKEN_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_./")
UNMAPPED_COMPONENT = "__UNMAPPED__"
ACCOUNT_PROFILE_DOCTYPE = "IPC Financial Account Profile"
EVIDENCE_DOCTYPE = "IPC Advance Settlement Evidence"
LINKED_INVOICE_STATES = frozenset({"Draft Invoice Linked", "Invoiced"})

BASIS_ORDER_ADVANCE = "Order Advance"
BASIS_SEPARATE_PARTY = "Separate Party Advance"
BASIS_UNALLOCATED = "Unallocated Advance"
BASIS_CASH = "Cash"
ADVANCE_CLASSIFICATIONS = frozenset({BASIS_ORDER_ADVANCE, BASIS_SEPARATE_PARTY, BASIS_UNALLOCATED})
EVIDENCE_ACTIVE = "Active"
EVIDENCE_REVERSED = "Reversed"
EVIDENCE_SUPERSEDED = "Superseded"
ADVANCE_SOURCE_DOCTYPES = frozenset({"Sales Order", "Purchase Order", "Employee Advance"})
_EVIDENCE_FIELDS = (
    "name",
    "invoice",
    "company",
    "classification",
    "status",
    "voucher_type",
    "voucher_no",
    "voucher_detail_no",
    "allocation_key",
    "source_voucher_type",
    "source_voucher_no",
    "amount",
    "effective_date",
    "reversed_on",
    "reason",
)


def _tolerance(precision: int = 2) -> Decimal:
    return Decimal(1).scaleb(-int(precision)) / Decimal(2)


def _normalize_component(value: str | None) -> str:
    return (value or "").strip()


# ---------------------------------------------------------------------------
# Lifecycle dispatch and current (locking) reads
# ---------------------------------------------------------------------------

# Frappe's ``Document._submit`` assigns ``docstatus = 1`` *before* running ``validate``
# and ``before_submit``.  A document status therefore says nothing about whether this
# invocation is a new receipt or a mutation of an already posted voucher.  The explicit
# action plus the persisted pre-save row (``_doc_before_save``) is authoritative.
_NEW_VOUCHER_ACTIONS = frozenset({"", "insert", "save", "submit"})
_POSTED_VOUCHER_UPDATE_ACTIONS = frozenset({"update_after_submit", "cancel", "discard"})


def _doc_action(doc) -> str:
    action = getattr(doc, "_action", None)
    if action in (None, "") and hasattr(doc, "get"):
        action = doc.get("_action")
    return str(action or "").strip().lower()


def _previous_docstatus(doc) -> int | None:
    """Return the persisted pre-save docstatus, or ``None`` when no prior row exists."""
    previous = None
    getter = getattr(doc, "get_doc_before_save", None)
    if callable(getter):
        try:
            previous = getter()
        except Exception:
            previous = None
    if previous is None:
        previous = getattr(doc, "_doc_before_save", None)
    if previous is None:
        return None
    return cint(previous.get("docstatus")) if hasattr(previous, "get") else cint(previous)


def _is_posted_voucher_update(doc) -> bool:
    """True only for an update of an already-submitted voucher (not a submit-in-progress)."""
    action = _doc_action(doc)
    if action in _POSTED_VOUCHER_UPDATE_ACTIONS:
        return True
    previous = _previous_docstatus(doc)
    # The persisted row is authoritative even if a caller passed an unexpected action: a
    # submit-in-progress has docstatus 1 but its persisted row was a draft (or absent).
    if previous == 1 and cint(doc.get("docstatus")) == 1:
        return True
    if action in _NEW_VOUCHER_ACTIONS:
        return False
    return False


_LOCK_ERRORS = tuple(
    error
    for error in (
        getattr(frappe, "QueryTimeoutError", None),
        getattr(frappe, "QueryDeadlockError", None),
    )
    if error is not None
)


def _refuse_after_lock_failure(exc):
    """Roll back and register a commit refusal that survives a caller swallowing the error."""
    database = frappe.db

    def refuse_partial_commit():
        # CallbackManager removes a callback before running it; register again so the
        # refusal survives repeated (buggy) attempts to commit this transaction.
        database.before_commit.add(refuse_partial_commit)
        frappe.throw(
            _("IPC settlement changed concurrently. Roll back and retry the whole voucher."),
            frappe.QueryTimeoutError,
        )

    before_commit = getattr(database, "before_commit", None)
    if before_commit is not None and hasattr(before_commit, "add"):
        before_commit.add(refuse_partial_commit)
    rollback = getattr(database, "rollback", None)
    if callable(rollback):
        try:
            rollback()
        except Exception:
            pass
    raise frappe.QueryTimeoutError(
        _("IPC settlement is locked by another transaction; roll back and retry the voucher.")
    ) from exc


def _current_sql(query: str, values, *, as_dict: bool = True):
    """Current locking read; a lock failure refuses commit even if a caller catches it.

    MariaDB keeps a REPEATABLE READ snapshot for ordinary selects, so a ``FOR UPDATE``
    read is required to observe rows committed after this transaction's first read.
    """
    try:
        return frappe.db.sql(query, values, as_dict=as_dict)
    except _LOCK_ERRORS as exc:
        _refuse_after_lock_failure(exc)


def _current_get_value(doctype: str, name: str, fields, *, as_dict: bool = True):
    """Locking ``get_value`` with the same rollback/refusal semantics as ``_current_sql``."""
    try:
        return frappe.db.get_value(doctype, name, fields, as_dict=as_dict, for_update=True)
    except _LOCK_ERRORS as exc:
        _refuse_after_lock_failure(exc)


class _Snapshot(dict):
    """Small document-shaped read model for a current row and its current child rows."""

    def __getattr__(self, key):
        if key.startswith("__") and key.endswith("__"):
            raise AttributeError(key)
        return self.get(key)

    def set(self, key, value):
        self[key] = value


_SALES_INVOICE_CURRENT_FIELDS = (
    "name",
    "docstatus",
    "company",
    "customer",
    "currency",
    "conversion_rate",
    "party_account_currency",
    "project",
    "grand_total",
    "base_grand_total",
    "outstanding_amount",
    "total_advance",
    "debit_to",
    "is_ipc_invoice",
    "active_ipc_lock",
    "posting_date",
)

_IPC_SUMMARY_FRESH_FIELDS = (
    "name",
    "idx",
    "source_certificate_type",
    "ipc_contract_certificate",
    "ipc_calculation",
    "ipc_number",
    "approved_net_payable",
    "gross_due_incl_vat",
    "approved_snapshot_sha256",
)

_SALES_INVOICE_ADVANCE_FRESH_FIELDS = (
    "name",
    "idx",
    "reference_type",
    "reference_name",
    "reference_row",
    "advance_amount",
    "allocated_amount",
)

_PE_REFERENCE_FRESH_FIELDS = (
    "name",
    "idx",
    "reference_doctype",
    "reference_name",
    "allocated_amount",
    "reconcile_effect_on",
    "advance_voucher_type",
    "advance_voucher_no",
)

_PE_DEDUCTION_FRESH_FIELDS = (
    "name",
    "idx",
    "account",
    "amount",
    "description",
    "cost_center",
    "is_exchange_gain_loss",
)

_PE_CURRENT_FIELDS = (
    "name",
    "docstatus",
    "posting_date",
    "company",
    "payment_type",
    "party_type",
    "party",
    "project",
    "paid_from",
    "paid_from_account_currency",
    "paid_to_account_currency",
    "paid_amount",
    "base_paid_amount",
    "total_allocated_amount",
    "base_total_allocated_amount",
    "unallocated_amount",
    "source_exchange_rate",
    "book_advance_payments_in_separate_party_account",
)

_JE_ACCOUNT_FRESH_FIELDS = (
    "name",
    "idx",
    "account",
    "account_currency",
    "reference_type",
    "reference_name",
    "debit",
    "credit",
    "debit_in_account_currency",
    "credit_in_account_currency",
    "user_remark",
    "cost_center",
    "project",
    "party",
    "is_advance",
    "advance_voucher_type",
    "advance_voucher_no",
)

_JE_CURRENT_FIELDS = (
    "name",
    "docstatus",
    "posting_date",
    "company",
    "total_debit",
)


def _row_dict(row) -> dict | None:
    """Return a plain dict for a child row that may be a Frappe document or a mapping.

    Evidence snapshots are JSON; a real child document (``Sales Invoice Advance``,
    ``Payment Entry Reference``) is not directly iterable, so ``dict(row)`` fails on the live
    document path even though the offline harness passes plain dicts.
    """
    if row is None:
        return None
    as_dict = getattr(row, "as_dict", None)
    if callable(as_dict):
        return as_dict()
    return dict(row)


def _fresh_children(table: str, parent: str, fields, *, current: bool) -> list[_Snapshot]:
    columns = ", ".join(f"`{field}`" for field in fields)
    suffix = " FOR UPDATE" if current else ""
    query = f"SELECT {columns} FROM `tab{table}` WHERE parent = %s ORDER BY idx{suffix}"
    rows = (
        _current_sql(query, (parent,), as_dict=True)
        if current
        else frappe.db.sql(query, (parent,), as_dict=True)
    )
    return [_Snapshot(row) for row in (rows or ())]


def _fresh_sales_invoice(invoice_name: str, *, current: bool = False) -> _Snapshot | None:
    if current:
        row = _current_get_value("Sales Invoice", invoice_name, list(_SALES_INVOICE_CURRENT_FIELDS))
    else:
        row = frappe.db.get_value(
            "Sales Invoice",
            invoice_name,
            list(_SALES_INVOICE_CURRENT_FIELDS),
            as_dict=True,
        )
    if not row:
        return None
    snapshot = _Snapshot(row)
    snapshot["name"] = snapshot.get("name") or invoice_name
    snapshot["ipc_summary"] = _fresh_children(
        "Sales Invoice IPC Summary", invoice_name, _IPC_SUMMARY_FRESH_FIELDS, current=current
    )
    snapshot["advances"] = _fresh_children(
        "Sales Invoice Advance", invoice_name, _SALES_INVOICE_ADVANCE_FRESH_FIELDS, current=current
    )
    return snapshot


def _fresh_voucher(voucher_type: str, name: str, *, current: bool = False) -> _Snapshot | None:
    if voucher_type == "Payment Entry":
        if current:
            row = _current_get_value("Payment Entry", name, list(_PE_CURRENT_FIELDS))
        else:
            row = frappe.db.get_value("Payment Entry", name, list(_PE_CURRENT_FIELDS), as_dict=True)
        if not row:
            return None
        snapshot = _Snapshot(row)
        snapshot["references"] = _fresh_children(
            "Payment Entry Reference", name, _PE_REFERENCE_FRESH_FIELDS, current=current
        )
        snapshot["deductions"] = _fresh_children(
            "Payment Entry Deduction", name, _PE_DEDUCTION_FRESH_FIELDS, current=current
        )
        return snapshot
    if voucher_type == "Journal Entry":
        if current:
            row = _current_get_value("Journal Entry", name, list(_JE_CURRENT_FIELDS))
        else:
            row = frappe.db.get_value("Journal Entry", name, list(_JE_CURRENT_FIELDS), as_dict=True)
        if not row:
            return None
        snapshot = _Snapshot(row)
        snapshot["accounts"] = _fresh_children(
            "Journal Entry Account", name, _JE_ACCOUNT_FRESH_FIELDS, current=current
        )
        return snapshot
    return None


def _strip_rule_token(raw: str | None) -> str:
    text = str(raw or "")
    upper = text.upper()
    index = upper.find(RULE_TOKEN)
    if index < 0:
        return text.strip()
    head = text[:index]
    if head.endswith("::"):
        head = head[:-2]
    return head.strip()


def _parse_rule_token(raw: str | None) -> str | None:
    """Parse the optional explicit ``IPC-RULE::<rule_code>`` booking detail."""
    text = str(raw or "")
    index = text.upper().find(RULE_TOKEN)
    if index < 0:
        return None
    token = []
    for char in text[index + len(RULE_TOKEN) :]:
        if char in _RULE_TOKEN_CHARS:
            token.append(char)
            continue
        break
    value = "".join(token).strip()
    return value or None


def _parse_allocation_token(raw: str | None) -> tuple[str | None, str | None]:
    """Parse optional ``<invoice>::IPC-COMPONENT::<component>[::IPC-RULE::<rule>]`` detail."""
    text = _strip_rule_token((raw or "").strip())
    if not text:
        return None, None
    upper = text.upper()
    invoice = None
    component = None
    if INVOICE_TOKEN in upper:
        tail = text[upper.index(INVOICE_TOKEN) + len(INVOICE_TOKEN) :]
        marker = "::" + COMPONENT_TOKEN
        if marker.upper() in tail.upper():
            invoice, component = tail.split(marker, 1)
        else:
            invoice = tail
    elif COMPONENT_TOKEN in upper:
        component = text[upper.index(COMPONENT_TOKEN) + len(COMPONENT_TOKEN) :]
    else:
        return None, None
    return ((invoice or "").strip() or None), (_normalize_component(component) or None)


def _load_ipc_invoice(invoice_name: str, *, current: bool = False):
    """Return ``(si, summary_row, source_type, target_name)`` for an IPC invoice, else None.

    A Sales Invoice that is explicitly flagged as an IPC invoice but whose summary/link cannot be
    resolved is a corruption and raises instead of silently falling back to the native path.

    ``current`` performs locking current reads (parent and IPC summary) so a caller that has
    already taken the settlement locks cannot validate against a stale REPEATABLE READ snapshot.
    """
    if not invoice_name or not frappe.db.exists("Sales Invoice", invoice_name):
        return None
    si = _fresh_sales_invoice(invoice_name, current=current)
    if si is None:
        return None
    if not _is_ipc_invoice_doc(si):
        return None
    summary_rows = list(si.get("ipc_summary") or ())
    if not summary_rows:
        frappe.throw(
            _("IPC Sales Invoice '{0}' is flagged as an IPC invoice but has no IPC Summary row.").format(
                invoice_name
            ),
            frappe.ValidationError,
        )
    if len(summary_rows) != 1:
        frappe.throw(
            _("IPC Sales Invoice '{0}' must reference exactly one certificate.").format(invoice_name),
            frappe.ValidationError,
        )
    source_type, target_name = _resolve_target_from_summary_row(summary_rows[0])
    return si, summary_rows[0], source_type, target_name


# ---------------------------------------------------------------------------
# Approved certificate / invoice link integrity
# ---------------------------------------------------------------------------


def _component_caps(cert_doc, precision: int) -> dict[str, Decimal]:
    """Settlement caps by component, including signed Addition buckets used as deductions.

    A negative ``Addition`` component (for example the approved IPC-002 utility backcharge in
    ``Other Deductions / Additions``) reduces the cash payable and is therefore recovered through
    the settlement voucher exactly like a positive Deduction component.  Positive addition buckets
    are already inside the invoiced gross/net and are not settlement deductions.

    Two versioned exceptions keep the invoice and settlement from double counting:

    * ``Stockpiled Materials (Net)`` and ``Materials Price Differences`` always form part of the
      pre-VAT invoice base, so a negative movement has already lowered the invoice and is never a
      settlement deduction.
    * A negative ``Tax Adjustment / Reference`` is a settlement adjustment only under the
      historical/manual interpretation.  When the certificate explicitly snapshots an applied
      D-03 carry, that typed amount is already in the invoice base and only any legacy remainder
      participates in settlement.
    """
    caps: dict[str, Decimal] = {}
    d03_amount = invoice_base_tax_adjustment_amount(cert_doc)
    for row in cert_doc.get("financial_summary") or ():
        component = _normalize_component(row.get("component_type"))
        if not component or component == ADVANCE_COMPONENT:
            continue
        direction = (row.get("direction") or "").strip() or FINANCIAL_COMPONENT_DIRECTIONS.get(component, "")
        amount = to_decimal(row.get("approved_amount"))
        if direction == "Deduction":
            if amount < ZERO:
                frappe.throw(
                    _("Approved deduction component '{0}' cannot be negative.").format(component),
                    frappe.ValidationError,
                )
            cap = amount
        elif direction == "Addition" and amount < ZERO:
            if component in INVOICE_BASE_ADDITION_COMPONENTS:
                continue
            if component == D03_CARRY_COMPONENT and d03_amount is not None:
                legacy_remainder = amount - d03_amount
                cap = -legacy_remainder if legacy_remainder < ZERO else ZERO
            else:
                cap = -amount
        else:
            continue
        if cap > ZERO:
            caps[component] = caps.get(component, ZERO) + cap
    return caps


def _advance_cap(cert_doc) -> Decimal:
    total = ZERO
    for row in cert_doc.get("financial_summary") or ():
        if _normalize_component(row.get("component_type")) == ADVANCE_COMPONENT:
            amount = to_decimal(row.get("approved_amount"))
            total += -amount if amount < ZERO else amount
    return total


def _precision(cert_doc, profile) -> int:
    return cint(cert_doc.get("rounding_precision_snapshot") or profile.get("rounding_precision") or 2)


def _evidence_table_available() -> bool:
    try:
        return bool(frappe.db.table_exists(EVIDENCE_DOCTYPE))
    except Exception:
        return False


def _amount_key(value) -> str:
    return dec_str(to_decimal(value))


def _evidence_rows_for_invoice(invoice_name: str, company: str | None = None) -> list[dict]:
    if not invoice_name or not _evidence_table_available():
        return []
    filters = {"invoice": invoice_name, "status": EVIDENCE_ACTIVE}
    if company:
        filters["company"] = company
    return list(
        frappe.get_all(
            EVIDENCE_DOCTYPE,
            filters=filters,
            fields=list(_EVIDENCE_FIELDS),
            order_by="creation asc, name asc",
            limit_page_length=10000,
        )
        or ()
    )


def _historical_evidence_rows_for_invoice(invoice_name: str, company: str | None = None) -> list[dict]:
    """Reversed advance evidence retained for a native unreconcile/re-apply cycle.

    Native ``Unreconcile Payment`` removes the invoice advance child row and re-points the
    posted allocation at the Payment Entry itself.  A later ``Payment Reconciliation``
    restores it without recreating the invoice advance row, so the current voucher rows can no
    longer prove the allocation was an advance.  The reversed evidence row is the retained
    history of that exact invoice/voucher allocation and is the only exact classifier until a
    replacement active row is written.
    """
    if not invoice_name or not _evidence_table_available():
        return []
    filters = {"invoice": invoice_name, "status": EVIDENCE_REVERSED}
    if company:
        filters["company"] = company
    return list(
        frappe.get_all(
            EVIDENCE_DOCTYPE,
            filters=filters,
            fields=list(_EVIDENCE_FIELDS),
            order_by="creation asc, name asc",
            limit_page_length=10000,
        )
        or ()
    )


def _advance_evidence_exists_for_voucher(
    voucher_type: str, voucher_no: str, *, include_reversed: bool = False
) -> bool:
    if not voucher_type or not voucher_no or not _evidence_table_available():
        return False
    statuses = [EVIDENCE_ACTIVE]
    if include_reversed:
        statuses.append(EVIDENCE_REVERSED)
    rows = frappe.get_all(
        EVIDENCE_DOCTYPE,
        filters={
            "voucher_type": voucher_type,
            "voucher_no": voucher_no,
            "status": ["in", statuses],
            "classification": ["in", sorted(ADVANCE_CLASSIFICATIONS)],
        },
        fields=["name"],
        limit_page_length=1,
    )
    return bool(rows)


def _evidence_row_sort_key(row):
    return (str(row.get("creation") or ""), str(row.get("name") or ""))


def _evidence_basis_key(row):
    return (
        str(row.get("classification") or "").strip(),
        str(row.get("source_voucher_type") or "").strip(),
        str(row.get("source_voucher_no") or "").strip(),
    )


def _evidence_index(rows) -> dict:
    by_detail: dict[tuple[str, str, str], dict | None] = {}
    by_amount: dict[tuple[str, str, str], list[dict]] = {}
    by_pair: dict[tuple[str, str], list[dict]] = {}
    for row in sorted(rows or (), key=_evidence_row_sort_key):
        voucher_type = (row.get("voucher_type") or "").strip()
        voucher_no = (row.get("voucher_no") or "").strip()
        if not voucher_type or not voucher_no:
            continue
        detail = (row.get("voucher_detail_no") or "").strip()
        if detail:
            detail_key = (voucher_type, voucher_no, detail)
            if detail_key in by_detail:
                # Duplicate exact detail rows are ambiguous; never let the last
                # unordered row silently win.
                by_detail[detail_key] = None
            else:
                by_detail[detail_key] = row
        by_amount.setdefault((voucher_type, voucher_no, _amount_key(row.get("amount"))), []).append(row)
        by_pair.setdefault((voucher_type, voucher_no), []).append(row)
    return {
        "by_detail": by_detail,
        "by_amount": by_amount,
        "by_pair": by_pair,
        "ambiguous_detail": {key for key, value in by_detail.items() if value is None},
    }


def _active_evidence_amounts(invoice: str, voucher_type: str, voucher_no: str) -> list[Decimal]:
    if not _evidence_table_available():
        return []
    rows = frappe.get_all(
        EVIDENCE_DOCTYPE,
        filters={
            "invoice": invoice,
            "voucher_type": voucher_type,
            "voucher_no": voucher_no,
            "status": EVIDENCE_ACTIVE,
        },
        fields=["amount", "creation", "name"],
        order_by="creation asc, name asc",
    )
    return [to_decimal(row.get("amount")) for row in (rows or ())]


def _select_evidence(
    index: dict,
    voucher_type: str,
    voucher_no: str,
    detail: str | None,
    amount,
    *,
    source_type: str | None = None,
    source_no: str | None = None,
    source_resolved: bool = False,
) -> dict | None:
    """Resolve the evidence row for one posted allocation.

    ``detail`` is the native Payment Ledger Entry ``voucher_detail_no``.  Settlement
    vouchers store that exact row name, so an exact detail match wins.  Payment
    Reconciliation stores the *source* reference row instead (native splits that row and
    creates an unpredictable invoice row name), so the caller can pass the resolved native
    source.  Matching the source first keeps two equal-amount allocations with different
    sources from borrowing each other's classification.
    """
    voucher_type = (voucher_type or "").strip()
    voucher_no = (voucher_no or "").strip()
    detail = (detail or "").strip()
    if detail:
        detail_key = (voucher_type, voucher_no, detail)
        if detail_key in index.get("ambiguous_detail", ()):
            return None
        exact = index["by_detail"].get(detail_key)
        if exact:
            return exact
    candidates = index["by_amount"].get((voucher_type, voucher_no, _amount_key(amount)), [])
    if source_resolved and candidates:
        resolved = [
            row
            for row in candidates
            if ((row.get("source_voucher_type") or "").strip(), (row.get("source_voucher_no") or "").strip())
            == ((source_type or "").strip(), (source_no or "").strip())
        ]
        if len(resolved) == 1:
            return resolved[0]
        if resolved and len({_evidence_basis_key(row) for row in resolved}) == 1:
            return resolved[0]
        if resolved:
            return None
    if len(candidates) == 1:
        return candidates[0]
    if candidates:
        if len({_evidence_basis_key(row) for row in candidates}) == 1:
            return candidates[0]
        return None
    pair_rows = index["by_pair"].get((voucher_type, voucher_no), [])
    if len(pair_rows) == 1 and _amount_key(pair_rows[0].get("amount")) == _amount_key(amount):
        return pair_rows[0]
    return None


def _evidence_advance_basis(evidence: dict | None):
    if not evidence:
        return None
    classification = (evidence.get("classification") or "").strip()
    if classification not in ADVANCE_CLASSIFICATIONS:
        return None
    return (
        classification,
        (evidence.get("source_voucher_type") or "").strip(),
        (evidence.get("source_voucher_no") or "").strip(),
        evidence,
    )


def _active_advance_ledger_rows(
    voucher_type: str, voucher_no: str, company: str, *, current: bool = False
) -> list[dict]:
    """Active APLE rows for one voucher.

    Installed ERPNext stores the advance source in ``against_voucher_type``/
    ``against_voucher_no`` (from ``GL Entry.advance_voucher_type``/``advance_voucher_no``),
    and has no ``posting_date`` or ``voucher_detail_no`` column.  Never query it by invoice.
    """
    suffix = " FOR UPDATE" if current else ""
    query = f"""
        SELECT aple.against_voucher_type AS against_voucher_type,
               aple.against_voucher_no AS against_voucher_no,
               aple.amount AS amount,
               aple.event AS event,
               aple.delinked AS delinked
        FROM `tabAdvance Payment Ledger Entry` aple
        WHERE aple.company = %s
          AND aple.voucher_type = %s
          AND aple.voucher_no = %s
          AND aple.delinked = 0
        ORDER BY aple.creation ASC, aple.name ASC{suffix}
    """
    values = (company, voucher_type, voucher_no)
    rows = (
        _current_sql(query, values, as_dict=True) if current else frappe.db.sql(query, values, as_dict=True)
    )
    return sorted(list(rows or ()), key=_evidence_row_sort_key)


def _assert_native_advance_ledger(
    *,
    voucher_type: str,
    voucher_no: str,
    company: str,
    source_type: str,
    source_no: str,
    amount,
    current: bool = False,
) -> None:
    """Require the active APLE row proving a source-backed advance allocation."""
    if not (source_type or source_no):
        return
    rows = _active_advance_ledger_rows(voucher_type, voucher_no, company, current=current)
    matching = [
        row
        for row in rows
        if (row.get("against_voucher_type") or "").strip() == source_type
        and (row.get("against_voucher_no") or "").strip() == source_no
    ]
    if not matching:
        frappe.throw(
            _(
                "Advance allocation by '{0}' '{1}' has no active native Advance Payment Ledger Entry for source '{2}' '{3}'."
            ).format(voucher_type, voucher_no, source_type, source_no),
            frappe.ValidationError,
        )
    posted = sum((abs(to_decimal(row.get("amount"))) for row in matching), ZERO)
    if posted + _tolerance(2) < abs(to_decimal(amount)):
        frappe.throw(
            _(
                "Advance allocation {0} for '{1}' '{2}' exceeds the active native advance source amount {3}."
            ).format(dec_str(to_decimal(amount)), voucher_type, voucher_no, dec_str(posted)),
            frappe.ValidationError,
        )


def _reference_for_detail(rows, detail: str | None, invoice_name: str | None = None):
    detail = (detail or "").strip()
    if detail:
        return next((row for row in (rows or ()) if (row.get("name") or "").strip() == detail), None)
    scoped = [
        row
        for row in (rows or ())
        if invoice_name is None or (row.get("reference_name") or "").strip() == invoice_name
    ]
    return scoped[0] if len(scoped) == 1 else None


def _native_source_for_detail(voucher_type: str, voucher, detail: str | None):
    """Resolve the exact advance source of a posted allocation row.

    ``detail`` is the native ``Payment Ledger Entry.voucher_detail_no``.  Returns
    ``(source_type, source_no, resolved)``.  ``resolved`` is False when the row cannot be
    found, so callers do not treat an unknown row as a known-empty source.
    """
    detail = (detail or "").strip()
    if not detail or voucher is None:
        return "", "", False
    if voucher_type == "Payment Entry":
        rows = voucher.get("references") or ()
    elif voucher_type == "Journal Entry":
        rows = voucher.get("accounts") or ()
    else:
        return "", "", False
    row = next((candidate for candidate in rows if (candidate.get("name") or "").strip() == detail), None)
    if row is None:
        return "", "", False
    return (
        (row.get("advance_voucher_type") or "").strip(),
        (row.get("advance_voucher_no") or "").strip(),
        True,
    )


def _invoice_native_advance_rows(si, voucher_type: str, voucher_no: str) -> list:
    return [
        row
        for row in (si.get("advances") or ())
        if (row.get("reference_type") or "").strip() == voucher_type
        and (row.get("reference_name") or "").strip() == voucher_no
        and to_decimal(row.get("allocated_amount")) > ZERO
    ]


def _classify_voucher_allocation(
    *,
    voucher_type: str,
    voucher,
    si,
    invoice_name: str,
    detail: str | None = None,
    amount=ZERO,
    verify_advance_ledger: bool = True,
    current: bool = False,
):
    """Classify a voucher allocation from native reference/account rows.

    Returns ``(classification, source_type, source_no, native_row)`` for an advance, or
    ``None`` for current cash.  ``Advance Payment Ledger Entry`` never links to the invoice;
    it only confirms the source named by the voucher reference (when one exists).
    """
    if voucher is None:
        return None
    company = (voucher.get("company") or "").strip()
    voucher_no = (voucher.get("name") or "").strip()
    if voucher_type == "Payment Entry":
        references = [
            row
            for row in (voucher.get("references") or ())
            if (row.get("reference_doctype") or "").strip() == "Sales Invoice"
            and (row.get("reference_name") or "").strip() == invoice_name
        ]
        reference = _reference_for_detail(references, detail, invoice_name)
        if reference is not None:
            source_type = (reference.get("advance_voucher_type") or "").strip()
            source_no = (reference.get("advance_voucher_no") or "").strip()
            if source_type or source_no:
                if verify_advance_ledger:
                    _assert_native_advance_ledger(
                        voucher_type=voucher_type,
                        voucher_no=voucher_no,
                        company=company,
                        source_type=source_type,
                        source_no=source_no,
                        amount=amount,
                        current=current,
                    )
                basis = (
                    BASIS_ORDER_ADVANCE if source_type in ADVANCE_SOURCE_DOCTYPES else BASIS_SEPARATE_PARTY
                )
                return basis, source_type, source_no, reference
            if cint(voucher.get("book_advance_payments_in_separate_party_account")):
                return BASIS_SEPARATE_PARTY, "", "", reference
        if reference is None and detail:
            # Before native reconciliation appends the invoice reference row, the grid's
            # ``reference_row`` identifies the exact Sales/Purchase Order source row.
            order_references = [
                row
                for row in (voucher.get("references") or ())
                if (row.get("reference_doctype") or "").strip() in ADVANCE_SOURCE_DOCTYPES
                or (row.get("advance_voucher_type") or "").strip()
            ]
            order_reference = _reference_for_detail(order_references, detail)
            if order_reference is not None:
                source_type = (order_reference.get("advance_voucher_type") or "").strip() or (
                    order_reference.get("reference_doctype") or ""
                ).strip()
                source_no = (order_reference.get("advance_voucher_no") or "").strip() or (
                    order_reference.get("reference_name") or ""
                ).strip()
                if source_type or source_no:
                    return BASIS_ORDER_ADVANCE, source_type, source_no, order_reference
        if _invoice_native_advance_rows(si, voucher_type, voucher_no):
            return BASIS_UNALLOCATED, "", "", reference
        return None
    if voucher_type == "Journal Entry":
        accounts = [
            row
            for row in (voucher.get("accounts") or ())
            if (row.get("reference_type") or "").strip() == "Sales Invoice"
            and (row.get("reference_name") or "").strip() == invoice_name
        ]
        account = _reference_for_detail(accounts, detail, invoice_name)
        if account is not None:
            source_type = (account.get("advance_voucher_type") or "").strip()
            source_no = (account.get("advance_voucher_no") or "").strip()
            if cint(account.get("is_advance")) or source_type or source_no:
                if verify_advance_ledger and (source_type or source_no):
                    _assert_native_advance_ledger(
                        voucher_type=voucher_type,
                        voucher_no=voucher_no,
                        company=company,
                        source_type=source_type,
                        source_no=source_no,
                        amount=amount,
                        current=current,
                    )
                if source_type:
                    basis = (
                        BASIS_ORDER_ADVANCE
                        if source_type in ADVANCE_SOURCE_DOCTYPES
                        else BASIS_SEPARATE_PARTY
                    )
                else:
                    basis = BASIS_UNALLOCATED
                return basis, source_type, source_no, account
        if _invoice_native_advance_rows(si, voucher_type, voucher_no):
            return BASIS_UNALLOCATED, "", "", account
    return None


def _classify_posted_allocation(
    *,
    si,
    voucher_type: str,
    voucher_no: str,
    detail: str | None,
    amount,
    company: str,
    current: bool,
    evidence_index: dict,
    voucher_cache: dict,
    historical_index: dict | None = None,
):
    key = (voucher_type, voucher_no)
    if key not in voucher_cache:
        voucher_cache[key] = _fresh_voucher(voucher_type, voucher_no, current=current)
    voucher = voucher_cache[key]
    source_type, source_no, source_resolved = _native_source_for_detail(voucher_type, voucher, detail)
    evidence = _select_evidence(
        evidence_index,
        voucher_type,
        voucher_no,
        detail,
        amount,
        source_type=source_type,
        source_no=source_no,
        source_resolved=source_resolved,
    )
    basis = _evidence_advance_basis(evidence)
    if not basis and historical_index:
        basis = _evidence_advance_basis(
            _select_evidence(
                historical_index,
                voucher_type,
                voucher_no,
                detail,
                amount,
                source_type=source_type,
                source_no=source_no,
                source_resolved=source_resolved,
            )
        )
    if basis:
        _classification, source_type, source_no, _native = basis
        if source_type or source_no:
            _assert_native_advance_ledger(
                voucher_type=voucher_type,
                voucher_no=voucher_no,
                company=company,
                source_type=source_type,
                source_no=source_no,
                amount=amount,
                current=current,
            )
        return basis
    return _classify_voucher_allocation(
        voucher_type=voucher_type,
        voucher=voucher,
        si=si,
        invoice_name=si.get("name"),
        detail=detail,
        amount=amount,
        verify_advance_ledger=True,
        current=current,
    )


def _active_allocation_pairs(allocated: dict[tuple[str, str], Decimal]) -> set[tuple[str, str]]:
    """Pairs whose native posted allocation still exists.

    ERPNext posts a customer receipt against a Sales Invoice as a *negative* Payment
    Ledger amount, so filtering on ``amount > 0`` rejected every native receipt.  A fully
    reversed or unreconciled pair nets to zero and is inactive; either sign is otherwise
    live.
    """
    return {pair for pair, amount in allocated.items() if abs(amount) > ZERO}


def _posted_invoice_state(
    invoice_name: str,
    company: str,
    *,
    current: bool = False,
    exclude_pairs: set[tuple[str, str]] | None = None,
    si=None,
) -> dict:
    """Read the committed native allocation state of one invoice.

    ``Payment Ledger Entry`` is the posted receivable allocation and its ``voucher_detail_no``
    identifies the exact voucher reference/account row.  ``Advance Payment Ledger Entry`` is
    read only by voucher and only to confirm the advance source; it never links to the invoice
    and has no detail/effective-date column.  Header/child fallbacks are retained only for rows
    without any posted ledger (legacy fixtures and pre-ledger data).
    """
    excluded = set(exclude_pairs or ())
    suffix = " FOR UPDATE" if current else ""
    query = f"""
        SELECT ple.voucher_type AS voucher_type,
               ple.voucher_no AS voucher_no,
               ple.voucher_detail_no AS voucher_detail_no,
               ple.posting_date AS posting_date,
               ple.amount_in_account_currency AS amount_in_account_currency,
               ple.amount AS amount,
               ple.delinked AS delinked
        FROM `tabPayment Ledger Entry` ple
        WHERE ple.company = %s
          AND ple.against_voucher_type = 'Sales Invoice'
          AND ple.against_voucher_no = %s
          AND ple.voucher_type IN ('Payment Entry', 'Journal Entry'){suffix}
    """
    values = (company, invoice_name)
    ledger_rows = (
        _current_sql(query, values, as_dict=True) if current else frappe.db.sql(query, values, as_dict=True)
    )
    # The invoice's own receivable debit is a ledger row too.  It proves the posted ledger
    # exists after a native unreconcile removed the payment allocation; the stale invoice
    # ``total_advance`` roll-up must not be trusted in that state.
    any_ledger_query = """
        SELECT ple.name
        FROM `tabPayment Ledger Entry` ple
        WHERE ple.company = %s
          AND ple.against_voucher_type = 'Sales Invoice'
          AND ple.against_voucher_no = %s
        LIMIT 1
    """ + (" FOR UPDATE" if current else "")
    any_ledger_row = (
        _current_sql(any_ledger_query, values, as_dict=True)
        if current
        else frappe.db.sql(any_ledger_query, values, as_dict=True)
    )
    if si is None:
        si = _fresh_sales_invoice(invoice_name, current=current) or _Snapshot(
            {"name": invoice_name, "company": company}
        )
    evidence_index = _evidence_index(_evidence_rows_for_invoice(invoice_name, company))
    historical_index = _evidence_index(_historical_evidence_rows_for_invoice(invoice_name, company))
    voucher_cache: dict[tuple[str, str], object] = {}
    amount_factor = _invoice_amount_factor(si)
    ledger_rows = sorted(
        ledger_rows or (),
        key=lambda row: (
            str(row.get("voucher_type") or ""),
            str(row.get("voucher_no") or ""),
            str(row.get("voucher_detail_no") or ""),
            str(row.get("posting_date") or ""),
            str(row.get("amount_in_account_currency") or ""),
        ),
    )

    allocated: dict[tuple[str, str], Decimal] = {}
    advances: dict[tuple[str, str], Decimal] = {}
    effective_dates: dict[tuple[str, str], object] = {}
    advance_allocations: list[dict] = []
    ledger_pairs: set[tuple[str, str]] = set()
    for row in ledger_rows or ():
        pair = ((row.get("voucher_type") or "").strip(), (row.get("voucher_no") or "").strip())
        if all(pair):
            ledger_pairs.add(pair)
    for row in ledger_rows or ():
        if cint(row.get("delinked")):
            continue
        pair = ((row.get("voucher_type") or "").strip(), (row.get("voucher_no") or "").strip())
        if not all(pair) or pair in excluded:
            continue
        row_amount = to_decimal(row.get("amount_in_account_currency")) / amount_factor
        # Native outstanding uses the signed sum; taking abs per row would overstate a
        # voucher that carries both an allocation and a same-voucher adjustment row.
        allocated[pair] = allocated.get(pair, ZERO) + row_amount
        posting_date = row.get("posting_date")
        if posting_date and (
            pair not in effective_dates or getdate(posting_date) > getdate(effective_dates[pair])
        ):
            effective_dates[pair] = posting_date
        basis = _classify_posted_allocation(
            si=si,
            voucher_type=pair[0],
            voucher_no=pair[1],
            detail=row.get("voucher_detail_no"),
            amount=abs(row_amount),
            company=company,
            current=current,
            evidence_index=evidence_index,
            voucher_cache=voucher_cache,
            historical_index=historical_index,
        )
        if not basis:
            continue
        classification, source_type, source_no, native_row = basis
        advances[pair] = advances.get(pair, ZERO) + row_amount
        advance_allocations.append(
            {
                "voucher_type": pair[0],
                "voucher_no": pair[1],
                "voucher_detail_no": (row.get("voucher_detail_no") or "").strip(),
                "amount": abs(row_amount),
                "posting_date": posting_date,
                "classification": classification,
                "source_voucher_type": source_type,
                "source_voucher_no": source_no,
                "native_reference": ((native_row or {}).get("name") if hasattr(native_row, "get") else None),
            }
        )

    return {
        "allocated_by_voucher": {pair: abs(amount) for pair, amount in allocated.items()},
        # A live posted allocation, whichever sign the native PLE carries.
        "active_positive_pairs": _active_allocation_pairs(allocated),
        "advance_by_voucher": {pair: abs(amount) for pair, amount in advances.items()},
        "allocated": sum((abs(amount) for amount in allocated.values()), ZERO),
        "advance": abs(sum(advances.values(), ZERO)),
        "effective_dates": effective_dates,
        "advance_allocations": advance_allocations,
        "has_ledger": bool(allocated),
        # Delinked rows and the invoice's own debit prove the native ledger exists (for
        # example after unreconciliation) and must prevent a fallback to a possibly stale
        # voucher/header roll-up.
        "has_any_ledger": bool(ledger_rows) or bool(any_ledger_row),
        "has_advance_ledger": bool(advances),
        "ledger_pairs": ledger_pairs,
    }


def _applied_advance(si, *, state: dict | None = None, current: bool = False) -> Decimal:
    """Posted advance application for the invoice; never the possibly-stale header roll-up."""
    state = state or _posted_invoice_state(si.get("name"), si.get("company"), current=current, si=si)
    if state.get("has_any_ledger"):
        return state.get("advance", ZERO)
    # No posted ledger at all: a draft fixture or pre-ledger document.  This is the only
    # place the native header/child roll-up is used, and it never coexists with ledger rows.
    explicit = to_decimal(si.get("total_advance"))
    rows = list(si.get("advances") or ())
    if rows:
        row_total = sum((to_decimal(row.get("allocated_amount")) for row in rows), ZERO)
        return explicit if explicit > ZERO else row_total
    return explicit


def _assert_invoice_link(
    *,
    si,
    summary_row,
    cert_doc,
    source_type: str,
    target_name: str,
    precision: int,
    require_linked_state: bool = True,
) -> None:
    tolerance = _tolerance(precision)
    if cint(si.get("docstatus")) != 1:
        frappe.throw(
            _("IPC Sales Invoice '{0}' must be submitted before settlement.").format(si.name),
            frappe.ValidationError,
        )

    link_type = (summary_row.get("source_certificate_type") or "").strip()
    link_cert = (summary_row.get("ipc_contract_certificate") or "").strip()
    link_ipc = (summary_row.get("ipc_calculation") or "").strip()
    if link_type and link_type != source_type:
        frappe.throw(
            _("IPC Summary source type '{0}' does not match the resolved certificate.").format(link_type),
            frappe.ValidationError,
        )
    if source_type == SOURCE_CONTRACT_CERTIFICATE:
        if link_cert != target_name or link_ipc:
            frappe.throw(
                _("IPC Summary does not point at contract certificate '{0}'.").format(target_name),
                frappe.ValidationError,
            )
    else:
        if link_ipc != target_name or link_cert:
            frappe.throw(
                _("IPC Summary does not point at IPC Calculation '{0}'.").format(target_name),
                frappe.ValidationError,
            )

    expected_lock = _make_lock_key(source_type, target_name)
    if require_linked_state:
        if (si.get("active_ipc_lock") or "").strip() != expected_lock:
            frappe.throw(
                _("IPC Sales Invoice '{0}' is missing its active certificate lock.").format(si.name),
                frappe.ValidationError,
            )
        if (cert_doc.get("active_invoice_lock") or "").strip() != si.name:
            frappe.throw(
                _("Certificate '{0}' is not locked to Sales Invoice '{1}'.").format(target_name, si.name),
                frappe.ValidationError,
            )
        if (cert_doc.get("linked_sales_invoice") or "").strip() != si.name:
            frappe.throw(
                _("Certificate '{0}' does not link back to Sales Invoice '{1}'.").format(
                    target_name, si.name
                ),
                frappe.ValidationError,
            )
        if (cert_doc.get("invoicing_status") or "").strip() not in LINKED_INVOICE_STATES:
            frappe.throw(
                _("Certificate '{0}' invoicing status '{1}' is not settled by Invoice '{2}'.").format(
                    target_name, cert_doc.get("invoicing_status"), si.name
                ),
                frappe.ValidationError,
            )

        # The submitted audit event proves the certificate was transitioned by this invoice.
        # During the same transaction the native Sales Invoice submit mutates advance references
        # before the ``on_submit`` doc-event writes ``Submitted``; the matching locks and
        # submitted invoice are sufficient inside that window.
        if (cert_doc.get("invoicing_status") or "").strip() == "Invoiced":
            submitted_audit = any(
                (row.get("event_type") or "") == "Submitted" and (row.get("sales_invoice") or "") == si.name
                for row in (cert_doc.get("invoice_link_audit") or ())
            )
            if not submitted_audit:
                frappe.throw(
                    _("Certificate '{0}' has no Submitted audit event for Invoice '{1}'.").format(
                        target_name, si.name
                    ),
                    frappe.ValidationError,
                )

    summary_hash = (summary_row.get("approved_snapshot_sha256") or "").strip()
    cert_hash = (cert_doc.get("approved_snapshot_sha256") or "").strip()
    if not summary_hash or summary_hash != cert_hash:
        frappe.throw(
            _("IPC Summary snapshot hash does not match the approved certificate snapshot."),
            frappe.ValidationError,
        )
    if (
        abs(
            to_decimal(summary_row.get("approved_net_payable"))
            - to_decimal(cert_doc.get("approved_net_payable"))
        )
        > tolerance
    ):
        frappe.throw(
            _("IPC Summary approved net payable does not match the certificate."),
            frappe.ValidationError,
        )
    summary_gross = summary_row.get("gross_due_incl_vat")
    if (
        summary_gross not in (None, "")
        and abs(to_decimal(summary_gross) - to_decimal(si.get("grand_total"))) > tolerance
    ):
        frappe.throw(
            _("IPC Summary gross due does not match the Sales Invoice grand total."),
            frappe.ValidationError,
        )

    if (si.get("company") or "") != (cert_doc.get("company") or ""):
        frappe.throw(_("Sales Invoice company does not match the approved certificate."))
    if (si.get("customer") or "") != (cert_doc.get("customer") or ""):
        frappe.throw(_("Sales Invoice customer does not match the approved certificate."))
    if (si.get("currency") or "") != (cert_doc.get("currency") or ""):
        frappe.throw(_("Sales Invoice currency does not match the approved certificate."))
    if (si.get("project") or "") != (cert_doc.get("project") or ""):
        frappe.throw(_("Sales Invoice project does not match the approved certificate."))

    if source_type == SOURCE_CONTRACT_CERTIFICATE:
        for member_row in cert_doc.get("members") or ():
            member_name = (member_row.get("ipc_calculation") or "").strip()
            if not member_name:
                continue
            member = frappe.get_doc("IPC Calculation", member_name)
            if (member.get("linked_sales_invoice") or "").strip() != si.name:
                frappe.throw(
                    _("Member IPC Calculation '{0}' is not linked to Invoice '{1}'.").format(
                        member_name, si.name
                    ),
                    frappe.ValidationError,
                )
            if (member.get("invoicing_status") or "").strip() not in LINKED_INVOICE_STATES:
                frappe.throw(
                    _("Member IPC Calculation '{0}' has stale invoicing status.").format(member_name),
                    frappe.ValidationError,
                )


def _assert_target_scope_and_date(
    *,
    ctx: dict,
    posting_date,
    company: str,
    party_type: str,
    party: str,
    project: str | None,
    user: str,
    voucher_currency: str | None = None,
) -> None:
    cert_doc = ctx["cert_doc"]
    si = ctx["si"]
    source_type = ctx["source_type"]
    if cint(cert_doc.get("is_opening_baseline")) == 1:
        frappe.throw(_("Opening certificate '{0}' can never be settled.").format(cert_doc.name))
    if cert_doc.status != "Commercial Approved":
        frappe.throw(
            _("IPC settlement requires final Commercial Approval (current: {0}).").format(cert_doc.status),
            frappe.ValidationError,
        )
    if (si.get("company") or "") != (cert_doc.get("company") or "") or (company or "") != (
        cert_doc.get("company") or ""
    ):
        frappe.throw(_("Settlement company must match the approved certificate company."))
    if party_type and party_type != "Customer":
        frappe.throw(_("IPC settlement must be a Customer receipt."))
    if party and party != cert_doc.get("customer"):
        frappe.throw(_("Settlement party must match the approved certificate customer."))
    if project and (project != cert_doc.get("project") or project != si.get("project")):
        frappe.throw(_("Settlement project must match the approved certificate project."))
    invoice_currency = (si.get("currency") or "").strip()
    company_currency = (
        frappe.db.get_value("Company", company, "default_currency") if company else None
    ) or ""
    if voucher_currency and invoice_currency and voucher_currency not in {invoice_currency, company_currency}:
        # A Receive Payment Entry's paid_from account is the customer receivable, whose
        # currency may be the invoice (party account) currency or the company currency
        # (the standard ERPNext single-party-account path for foreign-currency invoices).
        # Any other currency is foreign bank currency; represent it natively through
        # paid_to/received_amount and the source and target exchange rates.
        frappe.throw(
            _(
                "Settlement receivable currency '{0}' must equal the IPC invoice/party currency '{1}' or the company currency '{2}'; record foreign bank currency through the paid_to account and native exchange rates."
            ).format(voucher_currency, invoice_currency, company_currency),
            frappe.ValidationError,
        )
    approval_date = getdate(cert_doc.get("commercial_approval_time"))
    if getdate(posting_date) < approval_date:
        frappe.throw(
            _("Settlement posting date {0} precedes final Commercial Approval on {1}.").format(
                posting_date, approval_date
            ),
            frappe.ValidationError,
        )
    assert_ipc_finance_verified(cert_doc, is_contract_cert=(source_type == SOURCE_CONTRACT_CERTIFICATE))


def _load_settlement_context(invoice_name: str, user: str, *, current: bool = False) -> dict | None:
    loaded = _load_ipc_invoice(invoice_name, current=current)
    if not loaded:
        return None
    si, summary_row, source_type, target_name = loaded
    cert_doc, profile = _load_target_and_profile(source_type, target_name)
    _enforce_target_approved_integrity(cert_doc, source_type, user)
    precision = _precision(cert_doc, profile)
    _assert_invoice_link(
        si=si,
        summary_row=summary_row,
        cert_doc=cert_doc,
        source_type=source_type,
        target_name=target_name,
        precision=precision,
    )
    return {
        "invoice": invoice_name,
        "si": si,
        "summary_row": summary_row,
        "source_type": source_type,
        "target_name": target_name,
        "cert_doc": cert_doc,
        "profile": profile,
        "precision": precision,
        "tolerance": _tolerance(precision),
    }


# ---------------------------------------------------------------------------
# Approved account mapping
# ---------------------------------------------------------------------------


def _load_account_profile(company: str):
    profile_name = frappe.db.get_value(
        ACCOUNT_PROFILE_DOCTYPE, {"company": company, "status": "Approved"}, "name"
    )
    if not profile_name:
        frappe.throw(
            _(
                "Finance-approved IPC Financial Account Profile is required for company '{0}' before an IPC settlement can post deductions."
            ).format(company),
            frappe.ValidationError,
        )
    profile = frappe.get_doc(ACCOUNT_PROFILE_DOCTYPE, profile_name)
    if (profile.get("status") or "") != "Approved":
        frappe.throw(_("The IPC Financial Account Profile must be Approved."))
    approved_by = (profile.get("approved_by") or "").strip()
    if not approved_by:
        frappe.throw(_("The IPC Financial Account Profile has no Finance approver."))
    if not _has_explicit_role(approved_by, FINANCE_VERIFIER_ROLES | frozenset({"System Manager"})):
        frappe.throw(
            _("The IPC Financial Account Profile must be approved by an explicit Finance user."),
            frappe.ValidationError,
        )
    mapping = {
        _normalize_component(row.get("component_type")): row
        for row in (profile.get("accounts") or ())
        if _normalize_component(row.get("component_type"))
    }
    return profile, mapping


def _account_snapshot(account_name: str):
    if not account_name:
        return None
    return frappe.db.get_value(
        "Account",
        account_name,
        ["name", "company", "account_currency", "account_type", "is_group"],
        as_dict=True,
    )


def _assert_component_account(
    *,
    component: str | None,
    row_account: str | None,
    mapping: dict,
    company: str,
    voucher_currency: str | None,
    cost_center: str | None = None,
    project: str | None = None,
    expected_project: str | None = None,
) -> str:
    if not component:
        frappe.throw(_("Settlement deduction rows require a component type."), frappe.ValidationError)
    mapped = mapping.get(component)
    if not mapped or not (mapped.get("account") or "").strip():
        frappe.throw(
            _("Component '{0}' has no Finance-approved settlement account.").format(component),
            frappe.ValidationError,
        )
    mapped_account = (mapped.get("account") or "").strip()
    if not row_account:
        frappe.throw(
            _("Deduction row for component '{0}' must name its GL account.").format(component),
            frappe.ValidationError,
        )
    if row_account != mapped_account:
        frappe.throw(
            _(
                "Deduction account '{0}' is not the Finance-approved account '{1}' for component '{2}'."
            ).format(row_account, mapped_account, component),
            frappe.ValidationError,
        )
    account = _account_snapshot(mapped_account)
    if not account:
        frappe.throw(_("Approved settlement account '{0}' does not exist.").format(mapped_account))
    if (account.get("company") or "") != company:
        frappe.throw(
            _("Approved settlement account '{0}' belongs to another company.").format(mapped_account)
        )
    if cint(account.get("is_group")) == 1:
        frappe.throw(_("Approved settlement account '{0}' is a group account.").format(mapped_account))
    if (account.get("account_type") or "") in ("Bank", "Cash"):
        frappe.throw(
            _("Approved settlement account '{0}' cannot be a bank/cash account.").format(mapped_account),
            frappe.ValidationError,
        )
    account_currency = (account.get("account_currency") or "").strip()
    company_currency = (
        frappe.db.get_value("Company", company, "default_currency") if company else None
    ) or ""
    allowed_currencies = {currency for currency in (voucher_currency, company_currency) if currency}
    if account_currency and allowed_currencies and account_currency not in allowed_currencies:
        frappe.throw(
            _(
                "Approved settlement account '{0}' currency '{1}' is neither the document currency '{2}' nor the company currency '{3}'."
            ).format(mapped_account, account_currency, voucher_currency, company_currency)
        )
    mapped_cost_center = (mapped.get("cost_center") or "").strip()
    if mapped_cost_center and (cost_center or "").strip() and mapped_cost_center != cost_center:
        frappe.throw(
            _("Deduction cost center '{0}' does not match the approved cost center '{1}'.").format(
                cost_center, mapped_cost_center
            ),
            frappe.ValidationError,
        )
    if expected_project and project and project != expected_project:
        frappe.throw(_("Deduction project '{0}' does not match the certificate project.").format(project))
    return mapped_account


# ---------------------------------------------------------------------------
# Targeted native historical usage
# ---------------------------------------------------------------------------


def _submitted_payment_entries_for_invoice(invoice_name: str) -> list[str]:
    rows = frappe.db.sql(
        """
        SELECT DISTINCT pe.name AS name
        FROM `tabPayment Entry` pe
        INNER JOIN `tabPayment Entry Reference` ref ON ref.parent = pe.name
        WHERE pe.docstatus = 1
          AND ref.reference_doctype = 'Sales Invoice'
          AND ref.reference_name = %s
        ORDER BY pe.name ASC
        """,
        (invoice_name,),
        as_dict=True,
    )
    return [row.get("name") for row in (rows or ()) if row.get("name")]


def _submitted_journal_entries_for_invoice(invoice_name: str) -> list[str]:
    rows = frappe.db.sql(
        """
        SELECT DISTINCT je.name AS name
        FROM `tabJournal Entry` je
        INNER JOIN `tabJournal Entry Account` acc ON acc.parent = je.name
        WHERE je.docstatus = 1
          AND acc.reference_type = 'Sales Invoice'
          AND acc.reference_name = %s
        ORDER BY je.name ASC
        """,
        (invoice_name,),
        as_dict=True,
    )
    return [row.get("name") for row in (rows or ()) if row.get("name")]


def _aggregate_si_references(rows, *, invoice_type_field: str = "reference_doctype") -> dict[str, Decimal]:
    totals: dict[str, Decimal] = {}
    for row in rows or ():
        if (row.get(invoice_type_field) or "") != "Sales Invoice":
            continue
        name = (row.get("reference_name") or "").strip()
        if not name:
            continue
        totals[name] = totals.get(name, ZERO) + to_decimal(row.get("allocated_amount"))
    return totals


def _to_invoice_amount(amount, invoice_conversion_rate=1) -> Decimal:
    """Convert a company-currency amount to the invoice (document) currency."""
    rate = to_decimal(invoice_conversion_rate or 1)
    if rate <= ZERO:
        rate = Decimal(1)
    return to_decimal(amount) / rate


def _invoice_amount_factor(si) -> Decimal:
    """Factor that converts the invoice receivable-account currency to document currency.

    ERPNext keeps ``outstanding_amount`` and payment-ledger allocation amounts in the party
    account currency.  When that account is a company-currency receivable against a
    foreign-currency invoice (the standard single-party-account path), those amounts are in
    company currency while approved component caps and invoice totals are in document
    currency.  A matching foreign-currency receivable needs no conversion.
    """
    invoice_currency = (si.get("currency") or "").strip()
    receivable_currency = (si.get("party_account_currency") or "").strip()
    if not invoice_currency or not receivable_currency or receivable_currency == invoice_currency:
        return Decimal(1)
    rate = to_decimal(si.get("conversion_rate") or 1)
    return rate if rate > ZERO else Decimal(1)


def _pe_usage_for_invoice(
    pe, invoice_name: str, *, invoice_conversion_rate=1, invoice_amount_factor=1
) -> tuple[dict[str, Decimal], Decimal]:
    references = [
        row for row in (pe.get("references") or ()) if (row.get("reference_doctype") or "") == "Sales Invoice"
    ]
    allocated_by_invoice = _aggregate_si_references(references)
    if invoice_name not in allocated_by_invoice:
        return {}, ZERO
    distinct = {name for name in allocated_by_invoice if name}
    usage: dict[str, Decimal] = {}
    for row in pe.get("deductions") or ():
        # Exchange gain/loss rows are native system rows in company currency; they are not
        # settlement components and are reconciled by their native accounting role.
        if cint(row.get("is_exchange_gain_loss")):
            continue
        row_invoice, component = _parse_allocation_token(row.get("description"))
        if row_invoice and row_invoice != invoice_name:
            continue
        if not row_invoice and distinct != {invoice_name}:
            frappe.throw(
                _(
                    "Prior Payment Entry '{0}' mixes multiple invoices without invoice-level deduction detail; Finance must reconcile or reissue it before more IPC settlement."
                ).format(pe.name),
                frappe.ValidationError,
            )
        key = component or UNMAPPED_COMPONENT
        usage[key] = usage.get(key, ZERO) + _to_invoice_amount(row.get("amount"), invoice_conversion_rate)
    allocated = allocated_by_invoice[invoice_name] / (invoice_amount_factor or Decimal(1))
    return usage, allocated


def _je_usage_for_invoice(
    je, invoice_name: str, *, invoice_conversion_rate=1, invoice_amount_factor=1
) -> tuple[dict[str, Decimal], Decimal]:
    references = [
        row
        for row in (je.get("accounts") or ())
        if (row.get("reference_type") or "") == "Sales Invoice"
        and (row.get("reference_name") or "") == invoice_name
        and not _parse_allocation_token(row.get("user_remark"))[1]
    ]
    if not references:
        return {}, ZERO
    credited = sum(
        (
            to_decimal(row.get("credit_in_account_currency"))
            - to_decimal(row.get("debit_in_account_currency"))
            for row in references
        ),
        ZERO,
    )
    distinct = {
        (row.get("reference_name") or "").strip()
        for row in (je.get("accounts") or ())
        if (row.get("reference_type") or "") == "Sales Invoice" and (row.get("reference_name") or "").strip()
    }
    usage: dict[str, Decimal] = {}
    for account in je.get("accounts") or ():
        row_invoice, component = _parse_allocation_token(account.get("user_remark"))
        if not component:
            continue
        if row_invoice and row_invoice != invoice_name:
            continue
        if not row_invoice and distinct != {invoice_name}:
            frappe.throw(
                _(
                    "Prior Journal Entry '{0}' mixes multiple invoices without invoice-level deduction detail; Finance must reconcile or reissue it before more IPC settlement."
                ).format(je.name),
                frappe.ValidationError,
            )
        amount = to_decimal(account.get("debit_in_account_currency")) - to_decimal(
            account.get("credit_in_account_currency")
        )
        if amount == ZERO:
            continue
        usage[component] = usage.get(component, ZERO) + _to_invoice_amount(amount, invoice_conversion_rate)
    return usage, credited / (invoice_amount_factor or Decimal(1))


def _sum_prior_usage(
    invoice_name: str,
    *,
    company: str | None = None,
    current: bool = False,
    exclude_doctype: str | None = None,
    exclude_name: str | None = None,
    exclude_pairs: set[tuple[str, str]] | None = None,
    state: dict | None = None,
    invoice_conversion_rate=1,
) -> tuple[dict[str, Decimal], Decimal]:
    """Return prior component usage and prior posted allocation for one invoice.

    Posted ``Payment Ledger Entry`` amounts are authoritative.  Each voucher is read once
    and its current child rows are used only to attribute the already-posted amount to
    approved components; the allocation itself is never re-summed from child rows when a
    ledger exists (which would double count an advance applied during invoice submit).
    """
    excluded = set(exclude_pairs or ())
    if exclude_doctype and exclude_name:
        excluded.add((exclude_doctype, exclude_name))
    if not company:
        company = frappe.db.get_value("Sales Invoice", invoice_name, "company")
    state = state or _posted_invoice_state(invoice_name, company, current=current, exclude_pairs=excluded)
    si = _fresh_sales_invoice(invoice_name, current=current)
    amount_factor = _invoice_amount_factor(si) if si else Decimal(1)

    usage: dict[str, Decimal] = {}
    allocated = ZERO
    if state.get("has_any_ledger"):
        # Advance rows are part of the receivable allocation in the ledger; the separate
        # advance total is subtracted by the caller so that it is counted exactly once.
        for pair, amount in sorted(state["allocated_by_voucher"].items()):
            voucher_type, voucher_name = pair
            voucher = _fresh_voucher(voucher_type, voucher_name, current=current)
            if voucher is None:
                continue
            if voucher_type == "Payment Entry":
                voucher_usage, _voucher_allocated = _pe_usage_for_invoice(
                    voucher,
                    invoice_name,
                    invoice_conversion_rate=invoice_conversion_rate,
                    invoice_amount_factor=amount_factor,
                )
            else:
                voucher_usage, _voucher_allocated = _je_usage_for_invoice(
                    voucher,
                    invoice_name,
                    invoice_conversion_rate=invoice_conversion_rate,
                    invoice_amount_factor=amount_factor,
                )
            for key, value in voucher_usage.items():
                usage[key] = usage.get(key, ZERO) + value
            allocated += amount
        # Vouchers with no row of any kind in the payment ledger are pre-ledger data; read
        # them from their native references without ever re-counting a ledger-backed voucher.
        ledger_pairs = state.get("ledger_pairs") or set()
        for name in _submitted_payment_entries_for_invoice(invoice_name):
            pair = ("Payment Entry", name)
            if pair in excluded or pair in ledger_pairs:
                continue
            pe = frappe.get_doc("Payment Entry", name)
            pe_usage, pe_allocated = _pe_usage_for_invoice(
                pe,
                invoice_name,
                invoice_conversion_rate=invoice_conversion_rate,
                invoice_amount_factor=amount_factor,
            )
            for key, value in pe_usage.items():
                usage[key] = usage.get(key, ZERO) + value
            allocated += pe_allocated
        for name in _submitted_journal_entries_for_invoice(invoice_name):
            pair = ("Journal Entry", name)
            if pair in excluded or pair in ledger_pairs:
                continue
            je = frappe.get_doc("Journal Entry", name)
            je_usage, je_allocated = _je_usage_for_invoice(
                je,
                invoice_name,
                invoice_conversion_rate=invoice_conversion_rate,
                invoice_amount_factor=amount_factor,
            )
            for key, value in je_usage.items():
                usage[key] = usage.get(key, ZERO) + value
            allocated += je_allocated
        return usage, allocated

    # No posted ledger rows: legacy fixtures / pre-ledger data.  Keep the old reference
    # scan so existing history remains readable; it is unreachable once ledger rows exist.
    for name in _submitted_payment_entries_for_invoice(invoice_name):
        if ("Payment Entry", name) in excluded:
            continue
        pe = frappe.get_doc("Payment Entry", name)
        pe_usage, pe_allocated = _pe_usage_for_invoice(
            pe, invoice_name, invoice_conversion_rate=invoice_conversion_rate
        )
        for key, value in pe_usage.items():
            usage[key] = usage.get(key, ZERO) + value
        allocated += pe_allocated
    for name in _submitted_journal_entries_for_invoice(invoice_name):
        if ("Journal Entry", name) in excluded:
            continue
        je = frappe.get_doc("Journal Entry", name)
        je_usage, je_allocated = _je_usage_for_invoice(
            je, invoice_name, invoice_conversion_rate=invoice_conversion_rate
        )
        for key, value in je_usage.items():
            usage[key] = usage.get(key, ZERO) + value
        allocated += je_allocated
    return usage, allocated


def _resolve_unmapped(
    usage: dict[str, Decimal], caps: dict[str, Decimal], *, context: str, tolerance: Decimal
) -> None:
    unmapped = usage.get(UNMAPPED_COMPONENT, ZERO)
    if unmapped == ZERO:
        usage.pop(UNMAPPED_COMPONENT, None)
        return
    if len(caps) != 1:
        frappe.throw(
            _(
                "{0} deductions lack component detail while the certificate has multiple approved components; Finance must reconcile or reissue that voucher before further deductions are accepted."
            ).format(context),
            frappe.ValidationError,
        )
    only = next(iter(caps))
    usage[only] = usage.get(only, ZERO) + unmapped
    usage.pop(UNMAPPED_COMPONENT, None)


# ---------------------------------------------------------------------------
# Invoice allocation identity
# ---------------------------------------------------------------------------


def _validate_invoice_allocation(
    *,
    ctx: dict,
    allocated_amount,
    cash_amount,
    deductions: list[tuple[str | None, Decimal]],
    posting_date,
    company: str,
    party_type: str,
    party: str,
    project: str | None,
    user: str,
    voucher_currency: str | None = None,
    exclude_doctype: str | None = None,
    exclude_name: str | None = None,
    current: bool = False,
    outstanding_allowance=ZERO,
    enforce_final_exact: bool = True,
) -> None:
    si = ctx["si"]
    cert_doc = ctx["cert_doc"]
    tolerance = ctx["tolerance"]
    _assert_target_scope_and_date(
        ctx=ctx,
        posting_date=posting_date,
        company=company,
        party_type=party_type,
        party=party,
        project=project,
        user=user,
        voucher_currency=voucher_currency,
    )

    allocated = to_decimal(allocated_amount)
    cash = to_decimal(cash_amount)
    deduction_total = sum((amount for _component, amount in deductions), ZERO)
    if allocated + tolerance < cash + deduction_total:
        frappe.throw(
            _(
                "IPC settlement identity failed for invoice '{0}': allocated {1} is less than cash {2} plus deductions {3}."
            ).format(ctx["invoice"], dec_str(allocated), dec_str(cash), dec_str(deduction_total)),
            frappe.ValidationError,
        )
    if abs(allocated - (cash + deduction_total)) > tolerance:
        frappe.throw(
            _("IPC settlement allocation must equal cash plus mapped settlement deductions."),
            frappe.ValidationError,
        )

    grand_total = to_decimal(si.get("grand_total"))
    advance_cap = _advance_cap(cert_doc)
    amount_factor = _invoice_amount_factor(si)
    excluded_pairs = {(exclude_doctype, exclude_name)} if exclude_doctype and exclude_name else set()
    posted_state = _posted_invoice_state(
        ctx["invoice"],
        company,
        current=current,
        exclude_pairs=excluded_pairs,
    )
    # Posted advance application is authoritative; a possibly-stale invoice header is
    # only consulted when no committed ledger rows exist at all.
    invoice_advance = _applied_advance(si, state=posted_state)
    if invoice_advance > advance_cap + tolerance:
        frappe.throw(
            _("Invoice advance {0} exceeds approved advance recovery {1}.").format(
                dec_str(invoice_advance), dec_str(advance_cap)
            ),
            frappe.ValidationError,
        )
    outstanding = si.get("outstanding_amount")
    if outstanding not in (None, ""):
        outstanding = to_decimal(outstanding) / amount_factor
    allowed_outstanding = to_decimal(outstanding) + to_decimal(outstanding_allowance)
    if outstanding not in (None, "") and allocated > allowed_outstanding + tolerance:
        frappe.throw(
            _("Settlement allocation {0} exceeds invoice outstanding {1}.").format(
                dec_str(allocated), dec_str(allowed_outstanding)
            ),
            frappe.ValidationError,
        )

    prior_usage, prior_allocated = _sum_prior_usage(
        ctx["invoice"],
        company=company,
        current=current,
        exclude_doctype=exclude_doctype,
        exclude_name=exclude_name,
        exclude_pairs=excluded_pairs,
        state=posted_state,
        invoice_conversion_rate=si.get("conversion_rate") or 1,
    )
    if posted_state.get("has_any_ledger") and invoice_advance > prior_allocated + tolerance:
        frappe.throw(
            _(
                "Invoice '{0}' reports advance {1} but native posted references only show {2}; the advance allocation is missing or inconsistent."
            ).format(ctx["invoice"], dec_str(invoice_advance), dec_str(prior_allocated)),
            frappe.ValidationError,
        )
    prior_non_advance = prior_allocated - invoice_advance
    prior_deduction_total = sum(prior_usage.values(), ZERO)
    prior_cash = prior_non_advance - prior_deduction_total

    caps = _component_caps(cert_doc, ctx["precision"])
    _resolve_unmapped(prior_usage, caps, context="Prior", tolerance=tolerance)

    current_by_component: dict[str, Decimal] = {}
    for component, amount in deductions:
        component = _normalize_component(component)
        if not component:
            if len(caps) != 1:
                frappe.throw(
                    _(
                        "Settlement deduction rows require component detail (IPC-COMPONENT::<component>) when more than one component is approved; use a separate voucher for an ambiguous settlement."
                    ),
                    frappe.ValidationError,
                )
            component = next(iter(caps))
        current_by_component[component] = current_by_component.get(component, ZERO) + amount
    if not caps and deduction_total > tolerance:
        frappe.throw(_("This certificate has no approved settlement deduction components."))

    for component, amount in current_by_component.items():
        if component not in caps:
            frappe.throw(
                _("Deduction component '{0}' is not approved for this certificate.").format(component),
                frappe.ValidationError,
            )
        used = prior_usage.get(component, ZERO)
        if used + amount > caps[component] + tolerance:
            frappe.throw(
                _(
                    "Component '{0}' settlement {1} exceeds approved limit {2} after prior allocations {3}."
                ).format(component, dec_str(amount), dec_str(caps[component]), dec_str(used)),
                frappe.ValidationError,
            )

    if prior_cash < -tolerance:
        frappe.throw(
            _("Prior deductions exceed prior non-advance allocations for invoice '{0}'.").format(
                ctx["invoice"]
            ),
            frappe.ValidationError,
        )
    cumulative_allocated = invoice_advance + prior_non_advance + allocated
    if cumulative_allocated > grand_total + tolerance:
        frappe.throw(
            _("Cumulative settlement exceeds the invoice grand total for '{0}'.").format(ctx["invoice"]),
            frappe.ValidationError,
        )
    approved_net = to_decimal(cert_doc.get("approved_net_payable"))
    if prior_cash + cash > approved_net + tolerance:
        frappe.throw(
            _("Cumulative cash settlement {0} exceeds approved net payable {1} for invoice '{2}'.").format(
                dec_str(prior_cash + cash), dec_str(approved_net), ctx["invoice"]
            ),
            frappe.ValidationError,
        )
    if (
        enforce_final_exact
        and outstanding not in (None, "")
        and abs(allowed_outstanding - allocated) <= tolerance
    ):
        if abs((prior_cash + cash) - approved_net) > tolerance:
            frappe.throw(
                _(
                    "Final settlement must clear the approved net payable exactly: cash {0} vs approved {1}."
                ).format(dec_str(prior_cash + cash), dec_str(approved_net)),
                frappe.ValidationError,
            )
        for component, cap in caps.items():
            settled = prior_usage.get(component, ZERO) + current_by_component.get(component, ZERO)
            if abs(settled - cap) > tolerance:
                frappe.throw(
                    _(
                        "Final settlement must clear component '{0}' exactly: settled {1} vs approved {2}."
                    ).format(component, dec_str(settled), dec_str(cap)),
                    frappe.ValidationError,
                )
        if abs(invoice_advance - advance_cap) > tolerance:
            frappe.throw(
                _(
                    "Final settlement must have applied the approved advance exactly: applied {0} vs approved {1}."
                ).format(dec_str(invoice_advance), dec_str(advance_cap)),
                frappe.ValidationError,
            )


def _posted_advance_for_voucher(
    voucher_type: str, voucher_name: str, company: str, *, current: bool = False
) -> Decimal:
    rows = _active_advance_ledger_rows(voucher_type, voucher_name, company, current=current)
    return sum((abs(to_decimal(row.get("amount"))) for row in rows), ZERO)


def _voucher_has_invoice_allocation(
    voucher_type: str, voucher_name: str, company: str, *, current: bool = False
) -> bool:
    suffix = " FOR UPDATE" if current else ""
    query = f"""
        SELECT ple.name AS name
        FROM `tabPayment Ledger Entry` ple
        WHERE ple.company = %s
          AND ple.voucher_type = %s
          AND ple.voucher_no = %s
          AND ple.against_voucher_type = 'Sales Invoice'
          AND ple.delinked = 0{suffix}
    """
    values = (company, voucher_type, voucher_name)
    rows = (
        _current_sql(query, values, as_dict=True) if current else frappe.db.sql(query, values, as_dict=True)
    )
    return bool(rows)


def _voucher_is_advance_receipt(
    voucher_type: str, voucher_name: str, company: str, *, current: bool = False
) -> bool:
    """Classify the funds in a voucher as a pre-existing advance or current cash.

    Native ERPNext posts an APLE for a source-backed advance (normally a Sales Order) and for
    separate-party advances.  A previously unallocated receipt has no APLE and no order source:
    it is an advance only while it still has unallocated money or while invoice-scoped evidence
    records that this allocation was an advance.  A voucher that has already posted a cash
    allocation to a Sales Invoice is current cash.
    """
    if not voucher_name:
        return False
    if _advance_evidence_exists_for_voucher(voucher_type, voucher_name, include_reversed=True):
        return True
    if _posted_advance_for_voucher(voucher_type, voucher_name, company, current=current) > ZERO:
        return True
    snapshot = _fresh_voucher(voucher_type, voucher_name, current=current)
    if snapshot is None:
        return False
    if voucher_type == "Payment Entry":
        if cint(snapshot.get("book_advance_payments_in_separate_party_account")):
            return True
        if any(
            (row.get("reference_doctype") or "").strip()
            in ("Sales Order", "Purchase Order", "Employee Advance")
            or (row.get("advance_voucher_type") or "").strip()
            for row in (snapshot.get("references") or ())
        ):
            return True
        if _voucher_has_invoice_allocation(voucher_type, voucher_name, company, current=current):
            return False
        return to_decimal(snapshot.get("unallocated_amount")) > ZERO
    if any(
        cint(account.get("is_advance"))
        or (account.get("reference_type") or "").strip()
        in ("Sales Order", "Purchase Order", "Employee Advance")
        or (account.get("advance_voucher_type") or "").strip()
        for account in (snapshot.get("accounts") or ())
    ):
        return True
    if _voucher_has_invoice_allocation(voucher_type, voucher_name, company, current=current):
        return False
    return to_decimal(snapshot.get("unallocated_amount")) > ZERO


def _native_allocation_effect_date(
    *,
    company: str,
    invoice_name: str,
    voucher_type: str,
    voucher_posting_date,
    reference_row=None,
    invoice_posting_date=None,
):
    """ERPNext's effective allocation date for an invoice advance.

    ``Payment Entry.add_advance_gl_for_reference`` prefers
    ``Payment Entry Reference.reconcile_effect_on`` and otherwise calls
    ``get_reconciliation_effect_date`` with the company's
    ``reconciliation_takes_effect_on`` setting.  A Journal Entry has no equivalent field and
    posts on its own posting date.
    """
    if reference_row is not None and reference_row.get("reconcile_effect_on"):
        return getdate(reference_row.get("reconcile_effect_on"))
    if voucher_type != "Payment Entry" or not voucher_posting_date:
        return getdate(voucher_posting_date or nowdate())
    setting = (
        frappe.db.get_value("Company", company, "reconciliation_takes_effect_on") or "Advance Payment Date"
    )
    voucher_date = getdate(voucher_posting_date)
    if setting == "Reconciliation Date":
        return getdate(nowdate())
    if setting == "Oldest Of Invoice Or Advance":
        invoice_date = getdate(
            invoice_posting_date
            or frappe.db.get_value("Sales Invoice", invoice_name, "posting_date")
            or voucher_date
        )
        return invoice_date if invoice_date > voucher_date else voucher_date
    return voucher_date


def _evidence_key(**parts) -> str:
    payload = "|".join(f"{key}={parts[key] or ''}" for key in sorted(parts))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _reverse_evidence(
    *,
    invoice: str | None = None,
    voucher_type: str | None = None,
    voucher_no: str | None = None,
    status: str = EVIDENCE_REVERSED,
    reason: str | None = None,
) -> None:
    if not _evidence_table_available():
        return
    filters: dict = {"status": EVIDENCE_ACTIVE}
    if invoice:
        filters["invoice"] = invoice
    if voucher_type:
        filters["voucher_type"] = voucher_type
    if voucher_no:
        filters["voucher_no"] = voucher_no
    rows = (
        frappe.get_all(
            EVIDENCE_DOCTYPE,
            filters=filters,
            fields=["name"],
            order_by="creation asc, name asc",
            limit_page_length=10000,
        )
        or ()
    )
    for row in rows:
        values = {"status": status}
        if status == EVIDENCE_REVERSED:
            values["reversed_on"] = nowdate()
        if reason:
            values["reason"] = reason
        frappe.db.set_value(EVIDENCE_DOCTYPE, row.get("name"), values)


_evidence_write_key: ContextVar[str | None] = ContextVar("ipc_evidence_write_key", default=None)


def is_ipc_evidence_write_allowed(evidence_key: str | None) -> bool:
    return bool(evidence_key and _evidence_write_key.get() == evidence_key)


def _upsert_evidence(entry: dict, *, reactivate: bool = True) -> None:
    if not _evidence_table_available():
        return
    evidence_key = _evidence_key(
        invoice=entry.get("invoice"),
        voucher_type=entry.get("voucher_type"),
        voucher_no=entry.get("voucher_no"),
        allocation_key=entry.get("allocation_key"),
        classification=entry.get("classification"),
        amount=_amount_key(entry.get("amount")),
    )
    values = {
        "evidence_key": evidence_key,
        "invoice": entry.get("invoice"),
        "company": entry.get("company"),
        "classification": entry.get("classification"),
        "status": EVIDENCE_ACTIVE,
        "voucher_type": entry.get("voucher_type"),
        "voucher_no": entry.get("voucher_no"),
        "voucher_detail_no": entry.get("voucher_detail_no") or "",
        "allocation_key": entry.get("allocation_key") or "",
        "source_voucher_type": entry.get("source_voucher_type") or "",
        "source_voucher_no": entry.get("source_voucher_no") or "",
        "amount": dec_str(to_decimal(entry.get("amount"))),
        "effective_date": str(getdate(entry.get("effective_date"))),
        "reversed_on": None,
        "reason": entry.get("reason") or "",
        "native_evidence": json.dumps(entry.get("native_evidence") or {}, default=str, sort_keys=True),
    }
    token = _evidence_write_key.set(evidence_key)
    try:
        if frappe.db.exists(EVIDENCE_DOCTYPE, evidence_key):
            if not reactivate:
                existing_status = frappe.db.get_value(EVIDENCE_DOCTYPE, evidence_key, "status")
                if existing_status != EVIDENCE_ACTIVE:
                    # A later allocation with the same key does not reactivate audit history.
                    return
            doc = frappe.get_doc(EVIDENCE_DOCTYPE, evidence_key)
            for fieldname, value in values.items():
                doc.set(fieldname, value)
            doc.save(ignore_permissions=True)
            return
        payload = {"doctype": EVIDENCE_DOCTYPE, "name": evidence_key, **values}
        frappe.get_doc(payload).insert(ignore_permissions=True)
    finally:
        _evidence_write_key.reset(token)


def _append_evidence(entries: list[dict]) -> None:
    """Record exactly this mutation's allocations without superseding prior evidence.

    Payment Reconciliation adds/splits native references; it never replaces the prior
    allocations of the same voucher/invoice.  Superseding the pair would erase the still
    active evidence for those prior PLE rows and understate advance usage on the next
    partial reconciliation.
    """
    if not _evidence_table_available():
        return
    for entry in entries:
        _upsert_evidence(entry, reactivate=False)


def _replace_evidence(
    pairs: set[tuple[str, str, str]],
    entries: list[dict],
    *,
    reason: str,
    preserve_pairs: set[tuple[str, str, str]] | None = None,
) -> None:
    """Supersede the prior evidence for each invoice/voucher pair, then record this allocation set.

    ``preserve_pairs`` covers native update-after-submit callbacks that re-read an allocation
    whose invoice advance row still exists: the callback can occasionally yield no new
    classification because the invoice row was already consumed by the native submit.  The
    existing active evidence is the authoritative classification for that unchanged allocation
    and must not be erased by an update that carries no replacement.
    """
    if not _evidence_table_available():
        return
    preserved = preserve_pairs or set()
    for invoice, voucher_type, voucher_no in sorted(pairs):
        if not (invoice and voucher_type and voucher_no):
            continue
        if (invoice, voucher_type, voucher_no) in preserved:
            continue
        _reverse_evidence(
            invoice=invoice,
            voucher_type=voucher_type,
            voucher_no=voucher_no,
            status=EVIDENCE_SUPERSEDED,
            reason=reason,
        )
    for entry in entries:
        _upsert_evidence(entry)


def _reconciliation_allocation_basis(
    *,
    ctx: dict,
    voucher_type: str,
    voucher_no: str,
    amount,
    detail: str | None = None,
    current: bool = False,
):
    """Classify a candidate allocation from the voucher's pre-mutation native rows.

    The candidate is not posted yet, so this must read the exact source row named by the
    grid ``reference_row`` (``detail``) rather than borrow evidence from an earlier
    allocation that merely has the same amount.  Evidence is used only when reading the
    committed ledger state (``_classify_posted_allocation``); using it here let a fully
    consumed advance be applied a second time.
    """
    invoice_name = ctx["invoice"]
    si = ctx["si"]
    voucher = _fresh_voucher(voucher_type, voucher_no, current=current)
    if voucher is None:
        return None
    basis = _classify_voucher_allocation(
        voucher_type=voucher_type,
        voucher=voucher,
        si=si,
        invoice_name=invoice_name,
        detail=detail,
        amount=amount,
        verify_advance_ledger=True,
        current=current,
    )
    if basis:
        return basis
    if voucher_type == "Payment Entry":
        invoice_references = [
            row
            for row in (voucher.get("references") or ())
            if (row.get("reference_doctype") or "").strip() == "Sales Invoice"
            and (row.get("reference_name") or "").strip() == invoice_name
        ]
        order_references = [
            row
            for row in (voucher.get("references") or ())
            if (row.get("reference_doctype") or "").strip() in ADVANCE_SOURCE_DOCTYPES
            or (row.get("advance_voucher_type") or "").strip()
        ]
        if order_references and detail:
            reference = _reference_for_detail(order_references, detail)
            if reference is not None:
                source_type = (reference.get("advance_voucher_type") or "").strip() or (
                    reference.get("reference_doctype") or ""
                ).strip()
                source_no = (reference.get("advance_voucher_no") or "").strip() or (
                    reference.get("reference_name") or ""
                ).strip()
                return BASIS_ORDER_ADVANCE, source_type, source_no, reference
        if cint(voucher.get("book_advance_payments_in_separate_party_account")):
            return BASIS_SEPARATE_PARTY, "", "", None
        # Remaining unallocated funds on a voucher that already carries an invoice reference
        # are an overpayment residual; applying them is still advance recovery, not new cash.
        if to_decimal(voucher.get("unallocated_amount")) + _tolerance(2) >= abs(to_decimal(amount)):
            return BASIS_UNALLOCATED, "", "", None
        if invoice_references:
            return None
        return None
    if voucher_type == "Journal Entry":
        invoice_accounts = [
            row
            for row in (voucher.get("accounts") or ())
            if (row.get("reference_type") or "").strip() == "Sales Invoice"
            and (row.get("reference_name") or "").strip() == invoice_name
        ]
        if invoice_accounts:
            return None
        if any(cint(account.get("is_advance")) for account in (voucher.get("accounts") or ())):
            return BASIS_UNALLOCATED, "", "", None
    return None


def _voucher_can_fund_unallocated_advance(voucher_type: str, voucher, amount) -> bool:
    """True when an already-posted receipt still has unallocated funds for this allocation.

    ERPNext includes such a receipt in ``Sales Invoice.get_advance_entries`` through
    ``unallocated_amount`` even when the voucher also has an earlier cash allocation (an
    overpayment).  Applying that residual is an unallocated advance, not a new cash receipt.
    """
    if voucher_type != "Payment Entry" or voucher is None:
        return False
    return to_decimal(voucher.get("unallocated_amount")) + _tolerance(2) >= abs(to_decimal(amount))


def _validate_advance_allocation(
    *,
    ctx: dict,
    allocated_amount,
    posting_date,
    company: str,
    party_type: str,
    party: str,
    project: str | None,
    user: str,
    voucher_currency: str | None = None,
    voucher_type: str | None = None,
    voucher_name: str | None = None,
    current: bool = False,
    outstanding_allowance=ZERO,
) -> None:
    """Gate an advance allocation against the *cumulative* posted advance of the invoice."""
    si = ctx["si"]
    cert_doc = ctx["cert_doc"]
    tolerance = ctx["tolerance"]
    _assert_target_scope_and_date(
        ctx=ctx,
        posting_date=posting_date,
        company=company,
        party_type=party_type,
        party=party,
        project=project,
        user=user,
        voucher_currency=voucher_currency,
    )
    allocated = to_decimal(allocated_amount)
    if allocated <= ZERO:
        return
    advance_cap = _advance_cap(cert_doc)
    excluded = {(voucher_type, voucher_name)} if voucher_type and voucher_name else set()
    state = _posted_invoice_state(ctx["invoice"], company, current=current, exclude_pairs=excluded)
    already_applied = state.get("advance", ZERO) if state.get("has_any_ledger") else ZERO
    if already_applied + allocated > advance_cap + tolerance:
        frappe.throw(
            _(
                "Advance allocation {0} exceeds approved advance recovery {1} after posted advance {2}."
            ).format(dec_str(allocated), dec_str(advance_cap), dec_str(already_applied)),
            frappe.ValidationError,
        )
    outstanding = si.get("outstanding_amount")
    if outstanding not in (None, ""):
        # ``outstanding_amount`` is a numeric document field (often a binary float from the
        # database) and is already net of this voucher's posted allocation when a posted
        # voucher is re-validated for an additional invoice.  Normalize through ``to_decimal``
        # and add back the existing allocation so re-validating an unchanged posted row
        # cannot fail on a now-settled invoice.
        allowed_outstanding = to_decimal(outstanding) / _invoice_amount_factor(si) + to_decimal(
            outstanding_allowance
        )
        if allocated > allowed_outstanding + tolerance:
            frappe.throw(
                _("Advance allocation {0} exceeds invoice outstanding {1}.").format(
                    dec_str(allocated), dec_str(allowed_outstanding)
                ),
                frappe.ValidationError,
            )


def _lock_settlement_documents(
    invoice_names: list[str],
    cert_targets: list[tuple[str, str]],
    vouchers: list[tuple[str, str]] | None = None,
) -> None:
    """Lock every mutable settlement row in one stable order: invoice, certificate, voucher.

    A lock conflict is never converted into a tolerable warning: the whole transaction is
    rolled back and commit is refused, so allocations cannot be partially committed.
    """
    for invoice_name in sorted({n for n in invoice_names if n}):
        _current_sql(
            "SELECT name FROM `tabSales Invoice` WHERE name = %s FOR UPDATE NOWAIT",
            invoice_name,
            as_dict=False,
        )
    for source_type, target_name in sorted(set(cert_targets)):
        if source_type == SOURCE_CONTRACT_CERTIFICATE:
            query = "SELECT name FROM `tabIPC Contract Certificate` WHERE name = %s FOR UPDATE NOWAIT"
        else:
            query = "SELECT name FROM `tabIPC Calculation` WHERE name = %s FOR UPDATE NOWAIT"
        _current_sql(query, target_name, as_dict=False)
    for voucher_type, voucher_name in sorted({(t, n) for t, n in (vouchers or ()) if t and n}):
        if voucher_type not in ("Payment Entry", "Journal Entry"):
            # Credit notes and other voucher kinds are outside the settlement mutation
            # boundary; native reconciliation handles them and no settlement lock is taken.
            continue
        _current_sql(
            f"SELECT name FROM `tab{voucher_type}` WHERE name = %s FOR UPDATE NOWAIT",
            voucher_name,
            as_dict=False,
        )


def _new_receipt_posting_date(doc):
    """A new receipt takes effect on its own posting date, never on the invoice date."""
    return doc.get("posting_date") or nowdate()


def _posted_allocation_effective_date(doc, invoice_name: str, company: str):
    """D-04 allocation date of an update to an already-submitted voucher.

    The original advance receipt keeps its historical voucher date, but the allocation against
    the invoice takes the native effective date: ``Payment Entry Reference.reconcile_effect_on``
    when present, otherwise ``get_reconciliation_effect_date`` under the company's
    ``reconciliation_takes_effect_on`` setting.  A Journal Entry has no such field and posts on
    its own posting date.  That date must be on or after final Commercial Approval.
    """
    voucher_type = (doc.get("doctype") or "").strip()
    reference_row = None
    if voucher_type == "Payment Entry":
        reference_row = next(
            (
                row
                for row in (doc.get("references") or ())
                if (row.get("reference_doctype") or "").strip() == "Sales Invoice"
                and (row.get("reference_name") or "").strip() == invoice_name
            ),
            None,
        )
    elif voucher_type == "Journal Entry":
        reference_row = next(
            (
                row
                for row in (doc.get("accounts") or ())
                if (row.get("reference_type") or "").strip() == "Sales Invoice"
                and (row.get("reference_name") or "").strip() == invoice_name
            ),
            None,
        )
    return _native_allocation_effect_date(
        company=company,
        invoice_name=invoice_name,
        voucher_type=voucher_type,
        voucher_posting_date=doc.get("posting_date"),
        reference_row=reference_row,
    )


# Process-local invoice-submit permission context: native ``update_against_document_in_jv``
# mutates advance vouchers from ``SalesInvoice.on_submit`` *after* our pre-submit validation.
_INVOICE_ADVANCE_CONTEXT: dict[str, dict] = {}


def _invoice_context_store() -> dict:
    local = getattr(frappe, "local", None)
    if local is not None:
        store = getattr(local, "_ipc_invoice_advance_context", None)
        if store is None:
            store = {}
            local._ipc_invoice_advance_context = store
        return store
    return _INVOICE_ADVANCE_CONTEXT


def _get_permitted_invoice_advance_mutation(
    voucher_type: str | None = None, voucher_name: str | None = None
) -> dict | None:
    for context in _invoice_context_store().values():
        if voucher_type and (voucher_type, voucher_name) not in (context.get("expected") or {}):
            continue
        return context
    return None


def _set_permitted_invoice_advance_mutation(context: dict | None) -> None:
    if not context:
        return
    _invoice_context_store()[context["invoice"]] = context


def _clear_invoice_advance_context(invoice_name: str | None = None) -> None:
    store = _invoice_context_store()
    if invoice_name is None:
        store.clear()
    else:
        store.pop(invoice_name, None)


def _load_invoice_side_context(doc, user: str) -> dict | None:
    """Build a settlement context from the in-memory draft being submitted.

    During ``before_submit`` the database row is still a draft (Frappe persists after
    ``before_submit``), so the normal reload-based loader cannot be used here.
    """
    if not _is_ipc_invoice_doc(doc):
        return None
    summary_rows = list(doc.get("ipc_summary") or ())
    if len(summary_rows) != 1:
        frappe.throw(
            _("IPC Sales Invoice '{0}' must reference exactly one certificate.").format(doc.get("name")),
            frappe.ValidationError,
        )
    source_type, target_name = _resolve_target_from_summary_row(summary_rows[0])
    cert_doc, profile = _load_target_and_profile(source_type, target_name)
    _enforce_target_approved_integrity(cert_doc, source_type, user)
    precision = _precision(cert_doc, profile)
    is_new = bool(doc.is_new()) if callable(getattr(doc, "is_new", None)) else False
    _assert_invoice_link(
        si=doc,
        summary_row=summary_rows[0],
        cert_doc=cert_doc,
        source_type=source_type,
        target_name=target_name,
        precision=precision,
        # ``insert()`` on a document already carrying docstatus 1 runs ``before_submit``
        # before ``on_update`` writes the Draft Invoice Linked backlink.  For that one path
        # the native lock acquisition in the bridge hook has already serialized the target.
        require_linked_state=not is_new,
    )
    return {
        "invoice": doc.get("name"),
        "si": doc,
        "summary_row": summary_rows[0],
        "source_type": source_type,
        "target_name": target_name,
        "cert_doc": cert_doc,
        "profile": profile,
        "precision": precision,
        "tolerance": _tolerance(precision),
    }


def _resolve_current_deduction_component(
    *, invoice: str | None, component: str | None, invoice_set: set[str], sample_ctx: dict
) -> tuple[str, str]:
    if component:
        target = invoice or (next(iter(invoice_set)) if len(invoice_set) == 1 else None)
        if not target:
            frappe.throw(
                _(
                    "Mixed-invoice IPC settlements require IPC-INVOICE::<invoice>::IPC-COMPONENT::<component> deduction detail."
                ),
                frappe.ValidationError,
            )
        if target not in invoice_set:
            frappe.throw(_("Deduction detail references invoice '{0}' outside this voucher.").format(target))
        return target, component
    if invoice:
        frappe.throw(_("IPC-INVOICE::<invoice> deduction detail also requires IPC-COMPONENT::<component>."))
    if len(invoice_set) != 1:
        frappe.throw(
            _(
                "Settlement deductions must carry component detail for mixed-invoice vouchers; use a separate voucher for an ambiguous settlement."
            ),
            frappe.ValidationError,
        )
    target = next(iter(invoice_set))
    caps = _component_caps(sample_ctx["cert_doc"], sample_ctx["precision"])
    if len(caps) != 1:
        frappe.throw(
            _(
                "Settlement deduction rows require component detail (IPC-COMPONENT::<component>) when more than one component is approved; use a separate voucher for an ambiguous settlement."
            ),
            frappe.ValidationError,
        )
    return target, next(iter(caps))


def _converted_pe_deductions(doc):
    """Yield PE deduction rows, skipping native exchange gain/loss system rows.

    ``Payment Entry Deduction.amount`` is a company-currency field; component caps are in
    the invoice (document) currency.  Convert through the invoice conversion rate so an
    invoice in a foreign document currency reconciles document and company currency
    separately instead of mixing them or rejecting native FX.
    """
    for row in doc.get("deductions") or ():
        if cint(row.get("is_exchange_gain_loss")):
            # Native system row in company currency; its accounting role is exchange
            # gain/loss, not an approved settlement component.
            continue
        raw_amount = to_decimal(row.get("amount"))
        if raw_amount < ZERO:
            frappe.throw(
                _("Settlement deduction rows must be positive; use the correct component direction."),
                frappe.ValidationError,
            )
        invoice, component = _parse_allocation_token(row.get("description"))
        yield invoice, component, raw_amount, row


def _document_allocation_basis(
    *,
    doc,
    voucher_type: str,
    ctx: dict,
    invoice_name: str,
    detail: str | None,
    amount,
    current: bool,
):
    """Classify one invoice allocation on the voucher document currently being saved."""
    company = doc.get("company") or ctx["si"].get("company") or ""
    voucher = _fresh_voucher(voucher_type, doc.get("name"), current=current) or doc
    source_type, source_no, source_resolved = _native_source_for_detail(voucher_type, voucher, detail)
    evidence_index = _evidence_index(_evidence_rows_for_invoice(invoice_name, company))
    evidence = _select_evidence(
        evidence_index,
        voucher_type,
        (doc.get("name") or "").strip(),
        detail,
        amount,
        source_type=source_type,
        source_no=source_no,
        source_resolved=source_resolved,
    )
    basis = _evidence_advance_basis(evidence)
    if not basis:
        historical_index = _evidence_index(_historical_evidence_rows_for_invoice(invoice_name, company))
        basis = _evidence_advance_basis(
            _select_evidence(
                historical_index,
                voucher_type,
                (doc.get("name") or "").strip(),
                detail,
                amount,
                source_type=source_type,
                source_no=source_no,
                source_resolved=source_resolved,
            )
        )
    if basis:
        _classification, source_type, source_no, _native = basis
        if source_type or source_no:
            _assert_native_advance_ledger(
                voucher_type=voucher_type,
                voucher_no=(doc.get("name") or "").strip(),
                company=company,
                source_type=source_type,
                source_no=source_no,
                amount=amount,
                current=current,
            )
        return basis
    return _classify_voucher_allocation(
        voucher_type=voucher_type,
        voucher=voucher,
        si=ctx["si"],
        invoice_name=invoice_name,
        detail=detail,
        amount=amount,
        verify_advance_ledger=True,
        current=current,
    )


def _validate_posted_payment_entry_update(doc, contexts, user, *, current=False):
    references = [
        ref
        for ref in (doc.get("references") or ())
        if (ref.get("reference_doctype") or "") == "Sales Invoice"
    ]
    allocated_by_invoice = _aggregate_si_references(references)
    for invoice_name, ctx in contexts.items():
        if invoice_name in allocated_by_invoice:
            allocated_by_invoice[invoice_name] = allocated_by_invoice[invoice_name] / _invoice_amount_factor(
                ctx["si"]
            )
    permitted = _get_permitted_invoice_advance_mutation("Payment Entry", doc.get("name"))
    references_by_invoice = {
        (row.get("reference_name") or "").strip(): row
        for row in references
        if (row.get("reference_name") or "").strip()
    }
    for invoice_name, ctx in contexts.items():
        allocated = allocated_by_invoice.get(invoice_name, ZERO)
        if permitted and permitted.get("invoice") == invoice_name:
            expected = permitted.get("expected", {}).get(("Payment Entry", doc.get("name")))
            if expected is None or abs(allocated - expected) > ctx["tolerance"]:
                frappe.throw(
                    _(
                        "Invoice-submit advance allocation for Payment Entry '{0}' changed outside the validated invoice advance row."
                    ).format(doc.get("name")),
                    frappe.ValidationError,
                )
            _validate_advance_allocation(
                ctx=ctx,
                allocated_amount=allocated,
                posting_date=permitted["posting_date"],
                company=doc.get("company"),
                party_type=doc.get("party_type"),
                party=doc.get("party"),
                project=doc.get("project"),
                user=user,
                voucher_currency=doc.get("paid_from_account_currency"),
                voucher_type="Payment Entry",
                voucher_name=doc.get("name"),
                current=current,
            )
            continue

        posting_date = _posted_allocation_effective_date(doc, invoice_name, doc.get("company"))
        reference = references_by_invoice.get(invoice_name)
        # A posted voucher re-validation carries its already-posted allocation against this
        # invoice; the invoice outstanding is net of that amount, so allow it back exactly like
        # the cash/deduction path below.
        old_posted = _posted_invoice_state(
            invoice_name,
            doc.get("company"),
            current=current,
        )["allocated_by_voucher"].get(("Payment Entry", doc.get("name")), ZERO)
        if _document_allocation_basis(
            doc=doc,
            voucher_type="Payment Entry",
            ctx=ctx,
            invoice_name=invoice_name,
            detail=(reference.get("name") if reference else None),
            amount=allocated,
            current=current,
        ):
            _validate_advance_allocation(
                ctx=ctx,
                allocated_amount=allocated,
                posting_date=posting_date,
                company=doc.get("company"),
                party_type=doc.get("party_type"),
                party=doc.get("party"),
                project=doc.get("project"),
                user=user,
                voucher_currency=doc.get("paid_from_account_currency"),
                voucher_type="Payment Entry",
                voucher_name=doc.get("name"),
                current=current,
                outstanding_allowance=old_posted,
            )
            continue

        # A posted cash/deduction voucher being reallocated.  Its old posted allocation is
        # excluded, so allow it back while evaluating the replacement.
        deductions = []
        for invoice, component, raw_amount, _row in _converted_pe_deductions(doc):
            if invoice and invoice != invoice_name:
                continue
            if not invoice and len(contexts) > 1:
                frappe.throw(
                    _(
                        "A posted multi-invoice Payment Entry requires explicit invoice-level deduction detail."
                    ),
                    frappe.ValidationError,
                )
            if component:
                deductions.append(
                    (component, _to_invoice_amount(raw_amount, ctx["si"].get("conversion_rate") or 1))
                )
        cash = allocated - sum((amount for _c, amount in deductions), ZERO)
        _validate_invoice_allocation(
            ctx=ctx,
            allocated_amount=allocated,
            cash_amount=cash,
            deductions=deductions,
            posting_date=posting_date,
            company=doc.get("company"),
            party_type=doc.get("party_type"),
            party=doc.get("party"),
            project=doc.get("project"),
            user=user,
            voucher_currency=doc.get("paid_from_account_currency"),
            exclude_doctype="Payment Entry",
            exclude_name=doc.get("name"),
            current=current,
            outstanding_allowance=old_posted,
            enforce_final_exact=False,
        )


def validate_payment_entry(doc, method=None, *, current=False):
    references = [
        ref
        for ref in (doc.get("references") or ())
        if (ref.get("reference_doctype") or "") == "Sales Invoice"
    ]
    if not references:
        return
    ipc_invoice_names = [
        ref.get("reference_name")
        for ref in references
        if ref.get("reference_name") and _load_ipc_invoice(ref.get("reference_name"), current=current)
    ]
    if not ipc_invoice_names:
        # Ordinary Sales Invoice references stay entirely on the native path.
        return

    user = _enforce_authenticated_active_user()
    contexts = {}
    for invoice_name in ipc_invoice_names:
        ctx = _load_settlement_context(invoice_name, user, current=current)
        if ctx:
            contexts[invoice_name] = ctx
    if not contexts:
        return
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(_("Only Finance can settle an IPC Sales Invoice."), frappe.PermissionError)

    if _is_posted_voucher_update(doc):
        _validate_posted_payment_entry_update(doc, contexts, user, current=current)
        return

    invoice_set = {ref.get("reference_name") for ref in references if ref.get("reference_name")}
    allocated_by_invoice = _aggregate_si_references(references)
    for invoice_name, ctx in contexts.items():
        if invoice_name in allocated_by_invoice:
            allocated_by_invoice[invoice_name] = allocated_by_invoice[invoice_name] / _invoice_amount_factor(
                ctx["si"]
            )
    deduction_rows = list(_converted_pe_deductions(doc))

    _profile = mapping = None
    if deduction_rows:
        _profile, mapping = _load_account_profile(doc.get("company") or "")
    by_invoice: dict[str, dict] = {
        name: {"allocated": allocated_by_invoice.get(name, ZERO), "deductions": []} for name in invoice_set
    }
    sample_ctx = next(iter(contexts.values()))

    for invoice, component, amount, row in deduction_rows:
        target, resolved_component = _resolve_current_deduction_component(
            invoice=invoice,
            component=component,
            invoice_set=invoice_set,
            sample_ctx=sample_ctx,
        )
        ctx = contexts.get(target)
        if not ctx:
            # Explicit detail for an ordinary invoice in a mixed voucher stays on the native path.
            if target in invoice_set:
                continue
            frappe.throw(_("Deduction detail references invoice '{0}' outside this voucher.").format(target))
        _assert_component_account(
            component=resolved_component,
            row_account=(row.get("account") or "").strip(),
            mapping=mapping,
            company=doc.get("company") or "",
            voucher_currency=doc.get("paid_from_account_currency"),
            cost_center=(row.get("cost_center") or "").strip() or (doc.get("cost_center") or "").strip(),
            project=doc.get("project"),
            expected_project=ctx["cert_doc"].get("project"),
        )
        by_invoice[target]["deductions"].append(
            (
                resolved_component,
                _to_invoice_amount(amount, ctx["si"].get("conversion_rate") or 1),
            )
        )

    for invoice_name, ctx in contexts.items():
        bucket = by_invoice.get(invoice_name, {"allocated": ZERO, "deductions": []})
        deduction_total = sum((amount for _component, amount in bucket["deductions"]), ZERO)
        cash_amount = bucket["allocated"] - deduction_total
        if cash_amount < -ctx["tolerance"]:
            frappe.throw(_("Invoice '{0}' cash allocation cannot be negative.").format(invoice_name))
        posting_date = _new_receipt_posting_date(doc)
        _validate_invoice_allocation(
            ctx=ctx,
            allocated_amount=bucket["allocated"],
            cash_amount=cash_amount,
            deductions=bucket["deductions"],
            posting_date=posting_date,
            company=doc.get("company"),
            party_type=doc.get("party_type"),
            party=doc.get("party"),
            project=doc.get("project"),
            user=user,
            voucher_currency=doc.get("paid_from_account_currency"),
            exclude_doctype="Payment Entry",
            exclude_name=doc.get("name"),
            current=current,
        )


def _persist_voucher_evidence(doc, contexts, voucher_type: str, *, current: bool = False) -> None:
    """Record advance classifications for a submitted settlement voucher.

    Cash allocations need no evidence because the native PLE/reference rows already prove them.
    Advance evidence is superseded for the invoice/voucher pair so a re-edit that turns an
    advance into cash removes the stale classification.
    """
    voucher = doc
    if current and not (doc.get("references") or doc.get("accounts")):
        # A callback document is authoritative for the mutation being saved.  Re-read only
        # when it carries no allocation rows at all, and never replace current rows with a
        # fresh snapshot that predates this save (native reconciliation appends the invoice
        # reference before the update-after-submit hook runs).
        voucher = _fresh_voucher(voucher_type, doc.get("name"), current=True) or doc
    pairs: set[tuple[str, str, str]] = set()
    entries: list[dict] = []
    for invoice_name, ctx in contexts.items():
        rows = (
            [
                row
                for row in (voucher.get("references") or ())
                if (row.get("reference_doctype") or "").strip() == "Sales Invoice"
                and (row.get("reference_name") or "").strip() == invoice_name
            ]
            if voucher_type == "Payment Entry"
            else [
                row
                for row in (voucher.get("accounts") or ())
                if (row.get("reference_type") or "").strip() == "Sales Invoice"
                and (row.get("reference_name") or "").strip() == invoice_name
            ]
        )
        pairs.add((invoice_name, voucher_type, (doc.get("name") or "").strip()))
        for index, row in enumerate(rows):
            amount = (
                to_decimal(row.get("allocated_amount"))
                if voucher_type == "Payment Entry"
                else to_decimal(row.get("credit_in_account_currency"))
                - to_decimal(row.get("debit_in_account_currency"))
            )
            if amount <= ZERO:
                continue
            basis = _classify_voucher_allocation(
                voucher_type=voucher_type,
                voucher=voucher,
                si=ctx["si"],
                invoice_name=invoice_name,
                detail=row.get("name"),
                amount=amount,
                verify_advance_ledger=current,
                current=current,
            )
            if not basis and voucher_type == "Payment Entry":
                # Native unreconcile removed the order/invoice source rows that proved this
                # allocation was an advance; the reversed evidence is the retained exact
                # history of this invoice/voucher allocation.
                historical_index = _evidence_index(
                    _historical_evidence_rows_for_invoice(
                        invoice_name, doc.get("company") or ctx["si"].get("company")
                    )
                )
                basis = _evidence_advance_basis(
                    _select_evidence(
                        historical_index,
                        voucher_type,
                        (doc.get("name") or "").strip(),
                        row.get("name"),
                        amount,
                    )
                )
            if not basis:
                continue
            classification, source_type, source_no, source_row = basis
            effective_date = _native_allocation_effect_date(
                company=doc.get("company") or ctx["si"].get("company") or "",
                invoice_name=invoice_name,
                voucher_type=voucher_type,
                voucher_posting_date=voucher.get("posting_date") or doc.get("posting_date"),
                reference_row=source_row,
                invoice_posting_date=ctx["si"].get("posting_date"),
            )
            entries.append(
                {
                    "invoice": invoice_name,
                    "company": doc.get("company") or ctx["si"].get("company"),
                    "voucher_type": voucher_type,
                    "voucher_no": (doc.get("name") or "").strip(),
                    "voucher_detail_no": (row.get("name") or "").strip(),
                    "allocation_key": (row.get("name") or f"row-{index}"),
                    "classification": classification,
                    "source_voucher_type": source_type,
                    "source_voucher_no": source_no,
                    "amount": abs(amount),
                    "effective_date": effective_date,
                    "reason": "Settlement voucher allocation",
                    "native_evidence": {
                        "voucher_posting_date": voucher.get("posting_date"),
                        "reference_row": _row_dict(row),
                        "source_row": _row_dict(source_row),
                    },
                }
            )
    preserve_pairs: set[tuple[str, str, str]] = set()
    if voucher_type == "Payment Entry":
        for invoice_name, ctx in contexts.items():
            if any(
                (entry.get("invoice"), entry.get("voucher_type"), entry.get("voucher_no"))
                == (invoice_name, voucher_type, (doc.get("name") or "").strip())
                for entry in entries
            ):
                continue
            voucher_name = (doc.get("name") or "").strip()
            if _invoice_native_advance_rows(ctx["si"], voucher_type, voucher_name):
                preserve_pairs.add((invoice_name, voucher_type, voucher_name))
                continue
            # A native Payment Reconciliation update can rewrite a posted advance
            # allocation without recreating the invoice advance child row.  An active
            # evidence row for the same invoice/voucher and amount is the authoritative
            # classification of that unchanged allocation; do not erase it.
            allocation = sum(
                (
                    to_decimal(row.get("allocated_amount"))
                    for row in (voucher.get("references") or ())
                    if (row.get("reference_doctype") or "").strip() == "Sales Invoice"
                    and (row.get("reference_name") or "").strip() == invoice_name
                ),
                ZERO,
            )
            if allocation > ZERO and any(
                abs(amount - allocation) <= _tolerance(2)
                for amount in _active_evidence_amounts(invoice_name, voucher_type, voucher_name)
            ):
                preserve_pairs.add((invoice_name, voucher_type, voucher_name))
    _replace_evidence(pairs, entries, reason="Settlement voucher allocation", preserve_pairs=preserve_pairs)


def before_submit_payment_entry(doc, method=None):
    references = [
        ref
        for ref in (doc.get("references") or ())
        if (ref.get("reference_doctype") or "") == "Sales Invoice"
    ]
    ipc_targets = []
    invoice_names = []
    for ref in references:
        loaded = _load_ipc_invoice(ref.get("reference_name"))
        if loaded:
            invoice_names.append(ref.get("reference_name"))
            ipc_targets.append((loaded[2], loaded[3]))
    if not ipc_targets:
        return
    _lock_settlement_documents(invoice_names, ipc_targets, [("Payment Entry", doc.get("name"))])
    # Every mutable row is re-read under the common lock; the pre-lock read only discovers
    # the lock targets and must not feed validation.
    validate_payment_entry(doc, method=method, current=True)
    contexts = {}
    for invoice_name in invoice_names:
        ctx = _load_settlement_context(invoice_name, _enforce_authenticated_active_user(), current=True)
        if ctx:
            contexts[invoice_name] = ctx
    if contexts:
        _persist_voucher_evidence(doc, contexts, "Payment Entry", current=False)


def before_update_after_submit_payment_entry(doc, method=None):
    """Native entry point for a genuinely posted Payment Entry update."""
    references = [
        ref
        for ref in (doc.get("references") or ())
        if (ref.get("reference_doctype") or "") == "Sales Invoice"
    ]
    if not references:
        return
    ipc_invoice_names = [
        ref.get("reference_name")
        for ref in references
        if ref.get("reference_name") and _load_ipc_invoice(ref.get("reference_name"))
    ]
    if not ipc_invoice_names:
        return
    user = _enforce_authenticated_active_user()
    contexts = {}
    for invoice_name in ipc_invoice_names:
        ctx = _load_settlement_context(invoice_name, user)
        if ctx:
            contexts[invoice_name] = ctx
    if not contexts:
        return
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(_("Only Finance can settle an IPC Sales Invoice."), frappe.PermissionError)
    _lock_settlement_documents(
        list(contexts),
        [(ctx["source_type"], ctx["target_name"]) for ctx in contexts.values()],
        [("Payment Entry", doc.get("name"))],
    )
    for invoice_name in list(contexts):
        reloaded = _load_settlement_context(invoice_name, user, current=True)
        if reloaded:
            contexts[invoice_name] = reloaded
        else:
            contexts.pop(invoice_name, None)
    if not contexts:
        return
    _validate_posted_payment_entry_update(doc, contexts, user, current=True)
    _persist_voucher_evidence(doc, contexts, "Payment Entry", current=True)


def _invoice_advance_basis(voucher_type: str, voucher, invoice_row):
    """Return the native basis/source of one ``Sales Invoice Advance`` row."""
    detail = (invoice_row.get("reference_row") or "").strip() or None
    if voucher_type == "Payment Entry":
        source_row = _reference_for_detail(voucher.get("references") or (), detail)
        if source_row is not None:
            source_type = (source_row.get("advance_voucher_type") or "").strip() or (
                source_row.get("reference_doctype") or ""
            ).strip()
            source_no = (source_row.get("advance_voucher_no") or "").strip() or (
                source_row.get("reference_name") or ""
            ).strip()
            if source_type or source_no:
                basis = (
                    BASIS_ORDER_ADVANCE if source_type in ADVANCE_SOURCE_DOCTYPES else BASIS_SEPARATE_PARTY
                )
                return basis, source_type, source_no, source_row
        if cint(voucher.get("book_advance_payments_in_separate_party_account")):
            return BASIS_SEPARATE_PARTY, "", "", None
        return BASIS_UNALLOCATED, "", "", None
    source_row = _reference_for_detail(voucher.get("accounts") or (), detail)
    if source_row is not None:
        source_type = (source_row.get("advance_voucher_type") or "").strip()
        source_no = (source_row.get("advance_voucher_no") or "").strip()
        if not (source_type or source_no):
            reference_type = (source_row.get("reference_type") or "").strip()
            if reference_type in ADVANCE_SOURCE_DOCTYPES:
                source_type = reference_type
                source_no = (source_row.get("reference_name") or "").strip()
        if cint(source_row.get("is_advance")) or source_type or source_no:
            basis = (
                BASIS_ORDER_ADVANCE
                if source_type in ADVANCE_SOURCE_DOCTYPES
                else (BASIS_SEPARATE_PARTY if source_type else BASIS_UNALLOCATED)
            )
            return basis, source_type, source_no, source_row
    return BASIS_UNALLOCATED, "", "", None


def before_submit_sales_invoice_settlement(doc, method=None):
    """Validate native invoice advance rows before the invoice advances them natively.

    ERPNext's ``SalesInvoice.on_submit`` calls ``update_against_document_in_jv`` before the
    Construction ``on_submit`` hook marks the certificate ``Invoiced``.  Waiting for
    ``Invoiced`` would be too late; the native advance rows are validated here and a
    one-shot mutation context permits exactly those advance vouchers to be updated during
    the native submit.
    """
    _clear_invoice_advance_context(doc.get("name"))
    if not _is_ipc_invoice_doc(doc):
        return
    advance_rows = list(doc.get("advances") or ())
    if not advance_rows:
        return
    user = _enforce_authenticated_active_user()
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(_("Only Finance can settle an IPC Sales Invoice."), frappe.PermissionError)
    ctx = _load_invoice_side_context(doc, user)
    if not ctx:
        return

    rows: list[tuple[str, str, Decimal]] = []
    raw_by_row: dict[tuple[str, str], Decimal] = {}
    amount_factor = _invoice_amount_factor(doc)
    for row in advance_rows:
        voucher_type = (row.get("reference_type") or "").strip()
        voucher_name = (row.get("reference_name") or "").strip()
        raw_amount = to_decimal(row.get("allocated_amount"))
        amount = raw_amount / amount_factor
        if amount <= ZERO:
            continue
        if voucher_type not in ("Payment Entry", "Journal Entry") or not voucher_name:
            frappe.throw(
                _("IPC invoice advances must reference a submitted Payment Entry or Journal Entry."),
                frappe.ValidationError,
            )
        rows.append((voucher_type, voucher_name, amount))
        raw_by_row[(voucher_type, voucher_name)] = (
            raw_by_row.get((voucher_type, voucher_name), ZERO) + raw_amount
        )
    if not rows:
        return

    _lock_settlement_documents(
        [ctx["invoice"]],
        [(ctx["source_type"], ctx["target_name"])],
        [(voucher_type, voucher_name) for voucher_type, voucher_name, _amount in rows],
    )
    tolerance = ctx["tolerance"]
    total_advance = sum((amount for _t, _n, amount in rows), ZERO)
    advance_cap = _advance_cap(ctx["cert_doc"])
    posted_state = _posted_invoice_state(ctx["invoice"], doc.get("company"), current=True)
    posted_advance = posted_state.get("advance", ZERO) if posted_state.get("has_ledger") else ZERO
    if posted_advance + total_advance > advance_cap + tolerance:
        frappe.throw(
            _("Invoice advances {0} exceed approved advance recovery {1} after posted advance {2}.").format(
                dec_str(total_advance), dec_str(advance_cap), dec_str(posted_advance)
            ),
            frappe.ValidationError,
        )

    expected: dict[tuple[str, str], Decimal] = {}
    for voucher_type, voucher_name, amount in rows:
        voucher = _fresh_voucher(voucher_type, voucher_name, current=True)
        if voucher is None or cint(voucher.get("docstatus")) != 1:
            frappe.throw(
                _("Invoice advance voucher '{0}' '{1}' is not submitted.").format(voucher_type, voucher_name),
                frappe.ValidationError,
            )
        if (voucher.get("company") or "") != (doc.get("company") or ""):
            frappe.throw(
                _("Invoice advance voucher '{0}' belongs to another company.").format(voucher_name),
                frappe.ValidationError,
            )
        if not _voucher_is_advance_receipt(
            voucher_type, voucher_name, doc.get("company"), current=True
        ) and not _voucher_can_fund_unallocated_advance(
            voucher_type, voucher, raw_by_row[(voucher_type, voucher_name)]
        ):
            # A plain receipt that ERPNext will post as a receivable payment has no Advance
            # Payment Ledger Entry, so it cannot be identified as an advance after posting
            # (or reversed as one on unreconciliation).  A receipt with residual unallocated
            # funds is the supported unallocated-advance path and is recorded as such.
            frappe.throw(
                _(
                    "Invoice advance voucher '{0}' '{1}' is not a native advance; record it against a Sales Order or as a cash receipt."
                ).format(voucher_type, voucher_name),
                frappe.ValidationError,
            )
        if voucher_type == "Payment Entry":
            if (voucher.get("party") or "") != (doc.get("customer") or ""):
                frappe.throw(
                    _("Invoice advance voucher '{0}' is for another party.").format(voucher_name),
                    frappe.ValidationError,
                )
            if (voucher.get("paid_from_account_currency") or "") not in (
                doc.get("currency") or "",
                frappe.db.get_value("Company", doc.get("company"), "default_currency"),
            ):
                frappe.throw(
                    _(
                        "Invoice advance voucher '{0}' receivable currency does not match the invoice or company currency."
                    ).format(voucher_name),
                    frappe.ValidationError,
                )
        else:
            party = next(
                (
                    account.get("party")
                    for account in (voucher.get("accounts") or ())
                    if (account.get("reference_type") or "") in ("", None) and (account.get("party") or "")
                ),
                None,
            )
            if party and party != doc.get("customer"):
                frappe.throw(
                    _("Invoice advance voucher '{0}' is for another party.").format(voucher_name),
                    frappe.ValidationError,
                )
        project = (voucher.get("project") or "").strip()
        if project and project != (doc.get("project") or ""):
            frappe.throw(
                _("Invoice advance voucher '{0}' belongs to another project.").format(voucher_name),
                frappe.ValidationError,
            )
        native_date = _native_allocation_effect_date(
            company=doc.get("company"),
            invoice_name=ctx["invoice"],
            voucher_type=voucher_type,
            voucher_posting_date=voucher.get("posting_date"),
            invoice_posting_date=doc.get("posting_date"),
        )
        invoice_date = getdate(doc.get("posting_date") or nowdate())
        # The allocation event is the invoice submit.  Use the native effective date when it is
        # later (for example a late advance or "Reconciliation Date"), while preserving an
        # earlier pre-IPC advance's valid allocation to an approved invoice (D-04).
        gate_date = native_date if native_date > invoice_date else invoice_date
        _assert_target_scope_and_date(
            ctx=ctx,
            posting_date=gate_date,
            company=doc.get("company"),
            party_type="Customer",
            party=doc.get("customer"),
            project=doc.get("project"),
            user=user,
            voucher_currency=doc.get("currency"),
        )
        pair = (voucher_type, voucher_name)
        expected[pair] = expected.get(pair, ZERO) + amount

    evidence_entries = []
    evidence_pairs = set()
    for index, invoice_row in enumerate(advance_rows):
        voucher_type = (invoice_row.get("reference_type") or "").strip()
        voucher_name = (invoice_row.get("reference_name") or "").strip()
        amount = to_decimal(invoice_row.get("allocated_amount"))
        if voucher_type not in ("Payment Entry", "Journal Entry") or not voucher_name or amount <= ZERO:
            continue
        voucher = _fresh_voucher(voucher_type, voucher_name, current=True)
        if voucher is None:
            continue
        basis, source_type, source_no, source_row = _invoice_advance_basis(voucher_type, voucher, invoice_row)
        native_date = _native_allocation_effect_date(
            company=doc.get("company"),
            invoice_name=ctx["invoice"],
            voucher_type=voucher_type,
            voucher_posting_date=voucher.get("posting_date"),
            invoice_posting_date=doc.get("posting_date"),
        )
        evidence_pairs.add((ctx["invoice"], voucher_type, voucher_name))
        evidence_entries.append(
            {
                "invoice": ctx["invoice"],
                "company": doc.get("company"),
                "voucher_type": voucher_type,
                "voucher_no": voucher_name,
                "voucher_detail_no": (invoice_row.get("reference_row") or "").strip(),
                "allocation_key": (invoice_row.get("reference_row") or f"advance-{index}"),
                "classification": basis,
                "source_voucher_type": source_type,
                "source_voucher_no": source_no,
                "amount": amount,
                "effective_date": native_date,
                "reason": "Invoice submit advance allocation",
                "native_evidence": {
                    "invoice_advance": _row_dict(invoice_row),
                    "voucher_posting_date": voucher.get("posting_date"),
                    "source_row": _row_dict(source_row),
                },
            }
        )
    _replace_evidence(evidence_pairs, evidence_entries, reason="Invoice submit advance allocation")

    _set_permitted_invoice_advance_mutation(
        {
            "invoice": ctx["invoice"],
            "company": doc.get("company"),
            "posting_date": doc.get("posting_date"),
            "expected": expected,
            "advance_total": total_advance,
        }
    )


def on_submit_sales_invoice_settlement(doc, method=None):
    """Clear the one-shot invoice-submit advance mutation context."""
    _clear_invoice_advance_context(doc.get("name"))


def on_cancel_sales_invoice_settlement(doc, method=None):
    """Reverse invoice-scoped advance evidence when the invoice allocation is cancelled."""
    _clear_invoice_advance_context(doc.get("name"))
    if not _is_ipc_invoice_doc(doc):
        return
    _reverse_evidence(invoice=doc.get("name"), reason="IPC Sales Invoice cancelled")


def _journal_account_is_cash(account_info) -> bool:
    return (account_info.get("account_type") or "") in ("Bank", "Cash")


def _journal_account_is_exchange(account_info) -> bool:
    return (account_info.get("account_type") or "") == "Exchange Gain/Loss"


def _je_invoice_accounts(doc) -> list:
    return [
        account
        for account in (doc.get("accounts") or ())
        if (account.get("reference_type") or "") == "Sales Invoice"
    ]


def _je_allocated_to_invoice(doc, invoice_name: str) -> Decimal:
    total = ZERO
    for account in _je_invoice_accounts(doc):
        if (account.get("reference_name") or "") != invoice_name:
            continue
        if _parse_allocation_token(account.get("user_remark"))[1]:
            continue
        total += to_decimal(account.get("credit_in_account_currency")) - to_decimal(
            account.get("debit_in_account_currency")
        )
    return total


def _je_row_document_amount(account, si) -> Decimal:
    """Row amount in the invoice (document) currency.

    A mapped component account is a company account, so its account-currency amount is in
    company currency when a foreign document currency is used.  Native ``debit``/``credit``
    carry the company-currency value that must be divided by the invoice conversion rate.
    """
    account_currency = (account.get("account_currency") or "").strip()
    invoice_currency = (si.get("currency") or "").strip()
    debit_account = to_decimal(account.get("debit_in_account_currency"))
    credit_account = to_decimal(account.get("credit_in_account_currency"))
    if not account_currency or not invoice_currency or account_currency == invoice_currency:
        return debit_account - credit_account
    debit_company = to_decimal(account.get("debit")) or debit_account
    credit_company = to_decimal(account.get("credit")) or credit_account
    return _to_invoice_amount(debit_company - credit_company, si.get("conversion_rate") or 1)


def _validate_posted_journal_entry_update(doc, contexts, user, *, current=False):
    allocated_by_invoice = {
        invoice_name: _je_allocated_to_invoice(doc, invoice_name) / _invoice_amount_factor(ctx["si"])
        for invoice_name, ctx in contexts.items()
    }
    permitted = _get_permitted_invoice_advance_mutation("Journal Entry", doc.get("name"))
    accounts_by_invoice = {
        (row.get("reference_name") or "").strip(): row
        for row in (doc.get("accounts") or ())
        if (row.get("reference_type") or "").strip() == "Sales Invoice"
        and (row.get("reference_name") or "").strip()
    }
    for invoice_name, ctx in contexts.items():
        allocated = allocated_by_invoice.get(invoice_name, ZERO)
        if permitted and permitted.get("invoice") == invoice_name:
            expected = permitted.get("expected", {}).get(("Journal Entry", doc.get("name")))
            if expected is None or abs(allocated - expected) > ctx["tolerance"]:
                frappe.throw(
                    _(
                        "Invoice-submit advance allocation for Journal Entry '{0}' changed outside the validated invoice advance row."
                    ).format(doc.get("name")),
                    frappe.ValidationError,
                )
            _validate_advance_allocation(
                ctx=ctx,
                allocated_amount=allocated,
                posting_date=permitted["posting_date"],
                company=doc.get("company"),
                party_type="Customer",
                party=doc.get("customer") or ctx["si"].get("customer"),
                project=ctx["cert_doc"].get("project"),
                user=user,
                voucher_currency=ctx["si"].get("currency"),
                voucher_type="Journal Entry",
                voucher_name=doc.get("name"),
                current=current,
            )
            continue
        posting_date = _posted_allocation_effective_date(doc, invoice_name, doc.get("company"))
        account = accounts_by_invoice.get(invoice_name)
        # A posted voucher re-validation carries its already-posted allocation against this
        # invoice; the invoice outstanding is net of that amount, so allow it back for the
        # advance path as well.
        old_posted = _posted_invoice_state(invoice_name, doc.get("company"), current=current)[
            "allocated_by_voucher"
        ].get(("Journal Entry", doc.get("name")), ZERO)
        if _document_allocation_basis(
            doc=doc,
            voucher_type="Journal Entry",
            ctx=ctx,
            invoice_name=invoice_name,
            detail=(account.get("name") if account else None),
            amount=allocated,
            current=current,
        ):
            _validate_advance_allocation(
                ctx=ctx,
                allocated_amount=allocated,
                posting_date=posting_date,
                company=doc.get("company"),
                party_type="Customer",
                party=ctx["si"].get("customer"),
                project=ctx["cert_doc"].get("project"),
                user=user,
                voucher_currency=ctx["si"].get("currency"),
                voucher_type="Journal Entry",
                voucher_name=doc.get("name"),
                current=current,
                outstanding_allowance=old_posted,
            )
            continue
        cash, deductions = _je_cash_and_deductions(doc, ctx)
        _validate_invoice_allocation(
            ctx=ctx,
            allocated_amount=allocated,
            cash_amount=cash,
            deductions=deductions,
            posting_date=posting_date,
            company=doc.get("company"),
            party_type="Customer",
            party=ctx["si"].get("customer"),
            project=ctx["cert_doc"].get("project"),
            user=user,
            voucher_currency=ctx["si"].get("currency"),
            exclude_doctype="Journal Entry",
            exclude_name=doc.get("name"),
            current=current,
            outstanding_allowance=old_posted,
            enforce_final_exact=False,
        )


def _je_cash_and_deductions(doc, ctx):
    si = ctx["si"]
    cash = ZERO
    deductions: list[tuple[str, Decimal]] = []
    for account in doc.get("accounts") or ():
        invoice, component = _parse_allocation_token(account.get("user_remark"))
        if invoice and invoice != ctx["invoice"]:
            continue
        if component:
            amount = _je_row_document_amount(account, si)
            if amount > ZERO:
                deductions.append((component, amount))
            continue
        account_info = _account_snapshot(account.get("account")) or {}
        if _journal_account_is_exchange(account_info):
            continue
        if (account.get("reference_type") or "") in ("", None) and (_journal_account_is_cash(account_info)):
            cash += (
                _to_invoice_amount(
                    to_decimal(account.get("debit")) or to_decimal(account.get("debit_in_account_currency")),
                    si.get("conversion_rate") or 1,
                )
                if (account_info.get("account_currency") or "") not in ("", si.get("currency"))
                else to_decimal(account.get("debit_in_account_currency"))
            )
    return cash, deductions


def validate_journal_entry(doc, method=None, *, current=False):
    accounts = list(doc.get("accounts") or ())
    invoice_accounts = _je_invoice_accounts(doc)
    ipc_invoice_names = [
        account.get("reference_name")
        for account in invoice_accounts
        if account.get("reference_name") and _load_ipc_invoice(account.get("reference_name"), current=current)
    ]
    if not ipc_invoice_names:
        return
    user = _enforce_authenticated_active_user()
    contexts = {}
    for invoice_name in ipc_invoice_names:
        ctx = _load_settlement_context(invoice_name, user, current=current)
        if ctx:
            contexts[invoice_name] = ctx
    if not contexts:
        return
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(_("Only Finance can post an IPC settlement Journal Entry."), frappe.PermissionError)

    if _is_posted_voucher_update(doc):
        _validate_posted_journal_entry_update(doc, contexts, user, current=current)
        return

    scoped_invoices = set(contexts)
    _profile, mapping = _load_account_profile(doc.get("company") or "")
    by_invoice: dict[str, dict] = {
        name: {"allocated": ZERO, "cash": ZERO, "deductions": []} for name in scoped_invoices
    }
    for account in accounts:
        if (account.get("reference_type") or "") == "Sales Invoice" and account.get(
            "reference_name"
        ) in by_invoice:
            if _parse_allocation_token(account.get("user_remark"))[1]:
                continue
            invoice_name = account.get("reference_name")
            by_invoice[invoice_name]["allocated"] += (
                to_decimal(account.get("credit_in_account_currency"))
                - to_decimal(account.get("debit_in_account_currency"))
            ) / _invoice_amount_factor(contexts[invoice_name]["si"])

    for account in accounts:
        invoice, component = _parse_allocation_token(account.get("user_remark"))
        if component:
            if invoice and invoice not in scoped_invoices:
                frappe.throw(
                    _("Deduction detail references invoice '{0}' outside this voucher.").format(invoice)
                )
            target = invoice or (next(iter(scoped_invoices)) if len(scoped_invoices) == 1 else None)
            if not target:
                frappe.throw(
                    _(
                        "Mixed-invoice IPC Journal Entries require IPC-INVOICE::<invoice>::IPC-COMPONENT::<component> detail."
                    )
                )
            ctx = contexts[target]
            amount = _je_row_document_amount(account, ctx["si"])
            if amount <= ZERO:
                frappe.throw(
                    _(
                        "Settlement deduction rows must be positive debits; use the correct component direction."
                    )
                )
            _assert_component_account(
                component=component,
                row_account=(account.get("account") or "").strip(),
                mapping=mapping,
                company=doc.get("company") or "",
                voucher_currency=ctx["si"].get("currency"),
                cost_center=(account.get("cost_center") or "").strip(),
                project=(account.get("project") or "").strip(),
                expected_project=ctx["cert_doc"].get("project"),
            )
            by_invoice[target]["deductions"].append((component, amount))
            continue

        account_info = _account_snapshot(account.get("account")) or {}
        if _journal_account_is_exchange(account_info):
            # Native FX row; its accounting role is exchange gain/loss, not a component.
            continue
        if (account.get("reference_type") or "") in ("", None) and to_decimal(
            account.get("debit_in_account_currency")
        ) > ZERO:
            if not _journal_account_is_cash(account_info):
                frappe.throw(
                    _(
                        "Unreferenced debit account '{0}' is not a bank/cash account; label it with a settlement component."
                    ).format(account.get("account"))
                )
            if len(scoped_invoices) != 1:
                frappe.throw(
                    _(
                        "Mixed-invoice IPC Journal Entries must reference each cash account to an invoice or use separate vouchers."
                    )
                )
            target = next(iter(scoped_invoices))
            if (account_info.get("company") or "") != (doc.get("company") or ""):
                frappe.throw(_("Journal Entry cash account belongs to another company."))
            by_invoice[target]["cash"] += (
                _to_invoice_amount(
                    to_decimal(account.get("debit")) or to_decimal(account.get("debit_in_account_currency")),
                    contexts[target]["si"].get("conversion_rate") or 1,
                )
                if (account_info.get("account_currency") or "")
                not in (
                    "",
                    contexts[target]["si"].get("currency"),
                )
                else to_decimal(account.get("debit_in_account_currency"))
            )
            continue
        if (account.get("reference_type") or "") == "Sales Invoice":
            continue
        if (account.get("credit_in_account_currency") or 0) or (
            account.get("debit_in_account_currency") or 0
        ):
            frappe.throw(
                _(
                    "Journal Entry account '{0}' is neither the invoice receivable, a mapped settlement component, nor a bank/cash row."
                ).format(account.get("account"))
            )

    for invoice_name, ctx in contexts.items():
        bucket = by_invoice[invoice_name]
        credit = bucket["allocated"]
        if credit <= ZERO:
            frappe.throw(
                _("IPC Journal Entry must credit the invoice receivable for '{0}'.").format(invoice_name)
            )
        _validate_invoice_allocation(
            ctx=ctx,
            allocated_amount=credit,
            cash_amount=bucket["cash"],
            deductions=bucket["deductions"],
            posting_date=_new_receipt_posting_date(doc),
            company=doc.get("company"),
            party_type="Customer",
            party=next(
                (
                    account.get("party")
                    for account in invoice_accounts
                    if account.get("reference_name") == invoice_name and account.get("party")
                ),
                None,
            ),
            project=ctx["cert_doc"].get("project"),
            user=user,
            exclude_doctype="Journal Entry",
            exclude_name=doc.get("name"),
            current=current,
        )


def before_submit_journal_entry(doc, method=None):
    invoice_names = []
    cert_targets = []
    for account in doc.get("accounts") or ():
        if (account.get("reference_type") or "") != "Sales Invoice":
            continue
        loaded = _load_ipc_invoice(account.get("reference_name"))
        if loaded:
            invoice_names.append(account.get("reference_name"))
            cert_targets.append((loaded[2], loaded[3]))
    if not cert_targets:
        return
    _lock_settlement_documents(invoice_names, cert_targets, [("Journal Entry", doc.get("name"))])
    validate_journal_entry(doc, method=method, current=True)
    user = _enforce_authenticated_active_user()
    contexts = {}
    for invoice_name in invoice_names:
        ctx = _load_settlement_context(invoice_name, user, current=True)
        if ctx:
            contexts[invoice_name] = ctx
    if contexts:
        _persist_voucher_evidence(doc, contexts, "Journal Entry", current=False)


def before_update_after_submit_journal_entry(doc, method=None):
    """Native entry point for a genuinely posted Journal Entry update."""
    invoice_accounts = _je_invoice_accounts(doc)
    if not invoice_accounts:
        return
    ipc_invoice_names = [
        account.get("reference_name")
        for account in invoice_accounts
        if account.get("reference_name") and _load_ipc_invoice(account.get("reference_name"))
    ]
    if not ipc_invoice_names:
        return
    user = _enforce_authenticated_active_user()
    contexts = {}
    for invoice_name in ipc_invoice_names:
        ctx = _load_settlement_context(invoice_name, user)
        if ctx:
            contexts[invoice_name] = ctx
    if not contexts:
        return
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(_("Only Finance can post an IPC settlement Journal Entry."), frappe.PermissionError)
    _lock_settlement_documents(
        list(contexts),
        [(ctx["source_type"], ctx["target_name"]) for ctx in contexts.values()],
        [("Journal Entry", doc.get("name"))],
    )
    for invoice_name in list(contexts):
        reloaded = _load_settlement_context(invoice_name, user, current=True)
        if reloaded:
            contexts[invoice_name] = reloaded
        else:
            contexts.pop(invoice_name, None)
    if not contexts:
        return
    _validate_posted_journal_entry_update(doc, contexts, user, current=True)
    _persist_voucher_evidence(doc, contexts, "Journal Entry", current=True)


# ---------------------------------------------------------------------------
# Payment Reconciliation and Unreconcile Payment guards
# ---------------------------------------------------------------------------


def _reconciliation_invoice_names(doc) -> set[str]:
    names: set[str] = set()
    for row in doc.get("allocation") or ():
        if (row.get("invoice_type") or "") == "Sales Invoice" and row.get("invoice_number"):
            names.add(row.get("invoice_number"))
    return names


def validate_payment_reconciliation(doc, method=None):
    """Gate the real Payment Reconciliation mutation boundary.

    ERPNext's whitelisted ``reconcile`` and the scheduled Process Payment Reconciliation both call
    ``PaymentReconciliation.reconcile_allocations`` directly; the document ``validate`` event is
    never executed for them.  The override class calls this function before delegating to the
    native method.

    Each allocation row is classified from the *voucher's* native pre-mutation state: an
    original advance receipt (posted advance / unallocated funds) consumes approved advance
    recovery, while a voucher already posted against a receivable is current cash.  Treating
    every row as cash both rejected valid advance applications on zero-cash IPCs and allowed a
    second advance voucher to exceed the approved cap.

    Native Payment Reconciliation *adds* (and splits) invoice references; it never replaces the
    earlier allocations of the same voucher/invoice.  The committed ledger, not a voucher-wide
    exclusion, is therefore the prior state.  Only the candidate rows in this document are new.
    """
    invoice_names = _reconciliation_invoice_names(doc)
    if not invoice_names:
        return
    ipc_invoice_names = [invoice_name for invoice_name in invoice_names if _load_ipc_invoice(invoice_name)]
    if not ipc_invoice_names:
        return
    user = _enforce_authenticated_active_user()
    contexts = {}
    for invoice_name in ipc_invoice_names:
        ctx = _load_settlement_context(invoice_name, user)
        if ctx:
            contexts[invoice_name] = ctx
    if not contexts:
        return
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(_("Only Finance can reconcile IPC invoices."), frappe.PermissionError)

    allocation_rows: list[tuple[str, Decimal, str, str, str]] = []
    for row in doc.get("allocation") or ():
        if (row.get("invoice_type") or "") != "Sales Invoice":
            continue
        name = (row.get("invoice_number") or "").strip()
        if not name:
            continue
        allocation_rows.append(
            (
                name,
                to_decimal(row.get("allocated_amount")),
                (row.get("reference_type") or "").strip(),
                (row.get("reference_name") or "").strip(),
                (row.get("reference_row") or "").strip(),
            )
        )
    vouchers = [(voucher_type, voucher_no) for _n, _a, voucher_type, voucher_no, _detail in allocation_rows]
    _lock_settlement_documents(
        list(contexts),
        [(ctx["source_type"], ctx["target_name"]) for ctx in contexts.values()],
        vouchers,
    )

    # Re-read current values under lock; never trust the stale reconciliation grid.
    for invoice_name in list(contexts):
        contexts[invoice_name] = _load_settlement_context(invoice_name, user, current=True)
        _assert_target_scope_and_date(
            ctx=contexts[invoice_name],
            posting_date=nowdate(),
            company=doc.get("company"),
            party_type=doc.get("party_type"),
            party=doc.get("party"),
            project=doc.get("project"),
            user=user,
            voucher_currency=contexts[invoice_name]["si"].get("currency"),
        )

    cash_allocations: dict[str, Decimal] = {}
    advance_allocations: dict[str, Decimal] = {}
    allocation_bases: dict[int, tuple] = {}
    effective_dates: dict[int, object] = {}
    voucher_cache: dict[tuple[str, str], object] = {}
    for index, (invoice_name, amount, voucher_type, voucher_no, detail) in enumerate(allocation_rows):
        basis = None
        if voucher_type in ("Payment Entry", "Journal Entry") and invoice_name in contexts:
            key = (voucher_type, voucher_no)
            if key not in voucher_cache:
                voucher_cache[key] = _fresh_voucher(voucher_type, voucher_no, current=True)
            voucher = voucher_cache[key]
            basis = _reconciliation_allocation_basis(
                ctx=contexts[invoice_name],
                voucher_type=voucher_type,
                voucher_no=voucher_no,
                amount=amount,
                detail=detail,
                current=True,
            )
            if voucher is not None:
                source_row = basis[3] if basis else None
                effective_dates[index] = _native_allocation_effect_date(
                    company=doc.get("company") or contexts[invoice_name]["si"].get("company") or "",
                    invoice_name=invoice_name,
                    voucher_type=voucher_type,
                    voucher_posting_date=voucher.get("posting_date"),
                    reference_row=(
                        source_row
                        if source_row is not None and source_row.get("reconcile_effect_on")
                        else None
                    ),
                    invoice_posting_date=contexts[invoice_name]["si"].get("posting_date"),
                )
        allocation_bases[index] = basis
        if basis:
            advance_allocations[invoice_name] = advance_allocations.get(invoice_name, ZERO) + amount
        else:
            cash_allocations[invoice_name] = cash_allocations.get(invoice_name, ZERO) + amount

    # Every candidate allocation takes the native effective date of its own source row; a
    # backdated allocation must not be counted after Commercial Approval just because the
    # reconciliation itself runs today.
    for index, (invoice_name, _amount, voucher_type, _voucher_no, _detail) in enumerate(allocation_rows):
        if voucher_type not in ("Payment Entry", "Journal Entry") or invoice_name not in contexts:
            continue
        _assert_target_scope_and_date(
            ctx=contexts[invoice_name],
            posting_date=effective_dates.get(index) or nowdate(),
            company=doc.get("company"),
            party_type=doc.get("party_type"),
            party=doc.get("party"),
            project=doc.get("project"),
            user=user,
            voucher_currency=contexts[invoice_name]["si"].get("currency"),
        )

    for invoice_name, ctx in contexts.items():
        tolerance = ctx["tolerance"]
        cash_new = cash_allocations.get(invoice_name, ZERO)
        advance_new = advance_allocations.get(invoice_name, ZERO)
        allocated = cash_new + advance_new
        outstanding = to_decimal(ctx["si"].get("outstanding_amount"))
        if allocated > outstanding + tolerance:
            frappe.throw(
                _("Reconciliation allocation {0} exceeds current invoice outstanding {1}.").format(
                    dec_str(allocated), dec_str(outstanding)
                ),
                frappe.ValidationError,
            )

        state = _posted_invoice_state(invoice_name, doc.get("company"), current=True)
        prior_usage, prior_allocated = _sum_prior_usage(
            invoice_name,
            company=doc.get("company"),
            current=True,
            state=state,
            invoice_conversion_rate=ctx["si"].get("conversion_rate") or 1,
        )
        prior_advance = (
            state.get("advance", ZERO) if state.get("has_any_ledger") else _applied_advance(ctx["si"])
        )
        prior_non_advance = prior_allocated - prior_advance
        prior_cash = prior_non_advance - sum(prior_usage.values(), ZERO)
        if prior_cash < -tolerance:
            frappe.throw(
                _("Prior deductions exceed prior non-advance allocations for invoice '{0}'.").format(
                    invoice_name
                ),
                frappe.ValidationError,
            )
        advance_cap = _advance_cap(ctx["cert_doc"])
        if prior_advance + advance_new > advance_cap + tolerance:
            frappe.throw(
                _(
                    "Reconciliation advance allocation {0} exceeds approved advance recovery {1} after posted advance {2}."
                ).format(dec_str(advance_new), dec_str(advance_cap), dec_str(prior_advance)),
                frappe.ValidationError,
            )
        approved_net = to_decimal(ctx["cert_doc"].get("approved_net_payable"))
        if prior_cash + cash_new > approved_net + tolerance:
            frappe.throw(
                _("Reconciliation cash allocation {0} exceeds remaining approved net payable {1}.").format(
                    dec_str(cash_new), dec_str(approved_net - prior_cash)
                ),
                frappe.ValidationError,
            )
        grand_total = to_decimal(ctx["si"].get("grand_total"))
        if prior_advance + prior_non_advance + allocated > grand_total + tolerance:
            frappe.throw(
                _("Cumulative reconciliation exceeds the invoice grand total for '{0}'.").format(
                    invoice_name
                ),
                frappe.ValidationError,
            )

        # A reconciliation that clears the receivable must leave exactly the approved cash and
        # advance positions and exactly settle every approved component.
        if abs(outstanding - allocated) <= tolerance:
            if abs((prior_cash + cash_new) - approved_net) > tolerance:
                frappe.throw(
                    _(
                        "Final reconciliation must clear approved net payable exactly: cash {0} vs approved {1}."
                    ).format(dec_str(prior_cash + cash_new), dec_str(approved_net)),
                    frappe.ValidationError,
                )
            if abs((prior_advance + advance_new) - advance_cap) > tolerance:
                frappe.throw(
                    _(
                        "Final reconciliation must apply approved advance exactly: applied {0} vs approved {1}."
                    ).format(dec_str(prior_advance + advance_new), dec_str(advance_cap)),
                    frappe.ValidationError,
                )
            for component, cap in _component_caps(ctx["cert_doc"], ctx["precision"]).items():
                settled = prior_usage.get(component, ZERO)
                if abs(settled - cap) > tolerance:
                    frappe.throw(
                        _(
                            "Final reconciliation must clear component '{0}' exactly: settled {1} vs approved {2}."
                        ).format(component, dec_str(settled), dec_str(cap)),
                        frappe.ValidationError,
                    )

    evidence_entries = []
    reconciliation_name = (doc.get("name") or "").strip() or "unsaved"
    for index, (invoice_name, amount, voucher_type, voucher_no, detail) in enumerate(allocation_rows):
        if invoice_name not in contexts or voucher_type not in ("Payment Entry", "Journal Entry"):
            continue
        ctx = contexts[invoice_name]
        basis = allocation_bases.get(index)
        classification, source_type, source_no, source_row = basis if basis else (BASIS_CASH, "", "", None)
        voucher = voucher_cache.get((voucher_type, voucher_no))
        effective_date = effective_dates.get(index) or _native_allocation_effect_date(
            company=doc.get("company") or ctx["si"].get("company") or "",
            invoice_name=invoice_name,
            voucher_type=voucher_type,
            voucher_posting_date=(voucher.get("posting_date") if voucher else None),
            reference_row=(
                source_row if source_row is not None and source_row.get("reconcile_effect_on") else None
            ),
            invoice_posting_date=ctx["si"].get("posting_date"),
        )
        # Native reconciliation appends a reference row; it never reuses the source row.  The
        # pre-mutation remaining amount (or the exact source row's remaining allocation) plus
        # the per-attempt component keeps two genuine equal-amount partial allocations distinct,
        # while a retry of this exact document stays idempotent.
        if detail:
            key_source = detail
            if source_row is not None and source_row.get("allocated_amount") is not None:
                key_source = f"{detail}:{_amount_key(source_row.get('allocated_amount'))}"
        else:
            key_source = f"unallocated:{_amount_key(voucher.get('unallocated_amount') if voucher else None)}"
        allocation_key = f"{key_source}|{reconciliation_name}|{index}"
        evidence_entries.append(
            {
                "invoice": invoice_name,
                "company": doc.get("company") or ctx["si"].get("company"),
                "voucher_type": voucher_type,
                "voucher_no": voucher_no,
                "voucher_detail_no": detail,
                "allocation_key": allocation_key,
                "classification": classification,
                "source_voucher_type": source_type,
                "source_voucher_no": source_no,
                "amount": abs(amount),
                "effective_date": effective_date,
                "reason": "Payment Reconciliation allocation",
                "native_evidence": {
                    "payment_reconciliation": doc.get("name"),
                    "voucher_posting_date": voucher.get("posting_date") if voucher else None,
                    "source_row": _row_dict(source_row),
                },
            }
        )
    _append_evidence(evidence_entries)


def validate_unreconcile_payment(doc, method=None):
    """Gate native reference removal for an IPC invoice before Unreconcile Payment submits."""
    invoice_names = {
        row.get("reference_name")
        for row in (doc.get("allocations") or ())
        if (row.get("reference_doctype") or "") == "Sales Invoice" and row.get("reference_name")
    }
    if not invoice_names:
        return
    ipc_invoice_names = [invoice_name for invoice_name in invoice_names if _load_ipc_invoice(invoice_name)]
    if not ipc_invoice_names:
        return
    user = _enforce_authenticated_active_user()
    contexts = {}
    for invoice_name in ipc_invoice_names:
        ctx = _load_settlement_context(invoice_name, user)
        if ctx:
            contexts[invoice_name] = ctx
    if not contexts:
        return
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(_("Only Finance can unreconcile IPC invoices."), frappe.PermissionError)
    _lock_settlement_documents(
        list(contexts),
        [(ctx["source_type"], ctx["target_name"]) for ctx in contexts.values()],
        [((doc.get("voucher_type") or "").strip(), (doc.get("voucher_no") or "").strip())],
    )
    for invoice_name in list(contexts):
        contexts[invoice_name] = _load_settlement_context(invoice_name, user, current=True)
    for invoice_name, ctx in contexts.items():
        _assert_target_scope_and_date(
            ctx=ctx,
            posting_date=nowdate(),
            company=doc.get("company") or ctx["si"].get("company"),
            party_type="Customer",
            party=ctx["si"].get("customer"),
            project=ctx["si"].get("project"),
            user=user,
            voucher_currency=ctx["si"].get("currency"),
        )
    voucher_type = (doc.get("voucher_type") or "").strip()
    voucher_no = (doc.get("voucher_no") or "").strip()
    for invoice_name in contexts:
        _reverse_evidence(
            invoice=invoice_name,
            voucher_type=voucher_type,
            voucher_no=voucher_no,
            reason="Unreconciled IPC allocation",
        )


def validate_settlement_cancellation(doc, method=None):
    """Gate cancellation of a submitted Payment Entry / Journal Entry holding IPC allocations."""
    doctype = doc.get("doctype") or ""
    if doctype == "Payment Entry":
        references = [
            ref
            for ref in (doc.get("references") or ())
            if (ref.get("reference_doctype") or "") == "Sales Invoice"
        ]
    elif doctype == "Journal Entry":
        references = [
            account
            for account in (doc.get("accounts") or ())
            if (account.get("reference_type") or "") == "Sales Invoice"
        ]
    else:
        return
    if not references:
        return
    ipc_invoice_names = [
        ref.get("reference_name")
        for ref in references
        if ref.get("reference_name") and _load_ipc_invoice(ref.get("reference_name"))
    ]
    if not ipc_invoice_names:
        return
    user = _enforce_authenticated_active_user()
    contexts = {}
    for invoice_name in ipc_invoice_names:
        ctx = _load_settlement_context(invoice_name, user)
        if ctx:
            contexts[invoice_name] = ctx
    if not contexts:
        return
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(_("Only Finance can cancel an IPC settlement voucher."), frappe.PermissionError)
    _lock_settlement_documents(
        list(contexts),
        [(ctx["source_type"], ctx["target_name"]) for ctx in contexts.values()],
        [(doctype, doc.get("name"))],
    )
    for invoice_name in list(contexts):
        contexts[invoice_name] = _load_settlement_context(invoice_name, user, current=True)
    for invoice_name, ctx in contexts.items():
        _assert_target_scope_and_date(
            ctx=ctx,
            posting_date=nowdate(),
            company=doc.get("company") or ctx["si"].get("company"),
            party_type="Customer",
            party=ctx["si"].get("customer"),
            project=ctx["si"].get("project"),
            user=user,
            voucher_currency=ctx["si"].get("currency"),
        )
    _reverse_evidence(
        voucher_type=doctype,
        voucher_no=(doc.get("name") or "").strip(),
        reason="IPC settlement voucher cancelled",
    )


def get_ipc_settlement_requirements(invoice_name: str) -> dict:
    """Finance-only read of approved settlement caps for one IPC Sales Invoice."""
    user = _enforce_authenticated_active_user()
    if not _has_explicit_role(user, FINANCE_VERIFIER_ROLES):
        frappe.throw(_("Only Finance can inspect IPC settlement requirements."), frappe.PermissionError)
    ctx = _load_settlement_context(invoice_name, user)
    if not ctx:
        frappe.throw(_("Sales Invoice '{0}' is not an IPC invoice.").format(invoice_name))
    cert_doc = ctx["cert_doc"]
    si = ctx["si"]
    caps = _component_caps(cert_doc, ctx["precision"])
    prior_usage, prior_allocated = _sum_prior_usage(invoice_name)
    invoice_advance = _applied_advance(si)
    return {
        "invoice": invoice_name,
        "certificate_type": ctx["source_type"],
        "certificate": ctx["target_name"],
        "currency": cert_doc.get("currency"),
        "approval_date": str(getdate(cert_doc.get("commercial_approval_time"))),
        "grand_total": dec_str(to_decimal(si.get("grand_total"))),
        "outstanding_amount": dec_str(to_decimal(si.get("outstanding_amount"))),
        "advance_recovery_cap": dec_str(_advance_cap(cert_doc)),
        "advance_applied": dec_str(invoice_advance),
        "prior_settled_amount": dec_str(prior_allocated),
        "component_caps": {key: dec_str(value) for key, value in sorted(caps.items())},
        "component_used": {key: dec_str(value) for key, value in sorted(prior_usage.items())},
        "finance_verified_by": cert_doc.get("finance_verified_by"),
        "finance_verification_hash": cert_doc.get("finance_verification_hash"),
    }
