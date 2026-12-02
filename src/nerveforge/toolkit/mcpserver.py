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

    def workspace_list(self, path: str = ".") -> dict:
        service = self._require_workspace()
        return service.list_dir({"path": path})

    def workspace_read(self, path: str) -> dict:
        service = self._require_workspace()
        return service.read_file({"path": path})

    def workspace_write(self, path: str, content: str) -> dict:
        self._require_writes()
        service = self._require_workspace()
        return service.write_file({"path": path, "content": content})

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
        payload: dict = {"command": command}
        if shell:
            payload["shell"] = shell
        if cwd:
            payload["cwd"] = cwd
        if timeout_seconds:
            payload["timeout_seconds"] = int(timeout_seconds)
        return self.full_access.run(payload)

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
        except Exception as exc:              # a tool error must not kill the loop
            code = -32602 if isinstance(exc, (KeyError, ValueError)) else -32603
            return self._error(message_id, code, str(exc))

    @staticmethod
    def _error(message_id, code: int, text: str) -> dict:
        return {"jsonrpc": "2.0", "id": message_id,
                "error": {"code": code, "message": text}}

    def _initialize(self, params: dict) -> dict:
        requested = params.get("protocolVersion")
        # Answer with the version we implement; a client that knows better will
        # renegotiate. Pretending to speak a newer revision is how subtle bugs
        # start.
        return {
            "protocolVersion": requested if requested == mcp.PROTOCOL_VERSION else mcp.PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": self.server_name, "version": SERVER_VERSION},
            "instructions": ("NerveForge exposes this machine's skills, tool registry, workspace "
                             "and command runner. Prefer list_skills before any reversing work: "
                             "it reports which tools are actually installed here."),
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

    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    handler = McpRequestHandler(toolbox)
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            stdout.write(json.dumps(handler._error(None, -32700, "parse error")) + "\n")
            stdout.flush()
            continue
        answer = handler.handle(message)
        if answer is not None:
            stdout.write(json.dumps(answer, ensure_ascii=False) + "\n")
            stdout.flush()
    return 0


def handle_http(toolbox: Toolbox, body: dict) -> tuple[int, dict]:
    """An HTTP-shaped entry point, for a caller that already has a listener."""
    handler = McpRequestHandler(toolbox)
    answer = handler.handle(body)
    if answer is None:
        return 202, {}
    return 200, answer
