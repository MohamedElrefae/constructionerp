"""Offline guard for dual reviewed vendor profiles in the localization gate."""

from __future__ import annotations

import importlib.util
import json
import shutil
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CHECKER_PATH = ROOT / "scripts" / "check_localization_gates.py"
SPEC = importlib.util.spec_from_file_location("offline_localization_vendor_profiles", CHECKER_PATH)
g = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(g)

LEGACY_FRAPPE = "af44091716ed4e9be32720483a27d3f1937ad7fd"
LEGACY_ERPNEXT = "7474d9e786277383de1242ab882f16856d17a9c9"
INSTALLED_FRAPPE = "314dec450f578db4f4cd1987b152563648b32010"
INSTALLED_ERPNEXT = "316a03a7b660b672b40f23c75c920128a924669e"


def _baseline():
    return json.loads((ROOT / g.BASELINE).read_text(encoding="utf-8"))


def _extras():
    data = json.loads((ROOT / g.ADDITIONAL_PROFILES).read_text(encoding="utf-8"))
    return data["additional_reviewed_profiles"]


def test_primary_ci_pins_remain_unchanged_and_reviewed_profile_is_exact():
    base = _baseline()
    assert base["apps"]["frappe"]["commit"] == LEGACY_FRAPPE
    assert base["apps"]["erpnext"]["commit"] == LEGACY_ERPNEXT
    assert "additional_reviewed_profiles" not in base
    profiles = g._reviewed_vendor_profiles(base, extras=_extras())
    assert [p["id"] for p in profiles] == ["pinned", "installed-v16-2026-12-14"]
    installed = profiles[1]
    assert installed["apps"]["frappe"]["commit"] == INSTALLED_FRAPPE
    assert installed["apps"]["erpnext"]["commit"] == INSTALLED_ERPNEXT
    errors = []
    g._validate_reviewed_profile_deltas(errors, ROOT, installed, profiles[0])
    assert errors == []


def test_mixed_known_vendor_pair_is_denied():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "bench" / "apps" / "construction"
        loc = root / "construction" / "data" / "localization"
        loc.mkdir(parents=True)
        shutil.copy(ROOT / g.BASELINE, loc / "vendor_catalog_baseline.json")
        shutil.copy(ROOT / g.ADDITIONAL_PROFILES, loc / "vendor_catalog_additional_profiles.json")
        commits = {"frappe": INSTALLED_FRAPPE, "erpnext": LEGACY_ERPNEXT}
        errors = []
        with mock.patch.object(g, "vendor_commit", side_effect=lambda app, root=None: commits[app]):
            g.check_vendor_baseline(errors, root=root)
        assert any("vendor-profile-mismatch" in error for error in errors), errors


def test_additional_profile_declared_metadata_is_fail_closed():
    base = _baseline()
    profiles = g._reviewed_vendor_profiles(base, extras=_extras())
    for field, bad_value in (("count", -1), ("msgid_sha", "0" * 64), ("delta_sha", "0" * 64)):
        profile = json.loads(json.dumps(profiles[1]))
        profile["apps"]["frappe"][field] = bad_value
        errors = []
        g._validate_reviewed_profile_deltas(errors, ROOT, profile, profiles[0])
        assert any("vendor-profile-delta" in error for error in errors), (field, errors)


def test_unknown_or_malformed_additional_profile_is_refused():
    base = _baseline()
    extras = _extras()
    bad = json.loads(json.dumps(extras))
    bad[0]["apps"]["frappe"]["commit"] = ""
    import pytest

    with pytest.raises(ValueError):
        g._reviewed_vendor_profiles(base, extras=bad)
    dup = json.loads(json.dumps(extras))
    dup.append(json.loads(json.dumps(extras[0])))
    with pytest.raises(ValueError):
        g._reviewed_vendor_profiles(base, extras=dup)
    # A missing reviewed delta artifact is a fail-closed profile error.
    profile = g._reviewed_vendor_profiles(base, extras=extras)[1]
    primary = g._reviewed_vendor_profiles(base, extras=extras)[0]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "construction" / "data" / "localization").mkdir(parents=True)
        errors = []
        g._validate_reviewed_profile_deltas(errors, root, profile, primary)
        assert any("vendor-profile-delta" in error for error in errors), errors
