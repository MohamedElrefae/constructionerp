"""WP03 correlated-mandate evaluator: pure-core offline vectors.

Loads the evaluator by path (it is frappe-free at import) and pins the
non-union, fail-closed semantics of the first vertical slice.
"""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timedelta
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "construction" / "services" / "mandate_evaluator.py"
SPEC = importlib.util.spec_from_file_location("mandate_evaluator", MODULE_PATH)
ev = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(ev)

NOW = datetime(2026, 12, 15, 12, 0, 0)
USER = "syn-qs-01@example.invalid"


def mandate(mid, template, project, boq, **over):
    row = {
        "mandate_id": mid,
        "user": USER,
        "template_id": template,
        "company": "SYN-COMPANY-A",
        "project": project,
        "department": "SYN-DEPT-CIVIL",
        "package": "SYN-PKG-A1" if project.endswith("-A") else "SYN-PKG-B1",
        "zone": "SYN-ZONE-A1" if project.endswith("-A") else "SYN-ZONE-B1",
        "boq_header": boq,
        "execution_node": "SYN-EBN-A1",
        "cost_center": None,
        "warehouse_scope": None,
        "account_scope": None,
        "supplier_scope": None,
        "dimensions_json": None,
        "currency": "EGP",
        "monetary_limit": 0,
        "starts_at": NOW - timedelta(days=1),
        "ends_at": NOW + timedelta(days=180),
        "state": "Active",
        "policy_revision": 1,
    }
    row.update(over)
    return row


QS_A = mandate("M-QS-A-REVIEWER", "qs-reviewer", "SYN-PROJECT-A", "SYN-BOQ-A1")
QS_B = mandate("M-QS-B-OBSERVER", "qs-observer", "SYN-PROJECT-B", "SYN-BOQ-B1")
# Strict BD-15: target dims are resolved from the trusted record/parent
# by callers and must carry every required dimension (QS: company,
# project, package, boq_header) for a record authorization to pass.
DIMS_A = {
    "company": "SYN-COMPANY-A",
    "project": "SYN-PROJECT-A",
    "package": "SYN-PKG-A1",
    "boq_header": "SYN-BOQ-A1",
}
DIMS_B = {
    "company": "SYN-COMPANY-A",
    "project": "SYN-PROJECT-B",
    "package": "SYN-PKG-B1",
    "boq_header": "SYN-BOQ-B1",
}
DIMS_C = {
    "company": "SYN-COMPANY-A",
    "project": "SYN-PROJECT-C",
    "package": "SYN-PKG-C1",
    "boq_header": "SYN-BOQ-C1",
}


def decide(mandates, action, dims, **kw):
    return ev.evaluate_against(
        mandates,
        user=USER,
        action=action,
        target_dims=dims,
        current_policy_revision=kw.pop("rev", 1),
        now=kw.pop("now", NOW),
        **kw,
    )


def test_qs_reviewer_a_allows_review_inside_a():
    d = decide([QS_A, QS_B], "review_measurement", DIMS_A, context={"actor_is_submitter": False})
    assert d["allowed"] and d["delivery"] == "allow" and d["mandate_id"] == "M-QS-A-REVIEWER"


def test_non_union_reviewer_authority_never_reaches_observer_b():
    d = decide([QS_A, QS_B], "review_measurement", DIMS_B, context={"actor_is_submitter": False})
    assert not d["allowed"]


def test_observer_b_projection_only():
    d = decide([QS_A, QS_B], "view_operational_detail", DIMS_B)
    assert d["allowed"] and d["delivery"] == "projection"
    d = decide([QS_A, QS_B], "create_or_edit_field_record", DIMS_B)
    assert not d["allowed"]


def test_excluded_c_denied_every_action():
    for action in (
        "view_operational_detail",
        "review_measurement",
        "print_document",
        "export_data",
        "download_private_attachment",
        "share_record_via_docshare",
    ):
        assert not decide([QS_A, QS_B], action, DIMS_C)["allowed"], action


