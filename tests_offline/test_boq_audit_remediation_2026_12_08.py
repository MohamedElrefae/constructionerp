"""Offline regression tests for the 2026-12-07 BOQ/WBS S2 audit cluster (BOQ-01..BOQ-06)."""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import sys
import types
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class _AttrDict(dict):
    def __getattr__(self, key):
        if key.startswith("__") and key.endswith("__"):
            raise AttributeError(key)
        return self.get(key)

    def __setattr__(self, key, value):
        self[key] = value


class _ValidationError(Exception):
    pass


class _PermissionError(Exception):
    pass


class _DoesNotExistError(Exception):
    pass


class _QueryTimeoutError(Exception):
    pass


class _QueryDeadlockError(Exception):
    pass


class _CallbackManager:
    def __init__(self):
        self._callbacks = []

    def add(self, fn):
        self._callbacks.append(fn)

    def reset(self):
        self._callbacks.clear()

    def run(self):
        callbacks = list(self._callbacks)
        self._callbacks.clear()
        for fn in callbacks:
            fn()


def _pkg(name: str) -> types.ModuleType:
    mod = types.ModuleType(name)
    mod.__path__ = []
    return mod


def _load_real(name: str, rel_path: str) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _cint(value) -> int:
    try:
        return int(float(value or 0))
    except (TypeError, ValueError):
        return 0


def _flt(value) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _parse_dt(value):
    if isinstance(value, datetime):
        return value
    if not value:
        return None
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ValueError(f"Unparseable datetime: {value!r}")


def _make_frappe_env():
    frappe_mod = _pkg("frappe")
    frappe_mod.ValidationError = _ValidationError
    frappe_mod.PermissionError = _PermissionError
    frappe_mod.DoesNotExistError = _DoesNotExistError
    frappe_mod.QueryTimeoutError = _QueryTimeoutError
    frappe_mod.QueryDeadlockError = _QueryDeadlockError
    frappe_mod.session = types.SimpleNamespace(user="Administrator")
    frappe_mod.local = types.SimpleNamespace(flags=types.SimpleNamespace())
    frappe_mod.flags = types.SimpleNamespace(defer_boq_rollups=False)
    frappe_mod.conf = types.SimpleNamespace(db_name="test_site_db")
    frappe_mod._dict = _AttrDict
    frappe_mod._ = lambda text, *a, **kw: text
    frappe_mod.log_error = lambda *a, **kw: None
    frappe_mod.clear_document_cache = lambda *a, **kw: None
    frappe_mod.generate_hash = lambda length=8: "abcd1234"[:length]
    frappe_mod.get_roles = lambda u=None: ["System Manager"]
    frappe_mod.has_permission = lambda *a, **kw: True

    def _throw(msg, exc=None, **kw):
        raise (exc or _ValidationError)(msg)

    frappe_mod.throw = _throw

    db_mod = types.SimpleNamespace(
        db_type="mariadb",
        exists=lambda *a, **kw: False,
        get_value=lambda *a, **kw: None,
        set_value=lambda *a, **kw: None,
        get_single_value=lambda *a, **kw: 0,
        has_column=lambda *a, **kw: True,
        sql=lambda *a, **kw: [],
        savepoint=lambda *a, **kw: None,
        rollback=lambda *a, **kw: None,
        after_commit=_CallbackManager(),
        after_rollback=_CallbackManager(),
        before_commit=_CallbackManager(),
        type_map={"Float": ("decimal", "21,9"), "Currency": ("decimal", "21,9")},
    )
    frappe_mod.db = db_mod

    utils_mod = _pkg("frappe.utils")
    utils_mod.cint = _cint
    utils_mod.flt = _flt
    utils_mod.nowdate = lambda: "2026-12-08"
    utils_mod.now = lambda: "2026-12-08 10:00:00.000000"
    utils_mod.getdate = lambda v=None: (_parse_dt(v).date() if _parse_dt(v) else None)
    utils_mod.get_datetime = _parse_dt

    model_mod = _pkg("frappe.model")
    doc_mod = _pkg("frappe.model.document")

    class _BaseDocument:
        def __init__(self, *a, **kw):
            self.flags = _AttrDict()
            self._before = None
            self.__onload = _AttrDict()

        def get(self, key, default=None):
            return getattr(self, key, default)

        def set(self, key, value):
            setattr(self, key, value)

        def is_new(self):
            return not bool(getattr(self, "name", None))

        def get_doc_before_save(self):
            return self._before

        def set_onload(self, key, value):
            self.__onload[key] = value

        def get_onload(self, key=None):
            return self.__onload if key is None else self.__onload.get(key)

        def _save(self, *a, **kw):
            if getattr(self, "_on_persist", None):
                self._on_persist()
            if hasattr(self, "on_update"):
                return self.on_update()
            return self

    doc_mod.Document = _BaseDocument
    model_mod.document = doc_mod

    nestedset_mod = _pkg("frappe.utils.nestedset")

    class _NestedSet(_BaseDocument):
        def on_update(self):
            pass

        def on_trash(self):
            pass

    nestedset_mod.NestedSet = _NestedSet
    utils_mod.nestedset = nestedset_mod

    frappe_mod.utils = utils_mod
    frappe_mod.model = model_mod
    frappe_mod.whitelist = lambda *a, **kw: (a[0] if len(a) == 1 and callable(a[0]) else (lambda fn: fn))

    return {
        "frappe": frappe_mod,
        "frappe.utils": utils_mod,
        "frappe.utils.nestedset": nestedset_mod,
        "frappe.model": model_mod,
        "frappe.model.document": doc_mod,
    }


