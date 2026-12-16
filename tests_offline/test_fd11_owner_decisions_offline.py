"""Offline regression tests for the 3 FD-11 owner decisions.

1. Decision 1: Positive Commercial Adjustment enters the taxable invoice base so
   VAT/WHT and Sales Invoice grand total stay reconciled and settlement is closable;
   negative Commercial Adjustment remains a settlement deduction.
2. Decision 2: Guarded retirement of settled retention-LG cover upon Employer
   DLP/taking-over completion and bank advice, with SoD and double-retirement guards.
3. Decision 3: Locked IPC-000 opening external invoiced/collected/AR baseline fields
   and conditional approval-hash binding.
"""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location(
    "slice2c_fd11_decisions_harness", HERE / "test_ipc_slice_2c_offline.py"
)
slice2c = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(slice2c)
_DictObj = slice2c._DictObj


class TestFD11Decision1PositiveCommercialAdjustment(unittest.TestCase):
    def setUp(self):
        self._ctx = slice2c._slice2c_runtime()
        self.rt = self._ctx.__enter__()
        self.engine = self.rt.ipc_engine
        self.deductions = slice2c._load_pure_module(
            "construction.services.ipc_deductions", "construction/services/ipc_deductions.py"
        )

    def tearDown(self):
        self._ctx.__exit__(None, None, None)

    def _base_rows(self, commercial_adj: str, vat_added: str = "235200"):
        return [
            {"component_type": "Gross Certified Work (Original)", "approved_amount": "1680000"},
            {"component_type": "Gross Certified Work (Variations)", "approved_amount": "0"},
            {"component_type": "Gross Certified Value (Total)", "approved_amount": "1680000"},
            {"component_type": "VAT Added", "approved_amount": vat_added},
            {"component_type": "Advance Recovery", "approved_amount": "252000"},
            {"component_type": "Initial Retention", "approved_amount": "84000"},
            {"component_type": "Final Retention", "approved_amount": "84000"},
            {"component_type": "Insurance / Social Insurance", "approved_amount": "16800"},
            {"component_type": "Tax Withholding", "approved_amount": "16800"},
            {"component_type": "VAT Withheld", "approved_amount": "14440"},
            {"component_type": "Commercial Adjustment", "approved_amount": commercial_adj},
        ]

    def test_positive_commercial_adjustment_enters_invoice_base_and_preserves_deductions(self):
        base = self.engine.compute_ipc_invoice_bridge_totals(
            self._base_rows("0", vat_added="235200"),
        )
        self.assertEqual(base["expected_invoice_net_before_vat"], Decimal("1680000.00"))
        self.assertEqual(base["expected_invoice_grand_total"], Decimal("1915200.00"))
        self.assertEqual(base["total_settlement_deductions"], Decimal("468040.00"))
        self.assertEqual(base["approved_net_payable"], Decimal("1447160.00"))

        pos = self.engine.compute_ipc_invoice_bridge_totals(
            self._base_rows("10000", vat_added="236600"),
        )
        self.assertEqual(pos["positive_commercial_adjustment"], Decimal("10000.00"))
        self.assertEqual(pos["negative_commercial_adjustment"], Decimal("0.00"))
        self.assertEqual(pos["expected_invoice_net_before_vat"], Decimal("1690000.00"))
        self.assertEqual(pos["expected_invoice_grand_total"], Decimal("1926600.00"))
        self.assertEqual(pos["total_settlement_deductions"], Decimal("468040.00"))
        self.assertEqual(pos["approved_net_payable"], Decimal("1458560.00"))

        bad_tie = self.engine.validate_sales_invoice_ipc_tieout(
            bridge_totals=pos,
            sales_invoice_grand_total="1915200.00",
            sales_invoice_net_total="1680000.00",
        )
        self.assertFalse(bad_tie["is_reconciled"])
        self.assertEqual(bad_tie["gross_variance"], Decimal("-11400.00"))
        tie = self.engine.validate_sales_invoice_ipc_tieout(
            bridge_totals=pos,
            sales_invoice_grand_total="1926600.00",
            sales_invoice_net_total="1690000.00",
        )
        self.assertTrue(tie["is_reconciled"])
        self.assertEqual(tie["gross_variance"], Decimal("0.00"))

    def test_negative_commercial_adjustment_remains_settlement_deduction(self):
        neg = self.engine.compute_ipc_invoice_bridge_totals(
            self._base_rows("-5000", vat_added="235200"),
        )
        self.assertEqual(neg["positive_commercial_adjustment"], Decimal("0.00"))
        self.assertEqual(neg["negative_commercial_adjustment"], Decimal("-5000.00"))
        self.assertEqual(neg["expected_invoice_net_before_vat"], Decimal("1680000.00"))
        self.assertEqual(neg["expected_invoice_grand_total"], Decimal("1915200.00"))
        self.assertEqual(neg["total_settlement_deductions"], Decimal("473040.00"))
        self.assertEqual(neg["approved_net_payable"], Decimal("1442160.00"))

    def test_deduction_rules_allow_commercial_adjustment_on_taxable_base(self):
        self.assertIn("Commercial Adjustment", self.deductions.TAXABLE_BASE_COMPONENTS)


