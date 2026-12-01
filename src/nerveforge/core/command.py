"""What a runnable command request must look like, in one place.

Three call sites validated the same two fields — a command string and a timeout
— before queueing work: the approval queue (`services/full_access`), the project
workspace (`services/workspace`), and `workspace_manager` before spawning. Each
had its own copy of the rules and its own `MAX_TIMEOUT = 3600` constant, four
declarations of the same number in total.

That is a security boundary, not tidiness. The limit on command length is what
keeps an approved request from becoming an unbounded shell argument; the timeout
ceiling is what keeps a job from pinning a worker thread forever. A rule that
exists in three places is a rule that will disagree with itself after the next
change — and the disagreement is invisible until one path accepts what another
path refuses.
"""
from __future__ import annotations

#: Longest a command may be, and longest it may run. Both are ceilings, not
#: defaults: the caller may ask for anything below them.
MAX_TIMEOUT = 3600


class CommandError(ValueError):
    """A request that fails the shared rules below."""


def check_command(text, limit: int) -> str:
    """Return ``text`` if it is a usable command, else raise.

    Rejects non-strings, blank strings (whitespace only counts as blank — a
    command made of spaces does nothing but still occupies the queue) and
    anything over ``limit`` characters.
    """
    if not isinstance(text, str):
        raise CommandError("command must be a string")
    if not text.strip():
        raise CommandError("command must not be empty")
    if len(text) > limit:
        raise CommandError(f"command must be 1–{limit} characters")
    return text


def check_timeout(seconds, limit: int = MAX_TIMEOUT) -> int:
    """Return ``seconds`` if it is a whole number of seconds in range.

    ``bool`` is rejected explicitly: ``True`` is an ``int`` in Python and would
    otherwise be accepted as a one-second timeout.
    """
    if not isinstance(seconds, int) or isinstance(seconds, bool):
        raise CommandError(f"timeout_seconds must be an integer from 1 to {limit}")
    if not 1 <= seconds <= limit:
        raise CommandError(f"timeout_seconds must be an integer from 1 to {limit}")
    return seconds


def check_cwd(raw, limit: int = 1000) -> str:
    """Normalise a working directory string without touching the filesystem.

    Existence is checked separately by callers that need it: the approval queue
    resolves the path when the request is queued, `workspace_manager` when the
    command actually starts.
    """
    if not isinstance(raw, str):
        raise CommandError("cwd must be a string")
    if len(raw) > limit:
        raise CommandError("cwd is too long")
    return raw


__all__ = ["MAX_TIMEOUT", "CommandError", "check_command", "check_timeout", "check_cwd"]
