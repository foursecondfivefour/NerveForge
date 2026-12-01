import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nerveforge.core import process
from nerveforge.tunnel import cli, commands, manager, providers


class ExitCodeTests(unittest.TestCase):
    """Exit codes are consumed by service units; keep them explicit."""

    def test_exit_code_constants(self):
        self.assertEqual((cli.EXIT_OK, cli.EXIT_FAILURE, cli.EXIT_USAGE, cli.EXIT_INTERRUPTED),
                         (0, 1, 2, 3))

    def test_unknown_mode_is_a_usage_error(self):
        with self.assertRaises(SystemExit) as caught:
            cli.parse_args(["--tunnel", "wireguard"])
        self.assertEqual(caught.exception.code, 2)

    def test_missing_provider_is_a_usage_error_without_starting_the_bridge(self):
        with patch.object(providers.CloudflaredProvider, "available", return_value=False), \
             patch.object(cli, "confirm_elevated_run", return_value=True), \
             patch.object(cli.Lifecycle, "start_bridge") as start:
            code = cli.main(["--tunnel", "cloudflared"])
        self.assertEqual(code, cli.EXIT_USAGE)
        start.assert_not_called()

    def test_cancelled_elevation_returns_usage_error(self):
        with patch.object(cli, "confirm_elevated_run", return_value=False), \
             patch.object(cli.Lifecycle, "start_bridge") as start:
            self.assertEqual(cli.main(["--tunnel", "none"]), cli.EXIT_USAGE)
        start.assert_not_called()


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.manager = manager.TunnelManager(Path(tempfile.mkdtemp()))
        self.lifecycle = cli.Lifecycle(self.manager)

    def test_sigterm_sets_the_stop_flag_instead_of_raising(self):
        sigterm = getattr(cli.signal, "SIGTERM", None)
        if sigterm is None:
            self.skipTest("SIGTERM does not exist on this platform")
        self.lifecycle.install()
        try:
            self.lifecycle._on_signal(sigterm, None)
            self.assertTrue(self.lifecycle.stop_requested.is_set())
        finally:
            self.lifecycle.restore()

    def test_second_signal_does_not_raise(self):
        sigint = getattr(cli.signal, "SIGINT", None)
        if sigint is None:
            self.skipTest("SIGINT does not exist on this platform")
        self.lifecycle.install()
        try:
            self.lifecycle._on_signal(sigint, None)
            self.lifecycle._on_signal(sigint, None)
        finally:
            self.lifecycle.restore()
        self.assertTrue(self.lifecycle.stop_requested.is_set())

    def test_shutdown_terminates_the_bridge_process(self):
        proc = Mock()
        proc.poll.return_value = None
        self.lifecycle.bridge = proc
        with patch.object(cli, "terminate_all") as terminate:
            self.lifecycle.shutdown()
        terminate.assert_called_once_with([proc])

    def test_wait_for_bridge_returns_false_when_stop_is_requested(self):
        self.lifecycle.stop_requested.set()
        self.assertFalse(self.lifecycle.wait_for_bridge("http://127.0.0.1:1"))

    def test_watch_bridge_returns_when_child_exits(self):
        proc = Mock()
        proc.poll.return_value = 0
        self.lifecycle.bridge = proc
        with patch.object(cli.time, "sleep"):
            self.lifecycle.watch_bridge()
        self.assertFalse(self.lifecycle.stop_requested.is_set())

    def test_tick_errors_do_not_kill_the_watch_loop(self):
        proc = Mock()
        proc.poll.side_effect = [None, 0]
        self.lifecycle.bridge = proc
        calls = []

        def boom():
            calls.append(1)
            raise RuntimeError("control plane is broken")

        with patch.object(cli.time, "sleep"):
            self.lifecycle.watch_bridge(on_tick=boom)
        self.assertEqual(len(calls), 1)


class TunnelManagerTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.manager = manager.TunnelManager(self.dir)

    def test_choose_mode_honours_explicit_value(self):
        self.assertEqual(manager.choose_mode("none"), "none")
        self.assertEqual(manager.choose_mode("tailscale"), "tailscale")

    def test_choose_mode_auto_prefers_cloudflared(self):
        with patch.object(providers.CloudflaredProvider, "available", return_value=True):
            self.assertEqual(manager.choose_mode("auto"), "cloudflared")

    def test_choose_mode_auto_falls_back_to_tailscale_then_none(self):
        with patch.object(providers.CloudflaredProvider, "available", return_value=False), \
             patch.object(manager, "tailscale_binary", return_value="/usr/bin/tailscale"), \
             patch.object(manager, "tailscale_self", return_value={"DNSName": "pc.ts.net"}):
            self.assertEqual(manager.choose_mode("auto"), "tailscale")
        with patch.object(providers.CloudflaredProvider, "available", return_value=False), \
             patch.object(manager, "tailscale_binary", return_value=None):
            self.assertEqual(manager.choose_mode("auto"), "none")

    def test_start_none_writes_status_and_returns_no_url(self):
        self.assertIsNone(self.manager.start("none", 8766))
        payload = json.loads((self.dir / "tunnel.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["mode"], "none")
        self.assertIsNone(payload["url"])

    def test_status_file_is_private(self):
        self.manager.start("none", 8766)
        import os
        if os.name != "nt":
            mode = (self.dir / "tunnel.json").stat().st_mode & 0o777
            self.assertEqual(mode, 0o600)

    def test_unknown_mode_is_rejected(self):
        with self.assertRaises(providers.ProviderError):
            self.manager.start("wireguard", 8766)

    def test_failed_start_leaves_local_only_and_no_stale_url(self):
        with patch.object(providers.CloudflaredProvider, "start",
                          side_effect=providers.ProviderError("нет бинаря")):
            with self.assertRaises(providers.ProviderError):
                self.manager.start("cloudflared", 8766)
        # start() raised before touching state; the manager must stay local-only.
        self.assertEqual(self.manager.mode, "none")
        self.assertIsNone(self.manager.url)

    def test_switch_reports_failure_and_keeps_running_locally(self):
        with patch.object(providers.CloudflaredProvider, "start",
                          side_effect=providers.ProviderError("нет сети")):
            with self.assertRaises(providers.ProviderError):
                self.manager.switch("cloudflared", 8766)
        self.assertEqual(self.manager.mode, "none")
        self.assertEqual(self.manager.read_status()["mode"], "none")

    def test_switch_to_none_stops_a_running_cloudflared(self):
        ce = self.manager._cloudflared
        ce.proc = Mock()
        ce.proc.poll.return_value = None
        self.manager.mode, self.manager.url = "cloudflared", "https://x.trycloudflare.com"
        with patch.object(providers, "terminate_process_tree") as terminate:
            self.manager.switch("none", 8766)
        terminate.assert_called_once()
        status = self.manager.read_status()
        self.assertEqual(status["mode"], "none")
        self.assertIsNone(status["url"])

    def test_unhealthy_reason_detects_a_dead_cloudflared(self):
        self.manager._cloudflared.proc = Mock()
        self.manager._cloudflared.proc.poll.return_value = 1
        self.manager.mode = "cloudflared"
        self.assertIsNotNone(self.manager.unhealthy_reason())
        self.manager.mode = "tailscale"
        self.assertIsNone(self.manager.unhealthy_reason())


class TailscaleStopTests(unittest.TestCase):
    def test_stop_is_a_noop_when_this_session_never_started_a_funnel(self):
        provider = providers.TailscaleProvider()
        with patch.object(providers, "_run") as run:
            provider.stop()
        run.assert_not_called()

    def test_stop_resets_only_what_was_started(self):
        provider = providers.TailscaleProvider()
        provider.started = True
        with patch.object(providers, "tailscale_binary", return_value="/usr/bin/tailscale"), \
             patch.object(providers, "_run") as run:
            provider.stop()
        self.assertIn("reset", run.call_args.args[0])
        self.assertFalse(provider.started)

    def test_keep_funnel_leaves_it_running(self):
        provider = providers.TailscaleProvider()
        provider.started = True
        with patch.object(providers, "_run") as run:
            provider.stop(keep=True)
        run.assert_not_called()

    def test_crashed_start_does_not_leave_started_set(self):
        provider = providers.TailscaleProvider()
        with patch.object(providers, "tailscale_binary", return_value="/usr/bin/tailscale"), \
             patch.object(providers, "tailscale_self", return_value={"DNSName": "pc.ts.net"}), \
             patch.object(providers, "_run", return_value=Mock(returncode=1, stderr="boom", stdout="")), \
             patch.object(providers, "tailscale_funnel_url", return_value=None):
            with self.assertRaises(providers.ProviderError):
                provider.start(8766)
        self.assertFalse(provider.started)


class TunnelCommandChannelTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def test_request_roundtrip(self):
        written = commands.write_request(self.dir, "tailscale")
        self.assertEqual(written["mode"], "tailscale")
        read = commands.read_request(self.dir)
        self.assertEqual(read["mode"], "tailscale")
        # A request is consumed exactly once, so it cannot fire twice.
        self.assertIsNone(commands.read_request(self.dir))

    def test_expired_request_is_dropped(self):
        commands.write_request(self.dir, "cloudflared", ttl=-1)
        self.assertIsNone(commands.read_request(self.dir))

    def test_corrupt_request_is_ignored(self):
        (self.dir / commands.REQUEST_NAME).write_text("{not json", encoding="utf-8")
        self.assertIsNone(commands.read_request(self.dir))

    def test_status_defaults_to_local_only(self):
        self.assertEqual(commands.read_status(self.dir),
                         {"mode": "none", "url": None, "updated_at": None})

    def test_error_channel_expires(self):
        commands.record_error_file(self.dir, "нет сети", ttl=-1)
        self.assertIsNone(commands.read_error_file(self.dir))
        commands.record_error_file(self.dir, "нет сети")
        self.assertEqual(commands.read_error_file(self.dir)["message"], "нет сети")


class ProcessHelperTests(unittest.TestCase):
    def test_process_options_put_child_in_its_own_group(self):
        with patch.object(process.host, "is_windows", return_value=False):
            self.assertEqual(process.process_options(), {"start_new_session": True})
        with patch.object(process.host, "is_windows", return_value=True), \
             patch.object(process.subprocess, "CREATE_NEW_PROCESS_GROUP", 512, create=True):
            self.assertEqual(process.process_options(), {"creationflags": 512})

    def test_terminate_all_escalates_for_a_stubborn_child(self):
        sigterm = getattr(cli.signal, "SIGTERM", None)
        sigkill = getattr(cli.signal, "SIGKILL", None)
        if sigterm is None or sigkill is None:
            self.skipTest("POSIX signals are not available on this platform")
        proc = Mock()
        proc.poll.return_value = None
        proc.wait.side_effect = subprocess.TimeoutExpired("x", 0.1)
        with patch.object(process.host, "is_windows", return_value=False), \
             patch.object(process, "_posix_signal") as sig:
            process.terminate_all([proc], grace=0.01)
        sent = [call.args[1] for call in sig.call_args_list]
        self.assertIn(sigterm, sent)
        self.assertIn(sigkill, sent)

    def test_dead_children_are_not_signalled(self):
        proc = Mock()
        proc.poll.return_value = 0
        with patch.object(process, "_posix_signal") as sig:
            process.terminate_all([proc], grace=0)
        sig.assert_not_called()


if __name__ == "__main__":
    unittest.main()
