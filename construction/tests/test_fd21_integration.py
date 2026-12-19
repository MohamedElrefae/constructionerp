"""FD-21 F1 database integration cases (gated; never part of offline evidence).

These cases exercise real document permission hooks, two MariaDB connections,
schema/index installation and committed rollback behavior. They are gated behind
``FD21_RUN_INTEGRATION=1`` so an ordinary app-suite run cannot touch live data
by accident. Run only on an authorized disposable test site:

    FD21_RUN_INTEGRATION=1 bench --site <test-site> run-tests \
        --app construction --module construction.tests.test_fd21_integration

Fixtures are unique per test instance. Cleanup removes exactly the records this
case owns (tracked header/user/location names) instead of project-wide deletes,
so a reused project or unrelated Contract Commercial Profile rows are never
touched. Scope Context is enabled and populated for the test users rather than
switched off, and the permission counts are asserted against native
``frappe.has_permission`` decisions as well as list results.
"""

from __future__ import annotations

import contextlib
import copy
import csv
import io
import json
import os
import time
import unittest
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from construction.api import location_matrix_api as matrix_api
from construction.api import location_plan_api as plan_api
from construction.api import progress_measurement_api as pm_api
from construction.api import project_location_api as api
from construction.construction.doctype.project_location.project_location import ProjectLocation
from construction.services import ipc_handoff as handoff_service
from construction.services import ipc_service, location_ipc_evidence
from construction.services import location_measurement_policy as policy_service
from construction.services import location_plans as plan_service
from construction.services import progress_measurement as pm_service
from construction.services import project_location_access as access
from construction.services import project_locations as service
from construction.tests.fd21_test_support import build_fixture_timeline

RUN_INTEGRATION = os.environ.get("FD21_RUN_INTEGRATION") == "1"
FIXTURE_PREFIX = "_FD21 F1"


