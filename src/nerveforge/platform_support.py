"""Small, side-effect-free host capability detection for NerveForge."""
from __future__ import annotations

import os
import platform
import shutil
import sys
from pathlib import Path

# Every shell the bridge knows how to launch. ``kind`` tells uzhas_manager which
# argument layout to use, so adding a new host shell is a registry entry, not a
# new branch in the runner.
SHELL_REGISTRY: tuple[dict[str, str], ...] = (
    {"id": "bash", "label": "Bash", "kind": "posix"},
    {"id": "zsh", "label": "Zsh", "kind": "posix"},
    {"id": "sh", "label": "Sh", "kind": "posix"},
    {"id": "fish", "label": "Fish", "kind": "posix"},
    {"id": "powershell", "label": "PowerShell", "kind": "powershell"},
    {"id": "pwsh", "label": "PowerShell 7 (pwsh)", "kind": "powershell"},
    {"id": "cmd", "label": "Командная строка (CMD)", "kind": "cmd"},
    {"id": "wsl", "label": "WSL (Linux внутри Windows)", "kind": "wsl"},
    {"id": "wsl-bash", "label": "WSL: Bash", "kind": "wsl"},
)

POSIX_PATHS = ("/bin", "/usr/bin", "/usr/local/bin", "/opt/homebrew/bin")


def is_android() -> bool:
    return bool(os.environ.get("ANDROID_ROOT") or os.environ.get("TERMUX_VERSION") or
                os.path.isdir("/data/data/com.termux") or "android" in sys.platform.lower())


def is_windows() -> bool:
    return os.name == "nt" or sys.platform.startswith("win")


def is_linux() -> bool:
    return sys.platform.startswith("linux") and not is_android()


def is_macos() -> bool:
    return sys.platform == "darwin"


def system_name() -> str:
    """``linux``, ``windows``, ``darwin`` or ``android``, spelled one way.

    Callers used ``sys.platform``, ``os.name`` and their own tuples; release
    asset names and package-manager lookups need a single spelling.
    """
    if is_android():
        return "android"
    if is_windows():
        return "windows"
    if is_macos():
        return "darwin"
    return "linux"


def _first_existing(*candidates: str | None) -> str | None:
    for candidate in candidates:
        if candidate and (shutil.which(candidate) or Path(candidate).is_file()):
            return candidate
    return None


def _find_shell(name: str) -> str | None:
    """Locate a shell binary across PATH, Termux and common POSIX locations."""
    if is_windows():
        exe = shutil.which(name) or shutil.which(name + ".exe")
        if exe:
            return exe
        for base in ("C:/Program Files/Git/bin", "C:/Program Files/Git/usr/bin", "C:/Windows/System32"):
            candidate = Path(base) / (name + ".exe")
            if candidate.is_file():
                return str(candidate)
        return None
    termux = Path("/data/data/com.termux/files/usr/bin") / name
    direct = shutil.which(name)
    if direct:
        return direct
    if termux.is_file():
        return str(termux)
    for base in POSIX_PATHS:
        candidate = Path(base) / name
        if candidate.is_file():
            return str(candidate)
    return None


def _wsl_available() -> bool:
    return is_windows() and bool(shutil.which("wsl.exe") or shutil.which("wsl"))


def discover_shells() -> list[dict[str, str]]:
    """Return every shell installed on this host, in preference order."""
    found: list[dict[str, str]] = []
    for entry in SHELL_REGISTRY:
        shell_id, kind = entry["id"], entry["kind"]
        if kind == "wsl":
            if not _wsl_available():
                continue
            found.append(dict(entry))
            continue
        if kind == "cmd" and not is_windows():
            continue
        if kind == "powershell" and not is_windows():
            # PowerShell can legitimately be installed on Linux/macOS too.
            binary = shutil.which(shell_id) or shutil.which(shell_id + ".exe")
            if not binary:
                continue
            found.append({**entry, "path": binary})
            continue
        binary = _find_shell(shell_id)
        if not binary:
            continue
        found.append({**entry, "path": binary})
    return _dedupe_wsl(found)


def _dedupe_wsl(shells: list[dict[str, str]]) -> list[dict[str, str]]:
    """``wsl-bash`` is only useful when bare ``wsl`` is not offered first."""
    # The check used to be `item["id"] in ids` for the item itself, which is
    # always true; it now says what the docstring says.
    ids = {item["id"] for item in shells}
    return [item for item in shells if not (item["id"] == "wsl-bash" and "wsl" in ids)]


def available_shells() -> list[dict[str, str]]:
    return [{"id": item["id"], "label": item["label"]} for item in discover_shells()]


def shells_for_platform(shells: list[dict[str, str]] | None = None) -> list[dict[str, str]]:
    """Normalize a shell list for ``platform_info`` (used by tests and UI)."""
    if shells is None:
        return available_shells()
    return [{"id": item["id"], "label": item["label"]} for item in shells]


def shell_kind(shell_id: str | None) -> str | None:
    for item in SHELL_REGISTRY:
        if item["id"] == shell_id:
            return item["kind"]
    return None


def default_shell(shells: list[dict[str, str]] | None = None) -> str | None:
    shells = discover_shells() if shells is None else shells
    if not shells:
        return None
    if is_windows():
        for preferred in ("powershell", "pwsh", "cmd"):
            if any(item["id"] == preferred for item in shells):
                return preferred
        return shells[0]["id"]
    for preferred in ("bash", "zsh", "sh", "fish"):
        if any(item["id"] == preferred for item in shells):
            return preferred
    return shells[0]["id"]


def platform_info() -> dict:
    system = platform.system() or "Unknown"
    if is_windows():
        os_id = "windows"
        label = f"Windows {platform.release()}".strip()
    elif is_android():
        os_id = "android"
        label = f"Android (Termux) {platform.release()}".strip()
    elif is_macos():
        os_id = "macos"
        label = f"macOS {platform.release()}".strip()
    elif is_linux():
        os_id = "linux"
        label = f"Linux {platform.release()}".strip()
    else:
        os_id = "unsupported"
        label = system
    shells = shells_for_platform(available_shells())
    return {
        "os": os_id,
        "label": label,
        "architecture": platform.machine(),
        "shells": shells,
        "default_shell": default_shell(shells),
        "workspace_file_access": True,
        "workspace_command_sandbox": is_linux(),
        "systemd_actions": is_linux(),
        "screenshot": is_linux(),
        "termux_api": is_android() and bool(shutil.which("termux-toast") or shutil.which("termux-vibrate")),
        "wsl": _wsl_available(),
    }
