"""The full-access passphrase: one value, stored, replaceable, never published.

History worth knowing before changing this file.

Until 8.9.0 the passphrase was a constant, ``"yesiknow"``, written in three
places and published by a public endpoint. 8.9.0 moved it to the loopback
listener and made one constant the single source of truth. Both were the same
mistake in different clothes: the passphrase was a property of the *build*, so
every installation shared it, and anyone who read the repository knew it.

A passphrase that everyone knows is not a second step. It is a ritual.

So it is a per-installation value now:

* created on first use from a small word list, or set by the operator;
* stored in ``<config>/phrase`` at 0600, next to the token;
* replaced only by someone who can already prove the current one;
* never part of a public answer, and never logged.

The check remains what SECURITY.md says it is: a guard against a stray click,
not a second factor. Someone holding the bearer token can already do everything
the passphrase unlocks. Making it per-installation does not promote it to a
factor; it removes the moment where a stranger knew the value by default.
"""
from __future__ import annotations

import hmac
import os
import re
import secrets
import threading
from pathlib import Path

#: The value every release used to ship. Accepted for one upgrade window so an
#: operator who never changed it is not locked out, and refused as a *new*
#: value forever: re-adopting it would recreate exactly the problem 8.9.0 fixed.
LEGACY_PHRASE = "yesiknow"

#: Short values are typo-resistant, which is the point of a passphrase, but a
#: two-character one is a keypad, not a phrase.
MIN_LENGTH = 8
MAX_LENGTH = 128

#: Words used when the file is missing. Deliberately mundane and easy to type on
#: a phone: the operator reads this off a terminal banner and retypes it.
WORDS = (
    "amber", "anchor", "basalt", "beacon", "birch", "cobalt", "copper", "cedar",
    "delta", "ember", "falcon", "fern", "granite", "harbor", "indigo", "ivory",
    "jasper", "kernel", "lantern", "lumen", "maple", "marble", "nectar", "onyx",
    "orbit", "pepper", "quartz", "quill", "raven", "ridge", "saffron", "slate",
    "summit", "tundra", "umber", "violet", "walnut", "willow", "yarrow", "zephyr",
)

PHRASE_FILE = "phrase"
_TMP_SUFFIX = ".tmp"


class PhraseError(ValueError):
    """A passphrase that cannot be used, with a reason a person can act on."""


def _validate(phrase: str) -> str:
    value = (phrase or "").strip()
    if len(value) < MIN_LENGTH:
        raise PhraseError(f"the passphrase needs at least {MIN_LENGTH} characters")
    if len(value) > MAX_LENGTH:
        raise PhraseError(f"the passphrase is longer than {MAX_LENGTH} characters")
    if value.lower() == LEGACY_PHRASE:
        raise PhraseError(
            "that is the passphrase every old release shipped with; choose another one")
    if not re.search(r"[A-Za-z]", value) or not re.search(r"[^A-Za-z]", value):
        raise PhraseError(
            "mix letters with a digit, a space or a symbol — one class is a weak value")
    return value


def suggest() -> str:
    """A fresh phrase from the word list: three words and a number."""
    return "{}-{}-{}{}".format(*(secrets.choice(WORDS) for _ in range(3)),
                               secrets.randbelow(90) + 10)


class PhraseStore:
    """Read, create and replace the passphrase in one file, atomically."""

    def __init__(self, config_dir: Path):
        self.path = Path(config_dir) / PHRASE_FILE
        self._lock = threading.RLock()
        self._cached: str | None = None

    # -- reading ---------------------------------------------------------
    def get(self, *, create: bool = True) -> str:
        """The current passphrase, creating one on first run if asked."""
        with self._lock:
            if self._cached:
                return self._cached
            try:
                value = self.path.read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                value = ""
            except OSError:
                # A file we cannot read is not a reason to fall back to a shared
                # default; it is a reason to fail loudly at the call site.
                raise
            if len(value) >= MIN_LENGTH:
                self._cached = value
                return value
            if not create:
                return ""
            value = suggest()
            self._write(value)
            self._cached = value
            return value

    def exists(self) -> bool:
        try:
            return len(self.path.read_text(encoding="utf-8").strip()) >= MIN_LENGTH
        except OSError:
            return False

    # -- writing ---------------------------------------------------------
    def replace(self, current: str, new: str) -> str:
        """Replace the phrase, but only for a caller who knows the old one.

        The comparison is constant-time for the same reason the token's is: a
        timing difference on a string comparison is a cheap oracle when the
        caller can retry freely.
        """
        with self._lock:
            expected = self.get(create=False)
            supplied = (current or "").strip()
            if expected and not hmac.compare_digest(supplied.encode(), expected.encode()):
                raise PhraseError("the current passphrase did not match")
            if not expected and supplied:
                # No phrase on disk (a fresh data directory): changing it is
                # creating it, which needs no proof of a value that never was.
                raise PhraseError("no passphrase is set yet; restart the bridge to create one")
            value = _validate(new)
            self._write(value)
            self._cached = value
            return value

    def _write(self, value: str) -> None:
        """Write through a temporary file: a torn write must not brick arming."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.parent / (self.path.name + _TMP_SUFFIX)
        # Created 0600 rather than chmod-ed afterwards: write_text() makes the
        # file with the process umask (usually 0644), and for that window the
        # new passphrase was readable by every local user.
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(value + "\n")
        os.replace(tmp, self.path)
        try:
            self.path.chmod(0o600)
        except OSError:
            pass
