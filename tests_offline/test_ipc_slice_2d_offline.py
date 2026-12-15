"""Offline end-to-end acceptance tests for Phase 2 Slice 2D.

Executes REAL ``ipc_engine.py``, ``ipc_handoff.py``, ``ipc_service.py``,
``ipc_invoice_bridge.py``, ``ipc_print.py``, ``ipc_register.py``, ``ipc_api.py``,
``boq_permissions.py``, ``ipc_register_and_contract_financial_status.py``, and
DocType controllers against an isolated in-memory Frappe/ERPNext runtime.

Covers:
1. Full New Mansoura two-certificate illustrative walkthrough replay
   (IPC-000 -> IPC-001 -> IPC-002) across two BOQ Headers (SA & TA), staged + un-staged
   items, Foundation committee cap (25 m3), deduction_mode transition (none -> weighted),
   Engine B cap artifact (-11,775.00), Engine C slab diagnostic (4%), linked summary-only
   Sales Invoices, ERPNext AR payment settlement, and IPC Register 0.00 variance tie-out.
2. 5-vector post-approval historic immutability torture proof (later accepted PM,
   -1 Dated Adjustment / Correction PM, post-approval BOQ Quantity Revision repricing +
   rate-band edit, live BOQ Item WBS node move, and live policy balance mutation).
3. Comprehensive IPC Register reconciliation mismatch flagging, multi-currency safety,
   filter behavior (including member BOQ header & Include Member IPCs without double
   counting), Zero-Net Closed, Superseded, Re-issue Required, and legacy Slice 2A
   un-snapshotted balance protection.
4. Fail-closed caller-session security, User Scope Context containment, and whole-IPC
   partial-WBS exclusion.
"""

from __future__ import annotations

import contextlib
import copy
import datetime as dt_mod
import hashlib
import importlib.util
import json
import sys
import types
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_STUB_MODULE_NAMES = (
    "frappe",
    "frappe.utils",
    "frappe.model",
    "frappe.model.document",
    "frappe.model.db_query",
    "construction",
    "construction.services",
    "construction.services.execution_tree_rules",
    "construction.services.boq_valuation",
    "construction.services.boq_operational",
    "construction.services.bilingual_registry",
    "construction.services.narrative_sanitizer",
    "construction.services.ipc_engine",
    "construction.services.ipc_handoff",
    "construction.services.progress_measurement",
    "construction.services.boq_transactions",
    "construction.services.feature_flags",
    "construction.services.quantity_revisions",
    "construction.services.ipc_service",
    "construction.services.location_ipc_evidence",
    "construction.services.ipc_adjustment_service",
    "construction.services.ipc_invoice_bridge",
    "construction.services.ipc_print",
    "construction.services.ipc_register",
    "construction.api",
    "construction.api.scope_context_api",
    "construction.api.ipc_api",
    "construction.overrides",
    "construction.overrides.boq_permissions",
    "construction.construction",
    "construction.construction.doctype",
    "construction.construction.doctype.ipc_calculation",
    "construction.construction.doctype.ipc_calculation.ipc_calculation",
    "construction.construction.doctype.ipc_contract_certificate",
    "construction.construction.doctype.ipc_contract_certificate.ipc_contract_certificate",
    "construction.construction.doctype.contract_commercial_profile",
    "construction.construction.doctype.contract_commercial_profile.contract_commercial_profile",
    "construction.construction.doctype.advance_recovery_policy",
    "construction.construction.doctype.advance_recovery_policy.advance_recovery_policy",
    "construction.construction.report",
    "construction.construction.report.ipc_register_and_contract_financial_status",
    "construction.construction.report.ipc_register_and_contract_financial_status.ipc_register_and_contract_financial_status",
)

_IPC_READ_ROLES = frozenset(
    {
        "System Manager",
        "Construction Owner",
        "Contracts Manager",
        "Project Manager",
        "QS Engineer",
        "Accountant",
        "Accounts Manager",
        "Read-Only",
    }
)


class _DictObj(dict):
    def __getattr__(self, key):
        if key.startswith("__") and key.endswith("__"):
            raise AttributeError(key)
        return self.get(key)

    def __setattr__(self, key, value):
        if key.startswith("_"):
            object.__setattr__(self, key, value)
        else:
            self[key] = _wrap_value(value)

    def set(self, key, value):
        self[key] = _wrap_value(value)


def _wrap_value(value):
    if isinstance(value, list):
        return [
            _DictObj({k: _wrap_value(v) for k, v in item.items()}) if isinstance(item, dict) else item
            for item in value
        ]
    if isinstance(value, dict) and not isinstance(value, _DictObj):
        return _DictObj({k: _wrap_value(v) for k, v in value.items()})
    return value


def _load_pure_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class _InMemorySlice2DEnv:
    def __init__(self):
        self.user = "Administrator"
        self.tables: dict[str, dict[str, _DictObj]] = {
            "User": {},
            "Has Role": {},
            "User Scope Context": {},
            "Company": {},
            "Customer": {},
            "Project": {},
            "UOM": {},
            "BOQ Header": {},
            "BOQ Structure": {},
            "BOQ Item": {},
            "BOQ Item Stage": {},
            "BOQ Quantity Revision": {},
            "Stage Plan Revision": {},
            "Progress Measurement": {},
            "Contract Commercial Profile": {},
            "Contract Quantity Tolerance Policy": {},
            "Advance Recovery Policy": {},
            "Retention Policy": {},
            "IPC Calculation": {},
            "IPC Contract Certificate": {},
            "IPC Adjustment": {},
            "Sales Invoice": {},
            "File": {},
        }
        self._seq: dict[str, int] = {}
        self.flags: dict[str, int | str | None] = {
            "enable_ipc_certification": 1,
            "enable_scope_context": 0,
        }
        self._clock = dt_mod.datetime(2026, 4, 1, 9, 0, 0)
        self.controllers: dict[str, type] = {}
        self.si_hooks: dict[str, object] = {}
        self.denied_read: set[tuple[str, str, str]] = set()
        self.allowed_nodes_by_user: dict[str, set[str] | None] = {}
        self.visible_headers_by_user: dict[str, list[str]] = {}
        self.db_query_match_by_user: dict[str, str] = {}

    def next_name(self, doctype: str, data: dict) -> str:
        if doctype == "IPC Calculation" and data.get("ipc_number"):
            return data["ipc_number"]
        if doctype == "IPC Contract Certificate" and data.get("certificate_number"):
            return data["certificate_number"]
        n = self._seq.get(doctype, 0) + 1
        self._seq[doctype] = n
        prefix = "".join(word[0] for word in doctype.split() if word) or "DOC"
        return f"{prefix}-{n:05d}"

    def now_datetime_val(self) -> dt_mod.datetime:
        self._clock = self._clock + dt_mod.timedelta(seconds=1)
        return self._clock

    def add_user(self, email: str, roles: list[str], *, full_name: str = "", enabled: int = 1):
        self.tables["User"][email] = _DictObj(
            {"name": email, "enabled": enabled, "full_name": full_name or email}
        )
        for role in roles:
            hr_name = self.next_name("Has Role", {})
            self.tables["Has Role"][hr_name] = _DictObj(
                {"name": hr_name, "parent": email, "parenttype": "User", "role": role}
            )

    def set_scope_context(self, user: str, *, company: str | None = None, project: str | None = None):
        self.tables["User Scope Context"][user] = _DictObj(
            {"name": user, "user": user, "company": company or "", "project": project or ""}
        )

    def insert_raw(self, doctype: str, data: dict, name: str | None = None) -> _DictObj:
        doc_name = name or data.get("name") or self.next_name(doctype, data)
        wrapped = _wrap_value({**data, "doctype": doctype, "name": doc_name})
        wrapped.setdefault("creation", self.now_datetime_val().strftime("%Y-%m-%d %H:%M:%S.%f"))
        wrapped.setdefault("modified", wrapped["creation"])
        self.tables.setdefault(doctype, {})[doc_name] = copy.deepcopy(wrapped)
        return copy.deepcopy(wrapped)

    def add_private_pdf(self, doctype: str, docname: str, file_name: str, content: bytes) -> _DictObj:
        return self.insert_raw(
            "File",
            {
                "file_name": file_name,
                "file_url": f"/private/files/{file_name}",
                "attached_to_doctype": doctype,
                "attached_to_name": docname,
                "is_private": 1,
                "raw_bytes": content,
            },
        )


def _cint_safe(val) -> int:
    if val in (None, "", False):
        return 0
    if isinstance(val, bool):
        return 1 if val else 0
    return int(Decimal(str(val))) if isinstance(val, str) and "." in val else int(val)


def _match_filters(row: dict, filters) -> bool:
    if filters is None:
        return True
    if isinstance(filters, str):
        return row.get("name") == filters
    for k, v in filters.items():
        val = row.get(k)
        if isinstance(v, list) and len(v) == 2:
            op, target = v[0].lower(), v[1]
            if op == "in":
                if val not in target:
                    return False
            elif op == "not in":
                if val in target:
                    return False
            elif op == "!=":
                if val == target:
                    return False
            elif op == "<":
                if val is None or val >= target:
                    return False
            else:
                raise AssertionError(f"Unsupported filter operator: {op}")
        elif val != v:
            return False
    return True


def _enforce_unique_locks(env: _InMemorySlice2DEnv, doctype: str, name: str, stored: dict):
    lock_col_by_dt = {
        "Sales Invoice": "active_ipc_lock",
        "IPC Calculation": "active_invoice_lock",
        "IPC Contract Certificate": "active_invoice_lock",
    }
    col = lock_col_by_dt.get(doctype)
    if not col:
        return
    val = stored.get(col)
    if not val:
        return
    for other_name, other_row in env.tables.get(doctype, {}).items():
        if other_name != name and other_row.get(col) == val:
            raise RuntimeError(f"Duplicate lock {doctype}.{col}='{val}'")


def _build_mem_document_class(env: _InMemorySlice2DEnv, frappe_mod):
    class MemDocument:
        meta = types.SimpleNamespace(
            get_field=lambda fn: types.SimpleNamespace(
                fieldtype="Float" if fn in ("percent_retention", "reference_rate") else "Data"
            ),
            get_label=lambda fn: fn,
            track_changes=1,
            has_field=lambda fn: True,
        )

        def __init__(self, payload: dict):
            plain = dict(payload) if isinstance(payload, dict) else payload.as_dict()
            wrapped = {k: _wrap_value(v) for k, v in plain.items()}
            wrapped.setdefault("docstatus", 0)
            object.__setattr__(self, "_data", wrapped)
            object.__setattr__(self, "_is_new_flag", not bool(wrapped.get("name")))
            object.__setattr__(self, "_action", "save")
            before = None
            if not self._is_new_flag:
                existing = env.tables.get(wrapped.get("doctype", ""), {}).get(wrapped.get("name"))
                if existing is not None:
                    before = copy.deepcopy(existing)
            object.__setattr__(self, "_doc_before_save", before)

        def __getattr__(self, key):
            if key.startswith("__") and key.endswith("__"):
                raise AttributeError(key)
            return self._data.get(key)

        def __setattr__(self, key, value):
            if key.startswith("_"):
                object.__setattr__(self, key, value)
            else:
                self._data[key] = _wrap_value(value)

        def __getitem__(self, key):
            return self._data[key]

        def __setitem__(self, key, value):
            self._data[key] = _wrap_value(value)

        def __contains__(self, key):
            return key in self._data

        def get(self, key, default=None):
            return self._data.get(key, default)

        def set(self, key, value):
            self._data[key] = _wrap_value(value)

        def setdefault(self, key, default=None):
            return self._data.setdefault(key, _wrap_value(default))

        def append(self, table_field: str, row_payload: dict):
            rows = self._data.setdefault(table_field, [])
            child = _wrap_value(
                {
                    **row_payload,
                    "name": row_payload.get("name") or env.next_name(table_field, row_payload),
                    "idx": len(rows) + 1,
                    "parent": self._data.get("name"),
                    "parenttype": self._data.get("doctype"),
                    "parentfield": table_field,
                }
            )
            rows.append(child)
            return child

        def is_new(self) -> bool:
            return getattr(self, "_is_new_flag", True)

        def get_doc_before_save(self):
            return getattr(self, "_doc_before_save", None)

        def reload(self):
            existing = env.tables[self._data["doctype"]][self._data["name"]]
            object.__setattr__(self, "_data", copy.deepcopy(dict(existing)))
            object.__setattr__(self, "_is_new_flag", False)
            object.__setattr__(self, "_doc_before_save", copy.deepcopy(existing))
            return self

        def validate(self):
            dt = self._data.get("doctype")
            ctrl = env.controllers.get(dt)
            if ctrl is not None and type(self) is MemDocument:
                ctrl.validate(self)
            if dt == "Sales Invoice" and env.si_hooks.get("validate"):
                env.si_hooks["validate"](self)

        def insert(self, ignore_permissions: bool = False):
            dt = self._data["doctype"]
            if not self._data.get("name"):
                self._data["name"] = env.next_name(dt, self._data)
            ts = env.now_datetime_val().strftime("%Y-%m-%d %H:%M:%S.%f")
            self._data.setdefault("creation", ts)
            self._data["modified"] = ts
            self._data.setdefault("docstatus", 0)
            object.__setattr__(self, "_is_new_flag", True)
            object.__setattr__(self, "_doc_before_save", None)
            self.validate()
            object.__setattr__(self, "_is_new_flag", False)
            stored = _wrap_value(self.as_dict())
            stored["doctype"] = dt
            _enforce_unique_locks(env, dt, self._data["name"], stored)
            env.tables.setdefault(dt, {})[self._data["name"]] = copy.deepcopy(stored)
            if dt == "Sales Invoice" and env.si_hooks.get("on_update"):
                env.si_hooks["on_update"](self)
            self.reload()
            return self

        def save(self, ignore_permissions: bool = False):
            dt = self._data["doctype"]
            existing = env.tables.get(dt, {}).get(self._data.get("name"))
            if existing is None:
                return self.insert(ignore_permissions=ignore_permissions)
            object.__setattr__(self, "_is_new_flag", False)
            object.__setattr__(self, "_doc_before_save", copy.deepcopy(existing))
            self.validate()
            self._data["modified"] = env.now_datetime_val().strftime("%Y-%m-%d %H:%M:%S.%f")
            stored = _wrap_value(self.as_dict())
            stored["doctype"] = dt
            _enforce_unique_locks(env, dt, self._data["name"], stored)
            env.tables[dt][self._data["name"]] = copy.deepcopy(stored)
            if dt == "Sales Invoice" and env.si_hooks.get("on_update"):
                env.si_hooks["on_update"](self)
            self.reload()
            return self

        def submit(self):
            dt = self._data["doctype"]
            if self.is_new() or not env.tables.get(dt, {}).get(self._data.get("name")):
                self.insert()
            existing = copy.deepcopy(env.tables[dt][self._data["name"]])
            object.__setattr__(self, "_is_new_flag", False)
            object.__setattr__(self, "_doc_before_save", existing)
            self._data["docstatus"] = 1
            object.__setattr__(self, "_action", "submit")
            try:
                self.validate()
                if dt == "Sales Invoice" and env.si_hooks.get("before_submit"):
                    env.si_hooks["before_submit"](self)
                stored = _wrap_value(self.as_dict())
                stored["doctype"] = dt
                _enforce_unique_locks(env, dt, self._data["name"], stored)
                env.tables[dt][self._data["name"]] = copy.deepcopy(stored)
                if dt == "Sales Invoice" and env.si_hooks.get("on_submit"):
                    env.si_hooks["on_submit"](self)
            except Exception:
                env.tables[dt][self._data["name"]] = copy.deepcopy(existing)
                self.reload()
                raise
            self.reload()
            return self

        def cancel(self):
            dt = self._data["doctype"]
            existing = copy.deepcopy(env.tables[dt][self._data["name"]])
            object.__setattr__(self, "_is_new_flag", False)
            object.__setattr__(self, "_doc_before_save", existing)
            self._data["docstatus"] = 2
            object.__setattr__(self, "_action", "cancel")
            stored = _wrap_value(self.as_dict())
            stored["doctype"] = dt
            env.tables[dt][self._data["name"]] = copy.deepcopy(stored)
            try:
                if dt == "Sales Invoice" and env.si_hooks.get("on_cancel"):
                    env.si_hooks["on_cancel"](self)
            except Exception:
                env.tables[dt][self._data["name"]] = copy.deepcopy(existing)
                self.reload()
                raise
            self.reload()
            return self

        def delete(self):
            dt = self._data["doctype"]
            name = self._data["name"]
            if dt == "Sales Invoice" and env.si_hooks.get("on_trash"):
                env.si_hooks["on_trash"](self)
            env.tables.get(dt, {}).pop(name, None)

        def as_dict(self):
            out = {}
            for k, v in self._data.items():
                if isinstance(v, list):
                    out[k] = [dict(r) if isinstance(r, dict) else copy.deepcopy(r) for r in v]
                elif isinstance(v, dict):
                    out[k] = dict(v)
                else:
                    out[k] = copy.deepcopy(v)
            return copy.deepcopy(out)

    return MemDocument