class TestFD11Decision2RetireSettledRetentionLGCover(unittest.TestCase):
    def setUp(self):
        self._ctx = slice2c._slice2c_runtime()
        self.rt = self._ctx.__enter__()
        self.hf = slice2c._load_pure_module(
            "construction.services.ipc_held_funds", "construction/services/ipc_held_funds.py"
        )
        sys.modules["construction.services.ipc_held_funds"] = self.hf
        self.bg = slice2c._load_pure_module(
            "construction.services.ipc_bank_guarantees",
            "construction/services/ipc_bank_guarantees.py",
        )
        sys.modules["construction.services.ipc_bank_guarantees"] = self.bg
        self.settlement = slice2c._load_pure_module(
            "construction.services.ipc_settlement", "construction/services/ipc_settlement.py"
        )
        sys.modules["construction.services.ipc_settlement"] = self.settlement
        self.svc = slice2c._load_pure_module(
            "construction.services.ipc_bank_guarantee_service",
            "construction/services/ipc_bank_guarantee_service.py",
        )
        sys.modules["construction.services.ipc_bank_guarantee_service"] = self.svc

    def tearDown(self):
        self._ctx.__exit__(None, None, None)

    def test_retire_settled_cover_enforces_guards_and_unlocks_cover(self):
        class _Doc(dict):
            def __getattr__(self, key):
                try:
                    return self[key]
                except KeyError as exc:
                    raise AttributeError(key) from exc

            def __setattr__(self, key, value):
                self[key] = value

            def save(self, ignore_permissions=False):
                self["_saved"] = self.get("_saved", 0) + 1
                return self

        docs = {
            ("Bank Credit Facility", "BCF-001"): _Doc(name="BCF-001", company="ACME", currency="EGP"),
            ("Contract Bank Guarantee", "CBG-001"): _Doc(
                name="CBG-001",
                bank_credit_facility="BCF-001",
                company="ACME",
                project="PRJ-1",
                boq_header="BOQ-1",
                lg_type=self.bg.LG_RETENTION,
                status="Active",
                current_active_face_value="31000.00",
                reserved_cover_amount="31000.00",
            ),
            ("Contract Held-Fund Release", "CHFR-001"): _Doc(
                name="CHFR-001",
                pool="CHFP-001",
                status="Settled",
                settlement_state="Settled",
                retention_guarantee="CBG-001",
                lg_cover_reserved=1,
                lg_cover_reserved_amount="31000.00",
                lg_cover_retired=0,
                prepared_by="qs@example.com",
            ),
        }

        @contextmanager
        def _noop_guard(_name):
            yield

        hf_service_stub = types.SimpleNamespace(
            POOL_DOCTYPE="Contract Held-Fund Pool",
            RELEASE_DOCTYPE="Contract Held-Fund Release",
            _release_guard=_noop_guard,
        )

        db_stub = types.SimpleNamespace(
            get_value=lambda dt, name, field, as_dict=False: (
                {"bank_credit_facility": "BCF-001", "company": "ACME"}
                if (dt, name) == ("Contract Bank Guarantee", "CBG-001") and as_dict
                else docs.get((dt, name), {}).get(field)
            ),
            sql=lambda *args, **kwargs: [],
        )
        frappe_stub = types.SimpleNamespace(
            ValidationError=self.rt.frappe.ValidationError,
            PermissionError=self.rt.frappe.PermissionError,
            _=lambda s: s,
            throw=self.rt.frappe.throw,
            db=db_stub,
            session=types.SimpleNamespace(user="finance@example.com"),
            get_doc=lambda dt, name, for_update=False: docs[(dt, name)],
            flags=types.SimpleNamespace(),
        )

        with (
            mock.patch.object(self.svc, "frappe", frappe_stub),
            mock.patch.object(self.svc, "_", lambda s: s),
            mock.patch.object(self.svc, "_current_user", lambda: frappe_stub.session.user),
            mock.patch.object(self.svc, "_require_finance", lambda u, action: None),
            mock.patch.object(self.svc, "_enforce_scope", lambda p, h: None),
            mock.patch.object(self.svc, "_lock_row", lambda dt, name: None),
            mock.patch.object(self.svc, "now_datetime", lambda: "2026-12-15 22:00:00"),
            mock.patch.dict(
                sys.modules,
                {"construction.services.ipc_held_fund_service": hf_service_stub},
            ),
        ):
            with self.assertRaises(frappe_stub.ValidationError):
                self.svc.retire_settled_retention_cover(
                    "CBG-001",
                    release_names=["CHFR-001"],
                    employer_completion_reference="",
                    bank_advice_reference="BANK-RET-01",
                    evidence_reference="DLP-EV-01",
                    retirement_date="2026-12-15",
                )

            self.rt.env.flags["enable_ipc_certification"] = 0
            try:
                with self.assertRaisesRegex(frappe_stub.ValidationError, "Enable IPC Certification"):
                    self.svc.retire_settled_retention_cover(
                        "CBG-001",
                        release_names=["CHFR-001"],
                        employer_completion_reference="TOC-2026-01",
                        bank_advice_reference="BANK-RET-01",
                        evidence_reference="DLP-EV-01",
                        retirement_date="2026-12-15",
                    )
            finally:
                self.rt.env.flags["enable_ipc_certification"] = 1

            with self.assertRaises(frappe_stub.PermissionError):
                self.svc.retire_settled_retention_cover(
                    "CBG-001",
                    release_names=["CHFR-001"],
                    employer_completion_reference="TOC-2026-01",
                    bank_advice_reference="BANK-RET-01",
                    evidence_reference="DLP-EV-01",
                    retirement_date="2026-12-15",
                    commercial_approver="finance@example.com",
                )

            docs[("Contract Held-Fund Release", "CHFR-001")].status = "Approved"
            with self.assertRaises(frappe_stub.ValidationError):
                self.svc.retire_settled_retention_cover(
                    "CBG-001",
                    release_names=["CHFR-001"],
                    employer_completion_reference="TOC-2026-01",
                    bank_advice_reference="BANK-RET-01",
                    evidence_reference="DLP-EV-01",
                    retirement_date="2026-12-15",
                )
            docs[("Contract Held-Fund Release", "CHFR-001")].status = "Settled"

            res = self.svc.retire_settled_retention_cover(
                "CBG-001",
                release_names=["CHFR-001"],
                employer_completion_reference="TOC-2026-01",
                bank_advice_reference="BANK-RET-01",
                evidence_reference="DLP-EV-01",
                retirement_date="2026-12-15",
                commercial_approver="commercial@example.com",
            )
            self.assertEqual(res["retired_amount"], "31000")
            self.assertEqual(res["reserved_cover_before"], "31000")
            self.assertEqual(res["reserved_cover_after"], "0")
            self.assertEqual(docs[("Contract Bank Guarantee", "CBG-001")].reserved_cover_amount, "0")
            self.assertEqual(docs[("Contract Held-Fund Release", "CHFR-001")].lg_cover_retired, 1)
            self.assertEqual(
                docs[("Contract Held-Fund Release", "CHFR-001")].lg_cover_retirement_hash,
                res["retirement_hash"],
            )

            with self.assertRaises(frappe_stub.ValidationError):
                self.svc.retire_settled_retention_cover(
                    "CBG-001",
                    release_names=["CHFR-001"],
                    employer_completion_reference="TOC-2026-01",
                    bank_advice_reference="BANK-RET-01",
                    evidence_reference="DLP-EV-01",
                    retirement_date="2026-12-15",
                )


