"""Offline end-to-end workflow tests for Slice 2A Core IPC Engine & Services.

Executes the REAL ``ipc_handoff.py``, ``ipc_service.py``, ``ipc_engine.py``,
``boq_valuation.py``, ``IPCCalculation``, and ``IPCContractCertificate`` logic
against an isolated in-memory Frappe/SQL store (with zero mocking of IPC
calculation, handoff, aggregation, or reconciliation internals):

1. Full multi-header ``IPC Contract Certificate`` workflow (``BOQ-SA`` + ``BOQ-TA``):
   - ``IPC-000`` opening baseline creation, Finance verification, Commercial lock.
   - ``IPC-001`` (``deduction_mode="none"``) -> **EGP 68,400.00** cash due,
     remaining advance **EGP 7,175.00**.
   - ``IPC-002`` (``deduction_mode="weighted"``, committee cap 25 on Foundation) ->
     **EGP 36,500.00** cash due across SA+TA, remaining advance **EGP 331.25**,
     exact Foundation variance decomposition (``-11,775.00``) and chain integrity
     (``IPC-001.K == IPC-002.I``), plus membership freeze & SoD & bound-IPC guards.
2. Mixed-rate **EGP -18,000.00** diagnostic from frozen ``Progress Measurement Line``
   evidence through real ``get_ipc_handoff_snapshot``, ``prepare_ipc_calculation``,
   ``submit_ipc_for_certification``, ``record_consultant_certification``, and
   ``approve_ipc_commercial`` (plus combined cap + rate-mix ``-4,284,000`` /
   ``-9,000`` / ``-4,293,000`` during consultant reconciliation).
"""

from __future__ import annotations

import contextlib
import copy
import datetime as dt_mod
import hashlib
import importlib.util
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
    "construction",
    "construction.services",
    "construction.services.execution_tree_rules",
    "construction.services.boq_valuation",
    "construction.services.boq_operational",
    "construction.services.ipc_engine",
    "construction.services.ipc_handoff",
    "construction.services.progress_measurement",
    "construction.services.boq_transactions",
    "construction.services.feature_flags",
    "construction.services.quantity_revisions",
    "construction.services.ipc_service",
    "construction.services.location_measurement_rules",
    "construction.services.location_ipc_evidence",
    "construction.construction",
    "construction.construction.doctype",
    "construction.construction.doctype.ipc_calculation",
    "construction.construction.doctype.ipc_calculation.ipc_calculation",
    "construction.construction.doctype.ipc_contract_certificate",
    "construction.construction.doctype.ipc_contract_certificate.ipc_contract_certificate",
    "construction.construction.doctype.contract_commercial_profile",
    "construction.construction.doctype.contract_commercial_profile.contract_commercial_profile",
    "construction.construction.doctype.progress_measurement",
    "construction.construction.doctype.progress_measurement.progress_measurement",
)


class _DictObj(dict):
    """Frappe-like ``_dict`` returning None on unset attributes while keeping dict ops."""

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


def _to_plain_dict(obj) -> dict:
    if isinstance(obj, dict):
        return {
            k: (_to_plain_dict(v) if isinstance(v, dict) or callable(getattr(v, "as_dict", None)) else v)
            for k, v in obj.items()
        }
    return obj.as_dict()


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


class _InMemoryFrappeEnv:
    """Minimal faithful in-memory Frappe runtime & SQL store for offline IPC workflow runs."""

    def __init__(self):
        self.user = "Administrator"
        self.tables: dict[str, dict[str, _DictObj]] = {
            "User": {},
            "Has Role": {},
            "Project": {},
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
            "File": {},
        }
        self._seq: dict[str, int] = {}
        self.flags: dict[str, int] = {"enable_ipc_certification": 1}
        self._clock = dt_mod.datetime(2026, 2, 1, 10, 0, 0)
        self.controllers: dict[str, type] = {}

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

    def add_user(self, email: str, roles: list[str], *, enabled: int = 1):
        self.tables["User"][email] = _DictObj({"name": email, "enabled": enabled})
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
            else:
                raise AssertionError(f"Unsupported filter operator: {op}")
        elif val != v:
            return False
    return True


def _build_mem_document_class(env: _InMemoryFrappeEnv, frappe_mod):
    class MemDocument:
        """Frappe BaseDocument-like model object (non-dict so ``doc.items`` never collides)."""

        meta = types.SimpleNamespace(
            get_field=lambda fn: types.SimpleNamespace(
                fieldtype="Float" if fn in ("percent_retention", "reference_rate") else "Data"
            ),
            get_label=lambda fn: fn,
            track_changes=1,
        )

        def __init__(self, payload: dict):
            plain = dict(payload) if isinstance(payload, dict) else payload.as_dict()
            wrapped = {k: _wrap_value(v) for k, v in plain.items()}
            object.__setattr__(self, "_data", wrapped)
            object.__setattr__(self, "_is_new_flag", not bool(wrapped.get("name")))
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

        def __repr__(self):
            return f"MemDocument({self.__dict__.get('_data', {})!r})"

        def get(self, key, default=None):
            return self._data.get(key, default)

        def set(self, key, value):
            self._data[key] = _wrap_value(value)

        def setdefault(self, key, default=None):
            return self._data.setdefault(key, _wrap_value(default))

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
            ctrl = env.controllers.get(self._data.get("doctype"))
            if ctrl is not None and type(self) is MemDocument:
                ctrl.validate(self)

        def insert(self, ignore_permissions: bool = False):
            dt = self._data["doctype"]
            if not self._data.get("name"):
                self._data["name"] = env.next_name(dt, self._data)
            ts = env.now_datetime_val().strftime("%Y-%m-%d %H:%M:%S.%f")
            self._data.setdefault("creation", ts)
            self._data["modified"] = ts
            object.__setattr__(self, "_is_new_flag", True)
            object.__setattr__(self, "_doc_before_save", None)
            self.validate()
            object.__setattr__(self, "_is_new_flag", False)
            stored = _wrap_value(self.as_dict())
            stored["doctype"] = dt
            self._persist_db_coercion(dt, stored)
            env.tables.setdefault(dt, {})[self._data["name"]] = copy.deepcopy(stored)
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
            self._persist_db_coercion(dt, stored)
            env.tables[dt][self._data["name"]] = copy.deepcopy(stored)
            self.reload()
            return self

        @staticmethod
        def _persist_db_coercion(dt: str, stored: dict) -> None:
            if dt == "Progress Measurement":
                for line in stored.get("lines") or ():
                    if not line.get("name"):
                        line["name"] = env.next_name("Progress Measurement Line", line)
                    # Frappe Currency columns are MariaDB NOT NULL DEFAULT 0.000000000
                    raw_rate = line.get("reference_rate")
                    if raw_rate is None or raw_rate == "":
                        line["reference_rate"] = Decimal("0.000000000")
                    else:
                        line["reference_rate"] = Decimal(str(raw_rate)).quantize(Decimal("0.000000000"))
                    line.setdefault("reference_rate_is_explicit", 0)
                    # Frappe Percent columns are MariaDB NOT NULL DEFAULT 0.000000000 too.
                    raw_ret = line.get("percent_retention")
                    if raw_ret is None or raw_ret == "":
                        line["percent_retention"] = Decimal("0.000000000")
                    else:
                        line["percent_retention"] = Decimal(str(raw_ret)).quantize(Decimal("0.000000000"))
                    line.setdefault("retention_is_explicit", 0)
            elif dt == "IPC Calculation":
                for row in stored.get("items") or ():
                    raw_cap = row.get("committee_cap_qty")
                    if raw_cap is None or raw_cap == "":
                        row["committee_cap_qty"] = Decimal("0.000000000")
                    else:
                        row["committee_cap_qty"] = Decimal(str(raw_cap)).quantize(Decimal("0.000000000"))
                    row.setdefault("committee_cap_applied", 0)

        def delete(self):
            ctrl = env.controllers.get(self._data.get("doctype"))
            if ctrl is not None and hasattr(ctrl, "on_trash"):
                ctrl.on_trash(self)
            env.tables.get(self._data["doctype"], {}).pop(self._data["name"], None)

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


def _make_frappe_runtime(env: _InMemoryFrappeEnv):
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
    frappe_mod.session = types.SimpleNamespace(user="Administrator")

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

    def _wrap_ctrl_doc(doctype: str, data: dict):
        ctrl = env.controllers.get(doctype)
        if ctrl is not None:
            # Create instance whose class is ctrl (subclass of MemDocument)
            obj = ctrl(copy.deepcopy(data))
            obj._is_new_flag = not bool(data.get("name"))
            if not obj._is_new_flag:
                stored = env.tables.get(doctype, {}).get(data.get("name"))
                obj._doc_before_save = copy.deepcopy(stored) if stored is not None else None
            return obj
        return MemDocument(copy.deepcopy(data))

    def get_doc(arg1, name=None, *, for_update=False, **kwargs):
        if isinstance(arg1, dict):
            dt = arg1.get("doctype")
            return _wrap_ctrl_doc(dt, arg1)
        dt = arg1
        row = env.tables.get(dt, {}).get(name)
        if row is None:
            raise DoesNotExistError(f"{dt} {name} does not exist")
        return _wrap_ctrl_doc(dt, row)

    def get_all(doctype, filters=None, pluck=None, fields=None, **kwargs):
        rows = [copy.deepcopy(r) for r in env.tables.get(doctype, {}).values() if _match_filters(r, filters)]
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
            return sorted(
                [copy.deepcopy(it) for it in env.tables["BOQ Item"].values() if it.get("boq_header") == hdr],
                key=lambda x: x["name"],
            )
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
                                "retention_is_explicit": line.get("retention_is_explicit", 0),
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
                    _cint(r.get("idx")),
                )
            )
            return rows
        raise AssertionError(f"Unexpected SQL in offline test: {q}")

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
        has_column=lambda dt, col: (
            (
                dt == "Progress Measurement Line"
                and col
                in (
                    "percent_retention",
                    "retention_is_explicit",
                    "retention_note_ref",
                    "reference_rate",
                    "reference_rate_is_explicit",
                )
            )
            or (dt == "Contract Commercial Profile" and col == "contract_reference")
        ),
    )
    return frappe_mod, frappe_utils, frappe_model, frappe_model_doc


