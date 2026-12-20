"""Offline end-to-end tests for Phase 2 Slice 2B (Print Package & Sales Invoice Bridge).

Executes the REAL ``ipc_engine.py``, ``ipc_service.py``, ``ipc_invoice_bridge.py``,
``ipc_print.py``, ``ipc_api.py``, ``narrative_sanitizer.py``, ``IPCCalculation``,
``IPCContractCertificate``, ``ContractCommercialProfile``, and BOTH Bilingual Jinja
Print Format templates against an isolated in-memory Frappe/MariaDB harness.
"""

from __future__ import annotations

import ast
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

from jinja2 import Environment

ROOT = Path(__file__).resolve().parents[1]

_STUB_MODULE_NAMES = (
    "frappe",
    "frappe.utils",
    "frappe.model",
    "frappe.model.document",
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
    "construction.services.ipc_invoice_bridge",
    "construction.services.ipc_print",
    "construction.api",
    "construction.api.ipc_api",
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


class _InMemorySlice2BEnv:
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
            "Contract Commercial Profile": {},
            "Contract Quantity Tolerance Policy": {},
            "Advance Recovery Policy": {},
            "Retention Policy": {},
            "IPC Calculation": {},
            "IPC Contract Certificate": {},
            "Sales Invoice": {},
            "File": {},
        }
        self._seq: dict[str, int] = {}
        self.flags: dict[str, int | str | None] = {"enable_ipc_certification": 1}
        self._clock = dt_mod.datetime(2026, 3, 1, 9, 0, 0)
        self.controllers: dict[str, type] = {}
        self.sql_log: list[str] = []
        self.boq_lock_calls: list[tuple] = []
        self.denied_read: set[tuple[str, str, str]] = set()
        self.si_hooks: dict[str, object] = {}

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

    def insert_raw(self, doctype: str, data: dict, name: str | None = None) -> _DictObj:
        doc_name = name or data.get("name") or self.next_name(doctype, data)
        wrapped = _wrap_value({**data, "doctype": doctype, "name": doc_name})
        wrapped.setdefault("creation", self.now_datetime_val().strftime("%Y-%m-%d %H:%M:%S.%f"))
        wrapped.setdefault("modified", wrapped["creation"])
        self.tables.setdefault(doctype, {})[doc_name] = copy.deepcopy(wrapped)
        return copy.deepcopy(wrapped)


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


def _enforce_unique_locks(env: _InMemorySlice2BEnv, doctype: str, name: str, stored: dict):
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


def _build_mem_document_class(env: _InMemorySlice2BEnv, frappe_mod):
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
                # Roll back in-memory docstatus if validation/before_submit aborts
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
            # Matches real Frappe Document._save(): db_update() persists docstatus=2 BEFORE on_cancel runs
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


def _check_offline_incoming_links(env: _InMemorySlice2BEnv, frappe_mod, target_dt: str, target_name: str):
    """Mirror frappe.model.delete_doc.check_if_doc_is_linked against live DocType JSON schemas."""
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
                if not table_fields:
                    continue
                for p_row in env.tables.get(parent_dt, {}).values():
                    if _cint_safe(p_row.get("docstatus")) == 2:
                        continue
                    for tf_name in table_fields:
                        for c_row in p_row.get(tf_name) or ():
                            for lf in link_fields:
                                if c_row.get(lf) == target_name:
                                    raise frappe_mod.LinkExistsError(
                                        f"Cannot delete {target_dt} {target_name}: linked in {parent_dt} ({p_row.get('name')}).{tf_name}.{lf}"
                                    )
        else:
            parent_dt = schema["name"]
            for p_row in env.tables.get(parent_dt, {}).values():
                if _cint_safe(p_row.get("docstatus")) == 2:
                    continue
                for lf in link_fields:
                    if p_row.get(lf) == target_name:
                        raise frappe_mod.LinkExistsError(
                            f"Cannot delete {target_dt} {target_name}: linked in {parent_dt} ({p_row.get('name')}).{lf}"
                        )


def _cint_safe(val) -> int:
    return int(val or 0) if str(val or "").strip().lstrip("-").isdigit() else 0


def _make_frappe_runtime(env: _InMemorySlice2BEnv):
    frappe_mod = types.ModuleType("frappe")
    frappe_utils = types.ModuleType("frappe.utils")
    frappe_model = types.ModuleType("frappe.model")
    frappe_model_doc = types.ModuleType("frappe.model.document")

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
    frappe_utils.get_system_timezone = lambda: "UTC"
    frappe_utils.now_datetime = env.now_datetime_val
    frappe_utils.nowdate = lambda: env.now_datetime_val().date().isoformat()

    MemDocument = _build_mem_document_class(env, frappe_mod)
    frappe_model_doc.Document = MemDocument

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
        rows = [copy.deepcopy(r) for r in env.tables.get(doctype, {}).values() if _match_filters(r, filters)]
        if order_by and "sequence_no" in order_by:
            rows.sort(key=lambda r: _cint(r.get("sequence_no")))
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
        env.sql_log.append(q)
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
        if "FROM `tabBOQ Item`" in q:
            hdr = params[0]
            rows = sorted(
                [copy.deepcopy(it) for it in env.tables["BOQ Item"].values() if it.get("boq_header") == hdr],
                key=lambda x: x["name"],
            )
            return [_DictObj(r) for r in rows] if as_dict else rows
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
        raise AssertionError(f"Unexpected SQL in Slice 2B offline test: {q}")

    frappe_mod.get_doc = get_doc
    frappe_mod.get_all = get_all
    frappe_mod.get_roles = get_roles
    frappe_mod.has_permission = has_permission
    frappe_mod.db = types.SimpleNamespace(
        exists=db_exists,
        get_value=db_get_value,
        set_value=db_set_value,
        sql=db_sql,
        table_exists=lambda dt: dt in env.tables,
        has_column=lambda dt, col: dt in ("Progress Measurement Line", "Contract Commercial Profile"),
    )
    return frappe_mod, frappe_utils, frappe_model, frappe_model_doc


@contextlib.contextmanager
def _slice2b_runtime():
    env = _InMemorySlice2BEnv()
    frappe_mod, frappe_utils, frappe_model, frappe_model_doc = _make_frappe_runtime(env)

    def _pkg(mod_name: str, path=None):
        m = types.ModuleType(mod_name)
        m.__path__ = path or []
        return m

    boq_op_stub = types.ModuleType("construction.services.boq_operational")
    boq_op_stub.TOLERANCE = 0.000001
    boq_op_stub.get_effective_planning_qty = lambda item_name: 100.0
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
    pm_stub._get_allowed_execution_nodes_for_user = lambda user: None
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
        for cand in env.tables["File"].values():
            if cand.get("name") == ref or cand.get("file_url") == ref:
                if (
                    cand.get("attached_to_doctype") == attached_doctype
                    and cand.get("attached_to_name") == attached_name
                ):
                    return cand
        frappe_mod.throw(
            f"{label or 'PDF'} missing for {attached_doctype} {attached_name}.", frappe_mod.ValidationError
        )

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
            "construction": _pkg("construction"),
            "construction.services": services_pkg,
            "construction.services.boq_operational": boq_op_stub,
            "construction.services.progress_measurement": pm_stub,
            "construction.services.boq_transactions": tx_stub,
            "construction.services.feature_flags": ff_stub,
            "construction.services.quantity_revisions": qr_stub,
            "construction.api": _pkg("construction.api"),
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
        ns_mod = _load_pure_module(
            "construction.services.narrative_sanitizer", "construction/services/narrative_sanitizer.py"
        )
        sys.modules["construction.services.narrative_sanitizer"] = ns_mod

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

        bridge_mod = _load_pure_module(
            "construction.services.ipc_invoice_bridge", "construction/services/ipc_invoice_bridge.py"
        )
        sys.modules["construction.services.ipc_invoice_bridge"] = bridge_mod
        services_pkg.ipc_invoice_bridge = bridge_mod

        print_mod = _load_pure_module("construction.services.ipc_print", "construction/services/ipc_print.py")
        sys.modules["construction.services.ipc_print"] = print_mod
        services_pkg.ipc_print = print_mod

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
            ipc_api=api_mod,
            narrative_sanitizer=ns_mod,
        )
    finally:
        for mod_name in _STUB_MODULE_NAMES:
            sys.modules.pop(mod_name, None)


