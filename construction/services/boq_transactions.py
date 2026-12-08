"""Transaction guards for maintained BOQ aggregates on MariaDB.

Frappe can lock a document before its controller runs. Consequently waiting
for a header after locking a child can deadlock another child writer. Header
and aggregate locks after child acquisition never wait: contention aborts the
whole operation. New structure insertion locks the header first and may wait
at most five seconds, preserving serialized concurrent WBS generation.
FOR UPDATE also makes aggregate reads current under REPEATABLE READ; a parent
lock alone does not refresh a transaction's earlier consistent-read snapshot.
"""

import frappe
from frappe import _


def current_boq_sql(query, values, **kwargs):
    """Execute an explicit current locking read; prevent partial commits on failure."""
    try:
        return frappe.db.sql(query, values, **kwargs)
    except (frappe.QueryTimeoutError, frappe.QueryDeadlockError) as exc:
        database = frappe.db

        # Some older services catch errors and return a result. A savepoint
        # rollback is insufficient after a lock failure or server deadlock.
        # Keep refusing commit until the caller rolls back the whole transaction.
        # Register again because CallbackManager removes a callback before run.
        def refuse_partial_commit():
            database.before_commit.add(refuse_partial_commit)
            frappe.throw(
                _("BOQ changed concurrently. Roll back and retry the complete operation."),
                frappe.QueryTimeoutError,
            )

        database.before_commit.add(refuse_partial_commit)
        raise frappe.QueryTimeoutError(
            _("This BOQ is being changed by another user. Retry the complete operation.")
        ) from exc


def lock_boq_header(boq_header, *, before_insert=False):
    """Serialize writers of one BOQ; locks last until the caller commits/rolls back."""
    if not boq_header:
        return None
    query = "SELECT name, status FROM `tabBOQ Header` WHERE name = %s FOR UPDATE NOWAIT"
    if before_insert:
        # Fixed SQL, not a user-supplied wait clause. Called before a new
        # structure's naming, sibling locks, child creation and persistence.
        query = "SELECT name, status FROM `tabBOQ Header` WHERE name = %s FOR UPDATE WAIT 5"
    rows = current_boq_sql(
        query,
        boq_header,
        as_dict=True,
    )
    if not rows:
        frappe.throw(_("BOQ Header {0} does not exist.").format(boq_header), frappe.DoesNotExistError)
    return rows[0]


def lock_boq_structure_tree(timeout=5):
    """Serialize global NestedSet (lft/rgt) mutations on BOQ Structure across headers."""
    if getattr(frappe.db, "db_type", "mariadb") not in ("mariadb", "mysql"):
        return

    held = getattr(frappe.local, "_boq_structure_tree_locks", None)
    if held is None:
        held = set()
        frappe.local._boq_structure_tree_locks = held

    db_name = getattr(getattr(frappe, "conf", None), "db_name", None) or "default"
    lock_key = f"construction_boq_tree:{db_name}"[:64]
    if lock_key in held:
        return

    rows = frappe.db.sql("SELECT GET_LOCK(%s, %s)", (lock_key, int(timeout)))
    if not rows or rows[0][0] != 1:
        frappe.throw(
            _("This BOQ is being changed by another user. Retry the complete operation."),
            frappe.QueryTimeoutError,
        )
    held.add(lock_key)

    def _release():
        try:
            if lock_key in held:
                frappe.db.sql("SELECT RELEASE_LOCK(%s)", (lock_key,))
        except Exception:
            pass
        finally:
            held.discard(lock_key)

    if hasattr(frappe.db, "after_commit") and hasattr(frappe.db.after_commit, "add"):
        frappe.db.after_commit.add(_release)
    if hasattr(frappe.db, "after_rollback") and hasattr(frappe.db.after_rollback, "add"):
        frappe.db.after_rollback.add(_release)


