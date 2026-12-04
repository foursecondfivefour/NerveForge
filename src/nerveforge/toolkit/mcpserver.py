"""NerveForge as an MCP server: the half that lets other tools drive it.

An agent is not the only thing that benefits from this bridge. When someone is
sitting in IDA, the interesting question is "what does this binary do on this
machine", and the answer lives behind NerveForge's workspace and command
endpoints. This module exposes those as MCP tools, over stdio or a single HTTP
endpoint, so an IDE-side agent can ask.

What is exposed is a deliberate subset:

* read-only workspace operations (list, read, search) are plain tools;
* state-changing operations (write, run) are named so that a client's own
  approval UI can gate them, and they carry the same limits as the HTTP API —
  the timeout and the size cap do not disappear because the caller is local.

There is no tool that arms full access. That is a human decision made in the
panel, and an agent that could make it would defeat the point of the panel.
"""
from __future__ import annotations

import json
import time
from urllib.parse import urlsplit

from .._version import __version__
from . import mcp, mcpservice, skilldoc, tools

SERVER_NAME = "nerveforge"
SERVER_VERSION = __version__

#: Tools as the protocol wants them: name, description, JSON-Schema arguments.
TOOL_SPECS: tuple[dict, ...] = (
    {
        "name": "list_skills",
        "description": "Skills this machine can actually run, with the tools each one needs.",
        "inputSchema": {"type": "object", "properties": {
            "state": {"type": "string", "enum": ["ready", "partial", "blocked"],
                      "description": "Only skills in this state"},
            "query": {"type": "string", "description": "Free-text filter"},
        }},
        "mutating": False,
    },
    {
        "name": "read_skill",
        "description": "The full procedure for one skill, plus what is missing to finish it.",
        "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}},
                        "required": ["id"]},
        "mutating": False,
    },
    {
        "name": "list_tools",
        "description": "External programs (ghidra, yara, volatility...) and whether each is installed.",
        "inputSchema": {"type": "object", "properties": {
            "category": {"type": "string", "enum": ["re", "debug", "mobile", "forensics", "net"]},
        }},
        "mutating": False,
    },
    {
        "name": "docs",
        "description": "Current documentation for a library or framework, from the hosted "
                       "Context7 index. Use it before writing code that depends on an API you "
                       "only know from training data.",
        "inputSchema": {"type": "object", "properties": {
            "library": {"type": "string", "description": "Library name, e.g. 'fastapi'"},
            "query": {"type": "string", "description": "What to look up"},
            "tool": {"type": "string", "description": "Call this Context7 tool instead of the "
                                                      "one chosen for you"},
        }, "required": ["library"]},
        "mutating": False,
    },
    {
        "name": "workspace_list",
        "description": "List a directory inside the NerveForge workspace.",
        "inputSchema": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Relative to the workspace root"}},
            "required": ["path"]},
        "mutating": False,
    },
    {
        "name": "workspace_read",
        "description": "Read a text file inside the workspace (size-capped).",
        "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}},
                        "required": ["path"]},
        "mutating": False,
    },
    {
        "name": "workspace_write",
        "description": "Write a text file inside the workspace. Changes state: approve it.",
        "inputSchema": {"type": "object", "properties": {
            "path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"]},
        "mutating": True,
    },
    {
        "name": "run_command",
        "description": ("Run a shell command through the full-access runner and return its "
                        "output. Changes state: approve it. Requires full access to be armed."),
        "inputSchema": {"type": "object", "properties": {
            "command": {"type": "string"},
            "shell": {"type": "string"},
            "cwd": {"type": "string"},
            "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 120}},
            "required": ["command"]},
        "mutating": True,
    },
    {
        "name": "mcp_servers",
        "description": "MCP servers this bridge knows about and which ones are connected.",
        "inputSchema": {"type": "object", "properties": {}},
        "mutating": False,
    },
)

TOOLS_BY_NAME = {spec["name"]: spec for spec in TOOL_SPECS}

