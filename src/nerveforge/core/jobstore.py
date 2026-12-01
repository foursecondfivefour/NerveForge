"""Bounded in-memory job history with eviction of finished entries."""
from __future__ import annotations

import threading
from collections.abc import Iterator


class JobStore:
    """Dict-like job registry that never grows without bound.

    Implements the small mapping surface used by the bridge (``get``, ``pop``,
    ``clear``, ``update``, ``keys``/``values``/``items``, ``len``, ``in``,
    iteration) so existing callers and tests keep working.
    """

    def __init__(self, name: str, max_history: int = 100,
                 active_statuses: tuple[str, ...] = ("pending", "executing", "queued", "running")):
        self.name = name
        self.max_history = max_history
        self.active_statuses = tuple(active_statuses)
        self._jobs: dict[str, dict] = {}
        self._lock = threading.RLock()

    def create(self, job_id: str, data: dict) -> dict:
        with self._lock:
            job = {"id": job_id, **data}
            self._jobs[job_id] = job
            self._evict_locked()
            return job

    def update(self, *args, **kwargs) -> None:
        """``dict.update`` semantics: merge a mapping and/or keyword entries."""
        with self._lock:
            self._jobs.update(*args, **kwargs)

    def get(self, job_id: str, default=None):
        with self._lock:
            return self._jobs.get(job_id, default)

    def __getitem__(self, job_id: str) -> dict:
        with self._lock:
            return self._jobs[job_id]

    def __setitem__(self, job_id: str, data: dict) -> None:
        with self._lock:
            self._jobs[job_id] = data

    def __contains__(self, job_id: str) -> bool:
        with self._lock:
            return job_id in self._jobs

    def __iter__(self) -> Iterator[str]:
        with self._lock:
            return iter(list(self._jobs))

    def __len__(self) -> int:
        with self._lock:
            return len(self._jobs)

    def keys(self) -> list[str]:
        with self._lock:
            return list(self._jobs.keys())

    def values(self) -> list[dict]:
        with self._lock:
            return list(self._jobs.values())

    def items(self) -> list[tuple[str, dict]]:
        with self._lock:
            return list(self._jobs.items())

    def pop(self, job_id: str, default=None):
        with self._lock:
            return self._jobs.pop(job_id, default)

    def clear(self) -> None:
        with self._lock:
            self._jobs.clear()

    def sorted_by_created(self, reverse: bool = False, limit: int | None = None) -> list[dict]:
        with self._lock:
            jobs = sorted(self._jobs.values(),
                          key=lambda job: job.get("created_at", 0), reverse=reverse)
            return jobs[:limit] if limit is not None else jobs

    def evict_finished(self, keep: int | None = None) -> list[str]:
        """Drop the oldest finished jobs, keeping at most ``keep`` finished ones."""
        with self._lock:
            return self._evict_locked(self.max_history if keep is None else keep)

    def _evict_locked(self, keep: int | None = None) -> list[str]:
        keep = self.max_history if keep is None else keep
        finished = sorted((job for job in self._jobs.values()
                           if job.get("status") not in self.active_statuses),
                          key=lambda job: job.get("created_at", 0))
        evicted: list[str] = []
        for old in finished[:max(0, len(finished) - keep)]:
            self._jobs.pop(old["id"], None)
            evicted.append(old["id"])
        return evicted
