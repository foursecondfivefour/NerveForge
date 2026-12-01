"""The root-owned helper: the narrowest door into the system.

Everything here runs as an ordinary user, so the helper's own privilege check
is patched on purpose. What is asserted is the *filtering*: which paths, which
unit names and which actions are allowed through. Every refusal is a control,
so each one gets a test rather than a comment.
"""
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge import admin_helper as helper  # noqa: E402


class RootsCase(unittest.TestCase):
    """The real roots are /etc/...; swap them for a sandbox of the same shape."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.systemd = self.base / "etc" / "systemd" / "system"
        self.autostart = self.base / "etc" / "xdg" / "autostart"
        self.systemd.mkdir(parents=True)
        self.autostart.mkdir(parents=True)
        self.p_roots = patch.object(helper, "ROOTS", (self.systemd, self.autostart))
        self.p_roots.start()
        self.addCleanup(self.p_roots.stop)


class SafeSystemPathTests(RootsCase):
    def test_a_unit_in_an_approved_root_resolves(self):
        target, root = helper.safe_system_path(str(self.systemd / "thing.service"))
        self.assertEqual(target, self.systemd / "thing.service")
        self.assertEqual(root, self.systemd)

    def test_every_unit_extension_is_accepted(self):
        for suffix in (".service", ".timer", ".socket", ".path", ".target", ".mount", ".automount"):
            with self.subTest(suffix=suffix):
                target, _ = helper.safe_system_path(str(self.systemd / f"unit{suffix}"))
                self.assertEqual(target.suffix, suffix)

    def test_a_non_unit_extension_is_refused(self):
        for name in ("notes.txt", "unit.conf", "unit", "unit.service.bak"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError) as caught:
                    helper.safe_system_path(str(self.systemd / name))
                self.assertIn("extension", str(caught.exception))

    def test_only_direct_children_are_allowed(self):
        """A helper that writes subdirectories is a general-purpose root writer:
        the unit would be in a place systemd never reads."""
        nested = self.systemd / "sub" / "evil.service"
        nested.parent.mkdir()
        with self.assertRaises(ValueError) as caught:
            helper.safe_system_path(str(nested))
        self.assertIn("direct children", str(caught.exception))

    def test_traversal_and_relative_paths_are_refused(self):
        for raw in ("../../../etc/shadow.service", "etc/systemd/system/x.service",
                    str(self.systemd) + "/../system/x.service"):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    helper.safe_system_path(raw)

    def test_a_nul_byte_gets_its_own_message(self):
        with self.assertRaises(ValueError) as caught:
            helper.safe_system_path(str(self.systemd / "x.service") + "\x00")
        self.assertIn("NUL", str(caught.exception))

    def test_a_path_outside_every_root_is_refused(self):
        for raw in ("/tmp/x.service", "/etc/passwd", str(self.base / "x.service")):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    helper.safe_system_path(raw)

    def test_a_symlinked_root_is_refused(self):
        """A symlinked root means the "approved" directory is not what it says."""
        link = self.base / "linked"
        try:
            link.symlink_to(self.systemd, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with patch.object(helper, "ROOTS", (link, self.autostart)):
            with self.assertRaises(ValueError):
                helper.safe_system_path(str(link / "thing.service"))

    def test_an_existing_symlink_as_the_destination_is_refused(self):
        outside = self.base / "outside.conf"
        outside.write_text("x", encoding="utf-8")
        link = self.systemd / "thing.service"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with self.assertRaises(ValueError):
            helper.safe_system_path(str(link))

    def test_an_existing_directory_as_the_destination_is_refused(self):
        (self.systemd / "adir.service").mkdir()
        with self.assertRaises(ValueError) as caught:
            helper.safe_system_path(str(self.systemd / "adir.service"))
        self.assertIn("regular file", str(caught.exception))

    def test_the_root_itself_is_not_a_unit(self):
        """`safe_system_path(root)` must fail cleanly rather than resolving to
        the directory and reporting a missing file."""
        with self.assertRaises(ValueError):
            helper.safe_system_path(str(self.systemd))

    def test_an_existing_regular_file_is_accepted(self):
        (self.systemd / "thing.service").write_text("[Unit]\n", encoding="utf-8")
        target, _ = helper.safe_system_path(str(self.systemd / "thing.service"))
        self.assertTrue(target.is_file())


class MainCase(unittest.TestCase):
    def setUp(self):
        self.stdin = io.BytesIO()
        self.stdout = io.StringIO()
        self.patches = [
            patch.object(helper.os, "geteuid", return_value=0, create=True),
            patch.object(helper.sys, "stdin", type("S", (), {"buffer": self.stdin})()),
            patch("sys.stdout", self.stdout),
            patch.object(helper, "safe_system_path", return_value=(Path("/etc/x.service"), Path("/etc"))),
            patch.object(helper, "atomic_write"),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def call(self, payload):
        self.stdin.seek(0)
        self.stdin.truncate()
        if isinstance(payload, dict):
            payload = json.dumps(payload)
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        self.stdin.write(payload)
        self.stdin.seek(0)
        return helper.main()

    def answer(self):
        return json.loads(self.stdout.getvalue().strip().splitlines()[-1])


class MainPrivilegeTests(MainCase):
    def test_a_non_root_invocation_is_refused_before_reading_anything(self):
        with patch.object(helper.os, "geteuid", return_value=1000, create=True):
            with patch.object(helper.sys, "stdin", type("S", (), {"buffer": MagicMock()})()) as fake:
                del fake
            with self.assertRaises(SystemExit) as caught:
                helper.main()
        self.assertIn("sudo", str(caught.exception))

    def test_an_overlong_request_is_refused_without_parsing(self):
        with self.assertRaises(SystemExit) as caught:
            self.call(b"{" + b"x" * (helper.MAX_BYTES + 10))
        self.assertIn("too large", str(caught.exception))


class MainWriteTests(MainCase):
    def test_a_write_is_atomic_and_root_owned(self):
        with patch.object(helper, "atomic_write") as atomic_write:
            code = self.call({"action": "write", "path": "/etc/x.service", "content": "[Unit]\n"})
        self.assertEqual(code, 0)
        atomic_write.assert_called_once()
        self.assertEqual(atomic_write.call_args.kwargs, {"uid": 0, "gid": 0})
        body = self.answer()
        self.assertTrue(body["ok"])
        self.assertEqual(body["bytes"], len("[Unit]\n"))

    def test_non_text_content_is_refused(self):
        for content in (None, 5, ["a"], {"b": 1}):
            with self.subTest(content=content):
                with self.assertRaises(ValueError) as caught:
                    self.call({"action": "write", "path": "/etc/x.service", "content": content})
                self.assertIn("content must be text", str(caught.exception))

    def test_the_request_ceiling_is_the_only_size_check_needed(self):
        """JSON is never shorter than the text inside it, so the stdin ceiling
        covers the written content too — one limit, not two that can drift."""
        with patch.object(helper, "atomic_write") as atomic_write:
            with self.assertRaises(SystemExit) as caught:
                self.call({"action": "write", "path": "/etc/x.service",
                           "content": "a" * helper.MAX_BYTES})
        self.assertIn("too large", str(caught.exception))
        atomic_write.assert_not_called()

    def test_the_path_is_validated_before_the_content(self):
        with patch.object(helper, "safe_system_path", side_effect=ValueError("bad path")):
            with self.assertRaises(ValueError) as caught:
                self.call({"action": "write", "path": "/etc/passwd", "content": "x"})
        self.assertIn("bad path", str(caught.exception))

    def test_a_missing_path_is_validated_as_an_empty_string(self):
        with patch.object(helper, "safe_system_path", side_effect=ValueError("outside")) as check:
            with self.assertRaises(ValueError):
                self.call({"action": "write", "content": "x"})
        check.assert_called_once_with("")


class MainActionTests(MainCase):
    def test_an_unknown_action_is_refused(self):
        for action in ("exec", "delete", "", None):
            with self.subTest(action=action):
                with self.assertRaises(ValueError) as caught:
                    self.call({"action": action})
                self.assertIn("unsupported action", str(caught.exception))

    def test_a_missing_action_does_not_run_anything(self):
        with patch.object(helper.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                self.call({})
        run.assert_not_called()

    def test_daemon_reload_runs_the_fixed_command(self):
        with patch.object(helper.subprocess, "run",
                          return_value=subprocess.CompletedProcess([], 0, "ok", "")) as run:
            code = self.call({"action": "daemon_reload"})
        self.assertEqual(code, 0)
        self.assertEqual(run.call_args[0][0], ["/usr/bin/systemctl", "daemon-reload"])

    def test_daemon_reload_reports_a_failure_code(self):
        with patch.object(helper.subprocess, "run",
                          return_value=subprocess.CompletedProcess([], 1, "", "no such unit")):
            code = self.call({"action": "daemon_reload"})
        self.assertEqual(code, 1)
        body = self.answer()
        self.assertFalse(body["ok"])
        self.assertIn("no such unit", body["output"])

    def test_restart_runs_the_named_unit(self):
        with patch.object(helper.subprocess, "run",
                          return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
            code = self.call({"action": "restart_service", "unit": "nerveforge.service"})
        self.assertEqual(code, 0)
        self.assertEqual(run.call_args[0][0], ["/usr/bin/systemctl", "restart", "nerveforge.service"])
        self.assertEqual(self.answer()["unit"], "nerveforge.service")

    def test_restart_rejects_anything_that_is_not_a_unit_name(self):
        """This is the last line of defence before `systemctl` as root, so it
        must not accept flags, paths or shell metacharacters."""
        for unit in ("", "nerveforge", "a/b.service", "-rf.service", "x; rm -rf /.service",
                     "unit.timer", "unit.service ", " unit.service", "unit.service\n",
                     "$(id).service", "`id`.service"):
            with self.subTest(unit=unit):
                with self.assertRaises(ValueError) as caught:
                    self.call({"action": "restart_service", "unit": unit})
                self.assertIn("invalid system service unit name", str(caught.exception))

    def test_restart_accepts_templates_and_instances(self):
        for unit in ("getty@tty1.service", "nf@a-b_c.service", "a.b.service"):
            with self.subTest(unit=unit), \
                 patch.object(helper.subprocess, "run",
                              return_value=subprocess.CompletedProcess([], 0, "", "")):
                self.assertEqual(self.call({"action": "restart_service", "unit": unit}), 0)

    def test_a_missing_unit_is_refused_not_defaulted(self):
        with patch.object(helper.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                self.call({"action": "restart_service"})
        run.assert_not_called()

    def test_the_output_tail_is_bounded(self):
        """A chatty unit must not be able to fill the caller's buffer."""
        noisy = subprocess.CompletedProcess([], 0, "x" * 20_000, "y" * 20_000)
        with patch.object(helper.subprocess, "run", return_value=noisy):
            self.call({"action": "daemon_reload"})
        self.assertLessEqual(len(self.answer()["output"]), 8000)


