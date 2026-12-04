"""Static panel, docs, health, limits, state, tunnel, requests and events."""
from __future__ import annotations

import os
import time
from pathlib import Path

from ..._version import __version__
from ...core.errors import BadRequest, Conflict
from ...core.limits import mb_to_bytes
from ...services.system import get_agent_prompt
from ..router import RouteTable

# Monotonic on purpose: a container clock can jump, and an uptime that goes
# backwards reads worse than no uptime at all.
PROCESS_STARTED = time.monotonic()

# Every content type the panel is allowed to serve. The panel is a local, static
# application: if an extension is not listed here it is not served at all.
STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}


def _static_file(root: Path, relative: str):
    """Resolve ``relative`` inside ``root``; ``None`` if it escapes or is unknown.

    The panel is served from a directory rather than a hand-maintained list of
    two filenames: that list made every new asset a server change. Containment
    is still enforced here — the resolved path must stay inside the root, so
    ``..`` and absolute paths cannot reach the rest of the filesystem.
    """
    relative = relative.lstrip("/")
    if not relative or "\\" in relative or "\x00" in relative:
        return None
    if any(part in ("", ".", "..") for part in relative.split("/")):
        return None
    suffix = Path(relative).suffix.lower()
    if suffix not in STATIC_TYPES:
        return None
    root = Path(root).resolve()
    target = (root / relative).resolve()
    if target != root and root not in target.parents:
        return None
    if not target.is_file():
        # Containment is not existence. Without this the caller tries to read a
        # path that is not there, fails, and reports 400 "asset unavailable" —
        # the wrong answer for a typo in a URL, which is a 404.
        return None
    return target, STATIC_TYPES[suffix]


def _read_static(path: str, handler, ctx):
    if path in ("/", "/index.html"):
        try:
            return handler.send_bytes((ctx.static_dir / "index.html").read_bytes(),
                                      "text/html; charset=utf-8")
        except OSError:
            raise BadRequest("panel unavailable") from None
    if path.startswith("/static/"):
        found = _static_file(ctx.static_dir, path[len("/static/"):])
        if found is None:
            return None
        target, content_type = found
        try:
            return handler.send_bytes(target.read_bytes(), content_type)
        except OSError:
            raise BadRequest("panel asset unavailable") from None
    if path.startswith("/assets/"):
        found = _static_file(ctx.asset_dir, path[len("/assets/"):])
        if found is None:
            return None
        target, content_type = found
        try:
            return handler.send_bytes(target.read_bytes(), content_type)
        except OSError:
            raise BadRequest("brand asset unavailable") from None
    return None


def get_panel(handler, path):
    ctx = handler.app
    response = _read_static(path, handler, ctx)
    return response if response is not None else handler.send_json({"error": "not found"}, 404)


def get_docs(handler, path):
    ctx = handler.app
    return handler.send_bytes(ctx.system.docs().encode("utf-8"), "text/markdown; charset=utf-8")


def get_agent_prompt_view(handler, path):
    return handler.send_json(get_agent_prompt())


def get_admin_hint(handler, path):
    """Where the loopback admin listener is, for the panel's first bootstrap.

    Public by design: it discloses only a port on the same host, which the docs
    already print, and says nothing about the token. Without it the panel cannot
    bootstrap on a fresh browser — the URL normally arrives with ``/api/quick``,
    which itself needs the token this endpoint exists to deliver.
    """
    from ...services.system import LOCAL_ADMIN_PORT

    return handler.send_json({"local_admin_url": f"http://127.0.0.1:{LOCAL_ADMIN_PORT}"})


def get_health(handler, path):
    """Liveness plus the few facts a probe needs to mean something.

    A 200 that only says "the process is up" passes while the panel serves an
    empty directory and the operator is locked out: that is exactly the failure
    the container work in 8.9.0 found. So the answer also says whether the
    panel it would serve exists, whether a data directory is writable, and
    whether a token is loaded — the three things that make the bridge useful.

    Public by design, so it discloses booleans and file names only. Not the
    token, not the passphrase, not a path that is not already in the banner.
    """
    ctx = handler.app
    state = ctx.state
    data_dir = Path(state.data_dir)
    panel = Path(ctx.static_dir) / "index.html"
    checks = {
        "panel": panel.is_file(),
        "data_dir": data_dir.is_dir(),
        "data_writable": os.access(data_dir, os.W_OK) if data_dir.is_dir() else False,
        "token_loaded": len(ctx.token or "") >= 32,
    }
    return handler.send_json({
        "ok": all(checks.values()),
        "service": "nerveforge",
        "version": __version__,
        "checks": checks,
        # A container healthcheck that only asks "is it up" cannot tell a wedged
        # process from a working one; a monotonic clock can.
        "uptime_seconds": round(time.monotonic() - PROCESS_STARTED, 1),
        "full_access_armed": bool(state.uzhas_state().get("armed")),
    })


