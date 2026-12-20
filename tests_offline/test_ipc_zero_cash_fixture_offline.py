"""Focused isolated tests for the Slice 2D zero-cash account-profile fixture guard.

Loads only the fixture validator and helper from the live test module source so no
Frappe, ERPNext, or site runtime is imported or touched.
"""

from __future__ import annotations

import ast
import copy
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE_PATH = ROOT / "construction" / "tests" / "test_ipc_slice_2d.py"
SOURCE = SOURCE_PATH.read_text(encoding="utf-8")


def _load_fixture_helpers(frappe_stub):
    tree = ast.parse(SOURCE)
    validator = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_assert_zero_cash_profile_compatible"
    )
    live_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "TestIPCSlice2DZeroCashJournalLive"
    )
    helper = next(
        node
        for node in live_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_ensure_zero_cash_account_profile"
    )
    module = ast.Module(body=[validator, helper], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = {"frappe": frappe_stub, "__name__": "zero_cash_fixture_helpers"}
    exec(compile(module, str(SOURCE_PATH), "exec"), namespace)
    return (
        namespace["_assert_zero_cash_profile_compatible"],
        namespace["_ensure_zero_cash_account_profile"],
    )


class _ReadOnlyProfile:
    def __init__(self, *, company_currency="EGP", accounts):
        self.company_currency = company_currency
        self.accounts = accounts

    def get(self, key):
        return getattr(self, key, None)

    def save(self, *args, **kwargs):
        raise AssertionError("the zero-cash fixture must not modify an existing profile")

    def insert(self, *args, **kwargs):
        raise AssertionError("the zero-cash fixture must not replace an existing profile")


class _FakeFrappe:
    def __init__(self, *, existing_profile=None, profile_doc=None, account=None, company_currency="EGP"):
        self.existing_profile = existing_profile
        self.profile_doc = profile_doc
        self.account = account
        self.company_currency = company_currency
        self.calls = []

    def get_doc(self, doctype, name=None):
        self.calls.append(("get_doc", doctype, name))
        if doctype == "IPC Financial Account Profile" and name:
            return self.profile_doc
        raise AssertionError(f"unexpected get_doc({doctype!r}, {name!r})")

    @property
    def db(self):
        return self

    def get_value(self, doctype, filters, fieldname, as_dict=False):
        self.calls.append(("get_value", doctype, filters, fieldname))
        if doctype == "Company":
            if fieldname == "default_currency":
                return self.company_currency
            if fieldname == "abbr":
                return "SYN"
            raise AssertionError(f"unexpected Company field {fieldname!r}")
        if doctype == "IPC Financial Account Profile":
            return self.existing_profile
        if doctype == "Account":
            return self.account if as_dict else (self.account or {}).get(fieldname)
        raise AssertionError(f"unexpected get_value doctype {doctype!r}")

    def exists(self, doctype, name):
        self.calls.append(("exists", doctype, name))
        raise AssertionError(f"unexpected exists({doctype!r}, {name!r})")

    def set_user(self, user):
        self.calls.append(("set_user", user))
        raise AssertionError("the zero-cash fixture must not switch users for an existing profile")


class _HelperHost:
    company = "SYNTHETIC-CO"

    def _ensure_zero_cash_account_profile(self, finance_user):
        return self._helper(finance_user)


def _bind_helper(frappe_stub):
    _, helper = _load_fixture_helpers(frappe_stub)
    host = _HelperHost()
    host._helper = lambda finance_user: helper(host, finance_user)
    return host


class TestZeroCashProfileFixtureGuard(unittest.TestCase):
    def test_matching_existing_profile_is_reused_without_mutation(self):
        frappe_stub = _FakeFrappe(
            existing_profile="PROFILE-1",
            profile_doc=_ReadOnlyProfile(
                company_currency="EGP",
                accounts=[{"component_type": "Initial Retention", "account": "Retention-EGP"}],
            ),
            account={
                "name": "Retention-EGP",
                "company": "SYNTHETIC-CO",
                "account_currency": "EGP",
                "account_type": "Asset",
                "is_group": 0,
            },
        )
        host = _bind_helper(frappe_stub)
        snapshot = copy.deepcopy(frappe_stub.profile_doc.accounts)
        self.assertEqual(host._ensure_zero_cash_account_profile("fin@example.com"), "PROFILE-1")
        self.assertEqual(frappe_stub.profile_doc.accounts, snapshot)
        self.assertNotIn(("set_user", "fin@example.com"), frappe_stub.calls)
        self.assertFalse(any(call[0] == "exists" for call in frappe_stub.calls))

    def test_incompatible_profile_currency_fails_with_clear_diagnostic(self):
        frappe_stub = _FakeFrappe(
            existing_profile="PROFILE-USD",
            profile_doc=_ReadOnlyProfile(
                company_currency="USD",
                accounts=[{"component_type": "Initial Retention", "account": "Retention-USD"}],
            ),
            account={
                "name": "Retention-USD",
                "company": "SYNTHETIC-CO",
                "account_currency": "USD",
                "account_type": "Asset",
                "is_group": 0,
            },
        )
        host = _bind_helper(frappe_stub)
        with self.assertRaisesRegex(
            AssertionError,
            r"PROFILE-USD.*SYNTHETIC-CO.*Company Currency 'USD'.*expected 'EGP'",
        ):
            host._ensure_zero_cash_account_profile("fin@example.com")
        self.assertNotIn(("set_user", "fin@example.com"), frappe_stub.calls)

    def test_missing_initial_retention_mapping_fails_with_clear_diagnostic(self):
        frappe_stub = _FakeFrappe(
            existing_profile="PROFILE-NO-RETENTION",
            profile_doc=_ReadOnlyProfile(
                company_currency="EGP",
                accounts=[{"component_type": "Final Retention", "account": "Retention-EGP"}],
            ),
        )
        host = _bind_helper(frappe_stub)
        with self.assertRaisesRegex(
            AssertionError,
            r"PROFILE-NO-RETENTION.*SYNTHETIC-CO.*does not map required component\(s\) "
            r"'Initial Retention'.*mapped components: Final Retention",
        ):
            host._ensure_zero_cash_account_profile("fin@example.com")
        self.assertNotIn(("set_user", "fin@example.com"), frappe_stub.calls)

    def test_mapped_account_currency_mismatch_fails_with_clear_diagnostic(self):
        frappe_stub = _FakeFrappe(
            existing_profile="PROFILE-WRONG-ACCOUNT-FX",
            profile_doc=_ReadOnlyProfile(
                company_currency="EGP",
                accounts=[{"component_type": "Initial Retention", "account": "Retention-USD"}],
            ),
            account={
                "name": "Retention-USD",
                "company": "SYNTHETIC-CO",
                "account_currency": "USD",
                "account_type": "Asset",
                "is_group": 0,
            },
        )
        host = _bind_helper(frappe_stub)
        with self.assertRaisesRegex(
            AssertionError,
            r"PROFILE-WRONG-ACCOUNT-FX.*Retention-USD.*currency 'USD'.*expected 'EGP'",
        ):
            host._ensure_zero_cash_account_profile("fin@example.com")
        self.assertNotIn(("set_user", "fin@example.com"), frappe_stub.calls)

    def test_missing_or_unsafe_mapped_account_fails_with_clear_diagnostic(self):
        cases = (
            (
                None,
                r"PROFILE-ACCOUNT.*maps required component\(s\) 'Initial Retention' to a missing Account",
            ),
            (
                {
                    "name": "Retention-OTHER",
                    "company": "OTHER-CO",
                    "account_currency": "EGP",
                    "account_type": "Asset",
                    "is_group": 0,
                },
                r"PROFILE-ACCOUNT.*Retention-OTHER.*belonging to company 'OTHER-CO'",
            ),
            (
                {
                    "name": "Retention-GROUP",
                    "company": "SYNTHETIC-CO",
                    "account_currency": "EGP",
                    "account_type": "Asset",
                    "is_group": 1,
                },
                r"PROFILE-ACCOUNT.*group account 'Retention-GROUP'",
            ),
            (
                {
                    "name": "Retention-BANK",
                    "company": "SYNTHETIC-CO",
                    "account_currency": "EGP",
                    "account_type": "Bank",
                    "is_group": 0,
                },
                r"PROFILE-ACCOUNT.*bank/cash account 'Retention-BANK'",
            ),
        )
        for account, pattern in cases:
            with self.subTest(account=account):
                frappe_stub = _FakeFrappe(
                    existing_profile="PROFILE-ACCOUNT",
                    profile_doc=_ReadOnlyProfile(
                        company_currency="EGP",
                        accounts=[
                            {
                                "component_type": "Initial Retention",
                                "account": (account or {}).get("name") or "Retention-MISSING",
                            }
                        ],
                    ),
                    account=account,
                )
                host = _bind_helper(frappe_stub)
                with self.assertRaisesRegex(AssertionError, pattern):
                    host._ensure_zero_cash_account_profile("fin@example.com")
                self.assertNotIn(("set_user", "fin@example.com"), frappe_stub.calls)


if __name__ == "__main__":
    unittest.main()
