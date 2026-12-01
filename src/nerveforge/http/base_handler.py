"""Base request handler: auth, body parsing, JSON/byte responses, error mapping."""
from __future__ import annotations

import hmac
import json
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse

from ..core.errors import ApiError

# Hardening headers applied to every response from both listeners. The policy
# below is the strict one; a listener that must be reachable from the panel adds
# its origin through ``BaseJsonHandler.connect_sources`` (see app.py).
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=(), usb=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    # The panel is fully local: no external scripts, styles, fonts or frames.
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    ),
}


class BaseJsonHandler(BaseHTTPRequestHandler):
    """Shared plumbing for the public bridge and the loopback admin listener.

    Subclasses set ``server_version`` and, if the listener needs a bearer token,
    ``token`` (see ``LocalBridgeHandler``).
    """

    protocol_version = "HTTP/1.0"
    wbufsize = 64 * 1024
    #: Origins this listener may be *called* from, beyond its own. The panel is
    #: served from :8766 and talks to the loopback admin listener on :8767, which
    #: ``connect-src 'self'`` forbids. Cross-origin access control already
    #: restricts *who* can read those responses (see LocalAdminHandler); this
    #: list only lets the panel make the call at all.
    connect_sources: tuple[str, ...] = ()
    token: str | None = None
    request_limit = 64 * 1024 * 1024
    verbose = False

    # -- response helpers -------------------------------------------------
    def security_headers(self) -> dict[str, str]:
        """Hardening headers for this response, including any extra connect-src.

        Kept as a method so a listener can widen one directive without copying
        the whole policy and silently dropping the rest of it.
        """
        headers = dict(SECURITY_HEADERS)
        if self.connect_sources:
            policy = headers["Content-Security-Policy"]
            sources = " ".join(("'self'", *self.connect_sources))
            headers["Content-Security-Policy"] = policy.replace(
                "connect-src 'self';", f"connect-src {sources};", 1)
        return headers

    def send_bytes(self, data: bytes, content_type: str, status: int = 200, extra_headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for name, value in self.security_headers().items():
            self.send_header(name, value)
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, obj, status: int = 200, extra_headers: dict | None = None):
        payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_bytes(payload, "application/json; charset=utf-8", status, extra_headers)

    # -- request helpers --------------------------------------------------
    @property
    def expected_token(self) -> str:
        app = getattr(self, "app", None)
        return self.token or (getattr(app, "token", "") if app else "")

    def authorized(self) -> bool:
        expected = self.expected_token
        if not expected:
            # Fail closed: an uninitialized server must never look authorized.
            self.send_json({"error": "unauthorized"}, 401)
            return False
        supplied = self.headers.get("Authorization", "")
        value = supplied[7:] if supplied.startswith("Bearer ") else ""
        if not hmac.compare_digest(value.encode(), expected.encode()):
            self.send_json({"error": "unauthorized"}, 401)
            return False
        return True

    #: Endpoints that stream their body instead of buffering it. The handler
    #: below must not be re-read by read_json and must not be bounded by
    #: ``request_limit``: the upload layer validates Content-Length against the
    #: per-class ceiling before a byte is consumed.
    STREAM_SUFFIXES = ("/api/public/",)

    def is_stream(self) -> bool:
        from urllib.parse import urlparse

        path = urlparse(self.path).path
        return path in ("/api/public/scripts", "/api/public/media",
                        "/api/public/docs", "/api/public/archive")

    def read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("invalid Content-Length") from None
        if length < 0 or length > self.request_limit:
            raise ValueError("request body too large")
        raw = self.rfile.read(length)
        if not raw:
            return {}
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception as e:
            raise ValueError("invalid JSON") from e
        if not isinstance(obj, dict):
            raise ValueError("JSON body must be an object")
        return obj

    # -- dispatch ---------------------------------------------------------
    def do_GET(self):
        self._dispatch(self.route_get)

    def do_POST(self):
        self._dispatch(self.route_post)

    def do_OPTIONS(self):
        self._dispatch(self.route_options)

    def route_get(self, path: str):
        raise NotImplementedError

    def route_post(self, path: str):
        raise NotImplementedError

    def route_options(self, path: str):
        return self.send_json({"error": "not found"}, 404)

    def _dispatch(self, route):
        try:
            return route(urlparse(self.path).path)
        except ApiError as e:
            payload = {"error": e.message}
            if e.code != "error":
                payload["code"] = e.code
            return self.send_json(payload, e.status)
        except (BrokenPipeError, ConnectionResetError):
            return None
