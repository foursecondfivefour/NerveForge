"""Skills, the tool registry, and MCP servers from the panel and the agent.

One rule shapes this whole module: nothing here starts a process or reaches the
network unless the request explicitly asks for it. `GET /api/mcp` is cheap and
safe; `POST /api/mcp/connect` starts a child; `POST /api/mcp/call` talks to it.
An agent exploring the API should be able to read everything without causing
anything to happen. The one exception is deliberate and named here: reading
`/api/mcp` opens the always-on documentation server (see
`mcpservice.always_on`). It is an HTTPS endpoint, so nothing is spawned and
nothing runs locally — but it is a request, and a rule with a silent exception
is worse than a rule with a stated one.
"""
from __future__ import annotations

import re

from ..._version import __version__
from ...core.errors import BadRequest, Conflict, NotFound, TooManyRequests
from ...toolkit import catalog, installer, mcpserver, mcpservice, registry, skillcatalog, skilldoc, skillrank, skillsource, tools
from ..router import RouteTable

SKILLS_PATH = "/api/skills"
SKILL_PATH = "/api/skills/"

#: `<id>` only, and `<id>/SKILL.md` in either case. Patterns rather than
#: prefixes: a skill id and a suffix have a shape, and a route that accepted any
#: tail would also accept a route that does not exist yet.
SKILL_DOC_RE = re.compile(r"^/api/skills/[^/]+/[Ss][Kk][Ii][Ll][Ll]\.md$")
SKILL_VALIDATE_RE = re.compile(r"^/api/skills/[^/]+/validate$")
#: A downloaded skill's removal, by exactly the name the spec allows.
SKILL_DL_RE = re.compile(r"^/api/skills/downloaded/[a-z0-9][a-z0-9-]{0,63}$")
#: `<id>/check-updates` and `<id>/update` for a downloaded skill. The name
#: repeats the spec's shape so a path cannot reach the filesystem as anything
#: but a skill folder.
SKILL_DL_ACTION_RE = re.compile(
    r"^/api/skills/downloaded/(?P<name>[a-z0-9][a-z0-9-]{0,63})"
    r"/(?P<action>check-updates|update)$")
TOOLS_PATH = "/api/tools"
MCP_PATH = "/api/mcp"
PRESETS_PATH = "/api/mcp/presets"
CATALOGUE_PATH = "/api/mcp/catalogue"
CATALOGUE_ADD_PATH = "/api/mcp/catalogue/add"


def _service(handler) -> mcpservice.McpService:
    service = getattr(handler.app, "mcp", None)
    if service is None:
        raise BadRequest("the MCP service is not available in this build")
    return service


# -- skills ------------------------------------------------------------------
def get_skills(handler, path):
    query = _query(handler, "q")
    state = _query(handler, "state")
    rows = skilldoc.search(query) if query else skilldoc.listing()
    if state:
        rows = [row for row in rows if row["state"] == state]
    return handler.send_json({"skills": rows, "summary": skilldoc.summary()})


def get_skill(handler, path):
    skill_id = path[len(SKILL_PATH):].strip("/")
    if not skill_id or "/" in skill_id:
        raise NotFound("skill not found")
    row = skilldoc.get(skill_id)
    if row is None:
        raise NotFound(f"unknown skill: {skill_id}")
    return handler.send_json(row)


def get_skill_document(handler, path):
    """One skill as a portable `SKILL.md`.

    The bridge's own view of a skill (`body`) is the procedure alone, because
    the verdict and the tool list sit next to it as fields. Another agent gets
    no such fields, so this route returns the file that carries them in YAML —
    the same bytes a repository checkout holds, which is what makes it
    copyable into `.agents/skills/` without editing.
    """
    skill_id = _skill_id(path, SKILL_PATH, "skill.md")
    content = skilldoc.document(skill_id, version=__version__)
    if content is None:
        raise NotFound(f"unknown skill: {skill_id}")
    return handler.send_bytes(content.encode("utf-8"), "text/markdown; charset=utf-8")


def get_skills_bundle(handler, path):
    return handler.send_json({"version": __version__, "skills": skilldoc.documents(version=__version__)})


