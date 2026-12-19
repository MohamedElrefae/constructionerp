"""WP05 runtime guards layered over Frappe/ERPNext without core edits.

Installed from ``construction.__init__`` (the same reviewed startup pattern
used by the report-scope guard).  ``construction/hooks.py`` stays byte-for-
byte at the WP01 pin.

Guards:
  * native document serialization masks BOQ totals/rates, measurement
    reference rates and projection-only finance source records for mandate
    users (Document.as_dict / native list field selection);
  * all print, PDF, report, export, prepared-report and background-output
    routes are denied generically for mandate users (no template grant);
  * direct /private/files downloads re-check the live mandate/file
    classification on every request and carry no-store;
  * installation requires a checked list of mandatory protections; a missing
    target fails startup instead of silently marking the guard set installed;
  * failures to probe the evaluator deny protected output rather than widen.
"""

from __future__ import annotations

import functools
import types

import frappe
from frappe import _

from construction.services import wp05_policy as policy


class WP05GuardInstallationError(RuntimeError):
    """Mandatory WP05 protection could not be installed or verified."""


_GUARDS = {
    "installed": False,
    "wrappers": [],
    "targets": {},
    "missing": [],
    "error": None,
}
_EV_FALLBACK = {"loaded": False, "module": None}

MANDATORY_WRAPPERS = (
    "frappe.model.document.Document._handle_permission_failure",
    "frappe.model.document.Document.as_dict",
    "frappe.client.get_list",
    "frappe.client.get_value",
    "frappe.database.query.Engine.get_query",
    "frappe.desk.reportview.export_query",
    "frappe.desk.reportview._export_query",
    "frappe.desk.reportview.run_report_view_export_job",
    "frappe.desk.query_report.run",
    "frappe.desk.query_report._run",
    "frappe.desk.query_report.get_report_doc",
    "frappe.desk.query_report.generate_report_result",
    "frappe.desk.query_report.get_report_result",
    "frappe.desk.query_report.export_query",
    "frappe.desk.query_report._export_query",
    "frappe.desk.query_report.run_export_query_job",
    "frappe.desk.query_report.get_prepared_report_result",
    "frappe.desk.query_report.get_print_format_data",
    "frappe.core.doctype.prepared_report.prepared_report.make_prepared_report",
    "frappe.core.doctype.prepared_report.prepared_report.download_attachment",
    "frappe.core.doctype.prepared_report.prepared_report.enqueue_json_to_csv_conversion",
    "frappe.core.doctype.prepared_report.prepared_report._enqueue_json_to_csv_conversion",
    "frappe.core.doctype.prepared_report.prepared_report.generate_report",
    "frappe.core.doctype.prepared_report.prepared_report.convert_json_to_csv",
    "frappe.www.printview.get_context",
    "frappe.www.printview.get_html_and_style",
    "frappe.www.printview.get_rendered_template",
    "frappe.www.printview.get_rendered_raw_commands",
    "frappe.www.printview.validate_print_permission",
    "frappe.www.printview.run_before_print",
    "frappe.utils.print_format.download_pdf",
    "frappe.utils.print_format.download_multi_pdf",
    "frappe.utils.print_format.download_multi_pdf_async",
    "frappe.utils.print_format._download_multi_pdf",
    "frappe.utils.print_format.report_to_pdf",
    "frappe.utils.print_format.print_by_server",
    "frappe.utils.print_format_generator.download_pdf",
    "frappe.utils.print_format_generator.get_html",
    "frappe.utils.weasyprint.download_pdf",
    "frappe.utils.weasyprint.get_html",
    "frappe.utils.weasyprint_legacy.download_pdf",
    "frappe.utils.pdf.get_pdf",
    "frappe.utils.response.download_private_file",
)

# Version-conditional Frappe v16 print helpers: absent in Frappe 16.51.1
# (af440917) and added in later v16 releases (314dec45). When present on the
# running Frappe version they are wrapped and verified fail-closed; when
# absent there is no endpoint to bypass.
OPTIONAL_VERSION_WRAPPERS = (
    "frappe.utils.print_format.download_report_pdf",
    "frappe.utils.print_format.render_report_jinja",
)


