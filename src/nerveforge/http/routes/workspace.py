"""Workspace operations plus the anonymous public drop box."""
from __future__ import annotations

from ... import workspace_manager as ws
from ...core.errors import BadRequest, Forbidden, TooManyRequests
from ..router import RouteTable

PUBLIC_PATHS = ("/api/public/assets", "/api/public/scripts")


def post_workspace(handler, path):
    service = handler.app.workspace
    try:
        result = service.handle(path, handler.read_json())
    except (Forbidden, TooManyRequests):
        raise
    except ValueError as e:
        raise BadRequest(str(e)) from e
    status = result.pop("_status", 200)
    if status == 202:
        return handler.send_json(result, 202)
    return handler.send_json(result, status)


def post_public(handler, path):
    service = handler.app.workspace
    try:
        result = service.public_upload(path, handler.read_json())
    except TooManyRequests as e:
        return handler.send_public_json({"error": e.message}, 429)
    except ws.WorkspaceError as e:
        status = 409 if "already exists" in str(e).lower() else 400
        return handler.send_public_json({"error": str(e)}, status)
    except ValueError as e:
        return handler.send_public_json({"error": str(e)}, 400)
    except Exception:
        return handler.send_public_json({"error": "upload failed"}, 500)
    return handler.send_public_json(result, 201)


def options_public(handler, path):
    return handler.send_bytes(b"", "text/plain; charset=utf-8", 204, extra_headers={
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type",
        "Access-Control-Max-Age": "300",
    })


def register(table: RouteTable, ctx) -> None:
    table.add("workspace", post_workspace, methods=("POST",), prefixes=("/api/workspace/",))
    table.add("public_upload", post_public, methods=("POST",), public=True, exact=PUBLIC_PATHS)
    table.add("public_preflight", options_public, methods=("OPTIONS",), public=True, exact=PUBLIC_PATHS)
