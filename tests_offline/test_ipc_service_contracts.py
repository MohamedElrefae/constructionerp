"""Offline schema, hooks, security-seal, and permission contract tests for Slice 2A."""

from __future__ import annotations

import ast
import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCTYPES_DIR = ROOT / "construction" / "construction" / "doctype"


def _load_module_source(rel_path: str) -> tuple[str, ast.Module]:
    path = ROOT / rel_path
    src = path.read_text(encoding="utf-8")
    return src, ast.parse(src, filename=rel_path)


class TestIPCSlice2AContracts(unittest.TestCase):
    NEW_DOCTYPES = (
        "contract_commercial_profile",
        "contract_quantity_tolerance_policy",
        "advance_recovery_policy",
        "retention_policy",
        "ipc_calculation",
        "ipc_calculation_item",
        "ipc_financial_summary",
        "ipc_measurement_snapshot",
        "ipc_contract_certificate",
        "ipc_contract_certificate_member",
    )

    def test_new_doctype_schemas_and_scope_metadata(self):
        scope_fields = {
            "company",
            "project",
            "contract_reference",
            "boq_header",
            "lead_boq_header",
            "commercial_profile",
            "lead_commercial_profile",
            "boq_item",
            "boq_structure",
        }
        for dt_dir in self.NEW_DOCTYPES:
            json_path = DOCTYPES_DIR / dt_dir / f"{dt_dir}.json"
            self.assertTrue(json_path.is_file(), f"Missing DocType schema: {json_path}")
            data = json.loads(json_path.read_text(encoding="utf-8"))
            for field in data["fields"]:
                if field["fieldname"] in scope_fields:
                    self.assertEqual(
                        field.get("in_standard_filter", 0),
                        0,
                        f"{dt_dir}.{field['fieldname']} must keep in_standard_filter=0",
                    )

        # Progress Measurement Line additions: location_ref, percent_retention (no default), retention_note_ref, reference_rate (no default), reference_rate_is_explicit
        pm_line = json.loads(
            (DOCTYPES_DIR / "progress_measurement_line" / "progress_measurement_line.json").read_text(
                encoding="utf-8"
            )
        )
        pm_fields = {f["fieldname"]: f for f in pm_line["fields"]}
        for required_name in (
            "location_ref",
            "percent_retention",
            "retention_is_explicit",
            "retention_note_ref",
            "reference_rate",
            "reference_rate_is_explicit",
        ):
            self.assertIn(required_name, pm_fields)
        self.assertIsNone(pm_fields["percent_retention"].get("default"))
        self.assertIsNone(pm_fields["reference_rate"].get("default"))
        self.assertEqual(pm_fields["retention_is_explicit"]["fieldtype"], "Check")
        self.assertEqual(pm_fields["retention_is_explicit"].get("default"), "0")
        self.assertEqual(pm_fields["reference_rate_is_explicit"]["fieldtype"], "Check")
        self.assertEqual(pm_fields["reference_rate_is_explicit"].get("default"), "0")

        # IPC Measurement Snapshot, IPC Calculation, IPC Contract Certificate & Contract Commercial Profile additions
        snap_dt = json.loads(
            (DOCTYPES_DIR / "ipc_measurement_snapshot" / "ipc_measurement_snapshot.json").read_text(
                encoding="utf-8"
            )
        )
        snap_fields = {f["fieldname"]: f for f in snap_dt["fields"]}
        self.assertIn("reference_rate_is_explicit", snap_fields)

        calc_dt = json.loads(
            (DOCTYPES_DIR / "ipc_calculation" / "ipc_calculation.json").read_text(encoding="utf-8")
        )
        calc_fields = {f["fieldname"]: f for f in calc_dt["fields"]}
        self.assertIn("contract_certificate", calc_fields)

        cert_dt = json.loads(
            (DOCTYPES_DIR / "ipc_contract_certificate" / "ipc_contract_certificate.json").read_text(
                encoding="utf-8"
            )
        )
        cert_fields = {f["fieldname"]: f for f in cert_dt["fields"]}
        self.assertIn("contract_reference", cert_fields)
        self.assertEqual(cert_fields["contract_reference"].get("reqd"), 1)

        ccp_dt = json.loads(
            (DOCTYPES_DIR / "contract_commercial_profile" / "contract_commercial_profile.json").read_text(
                encoding="utf-8"
            )
        )
        ccp_fields = {f["fieldname"]: f for f in ccp_dt["fields"]}
        self.assertIn("contract_reference", ccp_fields)

        # Contract Commercial Profile required Slice 2A fields
        ccp = json.loads(
            (DOCTYPES_DIR / "contract_commercial_profile" / "contract_commercial_profile.json").read_text(
                encoding="utf-8"
            )
        )
        ccp_fields = {f["fieldname"]: f for f in ccp["fields"]}
        for fname in (
            "deduction_mode",
            "prices_include_vat",
            "vat_rate_pct",
            "vat_withholding_applies",
            "initial_retention_policy_reference",
            "final_retention_policy_reference",
            "advance_recovery_policy_reference",
            "quantity_tolerance_policy",
        ):
            self.assertIn(fname, ccp_fields)
        self.assertEqual(ccp_fields["deduction_mode"]["options"], "none\nweighted")

    def test_hooks_slice_2a_and_2b_sales_invoice_seals(self):
        _hooks_src, hooks_tree = _load_module_source("construction/hooks.py")
        top_assigns = {}
        for node in hooks_tree.body:
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            ):
                top_assigns[node.targets[0].id] = node.value

        # Slice 2B authorized Sales Invoice lifecycle hooks + Jinja print helper
        doc_events_lit = ast.literal_eval(top_assigns["doc_events"])
        self.assertEqual(
            set(doc_events_lit["Sales Invoice"].keys()),
            {"validate", "on_update", "before_submit", "on_submit", "on_cancel", "on_trash"},
        )
        self.assertEqual(
            doc_events_lit["Sales Invoice"]["validate"],
            [
                "construction.services.ipc_invoice_bridge.validate_sales_invoice",
                "construction.services.boq_transaction_validation.validate_document",
            ],
        )
        jinja_lit = ast.literal_eval(top_assigns["jinja"])
        self.assertIn("construction.services.ipc_print.get_ipc_print_context", jinja_lit["methods"])

        pqc_tuple = ast.literal_eval(top_assigns["permission_query_conditions"].values[1].generators[0].iter)
        hp_tuple = ast.literal_eval(top_assigns["has_permission"].generators[0].iter)
        trans_lit = ast.literal_eval(top_assigns["translated_doctypes"])
        for dt_name in (
            "Contract Commercial Profile",
            "Contract Quantity Tolerance Policy",
            "Advance Recovery Policy",
            "Retention Policy",
            "IPC Calculation",
            "IPC Contract Certificate",
        ):
            self.assertIn(dt_name, pqc_tuple)
            self.assertIn(dt_name, hp_tuple)
            self.assertEqual(trans_lit.get(dt_name), ["ar"])
        for child_dt in (
            "IPC Calculation Item",
            "IPC Financial Summary",
            "IPC Measurement Snapshot",
            "IPC Contract Certificate Member",
            "Sales Invoice IPC Summary",
            "IPC Invoice Link Audit",
        ):
            self.assertEqual(trans_lit.get(child_dt), ["ar"])
        self.assertNotIn("Sales Invoice", pqc_tuple)
        self.assertNotIn("Sales Invoice", hp_tuple)

    def test_browse_roles_preserved_and_handoff_role_set_defined(self):
        rules_spec = importlib.util.spec_from_file_location(
            "execution_tree_rules_check", ROOT / "construction" / "services" / "execution_tree_rules.py"
        )
        rules_mod = importlib.util.module_from_spec(rules_spec)
        assert rules_spec.loader is not None
        rules_spec.loader.exec_module(rules_mod)
        self.assertNotIn("Accountant", rules_mod.BROWSE_ROLES)

        handoff_src, _ = _load_module_source("construction/services/ipc_handoff.py")
        self.assertIn("IPC_HANDOFF_READ_ROLES", handoff_src)
        self.assertIn("Contracts Manager", handoff_src)
        self.assertNotIn("ignore_permissions=True", handoff_src)

    def test_permissions_roles_feature_flags_and_reader_switch(self):
        boq_perm_src, _ = _load_module_source("construction/overrides/boq_permissions.py")
        for dt_name in (
            '"IPC Calculation"',
            '"IPC Contract Certificate"',
            '"Contract Commercial Profile"',
            '"Contract Quantity Tolerance Policy"',
            '"Advance Recovery Policy"',
            '"Retention Policy"',
        ):
            self.assertIn(dt_name, boq_perm_src)
        self.assertIn("_has_whole_ipc_wbs_visibility", boq_perm_src)

        for dt_folder in (
            "boq_header",
            "boq_item",
            "boq_structure",
            "boq_item_stage",
            "boq_quantity_revision",
            "progress_measurement",
        ):
            dt_schema = json.loads(
                (DOCTYPES_DIR / dt_folder / f"{dt_folder}.json").read_text(encoding="utf-8")
            )
            perms_by_role = {p.get("role"): p for p in dt_schema.get("permissions", [])}
            for ro_role in ("Contracts Manager", "Accounts Manager"):
                self.assertIn(ro_role, perms_by_role, f"{dt_folder} missing {ro_role}")
                self.assertEqual(perms_by_role[ro_role].get("read"), 1)
                for priv in ("write", "create", "delete", "share"):
                    self.assertFalse(perms_by_role[ro_role].get(priv), f"{dt_folder} {ro_role} {priv}")

        for ipc_folder in ("ipc_calculation", "ipc_contract_certificate"):
            ipc_schema = json.loads(
                (DOCTYPES_DIR / ipc_folder / f"{ipc_folder}.json").read_text(encoding="utf-8")
            )
            perms_by_role = {p.get("role"): p for p in ipc_schema.get("permissions", [])}
            for fin_role in ("Accountant", "Accounts Manager"):
                self.assertIn(fin_role, perms_by_role)
                self.assertEqual(perms_by_role[fin_role].get("read"), 1)
                for priv in ("write", "create", "delete"):
                    self.assertFalse(perms_by_role[fin_role].get(priv), f"{ipc_folder} {fin_role} {priv}")

        file_perm_src, _ = _load_module_source("construction/overrides/file_permissions.py")
        self.assertIn('"IPC Calculation"', file_perm_src)
        self.assertIn('"IPC Contract Certificate"', file_perm_src)

        install_src, _ = _load_module_source("construction/install.py")
        self.assertIn('"Contracts Manager"', install_src)

        _flags_src, flags_tree = _load_module_source("construction/services/feature_flags.py")
        improve_flags = None
        for node in flags_tree.body:
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "IMPROVE_NOW_FLAGS"
                and isinstance(node.value, ast.Call)
            ):
                improve_flags = ast.literal_eval(node.value.args[0])
        self.assertIsNotNone(improve_flags)
        self.assertIn("enable_ipc_certification", improve_flags)

        vo_src, _ = _load_module_source("construction/services/variation_orders.py")
        self.assertIn("is_ipc_certification_locked", vo_src)


if __name__ == "__main__":
    unittest.main()