#: run_command's timeout, as its schema states it.
DEFAULT_RUN_TIMEOUT = 60
MAX_RUN_TIMEOUT = 120
RUN_WAIT_MARGIN = 15
RUN_POLL_SECONDS = 0.1


class UnsupportedVersion(ValueError):
    """Raised for a revision we do not speak, carrying the ones we do.

    It travels as a `-32022` error with the `supported` list in `data`, which
    is the whole mechanism a client needs to retry with a version that works.
    """

    code = mcp.CODE_UNSUPPORTED_VERSION

    def __init__(self, requested: str, supported: list[str]):
        super().__init__(f"Unsupported protocol version: {requested}")
        self.requested = requested
        self.supported = supported


class Toolbox:
    """The receiver-side capabilities a server needs, behind one object.

    Handed in rather than imported so that the module works both inside the
    receiver (where a workspace service exists) and in a bare process (where it
    does not, and the read tools simply report that).
    """

    def __init__(self, workspace=None, full_access=None,
                 mcps: mcpservice.McpService | None = None, allow_writes: bool = True):
        self.workspace = workspace
        self.full_access = full_access
        self.mcps = mcps
        #: A server started by an IDE agent defaults to read-only; the receiver
        #: (which has its own panels and approvals) passes True.
        self.allow_writes = allow_writes

    # -- skills and tools -------------------------------------------------
    def list_skills(self, state: str | None = None, query: str | None = None) -> list[dict]:
        rows = skilldoc.search(query) if query else skilldoc.listing()
        if state:
            rows = [row for row in rows if row["state"] == state]
        return [{"id": row["id"], "title": row["title"], "state": row["state"],
                 "summary": row["summary"], "missing": row["missing"]} for row in rows]

    def read_skill(self, skill_id: str | None = None, **extra) -> dict:
        # The schema calls the argument `id`; Python's builtin `id` is not a
        # good parameter name, so it arrives here as-is and is unwrapped.
        skill_id = skill_id or extra.pop("id", None)
        if extra:
            raise ValueError(f"unexpected arguments: {sorted(extra)}")
        if not skill_id:
            raise ValueError("id is required")
        found = skilldoc.get(str(skill_id))
        if found is None:
            raise KeyError(f"unknown skill: {skill_id}")
        return found

    def list_tools(self, category: str | None = None) -> list[dict]:
        rows = tools.status()
        if category:
            rows = [row for row in rows if row["category"] == category]
        return [{"id": row["id"], "available": row["available"], "via": row["via"],
                 "downloadable": row["downloadable"], "category": row["category"]} for row in rows]

    # -- workspace --------------------------------------------------------
    def _require_workspace(self):
        if self.workspace is None:
            raise RuntimeError("the workspace service is not available in this process")
        return self.workspace

    # The receiver's WorkspaceService has one entry point, `handle(path, data)`,
    # which is also where the YOLO gate, the rate limit and the audit line live.
    # These tools used to call `list_dir`/`read_file`/`write_file`, methods it
    # never had (only the test fake did), so every workspace tool answered
    # "'WorkspaceService' object has no attribute ..." in the receiver.
    def workspace_list(self, path: str = ".") -> dict:
        service = self._require_workspace()
        return service.handle("/api/workspace/list", {"path": path})

    def workspace_read(self, path: str) -> dict:
        service = self._require_workspace()
        return service.handle("/api/workspace/read", {"path": path})

    def workspace_write(self, path: str, content: str) -> dict:
        self._require_writes()
        service = self._require_workspace()
        return service.handle("/api/workspace/write", {"path": path, "content": content})

    def _require_writes(self) -> None:
        if not self.allow_writes:
            raise PermissionError(
                "this MCP server was started read-only; restart it with --allow-write")

    # -- commands ---------------------------------------------------------
    def run_command(self, command: str, shell: str | None = None, cwd: str | None = None,
                    timeout_seconds: int | None = None) -> dict:
        self._require_writes()
        if self.full_access is None:
            raise RuntimeError("the full-access runner is not available in this process")
        # FullAccessService queues a job and returns its id (`queue`); there is
        # no `run`, which is what this called, so the tool always failed. The
        # tool promises the output, so it waits for the job, bounded by the
        # job's own timeout plus a margin for the queue.
        timeout = DEFAULT_RUN_TIMEOUT if timeout_seconds in (None, "") else timeout_seconds
        if isinstance(timeout, bool) or not isinstance(timeout, int) or \
                not 1 <= timeout <= MAX_RUN_TIMEOUT:
            raise ValueError(f"timeout_seconds must be an integer from 1 to {MAX_RUN_TIMEOUT}")
        payload: dict = {"command": command, "timeout_seconds": timeout}
        if shell:
            payload["shell"] = shell
        if cwd:
            payload["cwd"] = cwd
        queued = self.full_access.queue(payload)
        job_id = queued.get("id")
        deadline = time.monotonic() + timeout + RUN_WAIT_MARGIN
        while job_id and time.monotonic() < deadline:
            job = self.full_access.get_job(job_id)
            if job.get("finished_at") is not None:
                return job
            time.sleep(RUN_POLL_SECONDS)
        return dict(queued, status="running",
                    note="still running; poll GET /api/uzhas/jobs/<id> for the result")

    def docs(self, library: str = "", query: str = "", tool: str = "") -> dict:
        """Ask the always-on documentation server; never guess its names.

        Neither the tool name nor its arguments are hard-coded, because both
        have moved between Context7 releases: the reader is preferred over the
        resolver, and the arguments are named the way the chosen tool's own
        `inputSchema` names them. Hard-coding `get-library-docs` with
        `context7CompatibleLibraryID` would work until the day it did not, and
        fail in the one path that is meant never to fail.
        """
        if not str(library).strip():
            raise ValueError("library is required")
        if self.mcps is None:
            raise RuntimeError("the MCP service is not available in this process")
        rows = self.mcps.docs()
        name = tool or _pick_docs_tool(rows)
        if not name:
            raise RuntimeError("the documentation server advertises no tools")
        spec = next((row for row in rows if isinstance(row, dict) and row.get("name") == name), {})
        return self.mcps.call("context7", name, _docs_arguments(spec, library, query))

    def mcp_servers(self) -> dict:
        if self.mcps is None:
            return {"connected": [], "configured": [], "presets": []}
        state = self.mcps.status()
        return {"connected": state["connected"],
                "configured": [{"id": item.get("id"), "title": item.get("title"),
                                "transport": item.get("transport")}
                               for item in state["configured"]],
                "presets": [{"id": item["id"], "ready": item["ready"]}
                            for item in state["presets"]]}


