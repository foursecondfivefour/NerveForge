"""Append-only JSONL audit logs with size rotation and tail reads."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from ..paths import secure_chmod

MAX_BYTES = 512 * 1024


class AuditLog:
    """One JSONL file with a single-writer lock and ``.old`` rotation."""

    def __init__(self, path: Path, max_bytes: int = MAX_BYTES):
        self.path = Path(path)
        self.max_bytes = max_bytes
        self._lock = threading.RLock()

    def append(self, record: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(record, ensure_ascii=False)
        with self._lock:
            self._rotate_if_needed()
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(payload + "\n")
        try:
            secure_chmod(self.path, 0o600)
        except OSError:
            pass

    def write(self, action: str, **fields) -> None:
        """Convenience wrapper that adds a timestamp."""
        self.append({"time": time.time(), "action": action, **fields})

    def tail(self, limit: int = 100) -> list[dict]:
        try:
            text = self.path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        records: list[dict] = []
        for line in text.splitlines()[-limit:]:
            try:
                records.append(json.loads(line))
            except ValueError:
                continue
        return records

    def _rotate_if_needed(self) -> None:
        try:
            if self.path.exists() and self.path.stat().st_size > self.max_bytes:
                self.path.replace(self.path.with_suffix(".old"))
        except OSError:
            pass
