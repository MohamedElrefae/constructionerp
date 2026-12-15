"""BOQ children inherit native parent authorization, independently of UI scope.

Returning True only allows Frappe's own child role/User Permission checks to
continue. It never grants permissions. Selected scope keeps its existing list
filter behavior; this module adds the missing document-parent boundary.
"""

import frappe

BOQ_CHILD_DOCTYPES = (
    "BOQ Item",
    "BOQ Structure",
    "BOQ Item Stage",
    "BOQ Quantity Revision",
    "BOQ Cost Analysis",
    "Variation Order",
    "Stage Plan Revision",
    "Progress Measurement",
    "Contract Commercial Profile",
    "Contract Quantity Tolerance Policy",
    "Advance Recovery Policy",
    "Retention Policy",
    "IPC Calculation",
    "IPC Contract Certificate",
    "IPC Adjustment",
    "Project Location",
    "Location Plan Standard",
    "Location Unit Exception",
    "Location Measurement Policy",
)
WRITE_TYPES = {"write", "create", "delete", "submit", "cancel", "amend"}


def _headers(doc):
    headers = {doc.get("boq_header"), doc.get("lead_boq_header")}
    if doc.doctype == "IPC Contract Certificate":
        for row in doc.get("members") or ():
            if row.get("boq_header"):
                headers.add(row.get("boq_header"))
        if not doc.is_new() and doc.name:
            headers.update(
                frappe.get_all(
                    "IPC Contract Certificate Member",
                    filters={"parent": doc.name, "parenttype": "IPC Contract Certificate"},
                    pluck="boq_header",
                    ignore_permissions=True,
                )
            )
    if doc.doctype == "IPC Adjustment":
        for row in doc.get("affected_boq_items") or ():
            if row.get("boq_header"):
                headers.add(row.get("boq_header"))
        if doc.get("original_ipc_calculation"):
            orig_hdr = frappe.db.get_value("IPC Calculation", doc.original_ipc_calculation, "boq_header")
            if orig_hdr:
                headers.add(orig_hdr)
        if doc.get("original_contract_certificate"):
            orig_lead = frappe.db.get_value(
                "IPC Contract Certificate", doc.original_contract_certificate, "lead_boq_header"
            )
            if orig_lead:
                headers.add(orig_lead)
            headers.update(
                frappe.get_all(
                    "IPC Contract Certificate Member",
                    filters={
                        "parent": doc.original_contract_certificate,
                        "parenttype": "IPC Contract Certificate",
                    },
                    pluck="boq_header",
                    ignore_permissions=True,
                )
            )
        if doc.get("original_ipc_calculation"):
            orig_ipc_hdr = frappe.db.get_value("IPC Calculation", doc.original_ipc_calculation, "boq_header")
            if orig_ipc_hdr:
                headers.add(orig_ipc_hdr)
        if doc.get("replacement_ipc_calculation"):
            repl_ipc_hdr = frappe.db.get_value(
                "IPC Calculation", doc.replacement_ipc_calculation, "boq_header"
            )
            if repl_ipc_hdr:
                headers.add(repl_ipc_hdr)
        if doc.get("replacement_contract_certificate"):
            repl_lead = frappe.db.get_value(
                "IPC Contract Certificate", doc.replacement_contract_certificate, "lead_boq_header"
            )
            if repl_lead:
                headers.add(repl_lead)
            headers.update(
                frappe.get_all(
                    "IPC Contract Certificate Member",
                    filters={
                        "parent": doc.replacement_contract_certificate,
                        "parenttype": "IPC Contract Certificate",
                    },
                    pluck="boq_header",
                    ignore_permissions=True,
                )
            )
    if doc.doctype != "BOQ Item" and doc.get("boq_item"):
        headers.add(frappe.db.get_value("BOQ Item", doc.boq_item, "boq_header"))
    structure = doc.get("structure") or doc.get("boq_structure")
    if structure:
        headers.add(frappe.db.get_value("BOQ Structure", structure, "boq_header"))
    if doc.doctype == "BOQ Structure" and doc.get("parent_structure"):
        headers.add(frappe.db.get_value("BOQ Structure", doc.parent_structure, "boq_header"))
    return {header for header in headers if header}