def _make_frappe_runtime(env: _InMemorySlice2DEnv):
    frappe_mod = types.ModuleType("frappe")
    frappe_utils = types.ModuleType("frappe.utils")
    frappe_model = types.ModuleType("frappe.model")
    frappe_model_doc = types.ModuleType("frappe.model.document")
    frappe_model_dbq = types.ModuleType("frappe.model.db_query")

    class PermissionError(Exception):
        pass

    class ValidationError(Exception):
        pass

    class DoesNotExistError(Exception):
        pass

    class QueryTimeoutError(Exception):
        pass

    class QueryDeadlockError(Exception):
        pass

    frappe_mod.PermissionError = PermissionError
    frappe_mod.ValidationError = ValidationError
    frappe_mod.DoesNotExistError = DoesNotExistError
    frappe_mod.QueryTimeoutError = QueryTimeoutError
    frappe_mod.QueryDeadlockError = QueryDeadlockError
    frappe_mod._ = lambda msg: msg
    frappe_mod._dict = lambda d=None: _DictObj(d or {})
    frappe_mod.whitelist = lambda *a, **kw: lambda fn: fn
    frappe_mod.session = types.SimpleNamespace(user="Administrator")
    frappe_mod.form_dict = _DictObj()
    frappe_mod.local = types.SimpleNamespace(_boq_perm_scope_dims={}, request_cache={})

    def _throw(msg, exc=None):
        raise (exc or ValidationError)(msg)

    frappe_mod.throw = _throw

    def _getdate(val=None):
        if val is None:
            return env.now_datetime_val().date()
        if isinstance(val, dt_mod.datetime):
            return val.date()
        if isinstance(val, dt_mod.date):
            return val
        return dt_mod.date.fromisoformat(str(val)[:10])

    def _get_datetime(val=None):
        if val is None:
            return env.now_datetime_val()
        if isinstance(val, dt_mod.datetime):
            return val
        if isinstance(val, dt_mod.date):
            return dt_mod.datetime(val.year, val.month, val.day)
        return dt_mod.datetime.fromisoformat(str(val).strip().replace("T", " "))

    frappe_utils.cint = _cint_safe
    frappe_utils.flt = lambda val, precision=None: float(Decimal(str(val or 0)))
    frappe_utils.getdate = _getdate
    frappe_utils.get_datetime = _get_datetime
    frappe_utils.add_days = lambda val, days: _getdate(val) + dt_mod.timedelta(days=int(days))
    frappe_utils.get_system_timezone = lambda: "UTC"
    frappe_utils.now_datetime = env.now_datetime_val
    frappe_utils.nowdate = lambda: env.now_datetime_val().date().isoformat()

    MemDocument = _build_mem_document_class(env, frappe_mod)
    frappe_model_doc.Document = MemDocument

    class _DatabaseQuery:
        def __init__(self, doctype, user=None):
            self.doctype = doctype
            self.user = user or frappe_mod.session.user

        def build_match_conditions(self):
            return env.db_query_match_by_user.get(self.user, "")

    frappe_model_dbq.DatabaseQuery = _DatabaseQuery

    meta_fields_by_dt = {
        "Company": {"company_name_ar"},
        "Customer": {"customer_name", "customer_name_in_arabic"},
        "Project": {"project_name", "project_name_ar"},
        "BOQ Header": {"title", "employer_authority_name"},
        "BOQ Item": {"owner_ref_no", "cost_item"},
        "BOQ Structure": {"title", "wbs_code", "description", "description_ar"},
        "UOM": {"uom_name_ar"},
        "User": {"full_name"},
    }
    frappe_mod.get_meta = lambda dt, cached=True: types.SimpleNamespace(
        has_field=lambda fn: fn in meta_fields_by_dt.get(dt, set()),
        get_field=lambda fn: MemDocument.meta.get_field(fn),
        get_label=lambda fn: fn,
        track_changes=1,
    )

    def _wrap_ctrl_doc(doctype: str, data: dict):
        ctrl = env.controllers.get(doctype)
        if ctrl is not None:
            obj = ctrl(copy.deepcopy(data))
            obj._is_new_flag = not bool(data.get("name"))
            if not obj._is_new_flag:
                stored = env.tables.get(doctype, {}).get(data.get("name"))
                obj._doc_before_save = copy.deepcopy(stored) if stored is not None else None
            return obj
        return MemDocument(copy.deepcopy(data))

    def get_doc(arg1, name=None, *, for_update=False, **kwargs):
        if isinstance(arg1, dict):
            return _wrap_ctrl_doc(arg1.get("doctype"), arg1)
        row = env.tables.get(arg1, {}).get(name)
        if row is None:
            raise DoesNotExistError(f"{arg1} {name} does not exist")
        return _wrap_ctrl_doc(arg1, row)

    def get_all(doctype, filters=None, pluck=None, fields=None, order_by=None, **kwargs):
        if doctype == "IPC Contract Certificate Member" and isinstance(filters, dict):
            parent = filters.get("parent")
            cert = env.tables.get("IPC Contract Certificate", {}).get(parent or "")
            rows = [copy.deepcopy(m) for m in (cert.get("members") or ())] if cert else []
        else:
            rows = [
                copy.deepcopy(r) for r in env.tables.get(doctype, {}).values() if _match_filters(r, filters)
            ]
        if order_by:
            ob = order_by.lower()
            rev = "desc" in ob
            if "sequence_no" in ob:
                rows.sort(
                    key=lambda r: (
                        _cint_safe(r.get("sequence_no")),
                        str(r.get("creation") or ""),
                        r.get("name") or "",
                    ),
                    reverse=rev,
                )
            elif "creation" in ob:
                rows.sort(key=lambda r: (str(r.get("creation") or ""), r.get("name") or ""), reverse=rev)
        if pluck:
            return [r.get(pluck) for r in rows]
        if fields:
            return [_DictObj({f: r.get(f) for f in fields}) for r in rows]
        return rows

    def get_roles(user=None):
        u = user or frappe_mod.session.user
        return [
            r.get("role")
            for r in env.tables["Has Role"].values()
            if r.get("parent") == u and r.get("parenttype") == "User"
        ]

    def has_permission(doctype, ptype="read", doc=None, user=None, throw=False):
        u = user or frappe_mod.session.user
        if u == "Administrator":
            return True
        if doctype in ("IPC Calculation", "IPC Contract Certificate", "IPC Adjustment"):
            roles = set(get_roles(u))
            if not (roles & _IPC_READ_ROLES):
                if throw:
                    raise PermissionError(f"User {u} lacks role permission on {doctype}")
                return False
        doc_name = doc.get("name") if hasattr(doc, "get") else (doc if isinstance(doc, str) else "")
        denied = (u, doctype, doc_name) in env.denied_read
        if denied:
            if throw:
                raise PermissionError(f"User {u} lacks {ptype} permission on {doctype} {doc_name}")
            return False
        if (
            doc is not None
            and not isinstance(doc, str)
            and doctype
            in (
                "IPC Calculation",
                "IPC Contract Certificate",
            )
        ):
            boq_perm = sys.modules.get("construction.overrides.boq_permissions")
            if boq_perm is not None:
                doc_obj = (
                    doc
                    if isinstance(doc, MemDocument)
                    else _wrap_ctrl_doc(doctype, {"doctype": doctype, **doc})
                )
                if not boq_perm.has_boq_parent_permission(doc_obj, ptype, user=u):
                    if throw:
                        raise PermissionError(f"User {u} fails whole-IPC permission on {doctype} {doc_name}")
                    return False
        return True

    def get_list(doctype, filters=None, pluck=None, fields=None, order_by=None, user=None, **kwargs):
        u = user or frappe_mod.session.user
        if doctype == "BOQ Header" and u in env.visible_headers_by_user:
            names = list(env.visible_headers_by_user[u])
            if pluck == "name":
                return names
            return [_DictObj({"name": n}) for n in names]
        rows = get_all(doctype, filters=filters, order_by=order_by, **kwargs)
        if u != "Administrator" and doctype in ("IPC Calculation", "IPC Contract Certificate"):
            rows = [r for r in rows if has_permission(doctype, "read", doc=r, user=u)]
        if pluck:
            return [r.get(pluck) for r in rows]
        if fields:
            return [_DictObj({f: r.get(f) for f in fields}) for r in rows]
        return rows

    def db_exists(doctype, filters=None):
        if doctype == "IPC Contract Certificate Member" and isinstance(filters, dict):
            return any(
                _match_filters(m, filters)
                for cert in env.tables.get("IPC Contract Certificate", {}).values()
                for m in (cert.get("members") or ())
            )
        if isinstance(filters, dict):
            return any(_match_filters(r, filters) for r in env.tables.get(doctype, {}).values())
        return filters in env.tables.get(doctype, {})

    def db_get_value(doctype, filters, fieldname="name", as_dict=False):
        matches = [r for r in env.tables.get(doctype, {}).values() if _match_filters(r, filters)]
        if not matches:
            return None
        row = matches[0]
        if isinstance(fieldname, list | tuple):
            return _DictObj({f: row.get(f) for f in fieldname})
        val = row.get(fieldname)
        return _DictObj({fieldname: val}) if as_dict else val

    def db_set_value(doctype, name, field, value=None, update_modified=False):
        row = env.tables[doctype][name]
        if isinstance(field, dict):
            for k, v in field.items():
                row[k] = v
        else:
            row[field] = value
        _enforce_unique_locks(env, doctype, name, row)

    def db_sql(query: str, values=(), as_dict: bool = False):
        params = values if isinstance(values, list | tuple) else (values,)
        q = " ".join(query.split())
        if "FROM `tabBOQ Header`" in q:
            h = env.tables["BOQ Header"].get(params[0])
            rows = (
                [
                    _DictObj(
                        {
                            "name": h["name"],
                            "project": h.get("project"),
                            "status": h.get("status"),
                            "contract_mode": h.get("contract_mode"),
                        }
                    )
                ]
                if h
                else []
            )
            return rows if as_dict else [(r["name"], r["status"]) for r in rows]
        if "FROM `tabBOQ Item` it" in q:
            hdr = params[0]
            out = []
            for it in sorted(env.tables["BOQ Item"].values(), key=lambda x: x["name"]):
                if it.get("boq_header") != hdr:
                    continue
                st = env.tables["BOQ Structure"].get(it.get("structure") or "") or {}
                out.append(
                    _DictObj(
                        {
                            "name": it["name"],
                            "structure": it.get("structure"),
                            "cost_item": it.get("cost_item"),
                            "unit": it.get("unit"),
                            "quantity": it.get("quantity"),
                            "original_qty": it.get("original_qty"),
                            "contract_unit_price": it.get("contract_unit_price"),
                            "factor": it.get("factor", "1"),
                            "planned_execution_node": it.get("planned_execution_node"),
                            "pricing_status": it.get("pricing_status", "Contract Priced"),
                            "is_variation_item": it.get("is_variation_item", 0),
                            "import_mode": it.get("import_mode", ""),
                            "structure_title": st.get("title") or it.get("title") or it["name"],
                            "structure_is_variation_item": st.get("is_variation_item", 0),
                        }
                    )
                )
            return out
        if "FROM `tabBOQ Item`" in q:
            hdr = params[0]
            rows = sorted(
                [copy.deepcopy(it) for it in env.tables["BOQ Item"].values() if it.get("boq_header") == hdr],
                key=lambda x: x["name"],
            )
            return [_DictObj(r) for r in rows] if as_dict else rows
        if "FROM `tabBOQ Item Stage`" in q:
            hdr, item_ids = params[0], set(params[1])
            rows = [
                _DictObj(
                    {
                        "name": st["name"],
                        "boq_item": st.get("boq_item"),
                        "stage_code": st.get("stage_code"),
                        "stage_name": st.get("stage_name"),
                        "planned_qty": st.get("planned_qty"),
                        "execution_node": st.get("execution_node"),
                        "stage_plan_status": st.get("stage_plan_status") or "Active",
                    }
                )
                for st in env.tables["BOQ Item Stage"].values()
                if st.get("boq_header") == hdr and st.get("boq_item") in item_ids
            ]
            rows.sort(key=lambda r: (r["boq_item"], r.get("stage_code") or "", r["name"]))
            return rows
        if "FROM `tabBOQ Quantity Revision`" in q:
            hdr, item_ids = params[0], set(params[1])
            rows = [
                copy.deepcopy(r)
                for r in env.tables["BOQ Quantity Revision"].values()
                if r.get("boq_header") == hdr
                and r.get("boq_item") in item_ids
                and r.get("status") != "Rejected"
            ]
            rows.sort(key=lambda r: (str(r.get("creation") or ""), r["name"]))
            return rows
        if "FROM `tabStage Plan Revision Line`" in q:
            return []
        if "FROM `tabProgress Measurement Line` line" in q:
            hdr = params[0]
            rows = []
            for pm in env.tables["Progress Measurement"].values():
                if pm.get("boq_header") != hdr or pm.get("status") != "Accepted":
                    continue
                for idx, line in enumerate(pm.get("lines") or (), start=1):
                    rows.append(
                        _DictObj(
                            {
                                "line_name": line.get("name") or f"{pm['name']}-L{idx}",
                                "pm_name": pm["name"],
                                "measurement_type": pm.get("measurement_type") or "Period Measurement",
                                "measurement_date": pm.get("measurement_date"),
                                "period_cutoff_date": pm.get("period_cutoff_date"),
                                "qs_accepted_on": pm.get("qs_accepted_on"),
                                "imported_on": pm.get("imported_on"),
                                "is_system_opening": pm.get("is_system_opening", 0),
                                "pm_creation": pm.get("creation"),
                                "boq_item": line.get("boq_item"),
                                "boq_item_stage": line.get("boq_item_stage"),
                                "execution_node": line.get("execution_node"),
                                "period_qty_delta": line.get("period_qty_delta"),
                                "idx": line.get("idx", idx),
                                "pricing_revision_snapshot": line.get("pricing_revision_snapshot"),
                                "location_ref": line.get("location_ref") or "",
                                "percent_retention": line.get("percent_retention"),
                                "retention_note_ref": line.get("retention_note_ref"),
                                "reference_rate": line.get("reference_rate"),
                                "reference_rate_is_explicit": line.get("reference_rate_is_explicit", 0),
                            }
                        )
                    )
            rows.sort(
                key=lambda r: (
                    str(r.get("period_cutoff_date") or ""),
                    str(r.get("measurement_date") or ""),
                    str(r.get("qs_accepted_on") or r.get("imported_on") or r.get("pm_creation") or ""),
                    r["pm_name"],
                    _cint_safe(r.get("idx")),
                )
            )
            return rows
        if "FOR UPDATE NOWAIT" in q and "FROM `tabIPC Contract Certificate`" in q:
            r = env.tables["IPC Contract Certificate"].get(params[0])
            if not r:
                return []
            row = _DictObj(
                {"name": r["name"], "status": r.get("status"), "invoicing_status": r.get("invoicing_status")}
            )
            return [row] if as_dict else [(row["name"],)]
        if "FOR UPDATE NOWAIT" in q and "FROM `tabIPC Calculation`" in q:
            r = env.tables["IPC Calculation"].get(params[0])
            if not r:
                return []
            row = _DictObj(
                {"name": r["name"], "status": r.get("status"), "invoicing_status": r.get("invoicing_status")}
            )
            return [row] if as_dict else [(row["name"],)]
        if "FROM `tabIPC Contract Certificate`" in q:
            project = params[0]
            contract_ref = params[1] if len(params) > 1 else None
            rows = [
                copy.deepcopy(r)
                for r in env.tables["IPC Contract Certificate"].values()
                if r.get("project") == project
                and (contract_ref is None or r.get("contract_reference") == contract_ref)
            ]
            if "status IN ('Opening Locked', 'Commercial Approved')" in q:
                rows = [r for r in rows if r.get("status") in ("Opening Locked", "Commercial Approved")]
                rows.sort(
                    key=lambda r: (_cint_safe(r.get("sequence_no")), str(r.get("creation") or "")),
                    reverse=True,
                )
                rows = rows[:1]
            else:
                rows.sort(key=lambda r: (_cint_safe(r.get("sequence_no")), r.get("name")))
            return rows
        if "FROM `tabIPC Calculation`" in q:
            hdr = params[0]
            rows = [
                copy.deepcopy(r) for r in env.tables["IPC Calculation"].values() if r.get("boq_header") == hdr
            ]
            if "status IN ('Opening Locked', 'Commercial Approved')" in q:
                rows = [r for r in rows if r.get("status") in ("Opening Locked", "Commercial Approved")]
                rows.sort(
                    key=lambda r: (_cint_safe(r.get("sequence_no")), str(r.get("creation") or "")),
                    reverse=True,
                )
                rows = rows[:1]
            else:
                rows.sort(key=lambda r: (_cint_safe(r.get("sequence_no")), r.get("name")))
            return rows
        raise AssertionError(f"Unexpected SQL in Slice 2D offline test: {q}")

    frappe_mod.get_doc = get_doc
    frappe_mod.get_all = get_all
    frappe_mod.get_list = get_list
    frappe_mod.get_roles = get_roles
    frappe_mod.has_permission = has_permission
    frappe_mod.db = types.SimpleNamespace(
        exists=db_exists,
        get_value=db_get_value,
        set_value=db_set_value,
        get_single_value=lambda dt, fn: env.flags.get(fn),
        sql=db_sql,
        escape=lambda v: "'" + str(v).replace("'", "''") + "'",
        table_exists=lambda dt: dt in env.tables,
        has_column=lambda dt, col: dt in ("Progress Measurement Line", "Contract Commercial Profile"),
    )
    return frappe_mod, frappe_utils, frappe_model, frappe_model_doc, frappe_model_dbq


