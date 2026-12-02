"""Authenticated HTTP transport coverage for the measurement authorization boundary.

Every assertion here travels through the real Frappe WSGI stack: resource
routes for create/update/delete and whitelisted method routes for submit,
accept and reject. Nothing in this module calls the service layer directly,
so a permission that only exists at the Python call boundary fails here.

The measured role contract under test is the Phase 1B-1 parent-read rule:
Site Engineer and QS Engineer hold ``Progress Measurement`` write/create but
only ``BOQ Header`` read. This module proves the transport behaviour of that
rule and its limits (project scope, explicit QS assignment, segregation of
duties, terminal immutability and header-write-only deletion).
"""

from urllib.parse import quote

import frappe
from frappe.auth import CookieManager, LoginManager
from frappe.tests.test_api import FrappeAPITestCase
from frappe.utils import get_test_client, nowdate, set_request

from construction.services.quantity_revisions import create_lock_baseline

PM_API = "construction.api.progress_measurement_api"


class TestProgressMeasurementTransportAuthorization(FrappeAPITestCase):
    """HTTP-only authorization matrix for Progress Measurement."""

    TEST_CLIENT = get_test_client(use_cookies=False)

    def setUp(self):
        super().setUp()
        self.original_user = frappe.session.user
        frappe.set_user("Administrator")
        self.created_measurements = []
        self.headers = []
        self.projects = []
        self.users = []
        self.user_permissions = []
        self.scope_contexts = []
        self.original_ledger = frappe.db.get_single_value(
            "Construction Settings", "enable_progress_measurement_ledger"
        )
        self.original_scope = frappe.db.get_single_value("Construction Settings", "enable_scope_context")
        self.addCleanup(self._cleanup_fixtures)

        frappe.db.set_single_value("Construction Settings", "enable_progress_measurement_ledger", 1)
        frappe.db.set_single_value("Construction Settings", "enable_scope_context", 1)

        self.company = frappe.db.get_value("Company", {}, "name")
        self.assertTrue(self.company, "the test site must contain its normal setup Company")
        suffix = frappe.generate_hash(length=8)
        self.project = self._create_project(f"_PM transport allowed {suffix}")
        self.other_project = self._create_project(f"_PM transport denied {suffix}")
        self.header, self.item, self.stage = self._create_locked_boq(f"_PM transport BOQ {suffix}")

        # Site Engineer: header READ only, project scope on the allowed project.
        self.site = self._create_user(
            f"pm_transport_site_{suffix}@example.invalid",
            ["Site Engineer", "Projects User"],
            scope_project=self.project,
            project_permission=self.project,
        )
        # Same role, no active Scope Context: the role alone is not authority.
        self.site_without_scope = self._create_user(
            f"pm_transport_site_noscope_{suffix}@example.invalid",
            ["Site Engineer", "Projects User"],
            project_permission=self.project,
        )
        # Same role, active scope on a different project.
        self.site_wrong_scope = self._create_user(
            f"pm_transport_site_other_{suffix}@example.invalid",
            ["Site Engineer", "Projects User"],
            scope_project=self.other_project,
            project_permission=self.other_project,
        )
        # Project-authorized QS: explicit project assignment applicable to PM.
        self.qs = self._create_user(
            f"pm_transport_qs_{suffix}@example.invalid",
            ["QS Engineer", "Projects User"],
            scope_project=self.project,
            project_permission=self.project,
            applicable_for="Progress Measurement",
        )
        # QS role but no explicit project assignment: role alone is not enough.
        self.qs_without_assignment = self._create_user(
            f"pm_transport_qs_noassign_{suffix}@example.invalid",
            ["QS Engineer", "Projects User"],
            scope_project=self.project,
        )
        # Header-write role without a QS role: may delete, may never review.
        self.manager = self._create_user(
            f"pm_transport_manager_{suffix}@example.invalid",
            ["Project Manager", "Projects User"],
            scope_project=self.project,
            project_permission=self.project,
        )
        # Construction Owner is the only non-System-Manager role holding both
        # BOQ Header write and Progress Measurement delete.
        self.owner = self._create_user(
            f"pm_transport_owner_{suffix}@example.invalid",
            ["Construction Owner", "Projects User"],
            scope_project=self.project,
            project_permission=self.project,
        )
        # No submitter and no reviewer role at all.
        self.bystander = self._create_user(
            f"pm_transport_bystander_{suffix}@example.invalid",
            ["Projects User"],
            scope_project=self.project,
            project_permission=self.project,
        )

        self.session_sids = {}
        # HTTP runs in another thread and database connection, so only these
        # disposable fixtures are committed; cleanup removes them again.
        frappe.db.commit()

    # ------------------------------------------------------------------ setup

    def _create_project(self, name):
        project = frappe.get_doc(
            {"doctype": "Project", "project_name": name, "company": self.company}
        ).insert(ignore_permissions=True)
        self.projects.append(project.name)
        return project.name

    def _create_locked_boq(self, title):
        unit = frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos"
        header = frappe.get_doc(
            {
                "doctype": "BOQ Header",
                "title": title,
                "project": self.project,
                "status": "Draft",
                "boq_type": "Contract",
                "contract_mode": "Government Direct (Indicative BOQ)",
            }
        ).insert(ignore_permissions=True)
        self.headers.append(header.name)
        group = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header.name,
                "title": f"{title} Group",
                "is_group": 1,
            }
        ).insert(ignore_permissions=True)
        leaf = frappe.get_doc(
            {
                "doctype": "BOQ Structure",
                "boq_header": header.name,
                "parent_structure": group.name,
                "title": f"{title} Item",
                "is_group": 0,
            }
        ).insert(ignore_permissions=True)
        item = frappe.get_doc("BOQ Item", {"structure": leaf.name})
        item.quantity = 100
        item.unit = unit
        item.contract_unit_price = 10
        item.est_unit_cost = 7
        item.factor = 1
        item.has_stages = 1
        item.save(ignore_permissions=True)
        stage = frappe.get_doc(
            {
                "doctype": "BOQ Item Stage",
                "boq_item": item.name,
                "stage_code": "S-1",
                "stage_name": "Stage 1",
                "planned_qty": 100,
                "measured_executed_qty": 0,
                "certified_qty": 0,
                "percent_complete": 0,
                "stage_status": "Not Started",
            }
        ).insert(ignore_permissions=True)
        for status in ("Pricing", "Frozen", "Locked"):
            header.reload()
            header.status = status
            header.save(ignore_permissions=True)
        create_lock_baseline(header.name)
        header.reload()
        item.reload()
        stage.reload()
        return header, item, stage

    def _create_user(self, email, roles, *, scope_project=None, project_permission=None, applicable_for=None):
        self.users.append(email)
        user = frappe.get_doc(
            {
                "doctype": "User",
                "email": email,
                "first_name": "PM transport",
                "enabled": 1,
                "user_type": "System User",
                "send_welcome_email": 0,
                "roles": [{"role": role} for role in roles],
            }
        ).insert(ignore_permissions=True)
        if scope_project:
            context = frappe.get_doc(
                {
                    "doctype": "User Scope Context",
                    "user": user.name,
                    "company": self.company,
                    "project": scope_project,
                }
            ).insert(ignore_permissions=True)
            self.scope_contexts.append(context.name)
        if project_permission:
            permission = frappe.get_doc(
                {
                    "doctype": "User Permission",
                    "user": user.name,
                    "allow": "Project",
                    "for_value": project_permission,
                    "apply_to_all_doctypes": 0 if applicable_for else 1,
                    "applicable_for": applicable_for,
                }
            ).insert(ignore_permissions=True)
            self.user_permissions.append(permission.name)
        frappe.clear_cache(user=user.name)
        return user.name

    def _cleanup_fixtures(self):
        try:
            frappe.set_user("Administrator")
            if self.original_ledger is not None:
                frappe.db.set_single_value(
                    "Construction Settings", "enable_progress_measurement_ledger", self.original_ledger
                )
            if self.original_scope is not None:
                frappe.db.set_single_value(
                    "Construction Settings", "enable_scope_context", self.original_scope
                )
            for name in self.created_measurements:
                frappe.db.delete("Progress Measurement Line", {"parent": name})
                frappe.db.delete("Progress Measurement", {"name": name})
            for header in self.headers:
                frappe.db.delete("BOQ Quantity Revision", {"boq_header": header})
                items = frappe.get_all("BOQ Item", filters={"structure": ("in", self._structures(header))})
                for item in items:
                    frappe.db.delete("BOQ Item Stage", {"boq_item": item.name})
                frappe.db.delete("BOQ Item", {"structure": ("in", self._structures(header))})
                frappe.db.delete("BOQ Structure", {"boq_header": header})
                frappe.db.delete("BOQ Header", {"name": header})
            for project in self.projects:
                frappe.db.delete("Project User", {"parent": project, "parenttype": "Project"})
                frappe.db.delete("Project", {"name": project})
            for name in self.scope_contexts:
                frappe.db.delete("User Scope Context", {"name": name})
            for name in self.user_permissions:
                frappe.db.delete("User Permission", {"name": name})
            for user in self.users:
                frappe.db.delete("User", {"name": user})
            frappe.db.commit()
        finally:
            frappe.set_user(self.original_user)

    @staticmethod
    def _structures(header):
        return [
            row.name
            for row in frappe.get_all("BOQ Structure", filters={"boq_header": header}, fields=["name"])
        ]

    # ------------------------------------------------------------- transport

    def _login_sid(self, user):
        if user in self.session_sids:
            return self.session_sids[user]
        try:
            set_request(path="/")
            frappe.local.cookie_manager = CookieManager()
            frappe.local.login_manager = LoginManager()
            frappe.local.login_manager.login_as(user)
            sid = frappe.session.sid
            frappe.db.commit()
            self.session_sids[user] = sid
            return sid
        finally:
            frappe.set_user(self.original_user)

    def _resource_path(self, doctype, name=None):
        parts = ["resource", quote(doctype, safe="")]
        if name is not None:
            parts.append(quote(name, safe=""))
        return self.get_path(*parts)

    def _create_measurement(self, user, *, entered_value=10):
        payload = {
            "sid": self._login_sid(user),
            "doctype": "Progress Measurement",
            "project": self.project,
            "boq_header": self.header.name,
            "measurement_type": "Regular Period",
            "measurement_date": nowdate(),
            "period_cutoff_date": nowdate(),
            "lines": [
                {
                    "boq_item": self.item.name,
                    "boq_item_stage": self.stage.name,
                    "entry_mode": "Incremental",
                    "entered_value": entered_value,
                }
            ],
        }
        response = self.post(self._resource_path("Progress Measurement"), payload)
        if response.status_code == 200:
            self.created_measurements.append(response.get_json()["data"]["name"])
        return response

    def _method(self, path, user, payload=None):
        body = {"sid": self._login_sid(user), **(payload or {})}
        return self.post(self.method(f"{PM_API}.{path}"), body)

    def _measurement(self, doctype_name, user, *, data=None):
        return self.put(
            self._resource_path("Progress Measurement", doctype_name),
            {"sid": self._login_sid(user), **(data or {})},
        )

    def _delete_measurement(self, doctype_name, user):
        return self.delete(
            self._resource_path("Progress Measurement", doctype_name),
            json={"sid": self._login_sid(user)},
        )

    def _submitted_measurement(self):
        created = self._create_measurement(self.site)
        self.assertEqual(created.status_code, 200, created.get_data(as_text=True))
        name = created.get_json()["data"]["name"]
        submitted = self._method("submit_progress_measurement", self.site, {"name": name})
        self.assertEqual(submitted.status_code, 200, submitted.get_data(as_text=True))
        return name

    # ---------------------------------------------------------------- tests

    def test_site_engineer_creates_updates_and_submits_over_http(self):
        """Header READ (no write) is sufficient for the field-measurement path."""
        header_read = self.get(
            self._resource_path("BOQ Header", self.header.name),
            {"sid": self._login_sid(self.site)},
        )
        self.assertEqual(header_read.status_code, 200, header_read.get_data(as_text=True))

        created = self._create_measurement(self.site)
        self.assertEqual(created.status_code, 200, created.get_data(as_text=True))
        name = created.get_json()["data"]["name"]
        self.assertEqual(created.get_json()["data"]["docstatus"], 0)
        self.assertEqual(created.get_json()["data"]["owner"], self.site)

        updated = self._measurement(name, self.site, data={"notes": "pour card attached"})
        self.assertEqual(updated.status_code, 200, updated.get_data(as_text=True))
        self.assertEqual(updated.get_json()["data"]["notes"], "pour card attached")

        submitted = self._method("submit_progress_measurement", self.site, {"name": name})
        self.assertEqual(submitted.status_code, 200, submitted.get_data(as_text=True))
        self.assertEqual(submitted.get_json()["message"]["submitted_by"], self.site)
        # Submitted is not accepted: no balance moves yet.
        self.assertEqual(frappe.db.get_value("BOQ Item Stage", self.stage.name, "measured_executed_qty"), 0)

    def test_authenticated_qs_accepts_and_terminal_sheet_is_immutable_over_http(self):
        name = self._submitted_measurement()

        # Segregation of duties at the transport boundary.
        self_accept = self._method("accept_progress_measurement", self.site, {"name": name})
        self.assertEqual(self_accept.status_code, 403, self_accept.get_data(as_text=True))

        accepted = self._method("accept_progress_measurement", self.qs, {"name": name})
        self.assertEqual(accepted.status_code, 200, accepted.get_data(as_text=True))
        self.assertTrue(accepted.get_json()["message"]["success"])
        self.assertEqual(frappe.db.get_value("BOQ Item Stage", self.stage.name, "measured_executed_qty"), 10)

        # Terminal immutability: ordinary update and deletion both refused.
        terminal_update = self._measurement(name, self.site, data={"notes": "late edit"})
        self.assertIn(terminal_update.status_code, (403, 417), terminal_update.get_data(as_text=True))
        terminal_delete = self._delete_measurement(name, self.site)
        self.assertEqual(terminal_delete.status_code, 403, terminal_delete.get_data(as_text=True))
        self.assertEqual(frappe.db.get_value("Progress Measurement", name, "status"), "Accepted")

    def test_unauthorized_reviewers_are_denied_and_authorized_qs_rejects_over_http(self):
        name = self._submitted_measurement()

        for label, user in (
            ("qs without explicit project assignment", self.qs_without_assignment),
            ("project manager holding header write", self.manager),
            ("unrelated projects user", self.bystander),
        ):
            with self.subTest(reviewer=label):
                denied = self._method("accept_progress_measurement", user, {"name": name})
                self.assertEqual(denied.status_code, 403, denied.get_data(as_text=True))
                denied_reject = self._method(
                    "reject_progress_measurement", user, {"name": name, "reason": "unauthorized"}
                )
                self.assertEqual(denied_reject.status_code, 403, denied_reject.get_data(as_text=True))

        rejected = self._method(
            "reject_progress_measurement", self.qs, {"name": name, "reason": "missing pour card"}
        )
        self.assertEqual(rejected.status_code, 200, rejected.get_data(as_text=True))
        self.assertEqual(rejected.get_json()["message"]["qs_reviewed_by"], self.qs)
        # Rejection is terminal and moves no balances.
        self.assertEqual(frappe.db.get_value("BOQ Item Stage", self.stage.name, "measured_executed_qty"), 0)
        self.assertEqual(frappe.db.get_value("Progress Measurement", name, "status"), "Rejected")

    def test_role_alone_is_not_project_authority_over_http(self):
        without_scope = self._create_measurement(self.site_without_scope)
        self.assertIn(without_scope.status_code, (403, 417), without_scope.get_data(as_text=True))

        wrong_scope = self._create_measurement(self.site_wrong_scope)
        self.assertIn(wrong_scope.status_code, (403, 417), wrong_scope.get_data(as_text=True))

        no_role = self._create_measurement(self.bystander)
        self.assertEqual(no_role.status_code, 403, no_role.get_data(as_text=True))

        authorised = self._create_measurement(self.site)
        self.assertEqual(authorised.status_code, 200, authorised.get_data(as_text=True))

    def test_delete_requires_header_write_over_http(self):
        created = self._create_measurement(self.site)
        self.assertEqual(created.status_code, 200, created.get_data(as_text=True))
        name = created.get_json()["data"]["name"]

        # Header READ holder cannot delete the measurement.
        self.assertEqual(
            self._delete_measurement(name, self.site).status_code,
            403,
            "Site Engineer without header write must not delete",
        )
        self.assertTrue(frappe.db.exists("Progress Measurement", name))

        # Header WRITE holder with measurement delete permission may delete a Draft.
        manager_delete = self._delete_measurement(name, self.owner)
        # Frappe v16 answers resource DELETE with 202 {"data": "ok"}.
        self.assertIn(manager_delete.status_code, (200, 202), manager_delete.get_data(as_text=True))
        self.assertFalse(frappe.db.exists("Progress Measurement", name))
