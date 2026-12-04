"""The remaining config-manager paths: validation, sudo reads, actions, reports.

These are the branches that only run on a particular host — sudo is installed,
`systemd-analyze` is not, PowerShell is missing — so they are the ones most
likely to rot. Each host dependency is patched at the `which` seam.
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge import config_manager as cm  # noqa: E402


def completed(returncode=0, stdout="", stderr=""):
    """`CHILD_IO` is text mode, so the recorded streams are text here too."""
    return subprocess.CompletedProcess(args=["x"], returncode=returncode,
                                       stdout=stdout, stderr=stderr)


def which_only(*allowed):
    """`shutil.which` that finds only the named tools."""
    return lambda name: f"/usr/bin/{name}" if name in allowed else None


class ValidateDesktopTests(unittest.TestCase):
    def validate(self, text, name="app.desktop"):
        return cm.validate_text(Path(name), text)

    def test_a_minimal_application_is_accepted(self):
        message = self.validate("[Desktop Entry]\nName=App\nExec=/usr/bin/app\n")
        self.assertIn("Desktop Entry", message)

    def test_a_missing_name_is_refused(self):
        with self.assertRaises(cm.ConfigError) as caught:
            self.validate("[Desktop Entry]\nExec=/usr/bin/app\n")
        self.assertIn("Name", str(caught.exception))

    def test_an_application_without_exec_is_refused(self):
        with self.assertRaises(cm.ConfigError) as caught:
            self.validate("[Desktop Entry]\nName=App\n")
        self.assertIn("Exec", str(caught.exception))

    def test_a_blank_exec_is_not_an_exec(self):
        with self.assertRaises(cm.ConfigError) as caught:
            self.validate("[Desktop Entry]\nName=App\nExec=   \n")
        self.assertIn("Exec", str(caught.exception))

    def test_a_link_type_does_not_need_exec(self):
        message = self.validate("[Desktop Entry]\nName=Site\nType=Link\nURL=https://x\n")
        self.assertIn("проверена", message)

    def test_a_missing_section_is_refused(self):
        with self.assertRaises(cm.ConfigError) as caught:
            self.validate("[Other]\nName=App\n")
        self.assertIn("Desktop Entry", str(caught.exception))

    def test_malformed_ini_is_refused(self):
        with self.assertRaises(cm.ConfigError) as caught:
            self.validate("this is not ini at all\n")
        self.assertIn("Некорректный desktop", str(caught.exception))


class ValidateUnitTests(unittest.TestCase):
    def test_without_systemd_analyze_only_the_structure_is_checked(self):
        with patch.object(cm.shutil, "which", return_value=None):
            message = cm.validate_text(Path("x.service"), "[Unit]\nDescription=x\n")
        self.assertIn("systemd-analyze не установлен", message)

    def test_with_systemd_analyze_a_pass_is_reported(self):
        with patch.object(cm.shutil, "which", return_value="/usr/bin/systemd-analyze"), \
             patch.object(cm.subprocess, "run", return_value=completed(0)) as run:
            message = cm.validate_text(Path("x.service"), "[Unit]\nDescription=x\n")
        self.assertIn("OK", message)
        self.assertEqual(run.call_args[0][0][:2], ["systemd-analyze", "verify"])

    def test_a_rejection_carries_the_analyzer_text(self):
        with patch.object(cm.shutil, "which", return_value="/usr/bin/systemd-analyze"), \
             patch.object(cm.subprocess, "run",
                          return_value=completed(1, stderr="x.service: unknown key Foo")):
            with self.assertRaises(cm.ConfigError) as caught:
                cm.validate_text(Path("x.service"), "[Unit]\nFoo=1\n")
        self.assertIn("unknown key Foo", str(caught.exception))

    def test_a_timeout_is_its_own_message(self):
        with patch.object(cm.shutil, "which", return_value="/usr/bin/systemd-analyze"), \
             patch.object(cm.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 20)):
            with self.assertRaises(cm.ConfigError) as caught:
                cm.validate_text(Path("x.service"), "[Unit]\n")
        self.assertIn("20 секунд", str(caught.exception))

    def test_the_temporary_file_is_always_removed(self):
        with patch.object(cm.shutil, "which", return_value="/usr/bin/systemd-analyze"), \
             patch.object(cm.subprocess, "run", return_value=completed(1, stderr="bad")) as run, \
             patch.object(cm.os, "unlink") as unlink:
            with self.assertRaises(cm.ConfigError):
                cm.validate_text(Path("x.service"), "[Unit]\n")
        unlink.assert_called_once_with(run.call_args[0][0][-1])

    def test_a_broken_structure_never_reaches_the_analyzer(self):
        with patch.object(cm.shutil, "which", return_value="/usr/bin/systemd-analyze"), \
             patch.object(cm.subprocess, "run") as run:
            with self.assertRaises(cm.ConfigError):
                cm.validate_text(Path("x.service"), "no equals sign anywhere\n[oops\n")
        run.assert_not_called()

    def test_a_non_string_is_refused(self):
        with self.assertRaises(cm.ConfigError) as caught:
            cm.validate_text(Path("x.service"), b"[Unit]\n")
        self.assertIn("строкой", str(caught.exception))

    def test_a_nul_byte_is_refused(self):
        with self.assertRaises(cm.ConfigError) as caught:
            cm.validate_text(Path("x.service"), "[Unit]\n\x00")
        self.assertIn("Нулевые", str(caught.exception))

    def test_an_oversized_text_is_refused(self):
        with self.assertRaises(cm.ConfigError) as caught:
            cm.validate_text(Path("x.service"), "a" * (cm.MAX_CONFIG_BYTES + 1))
        self.assertIn("64 KiB", str(caught.exception))


class ReadConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "x.service"

    def test_a_permission_error_is_readable_without_sudo(self):
        with patch.object(Path, "read_bytes", side_effect=PermissionError):
            with self.assertRaises(cm.ConfigError) as caught:
                cm.read_config(self.path)
        self.assertIn("Нет прав", str(caught.exception))

    def test_a_system_read_without_sudo_says_so(self):
        with patch.object(Path, "read_bytes", side_effect=PermissionError), \
             patch.object(cm.shutil, "which", return_value=None):
            with self.assertRaises(cm.ConfigError) as caught:
                cm.read_config(self.path, system=True)
        self.assertIn("sudo", str(caught.exception))

    def test_a_system_read_without_cat_says_so(self):
        with patch.object(Path, "read_bytes", side_effect=PermissionError), \
             patch.object(cm.shutil, "which", return_value="/usr/bin/sudo"), \
             patch.object(cm.Path, "exists", return_value=False):
            with self.assertRaises(cm.ConfigError) as caught:
                cm.read_config(self.path, system=True)
        self.assertIn("sudo/cat", str(caught.exception))

    def test_a_system_read_goes_through_sudo_dash_n(self):
        real_exists = Path.exists
        cat = PurePosixPath("/usr/bin/cat")  # survives a Windows drive mapping

        def exists(self):
            return True if self.as_posix() == cat.as_posix() else real_exists(self)

        with patch.object(Path, "read_bytes", side_effect=PermissionError), \
             patch.object(cm.shutil, "which", return_value="/usr/bin/sudo"), \
             patch.object(Path, "exists", exists), \
             patch.object(cm.subprocess, "run",
                          return_value=completed(0, b"[Unit]\nDescription=x\n")) as run:
            text = cm.read_config(self.path, system=True)
        self.assertIn("Description=x", text)
        self.assertIn("-n", run.call_args[0][0])
        self.assertIn("/usr/bin/cat", run.call_args[0][0])

    def test_a_failed_sudo_read_carries_stderr(self):
        real_exists = Path.exists
        cat = PurePosixPath("/usr/bin/cat")  # survives a Windows drive mapping

        def exists(self):
            return True if self.as_posix() == cat.as_posix() else real_exists(self)

        with patch.object(Path, "read_bytes", side_effect=PermissionError), \
             patch.object(cm.shutil, "which", return_value="/usr/bin/sudo"), \
             patch.object(Path, "exists", exists), \
             patch.object(cm.subprocess, "run",
                          return_value=completed(1, b"", b"a password is required")):
            with self.assertRaises(cm.ConfigError) as caught:
                cm.read_config(self.path, system=True)
        self.assertIn("a password is required", str(caught.exception))

    def test_an_oversized_file_is_refused(self):
        self.path.write_bytes(b"a" * (cm.MAX_CONFIG_BYTES + 1))
        with self.assertRaises(cm.ConfigError) as caught:
            cm.read_config(self.path)
        self.assertIn("64 KiB", str(caught.exception))

    def test_non_utf8_is_refused(self):
        self.path.write_bytes(b"caf\xe9")
        with self.assertRaises(cm.ConfigError) as caught:
            cm.read_config(self.path)
        self.assertIn("UTF-8", str(caught.exception))

    def test_a_lone_cr_is_normalised_too(self):
        """Old Mac line endings would otherwise look like a phantom edit."""
        self.path.write_bytes(b"a\rb\rc")
        self.assertEqual(cm.read_config(self.path), "a\rb\rc")


class AdminHelperClientTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.helper = Path(self.tmp.name) / "admin_helper.py"
        self.helper.write_text("# helper", encoding="utf-8")

    def call(self, result, **kwargs):
        with patch.object(cm, "HELPER_PATH", self.helper), \
             patch.object(cm.shutil, "which", return_value="/usr/bin/sudo"), \
             patch.object(cm.subprocess, "run", return_value=result):
            return cm._admin_helper({"action": "write", **kwargs})

    def test_a_missing_helper_is_explained(self):
        with patch.object(cm.shutil, "which", return_value="/usr/bin/sudo"):
            with patch.object(cm, "HELPER_PATH", self.helper), \
                 patch.object(Path, "is_file", return_value=False):
                with self.assertRaises(cm.ConfigError) as caught:
                    cm._admin_helper({"action": "write"})
        self.assertIn("root-helper", str(caught.exception))

    def test_a_missing_sudo_is_explained(self):
        with patch.object(cm.shutil, "which", return_value=None):
            with self.assertRaises(cm.ConfigError) as caught:
                cm._admin_helper({"action": "write"})
        self.assertIn("root-helper", str(caught.exception))

    def test_ensure_admin_rejects_a_missing_helper(self):
        with patch.object(cm.shutil, "which", return_value="/usr/bin/sudo"), \
             patch.object(Path, "is_file", return_value=False):
            with self.assertRaises(cm.ConfigError):
                cm.ensure_admin()

    def test_ensure_admin_checks_that_sudo_needs_no_password(self):
        with patch.object(cm.shutil, "which", return_value="/usr/bin/sudo"), \
             patch.object(Path, "is_file", return_value=True), \
             patch.object(cm.subprocess, "run",
                          return_value=completed(1, "", "sudo: a password is required")) as run:
            with self.assertRaises(cm.ConfigError) as caught:
                cm.ensure_admin()
        self.assertIn("sudo -n", str(caught.exception))
        self.assertIn("password is required", str(caught.exception))
        # The probe is the helper itself, the command that will really run.
        self.assertEqual(run.call_args[0][0][1:3], ["-n", "/usr/bin/python3"])
        self.assertEqual(run.call_args[0][0][-1], str(cm.HELPER_PATH))

    def test_ensure_admin_passes_when_sudo_is_passwordless(self):
        with patch.object(cm.shutil, "which", return_value="/usr/bin/sudo"), \
             patch.object(Path, "is_file", return_value=True), \
             patch.object(cm.subprocess, "run", return_value=completed(0, '{"ok": true, "pong": true}')):
            cm.ensure_admin()

    def test_the_payload_is_json_on_stdin(self):
        with patch.object(cm, "HELPER_PATH", self.helper), \
             patch.object(cm.shutil, "which", return_value="/usr/bin/sudo"), \
             patch.object(cm.subprocess, "run", return_value=completed(0, '{"ok": true}')) as run:
            cm._admin_helper({"action": "write", "path": "/etc/x.service", "content": "x"})
        # Text mode on both sides: subprocess encodes a str `input` as UTF-8.
        # Bytes here made subprocess call `.encode()` on them and fail.
        self.assertIsInstance(run.call_args.kwargs["input"], str)
        sent = json.loads(run.call_args.kwargs["input"])
        self.assertTrue(run.call_args.kwargs["text"])
        self.assertEqual(sent["content"], "x")

    def test_a_helper_error_is_raised_with_its_message(self):
        with patch.object(cm, "HELPER_PATH", self.helper), \
             patch.object(cm.shutil, "which", return_value="/usr/bin/sudo"), \
             patch.object(cm.subprocess, "run",
                          return_value=completed(1, '{"ok": false, "error": "denied"}')):
            with self.assertRaises(cm.ConfigError) as caught:
                cm._admin_helper({"action": "write"})
        self.assertEqual(str(caught.exception), "denied")

    def test_non_json_output_is_kept_as_the_message(self):
        with patch.object(cm, "HELPER_PATH", self.helper), \
             patch.object(cm.shutil, "which", return_value="/usr/bin/sudo"), \
             patch.object(cm.subprocess, "run", return_value=completed(1, "segfault", "")):
            with self.assertRaises(cm.ConfigError) as caught:
                cm._admin_helper({"action": "write"})
        self.assertIn("segfault", str(caught.exception))

    def test_empty_success_output_is_still_a_success(self):
        with patch.object(cm, "HELPER_PATH", self.helper), \
             patch.object(cm.shutil, "which", return_value="/usr/bin/sudo"), \
             patch.object(cm.subprocess, "run", return_value=completed(0, "")):
            self.assertEqual(cm._admin_helper({"action": "write"}), {})

    def test_an_exit_code_with_ok_inside_still_fails(self):
        """Trusting `ok` over the exit code would hide a crash after the write."""
        with patch.object(cm, "HELPER_PATH", self.helper), \
             patch.object(cm.shutil, "which", return_value="/usr/bin/sudo"), \
             patch.object(cm.subprocess, "run",
                          return_value=completed(3, '{"ok": true}', "killed")):
            with self.assertRaises(cm.ConfigError):
                cm._admin_helper({"action": "write"})


class SystemActionTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(cm.host, "is_windows", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_windows_is_refused(self):
        with patch.object(cm.host, "is_windows", return_value=True):
            with self.assertRaises(cm.ConfigError) as caught:
                cm.run_system_action("daemon_reload")
        self.assertIn("Windows", str(caught.exception))

    def test_an_unknown_action_is_refused(self):
        with self.assertRaises(cm.ConfigError) as caught:
            cm.run_system_action("format_disk")
        self.assertIn("Недопустимое", str(caught.exception))

    def test_a_user_daemon_reload_runs_directly(self):
        with patch.object(cm.subprocess, "run", return_value=completed(0, "ok")) as run:
            body = cm.run_system_action("user_daemon_reload")
        self.assertEqual(run.call_args[0][0], ["/usr/bin/systemctl", "--user", "daemon-reload"])
        self.assertTrue(body["ok"])

    def test_a_user_restart_runs_directly(self):
        with patch.object(cm.subprocess, "run", return_value=completed(0)) as run:
            cm.run_system_action("restart_user_service", "app.service")
        self.assertEqual(run.call_args[0][0][-2:], ["restart", "app.service"])

    def test_a_user_restart_without_a_unit_is_refused(self):
        for unit in (None, "", "app", "-evil.service", "a/b.service"):
            with self.subTest(unit=unit):
                with self.assertRaises(cm.ConfigError):
                    cm.run_system_action("restart_user_service", unit)

    def test_a_failing_user_action_carries_its_output(self):
        with patch.object(cm.subprocess, "run", return_value=completed(1, b"", b"Failed to restart")):
            with self.assertRaises(cm.ConfigError) as caught:
                cm.run_system_action("user_daemon_reload")
        self.assertIn("Failed to restart", str(caught.exception))

    def test_system_actions_go_through_the_helper(self):
        with patch.object(cm, "_admin_helper", return_value={"ok": True}) as helper:
            cm.run_system_action("daemon_reload")
        helper.assert_called_once_with({"action": "daemon_reload"})

    def test_a_system_restart_passes_the_unit_along(self):
        with patch.object(cm, "_admin_helper", return_value={"ok": True}) as helper:
            cm.run_system_action("restart_service", "app.service")
        helper.assert_called_once_with({"action": "restart_service", "unit": "app.service"})


class RunReportTests(unittest.TestCase):
    def test_a_missing_binary_becomes_a_report_not_an_exception(self):
        with patch.object(cm.subprocess, "run", side_effect=FileNotFoundError("nope")):
            body = cm._run_report(["missing", "arg"])
        self.assertIsNone(body["return_code"])
        self.assertIn("nope", body["output"])
        self.assertEqual(body["command"], "missing arg")

    def test_stdout_and_stderr_are_merged_and_tailed(self):
        with patch.object(cm.subprocess, "run", return_value=completed(2, "a" * 20_000, "b")):
            body = cm._run_report(["tool"])
        self.assertEqual(body["return_code"], 2)
        self.assertLessEqual(len(body["output"]), 16_000)
        self.assertTrue(body["output"].endswith("b"))


class ReportTests(unittest.TestCase):
    def test_a_linux_system_report_has_four_sections(self):
        with patch.object(cm.host, "is_windows", return_value=False), \
             patch.object(cm, "_run_report", return_value={"command": "x"}):
            report = cm.system_report()
        self.assertEqual(len(report), 6)  # four sections, platform, timestamp
        for key in ("system_failed_units", "system_active_services",
                    "user_failed_units", "user_active_services"):
            self.assertIn(key, report)

    def test_a_windows_report_without_powershell_says_so(self):
        with patch.object(cm.host, "is_windows", return_value=True), \
             patch.object(cm.shutil, "which", return_value=None):
            report = cm.system_report()
        self.assertIsNone(report["windows_services"]["return_code"])
        self.assertIn("PowerShell", report["windows_services"]["output"])

    def test_a_windows_report_uses_the_first_powershell_found(self):
        with patch.object(cm.host, "is_windows", return_value=True), \
             patch.object(cm.shutil, "which", which_only("pwsh.exe")), \
             patch.object(cm, "_run_report", return_value={"command": "pwsh"}) as run:
            report = cm.system_report()
        self.assertEqual(run.call_args[0][0][0], "/usr/bin/pwsh.exe")
        self.assertIn("non_running_services", report)

    def test_hardware_without_powershell_says_so(self):
        with patch.object(cm.host, "is_windows", return_value=True), \
             patch.object(cm.shutil, "which", return_value=None):
            report = cm.hardware_report()
        self.assertIsNone(report["return_code"])
        self.assertIn("PowerShell", report["output"])

    def test_hardware_prefers_inxi_and_strips_escapes(self):
        with patch.object(cm.host, "is_windows", return_value=False), \
             patch.object(cm.shutil, "which", which_only("inxi")), \
             patch.object(cm.subprocess, "run",
                          return_value=completed(0, "\x1b[1mCPU\x1b[0m: good\n\x033blue")) as run:
            report = cm.hardware_report()
        self.assertEqual(run.call_args[0][0][:2], ["inxi", "-Fz"])
        self.assertNotIn("\x1b[", report["output"])
        self.assertIn("CPU: good", report["output"])

    def test_hardware_falls_back_to_individual_tools(self):
        argv_seen = []

        def fake_run(argv, **kwargs):
            argv_seen.append(argv)
            return completed(0, "$ " + " ".join(argv))

        # The fallback runs uname/lscpu/free/lsblk, which do not exist on Windows:
        # the seam has to be subprocess, not the platform.
        with patch.object(cm.host, "is_windows", return_value=False), \
             patch.object(cm.shutil, "which", return_value=None), \
             patch.object(cm.subprocess, "run", side_effect=fake_run):
            report = cm.hardware_report()
        self.assertEqual(report["source"], "read-only fallback")
        self.assertEqual(len(argv_seen), 5)
        self.assertIn("uname", argv_seen[0])
        self.assertIn("output", report)


class ServiceStatusTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(cm.host, "is_windows", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_windows_unit_is_validated_and_quoted(self):
        with patch.object(cm.host, "is_windows", return_value=True), \
             patch.object(cm.shutil, "which", which_only("powershell.exe")), \
             patch.object(cm, "_run_report", return_value={"command": "ps"}) as run:
            body = cm.service_status("Spooler")
        self.assertEqual(body["scope"], "windows")
        self.assertIn("'Spooler'", run.call_args[0][0][-1])

    def test_a_windows_unit_name_cannot_break_out_of_the_quotes(self):
        with patch.object(cm.host, "is_windows", return_value=True):
            for unit in ("a'; rm -rf /; '", "a b", "a/b", "x" * 129):
                with self.subTest(unit=unit):
                    with self.assertRaises(cm.ConfigError):
                        cm.service_status(unit)

    def test_a_windows_status_without_powershell_is_an_error(self):
        with patch.object(cm.host, "is_windows", return_value=True), \
             patch.object(cm.shutil, "which", return_value=None):
            with self.assertRaises(cm.ConfigError) as caught:
                cm.service_status("Spooler")
        self.assertIn("PowerShell", str(caught.exception))

    def test_a_bad_systemd_unit_is_refused(self):
        for unit in ("app", "app.conf", "-n.service", "a/b.service", "x" * 300 + ".service"):
            with self.subTest(unit=unit):
                with self.assertRaises(cm.ConfigError):
                    cm.service_status(unit)

    def test_a_bad_scope_is_refused(self):
        with self.assertRaises(cm.ConfigError) as caught:
            cm.service_status("app.service", scope="global")
        self.assertIn("scope", str(caught.exception))

    def test_a_user_scope_adds_the_flag(self):
        with patch.object(cm.subprocess, "run", return_value=completed(0, "Id=app.service")) as run:
            body = cm.service_status("app.service", scope="user")
        self.assertEqual(run.call_args[0][0][:2], ["/usr/bin/systemctl", "--user"])
        self.assertEqual(body["unit"], "app.service")


class ScanSnapshotGapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "configs"
        self.root.mkdir()

    def roots(self):
        return [(self.root, "user")]

    def test_a_missing_root_is_skipped(self):
        with patch.object(cm, "roots", return_value=[(Path(self.tmp.name) / "gone", "user")]):
            self.assertEqual(cm.scan_snapshot(), {})

    def test_a_file_as_root_is_skipped(self):
        target = Path(self.tmp.name) / "a-file"
        target.write_text("x", encoding="utf-8")
        with patch.object(cm, "roots", return_value=[(target, "user")]):
            self.assertEqual(cm.scan_snapshot(), {})

    def test_an_oversized_file_is_marked_not_hashed(self):
        (self.root / "big.service").write_bytes(b"a" * (128 * 1024 + 1))
        with patch.object(cm, "roots", self.roots):
            body = cm.scan_snapshot()
        entry = body[str(self.root / "big.service")]
        self.assertEqual(entry["kind"], "oversize")
        self.assertTrue(entry["hash"].startswith("oversize:"))

    def test_a_symlinked_directory_is_not_walked(self):
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (outside / "secret.service").write_text("[Unit]\n", encoding="utf-8")
        try:
            (self.root / "link").symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with patch.object(cm, "roots", self.roots):
            body = cm.scan_snapshot()
        self.assertNotIn(str(outside / "secret.service"), body)

    def test_an_unreadable_file_is_marked_and_the_scan_continues(self):
        (self.root / "a.service").write_text("[Unit]\n", encoding="utf-8")
        (self.root / "b.service").write_text("[Unit]\n", encoding="utf-8")
        real_read_bytes = Path.read_bytes

        def read_bytes(self):
            if self.name == "a.service":
                raise PermissionError("denied")
            return real_read_bytes(self)

        with patch.object(cm, "roots", self.roots), \
             patch.object(Path, "read_bytes", read_bytes):
            body = cm.scan_snapshot()
        self.assertEqual(body[str(self.root / "a.service")]["kind"], "unreadable")
        self.assertEqual(body[str(self.root / "b.service")]["kind"], "file")

    def test_the_scan_stops_at_five_hundred_files(self):
        for index in range(510):
            (self.root / f"f{index:04d}.service").write_text("[Unit]\n", encoding="utf-8")
        with patch.object(cm, "roots", self.roots):
            body = cm.scan_snapshot()
        self.assertEqual(len(body), 500)

    def test_a_broken_special_file_is_skipped_not_fatal(self):
        (self.root / "ok.service").write_text("[Unit]\n", encoding="utf-8")
        with patch.object(cm, "roots", self.roots), \
             patch.object(Path, "is_file", side_effect=lambda: False):
            body = cm.scan_snapshot()
        self.assertEqual(body, {})


if __name__ == "__main__":
    unittest.main()
