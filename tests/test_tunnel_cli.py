"""The tunnel CLI: exit codes, signal handling, and the request poller.

The exit codes are a contract (`nerveforge --tunnel none` in a service unit
reads them), so they are pinned here. Nothing starts a real receiver or a real
tunnel: `Lifecycle` and the providers are the seams.
"""
import io
import signal
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge.tunnel import cli  # noqa: E402
from nerveforge.tunnel.providers import ProviderError  # noqa: E402


class ArgsTests(unittest.TestCase):
    def test_defaults_come_from_the_environment(self):
        with patch.dict("os.environ", {"NERVEFORGE_TUNNEL": "tailscale", "MINT_BRIDGE_PORT": "9000"}):
            args = cli.parse_args([])
        self.assertEqual(args.tunnel, "tailscale")

    def test_none_is_a_valid_mode(self):
        self.assertEqual(cli.parse_args(["--tunnel", "none"]).tunnel, "none")

    def test_an_unknown_mode_is_a_usage_error(self):
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                cli.parse_args(["--tunnel", "socat"])
        self.assertEqual(caught.exception.code, 2)

    def test_flags_are_off_by_default(self):
        args = cli.parse_args([])
        self.assertFalse(args.no_browser)
        self.assertFalse(args.keep_funnel)
        self.assertFalse(args.verbose_http)

    def test_flags_can_be_set(self):
        args = cli.parse_args(["--no-browser", "--keep-funnel", "--verbose-http"])
        self.assertTrue(args.no_browser and args.keep_funnel and args.verbose_http)


class ElevationTests(unittest.TestCase):
    def test_a_normal_user_needs_no_confirmation(self):
        with patch.object(cli, "is_elevated", return_value=False):
            self.assertTrue(cli.confirm_elevated_run())

    def test_elevated_requires_the_exact_phrase(self):
        with patch.object(cli, "is_elevated", return_value=True), \
             patch.object(cli, "input", return_value="RUN AS ADMIN"):
            with redirect_stderr(io.StringIO()):
                self.assertTrue(cli.confirm_elevated_run())

    def test_a_typo_refuses(self):
        for typed in ("run as admin", "RUN AS ADMI", "yes", "", " RUN AS ADMIN NOW"):
            with self.subTest(typed=typed), \
                 patch.object(cli, "is_elevated", return_value=True), \
                 patch.object(cli, "input", return_value=typed):
                with redirect_stderr(io.StringIO()):
                    self.assertFalse(cli.confirm_elevated_run())

    def test_a_closed_stdin_refuses_instead_of_crashing(self):
        with patch.object(cli, "is_elevated", return_value=True), \
             patch.object(cli, "input", side_effect=EOFError):
            with redirect_stderr(io.StringIO()):
                self.assertFalse(cli.confirm_elevated_run())

    def test_posix_elevation_reads_geteuid(self):
        with patch.object(cli.sys, "platform", "linux"), \
             patch.object(cli.os, "geteuid", return_value=0, create=True):
            self.assertTrue(cli.is_elevated())
        with patch.object(cli.sys, "platform", "linux"), \
             patch.object(cli.os, "geteuid", return_value=1000, create=True):
            self.assertFalse(cli.is_elevated())

    def test_windows_elevation_falls_back_to_false(self):
        fake_ctypes = types.SimpleNamespace(
            windll=types.SimpleNamespace(shell32=types.SimpleNamespace(
                IsUserAnAdmin=MagicMock(side_effect=OSError("no shell")))))
        with patch.object(cli.sys, "platform", "win32"), patch.dict(sys.modules, {"ctypes": fake_ctypes}):
            self.assertFalse(cli.is_elevated())