def _evaluator():
    try:
        from construction.services import mandate_evaluator as ev

        return ev
    except Exception:
        pass
    if _EV_FALLBACK["loaded"]:
        return _EV_FALLBACK["module"]
    module = None
    try:
        import importlib.util
        from pathlib import Path

        path = Path(__file__).resolve().parent / "mandate_evaluator.py"
        spec = importlib.util.spec_from_file_location("mandate_evaluator_guard_fallback", path)
        if spec is not None and spec.loader is not None:
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
    except Exception:
        module = None
    _EV_FALLBACK.update({"loaded": True, "module": module})
    return module


def _runtime_available():
    try:
        return bool(
            frappe
            and getattr(frappe, "local", None)
            and getattr(frappe.local, "site", None)
            and getattr(frappe, "db", None)
        )
    except Exception:
        return False


def _probe(user=None):
    """Return True (mandate user), False (not), or None (evaluator unavailable)."""
    try:
        user = user or frappe.session.user
    except Exception:
        return False
    if not user or user in ("Guest",):
        return False
    if not _runtime_available():
        return False
    try:
        if user == "Administrator" or "System Manager" in frappe.get_roles(user):
            return False
    except Exception:
        return None
    ev = _evaluator()
    if ev is None:
        return None
    try:
        return ev.mandate_user_probe(user)
    except Exception:
        return None


def _restricted(user=None):
    return _probe(user) in (True, None) and _runtime_available()


def _audit(user, event_type, reason_code, action=None, target_doctype=None, target_name=None):
    ev = _evaluator()
    if ev is None:
        return
    try:
        ev.record_event(
            actor_user=user,
            event_type=event_type,
            result="Deny",
            reason_code=reason_code,
            action=action,
            target_user=user,
            target_doctype=target_doctype,
            target_name=target_name,
            commit=True,
        )
    except Exception:
        pass


def _deny_output(
    user=None,
    event_type="ExportAttempt",
    reason_code="output_channel_denied",
    target_doctype=None,
    target_name=None,
    action="export_data",
):
    if _restricted(user):
        _audit(
            user or getattr(frappe.session, "user", None),
            event_type,
            reason_code,
            action,
            target_doctype,
            target_name,
        )
        frappe.throw(_(policy.GENERIC_DENIAL_EN), frappe.PermissionError)


def _guard_key(module, attr):
    if isinstance(module, types.ModuleType):
        base = getattr(module, "__name__", str(module))
    else:
        mod = getattr(module, "__module__", None) or ""
        name = getattr(module, "__name__", "")
        base = f"{mod}.{name}" if mod and name else (mod or name or str(module))
    return f"{base}.{attr}"


def _record_wrapper(module, attr, wrapped):
    key = _guard_key(module, attr)
    _GUARDS["targets"][key] = (module, attr)
    if key not in _GUARDS["wrappers"]:
        _GUARDS["wrappers"].append(key)
    if not callable(wrapped) or not getattr(wrapped, "_wp05_guarded", False):
        raise WP05GuardInstallationError(f"Mandatory guard verification failed: {key}")
    return wrapped


