"""Config drift monitoring and shell discovery.

The monitor answers one question — did a unit file change since last time? —
and its value is entirely in the diffing: an unchanged file must produce no
event, a new one "added", a deleted one "removed". Discovery is the other half
of the same portability story: which shells a host actually has.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# The monitor's own module is imported first: `platform_support` pulls in the
# `config` package, which re-exports ConfigMonitor and would be half-built.
from nerveforge import platform_support as host  # noqa: E402
from nerveforge.config import monitor as mon  # noqa: E402


class ImportOrderTests(unittest.TestCase):
    """`import nerveforge.config` used to fail outright.

    `config_manager` re-exports ConfigMonitor at its end, and `monitor.py`
    imported `config_manager` at its top — so whichever was imported first won
    and the other got a half-built module. Each entry point is now imported in
    a fresh interpreter, because within one process the cache hides the order.
    """

    def import_in_a_fresh_interpreter(self, module):
        import subprocess
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            [sys.executable, "-c", f"import {module}; print('ok')"],
            capture_output=True, text=True, timeout=60,
            cwd=str(root), env={**__import__("os").environ, "PYTHONPATH": "src"},
        )
        return result.returncode, result.stdout.strip(), result.stderr.strip()

    def test_every_entry_point_imports_first(self):
        for module in ("nerveforge.config", "nerveforge.config.monitor",
                       "nerveforge.config_manager", "nerveforge.bridge",
                       "nerveforge.platform_support"):
            with self.subTest(module=module):
                code, out, err = self.import_in_a_fresh_interpreter(module)
                self.assertEqual(code, 0, f"{module} failed: {err.splitlines()[-1:]}")
                self.assertEqual(out, "ok")

    def test_the_compatibility_re_export_still_works(self):
        from nerveforge import config_manager
        self.assertIs(config_manager.ConfigMonitor, mon.ConfigMonitor)

    def test_the_default_scan_is_the_real_snapshot(self):
        """The lazy import must resolve to the actual scanner, not a stub."""
        with patch("nerveforge.config_manager.scan_snapshot", return_value={"a": 1})                 as scan_snapshot:
            self.assertEqual(mon._default_scan(), {"a": 1})
        scan_snapshot.assert_called_once()


class MonitorCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state_path = Path(self.tmp.name) / "state.json"

    def monitor(self, scan_fn=None):
        return mon.ConfigMonitor(scan_fn=scan_fn or (lambda: {}), state_path=self.state_path)


class BaselineTests(MonitorCase):
    def test_the_first_scan_creates_a_baseline_without_events(self):
        result = self.monitor(lambda: {"a": {"hash": "1"}}).scan()
        self.assertTrue(result["baseline_created"])
        self.assertEqual(result["files"], 1)
        self.assertEqual(result["events"], [])

    def test_the_baseline_is_persisted_immediately(self):
        """A baseline that only exists in memory would be rebuilt on restart
        and the drift between the two runs would be lost."""
        monitor = self.monitor(lambda: {"a": {"hash": "1"}})
        monitor.scan()
        self.assertTrue(self.state_path.exists())
        stored = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertIn("a", stored["snapshot"])

    def test_a_second_scan_with_no_changes_is_silent(self):
        monitor = self.monitor(lambda: {"a": {"hash": "1"}})
        monitor.scan()
        result = monitor.scan()
        self.assertFalse(result["baseline_created"])
        self.assertEqual(result["events"], [])


class DriftTests(MonitorCase):
    def test_a_changed_hash_is_one_event(self):
        snapshots = [{"a": {"hash": "1"}}, {"a": {"hash": "2"}}]
        monitor = self.monitor(lambda: snapshots.pop(0))
        monitor.scan()
        event = monitor.scan()["events"][0]
        self.assertEqual(event["change"], "changed")
        self.assertEqual(event["path"], "a")

    def test_a_new_file_is_added(self):
        snapshots = [{"a": {"hash": "1"}}, {"a": {"hash": "1"}, "b": {"hash": "2"}}]
        monitor = self.monitor(lambda: snapshots.pop(0))
        monitor.scan()
        event = monitor.scan()["events"][0]
        self.assertEqual(event["change"], "added")
        self.assertEqual(event["path"], "b")

    def test_a_vanished_file_is_removed(self):
        snapshots = [{"a": {"hash": "1"}, "b": {"hash": "2"}}, {"a": {"hash": "1"}}]
        monitor = self.monitor(lambda: snapshots.pop(0))
        monitor.scan()
        event = monitor.scan()["events"][0]
        self.assertEqual(event["change"], "removed")

    def test_events_are_ordered_by_path(self):
        snapshots = [{"a": {"hash": "1"}, "z": {"hash": "1"}},
                     {"a": {"hash": "2"}, "z": {"hash": "2"}}]
        monitor = self.monitor(lambda: snapshots.pop(0))
        monitor.scan()
        paths = [event["path"] for event in monitor.scan()["events"]]
        self.assertEqual(paths, ["a", "z"])

    def test_the_scope_is_carried_from_whichever_side_has_it(self):
        """A removed file only exists in the snapshot, an added one only in the
        fresh scan; the event must still name the scope."""
        snapshots = [{"a": {"hash": "1", "scope": "system"}},
                     {"b": {"hash": "2", "scope": "user"}}]
        monitor = self.monitor(lambda: snapshots.pop(0))
        monitor.scan()
        scopes = {event["path"]: event["scope"] for event in monitor.scan()["events"]}
        self.assertEqual(scopes, {"a": "system", "b": "user"})


class EventLogTests(MonitorCase):
    def test_the_log_is_capped(self):
        monitor = self.monitor()
        monitor.events = [{"path": str(i)} for i in range(mon.MAX_EVENTS + 50)]
        monitor.save()
        stored = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(len(stored["events"]), mon.MAX_EVENTS)

    def test_state_returns_the_newest_event_first(self):
        monitor = self.monitor()
        monitor.events = [{"path": "old"}, {"path": "new"}]
        state = monitor.state()
        self.assertEqual([e["path"] for e in state["events"]], ["new", "old"])
        self.assertEqual(state["files"], 0)

    def test_state_is_capped_at_a_hundred_for_the_panel(self):
        monitor = self.monitor()
        monitor.events = [{"path": str(i)} for i in range(150)]
        self.assertEqual(len(monitor.state()["events"]), 100)

    def test_the_state_file_is_owner_only(self):
        import os
        import stat
        monitor = self.monitor()
        monitor.save()
        if os.name == "nt":
            self.skipTest("POSIX permission bits")
        self.assertEqual(stat.S_IMODE(self.state_path.stat().st_mode), 0o600)


class LoadTests(MonitorCase):
    def test_a_missing_file_is_an_empty_state(self):
        monitor = self.monitor()
        self.assertEqual(monitor.snapshot, {})
        self.assertEqual(monitor.events, [])
        self.assertIsNone(monitor.last_scan)

    def test_corrupt_json_is_an_empty_state_not_a_crash(self):
        self.state_path.write_text("{not json", encoding="utf-8")
        monitor = self.monitor()
        self.assertEqual(monitor.snapshot, {})

    def test_a_stored_snapshot_is_restored(self):
        self.state_path.write_text(json.dumps({
            "snapshot": {"a": {"hash": "1"}}, "events": [{"path": "a"}], "last_scan": 12.5,
        }), encoding="utf-8")
        monitor = self.monitor()
        self.assertIn("a", monitor.snapshot)
        self.assertEqual(monitor.last_scan, 12.5)

    def test_null_fields_are_tolerated(self):
        """A half-written file is the likely failure: valid JSON, null body."""
        self.state_path.write_text('{"snapshot": null, "events": null, "last_scan": null}',
                                   encoding="utf-8")
        monitor = self.monitor()
        self.assertEqual(monitor.snapshot, {})
        self.assertEqual(monitor.events, [])


class LoopTests(MonitorCase):
    def test_a_failing_scan_does_not_kill_the_watcher(self):
        calls = {"n": 0}

        def scan():
            calls["n"] += 1
            raise RuntimeError("permission denied")

        def sleep(_interval):
            if calls["n"] >= 3:
                raise KeyboardInterrupt

        monitor = self.monitor()
        monitor.scan = scan
        with patch.object(mon, "time", MagicMock(sleep=sleep, time=lambda: 0.0)), \
             patch.object(mon.logger, "warning") as warning, \
             self.assertRaises(KeyboardInterrupt):
            monitor.loop(interval=1)
        self.assertGreaterEqual(warning.call_count, 3)

    def test_the_loop_scans_before_it_sleeps(self):
        order = []

        def scan():
            order.append("scan")

        def sleep(_interval):
            order.append("sleep")
            raise KeyboardInterrupt

        monitor = self.monitor()
        monitor.scan = scan
        with patch.object(mon, "time", MagicMock(sleep=sleep, time=lambda: 0.0)), \
             self.assertRaises(KeyboardInterrupt):
            monitor.loop(interval=5)
        self.assertEqual(order, ["scan", "sleep"])


class ShellDiscoveryTests(unittest.TestCase):
    def test_a_windows_shell_is_found_in_the_git_install(self):
        """Git for Windows ships bash outside PATH for a native process."""
        real_is_file = Path.is_file

        def is_file(self):
            return str(self).replace("\\", "/").endswith("C:/Program Files/Git/bin/bash.exe") \
                or real_is_file(self)

        with patch.object(host, "is_windows", return_value=True), \
             patch.object(host.shutil, "which", return_value=None), \
             patch.object(Path, "is_file", is_file):
            found = host._find_shell("bash")
        self.assertTrue(found and found.replace("\\", "/").endswith("bash.exe"))

    def test_a_windows_shell_that_is_missing_is_none(self):
        with patch.object(host, "is_windows", return_value=True), \
             patch.object(host.shutil, "which", return_value=None), \
             patch.object(Path, "is_file", return_value=False):
            self.assertIsNone(host._find_shell("bash"))

    def test_a_posix_shell_is_found_through_path(self):
        with patch.object(host, "is_windows", return_value=False), \
             patch.object(host.shutil, "which", return_value="/usr/bin/zsh"):
            self.assertEqual(host._find_shell("zsh"), "/usr/bin/zsh")

    def test_a_posix_shell_falls_back_to_a_termux_path(self):
        """Termux has no PATH entry usable from a system python, so the binary
        is looked up at its fixed prefix. The comparison is by `as_posix()` so
        the modelled path means the same thing on both runners."""
        real_is_file = Path.is_file

        def is_file(self):
            return self.as_posix() == "/data/data/com.termux/files/usr/bin/fish" \
                or real_is_file(self)

        with patch.object(host, "is_windows", return_value=False), \
             patch.object(host.shutil, "which", return_value=None), \
             patch.object(host, "POSIX_PATHS", ("/usr/bin", "/bin")), \
             patch.object(Path, "is_file", is_file):
            found = host._find_shell("fish")
        self.assertEqual(Path(found).as_posix(),
                         "/data/data/com.termux/files/usr/bin/fish")

    def test_wsl_is_only_available_on_windows(self):
        with patch.object(host, "is_windows", return_value=False):
            self.assertFalse(host._wsl_available())
        with patch.object(host, "is_windows", return_value=True), \
             patch.object(host.shutil, "which",
                          side_effect=lambda n: "C:/wsl.exe" if n == "wsl.exe" else None):
            self.assertTrue(host._wsl_available())

    def test_cmd_is_not_offered_on_posix(self):
        with patch.object(host, "is_windows", return_value=False), \
             patch.object(host, "_find_shell", return_value=None), \
             patch.object(host, "_wsl_available", return_value=False):
            shells = host.discover_shells()
        self.assertFalse(any(shell["id"] == "cmd" for shell in shells))

    def test_the_first_existing_candidate_wins(self):
        with patch.object(host.shutil, "which",
                          side_effect=lambda n: "/bin/" + n if n == "second" else None), \
             patch.object(Path, "is_file", return_value=False):
            self.assertEqual(host._first_existing("first", "second", "third"), "second")
        with patch.object(host.shutil, "which", return_value=None), \
             patch.object(Path, "is_file", return_value=False):
            self.assertIsNone(host._first_existing(None, "missing"))
        with patch.object(host.shutil, "which", return_value=None), \
             patch.object(Path, "is_file", return_value=True):
            self.assertEqual(host._first_existing("a", "b"), "a")


class PlatformInfoTests(unittest.TestCase):
    def info(self, **patched):
        with patch.multiple(host, **patched), \
             patch.object(host, "available_shells", return_value=[{"id": "bash", "label": "Bash"}]):
            return host.platform_info()

    def test_windows_is_labelled(self):
        data = self.info(is_windows=lambda: True, is_android=lambda: False,
                         is_macos=lambda: False, is_linux=lambda: False)
        self.assertEqual(data["os"], "windows")

    def test_android_is_labelled(self):
        data = self.info(is_windows=lambda: False, is_android=lambda: True,
                         is_macos=lambda: False, is_linux=lambda: False)
        self.assertEqual(data["os"], "android")

    def test_macos_is_labelled(self):
        data = self.info(is_windows=lambda: False, is_android=lambda: False,
                         is_macos=lambda: True, is_linux=lambda: False)
        self.assertEqual(data["os"], "macos")

    def test_linux_is_labelled(self):
        data = self.info(is_windows=lambda: False, is_android=lambda: False,
                         is_macos=lambda: False, is_linux=lambda: True)
        self.assertEqual(data["os"], "linux")

    def test_an_unknown_system_does_not_raise(self):
        data = self.info(is_windows=lambda: False, is_android=lambda: False,
                         is_macos=lambda: False, is_linux=lambda: False)
        self.assertEqual(data["os"], "unsupported")
        self.assertIn("shells", data)

    def test_shells_for_platform_normalizes_to_id_and_label(self):
        shells = host.shells_for_platform([{"id": "bash", "label": "Bash", "kind": "posix"}])
        self.assertEqual(shells, [{"id": "bash", "label": "Bash"}])

    def test_shells_for_platform_falls_back_to_discovery(self):
        with patch.object(host, "available_shells", return_value=[{"id": "sh", "label": "sh"}]):
            self.assertEqual(host.shells_for_platform(), [{"id": "sh", "label": "sh"}])


class DefaultShellTests(unittest.TestCase):
    def test_no_shells_means_no_default(self):
        self.assertIsNone(host.default_shell([]))

    def test_a_windows_host_prefers_powershell(self):
        items = [{"id": "cmd"}, {"id": "powershell"}]
        with patch.object(host, "is_windows", return_value=True):
            self.assertEqual(host.default_shell(items), "powershell")

    def test_a_windows_host_falls_back_to_command_prompt(self):
        with patch.object(host, "is_windows", return_value=True):
            self.assertEqual(host.default_shell([{"id": "cmd"}]), "cmd")

    def test_a_windows_host_otherwise_takes_the_first(self):
        with patch.object(host, "is_windows", return_value=True):
            self.assertEqual(host.default_shell([{"id": "nu"}]), "nu")

    def test_a_posix_host_prefers_bash(self):
        items = [{"id": "sh"}, {"id": "bash"}, {"id": "zsh"}]
        with patch.object(host, "is_windows", return_value=False):
            self.assertEqual(host.default_shell(items), "bash")

    def test_a_posix_host_without_the_usual_shells_takes_the_first(self):
        with patch.object(host, "is_windows", return_value=False):
            self.assertEqual(host.default_shell([{"id": "ksh"}]), "ksh")

    def test_the_kind_lookup_maps_every_registry_entry(self):
        for entry in host.SHELL_REGISTRY:
            self.assertEqual(host.shell_kind(entry["id"]), entry["kind"])
        self.assertIsNone(host.shell_kind("nope"))


if __name__ == "__main__":
    unittest.main()
