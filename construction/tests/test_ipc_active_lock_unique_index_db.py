"""Gated isolated-DB regression for Sales Invoice.active_ipc_lock uniqueness.

Run only on a separately provisioned disposable site (never a shared or
production site). This module temporarily drops and restores the lock index,
deletes the active_ipc_lock Custom Field to exercise a fresh-install sync, and
inserts synthetic Sales Invoice rows directly in that disposable database.

Example::

    IPC_LOCK_INDEX_DB_REGRESSION=1 \\
    IPC_LOCK_INDEX_DISPOSABLE_SITE=<disposable-site> \\
    bench --site <disposable-site> run-tests --app construction \\
        --module construction.tests.test_ipc_active_lock_unique_index_db
"""

from __future__ import annotations

import os
import unittest
from uuid import uuid4

import frappe

from construction.install import setup_ipc_sales_invoice_integration

RUN_DB_REGRESSION = os.environ.get("IPC_LOCK_INDEX_DB_REGRESSION") == "1"
DISPOSABLE_SITE = (os.environ.get("IPC_LOCK_INDEX_DISPOSABLE_SITE") or "").strip()
LEGACY_INDEX = "uq_si_active_ipc_lock"
PROTECTED_SITES = {"v16.localhost", "localhost", "ipc.localhost", "site1.localhost"}


def _require_disposable_site():
    if not RUN_DB_REGRESSION:
        raise unittest.SkipTest("IPC lock index DB regression is gated; set IPC_LOCK_INDEX_DB_REGRESSION=1.")
    site = getattr(frappe.local, "site", None) or frappe.conf.get("site")
    if not DISPOSABLE_SITE or site != DISPOSABLE_SITE:
        raise RuntimeError(
            "Set IPC_LOCK_INDEX_DISPOSABLE_SITE to the exact disposable site name before running."
        )
    if site in PROTECTED_SITES:
        raise RuntimeError(f"Refusing to run destructive lock-index regression against shared site {site!r}.")
    if not frappe.db.exists("DocType", "Custom Field") or not frappe.db.exists("DocType", "Sales Invoice"):
        raise RuntimeError(
            "Disposable site must have Frappe Custom Field and ERPNext Sales Invoice installed."
        )
    if not frappe.db.table_exists("Sales Invoice"):
        raise RuntimeError("Disposable site is missing tabSales Invoice.")


def _index_rows():
    rows = frappe.db.sql(
        """
        SELECT index_name, non_unique, seq_in_index, column_name, sub_part, index_type
        FROM information_schema.statistics
        WHERE table_schema = DATABASE()
          AND table_name = 'tabSales Invoice'
        ORDER BY index_name, seq_in_index
        """,
        as_dict=True,
    )
    grouped = {}
    for row in rows:
        grouped.setdefault(row.get("index_name"), []).append(row)
    return grouped


def _is_valid_lock_index(rows):
    if len(rows) != 1:
        return False
    row = rows[0]
    try:
        return (
            int(row.get("seq_in_index")) == 1
            and int(row.get("non_unique")) == 0
            and str(row.get("column_name") or "").lower() == "active_ipc_lock"
            and row.get("sub_part") in (None, "")
            and str(row.get("index_type") or "").upper() in ("BTREE", "UNIQUE")
        )
    except (TypeError, ValueError):
        return False


def _valid_lock_index_names():
    return sorted(name for name, rows in _index_rows().items() if _is_valid_lock_index(rows))


def _lock_index_names():
    return sorted(
        name
        for name, rows in _index_rows().items()
        if any(str(row.get("column_name") or "").lower() == "active_ipc_lock" for row in rows)
    )


def _insert_invoice_row(name, lock_value):
    frappe.db.sql(
        """
        INSERT INTO `tabSales Invoice`
            (name, creation, modified, modified_by, owner, docstatus, idx, active_ipc_lock)
        VALUES (%(name)s, NOW(), NOW(), 'Administrator', 'Administrator', 0, 1, %(lock)s)
        """,
        {"name": name, "lock": lock_value},
    )


