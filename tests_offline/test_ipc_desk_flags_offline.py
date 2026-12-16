"""Offline tests for the read-only ``construction.api.ipc_api.get_ipc_feature_flags`` endpoint."""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_ipc_api_with_stubs(
    flags: dict[str, bool], *, active_user: str = "qs@example.test", allow: bool = True
):
    saved_modules: dict[str, types.ModuleType | None] = {}
    stub_names = (
        "frappe",
        "construction",
        "construction.services",
        "construction.services.feature_flags",
        "construction.services.ipc_handoff",
        "construction.services.ipc_invoice_bridge",
        "construction.services.ipc_print",
        "construction.services.ipc_service",
    )
    for name in stub_names:
        saved_modules[name] = sys.modules.get(name)

    class _PermissionError(Exception):
        pass

    class _ValidationError(Exception):
        pass

    frappe_mod = types.ModuleType("frappe")
    frappe_mod.PermissionError = _PermissionError
    frappe_mod.ValidationError = _ValidationError
    frappe_mod._ = lambda msg: msg
    frappe_mod.whitelist = lambda *args, **kwargs: (lambda fn: fn)
    frappe_mod.session = types.SimpleNamespace(user=active_user)
    frappe_mod.throw = lambda msg, exc=Exception: (_ for _ in ()).throw(exc(msg))

    construction_mod = types.ModuleType("construction")
    services_mod = types.ModuleType("construction.services")
    ff_mod = types.ModuleType("construction.services.feature_flags")
    ff_mod.is_enabled = lambda flag_name: bool(flags.get(flag_name, False))

    ipc_service_mod = types.ModuleType("construction.services.ipc_service")

    def _enforce_authenticated_active_user():
        if not allow or active_user in ("", "Guest", None):
            raise _PermissionError("Not permitted")
        return active_user

    ipc_service_mod._enforce_authenticated_active_user = _enforce_authenticated_active_user

    sys.modules["frappe"] = frappe_mod
    sys.modules["construction"] = construction_mod
    sys.modules["construction.services"] = services_mod
    sys.modules["construction.services.feature_flags"] = ff_mod
    sys.modules["construction.services.ipc_handoff"] = types.ModuleType("construction.services.ipc_handoff")
    sys.modules["construction.services.ipc_invoice_bridge"] = types.ModuleType(
        "construction.services.ipc_invoice_bridge"
    )
    sys.modules["construction.services.ipc_print"] = types.ModuleType("construction.services.ipc_print")
    sys.modules["construction.services.ipc_service"] = ipc_service_mod

    spec = importlib.util.spec_from_file_location(
        "ipc_api_under_test", ROOT / "construction" / "api" / "ipc_api.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    def cleanup():
        for name, old in saved_modules.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old

    return mod, cleanup, _PermissionError


class TestIPCFeatureFlagsEndpoint(unittest.TestCase):
    def test_returns_only_ipc_and_pm_flags_for_active_user(self):
        flags = {
            "enable_ipc_certification": True,
            "enable_progress_measurement_ledger": False,
            "enable_project_locations": True,
        }
        mod, cleanup, _perm_err = _load_ipc_api_with_stubs(flags)
        try:
            res = mod.get_ipc_feature_flags()
            self.assertEqual(
                res,
                {
                    "enable_ipc_certification": True,
                    "enable_progress_measurement_ledger": False,
                },
            )
            self.assertNotIn("enable_project_locations", res)
        finally:
            cleanup()

    def test_project_locations_toggle_does_not_alter_ipc_flags(self):
        flags_off = {
            "enable_ipc_certification": True,
            "enable_progress_measurement_ledger": True,
            "enable_project_locations": False,
        }
        mod, cleanup, _perm_err = _load_ipc_api_with_stubs(flags_off)
        try:
            self.assertEqual(
                mod.get_ipc_feature_flags(),
                {
                    "enable_ipc_certification": True,
                    "enable_progress_measurement_ledger": True,
                },
            )
        finally:
            cleanup()

    def test_rejects_guest_or_inactive_user(self):
        mod, cleanup, perm_err = _load_ipc_api_with_stubs(
            {"enable_ipc_certification": True}, active_user="Guest", allow=False
        )
        try:
            with self.assertRaises(perm_err):
                mod.get_ipc_feature_flags()
        finally:
            cleanup()


if __name__ == "__main__":
    unittest.main()
