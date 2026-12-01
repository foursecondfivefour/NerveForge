"""One cross-platform way to spawn a child in its own group and kill its tree.

The tunnel runner and ``uzhas_manager`` used to carry their own copies of
"terminate this process and everything it started" (``killpg`` on POSIX,
``taskkill /T /F`` on Windows). The two drifted: one waited three seconds,
the other four, and only one fell back to ``proc.kill()`` when the group was
already gone. The logic now lives here once.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time

from .. import platform_support as host

DEFAULT_GRACE = 3.0


def process_options() -> dict:
    """Popen keywords that put a child in its own group/process group.

    A separate session lets POSIX hosts signal the whole tree with ``killpg``;
    Windows needs ``CREATE_NEW_PROCESS_GROUP`` so ``taskkill /T`` can find it.
    """
    if host.is_windows():
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def _windows_kill(proc: subprocess.Popen) -> None:
    taskkill = shutil.which("taskkill.exe") or shutil.which("taskkill")
    if taskkill and proc.poll() is None:
        try:
            subprocess.run([taskkill, "/PID", str(proc.pid), "/T", "/F"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=5, check=False,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired):
            pass
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass


def _posix_signal(proc: subprocess.Popen, sig: int) -> None:
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        # The child may have left our group already; signal just the process.
        try:
            proc.send_signal(sig)
        except (OSError, ValueError):
            pass


def signal_tree(proc: subprocess.Popen, hard: bool = False) -> None:
    """Ask a child's whole process group to stop (``hard`` sends SIGKILL)."""
    if proc is None or proc.poll() is not None:
        return
    if host.is_windows():
        _windows_kill(proc)
        return
    _posix_signal(proc, signal.SIGKILL if hard else signal.SIGTERM)


def terminate_all(procs, grace: float = DEFAULT_GRACE) -> None:
    """Politely stop every child, then force-kill whatever ignored the signal."""
    procs = [p for p in procs if p is not None]
    for proc in reversed(procs):
        signal_tree(proc)
    deadline = time.monotonic() + grace
    for proc in reversed(procs):
        if proc.poll() is None:
            try:
                proc.wait(timeout=max(0.05, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                signal_tree(proc, hard=True)


def terminate_process_tree(proc: subprocess.Popen, grace: float = DEFAULT_GRACE) -> None:
    """Terminate one child and everything it spawned."""
    terminate_all([proc], grace=grace)
