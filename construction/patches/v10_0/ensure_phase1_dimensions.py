"""One-shot idempotent patch for permanent phase-1 trusted dimension fields."""

from __future__ import annotations


def execute():
    from construction.setup.phase1_dimensions import ensure_phase1_dimensions

    ensure_phase1_dimensions(commit=False)
