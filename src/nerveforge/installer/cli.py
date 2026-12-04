"""`nerveforge install` — the command, the flags, and the uninstall.

Flags exist for the cases a question cannot serve: a headless server, a first
boot script, and the operator who has run this before and knows what they want.
The interactive run is the default, and the flags never change the rule that
nothing is installed without an explicit yes — `--yes` answers the *defaults*.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import actions, detect, menu, render
from .steps import Outcome, Report

EXIT_OK = 0
EXIT_FAILED = 2


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="nerveforge install",
        description="Install and start NerveForge, step by step. Without flags it "
                    "asks a few questions, shows what it found, and starts the bridge.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  nerveforge install                     interactive, recommended\n"
            "  nerveforge install --plan              print what it would change, change nothing\n"
            "  nerveforge install --yes               accept the defaults; install nothing extra\n"
            "  nerveforge install --tunnel cloudflared --workspace ~/Projects\n"
            "  nerveforge install --json --plan       the same plan, for another program\n"
            "  nerveforge install --uninstall         remove what this installer created\n"
        ))
    parser.add_argument("--plan", action="store_true",
                        help="print every step and what it would change, then exit")
    parser.add_argument("--yes", "-y", action="store_true",
                        help="accept the defaults for every question (still no surprises: "
                             "shortcuts and PATH changes default to no)")
    parser.add_argument("--tunnel", choices=("auto", "cloudflared", "tailscale", "none"),
                        help="which tunnel to use (default: ask, or auto)")
    parser.add_argument("--workspace", metavar="PATH",
                        help="folder the agent may work in (default: ~/Projects)")
    parser.add_argument("--port", type=int, help="local port for the receiver")
    parser.add_argument("--shortcut", dest="shortcut", action="store_true", default=None,
                        help="write a desktop shortcut")
    parser.add_argument("--no-shortcut", dest="shortcut", action="store_false",
                        help="do not write a desktop shortcut")
    parser.add_argument("--command", dest="command", action="store_true", default=None,
                        help="put a `nerveforge` command in a folder already on PATH")
    parser.add_argument("--only", metavar="STEP[,STEP]",
                        help="run only these steps (python, tunnel, workspace, shortcut, "
                             "command, self-check, start)")
    parser.add_argument("--json", action="store_true",
                        help="print the report as JSON instead of text")
    parser.add_argument("--uninstall", action="store_true",
                        help="remove the shortcut, the launcher and the downloaded "
                             "cloudflared, and leave the config, data and workspaces alone")
    parser.add_argument("--check", action="store_true",
                        help="run the read-only checks (Python, program import) and exit")
    return parser.parse_args(argv)


def answers_from(args: argparse.Namespace) -> dict:
    """The flags, as the answers the steps read. Absent flags stay absent."""
    answers: dict = {}
    if args.tunnel:
        answers["tunnel"] = args.tunnel
    if args.workspace:
        answers["workspace"] = args.workspace
    if args.port:
        answers["port"] = args.port
    if args.shortcut is not None:
        answers["shortcut"] = args.shortcut
    if args.command is not None:
        answers["command"] = args.command
    return answers


def main(argv=None) -> int:
    from .._version import __version__

    args = parse_args(argv)
    info = detect.find_supported_python()
    if args.uninstall:
        return uninstall_main(argv=None)

    if args.plan:
        report = _plan_report()
        if args.json:
            print(render.as_json(report))
        else:
            print(render.plain_plan(__version__, info.text))
        return EXIT_OK

    if args.check:
        report = actions.run(only={"python", "self-check"},
                             assume_yes=True, answers={"tunnel": "none"})
        print(render.render(report))
        return EXIT_OK if report.stopped is None else EXIT_FAILED

    answers = answers_from(args)
    interactive = bool(sys.stdin and sys.stdin.isatty()) and not args.yes \
        and not args.tunnel and not args.json
    if interactive:
        print(render.header(__version__, info.text,
                            Path(__file__).resolve().parents[3]))
        answers = menu.collect(read=input, answers=answers)
    answers.setdefault("interactive", interactive)

    only = None
    if args.only:
        only = {part.strip() for part in args.only.split(",") if part.strip()}
        unknown = only - {key for key, _ in actions.STEPS}
        if unknown:
            print(f"unknown step(s): {', '.join(sorted(unknown))}", file=sys.stderr)
            print("known: " + ", ".join(key for key, _ in actions.STEPS), file=sys.stderr)
            return EXIT_FAILED

    if not args.json:
        print(render.header(__version__, info.text, Path(__file__).resolve().parents[3]))
        print()

    report = actions.run(answers=answers, assume_yes=args.yes, only=only,
                         dry_run=False)
    if args.json:
        print(render.as_json(report))
    else:
        print(render.render(report))
        _final_word(report)
    return EXIT_OK if report.stopped is None else EXIT_FAILED


def _final_word(report: Report) -> None:
    """What to do after the run, said once, at the end where it is read."""
    if report.stopped is not None:
        return
    started = report.get("start")
    if started is not None and started.outcome is Outcome.SKIP:
        print("\nNext: run ./nerveforge in this folder to start NerveForge.")


def _plan_report() -> Report:
    """The plan, built from the real steps so it cannot drift from the run."""
    from .render import INTENT

    report = Report(dry_run=True)
    for key, _ in actions.STEPS:
        from .steps import Step

        step = Step(key=key, title=actions.TITLES.get(key, key))
        if key in actions.CHANGING:
            step.changes = (INTENT.get(key, ""),)
        report.add(step)
    return report


# -- uninstall ---------------------------------------------------------------
def uninstall(assume_yes: bool = False) -> Report:
    """Remove what the installer created. Config, data and workspaces stay.

    The line is drawn where the operator's own content begins: a shortcut and a
    launcher are things the installer wrote and can write again, while the
    config holds the token and the data folder holds their skills and audit log.
    Deleting those on an `--uninstall` would be a data-loss bug wearing an
    installer's clothes.
    """
    from .apps import command_targets, remove_shortcut  # noqa: F401
    from .steps import Step

    report = Report()
    shortcut = report.add(Step(key="shortcut", title="Desktop shortcut"))
    removed = remove_shortcut()
    if removed:
        shortcut.done(", ".join(str(path) for path in removed))
    else:
        shortcut.skip("no shortcut was installed")

    command = report.add(Step(key="command", title="`nerveforge` command"))
    target = command_targets()
    if target is not None and target.exists():
        target.unlink()
        removed = [str(target)]
        # On Windows the launcher is a `.cmd` shim plus the Python file it
        # runs; leaving the `.py` behind was half an uninstall.
        script = target.with_suffix(".py")
        if target.suffix.lower() in (".cmd", ".bat", ".exe") and script.is_file():
            script.unlink()
            removed.append(str(script))
        command.done(", ".join(removed))
    else:
        command.skip("no launcher was installed")

    tunnel = report.add(Step(key="tunnel-install", title="Downloaded cloudflared"))
    path = actions.cloudflared_path()
    if path.exists():
        path.unlink()
        tunnel.done(str(path))
    else:
        tunnel.skip("no downloaded copy")

    kept = report.add(Step(key="kept", title="Configuration and data"))
    kept.skip("kept on purpose: token, settings, skills and audit log are yours")
    return report


def uninstall_main(argv=None) -> int:
    args = parse_args(argv or [])
    report = uninstall(assume_yes=args.yes)
    if args.json:
        print(render.as_json(report))
    else:
        print(render.render(report))
    return EXIT_OK
