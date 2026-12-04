"""Command line entry point: start the bridge, then an optional tunnel.

Exit codes are part of the contract (``nerveforge --tunnel none`` in a
service unit depends on them): 0 — clean shutdown, 1 — runtime failure,
2 — bad invocation or cancelled privilege prompt, 3 — interrupted while the
receiver had not come up yet.
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from .. import paths
from .._version import __version__
from ..core.console import CHILD_IO, child_env, configure_console
from ..core.netserver import port_from_env
from ..core.process import process_options, terminate_all
from ..services.phrase import PhraseStore
from .commands import clear_error_file, read_request, record_error_file
from .manager import MODES, TunnelManager, choose_mode
from .providers import CloudflaredProvider, ProviderError, TailscaleProvider

ROOT = Path(__file__).resolve().parents[2]
PORT = port_from_env()
PHRASE_PATH = "/api/full-access/passphrase"

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2
EXIT_INTERRUPTED = 3


def is_elevated() -> bool:
    """True when running as root on POSIX or Administrator on Windows."""
    if sys.platform.startswith("win"):
        try:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    return hasattr(os, "geteuid") and os.geteuid() == 0


def confirm_elevated_run() -> bool:
    """Refuse to run elevated unless the operator types the exact phrase."""
    if not is_elevated():
        return True
    print(
        "ВНИМАНИЕ: NerveForge запущен с правами администратора. "
        "Команды полного доступа смогут менять системные файлы и настройки.",
        file=sys.stderr,
    )
    try:
        return input("Для подтверждения введите RUN AS ADMIN: ").strip() == "RUN AS ADMIN"
    except (EOFError, OSError):
        return False


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="NerveForge receiver + tunnel")
    parser.add_argument("--tunnel", choices=MODES,
                        default=os.environ.get("NERVEFORGE_TUNNEL", "auto"),
                        help="auto (default), tailscale, cloudflared or none")
    parser.add_argument("--port", type=int, default=PORT, help="local receiver port")
    parser.add_argument("--no-browser", action="store_true", help="do not open the dashboard")
    parser.add_argument("--keep-funnel", action="store_true",
                        help="do not reset Tailscale Funnel on exit")
    parser.add_argument("--verbose-http", action="store_true",
                        help="also mirror HTTP request log to the terminal")
    parser.add_argument("--install-cloudflared", action="store_true",
                        help="download cloudflared into the user data dir and exit; "
                             "no root, no PATH change")
    return parser.parse_args(argv)


def _stream(proc: subprocess.Popen, label: str, verbose: bool = False) -> None:
    """Mirror a child's output, but only in verbose mode."""
    if not proc.stdout:
        return
    for raw in iter(proc.stdout.readline, ""):
        line = raw.rstrip("\n")
        if verbose and line:
            print(f"[{label}] {line}", flush=True)
    try:
        proc.stdout.close()
    except OSError:
        pass


