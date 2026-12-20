"""Offline regression tests for Sales Invoice.active_ipc_lock metadata and index reconciliation."""

from __future__ import annotations

import contextlib
import importlib.util
import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
INSTALL_PATH = ROOT / "construction" / "install.py"
LEGACY_INDEX = "uq_si_active_ipc_lock"


def _index_row(
    index_name,
    *,
    column_name="active_ipc_lock",
    non_unique=0,
    seq_in_index=1,
    sub_part=None,
    index_type="BTREE",
):
    return {
        "index_name": index_name,
        "non_unique": non_unique,
        "seq_in_index": seq_in_index,
        "column_name": column_name,
        "sub_part": sub_part,
        "index_type": index_type,
    }


class FakeCustomField:
    def __init__(self, env, data):
        object.__setattr__(self, "_env", env)
        object.__setattr__(self, "_data", dict(data))

    def __getattr__(self, key):
        if key in self._data:
            return self._data[key]
        raise AttributeError(key)

    def __setattr__(self, key, value):
        if key.startswith("_"):
            object.__setattr__(self, key, value)
        else:
            self._data[key] = value

    def save(self, **kwargs):
        self._env.saved_custom_fields.append(dict(self._data))
        self._env.custom_fields[(self._data["dt"], self._data["fieldname"])] = dict(self._data)


class FakeEnv:
    def __init__(self, *, has_column=False, index_rows=(), duplicates=False, seed_fields=False):
        self.has_column = has_column
        self.index_rows = [dict(row) for row in index_rows]
        self.duplicates = duplicates
        self.custom_fields = {}
        self.created_defs = []
        self.saved_custom_fields = []
        self.add_unique_calls = []
        self.add_unique_error = None
        self.add_unique_noop = False
        self.ddl_log = []
        self.sql_log = []
        self.duplicate_secret = "IPC-LOCK-DUPLICATE-SECRET-123"
        self.base_fields = {"project", "item_code", "account", "activity_type"}
        if seed_fields:
            for field in (
                {
                    "fieldname": "is_ipc_invoice",
                    "fieldtype": "Check",
                    "label": "Is IPC Invoice",
                    "default": "0",
                    "insert_after": "project",
                    "description": "Enable to link this Sales Invoice to 1 Commercial Approved IPC certificate (summary-only).",
                },
                {
                    "fieldname": "sb_ipc_summary",
                    "fieldtype": "Section Break",
                    "label": "IPC Certificate Summary",
                    "insert_after": "is_ipc_invoice",
                    "depends_on": "eval:doc.is_ipc_invoice == 1",
                },
                {
                    "fieldname": "ipc_summary",
                    "fieldtype": "Table",
                    "label": "IPC Summary",
                    "options": "Sales Invoice IPC Summary",
                    "insert_after": "sb_ipc_summary",
                    "depends_on": "eval:doc.is_ipc_invoice == 1",
                    "mandatory_depends_on": "eval:doc.is_ipc_invoice == 1",
                },
                {
                    "fieldname": "ipc_cancellation_reason",
                    "fieldtype": "Small Text",
                    "label": "IPC Cancellation Reason",
                    "insert_after": "ipc_summary",
                    "depends_on": "eval:doc.is_ipc_invoice == 1",
                    "allow_on_submit": 1,
                    "no_copy": 1,
                    "description": "Mandatory reason recorded before cancelling a submitted IPC Sales Invoice.",
                },
                {
                    "fieldname": "active_ipc_lock",
                    "fieldtype": "Data",
                    "label": "Active IPC Lock",
                    "insert_after": "ipc_cancellation_reason",
                    "hidden": 1,
                    "read_only": 1,
                    "no_copy": 1,
                    "allow_on_submit": 1,
                    "unique": 0,
                },
            ):
                data = {
                    "dt": "Sales Invoice",
                    "name": f"Sales Invoice-{field['fieldname']}",
                    **field,
                }
                self.custom_fields[("Sales Invoice", field["fieldname"])] = data

    def has_field(self, fieldname):
        if fieldname in self.base_fields:
            return True
        return ("Sales Invoice", fieldname) in self.custom_fields

    def custom_field_by_name(self, name):
        for data in self.custom_fields.values():
            if data["name"] == name:
                return data
        raise AssertionError(f"Unknown Custom Field: {name}")

    def create_custom_field(self, doctype, field_def, ignore_validate=False):
        definition = dict(field_def)
        self.created_defs.append((doctype, definition))
        name = f"{doctype}-{definition['fieldname']}"
        data = {"dt": doctype, "name": name, **definition}
        self.custom_fields[(doctype, definition["fieldname"])] = data
        if doctype == "Sales Invoice" and definition["fieldname"] == "active_ipc_lock":
            self.has_column = True
            if definition.get("unique"):
                self.index_rows.append(_index_row("active_ipc_lock"))

    def sql(self, query, values=None, as_dict=False):
        normalized = " ".join(query.split())
        if normalized.startswith("SELECT 1 FROM `tabSales Invoice`"):
            self.sql_log.append(("preflight", query))
            return [(1,)] if self.duplicates else []
        if "FROM information_schema.statistics" in normalized:
            self.sql_log.append(("indexes", query))
            rows = [dict(row) for row in self.index_rows]
            return rows if as_dict else []
        raise AssertionError(f"Unexpected SQL: {query}")

    def sql_ddl(self, query):
        self.ddl_log.append(query)
        match = re.fullmatch(
            r"ALTER TABLE `tabSales Invoice` RENAME INDEX `([A-Za-z0-9_]+)` TO `([A-Za-z0-9_]+)`",
            query,
        )
        if not match:
            raise AssertionError(f"Unexpected DDL: {query}")
        old_name, new_name = match.groups()
        renamed = 0
        for row in self.index_rows:
            if row["index_name"] == old_name:
                row["index_name"] = new_name
                renamed += 1
        if not renamed:
            raise AssertionError(f"Index not found for rename: {old_name}")

    def add_unique(self, doctype, fields, constraint_name=None):
        self.add_unique_calls.append((doctype, tuple(fields), constraint_name))
        if self.add_unique_error is not None:
            raise self.add_unique_error
        if self.add_unique_noop:
            return
        self.index_rows.append(_index_row(constraint_name or fields[0]))


