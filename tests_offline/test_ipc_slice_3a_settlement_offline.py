"""Slice 3A settlement regression: real lifecycle values, native boundaries and attribution."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import sys
import types
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
APP_ROOT = HERE.parent
VENDOR_ERPNEXT_ROOT = Path(os.environ.get("ERPNEXT_APP_ROOT", APP_ROOT.parent / "erpnext"))
_spec = importlib.util.spec_from_file_location(
    "slice2c_settlement_harness", HERE / "test_ipc_slice_2c_offline.py"
)
slice2c = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(slice2c)

_slice2c_runtime = slice2c._slice2c_runtime
_seed_standalone = slice2c._seed_standalone_boq_and_ipc1
_seed_contract = slice2c._seed_contract_boq_and_ipcc1
_DictObj = slice2c._DictObj

ACCOUNT_PROFILE = "IPC Financial Account Profile"


def _load_settlement(rt):
    module = slice2c._load_pure_module(
        "construction.services.ipc_settlement", "construction/services/ipc_settlement.py"
    )
    rt.ipc_settlement = module
    return module


def _finance_verify(rt, doctype, name):
    previous = rt.frappe.session.user
    rt.frappe.session.user = "finance@test.local"
    try:
        return rt.ipc_service.verify_ipc_finance(doctype, name)
    finally:
        rt.frappe.session.user = previous


def _seed_settlement_accounts(rt, *, company="NM Contracting", currency="EGP"):
    env = rt.env
    accounts = {
        "VAT Withheld": ("VAT Withheld Payable", "Tax"),
        "Tax Withholding": ("WHT Receivable", "Receivable"),
        "Initial Retention": ("Initial Retention Receivable", "Receivable"),
        "Final Retention": ("Final Retention Receivable", "Receivable"),
        "Insurance / Social Insurance": ("Social Insurance Payable", "Payable"),
        "Penalty / Liquidated Damages": ("Penalty Expense", "Expense Account"),
        "Other Deductions / Additions": ("Utility Backcharge Recovery", "Expense Account"),
        "Commercial Adjustment": ("Commercial Adjustment Expense", "Expense Account"),
        "Tax Adjustment / Reference": ("Tax Adjustment Clearing", "Tax"),
    }
    for _component, (account, account_type) in accounts.items():
        env.insert_raw(
            "Account",
            {
                "name": account,
                "company": company,
                "account_currency": currency,
                "account_type": account_type,
                "is_group": 0,
            },
        )
    env.insert_raw(
        "Account",
        {
            "name": "Cash",
            "company": company,
            "account_currency": currency,
            "account_type": "Cash",
            "is_group": 0,
        },
    )
    env.insert_raw(
        "Account",
        {
            "name": "FX Gain Loss",
            "company": company,
            "account_currency": currency,
            "account_type": "Exchange Gain/Loss",
            "is_group": 0,
        },
    )
    env.insert_raw(
        "Account",
        {
            "name": "Foreign Currency Retention",
            "company": company,
            "account_currency": "USD",
            "account_type": "Receivable",
            "is_group": 0,
        },
    )
    profile = env.insert_raw(
        ACCOUNT_PROFILE,
        {
            "name": f"IPC-ACC-{company}",
            "company": company,
            "status": "Approved",
            "company_currency": currency,
            "approved_by": "finance@test.local",
            "approved_on": "2026-03-01 10:00:00",
            "accounts": [
                {"component_type": component, "account": account}
                for component, (account, _account_type) in accounts.items()
            ],
        },
    )
    return {component: account for component, (account, _t) in accounts.items()}, profile


def _bridge_totals(rt, doc):
    return rt.ipc_bridge.compute_ipc_invoice_bridge_totals(doc.financial_summary or ())


def _make_ipc_si(rt, doc, *, posting_date="2026-04-02", advance=None, name=None):
    totals = _bridge_totals(rt, doc)
    grand = Decimal(str(totals["expected_invoice_grand_total"]))
    advance_amount = Decimal(str(totals["advance_recovery"] if advance is None else advance))
    data = {
        "doctype": "Sales Invoice",
        "posting_date": posting_date,
        "company": doc.company,
        "customer": doc.customer,
        "currency": doc.currency,
        "project": doc.project,
        "grand_total": str(grand),
        "net_total": str(totals["expected_invoice_net_before_vat"]),
        "total_taxes_and_charges": str(totals["vat_added"]),
        "disable_rounded_total": 1,
        "is_ipc_invoice": 1,
        "outstanding_amount": str(grand - advance_amount),
        "total_advance": str(advance_amount),
        "items": [
            {
                "item_code": "IPC-CONTRACT-WORKS",
                "qty": 1,
                "rate": str(totals["expected_invoice_net_before_vat"]),
                "amount": str(totals["expected_invoice_net_before_vat"]),
            }
        ],
        "ipc_summary": [
            {
                "source_certificate_type": doc.doctype,
                **(
                    {"ipc_contract_certificate": doc.name}
                    if doc.doctype == "IPC Contract Certificate"
                    else {"ipc_calculation": doc.name}
                ),
            }
        ],
    }
    if name:
        data["name"] = name
    si = rt.frappe.get_doc(data)
    si.insert()
    si.submit()
    if advance_amount > Decimal("0"):
        # Native Sales Invoice submit applies the advance and appends a reference on the advance
        # voucher.  Simulate that posted allocation so settlement sees the real native evidence.
        _advance_reference(rt, si, advance_amount, name=f"PE-ADV-{si.name}")
    return si


def _native_allocation_date(si, posting_date, allocation_date=None):
    """Native effective date under the seeded company's 'Oldest Of Invoice Or Advance'."""
    if allocation_date:
        return allocation_date
    from datetime import date

    invoice_day = date.fromisoformat(str(si.posting_date)[:10])
    advance_day = date.fromisoformat(str(posting_date)[:10])
    return (invoice_day if invoice_day > advance_day else advance_day).isoformat()


def _advance_reference(
    rt,
    si,
    amount,
    *,
    posting_date="2026-02-01",
    name="PE-ADV-1",
    allocation_date=None,
    source_type="Sales Order",
    source_no="SO-EARLY",
):
    """Seed the committed native advance state for an invoice.

    Mirrors installed ERPNext after an order-backed advance is applied to an invoice:

    * the Payment Entry keeps a reference row for the advance source and gains a reference
      row for the invoice carrying ``advance_voucher_type``/``advance_voucher_no`` and
      ``reconcile_effect_on``;
    * the Sales Invoice keeps its native ``advances`` row;
    * the Payment Ledger Entry against the invoice names the invoice reference row in
      ``voucher_detail_no``;
    * the Advance Payment Ledger Entry points at the *source* (normally a Sales Order), not
      the invoice, and has no posting date or detail column.
    """
    if Decimal(str(amount)) == Decimal("0"):
        return None
    allocation_on = _native_allocation_date(si, posting_date, allocation_date)
    source_row = f"{name}-SOURCE"
    invoice_row = f"{name}-INV"
    references = [
        {
            "name": source_row,
            "reference_doctype": source_type,
            "reference_name": source_no,
            "allocated_amount": "0",
        },
        {
            "name": invoice_row,
            "reference_doctype": "Sales Invoice",
            "reference_name": si.name,
            "allocated_amount": str(amount),
            "reconcile_effect_on": allocation_on,
            "advance_voucher_type": source_type,
            "advance_voucher_no": source_no,
        },
    ]
    rt.env.insert_raw(
        "Payment Entry",
        {
            "name": name,
            "docstatus": 1,
            "posting_date": posting_date,
            "company": si.company,
            "party_type": "Customer",
            "party": si.customer,
            "project": si.project,
            "paid_amount": "0",
            "unallocated_amount": "0",
            "book_advance_payments_in_separate_party_account": 0,
            "paid_from_account_currency": si.currency,
            "references": references,
            "deductions": [],
        },
    )
    invoice = rt.env.tables["Sales Invoice"][si.name]
    invoice.setdefault("advances", []).append(
        {
            "name": f"{name}-SIA",
            "idx": len(invoice.get("advances") or ()) + 1,
            "parent": si.name,
            "parenttype": "Sales Invoice",
            "parentfield": "advances",
            "reference_type": "Payment Entry",
            "reference_name": name,
            "reference_row": source_row,
            "advance_amount": str(amount),
            "allocated_amount": str(amount),
        }
    )
    if hasattr(si, "set"):
        si.set("advances", invoice["advances"])
    rt.env.insert_raw(
        "Payment Ledger Entry",
        {
            "name": f"PLE-ADV-{name}-{si.name}",
            "company": si.company,
            "voucher_type": "Payment Entry",
            "voucher_no": name,
            "voucher_detail_no": invoice_row,
            "against_voucher_type": "Sales Invoice",
            "against_voucher_no": si.name,
            "posting_date": allocation_on,
            "amount": str(-Decimal(str(amount))),
            "amount_in_account_currency": str(-Decimal(str(amount))),
            "delinked": 0,
        },
    )
    rt.env.insert_raw(
        "Advance Payment Ledger Entry",
        {
            "name": f"APLE-ADV-{name}-{si.name}",
            "company": si.company,
            "voucher_type": "Payment Entry",
            "voucher_no": name,
            "against_voucher_type": source_type,
            "against_voucher_no": source_no,
            "amount": str(amount),
            "currency": si.currency,
            "event": "Adjustment",
            "delinked": 0,
        },
    )
    return name


def _ded(amount, component, account, *, invoice=None):
    description = f"IPC-COMPONENT::{component}"
    if invoice:
        description = f"IPC-INVOICE::{invoice}::IPC-COMPONENT::{component}"
    return _DictObj(
        {
            "is_exchange_gain_loss": 0,
            "amount": str(amount),
            "account": account,
            "description": description,
        }
    )


def _pe(
    *,
    name,
    references,
    deductions,
    posting_date="2026-04-02",
    currency="EGP",
    docstatus=0,
):
    return _DictObj(
        {
            "doctype": "Payment Entry",
            "name": name,
            "docstatus": docstatus,
            "posting_date": posting_date,
            "company": "NM Contracting",
            "party_type": "Customer",
            "party": "NUCA Client",
            "project": "PROJ-NM",
            "paid_amount": "0",
            "paid_from_account_currency": currency,
            "references": [
                _DictObj(
                    {
                        "reference_doctype": "Sales Invoice",
                        "reference_name": invoice,
                        "allocated_amount": str(amount),
                    }
                )
                for invoice, amount in references
            ],
            "deductions": deductions,
        }
    )


def _full_deductions(settlement, cert, account_map, *, invoice=None):
    caps = settlement._component_caps(cert, 2)
    return [
        _ded(amount, component, account_map[component], invoice=invoice) for component, amount in caps.items()
    ]


def _prepare_zero_cash_advance_ipc(rt, *, advance="12000"):
    """Approve an IPC whose whole payable is advance recovery (zero remaining cash)."""
    _seed_standalone(rt)
    return _prepare_zero_cash_advance_ipc_at(rt, seq=2, advance=advance, period_qty="12")


def _prepare_zero_cash_advance_ipc_at(rt, *, seq, advance, period_qty, start="2026-03-01", end="2026-03-31"):
    """Approve an additional IPC whose whole payable is advance recovery.

    ``_seed_standalone`` must already have seeded the BOQ/certificate baseline.
    """
    ipc = _prepare_next_ipc(rt, seq=seq, period_qty=period_qty, start=start, end=end)
    rt.ipc_service.submit_ipc_for_certification(ipc.name)
    _finance_verify(rt, "IPC Calculation", ipc.name)
    rt.frappe.session.user = "pm@test.local"
    ipc = rt.ipc_service.record_consultant_certification(
        ipc.name,
        summary_overrides=[
            {
                "component_type": "Advance Recovery",
                "owner_certified_amount": str(advance),
                "approved_amount": str(advance),
            }
        ],
        net_override_reason_code="CONTRACT_DEDUCTIONS",
        net_override_reason="Advance covers the whole payable",
    )
    rt.frappe.session.user = "comm@test.local"
    _finance_verify(rt, "IPC Calculation", ipc.name)
    return rt.ipc_service.approve_ipc_commercial(ipc.name)


def _unallocated_advance_pe(rt, si, amount, *, name, posting_date="2026-02-01"):
    """A plain unallocated receipt.

    Installed ERPNext includes it in ``Sales Invoice.get_advance_entries`` because
    ``unallocated_amount > 0`` even though it has no order reference, no APLE row and no
    invoice reference yet.  Applying it later through Payment Reconciliation is the native
    path this fixture protects.
    """
    return rt.env.insert_raw(
        "Payment Entry",
        {
            "name": name,
            "docstatus": 1,
            "posting_date": posting_date,
            "company": si.company,
            "party_type": "Customer",
            "party": si.customer,
            "project": si.project,
            "paid_amount": str(amount),
            "unallocated_amount": str(amount),
            "book_advance_payments_in_separate_party_account": 0,
            "paid_from_account_currency": si.currency,
            "references": [],
            "deductions": [],
        },
    )


def _order_advance_pe(rt, si, amount, *, name, posting_date="2026-02-01", source_no="SO-EARLY"):
    """An advance receipt posted against a Sales Order, with its native APLE Submit row."""
    rt.env.insert_raw(
        "Payment Entry",
        {
            "name": name,
            "docstatus": 1,
            "posting_date": posting_date,
            "company": si.company,
            "party_type": "Customer",
            "party": si.customer,
            "project": si.project,
            "paid_amount": str(amount),
            "unallocated_amount": "0",
            "book_advance_payments_in_separate_party_account": 0,
            "paid_from_account_currency": si.currency,
            "references": [
                {
                    "name": f"{name}-SO",
                    "reference_doctype": "Sales Order",
                    "reference_name": source_no,
                    "allocated_amount": str(amount),
                }
            ],
            "deductions": [],
        },
    )
    rt.env.insert_raw(
        "Advance Payment Ledger Entry",
        {
            "name": f"APLE-SUBMIT-{name}",
            "company": si.company,
            "voucher_type": "Payment Entry",
            "voucher_no": name,
            "against_voucher_type": "Sales Order",
            "against_voucher_no": source_no,
            "amount": str(amount),
            "currency": si.currency,
            "event": "Submit",
            "delinked": 0,
        },
    )
    return rt.env.tables["Payment Entry"][name]


def _raw_sales_invoice(
    rt,
    name,
    *,
    company="NM Contracting",
    customer="NUCA Client",
    project="PROJ-NM",
    currency="EGP",
    posting_date="2026-04-02",
    total_advance="0",
    is_ipc_invoice=0,
):
    return rt.env.insert_raw(
        "Sales Invoice",
        {
            "name": name,
            "docstatus": 1,
            "company": company,
            "customer": customer,
            "project": project,
            "currency": currency,
            "conversion_rate": "1",
            "posting_date": posting_date,
            "grand_total": "10000",
            "base_grand_total": "10000",
            "outstanding_amount": "10000",
            "total_advance": total_advance,
            "debit_to": "Debtors",
            "is_ipc_invoice": is_ipc_invoice,
            "active_ipc_lock": None,
        },
    )


