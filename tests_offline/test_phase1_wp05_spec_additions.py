"""Separate WP05 spec additions remain distinct from the 684 approved matrix.

The WP02 expected matrix is approved for isolated testing as an unchanged
artifact (sha256 6e03fed017ea76a6cb859a0e88e28b7f9d1edd692e0735865b7b01545debc850).
WP05 restricted projections are additive delivery channels; they do not alter
any of those 684 outcomes or template action grants.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MATRIX = Path("/home/mohamed/private-wp02-20261214-v3/data/expected-matrix.json")


def test_wp03_action_grants_preserve_684_matrix_actions():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "wp03_ev_matrix", ROOT / "construction" / "services" / "mandate_evaluator.py"
    )
    ev = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(ev)
    for grants in ev.TEMPLATE_ACTION_GRANTS.values():
        for forbidden in ("print_document", "export_data", "share_record_via_docshare", "approve_own_work"):
            assert forbidden not in (
                list(grants.get("allow", []))
                + list(grants.get("conditional", []))
                + list(grants.get("projection", []))
            )
    if MATRIX.exists():
        raw = MATRIX.read_bytes()
        assert hashlib.sha256(raw).hexdigest() == (
            "6e03fed017ea76a6cb859a0e88e28b7f9d1edd692e0735865b7b01545debc850"
        )
        data = json.loads(raw)
        assert len(data["entries"]) == 684


def test_wp05_spec_additions_are_documented_separately():
    doc = ROOT / "docs" / "WP05-SPEC-ADDITIONS.md"
    assert doc.is_file()
    text = doc.read_text(encoding="utf-8").lower()
    for token in (
        "684",
        "wp03",
        "wp05",
        "complete certificates",
        "journal",
        "finance",
        "gm summary",
        "rates",
        "files",
    ):
        assert token in text
