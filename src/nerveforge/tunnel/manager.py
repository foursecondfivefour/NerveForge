"""Tunnel lifecycle: which provider is running, switching, status and shutdown.

Everything that used to be module-level globals in ``tunnel.py`` (the active
provider, its URL, the child list) lives on a :class:`TunnelManager` instance,
so tests can drive a manager without patching module state.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from threading import RLock

from .. import paths
from .providers import (
    CloudflaredProvider,
    ProviderError,
    TailscaleProvider,
    tailscale_binary,
    tailscale_self,
)

MODES = ("auto", "tailscale", "cloudflared", "none")
SWITCHABLE = ("tailscale", "cloudflared", "none")


def choose_mode(requested: str) -> str:
    """Resolve ``auto`` to the best available provider (cloudflared first)."""
    if requested != "auto":
        return requested
    if CloudflaredProvider.available():
        return "cloudflared"
    if tailscale_binary() and tailscale_self():
        return "tailscale"
    return "none"


class TunnelManager:
    """Owns exactly one active provider at a time."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = Path(data_dir) if data_dir else paths.data_dir()
        self.mode = "none"
        self.url: str | None = None
        self.keep_funnel = False
        self._lock = RLock()
        self._cloudflared = CloudflaredProvider()
        self._tailscale = TailscaleProvider()

    # -- status file -------------------------------------------------------
    @property
    def status_path(self) -> Path:
        return self.data_dir / "tunnel.json"

    def write_status(self) -> None:
        """Persist what the bridge API reports through ``GET /api/tunnel``."""
        with self._lock:
            payload = {"mode": self.mode, "url": self.url,
                       "updated_at": time.time()}
        # Atomic, because the bridge reads this file while it is being
        # rewritten (a half-written file read as "none" for a moment), and 0600
        # from the start, because the URL is the address of the receiver.
        try:
            paths.write_secret(self.status_path, json.dumps(payload, ensure_ascii=False))
        except OSError:
            pass

    def read_status(self) -> dict:
        """Status as another process sees it (the bridge reads this file)."""
        try:
            payload = json.loads(self.status_path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                return {"mode": "none", "url": None, "updated_at": None}
            return {"mode": payload.get("mode", "none"), "url": payload.get("url"),
                    "updated_at": payload.get("updated_at")}
        except (OSError, ValueError):
            return {"mode": "none", "url": None, "updated_at": None}

    # -- lifecycle ---------------------------------------------------------
    def start(self, mode: str, port: int, cwd: Path | None = None) -> str | None:
        """Start ``mode`` and return its public URL (``None`` for local only)."""
        if mode not in SWITCHABLE:
            raise ProviderError(f"неизвестный режим туннеля: {mode}")
        with self._lock:
            self.stop()
            if mode == "cloudflared":
                self.url = self._cloudflared.start(port, cwd)
                self.mode = "cloudflared"
            elif mode == "tailscale":
                self.url = self._tailscale.start(port)
                self.mode = "tailscale"
            else:
                self.mode, self.url = "none", None
            self.write_status()
            return self.url

    def switch(self, mode: str, port: int) -> tuple[str, str | None]:
        """Change provider at runtime; returns the mode actually in effect."""
        if mode not in SWITCHABLE:
            raise ProviderError("Режим должен быть 'cloudflared', 'tailscale' или 'none'")
        try:
            url = self.start(mode, port)
        except ProviderError:
            # Keep the process alive locally even if the new provider failed.
            self.stop()
            self.mode, self.url = "none", None
            self.write_status()
            raise
        return mode, url

    def stop(self, keep_funnel: bool | None = None) -> None:
        """Stop whichever provider is active. Safe to call twice."""
        keep = self.keep_funnel if keep_funnel is None else keep_funnel
        with self._lock:
            self._cloudflared.stop()
            self._tailscale.stop(keep=keep)
            self.mode, self.url = "none", None

    def shutdown(self, keep_funnel: bool | None = None) -> None:
        """Stop the provider and leave an honest "none" status behind."""
        self.stop(keep_funnel=keep_funnel)
        self.write_status()

    def unhealthy_reason(self) -> str | None:
        """Non-empty when cloudflared died underneath us."""
        proc = self._cloudflared.proc
        if self.mode == "cloudflared" and proc is not None and proc.poll() is not None:
            return "процесс cloudflared завершился"
        return None