def _validate_boq_structure_graph(rows):
    """Validate BOQ Structure parent links and detect missing parents, cross-header links, and cycles."""
    row_by_name = {r.name: r for r in rows}
    children_by_parent = {}
    valid_parent = {}
    roots = []
    issues = []

    for r in rows:
        parent = (r.get("parent_structure") or "").strip()
        child_hdr = (r.get("boq_header") or "").strip()
        if not parent:
            roots.append(r.name)
            continue
        if parent == r.name:
            issues.append(
                {
                    "issue_type": "cycle",
                    "structure": r.name,
                    "boq_header": child_hdr,
                    "parent_structure": parent,
                    "cycle": [r.name, parent],
                    "detail": f"cycle: {r.name} -> {parent}",
                }
            )
            continue
        parent_row = row_by_name.get(parent)
        if not parent_row:
            issues.append(
                {
                    "issue_type": "missing_parent",
                    "structure": r.name,
                    "boq_header": child_hdr,
                    "parent_structure": parent,
                    "detail": f"missing parent: {r.name} -> {parent}",
                }
            )
            continue
        parent_hdr = (parent_row.get("boq_header") or "").strip()
        if child_hdr != parent_hdr:
            issues.append(
                {
                    "issue_type": "cross_header_parent",
                    "structure": r.name,
                    "boq_header": child_hdr,
                    "parent_structure": parent,
                    "parent_boq_header": parent_hdr,
                    "detail": f"cross-header parent: {r.name} ({child_hdr}) -> {parent} ({parent_hdr})",
                }
            )
            continue
        valid_parent[r.name] = parent
        children_by_parent.setdefault(parent, []).append(r.name)

    state = {}  # 0=unvisited, 1=visiting, 2=clean, 3=cycle or cycle descendant
    for name in sorted(valid_parent):
        if state.get(name, 0) != 0:
            continue
        path = []
        path_index = {}
        curr = name
        while curr and state.get(curr, 0) == 0:
            path_index[curr] = len(path)
            path.append(curr)
            state[curr] = 1
            curr = valid_parent.get(curr)

        if curr and state.get(curr) == 1:
            cycle_start = path_index[curr]
            cycle_nodes = path[cycle_start:]
            issues.append(
                {
                    "issue_type": "cycle",
                    "structure": cycle_nodes[0],
                    "boq_header": (row_by_name[cycle_nodes[0]].get("boq_header") or "").strip(),
                    "cycle": [*cycle_nodes, curr],
                    "detail": f"cycle: {' -> '.join([*cycle_nodes, curr])}",
                }
            )
            for node in path[:cycle_start]:
                issues.append(
                    {
                        "issue_type": "cycle_descendant",
                        "structure": node,
                        "boq_header": (row_by_name[node].get("boq_header") or "").strip(),
                        "parent_structure": valid_parent[node],
                        "detail": f"cycle descendant: {node} -> {valid_parent[node]}",
                    }
                )
            for node in path:
                state[node] = 3
        elif curr and state.get(curr) == 3:
            for node in path:
                issues.append(
                    {
                        "issue_type": "cycle_descendant",
                        "structure": node,
                        "boq_header": (row_by_name[node].get("boq_header") or "").strip(),
                        "parent_structure": valid_parent[node],
                        "detail": f"cycle descendant: {node} -> {valid_parent[node]}",
                    }
                )
                state[node] = 3
        else:
            for node in path:
                state[node] = 2

    return roots, children_by_parent, issues


def _log_boq_structure_tree_issues(issues):
    """Record a generic integrity failure notice in Error Log without disclosing tree identifiers."""
    issue_types = sorted({item["issue_type"] for item in issues if item.get("issue_type")})
    summary = (
        f"BOQ Structure tree integrity validation blocked rebuild "
        f"(issues={len(issues)}, types={', '.join(issue_types)}). "
        f"Run construction.services.boq_transactions.diagnose_boq_structure_tree as Administrator."
    )
    try:
        try:
            frappe.log_error(
                title="BOQ Structure Tree Integrity Failure",
                message=summary,
                defer_insert=True,
            )
        except TypeError:
            frappe.log_error(summary, "BOQ Structure Tree Integrity Failure")
    except Exception:
        pass


def rebuild_boq_structure_tree_locked():
    """Serialize and recompute BOQ Structure lft/rgt inside the active transaction."""
    lock_boq_structure_tree()
    rows = current_boq_sql(
        "SELECT name, boq_header, parent_structure, lft, rgt "
        "FROM `tabBOQ Structure` ORDER BY name ASC FOR UPDATE WAIT 5",
        (),
        as_dict=True,
    )
    if not rows:
        frappe.clear_document_cache("BOQ Structure")
        return

    roots, children_by_parent, issues = _validate_boq_structure_graph(rows)
    if issues:
        _log_boq_structure_tree_issues(issues)
        frappe.throw(_("Invalid {0}").format(_("BOQ Structure Tree")), frappe.ValidationError)

    bounds = {}
    visited = set()
    counter = 1

    def _traverse(start_name):
        nonlocal counter
        stack = [(start_name, False, 0)]
        while stack:
            node_name, exiting, node_lft = stack.pop()
            if not exiting:
                if node_name in visited:
                    continue
                visited.add(node_name)
                my_lft = counter
                counter += 1
                stack.append((node_name, True, my_lft))
                for child_name in reversed(children_by_parent.get(node_name, ())):
                    if child_name not in visited:
                        stack.append((child_name, False, 0))
            else:
                my_rgt = counter
                counter += 1
                bounds[node_name] = (node_lft, my_rgt)

    for root_name in roots:
        if root_name not in visited:
            _traverse(root_name)

    unvisited = [r for r in rows if r.name not in visited]
    if unvisited:
        unreachable_issues = [
            {
                "issue_type": "unreachable",
                "structure": r.name,
                "boq_header": (r.get("boq_header") or "").strip(),
                "parent_structure": (r.get("parent_structure") or "").strip(),
                "detail": f"unreachable node: {r.name}",
            }
            for r in unvisited
        ]
        _log_boq_structure_tree_issues(unreachable_issues)
        frappe.throw(_("Invalid {0}").format(_("BOQ Structure Tree")), frappe.ValidationError)

    for r in rows:
        new_lft, new_rgt = bounds[r.name]
        if r.lft != new_lft or r.rgt != new_rgt:
            current_boq_sql(
                "UPDATE `tabBOQ Structure` SET lft = %s, rgt = %s WHERE name = %s",
                (new_lft, new_rgt, r.name),
            )

    frappe.clear_document_cache("BOQ Structure")