def has_boq_parent_permission(doc, ptype, user=None, **kwargs):
    user = user or frappe.session.user
    if user == "Administrator":
        return True
    headers = _headers(doc)
    # A caller cannot move a forbidden existing child into an allowed parent
    # to make the first permission check pass.
    if not doc.is_new():
        # When a service already loaded the document with a current locking
        # read, keep the stored-row guard on that same current view so a stale
        # REPEATABLE READ snapshot cannot report a newly committed row missing.
        stored = frappe.get_doc(
            doc.doctype,
            doc.name,
            for_update=bool(getattr(getattr(doc, "flags", None), "for_update", False)),
        )
        headers.update(_headers(stored))
    if not headers:
        return doc.doctype == "BOQ Cost Analysis" and bool(doc.get("is_template"))
    parent_type = "write" if ptype in WRITE_TYPES else "read"
    if doc.doctype == "Variation Order" and ptype in ("write", "create"):
        # F06-D001 reconciliation (foundation program): the VO workflow
        # authorizes engineer approval to Site Engineer / Project Manager /
        # Construction Owner, and VO DocPerm grants those roles write — but
        # the parent gate demanded BOQ Header write, which Site Engineer does
        # not hold, so no ordinary-role chain could complete a VO. For
        # Variation Order writes/creates only, parent READ suffices here because VO
        # commercial integrity is enforced independently of this gate:
        # status-transition validity, segregation of duties, server-owned
        # audit identities, client-approved snapshot immutability and the
        # signed-PDF gate all run in the VO controller regardless of caller.
        # Header-write remains required for VO deletion and for the other five
        # child doctypes (except the stage measurement exception below),
        # whose edits directly mutate header aggregates. Moving a VO to a
        # header the caller cannot read is still refused, and scope
        # containment still applies through the doc_events hook.
        parent_type = "read"
    if doc.doctype == "BOQ Item Stage" and ptype in ("write", "create"):
        # F11-D003 reconciliation: Site Engineers record unapproved site
        # measurements while PM/Owner retain planning and certification
        # authority. Parent READ suffices for stage writes/creates; planning
        # fields and certification stay guarded in the stage controller
        # (measurement-only policy for callers without header write), and
        # certified records remain immutable for every role.
        parent_type = "read"
    if doc.doctype == "BOQ Cost Analysis" and ptype in ("write", "create"):
        # F18 reconciliation: the Cost Database Maintainer reprices eligible
        # Draft analyses without holding BOQ Header write. Parent READ
        # suffices here because pricing integrity is enforced independently:
        # Draft-only mutation, submit/cancel gates, manual/provenance rules
        # and the additive pricing rule all run in the analysis controller.
        # Deletion and submitted-history rewrites stay header-write guarded.
        parent_type = "read"
    if doc.doctype == "Progress Measurement" and ptype in ("write", "create"):
        # Phase 1B-1 reconciliation: Site Engineers submit field measurements
        # and project-authorized QS Engineers accept/reject them without
        # holding BOQ Header write. Parent READ suffices here because workflow
        # transitions, P1-Q1 QS authority, Segregation of Duties, evidence
        # checks, and terminal immutability run in the controller/service.
        # Deletion remains header-write guarded (and terminal sheets are undeletable).
        parent_type = "read"
    if doc.doctype in (
        "Location Plan Standard",
        "Location Unit Exception",
        "Location Measurement Policy",
    ) and ptype in (
        "write",
        "create",
    ):
        # FD-21 F2/F3: documented Commercial/Contracts approval authority plus
        # the FD-21 role matrix, F1 operating state and governed lifecycle are
        # enforced by the plan/policy services. Parent READ suffices here so a
        # Contracts Manager can record and approve without holding BOQ Header
        # write; deletion stays header-write guarded and approved history is
        # immutable.
        parent_type = "read"
    if doc.doctype in (
        "IPC Calculation",
        "IPC Contract Certificate",
        "IPC Adjustment",
        "Contract Commercial Profile",
        "Contract Quantity Tolerance Policy",
        "Advance Recovery Policy",
        "Retention Policy",
    ) and ptype in ("write", "create"):
        # Phase 2 Slice 2A-2C: QS Engineers, Project Managers, Contracts Managers, and
        # Accounts Managers prepare, configure, submit, and approve IPC records
        # without holding BOQ Header write. Parent READ suffices because workflow
        # transitions, SoD, and immutability run in the controller/service; delete stays
        # header-write guarded.
        parent_type = "read"
    if not _scope_allows(headers, user):
        return False
    if doc.doctype in (
        "IPC Calculation",
        "IPC Contract Certificate",
        "IPC Adjustment",
    ) and not _has_whole_ipc_wbs_visibility(doc, headers, user):
        return False
    return all(frappe.has_permission("BOQ Header", parent_type, doc=name, user=user) for name in headers)


