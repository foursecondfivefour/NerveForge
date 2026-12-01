"""Fixed-window rate limiter."""
from __future__ import annotations

import threading
import time
from collections import deque


class FixedWindowRateLimiter:
    """Allows at most ``limit`` events per ``window_seconds``."""

    def __init__(self, limit: int, window_seconds: float, clock=time.monotonic):
        self.limit = limit
        self.window = window_seconds
        self._clock = clock
        self._events: deque[float] = deque()
        self._lock = threading.Lock()

    def _prune(self, now: float) -> None:
        while self._events and now - self._events[0] > self.window:
            self._events.popleft()

    def allow(self) -> bool:
        now = self._clock()
        with self._lock:
            self._prune(now)
            if len(self._events) >= self.limit:
                return False
            self._events.append(now)
            return True

    def forget_last(self) -> None:
        """Roll back the most recent ``allow`` (used when a second limiter rejects)."""
        with self._lock:
            if self._events:
                self._events.pop()

    def reset(self) -> None:
        with self._lock:
            self._events.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._events)
