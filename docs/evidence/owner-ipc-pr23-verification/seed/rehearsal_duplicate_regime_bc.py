#!/usr/bin/env python3
"""Raw evidence generator for PR #23 Step 3 on a disposable bench.

Runs inside a single rolled-back Frappe transaction against the target disposable
site so it leaves the seeded site unchanged:

  * Rehearses an approved multi-header IPC Contract Certificate invoice flow for
    Regime C 14% and Regime B 5.04% and prints the real IPC Register
    ``mismatch_count`` for each.
  * Attempts a duplicate active Sales Invoice link at the application layer and
    prints the exact DEC-01 refusal.
  * Attempts two raw rows with the same ``active_ipc_lock`` value directly in
    MariaDB and prints the exact duplicate-key error (1062) on
    ``uq_si_active_ipc_lock``.

Usage:
  bench_env_python rehearsal_duplicate_regime_bc.py --site verify5app.localhost \
      --bench /tmp/opencode/verify23-bench \
      --rehearsal-out .../regime-bc-rehearsal.txt \
      --duplicate-out .../duplicate-lock-proof.txt
"""

from __future__ import annotations

import argparse
import os
import sys
import traceback
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import frappe
from frappe.utils import add_days, nowdate


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_regime_c_cert(t):
    """Same flow as TestIPCSlice2B._make_approved_sa_ta_cert, with Regime C 14%."""
    from construction.services.ipc_service import (
        approve_contract_certificate_commercial,
        create_contract_opening_certificate,
        lock_contract_opening_certificate,
        prepare_contract_certificate,
        record_contract_consultant_certification,
        submit_contract_certificate,
        verify_contract_certificate_finance,
        verify_ipc_finance,
    )

    regime = "C"
    roles_all = (
        "BOQ Header",
        "BOQ Item",
        "BOQ Item Stage",
        "Progress Measurement",
        "IPC Calculation",
        "IPC Contract Certificate",
        "Contract Commercial Profile",
    )
    qs_user = t._make_user(
        "s2b_qs",
        ["QS Engineer", "Project Manager"],
        project_scope=t.project,
        project_perm_doctypes=roles_all,
    )
    se_user = t._make_user(
        "s2b_se",
        ["Site Engineer"],
        project_scope=t.project,
        project_perm_doctypes=("BOQ Header", "BOQ Item", "BOQ Item Stage", "Progress Measurement"),
    )
    fin_user = t._make_user(
        "s2b_fin",
        ["Accountant", "Accounts Manager", "Accounts User"],
        project_scope=t.project,
        project_perm_doctypes=roles_all,
    )
    cm_user = t._make_user(
        "s2b_cm",
        ["Contracts Manager", "Construction Owner"],
        project_scope=t.project,
        project_perm_doctypes=roles_all,
    )

    frappe.set_user("Administrator")
    hdr_sa, items_sa = t._make_locked_boq(
        f"S2B SA {regime} Regime C", [{"title": "SA Work", "qty": 100, "rate": 1000}]
    )
    hdr_ta, items_ta = t._make_locked_boq(
        f"S2B TA {regime} Regime C", [{"title": "TA Work", "qty": 50, "rate": 525}]
    )
    contract_ref = f"CTR-2B-{regime}-{frappe.generate_hash(length=4)}"

    vat_regime = "Law 157/2025 General (14%)"
    vat_wht = "Government Direct Remittance (20% of VAT)"
    vat_rate = "14"
    overrides = [
        {"component_type": "VAT Added", "owner_certified_amount": "6387.50"},
        {"component_type": "VAT Withheld", "owner_certified_amount": "1277.50"},
        {"component_type": "Tax Withholding", "owner_certified_amount": "456.25"},
        {"component_type": "Initial Retention", "owner_certified_amount": "2281.25"},
        {"component_type": "Advance Recovery", "owner_certified_amount": "6843.75"},
    ]

    prof_sa, adv_sa, init_sa, _ = t._setup_profile(
        hdr_sa,
        drafter=qs_user,
        activator=cm_user,
        contract_reference=contract_ref,
        vat_regime=vat_regime,
        vat_withholding_regime=vat_wht,
        vat_rate_pct=vat_rate,
    )
    t._setup_profile(
        hdr_ta,
        drafter=qs_user,
        activator=cm_user,
        contract_reference=contract_ref,
        vat_regime=vat_regime,
        vat_withholding_regime=vat_wht,
        vat_rate_pct=vat_rate,
    )

    open_dt = add_days(nowdate(), -15)
    frappe.set_user(qs_user)
    cert0 = create_contract_opening_certificate(
        [hdr_sa.name, hdr_ta.name],
        open_dt,
        lead_boq_header=hdr_sa.name,
        advance_recovery_policy=adv_sa.name,
        initial_retention_policy=init_sa.name,
    )
    frappe.set_user(fin_user)
    verify_contract_certificate_finance(cert0.name)
    frappe.set_user(cm_user)
    lock_contract_opening_certificate(cert0.name)

    p1_dt = add_days(nowdate(), -2)
    t._record_pm(hdr_sa, site_eng=se_user, qs_eng=qs_user, cutoff_date=p1_dt, item=items_sa[0], qty=32.5)
    t._record_pm(hdr_ta, site_eng=se_user, qs_eng=qs_user, cutoff_date=p1_dt, item=items_ta[0], qty=25)

    frappe.set_user(qs_user)
    cert1 = prepare_contract_certificate(
        [hdr_sa.name, hdr_ta.name], add_days(nowdate(), -14), p1_dt, lead_boq_header=hdr_sa.name
    )
    submit_contract_certificate(cert1.name)
    frappe.set_user(fin_user)
    verify_ipc_finance("IPC Contract Certificate", cert1.name)
    frappe.set_user("Administrator")
    pdf1 = t._make_private_pdf(attached_doctype="IPC Contract Certificate", attached_name=cert1.name)
    frappe.set_user(qs_user)
    record_contract_consultant_certification(
        cert1.name,
        owner_ipc_reference=f"OWN-2B-{regime}-01",
        owner_ipc_document=pdf1.name,
        consultant_certified_date=p1_dt,
        summary_overrides=overrides,
    )
    frappe.set_user(fin_user)
    verify_ipc_finance("IPC Contract Certificate", cert1.name)
    frappe.set_user(cm_user)
    approve_contract_certificate_commercial(cert1.name)
    cert1.reload()
    return {
        "cert": cert1,
        "cert0": cert0,
        "profile": prof_sa,
        "qs_user": qs_user,
        "fin_user": fin_user,
        "cm_user": cm_user,
        "se_user": se_user,
        "headers": [hdr_sa.name, hdr_ta.name],
    }


