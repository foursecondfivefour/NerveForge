"""Per-user NerveForge locations without third-party dependencies."""
from __future__ import annotations

import os
from pathlib import Path


def config_dir() -> Path:
    home = Path.home()
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", str(home / "AppData" / "Roaming"))) / "NerveForge"
    return home / ".config" / "nerveforge"


def data_dir() -> Path:
    home = Path.home()
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local"))) / "NerveForge" / "data"
    return home / ".local" / "share" / "nerveforge"


def workspace_dir() -> Path:
    configured = os.environ.get("NERVEFORGE_WORKSPACE", "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path.home() / "NerveForgeProjects"


def secure_chmod(path: Path, mode: int) -> None:
    """Set POSIX mode bits; Windows ACLs are inherited and are not chmod-managed."""
    if os.name != "nt":
        path.chmod(mode)


def write_secret(path: Path, text: str) -> None:
    """Replace ``path`` with ``text`` so that no one else can ever read it.

    ``write_text`` followed by ``chmod`` leaves a fresh credential at the umask
    (usually 0644) between the two calls. The token and the passphrase were both
    written that way. A temporary file created 0600 and renamed over the target
    has no such window, and a reader sees the old value or the new one.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.unlink()
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, path)
    try:
        secure_chmod(path, 0o600)
    except OSError:
        pass
