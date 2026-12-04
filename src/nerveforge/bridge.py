#!/usr/bin/env python3
"""Local, approval-gated HTTP bridge. Python stdlib only.

This module is the composition root: it wires the HTTP layer
(``nerveforge.http``), domain services (``nerveforge.services``) and the shared
state (``nerveforge.service.state``) together and starts both listeners.
Business logic lives in the services; routes only translate HTTP into service
calls.

Legacy module-level names (``state.commands`` was ``bridge.commands``) are
exposed as read-only aliases so external scripts keep working; all mutation
goes through ``bridge.state``.
"""
from __future__ import annotations

import concurrent.futures
import os
import secrets
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

from . import config_manager as cfg
from . import paths
from . import platform_support as host
from . import workspace_manager as ws
from ._version import __version__
from .core.console import configure_console
from .core.errors import Conflict
from .core.logging_setup import get_logger
from .http.app import AppContext, LocalBridgeHandler, build_context
from .http.app import LocalAdminHandler as _BaseAdminHandler
from .service.state import ReceiverState
from .services.full_access import FULL_ACCESS_PHRASE  # noqa: F401  (re-exported)
from .services.system import AGENT_DOCS_MARKDOWN, get_agent_prompt  # noqa: F401  (re-exported)

configure_console()

HOST = os.environ.get("NERVEFORGE_BIND", "127.0.0.1")
PORT = int(os.environ.get("MINT_BRIDGE_PORT", "8766"))
LOCAL_ADMIN_PORT = 8767  # mirrored in services.system.LOCAL_ADMIN_PORT
PHRASE_PATH = "/api/full-access/passphrase"
VERBOSE_HTTP = os.environ.get("NERVEFORGE_VERBOSE_HTTP") == "1"

CONFIG_DIR = paths.config_dir()
TOKEN_FILE = CONFIG_DIR / "token"
DATA_DIR = paths.data_dir()
SCREEN_DIR = DATA_DIR / "screenshots"
# Served files live inside the package so that `pip install .` produces a
# working server: before 8.9.0 they sat next to it, and an installed copy served
# an empty panel from a directory that did not exist.
PACKAGE_DIR = Path(__file__).resolve().parent
ASSET_DIR = PACKAGE_DIR / "assets"
STATIC_DIR = PACKAGE_DIR / "static"
LOCAL_ADMIN_ORIGINS = {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}

logger = get_logger("bridge")
lock = threading.RLock()
async_executor = concurrent.futures.ThreadPoolExecutor(max_workers=64, thread_name_prefix="nf-async")
config_monitor = cfg.ConfigMonitor()


