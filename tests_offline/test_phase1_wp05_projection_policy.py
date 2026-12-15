"""WP05 restricted projection policy: offline contract vectors.

Pins the role/field/file/GM-summary rules and the strict trusted-dimension
additions (account/supplier collection scopes, warehouse purpose).  The 684
approved expected-matrix outcomes remain a separate contract preserved by
``test_phase1_wp05_spec_additions.py``.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = ROOT / "construction" / "services" / "wp05_policy.py"
EV_PATH = ROOT / "construction" / "services" / "mandate_evaluator.py"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


policy = _load("wp05_policy", POLICY_PATH)
ev = _load("mandate_evaluator", EV_PATH)


def test_gm_summary_exactly_eight_fields_and_suppresses_incomplete():
    assert len(policy.GM_SUMMARY_FIELDS) == 8
    values = {
        "approved_progress_pct": 62.5,
        "certified_gross_work": 180000.00,
        "billed_incl_tax": 205200.00,
        "net_payable": 158200.00,
        "collected_cash": 100000.00,
        "net_payable_outstanding": 58200.00,
        "retention_held_pool_closing": 10000.00,
        "unrecovered_advance_remaining": 4000.00,
    }
    row = policy.gm_summary_complete_row(
        "SYN-COMPANY-A",
        "SYN-PROJECT-A",
        "2026-02",
        "2026-02-01",
        "2026-02-28",
        values,
        0,
        4000,
    )
    assert row["complete"] is True and row["status"] == "complete"
    assert row["net_payable_outstanding"] == 58200.0
    assert row["retention_held_pool_closing"] == 10000.0
    assert row["unrecovered_advance_remaining"] == 4000.0
    assert row["retention_released_pending"] == 4000.0
    for marker in policy.GM_SUMMARY_DENIED_MARKERS:
        assert marker not in row
    incomplete_values = dict(values)
    incomplete_values.pop("certified_gross_work")
    missing = policy.gm_summary_complete_row(
        "SYN-COMPANY-A", "SYN-PROJECT-A", "2026-02", "2026-02-01", "2026-02-28", incomplete_values
    )
    assert missing["complete"] is False and missing["retry_required"] is True
    for field in policy.GM_SUMMARY_FIELDS:
        assert field not in missing


def test_native_strip_removes_boq_totals_rates_and_reference_rate():
    header = {
        "name": "BOQ-1",
        "project": "PROJ-1",
        "total_contract_value": 77777.0,
        "total_budgeted_cost": 55555.0,
        "total_certified_value": 23456.78,
    }
    out = policy.strip_native_fields("BOQ Header", dict(header))
    assert out["name"] == "BOQ-1" and out["project"] == "PROJ-1"
    for field in ("total_contract_value", "total_budgeted_cost", "total_certified_value"):
        assert field not in out
    item = {
        "name": "ITEM-1",
        "quantity": 100,
        "contract_unit_price": 777.77,
        "est_unit_cost": 555.55,
        "est_unit_price": 666.66,
        "line_total": 77777.00,
        "profit_amount": 222.22,
    }
    out_item = policy.strip_native_fields("BOQ Item", dict(item))
    assert out_item["quantity"] == 100
    for field in ("contract_unit_price", "est_unit_cost", "est_unit_price", "line_total", "profit_amount"):
        assert field not in out_item
    pm = {
        "name": "PM-1",
        "lines": [
            {
                "name": "row",
                "reference_rate": 1234.56,
                "reference_rate_is_explicit": 1,
                "period_qty_delta": 10,
            }
        ],
    }
    out_pm = policy.strip_native_fields("Progress Measurement", dict(pm))
    assert out_pm["lines"][0]["period_qty_delta"] == 10
    assert "reference_rate" not in out_pm["lines"][0]
    assert "reference_rate_is_explicit" not in out_pm["lines"][0]


def test_native_list_forbidden_fields_are_denied_not_silently_shown():
    assert policy.safe_native_list_fields("BOQ Header", ["name"]) == ["name"]
    assert policy.safe_native_list_fields("BOQ Header", ["name", "total_contract_value"]) is None
    assert policy.safe_native_list_fields("Progress Measurement", ["name", "project"]) == ["name", "project"]
    assert policy.safe_native_list_fields("Progress Measurement Line", ["reference_rate"]) is None


def test_projection_only_native_records_reduced_to_metadata_only():
    doc = {
        "name": "JV-1",
        "doctype": "Journal Entry",
        "company": "SYN-COMPANY-A",
        "project": "PROJ-1",
        "total_debit": 100000,
        "accounts": [{"debit": 1}],
        "user_remark": "SYN-JOURNAL-MARKER",
    }
    out = policy.strip_native_fields("Journal Entry", dict(doc))
    assert out["name"] == "JV-1" and "total_debit" not in out and "accounts" not in out
    assert "user_remark" not in out


def test_certificate_projection_field_contract_per_role():
    gm_fields = policy.template_certificate_fields("owner-gm-oversight")
    assert gm_fields == []
    observer = policy.template_certificate_fields("qs-observer")
    assert "approved_net_payable" in observer
    assert "members" not in observer
    reviewer = policy.template_certificate_fields("qs-reviewer")
    assert "cumulative_gross_before_deductions" in reviewer
    # Restricted viewers never receive unit rates or cost/margin fields.
    for template in policy.CERTIFICATE_PROJECTION_TEMPLATES:
        fields = policy.template_certificate_fields(template)
        for forbidden in ("contract_unit_price", "est_unit_cost", "profit_amount", "reference_rate"):
            assert forbidden not in fields


def test_rates_field_contract_roles():
    assert policy.template_rate_fields("site-engineer") == set()
    assert policy.template_rate_fields("qs-observer") == set()
    assert policy.template_rate_fields("storekeeper") == set()
    assert policy.template_rate_fields("purchase-officer-preparer") == set()
    assert policy.template_rate_fields("owner-gm-oversight") == set()
    assert policy.template_rate_fields("qs-reviewer") == {"contract_unit_price"}
    assert "est_unit_cost" not in policy.template_rate_fields("qs-reviewer")
    assert "total_contract_value" in policy.template_rate_fields("contracts-manager")
    assert "est_unit_cost" in policy.template_rate_fields("contracts-manager")
    assert "est_unit_cost" not in policy.template_rate_fields("project-accountant-preparer")


def test_file_classification_and_attachment_rights():
    assert policy.classify_attachment("Progress Measurement", "supporting_evidence") == policy.FIELD_EVIDENCE
    assert policy.classify_attachment("Prepared Report", None) == policy.GENERIC_FILE
    assert (
        policy.classify_attachment("IPC Contract Certificate", "owner_ipc_document") == policy.COMMERCIAL_IPC
    )
    assert policy.classify_attachment("Contract Held-Fund Pool", "opening_evidence") == policy.FINANCE_TAX
    assert policy.file_action_allowed("qs-reviewer", policy.FIELD_EVIDENCE, "download")
    assert policy.file_action_allowed("project-manager", policy.FIELD_EVIDENCE, "download")
    assert not policy.file_action_allowed("qs-observer", policy.FIELD_EVIDENCE, "download")
    assert not policy.file_action_allowed("owner-gm-oversight", policy.FIELD_EVIDENCE, "download")
    assert not policy.file_action_allowed("site-engineer", policy.FIELD_EVIDENCE, "download")
    assert policy.file_action_allowed("site-engineer", policy.FIELD_EVIDENCE, "preview")
    assert policy.file_action_allowed("storekeeper", policy.FIELD_EVIDENCE, "upload")
    assert not policy.file_action_allowed("owner-gm-oversight", policy.GENERIC_FILE, "download")
    assert not policy.file_action_allowed("project-accountant-preparer", policy.GENERIC_FILE, "download")
    assert not policy.file_action_allowed("any-role", policy.HR_PRIVATE, "preview")


def _mandate(**over):
    row = {
        "mandate_id": "M",
        "user": "syn-project-accountant-01@example.invalid",
        "template_id": "project-accountant-preparer",
        "company": "SYN-COMPANY-A",
        "project": "SYN-PROJECT-A",
        "department": "SYN-DEPT-CIVIL",
        "package": "SYN-PKG-A1",
        "zone": "SYN-ZONE-A1",
        "boq_header": "SYN-BOQ-A1",
        "execution_node": "SYN-EBN-A1",
        "cost_center": "SYN-CC-A1",
        "warehouse_scope": None,
        "account_scope": json.dumps(
            [
                "SYN-AR-A",
                "SYN-AP-A",
                "SYN-VAT-OUT-A",
                "SYN-VAT-IN-A",
            ]
        ),
        "supplier_scope": None,
        "dimensions_json": None,
        "currency": "EGP",
        "monetary_limit": 1000000,
        "starts_at": "2026-01-01 00:00:00",
        "ends_at": "2027-01-01 00:00:00",
        "state": "Active",
        "policy_revision": 1,
    }
    row.update(over)
    return row


def test_account_scope_collection_requires_all_aliases_within_mandate():
    m = _mandate()
    base = {
        "company": "SYN-COMPANY-A",
        "project": "SYN-PROJECT-A",
        "boq_header": "SYN-BOQ-A1",
        "cost_center": "SYN-CC-A1",
    }
    ok = {**base, "account_scope": ["SYN-AR-A", "SYN-AP-A"]}
    assert ev.mandate_covers_dims(m, ok)
    mixed = {**base, "account_scope": ["SYN-AR-A", "SYN-AR-B"]}
    assert not ev.mandate_covers_dims(m, mixed)


def test_supplier_scope_collection_and_warehouse_purpose():
    buyer = _mandate(
        template_id="purchase-officer-preparer",
        supplier_scope=json.dumps(["SYN-SUPPLIER-1", "SYN-SUPPLIER-2"]),
    )
    okay = {"company": "SYN-COMPANY-A", "project": "SYN-PROJECT-A", "supplier_scope": ["SYN-SUPPLIER-1"]}
    assert ev.mandate_covers_dims(buyer, okay)
    bad = {**okay, "supplier_scope": ["SYN-SUPPLIER-9"]}
    assert not ev.mandate_covers_dims(buyer, bad)

    store = _mandate(
        template_id="storekeeper",
        warehouse_scope=json.dumps(
            [
                {"warehouse": "SYN-WH-A-ACCEPTED - SYNA", "purpose": "Accepted"},
                {"warehouse": "SYN-WH-A-QUARANTINE - SYNA", "purpose": "QuarantineCustodyOnly"},
            ]
        ),
        dimensions_json=json.dumps({"warehouse_purpose": "required"}),
    )
    base = {"company": "SYN-COMPANY-A", "project": "SYN-PROJECT-A"}
    assert not ev.mandate_covers_dims(store, base)
    ok = {**base, "warehouse": "SYN-WH-A-ACCEPTED - SYNA", "warehouse_purpose": "Accepted"}
    assert ev.mandate_covers_dims(store, ok)
    wrong_wh = {**base, "warehouse": "SYN-WH-B-ACCEPTED - SYNA", "warehouse_purpose": "Accepted"}
    assert not ev.mandate_covers_dims(store, wrong_wh)
    wrong_purpose = {
        **base,
        "warehouse": "SYN-WH-A-ACCEPTED - SYNA",
        "warehouse_purpose": "QuarantineCustodyOnly",
    }
    assert not ev.mandate_covers_dims(store, wrong_purpose)
