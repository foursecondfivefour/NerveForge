"""The questions, and the one rule that shapes all of them.

The rule: **nothing that changes this machine happens without a yes.** Not a
download, not a shortcut, not a folder outside the user's data directory. What
the installer *finds* is reported without asking, because a check is not a
change.

The questions are collected before the steps run, so a run can be planned,
echoed back, and answered identically by a script (`--yes`, `--tunnel`,
`--workspace`). That is also why they are ordinary functions taking a callable
for input: a test can answer them without a terminal.
"""
from __future__ import annotations

from pathlib import Path

from . import detect

YES = {"y", "yes", "д", "да"}


def ask(prompt: str, *, default: bool, stream=None, read=None) -> bool:
    """One yes/no question, with the default in the prompt and on an empty line."""
    read = read or input
    hint = "[Y/n]" if default else "[y/N]"
    try:
        answer = str(read(f"{prompt} {hint} ")).strip().lower()
    except (EOFError, OSError, KeyboardInterrupt):
        # No terminal, or the operator pressed Ctrl+C on a question: the safe
        # answer is the one that changes nothing.
        return False
    if not answer:
        return default
    return answer in YES


def ask_text(prompt: str, *, default: str, read=None) -> str:
    read = read or input
    try:
        answer = str(read(f"{prompt} [{default}] ")).strip()
    except (EOFError, OSError, KeyboardInterrupt):
        return default
    return answer or default


def ask_choice(prompt: str, options: list[tuple[str, str]], *, default: str,
               read=None) -> str:
    """Numbered choice; the number or the value both work."""
    read = read or input
    print(prompt)
    for number, (value, label) in enumerate(options, 1):
        marker = "*" if value == default else " "
        print(f"  {number}.{marker} {label}")
    answer = ""
    try:
        answer = str(read(f"Choice [{default}] ")).strip().lower()
    except (EOFError, OSError, KeyboardInterrupt):
        return default
    if not answer:
        return default
    if answer.isdigit() and 1 <= int(answer) <= len(options):
        return options[int(answer) - 1][0]
    for value, _ in options:
        if answer == value:
            return value
    return default


def collect(*, read=None, answers: dict | None = None, assume_yes: bool = False) -> dict:
    """Ask everything the run needs, in the order a person would decide it.

    `assume_yes` answers the *default* to every question rather than yes to all
    of them: `--yes` on a headless server should install nothing it would have
    asked about, and a shortcut on a server is exactly the surprise to avoid.
    """
    given = dict(answers or {})
    found = detect.tunnel_clients()
    collected: dict = {}

    if "tunnel" not in given:
        if found["cloudflared"]:
            collected["tunnel"] = "cloudflared"
        elif found["tailscale"]:
            collected["tunnel"] = "tailscale"
        elif assume_yes:
            collected["tunnel"] = "none"
        else:
            print("\nA tunnel makes the panel reachable from anywhere.")
            if found["cloudflared"] or found["tailscale"]:
                pass
            collected["tunnel"] = ask_choice(
                "No tunnel client is installed. Choose how to reach the panel:",
                [("cloudflared", "Cloudflare Quick Tunnel (no account; the address "
                                 "changes on every start)"),
                 ("none", "Local only (works now; no public address)")],
                default="cloudflared" if not assume_yes else "none", read=read)

    tunnel = collected.get("tunnel", given.get("tunnel", "auto"))
    if "install_tunnel" not in given:
        if tunnel == "cloudflared" and not found["cloudflared"]:
            collected["install_tunnel"] = (
                True if assume_yes else
                ask("Download cloudflared (~40 MB) into your data folder?",
                    default=True, read=read))
        elif tunnel == "cloudflared":
            collected["install_tunnel"] = False
        else:
            collected["install_tunnel"] = False

    if "workspace" not in given:
        from .. import paths

        default = str(paths.workspace_dir())
        chosen = ("" if assume_yes or read is None
                  else ask_text("Folder the agent may work in", default=default, read=read))
        collected["workspace"] = chosen or default

    if "shortcut" not in given:
        if detect.desktop_environment():
            collected["shortcut"] = (False if assume_yes else
                                     ask("Add a desktop shortcut?", default=True, read=read))
        else:
            collected["shortcut"] = False

    if "command" not in given:
        collected["command"] = (False if assume_yes else
                                ask("Add a `nerveforge` command to your PATH?", default=False,
                                    read=read))

    if "start" not in given:
        collected["start"] = (True if assume_yes else
                              ask("Start NerveForge now?", default=True, read=read))

    merged = {**given, **collected}
    return merged


def confirm_plan(report, *, read=None) -> bool:
    """Show what would change and ask once, instead of asking at every step."""
    from .render import plan_lines

    for line in plan_lines(report):
        print(line)
    return ask("Apply this plan?", default=True, read=read)


def workspace_from_text(text: str) -> Path:
    """Expand a path the way a shell would, for display and for the step."""
    return Path(text).expanduser()
