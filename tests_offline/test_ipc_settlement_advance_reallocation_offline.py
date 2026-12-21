"""Offline regression for multi-period native advance re-allocation (FD-11 Check 5).

Reproduces the FD-11 Demo sequence with exact values: one unallocated native advance
Payment Entry (39,600.00) partially allocated 14,700.00 to SI-1, then re-validated and
allocated 15,000.00 more to SI-2, leaving 9,900.00 unallocated.  Covers both the float
document-amount regression (``AttributeError: 'float' object has no attribute 'normalize'``)
and the unchanged old reference on a now-settled invoice.
"""

from __future__ import annotations

import importlib.util
import unittest
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("slice2c_advance_reallocation_harness", HERE / "test_ipc_slice_2c_offline.py")
slice2c = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(slice2c)

_DictObj = slice2c._DictObj
_seed_roles_and_master = slice2c._seed_roles_and_master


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


def _seed_fd11_like(rt):
    env = rt.env
    svc = rt.ipc_service
    _seed_roles_and_master(env)
    env.insert_raw(
        "BOQ Header",
        {"name": "BOQ-FD11", "title": "FD11 Demo", "project": "PROJ-NM", "status": "Locked"},
    )
    env.insert_raw(
        "BOQ Structure",
        {"name": "STR-FD11", "boq_header": "BOQ-FD11", "wbs_code": "1.1", "title": "Civil"},
    )
    env.insert_raw(
        "BOQ Item",
        {
            "name": "ITEM-FD11",
            "boq_header": "BOQ-FD11",
            "structure": "STR-FD11",
            "unit": "m3",
            "quantity": "1000",
            "original_qty": "1000",
            "contract_unit_price": "1000",
            "factor": "1",
            "is_variation_item": 0,
            "quantity_certified": "0",
        },
    )
    env.insert_raw(
        "Advance Recovery Policy",
        {
            "name": "ADV-FD11",
            "project": "PROJ-NM",
            "boq_header": "BOQ-FD11",
            "commercial_profile": "PROF-FD11",
            "original_advance_amount": "60000.00",
            "opening_recovered_amount": "20400.00",
            "remaining_advance_balance": "39600.00",
            "recovery_percentage": "10",
            "calculation_base": "Gross Certified Value",
            "recovery_ceiling": "60000.00",
        },
    )
    env.insert_raw(
        "Retention Policy",
        {
            "name": "RET-I-FD11",
            "project": "PROJ-NM",
            "boq_header": "BOQ-FD11",
            "commercial_profile": "PROF-FD11",
            "retention_type": "Initial Retention",
            "percentage": "5",
            "calculation_base": "Gross Certified Value",
            "cumulative_balance": "0.00",
        },
    )
    env.insert_raw(
        "Retention Policy",
        {
            "name": "RET-F-FD11",
            "project": "PROJ-NM",
            "boq_header": "BOQ-FD11",
            "commercial_profile": "PROF-FD11",
            "retention_type": "Final Retention",
            "percentage": "2",
            "calculation_base": "Gross Certified Value",
            "cumulative_balance": "0.00",
        },
    )
    env.insert_raw(
        "Contract Commercial Profile",
        {
            "name": "PROF-FD11",
            "boq_header": "BOQ-FD11",
            "project": "PROJ-NM",
            "contract_reference": "ZZ-FD11-DEMO-2026-01",
            "company": "NM Contracting",
            "customer": "NUCA Client",
            "currency": "EGP",
            "deduction_mode": "none",
            "deduction_calculation_mode": "Manual Verified Summary",
            "prices_include_vat": 0,
            "vat_rate_pct": "14",
            "vat_regime": "Law 157/2025 General (14%)",
            "vat_withholding_applies": 0,
            "vat_withholding_regime": "None",
            "tax_withholding_pct": "0",
            "negative_ipc_invoicing_enabled": 0,
            "advance_recovery_policy_reference": "ADV-FD11",
            "initial_retention_policy_reference": "RET-I-FD11",
            "final_retention_policy_reference": "RET-F-FD11",
            "ipc_numbering_policy": "IPC-{boq_header}-{###}",
            "rounding_precision": 2,
            "rounding_mode": "ROUND_HALF_UP",
            "rounding_tolerance": "0.00",
            "approval_state": "Active",
        },
    )
    env.insert_raw(
        "Progress Measurement",
        {
            "name": "PM-FD11-0",
            "boq_header": "BOQ-FD11",
            "project": "PROJ-NM",
            "status": "Accepted",
            "measurement_type": "Opening Measurement",
            "measurement_date": "2026-01-01",
            "period_cutoff_date": "2026-01-01",
            "qs_accepted_on": "2026-01-01 10:00:00",
            "is_system_opening": 1,
            "lines": [
                {
                    "name": "PM-FD11-0-L1",
                    "boq_item": "ITEM-FD11",
                    "period_qty_delta": "204",
                    "location_ref": "Zone A",
                }
            ],
        },
    )
    rt.frappe.session.user = "qs@test.local"
    ipc0 = svc.create_opening_baseline_ipc(
        "BOQ-FD11",
        "2026-01-01",
        items_payload=[{"boq_item": "ITEM-FD11", "current_certified_cum_qty": "204"}],
        financial_summary_payload=[
            {
                "component_type": "VAT Added",
                "approved_amount": "28560.00",
                "owner_certified_amount": "28560.00",
            },
            {
                "component_type": "Advance Recovery",
                "approved_amount": "20400.00",
                "owner_certified_amount": "20400.00",
            },
            {
                "component_type": "Initial Retention",
                "approved_amount": "10200.00",
                "owner_certified_amount": "10200.00",
            },
            {
                "component_type": "Final Retention",
                "approved_amount": "4080.00",
                "owner_certified_amount": "4080.00",
            },
        ],
    )
    rt.frappe.session.user = "finance@test.local"
    svc.verify_opening_baseline_finance(ipc0.name)
    rt.frappe.session.user = "comm@test.local"
    ipc0 = svc.lock_opening_baseline_ipc(ipc0.name)

    def add_period(seq, start, end, delta, cutoff, overrides):
        env.insert_raw(
            "Progress Measurement",
            {
                "name": f"PM-FD11-{seq}",
                "boq_header": "BOQ-FD11",
                "project": "PROJ-NM",
                "status": "Accepted",
                "measurement_type": "Period Measurement",
                "measurement_date": cutoff,
                "period_cutoff_date": cutoff,
                "qs_accepted_on": f"{cutoff} 10:00:00",
                "lines": [
                    {
                        "name": f"PM-FD11-{seq}-L1",
                        "boq_item": "ITEM-FD11",
                        "period_qty_delta": delta,
                        "location_ref": "Zone A",
                    }
                ],
            },
        )
        rt.frappe.session.user = "qs@test.local"
        ipc = svc.prepare_ipc_calculation("BOQ-FD11", start, end, cutoff_date=cutoff)
        svc.submit_ipc_for_certification(ipc.name)
        _finance_verify(rt, "IPC Calculation", ipc.name)
        rt.frappe.session.user = "pm@test.local"
        ipc = svc.record_consultant_certification(
            ipc.name,
            certification_basis="Internal Only",
            summary_overrides=overrides,
            net_override_reason_code="CONTRACT_DEDUCTIONS",
            net_override_reason="FD11 demo manual verified summary",
        )
        _finance_verify(rt, "IPC Calculation", ipc.name)
        rt.frappe.session.user = "comm@test.local"
        return svc.approve_ipc_commercial(ipc.name)

    ipc1 = add_period(
        1,
        "2026-01-02",
        "2026-02-28",
        "147",
        "2026-02-28",
        [
            {
                "component_type": "VAT Added",
                "owner_certified_amount": "20580.00",
                "approved_amount": "20580.00",
            },
            {
                "component_type": "Advance Recovery",
                "owner_certified_amount": "14700.00",
                "approved_amount": "14700.00",
            },
            {
                "component_type": "Initial Retention",
                "owner_certified_amount": "7350.00",
                "approved_amount": "7350.00",
            },
            {
                "component_type": "Final Retention",
                "owner_certified_amount": "2940.00",
                "approved_amount": "2940.00",
            },
        ],
    )
    ipc2 = add_period(
        2,
        "2026-03-01",
        "2026-03-31",
        "150",
        "2026-03-31",
        [
            {
                "component_type": "VAT Added",
                "owner_certified_amount": "21000.00",
                "approved_amount": "21000.00",
            },
            {
                "component_type": "Advance Recovery",
                "owner_certified_amount": "15000.00",
                "approved_amount": "15000.00",
            },
            {
                "component_type": "Initial Retention",
                "owner_certified_amount": "7500.00",
                "approved_amount": "7500.00",
            },
            {
                "component_type": "Final Retention",
                "owner_certified_amount": "3000.00",
                "approved_amount": "3000.00",
            },
        ],
    )
    return ipc0, ipc1, ipc2