def _wrap(module, attr, wrapper_factory):
    key = _guard_key(module, attr)
    original = getattr(module, attr, None)
    if original is None:
        raise WP05GuardInstallationError(f"Mandatory WP05 guard target is missing: {key}")
    if key in _GUARDS["wrappers"] and getattr(original, "_wp05_guarded", False):
        _GUARDS["targets"][key] = (module, attr)
        return original
    if getattr(original, "_wp05_guarded", False):
        _GUARDS["targets"][key] = (module, attr)
        if key not in _GUARDS["wrappers"]:
            _GUARDS["wrappers"].append(key)
        return original
    wrapped = wrapper_factory(original)
    if not callable(wrapped):
        raise WP05GuardInstallationError(f"Mandatory guard wrapper is not callable: {key}")
    try:
        wrapped = functools.wraps(original)(wrapped)
        wrapped._wp05_guarded = True
        # Preserve whitelist registration because frappe identifies methods
        # by function object identity in its whitelisted set.
        if original in frappe.whitelisted:
            frappe.whitelisted.add(wrapped)
            if original in getattr(frappe, "guest_methods", set()):
                frappe.guest_methods.add(wrapped)
            if original in getattr(frappe, "xss_safe_methods", set()):
                frappe.xss_safe_methods.add(wrapped)
            methods = getattr(frappe, "allowed_http_methods_for_whitelisted_func", {}).get(original)
            if methods:
                frappe.allowed_http_methods_for_whitelisted_func[wrapped] = methods
    except Exception as exc:
        raise WP05GuardInstallationError(f"Could not decorate mandatory guard {key}: {exc}") from exc
    setattr(module, attr, wrapped)
    return _record_wrapper(module, attr, wrapped)


def _bind_class_method(target_cls, attr, method):
    setattr(target_cls, attr, method)


def _install_native_document_mask():
    from frappe.model.document import Document

    orig_perm = getattr(Document, "_handle_permission_failure", None)
    if orig_perm is None:
        raise WP05GuardInstallationError(
            "Mandatory WP05 guard target is missing: "
            "frappe.model.document.Document._handle_permission_failure"
        )
    if not getattr(orig_perm, "_wp05_guarded", False):
        _original_handle_permission_failure = orig_perm

        @functools.wraps(_original_handle_permission_failure)
        def _handle_permission_failure(self, perm_type):
            try:
                user = frappe.session.user
            except Exception:
                user = None
            if _restricted(user):
                frappe.flags.error_message = policy.GENERIC_DENIAL_EN
                frappe.throw(_(policy.GENERIC_DENIAL_EN), frappe.PermissionError)
            return _original_handle_permission_failure(self, perm_type)

        _handle_permission_failure._wp05_guarded = True
        _bind_class_method(Document, "_handle_permission_failure", _handle_permission_failure)
        registered_perm = _handle_permission_failure
    else:
        registered_perm = orig_perm
    _record_wrapper(Document, "_handle_permission_failure", registered_perm)

    original = getattr(Document, "as_dict", None)
    if original is None:
        raise WP05GuardInstallationError(
            "Mandatory WP05 guard target is missing: frappe.model.document.Document.as_dict"
        )
    if not getattr(original, "_wp05_guarded", False):
        _original_as_dict = original

        @functools.wraps(_original_as_dict)
        def as_dict(self, *args, **kwargs):
            data = _original_as_dict(self, *args, **kwargs)
            doctype = getattr(self, "doctype", None)
            if (
                doctype not in policy.NATIVE_STRIP_FIELDS
                and doctype not in policy.PROJECTION_ONLY_NATIVE_DOCTYPES
            ):
                return data
            try:
                user = frappe.session.user
            except Exception:
                return data
            if _restricted(user):
                policy.strip_native_fields(doctype, data)
            return data

        as_dict._wp05_guarded = True
        _bind_class_method(Document, "as_dict", as_dict)
        registered_as_dict = as_dict
    else:
        registered_as_dict = original
    _record_wrapper(Document, "as_dict", registered_as_dict)


def _native_fields_allowed(doctype, fields):
    if isinstance(fields, str):
        try:
            import json

            parsed = json.loads(fields)
            if isinstance(parsed, list):
                fields = parsed
        except Exception:
            if fields != "*":
                fields = [fields]
    if fields in (None, "") or (isinstance(fields, list | tuple) and "*" in [str(f) for f in fields]):
        meta = frappe.get_meta(doctype)
        expanded = [
            f for f in meta.get_valid_columns() if f not in policy.NATIVE_STRIP_FIELDS.get(doctype, set())
        ]
        if doctype in policy.PROJECTION_ONLY_NATIVE_DOCTYPES:
            expanded = [f for f in expanded if f in policy.PROJECTION_ONLY_NATIVE_ALLOW]
        return expanded
    return policy.safe_native_list_fields(doctype, fields)


