"""Offline regression for the v9_19 deduction cap/limit presence backfill patch.

The patch must issue static SQL only, preserve the schema-column guards and update all
six table/field combinations with the exact non-zero/non-flag condition.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_patch(frappe_mod):
    sys.modules["frappe"] = frappe_mod
    spec = importlib.util.spec_from_file_location(
        "construction.patches.v9_19.backfill_deduction_cap_presence",
        ROOT / "construction/patches/v9_19/backfill_deduction_cap_presence.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_backfill_executes_static_sql_for_every_present_column_and_skips_missing():
    executed = []
    frappe_mod = types.ModuleType("frappe")
    frappe_mod.db = types.SimpleNamespace(
        table_exists=lambda doctype: doctype == "Contract Deduction Rule",
        has_column=lambda doctype, column: column != "principal_limit_specified",
        sql=lambda query: executed.append(query),
    )
    patch = _load_patch(frappe_mod)
    try:
        patch.execute()
    finally:
        sys.modules.pop("frappe", None)

    assert len(executed) == 2
    assert "tabContract Deduction Rule" in executed[0]
    assert "cap_amount_specified" in executed[0]
    assert "cap_pct_of_contract_specified" in executed[1]
    assert all("{" not in query and "}" not in query for query in executed)
    assert all("WHERE COALESCE(" in query and ") <> 0" in query for query in executed)


def test_backfill_static_sql_covers_both_rule_tables():
    executed = []
    frappe_mod = types.ModuleType("frappe")
    frappe_mod.db = types.SimpleNamespace(
        table_exists=lambda doctype: True,
        has_column=lambda doctype, column: True,
        sql=lambda query: executed.append(query),
    )
    patch = _load_patch(frappe_mod)
    try:
        assert set(patch.BACKFILL_SQL) == {
            (table, field)
            for table in ("Contract Deduction Rule", "Contract Deduction Template Rule")
            for field in ("cap_amount", "cap_pct_of_contract", "principal_limit")
        }
        assert not any("{" in query or "}" in query for query in patch.BACKFILL_SQL.values())
        patch.execute()
        assert len(executed) == 6
        assert sum("tabContract Deduction Rule" in query for query in executed) == 3
        assert sum("tabContract Deduction Template Rule" in query for query in executed) == 3
    finally:
        sys.modules.pop("frappe", None)