class EntryPointTests(unittest.TestCase):
    """The `__main__` guard turns an exception into JSON, not a traceback."""

    def run_as_main(self, payload, run=None):
        """run_module re-imports the file, so patch the shared modules it uses
        (os, subprocess) rather than the already-imported copy."""
        import runpy
        stdin = type("S", (), {"buffer": io.BytesIO(json.dumps(payload).encode())})()
        out = io.StringIO()
        patches = [patch.object(helper.os, "geteuid", return_value=0, create=True),
                   patch.object(helper.sys, "stdin", stdin),
                   patch("sys.stdout", out)]
        if run is not None:
            patches.append(patch.object(helper.subprocess, "run", return_value=run))
        for item in patches:
            item.start()
        try:
            with self.assertRaises(SystemExit) as caught:
                runpy.run_module("nerveforge.admin_helper", run_name="__main__")
        finally:
            for item in reversed(patches):
                item.stop()
        return caught.exception.code, out.getvalue()

    def test_a_failure_prints_json_and_exits_one(self):
        code, out = self.run_as_main({"action": "delete everything"})
        self.assertEqual(code, 1)
        body = json.loads(out)
        self.assertFalse(body["ok"])
        self.assertIn("unsupported action", body["error"])

    def test_every_failure_is_a_json_body(self):
        """The caller parses stdout; a traceback would look like a crash."""
        for payload in ({}, {"action": "write"}, {"action": "restart_service"}):
            with self.subTest(payload=payload):
                code, out = self.run_as_main(payload)
                self.assertEqual(code, 1)
                self.assertIn("ok", json.loads(out))

    def test_a_success_exits_zero(self):
        code, out = self.run_as_main({"action": "daemon_reload"},
                                     run=subprocess.CompletedProcess([], 0, "", ""))
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["ok"])

    def test_the_helper_never_imports_the_service_layer(self):
        """It is installed as a standalone file under sudo; importing the app
        would give a root process the whole bridge."""
        source = Path(helper.__file__).read_text(encoding="utf-8")
        for forbidden in ("approval", "workspace_manager", "http", "bridge"):
            self.assertNotIn(f"import {forbidden}", source)
            self.assertNotIn(f"from .{forbidden}", source)


if __name__ == "__main__":
    unittest.main()
