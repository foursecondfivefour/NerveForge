"""The gaps left in the workspace manager: containment, uploads and the sandbox.

The happy paths are covered elsewhere; what is exercised here is the refusal
side — the reparse-point checks, the ownership checks, and the sandbox argv.
Those are the parts a change is most likely to break silently.
"""
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge import workspace_manager as ws  # noqa: E402


def current_uid():
    """`os.getuid` is POSIX-only; callers are already skipped on Windows."""
    if not hasattr(os, "getuid"):
        raise unittest.SkipTest("uid is a POSIX concept")
    return os.getuid()


class SandboxCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root = base / "projects"
        (self.root).mkdir(mode=0o700)
        (self.root).chmod(0o700)
        self.backups = base / "app-data" / "workspace-backups"
        self.p_root = patch.object(ws, "ROOT", self.root)
        self.p_backup = patch.object(ws, "BACKUP_ROOT", self.backups)
        self.p_root.start()
        self.p_backup.start()
        self.addCleanup(self.p_backup.stop)
        self.addCleanup(self.p_root.stop)
        self.addCleanup(self.tmp.cleanup)


class PosixCase(SandboxCase):
    """Pinning `is_windows` also re-arms the POSIX ownership checks, so the uid
    is faked too. Without this the behaviour under test depends on the runner."""

    def setUp(self):
        super().setUp()
        patcher = patch.object(ws.host, "is_windows", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        uid = os.getuid() if hasattr(os, "getuid") else 0
        uid_patcher = patch.object(ws.os, "getuid", return_value=uid, create=True)
        uid_patcher.start()
        self.addCleanup(uid_patcher.stop)


class EnsureRootTests(PosixCase):
    def test_a_relative_root_is_refused(self):
        with patch.object(ws, "ROOT", Path("relative/dir")):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.ensure_root()
        self.assertIn("абсолютным", str(caught.exception))

    def test_a_symlinked_root_is_refused(self):
        """A symlink as the workspace root would move every later check."""
        link = Path(self.tmp.name) / "link"
        try:
            link.symlink_to(self.root, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with patch.object(ws, "ROOT", link):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.ensure_root()
        self.assertIn("symlink", str(caught.exception))

    def test_a_file_as_root_is_refused(self):
        target = Path(self.tmp.name) / "not-a-dir"
        target.write_text("x", encoding="utf-8")
        # ensure_root() calls mkdir(exist_ok=True) first, which refuses a file
        # before the is-directory check is ever reached — that is the guarantee.
        with patch.object(ws, "ROOT", target):
            with self.assertRaises((ws.WorkspaceError, FileExistsError)):
                ws.ensure_root()

    def test_a_root_owned_by_someone_else_is_refused(self):
        real_uid = current_uid()
        with patch.object(ws.os, "getuid", return_value=real_uid + 1):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.ensure_root()
        self.assertIn("принадлежать", str(caught.exception))

    def test_a_missing_root_is_created_with_owner_only_mode(self):
        nested = Path(self.tmp.name) / "deeper" / "root"
        with patch.object(ws, "ROOT", nested):
            created = ws.ensure_root()
        self.assertTrue(created.is_dir())
        if os.name == "nt":
            # chmod on Windows only toggles the read-only bit; there is no 0700.
            self.skipTest("POSIX permission bits")
        self.assertEqual(stat.S_IMODE(created.stat().st_mode), 0o700)

    def test_a_good_root_is_returned(self):
        self.assertEqual(ws.ensure_root(), self.root)


class SafePathTests(SandboxCase):
    def test_the_root_itself_needs_permission(self):
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.safe_path(".")
        self.assertIn("подпапке", str(caught.exception))
        self.assertEqual(ws.safe_path(".", allow_root=True), self.root)

    def test_a_non_string_is_refused(self):
        for raw in (None, 5, object()):
            with self.subTest(raw=raw):
                with self.assertRaises(ws.WorkspaceError):
                    ws.safe_path(raw)

    def test_an_overlong_path_is_refused(self):
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.safe_path("a" * 1001)
        self.assertIn("1000", str(caught.exception))

    def test_absolute_and_home_paths_are_refused(self):
        for raw in ("/etc/passwd", "~/secrets", "\\\\server\\share", "//host/share", "C:/Windows"):
            with self.subTest(raw=raw):
                with self.assertRaises(ws.WorkspaceError):
                    ws.safe_path(raw)

    def test_traversal_gets_the_readable_message(self):
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.safe_path("../../etc/passwd")
        self.assertIn("рабочей папки", str(caught.exception))

    def test_a_symlink_inside_the_root_gets_its_own_message(self):
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("secret", encoding="utf-8")
        link = self.root / "link.txt"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.safe_path("link.txt")
        self.assertIn("Symlink", str(caught.exception))

    def test_a_normal_relative_path_resolves_inside_the_root(self):
        self.assertEqual(ws.safe_path("a/b.txt"), self.root / "a" / "b.txt")


class WindowsNameTests(SandboxCase):
    def test_reserved_device_names_are_refused(self):
        with patch.object(ws.host, "is_windows", return_value=True):
            for name in ("CON", "con.txt", "PRN.md", "AUX", "NUL", "COM1.txt", "lpt9.log"):
                with self.subTest(name=name):
                    with self.assertRaises(ws.WorkspaceError) as caught:
                        ws.safe_path(name)
                    self.assertIn("Windows", str(caught.exception))

    def test_alternate_data_streams_and_trailing_dots_are_refused(self):
        with patch.object(ws.host, "is_windows", return_value=True):
            for name in ("file.txt:stream", "trailing.", "trailing "):
                with self.subTest(name=name):
                    with self.assertRaises(ws.WorkspaceError):
                        ws.safe_path(name)

    def test_an_ordinary_name_is_accepted(self):
        with patch.object(ws.host, "is_windows", return_value=True):
            self.assertEqual(ws.safe_path("console.txt"), self.root / "console.txt")

    def test_a_reparse_point_is_detected_by_flags(self):
        """Junctions are not symlinks, so the attribute bit is the only clue."""
        fake = MagicMock()
        fake.is_symlink.return_value = False
        fake.lstat.return_value = MagicMock(st_file_attributes=0x400)
        with patch.object(ws.host, "is_windows", return_value=True):
            self.assertTrue(ws._is_link_or_reparse(fake))

    def test_a_stat_error_is_not_a_link(self):
        fake = MagicMock()
        fake.is_symlink.return_value = False
        fake.lstat.side_effect = OSError("gone")
        self.assertFalse(ws._is_link_or_reparse(fake))


class ListingTests(PosixCase):
    def test_a_missing_directory_is_reported(self):
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.list_files("nope")
        self.assertIn("не найден", str(caught.exception))

    def test_a_file_is_not_a_directory(self):
        ws.write_file("one.txt", "x")
        with self.assertRaises(ws.WorkspaceError):
            ws.list_files("one.txt")

    def test_an_empty_directory_lists_nothing(self):
        body = ws.list_files(".")
        self.assertEqual(body["entries"], [])
        self.assertFalse(body["truncated"])

    def test_entries_are_sorted_case_insensitively(self):
        for name in ("Bravo.txt", "alpha.txt", "Charlie.txt"):
            ws.write_file(name, "x")
        names = [entry["name"] for entry in ws.list_files(".")["entries"]]
        self.assertEqual(names, ["alpha.txt", "Bravo.txt", "Charlie.txt"])

    def test_the_listing_stops_at_five_hundred_and_says_so(self):
        for index in range(505):
            (self.root / f"f{index:04d}.txt").write_text("x", encoding="utf-8")
        body = ws.list_files(".")
        self.assertEqual(len(body["entries"]), 500)
        self.assertTrue(body["truncated"])

    def test_a_blocked_symlink_is_shown_not_followed(self):
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("x", encoding="utf-8")
        try:
            (self.root / "link.txt").symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        entry = next(e for e in ws.list_files(".")["entries"] if e["name"] == "link.txt")
        self.assertEqual(entry["type"], "symlink-blocked")
        self.assertIsNone(entry["size"])

    def test_a_socket_is_reported_as_other(self):
        sock_path = self.root / "a.sock"
        try:
            import socket
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.bind(str(sock_path))
        except (OSError, AttributeError, ImportError):
            self.skipTest("unix sockets unavailable")
        self.addCleanup(sock.close)
        entry = next(e for e in ws.list_files(".")["entries"] if e["name"] == "a.sock")
        self.assertEqual(entry["type"], "other")


class ReadFileTests(PosixCase):
    def test_a_missing_file_says_so(self):
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.read_file("missing.txt")
        self.assertIn("не найден", str(caught.exception))

    def test_a_directory_is_not_readable_as_a_file(self):
        ws.write_file("dir/inner.txt", "x")
        with self.assertRaises(ws.WorkspaceError):
            ws.read_file("dir")

    def test_a_binary_file_is_refused_by_the_nul_check(self):
        (self.root / "bin.dat").write_bytes(b"abc\x00def")
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.read_file("bin.dat")
        self.assertIn("текстовый", str(caught.exception))

    def test_invalid_utf8_is_refused(self):
        (self.root / "latin.txt").write_bytes(b"caf\xe9")
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.read_file("latin.txt")
        self.assertIn("UTF-8", str(caught.exception))

    def test_a_file_over_the_limit_is_refused_before_reading(self):
        (self.root / "big.txt").write_bytes(b"a" * (ws.MAX_FILE_BYTES + 1))
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.read_file("big.txt")
        self.assertIn("256", str(caught.exception))

    def test_a_regular_text_file_is_returned_with_its_byte_count(self):
        (self.root / "hello.txt").write_text("привет", encoding="utf-8")
        body = ws.read_file("hello.txt")
        self.assertEqual(body["content"], "привет")
        self.assertEqual(body["bytes"], len("привет".encode()))


class WriteFileTests(PosixCase):
    def test_a_non_string_content_is_refused(self):
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.write_file("a.txt", b"bytes")
        self.assertIn("текстом", str(caught.exception))

    def test_oversized_content_is_refused(self):
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.write_file("a.txt", "a" * (ws.MAX_FILE_BYTES + 1))
        self.assertIn("256", str(caught.exception))

    def test_a_nul_byte_is_refused(self):
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.write_file("a.txt", "a\x00b")
        self.assertIn("нулевые", str(caught.exception))

    def test_a_new_file_has_no_backup(self):
        body = ws.write_file("fresh.txt", "new")
        self.assertIsNone(body["backup"])

    def test_overwriting_keeps_the_previous_bytes(self):
        ws.write_file("doc.txt", "first")
        body = ws.write_file("doc.txt", "second")
        backup = ws.BACKUP_ROOT / body["backup"]
        self.assertEqual(backup.read_text(encoding="utf-8"), "first")
        self.assertEqual((self.root / "doc.txt").read_text(encoding="utf-8"), "second")

    def test_a_binary_destination_is_refused(self):
        (self.root / "blob.bin").write_bytes(b"a\x00b")
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.write_file("blob.bin", "text")
        self.assertIn("бинарный", str(caught.exception))

    def test_a_non_utf8_destination_is_refused(self):
        (self.root / "latin.txt").write_bytes(b"caf\xe9")
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.write_file("latin.txt", "text")
        self.assertIn("UTF-8", str(caught.exception))

    def test_an_oversized_destination_is_refused(self):
        (self.root / "big.txt").write_bytes(b"a" * (ws.MAX_FILE_BYTES + 1))
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.write_file("big.txt", "text")
        self.assertIn("256", str(caught.exception))

    def test_only_the_fifty_newest_backups_are_kept(self):
        ws.write_file("hot.txt", "v0")
        for index in range(55):
            ws.write_file("hot.txt", f"v{index + 1}")
        backups = list(ws.BACKUP_ROOT.glob("*.bak"))
        self.assertEqual(len(backups), 50)

    def test_a_symlinked_backup_root_is_refused(self):
        target = Path(self.tmp.name) / "elsewhere"
        target.mkdir()
        try:
            ws.BACKUP_ROOT.symlink_to(target, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        ws.write_file("doc.txt", "first")
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.write_file("doc.txt", "second")
        self.assertIn("резервных копий", str(caught.exception))

    def test_a_backup_root_owned_by_someone_else_is_refused(self):
        ws.write_file("doc.txt", "first")
        # Only the backup-directory check is under test; ensure_root() would hit
        # the same fake uid and fail first, so scope the patch to that check.
        real_uid = current_uid()
        real_stat = Path.stat
        backup_dir = ws.BACKUP_ROOT

        def fake_stat(self, *args, **kwargs):
            result = real_stat(self, *args, **kwargs)
            if Path(self) == backup_dir:
                return MagicMock(st_uid=real_uid + 1, st_mode=result.st_mode)
            return result

        with patch.object(Path, "stat", fake_stat):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.write_file("doc.txt", "second")
        self.assertIn("другому пользователю", str(caught.exception))

    def test_a_symlinked_destination_is_refused(self):
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("x", encoding="utf-8")
        try:
            (self.root / "link.txt").symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with self.assertRaises(ws.WorkspaceError):
            ws.write_file("link.txt", "y")
        self.assertEqual(outside.read_text(encoding="utf-8"), "x")

    def test_a_directory_destination_is_refused(self):
        (self.root / "folder").mkdir()
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.write_file("folder", "y")
        self.assertIn("обычным файлом", str(caught.exception))


class UploadTests(PosixCase):
    def test_the_suffix_list_is_sorted_and_extendable(self):
        listed = ws.public_upload_suffixes()
        self.assertEqual(listed, sorted(listed))
        self.assertIn(".py", listed)
        self.assertIn(".cs", listed)

    def test_a_missing_filename_is_refused(self):
        for name in ("", None, 5):
            with self.subTest(name=name):
                with self.assertRaises(ws.WorkspaceError):
                    ws.create_public_asset(name, "x")

    def test_an_overlong_filename_is_refused(self):
        with self.assertRaises(ws.WorkspaceError):
            ws.create_public_asset("a" * 118 + ".py", "x")

    def test_a_directory_component_is_refused(self):
        for name in ("sub/x.py", "..\\x.py", "C:x.py", ".", ".."):
            with self.subTest(name=name):
                with self.assertRaises(ws.WorkspaceError):
                    ws.create_public_asset(name, "x")

    def test_an_unsupported_extension_lists_the_allowed_ones(self):
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.create_public_asset("tool.exe", "MZ")
        message = str(caught.exception)
        self.assertIn(".exe", message)
        self.assertIn("allowed", message)

    def test_a_file_without_an_extension_is_refused(self):
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.create_public_asset("Makefile", "x")
        self.assertIn("(none)", str(caught.exception))

    def test_control_characters_are_refused(self):
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.create_public_asset("bad\nname.py", "x")
        self.assertIn("Control", str(caught.exception))

    def test_binary_content_is_refused(self):
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.create_public_asset("x.py", b"bytes")
        self.assertIn("UTF-8", str(caught.exception))

    def test_oversized_content_is_refused(self):
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.create_public_asset("x.py", "a" * (ws.PUBLIC_UPLOAD_MAX_BYTES + 1))
        self.assertIn("64 KiB", str(caught.exception))

    def test_an_existing_file_is_never_overwritten(self):
        ws.create_public_asset("keep.py", "original")
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.create_public_asset("keep.py", "replacement")
        self.assertIn("never overwrites", str(caught.exception))
        self.assertEqual((self.root / "keep.py").read_text(encoding="utf-8"), "original")

    def test_a_successful_upload_is_owner_only(self):
        body = ws.create_public_asset("tool.py", "print('hi')")
        self.assertEqual(body["path"], "tool.py")
        self.assertEqual(body["bytes"], len("print('hi')"))
        if os.name == "nt":
            self.skipTest("POSIX permission bits")
        self.assertEqual(stat.S_IMODE((self.root / "tool.py").stat().st_mode), 0o600)

    def test_a_write_failure_leaves_no_partial_file(self):
        """`os.fdopen` is patched, so the invalid Windows handle never reaches
        the OS; the platform is pinned because Windows otherwise refuses the
        name before the write is attempted at all."""
        def fail_after_close(fd, *args, **kwargs):
            # Close first: Windows refuses to unlink a file with an open handle,
            # and the point of the test is the cleanup, not the leak.
            os.close(fd)
            raise OSError("disk full")

        with patch.object(ws.host, "is_windows", return_value=False), \
             patch.object(ws.os, "fdopen", side_effect=fail_after_close):
            with self.assertRaises(OSError):
                ws.create_public_asset("partial.py", "x")
        self.assertFalse((self.root / "partial.py").exists())

    def test_the_legacy_helper_only_accepts_cs(self):
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.create_public_script("tool.py", "x")
        self.assertIn(".cs", str(caught.exception))
        self.assertEqual(ws.create_public_script("tool.cs", "//")["path"], "tool.cs")


class RunCommandTests(PosixCase):
    """`run_command` refuses on Windows before it reaches bubblewrap, so the
    platform is pinned rather than assumed from the runner."""

    def test_a_windows_host_is_refused_outright(self):
        with patch.object(ws.host, "is_windows", return_value=True):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.run_command("echo hi", 5)
        self.assertIn("Windows", str(caught.exception))

    def test_a_bad_command_is_refused_before_anything_starts(self):
        with patch.object(ws, "check_command", side_effect=ws.CommandError("слишком длинно")):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.run_command("x", 5)
        self.assertIn("слишком длинно", str(caught.exception))

    def test_a_bad_timeout_is_refused(self):
        with patch.object(ws, "check_timeout", side_effect=ws.CommandError("таймаут вне политики")):
            with self.assertRaises(ws.WorkspaceError):
                ws.run_command("echo hi", 999)

    def test_without_bubblewrap_there_is_no_fallback(self):
        with patch.object(ws.shutil, "which", side_effect=lambda n: None if n == "bwrap" else "/usr/bin/prlimit"):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.run_command("echo hi", 5)
        self.assertIn("bubblewrap", str(caught.exception))

    def test_without_prlimit_there_is_no_fallback(self):
        with patch.object(ws.shutil, "which", side_effect=lambda n: "/usr/bin/bwrap" if n == "bwrap" else None):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.run_command("echo hi", 5)
        self.assertIn("prlimit", str(caught.exception))

    def test_the_sandbox_argv_seals_the_host(self):
        seen = {}
        proc = MagicMock()
        proc.communicate.return_value = ("ok", None)
        proc.returncode = 0

        def fake_popen(argv, **kwargs):
            seen["argv"] = argv
            seen["kwargs"] = kwargs
            return proc

        with patch.object(ws.shutil, "which", return_value="/usr/bin/tool"), \
             patch.object(ws.subprocess, "Popen", side_effect=fake_popen):
            body = ws.run_command("echo hi", 7)

        argv = seen["argv"]
        self.assertEqual(argv[0], "/usr/bin/tool")
        self.assertIn("--unshare-all", argv)
        self.assertIn("--die-with-parent", argv)
        self.assertIn("--clearenv", argv)
        self.assertIn("--new-session", argv)
        self.assertTrue(any(a.startswith("--cpu=12") for a in argv))
        self.assertEqual(argv[-3:], ["/bin/bash", "-lc", "echo hi"])
        self.assertEqual(seen["kwargs"]["stdin"], subprocess.DEVNULL)
        self.assertTrue(seen["kwargs"]["start_new_session"])
        self.assertEqual(body["status"], "done")
        self.assertEqual(body["output"], "ok")

    def test_a_non_zero_exit_is_an_error_result_not_an_exception(self):
        proc = MagicMock()
        proc.communicate.return_value = ("boom", None)
        proc.returncode = 2
        with patch.object(ws.shutil, "which", return_value="/usr/bin/tool"), \
             patch.object(ws.subprocess, "Popen", return_value=proc):
            body = ws.run_command("false", 5)
        self.assertEqual(body["status"], "error")
        self.assertEqual(body["return_code"], 2)

    def test_empty_output_becomes_a_placeholder(self):
        proc = MagicMock()
        proc.communicate.return_value = ("", None)
        proc.returncode = 0
        with patch.object(ws.shutil, "which", return_value="/usr/bin/tool"), \
             patch.object(ws.subprocess, "Popen", return_value=proc):
            body = ws.run_command("true", 5)
        self.assertEqual(body["output"], "(без вывода)")

    def test_a_timeout_kills_the_tree_and_reports_124(self):
        proc = MagicMock()
        proc.communicate.side_effect = [subprocess.TimeoutExpired("x", 5), ("partial", None)]
        with patch.object(ws.shutil, "which", return_value="/usr/bin/tool"), \
             patch.object(ws.subprocess, "Popen", return_value=proc), \
             patch.object(ws, "terminate_process_tree") as terminate:
            body = ws.run_command("sleep 100", 5)
        terminate.assert_called_once()
        self.assertEqual(body["status"], "timeout")
        self.assertEqual(body["return_code"], 124)
        self.assertIn("таймауту 5", body["output"])

    def test_output_over_the_limit_is_truncated_with_a_notice(self):
        proc = MagicMock()
        proc.communicate.return_value = ("x" * (ws.MAX_OUTPUT_BYTES + 10), None)
        proc.returncode = 0
        with patch.object(ws.shutil, "which", return_value="/usr/bin/tool"), \
             patch.object(ws.subprocess, "Popen", return_value=proc):
            body = ws.run_command("yes", 5)
        self.assertIn("обрезан", body["output"])
        self.assertEqual(len(body["output"]), ws.MAX_OUTPUT_BYTES + len("\n… вывод обрезан …"))

    def test_a_popen_failure_is_wrapped_and_the_child_is_killed(self):
        with patch.object(ws.shutil, "which", return_value="/usr/bin/tool"), \
             patch.object(ws.subprocess, "Popen", side_effect=OSError("exec denied")):
            with self.assertRaises(ws.WorkspaceError) as caught:
                ws.run_command("echo hi", 5)
        self.assertIn("exec denied", str(caught.exception))

    def test_mounts_are_only_added_when_they_exist_on_the_host(self):
        """A minimal container may have no /lib64; bwrap must not be told to
        bind a path that is not there."""
        seen = {}
        proc = MagicMock()
        proc.communicate.return_value = ("ok", None)
        proc.returncode = 0
        real_exists = Path.exists
        missing = {"/lib64"}

        def fake_exists(self):
            return False if str(self) in missing else real_exists(self)

        with patch.object(ws.shutil, "which", return_value="/usr/bin/tool"), \
             patch.object(ws.subprocess, "Popen",
                          side_effect=lambda argv, **kw: seen.update(argv=argv) or proc), \
             patch.object(Path, "exists", fake_exists):
            ws.run_command("true", 5)
        pairs = list(zip(seen["argv"], seen["argv"][1:], strict=False))
        self.assertNotIn(("--ro-bind", "/lib64"), [(a, b) for a, b in pairs])


class SuffixEnvTests(unittest.TestCase):
    def test_the_extra_environment_variable_accepts_dotted_and_bare_names(self):
        import importlib
        with patch.dict(os.environ, {"NERVEFORGE_PUBLIC_UPLOAD_EXTRA": "unity, .prefab ,,"}):
            reloaded = importlib.reload(ws)
            try:
                self.assertIn(".unity", reloaded.PUBLIC_UPLOAD_SUFFIXES)
                self.assertIn(".prefab", reloaded.PUBLIC_UPLOAD_SUFFIXES)
            finally:
                os.environ.pop("NERVEFORGE_PUBLIC_UPLOAD_EXTRA", None)
                importlib.reload(ws)


if __name__ == "__main__":
    unittest.main()
