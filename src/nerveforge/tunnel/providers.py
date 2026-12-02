"""Tunnel providers: each one knows how to start and how to stop itself.

A provider owns exactly one public endpoint. ``start`` either returns the
public URL or raises :class:`ProviderError`; ``stop`` must always be safe to
call, including when ``start`` never ran or the child process already died.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from ..core.console import CHILD_IO
from ..core.process import process_options, terminate_process_tree

# Cloudflare prints its API endpoint in request errors; that is not a public
# hostname for a tunnel that was actually created.
URL_RE = re.compile(r"https://(?!api(?:\.|[/:]|$))[a-z0-9-]+\.trycloudflare\.com", re.I)
TS_URL_RE = re.compile(r"https://[a-z0-9][a-z0-9.-]*\.ts\.net/?", re.I)

CLOUDFLARED_TIMEOUT = 60
TAILSCALE_TIMEOUT = 30
CREATED_MARKER = "your quick tunnel has been created"


class ProviderError(RuntimeError):
    """Raised when a tunnel provider cannot be started."""


def _run(argv: list[str], timeout: int = 20) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, timeout=timeout, check=False, **CHILD_IO)


class CloudflaredProvider:
    """Cloudflare Quick Tunnel: an outbound child process, no account needed."""

    name = "cloudflared"

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.url: str | None = None
        self._ready = threading.Event()

    @staticmethod
    def binary() -> str | None:
        """A downloaded copy first, then PATH.

        `install` owns that order so it is decided in one place: the panel, the
        CLI check and the provider itself must agree on what "cloudflared is
        available" means.
        """
        from . import install
        return install.find_binary()

    @classmethod
    def available(cls) -> bool:
        return bool(cls.binary())

    def start(self, port: int, cwd: Path | None = None) -> str:
        binary = self.binary()
        if not binary:
            raise ProviderError(
                "cloudflared не найден. Скачайте его в панели (Туннель → Скачать) "
                "или установите в PATH.")
        self.proc = subprocess.Popen(
            [binary, "tunnel", "--url", f"http://127.0.0.1:{port}"],
            cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            bufsize=1, **CHILD_IO, **process_options(),
        )
        threading.Thread(target=self._stream, args=(self.proc,), daemon=True).start()
        deadline = time.monotonic() + CLOUDFLARED_TIMEOUT
        while not self._ready.wait(timeout=0.25):
            if self.proc.poll() is not None:
                raise ProviderError("cloudflared завершился до создания Quick Tunnel")
            if time.monotonic() >= deadline:
                self.stop()
                raise ProviderError(f"Quick Tunnel не создан за {CLOUDFLARED_TIMEOUT} секунд")
        if not self.url:
            self.stop()
            raise ProviderError("cloudflared не сообщил адрес туннеля")
        return self.url

    def _stream(self, proc: subprocess.Popen) -> None:
        """Read the child's output and pick up the URL after the creation line."""
        if not proc.stdout:
            return
        created = False
        for raw in iter(proc.stdout.readline, ""):
            line = raw.rstrip("\n")
            if CREATED_MARKER in line.lower():
                created = True
            if created:
                match = URL_RE.search(line)
                if match:
                    self.url = match.group(0)
                    self._ready.set()
        proc.stdout.close()

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        self.url = None
        self._ready.clear()
        if proc is not None:
            terminate_process_tree(proc)


def tailscale_binary() -> str | None:
    return shutil.which("tailscale") or shutil.which("tailscale.exe")


def tailscale_self() -> dict | None:
    binary = tailscale_binary()
    if not binary:
        return None
    try:
        result = _run([binary, "status", "--json"], timeout=10)
        if result.returncode:
            return None
        return json.loads(result.stdout or "{}").get("Self") or None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def _iter_urls(value):
    if isinstance(value, str):
        for match in TS_URL_RE.finditer(value):
            yield match.group(0).rstrip("/")
    elif isinstance(value, dict):
        for item in value.values():
            yield from _iter_urls(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_urls(item)


def tailscale_funnel_url() -> str | None:
    binary = tailscale_binary()
    if not binary:
        return None
    try:
        result = _run([binary, "funnel", "status", "--json"], timeout=10)
        if result.returncode == 0 and result.stdout.strip():
            for url in _iter_urls(json.loads(result.stdout)):
                return url
        plain = _run([binary, "funnel", "status"], timeout=10)
        for url in _iter_urls(plain.stdout):
            return url
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    self_info = tailscale_self()
    dns = (self_info or {}).get("DNSName", "").strip().rstrip(".")
    return f"https://{dns}" if dns else None


class TailscaleProvider:
    """Tailscale Funnel: ``--bg`` detaches, so there is no child to babysit."""

    name = "tailscale"

    def __init__(self) -> None:
        self.url: str | None = None
        # Set only when we actually started a Funnel in this session. ``stop``
        # keys off this flag rather than the global mode string, so a crashed
        # start can never leave a Funnel running.
        self.started = False

    @classmethod
    def available(cls) -> bool:
        return bool(tailscale_binary())

    def start(self, port: int) -> str:
        binary = tailscale_binary()
        if not binary:
            raise ProviderError("tailscale CLI не найден в PATH")
        if not tailscale_self():
            raise ProviderError("tailscale не авторизован: выполните `tailscale up`")
        result = _run([binary, "funnel", "--bg", "--https=443", str(port)], timeout=TAILSCALE_TIMEOUT)
        if result.returncode:
            message = (result.stderr or result.stdout or "").strip()[-1000:]
            raise ProviderError(f"tailscale funnel не запустился: {message}")
        self.started = True
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            url = tailscale_funnel_url()
            if url:
                self.url = url
                return url
            time.sleep(0.7)
        self.stop()
        raise ProviderError("Funnel включён, но URL не удалось прочитать из `tailscale funnel status`")

    def stop(self, keep: bool = False) -> None:
        """Reset the Funnel unless the caller asked to keep it running."""
        if not self.started:
            return
        self.started = False
        self.url = None
        if keep:
            return
        binary = tailscale_binary()
        if not binary:
            return
        try:
            _run([binary, "funnel", "reset"], timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            pass
