"""FD-21 F3/T13 database concurrency and backdating cases (gated; never run offline).

Run only on a separately authorized disposable test site:

    FD21_RUN_CONCURRENCY=1 bench --site <test-site> run-tests \
        --app construction --module construction.tests.test_fd21_concurrency

Every fixture is uniquely suffixed and tracked by exact synthetic ID.  Cleanup
removes only those owned records (including the technical user/audit rows the
fixture creates) and restores only the Construction Settings flag fields this
fixture actually changed, using compare-before-restore.  It never rewinds or
deletes the global naming series and never deletes/re-inserts all settings.
Tests that use two independent connections use thread-local Frappe connections
with distinct database connection IDs and a barrier so the acceptance calls
overlap.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
import unittest
from datetime import date

import frappe
from frappe.tests import IntegrationTestCase

from construction.api import location_matrix_api as matrix_api
from construction.api import progress_measurement_api as pm_api
from construction.services import ipc_handoff as handoff_service
from construction.services import location_ipc_evidence as location_evidence
from construction.services import location_measurement_policy as policy_service
from construction.services import location_plans as plan_service
from construction.services import progress_measurement as pm_service
from construction.services import project_location_access as access
from construction.services import project_locations as roster_service
from construction.tests.fd21_test_support import build_fixture_timeline, plan_flag_restore

RUN_CONCURRENCY = os.environ.get("FD21_RUN_CONCURRENCY") == "1"

FLAG_FIELDS = (
    "enable_project_locations",
    "enable_progress_measurement_ledger",
    "enable_scope_context",
    "enable_stage_plan_revisions",
)


@unittest.skipUnless(
    RUN_CONCURRENCY,
    "FD-21 F3 concurrency is gated; set FD21_RUN_CONCURRENCY=1 on an authorized disposable test site.",
)
class TestFD21MeasurementConcurrency(IntegrationTestCase):
    """T13: same-unit stale race, distinct-unit parallel acceptance, late cutoff."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not frappe.conf.get("allow_tests"):
            raise unittest.SkipTest("allow_tests is required for FD-21 concurrency tests")

    def setUp(self):
        frappe.set_user("Administrator")
        access.clear_request_cache()
        self.suffix = frappe.generate_hash(length=8)
        self._setup_touched = False
        self._committed = False
        self._owned: dict[str, set[str]] = {}
        self._owned_users: list[str] = []
        self._owned_permission_ids: set[str] = set()
        self._flag_before: dict[str, object] = {}
        self._flag_applied: dict[str, object] = {}
        # Register cleanup before any mutation so partial/failed setup is
        # rolled back and changed flag fields are restored.
        self.addCleanup(self._cleanup_committed_fixture)
        self.company = frappe.db.get_value("Company", {"company_name": "_Test Company"}, "name")
        if not self.company:
            raise unittest.SkipTest("FD-21 concurrency needs the _Test Company fixture")
        self.timeline = build_fixture_timeline(frappe.utils.nowdate())
        try:
            self._setup_touched = True
            self._enable_own_flags()
            self.project = self._insert_owned(
                frappe.get_doc(
                    {
                        "doctype": "Project",
                        "project_name": f"_FD21 F3C {self.suffix}",
                        "company": self.company,
                        "naming_series": "PROJ-.####",
                    }
                )
            ).name
            self.header = self._insert_owned(
                frappe.get_doc(
                    {
                        "doctype": "BOQ Header",
                        "title": f"_FD21 F3C SA {self.suffix}",
                        "project": self.project,
                        "status": "Draft",
                        "boq_type": "Contract",
                        "contract_mode": "Private Fixed BOQ",
                        "physical_unit_roster_enabled": 1,
                        "expected_physical_unit_count": 3,
                    }
                )
            ).name
            self.structure = self._insert_owned(
                frappe.get_doc(
                    {
                        "doctype": "BOQ Structure",
                        "boq_header": self.header,
                        "title": f"_FD21 F3C Linear {self.suffix}",
                        "is_group": 0,
                    }
                )
            ).name
            self.uom = frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos"
            self.item = frappe.get_doc("BOQ Item", {"structure": self.structure})
            self._track("BOQ Item", self.item.name)
            self.item.quantity = 300
            self.item.unit = self.uom
            self.item.has_stages = 1
            self.item.est_unit_cost = 700
            self.item.factor = 1
            self.item.contract_unit_price = 1200
            self.item.save(ignore_permissions=True)
            self.stage = self._insert_owned(
                frappe.get_doc(
                    {
                        "doctype": "BOQ Item Stage",
                        "boq_item": self.item.name,
                        "boq_header": self.header,
                        "project": self.project,
                        "boq_structure": self.structure,
                        "stage_code": "STG-LINE",
                        "stage_name": "Linear Stage",
                        "stage_status": "Not Started",
                        "planned_qty": 300,
                        "measured_executed_qty": 0,
                        "certified_qty": 0,
                        "percent_complete": 0,
                    }
                )
            ).name
            from construction.services.quantity_revisions import create_lock_baseline

            header_doc = frappe.get_doc("BOQ Header", self.header)
            for status in ("Pricing", "Frozen", "Locked"):
                header_doc.reload()
                header_doc.status = status
                header_doc.save(ignore_permissions=True)
            create_lock_baseline(self.header)
            self._backdate_lock_metadata()
            preview = roster_service.preview_generate_locations(
                project=self.project,
                boq_header=self.header,
                prefix="SA",
                start_number=1,
                end_number=3,
            )
            committed = roster_service.commit_preview(preview["preview_token"])
            assert committed["created"] == 3
            self.units = {
                row["location_code"]: row["name"]
                for row in roster_service.load_base_roster(self.project)
                if row["boq_header"] == self.header
            }
            for unit_name in self.units.values():
                self._track("Project Location", unit_name)
            self.users = {
                "site": self._make_user("site", ["Site Engineer"]),
                "qs": self._make_user("qs", ["QS Engineer"], qs_project=True),
                "contracts": self._make_user("contracts", ["Contracts Manager"]),
            }
            for unit_name in self.units.values():
                grant = frappe.get_doc(
                    {
                        "doctype": "User Permission",
                        "user": self.users["site"],
                        "allow": "Project Location",
                        "for_value": unit_name,
                    }
                ).insert(ignore_permissions=True)
                self._track("User Permission", grant.name)
                self._owned_permission_ids.add(grant.name)
            frappe.clear_cache(user=self.users["site"])
            # Historical shared model standard (100.00 per unit x 3 = 300.00).
            frappe.set_user("Administrator")
            standard = self._insert_owned(
                frappe.get_doc(
                    {
                        "doctype": "Location Plan Standard",
                        "project": self.project,
                        "company": self.company,
                        "boq_header": self.header,
                        "boq_item": self.item.name,
                        "boq_item_stage": self.stage,
                        "standard_qty_per_unit": "100.00",
                        "roster_mode": "All Active Units",
                        "effective_date": self.timeline["history_date"],
                        "status": "Draft",
                    }
                )
            )
            self._as("contracts")
            plan_service.approve_location_plan_standard(standard.name)
            frappe.set_user("Administrator")
            frappe.db.set_value(
                "Location Plan Standard",
                standard.name,
                "approved_on",
                self.timeline["history_ts"],
                update_modified=False,
            )
            access.clear_request_cache()
            self._as("qs")
            proposed = policy_service.propose_location_measurement_policy(
                project=self.project,
                boq_header=self.header,
                boq_item=self.item.name,
                measurement_mode="Location Based",
                effective_date=self.timeline["history_date"],
                boq_item_stage=self.stage,
            )
            self._track("Location Measurement Policy", proposed["name"])
            self._as("contracts")
            policy_service.approve_location_measurement_policy(proposed["name"])
            frappe.set_user("Administrator")
            frappe.db.set_value(
                "Location Measurement Policy",
                proposed["name"],
                "approved_on",
                self.timeline["history_ts"],
                update_modified=False,
            )
            self._create_openings(
                {"SA-001": 30.0, "SA-002": 40.0, "SA-003": 20.0},
                date_value=self.timeline["history_date"],
            )
            frappe.set_user("Administrator")
            access.clear_request_cache()
            frappe.db.commit()
            self._committed = True
        except Exception:
            try:
                frappe.db.rollback()
            except Exception:
                pass
            raise

    def _enable_own_flags(self):
        self._flag_before = {
            field: frappe.db.get_single_value("Construction Settings", field) for field in FLAG_FIELDS
        }
        self._flag_applied = {}
        for field, before in self._flag_before.items():
            if str(before).strip() in ("1", "True"):
                continue
            frappe.db.set_single_value("Construction Settings", field, 1)
            self._flag_applied[field] = 1

    def _track(self, doctype, name):
        if name:
            self._owned.setdefault(doctype, set()).add(name)
        return name

    def _insert_owned(self, doc):
        inserted = doc.insert(ignore_permissions=True)
        self._track(inserted.doctype, inserted.name)
        return inserted

    def _backdate_lock_metadata(self):
        timeline = self.timeline
        frappe.db.set_value(
            "BOQ Header", self.header, "locked_date", timeline["lock_ts"], update_modified=False
        )
        frappe.db.set_value(
            "BOQ Item Stage",
            self.stage,
            "plan_effective_date",
            timeline["lock_date"],
            update_modified=False,
        )
        revision_names = frappe.get_all(
            "BOQ Quantity Revision",
            filters={"boq_header": self.header},
            pluck="name",
            limit_page_length=0,
        )
        for revision_name in revision_names:
            self._track("BOQ Quantity Revision", revision_name)
            frappe.db.set_value(
                "BOQ Quantity Revision",
                revision_name,
                {
                    "revision_date": timeline["lock_date"],
                    "effective_date": timeline["lock_date"],
                    "scope_approved_on": timeline["lock_ts"],
                    "approved_on": timeline["lock_ts"],
                },
                update_modified=False,
            )

    def _as(self, key):
        frappe.set_user(self.users[key])
        access.clear_request_cache()
        if hasattr(frappe.local, "role_permissions"):
            frappe.local.role_permissions = {}
        if hasattr(frappe.local, "user_permissions"):
            frappe.local.user_permissions = {}

    def _make_user(self, key, roles, *, qs_project=False):
        email = f"_fd21-f3c-{key}-{self.suffix}@example.invalid"
        # Site/QS authority requires native Project read (permlevel 0); the
        # standard Projects User role provides it alongside the domain role.
        effective_roles = list(roles)
        if "Projects User" not in effective_roles:
            effective_roles.append("Projects User")
        frappe.get_doc(
            {
                "doctype": "User",
                "email": email,
                "first_name": f"FD21 F3C {key}",
                "send_welcome_email": 0,
                "user_type": "System User",
                "roles": [{"role": role} for role in effective_roles],
            }
        ).insert(ignore_permissions=True)
        self._owned_users.append(email)
        scope = frappe.get_doc(
            {
                "doctype": "User Scope Context",
                "user": email,
                "company": self.company,
                "project": self.project,
            }
        ).insert(ignore_permissions=True)
        self._track("User Scope Context", scope.name)
        if qs_project:
            permission = frappe.get_doc(
                {
                    "doctype": "User Permission",
                    "user": email,
                    "allow": "Project",
                    "for_value": self.project,
                    "apply_to_all_doctypes": 1,
                }
            ).insert(ignore_permissions=True)
            self._track("User Permission", permission.name)
            self._owned_permission_ids.add(permission.name)
        frappe.clear_cache(user=email)
        return email

    def _create_openings(self, amounts, *, date_value=None):
        frappe.set_user("Administrator")
        opening_date = date_value or self.timeline["history_date"]
        imported_on = (
            self.timeline["history_ts"]
            if opening_date == self.timeline["history_date"]
            else f"{opening_date} 08:00:00"
        )
        lines = []
        for code, qty in amounts.items():
            loc = self.units[code]
            lines.append(
                {
                    "boq_item": self.item.name,
                    "boq_item_stage": self.stage,
                    "project_location": loc,
                    "entry_mode": "Incremental",
                    "entered_value": qty,
                    "entered_value_raw": f"{float(qty):.2f}",
                    "previous_accepted_qty": 0.0,
                    "period_qty_delta": qty,
                    "resulting_cumulative_qty": qty,
                    "stage_planned_qty_snapshot": 300.0,
                    "basis_qty_snapshot": 0.0,
                    "measurement_policy_version": 1,
                    "location_ref": code,
                    "opening_target_key": pm_service._opening_target_key(
                        self.header, self.item.name, self.stage, loc
                    ),
                    "is_explicit_zero": 1 if float(qty) == 0 else 0,
                }
            )
        with contextlib.ExitStack() as stack:
            stack.enter_context(pm_service._pm_transition_context("__OPENING_CUTOVER__"))
            doc = frappe.get_doc(
                {
                    "doctype": "Progress Measurement",
                    "project": self.project,
                    "boq_header": self.header,
                    "measurement_type": "Opening Measurement",
                    "measurement_date": opening_date,
                    "period_cutoff_date": opening_date,
                    "status": "Accepted",
                    "is_system_opening": 1,
                    "imported_by": "Administrator",
                    "imported_on": imported_on,
                    "lines": lines,
                }
            ).insert(ignore_permissions=True)
        self._track("Progress Measurement", doc.name)
        return doc

    def _submitted_sheet(self, code, raw, *, date_value=None):
        self._as("site")
        doc = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": self.header,
                "measurement_type": "Regular Period",
                "measurement_date": date_value or frappe.utils.nowdate(),
                "period_cutoff_date": date_value or frappe.utils.nowdate(),
                "lines": [
                    {
                        "boq_item": self.item.name,
                        "boq_item_stage": self.stage,
                        "project_location": self.units[code],
                        "entry_mode": "Cumulative",
                        "entered_value_raw": raw,
                    }
                ],
            }
        ).insert()
        self._track("Progress Measurement", doc.name)
        pm_api.submit_progress_measurement(doc.name)
        frappe.db.commit()
        return doc.name

    def _run_parallel_accepts(self, names):
        results = []
        errors = []
        worker_connection_ids = []
        result_lock = threading.Lock()
        barrier = threading.Barrier(len(names), timeout=30)
        site = frappe.local.site
        sites_path = getattr(frappe.local, "sites_path", None) or os.path.dirname(frappe.get_site_path())
        main_connection_id = frappe.db.sql("SELECT CONNECTION_ID()")[0][0]

        def worker(name):
            frappe.init(site=site, sites_path=sites_path)
            frappe.connect(set_admin_as_user=False)
            try:
                connection_id = frappe.db.sql("SELECT CONNECTION_ID()")[0][0]
                with result_lock:
                    worker_connection_ids.append(connection_id)
                frappe.set_user(self.users["qs"])
                access.clear_request_cache()
                if hasattr(frappe.local, "role_permissions"):
                    frappe.local.role_permissions = {}
                if hasattr(frappe.local, "user_permissions"):
                    frappe.local.user_permissions = {}
                frappe.db.sql("SET SESSION innodb_lock_wait_timeout = 15")
                # Discard any snapshot opened during connection setup so the
                # competing transactions start fresh after the barrier.
                frappe.db.rollback()
                barrier.wait()
                try:
                    out = pm_api.accept_progress_measurement(name)
                    frappe.db.commit()
                    with result_lock:
                        results.append((name, out))
                except Exception as exc:  # expected stale/validation failure is recorded
                    frappe.db.rollback()
                    with result_lock:
                        errors.append((name, type(exc).__name__, str(exc)))
            except Exception as exc:
                try:
                    barrier.abort()
                except Exception:
                    pass
                try:
                    frappe.db.rollback()
                except Exception:
                    pass
                with result_lock:
                    errors.append((name, type(exc).__name__, str(exc)))
            finally:
                try:
                    frappe.db.rollback()
                except Exception:
                    pass
                try:
                    frappe.destroy()
                except Exception:
                    pass

        threads = [threading.Thread(target=worker, args=(name,)) for name in names]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=90)
        self.assertTrue(all(not thread.is_alive() for thread in threads), "worker thread did not finish")
        self.assertEqual(
            len(worker_connection_ids),
            len(names),
            "every worker must establish its own database connection",
        )
        self.assertEqual(
            len(set(worker_connection_ids)),
            len(names),
            "workers must not share a database connection",
        )
        self.assertNotIn(
            main_connection_id,
            worker_connection_ids,
            "workers must not reuse the primary thread connection",
        )
        return results, errors

    def _restore_changed_flags(self):
        if not self._flag_applied:
            return
        current = {
            field: frappe.db.get_single_value("Construction Settings", field) for field in self._flag_applied
        }
        restore, _preserved = plan_flag_restore(self._flag_before, self._flag_applied, current)
        for field, old_value in restore.items():
            frappe.db.set_single_value(
                "Construction Settings",
                field,
                0 if old_value in (None, "") else old_value,
            )
        self._flag_applied = {}

    def _delete_owned_records(self):
        if not self._owned:
            return
        project = getattr(self, "project", None)
        item_name = getattr(getattr(self, "item", None), "name", None)
        if project:
            audit_names = frappe.get_all(
                "Project Location Audit",
                filters={"project": project},
                pluck="name",
                limit_page_length=0,
            )
            for audit_name in audit_names:
                self._track("Project Location Audit", audit_name)
        for doctype, names in list(self._owned.items()):
            for name in sorted(names):
                if frappe.db.table_exists("Version"):
                    frappe.db.delete("Version", {"ref_doctype": doctype, "docname": name})
                if frappe.db.table_exists("Comment"):
                    frappe.db.delete(
                        "Comment",
                        {"reference_doctype": doctype, "reference_name": name},
                    )
        if self._owned_permission_ids and frappe.db.table_exists("Permission Log"):
            frappe.db.delete(
                "Permission Log",
                {
                    "for_doctype": "User Permission",
                    "for_document": ["in", sorted(self._owned_permission_ids)],
                },
            )
        if frappe.db.table_exists("Execution Mapping Audit"):
            for field, value in (
                ("project", project),
                ("boq_item", item_name),
            ):
                if value and frappe.db.has_column("Execution Mapping Audit", field):
                    frappe.db.delete("Execution Mapping Audit", {field: value})
        for doctype, child_doctype, parent_filter in (
            ("Progress Measurement", "Progress Measurement Line", "parent"),
            ("Location Measurement Policy", None, None),
            ("Location Plan Standard", "Location Plan Standard Unit", "parent"),
            ("Location Unit Exception", "Location Unit Exception Line", "parent"),
            ("Stage Plan Revision", "Stage Plan Revision Line", "parent"),
            ("BOQ Quantity Revision", None, None),
        ):
            names = sorted(self._owned.get(doctype, set()))
            if not names:
                continue
            if child_doctype:
                frappe.db.delete(child_doctype, {parent_filter: ["in", names]})
            frappe.db.delete(doctype, {"name": ["in", names]})
        unit_names = sorted(self._owned.get("Project Location", set()))
        if unit_names:
            frappe.db.delete(
                "Project Location Audit",
                {"project_location": ["in", unit_names]},
            )
        for doctype in (
            "Project Location Audit",
            "Project Location",
            "BOQ Item Stage",
            "BOQ Item",
            "BOQ Structure",
            "BOQ Header",
            "Project",
        ):
            names = sorted(self._owned.get(doctype, set()))
            if names:
                frappe.db.delete(doctype, {"name": ["in", names]})
        ipc_child_tables = {
            "IPC Calculation": (
                "IPC Calculation Item",
                "IPC Measurement Snapshot",
                "IPC Financial Summary",
                "IPC Deduction Line",
                "IPC Invoice Link Audit",
            ),
            "IPC Contract Certificate": (
                "IPC Contract Certificate Member",
                "IPC Financial Summary",
                "IPC Deduction Line",
                "IPC Invoice Link Audit",
            ),
            "IPC Adjustment": (
                "IPC Adjustment Item",
                "IPC Financial Summary",
                "IPC Deduction Line",
            ),
        }
        for doctype, children in ipc_child_tables.items():
            names = sorted(self._owned.get(doctype, set()))
            if not names:
                continue
            for child in children:
                if frappe.db.table_exists(child):
                    frappe.db.delete(child, {"parent": ["in", names]})
            frappe.db.delete(doctype, {"name": ["in", names]})
        for doctype in (
            "Contract Commercial Profile",
            "Contract Quantity Tolerance Policy",
            "Retention Policy",
            "Advance Recovery Policy",
            "Customer",
        ):
            names = sorted(self._owned.get(doctype, set()))
            if names:
                frappe.db.delete(doctype, {"name": ["in", names]})
        for email in self._owned_users:
            contacts = frappe.get_all(
                "Contact",
                filters={"user": email, "email_id": email},
                pluck="name",
                limit_page_length=0,
            )
            if contacts:
                frappe.db.delete("Contact Email", {"parent": ["in", contacts], "email_id": email})
                frappe.db.delete("Contact", {"name": ["in", contacts], "user": email})
            for doctype, filters in (
                ("Comment", {"reference_doctype": "User", "reference_name": email}),
                ("Version", {"ref_doctype": "User", "docname": email}),
                ("DocShare", {"user": email, "share_name": email}),
                ("Notification Type Preference", {"parent": email}),
                ("Notification Settings", {"name": email}),
                ("Permission Log", {"for_doctype": "User", "for_document": email}),
                ("Access Log", {"user": email}),
                ("Activity Log", {"user": email}),
                ("Sessions", {"user": email}),
                ("User Permission", {"user": email}),
                ("User Scope Context", {"user": email}),
                ("Has Role", {"parent": email}),
                ("User Email", {"parent": email}),
                ("DefaultValue", {"parent": email}),
                ("User Social Login", {"parent": email}),
                ("Block Module", {"parent": email}),
                ("User Role Profile", {"parent": email}),
                ("User Session Display", {"parent": email}),
            ):
                if frappe.db.table_exists(doctype):
                    frappe.db.delete(doctype, filters)
            try:
                frappe.db.sql("DELETE FROM `__Auth` WHERE name=%s", (email,))
            except Exception:
                pass
            frappe.db.delete("User", {"name": email})

    def _cleanup_committed_fixture(self):
        if not getattr(self, "_setup_touched", False):
            return
        frappe.set_user("Administrator")
        cleanup_error = None
        try:
            self._delete_owned_records()
        except Exception as exc:
            cleanup_error = exc
            try:
                frappe.db.rollback()
            except Exception:
                pass
        finally:
            try:
                self._restore_changed_flags()
            finally:
                try:
                    access.clear_request_cache()
                    frappe.clear_cache()
                finally:
                    try:
                        if self._committed or self._setup_touched:
                            frappe.db.commit()
                    except Exception:
                        try:
                            frappe.db.rollback()
                        except Exception:
                            pass
                        if cleanup_error is None:
                            raise
        if cleanup_error is not None:
            raise cleanup_error

    def test_t13_same_unit_concurrent_stale_basis_blocks_one_winner(self):
        first = self._submitted_sheet("SA-001", "40.00")
        second = self._submitted_sheet("SA-001", "45.00")
        results, errors = self._run_parallel_accepts([first, second])
        self.assertEqual(len(results), 1, (results, errors))
        self.assertEqual(len(errors), 1, (results, errors))
        self.assertIn("Stale Cumulative", errors[0][2])
        self.assertEqual(
            frappe.db.count("Progress Measurement", {"name": ["in", [first, second]], "status": "Accepted"}),
            1,
        )
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item Stage", self.stage, "measured_executed_qty"),
            90.0 + 10.0 if results[0][0] == first else 90.0 + 15.0,
            places=2,
        )

    def test_t13_distinct_units_concurrent_accept_both_succeed_once(self):
        first = self._submitted_sheet("SA-001", "40.00")
        second = self._submitted_sheet("SA-002", "55.00")
        results, errors = self._run_parallel_accepts([first, second])
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item Stage", self.stage, "measured_executed_qty"),
            115.0,
            places=2,
        )
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item", self.item.name, "quantity_executed"),
            115.0,
            places=2,
        )
        self.assertEqual(
            frappe.db.count(
                "Progress Measurement",
                {"name": ["in", [first, second]], "status": "Accepted"},
            ),
            2,
        )

    def test_t13_late_acceptance_preserves_prior_cutoff_snapshot_and_ipc_guard(self):
        cutoff = self.timeline["cutoff"]
        next_cutoff = self.timeline["next_cutoff"]
        frappe.set_user("Administrator")
        access.clear_request_cache()
        before = pm_api.get_accepted_progress_as_of(self.header, cutoff)
        before_item = next(row for row in before["items"] if row["boq_item"] == self.item.name)
        self.assertAlmostEqual(before_item["cum_accepted_measured_qty"], 90.0, places=2)
        self.assertAlmostEqual(before_item["late_accepted_qty"], 0.0, places=2)
        self.assertEqual(before["late_activity"], [])
        before_matrix = matrix_api.get_location_matrix(
            self.project, self.header, self.item.name, measurement_date=cutoff
        )
        self.assertEqual(before_matrix["subtotal"]["accepted_total_qty"], "90.00")

        late = self._submitted_sheet("SA-001", "40.00", date_value=cutoff)
        self._as("qs")
        pm_api.accept_progress_measurement(late)
        frappe.db.commit()
        frappe.set_user("Administrator")
        access.clear_request_cache()

        after = pm_api.get_accepted_progress_as_of(self.header, cutoff)
        after_item = next(row for row in after["items"] if row["boq_item"] == self.item.name)
        self.assertAlmostEqual(after_item["cum_accepted_measured_qty"], 90.0, places=2)
        self.assertAlmostEqual(after_item["late_accepted_qty"], 10.0, places=2)
        self.assertTrue(after["late_activity"])
        self.assertEqual(len(after["late_activity"]), 1)
        self.assertEqual(after["late_activity"][0]["progress_measurement"], late)
        self.assertAlmostEqual(after["late_activity"][0]["period_qty_delta"], 10.0, places=2)
        after_matrix = matrix_api.get_location_matrix(
            self.project, self.header, self.item.name, measurement_date=cutoff
        )
        self.assertEqual(after_matrix["subtotal"]["accepted_total_qty"], "90.00")
        after_row = next(row for row in after_matrix["rows"] if row["name"] == self.units["SA-001"])
        self.assertEqual(after_row["accepted_total_qty"], "30.00")
        self.assertEqual(after_row["cells"][self.stage]["entered_value_raw"], "30.00")

        next_snapshot = pm_api.get_accepted_progress_as_of(self.header, next_cutoff)
        next_item = next(row for row in next_snapshot["items"] if row["boq_item"] == self.item.name)
        self.assertAlmostEqual(next_item["cum_accepted_measured_qty"], 100.0, places=2)
        self.assertAlmostEqual(next_item["late_accepted_qty"], 0.0, places=2)
        self.assertEqual(next_snapshot["late_activity"], [])
        next_matrix = matrix_api.get_location_matrix(
            self.project, self.header, self.item.name, measurement_date=next_cutoff
        )
        self.assertEqual(next_matrix["subtotal"]["accepted_total_qty"], "100.00")
        next_row = next(row for row in next_matrix["rows"] if row["name"] == self.units["SA-001"])
        self.assertEqual(next_row["accepted_total_qty"], "40.00")
        self.assertEqual(next_row["cells"][self.stage]["previous_accepted_qty"], "30.00")
        self.assertEqual(next_row["cells"][self.stage]["entered_value_raw"], "40.00")
        self.assertEqual(next_row["cells"][self.stage]["actual_new_delta"], "10.00")
        # F4: governed cutoff handoff now reads the same immutable unit evidence.
        handoff = handoff_service.get_ipc_handoff_snapshot(self.header, cutoff)
        handoff_item = next(row for row in handoff["items"] if row["boq_item"] == self.item.name)
        self.assertAlmostEqual(float(handoff_item["cum_accepted_measured_qty"]), 90.0, places=2)
        self.assertAlmostEqual(float(handoff_item["late_accepted_qty"]), 10.0, places=2)
        unit_nodes = {
            node["project_location"]: node
            for node in handoff_item["evidence_nodes"]
            if node.get("project_location")
        }
        self.assertAlmostEqual(
            float(unit_nodes[self.units["SA-001"]]["cum_accepted_measured_qty"]), 30.0, places=2
        )
        self.assertAlmostEqual(float(unit_nodes[self.units["SA-001"]]["late_accepted_qty"]), 10.0, places=2)
        self.assertEqual(unit_nodes[self.units["SA-001"]]["location_code_snapshot"], "SA-001")
        late_line_names = [line.name for line in frappe.get_doc("Progress Measurement", late).lines]
        self.assertTrue(late_line_names)
        for line_name in late_line_names:
            self.assertNotIn(line_name, handoff["included_pm_line_ids"])

    # -- FD-21 F4 two-connection stale-snapshot coverage (gated; owned cleanup) --

    def _f4_setup_two_connection_ipc(self, *, mutate_after_prepare):
        from construction.services import ipc_service

        frappe.set_user("Administrator")
        old_ipc_flag = frappe.db.get_single_value("Construction Settings", "enable_ipc_certification")
        frappe.db.set_single_value("Construction Settings", "enable_ipc_certification", 1)

        def _restore_ipc_flag():
            frappe.set_user("Administrator")
            current = frappe.db.get_single_value("Construction Settings", "enable_ipc_certification")
            if str(current) != str(old_ipc_flag):
                frappe.db.set_single_value(
                    "Construction Settings",
                    "enable_ipc_certification",
                    0 if old_ipc_flag in (None, "") else old_ipc_flag,
                )
                frappe.db.commit()

        self.addCleanup(_restore_ipc_flag)
        self.users["finance"] = self._make_user(
            "finance", ["Accountant", "Accounts Manager"], qs_project=True
        )
        customer_name = f"_FD21 F4C Customer {self.suffix}"
        customer = self._insert_owned(
            frappe.get_doc(
                {
                    "doctype": "Customer",
                    "customer_name": customer_name,
                    "customer_group": frappe.db.get_value("Customer Group", {}, "name")
                    or "All Customer Groups",
                    "territory": frappe.db.get_value("Territory", {}, "name") or "All Territories",
                }
            )
        )
        profile = self._insert_owned(
            frappe.get_doc(
                {
                    "doctype": "Contract Commercial Profile",
                    "boq_header": self.header,
                    "project": self.project,
                    "contract_reference": f"CTR-F4C-{self.suffix}",
                    "company": self.company,
                    "customer": customer.name,
                    "currency": frappe.db.get_value("Company", self.company, "default_currency") or "EGP",
                    "contract_type": "Government Direct (Indicative BOQ)",
                    "deduction_mode": "none",
                    "prices_include_vat": 0,
                    "vat_rate_pct": "0",
                    "vat_withholding_applies": 0,
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "effective_from": frappe.utils.nowdate(),
                    "ipc_numbering_policy": "IPC-{boq_header}-{###}",
                }
            )
        )
        tolerance = self._insert_owned(
            frappe.get_doc(
                {
                    "doctype": "Contract Quantity Tolerance Policy",
                    "boq_header": self.header,
                    "project": self.project,
                    "commercial_profile": profile.name,
                    "tolerance_reference_qty": "Original Tender Qty",
                    "increase_tolerance_pct": "25",
                    "decrease_tolerance_pct": "25",
                    "vo_attention_threshold": "25",
                    "rate_treatment_within_tolerance": "Contract Rate Unchanged",
                    "rate_treatment_beyond_tolerance": "Require Approved Revised Rate / VO",
                    "effective_date": frappe.utils.nowdate(),
                }
            )
        )
        profile.quantity_tolerance_policy = tolerance.name
        profile.save(ignore_permissions=True)
        self._as("finance")
        ipc_service.activate_commercial_profile(profile.name, finance_review=True)
        self._as("qs")
        opening = ipc_service.create_opening_baseline_ipc(
            self.header,
            self.timeline["history_date"],
            items_payload=[{"boq_item": self.item.name, "current_certified_cum_qty": 90}],
        )
        self._track("IPC Calculation", opening.name)
        self._as("finance")
        ipc_service.verify_opening_baseline_finance(opening.name)
        self._as("contracts")
        ipc_service.lock_opening_baseline_ipc(opening.name)
        # E04 period movement (40/55/18 against 30/40/20 openings => 113).
        self._as("site")
        sheet = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": self.header,
                "measurement_type": "Regular Period",
                "measurement_date": self.timeline["next_cutoff"],
                "period_cutoff_date": self.timeline["next_cutoff"],
                "lines": [
                    {
                        "boq_item": self.item.name,
                        "boq_item_stage": self.stage,
                        "project_location": self.units["SA-001"],
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "40.00",
                    },
                    {
                        "boq_item": self.item.name,
                        "boq_item_stage": self.stage,
                        "project_location": self.units["SA-002"],
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "55.00",
                    },
                    {
                        "boq_item": self.item.name,
                        "boq_item_stage": self.stage,
                        "project_location": self.units["SA-003"],
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "18.00",
                    },
                ],
            }
        ).insert()
        self._track("Progress Measurement", sheet.name)
        pm_api.submit_progress_measurement(sheet.name)
        self._as("qs")
        accepted = pm_api.accept_progress_measurement(sheet.name)
        self.assertTrue(accepted["success"])
        frappe.set_user("Administrator")
        frappe.db.set_value(
            "Progress Measurement",
            sheet.name,
            "qs_accepted_on",
            f"{self.timeline['next_cutoff']} 10:00:00",
            update_modified=False,
        )
        self._as("qs")
        ipc = ipc_service.prepare_ipc_calculation(
            self.header,
            self.timeline["history_date"],
            self.timeline["next_cutoff"],
            cutoff_date=self.timeline["next_cutoff"],
        )
        self._track("IPC Calculation", ipc.name)
        frappe.db.commit()
        return ipc.name

    def _f4_run_stale_connection_submit(self, ipc_name, mutation):
        from construction.services import ipc_service

        site = frappe.local.site
        sites_path = getattr(frappe.local, "sites_path", None) or os.path.dirname(frappe.get_site_path())
        ready = threading.Event()
        proceed = threading.Event()
        errors: list[tuple[str, str]] = []
        submitted: list[str] = []

        def worker():
            frappe.init(site=site, sites_path=sites_path)
            frappe.connect(set_admin_as_user=False)
            try:
                frappe.set_user(self.users["qs"])
                access.clear_request_cache()
                if hasattr(frappe.local, "role_permissions"):
                    frappe.local.role_permissions = {}
                if hasattr(frappe.local, "user_permissions"):
                    frappe.local.user_permissions = {}
                frappe.db.sql("SET SESSION innodb_lock_wait_timeout = 15")
                frappe.db.rollback()
                # Establish an older REPEATABLE READ snapshot before the main connection mutates.
                frappe.get_doc("IPC Calculation", ipc_name)
                location_evidence.governance_state(self.header)
                pm_api.get_accepted_progress_as_of(self.header, self.timeline["next_cutoff"])
                ready.set()
                if not proceed.wait(30):
                    raise RuntimeError("main connection did not proceed")
                try:
                    ipc_service.submit_ipc_for_certification(ipc_name)
                    frappe.db.commit()
                    submitted.append(ipc_name)
                except Exception as exc:
                    frappe.db.rollback()
                    errors.append((type(exc).__name__, str(exc)))
            except Exception as exc:
                try:
                    frappe.db.rollback()
                except Exception:
                    pass
                errors.append(("worker-setup", f"{type(exc).__name__}: {exc}"))
            finally:
                try:
                    frappe.db.rollback()
                except Exception:
                    pass
                try:
                    frappe.destroy()
                except Exception:
                    pass

        thread = threading.Thread(target=worker)
        thread.start()
        self.assertTrue(ready.wait(45), "worker connection did not reach snapshot barrier")
        mutation()
        frappe.db.commit()
        proceed.set()
        thread.join(timeout=90)
        self.assertFalse(thread.is_alive(), "stale-snapshot worker did not finish")
        return submitted, errors

    def test_f4_two_connection_stale_snapshot_rejects_new_measurement(self):
        from construction.services import ipc_service

        cutoff = self.timeline["next_cutoff"]
        ipc_name = self._f4_setup_two_connection_ipc(mutate_after_prepare=False)

        def _add_measurement():
            # Use site/qs flow so accepted movement contributes to the same cutoff.
            self._as("site")
            mutation_sheet = frappe.get_doc(
                {
                    "doctype": "Progress Measurement",
                    "project": self.project,
                    "boq_header": self.header,
                    "measurement_type": "Regular Period",
                    "measurement_date": cutoff,
                    "period_cutoff_date": cutoff,
                    "lines": [
                        {
                            "boq_item": self.item.name,
                            "boq_item_stage": self.stage,
                            "project_location": self.units["SA-001"],
                            "entry_mode": "Incremental",
                            "entered_value_raw": "1.00",
                        }
                    ],
                }
            ).insert()
            self._track("Progress Measurement", mutation_sheet.name)
            pm_api.submit_progress_measurement(mutation_sheet.name)
            self._as("qs")
            pm_api.accept_progress_measurement(mutation_sheet.name)

        submitted, errors = self._f4_run_stale_connection_submit(ipc_name, _add_measurement)
        self.assertEqual(submitted, [])
        self.assertEqual(len(errors), 1, errors)
        self.assertTrue(
            any(
                word in errors[0][1].lower() for word in ("changed", "refresh", "reconcil", "stale", "tamper")
            ),
            errors,
        )
        frappe.set_user("Administrator")
        self.assertEqual(frappe.db.get_value("IPC Calculation", ipc_name, "status"), "Draft")

    def test_f4_two_connection_stale_snapshot_rejects_child_draft_tamper(self):
        cutoff = self.timeline["next_cutoff"]
        ipc_name = self._f4_setup_two_connection_ipc(mutate_after_prepare=True)

        def _tamper_child():
            frappe.set_user("Administrator")
            item_name = frappe.db.get_value(
                "IPC Calculation Item",
                {"parent": ipc_name, "boq_item": self.item.name},
                "name",
            )
            frappe.db.set_value(
                "IPC Calculation Item",
                item_name,
                "accepted_measured_cum_qty",
                "113.01",
                update_modified=False,
            )

        submitted, errors = self._f4_run_stale_connection_submit(ipc_name, _tamper_child)
        self.assertEqual(submitted, [])
        self.assertEqual(len(errors), 1, errors)
        self.assertTrue(
            any(word in errors[0][1].lower() for word in ("113", "tamper", "reconcil", "changed")),
            errors,
        )
        frappe.set_user("Administrator")
        self.assertEqual(frappe.db.get_value("IPC Calculation", ipc_name, "status"), "Draft")
