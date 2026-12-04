"""Upload headers, the tunnel's cross-process files, and manager failover.

Three small surfaces with one thing in common: they are all about what one
process tells another. The upload name arrives in a header or a query string,
the tunnel's state arrives in a file, and the manager's job is to survive a
provider that refuses to start.
"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge.http.routes import public_upload as pu  # noqa: E402
from nerveforge.tunnel import commands as tcmd  # noqa: E402
from nerveforge.tunnel import manager as tman  # noqa: E402
from nerveforge.tunnel.providers import ProviderError  # noqa: E402


class FakeHandler:
    def __init__(self, headers=None, path="/api/public/media"):
        self.headers = headers or {}
        self.path = path


class FilenameTests(unittest.TestCase):
    def test_the_plain_header_is_used(self):
        handler = FakeHandler({"X-Filename": "notes.txt"})
        self.assertEqual(pu.filename_from_headers(handler), "notes.txt")

    def test_the_alternative_header_is_accepted(self):
        handler = FakeHandler({"X-NerveForge-Filename": "notes.txt"})
        self.assertEqual(pu.filename_from_headers(handler), "notes.txt")

    def test_utf8_bytes_in_a_header_are_recovered(self):
        """http.server decodes header bytes as latin-1, so a client that sends
        UTF-8 arrives as mojibake unless it is re-decoded."""
        raw = "отчёт.pdf".encode().decode("latin-1")
        handler = FakeHandler({"X-Filename": raw})
        self.assertEqual(pu.filename_from_headers(handler), "отчёт.pdf")

    def test_a_percent_encoded_header_is_decoded(self):
        handler = FakeHandler({"X-Filename": "my%20file.txt"})
        self.assertEqual(pu.filename_from_headers(handler), "my file.txt")

    def test_the_query_parameter_is_the_fallback(self):
        handler = FakeHandler(path="/api/public/media?filename=from-query.txt")
        self.assertEqual(pu.filename_from_headers(handler), "from-query.txt")

    def test_a_percent_encoded_query_name_is_decoded(self):
        handler = FakeHandler(path="/api/public/media?filename=my%20file.txt")
        self.assertEqual(pu.filename_from_headers(handler), "my file.txt")

    def test_no_name_anywhere_is_empty(self):
        self.assertEqual(pu.filename_from_headers(FakeHandler()), "")

    def test_the_header_wins_over_the_query(self):
        handler = FakeHandler({"X-Filename": "header.txt"}, "/x?filename=query.txt")
        self.assertEqual(pu.filename_from_headers(handler), "header.txt")

    def test_undecodable_bytes_keep_the_original_string(self):
        """A latin-1 name that is not valid UTF-8 must not raise; the string is
        returned as decoded by the server and validation rejects it later."""
        handler = FakeHandler({"X-Filename": "caf\xe9.txt"})
        self.assertEqual(pu.filename_from_headers(handler), "café.txt")


class StreamErrorTests(unittest.TestCase):
    def handler(self, **attributes):
        handler = MagicMock()
        # A .png, because the streaming path uses the media allowlist.
        handler.headers = {"Content-Length": "10", "X-Filename": "a.png"}
        handler.path = "/api/public/media"
        for name, value in attributes.items():
            setattr(handler, name, value)
        return handler

    def test_an_api_error_is_mapped_to_its_status(self):
        from nerveforge.core.errors import BadRequest
        handler = self.handler()
        with patch.object(pu, "receive_stream", side_effect=BadRequest("bad name")):
            pu.post_stream(handler, "/api/public/media")
        args, kwargs = handler.send_public_json.call_args
        self.assertEqual(args[1], 400)
        self.assertIn("bad name", args[0]["error"])

    def test_an_os_error_is_a_500_with_the_reason(self):
        handler = self.handler()
        error = OSError(28, "No space left on device")
        with patch.object(pu, "receive_stream", side_effect=error):
            pu.post_stream(handler, "/api/public/media")
        args, _kwargs = handler.send_public_json.call_args
        self.assertEqual(args[1], 500)
        self.assertIn("No space left", args[0]["error"])

    def test_an_unknown_endpoint_is_a_bad_request(self):
        """Reachable only through a routing mistake, but it must be a 400 and
        not a KeyError in the log."""
        handler = self.handler()
        with patch.object(pu, "STREAM_PATHS", {}):
            with self.assertRaises(Exception) as caught:
                pu.post_stream(handler, "/api/public/media")
        self.assertIn("unknown upload endpoint", str(caught.exception))

    def test_a_successful_upload_is_a_201(self):
        handler = self.handler()
        with patch.object(pu, "receive_stream", return_value={"ok": True}):
            pu.post_stream(handler, "/api/public/media")
        args, _kwargs = handler.send_public_json.call_args
        self.assertEqual(args[1], 201)

    def test_a_missing_content_length_is_refused(self):
        handler = self.handler()
        handler.headers = {"X-Filename": "a.png"}
        with self.assertRaises(Exception) as caught:
            pu.receive_stream(handler, "media")
        self.assertIn("Content-Length", str(caught.exception))

    def test_a_disallowed_extension_never_reaches_the_disk(self):
        handler = self.handler()
        handler.headers = {"Content-Length": "10", "X-Filename": "a.txt"}
        with self.assertRaises(Exception) as caught:
            pu.receive_stream(handler, "media")
        self.assertIn("Unsupported extension", str(caught.exception))

    def test_a_json_upload_takes_the_legacy_path(self):
        """`/api/public/scripts` predates streaming and is still called with
        JSON, so the same handler must detect and route that."""
        handler = self.handler()
        handler.headers = {"Content-Type": "application/json"}  # no X-Filename
        handler.path = "/api/public/scripts"
        with patch.object(pu, "is_json_request", return_value=True), \
             patch.object(pu, "post_public_json") as legacy, \
             patch.object(pu, "receive_stream") as stream:
            pu.post_stream(handler, "/api/public/scripts")
        legacy.assert_called_once()
        stream.assert_not_called()


class StatusFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_a_missing_status_file_reads_as_none(self):
        self.assertEqual(tcmd.read_status(self.dir)["mode"], "none")

    def test_a_written_status_round_trips(self):
        manager = tman.TunnelManager()
        manager.data_dir = self.dir
        manager.mode, manager.url = "cloudflared", "https://x.trycloudflare.com"
        manager.write_status()
        status = tcmd.read_status(self.dir)
        self.assertEqual(status["mode"], "cloudflared")
        self.assertEqual(status["url"], "https://x.trycloudflare.com")

    def test_a_corrupt_status_file_reads_as_none(self):
        (self.dir / tcmd.STATUS_NAME).write_text("{oops", encoding="utf-8")
        self.assertEqual(tcmd.read_status(self.dir)["mode"], "none")

    def test_a_request_is_consumed_once(self):
        tcmd.write_request(self.dir, "none")
        self.assertEqual(tcmd.read_request(self.dir)["mode"], "none")
        self.assertIsNone(tcmd.read_request(self.dir))

    def test_an_expired_request_is_dropped(self):
        tcmd.write_request(self.dir, "cloudflared", ttl=-1)
        self.assertIsNone(tcmd.read_request(self.dir))

    def test_a_request_without_a_mode_is_dropped(self):
        target = tcmd.request_path(self.dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"expires_at": time.time() + 60}), encoding="utf-8")
        self.assertIsNone(tcmd.read_request(self.dir))

    def test_a_non_dict_request_is_dropped(self):
        target = tcmd.request_path(self.dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(["not", "a", "dict"]), encoding="utf-8")
        self.assertIsNone(tcmd.read_request(self.dir))

    def test_an_unreadable_request_is_not_fatal(self):
        """A file that vanished between stat and read is a normal race."""
        tcmd.write_request(self.dir, "none")
        with patch.object(Path, "read_text", side_effect=OSError("gone")):
            self.assertIsNone(tcmd.read_request(self.dir))

    def test_an_error_file_expires(self):
        tcmd.record_error_file(self.dir, "boom", ttl=-1)
        self.assertIsNone(tcmd.read_error_file(self.dir))
        self.assertFalse((self.dir / tcmd.ERROR_NAME).exists())

    def test_an_error_file_is_readable_while_fresh(self):
        tcmd.record_error_file(self.dir, "boom")
        self.assertEqual(tcmd.read_error_file(self.dir)["message"], "boom")

    def test_an_unwritable_error_file_is_swallowed(self):
        """Recording the error must never be the thing that crashes the CLI."""
        with patch.object(Path, "write_text", side_effect=OSError("read-only")):
            tcmd.record_error_file(self.dir, "boom")  # must not raise


class TunnelCommandsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_the_status_reports_a_pending_switch(self):
        commands = tcmd.TunnelCommands(self.dir)
        self.assertFalse(commands.status()["pending"])
        commands.request("none")
        self.assertTrue(commands.status()["pending"])

    def test_a_request_says_a_process_will_apply_it(self):
        body = tcmd.TunnelCommands(self.dir).request("tailscale")
        self.assertTrue(body["ok"])
        self.assertFalse(body["applied"])
        self.assertEqual(body["requested"], "tailscale")

    def test_an_error_is_remembered_and_counted(self):
        commands = tcmd.TunnelCommands(self.dir)
        commands.record_error("first")
        commands.record_error("second")
        body = commands.errors()
        self.assertEqual(body["count"], 2)
        self.assertEqual(body["last"]["message"], "second")

    def test_an_error_from_the_file_is_shown_too(self):
        """The CLI and the bridge are different processes: the message has to
        travel through the file when no error was recorded in this one."""
        tcmd.record_error_file(self.dir, "from the tunnel process")
        body = tcmd.TunnelCommands(self.dir).errors()
        self.assertIn("from the tunnel process", body["last"]["message"])

    def test_the_default_directory_is_the_data_dir(self):
        commands = tcmd.TunnelCommands()
        with patch("nerveforge.paths.data_dir", return_value=self.dir):
            self.assertEqual(commands._dir(), self.dir)


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.manager = tman.TunnelManager()
        self.manager.data_dir = Path(self.tmp.name)
        self.manager._cloudflared = MagicMock()
        self.manager._tailscale = MagicMock()

    def test_an_unknown_mode_is_refused(self):
        with self.assertRaises(ProviderError):
            self.manager.start("socat", 8080)

    def test_a_status_write_failure_is_not_fatal(self):
        with patch.object(Path, "write_text", side_effect=OSError("read-only")):
            self.manager.write_status()  # must not raise

    def test_the_status_is_owner_only_on_posix(self):
        import stat
        self.manager.write_status()
        if os.name == "nt":
            self.skipTest("POSIX permission bits")
        self.assertEqual(stat.S_IMODE(self.manager.status_path.stat().st_mode), 0o600)

    def test_starting_cloudflared_publishes_the_url(self):
        self.manager._cloudflared.start.return_value = "https://x.trycloudflare.com"
        url = self.manager.start("cloudflared", 8080)
        self.assertEqual(url, "https://x.trycloudflare.com")
        self.assertEqual(self.manager.read_status()["mode"], "cloudflared")

    def test_starting_none_stops_everything(self):
        self.manager.start("none", 8080)
        self.assertEqual(self.manager.mode, "none")
        self.assertIsNone(self.manager.url)
        self.manager._cloudflared.stop.assert_called()

    def test_a_switch_to_a_failing_provider_stays_local(self):
        """The process must stay usable: a dead tunnel is not a dead bridge."""
        self.manager._cloudflared.start.side_effect = ProviderError("no binary")
        with self.assertRaises(ProviderError):
            self.manager.switch("cloudflared", 8080)
        self.assertEqual(self.manager.mode, "none")
        self.assertEqual(self.manager.read_status()["mode"], "none")

    def test_an_unknown_switch_mode_is_refused_before_anything_stops(self):
        with self.assertRaises(ProviderError) as caught:
            self.manager.switch("socat", 8080)
        self.assertIn("cloudflared", str(caught.exception))
        self.manager._cloudflared.stop.assert_not_called()

    def test_a_successful_switch_reports_the_mode_in_effect(self):
        self.manager._tailscale.start.return_value = "https://t.ts.net"
        mode, url = self.manager.switch("tailscale", 8080)
        self.assertEqual(mode, "tailscale")
        self.assertEqual(url, "https://t.ts.net")

    def test_stop_is_safe_twice(self):
        self.manager.stop()
        self.manager.stop()
        self.assertEqual(self.manager.mode, "none")

    def test_shutdown_leaves_a_none_status_behind(self):
        self.manager._cloudflared.start.return_value = "https://x.trycloudflare.com"
        self.manager.start("cloudflared", 8080)
        self.manager.shutdown()
        self.assertEqual(self.manager.read_status()["mode"], "none")

    def test_shutdown_forwards_keep_funnel(self):
        self.manager.shutdown(keep_funnel=True)
        self.manager._tailscale.stop.assert_called_with(keep=True)

    def test_a_dead_cloudflared_child_is_reported_unhealthy(self):
        proc = MagicMock()
        proc.poll.return_value = 1
        self.manager._cloudflared.proc = proc
        self.manager.mode = "cloudflared"
        self.assertIn("cloudflared", self.manager.unhealthy_reason())

    def test_a_live_cloudflared_child_is_healthy(self):
        proc = MagicMock()
        proc.poll.return_value = None
        self.manager._cloudflared.proc = proc
        self.manager.mode = "cloudflared"
        self.assertIsNone(self.manager.unhealthy_reason())

    def test_a_local_only_manager_is_healthy(self):
        self.manager.mode = "none"
        self.assertIsNone(self.manager.unhealthy_reason())


class ModeChoiceTests(unittest.TestCase):
    def test_auto_prefers_cloudflared(self):
        with patch.object(tman.CloudflaredProvider, "available", return_value=True):
            self.assertEqual(tman.choose_mode("auto"), "cloudflared")

    def test_auto_falls_back_to_a_logged_in_tailscale(self):
        with patch.object(tman.CloudflaredProvider, "available", return_value=False), \
             patch.object(tman, "tailscale_binary", return_value="/usr/bin/tailscale"), \
             patch.object(tman, "tailscale_self", return_value={"DNSName": "x"}):
            self.assertEqual(tman.choose_mode("auto"), "tailscale")

    def test_auto_with_nothing_available_is_local(self):
        with patch.object(tman.CloudflaredProvider, "available", return_value=False), \
             patch.object(tman, "tailscale_binary", return_value=None):
            self.assertEqual(tman.choose_mode("auto"), "none")

    def test_an_explicit_mode_is_returned_as_is(self):
        for mode in ("none", "tailscale", "cloudflared"):
            self.assertEqual(tman.choose_mode(mode), mode)


if __name__ == "__main__":
    unittest.main()