def test_print_export_share_never_granted():
    for action in ("print_document", "export_data", "share_record_via_docshare", "approve_own_work"):
        assert not decide([QS_A], action, DIMS_A)["allowed"], action


def test_self_review_denied():
    d = decide([QS_A], "review_measurement", DIMS_A, context={"actor_is_submitter": True})
    assert not d["allowed"]


def test_expired_and_revoked_and_suspended_deny():
    expired = mandate("M-X", "qs-reviewer", "SYN-PROJECT-A", "SYN-BOQ-A1", ends_at=NOW - timedelta(seconds=1))
    assert decide([expired], "review_measurement", DIMS_A)["reason_code"] == "mandate_expired"
    revoked = {**QS_A, "state": "Revoked"}
    assert decide([revoked], "review_measurement", DIMS_A)["reason_code"] == "mandate_revoked"
    assert not decide([revoked, QS_B], "review_measurement", DIMS_A)["allowed"]
    suspended = {**QS_A, "state": "Suspended"}
    assert not decide([suspended], "review_measurement", DIMS_A)["allowed"]


def test_revoke_a_preserves_b():
    revoked_a = {**QS_A, "state": "Revoked"}
    assert not decide([revoked_a, QS_B], "view_operational_detail", DIMS_A)["allowed"]
    d = decide([revoked_a, QS_B], "view_operational_detail", DIMS_B)
    assert d["allowed"] and d["delivery"] == "projection"


def test_stale_policy_revision_denies():
    assert not decide([QS_A], "review_measurement", DIMS_A, rev=2)["allowed"]


def test_future_mandate_denies_inclusive_start_exclusive_end():
    future = {**QS_A, "starts_at": NOW + timedelta(days=1)}
    assert not decide([future], "review_measurement", DIMS_A)["allowed"]
    boundary = {**QS_A, "ends_at": NOW}
    assert not decide([boundary], "review_measurement", DIMS_A)["allowed"]


def test_missing_required_mandate_value_never_all():
    broken = {**QS_A, "project": None}
    assert not ev.mandate_covers_dims(broken, DIMS_A)
    assert not decide([broken], "view_operational_detail", DIMS_A)["allowed"]


def test_disabled_and_guest_and_no_mandate_deny():
    assert (
        decide([QS_A], "view_operational_detail", DIMS_A, user_enabled=False)["reason_code"]
        == "user_disabled"
    )
    assert not decide([], "view_operational_detail", DIMS_A)["allowed"]


def test_cross_dimension_mix_denied():
    mixed = {"company": "SYN-COMPANY-A", "project": "SYN-PROJECT-A", "boq_header": "SYN-BOQ-B1"}
    assert not decide([QS_A, QS_B], "review_measurement", mixed)["allowed"]


def test_ceiling_actions_enforce_limit_and_currency():
    pm = mandate(
        "M-PM-A",
        "project-manager",
        "SYN-PROJECT-A",
        None,
        cost_center="SYN-CC-A1",
        monetary_limit="250000.00",
    )
    pm["boq_header"] = None
    dims = {"company": "SYN-COMPANY-A", "project": "SYN-PROJECT-A", "cost_center": "SYN-CC-A1"}
    ok = decide(
        [pm],
        "approve_purchase_order",
        dims,
        context={"amount": "250000.00", "currency": "EGP", "actor_is_maker": False},
    )
    assert ok["allowed"]
    over = decide(
        [pm],
        "approve_purchase_order",
        dims,
        context={"amount": "250001.00", "currency": "EGP", "actor_is_maker": False},
    )
    assert not over["allowed"]
    wrong_ccy = decide(
        [pm],
        "approve_purchase_order",
        dims,
        context={"amount": "1.00", "currency": "USD", "actor_is_maker": False},
    )
    assert not wrong_ccy["allowed"]