@contextlib.contextmanager
def _slice2d_runtime():
    env = _InMemorySlice2DEnv()
    frappe_mod, frappe_utils, frappe_model, frappe_model_doc, frappe_model_dbq = _make_frappe_runtime(env)

    def _pkg(mod_name: str, path=None):
        m = types.ModuleType(mod_name)
        m.__path__ = path or []
        return m

    boq_op_stub = types.ModuleType("construction.services.boq_operational")
    boq_op_stub.TOLERANCE = 0.000001
    boq_op_stub.get_effective_planning_qty = lambda item_name: float(
        Decimal(str((env.tables["BOQ Item"].get(item_name) or {}).get("quantity") or 100))
    )
    boq_op_stub.get_latest_effective_scope_revision = lambda item_name: None

    pm_stub = types.ModuleType("construction.services.progress_measurement")
    pm_stub.VALID_MEASUREMENT_TYPES = (
        "Opening Measurement",
        "Period Measurement",
        "Dated Adjustment / Correction",
    )
    pm_stub._build_historical_mapping_index = lambda hdr, cutoff_dt: {}
    pm_stub._build_historical_node_map = lambda project, cutoff_end, allowed_nodes=None: ({}, {})
    pm_stub._check_scope_context_for_user = lambda user, project, allow_system_manager_bypass=True: None
    pm_stub._get_allowed_execution_nodes_for_user = lambda user: env.allowed_nodes_by_user.get(user)
    pm_stub._resolve_target_location_at_cutoff = (
        lambda target_dt, target_name, current_node, evidence_node, mapping_idx, hist_nodes, hist_paths: (
            current_node or evidence_node,
            "",
            "",
            "",
        )
    )

    tx_stub = types.ModuleType("construction.services.boq_transactions")
    tx_stub.current_boq_sql = lambda query, values, **kwargs: frappe_mod.db.sql(query, values, **kwargs)
    tx_stub.lock_boq_header = lambda boq_header, before_insert=False: None

    ff_stub = types.ModuleType("construction.services.feature_flags")
    ff_stub.is_enabled = lambda flag: bool(env.flags.get(flag))

    qr_stub = types.ModuleType("construction.services.quantity_revisions")

    def _validate_private_pdf_attachment(
        file_ref, attached_doctype, attached_name, *, require_present=False, label=None, **kwargs
    ):
        ref = str(file_ref or "").strip()
        if not ref:
            if require_present:
                frappe_mod.throw(f"{label or 'PDF'} is required.", frappe_mod.ValidationError)
            return None
        fdoc = None
        for cand in env.tables["File"].values():
            if cand.get("name") == ref or cand.get("file_url") == ref:
                if (
                    cand.get("attached_to_doctype") == attached_doctype
                    and cand.get("attached_to_name") == attached_name
                ):
                    fdoc = cand
                    break
        if fdoc is None:
            frappe_mod.throw(
                f"{label or 'PDF'} must be attached to {attached_doctype} {attached_name}.",
                frappe_mod.ValidationError,
            )
        if not fdoc.get("is_private"):
            frappe_mod.throw(f"{label or 'PDF'} must be private.", frappe_mod.ValidationError)
        raw = fdoc.get("raw_bytes") or b""
        if not raw.startswith(b"%PDF-"):
            frappe_mod.throw(f"{label or 'PDF'} must be a valid PDF file.", frappe_mod.ValidationError)
        return fdoc

    qr_stub.validate_private_pdf_attachment = _validate_private_pdf_attachment
    qr_stub.compute_file_sha256 = lambda fdoc: hashlib.sha256(
        (fdoc.get("raw_bytes") if fdoc else None) or b"%PDF-1.4"
    ).hexdigest()

    scope_api_stub = types.ModuleType("construction.api.scope_context_api")
    scope_api_stub.get_user_scope_context = lambda user: env.tables["User Scope Context"].get(user)

    services_pkg = _pkg("construction.services")
    services_pkg.boq_operational = boq_op_stub
    services_pkg.progress_measurement = pm_stub
    services_pkg.boq_transactions = tx_stub
    services_pkg.feature_flags = ff_stub
    services_pkg.quantity_revisions = qr_stub

    api_pkg = _pkg("construction.api")
    api_pkg.scope_context_api = scope_api_stub

    sys.modules.update(
        {
            "frappe": frappe_mod,
            "frappe.utils": frappe_utils,
            "frappe.model": frappe_model,
            "frappe.model.document": frappe_model_doc,
            "frappe.model.db_query": frappe_model_dbq,
            "construction": _pkg("construction"),
            "construction.services": services_pkg,
            "construction.services.boq_operational": boq_op_stub,
            "construction.services.progress_measurement": pm_stub,
            "construction.services.boq_transactions": tx_stub,
            "construction.services.feature_flags": ff_stub,
            "construction.services.quantity_revisions": qr_stub,
            "construction.api": api_pkg,
            "construction.api.scope_context_api": scope_api_stub,
            "construction.overrides": _pkg("construction.overrides"),
            "construction.construction": _pkg("construction.construction"),
            "construction.construction.doctype": _pkg("construction.construction.doctype"),
            "construction.construction.doctype.ipc_calculation": _pkg(
                "construction.construction.doctype.ipc_calculation"
            ),
            "construction.construction.doctype.ipc_contract_certificate": _pkg(
                "construction.construction.doctype.ipc_contract_certificate"
            ),
            "construction.construction.doctype.contract_commercial_profile": _pkg(
                "construction.construction.doctype.contract_commercial_profile"
            ),
            "construction.construction.doctype.advance_recovery_policy": _pkg(
                "construction.construction.doctype.advance_recovery_policy"
            ),
            "construction.construction.report": _pkg("construction.construction.report"),
            "construction.construction.report.ipc_register_and_contract_financial_status": _pkg(
                "construction.construction.report.ipc_register_and_contract_financial_status"
            ),
        }
    )

    try:
        sys.modules["construction.services.execution_tree_rules"] = _load_pure_module(
            "construction.services.execution_tree_rules", "construction/services/execution_tree_rules.py"
        )
        sys.modules["construction.services.boq_valuation"] = _load_pure_module(
            "construction.services.boq_valuation", "construction/services/boq_valuation.py"
        )
        sys.modules["construction.services.bilingual_registry"] = _load_pure_module(
            "construction.services.bilingual_registry", "construction/services/bilingual_registry.py"
        )
        sys.modules["construction.services.narrative_sanitizer"] = _load_pure_module(
            "construction.services.narrative_sanitizer", "construction/services/narrative_sanitizer.py"
        )

        boq_perm_mod = _load_pure_module(
            "construction.overrides.boq_permissions", "construction/overrides/boq_permissions.py"
        )
        sys.modules["construction.overrides.boq_permissions"] = boq_perm_mod

        eng_mod = _load_pure_module("construction.services.ipc_engine", "construction/services/ipc_engine.py")
        sys.modules["construction.services.ipc_engine"] = eng_mod
        services_pkg.ipc_engine = eng_mod

        hoff_mod = _load_pure_module(
            "construction.services.ipc_handoff", "construction/services/ipc_handoff.py"
        )
        sys.modules["construction.services.ipc_handoff"] = hoff_mod
        services_pkg.ipc_handoff = hoff_mod

        svc_mod = _load_pure_module(
            "construction.services.ipc_service", "construction/services/ipc_service.py"
        )
        sys.modules["construction.services.ipc_service"] = svc_mod
        services_pkg.ipc_service = svc_mod

        adj_svc_mod = _load_pure_module(
            "construction.services.ipc_adjustment_service", "construction/services/ipc_adjustment_service.py"
        )
        sys.modules["construction.services.ipc_adjustment_service"] = adj_svc_mod
        services_pkg.ipc_adjustment_service = adj_svc_mod

        print_mod = _load_pure_module("construction.services.ipc_print", "construction/services/ipc_print.py")
        sys.modules["construction.services.ipc_print"] = print_mod
        services_pkg.ipc_print = print_mod

        bridge_mod = _load_pure_module(
            "construction.services.ipc_invoice_bridge", "construction/services/ipc_invoice_bridge.py"
        )
        sys.modules["construction.services.ipc_invoice_bridge"] = bridge_mod
        services_pkg.ipc_invoice_bridge = bridge_mod

        reg_mod = _load_pure_module(
            "construction.services.ipc_register", "construction/services/ipc_register.py"
        )
        sys.modules["construction.services.ipc_register"] = reg_mod
        services_pkg.ipc_register = reg_mod

        report_mod = _load_pure_module(
            "construction.construction.report.ipc_register_and_contract_financial_status.ipc_register_and_contract_financial_status",
            "construction/construction/report/ipc_register_and_contract_financial_status/ipc_register_and_contract_financial_status.py",
        )
        sys.modules[
            "construction.construction.report.ipc_register_and_contract_financial_status.ipc_register_and_contract_financial_status"
        ] = report_mod

        api_mod = _load_pure_module("construction.api.ipc_api", "construction/api/ipc_api.py")
        sys.modules["construction.api.ipc_api"] = api_mod

        calc_ctrl = _load_pure_module(
            "construction.construction.doctype.ipc_calculation.ipc_calculation",
            "construction/construction/doctype/ipc_calculation/ipc_calculation.py",
        )
        sys.modules["construction.construction.doctype.ipc_calculation.ipc_calculation"] = calc_ctrl
        env.controllers["IPC Calculation"] = calc_ctrl.IPCCalculation

        cert_ctrl = _load_pure_module(
            "construction.construction.doctype.ipc_contract_certificate.ipc_contract_certificate",
            "construction/construction/doctype/ipc_contract_certificate/ipc_contract_certificate.py",
        )
        sys.modules["construction.construction.doctype.ipc_contract_certificate.ipc_contract_certificate"] = (
            cert_ctrl
        )
        env.controllers["IPC Contract Certificate"] = cert_ctrl.IPCContractCertificate

        ccp_ctrl = _load_pure_module(
            "construction.construction.doctype.contract_commercial_profile.contract_commercial_profile",
            "construction/construction/doctype/contract_commercial_profile/contract_commercial_profile.py",
        )
        sys.modules[
            "construction.construction.doctype.contract_commercial_profile.contract_commercial_profile"
        ] = ccp_ctrl
        env.controllers["Contract Commercial Profile"] = ccp_ctrl.ContractCommercialProfile

        adv_ctrl = _load_pure_module(
            "construction.construction.doctype.advance_recovery_policy.advance_recovery_policy",
            "construction/construction/doctype/advance_recovery_policy/advance_recovery_policy.py",
        )
        sys.modules["construction.construction.doctype.advance_recovery_policy.advance_recovery_policy"] = (
            adv_ctrl
        )
        env.controllers["Advance Recovery Policy"] = adv_ctrl.AdvanceRecoveryPolicy

        env.si_hooks = {
            "validate": bridge_mod.validate_sales_invoice,
            "on_update": bridge_mod.on_update_sales_invoice,
            "before_submit": bridge_mod.before_submit_sales_invoice,
            "on_submit": bridge_mod.on_submit_sales_invoice,
            "on_cancel": bridge_mod.on_cancel_sales_invoice,
            "on_trash": bridge_mod.on_trash_sales_invoice,
        }

        yield types.SimpleNamespace(
            env=env,
            frappe=frappe_mod,
            ipc_engine=eng_mod,
            ipc_service=svc_mod,
            ipc_bridge=bridge_mod,
            ipc_print=print_mod,
            ipc_register=reg_mod,
            report=report_mod,
            ipc_api=api_mod,
            boq_permissions=boq_perm_mod,
        )
    finally:
        for mod_name in _STUB_MODULE_NAMES:
            sys.modules.pop(mod_name, None)