def _je_for_invoice(settlement, si, cert, account_map, *, posting_date, name="JE-IPC"):
    caps = settlement._component_caps(cert, 2)
    net = Decimal(str(cert.approved_net_payable))
    accounts = [
        _DictObj(
            {
                "account": account_map[component],
                "reference_type": "",
                "reference_name": "",
                "debit_in_account_currency": str(amount),
                "credit_in_account_currency": "0",
                "party": "",
                "project": "",
                "cost_center": "",
                "user_remark": f"IPC-COMPONENT::{component}",
            }
        )
        for component, amount in caps.items()
    ]
    accounts.append(
        _DictObj(
            {
                "account": "Cash",
                "reference_type": "",
                "reference_name": "",
                "debit_in_account_currency": str(net),
                "credit_in_account_currency": "0",
                "party": "",
                "project": "",
                "cost_center": "",
                "user_remark": "",
            }
        )
    )
    accounts.append(
        _DictObj(
            {
                "account": "WHT Receivable",
                "reference_type": "Sales Invoice",
                "reference_name": si.name,
                "debit_in_account_currency": "0",
                "credit_in_account_currency": str(Decimal(str(si.outstanding_amount))),
                "party": si.customer,
                "project": si.project,
                "cost_center": "",
                "user_remark": "",
            }
        )
    )
    return _DictObj(
        {
            "doctype": "Journal Entry",
            "name": name,
            "docstatus": 0,
            "posting_date": posting_date,
            "company": si.company,
            "accounts": accounts,
        }
    )


def _prepare_next_ipc(rt, *, seq, period_qty, start="2026-03-01", end="2026-03-31"):
    env = rt.env
    env.insert_raw(
        "Progress Measurement",
        {
            "name": f"PM-ST-{seq}",
            "boq_header": "BOQ-ST",
            "project": "PROJ-NM",
            "status": "Accepted",
            "measurement_type": "Period Measurement",
            "measurement_date": end,
            "period_cutoff_date": end,
            "qs_accepted_on": f"{end} 10:00:00",
            "lines": [
                {
                    "name": f"PM-ST-{seq}-L1",
                    "boq_item": "ITEM-ST-1",
                    "period_qty_delta": period_qty,
                    "location_ref": "Zone A",
                }
            ],
        },
    )
    rt.frappe.session.user = "qs@test.local"
    return rt.ipc_service.prepare_ipc_calculation("BOQ-ST", start, end, cutoff_date=end)