def _pick_docs_tool(rows: list[dict]) -> str:
    """The tool that actually returns documentation, then anything else.

    Context7 ships a resolver and a reader, and their names have moved between
    releases: resolving gives you an id, reading gives you the page. The reader
    is what a caller asking for documentation wants, so it wins; a resolver is
    only used when the server has nothing better, because its answer is still
    more useful than an error.
    """
    names = [str(row.get("name")) for row in rows if isinstance(row, dict) and row.get("name")]
    readers = [n for n in names
               if ("doc" in n.lower() or "query" in n.lower())
               and "resolve" not in n.lower() and "library-id" not in n.lower()]
    if readers:
        return readers[0]
    resolvers = [n for n in names if "resolve" in n.lower() or "library-id" in n.lower()]
    if resolvers:
        return resolvers[0]
    return names[0] if names else ""


def _docs_arguments(spec: dict, library: str, query: str) -> dict:
    """Name the arguments the way this tool's schema names them.

    Context7 has used `context7CompatibleLibraryID`/`topic` and `libraryId`/
    `query` for what is the same request. The schema is the authority, so the
    properties are matched by role instead of being assumed; when a tool
    declares nothing usable, the shape most of them accept is the fallback.
    """
    schema = spec.get("inputSchema") if isinstance(spec, dict) else None
    properties = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(properties, dict) or not properties:
        return {"libraryName": library, "query": query or library}

    arguments: dict = {}
    for key in properties:
        lowered = str(key).lower()
        if key in arguments:
            continue
        if "query" in lowered or "topic" in lowered or "question" in lowered or "prompt" in lowered:
            arguments[key] = query or library
        elif "library" in lowered or lowered in ("id", "name"):
            arguments[key] = library
    # A schema with no recognisable role still gets the common shape: the
    # server's own error message is a better explanation than a made-up one.
    return arguments or {"libraryName": library, "query": query or library}


