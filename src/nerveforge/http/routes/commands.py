"""Approval queue: /api/commands, /api/plans, approve/reject, screenshots."""
from __future__ import annotations

import re
from pathlib import Path

from ...core.errors import BadRequest, NotFound
from ..router import RouteTable

COMMAND_PREFIX = "/api/commands/"
APPROVE_RE = re.compile(r"^/api/commands/[^/]+/approve$")
REJECT_RE = re.compile(r"^/api/commands/[^/]+/reject$")
WORKSPACE_JOB_PREFIX = "/api/workspace/jobs/"


def _local_ui(handler) -> bool:
    peer = bool(handler.client_address) and handler.client_address[0] in ("127.0.0.1", "::1")
    host = handler.headers.get("Host", "").startswith(("127.0.0.1", "localhost"))
    return peer and host


def post_commands(handler, path):
    service = handler.app.approval
    try:
        item = service.queue_command(handler.read_json())
    except ValueError as e:
        raise BadRequest(str(e)) from e
    print(f"[queue] {item['kind']} {item['id'][:8]}", flush=True)
    return handler.send_json({"id": item["id"], "status": item["status"], "kind": item["kind"]}, 202)


def post_plans(handler, path):
    service = handler.app.approval
    try:
        item = service.queue_plan(handler.read_json())
    except ValueError as e:
        raise BadRequest(str(e)) from e
    print(f"[queue] plan {item['id'][:8]} ({len(item['steps'])} steps)", flush=True)
    return handler.send_json({"id": item["id"], "status": "pending", "kind": "plan",
                              "steps": len(item["steps"])}, 202)


def get_command(handler, path):
    state = handler.app.state
    rest = path[len(COMMAND_PREFIX):]
    if rest.endswith("/screenshot"):
        cmd_id = rest[:-len("/screenshot")].strip("/")
        with state.lock:
            cmd = state.commands.get(cmd_id)
            img = cmd.get("screenshot_path") if cmd else None
        if not img or not Path(img).is_file():
            raise NotFound("screenshot not found")
        return handler.send_bytes(Path(img).read_bytes(), "image/png")
    cmd_id = rest.strip("/")
    with state.lock:
        cmd = state.commands.get(cmd_id)
        if not cmd:
            raise NotFound("not found")
        from ...services.approval import public_command
        return handler.send_json(public_command(cmd, _local_ui(handler)))


def get_workspace_job(handler, path):
    job_id = path[len(WORKSPACE_JOB_PREFIX):].strip("/")
    job = handler.app.workspace.get_job(job_id)
    if not job:
        raise NotFound("not found")
    return handler.send_json(job)


def post_approve(handler, path):
    cid = path[len(COMMAND_PREFIX):-len("/approve")].strip("/")
    return handler.send_json(handler.app.approval.approve(cid), 202)


def post_reject(handler, path):
    cid = path[len(COMMAND_PREFIX):-len("/reject")].strip("/")
    return handler.send_json(handler.app.approval.reject(cid))


def post_screenshot(handler, path):
    """Queue a screenshot request through the same approval flow."""
    item = handler.app.approval.register({"kind": "screenshot", "command": "",
                                          "shell": None, "cwd": str(Path.home()),
                                          "screenshot_path": None})
    return handler.send_json({"id": item["id"], "status": item["status"], "kind": "screenshot"}, 202)


def register(table: RouteTable, ctx) -> None:
    table.add("commands_queue", post_commands, methods=("POST",), exact=("/api/commands",))
    table.add("plans_queue", post_plans, methods=("POST",), exact=("/api/plans",))
    table.add("command_approve", post_approve, methods=("POST",), pattern=APPROVE_RE)
    table.add("command_reject", post_reject, methods=("POST",), pattern=REJECT_RE)
    table.add("command_get", get_command, methods=("GET",), prefixes=(COMMAND_PREFIX,))
    table.add("workspace_job", get_workspace_job, methods=("GET",), prefixes=(WORKSPACE_JOB_PREFIX,))