def _header_has_unrestricted_wbs_visibility(boq_header, allowed_nodes):
    if allowed_nodes is None:
        return True
    item_nodes = frappe.get_all(
        "BOQ Item",
        filters={"boq_header": boq_header},
        pluck="planned_execution_node",
        ignore_permissions=True,
    )
    for node_id in item_nodes:
        if node_id and node_id not in allowed_nodes:
            return False
    stage_nodes = frappe.get_all(
        "BOQ Item Stage",
        filters={"boq_header": boq_header},
        pluck="execution_node",
        ignore_permissions=True,
    )
    for node_id in stage_nodes:
        if node_id and node_id not in allowed_nodes:
            return False
    return True


def _ipc_member_calculations(doc) -> set[str]:
    member_ipcs = set()
    if doc.doctype == "IPC Contract Certificate":
        member_ipcs.update(
            row.get("ipc_calculation") for row in (doc.get("members") or ()) if row.get("ipc_calculation")
        )
        if not doc.is_new() and doc.name:
            member_ipcs.update(
                frappe.get_all(
                    "IPC Contract Certificate Member",
                    filters={"parent": doc.name, "parenttype": "IPC Contract Certificate"},
                    pluck="ipc_calculation",
                    ignore_permissions=True,
                )
            )
    elif doc.doctype == "IPC Adjustment":
        if doc.get("original_contract_certificate"):
            member_ipcs.update(
                frappe.get_all(
                    "IPC Contract Certificate Member",
                    filters={
                        "parent": doc.original_contract_certificate,
                        "parenttype": "IPC Contract Certificate",
                    },
                    pluck="ipc_calculation",
                    ignore_permissions=True,
                )
            )
        if doc.get("original_ipc_calculation"):
            member_ipcs.add(doc.get("original_ipc_calculation"))
    elif doc.doctype == "IPC Calculation":
        if doc.get("name"):
            member_ipcs.add(doc.get("name"))
    return {m for m in member_ipcs if m}


def _ipc_child_rows(doc, fieldname: str, child_doctype: str, parent_doctype: str):
    rows = list(doc.get(fieldname) or ())
    if not rows and not doc.is_new() and doc.name:
        rows = frappe.get_all(
            child_doctype,
            filters={"parent": doc.name, "parenttype": parent_doctype},
            limit_page_length=0,
            ignore_permissions=True,
        )
    return rows


def _header_is_governed(header: str) -> bool:
    try:
        from construction.services import location_ipc_evidence as evidence
    except (ImportError, AssertionError):
        try:
            return any(
                frappe.db.table_exists(doctype)
                for doctype in (
                    "Location Measurement Policy",
                    "Location Plan Standard",
                    "Location Unit Exception",
                )
            )
        except Exception:
            return True
    try:
        return bool(evidence.governance_state(header).get("governed"))
    except Exception:
        # Metadata/governance read failures fail closed.
        return True


def _header_has_full_location_scope(header: str, user: str) -> bool:
    try:
        from construction.services.project_location_access import resolve_location_access
    except (ImportError, AssertionError):
        return False
    try:
        project = frappe.db.get_value("BOQ Header", header, "project")
    except Exception:
        return False
    if not project:
        return False
    try:
        decision = resolve_location_access(project, header, "read", user)
    except Exception:
        return False
    return bool(decision.get("allowed") and decision.get("full_header"))


