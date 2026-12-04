"""Listening sockets: one bind rule and one port setting for every server.

``allow_reuse_address`` means two different things. On POSIX it lets a
restarted server bind a port whose old connections are still in TIME_WAIT. On
Windows ``SO_REUSEADDR`` lets a *second* process bind a port that is already in
use and take some of its connections: a second bridge started by mistake, or
anything else on the machine, could sit on 8766 next to the real one. Windows
gets ``SO_EXCLUSIVEADDRUSE`` instead, which is what it offers for "this port is
mine".
"""
from __future__ import annotations

import os
import socket

DEFAULT_PORT = 8766


class ExclusiveBindMixin:
    """Put first in the bases of a ``socketserver`` server class."""

    allow_reuse_address = os.name != "nt"

    def server_bind(self):  # noqa: D102 - socketserver hook
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        super().server_bind()


def port_from_env(default: int = DEFAULT_PORT) -> int:
    """``NERVEFORGE_PORT`` (or the older ``MINT_BRIDGE_PORT``), checked.

    The bridge read only ``MINT_BRIDGE_PORT`` with a bare ``int()``: a typo was a
    ``ValueError`` traceback at import, and ``NERVEFORGE_PORT`` — the name the
    Ansible environment file writes — was ignored.
    """
    for name in ("NERVEFORGE_PORT", "MINT_BRIDGE_PORT"):
        raw = os.environ.get(name, "").strip()
        if not raw:
            continue
        try:
            port = int(raw)
        except ValueError:
            port = -1
        if not 1 <= port <= 65535:
            raise SystemExit(f"{name}={raw!r}: нужен номер порта от 1 до 65535")
        return port
    return default


__all__ = ["DEFAULT_PORT", "ExclusiveBindMixin", "port_from_env"]
