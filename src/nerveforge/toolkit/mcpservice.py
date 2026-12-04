"""Live MCP connections: start on request, cache, audit, stop cleanly.

This is the layer the panel and the agent talk to. It owns three things the
raw client does not:

* **One connection per server.** A second `tools/call` reuses the process; a
  disassembler takes twenty seconds to start and nobody wants that twice.
* **A per-server tool cache with a TTL.** `tools/list` is cheap but not free,
  and a server that changed its tools while we were looking should not serve a
  stale menu for the rest of the session.
* **The audit trail.** Every call is written down before it runs, so a crash
  mid-call still leaves evidence of what was attempted. Gated tools that
  change state are refused here, not in the HTTP layer, because the CLI uses
  the same service.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from dataclasses import dataclass, field

from ..core.audit import AuditLog
from . import mcp, registry

TOOL_CACHE_SECONDS = 120
MAX_TOOL_RESULT_CHARS = 64 * 1024
#: How long a failed always-on connection is left alone. `GET /api/mcp` opens
#: the documentation server, and the panel reads that route on every visit and
#: every refresh: offline, each read paid a full connect timeout again.
ALWAYS_ON_RETRY_SECONDS = 60.0


class McpServiceError(RuntimeError):
    """The request was valid but the server could not do it."""


@dataclass
class Session:
    """One connected server, plus the bookkeeping the panel needs."""

    server_id: str
    entry: dict
    client: mcp.Client
    started_at: float = field(default_factory=time.time)
    tools: list[dict] = field(default_factory=list)
    tools_at: float = 0.0
    calls: int = 0
    last_error: str | None = None
    lock: threading.RLock = field(default_factory=threading.RLock)

    def tool_names(self) -> set[str]:
        return {str(tool.get("name")) for tool in self.tools if isinstance(tool, dict)}

    def info(self) -> dict:
        return {
            "id": self.server_id,
            "title": self.entry.get("title", self.server_id),
            "transport": self.entry.get("transport"),
            "kind": self.entry.get("kind"),
            "connected": self.client.transport.alive,
            "alive": self.client.transport.alive,
            "server_info": self.client.server_info,
            "tool_count": len(self.tools),
            "calls": self.calls,
            "uptime_seconds": round(time.time() - self.started_at, 1),
            "last_error": self.last_error,
            # Which revision this session ended up speaking, and in which era:
            # the panel shows it, because "connected" said nothing about
            # whether the server understood us.
            "protocol": self.client.protocol,
            "era": self.client.era,
            "capabilities": sorted((self.client.capabilities or {}).keys()),
        }


class McpService:
    def __init__(self, data_dir, audit: AuditLog | None = None):
        self.data_dir = data_dir
        self.sessions: dict[str, Session] = {}
        self._lock = threading.RLock()
        #: One gate per server id. `_lock` used to be held for the whole of a
        #: launch — an `npx` that downloads a package takes a minute — and
        #: `status()` needs it, so the MCP screen and every other connect hung
        #: behind one slow server.
        self._gates: dict[str, threading.Lock] = {}
        #: Always-on ids whose last connect failed: `(monotonic time, error)`.
        self._always_on_failures: dict[str, tuple[float, str]] = {}
        self.audit = audit or AuditLog(data_dir / "mcp-audit.jsonl")

    # -- lifecycle --------------------------------------------------------
    def _launch(self, entry: dict) -> mcp.Client:
        # `env` and `cwd` are validated and stored by registry.from_spec, and
        # the panel's form has fields for them, but they were never handed to
        # the process: a server that needs an API key in its environment
        # started without it. `env` is added to the bridge's own environment;
        # replacing it would drop PATH and the server would not start at all.
        extra_env = entry.get("env") if isinstance(entry.get("env"), dict) else None
        # An empty value is a placeholder — the catalogue writes every variable
        # a package declares with "" so the operator can see what to fill in —
        # and it used to *override* the bridge's environment: a token exported
        # in the shell reached the server as an empty string.
        extra_env = {key: value for key, value in (extra_env or {}).items() if value != ""}
        env = {**os.environ, **extra_env} if extra_env else None
        cwd = entry.get("cwd") or None
        client = mcp.make_client(entry, env=env, cwd=cwd)
        try:
            # `open` probes for the protocol era and falls back on its own; a
            # failure here is a server that is not there, not a version we
            # failed to guess.
            client.open()
        except mcp.McpError:
            client.close()
            raise
        return client

    def connect(self, server_id: str, *, force: bool = False) -> Session:
        """Open a connection, or return the live one.

        `force` restarts a session that has stopped answering: bridges inside
        IDA and Ghidra routinely die with the GUI and come back on their own.
        """
        with self._lock:
            gate = self._gates.setdefault(server_id, threading.Lock())
        # The gate serialises connects of *this* server (two clicks must not
        # start two children); the shared lock is only held for the dict.
        with gate:
            with self._lock:
                existing = self.sessions.get(server_id)
                if existing is not None and not force and existing.client.transport.alive:
                    return existing
                if existing is not None:
                    self.sessions.pop(server_id, None)
            if existing is not None:
                self._shutdown(existing)
                if not force:
                    # Worth a line: a hosted session that dropped is the one
                    # case where the caller did nothing wrong, and the audit
                    # is the only place it will show up.
                    self.audit.write("mcp.reconnect", server=server_id,
                                     reason="the previous session stopped answering")
            entry = self._resolve(server_id)
            if entry is None:
                raise McpServiceError(f"unknown MCP server: {server_id}")
            if not entry.get("enabled", True):
                raise McpServiceError(f"{server_id} is disabled")
            try:
                client = self._launch(entry)
            except mcp.McpError as exc:
                self.audit.write("mcp.connect_failed", server=server_id, error=str(exc))
                raise McpServiceError(f"cannot connect to {server_id}: {exc}") from exc
            session = Session(server_id=server_id, entry=entry, client=client)
            try:
                session.tools = client.list_tools()
                session.tools_at = time.time()
            except mcp.McpError as exc:
                # Connected but mute about its tools is still a usable session;
                # the first tools() call will retry and report the error.
                session.last_error = str(exc)
            with self._lock:
                self.sessions[server_id] = session
                self._always_on_failures.pop(server_id, None)
            self.audit.write("mcp.connect", server=server_id,
                             transport=entry.get("transport"),
                             protocol=client.protocol, era=client.era,
                             server_info=_jsonable(client.server_info))
            return session

    def _resolve(self, server_id: str) -> dict | None:
        configured = registry.load().get(server_id)
        if configured is not None:
            return configured
        preset = registry.PRESETS_BY_ID.get(server_id)
        if preset is None:
            return None
        return {
            "id": preset.id,
            "title": preset.title,
            "transport": preset.transport,
            "kind": preset.kind,
            "command": list(preset.command or _package_command(preset)),
            "url": preset.url,
            "mutating_gated": True,
            "enabled": True,
            "preset": preset.id,
        }

    def disconnect(self, server_id: str) -> bool:
        with self._lock:
            session = self.sessions.pop(server_id, None)
            if session is None:
                return False
            self._shutdown(session)
            self.audit.write("mcp.disconnect", server=server_id)
            return True

    @staticmethod
    def _shutdown(session: Session) -> None:
        try:
            session.client.close()
        except OSError:
            pass

    def always_on(self) -> list[str]:
        """Ids that should open by themselves whenever the service is usable.

        Only presets that say `auto_connect` get this, and only HTTP ones:
        nothing is spawned and no process starts, so a machine with no network
        pays one failed request and moves on. It exists so that "the agent
        should always have current documentation" is a property of the bridge
        rather than a paragraph of advice.
        """
        return [preset.id for preset in registry.PRESETS if preset.auto_connect]

    def ensure_always_on(self) -> list[dict]:
        """Open the always-on servers once; report rather than raise.

        Called when the panel or an agent first asks about MCP, not at import:
        importing a module must not reach the network. A failure is recorded
        and returned, because a bridge without internet is a normal state and
        must not stop the rest of the API from working.
        """
        results = []
        for server_id in self.always_on():
            session = self.sessions.get(server_id)
            if session is not None and session.client.transport.alive:
                results.append({"id": server_id, "ok": True, "reused": True})
                continue
            failed = self._always_on_failures.get(server_id)
            if failed is not None:
                waited = time.monotonic() - failed[0]
                if waited < ALWAYS_ON_RETRY_SECONDS:
                    # Reported, not retried: an explicit connect still tries.
                    results.append({"id": server_id, "ok": False, "error": failed[1],
                                    "retry_in": round(ALWAYS_ON_RETRY_SECONDS - waited)})
                    continue
            try:
                self.connect(server_id, force=session is not None)
                results.append({"id": server_id, "ok": True, "reused": False})
            except McpServiceError as exc:
                with self._lock:
                    self._always_on_failures[server_id] = (time.monotonic(), str(exc))
                results.append({"id": server_id, "ok": False, "error": str(exc)})
        return results

    def shutdown(self) -> int:
        """Close everything; returns how many sessions were closed."""
        with self._lock:
            ids = list(self.sessions)
        for server_id in ids:
            self.disconnect(server_id)
        return len(ids)

    # -- tools ------------------------------------------------------------
    def tools(self, server_id: str, *, refresh: bool = False) -> list[dict]:
        session = self.connect(server_id)
        with session.lock:
            fresh = time.time() - session.tools_at < TOOL_CACHE_SECONDS
            if session.tools and fresh and not refresh:
                return session.tools
            try:
                session.tools = session.client.list_tools()
            except mcp.McpError as exc:
                session.last_error = str(exc)
                raise McpServiceError(f"tools/list failed for {server_id}: {exc}") from exc
            session.tools_at = time.time()
            return session.tools

    def docs(self, server_id: str = "context7") -> list[dict]:
        """The documentation tools of `server_id`, opening it if needed.

        A generic `tools/call` first checks the cached list and refuses an
        unknown name, which is right for a disassembler and wrong for the one
        server that is supposed to be always available: after a reconnect the
        cache is empty and the name the agent has used for weeks is suddenly
        unknown. This returns the list, connecting if necessary, so the caller
        can hand a tool through without knowing its name in advance.
        """
        return self.tools(server_id)

    def status(self) -> dict:
        with self._lock:
            sessions = [session.info() for session in self.sessions.values()]
        configured = registry.load()
        return {
            "always_on": self.always_on(),
            "connected": sessions,
            "configured": sorted(configured.values(), key=lambda item: item.get("id", "")),
            "presets": registry.preset_list(),
            "total_tools": sum(item["tool_count"] for item in sessions),
        }

    def call(self, server_id: str, tool: str, arguments: dict | None = None,
             *, timeout: float = mcp.DEFAULT_TIMEOUT, allow_mutating: bool = False) -> dict:
        """Run one tool, through the audit log and the mutation gate."""
        session = self.connect(server_id)
        entry = session.entry
        known = session.tool_names()
        if not known:
            self.tools(server_id)
            known = session.tool_names()
        if tool not in known:
            raise McpServiceError(f"{server_id} has no tool named {tool}")
        gated = entry.get("mutating_gated", True) and _looks_mutating(tool)
        if gated and not allow_mutating:
            self.audit.write("mcp.call_blocked", server=server_id, tool=tool,
                             reason="mutating tool requires approval")
            raise McpServiceError(
                f"{tool} changes state; pass allow_mutating (the panel asks the operator)")

        started = time.time()
        self.audit.write("mcp.call", server=server_id, tool=tool,
                         arguments=_redact(arguments or {}))
        try:
            result = session.client.call_tool(tool, arguments or {}, timeout=timeout)
        except mcp.McpError as exc:
            session.last_error = str(exc)
            self.audit.write("mcp.call_failed", server=server_id, tool=tool, error=str(exc))
            raise McpServiceError(f"{server_id}.{tool}: {exc}") from exc
        summary = mcp.summarize_result(result)
        if len(summary["text"]) > MAX_TOOL_RESULT_CHARS:
            summary["text"] = summary["text"][:MAX_TOOL_RESULT_CHARS] + "\n[truncated]"
            summary["truncated"] = True
        with session.lock:
            session.calls += 1
        self.audit.write("mcp.call_ok", server=server_id, tool=tool,
                         ms=int((time.time() - started) * 1000),
                         is_error=summary["is_error"], chars=len(summary["text"]))
        summary.update({"server": server_id, "tool": tool,
                        "arguments": _redact(arguments or {})})
        return summary

    def connect_all_enabled(self) -> list[dict]:
        """Connect every configured-and-enabled server; failures are reported, not raised."""
        results = []
        for entry in registry.load().values():
            if not entry.get("enabled", True):
                continue
            try:
                session = self.connect(entry["id"])
                results.append({"id": entry["id"], "ok": True,
                                "tools": len(session.tools)})
            except McpServiceError as exc:
                results.append({"id": entry["id"], "ok": False, "error": str(exc)})
        return results


def _package_command(preset: registry.Preset) -> tuple[str, ...]:
    """How to start a server that is a pip package rather than an argv.

    The interpreter is the one running the bridge, so a package installed with
    `pip install --user` in that environment is found without touching PATH.
    """
    if not preset.package:
        return ()
    entry = preset.package_entry or preset.package.replace("-", "_")
    return (sys.executable, "-m", entry, *preset.package_args)


_SECRET_WORDS = ("token", "key", "secret", "password", "passwd", "authorization", "cookie")


def _jsonable(value):
    """Whatever a server calls its own info, the log only takes JSON."""
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        return str(value)
    return value


def _redact(arguments: dict) -> dict:
    """Keep tokens out of the audit log without hiding which field it was."""
    clean: dict = {}
    for key, value in arguments.items():
        lowered = str(key).lower()
        if any(word in lowered for word in _SECRET_WORDS):
            clean[key] = "***"
        elif "auth" in lowered and isinstance(value, dict):
            # `{"auth": {"token": ...}}` is the common shape; marking the whole
            # subtree keeps the field visible without guessing which leaf is
            # the secret.
            clean[key] = "***"
        else:
            clean[key] = _redact_value(value)
    return clean


def _redact_value(value, depth: int = 0):
    """Redact inside lists too: `{"headers": [{"token": ...}]}` reached the log."""
    if depth > 20:
        return "…"
    if isinstance(value, dict):
        return _redact(value)
    if isinstance(value, (list, tuple)):
        return [_redact_value(item, depth + 1) for item in value]
    if isinstance(value, str) and len(value) > 500:
        return value[:500] + "…"
    return value


_MUTATING_HINTS = ("rename", "patch", "set_", "write", "create", "delete", "remove",
                   "run", "exec", "continue", "breakpoint", "comment", "type", "define",
                   # The common verbs of the servers people actually add — the
                   # filesystem server's `edit_file`/`move_file`, GitHub's
                   # `update_issue`/`merge_pull_request`/`push_files` — went
                   # through ungated, because none of them was on the list.
                   "update", "edit", "move", "merge", "push", "fork", "insert",
                   "drop", "kill", "send", "upload", "install", "commit", "replace",
                   "modify", "save", "apply", "reset", "add_", "terminate")


def _looks_mutating(tool: str) -> bool:
    """A tool is gated if its name says it changes something.

    Name-based heuristics are crude, and that is deliberate: an explicit flag in
    the server's schema would be better, but MCP does not require one, so the
    safe default is "could change state" unless the name says otherwise. The
    cost of a false positive is one extra click; the cost of a false negative is
    a renamed function in someone's database with no warning.
    """
    # `add-comment` and `add_comment` are the same verb; servers use both.
    lowered = (tool or "").lower().replace("-", "_")
    return any(hint in lowered for hint in _MUTATING_HINTS)