def _ipc_doc_touches_location_snapshots(doc) -> bool:
    if doc.doctype == "IPC Calculation":
        rows = _ipc_child_rows(doc, "measurement_snapshots", "IPC Measurement Snapshot", "IPC Calculation")
        for row in rows:
            if str(
                (row.get("project_location") if hasattr(row, "get") else getattr(row, "project_location", ""))
                or ""
            ).strip():
                return True
        if not rows and not doc.is_new() and doc.name:
            rows = frappe.get_all(
                "IPC Measurement Snapshot",
                filters={
                    "parent": doc.name,
                    "parenttype": "IPC Calculation",
                    "project_location": ["!=", ""],
                },
                pluck="name",
                limit_page_length=1,
                ignore_permissions=True,
            )
            if rows:
                return True
        return False
    if doc.doctype == "IPC Contract Certificate":
        member_ipcs = _ipc_member_calculations(doc)
        if not member_ipcs:
            return False
        rows = frappe.get_all(
            "IPC Measurement Snapshot",
            filters={
                "parent": ["in", sorted(member_ipcs)],
                "parenttype": "IPC Calculation",
                "project_location": ["!=", ""],
            },
            pluck="name",
            limit_page_length=1,
            ignore_permissions=True,
        )
        return bool(rows)
    if doc.doctype == "IPC Adjustment":
        member_ipcs = _ipc_member_calculations(doc)
        if not member_ipcs:
            return False
        rows = frappe.get_all(
            "IPC Measurement Snapshot",
            filters={
                "parent": ["in", sorted(member_ipcs)],
                "parenttype": "IPC Calculation",
                "project_location": ["!=", ""],
            },
            pluck="name",
            limit_page_length=1,
            ignore_permissions=True,
        )
        return bool(rows)
    return False


def _has_whole_ipc_location_visibility(doc, headers, user) -> bool:
    """Full-villa scope is required for every header of a governed IPC document."""
    if user == "Administrator":
        return True
    if not (_ipc_doc_touches_location_snapshots(doc) or any(_header_is_governed(h) for h in headers)):
        # Preserve truly legacy aggregate IPC access.
        return True
    for header in headers:
        if not _header_has_full_location_scope(header, user):
            return False
    return True


def _has_whole_ipc_wbs_visibility(doc, headers, user):
    """Fail-closed whole-IPC visibility: deny entire IPC to partially WBS/villa-scoped users."""
    from construction.services.progress_measurement import _get_allowed_execution_nodes_for_user

    allowed_nodes = _get_allowed_execution_nodes_for_user(user)
    if allowed_nodes is not None:
        for header in headers:
            if not _header_has_unrestricted_wbs_visibility(header, allowed_nodes):
                return False
        if doc.doctype == "IPC Contract Certificate":
            member_ipcs = {
                row.get("ipc_calculation") for row in (doc.get("members") or ()) if row.get("ipc_calculation")
            }
            if not doc.is_new() and doc.name:
                member_ipcs.update(
                    frappe.get_all(
                        "IPC Contract Certificate Member",
                        filters={"parent": doc.name, "parenttype": "IPC Contract Certificate"},
                        pluck="ipc_calculation",
                        ignore_permissions=True,
                    )
                )
            member_ipcs = {m for m in member_ipcs if m}
            snapshot_nodes = (
                frappe.get_all(
                    "IPC Measurement Snapshot",
                    filters={"parent": ["in", sorted(member_ipcs)], "parenttype": "IPC Calculation"},
                    pluck="execution_breakdown_node_id",
                    ignore_permissions=True,
                )
                if member_ipcs
                else []
            )
        elif doc.doctype == "IPC Adjustment":
            snapshot_nodes = []
            if doc.get("original_contract_certificate"):
                member_ipcs = set(
                    frappe.get_all(
                        "IPC Contract Certificate Member",
                        filters={
                            "parent": doc.original_contract_certificate,
                            "parenttype": "IPC Contract Certificate",
                        },
                        pluck="ipc_calculation",
                        ignore_permissions=True,
                    )
                )
                member_ipcs = {m for m in member_ipcs if m}
                if member_ipcs:
                    snapshot_nodes = frappe.get_all(
                        "IPC Measurement Snapshot",
                        filters={"parent": ["in", sorted(member_ipcs)], "parenttype": "IPC Calculation"},
                        pluck="execution_breakdown_node_id",
                        ignore_permissions=True,
                    )
            elif doc.get("original_ipc_calculation"):
                snapshot_nodes = frappe.get_all(
                    "IPC Measurement Snapshot",
                    filters={"parent": doc.original_ipc_calculation, "parenttype": "IPC Calculation"},
                    pluck="execution_breakdown_node_id",
                    ignore_permissions=True,
                )
        else:
            snapshot_nodes = [
                row.get("execution_breakdown_node_id")
                for row in (doc.get("measurement_snapshots") or ())
                if row.get("execution_breakdown_node_id")
            ]
            if not snapshot_nodes and not doc.is_new() and doc.name:
                snapshot_nodes = frappe.get_all(
                    "IPC Measurement Snapshot",
                    filters={"parent": doc.name, "parenttype": "IPC Calculation"},
                    pluck="execution_breakdown_node_id",
                    ignore_permissions=True,
                )
        for node_id in snapshot_nodes:
            if node_id and node_id not in allowed_nodes:
                return False
    return _has_whole_ipc_location_visibility(doc, headers, user)


