import frappe

SKIP_DOCTYPES = {
    "User",
    "Role",
    "DocType",
    "DocField",
    "DocPerm",
    "File",
    "Version",
    "Email Queue",
    "Activity Log",
    "Error Log",
    "Scheduled Job Log",
    "Server Script",
    "Custom Field",
    "Property Setter",
    "Workflow",
    "Workflow State",
    "Workflow Action",
    "DocShare",
    "Comment",
    "Communication",
    "ToDo",
    "Prepared Report",
    "Document Naming Rule",
    # WP03 mandate store/history/policy: System Manager governed; the
    # evaluator reads them with ignore_permissions.
    "Correlated Mandate",
    "Mandate Audit Event",
    "Correlated Mandate Policy",
}

# WP03: dimension -> document column, and the DocType whose own ``name``
# carries that dimension (Project/Company/Department/Cost Center/BOQ Header).
_MANDATE_DIM_COLUMNS = {
    "company": "company",
    "project": "project",
    "department": "department",
    "cost_center": "cost_center",
    "boq_header": "boq_header",
    "package": "package",
    "zone": "zone",
    "execution_node": "execution_node",
}
_MANDATE_NAME_DIMENSIONS = {
    "Company": "company",
    "Project": "project",
    "Department": "department",
    "Cost Center": "cost_center",
    "BOQ Header": "boq_header",
}

_MANDATE_EVALUATOR_FALLBACK = {"loaded": False, "module": None}


def _load_mandate_evaluator():
    """Evaluator module, or None when unavailable (fail closed upstream).

    Falls back to loading by file path when the package import fails
    (e.g. stubbed-package environments); still None when the file
    itself is unavailable.
    """
    try:
        from construction.services import mandate_evaluator

        return mandate_evaluator
    except Exception:
        pass
    if _MANDATE_EVALUATOR_FALLBACK["loaded"]:
        return _MANDATE_EVALUATOR_FALLBACK["module"]
    module = None
    try:
        import importlib.util
        from pathlib import Path

        _path = Path(__file__).resolve().parents[1] / "services" / "mandate_evaluator.py"
        _spec = importlib.util.spec_from_file_location("mandate_evaluator_fallback", _path)
        if _spec is not None and _spec.loader is not None:
            module = importlib.util.module_from_spec(_spec)
            _spec.loader.exec_module(module)
    except Exception:
        module = None
    _MANDATE_EVALUATOR_FALLBACK.update({"loaded": True, "module": module})
    return module


def _has_column(doctype, fieldname):
    cache = getattr(frappe.local, "_construction_scope_column_cache", None)
    if cache is None:
        cache = frappe.local._construction_scope_column_cache = {}
    key = (doctype, fieldname)
    if key not in cache:
        cache[key] = frappe.db.has_column(doctype, fieldname)
    return cache[key]


def _get_dynamic_exclusions():
    cached = getattr(frappe.local, "_construction_scope_exclusions_cache", None)
    if cached is not None:
        return cached
    try:
        meta = frappe.get_meta("Construction Settings")
        if not meta.has_field("scope_filter_exclusions"):
            exclusions = set()
        else:
            custom = frappe.db.get_single_value("Construction Settings", "scope_filter_exclusions") or ""
            exclusions = (
                {x.strip() for x in custom.replace("\n", ",").split(",") if x.strip()} if custom else set()
            )
    except Exception:
        # Fail closed: an unreadable exclusion list must never WIDEN visibility.
        exclusions = set()
    frappe.local._construction_scope_exclusions_cache = exclusions
    return exclusions


def _canonical_scope_dimensions(user):
    """Return the user's scope dimensions from the CANONICAL User Scope
    Context record (not possibly-stale session defaults).

    Results are cached per-request only (frappe.local), so a scope change
    is honoured on the next request without stale cross-request reads.

    Returns:
        dict: dimension -> value (may be empty when the user has no scope).
        None: when the canonical record could not be loaded (caller must
              FAIL CLOSED).
    """
    cache = getattr(frappe.local, "_construction_canonical_scope_dims", None)
    if cache is None:
        cache = frappe.local._construction_canonical_scope_dims = {}
    if user not in cache:
        try:
            from construction.api.scope_context_api import get_user_scope_context

            scope_doc = get_user_scope_context(user)
            cache[user] = (
                True,
                {
                    "company": getattr(scope_doc, "company", None) if scope_doc else None,
                    "cost_center": getattr(scope_doc, "cost_center", None) if scope_doc else None,
                    "project": getattr(scope_doc, "project", None) if scope_doc else None,
                    "department": getattr(scope_doc, "department", None) if scope_doc else None,
                },
            )
        except Exception as e:
            frappe.logger("scope_query").error(f"Failed to load canonical scope context for '{user}': {e}")
            cache[user] = (False, {})
    ok, dims = cache[user]
    return dims if ok else None


