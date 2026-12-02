"""Positive and negative coverage for the SQL suppression review register.

A suppression is only as safe as the values interpolated into it, so the
register pins the suppressed call, the whole enclosing function body and any
external helper/module constant/caller relied on. These tests prove that each
of those levels fails when it drifts, and that comment-only edits do not force
needless re-review.
"""

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CHECKER_PATH = REPO_ROOT / "scripts" / "check_sql_suppressions.py"
REGISTER_PATH = REPO_ROOT / ".github" / "security" / "sql_suppression_register.json"

SPEC = importlib.util.spec_from_file_location("check_sql_suppressions", CHECKER_PATH)
CHECKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECKER)

RULE = "frappe-sql-format-injection"


def source_query(rule=RULE, clause='"AND x = 1"', note="SQL fragments are fixed schema-dependent constants"):
    """A function whose reviewed literal feeds a suppressed statement."""
    return f"""import frappe


def query(name):
    # {note}; values use bound parameters.
    active_clause = {clause}
    return frappe.db.sql(  # nosemgrep: {rule}
        f"SELECT name FROM `tabThing` WHERE name = %(name)s {{active_clause}}",
        {{"name": name}},
        as_dict=True,
    )
"""


def source_counting(rule=RULE):
    """A function whose suppressed DDL takes an identifier argument."""
    return f"""import frappe


def _table_row_count(table_name):
    return frappe.db.sql(  # nosemgrep: {rule}
        f"SELECT COUNT(*) FROM `{{table_name}}`", as_dict=True
    )
"""


def source_helper(expr='"fixed"'):
    return f"def sql_expr():\n    return {expr}\n"


