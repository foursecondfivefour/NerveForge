"""The read-only reports and the edit pipeline in `config_manager`.

56% covered before this file. Most of what was missing shells out to
`systemctl`, `powershell` or `sudo`, so the tests stub the subprocess and assert
on the contract: what is sent, what a failure looks like, and what the caller
can trust when the tool is missing.

Nothing here touches the real system.
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge import config_manager as cfg  # noqa: E402


def completed(returncode=0, stdout="", stderr=""):
    """Mirror what the real call returns: CHILD_IO sets text=True, so the
    streams are str, not bytes."""
    return subprocess.CompletedProcess(["x"], returncode, stdout, stderr)


class ReportCase(unittest.TestCase):
    def setUp(self):
        self.p = patch.object(cfg.host, "is_windows", return_value=False)
        self.windows = self.p.start()
        self.addCleanup(self.p.stop)


class SystemReportTests(ReportCase):
    def test_a_healthy_linux_report_has_four_sections(self):
        with patch.object(cfg, "_run_report", return_value={"return_code": 0, "output": ""}):
            report = cfg.system_report()
        for key in ("system_failed_units", "system_active_services",
                    "user_failed_units", "user_active_services"):
            self.assertIn(key, report)
        self.assertIn("platform", report)
        self.assertIn("generated_at", report)

    def test_the_report_asks_systemctl_for_the_right_things(self):
        calls = []

        def record(argv):
            calls.append(argv)
            return {"return_code": 0, "output": ""}

        with patch.object(cfg, "_run_report", side_effect=record):
            cfg.system_report()
        self.assertEqual(len(calls), 4)
        self.assertTrue(any("--failed" in c for c in calls))
        self.assertTrue(any("--state=running" in c for c in calls))
        self.assertTrue(any("--user" in c for c in calls))

    def test_a_missing_systemctl_is_reported_not_raised(self):
        with patch.object(cfg, "_run_report",
                          return_value={"return_code": None, "output": "not found"}):
            report = cfg.system_report()
        self.assertEqual(report["system_failed_units"]["return_code"], None)

    def test_windows_without_powershell_says_so(self):
        self.windows.return_value = True
        with patch.object(cfg.shutil, "which", return_value=None):
            report = cfg.system_report()
        self.assertEqual(report["windows_services"]["return_code"], None)
        self.assertIn("PowerShell", report["windows_services"]["output"])

    def test_windows_with_powershell_asks_for_non_running_services(self):
        self.windows.return_value = True
        with patch.object(cfg.shutil, "which", return_value="C:/pwsh.exe"), \
             patch.object(cfg, "_run_report",
                          return_value={"return_code": 0, "output": "[]"}) as run:
            report = cfg.system_report()
        argv = run.call_args[0][0]
        self.assertEqual(argv[0], "C:/pwsh.exe")
        self.assertIn("-NonInteractive", argv)
        self.assertIn("non_running_services", report)


class HardwareReportTests(ReportCase):
    def test_linux_report_uses_proc_and_lscpu(self):
        # `inxi` presence is a machine detail: pin it so the branch under test
        # is the read-only fallback, not whatever the runner happens to have.
        with patch.object(cfg.shutil, "which", return_value=None), \
             patch.object(cfg.subprocess, "run",
                          return_value=completed(0, "CPU: ok")), \
             patch.object(cfg, "_run_report",
                          return_value={"return_code": 0, "output": "x"}):
            report = cfg.hardware_report()
        self.assertIsInstance(report, dict)

    def test_windows_without_powershell_degrades(self):
        self.windows.return_value = True
        with patch.object(cfg.shutil, "which", return_value=None):
            report = cfg.hardware_report()
        self.assertEqual(report["return_code"], None)


class ServiceStatusTests(ReportCase):
    def test_linux_accepts_every_unit_suffix(self):
        for unit in ("nginx.service", "backup.timer", "app.socket",
                     "x.path", "multi-user.target", "a@1.service"):
            with self.subTest(unit=unit), \
                 patch.object(cfg.subprocess, "run", return_value=completed()):
                result = cfg.service_status(unit)
                self.assertEqual(result["unit"], unit)

    def test_linux_rejects_a_path_or_shell_metacharacters(self):
        """The unit name reaches a subprocess argv, so it is a whitelist."""
        for unit in ("/etc/passwd", "nginx.conf", "a; rm -rf /", "x.service && id",
                     "", "../../x.service", "a b.service"):
            with self.subTest(unit=unit):
                with self.assertRaises(cfg.ConfigError):
                    cfg.service_status(unit)

    def test_scope_must_be_system_or_user(self):
        with self.assertRaises(cfg.ConfigError):
            cfg.service_status("nginx.service", scope="root")

    def test_user_scope_passes_the_flag(self):
        with patch.object(cfg.subprocess, "run", return_value=completed()) as run:
            cfg.service_status("nginx.service", scope="user")
        self.assertIn("--user", run.call_args[0][0])

    def test_a_failing_unit_still_returns_output(self):
        with patch.object(cfg.subprocess, "run",
                          return_value=completed(3, "", "Unit not found")):
            result = cfg.service_status("missing.service")
        self.assertEqual(result["return_code"], 3)
        self.assertIn("Unit not found", result["output"])

    def test_windows_validates_the_name_before_powershell(self):
        self.windows.return_value = True
        with patch.object(cfg.shutil, "which", return_value="pwsh"):
            with self.assertRaises(cfg.ConfigError):
                cfg.service_status("x'; Remove-Item C:\\ -Recurse; '")
        for good in ("Spooler", "wuauserv", "a-b_c"):
            with self.subTest(good=good), \
                 patch.object(cfg.shutil, "which", return_value="pwsh"), \
                 patch.object(cfg, "_run_report", return_value={"return_code": 0}):
                self.assertEqual(cfg.service_status(good)["scope"], "windows")


class ApplyEditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def target(self, name="app.conf"):
        path = self.dir / name
        if not path.exists():
            path.write_text("[main]\nvalue = old\n", encoding="utf-8")
        return path

    def hash_of(self, path):
        return cfg.hash_text(path.read_text(encoding="utf-8"))

    def test_a_user_edit_writes_and_reports_a_backup(self):
        path = self.target()
        with patch.object(cfg, "allowed_config_path",
                          return_value=(path, "user", False)), \
             patch.object(cfg, "validate_text", return_value="ok"), \
             patch.object(cfg, "ensure_admin"):
            result = cfg.apply_edit(str(path), "[main]\nvalue = new\n", self.hash_of(path))
        self.assertEqual(path.read_text(encoding="utf-8"), "[main]\nvalue = new\n")
        self.assertIn("backup", result)
        self.assertTrue(Path(result["backup"]).exists())

    def test_a_stale_hash_is_refused(self):
        """The hash is the guard against overwriting an edit someone else made
        between the proposal and the approval."""
        path = self.target()
        with patch.object(cfg, "allowed_config_path",
                          return_value=(path, "user", False)), \
             patch.object(cfg, "validate_text", return_value="ok"), \
             patch.object(cfg, "ensure_admin"):
            with self.assertRaises(cfg.ConfigError) as caught:
                cfg.apply_edit(str(path), "[main]\nvalue = new\n",
                               expected_old_hash="deadbeef")
        self.assertIn("изменился", str(caught.exception))
        self.assertEqual(path.read_text(encoding="utf-8"), "[main]\nvalue = old\n")

    def test_a_missing_hash_is_refused_for_an_existing_file(self):
        """No hash means no proof the user saw this content. The check is
        `current != expected`, so `None` fails against an existing file — and
        passes for a file that does not exist yet."""
        path = self.target()
        with patch.object(cfg, "allowed_config_path",
                          return_value=(path, "user", False)), \
             patch.object(cfg, "validate_text", return_value="ok"), \
             patch.object(cfg, "ensure_admin"):
            with self.assertRaises(cfg.ConfigError):
                cfg.apply_edit(str(path), "[main]\nvalue = new\n")

    def test_the_matching_hash_is_accepted(self):
        path = self.target()
        old_hash = cfg.hash_text(path.read_text(encoding="utf-8"))
        with patch.object(cfg, "allowed_config_path",
                          return_value=(path, "user", False)), \
             patch.object(cfg, "validate_text", return_value="ok"), \
             patch.object(cfg, "ensure_admin"):
            cfg.apply_edit(str(path), "[main]\nvalue = new\n", old_hash)
        self.assertIn("new", path.read_text(encoding="utf-8"))

    def test_a_rejected_body_never_reaches_the_disk(self):
        path = self.target()
        with patch.object(cfg, "allowed_config_path",
                          return_value=(path, "user", False)), \
             patch.object(cfg, "validate_text",
                          side_effect=cfg.ConfigError("bad structure")):
            with self.assertRaises(cfg.ConfigError):
                cfg.apply_edit(str(path), "not ini at all", self.hash_of(path))
        self.assertEqual(path.read_text(encoding="utf-8"), "[main]\nvalue = old\n")

    def test_a_system_edit_goes_through_the_helper(self):
        path = self.target("sys.conf")
        with patch.object(cfg, "allowed_config_path",
                          return_value=(path, "systemd-system", True)), \
             patch.object(cfg, "validate_text", return_value="ok"), \
             patch.object(cfg, "ensure_admin"), \
             patch.object(cfg, "_admin_helper",
                          return_value={"ok": True}) as helper:
            result = cfg.apply_edit(str(path), "[main]\nvalue = new\n", self.hash_of(path))
        helper.assert_called_once()
        self.assertEqual(helper.call_args[0][0]["action"], "write")
        # The service result keeps the helper's answer nested, so a caller can
        # report both what was written and how.
        self.assertTrue(result["write"]["ok"])
        self.assertIn("backup", result)


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.p = patch.object(cfg.paths, "data_dir", return_value=Path(self.tmp.name))
        self.p.start()
        self.addCleanup(self.p.stop)

    def test_a_backup_keeps_the_previous_content(self):
        # PurePosixPath: the backup name embeds the stamped path, and "C:" is
        # not a legal character in a Windows filename.
        target = PurePosixPath("/etc/x.conf")
        backup = cfg.backup_path(target, "old content\n")
        self.assertTrue(Path(backup).exists())
        self.assertEqual(Path(backup).read_text(encoding="utf-8"), "old content\n")

    def test_a_new_file_gets_a_marked_backup(self):
        """A new file still gets a file, but its content says there was nothing
        before — otherwise a restore would put an empty file where none existed."""
        backup = cfg.backup_path(PurePosixPath("/etc/new.conf"), None)
        self.assertTrue(Path(backup).exists())
        self.assertEqual(Path(backup).read_text(encoding="utf-8"),
                         "MINT_BRIDGE_NEW_FILE\n")

    def test_two_backups_do_not_collide(self):
        """Same target, same second: the name must still be unique, or the
        second backup silently overwrites the first.

        A POSIX-shaped target keeps the "C:" of a temp path out of the filename,
        which Windows would reject.
        """
        target = PurePosixPath("/etc/x.conf")
        one = cfg.backup_path(target, "a")
        # Collapse the nanosecond component the way two calls in one clock tick
        # would: time_ns is the only part that can repeat.
        with patch.object(cfg, "time") as fake_time:
            fake_time.strftime.return_value = "20260101-120000"
            fake_time.time_ns.return_value = 1
            two = cfg.backup_path(target, "b")
        self.assertNotEqual(one, two)


class HashAndDiffTests(unittest.TestCase):
    def test_the_hash_ignores_newline_convention(self):
        """A file checked out on Windows and the same text from a browser must
        hash the same, or every edit looks changed."""
        self.assertEqual(cfg.hash_text("a\r\nb\r\n"), cfg.hash_text("a\nb\n"))

    def test_different_text_hashes_differently(self):
        self.assertNotEqual(cfg.hash_text("a"), cfg.hash_text("b"))

    def test_an_identical_text_has_no_diff(self):
        self.assertEqual(cfg.diff_text(Path("x"), "same\n", "same\n"), "(изменений нет)")

    def test_a_change_produces_a_unified_diff(self):
        diff = cfg.diff_text(Path("x"), "old\n", "new\n")
        self.assertIn("-old", diff)
        self.assertIn("+new", diff)


class RootsTests(unittest.TestCase):
    def test_roots_have_a_label_each(self):
        for root, label in cfg.roots():
            self.assertIsInstance(root, Path)
            self.assertTrue(root.is_absolute())
            self.assertIsInstance(label, str)

    def test_a_path_outside_every_root_is_refused(self):
        with self.assertRaises(cfg.ConfigError):
            cfg.allowed_config_path("/definitely/not/allowed/file.conf")

    def test_a_relative_path_is_refused(self):
        for raw in ("relative.conf", "../escape.conf", ""):
            with self.subTest(raw=raw):
                with self.assertRaises(cfg.ConfigError):
                    cfg.allowed_config_path(raw)

    def test_windows_editing_is_closed_with_an_explanation(self):
        # This class has no shared platform mock; it is set per test.
        with patch.object(cfg.host, "is_windows", return_value=True):
            with self.assertRaises(cfg.ConfigError) as caught:
                cfg.allowed_config_path("C:/x.conf")
        self.assertIn("Windows", str(caught.exception))


class ScanSnapshotTests(ReportCase):
    def test_a_scan_maps_each_path_to_its_state(self):
        snapshot = cfg.scan_snapshot()
        self.assertIsInstance(snapshot, dict)
        for path, info in list(snapshot.items())[:20]:
            with self.subTest(path=path):
                self.assertIsInstance(path, str)
                self.assertIn("hash", info)
                self.assertIn("scope", info)
                self.assertIn("kind", info)

    def test_an_unreadable_root_does_not_abort_the_scan(self):
        """A missing or forbidden directory is a normal state, not a failure:
        the scan must still describe the roots it could read."""
        with patch.object(cfg, "roots", return_value=[(Path("/nonexistent-root"), "x")]):
            self.assertEqual(cfg.scan_snapshot(), {})

    def test_the_snapshot_is_json_serialisable(self):
        import json
        json.dumps(cfg.scan_snapshot())


if __name__ == "__main__":
    unittest.main()
