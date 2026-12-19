"""Offline regressions for Desk Save / Create IPC Adjustment findings (UI follow-up 1 & 2).

Exercises the real controllers and services against the in-memory Frappe runtime from
``test_ipc_slice_2c_offline.py``.  Production MariaDB returns ``datetime`` objects for
DATETIME columns while Desk ``savedocs`` JSON payloads carry strings; these tests
explicitly reproduce that mismatch and repeated validation.
"""

from __future__ import annotations

import copy
import datetime as dt_mod
import importlib.util
import json
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("slice2c_desk_save_fix", HERE / "test_ipc_slice_2c_offline.py")
slice2c = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(slice2c)


def _desk_payload(rt, doctype: str, name: str) -> dict:
    """Serialize the stored row like Desk savedocs (datetime/date -> JSON strings)."""
    stored = rt.env.tables[doctype][name]
    raw = copy.deepcopy(dict(stored))
    return json.loads(json.dumps(raw, default=str))


def _stored_row_as_production_db(rt, doctype: str, name: str) -> None:
    """Convert the stored Finance stamp datetime string to a DB-loaded datetime object."""
    row = rt.env.tables[doctype][name]
    value = row.get("finance_verified_on")
    if value and not isinstance(value, dt_mod.datetime):
        row["finance_verified_on"] = dt_mod.datetime.fromisoformat(str(value))


def _seed_opening_calculation_draft(rt):
    env = rt.env
    svc = rt.ipc_service
    slice2c._seed_roles_and_master(env)
    env.insert_raw(
        "BOQ Header",
        {"name": "BOQ-OPEN", "title": "Opening Works", "project": "PROJ-NM", "status": "Locked"},
    )
    env.insert_raw(
        "BOQ Structure",
        {"name": "STR-OPEN", "boq_header": "BOQ-OPEN", "wbs_code": "1.1", "title": "Works"},
    )
    env.insert_raw(
        "BOQ Item",
        {
            "name": "ITEM-OPEN",
            "boq_header": "BOQ-OPEN",
            "structure": "STR-OPEN",
            "unit": "m3",
            "quantity": "100",
            "original_qty": "100",
            "contract_unit_price": "1000",
            "factor": "1",
            "is_variation_item": 0,
            "quantity_certified": "0",
        },
    )
    env.insert_raw(
        "Contract Commercial Profile",
        {
            "name": "PROF-OPEN",
            "boq_header": "BOQ-OPEN",
            "project": "PROJ-NM",
            "contract_reference": "CTR-OPEN",
            "company": "NM Contracting",
            "customer": "NUCA Client",
            "currency": "EGP",
            "deduction_mode": "none",
            "deduction_calculation_mode": "Manual Verified Summary",
            "rounding_precision": 2,
            "rounding_mode": "ROUND_HALF_UP",
            "approval_state": "Active",
        },
    )
    rt.frappe.session.user = "qs@test.local"
    opening = svc.create_opening_baseline_ipc("BOQ-OPEN", "2026-01-01")
    rt.frappe.session.user = "finance@test.local"
    svc.verify_opening_baseline_finance(opening.name)
    rt.frappe.session.user = "comm@test.local"
    return opening


