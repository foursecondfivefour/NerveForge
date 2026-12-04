"""Control channel between the running bridge and its tunnel manager.

The bridge and the tunnel CLI are two processes. The CLI owns the tunnel, so
a ``POST /api/tunnel/config`` from the panel cannot switch anything by
itself — it drops a request file, and the CLI picks it up, switches, and
writes the resulting state back to ``tunnel.json``.

Request files carry an expiry: a request nobody consumed (the CLI is not the
one managing this bridge) must not fire later, on an unrelated start.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from threading import RLock

from .. import paths

REQUEST_NAME = "tunnel-request.json"
ERROR_NAME = "tunnel-error.json"
STATUS_NAME = "tunnel.json"
REQUEST_TTL = 120.0


def request_path(data_dir: Path) -> Path:
    return Path(data_dir) / REQUEST_NAME


def status_path(data_dir: Path) -> Path:
    return Path(data_dir) / STATUS_NAME


def write_request(data_dir: Path, mode: str, ttl: float = REQUEST_TTL) -> dict:
    """Queue a switch request for the tunnel process."""
    target = request_path(data_dir)
    payload = {"mode": mode, "expires_at": time.time() + ttl}
    paths.write_secret(target, json.dumps(payload))
    return payload


def read_request(data_dir: Path) -> dict | None:
    """Consume a pending request; expired or corrupt requests are dropped."""
    target = request_path(data_dir)
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    finally:
        try:
            target.unlink()
        except OSError:
            pass
    if not isinstance(payload, dict) or not _fresh(payload):
        return None
    mode = payload.get("mode")
    return payload if isinstance(mode, str) else None


def record_error_file(data_dir: Path, message: str, ttl: float = 600.0) -> None:
    """Write a failed-switch notice for the panel (bridge reads it back)."""
    target = Path(data_dir) / ERROR_NAME
    try:
        # Atomic: the bridge polls this file and used to read it half-written,
        # which it treated as corrupt and deleted — the error was never shown.
        paths.write_secret(target, json.dumps({"message": message, "at": time.time(),
                                               "expires_at": time.time() + ttl}))
    except OSError:
        pass


def clear_error_file(data_dir: Path) -> None:
    """Forget the last failure: a new switch was asked for, or one succeeded.

    The notice used to live out its ten-minute expiry whatever happened next,
    so the panel showed it under a tunnel that was working, and a retry was
    reported as failed on its very first poll — with the previous error.
    """
    try:
        (Path(data_dir) / ERROR_NAME).unlink()
    except OSError:
        pass


def read_error_file(data_dir: Path) -> dict | None:
    target = Path(data_dir) / ERROR_NAME
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or not _fresh(payload):
        try:
            target.unlink()
        except OSError:
            pass
        return None
    return payload


def _fresh(payload: dict) -> bool:
    try:
        return float(payload.get("expires_at", 0)) >= time.time()
    except (TypeError, ValueError):
        return False


def read_status(data_dir: Path) -> dict:
    """Status as the CLI last wrote it (or a local-only default).

    A file that parses but is not an object (a list, a number) used to raise
    AttributeError here, and `GET /api/tunnel` answered 500.
    """
    try:
        payload = json.loads(status_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = None
    if not isinstance(payload, dict):
        return {"mode": "none", "url": None, "updated_at": None}
    return {"mode": payload.get("mode", "none"), "url": payload.get("url"),
            "updated_at": payload.get("updated_at")}


class TunnelCommands:
    """What the bridge exposes: current state, queued switches, error channel."""

    def __init__(self, data_dir: Path | None = None, error_queue: list | None = None) -> None:
        self.data_dir = Path(data_dir) if data_dir else None
        self._lock = RLock()
        self._errors: list[dict] = error_queue if error_queue is not None else []
        self._last_error: dict | None = None

    def _dir(self) -> Path:
        if self.data_dir is not None:
            return self.data_dir
        from .. import paths
        return paths.data_dir()

    def status(self) -> dict:
        data = read_status(self._dir())
        data["pending"] = request_path(self._dir()).exists()
        return data

    def request(self, mode: str) -> dict:
        with self._lock:
            # A new attempt starts clean; see clear_error_file.
            self._last_error = None
            clear_error_file(self._dir())
            write_request(self._dir(), mode)
        return {"ok": True, "requested": mode, "applied": False,
                "message": "переключение выполнит процесс туннеля"}

    def record_error(self, message: str) -> None:
        """Called by the CLI after a failed switch so the panel can show why."""
        with self._lock:
            entry = {"message": message, "at": time.time()}
            self._errors.append(entry)
            self._last_error = entry

    def errors(self) -> dict:
        with self._lock:
            latest = self._last_error or read_error_file(self._dir())
            return {"last": latest, "count": len(self._errors)}
