import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nerveforge import config_manager as cfg

VALID_UNIT = "[Unit]\nDescription=Demo\n\n[Service]\nExecStart=/bin/true\n"


class AllowedConfigPathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "systemd"
        self.root.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_rejects_relative_and_traversal(self):
        for raw in ("../escape.service", "relative.service"):
            with self.subTest(raw=raw), self.assertRaises(cfg.ConfigError):
                cfg.allowed_config_path(raw)

    def test_rejects_paths_outside_roots(self):
        with patch.object(cfg.host, "is_windows", return_value=False), \
             patch.object(cfg, "roots", return_value=[(self.root, "systemd-system")]):
            path, scope, system = cfg.allowed_config_path(str(self.root / "demo.service"))
            self.assertEqual(scope, "systemd-system")
            self.assertTrue(system)
            with self.assertRaises(cfg.ConfigError):
                cfg.allowed_config_path(str(Path(self.tmp.name) / "other.service"))

    def test_windows_edits_are_rejected(self):
        with patch.object(cfg.host, "is_windows", return_value=True):
            with self.assertRaises(cfg.ConfigError):
                cfg.allowed_config_path("/etc/systemd/system/demo.service", for_edit=True)


class ApplyEditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root = base / "systemd-user"
        self.root.mkdir()
        self.data = base / "data"
        self.data.mkdir()
        self.p_roots = patch.object(cfg, "roots", return_value=[(self.root, "systemd-user")])
        self.p_win = patch.object(cfg.host, "is_windows", return_value=False)
        self.p_data = patch.object(cfg.paths, "data_dir", return_value=self.data)
        self.p_roots.start()
        self.p_win.start()
        self.p_data.start()

    def tearDown(self):
        self.p_data.stop()
        self.p_win.stop()
        self.p_roots.stop()
        self.tmp.cleanup()

    def _write(self, name, text):
        target = self.root / name
        target.write_text(text, encoding="utf-8")
        return target

    def test_apply_edit_writes_and_backs_up(self):
        target = self._write("demo.service", VALID_UNIT)
        old_hash = hashlib.sha256(VALID_UNIT.encode("utf-8")).hexdigest()
        new_text = VALID_UNIT.replace("Demo", "New")
        result = cfg.apply_edit(str(target), new_text, old_hash)
        self.assertTrue(result["backup"])
        self.assertEqual(target.read_bytes().decode("utf-8"), new_text)
        backup = Path(result["backup"])
        # newline="" reads the bytes as stored, so CRLF on Windows still compares
        # equal to the logical text the test wrote.
        self.assertEqual(backup.read_bytes().decode("utf-8").replace("\r\n", "\n"), VALID_UNIT)
        if cfg.os.name != "nt":
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600)

    def test_apply_edit_accepts_a_crlf_file_hashed_from_its_text(self):
        """The Windows edit path must agree on what "unchanged" means.

        ``Path`` stores CRLF on Windows and translates it back on read, so the
        same logical file reached the hash in two different shapes and every edit
        was rejected with "changed after preview". Hashes now come from
        ``hash_text``, which normalises newlines first.
        """
        target = self.root / "crlf.service"
        target.write_bytes(VALID_UNIT.replace("\n", "\r\n").encode("utf-8"))
        old_hash = cfg.hash_text(VALID_UNIT)
        new_text = VALID_UNIT.replace("Demo", "New")
        result = cfg.apply_edit(str(target), new_text, old_hash)
        self.assertEqual(result["write"]["bytes"], len(new_text.encode("utf-8")))
        self.assertEqual(Path(result["backup"]).read_bytes().decode("utf-8").replace("\r\n", "\n"),
                         VALID_UNIT)

    def test_apply_edit_detects_hash_conflict(self):
        self._write("race.service", VALID_UNIT)
        with self.assertRaisesRegex(cfg.ConfigError, "изменился"):
            cfg.apply_edit(str(self.root / "race.service"), VALID_UNIT.replace("Demo", "New"), "deadbeef")

    def test_apply_edit_rejects_symlink_destination(self):
        outside = Path(self.tmp.name) / "outside.service"
        outside.write_text(VALID_UNIT, encoding="utf-8")
        link = self.root / "link.service"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"symlink creation unavailable: {error}")
        with self.assertRaises(cfg.ConfigError):
            cfg.apply_edit(str(link), VALID_UNIT, None)

    def test_apply_edit_rejects_nested_path(self):
        nested = self.root / "nested"
        nested.mkdir()
        with self.assertRaises(cfg.ConfigError):
            cfg.apply_edit(str(nested / "demo.service"), VALID_UNIT, None)


class ValidateTextTests(unittest.TestCase):
    def test_rejects_nul_and_oversize(self):
        with self.assertRaises(cfg.ConfigError):
            cfg.validate_text(Path("demo.service"), "a\x00b")
        with self.assertRaises(cfg.ConfigError):
            cfg.validate_text(Path("demo.service"), "x" * (cfg.MAX_CONFIG_BYTES + 1))

    def test_valid_desktop_file(self):
        message = cfg.validate_text(
            Path("demo.desktop"),
            "[Desktop Entry]\nType=Application\nName=Demo\nExec=/bin/true\n",
        )
        self.assertIn("desktop-file", message)

    def test_desktop_requires_exec_for_application(self):
        with self.assertRaises(cfg.ConfigError):
            cfg.validate_text(
                Path("demo.desktop"),
                "[Desktop Entry]\nType=Application\nName=Demo\n",
            )

    def test_broken_ini_is_rejected(self):
        with self.assertRaises(cfg.ConfigError):
            cfg.validate_text(Path("demo.service"), "[unclosed\n")


