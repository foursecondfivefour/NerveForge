"""Tunnel providers: URL discovery, start failure modes, and stop safety.

None of this touches a real network or a real `cloudflared`/`tailscale`; the
subprocess layer is the seam. That seam is where the interesting behaviour
lives anyway: providers must fail with a readable message instead of hanging,
and `stop` must be safe to call after a failed start.
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge.tunnel import providers  # noqa: E402


class EmptyStdout:
    """A stream that is already at EOF; `_stream` runs in a thread."""

    def readline(self):
        return ""

    def close(self):
        pass


def completed(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=["x"], returncode=returncode,
                                       stdout=stdout, stderr=stderr)


class CloudflaredDiscoveryTests(unittest.TestCase):
    def test_binary_prefers_plain_name_and_falls_back_to_exe(self):
        with patch.object(providers.shutil, "which", side_effect=lambda n: None):
            self.assertIsNone(providers.CloudflaredProvider.binary())
        with patch.object(providers.shutil, "which",
                          side_effect=lambda n: "/bin/cloudflared.exe" if ".exe" in n else None):
            self.assertEqual(providers.CloudflaredProvider.binary(), "/bin/cloudflared.exe")

    def test_available_follows_the_binary(self):
        with patch.object(providers.shutil, "which", return_value=None):
            self.assertFalse(providers.CloudflaredProvider.available())
        with patch.object(providers.shutil, "which", return_value="/bin/cloudflared"):
            self.assertTrue(providers.CloudflaredProvider.available())

    def test_a_missing_binary_is_a_readable_error(self):
        provider = providers.CloudflaredProvider()
        with patch.object(providers.shutil, "which", return_value=None):
            with self.assertRaises(providers.ProviderError) as caught:
                provider.start(8080)
        self.assertIn("PATH", str(caught.exception))
        self.assertIsNone(provider.proc)


class CloudflaredStreamTests(unittest.TestCase):
    """`_stream` is a thread body, so drive it directly with a fake stream."""

    def stream(self, lines):
        provider = providers.CloudflaredProvider()
        queue = [line + "\n" for line in lines] + [""]

        class FakeStdout:
            def readline(self):
                return queue.pop(0) if queue else ""

            def close(self):
                pass

        proc = MagicMock()
        proc.stdout = FakeStdout()
        provider._stream(proc)
        return provider

    def test_the_url_is_picked_up_after_the_creation_line(self):
        provider = self.stream([
            "INF Requesting new quick Tunnel on trycloudflare.com...",
            "INF https://early-forbidden.trycloudflare.com (already)",
            "INF |  Your quick Tunnel has been created! Visit it at (it may take",
            "INF |  https://named-tunnel.trycloudflare.com",
        ])
        self.assertEqual(provider.url, "https://named-tunnel.trycloudflare.com")
        self.assertTrue(provider._ready.is_set())

    def test_a_url_before_the_creation_line_is_ignored(self):
        provider = self.stream(["INF https://too-early.trycloudflare.com"])
        self.assertIsNone(provider.url)
        self.assertFalse(provider._ready.is_set())

    def test_the_api_endpoint_is_never_taken_as_the_tunnel(self):
        """403 bodies mention api.trycloudflare.com; that is not a tunnel."""
        provider = self.stream([
            "ERR Your quick Tunnel has been created, but ...",
            "ERR failed to request: https://api.trycloudflare.com/tunnel",
        ])
        self.assertIsNone(provider.url)

    def test_a_closed_stdout_ends_the_stream_quietly(self):
        provider = providers.CloudflaredProvider()
        proc = MagicMock()
        proc.stdout = None
        provider._stream(proc)
        self.assertIsNone(provider.url)

    def test_stop_resets_everything(self):
        provider = providers.CloudflaredProvider()
        provider.url = "https://leftover.trycloudflare.com"
        provider._ready.set()
        with patch.object(providers, "terminate_process_tree") as terminate:
            provider.stop()
        terminate.assert_not_called()
        self.assertIsNone(provider.url)
        self.assertFalse(provider._ready.is_set())

    def test_stop_terminates_a_live_child(self):
        provider = providers.CloudflaredProvider()
        proc = MagicMock()
        provider.proc = proc
        with patch.object(providers, "terminate_process_tree") as terminate:
            provider.stop()
        terminate.assert_called_once_with(proc)
        self.assertIsNone(provider.proc)


class CloudflaredStartTests(unittest.TestCase):
    def test_a_child_that_exits_immediately_is_reported(self):
        provider = providers.CloudflaredProvider()
        fake = MagicMock()
        fake.poll.return_value = 1
        fake.stdout = EmptyStdout()
        with patch.object(providers.shutil, "which", return_value="/bin/cloudflared"), \
             patch.object(providers.subprocess, "Popen", return_value=fake):
            with self.assertRaises(providers.ProviderError) as caught:
                provider.start(8080)
        self.assertIn("завершился", str(caught.exception))

    def test_a_timeout_stops_the_child_before_raising(self):
        provider = providers.CloudflaredProvider()
        fake = MagicMock()
        fake.poll.return_value = None
        fake.stdout = EmptyStdout()
        with patch.object(providers.shutil, "which", return_value="/bin/cloudflared"), \
             patch.object(providers.subprocess, "Popen", return_value=fake), \
             patch.object(providers, "CLOUDFLARED_TIMEOUT", 0.0), \
             patch.object(providers.CloudflaredProvider, "stop") as stop:
            with self.assertRaises(providers.ProviderError) as caught:
                provider.start(8080)
        stop.assert_called_once()
        self.assertIn("не создан", str(caught.exception))

    def test_ready_without_a_url_still_fails(self):
        provider = providers.CloudflaredProvider()
        fake = MagicMock()
        fake.stdout = EmptyStdout()
        with patch.object(providers.shutil, "which", return_value="/bin/cloudflared"), \
             patch.object(providers.subprocess, "Popen", return_value=fake), \
             patch.object(providers.CloudflaredProvider, "_stream", lambda self, p: self._ready.set()), \
             patch.object(providers.CloudflaredProvider, "stop") as stop:
            with self.assertRaises(providers.ProviderError) as caught:
                provider.start(8080)
        stop.assert_called_once()
        self.assertIn("не сообщил", str(caught.exception))

    def test_a_successful_start_returns_the_url(self):
        provider = providers.CloudflaredProvider()
        fake = MagicMock()
        fake.stdout = EmptyStdout()

        def fake_stream(self, proc):
            self.url = "https://live.trycloudflare.com"
            self._ready.set()

        with patch.object(providers.shutil, "which", return_value="/bin/cloudflared"), \
             patch.object(providers.subprocess, "Popen", return_value=fake), \
             patch.object(providers.CloudflaredProvider, "_stream", fake_stream):
            self.assertEqual(provider.start(8080), "https://live.trycloudflare.com")

    def test_the_child_is_pointed_at_the_local_port(self):
        provider = providers.CloudflaredProvider()
        fake = MagicMock()
        fake.stdout = EmptyStdout()
        seen = {}

        def fake_stream(self, proc):
            self._ready.set()

        def fake_popen(argv, **kwargs):
            seen["argv"] = argv
            seen["kwargs"] = kwargs
            return fake

        with patch.object(providers.shutil, "which", return_value="/bin/cloudflared"), \
             patch.object(providers.subprocess, "Popen", side_effect=fake_popen), \
             patch.object(providers.CloudflaredProvider, "_stream", fake_stream):
            with self.assertRaises(providers.ProviderError):
                provider.start(1234)
        self.assertIn("http://127.0.0.1:1234", seen["argv"])


class TailscaleHelperTests(unittest.TestCase):
    def test_no_binary_means_no_identity(self):
        with patch.object(providers.shutil, "which", return_value=None):
            self.assertIsNone(providers.tailscale_self())
            self.assertIsNone(providers.tailscale_funnel_url())

    def test_a_failed_status_command_is_not_an_identity(self):
        with patch.object(providers.shutil, "which", return_value="/bin/tailscale"), \
             patch.object(providers, "_run", return_value=completed(1)):
            self.assertIsNone(providers.tailscale_self())

    def test_garbage_json_is_not_an_identity(self):
        with patch.object(providers.shutil, "which", return_value="/bin/tailscale"), \
             patch.object(providers, "_run", return_value=completed(0, "not json")):
            self.assertIsNone(providers.tailscale_self())

    def test_a_timeout_is_not_an_identity(self):
        with patch.object(providers.shutil, "which", return_value="/bin/tailscale"), \
             patch.object(providers, "_run", side_effect=subprocess.TimeoutExpired("x", 1)):
            self.assertIsNone(providers.tailscale_self())

    def test_self_is_returned_when_present(self):
        payload = json.dumps({"Self": {"DNSName": "box.tail1234.ts.net."}})
        with patch.object(providers.shutil, "which", return_value="/bin/tailscale"), \
             patch.object(providers, "_run", return_value=completed(0, payload)):
            self.assertEqual(providers.tailscale_self()["DNSName"], "box.tail1234.ts.net.")

    def test_urls_are_found_anywhere_in_the_structure(self):
        found = list(providers._iter_urls({
            "Web": {"a": {"URL": "https://one.tail1234.ts.net/"}},
            "AllowFunnel": ["https://two.tail1234.ts.net"],
            "plain": "nothing here",
        }))
        self.assertEqual(found, ["https://one.tail1234.ts.net", "https://two.tail1234.ts.net"])

    def test_a_string_without_a_url_yields_nothing(self):
        self.assertEqual(list(providers._iter_urls("no hostname at all")), [])

    def test_funnel_status_json_is_preferred(self):
        payload = json.dumps({"Web": {"x": {"URL": "https://funnel.tail1234.ts.net"}}})
        with patch.object(providers.shutil, "which", return_value="/bin/tailscale"), \
             patch.object(providers, "_run", return_value=completed(0, payload)) as run:
            self.assertEqual(providers.tailscale_funnel_url(), "https://funnel.tail1234.ts.net")
        self.assertEqual(run.call_count, 1)

    def test_plain_output_is_the_fallback(self):
        def fake_run(argv, timeout=20):
            if "--json" in argv:
                return completed(1, "")
            return completed(0, "https://plain.tail1234.ts.net (Funnel on)")

        with patch.object(providers.shutil, "which", return_value="/bin/tailscale"), \
             patch.object(providers, "_run", side_effect=fake_run):
            self.assertEqual(providers.tailscale_funnel_url(), "https://plain.tail1234.ts.net")

    def test_the_dns_name_is_the_last_resort(self):
        def fake_run(argv, timeout=20):
            if argv[1] == "funnel":
                return completed(1, "")
            return completed(0, json.dumps({"Self": {"DNSName": "box.tail1234.ts.net."}}))

        with patch.object(providers.shutil, "which", return_value="/bin/tailscale"), \
             patch.object(providers, "_run", side_effect=fake_run):
            self.assertEqual(providers.tailscale_funnel_url(), "https://box.tail1234.ts.net")

    def test_no_url_anywhere_is_none(self):
        with patch.object(providers.shutil, "which", return_value="/bin/tailscale"), \
             patch.object(providers, "_run", return_value=completed(0, "")), \
             patch.object(providers, "tailscale_self", return_value=None):
            self.assertIsNone(providers.tailscale_funnel_url())


class TailscaleProviderTests(unittest.TestCase):
    def test_a_missing_binary_is_a_readable_error(self):
        provider = providers.TailscaleProvider()
        with patch.object(providers.shutil, "which", return_value=None):
            with self.assertRaises(providers.ProviderError) as caught:
                provider.start(8080)
        self.assertIn("PATH", str(caught.exception))
        self.assertFalse(provider.started)

    def test_an_unauthorised_node_is_told_to_run_up(self):
        provider = providers.TailscaleProvider()
        with patch.object(providers.shutil, "which", return_value="/bin/tailscale"), \
             patch.object(providers, "tailscale_self", return_value=None):
            with self.assertRaises(providers.ProviderError) as caught:
                provider.start(8080)
        self.assertIn("tailscale up", str(caught.exception))
        self.assertFalse(provider.started)

    def test_a_refused_funnel_carries_the_cli_message(self):
        provider = providers.TailscaleProvider()
        with patch.object(providers.shutil, "which", return_value="/bin/tailscale"), \
             patch.object(providers, "tailscale_self", return_value={"DNSName": "x"}), \
             patch.object(providers, "_run",
                          return_value=completed(1, stderr="funnel not enabled for this tailnet")):
            with self.assertRaises(providers.ProviderError) as caught:
                provider.start(8080)
        self.assertIn("funnel not enabled", str(caught.exception))
        self.assertFalse(provider.started)

    def test_a_url_is_returned_once_it_appears(self):
        provider = providers.TailscaleProvider()
        with patch.object(providers.shutil, "which", return_value="/bin/tailscale"), \
             patch.object(providers, "tailscale_self", return_value={"DNSName": "x"}), \
             patch.object(providers, "_run", return_value=completed(0)), \
             patch.object(providers, "tailscale_funnel_url",
                          return_value="https://funnel.tail1234.ts.net"):
            self.assertEqual(provider.start(8080), "https://funnel.tail1234.ts.net")
        self.assertTrue(provider.started)

    @staticmethod
    def fake_clock():
        """A clock that runs fast: every read jumps a second, sleeps are free.

        A frozen clock would spin forever in the wait-for-URL loop, so it has to
        advance — the point is to skip the wait, not to stop time.
        """
        import itertools
        import types
        ticks = itertools.count(0)
        return types.SimpleNamespace(monotonic=lambda: next(ticks) * 1.0, sleep=lambda s: None)

    def test_a_funnel_without_a_url_is_reset_and_reported(self):
        """`--bg` leaves a Funnel running; a failed start must not leak one."""
        provider = providers.TailscaleProvider()
        with patch.object(providers.shutil, "which", return_value="/bin/tailscale"), \
             patch.object(providers, "tailscale_self", return_value={"DNSName": "x"}), \
             patch.object(providers, "_run", return_value=completed(0)), \
             patch.object(providers, "tailscale_funnel_url", return_value=None), \
             patch.object(providers, "time", self.fake_clock()), \
             patch.object(providers.TailscaleProvider, "stop") as stop:
            with self.assertRaises(providers.ProviderError) as caught:
                provider.start(8080)
        stop.assert_called_once()
        self.assertIn("URL", str(caught.exception))

    def test_stop_before_start_does_nothing(self):
        provider = providers.TailscaleProvider()
        with patch.object(providers, "_run") as run:
            provider.stop()
        run.assert_not_called()

    def test_stop_resets_the_funnel(self):
        provider = providers.TailscaleProvider()
        provider.started = True
        provider.url = "https://funnel.tail1234.ts.net"
        with patch.object(providers.shutil, "which", return_value="/bin/tailscale"), \
             patch.object(providers, "_run") as run:
            provider.stop()
        self.assertEqual(run.call_args[0][0][-1], "reset")
        self.assertFalse(provider.started)
        self.assertIsNone(provider.url)

    def test_keep_leaves_the_funnel_alone_but_forgets_it(self):
        provider = providers.TailscaleProvider()
        provider.started = True
        provider.url = "https://funnel.tail1234.ts.net"
        with patch.object(providers, "_run") as run:
            provider.stop(keep=True)
        run.assert_not_called()
        self.assertFalse(provider.started)
        self.assertIsNone(provider.url)

    def test_stop_swallows_a_failing_reset(self):
        provider = providers.TailscaleProvider()
        provider.started = True
        with patch.object(providers.shutil, "which", return_value="/bin/tailscale"), \
             patch.object(providers, "_run", side_effect=subprocess.TimeoutExpired("x", 15)):
            provider.stop()
        self.assertFalse(provider.started)

    def test_stop_without_a_binary_is_quiet(self):
        provider = providers.TailscaleProvider()
        provider.started = True
        with patch.object(providers.shutil, "which", return_value=None), \
             patch.object(providers, "_run") as run:
            provider.stop()
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
