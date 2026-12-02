#!/usr/bin/env python3
"""Fail-closed review register for ``# nosemgrep`` SQL suppressions.

Semgrep is configured to fail closed on unresolved findings, but a suppressed
finding never reaches the report. Without a register, adding ``# nosemgrep:
frappe-sql-format-injection`` to any ``frappe.db.sql`` call would silently
remove that call from review.

This checker binds every reviewed suppression to its exact source context:

  * ``path``          - the file containing the suppression
  * ``function``      - the innermost enclosing function at review time
  * ``statement_sha256`` - digest of the canonical (``ast.unparse``) text of the
                          suppressed call expression

It fails when a suppression has no registered entry (a new silent suppression),
when a registered entry no longer matches any suppression (a stale entry), when
the suppressed statement or its enclosing function changes (unreviewed drift),
or when an entry omits its review fields.

Comments, formatting and line numbers are deliberately NOT part of the
identity, so editing the explanatory comment or moving unrelated code does not
require re-review. Changing the SQL text does.

Approval is separate from review: ``owner_signoff`` records the owner/HoE
decision and stays ``null`` until that decision is actually taken. This checker
never invents or infers it.

Usage:
  check_sql_suppressions.py [--root DIR] [--register FILE] [--quiet]
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import sys
from pathlib import Path

DEFAULT_REGISTER = ".github/security/sql_suppression_register.json"
REVIEW_FIELDS = ("fragment_source", "bound_values", "guard", "rationale", "reviewed_by", "reviewed_on")
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "env"}


def fail(message: str) -> None:
    print(f"SQL SUPPRESSION REGISTER FAILED: {message}", file=sys.stderr)
    sys.exit(1)


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def iter_python_files(root: Path):
    for path in sorted(root.rglob("*.py")):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        yield path


def _enclosing_function(tree: ast.AST, line: int) -> str | None:
    best = None
    best_span = None
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        start = node.lineno
        end = getattr(node, "end_lineno", start)
        if start <= line <= end:
            span = end - start
            if best_span is None or span < best_span:
                best, best_span = node.name, span
    return best


def _suppressed_call(tree: ast.AST, line: int) -> ast.Call | None:
    """Return the call a suppression attaches to.

    A suppression may sit inline on the call line or on the comment line
    directly above it. The enclosing ``*.sql`` call is preferred over a nested
    call that happens to share the line.
    """

    def span(node: ast.AST) -> int:
        return getattr(node, "end_lineno", node.lineno) - node.lineno

    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    pool = [node for node in calls if node.lineno == line] or [
        node for node in calls if node.lineno == line + 1
    ]
    if not pool:
        return None
    sql_calls = [node for node in pool if isinstance(node.func, ast.Attribute) and node.func.attr == "sql"]
    return max(sql_calls or pool, key=span)


def scan(root: Path, rule: str) -> list[dict]:
    findings = []
    marker = f"nosemgrep: {rule}"
    for path in iter_python_files(root):
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            fail(f"cannot read {path}: {exc}")
        if marker not in source:
            continue
        try:
            tree = ast.parse(source, filename=str(path))
        except SyntaxError as exc:
            fail(f"cannot parse {path}: {exc}")
        for index, text in enumerate(source.splitlines(), start=1):
            if marker not in text:
                continue
            call = _suppressed_call(tree, index)
            if call is None:
                fail(f"{path}:{index}: suppression is not attached to any expression")
            findings.append(
                {
                    "path": path.relative_to(root).as_posix(),
                    "line": index,
                    "function": _enclosing_function(tree, index),
                    "statement_sha256": sha256(ast.unparse(call)),
                    "statement_preview": " ".join(ast.unparse(call).split())[:80],
                }
            )
    return findings


def load_register(path: Path) -> dict:
    try:
        register = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        fail(f"cannot read register {path}: {exc}")
    for key in ("schema_version", "rule", "purpose", "entries"):
        if key not in register:
            fail(f"register is missing required key '{key}'")
    if not isinstance(register["entries"], list):
        fail("register 'entries' must be a list")
    seen = set()
    for entry in register["entries"]:
        for key in ("path", "function", "statement_sha256", *REVIEW_FIELDS):
            if key not in entry:
                fail(f"entry {entry.get('path', '<unknown>')} is missing '{key}'")
        for key in REVIEW_FIELDS:
            value = entry[key]
            if isinstance(value, str) and not value.strip():
                fail(f"{entry['path']} :: {entry['function']} has an empty '{key}'")
            if key == "bound_values" and not isinstance(value, list):
                fail(f"{entry['path']} :: {entry['function']} 'bound_values' must be a list")
        identity = (entry["path"], entry["function"], entry["statement_sha256"])
        if identity in seen:
            fail(f"duplicate register entry for {identity[0]} :: {identity[1]}")
        seen.add(identity)
    return register


def check(root: Path, register_path: Path, quiet: bool = False) -> int:
    register = load_register(register_path)
    findings = scan(root, register["rule"])
    entries = register["entries"]
    problems = []

    by_path: dict[str, list[dict]] = {}
    for finding in findings:
        by_path.setdefault(finding["path"], []).append(finding)
    entry_by_path: dict[str, list[dict]] = {}
    for entry in entries:
        entry_by_path.setdefault(entry["path"], []).append(entry)

    # A suppression with no entry, or whose statement/function drifted.
    for path, found in sorted(by_path.items()):
        available = list(entry_by_path.get(path, []))
        for finding in found:
            match = None
            for candidate in available:
                if (
                    candidate["function"] == finding["function"]
                    and candidate["statement_sha256"] == finding["statement_sha256"]
                ):
                    match = candidate
                    break
            if match is not None:
                available.remove(match)
                continue
            same_function = [c for c in available if c["function"] == finding["function"]]
            if same_function:
                problems.append(
                    f"{path}:{finding['line']}: suppressed statement changed inside "
                    f"'{finding['function']}' - re-review required "
                    f"(now: {finding['statement_preview']!r})"
                )
            elif available:
                problems.append(
                    f"{path}:{finding['line']}: UNREGISTERED suppression in "
                    f"'{finding['function']}' - no reviewed entry for this call"
                )
            else:
                problems.append(
                    f"{path}:{finding['line']}: UNREGISTERED suppression in "
                    f"'{finding['function']}' - file has no reviewed suppression"
                )

    # An entry with no suppression left behind (removed or renamed).
    for path, path_entries in sorted(entry_by_path.items()):
        found = by_path.get(path, [])
        for entry in path_entries:
            if not any(
                f["function"] == entry["function"] and f["statement_sha256"] == entry["statement_sha256"]
                for f in found
            ):
                problems.append(
                    f"{path}: STALE entry for '{entry['function']}' - no matching suppression "
                    "remains (remove the entry in the same change)"
                )

    if problems:
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        fail(f"{len(problems)} problem(s) between source suppressions and the register")

    if not quiet:
        print(
            f"SQL suppression register OK: {len(findings)} reviewed suppressions across "
            f"{len(by_path)} files, {register['rule']}"
        )
        pending = sum(1 for e in entries if not e.get("owner_signoff"))
        print(f"Owner/HoE sign-off outstanding for {pending} of {len(entries)} entries")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".", help="repository root to scan")
    parser.add_argument("--register", default=DEFAULT_REGISTER, help="register file, relative to root")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv[1:])
    root = Path(args.root).resolve()
    register_path = Path(args.register)
    if not register_path.is_absolute():
        register_path = root / register_path
    return check(root, register_path, quiet=args.quiet)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