@contextlib.contextmanager
def _workflow_runtime():
    """Load real Slice 2A modules in complete isolation and clean sys.modules on exit."""
    env = _InMemoryFrappeEnv()
    frappe_mod, frappe_utils, frappe_model, frappe_model_doc = _make_frappe_runtime(env)

    construction_pkg = types.ModuleType("construction")
    construction_pkg.__path__ = []
    services_pkg = types.ModuleType("construction.services")
    services_pkg.__path__ = []
    doctypes_root_pkg = types.ModuleType("construction.construction")
    doctypes_root_pkg.__path__ = []
    doctypes_pkg = types.ModuleType("construction.construction.doctype")
    doctypes_pkg.__path__ = []
    ipc_calc_pkg = types.ModuleType("construction.construction.doctype.ipc_calculation")
    ipc_calc_pkg.__path__ = []
    ipc_cert_pkg = types.ModuleType("construction.construction.doctype.ipc_contract_certificate")
    ipc_cert_pkg.__path__ = []
    ccp_pkg = types.ModuleType("construction.construction.doctype.contract_commercial_profile")
    ccp_pkg.__path__ = []
    pm_doc_pkg = types.ModuleType("construction.construction.doctype.progress_measurement")
    pm_doc_pkg.__path__ = []

    boq_op_stub = types.ModuleType("construction.services.boq_operational")
    boq_op_stub.TOLERANCE = 0.000001
    boq_op_stub.get_effective_planning_qty = lambda item_name: float(
        Decimal(str(env.tables["BOQ Item"][item_name].get("quantity") or 0))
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
    pm_stub._get_allowed_execution_nodes_for_user = lambda user: None
    pm_stub._resolve_target_location_at_cutoff = (
        lambda target_dt, target_name, current_node, evidence_node, mapping_idx, hist_nodes, hist_paths: (
            current_node or evidence_node,
            "",
            "",
            "",
        )
    )
    pm_stub._get_visible_accepted_item_total_qty = lambda user, item, pm_perm_cache=None: (0.0, False)
    pm_stub._get_visible_accepted_target_qty = lambda user, item, stage, pm_perm_cache=None: (0.0, False)
    pm_stub.compute_line_delta = lambda mode, entered, prev, stage_plan, has_stage, idx: float(
        Decimal(str(entered or 0))
        if mode != "Cumulative"
        else Decimal(str(entered or 0)) - Decimal(str(prev or 0))
    )
    pm_stub.enforce_site_measurement_authority = lambda hdr, project=None: db_get_value_hdr(hdr)
    pm_stub.get_accepted_reversals_for_line = lambda line_name: 0.0
    pm_stub.is_pm_transition_guard = lambda name: env.flags.get("pm_guard") == name
    pm_stub.item_has_active_stages = lambda item_name: any(
        st.get("boq_item") == item_name for st in env.tables["BOQ Item Stage"].values()
    )
    pm_stub.resolve_reference_line = lambda doc, line, idx: None
    pm_stub.validate_supporting_evidence = lambda doc: None
    pm_stub._has_pm_location_column = lambda: False
    pm_stub._get_visible_accepted_target_decimal = (
        lambda user, item, stage=None, project_location=None, pm_perm_cache=None: (Decimal("0"), False)
    )
    pm_stub._assert_line_baseline_current = lambda line, idx, ctx, live_prev_dec, **kwargs: None

    def _resolve_line_context(doc, line, idx, *, user, allowed_nodes, locking=False):
        item = env.tables.get("BOQ Item", {}).get(line.boq_item)
        if not item:
            frappe_mod.throw(f"BOQ Item {line.boq_item} missing", frappe_mod.DoesNotExistError)
        stage_id = (line.boq_item_stage or "").strip() or None
        stage_row = env.tables.get("BOQ Item Stage", {}).get(stage_id) if stage_id else None
        stage_planned = float(stage_row.get("planned_qty") or 0) if stage_row else 0.0
        basis = Decimal(str(stage_planned)) if line.entry_mode == "Percent of Stage Planned" else Decimal("0")
        return {
            "item": dict(item),
            "stage_id": stage_id,
            "stage_row": dict(stage_row) if stage_row else None,
            "stage_planned": stage_planned,
            "exec_node": (stage_row or item).get("execution_node") or item.get("planned_execution_node"),
            "policy": None,
            "policy_mode": None,
            "project_location": None,
            "unit": None,
            "unit_code": "",
            "basis": basis,
        }

    def _compute_line_values(
        entry_mode,
        entered_value,
        previous_accepted_qty,
        stage_planned_qty,
        has_stage,
        idx,
        **kwargs,
    ):
        prev = Decimal(str(previous_accepted_qty or 0))
        entered = Decimal(str(entered_value or 0))
        if entry_mode == "Incremental":
            delta = entered
        elif entry_mode == "Cumulative":
            delta = entered - prev
        else:
            delta = (entered / Decimal("100")) * Decimal(str(stage_planned_qty or 0)) - prev
        resulting = prev + delta
        return {
            "raw": None,
            "raw_decimal": None,
            "previous_accepted_qty": prev,
            "target_cumulative": resulting,
            "delta": delta,
            "resulting_cumulative_qty": resulting,
            "is_explicit_zero": entered == 0,
            "contributes_financially": True,
            "legacy_path": True,
        }

    pm_stub._resolve_line_context = _resolve_line_context
    pm_stub.compute_line_values = _compute_line_values

    def db_get_value_hdr(hdr):
        row = env.tables["BOQ Header"][hdr]
        return _DictObj({"name": row["name"], "project": row["project"]})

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
                frappe_mod.throw(f"{label or 'PDF'} (private PDF) is required.", frappe_mod.ValidationError)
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
    qr_stub.compute_file_sha256 = lambda file_doc: hashlib.sha256(
        file_doc.get("raw_bytes") or b""
    ).hexdigest()

    lm_rules_mod = _load_pure_module(
        "construction.services.location_measurement_rules",
        "construction/services/location_measurement_rules.py",
    )
    sys.modules.update(
        {
            "frappe": frappe_mod,
            "frappe.utils": frappe_utils,
            "frappe.model": frappe_model,
            "frappe.model.document": frappe_model_doc,
            "construction": construction_pkg,
            "construction.services": services_pkg,
            "construction.services.boq_operational": boq_op_stub,
            "construction.services.progress_measurement": pm_stub,
            "construction.services.location_measurement_rules": lm_rules_mod,
            "construction.services.boq_transactions": tx_stub,
            "construction.services.feature_flags": ff_stub,
            "construction.services.quantity_revisions": qr_stub,
            "construction.construction": doctypes_root_pkg,
            "construction.construction.doctype": doctypes_pkg,
            "construction.construction.doctype.ipc_calculation": ipc_calc_pkg,
            "construction.construction.doctype.ipc_contract_certificate": ipc_cert_pkg,
            "construction.construction.doctype.contract_commercial_profile": ccp_pkg,
            "construction.construction.doctype.progress_measurement": pm_doc_pkg,
        }
    )

    try:
        rules_mod = _load_pure_module(
            "construction.services.execution_tree_rules", "construction/services/execution_tree_rules.py"
        )
        sys.modules["construction.services.execution_tree_rules"] = rules_mod

        val_mod = _load_pure_module(
            "construction.services.boq_valuation", "construction/services/boq_valuation.py"
        )
        sys.modules["construction.services.boq_valuation"] = val_mod

        eng_mod = _load_pure_module("construction.services.ipc_engine", "construction/services/ipc_engine.py")
        sys.modules["construction.services.ipc_engine"] = eng_mod

        hoff_mod = _load_pure_module(
            "construction.services.ipc_handoff", "construction/services/ipc_handoff.py"
        )
        sys.modules["construction.services.ipc_handoff"] = hoff_mod

        svc_mod = _load_pure_module(
            "construction.services.ipc_service", "construction/services/ipc_service.py"
        )
        sys.modules["construction.services.ipc_service"] = svc_mod

        calc_ctrl_mod = _load_pure_module(
            "construction.construction.doctype.ipc_calculation.ipc_calculation",
            "construction/construction/doctype/ipc_calculation/ipc_calculation.py",
        )
        sys.modules["construction.construction.doctype.ipc_calculation.ipc_calculation"] = calc_ctrl_mod
        env.controllers["IPC Calculation"] = calc_ctrl_mod.IPCCalculation

        cert_ctrl_mod = _load_pure_module(
            "construction.construction.doctype.ipc_contract_certificate.ipc_contract_certificate",
            "construction/construction/doctype/ipc_contract_certificate/ipc_contract_certificate.py",
        )
        sys.modules["construction.construction.doctype.ipc_contract_certificate.ipc_contract_certificate"] = (
            cert_ctrl_mod
        )
        env.controllers["IPC Contract Certificate"] = cert_ctrl_mod.IPCContractCertificate

        ccp_ctrl_mod = _load_pure_module(
            "construction.construction.doctype.contract_commercial_profile.contract_commercial_profile",
            "construction/construction/doctype/contract_commercial_profile/contract_commercial_profile.py",
        )
        sys.modules[
            "construction.construction.doctype.contract_commercial_profile.contract_commercial_profile"
        ] = ccp_ctrl_mod
        env.controllers["Contract Commercial Profile"] = ccp_ctrl_mod.ContractCommercialProfile

        pm_ctrl_mod = _load_pure_module(
            "construction.construction.doctype.progress_measurement.progress_measurement",
            "construction/construction/doctype/progress_measurement/progress_measurement.py",
        )
        sys.modules["construction.construction.doctype.progress_measurement.progress_measurement"] = (
            pm_ctrl_mod
        )
        env.controllers["Progress Measurement"] = pm_ctrl_mod.ProgressMeasurement

        yield types.SimpleNamespace(
            env=env,
            frappe=frappe_mod,
            ipc_engine=eng_mod,
            ipc_handoff=hoff_mod,
            ipc_service=svc_mod,
        )
    finally:
        for mod_name in _STUB_MODULE_NAMES:
            sys.modules.pop(mod_name, None)


def _verify_regular_finance(rt, doctype: str, name: str):
    previous = rt.frappe.session.user
    rt.frappe.session.user = "fin@test"
    try:
        return rt.ipc_service.verify_ipc_finance(doctype, name)
    finally:
        rt.frappe.session.user = previous


class TestIPCWorkflowOffline(unittest.TestCase):
    def _seed_contract_actors(self, env: _InMemoryFrappeEnv):
        env.add_user("qs@test", ["QS Engineer", "Project Manager"])
        env.add_user("fin@test", ["Accountant", "Accounts Manager"])
        env.add_user("comm@test", ["Contracts Manager", "Construction Owner"])
        env.add_user("Administrator", ["System Manager"])  # No commercial approver role -> SoD blocked!

    def _attach_pdf(self, env: _InMemoryFrappeEnv, doctype: str, name: str, tag: str) -> str:
        content = f"%PDF-1.4\n%{tag}\n%%EOF\n".encode()
        fdoc = env.insert_raw(
            "File",
            {
                "file_name": f"{tag}.pdf",
                "file_url": f"/private/files/{tag}.pdf",
                "attached_to_doctype": doctype,
                "attached_to_name": name,
                "is_private": 1,
                "raw_bytes": content,
            },
        )
        return fdoc["name"]

    def test_contract_certificate_sa_plus_ta_walkthrough_reproduces_68400_and_36500(self):
        """Gap 1 HoE Sign-Off: SA+TA normal workflow reproduces 68,400 -> 36,500 and advance 331.25."""
        with _workflow_runtime() as rt:
            env, frappe, svc = rt.env, rt.frappe, rt.ipc_service
            self._seed_contract_actors(env)

            env.insert_raw("Project", {"name": "PROJ-WT", "company": "COMP-1"})
            env.insert_raw("BOQ Header", {"name": "BOQ-SA", "project": "PROJ-WT", "status": "Locked"})
            env.insert_raw("BOQ Header", {"name": "BOQ-TA", "project": "PROJ-WT", "status": "Locked"})

            # Single shared Advance Recovery & Retention policies applied once per Contract Certificate period
            env.insert_raw(
                "Advance Recovery Policy",
                {
                    "name": "ADV-WT",
                    "boq_header": "BOQ-SA",
                    "project": "PROJ-WT",
                    "recovery_percentage": "15",
                    "original_advance_amount": "20000",
                    "opening_recovered_amount": "0",
                    "remaining_advance_balance": "20000",
                },
            )
            env.insert_raw(
                "Retention Policy",
                {
                    "name": "RET-INIT-WT",
                    "boq_header": "BOQ-SA",
                    "project": "PROJ-WT",
                    "retention_type": "Initial Retention",
                    "percentage": "5",
                    "cumulative_balance": "0",
                },
            )
            env.insert_raw(
                "Retention Policy",
                {
                    "name": "RET-FINAL-WT",
                    "boq_header": "BOQ-SA",
                    "project": "PROJ-WT",
                    "retention_type": "Final Retention",
                    "percentage": "5",
                    "cumulative_balance": "0",
                },
            )

            for hdr in ("BOQ-SA", "BOQ-TA"):
                tol_name = f"TOL-{hdr}"
                prof_name = f"PROF-{hdr}"
                env.insert_raw(
                    "Contract Quantity Tolerance Policy",
                    {
                        "name": tol_name,
                        "boq_header": hdr,
                        "project": "PROJ-WT",
                        "tolerance_reference_qty": "Original Tender Qty",
                        "increase_tolerance_pct": "25",
                        "decrease_tolerance_pct": "25",
                        "vo_attention_threshold": "25",
                        "rate_treatment_within_tolerance": "Contract Rate Unchanged",
                        "rate_treatment_beyond_tolerance": "Require Approved Revised Rate / VO",
                    },
                )
                env.insert_raw(
                    "Contract Commercial Profile",
                    {
                        "name": prof_name,
                        "boq_header": hdr,
                        "project": "PROJ-WT",
                        "contract_reference": "CTR-WT",
                        "company": "COMP-1",
                        "customer": "CUST-OWNER",
                        "currency": "EGP",
                        "deduction_mode": "none",
                        "prices_include_vat": 0,
                        "vat_rate_pct": "5",
                        "vat_withholding_applies": 1,
                        "rounding_precision": 2,
                        "rounding_mode": "ROUND_HALF_UP",
                        "approval_state": "Active",
                        "quantity_tolerance_policy": tol_name,
                        "advance_recovery_policy_reference": "ADV-WT" if hdr == "BOQ-SA" else None,
                        "initial_retention_policy_reference": "RET-INIT-WT" if hdr == "BOQ-SA" else None,
                        "final_retention_policy_reference": "RET-FINAL-WT" if hdr == "BOQ-SA" else None,
                    },
                )

            # Seed SA items (Slab, Excav, Switch) & TA items (Foundation, Pipe)
            items_seed = [
                ("BOQ-SA", "ITEM-SA-SLAB", "Slab", "m2", "300", "1000"),
                ("BOQ-SA", "ITEM-SA-EXCAV", "Excav", "m3", "200", "50"),
                ("BOQ-SA", "ITEM-SA-SWITCH", "Switch", "Nos", "20", "200"),
                ("BOQ-TA", "ITEM-TA-FOUND", "Foundation", "Nos", "50", "800"),
                ("BOQ-TA", "ITEM-TA-PIPE", "Pipe", "m", "50", "30"),
            ]
            for hdr, item_id, title, uom, qty, rate in items_seed:
                st_name = f"STR-{item_id}"
                env.insert_raw("BOQ Structure", {"name": st_name, "boq_header": hdr, "title": title})
                env.insert_raw(
                    "BOQ Item",
                    {
                        "name": item_id,
                        "boq_header": hdr,
                        "structure": st_name,
                        "unit": uom,
                        "quantity": qty,
                        "original_qty": qty,
                        "contract_unit_price": rate,
                        "factor": "1",
                    },
                )

            for st_id, hdr, item_id, code, sname, pqty in (
                ("ST-SLAB-GND", "BOQ-SA", "ITEM-SA-SLAB", "S1", "Ground", "100"),
                ("ST-SLAB-1F", "BOQ-SA", "ITEM-SA-SLAB", "S2", "1st Floor", "100"),
                ("ST-SLAB-ROOF", "BOQ-SA", "ITEM-SA-SLAB", "S3", "Roof", "100"),
                ("ST-TA-FOOT", "BOQ-TA", "ITEM-TA-FOUND", "T1", "Footing", "25"),
                ("ST-TA-COL", "BOQ-TA", "ITEM-TA-FOUND", "T2", "Column", "25"),
            ):
                env.insert_raw(
                    "BOQ Item Stage",
                    {
                        "name": st_id,
                        "boq_header": hdr,
                        "boq_item": item_id,
                        "stage_code": code,
                        "stage_name": sname,
                        "planned_qty": pqty,
                    },
                )

            # IPC-000 Opening Contract Certificate
            frappe.session.user = "qs@test"
            cert0 = svc.create_contract_opening_certificate(["BOQ-SA", "BOQ-TA"], "2026-01-01")
            frappe.session.user = "fin@test"
            svc.verify_contract_certificate_finance(cert0.name)
            frappe.session.user = "comm@test"
            svc.lock_contract_opening_certificate(cert0.name)
            cert0.reload()
            self.assertEqual(cert0.status, "Opening Locked")
            self.assertEqual(len(cert0.members), 2)

            # IPC-001 accepted progress measurements (SA + TA)
            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-SA-1",
                    "boq_header": "BOQ-SA",
                    "status": "Accepted",
                    "measurement_date": "2026-01-31",
                    "period_cutoff_date": "2026-01-31",
                    "qs_accepted_on": "2026-01-31 12:00:00",
                    "lines": [
                        {
                            "boq_item": "ITEM-SA-SLAB",
                            "boq_item_stage": "ST-SLAB-GND",
                            "location_ref": "",
                            "period_qty_delta": "60",
                            "percent_retention": "0",
                        },
                        {
                            "boq_item": "ITEM-SA-EXCAV",
                            "location_ref": "V1-V8",
                            "period_qty_delta": "160",
                            "percent_retention": "0",
                        },
                        {
                            "boq_item": "ITEM-SA-SWITCH",
                            "location_ref": "V1-V10",
                            "period_qty_delta": "20",
                            "percent_retention": "0",
                        },
                    ],
                },
            )
            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-TA-1",
                    "boq_header": "BOQ-TA",
                    "status": "Accepted",
                    "measurement_date": "2026-01-31",
                    "period_cutoff_date": "2026-01-31",
                    "qs_accepted_on": "2026-01-31 12:05:00",
                    "lines": [
                        {
                            "boq_item": "ITEM-TA-FOUND",
                            "boq_item_stage": "ST-TA-FOOT",
                            "location_ref": "",
                            "period_qty_delta": "15",
                            "percent_retention": "0",
                        },
                        {
                            "boq_item": "ITEM-TA-PIPE",
                            "location_ref": "V1-V5",
                            "period_qty_delta": "50",
                            "percent_retention": "0",
                        },
                    ],
                },
            )

            # Prepare & Submit Contract Certificate IPC-001 (deduction_mode = none)
            frappe.session.user = "qs@test"
            cert1 = svc.prepare_contract_certificate(
                ["BOQ-SA", "BOQ-TA"],
                "2026-01-02",
                "2026-01-31",
                lead_boq_header="BOQ-SA",
            )
            m_sa_1 = next(m for m in cert1.members if m.boq_header == "BOQ-SA")
            m_ta_1 = next(m for m in cert1.members if m.boq_header == "BOQ-TA")
            self.assertEqual(Decimal(m_sa_1.cumulative_net_certified_work), Decimal("72000.00"))
            self.assertEqual(Decimal(m_ta_1.cumulative_net_certified_work), Decimal("13500.00"))
            self.assertEqual(Decimal(cert1.cumulative_net_certified_work), Decimal("85500.00"))

            # Standalone direct workflow on a contract-bound member must fail
            with self.assertRaises(frappe.ValidationError):
                svc.submit_ipc_for_certification(m_sa_1.ipc_calculation)

            svc.submit_contract_certificate(cert1.name)
            pdf1 = self._attach_pdf(env, "IPC Contract Certificate", cert1.name, "WT-IPC-001")
            _verify_regular_finance(rt, "IPC Contract Certificate", cert1.name)
            svc.record_contract_consultant_certification(
                cert1.name,
                owner_ipc_reference="OWNER-WT-001",
                owner_ipc_document=pdf1,
                consultant_certified_date="2026-01-31",
                summary_overrides=[
                    {"component_type": "VAT Added", "owner_certified_amount": "4275.00"},
                    {"component_type": "VAT Withheld", "owner_certified_amount": "4275.00"},
                    {"component_type": "Advance Recovery", "owner_certified_amount": "12825.00"},
                    {"component_type": "Initial Retention", "owner_certified_amount": "4275.00"},
                ],
            )

            # Administrator without Commercial role blocked; preparer blocked by SoD
            frappe.session.user = "Administrator"
            with self.assertRaises(frappe.PermissionError):
                _verify_regular_finance(rt, "IPC Contract Certificate", cert1.name)
                svc.approve_contract_certificate_commercial(cert1.name)

            frappe.session.user = "comm@test"
            _verify_regular_finance(rt, "IPC Contract Certificate", cert1.name)
            svc.approve_contract_certificate_commercial(cert1.name)
            cert1.reload()
            self.assertEqual(cert1.status, "Commercial Approved")
            self.assertEqual(Decimal(cert1.approved_net_payable), Decimal("68400.00"))
            self.assertEqual(
                Decimal(env.tables["Advance Recovery Policy"]["ADV-WT"]["remaining_advance_balance"]),
                Decimal("7175.00"),
            )
            self.assertEqual(
                Decimal(env.tables["Retention Policy"]["RET-INIT-WT"]["cumulative_balance"]),
                Decimal("4275.00"),
            )

            # Switch SA & TA profiles to weighted for IPC-002
            env.tables["Contract Commercial Profile"]["PROF-BOQ-SA"]["deduction_mode"] = "weighted"
            env.tables["Contract Commercial Profile"]["PROF-BOQ-TA"]["deduction_mode"] = "weighted"

            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-SA-2",
                    "boq_header": "BOQ-SA",
                    "status": "Accepted",
                    "measurement_date": "2026-02-28",
                    "period_cutoff_date": "2026-02-28",
                    "qs_accepted_on": "2026-02-28 12:00:00",
                    "lines": [
                        {
                            "boq_item": "ITEM-SA-SLAB",
                            "boq_item_stage": "ST-SLAB-1F",
                            "location_ref": "",
                            "period_qty_delta": "40",
                            "percent_retention": "10",
                        },
                        {
                            "boq_item": "ITEM-SA-EXCAV",
                            "location_ref": "V9-V10",
                            "period_qty_delta": "40",
                            "percent_retention": "0",
                        },
                    ],
                },
            )
            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-TA-2",
                    "boq_header": "BOQ-TA",
                    "status": "Accepted",
                    "measurement_date": "2026-02-28",
                    "period_cutoff_date": "2026-02-28",
                    "qs_accepted_on": "2026-02-28 12:05:00",
                    "lines": [
                        {
                            "boq_item": "ITEM-TA-FOUND",
                            "boq_item_stage": "ST-TA-FOOT",
                            "location_ref": "",
                            "period_qty_delta": "10",
                            "percent_retention": "0",
                        },
                        {
                            "boq_item": "ITEM-TA-FOUND",
                            "boq_item_stage": "ST-TA-COL",
                            "location_ref": "",
                            "period_qty_delta": "15",
                            "percent_retention": "5",
                        },
                    ],
                },
            )

            # Frozen membership: omitting BOQ-TA from IPC-002 must fail
            frappe.session.user = "qs@test"
            with self.assertRaises(frappe.ValidationError):
                svc.prepare_contract_certificate(["BOQ-SA"], "2026-02-01", "2026-02-28")

            cert2 = svc.prepare_contract_certificate(
                ["BOQ-SA", "BOQ-TA"],
                "2026-02-01",
                "2026-02-28",
                committee_caps_by_header={"BOQ-TA": {"ITEM-TA-FOUND": "25"}},
                lead_boq_header="BOQ-SA",
            )
            sa_ipc2 = frappe.get_doc(
                "IPC Calculation", next(m.ipc_calculation for m in cert2.members if m.boq_header == "BOQ-SA")
            )
            ta_ipc2 = frappe.get_doc(
                "IPC Calculation", next(m.ipc_calculation for m in cert2.members if m.boq_header == "BOQ-TA")
            )

            # AC-9 chain integrity IPC-001.K == IPC-002.I on all 5 items
            prior_k = {
                row.boq_item: Decimal(row.prior_certified_cum_qty)
                for row in list(sa_ipc2.items) + list(ta_ipc2.items)
            }
            self.assertEqual(
                prior_k,
                {
                    "ITEM-SA-SLAB": Decimal("60"),
                    "ITEM-SA-EXCAV": Decimal("160"),
                    "ITEM-SA-SWITCH": Decimal("20"),
                    "ITEM-TA-FOUND": Decimal("15"),
                    "ITEM-TA-PIPE": Decimal("50"),
                },
            )

            slab_row = next(r for r in sa_ipc2.items if r.boq_item == "ITEM-SA-SLAB")
            self.assertEqual(Decimal(slab_row.progress_retention_pct), Decimal("4"))
            self.assertEqual(Decimal(slab_row.net_value_after_deduction), Decimal("96000.00"))
            self.assertEqual(Decimal(slab_row.m_effective), Decimal("4"))

            found_row = next(r for r in ta_ipc2.items if r.boq_item == "ITEM-TA-FOUND")
            self.assertEqual(Decimal(found_row.current_certified_cum_qty), Decimal("25"))
            self.assertEqual(Decimal(found_row.progress_retention_pct), Decimal("1.875"))
            self.assertEqual(Decimal(found_row.gross_certified_value), Decimal("20000.00"))
            self.assertEqual(Decimal(found_row.deduction_value), Decimal("375.00"))
            self.assertEqual(Decimal(found_row.net_value_after_deduction), Decimal("19625.00"))
            self.assertEqual(Decimal(found_row.uncapped_net_b), Decimal("31400.00"))
            self.assertEqual(Decimal(found_row.capped_net_b), Decimal("19625.00"))
            self.assertEqual(Decimal(found_row.cap_artifact), Decimal("-11775.00"))
            self.assertEqual(Decimal(found_row.rate_mix_signal), Decimal("0.00"))
            self.assertEqual(Decimal(found_row.total_variance), Decimal("-11775.00"))

            svc.submit_contract_certificate(cert2.name)
            pdf2 = self._attach_pdf(env, "IPC Contract Certificate", cert2.name, "WT-IPC-002")
            _verify_regular_finance(rt, "IPC Contract Certificate", cert2.name)
            svc.record_contract_consultant_certification(
                cert2.name,
                owner_ipc_reference="OWNER-WT-002",
                owner_ipc_document=pdf2,
                consultant_certified_date="2026-02-28",
                summary_overrides=[
                    {"component_type": "VAT Added", "owner_certified_amount": "2281.25"},
                    {"component_type": "VAT Withheld", "owner_certified_amount": "2281.25"},
                    {"component_type": "Advance Recovery", "owner_certified_amount": "6843.75"},
                    {"component_type": "Initial Retention", "owner_certified_amount": "2281.25"},
                ],
            )
            frappe.session.user = "comm@test"
            _verify_regular_finance(rt, "IPC Contract Certificate", cert2.name)
            svc.approve_contract_certificate_commercial(cert2.name)
            cert2.reload()

            self.assertEqual(cert2.status, "Commercial Approved")
            self.assertEqual(Decimal(cert2.cumulative_gross_before_deductions), Decimal("135500.00"))
            self.assertEqual(Decimal(cert2.cumulative_progress_deductions), Decimal("4375.00"))
            self.assertEqual(Decimal(cert2.cumulative_net_certified_work), Decimal("131125.00"))
            self.assertEqual(Decimal(cert2.period_net_certified_work), Decimal("45625.00"))
            self.assertEqual(Decimal(cert2.approved_net_payable), Decimal("36500.00"))
            self.assertEqual(Decimal(cert2.cumulative_current_net_payable), Decimal("104900.00"))
            self.assertEqual(
                Decimal(env.tables["Advance Recovery Policy"]["ADV-WT"]["remaining_advance_balance"]),
                Decimal("331.25"),
            )
            self.assertEqual(
                Decimal(env.tables["Retention Policy"]["RET-INIT-WT"]["cumulative_balance"]),
                Decimal("6556.25"),
            )

    def test_mixed_rate_minus_18000_diagnostic_in_preparation_and_reconciliation(self):
        """Gap 2 HoE Sign-Off: workflow preserves per-node reference_rate and reproduces -18,000.00."""
        with _workflow_runtime() as rt:
            env, frappe, hoff, svc = rt.env, rt.frappe, rt.ipc_handoff, rt.ipc_service
            self._seed_contract_actors(env)

            env.insert_raw("Project", {"name": "PROJ-MR", "company": "COMP-1"})
            env.insert_raw("BOQ Header", {"name": "BOQ-MR", "project": "PROJ-MR", "status": "Locked"})
            env.insert_raw(
                "Contract Quantity Tolerance Policy",
                {
                    "name": "TOL-MR",
                    "boq_header": "BOQ-MR",
                    "project": "PROJ-MR",
                    "tolerance_reference_qty": "Original Tender Qty",
                    "increase_tolerance_pct": "25",
                    "decrease_tolerance_pct": "25",
                    "vo_attention_threshold": "25",
                    "rate_treatment_within_tolerance": "Contract Rate Unchanged",
                    "rate_treatment_beyond_tolerance": "Require Approved Revised Rate / VO",
                },
            )
            env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-MR",
                    "boq_header": "BOQ-MR",
                    "project": "PROJ-MR",
                    "company": "COMP-1",
                    "customer": "CUST-OWNER",
                    "currency": "EGP",
                    "deduction_mode": "weighted",
                    "prices_include_vat": 0,
                    "vat_rate_pct": "0",
                    "vat_withholding_applies": 0,
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "approval_state": "Active",
                    "quantity_tolerance_policy": "TOL-MR",
                },
            )
            env.insert_raw(
                "BOQ Structure", {"name": "STR-MR", "boq_header": "BOQ-MR", "title": "Villas Concrete"}
            )
            env.insert_raw(
                "BOQ Item",
                {
                    "name": "ITEM-MR-1",
                    "boq_header": "BOQ-MR",
                    "structure": "STR-MR",
                    "unit": "m3",
                    "quantity": "10080",
                    "original_qty": "10080",
                    "contract_unit_price": "1250",
                    "factor": "1",
                },
            )
            # Banded valuation on 7,200 m3: 3,600 @ 1,300 + 3,600 @ 1,200 = 9,000,000.00 (effective rate 1,250)
            env.insert_raw(
                "BOQ Quantity Revision",
                {
                    "name": "REV-MR-1",
                    "boq_header": "BOQ-MR",
                    "boq_item": "ITEM-MR-1",
                    "revision_type": "Rate Band Revision",
                    "revision_date": "2026-01-01",
                    "effective_date": "2026-01-01",
                    "status": "Approved",
                    "pricing_status": "Commercially Approved",
                    "revised_qty": "10080",
                    "contract_unit_price": "1250",
                    "revised_unit_price": "1250",
                    "rate_application_basis": "Whole Quantity (Retroactive)",
                    "rate_bands_json": (
                        '[{"from_qty":"0","to_qty":"3600","qty":"3600","rate":"1300"},'
                        '{"from_qty":"3600","to_qty":"7200","qty":"3600","rate":"1200"}]'
                    ),
                },
            )

            # IPC-000 opening baseline
            frappe.session.user = "qs@test"
            ipc0 = svc.create_opening_baseline_ipc("BOQ-MR", "2026-01-01")
            frappe.session.user = "fin@test"
            svc.verify_opening_baseline_finance(ipc0.name)
            frappe.session.user = "comm@test"
            svc.lock_opening_baseline_ipc(ipc0.name)

            # 72 frozen villas: 36 @ reference_rate=1300 (0% ret), 36 @ reference_rate=1200 (10% ret)
            pm_lines = []
            for i in range(1, 37):
                pm_lines.append(
                    {
                        "name": f"PML-A-{i:02d}",
                        "boq_item": "ITEM-MR-1",
                        "location_ref": f"Villa-A{i:02d}",
                        "period_qty_delta": "100",
                        "percent_retention": "0",
                        "reference_rate": "1300",
                        "reference_rate_is_explicit": 1,
                    }
                )
            for i in range(1, 37):
                pm_lines.append(
                    {
                        "name": f"PML-B-{i:02d}",
                        "boq_item": "ITEM-MR-1",
                        "location_ref": f"Villa-B{i:02d}",
                        "period_qty_delta": "100",
                        "percent_retention": "10",
                        "reference_rate": "1200",
                        "reference_rate_is_explicit": 1,
                    }
                )
            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-MR-1",
                    "boq_header": "BOQ-MR",
                    "status": "Accepted",
                    "measurement_date": "2026-01-31",
                    "period_cutoff_date": "2026-01-31",
                    "qs_accepted_on": "2026-01-31 12:00:00",
                    "lines": pm_lines,
                },
            )

            # Verify handoff emits explicit per-node reference_rate
            frappe.session.user = "qs@test"
            handoff = hoff.get_ipc_handoff_snapshot("BOQ-MR", "2026-01-31")
            by_loc = {n["location_ref"]: n for n in handoff["items"][0]["evidence_nodes"]}
            self.assertEqual(by_loc["Villa-A01"]["reference_rate"], "1300")
            self.assertTrue(by_loc["Villa-A01"]["reference_rate_is_explicit"])
            self.assertEqual(by_loc["Villa-A01"]["reference_rate_source"], "Measurement Line")
            self.assertEqual(by_loc["Villa-B01"]["reference_rate"], "1200")
            self.assertTrue(by_loc["Villa-B01"]["reference_rate_is_explicit"])

            # Step 1: Preparation reproduces EGP -18,000.00
            ipc1 = svc.prepare_ipc_calculation("BOQ-MR", "2026-01-02", "2026-01-31")
            row_prep = ipc1.items[0]
            self.assertEqual(Decimal(row_prep.gross_certified_value), Decimal("9000000.00"))
            self.assertEqual(Decimal(row_prep.progress_retention_pct), Decimal("5"))
            self.assertEqual(Decimal(row_prep.deduction_value), Decimal("450000.00"))
            self.assertEqual(Decimal(row_prep.net_value_after_deduction), Decimal("8550000.00"))
            self.assertEqual(Decimal(row_prep.uncapped_net_b), Decimal("8568000.00"))
            self.assertEqual(Decimal(row_prep.capped_net_b), Decimal("8568000.00"))
            self.assertEqual(Decimal(row_prep.cap_artifact), Decimal("0.00"))
            self.assertEqual(Decimal(row_prep.rate_mix_signal), Decimal("-18000.00"))
            self.assertEqual(Decimal(row_prep.total_variance), Decimal("-18000.00"))
            self.assertEqual(Decimal(row_prep.m_effective), Decimal("4.8"))
            self.assertEqual(Decimal(row_prep.approved_value), Decimal("8550000.00"))

            snap_by_loc = {s.location_ref: s for s in ipc1.measurement_snapshots}
            self.assertEqual(Decimal(snap_by_loc["Villa-A01"].reference_rate), Decimal("1300"))
            self.assertEqual(snap_by_loc["Villa-A01"].reference_rate_is_explicit, 1)
            self.assertEqual(Decimal(snap_by_loc["Villa-B01"].reference_rate), Decimal("1200"))
            self.assertEqual(snap_by_loc["Villa-B01"].reference_rate_is_explicit, 1)

            # Step 2: Consultant reconciliation ALSO preserves per-node rates & reproduces -18,000.00
            svc.submit_ipc_for_certification(ipc1.name)
            pdf1 = self._attach_pdf(env, "IPC Calculation", ipc1.name, "MR-IPC-1")
            _verify_regular_finance(rt, "IPC Calculation", ipc1.name)
            svc.record_consultant_certification(
                ipc1.name,
                owner_ipc_reference="OWNER-MR-001",
                owner_ipc_document=pdf1,
                consultant_certified_date="2026-01-31",
            )
            ipc1.reload()
            row_rec = ipc1.items[0]
            self.assertEqual(Decimal(row_rec.uncapped_net_b), Decimal("8568000.00"))
            self.assertEqual(Decimal(row_rec.capped_net_b), Decimal("8568000.00"))
            self.assertEqual(Decimal(row_rec.cap_artifact), Decimal("0.00"))
            self.assertEqual(Decimal(row_rec.rate_mix_signal), Decimal("-18000.00"))
            self.assertEqual(Decimal(row_rec.total_variance), Decimal("-18000.00"))
            self.assertEqual(Decimal(row_rec.m_effective), Decimal("4.8"))
            self.assertEqual(Decimal(row_rec.approved_value), Decimal("8550000.00"))

            # Step 3: Combined cap + rate-mix during consultant reconciliation (cap 3,600 on flat 1,250 bands)
            # Reconfigure bands on flat 1,250 so cap=3,600 gives L=4,500,000.00 -> P=4,275,000.00 while node rates stay 1300/1200
            svc.return_ipc_to_draft(ipc1.name, reason="Verify committee cap decomposition")
            ipc1.reload()
            env.tables["IPC Calculation"][ipc1.name]["items"][0]["rate_bands_snapshot"] = (
                '[{"from_qty":"0","to_qty":"7200","qty":"7200","rate":"1250"}]'
            )
            svc.submit_ipc_for_certification(ipc1.name)
            _verify_regular_finance(rt, "IPC Calculation", ipc1.name)
            svc.record_consultant_certification(
                ipc1.name,
                owner_ipc_reference="OWNER-MR-001-CAPPED",
                owner_ipc_document=pdf1,
                consultant_certified_date="2026-01-31",
                item_overrides=[
                    {
                        "boq_item": "ITEM-MR-1",
                        "committee_cap_qty": "3600",
                        "override_reason_code": "Committee Cap",
                        "override_reason": "50% committee cap applied to 72-villa concrete lot",
                    }
                ],
            )
            ipc1.reload()
            row_cap = ipc1.items[0]
            self.assertEqual(Decimal(row_cap.gross_certified_value), Decimal("4500000.00"))
            self.assertEqual(Decimal(row_cap.net_value_after_deduction), Decimal("4275000.00"))
            self.assertEqual(Decimal(row_cap.uncapped_net_b), Decimal("8568000.00"))
            self.assertEqual(Decimal(row_cap.capped_net_b), Decimal("4284000.00"))
            self.assertEqual(Decimal(row_cap.cap_artifact), Decimal("-4284000.00"))
            self.assertEqual(Decimal(row_cap.rate_mix_signal), Decimal("-9000.00"))
            self.assertEqual(Decimal(row_cap.total_variance), Decimal("-4293000.00"))
            self.assertEqual(Decimal(row_cap.m_effective), Decimal("4.8"))
            self.assertEqual(Decimal(row_cap.approved_value), Decimal("4275000.00"))

            # Commercial approval never lets Engine B/C override approved_value
            frappe.session.user = "comm@test"
            _verify_regular_finance(rt, "IPC Calculation", ipc1.name)
            svc.approve_ipc_commercial(ipc1.name)
            ipc1.reload()
            self.assertEqual(ipc1.status, "Commercial Approved")
            self.assertEqual(Decimal(ipc1.items[0].approved_value), Decimal("4275000.00"))

    def _seed_contract_bundle(
        self,
        env: _InMemoryFrappeEnv,
        *,
        project: str,
        contract_ref: str | None,
        headers: list[str],
        item_rate: str = "1000",
        advance_amt: str = "10000",
    ):
        suffix = contract_ref or headers[0]
        adv_name = f"ADV-{suffix}"
        init_name = f"RET-I-{suffix}"
        final_name = f"RET-F-{suffix}"
        lead_hdr = headers[0]
        env.insert_raw(
            "Advance Recovery Policy",
            {
                "name": adv_name,
                "boq_header": lead_hdr,
                "project": project,
                "commercial_profile": f"PROF-{lead_hdr}",
                "recovery_percentage": "10",
                "original_advance_amount": advance_amt,
                "opening_recovered_amount": "0",
                "remaining_advance_balance": advance_amt,
            },
        )
        env.insert_raw(
            "Retention Policy",
            {
                "name": init_name,
                "boq_header": lead_hdr,
                "project": project,
                "commercial_profile": f"PROF-{lead_hdr}",
                "retention_type": "Initial Retention",
                "percentage": "5",
                "cumulative_balance": "0",
            },
        )
        env.insert_raw(
            "Retention Policy",
            {
                "name": final_name,
                "boq_header": lead_hdr,
                "project": project,
                "commercial_profile": f"PROF-{lead_hdr}",
                "retention_type": "Final Retention",
                "percentage": "5",
                "cumulative_balance": "0",
            },
        )
        for idx, hdr in enumerate(headers):
            env.insert_raw("BOQ Header", {"name": hdr, "project": project, "status": "Locked"})
            env.insert_raw(
                "Contract Quantity Tolerance Policy",
                {
                    "name": f"TOL-{hdr}",
                    "boq_header": hdr,
                    "project": project,
                    "tolerance_reference_qty": "Original Tender Qty",
                    "increase_tolerance_pct": "25",
                    "decrease_tolerance_pct": "25",
                    "vo_attention_threshold": "25",
                    "rate_treatment_within_tolerance": "Contract Rate Unchanged",
                    "rate_treatment_beyond_tolerance": "Require Approved Revised Rate / VO",
                },
            )
            prof_payload = {
                "name": f"PROF-{hdr}",
                "boq_header": hdr,
                "project": project,
                "company": "COMP-1",
                "customer": "CUST-OWNER",
                "currency": "EGP",
                "deduction_mode": "weighted",
                "prices_include_vat": 0,
                "vat_rate_pct": "5",
                "vat_withholding_applies": 1,
                "rounding_precision": 2,
                "rounding_mode": "ROUND_HALF_UP",
                "approval_state": "Active",
                "quantity_tolerance_policy": f"TOL-{hdr}",
                "advance_recovery_policy_reference": adv_name if idx == 0 else None,
                "initial_retention_policy_reference": init_name if idx == 0 else None,
                "final_retention_policy_reference": final_name if idx == 0 else None,
            }
            if contract_ref is not None:
                prof_payload["contract_reference"] = contract_ref
            env.insert_raw("Contract Commercial Profile", prof_payload)
            env.insert_raw("BOQ Structure", {"name": f"STR-{hdr}", "boq_header": hdr, "title": f"Work {hdr}"})
            env.insert_raw(
                "BOQ Item",
                {
                    "name": f"ITEM-{hdr}",
                    "boq_header": hdr,
                    "structure": f"STR-{hdr}",
                    "unit": "m3",
                    "quantity": "100",
                    "original_qty": "100",
                    "contract_unit_price": item_rate,
                    "factor": "1",
                },
            )
        return adv_name, init_name, final_name

    def test_two_contracts_sharing_project_and_customer_stay_isolated(self):
        """Finding 1: two contracts sharing a project & customer keep independent chains and block mixing."""
        with _workflow_runtime() as rt:
            env, frappe, svc = rt.env, rt.frappe, rt.ipc_service
            self._seed_contract_actors(env)

            env.insert_raw("Project", {"name": "PROJ-SHARED", "company": "COMP-1"})
            self._seed_contract_bundle(
                env,
                project="PROJ-SHARED",
                contract_ref="CTR-A",
                headers=["BOQ-SA-A", "BOQ-TA-A"],
                item_rate="1000",
                advance_amt="10000",
            )
            self._seed_contract_bundle(
                env,
                project="PROJ-SHARED",
                contract_ref="CTR-B",
                headers=["BOQ-SA-B", "BOQ-TA-B"],
                item_rate="2000",
                advance_amt="20000",
            )
            # Two headers with identical commercial settings but omitted contract_reference (each defaults to its own header)
            self._seed_contract_bundle(
                env,
                project="PROJ-SHARED",
                contract_ref=None,
                headers=["BOQ-UNGROUPED-1", "BOQ-UNGROUPED-2"],
            )

            frappe.session.user = "qs@test"
            with self.assertRaises(frappe.ValidationError):
                svc.create_contract_opening_certificate(["BOQ-SA-A", "BOQ-TA-B"], "2026-01-01")
            with self.assertRaises(frappe.ValidationError):
                svc.create_contract_opening_certificate(["BOQ-UNGROUPED-1", "BOQ-UNGROUPED-2"], "2026-01-01")

            # Both CTR-A and CTR-B open & lock independent IPC-000 on the same Project & Customer
            cert_a0 = svc.create_contract_opening_certificate(["BOQ-SA-A", "BOQ-TA-A"], "2026-01-01")
            cert_b0 = svc.create_contract_opening_certificate(["BOQ-SA-B", "BOQ-TA-B"], "2026-01-01")
            self.assertEqual(cert_a0.contract_reference, "CTR-A")
            self.assertEqual(cert_b0.contract_reference, "CTR-B")
            self.assertNotEqual(cert_a0.certificate_number, cert_b0.certificate_number)

            frappe.session.user = "fin@test"
            svc.verify_contract_certificate_finance(cert_a0.name)
            svc.verify_contract_certificate_finance(cert_b0.name)
            frappe.session.user = "comm@test"
            svc.lock_contract_opening_certificate(cert_a0.name)
            svc.lock_contract_opening_certificate(cert_b0.name)

            # Independent IPC-001 execution for CTR-A and CTR-B on the same project/customer
            for idx, (sa_hdr, ta_hdr) in enumerate(
                (("BOQ-SA-A", "BOQ-TA-A"), ("BOQ-SA-B", "BOQ-TA-B")), start=1
            ):
                for hdr in (sa_hdr, ta_hdr):
                    env.insert_raw(
                        "Progress Measurement",
                        {
                            "name": f"PM-{hdr}-1",
                            "boq_header": hdr,
                            "status": "Accepted",
                            "measurement_date": "2026-01-31",
                            "period_cutoff_date": "2026-01-31",
                            "qs_accepted_on": f"2026-01-31 10:0{idx}:00",
                            "lines": [
                                {
                                    "boq_item": f"ITEM-{hdr}",
                                    "period_qty_delta": "10",
                                    "percent_retention": "0",
                                }
                            ],
                        },
                    )

            frappe.session.user = "qs@test"
            cert_a1 = svc.prepare_contract_certificate(["BOQ-SA-A", "BOQ-TA-A"], "2026-01-02", "2026-01-31")
            cert_b1 = svc.prepare_contract_certificate(["BOQ-SA-B", "BOQ-TA-B"], "2026-01-02", "2026-01-31")
            self.assertEqual(Decimal(cert_a1.approved_net_payable), Decimal("20000.00"))
            self.assertEqual(Decimal(cert_b1.approved_net_payable), Decimal("40000.00"))

            # Cross-contract mixing at period preparation fails
            with self.assertRaises(frappe.ValidationError):
                svc.prepare_contract_certificate(["BOQ-SA-A", "BOQ-TA-B"], "2026-01-02", "2026-01-31")

            svc.submit_contract_certificate(cert_a1.name)
            pdf_a1 = self._attach_pdf(env, "IPC Contract Certificate", cert_a1.name, "CTR-A-1")
            _verify_regular_finance(rt, "IPC Contract Certificate", cert_a1.name)
            svc.record_contract_consultant_certification(
                cert_a1.name,
                owner_ipc_reference="CTR-A-001",
                owner_ipc_document=pdf_a1,
                consultant_certified_date="2026-01-31",
            )
            frappe.session.user = "comm@test"
            _verify_regular_finance(rt, "IPC Contract Certificate", cert_a1.name)
            svc.approve_contract_certificate_commercial(cert_a1.name)
            cert_a1.reload()
            cert_b1.reload()
            self.assertEqual(cert_a1.status, "Commercial Approved")
            self.assertEqual(cert_b1.status, "Draft")

    def test_node_reference_rate_omitted_preexisting_explicit_zero_positive_and_cleared(self):
        """Finding 2: MariaDB 0.000000000 coercion never suppresses BOQ fallback; explicit 0 is preserved."""
        with _workflow_runtime() as rt:
            env, frappe, hoff, svc = rt.env, rt.frappe, rt.ipc_handoff, rt.ipc_service
            self._seed_contract_actors(env)

            env.insert_raw("Project", {"name": "PROJ-RATE", "company": "COMP-1"})
            env.insert_raw("BOQ Header", {"name": "BOQ-RATE", "project": "PROJ-RATE", "status": "Locked"})
            env.insert_raw(
                "Contract Quantity Tolerance Policy",
                {
                    "name": "TOL-RATE",
                    "boq_header": "BOQ-RATE",
                    "project": "PROJ-RATE",
                    "tolerance_reference_qty": "Original Tender Qty",
                    "increase_tolerance_pct": "25",
                    "decrease_tolerance_pct": "25",
                    "vo_attention_threshold": "25",
                    "rate_treatment_within_tolerance": "Contract Rate Unchanged",
                    "rate_treatment_beyond_tolerance": "Require Approved Revised Rate / VO",
                },
            )
            env.insert_raw(
                "Contract Commercial Profile",
                {
                    "name": "PROF-RATE",
                    "boq_header": "BOQ-RATE",
                    "project": "PROJ-RATE",
                    "contract_reference": "CTR-RATE",
                    "company": "COMP-1",
                    "customer": "CUST-OWNER",
                    "currency": "EGP",
                    "deduction_mode": "weighted",
                    "prices_include_vat": 0,
                    "vat_rate_pct": "0",
                    "vat_withholding_applies": 0,
                    "rounding_precision": 2,
                    "rounding_mode": "ROUND_HALF_UP",
                    "approval_state": "Active",
                    "quantity_tolerance_policy": "TOL-RATE",
                },
            )
            for idx in range(1, 6):
                env.insert_raw(
                    "BOQ Structure",
                    {"name": f"STR-R{idx}", "boq_header": "BOQ-RATE", "title": f"Rate Item {idx}"},
                )
                env.insert_raw(
                    "BOQ Item",
                    {
                        "name": f"ITEM-R{idx}",
                        "boq_header": "BOQ-RATE",
                        "structure": f"STR-R{idx}",
                        "unit": "m3",
                        "quantity": "100",
                        "original_qty": "100",
                        "contract_unit_price": "1000",
                        "factor": "1",
                    },
                )

            frappe.session.user = "qs@test"
            ipc0 = svc.create_opening_baseline_ipc("BOQ-RATE", "2026-01-01")
            frappe.session.user = "fin@test"
            svc.verify_opening_baseline_finance(ipc0.name)
            frappe.session.user = "comm@test"
            svc.lock_opening_baseline_ipc(ipc0.name)

            # 1) Pre-existing DB line stored with default 0.000000000 and reference_rate_is_explicit=0
            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-PREEXISTING",
                    "boq_header": "BOQ-RATE",
                    "status": "Accepted",
                    "measurement_date": "2026-01-15",
                    "period_cutoff_date": "2026-01-15",
                    "qs_accepted_on": "2026-01-15 10:00:00",
                    "lines": [
                        {
                            "name": "PML-PRE-1",
                            "boq_item": "ITEM-R1",
                            "location_ref": "Loc-Pre",
                            "period_qty_delta": "10",
                            "percent_retention": "0",
                            "reference_rate": Decimal("0.000000000"),
                            "reference_rate_is_explicit": 0,
                        }
                    ],
                },
            )

            # 2) New sheet saved via REAL ProgressMeasurement controller with:
            #    - ITEM-R2: omitted reference_rate (coerced to 0.000000000 on insert/save!)
            #    - ITEM-R3: explicit zero ("0")
            #    - ITEM-R4: explicit positive ("1300")
            #    - ITEM-R5: explicit positive ("1500"), later cleared to None before submit!
            frappe.session.user = "qs@test"
            pm = frappe.get_doc(
                {
                    "doctype": "Progress Measurement",
                    "boq_header": "BOQ-RATE",
                    "measurement_type": "Period Measurement",
                    "measurement_date": "2026-01-31",
                    "period_cutoff_date": "2026-01-31",
                    "lines": [
                        {
                            "boq_item": "ITEM-R2",
                            "entry_mode": "Incremental",
                            "entered_value": 10,
                            "location_ref": "Loc-Omitted",
                            "percent_retention": "0",
                        },
                        {
                            "boq_item": "ITEM-R3",
                            "entry_mode": "Incremental",
                            "entered_value": 10,
                            "location_ref": "Loc-ExpZero",
                            "percent_retention": "0",
                            "reference_rate": "0",
                        },
                        {
                            "boq_item": "ITEM-R4",
                            "entry_mode": "Incremental",
                            "entered_value": 10,
                            "location_ref": "Loc-Pos",
                            "percent_retention": "0",
                            "reference_rate": "1300",
                        },
                        {
                            "boq_item": "ITEM-R5",
                            "entry_mode": "Incremental",
                            "entered_value": 10,
                            "location_ref": "Loc-Cleared",
                            "percent_retention": "0",
                            "reference_rate": "1500",
                        },
                    ],
                }
            )
            pm.insert()
            pm.reload()

            # Verify DB coercion stored 0.000000000 on omitted row while preserving explicitness flags
            self.assertEqual(pm.lines[0].reference_rate, Decimal("0.000000000"))
            self.assertEqual(pm.lines[0].reference_rate_is_explicit, 0)
            self.assertEqual(pm.lines[1].reference_rate, Decimal("0.000000000"))
            self.assertEqual(pm.lines[1].reference_rate_is_explicit, 1)
            self.assertEqual(pm.lines[2].reference_rate, Decimal("1300.000000000"))
            self.assertEqual(pm.lines[2].reference_rate_is_explicit, 1)
            self.assertEqual(pm.lines[3].reference_rate_is_explicit, 1)

            # Second Draft save (clearing ITEM-R5 rate & touching notes), then reload and accept
            pm.notes = "Attach evidence and clear ITEM-R5"
            pm.lines[3].reference_rate = None
            pm.save()
            pm.reload()
            self.assertEqual(pm.lines[0].reference_rate_is_explicit, 0)
            self.assertEqual(pm.lines[1].reference_rate_is_explicit, 1)
            self.assertEqual(pm.lines[2].reference_rate_is_explicit, 1)
            self.assertEqual(pm.lines[3].reference_rate_is_explicit, 0)

            env.flags["pm_guard"] = pm.name
            try:
                pm.status = "Accepted"
                pm.qs_accepted_on = "2026-01-31 12:00:00"
                pm.save()
            finally:
                env.flags["pm_guard"] = None

            handoff = hoff.get_ipc_handoff_snapshot("BOQ-RATE", "2026-01-31")
            by_item = {it["boq_item"]: it["evidence_nodes"][0] for it in handoff["items"]}

            # Pre-existing blank, newly omitted, and cleared lines -> None (use BOQ fallback)
            self.assertFalse(by_item["ITEM-R1"]["reference_rate_is_explicit"])
            self.assertIsNone(by_item["ITEM-R1"]["reference_rate"])
            self.assertFalse(by_item["ITEM-R2"]["reference_rate_is_explicit"])
            self.assertIsNone(by_item["ITEM-R2"]["reference_rate"])
            self.assertFalse(by_item["ITEM-R5"]["reference_rate_is_explicit"])
            self.assertIsNone(by_item["ITEM-R5"]["reference_rate"])

            # Explicit zero & positive preserved
            self.assertTrue(by_item["ITEM-R3"]["reference_rate_is_explicit"])
            self.assertEqual(by_item["ITEM-R3"]["reference_rate"], "0")
            self.assertTrue(by_item["ITEM-R4"]["reference_rate_is_explicit"])
            self.assertEqual(by_item["ITEM-R4"]["reference_rate"], "1300")

            # Prepare IPC -> Engine B uses BOQ rate (10,000) for R1/R2/R5, 0 for R3, and 13,000 for R4
            ipc1 = svc.prepare_ipc_calculation("BOQ-RATE", "2026-01-02", "2026-01-31")
            by_ipc_item = {row.boq_item: row for row in ipc1.items}
            self.assertEqual(Decimal(by_ipc_item["ITEM-R1"].uncapped_net_b), Decimal("10000.00"))
            self.assertEqual(Decimal(by_ipc_item["ITEM-R2"].uncapped_net_b), Decimal("10000.00"))
            self.assertEqual(Decimal(by_ipc_item["ITEM-R3"].uncapped_net_b), Decimal("0.00"))
            self.assertEqual(Decimal(by_ipc_item["ITEM-R3"].rate_mix_signal), Decimal("10000.00"))
            self.assertEqual(Decimal(by_ipc_item["ITEM-R4"].uncapped_net_b), Decimal("13000.00"))
            self.assertEqual(Decimal(by_ipc_item["ITEM-R5"].uncapped_net_b), Decimal("10000.00"))

            # Reconciliation preserves the exact same distinction across snapshot reload
            svc.submit_ipc_for_certification(ipc1.name)
            pdf = self._attach_pdf(env, "IPC Calculation", ipc1.name, "RATE-IPC-1")
            _verify_regular_finance(rt, "IPC Calculation", ipc1.name)
            svc.record_consultant_certification(
                ipc1.name,
                owner_ipc_reference="OWNER-RATE-001",
                owner_ipc_document=pdf,
                consultant_certified_date="2026-01-31",
            )
            ipc1.reload()
            by_rec_item = {row.boq_item: row for row in ipc1.items}
            self.assertEqual(Decimal(by_rec_item["ITEM-R1"].uncapped_net_b), Decimal("10000.00"))
            self.assertEqual(Decimal(by_rec_item["ITEM-R2"].uncapped_net_b), Decimal("10000.00"))
            self.assertEqual(Decimal(by_rec_item["ITEM-R3"].uncapped_net_b), Decimal("0.00"))
            self.assertEqual(Decimal(by_rec_item["ITEM-R4"].uncapped_net_b), Decimal("13000.00"))
            self.assertEqual(Decimal(by_rec_item["ITEM-R5"].uncapped_net_b), Decimal("10000.00"))

    def test_contract_opening_certificate_rejects_foreign_or_mismatched_policies(self):
        """Finding 3: foreign-contract and mismatched retention_type policies are rejected without balance impact."""
        with _workflow_runtime() as rt:
            env, frappe, svc = rt.env, rt.frappe, rt.ipc_service
            self._seed_contract_actors(env)

            env.insert_raw("Project", {"name": "PROJ-POL", "company": "COMP-1"})
            adv_a, init_a, final_a = self._seed_contract_bundle(
                env,
                project="PROJ-POL",
                contract_ref="CTR-POL-A",
                headers=["BOQ-POL-A1", "BOQ-POL-A2"],
                item_rate="1000",
                advance_amt="10000",
            )
            adv_b, init_b, final_b = self._seed_contract_bundle(
                env,
                project="PROJ-POL",
                contract_ref="CTR-POL-B",
                headers=["BOQ-POL-B1"],
                item_rate="1000",
                advance_amt="20000",
            )

            frappe.session.user = "qs@test"
            ipc_count_before = len(env.tables["IPC Calculation"])
            cert_count_before = len(env.tables["IPC Contract Certificate"])

            # Cross-contract policies on same Project must all be rejected cleanly
            for kwargs in (
                {"advance_recovery_policy": adv_b},
                {"initial_retention_policy": init_b},
                {"final_retention_policy": final_b},
                {"initial_retention_policy": final_a},
                {"final_retention_policy": init_a},
                {"initial_retention_policy": init_a, "final_retention_policy": init_a},
            ):
                with self.assertRaises(frappe.ValidationError):
                    svc.create_contract_opening_certificate(
                        ["BOQ-POL-A1", "BOQ-POL-A2"], "2026-01-01", **kwargs
                    )

            # Rejections leave zero orphaned IPCs/Certificates
            self.assertEqual(len(env.tables["IPC Calculation"]), ipc_count_before)
            self.assertEqual(len(env.tables["IPC Contract Certificate"]), cert_count_before)

            # Valid opening & period approval for Contract A leaves Contract B balances untouched
            cert0 = svc.create_contract_opening_certificate(
                ["BOQ-POL-A1", "BOQ-POL-A2"],
                "2026-01-01",
                advance_recovery_policy=adv_a,
                initial_retention_policy=init_a,
                final_retention_policy=final_a,
            )
            frappe.session.user = "fin@test"
            svc.verify_contract_certificate_finance(cert0.name)
            frappe.session.user = "comm@test"
            svc.lock_contract_opening_certificate(cert0.name)

            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-POL-A1",
                    "boq_header": "BOQ-POL-A1",
                    "status": "Accepted",
                    "measurement_date": "2026-01-31",
                    "period_cutoff_date": "2026-01-31",
                    "qs_accepted_on": "2026-01-31 12:00:00",
                    "lines": [
                        {
                            "boq_item": "ITEM-BOQ-POL-A1",
                            "period_qty_delta": "10",
                            "percent_retention": "0",
                        }
                    ],
                },
            )

            frappe.session.user = "qs@test"
            cert1 = svc.prepare_contract_certificate(["BOQ-POL-A1", "BOQ-POL-A2"], "2026-01-02", "2026-01-31")
            svc.submit_contract_certificate(cert1.name)
            pdf = self._attach_pdf(env, "IPC Contract Certificate", cert1.name, "POL-A-1")
            _verify_regular_finance(rt, "IPC Contract Certificate", cert1.name)
            svc.record_contract_consultant_certification(
                cert1.name,
                owner_ipc_reference="OWNER-POL-A-001",
                owner_ipc_document=pdf,
                consultant_certified_date="2026-01-31",
                summary_overrides=[
                    {"component_type": "Advance Recovery", "owner_certified_amount": "1500.00"},
                    {"component_type": "Initial Retention", "owner_certified_amount": "500.00"},
                ],
            )
            frappe.session.user = "comm@test"
            _verify_regular_finance(rt, "IPC Contract Certificate", cert1.name)
            svc.approve_contract_certificate_commercial(cert1.name)

            self.assertEqual(
                Decimal(env.tables["Advance Recovery Policy"][adv_a]["remaining_advance_balance"]),
                Decimal("8500.00"),
            )
            self.assertEqual(
                Decimal(env.tables["Retention Policy"][init_a]["cumulative_balance"]),
                Decimal("500.00"),
            )
            # Contract B balances remain completely untouched
            self.assertEqual(
                Decimal(env.tables["Advance Recovery Policy"][adv_b]["remaining_advance_balance"]),
                Decimal("20000"),
            )
            self.assertEqual(
                Decimal(env.tables["Retention Policy"][init_b]["cumulative_balance"]),
                Decimal("0"),
            )
            self.assertEqual(
                Decimal(env.tables["Retention Policy"][final_b]["cumulative_balance"]),
                Decimal("0"),
            )

    def test_contract_certificate_finance_and_governance_require_explicit_roles(self):
        """Finding A: contract Finance verification & non-bypass governance reject Administrator without explicit role."""
        with _workflow_runtime() as rt:
            env, frappe, svc = rt.env, rt.frappe, rt.ipc_service
            self._seed_contract_actors(env)

            env.insert_raw("Project", {"name": "PROJ-GOV", "company": "COMP-1"})
            adv_name, init_name, final_name = self._seed_contract_bundle(
                env,
                project="PROJ-GOV",
                contract_ref="CTR-GOV",
                headers=["BOQ-GOV-SA", "BOQ-GOV-TA"],
                item_rate="100",
                advance_amt="10000",
            )

            frappe.session.user = "qs@test"
            cert0 = svc.create_contract_opening_certificate(
                ["BOQ-GOV-SA", "BOQ-GOV-TA"],
                "2026-01-01",
                advance_recovery_policy=adv_name,
                initial_retention_policy=init_name,
                final_retention_policy=final_name,
            )

            # Administrator without explicit Finance role is rejected and leaves certificate & members unstamped
            for unauthorized_user in ("Administrator", "qs@test"):
                frappe.session.user = unauthorized_user
                with self.assertRaises(frappe.PermissionError):
                    svc.verify_contract_certificate_finance(cert0.name)
                cert0.reload()
                self.assertIsNone(cert0.finance_verified_by)
                self.assertIsNone(cert0.finance_verified_on)
                for m_row in cert0.members:
                    m_doc = frappe.get_doc("IPC Calculation", m_row.ipc_calculation)
                    self.assertIsNone(m_doc.finance_verified_by)
                    self.assertIsNone(m_doc.finance_verified_on)

            # Explicit Finance user stamps both certificate and all members
            frappe.session.user = "fin@test"
            svc.verify_contract_certificate_finance(cert0.name)
            cert0.reload()
            self.assertEqual(cert0.finance_verified_by, "fin@test")
            self.assertIsNotNone(cert0.finance_verified_on)
            for m_row in cert0.members:
                m_doc = frappe.get_doc("IPC Calculation", m_row.ipc_calculation)
                self.assertEqual(m_doc.finance_verified_by, "fin@test")
                self.assertIsNotNone(m_doc.finance_verified_on)

            # Administrator without Commercial role cannot lock IPC-000
            frappe.session.user = "Administrator"
            with self.assertRaises(frappe.PermissionError):
                svc.lock_contract_opening_certificate(cert0.name)
            cert0.reload()
            self.assertEqual(cert0.status, "Draft")
            for m_row in cert0.members:
                m_doc = frappe.get_doc("IPC Calculation", m_row.ipc_calculation)
                self.assertEqual(m_doc.status, "Draft")

            frappe.session.user = "comm@test"
            svc.lock_contract_opening_certificate(cert0.name)

            # Negative Contract Certificate reconciliation stamps also reject Administrator without explicit roles
            env.insert_raw(
                "Progress Measurement",
                {
                    "name": "PM-GOV-1",
                    "boq_header": "BOQ-GOV-SA",
                    "status": "Accepted",
                    "measurement_date": "2026-01-31",
                    "period_cutoff_date": "2026-01-31",
                    "qs_accepted_on": "2026-01-31 12:00:00",
                    "lines": [
                        {
                            "boq_item": "ITEM-BOQ-GOV-SA",
                            "period_qty_delta": "10",
                            "percent_retention": "0",
                        }
                    ],
                },
            )
            frappe.session.user = "qs@test"
            cert1 = svc.prepare_contract_certificate(["BOQ-GOV-SA", "BOQ-GOV-TA"], "2026-01-02", "2026-01-31")
            svc.submit_contract_certificate(cert1.name)
            pdf1 = self._attach_pdf(env, "IPC Contract Certificate", cert1.name, "GOV-NEG-1")
            _verify_regular_finance(rt, "IPC Contract Certificate", cert1.name)
            svc.record_contract_consultant_certification(
                cert1.name,
                owner_ipc_reference="OWNER-GOV-NEG-1",
                owner_ipc_document=pdf1,
                consultant_certified_date="2026-01-31",
                summary_overrides=[
                    {
                        "component_type": "Penalty / Liquidated Damages",
                        "owner_certified_amount": "1500.00",
                        "approved_amount": "1500.00",
                    }
                ],
                net_override_reason_code="Other",
                net_override_reason="Liquidated damages exceed period certified work",
            )
            cert1.reload()
            self.assertEqual(cert1.status, "Pending Reconciliation")

            frappe.session.user = "Administrator"
            for role_type in ("QS", "Commercial", "Finance"):
                with self.assertRaises(frappe.PermissionError):
                    svc.record_contract_negative_reconciliation_stamp(cert1.name, role_type)
            cert1.reload()
            self.assertIsNone(cert1.qs_reconciled_by)
            self.assertIsNone(cert1.commercial_approver)
            self.assertIsNone(cert1.finance_verified_by)

    def test_reconciliation_committee_cap_retain_clear_and_explicit_override(self):
        """Finding B: retain 25 cap, clear & recalculate from 40, or clear & certify 25 with documented override."""
        with _workflow_runtime() as rt:
            env, frappe, svc = rt.env, rt.frappe, rt.ipc_service
            self._seed_contract_actors(env)

            env.insert_raw("Project", {"name": "PROJ-CAP", "company": "COMP-1"})

            def _seed_40m3_pm(hdr: str, suffix: str):
                env.insert_raw(
                    "Progress Measurement",
                    {
                        "name": f"PM-{suffix}",
                        "boq_header": hdr,
                        "status": "Accepted",
                        "measurement_date": "2026-01-31",
                        "period_cutoff_date": "2026-01-31",
                        "qs_accepted_on": "2026-01-31 12:00:00",
                        "lines": [
                            {
                                "boq_item": f"ITEM-{hdr}",
                                "location_ref": "Footing",
                                "period_qty_delta": "25",
                                "percent_retention": "0",
                            },
                            {
                                "boq_item": f"ITEM-{hdr}",
                                "location_ref": "Column",
                                "period_qty_delta": "15",
                                "percent_retention": "5",
                            },
                        ],
                    },
                )

            def _open_standalone(hdr: str):
                self._seed_contract_bundle(
                    env, project="PROJ-CAP", contract_ref=f"CTR-{hdr}", headers=[hdr], item_rate="800"
                )
                frappe.session.user = "qs@test"
                ipc0 = svc.create_opening_baseline_ipc(hdr, "2026-01-01")
                frappe.session.user = "fin@test"
                svc.verify_opening_baseline_finance(ipc0.name)
                frappe.session.user = "comm@test"
                svc.lock_opening_baseline_ipc(ipc0.name)
                _seed_40m3_pm(hdr, hdr)

            # Standalone Case 1 + Case 2 (prepared-capped -> retain 25, then clear -> recalculate from 40)
            _open_standalone("BOQ-CAP-S1")
            frappe.session.user = "qs@test"
            ipc1 = svc.prepare_ipc_calculation(
                "BOQ-CAP-S1", "2026-01-02", "2026-01-31", committee_caps={"ITEM-BOQ-CAP-S1": "25"}
            )
            svc.submit_ipc_for_certification(ipc1.name)
            pdf1 = self._attach_pdf(env, "IPC Calculation", ipc1.name, "CAP-S1")

            # Case 1a & 1b: Retain 25 m3 cap when committee_cap_qty omitted
            _verify_regular_finance(rt, "IPC Calculation", ipc1.name)
            svc.record_consultant_certification(
                ipc1.name,
                owner_ipc_reference="CAP-S1-RETAIN",
                owner_ipc_document=pdf1,
                consultant_certified_date="2026-01-31",
            )
            ipc1.reload()
            row1 = ipc1.items[0]
            self.assertEqual(row1.committee_cap_applied, 1)
            self.assertEqual(Decimal(row1.committee_cap_qty), Decimal("25.000000000"))
            self.assertEqual(Decimal(row1.current_certified_cum_qty), Decimal("25"))
            self.assertEqual(Decimal(row1.approved_value), Decimal("19625.00"))
            self.assertEqual(Decimal(row1.uncertified_wip_qty), Decimal("15"))
            self.assertLess(Decimal(row1.cap_artifact), Decimal("0"))

            _verify_regular_finance(rt, "IPC Calculation", ipc1.name)
            svc.record_consultant_certification(
                ipc1.name,
                owner_ipc_reference="CAP-S1-RETAIN-EMPTY-OV",
                owner_ipc_document=pdf1,
                consultant_certified_date="2026-01-31",
                item_overrides=[{"boq_item": "ITEM-BOQ-CAP-S1"}],
            )
            ipc1.reload()
            self.assertEqual(ipc1.items[0].committee_cap_applied, 1)
            self.assertEqual(Decimal(ipc1.items[0].current_certified_cum_qty), Decimal("25"))
            self.assertEqual(Decimal(ipc1.items[0].approved_value), Decimal("19625.00"))

            # Case 2: Clear cap without replacement current_certified_cum_qty recalculates from 40 m3
            with self.assertRaises(frappe.ValidationError):
                _verify_regular_finance(rt, "IPC Calculation", ipc1.name)
                svc.record_consultant_certification(
                    ipc1.name,
                    owner_ipc_reference="CAP-S1-CLEAR-NOREASON",
                    owner_ipc_document=pdf1,
                    consultant_certified_date="2026-01-31",
                    item_overrides=[{"boq_item": "ITEM-BOQ-CAP-S1", "committee_cap_qty": None}],
                )
            _verify_regular_finance(rt, "IPC Calculation", ipc1.name)
            svc.record_consultant_certification(
                ipc1.name,
                owner_ipc_reference="CAP-S1-CLEAR-RECALC",
                owner_ipc_document=pdf1,
                consultant_certified_date="2026-01-31",
                item_overrides=[
                    {
                        "boq_item": "ITEM-BOQ-CAP-S1",
                        "committee_cap_qty": None,
                        "override_reason_code": "Committee Cap",
                        "override_reason": "Committee lifted 25 m3 cap; full 40 m3 certified",
                    }
                ],
            )
            ipc1.reload()
            row1_cleared = ipc1.items[0]
            self.assertEqual(row1_cleared.committee_cap_applied, 0)
            self.assertEqual(Decimal(row1_cleared.current_certified_cum_qty), Decimal("40"))
            self.assertEqual(Decimal(row1_cleared.gross_certified_value), Decimal("32000.00"))
            self.assertEqual(Decimal(row1_cleared.deduction_value), Decimal("600.00"))
            self.assertEqual(Decimal(row1_cleared.approved_value), Decimal("31400.00"))
            self.assertEqual(Decimal(row1_cleared.uncertified_wip_qty), Decimal("0"))
            self.assertEqual(Decimal(row1_cleared.cap_artifact), Decimal("0.00"))
            self.assertEqual(Decimal(row1_cleared.variance_qty), Decimal("15"))

            # Standalone Case 2b: Cap applied during 1st reconciliation, then cleared cleanly back to submitted 40 m3
            _open_standalone("BOQ-CAP-S2")
            frappe.session.user = "qs@test"
            ipc2 = svc.prepare_ipc_calculation("BOQ-CAP-S2", "2026-01-02", "2026-01-31")
            svc.submit_ipc_for_certification(ipc2.name)
            pdf2 = self._attach_pdf(env, "IPC Calculation", ipc2.name, "CAP-S2")
            _verify_regular_finance(rt, "IPC Calculation", ipc2.name)
            svc.record_consultant_certification(
                ipc2.name,
                owner_ipc_reference="CAP-S2-CAPPED",
                owner_ipc_document=pdf2,
                consultant_certified_date="2026-01-31",
                item_overrides=[
                    {
                        "boq_item": "ITEM-BOQ-CAP-S2",
                        "committee_cap_qty": "25",
                        "override_reason_code": "Committee Cap",
                        "override_reason": "Temporary 25 m3 cap applied at reconciliation",
                    }
                ],
            )
            ipc2.reload()
            self.assertEqual(ipc2.items[0].committee_cap_applied, 1)
            self.assertEqual(Decimal(ipc2.items[0].approved_value), Decimal("19625.00"))
            _verify_regular_finance(rt, "IPC Calculation", ipc2.name)
            svc.record_consultant_certification(
                ipc2.name,
                owner_ipc_reference="CAP-S2-UNCAPPED",
                owner_ipc_document=pdf2,
                consultant_certified_date="2026-01-31",
                item_overrides=[
                    {
                        "boq_item": "ITEM-BOQ-CAP-S2",
                        "committee_cap_qty": None,
                        "override_reason_code": "",
                        "override_reason": "",
                    }
                ],
            )
            ipc2.reload()
            self.assertEqual(ipc2.items[0].committee_cap_applied, 0)
            self.assertEqual(Decimal(ipc2.items[0].current_certified_cum_qty), Decimal("40"))
            self.assertEqual(Decimal(ipc2.items[0].approved_value), Decimal("31400.00"))
            self.assertEqual(Decimal(ipc2.items[0].uncertified_wip_qty), Decimal("0"))
            self.assertEqual(Decimal(ipc2.items[0].variance_qty), Decimal("0"))

            # Standalone Case 3: Clear cap and explicitly certify 25 m3 as documented override
            _open_standalone("BOQ-CAP-S3")
            frappe.session.user = "qs@test"
            ipc3 = svc.prepare_ipc_calculation(
                "BOQ-CAP-S3", "2026-01-02", "2026-01-31", committee_caps={"ITEM-BOQ-CAP-S3": "25"}
            )
            svc.submit_ipc_for_certification(ipc3.name)
            pdf3 = self._attach_pdf(env, "IPC Calculation", ipc3.name, "CAP-S3")
            with self.assertRaises(frappe.ValidationError):
                _verify_regular_finance(rt, "IPC Calculation", ipc3.name)
                svc.record_consultant_certification(
                    ipc3.name,
                    owner_ipc_reference="CAP-S3-NO-REASON",
                    owner_ipc_document=pdf3,
                    consultant_certified_date="2026-01-31",
                    item_overrides=[
                        {
                            "boq_item": "ITEM-BOQ-CAP-S3",
                            "committee_cap_qty": None,
                            "current_certified_cum_qty": "25",
                        }
                    ],
                )
            ipc3.reload()
            self.assertEqual(ipc3.status, "Submitted for Certification")
            self.assertEqual(ipc3.items[0].committee_cap_applied, 1)
            self.assertEqual(Decimal(ipc3.items[0].committee_cap_qty), Decimal("25.000000000"))

            _verify_regular_finance(rt, "IPC Calculation", ipc3.name)
            svc.record_consultant_certification(
                ipc3.name,
                owner_ipc_reference="CAP-S3-DOC-OVERRIDE",
                owner_ipc_document=pdf3,
                consultant_certified_date="2026-01-31",
                item_overrides=[
                    {
                        "boq_item": "ITEM-BOQ-CAP-S3",
                        "committee_cap_qty": None,
                        "current_certified_cum_qty": "25",
                        "override_reason_code": "Consultant Disputed Qty",
                        "override_reason": "Committee cap cleared; consultant certifies 25 m3 pending core test",
                    }
                ],
            )
            ipc3.reload()
            row3 = ipc3.items[0]
            self.assertEqual(row3.committee_cap_applied, 0)
            self.assertEqual(Decimal(row3.current_certified_cum_qty), Decimal("25"))
            self.assertEqual(Decimal(row3.approved_value), Decimal("19625.00"))
            self.assertEqual(Decimal(row3.uncertified_wip_qty), Decimal("15"))
            self.assertEqual(row3.override_reason_code, "Consultant Disputed Qty")
            self.assertEqual(
                row3.override_reason,
                "Committee cap cleared; consultant certifies 25 m3 pending core test",
            )
            with self.assertRaises(frappe.ValidationError):
                _verify_regular_finance(rt, "IPC Calculation", ipc3.name)
                svc.record_consultant_certification(
                    ipc3.name,
                    owner_ipc_reference="CAP-S3-WIPE-REASON",
                    owner_ipc_document=pdf3,
                    consultant_certified_date="2026-01-31",
                    item_overrides=[
                        {
                            "boq_item": "ITEM-BOQ-CAP-S3",
                            "override_reason_code": "",
                            "override_reason": "",
                        }
                    ],
                )
            frappe.session.user = "comm@test"
            _verify_regular_finance(rt, "IPC Calculation", ipc3.name)
            svc.approve_ipc_commercial(ipc3.name)
            ipc3.reload()
            self.assertEqual(ipc3.items[0].override_approver, "comm@test")
            self.assertIsNotNone(ipc3.items[0].override_approval_time)

            # Contract Certificate path (Cases 1, 2, 3)
            adv_cc, init_cc, final_cc = self._seed_contract_bundle(
                env,
                project="PROJ-CAP",
                contract_ref="CTR-CAP-CC",
                headers=["BOQ-CAP-CA", "BOQ-CAP-CB"],
                item_rate="800",
            )
            frappe.session.user = "qs@test"
            cert0 = svc.create_contract_opening_certificate(
                ["BOQ-CAP-CA", "BOQ-CAP-CB"],
                "2026-01-01",
                advance_recovery_policy=adv_cc,
                initial_retention_policy=init_cc,
                final_retention_policy=final_cc,
            )
            frappe.session.user = "fin@test"
            svc.verify_contract_certificate_finance(cert0.name)
            frappe.session.user = "comm@test"
            svc.lock_contract_opening_certificate(cert0.name)
            _seed_40m3_pm("BOQ-CAP-CA", "CAP-CA")

            frappe.session.user = "qs@test"
            cert1 = svc.prepare_contract_certificate(
                ["BOQ-CAP-CA", "BOQ-CAP-CB"],
                "2026-01-02",
                "2026-01-31",
                committee_caps_by_header={"BOQ-CAP-CA": {"ITEM-BOQ-CAP-CA": "25"}},
            )
            svc.submit_contract_certificate(cert1.name)
            pdf_cc = self._attach_pdf(env, "IPC Contract Certificate", cert1.name, "CAP-CC")
            m_ca_name = next(m.ipc_calculation for m in cert1.members if m.boq_header == "BOQ-CAP-CA")

            # Case 1: retain 25 cap on contract member
            _verify_regular_finance(rt, "IPC Contract Certificate", cert1.name)
            svc.record_contract_consultant_certification(
                cert1.name,
                owner_ipc_reference="CAP-CC-RETAIN",
                owner_ipc_document=pdf_cc,
                consultant_certified_date="2026-01-31",
            )
            m_ca = frappe.get_doc("IPC Calculation", m_ca_name)
            self.assertEqual(m_ca.items[0].committee_cap_applied, 1)
            self.assertEqual(Decimal(m_ca.items[0].approved_value), Decimal("19625.00"))

            # Case 2: clear via empty string -> recalculate from 40 m3
            _verify_regular_finance(rt, "IPC Contract Certificate", cert1.name)
            svc.record_contract_consultant_certification(
                cert1.name,
                owner_ipc_reference="CAP-CC-CLEAR",
                owner_ipc_document=pdf_cc,
                consultant_certified_date="2026-01-31",
                item_overrides_by_header={
                    "BOQ-CAP-CA": [
                        {
                            "boq_item": "ITEM-BOQ-CAP-CA",
                            "committee_cap_qty": "",
                            "override_reason_code": "Committee Cap",
                            "override_reason": "Committee cap lifted across contract",
                        }
                    ]
                },
            )
            m_ca.reload()
            self.assertEqual(m_ca.items[0].committee_cap_applied, 0)
            self.assertEqual(Decimal(m_ca.items[0].current_certified_cum_qty), Decimal("40"))
            self.assertEqual(Decimal(m_ca.items[0].approved_value), Decimal("31400.00"))
            self.assertEqual(Decimal(m_ca.items[0].uncertified_wip_qty), Decimal("0"))

            # Fresh contract bundle for clean Case 3 contract assertion
            frappe.session.user = "comm@test"
            _verify_regular_finance(rt, "IPC Contract Certificate", cert1.name)
            svc.approve_contract_certificate_commercial(cert1.name)
            self._seed_contract_bundle(
                env,
                project="PROJ-CAP",
                contract_ref="CTR-CAP-CC3",
                headers=["BOQ-CAP-CA3", "BOQ-CAP-CB3"],
                item_rate="800",
            )
            frappe.session.user = "qs@test"
            c3_0 = svc.create_contract_opening_certificate(["BOQ-CAP-CA3", "BOQ-CAP-CB3"], "2026-01-01")
            frappe.session.user = "fin@test"
            svc.verify_contract_certificate_finance(c3_0.name)
            frappe.session.user = "comm@test"
            svc.lock_contract_opening_certificate(c3_0.name)
            _seed_40m3_pm("BOQ-CAP-CA3", "CAP-CA3")
            frappe.session.user = "qs@test"
            cert2 = svc.prepare_contract_certificate(
                ["BOQ-CAP-CA3", "BOQ-CAP-CB3"],
                "2026-01-02",
                "2026-01-31",
                committee_caps_by_header={"BOQ-CAP-CA3": {"ITEM-BOQ-CAP-CA3": "25"}},
            )
            svc.submit_contract_certificate(cert2.name)
            pdf_cc2 = self._attach_pdf(env, "IPC Contract Certificate", cert2.name, "CAP-CC2")
            with self.assertRaises(frappe.ValidationError):
                _verify_regular_finance(rt, "IPC Contract Certificate", cert2.name)
                svc.record_contract_consultant_certification(
                    cert2.name,
                    owner_ipc_reference="CAP-CC3-NOREASON",
                    owner_ipc_document=pdf_cc2,
                    consultant_certified_date="2026-01-31",
                    item_overrides_by_header={
                        "BOQ-CAP-CA3": [
                            {
                                "boq_item": "ITEM-BOQ-CAP-CA3",
                                "committee_cap_qty": None,
                                "current_certified_cum_qty": "25",
                            }
                        ]
                    },
                )
            _verify_regular_finance(rt, "IPC Contract Certificate", cert2.name)
            svc.record_contract_consultant_certification(
                cert2.name,
                owner_ipc_reference="CAP-CC3-OVERRIDE",
                owner_ipc_document=pdf_cc2,
                consultant_certified_date="2026-01-31",
                item_overrides_by_header={
                    "BOQ-CAP-CA3": [
                        {
                            "boq_item": "ITEM-BOQ-CAP-CA3",
                            "committee_cap_qty": None,
                            "current_certified_cum_qty": "25",
                            "override_reason_code": "Consultant Disputed Qty",
                            "override_reason": "Committee cap cleared; consultant certifies 25 m3 pending test",
                        }
                    ]
                },
            )
            m_ca3_name = next(m.ipc_calculation for m in cert2.members if m.boq_header == "BOQ-CAP-CA3")
            m_ca3 = frappe.get_doc("IPC Calculation", m_ca3_name)
            self.assertEqual(m_ca3.items[0].committee_cap_applied, 0)
            self.assertEqual(Decimal(m_ca3.items[0].current_certified_cum_qty), Decimal("25"))
            self.assertEqual(Decimal(m_ca3.items[0].approved_value), Decimal("19625.00"))
            self.assertEqual(Decimal(m_ca3.items[0].uncertified_wip_qty), Decimal("15"))
            frappe.session.user = "comm@test"
            _verify_regular_finance(rt, "IPC Contract Certificate", cert2.name)
            svc.approve_contract_certificate_commercial(cert2.name)
            m_ca3.reload()
            self.assertEqual(m_ca3.items[0].override_approver, "comm@test")
            self.assertIsNotNone(m_ca3.items[0].override_approval_time)