def _seed_contract_environment(rt, *, regime: str = "A") -> dict:
    """Seed SA + TA BOQs, policies, and a Commercial Approved Contract Certificate."""
    env = rt.env
    svc = rt.ipc_service

    env.add_user("finance@test.local", ["Accountant"], full_name="Ahmed Accountant")
    env.add_user("mgr@test.local", ["Accounts Manager"], full_name="Mona Accounts Manager")
    env.add_user("comm@test.local", ["Contracts Manager", "Accountant"], full_name="Karim Commercial")
    env.add_user("comm_only@test.local", ["Contracts Manager"], full_name="Sara Contracts")
    env.add_user("qs@test.local", ["QS Engineer"], full_name="Omar QS")

    env.insert_raw("Company", {"name": "NM Contracting", "company_name_ar": "شركة المقاولات"})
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
            "project_name": "New Mansoura Villas",
            "project_name_ar": "فيلات المنصورة الجديدة",
        },
    )
    env.insert_raw("UOM", {"name": "m3", "uom_name_ar": "م3"})

    env.insert_raw(
        "BOQ Header",
        {
            "name": "BOQ-SA",
            "title": "Section A — Villa Structure",
            "project": "PROJ-NM",
            "employer_authority_name": "New Mansoura Authority",
        },
    )
    env.insert_raw(
        "BOQ Header",
        {
            "name": "BOQ-TA",
            "title": "Section B — External Utilities",
            "project": "PROJ-NM",
            "employer_authority_name": "New Mansoura Authority",
        },
    )
    env.insert_raw(
        "BOQ Structure",
        {
            "name": "STR-SA-1",
            "boq_header": "BOQ-SA",
            "wbs_code": "1.1",
            "title": "Reinforced Concrete Foundations",
            "description": "RC Strip & Raft Foundations",
            "description_ar": "خرسانة مسلحة للأساسات",
        },
    )
    env.insert_raw(
        "BOQ Structure",
        {
            "name": "STR-TA-1",
            "boq_header": "BOQ-TA",
            "wbs_code": "2.1",
            "title": "Potable Water Network",
            "description": "HDPE Water Mains",
            "description_ar": "شبكة مياه الشرب",
        },
    )
    env.insert_raw(
        "BOQ Item",
        {
            "name": "ITEM-SA-1",
            "boq_header": "BOQ-SA",
            "structure": "STR-SA-1",
            "owner_ref_no": "3/1",
            "cost_item": "Concrete-RC",
        },
    )
    env.insert_raw(
        "BOQ Item",
        {
            "name": "ITEM-TA-1",
            "boq_header": "BOQ-TA",
            "structure": "STR-TA-1",
            "owner_ref_no": "8/2",
            "cost_item": "HDPE-Pipe",
        },
    )

    env.insert_raw(
        "Advance Recovery Policy",
        {
            "name": "ADV-NM",
            "project": "PROJ-NM",
            "boq_header": "BOQ-SA",
            "commercial_profile": "PROF-SA",
            "contract_reference": "CTR-NM-2022",
            "original_advance_amount": Decimal("20000.00"),
            "opening_recovered_amount": Decimal("0.00"),
            "remaining_advance_balance": Decimal("331.25"),
        },
    )
    env.insert_raw(
        "Retention Policy",
        {
            "name": "RET-INIT-NM",
            "project": "PROJ-NM",
            "boq_header": "BOQ-SA",
            "commercial_profile": "PROF-SA",
            "contract_reference": "CTR-NM-2022",
            "retention_type": "Initial Retention",
            "cumulative_balance": Decimal("6556.25"),
        },
    )
    env.insert_raw(
        "Retention Policy",
        {
            "name": "RET-FINAL-NM",
            "project": "PROJ-NM",
            "boq_header": "BOQ-SA",
            "commercial_profile": "PROF-SA",
            "contract_reference": "CTR-NM-2022",
            "retention_type": "Final Retention",
            "cumulative_balance": Decimal("0.00"),
        },
    )

    if regime == "A":
        vat_regime = "Historical 5% Schedule Tax"
        vat_rate = Decimal("5")
        vat_wht_regime = "Full Employer Withholding (100%)"
        vat_added = Decimal("2281.25")
        vat_withheld = Decimal("2281.25")
        tax_withholding = Decimal("0.00")
        net_payable = Decimal("36500.00")
        tax_ref = "Decree-5-Schedule"
    else:
        vat_regime = "Law 157/2025 Existing (36% x 14%)"
        vat_rate = Decimal("5.04")
        vat_wht_regime = "Government Direct Remittance (20% of VAT)"
        vat_added = Decimal("2299.50")
        vat_withheld = Decimal("459.90")
        tax_withholding = Decimal("456.25")
        net_payable = Decimal("37883.35")
        tax_ref = "Decree-418-Law157-2025"

    for prof_name, hdr in (("PROF-SA", "BOQ-SA"), ("PROF-TA", "BOQ-TA")):
        env.insert_raw(
            "Contract Commercial Profile",
            {
                "name": prof_name,
                "contract_reference": "CTR-NM-2022",
                "boq_header": hdr,
                "company": "NM Contracting",
                "customer": "NUCA Client",
                "project": "PROJ-NM",
                "currency": "EGP",
                "rounding_precision": 2,
                "rounding_mode": "ROUND_HALF_UP",
                "rounding_tolerance": Decimal("0.01"),
                "prices_include_vat": 0,
                "vat_rate_pct": vat_rate,
                "vat_withholding_applies": 1,
                "vat_regime": vat_regime,
                "vat_withholding_regime": vat_wht_regime,
                "tax_policy_reference": tax_ref,
                "negative_ipc_invoicing_enabled": 0,
                "advance_recovery_policy_reference": "ADV-NM",
                "initial_retention_policy_reference": "RET-INIT-NM",
                "final_retention_policy_reference": "RET-FINAL-NM",
                "status": "Active",
            },
        )

    sa_item = {
        "boq_item": "ITEM-SA-1",
        "boq_structure": "STR-SA-1",
        "uom": "m3",
        "unit_quantity": Decimal("1"),
        "unit_count": 1,
        "contractual_total_qty": Decimal("100"),
        "applicable_rate": Decimal("1300.00"),
        "contractual_total_value": Decimal("130000.00"),
        "prior_certified_cum_qty": Decimal("50"),
        "period_certified_qty": Decimal("25"),
        "current_certified_cum_qty": Decimal("75"),
        "accepted_measured_cum_qty": Decimal("85"),
        "uncertified_wip_qty": Decimal("10"),
        "gross_certified_value": Decimal("32500.00"),
        "progress_retention_pct": Decimal("0"),
        "deduction_value": Decimal("0.00"),
        "net_value_after_deduction": Decimal("32500.00"),
        "system_calculated_value": Decimal("42250.00"),
        "owner_certified_value": Decimal("32500.00"),
        "approved_value": Decimal("32500.00"),
        "variance_qty": Decimal("-10"),
        "variance_value": Decimal("-9750.00"),
        "override_reason_code": "COMMITTEE_CAP",
        "override_reason": "Committee capped at 75 cumulative",
        "override_approver": "comm_only@test.local",
        "uncapped_net_b": Decimal("42250.00"),
        "capped_net_b": Decimal("32500.00"),
        "cap_artifact": Decimal("-9750.00"),
        "rate_mix_signal": Decimal("0.00"),
        "total_variance": Decimal("-9750.00"),
        "m_effective": Decimal("0"),
        "m_effective_undefined": 0,
        "committee_cap_applied": 1,
        "committee_cap_qty": Decimal("75"),
        "vo_attention_required": 1,
        "vo_attention_status": "Excess Beyond Tolerance",
        "owner_note_no": "N-12",
        "measurement_book_no": "MB-04",
        "measurement_page": "P-19",
    }
    ta_item = {
        "boq_item": "ITEM-TA-1",
        "boq_structure": "STR-TA-1",
        "uom": "m3",
        "unit_quantity": Decimal("1"),
        "unit_count": 1,
        "contractual_total_qty": Decimal("50"),
        "applicable_rate": Decimal("525.00"),
        "contractual_total_value": Decimal("26250.00"),
        "prior_certified_cum_qty": Decimal("0"),
        "period_certified_qty": Decimal("25"),
        "current_certified_cum_qty": Decimal("25"),
        "accepted_measured_cum_qty": Decimal("25"),
        "uncertified_wip_qty": Decimal("0"),
        "gross_certified_value": Decimal("13125.00"),
        "progress_retention_pct": Decimal("0"),
        "deduction_value": Decimal("0.00"),
        "net_value_after_deduction": Decimal("13125.00"),
        "system_calculated_value": Decimal("13125.00"),
        "owner_certified_value": Decimal("13125.00"),
        "approved_value": Decimal("13125.00"),
        "variance_qty": Decimal("0"),
        "variance_value": Decimal("0.00"),
        "uncapped_net_b": Decimal("13125.00"),
        "capped_net_b": Decimal("13125.00"),
        "cap_artifact": Decimal("0.00"),
        "rate_mix_signal": Decimal("0.00"),
        "total_variance": Decimal("0.00"),
        "m_effective": Decimal("0"),
        "m_effective_undefined": 0,
        "committee_cap_applied": 0,
        "vo_attention_required": 0,
        "vo_attention_status": "None",
        "measurement_book_no": "MB-05",
        "measurement_page": "P-03",
    }

    bridge_rows = [
        {
            "component_type": "Gross Certified Work (Original)",
            "direction": "Addition",
            "cumulative_previous_amount": Decimal("85500.00"),
            "system_calculated_amount": Decimal("45625.00"),
            "owner_certified_amount": Decimal("45625.00"),
            "approved_amount": Decimal("45625.00"),
            "cumulative_current_amount": Decimal("131125.00"),
            "approval_status": "Approved",
        },
        {
            "component_type": "VAT Added",
            "direction": "Addition",
            "cumulative_previous_amount": Decimal("0"),
            "system_calculated_amount": Decimal("0"),
            "owner_certified_amount": vat_added,
            "approved_amount": vat_added,
            "cumulative_current_amount": vat_added,
            "approval_status": "Approved",
        },
        {
            "component_type": "VAT Withheld",
            "direction": "Deduction",
            "cumulative_previous_amount": Decimal("0"),
            "system_calculated_amount": Decimal("0"),
            "owner_certified_amount": vat_withheld,
            "approved_amount": vat_withheld,
            "cumulative_current_amount": vat_withheld,
            "approval_status": "Approved",
        },
    ]
    if tax_withholding > Decimal("0"):
        bridge_rows.append(
            {
                "component_type": "Tax Withholding",
                "direction": "Deduction",
                "cumulative_previous_amount": Decimal("0"),
                "system_calculated_amount": Decimal("0"),
                "owner_certified_amount": tax_withholding,
                "approved_amount": tax_withholding,
                "cumulative_current_amount": tax_withholding,
                "approval_status": "Approved",
            }
        )
    bridge_rows.extend(
        [
            {
                "component_type": "Initial Retention",
                "direction": "Deduction",
                "cumulative_previous_amount": Decimal("4275.00"),
                "system_calculated_amount": Decimal("0"),
                "owner_certified_amount": Decimal("2281.25"),
                "approved_amount": Decimal("2281.25"),
                "cumulative_current_amount": Decimal("6556.25"),
                "approval_status": "Approved",
            },
            {
                "component_type": "Advance Recovery",
                "direction": "Deduction",
                "cumulative_previous_amount": Decimal("12825.00"),
                "system_calculated_amount": Decimal("0"),
                "owner_certified_amount": Decimal("6843.75"),
                "approved_amount": Decimal("6843.75"),
                "cumulative_current_amount": Decimal("19668.75"),
                "approval_status": "Approved",
            },
            {
                "component_type": "Approved Net Payable",
                "direction": "Net Total",
                "cumulative_previous_amount": Decimal("68400.00"),
                "system_calculated_amount": net_payable,
                "owner_certified_amount": net_payable,
                "approved_amount": net_payable,
                "cumulative_current_amount": Decimal("68400.00") + net_payable,
                "approval_status": "Approved",
            },
        ]
    )

    sa_snap = {
        "boq_item": "ITEM-SA-1",
        "node_type": "BOQ Item Stage",
        "boq_item_stage": "STG-1",
        "location_ref": "Villa-01",
        "wbs_path_snapshot": "Zone-1 > Villa-01",
        "cum_accepted_qty": Decimal("85"),
        "percent_retention": Decimal("0"),
        "progress_measurement_ids": '["PM-0001"]',
        "measurement_line_ids": '["PML-1", "PML-2"]',
        "revision_ids": "[]",
    }

    ipc_sa_payload = {
        "doctype": "IPC Calculation",
        "name": "IPC-SA-002",
        "ipc_number": "IPC-SA-002",
        "sequence_no": 2,
        "is_opening_baseline": 0,
        "boq_header": "BOQ-SA",
        "commercial_profile": "PROF-SA",
        "company": "NM Contracting",
        "customer": "NUCA Client",
        "project": "PROJ-NM",
        "currency": "EGP",
        "contract_reference": "CTR-NM-2022",
        "contract_certificate": "IPCC-002",
        "ipc_period_start": "2026-02-01",
        "ipc_period_end": "2026-02-28",
        "cutoff_date": "2026-02-28",
        "deduction_mode_snapshot": "weighted",
        "rounding_precision_snapshot": 2,
        "rounding_mode_snapshot": "ROUND_HALF_UP",
        "prices_include_vat_snapshot": 0,
        "vat_rate_pct_snapshot": vat_rate,
        "vat_regime_snapshot": vat_regime,
        "vat_withholding_regime_snapshot": vat_wht_regime,
        "status": "Commercial Approved",
        "invoicing_status": "Pending Invoice",
        "prior_cumulative_net_certified_work": Decimal("60000.00"),
        "cumulative_net_certified_work": Decimal("92500.00"),
        "period_net_certified_work": Decimal("32500.00"),
        "system_calculated_net_payable": Decimal("32500.00"),
        "owner_certified_net_payable": Decimal("32500.00"),
        "approved_net_payable": Decimal("32500.00"),
        "closing_advance_balance_snapshot": Decimal("331.25"),
        "closing_initial_retention_balance_snapshot": Decimal("6556.25"),
        "closing_final_retention_balance_snapshot": Decimal("0.00"),
        "closing_balances_snapshotted": 1,
        "prepared_by": "qs@test.local",
        "submitted_by": "qs@test.local",
        "consultant_recorded_by": "qs@test.local",
        "commercial_approver": "comm_only@test.local",
        "commercial_approval_time": "2026-03-01 08:30:00",
        "owner_ipc_reference": "OWN-IPC-02",
        "consultant_certified_date": "2026-02-28",
        "evidence_manifest_hash": hashlib.sha256(b"ev-sa").hexdigest(),
        "owner_ipc_document_hash": hashlib.sha256(b"own-doc").hexdigest(),
        "items": [sa_item],
        "financial_summary": [],
        "measurement_snapshots": [sa_snap],
        "invoice_link_audit": [],
    }
    ipc_sa_doc = rt.frappe.get_doc(ipc_sa_payload)
    ipc_sa_payload["approved_snapshot_sha256"] = svc._compute_approved_snapshot_hash(ipc_sa_doc)
    env.insert_raw("IPC Calculation", ipc_sa_payload)

    ipc_ta_payload = {
        "doctype": "IPC Calculation",
        "name": "IPC-TA-002",
        "ipc_number": "IPC-TA-002",
        "sequence_no": 2,
        "is_opening_baseline": 0,
        "boq_header": "BOQ-TA",
        "commercial_profile": "PROF-TA",
        "company": "NM Contracting",
        "customer": "NUCA Client",
        "project": "PROJ-NM",
        "currency": "EGP",
        "contract_reference": "CTR-NM-2022",
        "contract_certificate": "IPCC-002",
        "ipc_period_start": "2026-02-01",
        "ipc_period_end": "2026-02-28",
        "cutoff_date": "2026-02-28",
        "deduction_mode_snapshot": "weighted",
        "rounding_precision_snapshot": 2,
        "rounding_mode_snapshot": "ROUND_HALF_UP",
        "prices_include_vat_snapshot": 0,
        "vat_rate_pct_snapshot": vat_rate,
        "vat_regime_snapshot": vat_regime,
        "vat_withholding_regime_snapshot": vat_wht_regime,
        "status": "Commercial Approved",
        "invoicing_status": "Pending Invoice",
        "prior_cumulative_net_certified_work": Decimal("25500.00"),
        "cumulative_net_certified_work": Decimal("38625.00"),
        "period_net_certified_work": Decimal("13125.00"),
        "system_calculated_net_payable": Decimal("13125.00"),
        "owner_certified_net_payable": Decimal("13125.00"),
        "approved_net_payable": Decimal("13125.00"),
        "closing_advance_balance_snapshot": Decimal("331.25"),
        "closing_initial_retention_balance_snapshot": Decimal("6556.25"),
        "closing_final_retention_balance_snapshot": Decimal("0.00"),
        "closing_balances_snapshotted": 1,
        "prepared_by": "qs@test.local",
        "submitted_by": "qs@test.local",
        "consultant_recorded_by": "qs@test.local",
        "commercial_approver": "comm_only@test.local",
        "commercial_approval_time": "2026-03-01 08:30:00",
        "owner_ipc_reference": "OWN-IPC-02",
        "consultant_certified_date": "2026-02-28",
        "evidence_manifest_hash": hashlib.sha256(b"ev-ta").hexdigest(),
        "owner_ipc_document_hash": hashlib.sha256(b"own-doc").hexdigest(),
        "items": [ta_item],
        "financial_summary": [],
        "measurement_snapshots": [],
        "invoice_link_audit": [],
    }
    ipc_ta_doc = rt.frappe.get_doc(ipc_ta_payload)
    ipc_ta_payload["approved_snapshot_sha256"] = svc._compute_approved_snapshot_hash(ipc_ta_doc)
    env.insert_raw("IPC Calculation", ipc_ta_payload)

    cert_payload = {
        "doctype": "IPC Contract Certificate",
        "name": "IPCC-002",
        "certificate_number": "IPCC-002",
        "sequence_no": 2,
        "is_opening_baseline": 0,
        "contract_reference": "CTR-NM-2022",
        "lead_boq_header": "BOQ-SA",
        "lead_commercial_profile": "PROF-SA",
        "company": "NM Contracting",
        "customer": "NUCA Client",
        "project": "PROJ-NM",
        "currency": "EGP",
        "advance_recovery_policy": "ADV-NM",
        "initial_retention_policy": "RET-INIT-NM",
        "final_retention_policy": "RET-FINAL-NM",
        "ipc_period_start": "2026-02-01",
        "ipc_period_end": "2026-02-28",
        "cutoff_date": "2026-02-28",
        "rounding_precision_snapshot": 2,
        "rounding_mode_snapshot": "ROUND_HALF_UP",
        "prices_include_vat_snapshot": 0,
        "vat_rate_pct_snapshot": vat_rate,
        "vat_regime_snapshot": vat_regime,
        "vat_withholding_regime_snapshot": vat_wht_regime,
        "status": "Commercial Approved",
        "invoicing_status": "Pending Invoice",
        "prior_cumulative_net_certified_work": Decimal("85500.00"),
        "cumulative_net_certified_work": Decimal("131125.00"),
        "period_net_certified_work": Decimal("45625.00"),
        "cumulative_prior_net_payable": Decimal("68400.00"),
        "cumulative_current_net_payable": Decimal("68400.00") + net_payable,
        "system_calculated_net_payable": net_payable,
        "owner_certified_net_payable": net_payable,
        "approved_net_payable": net_payable,
        "closing_advance_balance_snapshot": Decimal("331.25"),
        "closing_initial_retention_balance_snapshot": Decimal("6556.25"),
        "closing_final_retention_balance_snapshot": Decimal("0.00"),
        "closing_balances_snapshotted": 1,
        "net_override_amount": Decimal("0.00"),
        "prepared_by": "qs@test.local",
        "submitted_by": "qs@test.local",
        "consultant_recorded_by": "qs@test.local",
        "commercial_approver": "comm_only@test.local",
        "commercial_approval_time": "2026-03-01 08:30:00",
        "owner_ipc_reference": "OWN-IPC-02",
        "consultant_certified_date": "2026-02-28",
        "evidence_manifest_hash": hashlib.sha256(b"ev-cert").hexdigest(),
        "owner_ipc_document_hash": hashlib.sha256(b"own-doc").hexdigest(),
        "members": [
            {"boq_header": "BOQ-SA", "ipc_calculation": "IPC-SA-002", "commercial_profile": "PROF-SA"},
            {"boq_header": "BOQ-TA", "ipc_calculation": "IPC-TA-002", "commercial_profile": "PROF-TA"},
        ],
        "financial_summary": bridge_rows,
        "invoice_link_audit": [],
    }
    cert_doc = rt.frappe.get_doc(cert_payload)
    cert_payload["approved_snapshot_sha256"] = svc._compute_contract_cert_approved_snapshot_hash(cert_doc)
    env.insert_raw("IPC Contract Certificate", cert_payload)

    return {
        "cert_name": "IPCC-002",
        "gross_due": Decimal("47906.25") if regime == "A" else Decimal("47924.50"),
        "vat_added": vat_added,
        "net_payable": net_payable,
    }


