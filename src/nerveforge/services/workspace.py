"""Workspace file access (YOLO-gated), sandboxed runs and public uploads."""
from __future__ import annotations

import time
import uuid

from .. import workspace_manager as ws
from ..core.errors import Forbidden, TooManyRequests

MAX_TIMEOUT = 3600


class WorkspaceService:
    def __init__(self, state):
        self.state = state

    def _require_unlock(self) -> None:
        if not self.state.workspace_allowed() and not self.state.uzhas_state()["armed"]:
            raise Forbidden("Project YOLO или полный доступ выключены")

    def _require_slot(self) -> None:
        if not self.state.take_workspace_slot():
            raise TooManyRequests("Project YOLO limit: 60 requests per minute")

    def handle(self, path: str, data: dict) -> dict:
        self._require_unlock()
        self._require_slot()
        try:
            if path == "/api/workspace/list":
                if set(data) - {"path"}:
                    raise ValueError("only path is accepted")
                result = ws.list_files(data.get("path", "."))
                self.state.log_workspace("list", str(data.get("path", ".")))
                return {"ok": True, "result": result}
            if path == "/api/workspace/read":
                if set(data) != {"path"}:
                    raise ValueError("path is required; no other fields are accepted")
                result = ws.read_file(data["path"])
                self.state.log_workspace("read", data["path"])
                return {"ok": True, "result": result}
            if path == "/api/workspace/write":
                if set(data) != {"path", "content"}:
                    raise ValueError("path and content are required")
                result = ws.write_file(data["path"], data["content"])
                self.state.log_workspace("write", data["path"])
                return {"ok": True, "result": result}
            if path == "/api/workspace/run":
                return self._run(data)
            return {"error": "unknown workspace endpoint", "_status": 404}
        except ws.WorkspaceError as e:
            self.state.log_workspace("request-error", path.rsplit("/", 1)[-1])
            raise ValueError(str(e)) from e

    def _run(self, data: dict) -> dict:
        if set(data) != {"command", "timeout_seconds"}:
            raise ValueError("command and timeout_seconds are required")
        command = data["command"]
        timeout_seconds = data["timeout_seconds"]
        max_command = self.state.limits.max_command
        if not isinstance(command, str) or not command.strip() or len(command) > max_command:
            raise ValueError(f"command must be 1–{max_command} characters")
        if (not isinstance(timeout_seconds, int) or isinstance(timeout_seconds, bool)
                or not 1 <= timeout_seconds <= MAX_TIMEOUT):
            raise ValueError(f"timeout_seconds must be an integer from 1 to {MAX_TIMEOUT}")
        job_id = str(uuid.uuid4())
        with self.state.lock:
            self.state.workspace_jobs.evict_finished(keep=80)
            self.state.workspace_jobs[job_id] = {"id": job_id, "status": "queued",
                                                 "created_at": time.time(),
                                                 "timeout_seconds": timeout_seconds}
        self.state.log_workspace("run-queued", job_id)
        self.state.executor.submit(self.execute_job, job_id, command, timeout_seconds)
        return {"ok": True, "id": job_id, "status": "queued", "timeout_seconds": timeout_seconds}

    def execute_job(self, job_id: str, command: str, timeout_seconds: int) -> None:
        state = self.state
        with state.lock:
            job = state.workspace_jobs.get(job_id)
            if not job:
                return
            if not state.yolo_enabled:
                job.update({"status": "error", "return_code": 403,
                            "output": "Project YOLO был выключен до старта задачи.",
                            "finished_at": time.time()})
                return
            job["status"] = "running"
            job["started_at"] = time.time()
        try:
            result = ws.run_command(command, timeout_seconds)
        except Exception as e:
            result = {"status": "error", "return_code": 1, "output": str(e)}
        with state.lock:
            job = state.workspace_jobs.get(job_id)
            if job:
                job.update(result)
                job["finished_at"] = time.time()
        state.log_workspace("run-finished", job_id)

    def get_job(self, job_id: str) -> dict | None:
        job = self.state.workspace_jobs.get(job_id)
        return dict(job) if job else None

    # -- anonymous, token-less, create-only uploads -----------------------
    def public_upload(self, path: str, data: dict) -> dict:
        if not self.state.take_public_slot():
            raise TooManyRequests("anonymous upload limit reached")
        if set(data) != {"filename", "content"}:
            raise ValueError("filename and content are required")
        result = ws.create_public_asset(data["filename"], data["content"])
        self.state.log_workspace("anonymous-asset-created", result["path"])
        return {"ok": True, "result": result}


__all__ = ["WorkspaceService"]
