"""Review stage 9 (installer and setup scripts)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.installer import apps, cli  # noqa: E402


class WindowsCommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    @unittest.skipUnless(os.name == "nt", "the name is chosen for Windows")
    def test_the_command_on_path_is_a_cmd_file(self):
        local = self.root / ".local" / "bin"
        local.mkdir(parents=True)
        with mock.patch.dict(os.environ, {"PATH": str(local)}), \
             mock.patch.dict(os.environ, {"LOCALAPPDATA": ""}), \
             mock.patch.object(Path, "home", return_value=self.root):
            self.assertEqual(apps.command_targets(), local / "nerveforge.cmd")

    def test_a_batch_launcher_is_never_named_like_an_executable(self):
        # The source is the contract on POSIX hosts, where `os.name` cannot be
        # faked without breaking pathlib: a `.exe` name for a batch file is
        # what made the Windows command unrunnable.
        source = Path(apps.__file__).read_text(encoding="utf-8")
        self.assertIn('"nerveforge.cmd" if os.name == "nt"', source)
        self.assertNotIn('name = "nerveforge.exe"', source)

    def test_uninstall_removes_the_shim_and_its_script(self):
        target = self.root / "bin" / "nerveforge.cmd"
        apps.write_launcher(target, ROOT, sys.executable)
        script = target.with_suffix(".py")
        self.assertTrue(target.is_file() and script.is_file())
        with mock.patch.object(apps, "command_targets", return_value=target), \
             mock.patch.object(apps, "remove_shortcut", return_value=[]), \
             mock.patch("nerveforge.paths.data_dir", return_value=self.root / "data"):
            report = cli.uninstall()
        self.assertFalse(target.exists())
        self.assertFalse(script.exists())
        command = next(step for step in report.steps if step.key == "command")
        self.assertIn("nerveforge.py", command.detail)


class SetupScriptTests(unittest.TestCase):
    def test_the_windows_python_probe_cannot_abort_the_script(self):
        text = (ROOT / "setup_windows.ps1").read_text(encoding="utf-8")
        probe = text[text.index("function Find-Python"):text.index("$Python = Find-Python")]
        self.assertIn("try {", probe)
        self.assertIn("$ErrorActionPreference = 'Continue'", probe)
        self.assertIn("catch {", probe)
        # ... and the strict mode is restored for the rest of the script.
        self.assertIn("finally {", probe)
        self.assertIn("$ErrorActionPreference = 'Stop'", probe)


if __name__ == "__main__":
    unittest.main()