class Lifecycle:
    """Owns the receiver child and reacts to Ctrl+C / SIGTERM the same way."""

    def __init__(self, manager: TunnelManager) -> None:
        self.manager = manager
        self.bridge: subprocess.Popen | None = None
        self.stop_requested = threading.Event()
        self._installed: dict[int, object] = {}

    # -- signals -----------------------------------------------------------
    def install(self) -> None:
        """Treat SIGINT/SIGTERM as "finish the CURRENT step, then stop"."""
        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            sig = getattr(signal, name, None)
            if sig is None:
                continue
            try:
                self._installed[sig] = signal.signal(sig, self._on_signal)
            except (ValueError, OSError, RuntimeError):
                # Not the main thread (embedding, tests): polling still works.
                self._installed.pop(sig, None)

    def restore(self) -> None:
        for sig, previous in self._installed.items():
            try:
                signal.signal(sig, previous)
            except (ValueError, OSError, RuntimeError):
                pass
        self._installed.clear()

    def _on_signal(self, signum, frame) -> None:
        if not self.stop_requested.is_set():
            print("\nОстанавливаю приёмник и туннель...", flush=True)
        self.stop_requested.set()

    # -- children ----------------------------------------------------------
    def start_bridge(self, port: int, verbose_http: bool) -> subprocess.Popen:
        # child_env pins PYTHONIOENCODING: the bridge prints Russian, and the
        # console cannot be trusted to be UTF-8 on Windows.
        env = child_env()
        env["PYTHONPATH"] = os.pathsep.join(
            filter(None, (str(ROOT / "src"), env.get("PYTHONPATH", "")))
        )
        # Both names: the bridge prefers NERVEFORGE_PORT, and an inherited one
        # must not override the --port this process was given.
        env["NERVEFORGE_PORT"] = env["MINT_BRIDGE_PORT"] = str(port)
        env["NERVEFORGE_VERBOSE_HTTP"] = "1" if verbose_http else "0"
        self.bridge = subprocess.Popen(
            [sys.executable, "-u", "-m", "nerveforge.bridge"], cwd=ROOT, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=1,
            **CHILD_IO, **process_options(),
        )
        threading.Thread(target=_stream, args=(self.bridge, "приёмник", verbose_http),
                         daemon=True).start()
        return self.bridge

    def wait_for_bridge(self, local_url: str, seconds: float = 20) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self.stop_requested.is_set():
                return False
            if self.bridge is not None and self.bridge.poll() is not None:
                return False
            try:
                with urllib.request.urlopen(local_url + "/api/health", timeout=1) as response:
                    if response.status == 200:
                        return True
            except Exception:
                time.sleep(0.2)
        return False

    def watch_bridge(self, on_tick=None) -> None:
        """Block until the bridge dies or a stop signal arrives.

        ``on_tick`` runs on every poll so the caller can service side channels
        (the panel's queued tunnel switches) without a second thread.
        """
        while not self.stop_requested.is_set():
            if self.bridge is not None and self.bridge.poll() is not None:
                return
            if on_tick is not None:
                try:
                    on_tick()
                except Exception as exc:  # never let a control-plane bug stop the receiver
                    print(f"[туннель] ошибка обработки запроса: {exc}", file=sys.stderr, flush=True)
            time.sleep(0.4)

    def shutdown(self) -> None:
        terminate_all([self.bridge])


def poll_requests(manager: TunnelManager, port: int) -> None:
    """Apply one queued switch from ``POST /api/tunnel/config``, if any."""
    request = read_request(manager.data_dir)
    if request is None:
        return
    mode = request["mode"]
    if manager.keep_funnel and mode == "none":
        # Dropped silently, the panel waited out its timeout and then said
        # "timed out" about a refusal that had been decided at once.
        record_error_file(manager.data_dir, "туннель запущен с --keep-funnel: "
                                            "выключить его из панели нельзя")
        return
    try:
        # `start` returns the URL (or None), not `(mode, url)`: unpacking it
        # raised on every switch from the panel — TypeError for "none",
        # "too many values" for a URL — after the provider had already
        # changed, so the switch happened but was reported as an error and
        # the status line was never printed. The test mocked a tuple.
        url = manager.start(mode, port, cwd=ROOT)
        clear_error_file(manager.data_dir)
        print(f"[туннель] переключён в {mode}: {url or 'локально'}", flush=True)
    except ProviderError as exc:
        manager.stop()
        manager.write_status()
        record_error_file(manager.data_dir, str(exc))
        print(f"[туннель] переключение не удалось: {exc}", flush=True)


def _check_provider(mode: str) -> str | None:
    if mode == "tailscale" and not TailscaleProvider.available():
        return "tailscale не найден. Используйте --tunnel cloudflared или none."
    if mode == "cloudflared" and not CloudflaredProvider.available():
        return ("cloudflared не найден. Запустите с --install-cloudflared или "
                "используйте --tunnel tailscale или none.")
    return None


def install_cloudflared() -> int:
    """Download cloudflared and report where it went.

    Separate from the tunnel start: a 40 MB download should be something the
    operator asked for, and a failure here should not look like a tunnel that
    failed to come up.
    """
    from . import install as installer

    try:
        release = installer.resolve_release()
    except installer.InstallError as exc:
        print(f"Не удалось определить версию cloudflared: {exc}", file=sys.stderr)
        return EXIT_FAILURE
    print(f"Скачиваю cloudflared {release.tag} ({release.name})…", flush=True)
    try:
        result = installer.install(release=release)
    except installer.InstallError as exc:
        print(f"Не удалось скачать cloudflared: {exc}", file=sys.stderr)
        return EXIT_FAILURE
    print(f"Готово: {result['path']} (SHA-256 проверен)", flush=True)
    print("PATH менять не нужно: программа находит эту копию сама.", flush=True)
    return EXIT_OK