def load_token(create: bool = True) -> str:
    """Read the bearer token; only ``bootstrap()`` creates a missing one."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True) if create else None
    try:
        token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        token = ""
    if len(token) < 32 and not create:
        return ""
    if len(token) < 32:
        token = secrets.token_urlsafe(36)
        TOKEN_FILE.write_text(token + "\n", encoding="utf-8")
        try:
            paths.secure_chmod(TOKEN_FILE, 0o600)
        except OSError:
            pass
        print(f"\nНовый токен создан: {TOKEN_FILE}\n"
              f"Токен (передайте его только в этот чат, если хотите, чтобы я отправлял запросы):\n"
              f"{token}\n", flush=True)
    return token


# Importing this module must not touch the filesystem: the token file, audit
# logs and data directories are created by ``bootstrap()`` (called from main()
# and lazily on first use by tests and library callers).
state = ReceiverState(DATA_DIR)
state.executor = async_executor

# The services themselves live on the context: ``bridge.app.system`` and
# friends. Creating module-level copies here meant two sets of objects, one of
# which nothing ever read.
app: AppContext = build_context(state, token="", static_dir=STATIC_DIR,
                                asset_dir=ASSET_DIR, config_monitor=config_monitor)
_bootstrapped = False


def bootstrap(create: bool = True) -> str:
    """Create dirs and load (or mint) the bearer token. Idempotent."""
    global _bootstrapped, TOKEN
    if _bootstrapped:
        return TOKEN
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SCREEN_DIR.mkdir(parents=True, exist_ok=True)
    TOKEN = load_token(create=create)
    app.token = TOKEN
    for handler in (globals().get("Handler"), globals().get("LocalAdminHandler")):
        if handler is not None:
            handler.token = TOKEN
    _bootstrapped = True
    return TOKEN


# Read-only legacy aliases (mutation must go through ``state``).
commands = state.commands
uzhas_jobs = state.uzhas_jobs
uzhas_job_cancel = state.uzhas_job_cancel
UZHAS_IDLE_SECONDS = state.uzhas_idle_seconds
UZHAS_MAX_ARM_SECONDS = state.uzhas_max_arm_seconds


# --- thin module-level facades (kept for scripts and older tests) ----------


def get_limits() -> dict:
    return state.get_limits()


def set_limits(max_command: int | None = None, max_output: int | None = None,
               max_body: int | None = None) -> dict:
    limits = state.set_limits(max_command, max_output, max_body)
    from . import uzhas_manager as uzhas
    uzhas.set_limits(state.limits.max_output)
    print(f"[limits] обновлены: command={limits['max_command_bytes']}B, "
          f"output={limits['max_output_bytes']}B, body={limits['max_body_bytes']}B", flush=True)
    return limits


def register_pending(item: dict) -> tuple[dict | None, str | None]:
    try:
        return app.approval.register(item), None
    except Conflict as e:
        return None, getattr(e, "message", str(e))


def prune_commands(keep: int = 100) -> None:
    state.commands.evict_finished(keep=keep)


def uzhas_state() -> dict:
    return app.full_access.state_state()


def disarm_uzhas(reason: str = "local disable") -> None:
    app.full_access.disarm(reason)


def quick_state() -> dict:
    return app.system.quick()


def recent_events(limit: int = 60) -> list[dict]:
    return state.recent_events(limit)


def uzhas_idle_monitor() -> None:
    """Release full access once the arm window has passed, once a second.

    Started by ``main()`` on a daemon thread. Without it an expired window is
    only noticed on the next request that happens to look.
    """
    while True:
        time.sleep(1)
        state.uzhas_state()


class ReusableHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 256

    def server_bind(self):
        super().server_bind()
        import socket
        try:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        except (OSError, AttributeError):
            pass

    def get_request(self):
        import socket
        sock, addr = super().get_request()
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except (OSError, AttributeError):
            pass
        return sock, addr


def make_handler(context: AppContext | None = None):
    """Build a handler subclass bound to one AppContext (no globals)."""
    context = context or app
    return type("RuntimeBridgeHandler", (LocalBridgeHandler,),
                {"app": context, "token": context.token})


# ``Handler`` is bound at import time; ``make_handler`` builds fresh ones for
# tests that need an isolated context.
Handler = make_handler(app)


def make_admin_handler(context: AppContext | None = None, panel_origins=None):
    """Loopback admin listener, reachable from the panel on the main port.

    The panel is served from :8766 and calls this listener on :8767. Browsers
    enforce ``connect-src`` before a request is even sent, so without the panel
    origin listed here the token bootstrap is blocked and every API call that
    follows is ``unauthorized``.
    """
    context = context or app
    origins = tuple(panel_origins if panel_origins is not None else LOCAL_ADMIN_ORIGINS)
    return type("RuntimeAdminHandler", (_BaseAdminHandler,),
                {"app": context, "token": context.token, "connect_sources": origins})


LocalAdminHandler = make_admin_handler(app)


_STATE_ALIASES = {"uzhas_enabled", "uzhas_last_activity", "uzhas_armed_until",
                  "uzhas_duration_seconds", "yolo_enabled", "active_id"}
_LIMIT_ALIASES = {"MAX_COMMAND": "max_command", "MAX_OUTPUT": "max_output", "MAX_BODY": "max_body"}


class _StateModule(type(__import__("sys"))):
    """Module class that redirects legacy globals to the shared state.

    Reads and writes of ``bridge.uzhas_enabled`` (and friends) now go straight
    to ``bridge.state``, so there is exactly one source of truth while older
    scripts and tests keep working.
    """

    def __getattr__(cls, name):
        if name == "TOKEN":
            # First access bootstraps the token: importing the module stays
            # side-effect free, while ``bridge.TOKEN`` works for tests/scripts.
            return bootstrap()
        if name in _STATE_ALIASES:
            return getattr(state, name)
        if name in _LIMIT_ALIASES:
            return getattr(state.limits, _LIMIT_ALIASES[name])
        raise AttributeError(f"module {cls.__name__!r} has no attribute {name!r}")

    def __setattr__(cls, name, value):
        if name in _STATE_ALIASES:
            setattr(state, name, value)
        elif name in _LIMIT_ALIASES:
            setattr(state.limits, _LIMIT_ALIASES[name], value)
        else:
            super().__setattr__(name, value)


__import__("sys").modules[__name__].__class__ = _StateModule


def main() -> None:
    configure_console()
    bootstrap()
    server = ReusableHTTPServer((HOST, PORT), make_handler())
    local_admin = ReusableHTTPServer(("127.0.0.1", LOCAL_ADMIN_PORT), make_admin_handler())
    threading.Thread(target=local_admin.serve_forever, daemon=True).start()
    threading.Thread(target=config_monitor.loop, kwargs={"interval": 60}, daemon=True).start()
    threading.Thread(target=uzhas_idle_monitor, daemon=True).start()
    print(f"NerveForge {__version__} слушает http://{HOST}:{PORT}", flush=True)
    print("ВНИМАНИЕ: /api/public/{scripts,assets,media,docs,archive} открыты без токена; "
          "любой, кто знает URL, может создавать файлы в workspace.", flush=True)
    print(f"Текст: allowlist {len(ws.public_upload_suffixes())} расширений, до 64 KiB, 5/мин и "
          f"30/час. Крупные файлы: media/docs/archive, до 5 GiB, 3/мин и 20/час "
          f"(см. GET /api/quick).", flush=True)
    print("Оболочки: " + (", ".join(f"{s['id']}" for s in host.available_shells()) or "нет"), flush=True)
    # Created on first run if absent. Printed here and nowhere else: no public
    # answer carries it, and the panel reads it over loopback.
    print(f"Полный доступ: кнопка в панели + кодовая фраза {app.full_access.phrase!r}.",
          flush=True)
    print(f"Сменить фразу: в панели (карточка доступа) или POST {PHRASE_PATH}", flush=True)
    print(f"Локальный bootstrap токена и YOLO toggle: loopback порт {LOCAL_ADMIN_PORT} "
          "(не выставляется через туннель)", flush=True)
    print("HTTP-запросы пишутся в /api/requests и отображаются во вкладке «Журнал» панели.", flush=True)
    print(f"Локальная панель: http://127.0.0.1:{PORT}/", flush=True)
    print("Остановка: Ctrl+C. Не запускайте от root.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановка моста.", flush=True)
    finally:
        app.full_access.disarm("receiver shutdown")
        local_admin.shutdown()
        local_admin.server_close()
        server.server_close()


if __name__ == "__main__":
    main()
