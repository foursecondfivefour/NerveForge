"""The things the installer leaves behind: a shortcut, a launcher, a first start.

Kept out of `actions` because these are the parts a test can inspect as files
rather than as process state: a `.desktop` entry is a string, a launcher is a
string, and a start is a call into the tunnel CLI that is replaced in tests.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

DESKTOP_NAME = "nerveforge.desktop"


# -- the launcher script -----------------------------------------------------
LAUNCHER = """#!/usr/bin/env python3
\"\"\"Run NerveForge from {root} without activating anything.

Written by the NerveForge installer. It exists so that `nerveforge` means the
same thing in every shell, including the ones that have never heard of this
project. Delete it, or run `nerveforge install --uninstall`, to remove it.
\"\"\"
import runpy
import sys

ROOT = {root!r}
sys.path.insert(0, ROOT + "/src")
runpy.run_module("nerveforge", run_name="__main__")
"""


def write_launcher(target: Path, root: Path, python: str) -> Path:
    """Write an executable Python launcher.

    A Python file rather than a shell script on purpose: the project already
    requires Python, the shebang is the only line that differs between systems,
    and on Windows the `.py` association is what makes it double-clickable.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    text = LAUNCHER.format(root=str(root).replace("\\", "/"))
    if target.suffix in (".exe", ".cmd", ".bat"):
        # Windows will not run a shebang: wrap the Python file instead. The
        # errorlevel is passed on and the window is held open on failure, so a
        # broken install says so instead of flashing a console and vanishing.
        target.write_text(
            "@echo off\r\n"
            f'"{python}" "%~dp0nerveforge.py" %*\r\n'
            "if errorlevel 1 (\r\n"
            "  echo NerveForge stopped with an error. See docs/DEVELOPMENT.md.\r\n"
            "  pause\r\n"
            ")\r\n"
            "exit /b %errorlevel%\r\n",
            encoding="utf-8")
        script = target.with_suffix(".py")
        script.write_text(text, encoding="utf-8")
        return target
    target.write_text(text, encoding="utf-8")
    make_executable(target)
    return target


def make_executable(path: Path) -> None:
    """chmod +x, keeping the rest of the mode; nothing to do on Windows.

    The one implementation: `actions` had its own copy that added the bits,
    while this one forced 0755 over whatever the file had.
    """
    if sys.platform.startswith("win"):
        return
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def command_targets() -> Path | None:
    """The first per-user directory on `PATH` where a `nerveforge` command belongs.

    "Belongs to this user" is a short list, not "anywhere under home": a folder
    called `bin` inside a project is `~/repo/src/bin`, and dropping a launcher in
    a project's build output is a surprise, not an install. Only the conventional
    per-user directories count, and only if they are already on `PATH` — editing
    a shell profile is how installers break shells, and this one will not do it.
    """
    import os

    # `.cmd`, not `.exe`: `write_launcher` writes a batch file for either name,
    # and a batch file called `nerveforge.exe` is "not a valid Win32
    # application" — the command the installer put on PATH never ran.
    name = "nerveforge.cmd" if os.name == "nt" else "nerveforge"
    home = Path.home()
    candidates = [home / ".local" / "bin", home / "bin"]
    if os.name == "nt":
        # %LOCALAPPDATA%\Microsoft\WindowsApps is the per-user shim folder.
        local = os.environ.get("LOCALAPPDATA")
        if local:
            candidates.insert(0, Path(local) / "Microsoft" / "WindowsApps")
    on_path = {path.expanduser() for path in
               (Path(entry) for entry in os.environ.get("PATH", "").split(os.pathsep) if entry)}
    for candidate in candidates:
        try:
            if candidate in on_path and candidate.is_dir():
                return candidate / name
        except OSError:
            continue
    return None


# -- the desktop shortcut ----------------------------------------------------
def desktop_quote(value: str) -> str:
    """Quote a value for a `.desktop` Exec line, which is not a shell but is close."""
    escaped = (value.replace("\\", "\\\\").replace('"', '\\"')
               .replace("`", "\\`").replace("$", "\\$"))
    return f'"{escaped}"'