def _install_native_list_guard():
    try:
        import frappe.client as client
    except Exception as exc:
        raise WP05GuardInstallationError(f"frappe.client could not be imported: {exc}") from exc

    def _client_get_list_factory(original):
        @functools.wraps(original)
        def get_list(doctype, fields=None, *args, **kwargs):
            try:
                user = frappe.session.user
            except Exception:
                user = None
            if _restricted(user) and (
                doctype in policy.NATIVE_STRIP_FIELDS or doctype in policy.PROJECTION_ONLY_NATIVE_DOCTYPES
            ):
                if _probe(user) is None:
                    frappe.throw(_(policy.GENERIC_DENIAL_EN), frappe.PermissionError)
                if doctype in policy.PROJECTION_ONLY_NATIVE_DOCTYPES:
                    _audit(
                        user,
                        "Authorization",
                        "restricted_projection_route_required",
                        "view_operational_detail",
                        doctype,
                    )
                    frappe.throw(_(policy.GENERIC_DENIAL_EN), frappe.PermissionError)
                safe = _native_fields_allowed(doctype, fields)
                if safe is None:
                    _audit(
                        user, "Authorization", "native_rate_field_denied", "view_operational_detail", doctype
                    )
                    frappe.throw(_(policy.GENERIC_DENIAL_EN), frappe.PermissionError)
                fields = safe
            return original(doctype, fields, *args, **kwargs)

        return get_list

    _wrap(client, "get_list", _client_get_list_factory)

    # Also guard get_value (fieldname list) since it resolves through get_list.
    def _client_get_value_factory(original):
        @functools.wraps(original)
        def get_value(doctype, fieldname, *args, **kwargs):
            try:
                user = frappe.session.user
            except Exception:
                user = None
            if _restricted(user) and (
                doctype in policy.NATIVE_STRIP_FIELDS or doctype in policy.PROJECTION_ONLY_NATIVE_DOCTYPES
            ):
                if doctype in policy.PROJECTION_ONLY_NATIVE_DOCTYPES:
                    _audit(
                        user,
                        "Authorization",
                        "restricted_projection_route_required",
                        "view_operational_detail",
                        doctype,
                    )
                    frappe.throw(_(policy.GENERIC_DENIAL_EN), frappe.PermissionError)
                fields = fieldname
                if isinstance(fields, str):
                    try:
                        import json

                        parsed = json.loads(fields)
                        fields = parsed if isinstance(parsed, list) else [fields]
                    except Exception:
                        fields = [fields]
                if isinstance(fields, list) and policy.forbidden_native_list_fields(doctype, fields):
                    _audit(
                        user, "Authorization", "native_rate_field_denied", "view_operational_detail", doctype
                    )
                    frappe.throw(_(policy.GENERIC_DENIAL_EN), frappe.PermissionError)
            return original(doctype, fieldname, *args, **kwargs)

        return get_value

    _wrap(client, "get_value", _client_get_value_factory)

    # v2 REST document list uses Engine.get_query directly; enforce the
    # same native field contract there (ignore_permissions=False API query).
    try:
        from frappe.database.query import Engine as _QueryEngine
    except Exception as exc:
        raise WP05GuardInstallationError(
            f"frappe.database.query.Engine could not be imported: {exc}"
        ) from exc

    def _engine_get_query_factory(original):
        @functools.wraps(original)
        def get_query(self, table, fields=None, *args, **kwargs):
            try:
                user = frappe.session.user
            except Exception:
                user = None
            doctype = table if isinstance(table, str) else None
            if (
                doctype
                and not kwargs.get("ignore_permissions", True)
                and (
                    doctype in policy.NATIVE_STRIP_FIELDS or doctype in policy.PROJECTION_ONLY_NATIVE_DOCTYPES
                )
                # Role and mandate resolution use the query engine themselves.
                and _restricted(user)
            ):
                if doctype in policy.PROJECTION_ONLY_NATIVE_DOCTYPES:
                    _audit(
                        user,
                        "Authorization",
                        "restricted_projection_route_required",
                        "view_operational_detail",
                        doctype,
                    )
                    frappe.throw(_(policy.GENERIC_DENIAL_EN), frappe.PermissionError)
                safe = _native_fields_allowed(doctype, fields)
                if safe is None:
                    _audit(
                        user, "Authorization", "native_rate_field_denied", "view_operational_detail", doctype
                    )
                    frappe.throw(_(policy.GENERIC_DENIAL_EN), frappe.PermissionError)
                fields = safe
            return original(self, table, fields, *args, **kwargs)

        return get_query

    _wrap(_QueryEngine, "get_query", _engine_get_query_factory)


