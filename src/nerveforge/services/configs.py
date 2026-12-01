"""Configuration editing, systemd actions and read-only YOLO reports."""
from __future__ import annotations

import hashlib
import re

from .. import config_manager as cfg

SYSTEM_ACTIONS = ("daemon_reload", "restart_service", "user_daemon_reload", "restart_user_service")


class ConfigService:
    def __init__(self, state, config_monitor, config_edit_hook):
        self.state = state
        self.monitor = config_monitor
        self.config_edit_hook = config_edit_hook

    # -- read-only reports (YOLO allowlist) -------------------------------
    def yolo_action(self, data: dict) -> dict:
        action = data.get("action")
        if action == "hardware_report":
            return cfg.hardware_report()
        if action == "system_report":
            return cfg.system_report()
        if action == "config_scan":
            return self.monitor.scan()
        if action == "config_events":
            return self.monitor.state()
        if action == "service_status":
            return cfg.service_status(str(data.get("unit", "")), str(data.get("scope", "system")))
        raise ValueError("action is not on the YOLO read-only allowlist")

    def yolo_run(self, data: dict) -> dict:
        allowed_keys = {"action", "unit", "scope"}
        if set(data) - allowed_keys:
            raise ValueError("YOLO accepts only allowlisted action parameters; shell commands are not accepted")
        if not self.state.workspace_allowed():
            raise PermissionError("YOLO read-only mode is disabled in the local panel")
        if not self.state.take_yolo_slot():
            raise TimeoutError("YOLO limit: 10 read-only requests per minute")
        action = data.get("action")
        try:
            result = self.yolo_action(data)
        finally:
            self.state.log_yolo(str(action))
        return {"ok": True, "action": action, "result": result}

    # -- edits -----------------------------------------------------------
    def queue_edit(self, data: dict) -> dict:
        raw_path = data.get("path")
        content = data.get("content")
        if not isinstance(raw_path, str) or not isinstance(content, str):
            raise ValueError("path and content must be strings")
        path_obj, scope, system = cfg.allowed_config_path(raw_path, for_edit=True)
        old = cfg.read_config(path_obj, system=system) if path_obj.exists() else None
        old_hash = hashlib.sha256(old.encode("utf-8")).hexdigest() if old is not None else None
        validation = cfg.validate_text(path_obj, content)
        if system:
            cfg.ensure_admin()
        diff = cfg.diff_text(path_obj, old or "", content)
        if diff == "(изменений нет)":
            raise ValueError("файл уже содержит предложенный текст")
        item = self.config_edit_hook({"kind": "config_edit", "path": str(path_obj), "scope": scope,
                                      "content": content, "old_hash": old_hash,
                                      "diff": diff, "validation": validation})
        print(f"[ВНИМАНИЕ] Запрошено изменение системного файла: {raw_path}. "
              f"Поставлено в очередь подтверждений пользователя (id: {item['id'][:8]}).", flush=True)
        return {"id": item["id"], "status": item["status"], "kind": item["kind"],
                "path": item["path"], "validation": validation}

    def queue_system_action(self, data: dict) -> dict:
        action = data.get("action")
        unit = data.get("unit")
        if action not in SYSTEM_ACTIONS:
            raise ValueError("unsupported systemd action")
        if action in ("restart_service", "restart_user_service") and (
                not isinstance(unit, str) or not re.fullmatch(r"[A-Za-z0-9_.@:-]+\.service", unit)):
            raise ValueError("unit must be a .service name without a path")
        if action in ("daemon_reload", "restart_service"):
            cfg.ensure_admin()
        item = self.config_edit_hook({"kind": "system_action", "action": action, "unit": unit})
        print(f"[ВНИМАНИЕ] Запрошено системное действие / служба: {action}. "
              f"Поставлено в очередь подтверждений пользователя (id: {item['id'][:8]}).", flush=True)
        return {"id": item["id"], "status": item["status"], "kind": item["kind"]}

    def scan(self) -> dict:
        return self.monitor.scan()

    def state(self) -> dict:
        return self.monitor.state()


__all__ = ["ConfigService"]