def _make_si(rt, ipc, name, posting_date="2026-04-02"):
    totals = rt.ipc_bridge.compute_ipc_invoice_bridge_totals(ipc.financial_summary or ())
    grand = Decimal(str(totals["expected_invoice_grand_total"]))
    net = Decimal(str(totals["expected_invoice_net_before_vat"]))
    vat = Decimal(str(totals["vat_added"]))
    data = {
        "doctype": "Sales Invoice",
        "name": name,
        "docstatus": 1,
        "posting_date": posting_date,
        "company": ipc.company,
        "customer": ipc.customer,
        "currency": ipc.currency,
        "project": ipc.project,
        "grand_total": str(grand),
        "net_total": str(net),
        "total_taxes_and_charges": str(vat),
        "disable_rounded_total": 1,
        "is_ipc_invoice": 1,
        "outstanding_amount": str(grand),
        "total_advance": "0",
        "items": [
            {
                "item_code": "IPC-CONTRACT-WORKS",
                "qty": 1,
                "rate": str(net),
                "amount": str(net),
            }
        ],
        "ipc_summary": [
            {
                "source_certificate_type": "IPC Calculation",
                "ipc_calculation": ipc.name,
                "ipc_number": ipc.ipc_number,
                "approved_net_payable": ipc.approved_net_payable,
                "approved_snapshot_sha256": ipc.approved_snapshot_sha256,
            }
        ],
    }
    si = rt.frappe.get_doc(data)
    si.insert()
    si.submit()
    return si