def _scope_allows(headers, user):
    """Selected-scope authorization boundary for direct document access (F11-D002).

    With ``enable_scope_context`` on, an ordinary user's active scope must
    cover every header touched by the operation — on direct reads as well as
    writes, matching the list/report/socket filtering already provided by
    ``permission_query_conditions``. Administrator and System Manager bypass,
    mirroring ``scope_query``. Users without an active scope company/project
    are denied scoped documents (missing scope is not a wildcard).
    """
    if user == "Administrator":
        return True
    try:
        if "System Manager" in frappe.get_roles(user):
            return True
    except Exception:
        return False
    try:
        enabled = bool(frappe.db.get_single_value("Construction Settings", "enable_scope_context"))
    except Exception:
        return False
    if not enabled:
        return True
    dims = _cached_scope_dims(user)
    if not dims:
        return False
    for header in headers:
        project = frappe.db.get_value("BOQ Header", header, "project")
        if not project:
            return False
        if dims.get("project") and project != dims["project"]:
            return False
        if dims.get("company"):
            company = frappe.db.get_value("Project", project, "company")
            if not company or company != dims["company"]:
                return False
    return True


def _cached_scope_dims(user):
    """Per-request cache of the user's scope dimensions (company/project only)."""
    try:
        cache = getattr(frappe.local, "_boq_perm_scope_dims", None)
        if cache is None:
            cache = frappe.local._boq_perm_scope_dims = {}
        if user not in cache:
            from construction.api.scope_context_api import get_user_scope_context

            scope = get_user_scope_context(user)
            cache[user] = (
                {"company": scope.company, "project": scope.project}
                if scope and (scope.company or scope.project)
                else None
            )
        return cache[user]
    except Exception:
        return None


def has_boq_header_permission(doc, ptype, user=None, **kwargs):
    """has_permission hook for BOQ Header itself: native checks continue, then the scope boundary.

    Returning True only lets Frappe's own role/User Permission checks continue;
    the scope comparison below is the additional boundary. Administrator and
    System Manager bypass, mirroring ``scope_query``.
    """
    user = user or frappe.session.user
    if user == "Administrator":
        return True
    try:
        if "System Manager" in frappe.get_roles(user):
            return True
    except Exception:
        return False
    project = doc.get("project") if doc else None
    if not project and doc is not None and getattr(doc, "name", None):
        project = frappe.db.get_value("BOQ Header", doc.name, "project")
    if not _scope_allows_header(project, user):
        return False
    return True


def _scope_allows_header(project, user):
    return scope_allows_project(project, user)


