"""Workspace operations behind the YOLO/full-access switch.

The public drop box used to live here too; it moved to ``public_upload`` when it
grew a streaming path and per-class routes. ``post_workspace`` is the same
function on both sides of that move, so it stays in one place and is imported
here rather than copied.
"""
from __future__ import annotations

from ..router import RouteTable
from .public_upload import post_workspace  # noqa: F401  (re-exported for the table)


def register(table: RouteTable, ctx) -> None:
    table.add("workspace", post_workspace, methods=("POST",), prefixes=("/api/workspace/",))
