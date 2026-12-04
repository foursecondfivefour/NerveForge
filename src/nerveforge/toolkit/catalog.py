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


#: Answers kept between requests, keyed by endpoint, query, page size and
#: cursor. A panel that re-reads its list on every repaint should not mean a
#: request every repaint, and the registry asks to be cached anyway.
_CACHE: dict[tuple, tuple[float, list[CatalogEntry], str, str]] = {}
_CACHE_TTL = 300.0
#: The registry's own ceiling for one page.
PAGE_LIMIT = 100


def clear_cache() -> None:
    _CACHE.clear()


def _fetch(query: str, *, limit: int, url: str = REGISTRY_URL, timeout: float = TIMEOUT,
           cache: bool = True, cursor: str = "") -> tuple[list[CatalogEntry], str, str]:
    """One registry page: `(entries, next_cursor, error)`."""
    params = {"version": "latest", "limit": str(limit)}
    if query.strip():
        params["search"] = query.strip()[:200]
    if cursor:
        params["cursor"] = cursor
    key = (url, query.strip(), limit, cursor)
    if cache:
        held = _CACHE.get(key)
        if held and time.monotonic() - held[0] < _CACHE_TTL:
            return list(held[1]), held[3], held[2]

    endpoint = f"{url.rstrip('/')}/v0.1/servers?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(endpoint, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:   # noqa: S310
            body = answer.read(2_000_000)
        payload = json.loads(body.decode("utf-8", "replace"))
    except Exception as exc:                       # noqa: BLE001 — reported, not raised
        # A failure is returned, not cached: the network comes back, and a
        # cached outage would outlive it.
        return [], "", f"registry unavailable: {type(exc).__name__}: {exc}"
    entries = parse_answer(payload)
    next_cursor = ""
    meta = payload.get("metadata") if isinstance(payload, dict) else None
    if isinstance(meta, dict) and isinstance(meta.get("nextCursor"), str):
        next_cursor = meta["nextCursor"][:500]
    if cache:
        _CACHE[key] = (time.monotonic(), entries, "", next_cursor)
        # Bound the cache by dropping the oldest half once it grows: a panel
        # is free to search for many things in one session.
        if len(_CACHE) > 128:
            for stale in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:64]:
                _CACHE.pop(stale, None)
    return entries, next_cursor, ""


def search(query: str = "", *, limit: int = DEFAULT_LIMIT, url: str = REGISTRY_URL,
           timeout: float = TIMEOUT, cache: bool = True) -> tuple[list[CatalogEntry], str]:
    """`(entries, error)` for one raw registry query. An error means empty, never partial.

    This is the registry's own search, which matches a substring of the
    *name* and nothing else. It is what `POST /api/mcp/catalogue/add` uses to
    re-read one entry by its exact name; a person's words go to :func:`find`.
    """
    limit = max(1, min(int(limit), MAX_LIMIT))
    entries, _, error = _fetch(query, limit=limit, url=url, timeout=timeout, cache=cache)
    return entries, error


# -- relevance ---------------------------------------------------------------
#: Words that say nothing about which server is wanted: every entry is an MCP
#: server, so "mcp server for postgres" is a search for "postgres".
STOP_WORDS = frozenset({
    "mcp", "server", "servers", "the", "a", "an", "for", "and", "or", "of", "to", "with",
    "in", "on", "by", "tool", "tools", "model", "context", "protocol", "plugin",
    "для", "и", "или", "с", "в", "на", "по", "сервер", "сервера", "серверы", "инструмент",
})

#: Russian words people type, and the English the registry is written in. Keys
#: are stems: "файл" matches "файлы", "файлами". Small on purpose — the common
#: subjects, not a dictionary.
RU_TERMS = {
    "файл": ("filesystem", "file"), "папк": ("filesystem",), "диск": ("filesystem",),
    "баз": ("database",), "данн": ("database",), "бд": ("database",), "постгр": ("postgres",),
    "браузер": ("browser",), "сайт": ("web",), "веб": ("web",), "поиск": ("search",),
    "гит": ("git",), "гитхаб": ("github",), "документ": ("docs",), "памят": ("memory",),
    "погод": ("weather",), "карт": ("maps",), "почт": ("email",), "письм": ("email",),
    "календар": ("calendar",), "заметк": ("notes",), "таблиц": ("sheets",),
    "телеграм": ("telegram",), "слак": ("slack",), "докер": ("docker",),
    "кубер": ("kubernetes",), "облак": ("cloud",), "платеж": ("payments",),
    "платёж": ("payments",), "перевод": ("translate",), "картин": ("image",),
    "изображ": ("image",), "видео": ("video",), "музык": ("music",),
    "новост": ("news",), "финанс": ("finance",), "крипт": ("crypto",),
    "безопасн": ("security",), "реверс": ("reverse",), "дизассембл": ("disassembler",),
    "отладк": ("debugger",), "терминал": ("shell",), "консол": ("shell",),
}

#: Leading parts of a registry name that are hosting, not identity:
#: `io.github.acme/thing` is acme's thing; "github" there matches everything.
_HOST_PARTS = ("io.github.", "com.github.", "io.gitlab.", "com.gitlab.", "ai.smithery.")
MAX_TERMS = 4


