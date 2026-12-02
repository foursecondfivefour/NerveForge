"""The one endpoint that writes an executable: download cloudflared.

Kept in its own module because it is the only route that reaches the network
and the only one that installs software. Both are worth being able to find.

The endpoint is guarded like every other mutating route — bearer token, local
origin — and it does not start anything: it puts a verified binary on disk and
answers with where it went. The tunnel switch is a separate request, so the
operator sees the download finish before anything is asked of it.
"""
from __future__ import annotations

from ...core.errors import BadRequest, Conflict
from ...tunnel import install as installer

STATUS_PATH = "/api/tunnel/provider"
INSTALL_PATHS = ("/api/tunnel/install",)


def get_status(handler, path):
    """What the panel needs to decide whether to offer the download."""
    return handler.send_json(installer.status())


def post_install(handler, path):
    """Download and verify the newest cloudflared for this host."""
    data = handler.read_json()
    if set(data) - {"force"}:
        raise BadRequest("only 'force' is accepted")
    if not isinstance(data.get("force", False), bool):
        raise BadRequest("force must be boolean")
    current = installer.status()
    # Reinstalling over a working copy is allowed with force; without it the
    # answer says "nothing to do" so a second click is not a second 40 MB.
    if current["installed_here"] and not data.get("force", False):
        return handler.send_json({"ok": True, "path": current["path"], "skipped": True,
                                  "message": "cloudflared уже скачан"}, 200)
    try:
        result = installer.install()
    except installer.InstallError as exc:
        raise Conflict(str(exc)) from exc
    except OSError as exc:
        raise BadRequest(f"не удалось записать cloudflared: {exc}") from exc
    return handler.send_json(result, 201)


def register(table, ctx) -> None:
    table.add("tunnel_provider", get_status, methods=("GET",), exact=(STATUS_PATH,))
    table.add("tunnel_install", post_install, methods=("POST",), exact=INSTALL_PATHS)
