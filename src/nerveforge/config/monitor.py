"""Persistent watcher for systemd/autostart configuration drift."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from .. import paths
from ..core.logging_setup import get_logger

logger = get_logger("config.monitor")
MAX_EVENTS = 200


def _default_scan() -> dict:
    """The real snapshot scan, imported late.

    `config_manager` re-exports ConfigMonitor for backwards compatibility, so a
    module-level import here would be a cycle: `import nerveforge.config` would
    fail for anyone who touches it first.
    """
    from ..config_manager import scan_snapshot
    return scan_snapshot()


class ConfigMonitor:
    """Tracks file hashes and records added/changed/removed config files."""

    def __init__(self, scan_fn=None, state_path: Path | None = None):
        self.path = Path(state_path or (paths.data_dir() / "config-monitor.json"))
        self.scan_fn = scan_fn or _default_scan
        self.lock = threading.Lock()
        self.snapshot: dict = {}
        self.events: list[dict] = []
        self.last_scan: float | None = None
        self.load()

    # -- persistence ------------------------------------------------------
    def load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        # The monitor is built when `bridge` is imported, so a state file that
        # parses but has the wrong shape (a list, a truncated rewrite, a hand
        # edit) used to raise AttributeError there and the bridge did not start.
        # A bad file is a lost baseline, not a reason to stay down.
        if not isinstance(data, dict):
            self.snapshot, self.events, self.last_scan = {}, [], None
            return
        snapshot = data.get("snapshot")
        events = data.get("events")
        last_scan = data.get("last_scan")
        self.snapshot = ({path: entry for path, entry in snapshot.items() if isinstance(entry, dict)}
                         if isinstance(snapshot, dict) else {})
        self.events = ([event for event in events if isinstance(event, dict)][-MAX_EVENTS:]
                       if isinstance(events, list) else [])
        self.last_scan = last_scan if isinstance(last_scan, (int, float)) else None

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        payload = {"snapshot": self.snapshot, "events": self.events[-MAX_EVENTS:],
                   "last_scan": self.last_scan}
        temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        try:
            paths.secure_chmod(temp, 0o600)
        except OSError:
            pass
        temp.replace(self.path)

    # -- scanning ---------------------------------------------------------
    def scan(self) -> dict:
        fresh = self.scan_fn()
        with self.lock:
            if not self.snapshot:
                self.snapshot = fresh
                self.last_scan = time.time()
                self.save()
                return {"baseline_created": True, "files": len(fresh),
                        "events": [], "last_scan": self.last_scan}
            events = []
            for path in sorted(set(self.snapshot) | set(fresh)):
                old, new = self.snapshot.get(path), fresh.get(path)
                if old == new:
                    continue
                events.append({
                    "time": time.time(),
                    "path": path,
                    "change": "added" if old is None else "removed" if new is None else "changed",
                    "scope": (new or old).get("scope"),
                })
            if events:
                self.events.extend(events)
                self.events = self.events[-MAX_EVENTS:]
            self.snapshot = fresh
            self.last_scan = time.time()
            self.save()
            return {"baseline_created": False, "files": len(fresh),
                    "events": events, "last_scan": self.last_scan}

    def state(self) -> dict:
        with self.lock:
            return {"last_scan": self.last_scan, "files": len(self.snapshot),
                    "events": list(reversed(self.events[-100:]))}

    def loop(self, interval: int = 60) -> None:
        while True:
            try:
                self.scan()
            except Exception as e:  # never let the watcher die
                logger.warning("scan error: %s", e)
            time.sleep(interval)