def get_skill_validate(handler, path):
    skill_id = _skill_id(path, SKILL_PATH, "validate")
    if skill_id not in skillcatalog.BY_ID:
        raise NotFound(f"unknown skill: {skill_id}")
    problems = skilldoc.validate(skill_id)
    return handler.send_json({"id": skill_id, "valid": not problems, "problems": problems})


def _skill_id(path: str, prefix: str, suffix: str) -> str:
    """The id between the prefix and the suffix, closing the skill's folder.

    `/api/skills/<id>/SKILL.md` and `/api/skills/<id>/skill.md` both answer:
    the first is what the standard's own layout uses, and an agent that has
    one of them in front of it should not have to discover that the other is
    the accepted spelling.
    """
    body = path.split("?", 1)[0]
    if not body.startswith(prefix) or not body.lower().endswith("/" + suffix):
        raise NotFound("skill not found")
    rest = body[len(prefix): -len(suffix) - 1]
    if not rest or "/" in rest:
        raise NotFound("skill not found")
    return rest


def post_tool_install(handler, path):
    """Download one tool from its GitHub releases, verified, into the data dir.

    Same shape as the cloudflared install: a failed download is a 409 with the
    reason, and nothing is left on disk.
    """
    data = handler.read_json()
    _only(data, {"id"})
    tool_id = str(data.get("id") or "").strip()
    spec = tools.BY_ID.get(tool_id)
    if spec is None:
        raise NotFound(f"unknown tool: {tool_id}")
    if spec.module and not spec.download_available():
        raise BadRequest(f"{tool_id} is a Python package; install it with pip "
                         f"(no download is offered for it)")
    try:
        report = installer.install(spec)
    except installer.ToolInstallError as exc:
        raise Conflict(str(exc)) from exc
    return handler.send_json(report, 201)


def get_tool_plan(handler, path):
    tool_id = _query(handler, "id")
    spec = tools.BY_ID.get(tool_id)
    if spec is None:
        raise NotFound(f"unknown tool: {tool_id}")
    return handler.send_json(installer.plan(spec))


def get_tools(handler, path):
    category = _query(handler, "category")
    rows = tools.search(_query(handler, "q") or "") if _query(handler, "q") else tools.status()
    if category:
        rows = [row for row in rows if row["category"] == category]
    return handler.send_json({"tools": rows, "summary": tools.summary()})


# -- MCP client --------------------------------------------------------------
def get_mcp(handler, path):
    """MCP state. Also opens the always-on documentation server, by design."""
    service = _service(handler)
    service.ensure_always_on()
    return handler.send_json(service.status())


def get_mcp_docs(handler, path):
    """The documentation server's tools, connected on first use."""
    service = _service(handler)
    server_id = _query(handler, "id") or "context7"
    _ensure_docs(service, server_id)
    try:
        rows = service.docs(server_id)
    except mcpservice.McpServiceError as exc:
        raise Conflict(str(exc)) from exc
    return handler.send_json({"id": server_id, "tools": rows,
                              "usage": (f"POST /api/mcp/call with "
                                        f"{{\"id\": \"{server_id}\", \"tool\": ...}}")})


def post_mcp_docs_call(handler, path):
    """Call a documentation tool by name, without a prior tools call.

    `post_mcp_call` refuses a tool it has not seen listed; for the always-on
    server that is the wrong answer after a reconnect, and it is the one call
    an agent makes without exploring first. The arguments are passed through
    unchanged so this does not become a second, divergent API.
    """
    data = handler.read_json()
    _only(data, {"id", "tool", "arguments", "timeout"})
    server_id = _require_id(data)
    tool = str(data.get("tool") or "").strip()
    if not tool:
        raise BadRequest("tool is required")
    arguments = data.get("arguments")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise BadRequest("arguments must be an object")
    timeout = _timeout(data)
    service = _service(handler)
    _ensure_docs(service, server_id)
    try:
        result = service.call(server_id, tool, arguments, timeout=timeout)
    except mcpservice.McpServiceError as exc:
        message = str(exc)
        if "unknown MCP server" in message:
            raise NotFound(message) from exc
        if "cannot connect" in message:
            raise Conflict(message) from exc
        raise BadRequest(message) from exc
    return handler.send_json(result)


def _ensure_docs(service, server_id: str) -> None:
    """Connect the always-on server; anything else must be asked for."""
    if server_id in service.always_on():
        service.ensure_always_on()


