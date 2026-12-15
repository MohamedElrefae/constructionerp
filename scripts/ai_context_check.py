#!/usr/bin/env python3
"""Validate critical Construction ERP facts before seeding AI memory."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass
class CheckResult:
    check_id: str
    name: str
    passed: bool
    details: list[str]


def _read_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected a JSON object in {path}, got {type(value).__name__}")
    return value


def _check(check_id: str, name: str, callback) -> CheckResult:
    try:
        passed, details = callback()
        return CheckResult(check_id, name, passed, list(details))
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        return CheckResult(check_id, name, False, [f"{type(exc).__name__}: {exc}"])


def _memory_files(root: Path) -> tuple[bool, list[str]]:
    details = []
    for filename in ("AGENTS.md", "SESSION_MEMORY.md"):
        path = root / filename
        if path.is_file():
            details.append(f"{filename} exists ({path.stat().st_size} bytes)")
        else:
            return False, [*details, f"{filename} missing at {path}"]
    return True, details


def _git_state(root: Path) -> tuple[bool, list[str]]:
    values = []
    for args, label in (
        (("rev-parse", "--abbrev-ref", "HEAD"), "Branch"),
        (("rev-parse", "--short", "HEAD"), "Latest commit"),
        (("rev-list", "--count", "HEAD"), "Total commits"),
    ):
        result = subprocess.run(["git", *args], cwd=root, text=True, capture_output=True, check=False)
        if result.returncode:
            diagnostic = result.stderr.strip() or result.stdout.strip() or "no output"
            return False, [f"{label} query failed: {diagnostic}"]
        values.append(f"{label}: {result.stdout.strip()}")
    return True, values


def _boq_item(root: Path) -> tuple[bool, list[str]]:
    data = _read_json(root / "construction" / "construction" / "doctype" / "boq_item" / "boq_item.json")
    names = {field["fieldname"] for field in data.get("fields", [])}
    details = []
    passed = True
    for field in ("cost_item", "structure"):
        if field in names:
            details.append(f"'{field}' field exists")
        else:
            passed = False
            details.append(f"'{field}' field MISSING")
    for field in ("item_code", "item_name"):
        if field not in names:
            details.append(f"'{field}' correctly ABSENT")
        else:
            passed = False
            details.append(f"'{field}' unexpectedly PRESENT")
    details.append(f"Total fields: {len(names)}")
    return passed, details


def _boq_structure(root: Path) -> tuple[bool, list[str]]:
    path = root / "construction" / "construction" / "doctype" / "boq_structure" / "boq_structure.json"
    names = {field["fieldname"] for field in _read_json(path).get("fields", [])}
    required = {"lft", "rgt", "old_parent", "is_group", "wbs_code"}
    missing = sorted(required - names)
    return not missing, [
        f"'{name}' field {'MISSING' if name in missing else 'exists'}" for name in sorted(required)
    ]


def _css(root: Path) -> tuple[bool, list[str]]:
    path = root / "construction" / "hooks.py"
    text = path.read_text(encoding="utf-8")
    start = text.find("app_include_css = [")
    end = text.find("]", start)
    block = text[start:end]
    expected = (
        "modern_theme.css",
        "scope_context.css",
        "vite_extensions.css",
        "vite_form_override.css",
        "vite_list_override.css",
        "vfc_sections.css",
    )
    details = [f"app_include_css has {block.count('.css')} CSS file registrations"]
    missing = [name for name in expected if name not in block]
    details.extend(f"'{name}' {'NOT registered' if name in missing else 'registered'}" for name in expected)
    return not missing, details


def _theme_api(root: Path) -> tuple[bool, list[str]]:
    text = (root / "construction" / "api" / "theme_api.py").read_text(encoding="utf-8")
    whitelist_count = text.count("@frappe.whitelist")
    function_count = sum(
        line.startswith("def ") or line.startswith("async def ") for line in text.splitlines()
    )
    details = [f"Whitelisted endpoints: {whitelist_count}", f"Total functions: {function_count}"]
    return whitelist_count == 17 and function_count == 33, details


def _patches(root: Path) -> tuple[bool, list[str]]:
    path = root / "construction" / "patches"
    expected = ("v6_0", "v6_1", "v6_2", "v6_3", "v6_4", "v6_5", "v6_6", "v6_7", "v6_8", "v7_1", "v7_2")
    missing = [name for name in expected if not (path / name).exists()]
    file_name = "v7_0_migrate_quantity_revisions.py"
    if not (path / file_name).exists():
        missing.append(file_name)
    return not missing, [
        "All expected migration paths exist" if not missing else f"Missing: {', '.join(missing)}"
    ]


def _registry(root: Path) -> tuple[bool, list[str]]:
    expected = {
        "advance_recovery_policy",
        "bank_credit_facility",
        "boq_header",
        "boq_import_batch",
        "boq_item",
        "boq_item_stage",
        "boq_cost_analysis",
        "boq_cost_analysis_detail",
        "boq_quantity_revision",
        "boq_structure",
        "construction_settings",
        "construction_theme",
        "contract_bank_guarantee",
        "contract_commercial_profile",
        "contract_deduction_cutover",
        "contract_deduction_opening",
        "contract_deduction_rule",
        "contract_deduction_template",
        "contract_deduction_template_rule",
        "contract_deduction_type",
        "contract_held_fund_pool",
        "contract_held_fund_release",
        "contract_lg_amendment",
        "contract_lg_reduction_request",
        "contract_quantity_tolerance_policy",
        "correlated_mandate",
        "correlated_mandate_policy",
        "costitem",
        "direct_labor_designation",
        "execution_breakdown_node",
        "execution_code_counter",
        "execution_mapping_audit",
        "form_layout_profile",
        "ipc_adjustment",
        "ipc_adjustment_item",
        "ipc_advance_settlement_evidence",
        "ipc_calculation",
        "ipc_calculation_item",
        "ipc_contract_certificate",
        "ipc_contract_certificate_member",
        "ipc_deduction_line",
        "ipc_financial_summary",
        "ipc_financial_account_profile",
        "ipc_financial_account_mapping",
        "ipc_invoice_link_audit",
        "ipc_measurement_snapshot",
        "ipc_negative_supply_carry",
        "location_measurement_policy",
        "location_plan_standard",
        "location_plan_standard_unit",
        "location_unit_exception",
        "location_unit_exception_line",
        "journal_entry",
        "mandate_audit_event",
        "modern_theme_settings",
        "plantresource",
        "progress_measurement",
        "progress_measurement_line",
        "project_location",
        "project_location_audit",
        "resource_price_history",
        "retention_policy",
        "sales_invoice_ipc_summary",
        "scope_report_access_log",
        "stage_plan_revision",
        "stage_plan_revision_line",
        "user_desk_theme",
        "user_scope_context",
        "variation_order",
        "vo_line",
    }
    folders = root / "construction" / "construction" / "doctype"
    found = {entry.name for entry in folders.iterdir() if entry.is_dir() and not entry.name.startswith("_")}
    missing, extra = sorted(expected - found), sorted(found - expected)
    details = [
        f"All {len(expected)} expected DocTypes present" if not missing else f"Missing: {', '.join(missing)}"
    ]
    details.extend(f"Unexpected DocType folder found: '{name}'" for name in extra)
    return not missing and not extra, details


def _schema_drift(root: Path) -> tuple[bool, list[str]]:
    child = root / "scripts" / "schema_drift_checker.py"
    try:
        result = subprocess.run(
            [sys.executable, str(child)], cwd=root, text=True, capture_output=True, check=False
        )
    except OSError as exc:
        return False, [f"schema drift checker could not launch: {type(exc).__name__}: {exc}"]
    if result.returncode == 0:
        return True, ["docs/ai/SCHEMA_FACTS.md matches live DocType JSON"]
    diagnostic = result.stdout.strip() or result.stderr.strip() or "child exited without diagnostics"
    return False, [f"docs/ai/SCHEMA_FACTS.md drift detected: {diagnostic}"]


def _resource_schema(root: Path) -> tuple[bool, list[str]]:
    base = root / "construction" / "construction" / "doctype"
    expected = (
        ("costitem", "cost_item.json", "cost_item_code"),
        ("plantresource", "plant_resource.json", "resource_code"),
    )
    details = []
    passed = True
    for folder, filename, key in expected:
        names = {field["fieldname"] for field in _read_json(base / folder / filename).get("fields", [])}
        if key in names:
            details.append(f"{folder}: '{key}' field exists")
        else:
            passed = False
            details.append(f"{folder}: '{key}' field MISSING")
    return passed, details


def _adr(root: Path) -> tuple[bool, list[str]]:
    count = (root / "ADR.md").read_text(encoding="utf-8").count("## ADR-")
    return count >= 7, [f"ADR.md contains {count} ADRs"]


_REQUIRE_RE = re.compile(r'require\(\s*["\']([^"\']+)["\']\s*\)')


def _node_pkg_installed(pkg: str, tests_dir: Path, root: Path) -> bool:
    for base in (tests_dir / "node_modules", root / "node_modules"):
        if (base / pkg / "package.json").is_file():
            return True
    return False


def _missing_node_deps(path: Path, tests_dir: Path, root: Path) -> list[str]:
    """External npm packages a test requires that are not installed yet.

    Relative and ``node:`` specifiers are always resolvable and are ignored.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    missing = []
    for spec in _REQUIRE_RE.findall(text):
        if spec.startswith("node:") or spec.startswith("."):
            continue
        # scoped packages are "@scope/name"; bare ones are a single segment
        parts = spec.split("/")
        pkg = "/".join(parts[:2]) if spec.startswith("@") else parts[0]
        if not _node_pkg_installed(pkg, tests_dir, root):
            missing.append(pkg)
    return sorted(set(missing))