# Transactional BOQ-scoped DocTypes: a required BD-15 dimension that can
# be proven neither on the row nor via a trusted parent (BOQ Header /
# Project) excludes the mandate group (fail closed) instead of being
# silently skipped. Pure master DocTypes (Company/Department/Cost
# Center) keep column/name filtering only; no transactional content is
# exposed through them and record-level checks remain strict.
_PROTECTED_DOCTYPES = {
    "Progress Measurement",
    "BOQ Header",
    "BOQ Item",
    "BOQ Structure",
    "BOQ Item Stage",
    "BOQ Quantity Revision",
    "BOQ Cost Analysis",
    "Variation Order",
    "Stage Plan Revision",
    "IPC Calculation",
    "IPC Contract Certificate",
    "IPC Adjustment",
    "Contract Commercial Profile",
    "Contract Quantity Tolerance Policy",
    "Advance Recovery Policy",
    "Retention Policy",
    "Project",
    "Project Location",
    "Location Plan Standard",
    "Location Plan Standard Unit",
    "Location Unit Exception",
    "Location Unit Exception Line",
    "Location Measurement Policy",
}


def _is_protected_doctype(doctype):
    if not doctype or doctype in SKIP_DOCTYPES:
        return False
    try:
        if doctype in _get_dynamic_exclusions():
            return False
    except Exception:
        return True
    if doctype in _PROTECTED_DOCTYPES or doctype in _MANDATE_NAME_DIMENSIONS:
        return True
    try:
        return any(
            _has_column(doctype, col)
            for col in ("company", "project", "department", "cost_center", "boq_header", "package")
        )
    except Exception:
        return True


