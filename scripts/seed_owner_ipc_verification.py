#!/usr/bin/env python3
"""Deterministic fresh-site seed for Owner IPC PR #23 verification.

This script is intended to be committed to the construction repository as
``scripts/seed_owner_ipc_verification.py``.  It builds the synthetic UAT data set
described in ``docs/OWNER_IPC_END_TO_END_USER_AND_UI_TEST_GUIDE.md`` (Part C.1)
from an empty Frappe/ERPNext site.

Security / confidentiality:
  * User passwords are read ONLY from the ``OWNER_IPC_SEED_PASSWORD`` environment
    variable.  Passwords are never written to stdout, logs, or the manifest.
  * The manifest contains usernames, roles and deterministic document names only.

Usage (from a bench directory, using the bench virtualenv Python):
  OWNER_IPC_SEED_PASSWORD=... /path/to/bench/env/bin/python \
      scripts/seed_owner_ipc_verification.py \
      --site verify5app.localhost --bench /path/to/bench \
      --manifest /path/to/seed-manifest.json \
      --log /path/to/seed-run.log

The script is safe to run on a fresh site.  It performs the disabled-flag negative
check first (enable_ipc_certification = 0), then enables the Guide A.2 flags and
seeds:
  * EGP company (ZZ-FD11-REH Contracting (SYNTHETIC)), Egyptian customers,
    settlement accounts, Regime C 14% / Regime B 5.04% VAT templates and the
    non-stock summary billing item IPC-CONTRACT-WORKS.
  * E2E project with locked BOQ pair BOQ-E2E-SA + BOQ-E2E-TA, shared contract
    reference, Original Lock baselines, Items 1-4 and active Manual profiles.
  * FD-21 roster SA-001..SA-005 on BOQ-E2E-SA.
  * Six distinct SoD users (Site A limited to SA-001..002, Site B, QS, Commercial
    preparer, Commercial approver, Finance) with explicit Has Role rows and
    whole-BOQ User Scope Context rows.
  * Live SoD refusal proofs (same-user profile activation and self-acceptance).
  * A Policy Assisted / Applied cutover fixture for Slice 3C held-fund and parity
    tests (Finance-frozen two-period reference shadow), with Finance-approved
    account mappings.
  * `_Test Company` / `_Test Construction BOQ Project` fixtures required by the
    existing FD-21 and Slice 2D/3C live test modules (these modules look up those
    exact fixture names and the ZZ-FD11-REH synthetic rehearsal company/project).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import frappe
from frappe.utils import nowdate

E2E_COMPANY = "ZZ-FD11-REH Contracting (SYNTHETIC)"
E2E_ABBR = "ZFR"
E2E_PROJECT = "ZZ-FD11-REH Delta Villas Phase 2 (SYNTHETIC)"
E2E_CUSTOMER = "ZZ-FD11-REH Employer Authority (SYNTHETIC)"
E2E_CONTRACT_REF = "CTR-E2E-IPC-001"
E2E_BOQ_SA = "BOQ-E2E-SA"
E2E_BOQ_TA = "BOQ-E2E-TA"
E2E_UNIT_CODES = ["SA-001", "SA-002", "SA-003", "SA-004", "SA-005"]

HF_PROJECT = E2E_PROJECT
HF_CUSTOMER = E2E_CUSTOMER
HF_BOQ = "BOQ-HF-CUTOVER"
HF_CONTRACT_REF = "CTR-HF-CUTOVER-001"
HF_CUTOVER_DATE = "2026-11-01"
HF_SHADOW_PERIODS = (
    ("2026-11-01", "2026-11-15", 1),
    ("2026-11-16", "2026-11-30", 2),
)

TEST_COMPANY = "_Test Company"
TEST_ABBR = "_TC"
TEST_PROJECT = "_Test Construction BOQ Project"
TEST_CUSTOMER = "Verify23 Stage2 Fixture Customer (SYNTHETIC)"
TEST_BOQ = "BOQ-VERIFY23-STAGE2"

SEED_USERS = {
    "site_a": {
        "email": "site_a_e2e@example.com",
        "first_name": "Site A",
        "roles": ["Site Engineer", "Projects User"],
        "scope": "e2e_project",
        "location_codes": ["SA-001", "SA-002"],
    },
    "site_b": {
        "email": "site_b_e2e@example.com",
        "first_name": "Site B",
        "roles": ["Site Engineer", "Project Manager", "Projects User"],
        "scope": "e2e_project",
    },
    "qs": {
        "email": "qs_e2e@example.com",
        "first_name": "QS Engineer",
        "roles": ["QS Engineer", "Projects User"],
        "scope": "e2e_project",
    },
    "commercial_preparer": {
        "email": "cm_prep_e2e@example.com",
        "first_name": "Commercial Preparer",
        "roles": ["Contracts Manager", "Projects User"],
        "scope": "e2e_project",
    },
    "commercial_approver": {
        "email": "cm_approve_e2e@example.com",
        "first_name": "Commercial Approver",
        "roles": ["Contracts Manager", "Construction Owner", "Projects User"],
        "scope": "e2e_project",
    },
    "finance": {
        "email": "fin_e2e@example.com",
        "first_name": "Finance",
        "roles": ["Accountant", "Accounts Manager", "Accounts User", "Projects User"],
        "scope": "e2e_project",
    },
}

FIXTURE_USERS = {
    "fixture_preparer": {
        "email": "verify23.fixture.prep@example.test",
        "first_name": "Fixture Preparer",
        "roles": ["Contracts Manager", "Projects User"],
        "scope": "test_project",
    },
    "fixture_approver": {
        "email": "verify23.fixture.approve@example.test",
        "first_name": "Fixture Approver",
        "roles": ["Contracts Manager", "Construction Owner", "Projects User"],
        "scope": "test_project",
    },
    "fixture_finance": {
        "email": "verify23.fixture.finance@example.test",
        "first_name": "Fixture Finance",
        "roles": ["Accountant", "Accounts Manager", "Accounts User", "Projects User"],
        "scope": "test_project",
    },
}

FLAG_FIELDS = (
    "enable_stage_plan_revisions",
    "enable_progress_measurement_ledger",
    "enable_ipc_certification",
    "enable_scope_context",
    "enable_option_b_report_access_bypass",
    "enable_project_locations",
    "enable_scope_company",
    "enable_scope_cost_center",
    "enable_scope_project",
)

REQUIRED_FLAGS = {
    "enable_stage_plan_revisions": 1,
    "enable_progress_measurement_ledger": 1,
    "enable_ipc_certification": 1,
    "enable_scope_context": 1,
    "enable_option_b_report_access_bypass": 0,
    "enable_project_locations": 1,
}

_log_path: Path | None = None
_log_lines: list[str] = []


def log(message: str) -> None:
    line = f"{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} {message}"
    print(line)
    _log_lines.append(line)


def flush_log() -> None:
    if _log_path:
        _log_path.parent.mkdir(parents=True, exist_ok=True)
        _log_path.write_text("\n".join(_log_lines) + "\n", encoding="utf-8")


def err_dict(exc: BaseException) -> dict:
    return {
        "exception_type": type(exc).__name__,
        "message": str(exc).strip(),
    }


def clear_scope_cache(user: str | None = None) -> None:
    try:
        frappe.clear_cache(user=user)
    except Exception:
        pass
    for attr in ("_boq_perm_scope_dims", "_fd21_location_access_cache"):
        if hasattr(frappe.local, attr):
            try:
                delattr(frappe.local, attr)
            except Exception:
                pass


def get_flags() -> dict:
    return {field: frappe.db.get_single_value("Construction Settings", field) for field in FLAG_FIELDS}


def set_flags(values: dict) -> None:
    for field, value in values.items():
        frappe.db.set_single_value("Construction Settings", field, value)
    frappe.clear_cache()


def ensure_warehouse_type(name: str) -> None:
    if not frappe.db.exists("Warehouse Type", name):
        frappe.get_doc({"doctype": "Warehouse Type", "name": name}).insert(ignore_permissions=True)


def ensure_uom(name: str) -> None:
    if not frappe.db.exists("UOM", name):
        frappe.get_doc({"doctype": "UOM", "uom_name": name, "enabled": 1}).insert(ignore_permissions=True)


def ensure_tree_master(
    doctype: str,
    name_field: str,
    parent_field: str,
    root_name: str,
    leaf_name: str,
    leaf_extra: dict | None = None,
) -> str:
    """Ensure a minimal two-level ERPNext tree master exists and return its leaf name."""
    leaf = frappe.db.get_value(doctype, {name_field: leaf_name}, "name")
    if leaf:
        return leaf
    if not frappe.db.exists(doctype, root_name):
        frappe.get_doc({"doctype": doctype, name_field: root_name, "is_group": 1}).insert(
            ignore_permissions=True
        )
    payload = {
        "doctype": doctype,
        name_field: leaf_name,
        parent_field: root_name,
        "is_group": 0,
    }
    if leaf_extra:
        payload.update(leaf_extra)
    doc = frappe.get_doc(payload).insert(ignore_permissions=True)
    return doc.name


def ensure_item_group() -> str:
    return ensure_tree_master(
        "Item Group", "item_group_name", "parent_item_group", "All Item Groups", "Services"
    )


def ensure_customer_group() -> str:
    return ensure_tree_master(
        "Customer Group",
        "customer_group_name",
        "parent_customer_group",
        "All Customer Groups",
        "Commercial",
    )


def ensure_territory() -> str:
    return ensure_tree_master("Territory", "territory_name", "parent_territory", "All Territories", "Egypt")


def ensure_company(name: str, abbr: str, currency: str, country: str) -> str:
    existing = frappe.db.get_value("Company", {"company_name": name}, "name")
    if existing:
        return existing
    ensure_warehouse_type("Transit")
    doc = frappe.get_doc(
        {
            "doctype": "Company",
            "company_name": name,
            "abbr": abbr,
            "default_currency": currency,
            "country": country,
        }
    ).insert(ignore_permissions=True)
    return doc.name


def ensure_customer(name: str, default_currency: str | None = None) -> str:
    existing = frappe.db.get_value("Customer", {"customer_name": name}, "name")
    if existing:
        return existing
    group = frappe.db.get_value("Customer Group", {"is_group": 0}, "name") or ensure_customer_group()
    territory = frappe.db.get_value("Territory", {"is_group": 0}, "name") or ensure_territory()
    payload = {
        "doctype": "Customer",
        "customer_name": name,
        "customer_group": group,
        "territory": territory,
    }
    if default_currency:
        payload["default_currency"] = default_currency
    doc = frappe.get_doc(payload).insert(ignore_permissions=True)
    return doc.name


def _parent_account(company: str, root_type: str) -> str:
    preferred = frappe.db.get_value(
        "Account",
        {
            "company": company,
            "is_group": 1,
            "root_type": root_type,
            "account_name": ["like", "%Current Assets%"],
        },
        "name",
    )
    if root_type == "Asset" and preferred:
        return preferred
    preferred = frappe.db.get_value(
        "Account",
        {
            "company": company,
            "is_group": 1,
            "root_type": root_type,
            "account_name": ["like", "%Current Liabilities%"],
        },
        "name",
    )
    if root_type == "Liability" and preferred:
        return preferred
    parent = frappe.db.get_value(
        "Account", {"company": company, "is_group": 1, "root_type": root_type}, "name", order_by="lft asc"
    )
    if not parent:
        frappe.throw(f"No group account found for company {company} root_type {root_type}")
    return parent


def ensure_account(company: str, account_name: str, root_type: str, account_type: str = "") -> str:
    existing = frappe.db.get_value("Account", {"company": company, "account_name": account_name}, "name")
    if existing:
        return existing
    currency = frappe.db.get_value("Company", company, "default_currency")
    doc = frappe.get_doc(
        {
            "doctype": "Account",
            "account_name": account_name,
            "company": company,
            "parent_account": _parent_account(company, root_type),
            "root_type": root_type,
            "account_type": account_type,
            "account_currency": currency,
            "is_group": 0,
        }
    ).insert(ignore_permissions=True)
    return doc.name


def company_cost_center(company: str) -> str:
    cc = frappe.db.get_value("Company", company, "cost_center")
    if not cc:
        cc = frappe.db.get_value(
            "Cost Center", {"company": company, "is_group": 0}, "name", order_by="lft asc"
        )
    if not cc:
        frappe.throw(f"No cost center found for company {company}")
    return cc


def ensure_company_accounts(company: str) -> dict:
    mapping = {
        "Output VAT Payable": ensure_account(company, "Output VAT Payable", "Liability", "Tax"),
        "VAT Direct Remittance Receivable": ensure_account(
            company, "VAT Direct Remittance Receivable", "Asset"
        ),
        "WHT Receivable": ensure_account(company, "WHT Receivable", "Asset"),
        "Customer Advance Liability": ensure_account(company, "Customer Advance Liability", "Liability"),
        "Initial Retention Asset": ensure_account(company, "Initial Retention Asset", "Asset"),
        "Final Retention Asset": ensure_account(company, "Final Retention Asset", "Asset"),
        "Social Insurance Receivable": ensure_account(company, "Social Insurance Receivable", "Asset"),
        "Advance Recovery Asset": ensure_account(company, "Advance Recovery Asset", "Asset"),
        "Penalty / Liquidated Damages Expense": ensure_account(
            company, "Penalty / Liquidated Damages Expense", "Expense"
        ),
        "Other Deductions Expense": ensure_account(company, "Other Deductions Expense", "Expense"),
    }
    return mapping


def ensure_tax_templates(company: str, accounts: dict) -> list[dict]:
    cc = company_cost_center(company)
    created = []
    for title, rate in (
        ("VAT 14% - Regime C", 14.0),
        ("VAT 5.04% (36% x 14%) - Regime B", 5.04),
    ):
        existing = frappe.db.get_value(
            "Sales Taxes and Charges Template", {"title": title, "company": company}, "name"
        )
        if existing:
            created.append({"name": existing, "title": title, "rate": rate})
            continue
        doc = frappe.get_doc(
            {
                "doctype": "Sales Taxes and Charges Template",
                "title": title,
                "company": company,
                "disabled": 0,
                "is_default": 0,
                "taxes": [
                    {
                        "charge_type": "On Net Total",
                        "account_head": accounts["Output VAT Payable"],
                        "description": "VAT Added",
                        "rate": rate,
                        "cost_center": cc,
                    }
                ],
            }
        ).insert(ignore_permissions=True)
        if doc.name != title:
            from frappe.model.rename_doc import rename_doc as _rename_doc

            _rename_doc(
                "Sales Taxes and Charges Template",
                doc.name,
                title,
                force=True,
                ignore_permissions=True,
                show_alert=False,
                rebuild_search=False,
            )
            doc = frappe.get_doc("Sales Taxes and Charges Template", title)
        created.append({"name": doc.name, "title": title, "rate": rate})
    # Disable any placeholder Egypt template shipped by the compliance app.
    placeholders = frappe.get_all(
        "Sales Taxes and Charges Template",
        filters={
            "company": company,
            "name": ["like", "Egypt Tax%"],
            "disabled": 0,
        },
        pluck="name",
        limit_page_length=0,
        ignore_permissions=True,
    )
    for placeholder in placeholders or ():
        frappe.db.set_value("Sales Taxes and Charges Template", placeholder, "disabled", 1)
    for entry in created:
        entry["disabled"] = int(
            frappe.db.get_value("Sales Taxes and Charges Template", entry["name"], "disabled") or 0
        )
    created.append({"disabled_placeholders": placeholders or []})
    return created


def ensure_summary_item() -> str:
    item_code = "IPC-CONTRACT-WORKS"
    if frappe.db.exists("Item", item_code):
        return item_code
    item_group = frappe.db.get_value("Item Group", {"is_group": 0}, "name") or ensure_item_group()
    uom = frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos"
    frappe.get_doc(
        {
            "doctype": "Item",
            "item_code": item_code,
            "item_name": "IPC Contract Works Summary",
            "item_group": item_group,
            "stock_uom": uom,
            "is_stock_item": 0,
            "is_sales_item": 1,
        }
    ).insert(ignore_permissions=True)
    return item_code


def ensure_user(spec: dict, password: str) -> dict:
    email = spec["email"]
    if frappe.db.exists("User", email):
        user = frappe.get_doc("User", email)
        user.enabled = 1
        user.user_type = "System User"
        user.send_welcome_email = 0
        user.set("roles", [])
        for role in spec["roles"]:
            user.append("roles", {"role": role})
        user.save(ignore_permissions=True)
    else:
        user = frappe.get_doc(
            {
                "doctype": "User",
                "email": email,
                "first_name": spec["first_name"],
                "last_name": "Synthetic",
                "enabled": 1,
                "user_type": "System User",
                "send_welcome_email": 0,
                "language": "en",
                "roles": [{"role": role} for role in spec["roles"]],
            }
        ).insert(ignore_permissions=True)
    user.new_password = password
    user.save(ignore_permissions=True)
    explicit_roles = sorted(
        frappe.get_all(
            "Has Role",
            filters={"parent": email, "parenttype": "User"},
            pluck="role",
            ignore_permissions=True,
        )
    )
    return {"username": email, "roles": explicit_roles, "enabled": 1}


def ensure_scope_context(user: str, company: str, project: str) -> str:
    existing = frappe.db.get_value("User Scope Context", {"user": user}, "name")
    if existing:
        doc = frappe.get_doc("User Scope Context", existing)
        doc.company = company
        doc.project = project
        doc.cost_center = company_cost_center(company)
        doc.save(ignore_permissions=True)
    else:
        doc = frappe.get_doc(
            {
                "doctype": "User Scope Context",
                "user": user,
                "company": company,
                "project": project,
                "cost_center": company_cost_center(company),
            }
        ).insert(ignore_permissions=True)
    clear_scope_cache(user)
    return doc.name


def ensure_project(
    project_name: str, company: str, customer: str | None = None, percent_complete: str = "Manual"
) -> str:
    existing = frappe.db.get_value("Project", {"project_name": project_name}, "name")
    if existing:
        frappe.db.set_value(
            "Project",
            existing,
            {
                "company": company,
                "percent_complete_method": percent_complete,
                "cost_center": frappe.db.get_value("Project", existing, "cost_center")
                or company_cost_center(company),
                **(
                    {"customer": customer}
                    if customer and not frappe.db.get_value("Project", existing, "customer")
                    else {}
                ),
            },
        )
        return existing
    payload = {
        "doctype": "Project",
        "project_name": project_name,
        "company": company,
        "naming_series": "PROJ-.####",
        "percent_complete_method": percent_complete,
        "cost_center": company_cost_center(company),
    }
    if customer:
        payload["customer"] = customer
    doc = frappe.get_doc(payload).insert(ignore_permissions=True)
    frappe.db.set_value("Project", doc.name, "percent_complete_method", percent_complete)
    return doc.name


def ensure_approved_account_profile(company: str, user: str, mappings: dict[str, str], notes: str) -> dict:
    existing = frappe.db.get_value(
        "IPC Financial Account Profile", {"company": company, "status": "Approved"}, "name"
    )
    if existing:
        doc = frappe.get_doc("IPC Financial Account Profile", existing)
    else:
        frappe.set_user(user)
        try:
            cc = company_cost_center(company)
            rows = [
                {"component_type": component, "account": account, "cost_center": cc}
                for component, account in mappings.items()
            ]
            doc = frappe.get_doc(
                {
                    "doctype": "IPC Financial Account Profile",
                    "company": company,
                    "status": "Approved",
                    "company_currency": frappe.db.get_value("Company", company, "default_currency"),
                    "accounts": rows,
                    "notes": notes,
                }
            ).insert(ignore_permissions=True)
        finally:
            frappe.set_user("Administrator")
    return {
        "name": doc.name,
        "company": company,
        "status": doc.status,
        "company_currency": doc.company_currency,
        "mapped_components": sorted(
            {
                (row.component_type or "").strip()
                for row in (doc.get("accounts") or ())
                if (row.component_type or "").strip()
            }
        ),
    }


def ensure_deduction_type() -> dict:
    name = "INIT-RET"
    if frappe.db.exists("Contract Deduction Type", name):
        return {"name": name}
    doc = frappe.get_doc(
        {
            "doctype": "Contract Deduction Type",
            "deduction_code": name,
            "deduction_name_en": "Initial Retention",
            "deduction_name_ar": "الاستبقاء الأولي",
            "accounting_class": "Refundable / Releasable Held Fund",
            "summary_bucket": "Initial Retention",
            "is_releasable": 1,
            "lg_replacement_allowed": 1,
            "description": "Synthetic seed deduction type for Slice 3B/3C cutover fixture.",
        }
    ).insert(ignore_permissions=True)
    return {"name": doc.name, "deduction_code": doc.deduction_code}


def create_locked_boq(
    header_name: str,
    title: str,
    project: str,
    contract_ref: str,
    items: list[dict],
    *,
    roster_enabled: int = 0,
    expected_units: int = 0,
) -> dict:
    from construction.services.quantity_revisions import create_lock_baseline

    header = frappe.get_doc(
        {
            "doctype": "BOQ Header",
            "title": title,
            "project": project,
            "status": "Draft",
            "boq_type": "Contract",
            "contract_mode": "Private Fixed BOQ",
            "contract_ref": contract_ref,
            "employer_authority_name": "Synthetic Employer Authority",
            "physical_unit_roster_enabled": roster_enabled,
            "expected_physical_unit_count": expected_units,
        }
    ).insert(ignore_permissions=True)
    if header.name != header_name:
        from frappe.model.rename_doc import rename_doc as _rename_doc

        _rename_doc(
            "BOQ Header",
            header.name,
            header_name,
            force=True,
            ignore_permissions=True,
            show_alert=False,
            rebuild_search=False,
        )
        header = frappe.get_doc("BOQ Header", header_name)
    group = frappe.get_doc(
        {
            "doctype": "BOQ Structure",
            "boq_header": header.name,
            "title": f"{title} Group",
            "is_group": 1,
            "project": project,
        }
    ).insert(ignore_permissions=True)
    item_records = []
    for spec in items:
        leaf = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header.name,
                "parent_structure": group.name,
                "title": spec["title"],
                "is_group": 0,
                "project": project,
            }
        ).insert(ignore_permissions=True)
        item = frappe.get_doc("BOQ Item", {"structure": leaf.name})
        item.quantity = spec["qty"]
        item.unit = spec["unit"]
        item.contract_unit_price = spec["rate"]
        item.est_unit_cost = round(float(spec["rate"]) * 0.7, 2)
        item.factor = spec.get("factor", 1)
        item.cost_item = spec["title"]
        if spec.get("stages"):
            item.has_stages = 1
        item.save(ignore_permissions=True)
        stage_names = []
        for st_spec in spec.get("stages") or ():
            stage = frappe.get_doc(
                {
                    "doctype": "BOQ Item Stage",
                    "boq_item": item.name,
                    "boq_header": header.name,
                    "project": project,
                    "boq_structure": leaf.name,
                    "stage_code": st_spec["code"],
                    "stage_name": st_spec["name"],
                    "planned_qty": st_spec["qty"],
                }
            ).insert(ignore_permissions=True)
            stage_names.append(
                {
                    "name": stage.name,
                    "stage_code": stage.stage_code,
                    "stage_name": stage.stage_name,
                    "planned_qty": float(stage.planned_qty),
                }
            )
        item.reload()
        item_records.append(
            {
                "name": item.name,
                "title": spec["title"],
                "structure": leaf.name,
                "quantity": float(item.quantity),
                "unit": item.unit,
                "contract_unit_price": float(item.contract_unit_price),
                "has_stages": int(item.has_stages or 0),
                "stages": stage_names,
            }
        )
    for status in ("Pricing", "Frozen", "Locked"):
        header.reload()
        header.status = status
        header.save(ignore_permissions=True)
    baseline = create_lock_baseline(header.name)
    header.reload()
    revision_rows = frappe.get_all(
        "BOQ Quantity Revision",
        filters={"boq_header": header.name, "revision_type": "Original Lock"},
        fields=["name", "boq_item", "revision_type", "status", "revised_qty"],
        order_by="boq_item asc",
        limit_page_length=0,
        ignore_permissions=True,
    )
    contract_item_names = sorted(row["name"] for row in item_records)
    revision_item_names = sorted(row["boq_item"] for row in revision_rows)
    if contract_item_names != revision_item_names:
        frappe.throw(
            f"Original Lock baseline mismatch on {header.name}: contract_items={contract_item_names} "
            f"orig_lock_items={revision_item_names}"
        )
    return {
        "header": header.name,
        "project": header.project,
        "status": header.status,
        "contract_ref": header.contract_ref,
        "total_contract_value": float(header.total_contract_value or 0),
        "baseline_result": baseline,
        "items": item_records,
        "original_lock_revisions": [
            {
                "name": row["name"],
                "boq_item": row["boq_item"],
                "status": row["status"],
                "revised_qty": float(row["revised_qty"]),
            }
            for row in revision_rows
        ],
        "orig_lock_items": revision_item_names,
        "contract_items": contract_item_names,
    }


def create_policies_and_profile(
    header_name: str,
    project: str,
    company: str,
    customer: str,
    contract_ref: str,
    drafter: str,
    activator: str,
    *,
    contract_type: str = "Private Fixed BOQ",
    deduction_mode: str = "none",
    deduction_calculation_mode: str = "Manual Verified Summary",
    deduction_rules: list[dict] | None = None,
    vat_regime: str = "Law 157/2025 General (14%)",
    vat_rate_pct: float = 14.0,
    vat_withholding_applies: int = 0,
    vat_withholding_regime: str = "None",
    original_advance: str = "20000",
    recovery_percentage: str = "15",
    initial_retention_pct: str = "5",
    final_retention_pct: str = "5",
    tolerance_increase: str = "25",
    tolerance_decrease: str = "25",
    prove_self_activation: bool = False,
    finance_user: str | None = None,
) -> dict:
    from construction.services.ipc_service import activate_commercial_profile

    currency = frappe.db.get_value("Company", company, "default_currency")
    frappe.set_user(drafter)
    try:
        profile = frappe.get_doc(
            {
                "doctype": "Contract Commercial Profile",
                "boq_header": header_name,
                "project": project,
                "contract_reference": contract_ref,
                "company": company,
                "customer": customer,
                "currency": currency,
                "contract_type": contract_type,
                "unit_count": 1,
                "deduction_mode": deduction_mode,
                "deduction_calculation_mode": deduction_calculation_mode,
                "prices_include_vat": 0,
                "vat_rate_pct": vat_rate_pct,
                "vat_regime": vat_regime,
                "vat_withholding_applies": vat_withholding_applies,
                "vat_withholding_regime": vat_withholding_regime,
                "tax_withholding_pct": 0,
                "negative_ipc_invoicing_enabled": 0,
                "rounding_precision": 2,
                "rounding_mode": "ROUND_HALF_UP",
                "rounding_tolerance": "0.01",
                "effective_from": nowdate(),
                "deduction_rules": deduction_rules or [],
            }
        ).insert(ignore_permissions=True)
        tol = frappe.get_doc(
            {
                "doctype": "Contract Quantity Tolerance Policy",
                "boq_header": header_name,
                "project": project,
                "commercial_profile": profile.name,
                "tolerance_reference_qty": "Original Tender Qty",
                "increase_tolerance_pct": tolerance_increase,
                "decrease_tolerance_pct": tolerance_decrease,
                "vo_attention_threshold": tolerance_increase,
                "rate_treatment_within_tolerance": "Contract Rate Unchanged",
                "rate_treatment_beyond_tolerance": "Require Approved Revised Rate / VO",
                "effective_date": nowdate(),
            }
        ).insert(ignore_permissions=True)
        profile.quantity_tolerance_policy = tol.name
        init_ret = frappe.get_doc(
            {
                "doctype": "Retention Policy",
                "boq_header": header_name,
                "project": project,
                "commercial_profile": profile.name,
                "retention_type": "Initial Retention",
                "percentage": initial_retention_pct,
                "calculation_base": "Manual Verified",
            }
        ).insert(ignore_permissions=True)
        final_ret = frappe.get_doc(
            {
                "doctype": "Retention Policy",
                "boq_header": header_name,
                "project": project,
                "commercial_profile": profile.name,
                "retention_type": "Final Retention",
                "percentage": final_retention_pct,
                "calculation_base": "Manual Verified",
            }
        ).insert(ignore_permissions=True)
        adv_pol = frappe.get_doc(
            {
                "doctype": "Advance Recovery Policy",
                "boq_header": header_name,
                "project": project,
                "commercial_profile": profile.name,
                "recovery_percentage": recovery_percentage,
                "calculation_base": "Manual Verified",
                "original_advance_amount": original_advance,
                "opening_recovered_amount": "0",
                "remaining_advance_balance": original_advance,
            }
        ).insert(ignore_permissions=True)
        profile.initial_retention_policy_reference = init_ret.name
        profile.final_retention_policy_reference = final_ret.name
        profile.advance_recovery_policy_reference = adv_pol.name
        profile.save(ignore_permissions=True)
    finally:
        frappe.set_user("Administrator")

    result = {
        "profile": profile.name,
        "boq_header": header_name,
        "project": project,
        "company": company,
        "contract_reference": contract_ref,
        "drafter": drafter,
        "activator": activator,
        "policies": {
            "tolerance": tol.name,
            "advance_recovery": adv_pol.name,
            "initial_retention": init_ret.name,
            "final_retention": final_ret.name,
        },
        "deduction_mode": deduction_mode,
        "deduction_calculation_mode": deduction_calculation_mode,
        "negative_ipc_invoicing_enabled": 0,
    }

    if prove_self_activation:
        frappe.set_user(drafter)
        try:
            activate_commercial_profile(profile.name, finance_review=True)
            result["self_activation_refusal"] = {
                "refused": False,
                "message": "UNEXPECTED: drafter activation succeeded",
            }
        except Exception as exc:
            result["self_activation_refusal"] = {
                "refused": True,
                "attempted_by": drafter,
                "actor_role": "profile drafter",
                **err_dict(exc),
            }
        finally:
            frappe.set_user("Administrator")
        log(
            f"SoD self-activation refusal (profile {profile.name}): "
            f"{result['self_activation_refusal']['message']}"
        )

    if deduction_calculation_mode != "Manual Verified Summary":
        # Assisted profiles stay Draft until the Finance-verified cutover and
        # two-period reference shadow exist; the caller records/verifies the
        # cutover, then activates the profile through the governed service.
        result["approval_state"] = profile.approval_state
        result["activation_deferred_until_cutover"] = True
        return {"profile_doc": profile, "summary": result, "needs_activation": True}

    frappe.set_user(activator)
    try:
        activated = activate_commercial_profile(profile.name, finance_review=True)
    finally:
        frappe.set_user("Administrator")
    activated.reload()
    result["approval_state"] = activated.approval_state
    result["activated_by"] = activated.activated_by
    result["activated_on"] = str(activated.activated_on or "")
    if activated.approval_state != "Active":
        frappe.throw(f"Profile {activated.name} did not activate")
    return {"profile_doc": activated, "summary": result}


def generate_shadow_entry(
    profile,
    *,
    period_start: str,
    period_end: str,
    sequence_no: int,
    cum_work: str,
    period_work: str,
    prior_work: str,
    prior_taxable: str,
    manual_inputs: dict,
    prior_rule_cum: dict,
    openings: dict,
    contract_value: str,
) -> dict:
    from construction.services import ipc_deductions
    from construction.services.ipc_engine import FINANCIAL_COMPONENT_SPECS, SYSTEM_COMPUTED_SUMMARY_COMPONENTS
    from construction.services.ipc_service import _rule_schedule_payload

    rules = _rule_schedule_payload(profile)
    prior = dict(openings)
    prior.update(prior_rule_cum or {})
    result = ipc_deductions.evaluate_deduction_schedule(
        rules=rules,
        period_start=period_start,
        period_end=period_end,
        sequence_no=sequence_no,
        contract_value=contract_value,
        cum_work_total=cum_work,
        period_work_total=period_work,
        prior_cum_work_total=prior_work,
        prior_rule_cum=prior,
        opening_rule_cum=openings,
        prior_taxable_base=prior_taxable,
        prices_include_vat=bool(int(profile.get("prices_include_vat") or 0)),
        vat_rate_pct=profile.get("vat_rate_pct"),
        vat_withholding_regime=profile.get("vat_withholding_regime") or "None",
        tax_withholding_pct=profile.get("tax_withholding_pct"),
        manual_inputs=manual_inputs,
        precision=2,
    )
    component_period = {comp: str(amount) for comp, amount in result["component_period_approved"].items()}
    for comp, _direction in FINANCIAL_COMPONENT_SPECS:
        if comp in SYSTEM_COMPUTED_SUMMARY_COMPONENTS or comp == "Approved Net Payable":
            continue
        component_period.setdefault(comp, "0")
    return {
        "certificate": "",
        "commercial_profile": profile.name,
        "contract_reference": profile.get("contract_reference") or "",
        "boq_header": profile.get("boq_header") or "",
        "schedule_hash": ipc_deductions.compute_rule_schedule_sha256_v2(rules),
        "period_start": period_start,
        "period_end": period_end,
        "sequence_no": sequence_no,
        "contract_value": str(contract_value),
        "prices_include_vat": 1 if int(profile.get("prices_include_vat") or 0) else 0,
        "vat_rate_pct": str(profile.get("vat_rate_pct") or ""),
        "vat_withholding_regime": profile.get("vat_withholding_regime") or "None",
        "tax_withholding_pct": str(profile.get("tax_withholding_pct") or ""),
        "cum_work_total": str(cum_work),
        "period_work_total": str(period_work),
        "prior_cum_work_total": str(prior_work),
        "prior_taxable_base": str(prior_taxable),
        "prior_rule_cum": {k: str(v) for k, v in prior.items()},
        "manual_inputs": manual_inputs,
        "component_period": component_period,
        "net_payable": str(result["approved_net_payable"]),
        "taxable_base_period": str(result["taxable_base_period"]),
    }


def entry_rule_cum(profile, entry: dict) -> dict:
    from construction.services import ipc_deductions
    from construction.services.ipc_service import _rule_schedule_payload

    rules = _rule_schedule_payload(profile)
    openings = {str(k): str(v) for k, v in (entry.get("prior_rule_cum") or {}).items()}
    result = ipc_deductions.evaluate_deduction_schedule(
        rules=rules,
        period_start=entry["period_start"],
        period_end=entry["period_end"],
        sequence_no=entry["sequence_no"],
        contract_value=entry["contract_value"],
        cum_work_total=entry["cum_work_total"],
        period_work_total=entry["period_work_total"],
        prior_cum_work_total=entry["prior_cum_work_total"],
        prior_rule_cum=openings,
        opening_rule_cum=openings,
        prior_taxable_base=entry["prior_taxable_base"],
        prices_include_vat=bool(entry["prices_include_vat"]),
        vat_rate_pct=entry["vat_rate_pct"],
        vat_withholding_regime=entry["vat_withholding_regime"],
        tax_withholding_pct=entry["tax_withholding_pct"] or None,
        manual_inputs=entry["manual_inputs"],
        precision=2,
    )
    return {line["rule_code"]: str(line["approved_cum_amount"]) for line in result["lines"]}


def run_sod_self_accept_proof(boq_header: str, project: str, boq_item: str, qs_user: str) -> dict:
    """Submit a throwaway Progress Measurement as the QS user then attempt self-accept."""
    from construction.services.progress_measurement import (
        accept_progress_measurement,
        submit_progress_measurement,
    )

    proof = {"attempted": True}
    try:
        frappe.set_user(qs_user)
        pm = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": project,
                "boq_header": boq_header,
                "measurement_type": "Regular Period",
                "measurement_date": nowdate(),
                "period_cutoff_date": nowdate(),
                "lines": [
                    {
                        "boq_item": boq_item,
                        "entry_mode": "Incremental",
                        "entered_value": 1,
                        "percent_retention": "0",
                        "location_ref": "SOD-PROOF",
                    }
                ],
            }
        ).insert(ignore_permissions=True)
        submit_progress_measurement(pm.name)
        proof["submitted_document"] = pm.name
        try:
            accept_progress_measurement(pm.name)
            proof["refused"] = False
            proof["message"] = "UNEXPECTED: self-accept succeeded"
        except Exception as exc:
            proof["refused"] = True
            proof["attempted_by"] = qs_user
            proof["action"] = "accept own submitted Progress Measurement"
            proof.update(err_dict(exc))
    finally:
        frappe.set_user("Administrator")
        frappe.db.rollback()
    return proof


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed deterministic Owner IPC PR #23 verification data.")
    parser.add_argument("--site", required=True, help="Target Frappe site (disposable/fresh)")
    parser.add_argument(
        "--bench",
        default=".",
        help="Bench directory containing sites/ (default: current directory)",
    )
    parser.add_argument("--manifest", default=None, help="Path to write sanitized seed manifest JSON")
    parser.add_argument("--log", default=None, help="Path to write full run log")
    args = parser.parse_args()

    global _log_path
    if args.log:
        _log_path = Path(args.log).resolve()

    password = os.environ.get("OWNER_IPC_SEED_PASSWORD")
    if not password:
        raise SystemExit("OWNER_IPC_SEED_PASSWORD environment variable is required; it is never logged.")
    if len(password) < 8:
        raise SystemExit("OWNER_IPC_SEED_PASSWORD must be at least 8 characters.")

    bench = Path(args.bench).resolve()
    sites_path = bench / "sites"
    if not sites_path.exists():
        raise SystemExit(f"Bench sites directory not found: {sites_path}")

    os.chdir(sites_path)
    frappe.init(site=args.site, sites_path=str(sites_path))
    frappe.connect()
    frappe.set_user("Administrator")
    frappe.flags.ignore_permissions = True

    manifest: dict = {
        "site": args.site,
        "bench": str(bench),
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "seed_script": "scripts/seed_owner_ipc_verification.py",
        "password_source": "OWNER_IPC_SEED_PASSWORD env var (value never logged or stored here)",
        "passwords_logged": False,
    }

    try:
        log(f"Starting deterministic seed on site {frappe.local.site}")

        # ------------------------------------------------------------------
        # 1. Disabled-flag negative check FIRST (enable_ipc_certification = 0)
        # ------------------------------------------------------------------
        set_flags({field: 0 for field in REQUIRED_FLAGS})
        flags_before_negative = get_flags()
        tracked_doctypes = (
            "IPC Calculation",
            "IPC Contract Certificate",
            "IPC Adjustment",
            "Contract Commercial Profile",
            "Progress Measurement",
        )
        counts_before = {dt: frappe.db.count(dt) for dt in tracked_doctypes}

        from construction.services.ipc_service import (
            activate_commercial_profile,
            attempt_assisted_deduction_activation,
            prepare_ipc_calculation,
            record_deduction_cutover,
            verify_deduction_cutover,
        )

        negative = {
            "flags": flags_before_negative,
            "counts_before": counts_before,
            "attempts": {},
        }
        for label, fn in (
            (
                "activate_commercial_profile",
                lambda: activate_commercial_profile("NEGATIVE-CHECK-PROFILE", finance_review=True),
            ),
            (
                "attempt_assisted_deduction_activation",
                lambda: attempt_assisted_deduction_activation("NEGATIVE-CHECK-PROFILE"),
            ),
            (
                "record_deduction_cutover",
                lambda: record_deduction_cutover(
                    "NEGATIVE-CHECK-PROFILE",
                    cutover_reference="NEG-CHECK",
                    cutover_date=nowdate(),
                    source_mode="Manual",
                    openings=[],
                ),
            ),
            (
                "verify_deduction_cutover",
                lambda: verify_deduction_cutover("NEGATIVE-CHECK-CUTOVER"),
            ),
            (
                "prepare_ipc_calculation",
                lambda: prepare_ipc_calculation("NEGATIVE-CHECK-BOQ", "2026-01-01", "2026-01-31"),
            ),
        ):
            try:
                fn()
                negative["attempts"][label] = {
                    "refused": False,
                    "message": "UNEXPECTED: call succeeded with enable_ipc_certification=0",
                }
            except Exception as exc:
                negative["attempts"][label] = {"refused": True, **err_dict(exc)}
            log(
                f"Disabled-flag negative check {label}: "
                f"refused={negative['attempts'][label]['refused']} "
                f"message={negative['attempts'][label]['message']}"
            )

        counts_after = {dt: frappe.db.count(dt) for dt in tracked_doctypes}
        negative["counts_after"] = counts_after
        negative["created_nothing"] = counts_after == counts_before
        if not negative["created_nothing"]:
            frappe.throw(f"Disabled-flag negative check created records: {counts_before} -> {counts_after}")
        for label, attempt in negative["attempts"].items():
            if not attempt.get("refused"):
                frappe.throw(f"Disabled-flag negative check failed to refuse {label}")
        manifest["negative_flag_check"] = negative
        log(f"Disabled-flag negative check created nothing: {counts_after}")

        # ------------------------------------------------------------------
        # 2. Enable flags per Guide A.2
        # ------------------------------------------------------------------
        flags_before = get_flags()
        set_flags(REQUIRED_FLAGS)
        flags_after = get_flags()
        manifest["flags"] = {"before": flags_before, "after": flags_after}
        log(f"Construction Settings flags before: {json.dumps(flags_before, sort_keys=True)}")
        log(f"Construction Settings flags after: {json.dumps(flags_after, sort_keys=True)}")
        for field, expected in REQUIRED_FLAGS.items():
            if int(flags_after.get(field) or 0) != int(expected):
                frappe.throw(f"Flag {field} expected {expected}, got {flags_after.get(field)}")

        # ------------------------------------------------------------------
        # 3. Companies, accounts, VAT templates, billing item
        # ------------------------------------------------------------------
        e2e_company = ensure_company(E2E_COMPANY, E2E_ABBR, "EGP", "Egypt")
        test_company = ensure_company(TEST_COMPANY, TEST_ABBR, "INR", "India")
        log(f"Companies ensured: {e2e_company}, {test_company}")

        for uom in ("Cubic Meter", "Meter", "Square Meter", "Nos"):
            ensure_uom(uom)

        e2e_accounts = ensure_company_accounts(e2e_company)
        test_accounts = ensure_company_accounts(test_company)
        vat_templates = ensure_tax_templates(e2e_company, e2e_accounts)
        summary_item = ensure_summary_item()
        log(f"Summary billing item: {summary_item}")

        e2e_customer = ensure_customer(E2E_CUSTOMER, "EGP")
        hf_customer = ensure_customer(HF_CUSTOMER, "EGP")
        test_customer = ensure_customer(TEST_CUSTOMER, "INR")
        manifest["companies"] = {
            "e2e": {
                "name": e2e_company,
                "abbr": E2E_ABBR,
                "default_currency": "EGP",
                "country": "Egypt",
                "cost_center": company_cost_center(e2e_company),
                "accounts": e2e_accounts,
            },
            "test_fixture": {
                "name": test_company,
                "abbr": TEST_ABBR,
                "default_currency": "INR",
                "country": "India",
                "cost_center": company_cost_center(test_company),
                "accounts": test_accounts,
            },
        }
        manifest["customers"] = {
            "e2e": e2e_customer,
            "held_fund": hf_customer,
            "test_fixture": test_customer,
        }
        manifest["vat_templates"] = vat_templates
        manifest["summary_billing_item"] = summary_item

        # ------------------------------------------------------------------
        # 4. Users and scope (before profiles so SoD drafter/activator exist)
        # ------------------------------------------------------------------
        users_manifest = {}
        for key, spec in SEED_USERS.items():
            users_manifest[key] = ensure_user(spec, password)
        for key, spec in FIXTURE_USERS.items():
            users_manifest[key] = ensure_user(spec, password)
        manifest["users"] = users_manifest
        log(f"Users ensured (passwords not logged): {sorted(u['username'] for u in users_manifest.values())}")

        # ------------------------------------------------------------------
        # 5. Projects + E2E BOQ pair + roster + profiles
        # ------------------------------------------------------------------
        e2e_project = ensure_project(E2E_PROJECT, e2e_company, e2e_customer, "Manual")
        hf_project = ensure_project(HF_PROJECT, e2e_company, hf_customer, "Manual")
        test_project = ensure_project(TEST_PROJECT, test_company, None, "Manual")

        for key, spec in SEED_USERS.items():
            ensure_scope_context(spec["email"], e2e_company, e2e_project)
        for key, spec in FIXTURE_USERS.items():
            ensure_scope_context(spec["email"], test_company, test_project)

        # E2E BOQ pair
        e2e_sa = create_locked_boq(
            E2E_BOQ_SA,
            "Owner IPC E2E Contract SA",
            e2e_project,
            E2E_CONTRACT_REF,
            [
                {
                    "title": "Item 1 - Staged Aggregate Concrete (140 m3 / 2 stages)",
                    "qty": 140,
                    "unit": "Cubic Meter",
                    "rate": 1000,
                    "stages": [
                        {"code": "STG-1", "name": "Stage 1 - 70 m3", "qty": 70},
                        {"code": "STG-2", "name": "Stage 2 - 70 m3", "qty": 70},
                    ],
                },
                {
                    "title": "Item 2 - Direct Aggregate Linear (100 m)",
                    "qty": 100,
                    "unit": "Meter",
                    "rate": 500,
                },
                {
                    "title": "Item 3 - Staged FD-21 Villas (5 units x 140 m3)",
                    "qty": 700,
                    "unit": "Cubic Meter",
                    "rate": 1000,
                    "stages": [
                        {"code": "STG-1", "name": "Villas Stage 1 - 350 m3", "qty": 350},
                        {"code": "STG-2", "name": "Villas Stage 2 - 350 m3", "qty": 350},
                    ],
                },
                {
                    "title": "Item 4 - Direct FD-21 Villas (5 units x 20 m)",
                    "qty": 100,
                    "unit": "Meter",
                    "rate": 500,
                },
            ],
            roster_enabled=1,
            expected_units=5,
        )
        e2e_ta = create_locked_boq(
            E2E_BOQ_TA,
            "Owner IPC E2E Contract TA",
            e2e_project,
            E2E_CONTRACT_REF,
            [
                {
                    "title": "TA Item 1 - Additional Finishes (100 m2)",
                    "qty": 100,
                    "unit": "Square Meter",
                    "rate": 1000,
                }
            ],
        )
        manifest["projects"] = {
            "e2e": {
                "name": e2e_project,
                "company": e2e_company,
                "customer": e2e_customer,
                "percent_complete_method": frappe.db.get_value(
                    "Project", e2e_project, "percent_complete_method"
                ),
            },
            "held_fund": {
                "name": hf_project,
                "company": e2e_company,
                "customer": hf_customer,
                "percent_complete_method": frappe.db.get_value(
                    "Project", hf_project, "percent_complete_method"
                ),
            },
            "test_fixture": {
                "name": test_project,
                "company": test_company,
                "customer": None,
                "profile_customer": test_customer,
                "percent_complete_method": frappe.db.get_value(
                    "Project", test_project, "percent_complete_method"
                ),
            },
        }
        manifest["boq_headers"] = {"e2e_sa": e2e_sa, "e2e_ta": e2e_ta}

        # FD-21 roster SA-001..SA-005 on BOQ-E2E-SA (shared project roster)
        from construction.api import project_location_api as location_api

        preview = location_api.preview_generate_locations(
            project=e2e_project,
            boq_header=E2E_BOQ_SA,
            prefix="SA",
            start_number=1,
            end_number=5,
            code_padding=3,
        )
        if preview.get("counts", {}).get("conflicts"):
            frappe.throw(f"Roster preview conflicts: {preview.get('conflicts')}")
        roster_result = location_api.commit_generate_locations(preview["preview_token"])
        location_rows = frappe.get_all(
            "Project Location",
            filters={"project": e2e_project, "boq_header": E2E_BOQ_SA},
            fields=["name", "location_code", "title_en", "title_ar", "status"],
            order_by="location_code asc",
            limit_page_length=0,
            ignore_permissions=True,
        )
        manifest["project_locations"] = {
            "project": e2e_project,
            "boq_header": E2E_BOQ_SA,
            "created": roster_result,
            "rows": location_rows,
        }
        log(
            f"FD-21 roster created: {len(location_rows)} units ({[r['location_code'] for r in location_rows]})"
        )

        # Site A User Permissions on SA-001..SA-002
        site_a_email = SEED_USERS["site_a"]["email"]
        location_by_code = {row["location_code"]: row["name"] for row in location_rows}
        site_a_permissions = []
        for code in SEED_USERS["site_a"]["location_codes"]:
            ploc_name = location_by_code.get(code)
            if not ploc_name:
                frappe.throw(f"Missing Project Location {code} for Site A permission")
            existing_perm = frappe.db.get_value(
                "User Permission",
                {"user": site_a_email, "allow": "Project Location", "for_value": ploc_name},
                "name",
            )
            if existing_perm:
                site_a_permissions.append(existing_perm)
                continue
            perm = frappe.get_doc(
                {
                    "doctype": "User Permission",
                    "user": site_a_email,
                    "allow": "Project Location",
                    "for_value": ploc_name,
                }
            ).insert(ignore_permissions=True)
            site_a_permissions.append(perm.name)
        clear_scope_cache(site_a_email)
        users_manifest["site_a"]["project_location_permissions"] = [
            {"for_value": location_by_code[code], "location_code": code}
            for code in SEED_USERS["site_a"]["location_codes"]
        ]

        # Approved IPC Financial Account Profiles (ZZ EGP company & _Test fixture)
        zz_account_mappings = {
            "VAT Added": e2e_accounts["Output VAT Payable"],
            "VAT Withheld": e2e_accounts["VAT Direct Remittance Receivable"],
            "Tax Withholding": e2e_accounts["WHT Receivable"],
            "Advance Recovery": e2e_accounts["Advance Recovery Asset"],
            "Initial Retention": e2e_accounts["Initial Retention Asset"],
            "Final Retention": e2e_accounts["Final Retention Asset"],
            "Insurance / Social Insurance": e2e_accounts["Social Insurance Receivable"],
            "Penalty / Liquidated Damages": e2e_accounts["Penalty / Liquidated Damages Expense"],
            "Other Deductions / Additions": e2e_accounts["Other Deductions Expense"],
            "Commercial Adjustment": e2e_accounts["Other Deductions Expense"],
        }
        # Keep the _Test Company mapping minimal: Slice 3C live fixtures append their own
        # missing component mappings (including the offset contra account chosen by the
        # fixture) to an existing Approved profile inside each test transaction.
        test_account_mappings = {
            "Initial Retention": test_accounts["Initial Retention Asset"],
        }
        zz_account_profile = ensure_approved_account_profile(
            e2e_company,
            SEED_USERS["finance"]["email"],
            zz_account_mappings,
            "Owner IPC PR23 verification seed mapping (Finance approved).",
        )
        test_account_profile = ensure_approved_account_profile(
            test_company,
            FIXTURE_USERS["fixture_finance"]["email"],
            test_account_mappings,
            "Owner IPC PR23 verification fixture mapping (Finance approved).",
        )
        manifest["ipc_financial_account_profiles"] = {
            "e2e": zz_account_profile,
            "test_fixture": test_account_profile,
        }

        # E2E active Manual profiles (SA + TA share contract_reference)
        e2e_sa_profile = create_policies_and_profile(
            E2E_BOQ_SA,
            e2e_project,
            e2e_company,
            e2e_customer,
            E2E_CONTRACT_REF,
            drafter=SEED_USERS["commercial_preparer"]["email"],
            activator=SEED_USERS["commercial_approver"]["email"],
            vat_regime="Law 157/2025 General (14%)",
            vat_rate_pct=14.0,
            vat_withholding_applies=0,
            vat_withholding_regime="None",
            original_advance="20000",
            prove_self_activation=True,
        )
        e2e_ta_profile = create_policies_and_profile(
            E2E_BOQ_TA,
            e2e_project,
            e2e_company,
            e2e_customer,
            E2E_CONTRACT_REF,
            drafter=SEED_USERS["commercial_preparer"]["email"],
            activator=SEED_USERS["commercial_approver"]["email"],
            vat_regime="Law 157/2025 General (14%)",
            vat_rate_pct=14.0,
            vat_withholding_applies=0,
            vat_withholding_regime="None",
            original_advance="0",
            prove_self_activation=False,
        )
        manifest["profiles"] = {
            "e2e_sa": e2e_sa_profile["summary"],
            "e2e_ta": e2e_ta_profile["summary"],
        }
        log(
            f"E2E profiles active: {e2e_sa_profile['summary']['profile']} / {e2e_ta_profile['summary']['profile']}"
        )

        # ------------------------------------------------------------------
        # 6. Held-Fund / Slice 3B Policy Assisted cutover fixture (ZZ company)
        # ------------------------------------------------------------------
        ensure_deduction_type()
        hf_contract_value = "1000000"
        hf_boq = create_locked_boq(
            HF_BOQ,
            "Held Fund Cutover Fixture BOQ",
            hf_project,
            HF_CONTRACT_REF,
            [
                {
                    "title": "HF-1 Cutover Fixture Works (1000 m3)",
                    "qty": 1000,
                    "unit": "Cubic Meter",
                    "rate": 1000,
                }
            ],
        )
        hf_rule = {
            "rule_code": "40",
            "sequence": 40,
            "deduction_type": "INIT-RET",
            "summary_bucket": "Initial Retention",
            "calculation_method": "Cumulative-to-Date Delta",
            "trigger_cadence": "Every IPC (Automated)",
            "formula_mode": "Percentage of Base",
            "base_reference": "Cumulative Certified Work (Total)",
            "rate_pct": "5",
            "opening_cum_amount": "0",
            "effective_from": "",
            "effective_to": "",
            "affects_taxable_base": 0,
            "override_policy": "Policy Assisted",
            "currency": "EGP",
            "cap_amount_specified": 0,
            "cap_pct_of_contract_specified": 0,
            "principal_limit_specified": 0,
        }
        hf_profile_result = create_policies_and_profile(
            HF_BOQ,
            hf_project,
            e2e_company,
            hf_customer,
            HF_CONTRACT_REF,
            drafter=SEED_USERS["commercial_preparer"]["email"],
            activator=SEED_USERS["commercial_approver"]["email"],
            contract_type="Private Fixed BOQ",
            deduction_mode="none",
            deduction_calculation_mode="Policy Assisted",
            deduction_rules=[hf_rule],
            vat_regime="Law 157/2025 General (14%)",
            vat_rate_pct=14.0,
            vat_withholding_applies=0,
            vat_withholding_regime="None",
            original_advance="0",
            initial_retention_pct="5",
            final_retention_pct="0",
            prove_self_activation=True,
        )
        hf_profile_doc = hf_profile_result["profile_doc"]
        frappe.set_user("Administrator")
        hf_profile_doc.reload()

        # Record cutover (Commercial preparer), Finance verify with frozen shadow,
        # then activate the Draft profile through the governed activation service
        # (which also runs the assisted parity activation).
        hf_openings = [
            {
                "rule_code": "40",
                "deduction_type": "INIT-RET",
                "summary_bucket": "Initial Retention",
                "opening_cum_amount": "0",
                "source": "Manual",
                "note": "Zero opening for synthetic fresh-site cutover fixture.",
            }
        ]
        frappe.set_user(SEED_USERS["commercial_preparer"]["email"])
        try:
            cut = record_deduction_cutover(
                hf_profile_doc.name,
                cutover_reference="CUT-HF-E2E-001",
                cutover_date=HF_CUTOVER_DATE,
                source_mode="Manual",
                openings=hf_openings,
                legacy_total="0",
            )
        finally:
            frappe.set_user("Administrator")
        cut.reload()

        # Build two-period Finance reference shadow directly from the schedule engine.
        opening_map = {"40": "0"}
        first = generate_shadow_entry(
            hf_profile_doc,
            period_start=HF_SHADOW_PERIODS[0][0],
            period_end=HF_SHADOW_PERIODS[0][1],
            sequence_no=HF_SHADOW_PERIODS[0][2],
            cum_work="100000",
            period_work="100000",
            prior_work="0",
            prior_taxable="0",
            manual_inputs={},
            prior_rule_cum=opening_map,
            openings=opening_map,
            contract_value=hf_contract_value,
        )
        first_rule_cum = entry_rule_cum(hf_profile_doc, first)
        from decimal import Decimal as _Decimal

        first_taxable_cum = str(
            _Decimal(str(first["prior_taxable_base"])) + _Decimal(str(first["taxable_base_period"]))
        )
        second = generate_shadow_entry(
            hf_profile_doc,
            period_start=HF_SHADOW_PERIODS[1][0],
            period_end=HF_SHADOW_PERIODS[1][1],
            sequence_no=HF_SHADOW_PERIODS[1][2],
            cum_work="200000",
            period_work="100000",
            prior_work="100000",
            prior_taxable=first_taxable_cum,
            manual_inputs={},
            prior_rule_cum=first_rule_cum,
            openings=opening_map,
            contract_value=hf_contract_value,
        )
        shadow = [first, second]

        frappe.set_user(SEED_USERS["finance"]["email"])
        try:
            cut = verify_deduction_cutover(cut.name, reference_shadow=shadow)
        finally:
            frappe.set_user("Administrator")
        cut.reload()
        if cut.status != "Finance Verified":
            frappe.throw(f"Cutover did not reach Finance Verified: {cut.status}")

        frappe.set_user(SEED_USERS["commercial_approver"]["email"])
        try:
            activated_hf = activate_commercial_profile(hf_profile_doc.name, finance_review=True)
        finally:
            frappe.set_user("Administrator")
        activated_hf.reload()
        hf_profile_doc = activated_hf
        cut.reload()
        activation = {
            "activated": bool(
                hf_profile_doc.deduction_parity_status == "Passed"
                and cut.status == "Applied"
                and hf_profile_doc.deduction_activation_cutover == cut.name
            ),
            "profile": hf_profile_doc.name,
            "cutover": cut.name,
            "cutover_status": cut.status,
            "parity_status": hf_profile_doc.deduction_parity_status,
            "parity_hash": hf_profile_doc.deduction_parity_hash,
            "checked": 2,
        }

        from construction.services.ipc_service import (
            _is_assisted_deductions,
            _rule_schedule_payload,
        )

        if not activation.get("activated"):
            frappe.throw(f"Assisted cutover activation failed: {activation}")
        if not _is_assisted_deductions(hf_profile_doc):
            frappe.throw("Seed cutover fixture is not recognised as an activated assisted profile")
        if hf_profile_doc.deduction_parity_status != "Passed":
            frappe.throw(f"Parity not Passed: {hf_profile_doc.deduction_parity_status}")
        manifest["held_fund_seed"] = {
            "profile": hf_profile_doc.name,
            "cutover": cut.name,
            "boq_header": HF_BOQ,
            "project": hf_project,
            "rule_codes": [r["rule_code"] for r in _rule_schedule_payload(hf_profile_doc)],
            "cutover_date": HF_CUTOVER_DATE,
            "cutover_status": cut.status,
            "parity_status": hf_profile_doc.deduction_parity_status,
            "parity_detail": hf_profile_doc.deduction_parity_detail,
            "deduction_calculation_mode": hf_profile_doc.deduction_calculation_mode,
            "deduction_activation_cutover": hf_profile_doc.deduction_activation_cutover,
            "activation_result": activation,
            "reference_shadow_hash": cut.reference_shadow_hash,
            "openings": hf_openings,
            "boq": hf_boq,
            "sod_self_activation_refusal": hf_profile_result["summary"].get("self_activation_refusal"),
        }
        log(
            f"Held-Fund cutover fixture applied: profile={hf_profile_doc.name} "
            f"cutover={cut.name} parity={hf_profile_doc.deduction_parity_status}"
        )

        # ------------------------------------------------------------------
        # 7. _Test Company fixture profile for FD-21 / Slice 3C Stage-2 live tests
        # ------------------------------------------------------------------
        test_boq = create_locked_boq(
            TEST_BOQ,
            "Verify23 Stage2 Fixture BOQ",
            test_project,
            "CTR-VERIFY23-STAGE2",
            [
                {
                    "title": "Stage2 Fixture Works (100 Nos)",
                    "qty": 100,
                    "unit": "Nos",
                    "rate": 100,
                }
            ],
        )
        test_profile = create_policies_and_profile(
            TEST_BOQ,
            test_project,
            test_company,
            test_customer,
            "CTR-VERIFY23-STAGE2",
            drafter=FIXTURE_USERS["fixture_preparer"]["email"],
            activator=FIXTURE_USERS["fixture_approver"]["email"],
            vat_regime="Exempt / Other",
            vat_rate_pct=0,
            vat_withholding_applies=0,
            vat_withholding_regime="None",
            original_advance="0",
            initial_retention_pct="5",
            final_retention_pct="0",
            prove_self_activation=False,
        )
        manifest["test_fixture_boq_and_profile"] = {
            "boq": test_boq,
            "profile": test_profile["summary"],
        }
        log(f"Test fixture profile active: {test_profile['summary']['profile']}")

        # Ensure seed scope contexts and user permission manifests are visible.
        all_user_specs = {**SEED_USERS, **FIXTURE_USERS}
        manifest["users"] = {
            key: {
                **value,
                "scope": {
                    "company": e2e_company if all_user_specs[key]["scope"] == "e2e_project" else test_company,
                    "project": e2e_project if all_user_specs[key]["scope"] == "e2e_project" else test_project,
                    "kind": all_user_specs[key]["scope"],
                },
            }
            for key, value in users_manifest.items()
        }

        # Check native read permissions for pilot roles on the seeded BOQ pair.
        permission_probe = {}
        for key in SEED_USERS:
            email = SEED_USERS[key]["email"]
            permission_probe[key] = {}
            for header in (E2E_BOQ_SA, E2E_BOQ_TA):
                permission_probe[key][header] = bool(
                    frappe.has_permission("BOQ Header", "read", doc=header, user=email)
                )
        manifest["pilot_role_read_permission_probe"] = permission_probe
        log(f"Pilot role read permission probe: {json.dumps(permission_probe, sort_keys=True)}")

        # Commit the complete seed before the rollback-isolated self-accept proof.
        frappe.set_user("Administrator")
        frappe.db.commit()

        # ------------------------------------------------------------------
        # 8. Live SoD self-accept proof (throwaway PM rolled back)
        # ------------------------------------------------------------------
        item2 = next(item for item in e2e_sa["items"] if item["title"].startswith("Item 2 "))
        self_accept = run_sod_self_accept_proof(
            E2E_BOQ_SA,
            e2e_project,
            item2["name"],
            SEED_USERS["qs"]["email"],
        )
        manifest["sod_proofs"] = {
            "same_user_profile_activation": e2e_sa_profile["summary"].get("self_activation_refusal"),
            "self_accept": self_accept,
        }
        log(
            f"SoD self-accept refusal: refused={self_accept.get('refused')} "
            f"message={self_accept.get('message')}"
        )

        # Post-seed assertions summary
        frappe.set_user("Administrator")
        manifest["post_seed_counts"] = {dt: frappe.db.count(dt) for dt in tracked_doctypes}
        manifest["installed_apps"] = frappe.get_installed_apps()
        manifest["site_config_public"] = {
            "allow_tests": bool(frappe.conf.get("allow_tests")),
            "developer_mode": bool(frappe.conf.get("developer_mode")),
            "installed_apps": frappe.get_installed_apps(),
        }

        if args.manifest:
            manifest_path = Path(args.manifest).resolve()
            manifest_path.parent.mkdir(parents=True, exist_ok=True)
            manifest_path.write_text(
                json.dumps(manifest, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8"
            )
            log(f"Sanitized manifest written: {manifest_path}")
        log("Seed completed successfully.")
        flush_log()
        return 0
    except Exception as exc:
        frappe.db.rollback()
        log(f"SEED FAILED: {type(exc).__name__}: {exc}")
        import traceback

        tb = traceback.format_exc()
        log(tb)
        flush_log()
        raise


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        try:
            frappe.destroy()
        except Exception:
            pass