def _seed_contract_opening_draft(rt):
    env = rt.env
    svc = rt.ipc_service
    slice2c._seed_roles_and_master(env)
    for hdr, struct_id, item_id, qty, rate in (
        ("BOQ-SA", "STR-SA-1", "ITEM-SA-1", "100", "1000"),
        ("BOQ-TA", "STR-TA-1", "ITEM-TA-1", "50", "500"),
    ):
        env.insert_raw(
            "BOQ Header",
            {"name": hdr, "title": f"Title {hdr}", "project": "PROJ-NM", "status": "Locked"},
        )
        env.insert_raw(
            "BOQ Structure",
            {"name": struct_id, "boq_header": hdr, "wbs_code": "1.1", "title": f"Struct {hdr}"},
        )
        env.insert_raw(
            "BOQ Item",
            {
                "name": item_id,
                "boq_header": hdr,
                "structure": struct_id,
                "unit": "m3",
                "quantity": qty,
                "original_qty": qty,
                "contract_unit_price": rate,
                "factor": "1",
                "is_variation_item": 0,
                "quantity_certified": "0",
            },
        )
    env.insert_raw(
        "Advance Recovery Policy",
        {
            "name": "ADV-CT",
            "project": "PROJ-NM",
            "boq_header": "BOQ-SA",
            "commercial_profile": "PROF-SA",
            "contract_reference": "CTR-NM",
            "original_advance_amount": "20000.00",
            "opening_recovered_amount": "0.00",
            "remaining_advance_balance": "20000.00",
            "recovery_percentage": "15",
        },
    )
    env.insert_raw(
        "Retention Policy",
        {
            "name": "RET-INIT-CT",
            "project": "PROJ-NM",
            "boq_header": "BOQ-SA",
            "commercial_profile": "PROF-SA",
            "contract_reference": "CTR-NM",
            "retention_type": "Initial Retention",
            "percentage": "5",
            "cumulative_balance": "0.00",
        },
    )
    env.insert_raw(
        "Retention Policy",
        {
            "name": "RET-FINAL-CT",
            "project": "PROJ-NM",
            "boq_header": "BOQ-SA",
            "commercial_profile": "PROF-SA",
            "contract_reference": "CTR-NM",
            "retention_type": "Final Retention",
            "percentage": "5",
            "cumulative_balance": "0.00",
        },
    )
    for prof_name, hdr in (("PROF-SA", "BOQ-SA"), ("PROF-TA", "BOQ-TA")):
        env.insert_raw(
            "Contract Commercial Profile",
            {
                "name": prof_name,
                "boq_header": hdr,
                "project": "PROJ-NM",
                "contract_reference": "CTR-NM",
                "company": "NM Contracting",
                "customer": "NUCA Client",
                "currency": "EGP",
                "deduction_mode": "weighted",
                "prices_include_vat": 0,
                "vat_rate_pct": "5",
                "vat_withholding_applies": 1,
                "vat_regime": "Historical 5% Schedule Tax",
                "vat_withholding_regime": "Full Employer Withholding (100%)",
                "negative_ipc_invoicing_enabled": 0,
                "advance_recovery_policy_reference": "ADV-CT",
                "initial_retention_policy_reference": "RET-INIT-CT",
                "final_retention_policy_reference": "RET-FINAL-CT",
                "ipc_numbering_policy": "IPC-{boq_header}-{###}",
                "rounding_precision": 2,
                "rounding_mode": "ROUND_HALF_UP",
                "rounding_tolerance": "0.01",
                "approval_state": "Active",
            },
        )
    rt.frappe.session.user = "qs@test.local"
    cert = svc.create_contract_opening_certificate(
        ["BOQ-SA", "BOQ-TA"],
        "2026-01-01",
        lead_boq_header="BOQ-SA",
        contract_reference="CTR-NM",
        items_payload_by_header={
            "BOQ-SA": [{"boq_item": "ITEM-SA-1", "current_certified_cum_qty": 10}],
            "BOQ-TA": [{"boq_item": "ITEM-TA-1", "current_certified_cum_qty": 5}],
        },
    )
    env.add_private_pdf("IPC Contract Certificate", cert.name, "open_ct.pdf", b"%PDF-1.4\nopenct")
    rt.frappe.session.user = "finance@test.local"
    svc.verify_contract_certificate_finance(cert.name)
    rt.frappe.session.user = "comm@test.local"
    return cert


def _seed_finance_verified_adjustment(rt) -> str:
    seeded = slice2c._seed_standalone_boq_and_ipc1(rt)
    ipc1 = seeded["ipc1"]
    rt.frappe.session.user = "qs@test.local"
    adj = rt.ipc_api.create_ipc_adjustment(
        source_certificate_type="IPC Calculation",
        target_certificate_name=ipc1.name,
        adjustment_type="Item Qty/Value Correction",
        financial_effect="Carry Into Next IPC",
        reason="Recount concrete pours",
        affected_boq_items=[
            {
                "boq_item": "ITEM-ST-1",
                "adjusted_qty": 28,
                "adjusted_value": 28000,
                "negative_classification": "Quantity Movement",
                "item_reason": "Two pours deferred",
            }
        ],
    )
    name = adj["name"]
    fdoc = rt.env.add_private_pdf("IPC Adjustment", name, "adj1.pdf", b"%PDF-1.4\nadj1")
    doc = rt.frappe.get_doc("IPC Adjustment", name)
    with rt.ipc_adjustment_service._ipc_adjustment_transition_context(name):
        doc.supporting_evidence = fdoc["file_url"]
        doc.supporting_evidence_hash = rt.ipc_adjustment_service.compute_file_sha256(fdoc)
        doc.save()
    rt.frappe.session.user = "finance@test.local"
    rt.ipc_api.verify_ipc_adjustment_finance(name)
    rt.frappe.session.user = "qs@test.local"
    return name