def _mandate_query_conditions(user, doctype):
    """Correlated row filter from active mandates (flag-independent).

    Each mandate contributes one AND-group; groups are ORed, so a row is
    visible only when ONE mandate covers it (no combining across
    mandates). BD-15 required dimensions must be SQL-provable on the
    row or via a trusted parent (company via Project, package via the
    BOQ Header parent, BOQ/project via each other) on transactional
    DocTypes; an unprovable required dimension excludes that mandate's
    group. Returns "" for unscoped DocTypes with no mandate columns.
    """
    ev = _load_mandate_evaluator()
    if ev is None:
        return "1=0"

    if not doctype:
        return ""
    scoped_columns = ("company", "project", "department", "cost_center", "boq_header")
    has_any_scope_col = any(_has_column(doctype, col) for col in (*scoped_columns, "package"))
    is_name_carrier = doctype in _MANDATE_NAME_DIMENSIONS
    if not has_any_scope_col and not is_name_carrier:
        return ""
    mandates = ev.load_mandates(user)
    if mandates is None:
        return "1=0"
    active = ev.active_mandates(user)
    transactional = bool(
        doctype in _PROTECTED_DOCTYPES
        or _has_column(doctype, "project")
        or _has_column(doctype, "boq_header")
    )
    groups = []
    for mandate in active:
        # WP05: restricted server projections are the delivery channel for
        # templates that do not grant native operational detail.  Such
        # projection-only mandates never widen the native list/source route.
        _grants = ev.TEMPLATE_ACTION_GRANTS.get(mandate.get("template_id") or "", {})
        if "view_operational_detail" not in (_grants.get("allow") or []):
            continue
        clauses = []
        group_ok = True
        for dim in ev.DIMENSIONS:
            mode = ev.mandate_dim_mode(mandate, dim)
            if mode == "inapplicable":
                continue
            if dim == "warehouse_purpose":
                w_value = ev.mandate_dim_value(mandate, dim)
                warehouses = w_value.get("warehouses") or []
                if not warehouses:
                    if mode == "required":
                        group_ok = False
                        break
                    continue
                if _has_column(doctype, "warehouse"):
                    escaped = ", ".join(frappe.db.escape(w) for w in warehouses)
                    clauses.append(f"`tab{doctype}`.`warehouse` IN ({escaped})")
                elif transactional and mode == "required":
                    group_ok = False
                    break
                continue
            value = mandate.get(dim)
            if value in (None, "", []):
                if mode == "required":
                    group_ok = False
                    break
                continue
            if is_name_carrier and _MANDATE_NAME_DIMENSIONS.get(doctype) == dim:
                clauses.append(f"`tab{doctype}`.`name` = {frappe.db.escape(value)}")
                continue
            if dim in ("account_scope", "supplier_scope") and _has_column(doctype, dim):
                values = value if isinstance(value, list) else [value]
                for alias_value in values:
                    if alias_value in (None, ""):
                        continue
                    clauses.append(
                        f"JSON_CONTAINS(`tab{doctype}`.`{dim}`, JSON_QUOTE("
                        f"{frappe.db.escape(str(alias_value))}))"
                    )
                continue
            column = _MANDATE_DIM_COLUMNS.get(dim)
            if column and _has_column(doctype, column):
                clauses.append(f"`tab{doctype}`.`{column}` = {frappe.db.escape(value)}")
                continue
            if dim == "package" and _has_column(doctype, "package"):
                clauses.append(f"`tab{doctype}`.`package` = {frappe.db.escape(value)}")
                continue
            # Trusted-parent proofs for dimensions the row cannot carry.
            if dim == "company" and _has_column(doctype, "project"):
                clauses.append(
                    f"`tab{doctype}`.`project` IN (SELECT `name` FROM `tabProject` "
                    f"WHERE `company` = {frappe.db.escape(value)})"
                )
                continue
            if dim == "project" and _has_column(doctype, "boq_header"):
                clauses.append(
                    f"`tab{doctype}`.`boq_header` IN (SELECT `name` FROM `tabBOQ Header` "
                    f"WHERE `project` = {frappe.db.escape(value)})"
                )
                continue
            if (
                dim == "package"
                and _has_column(doctype, "boq_header")
                and _has_column("BOQ Header", "package")
            ):
                clauses.append(
                    f"`tab{doctype}`.`boq_header` IN (SELECT `name` FROM `tabBOQ Header` "
                    f"WHERE `package` = {frappe.db.escape(value)})"
                )
                continue
            if doctype == "Project" and dim == "boq_header":
                clauses.append(
                    "EXISTS (SELECT 1 FROM `tabBOQ Header` bh WHERE bh.`project` = "
                    f"`tabProject`.`name` AND bh.`name` = {frappe.db.escape(value)})"
                )
                continue
            if doctype == "Project" and dim == "package" and _has_column("BOQ Header", "package"):
                clauses.append(
                    "EXISTS (SELECT 1 FROM `tabBOQ Header` bh WHERE bh.`project` = "
                    f"`tabProject`.`name` AND bh.`package` = {frappe.db.escape(value)})"
                )
                continue
            if (
                dim == "cost_center"
                and _has_column(doctype, "project")
                and _has_column("Project", "cost_center")
            ):
                clauses.append(
                    f"`tab{doctype}`.`project` IN (SELECT `name` FROM `tabProject` "
                    f"WHERE `cost_center` = {frappe.db.escape(value)})"
                )
                continue
            # Permanent trusted BOQ Header parent dimension columns
            # (provisioned by construction.setup.phase1_dimensions).
            if (
                dim in ("package", "zone", "execution_node", "department", "cost_center")
                and _has_column(doctype, "boq_header")
                and _has_column("BOQ Header", dim)
            ):
                clauses.append(
                    f"`tab{doctype}`.`boq_header` IN (SELECT `name` FROM `tabBOQ Header` "
                    f"WHERE `{dim}` = {frappe.db.escape(value)})"
                )
                continue
            if (
                dim == "project"
                and _has_column(doctype, "boq_header")
                and _has_column("BOQ Header", "project")
            ):
                clauses.append(
                    f"`tab{doctype}`.`boq_header` IN (SELECT `name` FROM `tabBOQ Header` "
                    f"WHERE `project` = {frappe.db.escape(value)})"
                )
                continue
            if transactional and mode == "required":
                group_ok = False
                break
        if group_ok and clauses:
            groups.append(" AND ".join(clauses))
    if not groups:
        return "1=0"
    return "(" + ") OR (".join(groups) + ")"


