import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nerveforge import admin_helper


class SafeSystemPathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root = base / "systemd"
        self.root.mkdir()
        self.p_roots = patch.object(admin_helper, "ROOTS", (self.root, base / "autostart"))
        self.p_roots.start()

    def tearDown(self):
        self.p_roots.stop()
        self.tmp.cleanup()

    def test_rejects_traversal_and_outside(self):
        for raw in ("../escape.service", "/etc/passwd"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                admin_helper.safe_system_path(raw)

    def test_accepts_direct_unit(self):
        path, root = admin_helper.safe_system_path(str(self.root / "demo.service"))
        self.assertEqual(path, self.root / "demo.service")
        self.assertEqual(root, self.root)

    def test_rejects_nested_and_wrong_suffix(self):
        nested = self.root / "nested"
        nested.mkdir()
        with self.assertRaises(ValueError):
            admin_helper.safe_system_path(str(nested / "demo.service"))
        with self.assertRaises(ValueError):
            admin_helper.safe_system_path(str(self.root / "demo.txt"))


class AdminHelperMainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root = base / "systemd"
        self.root.mkdir()
        self.p_roots = patch.object(admin_helper, "ROOTS", (self.root, base / "autostart"))
        self.p_roots.start()

    def tearDown(self):
        self.p_roots.stop()
        self.tmp.cleanup()

    def test_main_requires_root(self):
        with patch.object(admin_helper.os, "geteuid", return_value=1000, create=True):
            with self.assertRaises(SystemExit):
                admin_helper.main()

    def test_write_action_replaces_file(self):
        target = self.root / "demo.service"
        target.write_text("old", encoding="utf-8")
        payload = json.dumps({"action": "write", "path": str(target), "content": "new"}).encode("utf-8")
        fake_stdin = SimpleNamespace(buffer=SimpleNamespace(read=lambda size: payload))
        with patch.object(admin_helper.os, "geteuid", return_value=0, create=True), \
             patch.object(admin_helper.os, "chown", return_value=None, create=True), \
             patch.object(admin_helper.sys, "stdin", fake_stdin), \
             patch("builtins.print"):
            return_code = admin_helper.main()
        self.assertEqual(return_code, 0)
        self.assertEqual(target.read_text(encoding="utf-8"), "new")

    def test_unsupported_action_raises(self):
        payload = json.dumps({"action": "rm", "path": str(self.root / "demo.service")}).encode("utf-8")
        fake_stdin = SimpleNamespace(buffer=SimpleNamespace(read=lambda size: payload))
        with patch.object(admin_helper.os, "geteuid", return_value=0, create=True), \
             patch.object(admin_helper.sys, "stdin", fake_stdin):
            with self.assertRaises(ValueError):
                admin_helper.main()


if __name__ == "__main__":
    unittest.main()
