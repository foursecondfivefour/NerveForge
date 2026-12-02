"""The steps themselves: what the installer actually does, one function each.

Each step takes the `Step` it is filling in and returns it, so the screen shows
the result whether the step succeeded, skipped or failed. None of them prints to
stdout on its own — the caller renders the report — which is what lets the same
code serve `--plan`, the interactive run, and a JSON answer to another program.

The order matters and is the order of `STEPS`. It is a dependency order: Python
before the tunnel, the tunnel before the first start, the workspace before the
shortcut that opens it.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

from . import detect
from .steps import Outcome, Step, StepContext


#: Where the panel puts a downloaded cloudflared, and the installer too. One
#: directory, so `--uninstall` and the panel clean up the same file.
def cloudflared_path() -> Path:
    """Where a downloaded cloudflared lives — the one name, one place."""
    return bin_dir() / ("cloudflared.exe" if sys.platform.startswith("win")
                        else "cloudflared")


def bin_dir() -> Path:
    from .. import paths

    return paths.data_dir() / "bin"


# -- 1. python ---------------------------------------------------------------
def check_python(ctx: StepContext, step: Step) -> Step:
    """The bridge needs 3.10, and running on the wrong one fails much later."""
    info = ctx.python()
    if info.supported:
        return step.done(f"Python {info.text} at {info.executable}")
    return step.fail(
        f"Python {info.text} is too old; NerveForge needs 3.10 or newer",
        remedy="Install Python 3.10+ (python.org, your package manager, or `pkg install "
               "python` in Termux) and run the installer again.")


# -- 2. elevation ------------------------------------------------------------
def check_elevation(ctx: StepContext, step: Step) -> Step:
    """Root changes what a mistake costs, so it is said once, up front."""
    if not detect.admin():
        return step.done("running as a normal user")
    if ctx.assume_yes:
        return step.done("running as administrator; commands through the bridge will "
                         "have the same rights")
    return step.skip(
        "running with administrator rights: anything reachable through the bridge "
        "can change system settings and other users' files", fatal=True)


# -- 3. tunnel ---------------------------------------------------------------
def choose_tunnel(ctx: StepContext, step: Step) -> Step:
    """Pick the tunnel, and say what the choice costs.

    Nothing is installed here even when the answer is yes: `install_tunnel` is
    the next step, so the report can show "chosen" and "installed" separately.
    That distinction is the whole reason a failed download does not look like a
    failed first start.
    """
    asked = str(ctx.answer("tunnel", "auto"))
    found = detect.tunnel_clients()

    if asked == "none":
        return step.done("local mode: the panel is reachable on this machine only")

    choice = asked
    if choice == "auto":
        choice = ("cloudflared" if found["cloudflared"]
                  else "tailscale" if found["tailscale"] else "none")
    if choice == "cloudflared" and not found["cloudflared"]:
        if not ctx.answer("install_tunnel"):
            return step.fail(
                "cloudflared is not installed and downloading it was declined",
                remedy="Re-run and accept the download, install it from "
                       "cloudflare.com, or pass --tunnel none for local-only use.")
        return step.done("cloudflared will be downloaded next")
    if choice == "tailscale" and not found["tailscale"]:
        return step.fail(
            "tailscale is not installed",
            remedy="Install Tailscale (tailscale.com/download), or pass --tunnel none.")
    if choice == "none":
        return step.done("local mode: neither tunnel client is installed, so there is "
                         "no public address until one is")
    where = found.get(choice)
    return step.done(f"{choice} at {where}" if where else f"{choice} selected")


# -- 4. install the tunnel client -------------------------------------------
def install_tunnel(ctx: StepContext, step: Step) -> Step:
    """Download cloudflared into the data directory when that is the choice."""
    chosen = ctx.answer("tunnel", "auto")
    found = detect.tunnel_clients()
    if chosen == "none" or (chosen == "auto" and not found["cloudflared"]):
        return step.skip("no download needed")
    if found["cloudflared"] and chosen in ("auto", "cloudflared"):
        return step.skip(f"already installed at {found['cloudflared']}")
    if chosen != "cloudflared":
        return step.skip(f"{chosen} is a system package, not a download")
    if not ctx.answer("install_tunnel"):
        return step.skip("download declined")
    if ctx.dry_run:
        return step.done(f"would download cloudflared into {bin_dir()}")
    from ..tunnel import install as tunnel_install

    try:
        release = tunnel_install.resolve_release()
        report = tunnel_install.install(release=release)
    except tunnel_install.InstallError as exc:
        # Not fatal: a download is what this step was for, and the bridge runs
        # locally without it. Stopping the whole install over a blocked mirror
        # would hide a working receiver behind a network problem.
        return step.fail(f"cloudflared could not be downloaded: {exc}", fatal=False,
                         remedy="The bridge still works locally. Press Download "
                                "cloudflared in the panel later, or install it by hand.")
    return step.done(f"cloudflared {report.get('tag', release.tag)} at {report['path']} "
                     f"(SHA-256 verified)")


# -- 5. workspace ------------------------------------------------------------
def prepare_workspace(ctx: StepContext, step: Step) -> Step:
    """Make sure the folder the agent is confined to exists and is writable."""
    chosen = ctx.answer("workspace")
    if not chosen:
        from .. import paths

        chosen = paths.workspace_dir()
    target = Path(chosen).expanduser()
    if not target.is_absolute():
        return step.fail(f"the workspace must be an absolute path, got {target}",
                         remedy="Pass an absolute path, e.g. --workspace ~/Projects/."
                                " The shell expands ~, the installer does not guess.")
    if ctx.dry_run:
        return step.done(f"would use {target}")
    if detect.writable_directory(target):
        return step.done(str(target))
    return step.fail(f"{target} exists but cannot be written to",
                     remedy="Pick another folder with --workspace, or fix its "
                            "permissions. The agent runs commands inside it.")


# -- 6. working folders next to the app --------------------------------------
def prepare_state(ctx: StepContext, step: Step) -> Step:
    """Create the config and data directories the first start would create anyway.

    Doing it here means the first start cannot fail on a permission problem that
    the installer could have found while the operator was still watching.
    """
    from .. import paths

    targets = [paths.config_dir(), paths.data_dir()]
    if ctx.dry_run:
        return step.done("would create " + ", ".join(str(path) for path in targets))
    for target in targets:
        if not detect.writable_directory(target):
            return step.fail(f"{target} is not writable",
                             remedy="Check the permissions of your home directory.")
    return step.done(", ".join(str(path) for path in targets))


# -- 7. shortcut -------------------------------------------------------------
def install_shortcut(ctx: StepContext, step: Step) -> Step:
    """A menu entry on a desktop, a note on a server, nothing on a phone."""
    wanted = ctx.answer("shortcut")
    if wanted is False:
        return step.skip("declined")
    if not detect.desktop_environment():
        if detect.is_termux():
            return step.skip("Termux has no application menu; run ./nerveforge or "
                             "the widget launcher instead")
        return step.skip("no desktop session detected; start it with ./nerveforge")
    if wanted is None and not ctx.assume_yes and not ctx.answer("interactive"):
        # In a non-interactive run, a shortcut is a change to somebody's desktop
        # that they did not ask for; the default is to leave it alone.
        return step.skip("not requested (pass --shortcut on a server with a desktop)")

    from .apps import write_shortcut

    try:
        files = write_shortcut(ctx.root, ctx.python().executable, dry_run=ctx.dry_run)
    except OSError as exc:
        return step.fail(f"could not write the shortcut: {exc}", fatal=False)
    if ctx.dry_run:
        return step.done("would write " + ", ".join(str(file) for file in files))
    return step.done(", ".join(str(file) for file in files))


# -- 8. command on PATH ------------------------------------------------------
def install_command(ctx: StepContext, step: Step) -> Step:
    """Put a `nerveforge` command somewhere the shell already looks.

    Only a directory that is already on `PATH` and belongs to this user is used:
    the installer never edits a shell profile, because a broken profile is a
    machine the operator cannot log into.
    """
    if not ctx.answer("command"):
        return step.skip("not requested (pass --command to add it)")
    from .apps import command_targets, write_launcher

    target = command_targets()
    if target is None:
        return step.skip("no per-user directory on PATH to put it in; run ./nerveforge",
                         fatal=False)
    if ctx.dry_run:
        return step.done(f"would write {target}")
    try:
        write_launcher(target, ctx.root, ctx.python().executable)
    except OSError as exc:
        return step.fail(f"could not write {target}: {exc}", fatal=False)
    return step.done(f"{target} (already on PATH)")


# -- 9. self-check -----------------------------------------------------------
def self_check(ctx: StepContext, step: Step) -> Step:
    """Import the bridge and read its version, without starting a listener.

    A first start that fails because the tree is incomplete should fail here,
    with a sentence, rather than after the tunnel has been brought up.
    """
    try:
        from .._version import __version__
        from ..http.app import build_routes_only
    except Exception as exc:               # noqa: BLE001 — importing a tree can fail any way
        return step.fail(f"the program cannot be imported: {exc}",
                         remedy="Re-clone the repository, or check that ./nerveforge "
                                "was copied with its src/ directory.")
    try:
        routes = len(build_routes_only().routes)
    except Exception as exc:               # noqa: BLE001
        return step.fail(f"the HTTP layer did not load: {exc}")
    return step.done(f"NerveForge {__version__}, {routes} routes, "
                     f"{ctx.python().text} at {ctx.python().executable}")


# -- 10. first start ---------------------------------------------------------
def start(ctx: StepContext, step: Step) -> Step:
    """Start the bridge and keep this process attached, like every installer does."""
    if ctx.answer("start") is False:
        return step.skip("declined; start it later with ./nerveforge")
    if ctx.dry_run:
        return step.done("would start the bridge and print the address and token")
    from .apps import start_bridge

    return start_bridge(ctx, step)


#: The steps in dependency order, with the flag that runs only them.
STEPS = (
    ("python", check_python),
    ("elevation", check_elevation),
    ("tunnel", choose_tunnel),
    ("tunnel-install", install_tunnel),
    ("state", prepare_state),
    ("workspace", prepare_workspace),
    ("shortcut", install_shortcut),
    ("command", install_command),
    ("self-check", self_check),
    ("start", start),
)

#: Titles for the screen and for `--plan`. Kept beside the functions so adding a
#: step is one edit, not two.
TITLES = {
    "python": "Python version",
    "elevation": "Administrator rights",
    "tunnel": "Tunnel",
    "tunnel-install": "Tunnel download",
    "state": "Config and data folders",
    "workspace": "Working folder",
    "shortcut": "Desktop shortcut",
    "command": "`nerveforge` command",
    "self-check": "Program check",
    "start": "Start the bridge",
}

#: The steps that change the machine. `--plan` prints them, and only these are
#: undone by `--uninstall`.
CHANGING = frozenset({"tunnel-install", "state", "workspace", "shortcut", "command"})


def run(keys: list[str] | None = None, *, answers: dict | None = None,
        assume_yes: bool = False, dry_run: bool = False, root: Path | None = None,
        python=None, only: set[str] | None = None):
    """Run the steps and return the report. The one entry point for everything.

    `answers` is filled before the run, which is what makes a plan possible: no
    step blocks on a question. `only` restricts the run to named steps, which is
    how `--uninstall` and the tests use the same machinery.
    """
    from .. import paths
    from .steps import Report

    answers = dict(answers or {})
    answers.setdefault("interactive", streaming_stdin())
    root = Path(root) if root else Path(__file__).resolve().parents[3]
    found_python = detect.find_supported_python(answers.get("python"))
    ctx = StepContext(answers=answers, assume_yes=assume_yes, dry_run=dry_run,
                      root=root, python=lambda: found_python,
                      platform=sys.platform)
    if answers.get("workspace") is None:
        answers["workspace"] = str(paths.workspace_dir())

    report = Report(dry_run=dry_run)
    for key, function in STEPS:
        if only is not None and key not in only:
            continue
        if keys and key not in keys:
            continue
        step = Step(key=key, title=TITLES.get(key, key))
        try:
            function(ctx, step)
        except Exception as exc:           # noqa: BLE001 — a step must not kill the run
            step.fail(f"unexpected error: {type(exc).__name__}: {exc}",
                      remedy="This is a bug: please report it with the line below.")
        report.add(step)
        if step.outcome is Outcome.FAIL and step.fatal:
            break
    return report


def streaming_stdin() -> bool:
    """Whether a person is watching, which decides the defaults for changes."""
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def make_executable(path: Path) -> None:
    """chmod +x, without pretending to on a platform that does not have it."""
    if os.name == "nt":
        return
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def run_command(argv: list[str], *, timeout: int = 600) -> tuple[int, str]:
    """Run an external installer step and return (code, tail of its output).

    Used only for a system package manager, where re-implementing the install is
    worse than calling it. `argv` is a list, never a shell string.
    """
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,  # noqa: S603
                              check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    tail = " / ".join((done.stderr or done.stdout or "").strip().splitlines()[-3:])
    return done.returncode, tail


def which(name: str) -> str | None:
    return shutil.which(name)
