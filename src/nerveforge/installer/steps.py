"""The step model: one step, three outcomes, one report.

Every installer step — checking Python, choosing a tunnel, writing a shortcut —
answers the same three questions in the same shape, because the screen and the
exit code both need to be able to say "stopped here, for this reason" without
special-casing any particular step.

The vocabulary is small on purpose:

``DONE``
    The step changed something on this machine and it worked.
``SKIP``
    The step found the work already done, or the operator chose not to do it.
    A skip is not a failure and must carry the reason, or it looks like a bug.
``FAIL``
    The step cannot continue, and the report says what to do about it.
"""
from __future__ import annotations

import enum
from dataclasses import dataclass, field


class Outcome(str, enum.Enum):
    """What happened to one step. A string enum so it can be printed raw."""

    DONE = "done"
    SKIP = "skip"
    FAIL = "fail"

    @property
    def icon(self) -> str:
        return {"done": "[ok]", "skip": "[--]", "fail": "[x]"}[self.value]


@dataclass
class Step:
    """One thing the installer does, and everything needed to explain it."""

    key: str                      # stable id: used by --only and by the tests
    title: str                    # what the screen says
    outcome: Outcome = Outcome.SKIP
    detail: str = ""              # one line: what was found, or why it stopped
    changes: tuple[str, ...] = ()  # what this step would change, for --plan
    #: A failure that a later step can still work around (no tunnel found, but
    #: local mode is fine). Distinguishes "stop" from "carry on with a caveat".
    fatal: bool = False
    #: What the operator can do next, when the outcome is FAIL.
    remedy: str = ""

    def done(self, detail: str = "") -> Step:
        self.outcome, self.detail = Outcome.DONE, detail or self.detail
        return self

    def skip(self, detail: str = "", fatal: bool = False) -> Step:
        self.outcome, self.detail = Outcome.SKIP, detail or self.detail
        self.fatal = fatal
        return self

    def fail(self, detail: str = "", *, remedy: str = "", fatal: bool = True) -> Step:
        self.outcome, self.detail = Outcome.FAIL, detail or self.detail
        self.remedy = remedy
        self.fatal = fatal
        return self

    @property
    def ok(self) -> bool:
        """Whether a run with this step in it may continue."""
        return not (self.outcome is Outcome.FAIL and self.fatal)


@dataclass
class Report:
    """The whole run: the steps in order, and the verdict on them."""

    steps: list[Step] = field(default_factory=list)
    dry_run: bool = False

    def add(self, step: Step) -> Step:
        self.steps.append(step)
        return step

    def __iter__(self):
        return iter(self.steps)

    def get(self, key: str) -> Step | None:
        for step in self.steps:
            if step.key == key:
                return step
        return None

    @property
    def stopped(self) -> Step | None:
        """The first fatal failure, if the run could not finish."""
        for step in self.steps:
            if step.outcome is Outcome.FAIL and step.fatal:
                return step
        return None

    @property
    def failed(self) -> list[Step]:
        return [step for step in self.steps if step.outcome is Outcome.FAIL]

    @property
    def changed(self) -> bool:
        """Whether anything on this machine would be different afterwards."""
        return any(step.outcome is Outcome.DONE and step.changes for step in self.steps)

    def summary(self) -> str:
        done = sum(1 for step in self.steps if step.outcome is Outcome.DONE)
        skipped = sum(1 for step in self.steps if step.outcome is Outcome.SKIP)
        failed = len(self.failed)
        return (f"{done} done, {skipped} skipped, {failed} failed"
                + (" (plan only, nothing changed)" if self.dry_run else ""))


class StepContext:
    """Everything a step needs, so a step never reaches for globals.

    `answers` holds the operator's decisions collected up front: a step that
    needs to ask something reads it from here rather than blocking on input in
    the middle of a run, which is what makes `--plan` possible at all.
    """

    def __init__(self, *, answers: dict | None = None, assume_yes: bool = False,
                 dry_run: bool = False, root=None, python=None, platform=None,
                 stream=None):
        self.answers = dict(answers or {})
        self.assume_yes = assume_yes
        self.dry_run = dry_run
        self.root = root
        self.python = python
        self.platform = platform
        self.stream = stream

    def answer(self, key: str, default=None):
        return self.answers.get(key, default)

    def say(self, text: str = "") -> None:
        """One line of installer output, in the language the plan was written."""
        if self.stream is not None:
            print(text, file=self.stream, flush=True)
