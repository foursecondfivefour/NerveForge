"""The last uncovered branches, one file per surface.

Each of these is either a best-effort cleanup that must not raise, or a
fallback that only runs when the primary answer is missing: a chmod that the
filesystem refuses, a URL that the JSON form of `tailscale funnel status` did
not carry, a scan whose symlink cannot be read back.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge import config_manager as cfg  # noqa: E402
from nerveforge import workspace_manager as ws  # noqa: E402
from nerveforge.config import monitor as monitor_mod  # noqa: E402
from nerveforge.core.jobstore import JobStore  # noqa: E402
from nerveforge.http.routes import commands as commands_routes  # noqa: E402
from nerveforge.services import configs as configs_service  # noqa: E402
from nerveforge.tunnel import providers  # noqa: E402


class MonitorSaveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def snapshot(self):
        snap = monitor_mod.ConfigMonitor(scan_fn=lambda: {}, state_path=self.dir / "state.json")
        snap.snapshot = {"a": {"hash": "x"}}
        snap.last_scan = 1.0
        return snap

    def test_a_chmod_that_fails_does_not_stop_the_save(self):
        """The state file records what the scanner saw; a permission bit the
        filesystem refuses is not a reason to lose that record."""
        snap = self.snapshot()
        with patch.object(monitor_mod.paths, "secure_chmod", side_effect=OSError("no chmod")):
            snap.save()
        self.assertTrue(snap.path.exists())
        saved = json.loads(snap.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["snapshot"], {"a": {"hash": "x"}})

    def test_the_save_is_atomic(self):
        """A reader must never see a half-written state file: the temp file is
        replaced in one step."""
        snap = self.snapshot()
        snap.save()
        leftover = [p.name for p in self.dir.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftover, [])
        saved = json.loads(snap.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["snapshot"], {"a": {"hash": "x"}})


class JobStoreItemsTests(unittest.TestCase):
    def test_items_returns_id_and_job_together(self):
        """`items()` exists so a caller can iterate without holding the lock
        through the body of its own loop."""
        store = JobStore("test")
        store.create("a", {"status": "queued"})
        store.create("b", {"status": "done"})
        items = dict(store.items())
        self.assertEqual(items["a"]["id"], "a")
        self.assertEqual(items["b"]["status"], "done")


class ApproveRouteTests(unittest.TestCase):
    class Handler:
        def __init__(self):
            self.app = MagicMock()
            self.sent = []

        def send_json(self, obj, status=200):
            self.sent.append((obj, status))
            return status

    def test_the_id_is_taken_from_between_the_prefixes(self):
        handler = self.Handler()
        handler.app.approval.approve.return_value = {"id": "c1"}
        commands_routes.post_approve(handler, "/api/commands/c1/approve")
        handler.app.approval.approve.assert_called_once_with("c1")
        self.assertEqual(handler.sent[0][1], 202)

    def test_a_trailing_slash_does_not_leak_into_the_id(self):
        handler = self.Handler()
        commands_routes.post_approve(handler, "/api/commands/c2//approve")
        handler.app.approval.approve.assert_called_once_with("c2")


class ConfigServiceTests(unittest.TestCase):
    def service(self):
        service = MagicMock(spec=configs_service.ConfigService)
        service.monitor = MagicMock()
        return service

    def test_a_scan_is_forwarded(self):
        service = self.service()
        service.monitor.scan.return_value = {"files": 3}
        self.assertEqual(configs_service.ConfigService.scan(service), {"files": 3})

    def test_the_state_is_forwarded(self):
        service = self.service()
        service.monitor.state.return_value = {"drift": []}
        self.assertEqual(configs_service.ConfigService.state(service), {"drift": []})


class TailscaleUrlFallbackTests(unittest.TestCase):
    """Three ways `tailscale funnel status` can answer, in order of trust."""

    def test_a_json_status_with_a_url_wins(self):
        payload = json.dumps({"Web": {"x.ts.net:443": {"Handlers": {"/": {"Proxy": "https://x.ts.net/"}}}}})
        with patch.object(providers, "tailscale_binary", return_value="/usr/bin/tailscale"), \
             patch.object(providers, "_run", return_value=MagicMock(returncode=0, stdout=payload)):
            self.assertEqual(providers.tailscale_funnel_url(), "https://x.ts.net")

    def test_a_plain_status_is_parsed_when_the_json_is_empty(self):
        """Older tailscale versions ignore --json and print the table format."""
        ok = MagicMock(returncode=0, stdout="")
        plain = MagicMock(returncode=0, stdout="https://y.ts.net -> 127.0.0.1:8766")
        with patch.object(providers, "tailscale_binary", return_value="/usr/bin/tailscale"), \
             patch.object(providers, "_run", side_effect=[ok, plain]):
            self.assertEqual(providers.tailscale_funnel_url(), "https://y.ts.net")

    def test_a_failing_command_falls_back_to_the_dns_name(self):
        with patch.object(providers, "tailscale_binary", return_value="/usr/bin/tailscale"), \
             patch.object(providers, "_run", side_effect=OSError("tailscale vanished")), \
             patch.object(providers, "tailscale_self",
                          return_value={"DNSName": "host.tailnet.ts.net."}):
            self.assertEqual(providers.tailscale_funnel_url(), "https://host.tailnet.ts.net")

    def test_no_dns_name_means_no_url(self):
        with patch.object(providers, "tailscale_binary", return_value="/usr/bin/tailscale"), \
             patch.object(providers, "_run", side_effect=subprocess.TimeoutExpired("ts", 10)), \
             patch.object(providers, "tailscale_self", return_value=None):
            self.assertIsNone(providers.tailscale_funnel_url())

    def test_no_binary_means_no_url(self):
        with patch.object(providers, "tailscale_binary", return_value=None):
            self.assertIsNone(providers.tailscale_funnel_url())

    def test_urls_are_found_at_any_depth_of_the_json(self):
        payload = {"a": [{"b": {"c": "https://deep.ts.net/"}}]}
        found = list(providers._iter_urls(payload))
        self.assertEqual(found, ["https://deep.ts.net"])


class WorkspaceBackupGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_a_backup_directory_that_is_a_reparse_point_is_refused(self):
        (self.root / "file.txt").write_text("x", encoding="utf-8")
        backups = self.root / "backups"
        backups.mkdir()
        seen = {"n": 0}

        def is_link(path):
            # The workspace root is checked first (it is real); the backup
            # directory is the one modelled as a junction.
            seen["n"] += 1
            return Path(path) == backups

        with patch.object(ws, "ensure_root", return_value=self.root), \
             patch.object(ws, "BACKUP_ROOT", backups), \
             patch.object(ws, "_is_link_or_reparse", is_link):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.write_file("file.txt", "y")
        self.assertIn("резервных копий", str(caught.exception))

    def test_a_failed_write_that_cannot_unlink_still_raises_the_reason(self):
        """Cleanup is best effort; the write failure is what the caller needs."""
        (self.root / "file.txt").write_text("x", encoding="utf-8")

        def failing_fdopen(fd, mode):
            os.close(fd)
            raise OSError("no space")

        with patch.object(ws, "ensure_root", return_value=self.root), \
             patch.object(ws, "BACKUP_ROOT", self.root / "backups"), \
             patch.object(ws.os, "fdopen", failing_fdopen), \
             patch.object(Path, "unlink", side_effect=OSError("busy")):
            with self.assertRaises(OSError) as caught:
                ws.write_file("file.txt", "y")
        self.assertIn("no space", str(caught.exception))


class ConfigManagerLeftoversTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_a_unit_is_refused_in_an_autostart_root(self):
        """The two suffixes are not interchangeable: `.service` belongs to the
        systemd roots and `.desktop` to the autostart ones."""
        with patch.object(cfg, "roots", return_value=[(self.root, "autostart-user")]), \
             patch.object(cfg.host, "is_windows", return_value=False):
            with self.assertRaises(cfg.ConfigError) as caught:
                cfg.allowed_config_path(str(self.root / "app.service"), for_edit=True)
        self.assertIn("drop-in", str(caught.exception))

    def test_an_unreadable_symlink_is_reported_as_a_reparse_point(self):
        """A junction whose target cannot be read back is still excluded from
        the snapshot; the label is less specific but the exclusion stands."""
        snapshot = {}
        with patch.object(cfg, "roots", return_value=[(self.root, "systemd-system")]), \
             patch.object(cfg.host, "is_windows", return_value=False), \
             patch.object(cfg, "_is_reparse_or_symlink", return_value=True), \
             patch.object(cfg.os, "readlink", side_effect=OSError("cannot read")):
            link = self.root / "app.service"
            link.write_text("[Unit]\n", encoding="utf-8")
            snapshot = cfg.scan_snapshot()
        key = str(self.root / "app.service")
        self.assertIn(key, snapshot)
        self.assertEqual(snapshot[key]["hash"], "reparse-point")
        self.assertEqual(snapshot[key]["kind"], "symlink")


if __name__ == "__main__":
    unittest.main()