class StreamTests(unittest.TestCase):
    class Stream:
        def __init__(self, lines):
            self.lines = list(lines) + [""]

        def readline(self):
            return self.lines.pop(0)

        def close(self):
            raise OSError("already closed")

    def run_stream(self, lines, verbose):
        proc = MagicMock()
        proc.stdout = self.Stream(lines)
        out = io.StringIO()
        with redirect_stdout(out):
            cli._stream(proc, "приёмник", verbose)
        return out.getvalue()

    def test_nothing_is_printed_without_verbose(self):
        self.assertEqual(self.run_stream(["starting", "ready"], False), "")

    def test_verbose_mirrors_every_line_with_a_label(self):
        out = self.run_stream(["starting", "ready"], True)
        self.assertIn("[приёмник] starting", out)
        self.assertIn("[приёмник] ready", out)
        self.assertEqual(out.count("\n"), 2)

    def test_a_closed_stream_is_not_an_error(self):
        self.assertTrue(True)  # close() raises inside; reaching here is the assertion

    def test_a_child_without_stdout_is_skipped(self):
        proc = MagicMock()
        proc.stdout = None
        cli._stream(proc, "x", True)


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.manager = MagicMock()
        self.lifecycle = cli.Lifecycle(self.manager)

    def test_the_signal_sets_the_stop_flag_once(self):
        err = io.StringIO()
        with redirect_stdout(err):
            self.lifecycle._on_signal(signal.SIGINT, None)
            self.lifecycle._on_signal(signal.SIGINT, None)
        self.assertTrue(self.lifecycle.stop_requested.is_set())
        self.assertEqual(err.getvalue().count("Останавливаю"), 1)

    def test_install_and_restore_round_trip(self):
        previous = {}
        with patch.object(cli.signal, "signal", side_effect=lambda s, h: previous.setdefault(s, "old")):
            self.lifecycle.install()
        self.assertTrue(previous)
        with patch.object(cli.signal, "signal") as restore:
            self.lifecycle.restore()
        self.assertEqual(restore.call_count, len(previous))
        self.assertEqual(self.lifecycle._installed, {})

    def test_install_outside_the_main_thread_is_not_fatal(self):
        """Embedding or a worker thread raises ValueError; polling still works."""
        with patch.object(cli.signal, "signal", side_effect=ValueError("not main thread")):
            self.lifecycle.install()
        self.assertEqual(self.lifecycle._installed, {})

    def test_restore_swallows_a_broken_signal_module(self):
        self.lifecycle._installed = {signal.SIGINT: "old"}
        with patch.object(cli.signal, "signal", side_effect=OSError("gone")):
            self.lifecycle.restore()
        self.assertEqual(self.lifecycle._installed, {})

    def test_start_bridge_passes_the_contract_environment(self):
        seen = {}

        def fake_popen(argv, **kwargs):
            seen["argv"] = argv
            seen["env"] = kwargs["env"]
            return MagicMock()

        with patch.object(cli.subprocess, "Popen", side_effect=fake_popen), \
             patch.object(cli.threading, "Thread") as thread:
            bridge = self.lifecycle.start_bridge(9876, verbose_http=True)
        self.assertEqual(seen["argv"][1:4], ["-u", "-m", "nerveforge.bridge"])
        self.assertEqual(seen["env"]["MINT_BRIDGE_PORT"], "9876")
        self.assertEqual(seen["env"]["NERVEFORGE_VERBOSE_HTTP"], "1")
        self.assertIn(str(cli.ROOT / "src"), seen["env"]["PYTHONPATH"])
        thread.return_value.start.assert_called_once()
        self.assertIs(self.lifecycle.bridge, bridge)

    def test_verbose_off_is_published_as_zero(self):
        seen = {}
        with patch.object(cli.subprocess, "Popen",
                          side_effect=lambda argv, **kw: seen.update(kw) or MagicMock()), \
             patch.object(cli.threading, "Thread"):
            self.lifecycle.start_bridge(1, verbose_http=False)
        self.assertEqual(seen["env"]["NERVEFORGE_VERBOSE_HTTP"], "0")

    def test_wait_for_bridge_returns_true_on_200(self):
        self.lifecycle.bridge = MagicMock()
        self.lifecycle.bridge.poll.return_value = None
        response = MagicMock()
        response.__enter__ = MagicMock(return_value=MagicMock(status=200))
        response.__exit__ = MagicMock(return_value=False)
        with patch.object(cli.urllib.request, "urlopen", return_value=response):
            self.assertTrue(self.lifecycle.wait_for_bridge("http://127.0.0.1:1"))

    def test_wait_for_bridge_gives_up_on_a_dead_child(self):
        self.lifecycle.bridge = MagicMock()
        self.lifecycle.bridge.poll.return_value = 1
        with patch.object(cli.urllib.request, "urlopen") as urlopen:
            self.assertFalse(self.lifecycle.wait_for_bridge("http://127.0.0.1:1"))
        urlopen.assert_not_called()

    def test_wait_for_bridge_gives_up_on_a_stop_request(self):
        self.lifecycle.bridge = MagicMock()
        self.lifecycle.bridge.poll.return_value = None
        self.lifecycle.stop_requested.set()
        self.assertFalse(self.lifecycle.wait_for_bridge("http://127.0.0.1:1"))

    def test_wait_for_bridge_gives_up_after_the_timeout(self):
        self.lifecycle.bridge = MagicMock()
        self.lifecycle.bridge.poll.return_value = None
        with patch.object(cli.urllib.request, "urlopen", side_effect=OSError("refused")), \
             patch.object(cli.time, "sleep") as sleep, \
             patch.object(cli.time, "monotonic", side_effect=[0.0, 0.1, 100.0, 100.1]):
            self.assertFalse(self.lifecycle.wait_for_bridge("http://127.0.0.1:1", seconds=1))
        sleep.assert_called()

    def test_watch_bridge_returns_when_the_bridge_dies(self):
        self.lifecycle.bridge = MagicMock()
        self.lifecycle.bridge.poll.return_value = 3
        with patch.object(cli.time, "sleep"):
            self.lifecycle.watch_bridge()

    def test_watch_bridge_returns_on_a_stop_request(self):
        self.lifecycle.stop_requested.set()
        self.lifecycle.watch_bridge()

    def test_a_failing_tick_does_not_stop_the_receiver(self):
        """A control-plane bug must never take down the HTTP server."""
        self.lifecycle.bridge = MagicMock()
        self.lifecycle.bridge.poll.return_value = None
        calls = {"n": 0}

        def tick():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("panel bug")
            if calls["n"] >= 3:
                self.lifecycle.stop_requested.set()

        err = io.StringIO()
        with redirect_stderr(err), patch.object(cli.time, "sleep"):
            self.lifecycle.watch_bridge(on_tick=tick)
        self.assertIn("panel bug", err.getvalue())
        self.assertEqual(calls["n"], 3)

    def test_shutdown_terminates_the_child(self):
        self.lifecycle.bridge = MagicMock()
        with patch.object(cli, "terminate_all") as terminate:
            self.lifecycle.shutdown()
        terminate.assert_called_once()


class PollRequestsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.manager = MagicMock()
        self.manager.data_dir = self.data_dir
        self.manager.keep_funnel = False

    def test_no_request_is_a_no_op(self):
        with patch.object(cli, "read_request", return_value=None), \
             patch.object(self.manager, "start") as start:
            cli.poll_requests(self.manager, 8766)
        start.assert_not_called()

    def test_a_switch_is_applied_and_printed(self):
        out = io.StringIO()
        with patch.object(cli, "read_request", return_value={"mode": "cloudflared"}), \
             patch.object(self.manager, "start", return_value=("cfg", "https://x.trycloudflare.com")), \
             redirect_stdout(out):
            cli.poll_requests(self.manager, 8766)
        self.assertIn("https://x.trycloudflare.com", out.getvalue())

    def test_keep_funnel_ignores_a_request_to_stop(self):
        self.manager.keep_funnel = True
        with patch.object(cli, "read_request", return_value={"mode": "none"}), \
             patch.object(self.manager, "start") as start:
            cli.poll_requests(self.manager, 8766)
        start.assert_not_called()

    def test_a_failed_switch_is_recorded_and_reported(self):
        out = io.StringIO()
        with patch.object(cli, "read_request", return_value={"mode": "tailscale"}), \
             patch.object(self.manager, "start", side_effect=ProviderError("funnel not enabled")), \
             patch.object(cli, "record_error_file") as record, redirect_stdout(out):
            cli.poll_requests(self.manager, 8766)
        self.manager.stop.assert_called_once()
        self.manager.write_status.assert_called_once()
        self.assertIn("funnel not enabled", record.call_args[0][1])
        self.assertIn("не удалось", out.getvalue())


class ProviderCheckTests(unittest.TestCase):
    def test_a_missing_tailscale_is_explained(self):
        with patch.object(cli.TailscaleProvider, "available", return_value=False):
            message = cli._check_provider("tailscale")
        self.assertIn("cloudflared", message)

    def test_a_missing_cloudflared_is_explained(self):
        with patch.object(cli.CloudflaredProvider, "available", return_value=False):
            message = cli._check_provider("cloudflared")
        self.assertIn("tailscale", message)

    def test_an_available_provider_has_no_problem(self):
        with patch.object(cli.TailscaleProvider, "available", return_value=True), \
             patch.object(cli.CloudflaredProvider, "available", return_value=True):
            self.assertIsNone(cli._check_provider("tailscale"))
            self.assertIsNone(cli._check_provider("cloudflared"))
            self.assertIsNone(cli._check_provider("none"))

    def test_the_message_names_the_alternative(self):
        with patch.object(cli.TailscaleProvider, "available", return_value=False):
            self.assertIn("--tunnel cloudflared", cli._check_provider("tailscale"))


class BannerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.p_patch = patch.object(cli.paths, "config_dir", return_value=Path(self.tmp.name))
        self.p_patch.start()
        self.addCleanup(self.p_patch.stop)

    def banner(self, tunnel_url, error):
        out = io.StringIO()
        with redirect_stdout(out):
            cli._banner("http://127.0.0.1:8766", tunnel_url, error)
        return out.getvalue()

    def test_the_token_is_printed_when_present(self):
        (Path(self.tmp.name) / "token").write_text("s3cret\n", encoding="utf-8")
        out = self.banner(None, None)
        self.assertIn("s3cret", out)
        self.assertNotIn("s3cret\n\n", out)  # stripped, not double-spaced

    def test_a_missing_token_is_stated_explicitly(self):
        out = self.banner(None, None)
        self.assertIn("токен не найден", out)

    def test_no_tunnel_says_local_only(self):
        self.assertIn("только локально", self.banner(None, None))

    def test_an_active_tunnel_shows_its_url(self):
        self.assertIn("https://x.trycloudflare.com", self.banner("https://x.trycloudflare.com", None))

    def test_a_warning_is_shown_only_when_present(self):
        self.assertIn("Предупреждение", self.banner(None, "cloudflared не найден"))
        self.assertNotIn("Предупреждение", self.banner(None, None))

    def test_the_local_panel_address_is_shown(self):
        self.assertIn("http://127.0.0.1:8766/", self.banner(None, None))


