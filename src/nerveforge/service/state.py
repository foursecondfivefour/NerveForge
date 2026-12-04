"""Central mutable receiver state with one lock and explicit accessors.

The bridge used to keep a dozen module-level globals (``yolo_enabled``,
``commands``, ``MAX_*``, ``uzhas_*``). Handlers now read and mutate a single
``ReceiverState`` instance, which keeps every mutation behind one RLock and
makes the state testable without patching module globals.
"""
from __future__ import annotations

import threading
import time
from collections import deque

from .. import paths
from ..core.audit import AuditLog
from ..core.jobstore import JobStore
from ..core.limits import Limits
from ..core.ratelimit import FixedWindowRateLimiter

PUBLIC_SCRIPT_MAX_PER_MINUTE = 5
PUBLIC_SCRIPT_MAX_PER_HOUR = 30
# Large uploads are rare by nature; a separate budget keeps one 5 GiB transfer
# from starving the small-text drop box, and vice versa.
UPLOAD_MAX_PER_MINUTE = 3
UPLOAD_MAX_PER_HOUR = 20
WORKSPACE_MAX_PER_MINUTE = 60
YOLO_MAX_PER_MINUTE = 10
REQUEST_LOG_SIZE = 1000


class ReceiverState:
    def __init__(self, data_dir=None):
        data_dir = data_dir or paths.data_dir()
        self.data_dir = data_dir
        self.lock = threading.RLock()

        # data limits (validated, shared with the shell runner)
        self.limits = Limits()

        # approval queue and background jobs
        self.commands = JobStore("commands", max_history=100,
                                 active_statuses=("pending", "executing"))
        self.workspace_jobs = JobStore("workspace_jobs", max_history=100,
                                       active_statuses=("queued", "running"))
        self.uzhas_jobs = JobStore("uzhas_jobs", max_history=100,
                                   active_statuses=("queued", "running"))
        self.active_id: str | None = None

        # capability toggles (reset to OFF on every process start)
        self.yolo_enabled = False
        self.uzhas_enabled = False
        self.uzhas_last_activity = 0.0
        self.uzhas_duration_seconds = 86400
        self.uzhas_armed_until = 0.0
        self.uzhas_idle_seconds = 600      # matches SECURITY.md
        self.uzhas_max_arm_seconds = 86400
        self.uzhas_job_cancel: dict[str, threading.Event] = {}

        # background executor shared by all queued jobs
        self.executor = None

        # audit logs
        self.yolo_audit = AuditLog(data_dir / "yolo-readonly.jsonl")
        self.workspace_audit_log = AuditLog(data_dir / "workspace.jsonl")
        self.uzhas_audit_log = AuditLog(data_dir / "uzhas.jsonl")

        # request log shown in the panel
        self.request_log: deque[dict] = deque(maxlen=REQUEST_LOG_SIZE)

        # rate limiters
        self.limiter_public_minute = FixedWindowRateLimiter(PUBLIC_SCRIPT_MAX_PER_MINUTE, 60)
        self.limiter_public_hour = FixedWindowRateLimiter(PUBLIC_SCRIPT_MAX_PER_HOUR, 3600)
        self.limiter_workspace = FixedWindowRateLimiter(WORKSPACE_MAX_PER_MINUTE, 60)
        self.limiter_yolo = FixedWindowRateLimiter(YOLO_MAX_PER_MINUTE, 60)
        self.limiter_upload_minute = FixedWindowRateLimiter(UPLOAD_MAX_PER_MINUTE, 60)
        self.limiter_upload_hour = FixedWindowRateLimiter(UPLOAD_MAX_PER_HOUR, 3600)

    # -- limits ----------------------------------------------------------
    def get_limits(self) -> dict:
        return self.limits.to_dict()

    def set_limits(self, max_command: int | None = None,
                   max_output: int | None = None,
                   max_body: int | None = None) -> dict:
        self.limits.update(max_command, max_output, max_body)
        return self.get_limits()

    # -- rate limits -----------------------------------------------------
    def take_workspace_slot(self) -> bool:
        self.limiter_workspace.limit = WORKSPACE_MAX_PER_MINUTE
        return self.limiter_workspace.allow()

    def take_public_slot(self) -> bool:
        """Global anonymous-upload throttle; client IP headers are not trusted."""
        self.limiter_public_minute.limit = PUBLIC_SCRIPT_MAX_PER_MINUTE
        self.limiter_public_hour.limit = PUBLIC_SCRIPT_MAX_PER_HOUR
        if not self.limiter_public_minute.allow():
            return False
        if not self.limiter_public_hour.allow():
            self.limiter_public_minute.forget_last()
            return False
        return True

    def take_upload_slot(self) -> bool:
        """Budget for large streaming uploads (media, documents, archives).

        Same shape as the text drop box: a per-minute and a per-hour window, and
        the minute slot is returned when the hour window refuses, so a rejected
        upload does not consume the short window either. The limits are read
        from the module on every call, like the other slots, so a changed
        `UPLOAD_MAX_PER_*` applies without rebuilding the state.
        """
        self.limiter_upload_minute.limit = UPLOAD_MAX_PER_MINUTE
        self.limiter_upload_hour.limit = UPLOAD_MAX_PER_HOUR
        if not self.limiter_upload_minute.allow():
            return False
        if not self.limiter_upload_hour.allow():
            self.limiter_upload_minute.forget_last()
            return False
        return True

    def take_yolo_slot(self) -> bool:
        self.limiter_yolo.limit = YOLO_MAX_PER_MINUTE
        return self.limiter_yolo.allow()

    # -- toggles ---------------------------------------------------------
    def workspace_allowed(self) -> bool:
        with self.lock:
            return self.yolo_enabled

    def mark_uzhas_activity(self) -> None:
        with self.lock:
            self.uzhas_last_activity = time.monotonic()

    # -- full access (a.k.a. "У.Ж.А.С.") ---------------------------------
    def cancel_uzhas_jobs_locked(self) -> None:
        for event in self.uzhas_job_cancel.values():
            event.set()

    def disarm_uzhas_locked(self, reason: str = "") -> bool:
        """Disarm and stop running trees. Returns True if it was armed."""
        was_enabled = self.uzhas_enabled
        self.uzhas_enabled = False
        self.cancel_uzhas_jobs_locked()
        return was_enabled

    def arm_uzhas(self, armed: bool, duration_seconds: int, *, now: float | None = None) -> bool:
        """Set the arm flag. Returns True when the caller must announce a change."""
        now = time.monotonic() if now is None else now
        self.uzhas_duration_seconds = duration_seconds
        changed = self.uzhas_enabled != bool(armed)
        self.uzhas_enabled = bool(armed)
        self.uzhas_last_activity = now if armed else 0.0
        self.uzhas_armed_until = now + duration_seconds if armed else 0.0
        if not armed:
            self.cancel_uzhas_jobs_locked()
        return changed

    def uzhas_state(self) -> dict:
        """Compute the full-access state and auto-disarm on expiry/idle."""
        now = time.monotonic()
        reason = None
        with self.lock:
            job_running = any(job.get("status") == "running"
                              for job in self.uzhas_jobs.values())
            idle_remaining = (max(0, int(self.uzhas_idle_seconds - (now - self.uzhas_last_activity)))
                              if self.uzhas_enabled and not job_running else 0)
            max_remaining = max(0, int(self.uzhas_armed_until - now)) if self.uzhas_enabled else 0
            if self.uzhas_enabled and not job_running and idle_remaining <= 0:
                reason = "idle timeout"
            elif self.uzhas_enabled and max_remaining <= 0:
                reason = "maximum arm duration reached"
            if reason:
                self.uzhas_enabled = False
                self.cancel_uzhas_jobs_locked()
            armed = self.uzhas_enabled
            remaining = max_remaining if job_running else min(idle_remaining, max_remaining)
            result = {
                "armed": armed,
                "idle_timeout_seconds": self.uzhas_idle_seconds,
                "duration_seconds": self.uzhas_duration_seconds,
                "seconds_remaining": remaining if armed else 0,
                "idle_seconds_remaining": idle_remaining if armed else 0,
                "max_seconds_remaining": max_remaining if armed else 0,
                "seconds_since_activity": int(now - self.uzhas_last_activity) if armed else 0,
                "job_running": job_running,
            }
        if reason:
            result["reason"] = reason
        return result

    # -- audit -----------------------------------------------------------
    def log_yolo(self, action: str) -> None:
        try:
            self.yolo_audit.write(action)
        except OSError:
            pass

    def log_workspace(self, action: str, relpath: str = "") -> None:
        try:
            self.workspace_audit_log.write(action, path=relpath[:1000])
        except OSError:
            pass

    def log_uzhas(self, action: str, **fields) -> None:
        try:
            self.uzhas_audit_log.write(action, **fields)
        except OSError:
            pass

    def recent_events(self, limit: int = 60) -> list[dict]:
        records: list[dict] = []
        for name, audit in (("uzhas.jsonl", self.uzhas_audit_log),
                            ("workspace.jsonl", self.workspace_audit_log),
                            ("yolo-readonly.jsonl", self.yolo_audit)):
            for item in audit.tail(limit):
                item["source"] = name
                records.append(item)
        return sorted(records, key=lambda item: item.get("time", 0), reverse=True)[:limit]

    def add_request(self, entry: dict) -> None:
        with self.lock:
            self.request_log.append(entry)

    def requests(self, limit: int = 200) -> list[dict]:
        limit = max(1, min(limit, REQUEST_LOG_SIZE))
        with self.lock:
            entries = list(self.request_log)[-limit:]
        return list(reversed(entries))