def _words(text: str) -> list[str]:
    import re
    return [word for word in re.split(r"[^0-9a-zа-яё]+", text.lower()) if word]


def query_terms(query: str) -> list[str]:
    """The subject words of a query, translated where we know the word."""
    words = _words(query)
    terms: list[str] = []
    for word in words:
        if word in STOP_WORDS:
            continue
        # The longest stem wins: "гитхаб" starts with "гит" and "картинка"
        # with "карт", and neither is about git or maps.
        stems = [stem for stem in RU_TERMS if word.startswith(stem)]
        mapped = RU_TERMS[max(stems, key=len)] if stems else None
        for term in (mapped or (word,)):
            if len(term) >= 2 and term not in terms:
                terms.append(term)
    if not terms:
        # "mcp" alone: nothing left after the stop words, so search for it.
        terms = [word for word in words if len(word) >= 2][:1]
    return terms[:MAX_TERMS]


def _owner_and_short(name: str) -> tuple[str, str]:
    lowered = name.lower()
    namespace, _, short = lowered.rpartition("/")
    for prefix in _HOST_PARTS:
        if namespace.startswith(prefix):
            namespace = namespace[len(prefix):]
            break
    owner = namespace.rsplit(".", 1)[-1] if namespace else ""
    return owner, short or lowered


def relevance(entry: CatalogEntry, terms: list[str]) -> tuple[int, int]:
    """`(terms matched, score)` of one entry; `(0, 0)` means off topic.

    The registry matched a substring of the whole name, hosting prefix
    included, so every `io.github.*` entry "matched" a search for github, and
    a description was never looked at. Here the short name counts most, then
    the title, the owner and the description — and a hit in the hosting
    prefix counts for nothing.
    """
    owner, short = _owner_and_short(entry.name)
    short_words = set(_words(short))
    title_words = set(_words(entry.title))
    text_words = set(_words(entry.description))
    title, description = entry.title.lower(), entry.description.lower()
    matched = score = 0
    for term in terms:
        points = 0
        if short in (term, f"{term}-mcp", f"mcp-{term}", f"{term}-mcp-server",
                     f"mcp-server-{term}", f"{term}-server"):
            points = 100
        elif term in short_words:
            points = 60
        elif term in short:
            points = 35
        if term in title_words:
            points = max(points, 45)
        elif term in title:
            points = max(points, 25)
        if owner == term:
            # `io.github.github/github-mcp-server`: the vendor's own server.
            points += 20
        if term in text_words:
            points += 12
        elif term in description:
            points += 6
        if points:
            matched += 1
            score += points
    return matched, score


def find(query: str, *, limit: int = DEFAULT_LIMIT, url: str = REGISTRY_URL,
         timeout: float = TIMEOUT, cache: bool = True) -> tuple[list[CatalogEntry], str]:
    """A person's search: `(entries most relevant first, error)`.

    The registry can only match a substring of a name, so one request for the
    whole phrase found nothing for "postgres database" and everything for
    "github". Each subject word is asked for separately — as written and as
    the start of the short name (`/word`) — the answers are merged, and the
    ranking is done here by :func:`relevance`. Entries that match no word at
    all are dropped instead of padding the list.
    """
    limit = max(1, min(int(limit), MAX_LIMIT))
    terms = query_terms(query)
    if not terms:
        entries, error = search("", limit=limit, url=url, timeout=timeout, cache=cache)
        return ranked(entries)[:limit], error

    # (query, pages): the short-name form is precise and one page is enough;
    # the bare word is broad and gets a second page.
    plan: list[tuple[str, int]] = []
    for term in terms:
        plan.append((f"/{term}", 1))
        plan.append((term, 2))
    if len(terms) > 1:
        plan.append(("-".join(terms), 1))

    def run(item: tuple[str, int]) -> tuple[list[CatalogEntry], str]:
        text, pages = item
        found: list[CatalogEntry] = []
        cursor = ""
        for _ in range(pages):
            entries, cursor, error = _fetch(text, limit=PAGE_LIMIT, url=url,
                                            timeout=timeout, cache=cache, cursor=cursor)
            if error:
                return found, error
            found.extend(entries)
            if not cursor:
                break
        return found, ""

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(6, len(plan))) as pool:
        answers = list(pool.map(run, plan))

    merged: dict[str, CatalogEntry] = {}
    errors = []
    for entries, error in answers:
        if error:
            errors.append(error)
        for entry in entries:
            merged.setdefault(entry.name, entry)
    if not merged and errors:
        return [], errors[0]

    scored = []
    for entry in merged.values():
        matched, score = relevance(entry, terms)
        if matched:
            scored.append((entry, matched, score))
    # All words before some words, then the score; ties go to what can start
    # here, then stars, then the name — a stable order.
    scored.sort(key=lambda row: (-row[1], -row[2], not row[0].startable,
                                 -row[0].stars, row[0].name.lower()))
    # A partial failure (one of several requests) still returns the rest.
    return [row[0] for row in scored[:limit]], ""


def ranked(entries: list[CatalogEntry]) -> list[CatalogEntry]:
    """Startable first, then by stars, then by name — a stable order."""
    return sorted(entries, key=lambda e: (not e.startable, -e.stars, e.name.lower()))