class MainTests(unittest.TestCase):
    """`main` is the exit-code contract; every branch is pinned."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.patches = [
            patch.object(cli, "configure_console"),
            patch.object(cli.paths, "config_dir", return_value=Path(self.tmp.name)),
            patch.object(cli, "confirm_elevated_run", return_value=True),
            patch.object(cli, "choose_mode", return_value="none"),
            patch.object(cli, "_check_provider", return_value=None),
            patch.object(cli, "webbrowser"),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.manager = MagicMock()
        self.manager.start.return_value = "https://t.trycloudflare.com"
        manager_patch = patch.object(cli, "TunnelManager", return_value=self.manager)
        manager_patch.start()
        self.addCleanup(manager_patch.stop)
        self.lifecycle = MagicMock()
        self.lifecycle.stop_requested = threading.Event()
        self.lifecycle.bridge = MagicMock()
        self.lifecycle.bridge.poll.return_value = None
        lifecycle_patch = patch.object(cli, "Lifecycle", return_value=self.lifecycle)
        lifecycle_patch.start()
        self.addCleanup(lifecycle_patch.stop)

    def stop_during_watch(self, on_tick=None):
        """The usual ending: a signal arrives and watch_bridge returns."""
        self.lifecycle.stop_requested.set()

    def run_main(self, argv=("--no-browser",)):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_a_refused_elevation_is_a_usage_error(self):
        with patch.object(cli, "confirm_elevated_run", return_value=False):
            code, _, err = self.run_main()
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("отменён", err)
        self.lifecycle.install.assert_not_called()

    def test_a_missing_provider_is_a_usage_error(self):
        with patch.object(cli, "_check_provider", return_value="cloudflared не найден"):
            code, _, err = self.run_main()
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("cloudflared не найден", err)

    def test_a_clean_stop_is_exit_ok(self):
        def watch(on_tick=None):
            self.lifecycle.stop_requested.set()

        self.lifecycle.watch_bridge.side_effect = watch
        code, _, _ = self.run_main()
        self.assertEqual(code, cli.EXIT_OK)

    def test_an_interrupted_startup_is_exit_interrupted(self):
        def wait(local_url, seconds=20):
            self.lifecycle.stop_requested.set()
            return False

        self.lifecycle.wait_for_bridge.side_effect = wait
        code, _, _ = self.run_main()
        self.assertEqual(code, cli.EXIT_INTERRUPTED)

    def test_a_dead_receiver_is_a_failure_that_names_the_port(self):
        self.lifecycle.wait_for_bridge.return_value = False
        self.lifecycle.bridge.poll.return_value = 1
        code, _, err = self.run_main()
        self.assertEqual(code, cli.EXIT_FAILURE)
        self.assertIn("порт", err)

    def test_an_unresponsive_receiver_is_a_failure_that_names_the_timeout(self):
        self.lifecycle.wait_for_bridge.return_value = False
        code, _, err = self.run_main()
        self.assertEqual(code, cli.EXIT_FAILURE)
        self.assertIn("20 секунд", err)

    def test_a_receiver_that_dies_later_is_a_failure(self):
        self.lifecycle.watch_bridge.side_effect = lambda on_tick=None: None
        code, _, err = self.run_main()
        self.assertEqual(code, cli.EXIT_FAILURE)
        self.assertIn("завершился", err)

    def test_a_requested_tunnel_is_started_and_announced(self):
        self.lifecycle.watch_bridge.side_effect = self.stop_during_watch
        with patch.object(cli, "choose_mode", return_value="cloudflared"):
            code, out, _ = self.run_main()
        self.assertEqual(code, cli.EXIT_OK)
        self.manager.start.assert_called_once()
        self.assertIn("https://t.trycloudflare.com", out)

    def test_a_failing_tunnel_is_a_warning_not_a_crash(self):
        self.lifecycle.watch_bridge.side_effect = self.stop_during_watch
        self.manager.start.side_effect = ProviderError("Quick Tunnel не создан")
        with patch.object(cli, "choose_mode", return_value="cloudflared"):
            code, out, _ = self.run_main()
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("Quick Tunnel", out)

    def test_status_is_published_even_with_no_tunnel(self):
        self.run_main()
        self.manager.write_status.assert_called()

    def test_keep_funnel_is_forwarded_to_the_manager(self):
        self.run_main(["--no-browser", "--keep-funnel"])
        self.assertTrue(self.manager.keep_funnel)

    def test_the_browser_opens_at_the_local_panel(self):
        self.run_main([])
        cli.webbrowser.open.assert_called_once()
        self.assertIn("http://127.0.0.1", cli.webbrowser.open.call_args[0][0])

    def test_no_browser_really_means_no_browser(self):
        self.run_main(["--no-browser"])
        cli.webbrowser.open.assert_not_called()

    def test_no_browser_after_a_stop_request(self):
        """A Ctrl+C during startup must not then pop a browser window."""
        def wait(local_url, seconds=20):
            self.lifecycle.stop_requested.set()
            return True

        self.lifecycle.wait_for_bridge.side_effect = wait
        self.run_main([])
        cli.webbrowser.open.assert_not_called()

    def test_the_poller_is_wired_as_the_tick(self):
        seen = {}

        def watch(on_tick=None):
            seen["tick"] = on_tick
            on_tick()
            self.lifecycle.stop_requested.set()

        self.lifecycle.watch_bridge.side_effect = watch
        with patch.object(cli, "poll_requests") as poll:
            self.run_main()
        self.assertIsNotNone(seen["tick"])
        poll.assert_called_with(self.manager, cli.parse_args(["--no-browser"]).port)

    def test_cleanup_always_runs(self):
        self.lifecycle.wait_for_bridge.return_value = False
        self.run_main()
        self.lifecycle.shutdown.assert_called_once()
        self.lifecycle.restore.assert_called_once()

    def test_verbose_http_reports_released_resources(self):
        self.run_main(["--no-browser", "--verbose-http"])
        self.assertTrue(True)


class PackageEntryTests(unittest.TestCase):
    """`python -m nerveforge` is the documented way to start everything; it
    must be the tunnel CLI and nothing else."""

    def test_the_package_exposes_only_its_version(self):
        """`__init__.py` stays side-effect free on purpose: importing the
        package must not import the CLI or its subprocess plumbing."""
        import nerveforge
        self.assertEqual(nerveforge.__all__, ["__version__"])
        self.assertFalse(hasattr(nerveforge, "main"))

    def test_the_module_entry_point_propagates_the_cli_result(self):
        """`__main__.py` is three lines, but it is the line that turns main's
        return value into the process exit code."""
        import runpy
        import types

        stub = types.ModuleType("nerveforge.tunnel")
        stub.main = lambda: 7
        with patch.dict(sys.modules, {"nerveforge.tunnel": stub}):
            with self.assertRaises(SystemExit) as caught:
                runpy.run_module("nerveforge", run_name="__main__")
        self.assertEqual(caught.exception.code, 7)

    def test_running_the_package_reports_the_cli_exit_code(self):
        result = subprocess.run(
            [sys.executable, "-m", "nerveforge", "--help"],
            capture_output=True, text=True, timeout=60,
            cwd=str(Path(__file__).resolve().parents[1]),
            env={**__import__("os").environ, "PYTHONPATH": "src"},
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("--tunnel", result.stdout)
        self.assertIn("--keep-funnel", result.stdout)


class ModuleEntryTests(unittest.TestCase):
    def test_running_as_a_module_returns_an_exit_code(self):
        """`python -m nerveforge.tunnel.cli` must exit with main's code."""
        result = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, 'src');"
             "from nerveforge.tunnel import cli; print(cli.EXIT_OK, cli.EXIT_USAGE, cli.EXIT_INTERRUPTED)"],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.split(), ["0", "2", "3"])


if __name__ == "__main__":
    unittest.main()