def get_presets(handler, path):
    return handler.send_json({"presets": registry.preset_list()})


def post_mcp_connect(handler, path):
    data = handler.read_json()
    _only(data, {"id", "force"})
    server_id = _require_id(data)
    try:
        session = _service(handler).connect(server_id, force=bool(data.get("force", False)))
    except mcpservice.McpServiceError as exc:
        raise Conflict(str(exc)) from exc
    return handler.send_json(session.info(), 201)


def post_mcp_disconnect(handler, path):
    data = handler.read_json()
    _only(data, {"id"})
    server_id = _require_id(data)
    if not _service(handler).disconnect(server_id):
        raise NotFound(f"{server_id} is not connected")
    return handler.send_json({"ok": True, "id": server_id})


def get_mcp_tools(handler, path):
    server_id = _query(handler, "id")
    if not server_id:
        raise BadRequest("id is required")
    try:
        rows = _service(handler).tools(server_id, refresh=_query(handler, "refresh") == "1")
    except mcpservice.McpServiceError as exc:
        raise Conflict(str(exc)) from exc
    return handler.send_json({"id": server_id, "tools": rows})


def post_mcp_call(handler, path):
    data = handler.read_json()
    _only(data, {"id", "tool", "arguments", "timeout", "allow_mutating"})
    server_id = _require_id(data)
    tool = str(data.get("tool") or "").strip()
    if not tool:
        raise BadRequest("tool is required")
    arguments = data.get("arguments")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise BadRequest("arguments must be an object")
    timeout = _timeout(data)
    try:
        result = _service(handler).call(
            server_id, tool, arguments, timeout=timeout,
            allow_mutating=bool(data.get("allow_mutating", False)))
    except mcpservice.McpServiceError as exc:
        message = str(exc)
        if "changes state" in message or "mutat" in message:
            raise Conflict(message) from exc
        if "no answer within" in message or "timed out" in message:
            raise TooManyRequests(message) from exc
        if "unknown MCP server" in message:
            raise NotFound(message) from exc
        if "cannot connect" in message or "is disabled" in message:
            # The server exists but is not usable right now; 400 would tell the
            # panel to fix its request instead of offering a retry.
            raise Conflict(message) from exc
        raise BadRequest(message) from exc
    return handler.send_json(result)


def get_mcp_config(handler, path):
    servers = registry.load()
    return handler.send_json({"servers": sorted(servers.values(), key=lambda s: s.get("id", ""))})


def post_mcp_config(handler, path):
    data = handler.read_json()
    preset = data.get("preset")
    source = data
    if preset:
        found = registry.preset_for(str(preset))
        if found is None:
            raise BadRequest(f"unknown preset: {preset}")
        source = dict(found, **{"id": data.get("id") or found["id"]})
        if data.get("url"):
            source["url"] = data["url"]
        if data.get("command"):
            source["command"] = data["command"]
    try:
        entry = registry.from_spec(source, preset=str(preset) if preset else None)
    except ValueError as exc:
        raise BadRequest(str(exc)) from exc
    return handler.send_json(registry.upsert(entry), 201)


def post_mcp_enable(handler, path):
    data = handler.read_json()
    _only(data, {"id", "enabled"})
    server_id = _require_id(data)
    enabled = data.get("enabled")
    if not isinstance(enabled, bool):
        raise BadRequest("enabled must be boolean")
    entry = registry.enable(server_id, enabled)
    if entry is None:
        raise NotFound(f"unknown MCP server: {server_id}")
    if not enabled:
        _service(handler).disconnect(server_id)
    return handler.send_json(entry)


def delete_mcp_server(handler, path):
    """Remove an entry, its running process, and keep the last version.

    Order matters: the process is stopped first, because deleting the
    configuration while a child still runs is how a machine ends up with an
    orphan nobody can find by name later.
    """
    server_id = _query(handler, "id") or handler.read_json().get("id")
    if not server_id:
        raise BadRequest("id is required")
    server_id = str(server_id)
    # An id that is not stored is a 404 *before* anything happens: deleting a
    # preset that was only connected (context7) used to stop its session and
    # then answer "unknown server", which reads as "nothing was done".
    if server_id not in registry.load():
        raise NotFound(f"unknown MCP server: {server_id}")
    stopped = _service(handler).disconnect(server_id)
    try:
        result = registry.remove_with_backup(server_id)
    except KeyError:
        raise NotFound(f"unknown MCP server: {server_id}") from None
    result["session_closed"] = stopped
    result["next"] = ("the previous entry is kept in the backup file; "
                      "POST /api/mcp/rollback with the id restores it")
    return handler.send_json(result)


