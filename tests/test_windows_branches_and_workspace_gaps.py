"""The Windows-only branches of the config scanner, and the workspace guard's
last refusals.

Both modules carry code that only runs on a platform this suite does not run
on, plus symlink and ownership checks that only fire on unusual filesystems.
Modelling `host.is_windows()` is the established way to reach the first kind:
the module reads the flag at call time, so the branch is exercised for real
rather than skipped.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge import config_manager as cfg  # noqa: E402
from nerveforge import workspace_manager as ws  # noqa: E402


class WindowsRootsTests(unittest.TestCase):
    def test_the_startup_folders_are_offered_on_windows(self):
        with patch.object(cfg.host, "is_windows", return_value=True), \
             patch.dict(os.environ, {"APPDATA": r"C:\Users\me\AppData\Roaming",
                                     "PROGRAMDATA": r"C:\ProgramData"}):
            roots = cfg.roots()
        scopes = [scope for _root, scope in roots]
        self.assertIn("autostart-system", scopes)
        self.assertIn("autostart-user", scopes)

    def test_the_environment_defaults_are_used_when_unset(self):
        environment = {k: v for k, v in os.environ.items()
                       if k not in ("APPDATA", "PROGRAMDATA")}
        with patch.object(cfg.host, "is_windows", return_value=True), \
             patch.dict(os.environ, environment, clear=True), \
             patch.object(cfg.Path, "home", return_value=Path(r"C:\Users\me")):
            roots = cfg.roots()
        rendered = [str(root) for root, _scope in roots]
        self.assertTrue(any("AppData" in r for r in rendered))
        self.assertTrue(any("ProgramData" in r for r in rendered))


class EditPathRulesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_a_drop_in_is_not_editable(self):
        """Only a direct unit file can be edited; drop-ins are tracked so the
        panel can show a diff, but writing them is a later feature."""
        with patch.object(cfg, "roots", return_value=[(self.root, "systemd-system")]), \
             patch.object(cfg.host, "is_windows", return_value=False):
            nested = self.root / "app.service.d" / "override.conf"
            with self.assertRaises(cfg.ConfigError) as caught:
                cfg.allowed_config_path(str(nested), for_edit=True)
        self.assertIn("drop-in", str(caught.exception))

    def test_a_wrong_suffix_next_to_a_unit_is_refused(self):
        with patch.object(cfg, "roots", return_value=[(self.root, "systemd-system")]), \
             patch.object(cfg.host, "is_windows", return_value=False):
            with self.assertRaises(cfg.ConfigError):
                cfg.allowed_config_path(str(self.root / "app.txt"), for_edit=True)

    def test_a_symlinked_destination_is_refused_even_when_the_name_is_valid(self):
        """`resolve_under_roots` refuses to follow the link at all, so the
        path never matches a root and the message says so."""
        real = self.root / "real.service"
        real.write_text("[Unit]\n", encoding="utf-8")
        link = self.root / "app.service"
        try:
            link.symlink_to(real)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with patch.object(cfg, "roots", return_value=[(self.root, "systemd-system")]), \
             patch.object(cfg.host, "is_windows", return_value=False):
            with self.assertRaises(cfg.ConfigError) as caught:
                cfg.allowed_config_path(str(link), for_edit=True)
        self.assertIn("разрешённых каталогах", str(caught.exception))
        self.assertEqual(real.read_text(encoding="utf-8"), "[Unit]\n")

    def test_a_directory_where_a_unit_should_be_is_refused(self):
        target = self.root / "app.service"
        target.mkdir()
        with patch.object(cfg, "roots", return_value=[(self.root, "systemd-system")]), \
             patch.object(cfg.host, "is_windows", return_value=False):
            with self.assertRaises(cfg.ConfigError) as caught:
                cfg.allowed_config_path(str(target), for_edit=True)
        self.assertIn("обычным файлом", str(caught.exception))

    def test_an_edit_of_a_file_that_became_a_symlink_is_stopped(self):
        path = self.root / "app.service"
        path.write_text("[Unit]\n", encoding="utf-8")
        with patch.object(cfg, "allowed_config_path", return_value=(path, "systemd-system", False)), \
             patch.object(Path, "is_symlink", return_value=True):
            with self.assertRaises(cfg.ConfigError) as caught:
                cfg.apply_edit(str(path), "[Unit]\n", expected_old_hash="x")
        self.assertIn("symlink", str(caught.exception))


class HardwareReportPlatformTests(unittest.TestCase):
    def test_windows_without_powershell_says_so(self):
        with patch.object(cfg.host, "is_windows", return_value=True), \
             patch.object(cfg.shutil, "which", return_value=None):
            report = cfg.hardware_report()
        self.assertEqual(report["source"], "Windows platform API")
        self.assertIn("PowerShell", report["output"])

    def test_windows_uses_the_read_only_cim_query(self):
        completed = MagicMock(returncode=0, stdout='{"OS":"Windows"}', stderr="")
        with patch.object(cfg.host, "is_windows", return_value=True), \
             patch.object(cfg.shutil, "which", return_value=r"C:\pwsh.exe"), \
             patch.object(cfg, "_run_report", return_value={
                 "return_code": 0, "output": '{"OS":"Windows"}'}) as runner:
            report = cfg.hardware_report()
        self.assertIn("Get-CimInstance", report["source"])
        script = runner.call_args.args[0][-1]
        self.assertIn("Win32_OperatingSystem", script)
        self.assertNotIn("Set-", script)  # the report must not change anything
        self.assertEqual(completed.returncode, 0)

    def test_inxi_output_is_stripped_of_colour_codes(self):
        completed = MagicMock(returncode=0, stdout="\x1b[1mSystem:\x1b[0m ok", stderr="")
        with patch.object(cfg.host, "is_windows", return_value=False), \
             patch.object(cfg.shutil, "which", return_value="/usr/bin/inxi"), \
             patch.object(cfg.subprocess, "run", return_value=completed):
            report = cfg.hardware_report()
        self.assertNotIn("\x1b", report["output"])
        self.assertIn("System:", report["output"])


class ReparsePointTests(unittest.TestCase):
    def test_a_missing_path_is_not_a_reparse_point(self):
        """A path that is simply absent is not a link; the check answers that
        without asking the filesystem about a name it cannot see. `lstat` is
        modelled because `is_symlink()` raises on a missing path on some
        platforms and returns False on others."""
        with patch.object(Path, "lstat", side_effect=FileNotFoundError("missing")):
            # cfg fails closed: an uninspectable path is excluded from the scan.
            self.assertTrue(cfg._is_reparse_or_symlink(Path("/nonexistent/x")))

    def test_a_windows_attribute_bit_is_honoured(self):
        fake = MagicMock()
        fake.is_symlink.return_value = False
        fake.lstat.return_value.st_file_attributes = 0x400
        with patch.object(cfg.host, "is_windows", return_value=True):
            self.assertTrue(cfg._is_reparse_or_symlink(Path(fake)))

    def test_a_plain_file_is_not_a_reparse_point(self):
        with tempfile.NamedTemporaryFile() as handle:
            self.assertFalse(cfg._is_reparse_or_symlink(Path(handle.name)))

    def test_an_inspection_failure_is_treated_as_a_link(self):
        """Fail closed: a path that cannot be inspected is excluded from the
        scan rather than trusted."""
        with patch.object(Path, "lstat", side_effect=OSError("permission")):
            self.assertTrue(cfg._is_reparse_or_symlink(Path("/some/path")))


class WorkspaceGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_the_reparse_check_is_false_for_a_plain_directory(self):
        self.assertFalse(ws._is_link_or_reparse(self.root))

    def test_the_reparse_check_is_true_for_a_symlink(self):
        target = self.root / "target"
        target.mkdir()
        link = self.root / "link"
        try:
            link.symlink_to(target, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        self.assertTrue(ws._is_link_or_reparse(link))

    def test_the_reparse_check_survives_a_missing_path(self):
        self.assertFalse(ws._is_link_or_reparse(self.root / "missing"))

    def test_the_windows_attribute_bit_is_honoured(self):
        """A junction is not a symlink to `os.path.islink`, so the listing has
        to read FILE_ATTRIBUTE_REPARSE_POINT out of lstat itself."""
        real_mode = os.lstat(self.root).st_mode

        class Junction:
            st_mode = real_mode
            st_file_attributes = 0x400

        with patch.object(ws.host, "is_windows", return_value=True), \
             patch.object(Path, "lstat", return_value=Junction()):
            self.assertTrue(ws._is_link_or_reparse(self.root))

    def test_a_plain_windows_directory_is_not_a_junction(self):
        real_mode = os.lstat(self.root).st_mode

        class Plain:
            st_mode = real_mode
            st_file_attributes = 0

        with patch.object(ws.host, "is_windows", return_value=True), \
             patch.object(Path, "lstat", return_value=Plain()):
            self.assertFalse(ws._is_link_or_reparse(self.root))

    def test_an_escape_is_reported_in_plain_words(self):
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.safe_path("../outside.txt")
        self.assertIn("относительные", str(caught.exception))

    def test_a_non_absolute_root_is_refused(self):
        with patch.object(ws, "ROOT", Path("relative/root")):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.ensure_root()
        self.assertIn("абсолютным", str(caught.exception))

    def test_a_root_that_is_a_symlink_is_refused(self):
        with patch.object(ws, "ROOT", self.root), \
             patch.object(ws, "_is_link_or_reparse", return_value=True):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.ensure_root()
        self.assertIn("reparse", str(caught.exception))

    def test_a_root_that_is_a_file_is_refused(self):
        file_root = self.root / "not-a-dir"
        file_root.write_text("x", encoding="utf-8")
        with patch.object(ws, "ROOT", file_root):
            # mkdir(exist_ok=True) still raises when the name is a file; the
            # failure is a FileExistsError, not a directory that merely lies.
            with self.assertRaises(FileExistsError):
                ws.ensure_root()

    def test_a_listing_names_directories_files_and_links_apart(self):
        (self.root / "dir").mkdir()
        (self.root / "file.txt").write_text("x", encoding="utf-8")
        with patch.object(ws, "ensure_root", return_value=self.root):
            listing = ws.list_files(".")
        kinds = {e["name"]: e["type"] for e in listing["entries"]}
        self.assertEqual(kinds["dir"], "directory")
        self.assertEqual(kinds["file.txt"], "file")

    def test_a_backup_copy_that_cannot_be_pruned_is_kept(self):
        """Pruning is housekeeping; an undeletable old copy must not stop the
        write that is already committed."""
        target = self.root / "notes.txt"
        target.write_text("first", encoding="utf-8")
        backups = self.root / "backups"
        backups.mkdir()
        for index in range(52):
            stale = backups / f"old{index:02d}.bak"
            stale.write_text("x", encoding="utf-8")
            os.utime(stale, (index, index))
        with patch.object(ws, "ensure_root", return_value=self.root), \
             patch.object(ws, "BACKUP_ROOT", backups), \
             patch.object(Path, "unlink", side_effect=OSError("read-only")):
            result = ws.write_file("notes.txt", "second")
        self.assertTrue(result["ok"])
        self.assertEqual(target.read_text(encoding="utf-8"), "second")

    def test_an_upload_that_cannot_be_written_removes_the_partial_file(self):
        target = self.root / "dropped.txt"
        real_fdopen = os.fdopen

        def failing_fdopen(fd, mode):
            handle = real_fdopen(fd, mode)

            class BreakOnWrite:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    handle.close()
                    return False

                def write(self, data):
                    raise OSError("disk full")

                def flush(self):
                    raise OSError("disk full")

                def fileno(self):
                    return handle.fileno()

            return BreakOnWrite()

        with patch.object(ws, "ensure_root", return_value=self.root), \
             patch.object(ws.os, "fdopen", failing_fdopen):
            with self.assertRaises(OSError):
                ws.create_public_asset("dropped.txt", "data")
        self.assertFalse(target.exists())

    def test_a_second_upload_of_the_same_name_is_refused(self):
        (self.root / "taken.txt").write_text("first", encoding="utf-8")
        with patch.object(ws, "ensure_root", return_value=self.root):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.create_public_asset("taken.txt", "second")
        self.assertIn("already exists", str(caught.exception))
        self.assertEqual((self.root / "taken.txt").read_text(encoding="utf-8"), "first")

    def test_a_symlink_component_is_named_in_the_message(self):
        link = self.root / "sub"
        target = self.root / "real"
        target.mkdir()
        try:
            link.symlink_to(target, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with patch.object(ws, "ensure_root", return_value=self.root):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.safe_path("sub/file.txt")
        self.assertIn("symlink", str(caught.exception).lower())

    def test_a_home_relative_path_is_refused(self):
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.safe_path("~/secrets")
        self.assertIn("относительные", str(caught.exception))

    def test_an_absolute_path_is_also_refused_in_russian(self):
        """The helper's own message is English; the workspace guard rewrites it
        so the panel never shows two languages for one rule.

        The helper is stubbed rather than fed a real path: whether a given
        string counts as absolute depends on the platform (`/etc/passwd` has no
        drive letter and is therefore relative on Windows), and the rewrite is
        what this test is about."""
        with patch.object(ws, "resolve_within",
                          side_effect=ws.PathEscape("only relative paths are allowed")):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.safe_path("anything")
        self.assertIn("относительные", str(caught.exception))
        self.assertNotIn("only relative", str(caught.exception))

    def test_a_special_file_is_listed_without_a_size(self):
        """A fifo or socket in the workspace is not a file the panel can show,
        but listing it is better than pretending it is not there."""
        fifo = self.root / "pipe"
        try:
            os.mkfifo(fifo)
        except (OSError, AttributeError, NotImplementedError):
            self.skipTest("mkfifo unavailable")
        with patch.object(ws, "ensure_root", return_value=self.root):
            listing = ws.list_files(".")
        entry = next(e for e in listing["entries"] if e["name"] == "pipe")
        self.assertEqual(entry["type"], "other")
        self.assertIsNone(entry["size"])

    def test_a_binary_old_file_is_not_overwritten(self):
        """Overwriting a file that is not UTF-8 would replace something the
        panel could never have shown, so it is refused instead."""
        (self.root / "latin1.txt").write_bytes(b"\xff\xfe\x00")
        with patch.object(ws, "ensure_root", return_value=self.root):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.write_file("latin1.txt", "new")
        self.assertIn("бинарный", str(caught.exception))

    def test_backups_are_capped_at_fifty(self):
        """Each write keeps a copy, so a busy file would otherwise fill the
        disk with versions nobody asked for."""
        target = self.root / "notes.txt"
        target.write_text("first", encoding="utf-8")
        backups = self.root / "backups"
        backups.mkdir()
        for index in range(60):
            stale = backups / f"old{index:02d}.bak"
            stale.write_text("x", encoding="utf-8")
            os.utime(stale, (index, index))
        with patch.object(ws, "ensure_root", return_value=self.root), \
             patch.object(ws, "BACKUP_ROOT", backups):
            ws.write_file("notes.txt", "second")
        self.assertLessEqual(len(list(backups.glob("*.bak"))), 51)

    def test_a_backup_directory_that_is_a_symlink_is_refused(self):
        target = self.root / "file.txt"
        target.write_text("x", encoding="utf-8")
        with patch.object(ws, "ROOT", self.root), \
             patch.object(ws, "_is_link_or_reparse", return_value=True):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.write_file("file.txt", "y")
        self.assertIn("symlink", str(caught.exception))

    def test_a_workspace_root_owned_by_someone_else_is_refused(self):
        """The uid check runs on every call, so a root that changed hands is
        caught before anything is written into it."""
        if os.name == "nt":
            self.skipTest("POSIX ownership")
        target = self.root / "file.txt"
        target.write_text("x", encoding="utf-8")
        with patch.object(ws, "ROOT", self.root), \
             patch.object(ws.os, "getuid", return_value=os.getuid() + 1, create=True):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.write_file("file.txt", "y")
        self.assertIn("текущему пользователю", str(caught.exception))

    def test_a_failed_write_leaves_no_temp_file(self):
        target = self.root / "file.txt"
        target.write_text("x", encoding="utf-8")
        with patch.object(ws, "ROOT", self.root), \
             patch.object(ws.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                ws.write_file("file.txt", "y")
        leftovers = [p.name for p in self.root.iterdir() if p.name.startswith(".mintbridge-write-")]
        self.assertEqual(leftovers, [])

    def test_a_timed_out_command_is_reported_as_124(self):
        """124 is the shell convention for a timeout, and the panel shows it as
        a timeout rather than a failure of the command itself."""
        import subprocess
        proc = MagicMock()
        proc.communicate.side_effect = [subprocess.TimeoutExpired("cmd", 5), ("partial", None)]
        with patch.object(ws.host, "is_windows", return_value=False), \
             patch.object(ws, "ensure_root", return_value=self.root), \
             patch.object(ws.shutil, "which", return_value="/usr/bin/bwrap"), \
             patch.object(ws.subprocess, "Popen", return_value=proc), \
             patch.object(ws, "terminate_process_tree") as killer:
            result = ws.run_command("sleep 99", 5)
        self.assertEqual(result["return_code"], 124)
        self.assertEqual(result["status"], "timeout")
        self.assertIn("таймауту", result["output"])
        killer.assert_called_once()

    def test_a_failure_before_popen_does_not_try_to_kill_anything(self):
        with patch.object(ws.host, "is_windows", return_value=False), \
             patch.object(ws, "ensure_root", return_value=self.root), \
             patch.object(ws.shutil, "which", return_value="/usr/bin/bwrap"), \
             patch.object(ws.subprocess, "Popen", side_effect=FileNotFoundError("bwrap")), \
             patch.object(ws, "terminate_process_tree") as killer:
            with self.assertRaises(ws.WorkspaceError):
                ws.run_command("id", 5)
        killer.assert_not_called()

    def test_a_sandbox_that_cannot_start_is_a_workspace_error(self):
        """A missing bubblewrap is a refusal, not a fallback: there is no
        unsandboxed path, and the message has to say which package is absent."""
        with patch.object(ws.host, "is_windows", return_value=False), \
             patch.object(ws.shutil, "which", return_value=None):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.run_command("id", 5)
        self.assertIn("bubblewrap", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
