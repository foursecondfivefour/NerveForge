"""Explicit, locally armed shell runner with timeout and process-tree cancellation."""
from __future__ import annotations

import shlex
import shutil
import subprocess
import time
from pathlib import Path
from threading import Event

from . import platform_support as host
from .core.command import CommandError, check_command, check_timeout
from .core.console import CHILD_IO, child_env
from .core.limits import Limits
from .core.process import process_options, terminate_process_tree

MAX_OUTPUT = 50 * 1024 * 1024
#: How long to wait for the pipe to close after the process tree was stopped.
DRAIN_SECONDS = 5.0
#: The runner is the last line before a shell sees the string. Callers normally
#: enforce the operator-configured limit first; this is the backstop if one
#: does not, and it uses the same default so the two cannot disagree.
MAX_COMMAND = Limits().max_command


class UzhasError(ValueError):
    pass



def set_limits(max_output: int | None = None) -> dict:
    global MAX_OUTPUT
    if max_output is not None and isinstance(max_output, int) and max_output > 0:
        MAX_OUTPUT = max_output
    return {"max_output_bytes": MAX_OUTPUT}

def _shorten(output: str, limit: int | None = None) -> str:
    limit = limit or MAX_OUTPUT
    return output if len(output) <= limit else output[:limit] + "\n… вывод обрезан …"


def _drain(proc: subprocess.Popen) -> str:
    """What a stopped command printed, even when its pipe never closes.

    `terminate_process_tree` stops the process group. A grandchild that left
    the group (`setsid`, `nohup ... &`, a daemon) keeps the stdout pipe open,
    and `communicate` then times out: the timeout or cancellation used to end as
    `UzhasError("Не удалось выполнить команду")` and the output was lost. Take
    what was read so far and close the pipe instead.
    """
    try:
        output, _ = proc.communicate(timeout=DRAIN_SECONDS)
        return output or ""
    except subprocess.TimeoutExpired as exc:
        partial = exc.output or b""
        text = partial.decode("utf-8", "replace") if isinstance(partial, bytes) else str(partial)
        try:
            if proc.stdout is not None:
                proc.stdout.close()
            proc.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return text + "\n(фоновый процесс вне группы держал вывод открытым; чтение прекращено)"


def supported_shells() -> set[str]:
    return {item["id"] for item in host.available_shells()}


def default_shell() -> str | None:
    return host.default_shell()


def _resolve_executable(chosen: str) -> str:
    """Find the selected shell (PATH, Termux paths, Git-for-Windows, WSL)."""
    if chosen in ("wsl", "wsl-bash"):
        binary = shutil.which("wsl.exe") or shutil.which("wsl")
        if not binary:
            raise UzhasError("WSL не установлен на этой системе")
        return binary
    # PowerShell answers to both its versioned and its short name.
    candidates = [chosen]
    if chosen == "powershell":
        candidates = ["pwsh.exe", "pwsh", "powershell.exe", "powershell"]
    elif chosen == "cmd":
        candidates = ["cmd.exe", "cmd"]
    for candidate in candidates:
        binary = shutil.which(candidate)
        if binary:
            return binary
    termux = Path("/data/data/com.termux/files/usr/bin") / chosen
    if termux.is_file():
        return str(termux)
    for base in ("/bin", "/usr/bin", "/usr/local/bin", "/opt/homebrew/bin"):
        candidate = Path(base) / chosen
        if candidate.is_file():
            return str(candidate)
    raise UzhasError(f"Не найден {chosen}")


def build_argv(command: str, shell: str | None = None, sudo: bool = False) -> list[str]:
    """Resolve a user-selected shell without invoking an extra implicit shell."""
    chosen = shell or default_shell()
    if not chosen:
        raise UzhasError("На этой системе не обнаружена поддерживаемая командная оболочка")
    if chosen not in supported_shells():
        raise UzhasError(f"Оболочка {chosen!r} недоступна на этой системе")
    kind = host.shell_kind(chosen) or "posix"
    windows_kind = kind in ("cmd", "powershell", "wsl")
    if windows_kind and sudo:
        raise UzhasError("Повышение прав Windows не поддерживается. "
                         "Агент работает только от текущего пользователя.")
    executable = _resolve_executable(chosen)

    if kind == "cmd":
        return [executable, "/d", "/s", "/c", command]
    if kind == "powershell":
        return [executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command]
    if kind == "wsl":
        # `wsl` runs the command in the distribution's default shell;
        # `wsl-bash` forces Bash so POSIX syntax works from the panel.
        if chosen == "wsl-bash":
            return [executable, "-e", "bash", "-lc", command]
        return [executable, "-e", "sh", "-lc", command]
    if sudo:
        if host.is_windows():
            raise UzhasError("Повышение прав Windows не поддерживается. Агент работает только от текущего пользователя.")
        sudo_bin = shutil.which("sudo") or shutil.which("tsu") or shutil.which("su")
        if not sudo_bin:
            raise UzhasError("Запрошен sudo, но команда sudo/tsu/su не найдена")
        helper_name = Path(sudo_bin).name.lower()
        if helper_name == "sudo":
            return [sudo_bin, "-n", "--", executable, "-c", command]
        # su/tsu take one command string that the target shell parses:
        # quote the shell path and the user command to avoid injection.
        return [sudo_bin, "-c", f"{shlex.quote(executable)} -c {shlex.quote(command)}"]
    return [executable, "-lc", command]