def _local_ui(handler) -> bool:
    peer_is_loopback = bool(handler.client_address) and handler.client_address[0] in ("127.0.0.1", "::1")
    host_is_loopback = handler.headers.get("Host", "").startswith(("127.0.0.1", "localhost"))
    return peer_is_loopback and host_is_loopback


def get_limits(handler, path):
    return handler.send_json(handler.app.state.get_limits())


def _first_limit(data: dict, *names: str):
    """Return the first explicitly present limit (0 and False are real values)."""
    for name in names:
        if name in data and data[name] is not None:
            return data[name]
    return None


def post_limits(handler, path):
    state = handler.app.state
    data = handler.read_json()
    max_cmd = _first_limit(data, "max_command", "max_command_bytes")
    max_out = _first_limit(data, "max_output", "max_output_bytes")
    max_body = _first_limit(data, "max_body", "max_body_bytes")
    try:
        if "max_command_mb" in data:
            max_cmd = mb_to_bytes(data["max_command_mb"], "max_command_mb")
        if "max_output_mb" in data:
            max_out = mb_to_bytes(data["max_output_mb"], "max_output_mb")
        if "max_body_mb" in data:
            max_body = mb_to_bytes(data["max_body_mb"], "max_body_mb")
        limits = state.set_limits(max_cmd, max_out, max_body)
    except (TypeError, ValueError) as e:
        raise BadRequest(str(e)) from e
    print(f"[limits] обновлены: command={limits['max_command_bytes']}B, "
          f"output={limits['max_output_bytes']}B, body={limits['max_body_bytes']}B", flush=True)
    return handler.send_json(limits)


def get_quick(handler, path):
    return handler.send_json(handler.app.system.quick())


def get_tunnel(handler, path):
    return handler.send_json(handler.app.system.tunnel())


def post_tunnel_config(handler, path):
    """Queue a tunnel provider switch (the tunnel process applies it)."""
    from ...tunnel.manager import SWITCHABLE

    data = handler.read_json()
    mode = data.get("mode")
    if mode not in SWITCHABLE:
        raise BadRequest("mode должен быть 'cloudflared', 'tailscale' или 'none'")
    # Reject here rather than queue a request that the tunnel process can only
    # refuse: the panel would wait its full timeout and then report nothing.
    problem = handler.app.system.provider_problem(mode)
    if problem:
        raise Conflict(problem)
    return handler.send_json(handler.app.system.switch_tunnel(mode), 202)


def get_events(handler, path):
    return handler.send_json({"events": handler.app.system.events()})


def get_requests(handler, path):
    from urllib.parse import parse_qs, urlparse
    try:
        limit = int(parse_qs(urlparse(handler.path).query).get("limit", ["200"])[0])
    except (ValueError, IndexError):
        limit = 200
    return handler.send_json({"requests": handler.app.system.requests_view(limit)})


def get_state(handler, path):
    return handler.send_json(handler.app.system.state_view(local_ui=_local_ui(handler)))


def get_system_report(handler, path):
    return handler.send_json(handler.app.system.system_report())


def get_configs(handler, path):
    return handler.send_json(handler.app.system.configs())


def configs_scan(handler, path):
    return handler.send_json(handler.app.configs.scan())


def register(table: RouteTable, ctx) -> None:
    table.add("panel", get_panel, methods=("GET",), public=True,
              exact=("/", "/index.html"), prefixes=("/static/", "/assets/"))
    table.add("docs", get_docs, methods=("GET",), public=True, exact=("/llms.txt", "/api/docs", "/docs"))
    table.add("agent_prompt", get_agent_prompt_view, methods=("GET",), public=True,
              exact=("/api/agent-prompt",))
    table.add("health", get_health, methods=("GET",), public=True, exact=("/api/health",))
    table.add("admin_hint", get_admin_hint, methods=("GET",), public=True,
              exact=("/api/admin-hint",))
    table.add("limits_get", get_limits, methods=("GET",), exact=("/api/limits",))
    table.add("limits_set", post_limits, methods=("POST",), exact=("/api/limits",))
    table.add("quick", get_quick, methods=("GET",), exact=("/api/quick",))
    table.add("tunnel", get_tunnel, methods=("GET",), exact=("/api/tunnel",))
    table.add("tunnel_config", post_tunnel_config, methods=("POST",), exact=("/api/tunnel/config",))
    table.add("events", get_events, methods=("GET",), exact=("/api/events",))
    table.add("requests", get_requests, methods=("GET",), exact=("/api/requests",))
    table.add("state", get_state, methods=("GET",), exact=("/api/state",))
    table.add("system_report", get_system_report, methods=("GET",), exact=("/api/system/report",))
    table.add("configs", get_configs, methods=("GET",), exact=("/api/configs",))
    table.add("configs_scan", configs_scan, methods=("POST",), exact=("/api/configs/scan",))