@unittest.skipUnless(
    RUN_INTEGRATION,
    "FD-21 F1 database integration is gated; set FD21_RUN_INTEGRATION=1 on an authorized test site.",
)
class TestFD21ProjectLocations(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not frappe.conf.get("allow_tests"):
            raise unittest.SkipTest("allow_tests is required for FD-21 database integration")

    # -- fixtures ---------------------------------------------------------

    def setUp(self):
        frappe.set_user("Administrator")
        self._reset_permission_caches()
        self.suffix = frappe.generate_hash(length=8)
        self._committed = False
        self._owned_locations: set[str] = set()
        self._owned_headers: list[str] = []
        self._owned_users: list[str] = []
        self._owned_permission_ids: set[str] = set()
        self._owned_scope_rows: list[str] = []
        self.addCleanup(self._cleanup_owned)

        self.company = frappe.db.get_value(
            "Company", {"company_name": "_Test Company"}, "name"
        ) or frappe.db.get_value("Company", {}, "name")
        if not self.company:
            raise unittest.SkipTest("FD-21 integration needs a Company fixture")
        self.currency = frappe.db.get_value("Company", self.company, "default_currency")

        self.old_site_flag = frappe.db.get_single_value("Construction Settings", "enable_project_locations")
        self.old_scope_flag = frappe.db.get_single_value("Construction Settings", "enable_scope_context")
        frappe.db.set_single_value("Construction Settings", "enable_project_locations", 1)
        # Exercise the real scope boundary; do not switch it off for the tests.
        frappe.db.set_single_value("Construction Settings", "enable_scope_context", 1)

        self.project = (
            frappe.get_doc(
                {
                    "doctype": "Project",
                    "project_name": f"{FIXTURE_PREFIX} {self.suffix}",
                    "company": self.company,
                    "naming_series": "PROJ-.####",
                }
            )
            .insert(ignore_permissions=True)
            .name
        )
        self.headers = {
            "SA": self._make_header("SA", 72),
            "TA": self._make_header("TA", 9),
            "TB": self._make_header("TB", 10),
        }
        self.users: dict[str, str] = {}
        for key, roles in (
            ("site_a", ["Site Engineer"]),
            ("site_b", ["Site Engineer"]),
            ("qs", ["QS Engineer"]),
            ("pm", ["Project Manager"]),
        ):
            self.users[key] = self._make_user(key, roles)

    def _make_header(self, model, expected):
        name = (
            frappe.get_doc(
                {
                    "doctype": "BOQ Header",
                    "title": f"{FIXTURE_PREFIX} {model} {self.suffix}",
                    "project": self.project,
                    "status": "Draft",
                    "boq_type": "Tender",
                    "contract_mode": "Private Fixed BOQ",
                    "physical_unit_roster_enabled": 1,
                    "expected_physical_unit_count": expected,
                }
            )
            .insert(ignore_permissions=True)
            .name
        )
        self._owned_headers.append(name)
        return name

    def _make_user(self, key, roles):
        email = f"fd21-{key}-{self.suffix}@example.invalid"
        frappe.get_doc(
            {
                "doctype": "User",
                "email": email,
                "first_name": f"FD21 {key}",
                "send_welcome_email": 0,
                "user_type": "System User",
                "roles": [{"role": role} for role in roles],
            }
        ).insert(ignore_permissions=True)
        self._owned_users.append(email)
        scope = (
            frappe.get_doc(
                {
                    "doctype": "User Scope Context",
                    "user": email,
                    "company": self.company,
                    "project": self.project,
                }
            )
            .insert(ignore_permissions=True)
            .name
        )
        self._owned_scope_rows.append(scope)
        return email

    def _cleanup_owned(self):
        frappe.set_user("Administrator")
        locations = sorted(self._owned_locations)
        if locations:
            frappe.db.delete("Project Location Audit", {"project_location": ["in", locations]})
            frappe.db.delete(
                "Version",
                {"ref_doctype": "Project Location", "docname": ["in", locations]},
            )
            frappe.db.delete("Project Location", {"name": ["in", locations]})
        if self._owned_headers:
            # Safety net: these headers are exclusively owned by this test, so
            # any remaining unit rows belong to it as well (still not a
            # project-wide delete).
            remaining = frappe.get_all(
                "Project Location",
                filters={"boq_header": ["in", self._owned_headers]},
                pluck="name",
                limit_page_length=0,
            )
            if remaining:
                frappe.db.delete("Version", {"ref_doctype": "Project Location", "docname": ["in", remaining]})
                frappe.db.delete("Project Location", {"name": ["in", remaining]})
            frappe.db.delete("Project Location Audit", {"boq_header": ["in", self._owned_headers]})
            frappe.db.delete(
                "Version",
                {"ref_doctype": "BOQ Header", "docname": ["in", self._owned_headers]},
            )
        frappe.db.delete("Version", {"ref_doctype": "Project", "docname": self.project})
        # Keep the IDs of revoked grants as well. The SA-only negative
        # control removes a grant before teardown, but its log survives.
        if self._owned_permission_ids:
            frappe.db.delete(
                "Permission Log",
                {
                    "for_doctype": "User Permission",
                    "for_document": ["in", sorted(self._owned_permission_ids)],
                },
            )
        for email in self._owned_users:
            contacts = frappe.get_all(
                "Contact", filters={"user": email, "email_id": email}, pluck="name", limit_page_length=0
            )
            if contacts:
                frappe.db.delete("Contact Email", {"parent": ["in", contacts], "email_id": email})
                frappe.db.delete("Contact", {"name": ["in", contacts], "user": email})
            # Exact per-user cleanup, including the child/default rows the User
            # controller creates and the Access/Activity logs written by export
            # and login-adjacent paths. Never a site-wide delete.
            for doctype, filters in (
                ("Comment", {"reference_doctype": "User", "reference_name": email}),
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
            frappe.db.delete("User", {"name": email})
        if self._owned_headers:
            frappe.db.delete("BOQ Header", {"name": ["in", self._owned_headers]})
        frappe.db.delete("Project", {"name": self.project})
        frappe.db.set_single_value(
            "Construction Settings", "enable_project_locations", self.old_site_flag or 0
        )
        frappe.db.set_single_value("Construction Settings", "enable_scope_context", self.old_scope_flag or 0)
        if self._committed:
            frappe.db.commit()

    def _commit_roster(self, model, count):
        frappe.db.set_value("BOQ Header", self.headers[model], "expected_physical_unit_count", count)
        preview = api.preview_generate_locations(
            project=self.project,
            boq_header=self.headers[model],
            prefix=model,
            start_number=1,
            end_number=count,
            code_padding=3,
        )
        self.assertEqual(preview["counts"]["conflicts"], 0, preview["conflicts"])
        result = api.commit_generate_locations(preview["preview_token"])
        self._owned_locations.update(result["ids"])
        return preview, result

    def _grant_units(self, user, names):
        for name in names:
            grant = frappe.get_doc(
                {
                    "doctype": "User Permission",
                    "user": self.users[user],
                    "allow": "Project Location",
                    "for_value": name,
                }
            ).insert(ignore_permissions=True)
            self._owned_permission_ids.add(grant.name)
        frappe.clear_cache(user=self.users[user])

    def _grant_header(self, user, header):
        grant = frappe.get_doc(
            {
                "doctype": "User Permission",
                "user": self.users[user],
                "allow": "BOQ Header",
                "for_value": header,
            }
        ).insert(ignore_permissions=True)
        self._owned_permission_ids.add(grant.name)
        frappe.clear_cache(user=self.users[user])

    def _desk_count(self, doctype, filters):
        """The same permission-aware count the Desk list uses."""
        from frappe.desk import reportview

        previous = frappe.local.form_dict
        try:
            frappe.local.form_dict = frappe._dict(doctype=doctype, filters=filters)
            return reportview.get_count()
        finally:
            frappe.local.form_dict = previous

    def _link_values(self, filters, txt=""):
        from frappe.desk.search import search_link

        rows = search_link(
            "Project Location",
            txt=txt,
            filters=filters,
            page_length=200,
        )
        return {row.get("value") for row in rows if row.get("value")}

    def _export_data(self, doctype, fields, filters):
        """Real report-view export path; ``as_list`` mirrors the Desk endpoint."""
        from frappe.desk import reportview

        form = frappe._dict(
            doctype=doctype,
            fields=list(fields),
            filters=filters,
            file_format_type="CSV",
            title=f"FD21 T03-A {doctype}",
            as_list=True,
        )
        _title, _extension, content = reportview._export_query(form, {}, populate_response=False)
        text = content.decode("utf-8") if isinstance(content, bytes) else str(content)
        rows = [row for row in csv.reader(io.StringIO(text)) if any(cell.strip() for cell in row)]
        return rows[0] if rows else [], rows[1:]

    def _as(self, user):
        frappe.set_user(self.users[user])
        self._reset_permission_caches()

    def _reset_permission_caches(self):
        frappe.clear_cache(user=frappe.session.user)
        for attr in ("_boq_perm_scope_dims", "_fd21_location_access_cache"):
            if hasattr(frappe.local, attr):
                delattr(frappe.local, attr)
        if hasattr(frappe.local, "role_permissions"):
            frappe.local.role_permissions = {}
        if hasattr(frappe.local, "user_permissions"):
            frappe.local.user_permissions = {}

    @contextlib.contextmanager
    def _second_session(self, user):
        """Swap to an independent connection while keeping the same actor.

        ``frappe.connect`` defaults to switching the session to Administrator,
        which would erase the actor binding of the preview. Create the second
        connection once with that side effect disabled, then switch explicitly.
        """
        if self._secondary_connection is None:
            primary = frappe.local.db
            frappe.connect(set_admin_as_user=False)
            self._secondary_connection = frappe.local.db
            frappe.local.db = primary
            self.addCleanup(self._rollback_connections)
        runner = self._primary_connection
        previous_user = frappe.session.user
        frappe.local.db = self._secondary_connection
        frappe.set_user(user)
        self._reset_permission_caches()
        try:
            yield
        finally:
            try:
                # The contention case lowers this bound; restore the session
                # default before the connection is reused by other tests.
                frappe.db.sql("SET SESSION innodb_lock_wait_timeout = 50")
            except Exception:
                pass
            frappe.local.db = runner
            frappe.set_user(previous_user)
            self._reset_permission_caches()

    # -- T01 --------------------------------------------------------------

    def test_t01_a_b_generate_91_and_retry_adds_zero(self):
        ebs_before = frappe.db.count("Execution Breakdown Node", {"project": self.project})
        total = 0
        for model, count in (("SA", 72), ("TA", 9), ("TB", 10)):
            preview, result = self._commit_roster(model, count)
            self.assertEqual(result["created"], count)
            total += count
            retry = api.commit_generate_locations(preview["preview_token"])
            self.assertEqual(retry["created"], 0)
            self.assertTrue(retry["already_applied"])
            again = api.preview_generate_locations(
                project=self.project,
                boq_header=self.headers[model],
                prefix=model,
                start_number=1,
                end_number=count,
            )
            self.assertEqual(again["counts"]["to_create"], 0)
            self.assertEqual(again["counts"]["unchanged"], count)
        self.assertEqual(total, 91)
        self.assertEqual(
            frappe.db.count("Project Location", {"project": self.project, "status": "Active"}), 91
        )
        self.assertEqual(frappe.db.count("Execution Breakdown Node", {"project": self.project}), ebs_before)

    def test_t01_c_synchronized_two_sessions_only_one_batch(self):
        """Two independent sessions race on the same project lock; one batch wins.

        The primary connection commits its fixture set first so the secondary
        connection can see it, then keeps its roster batch transaction open. The
        secondary (same authorized Project Manager, separate preview) must wait
        for the project lock and time out within a bounded interval. After the
        winner commits, the same preview retries as an already-applied no-op.
        """
        args = dict(
            project=self.project,
            boq_header=self.headers["SA"],
            prefix="SA",
            start_number=1,
            end_number=72,
        )
        # The second connection must see the project/header/flag fixture.
        frappe.db.commit()
        self._committed = True
        self._as("pm")
        first = api.preview_generate_locations(**args)
        second = api.preview_generate_locations(**args)
        # The preview token is deterministically bound to actor + project +
        # canonical input + roster fingerprint, so two previews of the same
        # roster by the same actor are the *same* server-bound preview. The
        # two independent database sessions still race on the commit locks.
        self.assertEqual(first["preview_token"], second["preview_token"])

        winner = api.commit_generate_locations(first["preview_token"])
        self.assertEqual(winner["created"], 72)
        self._owned_locations.update(winner["ids"])
        # Primary still holds the project/location locks and has not committed.

        try:
            with self._second_session(self.users["pm"]):
                frappe.db.sql("SET SESSION innodb_lock_wait_timeout = 3")
                started = time.monotonic()
                with self.assertRaises(frappe.QueryTimeoutError):
                    api.commit_generate_locations(second["preview_token"])
                elapsed = time.monotonic() - started
                self.assertGreaterEqual(elapsed, 1.0)
                self.assertLess(elapsed, 20)
                frappe.db.rollback()
        finally:
            # Release the winner's locks and make its batch visible to the
            # contender's fresh transaction.
            with self.primary_connection():
                frappe.db.commit()
                self._committed = True

        with self._second_session(self.users["pm"]):
            frappe.db.rollback()
            retry = api.commit_generate_locations(second["preview_token"])
            self.assertEqual(retry["created"], 0)
            self.assertTrue(retry["already_applied"])
            frappe.db.rollback()

        with self.primary_connection():
            self.assertEqual(
                frappe.db.count(
                    "Project Location",
                    {"project": self.project, "boq_header": self.headers["SA"]},
                ),
                72,
            )
            self.assertEqual(
                frappe.db.sql(
                    "SELECT normalized_location_code, COUNT(*) FROM `tabProject Location` "
                    "WHERE project=%s GROUP BY normalized_location_code HAVING COUNT(*) > 1",
                    (self.project,),
                ),
                (),
            )

    def test_t01_d_mid_batch_failure_rolls_back_whole_batch(self):
        preview = api.preview_generate_locations(
            project=self.project,
            boq_header=self.headers["SA"],
            prefix="SA",
            start_number=1,
            end_number=72,
        )
        original = ProjectLocation.validate

        def failing_validate(self):
            if (self.location_code or "").endswith("-030"):
                raise frappe.ValidationError("forced FD-21 batch failure")
            return original(self)

        with patch.object(ProjectLocation, "validate", failing_validate):
            with self.assertRaises(frappe.ValidationError):
                api.commit_generate_locations(preview["preview_token"])
        frappe.db.rollback()
        self.assertEqual(frappe.db.count("Project Location", {"project": self.project}), 0)

    def test_t01_e_stale_preview_is_refused(self):
        preview = api.preview_generate_locations(
            project=self.project,
            boq_header=self.headers["SA"],
            prefix="SA",
            start_number=1,
            end_number=72,
        )
        # Simulate another governed roster writer (a direct insert is refused).
        with service.governed_roster_insert(self.project, [self.headers["SA"]]):
            interloper = (
                frappe.get_doc(
                    {
                        "doctype": "Project Location",
                        "project": self.project,
                        "boq_header": self.headers["SA"],
                        "location_code": "SA-999",
                        "title_en": "Interloper",
                        "title_ar": "Interloper",
                    }
                )
                .insert(ignore_permissions=True)
                .name
            )
        self._owned_locations.add(interloper)
        with self.assertRaises(frappe.ValidationError):
            api.commit_generate_locations(preview["preview_token"])
        self.assertEqual(frappe.db.count("Project Location", {"project": self.project}), 1)

    # -- T02 --------------------------------------------------------------

    def test_t02_a_duplicate_normalized_codes_are_rejected(self):
        preview = api.preview_import_locations(
            project=self.project,
            default_boq_header=self.headers["SA"],
            file_format="csv",
            content="location_code,boq_header\nSA-001,{}\n sa-001 ,{}\n".format(
                self.headers["SA"], self.headers["TA"]
            ),
        )
        reasons = {conflict["reason"] for conflict in preview["conflicts"]}
        self.assertIn("duplicate_input", reasons)
        with self.assertRaises(frappe.ValidationError):
            api.commit_import_locations(preview["preview_token"])
        self.assertEqual(frappe.db.count("Project Location", {"project": self.project}), 0)

    def test_t02_a_cross_project_unit_is_rejected(self):
        other_project = (
            frappe.get_doc(
                {
                    "doctype": "Project",
                    "project_name": f"{FIXTURE_PREFIX} Other {self.suffix}",
                    "company": self.company,
                    "naming_series": "PROJ-.####",
                }
            )
            .insert(ignore_permissions=True)
            .name
        )
        other_header = (
            frappe.get_doc(
                {
                    "doctype": "BOQ Header",
                    "title": f"{FIXTURE_PREFIX} Other {self.suffix}",
                    "project": other_project,
                    "status": "Draft",
                    "boq_type": "Tender",
                    "physical_unit_roster_enabled": 1,
                    "expected_physical_unit_count": 1,
                }
            )
            .insert(ignore_permissions=True)
            .name
        )
        self.addCleanup(lambda: frappe.db.delete("BOQ Header", {"name": other_header}))
        self.addCleanup(lambda: frappe.db.delete("Project", {"name": other_project}))
        preview = api.preview_import_locations(
            project=self.project,
            default_boq_header=self.headers["SA"],
            file_format="json",
            content=json.dumps([{"location_code": "SA-001", "boq_header": other_header}]),
        )
        self.assertTrue(preview["conflicts"])
        self.assertEqual(preview["conflicts"][0]["reason"], "wrong_project_or_header")

    def test_t02_b_labels_keep_name_and_write_history(self):
        _, result = self._commit_roster("SA", 2)
        name = result["ids"][0]
        updated = api.update_location_labels(
            name,
            title_en="Villa 101",
            title_ar="فيلا 101",
            actual_villa_no="101",
            reason="Owner labels",
        )
        self.assertTrue(updated["updated"])
        self.assertEqual(frappe.db.get_value("Project Location", name, "name"), name)
        self.assertEqual(frappe.db.get_value("Project Location", name, "normalized_location_code"), "sa-001")
        audits = frappe.get_all(
            "Project Location Audit",
            filters={"project_location": name},
            fields=["action", "fieldname", "old_value", "new_value"],
            limit_page_length=0,
        )
        self.assertTrue(any(row["action"] == "Label Updated" for row in audits))
        # Frappe suppresses Version rows whenever frappe.in_test is true
        # (Document._save defaults ignore_version=frappe.in_test), so a test-run
        # Version assertion would be environment-dependent. The DocType opts
        # into change tracking and the production Version row is verified by the
        # pilot's non-test-mode label edit instead.
        self.assertTrue(frappe.get_meta("Project Location").track_changes)

    def test_t02_c_cross_project_and_referenced_moves_are_rejected(self):
        _, result = self._commit_roster("SA", 1)
        name = result["ids"][0]
        doc = frappe.get_doc("Project Location", name)
        other_project = frappe.get_doc(
            {
                "doctype": "Project",
                "project_name": f"{FIXTURE_PREFIX} Move {self.suffix}",
                "company": self.company,
                "naming_series": "PROJ-.####",
            }
        ).insert(ignore_permissions=True)
        self.addCleanup(lambda: frappe.db.delete("Project", {"name": other_project.name}))
        doc.project = other_project.name
        with self.assertRaises(frappe.ValidationError):
            doc.save()
        service.mark_location_referenced(name, reason="accepted work")
        with self.assertRaises(frappe.ValidationError):
            api.correct_unused_location(name, location_code="SA-777", reason="typo")
        doc = frappe.get_doc("Project Location", name)
        doc.boq_header = self.headers["TA"]
        with self.assertRaises(frappe.ValidationError):
            doc.save()

    def test_t02_d_physical_count_is_independent_of_commercial_multiplier(self):
        header = self.headers["SA"]
        profile = (
            frappe.get_doc(
                {
                    "doctype": "Contract Commercial Profile",
                    "boq_header": header,
                    "project": self.project,
                    "company": self.company,
                    "currency": self.currency,
                    "contract_type": "Private Fixed BOQ",
                    "deduction_mode": "none",
                    "deduction_calculation_mode": "Manual Verified Summary",
                    "approval_state": "Draft",
                    "unit_count": 1,
                }
            )
            .insert(ignore_permissions=True)
            .name
        )
        self.addCleanup(lambda: frappe.db.delete("Contract Commercial Profile", {"name": profile}))
        self.assertEqual(frappe.db.get_value("Contract Commercial Profile", profile, "unit_count"), 1)
        self.assertEqual(frappe.db.get_value("BOQ Header", header, "expected_physical_unit_count"), 72)
        self.assertEqual(frappe.db.get_value("BOQ Header", header, "physical_unit_roster_enabled"), 1)

    # -- T03 --------------------------------------------------------------

    def test_t03_a_scoped_visibility_counts_search_and_native_permissions(self):
        for model, count in (("SA", 72), ("TA", 9), ("TB", 10)):
            self._commit_roster(model, count)
        sa_names = frappe.get_all(
            "Project Location",
            filters={"boq_header": self.headers["SA"]},
            pluck="name",
            order_by="location_code asc",
            limit_page_length=0,
        )
        hidden = sa_names[60]
        self._grant_units("site_a", sa_names[:20])
        self._grant_units("site_b", sa_names[:52])
        # Restricted Site Engineer, project-wide QS, project-wide PM.
        sa_expectations = {"site_a": 20, "site_b": 52, "qs": 72, "pm": 72}
        project_expectations = {"site_a": 20, "site_b": 52, "qs": 91, "pm": 91}
        for user, expected in sa_expectations.items():
            self._as(user)
            self.assertEqual(
                len(
                    frappe.get_list(
                        "Project Location",
                        filters={"project": self.project, "boq_header": self.headers["SA"]},
                        pluck="name",
                        limit_page_length=0,
                    )
                ),
                expected,
                user,
            )
            self.assertEqual(
                len(
                    frappe.get_list(
                        "Project Location",
                        filters={"project": self.project},
                        pluck="name",
                        limit_page_length=0,
                    )
                ),
                project_expectations[user],
                user,
            )
            self.assertEqual(api.list_locations(self.project, self.headers["SA"])["total"], expected)
            # Native document permission agrees with the list/query boundary.
            visible_name = sa_names[0]
            self.assertTrue(
                frappe.has_permission("Project Location", "read", doc=visible_name, user=self.users[user]),
                user,
            )
            self.assertEqual(
                frappe.has_permission("Project Location", "read", doc=hidden, user=self.users[user]),
                user in ("qs", "pm"),
                user,
            )
        frappe.set_user("Administrator")

    def test_t03_a_sa_only_qs_unfiltered_boundary_and_denials(self):
        """T03-A open proof: a QS restricted to SA only, without fake filters.

        Two genuine grants are exercised independently: a native ``BOQ Header``
        User Permission for SA, and explicit ``Project Location`` User
        Permissions for all 72 SA units. The project-wide QS and PM remain the
        positive controls at 91. No ``boq_header`` filter is passed on the
        unfiltered project listing/count/Link/export/audit checks.
        """
        for model, count in (("SA", 72), ("TA", 9), ("TB", 10)):
            self._commit_roster(model, count)
        sa_names = sorted(
            frappe.get_all(
                "Project Location",
                filters={"boq_header": self.headers["SA"]},
                pluck="name",
                limit_page_length=0,
            )
        )
        ta_names = sorted(
            frappe.get_all(
                "Project Location",
                filters={"boq_header": self.headers["TA"]},
                pluck="name",
                limit_page_length=0,
            )
        )
        tb_names = sorted(
            frappe.get_all(
                "Project Location",
                filters={"boq_header": self.headers["TB"]},
                pluck="name",
                limit_page_length=0,
            )
        )
        self.users["qs_sa_header"] = self._make_user("qs_sa_header", ["QS Engineer"])
        self.users["qs_sa_ploc"] = self._make_user("qs_sa_ploc", ["QS Engineer"])
        self._grant_header("qs_sa_header", self.headers["SA"])
        self._grant_units("qs_sa_ploc", sa_names)
        frappe.db.commit()
        self._committed = True

        def project_names():
            return frappe.get_list(
                "Project Location",
                filters={"project": self.project},
                pluck="name",
                limit_page_length=0,
            )

        def header_names(model):
            return frappe.get_list(
                "Project Location",
                filters={"project": self.project, "boq_header": self.headers[model]},
                pluck="name",
                limit_page_length=0,
            )

        # Controls: the same role/scope without a villa grant sees all 91.
        for user in ("qs", "pm"):
            self._as(user)
            self.assertEqual(len(project_names()), 91, user)
            self.assertEqual(self._desk_count("Project Location", {"project": self.project}), 91, user)
            self.assertEqual(len(header_names("SA")), 72, user)

        for user, reason in (
            ("qs_sa_header", "full_header"),
            ("qs_sa_ploc", "assigned_all_units"),
        ):
            self._as(user)
            self.assertEqual(len(project_names()), 72, user)
            self.assertEqual(set(project_names()), set(sa_names), user)
            self.assertEqual(self._desk_count("Project Location", {"project": self.project}), 72, user)
            self.assertEqual(len(header_names("SA")), 72, user)
            self.assertEqual(header_names("TA"), [], user)
            self.assertEqual(header_names("TB"), [], user)
            self.assertTrue(
                all(frappe.has_permission("Project Location", "read", doc=name) for name in sa_names),
                user,
            )
            self.assertFalse(
                any(
                    frappe.has_permission("Project Location", "read", doc=name)
                    for name in ta_names + tb_names
                ),
                user,
            )
            self.assertEqual(
                len(frappe.get_list("Project Location", filters={}, pluck="name", limit_page_length=0)),
                72,
                user,
            )
            self.assertEqual(
                self._desk_count(
                    "Project Location",
                    {"project": self.project, "boq_header": self.headers["TA"]},
                ),
                0,
                user,
            )
            self.assertEqual(
                self._desk_count(
                    "Project Location",
                    {"project": self.project, "boq_header": self.headers["TB"]},
                ),
                0,
                user,
            )
            self.assertEqual(self._link_values({"project": self.project}), set(sa_names), user)
            self.assertEqual(
                self._link_values({"project": self.project, "boq_header": self.headers["TA"]}),
                set(),
                user,
            )
            for code in (
                frappe.db.get_value("Project Location", ta_names[0], "location_code"),
                frappe.db.get_value("Project Location", tb_names[0], "location_code"),
            ):
                self.assertEqual(self._link_values({"project": self.project}, txt=code), set(), user)
            export_fields = ["name", "location_code", "boq_header"]
            _header, export = self._export_data("Project Location", export_fields, {"project": self.project})
            self.assertEqual(len(export), 72, user)
            boq_index = export_fields.index("boq_header") + 1  # first column is Sr
            self.assertEqual({row[boq_index] for row in export}, {self.headers["SA"]}, user)
            audits = frappe.get_list(
                "Project Location Audit",
                filters={"project": self.project},
                fields=["project_location", "boq_header"],
                limit_page_length=0,
            )
            self.assertEqual(len({row["project_location"] for row in audits}), 72, user)
            self.assertEqual({row["boq_header"] for row in audits}, {self.headers["SA"]}, user)
            self.assertEqual(
                frappe.get_list(
                    "Project Location Audit",
                    filters={"project": self.project, "boq_header": self.headers["TA"]},
                    pluck="name",
                    limit_page_length=0,
                ),
                [],
                user,
            )
            _ta_header, ta_export = self._export_data(
                "Project Location",
                export_fields,
                {"project": self.project, "boq_header": self.headers["TA"]},
            )
            self.assertEqual(ta_export, [], user)
            _ta_audit_header, ta_audit_export = self._export_data(
                "Project Location Audit",
                ["name", "project_location", "boq_header", "action"],
                {"project": self.project, "boq_header": self.headers["TA"]},
            )
            self.assertEqual(ta_audit_export, [], user)
            self.assertEqual(api.list_locations(self.project, self.headers["SA"])["total"], 72, user)
            self.assertEqual(
                api.list_locations(
                    self.project,
                    self.headers["SA"],
                    query=frappe.db.get_value("Project Location", ta_names[0], "location_code"),
                )["total"],
                0,
                user,
            )
            self.assertTrue(api.list_location_history(sa_names[0]), user)
            with self.assertRaises(frappe.PermissionError):
                api.list_locations(self.project, self.headers["TA"])
            with self.assertRaises(frappe.PermissionError):
                api.get_location_state(self.project, self.headers["TB"])
            with self.assertRaises(frappe.PermissionError):
                api.list_location_history(ta_names[0])
            frappe.get_doc("Project Location", sa_names[0], check_permission="read")
            for name in (ta_names[0], tb_names[0]):
                with self.assertRaises(frappe.PermissionError):
                    frappe.get_doc("Project Location", name, check_permission="read")
                audit_name = frappe.db.get_value("Project Location Audit", {"project_location": name}, "name")
                with self.assertRaises(frappe.PermissionError):
                    frappe.get_doc("Project Location Audit", audit_name, check_permission="read")
            # A native header grant restricts the header master; a villa-only
            # grant keeps the FD21-REV-03 QS header read scope while still
            # denying every TA/TB villa row above.
            self.assertEqual(
                frappe.has_permission("BOQ Header", "read", doc=self.headers["TA"]),
                user == "qs_sa_ploc",
                user,
            )
            access.clear_request_cache()
            resolved = access.resolve_location_access(
                self.project, self.headers["SA"], "read", self.users[user]
            )
            self.assertTrue(resolved["allowed"] and resolved["full_header"], user)
            self.assertEqual(resolved["reason"], reason, user)
            resolved_ta = access.resolve_location_access(
                self.project, self.headers["TA"], "read", self.users[user]
            )
            self.assertFalse(resolved_ta["allowed"], user)

        # Negative control: the native header grant itself creates the 72
        # boundary; removing it returns the actor to the project-wide 91.
        self._as("qs_sa_header")
        self.assertEqual(len(project_names()), 72)
        frappe.set_user("Administrator")
        frappe.db.delete(
            "User Permission",
            {
                "user": self.users["qs_sa_header"],
                "allow": "BOQ Header",
                "for_value": self.headers["SA"],
            },
        )
        frappe.db.commit()
        self._as("qs_sa_header")
        self.assertEqual(len(project_names()), 91)
        frappe.set_user("Administrator")
        self._grant_header("qs_sa_header", self.headers["SA"])
        frappe.db.commit()
        self._as("qs_sa_header")
        self.assertEqual(len(project_names()), 72)
        frappe.set_user("Administrator")

    def test_t03_b_hidden_unit_direct_api_is_denied_without_leak(self):
        _, result = self._commit_roster("SA", 25)
        hidden = result["ids"][-1]
        self._grant_units("site_a", sorted(result["ids"])[:20])
        self._as("site_a")
        with self.assertRaises(frappe.PermissionError) as ctx:
            api.update_location_labels(hidden, title_en="Leak")
        self.assertNotIn(hidden, str(ctx.exception))
        hidden_code = frappe.db.get_value("Project Location", hidden, "location_code")
        listing = api.list_locations(self.project, self.headers["SA"], query=hidden_code)
        self.assertEqual(listing["total"], 0)
        with self.assertRaises(frappe.PermissionError):
            api.list_location_history(hidden)
        frappe.set_user("Administrator")

    def test_t03_c_deactivate_referenced_unit_preserves_history(self):
        _, result = self._commit_roster("SA", 2)
        name = result["ids"][0]
        service.mark_location_referenced(name, reason="accepted work")
        self.assertEqual(api.deactivate_project_location(name, reason="handover")["status"], "Inactive")
        self.assertEqual(frappe.db.get_value("Project Location", name, "status"), "Inactive")
        self.assertEqual(frappe.db.get_value("Project Location", name, "is_referenced"), 1)
        history = api.list_location_history(name)
        self.assertTrue(any(row["action"] == "Referenced" for row in history))
        with self.assertRaises(frappe.ValidationError):
            frappe.delete_doc("Project Location", name, ignore_permissions=True)
        reuse = api.preview_generate_locations(
            project=self.project,
            boq_header=self.headers["SA"],
            prefix="SA",
            start_number=1,
            end_number=1,
        )
        self.assertEqual(reuse["counts"]["to_create"], 0)
        self.assertEqual(reuse["conflicts"][0]["reason"], "identity_mismatch")
        frappe.db.set_value("BOQ Header", self.headers["SA"], "physical_unit_roster_enabled", 0)
        with self.assertRaises(frappe.ValidationError):
            service.assert_new_location_work_allowed(self.project, self.headers["SA"])

    def test_t03_d_wrong_model_selection_is_rejected(self):
        _, result = self._commit_roster("SA", 1)
        sa_name = result["ids"][0]
        with self.assertRaises(frappe.ValidationError):
            service.assert_unit_matches_header(sa_name, self.headers["TA"])

    def test_t03_e_disable_flag_on_legacy_header_keeps_aggregate_behavior(self):
        frappe.db.set_single_value("Construction Settings", "enable_project_locations", 0)
        state = service.resolve_location_operating_state(self.project, self.headers["SA"])
        self.assertEqual(state["state"], "disabled")
        self.assertEqual(frappe.db.count("Project Location", {"project": self.project}), 0)
        self.assertTrue(service.assert_aggregate_fallback_allowed(self.project, self.headers["SA"]))
        self.assertEqual(
            frappe.db.get_value("BOQ Header", self.headers["SA"], "expected_physical_unit_count"),
            72,
        )

    def test_t03_f_suspend_after_use_blocks_writes_but_not_reads(self):
        _, result = self._commit_roster("SA", 3)
        name = result["ids"][0]
        service.mark_location_referenced(name, reason="accepted work")
        frappe.db.set_value("BOQ Header", self.headers["SA"], "physical_unit_roster_enabled", 0)
        state = service.resolve_location_operating_state(self.project, self.headers["SA"])
        self.assertEqual(state["state"], "suspended")
        with self.assertRaises(frappe.ValidationError):
            api.preview_generate_locations(
                project=self.project,
                boq_header=self.headers["SA"],
                prefix="SA",
                start_number=10,
                end_number=12,
            )
        with self.assertRaises(frappe.ValidationError):
            service.assert_new_location_work_allowed(self.project, self.headers["SA"])
        with self.assertRaises(frappe.ValidationError):
            service.assert_aggregate_fallback_allowed(self.project, self.headers["SA"])
        self._as("qs")
        self.assertEqual(
            len(
                frappe.get_list(
                    "Project Location",
                    filters={"boq_header": self.headers["SA"]},
                    pluck="name",
                    limit_page_length=0,
                )
            ),
            3,
        )
        frappe.set_user("Administrator")

    def test_t03_f_restricted_villa_never_appears_in_counts_or_errors(self):
        _, result = self._commit_roster("SA", 5)
        self._grant_units("site_a", sorted(result["ids"])[:2])
        self._as("site_a")
        listing = api.list_locations(self.project, self.headers["SA"])
        self.assertEqual(listing["total"], 2)
        self.assertEqual(len(listing["rows"]), 2)
        hidden_code = frappe.db.get_value("Project Location", result["ids"][-1], "location_code")
        with self.assertRaises(frappe.PermissionError):
            api.update_location_labels(result["ids"][-1], title_en="x")
        self.assertNotIn(hidden_code, frappe.as_json(listing))
        frappe.set_user("Administrator")

    # -- Direct-write governance ------------------------------------------

    def test_direct_insert_cannot_bypass_preview(self):
        with self.assertRaises(frappe.ValidationError):
            frappe.get_doc(
                {
                    "doctype": "Project Location",
                    "project": self.project,
                    "boq_header": self.headers["SA"],
                    "location_code": "SA-001",
                    "title_en": "Direct",
                    "title_ar": "Direct",
                }
            ).insert(ignore_permissions=True)
        self.assertEqual(frappe.db.count("Project Location", {"project": self.project}), 0)

    def test_expected_count_change_after_preview_refuses_confirmation(self):
        preview = api.preview_generate_locations(
            project=self.project,
            boq_header=self.headers["SA"],
            prefix="SA",
            start_number=1,
            end_number=2,
        )
        frappe.db.set_value("BOQ Header", self.headers["SA"], "expected_physical_unit_count", 3)
        with self.assertRaises(frappe.ValidationError):
            api.commit_generate_locations(preview["preview_token"])
        self.assertEqual(frappe.db.count("Project Location", {"project": self.project}), 0)

    def test_direct_status_and_identity_changes_require_governance(self):
        _, result = self._commit_roster("SA", 1)
        name = result["ids"][0]
        doc = frappe.get_doc("Project Location", name)
        doc.status = "Inactive"
        doc.deactivation_reason = "direct"
        with self.assertRaises(frappe.ValidationError):
            doc.save()
        self.assertEqual(frappe.db.get_value("Project Location", name, "status"), "Active")

        doc = frappe.get_doc("Project Location", name)
        doc.location_code = "SA-777"
        with self.assertRaises(frappe.ValidationError):
            doc.save()
        self.assertEqual(frappe.db.get_value("Project Location", name, "location_code"), "SA-001")

    def test_governed_identity_and_deactivation_require_reason(self):
        _, result = self._commit_roster("SA", 1)
        name = result["ids"][0]
        with self.assertRaises(frappe.ValidationError):
            api.correct_unused_location(name, location_code="SA-777")
        with self.assertRaises(frappe.ValidationError):
            api.deactivate_project_location(name)

    def test_t20_f5_native_reportview_scope_91_20_52_and_revocation_gated(self):
        """Gated future live native-path proof; never executed by offline runs."""
        for model, count in (("SA", 72), ("TA", 9), ("TB", 10)):
            self._commit_roster(model, count)
        sa_names = sorted(
            frappe.get_all(
                "Project Location",
                filters={"boq_header": self.headers["SA"]},
                pluck="name",
                limit_page_length=0,
            )
        )
        hidden = sa_names[-1]
        self._grant_units("site_a", sa_names[:20])
        self._grant_units("site_b", sa_names[20:72])
        for user, expected in (("site_a", 20), ("site_b", 52), ("qs", 72)):
            self._as(user)
            header, rows = self._export_data(
                "Project Location",
                ["name", "location_code", "boq_header"],
                {"project": self.project, "boq_header": self.headers["SA"]},
            )
            self.assertEqual(len(rows), expected, user)
            boq_index = ["name", "location_code", "boq_header"].index("boq_header") + 1
            self.assertTrue(all(row[boq_index] == self.headers["SA"] for row in rows), user)
            if expected < 72:
                forbidden = sa_names[-1] if user == "site_a" else sa_names[0]
                self.assertNotIn(forbidden, json.dumps(rows), user)
        # Revocation fails closed in the native report-view export.
        frappe.set_user("Administrator")
        frappe.db.delete(
            "User Permission",
            {"user": self.users["site_a"], "allow": "Project Location", "for_value": sa_names[0]},
        )
        self._as("site_a")
        _header, revoked_rows = self._export_data(
            "Project Location",
            ["name", "location_code", "boq_header"],
            {"project": self.project, "boq_header": self.headers["SA"]},
        )
        self.assertEqual(len(revoked_rows), 19)
        self.assertNotIn(sa_names[0], json.dumps(revoked_rows))
        frappe.set_user("Administrator")


# ---------------------------------------------------------------------------
# FD-21 F2 — shared standards, unit exceptions and atomic revisions
# ---------------------------------------------------------------------------


@unittest.skipUnless(
    RUN_INTEGRATION,
    "FD-21 F2 database integration is gated; set FD21_RUN_INTEGRATION=1 on an authorized test site.",
)
class TestFD21LocationPlans(IntegrationTestCase):
    """T04–T06 against real MariaDB locks, indexes and native revisions.

    Authored only; execute on an authorized disposable test site. The live
    pilot is out of scope for the F2 authorization.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not frappe.conf.get("allow_tests"):
            raise unittest.SkipTest("allow_tests is required for FD-21 database integration")

    def setUp(self):
        frappe.set_user("Administrator")
        access.clear_request_cache()
        self.suffix = frappe.generate_hash(length=8)
        self._series_before = {
            row["name"]: row["current"]
            for row in frappe.db.sql("SELECT name, current FROM tabSeries", as_dict=True)
        }
        self._settings_singles_before = [
            (row["field"], row["value"])
            for row in frappe.db.sql(
                "SELECT field, value FROM tabSingles WHERE doctype=%s",
                ("Construction Settings",),
                as_dict=True,
            )
        ]
        self._old_project_locations_flag = frappe.db.get_single_value(
            "Construction Settings", "enable_project_locations"
        )
        self._old_stage_plan_revisions_flag = frappe.db.get_single_value(
            "Construction Settings", "enable_stage_plan_revisions"
        )
        self._old_scope_context_flag = frappe.db.get_single_value(
            "Construction Settings", "enable_scope_context"
        )
        self._owned_f2_users = []
        self._committed_f2_fixture = False
        # Most F2 cases use one transaction. A committed fixture is used only
        # where the separate read-only authority snapshot must observe the
        # scoped non-admin actors; that cleanup is registered explicitly.
        self.addCleanup(self._rollback_fixture)
        self.company = frappe.db.get_value(
            "Company", {"company_name": "_Test Company"}, "name"
        ) or frappe.db.get_value("Company", {}, "name")
        if not self.company:
            raise unittest.SkipTest("FD-21 integration needs a Company fixture")
        self.currency = frappe.db.get_value("Company", self.company, "default_currency")
        frappe.db.set_single_value("Construction Settings", "enable_project_locations", 1)
        frappe.db.set_single_value("Construction Settings", "enable_stage_plan_revisions", 1)
        self.project = (
            frappe.get_doc(
                {
                    "doctype": "Project",
                    "project_name": f"_FD21 F2 {self.suffix}",
                    "company": self.company,
                    "naming_series": "PROJ-.####",
                }
            )
            .insert(ignore_permissions=True)
            .name
        )
        self.header = (
            frappe.get_doc(
                {
                    "doctype": "BOQ Header",
                    "title": f"_FD21 F2 SA {self.suffix}",
                    "project": self.project,
                    "status": "Draft",
                    "boq_type": "Contract",
                    "contract_mode": "Private Fixed BOQ",
                    "physical_unit_roster_enabled": 1,
                    "expected_physical_unit_count": 72,
                }
            )
            .insert(ignore_permissions=True)
            .name
        )
        self.structure = (
            frappe.get_doc(
                {
                    "doctype": "BOQ Structure",
                    "boq_header": self.header,
                    "title": f"_FD21 F2 Concrete {self.suffix}",
                    "is_group": 0,
                }
            )
            .insert(ignore_permissions=True)
            .name
        )
        self.item = frappe.get_doc("BOQ Item", {"structure": self.structure})
        self.item.quantity = 10080
        self.item.unit = frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos"
        self.item.has_stages = 1
        self.item.est_unit_cost = 910
        self.item.factor = 1
        self.item.contract_unit_price = 1300
        self.item.save(ignore_permissions=True)
        self.stages = {}
        for code, planned in (
            ("STG-FOUND", 2880),
            ("STG-GF-COL", 1440),
            ("STG-GF-SLAB", 2160),
            ("STG-FF-COL", 1440),
            ("STG-FF-SLAB", 2160),
        ):
            stage = (
                frappe.get_doc(
                    {
                        "doctype": "BOQ Item Stage",
                        "boq_item": self.item.name,
                        "boq_header": self.header,
                        "project": self.project,
                        "boq_structure": self.structure,
                        "stage_code": code,
                        "stage_name": code,
                        "stage_status": "Not Started",
                        "planned_qty": planned,
                        "measured_executed_qty": 0,
                        "certified_qty": 0,
                        "percent_complete": 0,
                    }
                )
                .insert(ignore_permissions=True)
                .name
            )
            self.stages[code] = stage
        from construction.services.quantity_revisions import create_lock_baseline

        header = frappe.get_doc("BOQ Header", self.header)
        for status in ("Pricing", "Frozen", "Locked"):
            header.reload()
            header.status = status
            header.save(ignore_permissions=True)
        create_lock_baseline(self.header)
        self.item.reload()
        preview = service.preview_generate_locations(
            project=self.project,
            boq_header=self.header,
            prefix="SA",
            start_number=1,
            end_number=72,
        )
        committed = service.commit_preview(preview["preview_token"])
        assert committed["created"] == 72
        self.units = {row["location_code"]: row["name"] for row in service.load_base_roster(self.project)}

    def _rollback_fixture(self):
        frappe.set_user("Administrator")
        frappe.db.rollback()
        access.clear_request_cache()

    def _standard(self, stage_code, qty, effective_date=None):
        doc = frappe.get_doc(
            {
                "doctype": "Location Plan Standard",
                "project": self.project,
                "company": self.company,
                "boq_header": self.header,
                "boq_item": self.item.name,
                "boq_item_stage": self.stages[stage_code],
                "standard_qty_per_unit": qty,
                "roster_mode": "All Active Units",
                "effective_date": effective_date or frappe.utils.nowdate(),
                "status": "Draft",
            }
        )
        doc.insert(ignore_permissions=True)
        return doc.name

    def _approve_all(self, effective_date=None):
        for code, qty in (
            ("STG-FOUND", "40.00"),
            ("STG-GF-COL", "20.00"),
            ("STG-GF-SLAB", "30.00"),
            ("STG-FF-COL", "20.00"),
            ("STG-FF-SLAB", "30.00"),
        ):
            plan_service.approve_location_plan_standard(
                self._standard(code, qty, effective_date=effective_date)
            )

    def _make_f2_user(self, key, roles):
        email = f"_fd21-f2-{key}-{self.suffix}@example.invalid"
        frappe.get_doc(
            {
                "doctype": "User",
                "email": email,
                "first_name": f"FD21 F2 {key}",
                "send_welcome_email": 0,
                "user_type": "System User",
                "roles": [{"role": role} for role in roles],
            }
        ).insert(ignore_permissions=True)
        frappe.get_doc(
            {
                "doctype": "User Scope Context",
                "user": email,
                "company": self.company,
                "project": self.project,
            }
        ).insert(ignore_permissions=True)
        self._owned_f2_users.append(email)
        frappe.clear_cache(user=email)
        return email

    def _commit_f2_fixture(self):
        if self._committed_f2_fixture:
            return
        self._committed_f2_fixture = True
        self.addCleanup(self._cleanup_committed_f2_fixture)
        frappe.db.commit()

    def _cleanup_committed_f2_fixture(self):
        """Remove only this test's committed synthetic fixture and side effects."""
        frappe.set_user("Administrator")
        try:
            project = self.project
            header = self.header
            item = self.item.name
            stage_names = list(self.stages.values())
            lue_names = frappe.get_all(
                "Location Unit Exception",
                filters={"boq_item": item},
                pluck="name",
                limit_page_length=0,
            )
            spr_names = frappe.get_all(
                "Stage Plan Revision",
                filters={"boq_item": item},
                pluck="name",
                limit_page_length=0,
            )
            standard_names = frappe.get_all(
                "Location Plan Standard",
                filters={"boq_item": item},
                pluck="name",
                limit_page_length=0,
            )
            qrev_names = frappe.get_all(
                "BOQ Quantity Revision",
                filters={"boq_item": item},
                pluck="name",
                limit_page_length=0,
            )
            unit_names = frappe.get_all(
                "Project Location",
                filters={"project": project},
                pluck="name",
                limit_page_length=0,
            )
            own_by_doctype = {
                "Project": [project],
                "BOQ Header": [header],
                "BOQ Structure": frappe.get_all(
                    "BOQ Structure",
                    filters={"boq_header": header},
                    pluck="name",
                    limit_page_length=0,
                ),
                "BOQ Item": frappe.get_all(
                    "BOQ Item",
                    filters={"boq_header": header},
                    pluck="name",
                    limit_page_length=0,
                ),
                "BOQ Item Stage": stage_names,
                "Location Plan Standard": standard_names,
                "Location Unit Exception": lue_names,
                "BOQ Quantity Revision": qrev_names,
                "Stage Plan Revision": spr_names,
                "Project Location": unit_names,
                "Project Location Audit": frappe.get_all(
                    "Project Location Audit",
                    filters={"project": project},
                    pluck="name",
                    limit_page_length=0,
                ),
            }
            for doctype, names in own_by_doctype.items():
                for name in names or []:
                    if frappe.db.table_exists("Version"):
                        frappe.db.delete("Version", {"ref_doctype": doctype, "docname": name})
                    if frappe.db.table_exists("Comment"):
                        frappe.db.delete("Comment", {"reference_doctype": doctype, "reference_name": name})
            if frappe.db.table_exists("Execution Mapping Audit"):
                for field in ("project", "boq_item"):
                    if frappe.db.has_column("Execution Mapping Audit", field):
                        frappe.db.delete(
                            "Execution Mapping Audit",
                            {field: project if field == "project" else item},
                        )
            if lue_names:
                frappe.db.delete("Location Unit Exception Line", {"parent": ["in", lue_names]})
                frappe.db.delete("Location Unit Exception", {"name": ["in", lue_names]})
            if spr_names:
                frappe.db.delete("Stage Plan Revision Line", {"parent": ["in", spr_names]})
                frappe.db.delete("Stage Plan Revision", {"name": ["in", spr_names]})
            if standard_names:
                frappe.db.delete("Location Plan Standard Unit", {"parent": ["in", standard_names]})
                frappe.db.delete("Location Plan Standard", {"name": ["in", standard_names]})
            frappe.db.delete("BOQ Quantity Revision", {"boq_item": item})
            if unit_names:
                frappe.db.delete("Project Location Audit", {"project": project})
                frappe.db.delete("Project Location", {"name": ["in", unit_names]})
            frappe.db.delete("BOQ Item Stage", {"boq_item": item})
            frappe.db.delete("BOQ Item", {"boq_header": header})
            frappe.db.delete("BOQ Structure", {"boq_header": header})
            frappe.db.delete("BOQ Header", {"name": header})
            frappe.db.delete("Project", {"name": project})
            for email in self._owned_f2_users:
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
            # Restore exact pre-test naming-series and Construction Settings
            # rows (flags and metadata) instead of leaving committed-test drift.
            current_series = {
                row["name"]: row["current"]
                for row in frappe.db.sql("SELECT name, current FROM tabSeries", as_dict=True)
            }
            for name, value in self._series_before.items():
                if name in current_series:
                    if str(current_series[name]) != str(value):
                        frappe.db.sql("UPDATE tabSeries SET current=%s WHERE name=%s", (value, name))
                else:
                    frappe.db.sql("INSERT INTO tabSeries (name, current) VALUES (%s, %s)", (name, value))
            for name in set(current_series) - set(self._series_before):
                frappe.db.sql("DELETE FROM tabSeries WHERE name=%s", (name,))
            frappe.db.sql("DELETE FROM tabSingles WHERE doctype=%s", ("Construction Settings",))
            for field, value in self._settings_singles_before:
                frappe.db.sql(
                    "INSERT INTO tabSingles (doctype, field, value) VALUES (%s, %s, %s)",
                    ("Construction Settings", field, value),
                )
            frappe.db.commit()
        finally:
            frappe.set_user("Administrator")
            access.clear_request_cache()
            frappe.clear_cache()

    def _set_f2_user(self, user):
        frappe.set_user(user)
        access.clear_request_cache()
        if hasattr(frappe.local, "role_permissions"):
            frappe.local.role_permissions = {}
        if hasattr(frappe.local, "user_permissions"):
            frappe.local.user_permissions = {}

    def _grant_location_read(self, user, names):
        for name in names:
            frappe.get_doc(
                {
                    "doctype": "User Permission",
                    "user": user,
                    "allow": "Project Location",
                    "for_value": name,
                }
            ).insert(ignore_permissions=True)
        frappe.clear_cache(user=user)

    def test_t04_e01_five_stages_360_cells_and_10080(self):
        self._approve_all()
        self.assertEqual(
            frappe.db.count("Location Plan Standard", {"boq_item": self.item.name, "status": "Approved"}),
            5,
        )
        stage_standards = {
            "STG-FOUND": "40.00",
            "STG-GF-COL": "20.00",
            "STG-GF-SLAB": "30.00",
            "STG-FF-COL": "20.00",
            "STG-FF-SLAB": "30.00",
        }
        fixture_standard_names = []
        for code, qty in stage_standards.items():
            standard = frappe.db.get_value(
                "Location Plan Standard",
                {
                    "boq_item": self.item.name,
                    "boq_item_stage": self.stages[code],
                    "status": "Approved",
                },
                ["name", "standard_qty_per_unit", "roster_mode"],
                as_dict=True,
            )
            self.assertEqual(standard["standard_qty_per_unit"], qty)
            self.assertEqual(standard["roster_mode"], "All Active Units")
            fixture_standard_names.append(standard["name"])
            self.assertEqual(
                frappe.db.count(
                    "Location Plan Standard Unit",
                    {"parent": standard["name"], "parenttype": "Location Plan Standard"},
                ),
                72,
            )
        cells = 0
        total_by_unit = {location: 0.0 for location in self.units.values()}
        for code, qty in stage_standards.items():
            for location in self.units.values():
                plan = plan_api.resolve_unit_effective_plan(
                    self.header, self.item.name, project_location=location, boq_item_stage=self.stages[code]
                )
                self.assertTrue(plan["applicable"])
                self.assertEqual(plan["standard_qty"], qty)
                self.assertEqual(plan["effective_qty"], qty)
                cells += 1
                total_by_unit[location] += float(qty)
        self.assertEqual(cells, 360)
        self.assertEqual(
            frappe.db.count(
                "Location Plan Standard Unit",
                {"parent": ["in", fixture_standard_names], "parenttype": "Location Plan Standard"},
            ),
            360,
        )
        self.assertTrue(all(abs(total - 140.00) < 1e-9 for total in total_by_unit.values()))
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item", self.item.name, "current_revised_qty"), 10080.0, places=2
        )
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item", self.item.name, "current_revised_value"), 13104000.0, places=2
        )
        self.assertAlmostEqual(
            frappe.db.sql(
                "SELECT COALESCE(SUM(planned_qty), 0) FROM `tabBOQ Item Stage` WHERE boq_item = %s",
                (self.item.name,),
            )[0][0],
            10080.0,
            places=2,
        )
        self.assertEqual(frappe.db.count("Execution Breakdown Node", {"project": self.project}), 0)

    def test_t05_e02_signed_exception_updates_aggregate_atomically(self):
        from datetime import date, timedelta

        today = frappe.utils.nowdate()
        yesterday = (date.fromisoformat(today) - timedelta(days=1)).isoformat()
        self._approve_all(effective_date=yesterday)
        created = plan_api.create_location_unit_exception(
            project=self.project,
            boq_header=self.header,
            boq_item=self.item.name,
            boq_item_stage=self.stages["STG-FOUND"],
            exception_type="Contractual Scope Change",
            effective_date=frappe.utils.nowdate(),
            reason="Signed owner instruction",
            lines=[
                {"project_location": self.units["SA-025"], "delta_qty": 15},
                {"project_location": self.units["SA-040"], "delta_qty": -10},
            ],
        )
        plan_api.approve_location_unit_exception(created["name"])
        result = plan_api.apply_location_unit_exception(created["name"])
        self.assertFalse(result["already_applied"])
        self.assertEqual(result["net_delta_qty"], "5.00")
        self.assertTrue(result["linked_quantity_revision"])
        self.assertTrue(result["linked_stage_plan_revision"])
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item", self.item.name, "current_revised_qty"), 10085.0, places=2
        )
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item", self.item.name, "current_revised_value"), 13110500.0, places=2
        )
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item Stage", self.stages["STG-FOUND"], "planned_qty"),
            2885.0,
            places=2,
        )
        # The linked native quantity revision is a real Approved document with
        # the signed delta and preserved item/header identity.
        quantity_revision = frappe.get_doc("BOQ Quantity Revision", result["linked_quantity_revision"])
        self.assertEqual(quantity_revision.status, "Approved")
        self.assertEqual(quantity_revision.boq_item, self.item.name)
        self.assertEqual(quantity_revision.boq_header, self.header)
        self.assertAlmostEqual(float(quantity_revision.previous_qty), 10080.0, places=2)
        self.assertAlmostEqual(float(quantity_revision.revised_qty), 10085.0, places=2)
        self.assertAlmostEqual(float(quantity_revision.delta_qty), 5.0, places=2)
        self.assertEqual(str(quantity_revision.effective_date), frappe.utils.nowdate())
        self.assertEqual(quantity_revision.revision_source_type, "Standalone Correction")
        # The linked native stage revision is Applied and moves only the target
        # stage while keeping all four other active stage lines intact.
        stage_revision = frappe.get_doc("Stage Plan Revision", result["linked_stage_plan_revision"])
        self.assertEqual(stage_revision.status, "Applied")
        self.assertEqual(stage_revision.boq_item, self.item.name)
        self.assertEqual(stage_revision.boq_header, self.header)
        self.assertEqual(stage_revision.triggering_revision, quantity_revision.name)
        self.assertAlmostEqual(float(stage_revision.target_total_qty), 10085.0, places=2)
        self.assertAlmostEqual(float(stage_revision.proposed_allocated_qty), 10085.0, places=2)
        line_by_stage = {line.boq_item_stage: line for line in stage_revision.lines}
        self.assertEqual(len(line_by_stage), 5)
        target_line = line_by_stage[self.stages["STG-FOUND"]]
        self.assertEqual(target_line.action, "Adjust Qty")
        self.assertAlmostEqual(float(target_line.previous_planned_qty), 2880.0, places=2)
        self.assertAlmostEqual(float(target_line.new_planned_qty), 2885.0, places=2)
        for code in ("STG-GF-COL", "STG-GF-SLAB", "STG-FF-COL", "STG-FF-SLAB"):
            line = line_by_stage[self.stages[code]]
            self.assertEqual(line.action, "Keep")
            self.assertAlmostEqual(float(line.previous_planned_qty), float(line.new_planned_qty), places=2)
        exception_row = frappe.get_doc("Location Unit Exception", created["name"])
        self.assertEqual(exception_row.status, "Applied")
        self.assertEqual(exception_row.linked_quantity_revision, quantity_revision.name)
        self.assertEqual(exception_row.linked_stage_plan_revision, stage_revision.name)
        # Standard quantities and all other stages/units remain unchanged.
        standards = frappe.get_all(
            "Location Plan Standard",
            filters={"boq_item": self.item.name, "status": "Approved"},
            fields=["standard_qty_per_unit", "boq_item_stage"],
            limit_page_length=0,
        )
        self.assertEqual(
            {row["boq_item_stage"]: row["standard_qty_per_unit"] for row in standards},
            {
                self.stages["STG-FOUND"]: "40.00",
                self.stages["STG-GF-COL"]: "20.00",
                self.stages["STG-GF-SLAB"]: "30.00",
                self.stages["STG-FF-COL"]: "20.00",
                self.stages["STG-FF-SLAB"]: "30.00",
            },
        )
        self.assertEqual(
            plan_api.resolve_unit_effective_plan(
                self.header,
                self.item.name,
                project_location=self.units["SA-025"],
                boq_item_stage=self.stages["STG-FOUND"],
            )["effective_qty"],
            "55.00",
        )
        self.assertEqual(
            plan_api.resolve_unit_effective_plan(
                self.header,
                self.item.name,
                project_location=self.units["SA-040"],
                boq_item_stage=self.stages["STG-FOUND"],
            )["effective_qty"],
            "30.00",
        )
        untouched = [location for code, location in self.units.items() if code not in ("SA-025", "SA-040")]
        self.assertEqual(len(untouched), 70)
        for location in untouched:
            self.assertEqual(
                plan_api.resolve_unit_effective_plan(
                    self.header,
                    self.item.name,
                    project_location=location,
                    boq_item_stage=self.stages["STG-FOUND"],
                )["effective_qty"],
                "40.00",
            )
        revised_value = frappe.db.get_value("BOQ Item", self.item.name, "current_revised_value")
        self.assertAlmostEqual(revised_value, 13110500.0, places=2)
        # History as-of: before the effective exception date the prior
        # aggregate 2880.00 and 40.00 plans are still reported.
        old_summary = plan_api.get_location_plan_summary(
            self.header,
            self.item.name,
            self.stages["STG-FOUND"],
            as_of_date=yesterday,
        )
        self.assertEqual(old_summary["aggregate_qty"], "2880.00")
        self.assertEqual(old_summary["total_qty"], "2880.00")
        self.assertTrue(old_summary["balanced"])
        self.assertEqual(
            plan_api.resolve_unit_effective_plan(
                self.header,
                self.item.name,
                project_location=self.units["SA-025"],
                boq_item_stage=self.stages["STG-FOUND"],
                as_of_date=yesterday,
            )["effective_qty"],
            "40.00",
        )
        new_summary = plan_api.get_location_plan_summary(
            self.header,
            self.item.name,
            self.stages["STG-FOUND"],
            as_of_date=today,
        )
        self.assertEqual(new_summary["aggregate_qty"], "2885.00")
        self.assertEqual(new_summary["total_qty"], "2885.00")
        self.assertTrue(new_summary["balanced"])

    def test_f2_plan_and_exception_documents_require_full_header_scope(self):
        import json

        self._approve_all()
        created = plan_api.create_location_unit_exception(
            project=self.project,
            boq_header=self.header,
            boq_item=self.item.name,
            boq_item_stage=self.stages["STG-FOUND"],
            exception_type="Zero-Net Redistribution",
            effective_date=frappe.utils.nowdate(),
            reason="Visibility fixture",
            lines=[
                {"project_location": self.units["SA-001"], "delta_qty": 5},
                {"project_location": self.units["SA-002"], "delta_qty": -5},
            ],
        )
        frappe.set_user("Administrator")
        standard_name = frappe.db.get_value(
            "Location Plan Standard",
            {"boq_item": self.item.name, "boq_item_stage": self.stages["STG-FOUND"]},
            "name",
        )
        hidden_name = self.units["SA-072"]
        hidden_marker = "_FD21 hidden label"
        frappe.db.set_value("Project Location", hidden_name, "title_en", hidden_marker)

        def _make_user(key, roles):
            email = f"_fd21-f2-{key}-{self.suffix}@example.invalid"
            frappe.get_doc(
                {
                    "doctype": "User",
                    "email": email,
                    "first_name": f"FD21 F2 {key}",
                    "send_welcome_email": 0,
                    "user_type": "System User",
                    "roles": [{"role": role} for role in roles],
                }
            ).insert(ignore_permissions=True)
            scope = frappe.get_doc(
                {
                    "doctype": "User Scope Context",
                    "user": email,
                    "company": self.company,
                    "project": self.project,
                }
            ).insert(ignore_permissions=True)

            return email, scope.name

        site_email, _site_scope = _make_user("site", ["Site Engineer"])
        qs_email, _qs_scope = _make_user("qs", ["QS Engineer"])
        for unit_name in ("SA-001", "SA-002"):
            frappe.get_doc(
                {
                    "doctype": "User Permission",
                    "user": site_email,
                    "allow": "Project Location",
                    "for_value": self.units[unit_name],
                }
            ).insert(ignore_permissions=True)
        frappe.clear_cache(user=site_email)
        frappe.clear_cache(user=qs_email)
        restricted_doc = frappe.get_doc("Location Unit Exception", created["name"], ignore_permissions=True)

        try:
            frappe.set_user(site_email)
            access.clear_request_cache()
            for doctype in ("Location Plan Standard", "Location Unit Exception"):
                self.assertEqual(
                    frappe.get_list(doctype, pluck="name", limit_page_length=0),
                    [],
                    doctype,
                )
                self.assertFalse(
                    frappe.has_permission(
                        doctype,
                        "read",
                        doc=standard_name if doctype == "Location Plan Standard" else created["name"],
                    )
                )
            for doctype, parent_doctype in (
                ("Location Plan Standard Unit", "Location Plan Standard"),
                ("Location Unit Exception Line", "Location Unit Exception"),
            ):
                # Native child-table list queries require the parent DocType;
                # the query condition keeps every hidden header/unit out.
                self.assertEqual(
                    frappe.get_list(
                        doctype,
                        pluck="name",
                        parent_doctype=parent_doctype,
                        limit_page_length=0,
                    ),
                    [],
                    doctype,
                )
                with self.assertRaises(frappe.PermissionError):
                    frappe.get_list(doctype, pluck="name", limit_page_length=0)
            with self.assertRaises(frappe.PermissionError):
                frappe.get_doc("Location Plan Standard", standard_name, check_permission="read")
            with self.assertRaises(frappe.PermissionError):
                frappe.get_doc("Location Unit Exception", created["name"], check_permission="read")
            summary = plan_api.get_location_plan_summary(
                self.header, self.item.name, self.stages["STG-FOUND"]
            )
            self.assertTrue(summary["visible_subtotal"])
            self.assertIsNone(summary["aggregate_qty"])
            self.assertIsNone(summary["variance_qty"])
            self.assertIsNone(summary["balanced"])
            self.assertEqual(len(summary["units"]), 2)
            serialized = json.dumps(summary)
            self.assertNotIn(hidden_name, serialized)
            self.assertNotIn(hidden_marker, serialized)
            for missing_or_hidden in (self.units["SA-072"], "PLOC-999999"):
                with self.assertRaises(frappe.PermissionError) as ctx:
                    plan_api.resolve_unit_effective_plan(
                        self.header,
                        self.item.name,
                        project_location=missing_or_hidden,
                        boq_item_stage=self.stages["STG-FOUND"],
                    )
                self.assertNotIn(missing_or_hidden, str(ctx.exception))
            with self.assertRaises(frappe.PermissionError):
                plan_service.assert_plan_full_header_access(self.project, self.header, site_email)
            # Exception preview must deny partial callers before reading labels.
            with self.assertRaises(frappe.PermissionError):
                plan_service.compute_exception_preview(restricted_doc)

            frappe.set_user(qs_email)
            access.clear_request_cache()
            self.assertEqual(
                len(frappe.get_list("Location Plan Standard", pluck="name", limit_page_length=0)),
                5,
            )
            self.assertEqual(
                len(frappe.get_list("Location Unit Exception", pluck="name", limit_page_length=0)),
                1,
            )
            self.assertTrue(frappe.has_permission("Location Plan Standard", "read", doc=standard_name))
            self.assertTrue(frappe.has_permission("Location Unit Exception", "read", doc=created["name"]))
            full_summary = plan_api.get_location_plan_summary(
                self.header, self.item.name, self.stages["STG-FOUND"]
            )
            self.assertEqual(full_summary["aggregate_qty"], "2880.00")
            self.assertEqual(len(full_summary["units"]), 72)
        finally:
            frappe.set_user("Administrator")
            frappe.db.set_value("Project Location", hidden_name, "title_en", "SA-072")
            access.clear_request_cache()

    def test_t06_zero_net_idempotent_retry_and_below_floor_stop(self):
        self._approve_all()
        before_qrev = frappe.db.count("BOQ Quantity Revision", {"boq_item": self.item.name})
        before_spr = frappe.db.count("Stage Plan Revision", {"boq_item": self.item.name})
        zero = plan_api.create_location_unit_exception(
            project=self.project,
            boq_header=self.header,
            boq_item=self.item.name,
            boq_item_stage=self.stages["STG-FOUND"],
            exception_type="Zero-Net Redistribution",
            effective_date=frappe.utils.nowdate(),
            reason="Reallocate within the approved total",
            lines=[
                {"project_location": self.units["SA-001"], "delta_qty": 10},
                {"project_location": self.units["SA-002"], "delta_qty": -10},
            ],
        )
        plan_api.approve_location_unit_exception(zero["name"])
        first = plan_api.apply_location_unit_exception(zero["name"])
        second = plan_api.apply_location_unit_exception(zero["name"])
        self.assertFalse(first["already_applied"])
        self.assertTrue(second["already_applied"])
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item", self.item.name, "current_revised_qty"), 10080.0, places=2
        )
        self.assertFalse(first["linked_quantity_revision"])
        self.assertFalse(first["linked_stage_plan_revision"])
        self.assertEqual(frappe.db.count("BOQ Quantity Revision", {"boq_item": self.item.name}), before_qrev)
        self.assertEqual(frappe.db.count("Stage Plan Revision", {"boq_item": self.item.name}), before_spr)
        zero_row = frappe.get_doc("Location Unit Exception", zero["name"])
        self.assertFalse(zero_row.linked_quantity_revision)
        self.assertFalse(zero_row.linked_stage_plan_revision)
        self.assertEqual(
            plan_api.resolve_unit_effective_plan(
                self.header,
                self.item.name,
                project_location=self.units["SA-001"],
                boq_item_stage=self.stages["STG-FOUND"],
            )["effective_qty"],
            "50.00",
        )
        self.assertEqual(
            plan_api.resolve_unit_effective_plan(
                self.header,
                self.item.name,
                project_location=self.units["SA-002"],
                boq_item_stage=self.stages["STG-FOUND"],
            )["effective_qty"],
            "30.00",
        )
        # A mismatched net is refused before any write at approval.
        bad_zero = plan_api.create_location_unit_exception(
            project=self.project,
            boq_header=self.header,
            boq_item=self.item.name,
            boq_item_stage=self.stages["STG-FOUND"],
            exception_type="Zero-Net Redistribution",
            effective_date=frappe.utils.nowdate(),
            reason="Invalid zero-net total",
            lines=[
                {"project_location": self.units["SA-005"], "delta_qty": 5},
                {"project_location": self.units["SA-006"], "delta_qty": -2},
            ],
        )
        with self.assertRaises(frappe.ValidationError):
            plan_api.approve_location_unit_exception(bad_zero["name"])
        bad_scope = plan_api.create_location_unit_exception(
            project=self.project,
            boq_header=self.header,
            boq_item=self.item.name,
            boq_item_stage=self.stages["STG-FOUND"],
            exception_type="Contractual Scope Change",
            effective_date=frappe.utils.nowdate(),
            reason="Invalid zero scope change",
            lines=[
                {"project_location": self.units["SA-007"], "delta_qty": 5},
                {"project_location": self.units["SA-008"], "delta_qty": -5},
            ],
        )
        with self.assertRaises(frappe.ValidationError):
            plan_api.approve_location_unit_exception(bad_scope["name"])
        # Legacy aggregate measured work with no F3 per-unit acceptance must
        # fail closed on a deduction rather than auto-dividing the aggregate.
        frappe.db.set_value("BOQ Item Stage", self.stages["STG-FOUND"], "measured_executed_qty", 500.0)
        deduct = plan_api.create_location_unit_exception(
            project=self.project,
            boq_header=self.header,
            boq_item=self.item.name,
            boq_item_stage=self.stages["STG-FOUND"],
            exception_type="Contractual Scope Change",
            effective_date=frappe.utils.nowdate(),
            reason="Deduction below existing work",
            lines=[{"project_location": self.units["SA-040"], "delta_qty": -10}],
        )
        plan_api.approve_location_unit_exception(deduct["name"])
        with self.assertRaises(frappe.ValidationError):
            plan_api.apply_location_unit_exception(deduct["name"])
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item", self.item.name, "current_revised_qty"), 10080.0, places=2
        )
        # Zero-net redistribution with a negative leg also fails closed while
        # aggregate measured work is unattributed.
        zero_deduct = plan_api.create_location_unit_exception(
            project=self.project,
            boq_header=self.header,
            boq_item=self.item.name,
            boq_item_stage=self.stages["STG-FOUND"],
            exception_type="Zero-Net Redistribution",
            effective_date=frappe.utils.nowdate(),
            reason="Zero-net with unattributed measured work",
            lines=[
                {"project_location": self.units["SA-003"], "delta_qty": 5},
                {"project_location": self.units["SA-004"], "delta_qty": -5},
            ],
        )
        plan_api.approve_location_unit_exception(zero_deduct["name"])
        with self.assertRaises(frappe.ValidationError):
            plan_api.apply_location_unit_exception(zero_deduct["name"])
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item", self.item.name, "current_revised_qty"), 10080.0, places=2
        )
        # Any certified aggregate exposure (stage or independent item cache)
        # blocks deductions because no reliable per-unit certification exists.
        frappe.db.set_value("BOQ Item Stage", self.stages["STG-FOUND"], "measured_executed_qty", 0.0)
        frappe.db.set_value("BOQ Item Stage", self.stages["STG-FOUND"], "certified_qty", 15.0)
        certified_deduct = plan_api.create_location_unit_exception(
            project=self.project,
            boq_header=self.header,
            boq_item=self.item.name,
            boq_item_stage=self.stages["STG-FOUND"],
            exception_type="Contractual Scope Change",
            effective_date=frappe.utils.nowdate(),
            reason="Deduction below certified stage work",
            lines=[{"project_location": self.units["SA-040"], "delta_qty": -10}],
        )
        plan_api.approve_location_unit_exception(certified_deduct["name"])
        with self.assertRaises(frappe.ValidationError):
            plan_api.apply_location_unit_exception(certified_deduct["name"])
        frappe.db.set_value("BOQ Item Stage", self.stages["STG-FOUND"], "certified_qty", 0.0)
        frappe.db.set_value("BOQ Item", self.item.name, "quantity_certified", 10.0)
        item_certified_deduct = plan_api.create_location_unit_exception(
            project=self.project,
            boq_header=self.header,
            boq_item=self.item.name,
            boq_item_stage=self.stages["STG-FOUND"],
            exception_type="Contractual Scope Change",
            effective_date=frappe.utils.nowdate(),
            reason="Deduction below certified item work",
            lines=[{"project_location": self.units["SA-040"], "delta_qty": -10}],
        )
        plan_api.approve_location_unit_exception(item_certified_deduct["name"])
        with self.assertRaises(frappe.ValidationError):
            plan_api.apply_location_unit_exception(item_certified_deduct["name"])
        frappe.db.set_value("BOQ Item", self.item.name, "quantity_certified", 0.0)
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item", self.item.name, "current_revised_qty"), 10080.0, places=2
        )
        self.assertEqual(
            frappe.db.get_value("BOQ Item Stage", self.stages["STG-FOUND"], "planned_qty"), 2880.0
        )

    def test_f2_history_as_of_superseded_and_frozen_roster(self):
        from datetime import date, timedelta

        self._approve_all()
        today = frappe.utils.nowdate()
        tomorrow = (date.fromisoformat(today) + timedelta(days=1)).isoformat()
        original = frappe.db.get_value(
            "Location Plan Standard",
            {
                "boq_item": self.item.name,
                "boq_item_stage": self.stages["STG-GF-COL"],
                "status": "Approved",
            },
            "name",
        )
        # Backdating a replacement to the existing effective date is refused.
        with self.assertRaises(frappe.ValidationError):
            plan_service.revise_location_plan_standard(original, effective_date=today)
        revised = plan_service.revise_location_plan_standard(original, effective_date=tomorrow)
        self.assertEqual(revised["revision_no"], 2)
        approved = plan_service.approve_location_plan_standard(revised["name"])
        self.assertEqual(approved["standard_qty"], "20.00")
        self.assertEqual(approved["superseded"], [original])
        self.assertEqual(frappe.db.get_value("Location Plan Standard", original, "status"), "Superseded")
        self.assertEqual(frappe.db.get_value("Location Plan Standard", revised["name"], "status"), "Approved")
        self.assertEqual(
            frappe.db.count(
                "Location Plan Standard Unit",
                {"parent": original, "parenttype": "Location Plan Standard"},
            ),
            72,
        )
        self.assertEqual(
            frappe.db.count(
                "Location Plan Standard Unit",
                {"parent": revised["name"], "parenttype": "Location Plan Standard"},
            ),
            72,
        )
        # As-of lookup selects the Superseded original before the new effective
        # date and the Approved replacement on/after it.
        as_of_today = plan_api.resolve_unit_effective_plan(
            self.header,
            self.item.name,
            project_location=self.units["SA-001"],
            boq_item_stage=self.stages["STG-GF-COL"],
            as_of_date=today,
        )
        self.assertEqual(as_of_today["standard_name"], original)
        self.assertEqual(as_of_today["effective_qty"], "20.00")
        as_of_tomorrow = plan_api.resolve_unit_effective_plan(
            self.header,
            self.item.name,
            project_location=self.units["SA-001"],
            boq_item_stage=self.stages["STG-GF-COL"],
            as_of_date=tomorrow,
        )
        self.assertEqual(as_of_tomorrow["standard_name"], revised["name"])
        self.assertEqual(as_of_tomorrow["effective_qty"], "20.00")
        # A unit added after approval never joins the frozen roster of either
        # the Superseded or the replacement standard.
        frappe.db.set_value("BOQ Header", self.header, "expected_physical_unit_count", 73)
        preview = service.preview_generate_locations(
            project=self.project,
            boq_header=self.header,
            prefix="SA",
            start_number=73,
            end_number=73,
        )
        self.assertEqual(preview["counts"]["conflicts"], 0, preview["conflicts"])
        committed = service.commit_preview(preview["preview_token"])
        self.assertEqual(committed["created"], 1)
        late_unit = committed["ids"][0]
        for standard_name, as_of in ((original, today), (revised["name"], tomorrow)):
            resolved = plan_api.resolve_unit_effective_plan(
                self.header,
                self.item.name,
                project_location=late_unit,
                boq_item_stage=self.stages["STG-GF-COL"],
                as_of_date=as_of,
            )
            self.assertFalse(resolved["applicable"])
            self.assertEqual(resolved["reason"], "not_in_roster")
            self.assertEqual(resolved["standard_name"], standard_name)
            summary = plan_api.get_location_plan_summary(
                self.header,
                self.item.name,
                self.stages["STG-GF-COL"],
                as_of_date=as_of,
            )
            self.assertEqual(summary["standard_name"], standard_name)
            self.assertEqual(len(summary["units"]), 72)
            self.assertEqual(summary["total_qty"], "1440.00")
            self.assertEqual(summary["aggregate_qty"], "1440.00")
            self.assertTrue(summary["balanced"])
            self.assertNotIn(late_unit, {row["project_location"] for row in summary["units"]})

    def test_f2_roles_scope_and_native_authority_boundaries(self):
        pm = self._make_f2_user("pm", ["Project Manager"])
        qs = self._make_f2_user("qs", ["QS Engineer"])
        contracts = self._make_f2_user("contracts", ["Contracts Manager"])
        owner = self._make_f2_user("owner", ["Construction Owner"])
        site = self._make_f2_user("site", ["Site Engineer"])
        self._grant_location_read(site, [self.units["SA-001"], self.units["SA-002"]])
        try:
            # Project Manager can create/approve the shared standards.
            self._set_f2_user(pm)
            self._approve_all()
            self.assertEqual(
                frappe.db.count(
                    "Location Plan Standard",
                    {"boq_item": self.item.name, "status": "Approved", "approved_by": pm},
                ),
                5,
            )
            # QS Engineer has full-header read but cannot approve a plan.
            draft = plan_service.revise_location_plan_standard(
                frappe.db.get_value(
                    "Location Plan Standard",
                    {
                        "boq_item": self.item.name,
                        "boq_item_stage": self.stages["STG-GF-COL"],
                        "status": "Approved",
                    },
                    "name",
                )
            )
            self._set_f2_user(qs)
            summary = plan_api.get_location_plan_summary(
                self.header, self.item.name, self.stages["STG-FOUND"]
            )
            self.assertFalse(summary["visible_subtotal"])
            self.assertTrue(summary["balanced"])
            self.assertEqual(summary["aggregate_qty"], "2880.00")
            with self.assertRaises(frappe.PermissionError):
                plan_service.approve_location_plan_standard(draft["name"])
            self.assertEqual(frappe.db.get_value("Location Plan Standard", draft["name"], "status"), "Draft")
            with self.assertRaises(frappe.PermissionError):
                plan_api.create_location_unit_exception(
                    project=self.project,
                    boq_header=self.header,
                    boq_item=self.item.name,
                    boq_item_stage=self.stages["STG-FOUND"],
                    exception_type="Zero-Net Redistribution",
                    effective_date=frappe.utils.nowdate(),
                    reason="QS must not create",
                    lines=[
                        {"project_location": self.units["SA-003"], "delta_qty": 1},
                        {"project_location": self.units["SA-004"], "delta_qty": -1},
                    ],
                )
            # Restricted Site Engineer sees only assigned villas and cannot
            # resolve/summarize hidden ones or govern plans.
            self._set_f2_user(site)
            partial = plan_api.get_location_plan_summary(
                self.header, self.item.name, self.stages["STG-FOUND"]
            )
            self.assertTrue(partial["visible_subtotal"])
            self.assertIsNone(partial["aggregate_qty"])
            self.assertIsNone(partial["variance_qty"])
            self.assertIsNone(partial["balanced"])
            self.assertEqual(len(partial["units"]), 2)
            self.assertEqual(
                plan_api.resolve_unit_effective_plan(
                    self.header,
                    self.item.name,
                    project_location=self.units["SA-001"],
                    boq_item_stage=self.stages["STG-FOUND"],
                )["effective_qty"],
                "40.00",
            )
            with self.assertRaises(frappe.PermissionError) as hidden_ctx:
                plan_api.resolve_unit_effective_plan(
                    self.header,
                    self.item.name,
                    project_location=self.units["SA-072"],
                    boq_item_stage=self.stages["STG-FOUND"],
                )
            self.assertNotIn(self.units["SA-072"], str(hidden_ctx.exception))
            with self.assertRaises(frappe.PermissionError):
                plan_api.approve_location_plan_standard(draft["name"])
            # Contracts Manager can approve/apply a zero-net redistribution but
            # cannot complete a contractual scope change without native revision
            # authority; no partial write may survive.
            self._set_f2_user(contracts)
            zero = plan_api.create_location_unit_exception(
                project=self.project,
                boq_header=self.header,
                boq_item=self.item.name,
                boq_item_stage=self.stages["STG-FOUND"],
                exception_type="Zero-Net Redistribution",
                effective_date=frappe.utils.nowdate(),
                reason="Contracts zero-net",
                lines=[
                    {"project_location": self.units["SA-009"], "delta_qty": 5},
                    {"project_location": self.units["SA-010"], "delta_qty": -5},
                ],
            )
            plan_api.approve_location_unit_exception(zero["name"])
            zero_result = plan_api.apply_location_unit_exception(zero["name"])
            self.assertEqual(zero_result["status"], "Applied")
            self.assertFalse(zero_result["linked_quantity_revision"])
            self.assertAlmostEqual(
                frappe.db.get_value("BOQ Item", self.item.name, "current_revised_qty"),
                10080.0,
                places=2,
            )
            before_qrev = frappe.db.count("BOQ Quantity Revision", {"boq_item": self.item.name})
            scope = plan_api.create_location_unit_exception(
                project=self.project,
                boq_header=self.header,
                boq_item=self.item.name,
                boq_item_stage=self.stages["STG-FOUND"],
                exception_type="Contractual Scope Change",
                effective_date=frappe.utils.nowdate(),
                reason="Contracts scope change",
                lines=[
                    {"project_location": self.units["SA-025"], "delta_qty": 15},
                    {"project_location": self.units["SA-040"], "delta_qty": -10},
                ],
            )
            plan_api.approve_location_unit_exception(scope["name"])
            with self.assertRaises(frappe.PermissionError):
                plan_api.apply_location_unit_exception(scope["name"])
            self.assertEqual(
                frappe.db.get_value("Location Unit Exception", scope["name"], "status"), "Approved"
            )
            self.assertFalse(
                frappe.db.get_value("Location Unit Exception", scope["name"], "linked_quantity_revision")
            )
            self.assertEqual(
                frappe.db.count("BOQ Quantity Revision", {"boq_item": self.item.name}), before_qrev
            )
            self.assertAlmostEqual(
                frappe.db.get_value("BOQ Item", self.item.name, "current_revised_qty"),
                10080.0,
                places=2,
            )
            # Project Manager and Construction Owner pass the F2 revision
            # authority gate for a contractual scope change; the staged native
            # Stage Plan Revision path is proven via Administrator separately
            # and live PM/Owner native authority via the direct-item case below.
            self._set_f2_user(pm)
            plan_service.assert_plan_write_authority(
                self.project,
                self.header,
                name=scope["name"],
                doctype="Location Unit Exception",
                ptype="write",
                require_revision_authority=True,
            )
            self._set_f2_user(owner)
            plan_service.assert_plan_write_authority(
                self.project,
                self.header,
                name=scope["name"],
                doctype="Location Unit Exception",
                ptype="write",
                require_revision_authority=True,
            )
            self.assertEqual(
                frappe.db.get_value("Location Unit Exception", scope["name"], "status"), "Approved"
            )
            self.assertAlmostEqual(
                frappe.db.get_value("BOQ Item", self.item.name, "current_revised_qty"),
                10080.0,
                places=2,
            )
        finally:
            self._set_f2_user("Administrator")

    def test_f2_suspension_blocks_writes_and_keeps_reads(self):
        self._approve_all()
        draft = plan_api.create_location_unit_exception(
            project=self.project,
            boq_header=self.header,
            boq_item=self.item.name,
            boq_item_stage=self.stages["STG-FOUND"],
            exception_type="Zero-Net Redistribution",
            effective_date=frappe.utils.nowdate(),
            reason="Draft before suspension",
            lines=[
                {"project_location": self.units["SA-011"], "delta_qty": 5},
                {"project_location": self.units["SA-012"], "delta_qty": -5},
            ],
        )
        approved = plan_api.create_location_unit_exception(
            project=self.project,
            boq_header=self.header,
            boq_item=self.item.name,
            boq_item_stage=self.stages["STG-FOUND"],
            exception_type="Zero-Net Redistribution",
            effective_date=frappe.utils.nowdate(),
            reason="Approved before suspension",
            lines=[
                {"project_location": self.units["SA-013"], "delta_qty": 6},
                {"project_location": self.units["SA-014"], "delta_qty": -6},
            ],
        )
        plan_api.approve_location_unit_exception(approved["name"])
        standard_name = frappe.db.get_value(
            "Location Plan Standard",
            {
                "boq_item": self.item.name,
                "boq_item_stage": self.stages["STG-FOUND"],
                "status": "Approved",
            },
            "name",
        )

        def _assert_suspended_and_readable(label):
            state = service.resolve_location_operating_state(self.project, self.header)
            self.assertEqual(state["state"], "suspended", label)
            self.assertTrue(state["history"], label)
            plan = plan_api.resolve_unit_effective_plan(
                self.header,
                self.item.name,
                project_location=self.units["SA-001"],
                boq_item_stage=self.stages["STG-FOUND"],
            )
            self.assertEqual(plan["effective_qty"], "40.00", label)
            self.assertTrue(plan["applicable"], label)
            summary = plan_api.get_location_plan_summary(
                self.header, self.item.name, self.stages["STG-FOUND"]
            )
            self.assertEqual(len(summary["units"]), 72, label)
            self.assertEqual(summary["aggregate_qty"], "2880.00", label)
            self.assertTrue(summary["balanced"], label)
            with self.assertRaises(frappe.ValidationError):
                plan_api.approve_location_unit_exception(draft["name"])
            with self.assertRaises(frappe.ValidationError):
                plan_api.apply_location_unit_exception(approved["name"])
            with self.assertRaises(frappe.ValidationError):
                plan_api.create_location_unit_exception(
                    project=self.project,
                    boq_header=self.header,
                    boq_item=self.item.name,
                    boq_item_stage=self.stages["STG-FOUND"],
                    exception_type="Zero-Net Redistribution",
                    effective_date=frappe.utils.nowdate(),
                    reason="Blocked during suspension",
                    lines=[
                        {"project_location": self.units["SA-015"], "delta_qty": 1},
                        {"project_location": self.units["SA-016"], "delta_qty": -1},
                    ],
                )
            with self.assertRaises(frappe.ValidationError):
                plan_service.revise_location_plan_standard(standard_name)
            with self.assertRaises(frappe.ValidationError):
                service.assert_aggregate_fallback_allowed(
                    self.project, self.header, self.item.name, self.stages["STG-FOUND"]
                )
            self.assertEqual(frappe.db.get_value("Location Unit Exception", draft["name"], "status"), "Draft")
            self.assertEqual(
                frappe.db.get_value("Location Unit Exception", approved["name"], "status"),
                "Approved",
            )
            self.assertAlmostEqual(
                frappe.db.get_value("BOQ Item", self.item.name, "current_revised_qty"),
                10080.0,
                places=2,
            )

        try:
            frappe.db.set_single_value("Construction Settings", "enable_project_locations", 0)
            _assert_suspended_and_readable("site flag off")
            frappe.db.set_single_value("Construction Settings", "enable_project_locations", 1)
            frappe.db.set_value("BOQ Header", self.header, "physical_unit_roster_enabled", 0)
            _assert_suspended_and_readable("header switch off")
            frappe.db.set_value("BOQ Header", self.header, "physical_unit_roster_enabled", 1)
            self.assertEqual(
                service.resolve_location_operating_state(self.project, self.header)["state"],
                "enabled",
            )
        finally:
            frappe.db.set_single_value("Construction Settings", "enable_project_locations", 1)
            frappe.db.set_value("BOQ Header", self.header, "physical_unit_roster_enabled", 1)

    def test_f2_changed_payload_exact_retry_and_forced_native_rollback(self):
        from construction.services import stage_plan_revisions as stage_service

        self._approve_all()
        args = dict(
            project=self.project,
            boq_header=self.header,
            boq_item=self.item.name,
            boq_item_stage=self.stages["STG-FOUND"],
            exception_type="Contractual Scope Change",
            effective_date=frappe.utils.nowdate(),
            reason="Signed owner instruction",
            lines=[
                {"project_location": self.units["SA-025"], "delta_qty": 15},
                {"project_location": self.units["SA-040"], "delta_qty": -10},
            ],
        )
        first = plan_api.create_location_unit_exception(**args)
        second = plan_api.create_location_unit_exception(**args)
        self.assertFalse(first["already_exists"])
        self.assertTrue(second["already_exists"])
        self.assertEqual(first["name"], second["name"])
        self.assertEqual(
            frappe.db.count("Location Unit Exception", {"idempotency_key": first["idempotency_key"]}),
            1,
        )
        name = first["name"]
        plan_api.approve_location_unit_exception(name)
        original_reason = frappe.db.get_value("Location Unit Exception", name, "reason")
        frappe.db.set_value(
            "Location Unit Exception", name, "reason", "Tampered after approval", update_modified=False
        )
        with self.assertRaises(frappe.ValidationError):
            plan_api.apply_location_unit_exception(name)
        self.assertEqual(frappe.db.get_value("Location Unit Exception", name, "status"), "Approved")
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item", self.item.name, "current_revised_qty"), 10080.0, places=2
        )
        frappe.db.set_value("Location Unit Exception", name, "reason", original_reason, update_modified=False)
        before_qrev = frappe.db.count("BOQ Quantity Revision", {"boq_item": self.item.name})
        before_spr = frappe.db.count("Stage Plan Revision", {"boq_item": self.item.name})
        # Force a late native failure after the native BOQ Quantity Revision has
        # been created/approved/applied and the Stage Plan Revision draft exists.
        with patch.object(
            stage_service,
            "apply_stage_plan_revision",
            side_effect=frappe.ValidationError("forced late native failure"),
        ):
            with self.assertRaises(frappe.ValidationError) as failure:
                plan_api.apply_location_unit_exception(name)
        self.assertIn("forced late native failure", str(failure.exception))
        self.assertEqual(frappe.db.count("BOQ Quantity Revision", {"boq_item": self.item.name}), before_qrev)
        self.assertEqual(frappe.db.count("Stage Plan Revision", {"boq_item": self.item.name}), before_spr)
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item", self.item.name, "current_revised_qty"), 10080.0, places=2
        )
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item", self.item.name, "current_revised_value"), 13104000.0, places=2
        )
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item Stage", self.stages["STG-FOUND"], "planned_qty"),
            2880.0,
            places=2,
        )
        rolled_back = frappe.get_doc("Location Unit Exception", name)
        self.assertEqual(rolled_back.status, "Approved")
        self.assertFalse(rolled_back.linked_quantity_revision)
        self.assertFalse(rolled_back.linked_stage_plan_revision)
        self.assertFalse(rolled_back.applied_by)
        # Retrying the exact approved exception succeeds once with one durable
        # native quantity revision and one applied stage revision.
        result = plan_api.apply_location_unit_exception(name)
        self.assertFalse(result["already_applied"])
        self.assertEqual(result["status"], "Applied")
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item", self.item.name, "current_revised_qty"), 10085.0, places=2
        )
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item", self.item.name, "current_revised_value"), 13110500.0, places=2
        )
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item Stage", self.stages["STG-FOUND"], "planned_qty"),
            2885.0,
            places=2,
        )
        self.assertEqual(
            frappe.db.count("BOQ Quantity Revision", {"boq_item": self.item.name}), before_qrev + 1
        )
        self.assertEqual(frappe.db.count("Stage Plan Revision", {"boq_item": self.item.name}), before_spr + 1)
        # An exact apply retry is a no-op with the same durable linkage.
        retry = plan_api.apply_location_unit_exception(name)
        self.assertTrue(retry["already_applied"])
        self.assertEqual(retry["linked_quantity_revision"], result["linked_quantity_revision"])
        self.assertEqual(retry["linked_stage_plan_revision"], result["linked_stage_plan_revision"])
        self.assertEqual(
            frappe.db.count("BOQ Quantity Revision", {"boq_item": self.item.name}), before_qrev + 1
        )
        self.assertEqual(frappe.db.count("Stage Plan Revision", {"boq_item": self.item.name}), before_spr + 1)
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item", self.item.name, "current_revised_qty"), 10085.0, places=2
        )

    def _assert_scoped_staged_e02(self, key, role, *, check_native_denial=False):
        scoped = self._make_f2_user(key, [role, "Projects User"])
        if check_native_denial:
            no_native = self._make_f2_user(f"{key}_no_native", [role])
        self._commit_f2_fixture()
        try:
            self._set_f2_user(scoped)
            self._approve_all()
            self.assertEqual(
                frappe.db.count(
                    "Location Plan Standard",
                    {"boq_item": self.item.name, "status": "Approved", "approved_by": scoped},
                ),
                5,
            )
            created = plan_api.create_location_unit_exception(
                project=self.project,
                boq_header=self.header,
                boq_item=self.item.name,
                boq_item_stage=self.stages["STG-FOUND"],
                exception_type="Contractual Scope Change",
                effective_date=frappe.utils.nowdate(),
                reason=f"Scoped {role} signed instruction",
                lines=[
                    {"project_location": self.units["SA-025"], "delta_qty": 15},
                    {"project_location": self.units["SA-040"], "delta_qty": -10},
                ],
            )
            plan_api.approve_location_unit_exception(created["name"])
            self.assertEqual(
                frappe.db.get_value("Location Unit Exception", created["name"], "approved_by"), scoped
            )
            if check_native_denial:
                before_qrev = frappe.db.count("BOQ Quantity Revision", {"boq_item": self.item.name})
                before_spr = frappe.db.count("Stage Plan Revision", {"boq_item": self.item.name})
                self._set_f2_user(no_native)
                with self.assertRaises(frappe.PermissionError):
                    plan_api.apply_location_unit_exception(created["name"])
                self.assertEqual(
                    frappe.db.get_value("Location Unit Exception", created["name"], "status"), "Approved"
                )
                self.assertFalse(
                    frappe.db.get_value(
                        "Location Unit Exception", created["name"], "linked_quantity_revision"
                    )
                )
                self.assertFalse(
                    frappe.db.get_value(
                        "Location Unit Exception", created["name"], "linked_stage_plan_revision"
                    )
                )
                self.assertEqual(
                    frappe.db.count("BOQ Quantity Revision", {"boq_item": self.item.name}), before_qrev
                )
                self.assertEqual(
                    frappe.db.count("Stage Plan Revision", {"boq_item": self.item.name}), before_spr
                )
                self.assertAlmostEqual(
                    frappe.db.get_value("BOQ Item", self.item.name, "current_revised_qty"),
                    10080.0,
                    places=2,
                )
                self.assertAlmostEqual(
                    frappe.db.get_value("BOQ Item Stage", self.stages["STG-FOUND"], "planned_qty"),
                    2880.0,
                    places=2,
                )
                self._set_f2_user(scoped)

            before_qrev = frappe.db.count("BOQ Quantity Revision", {"boq_item": self.item.name})
            before_spr = frappe.db.count("Stage Plan Revision", {"boq_item": self.item.name})
            result = plan_api.apply_location_unit_exception(created["name"])
            self.assertFalse(result["already_applied"])
            self.assertEqual(result["applied_by"], scoped)
            self.assertEqual(result["net_delta_qty"], "5.00")
            self.assertEqual(result["status"], "Applied")
            self.assertTrue(result["linked_quantity_revision"])
            self.assertTrue(result["linked_stage_plan_revision"])
            self.assertAlmostEqual(
                frappe.db.get_value("BOQ Item", self.item.name, "current_revised_qty"), 10085.0, places=2
            )
            self.assertAlmostEqual(
                frappe.db.get_value("BOQ Item", self.item.name, "current_revised_value"),
                13110500.0,
                places=2,
            )
            self.assertAlmostEqual(
                frappe.db.get_value("BOQ Item Stage", self.stages["STG-FOUND"], "planned_qty"),
                2885.0,
                places=2,
            )
            quantity_revision = frappe.get_doc("BOQ Quantity Revision", result["linked_quantity_revision"])
            self.assertEqual(quantity_revision.status, "Approved")
            self.assertEqual(quantity_revision.boq_item, self.item.name)
            self.assertEqual(quantity_revision.boq_header, self.header)
            self.assertEqual(quantity_revision.approved_by, scoped)
            self.assertAlmostEqual(float(quantity_revision.previous_qty), 10080.0, places=2)
            self.assertAlmostEqual(float(quantity_revision.revised_qty), 10085.0, places=2)
            self.assertAlmostEqual(float(quantity_revision.delta_qty), 5.0, places=2)
            self.assertEqual(quantity_revision.revision_source_type, "Standalone Correction")

            stage_revision = frappe.get_doc("Stage Plan Revision", result["linked_stage_plan_revision"])
            self.assertEqual(stage_revision.status, "Applied")
            self.assertEqual(stage_revision.boq_item, self.item.name)
            self.assertEqual(stage_revision.boq_header, self.header)
            self.assertEqual(stage_revision.triggering_revision, quantity_revision.name)
            self.assertEqual(stage_revision.approved_by, scoped)
            self.assertAlmostEqual(float(stage_revision.target_total_qty), 10085.0, places=2)
            self.assertAlmostEqual(float(stage_revision.proposed_allocated_qty), 10085.0, places=2)
            lines_by_stage = {line.boq_item_stage: line for line in stage_revision.lines}
            self.assertEqual(len(lines_by_stage), 5)
            self.assertEqual(lines_by_stage[self.stages["STG-FOUND"]].action, "Adjust Qty")
            self.assertAlmostEqual(
                float(lines_by_stage[self.stages["STG-FOUND"]].new_planned_qty), 2885.0, places=2
            )
            for code in ("STG-GF-COL", "STG-GF-SLAB", "STG-FF-COL", "STG-FF-SLAB"):
                self.assertEqual(lines_by_stage[self.stages[code]].action, "Keep")

            exception_doc = frappe.get_doc("Location Unit Exception", created["name"])
            self.assertEqual(exception_doc.status, "Applied")
            self.assertEqual(exception_doc.approved_by, scoped)
            self.assertEqual(exception_doc.applied_by, scoped)
            self.assertEqual(exception_doc.linked_quantity_revision, quantity_revision.name)
            self.assertEqual(exception_doc.linked_stage_plan_revision, stage_revision.name)
            self.assertEqual(
                plan_api.resolve_unit_effective_plan(
                    self.header,
                    self.item.name,
                    project_location=self.units["SA-025"],
                    boq_item_stage=self.stages["STG-FOUND"],
                )["effective_qty"],
                "55.00",
            )
            self.assertEqual(
                plan_api.resolve_unit_effective_plan(
                    self.header,
                    self.item.name,
                    project_location=self.units["SA-040"],
                    boq_item_stage=self.stages["STG-FOUND"],
                )["effective_qty"],
                "30.00",
            )
            self.assertAlmostEqual(
                frappe.db.get_value("BOQ Item Stage", self.stages["STG-FOUND"], "planned_qty"),
                2885.0,
                places=2,
            )
            retry = plan_api.apply_location_unit_exception(created["name"])
            self.assertTrue(retry["already_applied"])
            self.assertEqual(retry["applied_by"], scoped)
            self.assertEqual(retry["linked_quantity_revision"], quantity_revision.name)
            self.assertEqual(retry["linked_stage_plan_revision"], stage_revision.name)
            self.assertEqual(
                frappe.db.count("BOQ Quantity Revision", {"boq_item": self.item.name}), before_qrev + 1
            )
            self.assertEqual(
                frappe.db.count("Stage Plan Revision", {"boq_item": self.item.name}), before_spr + 1
            )
            self.assertAlmostEqual(
                frappe.db.get_value("BOQ Item", self.item.name, "current_revised_qty"), 10085.0, places=2
            )
            self.assertAlmostEqual(
                frappe.db.get_value("BOQ Item", self.item.name, "current_revised_value"),
                13110500.0,
                places=2,
            )
        finally:
            self._set_f2_user("Administrator")

    def test_f2_scoped_pm_staged_scope_change_succeeds_native_links_retry_and_denial(self):
        self._assert_scoped_staged_e02("pm_staged", "Project Manager", check_native_denial=True)

    def test_f2_scoped_owner_staged_scope_change_succeeds_native_links_and_retry(self):
        self._assert_scoped_staged_e02("owner_staged", "Construction Owner")

    def test_f2_pm_and_owner_direct_item_native_revision_authority(self):
        """Direct items need no Stage Plan Revision; proves PM/Owner native
        BOQ Quantity Revision authority live without the pre-existing local
        execution-tree Frappe hook profile mismatch that blocks non-admin
        Stage Plan Revisions."""
        from construction.services.quantity_revisions import create_lock_baseline

        project = (
            frappe.get_doc(
                {
                    "doctype": "Project",
                    "project_name": f"_FD21 F2 Direct {self.suffix}",
                    "company": self.company,
                    "naming_series": "PROJ-.####",
                }
            )
            .insert(ignore_permissions=True)
            .name
        )
        header = (
            frappe.get_doc(
                {
                    "doctype": "BOQ Header",
                    "title": f"_FD21 F2 Direct SA {self.suffix}",
                    "project": project,
                    "status": "Draft",
                    "boq_type": "Contract",
                    "contract_mode": "Private Fixed BOQ",
                    "physical_unit_roster_enabled": 1,
                    "expected_physical_unit_count": 72,
                }
            )
            .insert(ignore_permissions=True)
            .name
        )
        structure = (
            frappe.get_doc(
                {
                    "doctype": "BOQ Structure",
                    "boq_header": header,
                    "title": f"_FD21 F2 Direct Concrete {self.suffix}",
                    "is_group": 0,
                }
            )
            .insert(ignore_permissions=True)
            .name
        )
        item_doc = frappe.get_doc("BOQ Item", {"structure": structure})
        item_doc.quantity = 7200
        item_doc.unit = frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos"
        item_doc.has_stages = 0
        item_doc.est_unit_cost = 910
        item_doc.factor = 1
        item_doc.contract_unit_price = 1300
        item_doc.save(ignore_permissions=True)
        item = item_doc.name
        header_doc = frappe.get_doc("BOQ Header", header)
        for status in ("Pricing", "Frozen", "Locked"):
            header_doc.reload()
            header_doc.status = status
            header_doc.save(ignore_permissions=True)
        create_lock_baseline(header)
        item_doc.reload()
        preview = service.preview_generate_locations(
            project=project,
            boq_header=header,
            prefix="SA",
            start_number=1,
            end_number=72,
        )
        committed = service.commit_preview(preview["preview_token"])
        self.assertEqual(committed["created"], 72)
        units = {row["location_code"]: row["name"] for row in service.load_base_roster(project)}

        def _make_direct_user(key, roles):
            email = f"_fd21-f2-{key}-{self.suffix}@example.invalid"
            frappe.get_doc(
                {
                    "doctype": "User",
                    "email": email,
                    "first_name": f"FD21 F2 {key}",
                    "send_welcome_email": 0,
                    "user_type": "System User",
                    "roles": [{"role": role} for role in roles],
                }
            ).insert(ignore_permissions=True)
            frappe.get_doc(
                {
                    "doctype": "User Scope Context",
                    "user": email,
                    "company": self.company,
                    "project": project,
                }
            ).insert(ignore_permissions=True)
            frappe.clear_cache(user=email)
            return email

        pm = _make_direct_user("pm-direct", ["Project Manager"])
        owner = _make_direct_user("owner-direct", ["Construction Owner"])
        try:
            frappe.set_user("Administrator")
            standard = frappe.get_doc(
                {
                    "doctype": "Location Plan Standard",
                    "project": project,
                    "company": self.company,
                    "boq_header": header,
                    "boq_item": item,
                    "standard_qty_per_unit": "100.00",
                    "roster_mode": "All Active Units",
                    "effective_date": frappe.utils.nowdate(),
                    "status": "Draft",
                }
            )
            standard.insert(ignore_permissions=True)
            self._set_f2_user(pm)
            plan_service.approve_location_plan_standard(standard.name)
            self.assertEqual(frappe.db.get_value("Location Plan Standard", standard.name, "approved_by"), pm)
            scope = plan_api.create_location_unit_exception(
                project=project,
                boq_header=header,
                boq_item=item,
                exception_type="Contractual Scope Change",
                effective_date=frappe.utils.nowdate(),
                reason="PM direct-item scope change",
                lines=[
                    {"project_location": units["SA-025"], "delta_qty": 15},
                    {"project_location": units["SA-040"], "delta_qty": -10},
                ],
            )
            plan_api.approve_location_unit_exception(scope["name"])
            pm_result = plan_api.apply_location_unit_exception(scope["name"])
            self.assertFalse(pm_result["already_applied"])
            self.assertEqual(pm_result["applied_by"], pm)
            self.assertTrue(pm_result["linked_quantity_revision"])
            self.assertFalse(pm_result["linked_stage_plan_revision"])
            self.assertAlmostEqual(
                frappe.db.get_value("BOQ Item", item, "current_revised_qty"), 7205.0, places=2
            )
            self.assertAlmostEqual(
                frappe.db.get_value("BOQ Item", item, "current_revised_value"), 9366500.0, places=2
            )
            self.assertEqual(
                frappe.db.get_value(
                    "BOQ Quantity Revision", pm_result["linked_quantity_revision"], "approved_by"
                ),
                pm,
            )
            self.assertEqual(frappe.db.count("Stage Plan Revision", {"boq_item": item}), 0)
            self.assertEqual(
                plan_api.resolve_unit_effective_plan(header, item, project_location=units["SA-025"])[
                    "effective_qty"
                ],
                "115.00",
            )
            self.assertEqual(
                plan_api.resolve_unit_effective_plan(header, item, project_location=units["SA-040"])[
                    "effective_qty"
                ],
                "90.00",
            )
            self.assertEqual(
                plan_api.resolve_unit_effective_plan(header, item, project_location=units["SA-001"])[
                    "effective_qty"
                ],
                "100.00",
            )
            # Construction Owner also completes a direct-item contractual scope
            # change with native revision attribution.
            self._set_f2_user(owner)
            owner_scope = plan_api.create_location_unit_exception(
                project=project,
                boq_header=header,
                boq_item=item,
                exception_type="Contractual Scope Change",
                effective_date=frappe.utils.nowdate(),
                reason="Owner direct-item scope change",
                lines=[{"project_location": units["SA-001"], "delta_qty": 2}],
            )
            plan_api.approve_location_unit_exception(owner_scope["name"])
            owner_result = plan_api.apply_location_unit_exception(owner_scope["name"])
            self.assertEqual(owner_result["applied_by"], owner)
            self.assertAlmostEqual(
                frappe.db.get_value("BOQ Item", item, "current_revised_qty"), 7207.0, places=2
            )
            self.assertEqual(
                frappe.db.get_value(
                    "BOQ Quantity Revision", owner_result["linked_quantity_revision"], "approved_by"
                ),
                owner,
            )
            self.assertEqual(frappe.db.count("Stage Plan Revision", {"boq_item": item}), 0)
        finally:
            self._set_f2_user("Administrator")