def _seed_masters(env: _InMemorySlice2DEnv):
    env.add_user("qs@test.local", ["QS Engineer"], full_name="Omar QS")
    env.add_user("pm@test.local", ["Project Manager"], full_name="Youssef PM")
    env.add_user("finance@test.local", ["Accountant"], full_name="Heba Accountant")
    env.add_user("mgr@test.local", ["Accounts Manager"], full_name="Mona Accounts Mgr")
    env.add_user("comm@test.local", ["Contracts Manager"], full_name="Karim Contracts")
    env.add_user("owner@test.local", ["Construction Owner"], full_name="Tarek Owner")
    env.add_user("se@test.local", ["Site Engineer"], full_name="Samy Site Engineer")

    env.insert_raw(
        "Company",
        {
            "name": "NM Contracting",
            "company_name_ar": "شركة المقاولات",
            "default_currency": "EGP",
        },
    )
    env.insert_raw(
        "Customer",
        {
            "name": "NUCA Client",
            "customer_name": "NUCA",
            "customer_name_in_arabic": "هيئة المجتمعات العمرانية",
        },
    )
    env.insert_raw(
        "Project",
        {
            "name": "PROJ-NM",
            "company": "NM Contracting",
            "project_name": "New Mansoura Villas",
            "project_name_ar": "فيلات المنصورة الجديدة",
        },
    )
    env.insert_raw("UOM", {"name": "m3", "uom_name_ar": "م3"})
    env.insert_raw("UOM", {"name": "m", "uom_name_ar": "م"})
    env.insert_raw("UOM", {"name": "Unit", "uom_name_ar": "وحدة"})


def _verify_finance(rt, doctype: str, name: str):
    previous = rt.frappe.session.user
    rt.frappe.session.user = "finance@test.local"
    try:
        return rt.ipc_service.verify_ipc_finance(doctype, name)
    finally:
        rt.frappe.session.user = previous


def _seed_mansoura_walkthrough_contract(rt) -> dict:
    """Seed the exact Owner-approved two-header New Mansoura walkthrough + IPC-000/001/002 + SIs."""
    env = rt.env
    svc = rt.ipc_service
    _seed_masters(env)

    # SA (10 villas) -> 300,000 + 10,000 + 4,000 = 314,000
    # TA (5 villas)  -> 40,000 + 1,500 = 41,500
    # Total signed BOQ = 355,500.00
    env.insert_raw(
        "BOQ Header",
        {
            "name": "BOQ-SA",
            "title": "New Mansoura SA Villas (10)",
            "project": "PROJ-NM",
            "status": "Locked",
            "total_contract_value": "314000.00",
            "total_revised_value": "314000.00",
        },
    )
    env.insert_raw(
        "BOQ Header",
        {
            "name": "BOQ-TA",
            "title": "New Mansoura TA Villas (5)",
            "project": "PROJ-NM",
            "status": "Locked",
            "total_contract_value": "41500.00",
            "total_revised_value": "41500.00",
        },
    )
    env.insert_raw(
        "BOQ Structure",
        {
            "name": "STR-SA-CIV",
            "boq_header": "BOQ-SA",
            "wbs_code": "1.1",
            "title": "Civil",
            "description": "Civil Works",
            "description_ar": "أعمال مدنية",
        },
    )
    env.insert_raw(
        "BOQ Structure",
        {
            "name": "STR-SA-ELC",
            "boq_header": "BOQ-SA",
            "wbs_code": "1.2",
            "title": "Electrical",
            "description": "Electrical Works",
            "description_ar": "أعمال كهرباء",
        },
    )
    env.insert_raw(
        "BOQ Structure",
        {
            "name": "STR-TA-CIV",
            "boq_header": "BOQ-TA",
            "wbs_code": "2.1",
            "title": "Civil TA",
            "description": "Foundation Works",
            "description_ar": "أعمال أساس",
        },
    )
    env.insert_raw(
        "BOQ Structure",
        {
            "name": "STR-TA-MEC",
            "boq_header": "BOQ-TA",
            "wbs_code": "2.2",
            "title": "Mechanical",
            "description": "Mechanical Works",
            "description_ar": "أعمال ميكانيكا",
        },
    )

    # SA Items
    env.insert_raw(
        "BOQ Item",
        {
            "name": "ITEM-SA-SLAB",
            "boq_header": "BOQ-SA",
            "structure": "STR-SA-CIV",
            "unit": "m3",
            "quantity": "300",
            "original_qty": "300",
            "contract_unit_price": "1000",
            "factor": "1",
            "planned_execution_node": "NODE-SA-CIV",
        },
    )
    env.insert_raw(
        "BOQ Item Stage",
        {
            "name": "STG-SLAB-GF",
            "boq_header": "BOQ-SA",
            "boq_item": "ITEM-SA-SLAB",
            "stage_code": "GF",
            "stage_name": "Ground Floor",
            "planned_qty": "100",
            "execution_node": "NODE-SA-CIV",
        },
    )
    env.insert_raw(
        "BOQ Item Stage",
        {
            "name": "STG-SLAB-1F",
            "boq_header": "BOQ-SA",
            "boq_item": "ITEM-SA-SLAB",
            "stage_code": "1F",
            "stage_name": "1st Floor",
            "planned_qty": "100",
            "execution_node": "NODE-SA-CIV",
        },
    )
    env.insert_raw(
        "BOQ Item Stage",
        {
            "name": "STG-SLAB-RF",
            "boq_header": "BOQ-SA",
            "boq_item": "ITEM-SA-SLAB",
            "stage_code": "RF",
            "stage_name": "Roof",
            "planned_qty": "100",
            "execution_node": "NODE-SA-CIV",
        },
    )
    env.insert_raw(
        "BOQ Item",
        {
            "name": "ITEM-SA-EXC",
            "boq_header": "BOQ-SA",
            "structure": "STR-SA-CIV",
            "unit": "m3",
            "quantity": "200",
            "original_qty": "200",
            "contract_unit_price": "50",
            "factor": "1",
            "planned_execution_node": "NODE-SA-CIV",
        },
    )
    env.insert_raw(
        "BOQ Item",
        {
            "name": "ITEM-SA-SW",
            "boq_header": "BOQ-SA",
            "structure": "STR-SA-ELC",
            "unit": "Unit",
            "quantity": "20",
            "original_qty": "20",
            "contract_unit_price": "200",
            "factor": "1",
            "planned_execution_node": "NODE-SA-ELC",
        },
    )

    # TA Items
    env.insert_raw(
        "BOQ Item",
        {
            "name": "ITEM-TA-FND",
            "boq_header": "BOQ-TA",
            "structure": "STR-TA-CIV",
            "unit": "m3",
            "quantity": "50",
            "original_qty": "50",
            "contract_unit_price": "800",
            "factor": "1",
            "planned_execution_node": "NODE-TA-CIV",
        },
    )
    env.insert_raw(
        "BOQ Item Stage",
        {
            "name": "STG-FND-FT",
            "boq_header": "BOQ-TA",
            "boq_item": "ITEM-TA-FND",
            "stage_code": "FT",
            "stage_name": "Footing",
            "planned_qty": "25",
            "execution_node": "NODE-TA-CIV",
        },
    )
    env.insert_raw(
        "BOQ Item Stage",
        {
            "name": "STG-FND-COL",
            "boq_header": "BOQ-TA",
            "boq_item": "ITEM-TA-FND",
            "stage_code": "COL",
            "stage_name": "Column",
            "planned_qty": "25",
            "execution_node": "NODE-TA-CIV",
        },
    )
    env.insert_raw(
        "BOQ Item",
        {
            "name": "ITEM-TA-PIPE",
            "boq_header": "BOQ-TA",
            "structure": "STR-TA-MEC",
            "unit": "m",
            "quantity": "50",
            "original_qty": "50",
            "contract_unit_price": "30",
            "factor": "1",
            "planned_execution_node": "NODE-TA-MEC",
        },
    )

    # Policies (Advance 20,000, Initial Retention 5%, Final Retention 0%)
    env.insert_raw(
        "Advance Recovery Policy",
        {
            "name": "ADV-NM",
            "project": "PROJ-NM",
            "boq_header": "BOQ-SA",
            "commercial_profile": "PROF-NM-SA",
            "original_advance_amount": "20000.00",
            "opening_recovered_amount": "0.00",
            "remaining_advance_balance": "20000.00",
            "recovery_percentage": "15",
        },
    )
    env.insert_raw(
        "Retention Policy",
        {
            "name": "RET-INIT-NM",
            "project": "PROJ-NM",
            "boq_header": "BOQ-SA",
            "commercial_profile": "PROF-NM-SA",
            "retention_type": "Initial Retention",
            "percentage": "5",
            "cumulative_balance": "0.00",
        },
    )
    env.insert_raw(
        "Retention Policy",
        {
            "name": "RET-FINAL-NM",
            "project": "PROJ-NM",
            "boq_header": "BOQ-SA",
            "commercial_profile": "PROF-NM-SA",
            "retention_type": "Final Retention",
            "percentage": "0",
            "cumulative_balance": "0.00",
        },
    )
    env.insert_raw(
        "Contract Quantity Tolerance Policy",
        {
            "name": "TOL-NM-SA",
            "boq_header": "BOQ-SA",
            "increase_tolerance_pct": "25",
            "decrease_tolerance_pct": "25",
            "vo_attention_threshold_pct": "25",
            "excess_rate_mode": "Contract Rate Until VO",
        },
    )
    env.insert_raw(
        "Contract Quantity Tolerance Policy",
        {
            "name": "TOL-NM-TA",
            "boq_header": "BOQ-TA",
            "increase_tolerance_pct": "25",
            "decrease_tolerance_pct": "25",
            "vo_attention_threshold_pct": "25",
            "excess_rate_mode": "Contract Rate Until VO",
        },
    )

    for suffix, hdr, tol in (("SA", "BOQ-SA", "TOL-NM-SA"), ("TA", "BOQ-TA", "TOL-NM-TA")):
        is_lead = suffix == "SA"
        env.insert_raw(
            "Contract Commercial Profile",
            {
                "name": f"PROF-NM-{suffix}",
                "project": "PROJ-NM",
                "company": "NM Contracting",
                "customer": "NUCA Client",
                "boq_header": hdr,
                "contract_reference": "NM-VILLAS-01",
                "contract_type": "Private Fixed BOQ",
                "currency": "EGP",
                "deduction_mode": "none",
                "deduction_calculation_mode": "Manual Verified Summary",
                "prices_include_vat": 0,
                "vat_rate_pct": "5",
                "vat_withholding_applies": 1,
                "vat_regime": "Historical 5% Schedule Tax",
                "vat_withholding_regime": "Full Employer Withholding (100%)",
                "negative_ipc_invoicing_enabled": 0,
                "advance_recovery_policy_reference": "ADV-NM" if is_lead else None,
                "initial_retention_policy_reference": "RET-INIT-NM" if is_lead else None,
                "final_retention_policy_reference": "RET-FINAL-NM" if is_lead else None,
                "quantity_tolerance_policy": tol,
                "ipc_numbering_policy": "IPC-{boq_header}-{###}",
                "rounding_precision": 2,
                "rounding_mode": "ROUND_HALF_UP",
                "rounding_tolerance": "0.01",
                "approval_state": "Active",
            },
        )

    # IPC-000 Opening Baseline (All Zeros)
    rt.frappe.session.user = "qs@test.local"
    ipcc0 = svc.create_contract_opening_certificate(
        ["BOQ-SA", "BOQ-TA"],
        "2026-01-01",
        lead_boq_header="BOQ-SA",
        contract_reference="NM-VILLAS-01",
    )
    env.add_private_pdf("IPC Contract Certificate", ipcc0.name, "open_nm.pdf", b"%PDF-1.4\nopen")
    rt.frappe.session.user = "finance@test.local"
    svc.verify_contract_certificate_finance(ipcc0.name)
    rt.frappe.session.user = "comm@test.local"
    ipcc0 = svc.lock_contract_opening_certificate(ipcc0.name)

    # Period 1 Accepted Measurements (cutoff 2026-01-31) -> Gross = 72,000 + 13,500 = 85,500
    env.insert_raw(
        "Progress Measurement",
        {
            "name": "PM-NM-SA-1",
            "boq_header": "BOQ-SA",
            "project": "PROJ-NM",
            "status": "Accepted",
            "measurement_type": "Period Measurement",
            "measurement_date": "2026-01-25",
            "period_cutoff_date": "2026-01-31",
            "qs_accepted_on": "2026-01-28 12:00:00",
            "lines": [
                {
                    "name": "L-SA-1",
                    "boq_item": "ITEM-SA-SLAB",
                    "boq_item_stage": "STG-SLAB-GF",
                    "execution_node": "NODE-SA-CIV",
                    "period_qty_delta": "60",
                    "percent_retention": "0",
                },
                {
                    "name": "L-SA-2",
                    "boq_item": "ITEM-SA-EXC",
                    "execution_node": "NODE-SA-CIV",
                    "period_qty_delta": "160",
                    "percent_retention": "0",
                },
                {
                    "name": "L-SA-3",
                    "boq_item": "ITEM-SA-SW",
                    "execution_node": "NODE-SA-ELC",
                    "period_qty_delta": "20",
                    "percent_retention": "0",
                },
            ],
        },
    )
    env.insert_raw(
        "Progress Measurement",
        {
            "name": "PM-NM-TA-1",
            "boq_header": "BOQ-TA",
            "project": "PROJ-NM",
            "status": "Accepted",
            "measurement_type": "Period Measurement",
            "measurement_date": "2026-01-25",
            "period_cutoff_date": "2026-01-31",
            "qs_accepted_on": "2026-01-28 12:00:00",
            "lines": [
                {
                    "name": "L-TA-1",
                    "boq_item": "ITEM-TA-FND",
                    "boq_item_stage": "STG-FND-FT",
                    "execution_node": "NODE-TA-CIV",
                    "period_qty_delta": "15",
                    "percent_retention": "0",
                },
                {
                    "name": "L-TA-2",
                    "boq_item": "ITEM-TA-PIPE",
                    "execution_node": "NODE-TA-MEC",
                    "period_qty_delta": "50",
                    "percent_retention": "0",
                },
            ],
        },
    )

    rt.frappe.session.user = "qs@test.local"
    ipcc1 = svc.prepare_contract_certificate(
        ["BOQ-SA", "BOQ-TA"],
        "2026-01-02",
        "2026-01-31",
        cutoff_date="2026-01-31",
        lead_boq_header="BOQ-SA",
        contract_reference="NM-VILLAS-01",
    )
    env.add_private_pdf("IPC Contract Certificate", ipcc1.name, "cert13.pdf", b"%PDF-1.4\ncert13")
    svc.submit_contract_certificate(ipcc1.name)
    rt.frappe.session.user = "pm@test.local"
    _verify_finance(rt, "IPC Contract Certificate", ipcc1.name)
    svc.record_contract_consultant_certification(
        ipcc1.name,
        owner_ipc_reference="OWN-CERT-13",
        owner_ipc_document="/private/files/cert13.pdf",
        consultant_certified_date="2026-02-02",
        summary_overrides=[
            {
                "component_type": "VAT Added",
                "owner_certified_amount": "4275.00",
                "approved_amount": "4275.00",
            },
            {
                "component_type": "VAT Withheld",
                "owner_certified_amount": "4275.00",
                "approved_amount": "4275.00",
            },
            {
                "component_type": "Initial Retention",
                "owner_certified_amount": "4275.00",
                "approved_amount": "4275.00",
            },
            {
                "component_type": "Advance Recovery",
                "owner_certified_amount": "12825.00",
                "approved_amount": "12825.00",
            },
        ],
        net_override_reason_code="CONTRACT_DEDUCTIONS",
        net_override_reason="Certificate 13 contractual VAT/retention/advance deductions",
    )
    rt.frappe.session.user = "comm@test.local"
    _verify_finance(rt, "IPC Contract Certificate", ipcc1.name)
    ipcc1 = svc.approve_contract_certificate_commercial(ipcc1.name)

    # Link & submit SI-1 (89,775.00), then settle 40,000.00 partial receipt (AR open = 49,775.00)
    rt.frappe.session.user = "finance@test.local"
    p1_payload = rt.ipc_api.get_ipc_invoice_summary_payload("IPC Contract Certificate", ipcc1.name)
    p1_row = p1_payload["summary_row"]
    si1 = rt.frappe.get_doc(
        {
            "doctype": "Sales Invoice",
            "company": "NM Contracting",
            "customer": "NUCA Client",
            "project": "PROJ-NM",
            "currency": "EGP",
            "posting_date": "2026-02-03",
            "is_ipc_invoice": 1,
            "disable_rounded_total": 1,
            "net_total": p1_row["gross_certified_value"],
            "total_taxes_and_charges": p1_row["vat_added_summary"],
            "grand_total": p1_row["gross_due_incl_vat"],
            "outstanding_amount": p1_row["gross_due_incl_vat"],
            "items": [{"item_code": "IPC-SUMMARY", "qty": 1, "rate": p1_row["gross_certified_value"]}],
            "ipc_summary": [p1_row],
        }
    ).insert()
    si1.submit()
    rt.frappe.db.set_value("Sales Invoice", si1.name, "outstanding_amount", "49775.00")

    # Switch contract profiles to deduction_mode = weighted before Period 2 (leaving IPC-001 frozen at none)
    rt.frappe.session.user = "Administrator"
    for prof_name in ("PROF-NM-SA", "PROF-NM-TA"):
        prof_doc = rt.frappe.get_doc("Contract Commercial Profile", prof_name)
        prof_doc.deduction_mode = "weighted"
        prof_doc.save()

    # Period 2 Accepted Measurements (cutoff 2026-02-28)
    env.insert_raw(
        "Progress Measurement",
        {
            "name": "PM-NM-SA-2",
            "boq_header": "BOQ-SA",
            "project": "PROJ-NM",
            "status": "Accepted",
            "measurement_type": "Period Measurement",
            "measurement_date": "2026-02-20",
            "period_cutoff_date": "2026-02-28",
            "qs_accepted_on": "2026-02-25 12:00:00",
            "lines": [
                {
                    "name": "L-SA-2-1",
                    "boq_item": "ITEM-SA-SLAB",
                    "boq_item_stage": "STG-SLAB-1F",
                    "execution_node": "NODE-SA-CIV",
                    "period_qty_delta": "40",
                    "percent_retention": "10",
                },
                {
                    "name": "L-SA-2-2",
                    "boq_item": "ITEM-SA-EXC",
                    "execution_node": "NODE-SA-CIV",
                    "period_qty_delta": "40",
                    "percent_retention": "0",
                },
            ],
        },
    )
    env.insert_raw(
        "Progress Measurement",
        {
            "name": "PM-NM-TA-2",
            "boq_header": "BOQ-TA",
            "project": "PROJ-NM",
            "status": "Accepted",
            "measurement_type": "Period Measurement",
            "measurement_date": "2026-02-20",
            "period_cutoff_date": "2026-02-28",
            "qs_accepted_on": "2026-02-25 12:00:00",
            "lines": [
                {
                    "name": "L-TA-2-1",
                    "boq_item": "ITEM-TA-FND",
                    "boq_item_stage": "STG-FND-FT",
                    "execution_node": "NODE-TA-CIV",
                    "period_qty_delta": "10",
                    "percent_retention": "0",
                },
                {
                    "name": "L-TA-2-2",
                    "boq_item": "ITEM-TA-FND",
                    "boq_item_stage": "STG-FND-COL",
                    "execution_node": "NODE-TA-CIV",
                    "period_qty_delta": "15",
                    "percent_retention": "5",
                },
            ],
        },
    )

    rt.frappe.session.user = "qs@test.local"
    ipcc2 = svc.prepare_contract_certificate(
        ["BOQ-SA", "BOQ-TA"],
        "2026-02-01",
        "2026-02-28",
        cutoff_date="2026-02-28",
        committee_caps_by_header={"BOQ-TA": {"ITEM-TA-FND": "25"}},
        lead_boq_header="BOQ-SA",
        contract_reference="NM-VILLAS-01",
    )
    env.add_private_pdf("IPC Contract Certificate", ipcc2.name, "cert14.pdf", b"%PDF-1.4\ncert14")
    svc.submit_contract_certificate(ipcc2.name)
    rt.frappe.session.user = "pm@test.local"
    _verify_finance(rt, "IPC Contract Certificate", ipcc2.name)
    svc.record_contract_consultant_certification(
        ipcc2.name,
        owner_ipc_reference="OWN-CERT-14",
        owner_ipc_document="/private/files/cert14.pdf",
        consultant_certified_date="2026-03-02",
        summary_overrides=[
            {
                "component_type": "VAT Added",
                "owner_certified_amount": "2281.25",
                "approved_amount": "2281.25",
            },
            {
                "component_type": "VAT Withheld",
                "owner_certified_amount": "2281.25",
                "approved_amount": "2281.25",
            },
            {
                "component_type": "Initial Retention",
                "owner_certified_amount": "2281.25",
                "approved_amount": "2281.25",
            },
            {
                "component_type": "Advance Recovery",
                "owner_certified_amount": "6843.75",
                "approved_amount": "6843.75",
            },
        ],
        net_override_reason_code="CONTRACT_DEDUCTIONS",
        net_override_reason="Certificate 14 contractual VAT/retention/advance deductions",
    )
    rt.frappe.session.user = "comm@test.local"
    _verify_finance(rt, "IPC Contract Certificate", ipcc2.name)
    ipcc2 = svc.approve_contract_certificate_commercial(ipcc2.name)

    rt.frappe.session.user = "finance@test.local"
    p2_payload = rt.ipc_api.get_ipc_invoice_summary_payload("IPC Contract Certificate", ipcc2.name)
    p2_row = p2_payload["summary_row"]
    si2 = rt.frappe.get_doc(
        {
            "doctype": "Sales Invoice",
            "company": "NM Contracting",
            "customer": "NUCA Client",
            "project": "PROJ-NM",
            "currency": "EGP",
            "posting_date": "2026-03-03",
            "is_ipc_invoice": 1,
            "disable_rounded_total": 1,
            "net_total": p2_row["gross_certified_value"],
            "total_taxes_and_charges": p2_row["vat_added_summary"],
            "grand_total": p2_row["gross_due_incl_vat"],
            "outstanding_amount": p2_row["gross_due_incl_vat"],
            "items": [{"item_code": "IPC-SUMMARY", "qty": 1, "rate": p2_row["gross_certified_value"]}],
            "ipc_summary": [p2_row],
        }
    ).insert()
    si2.submit()

    return {
        "ipcc0": ipcc0,
        "ipcc1": rt.frappe.get_doc("IPC Contract Certificate", ipcc1.name),
        "ipcc2": rt.frappe.get_doc("IPC Contract Certificate", ipcc2.name),
        "si1": rt.frappe.get_doc("Sales Invoice", si1.name),
        "si2": rt.frappe.get_doc("Sales Invoice", si2.name),
    }