def _text(body: str, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": body}], "isError": is_error}


class McpRequestHandler:
    """JSON-RPC dispatch for the server half.

    Kept synchronous and single-message on purpose: every MCP client in the wild
    is fine with that, and a request loop with no concurrency has no ordering
    bugs to find at 3 a.m.
    """

    def __init__(self, toolbox: Toolbox, *, server_name: str = SERVER_NAME):
        self.toolbox = toolbox
        self.server_name = server_name
        #: Which revision the current request is speaking. Reset on every
        #: modern request from its `_meta`; set by `initialize` for the legacy
        #: opening. It exists because `resultType` is required in one era and
        #: unknown in the other.
        self.protocol = mcp.PROTOCOL_VERSION

    def is_modern(self, params: dict) -> bool:
        """True when the request carries the per-request metadata.

        That is the only definition: 2026-07-28 removed the handshake, so a
        request with no `_meta` can still be a legacy client on the same
        process, and treating it as modern would answer with fields it has
        never heard of.
        """
        meta = params.get("_meta") if isinstance(params, dict) else None
        return isinstance(meta, dict) and mcp.META_VERSION in meta

    def _versions_for(self, params: dict) -> list[str]:
        return list(mcp.SUPPORTED_PROTOCOL_VERSIONS)

    def _result(self, payload: dict, *, modern: bool) -> dict:
        if modern:
            payload = dict(payload, resultType="complete")
            payload.setdefault("_meta", {mcp.META_SERVER_INFO: self.server_info()})
        return payload

    def server_info(self) -> dict:
        return {"name": self.server_name, "version": SERVER_VERSION}

    # -- protocol ---------------------------------------------------------
    def handle(self, message: dict) -> dict | None:
        """Answer one message; returns ``None`` for notifications."""
        if not isinstance(message, dict):
            return self._error(None, -32600, "invalid request")
        method = message.get("method")
        message_id = message.get("id")
        if method is None:
            return self._error(message_id, -32600, "missing method")
        if "id" not in message:
            return None                       # a notification: nothing to answer
        handler = {
            "initialize": self._initialize,
            "server/discover": self._discover,
            "tools/list": self._tools_list,
            "tools/call": self._tools_call,
            "ping": lambda params: {},
            "resources/list": lambda params: {"resources": []},
            "prompts/list": lambda params: {"prompts": []},
        }.get(method)
        if handler is None:
            return self._error(message_id, -32601, f"method not found: {method}")
        try:
            return {"jsonrpc": "2.0", "id": message_id,
                    "result": handler(message.get("params") or {})}
        except UnsupportedVersion as exc:
            return {"jsonrpc": "2.0", "id": message_id,
                    "error": {"code": exc.code, "message": str(exc),
                              "data": {"supported": exc.supported,
                                       "requested": exc.requested}}}
        except Exception as exc:              # a tool error must not kill the loop
            code = -32602 if isinstance(exc, (KeyError, ValueError)) else -32603
            return self._error(message_id, code, str(exc))

    def _discover(self, params: dict) -> dict:
        """`server/discover`: the modern replacement for the opening exchange.

        The version in `_meta` is honoured when we know it and rejected with
        `UnsupportedProtocolVersionError` when we do not, which is what lets a
        client fall back instead of guessing.
        """
        meta = params.get("_meta") if isinstance(params, dict) else None
        meta = meta if isinstance(meta, dict) else {}
        requested = str(meta.get(mcp.META_VERSION) or mcp.PROTOCOL_VERSION)
        if requested not in mcp.SUPPORTED_PROTOCOL_VERSIONS:
            raise UnsupportedVersion(requested, list(mcp.SUPPORTED_PROTOCOL_VERSIONS))
        self.protocol = requested
        return self._result({
            "supportedVersions": list(mcp.SUPPORTED_PROTOCOL_VERSIONS),
            "capabilities": self._capabilities(modern=True),
            "instructions": self._instructions(),
            # A cheap cache hint with an honest scope: the tool list changes
            # only when this binary changes.
            "ttlMs": 60000,
            "cacheScope": "public",
        }, modern=True)

    def _capabilities(self, *, modern: bool) -> dict:
        capabilities: dict = {"tools": {"listChanged": False}}
        if modern:
            capabilities["extensions"] = {}
        return capabilities

    def _instructions(self) -> str:
        return ("NerveForge exposes this machine's skills, tool registry, workspace "
                "and command runner. Prefer list_skills before any reversing work: "
                "it reports which tools are actually installed here.")

    @staticmethod
    def _error(message_id, code: int, text: str) -> dict:
        return {"jsonrpc": "2.0", "id": message_id,
                "error": {"code": code, "message": text}}

    def _initialize(self, params: dict) -> dict:
        """The legacy handshake, still answered because most servers are it.

        A modern-only server would list its versions here to help a legacy
        client; this one is dual-era, so it simply answers in the older
        revision and keeps `server/discover` for clients that ask.
        """
        requested = params.get("protocolVersion")
        legacy = [v for v in mcp.SUPPORTED_PROTOCOL_VERSIONS if v < mcp.PROTOCOL_VERSION]
        answer = requested if requested in legacy else mcp.LEGACY_PROTOCOL_VERSION
        self.protocol = answer
        return {
            "protocolVersion": answer,
            "capabilities": self._capabilities(modern=False),
            "serverInfo": self.server_info(),
            "instructions": self._instructions(),
        }

    def _tools_list(self, params: dict) -> dict:
        return {"tools": [{"name": spec["name"], "description": spec["description"],
                           "inputSchema": spec["inputSchema"],
                           "annotations": {"readOnlyHint": not spec["mutating"]}}
                          for spec in TOOL_SPECS]}

    def _tools_call(self, params: dict) -> dict:
        name = params.get("name")
        # `or {}` here would quietly accept `[]`, `0` and `""` as "no
        # arguments"; absent and empty must mean the same thing, anything else
        # must be refused.
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        spec = TOOLS_BY_NAME.get(str(name))
        if spec is None:
            raise KeyError(f"unknown tool: {name}")
        if not isinstance(arguments, dict):
            raise ValueError("arguments must be an object")
        method = getattr(self.toolbox, str(name))
        result = method(**arguments)
        body = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False,
                                                                indent=2)
        return _text(body)


