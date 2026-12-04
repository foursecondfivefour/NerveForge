"""Atomic file replacement, written once.

Three places needed the same sequence — write to a temporary file next to the
target, flush it, fsync it, then rename over the target — and each had written
it separately: `config_manager.write_user_file`, the root helper that replaces
system units, and (implicitly) anything that must never leave a half-written
file behind. They had drifted in small ways: one preserved the mode of the file
it replaced, the other did not; one chowned to root, the other could not.

The sequence is not obvious enough to retype. A missing `fsync` loses data on
power loss; a missing `finally` leaves `.nerveforge-*` litter in `/etc`; a
rename without a preceding fsync can leave a zero-length file on some
filesystems. Keep it in one place.
"""
from __future__ import annotations

import os
import stat
import tempfile
import time
from pathlib import Path

#: Prefix for the temporary files. Shared so a leftover is recognisable.
TEMP_PREFIX = ".nerveforge-"


def replace(source, target, *, attempts: int = 50) -> None:
    """``os.replace`` that survives a concurrent writer on Windows.

    POSIX ``rename`` is atomic however many writers race. Windows'
    ``MoveFileEx`` instead fails with "access denied" while another process or
    thread is replacing or reading the same target, so two writers of the token
    (the bridge and the tunnel CLI) could make one of them crash. The window is
    milliseconds wide; a short retry closes it.
    """
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if os.name != "nt" or attempt == attempts - 1:
                raise
            time.sleep(0.01 * (attempt + 1) if attempt < 10 else 0.1)


def _default_mode(target: Path) -> int:
    """Mode to give a file that does not exist yet."""
    return 0o644


def atomic_write(target: Path, data: bytes, *, mode: int | None = None,
                 uid: int | None = None, gid: int | None = None) -> None:
    """Replace ``target`` with ``data`` so a reader sees old or new, never half.

    ``mode`` defaults to the mode of the file being replaced, or ``0o644`` for a
    new file. ``uid``/``gid`` are applied only when given — only a process that
    already has the privilege can use them.
    """
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if mode is None:
        try:
            mode = stat.S_IMODE(target.stat().st_mode)
        except FileNotFoundError:
            mode = _default_mode(target)

    fd, tmp = tempfile.mkstemp(prefix=TEMP_PREFIX, dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if uid is not None and gid is not None and hasattr(os, "chown"):
            os.chown(tmp, uid, gid)
        os.chmod(tmp, mode)
        # The rename is what makes the change visible; everything above is
        # invisible to a reader of ``target``.
        replace(tmp, target)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def atomic_write_text(target: Path, text: str, *, encoding: str = "utf-8",
                      mode: int | None = None) -> None:
    """``atomic_write`` for text, without newline translation.

    ``newline=''`` is deliberate: config files are compared by hash and diffed,
    so translating ``\\n`` to ``\\r\\n`` on the way out would make the stored
    content differ from what the user approved.
    """
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if mode is None:
        try:
            mode = stat.S_IMODE(target.stat().st_mode)
        except FileNotFoundError:
            mode = _default_mode(target)
    fd, tmp = tempfile.mkstemp(prefix=TEMP_PREFIX, dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        replace(tmp, target)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


__all__ = ["atomic_write", "atomic_write_text", "replace", "TEMP_PREFIX"]
