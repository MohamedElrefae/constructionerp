#!/usr/bin/env python3
"""Fail-closed review register for ``# nosemgrep`` SQL suppressions.

Semgrep is configured to fail closed on unresolved findings, but a suppressed
finding never reaches the report. Without a register, adding ``# nosemgrep:
frappe-sql-format-injection`` to any ``frappe.db.sql`` call would silently
remove that call from review.

A suppression is only as safe as the values interpolated into it, so pinning
the suppressed call alone is not enough: a reviewed literal can later become
caller input while the call text and function name stay identical. Each entry
therefore binds the reviewed source context at three levels:

  * ``statement_sha256``  - canonical (``ast.unparse``) text of the suppressed call
  * ``function_sha256``   - canonical text of the whole enclosing function, so a
                            changed ``active_clause``/``eff_expr`` assignment or
                            a changed local literal is caught
  * ``dependencies``      - external code the rationale relies on, pinned the
                            same way: an ``item_revised_value_sql`` helper body,
                            a module-level index-name constant, or every call
                            site that supplies an interpolated identifier

It fails when a suppression has no registered entry, when the call, its
function body or any dependency drifts, when a new caller appears, when an
entry no longer matches any suppression, or when a review field is missing.

Comments and line numbers are deliberately NOT part of the identity, so editing
an explanation or moving unrelated code does not force re-review. Changing AST
content does.

Approval is separate from review: ``owner_signoff`` records the owner/HoE
decision and stays ``null`` until that decision is actually taken. This checker
never invents or infers it.

Usage:
  check_sql_suppressions.py [--root DIR] [--register FILE] [--quiet]
  check_sql_suppressions.py --emit-digests [--root DIR] [--register FILE]

``--emit-digests`` prints the current statement, function and dependency
digests for every registered entry so a reviewer can update the register after
a legitimate, reviewed change. It never writes files and never sets approval.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import sys
from pathlib import Path

DEFAULT_REGISTER = ".github/security/sql_suppression_register.json"
REVIEW_FIELDS = (
    "fragment_source",
    "bound_values",
    "guard",
    "rationale",
    "reviewed_by",
    "reviewed_on",
    "review_class",
)
DEPENDENCY_KINDS = ("function", "module_constant", "call_sites")
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "env"}

_PARSE_CACHE: dict[tuple, ast.AST] = {}


class RegisterError(Exception):
    """Raised for a register/source mismatch. ``check`` converts it to exit 1."""


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def iter_python_files(root: Path):
    for path in sorted(root.rglob("*.py")):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        yield path


def parse_file(path: Path) -> ast.AST:
    resolved = path.resolve()
    try:
        stat = resolved.stat()
        key = (resolved, stat.st_mtime_ns, stat.st_size)
    except OSError as exc:
        raise RegisterError(f"cannot stat {path}: {exc}") from exc
    if key not in _PARSE_CACHE:
        try:
            _PARSE_CACHE[key] = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (OSError, UnicodeDecodeError, SyntaxError) as exc:
            raise RegisterError(f"cannot parse {path}: {exc}") from exc
    return _PARSE_CACHE[key]


def _function_node(tree: ast.AST, name: str) -> ast.AST:
    nodes = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name
    ]
    if not nodes:
        raise RegisterError(f"function '{name}' no longer exists")
    if len(nodes) > 1:
        raise RegisterError(f"function name '{name}' is ambiguous ({len(nodes)} definitions)")
    return nodes[0]


def function_digest(tree: ast.AST, name: str) -> str:
    return sha256(ast.unparse(_function_node(tree, name)))


def _constant_node(tree: ast.AST, name: str) -> ast.AST:
    nodes = []
    for node in getattr(tree, "body", []):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == name for t in targets):
            nodes.append(node)
    if not nodes:
        raise RegisterError(f"module-level constant '{name}' no longer exists")
    if len(nodes) > 1:
        raise RegisterError(f"module-level constant '{name}' is assigned more than once")
    return nodes[0]


def constant_digest(tree: ast.AST, name: str) -> str:
    return sha256(ast.unparse(_constant_node(tree, name)))


def call_sites_digest(root: Path, name: str) -> str:
    """Digest every call to ``name`` in the repository, including its arguments."""
    found = []
    for path in iter_python_files(root):
        try:
            tree = parse_file(path)
        except RegisterError:
            continue
        relative = path.relative_to(root).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Name):
                callee = func.id
            elif isinstance(func, ast.Attribute):
                callee = func.attr
            else:
                continue
            if callee == name:
                found.append(f"{relative}:{sha256(ast.unparse(node))}")
    if not found:
        raise RegisterError(f"no call sites remain for '{name}'")
    return sha256("\n".join(sorted(found)))


def _enclosing_function(tree: ast.AST, line: int) -> str | None:
    best = None
    best_span = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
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
            raise RegisterError(f"cannot read {path}: {exc}") from exc
        if marker not in source:
            continue
        tree = parse_file(path)
        relative = path.relative_to(root).as_posix()
        for index, text in enumerate(source.splitlines(), start=1):
            if marker not in text:
                continue
            call = _suppressed_call(tree, index)
            if call is None:
                raise RegisterError(f"{relative}:{index}: suppression is not attached to any expression")
            function = _enclosing_function(tree, index)
            findings.append(
                {
                    "path": relative,
                    "line": index,
                    "function": function,
                    "statement_sha256": sha256(ast.unparse(call)),
                    "statement_preview": " ".join(ast.unparse(call).split())[:80],
                    "function_sha256": function_digest(tree, function),
                }
            )
    return findings


def _validate_signoff(entry: dict) -> None:
    """An owner sign-off is either absent or an explicit, dated decision record.

    The register must never carry an inferred, boolean or bare-string approval:
    only a record naming the decision, the approver and the date counts.
    """
    signoff = entry.get("owner_signoff")
    if signoff is None:
        return
    where = f"{entry.get('path')} :: {entry.get('function')}"
    if not isinstance(signoff, dict):
        raise RegisterError(f"{where} 'owner_signoff' must be null or an object")
    if signoff.get("decision") not in ("approved", "rejected"):
        raise RegisterError(f"{where} 'owner_signoff.decision' must be 'approved' or 'rejected'")
    for key in ("approved_by", "approved_on"):
        value = signoff.get(key)
        if not isinstance(value, str) or not value.strip():
            raise RegisterError(f"{where} 'owner_signoff.{key}' must be a non-empty string")
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", signoff["approved_on"].strip()):
        raise RegisterError(f"{where} 'owner_signoff.approved_on' must be YYYY-MM-DD")


def load_register(path: Path) -> dict:
    try:
        register = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RegisterError(f"cannot read register {path}: {exc}") from exc
    for key in ("schema_version", "rule", "purpose", "entries"):
        if key not in register:
            raise RegisterError(f"register is missing required key '{key}'")
    if register["schema_version"] != 2:
        raise RegisterError(f"register schema_version must be 2, found {register['schema_version']!r}")
    if not isinstance(register["entries"], list):
        raise RegisterError("register 'entries' must be a list")
    seen = set()
    for entry in register["entries"]:
        for key in (
            "path",
            "function",
            "statement_sha256",
            "function_sha256",
            "dependencies",
            *REVIEW_FIELDS,
        ):
            if key not in entry:
                raise RegisterError(f"entry {entry.get('path', '<unknown>')} is missing '{key}'")
        for key in REVIEW_FIELDS:
            value = entry[key]
            if isinstance(value, str) and not value.strip():
                raise RegisterError(f"{entry['path']} :: {entry['function']} has an empty '{key}'")
            if key == "bound_values" and not isinstance(value, list):
                raise RegisterError(f"{entry['path']} :: {entry['function']} 'bound_values' must be a list")
        if not isinstance(entry["dependencies"], list):
            raise RegisterError(f"{entry['path']} :: {entry['function']} 'dependencies' must be a list")
        _validate_signoff(entry)
        for dependency in entry["dependencies"]:
            if not isinstance(dependency, dict):
                raise RegisterError(f"{entry['path']} :: {entry['function']} has a non-object dependency")
            if dependency.get("kind") not in DEPENDENCY_KINDS:
                raise RegisterError(
                    f"{entry['path']} :: {entry['function']} has dependency kind "
                    f"{dependency.get('kind')!r}, expected one of {DEPENDENCY_KINDS}"
                )
            if not str(dependency.get("name", "")).strip():
                raise RegisterError(f"{entry['path']} :: {entry['function']} dependency is missing 'name'")
            if (
                dependency["kind"] in ("function", "module_constant")
                and not str(dependency.get("path", "")).strip()
            ):
                raise RegisterError(
                    f"{entry['path']} :: {entry['function']} dependency "
                    f"'{dependency['name']}' is missing 'path'"
                )
            if not str(dependency.get("sha256", "")).strip():
                raise RegisterError(
                    f"{entry['path']} :: {entry['function']} dependency "
                    f"'{dependency['name']}' is missing 'sha256'"
                )
        identity = (entry["path"], entry["function"], entry["statement_sha256"])
        if identity in seen:
            raise RegisterError(f"duplicate register entry for {identity[0]} :: {identity[1]}")
        seen.add(identity)
    return register


def recompute_dependency(root: Path, dependency: dict) -> str:
    kind = dependency["kind"]
    if kind == "call_sites":
        return call_sites_digest(root, dependency["name"])
    tree = parse_file(root / dependency["path"])
    if kind == "function":
        return function_digest(tree, dependency["name"])
    return constant_digest(tree, dependency["name"])


def _match_problems(root: Path, findings: list[dict], entries: list[dict]) -> list[str]:
    problems = []
    by_path: dict[str, list[dict]] = {}
    for finding in findings:
        by_path.setdefault(finding["path"], []).append(finding)
    entry_by_path: dict[str, list[dict]] = {}
    for entry in entries:
        entry_by_path.setdefault(entry["path"], []).append(entry)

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
            if match is None:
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
                continue
            available.remove(match)
            if match["function_sha256"] != finding["function_sha256"]:
                problems.append(
                    f"{path}: '{finding['function']}' body changed since review - the suppressed "
                    "call is unchanged but the source context that makes it safe is not "
                    "(re-review the function, then update function_sha256)"
                )
            for dependency in match["dependencies"]:
                try:
                    current = recompute_dependency(root, dependency)
                except RegisterError as exc:
                    problems.append(
                        f"{path}: '{finding['function']}' depends on "
                        f"{dependency['kind']} '{dependency['name']}', which is no longer "
                        f"recomputable: {exc}"
                    )
                    continue
                if current != dependency["sha256"]:
                    problems.append(
                        f"{path}: '{finding['function']}' dependency "
                        f"{dependency['kind']} '{dependency['name']}' changed since review - "
                        "re-review required"
                    )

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
    return problems


def check(root: Path, register_path: Path, quiet: bool = False) -> int:
    register = load_register(register_path)
    findings = scan(root, register["rule"])
    problems = _match_problems(root, findings, register["entries"])
    if problems:
        raise RegisterError("\n".join(problems))
    if not quiet:
        print(
            f"SQL suppression register OK: {len(findings)} reviewed suppressions across "
            f"{len({f['path'] for f in findings})} files, {register['rule']}"
        )
        dependencies = sum(len(e["dependencies"]) for e in register["entries"])
        print(f"Reviewed source context pinned: {len(findings)} function bodies, {dependencies} dependencies")
        pending = sum(1 for e in register["entries"] if not e.get("owner_signoff"))
        print(f"Owner/HoE sign-off outstanding for {pending} of {len(register['entries'])} entries")
    return 0


def emit_digests(root: Path, register_path: Path) -> int:
    register = load_register(register_path)
    current = {(f["path"], f["function"], f["statement_sha256"]): f for f in scan(root, register["rule"])}
    payload = []
    for entry in register["entries"]:
        key = (entry["path"], entry["function"], entry["statement_sha256"])
        finding = current.get(key)
        dependencies = []
        for dependency in entry["dependencies"]:
            try:
                digest = recompute_dependency(root, dependency)
            except RegisterError as exc:
                digest = f"<unavailable: {exc}>"
            dependencies.append({**dependency, "sha256": digest})
        payload.append(
            {
                "path": entry["path"],
                "function": entry["function"],
                "statement_sha256": finding["statement_sha256"] if finding else "<no longer present>",
                "function_sha256": finding["function_sha256"] if finding else "<no longer present>",
                "dependencies": dependencies,
            }
        )
    print(json.dumps(payload, indent=2))
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".", help="repository root to scan")
    parser.add_argument("--register", default=DEFAULT_REGISTER, help="register file, relative to root")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument(
        "--emit-digests",
        action="store_true",
        help="print current statement/function/dependency digests for every registered entry",
    )
    args = parser.parse_args(argv[1:])
    root = Path(args.root).resolve()
    register_path = Path(args.register)
    if not register_path.is_absolute():
        register_path = root / register_path
    try:
        if args.emit_digests:
            return emit_digests(root, register_path)
        return check(root, register_path, quiet=args.quiet)
    except RegisterError as exc:
        for line in str(exc).splitlines():
            print(f"  - {line}", file=sys.stderr)
        print("SQL SUPPRESSION REGISTER FAILED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