def _seed_advance_pe(rt, si, name="ACC-PAY-2026-00001", amount="39600.00"):
    return rt.env.insert_raw(
        "Payment Entry",
        {
            "name": name,
            "docstatus": 1,
            "posting_date": "2026-01-15",
            "company": si.company,
            "party_type": "Customer",
            "party": si.customer,
            "project": si.project,
            "paid_amount": amount,
            "unallocated_amount": amount,
            "book_advance_payments_in_separate_party_account": 0,
            "paid_from_account_currency": si.currency,
            "references": [],
            "deductions": [],
        },
    )


def _recon_doc(si, pe_name, name, invoice, amount):
    return _DictObj(
        {
            "doctype": "Payment Reconciliation",
            "name": name,
            "company": si.company,
            "party_type": "Customer",
            "party": si.customer,
            "project": si.project,
            "allocation": [
                _DictObj(
                    {
                        "invoice_type": "Sales Invoice",
                        "invoice_number": invoice,
                        "allocated_amount": str(amount),
                        "reference_type": "Payment Entry",
                        "reference_name": pe_name,
                        "reference_row": "",
                    }
                )
            ],
        }
    )


def _simulate_native_reference(rt, pe_name, invoice, detail, amount):
    pe_row = rt.env.tables["Payment Entry"][pe_name]
    pe_row.setdefault("references", []).append(
        {
            "name": detail,
            "reference_doctype": "Sales Invoice",
            "reference_name": invoice,
            "allocated_amount": str(amount),
            "reconcile_effect_on": "2026-04-02",
        }
    )
    rt.env.insert_raw(
        "Payment Ledger Entry",
        {
            "name": f"PLE-{detail}",
            "company": pe_row["company"],
            "voucher_type": "Payment Entry",
            "voucher_no": pe_name,
            "voucher_detail_no": detail,
            "against_voucher_type": "Sales Invoice",
            "against_voucher_no": invoice,
            "posting_date": "2026-04-02",
            "amount": str(-Decimal(str(amount))),
            "amount_in_account_currency": str(-Decimal(str(amount))),
            "delinked": 0,
        },
    )


def _pe_mutation_doc(pe_row, references):
    doc = _DictObj(
        {
            "doctype": "Payment Entry",
            "name": pe_row["name"],
            "docstatus": 1,
            "posting_date": pe_row["posting_date"],
            "company": pe_row["company"],
            "party_type": pe_row["party_type"],
            "party": pe_row["party"],
            "project": pe_row["project"],
            "paid_amount": pe_row["paid_amount"],
            "paid_from_account_currency": pe_row["paid_from_account_currency"],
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
            "deductions": [],
        }
    )
    doc._action = "update_after_submit"
    doc._doc_before_save = _DictObj({"name": pe_row["name"], "docstatus": 1})
    return doc


