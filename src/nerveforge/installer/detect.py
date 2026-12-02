"""Environment probes. Each returns a fact; none of them raises.

An installer that crashes on a missing binary is an installer that tells the
operator nothing. So every probe here returns either a value or `None`, and the
step that uses it decides what a `None` means.

The probes are separated from the steps for one practical reason: this is the
part that differs between CI, a development container, and the operator's
machine, and it is the part a test can fake without a filesystem or a network.
"""
from __future__ import annotations

import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

MINIMUM_PYTHON = (3, 10)


@dataclass(frozen=True)
class PythonInfo:
    """The interpreter that would run the bridge, and whether it is new enough."""

    executable: str
    version: tuple[int, int, int]

    @property
    def text(self) -> str:
        return ".".join(str(part) for part in self.version)

    @property
    def supported(self) -> bool:
        return self.version[:2] >= MINIMUM_PYTHON

    def as_dict(self) -> dict:
        return {"executable": self.executable, "version": self.text,
                "supported": self.supported}


def python_info(executable: str | None = None) -> PythonInfo:
    """The interpreter running this code, or the one named by `executable`."""
    if executable and Path(executable) != Path(sys.executable):
        return _probe_python(executable)
    return PythonInfo(sys.executable, tuple(sys.version_info[:3]))    # type: ignore[arg-type]


def _probe_python(executable: str) -> PythonInfo:
    """Ask another interpreter its version, without importing anything of ours."""
    try:
        done = subprocess.run(
            [executable, "-c",
             "import sys; print('%d.%d.%d' % sys.version_info[:3])"],
            capture_output=True, text=True, timeout=20, check=False)   # noqa: S603
    except (OSError, subprocess.SubprocessError):
        return PythonInfo(executable, (0, 0, 0))
    parts = (done.stdout or "").strip().split(".")
    try:
        version = tuple(int(part) for part in parts[:3])
    except ValueError:
        version = (0, 0, 0)
    if len(version) != 3:
        version = (0, 0, 0)
    return PythonInfo(executable, version)   # type: ignore[arg-type]


def candidates_for_python() -> list[str]:
    """Interpreters to try, best first, when the current one is too old.

    A 3.9 interpreter cannot install for a 3.10 bridge, so the installer has to
    be able to look around rather than only report that it is stuck.
    """
    names = ["python3.13", "python3.12", "python3.11", "python3.10", "python3", "python"]
    if platform.system() == "Windows":
        names = ["py", "python", "python3"]
    found: list[str] = []
    for name in names:
        path = shutil.which(name)
        if path and path not in found:
            found.append(path)
    return found


def find_supported_python(preferred: str | None = None) -> PythonInfo:
    """`preferred` if it is new enough, else the best candidate, else the current.

    The last resort is returned anyway, with `supported` false: the caller's
    step turns that into a failure with a remedy, which is more useful than an
    exception raised here.
    """
    current = python_info(preferred) if preferred else python_info()
    if current.supported:
        return current
    for path in candidates_for_python():
        probe = _probe_python(path)
        if probe.supported:
            return probe
    return current


def package_manager() -> str | None:
    """The system package manager, if this platform has one we know."""
    system = platform.system()
    if system == "Linux":
        for name in ("apt-get", "dnf", "pacman", "zypper", "apk"):
            if shutil.which(name):
                return name
        return None
    if system == "Darwin":
        return "brew" if shutil.which("brew") else None
    if system == "Windows":
        return "winget" if shutil.which("winget") else None
    return None


def is_termux() -> bool:
    """Termux sets PREFIX to its own usr directory, and nothing else does."""
    import os

    prefix = os.environ.get("PREFIX", "")
    return "com.termux" in prefix or bool(os.environ.get("TERMUX_VERSION"))


def cloudflared() -> str | None:
    """The cloudflared the bridge would use: its own download first, then PATH.

    The same order the tunnel provider uses, through the same function, so the
    installer cannot disagree with the panel about whether it is installed.
    """
    from ..tunnel import install as tunnel_install

    try:
        return tunnel_install.find_binary()
    except Exception:                      # noqa: BLE001 — a probe never raises
        return shutil.which("cloudflared") or shutil.which("cloudflared.exe")


def tailscale() -> str | None:
    return shutil.which("tailscale") or shutil.which("tailscale.exe")


def tunnel_clients() -> dict:
    """Both clients, with the path that would actually be executed."""
    return {"cloudflared": cloudflared(), "tailscale": tailscale()}


def writable_directory(path: Path) -> bool:
    """Whether a directory can be created and written to, without leaving junk."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".nerveforge-write-probe"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def desktop_environment() -> bool:
    """Whether a `.desktop` shortcut would mean anything on this machine."""
    import os

    if platform.system() != "Linux":
        return False
    if is_termux():
        return False
    return bool(os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("DISPLAY")
                or os.environ.get("WAYLAND_DISPLAY"))


def admin() -> bool:
    """Whether this process is elevated. Windows and POSIX disagree on how."""
    import os

    if os.name == "nt":                       # pragma: no cover - Windows only
        import ctypes

        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except (AttributeError, OSError):
            return False
    return hasattr(os, "geteuid") and os.geteuid() == 0