class TestSlice3ASettlementLifecycle(unittest.TestCase):
    def test_submitted_invoice_settles_standalone_and_contract_then_cancel_reissue(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            account_map, _profile = _seed_settlement_accounts(rt)
            ipc1 = _seed_standalone(rt)["ipc1"]
            rt.frappe.session.user = "finance@test.local"
            si = _make_ipc_si(rt, ipc1)
            cert = rt.frappe.get_doc("IPC Calculation", ipc1.name)
            self.assertEqual(cert.invoicing_status, "Invoiced")
            self.assertEqual(cert.linked_sales_invoice, si.name)

            outstanding = Decimal(str(si.outstanding_amount))
            cash = Decimal(str(ipc1.approved_net_payable))
            pe = _pe(
                name="PE-IPC-STD",
                references=[(si.name, outstanding)],
                deductions=_full_deductions(settlement, cert, account_map),
            )
            # The previous implementation rejected this because the certificate is 'Invoiced'.
            settlement.validate_payment_entry(pe)

            si.ipc_cancellation_reason = "Cancelled for reissue regression"
            rt.frappe.session.user = "finance@test.local"
            si.cancel()
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.validate_payment_entry(pe)

            reissued = _make_ipc_si(rt, ipc1)
            reissued_cert = rt.frappe.get_doc("IPC Calculation", ipc1.name)
            self.assertEqual(reissued_cert.invoicing_status, "Invoiced")
            self.assertEqual(reissued_cert.linked_sales_invoice, reissued.name)
            settlement.validate_payment_entry(
                _pe(
                    name="PE-IPC-STD-R2",
                    references=[(reissued.name, Decimal(str(reissued.outstanding_amount)))],
                    deductions=_full_deductions(settlement, reissued_cert, account_map),
                )
            )

            # Contract-certificate path through the same real lifecycle.
            rt2 = rt
            cert1 = _seed_contract(rt2)["ipcc1"]
            rt2.frappe.session.user = "finance@test.local"
            contract_si = _make_ipc_si(rt2, cert1)
            contract_cert = rt2.frappe.get_doc("IPC Contract Certificate", cert1.name)
            self.assertEqual(contract_cert.invoicing_status, "Invoiced")
            settlement.validate_payment_entry(
                _pe(
                    name="PE-IPC-CERT",
                    references=[(contract_si.name, Decimal(str(contract_si.outstanding_amount)))],
                    deductions=_full_deductions(settlement, contract_cert, account_map),
                )
            )

    def test_mixed_ordinary_and_repeated_references_use_per_invoice_attribution(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            account_map, _profile = _seed_settlement_accounts(rt)
            ipc1 = _seed_standalone(rt)["ipc1"]
            rt.frappe.session.user = "finance@test.local"
            si = _make_ipc_si(rt, ipc1)
            rt.env.insert_raw(
                "Sales Invoice",
                {
                    "name": "SI-ORD-1",
                    "docstatus": 1,
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "project": "PROJ-NM",
                    "grand_total": "500",
                    "outstanding_amount": "500",
                },
            )

            # Repeated IPC references are aggregated; the ordinary invoice gets its own deduction.
            mixed = _pe(
                name="PE-MIXED",
                references=[(si.name, "60"), ("SI-ORD-1", "50"), (si.name, "100")],
                deductions=[
                    _ded("10", "VAT Withheld", account_map["VAT Withheld"], invoice=si.name),
                    _ded("5", "Initial Retention", account_map["Initial Retention"], invoice="SI-ORD-1"),
                ],
            )
            settlement.validate_payment_entry(mixed)

            # Unkeyed component rows in a mixed voucher are ambiguous and must not consume the
            # whole voucher's cash/deductions.
            ambiguous = _pe(
                name="PE-AMBIGUOUS",
                references=[(si.name, "160"), ("SI-ORD-1", "50")],
                deductions=[_ded("10", "VAT Withheld", account_map["VAT Withheld"])],
            )
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.validate_payment_entry(ambiguous)

            # A wrong account cannot be substantiated by the token/name alone.
            wrong_account = _pe(
                name="PE-WRONG-ACCOUNT",
                references=[(si.name, "160")],
                deductions=[_ded("10", "VAT Withheld", "Initial Retention Receivable")],
            )
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.validate_payment_entry(wrong_account)

            # Currency-incompatible approved account is rejected even when the name matches.
            profile = rt.frappe.get_doc(ACCOUNT_PROFILE, "IPC-ACC-NM Contracting")
            for row in profile.accounts:
                if row.component_type == "VAT Withheld":
                    row.account = "Foreign Currency Retention"
            profile.status = "Approved"
            profile.save(ignore_permissions=True)
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.validate_payment_entry(
                    _pe(
                        name="PE-CURRENCY-ACCOUNT",
                        references=[(si.name, "160")],
                        deductions=[_ded("10", "VAT Withheld", "Foreign Currency Retention")],
                    )
                )

            # Restore mapping and check repeated prior references aggregate in the read model.
            profile.accounts[0].account = account_map["VAT Withheld"]
            profile.save(ignore_permissions=True)
            rt.env.insert_raw(
                "Payment Entry",
                {
                    "name": "PE-PRIOR-REPEATED",
                    "docstatus": 1,
                    "posting_date": "2026-04-02",
                    "company": "NM Contracting",
                    "party_type": "Customer",
                    "party": "NUCA Client",
                    "project": "PROJ-NM",
                    "paid_amount": "45",
                    "references": [
                        {
                            "reference_doctype": "Sales Invoice",
                            "reference_name": si.name,
                            "allocated_amount": "30",
                        },
                        {
                            "reference_doctype": "Sales Invoice",
                            "reference_name": si.name,
                            "allocated_amount": "20",
                        },
                    ],
                    "deductions": [
                        {
                            "is_exchange_gain_loss": 0,
                            "amount": "5",
                            "account": account_map["VAT Withheld"],
                            "description": f"IPC-INVOICE::{si.name}::IPC-COMPONENT::VAT Withheld",
                        }
                    ],
                },
            )
            requirements = settlement.get_ipc_settlement_requirements(si.name)
            self.assertEqual(Decimal(requirements["prior_settled_amount"]), Decimal("3050"))
            self.assertEqual(Decimal(requirements["component_used"]["VAT Withheld"]), Decimal("5"))

    def test_advance_uses_native_allocation_once_with_effective_allocation_date(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            account_map, _profile = _seed_settlement_accounts(rt)
            ipc1 = _seed_standalone(rt)["ipc1"]
            rt.frappe.session.user = "finance@test.local"
            si = _make_ipc_si(rt, ipc1)
            advance = Decimal(str(si.total_advance))
            self.assertGreater(advance, 0)
            advance_pe_name = f"PE-ADV-{si.name}"

            outstanding = Decimal(str(si.outstanding_amount))
            cash = Decimal(str(ipc1.approved_net_payable))
            final_pe = _pe(
                name="PE-AFTER-ADVANCE",
                references=[(si.name, outstanding)],
                deductions=_full_deductions(settlement, ipc1, account_map),
            )
            # Counting the earlier advance again as cash would exceed approved net payable.
            settlement.validate_payment_entry(final_pe)

            # A genuinely posted voucher update runs ``before_update_after_submit``, not
            # ``validate``.  The allocation takes the native effective date (here the later
            # invoice date under the seeded company's 'Oldest Of Invoice Or Advance'), not the
            # earlier original receipt date.
            allocation_mutation = _pe(
                name=advance_pe_name,
                docstatus=1,
                posting_date="2026-02-01",
                references=[(si.name, advance)],
                deductions=[],
            )
            allocation_mutation._action = "update_after_submit"
            allocation_mutation._doc_before_save = _DictObj({"name": advance_pe_name, "docstatus": 1})
            settlement.before_update_after_submit_payment_entry(allocation_mutation)
            over_advance = _pe(
                name=advance_pe_name,
                docstatus=1,
                posting_date="2026-02-01",
                references=[(si.name, advance + Decimal("1"))],
                deductions=[],
            )
            over_advance._action = "update_after_submit"
            over_advance._doc_before_save = _DictObj({"name": advance_pe_name, "docstatus": 1})
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.before_update_after_submit_payment_entry(over_advance)

            # Unreconcile is a Finance-only native removal boundary.
            unreconcile = _DictObj(
                {
                    "doctype": "Unreconcile Payment",
                    "name": "UR-1",
                    "company": "NM Contracting",
                    "voucher_type": "Payment Entry",
                    "voucher_no": advance_pe_name,
                    "allocations": [
                        _DictObj(
                            {
                                "reference_doctype": "Sales Invoice",
                                "reference_name": si.name,
                                "allocated_amount": str(advance),
                            }
                        )
                    ],
                }
            )
            settlement.validate_unreconcile_payment(unreconcile)
            rt.frappe.session.user = "qs@test.local"
            with self.assertRaises(rt.frappe.PermissionError):
                settlement.validate_unreconcile_payment(unreconcile)
            rt.frappe.session.user = "finance@test.local"

            # Simulate native unreconciliation delinking the posted advance: the invoice
            # header can remain stale, but settlement must read the committed ledger and fail
            # closed instead of silently counting a removed advance.
            rt.env.tables["Advance Payment Ledger Entry"][f"APLE-ADV-{advance_pe_name}-{si.name}"][
                "delinked"
            ] = 1
            rt.env.tables["Payment Ledger Entry"][f"PLE-ADV-{advance_pe_name}-{si.name}"]["delinked"] = 1
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.validate_payment_entry(final_pe)
            rt.env.tables["Advance Payment Ledger Entry"][f"APLE-ADV-{advance_pe_name}-{si.name}"][
                "delinked"
            ] = 0
            rt.env.tables["Payment Ledger Entry"][f"PLE-ADV-{advance_pe_name}-{si.name}"]["delinked"] = 0

            # A reissued backdated invoice cannot be allocated an earlier advance: D-04 uses the
            # invoice allocation date, not the original receipt date.
            si.ipc_cancellation_reason = "Reissue for D-04 regression"
            si.cancel()
            rt.frappe.session.user = "finance@test.local"
            backdated = _make_ipc_si(rt, ipc1, posting_date="2026-03-01")
            backdated_mutation = _pe(
                name=f"PE-ADV-{backdated.name}",
                docstatus=1,
                posting_date="2026-02-01",
                references=[(backdated.name, Decimal(str(backdated.total_advance)))],
                deductions=[],
            )
            backdated_mutation._action = "update_after_submit"
            backdated_mutation._doc_before_save = _DictObj(
                {"name": f"PE-ADV-{backdated.name}", "docstatus": 1}
            )
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.before_update_after_submit_payment_entry(backdated_mutation)

    def test_signed_addition_backcharge_and_zero_cash_journal_entry(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            _account_map, _profile = _seed_settlement_accounts(rt)
            _seed_standalone(rt)
            rt2 = rt
            ipc2 = _prepare_next_ipc(rt2, seq=2, period_qty="20")
            rt2.ipc_service.submit_ipc_for_certification(ipc2.name)
            _finance_verify(rt2, "IPC Calculation", ipc2.name)
            rt2.frappe.session.user = "pm@test.local"
            ipc2 = rt2.ipc_service.record_consultant_certification(
                ipc2.name,
                summary_overrides=[
                    {
                        "component_type": "Other Deductions / Additions",
                        "owner_certified_amount": "-20000.00",
                        "approved_amount": "-20000.00",
                    }
                ],
                net_override_reason_code="CONTRACT_DEDUCTIONS",
                net_override_reason="Approved utility backcharge zeroes cash",
            )
            rt2.frappe.session.user = "comm@test.local"
            _finance_verify(rt2, "IPC Calculation", ipc2.name)
            ipc2 = rt2.ipc_service.approve_ipc_commercial(ipc2.name)
            self.assertEqual(Decimal(str(ipc2.approved_net_payable)), Decimal("0"))

            rt2.frappe.session.user = "finance@test.local"
            si = _make_ipc_si(rt2, ipc2)
            grand = Decimal(str(si.grand_total))
            self.assertEqual(grand, Decimal("20000"))
            caps = settlement._component_caps(ipc2, 2)
            self.assertEqual(caps["Other Deductions / Additions"], Decimal("20000"))

            journal = _DictObj(
                {
                    "doctype": "Journal Entry",
                    "name": "JE-IPC-ZERO-CASH",
                    "docstatus": 0,
                    "posting_date": "2026-04-02",
                    "company": "NM Contracting",
                    "accounts": [
                        _DictObj(
                            {
                                "account": "Utility Backcharge Recovery",
                                "reference_type": "",
                                "reference_name": "",
                                "debit_in_account_currency": "20000",
                                "credit_in_account_currency": "0",
                                "party": "",
                                "project": "",
                                "cost_center": "",
                                "user_remark": "IPC-COMPONENT::Other Deductions / Additions",
                            }
                        ),
                        _DictObj(
                            {
                                "account": "WHT Receivable",
                                "reference_type": "Sales Invoice",
                                "reference_name": si.name,
                                "debit_in_account_currency": "0",
                                "credit_in_account_currency": "20000",
                                "party": "NUCA Client",
                                "project": "PROJ-NM",
                                "cost_center": "",
                                "user_remark": "",
                            }
                        ),
                    ],
                }
            )
            settlement.validate_journal_entry(journal)

            # Payment Reconciliation cannot bypass the approved backcharge: the invoice's cash
            # payable is 0.00, so any cash allocation is refused.
            zero_cash_recon = _DictObj(
                {
                    "doctype": "Payment Reconciliation",
                    "name": "PR-ZERO-CASH",
                    "company": "NM Contracting",
                    "party_type": "Customer",
                    "party": "NUCA Client",
                    "project": "PROJ-NM",
                    "allocation": [
                        _DictObj(
                            {
                                "invoice_type": "Sales Invoice",
                                "invoice_number": si.name,
                                "allocated_amount": "100",
                                "reference_type": "",
                                "reference_name": "",
                            }
                        )
                    ],
                }
            )
            with self.assertRaises(rt2.frappe.ValidationError):
                settlement.validate_payment_reconciliation(zero_cash_recon)

            # A zero-cash journal that credits AR without the approved component account fails.
            bad = _DictObj(dict(journal))
            bad.accounts = [dict(row) for row in journal.accounts]
            bad.accounts[0]["account"] = "Initial Retention Receivable"
            bad.accounts = [_DictObj(row) for row in bad.accounts]
            with self.assertRaises(rt2.frappe.ValidationError):
                settlement.validate_journal_entry(bad)

    def test_component_capacity_restored_after_prior_voucher_cancellation(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            account_map, _profile = _seed_settlement_accounts(rt)
            ipc1 = _seed_standalone(rt)["ipc1"]
            rt.frappe.session.user = "finance@test.local"
            si = _make_ipc_si(rt, ipc1)
            rt.env.insert_raw(
                "Payment Entry",
                {
                    "name": "PE-PRIOR-CANCEL",
                    "docstatus": 1,
                    "posting_date": "2026-04-02",
                    "company": "NM Contracting",
                    "party_type": "Customer",
                    "party": "NUCA Client",
                    "project": "PROJ-NM",
                    "paid_amount": "100",
                    "references": [
                        {
                            "reference_doctype": "Sales Invoice",
                            "reference_name": si.name,
                            "allocated_amount": "100",
                        }
                    ],
                    "deductions": [
                        {
                            "is_exchange_gain_loss": 0,
                            "amount": "100",
                            "account": account_map["VAT Withheld"],
                            "description": "IPC-COMPONENT::VAT Withheld",
                        }
                    ],
                },
            )
            candidate = _pe(
                name="PE-CAP-RETRY",
                references=[(si.name, "150")],
                deductions=[_ded("150", "VAT Withheld", account_map["VAT Withheld"])],
            )
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.validate_payment_entry(candidate)
            rt.env.tables["Payment Entry"]["PE-PRIOR-CANCEL"]["docstatus"] = 2
            settlement.validate_payment_entry(candidate)

            # Cancellation of a submitted settlement voucher is a Finance-only boundary.
            rt.env.tables["Payment Entry"]["PE-PRIOR-CANCEL"]["docstatus"] = 1
            cancellation = _pe(
                name="PE-TO-CANCEL",
                docstatus=1,
                references=[(si.name, "100")],
                deductions=[],
            )
            settlement.validate_settlement_cancellation(cancellation)
            rt.frappe.session.user = "qs@test.local"
            with self.assertRaises(rt.frappe.PermissionError):
                settlement.validate_settlement_cancellation(cancellation)
            rt.frappe.session.user = "finance@test.local"

    def test_reconciliation_mutation_boundary_and_guard_order(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            _account_map, _profile = _seed_settlement_accounts(rt)
            ipc1 = _seed_standalone(rt)["ipc1"]
            rt.frappe.session.user = "finance@test.local"
            si = _make_ipc_si(rt, ipc1)
            outstanding = Decimal(str(si.outstanding_amount))
            rt.env.insert_raw(
                "Payment Entry",
                {
                    "name": "PE-ADV-ALLOC",
                    "docstatus": 1,
                    "posting_date": "2026-04-02",
                    "company": "NM Contracting",
                    "party_type": "Customer",
                    "party": "NUCA Client",
                    "project": "PROJ-NM",
                    "paid_amount": "16000",
                    "unallocated_amount": "0",
                    "references": [
                        {
                            "reference_doctype": "Sales Invoice",
                            "reference_name": "SI-ALREADY-PAID",
                            "allocated_amount": "16000",
                        }
                    ],
                    "deductions": [],
                },
            )
            recon = _DictObj(
                {
                    "doctype": "Payment Reconciliation",
                    "name": "PR-IPC",
                    "company": "NM Contracting",
                    "party_type": "Customer",
                    "party": "NUCA Client",
                    "project": "PROJ-NM",
                    "allocation": [
                        _DictObj(
                            {
                                "invoice_type": "Sales Invoice",
                                "invoice_number": si.name,
                                "allocated_amount": "16000",
                                "reference_type": "Payment Entry",
                                "reference_name": "PE-ADV-ALLOC",
                            }
                        )
                    ],
                }
            )
            # The new cash allocation is bounded by the invoice's current outstanding and
            # approved net payable; the voucher has no prior allocation to this invoice.
            settlement.validate_payment_reconciliation(recon)
            recon.allocation[0].allocated_amount = str(outstanding + Decimal("1"))
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.validate_payment_reconciliation(recon)

            # The grid can be stale: re-read the current outstanding under lock before mutating.
            recon.allocation[0].allocated_amount = "1000"
            rt.env.tables["Sales Invoice"][si.name]["outstanding_amount"] = "500"
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.validate_payment_reconciliation(recon)

            # The guard runs before the native mutation for any caller (desktop and async job).
            sys.modules["construction.services.ipc_settlement"] = settlement
            guard_spec = importlib.util.spec_from_file_location(
                "construction.overrides.payment_reconciliation_guard",
                HERE.parent / "construction/overrides/payment_reconciliation_guard.py",
            )
            guard_mod = importlib.util.module_from_spec(guard_spec)
            assert guard_spec.loader is not None
            guard_spec.loader.exec_module(guard_mod)
            calls = []
            original = settlement.validate_payment_reconciliation
            settlement.validate_payment_reconciliation = lambda doc: calls.append("guard")

            class Base:
                def reconcile_allocations(self, skip_ref_details_update_for_pe=False):
                    calls.append(("base", skip_ref_details_update_for_pe))
                    return "native"

            class Guarded(guard_mod.PaymentReconciliationGuard, Base):
                pass

            try:
                result = Guarded().reconcile_allocations(skip_ref_details_update_for_pe=True)
            finally:
                settlement.validate_payment_reconciliation = original
            self.assertEqual(result, "native")
            self.assertEqual(calls, ["guard", ("base", True)])

            hooks_src = (HERE.parent / "construction/hooks.py").read_text(encoding="utf-8")
            tree = ast.parse(hooks_src)
            top = {
                node.targets[0].id: node.value
                for node in tree.body
                if isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            }
            override_lit = ast.literal_eval(top["override_doctype_class"])
            self.assertEqual(
                override_lit["Payment Reconciliation"],
                "construction.overrides.payment_reconciliation.CustomPaymentReconciliation",
            )
            events_lit = ast.literal_eval(top["doc_events"])
            self.assertEqual(
                events_lit["Unreconcile Payment"]["before_submit"][0],
                "construction.services.ipc_settlement.validate_unreconcile_payment",
            )
            self.assertIn(
                "construction.services.ipc_held_fund_service.before_unreconcile_held_fund_booking",
                events_lit["Unreconcile Payment"]["before_submit"],
            )
            self.assertEqual(
                events_lit["Payment Entry"]["before_cancel"][0],
                "construction.services.ipc_settlement.validate_settlement_cancellation",
            )
            self.assertIn(
                "construction.services.ipc_held_fund_service.before_cancel_held_fund_booking",
                events_lit["Payment Entry"]["before_cancel"],
            )
            self.assertEqual(
                events_lit["Payment Entry"]["before_update_after_submit"],
                "construction.services.ipc_settlement.before_update_after_submit_payment_entry",
            )
            self.assertEqual(
                events_lit["Journal Entry"]["before_update_after_submit"][0],
                "construction.services.ipc_settlement.before_update_after_submit_journal_entry",
            )
            self.assertIn(
                "construction.services.ipc_held_fund_service.before_update_after_submit_held_fund_journal_entry",
                events_lit["Journal Entry"]["before_update_after_submit"],
            )
            self.assertIn(
                "construction.services.ipc_settlement.before_submit_sales_invoice_settlement",
                events_lit["Sales Invoice"]["before_submit"],
            )
            self.assertIn(
                "construction.services.ipc_settlement.on_submit_sales_invoice_settlement",
                events_lit["Sales Invoice"]["on_submit"],
            )
            override_src = (HERE.parent / "construction/overrides/payment_reconciliation.py").read_text(
                encoding="utf-8"
            )
            self.assertIn("PaymentReconciliationGuard", override_src)
            self.assertIn("PaymentReconciliation", override_src)

    def test_independence_contract_member_integrity_and_historical_snapshot(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            account_map, _profile = _seed_settlement_accounts(rt)
            _seed_standalone(rt)
            rt.env.add_user(
                "finance@test.local", ["Accountant", "Contracts Manager"], full_name="Heba Accountant"
            )
            ipc2 = _prepare_next_ipc(rt, seq=2, period_qty="20")
            rt.ipc_service.submit_ipc_for_certification(ipc2.name)
            _finance_verify(rt, "IPC Calculation", ipc2.name)
            rt.frappe.session.user = "pm@test.local"
            rt.ipc_service.record_consultant_certification(ipc2.name, certification_basis="Internal Only")
            _finance_verify(rt, "IPC Calculation", ipc2.name)
            rt.frappe.session.user = "finance@test.local"
            with self.assertRaises(rt.frappe.PermissionError):
                rt.ipc_service.approve_ipc_commercial(ipc2.name)

            # Contract member snapshots are part of settlement integrity.
            cert1 = _seed_contract(rt)["ipcc1"]
            rt.frappe.session.user = "finance@test.local"
            si = _make_ipc_si(rt, cert1)
            cert1 = rt.frappe.get_doc("IPC Contract Certificate", cert1.name)
            approved_hash = cert1.approved_snapshot_sha256
            member = cert1.members[0].ipc_calculation
            member_doc = rt.frappe.get_doc("IPC Calculation", member)
            member_doc.financial_summary[0].approved_amount = str(
                Decimal(str(member_doc.financial_summary[0].approved_amount)) + Decimal("1")
            )
            # Raw DB tamper bypasses the controller; settlement must still fail closed.
            rt.env.tables["IPC Calculation"][member]["financial_summary"][0]["approved_amount"] = (
                member_doc.financial_summary[0].approved_amount
            )
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.validate_payment_entry(
                    _pe(
                        name="PE-MEMBER-TAMPER",
                        references=[(si.name, Decimal(str(si.outstanding_amount)))],
                        deductions=_full_deductions(settlement, cert1, account_map),
                    )
                )
            # Historical hash is not silently rewritten during the failed review.
            self.assertEqual(
                rt.frappe.get_doc("IPC Contract Certificate", cert1.name).approved_snapshot_sha256,
                approved_hash,
            )

    def test_currency_boundary_is_rejected_with_explicit_evidence(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            account_map, _profile = _seed_settlement_accounts(rt)
            ipc1 = _seed_standalone(rt)["ipc1"]
            rt.frappe.session.user = "finance@test.local"
            si = _make_ipc_si(rt, ipc1)
            outstanding = Decimal(str(si.outstanding_amount))
            foreign = _pe(
                name="PE-FX",
                references=[(si.name, outstanding)],
                deductions=_full_deductions(settlement, ipc1, account_map),
                currency="USD",
            )
            # Slice 3A boundary: a foreign-currency voucher needs a separately governed voucher.
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.validate_payment_entry(foreign)

    def test_invoice_amount_factor_keeps_both_erpnext_receivable_modes(self):
        """Document-currency caps and party-account-currency allocations stay aligned.

        Company-currency receivable against a USD invoice divides posted amounts by the
        conversion rate; a matching USD receivable keeps them unchanged.  Live coverage for
        both modes is in ``test_ipc_slice_2d.py``.
        """
        with _slice2c_runtime() as live_rt:
            settlement = _load_settlement(live_rt)
            company_receivable = _DictObj(
                {"currency": "USD", "party_account_currency": "EGP", "conversion_rate": "50"}
            )
            matching_receivable = _DictObj(
                {"currency": "USD", "party_account_currency": "USD", "conversion_rate": "50"}
            )
            same_currency = _DictObj(
                {"currency": "EGP", "party_account_currency": "EGP", "conversion_rate": "1"}
            )
            self.assertEqual(settlement._invoice_amount_factor(company_receivable), Decimal("50"))
            self.assertEqual(settlement._invoice_amount_factor(matching_receivable), Decimal("1"))
            self.assertEqual(settlement._invoice_amount_factor(same_currency), Decimal("1"))


class TestSlice3ALifecycleAndNativeState(unittest.TestCase):
    def test_submit_hooks_dispatch_on_lifecycle_not_docstatus(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            account_map, _profile = _seed_settlement_accounts(rt)
            ipc1 = _seed_standalone(rt)["ipc1"]
            rt.frappe.session.user = "finance@test.local"
            si = _make_ipc_si(rt, ipc1)
            advance = Decimal(str(si.total_advance))
            outstanding = Decimal(str(si.outstanding_amount))
            net = Decimal(str(ipc1.approved_net_payable))

            # A legitimate partial cash receipt above the advance cap but below the cash cap.
            # During submit docstatus is already 1; treating that as an advance would reject it.
            partial_cash = _pe(
                name="PE-PARTIAL-CASH",
                references=[(si.name, str(advance + Decimal("500")))],
                deductions=[],
                posting_date="2026-04-03",
            )
            partial_cash.docstatus = 1
            partial_cash._action = "submit"
            partial_cash._doc_before_save = _DictObj({"name": "PE-PARTIAL-CASH", "docstatus": 0})
            settlement.before_submit_payment_entry(partial_cash)

            # A backdated cash receipt with no deduction would previously use the invoice date
            # because docstatus was 1; it must fail on its own payment posting date.
            backdated_cash = _pe(
                name="PE-BACKDATED-CASH",
                references=[(si.name, str(advance))],
                deductions=[],
                posting_date="2026-03-01",
            )
            backdated_cash.docstatus = 1
            backdated_cash._action = "submit"
            backdated_cash._doc_before_save = _DictObj({"name": "PE-BACKDATED-CASH", "docstatus": 0})
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.before_submit_payment_entry(backdated_cash)

            # A backdated deducting settlement must also fail on the payment date.
            backdated_full = _pe(
                name="PE-BACKDATED-FULL",
                references=[(si.name, str(outstanding))],
                deductions=_full_deductions(settlement, ipc1, account_map),
                posting_date="2026-03-01",
            )
            backdated_full.docstatus = 1
            backdated_full._action = "submit"
            backdated_full._doc_before_save = _DictObj({"name": "PE-BACKDATED-FULL", "docstatus": 0})
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.before_submit_payment_entry(backdated_full)

            # And a backdated Journal Entry is rejected at its native before_submit entry point.
            backdated_je = _je_for_invoice(settlement, si, ipc1, account_map, posting_date="2026-03-01")
            backdated_je.docstatus = 1
            backdated_je._action = "submit"
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.before_submit_journal_entry(backdated_je)

            # The same full settlement on a valid payment date still passes.
            valid_full = _pe(
                name="PE-VALID-FULL",
                references=[(si.name, str(outstanding))],
                deductions=_full_deductions(settlement, ipc1, account_map),
                posting_date="2026-04-03",
            )
            valid_full.docstatus = 1
            valid_full._action = "submit"
            valid_full._doc_before_save = _DictObj({"name": "PE-VALID-FULL", "docstatus": 0})
            settlement.before_submit_payment_entry(valid_full)
            self.assertGreater(net, Decimal("0"))

    def test_invoice_advance_rows_validate_before_native_submit_mutation(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            _account_map, _profile = _seed_settlement_accounts(rt)
            ipc1 = _seed_standalone(rt)["ipc1"]
            rt.frappe.session.user = "finance@test.local"
            advance = Decimal(str(_bridge_totals(rt, ipc1)["advance_recovery"]))
            self.assertGreater(advance, Decimal("0"))

            unallocated = _unallocated_advance_pe(
                rt,
                _DictObj(
                    {
                        "company": ipc1.company,
                        "customer": ipc1.customer,
                        "project": ipc1.project,
                        "currency": ipc1.currency,
                    }
                ),
                advance,
                name="PE-EARLY-INVOICE",
            )
            totals = _bridge_totals(rt, ipc1)
            grand = Decimal(str(totals["expected_invoice_grand_total"]))
            data = {
                "doctype": "Sales Invoice",
                "name": "SI-DRAFT-ADV",
                "docstatus": 0,
                "posting_date": "2026-04-02",
                "company": ipc1.company,
                "customer": ipc1.customer,
                "currency": ipc1.currency,
                "project": ipc1.project,
                "grand_total": str(grand),
                "net_total": str(totals["expected_invoice_net_before_vat"]),
                "total_taxes_and_charges": str(totals["vat_added"]),
                "disable_rounded_total": 1,
                "is_ipc_invoice": 1,
                "outstanding_amount": str(grand),
                "total_advance": str(advance),
                "items": [
                    {
                        "item_code": "IPC-CONTRACT-WORKS",
                        "qty": 1,
                        "rate": str(totals["expected_invoice_net_before_vat"]),
                        "amount": str(totals["expected_invoice_net_before_vat"]),
                    }
                ],
                "advances": [
                    {
                        "reference_type": "Payment Entry",
                        "reference_name": unallocated.name,
                        "allocated_amount": str(advance),
                    }
                ],
                "ipc_summary": [
                    {
                        "source_certificate_type": "IPC Calculation",
                        "ipc_calculation": ipc1.name,
                    }
                ],
            }
            si = rt.frappe.get_doc(data)
            si.insert()
            cert = rt.frappe.get_doc("IPC Calculation", ipc1.name)
            # Construction on_update has linked the draft; on_submit has not run yet.
            self.assertEqual(cert.invoicing_status, "Draft Invoice Linked")

            # Over-cap invoice advance rows are refused before native on_submit applies them.
            over_cap_row = _DictObj(dict(si.advances[0]))
            over_cap_row["allocated_amount"] = str(advance + Decimal("1"))
            over_doc = _DictObj(si.as_dict())
            over_doc["docstatus"] = 1
            over_doc["advances"] = [over_cap_row]
            with self.assertRaises(rt.frappe.ValidationError) as over_error:
                settlement.before_submit_sales_invoice_settlement(over_doc)
            self.assertIn("advance recovery", str(over_error.exception))

            si.docstatus = 1
            si._action = "submit"
            settlement.before_submit_sales_invoice_settlement(si)

            # A receipt that already posted an earlier cash allocation but still carries
            # residual unallocated funds is the supported unallocated-advance path; the
            # invoice-scoped evidence from the first run is reversed to force that branch.
            for evidence_row in rt.env.tables["IPC Advance Settlement Evidence"].values():
                evidence_row["status"] = "Reversed"
            ordinary = _raw_sales_invoice(rt, "SI-ORD-FUND")
            rt.env.insert_raw(
                "Payment Ledger Entry",
                {
                    "name": "PLE-ORD-FUND",
                    "company": ordinary.company,
                    "voucher_type": "Payment Entry",
                    "voucher_no": unallocated.name,
                    "voucher_detail_no": "PE-EARLY-INVOICE-CASH",
                    "against_voucher_type": "Sales Invoice",
                    "against_voucher_no": ordinary.name,
                    "posting_date": "2026-04-02",
                    "amount": "-100",
                    "amount_in_account_currency": "-100",
                    "delinked": 0,
                },
            )
            settlement.before_submit_sales_invoice_settlement(si)
            # Native submit persists docstatus 1 before on_submit mutates advance vouchers.
            rt.env.tables["Sales Invoice"][si.name]["docstatus"] = 1

            mutation = _pe(
                name=unallocated.name,
                docstatus=1,
                posting_date="2026-02-01",
                references=[(si.name, str(advance))],
                deductions=[],
            )
            mutation._action = "update_after_submit"
            mutation._doc_before_save = _DictObj({"name": unallocated.name, "docstatus": 1})
            settlement.before_update_after_submit_payment_entry(mutation)

            changed = _pe(
                name=unallocated.name,
                docstatus=1,
                posting_date="2026-02-01",
                references=[(si.name, str(advance + Decimal("1")))],
                deductions=[],
            )
            changed._action = "update_after_submit"
            changed._doc_before_save = _DictObj({"name": unallocated.name, "docstatus": 1})
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.before_update_after_submit_payment_entry(changed)

    def test_reconciliation_distinguishes_advance_from_current_cash(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            _account_map, _profile = _seed_settlement_accounts(rt)
            ipc2 = _prepare_zero_cash_advance_ipc(rt)
            rt.frappe.session.user = "finance@test.local"
            si = _make_ipc_si(rt, ipc2, advance=0)
            self.assertEqual(Decimal(str(ipc2.approved_net_payable)), Decimal("0"))
            self.assertEqual(Decimal(str(si.total_advance)), Decimal("0"))

            _unallocated_advance_pe(
                rt,
                _DictObj(
                    {
                        "company": si.company,
                        "customer": si.customer,
                        "project": si.project,
                        "currency": si.currency,
                    }
                ),
                Decimal("12000"),
                name="PE-ADV-EARLY-1",
            )

            def recon(rows, name="PR-ADV"):
                return _DictObj(
                    {
                        "doctype": "Payment Reconciliation",
                        "name": name,
                        "company": "NM Contracting",
                        "party_type": "Customer",
                        "party": "NUCA Client",
                        "project": "PROJ-NM",
                        "allocation": [
                            _DictObj(
                                {
                                    "invoice_type": "Sales Invoice",
                                    "invoice_number": si.name,
                                    "allocated_amount": str(amount),
                                    "reference_type": "Payment Entry",
                                    "reference_name": voucher,
                                }
                            )
                            for voucher, amount in rows
                        ],
                    }
                )

            # Applying an earlier advance to a zero-cash IPC is advance recovery, not cash.
            settlement.validate_payment_reconciliation(recon([("PE-ADV-EARLY-1", "6000")]))

            # The guard persisted invoice-scoped evidence before the native rewrite: a plain
            # unallocated receipt has no APLE and no order source, so this is the only durable
            # proof that its later allocation is advance recovery rather than current cash.
            evidence_rows = [
                row
                for row in rt.env.tables["IPC Advance Settlement Evidence"].values()
                if row.get("invoice") == si.name
                and row.get("voucher_no") == "PE-ADV-EARLY-1"
                and row.get("status") == "Active"
            ]
            self.assertEqual(len(evidence_rows), 1)
            self.assertEqual(evidence_rows[0]["classification"], "Unallocated Advance")
            self.assertEqual(Decimal(str(evidence_rows[0]["amount"])), Decimal("6000"))

            # Native reconciliation appends an invoice reference to the voucher and posts a
            # PLE; no APLE is created for a plain advance.  The voucher still has 6,000 of its
            # 12,000 unallocated, so a genuine second partial must add to the committed 6,000.
            pe = rt.env.tables["Payment Entry"]["PE-ADV-EARLY-1"]
            pe["references"] = [
                {
                    "name": "PE-ADV-EARLY-1-INV",
                    "reference_doctype": "Sales Invoice",
                    "reference_name": si.name,
                    "allocated_amount": "6000",
                }
            ]
            pe["unallocated_amount"] = "6000"
            rt.env.insert_raw(
                "Payment Ledger Entry",
                {
                    "name": "PLE-ADV-EARLY-1",
                    "company": si.company,
                    "voucher_type": "Payment Entry",
                    "voucher_no": "PE-ADV-EARLY-1",
                    "voucher_detail_no": "PE-ADV-EARLY-1-INV",
                    "against_voucher_type": "Sales Invoice",
                    "against_voucher_no": si.name,
                    "posting_date": "2026-02-01",
                    "amount": "-6000",
                    "amount_in_account_currency": "-6000",
                    "delinked": 0,
                },
            )
            settlement.validate_payment_reconciliation(recon([("PE-ADV-EARLY-1", "6000")], name="PR-REPEAT"))
            pe["references"].append(
                {
                    "name": "PE-ADV-EARLY-1-INV-2",
                    "reference_doctype": "Sales Invoice",
                    "reference_name": si.name,
                    "allocated_amount": "6000",
                }
            )
            pe["unallocated_amount"] = "0"
            rt.env.insert_raw(
                "Payment Ledger Entry",
                {
                    "name": "PLE-ADV-EARLY-1-2",
                    "company": si.company,
                    "voucher_type": "Payment Entry",
                    "voucher_no": "PE-ADV-EARLY-1",
                    "voucher_detail_no": "PE-ADV-EARLY-1-INV-2",
                    "against_voucher_type": "Sales Invoice",
                    "against_voucher_no": si.name,
                    "posting_date": "2026-02-01",
                    "amount": "-6000",
                    "amount_in_account_currency": "-6000",
                    "delinked": 0,
                },
            )
            posted_state = settlement._posted_invoice_state(si.name, si.company)
            self.assertEqual(posted_state["advance"], Decimal("12000"))
            self.assertEqual(len(posted_state["advance_allocations"]), 2)
            self.assertTrue(
                all(
                    row["classification"] == "Unallocated Advance"
                    for row in posted_state["advance_allocations"]
                )
            )
            active_rows = [
                row
                for row in rt.env.tables["IPC Advance Settlement Evidence"].values()
                if row.get("invoice") == si.name
                and row.get("voucher_no") == "PE-ADV-EARLY-1"
                and row.get("status") == "Active"
            ]
            self.assertEqual(len(active_rows), 2)
            self.assertEqual(sum(Decimal(str(row["amount"])) for row in active_rows), Decimal("12000"))

            # The approved 12,000 advance cap is now exactly consumed; any further allocation
            # on this voucher must fail even though the second row individually fits.
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.validate_payment_reconciliation(
                    recon([("PE-ADV-EARLY-1", "1")], name="PR-OVER-CAP")
                )

            # A current cash receipt is still bounded by approved net payable (zero).
            cash_receipt = rt.env.insert_raw(
                "Payment Entry",
                {
                    "name": "PE-ZERO-CASH-RECEIPT",
                    "docstatus": 1,
                    "posting_date": "2026-04-02",
                    "company": "NM Contracting",
                    "party_type": "Customer",
                    "party": "NUCA Client",
                    "project": "PROJ-NM",
                    "paid_amount": "100",
                    "unallocated_amount": "0",
                    "paid_from_account_currency": "EGP",
                    "references": [
                        {
                            "reference_doctype": "Sales Invoice",
                            "reference_name": si.name,
                            "allocated_amount": "100",
                        }
                    ],
                    "deductions": [],
                },
            )
            rt.env.insert_raw(
                "Payment Ledger Entry",
                {
                    "name": "PLE-ZERO-CASH",
                    "company": "NM Contracting",
                    "voucher_type": "Payment Entry",
                    "voucher_no": cash_receipt.name,
                    "against_voucher_type": "Sales Invoice",
                    "against_voucher_no": si.name,
                    "posting_date": "2026-04-02",
                    "amount": "-100",
                    "amount_in_account_currency": "-100",
                    "delinked": 0,
                },
            )
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.validate_payment_reconciliation(
                    recon([("PE-ZERO-CASH-RECEIPT", "100")], name="PR-CASH")
                )

            # Split-voucher over-recovery of the *advance cap* is rejected even when the
            # total still fits inside the invoice outstanding.
            ipc1 = rt.frappe.get_doc("IPC Calculation", "IPC-BOQ-ST-001")
            regular_si = _make_ipc_si(rt, ipc1, advance=0)
            _unallocated_advance_pe(
                rt,
                _DictObj(
                    {
                        "company": regular_si.company,
                        "customer": regular_si.customer,
                        "project": regular_si.project,
                        "currency": regular_si.currency,
                    }
                ),
                Decimal("2000"),
                name="PE-ADV-SPLIT-1",
            )
            _unallocated_advance_pe(
                rt,
                _DictObj(
                    {
                        "company": regular_si.company,
                        "customer": regular_si.customer,
                        "project": regular_si.project,
                        "currency": regular_si.currency,
                    }
                ),
                Decimal("2000"),
                name="PE-ADV-SPLIT-2",
            )
            split_recon = _DictObj(
                {
                    "doctype": "Payment Reconciliation",
                    "name": "PR-SPLIT-CAP",
                    "company": regular_si.company,
                    "party_type": "Customer",
                    "party": regular_si.customer,
                    "project": regular_si.project,
                    "allocation": [
                        _DictObj(
                            {
                                "invoice_type": "Sales Invoice",
                                "invoice_number": regular_si.name,
                                "allocated_amount": "2000",
                                "reference_type": "Payment Entry",
                                "reference_name": voucher,
                            }
                        )
                        for voucher in ("PE-ADV-SPLIT-1", "PE-ADV-SPLIT-2")
                    ],
                }
            )
            with self.assertRaises(rt.frappe.ValidationError) as split_error:
                settlement.validate_payment_reconciliation(split_recon)
            self.assertIn("advance recovery", str(split_error.exception))

    def test_partial_reconciliation_adds_prior_usage_and_keeps_active_evidence(self):
        """Native reconciliation is additive: prior PLE and evidence must both survive.

        The same voucher is allocated twice to one invoice and to a second invoice.  Every
        cap is evaluated against the committed prior state of *that* invoice, and each new
        allocation adds exactly one evidence row without superseding the earlier ones.
        """

        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            _seed_settlement_accounts(rt)
            ipc_a = _prepare_zero_cash_advance_ipc(rt, advance="6000")
            rt.frappe.session.user = "finance@test.local"
            si_a = _make_ipc_si(rt, ipc_a, advance=0)
            ipc_b = _prepare_zero_cash_advance_ipc_at(
                rt,
                seq=3,
                advance="6000",
                period_qty="6",
                start="2026-04-01",
                end="2026-04-30",
            )
            rt.frappe.session.user = "finance@test.local"
            si_b = _make_ipc_si(rt, ipc_b, advance=0, posting_date="2026-05-02")
            # A is half advance / half cash; B is fully advance-covered.  Both still carry a
            # 6,000 approved advance-recovery cap and an open receivable.
            self.assertEqual(Decimal(str(ipc_a.approved_net_payable)), Decimal("6000"))
            self.assertEqual(Decimal(str(ipc_b.approved_net_payable)), Decimal("0"))
            self.assertEqual(Decimal(str(settlement._advance_cap(ipc_a))), Decimal("6000"))
            self.assertEqual(Decimal(str(settlement._advance_cap(ipc_b))), Decimal("6000"))

            _unallocated_advance_pe(
                rt,
                _DictObj(
                    {
                        "company": si_a.company,
                        "customer": si_a.customer,
                        "project": si_a.project,
                        "currency": si_a.currency,
                    }
                ),
                Decimal("15000"),
                name="PE-PARTIAL",
            )

            def recon(name, rows):
                return _DictObj(
                    {
                        "doctype": "Payment Reconciliation",
                        "name": name,
                        "company": si_a.company,
                        "party_type": "Customer",
                        "party": si_a.customer,
                        "project": si_a.project,
                        "allocation": [
                            _DictObj(
                                {
                                    "invoice_type": "Sales Invoice",
                                    "invoice_number": invoice,
                                    "allocated_amount": str(amount),
                                    "reference_type": "Payment Entry",
                                    "reference_name": "PE-PARTIAL",
                                    "reference_row": detail,
                                }
                            )
                            for invoice, detail, amount in rows
                        ],
                    }
                )

            def simulate_native(rows):
                pe = rt.env.tables["Payment Entry"]["PE-PARTIAL"]
                for invoice, detail, amount in rows:
                    pe.setdefault("references", []).append(
                        {
                            "name": detail,
                            "reference_doctype": "Sales Invoice",
                            "reference_name": invoice,
                            "allocated_amount": str(amount),
                        }
                    )
                    rt.env.insert_raw(
                        "Payment Ledger Entry",
                        {
                            "name": f"PLE-{detail}",
                            "company": pe["company"],
                            "voucher_type": "Payment Entry",
                            "voucher_no": "PE-PARTIAL",
                            "voucher_detail_no": detail,
                            "against_voucher_type": "Sales Invoice",
                            "against_voucher_no": invoice,
                            "posting_date": "2026-04-02",
                            "amount": str(-Decimal(str(amount))),
                            "amount_in_account_currency": str(-Decimal(str(amount))),
                            "delinked": 0,
                        },
                    )
                pe["unallocated_amount"] = str(
                    Decimal(str(pe.get("unallocated_amount") or "0"))
                    - sum(Decimal(str(amount)) for _i, _d, amount in rows)
                )

            def active_evidence(invoice):
                return [
                    row
                    for row in rt.env.tables["IPC Advance Settlement Evidence"].values()
                    if row.get("invoice") == invoice and row.get("status") == "Active"
                ]

            # First partial reconciliation: 3,000 to A and 3,000 to B on one voucher.
            settlement.validate_payment_reconciliation(
                recon(
                    "PR-PARTIAL-1",
                    [
                        (si_a.name, "", "3000"),
                        (si_b.name, "", "3000"),
                    ],
                )
            )
            simulate_native(
                [
                    (si_a.name, "PE-PARTIAL-A-1", "3000"),
                    (si_b.name, "PE-PARTIAL-B-1", "3000"),
                ]
            )
            self.assertEqual(len(active_evidence(si_a.name)), 1)
            self.assertEqual(len(active_evidence(si_b.name)), 1)

            # Second partial to A is in cap and deliberately equal in amount: 3,000 prior +
            # 3,000 new <= 6,000.  Equal amounts must still produce two distinct evidence rows.
            settlement.validate_payment_reconciliation(recon("PR-PARTIAL-2", [(si_a.name, "", "3000")]))
            simulate_native([(si_a.name, "PE-PARTIAL-A-2", "3000")])

            state_a = settlement._posted_invoice_state(si_a.name, si_a.company)
            self.assertEqual(state_a["advance"], Decimal("6000"))
            self.assertEqual(len(state_a["advance_allocations"]), 2)
            evidence_a = active_evidence(si_a.name)
            self.assertEqual(len(evidence_a), 2, "prior evidence must not be superseded")
            self.assertEqual(sum(Decimal(str(row["amount"])) for row in evidence_a), Decimal("6000"))
            audit_a = sorted(
                (
                    Decimal(str(row.get("amount"))),
                    row.get("classification"),
                    json.loads(row.get("native_evidence") or "{}").get("payment_reconciliation"),
                )
                for row in evidence_a
            )
            ple_a = sorted(
                [
                    (Decimal("3000"), "Unallocated Advance", "PR-PARTIAL-1"),
                    (Decimal("3000"), "Unallocated Advance", "PR-PARTIAL-2"),
                ]
            )
            self.assertEqual(audit_a, ple_a, "active evidence must mirror the posted PLE")

            # A third partial would take A to 6,001 > 6,000 and must fail before mutation.
            evidence_before = len(active_evidence(si_a.name))
            ple_before = sum(
                1
                for row in rt.env.tables["Payment Ledger Entry"].values()
                if row.get("voucher_no") == "PE-PARTIAL" and row.get("against_voucher_no") == si_a.name
            )
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.validate_payment_reconciliation(recon("PR-PARTIAL-OVER-A", [(si_a.name, "", "1")]))
            self.assertEqual(len(active_evidence(si_a.name)), evidence_before)
            self.assertEqual(
                sum(
                    1
                    for row in rt.env.tables["Payment Ledger Entry"].values()
                    if row.get("voucher_no") == "PE-PARTIAL" and row.get("against_voucher_no") == si_a.name
                ),
                ple_before,
            )

            # B already has a 3,000 prior allocation from the same voucher.  A 2,000 second
            # partial fits its own 6,000 cap; then a further 1,001 must be rejected.  A
            # voucher-wide exclusion would have hidden B's prior usage and wrongly accepted it.
            settlement.validate_payment_reconciliation(recon("PR-PARTIAL-B-2", [(si_b.name, "", "2000")]))
            simulate_native([(si_b.name, "PE-PARTIAL-B-2", "2000")])
            state_b = settlement._posted_invoice_state(si_b.name, si_b.company)
            self.assertEqual(state_b["advance"], Decimal("5000"))
            self.assertEqual(len(state_b["advance_allocations"]), 2)
            self.assertEqual(len(active_evidence(si_b.name)), 2)

            with self.assertRaises(rt.frappe.ValidationError):
                settlement.validate_payment_reconciliation(
                    recon("PR-PARTIAL-OVER-B", [(si_b.name, "", "1001")])
                )
            self.assertEqual(len(active_evidence(si_b.name)), 2)

            # A non-active row is audit history: an equal-key insert must not reactivate it.
            stale_entry = {
                "invoice": si_a.name,
                "company": si_a.company,
                "voucher_type": "Payment Entry",
                "voucher_no": "PE-PARTIAL",
                "voucher_detail_no": "",
                "allocation_key": "stale|evidence",
                "classification": "Unallocated Advance",
                "amount": "5000",
                "effective_date": "2026-04-02",
                "reason": "stale test row",
            }
            settlement._upsert_evidence(stale_entry)
            stale_key = settlement._evidence_key(
                invoice=si_a.name,
                voucher_type="Payment Entry",
                voucher_no="PE-PARTIAL",
                allocation_key="stale|evidence",
                classification="Unallocated Advance",
                amount=settlement._amount_key("5000"),
            )
            rt.frappe.db.set_value("IPC Advance Settlement Evidence", stale_key, "status", "Superseded")
            settlement._upsert_evidence(stale_entry, reactivate=False)
            self.assertEqual(
                rt.frappe.db.get_value("IPC Advance Settlement Evidence", stale_key, "status"),
                "Superseded",
            )

    def test_equal_amount_evidence_uses_source_to_avoid_cross_classification(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            _seed_settlement_accounts(rt)
            si = _raw_sales_invoice(rt, "SI-EQUAL-SOURCE")
            rt.env.insert_raw(
                "Payment Entry",
                {
                    "name": "PE-EQUAL-SOURCE",
                    "docstatus": 1,
                    "posting_date": "2026-02-01",
                    "company": si.company,
                    "party_type": "Customer",
                    "party": si.customer,
                    "project": si.project,
                    "paid_amount": "0",
                    "unallocated_amount": "0",
                    "book_advance_payments_in_separate_party_account": 0,
                    "paid_from_account_currency": si.currency,
                    "references": [
                        {
                            "name": "PE-EQUAL-ORDER",
                            "reference_doctype": "Sales Invoice",
                            "reference_name": si.name,
                            "allocated_amount": "1000",
                            "advance_voucher_type": "Sales Order",
                            "advance_voucher_no": "SO-EQUAL",
                        },
                        {
                            "name": "PE-EQUAL-PLAIN",
                            "reference_doctype": "Sales Invoice",
                            "reference_name": si.name,
                            "allocated_amount": "1000",
                        },
                    ],
                    "deductions": [],
                },
            )
            for detail in ("PE-EQUAL-ORDER", "PE-EQUAL-PLAIN"):
                rt.env.insert_raw(
                    "Payment Ledger Entry",
                    {
                        "name": f"PLE-{detail}",
                        "company": si.company,
                        "voucher_type": "Payment Entry",
                        "voucher_no": "PE-EQUAL-SOURCE",
                        "voucher_detail_no": detail,
                        "against_voucher_type": "Sales Invoice",
                        "against_voucher_no": si.name,
                        "posting_date": "2026-04-02",
                        "amount": "-1000",
                        "amount_in_account_currency": "-1000",
                        "delinked": 0,
                    },
                )
            rt.env.insert_raw(
                "Advance Payment Ledger Entry",
                {
                    "name": "APLE-EQUAL",
                    "company": si.company,
                    "voucher_type": "Payment Entry",
                    "voucher_no": "PE-EQUAL-SOURCE",
                    "against_voucher_type": "Sales Order",
                    "against_voucher_no": "SO-EQUAL",
                    "amount": "1000",
                    "currency": si.currency,
                    "event": "Adjustment",
                    "delinked": 0,
                },
            )
            for detail, classification, source in (
                ("PE-EQUAL-NEEDS-ORDER", "Order Advance", "SO-EQUAL"),
                ("PE-EQUAL-NEEDS-PLAIN", "Unallocated Advance", ""),
            ):
                settlement._upsert_evidence(
                    {
                        "invoice": si.name,
                        "company": si.company,
                        "voucher_type": "Payment Entry",
                        "voucher_no": "PE-EQUAL-SOURCE",
                        "voucher_detail_no": detail,
                        "allocation_key": detail,
                        "classification": classification,
                        "source_voucher_type": "Sales Order" if source else "",
                        "source_voucher_no": source,
                        "amount": "1000",
                        "effective_date": "2026-04-02",
                        "reason": "equal-amount source test",
                    }
                )
            state = settlement._posted_invoice_state(si.name, si.company)
            self.assertEqual(state["advance"], Decimal("2000"))
            self.assertEqual(
                sorted(
                    (row["classification"], row["source_voucher_no"] or "")
                    for row in state["advance_allocations"]
                ),
                [("Order Advance", "SO-EQUAL"), ("Unallocated Advance", "")],
                "equal-amount evidence must be resolved by its native source",
            )

    def test_reconciliation_validates_each_allocation_native_effective_date(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            _seed_settlement_accounts(rt)
            ipc = _prepare_zero_cash_advance_ipc(rt, advance="6000")
            rt.frappe.session.user = "finance@test.local"
            si = _make_ipc_si(rt, ipc, advance=0)
            _unallocated_advance_pe(
                rt,
                _DictObj(
                    {
                        "company": si.company,
                        "customer": si.customer,
                        "project": si.project,
                        "currency": si.currency,
                    }
                ),
                Decimal("5000"),
                name="PE-EARLY-DATE",
                posting_date="2026-02-01",
            )

            def recon():
                return _DictObj(
                    {
                        "doctype": "Payment Reconciliation",
                        "name": "PR-EARLY-DATE",
                        "company": si.company,
                        "party_type": "Customer",
                        "party": si.customer,
                        "project": si.project,
                        "allocation": [
                            _DictObj(
                                {
                                    "invoice_type": "Sales Invoice",
                                    "invoice_number": si.name,
                                    "allocated_amount": "1000",
                                    "reference_type": "Payment Entry",
                                    "reference_name": "PE-EARLY-DATE",
                                }
                            )
                        ],
                    }
                )

            # Native "Advance Payment Date" takes the 2026-02-01 voucher date, before final
            # Commercial Approval; reconciliation today must not silently backdate it in.
            rt.frappe.db.set_value(
                "Company", si.company, "reconciliation_takes_effect_on", "Advance Payment Date"
            )
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.validate_payment_reconciliation(recon())

            # The seeded native policy takes the later invoice date, which is after approval.
            rt.frappe.db.set_value(
                "Company",
                si.company,
                "reconciliation_takes_effect_on",
                "Oldest Of Invoice Or Advance",
            )
            settlement.validate_payment_reconciliation(recon())

    def test_order_backed_reconciliation_uses_grid_source_row_and_aple(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            _seed_settlement_accounts(rt)
            ipc2 = _prepare_zero_cash_advance_ipc(rt)
            rt.frappe.session.user = "finance@test.local"
            si = _make_ipc_si(rt, ipc2, advance=0)
            pe = _order_advance_pe(
                rt,
                _DictObj(
                    {
                        "company": si.company,
                        "customer": si.customer,
                        "project": si.project,
                        "currency": si.currency,
                    }
                ),
                Decimal("6000"),
                name="PE-ORDER-RECON",
                source_no="SO-ORDER-1",
            )
            recon = _DictObj(
                {
                    "doctype": "Payment Reconciliation",
                    "name": "PR-ORDER",
                    "company": si.company,
                    "party_type": "Customer",
                    "party": si.customer,
                    "project": si.project,
                    "allocation": [
                        _DictObj(
                            {
                                "invoice_type": "Sales Invoice",
                                "invoice_number": si.name,
                                "allocated_amount": "6000",
                                "reference_type": "Payment Entry",
                                "reference_name": pe.name,
                                "reference_row": "PE-ORDER-RECON-SO",
                            }
                        )
                    ],
                }
            )
            settlement.validate_payment_reconciliation(recon)
            evidence = [
                row
                for row in rt.env.tables["IPC Advance Settlement Evidence"].values()
                if row.get("invoice") == si.name
                and row.get("voucher_no") == pe.name
                and row.get("status") == "Active"
            ]
            self.assertEqual(len(evidence), 1)
            self.assertEqual(evidence[0]["classification"], "Order Advance")
            self.assertEqual(evidence[0]["source_voucher_type"], "Sales Order")
            self.assertEqual(evidence[0]["source_voucher_no"], "SO-ORDER-1")

    def test_unreconcile_reads_ledger_and_does_not_trust_stale_advance_header(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            _account_map, _profile = _seed_settlement_accounts(rt)
            ipc1 = _seed_standalone(rt)["ipc1"]
            rt.frappe.session.user = "finance@test.local"
            si = _make_ipc_si(rt, ipc1)
            advance = Decimal(str(si.total_advance))
            advance_pe_name = f"PE-ADV-{si.name}"

            unreconcile = _DictObj(
                {
                    "doctype": "Unreconcile Payment",
                    "name": "UR-ADV",
                    "company": si.company,
                    "voucher_type": "Payment Entry",
                    "voucher_no": advance_pe_name,
                    "allocations": [
                        _DictObj(
                            {
                                "reference_doctype": "Sales Invoice",
                                "reference_name": si.name,
                                "allocated_amount": str(advance),
                            }
                        )
                    ],
                }
            )
            settlement._upsert_evidence(
                {
                    "invoice": si.name,
                    "company": si.company,
                    "voucher_type": "Payment Entry",
                    "voucher_no": advance_pe_name,
                    "voucher_detail_no": f"{advance_pe_name}-INV",
                    "allocation_key": f"{advance_pe_name}-INV",
                    "classification": "Order Advance",
                    "source_voucher_type": "Sales Order",
                    "source_voucher_no": "SO-EARLY",
                    "amount": str(advance),
                    "effective_date": si.posting_date,
                    "reason": "test advance evidence",
                }
            )
            settlement.validate_unreconcile_payment(unreconcile)
            self.assertTrue(
                all(
                    row.get("status") == "Reversed"
                    for row in rt.env.tables["IPC Advance Settlement Evidence"].values()
                )
            )

            # Native unreconciliation delinks the posted rows and reopens the invoice.  The
            # header roll-up can remain stale until the next recalculation.
            rt.env.tables["Advance Payment Ledger Entry"][f"APLE-ADV-{advance_pe_name}-{si.name}"][
                "delinked"
            ] = 1
            rt.env.tables["Payment Ledger Entry"][f"PLE-ADV-{advance_pe_name}-{si.name}"]["delinked"] = 1
            rt.env.tables["Sales Invoice"][si.name]["outstanding_amount"] = str(Decimal(str(si.grand_total)))
            rt.env.tables["Sales Invoice"][si.name]["total_advance"] = str(advance)
            rt.env.tables["Payment Entry"][advance_pe_name]["references"] = [
                {
                    "name": f"{advance_pe_name}-SO",
                    "reference_doctype": "Sales Order",
                    "reference_name": "SO-EARLY",
                    "allocated_amount": str(advance),
                }
            ]
            rt.env.tables["Payment Entry"][advance_pe_name]["unallocated_amount"] = "0"

            requirements = settlement.get_ipc_settlement_requirements(si.name)
            self.assertEqual(Decimal(requirements["advance_applied"]), Decimal("0"))

            recon = _DictObj(
                {
                    "doctype": "Payment Reconciliation",
                    "name": "PR-REAPPLY",
                    "company": si.company,
                    "party_type": "Customer",
                    "party": si.customer,
                    "project": si.project,
                    "allocation": [
                        _DictObj(
                            {
                                "invoice_type": "Sales Invoice",
                                "invoice_number": si.name,
                                "allocated_amount": str(advance),
                                "reference_type": "Payment Entry",
                                "reference_name": advance_pe_name,
                                "reference_row": f"{advance_pe_name}-SO",
                            }
                        )
                    ],
                }
            )
            # The unreconciled advance can be applied again without a permanent stale header.
            settlement.validate_payment_reconciliation(recon)
            reapply_rows = [
                row
                for row in rt.env.tables["IPC Advance Settlement Evidence"].values()
                if row.get("invoice") == si.name
                and row.get("voucher_no") == advance_pe_name
                and row.get("status") == "Active"
            ]
            self.assertEqual(len(reapply_rows), 1)
            self.assertEqual(reapply_rows[0]["classification"], "Order Advance")

    def test_reapply_after_unreconcile_keeps_previous_cash_out_of_advance(self):
        """A re-applied advance is advance, never new cash, after native unreconcile.

        Native ``Unreconcile Payment`` reverses the advance evidence and removes both the
        invoice advance child and the voucher's invoice reference.  The re-apply must read
        the retained reversed evidence, while an unrelated cash voucher on the same invoice
        remains prior cash.
        """
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            _seed_settlement_accounts(rt)
            ipc1 = _seed_standalone(rt)["ipc1"]
            rt.frappe.session.user = "finance@test.local"
            si = _make_ipc_si(rt, ipc1)
            advance = Decimal(str(si.total_advance))
            advance_name = f"PE-ADV-{si.name}"
            cash = Decimal("100.00")
            cash_name = "PE-CASH-OTHER-1"

            rt.env.insert_raw(
                "Payment Entry",
                {
                    "name": cash_name,
                    "docstatus": 1,
                    "posting_date": "2026-04-02",
                    "company": si.company,
                    "party_type": "Customer",
                    "party": si.customer,
                    "project": si.project,
                    "paid_amount": str(cash),
                    "unallocated_amount": "0",
                    "paid_from_account_currency": si.currency,
                    "references": [
                        {
                            "name": f"{cash_name}-INV",
                            "reference_doctype": "Sales Invoice",
                            "reference_name": si.name,
                            "allocated_amount": str(cash),
                        }
                    ],
                    "deductions": [],
                },
            )
            rt.env.insert_raw(
                "Payment Ledger Entry",
                {
                    "name": f"PLE-{cash_name}",
                    "company": si.company,
                    "voucher_type": "Payment Entry",
                    "voucher_no": cash_name,
                    "voucher_detail_no": f"{cash_name}-INV",
                    "against_voucher_type": "Sales Invoice",
                    "against_voucher_no": si.name,
                    "posting_date": "2026-04-02",
                    "amount": str(-cash),
                    "amount_in_account_currency": str(-cash),
                    "delinked": 0,
                },
            )

            settlement._upsert_evidence(
                {
                    "invoice": si.name,
                    "company": si.company,
                    "voucher_type": "Payment Entry",
                    "voucher_no": advance_name,
                    "voucher_detail_no": f"{advance_name}-INV",
                    "allocation_key": f"{advance_name}-INV",
                    "classification": "Order Advance",
                    "source_voucher_type": "Sales Order",
                    "source_voucher_no": "SO-EARLY",
                    "amount": str(advance),
                    "effective_date": "2026-04-02",
                    "reason": "test advance evidence",
                }
            )

            # Native unreconcile: reverse evidence, delink/re-point the advance PLE, clear the
            # invoice advance row and the voucher invoice reference, reopen the receivable.
            settlement._reverse_evidence(
                invoice=si.name,
                voucher_type="Payment Entry",
                voucher_no=advance_name,
                status=settlement.EVIDENCE_REVERSED,
                reason="Native unreconcile",
            )
            adv_ple = rt.env.tables["Payment Ledger Entry"][f"PLE-ADV-{advance_name}-{si.name}"]
            adv_ple["delinked"] = 1
            adv_ple["against_voucher_type"] = "Payment Entry"
            adv_ple["against_voucher_no"] = advance_name
            invoice_row = rt.env.tables["Sales Invoice"][si.name]
            invoice_row["advances"] = []
            invoice_row["total_advance"] = str(advance)
            invoice_row["outstanding_amount"] = str(Decimal(str(si.grand_total)) - cash)
            advance_pe = rt.env.tables["Payment Entry"][advance_name]
            advance_pe["references"] = []
            advance_pe["unallocated_amount"] = str(advance)

            # Native Payment Reconciliation re-applies the still-unallocated advance.  It
            # creates a new invoice reference but cannot recreate the invoice advance row.
            advance_pe["references"] = [
                {
                    "name": f"{advance_name}-INV-2",
                    "reference_doctype": "Sales Invoice",
                    "reference_name": si.name,
                    "allocated_amount": str(advance),
                }
            ]
            advance_pe["unallocated_amount"] = "0"
            rt.env.insert_raw(
                "Payment Ledger Entry",
                {
                    "name": f"PLE-ADV-{advance_name}-REAPPLY",
                    "company": si.company,
                    "voucher_type": "Payment Entry",
                    "voucher_no": advance_name,
                    "voucher_detail_no": None,
                    "against_voucher_type": "Sales Invoice",
                    "against_voucher_no": si.name,
                    "posting_date": "2026-04-02",
                    "amount": str(-advance),
                    "amount_in_account_currency": str(-advance),
                    "delinked": 0,
                },
            )

            state = settlement._posted_invoice_state(si.name, si.company)
            self.assertEqual(state["advance"], advance)
            self.assertEqual(state["advance_by_voucher"][("Payment Entry", advance_name)], advance)
            self.assertEqual(state["allocated"], advance + cash)
            self.assertEqual(
                [row["classification"] for row in state["advance_allocations"]],
                ["Order Advance"],
            )

            usage, allocated = settlement._sum_prior_usage(si.name, company=si.company, state=state)
            prior_cash = (allocated - advance) - sum(usage.values(), Decimal("0"))
            self.assertEqual(prior_cash, cash)
            self.assertTrue(settlement._voucher_is_advance_receipt("Payment Entry", advance_name, si.company))

    def test_advance_evidence_rejects_direct_insert_and_update(self):
        with _slice2c_runtime() as rt, patch.dict(sys.modules):
            settlement = _load_settlement(rt)
            sys.modules[settlement.__name__] = settlement
            controller = slice2c._load_pure_module(
                "construction.construction.doctype.ipc_advance_settlement_evidence.ipc_advance_settlement_evidence",
                "construction/construction/doctype/ipc_advance_settlement_evidence/ipc_advance_settlement_evidence.py",
            )
            doctype = "IPC Advance Settlement Evidence"
            rt.env.controllers[doctype] = controller.IPCAdvanceSettlementEvidence
            rt.env.tables.setdefault(doctype, {})
            record = {
                "invoice": "SI-IPC-1",
                "company": "NM Contracting",
                "voucher_type": "Payment Entry",
                "voucher_no": "PE-1",
                "classification": settlement.BASIS_CASH,
                "amount": "100.00",
                "effective_date": "2026-04-02",
            }

            forged = rt.frappe.get_doc({"doctype": doctype, "evidence_key": "forged", **record})
            with self.assertRaises(rt.frappe.PermissionError):
                forged.insert(ignore_permissions=True)

            settlement._upsert_evidence(record)
            (name,) = rt.env.tables[doctype]
            evidence = rt.frappe.get_doc(doctype, name)
            evidence.amount = "200.00"
            with self.assertRaises(rt.frappe.PermissionError):
                evidence.save(ignore_permissions=True)
            self.assertEqual(Decimal(rt.env.tables[doctype][name]["amount"]), Decimal("100.00"))

    def test_approved_account_profile_authorization_and_company_scope(self):
        with _slice2c_runtime() as rt:
            env = rt.env
            slice2c._seed_roles_and_master(env)
            _seed_settlement_accounts(rt)
            env.tables["Company"]["NM Contracting"]["default_currency"] = "EGP"
            env.insert_raw("Company", {"name": "OTHER", "default_currency": "EGP"})
            env.insert_raw(
                "Account",
                {
                    "name": "Other Co Account",
                    "company": "OTHER",
                    "account_currency": "EGP",
                    "account_type": "Expense Account",
                    "is_group": 0,
                },
            )
            env.insert_raw(
                "Cost Center",
                {"name": "CC-OTHER", "company": "OTHER", "is_group": 0},
            )
            env.insert_raw(
                "Cost Center",
                {"name": "CC-NM", "company": "NM Contracting", "is_group": 0},
            )
            profile_ctrl = slice2c._load_pure_module(
                "construction.construction.doctype.ipc_financial_account_profile.ipc_financial_account_profile",
                "construction/construction/doctype/ipc_financial_account_profile/ipc_financial_account_profile.py",
            )
            sys.modules[
                "construction.construction.doctype.ipc_financial_account_profile.ipc_financial_account_profile"
            ] = profile_ctrl
            env.controllers["IPC Financial Account Profile"] = profile_ctrl.IPCFinancialAccountProfile

            profile = rt.frappe.get_doc(ACCOUNT_PROFILE, "IPC-ACC-NM Contracting")
            rt.frappe.session.user = "mgr@test.local"
            profile.accounts[0].cost_center = "CC-NM"
            profile.save(ignore_permissions=True)
            self.assertTrue(profile.approved_by)
            self.assertEqual(
                rt.frappe.get_doc(ACCOUNT_PROFILE, profile.name).accounts[0].cost_center, "CC-NM"
            )

            # A non-Finance user cannot edit an Approved mapping even with generic write access.
            rt.frappe.session.user = "qs@test.local"
            non_finance = rt.frappe.get_doc(ACCOUNT_PROFILE, profile.name)
            non_finance.accounts[0].cost_center = "CC-NM"
            with self.assertRaises(rt.frappe.PermissionError):
                non_finance.save(ignore_permissions=True)

            # A non-Finance user cannot reopen/retire an Approved mapping by flipping status.
            rt.frappe.session.user = "qs@test.local"
            reopen = rt.frappe.get_doc(ACCOUNT_PROFILE, profile.name)
            reopen.status = "Draft"
            with self.assertRaises(rt.frappe.PermissionError):
                reopen.save(ignore_permissions=True)

            # A non-Finance user cannot approve a Draft mapping.
            rt.frappe.session.user = "mgr@test.local"
            draft = rt.frappe.get_doc(ACCOUNT_PROFILE, profile.name)
            draft.status = "Draft"
            draft.save(ignore_permissions=True)
            rt.frappe.session.user = "qs@test.local"
            pending = rt.frappe.get_doc(ACCOUNT_PROFILE, profile.name)
            pending.status = "Approved"
            with self.assertRaises(rt.frappe.PermissionError):
                pending.save(ignore_permissions=True)

            # Finance cannot point the mapping at another company's account or cost center.
            rt.frappe.session.user = "mgr@test.local"
            cross_company = rt.frappe.get_doc(ACCOUNT_PROFILE, profile.name)
            cross_company.accounts[0].account = "Other Co Account"
            with self.assertRaises(rt.frappe.ValidationError):
                cross_company.save(ignore_permissions=True)
            cross_cost = rt.frappe.get_doc(ACCOUNT_PROFILE, profile.name)
            cross_cost.accounts[0].cost_center = "CC-OTHER"
            with self.assertRaises(rt.frappe.ValidationError):
                cross_cost.save(ignore_permissions=True)

            # The company itself is immutable after creation.
            other_company = rt.frappe.get_doc(ACCOUNT_PROFILE, profile.name)
            other_company.company = "OTHER"
            with self.assertRaises(rt.frappe.ValidationError):
                other_company.save(ignore_permissions=True)

    def test_native_fx_bank_receipt_and_exchange_rows_are_not_blanket_rejected(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            account_map, _profile = _seed_settlement_accounts(rt)
            ipc1 = _seed_standalone(rt)["ipc1"]
            rt.frappe.session.user = "finance@test.local"
            si = _make_ipc_si(rt, ipc1)
            outstanding = Decimal(str(si.outstanding_amount))
            deductions = _full_deductions(settlement, ipc1, account_map)
            deductions.append(
                _DictObj(
                    {
                        "is_exchange_gain_loss": 1,
                        "amount": "10",
                        "account": "FX Gain Loss",
                        "description": "",
                    }
                )
            )
            fx_receipt = _DictObj(
                {
                    "doctype": "Payment Entry",
                    "name": "PE-FX-BANK",
                    "docstatus": 0,
                    "posting_date": "2026-04-03",
                    "company": "NM Contracting",
                    "party_type": "Customer",
                    "party": "NUCA Client",
                    "project": "PROJ-NM",
                    "paid_amount": "0",
                    "paid_from_account_currency": "EGP",
                    "paid_to_account_currency": "USD",
                    "source_exchange_rate": "1",
                    "target_exchange_rate": "0.02",
                    "references": [
                        _DictObj(
                            {
                                "reference_doctype": "Sales Invoice",
                                "reference_name": si.name,
                                "allocated_amount": str(outstanding),
                            }
                        )
                    ],
                    "deductions": deductions,
                }
            )
            # A foreign bank account is native FX: paid_from stays the invoice/party currency.
            settlement.validate_payment_entry(fx_receipt)

            # A Journal Entry bank/cash row in a foreign account currency uses the native
            # company-currency debit (not the account-currency debit) for the settlement
            # identity, so document and company currency stay separate.
            rt.env.insert_raw(
                "Account",
                {
                    "name": "USD Cash",
                    "company": "NM Contracting",
                    "account_currency": "USD",
                    "account_type": "Cash",
                    "is_group": 0,
                },
            )
            fx_cash_journal = _DictObj(
                {
                    "doctype": "Journal Entry",
                    "name": "JE-FX-CASH",
                    "docstatus": 0,
                    "posting_date": "2026-04-03",
                    "company": "NM Contracting",
                    "accounts": [
                        _DictObj(
                            {
                                "account": "USD Cash",
                                "reference_type": "",
                                "reference_name": "",
                                "debit_in_account_currency": "100",
                                "debit": "5000",
                                "credit_in_account_currency": "0",
                                "credit": "0",
                                "account_currency": "USD",
                                "party": "",
                                "project": "",
                                "cost_center": "",
                                "user_remark": "",
                            }
                        ),
                        _DictObj(
                            {
                                "account": "WHT Receivable",
                                "reference_type": "Sales Invoice",
                                "reference_name": si.name,
                                "debit_in_account_currency": "0",
                                "debit": "0",
                                "credit_in_account_currency": "5000",
                                "credit": "5000",
                                "account_currency": "EGP",
                                "party": "NUCA Client",
                                "project": "PROJ-NM",
                                "cost_center": "",
                                "user_remark": "",
                            }
                        ),
                    ],
                }
            )
            settlement.validate_journal_entry(fx_cash_journal)

            # A Journal Entry exchange gain/loss row is a native FX row, not a component.
            journal = _je_for_invoice(
                settlement, si, ipc1, account_map, posting_date="2026-04-03", name="JE-FX"
            )
            journal.accounts.append(
                _DictObj(
                    {
                        "account": "FX Gain Loss",
                        "reference_type": "",
                        "reference_name": "",
                        "debit_in_account_currency": "5",
                        "credit_in_account_currency": "0",
                        "party": "",
                        "project": "",
                        "cost_center": "",
                        "user_remark": "",
                    }
                )
            )
            settlement.validate_journal_entry(journal)

    def test_native_ledger_field_projections_match_installed_vendor_schema(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            if not VENDOR_ERPNEXT_ROOT.exists():
                self.skipTest("ERPNext vendor checkout is not available")
            doctypes = VENDOR_ERPNEXT_ROOT / "erpnext" / "accounts" / "doctype"

            def fields(relative):
                data = json.loads((doctypes / relative).read_text(encoding="utf-8"))
                return {field["fieldname"] for field in data.get("fields", [])}

            sales_invoice = fields("sales_invoice/sales_invoice.json")
            projected = set(settlement._SALES_INVOICE_CURRENT_FIELDS)
            # Parent correction: Sales Invoice has no native advance_paid field.
            self.assertNotIn("advance_paid", projected)
            self.assertIn("is_ipc_invoice", projected)
            custom = {"is_ipc_invoice", "active_ipc_lock"}
            framework = {"name", "docstatus", "idx"}
            self.assertTrue(
                projected - custom - framework <= sales_invoice,
                projected - custom - framework - sales_invoice,
            )
            install_source = (APP_ROOT / "construction" / "install.py").read_text(encoding="utf-8")
            for fieldname in custom:
                self.assertIn(f'"{fieldname}"', install_source)

            self.assertTrue(
                set(settlement._SALES_INVOICE_ADVANCE_FRESH_FIELDS) - framework
                <= fields("sales_invoice_advance/sales_invoice_advance.json")
            )
            self.assertTrue(
                set(settlement._PE_CURRENT_FIELDS) - framework <= fields("payment_entry/payment_entry.json")
            )
            self.assertTrue(
                set(settlement._PE_REFERENCE_FRESH_FIELDS) - framework
                <= fields("payment_entry_reference/payment_entry_reference.json")
            )
            self.assertIn(
                "reconcile_effect_on",
                settlement._PE_REFERENCE_FRESH_FIELDS,
            )
            self.assertTrue(
                set(settlement._PE_DEDUCTION_FRESH_FIELDS) - framework
                <= fields("payment_entry_deduction/payment_entry_deduction.json")
            )
            self.assertTrue(
                set(settlement._JE_ACCOUNT_FRESH_FIELDS) - framework
                <= fields("journal_entry_account/journal_entry_account.json")
            )
            self.assertIn("is_advance", settlement._JE_ACCOUNT_FRESH_FIELDS)
            self.assertIn("advance_voucher_type", settlement._JE_ACCOUNT_FRESH_FIELDS)
            payment_ledger = fields("payment_ledger_entry/payment_ledger_entry.json")
            self.assertTrue(
                {
                    "posting_date",
                    "voucher_type",
                    "voucher_no",
                    "voucher_detail_no",
                    "against_voucher_type",
                    "against_voucher_no",
                    "amount",
                    "amount_in_account_currency",
                    "delinked",
                }
                <= payment_ledger
            )
            advance_ledger = fields("advance_payment_ledger_entry/advance_payment_ledger_entry.json")
            self.assertTrue(
                {
                    "voucher_type",
                    "voucher_no",
                    "against_voucher_type",
                    "against_voucher_no",
                    "amount",
                    "event",
                    "delinked",
                }
                <= advance_ledger
            )
            # Installed APLE has no invoice link, detail column or posting date.
            self.assertNotIn("voucher_detail_no", advance_ledger)
            self.assertNotIn("posting_date", advance_ledger)
            self.assertFalse(
                any(
                    field.get("fieldtype") == "Link" and field.get("options") == "Sales Invoice"
                    for field in json.loads(
                        (
                            APP_ROOT
                            / "construction/construction/doctype"
                            / "ipc_advance_settlement_evidence"
                            / "ipc_advance_settlement_evidence.json"
                        ).read_text(encoding="utf-8")
                    )["fields"]
                )
            )

    def test_order_backed_and_same_source_split_use_exact_ple_allocation(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            _seed_settlement_accounts(rt)
            si_a = _raw_sales_invoice(rt, "SI-SPLIT-A")
            si_b = _raw_sales_invoice(rt, "SI-SPLIT-B")
            rt.env.insert_raw(
                "Payment Entry",
                {
                    "name": "PE-SPLIT",
                    "docstatus": 1,
                    "posting_date": "2026-02-01",
                    "company": si_a.company,
                    "party_type": "Customer",
                    "party": si_a.customer,
                    "project": si_a.project,
                    "paid_amount": "0",
                    "unallocated_amount": "0",
                    "book_advance_payments_in_separate_party_account": 0,
                    "paid_from_account_currency": si_a.currency,
                    "references": [
                        {
                            "name": "PE-SPLIT-A",
                            "reference_doctype": "Sales Invoice",
                            "reference_name": si_a.name,
                            "allocated_amount": "6000",
                            "reconcile_effect_on": "2026-04-02",
                            "advance_voucher_type": "Sales Order",
                            "advance_voucher_no": "SO-SHARED",
                        },
                        {
                            "name": "PE-SPLIT-B",
                            "reference_doctype": "Sales Invoice",
                            "reference_name": si_b.name,
                            "allocated_amount": "4000",
                            "reconcile_effect_on": "2026-04-02",
                            "advance_voucher_type": "Sales Order",
                            "advance_voucher_no": "SO-SHARED",
                        },
                    ],
                    "deductions": [],
                },
            )
            for invoice, detail, amount in (
                (si_a.name, "PE-SPLIT-A", "6000"),
                (si_b.name, "PE-SPLIT-B", "4000"),
            ):
                rt.env.insert_raw(
                    "Payment Ledger Entry",
                    {
                        "name": f"PLE-{invoice}",
                        "company": si_a.company,
                        "voucher_type": "Payment Entry",
                        "voucher_no": "PE-SPLIT",
                        "voucher_detail_no": detail,
                        "against_voucher_type": "Sales Invoice",
                        "against_voucher_no": invoice,
                        "posting_date": "2026-04-02",
                        "amount": f"-{amount}",
                        "amount_in_account_currency": f"-{amount}",
                        "delinked": 0,
                    },
                )
            # One source order feeds two exact invoice allocations.  APLE cannot link to the
            # invoice and only exposes the shared source total, so the PLE/reference detail is
            # what must drive each invoice's amount.
            rt.env.insert_raw(
                "Advance Payment Ledger Entry",
                {
                    "name": "APLE-SHARED",
                    "company": si_a.company,
                    "voucher_type": "Payment Entry",
                    "voucher_no": "PE-SPLIT",
                    "against_voucher_type": "Sales Order",
                    "against_voucher_no": "SO-SHARED",
                    "amount": "10000",
                    "currency": si_a.currency,
                    "event": "Adjustment",
                    "delinked": 0,
                },
            )

            state_a = settlement._posted_invoice_state(si_a.name, si_a.company)
            state_b = settlement._posted_invoice_state(si_b.name, si_b.company)
            self.assertEqual(state_a["advance"], Decimal("6000"))
            self.assertEqual(state_b["advance"], Decimal("4000"))
            self.assertEqual(state_a["advance_allocations"][0]["source_voucher_no"], "SO-SHARED")
            self.assertEqual(state_a["advance_allocations"][0]["classification"], "Order Advance")

    def test_separate_party_advance_without_aple_still_classifies(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            _seed_settlement_accounts(rt)
            si = _raw_sales_invoice(rt, "SI-SEPARATE")
            rt.env.insert_raw(
                "Payment Entry",
                {
                    "name": "PE-SEPARATE",
                    "docstatus": 1,
                    "posting_date": "2026-02-01",
                    "company": si.company,
                    "party_type": "Customer",
                    "party": si.customer,
                    "project": si.project,
                    "paid_amount": "0",
                    "unallocated_amount": "0",
                    "book_advance_payments_in_separate_party_account": 1,
                    "paid_from_account_currency": si.currency,
                    "references": [
                        {
                            "name": "PE-SEPARATE-INV",
                            "reference_doctype": "Sales Invoice",
                            "reference_name": si.name,
                            "allocated_amount": "2500",
                            "reconcile_effect_on": "2026-04-02",
                        }
                    ],
                    "deductions": [],
                },
            )
            rt.env.insert_raw(
                "Payment Ledger Entry",
                {
                    "name": "PLE-SEPARATE",
                    "company": si.company,
                    "voucher_type": "Payment Entry",
                    "voucher_no": "PE-SEPARATE",
                    "voucher_detail_no": "PE-SEPARATE-INV",
                    "against_voucher_type": "Sales Invoice",
                    "against_voucher_no": si.name,
                    "posting_date": "2026-04-02",
                    "amount": "-2500",
                    "amount_in_account_currency": "-2500",
                    "delinked": 0,
                },
            )
            # A separate-party advance without an order source has no APLE by design.
            self.assertFalse(
                any(
                    row.get("voucher_no") == "PE-SEPARATE"
                    for row in rt.env.tables["Advance Payment Ledger Entry"].values()
                )
            )
            state = settlement._posted_invoice_state(si.name, si.company)
            self.assertEqual(state["advance"], Decimal("2500"))
            self.assertEqual(
                state["advance_allocations"][0]["classification"],
                "Separate Party Advance",
            )

    def test_source_aple_missing_fails_closed_instead_of_becoming_cash(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            _seed_settlement_accounts(rt)
            si = _raw_sales_invoice(rt, "SI-NO-APLE")
            rt.env.insert_raw(
                "Payment Entry",
                {
                    "name": "PE-NO-APLE",
                    "docstatus": 1,
                    "posting_date": "2026-02-01",
                    "company": si.company,
                    "party_type": "Customer",
                    "party": si.customer,
                    "project": si.project,
                    "paid_amount": "0",
                    "unallocated_amount": "0",
                    "book_advance_payments_in_separate_party_account": 0,
                    "paid_from_account_currency": si.currency,
                    "references": [
                        {
                            "name": "PE-NO-APLE-INV",
                            "reference_doctype": "Sales Invoice",
                            "reference_name": si.name,
                            "allocated_amount": "1000",
                            "reconcile_effect_on": "2026-04-02",
                            "advance_voucher_type": "Sales Order",
                            "advance_voucher_no": "SO-MISSING-APLE",
                        }
                    ],
                    "deductions": [],
                },
            )
            rt.env.insert_raw(
                "Payment Ledger Entry",
                {
                    "name": "PLE-NO-APLE",
                    "company": si.company,
                    "voucher_type": "Payment Entry",
                    "voucher_no": "PE-NO-APLE",
                    "voucher_detail_no": "PE-NO-APLE-INV",
                    "against_voucher_type": "Sales Invoice",
                    "against_voucher_no": si.name,
                    "posting_date": "2026-04-02",
                    "amount": "-1000",
                    "amount_in_account_currency": "-1000",
                    "delinked": 0,
                },
            )
            with self.assertRaises(rt.frappe.ValidationError):
                settlement._posted_invoice_state(si.name, si.company)

    def test_invoice_scoped_evidence_resolves_unallocated_advance_without_aple(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            _seed_settlement_accounts(rt)
            si = _raw_sales_invoice(rt, "SI-EVIDENCE")
            rt.env.insert_raw(
                "Payment Entry",
                {
                    "name": "PE-EVIDENCE",
                    "docstatus": 1,
                    "posting_date": "2026-02-01",
                    "company": si.company,
                    "party_type": "Customer",
                    "party": si.customer,
                    "project": si.project,
                    "paid_amount": "0",
                    "unallocated_amount": "0",
                    "book_advance_payments_in_separate_party_account": 0,
                    "paid_from_account_currency": si.currency,
                    "references": [
                        {
                            "name": "PE-EVIDENCE-INV",
                            "reference_doctype": "Sales Invoice",
                            "reference_name": si.name,
                            "allocated_amount": "1500",
                            "reconcile_effect_on": "2026-04-02",
                        }
                    ],
                    "deductions": [],
                },
            )
            rt.env.insert_raw(
                "Payment Ledger Entry",
                {
                    "name": "PLE-EVIDENCE",
                    "company": si.company,
                    "voucher_type": "Payment Entry",
                    "voucher_no": "PE-EVIDENCE",
                    "voucher_detail_no": "PE-EVIDENCE-INV",
                    "against_voucher_type": "Sales Invoice",
                    "against_voucher_no": si.name,
                    "posting_date": "2026-02-01",
                    "amount": "-1500",
                    "amount_in_account_currency": "-1500",
                    "delinked": 0,
                },
            )
            # Native rows are intentionally indistinguishable from cash: no APLE and the
            # invoice reference has no advance marker.
            cash_state = settlement._posted_invoice_state(si.name, si.company)
            self.assertEqual(cash_state["advance"], Decimal("0"))
            settlement._upsert_evidence(
                {
                    "invoice": si.name,
                    "company": si.company,
                    "voucher_type": "Payment Entry",
                    "voucher_no": "PE-EVIDENCE",
                    "voucher_detail_no": "PE-EVIDENCE-INV",
                    "allocation_key": "PE-EVIDENCE-INV",
                    "classification": "Unallocated Advance",
                    "amount": "1500",
                    "effective_date": "2026-02-01",
                    "reason": "test evidence",
                }
            )
            advance_state = settlement._posted_invoice_state(si.name, si.company)
            self.assertEqual(advance_state["advance"], Decimal("1500"))
            self.assertEqual(
                advance_state["advance_allocations"][0]["classification"],
                "Unallocated Advance",
            )

    def test_native_reconcile_effect_date_beats_invoice_date(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            _account_map, _profile = _seed_settlement_accounts(rt)
            ipc1 = _seed_standalone(rt)["ipc1"]
            rt.frappe.session.user = "finance@test.local"
            si = _make_ipc_si(rt, ipc1)
            advance = Decimal(str(si.total_advance))
            advance_pe_name = f"PE-ADV-{si.name}"

            # The invoice is inside the approved period, but the native allocation took effect
            # earlier (a stale/backdated reconcile_effect_on).  D-04 must use the native date,
            # not the invoice date.
            backdated_native = _pe(
                name=advance_pe_name,
                docstatus=1,
                posting_date="2026-02-01",
                references=[(si.name, advance)],
                deductions=[],
            )
            backdated_native.references[0]["reconcile_effect_on"] = "2026-03-01"
            backdated_native._action = "update_after_submit"
            backdated_native._doc_before_save = _DictObj({"name": advance_pe_name, "docstatus": 1})
            with self.assertRaises(rt.frappe.ValidationError):
                settlement.before_update_after_submit_payment_entry(backdated_native)

            native_after_invoice = _pe(
                name=advance_pe_name,
                docstatus=1,
                posting_date="2026-02-01",
                references=[(si.name, advance)],
                deductions=[],
            )
            native_after_invoice.references[0]["reconcile_effect_on"] = "2026-04-05"
            native_after_invoice._action = "update_after_submit"
            native_after_invoice._doc_before_save = _DictObj({"name": advance_pe_name, "docstatus": 1})
            settlement.before_update_after_submit_payment_entry(native_after_invoice)

    def test_ordinary_non_ipc_reference_keeps_native_path_and_writes_no_evidence(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            slice2c._seed_roles_and_master(rt.env)
            _seed_settlement_accounts(rt)
            si = _raw_sales_invoice(rt, "SI-ORDINARY", is_ipc_invoice=0)
            pe = _pe(
                name="PE-ORDINARY",
                references=[(si.name, "1000")],
                deductions=[],
            )
            rt.frappe.session.user = "finance@test.local"
            settlement.validate_payment_entry(pe)
            settlement.before_submit_payment_entry(pe)
            settlement.validate_settlement_cancellation(pe)
            settlement.validate_payment_reconciliation(
                _DictObj(
                    {
                        "doctype": "Payment Reconciliation",
                        "name": "PR-ORDINARY",
                        "company": si.company,
                        "party_type": "Customer",
                        "party": si.customer,
                        "project": si.project,
                        "allocation": [
                            _DictObj(
                                {
                                    "invoice_type": "Sales Invoice",
                                    "invoice_number": si.name,
                                    "allocated_amount": "1000",
                                    "reference_type": "Payment Entry",
                                    "reference_name": pe.name,
                                }
                            )
                        ],
                    }
                )
            )
            settlement.validate_unreconcile_payment(
                _DictObj(
                    {
                        "doctype": "Unreconcile Payment",
                        "name": "UR-ORDINARY",
                        "company": si.company,
                        "voucher_type": "Payment Entry",
                        "voucher_no": pe.name,
                        "allocations": [
                            _DictObj(
                                {
                                    "reference_doctype": "Sales Invoice",
                                    "reference_name": si.name,
                                    "allocated_amount": "1000",
                                }
                            )
                        ],
                    }
                )
            )
            self.assertFalse(rt.env.tables["IPC Advance Settlement Evidence"])

            # A disabled user is irrelevant to an ordinary non-IPC reference: no IPC user or
            # Finance-role enforcement may run on the native path.
            rt.env.add_user("disabled@test.local", ["Accountant"], enabled=0)
            rt.frappe.session.user = "disabled@test.local"
            settlement.validate_payment_entry(pe)
            settlement.validate_settlement_cancellation(pe)
            settlement.validate_journal_entry(
                _DictObj(
                    {
                        "doctype": "Journal Entry",
                        "name": "JE-ORDINARY",
                        "company": si.company,
                        "posting_date": "2026-04-02",
                        "accounts": [
                            _DictObj(
                                {
                                    "account": "Debtors",
                                    "reference_type": "Sales Invoice",
                                    "reference_name": si.name,
                                    "credit_in_account_currency": "1000",
                                }
                            )
                        ],
                    }
                )
            )

    def test_current_locking_reads_refresh_stale_snapshot_and_rollback_on_lock_failure(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            _account_map, _profile = _seed_settlement_accounts(rt)
            ipc1 = _seed_standalone(rt)["ipc1"]
            rt.frappe.session.user = "finance@test.local"
            si = _make_ipc_si(rt, ipc1)
            real_get_value = rt.frappe.db.get_value

            def stale_without_lock(doctype, filters, *args, **kwargs):
                result = real_get_value(doctype, filters, *args, **kwargs)
                if (
                    doctype == "Sales Invoice"
                    and result
                    and kwargs.get("as_dict")
                    and not kwargs.get("for_update")
                ):
                    result = _DictObj(dict(result))
                    result["outstanding_amount"] = "1"
                return result

            rt.frappe.db.get_value = stale_without_lock
            try:
                partial = _pe(
                    name="PE-CURRENT-READ",
                    references=[(si.name, "500")],
                    deductions=[],
                    posting_date="2026-04-03",
                )
                partial.docstatus = 1
                partial._action = "submit"
                partial._doc_before_save = _DictObj({"name": "PE-CURRENT-READ", "docstatus": 0})
                # A stale 1.00 snapshot would reject this; the locked current read must pass.
                settlement.before_submit_payment_entry(partial)
            finally:
                rt.frappe.db.get_value = real_get_value

            self.assertTrue(any("FOR UPDATE NOWAIT" in q for q in rt.env.sql_log))
            self.assertTrue(
                any("`tabPayment Ledger Entry`" in q and "FOR UPDATE" in q for q in rt.env.sql_log)
            )

            # A lock failure rolls the whole transaction back and refuses any later commit.
            real_sql = rt.frappe.db.sql

            def lock_conflict(query, values=(), **kwargs):
                if "FOR UPDATE NOWAIT" in " ".join(query.split()) and "tabSales Invoice" in query:
                    raise rt.frappe.QueryTimeoutError("simulated lock timeout")
                return real_sql(query, values, **kwargs)

            rt.frappe.db.sql = lock_conflict
            try:
                with self.assertRaises(rt.frappe.QueryTimeoutError):
                    settlement.before_submit_payment_entry(partial)
            finally:
                rt.frappe.db.sql = real_sql
            self.assertGreaterEqual(rt.env.rollbacks, 1)
            self.assertTrue(rt.env.before_commit_callbacks)

            # A lock failure on the locking Payment Ledger Entry current read and on a locking
            # child-table read must also roll back and refuse commit.
            for table in ("tabPayment Ledger Entry", "tabPayment Entry Reference"):
                before = rt.env.rollbacks

                def lock_table(query, values=(), _table=table, **kwargs):
                    if "FOR UPDATE" in " ".join(query.split()) and _table in query:
                        raise rt.frappe.QueryDeadlockError("simulated deadlock")
                    return real_sql(query, values, **kwargs)

                rt.frappe.db.sql = lock_table
                try:
                    with self.assertRaises(rt.frappe.QueryTimeoutError):
                        settlement.before_submit_payment_entry(partial)
                finally:
                    rt.frappe.db.sql = real_sql
                self.assertGreater(rt.env.rollbacks, before)

            # The locking ``get_value`` path has the same rollback/refusal semantics.
            def lock_get_value(doctype, filters, *args, **kwargs):
                if kwargs.get("for_update") and doctype == "Sales Invoice":
                    raise rt.frappe.QueryDeadlockError("simulated get_value deadlock")
                return real_get_value(doctype, filters, *args, **kwargs)

            before = rt.env.rollbacks
            rt.frappe.db.get_value = lock_get_value
            try:
                with self.assertRaises(rt.frappe.QueryTimeoutError):
                    settlement.before_submit_payment_entry(partial)
            finally:
                rt.frappe.db.get_value = real_get_value
            self.assertGreater(rt.env.rollbacks, before)


class TestSlice3AEvidenceSnapshots(unittest.TestCase):
    """Regression: live child documents are not mappings, and evidence must survive updates."""

    def test_row_dict_accepts_child_documents_and_mappings(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)

            class ChildRow:
                def as_dict(self):
                    return {"name": "ROW-1", "amount": "10"}

            self.assertEqual(settlement._row_dict(ChildRow()), {"name": "ROW-1", "amount": "10"})
            self.assertEqual(settlement._row_dict({"name": "ROW-2"}), {"name": "ROW-2"})
            self.assertIsNone(settlement._row_dict(None))

    def test_replace_evidence_preserves_unchanged_advance_pair(self):
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            calls = []
            with (
                patch.object(settlement, "_evidence_table_available", return_value=True),
                patch.object(
                    settlement,
                    "_reverse_evidence",
                    side_effect=lambda **kwargs: calls.append(("reverse", kwargs)),
                ),
                patch.object(
                    settlement,
                    "_upsert_evidence",
                    side_effect=lambda entry: calls.append(("upsert", entry)),
                ),
            ):
                settlement._replace_evidence(
                    {("INV-1", "Payment Entry", "PE-1")},
                    [],
                    reason="native update after submit",
                    preserve_pairs={("INV-1", "Payment Entry", "PE-1")},
                )
                self.assertEqual(calls, [])

                settlement._replace_evidence(
                    {("INV-1", "Payment Entry", "PE-2")},
                    [],
                    reason="allocation removed",
                )
                self.assertEqual([kind for kind, _payload in calls], ["reverse"])
                self.assertEqual(calls[0][1]["voucher_no"], "PE-2")

                calls.clear()
                settlement._replace_evidence(
                    {("INV-1", "Payment Entry", "PE-3")},
                    [
                        {
                            "invoice": "INV-1",
                            "voucher_type": "Payment Entry",
                            "voucher_no": "PE-3",
                            "amount": "10",
                            "classification": "Unallocated Advance",
                        }
                    ],
                    reason="new allocation",
                )
                self.assertEqual([kind for kind, _payload in calls], ["reverse", "upsert"])


if __name__ == "__main__":
    unittest.main()


class TestNativeAllocationSignRegression(unittest.TestCase):
    def test_active_allocation_accepts_negative_native_receipts(self):
        """ERPNext posts a customer receipt as a negative PLE amount.

        A literal ``amount > 0`` filter treated every live receipt as inactive.  A fully
        reversed pair nets to zero and stays inactive.
        """
        with _slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            active = settlement._active_allocation_pairs(
                {
                    ("Payment Entry", "PE-RECEIPT"): Decimal("-116100"),
                    ("Payment Entry", "PE-REVERSED"): Decimal("0"),
                    ("Journal Entry", "JE-DEBIT-NOTE"): Decimal("500"),
                }
            )
            self.assertEqual(
                active,
                {("Payment Entry", "PE-RECEIPT"), ("Journal Entry", "JE-DEBIT-NOTE")},
            )