def scope_allows_project(project, user=None):
    """Shared selected-scope boundary for a project (used by FD-21 locations)."""
    user = user or frappe.session.user
    if user == "Administrator":
        return True
    try:
        if "System Manager" in frappe.get_roles(user):
            return True
    except Exception:
        return False
    if not project:
        return False
    try:
        enabled = bool(frappe.db.get_single_value("Construction Settings", "enable_scope_context"))
    except Exception:
        return False
    if not enabled:
        return True
    dims = _cached_scope_dims(user)
    if not dims:
        return False
    if dims.get("project") and project != dims["project"]:
        return False
    if dims.get("company"):
        company = frappe.db.get_value("Project", project, "company")
        if not company or company != dims["company"]:
            return False
    return True


def _ipc_adjustment_header_predicate(parent_col: str, allowed_headers_sql: str) -> str:
    return (
        f"({parent_col} IN ({allowed_headers_sql}) "
        "AND NOT EXISTS ("
        "SELECT 1 FROM `tabIPC Adjustment Item` ai "
        "WHERE ai.parent = `tabIPC Adjustment`.`name` "
        "AND ai.parenttype = 'IPC Adjustment' "
        f"AND COALESCE(ai.boq_header, '') != '' AND ai.boq_header NOT IN ({allowed_headers_sql})"
        ") "
        "AND (COALESCE(`tabIPC Adjustment`.`original_contract_certificate`, '') = '' OR ("
        "SELECT c.lead_boq_header FROM `tabIPC Contract Certificate` c "
        "WHERE c.name = `tabIPC Adjustment`.`original_contract_certificate` "
        f"AND c.lead_boq_header IN ({allowed_headers_sql})"
        ") IS NOT NULL) "
        "AND (COALESCE(`tabIPC Adjustment`.`original_contract_certificate`, '') = '' OR NOT EXISTS ("
        "SELECT 1 FROM `tabIPC Contract Certificate Member` m "
        "WHERE m.parent = `tabIPC Adjustment`.`original_contract_certificate` "
        "AND m.parenttype = 'IPC Contract Certificate' "
        f"AND m.boq_header NOT IN ({allowed_headers_sql})"
        ")) "
        "AND (COALESCE(`tabIPC Adjustment`.`original_ipc_calculation`, '') = '' OR EXISTS ("
        "SELECT 1 FROM `tabIPC Calculation` c "
        "WHERE c.name = `tabIPC Adjustment`.`original_ipc_calculation` "
        f"AND c.boq_header IN ({allowed_headers_sql})"
        ")) "
        "AND (COALESCE(`tabIPC Adjustment`.`replacement_ipc_calculation`, '') = '' OR EXISTS ("
        "SELECT 1 FROM `tabIPC Calculation` c "
        "WHERE c.name = `tabIPC Adjustment`.`replacement_ipc_calculation` "
        f"AND c.boq_header IN ({allowed_headers_sql})"
        ")) "
        "AND (COALESCE(`tabIPC Adjustment`.`replacement_contract_certificate`, '') = '' OR ("
        "EXISTS ("
        "SELECT 1 FROM `tabIPC Contract Certificate` c "
        "WHERE c.name = `tabIPC Adjustment`.`replacement_contract_certificate` "
        f"AND c.lead_boq_header IN ({allowed_headers_sql})"
        ") AND NOT EXISTS ("
        "SELECT 1 FROM `tabIPC Contract Certificate Member` m "
        "WHERE m.parent = `tabIPC Adjustment`.`replacement_contract_certificate` "
        "AND m.parenttype = 'IPC Contract Certificate' "
        f"AND m.boq_header NOT IN ({allowed_headers_sql})"
        "))))"
    )


def _full_ipc_headers_for_user(user: str) -> list[str]:
    """Visible headers with complete WBS and governed-villa IPC scope."""
    from construction.services.progress_measurement import _get_allowed_execution_nodes_for_user

    visible_headers = frappe.get_list("BOQ Header", pluck="name", user=user)
    allowed_nodes = _get_allowed_execution_nodes_for_user(user)
    full_headers = []
    for header in visible_headers or ():
        if allowed_nodes is not None and not _header_has_unrestricted_wbs_visibility(header, allowed_nodes):
            continue
        if _header_is_governed(header) and not _header_has_full_location_scope(header, user):
            continue
        full_headers.append(header)
    return full_headers


