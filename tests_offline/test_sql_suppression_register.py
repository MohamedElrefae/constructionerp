"""Negative and positive coverage for the SQL suppression review register.

The register exists so that a Semgrep suppression of a SQL finding cannot
silently bypass review. These tests prove the checker fails for every way a
suppression can appear or drift without a matching reviewed entry, and that
comment-only edits do not force needless re-review.
"""

import contextlib
import importlib.util
import io
import json
import sys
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
SAMPLE = """import frappe


def query(name):
    # SQL fragments are fixed schema-dependent constants; values use bound parameters.
    return frappe.db.sql(  # nosemgrep: {rule}
        f"SELECT name FROM `tabThing` WHERE name = %(name)s",
        {{"name": name}},
        as_dict=True,
    )
"""


def _entry(path="pkg/mod.py", function="query", **overrides):
    entry = {
        "path": path,
        "function": function,
        "statement_sha256": "0" * 64,
        "fragment_source": "fixed test fragment",
        "bound_values": ["name"],
        "guard": "test guard",
        "rationale": "test rationale",
        "reviewed_by": "test suite",
        "reviewed_on": "2026-12-02",
        "review_class": "test",
        "owner_signoff": None,
    }
    entry.update(overrides)
    return entry


class TestSQLSuppressionRegister(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "pkg").mkdir()
        self.rule = RULE

    def tearDown(self):
        self._tmp.cleanup()

    def _write_source(self, body):
        (self.root / "pkg" / "mod.py").write_text(body, encoding="utf-8")

    def _write_register(self, entries):
        register = {
            "schema_version": 1,
            "rule": self.rule,
            "purpose": "test register",
            "entries": entries,
        }
        path = self.root / "register.json"
        path.write_text(json.dumps(register), encoding="utf-8")
        return path

    def _scan_entry(self):
        findings = CHECKER.scan(self.root, self.rule)
        self.assertEqual(len(findings), 1, findings)
        return _entry(
            path=findings[0]["path"],
            function=findings[0]["function"],
            statement_sha256=findings[0]["statement_sha256"],
        )

    def _run(self, register_path):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            try:
                code = CHECKER.check(self.root, register_path, quiet=True)
            except SystemExit as exc:
                return exc.code, stderr.getvalue()
        return code, stderr.getvalue()

    # ----------------------------------------------------------- repository

    def test_repository_register_matches_every_suppression(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            code = CHECKER.check(REPO_ROOT, REGISTER_PATH, quiet=True)
        self.assertEqual(code, 0, stderr.getvalue())

    def test_repository_register_pins_the_phase1_suppressions(self):
        register = json.loads(REGISTER_PATH.read_text(encoding="utf-8"))
        self.assertEqual(register["rule"], RULE)
        self.assertEqual(register["schema_version"], 1)
        self.assertEqual(len(register["entries"]), 19)
        phase1 = [e for e in register["entries"] if e["review_class"] == "phase1-reassessment-2026-12-02"]
        self.assertEqual(len(phase1), 15)
        for entry in register["entries"]:
            self.assertIsNone(
                entry["owner_signoff"],
                "owner sign-off must stay null until the owner actually decides",
            )
            self.assertTrue(entry["rationale"].strip())
            self.assertTrue(entry["fragment_source"].strip())
            self.assertIsInstance(entry["bound_values"], list)

    # -------------------------------------------------------------- failure

    def test_new_unregistered_suppression_fails(self):
        self._write_source(SAMPLE.format(rule=self.rule))
        register = self._write_register([self._scan_entry()])
        # A second suppressed call appears without a reviewed entry.
        self._write_source(
            SAMPLE.format(rule=self.rule)
            + "\n\ndef other(name):\n"
            + "    return frappe.db.sql(  # nosemgrep: "
            + self.rule
            + '\n        f"SELECT 1 FROM `tabThing` WHERE name = %(name)s",\n'
            + '        {"name": name},\n    )\n'
        )
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertIn("UNREGISTERED", stderr)

    def test_edited_statement_fails(self):
        self._write_source(SAMPLE.format(rule=self.rule))
        register = self._write_register([self._scan_entry()])
        self._write_source(SAMPLE.format(rule=self.rule).replace("SELECT name FROM", "SELECT name, 1 FROM"))
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertIn("suppressed statement changed", stderr)

    def test_moved_function_fails(self):
        self._write_source(SAMPLE.format(rule=self.rule))
        register = self._write_register([self._scan_entry()])
        self._write_source(SAMPLE.format(rule=self.rule).replace("def query(", "def renamed("))
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertTrue("UNREGISTERED" in stderr or "STALE" in stderr)

    def test_stale_entry_fails(self):
        self._write_source(SAMPLE.format(rule=self.rule))
        register = self._write_register([self._scan_entry()])
        self._write_source("import frappe\n\n\ndef query(name):\n    return name\n")
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertIn("STALE", stderr)

    def test_missing_review_field_fails(self):
        self._write_source(SAMPLE.format(rule=self.rule))
        entry = self._scan_entry()
        entry["rationale"] = "   "
        register = self._write_register([entry])
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertIn("empty 'rationale'", stderr)

    def test_missing_required_key_fails(self):
        self._write_source(SAMPLE.format(rule=self.rule))
        entry = self._scan_entry()
        del entry["guard"]
        register = self._write_register([entry])
        code, stderr = self._run(register)
        self.assertEqual(code, 1)
        self.assertIn("missing 'guard'", stderr)

    # --------------------------------------------------------------- benign

    def test_comment_and_layout_edits_do_not_require_review(self):
        self._write_source(SAMPLE.format(rule=self.rule))
        register = self._write_register([self._scan_entry()])
        # Same statement, different comment wording, extra blank lines above.
        self._write_source(
            "\n\nimport frappe\n\n\ndef query(name):\n"
            "    # A completely different explanation of the same reviewed constant.\n"
            "    return frappe.db.sql(  # nosemgrep: "
            + self.rule
            + '\n        f"SELECT name FROM `tabThing` WHERE name = %(name)s",\n'
            + '        {"name": name},\n        as_dict=True,\n    )\n'
        )
        code, stderr = self._run(register)
        self.assertEqual(code, 0, stderr)

    def test_suppression_on_line_above_call_is_recognised(self):
        self._write_source(
            "import frappe\n\n\ndef query(name):\n"
            "    # nosemgrep: " + self.rule + "\n"
            '    return frappe.db.sql(f"SELECT 1 FROM `tabThing` WHERE name = %(name)s", {"name": name})\n'
        )
        entry = self._scan_entry()
        register = self._write_register([entry])
        code, stderr = self._run(register)
        self.assertEqual(code, 0, stderr)


if __name__ == "__main__":
    unittest.main()