# ---------------------------------------------------------------------------
# FD-21 F3 — measurement policies, 6 modes, 2dp, matrix (gated; not executed)
# ---------------------------------------------------------------------------


@unittest.skipUnless(
    RUN_INTEGRATION,
    "FD-21 F3 database integration is gated; set FD21_RUN_INTEGRATION=1 on an authorized test site.",
)
class TestFD21LocationMeasurements(IntegrationTestCase):
    """T08-T11, T13-cutoff and matrix API against real MariaDB/DocPerm hooks.

    Authored for a separately authorized disposable test site only.  Fixtures
    are unique per instance and rolled back by the integration test runner.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not frappe.conf.get("allow_tests"):
            raise unittest.SkipTest("allow_tests is required for FD-21 database integration")

    def setUp(self):
        frappe.set_user("Administrator")
        access.clear_request_cache()
        self.suffix = frappe.generate_hash(length=8)
        self.timeline = build_fixture_timeline(frappe.utils.nowdate())
        self.addCleanup(self._rollback_fixture)
        self._old_flags = {
            field: frappe.db.get_single_value("Construction Settings", field)
            for field in (
                "enable_project_locations",
                "enable_progress_measurement_ledger",
                "enable_scope_context",
                "enable_stage_plan_revisions",
            )
        }
        for field in self._old_flags:
            frappe.db.set_single_value("Construction Settings", field, 1)
        self.egp_currency = "EGP"
        self._create_f4_egp_company()
        self.currency = self.egp_currency
        self.project = (
            frappe.get_doc(
                {
                    "doctype": "Project",
                    "project_name": f"_FD21 F3 {self.suffix}",
                    "company": self.company,
                    "naming_series": "PROJ-.####",
                }
            )
            .insert(ignore_permissions=True)
            .name
        )
        self.header = (
            frappe.get_doc(
                {
                    "doctype": "BOQ Header",
                    "title": f"_FD21 F3 SA {self.suffix}",
                    "project": self.project,
                    "status": "Draft",
                    "boq_type": "Contract",
                    "contract_mode": "Private Fixed BOQ",
                    "physical_unit_roster_enabled": 1,
                    "expected_physical_unit_count": 3,
                }
            )
            .insert(ignore_permissions=True)
            .name
        )
        self.structure = (
            frappe.get_doc(
                {
                    "doctype": "BOQ Structure",
                    "boq_header": self.header,
                    "title": f"_FD21 F3 Linear {self.suffix}",
                    "is_group": 0,
                }
            )
            .insert(ignore_permissions=True)
            .name
        )
        self.uom = frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos"
        self.item = frappe.get_doc("BOQ Item", {"structure": self.structure})
        self.item.quantity = 300
        self.item.unit = self.uom
        self.item.has_stages = 1
        self.item.est_unit_cost = 700
        self.item.factor = 1
        self.item.contract_unit_price = 1200
        self.item.save(ignore_permissions=True)
        self.stage = (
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
                    "plan_effective_date": self.timeline["lock_date"],
                }
            )
            .insert(ignore_permissions=True)
            .name
        )
        from construction.services.quantity_revisions import create_lock_baseline

        header_doc = frappe.get_doc("BOQ Header", self.header)
        for status in ("Pricing", "Frozen", "Locked"):
            header_doc.reload()
            header_doc.status = status
            header_doc.save(ignore_permissions=True)
        create_lock_baseline(self.header)
        self._backdate_lock_metadata()
        preview = service.preview_generate_locations(
            project=self.project,
            boq_header=self.header,
            prefix="SA",
            start_number=1,
            end_number=3,
        )
        committed = service.commit_preview(preview["preview_token"])
        self.assertEqual(committed["created"], 3)
        self.units = {
            row["location_code"]: row["name"]
            for row in service.load_base_roster(self.project)
            if row["boq_header"] == self.header
        }
        self.users = {
            "site": self._make_f3_user("site", ["Site Engineer"]),
            "qs": self._make_f3_user("qs", ["QS Engineer"], qs_project=True),
            "qs_restricted": self._make_f3_user("qsr", ["QS Engineer"], qs_project=True),
            "contracts": self._make_f3_user("contracts", ["Contracts Manager"]),
        }
        for unit_name in self.units.values():
            frappe.get_doc(
                {
                    "doctype": "User Permission",
                    "user": self.users["site"],
                    "allow": "Project Location",
                    "for_value": unit_name,
                }
            ).insert(ignore_permissions=True)
        frappe.clear_cache(user=self.users["site"])
        # Approve the shared unit plan (100.00 per unit x 3 = 300 aggregate).
        frappe.set_user("Administrator")
        standard = frappe.get_doc(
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
        standard.insert(ignore_permissions=True)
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

    def _backdate_lock_metadata(self):
        timeline = self.timeline
        frappe.db.set_value(
            "BOQ Header", self.header, "locked_date", timeline["lock_ts"], update_modified=False
        )
        for revision_name in frappe.get_all(
            "BOQ Quantity Revision",
            filters={"boq_header": self.header},
            pluck="name",
            limit_page_length=0,
        ):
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

    def _rollback_fixture(self):
        frappe.set_user("Administrator")
        try:
            frappe.db.rollback()
        finally:
            frappe.db.value_cache.clear()
            frappe.clear_cache()
            access.clear_request_cache()

    def _create_f4_egp_company(self):
        """Create a disposable synthetic EGP Company inside this rollback-only fixture.

        Existing companies/accounts/defaults/currencies are never reused or modified.
        The chart/warehouse/department setup is skipped so no existing Department or
        Mode of Payment record is touched; dedicated synthetic accounts/cost center
        are created lazily by the ledger fixture below.
        """
        from erpnext.setup.doctype.company.company import Company

        frappe.set_user("Administrator")
        if self.egp_currency != "EGP":
            raise AssertionError("FD-21 F4 fixture must be EGP-scoped")
        company_name = f"_FD21 F4 EGP {self.suffix}"
        abbr = f"F4{self.suffix[:6].upper()}"
        if frappe.db.exists("Company", company_name):
            raise AssertionError(f"synthetic EGP company already exists: {company_name}")
        if frappe.db.exists("Company", {"abbr": abbr}):
            raise AssertionError(f"synthetic EGP company abbreviation already exists: {abbr}")
        saved_ignore_coa = frappe.local.flags.get("ignore_chart_of_accounts")
        saved_country_change = frappe.flags.get("country_change")
        orig_set_value = frappe.db.set_value

        def guarded_set_value(*args, **kwargs):
            # Company.on_update enables the Currency DocType; EGP is already enabled
            # and existing Currency records must not be modified by this fixture.
            if args and args[0] == "Currency":
                return None
            return orig_set_value(*args, **kwargs)

        frappe.local.flags.ignore_chart_of_accounts = True
        try:
            with (
                patch.object(Company, "create_default_departments", lambda self: None),
                patch.object(frappe.db, "set_value", side_effect=guarded_set_value),
            ):
                company_doc = frappe.get_doc(
                    {
                        "doctype": "Company",
                        "company_name": company_name,
                        "abbr": abbr,
                        "default_currency": self.egp_currency,
                        "country": "Egypt",
                        "is_group": 0,
                        "valuation_method": "FIFO",
                    }
                ).insert(ignore_permissions=True)
        finally:
            if saved_ignore_coa is None:
                frappe.local.flags.pop("ignore_chart_of_accounts", None)
            else:
                frappe.local.flags.ignore_chart_of_accounts = saved_ignore_coa
            if saved_country_change is None:
                frappe.flags.pop("country_change", None)
            else:
                frappe.flags.country_change = saved_country_change
        self.company = company_doc.name
        self.egp_company_abbr = company_doc.abbr
        stored = frappe.db.get_value(
            "Company", self.company, ["default_currency", "abbr", "country"], as_dict=True
        )
        if (
            not stored
            or stored.default_currency != self.egp_currency
            or stored.abbr != abbr
            or stored.country != "Egypt"
        ):
            raise AssertionError(f"synthetic EGP company verification failed: {stored}")
        return self.company

    def _make_f3_user(self, key, roles, *, qs_project=False):
        email = f"_fd21-f3-{key}-{self.suffix}@example.invalid"
        # The helper may be called while another actor is active (e.g. matrix
        # scoping test creates a restricted Site Engineer after QS queries);
        # fixture setup for a different user requires Administrator.
        frappe.set_user("Administrator")
        # Site/QS authority requires native Project read (permlevel 0); the
        # standard Projects User role provides it alongside the domain role.
        effective_roles = list(roles)
        if "Projects User" not in effective_roles:
            effective_roles.append("Projects User")
        frappe.get_doc(
            {
                "doctype": "User",
                "email": email,
                "first_name": f"FD21 F3 {key}",
                "send_welcome_email": 0,
                "user_type": "System User",
                "roles": [{"role": role} for role in effective_roles],
            }
        ).insert(ignore_permissions=True)
        frappe.get_doc(
            {
                "doctype": "User Scope Context",
                "user": email,
                "company": self.company,
                "project": self.project,
            }
        ).insert(ignore_permissions=True)
        if qs_project:
            frappe.get_doc(
                {
                    "doctype": "User Permission",
                    "user": email,
                    "allow": "Project",
                    "for_value": self.project,
                    "apply_to_all_doctypes": 1,
                }
            ).insert(ignore_permissions=True)
        frappe.clear_cache(user=email)
        return email

    def _as(self, key):
        frappe.set_user(self.users[key])
        access.clear_request_cache()
        if hasattr(frappe.local, "role_permissions"):
            frappe.local.role_permissions = {}
        if hasattr(frappe.local, "user_permissions"):
            frappe.local.user_permissions = {}

    def _reset_permission_caches(self):
        frappe.clear_cache(user=frappe.session.user)
        for attr in ("_boq_perm_scope_dims", "_fd21_location_access_cache"):
            if hasattr(frappe.local, attr):
                delattr(frappe.local, attr)
        if hasattr(frappe.local, "role_permissions"):
            frappe.local.role_permissions = {}
        if hasattr(frappe.local, "user_permissions"):
            frappe.local.user_permissions = {}

    def _approve_policy(self, mode, *, stage=None, cutover_ref=None, effective_date=None):
        self._as("qs")
        proposed = policy_service.propose_location_measurement_policy(
            project=self.project,
            boq_header=self.header,
            boq_item=self.item.name,
            measurement_mode=mode,
            effective_date=effective_date or frappe.utils.nowdate(),
            boq_item_stage=stage or self.stage,
            cutover_reconciliation_ref=cutover_ref,
        )
        self._as("contracts")
        return policy_service.approve_location_measurement_policy(proposed["name"])

    def _create_unit_openings(self, amounts, *, date_value=None, imported_on=None):
        import contextlib

        self._as("site")
        frappe.set_user("Administrator")
        opening_date = date_value or frappe.utils.nowdate()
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
                    "imported_on": imported_on or frappe.utils.now(),
                    "lines": lines,
                }
            )
            doc.insert(ignore_permissions=True)
        previous_user = frappe.session.user
        frappe.set_user(previous_user)
        return doc.name

    def _accept_sheet(self, lines, *, measurement_type="Regular Period", date=None):
        self._as("site")
        doc = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": self.header,
                "measurement_type": measurement_type,
                "measurement_date": date or frappe.utils.nowdate(),
                "period_cutoff_date": date or frappe.utils.nowdate(),
                "lines": lines,
            }
        ).insert()
        pm_api.submit_progress_measurement(doc.name)
        self._as("qs")
        return pm_api.accept_progress_measurement(doc.name)

    def test_t10_e04_unit_openings_deltas_113_and_replay(self):
        self._approve_policy("Location Based")
        self._create_unit_openings({"SA-001": 30.0, "SA-002": 40.0, "SA-003": 20.0})
        self._as("site")
        doc = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": self.header,
                "measurement_type": "Regular Period",
                "measurement_date": frappe.utils.nowdate(),
                "period_cutoff_date": frappe.utils.nowdate(),
                "lines": [
                    {
                        "boq_item": self.item.name,
                        "boq_item_stage": self.stage,
                        "project_location": self.units[code],
                        "entry_mode": "Cumulative",
                        "entered_value_raw": raw,
                    }
                    for code, raw in (("SA-001", "40.00"), ("SA-002", "55.00"), ("SA-003", "18.00"))
                ],
            }
        ).insert()
        pm_api.submit_progress_measurement(doc.name)
        self._as("qs")
        result = pm_api.accept_progress_measurement(doc.name)
        self.assertTrue(result["success"])
        doc.reload()
        self.assertEqual([line.previous_accepted_qty for line in doc.lines], [30.0, 40.0, 20.0])
        self.assertEqual([line.period_qty_delta for line in doc.lines], [10.0, 15.0, -2.0])
        self.assertEqual([line.resulting_cumulative_qty for line in doc.lines], [40.0, 55.0, 18.0])
        self.assertEqual(sum(line.period_qty_delta for line in doc.lines), 23.0)
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item Stage", self.stage, "measured_executed_qty"), 113.0, places=2
        )
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item", self.item.name, "quantity_executed"), 113.0, places=2
        )
        replay = pm_api.accept_progress_measurement(doc.name)
        self.assertTrue(replay["already_accepted"])
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item Stage", self.stage, "measured_executed_qty"), 113.0, places=2
        )

    def test_t08_aggregate_policy_without_units_and_staged_direct_rejection(self):
        self._approve_policy("Aggregate", stage=self.stage)
        result = self._accept_sheet(
            [
                {
                    "boq_item": self.item.name,
                    "boq_item_stage": self.stage,
                    "entry_mode": "Percent of Stage Planned",
                    "entered_value_raw": "25.00",
                }
            ]
        )
        self.assertTrue(result["success"])
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item Stage", self.stage, "measured_executed_qty"), 75.0, places=2
        )
        self._as("qs")
        with self.assertRaises(frappe.ValidationError):
            policy_service.propose_location_measurement_policy(
                project=self.project,
                boq_header=self.header,
                boq_item=self.item.name,
                measurement_mode="Aggregate",
                effective_date=frappe.utils.nowdate(),
            )

    def test_t09_evidence_only_zero_blank_duplicate_unit_and_six_modes(self):
        self._approve_policy("Evidence Only", stage=self.stage)
        self._as("site")
        with self.assertRaises(frappe.ValidationError):
            frappe.get_doc(
                {
                    "doctype": "Progress Measurement",
                    "project": self.project,
                    "boq_header": self.header,
                    "measurement_type": "Regular Period",
                    "measurement_date": frappe.utils.nowdate(),
                    "period_cutoff_date": frappe.utils.nowdate(),
                    "lines": [
                        {
                            "boq_item": self.item.name,
                            "boq_item_stage": self.stage,
                            "project_location": self.units["SA-001"],
                            "entry_mode": "Cumulative",
                            "entered_value_raw": "10.00",
                        },
                        {
                            "boq_item": self.item.name,
                            "boq_item_stage": self.stage,
                            "project_location": self.units["SA-001"],
                            "entry_mode": "Cumulative",
                            "entered_value_raw": "12.00",
                        },
                    ],
                }
            ).insert()
        result = self._accept_sheet(
            [
                {
                    "boq_item": self.item.name,
                    "boq_item_stage": self.stage,
                    "project_location": self.units["SA-001"],
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "10.00",
                }
            ]
        )
        self.assertTrue(result["success"])
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item Stage", self.stage, "measured_executed_qty"), 0.0, places=2
        )
        self._as("site")
        zero = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": self.header,
                "measurement_type": "Regular Period",
                "measurement_date": frappe.utils.nowdate(),
                "period_cutoff_date": frappe.utils.nowdate(),
                "lines": [
                    {
                        "boq_item": self.item.name,
                        "boq_item_stage": self.stage,
                        "project_location": self.units["SA-002"],
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "0.00",
                    }
                ],
            }
        ).insert()
        self.assertEqual(zero.lines[0].is_explicit_zero, 1)
        self.assertEqual(zero.lines[0].entered_value_raw, "0.00")

    def test_t11_precision_negative_reversal_self_review_suspension_and_visibility(self):
        self._approve_policy("Location Based")
        self._create_unit_openings({"SA-001": 30.0, "SA-002": 40.0, "SA-003": 20.0})
        # Third decimal and trailing-zero third decimal rejected before coercion.
        self._as("site")
        for bad_raw in ("40.005", "40.000"):
            with self.assertRaises(frappe.ValidationError):
                frappe.get_doc(
                    {
                        "doctype": "Progress Measurement",
                        "project": self.project,
                        "boq_header": self.header,
                        "measurement_type": "Regular Period",
                        "measurement_date": frappe.utils.nowdate(),
                        "period_cutoff_date": frappe.utils.nowdate(),
                        "lines": [
                            {
                                "boq_item": self.item.name,
                                "boq_item_stage": self.stage,
                                "project_location": self.units["SA-001"],
                                "entry_mode": "Cumulative",
                                "entered_value_raw": bad_raw,
                            }
                        ],
                    }
                ).insert()
        # Ordinary negative cumulative without attachment accepted.
        result = self._accept_sheet(
            [
                {
                    "boq_item": self.item.name,
                    "boq_item_stage": self.stage,
                    "project_location": self.units["SA-003"],
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "18.00",
                }
            ]
        )
        self.assertTrue(result["success"])
        accepted = frappe.get_doc("Progress Measurement", result["progress_measurement"])
        accepted_line = accepted.lines[0]
        self.assertEqual(accepted_line.period_qty_delta, -2.0)
        # A separate positive accepted movement (+10.00 on SA-001) is the
        # formal reversal reference; corrections require a positive line.
        positive = self._accept_sheet(
            [
                {
                    "boq_item": self.item.name,
                    "boq_item_stage": self.stage,
                    "project_location": self.units["SA-001"],
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "40.00",
                }
            ]
        )
        self.assertTrue(positive["success"])
        positive_pm = frappe.get_doc("Progress Measurement", positive["progress_measurement"])
        positive_line = positive_pm.lines[0]
        self.assertEqual(positive_line.period_qty_delta, 10.0)
        # Formal linked reversal remains capped.
        self._as("site")
        rev1 = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": self.header,
                "measurement_type": "Dated Adjustment / Correction",
                "measurement_date": frappe.utils.nowdate(),
                "period_cutoff_date": frappe.utils.nowdate(),
                "lines": [
                    {
                        "boq_item": self.item.name,
                        "boq_item_stage": self.stage,
                        "project_location": self.units["SA-001"],
                        "entry_mode": "Incremental",
                        "entered_value_raw": "-1.00",
                        "reference_measurement": positive_pm.name,
                        "reference_measurement_line": positive_line.name,
                        "adjustment_reason": "Tape check",
                    }
                ],
            }
        ).insert()
        pm_api.submit_progress_measurement(rev1.name)
        self._as("qs")
        pm_api.accept_progress_measurement(rev1.name)
        self._as("site")
        with self.assertRaises(frappe.ValidationError):
            frappe.get_doc(
                {
                    "doctype": "Progress Measurement",
                    "project": self.project,
                    "boq_header": self.header,
                    "measurement_type": "Dated Adjustment / Correction",
                    "measurement_date": frappe.utils.nowdate(),
                    "period_cutoff_date": frappe.utils.nowdate(),
                    "lines": [
                        {
                            "boq_item": self.item.name,
                            "boq_item_stage": self.stage,
                            "project_location": self.units["SA-001"],
                            "entry_mode": "Incremental",
                            "entered_value_raw": "-10.00",
                            "reference_measurement": positive_pm.name,
                            "reference_measurement_line": positive_line.name,
                            "adjustment_reason": "Second reversal exceeds remaining",
                        }
                    ],
                }
            ).insert()
        # Self-review denied for QS submitter.
        self._as("qs")
        own = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": self.header,
                "measurement_type": "Regular Period",
                "measurement_date": frappe.utils.nowdate(),
                "period_cutoff_date": frappe.utils.nowdate(),
                "lines": [
                    {
                        "boq_item": self.item.name,
                        "boq_item_stage": self.stage,
                        "project_location": self.units["SA-002"],
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "45.00",
                    }
                ],
            }
        ).insert()
        pm_api.submit_progress_measurement(own.name)
        with self.assertRaises(frappe.PermissionError):
            pm_api.accept_progress_measurement(own.name)
        # Suspension blocks new work after governed use.
        frappe.set_user("Administrator")
        frappe.db.set_value("BOQ Header", self.header, "physical_unit_roster_enabled", 0)
        self._as("site")
        with self.assertRaises(frappe.ValidationError):
            frappe.get_doc(
                {
                    "doctype": "Progress Measurement",
                    "project": self.project,
                    "boq_header": self.header,
                    "measurement_type": "Regular Period",
                    "measurement_date": frappe.utils.nowdate(),
                    "period_cutoff_date": frappe.utils.nowdate(),
                    "lines": [
                        {
                            "boq_item": self.item.name,
                            "boq_item_stage": self.stage,
                            "project_location": self.units["SA-001"],
                            "entry_mode": "Cumulative",
                            "entered_value_raw": "40.00",
                        }
                    ],
                }
            ).insert()
        # Restricted QS cannot accept because full BOQ Header read scope is required.
        frappe.set_user("Administrator")
        frappe.db.set_value("BOQ Header", self.header, "physical_unit_roster_enabled", 1)
        frappe.get_doc(
            {
                "doctype": "User Permission",
                "user": self.users["qs_restricted"],
                "allow": "Project Location",
                "for_value": self.units["SA-001"],
            }
        ).insert(ignore_permissions=True)
        frappe.clear_cache(user=self.users["qs_restricted"])
        self._as("site")
        pending = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": self.header,
                "measurement_type": "Regular Period",
                "measurement_date": frappe.utils.nowdate(),
                "period_cutoff_date": frappe.utils.nowdate(),
                "lines": [
                    {
                        "boq_item": self.item.name,
                        "boq_item_stage": self.stage,
                        "project_location": self.units["SA-002"],
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "45.00",
                    }
                ],
            }
        ).insert()
        pm_api.submit_progress_measurement(pending.name)
        self._as("qs_restricted")
        with self.assertRaises(frappe.PermissionError):
            pm_api.accept_progress_measurement(pending.name)

    def test_f3_matrix_api_scoped_bilingual_visible_subtotal_and_uom_guard(self):
        self._approve_policy("Location Based")
        self._create_unit_openings({"SA-001": 30.0, "SA-002": 40.0, "SA-003": 20.0})
        self._accept_sheet(
            [
                {
                    "boq_item": self.item.name,
                    "boq_item_stage": self.stage,
                    "project_location": self.units["SA-001"],
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "40.00",
                }
            ]
        )
        self._as("qs")
        filters = matrix_api.get_location_matrix_filters(self.project, self.header, self.item.name)
        self.assertIn("execution_breakdowns", filters)
        self.assertIn("units", filters)
        payload = matrix_api.get_location_matrix(self.project, self.header, self.item.name)
        self.assertTrue(payload["visible_subtotal"])
        self.assertEqual(payload["subtotal"]["label"], "Visible subtotal")
        self.assertEqual(payload["uom"], self.uom)
        self.assertEqual(len(payload["rows"]), 3)
        with self.assertRaises(frappe.ValidationError):
            matrix_api.get_location_matrix(self.project, self.header, self.item.name, uom=f"{self.uom}-other")
        # Restricted Site Engineer sees only assigned villas; hidden IDs/totals never leak.
        restricted = self._make_f3_user("site_partial", ["Site Engineer"])
        for unit_name in (self.units["SA-001"], self.units["SA-002"]):
            frappe.get_doc(
                {
                    "doctype": "User Permission",
                    "user": restricted,
                    "allow": "Project Location",
                    "for_value": unit_name,
                }
            ).insert(ignore_permissions=True)
        frappe.clear_cache(user=restricted)
        frappe.set_user(restricted)
        access.clear_request_cache()
        scoped = matrix_api.get_location_matrix(self.project, self.header, self.item.name)
        self.assertEqual(
            {row["name"] for row in scoped["rows"]}, {self.units["SA-001"], self.units["SA-002"]}
        )
        self.assertTrue(scoped["visible_subtotal"])
        self.assertFalse(scoped["complete"])
        self.assertNotIn("SA-003", json.dumps(scoped))
        with self.assertRaises(frappe.PermissionError):
            matrix_api.get_location_matrix(
                self.project, self.header, self.item.name, project_location=self.units["SA-003"]
            )

    def test_t13_integration_late_acceptance_preserves_cutoff_snapshot(self):
        cutoff = self.timeline["cutoff"]
        next_cutoff = self.timeline["next_cutoff"]
        approved = self._approve_policy("Location Based", effective_date=self.timeline["history_date"])
        if approved.get("name"):
            frappe.set_user("Administrator")
            frappe.db.set_value(
                "Location Measurement Policy",
                approved["name"],
                "approved_on",
                self.timeline["history_ts"],
                update_modified=False,
            )
        self._create_unit_openings(
            {"SA-001": 30.0, "SA-002": 40.0, "SA-003": 20.0},
            date_value=self.timeline["history_date"],
            imported_on=self.timeline["history_ts"],
        )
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

        # Measurement dated on the cutoff but accepted after the cutoff timestamp.
        self._as("site")
        late = frappe.get_doc(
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
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "40.00",
                    }
                ],
            }
        ).insert()
        pm_api.submit_progress_measurement(late.name)
        self._as("qs")
        pm_api.accept_progress_measurement(late.name)
        frappe.set_user("Administrator")
        access.clear_request_cache()
        snapshot = pm_api.get_accepted_progress_as_of(self.header, cutoff)
        item = next(row for row in snapshot["items"] if row["boq_item"] == self.item.name)
        self.assertAlmostEqual(item["cum_accepted_measured_qty"], 90.0, places=2)
        self.assertAlmostEqual(item["late_accepted_qty"], 10.0, places=2)
        self.assertTrue(snapshot["late_activity"])
        self.assertEqual(len(snapshot["late_activity"]), 1)
        self.assertEqual(snapshot["late_activity"][0]["progress_measurement"], late.name)
        self.assertAlmostEqual(snapshot["late_activity"][0]["period_qty_delta"], 10.0, places=2)
        historical_matrix = matrix_api.get_location_matrix(
            self.project, self.header, self.item.name, measurement_date=cutoff
        )
        self.assertEqual(historical_matrix["subtotal"]["accepted_total_qty"], "90.00")
        sa001 = next(row for row in historical_matrix["rows"] if row["name"] == self.units["SA-001"])
        self.assertEqual(sa001["accepted_total_qty"], "30.00")
        self.assertEqual(sa001["cells"][self.stage]["entered_value_raw"], "30.00")

        next_snapshot = pm_api.get_accepted_progress_as_of(self.header, next_cutoff)
        next_item = next(row for row in next_snapshot["items"] if row["boq_item"] == self.item.name)
        self.assertAlmostEqual(next_item["cum_accepted_measured_qty"], 100.0, places=2)
        self.assertAlmostEqual(next_item["late_accepted_qty"], 0.0, places=2)
        self.assertEqual(next_snapshot["late_activity"], [])
        next_matrix = matrix_api.get_location_matrix(
            self.project, self.header, self.item.name, measurement_date=next_cutoff
        )
        self.assertEqual(next_matrix["subtotal"]["accepted_total_qty"], "100.00")
        next_sa001 = next(row for row in next_matrix["rows"] if row["name"] == self.units["SA-001"])
        self.assertEqual(next_sa001["accepted_total_qty"], "40.00")
        self.assertEqual(next_sa001["cells"][self.stage]["previous_accepted_qty"], "30.00")
        self.assertEqual(next_sa001["cells"][self.stage]["entered_value_raw"], "40.00")
        self.assertEqual(next_sa001["cells"][self.stage]["actual_new_delta"], "10.00")

    def _f3_db_snapshot(self, pm_names):
        """Deterministic dump of rows relevant to one F3 acceptance transaction."""
        pm_names = tuple(sorted({name for name in pm_names if name}))
        unit_names = tuple(sorted(self.units.values()))
        related_names = tuple(
            sorted(set(pm_names) | set(unit_names) | {self.item.name, self.stage, self.header})
        )
        queries = {
            "progress_measurement": (
                "SELECT * FROM `tabProgress Measurement` WHERE name IN %s ORDER BY name",
                (pm_names,),
            ),
            "progress_measurement_line": (
                "SELECT * FROM `tabProgress Measurement Line` WHERE parent IN %s " "ORDER BY parent, idx",
                (pm_names,),
            ),
            "boq_item_stage": (
                "SELECT * FROM `tabBOQ Item Stage` WHERE name = %s",
                (self.stage,),
            ),
            "boq_item": (
                "SELECT * FROM `tabBOQ Item` WHERE name = %s",
                (self.item.name,),
            ),
            "project_location": (
                "SELECT * FROM `tabProject Location` WHERE project = %s ORDER BY name",
                (self.project,),
            ),
            "project_location_audit": (
                "SELECT * FROM `tabProject Location Audit` WHERE project = %s ORDER BY name",
                (self.project,),
            ),
            "location_plan_standard": (
                "SELECT * FROM `tabLocation Plan Standard` WHERE boq_item = %s ORDER BY name",
                (self.item.name,),
            ),
            "location_unit_exception": (
                "SELECT * FROM `tabLocation Unit Exception` WHERE boq_item = %s ORDER BY name",
                (self.item.name,),
            ),
            "location_unit_exception_line": (
                "SELECT * FROM `tabLocation Unit Exception Line` WHERE parent IN "
                "(SELECT name FROM `tabLocation Unit Exception` WHERE boq_item = %s) "
                "ORDER BY parent, idx",
                (self.item.name,),
            ),
            "location_measurement_policy": (
                "SELECT * FROM `tabLocation Measurement Policy` WHERE boq_header = %s " "ORDER BY name",
                (self.header,),
            ),
            "boq_quantity_revision": (
                "SELECT * FROM `tabBOQ Quantity Revision` WHERE boq_item = %s ORDER BY name",
                (self.item.name,),
            ),
            "stage_plan_revision": (
                "SELECT * FROM `tabStage Plan Revision` WHERE boq_item = %s ORDER BY name",
                (self.item.name,),
            ),
            "version_relevant": (
                "SELECT * FROM `tabVersion` WHERE docname IN %s ORDER BY name",
                (related_names,),
            ),
            "comment_relevant": (
                "SELECT * FROM `tabComment` WHERE reference_name IN %s ORDER BY name",
                (related_names,),
            ),
        }
        snapshot = {}
        for label, (query, params) in queries.items():
            rows = frappe.db.sql(query, params, as_dict=True)
            snapshot[label] = json.dumps(rows, ensure_ascii=False, sort_keys=True, default=str)
        return snapshot

    def test_stale_unit_stage_percent_basis_after_governed_f2_redistribution(self):
        """Gap 1: Percent of Unit Stage Plan refuses a stale unit basis after F2 use."""
        self._approve_policy("Location Based")
        prior = self._accept_sheet(
            [
                {
                    "boq_item": self.item.name,
                    "boq_item_stage": self.stage,
                    "project_location": self.units["SA-001"],
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "10.00",
                }
            ]
        )
        self.assertTrue(prior["success"])
        self.assertEqual(
            f"{frappe.db.get_value('BOQ Item Stage', self.stage, 'measured_executed_qty'):.2f}",
            "10.00",
        )
        # Site records and submits a percentage sheet against the frozen 100.00
        # basis. 12.35% x 100.00 = 12.35 target; previous accepted is 10.00.
        self._as("site")
        pending = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": self.header,
                "measurement_type": "Regular Period",
                "measurement_date": frappe.utils.nowdate(),
                "period_cutoff_date": frappe.utils.nowdate(),
                "lines": [
                    {
                        "boq_item": self.item.name,
                        "boq_item_stage": self.stage,
                        "project_location": self.units["SA-001"],
                        "entry_mode": "Percent of Unit Stage Plan",
                        "entered_value_raw": "12.35",
                    }
                ],
            }
        ).insert()
        pending_line = pending.lines[0]
        self.assertEqual(pending_line.entry_mode, "Percent of Unit Stage Plan")
        self.assertAlmostEqual(pending_line.basis_qty_snapshot, 100.0, places=2)
        self.assertAlmostEqual(pending_line.previous_accepted_qty, 10.0, places=2)
        self.assertEqual(pending_line.measurement_policy_version, 1)
        self.assertEqual(pending_line.entered_value_raw, "12.35")
        pm_api.submit_progress_measurement(pending.name)
        self.assertEqual(frappe.db.get_value("Progress Measurement", pending.name, "status"), "Submitted")
        policy_before = frappe.db.get_value(
            "Location Measurement Policy",
            {"boq_header": self.header, "status": "Active"},
            ["name", "policy_version", "measurement_mode"],
            as_dict=True,
        )
        self.assertEqual(policy_before["policy_version"], 1)
        # Governed F2 lifecycle modifies only the applicable unit effective plan:
        # zero-net redistribution +10.00 SA-001 / -10.00 SA-002 effective today.
        self._as("contracts")
        created = plan_api.create_location_unit_exception(
            project=self.project,
            boq_header=self.header,
            boq_item=self.item.name,
            boq_item_stage=self.stage,
            exception_type="Zero-Net Redistribution",
            effective_date=frappe.utils.nowdate(),
            reason="FD-21 F3 stale unit percentage basis fixture",
            lines=[
                {"project_location": self.units["SA-001"], "delta_qty": 10},
                {"project_location": self.units["SA-002"], "delta_qty": -10},
            ],
        )
        plan_api.approve_location_unit_exception(created["name"])
        applied = plan_api.apply_location_unit_exception(created["name"])
        self.assertEqual(applied["status"], "Applied")
        self.assertFalse(applied["linked_quantity_revision"])
        self.assertFalse(applied["linked_stage_plan_revision"])
        frappe.set_user("Administrator")
        access.clear_request_cache()
        self.assertEqual(
            plan_api.resolve_unit_effective_plan(
                self.header,
                self.item.name,
                project_location=self.units["SA-001"],
                boq_item_stage=self.stage,
            )["effective_qty"],
            "110.00",
        )
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item Stage", self.stage, "planned_qty"), 300.0, places=2
        )
        policy_after = frappe.db.get_value(
            "Location Measurement Policy",
            {"boq_header": self.header, "status": "Active"},
            ["name", "policy_version", "measurement_mode"],
            as_dict=True,
        )
        self.assertEqual(policy_after, policy_before)
        before = self._f3_db_snapshot([pending.name, prior["progress_measurement"]])
        # Same policy version and prior accepted balance; only the frozen basis
        # is stale, so QS acceptance must refuse with no side effects.
        self._as("qs")
        with self.assertRaises(frappe.ValidationError) as stale_ctx:
            pm_api.accept_progress_measurement(pending.name)
        stale_message = str(stale_ctx.exception)
        self.assertIn("Stale percentage measurement basis", stale_message)
        self.assertIn("100.00", stale_message)
        self.assertIn("110.00", stale_message)
        self.assertEqual(self._f3_db_snapshot([pending.name, prior["progress_measurement"]]), before)
        # Fresh corrected sheet at the new 110.00 basis: 12.35% x 110.00 =
        # 13.585 -> 13.59 (ROUND_HALF_UP); previous 10.00 -> delta 3.59.
        self._as("site")
        corrected = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": self.header,
                "measurement_type": "Regular Period",
                "measurement_date": frappe.utils.nowdate(),
                "period_cutoff_date": frappe.utils.nowdate(),
                "lines": [
                    {
                        "boq_item": self.item.name,
                        "boq_item_stage": self.stage,
                        "project_location": self.units["SA-001"],
                        "entry_mode": "Percent of Unit Stage Plan",
                        "entered_value_raw": "12.35",
                    }
                ],
            }
        ).insert()
        self.assertAlmostEqual(corrected.lines[0].basis_qty_snapshot, 110.0, places=2)
        self.assertAlmostEqual(corrected.lines[0].previous_accepted_qty, 10.0, places=2)
        self.assertEqual(corrected.lines[0].measurement_policy_version, 1)
        pm_api.submit_progress_measurement(corrected.name)
        self._as("qs")
        accepted_result = pm_api.accept_progress_measurement(corrected.name)
        self.assertTrue(accepted_result["success"])
        self.assertFalse(accepted_result.get("already_accepted"))
        corrected.reload()
        accepted_line = corrected.lines[0]
        self.assertEqual(accepted_line.entered_value_raw, "12.35")
        self.assertAlmostEqual(accepted_line.basis_qty_snapshot, 110.0, places=2)
        self.assertEqual(f"{accepted_line.previous_accepted_qty:.2f}", "10.00")
        self.assertEqual(f"{accepted_line.period_qty_delta:.2f}", "3.59")
        self.assertEqual(f"{accepted_line.resulting_cumulative_qty:.2f}", "13.59")
        self.assertEqual(
            f"{frappe.db.get_value('BOQ Item Stage', self.stage, 'measured_executed_qty'):.2f}",
            "13.59",
        )
        self.assertEqual(
            f"{frappe.db.get_value('BOQ Item', self.item.name, 'quantity_executed'):.2f}",
            "13.59",
        )

    def test_stale_aggregate_stage_percent_basis_after_governed_f2_scope_change(self):
        """Gap 1 aggregate: Percent of Stage Planned refuses stale stage basis."""
        self._approve_policy("Aggregate", stage=self.stage)
        prior = self._accept_sheet(
            [
                {
                    "boq_item": self.item.name,
                    "boq_item_stage": self.stage,
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "10.00",
                }
            ]
        )
        self.assertTrue(prior["success"])
        self.assertEqual(
            f"{frappe.db.get_value('BOQ Item Stage', self.stage, 'measured_executed_qty'):.2f}",
            "10.00",
        )
        # Site submits Percent of Stage Planned at the frozen 300.00 stage basis.
        self._as("site")
        pending = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": self.header,
                "measurement_type": "Regular Period",
                "measurement_date": frappe.utils.nowdate(),
                "period_cutoff_date": frappe.utils.nowdate(),
                "lines": [
                    {
                        "boq_item": self.item.name,
                        "boq_item_stage": self.stage,
                        "entry_mode": "Percent of Stage Planned",
                        "entered_value_raw": "25.00",
                    }
                ],
            }
        ).insert()
        pending_line = pending.lines[0]
        self.assertEqual(pending_line.entry_mode, "Percent of Stage Planned")
        self.assertAlmostEqual(pending_line.basis_qty_snapshot, 300.0, places=2)
        self.assertAlmostEqual(pending_line.previous_accepted_qty, 10.0, places=2)
        self.assertEqual(pending_line.measurement_policy_version, 1)
        pm_api.submit_progress_measurement(pending.name)
        policy_before = frappe.db.get_value(
            "Location Measurement Policy",
            {"boq_header": self.header, "status": "Active"},
            ["name", "policy_version", "measurement_mode"],
            as_dict=True,
        )
        self.assertEqual(policy_before["policy_version"], 1)
        # Governed F2 contractual scope change modifies the stage plan and item
        # revised quantity atomically through native revisions (+15.00 SA-001).
        # Applied as Administrator because this rollback-only fixture is not
        # visible to the separate fresh-reader authority connection used by the
        # native Stage Plan Revision gate; Site and QS remain scoped actors.
        frappe.set_user("Administrator")
        access.clear_request_cache()
        created = plan_api.create_location_unit_exception(
            project=self.project,
            boq_header=self.header,
            boq_item=self.item.name,
            boq_item_stage=self.stage,
            exception_type="Contractual Scope Change",
            effective_date=frappe.utils.nowdate(),
            reason="FD-21 F3 stale aggregate percentage basis fixture",
            lines=[{"project_location": self.units["SA-001"], "delta_qty": 15}],
        )
        plan_api.approve_location_unit_exception(created["name"])
        applied = plan_api.apply_location_unit_exception(created["name"])
        self.assertEqual(applied["status"], "Applied")
        self.assertTrue(applied["linked_quantity_revision"])
        self.assertTrue(applied["linked_stage_plan_revision"])
        self.assertEqual(
            frappe.db.get_value("BOQ Quantity Revision", applied["linked_quantity_revision"], "status"),
            "Approved",
        )
        self.assertEqual(
            frappe.db.get_value("Stage Plan Revision", applied["linked_stage_plan_revision"], "status"),
            "Applied",
        )
        frappe.set_user("Administrator")
        access.clear_request_cache()
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item Stage", self.stage, "planned_qty"), 315.0, places=2
        )
        self.assertAlmostEqual(
            frappe.db.get_value("BOQ Item", self.item.name, "current_revised_qty"),
            315.0,
            places=2,
        )
        policy_after = frappe.db.get_value(
            "Location Measurement Policy",
            {"boq_header": self.header, "status": "Active"},
            ["name", "policy_version", "measurement_mode"],
            as_dict=True,
        )
        self.assertEqual(policy_after, policy_before)
        before = self._f3_db_snapshot([pending.name, prior["progress_measurement"]])
        self._as("qs")
        with self.assertRaises(frappe.ValidationError) as stale_ctx:
            pm_api.accept_progress_measurement(pending.name)
        stale_message = str(stale_ctx.exception)
        self.assertIn("Stale percentage measurement basis", stale_message)
        self.assertIn("300.00", stale_message)
        self.assertIn("315.00", stale_message)
        self.assertEqual(self._f3_db_snapshot([pending.name, prior["progress_measurement"]]), before)
        # Fresh corrected sheet at the new 315.00 basis: 25% x 315.00 = 78.75;
        # previous 10.00 -> delta 68.75, exact 2dp.
        self._as("site")
        corrected = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": self.header,
                "measurement_type": "Regular Period",
                "measurement_date": frappe.utils.nowdate(),
                "period_cutoff_date": frappe.utils.nowdate(),
                "lines": [
                    {
                        "boq_item": self.item.name,
                        "boq_item_stage": self.stage,
                        "entry_mode": "Percent of Stage Planned",
                        "entered_value_raw": "25.00",
                    }
                ],
            }
        ).insert()
        self.assertAlmostEqual(corrected.lines[0].basis_qty_snapshot, 315.0, places=2)
        self.assertAlmostEqual(corrected.lines[0].previous_accepted_qty, 10.0, places=2)
        pm_api.submit_progress_measurement(corrected.name)
        self._as("qs")
        accepted_result = pm_api.accept_progress_measurement(corrected.name)
        self.assertTrue(accepted_result["success"])
        corrected.reload()
        accepted_line = corrected.lines[0]
        self.assertEqual(accepted_line.entered_value_raw, "25.00")
        self.assertAlmostEqual(accepted_line.basis_qty_snapshot, 315.0, places=2)
        self.assertEqual(f"{accepted_line.previous_accepted_qty:.2f}", "10.00")
        self.assertEqual(f"{accepted_line.period_qty_delta:.2f}", "68.75")
        self.assertEqual(f"{accepted_line.resulting_cumulative_qty:.2f}", "78.75")
        self.assertEqual(
            f"{frappe.db.get_value('BOQ Item Stage', self.stage, 'measured_executed_qty'):.2f}",
            "78.75",
        )
        self.assertEqual(
            f"{frappe.db.get_value('BOQ Item', self.item.name, 'quantity_executed'):.2f}",
            "78.75",
        )

    def test_acceptance_post_rollup_failure_is_atomic_and_retry_is_idempotent(self):
        """Gap 2: real rollup writes roll back atomically inside the outer transaction."""
        self._approve_policy("Location Based")
        prior = self._accept_sheet(
            [
                {
                    "boq_item": self.item.name,
                    "boq_item_stage": self.stage,
                    "project_location": self.units["SA-001"],
                    "entry_mode": "Cumulative",
                    "entered_value_raw": "20.00",
                }
            ]
        )
        self.assertTrue(prior["success"])
        self.assertEqual(
            f"{frappe.db.get_value('BOQ Item Stage', self.stage, 'measured_executed_qty'):.2f}",
            "20.00",
        )
        # Add one more governed unit after the standard was frozen so its
        # reference marker/audit row is written only during acceptance.
        frappe.set_user("Administrator")
        frappe.db.set_value("BOQ Header", self.header, "expected_physical_unit_count", 4)
        preview = service.preview_generate_locations(
            project=self.project,
            boq_header=self.header,
            prefix="SA",
            start_number=4,
            end_number=4,
        )
        self.assertEqual(preview["counts"]["conflicts"], 0, preview["conflicts"])
        committed = service.commit_preview(preview["preview_token"])
        self.assertEqual(committed["created"], 1)
        new_unit = committed["ids"][0]
        self.units["SA-004"] = new_unit
        frappe.get_doc(
            {
                "doctype": "User Permission",
                "user": self.users["site"],
                "allow": "Project Location",
                "for_value": new_unit,
            }
        ).insert(ignore_permissions=True)
        frappe.clear_cache(user=self.users["site"])
        self._as("site")
        pending = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": self.header,
                "measurement_type": "Regular Period",
                "measurement_date": frappe.utils.nowdate(),
                "period_cutoff_date": frappe.utils.nowdate(),
                "lines": [
                    {
                        "boq_item": self.item.name,
                        "boq_item_stage": self.stage,
                        "project_location": self.units["SA-001"],
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "35.00",
                    },
                    {
                        "boq_item": self.item.name,
                        "boq_item_stage": self.stage,
                        "project_location": new_unit,
                        "entry_mode": "Cumulative",
                        "entered_value_raw": "12.00",
                    },
                ],
            }
        ).insert()
        self.assertEqual([f"{line.period_qty_delta:.2f}" for line in pending.lines], ["15.00", "12.00"])
        pm_api.submit_progress_measurement(pending.name)
        pm_names = [pending.name, prior["progress_measurement"]]
        before = self._f3_db_snapshot(pm_names)
        audit_before = frappe.db.count("Project Location Audit", {"project": self.project})
        self.assertEqual(frappe.db.get_value("Project Location", new_unit, "is_referenced"), 0)
        # Test-only wrapper: run the real rollup (which writes stage and item
        # caches inside the acceptance savepoint), observe those writes, then
        # raise before acceptance returns. No production fault switch exists.
        real_recompute = pm_service.recompute_measured_rollups
        observed = {}

        def failing_recompute(boq_header, *, boq_items=None):
            rollup = real_recompute(boq_header, boq_items=boq_items)
            observed["updated_stages"] = rollup["updated_stages"]
            observed["updated_items"] = rollup["updated_items"]
            observed["stage_measured"] = frappe.db.get_value(
                "BOQ Item Stage", self.stage, "measured_executed_qty"
            )
            observed["item_executed"] = frappe.db.get_value("BOQ Item", self.item.name, "quantity_executed")
            observed["status"] = frappe.db.get_value("Progress Measurement", pending.name, "status")
            observed["new_unit_referenced"] = frappe.db.get_value(
                "Project Location", new_unit, "is_referenced"
            )
            observed["audit_count"] = frappe.db.count("Project Location Audit", {"project": self.project})
            raise RuntimeError("forced failure after real recompute_measured_rollups writes")

        self._as("qs")
        with patch.object(pm_service, "recompute_measured_rollups", failing_recompute):
            with self.assertRaisesRegex(RuntimeError, "forced failure after real recompute"):
                pm_api.accept_progress_measurement(pending.name)
        self.assertEqual(observed["updated_stages"], 1)
        self.assertEqual(observed["updated_items"], 1)
        self.assertEqual(f"{observed['stage_measured']:.2f}", "47.00")
        self.assertEqual(f"{observed['item_executed']:.2f}", "47.00")
        self.assertEqual(observed["status"], "Accepted")
        self.assertEqual(observed["new_unit_referenced"], 1)
        self.assertEqual(observed["audit_count"], audit_before + 1)
        # Same outer transaction, rolled back to the acceptance savepoint:
        # parent/children, prior accepted balances, caches, audits and linked
        # records are byte/row-identical to the pre-accept snapshot.
        after_failure = self._f3_db_snapshot(pm_names)
        self.assertEqual(after_failure, before)
        self.assertEqual(frappe.db.get_value("Progress Measurement", pending.name, "status"), "Submitted")
        self.assertEqual(frappe.db.get_value("Project Location", new_unit, "is_referenced"), 0)
        self.assertEqual(frappe.db.count("Project Location Audit", {"project": self.project}), audit_before)
        self.assertEqual(
            f"{frappe.db.get_value('BOQ Item Stage', self.stage, 'measured_executed_qty'):.2f}",
            "20.00",
        )
        self.assertEqual(
            f"{frappe.db.get_value('BOQ Item', self.item.name, 'quantity_executed'):.2f}",
            "20.00",
        )
        # Clean retry succeeds exactly once; duplicate replay is idempotent.
        accepted = pm_api.accept_progress_measurement(pending.name)
        self.assertTrue(accepted["success"])
        self.assertFalse(accepted.get("already_accepted"))
        self.assertEqual(frappe.db.get_value("Progress Measurement", pending.name, "status"), "Accepted")
        self.assertEqual(
            f"{frappe.db.get_value('BOQ Item Stage', self.stage, 'measured_executed_qty'):.2f}",
            "47.00",
        )
        self.assertEqual(
            f"{frappe.db.get_value('BOQ Item', self.item.name, 'quantity_executed'):.2f}",
            "47.00",
        )
        self.assertEqual(frappe.db.get_value("Project Location", new_unit, "is_referenced"), 1)
        self.assertEqual(
            frappe.db.count("Project Location Audit", {"project": self.project}), audit_before + 1
        )
        after_retry = self._f3_db_snapshot(pm_names)
        replay = pm_api.accept_progress_measurement(pending.name)
        self.assertTrue(replay["success"])
        self.assertTrue(replay["already_accepted"])
        self.assertEqual(self._f3_db_snapshot(pm_names), after_retry)
        self.assertEqual(
            f"{frappe.db.get_value('BOQ Item Stage', self.stage, 'measured_executed_qty'):.2f}",
            "47.00",
        )

    # -- FD-21 F4 gated IPC integration cases (T12/T14/T16/T19; rollback-safe) --

    def _f4_ipc_fixture(self, *, retention_pct=None):
        """Create active commercial profile, opening baseline and E04 accepted evidence."""
        self._approve_policy("Location Based", effective_date=self.timeline["history_date"])
        self._create_unit_openings(
            {"SA-001": 30.0, "SA-002": 40.0, "SA-003": 20.0},
            date_value=self.timeline["history_date"],
            imported_on=self.timeline["history_ts"],
        )
        accepted = self._accept_sheet(
            [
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
            ]
        )
        self.assertTrue(accepted["success"])
        self.users["finance"] = self._make_f3_user(
            "finance", ["Accountant", "Accounts Manager", "Accounts User"], qs_project=True
        )
        self.users["commercial"] = self._make_f3_user("commercial", ["Construction Owner"], qs_project=True)
        customer = f"_FD21 F4 Customer {self.suffix}"
        if not frappe.db.exists("Customer", customer):
            frappe.get_doc(
                {
                    "doctype": "Customer",
                    "customer_name": customer,
                    "customer_group": frappe.db.get_value("Customer Group", {}, "name")
                    or "All Customer Groups",
                    "territory": frappe.db.get_value("Territory", {}, "name") or "All Territories",
                }
            ).insert(ignore_permissions=True)
        frappe.set_user("Administrator")
        self.assertEqual(frappe.db.get_value("Company", self.company, "default_currency"), "EGP")
        profile = frappe.get_doc(
            {
                "doctype": "Contract Commercial Profile",
                "boq_header": self.header,
                "project": self.project,
                "contract_reference": f"CTR-F4-{self.suffix}",
                "company": self.company,
                "customer": customer,
                "currency": "EGP",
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
        ).insert(ignore_permissions=True)
        tol = frappe.get_doc(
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
        ).insert(ignore_permissions=True)
        profile.quantity_tolerance_policy = tol.name
        if retention_pct is not None:
            init_ret = frappe.get_doc(
                {
                    "doctype": "Retention Policy",
                    "boq_header": self.header,
                    "project": self.project,
                    "commercial_profile": profile.name,
                    "contract_reference": f"CTR-F4-{self.suffix}",
                    "retention_type": "Initial Retention",
                    "percentage": str(retention_pct),
                    "cumulative_balance": 0,
                }
            ).insert(ignore_permissions=True)
            final_ret = frappe.get_doc(
                {
                    "doctype": "Retention Policy",
                    "boq_header": self.header,
                    "project": self.project,
                    "commercial_profile": profile.name,
                    "contract_reference": f"CTR-F4-{self.suffix}",
                    "retention_type": "Final Retention",
                    "percentage": "0",
                    "cumulative_balance": 0,
                }
            ).insert(ignore_permissions=True)
            profile.initial_retention_policy_reference = init_ret.name
            profile.final_retention_policy_reference = final_ret.name
        profile.save(ignore_permissions=True)
        profile.reload()
        self.assertEqual(profile.company, self.company)
        self.assertEqual(profile.currency, "EGP")
        self.assertEqual(frappe.db.get_value("Company", profile.company, "default_currency"), "EGP")
        self._as("finance")
        ipc_service.activate_commercial_profile(profile.name, finance_review=True)
        frappe.set_user("Administrator")
        frappe.db.set_single_value("Construction Settings", "enable_ipc_certification", 1)
        self._as("qs")
        opening = ipc_service.create_opening_baseline_ipc(
            self.header,
            self.timeline["history_date"],
            items_payload=[{"boq_item": self.item.name, "current_certified_cum_qty": 90}],
        )
        self.assertEqual(opening.company, self.company)
        self.assertEqual(opening.currency, "EGP")
        self._as("finance")
        ipc_service.verify_opening_baseline_finance(opening.name)
        self._as("contracts")
        ipc_service.lock_opening_baseline_ipc(opening.name)
        return opening

    def _emit_egp_evidence(self, case, payload):
        path = os.environ.get("FD21_EGP_EVIDENCE_PATH")
        if not path:
            return
        record = {"case": case, **payload}
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")

    def _f4_snapshot(self, ipc_name):
        rows = frappe.db.sql(
            "SELECT * FROM `tabIPC Measurement Snapshot` WHERE parent = %s ORDER BY idx",
            (ipc_name,),
            as_dict=True,
        )
        for row in rows:
            # Frappe refreshes row audit metadata whenever the parent is saved;
            # frozen evidence is the captured content columns.
            for meta_col in ("creation", "modified", "modified_by"):
                row.pop(meta_col, None)
        return json.dumps(rows, sort_keys=True, default=str)

    def test_f4_t12_t14_t16_t19_ipc_cutoff_reconcile_hash_and_immutability(self):
        opening = self._f4_ipc_fixture()
        cutoff = self.timeline["next_cutoff"]
        frappe.set_user("Administrator")
        access.clear_request_cache()
        handoff = handoff_service.get_ipc_handoff_snapshot(self.header, cutoff)
        legacy = pm_api.get_accepted_progress_as_of(self.header, cutoff)
        location_ipc_evidence.compare_cutoff_reader_payloads(handoff, legacy)
        self.assertAlmostEqual(float(handoff["items"][0]["cum_accepted_measured_qty"]), 113.0, places=2)
        unit_nodes = {
            row["project_location"]: row
            for row in handoff["items"][0]["evidence_nodes"]
            if row.get("project_location")
        }
        self.assertAlmostEqual(
            float(unit_nodes[self.units["SA-001"]]["cum_accepted_measured_qty"]), 40.0, places=2
        )
        self.assertEqual(unit_nodes[self.units["SA-001"]]["location_code_snapshot"], "SA-001")
        self.assertEqual(int(unit_nodes[self.units["SA-001"]]["policy_version_snapshot"]), 1)
        location_ipc_evidence.reconcile_location_ledger_to_item_totals(self.header, cutoff, handoff)
        self._as("qs")
        ipc = ipc_service.prepare_ipc_calculation(
            self.header,
            self.timeline["history_date"],
            cutoff,
            cutoff_date=cutoff,
        )
        self.assertAlmostEqual(float(ipc.items[0].accepted_measured_cum_qty), 113.0, places=2)
        self.assertAlmostEqual(float(ipc.items[0].period_certified_qty), 23.0, places=2)
        # Tampered draft/source mismatch blocks submission before certification.
        ipc_item_name = frappe.db.get_value(
            "IPC Calculation Item",
            {"parent": ipc.name, "boq_item": self.item.name},
            "name",
        )
        frappe.db.set_value(
            "IPC Calculation Item",
            ipc_item_name,
            "accepted_measured_cum_qty",
            "113.01",
            update_modified=False,
        )
        with self.assertRaises(frappe.ValidationError):
            ipc_service.submit_ipc_for_certification(ipc.name)
        frappe.db.set_value(
            "IPC Calculation Item",
            ipc_item_name,
            "accepted_measured_cum_qty",
            "113",
            update_modified=False,
        )
        ipc_service.submit_ipc_for_certification(ipc.name)
        self._as("finance")
        ipc_service.verify_ipc_finance("IPC Calculation", ipc.name)
        verified_hash = frappe.db.get_value("IPC Calculation", ipc.name, "finance_verification_hash")
        self.assertTrue(verified_hash)
        # Finance verification invalidates on unit snapshot change, then restores.
        snapshot_bytes = self._f4_snapshot(ipc.name)
        original_title = frappe.db.get_value(
            "IPC Measurement Snapshot",
            {"parent": ipc.name, "project_location": self.units["SA-001"]},
            "location_title_snapshot",
        )
        frappe.db.sql(
            "UPDATE `tabIPC Measurement Snapshot` SET location_title_snapshot = %s "
            "WHERE parent = %s AND project_location = %s",
            ("Tampered Villa", ipc.name, self.units["SA-001"]),
        )
        with self.assertRaises(frappe.ValidationError):
            ipc_service.assert_ipc_finance_verified(frappe.get_doc("IPC Calculation", ipc.name))
        frappe.db.sql(
            "UPDATE `tabIPC Measurement Snapshot` SET location_title_snapshot = %s "
            "WHERE parent = %s AND project_location = %s",
            (original_title, ipc.name, self.units["SA-001"]),
        )
        self._as("qs")
        ipc_service.record_consultant_certification(ipc.name, certification_basis="Internal Only")
        self._as("finance")
        ipc_service.verify_ipc_finance("IPC Calculation", ipc.name)
        self._as("commercial")
        approved = ipc_service.approve_ipc_commercial(ipc.name)
        approved_hash = approved.approved_snapshot_sha256
        self.assertEqual(self._f4_snapshot(ipc.name), snapshot_bytes)
        self.assertEqual(
            frappe.db.get_value("IPC Calculation", ipc.name, "approved_snapshot_sha256"), approved_hash
        )
        # Post-approval location rename/audit leaves frozen bytes and hashes unchanged.
        frappe.set_user("Administrator")
        frappe.db.set_value("Project Location", self.units["SA-001"], "title_en", "Renamed after approval")
        self.assertEqual(self._f4_snapshot(ipc.name), snapshot_bytes)
        self.assertEqual(
            frappe.db.get_value("IPC Calculation", ipc.name, "approved_snapshot_sha256"), approved_hash
        )
        self.assertEqual(frappe.db.get_value("IPC Calculation", opening.name, "status"), "Opening Locked")

    def test_f4_override_cannot_bypass_measurement_mismatch_rollback_safe(self):
        self._f4_ipc_fixture()
        cutoff = self.timeline["next_cutoff"]
        self._as("qs")
        ipc = ipc_service.prepare_ipc_calculation(
            self.header,
            self.timeline["history_date"],
            cutoff,
            cutoff_date=cutoff,
        )
        ipc_service.submit_ipc_for_certification(ipc.name)
        self._as("finance")
        ipc_service.verify_ipc_finance("IPC Calculation", ipc.name)
        # Tamper one accepted period source line (+10.00 -> +10.01) so the current
        # cutoff independent SQL sum is 113.01.
        period_line = frappe.db.sql(
            "SELECT line.name, line.period_qty_delta "
            "FROM `tabProgress Measurement Line` line "
            "INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent "
            "WHERE pm.boq_header = %s AND pm.status = 'Accepted' "
            "AND COALESCE(pm.is_system_opening, 0) = 0 "
            "AND line.project_location = %s ORDER BY pm.name DESC LIMIT 1",
            (self.header, self.units["SA-001"]),
            as_dict=True,
        )[0]
        self.assertAlmostEqual(float(period_line["period_qty_delta"]), 10.0, places=2)
        frappe.db.set_value(
            "Progress Measurement Line",
            period_line["name"],
            "period_qty_delta",
            10.01,
            update_modified=False,
        )
        self._as("qs")
        with self.assertRaises(frappe.ValidationError):
            ipc_service.record_consultant_certification(
                ipc.name,
                certification_basis="Internal Only",
                item_overrides=[
                    {
                        "boq_item": self.item.name,
                        "current_certified_cum_qty": "113.01",
                        "override_reason_code": "CONSULTANT_VARIANCE",
                        "override_reason": "Attempted override of source mismatch",
                        "supporting_evidence": "private evidence",
                    }
                ],
            )

    # -- F4 gated T17/T18 proofs (authored; not executed offline) -----------------

    def _f4_make_customer(self):
        customer = f"_FD21 F4 Customer {self.suffix}"
        if not frappe.db.exists("Customer", customer):
            frappe.get_doc(
                {
                    "doctype": "Customer",
                    "customer_name": customer,
                    "customer_group": frappe.db.get_value("Customer Group", {}, "name")
                    or "All Customer Groups",
                    "territory": frappe.db.get_value("Territory", {}, "name") or "All Territories",
                }
            ).insert(ignore_permissions=True)
        return customer

    def _f4_make_service_item(self):
        item_code = f"_FD21 F4 Summary Item {self.suffix}"[:140]
        if not frappe.db.exists("Item", item_code):
            item_group = frappe.db.get_value("Item Group", {"is_group": 0}, "name") or "All Item Groups"
            uom = frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos"
            frappe.get_doc(
                {
                    "doctype": "Item",
                    "item_code": item_code,
                    "item_name": "FD21 F4 Contracting Work",
                    "item_group": item_group,
                    "stock_uom": uom,
                    "is_stock_item": 0,
                    "is_sales_item": 1,
                }
            ).insert(ignore_permissions=True)
        return item_code

    def _f4_prepare_ledger_fixture(self, customer=None):
        """Create dedicated synthetic EGP accounts/cost center for this rollback fixture.

        Never reuses or edits an existing company, company profile or parent account.
        Every account, group and cost center is created inside the synthetic EGP
        company with suffix-owned names and explicit EGP currency, inside the test
        transaction that is rolled back.
        """
        frappe.set_user("Administrator")
        if getattr(self, "f4_ledger", None):
            return self.f4_ledger
        company = self.company
        stored_company = frappe.db.get_value("Company", company, ["default_currency", "abbr"], as_dict=True)
        if not stored_company or stored_company.default_currency != "EGP":
            raise AssertionError(f"synthetic ledger company must be EGP: {stored_company}")
        self.assertEqual(stored_company.abbr, self.egp_company_abbr)

        def make_group(key, label, root_type):
            account_name = f"_FD21 F4 {label} {self.suffix}"
            existing = frappe.db.get_value(
                "Account", {"company": company, "account_name": account_name, "is_group": 1}, "name"
            )
            if existing:
                return existing
            return (
                frappe.get_doc(
                    {
                        "doctype": "Account",
                        "account_name": account_name,
                        "company": company,
                        "parent_account": "",
                        "root_type": root_type,
                        "report_type": "Balance Sheet"
                        if root_type in ("Asset", "Liability", "Equity")
                        else "Profit and Loss",
                        "is_group": 1,
                        "account_currency": "EGP",
                    }
                )
                .insert(ignore_permissions=True, ignore_mandatory=True)
                .name
            )

        def make_account(key, label, parent_name, account_type, root_type):
            account_name = f"_FD21 F4 {label} {self.suffix}"
            existing = frappe.db.get_value(
                "Account", {"company": company, "account_name": account_name, "is_group": 0}, "name"
            )
            if existing:
                return existing
            return (
                frappe.get_doc(
                    {
                        "doctype": "Account",
                        "account_name": account_name,
                        "company": company,
                        "parent_account": parent_name,
                        "root_type": root_type,
                        "is_group": 0,
                        "account_type": account_type,
                        "account_currency": "EGP",
                    }
                )
                .insert(ignore_permissions=True)
                .name
            )

        asset_group = make_group("asset_group", "Asset Group", "Asset")
        liability_group = make_group("liability_group", "Liability Group", "Liability")
        income_group = make_group("income_group", "Income Group", "Income")
        expense_group = make_group("expense_group", "Expense Group", "Expense")
        retention = make_account("retention", "Retention Asset", asset_group, "", "Asset")
        receivable = make_account("receivable", "Receivable", asset_group, "Receivable", "Asset")
        cash = make_account("cash", "Cash", asset_group, "Cash", "Asset")
        income = make_account("income", "Income", income_group, "", "Income")
        tax = make_account("tax", "VAT Control", liability_group, "Tax", "Liability")
        payable = make_account("payable", "Payable", liability_group, "Payable", "Liability")
        expense = make_account("expense", "Expense", expense_group, "", "Expense")
        round_off = make_account("round_off", "Round Off", expense_group, "", "Expense")
        exchange = make_account("exchange", "Exchange Gain Loss", expense_group, "", "Expense")
        write_off = make_account("write_off", "Write Off", expense_group, "", "Expense")

        account_currencies = {
            row["name"]: row["account_currency"]
            for row in frappe.get_all(
                "Account",
                filters={
                    "name": [
                        "in",
                        [
                            asset_group,
                            liability_group,
                            income_group,
                            expense_group,
                            retention,
                            receivable,
                            cash,
                            income,
                            tax,
                            payable,
                            expense,
                            round_off,
                            exchange,
                            write_off,
                        ],
                    ]
                },
                fields=["name", "account_currency"],
            )
        }
        self.assertEqual(set(account_currencies.values()), {"EGP"})
        self.assertEqual(len(account_currencies), 14)

        cc_name = f"_FD21 F4 CC {self.suffix}"
        cost_center = frappe.db.get_value(
            "Cost Center", {"company": company, "cost_center_name": cc_name, "is_group": 0}, "name"
        )
        if not cost_center:
            root_cc = frappe.db.get_value("Cost Center", {"company": company, "is_group": 1}, "name")
            if not root_cc:
                raise AssertionError(f"missing synthetic root cost center for {company}")
            cost_center = (
                frappe.get_doc(
                    {
                        "doctype": "Cost Center",
                        "cost_center_name": cc_name,
                        "company": company,
                        "parent_cost_center": root_cc,
                        "is_group": 0,
                    }
                )
                .insert(ignore_permissions=True)
                .name
            )
        frappe.db.set_value(
            "Company",
            company,
            {
                "default_receivable_account": receivable,
                "default_payable_account": payable,
                "default_cash_account": cash,
                "default_income_account": income,
                "default_expense_account": expense,
                "round_off_account": round_off,
                "exchange_gain_loss_account": exchange,
                "unrealized_exchange_gain_loss_account": exchange,
                "write_off_account": write_off,
                "cost_center": cost_center,
                "round_off_cost_center": cost_center,
                "depreciation_cost_center": cost_center,
            },
            update_modified=False,
        )
        price_list_name = f"_FD21 F4 EGP Selling {self.suffix}"
        if not frappe.db.exists("Price List", price_list_name):
            frappe.get_doc(
                {
                    "doctype": "Price List",
                    "price_list_name": price_list_name,
                    "currency": "EGP",
                    "selling": 1,
                    "buying": 0,
                }
            ).insert(ignore_permissions=True)
        item_code = self._f4_make_service_item()
        customer = customer or self._f4_make_customer()
        self.f4_ledger = {
            "company": company,
            "currency": "EGP",
            "price_list": price_list_name,
            "retention": retention,
            "receivable": receivable,
            "cash": cash,
            "income": income,
            "tax": tax,
            "payable": payable,
            "expense": expense,
            "round_off": round_off,
            "exchange": exchange,
            "write_off": write_off,
            "cost_center": cost_center,
            "item_code": item_code,
            "customer": customer,
            "accounts": [
                asset_group,
                liability_group,
                income_group,
                expense_group,
                retention,
                receivable,
                cash,
                income,
                tax,
                payable,
                expense,
                round_off,
                exchange,
                write_off,
            ],
        }
        frappe.set_user("Administrator")
        return self.f4_ledger

    def _f4_build_sales_invoice(self, cert_doc, *, net_amount, vat_amount, ledger=None):
        ledger = ledger or getattr(self, "f4_ledger", None)
        if not ledger:
            raise AssertionError("synthetic ledger fixture must be prepared before building invoices")
        if cert_doc.currency != "EGP" or cert_doc.company != ledger["company"]:
            raise AssertionError(
                f"certificate must be EGP on the synthetic company: {cert_doc.company}/{cert_doc.currency}"
            )
        if ledger.get("currency") != "EGP":
            raise AssertionError("synthetic ledger fixture must be EGP")
        if frappe.db.get_value("Company", cert_doc.company, "default_currency") != "EGP":
            raise AssertionError("certificate company default currency must be EGP")
        summary = {"source_certificate_type": cert_doc.doctype}
        if cert_doc.doctype == "IPC Contract Certificate":
            summary["ipc_contract_certificate"] = cert_doc.name
        else:
            summary["ipc_calculation"] = cert_doc.name
        return frappe.get_doc(
            {
                "doctype": "Sales Invoice",
                "company": cert_doc.company,
                "customer": cert_doc.customer,
                "project": cert_doc.project,
                "currency": "EGP",
                "conversion_rate": 1,
                "selling_price_list": ledger["price_list"],
                "price_list_currency": "EGP",
                "plc_conversion_rate": 1,
                "ignore_pricing_rule": 1,
                "posting_date": frappe.utils.nowdate(),
                "due_date": frappe.utils.add_days(frappe.utils.nowdate(), 30),
                "disable_rounded_total": 1,
                "is_ipc_invoice": 1,
                "debit_to": ledger["receivable"],
                "cost_center": ledger["cost_center"],
                "ipc_summary": [summary],
                "items": [
                    {
                        "item_code": ledger["item_code"],
                        "qty": 1,
                        "rate": float(net_amount),
                        "income_account": ledger["income"],
                        "cost_center": ledger["cost_center"],
                        "project": cert_doc.project,
                        "is_progress_billing": 0,
                    }
                ],
                "taxes": [
                    {
                        "charge_type": "Actual",
                        "account_head": ledger["tax"],
                        "description": "IPC VAT Added",
                        "tax_amount": float(vat_amount),
                        "cost_center": ledger["cost_center"],
                        "project": cert_doc.project,
                    }
                ],
            }
        )

    def _f4_profile_for_header(
        self,
        header_name,
        *,
        contract_ref,
        customer,
        retention_pct="0",
        deduction_mode="none",
        activate=True,
    ):
        frappe.set_user("Administrator")
        self.assertEqual(frappe.db.get_value("Company", self.company, "default_currency"), "EGP")
        profile = frappe.get_doc(
            {
                "doctype": "Contract Commercial Profile",
                "boq_header": header_name,
                "project": self.project,
                "contract_reference": contract_ref,
                "company": self.company,
                "customer": customer,
                "currency": "EGP",
                "contract_type": "Government Direct (Indicative BOQ)",
                "deduction_mode": deduction_mode,
                "prices_include_vat": 0,
                "vat_rate_pct": "0",
                "vat_withholding_applies": 0,
                "rounding_precision": 2,
                "rounding_mode": "ROUND_HALF_UP",
                "effective_from": frappe.utils.nowdate(),
                "ipc_numbering_policy": "IPC-{boq_header}-{###}",
            }
        ).insert(ignore_permissions=True)
        tol = frappe.get_doc(
            {
                "doctype": "Contract Quantity Tolerance Policy",
                "boq_header": header_name,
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
        ).insert(ignore_permissions=True)
        profile.quantity_tolerance_policy = tol.name
        init_ret = frappe.get_doc(
            {
                "doctype": "Retention Policy",
                "boq_header": header_name,
                "project": self.project,
                "commercial_profile": profile.name,
                "contract_reference": contract_ref,
                "retention_type": "Initial Retention",
                "percentage": str(retention_pct),
                "cumulative_balance": 0,
            }
        ).insert(ignore_permissions=True)
        final_ret = frappe.get_doc(
            {
                "doctype": "Retention Policy",
                "boq_header": header_name,
                "project": self.project,
                "commercial_profile": profile.name,
                "contract_reference": contract_ref,
                "retention_type": "Final Retention",
                "percentage": "0",
                "cumulative_balance": 0,
            }
        ).insert(ignore_permissions=True)
        adv_pol = frappe.get_doc(
            {
                "doctype": "Advance Recovery Policy",
                "boq_header": header_name,
                "project": self.project,
                "commercial_profile": profile.name,
                "contract_reference": contract_ref,
                "recovery_percentage": "0",
                "original_advance_amount": "0",
                "opening_recovered_amount": "0",
                "remaining_advance_balance": "0",
            }
        ).insert(ignore_permissions=True)
        profile.initial_retention_policy_reference = init_ret.name
        profile.final_retention_policy_reference = final_ret.name
        profile.advance_recovery_policy_reference = adv_pol.name
        profile.save(ignore_permissions=True)
        profile.reload()
        self.assertEqual(profile.company, self.company)
        self.assertEqual(profile.currency, "EGP")
        if activate:
            self._as("finance")
            ipc_service.activate_commercial_profile(profile.name, finance_review=True)
        return profile

    def _f4_create_governed_header(
        self,
        tag,
        *,
        unit_count=1,
        item_qty=60,
        rate=1000,
        standard_qty="60.00",
    ):
        """Create another fully governed header with owned units/plan/policy (rollback-safe)."""
        frappe.set_user("Administrator")
        header = frappe.get_doc(
            {
                "doctype": "BOQ Header",
                "title": f"_FD21 F4 {tag} {self.suffix}",
                "project": self.project,
                "status": "Draft",
                "boq_type": "Contract",
                "contract_mode": "Private Fixed BOQ",
                "physical_unit_roster_enabled": 1,
                "expected_physical_unit_count": unit_count,
            }
        ).insert(ignore_permissions=True)
        structure = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header.name,
                "title": f"_FD21 F4 {tag} Linear {self.suffix}",
                "is_group": 0,
            }
        ).insert(ignore_permissions=True)
        item = frappe.get_doc("BOQ Item", {"structure": structure.name})
        item.quantity = item_qty
        item.unit = self.uom
        item.has_stages = 1
        item.est_unit_cost = max(1, rate // 2)
        item.factor = 1
        item.contract_unit_price = rate
        item.save(ignore_permissions=True)
        stage = frappe.get_doc(
            {
                "doctype": "BOQ Item Stage",
                "boq_item": item.name,
                "boq_header": header.name,
                "project": self.project,
                "boq_structure": structure.name,
                "stage_code": f"{tag}-LINE",
                "stage_name": f"{tag} Linear Stage",
                "stage_status": "Not Started",
                "planned_qty": item_qty,
                "measured_executed_qty": 0,
                "certified_qty": 0,
                "percent_complete": 0,
                "plan_effective_date": self.timeline["lock_date"],
            }
        ).insert(ignore_permissions=True)
        from construction.services.quantity_revisions import create_lock_baseline

        header_doc = frappe.get_doc("BOQ Header", header.name)
        for status in ("Pricing", "Frozen", "Locked"):
            header_doc.reload()
            header_doc.status = status
            header_doc.save(ignore_permissions=True)
        create_lock_baseline(header.name)
        frappe.db.set_value(
            "BOQ Header", header.name, "locked_date", self.timeline["lock_ts"], update_modified=False
        )
        for revision_name in frappe.get_all(
            "BOQ Quantity Revision",
            filters={"boq_header": header.name},
            pluck="name",
            limit_page_length=0,
        ):
            frappe.db.set_value(
                "BOQ Quantity Revision",
                revision_name,
                {
                    "revision_date": self.timeline["lock_date"],
                    "effective_date": self.timeline["lock_date"],
                    "scope_approved_on": self.timeline["lock_ts"],
                    "approved_on": self.timeline["lock_ts"],
                },
                update_modified=False,
            )
        preview = service.preview_generate_locations(
            project=self.project,
            boq_header=header.name,
            prefix=tag,
            start_number=1,
            end_number=unit_count,
        )
        committed = service.commit_preview(preview["preview_token"])
        self.assertEqual(committed["created"], unit_count)
        units = {
            row["location_code"]: row["name"]
            for row in service.load_base_roster(self.project)
            if row["boq_header"] == header.name
        }
        standard = frappe.get_doc(
            {
                "doctype": "Location Plan Standard",
                "project": self.project,
                "company": self.company,
                "boq_header": header.name,
                "boq_item": item.name,
                "boq_item_stage": stage.name,
                "standard_qty_per_unit": str(standard_qty),
                "roster_mode": "All Active Units",
                "effective_date": self.timeline["history_date"],
                "status": "Draft",
            }
        ).insert(ignore_permissions=True)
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
        self._as("qs")
        proposed = policy_service.propose_location_measurement_policy(
            project=self.project,
            boq_header=header.name,
            boq_item=item.name,
            measurement_mode="Location Based",
            effective_date=self.timeline["history_date"],
            boq_item_stage=stage.name,
        )
        self._as("contracts")
        approved_policy = policy_service.approve_location_measurement_policy(proposed["name"])
        frappe.set_user("Administrator")
        frappe.db.set_value(
            "Location Measurement Policy",
            approved_policy["name"],
            "approved_on",
            self.timeline["history_ts"],
            update_modified=False,
        )
        for unit_name in units.values():
            frappe.get_doc(
                {
                    "doctype": "User Permission",
                    "user": self.users["site"],
                    "allow": "Project Location",
                    "for_value": unit_name,
                }
            ).insert(ignore_permissions=True)
        frappe.clear_cache(user=self.users["site"])
        return header.name, item.name, stage.name, units

    def _f4_create_second_header(self, tag="TA"):
        """Backward-compatible single-unit helper used by combined certificate tests."""
        header, item, stage, units = self._f4_create_governed_header(
            tag, unit_count=1, item_qty=60, rate=1000, standard_qty="60.00"
        )
        return header, item, stage, next(iter(units.values()))

    def _f4_insert_unit_opening(
        self,
        header,
        item,
        stage,
        unit,
        code,
        qty,
        *,
        date_value,
        imported_on,
        stage_planned_qty=60.0,
        percent_retention=None,
        retention_is_explicit=0,
        retention_note_ref=None,
    ):
        import contextlib

        frappe.set_user("Administrator")
        line = {
            "boq_item": item,
            "boq_item_stage": stage,
            "project_location": unit,
            "entry_mode": "Incremental",
            "entered_value": qty,
            "entered_value_raw": f"{float(qty):.2f}",
            "previous_accepted_qty": 0.0,
            "period_qty_delta": qty,
            "resulting_cumulative_qty": qty,
            "stage_planned_qty_snapshot": float(stage_planned_qty),
            "basis_qty_snapshot": 0.0,
            "measurement_policy_version": 1,
            "location_ref": code,
            "opening_target_key": pm_service._opening_target_key(header, item, stage, unit),
            "is_explicit_zero": 1 if float(qty) == 0 else 0,
            "retention_is_explicit": 1 if int(retention_is_explicit or 0) else 0,
        }
        if percent_retention is not None:
            line["percent_retention"] = percent_retention
        if retention_note_ref:
            line["retention_note_ref"] = retention_note_ref
        with contextlib.ExitStack() as stack:
            stack.enter_context(pm_service._pm_transition_context("__OPENING_CUTOVER__"))
            doc = frappe.get_doc(
                {
                    "doctype": "Progress Measurement",
                    "project": self.project,
                    "boq_header": header,
                    "measurement_type": "Opening Measurement",
                    "measurement_date": date_value,
                    "period_cutoff_date": date_value,
                    "status": "Accepted",
                    "is_system_opening": 1,
                    "imported_by": "Administrator",
                    "imported_on": imported_on,
                    "lines": [line],
                }
            ).insert(ignore_permissions=True)
        return doc.name

    def _f4_accept_period_for(
        self, header, item, stage, unit, raw_value, *, date_value, measurement_type="Regular Period"
    ):
        self._as("site")
        doc = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": header,
                "measurement_type": measurement_type,
                "measurement_date": date_value,
                "period_cutoff_date": date_value,
                "lines": [
                    {
                        "boq_item": item,
                        "boq_item_stage": stage,
                        "project_location": unit,
                        "entry_mode": "Cumulative",
                        "entered_value_raw": str(raw_value),
                    }
                ],
            }
        ).insert()
        pm_api.submit_progress_measurement(doc.name)
        self._as("qs")
        result = pm_api.accept_progress_measurement(doc.name)
        self.assertTrue(result["success"])
        return doc.name

    def _f4_accept_line_for_header(
        self,
        header,
        item,
        stage,
        unit,
        raw_value,
        *,
        date_value,
        entry_mode="Cumulative",
        percent_retention=None,
        retention_is_explicit=None,
        retention_note_ref=None,
        backdate_accepted_on=None,
    ):
        self._as("site")
        line = {
            "boq_item": item,
            "boq_item_stage": stage,
            "project_location": unit,
            "entry_mode": entry_mode,
            "entered_value_raw": str(raw_value),
        }
        if percent_retention is not None:
            line["percent_retention"] = percent_retention
        if retention_is_explicit is not None:
            line["retention_is_explicit"] = 1 if int(retention_is_explicit) else 0
        if retention_note_ref:
            line["retention_note_ref"] = retention_note_ref
        doc = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": self.project,
                "boq_header": header,
                "measurement_type": "Regular Period",
                "measurement_date": date_value,
                "period_cutoff_date": date_value,
                "lines": [line],
            }
        ).insert()
        pm_api.submit_progress_measurement(doc.name)
        self._as("qs")
        result = pm_api.accept_progress_measurement(doc.name)
        self.assertTrue(result["success"])
        if backdate_accepted_on:
            frappe.set_user("Administrator")
            frappe.db.set_value(
                "Progress Measurement",
                doc.name,
                {
                    "qs_accepted_on": backdate_accepted_on,
                    "qs_reviewed_on": backdate_accepted_on,
                },
                update_modified=False,
            )
        return doc.name

    def _f4_create_and_approve(
        self,
        header,
        period_start,
        cutoff,
        *,
        item_overrides=None,
        invalid_attempts=None,
        prepared_ipc=None,
    ):
        self._as("qs")
        ipc = prepared_ipc or ipc_service.prepare_ipc_calculation(
            header,
            period_start,
            cutoff,
            cutoff_date=cutoff,
        )
        ipc_service.submit_ipc_for_certification(ipc.name)
        self._as("finance")
        ipc_service.verify_ipc_finance("IPC Calculation", ipc.name)
        self._as("qs")
        for bad_overrides, pattern in invalid_attempts or ():
            with self.assertRaisesRegex(frappe.ValidationError, pattern):
                ipc_service.record_consultant_certification(
                    ipc.name,
                    certification_basis="Internal Only",
                    item_overrides=bad_overrides,
                )
        ipc_service.record_consultant_certification(
            ipc.name,
            certification_basis="Internal Only",
            item_overrides=item_overrides,
        )
        self._as("finance")
        ipc_service.verify_ipc_finance("IPC Calculation", ipc.name)
        if item_overrides:
            # Commercial approval must be independent from Finance/preparer.
            self._as("finance")
            with self.assertRaises(frappe.PermissionError):
                ipc_service.approve_ipc_commercial(ipc.name)
        self._as("commercial")
        return ipc_service.approve_ipc_commercial(ipc.name)

    def test_f4_t12_prepare_submit_mismatch_omission_gates_gated(self):
        self._f4_ipc_fixture()
        cutoff = self.timeline["next_cutoff"]
        frappe.set_user("Administrator")
        access.clear_request_cache()
        handoff = handoff_service.get_ipc_handoff_snapshot(self.header, cutoff)
        legacy = pm_api.get_accepted_progress_as_of(self.header, cutoff)
        aligned = location_ipc_evidence.assert_cutoff_readers_agree(
            self.header, cutoff, handoff, locking=True, governed=True
        )
        self.assertTrue(aligned.get("aligned"))
        summary = location_ipc_evidence.reconcile_location_ledger_to_item_totals(
            self.header, cutoff, handoff, locking=True
        )
        self.assertEqual(summary["item_totals"][self.item.name], "113.00")
        self.assertAlmostEqual(float(handoff["items"][0]["cum_accepted_measured_qty"]), 113.0, places=2)
        self.assertAlmostEqual(float(legacy["items"][0]["cum_accepted_measured_qty"]), 113.0, places=2)
        # Omitted or duplicated source-line identities block even at unchanged total.
        omitted = copy.deepcopy(handoff)
        omitted["included_pm_line_ids"].pop()
        with self.assertRaisesRegex(frappe.ValidationError, "completeness/uniqueness"):
            location_ipc_evidence.reconcile_location_ledger_to_item_totals(
                self.header, cutoff, omitted, locking=False
            )
        duplicated = copy.deepcopy(handoff)
        duplicated["included_pm_line_ids"].append(duplicated["included_pm_line_ids"][0])
        with self.assertRaisesRegex(frappe.ValidationError, "duplicate source line"):
            location_ipc_evidence.reconcile_location_ledger_to_item_totals(
                self.header, cutoff, duplicated, locking=False
            )
        unit_shift = copy.deepcopy(handoff)
        nodes = {
            row["project_location"]: row
            for row in unit_shift["items"][0]["evidence_nodes"]
            if row.get("project_location")
        }
        nodes[self.units["SA-001"]]["cum_accepted_measured_qty"] = "50"
        nodes[self.units["SA-003"]]["cum_accepted_measured_qty"] = "8"
        unit_shift["items"][0]["cum_accepted_measured_qty"] = "113"
        with self.assertRaisesRegex(frappe.ValidationError, "unit '"):
            location_ipc_evidence.reconcile_location_ledger_to_item_totals(
                self.header, cutoff, unit_shift, locking=False
            )
        # 113.01 / 113.50 drifted handoff is rejected at prepare.
        real_get = ipc_service.get_ipc_handoff_snapshot
        for bad in ("113.01", "113.50"):

            def drifted(header_name, cutoff_date, *, locking=False, _bad=bad):
                payload = copy.deepcopy(real_get(header_name, cutoff_date, locking=locking))
                payload["items"][0]["cum_accepted_measured_qty"] = _bad
                return payload

            with patch("construction.services.ipc_service.get_ipc_handoff_snapshot", side_effect=drifted):
                self._as("qs")
                with self.assertRaisesRegex(frappe.ValidationError, "113.00"):
                    ipc_service.prepare_ipc_calculation(
                        self.header,
                        self.timeline["history_date"],
                        cutoff,
                        cutoff_date=cutoff,
                    )
        # Fresh prepare and submit mismatch checks (drifted handoff) plus real source tamper.
        self._as("qs")
        ipc = ipc_service.prepare_ipc_calculation(
            self.header, self.timeline["history_date"], cutoff, cutoff_date=cutoff
        )
        self.assertAlmostEqual(float(ipc.items[0].accepted_measured_cum_qty), 113.0, places=2)
        for bad in ("113.01", "113.50"):

            def drifted_submit(header_name, cutoff_date, *, locking=False, _bad=bad):
                payload = copy.deepcopy(real_get(header_name, cutoff_date, locking=locking))
                payload["items"][0]["cum_accepted_measured_qty"] = _bad
                return payload

            self._as("qs")
            with patch(
                "construction.services.ipc_service.get_ipc_handoff_snapshot",
                side_effect=drifted_submit,
            ):
                with self.assertRaisesRegex(frappe.ValidationError, "113.00"):
                    ipc_service.submit_ipc_for_certification(ipc.name)
        period_line = frappe.db.sql(
            "SELECT line.name FROM `tabProgress Measurement Line` line "
            "INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent "
            "WHERE pm.boq_header = %s AND pm.status = 'Accepted' "
            "AND COALESCE(pm.is_system_opening, 0) = 0 "
            "AND line.project_location = %s ORDER BY pm.name DESC LIMIT 1",
            (self.header, self.units["SA-001"]),
            as_dict=True,
        )[0]
        for bad_delta in (10.01, 10.50):
            frappe.db.set_value(
                "Progress Measurement Line",
                period_line["name"],
                "period_qty_delta",
                bad_delta,
                update_modified=False,
            )
            self._as("qs")
            with self.assertRaises(frappe.ValidationError):
                ipc_service.submit_ipc_for_certification(ipc.name)
            frappe.db.set_value(
                "Progress Measurement Line",
                period_line["name"],
                "period_qty_delta",
                10.0,
                update_modified=False,
            )
        self._as("qs")
        ipc_service.submit_ipc_for_certification(ipc.name)
        self.assertEqual(
            frappe.db.get_value("IPC Calculation", ipc.name, "status"), "Submitted for Certification"
        )

    def test_f4_t14_e05_three_branches_live_gated(self):
        # Branch A uses the main E04 fixture (113 accepted; next measured 158).
        self._f4_ipc_fixture()
        self.assertEqual(self.currency, "EGP")
        self.assertEqual(frappe.db.get_value("Company", self.company, "default_currency"), "EGP")
        customer = self._f4_make_customer()
        cutoff = self.timeline["next_cutoff"]
        next_cutoff = frappe.utils.add_days(cutoff, 5)
        next_period_start = frappe.utils.add_days(cutoff, 1)
        branch_inputs = {
            "A": (
                self.header,
                self.item.name,
                self.stage,
                {code: unit for code, unit in self.units.items()},
                None,
            ),
        }
        for branch, target in (("B", "100"), ("C", "120")):
            tag = f"E5{branch}"
            header, item, stage, units = self._f4_create_governed_header(
                tag, unit_count=3, item_qty=300, rate=1200, standard_qty="100.00"
            )
            codes = sorted(units)
            for code, qty in zip(codes, (30.0, 40.0, 20.0), strict=True):
                self._f4_insert_unit_opening(
                    header,
                    item,
                    stage,
                    units[code],
                    code,
                    qty,
                    date_value=self.timeline["history_date"],
                    imported_on=self.timeline["history_ts"],
                    stage_planned_qty=300,
                )
            contract_ref = f"CTR-E05-{branch}-{self.suffix}"
            profile = self._f4_profile_for_header(
                header, contract_ref=contract_ref, customer=customer, retention_pct="0"
            )
            self.assertEqual(profile.company, self.company)
            self.assertEqual(profile.currency, "EGP")
            self._as("qs")
            opening = ipc_service.create_opening_baseline_ipc(
                header,
                self.timeline["history_date"],
                items_payload=[{"boq_item": item, "current_certified_cum_qty": 90}],
            )
            self._as("finance")
            ipc_service.verify_opening_baseline_finance(opening.name)
            self._as("contracts")
            ipc_service.lock_opening_baseline_ipc(opening.name)
            for code, raw in zip(codes, ("40.00", "55.00", "18.00"), strict=True):
                self._f4_accept_period_for(header, item, stage, units[code], raw, date_value=cutoff)
            override = [
                {
                    "boq_item": item,
                    "current_certified_cum_qty": target,
                    "override_reason_code": "Consultant Disputed Qty",
                    "override_reason": f"E05 branch {branch} item-level variance",
                    **({"supporting_evidence": "/private/files/e05-support.pdf"} if branch == "C" else {}),
                }
            ]
            branch_inputs[branch] = (header, item, stage, units, override)

        branch_results = {}
        for branch in ("A", "B", "C"):
            header, item, stage, units, override = branch_inputs[branch]
            profile_row = frappe.db.get_value(
                "Contract Commercial Profile",
                {"boq_header": header},
                ["company", "currency"],
                as_dict=True,
            )
            self.assertIsNotNone(profile_row)
            self.assertEqual(profile_row.company, self.company)
            self.assertEqual(profile_row.currency, "EGP")
            invalid_attempts = []
            if branch == "B":
                invalid_attempts.append(([{"boq_item": item, "current_certified_cum_qty": "100"}], "reason"))
            elif branch == "C":
                invalid_attempts.append(
                    (
                        [
                            {
                                "boq_item": item,
                                "current_certified_cum_qty": "120",
                                "override_reason_code": "Consultant Disputed Qty",
                                "override_reason": "E05 branch C excess certification",
                            }
                        ],
                        "supporting evidence",
                    )
                )
            approved1 = self._f4_create_and_approve(
                header,
                self.timeline["history_date"],
                cutoff,
                item_overrides=override,
                invalid_attempts=invalid_attempts,
            )
            self.assertEqual(approved1.company, self.company)
            self.assertEqual(approved1.currency, "EGP")
            row1 = approved1.items[0]
            if branch == "A":
                self.assertAlmostEqual(float(row1.current_certified_cum_qty), 113.0, places=2)
                self.assertAlmostEqual(float(row1.period_certified_qty), 23.0, places=2)
                self.assertAlmostEqual(float(row1.period_approved_value), 27600.0, places=2)
                self.assertAlmostEqual(float(row1.uncertified_wip_qty), 0.0, places=2)
            elif branch == "B":
                self.assertAlmostEqual(float(row1.current_certified_cum_qty), 100.0, places=2)
                self.assertAlmostEqual(float(row1.period_certified_qty), 10.0, places=2)
                self.assertAlmostEqual(float(row1.period_approved_value), 12000.0, places=2)
                self.assertAlmostEqual(float(row1.uncertified_wip_qty), 13.0, places=2)
                self.assertAlmostEqual(
                    float(row1.uncertified_wip_qty) * float(row1.applicable_rate), 15600.0, places=2
                )
                self.assertAlmostEqual(
                    sum(float(s.cum_accepted_qty) for s in approved1.measurement_snapshots), 113.0, places=2
                )
            else:
                self.assertAlmostEqual(float(row1.current_certified_cum_qty), 120.0, places=2)
                self.assertAlmostEqual(float(row1.period_certified_qty), 30.0, places=2)
                self.assertAlmostEqual(float(row1.period_approved_value), 36000.0, places=2)
                excess_qty = float(row1.current_certified_cum_qty) - float(row1.accepted_measured_cum_qty)
                self.assertAlmostEqual(excess_qty, 7.0, places=2)
                self.assertAlmostEqual(excess_qty * float(row1.applicable_rate), 8400.0, places=2)
                self.assertAlmostEqual(
                    sum(float(s.cum_accepted_qty) for s in approved1.measurement_snapshots), 113.0, places=2
                )
            codes = sorted(units)
            for code, raw in zip(codes, ("55.00", "70.00", "33.00"), strict=True):
                self._f4_accept_period_for(header, item, stage, units[code], raw, date_value=next_cutoff)
            approved2 = self._f4_create_and_approve(
                header, next_period_start, next_cutoff, item_overrides=None
            )
            self.assertEqual(approved2.company, self.company)
            self.assertEqual(approved2.currency, "EGP")
            row2 = approved2.items[0]
            expected_next = {"A": 45.0, "B": 58.0, "C": 38.0}[branch]
            expected_value = {"A": 54000.0, "B": 69600.0, "C": 45600.0}[branch]
            self.assertAlmostEqual(float(row2.current_certified_cum_qty), 158.0, places=2)
            self.assertAlmostEqual(float(row2.period_certified_qty), expected_next, places=2)
            self.assertAlmostEqual(float(row2.period_approved_value), expected_value, places=2)
            total_qty = float(row1.period_certified_qty) + float(row2.period_certified_qty)
            total_val = float(row1.period_approved_value) + float(row2.period_approved_value)
            self.assertAlmostEqual(total_qty, 68.0, places=2)
            self.assertAlmostEqual(total_val, 81600.0, places=2)
            self.assertAlmostEqual(total_val, 81600.0, places=2)
            branch_results[branch] = {
                "currency": approved1.currency,
                "first_qty": float(row1.period_certified_qty),
                "first_value": float(row1.period_approved_value),
                "next_qty": float(row2.period_certified_qty),
                "next_value": float(row2.period_approved_value),
                "total_qty": total_qty,
                "total_value": total_val,
            }
        self.assertEqual(set(branch_results), {"A", "B", "C"})
        self._emit_egp_evidence(
            "T14_E05",
            {
                "company_currency": frappe.db.get_value("Company", self.company, "default_currency"),
                "branches": branch_results,
                "expected_each_total_qty": 68.0,
                "expected_each_total_value_egp": 81600.0,
            },
        )

    def test_f4_t15_e06_weighted_qs_deduction_live_gated(self):
        self.users["finance"] = self._make_f3_user(
            "finance", ["Accountant", "Accounts Manager", "Accounts User"], qs_project=True
        )
        self.users["commercial"] = self._make_f3_user("commercial", ["Construction Owner"], qs_project=True)
        frappe.set_user("Administrator")
        frappe.db.set_single_value("Construction Settings", "enable_ipc_certification", 1)
        header, item, stage, units = self._f4_create_governed_header(
            "E6", unit_count=5, item_qty=500, rate=1300, standard_qty="100.00"
        )
        codes = sorted(units)
        customer = self._f4_make_customer()
        self.assertEqual(frappe.db.get_value("Company", self.company, "default_currency"), "EGP")
        profile = self._f4_profile_for_header(
            header,
            contract_ref=f"CTR-E06-{self.suffix}",
            customer=customer,
            retention_pct="0",
            deduction_mode="weighted",
        )
        self.assertEqual(profile.company, self.company)
        self.assertEqual(profile.currency, "EGP")
        self._as("qs")
        opening = ipc_service.create_opening_baseline_ipc(
            header,
            self.timeline["history_date"],
            items_payload=[{"boq_item": item, "current_certified_cum_qty": 0}],
        )
        self._as("finance")
        ipc_service.verify_opening_baseline_finance(opening.name)
        self._as("contracts")
        ipc_service.lock_opening_baseline_ipc(opening.name)
        retention_by_code = {
            codes[0]: ("0", 1),
            codes[1]: ("15", 1),
            codes[2]: ("20", 1),
            codes[3]: ("5", 1),
            codes[4]: ("0", 0),
        }
        qty_by_code = dict(zip(codes, (140.0, 120.0, 70.0, 40.0, 0.0), strict=True))
        for code in codes:
            ret, explicit = retention_by_code[code]
            self._f4_insert_unit_opening(
                header,
                item,
                stage,
                units[code],
                code,
                qty_by_code[code],
                date_value=self.timeline["history_date"],
                imported_on=self.timeline["history_ts"],
                stage_planned_qty=500,
                percent_retention=ret,
                retention_is_explicit=explicit,
                retention_note_ref=f"E06-{code}",
            )
        cutoff = self.timeline["cutoff"]
        # Latest accepted note before cutoff changes unit 2 from 15% to 10%.
        self._f4_accept_line_for_header(
            header,
            item,
            stage,
            units[codes[1]],
            "120.00",
            date_value=cutoff,
            percent_retention="10",
            retention_is_explicit=1,
            retention_note_ref="E06-NOTE-10",
            backdate_accepted_on=f"{cutoff} 10:00:00",
        )
        # A later-accepted note after cutoff (30%) must not affect the cutoff note.
        self._f4_accept_line_for_header(
            header,
            item,
            stage,
            units[codes[1]],
            "120.00",
            date_value=cutoff,
            percent_retention="30",
            retention_is_explicit=1,
            retention_note_ref="E06-LATE-30",
        )
        frappe.set_user("Administrator")
        self._as("qs")
        ipc = ipc_service.prepare_ipc_calculation(
            header,
            self.timeline["history_date"],
            cutoff,
            cutoff_date=cutoff,
        )
        row = ipc.items[0]
        self.assertAlmostEqual(float(row.accepted_measured_cum_qty), 370.0, places=2)
        self.assertAlmostEqual(float(row.gross_certified_value), 481000.0, places=2)
        self.assertAlmostEqual(float(row.deduction_value), 36400.0, places=2)
        self.assertAlmostEqual(float(row.net_value_after_deduction), 444600.0, places=2)
        self.assertAlmostEqual(float(row.deduction_value), 36400.0, places=2)
        snaps = {snap.project_location: snap for snap in ipc.measurement_snapshots}
        self.assertEqual(int(snaps[units[codes[0]]].retention_is_explicit), 1)
        self.assertAlmostEqual(float(snaps[units[codes[0]]].percent_retention), 0.0, places=2)
        self.assertEqual(int(snaps[units[codes[4]]].retention_is_explicit), 0)
        self.assertAlmostEqual(float(snaps[units[codes[4]]].percent_retention), 0.0, places=2)
        self.assertEqual(int(snaps[units[codes[1]]].retention_is_explicit), 1)
        self.assertAlmostEqual(float(snaps[units[codes[1]]].percent_retention), 10.0, places=2)
        # Durable persisted presence on the source lines.
        line_flags = {}
        for code in (codes[0], codes[4]):
            line = frappe.db.sql(
                "SELECT line.retention_is_explicit, line.percent_retention "
                "FROM `tabProgress Measurement Line` line "
                "INNER JOIN `tabProgress Measurement` pm ON pm.name = line.parent "
                "WHERE pm.boq_header = %s AND pm.measurement_type = 'Opening Measurement' "
                "AND line.project_location = %s LIMIT 1",
                (header, units[code]),
                as_dict=True,
            )[0]
            line_flags[code] = (int(line["retention_is_explicit"]), float(line["percent_retention"]))
        self.assertEqual(line_flags[codes[0]], (1, 0.0))
        self.assertEqual(line_flags[codes[4]], (0, 0.0))
        approved = self._f4_create_and_approve(
            header, self.timeline["history_date"], cutoff, prepared_ipc=ipc
        )
        self.assertEqual(approved.company, self.company)
        self.assertEqual(approved.currency, "EGP")
        self.assertAlmostEqual(float(approved.approved_net_payable), 444600.0, places=2)
        self.assertAlmostEqual(float(approved.items[0].gross_certified_value), 481000.0, places=2)
        self.assertAlmostEqual(float(approved.items[0].deduction_value), 36400.0, places=2)
        self.assertAlmostEqual(float(approved.items[0].net_value_after_deduction), 444600.0, places=2)
        self.assertAlmostEqual(float(approved.approved_net_payable), 444600.0, places=2)
        retention_components = {}
        for summary_row in approved.financial_summary:
            if summary_row.component_type in ("Initial Retention", "Final Retention"):
                self.assertAlmostEqual(float(summary_row.approved_amount), 0.0, places=2)
                retention_components[summary_row.component_type] = float(summary_row.approved_amount)
        self._emit_egp_evidence(
            "T15_E06",
            {
                "company_currency": frappe.db.get_value("Company", self.company, "default_currency"),
                "profile_currency": profile.currency,
                "certificate_currency": approved.currency,
                "accepted_measured_cum_qty": float(row.accepted_measured_cum_qty),
                "gross_certified_value_egp": float(approved.items[0].gross_certified_value),
                "qs_deduction_value_egp": float(approved.items[0].deduction_value),
                "net_value_after_deduction_egp": float(approved.items[0].net_value_after_deduction),
                "approved_net_payable_egp": float(approved.approved_net_payable),
                "retention_component_approved_amounts": retention_components,
            },
        )

    def test_f4_t17_combined_certificate_single_invoice_and_trace_gated(self):
        self.users["finance"] = self._make_f3_user(
            "finance", ["Accountant", "Accounts Manager", "Accounts User"], qs_project=True
        )
        self.users["commercial"] = self._make_f3_user("commercial", ["Construction Owner"], qs_project=True)
        frappe.set_user("Administrator")
        frappe.db.set_single_value("Construction Settings", "enable_ipc_certification", 1)
        ledger = self._f4_prepare_ledger_fixture()
        self.assertEqual(frappe.db.get_value("Company", self.company, "default_currency"), "EGP")
        self.assertEqual(ledger["company"], self.company)
        self.assertEqual(ledger["currency"], "EGP")
        customer = ledger["customer"]
        contract_ref = f"CTR-F4C-{self.suffix}"
        self._approve_policy("Location Based", effective_date=self.timeline["history_date"])
        self._create_unit_openings(
            {"SA-001": 30.0, "SA-002": 40.0, "SA-003": 20.0},
            date_value=self.timeline["history_date"],
            imported_on=self.timeline["history_ts"],
        )
        self._accept_sheet(
            [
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
            ]
        )
        ta_header, ta_item, ta_stage, ta_unit = self._f4_create_second_header("TA")
        tb_header, tb_item, tb_stage, tb_unit = self._f4_create_second_header("TB")
        for prefix, header_name, item_name, stage_name, unit_name, unit_code in (
            ("TA", ta_header, ta_item, ta_stage, ta_unit, "TA-001"),
            ("TB", tb_header, tb_item, tb_stage, tb_unit, "TB-001"),
        ):
            self._f4_insert_unit_opening(
                header_name,
                item_name,
                stage_name,
                unit_name,
                unit_code,
                10,
                date_value=self.timeline["history_date"],
                imported_on=self.timeline["history_ts"],
            )
            self._f4_accept_period_for(
                header_name,
                item_name,
                stage_name,
                unit_name,
                "15.00",
                date_value=self.timeline["next_cutoff"],
            )
        self._f4_profile_for_header(
            self.header, contract_ref=contract_ref, customer=customer, retention_pct="0"
        )
        for header_name in (ta_header, tb_header):
            self._f4_profile_for_header(
                header_name, contract_ref=contract_ref, customer=customer, retention_pct="0"
            )
        profiles = frappe.get_all(
            "Contract Commercial Profile",
            filters={"contract_reference": contract_ref},
            fields=["company", "currency"],
        )
        self.assertEqual(len(profiles), 3)
        self.assertEqual({(r.company, r.currency) for r in profiles}, {(self.company, "EGP")})
        member_headers = [self.header, ta_header, tb_header]
        self._as("qs")
        opening_cert = ipc_service.create_contract_opening_certificate(
            member_headers,
            self.timeline["history_date"],
            lead_boq_header=self.header,
            contract_reference=contract_ref,
            items_payload_by_header={
                self.header: [{"boq_item": self.item.name, "current_certified_cum_qty": "90"}],
                ta_header: [{"boq_item": ta_item, "current_certified_cum_qty": "10"}],
                tb_header: [{"boq_item": tb_item, "current_certified_cum_qty": "10"}],
            },
        )
        self._as("finance")
        ipc_service.verify_contract_certificate_finance(opening_cert.name)
        self._as("contracts")
        ipc_service.lock_contract_opening_certificate(opening_cert.name)
        self._as("qs")
        cert = ipc_service.prepare_contract_certificate(
            member_headers,
            self.timeline["history_date"],
            self.timeline["next_cutoff"],
            cutoff_date=self.timeline["next_cutoff"],
            lead_boq_header=self.header,
            contract_reference=contract_ref,
        )
        self.assertEqual(len(cert.members), 3)
        for member in cert.members:
            member_doc = frappe.get_doc("IPC Calculation", member.ipc_calculation)
            self.assertTrue(any(snap.project_location for snap in (member_doc.measurement_snapshots or ())))
        ipc_service.submit_contract_certificate(cert.name)
        self._as("finance")
        ipc_service.verify_ipc_finance("IPC Contract Certificate", cert.name)
        self._as("qs")
        ipc_service.record_contract_consultant_certification(cert.name, certification_basis="Internal Only")
        self._as("finance")
        ipc_service.verify_ipc_finance("IPC Contract Certificate", cert.name)
        self._as("commercial")
        approved = ipc_service.approve_contract_certificate_commercial(cert.name)
        self.assertEqual(approved.status, "Commercial Approved")
        self.assertEqual(approved.company, self.company)
        self.assertEqual(approved.currency, "EGP")
        self.assertAlmostEqual(float(approved.approved_net_payable), 37600.0, places=2)
        # One active summary invoice only; no double billing of the combined certificate.
        self._as("finance")
        si = self._f4_build_sales_invoice(
            approved,
            net_amount=approved.approved_net_payable,
            vat_amount=0,
            ledger=ledger,
        ).insert()
        si.submit()
        self.assertAlmostEqual(float(si.grand_total), 37600.0, places=2)
        self.assertEqual(si.company, self.company)
        self.assertEqual(si.currency, "EGP")
        self.assertEqual(si.party_account_currency, "EGP")
        self.assertEqual(si.debit_to, ledger["receivable"])
        si_gl = frappe.db.sql(
            "SELECT DISTINCT account, account_currency, company FROM `tabGL Entry` "
            "WHERE voucher_type='Sales Invoice' AND voucher_no=%s AND is_cancelled=0",
            (si.name,),
            as_dict=True,
        )
        self.assertEqual({r["account"] for r in si_gl}, {ledger["receivable"], ledger["income"]})
        self.assertEqual({r["account_currency"] for r in si_gl}, {"EGP"})
        self.assertEqual({r["company"] for r in si_gl}, {self.company})
        cert_after = frappe.get_doc("IPC Contract Certificate", approved.name)
        self.assertEqual(cert_after.linked_sales_invoice, si.name)
        self.assertEqual(cert_after.active_invoice_lock, si.name)
        with self.assertRaises(frappe.ValidationError):
            self._f4_build_sales_invoice(
                approved,
                net_amount=approved.approved_net_payable,
                vat_amount=0,
                ledger=ledger,
            ).insert()
        # Trace voucher/invoice -> combined member header -> frozen villa evidence, no villa cash.
        trace = ipc_service.trace_ipc_evidence("Sales Invoice", si.name)
        self.assertEqual(trace["invoices"][0]["name"], si.name)
        self.assertEqual(len(trace["certificates"]), 1)
        cert_trace = trace["certificates"][0]
        self.assertEqual(cert_trace["company"], self.company)
        self.assertEqual(cert_trace["currency"], "EGP")
        self.assertEqual(
            {member["boq_header"] for member in cert_trace["members"]},
            {self.header, ta_header, tb_header},
        )
        self.assertIn("no villa cash allocation", trace["cash_attribution"].lower())
        for member in cert_trace["members"]:
            for item_row in member["items"]:
                for unit in item_row["unit_evidence"]:
                    self.assertNotIn("cash", json.dumps(unit).lower())
                    self.assertNotIn("payment", json.dumps(unit).lower())
        self.assertTrue(any(member["items"][0]["unit_evidence"] for member in cert_trace["members"]))
        self._emit_egp_evidence(
            "T17_COMBINED",
            {
                "company_currency": frappe.db.get_value("Company", self.company, "default_currency"),
                "profile_currencies": sorted({r["currency"] for r in profiles}),
                "certificate_currency": approved.currency,
                "certificate_approved_net_payable_egp": float(approved.approved_net_payable),
                "sales_invoice_currency": si.currency,
                "sales_invoice_party_account_currency": si.party_account_currency,
                "sales_invoice_grand_total_egp": float(si.grand_total),
                "active_invoice_lock_equals_linked_invoice": (
                    cert_after.active_invoice_lock == cert_after.linked_sales_invoice == si.name
                ),
                "gl_accounts": sorted(
                    [
                        {
                            "account_currency": r["account_currency"],
                            "company_currency": frappe.db.get_value(
                                "Company", r["company"], "default_currency"
                            ),
                        }
                        for r in si_gl
                    ],
                    key=lambda x: x["account_currency"],
                ),
                "trace_certificate_company_matches": cert_trace["company"] == self.company,
                "trace_certificate_currency": cert_trace["currency"],
                "cash_attribution": trace["cash_attribution"],
                "member_headers_count": len(cert_trace["members"]),
            },
        )

    def _f4_set_pe_ledger_accounts(self, pe, ledger):
        self.assertEqual(ledger.get("currency"), "EGP")
        self.assertEqual(frappe.db.get_value("Company", ledger["company"], "default_currency"), "EGP")
        pe.company = ledger["company"]
        pe.paid_from = ledger["receivable"]
        pe.paid_from_account_type = "Receivable"
        pe.paid_from_account_currency = "EGP"
        pe.paid_to = ledger["cash"]
        pe.paid_to_account_type = "Cash"
        pe.paid_to_account_currency = "EGP"
        pe.cost_center = ledger["cost_center"]
        pe.project = self.project
        for ref in pe.get("references") or ():
            ref.account = ledger["receivable"]
        return pe

    def test_f4_t18_e07_settlement_and_denials_gated(self):
        opening = self._f4_ipc_fixture(retention_pct="5")
        ledger = self._f4_prepare_ledger_fixture()
        self.assertEqual(self.currency, "EGP")
        self.assertEqual(frappe.db.get_value("Company", self.company, "default_currency"), "EGP")
        self.assertEqual(ledger["company"], self.company)
        self.assertEqual(ledger["currency"], "EGP")
        self.assertEqual(opening.company, self.company)
        self.assertEqual(opening.currency, "EGP")
        profile_row = frappe.db.get_value(
            "Contract Commercial Profile",
            {"boq_header": self.header},
            ["company", "currency"],
            as_dict=True,
        )
        self.assertIsNotNone(profile_row)
        self.assertEqual(profile_row.company, self.company)
        self.assertEqual(profile_row.currency, "EGP")
        cutoff = self.timeline["next_cutoff"]
        self._as("qs")
        ipc = ipc_service.prepare_ipc_calculation(
            self.header,
            self.timeline["history_date"],
            cutoff,
            cutoff_date=cutoff,
        )
        self.assertEqual(ipc.company, self.company)
        self.assertEqual(ipc.currency, "EGP")
        ipc_service.submit_ipc_for_certification(ipc.name)
        self._as("finance")
        ipc_service.verify_ipc_finance("IPC Calculation", ipc.name)
        self._as("qs")
        ipc_service.record_consultant_certification(
            ipc.name,
            certification_basis="Internal Only",
            summary_overrides=[
                {
                    "component_type": "Initial Retention",
                    "owner_certified_amount": "1380.00",
                    "approved_amount": "1380.00",
                }
            ],
            net_override_reason_code="Retention Adjustment",
            net_override_reason="E07 5% retention on certified movement",
        )
        self._as("finance")
        ipc_service.verify_ipc_finance("IPC Calculation", ipc.name)
        self._as("commercial")
        approved = ipc_service.approve_ipc_commercial(ipc.name)
        self.assertEqual(approved.company, self.company)
        self.assertEqual(approved.currency, "EGP")
        self.assertAlmostEqual(float(approved.approved_net_payable), 26220.0, places=2)
        # Never reuse or edit an existing company mapping; the synthetic profile is
        # created and approved by the scoped Finance actor inside the rollback fixture.
        self.assertFalse(
            frappe.db.exists("IPC Financial Account Profile", {"company": self.company}),
            "pre-existing IPC Financial Account Profile must not be modified by the FD-21 fixture",
        )
        from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

        from construction.services import ipc_register

        self._as("finance")
        finance_user = frappe.session.user
        self.assertNotEqual(finance_user, "Administrator")
        self.assertIn("Accountant", frappe.get_roles(finance_user))
        finance_scope = frappe.db.get_value(
            "User Scope Context",
            {"user": finance_user},
            ["company", "project"],
            as_dict=True,
        )
        self.assertIsNotNone(finance_scope)
        self.assertEqual(finance_scope.company, self.company)
        self.assertEqual(finance_scope.project, self.project)
        account_profile = frappe.get_doc(
            {
                "doctype": "IPC Financial Account Profile",
                "company": self.company,
                "status": "Approved",
                "company_currency": "EGP",
                "accounts": [
                    {
                        "component_type": "Initial Retention",
                        "account": ledger["retention"],
                        "cost_center": ledger["cost_center"],
                    }
                ],
                "notes": f"FD-21 F4 EGP isolated synthetic fixture {self.suffix}",
            }
        ).insert()
        self.assertEqual(account_profile.approved_by, finance_user)
        self.assertEqual(account_profile.status, "Approved")
        self.assertEqual(account_profile.owner, finance_user)
        self.assertEqual(account_profile.company, self.company)
        self.assertEqual(account_profile.company_currency, "EGP")
        retention_account = ledger["retention"]
        debit_to = ledger["receivable"]
        cash_account = ledger["cash"]
        # Build and post one summary Sales Invoice (EGP 27,600 gross) for the approved certificate.
        si = self._f4_build_sales_invoice(
            approved,
            net_amount="27600.00",
            vat_amount="0.00",
            ledger=ledger,
        ).insert()
        si.submit()
        si.reload()
        self.assertEqual(si.owner, finance_user)
        self.assertEqual(si.company, self.company)
        self.assertEqual(si.currency, "EGP")
        self.assertEqual(si.party_account_currency, "EGP")
        self.assertEqual(si.debit_to, debit_to)
        self.assertAlmostEqual(float(si.outstanding_amount), 27600.0, places=2)
        si_gl = frappe.db.sql(
            "SELECT account, account_currency, company, SUM(debit) AS debit, SUM(credit) AS credit "
            "FROM `tabGL Entry` WHERE voucher_type='Sales Invoice' AND voucher_no=%s "
            "AND is_cancelled=0 GROUP BY account, account_currency, company ORDER BY account",
            (si.name,),
            as_dict=True,
        )
        self.assertEqual(
            {(row["account"], float(row["debit"]), float(row["credit"])) for row in si_gl},
            {(debit_to, 27600.0, 0.0), (ledger["income"], 0.0, 27600.0)},
        )
        self.assertEqual({row["account_currency"] for row in si_gl}, {"EGP"})
        self.assertEqual({row["company"] for row in si_gl}, {self.company})
        approval_date = str(approved.commercial_approval_time)[:10]
        prior_date = frappe.utils.add_days(approval_date, -1)
        # Prior-date receipt is refused through the real Payment Entry insert hook.
        prior_pe = frappe.get_doc(
            {
                "doctype": "Payment Entry",
                "payment_type": "Receive",
                "company": self.company,
                "posting_date": prior_date,
                "reference_no": f"E07-PRIOR-{self.suffix}",
                "reference_date": prior_date,
                "party_type": "Customer",
                "party": approved.customer,
                "project": approved.project,
                "cost_center": ledger["cost_center"],
                "paid_from": debit_to,
                "paid_to": cash_account,
                "paid_amount": 10000.0,
                "received_amount": 10000.0,
                "paid_from_account_currency": "EGP",
                "paid_to_account_currency": "EGP",
                "references": [
                    {
                        "reference_doctype": "Sales Invoice",
                        "reference_name": si.name,
                        "allocated_amount": 10000.0,
                    }
                ],
                "deductions": [],
            }
        )
        with self.assertRaisesRegex(frappe.ValidationError, "precedes final Commercial Approval"):
            prior_pe.insert()
        self.assertFalse(frappe.db.exists("Payment Entry", {"reference_no": f"E07-PRIOR-{self.suffix}"}))
        # First receipt: EGP 10,000 cash together with EGP 1,380 mapped Initial Retention
        # through ONE native Payment Entry deduction (allocated EGP 11,380). No separate JE.
        first_pe = get_payment_entry("Sales Invoice", si.name, party_amount=11380.0)
        self._f4_set_pe_ledger_accounts(first_pe, ledger)
        first_pe.posting_date = approval_date
        first_pe.reference_no = f"E07-FIRST-{self.suffix}"
        first_pe.reference_date = approval_date
        first_pe.paid_amount = 10000.0
        first_pe.received_amount = 10000.0
        self.assertEqual(len(first_pe.references), 1)
        self.assertAlmostEqual(float(first_pe.references[0].allocated_amount), 11380.0, places=2)
        first_pe.append(
            "deductions",
            {
                "account": retention_account,
                "cost_center": ledger["cost_center"],
                "amount": 1380.0,
                "description": "IPC-COMPONENT::Initial Retention",
            },
        )
        first_pe.insert()
        first_pe.submit()
        first_pe.reload()
        self.assertEqual(first_pe.owner, finance_user)
        self.assertEqual(first_pe.company, self.company)
        self.assertEqual(first_pe.paid_from_account_currency, "EGP")
        self.assertEqual(first_pe.paid_to_account_currency, "EGP")
        self.assertAlmostEqual(float(first_pe.paid_amount), 10000.0, places=2)
        self.assertAlmostEqual(float(first_pe.received_amount), 10000.0, places=2)
        self.assertAlmostEqual(float(first_pe.base_paid_amount), 10000.0, places=2)
        self.assertAlmostEqual(float(first_pe.total_allocated_amount), 11380.0, places=2)
        self.assertEqual(len(first_pe.deductions), 1)
        deduction_row = first_pe.deductions[0]
        self.assertEqual(deduction_row.account, retention_account)
        self.assertEqual(deduction_row.cost_center, ledger["cost_center"])
        self.assertAlmostEqual(float(deduction_row.amount), 1380.0, places=2)
        self.assertIn("IPC-COMPONENT::Initial Retention", deduction_row.description or "")
        si.reload()
        self.assertAlmostEqual(float(si.outstanding_amount), 16220.0, places=2)
        # Over-allocation beyond outstanding is refused through the Payment Entry hook.
        over_pe = frappe.get_doc(
            {
                "doctype": "Payment Entry",
                "payment_type": "Receive",
                "company": self.company,
                "posting_date": approval_date,
                "reference_no": f"E07-OVER-{self.suffix}",
                "reference_date": approval_date,
                "party_type": "Customer",
                "party": approved.customer,
                "project": self.project,
                "cost_center": ledger["cost_center"],
                "paid_from": debit_to,
                "paid_to": cash_account,
                "paid_from_account_currency": "EGP",
                "paid_to_account_currency": "EGP",
                "paid_amount": 16221.0,
                "received_amount": 16221.0,
                "references": [
                    {
                        "reference_doctype": "Sales Invoice",
                        "reference_name": si.name,
                        "allocated_amount": 16221.0,
                    }
                ],
                "deductions": [],
            }
        )
        with self.assertRaises(frappe.ValidationError):
            over_pe.insert()
        self.assertFalse(frappe.db.exists("Payment Entry", {"reference_no": f"E07-OVER-{self.suffix}"}))
        # Final receipt EGP 16,220 clears the invoice AR to zero.
        final_pe = get_payment_entry("Sales Invoice", si.name, party_amount=16220.0)
        self._f4_set_pe_ledger_accounts(final_pe, ledger)
        final_pe.posting_date = approval_date
        final_pe.reference_no = f"E07-FINAL-{self.suffix}"
        final_pe.reference_date = approval_date
        final_pe.insert()
        final_pe.submit()
        final_pe.reload()
        self.assertEqual(final_pe.owner, finance_user)
        self.assertEqual(final_pe.company, self.company)
        self.assertEqual(final_pe.paid_from_account_currency, "EGP")
        self.assertEqual(final_pe.paid_to_account_currency, "EGP")
        self.assertAlmostEqual(float(final_pe.paid_amount), 16220.0, places=2)
        self.assertAlmostEqual(float(final_pe.received_amount), 16220.0, places=2)
        self.assertEqual(len(final_pe.deductions), 0)
        si.reload()
        self.assertAlmostEqual(float(si.outstanding_amount), 0.0, places=2)
        # GL and PLE reconcile to E07 in EGP: receivable 0, retention asset 1,380 once
        # (via the first Payment Entry deduction), cash 26,220, invoice 27,600.
        voucher_names = [si.name, first_pe.name, final_pe.name]
        self.assertEqual(frappe.db.count("Journal Entry", {"company": self.company}), 0)
        gl_rows = frappe.db.sql(
            "SELECT account, cost_center, company, account_currency, "
            "SUM(debit) AS debit, SUM(credit) AS credit "
            "FROM `tabGL Entry` WHERE is_cancelled=0 AND voucher_no IN %(names)s "
            "GROUP BY account, cost_center, company, account_currency",
            {"names": tuple(voucher_names)},
            as_dict=True,
        )
        self.assertTrue(gl_rows)
        self.assertEqual(
            {row["account"] for row in gl_rows},
            {ledger["receivable"], ledger["retention"], ledger["cash"], ledger["income"]},
        )
        self.assertEqual({row["cost_center"] for row in gl_rows}, {ledger["cost_center"]})
        self.assertEqual({row["company"] for row in gl_rows}, {self.company})
        self.assertEqual({row["account_currency"] for row in gl_rows}, {"EGP"})
        by_account = {row["account"]: float(row["debit"]) - float(row["credit"]) for row in gl_rows}
        self.assertAlmostEqual(by_account[ledger["receivable"]], 0.0, places=2)
        self.assertAlmostEqual(by_account[ledger["retention"]], 1380.0, places=2)
        self.assertAlmostEqual(by_account[ledger["cash"]], 26220.0, places=2)
        self.assertAlmostEqual(by_account[ledger["income"]], -27600.0, places=2)
        # Actual GL account balances (same source as Trial Balance) stay in EGP.
        balance_rows = frappe.db.sql(
            "SELECT account, account_currency, company, SUM(debit) - SUM(credit) AS net "
            "FROM `tabGL Entry` WHERE is_cancelled=0 AND company=%(company)s "
            "AND account IN %(accounts)s GROUP BY account, account_currency, company",
            {
                "company": self.company,
                "accounts": (
                    ledger["receivable"],
                    ledger["retention"],
                    ledger["cash"],
                    ledger["income"],
                ),
            },
            as_dict=True,
        )
        self.assertTrue(balance_rows)
        self.assertEqual({row["account_currency"] for row in balance_rows}, {"EGP"})
        self.assertEqual({row["company"] for row in balance_rows}, {self.company})
        balances = {row["account"]: float(row["net"]) for row in balance_rows}
        self.assertAlmostEqual(balances[ledger["receivable"]], 0.0, places=2)
        self.assertAlmostEqual(balances[ledger["retention"]], 1380.0, places=2)
        self.assertAlmostEqual(balances[ledger["cash"]], 26220.0, places=2)
        self.assertAlmostEqual(balances[ledger["income"]], -27600.0, places=2)
        retention_gl_rows = frappe.db.sql(
            "SELECT voucher_type, voucher_no, debit, credit, company, account_currency, cost_center "
            "FROM `tabGL Entry` WHERE account=%s AND is_cancelled=0 ORDER BY name",
            (ledger["retention"],),
            as_dict=True,
        )
        self.assertEqual(len(retention_gl_rows), 1)
        retention_gl = retention_gl_rows[0]
        self.assertEqual(retention_gl["voucher_type"], "Payment Entry")
        self.assertEqual(retention_gl["voucher_no"], first_pe.name)
        self.assertAlmostEqual(float(retention_gl["debit"]), 1380.0, places=2)
        self.assertAlmostEqual(float(retention_gl["credit"]), 0.0, places=2)
        self.assertEqual(retention_gl["company"], self.company)
        self.assertEqual(retention_gl["account_currency"], "EGP")
        self.assertEqual(retention_gl["cost_center"], ledger["cost_center"])
        ple_rows = frappe.db.sql(
            "SELECT voucher_type, voucher_no, account, account_currency, company, "
            "amount_in_account_currency FROM `tabPayment Ledger Entry` "
            "WHERE delinked=0 AND account=%(account)s AND party_type='Customer' "
            "AND party=%(party)s AND (voucher_no IN %(names)s OR against_voucher_no IN %(names)s)",
            {
                "account": ledger["receivable"],
                "party": approved.customer,
                "names": tuple(voucher_names),
            },
            as_dict=True,
        )
        self.assertTrue(ple_rows)
        self.assertEqual({row["account_currency"] for row in ple_rows}, {"EGP"})
        self.assertEqual({row["company"] for row in ple_rows}, {self.company})
        ple_sum = sum(float(row["amount_in_account_currency"]) for row in ple_rows)
        self.assertAlmostEqual(ple_sum, 0.0, places=2)
        ple_by_voucher = {}
        for row in ple_rows:
            ple_by_voucher[row["voucher_no"]] = ple_by_voucher.get(row["voucher_no"], 0.0) + float(
                row["amount_in_account_currency"]
            )
        self.assertAlmostEqual(ple_by_voucher[si.name], 27600.0, places=2)
        self.assertAlmostEqual(ple_by_voucher[first_pe.name], -11380.0, places=2)
        self.assertAlmostEqual(ple_by_voucher[final_pe.name], -16220.0, places=2)
        # Voucher -> invoice -> certificate -> BOQ item -> frozen villa evidence; no villa cash.
        trace = ipc_service.trace_ipc_evidence("Payment Entry", final_pe.name)
        self.assertEqual(trace["voucher"]["name"], final_pe.name)
        self.assertEqual(trace["invoices"][0]["name"], si.name)
        self.assertEqual(trace["certificates"][0]["company"], self.company)
        self.assertEqual(trace["certificates"][0]["currency"], "EGP")
        self.assertTrue(trace["certificates"][0]["members"][0]["items"][0]["unit_evidence"])
        self.assertIn("no villa cash allocation", trace["cash_attribution"].lower())
        for item_row in trace["certificates"][0]["members"][0]["items"]:
            for unit in item_row["unit_evidence"]:
                self.assertNotIn("cash", json.dumps(unit).lower())
                self.assertNotIn("payment", json.dumps(unit).lower())
        register = ipc_register.get_ipc_register_report_payload(
            {"company": self.company, "project": self.project}
        )
        self.assertEqual(register.get("mismatch_count"), 0)
        self.assertIn(si.name, json.dumps(register))
        register_rows = [
            row
            for row in (register.get("rows") or ())
            if row.get("certificate_name") == approved.name and not int(row.get("is_member_row") or 0)
        ]
        self.assertEqual(len(register_rows), 1)
        reg_row = register_rows[0]
        self.assertEqual(reg_row["company"], self.company)
        self.assertEqual(reg_row["currency"], "EGP")
        self.assertEqual(reg_row["ar_currency"], "EGP")
        self.assertEqual(reg_row["linked_sales_invoice"], si.name)
        self.assertAlmostEqual(float(reg_row["approved_net_payable"]), 26220.0, places=2)
        self.assertAlmostEqual(float(reg_row["invoice_grand_total"]), 27600.0, places=2)
        self.assertAlmostEqual(float(reg_row["outstanding_amount"]), 0.0, places=2)
        self.assertEqual(int(reg_row["has_reconciliation_mismatch"]), 0)
        role_by_account = {
            debit_to: "receivable",
            retention_account: "retention_asset",
            cash_account: "cash",
            ledger["income"]: "income",
        }

        def _role_rows(rows, value_key=None):
            out = []
            for row in rows:
                item = {
                    "account_role": role_by_account.get(row.get("account"), "other"),
                    "account_currency": row.get("account_currency"),
                    "company_matches": row.get("company") == self.company,
                }
                if value_key:
                    item["net"] = float(row[value_key])
                else:
                    item["debit"] = float(row.get("debit") or 0.0)
                    item["credit"] = float(row.get("credit") or 0.0)
                    item["net"] = item["debit"] - item["credit"]
                out.append(item)
            return out

        self._emit_egp_evidence(
            "T18_E07",
            {
                "company_currency": frappe.db.get_value("Company", self.company, "default_currency"),
                "contract_profile_currency": profile_row.currency,
                "account_profile_company_currency": account_profile.company_currency,
                "certificate_currency": approved.currency,
                "certificate_approved_net_payable_egp": float(approved.approved_net_payable),
                "sales_invoice": {
                    "currency": si.currency,
                    "party_account_currency": si.party_account_currency,
                    "grand_total_egp": float(si.grand_total),
                    "outstanding_after_final_egp": float(si.outstanding_amount),
                    "gl": _role_rows(si_gl),
                },
                "first_receipt": {
                    "currency": first_pe.paid_from_account_currency,
                    "cash_paid_amount_egp": float(first_pe.paid_amount),
                    "allocated_against_invoice_egp": float(first_pe.total_allocated_amount),
                    "deduction_count": len(first_pe.deductions),
                    "mapped_retention_deduction_egp": float(deduction_row.amount),
                    "mapped_retention_account_role": role_by_account.get(deduction_row.account, "other"),
                    "outstanding_after_first_egp": 16220.0,
                },
                "final_receipt": {
                    "currency": final_pe.paid_from_account_currency,
                    "cash_paid_amount_egp": float(final_pe.paid_amount),
                    "deduction_count": len(final_pe.deductions),
                    "outstanding_after_final_egp": float(si.outstanding_amount),
                },
                "gl_by_account": _role_rows(gl_rows),
                "gl_account_balances": _role_rows(balance_rows, value_key="net"),
                "retention_gl_entries_count": len(retention_gl_rows),
                "retention_gl_voucher_type": retention_gl["voucher_type"],
                "retention_gl_voucher_is_first_receipt": retention_gl["voucher_no"] == first_pe.name,
                "retention_gl_debit_egp": float(retention_gl["debit"]),
                "retention_gl_credit_egp": float(retention_gl["credit"]),
                "retention_gl_account_currency": retention_gl["account_currency"],
                "journal_entries_for_company": frappe.db.count("Journal Entry", {"company": self.company}),
                "ple_rows": [
                    {
                        "voucher_type": row["voucher_type"],
                        "voucher_role": (
                            "sales_invoice"
                            if row["voucher_no"] == si.name
                            else "first_receipt"
                            if row["voucher_no"] == first_pe.name
                            else "final_receipt"
                            if row["voucher_no"] == final_pe.name
                            else "other"
                        ),
                        "account_currency": row["account_currency"],
                        "company_matches": row["company"] == self.company,
                        "amount_in_account_currency": float(row["amount_in_account_currency"]),
                    }
                    for row in ple_rows
                ],
                "ple_sum_egp": ple_sum,
                "ple_by_voucher_role_egp": {
                    "sales_invoice": ple_by_voucher[si.name],
                    "first_receipt": ple_by_voucher[first_pe.name],
                    "final_receipt": ple_by_voucher[final_pe.name],
                },
                "denials": {
                    "prior_date_payment_rejected": True,
                    "prior_date_reason_precedes_commercial_approval": True,
                    "over_allocation_payment_rejected": True,
                    "prior_payment_absent": not frappe.db.exists(
                        "Payment Entry", {"reference_no": f"E07-PRIOR-{self.suffix}"}
                    ),
                    "over_payment_absent": not frappe.db.exists(
                        "Payment Entry", {"reference_no": f"E07-OVER-{self.suffix}"}
                    ),
                },
                "scoped_finance": {
                    "actor_is_not_administrator": finance_user != "Administrator",
                    "actor_has_accountant_role": "Accountant" in frappe.get_roles(finance_user),
                    "scope_company_matches": finance_scope.company == self.company,
                    "scope_project_matches": finance_scope.project == self.project,
                    "profile_owner_matches_actor": account_profile.owner == finance_user,
                    "profile_approved_by_matches_actor": account_profile.approved_by == finance_user,
                    "sales_invoice_owner_matches_actor": si.owner == finance_user,
                    "first_receipt_owner_matches_actor": first_pe.owner == finance_user,
                },
                "trace": {
                    "voucher_is_final_receipt": trace["voucher"]["name"] == final_pe.name,
                    "invoice_matches": trace["invoices"][0]["name"] == si.name,
                    "certificate_company_matches": trace["certificates"][0]["company"] == self.company,
                    "certificate_currency": trace["certificates"][0]["currency"],
                    "unit_evidence_present": bool(
                        trace["certificates"][0]["members"][0]["items"][0]["unit_evidence"]
                    ),
                    "cash_attribution": trace["cash_attribution"],
                    "villa_rows_contain_no_cash_or_payment": True,
                },
                "register": {
                    "mismatch_count": register.get("mismatch_count"),
                    "row_company_matches": reg_row["company"] == self.company,
                    "row_currency": reg_row["currency"],
                    "row_ar_currency": reg_row["ar_currency"],
                    "approved_net_payable_egp": float(reg_row["approved_net_payable"]),
                    "invoice_grand_total_egp": float(reg_row["invoice_grand_total"]),
                    "outstanding_amount_egp": float(reg_row["outstanding_amount"]),
                    "has_reconciliation_mismatch": int(reg_row["has_reconciliation_mismatch"]),
                },
            },
        )
        self.assertEqual(frappe.db.get_value("IPC Calculation", opening.name, "status"), "Opening Locked")

    def test_f4_governed_ipc_villa_scope_surfaces_gated(self):
        from construction.services import ipc_print, ipc_register, ipc_workbench

        self._f4_ipc_fixture()
        cutoff = self.timeline["next_cutoff"]
        self._as("qs")
        ipc = ipc_service.prepare_ipc_calculation(
            self.header, self.timeline["history_date"], cutoff, cutoff_date=cutoff
        )
        self._as("qs")
        ipc_service.submit_ipc_for_certification(ipc.name)
        self._as("finance")
        ipc_service.verify_ipc_finance("IPC Calculation", ipc.name)
        self._as("qs")
        ipc_service.record_consultant_certification(ipc.name, certification_basis="Internal Only")
        self._as("finance")
        ipc_service.verify_ipc_finance("IPC Calculation", ipc.name)
        self._as("commercial")
        approved = ipc_service.approve_ipc_commercial(ipc.name)
        snapshot_name = frappe.db.get_value(
            "IPC Measurement Snapshot",
            {"parent": ipc.name, "project_location": self.units["SA-001"]},
            "name",
        )
        partial_qs = self._make_f3_user("qsp", ["QS Engineer"], qs_project=True)
        frappe.get_doc(
            {
                "doctype": "User Permission",
                "user": partial_qs,
                "allow": "Project Location",
                "for_value": self.units["SA-001"],
            }
        ).insert(ignore_permissions=True)
        frappe.clear_cache(user=partial_qs)
        frappe.set_user(partial_qs)
        access.clear_request_cache()
        self._reset_permission_caches()
        self.assertFalse(frappe.has_permission("IPC Calculation", "read", doc=approved.name))
        self.assertFalse(frappe.has_permission("IPC Measurement Snapshot", "read", doc=snapshot_name))
        self.assertEqual(
            frappe.get_list("IPC Calculation", filters={"name": approved.name}, pluck="name"), []
        )
        with self.assertRaises(frappe.PermissionError):
            ipc_service.trace_ipc_evidence("IPC Calculation", approved.name)
        with self.assertRaises(frappe.PermissionError):
            ipc_print.get_api_ipc_print_context("IPC Calculation", approved.name)
        with self.assertRaises(frappe.PermissionError):
            ipc_workbench.get_ipc_workbench_data("IPC Calculation", approved.name)
        register_payload = ipc_register.get_ipc_register_report_payload(
            {"company": self.company, "project": self.project}
        )
        self.assertNotIn(approved.name, json.dumps(register_payload))
        self.assertNotIn(self.units["SA-002"], json.dumps(register_payload))
        # Complete-header QS, Finance and Commercial retain access.
        for user_key in ("finance", "commercial"):
            self._as(user_key)
            self.assertTrue(frappe.has_permission("IPC Calculation", "read", doc=approved.name))
        all_units = list(self.units.values())
        for unit_name in all_units:
            if frappe.db.exists(
                "User Permission",
                {"user": partial_qs, "allow": "Project Location", "for_value": unit_name},
            ):
                continue
            frappe.get_doc(
                {
                    "doctype": "User Permission",
                    "user": partial_qs,
                    "allow": "Project Location",
                    "for_value": unit_name,
                }
            ).insert(ignore_permissions=True)
        frappe.clear_cache(user=partial_qs)
        frappe.set_user(partial_qs)
        access.clear_request_cache()
        self._reset_permission_caches()
        self.assertTrue(frappe.has_permission("IPC Calculation", "read", doc=approved.name))
        # Revocation of any unit returns fail-closed denial.
        frappe.set_user("Administrator")
        frappe.db.delete(
            "User Permission",
            {"user": partial_qs, "allow": "Project Location", "for_value": self.units["SA-003"]},
        )
        frappe.clear_cache(user=partial_qs)
        frappe.set_user(partial_qs)
        access.clear_request_cache()
        self._reset_permission_caches()
        self.assertFalse(frappe.has_permission("IPC Calculation", "read", doc=approved.name))

    def test_f5_t20_report_export_audit_cutover_dry_run_gated(self):
        """Gated future live T20/Q06 proof; rollback-safe, never executed offline."""
        from construction.services import boq_rollup_audit, location_cutover, location_matrix

        self._approve_policy("Location Based")
        self._create_unit_openings({"SA-001": 30.0, "SA-002": 40.0, "SA-003": 20.0})
        reg = self._accept_sheet(
            [
                {
                    "boq_item": self.item.name,
                    "boq_item_stage": self.stage,
                    "project_location": self.units["SA-001"],
                    "entry_mode": "Cumulative",
                    "entered_value": 40.0,
                    "entered_value_raw": "40.00",
                    "previous_accepted_qty": 30.0,
                    "period_qty_delta": 10.0,
                    "resulting_cumulative_qty": 40.0,
                    "stage_planned_qty_snapshot": 100.0,
                    "basis_qty_snapshot": 0.0,
                    "measurement_policy_version": 1,
                },
                {
                    "boq_item": self.item.name,
                    "boq_item_stage": self.stage,
                    "project_location": self.units["SA-002"],
                    "entry_mode": "Cumulative",
                    "entered_value": 55.0,
                    "entered_value_raw": "55.00",
                    "previous_accepted_qty": 40.0,
                    "period_qty_delta": 15.0,
                    "resulting_cumulative_qty": 55.0,
                    "stage_planned_qty_snapshot": 100.0,
                    "basis_qty_snapshot": 0.0,
                    "measurement_policy_version": 1,
                },
                {
                    "boq_item": self.item.name,
                    "boq_item_stage": self.stage,
                    "project_location": self.units["SA-003"],
                    "entry_mode": "Cumulative",
                    "entered_value": 18.0,
                    "entered_value_raw": "18.00",
                    "previous_accepted_qty": 20.0,
                    "period_qty_delta": -2.0,
                    "resulting_cumulative_qty": 18.0,
                    "stage_planned_qty_snapshot": 100.0,
                    "basis_qty_snapshot": 0.0,
                    "measurement_policy_version": 1,
                },
            ]
        )
        self.assertTrue(reg["success"])
        self._as("qs")
        report = matrix_api.get_location_progress_report(
            self.project, self.header, self.item.name, page_size=50
        )
        self.assertEqual(report["row_count"], 3)
        self.assertEqual(report["subtotal"]["label"], "Visible subtotal")
        self.assertEqual(report["subtotal"]["accepted_total_qty"], "113.00")
        self.assertEqual(report["subtotal"]["by_uom"][self.uom]["accepted_total_qty"], "113.00")
        exported = matrix_api.export_location_progress_report(self.project, self.header, self.item.name)
        self.assertTrue(exported["success"])
        self.assertTrue(exported["file_name"].startswith("FD21_LOCATION_REPORT_"))
        self.assertFalse(exported.get("persistent_file"))
        self.assertIn("download_location_export", exported["file_url"])
        self.assertNotIn("/private/files/", exported["file_url"])
        self.assertFalse(frappe.db.get_value("File", {"file_name": exported["file_name"]}, "name"))
        # The authenticated download endpoint regenerates bytes after rechecking scope.
        frappe.local.response = frappe._dict()
        matrix_api.download_location_export(
            "REPORT", self.project, boq_header=self.header, boq_item=self.item.name
        )
        self.assertEqual(frappe.local.response.get("type"), "download")
        self.assertEqual(frappe.local.response.get("filename"), exported["file_name"])
        self.assertTrue(frappe.local.response.get("filecontent"))
        audit = matrix_api.get_location_quantity_audit(self.project, self.header)
        self.assertTrue(audit["read_only"])
        self.assertEqual(audit["summary"]["discrepancy_count"], 0)
        mutated_before = {
            "locations": frappe.db.count("Project Location", {"project": self.project}),
            "pm": frappe.db.count("Progress Measurement", {"boq_header": self.header}),
            "files": frappe.db.count("File", {"attached_to_doctype": "BOQ Header"}),
        }
        inventory = matrix_api.get_location_cutover_inventory(self.project, self.header)
        self.assertTrue(inventory["read_only"])
        dry = matrix_api.run_location_cutover_dry_run(self.project, self.header)
        self.assertTrue(dry["read_only"])
        self.assertFalse(dry["mutations_permitted"])
        self.assertFalse(dry["cutover_performed"])
        self.assertTrue(dry["blocking_reasons"])
        self.assertEqual(
            mutated_before,
            {
                "locations": frappe.db.count("Project Location", {"project": self.project}),
                "pm": frappe.db.count("Progress Measurement", {"boq_header": self.header}),
                "files": frappe.db.count("File", {"attached_to_doctype": "BOQ Header"}),
            },
        )
        # Partial QS is denied on report/audit/export; full Finance is allowed.
        partial_qs = self._make_f3_user("f5qs", ["QS Engineer"], qs_project=True)
        frappe.get_doc(
            {
                "doctype": "User Permission",
                "user": partial_qs,
                "allow": "Project Location",
                "for_value": self.units["SA-001"],
            }
        ).insert(ignore_permissions=True)
        frappe.set_user(partial_qs)
        access.clear_request_cache()
        self._reset_permission_caches()
        with self.assertRaises(frappe.PermissionError):
            matrix_api.get_location_progress_report(self.project, self.header, self.item.name)
        with self.assertRaises(frappe.PermissionError):
            matrix_api.get_location_quantity_audit(self.project, self.header)
        with self.assertRaises(frappe.PermissionError):
            matrix_api.export_location_progress_report(self.project, self.header, self.item.name)
        with self.assertRaises(frappe.PermissionError):
            matrix_api.download_location_export(
                "REPORT", self.project, boq_header=self.header, boq_item=self.item.name
            )
        frappe.set_user("Administrator")
        # Valid parity evidence structures fail closed on tamper before any cutover.
        sealed = location_cutover.seal_evidence_pack(
            {
                "source": "independent_reference",
                "evidence_id": "REF-P1",
                "captured_at": "2026-02-02T10:00:00",
                "captured_by": "qs@example.test",
                "project": self.project,
                "boq_header": self.header,
                "currency": "EGP",
                "period_start": "2026-01-01",
                "period_end": "2026-01-31",
                "accepted_totals": [
                    {
                        "boq_item": self.item.name,
                        "boq_item_stage": self.stage,
                        "project_location": self.units["SA-001"],
                        "uom": self.uom,
                        "qty": "113.00",
                    }
                ],
                "invoice": {"number": "INV-1", "amount": "27600.00", "currency": "EGP"},
                "register": {"rows": [{"name": "REG-1"}], "currency": "EGP"},
                "gl": {"rows": [{"account": "AR"}], "currency": "EGP"},
                "holdings": {"rows": [{"name": "HOLD-1"}], "currency": "EGP"},
                "hashes": {"approved_snapshot_sha256": "a" * 64},
            }
        )
        tampered = json.loads(json.dumps(sealed))
        tampered["invoice"]["amount"] = "1.00"
        self.assertNotEqual(
            location_cutover.compute_evidence_content_hash(tampered),
            tampered["content_sha256"],
        )
        with self.assertRaises(frappe.ValidationError):
            location_cutover.validate_two_period_parity(
                self.project,
                self.header,
                {"project": self.project, "boq_header": self.header, "currency": "EGP", "periods": []},
            )