class TestFD11Decision3OpeningExternalBaseline(unittest.TestCase):
    def setUp(self):
        self._ctx = slice2c._slice2c_runtime()
        self.rt = self._ctx.__enter__()
        # Provide minimal frappe.model.document.Document base class for controller loading
        doc_mod = types.ModuleType("frappe.model.document")
        doc_mod.Document = type("Document", (), {})
        sys.modules["frappe.model"] = types.ModuleType("frappe.model")
        sys.modules["frappe.model.document"] = doc_mod
        self.ipc_calc_mod = slice2c._load_pure_module(
            "construction.construction.doctype.ipc_calculation.ipc_calculation",
            "construction/construction/doctype/ipc_calculation/ipc_calculation.py",
        )

    def tearDown(self):
        self._ctx.__exit__(None, None, None)

    def test_opening_external_baseline_validation_and_hash_binding(self):
        class _FakeIPC(self.ipc_calc_mod.IPCCalculation):
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)

            def get(self, key, default=None):
                return self.__dict__.get(key, default)

        doc = _FakeIPC(
            name="IPC-000",
            boq_header="BOQ-1",
            ipc_number="IPC-000",
            is_opening_baseline=1,
            sequence_no=0,
            status="Opening Locked",
            invoicing_status="Pending Invoice",
            cutoff_date="2026-01-31",
            source_response_hash="",
            evidence_manifest_hash="",
            owner_ipc_document_hash="",
            approved_net_payable=0,
            items=[],
            financial_summary=[],
            opening_external_invoiced_total=5400000,
            opening_external_collected_total=5000000,
            opening_external_reconciliation_ref="FIN-TIE-2026-001",
        )
        doc._validate_opening_baseline_invariants()
        self.assertEqual(doc.opening_external_ar_balance, "400000")
        self.assertEqual(doc.invoicing_status, "Not Applicable (Opening)")

        # Hash changes when external baseline is present vs absent (backward compatible)
        h_with = self.rt.ipc_service._compute_approved_snapshot_hash(doc)
        doc_plain = _FakeIPC(
            **{
                **doc.__dict__,
                "opening_external_invoiced_total": 0,
                "opening_external_collected_total": 0,
                "opening_external_ar_balance": 0,
                "opening_external_reconciliation_ref": "",
            }
        )
        h_without = self.rt.ipc_service._compute_approved_snapshot_hash(doc_plain)
        self.assertNotEqual(h_with, h_without)

        # Missing reconciliation ref when locking IPC-000 with external totals -> rejected
        doc_no_ref = _FakeIPC(**{**doc.__dict__, "opening_external_reconciliation_ref": ""})
        with self.assertRaises(self.rt.frappe.ValidationError):
            doc_no_ref._validate_opening_baseline_invariants()

        # Collected > invoiced -> rejected
        doc_over = _FakeIPC(
            **{
                **doc.__dict__,
                "status": "Draft",
                "opening_external_invoiced_total": 5000000,
                "opening_external_collected_total": 5400000,
            }
        )
        with self.assertRaises(self.rt.frappe.ValidationError):
            doc_over._validate_opening_baseline_invariants()

        # Non-opening IPC-001 with opening external fields -> rejected
        doc_reg = _FakeIPC(
            **{
                **doc.__dict__,
                "is_opening_baseline": 0,
                "sequence_no": 1,
                "status": "Draft",
                "opening_external_invoiced_total": 1000,
                "opening_external_collected_total": 0,
                "opening_external_reconciliation_ref": "",
            }
        )
        with self.assertRaises(self.rt.frappe.ValidationError):
            doc_reg._validate_opening_baseline_invariants()


if __name__ == "__main__":
    unittest.main()
