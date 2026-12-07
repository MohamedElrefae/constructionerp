"""Script Report entrypoint for IPC Register & Contract Financial Status (Slice 2D)."""

from __future__ import annotations

from construction.services.ipc_register import execute_ipc_register_report


def execute(filters=None):
    return execute_ipc_register_report(filters)