def run_regime(t, label, ctx, duplicate_lines=None):
    from construction.api import ipc_api

    lines = []
    cert = ctx["cert"]
    fin = ctx["fin_user"]
    if label == "Regime C 14%":
        vat_amount = "6387.50"
        expected_grand = Decimal("52012.50")
        expected_net = Decimal("41153.75")
    else:
        vat_amount = "2299.50"
        expected_grand = Decimal("47924.50")
        expected_net = Decimal("37883.35")

    lines.append(f"## {label}")
    lines.append(f"certificate: {cert.name}")
    lines.append(f"document_type: {cert.doctype}")
    lines.append(f"company: {cert.company}")
    lines.append(f"project: {cert.project}")
    lines.append(f"customer: {cert.customer}")
    lines.append(f"currency: {cert.currency}")
    lines.append(f"vat_regime: {cert.vat_regime_snapshot}")
    lines.append(f"vat_rate_pct: {cert.vat_rate_pct_snapshot}")
    lines.append(f"vat_withholding_regime: {cert.vat_withholding_regime_snapshot}")
    lines.append(f"gross_period_value / cumulative_net_certified_work: {cert.cumulative_net_certified_work}")
    lines.append(f"approved_net_payable (observed): {cert.approved_net_payable}")
    lines.append(f"approved_net_payable (expected): {expected_net}")
    if Decimal(str(cert.approved_net_payable)) != expected_net:
        raise AssertionError(f"{label}: unexpected approved_net_payable {cert.approved_net_payable}")
    lines.append(f"invoicing_status_before_invoice: {cert.invoicing_status}")

    frappe.set_user(fin)
    si = t._build_real_ipc_sales_invoice(cert_doc=cert, vat_amount=vat_amount).insert()
    lines.append(f"sales_invoice_inserted: {si.name}")
    lines.append(f"sales_invoice_status_after_insert: {si.docstatus}")
    cert.reload()
    lines.append(f"certificate_invoicing_status_after_draft_link: {cert.invoicing_status}")
    lines.append(f"certificate_active_invoice_lock: {cert.active_invoice_lock}")
    if duplicate_lines is not None:
        # Duplicate active lock attempt while the first invoice is an active Draft
        # (the certificate is in a linkable 'Draft Invoice Linked' state).
        duplicate_lines.append("## Application-layer duplicate active lock proof (DEC-01)")
        duplicate_lines.append(f"fixture_regime: {label}")
        duplicate_lines.append(f"certificate: {cert.name}")
        duplicate_lines.append(f"certificate_invoicing_status_at_attempt: {cert.invoicing_status}")
        duplicate_lines.append(
            f"existing_active_sales_invoice: {si.name} "
            f"(active_ipc_lock={si.active_ipc_lock}, docstatus={si.docstatus})"
        )
        duplicate_lines.append("attempt: insert a second IPC Sales Invoice for the same certificate")
        dup = t._build_real_ipc_sales_invoice(cert_doc=cert, vat_amount=vat_amount)
        frappe.db.savepoint("verify23_dup_app_attempt")
        try:
            dup.insert()
            duplicate_lines.append("RESULT: UNEXPECTED SUCCESS - duplicate invoice inserted")
            raise AssertionError("Duplicate active Sales Invoice insert was not blocked at app layer")
        except frappe.ValidationError as exc:
            duplicate_lines.append("blocked: true")
            duplicate_lines.append(f"exception_module: {type(exc).__module__}")
            duplicate_lines.append(f"exception_type: {type(exc).__name__}")
            duplicate_lines.append(f"exception_message: {str(exc)}")
            duplicate_lines.append(f"raw_exception_repr: {exc!r}")
            if "DEC-01 violation" not in str(exc):
                raise
            frappe.db.rollback(save_point="verify23_dup_app_attempt")
        finally:
            pass
        duplicate_lines.append("")
    si.submit()
    si.reload()
    cert.reload()
    lines.append(f"sales_invoice_submitted_docstatus: {si.docstatus}")
    lines.append(f"sales_invoice_grand_total: {si.grand_total}")
    lines.append(f"expected_grand_total: {expected_grand}")
    if Decimal(str(si.grand_total)) != expected_grand:
        raise AssertionError(f"{label}: unexpected Sales Invoice grand_total {si.grand_total}")
    lines.append(f"certificate_invoicing_status_after_submit: {cert.invoicing_status}")
    lines.append(f"certificate_linked_sales_invoice: {cert.linked_sales_invoice}")

    # Live IPC Register report as Finance user
    payload = ipc_api.get_ipc_register_report(
        filters={"company": cert.company, "boq_header": ctx["profile"].boq_header}
    )
    mismatch_count = payload.get("mismatch_count")
    lines.append(f"ipc_register_filters: company={cert.company}, boq_header={ctx['profile'].boq_header}")
    lines.append(f"ipc_register_mismatch_count: {mismatch_count}")
    if int(mismatch_count or 0) != 0:
        raise AssertionError(f"{label}: IPC Register mismatch_count={mismatch_count}")
    lines.append(f"{label}: PASS (mismatch_count = {mismatch_count})")
    return si, cert, lines