def get_mcp_health(handler, path):
    """Every stored server, and whether it could start on this machine.

    A read, and a cheap one: it looks at the config and at PATH, never at the
    network. It is what turns "nothing connects" into "npx is missing".

    Presets that are not installed yet are included, because the panel lists
    presets and a report that covered only the config file would be silent about
    the row a person is looking at.
    """
    servers = registry.health_rows(registry.load(), registry.preset_list())
    broken = [row for row in servers if not row["ok"]]
    return handler.send_json({"servers": servers, "total": len(servers),
                              "broken": len(broken), "ok": not broken})


def post_mcp_update(handler, path):
    """Change a stored entry in place, keeping the previous version.

    The difference from ``POST /api/mcp/config`` is intent: that one is "add
    this", this one is "replace this, and I want to be able to go back".
    """
    data = handler.read_json()
    server_id = data.get("id")
    if not server_id:
        raise BadRequest("id is required")
    spec = {key: value for key, value in data.items() if key != "id"}
    if not spec:
        raise BadRequest("nothing to change")
    try:
        result = registry.update(str(server_id), spec)
    except KeyError:
        raise NotFound(f"unknown MCP server: {server_id}") from None
    except ValueError as exc:
        raise BadRequest(str(exc)) from exc
    # A running session is the old configuration: stop it, or the next call
    # would be answered by the process the update just replaced.
    restarted = _service(handler).disconnect(str(server_id))
    result["session_closed"] = restarted
    if not result["changed"]:
        result["note"] = "the entry was already identical; nothing changed"
    return handler.send_json(result)


def post_mcp_rollback(handler, path):
    """Undo the last update or delete of one server."""
    data = handler.read_json()
    _only(data, {"id"})
    server_id = _require_id(data)
    try:
        result = registry.rollback(server_id)
    except KeyError:
        raise NotFound(f"no previous version of {server_id} is stored") from None
    _service(handler).disconnect(server_id)
    return handler.send_json(result)


# -- skills from GitHub ------------------------------------------------------
def get_skills_sources(handler, path):
    """Search GitHub for skill sources, ranked. The slowest read route there is.

    It reaches the network twice per candidate and is never called by any
    other route: the panel asks when a person presses Search. The scoring is
    in `skillrank`, the network in `skillsource`, and both are shown: a person
    who disagrees with a verdict needs to see the numbers it came from.
    """
    query = _query(handler, "q")
    if not query.strip():
        raise BadRequest("q is required: what kind of skill are you looking for?")
    skill = _query(handler, "skill")
    limit = _query(handler, "limit") or 6
    try:
        limit = max(1, min(int(limit), 12))
    except ValueError:
        raise BadRequest("limit must be a number") from None

    candidates, error = skillsource.discover(query, skill=skill, limit=limit)
    # The files themselves, so "on topic" is decided by what a skill says
    # rather than by which repository happens to be famous. Best-first first,
    # so the reads go to the candidates that could still win.
    ordered = skillrank.rank(candidates)
    texts, read_error = skillsource.read_texts(ordered)
    ranked = skillrank.rank(candidates, texts=texts)
    winners = skillsource.best_by_skill(candidates, texts=texts)
    win_keys = {(c.repository, c.path) for c in winners}
    rows = []
    for candidate in ranked:
        text = texts.get((candidate.repository, candidate.path), "")
        rows.append({"repository": candidate.repository, "path": candidate.path,
                     "name": candidate.name, "origin": candidate.origin,
                     "repo_stars": candidate.repo_stars,
                     "author_stars": candidate.author_stars,
                     "author_repos": candidate.author_repos,
                     "pushed_at": candidate.pushed_at,
                     "refused": candidate.refused,
                     "score": skillrank.score(candidate, text=text),
                     "explanation": skillrank.explain(candidate),
                     "best": (candidate.repository, candidate.path) in win_keys,
                     # A name the bridge ships cannot be installed (it would be
                     # hidden behind the shipped skill); the panel says so
                     # instead of offering a button that is refused.
                     "shipped": candidate.name in skillcatalog.BY_ID,
                     "installed": (candidate.name not in skillcatalog.BY_ID
                                   and (skillcatalog.downloaded_dir() / candidate.name
                                        / "SKILL.md").is_file())})
    return handler.send_json({"candidates": rows, "best": len(winners),
                              "error": "; ".join(part for part in (error, read_error) if part),
                              "query": query, "installed": skillsource.installed()})


