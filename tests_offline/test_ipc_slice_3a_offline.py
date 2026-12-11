"""Offline FD-11 Slice 3A tests: optional evidence, Finance hash, quantity audit, settlement gate."""

from __future__ import annotations

import importlib.util
import types
import unittest
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("slice2c_harness", HERE / "test_ipc_slice_2c_offline.py")
slice2c = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(slice2c)

_slice2c_runtime = slice2c._slice2c_runtime
_seed_standalone = slice2c._seed_standalone_boq_and_ipc1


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


def _prepare_next_ipc(rt, *, seq: int, period_qty: str, start="2026-03-01", end="2026-03-31"):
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


def _bridge_grand_total(rt, ipc_doc):
    return rt.ipc_bridge.compute_ipc_invoice_bridge_totals(ipc_doc.financial_summary or ())[
        "expected_invoice_grand_total"
    ]


def _make_ipc_si(rt, ipc_doc, *, name="SI-IPC-1", grand_total=None, advance=None):
    totals = rt.ipc_bridge.compute_ipc_invoice_bridge_totals(ipc_doc.financial_summary or ())
    grand = Decimal(str(grand_total if grand_total is not None else totals["expected_invoice_grand_total"]))
    advance_amt = Decimal(
        str(advance if advance is not None else totals.get("advance_recovery", Decimal("0")))
    )
    return rt.env.insert_raw(
        "Sales Invoice",
        {
            "name": name,
            "docstatus": 1,
            "company": ipc_doc.company,
            "customer": ipc_doc.customer,
            "currency": ipc_doc.currency,
            "project": ipc_doc.project,
            "grand_total": grand,
            "outstanding_amount": grand - advance_amt,
            "total_advance": advance_amt,
            "ipc_summary": [
                {
                    "source_certificate_type": "IPC Calculation",
                    "ipc_calculation": ipc_doc.name,
                    "ipc_number": ipc_doc.ipc_number,
                    "approved_net_payable": ipc_doc.approved_net_payable,
                    "approved_snapshot_sha256": ipc_doc.approved_snapshot_sha256,
                }
            ],
        },
    )


def _pe_doc(**overrides):
    data = {
        "doctype": "Payment Entry",
        "name": "PE-TEST",
        "docstatus": 0,
        "posting_date": "2026-04-02",
        "company": "NM Contracting",
        "party_type": "Customer",
        "party": "NUCA Client",
        "project": "PROJ-NM",
        "paid_amount": "0",
        "references": [],
        "deductions": [],
    }
    data.update(overrides)
    return slice2c._DictObj(data)


def _ref(invoice, allocated):
    return slice2c._DictObj(
        {"reference_doctype": "Sales Invoice", "reference_name": invoice, "allocated_amount": allocated}
    )


def _ded(amount, component):
    return slice2c._DictObj(
        {
            "is_exchange_gain_loss": 0,
            "amount": amount,
            "description": f"IPC-COMPONENT::{component}",
        }
    )


