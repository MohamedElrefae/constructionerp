"""Backfill the explicit cap/limit presence flags for legacy non-zero values.

A blank Currency/Percent column persists as numeric 0, so it cannot distinguish "no cap"
from "zero cap".  Existing non-zero caps and principal limits are unambiguous and get their
companion ``*_specified`` flag set so Desk shows them checked.  Ambiguous legacy zeros are
deliberately left untouched: they must not be reinterpreted as newly explicit zero caps.
"""

import frappe

RULE_TABLES = ("Contract Deduction Rule", "Contract Deduction Template Rule")
OPTIONAL_FIELDS = (
    ("cap_amount", "cap_amount_specified"),
    ("cap_pct_of_contract", "cap_pct_of_contract_specified"),
    ("principal_limit", "principal_limit_specified"),
)


BACKFILL_SQL = {
    ("Contract Deduction Rule", "cap_amount"): """
        UPDATE `tabContract Deduction Rule`
        SET `cap_amount_specified` = 1
        WHERE COALESCE(`cap_amount`, 0) <> 0
          AND COALESCE(`cap_amount_specified`, 0) = 0
    """,
    ("Contract Deduction Rule", "cap_pct_of_contract"): """
        UPDATE `tabContract Deduction Rule`
        SET `cap_pct_of_contract_specified` = 1
        WHERE COALESCE(`cap_pct_of_contract`, 0) <> 0
          AND COALESCE(`cap_pct_of_contract_specified`, 0) = 0
    """,
    ("Contract Deduction Rule", "principal_limit"): """
        UPDATE `tabContract Deduction Rule`
        SET `principal_limit_specified` = 1
        WHERE COALESCE(`principal_limit`, 0) <> 0
          AND COALESCE(`principal_limit_specified`, 0) = 0
    """,
    ("Contract Deduction Template Rule", "cap_amount"): """
        UPDATE `tabContract Deduction Template Rule`
        SET `cap_amount_specified` = 1
        WHERE COALESCE(`cap_amount`, 0) <> 0
          AND COALESCE(`cap_amount_specified`, 0) = 0
    """,
    ("Contract Deduction Template Rule", "cap_pct_of_contract"): """
        UPDATE `tabContract Deduction Template Rule`
        SET `cap_pct_of_contract_specified` = 1
        WHERE COALESCE(`cap_pct_of_contract`, 0) <> 0
          AND COALESCE(`cap_pct_of_contract_specified`, 0) = 0
    """,
    ("Contract Deduction Template Rule", "principal_limit"): """
        UPDATE `tabContract Deduction Template Rule`
        SET `principal_limit_specified` = 1
        WHERE COALESCE(`principal_limit`, 0) <> 0
          AND COALESCE(`principal_limit_specified`, 0) = 0
    """,
}


def _backfill(doctype: str) -> None:
    if not frappe.db.table_exists(doctype):
        return
    for field, flag_field in OPTIONAL_FIELDS:
        if not frappe.db.has_column(doctype, field) or not frappe.db.has_column(doctype, flag_field):
            continue
        frappe.db.sql(BACKFILL_SQL[(doctype, field)])


def execute():
    for doctype in RULE_TABLES:
        _backfill(doctype)
