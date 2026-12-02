"""Turning a report into text. One place, so the screen and `--json` never differ.

Two audiences read this: a person watching a terminal, who wants to see the
step that is running right now and why it stopped, and another program, which
wants the same facts without the box drawing.
"""
from __future__ import annotations

import json
from pathlib import Path

from .steps import Report, Step

WIDTH = 72


def header(version: str, python: str, root: Path) -> str:
    """The two lines that say which program is running, and from where."""
    rule = "=" * WIDTH
    return "\n".join([
        rule,
        f"  NerveForge {version} — installer",
        f"  Python {python} · {root}",
        rule,
    ])


#: Column where the detail starts. Wide enough for the longest step title plus
#: its number, so the details line up no matter which step is being printed.
DETAIL_COLUMN = 34


def step_line(step: Step, *, dry_run: bool = False) -> str:
    """One step, as it is printed while it runs.

    The detail wraps under its own column rather than under the step mark: a
    path split at the margin is unreadable, and a path is most of what these
    lines say.
    """
    mark = "would" if dry_run and step.outcome.value == "done" else step.outcome.icon
    left = f"{mark:>5} {_n(step.index)}. {step.title}"
    head = f"{left:<{DETAIL_COLUMN}} "
    # Continuation lines are indented to the detail column, so a wrapped path
    # reads as one value rather than as another step's detail.
    wrapped = _wrap(step.detail, width=max(24, 100 - DETAIL_COLUMN),
                    subsequent_indent=" " * DETAIL_COLUMN)
    return head + wrapped


def _n(index: int) -> str:
    return f"{index:>2}"


def _wrap(text: str, width: int, subsequent_indent: str = "") -> str:
    from textwrap import wrap

    lines = wrap(text, width=max(20, width), subsequent_indent=subsequent_indent)
    return "\n".join(lines) or ""


def render(report: Report, *, colour: bool = False) -> str:
    """The full run, step by step, then the verdict and any remedies."""
    lines: list[str] = []
    for index, step in enumerate(report, 1):
        step.index = index                        # type: ignore[attr-defined]
        lines.append(step_line(step, dry_run=report.dry_run))
    lines.append("")
    stopped = report.stopped
    if stopped is not None:
        lines.append(f"Stopped at step {stopped.index}: {stopped.detail}")   # type: ignore[attr-defined]
        if stopped.remedy:
            lines.append(f"What to do: {stopped.remedy}")
    else:
        failures = [step for step in report.failed if not step.fatal]
        if failures:
            for step in failures:
                lines.append(f"Warning at step {step.index}: {step.detail}")   # type: ignore[attr-defined]
                if step.remedy:
                    lines.append(f"  {step.remedy}")
    lines.append(report.summary())
    return "\n".join(lines)


def plan_lines(report: Report) -> list[str]:
    """What a run would do, phrased as conditions rather than results.

    The line for each changing step is written before the run, so it can only
    say what the step is *for*; that is exactly what a person deciding whether
    to run it needs.
    """
    lines = ["This plan would:"]
    for index, step in enumerate(report, 1):
        if step.changes:
            lines.append(f"  {index}. {step.title}: {'; '.join(step.changes)}")
    if len(lines) == 1:
        lines.append("  change nothing — every step found its work already done")
    return lines


def as_dict(report: Report) -> dict:
    """The machine-readable answer, used by `--json` and by the tests."""
    return {
        "dry_run": report.dry_run,
        "summary": report.summary(),
        "stopped": report.stopped.key if report.stopped else None,
        "steps": [
            {"key": step.key, "title": step.title, "outcome": step.outcome.value,
             "detail": step.detail, "remedy": step.remedy, "fatal": step.fatal,
             "changes": list(step.changes)}
            for step in report
        ],
    }


def as_json(report: Report) -> str:
    return json.dumps(as_dict(report), ensure_ascii=False, indent=2)


def plain_plan(version: str, python: str) -> str:
    """`--plan` without running anything: the plan the run would produce."""
    report = _plan_report()
    lines = [header(version, python, Path.cwd()), ""]
    lines += plan_lines(report)
    return "\n".join(lines)


def _plan_report() -> Report:
    """A plan-only report: every step, with what it intends to change."""
    from .actions import CHANGING, STEPS, TITLES

    report = Report(dry_run=True)
    for key, _ in STEPS:
        step = Step(key=key, title=TITLES.get(key, key))
        if key in CHANGING:
            step.changes = (INTENT.get(key, ""),)
        report.add(step)
    return report


#: What each changing step intends, in the words `--plan` prints.
INTENT = {
    "tunnel-install": "download cloudflared into the data folder, if it is the chosen tunnel",
    "state": "create the config and data folders",
    "workspace": "create the working folder if it does not exist",
    "shortcut": "write an application-menu entry (desktop sessions only)",
    "command": "write a launcher into a folder already on PATH",
}
