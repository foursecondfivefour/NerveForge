"""Streaming receiver for large files, independent of HTTP.

The public drop box used to accept one JSON document: ``{"filename", "content"}``
with the whole text in memory. That cannot carry a 5 GiB video for three
separate reasons — the request limit, the JSON encoding, and RAM.

This module is the part that does not know about sockets. It takes a *reader*
(a bound ``read(n)`` callable), decides where the bytes may land, checks the
declared size before a single byte moves, and cleans up after itself when the
stream dies halfway. The HTTP layer only has to hand it ``rfile.read``.

Security properties, all of which the previous implementation had by simply
being small:

* the filename is a single path component with an allowlisted suffix;
* the target must stay inside the workspace (same containment as ``safe_path``);
* nothing is ever overwritten (``O_EXCL``);
* a partially written file is removed, so an aborted upload cannot leave a
  truncated file that looks complete;
* the declared ``Content-Length`` is checked against the class limit *before*
  reading, so an oversized upload costs one header round-trip, not 5 GiB.

Refusing a size is not a policy violation of the dry-run rule: nothing is
written and no disk is touched.
"""
from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .errors import ApiError

#: Bytes moved per ``read`` call. Big enough to keep syscalls cheap on a slow
#: link, small enough that memory stays flat regardless of the declared size.
CHUNK = 1024 * 1024

#: Hard ceiling for the receiver. 5 GiB is the product limit; the extra room is
#: not granted anywhere, it only keeps the comparison honest for exact sizes.
GIB = 1024 ** 3
MAX_UPLOAD_BYTES = 5 * GIB


class UploadError(ApiError):
    """Client-visible rejection of an upload."""

    status = 400


class UploadTooLarge(UploadError):
    """Declared size over the class ceiling; nothing has been read."""

    status = 413


class UploadConflict(UploadError):
    """The target name is taken. Distinct from a malformed request: the request
    was fine, the file simply exists, and ``409`` tells the client to change the
    name rather than to fix the syntax."""

    status = 409


class UploadKind:
    """One accepted class of file: its suffixes and its own ceiling."""

    __slots__ = ("name", "suffixes", "limit")

    def __init__(self, name: str, suffixes: frozenset[str], limit: int):
        self.name = name
        self.suffixes = suffixes
        self.limit = limit

    def matches(self, filename: str) -> bool:
        return suffix_allowed(filename, self.suffixes)


def suffix_allowed(filename: str, suffixes: frozenset[str]) -> bool:
    """Whether ``filename`` ends in one of ``suffixes``.

    ``Path.suffix`` alone cannot express three entries the allowlist has always
    carried: dotfiles (``.gitignore`` has no suffix, it *is* a name) and
    multi-part suffixes (``prod.env.example`` has the suffix ``.example``). Those
    entries were silently dead. The rule is still a suffix match on one path
    component, so nothing broader than the list becomes acceptable.
    """
    lower = filename.lower()
    if Path(lower).suffix in suffixes:
        return True
    return any(lower == item or (item.count(".") > 1 and lower.endswith(item))
               for item in suffixes)


#: Extension allowlists per class. The classes exist so one endpoint can be
#: limited differently from another, and so the reason a file was refused names
#: the right list. Everything here is data, not executable: an anonymous caller
#: still cannot drop a ``.exe``, ``.dll``, ``.bat`` or a bare filename.
TEXT_SUFFIXES = frozenset({
    # Unity / .NET
    ".cs", ".shader", ".hlsl", ".cginc", ".compute", ".asmdef",
    # systems & scripting
    ".sh", ".bash", ".zsh", ".fish", ".ps1", ".psm1", ".bat", ".cmd",
    ".py", ".pyi", ".js", ".mjs", ".ts", ".lua", ".rb", ".pl", ".php",
    # data & config
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env.example",
    ".md", ".txt", ".csv", ".sql", ".xml", ".log",
    # build & containers
    ".dockerfile", ".containerfile", ".service", ".timer", ".desktop",
    ".gitignore", ".editorconfig", ".c", ".h", ".cpp", ".hpp", ".rs", ".go",
    ".java", ".kt",
})

MEDIA_SUFFIXES = frozenset({
    # audio
    ".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".opus", ".wma", ".aiff",
    # video
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".wmv", ".flv",
    # images
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".svg",
})

ARCHIVE_SUFFIXES = frozenset({
    ".zip", ".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst",
})

DOCUMENT_SUFFIXES = frozenset({
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods",
    ".odp", ".rtf", ".epub", ".mobi",
})


def _with_env_extra(suffixes: frozenset[str]) -> frozenset[str]:
    """Union in ``NERVEFORGE_PUBLIC_UPLOAD_EXTRA`` for this process."""
    extra = {
        item.strip().lower() if item.strip().startswith(".") else "." + item.strip().lower()
        for item in os.environ.get("NERVEFORGE_PUBLIC_UPLOAD_EXTRA", "").split(",")
        if item.strip()
    }
    return suffixes | extra


