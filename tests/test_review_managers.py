"""Review stage 4 (managers): the root helper, config_manager, workspace_manager."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge import admin_helper as helper  # noqa: E402
from nerveforge import config_manager as cm  # noqa: E402
from nerveforge import workspace_manager as ws  # noqa: E402
from nerveforge.core import atomic, console  # noqa: E402

HELPER_SOURCE = ROOT / "src" / "nerveforge" / "admin_helper.py"
REAL_RUN = subprocess.run


class StandaloneHelperTests(unittest.TestCase):
    """The installer copies the helper alone; it must run that way."""

    def test_the_installed_copy_starts_without_the_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "admin_helper.py"
            shutil.copy2(HELPER_SOURCE, copy)
            env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
            p = REAL_RUN([sys.executable, str(copy)], input=b'{"action": "daemon_reload"}',
                         capture_output=True, timeout=30, cwd=tmp, env=env)
        stderr = p.stderr.decode("utf-8", "replace")
        self.assertNotIn("ImportError", stderr)
        self.assertNotIn("Traceback", stderr)
        # As a normal user it stops at the privilege check, which is the first
        # line of main(): everything above it (the imports) worked.
        self.assertIn("sudo", stderr)

    def test_it_imports_nothing_from_nerveforge(self):
        source = HELPER_SOURCE.read_text(encoding="utf-8")
        for line in source.splitlines():
            stripped = line.strip()
            if stripped.startswith(("import ", "from ")):
                self.assertNotIn("nerveforge", stripped)
                self.assertFalse(stripped.startswith("from ."), stripped)

    def test_the_repeated_constants_match_the_shared_ones(self):
        self.assertEqual(helper.CHILD_IO, console.CHILD_IO)
        self.assertEqual(helper.TEMP_PREFIX, atomic.TEMP_PREFIX)
        self.assertEqual(helper.UNIT_EXTS, cm.UNIT_SUFFIXES)
        self.assertEqual(set(helper.ROOTS), {cm.SYSTEMD_ROOT, cm.SYSTEM_AUTOSTART})

    def test_its_atomic_write_keeps_the_mode_and_leaves_no_litter(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "x.service"
            helper.atomic_write(target, b"[Unit]\n", mode=0o640)
            self.assertEqual(target.read_bytes(), b"[Unit]\n")
            if os.name != "nt":
                self.assertEqual(target.stat().st_mode & 0o777, 0o640)
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["x.service"])


class HelperRootExtensionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.systemd = base / "etc" / "systemd" / "system"
        self.autostart = base / "etc" / "xdg" / "autostart"
        self.systemd.mkdir(parents=True)
        self.autostart.mkdir(parents=True)
        patcher = patch.object(helper, "ROOTS", (self.systemd, self.autostart))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_system_autostart_entry_is_writable(self):
        """config_manager queues `.desktop` edits there; the helper refused all."""
        target, root = helper.safe_system_path(str(self.autostart / "app.desktop"))
        self.assertEqual((target, root), (self.autostart / "app.desktop", self.autostart))

    def test_each_root_keeps_its_own_kind_of_file(self):
        for raw in (self.autostart / "evil.service", self.systemd / "app.desktop"):
            with self.subTest(raw=str(raw)), self.assertRaises(ValueError):
                helper.safe_system_path(str(raw))


class HelperClientTests(unittest.TestCase):
    """`_admin_helper` against a real child process, not a recorded answer."""

    def test_the_payload_reaches_a_real_child_intact(self):
        echo = ("import sys, json; d = json.loads(sys.stdin.buffer.read().decode('utf-8')); "
                "print(json.dumps({'ok': True, 'echo': d}, ensure_ascii=False))")

        def run(argv, **kwargs):
            return REAL_RUN([sys.executable, "-c", echo], **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            fake_helper = Path(tmp) / "admin_helper.py"
            fake_helper.write_text("", encoding="utf-8")
            with patch.object(cm, "HELPER_PATH", fake_helper), \
                 patch.object(cm.shutil, "which", return_value="/usr/bin/sudo"), \
                 patch.object(cm.subprocess, "run", side_effect=run):
                result = cm._admin_helper({"action": "write", "content": "Описание=ü\n"})
        self.assertEqual(result["echo"]["content"], "Описание=ü\n")


class SudoReadTests(unittest.TestCase):
    def test_a_root_only_file_is_read_through_a_real_pipe(self):
        cat = PurePosixPath("/usr/bin/cat")
        real_exists = Path.exists
        body = "[Unit]\nDescription=Сервис\n"
        emit = f"import sys; sys.stdout.buffer.write({body.encode('utf-8')!r})"

        def exists(self):
            return True if self.as_posix() == cat.as_posix() else real_exists(self)

        def run(argv, **kwargs):
            return REAL_RUN([sys.executable, "-c", emit], **kwargs)

        with patch.object(Path, "read_bytes", side_effect=PermissionError), \
             patch.object(cm.shutil, "which", return_value="/usr/bin/sudo"), \
             patch.object(Path, "exists", exists), \
             patch.object(cm.subprocess, "run", side_effect=run):
            self.assertEqual(cm.read_config(Path("/etc/systemd/system/x.service"), system=True), body)

    def test_a_refusal_carries_the_decoded_reason(self):
        cat = PurePosixPath("/usr/bin/cat")
        real_exists = Path.exists

        def exists(self):
            return True if self.as_posix() == cat.as_posix() else real_exists(self)

        def run(argv, **kwargs):
            code = "import sys; sys.stderr.write('sudo: a password is required'); sys.exit(1)"
            return REAL_RUN([sys.executable, "-c", code], **kwargs)

        with patch.object(Path, "read_bytes", side_effect=PermissionError), \
             patch.object(cm.shutil, "which", return_value="/usr/bin/sudo"), \
             patch.object(Path, "exists", exists), \
             patch.object(cm.subprocess, "run", side_effect=run):
            with self.assertRaises(cm.ConfigError) as caught:
                cm.read_config(Path("/etc/systemd/system/x.service"), system=True)
        self.assertIn("a password is required", str(caught.exception))
        self.assertNotIn("b'", str(caught.exception))


class MissingBinaryReportTests(unittest.TestCase):
    def test_the_hardware_fallback_survives_missing_tools(self):
        def run(argv, **kwargs):
            if argv[0] in ("lscpu", "free", "lsblk"):
                raise FileNotFoundError(2, "No such file or directory", argv[0])
            return subprocess.CompletedProcess(argv, 0, "ok\n", "")

        with patch.object(cm.host, "is_windows", return_value=False), \
             patch.object(cm.shutil, "which", return_value=None), \
             patch.object(cm.subprocess, "run", side_effect=run):
            report = cm.hardware_report()
        self.assertEqual(report["source"], "read-only fallback")
        self.assertIn("$ uname -a\nok", report["output"])
        self.assertIn("No such file", report["output"])

    def test_service_status_without_systemctl_is_an_answer(self):
        with patch.object(cm.host, "is_windows", return_value=False), \
             patch.object(cm.subprocess, "run", side_effect=FileNotFoundError(2, "No such file")):
            result = cm.service_status("ssh.service")
        self.assertIsNone(result["return_code"])
        self.assertIn("No such file", result["output"])


class PublicAssetDotfileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name) / "ws"
        patcher = patch.object(ws, "ROOT", root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_listed_dotfiles_are_accepted_by_the_json_drop_box(self):
        for name in (".gitignore", ".editorconfig", "prod.env.example"):
            with self.subTest(name=name):
                self.assertEqual(ws.create_public_asset(name, "x\n")["path"], name)

    def test_unlisted_names_are_still_refused(self):
        for name in (".env", ".bashrc", "notes.example", "run.exe"):
            with self.subTest(name=name), self.assertRaises(ws.WorkspaceError):
                ws.create_public_asset(name, "x\n")


if __name__ == "__main__":
    unittest.main()
