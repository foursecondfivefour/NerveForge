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

The parent side of the same problem lives here too. A child started with
``subprocess.Popen(..., text=True)`` without ``encoding=`` decodes its output in
the *system* code page (cp1251 on a Russian Windows), while the child — having
called :func:`configure_console` — writes UTF-8. On a live Windows machine that
surfaced as ``UnicodeDecodeError: 'charmap' codec can't decode byte 0x98`` in the
thread mirroring the bridge output. :func:`child_env` and :data:`CHILD_IO` make
both sides agree.
"""
from __future__ import annotations

import os
import sys

_CONSOLE_ERRORS = "replace"

#: Text-mode arguments for :class:`subprocess.Popen`, so a child's UTF-8 output
#: is decoded as UTF-8 instead of the host code page. Spread into the call:
#: ``Popen(argv, **CHILD_IO)``.
CHILD_IO = {"text": True, "encoding": "utf-8", "errors": "replace"}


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
    pin_child_encoding()


def pin_child_encoding(env: dict | None = None) -> dict | None:
    """Force ``PYTHONIOENCODING=utf-8`` so Python children write UTF-8.

    A Windows console may be a legacy code page, and Python then encodes its
    stdout with that code page. Our child processes print Russian, so pinning the
    encoding is what makes the parent-side ``encoding="utf-8"`` correct rather
    than merely hopeful. The variable also covers children we do not start
    ourselves but that inherit this environment (a shell, a tool).

    Returns the mapping it edited so callers can keep using it inline.
    """
    target = os.environ if env is None else env
    current = str(target.get("PYTHONIOENCODING", ""))
    if "utf-8" not in current.lower() and "utf8" not in current.lower():
        target["PYTHONIOENCODING"] = "utf-8"
    target.setdefault("PYTHONUTF8", "1")
    return env


def child_env(env: dict | None = None) -> dict:
    """Copy of ``env`` (default: current environment) that children see.

    Children inherit our stdout through a pipe, so the encoding contract has to
    be set on their side as well; this is the single place that decides it.
    """
    return pin_child_encoding(dict(os.environ if env is None else env))
