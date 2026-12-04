"""Approval queue: commands, plans and screenshots waiting for a human click."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from .. import config_manager as cfg
from .. import uzhas_manager as uzhas
from ..core.errors import Conflict, NotFound

COMMAND_TIMEOUT = 120
MAX_PLAN_STEPS = 8


def public_command(cmd: dict, local_ui: bool = False) -> dict:
    blocked = {"screenshot_path", "content", "old_hash"}
    if not local_ui:
        blocked.add("diff")
    return {k: v for k, v in cmd.items() if k not in blocked}


class ApprovalService:
    def __init__(self, state, screen_dir: Path, data_dir: Path):
        self.state = state
        self.screen_dir = Path(screen_dir)
        self.data_dir = Path(data_dir)

    # -- queue -----------------------------------------------------------
    def register(self, item: dict) -> dict:
        with self.state.lock:
            if self._busy_locked():
                raise Conflict("another command is pending or running; decide/finish it first")
            cid = str(uuid.uuid4())
            item.update({"id": cid, "status": "pending", "created_at": time.time(),
                         "output": None, "return_code": None})
            self.state.commands[cid] = item
            self.state.commands.evict_finished(keep=100)
            return item

    def _busy_locked(self) -> bool:
        if self.state.active_id is not None:
            return True
        return any(c.get("status") in ("pending", "executing")
                   for c in self.state.commands.values())

    def queue_command(self, data: dict) -> dict:
        kind = data.get("kind", "command")
        if kind not in ("command", "screenshot"):
            raise ValueError("kind must be command or screenshot")
        allowed_keys = {"kind", "command", "cwd", "shell"}
        if set(data) - allowed_keys:
            raise ValueError("unsupported command fields")
        text = data.get("command", "")
        shell = data.get("shell", uzhas.default_shell())
        max_command = self.state.limits.max_command
        if kind == "command" and (not isinstance(text, str) or not text.strip() or len(text) > max_command):
            raise ValueError(f"command must be 1–{max_command} characters")
        if kind == "command":
            if not isinstance(shell, str):
                raise ValueError("shell must be a supported shell id")
            try:
                uzhas.build_argv(text, shell, False)
            except uzhas.UzhasError as e:
                raise ValueError(str(e)) from e
        cwd = self._validated_cwd(data.get("cwd") or str(Path.home()))
        return self.register({
            "kind": kind,
            "command": text if kind == "command" else "",
            "shell": shell if kind == "command" else None,
            "cwd": cwd,
            "screenshot_path": None,
        })

    def queue_plan(self, data: dict) -> dict:
        raw_steps = data.get("steps")
        if not isinstance(raw_steps, list) or not 1 <= len(raw_steps) <= MAX_PLAN_STEPS:
            raise ValueError(f"steps must contain 1–{MAX_PLAN_STEPS} items")
        max_command = self.state.limits.max_command
        steps = []
        for index, raw in enumerate(raw_steps, 1):
            if not isinstance(raw, dict):
                raise ValueError(f"step {index} must be an object")
            if set(raw) - {"command", "cwd", "shell"}:
                raise ValueError(f"step {index}: unsupported fields")
            text = raw.get("command")
            shell = raw.get("shell", uzhas.default_shell())
            cwd = raw.get("cwd") or str(Path.home())
            if not isinstance(text, str) or not text.strip() or len(text) > max_command:
                raise ValueError(f"step {index}: command must be 1–{max_command} characters")
            if not isinstance(cwd, str) or len(cwd) > 1000:
                raise ValueError(f"step {index}: invalid cwd")
            if not isinstance(shell, str):
                raise ValueError(f"step {index}: shell must be a supported shell id")
            try:
                uzhas.build_argv(text, shell, False)
            except uzhas.UzhasError as e:
                raise ValueError(f"step {index}: {e}") from e
            cwd = self._validated_cwd(cwd)
            steps.append({"command": text, "cwd": cwd, "shell": shell})
        return self.register({"kind": "plan", "steps": steps, "step_results": [],
                              "current_step": 0})

    @staticmethod
    def _validated_cwd(cwd: str) -> str:
        if not isinstance(cwd, str) or len(cwd) > 1000:
            raise ValueError("invalid cwd")
        resolved = str(Path(cwd).expanduser())
        if not Path(resolved).is_dir():
            raise ValueError("cwd must be an existing directory")
        return resolved

    # -- decisions -------------------------------------------------------
    def approve(self, cid: str) -> dict:
        with self.state.lock:
            cmd = self.state.commands.get(cid)
            if not cmd:
                raise NotFound("not found")
            if cmd["status"] != "pending":
                raise Conflict("request is not pending")
            cmd["status"] = "executing"
            cmd["approved_at"] = time.time()
            self.state.active_id = cid
        try:
            self.state.executor.submit(self.execute, cid)
        except RuntimeError as exc:
            # A shut-down executor refuses new work. The request was already
            # marked executing and the queue owned by it, so without this the
            # bridge answered 500 and every later command got "another command
            # is pending or running" until a restart.
            with self.state.lock:
                cmd["status"] = "pending"
                cmd.pop("approved_at", None)
                if self.state.active_id == cid:
                    self.state.active_id = None
            raise Conflict(f"the bridge is shutting down; request kept pending ({exc})") from exc
        return {"id": cid, "status": "executing"}

    def reject(self, cid: str) -> dict:
        with self.state.lock:
            cmd = self.state.commands.get(cid)
            if not cmd:
                raise NotFound("not found")
            if cmd["status"] != "pending":
                raise Conflict("request is not pending")
            cmd["status"] = "rejected"
            cmd["finished_at"] = time.time()
        return {"id": cid, "status": "rejected"}

    # -- execution -------------------------------------------------------
    def execute(self, cid: str) -> None:
        with self.state.lock:
            cmd = self.state.commands.get(cid)
            if not cmd or cmd["status"] != "executing":
                self.state.active_id = None
                return
            kind = cmd["kind"]
        try:
            if kind == "command":
                code, output = self.run_shell(cmd)
                extra = {"return_code": code, "output": output}
            elif kind == "plan":
                extra = self._run_plan(cmd)
                code = extra["return_code"]
            elif kind == "config_edit":
                result = cfg.apply_edit(cmd["path"], cmd["content"], cmd.get("old_hash"))
                code = 0
                extra = {"return_code": 0, "output": json.dumps(result, ensure_ascii=False),
                         "backup": result.get("backup")}
            elif kind == "system_action":
                result = cfg.run_system_action(cmd["action"], cmd.get("unit"))
                code, extra = 0, {"return_code": 0, "output": json.dumps(result, ensure_ascii=False)}
            elif kind == "screenshot":
                code, output, screenshot_path = self.take_screenshot(cid)
                extra = {"return_code": code, "output": output, "screenshot_path": screenshot_path}
            else:
                raise RuntimeError("unsupported request kind")
            status = "done" if code == 0 else "error"
        except Exception as e:
            status = "error"
            extra = {"return_code": 1, "output": f"Операция остановлена: {e}"}
        with self.state.lock:
            cmd = self.state.commands.get(cid)
            if cmd:
                cmd.update(extra)
                cmd["status"] = status
                cmd["finished_at"] = time.time()
            self.state.active_id = None

    def run_shell(self, cmd: dict) -> tuple[int, str]:
        command = cmd["command"]
        # Bridge is intentionally not a privilege-escalation mechanism.
        if re.search(r"\bsudo\b", command):
            return 126, ("Отклонено: sudo через мост не поддерживается. "
                         "Выполните административную операцию вручную в локальном терминале.")
        cwd = Path(cmd.get("cwd") or str(Path.home())).expanduser()
        if not cwd.is_dir():
            return 126, f"Рабочая папка не найдена или не является каталогом: {cwd}"
        try:
            result = uzhas.run(command, COMMAND_TIMEOUT, False,
                               cmd.get("shell") or uzhas.default_shell(), cwd=cwd,
                               max_output=self.state.limits.max_output,
                               max_command=self.state.limits.max_command)
            output = result.get("output") or "(команда завершилась без вывода)"
            limit = self.state.limits.max_output
            if len(output) > limit:
                output = output[:limit] + "\n… вывод обрезан …"
            return int(result.get("return_code", 1)), output
        except Exception as e:
            return 126, f"Не удалось выполнить команду: {e}"

    def _run_plan(self, cmd: dict) -> dict:
        cid = cmd["id"]
        step_results = []
        code = 0
        for index, step in enumerate(cmd["steps"], 1):
            with self.state.lock:
                current = self.state.commands.get(cid)
                if current:
                    current["current_step"] = index
            step_code, step_output = self.run_shell(step)
            result = {"index": index, "command": step["command"], "cwd": step["cwd"],
                      "shell": step.get("shell", uzhas.default_shell()),
                      "return_code": step_code, "output": step_output,
                      "status": "done" if step_code == 0 else "error"}
            step_results.append(result)
            with self.state.lock:
                current = self.state.commands.get(cid)
                if current:
                    current["step_results"] = list(step_results)
            if step_code != 0:
                code = step_code
                break
        output = f"Выполнено шагов: {len(step_results)} из {len(cmd['steps'])}."
        if len(step_results) < len(cmd["steps"]):
            output += " Остальные шаги пропущены после ошибки."
        return {"return_code": code, "output": output, "step_results": step_results}

    def take_screenshot(self, cmd_id: str) -> tuple[int, str, str | None]:
        self.screen_dir.mkdir(parents=True, exist_ok=True)
        path = self.screen_dir / f"{cmd_id}.png"
        candidates = []
        if shutil.which("gnome-screenshot"):
            candidates.append(["gnome-screenshot", "-f", str(path)])
        if shutil.which("mate-screenshot"):
            candidates.append(["mate-screenshot", "-f", str(path)])
        if shutil.which("scrot"):
            candidates.append(["scrot", str(path)])
        if not candidates:
            return 127, "Не найдена утилита снимка экрана (gnome-screenshot, mate-screenshot или scrot).", None
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            return 1, ("Не найдена графическая сессия DISPLAY/WAYLAND_DISPLAY. "
                       "Запустите мост из терминала внутри графического сеанса."), None
        errors = []
        for argv in candidates:
            try:
                p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, timeout=20, text=True, errors="replace")
                if p.returncode == 0 and path.exists() and path.stat().st_size:
                    if path.stat().st_size > 20 * 1024 * 1024:
                        path.unlink(missing_ok=True)
                        return 1, "Скриншот превышает лимит 20 МБ.", None
                    return 0, f"Скриншот готов ({path.stat().st_size} байт).", str(path)
                errors.append(f"{' '.join(argv)}: {p.stdout.strip() or 'код ' + str(p.returncode)}")
            except Exception as e:
                errors.append(f"{' '.join(argv)}: {e}")
        return 1, "Не удалось сделать скриншот. " + " | ".join(errors), None