def _print_deny(original):
    @functools.wraps(original)
    def wrapper(*args, **kwargs):
        doc = kwargs.get("doc")
        doctype = kwargs.get("doctype") or getattr(doc, "doctype", None)
        if not doctype:
            try:
                doctype = frappe.form_dict.get("doctype")
            except Exception:
                doctype = None
        name = kwargs.get("name")
        if not name:
            try:
                name = frappe.form_dict.get("name")
            except Exception:
                name = None
        _deny_output(
            event_type="PrintAttempt",
            reason_code="template_does_not_grant_print",
            target_doctype=doctype,
            target_name=name,
            action="print_document",
        )
        return original(*args, **kwargs)

    return wrapper


def _print_context(original):
    guarded = _print_deny(original)

    # TemplatePage uses getfullargspec, which ignores functools.wraps.
    def wrapper(context):
        return guarded(context)

    return wrapper


def _install_output_guards():
    def _report_deny(original):
        @functools.wraps(original)
        def wrapper(*args, **kwargs):
            _deny_output(
                event_type="PrintAttempt",
                reason_code="report_output_denied",
                target_doctype="Report",
                action="print_document",
            )
            return original(*args, **kwargs)

        return wrapper

    # Synchronous and background reportview exports.
    try:
        import frappe.desk.reportview as reportview
    except Exception as exc:
        raise WP05GuardInstallationError(f"frappe.desk.reportview unavailable: {exc}") from exc

    def _export_sync(original):
        @functools.wraps(original)
        def wrapper(*args, **kwargs):
            _deny_output(
                event_type="ExportAttempt",
                reason_code="template_does_not_grant_export",
                target_doctype="Report View",
                action="export_data",
            )
            return original(*args, **kwargs)

        return wrapper

    _wrap(reportview, "export_query", _export_sync)
    _wrap(reportview, "_export_query", _export_sync)

    def _export_job(original):
        @functools.wraps(original)
        def wrapper(*args, **kwargs):
            user_email = kwargs.get("user_email") or (args[0] if args else None)
            _deny_output(
                user=user_email,
                event_type="ExportAttempt",
                reason_code="template_does_not_grant_export",
                target_doctype="Report View",
                action="export_data",
            )
            return original(*args, **kwargs)

        return wrapper

    _wrap(reportview, "run_report_view_export_job", _export_job)

    # Query/Script reports, report exports and prepared reports.
    try:
        import frappe.desk.query_report as query_report
    except Exception as exc:
        raise WP05GuardInstallationError(f"frappe.desk.query_report unavailable: {exc}") from exc

    for attr in (
        "run",
        "_run",
        "get_report_doc",
        "generate_report_result",
        "get_report_result",
        "export_query",
        "_export_query",
        "get_prepared_report_result",
        "get_print_format_data",
    ):
        _wrap(query_report, attr, _report_deny)

    def _query_export_job(original):
        @functools.wraps(original)
        def wrapper(*args, **kwargs):
            user_email = kwargs.get("user_email") or (args[0] if args else None)
            _deny_output(
                user=user_email,
                event_type="ExportAttempt",
                reason_code="template_does_not_grant_export",
                target_doctype="Report",
                action="export_data",
            )
            return original(*args, **kwargs)

        return wrapper

    _wrap(query_report, "run_export_query_job", _query_export_job)

    try:
        from frappe.core.doctype.prepared_report import prepared_report
    except Exception as exc:
        raise WP05GuardInstallationError(f"prepared_report unavailable: {exc}") from exc
    for attr in (
        "make_prepared_report",
        "download_attachment",
        "enqueue_json_to_csv_conversion",
        "_enqueue_json_to_csv_conversion",
    ):
        _wrap(prepared_report, attr, _report_deny)
    for attr in ("generate_report", "convert_json_to_csv"):

        def _prep_job(original):
            @functools.wraps(original)
            def wrapper(*args, **kwargs):
                # Resolve owner of the Prepared Report when no session.
                owner = None
                try:
                    name = (
                        args[0]
                        if args
                        else kwargs.get("prepared_report") or kwargs.get("prepared_report_name")
                    )
                    if name:
                        owner = frappe.db.get_value("Prepared Report", name, "owner")
                except Exception:
                    owner = None
                _deny_output(
                    user=owner,
                    event_type="ExportAttempt",
                    reason_code="prepared_report_output_denied",
                    target_doctype="Prepared Report",
                    action="export_data",
                )
                return original(*args, **kwargs)

            return wrapper

        _wrap(prepared_report, attr, _prep_job)

    # Print / PDF routes.
    try:
        import frappe.www.printview as printview
    except Exception as exc:
        raise WP05GuardInstallationError(f"frappe.www.printview unavailable: {exc}") from exc

    _wrap(printview, "get_context", _print_context)
    for attr in ("get_html_and_style", "get_rendered_raw_commands"):
        _wrap(printview, attr, _print_deny)

    def _doc_print_deny(original):
        @functools.wraps(original)
        def wrapper(*args, **kwargs):
            doc = kwargs.get("doc") or (args[0] if args else None)
            _deny_output(
                event_type="PrintAttempt",
                reason_code="template_does_not_grant_print",
                target_doctype=getattr(doc, "doctype", None),
                target_name=getattr(doc, "name", None),
                action="print_document",
            )
            return original(*args, **kwargs)

        return wrapper

    for attr in ("get_rendered_template", "run_before_print", "validate_print_permission"):
        _wrap(printview, attr, _doc_print_deny)

    try:
        import frappe.utils.print_format as print_format
    except Exception as exc:
        raise WP05GuardInstallationError(f"frappe.utils.print_format unavailable: {exc}") from exc
    for attr in (
        "download_pdf",
        "download_multi_pdf",
        "download_multi_pdf_async",
        "_download_multi_pdf",
        "report_to_pdf",
        "print_by_server",
    ):
        _wrap(print_format, attr, _print_deny)
    for attr in ("download_report_pdf", "render_report_jinja"):
        if hasattr(print_format, attr):
            _wrap(print_format, attr, _print_deny)

    try:
        import frappe.utils.print_format_generator as generator
    except Exception as exc:
        raise WP05GuardInstallationError(f"frappe.utils.print_format_generator unavailable: {exc}") from exc
    for attr in ("download_pdf", "get_html"):
        _wrap(generator, attr, _print_deny)

    try:
        import frappe.utils.weasyprint as weasyprint_mod
    except Exception as exc:
        raise WP05GuardInstallationError(f"frappe.utils.weasyprint unavailable: {exc}") from exc
    for attr in ("download_pdf", "get_html"):
        _wrap(weasyprint_mod, attr, _print_deny)

    try:
        import frappe.utils.weasyprint_legacy as weasyprint_legacy_mod
    except Exception as exc:
        raise WP05GuardInstallationError(f"frappe.utils.weasyprint_legacy unavailable: {exc}") from exc
    _wrap(weasyprint_legacy_mod, "download_pdf", _print_deny)

    try:
        import frappe.utils.pdf as pdf_mod
    except Exception as exc:
        raise WP05GuardInstallationError(f"frappe.utils.pdf unavailable: {exc}") from exc

    def _pdf_deny(original):
        @functools.wraps(original)
        def wrapper(*args, **kwargs):
            _deny_output(
                event_type="PrintAttempt",
                reason_code="template_does_not_grant_print",
                target_doctype="PDF output",
                action="print_document",
            )
            return original(*args, **kwargs)

        return wrapper

    _wrap(pdf_mod, "get_pdf", _pdf_deny)


