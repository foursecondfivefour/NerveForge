"""Full-access ("У.Ж.А.С.") mode: arm/disarm, queued shell jobs, stop switch.

The runner is deliberately host-agnostic: POSIX shells, PowerShell/CMD on
Windows and WSL all go through ``uzhas_manager.build_argv``, so the bridge can
drive any terminal on any system.
"""
from __future__ import annotations

import hashlib
import hmac
import threading
import time
import uuid
from pathlib import Path

from .. import uzhas_manager as uzhas
from ..core.command import check_command, check_timeout
from ..core.errors import Forbidden, NotFound
from .phrase import LEGACY_PHRASE, PhraseError, PhraseStore

# Kept as a name so imports elsewhere keep working; the value now comes from the
# store, per installation. See services/phrase.py for why this moved.
FULL_ACCESS_PHRASE = LEGACY_PHRASE


def _same_phrase(supplied: str, expected: str) -> bool:
    """Case-insensitive, whitespace-trimmed, constant-time comparison.

    The rotation route already compares in constant time (``PhraseStore``); the
    arming check, which a caller can retry just as freely, used ``!=``.
    """
    left = supplied.strip().lower().encode("utf-8")
    right = expected.strip().lower().encode("utf-8")
    return hmac.compare_digest(left, right)


class FullAccessService:
    def __init__(self, state, phrase_store: PhraseStore | None = None):
        self.state = state
        # Created lazily: a caller that never touches full access must not mint
        # a phrase, and tests must not write into a real config directory.
        self._phrases = phrase_store

    # -- passphrase ------------------------------------------------------
    @property
    def phrases(self) -> PhraseStore:
        if self._phrases is None:
            from .. import paths
            self._phrases = PhraseStore(paths.config_dir())
        return self._phrases

    @property
    def phrase(self) -> str:
        return self.phrases.get()

    @phrase.setter
    def phrase(self, value: str) -> None:
        """Retained for callers that pin a phrase (tests mostly).

        Writing here bypasses the proof-of-current-value check on purpose: it is
        the in-process equivalent of the operator editing the file, and no route
        reaches it.
        """
        self.phrases._cached = value

    def change_phrase(self, current: str, new: str) -> dict:
        try:
            value = self.phrases.replace(current, new)
        except PhraseError as exc:
            raise ValueError(str(exc)) from exc
        self.state.log_uzhas("passphrase_changed", shell="full-access",
                             command_sha256=None, job_id="", sudo_requested=False)
        print("[full-access] passphrase changed; the previous value no longer works",
              flush=True)
        # Changing the phrase disarms: the operator just proved they are present,
        # and a running armed shell should not survive a credential rotation.
        self.disarm("passphrase changed")
        return {"ok": True, "changed": True, "length": len(value)}

    # -- arm/disarm ------------------------------------------------------
    def set_armed(self, armed: bool, duration_seconds=None, confirmation=None,
                  *, require_phrase: bool = True) -> dict:
        if confirmation is not None and not isinstance(confirmation, str):
            # A number or an object used to reach `.strip()` and come back as a
            # 500 from the API, or a dropped connection from the admin listener.
            raise ValueError("confirmation must be a string")
        if armed and require_phrase and not _same_phrase(confirmation or "", self.phrase):
            # The value is deliberately not repeated back: it would put the
            # phrase in a response body, a log and a screenshot, which is the
            # mistake this whole area exists to undo. The operator has it in the
            # panel and in the terminal banner.
            raise ValueError(
                "the passphrase did not match; it is shown in the panel and printed "
                "in the terminal that runs NerveForge")
        if not armed:
            # Disarming is the stop switch and must not be refusable. It used to
            # validate duration_seconds like arming does, so a request carrying
            # a bad one (or a typo in a script) left full access armed.
            duration_seconds = None
        duration = self.state.uzhas_duration_seconds if duration_seconds is None else duration_seconds
        ceiling = self.state.uzhas_max_arm_seconds
        if (not isinstance(duration, int) or isinstance(duration, bool)
                or not 60 <= duration <= ceiling):
            if not armed:
                duration = ceiling
            else:
                raise ValueError(f"duration_seconds must be 60–{ceiling}")
        with self.state.lock:
            self.state.arm_uzhas(armed, duration)
        self.state.log_uzhas("armed" if armed else "disarmed",
                             shell="full-access", command_sha256=None, job_id="",
                             sudo_requested=False)
        print(f"[full-access] {'ARMED for ' + str(duration) + 's' if armed else 'disarmed'}", flush=True)
        return self.state_state()

    def state_state(self) -> dict:
        result = self.state.uzhas_state()
        reason = result.pop("reason", None)
        if reason:
            print(f"[uzhas] automatically disarmed: {reason}; active process trees are being stopped", flush=True)
        return result

    def disarm(self, reason: str = "local disable") -> None:
        with self.state.lock:
            was = self.state.disarm_uzhas_locked()
        if was:
            print(f"[uzhas] disarmed ({reason}); active process trees are being stopped", flush=True)

    # -- jobs ------------------------------------------------------------
    def queue(self, data: dict) -> dict:
        if not self.state_state()["armed"]:
            raise Forbidden("У.Ж.А.С. не активирован локально или истёк таймер доступа")
        allowed_keys = {"command", "timeout_seconds", "sudo", "shell", "cwd"}
        if set(data) - allowed_keys or not {"command", "timeout_seconds"}.issubset(data):
            raise ValueError("required: command, timeout_seconds; optional: sudo, shell, cwd")
        command = data.get("command")
        timeout_seconds = data.get("timeout_seconds")
        sudo_requested = data.get("sudo", False)
        shell = data.get("shell", uzhas.default_shell())
        check_command(command, self.state.limits.max_command)
        check_timeout(timeout_seconds)
        if not isinstance(sudo_requested, bool):
            raise ValueError("sudo must be boolean; true explicitly requests sudo -n")
        if not isinstance(shell, str):
            raise ValueError("shell must be a supported shell id")
        cwd = data.get("cwd")
        if cwd is not None:
            if not isinstance(cwd, str) or len(cwd) > 1000:
                raise ValueError("cwd must be a short string")
            cwd = str(Path(cwd).expanduser())
            if not Path(cwd).is_dir():
                raise ValueError("cwd is not an existing directory")
        try:
            uzhas.build_argv(command, shell, sudo_requested)
        except uzhas.UzhasError as e:
            raise ValueError(str(e)) from e

        job_id = str(uuid.uuid4())
        cancel_event = threading.Event()
        with self.state.lock:
            self.state.mark_uzhas_activity()
            for evicted in self.state.uzhas_jobs.evict_finished(keep=80):
                self.state.uzhas_job_cancel.pop(evicted, None)
            self.state.uzhas_jobs[job_id] = {
                "id": job_id, "status": "queued", "created_at": time.time(),
                "timeout_seconds": timeout_seconds, "sudo_requested": sudo_requested,
                "shell": shell, "cwd": cwd,
            }
            self.state.uzhas_job_cancel[job_id] = cancel_event
        self._audit("run-queued", job_id, command, sudo_requested, shell)
        self.state.executor.submit(self.execute, job_id, command, timeout_seconds,
                                   sudo_requested, shell, cancel_event, cwd)
        return {"ok": True, "id": job_id, "status": "queued",
                "timeout_seconds": timeout_seconds, "sudo_requested": sudo_requested,
                "shell": shell}

    def get_job(self, job_id: str) -> dict:
        job = self.state.uzhas_jobs.get(job_id)
        if not job:
            raise NotFound("not found")
        return dict(job)

    def stop_all(self) -> dict:
        return self.set_armed(False)

    def execute(self, job_id: str, command: str, timeout_seconds: int, sudo: bool,
                shell: str, cancel_event: threading.Event, cwd: str | None = None) -> None:
        state = self.state
        current = self.state_state()
        with state.lock:
            job = state.uzhas_jobs.get(job_id)
            if not job:
                return
            if not current["armed"] or cancel_event.is_set():
                job.update({"status": "error", "return_code": 403,
                            "output": "У.Ж.А.С. выключен или истёк таймер активации.",
                            "finished_at": time.time()})
                disarmed = True
            else:
                job["status"] = "running"
                job["started_at"] = time.time()
                disarmed = False
        if disarmed:
            with state.lock:
                state.uzhas_job_cancel.pop(job_id, None)
            self._audit("cancelled-before-start", job_id, command, sudo, shell)
            return
        try:
            result = uzhas.run(command, timeout_seconds, sudo, shell, cancel_event, cwd=cwd,
                               max_output=state.limits.max_output,
                               max_command=state.limits.max_command)
        except Exception as e:
            result = {"status": "error", "return_code": 1, "output": str(e), "shell": shell}
        with state.lock:
            job = state.uzhas_jobs.get(job_id)
            if job:
                job.update(result)
                job["finished_at"] = time.time()
            state.uzhas_job_cancel.pop(job_id, None)
            if state.uzhas_enabled:
                state.mark_uzhas_activity()
        self._audit("run-finished", job_id, command, sudo, shell)

    def _audit(self, action: str, job_id: str, command: str, sudo: bool, shell: str | None) -> None:
        self.state.log_uzhas(
            action,
            job_id=job_id,
            sudo_requested=bool(sudo),
            shell=shell,
            command_sha256=hashlib.sha256(command.encode("utf-8", errors="replace")).hexdigest()
            if command else None,
        )