def test_missing_required_target_package_denies():
    missing = {k: v for k, v in DIMS_A.items() if k != "package"}
    assert not ev.mandate_covers_dims(QS_A, missing)
    assert not decide([QS_A, QS_B], "review_measurement", missing)["allowed"]
    assert not decide([QS_A, QS_B], "view_operational_detail", missing)["allowed"]


def test_missing_required_target_boq_denies():
    missing = {k: v for k, v in DIMS_A.items() if k != "boq_header"}
    assert not decide([QS_A], "review_measurement", missing)["allowed"]
    missing_b = {k: v for k, v in DIMS_B.items() if k != "boq_header"}
    assert not decide([QS_A, QS_B], "view_operational_detail", missing_b)["allowed"]


def test_missing_required_target_company_denies():
    missing = {k: v for k, v in DIMS_A.items() if k != "company"}
    assert not decide([QS_A], "view_operational_detail", missing)["allowed"]


def test_mismatched_required_package_denies_no_combining():
    # Project/BOQ of A with the package of B: no single mandate covers.
    mixed = {**DIMS_A, "package": "SYN-PKG-B1"}
    assert not decide([QS_A, QS_B], "review_measurement", mixed)["allowed"]
    assert not decide([QS_A, QS_B], "view_operational_detail", mixed)["allowed"]
    # Package of A with project/BOQ of B: observer B must not widen.
    mixed_b = {**DIMS_B, "package": "SYN-PKG-A1"}
    assert not decide([QS_A, QS_B], "view_operational_detail", mixed_b)["allowed"]


def test_blank_required_package_value_never_all():
    broken = {**QS_A, "package": None}
    assert not ev.mandate_covers_dims(broken, DIMS_A)


def test_warehouse_required_must_be_present_and_match():
    store = mandate(
        "M-SK-A",
        "storekeeper",
        "SYN-PROJECT-A",
        None,
        warehouse_scope='[{"warehouse": "SYN-WH-A-ACCEPTED - SYNA", "purpose": "Accepted"}]',
        dimensions_json='{"warehouse_purpose": "required"}',
    )
    base = {"company": "SYN-COMPANY-A", "project": "SYN-PROJECT-A"}
    assert not ev.mandate_covers_dims(store, base)
    good = {**base, "warehouse": "SYN-WH-A-ACCEPTED - SYNA", "warehouse_purpose": "Accepted"}
    assert ev.mandate_covers_dims(store, good)
    bad = {**base, "warehouse": "SYN-WH-A-ACCEPTED - SYNA", "warehouse_purpose": "Quarantine"}
    assert not ev.mandate_covers_dims(store, bad)


def test_probe_unavailable_is_none_not_false(monkeypatch):
    monkeypatch.setattr(ev, "frappe", None)
    assert ev.mandate_user_probe(USER) is None
    assert ev.mandate_user_probe("Guest") is False
    assert ev.mandate_user_probe("Administrator") is False
    assert ev.is_mandate_user(USER) is False  # boolean wrapper only


def test_template_registry_covers_wp02_templates():
    templates = (
        json.loads((Path(MODULE_PATH).resolve().parents[2] / "data" / "role-templates.json").read_text())
        if (Path(MODULE_PATH).resolve().parents[2] / "data" / "role-templates.json").exists()
        else None
    )
    assert set(ev.TEMPLATE_ACTION_GRANTS) == {
        "site-engineer",
        "qs-reviewer",
        "qs-observer",
        "project-manager",
        "contracts-manager",
        "project-accountant-preparer",
        "finance-checker",
        "purchase-officer-preparer",
        "storekeeper",
        "owner-gm-oversight",
    }
    for grants in ev.TEMPLATE_ACTION_GRANTS.values():
        for forbidden in ("print_document", "export_data", "share_record_via_docshare", "approve_own_work"):
            assert forbidden not in grants["allow"] + grants["conditional"] + grants["projection"]
    if templates:  # pragma: no cover - file lives in the WP02 pack, not the repo
        assert templates["templates"]
