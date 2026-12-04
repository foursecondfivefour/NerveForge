"""The MCP protocol, as much of it as a client needs.

A small, boring implementation of JSON-RPC 2.0 over two transports: `stdio`
(a child process, one JSON message per line) and Streamable HTTP (one POST per
message). It is deliberately not a framework. NerveForge needs four methods —
`server/discover`, `tools/list`, `tools/call` and `initialize` — and everything
else in the spec can wait until something needs it.

**Two protocol eras, one client.** Revision `2026-07-28` removed the handshake:
there is no `initialize`, no session header, and every request carries its
version, identity and capabilities in `_meta`. Anything older still opens with
`initialize`. Every server in the wild is one of the two, and the bridge has to
speak to both, so it probes:

* **stdio** — send `server/discover` first. A modern server answers; a legacy
  one fails in a way that is not a modern error code, and the client falls back
  to the handshake, exactly as the spec's own compatibility rule says.
* **HTTP** — send a modern request. A modern server that dislikes the version
  answers `400` with `UnsupportedProtocolVersionError`; a modern server that
  does not know the method answers `404` with `-32601`; anything else (a bare
  `400`, a `406`, a connection reset) means the endpoint only speaks the
  handshake.

The era is a property of the server, not of a request, so it is remembered per
process or per URL for the life of the client.

Two decisions worth the words:

* **Timeouts are per call, not per server.** A disassembler that takes two
  minutes to decompile a function is normal; a server that accepts a connection
  and never answers is not. The caller passes the budget it can afford.
* **The transport owns the process.** `StdioTransport.close()` kills the tree,
  not just the leader, because MCP servers routinely spawn their own children
  (Ghidra starts a JVM, IDA starts a Python worker) and a leaked JVM outlives
  the panel.
"""
from __future__ import annotations

import collections
import json
import queue
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

from ..core import process as core_process

#: The revision this client prefers. A server that cannot speak it is probed
#: for the older one rather than refused: the ecosystem moves slower than the
#: specification, and a decompiler plugin does not update on our schedule.
PROTOCOL_VERSION = "2026-07-28"
#: The last revision that opens with a handshake. Still what most published
#: servers implement, so falling back to it is the normal path, not an error.
LEGACY_PROTOCOL_VERSION = "2025-06-18"
#: Every revision this client can hold a conversation in.
SUPPORTED_PROTOCOL_VERSIONS = (PROTOCOL_VERSION, "2025-11-25", LEGACY_PROTOCOL_VERSION)

#: `_meta` keys of the modern era, verbatim from the specification.
META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
META_CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

#: `UnsupportedProtocolVersionError` and "that method does not exist".
CODE_UNSUPPORTED_VERSION = -32022
CODE_METHOD_NOT_FOUND = -32601
CLIENT_NAME = "nerveforge"
CLIENT_VERSION = "1.0"

DEFAULT_TIMEOUT = 60.0
MAX_MESSAGE_BYTES = 8 * 1024 * 1024


class McpError(RuntimeError):
    """A server refused, or the protocol broke."""