def post_skills_download(handler, path):
    """Take one candidate: re-read it, validate it, write it, register it.

    The body names a repository and path, and both are re-fetched here rather
    than accepted as text: a route that wrote a body-supplied file into the
    skills folder would be a way to install arbitrary prose as an instruction.
    The numbers are re-read from GitHub too, so the score in the report is the
    score of what was actually installed.
    """
    data = handler.read_json()
    _only(data, {"repository", "path", "name"})
    repository = str(data.get("repository") or "").strip()
    source_path = str(data.get("path") or "").strip()
    if not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", repository):
        raise BadRequest("repository must look like owner/name")
    candidates = skillsource.sources_for(repository, paths=[source_path]) \
        if source_path.endswith("SKILL.md") else []
    match = next((c for c in candidates if c.path == source_path), None)
    if match is None:
        raise NotFound(f"{repository} has no {source_path}")
    if match.refused:
        raise BadRequest(match.refused)

    text = skillsource.fetch_document(match)
    try:
        report = skillsource.install(match, text)
    except skillsource.SkillSourceError as exc:
        raise BadRequest(str(exc)) from None
    return handler.send_json({"ok": True, **report,
                              "skill": skilldoc.get(report["id"]),
                              "explanation": skillrank.explain(match)})


def delete_skills_downloaded(handler, path):
    """Remove a downloaded skill. A shipped one is not removable this way."""
    name = path.rsplit("/", 1)[-1]
    if not skillsource.remove(name):
        raise NotFound(f"no downloaded skill named {name}")
    return handler.send_json({"ok": True, "id": name})


def get_skills_downloaded(handler, path):
    return handler.send_json({"skills": skillsource.installed()})


def _download_name(path: str) -> str:
    """The skill name out of `/api/skills/downloaded/<name>/<action>`."""
    parts = path.rstrip("/").split("/")
    return parts[-2] if len(parts) >= 2 else ""


def get_skills_check_updates(handler, path):
    """Does GitHub have a different file for this skill? Reads, never writes.

    GET because that is what it is: the panel calls it when a person presses
    "check", and no timer calls it at all. A bridge that polls GitHub while the
    operator sleeps would be a different product.
    """
    name = _download_name(path)
    try:
        report = skillsource.check_updates(name)
    except skillsource.SkillSourceError as exc:
        raise NotFound(str(exc)) from None
    return handler.send_json(report)


def post_skills_update(handler, path):
    """Replace one installed skill with what upstream has now.

    The file is fetched and validated again here rather than trusted from the
    request: a check is not a licence to run an update, and the thing on GitHub
    may have changed between the two. The old file is kept as `SKILL.md.bak`.
    """
    name = _download_name(path)
    # What gets installed comes from GitHub by way of the recorded source, never
    # from this body, so there is nothing here to validate: a request may carry
    # no body at all, and one that does is ignored.
    try:
        report = skillsource.update(name)
    except skillsource.SkillSourceError as exc:
        # A refused update is the operator's fault to fix or GitHub's to serve,
        # never a bug in the bridge: 400 says "read this message".
        raise BadRequest(str(exc)) from None
    return handler.send_json({**report, "skill": skilldoc.get(name)})




# -- the catalogue -----------------------------------------------------------
def get_mcp_catalogue(handler, path):
    """Search the public registry. The one route here that reaches the network.

    It is a GET because it changes nothing, and it is *not* called by any other
    route: the panel asks when a person opens the search box, not before.
    """
    query = _query(handler, "q")
    limit = _query(handler, "limit") or catalog.DEFAULT_LIMIT
    try:
        limit = int(limit)
    except ValueError:
        raise BadRequest("limit must be a number") from None
    # `find`, not the registry's raw search: that one matches a substring of
    # the name only, so "github" returned every `io.github.*` entry in
    # alphabetical order. `find` returns them most relevant first.
    entries, error = catalog.find(query, limit=limit)
    return handler.send_json({
        "servers": [entry.as_dict() for entry in entries],
        "error": error,
        "query": query,
        "registry": catalog.REGISTRY_URL,
    })