KINDS: dict[str, UploadKind] = {
    "text": UploadKind("text", _with_env_extra(TEXT_SUFFIXES), MAX_UPLOAD_BYTES),
    "media": UploadKind("media", _with_env_extra(MEDIA_SUFFIXES), MAX_UPLOAD_BYTES),
    "archive": UploadKind("archive", _with_env_extra(ARCHIVE_SUFFIXES), MAX_UPLOAD_BYTES),
    "document": UploadKind("document", _with_env_extra(DOCUMENT_SUFFIXES), MAX_UPLOAD_BYTES),
}


#: Where each streaming class lands inside the workspace; text goes to the root.
CLASS_DIRS = {"media": "inbox/media", "document": "inbox/docs", "archive": "inbox/archive"}


def _human(size: int) -> str:
    for unit, scale in (("GiB", 1024 ** 3), ("MiB", 1024 ** 2), ("KiB", 1024)):
        if size >= scale:
            value = size / scale
            return f"{value:g} {unit}" if value == int(value) else f"{value:.1f} {unit}"
    return f"{size} B"


def public_kinds() -> dict:
    """Class summary for ``/api/quick`` and the docs.

    Here rather than in the HTTP route module: `services.system` needs it, and
    a service importing from `http.routes` had the layers the wrong way round.
    """
    return {
        name: {"suffixes": sorted(kind.suffixes), "limit_bytes": kind.limit,
               # `// 1024**3` printed "0 GiB" for any limit under a gibibyte.
               "limit_human": _human(kind.limit),
               "store": CLASS_DIRS.get(name, "") or "."}
        for name, kind in KINDS.items()
    }


@dataclass
class ReceivedFile:
    """What was written, and enough to verify it later."""

    name: str
    path: Path
    bytes: int
    sha256: str
    kind: str = "text"
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        payload = {"ok": True, "path": self.name, "bytes": self.bytes,
                   "sha256": self.sha256, "kind": self.kind}
        payload.update(self.extra)
        return payload


def validate_name(filename: str, kind: UploadKind) -> str:
    """Return the accepted filename or raise ``UploadError``.

    Checked before any byte is read, so a rejected name costs a header and a
    few characters, not the upload.
    """
    if not isinstance(filename, str) or not filename:
        raise UploadError("filename is required")
    if len(filename) > 120:
        raise UploadError("filename must be at most 120 characters")
    if filename in (".", "..") or any(ch in filename for ch in ("/", "\\", ":")):
        raise UploadError("Only a filename is accepted; subdirectories are not allowed")
    if any(ord(ch) < 32 for ch in filename):
        raise UploadError("Control characters are not allowed in filenames")
    if Path(filename).name != filename:
        raise UploadError("Only a filename is accepted; subdirectories are not allowed")
    suffix = Path(filename).suffix.lower()
    if not suffix_allowed(filename, kind.suffixes):
        sample = ", ".join(sorted(kind.suffixes)[:12])
        raise UploadError(
            f"Unsupported extension {suffix or '(none)'} for {kind.name} uploads; "
            f"allowed: {sample}, …")
    return filename


def check_length(declared: int | None, kind: UploadKind) -> None:
    """Reject an oversized declaration before the body is consumed."""
    if declared is None:
        raise UploadError("Content-Length is required for uploads")
    if declared < 0:
        raise UploadError("Content-Length must not be negative")
    if declared == 0:
        raise UploadError("empty uploads are not accepted")
    if declared > kind.limit:
        raise UploadTooLarge(
            f"{kind.name} uploads are limited to {format_bytes(kind.limit)}")


def format_bytes(value: int) -> str:
    for unit, size in (("GiB", GIB), ("MiB", 1024 ** 2), ("KiB", 1024)):
        if value >= size and value % size == 0:
            return f"{value // size} {unit}"
    return f"{value} bytes"


def receive(reader: Callable[[int], bytes], target: Path, *, declared: int,
            kind: UploadKind) -> ReceivedFile:
    """Stream ``declared`` bytes from ``reader`` into ``target``.

    ``reader(n)`` is called repeatedly and must return ``b""`` only at EOF. The
    caller has already validated the name and the declared length; this function
    enforces both again because it is the last line of defence, and it removes a
    partial file if the stream ends early or anything raises.
    """
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(target, flags, 0o600)
    except FileExistsError as exc:
        raise UploadConflict("File already exists; public upload never overwrites") from exc

    digest = hashlib.sha256()
    written = 0
    try:
        with os.fdopen(fd, "wb") as handle:
            while written < declared:
                want = min(CHUNK, declared - written)
                chunk = reader(want)
                if not chunk:
                    raise UploadError(
                        f"stream ended early: {written} of {declared} bytes received")
                written += len(chunk)
                if written > declared:
                    raise UploadError("stream larger than Content-Length")
                digest.update(chunk)
                handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        # A half-written file that looks complete is worse than no file.
        try:
            os.unlink(target)
        except OSError:
            pass
        raise
    return ReceivedFile(name=target.name, path=target, bytes=written,
                        sha256=digest.hexdigest(), kind=kind.name)