class TestSlice3AFD11Offline(unittest.TestCase):
    def test_internal_only_certification_quantity_audit_and_continuity(self):
        with _slice2c_runtime() as rt:
            _load_settlement(rt)
            seeded = _seed_standalone(rt)
            ipc2 = _prepare_next_ipc(rt, seq=2, period_qty="20")
            rt.ipc_service.submit_ipc_for_certification(ipc2.name)
            _finance_verify(rt, "IPC Calculation", ipc2.name)

            rt.frappe.session.user = "pm@test.local"
            ipc2 = rt.ipc_service.record_consultant_certification(
                ipc2.name,
                certification_basis="Internal Only",
                item_overrides=[
                    {
                        "boq_item": "ITEM-ST-1",
                        "owner_certified_qty": "35",
                        "approved_qty": "34",
                        "override_reason_code": "Consultant Disputed Qty",
                        "override_reason": "Owner measured 35; approved 34",
                        "supporting_evidence": "/private/files/qty-evidence.pdf",
                    }
                ],
            )
            item = ipc2.items[0]
            self.assertEqual(ipc2.certification_basis, "Internal Only")
            self.assertFalse(ipc2.owner_ipc_document)
            self.assertEqual(ipc2.consultant_recorded_by, "pm@test.local")
            self.assertTrue(ipc2.consultant_recorded_on)
            self.assertEqual(Decimal(str(item.system_calculated_qty)), Decimal("50"))
            self.assertEqual(Decimal(str(item.owner_certified_qty)), Decimal("35"))
            self.assertEqual(Decimal(str(item.approved_qty)), Decimal("34"))
            self.assertEqual(Decimal(str(item.variance_owner_system_qty)), Decimal("-15"))
            self.assertEqual(Decimal(str(item.variance_approved_system_qty)), Decimal("-16"))
            self.assertEqual(Decimal(str(item.current_certified_cum_qty)), Decimal("34"))
            self.assertIsNone(ipc2.finance_verification_hash)

            # Owner/approved edits invalidate the previous Finance verification.
            rt.frappe.session.user = "comm@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.approve_ipc_commercial(ipc2.name)
            _finance_verify(rt, "IPC Calculation", ipc2.name)
            ipc2 = rt.ipc_service.approve_ipc_commercial(ipc2.name)
            self.assertEqual(ipc2.status, "Commercial Approved")
            self.assertTrue(ipc2.finance_verification_hash)

            # Next IPC carries the approved (not system) quantity forward.
            ipc3 = _prepare_next_ipc(rt, seq=3, period_qty="10", start="2026-04-01", end="2026-04-30")
            self.assertEqual(Decimal(str(ipc3.items[0].prior_certified_cum_qty)), Decimal("34"))

    def test_changed_external_attachment_rejected_then_restored(self):
        with _slice2c_runtime() as rt:
            _load_settlement(rt)
            _seed_standalone(rt)
            ipc2 = _prepare_next_ipc(rt, seq=2, period_qty="20")
            rt.ipc_service.submit_ipc_for_certification(ipc2.name)
            _finance_verify(rt, "IPC Calculation", ipc2.name)
            fdoc = rt.env.add_private_pdf("IPC Calculation", ipc2.name, "ipc2.pdf", b"%PDF-1.4\nipc2")
            rt.frappe.session.user = "pm@test.local"
            rt.ipc_service.record_consultant_certification(
                ipc2.name,
                certification_basis="External Signed Document",
                owner_ipc_reference="OWN-2",
                owner_ipc_document=fdoc["file_url"],
                consultant_certified_date="2026-04-02",
                external_certifier_name="Owner Representative",
                external_certifier_role="Consultant",
                external_certification_channel="Signed PDF",
            )
            _finance_verify(rt, "IPC Calculation", ipc2.name)
            original = fdoc["raw_bytes"]
            rt.env.tables["File"][fdoc["name"]]["raw_bytes"] = b"%PDF-1.4\ntampered"
            rt.frappe.session.user = "comm@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.approve_ipc_commercial(ipc2.name)
            rt.env.tables["File"][fdoc["name"]]["raw_bytes"] = original
            approved = rt.ipc_service.approve_ipc_commercial(ipc2.name)
            self.assertEqual(approved.status, "Commercial Approved")

    def test_direct_child_qty_or_summary_edit_blocked(self):
        with _slice2c_runtime() as rt:
            _load_settlement(rt)
            _seed_standalone(rt)
            ipc2 = _prepare_next_ipc(rt, seq=2, period_qty="20")
            ipc2.items[0].approved_qty = "999"
            with self.assertRaises(rt.frappe.ValidationError):
                ipc2.save()
            ipc2 = rt.frappe.get_doc("IPC Calculation", ipc2.name)
            ipc2.financial_summary[0].approved_amount = "12345"
            with self.assertRaises(rt.frappe.ValidationError):
                ipc2.save()

    def test_direct_derived_parent_totals_blocked_on_draft(self):
        with _slice2c_runtime() as rt:
            _load_settlement(rt)
            _seed_standalone(rt)
            ipc2 = _prepare_next_ipc(rt, seq=2, period_qty="20")
            original_net = Decimal(str(ipc2.approved_net_payable))

            rt.frappe.session.user = "pm@test.local"
            ipc2.approved_net_payable = str(original_net + Decimal("1000"))
            with self.assertRaises(rt.frappe.ValidationError):
                ipc2.save()

            ipc2 = rt.frappe.get_doc("IPC Calculation", ipc2.name)
            ipc2.cumulative_net_certified_work = "999999"
            with self.assertRaises(rt.frappe.ValidationError):
                ipc2.save()

            # A governed service transition still writes the same derived totals.
            ipc2 = rt.frappe.get_doc("IPC Calculation", ipc2.name)
            rt.ipc_service.submit_ipc_for_certification(ipc2.name)
            _finance_verify(rt, "IPC Calculation", ipc2.name)
            rt.frappe.session.user = "pm@test.local"
            certified = rt.ipc_service.record_consultant_certification(
                ipc2.name, certification_basis="Internal Only"
            )
            self.assertEqual(certified.status, "Consultant Signed — Pending Commercial Approval")
            self.assertEqual(Decimal(str(certified.approved_net_payable)), original_net)

    def test_workbench_edit_invalidates_finance_verification(self):
        with _slice2c_runtime() as rt:
            _load_settlement(rt)
            _seed_standalone(rt)
            ipc2 = _prepare_next_ipc(rt, seq=2, period_qty="20")
            rt.ipc_service.submit_ipc_for_certification(ipc2.name)
            ipc2 = _finance_verify(rt, "IPC Calculation", ipc2.name)
            self.assertTrue(ipc2.finance_verification_hash)
            rt.frappe.session.user = "pm@test.local"
            payload = rt.ipc_api.save_ipc_workbench_overrides(
                doctype="IPC Calculation",
                docname=ipc2.name,
                summary_overrides=[
                    {
                        "component_type": "Initial Retention",
                        "owner_certified_amount": "100",
                        "approved_amount": "100",
                    }
                ],
            )
            self.assertFalse(payload["header"]["finance_verification_hash"])
            self.assertFalse(payload["header"]["finance_verified_by"])

    def test_multi_header_internal_only_certification_path(self):
        with _slice2c_runtime() as rt:
            _load_settlement(rt)
            seeded = slice2c._seed_contract_boq_and_ipcc1(rt)
            env = rt.env
            for hdr, code, qty in (("BOQ-SA", "SA", "10"), ("BOQ-TA", "TA", "4")):
                env.insert_raw(
                    "Progress Measurement",
                    {
                        "name": f"PM-{code}-2",
                        "boq_header": hdr,
                        "project": "PROJ-NM",
                        "status": "Accepted",
                        "measurement_type": "Period Measurement",
                        "measurement_date": "2026-03-31",
                        "period_cutoff_date": "2026-03-31",
                        "qs_accepted_on": "2026-03-31 10:00:00",
                        "lines": [
                            {
                                "name": f"PM-{code}-2-L1",
                                "boq_item": f"ITEM-{code}-1",
                                "period_qty_delta": qty,
                            }
                        ],
                    },
                )
            rt.frappe.session.user = "qs@test.local"
            cert2 = rt.ipc_service.prepare_contract_certificate(
                ["BOQ-SA", "BOQ-TA"],
                "2026-03-01",
                "2026-03-31",
                cutoff_date="2026-03-31",
                lead_boq_header="BOQ-SA",
                contract_reference="CTR-NM",
            )
            rt.ipc_service.submit_contract_certificate(cert2.name)
            _finance_verify(rt, "IPC Contract Certificate", cert2.name)
            rt.frappe.session.user = "pm@test.local"
            cert2 = rt.ipc_service.record_contract_consultant_certification(
                cert2.name,
                certification_basis="Internal Only",
            )
            self.assertEqual(cert2.certification_basis, "Internal Only")
            self.assertFalse(cert2.owner_ipc_document)
            self.assertEqual(cert2.consultant_recorded_by, "pm@test.local")
            self.assertIsNone(cert2.finance_verification_hash)
            rt.frappe.session.user = "comm@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                rt.ipc_service.approve_contract_certificate_commercial(cert2.name)
            _finance_verify(rt, "IPC Contract Certificate", cert2.name)
            approved = rt.ipc_service.approve_contract_certificate_commercial(cert2.name)
            self.assertEqual(approved.status, "Commercial Approved")
            self.assertTrue(approved.finance_verification_hash)


if __name__ == "__main__":
    unittest.main()