def _child_environment() -> dict[str, str]:
    env = child_env()
    for k in list(env.keys()):
        if k.startswith("NERVEFORGE_TEST_SECRET"):
            del env[k]
    if host.is_windows():
        env.setdefault("SYSTEMROOT", r"C:\Windows")
        env.setdefault("PATH", r"C:\Windows\System32;C:\Windows")
        env.setdefault("COMSPEC", env["SYSTEMROOT"] + r"\System32\cmd.exe")
    else:
        env.setdefault("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
        env.setdefault("HOME", str(Path.home()))
    return env


def run(command: str, timeout_seconds: int, sudo: bool = False,
        shell: str | None = None, cancel_event: Event | None = None,
        cwd: str | Path | None = None, *, max_output: int | None = None,
        max_command: int | None = None) -> dict:
    """Run one command. ``max_output``/``max_command`` are the caller's limits.

    They used to be module globals that only ``bridge.set_limits`` updated, so a
    limit changed through ``POST /api/limits`` (the panel, the API) never reached
    this runner: full-access output was cut at the old 50 MiB, and a command
    longer than 40 MiB was refused here after the service had accepted it.
    """
    out_limit = max_output or MAX_OUTPUT
    try:
        check_command(command, max_command or MAX_COMMAND)
        check_timeout(timeout_seconds)
    except CommandError as e:
        raise UzhasError(str(e)) from e
    if not isinstance(sudo, bool):
        raise UzhasError("sudo должен быть boolean")
    if cancel_event is not None and cancel_event.is_set():
        return {"status": "cancelled", "return_code": 130, "output": "Доступ отключён до запуска команды.",
                "timeout_seconds": timeout_seconds, "shell": shell or default_shell(), "sudo_requested": sudo}
    argv = build_argv(command, shell, sudo)
    working_directory = Path(cwd).expanduser() if cwd is not None else Path.home()
    if not working_directory.is_dir():
        raise UzhasError(f"Рабочая папка не найдена или не является каталогом: {working_directory}")
    kwargs = {"cwd": str(working_directory), "env": _child_environment(),
              "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE,
              "stderr": subprocess.STDOUT, **CHILD_IO, **process_options()}
    proc = None
    try:
        proc = subprocess.Popen(argv, **kwargs)
        deadline = time.monotonic() + timeout_seconds
        while True:
            if cancel_event is not None and cancel_event.is_set():
                terminate_process_tree(proc)
                output = _drain(proc)
                return {"status": "cancelled", "return_code": 130,
                        "output": _shorten((output or "") + "\nЗапуск и дочерние процессы остановлены: удалённый доступ выключен.", out_limit),
                        "timeout_seconds": timeout_seconds, "shell": shell or default_shell(), "sudo_requested": sudo}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                terminate_process_tree(proc)
                output = _drain(proc)
                return {"status": "timeout", "return_code": 124,
                        "output": _shorten((output or "") + f"\nОстановлено по таймауту {timeout_seconds} секунд.", out_limit),
                        "timeout_seconds": timeout_seconds, "shell": shell or default_shell(), "sudo_requested": sudo}
            try:
                output, _ = proc.communicate(timeout=min(0.25, remaining))
                output = _shorten(output or "(без вывода)", out_limit)
                return {"status": "done" if proc.returncode == 0 else "error",
                        "return_code": proc.returncode, "output": output,
                        "timeout_seconds": timeout_seconds, "shell": shell or default_shell(), "sudo_requested": sudo}
            except subprocess.TimeoutExpired:
                continue
    except Exception as e:
        if proc and proc.poll() is None:
            terminate_process_tree(proc)
        raise UzhasError(f"Не удалось выполнить команду: {e}") from e