def _needs_pinned_vendor(path: Path) -> bool:
    """True when a test reads Frappe/ERPNext source it can only get from a vendor tree."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False
    return "F44_PINNED_VENDOR_ROOT" in text or "pinned vendor" in text


def _pinned_vendor_available(root: Path) -> bool:
    """A vendor tree reachable without F44_PINNED_VENDOR_ROOT.

    The tests resolve vendor files as siblings of the checkout, so a bench
    layout (apps/construction next to apps/frappe) satisfies them, while a
    bare GitHub checkout at step 16 does not — CI exports
    F44_PINNED_VENDOR_ROOT only in the later "Run JS Property Tests" step.
    """
    if os.environ.get("F44_PINNED_VENDOR_ROOT"):
        return True
    return (root.parent / "frappe").is_dir() or (root.parent.parent / "frappe").is_dir()


def _js_regressions(root: Path) -> tuple[bool, list[str]]:
    """SCP-C11 — run the offline Node unit/regression tests.

    These are the only automated net over the client-side logic (the VFC
    layout engine, profile merge, BOQ query shaping, scope filters). Without
    this check they were reachable only by a command written in each file's
    own header — which is how a real defect survived: nothing ran the suite.

    Browser/integration tests are deliberately excluded. They need a running
    bench and credentials, and the workflow proposal (§5.2) forbids gates from
    starting services or invoking a browser. They stay documented and manual,
    named by the ``test_browser_`` prefix so the exclusion is visible rather
    than silent.
    """
    tests_dir = root / "construction" / "tests"
    if not tests_dir.is_dir():
        return False, [f"missing tests directory: {tests_dir}"]

    all_tests = sorted(tests_dir.glob("test_*.js"))
    excluded = sorted(p.name for p in all_tests if p.name.startswith("test_browser_"))
    files = [p for p in all_tests if not p.name.startswith("test_browser_")]
    if not files:
        return False, [f"no unit tests matched {tests_dir}/test_*.js"]

    # A test may require an npm package (e.g. fast-check) or a pinned vendor
    # tree. node_modules is gitignored, and in CI `npm ci` runs in a LATER step
    # than the one that calls this check; likewise F44_PINNED_VENDOR_ROOT is
    # only exported by the later "Run JS Property Tests" step. Running those
    # tests here would fail for a missing prerequisite rather than a real
    # regression. Defer them explicitly and say so — CI runs them itself once
    # the prerequisite exists.
    runnable, deferred = [], []
    for path in files:
        reasons = []
        missing = _missing_node_deps(path, tests_dir, root)
        if missing:
            reasons.append("deps not installed: " + ", ".join(missing))
        if _needs_pinned_vendor(path) and not _pinned_vendor_available(root):
            reasons.append("no pinned vendor root (F44_PINNED_VENDOR_ROOT unset, no sibling frappe/)")
        (deferred if reasons else runnable).append((path, reasons))

    details = []
    if deferred:
        details.append(
            "deferred (prerequisite unavailable here; CI runs these in "
            "'Run JS Property Tests'): " + "; ".join(f"{p.name} [{', '.join(r)}]" for p, r in deferred)
        )
    if not runnable:
        details.append("no runnable unit tests after deferral")
        return True, details  # nothing to run is not a failure of this check

    node = shutil.which("node")
    if node is None:
        # Explicit blocked result (Standard §16): a missing dependency is
        # reported, never silently skipped.
        return False, [
            "node not found on PATH — JS regressions cannot run. Install Node.js, "
            "or run them manually: node --test construction/tests/test_*.js"
        ]

    cmd = [node, "--test", *[str(p) for p, _ in runnable]]
    try:
        proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=300, check=False)
    except subprocess.TimeoutExpired:
        return False, ["node --test timed out after 300s"]

    output = (proc.stdout or "") + (proc.stderr or "")
    passed = re.search(r"^\u2139 pass (\d+)", output, re.M)
    failed = re.search(r"^\u2139 fail (\d+)", output, re.M)
    n_pass = int(passed.group(1)) if passed else None
    n_fail = int(failed.group(1)) if failed else None

    details.insert(0, f"{len(runnable)} file(s) run via `node --test`")
    if excluded:
        details.append("excluded browser tests (need a running bench + credentials): " + ", ".join(excluded))
    if n_pass is not None:
        details.append(f"{n_pass} passed")
    if n_fail is not None:
        details.append(f"{n_fail} failed")

    if proc.returncode != 0 or (n_fail is not None and n_fail > 0):
        # Surface the failing test names so the report names the cause.
        for line in output.splitlines():
            if line.startswith("✖") and "failing tests" not in line:
                details.append(line.strip())
        return False, details

    if n_pass is None:
        # Ran but produced no recognisable summary — never call that a pass.
        return False, [*details, "node --test produced no parseable summary"]

    details.append("ALL PASS")
    return True, details


def run_checks(root: Path) -> list[CheckResult]:
    checks = (
        ("SCP-C1", "Core Memory Files", _memory_files),
        ("SCP-C2", "Git State", _git_state),
        ("SCP-C3", "BOQ Item Schema", _boq_item),
        ("SCP-C4", "BOQ Structure NestedSet", _boq_structure),
        ("SCP-C5", "CSS Registration", _css),
        ("SCP-C6", "Theme API Endpoints", _theme_api),
        ("SCP-C7", "Migration Patches", _patches),
        ("SCP-C8", "DocType Registry", _registry),
        ("SCP-C8B", "Schema Facts Drift", _schema_drift),
        ("SCP-C9", "CostItem and PlantResource", _resource_schema),
        ("SCP-C10", "Architecture Decisions", _adr),
        ("SCP-C11", "JS Regression Tests", _js_regressions),
    )
    return [
        _check(check_id, name, lambda callback=callback: callback(root))
        for check_id, name, callback in checks
    ]


def _report(results: list[CheckResult], root: Path, json_mode: bool) -> int:
    passed = sum(result.passed for result in results)
    failed = len(results) - passed
    if json_mode:
        payload = {
            "repo_root": str(root),
            "checks": [
                {
                    "id": result.check_id,
                    "name": result.name,
                    "status": "PASS" if result.passed else "FAIL",
                    "details": result.details,
                }
                for result in results
            ],
            "passed": passed,
            "failed": failed,
        }
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        for result in results:
            print(f"\n{'-' * 60}\n{result.check_id}. {result.name}\n{'-' * 60}")
            for detail in result.details:
                print(f"  {'PASS' if result.passed else 'FAIL'}: {detail}")
        print(f"\nChecks passed: {passed}\nChecks failed: {failed}")
        print("\nALL CHECKS PASSED" if not failed else f"\n{failed} CHECK(S) FAILED")
    return 0 if not failed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate Construction ERP AI context")
    parser.add_argument("--repo-root", type=Path, help="repository root to validate")
    parser.add_argument("--json", action="store_true", help="emit one JSON result object")
    args = parser.parse_args(argv)
    root = (args.repo_root or Path(__file__).resolve().parents[1]).resolve()
    return _report(run_checks(root), root, args.json)


if __name__ == "__main__":
    sys.exit(main())
