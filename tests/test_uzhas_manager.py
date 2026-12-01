import shlex
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nerveforge import platform_support as host
from nerveforge import uzhas_manager as uzhas


class UzhasManagerTests(unittest.TestCase):
    def test_command_runs_as_user(self):
        command = "Write-Output UZHAS_TEST_OK" if host.is_windows() else "printf UZHAS_TEST_OK"
        result = uzhas.run(command, 5, False)
        self.assertEqual(result["status"], "done")
        self.assertIn("UZHAS_TEST_OK", result["output"])
        self.assertFalse(result["sudo_requested"])

    def test_timeout_kills_process_group(self):
        command = "Start-Sleep -Seconds 2" if host.is_windows() else "sleep 2"
        result = uzhas.run(command, 1, False)
        self.assertEqual(result["status"], "timeout")
        self.assertEqual(result["return_code"], 124)

    def test_cancel_event_stops_running_process(self):
        command = "Start-Sleep -Seconds 15" if host.is_windows() else "sleep 15"
        cancel = threading.Event()
        timer = threading.Timer(0.5, cancel.set)
        timer.start()
        try:
            result = uzhas.run(command, 20, False, cancel_event=cancel)
        finally:
            timer.cancel()
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["return_code"], 130)

    def test_invalid_timeout_rejected(self):
        for value in (0, -1, 3601, True, "30"):
            with self.subTest(value=value), self.assertRaises(uzhas.UzhasError):
                uzhas.run("true", value, False)

    def test_sudo_must_be_boolean(self):
        with self.assertRaises(uzhas.UzhasError):
            uzhas.run("true", 5, "yes")


class SudoArgvTests(unittest.TestCase):
    def test_sudo_uses_end_of_options_and_preserves_command(self):
        with patch.object(host, "is_windows", return_value=False), \
             patch.object(uzhas.shutil, "which",
                          side_effect=lambda name: f"/usr/bin/{name}" if name in ("bash", "sudo") else None):
            argv = uzhas.build_argv("echo 'hello world'", "bash", sudo=True)
        self.assertEqual(argv, ["/usr/bin/sudo", "-n", "--", "/usr/bin/bash", "-c", "echo 'hello world'"])

    def test_su_quotes_shell_and_command(self):
        with patch.object(host, "is_windows", return_value=False), \
             patch.object(uzhas.shutil, "which",
                          side_effect=lambda name: f"/system/bin/{name}" if name in ("bash", "su") else None):
            argv = uzhas.build_argv("echo 'hello world'", "bash", sudo=True)
        self.assertEqual(argv[0], "/system/bin/su")
        self.assertEqual(argv[1], "-c")
        self.assertEqual(shlex.split(argv[2]), ["/system/bin/bash", "-c", "echo 'hello world'"])


if __name__ == "__main__":
    unittest.main()
