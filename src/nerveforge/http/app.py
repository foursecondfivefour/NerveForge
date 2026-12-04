"""Application context and handler classes for both listeners."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from .._version import __version__
from ..http.base_handler import BaseJsonHandler, local_ui
from ..http.router import RouteTable, dispatch
from ..http.routes import commands as commands_routes
from ..http.routes import configs as configs_routes
from ..http.routes import full_access as full_access_routes
from ..http.routes import install as install_routes
from ..http.routes import public_upload as public_upload_routes
from ..http.routes import system as system_routes
from ..http.routes import toolkit as toolkit_routes
from ..http.routes import workspace as workspace_routes
from ..service.state import ReceiverState
from ..services import ApprovalService, ConfigService, FullAccessService, SystemService, WorkspaceService
from ..toolkit import mcpservice


@dataclass
class AppContext:
    state: ReceiverState
    approval: ApprovalService
    full_access: FullAccessService
    workspace: WorkspaceService
    configs: ConfigService
    system: SystemService
    static_dir: Path
    asset_dir: Path
    token: str
    mcp: mcpservice.McpService | None = None
    table: RouteTable = field(default_factory=RouteTable)

    def build_routes(self) -> RouteTable:
        for module in (system_routes, commands_routes, full_access_routes,
                       workspace_routes, public_upload_routes, configs_routes,
                       install_routes, toolkit_routes):
            module.register(self.table, self)
        return self.table


def build_context(state: ReceiverState, *, token: str, static_dir: Path,
                  asset_dir: Path, config_monitor) -> AppContext:
    approval = ApprovalService(state, state.data_dir / "screenshots", state.data_dir)
    if state.executor is None:
        raise RuntimeError("ReceiverState.executor must be set before build_context()")
    full_access = FullAccessService(state)
    workspace = WorkspaceService(state)
    configs = ConfigService(state, config_monitor, approval.register)
    system = SystemService(state, config_monitor, state.data_dir)
    ctx = AppContext(state=state, approval=approval, full_access=full_access,
                     workspace=workspace, configs=configs, system=system,
                     static_dir=Path(static_dir), asset_dir=Path(asset_dir), token=token,
                     mcp=mcpservice.McpService(state.data_dir))
    ctx.build_routes()
    return ctx


def build_routes_only() -> RouteTable:
    """Route table without a live bridge: used by the API doc generator."""
    from concurrent.futures import ThreadPoolExecutor

    from ..service.state import ReceiverState

    state = ReceiverState()
    state.executor = ThreadPoolExecutor(max_workers=1)
    monitor = type("NullMonitor", (), {"state": lambda self: {}, "scan": lambda self: {}})()
    return build_context(state, token="", static_dir=Path("static"),
                         asset_dir=Path("static"), config_monitor=monitor).table


class LocalBridgeHandler(BaseJsonHandler):
    """Main listener handler: public panel + token-protected API."""

    token: str | None = None
    app: AppContext | None = None

    @property
    def server_version(self) -> str:  # type: ignore[override]
        return f"NerveForge/{__version__}"

    def log_message(self, fmt, *args):
        status = args[1] if len(args) > 1 else ""
        entry = {"time": __import__("time").time(), "method": self.command,
                 "path": __import__("urllib.parse", fromlist=["urlparse"]).urlparse(self.path).path,
                 "status": status,
                 "client": self.client_address[0] if self.client_address else ""}
        if self.app is not None:
            self.app.state.add_request(entry)
        if getattr(self, "verbose", False):
            print(f"[http] {self.command} {entry['path']} {status}", flush=True)

    def send_public_json(self, obj, status: int = 200):
        self.send_json(obj, status, extra_headers={"Access-Control-Allow-Origin": "*"})

    @property
    def connect_sources(self) -> tuple[str, ...]:  # type: ignore[override]
        """The loopback admin listener, for a panel opened on this machine.

        ``connect-src`` is enforced by the policy of the *page*, and the page is
        served here. The admin listener adding the panel's origin to its own
        responses changed nothing: with ``connect-src 'self'`` on index.html the
        browser refused every call to :8767 before sending it, so the token
        bootstrap, the passphrase and the workspace switch never worked from a
        browser. Only a page loaded from loopback gets the extra source; a page
        opened through a tunnel has no business calling the visitor's loopback.
        """
        headers = getattr(self, "headers", None)
        if headers is None or not local_ui(self):
            return ()
        from ..services.system import LOCAL_ADMIN_PORT
        return (f"http://127.0.0.1:{LOCAL_ADMIN_PORT}", f"http://localhost:{LOCAL_ADMIN_PORT}")

    def route_get(self, path: str):
        # Every route that is not marked public needs the token, whatever its
        # path. GET used to be guarded by a separate list of path prefixes, so a
        # new non-public GET route outside that list was served to anyone: the
        # route said "token required" and the listener never asked for one.
        return dispatch(self, self.app.table, "GET", path)

    def route_options(self, path: str):
        return dispatch(self, self.app.table, "OPTIONS", path, require_auth=False)

    def route_delete(self, path: str):
        return dispatch(self, self.app.table, "DELETE", path)

    def route_post(self, path: str):
        if path == "/api/local-bootstrap":
            # Token delivery lives only on the loopback listener (127.0.0.1:8767).
            # Tunnels forward client-controlled Host/Origin headers, so this route
            # must never hand out the token, even behind an environment flag.
            return self.send_json(
                {"error": "use http://127.0.0.1:8767/bootstrap from the local panel"}, 403)
        return dispatch(self, self.app.table, "POST", path)


class LocalAdminHandler(BaseJsonHandler):
    """Loopback-only listener (127.0.0.1:8767): token bootstrap and toggle switches."""

    token: str | None = None
    app: AppContext | None = None
    origins: set[str] = set()

    @property
    def server_version(self) -> str:  # type: ignore[override]
        return f"NerveForgeLocalAdmin/{__version__}"

    def log_message(self, fmt, *args):
        print(f"[local-admin] {self.command} {urlparse(self.path).path}", flush=True)

    def _allowed_origins(self) -> set[str]:
        configured = self.__class__.origins
        if configured:
            return configured
        from .. import bridge  # lazy: avoids a circular import at module load
        return bridge.LOCAL_ADMIN_ORIGINS

    def send_json(self, obj, status: int = 200, extra_headers: dict | None = None):
        headers = dict(extra_headers or {})
        origin = self.headers.get("Origin", "")
        if origin in self._allowed_origins():
            headers["Access-Control-Allow-Origin"] = origin
            headers["Vary"] = "Origin"
        return super().send_json(obj, status, headers)

    def send_admin_json(self, obj, status: int = 200):
        return self.send_json(obj, status)

    def check_local_origin(self) -> bool:
        if self.headers.get("Origin", "") not in self._allowed_origins():
            self.send_json({"error": "local panel origin required"}, 403)
            return False
        return True

    def route_get(self, path: str):
        if path == "/bootstrap":
            if not self.check_local_origin():
                return None
            # The passphrase travels with the token because it is the same kind
            # of thing: a credential for the local operator. Neither is ever put
            # in a public answer, and both come back only to the loopback
            # listener after an Origin check.
            return self.send_json({"token": self.expected_token,
                                   "phrase": self.app.full_access.phrase})
        if not self.check_local_origin() or not self.authorized():
            return None
        if path == "/yolo/state":
            return self.send_json({"enabled": self.app.state.yolo_enabled,
                                   "mode": "read-only allowlist + sandboxed project workspace"})
        if path in ("/uzhas/state", "/full-access/state"):
            return self.send_json(self.app.full_access.state_state())
        return self.send_json({"error": "not found"}, 404)

    def route_delete(self, path: str):
        # The loopback listener is a bootstrap surface, not an API: there is
        # nothing here a DELETE could mean.
        return self.send_json({"error": "not found"}, 404)

    def route_post(self, path: str):
        if not self.check_local_origin() or not self.authorized():
            return None
        if path not in ("/yolo/config", "/uzhas/config", "/full-access/config"):
            return self.send_json({"error": "not found"}, 404)
        try:
            data = self.read_json()
        except ValueError as e:
            return self.send_json({"error": str(e)}, 400)
        if path == "/yolo/config":
            enabled = data.get("enabled")
            if set(data) != {"enabled"} or not isinstance(enabled, bool):
                return self.send_json({"error": "enabled boolean is required"}, 400)
            with self.app.state.lock:
                self.app.state.yolo_enabled = enabled
            print(f"[yolo] Project YOLO {'enabled' if enabled else 'disabled'} from local panel", flush=True)
            return self.send_json({"enabled": enabled,
                                   "mode": "read-only allowlist + sandboxed project workspace"})
        strict = path == "/full-access/config"
        armed = data.get("armed")
        if set(data) - {"armed", "duration_seconds", "confirmation"} or not isinstance(armed, bool):
            return self.send_json({"error": "armed boolean is required; duration_seconds and "
                                            "confirmation are optional"}, 400)
        try:
            state = self.app.full_access.set_armed(armed, data.get("duration_seconds"),
                                                   data.get("confirmation"), require_phrase=strict)
        except ValueError as e:
            return self.send_json({"error": str(e)}, 400)
        return self.send_json(state)

    def route_options(self, path: str):
        origin = self.headers.get("Origin", "")
        if origin not in self._allowed_origins():
            return self.send_json({"error": "local panel origin required"}, 403)
        self.send_bytes(b"", "text/plain; charset=utf-8", 204, extra_headers={
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "Authorization, Content-Type",
            "Access-Control-Max-Age": "300",
            "Vary": "Origin",
        })