def boq_parent_query_conditions(user, doctype=None):
    """Use native parent query permissions without materializing all headers."""
    if user == "Administrator" or doctype not in BOQ_CHILD_DOCTYPES:
        return ""
    from frappe.model.db_query import DatabaseQuery

    try:
        match = DatabaseQuery("BOQ Header", user=user).build_match_conditions()
    except frappe.PermissionError:
        return "1=0"
    if doctype == "IPC Contract Certificate":
        lead = "`tabIPC Contract Certificate`.`lead_boq_header`"
        header_subquery = "SELECT `tabBOQ Header`.`name` FROM `tabBOQ Header`"
        if match:
            header_subquery += " WHERE " + match
        condition = (
            f"({lead} IN ({header_subquery}) "
            "AND NOT EXISTS ("
            "SELECT 1 FROM `tabIPC Contract Certificate Member` m "
            "WHERE m.parent = `tabIPC Contract Certificate`.`name` "
            "AND m.parenttype = 'IPC Contract Certificate' "
            f"AND m.boq_header NOT IN ({header_subquery})"
            "))"
        )
        if user != "Administrator":
            full_headers = _full_ipc_headers_for_user(user)
            if not full_headers:
                return "1=0"
            escaped_headers = ", ".join(frappe.db.escape(h) for h in full_headers)
            condition = (
                f"({condition}) AND {lead} IN ({escaped_headers}) "
                "AND NOT EXISTS ("
                "SELECT 1 FROM `tabIPC Contract Certificate Member` m "
                "WHERE m.parent = `tabIPC Contract Certificate`.`name` "
                "AND m.parenttype = 'IPC Contract Certificate' "
                f"AND m.boq_header NOT IN ({escaped_headers})"
                ")"
            )
        return condition
    if doctype == "IPC Adjustment":
        parent = "`tabIPC Adjustment`.`boq_header`"
        header_subquery = "SELECT `tabBOQ Header`.`name` FROM `tabBOQ Header`"
        if match:
            header_subquery += " WHERE " + match
        condition = _ipc_adjustment_header_predicate(parent, header_subquery)
        if user != "Administrator":
            full_headers = _full_ipc_headers_for_user(user)
            if not full_headers:
                return "1=0"
            escaped_headers = ", ".join(frappe.db.escape(h) for h in full_headers)
            condition = f"({condition}) AND {_ipc_adjustment_header_predicate(parent, escaped_headers)}"
        return condition
    # The table identifier comes exclusively from the fixed DocType allowlist;
    # match is the framework's escaped role/User Permission/shared predicate.
    parent = f"`tab{doctype}`.`boq_header`"
    condition = f"{parent} IN (SELECT `tabBOQ Header`.`name` FROM `tabBOQ Header`"
    if match:
        condition += " WHERE " + match
    condition += ")"
    if doctype == "BOQ Cost Analysis":
        condition = f"(({condition}) OR ({parent} IS NULL OR {parent} = '') AND `tabBOQ Cost Analysis`.`is_template` = 1)"
    if doctype == "IPC Calculation" and user != "Administrator":
        full_headers = _full_ipc_headers_for_user(user)
        if not full_headers:
            return "1=0"
        escaped_headers = ", ".join(frappe.db.escape(h) for h in full_headers)
        condition = f"({condition}) AND {parent} IN ({escaped_headers})"
    return condition


def scope_company_allows(company, user=None):
    """Selected-company boundary for company-wide services without a BOQ parent."""
    user = user or frappe.session.user
    if user == "Administrator":
        return True
    try:
        if "System Manager" in frappe.get_roles(user):
            return True
        if not frappe.db.get_single_value("Construction Settings", "enable_scope_context"):
            return True
        active_company = _cached_scope_dims(user).get("company")
        return bool(active_company and active_company == company)
    except Exception:
        return False