class TestDeskSaveFinanceVerifiedDrafts(unittest.TestCase):
    def test_desk_savedocs_edit_of_finance_verified_ipc000_clears_finance_verification(self):
        with slice2c._slice2c_runtime() as rt:
            opening = _seed_opening_calculation_draft(rt)
            self.assertEqual(
                rt.env.tables["IPC Calculation"][opening.name]["finance_verified_by"],
                "finance@test.local",
            )
            _stored_row_as_production_db(rt, "IPC Calculation", opening.name)

            payload = _desk_payload(rt, "IPC Calculation", opening.name)
            payload["opening_external_invoiced_total"] = "500000"
            payload["opening_external_collected_total"] = "400000"
            payload["opening_external_reconciliation_ref"] = "FIN-TIE-1"
            doc = rt.frappe.get_doc(payload)
            self.assertIsInstance(doc.get_doc_before_save().get("finance_verified_on"), dt_mod.datetime)
            self.assertIsInstance(doc.finance_verified_on, str)

            # Repeated validation (Desk double-validation style) then Save must pass.
            doc.validate()
            doc.validate()
            doc.save()

            self.assertFalse(doc.finance_verified_by)
            self.assertFalse(doc.finance_verified_on)
            self.assertFalse(doc.finance_verification_hash)
            self.assertEqual(str(doc.opening_external_ar_balance), "100000")

            # Clearing the Finance stamp fields explicitly from a Desk payload is a valid
            # invalidation and clears the whole stamp group.
            rt.frappe.session.user = "finance@test.local"
            rt.ipc_service.verify_opening_baseline_finance(opening.name)
            rt.frappe.session.user = "comm@test.local"
            _stored_row_as_production_db(rt, "IPC Calculation", opening.name)
            clear_payload = _desk_payload(rt, "IPC Calculation", opening.name)
            clear_payload["finance_verified_by"] = ""
            clear_payload["finance_verified_on"] = None
            cleared = rt.frappe.get_doc(clear_payload)
            cleared.save()
            self.assertFalse(cleared.finance_verified_by)
            self.assertFalse(cleared.finance_verified_on)
            self.assertFalse(cleared.finance_verification_hash)

    def test_desk_savedocs_edit_of_regular_finance_verified_draft_ipc_clears_finance(self):
        with slice2c._slice2c_runtime() as rt:
            seeded = slice2c._seed_standalone_boq_and_ipc1(rt)
            rt.frappe.session.user = "qs@test.local"
            draft = rt.ipc_service.prepare_ipc_calculation(
                "BOQ-ST", "2026-03-01", "2026-03-31", cutoff_date="2026-03-31"
            )
            # Seed a Draft Finance stamp (legacy/in-flight Draft UI save) and emulate DB load.
            row = rt.env.tables["IPC Calculation"][draft.name]
            row["finance_verified_by"] = "finance@test.local"
            row["finance_verified_on"] = "2026-04-01 09:10:00"
            _stored_row_as_production_db(rt, "IPC Calculation", draft.name)

            payload = _desk_payload(rt, "IPC Calculation", draft.name)
            payload["owner_ipc_reference"] = "UPDATED-OWNER-REF"
            doc = rt.frappe.get_doc(payload)
            doc.validate()
            doc.validate()
            doc.save()

            self.assertFalse(doc.finance_verified_by)
            self.assertFalse(doc.finance_verified_on)
            self.assertFalse(doc.finance_verification_hash)

    def test_desk_savedocs_edit_of_finance_verified_contract_certificate_clears_finance(self):
        with slice2c._slice2c_runtime() as rt:
            cert = _seed_contract_opening_draft(rt)
            self.assertEqual(
                rt.env.tables["IPC Contract Certificate"][cert.name]["finance_verified_by"],
                "finance@test.local",
            )
            _stored_row_as_production_db(rt, "IPC Contract Certificate", cert.name)

            payload = _desk_payload(rt, "IPC Contract Certificate", cert.name)
            payload["owner_ipc_reference"] = "UPDATED-CERT-REF"
            doc = rt.frappe.get_doc(payload)
            self.assertIsInstance(doc.get_doc_before_save().get("finance_verified_on"), dt_mod.datetime)
            self.assertIsInstance(doc.finance_verified_on, str)

            doc.validate()
            doc.validate()
            doc.save()

            self.assertFalse(doc.finance_verified_by)
            self.assertFalse(doc.finance_verified_on)
            self.assertFalse(doc.finance_verification_hash)

    def test_desk_savedocs_edit_of_finance_verified_adjustment_clears_finance(self):
        with slice2c._slice2c_runtime() as rt:
            name = _seed_finance_verified_adjustment(rt)
            self.assertEqual(
                rt.env.tables["IPC Adjustment"][name]["finance_verified_by"], "finance@test.local"
            )
            self.assertTrue(rt.env.tables["IPC Adjustment"][name]["finance_verified_snapshot_sha256"])
            _stored_row_as_production_db(rt, "IPC Adjustment", name)

            payload = _desk_payload(rt, "IPC Adjustment", name)
            payload["affected_boq_items"][0]["adjusted_qty"] = 27
            doc = rt.frappe.get_doc(payload)
            self.assertIsInstance(doc.get_doc_before_save().get("finance_verified_on"), dt_mod.datetime)
            self.assertIsInstance(doc.finance_verified_on, str)

            doc.validate()
            doc.validate()
            doc.save()

            self.assertFalse(doc.finance_verified_by)
            self.assertFalse(doc.finance_verified_on)
            self.assertFalse(doc.finance_verified_snapshot_sha256)
            self.assertEqual(str(doc.affected_boq_items[0].adjusted_qty), "27")

            # Explicit stamp clearing on an otherwise unchanged Draft is accepted.
            rt.frappe.session.user = "finance@test.local"
            rt.ipc_api.verify_ipc_adjustment_finance(name)
            rt.frappe.session.user = "qs@test.local"
            _stored_row_as_production_db(rt, "IPC Adjustment", name)
            clear_payload = _desk_payload(rt, "IPC Adjustment", name)
            clear_payload["finance_verified_by"] = None
            clear_payload["finance_verified_on"] = ""
            clear_payload["finance_verified_snapshot_sha256"] = ""
            cleared = rt.frappe.get_doc(clear_payload)
            cleared.save()
            self.assertFalse(cleared.finance_verified_by)
            self.assertFalse(cleared.finance_verified_on)
            self.assertFalse(cleared.finance_verified_snapshot_sha256)


