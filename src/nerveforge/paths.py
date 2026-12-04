"""Per-user NerveForge locations without third-party dependencies."""
from __future__ import annotations

import os
from pathlib import Path


def _override(name: str) -> Path | None:
    """An absolute directory from the environment, or ``None``.

    ``NERVEFORGE_DATA_DIR`` was set by the Dockerfile, the compose file and the
    Ansible role, and read by nothing: in a container the token, the passphrase
    and every audit log stayed in the home directory, outside the `/data`
    volume, and a recreated container came back with a new token and no
    history. A relative value is ignored rather than resolved against whatever
    the working directory happens to be.
    """
    value = os.environ.get(name, "").strip()
    if not value:
        return None
    path = Path(value).expanduser()
    return path if path.is_absolute() else None


def config_dir() -> Path:
    override = _override("NERVEFORGE_CONFIG_DIR")
    if override is not None:
        return override
    home = Path.home()
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", str(home / "AppData" / "Roaming"))) / "NerveForge"
    return home / ".config" / "nerveforge"


def data_dir() -> Path:
    override = _override("NERVEFORGE_DATA_DIR")
    if override is not None:
        return override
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
    import tempfile

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # A unique name (mkstemp creates it 0600): with one fixed `<name>.tmp`, two
    # writers — the bridge and the tunnel CLI both mint and save — removed each
    # other's file and one of them failed on O_EXCL or on the rename.
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        from .core.atomic import replace

        replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
    # The fixed name older releases used; a crash could leave it behind.
    try:
        path.with_name(path.name + ".tmp").unlink()
    except OSError:
        pass
    try:
        secure_chmod(path, 0o600)
    except OSError:
        pass
