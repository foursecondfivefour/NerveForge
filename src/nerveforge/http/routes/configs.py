"""Config edits, systemd actions and YOLO read-only reports."""
from __future__ import annotations

from ...core.errors import BadRequest, Forbidden, TooManyRequests
from ..router import RouteTable


def post_config_edit(handler, path):
    try:
        result = handler.app.configs.queue_edit(handler.read_json())
    except ValueError as e:
        raise BadRequest(str(e)) from e
    return handler.send_json(result, 202)


def post_system_action(handler, path):
    try:
        result = handler.app.configs.queue_system_action(handler.read_json())
    except ValueError as e:
        raise BadRequest(str(e)) from e
    return handler.send_json(result, 202)


def post_yolo(handler, path):
    try:
        result = handler.app.configs.yolo_run(handler.read_json())
    except PermissionError as e:
        raise Forbidden(str(e)) from e
    except TimeoutError as e:
        raise TooManyRequests(str(e)) from e
    except ValueError as e:
        raise BadRequest(str(e)) from e
    return handler.send_json(result)


def register(table: RouteTable, ctx) -> None:
    table.add("config_edit", post_config_edit, methods=("POST",), exact=("/api/config-edits",))
    table.add("system_action", post_system_action, methods=("POST",), exact=("/api/system-actions",))
    table.add("yolo_run", post_yolo, methods=("POST",), exact=("/api/yolo/run",))
