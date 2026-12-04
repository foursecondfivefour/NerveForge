"""MCP servers from the public registry, fetched rather than hardcoded.

The preset list is finite because somebody wrote it. The registry is not: it is
the ecosystem's own index, and a server added there today is available here
tomorrow with no release of NerveForge in between. This module is the bridge
between that index and the shape the rest of the toolkit already understands —
:class:`~nerveforge.toolkit.registry.Preset`.

Everything here is written on the assumption that the registry is **untrusted
input**. A registry entry is a JSON document published by a stranger: its name
becomes an argv, its URL becomes a request, its description becomes text on a
panel. So nothing is passed through as-is:

* a package is only ever run through a runtime this module knows how to invoke
  (`npx`, `uvx`, `dnx`, `docker run`), never as a bare `command` field;
* an endpoint must be `https`, or `http` on loopback, and it is *not* fetched
  while importing — only when the panel asks;
* text is flattened to one line and truncated, so a description cannot inject
  markup or a hundred kilobytes of filler into the UI;
* a fetch failure returns an empty list with a reason, never an exception and
  never a partial list that looks complete.

The registry's REST shape (v0.1), as of the 2026-07-28 revision of the spec::

    GET /v0.1/servers?search=...&version=latest&limit=...
    {"servers": [{"server": {"name", "description", "version",
                             "repository": {"url", "source", "subfolder"},
                             "packages": [{"registryType", "identifier",
                                           "version", "runtimeHint",
                                           "transport", "environmentVariables"}],
                             "remotes": [{"type", "url", "headers"}]},
                  "_meta": {"io.modelcontextprotocol.registry/official": {...}}}],
     "metadata": {"nextCursor": ...}}
"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, replace

from .registry import Preset

REGISTRY_URL = "https://registry.modelcontextprotocol.io"
DEFAULT_LIMIT = 20
MAX_LIMIT = 50
TIMEOUT = 10.0

#: Package managers this module knows how to turn into an argv. A registry
#: entry naming anything else is shown but not offered for a one-click start.
RUNTIMES = {
    "npm": ("npx", "-y"),
    "pypi": ("uvx",),
    "oci": ("docker", "run", "--rm", "-i"),
    "nuget": ("dnx",),
}

#: Transports that need no local process: a URL and maybe a header.
REMOTE_TYPES = ("streamable-http", "sse")


@dataclass(frozen=True)
class CatalogEntry:
    """One server from the registry, in the panel's vocabulary."""

    name: str
    title: str
    description: str
    version: str
    transport: str                       # stdio | http
    command: tuple[str, ...] = ()        # for stdio, already a safe argv
    url: str = ""                        # for http, validated
    repository: str = ""
    stars: int = 0
    published_at: str = ""
    env: dict[str, str] = field(default_factory=dict)
    #: Why this entry cannot be started in one click on this machine, if it
    #: cannot. Presented, not hidden: a greyed row with a reason teaches more
    #: than a row that is missing.
    blocked_by: str = ""

    @property
    def startable(self) -> bool:
        return not self.blocked_by

    def as_preset(self) -> Preset:
        """The same entry as something `McpService.preset` already accepts."""
        return Preset(
            id=self.name,
            title=self.title or self.name,
            transport=self.transport,
            kind="catalogue",
            summary=self.description,
            command=self.command,
            url=self.url,
            extra_env=dict(self.env),
            needs_binary=self.command[0] if self.command else "",
            homepage=self.repository,
            note=f"From the MCP registry, version {self.version}."
                 + (f" Blocked by: {self.blocked_by}." if self.blocked_by else ""),
        )

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "version": self.version,
            "transport": self.transport,
            "command": list(self.command),
            "url": self.url,
            "repository": self.repository,
            "stars": self.stars,
            "published_at": self.published_at,
            "env": sorted(self.env),
            "startable": self.startable,
            "blocked_by": self.blocked_by,
        }


