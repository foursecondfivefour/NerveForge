"""Make console output survive every platform and every stdout encoding.

NerveForge prints operator-facing progress in Russian. On Windows the console
and redirected pipes default to a legacy code page (``cp1252`` on the CI runner),
which cannot encode Cyrillic, so a bare ``print`` raised ``UnicodeEncodeError``
and aborted whatever operation was reporting progress — including the request
handlers that update the data limits.

The fix is applied once, at the process boundary, rather than guarding thirty
``print`` calls: reconfigure the standard streams to UTF-8, and if even that is
impossible, fall back to ``errors="replace"`` so a logging line can never take
down a request.
"""
from __future__ import annotations

import sys

_CONSOLE_ERRORS = "replace"


def _reconfigure(stream) -> bool:
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is None:
        return False
    try:
        reconfigure(encoding="utf-8", errors=_CONSOLE_ERRORS)
        return True
    except (OSError, ValueError, AttributeError):
        return False


def configure_console() -> None:
    """Best-effort UTF-8 for ``stdout``/``stderr``; never raises."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is not None:
            _reconfigure(stream)