def _seed_finance_verification(rt, doctype: str, name: str) -> None:
    """Test fixture: attach current-content Finance verification to a raw-inserted certificate."""
    row = rt.env.tables[doctype][name]
    row.setdefault("certification_basis", "External Signed Document")
    row.setdefault("consultant_recorded_by", "qs@test.local")
    row.setdefault("consultant_recorded_on", "2026-01-01 10:00:00")
    if not row.get("external_certifier_name") and row.get("certification_basis") != "Internal Only":
        row["external_certifier_name"] = "External Owner"
    row["finance_verified_by"] = "fin@test.local"
    row["finance_verified_on"] = "2026-01-02 10:00:00"
    row["finance_verification_hash"] = rt.ipc_service._compute_finance_verification_hash(
        rt.frappe.get_doc(doctype, name),
        is_contract_cert=(doctype == "IPC Contract Certificate"),
    )


def _make_summary_si(
    rt, *, cert_type="IPC Contract Certificate", cert_name="IPCC-002", grand_total, vat_added
):
    row = (
        {"source_certificate_type": cert_type, "ipc_contract_certificate": cert_name}
        if cert_type == "IPC Contract Certificate"
        else {"source_certificate_type": cert_type, "ipc_calculation": cert_name}
    )
    return rt.frappe.get_doc(
        {
            "doctype": "Sales Invoice",
            "company": "NM Contracting",
            "customer": "NUCA Client",
            "project": "PROJ-NM",
            "currency": "EGP",
            "disable_rounded_total": 1,
            "is_ipc_invoice": 1,
            "ipc_summary": [row],
            "items": [
                {
                    "item_code": "IPC-CERT-WORKS",
                    "item_name": "Certified Contracting Work — Summary",
                    "qty": Decimal("1"),
                    "rate": Decimal("45625.00"),
                    "net_amount": Decimal("45625.00"),
                    "is_progress_billing": 0,
                }
            ],
            "net_total": Decimal("45625.00"),
            "total_taxes_and_charges": vat_added,
            "grand_total": grand_total,
        }
    )