class FakeDB:
    def __init__(self, env):
        self.env = env

    def exists(self, doctype, filters=None):
        return doctype in ("DocType", "Custom Field", "Sales Invoice")

    def get_value(self, doctype, filters, fieldname="name"):
        if doctype == "Custom Field" and isinstance(filters, dict):
            key = (filters.get("dt"), filters.get("fieldname"))
            data = self.env.custom_fields.get(key)
            return data["name"] if data else None
        raise AssertionError(f"Unexpected get_value: {doctype} {filters}")

    def table_exists(self, doctype):
        return doctype == "Sales Invoice"

    def has_column(self, doctype, column):
        return doctype == "Sales Invoice" and column == "active_ipc_lock" and self.env.has_column

    def sql(self, query, values=None, as_dict=False):
        return self.env.sql(query, values, as_dict)

    def sql_ddl(self, query):
        return self.env.sql_ddl(query)

    def add_unique(self, doctype, fields, constraint_name=None):
        return self.env.add_unique(doctype, fields, constraint_name)


@contextlib.contextmanager
def _loaded_installer(env):
    frappe = types.ModuleType("frappe")
    frappe.db = FakeDB(env)
    frappe.get_meta = lambda doctype, cached=True: types.SimpleNamespace(
        has_field=env.has_field,
        get=lambda key, default=None: [],
    )
    frappe.get_doc = lambda doctype, name: FakeCustomField(env, env.custom_field_by_name(name))
    frappe.clear_cache = lambda doctype=None: None

    custom_pkg = types.ModuleType("frappe.custom")
    custom_pkg.__path__ = []
    doctype_pkg = types.ModuleType("frappe.custom.doctype")
    doctype_pkg.__path__ = []
    cf_pkg = types.ModuleType("frappe.custom.doctype.custom_field")
    cf_pkg.__path__ = []
    cf_mod = types.ModuleType("frappe.custom.doctype.custom_field.custom_field")
    cf_mod.create_custom_field = env.create_custom_field

    modules = {
        "frappe": frappe,
        "frappe.custom": custom_pkg,
        "frappe.custom.doctype": doctype_pkg,
        "frappe.custom.doctype.custom_field": cf_pkg,
        "frappe.custom.doctype.custom_field.custom_field": cf_mod,
    }
    with mock.patch.dict(sys.modules, modules):
        spec = importlib.util.spec_from_file_location("construction_install_ipc_lock_test", INSTALL_PATH)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        yield module


def _valid_legacy_only(index_rows):
    return index_rows == [_index_row(LEGACY_INDEX)]


