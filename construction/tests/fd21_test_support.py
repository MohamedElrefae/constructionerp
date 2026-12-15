"""Pure helpers shared by the gated FD-21 F3 integration/concurrency fixtures.

Kept free of ``frappe`` imports so the offline suite can load and test the
fixture chronology and cleanup isolation helpers directly.
"""

from __future__ import annotations

from datetime import date, timedelta


def build_fixture_timeline(anchor_date: str) -> dict[str, str]:
    """Return a deterministic, fully historical fixture timeline.

    ``cutoff`` is two days before the run date.  BOQ lock/baseline metadata
    is dated another two days earlier, while the standard, policy and opening
    history are all dated strictly before ``cutoff``.  The run date itself is
    the next eligible cutoff once a late acceptance dated on ``cutoff`` has
    been accepted today.
    """
    anchor = date.fromisoformat(str(anchor_date)[:10])
    cutoff = anchor - timedelta(days=2)
    history = cutoff - timedelta(days=1)
    lock_date = cutoff - timedelta(days=2)
    return {
        "today": anchor.isoformat(),
        "cutoff": cutoff.isoformat(),
        "history_date": history.isoformat(),
        "history_ts": f"{history.isoformat()} 08:00:00",
        "lock_date": lock_date.isoformat(),
        "lock_ts": f"{lock_date.isoformat()} 08:00:00",
        "next_cutoff": anchor.isoformat(),
    }


def _normalized_flag_value(value) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if value is None:
        return ""
    text = str(value).strip()
    if text in ("0", "1"):
        return str(int(text))
    return text


def plan_flag_restore(
    before: dict,
    applied: dict,
    current: dict,
) -> tuple[dict, dict]:
    """Plan a compare-before-restore for only the flags this fixture changed.

    ``before`` is the captured original state, ``applied`` maps each flag this
    test actually changed to the value it wrote, and ``current`` is re-read at
    cleanup time.  A flag is restored only when it was changed by this fixture
    and still holds the exact value this fixture wrote; unrelated flag changes
    or concurrent external changes are preserved and returned as conflicts.
    """
    restore: dict = {}
    preserved: dict = {}
    for field, applied_value in applied.items():
        if field not in before:
            continue
        old_value = before.get(field)
        current_value = current.get(field)
        if _normalized_flag_value(old_value) == _normalized_flag_value(applied_value):
            continue
        if _normalized_flag_value(current_value) == _normalized_flag_value(applied_value):
            restore[field] = old_value
        else:
            preserved[field] = current_value
    return restore, preserved