class TestIPCSlice2BOffline(unittest.TestCase):
    def test_regime_a_full_invoicing_cancel_reissue_and_draft_trash(self):
        with _slice2b_runtime() as rt:
            seeded = _seed_contract_environment(rt, regime="A")
            rt.frappe.session.user = "finance@test.local"

            inv_list = rt.ipc_api.get_invoiceable_ipc_certificates(
                company="NM Contracting",
                project="PROJ-NM",
                customer="NUCA Client",
                currency="EGP",
            )
            self.assertEqual([r["name"] for r in inv_list], ["IPCC-002"])

            payload = rt.ipc_api.get_ipc_invoice_summary_payload("IPC Contract Certificate", "IPCC-002")
            self.assertEqual(Decimal(payload["expected_net_total"]), Decimal("45625.00"))
            self.assertEqual(Decimal(payload["expected_vat_added"]), Decimal("2281.25"))
            self.assertEqual(Decimal(payload["expected_grand_total"]), Decimal("47906.25"))
            self.assertEqual(Decimal(payload["expected_approved_net_payable"]), Decimal("36500.00"))

            # 1. Draft save transitions Contract Cert + members to Draft Invoice Linked;
            # ONLY Contract Cert holds active_invoice_lock (member IPCs hold None).
            si1 = _make_summary_si(
                rt, grand_total=seeded["gross_due"], vat_added=seeded["vat_added"]
            ).insert()
            cert = rt.frappe.get_doc("IPC Contract Certificate", "IPCC-002")
            sa = rt.frappe.get_doc("IPC Calculation", "IPC-SA-002")
            ta = rt.frappe.get_doc("IPC Calculation", "IPC-TA-002")
            self.assertEqual(cert.invoicing_status, "Draft Invoice Linked")
            self.assertEqual(cert.linked_sales_invoice, si1.name)
            self.assertEqual(cert.active_invoice_lock, si1.name)
            self.assertEqual(sa.invoicing_status, "Draft Invoice Linked")
            self.assertIsNone(sa.active_invoice_lock)
            self.assertEqual(ta.invoicing_status, "Draft Invoice Linked")
            self.assertIsNone(ta.active_invoice_lock)
            self.assertEqual(cert.invoice_link_audit[-1].event_type, "Draft Linked")
            self.assertEqual(Decimal(si1.ipc_summary[0].approved_net_payable), Decimal("36500.00"))

            # 2. Submit marks Invoiced, preserves Commercial Approved & SHA-256, records lock SQL.
            orig_hash = cert.approved_snapshot_sha256
            rt.env.sql_log.clear()
            si1.submit()
            cert.reload()
            self.assertEqual(cert.status, "Commercial Approved")
            self.assertEqual(cert.approved_snapshot_sha256, orig_hash)
            self.assertEqual(cert.invoicing_status, "Invoiced")
            self.assertEqual(cert.invoice_link_audit[-1].event_type, "Submitted")
            self.assertEqual(len(rt.env.boq_lock_calls), 0)
            self.assertFalse(any("tabBOQ Header" in q and "FOR UPDATE" in q for q in rt.env.sql_log))
            self.assertTrue(
                any("tabIPC Contract Certificate" in q and "FOR UPDATE NOWAIT" in q for q in rt.env.sql_log)
            )

            # 3. Duplicate SI blocked (DEC-01) and member SA/TA IPC direct invoicing blocked.
            dup_si = _make_summary_si(rt, grand_total=seeded["gross_due"], vat_added=seeded["vat_added"])
            with self.assertRaises(rt.frappe.ValidationError):
                dup_si.insert()
            mem_si = _make_summary_si(
                rt,
                cert_type="IPC Calculation",
                cert_name="IPC-SA-002",
                grand_total=seeded["gross_due"],
                vat_added=seeded["vat_added"],
            )
            with self.assertRaises(rt.frappe.ValidationError):
                mem_si.insert()

            # 4. Cancel without reason fails; cancel by Administrator without explicit Finance role fails.
            with self.assertRaises(rt.frappe.ValidationError):
                si1.cancel()
            rt.frappe.session.user = "Administrator"
            si1.ipc_cancellation_reason = "Wrong tax code"
            with self.assertRaises(rt.frappe.PermissionError):
                si1.cancel()

            # 5. Cancel by Accountant with reason clears active_ipc_lock in DB & frees cert for re-issue.
            rt.frappe.session.user = "finance@test.local"
            si1.ipc_cancellation_reason = "Wrong tax code — re-issue"
            si1.cancel()
            si1.reload()
            cert.reload()
            self.assertEqual(si1.docstatus, 2)
            self.assertIsNone(si1.active_ipc_lock)
            self.assertEqual(cert.status, "Commercial Approved")
            self.assertEqual(cert.invoicing_status, "Invoice Cancelled — Re-issue Required")
            self.assertIsNone(cert.linked_sales_invoice)
            self.assertIsNone(cert.active_invoice_lock)
            self.assertEqual(cert.invoice_link_audit[-1].event_type, "Cancelled")

            # 6. Draft SI trash reverts Draft Invoice Linked -> Invoice Cancelled — Re-issue Required
            si_draft = _make_summary_si(
                rt, grand_total=seeded["gross_due"], vat_added=seeded["vat_added"]
            ).insert()
            cert.reload()
            self.assertEqual(cert.invoicing_status, "Draft Invoice Linked")
            si_draft.delete()
            cert.reload()
            self.assertEqual(cert.invoicing_status, "Invoice Cancelled — Re-issue Required")
            self.assertEqual(cert.invoice_link_audit[-1].event_type, "Unlinked (Draft Deleted)")

            # 7. Re-issue & submit succeeds cleanly (submitted by second Finance actor Accounts Manager).
            rt.frappe.session.user = "mgr@test.local"
            si2 = _make_summary_si(
                rt, grand_total=seeded["gross_due"], vat_added=seeded["vat_added"]
            ).insert()
            si2.submit()
            cert.reload()
            self.assertEqual(cert.invoicing_status, "Invoiced")
            self.assertEqual(cert.linked_sales_invoice, si2.name)

    def test_regime_b_full_lifecycle_and_payload(self):
        with _slice2b_runtime() as rt:
            seeded = _seed_contract_environment(rt, regime="B")
            rt.frappe.session.user = "finance@test.local"

            payload = rt.ipc_api.get_ipc_invoice_summary_payload("IPC Contract Certificate", "IPCC-002")
            self.assertEqual(Decimal(payload["expected_net_total"]), Decimal("45625.00"))
            self.assertEqual(Decimal(payload["expected_vat_added"]), Decimal("2299.50"))
            self.assertEqual(Decimal(payload["expected_grand_total"]), Decimal("47924.50"))
            self.assertEqual(Decimal(payload["expected_approved_net_payable"]), Decimal("37883.35"))
            self.assertEqual(Decimal(payload["total_settlement_deductions"]), Decimal("10041.15"))
            self.assertEqual(Decimal(payload["summary_row"]["tax_withholding_summary"]), Decimal("456.25"))
            self.assertEqual(Decimal(payload["summary_row"]["vat_withheld_summary"]), Decimal("459.90"))

            si = _make_summary_si(rt, grand_total=seeded["gross_due"], vat_added=seeded["vat_added"]).insert()
            si.submit()
            cert = rt.frappe.get_doc("IPC Contract Certificate", "IPCC-002")
            self.assertEqual(cert.invoicing_status, "Invoiced")
            self.assertIn("Law 157/2025 Existing (36% x 14%)", si.ipc_summary[0].tax_treatment_reference)
            self.assertEqual(len(rt.env.boq_lock_calls), 0)

    def test_governance_guards_sod_fd12_and_immutability(self):
        with _slice2b_runtime() as rt:
            seeded = _seed_contract_environment(rt, regime="A")

            # Administrator without explicit Accountant/Accounts Manager role is rejected.
            rt.frappe.session.user = "Administrator"
            with self.assertRaises(rt.frappe.PermissionError):
                _make_summary_si(rt, grand_total=seeded["gross_due"], vat_added=seeded["vat_added"]).insert()

            rt.frappe.session.user = "finance@test.local"

            # DEC-01: 0 or 2 ipc_summary rows rejected
            si_zero = rt.frappe.get_doc(
                {
                    "doctype": "Sales Invoice",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "project": "PROJ-NM",
                    "currency": "EGP",
                    "disable_rounded_total": 1,
                    "is_ipc_invoice": 1,
                    "ipc_summary": [],
                    "items": [{"item_code": "IPC-CERT-WORKS", "qty": 1, "net_amount": Decimal("45625.00")}],
                    "net_total": Decimal("45625.00"),
                    "total_taxes_and_charges": Decimal("2281.25"),
                    "grand_total": Decimal("47906.25"),
                }
            )
            with self.assertRaises(rt.frappe.ValidationError):
                si_zero.insert()

            # DEC-03: disable_rounded_total = 0 rejected
            si_bad_round = _make_summary_si(
                rt, grand_total=seeded["gross_due"], vat_added=seeded["vat_added"]
            )
            si_bad_round.disable_rounded_total = 0
            with self.assertRaises(rt.frappe.ValidationError):
                si_bad_round.insert()

            # DEC-03: grand_total mismatch > tolerance rejected
            si_bad_total = _make_summary_si(
                rt, grand_total=Decimal("47906.30"), vat_added=seeded["vat_added"]
            )
            with self.assertRaises(rt.frappe.ValidationError):
                si_bad_total.insert()

            # DEC-04: BOQ Item / Stage / Header / Structure / is_progress_billing forbidden
            for bad_key, bad_val in (
                ("boq_item", "ITEM-SA-1"),
                ("boq_item_stage", "STG-1"),
                ("boq_header", "BOQ-SA"),
                ("boq_structure", "STR-SA-1"),
                ("is_progress_billing", 1),
            ):
                si_dec04 = _make_summary_si(
                    rt, grand_total=seeded["gross_due"], vat_added=seeded["vat_added"]
                )
                si_dec04.items[0][bad_key] = bad_val
                with self.assertRaises(rt.frappe.ValidationError):
                    si_dec04.insert()

            # DEC-10: tampered approved_snapshot_sha256 rejected
            rt.env.tables["IPC Contract Certificate"]["IPCC-002"]["approved_snapshot_sha256"] = "0" * 64
            with self.assertRaises(rt.frappe.ValidationError):
                _make_summary_si(rt, grand_total=seeded["gross_due"], vat_added=seeded["vat_added"]).insert()

            # Restore hash; test Commercial Approver SoD on before_submit
            cert_doc = rt.frappe.get_doc("IPC Contract Certificate", "IPCC-002")
            rt.env.tables["IPC Contract Certificate"]["IPCC-002"]["approved_snapshot_sha256"] = (
                rt.ipc_service._compute_contract_cert_approved_snapshot_hash(cert_doc)
            )
            rt.env.tables["IPC Contract Certificate"]["IPCC-002"]["commercial_approver"] = "comm@test.local"
            rt.frappe.session.user = "comm@test.local"
            si_sod = _make_summary_si(
                rt, grand_total=seeded["gross_due"], vat_added=seeded["vat_added"]
            ).insert()
            with self.assertRaises(rt.frappe.PermissionError):
                si_sod.submit()
            si_sod.delete()
            rt.env.tables["IPC Contract Certificate"]["IPCC-002"]["commercial_approver"] = (
                "comm_only@test.local"
            )
            rt.frappe.session.user = "finance@test.local"

            # Immutability guard: tampering non-invoicing field inside invoicing guard throws ValidationError
            cert = rt.frappe.get_doc("IPC Contract Certificate", "IPCC-002")
            with rt.ipc_service._contract_cert_invoicing_transition_context(cert.name):
                cert.approved_net_payable = Decimal("99999.00")
                with self.assertRaises(rt.frappe.ValidationError):
                    cert.save()

            # DEC-11: IPC-000 opening baseline cannot be invoiced
            open_doc = copy.deepcopy(rt.env.tables["IPC Contract Certificate"]["IPCC-002"])
            open_doc["name"] = "IPCC-000"
            open_doc["certificate_number"] = "IPCC-000"
            open_doc["sequence_no"] = 0
            open_doc["is_opening_baseline"] = 1
            open_doc["status"] = "Opening Locked"
            open_doc["invoicing_status"] = "Not Applicable (Opening)"
            open_doc["approved_snapshot_sha256"] = (
                rt.ipc_service._compute_contract_cert_approved_snapshot_hash(rt.frappe.get_doc(open_doc))
            )
            rt.env.insert_raw("IPC Contract Certificate", open_doc)
            with self.assertRaises(rt.frappe.ValidationError):
                _make_summary_si(
                    rt, cert_name="IPCC-000", grand_total=seeded["gross_due"], vat_added=seeded["vat_added"]
                ).insert()

            # DEC-09: negative IPC rejected when negative_ipc_invoicing_enabled = 0
            rt.env.insert_raw("Project", {"name": "PROJ-FD12", "project_name": "FD12"})
            rt.env.insert_raw("BOQ Header", {"name": "BOQ-FD12", "project": "PROJ-FD12", "title": "FD12"})
            rt.env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-FD12",
                    "contract_reference": "CTR-FD12",
                    "boq_header": "BOQ-FD12",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "project": "PROJ-FD12",
                    "currency": "EGP",
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "rounding_tolerance": Decimal("0.01"),
                    "prices_include_vat": 0,
                    "vat_rate_pct": Decimal("5"),
                    "vat_withholding_applies": 0,
                    "vat_regime": "Historical 5% Schedule Tax",
                    "vat_withholding_regime": "None",
                    "negative_ipc_invoicing_enabled": 0,
                    "approval_state": "Active",
                    "status": "Active",
                },
            )
            rt.env.insert_raw(
                "IPC Calculation",
                {
                    "name": "IPC-NEG-01",
                    "ipc_number": "IPC-NEG-01",
                    "sequence_no": 1,
                    "is_opening_baseline": 0,
                    "boq_header": "BOQ-FD12",
                    "commercial_profile": "PROF-FD12",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "project": "PROJ-FD12",
                    "currency": "EGP",
                    "ipc_period_start": "2026-02-01",
                    "ipc_period_end": "2026-02-28",
                    "cutoff_date": "2026-02-28",
                    "status": "Commercial Approved",
                    "invoicing_status": "Pending Invoice",
                    "approved_net_payable": Decimal("-1000.00"),
                    "financial_summary": [
                        {
                            "component_type": "Gross Certified Work (Original)",
                            "approved_amount": Decimal("-1000.00"),
                        },
                        {"component_type": "VAT Added", "approved_amount": Decimal("0.00")},
                        {"component_type": "Approved Net Payable", "approved_amount": Decimal("-1000.00")},
                    ],
                },
            )
            rt.env.tables["IPC Calculation"]["IPC-NEG-01"]["approved_snapshot_sha256"] = (
                rt.ipc_service._compute_approved_snapshot_hash(
                    rt.frappe.get_doc("IPC Calculation", "IPC-NEG-01")
                )
            )
            with self.assertRaises(rt.frappe.ValidationError):
                _make_summary_si(
                    rt,
                    cert_type="IPC Calculation",
                    cert_name="IPC-NEG-01",
                    grand_total=Decimal("-1000.00"),
                    vat_added=Decimal("0.00"),
                ).insert()

            # FD-12 (positive work + 0.00 cash): still requires & allows VAT-bearing Sales Invoice
            rt.env.insert_raw(
                "IPC Calculation",
                {
                    "name": "IPC-FD12-POS",
                    "ipc_number": "IPC-FD12-POS",
                    "sequence_no": 2,
                    "is_opening_baseline": 0,
                    "boq_header": "BOQ-FD12",
                    "commercial_profile": "PROF-FD12",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "project": "PROJ-FD12",
                    "currency": "EGP",
                    "ipc_period_start": "2026-02-01",
                    "ipc_period_end": "2026-02-28",
                    "cutoff_date": "2026-02-28",
                    "status": "Commercial Approved",
                    "invoicing_status": "Pending Invoice",
                    "approved_net_payable": Decimal("0.00"),
                    "financial_summary": [
                        {
                            "component_type": "Gross Certified Work (Original)",
                            "approved_amount": Decimal("45625.00"),
                        },
                        {"component_type": "VAT Added", "approved_amount": Decimal("2281.25")},
                        {"component_type": "Advance Recovery", "approved_amount": Decimal("47906.25")},
                        {"component_type": "Approved Net Payable", "approved_amount": Decimal("0.00")},
                    ],
                },
            )
            rt.env.tables["IPC Calculation"]["IPC-FD12-POS"]["approved_snapshot_sha256"] = (
                rt.ipc_service._compute_approved_snapshot_hash(
                    rt.frappe.get_doc("IPC Calculation", "IPC-FD12-POS")
                )
            )
            si_fd12 = rt.frappe.get_doc(
                {
                    "doctype": "Sales Invoice",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "project": "PROJ-FD12",
                    "currency": "EGP",
                    "disable_rounded_total": 1,
                    "is_ipc_invoice": 1,
                    "ipc_summary": [
                        {"source_certificate_type": "IPC Calculation", "ipc_calculation": "IPC-FD12-POS"}
                    ],
                    "items": [
                        {
                            "item_code": "IPC-CERT-WORKS",
                            "qty": Decimal("1"),
                            "rate": Decimal("45625.00"),
                            "net_amount": Decimal("45625.00"),
                            "is_progress_billing": 0,
                        }
                    ],
                    "net_total": Decimal("45625.00"),
                    "total_taxes_and_charges": Decimal("2281.25"),
                    "grand_total": Decimal("47906.25"),
                }
            ).insert()
            si_fd12.submit()
            self.assertEqual(
                rt.frappe.get_doc("IPC Calculation", "IPC-FD12-POS").invoicing_status, "Invoiced"
            )
            self.assertEqual(Decimal(si_fd12.ipc_summary[0].approved_net_payable), Decimal("0.00"))

            # FD-12 (true zero work + zero cash): Zero-Net Closed rejects Sales Invoice
            rt.env.insert_raw(
                "IPC Calculation",
                {
                    "name": "IPC-FD12-ZERO",
                    "ipc_number": "IPC-FD12-ZERO",
                    "sequence_no": 3,
                    "is_opening_baseline": 0,
                    "boq_header": "BOQ-FD12",
                    "commercial_profile": "PROF-FD12",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "project": "PROJ-FD12",
                    "currency": "EGP",
                    "ipc_period_start": "2026-02-01",
                    "ipc_period_end": "2026-02-28",
                    "cutoff_date": "2026-02-28",
                    "status": "Commercial Approved",
                    "invoicing_status": "Zero-Net Closed",
                    "financial_summary": [
                        {
                            "component_type": "Gross Certified Work (Original)",
                            "approved_amount": Decimal("0"),
                        },
                        {"component_type": "VAT Added", "approved_amount": Decimal("0")},
                        {"component_type": "Approved Net Payable", "approved_amount": Decimal("0")},
                    ],
                },
            )
            rt.env.tables["IPC Calculation"]["IPC-FD12-ZERO"]["approved_snapshot_sha256"] = (
                rt.ipc_service._compute_approved_snapshot_hash(
                    rt.frappe.get_doc("IPC Calculation", "IPC-FD12-ZERO")
                )
            )
            with self.assertRaises(rt.frappe.ValidationError):
                _make_summary_si(
                    rt,
                    cert_type="IPC Calculation",
                    cert_name="IPC-FD12-ZERO",
                    grand_total=Decimal("0.00"),
                    vat_added=Decimal("0.00"),
                ).insert()

            # Also verify non-IPC Sales Invoice is completely unaffected
            non_ipc_si = rt.frappe.get_doc(
                {
                    "doctype": "Sales Invoice",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "currency": "EGP",
                    "is_ipc_invoice": 0,
                    "items": [{"item_code": "REGULAR-SERVICE", "qty": 1, "net_amount": Decimal("1000.00")}],
                    "grand_total": Decimal("1000.00"),
                }
            ).insert()
            self.assertIsNone(non_ipc_si.active_ipc_lock)

    def test_bilingual_print_formats_audit_toggle_and_section15_permissions(self):
        with _slice2b_runtime() as rt:
            _seed_contract_environment(rt, regime="A")
            rt.frappe.session.user = "qs@test.local"

            jinja_env = Environment(autoescape=True)
            jinja_env.filters["bdi_join"] = rt.narrative_sanitizer.bdi_join
            jinja_env.globals["get_ipc_print_context"] = rt.ipc_print.get_ipc_print_context

            cert_pf = json.loads(
                (
                    ROOT
                    / "construction/print_format/bilingual_ipc_contract_certificate"
                    / "bilingual_ipc_contract_certificate.json"
                ).read_text(encoding="utf-8")
            )
            calc_pf = json.loads(
                (
                    ROOT
                    / "construction/print_format/bilingual_ipc_calculation"
                    / "bilingual_ipc_calculation.json"
                ).read_text(encoding="utf-8")
            )

            # 1. Default Owner/Client print copy omits Internal Reconciliation Audit Appendix
            cert_doc = rt.frappe.get_doc("IPC Contract Certificate", "IPCC-002")
            rt.frappe.form_dict = _DictObj()
            html_owner = jinja_env.from_string(cert_pf["html"]).render(doc=cert_doc)
            self.assertIn("New Mansoura Authority", html_owner)
            self.assertIn("47,906.25", html_owner)
            self.assertIn("36,500.00", html_owner)
            self.assertIn("Thirty-Six Thousand Five Hundred Egyptian Pounds Only", html_owner)
            self.assertIn("ستة وثلاثون ألف وخمسمائة جنيه مصري", html_owner)
            self.assertIn("BOQ-SA", html_owner)
            self.assertIn("BOQ-TA", html_owner)
            self.assertIn("VO Attention Required", html_owner)
            self.assertIn("PM-0001", html_owner)
            self.assertNotIn("Internal Reconciliation", html_owner)

            # 2. Internal Audit Appendix copy when include_audit_appendix=1
            rt.frappe.form_dict = _DictObj({"include_audit_appendix": "1"})
            html_audit = jinja_env.from_string(cert_pf["html"]).render(doc=cert_doc)
            self.assertIn("Internal Reconciliation &amp; Override Audit Appendix", html_audit)
            self.assertIn("42,250.00", html_audit)
            self.assertIn("-9,750.00", html_audit)
            self.assertIn("COMMITTEE_CAP", html_audit)
            self.assertIn(cert_doc.approved_snapshot_sha256, html_audit)

            # 3. Standalone IPC Calculation Print Format renders cleanly too
            ipc_sa = rt.frappe.get_doc("IPC Calculation", "IPC-SA-002")
            rt.frappe.form_dict = _DictObj({"include_audit_appendix": "0"})
            html_calc = jinja_env.from_string(calc_pf["html"]).render(doc=ipc_sa)
            self.assertIn("32,500.00", html_calc)
            self.assertNotIn("Internal Reconciliation", html_calc)

            # 4. Section 15 fail-closed denial on Contract Certificate OR member IPC Calculation
            rt.env.denied_read.add(("qs@test.local", "IPC Calculation", "IPC-TA-002"))
            with self.assertRaises(rt.frappe.PermissionError):
                jinja_env.from_string(cert_pf["html"]).render(doc=cert_doc)
            with self.assertRaises(rt.frappe.PermissionError):
                rt.ipc_api.get_ipc_certificate_print_context(
                    "IPC Contract Certificate", "IPCC-002", include_audit_appendix=1
                )

    def test_hooks_and_install_registrations_ast(self):
        hooks_src = (ROOT / "construction/hooks.py").read_text(encoding="utf-8")
        hooks_tree = ast.parse(hooks_src)
        install_src = (ROOT / "construction/install.py").read_text(encoding="utf-8")
        install_tree = ast.parse(install_src)

        assigned = {}
        for node in hooks_tree.body:
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            ):
                assigned[node.targets[0].id] = node.value

        jinja_val = ast.literal_eval(assigned["jinja"])
        self.assertIn("construction.services.ipc_print.get_ipc_print_context", jinja_val["methods"])
        self.assertIn("construction.services.narrative_sanitizer.bdi_join", jinja_val["filters"])

        after_install = ast.literal_eval(assigned["after_install"])
        after_migrate = ast.literal_eval(assigned["after_migrate"])
        self.assertIn("construction.install.setup_ipc_sales_invoice_integration", after_install)
        self.assertIn("construction.install.setup_ipc_sales_invoice_integration", after_migrate)

        translated = ast.literal_eval(assigned["translated_doctypes"])
        self.assertEqual(translated["Sales Invoice IPC Summary"], ["ar"])
        self.assertEqual(translated["IPC Invoice Link Audit"], ["ar"])

        self.assertIn("bilingual_ipc_contract_certificate", install_src)
        self.assertIn("bilingual_ipc_calculation", install_src)
        fn_names = {n.name for n in install_tree.body if isinstance(n, ast.FunctionDef)}
        self.assertIn("setup_ipc_sales_invoice_integration", fn_names)
        self.assertIn("uq_si_active_ipc_lock", install_src)

    def test_finding1_draft_delete_preserves_data_audit_history_and_reissue(self):
        """Finding 1: Data audit link lets Finance delete linked draft SI, retain audit, and replace."""
        audit_schema = json.loads(
            (
                ROOT / "construction/construction/doctype/ipc_invoice_link_audit/ipc_invoice_link_audit.json"
            ).read_text(encoding="utf-8")
        )
        si_field = next(f for f in audit_schema["fields"] if f["fieldname"] == "sales_invoice")
        self.assertEqual(si_field["fieldtype"], "Data")
        self.assertIsNone(si_field.get("options"))

        doctypes_dir = ROOT / "construction/construction/doctype"
        for schema_path in doctypes_dir.glob("*/*.json"):
            data = json.loads(schema_path.read_text(encoding="utf-8"))
            for fld in data.get("fields", []):
                if fld.get("fieldtype") == "Link":
                    self.assertNotEqual(
                        fld.get("options"),
                        "Sales Invoice",
                        f"{schema_path.name}.{fld.get('fieldname')} must not Link-block Sales Invoice deletes",
                    )

        with _slice2b_runtime() as rt:
            seeded = _seed_contract_environment(rt, regime="A")
            rt.frappe.session.user = "finance@test.local"

            si_draft = _make_summary_si(
                rt, grand_total=seeded["gross_due"], vat_added=seeded["vat_added"]
            ).insert()
            draft_name = si_draft.name
            cert = rt.frappe.get_doc("IPC Contract Certificate", "IPCC-002")
            self.assertEqual(cert.invoicing_status, "Draft Invoice Linked")
            self.assertEqual(cert.linked_sales_invoice, draft_name)

            # Delete reloaded draft (even if caller clears in-memory lock before on_trash)
            reloaded_draft = rt.frappe.get_doc("Sales Invoice", draft_name)
            reloaded_draft.delete()

            self.assertNotIn(draft_name, rt.env.tables["Sales Invoice"])
            cert.reload()
            self.assertEqual(cert.invoicing_status, "Pending Invoice")
            self.assertIsNone(cert.linked_sales_invoice)
            self.assertIsNone(cert.active_invoice_lock)
            self.assertEqual(
                [(row.event_type, row.sales_invoice) for row in cert.invoice_link_audit],
                [("Draft Linked", draft_name), ("Unlinked (Draft Deleted)", draft_name)],
            )

            # Replacement invoice links cleanly and submits
            si_replacement = _make_summary_si(
                rt, grand_total=seeded["gross_due"], vat_added=seeded["vat_added"]
            ).insert()
            si_replacement.submit()
            cert.reload()
            self.assertEqual(cert.invoicing_status, "Invoiced")
            self.assertEqual(cert.linked_sales_invoice, si_replacement.name)

    def test_finding2_historical_closing_balances_preserved_across_consecutive_certificates(self):
        """Finding 2: Reprinted IPC-001 keeps 7,175 / 4,275 after IPC-002 updates live policy to 331.25 / 6,556.25."""
        with _slice2b_runtime() as rt:
            env = rt.env
            svc = rt.ipc_service

            env.add_user("qs@test.local", ["QS Engineer", "Project Manager"], full_name="Omar QS")
            env.add_user("fin@test.local", ["Accountant", "Accounts Manager"], full_name="Ahmed Finance")
            env.add_user("cm@test.local", ["Contracts Manager", "Construction Owner"], full_name="Karim CM")

            env.insert_raw("Company", {"name": "NM Contracting", "company_name_ar": "شركة المقاولات"})
            env.insert_raw(
                "Customer",
                {"name": "NUCA Client", "customer_name": "NUCA", "customer_name_in_arabic": "هيئة"},
            )
            env.insert_raw(
                "Project",
                {"name": "PROJ-NM", "project_name": "New Mansoura", "project_name_ar": "المنصورة الجديدة"},
            )
            env.insert_raw("UOM", {"name": "m3", "uom_name_ar": "م3"})
            env.insert_raw(
                "BOQ Header",
                {
                    "name": "BOQ-SA",
                    "title": "Section A",
                    "project": "PROJ-NM",
                    "status": "Locked",
                    "employer_authority_name": "New Mansoura Authority",
                },
            )
            env.insert_raw(
                "BOQ Header",
                {
                    "name": "BOQ-TA",
                    "title": "Section B",
                    "project": "PROJ-NM",
                    "status": "Locked",
                    "employer_authority_name": "New Mansoura Authority",
                },
            )
            env.insert_raw(
                "BOQ Structure",
                {
                    "name": "STR-SA",
                    "boq_header": "BOQ-SA",
                    "wbs_code": "1",
                    "title": "Works SA",
                    "description": "Works SA",
                },
            )
            env.insert_raw(
                "BOQ Structure",
                {
                    "name": "STR-TA",
                    "boq_header": "BOQ-TA",
                    "wbs_code": "2",
                    "title": "Works TA",
                    "description": "Works TA",
                },
            )
            env.insert_raw(
                "BOQ Item",
                {
                    "name": "IT-SA",
                    "boq_header": "BOQ-SA",
                    "structure": "STR-SA",
                    "unit": "m3",
                    "quantity": Decimal("500"),
                    "original_qty": Decimal("500"),
                    "contract_unit_price": Decimal("1000"),
                    "factor": Decimal("1"),
                    "owner_ref_no": "1/1",
                },
            )
            env.insert_raw(
                "BOQ Item",
                {
                    "name": "IT-TA",
                    "boq_header": "BOQ-TA",
                    "structure": "STR-TA",
                    "unit": "m3",
                    "quantity": Decimal("500"),
                    "original_qty": Decimal("500"),
                    "contract_unit_price": Decimal("500"),
                    "factor": Decimal("1"),
                    "owner_ref_no": "2/1",
                },
            )
            env.insert_raw(
                "Advance Recovery Policy",
                {
                    "name": "ADV-HIST",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-SA",
                    "commercial_profile": "PROF-SA",
                    "contract_reference": "CTR-HIST",
                    "original_advance_amount": Decimal("20000.00"),
                    "opening_recovered_amount": Decimal("0.00"),
                    "remaining_advance_balance": Decimal("20000.00"),
                },
            )
            env.insert_raw(
                "Retention Policy",
                {
                    "name": "RET-INIT-HIST",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-SA",
                    "commercial_profile": "PROF-SA",
                    "contract_reference": "CTR-HIST",
                    "retention_type": "Initial Retention",
                    "cumulative_balance": Decimal("0.00"),
                },
            )
            for hdr, prof, tol in (("BOQ-SA", "PROF-SA", "TOL-SA"), ("BOQ-TA", "PROF-TA", "TOL-TA")):
                env.insert_raw(
                    "Contract Quantity Tolerance Policy",
                    {
                        "name": tol,
                        "tolerance_reference_qty": "Original Tender Qty",
                        "increase_tolerance_pct": Decimal("25"),
                        "decrease_tolerance_pct": Decimal("25"),
                        "vo_attention_threshold": Decimal("25"),
                        "rate_treatment_within_tolerance": "Contract Rate Unchanged",
                        "rate_treatment_beyond_tolerance": "Require Approved Revised Rate / VO",
                    },
                )
                env.insert_raw(
                    "Contract Commercial Profile",
                    {
                        "name": prof,
                        "contract_reference": "CTR-HIST",
                        "boq_header": hdr,
                        "company": "NM Contracting",
                        "customer": "NUCA Client",
                        "project": "PROJ-NM",
                        "currency": "EGP",
                        "rounding_precision": 2,
                        "rounding_mode": "ROUND_HALF_UP",
                        "rounding_tolerance": Decimal("0.01"),
                        "prices_include_vat": 0,
                        "vat_rate_pct": Decimal("5"),
                        "vat_withholding_applies": 1,
                        "vat_regime": "Historical 5% Schedule Tax",
                        "vat_withholding_regime": "Full Employer Withholding (100%)",
                        "quantity_tolerance_policy": tol,
                        "advance_recovery_policy_reference": "ADV-HIST",
                        "initial_retention_policy_reference": "RET-INIT-HIST",
                        "approval_state": "Active",
                        "status": "Active",
                    },
                )

            def _seed_contract_cert(
                name,
                seq,
                status,
                cutoff,
                *,
                prev_adv,
                app_adv,
                prev_ret,
                app_ret,
                period_work,
                net_pay,
                is_open=0,
            ):
                m_sa = f"IPC-SA-{seq}"
                m_ta = f"IPC-TA-{seq}"
                for m_name, hdr, prof, it_id in (
                    (m_sa, "BOQ-SA", "PROF-SA", "IT-SA"),
                    (m_ta, "BOQ-TA", "PROF-TA", "IT-TA"),
                ):
                    env.insert_raw(
                        "IPC Calculation",
                        {
                            "name": m_name,
                            "ipc_number": m_name,
                            "sequence_no": seq,
                            "is_opening_baseline": is_open,
                            "boq_header": hdr,
                            "commercial_profile": prof,
                            "company": "NM Contracting",
                            "customer": "NUCA Client",
                            "project": "PROJ-NM",
                            "currency": "EGP",
                            "contract_reference": "CTR-HIST",
                            "contract_certificate": name,
                            "ipc_period_start": cutoff,
                            "ipc_period_end": cutoff,
                            "cutoff_date": cutoff,
                            "rounding_precision_snapshot": 2,
                            "rounding_mode_snapshot": "ROUND_HALF_UP",
                            "prices_include_vat_snapshot": 0,
                            "vat_rate_pct_snapshot": Decimal("5"),
                            "vat_withholding_applies_snapshot": 1,
                            "status": status,
                            "finance_verified_by": "fin@test.local" if is_open else None,
                            "prepared_by": "qs@test.local",
                            "submitted_by": "qs@test.local",
                            "consultant_recorded_by": "qs@test.local",
                            "owner_ipc_reference": f"OWN-{name}",
                            "owner_ipc_document": f"FILE-{name}",
                            "source_response_snapshot": json.dumps({"items": []}),
                            "items": [
                                {
                                    "boq_item": it_id,
                                    "boq_structure": "STR-SA" if hdr == "BOQ-SA" else "STR-TA",
                                    "uom": "m3",
                                    "original_qty": Decimal("500"),
                                    "contractual_total_qty": Decimal("500"),
                                    "applicable_rate": Decimal("1000"),
                                    "factor": Decimal("1"),
                                    "accepted_measured_cum_qty": Decimal("10") * seq,
                                    "current_certified_cum_qty": Decimal("10") * seq,
                                    "period_certified_qty": Decimal("10") if seq else Decimal("0"),
                                    "gross_certified_value": Decimal("10000")
                                    if hdr == "BOQ-SA"
                                    else Decimal("5000"),
                                    "net_value_after_deduction": Decimal("10000")
                                    if hdr == "BOQ-SA"
                                    else Decimal("5000"),
                                    "approved_value": Decimal("10000")
                                    if hdr == "BOQ-SA"
                                    else Decimal("5000"),
                                }
                            ],
                            "financial_summary": [],
                        },
                    )
                env.insert_raw(
                    "File",
                    {
                        "name": f"FILE-{name}",
                        "attached_to_doctype": "IPC Contract Certificate",
                        "attached_to_name": name,
                        "is_private": 1,
                        "raw_bytes": f"%PDF-1.4-{name}".encode(),
                    },
                )
                env.insert_raw(
                    "IPC Contract Certificate",
                    {
                        "name": name,
                        "certificate_number": name,
                        "sequence_no": seq,
                        "is_opening_baseline": is_open,
                        "contract_reference": "CTR-HIST",
                        "lead_boq_header": "BOQ-SA",
                        "lead_commercial_profile": "PROF-SA",
                        "company": "NM Contracting",
                        "customer": "NUCA Client",
                        "project": "PROJ-NM",
                        "currency": "EGP",
                        "advance_recovery_policy": "ADV-HIST",
                        "initial_retention_policy": "RET-INIT-HIST",
                        "ipc_period_start": cutoff,
                        "ipc_period_end": cutoff,
                        "cutoff_date": cutoff,
                        "rounding_precision_snapshot": 2,
                        "rounding_mode_snapshot": "ROUND_HALF_UP",
                        "prices_include_vat_snapshot": 0,
                        "vat_rate_pct_snapshot": Decimal("5"),
                        "vat_withholding_applies_snapshot": 1,
                        "status": status,
                        "finance_verified_by": "fin@test.local" if is_open else None,
                        "prepared_by": "qs@test.local",
                        "submitted_by": "qs@test.local",
                        "consultant_recorded_by": "qs@test.local",
                        "owner_ipc_reference": f"OWN-{name}",
                        "owner_ipc_document": f"FILE-{name}",
                        "approved_net_payable": net_pay,
                        "period_net_certified_work": period_work,
                        "members": [
                            {
                                "boq_header": "BOQ-SA",
                                "ipc_calculation": m_sa,
                                "commercial_profile": "PROF-SA",
                                "cumulative_net_certified_work": Decimal("10000"),
                                "period_net_certified_work": Decimal("10000"),
                            },
                            {
                                "boq_header": "BOQ-TA",
                                "ipc_calculation": m_ta,
                                "commercial_profile": "PROF-TA",
                                "cumulative_net_certified_work": Decimal("5000"),
                                "period_net_certified_work": Decimal("5000"),
                            },
                        ],
                        "financial_summary": [
                            {
                                "component_type": "Gross Certified Work (Original)",
                                "direction": "Addition",
                                "cumulative_previous_amount": Decimal("0"),
                                "system_calculated_amount": period_work,
                                "owner_certified_amount": period_work,
                                "approved_amount": period_work,
                                "cumulative_current_amount": period_work,
                            },
                            {
                                "component_type": "Advance Recovery",
                                "direction": "Deduction",
                                "cumulative_previous_amount": prev_adv,
                                "system_calculated_amount": Decimal("0"),
                                "owner_certified_amount": app_adv,
                                "approved_amount": app_adv,
                                "cumulative_current_amount": prev_adv + app_adv,
                            },
                            {
                                "component_type": "Initial Retention",
                                "direction": "Deduction",
                                "cumulative_previous_amount": prev_ret,
                                "system_calculated_amount": Decimal("0"),
                                "owner_certified_amount": app_ret,
                                "approved_amount": app_ret,
                                "cumulative_current_amount": prev_ret + app_ret,
                            },
                            {
                                "component_type": "Approved Net Payable",
                                "direction": "Net Total",
                                "cumulative_previous_amount": Decimal("0"),
                                "system_calculated_amount": net_pay,
                                "owner_certified_amount": net_pay,
                                "approved_amount": net_pay,
                                "cumulative_current_amount": net_pay,
                            },
                        ],
                    },
                )

            rt.frappe.session.user = "cm@test.local"
            _seed_contract_cert(
                "IPCC-HIST-000",
                0,
                "Draft",
                "2026-01-01",
                prev_adv=Decimal("0.00"),
                app_adv=Decimal("0.00"),
                prev_ret=Decimal("0.00"),
                app_ret=Decimal("0.00"),
                period_work=Decimal("0.00"),
                net_pay=Decimal("0.00"),
                is_open=1,
            )
            cert0 = svc.lock_contract_opening_certificate("IPCC-HIST-000")
            self.assertEqual(cert0.closing_balances_snapshotted, 1)
            self.assertEqual(Decimal(str(cert0.closing_advance_balance_snapshot)), Decimal("20000.00"))
            self.assertEqual(Decimal(str(cert0.closing_initial_retention_balance_snapshot)), Decimal("0.00"))

            _seed_contract_cert(
                "IPCC-HIST-001",
                1,
                "Consultant Signed — Pending Commercial Approval",
                "2026-01-31",
                prev_adv=Decimal("0.00"),
                app_adv=Decimal("12825.00"),
                prev_ret=Decimal("0.00"),
                app_ret=Decimal("4275.00"),
                period_work=Decimal("85500.00"),
                net_pay=Decimal("68400.00"),
            )
            _seed_finance_verification(rt, "IPC Contract Certificate", "IPCC-HIST-001")
            cert1 = svc.approve_contract_certificate_commercial("IPCC-HIST-001")
            self.assertEqual(cert1.closing_balances_snapshotted, 1)
            self.assertEqual(Decimal(str(cert1.closing_advance_balance_snapshot)), Decimal("7175.00"))
            self.assertEqual(
                Decimal(str(cert1.closing_initial_retention_balance_snapshot)), Decimal("4275.00")
            )

            _seed_contract_cert(
                "IPCC-HIST-002",
                2,
                "Consultant Signed — Pending Commercial Approval",
                "2026-02-28",
                prev_adv=Decimal("12825.00"),
                app_adv=Decimal("6843.75"),
                prev_ret=Decimal("4275.00"),
                app_ret=Decimal("2281.25"),
                period_work=Decimal("45625.00"),
                net_pay=Decimal("36500.00"),
            )
            _seed_finance_verification(rt, "IPC Contract Certificate", "IPCC-HIST-002")
            cert2 = svc.approve_contract_certificate_commercial("IPCC-HIST-002")
            self.assertEqual(Decimal(str(cert2.closing_advance_balance_snapshot)), Decimal("331.25"))
            self.assertEqual(
                Decimal(str(cert2.closing_initial_retention_balance_snapshot)), Decimal("6556.25")
            )
            self.assertEqual(
                Decimal(str(env.tables["Advance Recovery Policy"]["ADV-HIST"]["remaining_advance_balance"])),
                Decimal("331.25"),
            )
            self.assertEqual(
                Decimal(str(env.tables["Retention Policy"]["RET-INIT-HIST"]["cumulative_balance"])),
                Decimal("6556.25"),
            )

            # Reprint BOTH IPCC-001 (plus member IPC-SA-1) and IPCC-002 after IPCC-002 updated live policies
            jinja_env = Environment(autoescape=True)
            jinja_env.filters["bdi_join"] = rt.narrative_sanitizer.bdi_join
            jinja_env.globals["get_ipc_print_context"] = rt.ipc_print.get_ipc_print_context
            cert_pf = json.loads(
                (
                    ROOT
                    / "construction/print_format/bilingual_ipc_contract_certificate"
                    / "bilingual_ipc_contract_certificate.json"
                ).read_text(encoding="utf-8")
            )
            calc_pf = json.loads(
                (
                    ROOT
                    / "construction/print_format/bilingual_ipc_calculation"
                    / "bilingual_ipc_calculation.json"
                ).read_text(encoding="utf-8")
            )

            rt.frappe.session.user = "qs@test.local"
            cert1.reload()
            cert2.reload()
            ipc1_sa = rt.frappe.get_doc("IPC Calculation", "IPC-SA-1")

            ctx1 = rt.ipc_print.get_ipc_print_context(cert1)
            self.assertEqual(ctx1["balances"]["remaining_advance_balance"], "7,175.00")
            self.assertEqual(ctx1["balances"]["initial_retention_held"], "4,275.00")
            html1 = jinja_env.from_string(cert_pf["html"]).render(doc=cert1)
            self.assertIn("7,175.00", html1)
            self.assertIn("4,275.00", html1)
            self.assertNotIn("331.25", html1)
            self.assertNotIn("6,556.25", html1)

            html1_member = jinja_env.from_string(calc_pf["html"]).render(doc=ipc1_sa)
            self.assertIn("7,175.00", html1_member)
            self.assertIn("4,275.00", html1_member)

            html2 = jinja_env.from_string(cert_pf["html"]).render(doc=cert2)
            self.assertIn("331.25", html2)
            self.assertIn("6,556.25", html2)

            # Standalone IPC Calculation approval stamps closing balance snapshot & survives later mutations
            env.insert_raw(
                "BOQ Header", {"name": "BOQ-STD", "title": "Std", "project": "PROJ-NM", "status": "Locked"}
            )
            env.insert_raw(
                "BOQ Structure", {"name": "STR-STD", "boq_header": "BOQ-STD", "wbs_code": "1", "title": "Std"}
            )
            env.insert_raw(
                "BOQ Item",
                {
                    "name": "IT-STD",
                    "boq_header": "BOQ-STD",
                    "structure": "STR-STD",
                    "unit": "m3",
                    "quantity": Decimal("100"),
                    "original_qty": Decimal("100"),
                    "contract_unit_price": Decimal("100"),
                    "factor": Decimal("1"),
                },
            )
            env.insert_raw(
                "Advance Recovery Policy",
                {
                    "name": "ADV-STD",
                    "project": "PROJ-NM",
                    "boq_header": "BOQ-STD",
                    "commercial_profile": "PROF-STD",
                    "original_advance_amount": Decimal("500.00"),
                    "opening_recovered_amount": Decimal("0.00"),
                    "remaining_advance_balance": Decimal("500.00"),
                },
            )
            env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-STD",
                    "contract_reference": "BOQ-STD",
                    "boq_header": "BOQ-STD",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "project": "PROJ-NM",
                    "currency": "EGP",
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "quantity_tolerance_policy": "TOL-SA",
                    "advance_recovery_policy_reference": "ADV-STD",
                    "approval_state": "Active",
                    "status": "Active",
                },
            )
            env.insert_raw(
                "File",
                {
                    "name": "FILE-STD-1",
                    "attached_to_doctype": "IPC Calculation",
                    "attached_to_name": "IPC-STD-1",
                    "is_private": 1,
                    "raw_bytes": b"%PDF-1.4-STD",
                },
            )
            env.insert_raw(
                "IPC Calculation",
                {
                    "name": "IPC-STD-1",
                    "ipc_number": "IPC-STD-1",
                    "sequence_no": 1,
                    "is_opening_baseline": 0,
                    "boq_header": "BOQ-STD",
                    "commercial_profile": "PROF-STD",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "project": "PROJ-NM",
                    "currency": "EGP",
                    "ipc_period_start": "2026-01-01",
                    "ipc_period_end": "2026-01-31",
                    "cutoff_date": "2026-01-31",
                    "status": "Consultant Signed — Pending Commercial Approval",
                    "prepared_by": "qs@test.local",
                    "submitted_by": "qs@test.local",
                    "consultant_recorded_by": "qs@test.local",
                    "owner_ipc_document": "FILE-STD-1",
                    "approved_net_payable": Decimal("0.00"),
                    "source_response_snapshot": json.dumps({"items": []}),
                    "items": [
                        {
                            "boq_item": "IT-STD",
                            "boq_structure": "STR-STD",
                            "uom": "m3",
                            "original_qty": Decimal("100"),
                            "contractual_total_qty": Decimal("100"),
                            "applicable_rate": Decimal("100"),
                            "factor": Decimal("1"),
                            "accepted_measured_cum_qty": Decimal("5"),
                            "current_certified_cum_qty": Decimal("5"),
                            "approved_value": Decimal("500.00"),
                        }
                    ],
                    "financial_summary": [
                        {
                            "component_type": "Gross Certified Work (Original)",
                            "direction": "Addition",
                            "cumulative_previous_amount": Decimal("0"),
                            "system_calculated_amount": Decimal("500.00"),
                            "owner_certified_amount": Decimal("500.00"),
                            "approved_amount": Decimal("500.00"),
                            "cumulative_current_amount": Decimal("500.00"),
                        },
                        {
                            "component_type": "Advance Recovery",
                            "direction": "Deduction",
                            "cumulative_previous_amount": Decimal("0"),
                            "system_calculated_amount": Decimal("0"),
                            "owner_certified_amount": Decimal("500.00"),
                            "approved_amount": Decimal("500.00"),
                            "cumulative_current_amount": Decimal("500.00"),
                        },
                        {
                            "component_type": "Approved Net Payable",
                            "direction": "Net Total",
                            "cumulative_previous_amount": Decimal("0"),
                            "system_calculated_amount": Decimal("0.00"),
                            "owner_certified_amount": Decimal("0.00"),
                            "approved_amount": Decimal("0.00"),
                            "cumulative_current_amount": Decimal("0.00"),
                        },
                    ],
                },
            )
            rt.frappe.session.user = "cm@test.local"
            _seed_finance_verification(rt, "IPC Calculation", "IPC-STD-1")
            std1 = svc.approve_ipc_commercial("IPC-STD-1")
            self.assertEqual(std1.closing_balances_snapshotted, 1)
            self.assertEqual(Decimal(str(std1.closing_advance_balance_snapshot)), Decimal("0.00"))
            # Even if live policy is later edited/overwritten, zero-advance snapshot still prints 0.00
            env.tables["Advance Recovery Policy"]["ADV-STD"]["remaining_advance_balance"] = Decimal("500.00")
            rt.frappe.session.user = "qs@test.local"
            ctx_std1 = rt.ipc_print.get_ipc_print_context(std1)
            self.assertEqual(ctx_std1["balances"]["remaining_advance_balance"], "0.00")

            # Legacy pre-snapshot certificate (Slice 2A) must NEVER read mutable live policy values
            legacy_copy = copy.deepcopy(env.tables["IPC Contract Certificate"]["IPCC-HIST-001"])
            legacy_copy["closing_balances_snapshotted"] = 0
            legacy_copy["closing_advance_balance_snapshot"] = Decimal("0.00")
            legacy_copy["closing_initial_retention_balance_snapshot"] = Decimal("0.00")
            legacy_copy["closing_final_retention_balance_snapshot"] = Decimal("0.00")

            rt.frappe.session.user = "qs@test.local"
            ctx_legacy_before = rt.ipc_print.get_ipc_print_context(rt.frappe.get_doc(legacy_copy))
            self.assertFalse(ctx_legacy_before["balances"]["remaining_advance_balance_available"])
            self.assertEqual(
                ctx_legacy_before["balances"]["remaining_advance_balance"],
                "Unavailable (not snapshotted)",
            )
            self.assertTrue(ctx_legacy_before["balances"]["initial_retention_held_available"])
            self.assertEqual(ctx_legacy_before["balances"]["initial_retention_held"], "4,275.00")
            self.assertFalse(ctx_legacy_before["balances"]["final_retention_held_available"])
            self.assertEqual(
                ctx_legacy_before["balances"]["final_retention_held"],
                "Unavailable (not snapshotted)",
            )

            # Edit Advance Recovery Policy via real controller validate/save (20,000 -> 25,000, opening 0 -> 1,000)
            adv_hist = rt.frappe.get_doc("Advance Recovery Policy", "ADV-HIST")
            adv_hist.original_advance_amount = Decimal("25000.00")
            adv_hist.opening_recovered_amount = Decimal("1000.00")
            adv_hist.save()

            # Snapshotted Slice 2B cert1 retains exact 7,175.00 / 4,275.00 (never 12,175.00)
            cert1.reload()
            ctx1_after_edit = rt.ipc_print.get_ipc_print_context(cert1)
            self.assertTrue(ctx1_after_edit["balances"]["remaining_advance_balance_available"])
            self.assertEqual(ctx1_after_edit["balances"]["remaining_advance_balance"], "7,175.00")
            self.assertEqual(ctx1_after_edit["balances"]["initial_retention_held"], "4,275.00")
            html1_after_edit = jinja_env.from_string(cert_pf["html"]).render(doc=cert1)
            self.assertIn("7,175.00", html1_after_edit)
            self.assertIn("4,275.00", html1_after_edit)
            self.assertNotIn("12,175.00", html1_after_edit)

            # Legacy Slice 2A reprint remains unaffected by policy edit & displays bilingual unavailable marker
            ctx_legacy_after = rt.ipc_print.get_ipc_print_context(rt.frappe.get_doc(legacy_copy))
            self.assertEqual(ctx_legacy_after["balances"], ctx_legacy_before["balances"])
            html_legacy = jinja_env.from_string(cert_pf["html"]).render(doc=rt.frappe.get_doc(legacy_copy))
            self.assertIn("Unavailable (not snapshotted)", html_legacy)
            self.assertIn("غير متاح (شهادة سابقة)", html_legacy)
            self.assertIn("4,275.00", html_legacy)
            self.assertNotIn("12,175.00", html_legacy)
            self.assertNotIn("7,175.00", html_legacy)
            self.assertNotIn("Unavailable (not snapshotted) EGP", html_legacy)

            # Standalone IPC Calculation: policy edit (500 -> 5,500) preserves snapshotted 0.00 & legacy Unavailable
            adv_std = rt.frappe.get_doc("Advance Recovery Policy", "ADV-STD")
            adv_std.original_advance_amount = Decimal("5500.00")
            adv_std.save()
            std1.reload()
            ctx_std1_after = rt.ipc_print.get_ipc_print_context(std1)
            self.assertTrue(ctx_std1_after["balances"]["remaining_advance_balance_available"])
            self.assertEqual(ctx_std1_after["balances"]["remaining_advance_balance"], "0.00")

            legacy_std_copy = copy.deepcopy(env.tables["IPC Calculation"]["IPC-STD-1"])
            legacy_std_copy["closing_balances_snapshotted"] = 0
            legacy_std_copy["closing_advance_balance_snapshot"] = Decimal("0.00")
            legacy_std_copy["closing_initial_retention_balance_snapshot"] = Decimal("0.00")
            legacy_std_copy["closing_final_retention_balance_snapshot"] = Decimal("0.00")
            ctx_legacy_std = rt.ipc_print.get_ipc_print_context(rt.frappe.get_doc(legacy_std_copy))
            self.assertFalse(ctx_legacy_std["balances"]["remaining_advance_balance_available"])
            self.assertEqual(
                ctx_legacy_std["balances"]["remaining_advance_balance"],
                "Unavailable (not snapshotted)",
            )
            html_legacy_std = jinja_env.from_string(calc_pf["html"]).render(
                doc=rt.frappe.get_doc(legacy_std_copy)
            )
            self.assertIn("Unavailable (not snapshotted)", html_legacy_std)
            self.assertIn("غير متاح (شهادة سابقة)", html_legacy_std)
            self.assertNotIn("5,000.00", html_legacy_std)
            self.assertNotIn("Unavailable (not snapshotted) EGP", html_legacy_std)

            # Direct Draft write of closing snapshot fields is rejected by controller
            with self.assertRaises(rt.frappe.ValidationError):
                rt.frappe.get_doc(
                    {
                        "doctype": "IPC Calculation",
                        "boq_header": "BOQ-STD",
                        "commercial_profile": "PROF-STD",
                        "ipc_number": "IPC-STD-BAD",
                        "sequence_no": 2,
                        "is_opening_baseline": 0,
                        "closing_advance_balance_snapshot": Decimal("100.00"),
                        "items": [{"boq_item": "IT-STD"}],
                    }
                ).insert()

            # Verify invoicing immutability guard blocks mutating closing balance snapshots
            with svc._contract_cert_invoicing_transition_context(cert1.name):
                cert1.closing_advance_balance_snapshot = Decimal("1.00")
                with self.assertRaises(rt.frappe.ValidationError):
                    cert1.save()

    def test_legacy_slice_2a_snapshot_hash_invoicing_compatibility(self):
        """Finding 1 (compat): Legacy Slice 2A 12-key hashes verify cleanly for both IPC types; tampering fails."""
        with _slice2b_runtime() as rt:
            seeded = _seed_contract_environment(rt, regime="A")
            env = rt.env
            svc = rt.ipc_service
            eng = rt.ipc_engine
            env.tables["BOQ Header"]["BOQ-SA"]["status"] = "Locked"
            env.tables["BOQ Header"]["BOQ-TA"]["status"] = "Locked"
            env.tables["Contract Commercial Profile"]["PROF-SA"]["approval_state"] = "Active"
            env.tables["Contract Commercial Profile"]["PROF-TA"]["approval_state"] = "Active"

            def _literal_v1_ipc_hash(doc_dict: dict) -> str:
                payload = {
                    "name": doc_dict["name"],
                    "boq_header": doc_dict["boq_header"],
                    "ipc_number": doc_dict["ipc_number"],
                    "sequence_no": int(doc_dict["sequence_no"]),
                    "is_opening_baseline": int(doc_dict["is_opening_baseline"]),
                    "cutoff_date": str(doc_dict.get("cutoff_date") or ""),
                    "source_response_hash": doc_dict.get("source_response_hash") or "",
                    "evidence_manifest_hash": doc_dict.get("evidence_manifest_hash") or "",
                    "owner_ipc_document_hash": doc_dict.get("owner_ipc_document_hash") or "",
                    "approved_net_payable": eng.dec_str(eng.to_decimal(doc_dict["approved_net_payable"])),
                    "items": [
                        {
                            "boq_item": row["boq_item"],
                            "current_certified_cum_qty": eng.dec_str(
                                eng.to_decimal(row["current_certified_cum_qty"])
                            ),
                            "approved_value": eng.dec_str(eng.to_decimal(row["approved_value"])),
                            "progress_retention_pct": eng.dec_str(
                                eng.to_decimal(row.get("progress_retention_pct"))
                            ),
                            "deduction_value": eng.dec_str(eng.to_decimal(row.get("deduction_value"))),
                            "net_value_after_deduction": eng.dec_str(
                                eng.to_decimal(row.get("net_value_after_deduction"))
                            ),
                        }
                        for row in (doc_dict.get("items") or ())
                    ],
                    "financial_summary": [
                        {
                            "component_type": row["component_type"],
                            "approved_amount": eng.dec_str(eng.to_decimal(row["approved_amount"])),
                            "cumulative_current_amount": eng.dec_str(
                                eng.to_decimal(row.get("cumulative_current_amount"))
                            ),
                        }
                        for row in (doc_dict.get("financial_summary") or ())
                    ],
                }
                return eng.compute_canonical_sha256(payload)

            def _literal_v1_cert_hash(cert_dict: dict) -> str:
                payload = {
                    "name": cert_dict["name"],
                    "project": cert_dict["project"],
                    "contract_reference": cert_dict.get("contract_reference") or "",
                    "certificate_number": cert_dict["certificate_number"],
                    "sequence_no": int(cert_dict["sequence_no"]),
                    "is_opening_baseline": int(cert_dict["is_opening_baseline"]),
                    "cutoff_date": str(cert_dict.get("cutoff_date") or ""),
                    "evidence_manifest_hash": cert_dict.get("evidence_manifest_hash") or "",
                    "owner_ipc_document_hash": cert_dict.get("owner_ipc_document_hash") or "",
                    "approved_net_payable": eng.dec_str(eng.to_decimal(cert_dict["approved_net_payable"])),
                    "members": [
                        {
                            "boq_header": row["boq_header"],
                            "ipc_calculation": row["ipc_calculation"],
                            "cumulative_net_certified_work": eng.dec_str(
                                eng.to_decimal(row.get("cumulative_net_certified_work"))
                            ),
                            "period_net_certified_work": eng.dec_str(
                                eng.to_decimal(row.get("period_net_certified_work"))
                            ),
                        }
                        for row in (cert_dict.get("members") or ())
                    ],
                    "financial_summary": [
                        {
                            "component_type": row["component_type"],
                            "approved_amount": eng.dec_str(eng.to_decimal(row["approved_amount"])),
                            "cumulative_current_amount": eng.dec_str(
                                eng.to_decimal(row.get("cumulative_current_amount"))
                            ),
                        }
                        for row in (cert_dict.get("financial_summary") or ())
                    ],
                }
                return eng.compute_canonical_sha256(payload)

            # Part A: Legacy Slice 2A Contract Certificate (migrated with closing_balances_snapshotted = 0)
            sa_2a = copy.deepcopy(env.tables["IPC Calculation"]["IPC-SA-002"])
            sa_2a.update(
                {
                    "name": "IPC-SA-2A",
                    "ipc_number": "IPC-SA-2A",
                    "contract_certificate": "IPCC-2A-LEG",
                    "closing_balances_snapshotted": 0,
                    "closing_advance_balance_snapshot": Decimal("0.00"),
                    "closing_initial_retention_balance_snapshot": Decimal("0.00"),
                    "closing_final_retention_balance_snapshot": Decimal("0.00"),
                }
            )
            sa_2a["approved_snapshot_sha256"] = _literal_v1_ipc_hash(sa_2a)
            env.insert_raw("IPC Calculation", sa_2a)

            ta_2a = copy.deepcopy(env.tables["IPC Calculation"]["IPC-TA-002"])
            ta_2a.update(
                {
                    "name": "IPC-TA-2A",
                    "ipc_number": "IPC-TA-2A",
                    "contract_certificate": "IPCC-2A-LEG",
                    "closing_balances_snapshotted": 0,
                    "closing_advance_balance_snapshot": Decimal("0.00"),
                    "closing_initial_retention_balance_snapshot": Decimal("0.00"),
                    "closing_final_retention_balance_snapshot": Decimal("0.00"),
                }
            )
            ta_2a["approved_snapshot_sha256"] = _literal_v1_ipc_hash(ta_2a)
            env.insert_raw("IPC Calculation", ta_2a)

            cert_2a = copy.deepcopy(env.tables["IPC Contract Certificate"]["IPCC-002"])
            cert_2a.update(
                {
                    "name": "IPCC-2A-LEG",
                    "certificate_number": "IPCC-2A-LEG",
                    "members": [
                        {
                            "boq_header": "BOQ-SA",
                            "ipc_calculation": "IPC-SA-2A",
                            "commercial_profile": "PROF-SA",
                        },
                        {
                            "boq_header": "BOQ-TA",
                            "ipc_calculation": "IPC-TA-2A",
                            "commercial_profile": "PROF-TA",
                        },
                    ],
                    "closing_balances_snapshotted": 0,
                    "closing_advance_balance_snapshot": Decimal("0.00"),
                    "closing_initial_retention_balance_snapshot": Decimal("0.00"),
                    "closing_final_retention_balance_snapshot": Decimal("0.00"),
                }
            )
            v1_cert_hash = _literal_v1_cert_hash(cert_2a)
            self.assertNotEqual(
                v1_cert_hash,
                svc._compute_contract_cert_approved_snapshot_hash(
                    rt.frappe.get_doc(cert_2a), include_closing_balances=True
                ),
            )
            cert_2a["approved_snapshot_sha256"] = v1_cert_hash
            env.insert_raw("IPC Contract Certificate", cert_2a)

            rt.frappe.session.user = "finance@test.local"
            payload_cert = rt.ipc_api.get_ipc_invoice_summary_payload(
                "IPC Contract Certificate", "IPCC-2A-LEG"
            )
            self.assertEqual(payload_cert["summary_row"]["approved_snapshot_sha256"], v1_cert_hash)
            si_leg_cert = _make_summary_si(
                rt,
                cert_type="IPC Contract Certificate",
                cert_name="IPCC-2A-LEG",
                grand_total=seeded["gross_due"],
                vat_added=seeded["vat_added"],
            ).insert()
            si_leg_cert.submit()
            leg_cert_doc = rt.frappe.get_doc("IPC Contract Certificate", "IPCC-2A-LEG")
            self.assertEqual(leg_cert_doc.invoicing_status, "Invoiced")
            self.assertEqual(leg_cert_doc.linked_sales_invoice, si_leg_cert.name)

            rt.frappe.session.user = "comm_only@test.local"
            self.assertEqual(
                svc.approve_contract_certificate_commercial("IPCC-2A-LEG").approved_snapshot_sha256,
                v1_cert_hash,
            )

            # Tamper checks on fresh legacy Contract Certificate copy
            rt.frappe.session.user = "finance@test.local"
            cert_tamper = copy.deepcopy(cert_2a)
            cert_tamper.update(
                {
                    "name": "IPCC-2A-TAMPER",
                    "certificate_number": "IPCC-2A-TAMPER",
                    "approved_snapshot_sha256": _literal_v1_cert_hash(
                        {**cert_2a, "name": "IPCC-2A-TAMPER", "certificate_number": "IPCC-2A-TAMPER"}
                    ),
                }
            )
            env.insert_raw("IPC Contract Certificate", cert_tamper)

            for field_name, bad_val in (
                ("closing_balances_snapshotted", 1),
                ("closing_advance_balance_snapshot", Decimal("100.00")),
                ("approved_net_payable", Decimal("99999.00")),
            ):
                orig_val = env.tables["IPC Contract Certificate"]["IPCC-2A-TAMPER"][field_name]
                env.tables["IPC Contract Certificate"]["IPCC-2A-TAMPER"][field_name] = bad_val
                with self.assertRaises(rt.frappe.ValidationError):
                    _make_summary_si(
                        rt,
                        cert_type="IPC Contract Certificate",
                        cert_name="IPCC-2A-TAMPER",
                        grand_total=seeded["gross_due"],
                        vat_added=seeded["vat_added"],
                    ).insert()
                env.tables["IPC Contract Certificate"]["IPCC-2A-TAMPER"][field_name] = orig_val

            # Part B: Legacy Slice 2A Standalone IPC Calculation
            env.insert_raw(
                "BOQ Header",
                {"name": "BOQ-STD-2A", "title": "Std 2A", "project": "PROJ-NM", "status": "Locked"},
            )
            env.insert_raw(
                "BOQ Structure",
                {"name": "STR-STD-2A", "boq_header": "BOQ-STD-2A", "wbs_code": "1", "title": "Works"},
            )
            env.insert_raw(
                "BOQ Item",
                {
                    "name": "IT-STD-2A",
                    "boq_header": "BOQ-STD-2A",
                    "structure": "STR-STD-2A",
                    "owner_ref_no": "1",
                },
            )
            env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-STD-2A",
                    "contract_reference": "CTR-STD-2A",
                    "boq_header": "BOQ-STD-2A",
                    "company": "NM Contracting",
                    "customer": "NUCA Client",
                    "project": "PROJ-NM",
                    "currency": "EGP",
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "rounding_tolerance": Decimal("0.01"),
                    "prices_include_vat": 0,
                    "vat_rate_pct": Decimal("5"),
                    "vat_withholding_applies": 1,
                    "vat_regime": "Historical 5% Schedule Tax",
                    "vat_withholding_regime": "Full Employer Withholding (100%)",
                    "negative_ipc_invoicing_enabled": 0,
                    "approval_state": "Active",
                    "status": "Active",
                },
            )
            std_2a_item = copy.deepcopy(env.tables["IPC Calculation"]["IPC-SA-002"]["items"][0])
            std_2a_item["boq_item"] = "IT-STD-2A"
            std_2a_item["boq_structure"] = "STR-STD-2A"
            std_2a = {
                "doctype": "IPC Calculation",
                "name": "IPC-2A-STD",
                "ipc_number": "IPC-2A-STD",
                "sequence_no": 1,
                "is_opening_baseline": 0,
                "boq_header": "BOQ-STD-2A",
                "commercial_profile": "PROF-STD-2A",
                "company": "NM Contracting",
                "customer": "NUCA Client",
                "project": "PROJ-NM",
                "currency": "EGP",
                "ipc_period_start": "2026-02-01",
                "ipc_period_end": "2026-02-28",
                "cutoff_date": "2026-02-28",
                "rounding_precision_snapshot": 2,
                "rounding_mode_snapshot": "ROUND_HALF_UP",
                "prices_include_vat_snapshot": 0,
                "vat_rate_pct_snapshot": Decimal("5"),
                "vat_regime_snapshot": "Historical 5% Schedule Tax",
                "vat_withholding_regime_snapshot": "Full Employer Withholding (100%)",
                "status": "Commercial Approved",
                "invoicing_status": "Pending Invoice",
                "prior_cumulative_net_certified_work": Decimal("0.00"),
                "cumulative_net_certified_work": Decimal("45625.00"),
                "period_net_certified_work": Decimal("45625.00"),
                "system_calculated_net_payable": Decimal("36500.00"),
                "owner_certified_net_payable": Decimal("36500.00"),
                "approved_net_payable": Decimal("36500.00"),
                "closing_balances_snapshotted": 0,
                "closing_advance_balance_snapshot": Decimal("0.00"),
                "closing_initial_retention_balance_snapshot": Decimal("0.00"),
                "closing_final_retention_balance_snapshot": Decimal("0.00"),
                "prepared_by": "qs@test.local",
                "submitted_by": "qs@test.local",
                "consultant_recorded_by": "qs@test.local",
                "commercial_approver": "comm_only@test.local",
                "commercial_approval_time": "2026-03-01 08:30:00",
                "evidence_manifest_hash": hashlib.sha256(b"ev-std-2a").hexdigest(),
                "owner_ipc_document_hash": hashlib.sha256(b"own-std-2a").hexdigest(),
                "source_response_hash": hashlib.sha256(b"src-std-2a").hexdigest(),
                "items": [std_2a_item],
                "financial_summary": copy.deepcopy(cert_2a["financial_summary"]),
                "invoice_link_audit": [],
            }
            v1_std_hash = _literal_v1_ipc_hash(std_2a)
            self.assertNotEqual(
                v1_std_hash,
                svc._compute_approved_snapshot_hash(rt.frappe.get_doc(std_2a), include_closing_balances=True),
            )
            std_2a["approved_snapshot_sha256"] = v1_std_hash
            env.insert_raw("IPC Calculation", std_2a)

            payload_std = rt.ipc_api.get_ipc_invoice_summary_payload("IPC Calculation", "IPC-2A-STD")
            self.assertEqual(payload_std["summary_row"]["approved_snapshot_sha256"], v1_std_hash)
            si_leg_std = _make_summary_si(
                rt,
                cert_type="IPC Calculation",
                cert_name="IPC-2A-STD",
                grand_total=Decimal("47906.25"),
                vat_added=Decimal("2281.25"),
            ).insert()
            si_leg_std.submit()
            leg_std_doc = rt.frappe.get_doc("IPC Calculation", "IPC-2A-STD")
            self.assertEqual(leg_std_doc.invoicing_status, "Invoiced")
            self.assertEqual(leg_std_doc.linked_sales_invoice, si_leg_std.name)

            rt.frappe.session.user = "comm_only@test.local"
            self.assertEqual(svc.approve_ipc_commercial("IPC-2A-STD").approved_snapshot_sha256, v1_std_hash)

            rt.frappe.session.user = "finance@test.local"
            std_tamper = copy.deepcopy(std_2a)
            std_tamper.update(
                {
                    "name": "IPC-2A-STD-TAMPER",
                    "ipc_number": "IPC-2A-STD-TAMPER",
                    "approved_snapshot_sha256": _literal_v1_ipc_hash(
                        {**std_2a, "name": "IPC-2A-STD-TAMPER", "ipc_number": "IPC-2A-STD-TAMPER"}
                    ),
                }
            )
            env.insert_raw("IPC Calculation", std_tamper)
            for field_name, bad_val in (
                ("closing_balances_snapshotted", 1),
                ("closing_advance_balance_snapshot", Decimal("10.00")),
                ("approved_net_payable", Decimal("99999.00")),
            ):
                orig_val = env.tables["IPC Calculation"]["IPC-2A-STD-TAMPER"][field_name]
                env.tables["IPC Calculation"]["IPC-2A-STD-TAMPER"][field_name] = bad_val
                with self.assertRaises(rt.frappe.ValidationError):
                    _make_summary_si(
                        rt,
                        cert_type="IPC Calculation",
                        cert_name="IPC-2A-STD-TAMPER",
                        grand_total=Decimal("47906.25"),
                        vat_added=Decimal("2281.25"),
                    ).insert()
                env.tables["IPC Calculation"]["IPC-2A-STD-TAMPER"][field_name] = orig_val

            # Part C: Newly approved Slice 2B certificate rejects downgrade or balance snapshot tampering
            for field_name, bad_val in (
                ("closing_balances_snapshotted", 0),
                ("closing_advance_balance_snapshot", Decimal("999.00")),
            ):
                orig_val = env.tables["IPC Contract Certificate"]["IPCC-002"][field_name]
                env.tables["IPC Contract Certificate"]["IPCC-002"][field_name] = bad_val
                with self.assertRaises(rt.frappe.ValidationError):
                    _make_summary_si(
                        rt,
                        cert_type="IPC Contract Certificate",
                        cert_name="IPCC-002",
                        grand_total=seeded["gross_due"],
                        vat_added=seeded["vat_added"],
                    ).insert()
                env.tables["IPC Contract Certificate"]["IPCC-002"][field_name] = orig_val

    def test_finding3_fail_closed_unique_index_installer(self):
        """Finding 3: setup_ipc_sales_invoice_integration fails loudly on missing/failed unique index."""
        saved_modules = {
            k: sys.modules.get(k)
            for k in (
                "frappe",
                "frappe.custom",
                "frappe.custom.doctype",
                "frappe.custom.doctype.custom_field",
                "frappe.custom.doctype.custom_field.custom_field",
                "construction.install",
            )
        }
        try:
            state = {
                "has_column": True,
                "indexes": [],
                "raise_on_add": None,
                "add_calls": 0,
                "add_creates": False,
            }

            frappe_stub = types.ModuleType("frappe")
            custom_pkg = types.ModuleType("frappe.custom")
            doctype_pkg = types.ModuleType("frappe.custom.doctype")
            cf_pkg = types.ModuleType("frappe.custom.doctype.custom_field")
            cf_mod = types.ModuleType("frappe.custom.doctype.custom_field.custom_field")
            cf_mod.create_custom_field = lambda dt, df, ignore_validate=True: None

            def _sql(query, values=None, as_dict=False):
                if "HAVING COUNT(*) > 1" in query:
                    return []
                if "information_schema.statistics" in query:
                    rows = [dict(row) for row in state["indexes"]]
                    return rows if as_dict else []
                return []

            def _add_unique(dt, fields, constraint_name=None):
                state["add_calls"] += 1
                if state["raise_on_add"] is not None:
                    raise state["raise_on_add"]
                if state["add_creates"]:
                    state["indexes"].append(
                        {
                            "index_name": constraint_name or fields[0],
                            "non_unique": 0,
                            "seq_in_index": 1,
                            "column_name": fields[0],
                            "sub_part": None,
                            "index_type": "BTREE",
                        }
                    )

            frappe_stub.db = types.SimpleNamespace(
                exists=lambda dt, flt=None: dt in ("DocType", "Custom Field", "Sales Invoice"),
                get_value=lambda dt, flt, fn="name": None,
                table_exists=lambda dt: True,
                has_column=lambda dt, col: state["has_column"],
                sql=_sql,
                add_unique=_add_unique,
            )
            frappe_stub.get_meta = lambda dt, cached=True: types.SimpleNamespace(
                has_field=lambda fn: True, get=lambda key, default=None: []
            )
            frappe_stub.clear_cache = lambda doctype=None: None

            sys.modules.update(
                {
                    "frappe": frappe_stub,
                    "frappe.custom": custom_pkg,
                    "frappe.custom.doctype": doctype_pkg,
                    "frappe.custom.doctype.custom_field": cf_pkg,
                    "frappe.custom.doctype.custom_field.custom_field": cf_mod,
                }
            )
            install_mod = _load_pure_module("construction.install", "construction/install.py")

            # 1. Duplicate entry / SQL failure propagates loudly (never swallowed)
            state.update(
                {
                    "has_column": True,
                    "indexes": [],
                    "raise_on_add": RuntimeError("Duplicate entry"),
                    "add_creates": False,
                }
            )
            with self.assertRaises(RuntimeError):
                install_mod.setup_ipc_sales_invoice_integration()

            # 2. Missing column fails loudly
            state.update({"has_column": False, "indexes": [], "raise_on_add": None})
            with self.assertRaises(RuntimeError):
                install_mod.setup_ipc_sales_invoice_integration()

            # 3. Unverified post-condition (e.g. non-unique or missing index) fails loudly
            state.update({"has_column": True, "indexes": [], "raise_on_add": None})
            with self.assertRaises(RuntimeError):
                install_mod.setup_ipc_sales_invoice_integration()

            # 4. Success + idempotent skip when already present
            state.update(
                {
                    "has_column": True,
                    "indexes": [],
                    "raise_on_add": None,
                    "add_calls": 0,
                    "add_creates": True,
                }
            )
            frappe_stub.db.add_unique = _add_unique
            install_mod.setup_ipc_sales_invoice_integration()
            self.assertEqual(state["add_calls"], 1)
            install_mod.setup_ipc_sales_invoice_integration()
            self.assertEqual(state["add_calls"], 1)
        finally:
            for k, old in saved_modules.items():
                if old is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = old


if __name__ == "__main__":
    unittest.main()