def _one_line(text: object, limit: int = 240) -> str:
    """Flatten untrusted text: no newlines, no repeated blanks, bounded."""
    if not isinstance(text, str):
        return ""
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1].rstrip() + "…"


def _count(value: object) -> int:
    """A star count from the registry; anything that is not a number is 0.

    ``int()`` on a string such as ``"1.2k"`` raised, and one odd entry turned
    the whole search into an error.
    """
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value))  # type: ignore[call-overload]
    except (TypeError, ValueError, OverflowError):
        return 0


def _is_local(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1")


def safe_endpoint(url: object) -> tuple[str, str]:
    """`(url, "")` when it is a place we would send a request, else `("", why)`.

    Starts a remote server without a person reading the URL is the risk this
    exists to remove. HTTPS anywhere, or plain HTTP on loopback — the same rule
    the presets follow, applied to a document a stranger wrote.
    """
    if not isinstance(url, str) or not url.strip():
        return "", "no endpoint"
    url = url.strip()
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return "", f"unsupported scheme {parts.scheme or 'none'}"
    if parts.scheme == "http" and not _is_local(url):
        return "", "plain http to a remote host"
    if not parts.hostname:
        return "", "no host"
    return url, ""


def safe_command(packages: object) -> tuple[tuple[str, ...], str, dict[str, str]]:
    """`(argv, blocked_by, env)` from a registry `packages` list.

    Only the runtimes in :data:`RUNTIMES` are honoured, and the identifier has
    to look like a package name. A registry entry cannot make this function
    return `("/bin/sh", "-c", ...)`, which is the whole point.
    """
    if not isinstance(packages, list):
        return (), "no package", {}
    chosen = None
    for package in packages:
        if isinstance(package, dict) and str(package.get("registryType", "")).lower() in RUNTIMES:
            chosen = package
            break
    if chosen is None:
        return (), "no package a known runtime can install", {}

    identifier = _one_line(chosen.get("identifier"), 200)
    # A package identifier is a name, not a path and not an option: `-x` would
    # be read as a flag by the runtime, and `/bin/sh` would be a file.
    if (not identifier or any(ch.isspace() for ch in identifier)
            or identifier[0] in "-./\\" or "\\" in identifier):
        return (), "the package name is not usable", {}

    registry_type = str(chosen.get("registryType", "")).lower()
    argv = (*RUNTIMES[registry_type], identifier)

    env: dict[str, str] = {}
    for variable in chosen.get("environmentVariables") or []:
        if isinstance(variable, dict):
            name = _one_line(variable.get("name"), 80)
            if name and name.replace("_", "").isalnum():
                # Values are deliberately empty: a secret is typed by the
                # operator, never carried in a registry document.
                env[name] = ""
    if chosen.get("transport") and str(chosen["transport"]).lower() not in ("stdio", ""):
        return argv, f"the package speaks {chosen['transport']}, not stdio", env
    return argv, "", env


def parse_server(record: object) -> CatalogEntry | None:
    """One `servers[]` element to a `CatalogEntry`, or `None` if unusable."""
    if not isinstance(record, dict):
        return None
    server = record.get("server")
    if not isinstance(server, dict):
        return None
    name = _one_line(server.get("name"), 120)
    if not name:
        return None

    official = {}
    meta = record.get("_meta")
    if isinstance(meta, dict):
        official = meta.get("io.modelcontextprotocol.registry/official") or {}
    if isinstance(official, dict) and official.get("isLatest") is False:
        return None

    # A repository link is shown, never fetched, so it does not have to pass
    # `safe_endpoint` — it only has to fit in a panel row.
    repository = ""
    repo = server.get("repository")
    if isinstance(repo, dict):
        repository = _one_line(repo.get("url"), 200)
        # It becomes an <a href> in the panel. The registry is anyone's to
        # publish to, so only a web address is a link; `javascript:` or
        # `data:` is dropped rather than handed to the browser.
        if not repository.lower().startswith(("https://", "http://")):
            repository = ""

    entry = CatalogEntry(
        name=name,
        title=_one_line(server.get("title") or name.split("/")[-1], 120),
        description=_one_line(server.get("description"), 300),
        version=_one_line(server.get("version"), 40),
        transport="http",
        repository=repository,
        stars=_count(official.get("stars")) if isinstance(official, dict) else 0,
        published_at=(_one_line(official.get("publishedAt"), 40)
                      if isinstance(official, dict) else ""),
    )

    argv, blocked, env = safe_command(server.get("packages"))
    if argv and not blocked:
        return replace(entry, transport="stdio", command=argv, env=env)
    # A package that cannot run here (it speaks HTTP, not stdio) used to win
    # over a usable remote of the same server, and the row was shown as
    # blocked although the registry offered a way in.
    package = replace(entry, transport="stdio", command=argv, env=env,
                      blocked_by=blocked) if argv else None

    # A remote is the intended way in when there are any, so a refused endpoint
    # is the more useful reason than "no package": it names the actual problem.
    remotes = server.get("remotes")
    if isinstance(remotes, list) and remotes:
        for remote in remotes:
            if not isinstance(remote, dict):
                continue
            if str(remote.get("type", "")).lower() not in REMOTE_TYPES:
                continue
            url, why = safe_endpoint(remote.get("url"))
            if url:
                return replace(entry, url=url)
            blocked = blocked if blocked != "no package" else why
    if package is not None:
        return package
    return replace(entry, blocked_by=blocked or "nothing this bridge can start")


def parse_answer(payload: object) -> list[CatalogEntry]:
    """The `servers` array of a registry answer, de-duplicated by name."""
    if not isinstance(payload, dict):
        return []
    seen: dict[str, CatalogEntry] = {}
    for record in payload.get("servers") or []:
        entry = parse_server(record)
        if entry is None:
            continue
        # A later record for the same name is a newer revision; the last one
        # wins, which is what the registry's ordering promises.
        seen[entry.name] = entry
    return list(seen.values())


#: Answers kept between requests, keyed by endpoint and query. A panel that
#: re-reads its list on every repaint should not mean a request every repaint,
#: and the registry asks to be cached anyway.
_CACHE: dict[tuple[str, str, int], tuple[float, list[CatalogEntry], str]] = {}
_CACHE_TTL = 300.0


def clear_cache() -> None:
    _CACHE.clear()


def search(query: str = "", *, limit: int = DEFAULT_LIMIT, url: str = REGISTRY_URL,
           timeout: float = TIMEOUT, cache: bool = True) -> tuple[list[CatalogEntry], str]:
    """`(entries, error)`. An error means the list is empty, never partial."""
    limit = max(1, min(int(limit), MAX_LIMIT))
    params = {"version": "latest", "limit": str(limit)}
    if query.strip():
        params["search"] = query.strip()[:200]
    key = (url, query.strip(), limit)
    if cache:
        held = _CACHE.get(key)
        if held and time.monotonic() - held[0] < _CACHE_TTL:
            return list(held[1]), held[2]

    endpoint = f"{url.rstrip('/')}/v0.1/servers?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(endpoint, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:   # noqa: S310
            body = answer.read(2_000_000)
        payload = json.loads(body.decode("utf-8", "replace"))
    except Exception as exc:                       # noqa: BLE001 — reported, not raised
        # A failure is returned, not cached: the network comes back, and a
        # cached outage would outlive it.
        return [], f"registry unavailable: {type(exc).__name__}: {exc}"
    entries = parse_answer(payload)
    if cache:
        _CACHE[key] = (time.monotonic(), entries, "")
        # Bound the cache by dropping the oldest half once it grows: a panel
        # is free to search for many things in one session.
        if len(_CACHE) > 64:
            for stale in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:32]:
                _CACHE.pop(stale, None)
    return entries, ""


def ranked(entries: list[CatalogEntry]) -> list[CatalogEntry]:
    """Startable first, then by stars, then by name — a stable order."""
    return sorted(entries, key=lambda e: (not e.startable, -e.stars, e.name.lower()))