def _install_private_file_guard():
    try:
        import frappe.utils.response as response_mod
    except Exception as exc:
        raise WP05GuardInstallationError(f"frappe.utils.response unavailable: {exc}") from exc

    def _private_factory(original):
        @functools.wraps(original)
        def download_private_file(path):
            try:
                user = frappe.session.user
            except Exception:
                user = "Guest"
            if _restricted(user):
                from frappe.core.doctype.file.utils import find_file_by_url

                from construction.overrides.file_permissions import mandate_file_allowed

                if _probe(user) is None:
                    frappe.throw(_(policy.GENERIC_DENIAL_EN), frappe.PermissionError)
                file_doc = find_file_by_url(path, name=frappe.form_dict.fid)
                if not file_doc or not mandate_file_allowed(file_doc, user, action="download"):
                    _audit(
                        user,
                        "Authorization",
                        "private_file_denied",
                        "download_private_attachment",
                        "File",
                        getattr(file_doc, "name", None),
                    )
                    frappe.throw(_(policy.GENERIC_DENIAL_EN), frappe.PermissionError)
                response = original(path)
                try:
                    response.headers["Cache-Control"] = "no-store,no-cache,must-revalidate,max-age=0"
                except Exception:
                    pass
                return response
            return original(path)

        return download_private_file

    _wrap(response_mod, "download_private_file", _private_factory)