def _delete_invoice_rows(names):
    if not names:
        return
    frappe.db.sql(
        "DELETE FROM `tabSales Invoice` WHERE name IN %(names)s",
        {"names": tuple(names)},
    )
    frappe.db.commit()


class TestActiveIpcLockUniqueIndexDB(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _require_disposable_site()

    def setUp(self):
        frappe.set_user("Administrator")
        setup_ipc_sales_invoice_integration()
        self.assert_standard_metadata_and_index()
        self._owned_rows = []
        self.addCleanup(self._cleanup_rows)

    def tearDown(self):
        frappe.set_user("Administrator")
        frappe.db.commit()

    def _cleanup_rows(self):
        _delete_invoice_rows(self._owned_rows)
        self._owned_rows = []

    def assert_standard_metadata_and_index(self):
        unique = frappe.db.get_value(
            "Custom Field", {"dt": "Sales Invoice", "fieldname": "active_ipc_lock"}, "unique"
        )
        self.assertEqual(int(unique or 0), 1)
        lock_index_names = _lock_index_names()
        self.assertIn(LEGACY_INDEX, lock_index_names)
        self.assertTrue(_is_valid_lock_index(_index_rows()[LEGACY_INDEX]))
        self.assertEqual(
            [
                name
                for name in lock_index_names
                if name != LEGACY_INDEX and _is_valid_lock_index(_index_rows()[name])
            ],
            [],
            f"Unexpected redundant unique lock index: {lock_index_names}",
        )

    def _new_row_name(self, tag):
        name = f"_IPC-LOCK-{tag}-{uuid4().hex[:10]}"
        self._owned_rows.append(name)
        return name

    def test_unrelated_sales_invoice_field_updates_preserve_unique_index(self):
        from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

        probe_field = f"ipc_lock_schema_probe_{uuid4().hex[:8]}"
        probe_name = f"Sales Invoice-{probe_field}"
        self.addCleanup(
            lambda: frappe.db.exists("Custom Field", probe_name)
            and frappe.delete_doc("Custom Field", probe_name, force=True, ignore_permissions=True)
        )

        for label in ("IPC Lock Schema Probe", "IPC Lock Schema Probe Updated"):
            create_custom_fields(
                {
                    "Sales Invoice": [
                        {
                            "fieldname": probe_field,
                            "fieldtype": "Data",
                            "label": label,
                            "insert_after": "project",
                        }
                    ]
                },
                update=True,
            )
            self.assert_standard_metadata_and_index()

        create_custom_fields(
            {
                "Sales Invoice": [
                    {
                        "fieldname": probe_field,
                        "fieldtype": "Data",
                        "label": "IPC Lock Schema Probe Repeated",
                        "insert_after": "project",
                    }
                ]
            },
            update=True,
        )
        self.assert_standard_metadata_and_index()

    def test_fresh_custom_field_sync_creates_one_legacy_unique_index(self):
        active_field_name = "Sales Invoice-active_ipc_lock"
        existing_locks = frappe.db.sql(
            """
            SELECT name, active_ipc_lock
            FROM `tabSales Invoice`
            WHERE active_ipc_lock IS NOT NULL
            ORDER BY name
            """,
            as_dict=True,
        )
        lock_values = [row.get("active_ipc_lock") for row in existing_locks]
        if len(lock_values) != len(set(lock_values)):
            raise RuntimeError(
                "Fresh-case regression requires distinct non-null active_ipc_lock rows so existing "
                "lock values can be restored into the unique index."
            )

        if frappe.db.exists("Custom Field", active_field_name):
            frappe.delete_doc("Custom Field", active_field_name, force=True, ignore_permissions=True)
        frappe.clear_cache(doctype="Sales Invoice")
        if frappe.db.has_column("Sales Invoice", "active_ipc_lock"):
            frappe.db.sql_ddl("ALTER TABLE `tabSales Invoice` DROP COLUMN `active_ipc_lock`")
        self.assertEqual(_lock_index_names(), [])

        setup_ipc_sales_invoice_integration()
        self.assert_standard_metadata_and_index()
        self.assertEqual(_lock_index_names(), [LEGACY_INDEX])
        self.assertTrue(_is_valid_lock_index(_index_rows().get(LEGACY_INDEX, [])))

        for row in existing_locks:
            frappe.db.sql(
                "UPDATE `tabSales Invoice` SET active_ipc_lock = %(lock)s WHERE name = %(name)s",
                {"lock": row.get("active_ipc_lock"), "name": row.get("name")},
            )
        if existing_locks:
            frappe.db.commit()
            restored_count = frappe.db.sql(
                "SELECT COUNT(*) FROM `tabSales Invoice` WHERE active_ipc_lock IS NOT NULL"
            )[0][0]
            self.assertEqual(int(restored_count), len(existing_locks))

        setup_ipc_sales_invoice_integration()
        self.assertEqual(_lock_index_names(), [LEGACY_INDEX])
        self.assertTrue(_is_valid_lock_index(_index_rows().get(LEGACY_INDEX, [])))

    def test_duplicate_non_null_lock_values_fail_preflight_before_changes(self):
        for duplicate_value in (f"IPC-LOCK-DUP-{uuid4().hex[:10]}", ""):
            with self.subTest(empty_string=duplicate_value == ""):
                frappe.db.sql_ddl("ALTER TABLE `tabSales Invoice` DROP INDEX `uq_si_active_ipc_lock`")
                self.assertEqual(_valid_lock_index_names(), [])
                first = self._new_row_name("DUP-A")
                second = self._new_row_name("DUP-B")
                _insert_invoice_row(first, duplicate_value)
                _insert_invoice_row(second, duplicate_value)
                frappe.db.commit()

                with self.assertRaises(RuntimeError) as caught:
                    setup_ipc_sales_invoice_integration()
                message = str(caught.exception)
                self.assertIn("duplicate non-null lock values", message)
                if duplicate_value:
                    self.assertNotIn(duplicate_value, message)
                self.assertEqual(_valid_lock_index_names(), [])
                self.assertNotIn(LEGACY_INDEX, _lock_index_names())
                self.assertEqual(
                    int(
                        frappe.db.get_value(
                            "Custom Field", {"dt": "Sales Invoice", "fieldname": "active_ipc_lock"}, "unique"
                        )
                        or 0
                    ),
                    1,
                )

                self._cleanup_rows()
                frappe.db.commit()
                setup_ipc_sales_invoice_integration()
                self.assert_standard_metadata_and_index()

    def test_duplicate_active_invoice_rejected_and_multiple_nulls_allowed(self):
        null_a = self._new_row_name("NULL-A")
        null_b = self._new_row_name("NULL-B")
        _insert_invoice_row(null_a, None)
        _insert_invoice_row(null_b, None)
        frappe.db.commit()
        rows = frappe.db.sql(
            "SELECT COUNT(*) FROM `tabSales Invoice` WHERE name IN %(names)s AND active_ipc_lock IS NULL",
            {"names": (null_a, null_b)},
        )[0][0]
        self.assertEqual(rows, 2)

        shared_lock = f"IPC-LOCK-ACTIVE-{uuid4().hex[:10]}"
        active_a = self._new_row_name("ACTIVE-A")
        active_b = self._new_row_name("ACTIVE-B")
        _insert_invoice_row(active_a, shared_lock)
        frappe.db.commit()
        with self.assertRaises(Exception) as caught:
            _insert_invoice_row(active_b, shared_lock)
            frappe.db.commit()
        self.assertTrue(frappe.db.is_unique_key_violation(caught.exception))
        frappe.db.rollback()
        self._cleanup_rows()
        self.assert_standard_metadata_and_index()


if __name__ == "__main__":
    unittest.main()