class TestIPCSlice2DOffline(unittest.TestCase):
    def test_walkthrough_two_certificate_replay_sales_invoices_and_ar_register(self):
        with _slice2d_runtime() as rt:
            res = _seed_mansoura_walkthrough_contract(rt)
            ipcc0, ipcc1, ipcc2 = res["ipcc0"], res["ipcc1"], res["ipcc2"]

            # Exact Owner-approved numeric tie-out on IPC-001 (Cert 13)
            self.assertEqual(Decimal(str(ipcc1.cumulative_net_certified_work)), Decimal("85500.00"))
            self.assertEqual(Decimal(str(ipcc1.period_net_certified_work)), Decimal("85500.00"))
            self.assertEqual(Decimal(str(ipcc1.approved_net_payable)), Decimal("68400.00"))
            self.assertEqual(Decimal(str(ipcc1.closing_advance_balance_snapshot)), Decimal("7175.00"))
            self.assertEqual(
                Decimal(str(ipcc1.closing_initial_retention_balance_snapshot)), Decimal("4275.00")
            )

            # Exact Owner-approved numeric tie-out on IPC-002 (Cert 14) + Engine B / C checks
            self.assertEqual(Decimal(str(ipcc2.cumulative_gross_before_deductions)), Decimal("135500.00"))
            self.assertEqual(Decimal(str(ipcc2.cumulative_progress_deductions)), Decimal("4375.00"))
            self.assertEqual(Decimal(str(ipcc2.cumulative_net_certified_work)), Decimal("131125.00"))
            self.assertEqual(Decimal(str(ipcc2.period_net_certified_work)), Decimal("45625.00"))
            self.assertEqual(Decimal(str(ipcc2.approved_net_payable)), Decimal("36500.00"))
            self.assertEqual(Decimal(str(ipcc2.closing_advance_balance_snapshot)), Decimal("331.25"))
            self.assertEqual(
                Decimal(str(ipcc2.closing_initial_retention_balance_snapshot)), Decimal("6556.25")
            )

            ta_member2 = rt.frappe.get_doc(
                "IPC Calculation",
                next(m.ipc_calculation for m in ipcc2.members if m.boq_header == "BOQ-TA"),
            )
            fnd_row = next(r for r in ta_member2.items if r.boq_item == "ITEM-TA-FND")
            self.assertEqual(Decimal(str(fnd_row.current_certified_cum_qty)), Decimal("25"))
            self.assertEqual(Decimal(str(fnd_row.uncapped_net_b)), Decimal("31400.00"))
            self.assertEqual(Decimal(str(fnd_row.capped_net_b)), Decimal("19625.00"))
            self.assertEqual(Decimal(str(fnd_row.cap_artifact)), Decimal("-11775.00"))
            self.assertEqual(Decimal(str(fnd_row.rate_mix_signal)), Decimal("0.00"))

            sa_member2 = rt.frappe.get_doc(
                "IPC Calculation",
                next(m.ipc_calculation for m in ipcc2.members if m.boq_header == "BOQ-SA"),
            )
            slab_row = next(r for r in sa_member2.items if r.boq_item == "ITEM-SA-SLAB")
            self.assertEqual(Decimal(str(slab_row.m_effective)), Decimal("4"))

            # Script Report execution + JSON API wrapper reconciliation
            rt.frappe.session.user = "owner@test.local"
            cols, rows, msg, chart, summary = rt.report.execute({"company": "NM Contracting"})
            self.assertIsNone(msg)
            self.assertIsNone(chart)
            self.assertGreaterEqual(len(cols), 35)
            self.assertEqual(len(rows), 3)

            r0, r1, r2 = rows
            self.assertEqual(r0["certificate_name"], ipcc0.name)
            self.assertEqual(r0["ar_reconciliation_code"], "neutral")
            self.assertEqual(r0["has_reconciliation_mismatch"], 0)

            self.assertEqual(r1["certificate_name"], ipcc1.name)
            self.assertEqual(r1["original_contract_value"], Decimal("355500.00"))
            self.assertEqual(r1["revised_contract_value"], Decimal("355500.00"))
            self.assertEqual(r1["cum_approved_gross"], Decimal("85500.00"))
            self.assertEqual(r1["pct_of_revised_contract"], Decimal("24.05"))
            self.assertEqual(r1["period_approved_gross"], Decimal("85500.00"))
            self.assertEqual(r1["period_advance_recovery"], Decimal("12825.00"))
            self.assertEqual(r1["period_initial_retention"], Decimal("4275.00"))
            self.assertEqual(r1["expected_invoice_grand_total"], Decimal("89775.00"))
            self.assertEqual(r1["approved_net_payable"], Decimal("68400.00"))
            self.assertEqual(r1["remaining_advance_balance"], Decimal("7175.00"))
            self.assertEqual(r1["cumulative_initial_retention_held"], Decimal("4275.00"))
            self.assertEqual(r1["invoice_grand_total"], Decimal("89775.00"))
            self.assertEqual(r1["paid_amount"], Decimal("40000.00"))
            self.assertEqual(r1["outstanding_amount"], Decimal("49775.00"))
            self.assertEqual(r1["invoice_variance"], Decimal("0.00"))
            self.assertEqual(r1["ar_reconciliation_code"], "reconciled")
            self.assertIn("Partially Paid", r1["ar_reconciliation_status"])

            self.assertEqual(r2["certificate_name"], ipcc2.name)
            self.assertEqual(r2["cum_approved_gross"], Decimal("131125.00"))
            self.assertEqual(r2["pct_of_revised_contract"], Decimal("36.88"))
            self.assertEqual(r2["uncertified_wip_value"], Decimal("12000.00"))
            self.assertEqual(r2["period_approved_gross"], Decimal("45625.00"))
            self.assertEqual(r2["period_advance_recovery"], Decimal("6843.75"))
            self.assertEqual(r2["period_initial_retention"], Decimal("2281.25"))
            self.assertEqual(r2["expected_invoice_grand_total"], Decimal("47906.25"))
            self.assertEqual(r2["approved_net_payable"], Decimal("36500.00"))
            self.assertEqual(r2["remaining_advance_balance"], Decimal("331.25"))
            self.assertEqual(r2["cumulative_initial_retention_held"], Decimal("6556.25"))
            self.assertEqual(r2["paid_amount"], Decimal("0.00"))
            self.assertEqual(r2["outstanding_amount"], Decimal("47906.25"))
            self.assertEqual(r2["ar_reconciliation_code"], "reconciled")
            self.assertIn("Unpaid", r2["ar_reconciliation_status"])

            sum_by_lbl = {c["label"]: c for c in summary}
            self.assertEqual(sum_by_lbl["Certificates Shown"]["value"], 3)
            self.assertEqual(sum_by_lbl["Active Approved Certificates"]["value"], 2)
            self.assertEqual(sum_by_lbl["Reconciliation Mismatches"]["value"], 0)
            self.assertEqual(sum_by_lbl["Total Period Approved Gross"]["value"], Decimal("131125.00"))
            self.assertEqual(sum_by_lbl["Total Approved Net Payable"]["value"], Decimal("104900.00"))
            self.assertEqual(sum_by_lbl["Total Invoiced Gross"]["value"], Decimal("137681.25"))
            self.assertEqual(sum_by_lbl["Total Open AR Outstanding"]["value"], Decimal("97681.25"))

            api_payload = rt.ipc_api.get_ipc_register_report()
            self.assertEqual(api_payload["row_count"], 3)
            self.assertEqual(api_payload["mismatch_count"], 0)
            self.assertEqual(Decimal(api_payload["rows"][1]["approved_net_payable"]), Decimal("68400.00"))
            self.assertEqual(Decimal(api_payload["rows"][2]["outstanding_amount"]), Decimal("47906.25"))

    def test_five_vector_post_approval_historic_immutability_and_print_register_stability(self):
        with _slice2d_runtime() as rt:
            res = _seed_mansoura_walkthrough_contract(rt)
            ipcc1, ipcc2 = res["ipcc1"], res["ipcc2"]

            rt.frappe.session.user = "owner@test.local"
            hash_1_before = ipcc1.approved_snapshot_sha256
            hash_2_before = ipcc2.approved_snapshot_sha256
            print_1_before = rt.ipc_print.build_ipc_print_context(ipcc1, include_audit_appendix=True)
            print_2_before = rt.ipc_print.build_ipc_print_context(ipcc2, include_audit_appendix=True)
            reg_before = rt.ipc_api.get_ipc_register_report({"contract_type": "Private Fixed BOQ"})

            # 5 post-approval mutators:
            # (1) New post-cutoff Progress Measurement (Slab Roof +50)
            rt.env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-POST-CUTOFF",
                    "boq_header": "BOQ-SA",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-03-10",
                    "period_cutoff_date": "2026-03-31",
                    "qs_accepted_on": "2026-03-12 09:00:00",
                    "lines": [
                        {
                            "name": "L-POST-1",
                            "boq_item": "ITEM-SA-SLAB",
                            "boq_item_stage": "STG-SLAB-RF",
                            "execution_node": "NODE-SA-CIV",
                            "period_qty_delta": "50",
                            "percent_retention": "0",
                        }
                    ],
                },
            )
            # (2) Dated Adjustment / Correction (-1 measurement reversing 5 m3 on Excavation)
            rt.env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-POST-CORR",
                    "boq_header": "BOQ-SA",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Dated Adjustment / Correction",
                    "measurement_date": "2026-03-11",
                    "period_cutoff_date": "2026-03-31",
                    "qs_accepted_on": "2026-03-12 10:00:00",
                    "reference_pm": "PM-NM-SA-2",
                    "lines": [
                        {
                            "name": "L-POST-CORR-1",
                            "boq_item": "ITEM-SA-EXC",
                            "execution_node": "NODE-SA-CIV",
                            "period_qty_delta": "-5",
                            "percent_retention": "0",
                        }
                    ],
                },
            )
            # (3) Post-approval BOQ Quantity Revision repricing + live BOQ Header revised value edit
            rt.env.insert_raw(
                "BOQ Quantity Revision",
                {
                    "name": "QR-POST-REPRICE",
                    "boq_header": "BOQ-SA",
                    "boq_item": "ITEM-SA-SLAB",
                    "status": "Approved",
                    "pricing_status": "Commercially Approved",
                    "revised_qty": "350",
                    "revised_unit_price": "1500",
                    "rate_application_basis": "Excess Above Tender Qty",
                    "effective_date": "2026-03-15",
                    "approved_on": "2026-03-15 10:00:00",
                    "rate_bands_json": json.dumps(
                        [
                            {"from_qty": "0", "to_qty": "300", "qty": "300", "rate": "1000"},
                            {"from_qty": "300", "to_qty": "350", "qty": "50", "rate": "1500"},
                        ]
                    ),
                },
            )
            rt.env.tables["BOQ Header"]["BOQ-SA"]["total_revised_value"] = "999999.00"
            rt.env.tables["BOQ Item"]["ITEM-SA-SLAB"]["contract_unit_price"] = "1800"
            # (4) Live WBS execution node move on BOQ Item & Stage
            rt.env.tables["BOQ Item"]["ITEM-SA-EXC"]["planned_execution_node"] = "NODE-MOVED-X"
            rt.env.tables["BOQ Item Stage"]["STG-SLAB-GF"]["execution_node"] = "NODE-MOVED-Y"
            # (5) Live Advance Recovery Policy & Retention Policy balance mutations
            rt.env.tables["Advance Recovery Policy"]["ADV-NM"]["remaining_advance_balance"] = "0.00"
            rt.env.tables["Retention Policy"]["RET-INIT-NM"]["cumulative_balance"] = "99999.00"

            # Assert zero drift on stored snapshot hashes, print contexts, and Register outputs
            reloaded1 = rt.frappe.get_doc("IPC Contract Certificate", ipcc1.name)
            reloaded2 = rt.frappe.get_doc("IPC Contract Certificate", ipcc2.name)
            self.assertEqual(
                rt.ipc_service._verify_approved_snapshot_hash(reloaded1, is_contract_cert=True),
                hash_1_before,
            )
            self.assertEqual(
                rt.ipc_service._verify_approved_snapshot_hash(reloaded2, is_contract_cert=True),
                hash_2_before,
            )
            print_1_after = rt.ipc_print.build_ipc_print_context(reloaded1, include_audit_appendix=True)
            print_2_after = rt.ipc_print.build_ipc_print_context(reloaded2, include_audit_appendix=True)
            self.assertEqual(print_1_after, print_1_before)
            self.assertEqual(print_2_after, print_2_before)

            reg_after = rt.ipc_api.get_ipc_register_report({"contract_type": "Private Fixed BOQ"})
            self.assertEqual(reg_after, reg_before)
            self.assertEqual(Decimal(reg_after["rows"][1]["revised_contract_value"]), Decimal("355500.00"))
            self.assertEqual(Decimal(reg_after["rows"][1]["remaining_advance_balance"]), Decimal("7175.00"))
            self.assertEqual(Decimal(reg_after["rows"][2]["remaining_advance_balance"]), Decimal("331.25"))
            self.assertEqual(
                Decimal(reg_after["rows"][2]["cumulative_initial_retention_held"]),
                Decimal("6556.25"),
            )

    def test_ipc_register_mismatch_flags_filters_member_scope_and_legacy_balances(self):
        with _slice2d_runtime() as rt:
            res = _seed_mansoura_walkthrough_contract(rt)
            ipcc1, ipcc2, si2 = res["ipcc1"], res["ipcc2"], res["si2"]

            rt.frappe.session.user = "Administrator"
            # Tamper SI-2 grand_total + AR out of bounds -> triggers mismatch
            rt.env.tables["Sales Invoice"][si2.name]["grand_total"] = "48500.00"
            rt.env.tables["Sales Invoice"][si2.name]["outstanding_amount"] = "-10.00"

            _, rows, _, _, summary = rt.report.execute({})
            by_name = {r["certificate_name"]: r for r in rows}
            r2 = by_name[ipcc2.name]
            self.assertEqual(r2["has_reconciliation_mismatch"], 1)
            self.assertEqual(r2["ar_reconciliation_code"], "mismatch")
            self.assertIn("diverges from approved IPC Gross Due", r2["reconciliation_notes"])
            self.assertIn("out of bounds", r2["reconciliation_notes"])
            self.assertEqual(
                {c["label"]: c["value"] for c in summary}["Reconciliation Mismatches"],
                1,
            )

            # Fix SI-2 back and verify non-lead member boq_header filter + Include Member IPCs + Superseded + Legacy 2A + Multi-Currency
            rt.env.tables["Sales Invoice"][si2.name]["grand_total"] = "47906.25"
            rt.env.tables["Sales Invoice"][si2.name]["outstanding_amount"] = "47906.25"

            # Member header filter BOQ-TA finds the multi-header Contract Certificates
            ta_payload = rt.ipc_api.get_ipc_register_report(
                {"boq_header": "BOQ-TA", "from_cutoff_date": "2026-01-31", "to_cutoff_date": "2026-02-28"}
            )
            self.assertEqual([r["certificate_name"] for r in ta_payload["rows"]], [ipcc1.name, ipcc2.name])

            # Include Member IPCs reveals individual BOQ-SA / BOQ-TA IPC Calculation rows without double counting KPI sums
            incl_payload = rt.ipc_api.get_ipc_register_report({"certificate_scope": "Include Member IPCs"})
            member_rows = [r for r in incl_payload["rows"] if r["is_member_row"] == 1]
            self.assertEqual(len(member_rows), 6)
            sum_cards = {c["label"]: c for c in incl_payload["report_summary"]}
            self.assertEqual(Decimal(sum_cards["Total Approved Net Payable"]["value"]), Decimal("104900.00"))

            # Legacy Slice 2A approved standalone IPC (closing_balances_snapshotted = 0) never falls back to live Advance Policy
            rt.env.insert_raw(
                "IPC Calculation",
                {
                    "name": "IPC-LEG-2A",
                    "ipc_number": "IPC-LEG-2A",
                    "sequence_no": 1,
                    "company": "NM Contracting",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-SA",
                    "commercial_profile": "PROF-NM-SA",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "status": "Commercial Approved",
                    "invoicing_status": "Zero-Net Closed",
                    "closing_balances_snapshotted": 0,
                    "cumulative_net_certified_work": "1000.00",
                    "period_net_certified_work": "1000.00",
                    "approved_net_payable": "0.00",
                    "financial_summary": [
                        {
                            "component_type": "Initial Retention",
                            "direction": "Deduction",
                            "approved_amount": "0.00",
                            "cumulative_current_amount": "50.00",
                        },
                        {
                            "component_type": "Approved Net Payable",
                            "direction": "Net Total",
                            "approved_amount": "0.00",
                        },
                    ],
                },
            )
            # Zero-Net Closed with non-zero work (1000 > 0 in bridge or zero summary work -> clean Zero-Net Closed)
            leg_payload = rt.ipc_api.get_ipc_register_report({"certificate_scope": "Standalone IPCs Only"})
            self.assertEqual(len(leg_payload["rows"]), 1)
            leg_row = leg_payload["rows"][0]
            self.assertIsNone(leg_row["remaining_advance_balance"])
            self.assertEqual(Decimal(leg_row["cumulative_initial_retention_held"]), Decimal("50.00"))
            self.assertEqual(leg_row["ar_reconciliation_code"], "reconciled")

            # Add second USD certificate -> KPI cards suppress cross-currency totals cleanly
            rt.env.insert_raw(
                "IPC Calculation",
                {
                    "name": "IPC-USD-1",
                    "ipc_number": "IPC-USD-1",
                    "sequence_no": 2,
                    "company": "NM Contracting",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-SA",
                    "commercial_profile": "PROF-NM-SA",
                    "customer": "NUCA Client",
                    "currency": "USD",
                    "status": "Commercial Approved",
                    "invoicing_status": "Pending Invoice",
                    "closing_balances_snapshotted": 1,
                    "closing_advance_balance_snapshot": "500.00",
                    "closing_initial_retention_balance_snapshot": "100.00",
                    "closing_final_retention_balance_snapshot": "0.00",
                    "cumulative_net_certified_work": "2000.00",
                    "period_net_certified_work": "2000.00",
                    "approved_net_payable": "1500.00",
                },
            )
            _, _, _, _, mixed_summary = rt.report.execute({})
            mixed_lbls = {c["label"]: c for c in mixed_summary}
            self.assertIn("Currency Totals", mixed_lbls)
            self.assertIn("EGP, USD", mixed_lbls["Currency Totals"]["value"])
            self.assertNotIn("Total Approved Net Payable", mixed_lbls)

    def test_ipc_register_fail_closed_security_scope_context_and_partial_wbs(self):
        with _slice2d_runtime() as rt:
            res = _seed_mansoura_walkthrough_contract(rt)
            ipcc1 = res["ipcc1"]

            # 1. Guest and unauthorized role (Site Engineer) denied
            rt.frappe.session.user = "Guest"
            with self.assertRaises(rt.frappe.PermissionError):
                rt.report.execute({})

            rt.frappe.session.user = "se@test.local"
            with self.assertRaises(rt.frappe.PermissionError):
                rt.report.execute({})

            # 2. User Scope Context enforcement (out-of-scope Company/Project refused, missing scope -> 0 rows)
            rt.env.flags["enable_scope_context"] = 1
            rt.frappe.session.user = "qs@test.local"
            # No active scope context yet -> empty fail-closed result, explicit forbidden filter -> PermissionError
            _, empty_rows, _, _, _ = rt.report.execute({})
            self.assertEqual(empty_rows, [])
            with self.assertRaises(rt.frappe.PermissionError):
                rt.report.execute({"company": "NM Contracting"})

            # Project-only scope context permits derived company NM Contracting but blocks OTHER-CO
            rt.env.set_scope_context("qs@test.local", project="PROJ-NM")
            rt.frappe.local._boq_perm_scope_dims = {}
            _, ok_rows, _, _, _ = rt.report.execute({"company": "NM Contracting"})
            self.assertEqual(len(ok_rows), 3)
            with self.assertRaises(rt.frappe.PermissionError):
                rt.report.execute({"company": "OTHER-CO"})
            with self.assertRaises(rt.frappe.PermissionError):
                rt.report.execute({"project": "OTHER-PROJ"})

            # 3. Partial-WBS user (allowed only NODE-SA-CIV, missing NODE-SA-ELC / TA nodes) denied ENTIRE certificates
            rt.env.flags["enable_scope_context"] = 0
            rt.env.allowed_nodes_by_user["qs@test.local"] = {"NODE-SA-CIV"}
            rt.env.visible_headers_by_user["qs@test.local"] = ["BOQ-SA", "BOQ-TA"]
            _, partial_rows, _, _, partial_summary = rt.report.execute({})
            self.assertEqual(partial_rows, [])
            self.assertEqual(
                {c["label"]: c["value"] for c in partial_summary}["Certificates Shown"],
                0,
            )

            # Member standalone lookup when explicitly calling has_permission also denied
            self.assertFalse(
                rt.frappe.has_permission("IPC Contract Certificate", "read", doc=ipcc1, user="qs@test.local")
            )

    def test_ipc_register_additional_mismatch_and_lifecycle_states(self):
        with _slice2d_runtime() as rt:
            _seed_masters(rt.env)
            rt.env.insert_raw(
                "BOQ Header",
                {
                    "name": "BOQ-EDGE",
                    "title": "Edge Test Header",
                    "project": "PROJ-NM",
                    "status": "Locked",
                    "total_contract_value": "50000.00",
                    "total_revised_value": "50000.00",
                },
            )
            rt.env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-EDGE",
                    "project": "PROJ-NM",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "boq_header": "BOQ-EDGE",
                    "contract_reference": "EDGE-01",
                    "contract_type": "Lump Sum",
                    "currency": "EGP",
                    "deduction_mode": "none",
                    "negative_ipc_invoicing_enabled": 0,
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "rounding_tolerance": "0.01",
                    "approval_state": "Active",
                },
            )

            def _base_calc(name, seq, status, inv_status, **extra):
                payload = {
                    "name": name,
                    "ipc_number": name,
                    "sequence_no": seq,
                    "company": "NM Contracting",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-EDGE",
                    "commercial_profile": "PROF-EDGE",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "cutoff_date": "2026-04-30",
                    "status": status,
                    "invoicing_status": inv_status,
                    "closing_balances_snapshotted": 1,
                    "closing_advance_balance_snapshot": "0.00",
                    "closing_initial_retention_balance_snapshot": "0.00",
                    "closing_final_retention_balance_snapshot": "0.00",
                    "cumulative_net_certified_work": "1000.00",
                    "period_net_certified_work": "1000.00",
                    "approved_net_payable": "1000.00",
                    "financial_summary": [
                        {
                            "component_type": "Gross Certified Work (Original)",
                            "direction": "Addition",
                            "approved_amount": "1000.00",
                            "cumulative_current_amount": "1000.00",
                        },
                        {
                            "component_type": "Approved Net Payable",
                            "direction": "Net Total",
                            "approved_amount": "1000.00",
                            "cumulative_current_amount": "1000.00",
                        },
                    ],
                }
                payload.update(extra)
                return rt.env.insert_raw("IPC Calculation", payload)

            # 1. Missing linked SI mismatch
            _base_calc("IPC-MISS", 1, "Commercial Approved", "Invoiced", linked_sales_invoice="SI-MISSING")

            # 2. Wrong docstatus + wrong active_ipc_lock mismatch
            rt.env.insert_raw(
                "Sales Invoice",
                {
                    "name": "SI-WRONG",
                    "docstatus": 0,
                    "posting_date": "2026-04-30",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "grand_total": "1000.00",
                    "net_total": "1000.00",
                    "total_taxes_and_charges": "0.00",
                    "disable_rounded_total": 1,
                    "outstanding_amount": "1000.00",
                    "active_ipc_lock": "IPC Calculation::OTHER",
                },
            )
            _base_calc(
                "IPC-BAD-SI",
                2,
                "Commercial Approved",
                "Invoiced",
                linked_sales_invoice="SI-WRONG",
                active_invoice_lock="SI-WRONG",
            )

            # 3. Orphan active SI lock on Pending Invoice
            rt.env.insert_raw(
                "Sales Invoice",
                {
                    "name": "SI-ORPHAN",
                    "docstatus": 0,
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "active_ipc_lock": "IPC Calculation::IPC-ORPHAN",
                },
            )
            _base_calc("IPC-ORPHAN", 3, "Commercial Approved", "Pending Invoice")

            # 4. Negative IPC linked SI while FD-06 negative_ipc_invoicing_enabled=0
            rt.env.insert_raw(
                "Sales Invoice",
                {
                    "name": "SI-NEG",
                    "docstatus": 1,
                    "posting_date": "2026-04-30",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "grand_total": "-500.00",
                    "net_total": "-500.00",
                    "total_taxes_and_charges": "0.00",
                    "disable_rounded_total": 1,
                    "outstanding_amount": "-500.00",
                    "is_return": 1,
                    "active_ipc_lock": "IPC Calculation::IPC-NEG-FD06",
                },
            )
            _base_calc(
                "IPC-NEG-FD06",
                4,
                "Commercial Approved",
                "Invoiced",
                linked_sales_invoice="SI-NEG",
                active_invoice_lock="SI-NEG",
                cumulative_net_certified_work="-500.00",
                period_net_certified_work="-500.00",
                approved_net_payable="-500.00",
                financial_summary=[
                    {
                        "component_type": "Gross Certified Work (Original)",
                        "direction": "Addition",
                        "approved_amount": "-500.00",
                        "cumulative_current_amount": "-500.00",
                    },
                    {
                        "component_type": "Approved Net Payable",
                        "direction": "Net Total",
                        "approved_amount": "-500.00",
                        "cumulative_current_amount": "-500.00",
                    },
                ],
            )

            # 5. Clean lifecycle states: Draft Invoice Linked, Invoiced — Paid, Re-issue Required, Superseded
            rt.env.insert_raw(
                "Sales Invoice",
                {
                    "name": "SI-DRAFT",
                    "docstatus": 0,
                    "posting_date": "2026-04-30",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "grand_total": "1000.00",
                    "net_total": "1000.00",
                    "total_taxes_and_charges": "0.00",
                    "disable_rounded_total": 1,
                    "outstanding_amount": "1000.00",
                    "active_ipc_lock": "IPC Calculation::IPC-DRAFT-SI",
                },
            )
            _base_calc(
                "IPC-DRAFT-SI",
                5,
                "Commercial Approved",
                "Draft Invoice Linked",
                linked_sales_invoice="SI-DRAFT",
                active_invoice_lock="SI-DRAFT",
            )

            rt.env.insert_raw(
                "Sales Invoice",
                {
                    "name": "SI-PAID",
                    "docstatus": 1,
                    "posting_date": "2026-04-30",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "grand_total": "1000.00",
                    "net_total": "1000.00",
                    "total_taxes_and_charges": "0.00",
                    "disable_rounded_total": 1,
                    "outstanding_amount": "0.00",
                    "active_ipc_lock": "IPC Calculation::IPC-PAID",
                },
            )
            _base_calc(
                "IPC-PAID",
                6,
                "Commercial Approved",
                "Invoiced",
                linked_sales_invoice="SI-PAID",
                active_invoice_lock="SI-PAID",
            )
            _base_calc("IPC-REISSUE", 7, "Commercial Approved", "Invoice Cancelled — Re-issue Required")
            _base_calc("IPC-SUP", 8, "Superseded", "Pending Invoice")

            rt.frappe.session.user = "Administrator"
            _, rows, _, _, summary = rt.report.execute({"contract_type": "Lump Sum"})
            by_name = {r["certificate_name"]: r for r in rows}

            self.assertEqual(by_name["IPC-MISS"]["has_reconciliation_mismatch"], 1)
            self.assertIn("missing Sales Invoice", by_name["IPC-MISS"]["reconciliation_notes"])

            self.assertEqual(by_name["IPC-BAD-SI"]["has_reconciliation_mismatch"], 1)
            self.assertIn("docstatus is 0, expected 1", by_name["IPC-BAD-SI"]["reconciliation_notes"])
            self.assertIn("active_ipc_lock", by_name["IPC-BAD-SI"]["reconciliation_notes"])

            self.assertEqual(by_name["IPC-ORPHAN"]["has_reconciliation_mismatch"], 1)
            self.assertIn(
                "Conflicting active Sales Invoice lock", by_name["IPC-ORPHAN"]["reconciliation_notes"]
            )

            self.assertEqual(by_name["IPC-NEG-FD06"]["has_reconciliation_mismatch"], 1)
            self.assertIn("FD-06 gate", by_name["IPC-NEG-FD06"]["reconciliation_notes"])

            self.assertEqual(by_name["IPC-DRAFT-SI"]["has_reconciliation_mismatch"], 0)
            self.assertEqual(by_name["IPC-DRAFT-SI"]["ar_reconciliation_code"], "reconciled")
            self.assertIn("Draft Linked", by_name["IPC-DRAFT-SI"]["ar_reconciliation_status"])

            self.assertEqual(by_name["IPC-PAID"]["has_reconciliation_mismatch"], 0)
            self.assertEqual(by_name["IPC-PAID"]["ar_reconciliation_code"], "reconciled")
            self.assertEqual(by_name["IPC-PAID"]["paid_amount"], Decimal("1000.00"))
            self.assertEqual(by_name["IPC-PAID"]["outstanding_amount"], Decimal("0.00"))
            self.assertIn("Paid", by_name["IPC-PAID"]["ar_reconciliation_status"])

            self.assertEqual(by_name["IPC-REISSUE"]["has_reconciliation_mismatch"], 0)
            self.assertEqual(by_name["IPC-REISSUE"]["ar_reconciliation_code"], "reissue_required")

            self.assertEqual(by_name["IPC-SUP"]["has_reconciliation_mismatch"], 0)
            self.assertEqual(by_name["IPC-SUP"]["ar_reconciliation_code"], "neutral")

            sum_by_lbl = {c["label"]: c["value"] for c in summary}
            self.assertEqual(sum_by_lbl["Certificates Shown"], 8)
            self.assertEqual(sum_by_lbl["Active Approved Certificates"], 7)
            self.assertEqual(sum_by_lbl["Reconciliation Mismatches"], 4)
            # Only docstatus == 1 invoices count (IPC-PAID +1000 and IPC-NEG-FD06 -500); drafts IPC-DRAFT-SI & IPC-BAD-SI are excluded.
            self.assertEqual(sum_by_lbl["Total Invoiced Gross"], Decimal("500.00"))

    def test_foreign_currency_invoice_ar_reconciliation_unpaid_partial_paid_and_mismatch(self):
        with _slice2d_runtime() as rt:
            _seed_masters(rt.env)
            rt.env.insert_raw(
                "BOQ Header",
                {
                    "name": "BOQ-USD",
                    "title": "USD Export Package",
                    "project": "PROJ-NM",
                    "status": "Locked",
                    "total_contract_value": "100.00",
                    "total_revised_value": "100.00",
                },
            )
            rt.env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-USD",
                    "project": "PROJ-NM",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "boq_header": "BOQ-USD",
                    "contract_reference": "USD-CON-01",
                    "contract_type": "Private Fixed BOQ",
                    "currency": "USD",
                    "deduction_mode": "none",
                    "negative_ipc_invoicing_enabled": 0,
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "rounding_tolerance": "0.01",
                    "approval_state": "Active",
                },
            )
            rt.env.insert_raw(
                "IPC Calculation",
                {
                    "name": "IPC-USD-FC",
                    "ipc_number": "IPC-USD-FC",
                    "sequence_no": 1,
                    "company": "NM Contracting",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-USD",
                    "commercial_profile": "PROF-USD",
                    "customer": "NUCA Client",
                    "currency": "USD",
                    "cutoff_date": "2026-05-31",
                    "status": "Commercial Approved",
                    "invoicing_status": "Invoiced",
                    "linked_sales_invoice": "SI-USD-1",
                    "active_invoice_lock": "SI-USD-1",
                    "closing_balances_snapshotted": 1,
                    "closing_advance_balance_snapshot": "0.00",
                    "closing_initial_retention_balance_snapshot": "0.00",
                    "closing_final_retention_balance_snapshot": "0.00",
                    "cumulative_net_certified_work": "100.00",
                    "period_net_certified_work": "100.00",
                    "approved_net_payable": "100.00",
                    "financial_summary": [
                        {
                            "component_type": "Gross Certified Work (Original)",
                            "direction": "Addition",
                            "approved_amount": "100.00",
                            "cumulative_current_amount": "100.00",
                        },
                        {
                            "component_type": "Approved Net Payable",
                            "direction": "Net Total",
                            "approved_amount": "100.00",
                            "cumulative_current_amount": "100.00",
                        },
                    ],
                },
            )
            # USD 100 invoice billed against EGP receivable account at EGP 50/USD -> 5,000.00 EGP outstanding
            rt.env.insert_raw(
                "Sales Invoice",
                {
                    "name": "SI-USD-1",
                    "docstatus": 1,
                    "posting_date": "2026-05-31",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "USD",
                    "party_account_currency": "EGP",
                    "conversion_rate": "50",
                    "grand_total": "100.00",
                    "base_grand_total": "5000.00",
                    "net_total": "100.00",
                    "total_taxes_and_charges": "0.00",
                    "disable_rounded_total": 1,
                    "outstanding_amount": "5000.00",
                    "is_return": 0,
                    "active_ipc_lock": "IPC Calculation::IPC-USD-FC",
                },
            )

            rt.frappe.session.user = "Administrator"
            # 1. Fully unpaid (USD 100 invoice, EGP 5,000 outstanding) -> paid_amount = 0.00 EGP, 0 mismatches
            cols, rows, _, _, summary = rt.report.execute({"contract_type": "Private Fixed BOQ"})
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row["currency"], "USD")
            self.assertEqual(row["invoice_grand_total"], Decimal("100.00"))
            self.assertEqual(row["ar_currency"], "EGP")
            self.assertEqual(row["ar_invoice_total"], Decimal("5000.00"))
            self.assertEqual(row["paid_amount"], Decimal("0.00"))
            self.assertEqual(row["outstanding_amount"], Decimal("5000.00"))
            self.assertEqual(row["has_reconciliation_mismatch"], 0)
            self.assertEqual(row["ar_reconciliation_status"], "Invoiced — Unpaid (Reconciled)")

            col_by_name = {c["fieldname"]: c for c in cols}
            self.assertEqual(col_by_name["paid_amount"]["options"], "ar_currency")
            self.assertEqual(col_by_name["outstanding_amount"]["options"], "ar_currency")
            self.assertEqual(col_by_name["ar_invoice_total"]["options"], "ar_currency")

            cards = {c["label"]: c for c in summary}
            self.assertEqual(cards["Total Invoiced Gross"]["currency"], "USD")
            self.assertEqual(cards["Total Invoiced Gross"]["value"], Decimal("100.00"))
            self.assertEqual(cards["Total Open AR Outstanding"]["currency"], "EGP")
            self.assertEqual(cards["Total Open AR Outstanding"]["value"], Decimal("5000.00"))

            # 2. Partially settled (EGP 2,000 paid -> EGP 3,000 outstanding)
            rt.env.tables["Sales Invoice"]["SI-USD-1"]["outstanding_amount"] = "3000.00"
            _, rows_part, _, _, summary_part = rt.report.execute({"contract_type": "Private Fixed BOQ"})
            row_part = rows_part[0]
            self.assertEqual(row_part["paid_amount"], Decimal("2000.00"))
            self.assertEqual(row_part["outstanding_amount"], Decimal("3000.00"))
            self.assertEqual(row_part["has_reconciliation_mismatch"], 0)
            self.assertEqual(row_part["ar_reconciliation_status"], "Invoiced — Partially Paid (Reconciled)")
            self.assertEqual(
                {c["label"]: c["value"] for c in summary_part}["Total Open AR Outstanding"],
                Decimal("3000.00"),
            )

            # 3. Fully settled (EGP 0 outstanding)
            rt.env.tables["Sales Invoice"]["SI-USD-1"]["outstanding_amount"] = "0.00"
            _, rows_paid, _, _, _ = rt.report.execute({"contract_type": "Private Fixed BOQ"})
            self.assertEqual(rows_paid[0]["paid_amount"], Decimal("5000.00"))
            self.assertEqual(rows_paid[0]["outstanding_amount"], Decimal("0.00"))
            self.assertEqual(rows_paid[0]["has_reconciliation_mismatch"], 0)
            self.assertEqual(rows_paid[0]["ar_reconciliation_status"], "Invoiced — Paid (Reconciled)")

            # 4. Out-of-bounds AR in AR currency (> 5,000 EGP) -> mismatch
            rt.env.tables["Sales Invoice"]["SI-USD-1"]["outstanding_amount"] = "5500.00"
            _, rows_oob, _, _, _ = rt.report.execute({"contract_type": "Private Fixed BOQ"})
            self.assertEqual(rows_oob[0]["has_reconciliation_mismatch"], 1)
            self.assertIn("5500", rows_oob[0]["reconciliation_notes"])
            self.assertIn("[0, 5000]", rows_oob[0]["reconciliation_notes"])
            self.assertIn("EGP", rows_oob[0]["reconciliation_notes"])

            # 5. Two USD certificates with different AR currencies (EGP + USD) must not sum AR blindly
            rt.env.tables["Sales Invoice"]["SI-USD-1"]["outstanding_amount"] = "3000.00"
            rt.env.insert_raw(
                "IPC Calculation",
                {
                    "name": "IPC-USD-2",
                    "ipc_number": "IPC-USD-2",
                    "sequence_no": 2,
                    "company": "NM Contracting",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-USD",
                    "commercial_profile": "PROF-USD",
                    "customer": "NUCA Client",
                    "currency": "USD",
                    "cutoff_date": "2026-06-30",
                    "status": "Commercial Approved",
                    "invoicing_status": "Invoiced",
                    "linked_sales_invoice": "SI-USD-2",
                    "active_invoice_lock": "SI-USD-2",
                    "closing_balances_snapshotted": 1,
                    "closing_advance_balance_snapshot": "0.00",
                    "closing_initial_retention_balance_snapshot": "0.00",
                    "closing_final_retention_balance_snapshot": "0.00",
                    "cumulative_net_certified_work": "200.00",
                    "period_net_certified_work": "100.00",
                    "approved_net_payable": "100.00",
                    "financial_summary": [
                        {
                            "component_type": "Gross Certified Work (Original)",
                            "direction": "Addition",
                            "approved_amount": "100.00",
                            "cumulative_current_amount": "200.00",
                        },
                        {
                            "component_type": "Approved Net Payable",
                            "direction": "Net Total",
                            "approved_amount": "100.00",
                            "cumulative_current_amount": "200.00",
                        },
                    ],
                },
            )
            rt.env.insert_raw(
                "Sales Invoice",
                {
                    "name": "SI-USD-2",
                    "docstatus": 1,
                    "posting_date": "2026-06-30",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "USD",
                    "party_account_currency": "USD",
                    "grand_total": "100.00",
                    "net_total": "100.00",
                    "total_taxes_and_charges": "0.00",
                    "disable_rounded_total": 1,
                    "outstanding_amount": "100.00",
                    "is_return": 0,
                    "active_ipc_lock": "IPC Calculation::IPC-USD-2",
                },
            )
            _, _, _, _, mixed_ar_summary = rt.report.execute({"contract_type": "Private Fixed BOQ"})
            mixed_ar_cards = {c["label"]: c for c in mixed_ar_summary}
            self.assertEqual(mixed_ar_cards["Total Invoiced Gross"]["value"], Decimal("200.00"))
            self.assertEqual(mixed_ar_cards["Total Open AR Outstanding"]["datatype"], "Data")
            self.assertIn("EGP, USD", mixed_ar_cards["Total Open AR Outstanding"]["value"])

    def test_total_invoiced_gross_excludes_draft_and_cancelled_invoices(self):
        with _slice2d_runtime() as rt:
            _seed_masters(rt.env)
            svc = rt.ipc_service
            rt.env.insert_raw(
                "BOQ Header",
                {
                    "name": "BOQ-KPI",
                    "title": "Draft vs Posted KPI BOQ",
                    "project": "PROJ-NM",
                    "status": "Locked",
                    "total_contract_value": "100.00",
                    "total_revised_value": "100.00",
                },
            )
            rt.env.insert_raw(
                "BOQ Structure",
                {"name": "STR-KPI", "boq_header": "BOQ-KPI", "wbs_code": "1.1", "title": "Works"},
            )
            rt.env.insert_raw(
                "BOQ Item",
                {
                    "name": "ITEM-KPI",
                    "boq_header": "BOQ-KPI",
                    "structure": "STR-KPI",
                    "unit": "m3",
                    "quantity": "10",
                    "original_qty": "10",
                    "contract_unit_price": "10",
                    "factor": "1",
                },
            )
            rt.env.insert_raw(
                "Contract Quantity Tolerance Policy",
                {
                    "name": "TOL-KPI",
                    "boq_header": "BOQ-KPI",
                    "increase_tolerance_pct": "25",
                    "decrease_tolerance_pct": "25",
                    "vo_attention_threshold_pct": "25",
                    "excess_rate_mode": "Contract Rate Until VO",
                },
            )
            rt.env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-KPI",
                    "project": "PROJ-NM",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "boq_header": "BOQ-KPI",
                    "contract_reference": "KPI-CON-01",
                    "contract_type": "Re-measured Unit Price",
                    "currency": "EGP",
                    "deduction_mode": "none",
                    "prices_include_vat": 0,
                    "vat_rate_pct": "0",
                    "vat_withholding_applies": 0,
                    "vat_regime": "Exempt / Zero VAT",
                    "vat_withholding_regime": "None",
                    "negative_ipc_invoicing_enabled": 0,
                    "quantity_tolerance_policy": "TOL-KPI",
                    "ipc_numbering_policy": "IPC-{boq_header}-{###}",
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "rounding_tolerance": "0.01",
                    "approval_state": "Active",
                },
            )
            rt.env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-KPI-1",
                    "boq_header": "BOQ-KPI",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-05-15",
                    "period_cutoff_date": "2026-05-31",
                    "qs_accepted_on": "2026-05-16 10:00:00",
                    "lines": [
                        {
                            "name": "L-KPI-1",
                            "boq_item": "ITEM-KPI",
                            "period_qty_delta": "10",
                            "percent_retention": "0",
                        }
                    ],
                },
            )

            rt.frappe.session.user = "qs@test.local"
            ipc0 = svc.create_opening_baseline_ipc("BOQ-KPI", "2026-04-30")
            rt.frappe.session.user = "finance@test.local"
            svc.verify_opening_baseline_finance(ipc0.name)
            rt.frappe.session.user = "comm@test.local"
            svc.lock_opening_baseline_ipc(ipc0.name)

            rt.frappe.session.user = "qs@test.local"
            ipc = svc.prepare_ipc_calculation("BOQ-KPI", "2026-05-01", "2026-05-31", cutoff_date="2026-05-31")
            rt.env.add_private_pdf("IPC Calculation", ipc.name, "kpi.pdf", b"%PDF-1.4\nkpi")
            svc.submit_ipc_for_certification(ipc.name)
            rt.frappe.session.user = "pm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc.name)
            svc.record_consultant_certification(
                ipc.name,
                owner_ipc_reference="OWN-KPI-1",
                owner_ipc_document="/private/files/kpi.pdf",
                consultant_certified_date="2026-05-31",
            )
            rt.frappe.session.user = "comm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc.name)
            ipc = svc.approve_ipc_commercial(ipc.name)

            # Step 1: Link a EGP 100.00 Draft Sales Invoice (docstatus == 0)
            rt.frappe.session.user = "finance@test.local"
            payload = rt.ipc_api.get_ipc_invoice_summary_payload("IPC Calculation", ipc.name)
            srow = payload["summary_row"]
            si = rt.frappe.get_doc(
                {
                    "doctype": "Sales Invoice",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "project": "PROJ-NM",
                    "currency": "EGP",
                    "party_account_currency": "EGP",
                    "posting_date": "2026-06-01",
                    "is_ipc_invoice": 1,
                    "disable_rounded_total": 1,
                    "net_total": srow["gross_certified_value"],
                    "total_taxes_and_charges": srow["vat_added_summary"],
                    "grand_total": srow["gross_due_incl_vat"],
                    "outstanding_amount": srow["gross_due_incl_vat"],
                    "items": [{"item_code": "IPC-SUMMARY", "qty": 1, "rate": srow["gross_certified_value"]}],
                    "ipc_summary": [srow],
                }
            ).insert()

            rt.frappe.session.user = "owner@test.local"
            _, draft_rows, _, _, draft_summary = rt.report.execute(
                {"contract_type": "Re-measured Unit Price"}
            )
            self.assertEqual(len(draft_rows), 2)
            open_row = next(r for r in draft_rows if r["certificate_name"] == ipc0.name)
            self.assertEqual(open_row["is_opening_baseline"], 1)
            self.assertEqual(open_row["ar_reconciliation_code"], "neutral")
            draft_row = next(r for r in draft_rows if r["certificate_name"] == ipc.name)
            self.assertEqual(draft_row["linked_sales_invoice"], si.name)
            self.assertEqual(draft_row["invoice_grand_total"], Decimal("100.00"))
            self.assertEqual(draft_row["invoicing_status"], "Draft Invoice Linked")
            self.assertEqual(draft_row["ar_reconciliation_code"], "reconciled")
            draft_cards = {c["label"]: c for c in draft_summary}
            self.assertEqual(draft_cards["Total Invoiced Gross"]["value"], Decimal("0.00"))
            self.assertEqual(draft_cards["Total Open AR Outstanding"]["value"], Decimal("0.00"))

            # Step 2: Submit Sales Invoice (docstatus == 1) -> contributes EGP 100.00
            rt.frappe.session.user = "finance@test.local"
            si.submit()
            rt.frappe.session.user = "owner@test.local"
            _, sub_rows, _, _, sub_summary = rt.report.execute({"contract_type": "Re-measured Unit Price"})
            sub_row = next(r for r in sub_rows if r["certificate_name"] == ipc.name)
            self.assertEqual(sub_row["invoicing_status"], "Invoiced")
            self.assertEqual(sub_row["ar_invoice_total"], Decimal("100.00"))
            sub_cards = {c["label"]: c for c in sub_summary}
            self.assertEqual(sub_cards["Total Invoiced Gross"]["value"], Decimal("100.00"))
            self.assertEqual(sub_cards["Total Open AR Outstanding"]["value"], Decimal("100.00"))

            # Step 3: Cancel Sales Invoice (docstatus == 2) -> drops back to EGP 0.00
            rt.frappe.session.user = "finance@test.local"
            si.ipc_cancellation_reason = "Verify Total Invoiced Gross returns to zero on cancel"
            si.cancel()
            rt.frappe.session.user = "owner@test.local"
            _, can_rows, _, _, can_summary = rt.report.execute({"contract_type": "Re-measured Unit Price"})
            can_row = next(r for r in can_rows if r["certificate_name"] == ipc.name)
            self.assertEqual(can_row["invoicing_status"], "Invoice Cancelled — Re-issue Required")
            can_cards = {c["label"]: c for c in can_summary}
            self.assertEqual(can_cards["Total Invoiced Gross"]["value"], Decimal("0.00"))
            self.assertEqual(can_cards["Total Open AR Outstanding"]["value"], Decimal("0.00"))

            # Step 4: Even if a stale certificate points directly to a cancelled invoice (docstatus == 2), KPI stays 0.00
            rt.env.tables["IPC Calculation"][ipc.name]["linked_sales_invoice"] = si.name
            rt.env.tables["IPC Calculation"][ipc.name]["invoicing_status"] = "Invoiced"
            _, stale_rows, _, _, stale_summary = rt.report.execute(
                {"contract_type": "Re-measured Unit Price"}
            )
            stale_row = next(r for r in stale_rows if r["certificate_name"] == ipc.name)
            self.assertEqual(stale_row["has_reconciliation_mismatch"], 1)
            stale_cards = {c["label"]: c for c in stale_summary}
            self.assertEqual(stale_cards["Total Invoiced Gross"]["value"], Decimal("0.00"))
            self.assertEqual(stale_cards["Total Open AR Outstanding"]["value"], Decimal("0.00"))

    def test_ipc_register_arabic_reconciliation_notes_multiple_tieout_mismatches(self):
        gate_mod = _load_pure_module("check_localization_gates_mod", "scripts/check_localization_gates.py")
        entries, parse_errors = gate_mod.parse_po_file(ROOT / "construction/locale/ar.po")
        self.assertEqual(parse_errors, [])
        ar_catalog = {
            e["msgid"]: e["targets"][0] for e in entries if not e["obsolete"] and e["targets"].get(0)
        }

        with _slice2d_runtime() as rt:
            res = _seed_mansoura_walkthrough_contract(rt)
            ipcc2, si2 = res["ipcc2"], res["si2"]

            for prof in rt.env.tables["Contract Commercial Profile"].values():
                prof["rounding_tolerance"] = "0.05"

            def ar_translate(msg):
                return ar_catalog.get(msg, msg)

            rt.frappe._ = ar_translate
            rt.ipc_bridge._ = ar_translate
            rt.ipc_register._ = ar_translate

            rt.frappe.session.user = "Administrator"
            si_row = rt.env.tables["Sales Invoice"][si2.name]
            si_row["disable_rounded_total"] = 0
            si_row["grand_total"] = "48500.00"
            si_row["net_total"] = "45000.00"
            si_row["total_taxes_and_charges"] = "3500.00"
            si_row["outstanding_amount"] = "48500.00"

            _, rows, _, _, _ = rt.report.execute({})
            r2 = next(r for r in rows if r["certificate_name"] == ipcc2.name)
            self.assertEqual(r2["has_reconciliation_mismatch"], 1)
            self.assertEqual(r2["ar_reconciliation_code"], "mismatch")
            self.assertEqual(
                r2["ar_reconciliation_status"],
                ar_catalog["Mismatch — Invoice / AR Discrepancy"],
            )

            notes = r2["reconciliation_notes"]
            expected_ar_notes = (
                ar_catalog[
                    "IPC Sales Invoice must have disable_rounded_total = 1 so AR posts exact grand_total without rounding drift."
                ],
                ar_catalog[
                    "Sales Invoice grand_total ({0}) diverges from approved IPC Gross Due incl. VAT ({1}) by {2} (tolerance {3})."
                ].format("48500", "47906.25", "593.75", "0.05"),
                ar_catalog[
                    "Sales Invoice net_total ({0}) diverges from ex-VAT certified work base ({1}) by {2} (tolerance {3})."
                ].format("45000", "45625", "-625", "0.05"),
                ar_catalog[
                    "Sales Invoice taxes total ({0}) diverges from approved VAT Added ({1}) by {2} (tolerance {3})."
                ].format("3500", "2281.25", "1218.75", "0.05"),
                ar_catalog[
                    "Reconciled cash due ({0} = grand_total - settlement deductions {1}) diverges from Approved Net Payable ({2}) by {3}."
                ].format("37093.75", "11406.25", "36500", "593.75"),
            )
            for msg in expected_ar_notes:
                self.assertIn(msg, notes)

            for english_fragment in (
                "IPC Sales Invoice must have",
                "diverges from approved IPC Gross Due",
                "diverges from ex-VAT certified work base",
                "diverges from approved VAT Added",
                "Reconciled cash due (",
            ):
                self.assertNotIn(english_fragment, notes)


if __name__ == "__main__":
    unittest.main()