def desktop_entry(root: Path, python: str) -> str:
    """The `.desktop` file as a string, so a test can read it without a desktop."""
    icon = root / "assets" / "nerveforge-mark.png"
    return (
        "[Desktop Entry]\n"
        "Version=1.0\n"
        "Type=Application\n"
        "Name=NerveForge\n"
        "Comment=Start the bridge and its tunnel (Cloudflare or Tailscale)\n"
        f"Exec={desktop_quote(python)} {desktop_quote((root / 'run.py').as_posix())}\n"
        f"Path={root.as_posix()}\n"
        + (f"Icon={icon}\n" if icon.is_file() else "")
        + "Terminal=true\n"
        "Categories=Network;Utility;\n"
    )


def write_shortcut(root: Path, python: str, *, dry_run: bool = False) -> list[Path]:
    """Write the application-menu entry and, if there is one, a desktop icon."""
    applications = Path.home() / ".local" / "share" / "applications"
    targets = [applications / DESKTOP_NAME]
    xdg = shutil.which("xdg-user-dir")
    if xdg:
        try:
            done = subprocess.run([xdg, "DESKTOP"], capture_output=True, text=True,  # noqa: S603
                                  timeout=10, check=False)
            desktop = Path((done.stdout or "").strip()) if done.returncode == 0 else None
            if desktop and desktop.is_dir():
                targets.append(desktop / "NerveForge.desktop")
        except (OSError, subprocess.SubprocessError):
            pass
    if dry_run:
        return targets
    entry = desktop_entry(root, python)
    for target in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(entry, encoding="utf-8")
        make_executable(target)
    return targets


def remove_shortcut() -> list[Path]:
    """Delete the entries `write_shortcut` creates, and only those."""
    removed = []
    for folder in (Path.home() / ".local" / "share" / "applications",
                   _xdg_desktop_dir()):
        if folder is None:
            continue
        for name in (DESKTOP_NAME, "NerveForge.desktop"):
            target = folder / name
            if target.is_file():
                target.unlink()
                removed.append(target)
    return removed


def _xdg_desktop_dir() -> Path | None:
    xdg = shutil.which("xdg-user-dir")
    if not xdg:
        return None
    try:
        done = subprocess.run([xdg, "DESKTOP"], capture_output=True, text=True,  # noqa: S603
                              timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    path = Path((done.stdout or "").strip()) if done.returncode == 0 else None
    return path if path and path.is_dir() else None


# -- the first start ---------------------------------------------------------
def start_bridge(ctx, step):
    """Hand over to the tunnel CLI, which owns the banner, the ports and Ctrl+C.

    `run.py` is preferred over importing the CLI so that the started process is
    the same one a person gets by typing it: no import-time state from the
    installer leaks into the bridge.
    """
    root = ctx.root
    entry = root / "run.py"
    env = None
    if entry.is_file():
        argv = [ctx.python().executable, str(entry)]
    else:
        # `-m nerveforge` from a checkout needs `src` on the path; without it
        # the start step failed with "No module named nerveforge" unless the
        # package happened to be pip-installed as well.
        argv = [ctx.python().executable, "-m", "nerveforge"]
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(
            filter(None, (str(root / "src"), env.get("PYTHONPATH", ""))))
    tunnel = str(ctx.answer("tunnel", "auto"))
    if tunnel and tunnel != "auto":
        argv += ["--tunnel", tunnel]
    port = ctx.answer("port")
    if port:
        argv += ["--port", str(port)]
    ctx.say(f"$ {' '.join(argv)}")
    try:
        done = subprocess.run(argv, cwd=str(root), env=env, check=False)   # noqa: S603
    except KeyboardInterrupt:
        return step.done("stopped by Ctrl+C")
    except OSError as exc:
        return step.fail(f"could not start: {exc}",
                         remedy="Run ./nerveforge directly to see the full error.")
    return step.done("stopped" if done.returncode == 0
                     else f"exited with code {done.returncode}")