def post_mcp_catalogue_add(handler, path):
    """Add one catalogue entry to the operator's own list, and say what it is.

    Adding is not connecting: this writes an entry in `servers.json` and returns
    the preset the bridge would use, so the panel can show the argv or the URL
    to a person before anything runs. A second POST to `/api/mcp/connect` is
    what starts it, and that route has its own confirmation for writes.
    """
    data = handler.read_json()
    _only(data, {"name", "id"})
    name = str(data.get("name") or data.get("id") or "")
    if not name:
        raise BadRequest("name is required")

    # The entry is re-read from the registry rather than trusted from the body:
    # an argv in a request body would be a way to add any command to the config
    # file, which is exactly what the parser exists to prevent.
    entries, error = catalog.search(name, limit=50)
    if error:
        raise BadRequest(error)
    match = next((entry for entry in entries if entry.name == name), None)
    if match is None:
        raise NotFound(f"the registry has no server named {name}")
    if not match.startable:
        raise BadRequest(f"{name} cannot be started here: {match.blocked_by}")

    preset = match.as_preset()
    # Adding twice replaced the stored entry wholesale, and with it the values
    # the operator had typed into `env` or `headers` since — the API key. The
    # entry is changed with /api/mcp/update, which also keeps a backup.
    if preset.id in registry.load():
        raise Conflict(f"{preset.id} is already in your list; "
                       "change it with POST /api/mcp/update")
    spec = {"id": preset.id, "title": preset.title, "transport": preset.transport,
            "kind": preset.kind}
    if preset.transport == "stdio":
        spec["command"] = list(preset.command)
        if preset.extra_env:
            spec["env"] = dict(preset.extra_env)
    else:
        spec["url"] = preset.url
    try:
        entry = registry.upsert(registry.from_spec(spec, preset=preset.id))
    except ValueError as exc:
        raise BadRequest(str(exc)) from None
    return handler.send_json({"ok": True, "server": entry, "preset": preset.id,
                              "blocked_by": match.blocked_by,
                              "next": "POST /api/mcp/connect with this id to start it"})


# -- the server half ---------------------------------------------------------
def get_mcp_server_tools(handler, path):
    """What this bridge would expose if another tool connected to it."""
    return handler.send_json({"tools": mcpserver.TOOL_SPECS,
                              "version": mcpserver.SERVER_VERSION})


def post_mcp_server_call(handler, path):
    """Let the panel exercise its own MCP surface without a second process."""
    data = handler.read_json()
    name = str(data.get("tool") or "")
    arguments = data.get("arguments")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise BadRequest("arguments must be an object")
    handler_box = mcpserver.Toolbox(workspace=getattr(handler.app, "workspace", None),
                                    full_access=getattr(handler.app, "full_access", None),
                                    mcps=getattr(handler.app, "mcp", None))
    answer = mcpserver.McpRequestHandler(handler_box).handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": name, "arguments": arguments}})
    if "error" in answer:
        raise BadRequest(answer["error"]["message"])
    return handler.send_json(answer["result"])


# -- helpers -----------------------------------------------------------------
def _query(handler, key: str) -> str:
    """One query parameter from the request target.

    Routes are dispatched with the query string already stripped (`path` is
    just the path), so the raw target on the handler is the only place it
    survives. Every existing route reads it the same way.
    """
    from urllib.parse import parse_qs, urlparse
    values = parse_qs(urlparse(getattr(handler, "path", "") or "").query).get(key) or [""]
    return values[0]


def _only(data: dict, allowed: set[str]) -> None:
    extra = set(data) - allowed
    if extra:
        raise BadRequest(f"unsupported fields: {', '.join(sorted(extra))}")


def _timeout(data: dict) -> float:
    """The call timeout, 1–600 s, the same rule on every route that takes one.

    `/api/mcp/docs/call` used to pass the field straight to ``float()``: a string
    was a 500 "failed" instead of a 400, and ``-1`` or ``1e9`` went through to the
    session unchecked. ``True`` is an ``int`` to Python and is refused as well.
    """
    timeout = data.get("timeout", 60)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) \
            or not 1 <= timeout <= 600:
        raise BadRequest("timeout must be a number between 1 and 600")
    return float(timeout)