def _seed_retention_and_cash(rt, si, je_name, pe_name, initial, final, cash):
    rt.env.insert_raw(
        "Journal Entry",
        {
            "name": je_name,
            "docstatus": 1,
            "posting_date": "2026-04-02",
            "company": si.company,
            "accounts": [
                {
                    "account": "Initial Retention Receivable",
                    "reference_type": "",
                    "reference_name": "",
                    "debit_in_account_currency": str(initial),
                    "credit_in_account_currency": "0",
                    "user_remark": "IPC-COMPONENT::Initial Retention",
                },
                {
                    "account": "Final Retention Receivable",
                    "reference_type": "",
                    "reference_name": "",
                    "debit_in_account_currency": str(final),
                    "credit_in_account_currency": "0",
                    "user_remark": "IPC-COMPONENT::Final Retention",
                },
                {
                    "account": "Debtors",
                    "reference_type": "Sales Invoice",
                    "reference_name": si.name,
                    "debit_in_account_currency": "0",
                    "credit_in_account_currency": str(initial + final),
                    "user_remark": "",
                },
            ],
        },
    )
    rt.env.insert_raw(
        "Payment Ledger Entry",
        {
            "name": f"PLE-{je_name}",
            "company": si.company,
            "voucher_type": "Journal Entry",
            "voucher_no": je_name,
            "voucher_detail_no": f"{je_name}-INV",
            "against_voucher_type": "Sales Invoice",
            "against_voucher_no": si.name,
            "posting_date": "2026-04-02",
            "amount": str(-(initial + final)),
            "amount_in_account_currency": str(-(initial + final)),
            "delinked": 0,
        },
    )
    rt.env.insert_raw(
        "Payment Entry",
        {
            "name": pe_name,
            "docstatus": 1,
            "posting_date": "2026-04-02",
            "company": si.company,
            "party_type": "Customer",
            "party": si.customer,
            "project": si.project,
            "paid_amount": str(cash),
            "unallocated_amount": "0",
            "book_advance_payments_in_separate_party_account": 0,
            "paid_from_account_currency": si.currency,
            "references": [
                {
                    "name": f"{pe_name}-INV",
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
            "name": f"PLE-{pe_name}",
            "company": si.company,
            "voucher_type": "Payment Entry",
            "voucher_no": pe_name,
            "voucher_detail_no": f"{pe_name}-INV",
            "against_voucher_type": "Sales Invoice",
            "against_voucher_no": si.name,
            "posting_date": "2026-04-02",
            "amount": str(-cash),
            "amount_in_account_currency": str(-cash),
            "delinked": 0,
        },
    )


class TestIPCAdvanceReallocationOffline(unittest.TestCase):
    def test_float_outstanding_rejection_is_validation_error_not_attribute_error(self):
        with slice2c._slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            _ipc0, ipc1, _ipc2 = _seed_fd11_like(rt)
            rt.frappe.session.user = "finance@test.local"
            si1 = _make_si(rt, ipc1, "ACC-SINV-2026-00001")
            pe = _seed_advance_pe(rt, si1)
            rt.env.tables["Sales Invoice"][si1.name]["outstanding_amount"] = 0.0
            settlement._upsert_evidence(
                {
                    "invoice": si1.name,
                    "company": si1.company,
                    "voucher_type": "Payment Entry",
                    "voucher_no": pe["name"],
                    "voucher_detail_no": "",
                    "allocation_key": "float-outstanding-test",
                    "classification": "Unallocated Advance",
                    "amount": "14700.00",
                    "effective_date": "2026-04-02",
                    "reason": "float outstanding regression",
                }
            )
            mutation = _pe_mutation_doc(pe, [(si1.name, "14700.00")])
            with self.assertRaises(rt.frappe.ValidationError) as caught:
                settlement.before_update_after_submit_payment_entry(mutation)
            self.assertNotIsInstance(caught.exception, AttributeError)
            self.assertIn("Advance allocation 14700 exceeds invoice outstanding 0", str(caught.exception))

    def test_multi_period_partial_advance_reallocation_keeps_decimal_precision(self):
        with slice2c._slice2c_runtime() as rt:
            settlement = _load_settlement(rt)
            ipc0, ipc1, ipc2 = _seed_fd11_like(rt)
            self.assertEqual(Decimal(str(ipc0.approved_net_payable)), Decimal("197880.00"))
            self.assertEqual(Decimal(str(ipc1.approved_net_payable)), Decimal("142590.00"))
            self.assertEqual(Decimal(str(ipc2.approved_net_payable)), Decimal("145500.00"))
            self.assertEqual(Decimal(str(settlement._advance_cap(ipc1))), Decimal("14700.00"))
            self.assertEqual(Decimal(str(settlement._advance_cap(ipc2))), Decimal("15000.00"))

            rt.frappe.session.user = "finance@test.local"
            si1 = _make_si(rt, ipc1, "ACC-SINV-2026-00001")
            si2 = _make_si(rt, ipc2, "ACC-SINV-2026-00002")
            self.assertEqual(Decimal(str(si1.grand_total)), Decimal("167580.00"))
            self.assertEqual(Decimal(str(si2.grand_total)), Decimal("171000.00"))
            pe = _seed_advance_pe(rt, si1, amount="39600.00")

            # Document numeric fields come back as Python floats from the database.
            rt.env.tables["Sales Invoice"][si1.name]["outstanding_amount"] = 167580.0
            rt.env.tables["Sales Invoice"][si2.name]["outstanding_amount"] = 171000.0

            # IPC-001: allocate 14,700.00 of the 39,600.00 advance to SI-1.
            settlement.validate_payment_reconciliation(
                _recon_doc(si1, pe["name"], "PR-FD11-1", si1.name, "14700.00")
            )
            _simulate_native_reference(
                rt, pe["name"], si1.name, "ACC-PAY-2026-00001-REF-1", "14700.00"
            )
            rt.env.tables["Payment Entry"][pe["name"]]["unallocated_amount"] = "24900"
            rt.env.tables["Sales Invoice"][si1.name]["outstanding_amount"] = 152880.0
            settlement.before_update_after_submit_payment_entry(
                _pe_mutation_doc(rt.env.tables["Payment Entry"][pe["name"]], [(si1.name, "14700.00")])
            )
            self.assertEqual(
                Decimal(str(rt.env.tables["Payment Entry"][pe["name"]]["unallocated_amount"])),
                Decimal("24900"),
            )

            # SI-1 retentions + cash settle it to Paid (outstanding 0.0 float).
            _seed_retention_and_cash(
                rt,
                si1,
                "ACC-JV-2026-00001",
                "ACC-PAY-2026-00002",
                Decimal("7350.00"),
                Decimal("2940.00"),
                Decimal("142590.00"),
            )
            rt.env.tables["Sales Invoice"][si1.name]["outstanding_amount"] = 0.0

            # SI-2 retentions + cash leave exactly the 15,000.00 advance recovery open.
            _seed_retention_and_cash(
                rt,
                si2,
                "ACC-JV-2026-00002",
                "ACC-PAY-2026-00003",
                Decimal("7500.00"),
                Decimal("3000.00"),
                Decimal("145500.00"),
            )
            rt.env.tables["Sales Invoice"][si2.name]["outstanding_amount"] = 15000.0

            # IPC-002: allocate 15,000.00 more from the SAME native advance Payment Entry.
            settlement.validate_payment_reconciliation(
                _recon_doc(si2, pe["name"], "PR-FD11-2", si2.name, "15000.00")
            )
            _simulate_native_reference(
                rt, pe["name"], si2.name, "ACC-PAY-2026-00001-REF-2", "15000.00"
            )
            rt.env.tables["Payment Entry"][pe["name"]]["unallocated_amount"] = "9900"
            rt.env.tables["Sales Invoice"][si2.name]["outstanding_amount"] = 0.0

            pe_row = rt.env.tables["Payment Entry"][pe["name"]]
            settlement.before_update_after_submit_payment_entry(
                _pe_mutation_doc(
                    pe_row,
                    [(si1.name, "14700.00"), (si2.name, "15000.00")],
                )
            )

            # Exact Decimal precision across both periods and the remaining native advance.
            remaining = Decimal(str(pe_row["unallocated_amount"]))
            allocated = sum(
                (Decimal(str(ref["allocated_amount"])) for ref in pe_row["references"]),
                Decimal("0"),
            )
            self.assertEqual(allocated, Decimal("29700.00"))
            self.assertEqual(remaining, Decimal("39600.00") - allocated)
            self.assertEqual(remaining, Decimal("9900.00"))
            evidence = [
                row
                for row in rt.env.tables["IPC Advance Settlement Evidence"].values()
                if row.get("voucher_no") == pe["name"] and row.get("status") == "Active"
            ]
            self.assertEqual(
                sorted((row["invoice"], Decimal(str(row["amount"]))) for row in evidence),
                [(si1.name, Decimal("14700")), (si2.name, Decimal("15000"))],
            )
            self.assertEqual(
                Decimal(str(rt.env.tables["Advance Recovery Policy"]["ADV-FD11"]["remaining_advance_balance"])),
                Decimal("9900.00"),
            )


if __name__ == "__main__":
    unittest.main()