class TestFinanceFieldSpoofRejection(unittest.TestCase):
    def _assert_spoof_rejected(self, rt, doctype: str, name: str, field: str, value) -> None:
        payload = _desk_payload(rt, doctype, name)
        payload[field] = value
        doc = rt.frappe.get_doc(payload)
        with self.assertRaisesRegex(
            rt.frappe.ValidationError, f"Field '{field}' can only be updated by governed"
        ):
            doc.save()

    def test_spoof_finance_fields_rejected_on_existing_drafts(self):
        with slice2c._slice2c_runtime() as rt:
            opening = _seed_opening_calculation_draft(rt)
            cert = _seed_contract_opening_draft(rt)
            adj_name = _seed_finance_verified_adjustment(rt)

            # Existing finance stamps cannot be changed to a different non-empty value.
            rt.frappe.session.user = "comm@test.local"
            self._assert_spoof_rejected(
                rt,
                "IPC Calculation",
                opening.name,
                "finance_verified_by",
                "attacker@test.local",
            )
            self._assert_spoof_rejected(
                rt,
                "IPC Calculation",
                opening.name,
                "finance_verified_on",
                "2030-01-01 00:00:00",
            )
            self._assert_spoof_rejected(
                rt,
                "IPC Calculation",
                opening.name,
                "finance_verification_hash",
                "f" * 64,
            )

            self._assert_spoof_rejected(
                rt,
                "IPC Contract Certificate",
                cert.name,
                "finance_verified_by",
                "attacker@test.local",
            )
            self._assert_spoof_rejected(
                rt,
                "IPC Contract Certificate",
                cert.name,
                "finance_verified_on",
                "2030-01-01 00:00:00",
            )
            self._assert_spoof_rejected(
                rt,
                "IPC Contract Certificate",
                cert.name,
                "finance_verification_hash",
                "f" * 64,
            )

            rt.frappe.session.user = "qs@test.local"
            self._assert_spoof_rejected(
                rt,
                "IPC Adjustment",
                adj_name,
                "finance_verified_by",
                "attacker@test.local",
            )
            self._assert_spoof_rejected(
                rt,
                "IPC Adjustment",
                adj_name,
                "finance_verified_on",
                "2030-01-01 00:00:00",
            )
            self._assert_spoof_rejected(
                rt,
                "IPC Adjustment",
                adj_name,
                "finance_verified_snapshot_sha256",
                "f" * 64,
            )

    def test_spoof_finance_fields_rejected_on_new_documents(self):
        with slice2c._slice2c_runtime() as rt:
            seeded = slice2c._seed_standalone_boq_and_ipc1(rt)
            ipc1 = seeded["ipc1"]
            rt.frappe.session.user = "qs@test.local"
            base = {
                "doctype": "IPC Adjustment",
                "source_certificate_type": "IPC Calculation",
                "original_ipc_calculation": ipc1.name,
                "adjustment_type": "Item Qty/Value Correction",
                "financial_effect": "Carry Into Next IPC",
                "reason": "Spoof attempt",
                "affected_boq_items": [
                    {
                        "boq_item": "ITEM-ST-1",
                        "adjusted_qty": 28,
                        "adjusted_value": 28000,
                        "negative_classification": "Quantity Movement",
                        "item_reason": "Spoof",
                    }
                ],
            }
            for field, value in (
                ("finance_verified_by", "attacker@test.local"),
                ("finance_verified_on", "2030-01-01 00:00:00"),
                ("finance_verified_snapshot_sha256", "f" * 64),
            ):
                doc = rt.frappe.get_doc({**base, field: value})
                with self.assertRaisesRegex(
                    rt.frappe.ValidationError,
                    f"Field '{field}' is server-controlled and cannot be set directly.",
                ):
                    doc.insert()