class TestActiveIpcLockUniqueIndexInstaller(unittest.TestCase):
    def test_fresh_install_creates_unique_metadata_and_single_legacy_index(self):
        env = FakeEnv(has_column=False)
        with _loaded_installer(env) as installer:
            installer.setup_ipc_sales_invoice_integration()

            active_defs = [
                definition
                for doctype, definition in env.created_defs
                if doctype == "Sales Invoice" and definition["fieldname"] == "active_ipc_lock"
            ]
            self.assertEqual(len(active_defs), 1)
            self.assertEqual(active_defs[0].get("unique"), 1)
            self.assertEqual(env.custom_fields[("Sales Invoice", "active_ipc_lock")]["unique"], 1)
            self.assertEqual(len(env.ddl_log), 1)
            self.assertIn("RENAME INDEX `active_ipc_lock` TO `uq_si_active_ipc_lock`", env.ddl_log[0])
            self.assertEqual(env.add_unique_calls, [])
            self.assertTrue(_valid_legacy_only(env.index_rows))

            installer.setup_ipc_sales_invoice_integration()
            self.assertEqual(len(env.ddl_log), 1)
            self.assertEqual(env.add_unique_calls, [])
            self.assertTrue(_valid_legacy_only(env.index_rows))

    def test_existing_missing_unique_metadata_is_updated_without_rebuilding_legacy_index(self):
        env = FakeEnv(has_column=True, seed_fields=True, index_rows=[_index_row(LEGACY_INDEX)])
        with _loaded_installer(env) as installer:
            installer.setup_ipc_sales_invoice_integration()

            self.assertEqual(len(env.saved_custom_fields), 1)
            self.assertEqual(env.saved_custom_fields[0]["fieldname"], "active_ipc_lock")
            self.assertEqual(env.saved_custom_fields[0]["unique"], 1)
            self.assertEqual(env.custom_fields[("Sales Invoice", "active_ipc_lock")]["unique"], 1)
            self.assertEqual(env.ddl_log, [])
            self.assertEqual(env.add_unique_calls, [])
            self.assertTrue(_valid_legacy_only(env.index_rows))

            env.saved_custom_fields.clear()
            installer.setup_ipc_sales_invoice_integration()
            self.assertEqual(env.saved_custom_fields, [])
            self.assertEqual(env.ddl_log, [])
            self.assertEqual(env.add_unique_calls, [])

    def test_repeat_setup_after_unrelated_invoice_custom_field_does_not_drop_unique(self):
        env = FakeEnv(has_column=True, seed_fields=True, index_rows=[_index_row(LEGACY_INDEX)])
        env.custom_fields[("Sales Invoice", "exempt_from_sales_tax")] = {
            "dt": "Sales Invoice",
            "name": "Sales Invoice-exempt_from_sales_tax",
            "fieldname": "exempt_from_sales_tax",
            "fieldtype": "Check",
            "label": "Exempt From Sales Tax",
            "insert_after": "project",
        }
        with _loaded_installer(env) as installer:
            installer.setup_ipc_sales_invoice_integration()
            self.assertEqual(env.custom_fields[("Sales Invoice", "active_ipc_lock")]["unique"], 1)
            self.assertTrue(_valid_legacy_only(env.index_rows))
            self.assertEqual(env.ddl_log, [])
            self.assertEqual(env.add_unique_calls, [])

    def test_existing_valid_nonlegacy_unique_is_renamed_without_redundant_index(self):
        env = FakeEnv(has_column=True, seed_fields=True, index_rows=[_index_row("active_ipc_lock")])
        env.custom_fields[("Sales Invoice", "active_ipc_lock")]["unique"] = 1
        with _loaded_installer(env) as installer:
            installer.setup_ipc_sales_invoice_integration()
            self.assertEqual(len(env.ddl_log), 1)
            self.assertIn("RENAME INDEX `active_ipc_lock` TO `uq_si_active_ipc_lock`", env.ddl_log[0])
            self.assertEqual(env.add_unique_calls, [])
            self.assertTrue(_valid_legacy_only(env.index_rows))

    def test_invalid_nonlegacy_index_is_not_accepted_as_proof(self):
        invalid_shapes = {
            "nonunique": [_index_row("candidate_lock", non_unique=1)],
            "composite": [
                _index_row("candidate_lock", seq_in_index=1),
                _index_row("candidate_lock", column_name="other_col", seq_in_index=2),
            ],
            "prefix": [_index_row("candidate_lock", sub_part=32)],
            "wrong_column": [_index_row("candidate_lock", column_name="other_col")],
            "non_btree": [_index_row("candidate_lock", index_type="FULLTEXT")],
        }
        for label, invalid_rows in invalid_shapes.items():
            with self.subTest(label=label):
                env = FakeEnv(has_column=True, seed_fields=True, index_rows=invalid_rows)
                env.custom_fields[("Sales Invoice", "active_ipc_lock")]["unique"] = 1
                with _loaded_installer(env) as installer:
                    installer.setup_ipc_sales_invoice_integration()
                self.assertEqual(len(env.add_unique_calls), 1)
                self.assertEqual(env.add_unique_calls[0][2], LEGACY_INDEX)
                self.assertEqual(env.ddl_log, [])
                self.assertEqual(len(env.index_rows), len(invalid_rows) + 1)
                self.assertEqual(
                    [row for row in env.index_rows if row["index_name"] == LEGACY_INDEX],
                    [_index_row(LEGACY_INDEX)],
                )
                self.assertEqual(env.index_rows[:-1], invalid_rows)

    def test_invalid_legacy_named_index_fails_closed(self):
        invalid_shapes = {
            "nonunique": [_index_row(LEGACY_INDEX, non_unique=1)],
            "composite": [
                _index_row(LEGACY_INDEX, seq_in_index=1),
                _index_row(LEGACY_INDEX, column_name="other_col", seq_in_index=2),
            ],
            "prefix": [_index_row(LEGACY_INDEX, sub_part=32)],
            "wrong_column": [_index_row(LEGACY_INDEX, column_name="other_col")],
        }
        for label, invalid_rows in invalid_shapes.items():
            with self.subTest(label=label):
                env = FakeEnv(has_column=True, seed_fields=True, index_rows=invalid_rows)
                env.custom_fields[("Sales Invoice", "active_ipc_lock")]["unique"] = 1
                with _loaded_installer(env) as installer:
                    with self.assertRaisesRegex(RuntimeError, "not a single-column, non-prefix unique index"):
                        installer.setup_ipc_sales_invoice_integration()
                self.assertEqual(env.add_unique_calls, [])
                self.assertEqual(env.ddl_log, [])
                self.assertEqual(env.index_rows, invalid_rows)

    def test_duplicate_preflight_fails_before_metadata_or_ddl_without_exposing_values(self):
        env = FakeEnv(has_column=True, duplicates=True)
        with _loaded_installer(env) as installer:
            with self.assertRaises(RuntimeError) as caught:
                installer.setup_ipc_sales_invoice_integration()

            message = str(caught.exception)
            self.assertIn("duplicate non-null lock values", message)
            self.assertNotIn(env.duplicate_secret, message)
            self.assertEqual(env.created_defs, [])
            self.assertEqual(env.saved_custom_fields, [])
            self.assertEqual(env.add_unique_calls, [])
            self.assertEqual(env.ddl_log, [])
            self.assertEqual(env.index_rows, [])
            self.assertEqual(len(env.sql_log), 1)
            self.assertEqual(env.sql_log[0][0], "preflight")
            normalized = " ".join(env.sql_log[0][1].split())
            self.assertIn("SELECT 1", normalized)
            self.assertIn("active_ipc_lock IS NOT NULL", normalized)
            self.assertNotIn(env.duplicate_secret, normalized)

    def test_add_unique_failure_and_unverified_postcondition_propagate(self):
        env = FakeEnv(has_column=True, seed_fields=True)
        env.custom_fields[("Sales Invoice", "active_ipc_lock")]["unique"] = 1
        env.add_unique_error = RuntimeError("Duplicate entry for key uq_si_active_ipc_lock")
        with _loaded_installer(env) as installer:
            with self.assertRaisesRegex(RuntimeError, "Duplicate entry"):
                installer.setup_ipc_sales_invoice_integration()
        self.assertEqual(env.index_rows, [])

        env = FakeEnv(has_column=True, seed_fields=True)
        env.custom_fields[("Sales Invoice", "active_ipc_lock")]["unique"] = 1
        env.add_unique_noop = True
        with _loaded_installer(env) as installer:
            with self.assertRaisesRegex(RuntimeError, "could not be verified"):
                installer.setup_ipc_sales_invoice_integration()
        self.assertEqual(env.index_rows, [])

    def test_unsafe_index_identifier_is_rejected_before_ddl(self):
        env = FakeEnv(
            has_column=True,
            seed_fields=True,
            index_rows=[_index_row("active_ipc_lock`; DROP TABLE x; --")],
        )
        env.custom_fields[("Sales Invoice", "active_ipc_lock")]["unique"] = 1
        with _loaded_installer(env) as installer:
            with self.assertRaisesRegex(RuntimeError, "unsafe source index identifier"):
                installer.setup_ipc_sales_invoice_integration()
        self.assertEqual(env.ddl_log, [])
        self.assertEqual(env.add_unique_calls, [])


if __name__ == "__main__":
    unittest.main()