def test_percent_retention_durable_presence_controls_and_db_zero_coercion():
    """Blank vs explicit 0% survives Frappe Percent NOT NULL numeric-zero persistence."""
    with _workflow_runtime() as rt:
        env, frappe = rt.env, rt.frappe
        env.insert_raw("Project", {"name": "PROJ-RET", "company": "COMP-1"})
        env.insert_raw("BOQ Header", {"name": "BOQ-RET", "project": "PROJ-RET", "status": "Locked"})
        for idx in (1, 2):
            env.insert_raw(
                "BOQ Structure",
                {"name": f"STR-RET-{idx}", "boq_header": "BOQ-RET", "title": f"Ret {idx}"},
            )
            env.insert_raw(
                "BOQ Item",
                {
                    "name": f"ITEM-RET-{idx}",
                    "boq_header": "BOQ-RET",
                    "structure": f"STR-RET-{idx}",
                    "unit": "m3",
                    "quantity": "100",
                    "original_qty": "100",
                    "contract_unit_price": "1000",
                    "factor": "1",
                },
            )
        frappe.session.user = "qs@test"
        pm = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": "PROJ-RET",
                "boq_header": "BOQ-RET",
                "measurement_type": "Period Measurement",
                "measurement_date": "2026-01-31",
                "period_cutoff_date": "2026-01-31",
                "lines": [
                    {
                        "boq_item": "ITEM-RET-1",
                        "entry_mode": "Incremental",
                        "entered_value": 10,
                        "location_ref": "Loc-A",
                        "percent_retention": "10",
                    },
                    {
                        "boq_item": "ITEM-RET-2",
                        "entry_mode": "Incremental",
                        "entered_value": 10,
                        "location_ref": "Loc-B",
                    },
                ],
            }
        )
        pm.insert()
        pm.reload()
        # Blank line was coerced to numeric zero by the DB, but durable presence stays 0.
        assert pm.lines[0].retention_is_explicit == 1
        assert Decimal(str(pm.lines[0].percent_retention)) == Decimal("10")
        assert pm.lines[1].retention_is_explicit == 0
        assert Decimal(str(pm.lines[1].percent_retention)) == Decimal("0")

        # Clearing the valid note removes explicit presence; explicit zero sets it.
        pm.lines[0].percent_retention = None
        pm.lines[1].percent_retention = "0"
        pm.lines[1].retention_is_explicit = 1
        pm.save()
        pm.reload()
        assert pm.lines[0].retention_is_explicit == 0
        assert Decimal(str(pm.lines[0].percent_retention)) == Decimal("0")
        assert pm.lines[1].retention_is_explicit == 1
        assert Decimal(str(pm.lines[1].percent_retention)) == Decimal("0")

        explicit_zero = frappe.get_doc(
            {
                "doctype": "Progress Measurement",
                "project": "PROJ-RET",
                "boq_header": "BOQ-RET",
                "measurement_type": "Period Measurement",
                "measurement_date": "2026-02-28",
                "period_cutoff_date": "2026-02-28",
                "lines": [
                    {
                        "boq_item": "ITEM-RET-1",
                        "entry_mode": "Incremental",
                        "entered_value": 5,
                        "location_ref": "Loc-C",
                        "percent_retention": "0",
                    }
                ],
            }
        )
        explicit_zero.insert()
        explicit_zero.reload()
        assert explicit_zero.lines[0].retention_is_explicit == 1
        assert Decimal(str(explicit_zero.lines[0].percent_retention)) == Decimal("0")


if __name__ == "__main__":
    unittest.main()
