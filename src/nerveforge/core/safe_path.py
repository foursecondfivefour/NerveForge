"""One containment primitive shared by every path-accepting subsystem.

Three modules used to re-implement "is this path inside an approved root?"
with slightly different rules (``config_manager.allowed_config_path``,
``admin_helper.safe_system_path``, ``workspace_manager.safe_path``). This module
holds the single, strict implementation:
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

_DRIVE_RE = re.compile(r"^[A-Za-z]:")



class PathEscape(ValueError):
    """Raised when a path leaves its approved root or is malformed."""


@dataclass(frozen=True)
class PathPolicy:
    """Declarative containment rules for one subsystem."""

    relative_only: bool = False      # workspace-style: paths must be relative
    forbid_symlinks: bool = True     # reject symlinked targets and parents
    require_exists: bool = False     # target must already exist
    must_be_file: bool = False       # target must be a regular file
    reject_home: bool = True         # ``~`` never expands


def _reject_unsafe_string(raw: object) -> str:
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise PathEscape("path must be a non-empty string without NUL bytes")
    if len(raw) > 4096:
        raise PathEscape("path is too long")
    return raw


def contains_escape(raw: str) -> bool:
    """Cheap syntactic check: ``~``, UNC, drive letters and ``..`` segments."""
    text = raw.strip()
    if text.startswith(("~", "\\\\", "//")):
        return True
    if _DRIVE_RE.match(text):
        return True
    return any(part == ".." for part in re.split(r"[\\/]+", text))


def resolve_within(raw: str, root: Path, policy: PathPolicy | None = None) -> Path:
    """Return ``root / raw`` after proving the result cannot leave ``root``.

    Raises :class:`PathEscape` for malformed input, traversal, symlinks (when
    forbidden) and for targets that violate ``policy``.
    """
    policy = policy or PathPolicy()
    text = _reject_unsafe_string(raw)

    root = Path(root)
    candidate = Path(text)
    if policy.relative_only:
        if candidate.is_absolute() or getattr(candidate, "drive", ""):
            raise PathEscape("only relative paths are allowed")
        # Only relative paths are asked to avoid escape syntax: an absolute path
        # inside an approved root legitimately starts with a drive letter on
        # Windows, which ``contains_escape`` treats as a suspicious prefix.
        if policy.reject_home and contains_escape(text):
            raise PathEscape("path must not use ~, drive letters, UNC prefixes or .. segments")
    elif not candidate.is_absolute():
        raise PathEscape("path must be absolute")
    else:
        # Absolute paths may not carry ``..`` segments: containment is checked
        # after resolution, but rejecting them early keeps the intent explicit.
        if any(part == ".." for part in candidate.parts):
            raise PathEscape("absolute paths must not contain .. segments")

    target = root / candidate if policy.relative_only else candidate

    if policy.forbid_symlinks:
        # The walk stops at the root *as given*: `target` was built from it, so
        # a resolved root is never reached when an ancestor of the root is a
        # symlink (macOS /tmp, Termux /sdcard, a bind-mounted volume), and the
        # walk then rejected every path on the machine as "symlink in path".
        # What lies above the approved root is the operator's choice, not the
        # caller's; the resolved containment check below still applies.
        _assert_no_symlinks(target, root)

    resolved_root = Path(root).resolve()
    try:
        resolved = target.resolve(strict=False)
    except OSError as e:  # pragma: no cover - unusual filesystems
        raise PathEscape(f"cannot resolve path: {e}") from e
    if resolved != resolved_root and resolved_root not in resolved.parents:
        raise PathEscape("path escapes its approved root")

    if policy.require_exists and not target.exists():
        raise PathEscape("path does not exist")
    if policy.must_be_file and target.exists() and not target.is_file():
        raise PathEscape("target must be a regular file")
    return target


def _assert_no_symlinks(target: Path, stop: Path) -> None:
    """Walk from ``target`` up to ``stop`` rejecting symlink components.

    ``stop`` itself is checked (a symlinked root is refused), its ancestors are
    not. Both the root as given and its resolved form end the walk, so an
    absolute target spelled either way stops at the same place.
    """
    try:
        if target.is_symlink():
            raise PathEscape("symlinks are not allowed here")
        current = target.parent
        stop = Path(stop)
        stops = {stop}
        try:
            stops.add(stop.resolve())
        except OSError:  # pragma: no cover - unusual filesystems
            pass
        seen = 0
        while True:
            if current.is_symlink():
                raise PathEscape("symlink in path")
            if current in stops or current.parent == current or seen > 200:
                break
            current = current.parent
            seen += 1
    except OSError as e:  # pragma: no cover - permission edge cases
        raise PathEscape(f"cannot inspect path: {e}") from e


def is_within(path: Path, root: Path) -> bool:
    """True when ``path`` (already resolved) lives inside ``root``."""
    try:
        path.resolve(strict=False).relative_to(Path(root).resolve())
        return True
    except (OSError, ValueError):
        return False


def same_device(path: Path, root: Path) -> bool:
    """Guard against mounts crossing into another filesystem (used by edits)."""
    try:
        return os.stat(path).st_dev == os.stat(root).st_dev
    except OSError:
        return True


def resolve_under_roots(raw: str, roots, *, skip_symlink_roots: bool = False):
    """Find which approved root contains ``raw`` and resolve it there.

    ``roots`` is an iterable of ``(root, label)``. Returns ``(root, label,
    target)`` for the first root that contains the path, or ``None``.

    Two callers needed this and had each written the loop: the config editor,
    which maps a path to a scope, and the root helper, which only answers "is
    this inside something I may touch". The loop looks trivial and is not: it
    must reject NUL bytes and ``..`` before touching the filesystem, must skip
    rather than raise when a root does not contain the path, and must not follow
    a symlinked root. Kept here so the next caller does not rewrite it a third
    time.
    """
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise PathEscape("path must be a non-empty string without NUL bytes")
    if ".." in Path(raw).parts:
        raise PathEscape("path must be absolute and contain no '..' segments")
    for root, label in roots:
        root = Path(root)
        if skip_symlink_roots and root.is_symlink():
            continue
        try:
            target = resolve_within(raw, root, PathPolicy(relative_only=False,
                                                          forbid_symlinks=True))
        except PathEscape:
            continue
        return root, label, target
    return None