def _banner(local_url: str, tunnel_url: str | None, error: str | None) -> None:
    token_file = paths.config_dir() / "token"
    try:
        token = token_file.read_text(encoding="utf-8").strip()
    except OSError:
        token = "(токен не найден)"
    print("\n" + "=" * 64)
    print(f"  NERVEFORGE {__version__} ГОТОВ К РАБОТЕ")
    print(f"  Публичный адрес:  {tunnel_url or 'нет (только локально)'}")
    print(f"  Локальная панель: {local_url}/")
    print(f"  Токен:            {token}")
    if error:
        print(f"  Предупреждение:   {error}")
    # The phrase used to be a constant, so it was printed from bridge.main() and
    # its value was knowable from the source anyway. It is per installation now,
    # which makes this banner the only place outside the panel that shows it —
    # and this banner, not bridge.main(), is what a person actually sees.
    try:
        phrase = PhraseStore(paths.config_dir()).get()
    except OSError:
        phrase = ""
    if phrase:
        print(f"  Кодовая фраза:    {phrase}")
        print(f"  Сменить:          панель → карточка доступа, или POST {PHRASE_PATH}")
    print("=" * 64 + "\n", flush=True)


def main(argv=None) -> int:
    configure_console()
    args = parse_args(argv)
    if not confirm_elevated_run():
        print("Запуск с правами администратора отменён.", file=sys.stderr)
        return EXIT_USAGE
    if args.install_cloudflared:
        return install_cloudflared()

    mode = choose_mode(args.tunnel)
    problem = _check_provider(mode)
    if problem:
        print(problem, file=sys.stderr)
        return EXIT_USAGE

    manager = TunnelManager()
    manager.keep_funnel = args.keep_funnel
    lifecycle = Lifecycle(manager)
    lifecycle.install()
    local_url = f"http://127.0.0.1:{args.port}"
    started_at = time.monotonic()
    try:
        lifecycle.start_bridge(args.port, args.verbose_http)
        if not lifecycle.wait_for_bridge(local_url):
            if lifecycle.stop_requested.is_set():
                return EXIT_INTERRUPTED
            if lifecycle.bridge is not None and lifecycle.bridge.poll() is not None:
                print("Приёмник завершился. Проверьте, не занят ли порт.", file=sys.stderr)
            else:
                print("Приёмник не ответил за 20 секунд.", file=sys.stderr)
            return EXIT_FAILURE

        tunnel_error = None
        tunnel_url = None
        if mode in ("tailscale", "cloudflared"):
            try:
                tunnel_url = manager.start(mode, args.port, cwd=ROOT)
                print(f"[{mode}] активен: {tunnel_url}", flush=True)
            except ProviderError as exc:
                tunnel_error = str(exc)
                manager.stop()
        # Always publish a status, including "none", so /api/tunnel never
        # depends on a file left behind by an earlier run.
        manager.write_status()

        _banner(local_url, tunnel_url, tunnel_error)
        if not args.no_browser and not lifecycle.stop_requested.is_set():
            webbrowser.open(local_url + "/")

        lifecycle.watch_bridge(on_tick=lambda: poll_requests(manager, args.port))
        if lifecycle.stop_requested.is_set():
            return EXIT_OK
        # The receiver died on its own: report it as a failure, not a success.
        manager.shutdown(keep_funnel=args.keep_funnel)
        print("[приёмник] процесс завершился, останавливаю туннель.", file=sys.stderr)
        return EXIT_FAILURE
    except ProviderError as exc:
        print(f"Ошибка туннеля: {exc}", file=sys.stderr)
        return EXIT_FAILURE
    finally:
        lifecycle.shutdown()
        manager.shutdown(keep_funnel=args.keep_funnel)
        lifecycle.restore()
        if args.verbose_http and time.monotonic() - started_at > 0:
            print("[туннель] ресурсы освобождены.", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