class DiffTextTests(unittest.TestCase):
    def test_diff_reports_added_and_removed_lines(self):
        diff = cfg.diff_text(Path("/tmp/demo.service"), "a\n", "b\n")
        self.assertIn("-a", diff)
        self.assertIn("+b", diff)


class ConfigMonitorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root = base / "conf"
        self.root.mkdir()
        self.data = base / "data"
        self.data.mkdir()
        self.p_roots = patch.object(cfg, "roots", return_value=[(self.root, "systemd-user")])
        self.p_win = patch.object(cfg.host, "is_windows", return_value=False)
        self.p_data = patch.object(cfg.paths, "data_dir", return_value=self.data)
        self.p_roots.start()
        self.p_win.start()
        self.p_data.start()

    def tearDown(self):
        self.p_data.stop()
        self.p_win.stop()
        self.p_roots.stop()
        self.tmp.cleanup()

    def test_scan_detects_added_and_removed(self):
        baseline = self.root / "baseline.service"
        baseline.write_text(VALID_UNIT, encoding="utf-8")
        monitor = cfg.ConfigMonitor()
        first = monitor.scan()
        self.assertTrue(first["baseline_created"])
        added = self.root / "added.service"
        added.write_text(VALID_UNIT, encoding="utf-8")
        second = monitor.scan()
        self.assertFalse(second["baseline_created"])
        self.assertTrue(any(event["change"] == "added" for event in second["events"]))
        added.unlink()
        baseline.unlink()
        third = monitor.scan()
        self.assertTrue(any(event["change"] == "removed" for event in third["events"]))


class ServiceStatusTests(unittest.TestCase):
    def test_rejects_invalid_unit_name(self):
        with patch.object(cfg.host, "is_windows", return_value=False):
            with self.assertRaises(cfg.ConfigError):
                cfg.service_status("not a unit", "system")


if __name__ == "__main__":
    unittest.main()

class AllowedConfigPathBoundaryTests(unittest.TestCase):
    def setUp(self):
        import tempfile

        from nerveforge import config_manager as cfg
        self.cfg = cfg
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "systemd"
        self.root.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_relative_and_tilde_paths_are_rejected(self):
        for bad in ("relative.service", "~/x.service", "systemd/x.service", ""):
            with self.subTest(path=bad), self.assertRaises(self.cfg.ConfigError):
                self.cfg.allowed_config_path(bad)

    def test_traversal_is_rejected(self):
        bad = str(self.root / ".." / "escape.service")
        with self.assertRaises(self.cfg.ConfigError):
            self.cfg.allowed_config_path(bad)

    def test_nul_byte_is_rejected(self):
        with self.assertRaises(self.cfg.ConfigError):
            self.cfg.allowed_config_path(str(self.root / "a\x00b.service"))

class MonitorPersistenceTests(unittest.TestCase):
    def setUp(self):
        import tempfile

        from nerveforge.config import ConfigMonitor
        self.Monitor = ConfigMonitor
        self.tmp = tempfile.TemporaryDirectory()
        self.state_path = Path(self.tmp.name) / "monitor.json"
        self.files = {}

    def tearDown(self):
        self.tmp.cleanup()

    def scan_fn(self):
        return dict(self.files)

    def make(self):
        return self.Monitor(scan_fn=self.scan_fn, state_path=self.state_path)

    def test_baseline_then_added_changed_removed(self):
        monitor = self.make()
        self.files = {"a.service": {"hash": "1", "scope": "systemd-user"}}
        first = monitor.scan()
        self.assertTrue(first["baseline_created"])
        self.files["b.service"] = {"hash": "2", "scope": "systemd-user"}
        second = monitor.scan()
        self.assertEqual([e["change"] for e in second["events"]], ["added"])
        self.files["a.service"] = {"hash": "9", "scope": "systemd-user"}
        self.assertEqual(monitor.scan()["events"][0]["change"], "changed")
        del self.files["b.service"]
        self.assertEqual(monitor.scan()["events"][0]["change"], "removed")

    def test_state_survives_restart(self):
        monitor = self.make()
        self.files = {"a.service": {"hash": "1", "scope": "systemd-user"}}
        monitor.scan()
        reloaded = self.make()
        self.assertEqual(reloaded.state()["files"], 1)
        self.assertFalse(reloaded.scan()["baseline_created"])

    def test_events_are_capped(self):
        monitor = self.make()
        monitor.scan()
        for index in range(250):
            self.files[f"f{index}.service"] = {"hash": str(index), "scope": "systemd-user"}
            monitor.scan()
        self.assertLessEqual(len(monitor.events), 200)

    def test_empty_state_saves_without_error(self):
        monitor = self.make()
        monitor.save()
        self.assertTrue(self.state_path.is_file())

    def test_corrupt_state_falls_back_to_empty(self):
        self.state_path.write_text("not-json", encoding="utf-8")
        monitor = self.make()
        self.assertEqual(monitor.snapshot, {})
        self.assertEqual(monitor.events, [])