class TestSQLSuppressionRegister(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "pkg").mkdir()
        self.rule = RULE

    def tearDown(self):
        self._tmp.cleanup()

    # ------------------------------------------------------------- helpers

    def _write(self, relative, body):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        return path

    def _write_register(self, entries, schema_version=2):
        register = {
            "schema_version": schema_version,
            "rule": self.rule,
            "purpose": "test register",
            "entries": entries,
        }
        path = self.root / "register.json"
        path.write_text(json.dumps(register), encoding="utf-8")
        return path

    def _base_entry(self, dependencies=()):
        findings = CHECKER.scan(self.root, self.rule)
        self.assertEqual(len(findings), 1, findings)
        finding = findings[0]
        resolved = []
        for dependency in dependencies:
            resolved.append({**dependency, "sha256": CHECKER.recompute_dependency(self.root, dependency)})
        return {
            "path": finding["path"],
            "function": finding["function"],
            "statement_sha256": finding["statement_sha256"],
            "function_sha256": finding["function_sha256"],
            "dependencies": resolved,
            "fragment_source": "fixed test fragment",
            "bound_values": ["name"],
            "guard": "test guard",
            "rationale": "test rationale",
            "reviewed_by": "test suite",
            "reviewed_on": "2026-12-02",
            "review_class": "test",
            "owner_signoff": None,
        }

    def _run(self, register_path):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            try:
                code = CHECKER.check(self.root, register_path, quiet=True)
            except CHECKER.RegisterError as exc:
                return 1, str(exc)
        return code, stderr.getvalue()

    # ----------------------------------------------------------- repository

    def test_repository_register_matches_every_suppression(self):
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            code = CHECKER.check(REPO_ROOT, REGISTER_PATH, quiet=True)
        self.assertEqual(code, 0)

    def test_repository_register_pins_the_phase1_suppressions(self):
        register = json.loads(REGISTER_PATH.read_text(encoding="utf-8"))
        self.assertEqual(register["rule"], RULE)
        self.assertEqual(register["schema_version"], 2)
        self.assertEqual(len(register["entries"]), 19)
        phase1 = [e for e in register["entries"] if e["review_class"] == "phase1-reassessment-2026-12-02"]
        self.assertEqual(len(phase1), 15)
        for entry in register["entries"]:
            self.assertTrue(entry["function_sha256"].strip(), entry["path"])
            self.assertIsInstance(entry["dependencies"], list)
            self._assert_signoff_is_explicit(entry)
            self.assertTrue(entry["rationale"].strip())
            self.assertTrue(entry["fragment_source"].strip())
            self.assertIsInstance(entry["bound_values"], list)

    def _assert_signoff_is_explicit(self, entry):
        """Sign-off is optional, but if present it must be a dated decision record.

        The register may legitimately move from unsigned to signed; what it must
        never carry is an inferred, boolean or bare-string approval.
        """
        signoff = entry["owner_signoff"]
        if signoff is None:
            return
        where = f"{entry['path']} :: {entry['function']}"
        self.assertIsInstance(signoff, dict, where)
        self.assertIn(signoff.get("decision"), ("approved", "rejected"), where)
        self.assertIsInstance(signoff.get("approved_by"), str, where)
        self.assertTrue(signoff["approved_by"].strip(), where)
        self.assertRegex(signoff.get("approved_on", ""), r"^\d{4}-\d{2}-\d{2}$", where)

    def test_repository_register_binds_the_sql_expression_helper(self):
        register = json.loads(REGISTER_PATH.read_text(encoding="utf-8"))
        dependants = [
            e
            for e in register["entries"]
            if any(
                d["kind"] == "function" and d["name"] == "item_revised_value_sql" for d in e["dependencies"]
            )
        ]
        self.assertEqual(
            sorted(e["function"] for e in dependants),
            ["get_revised_boq", "get_variation_items", "recalculate_structure_rollups"],
        )
        for entry in dependants:
            dependency = next(d for d in entry["dependencies"] if d["name"] == "item_revised_value_sql")
            self.assertEqual(dependency["path"], "construction/services/boq_valuation.py")

    # -------------------------------------------------------------- failure

    def test_new_unregistered_suppression_fails(self):
        self._write("pkg/mod.py", source_query())
        register = self._write_register([self._base_entry()])
        self._write(
            "pkg/other.py",
            f"""import frappe


def other(name):
    return frappe.db.sql(  # nosemgrep: {self.rule}
        f"SELECT 1 FROM `tabThing` WHERE name = %(name)s", {{"name": name}}
    )
""",
        )
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertIn("UNREGISTERED", stderr)

    def test_changed_function_body_fails_without_touching_the_call(self):
        self._write("pkg/mod.py", source_query(clause='"AND x = 1"'))
        register = self._write_register([self._base_entry()])
        # Same suppressed statement, same function name: only the reviewed
        # literal became caller input.
        self._write("pkg/mod.py", source_query(clause="frappe.form_dict.get('clause')"))
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertIn("body changed since review", stderr)

    def test_edited_statement_still_fails(self):
        self._write("pkg/mod.py", source_query())
        register = self._write_register([self._base_entry()])
        self._write("pkg/mod.py", source_query().replace("SELECT name FROM", "SELECT name, 1 FROM"))
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertIn("suppressed statement changed", stderr)

    def test_changed_helper_body_fails(self):
        self._write("pkg/helper.py", source_helper())
        self._write(
            "pkg/mod.py",
            source_query().replace(
                'active_clause = "AND x = 1"',
                "active_clause = __import__('helper').sql_expr()",
            ),
        )
        entry = self._base_entry([{"kind": "function", "path": "pkg/helper.py", "name": "sql_expr"}])
        register = self._write_register([entry])
        self._write("pkg/helper.py", source_helper("frappe.form_dict.get('expr')"))
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertIn("dependency function 'sql_expr' changed", stderr)

    def test_removed_helper_fails(self):
        self._write("pkg/helper.py", source_helper())
        self._write(
            "pkg/mod.py",
            source_query().replace(
                'active_clause = "AND x = 1"',
                "active_clause = __import__('helper').sql_expr()",
            ),
        )
        entry = self._base_entry([{"kind": "function", "path": "pkg/helper.py", "name": "sql_expr"}])
        register = self._write_register([entry])
        self._write("pkg/helper.py", "def renamed():\n    return 'fixed'\n")
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertIn("no longer recomputable", stderr)

    def test_new_caller_supplying_dynamic_identifier_fails(self):
        self._write("pkg/mod.py", source_counting())
        self._write(
            "pkg/caller.py",
            'from pkg.mod import _table_row_count\n\n\ndef load():\n    return _table_row_count("tabThing")\n',
        )
        entry = self._base_entry([{"kind": "call_sites", "name": "_table_row_count"}])
        register = self._write_register([entry])
        self._write(
            "pkg/caller.py",
            "import frappe\nfrom pkg.mod import _table_row_count\n\n\n"
            "def load():\n    return _table_row_count(frappe.form_dict.get('table'))\n",
        )
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertIn("dependency call_sites '_table_row_count' changed", stderr)

    def test_changed_module_constant_fails(self):
        self._write(
            "pkg/const.py",
            f"""import frappe

INDEX_NAME = "fixed_index"


def ensure():
    return frappe.db.sql(  # nosemgrep: {self.rule}
        f"ALTER TABLE `tabThing` ADD INDEX `{{INDEX_NAME}}` (`col`)"
    )
""",
        )
        entry = self._base_entry([{"kind": "module_constant", "path": "pkg/const.py", "name": "INDEX_NAME"}])
        register = self._write_register([entry])
        self._write(
            "pkg/const.py",
            f"""import frappe

INDEX_NAME = frappe.form_dict.get("index")


def ensure():
    return frappe.db.sql(  # nosemgrep: {self.rule}
        f"ALTER TABLE `tabThing` ADD INDEX `{{INDEX_NAME}}` (`col`)"
    )
""",
        )
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertIn("dependency module_constant 'INDEX_NAME' changed", stderr)

    def test_moved_function_fails(self):
        self._write("pkg/mod.py", source_query())
        register = self._write_register([self._base_entry()])
        self._write("pkg/mod.py", source_query().replace("def query(", "def renamed("))
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertTrue("UNREGISTERED" in stderr or "STALE" in stderr)

    def test_stale_entry_fails(self):
        self._write("pkg/mod.py", source_query())
        register = self._write_register([self._base_entry()])
        self._write("pkg/mod.py", "import frappe\n\n\ndef query(name):\n    return name\n")
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertIn("STALE", stderr)

    def test_missing_review_field_fails(self):
        self._write("pkg/mod.py", source_query())
        entry = self._base_entry()
        entry["rationale"] = "   "
        register = self._write_register([entry])
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertIn("empty 'rationale'", stderr)

    def test_missing_required_key_fails(self):
        self._write("pkg/mod.py", source_query())
        entry = self._base_entry()
        del entry["guard"]
        register = self._write_register([entry])
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertIn("missing 'guard'", stderr)

    def test_missing_function_digest_fails(self):
        self._write("pkg/mod.py", source_query())
        entry = self._base_entry()
        del entry["function_sha256"]
        register = self._write_register([entry])
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertIn("missing 'function_sha256'", stderr)

    def test_malformed_owner_signoff_fails(self):
        """Approval must be an explicit dated record, never a boolean or bare string."""
        self._write("pkg/mod.py", source_query())
        for bad in (
            True,
            "approved",
            {"decision": "maybe", "approved_by": "Owner", "approved_on": "2026-12-02"},
            {"decision": "approved", "approved_by": "  ", "approved_on": "2026-12-02"},
            {"decision": "approved", "approved_by": "Owner", "approved_on": "2 Dec 2026"},
        ):
            with self.subTest(signoff=bad):
                entry = self._base_entry()
                entry["owner_signoff"] = bad
                register = self._write_register([entry])
                code, stderr = self._run(register)
                self.assertEqual(code, 1)
                self.assertIn("owner_signoff", stderr)

    def test_explicit_owner_signoff_is_accepted(self):
        self._write("pkg/mod.py", source_query())
        entry = self._base_entry()
        entry["owner_signoff"] = {
            "decision": "approved",
            "approved_by": "Owner",
            "approved_on": "2026-12-02",
        }
        register = self._write_register([entry])
        code, stderr = self._run(register)
        self.assertEqual(code, 0, stderr)

    def test_unknown_dependency_kind_fails(self):
        self._write("pkg/mod.py", source_query())
        entry = self._base_entry()
        entry["dependencies"] = [{"kind": "vibes", "name": "x", "sha256": "0" * 64}]
        register = self._write_register([entry])
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertIn("expected one of", stderr)

    def test_schema_version_one_is_rejected(self):
        self._write("pkg/mod.py", source_query())
        register = self._write_register([self._base_entry()], schema_version=1)
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertIn("schema_version must be 2", stderr)

    # --------------------------------------------------------------- benign

    def test_comment_and_layout_edits_do_not_require_review(self):
        self._write("pkg/mod.py", source_query())
        register = self._write_register([self._base_entry()])
        self._write(
            "pkg/mod.py",
            "\n\n" + source_query(note="A completely different explanation of the same constant"),
        )
        code, stderr = self._run(register)
        self.assertEqual(code, 0, stderr)

    def test_suppression_on_line_above_call_is_recognised(self):
        self._write(
            "pkg/mod.py",
            "import frappe\n\n\ndef query(name):\n"
            "    # nosemgrep: " + self.rule + "\n"
            '    return frappe.db.sql(f"SELECT 1 FROM `tabThing` WHERE name = %(name)s", {"name": name})\n',
        )
        register = self._write_register([self._base_entry()])
        code, stderr = self._run(register)
        self.assertEqual(code, 0, stderr)


if __name__ == "__main__":
    unittest.main()
