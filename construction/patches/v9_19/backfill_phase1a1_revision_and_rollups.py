"""Repeat-safe Slice 1A-1 backfill for revision provenance, stage reconciliation, and aligned rollups.

Preserves all legacy ``quantity-value-factor/v1`` approved revision amounts untouched.
Delegates to ``reconcile_phase1a1_site_data`` so invalid legacy factors are
identified explicitly and unexpected errors are never swallowed.
"""

from construction.patches.v9_19.reconcile_phase1a1_planning_and_rollups import (
    reconcile_phase1a1_site_data,
)


def execute():
    return reconcile_phase1a1_site_data(run_backfill_defaults=True)