def diagnose_boq_structure_tree():
    """Administrator-only read-only diagnostic reporting malformed BOQ Structure parent links."""
    if frappe.session.user != "Administrator":
        frappe.throw(_("Not authorized"), frappe.PermissionError)

    rows = frappe.db.sql(
        "SELECT name, boq_header, parent_structure, lft, rgt " "FROM `tabBOQ Structure` ORDER BY name ASC",
        (),
        as_dict=True,
    )
    if not rows:
        return {"healthy": True, "structures_checked": 0, "issue_count": 0, "issues": []}

    roots, children_by_parent, issues = _validate_boq_structure_graph(rows)
    if not issues:
        visited = set()
        for root_name in roots:
            stack = [root_name]
            while stack:
                node = stack.pop()
                if node in visited:
                    continue
                visited.add(node)
                stack.extend(children_by_parent.get(node, ()))
        for r in rows:
            if r.name not in visited:
                issues.append(
                    {
                        "issue_type": "unreachable",
                        "structure": r.name,
                        "boq_header": (r.get("boq_header") or "").strip(),
                        "parent_structure": (r.get("parent_structure") or "").strip(),
                        "detail": f"unreachable node: {r.name}",
                    }
                )

    return {
        "healthy": not issues,
        "structures_checked": len(rows),
        "issue_count": len(issues),
        "issues": issues,
    }


def lock_boq_item_header(boq_item):
    """Use the current item's actual header for lifecycle-bypassing service writes."""
    rows = current_boq_sql(
        "SELECT name, boq_header FROM `tabBOQ Item` WHERE name = %s FOR UPDATE NOWAIT",
        boq_item,
        as_dict=True,
    )
    if not rows:
        frappe.throw(_("BOQ Item {0} does not exist.").format(boq_item), frappe.DoesNotExistError)
    lock_boq_header(rows[0].boq_header)
    return rows[0].boq_header


def read_boq_totals(boq_header):
    """Read authoritative totals, including our own writes and current committed rows.

    The header guard excludes cooperating writers. The locking range read also
    protects the item set from phantoms until transaction end. Uses the unified
    banded valuation expression for ``total_revised_value`` when ``v2`` bands are present.
    """
    from construction.services.boq_valuation import item_revised_value_sql

    lock_boq_header(boq_header)
    invalid = current_boq_sql(
        "SELECT name FROM `tabBOQ Item` WHERE boq_header = %s AND factor <= 0 LIMIT 1 FOR UPDATE NOWAIT",
        boq_header,
    )
    if invalid:
        frappe.throw(
            _("Legacy BOQ factors must be reviewed and corrected to positive values before recalculation.")
        )

    has_bands = frappe.db.has_column("BOQ Item", "current_rate_bands_json")
    has_val = frappe.db.has_column("BOQ Item", "current_revised_value")
    revised_expr = (
        item_revised_value_sql(alias="")
        if (has_bands and has_val)
        else "COALESCE(current_revised_qty, quantity) * COALESCE(current_revised_unit_price, contract_unit_price) * COALESCE(factor, 1.0)"
    )

    has_budget_status = frappe.db.has_column("BOQ Item", "budget_status")
    revised_budget_expr = (
        "CASE WHEN COALESCE(budget_status, 'Budgeted') != 'Budget Pending' "
        "THEN COALESCE(current_revised_qty, quantity) * est_unit_cost * COALESCE(factor, 1.0) ELSE 0 END"
        if has_budget_status
        else "COALESCE(current_revised_qty, quantity) * est_unit_cost * COALESCE(factor, 1.0)"
    )

    return current_boq_sql(
        f"""
        SELECT
            COALESCE(SUM(CASE WHEN is_variation_item = 0 THEN line_total ELSE 0 END), 0),
            COALESCE(SUM(CASE WHEN is_variation_item = 0 THEN est_line_total ELSE 0 END), 0),
            COALESCE(SUM(CASE WHEN is_variation_item = 0
                THEN quantity * est_unit_cost * COALESCE(factor, 1.0) ELSE 0 END), 0),
            COALESCE(SUM({revised_expr}), 0),
            COALESCE(SUM({revised_budget_expr}), 0)
        FROM `tabBOQ Item`
        WHERE boq_header = %s
        FOR UPDATE NOWAIT
        """,
        boq_header,
    )[0]