def serve_stdio(toolbox: Toolbox, *, stdin=None, stdout=None) -> int:
    """Line-delimited JSON-RPC on stdio until the client goes away."""
    import sys

    if stdin is None:
        # Bytes: a line that is not UTF-8 is a parse error for that line. A
        # text stdin raised UnicodeDecodeError out of the loop and ended the
        # server for every request after it.
        stdin = getattr(sys.stdin, "buffer", sys.stdin)
    if stdout is None:
        stdout = sys.stdout
        try:
            # ensure_ascii=False below: a cp1252 console stdout cannot encode
            # a Cyrillic file name and would raise on the first such answer.
            stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError, OSError):
            pass
    handler = McpRequestHandler(toolbox)
    for raw in stdin:
        try:
            text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            message = json.loads(text.strip()) if text.strip() else None
        except ValueError:
            stdout.write(json.dumps(handler._error(None, -32700, "parse error")) + "\n")
            stdout.flush()
            continue
        if message is None:
            continue
        answer = handler.handle(message)
        if answer is not None:
            stdout.write(json.dumps(answer, ensure_ascii=False) + "\n")
            stdout.flush()
    return 0


def serve_http(toolbox: Toolbox, host: str = "127.0.0.1", port: int = 8765, *,
               ready=None) -> int:
    """Streamable HTTP on a socket, one request per connection, no session state.

    This is the self-serve entry point: an IDE that only speaks HTTP, or a
    machine that has no stdio pipe to hand a process, can point at
    `http://<host>:<port>/mcp` and get the same tools. It is deliberately
    stateless — every request carries its own `_meta` — because that is what the
    2026-07-28 revision asks for and because it removes a whole class of
    "which client is this" bugs.

    `host` defaults to loopback. Binding wider is a decision the operator makes
    with `--http 0.0.0.0:8765`, and the `Host` check below still refuses a
    request that arrives under a name it was not told to answer.
    """
    import http.server
    import socketserver
    import threading

    allowed = {host, "127.0.0.1", "localhost", "::1"}

    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "NerveForge-MCP"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):        # quiet by default
            pass

        def _reply(self, status: int, payload: dict | None = None) -> None:
            body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            # The version this server prefers, so a client can see it without
            # parsing a body it may not be able to read.
            self.send_header("MCP-Protocol-Version", mcp.PROTOCOL_VERSION)
            self.end_headers()
            if body != b"{}" or status != 202:
                self.wfile.write(body)

        def do_GET(self):                         # noqa: N802 — http.server naming
            # Streamable HTTP is POST-only here: no SSE stream to resume, and
            # saying so is friendlier than a timeout.
            if self.path.rstrip("/") not in ("", "/mcp"):
                self._reply(404, {"error": {"code": mcp.CODE_METHOD_NOT_FOUND,
                                            "message": "unknown path"}})
                return
            self._reply(405, {"error": {"code": -32600,
                                        "message": "POST JSON-RPC to this endpoint"}})

        def do_POST(self):                        # noqa: N802
            if self.path.rstrip("/") not in ("", "/mcp"):
                self._reply(404, {"error": {"code": mcp.CODE_METHOD_NOT_FOUND,
                                            "message": "unknown path"}})
                return
            refusal = request_refusal(self.headers, allowed)
            if refusal:
                self._reply(403 if refusal != "content type" else 415,
                            {"error": {"code": -32600, "message": f"{refusal} not allowed"}})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length <= 0 or length > 4 * 1024 * 1024:
                self._reply(411 if length <= 0 else 413, {})
                return
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self._reply(400, {"jsonrpc": "2.0", "id": None,
                                  "error": {"code": -32700, "message": "parse error"}})
                return
            headers = {key.lower(): value for key, value in self.headers.items()}
            status, answer = handle_http(toolbox, body, method="POST", headers=headers)
            self._reply(status, answer)

    from ..core.netserver import ExclusiveBindMixin

    class Server(ExclusiveBindMixin, socketserver.ThreadingMixIn, http.server.HTTPServer):
        # Reuse on POSIX only; on Windows SO_REUSEADDR lets a second process
        # share the port (core.netserver).
        daemon_threads = True

    server = Server((host, port), Handler)
    if ready is not None:
        # The bound address, not the requested one: `--http 127.0.0.1:0` asks
        # the OS for a free port, and announcing port 0 told nobody where it was.
        ready(*server.server_address[:2])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        while thread.is_alive():
            thread.join(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    return 0


def _hostname(value: str) -> str:
    """The host part of a ``Host`` header, IPv6 brackets and port removed."""
    value = (value or "").strip()
    if value.startswith("["):
        return value[1:value.find("]")] if "]" in value else ""
    return value.split(":")[0]


def request_refusal(headers, allowed: set[str]) -> str | None:
    """Why a POST must be refused before it is parsed, or ``None``.

    * ``Host`` — a DNS-rebinding page arrives with its own name in Host.
    * ``Origin`` — the spec says a server MUST check it, and the Host check
      alone did not stop a page on any site from posting to
      ``http://127.0.0.1:8765/mcp``: the browser sends Host ``127.0.0.1``
      and, for a ``text/plain`` body, no preflight. The body was parsed as JSON
      whatever its type, so that page could call ``workspace_write`` or
      ``run_command`` on a server started with ``--allow-write``.
    * ``Content-Type`` — anything but JSON is refused, so a browser has to send
      a preflight, which this server never answers.
    """
    if _hostname(headers.get("Host") or "") not in allowed:
        return "Host"
    origin = headers.get("Origin")
    if origin is not None:
        try:
            parts = urlsplit(origin)
            scheme, origin_host = parts.scheme, parts.hostname or ""
        except ValueError:
            scheme = origin_host = ""
        if scheme not in ("http", "https") or origin_host not in allowed:
            return "Origin"
    content_type = (headers.get("Content-Type") or "").split(";")[0].strip().lower()
    if content_type != "application/json":
        return "content type"
    return None


def handle_http(toolbox: Toolbox, body: dict, *, method: str = "POST",
                headers: dict | None = None) -> tuple[int, dict]:
    """One Streamable HTTP request, answered the way the revision says to.

    The status code is part of the protocol here, not a detail of the listener:
    a modern server must answer `400` with `UnsupportedProtocolVersionError`
    when the version is not one it speaks, and `404` with `-32601` for a method
    it does not have. A legacy client gets `200` with whatever JSON-RPC says,
    because that is all it ever looked at.
    """
    headers = {str(key).lower(): value for key, value in (headers or {}).items()}
    body = body if isinstance(body, dict) else {}
    params = body.get("params") if isinstance(body.get("params"), dict) else {}
    meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
    header_version = headers.get("mcp-protocol-version")

    # A header that disagrees with the body is a client bug the spec makes us
    # report, and reporting it early keeps it from looking like a tool failure.
    # A version error wins over a header mismatch: if the header names a
    # revision we do not speak, that is the more useful answer, and the client
    # can retry with one it does. The mismatch check is for the case where both
    # sides are speaking and disagree about which version that is.
    if header_version and header_version not in mcp.SUPPORTED_PROTOCOL_VERSIONS:
        return 400, {"jsonrpc": "2.0", "id": body.get("id"),
                     "error": {"code": mcp.CODE_UNSUPPORTED_VERSION,
                               "message": f"Unsupported protocol version: {header_version}",
                               "data": {"supported": list(mcp.SUPPORTED_PROTOCOL_VERSIONS),
                                        "requested": header_version}}}
    if header_version and mcp.META_VERSION in meta and header_version != meta[mcp.META_VERSION]:
        return 400, {"jsonrpc": "2.0", "id": body.get("id"),
                     "error": {"code": -32600, "message": "HeaderMismatch"}}
    if header_version == mcp.PROTOCOL_VERSION and mcp.META_VERSION not in meta:
        # Only the modern revision carries the version in `_meta`. A
        # 2025-06-18 or 2025-11-25 client MUST send this header and has no
        # `_meta` to match it with; refusing that refused every standard
        # client of those revisions (and this project's own legacy client).
        return 400, {"jsonrpc": "2.0", "id": body.get("id"),
                     "error": {"code": -32600, "message": "HeaderMismatch"}}

    handler = McpRequestHandler(toolbox)
    answer = handler.handle(body)
    if answer is None:
        return 202, {}
    error = answer.get("error") if isinstance(answer, dict) else None
    if isinstance(error, dict):
        if error.get("code") == mcp.CODE_UNSUPPORTED_VERSION:
            return 400, answer
        if error.get("code") == -32601 and mcp.META_VERSION in meta:
            return 404, answer
    return 200, answer