def _require_id(data: dict) -> str:
    server_id = str(data.get("id") or "").strip()
    if not server_id:
        raise BadRequest("id is required")
    return server_id


def register(table: RouteTable, ctx) -> None:
    table.add("skills", get_skills, methods=("GET",), exact=(SKILLS_PATH,))
    table.add("skills_one", get_skill, methods=("GET",), prefixes=(SKILL_PATH,))
    table.add("skills_document", get_skill_document, methods=("GET",), pattern=SKILL_DOC_RE)
    table.add("skills_bundle", get_skills_bundle, methods=("GET",),
              exact=("/api/skills/bundle",))
    table.add("skills_validate", get_skill_validate, methods=("GET",), pattern=SKILL_VALIDATE_RE)
    table.add("skills_sources", get_skills_sources, methods=("GET",),
              exact=("/api/skills/sources",))
    table.add("skills_download", post_skills_download, methods=("POST",),
              exact=("/api/skills/downloaded",))
    table.add("skills_downloaded", get_skills_downloaded, methods=("GET",),
              exact=("/api/skills/downloaded",))
    table.add("skills_check_updates", get_skills_check_updates, methods=("GET",),
              pattern=SKILL_DL_ACTION_RE)
    table.add("skills_update", post_skills_update, methods=("POST",),
              pattern=SKILL_DL_ACTION_RE)
    table.add("skills_downloaded_remove", delete_skills_downloaded, methods=("DELETE", "POST"),
              pattern=SKILL_DL_RE)
    table.add("tools", get_tools, methods=("GET",), exact=(TOOLS_PATH,))
    table.add("tool_install", post_tool_install, methods=("POST",),
              exact=("/api/tools/install",))
    table.add("tool_plan", get_tool_plan, methods=("GET",), exact=("/api/tools/plan",))
    table.add("mcp_status", get_mcp, methods=("GET",), exact=(MCP_PATH,))
    table.add("mcp_presets", get_presets, methods=("GET",), exact=(PRESETS_PATH,))
    table.add("mcp_catalogue", get_mcp_catalogue, methods=("GET",), exact=(CATALOGUE_PATH,))
    table.add("mcp_catalogue_add", post_mcp_catalogue_add, methods=("POST",),
              exact=(CATALOGUE_ADD_PATH,))
    table.add("mcp_docs", get_mcp_docs, methods=("GET",), exact=("/api/mcp/docs",))
    table.add("mcp_docs_call", post_mcp_docs_call, methods=("POST",),
              exact=("/api/mcp/docs/call",))
    table.add("mcp_connect", post_mcp_connect, methods=("POST",), exact=("/api/mcp/connect",))
    table.add("mcp_disconnect", post_mcp_disconnect, methods=("POST",),
              exact=("/api/mcp/disconnect",))
    table.add("mcp_tools", get_mcp_tools, methods=("GET",), exact=("/api/mcp/tools",))
    table.add("mcp_call", post_mcp_call, methods=("POST",), exact=("/api/mcp/call",))
    table.add("mcp_config_get", get_mcp_config, methods=("GET",), exact=("/api/mcp/config",))
    table.add("mcp_config_set", post_mcp_config, methods=("POST",), exact=("/api/mcp/config",))
    table.add("mcp_enable", post_mcp_enable, methods=("POST",), exact=("/api/mcp/enable",))
    table.add("mcp_health", get_mcp_health, methods=("GET",), exact=("/api/mcp/health",))
    table.add("mcp_update", post_mcp_update, methods=("POST",), exact=("/api/mcp/update",))
    table.add("mcp_rollback", post_mcp_rollback, methods=("POST",),
              exact=("/api/mcp/rollback",))
    table.add("mcp_delete", delete_mcp_server, methods=("DELETE", "POST"),
              exact=("/api/mcp/delete",))
    table.add("mcp_server_tools", get_mcp_server_tools, methods=("GET",),
              exact=("/api/mcp/server/tools",))
    table.add("mcp_server_call", post_mcp_server_call, methods=("POST",),
              exact=("/api/mcp/server/call",))