class TransportError(McpError):
    """The connection is gone; the server may need a restart.

    `status` and `code` are filled in when the failure came back as an HTTP
    answer rather than a dead socket: telling a version mismatch apart from a
    missing method is the whole of the era probe, and both arrive as a 4xx.
    """

    def __init__(self, message: str, *, status: int | None = None,
                 code: int | None = None, supported: list[str] | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.supported = supported or []


class ProtocolError(McpError):
    """The server answered something that is not JSON-RPC."""


def encode(message: dict) -> bytes:
    payload = json.dumps(message, ensure_ascii=False).encode("utf-8")
    if len(payload) > MAX_MESSAGE_BYTES:
        raise ProtocolError("MCP message is larger than 8 MiB")
    return payload + b"\n"


def decode(raw: bytes | str) -> dict:
    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    text = text.strip()
    if not text:
        raise ProtocolError("empty MCP message")
    try:
        message = json.loads(text)
    except ValueError as exc:
        raise ProtocolError(f"not JSON: {exc}") from exc
    if not isinstance(message, dict):
        raise ProtocolError("MCP message is not an object")
    return message


class Transport:
    """What both transports provide: send one message, wait for its answer."""

    name = "abstract"

    def request(self, message: dict, timeout: float = DEFAULT_TIMEOUT) -> dict:
        raise NotImplementedError

    def notify(self, message: dict) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    @property
    def alive(self) -> bool:
        return False


class StdioTransport(Transport):
    """A child process speaking line-delimited JSON-RPC on its standard IO.

    Reads happen on a background thread so that a server that logs to stderr,
    or answers out of order, cannot deadlock the request that is waiting. Each
    line is matched to a pending request by id; anything unsolicited (a log
    notification, a progress event) is dropped rather than misread as an answer.
    """

    name = "stdio"

    def __init__(self, argv: list[str], env: dict | None = None, cwd: str | None = None):
        if not argv:
            raise ValueError("an MCP server needs a command")
        self.argv = list(argv)
        self._pending: dict[str, queue.Queue] = {}
        self._lock = threading.Lock()
        #: The newest lines. A list that stopped growing at 200 kept the first
        #: 200, so `stderr_tail` showed the start-up chatter, never the error
        #: that came after it.
        self._stderr: collections.deque[str] = collections.deque(maxlen=200)
        try:
            self.proc = subprocess.Popen(
                self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, cwd=cwd, env=env,
                text=False, bufsize=0, **core_process.process_options())
        except OSError as exc:
            raise TransportError(f"cannot start {self.argv[0]!r}: {exc}") from exc
        self._reader = threading.Thread(target=self._read_loop, name="mcp-stdout", daemon=True)
        self._errors = threading.Thread(target=self._stderr_loop, name="mcp-stderr", daemon=True)
        self._reader.start()
        self._errors.start()

    # -- io ---------------------------------------------------------------
    def _read_loop(self) -> None:
        stream = self.proc.stdout
        if stream is None:  # pragma: no cover - Popen always gives us one
            return
        for line in stream:
            try:
                message = decode(line)
            except ProtocolError:
                continue        # a stray print() in the server is not fatal
            if "id" in message and ("result" in message or "error" in message):
                with self._lock:
                    waiter = self._pending.get(str(message["id"]))
                if waiter is not None:
                    waiter.put(message)
            # notifications are intentionally ignored: this client does not
            # subscribe to any, and inventing a subscriber would be dead code.
        # The stream closed: every request still waiting will never be
        # answered, so wake it with the sentinel instead of letting it sit out
        # its full timeout.
        with self._lock:
            waiters = list(self._pending.values())
        for waiter in waiters:
            try:
                waiter.put_nowait(None)
            except queue.Full:
                # The request already got its answer; nothing to wake.
                pass

    def _stderr_loop(self) -> None:
        stream = self.proc.stderr
        if stream is None:  # pragma: no cover
            return
        for line in stream:
            text = line.decode("utf-8", "replace").rstrip()
            with self._lock:
                self._stderr.append(text)

    def stderr_tail(self, limit: int = 20) -> list[str]:
        with self._lock:
            return list(self._stderr)[-limit:] if limit > 0 else []

    # -- api --------------------------------------------------------------
    def send(self, message: dict) -> None:
        if self.proc.stdin is None or self.proc.poll() is not None:
            raise TransportError("the MCP server has exited")
        try:
            self.proc.stdin.write(encode(message))
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            # ValueError is "I/O operation on closed file": the server exited
            # and something already closed the pipe. It is the same failure as
            # a broken pipe and must not surface as an internal error.
            raise TransportError(f"cannot write to the MCP server: {exc}") from exc

    def request(self, message: dict, timeout: float = DEFAULT_TIMEOUT) -> dict:
        request_id = str(message.get("id", uuid.uuid4()))
        message = dict(message, id=request_id)
        waiter: queue.Queue = queue.Queue(maxsize=1)
        with self._lock:
            self._pending[request_id] = waiter
        try:
            self.send(message)
            try:
                answer = waiter.get(timeout=timeout)
            except queue.Empty:
                raise TransportError(
                    f"no answer within {timeout:.0f}s from {self.argv[0]}") from None
            if answer is None:
                raise TransportError("the MCP server closed its output")
            return answer
        finally:
            with self._lock:
                self._pending.pop(request_id, None)

    def notify(self, message: dict) -> None:
        self.send(dict(message, jsonrpc="2.0"))

    @property
    def alive(self) -> bool:
        return self.proc.poll() is None

    def close(self) -> None:
        # Order matters: closing stdin lets a well-behaved server exit on its
        # own, and killing first would leave the pipes to be reclaimed by the
        # collector after the reader threads have already seen EOF.
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        except OSError:
            pass
        core_process.terminate_process_tree(self.proc)
        for stream in (self.proc.stdout, self.proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass
        for thread in (self._reader, self._errors):
            thread.join(timeout=2)


class HttpTransport(Transport):
    """Streamable HTTP: one POST per message, JSON or SSE in the answer.

    The spec allows the server to answer a POST with either a JSON object or an
    event stream. Both are handled: an SSE body is split on blank lines and the
    frames are scanned for the response that matches our id.
    """

    name = "http"

    def __init__(self, url: str, headers: dict | None = None,
                 protocol: str = PROTOCOL_VERSION):
        if not url.startswith(("http://", "https://")):
            raise ValueError("an HTTP MCP endpoint must be an absolute URL")
        self.url = url
        self.protocol = protocol
        self.headers = {"Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream"}
        # The header is required from 2025-06-18 on and must equal the `_meta`
        # field the body carries; older servers were sent it too and ignored it.
        self.headers["MCP-Protocol-Version"] = protocol
        self.headers.update(headers or {})
        #: Only the legacy era has a session. The modern one is stateless by
        #: definition, and sending a header the server does not expect is how a
        # 400 gets diagnosed as the wrong thing.
        self._session: str | None = None

    def _post(self, message: dict, timeout: float) -> tuple[int, dict, str]:
        data = json.dumps(message, ensure_ascii=False).encode("utf-8")
        headers = dict(self.headers)
        if self._session and self.protocol < "2026-07-28":
            headers["Mcp-Session-Id"] = self._session
        request = urllib.request.Request(self.url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read(MAX_MESSAGE_BYTES + 1)
                session = response.headers.get("Mcp-Session-Id")
                if session:
                    self._session = session
                return response.status, dict(response.headers), body.decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            body = (exc.read() or b"").decode("utf-8", "replace")
            return exc.code, dict(exc.headers or {}), body
        except (urllib.error.URLError, OSError) as exc:
            raise TransportError(f"cannot reach {self.url}: {exc}") from exc

    @staticmethod
    def _from_body(body: str, request_id: str) -> dict | None:
        """Pull the matching response out of JSON or an SSE event stream."""
        text = body.strip()
        if not text:
            return None
        if text.startswith("{"):
            message = decode(text)
            return message if str(message.get("id")) == request_id else None
        for frame in text.split("\n\n"):
            payload = "\n".join(line[5:].lstrip() for line in frame.splitlines()
                                if line.startswith("data:"))
            if not payload:
                continue
            try:
                message = decode(payload)
            except ProtocolError:
                continue
            if str(message.get("id")) == request_id:
                return message
        return None

    def request(self, message: dict, timeout: float = DEFAULT_TIMEOUT) -> dict:
        request_id = str(message.get("id", uuid.uuid4()))
        message = dict(message, id=request_id)
        status, headers, body = self._post(message, timeout)
        if status == 202:                       # accepted notification, no body
            return {"jsonrpc": "2.0", "id": request_id, "result": {}}
        if status >= 400:
            # A 4xx that carries JSON-RPC is an answer, not a dead connection:
            # it is how a modern server reports a wrong version or a method it
            # does not have, and the era probe has to read both.
            code = supported = None
            if body.strip().startswith("{"):
                try:
                    parsed = decode(body)
                except ProtocolError:
                    parsed = None
                if isinstance(parsed, dict):
                    error = parsed.get("error") if isinstance(parsed.get("error"), dict) else {}
                    code = error.get("code")
                    data = error.get("data") if isinstance(error.get("data"), dict) else {}
                    supported = data.get("supported") if isinstance(data.get("supported"), list) else None
                    if parsed.get("result") is not None and parsed.get("error") is None:
                        return parsed
            raise TransportError(f"{self.url} answered HTTP {status}: {body[:200]}",
                                 status=status, code=code, supported=supported)
        found = self._from_body(body, request_id)
        if found is None:
            content_type = headers.get("Content-Type", "")
            raise ProtocolError(f"no response for id {request_id} in {content_type or 'body'}")
        return found

    def notify(self, message: dict) -> None:
        self._post(dict(message, jsonrpc="2.0"), timeout=15)

    @property
    def alive(self) -> bool:
        return bool(self.url)

    def close(self) -> None:
        self._session = None


def http_status(exc: BaseException) -> int | None:
    """The HTTP status behind an error, wherever it was wrapped."""
    seen = 0
    while exc is not None and seen < 5:
        status = getattr(exc, "status", None)
        if isinstance(status, int):
            return status
        exc = exc.__cause__ or exc.__context__   # type: ignore[assignment]
        seen += 1
    return None


def http_code(exc: BaseException) -> int | None:
    """The JSON-RPC error code behind an error, if it kept one."""
    seen = 0
    while exc is not None and seen < 5:
        code = getattr(exc, "code", None)
        if isinstance(code, int):
            return code
        exc = exc.__cause__ or exc.__context__   # type: ignore[assignment]
        seen += 1
    return None


class Client:
    """One conversation with one MCP server, in whichever era it speaks."""

    def __init__(self, transport: Transport, info: dict | None = None,
                 protocol: str | None = None):
        self.transport = transport
        self.server_info: dict = info or {}
        #: `None` until `open()` has found out; then the revision in use.
        self.protocol: str | None = protocol
        self.era = "unknown"                 # modern | legacy | unknown
        self.capabilities: dict = {}
        self.instructions = ""
        self._next_id = 0

    # -- framing ----------------------------------------------------------
    def _id(self) -> int:
        self._next_id += 1
        return self._next_id

    def _meta(self) -> dict:
        """Per-request metadata; the modern era has no session to carry it."""
        return {
            META_VERSION: self.protocol or PROTOCOL_VERSION,
            META_CLIENT_INFO: {"name": CLIENT_NAME, "version": CLIENT_VERSION},
            META_CLIENT_CAPABILITIES: {},
        }

    def _call(self, method: str, params: dict | None = None,
              timeout: float = DEFAULT_TIMEOUT) -> Any:
        message = {"jsonrpc": "2.0", "id": self._id(), "method": method}
        if self.era == "modern":
            params = dict(params or {})
            params["_meta"] = self._meta()
        if params is not None:
            message["params"] = params
        answer = self.transport.request(message, timeout=timeout)
        if "error" in answer:
            error = answer["error"] if isinstance(answer["error"], dict) else {}
            data = error.get("data") if isinstance(error.get("data"), dict) else {}
            supported = data.get("supported") if isinstance(data.get("supported"), list) else None
            raise TransportError(
                f"{method}: {error.get('message') or answer['error']} "
                f"(code {error.get('code', '?')})",
                code=error.get("code"), supported=supported)
        return answer.get("result")

    # -- handshake --------------------------------------------------------
    def initialize(self, timeout: float = 30.0) -> dict:
        """The legacy opening: exchange capabilities once, then announce it."""
        result = self._call("initialize", {
            "protocolVersion": LEGACY_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": CLIENT_NAME, "version": CLIENT_VERSION},
        }, timeout=timeout)
        result = result if isinstance(result, dict) else {}
        self.protocol = result.get("protocolVersion") or LEGACY_PROTOCOL_VERSION
        self.era = "legacy"
        self.server_info = result.get("serverInfo") or {}
        self.capabilities = result.get("capabilities") or {}
        self.instructions = str(result.get("instructions") or "")
        self.transport.notify({"method": "notifications/initialized"})
        return result

    def discover(self, timeout: float = 30.0) -> dict:
        """`server/discover`: versions, capabilities and identity in one call."""
        result = self._call("server/discover", {}, timeout=timeout)
        result = result if isinstance(result, dict) else {}
        self.era = "modern"
        self.capabilities = result.get("capabilities") or {}
        self.instructions = str(result.get("instructions") or "")
        meta = result.get("_meta") if isinstance(result.get("_meta"), dict) else {}
        self.server_info = meta.get(META_SERVER_INFO) or result.get("serverInfo") or {}
        return result

    def open(self, timeout: float = 30.0) -> dict:
        """Work out which era this server speaks, and open it.

        The probe order is the one the specification prescribes, and it matters:
        asking a legacy server for `server/discover` costs one round trip and
        a clean failure, while skipping the probe would cost a session that
        hangs waiting for a handshake nobody wants.
        """
        if isinstance(self.transport, HttpTransport):
            return self._open_http(timeout)
        return self._open_stdio(timeout)

    def _open_stdio(self, timeout: float) -> dict:
        # A modern stdio server has no status code to read, so the probe is the
        # only way to tell the eras apart. Any error that is not a modern one
        # means "legacy", per the spec's stdio compatibility rule.
        self.era = "modern"
        self.protocol = PROTOCOL_VERSION
        try:
            result = self.discover(timeout=timeout)
            self.protocol = _pick_version(result.get("supportedVersions"))
            return result
        except McpError as exc:
            if http_code(exc) is not None and http_code(exc) not in (CODE_METHOD_NOT_FOUND,):
                # A modern server that answered a modern error: retry with the
                # version it says it supports instead of falling back.
                supported = _supported_versions(exc)
                if supported:
                    self.protocol = supported[0]
                    return self.discover(timeout=timeout)
            self.era = "legacy"
            self.protocol = LEGACY_PROTOCOL_VERSION
            return self.initialize(timeout=timeout)

    def _open_http(self, timeout: float) -> dict:
        self.era = "modern"
        self.protocol = PROTOCOL_VERSION
        transport = self.transport
        assert isinstance(transport, HttpTransport)
        try:
            transport.protocol = self.protocol
            transport.headers["MCP-Protocol-Version"] = self.protocol
            result = self.discover(timeout=timeout)
            self.protocol = _pick_version(result.get("supportedVersions")) or self.protocol
            return result
        except McpError as exc:
            status = http_status(exc)
            code = http_code(exc)
            supported = _supported_versions(exc)
            if status == 400 and code == CODE_UNSUPPORTED_VERSION and supported:
                # The endpoint is modern and will talk once we ask for a
                # revision it has. Asking for the one it names is the fix.
                self.protocol = _pick_version(supported) or supported[0]
                transport.protocol = self.protocol
                transport.headers["MCP-Protocol-Version"] = self.protocol
                return self.discover(timeout=timeout)
            if status == 404 and code == CODE_METHOD_NOT_FOUND:
                # Modern server, older revision: the method exists in
                # 2026-07-28 only, so this is where a legacy endpoint lands.
                pass
            # Everything else — a bare 4xx, a 406, a reset — is what an
            # endpoint that only knows the handshake answers.
            self.era = "legacy"
            self.protocol = LEGACY_PROTOCOL_VERSION
            transport.protocol = self.protocol
            transport.headers["MCP-Protocol-Version"] = self.protocol
            return self.initialize(timeout=timeout)

    def end(self) -> None:
        """Close in the era's own way.

        The modern revision has no `shutdown`; closing the transport is the
        whole of it. The legacy one has no shutdown either, but keeping the
        method means a future revision that adds one has somewhere to go.
        """
        self.transport.close()

    # -- tools ------------------------------------------------------------
    def list_tools(self, timeout: float = 30.0) -> list[dict]:
        tools: list[dict] = []
        cursor = None
        for _ in range(50):                       # a bounded walk, not a while
            params = {"cursor": cursor} if cursor else None
            result = self._call("tools/list", params, timeout=timeout)
            if not isinstance(result, dict):
                break
            batch = result.get("tools")
            if isinstance(batch, list):
                tools.extend(item for item in batch if isinstance(item, dict))
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: dict | None = None,
                  timeout: float = DEFAULT_TIMEOUT) -> dict:
        result = self._call("tools/call", {"name": name, "arguments": arguments or {}},
                            timeout=timeout)
        return result if isinstance(result, dict) else {"content": []}

    def ping(self, timeout: float = 10.0) -> bool:
        """Liveness, in whichever way this era allows.

        `ping` was removed in 2026-07-28, so asking for it there is a guaranteed
        error; listing the tools is the cheapest request that a modern server
        must answer and a dead one cannot.
        """
        method = "ping" if self.era == "legacy" else "tools/list"
        try:
            self._call(method, {}, timeout=timeout)
            return True
        except McpError:
            return False

    def close(self) -> None:
        self.transport.close()


def _supported_versions(exc: BaseException) -> list[str]:
    """The revisions a server lists inside an UnsupportedProtocolVersionError."""
    seen = 0
    while exc is not None and seen < 5:
        supported = getattr(exc, "supported", None)
        if isinstance(supported, list) and supported:
            return [str(item) for item in supported if str(item) in SUPPORTED_PROTOCOL_VERSIONS]
        exc = exc.__cause__ or exc.__context__   # type: ignore[assignment]
        seen += 1
    return []


def _pick_version(versions: Any) -> str | None:
    """The newest revision both sides can speak."""
    if not isinstance(versions, list):
        return None
    for version in (PROTOCOL_VERSION, "2025-11-25", LEGACY_PROTOCOL_VERSION):
        if version in [str(item) for item in versions]:
            return version
    return None


def make_client(spec: dict, command: list[str] | None = None,
                env: dict | None = None, cwd: str | None = None) -> Client:
    """Build a client for a server description (``stdio`` or ``http``).

    ``spec`` is the shape the registry stores: ``{"transport": ..., "url": ...,
    "command": [...]}``. ``command`` overrides the stored argv so that a preset
    can be launched without copying every argument into the database.
    """
    transport_kind = (spec.get("transport") or "stdio").lower()
    if transport_kind == "http":
        url = spec.get("url") or ""
        if not url:
            raise McpError("an HTTP MCP server needs a URL")
        return Client(HttpTransport(url, headers=spec.get("headers") or None))
    argv = command or spec.get("command") or []
    if isinstance(argv, str):
        argv = [part for part in argv.split() if part]
    if not argv:
        raise McpError("a stdio MCP server needs a command")
    return Client(StdioTransport(argv, env=env, cwd=cwd))


def summarize_result(result: dict) -> dict:
    """Flatten a `tools/call` answer into text plus a truncation flag.

    MCP allows text, images and embedded resources. The panel and the audit log
    only need the text, but silently dropping the rest would be lying about
    what the server returned — so it is counted.
    """
    content = result.get("content")
    parts: list[str] = []
    other = 0
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            else:
                other += 1
    text = "\n".join(parts)
    return {
        "text": text,
        # Something the server sent is not in `text`. An error result can carry
        # an image or a resource too; that is dropped just the same.
        "truncated": other > 0,
        "non_text_items": other,
        "is_error": bool(result.get("isError")),
    }


def wait_until_ready(client: Client, attempts: int = 20, delay: float = 0.25) -> bool:
    """Give a server that starts asynchronously a moment to answer `ping`.

    Several bridges (Ghidra's especially) accept the process but only answer
    after the plugin inside the tool has finished loading.
    """
    for _ in range(attempts):
        if client.ping():
            return True
        time.sleep(delay)
    return False
