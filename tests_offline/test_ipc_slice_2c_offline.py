"""Offline end-to-end tests for Phase 2 Slice 2C.

Executes the REAL ``ipc_engine.py``, ``ipc_handoff.py``, ``ipc_service.py``,
``ipc_adjustment_service.py``, ``ipc_workbench.py``, ``ipc_invoice_bridge.py``,
``ipc_print.py``, ``ipc_api.py``, ``boq_permissions.py``, ``file_permissions.py``,
``IPCCalculation``, ``IPCContractCertificate``, ``IPCAdjustment``, and
``ContractCommercialProfile`` against an isolated in-memory Frappe runtime.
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
    "construction.services.ipc_workbench",
    "construction.services.ipc_invoice_bridge",
    "construction.services.ipc_print",
    "construction.api",
    "construction.api.ipc_api",
    "construction.overrides",
    "construction.overrides.boq_permissions",
    "construction.overrides.file_permissions",
    "construction.construction",
    "construction.construction.doctype",
    "construction.construction.doctype.ipc_calculation",
    "construction.construction.doctype.ipc_calculation.ipc_calculation",
    "construction.construction.doctype.ipc_contract_certificate",
    "construction.construction.doctype.ipc_contract_certificate.ipc_contract_certificate",
    "construction.construction.doctype.ipc_adjustment",
    "construction.construction.doctype.ipc_adjustment.ipc_adjustment",
    "construction.construction.doctype.contract_commercial_profile",
    "construction.construction.doctype.contract_commercial_profile.contract_commercial_profile",
    "construction.construction.doctype.advance_recovery_policy",
    "construction.construction.doctype.advance_recovery_policy.advance_recovery_policy",
    "construction.construction.doctype.progress_measurement",
    "construction.construction.doctype.progress_measurement.progress_measurement",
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


class _InMemorySlice2CEnv:
    def __init__(self):
        self.user = "Administrator"
        self.tables: dict[str, dict[str, _DictObj]] = {
            "User": {},
            "Has Role": {},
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
            "Progress Measurement Line": {},
            "Project Location": {},
            "Project Location Audit": {},
            "Location Measurement Policy": {},
            "Location Plan Standard": {},
            "Location Plan Standard Unit": {},
            "Location Unit Exception": {},
            "Location Unit Exception Line": {},
            "Contract Commercial Profile": {},
            "Contract Quantity Tolerance Policy": {},
            "Advance Recovery Policy": {},
            "Retention Policy": {},
            "IPC Calculation": {},
            "IPC Contract Certificate": {},
            "IPC Adjustment": {},
            "Sales Invoice": {},
            "Account": {},
            "IPC Financial Account Profile": {},
            "Payment Entry": {},
            "Journal Entry": {},
            "Payment Ledger Entry": {},
            "Advance Payment Ledger Entry": {},
            "IPC Advance Settlement Evidence": {},
            "Contract Deduction Type": {},
            "Contract Deduction Template": {},
            "Contract Deduction Cutover": {},
            "IPC Negative Supply Carry": {},
            "File": {},
        }
        self._seq: dict[str, int] = {}
        self.flags: dict[str, int | str | None] = {"enable_ipc_certification": 1}
        self._clock = dt_mod.datetime(2026, 4, 1, 9, 0, 0)
        self.controllers: dict[str, type] = {}
        self.sql_log: list[str] = []
        self.boq_lock_calls: list[tuple] = []
        self.denied_read: set[tuple[str, str, str]] = set()
        self.si_hooks: dict[str, object] = {}
        self.allowed_nodes_by_user: dict[str, set[str] | None] = {}
        self.visible_headers_by_user: dict[str, list[str]] = {}
        self.db_query_match_by_user: dict[str, str] = {}
        self.rollbacks = 0
        self.before_commit_callbacks: list = []

    def next_name(self, doctype: str, data: dict) -> str:
        if doctype == "IPC Calculation" and data.get("ipc_number"):
            return data["ipc_number"]
        if doctype == "IPC Contract Certificate" and data.get("certificate_number"):
            return data["certificate_number"]
        n = self._seq.get(doctype, 0) + 1
        self._seq[doctype] = n
        if doctype == "IPC Adjustment":
            hdr = data.get("boq_header") or "HDR"
            return f"IPCA-{hdr}-{n:05d}"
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
    return int(val or 0) if str(val or "").strip().lstrip("-").isdigit() else 0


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


def _enforce_unique_locks(env: _InMemorySlice2CEnv, doctype: str, name: str, stored: dict):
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
            raise RuntimeError(f"MariaDB Duplicate entry '{val}' for unique lock {doctype}.{col}")


def _check_offline_incoming_links(env: _InMemorySlice2CEnv, frappe_mod, target_dt: str, target_name: str):
    if not target_name:
        return
    doctypes_dir = ROOT / "construction/construction/doctype"
    all_schemas: dict[str, dict] = {}
    for schema_path in sorted(doctypes_dir.glob("*/*.json")):
        data = json.loads(schema_path.read_text(encoding="utf-8"))
        all_schemas[data["name"]] = data

    for schema in all_schemas.values():
        link_fields = [
            f["fieldname"]
            for f in schema.get("fields", [])
            if f.get("fieldtype") == "Link" and f.get("options") == target_dt
        ]
        if not link_fields:
            continue
        if schema.get("istable"):
            child_dt = schema["name"]
            for parent_dt, parent_schema in all_schemas.items():
                table_fields = [
                    tf["fieldname"]
                    for tf in parent_schema.get("fields", [])
                    if tf.get("fieldtype") in ("Table", "Table MultiSelect") and tf.get("options") == child_dt
                ]
                for p_row in env.tables.get(parent_dt, {}).values():
                    if _cint_safe(p_row.get("docstatus")) == 2:
                        continue
                    for tf_name in table_fields:
                        for c_row in p_row.get(tf_name) or ():
                            for lf in link_fields:
                                if c_row.get(lf) == target_name:
                                    raise frappe_mod.LinkExistsError(
                                        f"Cannot delete {target_dt} {target_name}: linked in {parent_dt}"
                                    )
        else:
            parent_dt = schema["name"]
            for p_row in env.tables.get(parent_dt, {}).values():
                if _cint_safe(p_row.get("docstatus")) == 2:
                    continue
                for lf in link_fields:
                    if p_row.get(lf) == target_name:
                        raise frappe_mod.LinkExistsError(
                            f"Cannot delete {target_dt} {target_name}: linked in {parent_dt}"
                        )


def _build_mem_document_class(env: _InMemorySlice2CEnv, frappe_mod):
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
            ctrl = env.controllers.get(dt)
            if ctrl is not None and hasattr(ctrl, "on_trash"):
                ctrl.on_trash(self)
            if dt == "Sales Invoice" and env.si_hooks.get("on_trash"):
                env.si_hooks["on_trash"](self)
            _check_offline_incoming_links(env, frappe_mod, dt, name)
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


def _make_frappe_runtime(env: _InMemorySlice2CEnv):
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

    class LinkExistsError(Exception):
        pass

    class QueryTimeoutError(Exception):
        pass

    class QueryDeadlockError(Exception):
        pass

    frappe_mod.PermissionError = PermissionError
    frappe_mod.ValidationError = ValidationError
    frappe_mod.DoesNotExistError = DoesNotExistError
    frappe_mod.LinkExistsError = LinkExistsError
    frappe_mod.QueryTimeoutError = QueryTimeoutError
    frappe_mod.QueryDeadlockError = QueryDeadlockError
    frappe_mod._ = lambda msg: msg
    frappe_mod.whitelist = lambda *a, **kw: lambda fn: fn
    frappe_mod.session = types.SimpleNamespace(user="Administrator")
    frappe_mod.form_dict = _DictObj()

    def _throw(msg, exc=None):
        raise (exc or ValidationError)(msg)

    frappe_mod.throw = _throw

    def _cint(val) -> int:
        if val in (None, "", False):
            return 0
        if isinstance(val, bool):
            return 1 if val else 0
        return int(Decimal(str(val))) if isinstance(val, str) and "." in val else int(val)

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
        s = str(val).strip().replace("T", " ")
        return dt_mod.datetime.fromisoformat(s)

    frappe_utils.cint = _cint
    frappe_utils.flt = lambda val, precision=None: float(Decimal(str(val or 0)))
    frappe_utils.getdate = _getdate
    frappe_utils.get_datetime = _get_datetime
    frappe_utils.add_days = lambda val, days: _getdate(val) + dt_mod.timedelta(days=int(days))
    frappe_utils.get_system_timezone = lambda: "UTC"
    frappe_utils.now_datetime = env.now_datetime_val
    frappe_utils.nowdate = lambda: env.now_datetime_val().date().isoformat()
    frappe_utils.now = env.now_datetime_val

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
                rows.sort(key=lambda r: (_cint(r.get("sequence_no")), r.get("name") or ""), reverse=rev)
            elif "creation" in ob:
                rows.sort(key=lambda r: (str(r.get("creation") or ""), r.get("name") or ""), reverse=rev)
        if pluck:
            return [r.get(pluck) for r in rows]
        if fields:
            return [_DictObj({f: r.get(f) for f in fields}) for r in rows]
        return rows

    def get_list(doctype, filters=None, pluck=None, fields=None, user=None, **kwargs):
        u = user or frappe_mod.session.user
        if doctype == "BOQ Header" and u in env.visible_headers_by_user:
            names = list(env.visible_headers_by_user[u])
            if pluck == "name":
                return names
            return [_DictObj({"name": n}) for n in names]
        return get_all(doctype, filters=filters, pluck=pluck, fields=fields, **kwargs)

    def get_roles(user=None):
        u = user or frappe_mod.session.user
        return [
            r.get("role")
            for r in env.tables["Has Role"].values()
            if r.get("parent") == u and r.get("parenttype") == "User"
        ]

    def has_permission(doctype, ptype="read", doc=None, user=None, throw=False):
        u = user or frappe_mod.session.user
        doc_name = doc.get("name") if hasattr(doc, "get") else (doc if isinstance(doc, str) else "")
        denied = (u, doctype, doc_name) in env.denied_read
        if denied:
            if throw:
                raise PermissionError(f"User {u} lacks {ptype} permission on {doctype} {doc_name}")
            return False
        return True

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

    def db_get_value(doctype, filters, fieldname="name", as_dict=False, for_update=False, **kwargs):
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
        env.sql_log.append(q)

        child_parent = {
            "Sales Invoice IPC Summary": ("Sales Invoice", "ipc_summary"),
            "Sales Invoice Advance": ("Sales Invoice", "advances"),
            "Payment Entry Reference": ("Payment Entry", "references"),
            "Payment Entry Deduction": ("Payment Entry", "deductions"),
            "Journal Entry Account": ("Journal Entry", "accounts"),
        }
        for child_doctype, (parent_doctype, table_field) in child_parent.items():
            if f"FROM `tab{child_doctype}`" in q:
                parent = env.tables.get(parent_doctype, {}).get(params[0])
                rows = [copy.deepcopy(r) for r in (parent.get(table_field) or ())] if parent else []
                return [_DictObj(r) for r in rows] if as_dict else rows

        if "FROM `tabPayment Ledger Entry` ple" in q:
            company = params[0]
            by_voucher = "ple.voucher_type = %s" in q and "ple.voucher_no = %s" in q
            voucher_type = params[1] if by_voucher else None
            voucher_no = params[2] if by_voucher else None
            invoice_name = None if by_voucher else params[1]
            rows = []
            for row in env.tables.get("Payment Ledger Entry", {}).values():
                if row.get("company") != company:
                    continue
                if (row.get("against_voucher_type") or "") != "Sales Invoice":
                    continue
                if invoice_name and (row.get("against_voucher_no") or "") != invoice_name:
                    continue
                if "ple.delinked = 0" in q and _cint(row.get("delinked")) != 0:
                    continue
                if (row.get("voucher_type") or "") not in ("Payment Entry", "Journal Entry"):
                    continue
                if voucher_type and row.get("voucher_type") != voucher_type:
                    continue
                if voucher_no and row.get("voucher_no") != voucher_no:
                    continue
                rows.append(_DictObj(copy.deepcopy(row)))
            rows.sort(key=lambda r: (str(r.get("voucher_type")), str(r.get("voucher_no"))))
            return rows if as_dict else [tuple(r.values()) for r in rows]

        if "FROM `tabAdvance Payment Ledger Entry` aple" in q:
            company = params[0]
            by_voucher = "aple.voucher_type = %s" in q and "aple.voucher_no = %s" in q
            voucher_type = params[1] if by_voucher else None
            voucher_no = params[2] if by_voucher else None
            invoice_name = params[1] if not by_voucher else None
            rows = []
            for row in env.tables.get("Advance Payment Ledger Entry", {}).values():
                if row.get("company") != company:
                    continue
                if "aple.delinked = 0" in q and _cint(row.get("delinked")) != 0:
                    continue
                if by_voucher:
                    if row.get("voucher_type") != voucher_type or row.get("voucher_no") != voucher_no:
                        continue
                elif (row.get("against_voucher_no") or "") != invoice_name:
                    continue
                if not by_voucher and (row.get("against_voucher_type") or "") != "Sales Invoice":
                    continue
                rows.append(_DictObj(copy.deepcopy(row)))
            rows.sort(key=lambda r: (str(r.get("voucher_type")), str(r.get("voucher_no"))))
            return rows if as_dict else [tuple(r.values()) for r in rows]

        if "FROM `tabLocation Measurement Policy`" in q:
            rows = [
                copy.deepcopy(r)
                for r in env.tables.get("Location Measurement Policy", {}).values()
                if (str(r.get("boq_header") or "") == str(params[0]))
            ]
            rows.sort(key=lambda r: str(r.get("name") or ""))
            if "`name` = %s" in q and len(params) > 1:
                rows = [r for r in rows if r.get("name") == params[1]]
            return [_DictObj(r) for r in rows] if as_dict else rows
        if "FROM `tabLocation Plan Standard`" in q:
            rows = [
                copy.deepcopy(r)
                for r in env.tables.get("Location Plan Standard", {}).values()
                if str(r.get("boq_header") or "") == str(params[0])
            ]
            rows.sort(key=lambda r: str(r.get("name") or ""))
            return [_DictObj(r) for r in rows] if as_dict else rows
        if "FROM `tabLocation Unit Exception`" in q:
            rows = [
                copy.deepcopy(r)
                for r in env.tables.get("Location Unit Exception", {}).values()
                if str(r.get("boq_header") or "") == str(params[0])
            ]
            rows.sort(key=lambda r: str(r.get("name") or ""))
            return [_DictObj(r) for r in rows] if as_dict else rows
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
            if "SELECT name FROM" in q or "SELECT `name` FROM" in q:
                rows = [_DictObj({"name": it["name"]}) for it in rows]
            return [_DictObj(r) for r in rows] if as_dict else rows
        if "FROM `tabBOQ Item Stage`" in q:
            hdr = params[0]
            item_ids = set(params[1]) if len(params) > 1 and isinstance(params[1], list | tuple) else None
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
                if st.get("boq_header") == hdr and (item_ids is None or st.get("boq_item") in item_ids)
            ]
            if "SELECT name, boq_item FROM" in q or "SELECT `name`, `boq_item` FROM" in q:
                rows = [_DictObj({"name": r["name"], "boq_item": r["boq_item"]}) for r in rows]
            rows.sort(key=lambda r: (r.get("boq_item") or "", r.get("stage_code") or "", r["name"]))
            return rows
        if "FROM `tabBOQ Quantity Revision`" in q:
            hdr = params[0]
            item_ids = set(params[1]) if len(params) > 1 and isinstance(params[1], list | tuple) else None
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
        if "FROM `tabPayment Entry` pe" in q and "`tabPayment Entry Reference` ref" in q:
            invoice_name = params[0]
            rows = []
            for pe in env.tables.get("Payment Entry", {}).values():
                if _cint(pe.get("docstatus")) != 1:
                    continue
                for ref in pe.get("references") or ():
                    if (ref.get("reference_doctype") or "") == "Sales Invoice" and (
                        ref.get("reference_name") or ""
                    ) == invoice_name:
                        rows.append(_DictObj({"name": pe["name"]}))
                        break
            return rows
        if "FROM `tabJournal Entry` je" in q and "`tabJournal Entry Account` acc" in q:
            invoice_name = params[0]
            rows = []
            for je in env.tables.get("Journal Entry", {}).values():
                if _cint(je.get("docstatus")) != 1:
                    continue
                for account in je.get("accounts") or ():
                    if (account.get("reference_type") or "") == "Sales Invoice" and (
                        account.get("reference_name") or ""
                    ) == invoice_name:
                        rows.append(_DictObj({"name": je["name"]}))
                        break
            return rows
        if "FROM `tabProgress Measurement Line` line" in q:
            hdr = params[0]
            rows = []
            only_unit_history = "line.`project_location` IS NOT NULL" in q
            for pm in env.tables["Progress Measurement"].values():
                if pm.get("boq_header") != hdr or pm.get("status") != "Accepted":
                    continue
                for idx, line in enumerate(pm.get("lines") or (), start=1):
                    project_location = str(line.get("project_location") or "").strip()
                    if only_unit_history and not project_location:
                        continue
                    rows.append(
                        _DictObj(
                            {
                                "name": line.get("name") or f"{pm['name']}-L{idx}",
                                "line_name": line.get("name") or f"{pm['name']}-L{idx}",
                                "parent": pm["name"],
                                "parenttype": "Progress Measurement",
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
                                "retention_is_explicit": line.get("retention_is_explicit", 0),
                                "retention_note_ref": line.get("retention_note_ref"),
                                "reference_rate": line.get("reference_rate"),
                                "reference_rate_is_explicit": line.get("reference_rate_is_explicit", 0),
                                "project_location": project_location or None,
                                "measurement_policy_version": line.get("measurement_policy_version") or 0,
                                "basis_qty_snapshot": line.get("basis_qty_snapshot"),
                                "entry_mode": line.get("entry_mode") or "Incremental",
                                "is_explicit_zero": line.get("is_explicit_zero", 0),
                                "entered_value_raw": line.get("entered_value_raw"),
                            }
                        )
                    )
            if only_unit_history:
                return rows[:1]
            rows.sort(
                key=lambda r: (
                    str(r.get("period_cutoff_date") or ""),
                    str(r.get("measurement_date") or ""),
                    str(r.get("qs_accepted_on") or r.get("imported_on") or r.get("pm_creation") or ""),
                    r["pm_name"],
                    _cint(r.get("idx")),
                )
            )
            return rows
        if "FOR UPDATE NOWAIT" in q and q.startswith("SELECT name FROM `tabPayment Entry`"):
            r = env.tables["Payment Entry"].get(params[0])
            row = _DictObj({"name": r["name"]}) if r else None
            return ([row] if as_dict else [(row["name"],)]) if row else []
        if "FOR UPDATE NOWAIT" in q and q.startswith("SELECT name FROM `tabJournal Entry`"):
            r = env.tables["Journal Entry"].get(params[0])
            row = _DictObj({"name": r["name"]}) if r else None
            return ([row] if as_dict else [(row["name"],)]) if row else []
        if "FOR UPDATE NOWAIT" in q and "FROM `tabSales Invoice`" in q:
            r = env.tables["Sales Invoice"].get(params[0])
            if not r:
                return []
            row = _DictObj({"name": r["name"]})
            return [row] if as_dict else [(row["name"],)]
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
                    key=lambda r: (_cint(r.get("sequence_no")), str(r.get("creation") or "")), reverse=True
                )
                rows = rows[:1]
            else:
                rows.sort(key=lambda r: (_cint(r.get("sequence_no")), r.get("name")))
            return rows
        if "FROM `tabIPC Calculation`" in q:
            hdr = params[0]
            rows = [
                copy.deepcopy(r) for r in env.tables["IPC Calculation"].values() if r.get("boq_header") == hdr
            ]
            if "status IN ('Opening Locked', 'Commercial Approved')" in q:
                rows = [r for r in rows if r.get("status") in ("Opening Locked", "Commercial Approved")]
                rows.sort(
                    key=lambda r: (_cint(r.get("sequence_no")), str(r.get("creation") or "")), reverse=True
                )
                rows = rows[:1]
            else:
                rows.sort(key=lambda r: (_cint(r.get("sequence_no")), r.get("name")))
            return rows
        if q.startswith("SELECT `name` FROM `tab") and "FOR UPDATE NOWAIT" in q:
            doctype = q.split("FROM `tab", 1)[1].split("`", 1)[0]
            r = env.tables.get(doctype, {}).get(params[0])
            if not r:
                return []
            row = _DictObj({"name": r["name"]})
            return [row] if as_dict else [(row["name"],)]
        if (
            q.startswith("SELECT `name` FROM `tabContract Bank Guarantee`")
            and "`bank_credit_facility` = %s" in q
        ):
            rows = sorted(
                [
                    _DictObj({"name": r["name"]})
                    for r in env.tables.get("Contract Bank Guarantee", {}).values()
                    if r.get("bank_credit_facility") == params[0]
                ],
                key=lambda r: r.get("name") or "",
            )
            return rows if as_dict else [(r["name"],) for r in rows]
        if q.startswith("SELECT") and "FROM `tabContract LG Amendment`" in q:
            rows = sorted(
                [copy.deepcopy(r) for r in env.tables.get("Contract LG Amendment", {}).values()],
                key=lambda r: (str(r.get("creation") or ""), r.get("name") or ""),
            )
            if "WHERE `guarantee` = %s" in q:
                rows = [r for r in rows if r.get("guarantee") == params[0]]
            return [_DictObj(r) for r in rows] if as_dict else [tuple(r.values()) for r in rows]
        if q.startswith("SELECT") and "FROM `tabContract LG Reduction Request`" in q:
            rows = sorted(
                [copy.deepcopy(r) for r in env.tables.get("Contract LG Reduction Request", {}).values()],
                key=lambda r: (str(r.get("creation") or ""), r.get("name") or ""),
            )
            if "WHERE `guarantee` = %s" in q:
                rows = [r for r in rows if r.get("guarantee") == params[0]]
            return [_DictObj(r) for r in rows] if as_dict else [tuple(r.values()) for r in rows]
        raise AssertionError(f"Unexpected SQL in Slice 2C offline test: {q}")

    frappe_mod.get_doc = get_doc
    frappe_mod.get_all = get_all
    frappe_mod.get_list = get_list
    frappe_mod.get_roles = get_roles
    frappe_mod.has_permission = has_permission

    def db_rollback():
        env.rollbacks += 1

    frappe_mod.db = types.SimpleNamespace(
        exists=db_exists,
        get_value=db_get_value,
        set_value=db_set_value,
        sql=db_sql,
        rollback=db_rollback,
        before_commit=types.SimpleNamespace(add=env.before_commit_callbacks.append),
        escape=lambda v: "'" + str(v).replace("'", "''") + "'",
        table_exists=lambda dt: dt in env.tables,
        has_column=lambda dt, col: dt in ("Progress Measurement Line", "Contract Commercial Profile"),
    )
    return frappe_mod, frappe_utils, frappe_model, frappe_model_doc, frappe_model_dbq


@contextlib.contextmanager
def _slice2c_runtime():
    env = _InMemorySlice2CEnv()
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
    tx_stub.lock_boq_header = lambda boq_header, before_insert=False: env.boq_lock_calls.append(
        (boq_header, before_insert)
    )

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

    services_pkg = _pkg("construction.services")
    services_pkg.boq_operational = boq_op_stub
    services_pkg.progress_measurement = pm_stub
    services_pkg.boq_transactions = tx_stub
    services_pkg.feature_flags = ff_stub
    services_pkg.quantity_revisions = qr_stub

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
            "construction.api": _pkg("construction.api"),
            "construction.overrides": _pkg("construction.overrides"),
            "construction.construction": _pkg("construction.construction"),
            "construction.construction.doctype": _pkg("construction.construction.doctype"),
            "construction.construction.doctype.ipc_calculation": _pkg(
                "construction.construction.doctype.ipc_calculation"
            ),
            "construction.construction.doctype.ipc_contract_certificate": _pkg(
                "construction.construction.doctype.ipc_contract_certificate"
            ),
            "construction.construction.doctype.ipc_adjustment": _pkg(
                "construction.construction.doctype.ipc_adjustment"
            ),
            "construction.construction.doctype.contract_commercial_profile": _pkg(
                "construction.construction.doctype.contract_commercial_profile"
            ),
            "construction.construction.doctype.advance_recovery_policy": _pkg(
                "construction.construction.doctype.advance_recovery_policy"
            ),
            "construction.construction.doctype.progress_measurement": _pkg(
                "construction.construction.doctype.progress_measurement"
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

        eng_mod = _load_pure_module("construction.services.ipc_engine", "construction/services/ipc_engine.py")
        sys.modules["construction.services.ipc_engine"] = eng_mod
        services_pkg.ipc_engine = eng_mod

        ded_mod = _load_pure_module(
            "construction.services.ipc_deductions", "construction/services/ipc_deductions.py"
        )
        sys.modules["construction.services.ipc_deductions"] = ded_mod
        services_pkg.ipc_deductions = ded_mod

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

        wb_mod = _load_pure_module(
            "construction.services.ipc_workbench", "construction/services/ipc_workbench.py"
        )
        sys.modules["construction.services.ipc_workbench"] = wb_mod
        services_pkg.ipc_workbench = wb_mod

        bridge_mod = _load_pure_module(
            "construction.services.ipc_invoice_bridge", "construction/services/ipc_invoice_bridge.py"
        )
        sys.modules["construction.services.ipc_invoice_bridge"] = bridge_mod
        services_pkg.ipc_invoice_bridge = bridge_mod

        api_mod = _load_pure_module("construction.api.ipc_api", "construction/api/ipc_api.py")
        sys.modules["construction.api.ipc_api"] = api_mod

        boq_perm_mod = _load_pure_module(
            "construction.overrides.boq_permissions", "construction/overrides/boq_permissions.py"
        )
        sys.modules["construction.overrides.boq_permissions"] = boq_perm_mod

        file_perm_mod = _load_pure_module(
            "construction.overrides.file_permissions", "construction/overrides/file_permissions.py"
        )
        sys.modules["construction.overrides.file_permissions"] = file_perm_mod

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

        adj_ctrl = _load_pure_module(
            "construction.construction.doctype.ipc_adjustment.ipc_adjustment",
            "construction/construction/doctype/ipc_adjustment/ipc_adjustment.py",
        )
        sys.modules["construction.construction.doctype.ipc_adjustment.ipc_adjustment"] = adj_ctrl
        env.controllers["IPC Adjustment"] = adj_ctrl.IPCAdjustment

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

        cut_ctrl = _load_pure_module(
            "construction.construction.doctype.contract_deduction_cutover.contract_deduction_cutover",
            "construction/construction/doctype/contract_deduction_cutover/contract_deduction_cutover.py",
        )
        sys.modules[
            "construction.construction.doctype.contract_deduction_cutover.contract_deduction_cutover"
        ] = cut_ctrl
        env.controllers["Contract Deduction Cutover"] = cut_ctrl.ContractDeductionCutover

        carry_ctrl = _load_pure_module(
            "construction.construction.doctype.ipc_negative_supply_carry.ipc_negative_supply_carry",
            "construction/construction/doctype/ipc_negative_supply_carry/ipc_negative_supply_carry.py",
        )
        sys.modules[
            "construction.construction.doctype.ipc_negative_supply_carry.ipc_negative_supply_carry"
        ] = carry_ctrl
        env.controllers["IPC Negative Supply Carry"] = carry_ctrl.IPCNegativeSupplyCarry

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
            ipc_deductions=ded_mod,
            ipc_service=svc_mod,
            ipc_adjustment_service=adj_svc_mod,
            ipc_workbench=wb_mod,
            ipc_bridge=bridge_mod,
            ipc_print=print_mod,
            ipc_api=api_mod,
            boq_permissions=boq_perm_mod,
            file_permissions=file_perm_mod,
        )
    finally:
        for mod_name in _STUB_MODULE_NAMES:
            sys.modules.pop(mod_name, None)


def _verify_finance(rt, doctype: str, name: str):
    previous = rt.frappe.session.user
    rt.frappe.session.user = "finance@test.local"
    try:
        return rt.ipc_service.verify_ipc_finance(doctype, name)
    finally:
        rt.frappe.session.user = previous


def _seed_roles_and_master(env: _InMemorySlice2CEnv):
    env.add_user("qs@test.local", ["QS Engineer"], full_name="Omar QS")
    env.add_user("pm@test.local", ["Project Manager"], full_name="Youssef PM")
    env.add_user("finance@test.local", ["Accountant"], full_name="Heba Accountant")
    env.add_user("mgr@test.local", ["Accounts Manager"], full_name="Mona Accounts Mgr")
    env.add_user("comm@test.local", ["Contracts Manager"], full_name="Karim Contracts")
    env.add_user("owner@test.local", ["Construction Owner"], full_name="Tarek Owner")

    env.insert_raw(
        "Company",
        {
            "name": "NM Contracting",
            "company_name_ar": "شركة المقاولات",
            "default_currency": "EGP",
            "reconciliation_takes_effect_on": "Oldest Of Invoice Or Advance",
            "book_advance_payments_in_separate_party_account": 0,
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
            "project_name": "New Mansoura",
            "project_name_ar": "المنصورة الجديدة",
        },
    )
    env.insert_raw("UOM", {"name": "m3", "uom_name_ar": "م3"})


def _seed_standalone_boq_and_ipc1(rt, *, negative_ipc_invoicing_enabled: int = 0) -> dict:
    env = rt.env
    svc = rt.ipc_service
    _seed_roles_and_master(env)

    env.insert_raw(
        "BOQ Header",
        {
            "name": "BOQ-ST",
            "title": "Standalone Villa Works",
            "project": "PROJ-NM",
            "status": "Locked",
        },
    )
    env.insert_raw(
        "BOQ Structure",
        {"name": "STR-ST-1", "boq_header": "BOQ-ST", "wbs_code": "1.1", "title": "Concrete"},
    )
    env.insert_raw(
        "BOQ Item",
        {
            "name": "ITEM-ST-1",
            "boq_header": "BOQ-ST",
            "structure": "STR-ST-1",
            "unit": "m3",
            "quantity": "100",
            "original_qty": "100",
            "contract_unit_price": "1000",
            "factor": "1",
            "is_variation_item": 0,
            "quantity_certified": "0",
        },
    )
    env.insert_raw(
        "Advance Recovery Policy",
        {
            "name": "ADV-ST",
            "project": "PROJ-NM",
            "boq_header": "BOQ-ST",
            "commercial_profile": "PROF-ST",
            "original_advance_amount": "15000.00",
            "opening_recovered_amount": "0.00",
            "remaining_advance_balance": "15000.00",
            "recovery_percentage": "15",
        },
    )
    env.insert_raw(
        "Retention Policy",
        {
            "name": "RET-INIT-ST",
            "project": "PROJ-NM",
            "boq_header": "BOQ-ST",
            "commercial_profile": "PROF-ST",
            "retention_type": "Initial Retention",
            "percentage": "5",
            "cumulative_balance": "0.00",
        },
    )
    env.insert_raw(
        "Retention Policy",
        {
            "name": "RET-FINAL-ST",
            "project": "PROJ-NM",
            "boq_header": "BOQ-ST",
            "commercial_profile": "PROF-ST",
            "retention_type": "Final Retention",
            "percentage": "5",
            "cumulative_balance": "0.00",
        },
    )
    env.insert_raw(
        "Contract Commercial Profile",
        {
            "name": "PROF-ST",
            "boq_header": "BOQ-ST",
            "project": "PROJ-NM",
            "contract_reference": "CTR-ST-01",
            "company": "NM Contracting",
            "customer": "NUCA Client",
            "currency": "EGP",
            "deduction_mode": "weighted",
            "prices_include_vat": 0,
            "vat_rate_pct": "14",
            "vat_withholding_applies": 1,
            "vat_regime": "Law 157/2025 Existing (36% x 14%)",
            "vat_withholding_regime": "Government Direct Remittance (20% of VAT)",
            "negative_ipc_invoicing_enabled": negative_ipc_invoicing_enabled,
            "advance_recovery_policy_reference": "ADV-ST",
            "initial_retention_policy_reference": "RET-INIT-ST",
            "final_retention_policy_reference": "RET-FINAL-ST",
            "ipc_numbering_policy": "IPC-{boq_header}-{###}",
            "rounding_precision": 2,
            "rounding_mode": "ROUND_HALF_UP",
            "rounding_tolerance": "0.01",
            "approval_state": "Active",
        },
    )

    rt.frappe.session.user = "qs@test.local"
    ipc0 = svc.create_opening_baseline_ipc(
        "BOQ-ST",
        "2026-01-01",
        items_payload=[{"boq_item": "ITEM-ST-1", "current_certified_cum_qty": 10}],
    )
    assert Decimal(str(ipc0.items[0].system_calculated_qty)) == Decimal("10")
    assert Decimal(str(ipc0.items[0].owner_certified_qty)) == Decimal("10")
    assert Decimal(str(ipc0.items[0].approved_qty)) == Decimal("10")
    assert Decimal(str(ipc0.items[0].variance_owner_system_qty)) == Decimal("0")
    env.add_private_pdf("IPC Calculation", ipc0.name, "open.pdf", b"%PDF-1.4\nopen")
    rt.frappe.session.user = "finance@test.local"
    svc.verify_opening_baseline_finance(ipc0.name)
    rt.frappe.session.user = "comm@test.local"
    ipc0 = svc.lock_opening_baseline_ipc(ipc0.name)

    # Opening measurement matching IPC-000 baseline (10 m3), then Period 1 (+20 m3 -> cum 30 m3)
    env.insert_raw(
        "Progress Measurement",
        {
            "name": "PM-ST-0",
            "boq_header": "BOQ-ST",
            "project": "PROJ-NM",
            "status": "Accepted",
            "measurement_type": "Opening Measurement",
            "measurement_date": "2026-01-01",
            "period_cutoff_date": "2026-01-01",
            "qs_accepted_on": "2026-01-01 10:00:00",
            "is_system_opening": 1,
            "lines": [
                {
                    "name": "PM-ST-0-L1",
                    "boq_item": "ITEM-ST-1",
                    "period_qty_delta": "10",
                    "location_ref": "Zone A",
                }
            ],
        },
    )
    env.insert_raw(
        "Progress Measurement",
        {
            "name": "PM-ST-1",
            "boq_header": "BOQ-ST",
            "project": "PROJ-NM",
            "status": "Accepted",
            "measurement_type": "Period Measurement",
            "measurement_date": "2026-02-15",
            "period_cutoff_date": "2026-02-28",
            "qs_accepted_on": "2026-02-20 10:00:00",
            "lines": [
                {
                    "name": "PM-ST-1-L1",
                    "boq_item": "ITEM-ST-1",
                    "period_qty_delta": "20",
                    "location_ref": "Zone A",
                }
            ],
        },
    )
    rt.frappe.session.user = "qs@test.local"
    ipc1 = svc.prepare_ipc_calculation("BOQ-ST", "2026-01-02", "2026-02-28", cutoff_date="2026-02-28")
    env.add_private_pdf("IPC Calculation", ipc1.name, "ipc1.pdf", b"%PDF-1.4\nipc1")
    svc.submit_ipc_for_certification(ipc1.name)
    _verify_finance(rt, "IPC Calculation", ipc1.name)
    rt.frappe.session.user = "pm@test.local"
    _verify_finance(rt, "IPC Calculation", ipc1.name)
    svc.record_consultant_certification(
        ipc1.name,
        owner_ipc_reference="OWN-ST-1",
        owner_ipc_document="/private/files/ipc1.pdf",
        consultant_certified_date="2026-03-02",
        summary_overrides=[
            {
                "component_type": "VAT Added",
                "owner_certified_amount": "1008.00",
                "approved_amount": "1008.00",
            },
            {
                "component_type": "VAT Withheld",
                "owner_certified_amount": "201.60",
                "approved_amount": "201.60",
            },
            {
                "component_type": "Tax Withholding",
                "owner_certified_amount": "200.00",
                "approved_amount": "200.00",
            },
            {
                "component_type": "Advance Recovery",
                "owner_certified_amount": "3000.00",
                "approved_amount": "3000.00",
            },
            {
                "component_type": "Initial Retention",
                "owner_certified_amount": "1000.00",
                "approved_amount": "1000.00",
            },
        ],
        net_override_reason_code="CONTRACT_DEDUCTIONS",
        net_override_reason="Apply Regime B VAT, WHT, advance recovery & retention",
    )
    rt.frappe.session.user = "comm@test.local"
    _verify_finance(rt, "IPC Calculation", ipc1.name)
    ipc1 = svc.approve_ipc_commercial(ipc1.name)
    return {"ipc0": ipc0, "ipc1": ipc1}


def _seed_contract_boq_and_ipcc1(rt) -> dict:
    env = rt.env
    svc = rt.ipc_service
    _seed_roles_and_master(env)

    for hdr, struct_id, item_id, qty, rate in (
        ("BOQ-SA", "STR-SA-1", "ITEM-SA-1", "100", "1000"),
        ("BOQ-TA", "STR-TA-1", "ITEM-TA-1", "50", "500"),
    ):
        env.insert_raw(
            "BOQ Header",
            {"name": hdr, "title": f"Title {hdr}", "project": "PROJ-NM", "status": "Locked"},
        )
        env.insert_raw(
            "BOQ Structure",
            {"name": struct_id, "boq_header": hdr, "wbs_code": "1.1", "title": f"Struct {hdr}"},
        )
        env.insert_raw(
            "BOQ Item",
            {
                "name": item_id,
                "boq_header": hdr,
                "structure": struct_id,
                "unit": "m3",
                "quantity": qty,
                "original_qty": qty,
                "contract_unit_price": rate,
                "factor": "1",
                "is_variation_item": 0,
                "quantity_certified": "0",
            },
        )

    env.insert_raw(
        "Advance Recovery Policy",
        {
            "name": "ADV-CT",
            "project": "PROJ-NM",
            "boq_header": "BOQ-SA",
            "commercial_profile": "PROF-SA",
            "contract_reference": "CTR-NM",
            "original_advance_amount": "20000.00",
            "opening_recovered_amount": "0.00",
            "remaining_advance_balance": "20000.00",
            "recovery_percentage": "15",
        },
    )
    env.insert_raw(
        "Retention Policy",
        {
            "name": "RET-INIT-CT",
            "project": "PROJ-NM",
            "boq_header": "BOQ-SA",
            "commercial_profile": "PROF-SA",
            "contract_reference": "CTR-NM",
            "retention_type": "Initial Retention",
            "percentage": "5",
            "cumulative_balance": "0.00",
        },
    )
    env.insert_raw(
        "Retention Policy",
        {
            "name": "RET-FINAL-CT",
            "project": "PROJ-NM",
            "boq_header": "BOQ-SA",
            "commercial_profile": "PROF-SA",
            "contract_reference": "CTR-NM",
            "retention_type": "Final Retention",
            "percentage": "5",
            "cumulative_balance": "0.00",
        },
    )
    for prof_name, hdr in (("PROF-SA", "BOQ-SA"), ("PROF-TA", "BOQ-TA")):
        env.insert_raw(
            "Contract Commercial Profile",
            {
                "name": prof_name,
                "boq_header": hdr,
                "project": "PROJ-NM",
                "contract_reference": "CTR-NM",
                "company": "NM Contracting",
                "customer": "NUCA Client",
                "currency": "EGP",
                "deduction_mode": "weighted",
                "prices_include_vat": 0,
                "vat_rate_pct": "5",
                "vat_withholding_applies": 1,
                "vat_regime": "Historical 5% Schedule Tax",
                "vat_withholding_regime": "Full Employer Withholding (100%)",
                "negative_ipc_invoicing_enabled": 0,
                "advance_recovery_policy_reference": "ADV-CT",
                "initial_retention_policy_reference": "RET-INIT-CT",
                "final_retention_policy_reference": "RET-FINAL-CT",
                "ipc_numbering_policy": "IPC-{boq_header}-{###}",
                "rounding_precision": 2,
                "rounding_mode": "ROUND_HALF_UP",
                "rounding_tolerance": "0.01",
                "approval_state": "Active",
            },
        )

    rt.frappe.session.user = "qs@test.local"
    ipcc0 = svc.create_contract_opening_certificate(
        ["BOQ-SA", "BOQ-TA"],
        "2026-01-01",
        lead_boq_header="BOQ-SA",
        contract_reference="CTR-NM",
        items_payload_by_header={
            "BOQ-SA": [{"boq_item": "ITEM-SA-1", "current_certified_cum_qty": 10}],
            "BOQ-TA": [{"boq_item": "ITEM-TA-1", "current_certified_cum_qty": 5}],
        },
    )
    env.add_private_pdf("IPC Contract Certificate", ipcc0.name, "open_ct.pdf", b"%PDF-1.4\nopenct")
    rt.frappe.session.user = "finance@test.local"
    svc.verify_contract_certificate_finance(ipcc0.name)
    rt.frappe.session.user = "comm@test.local"
    ipcc0 = svc.lock_contract_opening_certificate(ipcc0.name)

    env.insert_raw(
        "Progress Measurement",
        {
            "name": "PM-SA-0",
            "boq_header": "BOQ-SA",
            "project": "PROJ-NM",
            "status": "Accepted",
            "measurement_type": "Opening Measurement",
            "measurement_date": "2026-01-01",
            "period_cutoff_date": "2026-01-01",
            "qs_accepted_on": "2026-01-01 10:00:00",
            "is_system_opening": 1,
            "lines": [{"name": "LSA0", "boq_item": "ITEM-SA-1", "period_qty_delta": "10"}],
        },
    )
    env.insert_raw(
        "Progress Measurement",
        {
            "name": "PM-TA-0",
            "boq_header": "BOQ-TA",
            "project": "PROJ-NM",
            "status": "Accepted",
            "measurement_type": "Opening Measurement",
            "measurement_date": "2026-01-01",
            "period_cutoff_date": "2026-01-01",
            "qs_accepted_on": "2026-01-01 10:00:00",
            "is_system_opening": 1,
            "lines": [{"name": "LTA0", "boq_item": "ITEM-TA-1", "period_qty_delta": "5"}],
        },
    )
    env.insert_raw(
        "Progress Measurement",
        {
            "name": "PM-SA-1",
            "boq_header": "BOQ-SA",
            "project": "PROJ-NM",
            "status": "Accepted",
            "measurement_type": "Period Measurement",
            "measurement_date": "2026-02-15",
            "period_cutoff_date": "2026-02-28",
            "qs_accepted_on": "2026-02-20 10:00:00",
            "lines": [{"name": "LSA1", "boq_item": "ITEM-SA-1", "period_qty_delta": "20"}],
        },
    )
    env.insert_raw(
        "Progress Measurement",
        {
            "name": "PM-TA-1",
            "boq_header": "BOQ-TA",
            "project": "PROJ-NM",
            "status": "Accepted",
            "measurement_type": "Period Measurement",
            "measurement_date": "2026-02-15",
            "period_cutoff_date": "2026-02-28",
            "qs_accepted_on": "2026-02-20 10:00:00",
            "lines": [{"name": "LTA1", "boq_item": "ITEM-TA-1", "period_qty_delta": "10"}],
        },
    )

    rt.frappe.session.user = "qs@test.local"
    ipcc1 = svc.prepare_contract_certificate(
        ["BOQ-SA", "BOQ-TA"],
        "2026-01-02",
        "2026-02-28",
        cutoff_date="2026-02-28",
        lead_boq_header="BOQ-SA",
        contract_reference="CTR-NM",
    )
    env.add_private_pdf("IPC Contract Certificate", ipcc1.name, "ct1.pdf", b"%PDF-1.4\nct1")
    svc.submit_contract_certificate(ipcc1.name)
    _verify_finance(rt, "IPC Contract Certificate", ipcc1.name)
    rt.frappe.session.user = "pm@test.local"
    _verify_finance(rt, "IPC Contract Certificate", ipcc1.name)
    svc.record_contract_consultant_certification(
        ipcc1.name,
        owner_ipc_reference="OWN-CT-1",
        owner_ipc_document="/private/files/ct1.pdf",
        consultant_certified_date="2026-03-02",
        summary_overrides=[
            {
                "component_type": "VAT Added",
                "owner_certified_amount": "1250.00",
                "approved_amount": "1250.00",
            },
            {
                "component_type": "VAT Withheld",
                "owner_certified_amount": "1250.00",
                "approved_amount": "1250.00",
            },
            {
                "component_type": "Advance Recovery",
                "owner_certified_amount": "3750.00",
                "approved_amount": "3750.00",
            },
            {
                "component_type": "Initial Retention",
                "owner_certified_amount": "1250.00",
                "approved_amount": "1250.00",
            },
        ],
        net_override_reason_code="CONTRACT_DEDUCTIONS",
        net_override_reason="Apply Regime A VAT, advance recovery & retention",
    )
    _verify_finance(rt, "IPC Contract Certificate", ipcc1.name)
    rt.frappe.session.user = "comm@test.local"
    _verify_finance(rt, "IPC Contract Certificate", ipcc1.name)
    ipcc1 = svc.approve_contract_certificate_commercial(ipcc1.name)
    return {"ipcc0": ipcc0, "ipcc1": ipcc1}


class TestSlice2CIpcAdjustmentAndSupersessionOffline(unittest.TestCase):
    def test_standalone_ipc_adjustment_sod_immutability_policy_sync_and_carry_forward(self):
        with _slice2c_runtime() as rt:
            seeded = _seed_standalone_boq_and_ipc1(rt)
            ipc1 = seeded["ipc1"]
            orig_hash = ipc1.approved_snapshot_sha256
            api = rt.ipc_api
            svc = rt.ipc_service

            # Original IPC-001 item qty = 30 (30,000), gross = 30,000, net payable = 16,606.40
            # (Period gross 20,000 + VAT 1,008 - VAT WHT 201.60 - WHT 200 - Advance 3,000 - Ret 1,000)
            self.assertEqual(Decimal(str(ipc1.approved_net_payable)), Decimal("16606.40"))
            self.assertEqual(
                Decimal(str(rt.env.tables["Advance Recovery Policy"]["ADV-ST"]["remaining_advance_balance"])),
                Decimal("12000"),
            )
            self.assertEqual(
                Decimal(str(rt.env.tables["Retention Policy"]["RET-INIT-ST"]["cumulative_balance"])),
                Decimal("1000"),
            )

            # QS creates correction on IPC-001 reducing certified qty 30 -> 28 (-2000) + policy delta
            rt.frappe.session.user = "qs@test.local"
            adj = api.create_ipc_adjustment(
                source_certificate_type="IPC Calculation",
                target_certificate_name=ipc1.name,
                adjustment_type="Item Qty/Value Correction",
                financial_effect="Carry Into Next IPC",
                reason="Recount of Zone A concrete pours after consultant audit",
                affected_boq_items=[
                    {
                        "boq_item": "ITEM-ST-1",
                        "adjusted_qty": 28,
                        "adjusted_value": 28000,
                        "negative_classification": "Quantity Movement",
                        "item_reason": "Two pours deferred to next month",
                    }
                ],
                advance_recovery_delta="-300.00",
                initial_retention_delta="-100.00",
            )
            adj_name = adj["name"]
            self.assertEqual(adj["status"], "Pending Finance Review")
            self.assertEqual(Decimal(str(adj["gross_variance"])), Decimal("-2000"))
            self.assertEqual(Decimal(str(adj["adjusted_net_payable"])), Decimal("15006.40"))
            self.assertEqual(Decimal(str(adj["variance"])), Decimal("-1600"))

            # Cannot approve without private PDF + Finance stamp + independent SoD
            rt.frappe.session.user = "comm@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                api.approve_ipc_adjustment(adj_name)

            # Attach private PDF and test SoD: QS cannot verify Finance
            fdoc = rt.env.add_private_pdf("IPC Adjustment", adj_name, "adj1.pdf", b"%PDF-1.4\nadj1")
            adj_doc = rt.frappe.get_doc("IPC Adjustment", adj_name)
            with rt.ipc_adjustment_service._ipc_adjustment_transition_context(adj_name):
                adj_doc.supporting_evidence = fdoc["file_url"]
                adj_doc.supporting_evidence_hash = rt.ipc_adjustment_service.compute_file_sha256(fdoc)
                adj_doc.save()

            rt.frappe.session.user = "qs@test.local"
            with self.assertRaises(rt.frappe.PermissionError):
                api.verify_ipc_adjustment_finance(adj_name)

            # Finance verifies
            rt.frappe.session.user = "finance@test.local"
            adj = api.verify_ipc_adjustment_finance(adj_name)
            self.assertEqual(adj["finance_verified_by"], "finance@test.local")

            # Finance verifier cannot approve commercially (SoD)
            rt.frappe.session.user = "mgr@test.local"
            with self.assertRaises(rt.frappe.PermissionError):
                api.approve_ipc_adjustment(adj_name)

            # Contracts Manager approves
            rt.frappe.session.user = "comm@test.local"
            adj = api.approve_ipc_adjustment(adj_name)
            self.assertEqual(adj["status"], "Approved")
            self.assertTrue(bool(adj["approved_snapshot_sha256"]))

            # Original IPC-001 remains 100% immutable!
            ipc1_after = rt.frappe.get_doc("IPC Calculation", ipc1.name)
            self.assertEqual(ipc1_after.status, "Commercial Approved")
            self.assertEqual(Decimal(str(ipc1_after.items[0].current_certified_cum_qty)), Decimal("30"))
            self.assertEqual(Decimal(str(ipc1_after.approved_net_payable)), Decimal("16606.40"))
            self.assertEqual(ipc1_after.approved_snapshot_sha256, orig_hash)

            # Policy & BOQ rollups updated cleanly
            self.assertEqual(
                Decimal(str(rt.env.tables["Advance Recovery Policy"]["ADV-ST"]["remaining_advance_balance"])),
                Decimal("12300"),
            )
            self.assertEqual(
                Decimal(str(rt.env.tables["Retention Policy"]["RET-INIT-ST"]["cumulative_balance"])),
                Decimal("900"),
            )
            self.assertEqual(
                Decimal(str(rt.env.tables["BOQ Item"]["ITEM-ST-1"]["quantity_certified"])), Decimal("28")
            )
            self.assertEqual(
                Decimal(str(rt.env.tables["BOQ Header"]["BOQ-ST"]["total_certified_value"])), Decimal("28000")
            )

            # Terminal IPC Adjustment cannot be modified or deleted
            adj_doc = rt.frappe.get_doc("IPC Adjustment", adj_name)
            with self.assertRaises(rt.frappe.ValidationError):
                adj_doc.reason = "Tamper"
                adj_doc.save()
            with self.assertRaises(rt.frappe.ValidationError):
                adj_doc.delete()

            # Test reject_ipc_adjustment terminal lock as well
            rt.frappe.session.user = "qs@test.local"
            rej = api.create_ipc_adjustment(
                source_certificate_type="IPC Calculation",
                target_certificate_name=ipc1.name,
                adjustment_type="Financial Deduction/Retention Adjustment",
                financial_effect="Carry Into Next IPC",
                reason="Provisional penalty adjustment",
                adjusted_net_payable="16000.00",
            )
            rt.frappe.session.user = "finance@test.local"
            rej_res = api.reject_ipc_adjustment(rej["name"], reason="Withdrawn by consultant")
            self.assertEqual(rej_res["status"], "Rejected")
            rej_doc = rt.frappe.get_doc("IPC Adjustment", rej["name"])
            with self.assertRaises(rt.frappe.ValidationError):
                rej_doc.delete()

            # Prepare next period IPC-002 -> opens from adjusted IPC-001 state!
            rt.env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-ST-2",
                    "boq_header": "BOQ-ST",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-03-15",
                    "period_cutoff_date": "2026-03-31",
                    "qs_accepted_on": "2026-03-20 10:00:00",
                    "lines": [{"name": "L2", "boq_item": "ITEM-ST-1", "period_qty_delta": "10"}],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc2 = svc.prepare_ipc_calculation("BOQ-ST", "2026-03-01", "2026-03-31", cutoff_date="2026-03-31")
            self.assertEqual(Decimal(str(ipc2.items[0].prior_certified_cum_qty)), Decimal("28"))
            self.assertEqual(Decimal(str(ipc2.prior_cumulative_net_certified_work)), Decimal("28000"))
            self.assertEqual(Decimal(str(ipc2.cumulative_prior_net_payable)), Decimal("25006.40"))
            self.assertEqual(Decimal(str(ipc2.items[0].period_certified_qty)), Decimal("12"))

    def test_contract_certificate_adjustment_and_carry_forward(self):
        with _slice2c_runtime() as rt:
            seeded = _seed_contract_boq_and_ipcc1(rt)
            ipcc1 = seeded["ipcc1"]
            api = rt.ipc_api
            svc = rt.ipc_service

            # IPCC-001: BOQ-SA=30 (30,000), BOQ-TA=15 (7,500), Total cum = 37,500
            # Opening was 10*1000 + 5*500 = 12,500; Period = 25,000
            self.assertEqual(Decimal(str(ipcc1.cumulative_net_certified_work)), Decimal("37500.00"))

            rt.frappe.session.user = "qs@test.local"
            adj = api.create_ipc_adjustment(
                source_certificate_type="IPC Contract Certificate",
                target_certificate_name=ipcc1.name,
                adjustment_type="Item Reversal",
                financial_effect="Carry Into Next IPC",
                reason="Reverse 1 m3 from BOQ-SA after joint remeasurement",
                affected_boq_items=[
                    {
                        "boq_item": "ITEM-SA-1",
                        "adjusted_qty": 29,
                        "adjusted_value": 29000,
                        "negative_classification": "Quantity Movement",
                        "item_reason": "Joint remeasurement reversed 1 m3",
                    }
                ],
            )
            adj_name = adj["name"]
            fdoc = rt.env.add_private_pdf("IPC Adjustment", adj_name, "adj_ct.pdf", b"%PDF-1.4\nadjct")
            adj_doc = rt.frappe.get_doc("IPC Adjustment", adj_name)
            with rt.ipc_adjustment_service._ipc_adjustment_transition_context(adj_name):
                adj_doc.supporting_evidence = fdoc["file_url"]
                adj_doc.supporting_evidence_hash = rt.ipc_adjustment_service.compute_file_sha256(fdoc)
                adj_doc.save()
            rt.frappe.session.user = "finance@test.local"
            api.verify_ipc_adjustment_finance(adj_name)
            rt.frappe.session.user = "comm@test.local"
            adj = api.approve_ipc_adjustment(adj_name)
            self.assertEqual(adj["status"], "Approved")
            self.assertEqual(
                Decimal(str(rt.env.tables["BOQ Item"]["ITEM-SA-1"]["quantity_certified"])), Decimal("29")
            )
            self.assertEqual(
                Decimal(str(rt.env.tables["BOQ Header"]["BOQ-SA"]["total_certified_value"])), Decimal("29000")
            )

            # Prepare IPCC-002 -> BOQ-SA opens from 29, aggregate prior work opens from 36,500
            rt.env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-SA-2",
                    "boq_header": "BOQ-SA",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-03-10",
                    "period_cutoff_date": "2026-03-31",
                    "lines": [{"name": "LSA2", "boq_item": "ITEM-SA-1", "period_qty_delta": "5"}],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipcc2 = svc.prepare_contract_certificate(
                ["BOQ-SA", "BOQ-TA"],
                "2026-03-01",
                "2026-03-31",
                cutoff_date="2026-03-31",
                lead_boq_header="BOQ-SA",
                contract_reference="CTR-NM",
            )
            sa_member = next(
                rt.frappe.get_doc("IPC Calculation", m.ipc_calculation)
                for m in ipcc2.members
                if m.boq_header == "BOQ-SA"
            )
            self.assertEqual(Decimal(str(sa_member.items[0].prior_certified_cum_qty)), Decimal("29"))
            self.assertEqual(Decimal(str(ipcc2.prior_cumulative_net_certified_work)), Decimal("36500.00"))

    def test_full_certificate_supersession_invoice_guard_and_policy_rewind_snapshotted_and_legacy(self):
        # 1. Standalone with active/draft Sales Invoice guard + snapshotted prev_doc (with prior adj)
        with _slice2c_runtime() as rt:
            seeded = _seed_standalone_boq_and_ipc1(rt)
            ipc0 = seeded["ipc0"]
            ipc1 = seeded["ipc1"]
            api = rt.ipc_api

            # Approve an adjustment on IPC-000 reducing remaining advance balance by 500
            # First simulate an earlier adjustment on ipc0
            rt.env.tables["IPC Adjustment"]["IPCA-BOQ-ST-OLD"] = {
                "doctype": "IPC Adjustment",
                "name": "IPCA-BOQ-ST-OLD",
                "source_certificate_type": "IPC Calculation",
                "original_ipc_calculation": ipc0.name,
                "boq_header": "BOQ-ST",
                "adjustment_type": "Financial Deduction/Retention Adjustment",
                "financial_effect": "Carry Into Next IPC",
                "status": "Approved",
                "gross_variance": "0",
                "variance": "-500.00",
                "advance_recovery_delta": "500.00",
                "initial_retention_delta": "0",
                "final_retention_delta": "0",
                "affected_boq_items": [],
            }

            # Link a Draft Sales Invoice to IPC-001 -> supersession must be blocked!
            rt.frappe.session.user = "finance@test.local"
            si_payload = rt.ipc_bridge.build_ipc_invoice_summary_payload("IPC Calculation", ipc1.name)
            si = rt.frappe.get_doc(
                {
                    "doctype": "Sales Invoice",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "project": "PROJ-NM",
                    "currency": "EGP",
                    "is_ipc_invoice": 1,
                    "disable_rounded_total": 1,
                    "net_total": "20000.00",
                    "total_taxes_and_charges": "1008.00",
                    "grand_total": "21008.00",
                    "items": [{"item_code": "IPC-SUMMARY", "amount": "20000.00"}],
                    "ipc_summary": [si_payload["summary_row"]],
                }
            ).insert()

            rt.frappe.session.user = "qs@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                api.create_ipc_adjustment(
                    source_certificate_type="IPC Calculation",
                    target_certificate_name=ipc1.name,
                    adjustment_type="Full Certificate Supersession",
                    financial_effect="Supersede Prior Unsettled Invoice",
                    reason="Draft SI still exists",
                )

            # Opening baseline cannot be superseded
            with self.assertRaises(rt.frappe.ValidationError):
                api.create_ipc_adjustment(
                    source_certificate_type="IPC Calculation",
                    target_certificate_name=ipc0.name,
                    adjustment_type="Full Certificate Supersession",
                    financial_effect="Supersede Prior Unsettled Invoice",
                    reason="Cannot supersede opening",
                )

            # Delete draft Sales Invoice -> lock released -> supersession succeeds!
            si.delete()
            adj = api.create_ipc_adjustment(
                source_certificate_type="IPC Calculation",
                target_certificate_name=ipc1.name,
                adjustment_type="Full Certificate Supersession",
                financial_effect="Supersede Prior Unsettled Invoice",
                reason="Wrong consultant deductions recorded; replace IPC-001",
            )
            adj_name = adj["name"]
            fdoc = rt.env.add_private_pdf("IPC Adjustment", adj_name, "sup.pdf", b"%PDF-1.4\nsup")
            adj_doc = rt.frappe.get_doc("IPC Adjustment", adj_name)
            with rt.ipc_adjustment_service._ipc_adjustment_transition_context(adj_name):
                adj_doc.supporting_evidence = fdoc["file_url"]
                adj_doc.supporting_evidence_hash = rt.ipc_adjustment_service.compute_file_sha256(fdoc)
                adj_doc.save()
            rt.frappe.session.user = "finance@test.local"
            api.verify_ipc_adjustment_finance(adj_name)
            rt.frappe.session.user = "comm@test.local"
            adj = api.approve_ipc_adjustment(adj_name)

            self.assertEqual(adj["status"], "Approved")
            repl_name = adj["replacement_ipc_calculation"]
            self.assertTrue(bool(repl_name))

            old_ipc1 = rt.frappe.get_doc("IPC Calculation", ipc1.name)
            repl_ipc1 = rt.frappe.get_doc("IPC Calculation", repl_name)
            self.assertEqual(old_ipc1.status, "Superseded")
            self.assertEqual(old_ipc1.superseded_by_ipc, repl_ipc1.name)
            self.assertEqual(repl_ipc1.status, "Draft")
            self.assertEqual(repl_ipc1.supersedes_ipc, old_ipc1.name)
            self.assertTrue(repl_ipc1.ipc_number.endswith("-R1"))

            # Verify enforce_supersession_only_update blocks tampering on Superseded doc
            with self.assertRaises(rt.frappe.ValidationError):
                old_ipc1.approved_net_payable = "99999.00"
                old_ipc1.save()

            # Policy rewound to ipc0 snapshot (15000) minus prior adj adv delta (500) = 14500!
            self.assertEqual(
                Decimal(str(rt.env.tables["Advance Recovery Policy"]["ADV-ST"]["remaining_advance_balance"])),
                Decimal("14500"),
            )
            self.assertEqual(
                Decimal(str(rt.env.tables["Retention Policy"]["RET-INIT-ST"]["cumulative_balance"])),
                Decimal("0"),
            )
            self.assertEqual(
                Decimal(str(rt.env.tables["BOQ Item"]["ITEM-ST-1"]["quantity_certified"])), Decimal("10")
            )
            self.assertEqual(rt.env.tables["BOQ Header"]["BOQ-ST"]["last_approved_ipc"], ipc0.name)

            # Superseded IPC excluded from invoiceable picker
            rt.frappe.session.user = "finance@test.local"
            invoiceable = api.get_invoiceable_ipc_certificates(
                "NM Contracting", "PROJ-NM", "NUCA Client", "EGP"
            )
            self.assertFalse(any(r["name"] == old_ipc1.name for r in invoiceable))

        # 2. Multi-header Contract Certificate supersession with legacy prev_cert (closing_balances_snapshotted = 0)
        with _slice2c_runtime() as rt:
            seeded = _seed_contract_boq_and_ipcc1(rt)
            ipcc0 = seeded["ipcc0"]
            ipcc1 = seeded["ipcc1"]
            api = rt.ipc_api

            # Mark ipcc0 as legacy pre-2B (closing_balances_snapshotted = 0)
            rt.env.tables["IPC Contract Certificate"][ipcc0.name]["closing_balances_snapshotted"] = 0
            # Plus record an approved financial adjustment on ipcc1 before superseding it
            rt.env.tables["IPC Adjustment"]["IPCA-SUP-LEG"] = {
                "doctype": "IPC Adjustment",
                "name": "IPCA-SUP-LEG",
                "source_certificate_type": "IPC Contract Certificate",
                "original_contract_certificate": ipcc1.name,
                "boq_header": "BOQ-SA",
                "adjustment_type": "Financial Deduction/Retention Adjustment",
                "financial_effect": "Carry Into Next IPC",
                "status": "Approved",
                "gross_variance": "0",
                "variance": "-250.00",
                "advance_recovery_delta": "250.00",
                "initial_retention_delta": "0",
                "final_retention_delta": "0",
                "affected_boq_items": [],
            }
            # Simulate policy already reflected that extra 250 advance recovery before supersession
            rt.env.tables["Advance Recovery Policy"]["ADV-CT"]["remaining_advance_balance"] = "16000.00"

            rt.frappe.session.user = "qs@test.local"
            adj = api.create_ipc_adjustment(
                source_certificate_type="IPC Contract Certificate",
                target_certificate_name=ipcc1.name,
                adjustment_type="Full Certificate Supersession",
                financial_effect="Supersede Prior Unsettled Invoice",
                reason="Supersede combined contract certificate after revision",
            )
            adj_name = adj["name"]
            fdoc = rt.env.add_private_pdf("IPC Adjustment", adj_name, "sup_ct.pdf", b"%PDF-1.4\nsupct")
            adj_doc = rt.frappe.get_doc("IPC Adjustment", adj_name)
            with rt.ipc_adjustment_service._ipc_adjustment_transition_context(adj_name):
                adj_doc.supporting_evidence = fdoc["file_url"]
                adj_doc.supporting_evidence_hash = rt.ipc_adjustment_service.compute_file_sha256(fdoc)
                adj_doc.save()
            rt.frappe.session.user = "finance@test.local"
            api.verify_ipc_adjustment_finance(adj_name)
            rt.frappe.session.user = "comm@test.local"
            adj = api.approve_ipc_adjustment(adj_name)

            repl_cert = rt.frappe.get_doc("IPC Contract Certificate", adj["replacement_contract_certificate"])
            old_cert = rt.frappe.get_doc("IPC Contract Certificate", ipcc1.name)
            self.assertEqual(old_cert.status, "Superseded")
            self.assertEqual(old_cert.superseded_by_certificate, repl_cert.name)
            self.assertEqual(repl_cert.supersedes_certificate, old_cert.name)
            # Legacy rewind recovers BOTH ipcc1 summary advance (3750) AND sup adjustment delta (250) -> 20000
            self.assertEqual(
                Decimal(str(rt.env.tables["Advance Recovery Policy"]["ADV-CT"]["remaining_advance_balance"])),
                Decimal("20000"),
            )
            self.assertEqual(
                Decimal(str(rt.env.tables["Retention Policy"]["RET-INIT-CT"]["cumulative_balance"])),
                Decimal("0"),
            )

    def test_workbench_data_overrides_legacy_balances_permissions_and_d12_matrix(self):
        with _slice2c_runtime() as rt:
            seeded = _seed_standalone_boq_and_ipc1(rt, negative_ipc_invoicing_enabled=0)
            ipc1 = seeded["ipc1"]
            api = rt.ipc_api
            svc = rt.ipc_service

            # Mutate live advance policy -> Slice 2B frozen closing balance in Workbench stays unchanged!
            rt.env.tables["Advance Recovery Policy"]["ADV-ST"]["remaining_advance_balance"] = "99999.00"
            rt.frappe.session.user = "comm@test.local"
            wb = api.get_ipc_workbench_data("IPC Calculation", ipc1.name)
            self.assertEqual(Decimal(wb["kpis"]["remaining_advance_balance"]), Decimal("12000"))
            self.assertTrue(wb["kpis"]["remaining_advance_balance_available"])
            self.assertFalse(wb["header"]["can_edit_overrides"])
            self.assertTrue(bool(wb["snapshots_by_item"]["ITEM-ST-1"]))

            # Legacy Slice 2A certificate renders Unavailable instead of mutable policy value
            rt.env.tables["IPC Calculation"][ipc1.name]["closing_balances_snapshotted"] = 0
            wb_legacy = api.get_ipc_workbench_data("IPC Calculation", ipc1.name)
            self.assertEqual(
                wb_legacy["kpis"]["remaining_advance_balance"],
                rt.ipc_print.UNAVAILABLE_BALANCE_DISPLAY,
            )
            self.assertFalse(wb_legacy["kpis"]["remaining_advance_balance_available"])

            # Workbench overrides blocked on terminal Commercial Approved IPC
            rt.frappe.session.user = "comm@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                api.save_ipc_workbench_overrides(doctype="IPC Calculation", docname=ipc1.name)

            # Whole-IPC permission fail closed
            rt.env.denied_read.add(("qs@test.local", "IPC Calculation", ipc1.name))
            rt.frappe.session.user = "qs@test.local"
            with self.assertRaises(rt.frappe.PermissionError):
                api.get_ipc_workbench_data("IPC Calculation", ipc1.name)
            rt.env.denied_read.discard(("qs@test.local", "IPC Calculation", ipc1.name))

            # Prepare IPC-002 with a negative period measurement (D12 Case 2: negative net!)
            rt.env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-ST-NEG",
                    "boq_header": "BOQ-ST",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Dated Adjustment / Correction",
                    "measurement_date": "2026-03-10",
                    "period_cutoff_date": "2026-03-31",
                    "qs_accepted_on": "2026-03-15 10:00:00",
                    "lines": [
                        {
                            "name": "LNEG",
                            "boq_item": "ITEM-ST-1",
                            "period_qty_delta": "-5",
                            "location_ref": "Zone A",
                        }
                    ],
                },
            )
            rt.frappe.session.user = "pm@test.local"
            ipc2 = svc.prepare_ipc_calculation("BOQ-ST", "2026-03-01", "2026-03-31", cutoff_date="2026-03-31")
            env_file = rt.env.add_private_pdf("IPC Calculation", ipc2.name, "ipc2.pdf", b"%PDF-1.4\nipc2")
            svc.submit_ipc_for_certification(ipc2.name)
            rt.frappe.session.user = "comm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc2.name)
            ipc2 = svc.record_consultant_certification(
                ipc2.name,
                owner_ipc_reference="OWN-ST-2",
                owner_ipc_document=env_file["file_url"],
                consultant_certified_date="2026-04-02",
            )
            self.assertEqual(ipc2.status, "Pending Reconciliation")

            # Record partial D12 stamps, then edit via Workbench -> stamps must clear!
            rt.frappe.session.user = "qs@test.local"
            svc.record_negative_reconciliation_stamp(ipc2.name, "QS")
            rt.frappe.session.user = "finance@test.local"
            svc.record_negative_reconciliation_stamp(ipc2.name, "Finance")

            rt.frappe.session.user = "pm@test.local"
            wb_after_edit = api.save_ipc_workbench_overrides(
                doctype="IPC Calculation",
                docname=ipc2.name,
                summary_overrides=[
                    {
                        "component_type": "Initial Retention",
                        "owner_certified_amount": "100.00",
                        "approved_amount": "100.00",
                    }
                ],
                net_override_reason_code="D12_RECON",
                net_override_reason="Added retention on negative certificate",
            )
            self.assertEqual(wb_after_edit["d12_summary"]["qs_reconciled_by"], "")
            self.assertEqual(wb_after_edit["d12_summary"]["finance_verified_by"], "")
            self.assertTrue(wb_after_edit["d12_summary"]["is_negative_net"])
            self.assertTrue(wb_after_edit["d12_summary"]["fd06_invoicing_blocked"])

            # Complete all 3 D12 stamps and approve negative IPC -> picker shows fd06 blocked while flag=0
            rt.frappe.session.user = "qs@test.local"
            svc.record_negative_reconciliation_stamp(ipc2.name, "QS")
            rt.frappe.session.user = "finance@test.local"
            svc.record_negative_reconciliation_stamp(ipc2.name, "Finance")
            rt.frappe.session.user = "comm@test.local"
            svc.record_negative_reconciliation_stamp(ipc2.name, "Commercial")
            rt.frappe.session.user = "owner@test.local"
            _verify_finance(rt, "IPC Calculation", ipc2.name)
            ipc2 = svc.approve_ipc_commercial(ipc2.name)

            rt.frappe.session.user = "finance@test.local"
            rows = api.get_invoiceable_ipc_certificates("NM Contracting", "PROJ-NM", "NUCA Client", "EGP")
            neg_row = next(r for r in rows if r["name"] == ipc2.name)
            self.assertTrue(neg_row["negative_invoicing_blocked"])
            self.assertIn("FD-06", neg_row["fd06_block_reason"])

            # Negative supplementary/credit invoice adjustment blocked while negative_ipc_invoicing_enabled == 0
            rt.frappe.session.user = "qs@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                api.create_ipc_adjustment(
                    source_certificate_type="IPC Calculation",
                    target_certificate_name=ipc1.name,
                    adjustment_type="Financial Deduction/Retention Adjustment",
                    financial_effect="Issue Supplementary/Credit Invoice",
                    reason="Test FD-06 gate",
                    adjusted_net_payable="15000.00",
                )

            # Enabling FD-06 opt-in explicitly allows negative supplementary/credit invoice adjustment
            rt.env.tables["Contract Commercial Profile"]["PROF-ST"]["negative_ipc_invoicing_enabled"] = 1
            try:
                allowed_neg_adj = api.create_ipc_adjustment(
                    source_certificate_type="IPC Calculation",
                    target_certificate_name=ipc1.name,
                    adjustment_type="Financial Deduction/Retention Adjustment",
                    financial_effect="Issue Supplementary/Credit Invoice",
                    reason="Explicit FD-06 opt-in test",
                    adjusted_net_payable="15000.00",
                )
                self.assertEqual(allowed_neg_adj["financial_effect"], "Issue Supplementary/Credit Invoice")
            finally:
                rt.env.tables["Contract Commercial Profile"]["PROF-ST"]["negative_ipc_invoicing_enabled"] = 0

            # Case 3 (FD-12: positive gross work + zero cash due -> requires_sales_invoice == True)
            # and Case 4 (zero work + zero net -> is_zero_net == True, requires_sales_invoice == False)
            rt.env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-ST-3",
                    "boq_header": "BOQ-ST",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-04-10",
                    "period_cutoff_date": "2026-04-30",
                    "qs_accepted_on": "2026-04-15 10:00:00",
                    "lines": [
                        {
                            "name": "L3",
                            "boq_item": "ITEM-ST-1",
                            "period_qty_delta": "10",
                            "location_ref": "Zone A",
                        }
                    ],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc3 = svc.prepare_ipc_calculation("BOQ-ST", "2026-04-01", "2026-04-30", cutoff_date="2026-04-30")
            # Positive gross work = 10,000, deductions reduce approved_net_payable to 0
            api.save_ipc_workbench_overrides(
                doctype="IPC Calculation",
                docname=ipc3.name,
                summary_overrides=[
                    {
                        "component_type": "Advance Recovery",
                        "owner_certified_amount": "10000",
                        "approved_amount": "10000",
                    }
                ],
                net_override_reason_code="FD12_ZERO_CASH",
                net_override_reason="Advance recovery absorbs entire positive period gross",
            )
            wb3 = api.get_ipc_workbench_data("IPC Calculation", ipc3.name)
            self.assertFalse(wb3["d12_summary"]["is_zero_net"])
            self.assertTrue(wb3["d12_summary"]["requires_sales_invoice"])

            # Case 4: zero work & zero cash -> is_zero_net == True, requires_sales_invoice == False
            rt.frappe.session.user = "pm@test.local"
            api.save_ipc_workbench_overrides(
                doctype="IPC Calculation",
                docname=ipc3.name,
                item_overrides=[
                    {
                        "boq_item": "ITEM-ST-1",
                        "current_certified_cum_qty": "25",
                        "owner_certified_value": "25000",
                        "approved_value": "25000",
                        "override_reason_code": "ZERO_WORK",
                        "override_reason": "Zero period work certified",
                    }
                ],
                summary_overrides=[
                    {
                        "component_type": "Advance Recovery",
                        "owner_certified_amount": "0",
                        "approved_amount": "0",
                    }
                ],
                net_override_reason_code="ZERO_PERIOD",
                net_override_reason="No work and no cash movement",
            )
            wb4 = api.get_ipc_workbench_data("IPC Calculation", ipc3.name)
            self.assertTrue(wb4["d12_summary"]["is_zero_net"])
            self.assertFalse(wb4["d12_summary"]["requires_sales_invoice"])

            # Case 1 (negative line on one item + positive line on another -> positive net & positive gross):
            rt.env.insert_raw(
                "BOQ Header",
                {"name": "BOQ-D12", "title": "D12 Two-Item BOQ", "project": "PROJ-NM", "status": "Locked"},
            )
            rt.env.insert_raw(
                "BOQ Structure",
                {"name": "STR-D12", "boq_header": "BOQ-D12", "wbs_code": "1.1", "title": "Civil"},
            )
            for item_id in ("ITEM-D12-POS", "ITEM-D12-NEG"):
                rt.env.insert_raw(
                    "BOQ Item",
                    {
                        "name": item_id,
                        "boq_header": "BOQ-D12",
                        "structure": "STR-D12",
                        "unit": "m3",
                        "quantity": "100",
                        "original_qty": "100",
                        "contract_unit_price": "1000",
                        "factor": "1",
                        "is_variation_item": 0,
                        "quantity_certified": "0",
                    },
                )
            rt.env.insert_raw(
                "Advance Recovery Policy",
                {
                    "name": "ADV-D12",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-D12",
                    "commercial_profile": "PROF-D12",
                    "original_advance_amount": "0",
                    "opening_recovered_amount": "0",
                    "remaining_advance_balance": "0",
                },
            )
            rt.env.insert_raw(
                "Retention Policy",
                {
                    "name": "RET-I-D12",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-D12",
                    "commercial_profile": "PROF-D12",
                    "retention_type": "Initial Retention",
                    "cumulative_balance": "0",
                },
            )
            rt.env.insert_raw(
                "Retention Policy",
                {
                    "name": "RET-F-D12",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-D12",
                    "commercial_profile": "PROF-D12",
                    "retention_type": "Final Retention",
                    "cumulative_balance": "0",
                },
            )
            rt.env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-D12",
                    "boq_header": "BOQ-D12",
                    "project": "PROJ-NM",
                    "contract_reference": "CTR-D12",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "deduction_mode": "weighted",
                    "prices_include_vat": 0,
                    "vat_rate_pct": "14",
                    "vat_withholding_applies": 0,
                    "negative_ipc_invoicing_enabled": 0,
                    "advance_recovery_policy_reference": "ADV-D12",
                    "initial_retention_policy_reference": "RET-I-D12",
                    "final_retention_policy_reference": "RET-F-D12",
                    "ipc_numbering_policy": "IPC-{boq_header}-{###}",
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "rounding_tolerance": "0.01",
                    "approval_state": "Active",
                },
            )
            rt.frappe.session.user = "qs@test.local"
            d12_0 = svc.create_opening_baseline_ipc(
                "BOQ-D12",
                "2026-01-01",
                items_payload=[
                    {"boq_item": "ITEM-D12-POS", "current_certified_cum_qty": 10},
                    {"boq_item": "ITEM-D12-NEG", "current_certified_cum_qty": 10},
                ],
            )
            rt.frappe.session.user = "finance@test.local"
            svc.verify_opening_baseline_finance(d12_0.name)
            rt.frappe.session.user = "comm@test.local"
            svc.lock_opening_baseline_ipc(d12_0.name)

            for pm_n, mtype, mdt, pcdt, qadt, sys_op, lines in (
                (
                    "PM-D12-0",
                    "Opening Measurement",
                    "2026-01-01",
                    "2026-01-01",
                    "2026-01-01 09:00:00",
                    1,
                    [
                        {
                            "name": "D0P",
                            "boq_item": "ITEM-D12-POS",
                            "period_qty_delta": "10",
                            "location_ref": "Z",
                        },
                        {
                            "name": "D0N",
                            "boq_item": "ITEM-D12-NEG",
                            "period_qty_delta": "10",
                            "location_ref": "Z",
                        },
                    ],
                ),
                (
                    "PM-D12-1",
                    "Period Measurement",
                    "2026-02-15",
                    "2026-02-28",
                    "2026-02-20 09:00:00",
                    0,
                    [
                        {
                            "name": "D1P",
                            "boq_item": "ITEM-D12-POS",
                            "period_qty_delta": "5",
                            "location_ref": "Z",
                        },
                        {
                            "name": "D1N",
                            "boq_item": "ITEM-D12-NEG",
                            "period_qty_delta": "-1",
                            "location_ref": "Z",
                        },
                    ],
                ),
            ):
                rt.env.insert_raw(
                    "Progress Measurement",
                    {
                        "name": pm_n,
                        "boq_header": "BOQ-D12",
                        "project": "PROJ-NM",
                        "status": "Accepted",
                        "measurement_type": mtype,
                        "measurement_date": mdt,
                        "period_cutoff_date": pcdt,
                        "qs_accepted_on": qadt,
                        "is_system_opening": sys_op,
                        "lines": lines,
                    },
                )
            rt.frappe.session.user = "qs@test.local"
            d12_1 = svc.prepare_ipc_calculation(
                "BOQ-D12", "2026-01-02", "2026-02-28", cutoff_date="2026-02-28"
            )
            wb1 = api.get_ipc_workbench_data("IPC Calculation", d12_1.name)
            self.assertEqual(wb1["d12_summary"]["negative_line_count"], 1)
            self.assertFalse(wb1["d12_summary"]["is_negative_net"])
            self.assertEqual(Decimal(wb1["kpis"]["approved_net_payable"]), Decimal("4000"))

    def test_schema_hooks_and_boq_permission_predicates(self):
        adj_schema = json.loads(
            (ROOT / "construction/construction/doctype/ipc_adjustment/ipc_adjustment.json").read_text(
                encoding="utf-8"
            )
        )
        adj_fields = {f["fieldname"]: f for f in adj_schema["fields"]}
        for fn in (
            "original_ipc_calculation",
            "original_contract_certificate",
            "boq_header",
            "project",
            "company",
            "customer",
        ):
            self.assertEqual(adj_fields[fn].get("in_standard_filter", 0), 0)
        self.assertEqual(adj_fields["linked_sales_invoice_or_credit_note"]["fieldtype"], "Data")

        hooks_src = (ROOT / "construction/hooks.py").read_text(encoding="utf-8")
        self.assertIn('"Sales Invoice": "public/js/ipc_sales_invoice.js"', hooks_src)
        self.assertIn("/assets/construction/css/ipc_workbench.css", hooks_src)
        self.assertIn("/assets/construction/js/ipc_workbench.js", hooks_src)
        self.assertIn('"IPC Adjustment":', hooks_src)

        with _slice2c_runtime() as rt:
            bp = rt.boq_permissions
            rt.env.visible_headers_by_user["partial@test.local"] = ["BOQ-SA"]
            rt.env.allowed_nodes_by_user["partial@test.local"] = {"NODE-SA-1"}
            cond = bp.boq_parent_query_conditions("partial@test.local", "IPC Adjustment")
            self.assertIn("tabIPC Adjustment Item", cond)
            self.assertIn("tabIPC Contract Certificate Member", cond)
            self.assertTrue(
                rt.file_permissions.is_boq_attached(
                    rt.frappe._dict({"attached_to_doctype": "IPC Adjustment"})
                    if hasattr(rt.frappe, "_dict")
                    else _DictObj({"attached_to_doctype": "IPC Adjustment"})
                )
            )

    def test_finding1_and_2_desk_entry_auto_derivation_draft_edit_and_finance_snapshot_binding(self):
        with _slice2c_runtime() as rt:
            _seed_roles_and_master(rt.env)
            env = rt.env
            svc = rt.ipc_service
            api = rt.ipc_api

            env.insert_raw(
                "BOQ Header",
                {
                    "name": "BOQ-F12",
                    "title": "Desk & Finance Binding",
                    "project": "PROJ-NM",
                    "status": "Locked",
                },
            )
            env.insert_raw(
                "BOQ Structure",
                {"name": "STR-F12", "boq_header": "BOQ-F12", "wbs_code": "1.1", "title": "RC"},
            )
            env.insert_raw(
                "BOQ Item",
                {
                    "name": "ITEM-F12",
                    "boq_header": "BOQ-F12",
                    "structure": "STR-F12",
                    "unit": "m3",
                    "quantity": "200",
                    "original_qty": "200",
                    "contract_unit_price": "1000",
                    "factor": "1",
                    "is_variation_item": 0,
                    "quantity_certified": "0",
                },
            )
            env.insert_raw(
                "Advance Recovery Policy",
                {
                    "name": "ADV-F12",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-F12",
                    "commercial_profile": "PROF-F12",
                    "original_advance_amount": "20000",
                    "opening_recovered_amount": "0",
                    "remaining_advance_balance": "20000",
                    "recovery_percentage": "10",
                },
            )
            env.insert_raw(
                "Retention Policy",
                {
                    "name": "RET-I-F12",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-F12",
                    "commercial_profile": "PROF-F12",
                    "retention_type": "Initial Retention",
                    "percentage": "5",
                    "cumulative_balance": "0",
                },
            )
            env.insert_raw(
                "Retention Policy",
                {
                    "name": "RET-F-F12",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-F12",
                    "commercial_profile": "PROF-F12",
                    "retention_type": "Final Retention",
                    "percentage": "5",
                    "cumulative_balance": "0",
                },
            )
            env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-F12",
                    "boq_header": "BOQ-F12",
                    "project": "PROJ-NM",
                    "contract_reference": "CTR-F12",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "deduction_mode": "weighted",
                    "prices_include_vat": 0,
                    "vat_rate_pct": "14",
                    "vat_withholding_applies": 0,
                    "negative_ipc_invoicing_enabled": 0,
                    "advance_recovery_policy_reference": "ADV-F12",
                    "initial_retention_policy_reference": "RET-I-F12",
                    "final_retention_policy_reference": "RET-F-F12",
                    "ipc_numbering_policy": "IPC-{boq_header}-{###}",
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "rounding_tolerance": "0.01",
                    "approval_state": "Active",
                },
            )

            rt.frappe.session.user = "qs@test.local"
            ipc0 = svc.create_opening_baseline_ipc("BOQ-F12", "2026-01-01")
            rt.frappe.session.user = "finance@test.local"
            svc.verify_opening_baseline_finance(ipc0.name)
            rt.frappe.session.user = "comm@test.local"
            svc.lock_opening_baseline_ipc(ipc0.name)

            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-F12-1",
                    "boq_header": "BOQ-F12",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-02-15",
                    "period_cutoff_date": "2026-02-28",
                    "qs_accepted_on": "2026-02-20 10:00:00",
                    "lines": [
                        {
                            "name": "LF12-1",
                            "boq_item": "ITEM-F12",
                            "period_qty_delta": "100",
                            "location_ref": "Z",
                        }
                    ],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc1 = svc.prepare_ipc_calculation(
                "BOQ-F12", "2026-01-02", "2026-02-28", cutoff_date="2026-02-28"
            )
            env.add_private_pdf("IPC Calculation", ipc1.name, "f12_1.pdf", b"%PDF-1.4\nf12_1")
            svc.submit_ipc_for_certification(ipc1.name)
            rt.frappe.session.user = "pm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc1.name)
            svc.record_consultant_certification(
                ipc1.name,
                owner_ipc_reference="OWN-F12-1",
                owner_ipc_document="/private/files/f12_1.pdf",
                consultant_certified_date="2026-03-01",
                summary_overrides=[
                    {
                        "component_type": "Initial Retention",
                        "owner_certified_amount": "1000",
                        "approved_amount": "1000",
                    }
                ],
                net_override_reason_code="RET_F12",
                net_override_reason="Standard 1% initial retention held",
            )
            rt.frappe.session.user = "comm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc1.name)
            ipc1 = svc.approve_ipc_commercial(ipc1.name)
            self.assertEqual(Decimal(str(ipc1.items[0].current_certified_cum_qty)), Decimal("100"))

            # Finding 1: Raw Desk insert (no create_ipc_adjustment service, no guard, blank derived fields)
            rt.frappe.session.user = "qs@test.local"
            desk_adj = rt.frappe.get_doc(
                {
                    "doctype": "IPC Adjustment",
                    "source_certificate_type": "IPC Calculation",
                    "original_ipc_calculation": ipc1.name,
                    "adjustment_type": "Item Qty/Value Correction",
                    "financial_effect": "Carry Into Next IPC",
                    "reason": "Desk quantity change 100 -> 90",
                    "affected_boq_items": [
                        {
                            "boq_item": "ITEM-F12",
                            "adjusted_qty": 90,
                            "negative_classification": "Quantity Movement",
                            "item_reason": "Desk remeasurement",
                        }
                    ],
                }
            ).insert()
            self.assertEqual(desk_adj.status, "Pending Finance Review")
            self.assertEqual(Decimal(str(desk_adj.affected_boq_items[0].delta_qty)), Decimal("-10"))
            self.assertEqual(Decimal(str(desk_adj.affected_boq_items[0].adjusted_value)), Decimal("90000"))
            self.assertEqual(Decimal(str(desk_adj.affected_boq_items[0].variance_value)), Decimal("-10000"))
            self.assertEqual(Decimal(str(desk_adj.gross_variance)), Decimal("-10000"))
            self.assertEqual(Decimal(str(desk_adj.adjusted_net_payable)), Decimal("89000"))
            self.assertEqual(Decimal(str(desk_adj.variance)), Decimal("-10000"))

            # Attach PDF #1 and Finance verifies -> binds snapshot hash
            pdf1 = env.add_private_pdf("IPC Adjustment", desk_adj.name, "adj_rev1.pdf", b"%PDF-1.4\nrev1")
            desk_adj.supporting_evidence = pdf1["file_url"]
            desk_adj.save()
            rt.frappe.session.user = "finance@test.local"
            desk_adj = rt.ipc_adjustment_service.verify_ipc_adjustment_finance(desk_adj.name)
            self.assertTrue(bool(desk_adj.finance_verified_snapshot_sha256))
            first_fin_hash = desk_adj.finance_verified_snapshot_sha256

            # Finding 1 + 2: Edit draft quantity 90 -> 85 via normal Desk save -> recalculates AND invalidates Finance!
            rt.frappe.session.user = "qs@test.local"
            desk_adj.reload()
            desk_adj.affected_boq_items[0].adjusted_qty = 85
            desk_adj.save()
            self.assertEqual(Decimal(str(desk_adj.affected_boq_items[0].delta_qty)), Decimal("-15"))
            self.assertEqual(Decimal(str(desk_adj.affected_boq_items[0].adjusted_value)), Decimal("85000"))
            self.assertEqual(Decimal(str(desk_adj.gross_variance)), Decimal("-15000"))
            self.assertEqual(Decimal(str(desk_adj.adjusted_net_payable)), Decimal("84000"))
            self.assertEqual(Decimal(str(desk_adj.variance)), Decimal("-15000"))
            self.assertFalse(desk_adj.finance_verified_by)
            self.assertFalse(desk_adj.finance_verified_snapshot_sha256)

            rt.frappe.session.user = "comm@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                api.approve_ipc_adjustment(desk_adj.name)

            # Re-verify Finance, then edit initial_retention_delta -> clears Finance stamp & blocks approval!
            rt.frappe.session.user = "finance@test.local"
            desk_adj = rt.ipc_adjustment_service.verify_ipc_adjustment_finance(desk_adj.name)
            self.assertNotEqual(desk_adj.finance_verified_snapshot_sha256, first_fin_hash)

            rt.frappe.session.user = "qs@test.local"
            desk_adj.reload()
            desk_adj.initial_retention_delta = "-500.00"
            desk_adj.save()
            self.assertFalse(desk_adj.finance_verified_by)
            self.assertFalse(desk_adj.finance_verified_snapshot_sha256)
            rt.frappe.session.user = "comm@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                api.approve_ipc_adjustment(desk_adj.name)

            # Re-verify Finance, then replace PDF with PDF #2 -> clears Finance stamp & blocks approval!
            rt.frappe.session.user = "finance@test.local"
            desk_adj = rt.ipc_adjustment_service.verify_ipc_adjustment_finance(desk_adj.name)
            pdf2 = env.add_private_pdf("IPC Adjustment", desk_adj.name, "adj_rev2.pdf", b"%PDF-1.4\nrev2")
            rt.frappe.session.user = "qs@test.local"
            desk_adj.reload()
            desk_adj.supporting_evidence = pdf2["file_url"]
            desk_adj.save()
            self.assertFalse(desk_adj.finance_verified_by)
            self.assertFalse(desk_adj.finance_verified_snapshot_sha256)
            rt.frappe.session.user = "comm@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                api.approve_ipc_adjustment(desk_adj.name)

            # Re-verify with PDF #2, then simulate out-of-band PDF byte mutation -> approve must fail!
            rt.frappe.session.user = "finance@test.local"
            desk_adj = rt.ipc_adjustment_service.verify_ipc_adjustment_finance(desk_adj.name)
            orig_bytes = env.tables["File"][pdf2["name"]]["raw_bytes"]
            env.tables["File"][pdf2["name"]]["raw_bytes"] = b"%PDF-1.4\ntampered"
            rt.frappe.session.user = "comm@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                api.approve_ipc_adjustment(desk_adj.name)
            env.tables["File"][pdf2["name"]]["raw_bytes"] = orig_bytes

            # Clean Commercial approval succeeds and IPC-002 opens at 85 m3!
            res_adj = api.approve_ipc_adjustment(desk_adj.name)
            self.assertEqual(res_adj["status"], "Approved")
            self.assertEqual(Decimal(str(res_adj["affected_boq_items"][0]["delta_qty"])), Decimal("-15"))
            self.assertEqual(
                Decimal(str(env.tables["BOQ Item"]["ITEM-F12"]["quantity_certified"])), Decimal("85")
            )

            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-F12-2",
                    "boq_header": "BOQ-F12",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-03-15",
                    "period_cutoff_date": "2026-03-31",
                    "qs_accepted_on": "2026-03-20 10:00:00",
                    "lines": [
                        {
                            "name": "LF12-2",
                            "boq_item": "ITEM-F12",
                            "period_qty_delta": "15",
                            "location_ref": "Z",
                        }
                    ],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc2 = svc.prepare_ipc_calculation(
                "BOQ-F12", "2026-03-01", "2026-03-31", cutoff_date="2026-03-31"
            )
            self.assertEqual(Decimal(str(ipc2.items[0].prior_certified_cum_qty)), Decimal("85"))
            self.assertEqual(Decimal(str(ipc2.prior_cumulative_net_certified_work)), Decimal("85000"))

    def test_finding3_late_correction_to_older_certificate_standalone_and_contract(self):
        # Part 1: Standalone chain (IPC-001 -> A1 -> IPC-002 -> late A2 on IPC-001 -> IPC-003 -> IPC-004 -> supersede IPC-003)
        with _slice2c_runtime() as rt:
            _seed_roles_and_master(rt.env)
            env = rt.env
            svc = rt.ipc_service
            api = rt.ipc_api

            env.insert_raw(
                "BOQ Header",
                {
                    "name": "BOQ-F3",
                    "title": "Late Correction Standalone",
                    "project": "PROJ-NM",
                    "status": "Locked",
                },
            )
            env.insert_raw(
                "BOQ Structure",
                {"name": "STR-F3", "boq_header": "BOQ-F3", "wbs_code": "1.1", "title": "Civil"},
            )
            env.insert_raw(
                "BOQ Item",
                {
                    "name": "ITEM-F3",
                    "boq_header": "BOQ-F3",
                    "structure": "STR-F3",
                    "unit": "m3",
                    "quantity": "300",
                    "original_qty": "300",
                    "contract_unit_price": "1000",
                    "factor": "1",
                    "is_variation_item": 0,
                    "quantity_certified": "0",
                },
            )
            env.insert_raw(
                "Advance Recovery Policy",
                {
                    "name": "ADV-F3",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-F3",
                    "commercial_profile": "PROF-F3",
                    "original_advance_amount": "15000",
                    "opening_recovered_amount": "0",
                    "remaining_advance_balance": "15000",
                    "recovery_percentage": "10",
                },
            )
            env.insert_raw(
                "Retention Policy",
                {
                    "name": "RET-I-F3",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-F3",
                    "commercial_profile": "PROF-F3",
                    "retention_type": "Initial Retention",
                    "percentage": "5",
                    "cumulative_balance": "0",
                },
            )
            env.insert_raw(
                "Retention Policy",
                {
                    "name": "RET-F-F3",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-F3",
                    "commercial_profile": "PROF-F3",
                    "retention_type": "Final Retention",
                    "percentage": "5",
                    "cumulative_balance": "0",
                },
            )
            env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-F3",
                    "boq_header": "BOQ-F3",
                    "project": "PROJ-NM",
                    "contract_reference": "CTR-F3",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "deduction_mode": "weighted",
                    "prices_include_vat": 0,
                    "vat_rate_pct": "14",
                    "vat_withholding_applies": 0,
                    "negative_ipc_invoicing_enabled": 0,
                    "advance_recovery_policy_reference": "ADV-F3",
                    "initial_retention_policy_reference": "RET-I-F3",
                    "final_retention_policy_reference": "RET-F-F3",
                    "ipc_numbering_policy": "IPC-{boq_header}-{###}",
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "rounding_tolerance": "0.01",
                    "approval_state": "Active",
                },
            )

            rt.frappe.session.user = "qs@test.local"
            ipc0 = svc.create_opening_baseline_ipc("BOQ-F3", "2026-01-01")
            rt.frappe.session.user = "finance@test.local"
            svc.verify_opening_baseline_finance(ipc0.name)
            rt.frappe.session.user = "comm@test.local"
            svc.lock_opening_baseline_ipc(ipc0.name)

            # IPC-001: 100 m3 (100,000), Advance 1,000, Initial Ret 500 -> remaining adv = 14,000, ret = 500
            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-F3-1",
                    "boq_header": "BOQ-F3",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-02-15",
                    "period_cutoff_date": "2026-02-28",
                    "qs_accepted_on": "2026-02-20 10:00:00",
                    "lines": [
                        {
                            "name": "LF3-1",
                            "boq_item": "ITEM-F3",
                            "period_qty_delta": "100",
                            "location_ref": "Z",
                        }
                    ],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc1 = svc.prepare_ipc_calculation("BOQ-F3", "2026-01-02", "2026-02-28", cutoff_date="2026-02-28")
            env.add_private_pdf("IPC Calculation", ipc1.name, "f3_1.pdf", b"%PDF-1.4\nf3_1")
            svc.submit_ipc_for_certification(ipc1.name)
            rt.frappe.session.user = "pm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc1.name)
            svc.record_consultant_certification(
                ipc1.name,
                owner_ipc_reference="OWN-F3-1",
                owner_ipc_document="/private/files/f3_1.pdf",
                consultant_certified_date="2026-03-01",
                summary_overrides=[
                    {
                        "component_type": "Advance Recovery",
                        "owner_certified_amount": "1000",
                        "approved_amount": "1000",
                    },
                    {
                        "component_type": "Initial Retention",
                        "owner_certified_amount": "500",
                        "approved_amount": "500",
                    },
                ],
                net_override_reason_code="DED_F3_1",
                net_override_reason="Period 1 deductions",
            )
            rt.frappe.session.user = "comm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc1.name)
            ipc1 = svc.approve_ipc_commercial(ipc1.name)
            ipc1_hash = ipc1.approved_snapshot_sha256

            # Early adjustment A1 on IPC-001 (absorbed BEFORE IPC-002): +200 advance recovery
            rt.frappe.session.user = "qs@test.local"
            a1 = api.create_ipc_adjustment(
                source_certificate_type="IPC Calculation",
                target_certificate_name=ipc1.name,
                adjustment_type="Financial Deduction/Retention Adjustment",
                financial_effect="Carry Into Next IPC",
                reason="Early advance recovery reconciliation (+200)",
                advance_recovery_delta="200",
            )
            pdf_a1 = env.add_private_pdf("IPC Adjustment", a1["name"], "a1.pdf", b"%PDF-1.4\na1")
            a1_doc = rt.frappe.get_doc("IPC Adjustment", a1["name"])
            a1_doc.supporting_evidence = pdf_a1["file_url"]
            a1_doc.save()
            rt.frappe.session.user = "finance@test.local"
            api.verify_ipc_adjustment_finance(a1["name"])
            rt.frappe.session.user = "comm@test.local"
            api.approve_ipc_adjustment(a1["name"])

            # IPC-002: +20 m3 -> cum 120 m3, Advance 2,000, Ret 1,000 -> remaining adv = 11,800, ret = 1,500
            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-F3-2",
                    "boq_header": "BOQ-F3",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-03-15",
                    "period_cutoff_date": "2026-03-31",
                    "qs_accepted_on": "2026-03-20 10:00:00",
                    "lines": [
                        {
                            "name": "LF3-2",
                            "boq_item": "ITEM-F3",
                            "period_qty_delta": "20",
                            "location_ref": "Z",
                        }
                    ],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc2 = svc.prepare_ipc_calculation("BOQ-F3", "2026-03-01", "2026-03-31", cutoff_date="2026-03-31")
            self.assertIn(a1["name"], json.loads(ipc2.applied_adjustment_names_json))
            env.add_private_pdf("IPC Calculation", ipc2.name, "f3_2.pdf", b"%PDF-1.4\nf3_2")
            svc.submit_ipc_for_certification(ipc2.name)
            rt.frappe.session.user = "pm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc2.name)
            svc.record_consultant_certification(
                ipc2.name,
                owner_ipc_reference="OWN-F3-2",
                owner_ipc_document="/private/files/f3_2.pdf",
                consultant_certified_date="2026-04-01",
                summary_overrides=[
                    {
                        "component_type": "Advance Recovery",
                        "owner_certified_amount": "2000",
                        "approved_amount": "2000",
                    },
                    {
                        "component_type": "Initial Retention",
                        "owner_certified_amount": "1000",
                        "approved_amount": "1000",
                    },
                ],
                net_override_reason_code="DED_F3_2",
                net_override_reason="Period 2 deductions",
            )
            rt.frappe.session.user = "comm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc2.name)
            ipc2 = svc.approve_ipc_commercial(ipc2.name)
            ipc2_hash = ipc2.approved_snapshot_sha256

            # Late adjustment A2 targeting OLDER IPC-001 AFTER IPC-002 is approved!
            rt.frappe.session.user = "qs@test.local"
            a2 = rt.frappe.get_doc(
                {
                    "doctype": "IPC Adjustment",
                    "source_certificate_type": "IPC Calculation",
                    "original_ipc_calculation": ipc1.name,
                    "adjustment_type": "Item Qty/Value Correction",
                    "financial_effect": "Carry Into Next IPC",
                    "reason": "Late audit correction on IPC-001 (-10 m3, -1500 adv, -500 ret)",
                    "advance_recovery_delta": "-1500",
                    "initial_retention_delta": "-500",
                    "affected_boq_items": [
                        {
                            "boq_item": "ITEM-F3",
                            "adjusted_qty": 90,
                            "negative_classification": "Quantity Movement",
                            "item_reason": "Audit disallowed 10 m3 on IPC-001",
                        }
                    ],
                }
            ).insert()
            pdf_a2 = env.add_private_pdf("IPC Adjustment", a2.name, "a2.pdf", b"%PDF-1.4\na2")
            a2.supporting_evidence = pdf_a2["file_url"]
            a2.save()
            rt.frappe.session.user = "finance@test.local"
            api.verify_ipc_adjustment_finance(a2.name)
            rt.frappe.session.user = "comm@test.local"
            api.approve_ipc_adjustment(a2.name)

            # Verify historical IPC-001 & IPC-002 stay frozen; policies & BOQ rollups update immediately (120 -> 110)
            ipc1_now = rt.frappe.get_doc("IPC Calculation", ipc1.name)
            ipc2_now = rt.frappe.get_doc("IPC Calculation", ipc2.name)
            self.assertEqual(ipc1_now.approved_snapshot_sha256, ipc1_hash)
            self.assertEqual(ipc2_now.approved_snapshot_sha256, ipc2_hash)
            self.assertEqual(
                Decimal(str(env.tables["Advance Recovery Policy"]["ADV-F3"]["remaining_advance_balance"])),
                Decimal("13300"),
            )
            self.assertEqual(
                Decimal(str(env.tables["Retention Policy"]["RET-I-F3"]["cumulative_balance"])),
                Decimal("1000"),
            )
            self.assertEqual(
                Decimal(str(env.tables["BOQ Item"]["ITEM-F3"]["quantity_certified"])), Decimal("110")
            )
            self.assertEqual(
                Decimal(str(env.tables["BOQ Header"]["BOQ-F3"]["total_certified_value"])), Decimal("110000")
            )

            # Prepare IPC-003 (+15 m3 new PM -> cum measured = 135) -> must incorporate A2 ONCE and NOT double-count A1!
            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-F3-3",
                    "boq_header": "BOQ-F3",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-04-15",
                    "period_cutoff_date": "2026-04-30",
                    "qs_accepted_on": "2026-04-20 10:00:00",
                    "lines": [
                        {
                            "name": "LF3-3",
                            "boq_item": "ITEM-F3",
                            "period_qty_delta": "15",
                            "location_ref": "Z",
                        }
                    ],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc3 = svc.prepare_ipc_calculation("BOQ-F3", "2026-04-01", "2026-04-30", cutoff_date="2026-04-30")
            self.assertEqual(Decimal(str(ipc3.items[0].prior_certified_cum_qty)), Decimal("110"))
            self.assertEqual(Decimal(str(ipc3.prior_cumulative_net_certified_work)), Decimal("110000"))
            self.assertEqual(json.loads(ipc3.applied_adjustment_names_json), [a2.name])
            sum3 = {r.component_type: r for r in ipc3.financial_summary}
            # 1000 + 200 (A1) + 2000 - 1500 (A2) = 1700 (= 15000 - 13300)
            self.assertEqual(
                Decimal(str(sum3["Advance Recovery"].cumulative_previous_amount)), Decimal("1700")
            )
            # 500 + 1000 - 500 (A2) = 1000 (= RET-I-F3 1000)
            self.assertEqual(
                Decimal(str(sum3["Initial Retention"].cumulative_previous_amount)), Decimal("1000")
            )

            # Open IPC-003 blocks approving any adjustment on the chain
            blocked_adj = api.create_ipc_adjustment(
                source_certificate_type="IPC Calculation",
                target_certificate_name=ipc1.name,
                adjustment_type="Financial Deduction/Retention Adjustment",
                financial_effect="Carry Into Next IPC",
                reason="Test open IPC block",
                advance_recovery_delta="50",
            )
            pdf_blk = env.add_private_pdf("IPC Adjustment", blocked_adj["name"], "blk.pdf", b"%PDF-1.4\nblk")
            blk_doc = rt.frappe.get_doc("IPC Adjustment", blocked_adj["name"])
            blk_doc.supporting_evidence = pdf_blk["file_url"]
            blk_doc.save()
            rt.frappe.session.user = "finance@test.local"
            api.verify_ipc_adjustment_finance(blocked_adj["name"])
            rt.frappe.session.user = "comm@test.local"
            with self.assertRaises(rt.frappe.ValidationError):
                api.approve_ipc_adjustment(blocked_adj["name"])

            # Approve IPC-003 -> prepare IPC-004 -> A2 is NOT double-counted
            env.add_private_pdf("IPC Calculation", ipc3.name, "f3_3.pdf", b"%PDF-1.4\nf3_3")
            rt.frappe.session.user = "qs@test.local"
            svc.submit_ipc_for_certification(ipc3.name)
            rt.frappe.session.user = "pm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc3.name)
            svc.record_consultant_certification(
                ipc3.name,
                owner_ipc_reference="OWN-F3-3",
                owner_ipc_document="/private/files/f3_3.pdf",
                consultant_certified_date="2026-05-01",
                summary_overrides=[
                    {
                        "component_type": "Advance Recovery",
                        "owner_certified_amount": "1000",
                        "approved_amount": "1000",
                    },
                    {
                        "component_type": "Initial Retention",
                        "owner_certified_amount": "500",
                        "approved_amount": "500",
                    },
                ],
                net_override_reason_code="DED_F3_3",
                net_override_reason="Period 3 deductions",
            )
            rt.frappe.session.user = "comm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc3.name)
            ipc3 = svc.approve_ipc_commercial(ipc3.name)

            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-F3-4",
                    "boq_header": "BOQ-F3",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-05-15",
                    "period_cutoff_date": "2026-05-31",
                    "qs_accepted_on": "2026-05-20 10:00:00",
                    "lines": [
                        {"name": "LF3-4", "boq_item": "ITEM-F3", "period_qty_delta": "5", "location_ref": "Z"}
                    ],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc4 = svc.prepare_ipc_calculation("BOQ-F3", "2026-05-01", "2026-05-31", cutoff_date="2026-05-31")
            self.assertEqual(json.loads(ipc4.applied_adjustment_names_json), [])
            self.assertEqual(Decimal(str(ipc4.items[0].prior_certified_cum_qty)), Decimal("135"))
            sum4 = {r.component_type: r for r in ipc4.financial_summary}
            self.assertEqual(
                Decimal(str(sum4["Advance Recovery"].cumulative_previous_amount)), Decimal("2700")
            )
            self.assertEqual(
                Decimal(str(sum4["Initial Retention"].cumulative_previous_amount)), Decimal("1500")
            )

        # Part 2: Multi-header Contract Certificate late correction (IPCC-001 corrected after IPCC-002)
        with _slice2c_runtime() as rt:
            seeded = _seed_contract_boq_and_ipcc1(rt)
            ipcc1 = seeded["ipcc1"]
            env = rt.env
            svc = rt.ipc_service
            api = rt.ipc_api

            # Approve IPCC-002 first
            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-SA-2C",
                    "boq_header": "BOQ-SA",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-03-10",
                    "period_cutoff_date": "2026-03-31",
                    "qs_accepted_on": "2026-03-15 10:00:00",
                    "lines": [{"name": "LSA2C", "boq_item": "ITEM-SA-1", "period_qty_delta": "10"}],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipcc2 = svc.prepare_contract_certificate(
                ["BOQ-SA", "BOQ-TA"],
                "2026-03-01",
                "2026-03-31",
                cutoff_date="2026-03-31",
                lead_boq_header="BOQ-SA",
                contract_reference="CTR-NM",
            )
            env.add_private_pdf("IPC Contract Certificate", ipcc2.name, "ct2.pdf", b"%PDF-1.4\nct2")
            svc.submit_contract_certificate(ipcc2.name)
            rt.frappe.session.user = "pm@test.local"
            _verify_finance(rt, "IPC Contract Certificate", ipcc2.name)
            svc.record_contract_consultant_certification(
                ipcc2.name,
                owner_ipc_reference="OWN-CT-2",
                owner_ipc_document="/private/files/ct2.pdf",
                consultant_certified_date="2026-04-02",
                summary_overrides=[
                    {
                        "component_type": "VAT Added",
                        "owner_certified_amount": "500.00",
                        "approved_amount": "500.00",
                    },
                    {
                        "component_type": "VAT Withheld",
                        "owner_certified_amount": "500.00",
                        "approved_amount": "500.00",
                    },
                    {
                        "component_type": "Advance Recovery",
                        "owner_certified_amount": "1500.00",
                        "approved_amount": "1500.00",
                    },
                    {
                        "component_type": "Initial Retention",
                        "owner_certified_amount": "500.00",
                        "approved_amount": "500.00",
                    },
                ],
                net_override_reason_code="DED_CT_2",
                net_override_reason="Period 2 deductions",
            )
            rt.frappe.session.user = "comm@test.local"
            _verify_finance(rt, "IPC Contract Certificate", ipcc2.name)
            ipcc2 = svc.approve_contract_certificate_commercial(ipcc2.name)
            # Cum after IPCC-002: BOQ-SA = 40 (40,000), BOQ-TA = 15 (7,500), total = 47,500;
            # Advance recovered = 3750 + 1500 = 5250 -> remaining = 14750; Initial Ret = 1250 + 500 = 1750

            # Now record late correction against OLDER IPCC-001 (-5 m3 on BOQ-SA = -5000, -500 adv, -250 ret)
            rt.frappe.session.user = "qs@test.local"
            late_ct = rt.frappe.get_doc(
                {
                    "doctype": "IPC Adjustment",
                    "source_certificate_type": "IPC Contract Certificate",
                    "original_contract_certificate": ipcc1.name,
                    "adjustment_type": "Item Qty/Value Correction",
                    "financial_effect": "Carry Into Next IPC",
                    "reason": "Late audit correction on IPCC-001",
                    "advance_recovery_delta": "-500",
                    "initial_retention_delta": "-250",
                    "affected_boq_items": [
                        {
                            "boq_item": "ITEM-SA-1",
                            "adjusted_qty": 25,
                            "negative_classification": "Quantity Movement",
                            "item_reason": "Disallowed 5 m3 on IPCC-001",
                        }
                    ],
                }
            ).insert()
            pdf_lct = env.add_private_pdf("IPC Adjustment", late_ct.name, "lct.pdf", b"%PDF-1.4\nlct")
            late_ct.supporting_evidence = pdf_lct["file_url"]
            late_ct.save()
            rt.frappe.session.user = "finance@test.local"
            api.verify_ipc_adjustment_finance(late_ct.name)
            rt.frappe.session.user = "comm@test.local"
            api.approve_ipc_adjustment(late_ct.name)

            # BOQ-SA immediately drops 40 -> 35; policies update immediately (adv rem = 15250, ret = 1500)
            self.assertEqual(
                Decimal(str(env.tables["BOQ Item"]["ITEM-SA-1"]["quantity_certified"])), Decimal("35")
            )
            self.assertEqual(
                Decimal(str(env.tables["Advance Recovery Policy"]["ADV-CT"]["remaining_advance_balance"])),
                Decimal("15250"),
            )
            self.assertEqual(
                Decimal(str(env.tables["Retention Policy"]["RET-INIT-CT"]["cumulative_balance"])),
                Decimal("1500"),
            )

            # IPCC-003 incorporates late_ct ONCE and reconciles to policies
            rt.frappe.session.user = "qs@test.local"
            ipcc3 = svc.prepare_contract_certificate(
                ["BOQ-SA", "BOQ-TA"],
                "2026-04-01",
                "2026-04-30",
                cutoff_date="2026-04-30",
                lead_boq_header="BOQ-SA",
                contract_reference="CTR-NM",
            )
            sa3 = next(
                rt.frappe.get_doc("IPC Calculation", m.ipc_calculation)
                for m in ipcc3.members
                if m.boq_header == "BOQ-SA"
            )
            self.assertEqual(Decimal(str(sa3.items[0].prior_certified_cum_qty)), Decimal("35"))
            self.assertEqual(Decimal(str(ipcc3.prior_cumulative_net_certified_work)), Decimal("42500"))
            self.assertEqual(json.loads(ipcc3.applied_adjustment_names_json), [late_ct.name])
            ct_sum3 = {r.component_type: r for r in ipcc3.financial_summary}
            self.assertEqual(
                Decimal(str(ct_sum3["Advance Recovery"].cumulative_previous_amount)), Decimal("4750")
            )
            self.assertEqual(
                Decimal(str(ct_sum3["Initial Retention"].cumulative_previous_amount)), Decimal("1500")
            )

    def test_two_corrections_to_same_item_use_effective_baseline_and_invalidate_stale_finance_review(self):
        # Part 1: Exact reviewer numbers (100 units x EGP 10 = EGP 1,000) — sequential Desk workflow
        with _slice2c_runtime() as rt:
            _seed_roles_and_master(rt.env)
            env = rt.env
            svc = rt.ipc_service
            api = rt.ipc_api

            env.insert_raw(
                "BOQ Header",
                {
                    "name": "BOQ-STK-1",
                    "title": "Stacked Correction Sequential",
                    "project": "PROJ-NM",
                    "status": "Locked",
                },
            )
            env.insert_raw(
                "BOQ Structure",
                {"name": "STR-STK-1", "boq_header": "BOQ-STK-1", "wbs_code": "1.1", "title": "Works"},
            )
            env.insert_raw(
                "BOQ Item",
                {
                    "name": "ITEM-STK-1",
                    "boq_header": "BOQ-STK-1",
                    "structure": "STR-STK-1",
                    "unit": "m3",
                    "quantity": "200",
                    "original_qty": "200",
                    "contract_unit_price": "10",
                    "factor": "1",
                    "is_variation_item": 0,
                    "quantity_certified": "0",
                },
            )
            env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-STK-1",
                    "boq_header": "BOQ-STK-1",
                    "project": "PROJ-NM",
                    "contract_reference": "CTR-STK-1",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "deduction_mode": "weighted",
                    "prices_include_vat": 0,
                    "vat_rate_pct": "0",
                    "vat_withholding_applies": 0,
                    "negative_ipc_invoicing_enabled": 0,
                    "ipc_numbering_policy": "IPC-{boq_header}-{###}",
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "rounding_tolerance": "0.01",
                    "approval_state": "Active",
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc0 = svc.create_opening_baseline_ipc("BOQ-STK-1", "2026-01-01")
            rt.frappe.session.user = "finance@test.local"
            svc.verify_opening_baseline_finance(ipc0.name)
            rt.frappe.session.user = "comm@test.local"
            svc.lock_opening_baseline_ipc(ipc0.name)

            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-STK-1",
                    "boq_header": "BOQ-STK-1",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-02-15",
                    "period_cutoff_date": "2026-02-28",
                    "qs_accepted_on": "2026-02-20 10:00:00",
                    "lines": [
                        {
                            "name": "LSTK1",
                            "boq_item": "ITEM-STK-1",
                            "period_qty_delta": "100",
                            "location_ref": "Z",
                        }
                    ],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc1 = svc.prepare_ipc_calculation(
                "BOQ-STK-1", "2026-01-02", "2026-02-28", cutoff_date="2026-02-28"
            )
            env.add_private_pdf("IPC Calculation", ipc1.name, "stk1.pdf", b"%PDF-1.4\nstk1")
            svc.submit_ipc_for_certification(ipc1.name)
            rt.frappe.session.user = "pm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc1.name)
            svc.record_consultant_certification(
                ipc1.name,
                owner_ipc_reference="OWN-STK-1",
                owner_ipc_document="/private/files/stk1.pdf",
                consultant_certified_date="2026-03-01",
            )
            rt.frappe.session.user = "comm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc1.name)
            ipc1 = svc.approve_ipc_commercial(ipc1.name)
            ipc1_hash = ipc1.approved_snapshot_sha256
            self.assertEqual(Decimal(str(ipc1.cumulative_net_certified_work)), Decimal("1000"))
            self.assertEqual(Decimal(str(ipc1.approved_net_payable)), Decimal("1000"))

            # First correction: 100 -> 90 (delta -10, value -100)
            rt.frappe.session.user = "qs@test.local"
            adj1 = rt.frappe.get_doc(
                {
                    "doctype": "IPC Adjustment",
                    "source_certificate_type": "IPC Calculation",
                    "original_ipc_calculation": ipc1.name,
                    "adjustment_type": "Item Qty/Value Correction",
                    "financial_effect": "Carry Into Next IPC",
                    "reason": "First correction 100 -> 90",
                    "affected_boq_items": [
                        {
                            "boq_item": "ITEM-STK-1",
                            "adjusted_qty": 90,
                            "negative_classification": "Quantity Movement",
                            "item_reason": "First deduction",
                        }
                    ],
                }
            ).insert()
            pdf_s1 = env.add_private_pdf("IPC Adjustment", adj1.name, "stk_a1.pdf", b"%PDF-1.4\nstka1")
            adj1.supporting_evidence = pdf_s1["file_url"]
            adj1.save()
            rt.frappe.session.user = "finance@test.local"
            api.verify_ipc_adjustment_finance(adj1.name)
            rt.frappe.session.user = "comm@test.local"
            res1 = api.approve_ipc_adjustment(adj1.name)
            self.assertEqual(
                Decimal(str(res1["affected_boq_items"][0]["prior_approved_qty"])), Decimal("100")
            )
            self.assertEqual(Decimal(str(res1["affected_boq_items"][0]["adjusted_qty"])), Decimal("90"))
            self.assertEqual(Decimal(str(res1["affected_boq_items"][0]["delta_qty"])), Decimal("-10"))

            # Second correction on the SAME certificate: 90 -> 80 (delta -10, NOT 100 -> 80 / delta -20!)
            rt.frappe.session.user = "qs@test.local"
            adj2 = rt.frappe.get_doc(
                {
                    "doctype": "IPC Adjustment",
                    "source_certificate_type": "IPC Calculation",
                    "original_ipc_calculation": ipc1.name,
                    "adjustment_type": "Item Qty/Value Correction",
                    "financial_effect": "Carry Into Next IPC",
                    "reason": "Second correction 90 -> 80",
                    "affected_boq_items": [
                        {
                            "boq_item": "ITEM-STK-1",
                            "adjusted_qty": 80,
                            "negative_classification": "Quantity Movement",
                            "item_reason": "Second deduction",
                        }
                    ],
                }
            ).insert()
            self.assertEqual(Decimal(str(adj2.affected_boq_items[0].prior_approved_qty)), Decimal("90"))
            self.assertEqual(Decimal(str(adj2.affected_boq_items[0].adjusted_qty)), Decimal("80"))
            self.assertEqual(Decimal(str(adj2.affected_boq_items[0].delta_qty)), Decimal("-10"))
            self.assertEqual(Decimal(str(adj2.affected_boq_items[0].prior_approved_value)), Decimal("900"))
            self.assertEqual(Decimal(str(adj2.affected_boq_items[0].adjusted_value)), Decimal("800"))
            self.assertEqual(Decimal(str(adj2.affected_boq_items[0].variance_value)), Decimal("-100"))
            self.assertEqual(Decimal(str(adj2.prior_approved_gross)), Decimal("900"))
            self.assertEqual(Decimal(str(adj2.adjusted_gross)), Decimal("800"))
            self.assertEqual(Decimal(str(adj2.gross_variance)), Decimal("-100"))
            self.assertEqual(Decimal(str(adj2.prior_approved_net_payable)), Decimal("900"))
            self.assertEqual(Decimal(str(adj2.adjusted_net_payable)), Decimal("800"))
            self.assertEqual(Decimal(str(adj2.variance)), Decimal("-100"))

            pdf_s2 = env.add_private_pdf("IPC Adjustment", adj2.name, "stk_a2.pdf", b"%PDF-1.4\nstka2")
            adj2.supporting_evidence = pdf_s2["file_url"]
            adj2.save()
            rt.frappe.session.user = "finance@test.local"
            api.verify_ipc_adjustment_finance(adj2.name)
            rt.frappe.session.user = "comm@test.local"
            res2 = api.approve_ipc_adjustment(adj2.name)
            self.assertEqual(Decimal(str(res2["affected_boq_items"][0]["prior_approved_qty"])), Decimal("90"))
            self.assertEqual(Decimal(str(res2["affected_boq_items"][0]["delta_qty"])), Decimal("-10"))

            ipc1.reload()
            self.assertEqual(ipc1.approved_snapshot_sha256, ipc1_hash)
            self.assertEqual(
                Decimal(str(env.tables["BOQ Item"]["ITEM-STK-1"]["quantity_certified"])), Decimal("80")
            )
            self.assertEqual(
                Decimal(str(env.tables["BOQ Header"]["BOQ-STK-1"]["total_certified_value"])), Decimal("800")
            )

            # Next certificate IPC-002 opens at 80 units / EGP 800 (NOT 70 units / EGP 700!)
            rt.frappe.session.user = "qs@test.local"
            ipc2 = svc.prepare_ipc_calculation(
                "BOQ-STK-1", "2026-03-01", "2026-03-31", cutoff_date="2026-03-31"
            )
            self.assertEqual(Decimal(str(ipc2.items[0].prior_certified_cum_qty)), Decimal("80"))
            self.assertEqual(Decimal(str(ipc2.items[0].prior_approved_cum_value)), Decimal("800"))
            self.assertEqual(Decimal(str(ipc2.prior_cumulative_net_certified_work)), Decimal("800"))
            self.assertEqual(json.loads(ipc2.applied_adjustment_names_json), sorted([adj1.name, adj2.name]))

        # Part 2: Concurrent Finance review before first approval invalidates stale stamp + Desk save
        with _slice2c_runtime() as rt:
            _seed_roles_and_master(rt.env)
            env = rt.env
            svc = rt.ipc_service
            api = rt.ipc_api

            env.insert_raw(
                "BOQ Header",
                {
                    "name": "BOQ-STK-2",
                    "title": "Stacked Concurrent Finance",
                    "project": "PROJ-NM",
                    "status": "Locked",
                },
            )
            env.insert_raw(
                "BOQ Structure",
                {"name": "STR-STK-2", "boq_header": "BOQ-STK-2", "wbs_code": "1.1", "title": "Works"},
            )
            env.insert_raw(
                "BOQ Item",
                {
                    "name": "ITEM-STK-2",
                    "boq_header": "BOQ-STK-2",
                    "structure": "STR-STK-2",
                    "unit": "m3",
                    "quantity": "200",
                    "original_qty": "200",
                    "contract_unit_price": "10",
                    "factor": "1",
                    "is_variation_item": 0,
                    "quantity_certified": "0",
                },
            )
            env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-STK-2",
                    "boq_header": "BOQ-STK-2",
                    "project": "PROJ-NM",
                    "contract_reference": "CTR-STK-2",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "deduction_mode": "weighted",
                    "prices_include_vat": 0,
                    "vat_rate_pct": "0",
                    "vat_withholding_applies": 0,
                    "negative_ipc_invoicing_enabled": 0,
                    "ipc_numbering_policy": "IPC-{boq_header}-{###}",
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "rounding_tolerance": "0.01",
                    "approval_state": "Active",
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc0 = svc.create_opening_baseline_ipc("BOQ-STK-2", "2026-01-01")
            rt.frappe.session.user = "finance@test.local"
            svc.verify_opening_baseline_finance(ipc0.name)
            rt.frappe.session.user = "comm@test.local"
            svc.lock_opening_baseline_ipc(ipc0.name)

            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-STK-2",
                    "boq_header": "BOQ-STK-2",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-02-15",
                    "period_cutoff_date": "2026-02-28",
                    "qs_accepted_on": "2026-02-20 10:00:00",
                    "lines": [
                        {
                            "name": "LSTK2",
                            "boq_item": "ITEM-STK-2",
                            "period_qty_delta": "100",
                            "location_ref": "Z",
                        }
                    ],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc1 = svc.prepare_ipc_calculation(
                "BOQ-STK-2", "2026-01-02", "2026-02-28", cutoff_date="2026-02-28"
            )
            env.add_private_pdf("IPC Calculation", ipc1.name, "stk2.pdf", b"%PDF-1.4\nstk2")
            svc.submit_ipc_for_certification(ipc1.name)
            rt.frappe.session.user = "pm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc1.name)
            svc.record_consultant_certification(
                ipc1.name,
                owner_ipc_reference="OWN-STK-2",
                owner_ipc_document="/private/files/stk2.pdf",
                consultant_certified_date="2026-03-01",
            )
            rt.frappe.session.user = "comm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc1.name)
            ipc1 = svc.approve_ipc_commercial(ipc1.name)

            # Draft THREE concurrent adjustments against baseline 100 BEFORE any is approved
            rt.frappe.session.user = "qs@test.local"
            c1 = api.create_ipc_adjustment(
                source_certificate_type="IPC Calculation",
                target_certificate_name=ipc1.name,
                adjustment_type="Item Qty/Value Correction",
                financial_effect="Carry Into Next IPC",
                reason="Concurrent correction 1 -> 90",
                affected_boq_items=[
                    {
                        "boq_item": "ITEM-STK-2",
                        "adjusted_qty": 90,
                        "negative_classification": "Quantity Movement",
                        "item_reason": "Concurrent deduction 1",
                    }
                ],
            )
            c2 = api.create_ipc_adjustment(
                source_certificate_type="IPC Calculation",
                target_certificate_name=ipc1.name,
                adjustment_type="Item Qty/Value Correction",
                financial_effect="Carry Into Next IPC",
                reason="Concurrent correction 2 -> 80",
                affected_boq_items=[
                    {
                        "boq_item": "ITEM-STK-2",
                        "adjusted_qty": 80,
                        "negative_classification": "Quantity Movement",
                        "item_reason": "Concurrent deduction 2",
                    }
                ],
            )
            c2b = rt.frappe.get_doc(
                {
                    "doctype": "IPC Adjustment",
                    "source_certificate_type": "IPC Calculation",
                    "original_ipc_calculation": ipc1.name,
                    "adjustment_type": "Item Qty/Value Correction",
                    "financial_effect": "Carry Into Next IPC",
                    "reason": "Concurrent Desk check -> 85",
                    "affected_boq_items": [
                        {
                            "boq_item": "ITEM-STK-2",
                            "adjusted_qty": 85,
                            "negative_classification": "Quantity Movement",
                            "item_reason": "Concurrent Desk deduction",
                        }
                    ],
                }
            ).insert()

            pdf_c1 = env.add_private_pdf("IPC Adjustment", c1["name"], "c1.pdf", b"%PDF-1.4\nc1")
            pdf_c2 = env.add_private_pdf("IPC Adjustment", c2["name"], "c2.pdf", b"%PDF-1.4\nc2")
            pdf_c2b = env.add_private_pdf("IPC Adjustment", c2b.name, "c2b.pdf", b"%PDF-1.4\nc2b")
            for name_val, url in (
                (c1["name"], pdf_c1["file_url"]),
                (c2["name"], pdf_c2["file_url"]),
                (c2b.name, pdf_c2b["file_url"]),
            ):
                d = rt.frappe.get_doc("IPC Adjustment", name_val)
                d.supporting_evidence = url
                d.save()

            # Finance verifies all three BEFORE c1 is approved (so c2 & c2b bind baseline 100!)
            rt.frappe.session.user = "finance@test.local"
            api.verify_ipc_adjustment_finance(c1["name"])
            c2_fin1 = api.verify_ipc_adjustment_finance(c2["name"])
            c2_old_hash = c2_fin1["finance_verified_snapshot_sha256"]
            self.assertEqual(
                Decimal(str(c2_fin1["affected_boq_items"][0]["prior_approved_qty"])), Decimal("100")
            )
            self.assertEqual(Decimal(str(c2_fin1["affected_boq_items"][0]["delta_qty"])), Decimal("-20"))
            api.verify_ipc_adjustment_finance(c2b.name)

            # Commercial approves c1 -> baseline shifts from 100 to 90
            rt.frappe.session.user = "comm@test.local"
            api.approve_ipc_adjustment(c1["name"])

            # Attempting to approve c2 under its old Finance stamp MUST FAIL!
            with self.assertRaises(rt.frappe.ValidationError):
                api.approve_ipc_adjustment(c2["name"])

            # Re-saving c2b in Desk without even changing inputs auto-clears stale Finance stamp
            rt.frappe.session.user = "qs@test.local"
            c2b_doc = rt.frappe.get_doc("IPC Adjustment", c2b.name)
            c2b_doc.save()
            self.assertEqual(Decimal(str(c2b_doc.affected_boq_items[0].prior_approved_qty)), Decimal("90"))
            self.assertEqual(Decimal(str(c2b_doc.affected_boq_items[0].delta_qty)), Decimal("-5"))
            self.assertFalse(c2b_doc.finance_verified_by)
            self.assertFalse(c2b_doc.finance_verified_snapshot_sha256)

            # Finance re-verifies c2 -> updates baseline to 90 -> 80 (-10 / -100) and binds new hash
            rt.frappe.session.user = "finance@test.local"
            c2_fin2 = api.verify_ipc_adjustment_finance(c2["name"])
            self.assertNotEqual(c2_fin2["finance_verified_snapshot_sha256"], c2_old_hash)
            self.assertEqual(
                Decimal(str(c2_fin2["affected_boq_items"][0]["prior_approved_qty"])), Decimal("90")
            )
            self.assertEqual(Decimal(str(c2_fin2["affected_boq_items"][0]["adjusted_qty"])), Decimal("80"))
            self.assertEqual(Decimal(str(c2_fin2["affected_boq_items"][0]["delta_qty"])), Decimal("-10"))
            self.assertEqual(
                Decimal(str(c2_fin2["affected_boq_items"][0]["prior_approved_value"])), Decimal("900")
            )
            self.assertEqual(Decimal(str(c2_fin2["affected_boq_items"][0]["adjusted_value"])), Decimal("800"))
            self.assertEqual(
                Decimal(str(c2_fin2["affected_boq_items"][0]["variance_value"])), Decimal("-100")
            )
            self.assertEqual(Decimal(str(c2_fin2["prior_approved_gross"])), Decimal("900"))
            self.assertEqual(Decimal(str(c2_fin2["adjusted_gross"])), Decimal("800"))
            self.assertEqual(Decimal(str(c2_fin2["gross_variance"])), Decimal("-100"))
            self.assertEqual(Decimal(str(c2_fin2["prior_approved_net_payable"])), Decimal("900"))
            self.assertEqual(Decimal(str(c2_fin2["adjusted_net_payable"])), Decimal("800"))
            self.assertEqual(Decimal(str(c2_fin2["variance"])), Decimal("-100"))

            # Commercial approves c2 -> succeeds, BOQ drops to 80 / 800, IPC-002 opens at 80 / 800!
            rt.frappe.session.user = "comm@test.local"
            c2_app = api.approve_ipc_adjustment(c2["name"])
            self.assertEqual(c2_app["status"], "Approved")
            self.assertEqual(
                Decimal(str(env.tables["BOQ Item"]["ITEM-STK-2"]["quantity_certified"])), Decimal("80")
            )
            self.assertEqual(
                Decimal(str(env.tables["BOQ Header"]["BOQ-STK-2"]["total_certified_value"])), Decimal("800")
            )

            rt.frappe.session.user = "qs@test.local"
            ipc2 = svc.prepare_ipc_calculation(
                "BOQ-STK-2", "2026-03-01", "2026-03-31", cutoff_date="2026-03-31"
            )
            self.assertEqual(Decimal(str(ipc2.items[0].prior_certified_cum_qty)), Decimal("80"))
            self.assertEqual(Decimal(str(ipc2.items[0].prior_approved_cum_value)), Decimal("800"))
            self.assertEqual(Decimal(str(ipc2.prior_cumulative_net_certified_work)), Decimal("800"))
            self.assertEqual(json.loads(ipc2.applied_adjustment_names_json), sorted([c1["name"], c2["name"]]))

        # Part 3: Multi-header Contract Certificate stacked concurrent corrections + policy deltas
        with _slice2c_runtime() as rt:
            seeded = _seed_contract_boq_and_ipcc1(rt)
            ipcc1 = seeded["ipcc1"]
            env = rt.env
            svc = rt.ipc_service
            api = rt.ipc_api
            # ITEM-SA-1 starts at 30 m3 x 1000 = 30,000, ipcc1 total gross = 37,500
            rt.frappe.session.user = "qs@test.local"
            ct1 = api.create_ipc_adjustment(
                source_certificate_type="IPC Contract Certificate",
                target_certificate_name=ipcc1.name,
                adjustment_type="Item Qty/Value Correction",
                financial_effect="Carry Into Next IPC",
                reason="Contract correction 1: 30 -> 25",
                advance_recovery_delta="-500",
                affected_boq_items=[
                    {
                        "boq_item": "ITEM-SA-1",
                        "adjusted_qty": 25,
                        "negative_classification": "Quantity Movement",
                        "item_reason": "First contract reduction",
                    }
                ],
            )
            ct2 = api.create_ipc_adjustment(
                source_certificate_type="IPC Contract Certificate",
                target_certificate_name=ipcc1.name,
                adjustment_type="Item Qty/Value Correction",
                financial_effect="Carry Into Next IPC",
                reason="Contract correction 2: -> 20",
                advance_recovery_delta="-500",
                affected_boq_items=[
                    {
                        "boq_item": "ITEM-SA-1",
                        "adjusted_qty": 20,
                        "negative_classification": "Quantity Movement",
                        "item_reason": "Second contract reduction",
                    }
                ],
            )
            p_ct1 = env.add_private_pdf("IPC Adjustment", ct1["name"], "ct_a1.pdf", b"%PDF-1.4\ncta1")
            p_ct2 = env.add_private_pdf("IPC Adjustment", ct2["name"], "ct_a2.pdf", b"%PDF-1.4\ncta2")
            for n_val, u_val in ((ct1["name"], p_ct1["file_url"]), (ct2["name"], p_ct2["file_url"])):
                d_ct = rt.frappe.get_doc("IPC Adjustment", n_val)
                d_ct.supporting_evidence = u_val
                d_ct.save()

            rt.frappe.session.user = "finance@test.local"
            api.verify_ipc_adjustment_finance(ct1["name"])
            api.verify_ipc_adjustment_finance(ct2["name"])

            rt.frappe.session.user = "comm@test.local"
            api.approve_ipc_adjustment(ct1["name"])
            with self.assertRaises(rt.frappe.ValidationError):
                api.approve_ipc_adjustment(ct2["name"])

            rt.frappe.session.user = "finance@test.local"
            ct2_re = api.verify_ipc_adjustment_finance(ct2["name"])
            self.assertEqual(
                Decimal(str(ct2_re["affected_boq_items"][0]["prior_approved_qty"])), Decimal("25")
            )
            self.assertEqual(Decimal(str(ct2_re["affected_boq_items"][0]["delta_qty"])), Decimal("-5"))
            self.assertEqual(Decimal(str(ct2_re["gross_variance"])), Decimal("-5000"))
            # net variance = -5000 - (-500) = -4500 (NOT stale -10000 + 500 = -9500!)
            self.assertEqual(Decimal(str(ct2_re["variance"])), Decimal("-4500"))

            rt.frappe.session.user = "comm@test.local"
            api.approve_ipc_adjustment(ct2["name"])
            self.assertEqual(
                Decimal(str(env.tables["BOQ Item"]["ITEM-SA-1"]["quantity_certified"])), Decimal("20")
            )
            rt.frappe.session.user = "qs@test.local"
            ipcc2 = svc.prepare_contract_certificate(
                ["BOQ-SA", "BOQ-TA"],
                "2026-03-01",
                "2026-03-31",
                cutoff_date="2026-03-31",
                lead_boq_header="BOQ-SA",
                contract_reference="CTR-NM",
            )
            sa2 = next(
                rt.frappe.get_doc("IPC Calculation", m.ipc_calculation)
                for m in ipcc2.members
                if m.boq_header == "BOQ-SA"
            )
            self.assertEqual(Decimal(str(sa2.items[0].prior_certified_cum_qty)), Decimal("20"))
            self.assertEqual(Decimal(str(sa2.items[0].prior_approved_cum_value)), Decimal("20000"))
            self.assertEqual(Decimal(str(ipcc2.prior_cumulative_net_certified_work)), Decimal("27500"))

    def test_manual_vs_calculated_cash_due_preserved_across_retention_baseline_shift(self):
        # Part 1: Two API drafts + two Desk drafts starting at EGP 800, separate +50 retention shift -> approve manual
        with _slice2c_runtime() as rt:
            _seed_roles_and_master(rt.env)
            env = rt.env
            svc = rt.ipc_service
            api = rt.ipc_api

            env.insert_raw(
                "BOQ Header",
                {
                    "name": "BOQ-CASH-1",
                    "title": "Cash Due Manual vs Calculated",
                    "project": "PROJ-NM",
                    "status": "Locked",
                },
            )
            env.insert_raw(
                "BOQ Structure",
                {"name": "STR-CASH-1", "boq_header": "BOQ-CASH-1", "wbs_code": "1.1", "title": "Works"},
            )
            env.insert_raw(
                "BOQ Item",
                {
                    "name": "ITEM-CASH-1",
                    "boq_header": "BOQ-CASH-1",
                    "structure": "STR-CASH-1",
                    "unit": "m3",
                    "quantity": "200",
                    "original_qty": "200",
                    "contract_unit_price": "10",
                    "factor": "1",
                    "is_variation_item": 0,
                    "quantity_certified": "0",
                },
            )
            env.insert_raw(
                "Retention Policy",
                {
                    "name": "RET-I-CASH-1",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-CASH-1",
                    "commercial_profile": "PROF-CASH-1",
                    "retention_type": "Initial Retention",
                    "percentage": "0",
                    "cumulative_balance": "0.00",
                },
            )
            env.insert_raw(
                "Retention Policy",
                {
                    "name": "RET-F-CASH-1",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-CASH-1",
                    "commercial_profile": "PROF-CASH-1",
                    "retention_type": "Final Retention",
                    "percentage": "0",
                    "cumulative_balance": "0.00",
                },
            )
            env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-CASH-1",
                    "boq_header": "BOQ-CASH-1",
                    "project": "PROJ-NM",
                    "contract_reference": "CTR-CASH-1",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "deduction_mode": "weighted",
                    "prices_include_vat": 0,
                    "vat_rate_pct": "0",
                    "vat_withholding_applies": 0,
                    "negative_ipc_invoicing_enabled": 0,
                    "initial_retention_policy_reference": "RET-I-CASH-1",
                    "final_retention_policy_reference": "RET-F-CASH-1",
                    "ipc_numbering_policy": "IPC-{boq_header}-{###}",
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "rounding_tolerance": "0.01",
                    "approval_state": "Active",
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc0 = svc.create_opening_baseline_ipc("BOQ-CASH-1", "2026-01-01")
            rt.frappe.session.user = "finance@test.local"
            svc.verify_opening_baseline_finance(ipc0.name)
            rt.frappe.session.user = "comm@test.local"
            svc.lock_opening_baseline_ipc(ipc0.name)

            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-CASH-1",
                    "boq_header": "BOQ-CASH-1",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-02-15",
                    "period_cutoff_date": "2026-02-28",
                    "qs_accepted_on": "2026-02-20 10:00:00",
                    "lines": [
                        {
                            "name": "LCASH1",
                            "boq_item": "ITEM-CASH-1",
                            "period_qty_delta": "100",
                            "location_ref": "Z",
                        }
                    ],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc1 = svc.prepare_ipc_calculation(
                "BOQ-CASH-1", "2026-01-02", "2026-02-28", cutoff_date="2026-02-28"
            )
            env.add_private_pdf("IPC Calculation", ipc1.name, "cash1.pdf", b"%PDF-1.4\ncash1")
            svc.submit_ipc_for_certification(ipc1.name)
            rt.frappe.session.user = "pm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc1.name)
            svc.record_consultant_certification(
                ipc1.name,
                owner_ipc_reference="OWN-CASH-1",
                owner_ipc_document="/private/files/cash1.pdf",
                consultant_certified_date="2026-03-01",
            )
            rt.frappe.session.user = "comm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc1.name)
            ipc1 = svc.approve_ipc_commercial(ipc1.name)
            self.assertEqual(Decimal(str(ipc1.approved_net_payable)), Decimal("1000"))

            # Create two API drafts starting at EGP 800 (which equals formula 1000 - 200 right now!):
            # 1) manual_adj with explicit adjusted_net_payable="800"
            # 2) calc_adj with adjusted_net_payable omitted
            rt.frappe.session.user = "qs@test.local"
            manual_adj = api.create_ipc_adjustment(
                source_certificate_type="IPC Calculation",
                target_certificate_name=ipc1.name,
                adjustment_type="Item Qty/Value Correction",
                financial_effect="Carry Into Next IPC",
                reason="Manual EGP 800 settlement",
                adjusted_net_payable="800",
                affected_boq_items=[
                    {
                        "boq_item": "ITEM-CASH-1",
                        "adjusted_qty": 80,
                        "negative_classification": "Quantity Movement",
                        "item_reason": "Agreed cap at 80 units / EGP 800 due",
                    }
                ],
            )
            calc_adj = api.create_ipc_adjustment(
                source_certificate_type="IPC Calculation",
                target_certificate_name=ipc1.name,
                adjustment_type="Item Qty/Value Correction",
                financial_effect="Carry Into Next IPC",
                reason="Calculated EGP 800 adjustment",
                affected_boq_items=[
                    {
                        "boq_item": "ITEM-CASH-1",
                        "adjusted_qty": 80,
                        "negative_classification": "Quantity Movement",
                        "item_reason": "Formula-derived cash adjustment",
                    }
                ],
            )
            # Also create two Desk drafts starting at EGP 800 (manual vs calculated)
            desk_manual = rt.frappe.get_doc(
                {
                    "doctype": "IPC Adjustment",
                    "source_certificate_type": "IPC Calculation",
                    "original_ipc_calculation": ipc1.name,
                    "adjustment_type": "Item Qty/Value Correction",
                    "financial_effect": "Carry Into Next IPC",
                    "reason": "Desk manual EGP 800",
                    "adjusted_net_payable": "800",
                    "adjusted_net_payable_is_manual": 1,
                    "affected_boq_items": [
                        {
                            "boq_item": "ITEM-CASH-1",
                            "adjusted_qty": 80,
                            "negative_classification": "Quantity Movement",
                            "item_reason": "Desk manual cash due",
                        }
                    ],
                }
            ).insert()
            desk_calc = rt.frappe.get_doc(
                {
                    "doctype": "IPC Adjustment",
                    "source_certificate_type": "IPC Calculation",
                    "original_ipc_calculation": ipc1.name,
                    "adjustment_type": "Item Qty/Value Correction",
                    "financial_effect": "Carry Into Next IPC",
                    "reason": "Desk calculated EGP 800",
                    "affected_boq_items": [
                        {
                            "boq_item": "ITEM-CASH-1",
                            "adjusted_qty": 80,
                            "negative_classification": "Quantity Movement",
                            "item_reason": "Desk auto cash due",
                        }
                    ],
                }
            ).insert()

            self.assertEqual(manual_adj["adjusted_net_payable_is_manual"], 1)
            self.assertEqual(calc_adj["adjusted_net_payable_is_manual"], 0)
            self.assertEqual(desk_manual.adjusted_net_payable_is_manual, 1)
            self.assertEqual(desk_calc.adjusted_net_payable_is_manual, 0)

            for name_val, fname in (
                (manual_adj["name"], "cm1.pdf"),
                (calc_adj["name"], "cc1.pdf"),
                (desk_manual.name, "cdm1.pdf"),
                (desk_calc.name, "cdc1.pdf"),
            ):
                p = env.add_private_pdf("IPC Adjustment", name_val, fname, b"%PDF-1.4\npdf")
                d = rt.frappe.get_doc("IPC Adjustment", name_val)
                d.supporting_evidence = p["file_url"]
                d.save()

            # Verify flags survived Desk save with PDF attachment
            self.assertEqual(
                rt.frappe.get_doc("IPC Adjustment", manual_adj["name"]).adjusted_net_payable_is_manual, 1
            )
            self.assertEqual(
                rt.frappe.get_doc("IPC Adjustment", calc_adj["name"]).adjusted_net_payable_is_manual, 0
            )

            # Finance verifies all four BEFORE the separate EGP 50 retention correction
            rt.frappe.session.user = "finance@test.local"
            fin_man_before = api.verify_ipc_adjustment_finance(manual_adj["name"])
            fin_calc_before = api.verify_ipc_adjustment_finance(calc_adj["name"])
            api.verify_ipc_adjustment_finance(desk_manual.name)
            api.verify_ipc_adjustment_finance(desk_calc.name)
            old_man_hash = fin_man_before["finance_verified_snapshot_sha256"]
            old_calc_hash = fin_calc_before["finance_verified_snapshot_sha256"]

            # Approve separate EGP 50 retention correction -> prior_approved_net_payable shifts 1000 -> 950
            rt.frappe.session.user = "qs@test.local"
            ret_adj = api.create_ipc_adjustment(
                source_certificate_type="IPC Calculation",
                target_certificate_name=ipc1.name,
                adjustment_type="Financial Deduction/Retention Adjustment",
                financial_effect="Carry Into Next IPC",
                reason="Separate EGP 50 retention correction",
                initial_retention_delta="50",
            )
            p_ret = env.add_private_pdf("IPC Adjustment", ret_adj["name"], "ret50.pdf", b"%PDF-1.4\nret50")
            ret_doc = rt.frappe.get_doc("IPC Adjustment", ret_adj["name"])
            ret_doc.supporting_evidence = p_ret["file_url"]
            ret_doc.save()
            rt.frappe.session.user = "finance@test.local"
            api.verify_ipc_adjustment_finance(ret_adj["name"])
            rt.frappe.session.user = "comm@test.local"
            ret_app = api.approve_ipc_adjustment(ret_adj["name"])
            self.assertEqual(Decimal(str(ret_app["variance"])), Decimal("-50"))

            # BOTH drafts fail commercial approval under their pre-retention Finance stamps!
            with self.assertRaises(rt.frappe.ValidationError):
                api.approve_ipc_adjustment(manual_adj["name"])
            with self.assertRaises(rt.frappe.ValidationError):
                api.approve_ipc_adjustment(calc_adj["name"])

            # Fresh Finance review:
            # - Manual draft retains EGP 800 (variance -150 against new prior_net 950)
            # - Calculated draft updates to EGP 750 (variance -200 against new prior_net 950)
            rt.frappe.session.user = "finance@test.local"
            fin_man_after = api.verify_ipc_adjustment_finance(manual_adj["name"])
            fin_calc_after = api.verify_ipc_adjustment_finance(calc_adj["name"])
            self.assertNotEqual(fin_man_after["finance_verified_snapshot_sha256"], old_man_hash)
            self.assertNotEqual(fin_calc_after["finance_verified_snapshot_sha256"], old_calc_hash)
            self.assertEqual(Decimal(str(fin_man_after["prior_approved_net_payable"])), Decimal("950"))
            self.assertEqual(Decimal(str(fin_man_after["adjusted_net_payable"])), Decimal("800"))
            self.assertEqual(fin_man_after["adjusted_net_payable_is_manual"], 1)
            self.assertEqual(Decimal(str(fin_man_after["variance"])), Decimal("-150"))

            self.assertEqual(Decimal(str(fin_calc_after["prior_approved_net_payable"])), Decimal("950"))
            self.assertEqual(Decimal(str(fin_calc_after["adjusted_net_payable"])), Decimal("750"))
            self.assertEqual(fin_calc_after["adjusted_net_payable_is_manual"], 0)
            self.assertEqual(Decimal(str(fin_calc_after["variance"])), Decimal("-200"))

            # Desk save behavior after baseline shift + explicit flag toggle
            rt.frappe.session.user = "qs@test.local"
            dm_reloaded = rt.frappe.get_doc("IPC Adjustment", desk_manual.name)
            dm_reloaded.save()
            self.assertEqual(Decimal(str(dm_reloaded.adjusted_net_payable)), Decimal("800"))
            self.assertEqual(dm_reloaded.adjusted_net_payable_is_manual, 1)
            self.assertEqual(Decimal(str(dm_reloaded.variance)), Decimal("-150"))
            self.assertFalse(dm_reloaded.finance_verified_by)

            dc_reloaded = rt.frappe.get_doc("IPC Adjustment", desk_calc.name)
            dc_reloaded.save()
            self.assertEqual(Decimal(str(dc_reloaded.adjusted_net_payable)), Decimal("750"))
            self.assertEqual(dc_reloaded.adjusted_net_payable_is_manual, 0)
            self.assertEqual(Decimal(str(dc_reloaded.variance)), Decimal("-200"))
            self.assertFalse(dc_reloaded.finance_verified_by)

            # Toggling manual off recalculates Desk manual draft to 750
            dm_reloaded.adjusted_net_payable_is_manual = 0
            dm_reloaded.save()
            self.assertEqual(Decimal(str(dm_reloaded.adjusted_net_payable)), Decimal("750"))
            self.assertEqual(dm_reloaded.adjusted_net_payable_is_manual, 0)

            # First save when calculated cash due is EGP 750:
            # - Unchecking Manual with EGP 800 still in the form calculates EGP 750 (Manual unchecked)
            # - Leaving Manual checked preserves EGP 800 (Manual checked)
            first_unchecked = rt.frappe.get_doc(
                {
                    "doctype": "IPC Adjustment",
                    "source_certificate_type": "IPC Calculation",
                    "original_ipc_calculation": ipc1.name,
                    "adjustment_type": "Item Qty/Value Correction",
                    "financial_effect": "Carry Into Next IPC",
                    "reason": "First save unchecked after entering 800",
                    "adjusted_net_payable": "800",
                    "adjusted_net_payable_is_manual": 0,
                    "affected_boq_items": [
                        {
                            "boq_item": "ITEM-CASH-1",
                            "adjusted_qty": 80,
                            "negative_classification": "Quantity Movement",
                            "item_reason": "Calculated mode on first save",
                        }
                    ],
                }
            ).insert()
            self.assertEqual(Decimal(str(first_unchecked.adjusted_net_payable)), Decimal("750"))
            self.assertEqual(first_unchecked.adjusted_net_payable_is_manual, 0)
            self.assertEqual(Decimal(str(first_unchecked.variance)), Decimal("-200"))

            first_checked = rt.frappe.get_doc(
                {
                    "doctype": "IPC Adjustment",
                    "source_certificate_type": "IPC Calculation",
                    "original_ipc_calculation": ipc1.name,
                    "adjustment_type": "Item Qty/Value Correction",
                    "financial_effect": "Carry Into Next IPC",
                    "reason": "First save checked preserves 800",
                    "adjusted_net_payable": "800",
                    "adjusted_net_payable_is_manual": 1,
                    "affected_boq_items": [
                        {
                            "boq_item": "ITEM-CASH-1",
                            "adjusted_qty": 80,
                            "negative_classification": "Quantity Movement",
                            "item_reason": "Manual mode on first save",
                        }
                    ],
                }
            ).insert()
            self.assertEqual(Decimal(str(first_checked.adjusted_net_payable)), Decimal("800"))
            self.assertEqual(first_checked.adjusted_net_payable_is_manual, 1)
            self.assertEqual(Decimal(str(first_checked.variance)), Decimal("-150"))

            # Approve re-verified manual_adj -> preserves EGP 800 & is_manual = 1
            rt.frappe.session.user = "comm@test.local"
            app_man = api.approve_ipc_adjustment(manual_adj["name"])
            self.assertEqual(app_man["status"], "Approved")
            self.assertEqual(Decimal(str(app_man["adjusted_net_payable"])), Decimal("800"))
            self.assertEqual(app_man["adjusted_net_payable_is_manual"], 1)

        # Part 2: Approve re-verified calculated draft cleanly after EGP 50 retention shift -> EGP 750
        with _slice2c_runtime() as rt:
            _seed_roles_and_master(rt.env)
            env = rt.env
            svc = rt.ipc_service
            api = rt.ipc_api

            env.insert_raw(
                "BOQ Header",
                {
                    "name": "BOQ-CASH-2",
                    "title": "Cash Due Calculated Approval",
                    "project": "PROJ-NM",
                    "status": "Locked",
                },
            )
            env.insert_raw(
                "BOQ Structure",
                {"name": "STR-CASH-2", "boq_header": "BOQ-CASH-2", "wbs_code": "1.1", "title": "Works"},
            )
            env.insert_raw(
                "BOQ Item",
                {
                    "name": "ITEM-CASH-2",
                    "boq_header": "BOQ-CASH-2",
                    "structure": "STR-CASH-2",
                    "unit": "m3",
                    "quantity": "200",
                    "original_qty": "200",
                    "contract_unit_price": "10",
                    "factor": "1",
                    "is_variation_item": 0,
                    "quantity_certified": "0",
                },
            )
            env.insert_raw(
                "Retention Policy",
                {
                    "name": "RET-I-CASH-2",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-CASH-2",
                    "commercial_profile": "PROF-CASH-2",
                    "retention_type": "Initial Retention",
                    "percentage": "0",
                    "cumulative_balance": "0.00",
                },
            )
            env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-CASH-2",
                    "boq_header": "BOQ-CASH-2",
                    "project": "PROJ-NM",
                    "contract_reference": "CTR-CASH-2",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "deduction_mode": "weighted",
                    "prices_include_vat": 0,
                    "vat_rate_pct": "0",
                    "vat_withholding_applies": 0,
                    "negative_ipc_invoicing_enabled": 0,
                    "initial_retention_policy_reference": "RET-I-CASH-2",
                    "ipc_numbering_policy": "IPC-{boq_header}-{###}",
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "rounding_tolerance": "0.01",
                    "approval_state": "Active",
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc0 = svc.create_opening_baseline_ipc("BOQ-CASH-2", "2026-01-01")
            rt.frappe.session.user = "finance@test.local"
            svc.verify_opening_baseline_finance(ipc0.name)
            rt.frappe.session.user = "comm@test.local"
            svc.lock_opening_baseline_ipc(ipc0.name)

            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-CASH-2",
                    "boq_header": "BOQ-CASH-2",
                    "project": "PROJ-NM",
                    "status": "Accepted",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-02-15",
                    "period_cutoff_date": "2026-02-28",
                    "qs_accepted_on": "2026-02-20 10:00:00",
                    "lines": [
                        {
                            "name": "LCASH2",
                            "boq_item": "ITEM-CASH-2",
                            "period_qty_delta": "100",
                            "location_ref": "Z",
                        }
                    ],
                },
            )
            rt.frappe.session.user = "qs@test.local"
            ipc1 = svc.prepare_ipc_calculation(
                "BOQ-CASH-2", "2026-01-02", "2026-02-28", cutoff_date="2026-02-28"
            )
            env.add_private_pdf("IPC Calculation", ipc1.name, "cash2.pdf", b"%PDF-1.4\ncash2")
            svc.submit_ipc_for_certification(ipc1.name)
            rt.frappe.session.user = "pm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc1.name)
            svc.record_consultant_certification(
                ipc1.name,
                owner_ipc_reference="OWN-CASH-2",
                owner_ipc_document="/private/files/cash2.pdf",
                consultant_certified_date="2026-03-01",
            )
            rt.frappe.session.user = "comm@test.local"
            _verify_finance(rt, "IPC Calculation", ipc1.name)
            ipc1 = svc.approve_ipc_commercial(ipc1.name)

            rt.frappe.session.user = "qs@test.local"
            calc_adj = api.create_ipc_adjustment(
                source_certificate_type="IPC Calculation",
                target_certificate_name=ipc1.name,
                adjustment_type="Item Qty/Value Correction",
                financial_effect="Carry Into Next IPC",
                reason="Calculated EGP 800 -> EGP 750",
                affected_boq_items=[
                    {
                        "boq_item": "ITEM-CASH-2",
                        "adjusted_qty": 80,
                        "negative_classification": "Quantity Movement",
                        "item_reason": "Calculated reduction",
                    }
                ],
            )
            p_calc = env.add_private_pdf(
                "IPC Adjustment", calc_adj["name"], "c2calc.pdf", b"%PDF-1.4\nc2calc"
            )
            d_calc = rt.frappe.get_doc("IPC Adjustment", calc_adj["name"])
            d_calc.supporting_evidence = p_calc["file_url"]
            d_calc.save()
            rt.frappe.session.user = "finance@test.local"
            api.verify_ipc_adjustment_finance(calc_adj["name"])

            rt.frappe.session.user = "qs@test.local"
            ret_adj = api.create_ipc_adjustment(
                source_certificate_type="IPC Calculation",
                target_certificate_name=ipc1.name,
                adjustment_type="Financial Deduction/Retention Adjustment",
                financial_effect="Carry Into Next IPC",
                reason="Separate EGP 50 retention correction",
                initial_retention_delta="50",
            )
            p_r = env.add_private_pdf("IPC Adjustment", ret_adj["name"], "r2.pdf", b"%PDF-1.4\nr2")
            d_r = rt.frappe.get_doc("IPC Adjustment", ret_adj["name"])
            d_r.supporting_evidence = p_r["file_url"]
            d_r.save()
            rt.frappe.session.user = "finance@test.local"
            api.verify_ipc_adjustment_finance(ret_adj["name"])
            rt.frappe.session.user = "comm@test.local"
            api.approve_ipc_adjustment(ret_adj["name"])

            with self.assertRaises(rt.frappe.ValidationError):
                api.approve_ipc_adjustment(calc_adj["name"])

            rt.frappe.session.user = "finance@test.local"
            api.verify_ipc_adjustment_finance(calc_adj["name"])
            rt.frappe.session.user = "comm@test.local"
            app_calc = api.approve_ipc_adjustment(calc_adj["name"])
            self.assertEqual(app_calc["status"], "Approved")
            self.assertEqual(Decimal(str(app_calc["adjusted_net_payable"])), Decimal("750"))
            self.assertEqual(app_calc["adjusted_net_payable_is_manual"], 0)
            self.assertEqual(Decimal(str(app_calc["variance"])), Decimal("-200"))


if __name__ == "__main__":
    unittest.main()