class TestCreateAdjustmentContextPrefill(unittest.TestCase):
    def test_prefill_from_ipc_calculation(self):
        with slice2c._slice2c_runtime() as rt:
            seeded = slice2c._seed_standalone_boq_and_ipc1(rt)
            ipc1 = seeded["ipc1"]
            rt.frappe.session.user = "qs@test.local"
            doc = rt.frappe.get_doc(
                {
                    "doctype": "IPC Adjustment",
                    "source_certificate_type": "IPC Calculation",
                    "original_ipc_calculation": ipc1.name,
                    "adjustment_type": "Item Qty/Value Correction",
                    "financial_effect": "Carry Into Next IPC",
                    "reason": "Prefill from calculation",
                    "affected_boq_items": [
                        {
                            "boq_item": "ITEM-ST-1",
                            "adjusted_qty": 28,
                            "adjusted_value": 28000,
                            "negative_classification": "Quantity Movement",
                            "item_reason": "Prefill",
                        }
                    ],
                }
            )
            doc.before_validate()
            self.assertEqual(doc.boq_header, "BOQ-ST")
            self.assertEqual(doc.project, "PROJ-NM")
            self.assertEqual(doc.company, "NM Contracting")
            self.assertEqual(doc.customer, "NUCA Client")
            self.assertEqual(doc.currency, "EGP")
            self.assertEqual(doc.contract_reference, "CTR-ST-01")
            inserted = doc.insert()
            self.assertEqual(inserted.boq_header, "BOQ-ST")
            self.assertEqual(inserted.contract_reference, "CTR-ST-01")

    def test_prefill_from_contract_certificate(self):
        with slice2c._slice2c_runtime() as rt:
            seeded = slice2c._seed_contract_boq_and_ipcc1(rt)
            ipcc1 = seeded["ipcc1"]
            rt.frappe.session.user = "qs@test.local"
            doc = rt.frappe.get_doc(
                {
                    "doctype": "IPC Adjustment",
                    "source_certificate_type": "IPC Contract Certificate",
                    "original_contract_certificate": ipcc1.name,
                    "adjustment_type": "Item Reversal",
                    "financial_effect": "Carry Into Next IPC",
                    "reason": "Prefill from contract certificate",
                    "affected_boq_items": [
                        {
                            "boq_item": "ITEM-SA-1",
                            "adjusted_qty": 29,
                            "adjusted_value": 29000,
                            "negative_classification": "Quantity Movement",
                            "item_reason": "Prefill",
                        }
                    ],
                }
            )
            doc.before_validate()
            self.assertEqual(doc.boq_header, "BOQ-SA")
            self.assertEqual(doc.project, "PROJ-NM")
            self.assertEqual(doc.company, "NM Contracting")
            self.assertEqual(doc.customer, "NUCA Client")
            self.assertEqual(doc.currency, "EGP")
            self.assertEqual(doc.contract_reference, "CTR-NM")
            inserted = doc.insert()
            self.assertEqual(inserted.boq_header, "BOQ-SA")
            self.assertEqual(inserted.contract_reference, "CTR-NM")


if __name__ == "__main__":
    unittest.main()