def add_scope_conditions(user, doctype=None):
    """
    Inject scope filters into ALL database queries via
    the permission_query_conditions hook with wildcard '*'.

    Called by Frappe for every DatabaseQuery and Engine query.
    Returns a SQL WHERE clause fragment (or '' to skip).

    Applies: list views, reports, charts, dashboards,
             recent documents, assigned-to widgets.

    Fail-closed policy:
      - Guests and restricted users with no canonical scope get ``1=0``
        on any DocType carrying scope columns.
      - Configuration or canonical-context load failures deny access.
    """
    # 1. Administrator always bypasses. Guest deliberately does NOT:
    #    guests fall through to the restricted path and receive 1=0
    #    on scoped DocTypes (fail closed).
    if user == "Administrator" or "System Manager" in frappe.get_roles(user):
        return ""

    # WP03 BD-15: no mandate template grants export. Frappe's
    # export_query checks exportability from role DocPerms only
    # (can_export bypasses has_permission hooks), so deny mandate
    # users' synchronous export attempts here, at the query-condition
    # hook that always runs. Background export jobs re-enter without
    # this cmd marker and remain a documented residual.
    try:
        _cmd = frappe.local.form_dict.get("cmd") if hasattr(frappe.local, "form_dict") else None
    except Exception:
        _cmd = None
    if _cmd == "frappe.desk.reportview.export_query" and _is_protected_doctype(doctype):
        _ev_exp = _load_mandate_evaluator()
        try:
            _probe = _ev_exp.mandate_user_probe(user) if _ev_exp is not None else None
        except Exception:
            _probe = None
        if _probe is not False:
            if _ev_exp is not None:
                try:
                    _ev_exp.record_event(
                        actor_user=user,
                        event_type="ExportAttempt",
                        result="Deny",
                        reason_code="template_does_not_grant_export",
                        action="export_data",
                        target_user=user,
                        target_doctype=doctype,
                        commit=True,
                    )
                except Exception:
                    pass
            frappe.throw(
                frappe._("This record or action is unavailable."),
                frappe.PermissionError,
            )

    # WP03: mandate users are filtered by their active mandates on every
    # request, regardless of the enable_scope_context UI flag. If the
    # evaluator is unavailable (import/probe failure), protected DocTypes
    # deny (1=0) regardless of the UI flag — never fall through to the
    # legacy flag-off path, which would widen visibility to every row.
    # Unprotected (system/unscoped) DocTypes keep the legacy path.
    _probe = None
    _ev_probe = _load_mandate_evaluator()
    try:
        _probe = _ev_probe.mandate_user_probe(user) if _ev_probe is not None else None
    except Exception as e:
        frappe.logger("scope_query").error(f"Mandate scope probe failed for '{user}': {e}")
        _probe = None
    if _probe is None:
        if _is_protected_doctype(doctype):
            return "1=0"
    elif _probe:
        return _mandate_query_conditions(user, doctype)

    try:
        enabled = bool(frappe.db.get_single_value("Construction Settings", "enable_scope_context") or False)
    except Exception as e:
        frappe.logger("scope_query").error(f"Failed to read scope context settings: {e}")
        enabled = True  # FAIL CLOSED on configuration-read errors

    if not enabled:
        return ""

    # 2. Skip system doctypes that never carry scope dimensions
    if doctype in SKIP_DOCTYPES or doctype in _get_dynamic_exclusions():
        return ""

    has_any_scope_col = any(
        _has_column(doctype, col) for col in ("company", "cost_center", "project", "department")
    )

    # 3. Read scope from the CANONICAL User Scope Context record.
    dimensions = _canonical_scope_dimensions(user)

    if dimensions is None:
        # Canonical context could not be loaded → fail closed.
        return "1=0" if has_any_scope_col else ""

    company = dimensions.get("company")
    cost_center = dimensions.get("cost_center")
    project = dimensions.get("project")
    department = dimensions.get("department")

    if not any([company, cost_center, project, department]):
        # No active scope at all → deny rows on scoped DocTypes.
        return "1=0" if has_any_scope_col else ""
    if not has_any_scope_col:
        return ""

    # 4. Build conditions with column-existence guards
    clauses = []

    if company and _has_column(doctype, "company"):
        clauses.append(f"`tab{doctype}`.`company` = {frappe.db.escape(company)}")
    elif company and doctype == "BOQ Header":
        clauses.append(
            "`tabBOQ Header`.`project` IN (SELECT `name` FROM `tabProject` WHERE `company` = "
            + frappe.db.escape(company)
            + ")"
        )

    if cost_center and _has_column(doctype, "cost_center"):
        # NestedSet expansion: include the selected node AND all descendants
        bounds = frappe.db.get_value("Cost Center", cost_center, ["lft", "rgt"], as_dict=True)
        if bounds and bounds.lft is not None and bounds.rgt is not None:
            clauses.append(
                f"`tab{doctype}`.`cost_center` IN ("
                f"  SELECT `name` FROM `tabCost Center`"
                f"  WHERE `lft` >= {int(bounds.lft)} AND `rgt` <= {int(bounds.rgt)}"
                f")"
            )
        else:
            # Node missing/tree corrupt → degrade to exact match (never widen).
            clauses.append(f"`tab{doctype}`.`cost_center` = {frappe.db.escape(cost_center)}")

    if project and _has_column(doctype, "project"):
        clauses.append(f"`tab{doctype}`.`project` = {frappe.db.escape(project)}")

    if department and _has_column(doctype, "department"):
        clauses.append(f"`tab{doctype}`.`department` = {frappe.db.escape(department)}")

    return " AND ".join(clauses)