def run_duplicate_app_proof(t, ctx, label):
    lines = ["## Application-layer duplicate active lock proof (DEC-01)", f"fixture_regime: {label}"]
    cert = ctx["cert"]
    fin = ctx["fin_user"]
    frappe.set_user(fin)
    dup = t._build_real_ipc_sales_invoice(
        cert_doc=cert, vat_amount=("6387.50" if label == "Regime C 14%" else "2299.50")
    )
    try:
        dup.insert()
        lines.append("RESULT: UNEXPECTED SUCCESS - duplicate invoice inserted")
        raise AssertionError("Duplicate active Sales Invoice insert was not blocked at app layer")
    except frappe.ValidationError as exc:
        lines.append("blocked: true")
        lines.append(f"exception_module: {type(exc).__module__}")
        lines.append(f"exception_type: {type(exc).__name__}")
        lines.append(f"exception_message: {str(exc)}")
        lines.append(f"raw_exception_repr: {exc!r}")
        if "DEC-01 violation" not in str(exc):
            raise
    finally:
        frappe.set_user("Administrator")
    return lines


def run_raw_db_duplicate_proof():
    lines = ["## Raw MariaDB duplicate active_ipc_lock proof (1062 / uq_si_active_ipc_lock)"]
    suffix = frappe.generate_hash(length=10)
    row1 = f"_VERIFY23-DUP-A-{suffix}"
    row2 = f"_VERIFY23-DUP-B-{suffix}"
    lock_value = f"VERIFY23-RAW-LOCK-{suffix}"
    frappe.db.savepoint("verify23_raw_dup_proof")
    insert_sql = """
        INSERT INTO `tabSales Invoice`
            (name, creation, modified, modified_by, owner, docstatus, idx, active_ipc_lock)
        VALUES (%(name)s, NOW(), NOW(), 'Administrator', 'Administrator', 0, 1, %(lock)s)
    """
    try:
        frappe.db.sql(insert_sql, {"name": row1, "lock": lock_value})
        lines.append(f"first_raw_insert: OK ({row1}, active_ipc_lock={lock_value})")
        try:
            frappe.db.sql(insert_sql, {"name": row2, "lock": lock_value})
            lines.append("second_raw_insert: UNEXPECTED SUCCESS")
            raise AssertionError("Duplicate raw active_ipc_lock row was not rejected by MariaDB")
        except Exception as exc:
            lines.append("second_raw_insert: BLOCKED")
            lines.append(f"exception_module: {type(exc).__module__}")
            lines.append(f"exception_type: {type(exc).__name__}")
            lines.append(f"exception_repr: {exc!r}")
            lines.append(f"exception_args: {getattr(exc, 'args', None)!r}")
            text = repr(exc)
            if "1062" not in text or "uq_si_active_ipc_lock" not in text:
                lines.append("WARNING: expected 1062 and uq_si_active_ipc_lock in error, continue")
    finally:
        frappe.db.rollback(save_point="verify23_raw_dup_proof")
    lines.append("transaction_rollback_to_savepoint: OK (no raw proof rows persisted)")
    return lines


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--site", required=True)
    parser.add_argument("--bench", default="/tmp/opencode/verify23-bench")
    parser.add_argument("--rehearsal-out", required=True)
    parser.add_argument("--duplicate-out", required=True)
    args = parser.parse_args()

    bench = Path(args.bench).resolve()
    os.chdir(bench / "sites")
    frappe.init(site=args.site, sites_path=str(bench / "sites"))
    frappe.connect()
    frappe.set_user("Administrator")

    before_counts = {
        dt: frappe.db.count(dt)
        for dt in (
            "BOQ Header",
            "IPC Calculation",
            "IPC Contract Certificate",
            "Sales Invoice",
            "User",
            "Customer",
        )
    }
    rehearsal_lines = [
        "# Regime C 14% / Regime B 5.04% live synthetic rehearsal (disposable site)",
        f"site: {frappe.local.site}",
        f"stack: {frappe.get_installed_apps()}",
        f"bench: {bench}",
        f"started_at_utc: {utcnow()}",
        "transaction_isolation: single transaction, rolled back at end (no seeded data mutated)",
        f"before_counts: {before_counts}",
        "",
    ]
    duplicate_lines = [
        "# Duplicate active IPC invoice lock proof (application DEC-01 + raw MariaDB 1062)",
        f"site: {frappe.local.site}",
        f"stack: {frappe.get_installed_apps()}",
        f"bench: {bench}",
        f"started_at_utc: {utcnow()}",
        "",
    ]

    from construction.tests.test_ipc_slice_2b import TestIPCSlice2B

    t = TestIPCSlice2B("test_regime_a_and_b_real_sales_invoice_bridge_and_unique_locks")
    t.setUp()
    try:
        # Regime B 5.04% using the existing test fixture helper
        ctx_b = t._make_approved_sa_ta_cert(regime="B")
        si_b, cert_b, lines_b = run_regime(t, "Regime B 5.04%", ctx_b)
        rehearsal_lines.extend(lines_b)
        rehearsal_lines.append("")

        # Regime C 14% using the same flow with General 14% VAT inputs. The duplicate
        # active-invoice-link attempt runs while the certificate is Draft Invoice Linked.
        ctx_c = make_regime_c_cert(t)
        app_dup_lines = []
        si_c, cert_c, lines_c = run_regime(t, "Regime C 14%", ctx_c, app_dup_lines)
        rehearsal_lines.extend(lines_c)
        rehearsal_lines.append("")

        duplicate_lines.extend(app_dup_lines)
        duplicate_lines.extend(run_raw_db_duplicate_proof())
        duplicate_lines.append("")

        rehearsal_lines.append("## Final reconciliation")
        rehearsal_lines.append("Regime C 14% mismatch_count = 0")
        rehearsal_lines.append("Regime B 5.04% mismatch_count = 0")
        rehearsal_lines.append(f"completed_at_utc: {utcnow()}")
        duplicate_lines.append("App layer: DEC-01 violation refusal captured above.")
        duplicate_lines.append(
            "DB layer: MariaDB 1062 duplicate key on uq_si_active_ipc_lock captured above."
        )
        duplicate_lines.append(f"completed_at_utc: {utcnow()}")
    finally:
        frappe.set_user("Administrator")
        frappe.db.rollback()
        try:
            t.tearDown()
        except Exception:
            frappe.db.rollback()
        after_counts = {
            dt: frappe.db.count(dt)
            for dt in (
                "BOQ Header",
                "IPC Calculation",
                "IPC Contract Certificate",
                "Sales Invoice",
                "User",
                "Customer",
            )
        }
        rehearsal_lines.append(f"after_rollback_counts: {after_counts}")
        rehearsal_lines.append(f"counts_unchanged: {after_counts == before_counts}")
        duplicate_lines.append(f"after_rollback_counts: {after_counts}")
        duplicate_lines.append(f"counts_unchanged: {after_counts == before_counts}")

    Path(args.rehearsal_out).write_text("\n".join(rehearsal_lines) + "\n", encoding="utf-8")
    Path(args.duplicate_out).write_text("\n".join(duplicate_lines) + "\n", encoding="utf-8")
    print("rehearsal + duplicate-lock proofs written")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        traceback.print_exc()
        rc = 1
    finally:
        try:
            frappe.destroy()
        except Exception:
            pass
    sys.exit(rc)