def _verify_mandatory_health():
    missing = [key for key in MANDATORY_WRAPPERS if key not in _GUARDS["wrappers"]]
    unverified = []
    for key in (*MANDATORY_WRAPPERS, *(k for k in OPTIONAL_VERSION_WRAPPERS if k in _GUARDS["targets"])):
        target = _GUARDS["targets"].get(key)
        if not target:
            unverified.append(key)
            continue
        module, attr = target
        fn = getattr(module, attr, None)
        if not callable(fn) or not getattr(fn, "_wp05_guarded", False):
            unverified.append(key)
    return missing, unverified


def install():
    """Install and verify all mandatory WP05 guards idempotently.

    Raises ``WP05GuardInstallationError`` (never marks installed) when any
    mandatory target is missing or any wrapper cannot be verified.
    """
    if _GUARDS["installed"]:
        missing, unverified = _verify_mandatory_health()
        if not missing and not unverified:
            return True
        _GUARDS["installed"] = False
        _GUARDS["missing"] = sorted(set(missing + unverified))
        raise WP05GuardInstallationError("WP05 guard set is incomplete: " + ", ".join(_GUARDS["missing"]))
    _GUARDS["error"] = None
    _GUARDS["missing"] = []
    try:
        _install_native_document_mask()
        _install_native_list_guard()
        _install_output_guards()
        _install_private_file_guard()
        missing, unverified = _verify_mandatory_health()
        if missing or unverified:
            raise WP05GuardInstallationError(
                "Mandatory WP05 protections missing or unverified: "
                + ", ".join(sorted(set(missing + unverified)))
            )
    except Exception as exc:
        _GUARDS["installed"] = False
        _GUARDS["error"] = str(exc)
        if not _GUARDS["missing"]:
            _GUARDS["missing"] = [key for key in MANDATORY_WRAPPERS if key not in _GUARDS["wrappers"]]
        if isinstance(exc, WP05GuardInstallationError):
            raise
        raise WP05GuardInstallationError(f"WP05 guard installation failed: {exc}") from exc
    _GUARDS["installed"] = True
    return True


def health():
    missing, unverified = _verify_mandatory_health()
    return {
        "installed": _GUARDS["installed"],
        "complete": bool(_GUARDS["installed"] and not missing and not unverified),
        "wrappers": list(_GUARDS["wrappers"]),
        "required": list(MANDATORY_WRAPPERS),
        "missing": sorted(set(missing + unverified)),
        "error": _GUARDS["error"],
    }