@contextlib.contextmanager
def _isolated(extra: dict[str, types.ModuleType] | None = None):
    saved = sys.modules.copy()
    try:
        base = {
            "construction": _pkg("construction"),
            "construction.api": _pkg("construction.api"),
            "construction.overrides": _pkg("construction.overrides"),
            "construction.services": _pkg("construction.services"),
            "construction.construction": _pkg("construction.construction"),
            "construction.construction.doctype": _pkg("construction.construction.doctype"),
            "construction.construction.doctype.boq_header": _pkg(
                "construction.construction.doctype.boq_header"
            ),
            "construction.construction.doctype.boq_item": _pkg("construction.construction.doctype.boq_item"),
            "construction.construction.doctype.boq_structure": _pkg(
                "construction.construction.doctype.boq_structure"
            ),
            "construction.construction.doctype.variation_order": _pkg(
                "construction.construction.doctype.variation_order"
            ),
            "construction.construction.doctype.boq_quantity_revision": _pkg(
                "construction.construction.doctype.boq_quantity_revision"
            ),
        }
        sys.modules.update(base)
        if extra:
            sys.modules.update(extra)
        yield
    finally:
        for key in list(sys.modules):
            if key not in saved:
                del sys.modules[key]
        sys.modules.update(saved)


class BOQAuditRemediation20261208Tests(unittest.TestCase):
    def _load_boq_item_module(self, fmap):
        boq_op = types.ModuleType("construction.services.boq_operational")
        boq_op.resolve_item_stage_reconciliation = lambda *a, **kw: None
        boq_op.validate_boq_item_stage_distribution = lambda *a, **kw: None
        boq_pricing = types.ModuleType("construction.services.boq_pricing")
        boq_pricing.PERCENT_FIELDS = ()
        boq_pricing.PRICING_RULE = "v2"
        boq_pricing.number = lambda v, *a, **kw: _flt(v)
        boq_pricing.positive_factor = lambda v: _flt(v) or 1.0
        boq_pricing.tender_amounts = lambda *a, **kw: (0.0, 0.0, 0.0, 0.0)
        exec_map = types.ModuleType("construction.services.execution_mapping")
        exec_map.enforce_boq_item_mapping_guard = lambda *a, **kw: None
        exec_map.record_pending_mapping_audit = lambda *a, **kw: None

        extras = {
            **fmap,
            "construction.services.boq_operational": boq_op,
            "construction.services.boq_pricing": boq_pricing,
            "construction.services.execution_mapping": exec_map,
        }
        return extras

    def test_boq_01_system_valuation_fields_guarded_on_boq_item(self):
        fmap = _make_frappe_env()
        frappe_mod = fmap["frappe"]
        frappe_mod.db.get_value = lambda dt, name, field=None, as_dict=False: (
            _AttrDict(is_group=0, boq_header="HDR-1")
            if dt == "BOQ Structure"
            else ("Draft" if dt == "BOQ Header" else None)
        )
        extras = self._load_boq_item_module(fmap)

        with _isolated(extras):
            boq_tx = _load_real(
                "construction.services.boq_transactions", "construction/services/boq_transactions.py"
            )
            boq_tx.lock_boq_header = lambda h, **kw: _AttrDict(name=h, status="Draft")
            boq_item_mod = _load_real(
                "construction.construction.doctype.boq_item.boq_item",
                "construction/construction/doctype/boq_item/boq_item.py",
            )

            class _FakeMeta:
                @staticmethod
                def get_field(fieldname):
                    ft = (
                        "Float"
                        if fieldname
                        in (
                            "original_qty",
                            "current_revised_qty",
                            "current_revised_unit_price",
                            "current_revised_value",
                            "drawing_revised_qty",
                            "stage_plan_variance_qty",
                            "quantity",
                            "contract_unit_price",
                        )
                        else "Data"
                    )
                    return _AttrDict(fieldtype=ft)

                @staticmethod
                def get_label(fieldname):
                    return fieldname

            def _make_item(**overrides):
                doc = boq_item_mod.BOQItem()
                doc.meta = _FakeMeta()
                defaults = {
                    "name": "ITEM-1",
                    "boq_header": "HDR-1",
                    "structure": "STR-LEAF",
                    "quantity": 100.0,
                    "contract_unit_price": 10.0,
                    "factor": 1.0,
                    "original_qty": 0.0,
                    "current_revised_qty": 100.0,
                    "current_revised_unit_price": 10.0,
                    "current_revised_value": 0.0,
                    "current_rate_bands_json": "",
                    "last_quantity_revision": "",
                    "last_scope_revision": "",
                    "pricing_status": "Contract Priced",
                    "budget_status": "Budgeted",
                    "drawing_revised_qty": 0.0,
                    "stage_plan_reconciliation_status": "Not Applicable (Un-Staged)",
                    "stage_plan_variance_qty": 0.0,
                }
                defaults.update(overrides)
                for k, v in defaults.items():
                    setattr(doc, k, v)
                return doc

            # Injecting last_quantity_revision on a new BOQ Item must be rejected
            new_doc = _make_item(name=None, last_quantity_revision="REV-FORGED")
            with self.assertRaises(_ValidationError):
                new_doc.validate_system_valuation_fields()

            # Mutating each protected valuation field on existing item must be rejected
            for fieldname, injected in (
                ("original_qty", 999.0),
                ("current_revised_qty", 500.0),
                ("current_revised_unit_price", 99.0),
                ("current_revised_value", 9999.0),
                ("current_rate_bands_json", '[{"qty": 5}]'),
                ("last_quantity_revision", "REV-FAKE"),
                ("last_scope_revision", "REV-SCOPE"),
                ("pricing_status", "Commercially Approved"),
                ("budget_status", "Budget Pending"),
            ):
                doc = _make_item(**{fieldname: injected})
                doc._before = _make_item()
                with self.assertRaises(_ValidationError, msg=f"{fieldname} should be protected"):
                    doc.validate_system_valuation_fields()

            # Onload transient fields must silently reset to prior DB values without blocking
            doc_onload = _make_item(drawing_revised_qty=250.0, stage_plan_variance_qty=25.0)
            doc_onload._before = _make_item()
            doc_onload.validate_system_valuation_fields()
            self.assertEqual(doc_onload.drawing_revised_qty, 0.0)
            self.assertEqual(doc_onload.stage_plan_variance_qty, 0.0)

            # Controlled service context permits authorized writes on matching item only
            doc_srv = _make_item(pricing_status="Pending Pricing", budget_status="Budget Pending")
            doc_srv._before = _make_item()
            with boq_item_mod.allow_boq_item_valuation_write("ITEM-1"):
                doc_srv.validate_system_valuation_fields()

    def test_boq_02_create_lock_baseline_per_item_and_savepoint_atomic(self):
        fmap = _make_frappe_env()
        frappe_mod = fmap["frappe"]
        set_values = []
        rollbacks = []
        savepoints = []
        inserted_revs = []

        frappe_mod.db.savepoint = lambda sp: savepoints.append(sp)
        frappe_mod.db.rollback = lambda save_point=None, **kw: rollbacks.append(save_point)
        frappe_mod.db.set_value = lambda dt, dn, field, val=None, **kw: set_values.append(
            (dt, dn, field, val)
        )
        frappe_mod.get_doc = lambda payload, *a, **kw: types.SimpleNamespace(
            payload=payload,
            flags=_AttrDict(),
            name=f"OL-{payload['boq_item']}",
            insert=lambda ignore_permissions=False: inserted_revs.append(
                (payload["boq_item"], bool(getattr(payload, "get", lambda *x: None)))
            )
            or None,
        )

        # Normalize get_doc to bind flags attribute cleanly
        class _FakeRevDoc:
            def __init__(self, payload):
                self.payload = payload
                self.flags = _AttrDict()
                self.name = f"OL-{payload['boq_item']}"

            def insert(self, ignore_permissions=False):
                inserted_revs.append(
                    (self.payload["boq_item"], bool(self.flags.get("skip_baseline_projection")))
                )

        frappe_mod.get_doc = lambda payload, *a, **kw: (
            _FakeRevDoc(payload)
            if isinstance(payload, dict) and payload.get("doctype") == "BOQ Quantity Revision"
            else _AttrDict(name="HDR-1", recalculate_structure_rollups=lambda: None)
        )

        boq_op = types.ModuleType("construction.services.boq_operational")
        boq_op.recompute_item_stage_reconciliation = lambda *a, **kw: None
        boq_pricing = types.ModuleType("construction.services.boq_pricing")
        boq_pricing.positive_factor = lambda v: _flt(v) or 1.0
        boq_val = types.ModuleType("construction.services.boq_valuation")
        boq_val.RATE_BASIS_UNCHANGED = "Contract Rate Unchanged"
        boq_val.RATE_BASIS_WHOLE = "Whole Quantity (Retroactive)"
        boq_val.compute_revision_valuation = lambda **kw: {
            "revised_value": _flt(kw["revised_qty"]) * _flt(kw["revised_unit_price"]) * _flt(kw["factor"]),
            "bands_json": "[]",
        }
        feat = types.ModuleType("construction.services.feature_flags")
        feat.is_enabled = lambda *a, **kw: True

        extras = {
            **fmap,
            "construction.services.boq_operational": boq_op,
            "construction.services.boq_pricing": boq_pricing,
            "construction.services.boq_valuation": boq_val,
            "construction.services.feature_flags": feat,
        }

        with _isolated(extras):
            boq_tx = _load_real(
                "construction.services.boq_transactions", "construction/services/boq_transactions.py"
            )
            boq_tx.lock_boq_header = lambda h, **kw: _AttrDict(name=h, status="Locked")
            boq_tx.read_boq_totals = lambda h: (0.0, 0.0, 0.0, 2000.0, 1000.0)
            qr = _load_real(
                "construction.services.quantity_revisions", "construction/services/quantity_revisions.py"
            )

            def _fake_sql(query, values, **kwargs):
                q = " ".join(query.split())
                if "FROM `tabBOQ Item`" in q:
                    return [
                        _AttrDict(
                            name="ITEM-1",
                            structure="STR-1",
                            quantity=100.0,
                            contract_unit_price=10.0,
                            factor=1.0,
                            last_quantity_revision="PRE-REV-1",
                            is_variation_item=0,
                        ),
                        _AttrDict(
                            name="ITEM-2",
                            structure="STR-2",
                            quantity=50.0,
                            contract_unit_price=20.0,
                            factor=1.0,
                            last_quantity_revision="",
                            is_variation_item=0,
                        ),
                        _AttrDict(
                            name="ITEM-VAR",
                            structure="STR-VAR",
                            quantity=10.0,
                            contract_unit_price=30.0,
                            factor=1.0,
                            last_quantity_revision="VO-REV-1",
                            is_variation_item=1,
                        ),
                    ]
                if "revision_type = 'Original Lock'" in q:
                    return []
                if "revision_type != 'Original Lock'" in q:
                    return ["ITEM-1"]
                return []

            qr.current_boq_sql = _fake_sql
            res = qr.create_lock_baseline("HDR-1")
            self.assertEqual(res, {"success": True, "created": 2})
            self.assertEqual(len(savepoints), 1)
            self.assertEqual(rollbacks, [])
            # ITEM-1 kept pre-lock projection; ITEM-2 got full baseline + pointer update; ITEM-VAR skipped
            self.assertEqual(inserted_revs, [("ITEM-1", True), ("ITEM-2", False)])
            item1_updates = [u for u in set_values if u[:2] == ("BOQ Item", "ITEM-1")]
            self.assertEqual(item1_updates, [("BOQ Item", "ITEM-1", {"original_qty": 100.0}, None)])
            item2_pointer_updates = [
                u for u in set_values if u[:3] == ("BOQ Item", "ITEM-2", "last_quantity_revision")
            ]
            self.assertEqual(
                item2_pointer_updates, [("BOQ Item", "ITEM-2", "last_quantity_revision", "OL-ITEM-2")]
            )

            # Failure mid-loop must roll back to the savepoint and propagate
            inserted_revs.clear()
            rollbacks.clear()
            qr.recompute_item_stage_reconciliation = lambda name: (
                (_ for _ in ()).throw(RuntimeError("boom")) if name == "ITEM-2" else None
            )
            with self.assertRaises(RuntimeError):
                qr.create_lock_baseline("HDR-1")
            self.assertEqual(len(rollbacks), 1)

    def test_boq_03_cross_header_structure_and_parent_blocked(self):
        fmap = _make_frappe_env()
        frappe_mod = fmap["frappe"]
        extras = self._load_boq_item_module(fmap)

        with _isolated(extras):
            boq_tx = _load_real(
                "construction.services.boq_transactions", "construction/services/boq_transactions.py"
            )
            boq_tx.lock_boq_header = lambda h, **kw: _AttrDict(name=h, status="Draft")
            boq_tx.lock_boq_structure_tree = lambda **kw: None
            boq_item_mod = _load_real(
                "construction.construction.doctype.boq_item.boq_item",
                "construction/construction/doctype/boq_item/boq_item.py",
            )
            boq_struct_mod = _load_real(
                "construction.construction.doctype.boq_structure.boq_structure",
                "construction/construction/doctype/boq_structure/boq_structure.py",
            )
            boq_perm_mod = _load_real(
                "construction.overrides.boq_permissions", "construction/overrides/boq_permissions.py"
            )

            # Cross-header BOQ Item.structure fails
            frappe_mod.db.get_value = lambda dt, name, field=None, as_dict=False: _AttrDict(
                is_group=0, boq_header="HDR-B"
            )
            item = boq_item_mod.BOQItem()
            item.name = "ITEM-A"
            item.boq_header = "HDR-A"
            item.structure = "STR-LEAF-B"
            with self.assertRaises(_ValidationError):
                item.validate_leaf_only()

            # Cross-header BOQ Structure.parent_structure fails even without before_insert
            frappe_mod.db.get_value = lambda dt, name, field=None, as_dict=False: _AttrDict(
                name=name, is_group=1, boq_header="HDR-B"
            )
            struct = boq_struct_mod.BOQStructure()
            struct.name = "STR-A"
            struct.boq_header = "HDR-A"
            struct.parent_structure = "GRP-B"
            with self.assertRaises(_ValidationError):
                struct.validate_parent_structure()

            # Updating boq_header on existing BOQ Structure fails
            struct_reparent = boq_struct_mod.BOQStructure()
            struct_reparent.name = "STR-A"
            struct_reparent.boq_header = "HDR-B"
            struct_reparent.parent_structure = ""
            struct_reparent._before = _AttrDict(boq_header="HDR-A")
            with self.assertRaises(_ValidationError):
                struct_reparent.validate_parent_structure()

            # _headers collects parent_structure's boq_header too
            frappe_mod.db.get_value = lambda dt, name, field=None, as_dict=False: (
                "HDR-B" if name == "GRP-B" else "HDR-A"
            )
            hdrs = boq_perm_mod._headers(
                _AttrDict(doctype="BOQ Structure", boq_header="HDR-A", parent_structure="GRP-B")
            )
            self.assertEqual(hdrs, {"HDR-A", "HDR-B"})

    def test_boq_04_tree_lock_and_dfs_rebuild_without_rebuild_tree_callers(self):
        # Verify production callers no longer call unserialized frappe.utils.nestedset.rebuild_tree
        for rel in (
            "construction/services/quantity_revisions.py",
            "construction/construction/doctype/variation_order/variation_order.py",
        ):
            tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"), filename=rel)
            called_names = [
                node.func.id
                for node in ast.walk(tree)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            ]
            self.assertNotIn("rebuild_tree", called_names, f"{rel} still calls unserialized rebuild_tree")

        fmap = _make_frappe_env()
        frappe_mod = fmap["frappe"]
        sql_log = []
        updates = {}
        nodes = [
            _AttrDict(name="G1", parent_structure="", lft=0, rgt=0),
            _AttrDict(name="G2", parent_structure="G1", lft=0, rgt=0),
            _AttrDict(name="L1", parent_structure="G1", lft=0, rgt=0),
            _AttrDict(name="L2", parent_structure="G2", lft=0, rgt=0),
        ]

        def _fake_sql(query, values=(), **kwargs):
            sql_log.append((query, values))
            if "SELECT GET_LOCK" in query:
                return [(1,)]
            if "SELECT RELEASE_LOCK" in query:
                return [(1,)]
            if "FROM `tabBOQ Structure`" in query:
                return list(nodes)
            if query.startswith("UPDATE `tabBOQ Structure`"):
                lft, rgt, name = values
                updates[name] = (lft, rgt)
                return []
            return []

        frappe_mod.db.sql = _fake_sql
        with _isolated(fmap):
            boq_tx = _load_real(
                "construction.services.boq_transactions", "construction/services/boq_transactions.py"
            )
            boq_tx.rebuild_boq_structure_tree_locked()
            self.assertEqual(
                updates,
                {
                    "G1": (1, 8),
                    "G2": (2, 5),
                    "L2": (3, 4),
                    "L1": (6, 7),
                },
            )
            self.assertEqual(sum(1 for q, _ in sql_log if "GET_LOCK" in q), 1)
            frappe_mod.db.after_commit.run()
            self.assertEqual(sum(1 for q, _ in sql_log if "RELEASE_LOCK" in q), 1)

            # Lock contention raises QueryTimeoutError cleanly
            frappe_mod.db.sql = lambda query, values=(), **kw: [(0,)] if "GET_LOCK" in query else []
            with self.assertRaises(_QueryTimeoutError):
                boq_tx.lock_boq_structure_tree(timeout=1)

    def test_boq_05_vo_engineer_approval_freezes_creation_and_reference_fields(self):
        fmap = _make_frappe_env()
        scope_stub = types.ModuleType("construction.api.scope_context_api")
        scope_stub.get_user_scope_context = lambda *a, **kw: None
        extras = {**fmap, "construction.api.scope_context_api": scope_stub}

        with _isolated(extras):
            vo_mod = _load_real(
                "construction.construction.doctype.variation_order.variation_order",
                "construction/construction/doctype/variation_order/variation_order.py",
            )

            def _make_line(**overrides):
                base = {
                    "name": "VOL-1",
                    "line_type": "New Item",
                    "boq_structure": "GRP-1",
                    "boq_item": "",
                    "wbs_code": "01.VO-001-01",
                    "title": "New Slab Concrete",
                    "unit": "m3",
                    "revised_qty": 10.0,
                    "revised_unit_price": 200.0,
                    "rate_application_basis": "Whole Quantity (Retroactive)",
                    "rate_threshold_qty": 0.0,
                    "effective_qty": 0.0,
                    "rate_change_justification": "Agreed variation",
                    "owner_page": "P1",
                    "owner_ref_no": "REF-1",
                    "owner_file_ref": "FILE-1",
                    "notes": "Initial",
                }
                base.update(overrides)
                return _AttrDict(base)

            for fieldname, mutated in (
                ("boq_structure", "GRP-2"),
                ("wbs_code", "02.VO-001-01"),
                ("title", "Altered Title"),
                ("unit", "kg"),
                ("rate_change_justification", "Altered justification"),
                ("owner_page", "P9"),
                ("owner_ref_no", "REF-9"),
                ("owner_file_ref", "FILE-9"),
                ("notes", "Changed note"),
            ):
                vo = vo_mod.VariationOrder()
                vo.name = "VO-1"
                vo.lines = [_make_line(**{fieldname: mutated})]
                vo._before = _AttrDict(lines=[_make_line()])
                with self.assertRaises(_ValidationError, msg=f"VO field {fieldname} should be frozen"):
                    vo._validate_no_line_changes_after_approval()

    def test_boq_06_stale_draft_blocked_after_newer_rate_only_approval(self):
        fmap = _make_frappe_env()
        boq_op = types.ModuleType("construction.services.boq_operational")
        boq_op.recompute_item_stage_reconciliation = lambda *a, **kw: None
        boq_pricing = types.ModuleType("construction.services.boq_pricing")
        boq_pricing.number = lambda v, *a, **kw: _flt(v)
        boq_pricing.positive_factor = lambda v: _flt(v) or 1.0
        boq_val = types.ModuleType("construction.services.boq_valuation")
        boq_val.RATE_BASIS_UNCHANGED = "Contract Rate Unchanged"
        boq_val.RATE_BASIS_WHOLE = "Whole Quantity (Retroactive)"
        boq_val.compute_revision_valuation = lambda **kw: {
            "financial_rule_version": "quantity-value-bands/v2",
            "bands_json": "[]",
            "previous_value": _flt(kw["previous_qty"]) * _flt(kw["contract_unit_price"]),
            "revised_value": _flt(kw["revised_qty"]) * _flt(kw["revised_unit_price"]),
            "delta_value": 0.0,
        }
        feat = types.ModuleType("construction.services.feature_flags")
        feat.is_enabled = lambda *a, **kw: True

        extras = {
            **fmap,
            "construction.services.boq_operational": boq_op,
            "construction.services.boq_pricing": boq_pricing,
            "construction.services.boq_valuation": boq_val,
            "construction.services.feature_flags": feat,
        }

        with _isolated(extras):
            boq_tx = _load_real(
                "construction.services.boq_transactions", "construction/services/boq_transactions.py"
            )
            boq_tx.lock_boq_header = lambda h, **kw: _AttrDict(name=h, status="Locked")
            boq_tx.lock_boq_item_header = lambda item: "HDR-1"
            boq_tx.read_boq_totals = lambda h: (0.0, 0.0, 0.0, 1500.0, 800.0)
            qr = _load_real(
                "construction.services.quantity_revisions", "construction/services/quantity_revisions.py"
            )
            bqr = _load_real(
                "construction.construction.doctype.boq_quantity_revision.boq_quantity_revision",
                "construction/construction/doctype/boq_quantity_revision/boq_quantity_revision.py",
            )

            # Controller check: stale Draft rev_old blocked after newer rate-only rev_rate
            fmap["frappe"].get_doc = lambda dt, name=None, **kw: _AttrDict(
                name="ITEM-1",
                boq_header="HDR-1",
                structure="STR-1",
                quantity=100.0,
                original_qty=100.0,
                current_revised_qty=100.0,  # unchanged by rate-only rev_rate!
                contract_unit_price=10.0,
                current_revised_unit_price=15.0,
                factor=1.0,
                last_quantity_revision="REV-RATE",
                is_variation_item=0,
                current_rate_bands_json="[]",
            )
            bqr.current_boq_sql = lambda q, vals, **kw: (
                [
                    _AttrDict(
                        name="REV-RATE",
                        eff_date="2026-12-08",
                        scope_ts="2026-12-08 10:05:00",
                        creation="2026-12-08 10:04:00",
                    )
                ]
                if "tabBOQ Quantity Revision`" in q and "name != %s" in q
                else []
            )
            fmap["frappe"].db.get_value = lambda dt, name, fields=None, as_dict=False: (
                _AttrDict(contract_mode="Private Fixed BOQ", rate_change_threshold_pct=25.0)
                if dt == "BOQ Header"
                else _AttrDict(
                    name="REV-RATE",
                    revision_type="Rate Change Only",
                    approved_on="2026-12-08 10:05:00",
                    creation="2026-12-08 10:04:00",
                )
                if dt == "BOQ Quantity Revision"
                else None
            )

            rev_old = bqr.BOQQuantityRevision()
            rev_old.meta = types.SimpleNamespace(get_label=lambda f: f, get_field=lambda f: None)
            rev_old.name = "REV-OLD"
            rev_old.boq_header = "HDR-1"
            rev_old.boq_structure = "STR-1"
            rev_old.boq_item = "ITEM-1"
            rev_old.variation_order = None
            rev_old.revision_source_type = "Standalone Correction"
            rev_old.revision_date = "2026-12-08"
            rev_old.effective_date = "2026-12-08"
            rev_old.revision_type = "Increase Within 25%"
            rev_old.scope_status = "Draft"
            rev_old.status = "Approved"
            rev_old.previous_qty = 100.0
            rev_old.revised_qty = 120.0
            rev_old.contract_unit_price = 10.0
            rev_old.revised_unit_price = 10.0
            rev_old.approved_by = None
            rev_old.approved_on = None
            rev_old._before = _AttrDict(
                status="Draft",
                scope_status="Draft",
                revision_date="2026-12-08",
                effective_date="2026-12-08",
                creation="2026-12-08 10:00:00",
                contract_unit_price=10.0,
            )

            with self.assertRaises(_ValidationError):
                rev_old.validate_new_revision_context()

            # Service defense-in-depth check in apply_approved_revision also blocks replaying REV-OLD
            def _apply_sql(query, vals, **kw):
                if (
                    "FROM `tabBOQ Quantity Revision` WHERE name = %s FOR UPDATE" in query
                    and vals == "REV-OLD"
                ):
                    return [
                        _AttrDict(
                            status="Approved",
                            boq_item="ITEM-1",
                            boq_header="HDR-1",
                            revised_qty=120.0,
                            revised_unit_price=10.0,
                            revised_value=1200.0,
                            revision_type="Increase Within 25%",
                            approved_on="2026-12-08 10:06:00",
                            creation="2026-12-08 10:00:00",
                        )
                    ]
                if "SELECT last_quantity_revision FROM `tabBOQ Item`" in query:
                    return [("REV-RATE",)]
                if "SELECT name, revision_type, approved_on, creation" in query:
                    return [
                        _AttrDict(
                            name="REV-RATE",
                            revision_type="Rate Change Only",
                            approved_on="2026-12-08 10:05:00",
                            creation="2026-12-08 10:04:00",
                        )
                    ]
                return []

            qr.current_boq_sql = _apply_sql
            with self.assertRaises(_ValidationError):
                qr._project_new_approval(rev_old)

    def test_finding_1_empty_or_variation_only_boq_cannot_lock(self):
        fmap = _make_frappe_env()
        frappe_mod = fmap["frappe"]
        set_values = []
        frappe_mod.db.set_value = lambda dt, dn, field, val=None, **kw: set_values.append(
            (dt, dn, field, val)
        )

        boq_op = types.ModuleType("construction.services.boq_operational")
        boq_op.recompute_item_stage_reconciliation = lambda *a, **kw: None
        boq_pricing = types.ModuleType("construction.services.boq_pricing")
        boq_pricing.positive_factor = lambda v: _flt(v) or 1.0
        boq_val = types.ModuleType("construction.services.boq_valuation")
        boq_val.RATE_BASIS_UNCHANGED = "Contract Rate Unchanged"
        boq_val.RATE_BASIS_WHOLE = "Whole Quantity (Retroactive)"
        boq_val.compute_revision_valuation = lambda **kw: {"revised_value": 0.0, "bands_json": "[]"}
        feat = types.ModuleType("construction.services.feature_flags")
        feat.is_enabled = lambda *a, **kw: True
        exec_map = types.ModuleType("construction.services.execution_mapping")
        exec_map.enforce_boq_header_project_change_guard = lambda *a, **kw: None
        scope_api = types.ModuleType("construction.api.scope_context_api")
        scope_api.get_user_scope_context = lambda *a, **kw: None

        extras = {
            **fmap,
            "construction.services.boq_operational": boq_op,
            "construction.services.boq_pricing": boq_pricing,
            "construction.services.boq_valuation": boq_val,
            "construction.services.feature_flags": feat,
            "construction.services.execution_mapping": exec_map,
            "construction.api.scope_context_api": scope_api,
        }

        with _isolated(extras):
            boq_tx = _load_real(
                "construction.services.boq_transactions", "construction/services/boq_transactions.py"
            )
            boq_tx.lock_boq_header = lambda h, **kw: _AttrDict(name=h, status="Frozen")
            boq_tx.read_boq_totals = lambda h: (0.0, 0.0, 0.0, 0.0, 0.0)
            qr = _load_real(
                "construction.services.quantity_revisions", "construction/services/quantity_revisions.py"
            )
            hdr_mod = _load_real(
                "construction.construction.doctype.boq_header.boq_header",
                "construction/construction/doctype/boq_header/boq_header.py",
            )

            # Empty header and variation-only header both return success: False from create_lock_baseline
            qr.current_boq_sql = lambda q, vals, **kw: []
            self.assertEqual(qr.create_lock_baseline("HDR-EMPTY")["success"], False)

            qr.current_boq_sql = lambda q, vals, **kw: (
                [_AttrDict(name="VAR-1", structure="STR-V", is_variation_item=1)]
                if "FROM `tabBOQ Item`" in q
                else []
            )
            self.assertEqual(qr.create_lock_baseline("HDR-VAR-ONLY")["success"], False)

            # BOQHeader.validate_status_transition rejects Frozen -> Locked with 0 contract items
            frappe_mod.db.has_column = lambda dt, col: dt == "BOQ Item" and col == "is_variation_item"
            hdr_mod.current_boq_sql = lambda q, vals, **kw: []
            hdr = hdr_mod.BOQHeader()
            hdr.name = "HDR-EMPTY"
            hdr.status = "Locked"
            hdr._before = _AttrDict(status="Frozen")
            hdr.db_set = lambda field, val, update_modified=False: set_values.append(
                ("BOQ Header", hdr.name, field, val)
            )
            with self.assertRaises(_ValidationError):
                hdr.validate_status_transition()

            # BOQHeader.on_update checks baseline result before stamping lock metadata and reverts status on failure
            qr.create_lock_baseline = lambda h: {
                "success": False,
                "message": "No BOQ Items found",
                "created": 0,
            }
            with self.assertRaises(_ValidationError):
                hdr.on_update()
            self.assertEqual(hdr.status, "Frozen")
            self.assertIn(("BOQ Header", "HDR-EMPTY", "status", "Frozen"), set_values)
            self.assertFalse(any(call[2] in ("locked_by", "locked_date") for call in set_values))

    def test_finding_1_lock_savepoint_rolls_back_on_baseline_exception(self):
        fmap = _make_frappe_env()
        frappe_mod = fmap["frappe"]
        savepoints = []
        rollbacks = []
        persisted = []
        set_values = []
        frappe_mod.db.savepoint = lambda sp: savepoints.append(sp)
        frappe_mod.db.rollback = lambda save_point=None, **kw: rollbacks.append(save_point)
        frappe_mod.db.set_value = lambda dt, dn, field, val=None, **kw: set_values.append(
            (dt, dn, field, val)
        )

        boq_op = types.ModuleType("construction.services.boq_operational")
        boq_op.recompute_item_stage_reconciliation = lambda *a, **kw: None
        boq_pricing = types.ModuleType("construction.services.boq_pricing")
        boq_pricing.positive_factor = lambda v: _flt(v) or 1.0
        boq_val = types.ModuleType("construction.services.boq_valuation")
        boq_val.RATE_BASIS_UNCHANGED = "Contract Rate Unchanged"
        boq_val.RATE_BASIS_WHOLE = "Whole Quantity (Retroactive)"
        boq_val.compute_revision_valuation = lambda **kw: {"revised_value": 0.0, "bands_json": "[]"}
        feat = types.ModuleType("construction.services.feature_flags")
        feat.is_enabled = lambda *a, **kw: True
        exec_map = types.ModuleType("construction.services.execution_mapping")
        exec_map.enforce_boq_header_project_change_guard = lambda *a, **kw: None
        scope_api = types.ModuleType("construction.api.scope_context_api")
        scope_api.get_user_scope_context = lambda *a, **kw: None

        extras = {
            **fmap,
            "construction.services.boq_operational": boq_op,
            "construction.services.boq_pricing": boq_pricing,
            "construction.services.boq_valuation": boq_val,
            "construction.services.feature_flags": feat,
            "construction.services.execution_mapping": exec_map,
            "construction.api.scope_context_api": scope_api,
        }

        with _isolated(extras):
            boq_tx = _load_real(
                "construction.services.boq_transactions", "construction/services/boq_transactions.py"
            )
            boq_tx.lock_boq_header = lambda h, **kw: _AttrDict(name=h, status="Frozen")
            boq_tx.read_boq_totals = lambda h: (0.0, 0.0, 0.0, 0.0, 0.0)
            qr = _load_real(
                "construction.services.quantity_revisions", "construction/services/quantity_revisions.py"
            )
            hdr_mod = _load_real(
                "construction.construction.doctype.boq_header.boq_header",
                "construction/construction/doctype/boq_header/boq_header.py",
            )

            def _raise_baseline(header_name):
                raise RuntimeError("forced revision insert failure")

            qr.create_lock_baseline = _raise_baseline

            hdr = hdr_mod.BOQHeader()
            hdr.name = "HDR-ATOMIC"
            hdr.status = "Locked"
            hdr.locked_by = None
            hdr.locked_date = None
            hdr._before = _AttrDict(
                status="Frozen",
                locked_by=None,
                locked_date=None,
                modified="2026-12-08 09:00:00",
            )
            hdr._on_persist = lambda: persisted.append(hdr.status)
            hdr.db_set = lambda field, val, update_modified=False: set_values.append(
                ("BOQ Header", hdr.name, field, val)
            )

            with self.assertRaisesRegex(RuntimeError, "forced revision insert failure"):
                hdr._save()

            self.assertEqual(persisted, ["Locked"])
            self.assertEqual(savepoints, ["boq_header_lock_abcd1234"])
            self.assertEqual(rollbacks, ["boq_header_lock_abcd1234"])
            self.assertEqual(hdr.status, "Frozen")
            self.assertIsNone(hdr.locked_by)
            self.assertIsNone(hdr.locked_date)
            self.assertIn(("BOQ Header", "HDR-ATOMIC", "status", "Frozen"), set_values)
            self.assertFalse(any(call[2] in ("locked_by", "locked_date") for call in set_values))

    def test_finding_2_desk_onload_scope_revision_keeps_stored_pointer_separate(self):
        fmap = _make_frappe_env()
        frappe_mod = fmap["frappe"]
        frappe_mod.db.get_value = lambda dt, name, field=None, as_dict=False: (
            _AttrDict(is_group=0, boq_header="HDR-1")
            if dt == "BOQ Structure"
            else ("Pricing" if dt == "BOQ Header" else None)
        )
        extras = self._load_boq_item_module(fmap)
        feat = types.ModuleType("construction.services.feature_flags")
        feat.is_enabled = lambda *a, **kw: True
        extras["construction.services.feature_flags"] = feat
        extras["construction.services.boq_operational"].resolve_item_stage_reconciliation = (
            lambda item_name, **kw: {
                "boq_item": item_name,
                "as_of_date": "2026-12-08",
                "status": "Unallocated Surplus",
                "variance": 25.0,
                "allocated_qty": 100.0,
                "active_stages": 1,
                "last_scope_revision": "REV-EFFECTIVE",
                "drawing_revised_qty": 125.0,
                "target_qty": 125.0,
            }
        )

        with _isolated(extras):
            boq_tx = _load_real(
                "construction.services.boq_transactions", "construction/services/boq_transactions.py"
            )
            boq_tx.lock_boq_header = lambda h, **kw: _AttrDict(name=h, status="Pricing")
            boq_item_mod = _load_real(
                "construction.construction.doctype.boq_item.boq_item",
                "construction/construction/doctype/boq_item/boq_item.py",
            )

            class _FakeMeta:
                @staticmethod
                def has_field(fieldname):
                    return True

                @staticmethod
                def get_field(fieldname):
                    ft = (
                        "Float" if fieldname in ("drawing_revised_qty", "stage_plan_variance_qty") else "Data"
                    )
                    return _AttrDict(fieldtype=ft)

                @staticmethod
                def get_label(fieldname):
                    return fieldname

            def _make_loaded():
                doc = boq_item_mod.BOQItem()
                doc.meta = _FakeMeta()
                doc.name = "ITEM-1"
                doc.boq_header = "HDR-1"
                doc.structure = "STR-LEAF"
                doc.owner_ref_no = "REF-1"
                doc.original_qty = 100.0
                doc.current_revised_qty = 100.0
                doc.current_revised_unit_price = 10.0
                doc.current_revised_value = 1000.0
                doc.current_rate_bands_json = ""
                doc.last_quantity_revision = ""
                doc.last_scope_revision = ""
                doc.pricing_status = "Contract Priced"
                doc.budget_status = "Budgeted"
                doc.drawing_revised_qty = 0.0
                doc.stage_plan_reconciliation_status = "Not Applicable (Un-Staged)"
                doc.stage_plan_variance_qty = 0.0
                doc._before = _AttrDict(
                    original_qty=100.0,
                    current_revised_qty=100.0,
                    current_revised_unit_price=10.0,
                    current_revised_value=1000.0,
                    current_rate_bands_json="",
                    last_quantity_revision="",
                    last_scope_revision="",
                    pricing_status="Contract Priced",
                    budget_status="Budgeted",
                    drawing_revised_qty=0.0,
                    stage_plan_reconciliation_status="Not Applicable (Un-Staged)",
                    stage_plan_variance_qty=0.0,
                )
                return doc

            doc = _make_loaded()
            doc.onload()
            self.assertEqual(doc.get_onload("planning_state")["last_scope_revision"], "REV-EFFECTIVE")
            self.assertEqual(doc.last_scope_revision, "")

            # Legitimate Desk edit on unrelated field succeeds without triggering valuation guard
            doc.owner_ref_no = "REF-UPDATED"
            doc.validate_system_valuation_fields()
            self.assertEqual(doc.drawing_revised_qty, 0.0)
            self.assertEqual(doc.last_scope_revision, "")

            # Direct mutation to last_scope_revision remains blocked
            doc.last_scope_revision = "REV-EFFECTIVE"
            with self.assertRaises(_ValidationError):
                doc.validate_system_valuation_fields()

    def test_finding_3_tree_rebuild_rejects_missing_parent_cycles_and_cross_header(self):
        fmap = _make_frappe_env()
        frappe_mod = fmap["frappe"]
        scenarios = (
            (
                "missing parent",
                [
                    _AttrDict(name="S-MISSING", boq_header="HDR-1", parent_structure="G-GONE", lft=0, rgt=0),
                ],
                ("S-MISSING", "G-GONE"),
            ),
            (
                "self cycle",
                [
                    _AttrDict(name="S-SELF", boq_header="HDR-1", parent_structure="S-SELF", lft=0, rgt=0),
                ],
                ("S-SELF",),
            ),
            (
                "multi-node cycle with descendant",
                [
                    _AttrDict(name="N-A", boq_header="HDR-1", parent_structure="N-B", lft=0, rgt=0),
                    _AttrDict(name="N-B", boq_header="HDR-1", parent_structure="N-A", lft=0, rgt=0),
                    _AttrDict(name="N-C", boq_header="HDR-1", parent_structure="N-A", lft=0, rgt=0),
                ],
                ("N-A", "N-B", "N-C"),
            ),
            (
                "cross-header parent",
                [
                    _AttrDict(name="G-B", boq_header="HDR-B", parent_structure="", lft=0, rgt=0),
                    _AttrDict(name="S-A", boq_header="HDR-A", parent_structure="G-B", lft=0, rgt=0),
                ],
                ("S-A", "G-B"),
            ),
        )

        for label, bad_nodes, expected_names in scenarios:
            updates = []
            logged = []

            def _fake_sql(query, values=(), **kwargs):
                if "SELECT GET_LOCK" in query or "SELECT RELEASE_LOCK" in query:
                    return [(1,)]
                if "FROM `tabBOQ Structure`" in query:
                    return list(bad_nodes)
                if query.startswith("UPDATE `tabBOQ Structure`"):
                    updates.append((query, values))
                return []

            frappe_mod.db.sql = _fake_sql
            frappe_mod.log_error = lambda *a, **kw: logged.append((a, kw))
            with _isolated(fmap):
                boq_tx = _load_real(
                    "construction.services.boq_transactions", "construction/services/boq_transactions.py"
                )
                frappe_mod.session.user = "project.a@example.com"
                with self.assertRaises(_ValidationError, msg=label) as ctx:
                    boq_tx.rebuild_boq_structure_tree_locked()
                msg = str(ctx.exception)
                self.assertIn("Invalid BOQ Structure Tree", msg)
                for hidden_token in (*expected_names, "HDR-1", "HDR-A", "HDR-B"):
                    self.assertNotIn(
                        hidden_token, msg, f"{label}: leaked node/header {hidden_token} in {msg}"
                    )
                self.assertEqual(updates, [], f"{label}: rebuild wrote bounds despite invalid graph")
                self.assertTrue(logged, f"{label}: expected generic error log entry")
                log_blob = f"{logged[-1][0]} {logged[-1][1]}"
                self.assertIn("diagnose_boq_structure_tree", log_blob)
                self.assertIn("issues=", log_blob)
                for hidden_token in (*expected_names, "HDR-1", "HDR-A", "HDR-B"):
                    self.assertNotIn(
                        hidden_token,
                        log_blob,
                        f"{label}: leaked node/header {hidden_token} in error log {log_blob}",
                    )

                with self.assertRaises(_PermissionError, msg=label):
                    boq_tx.diagnose_boq_structure_tree()

                frappe_mod.session.user = "sysmgr@example.com"
                frappe_mod.get_roles = lambda u=None: ["System Manager"]
                with self.assertRaises(_PermissionError, msg=f"{label} (System Manager)"):
                    boq_tx.diagnose_boq_structure_tree()

                frappe_mod.session.user = "Administrator"
                diag = boq_tx.diagnose_boq_structure_tree()
                self.assertFalse(diag["healthy"], label)
                self.assertGreaterEqual(diag["issue_count"], 1)
                details = "; ".join(item["detail"] for item in diag["issues"])
                for expected_name in expected_names:
                    self.assertIn(
                        expected_name, details, f"{label}: missing node {expected_name} in {details}"
                    )


if __name__ == "__main__":
    unittest.main()
