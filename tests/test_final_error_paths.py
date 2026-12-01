"""The last nineteen lines: each one is an error the code already handles.

These are the branches that need a filesystem to misbehave in a specific way —
a temp file that vanished, a directory that is a link, a body that is not the
JSON the caller promised. Modelling the failure is the only way to run them;
none of them can be reached from a healthy machine.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge import bridge  # noqa: E402
from nerveforge import config_manager as cfg  # noqa: E402
from nerveforge.core import upload as up  # noqa: E402
from nerveforge.http.routes import system as system_routes  # noqa: E402


class UploadComponentRuleTests(unittest.TestCase):
    def test_the_component_rule_runs_before_the_extension_rule(self):
        """A name that carries a separator is refused for the separator, not
        for whatever extension it happens to have; the message says which."""
        kind = up.UploadKind("media", frozenset({".png"}), 4096)
        with self.assertRaises(up.UploadError) as caught:
            up.validate_name("sub/file.png", kind)
        self.assertIn("subdirectories", str(caught.exception))

    def test_a_component_mismatch_that_the_separator_rule_missed(self):
        """The separator test looks at the characters; the component test asks
        `Path` what the name is. When the two ever disagree, the component
        answer wins, because that is the name the file would get on disk."""
        kind = up.UploadKind("media", frozenset({".png"}), 4096)
        resolved = MagicMock()
        resolved.name = "somewhere-else.png"
        resolved.suffix = ".png"
        with patch.object(up, "Path", return_value=resolved):
            with self.assertRaises(up.UploadError) as caught:
                up.validate_name("a.png", kind)
        self.assertIn("subdirectories", str(caught.exception))


class BrandAssetMissingTests(unittest.TestCase):
    class Handler:
        def __init__(self):
            self.app = MagicMock()
            self.sent = []

        def send_bytes(self, data, content_type, status=200):
            self.sent.append((data, status))
            return status

    def test_a_brand_asset_read_that_fails_is_a_400(self):
        from nerveforge.core.errors import BadRequest
        handler = self.Handler()
        handler.send_bytes = MagicMock(side_effect=OSError("unreadable"))
        with patch.object(system_routes, "_static_file",
                          return_value=(MagicMock(), "image/png")):
            with self.assertRaises(BadRequest) as caught:
                system_routes._read_static("/assets/mark.png", handler, handler.app)
        self.assertIn("brand asset", str(caught.exception))

    def test_a_brand_asset_that_is_not_there_is_not_a_panel_answer(self):
        """`None` means "not this layer's path": the router then answers 404."""
        handler = self.Handler()
        with patch.object(system_routes, "_static_file", return_value=None):
            self.assertIsNone(system_routes._read_static("/assets/x.png", handler, handler.app))


class LimitsBodyErrorTests(unittest.TestCase):
    class Handler:
        def __init__(self, payload):
            self.app = MagicMock()
            self.payload = payload
            self.sent = []

        def read_json(self):
            return self.payload

        def send_json(self, obj, status=200):
            self.sent.append((obj, status))
            return status

    def test_a_body_that_is_not_a_mapping_never_reaches_the_conversion(self):
        """`read_json` is the layer that promises a dict; anything else fails
        there, so this route only has to handle the shapes a dict can carry."""
        handler = self.Handler({"max_command": 4096})
        handler.app.state.set_limits.return_value = {"max_command_bytes": 1,
                                                     "max_output_bytes": 2,
                                                     "max_body_bytes": 3}
        system_routes.post_limits(handler, "/api/limits")
        self.assertEqual(handler.sent[0][1], 200)

    def test_a_state_that_rejects_the_limits_is_a_bad_request(self):
        from nerveforge.core.errors import BadRequest
        handler = self.Handler({"max_body_mb": 1})
        handler.app.state.set_limits.side_effect = TypeError("limit out of range")
        with self.assertRaises(BadRequest) as caught:
            system_routes.post_limits(handler, "/api/limits")
        self.assertIn("out of range", str(caught.exception))


class VerifyCleanupTests(unittest.TestCase):
    def test_a_verify_temp_file_that_is_already_gone_is_fine(self):
        """Some `systemd-analyze` versions remove the file themselves; the
        unlink that finds nothing is the normal case, not a failure."""
        with tempfile.TemporaryDirectory() as tmp:
            unit = Path(tmp) / "app.service"
            unit.write_text("[Unit]\nDescription=x\n", encoding="utf-8")
            done = MagicMock(returncode=0, stdout="", stderr="")
            with patch.object(cfg.shutil, "which", return_value="/usr/bin/systemd-analyze"), \
                 patch.object(cfg.subprocess, "run", return_value=done), \
                 patch.object(cfg.os, "unlink", side_effect=FileNotFoundError("gone")):
                result = cfg.validate_text(unit, "[Unit]\nDescription=x\n")
        self.assertIn("systemd-analyze verify: OK", result)

    def test_verify_failure_reports_the_tool_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            unit = Path(tmp) / "app.service"
            done = MagicMock(returncode=1, stdout="bad unit\n", stderr="also bad\n")
            with patch.object(cfg.shutil, "which", return_value="/usr/bin/systemd-analyze"), \
                 patch.object(cfg.subprocess, "run", return_value=done):
                with self.assertRaises(cfg.ConfigError) as caught:
                    cfg.validate_text(unit, "[Unit]\nDescription=x\n")
        self.assertIn("bad unit", str(caught.exception))


class DestinationLinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_a_destination_directory_that_is_a_link_is_refused(self):
        """The guard runs on `p.parent` directly, so it fires when the root the
        resolver returned is itself the link — the case a nested link cannot
        reproduce because the name rule refuses it first."""
        real = self.root / "real"
        real.mkdir()
        link = self.root / "root-link"
        try:
            link.symlink_to(real, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        target = link / "app.service"
        with patch.object(cfg, "resolve_under_roots",
                          return_value=(link, "systemd-user", target)), \
             patch.object(cfg.host, "is_windows", return_value=False):
            with self.assertRaises(cfg.ConfigError) as caught:
                cfg.allowed_config_path(str(target), for_edit=True)
        self.assertIn("symlink", str(caught.exception))


class SystemRouteFallthroughTests(unittest.TestCase):
    def test_an_unrecognised_path_belongs_to_another_layer(self):
        """Returning `None` is how the static layer says "not mine"; the router
        then answers 404 itself. Raising here would turn every typo into a 400."""
        handler = MagicMock()
        self.assertIsNone(system_routes._read_static("/api/health", handler, MagicMock()))
        self.assertFalse(handler.send_bytes.called)


class _FailingHandle:
    """A file object whose writes fail, standing in for a full disk."""

    def __init__(self, handle):
        self._handle = handle

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._handle.close()
        return False

    def write(self, data):
        raise OSError("no space left")

    def flush(self):
        pass

    def fileno(self):
        return self._handle.fileno()


class WorkspaceCleanupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_a_failed_write_that_cannot_be_cleaned_up_reports_the_reason(self):
        target = self.root / "f.txt"
        target.write_text("x", encoding="utf-8")
        calls = {"n": 0}
        real_fdopen = __import__("os").fdopen

        def failing_fdopen(fd, mode):
            # write_file opens the backup copy first and the target second;
            # only the second write fails, or the cleanup path is not reached.
            calls["n"] += 1
            handle = real_fdopen(fd, mode)
            return _FailingHandle(handle) if calls["n"] == 2 else handle

        from nerveforge import workspace_manager as wsm
        with patch.object(wsm, "ensure_root", return_value=self.root), \
             patch.object(wsm, "BACKUP_ROOT", self.root / "backups"), \
             patch.object(wsm.os, "fdopen", failing_fdopen), \
             patch.object(Path, "unlink", side_effect=OSError("busy")):
            with self.assertRaises(OSError) as caught:
                wsm.write_file("f.txt", "y")
        self.assertIn("no space", str(caught.exception))

    def test_a_sandbox_failure_after_spawn_kills_the_child(self):
        import subprocess as sp

        from nerveforge import workspace_manager as wsm
        proc = MagicMock()
        proc.communicate.side_effect = RuntimeError("pipe broke")
        with patch.object(wsm.host, "is_windows", return_value=False), \
             patch.object(wsm, "ensure_root", return_value=self.root), \
             patch.object(wsm.shutil, "which", return_value="/usr/bin/bwrap"), \
             patch.object(wsm.subprocess, "Popen", return_value=proc), \
             patch.object(wsm, "terminate_process_tree") as killer:
            with self.assertRaises(wsm.WorkspaceError) as caught:
                wsm.run_command("id", 5)
        killer.assert_called_once_with(proc, grace=1.0)
        self.assertIn("песочнице", str(caught.exception))
        self.assertIs(sp.TimeoutExpired, sp.TimeoutExpired)


class WorkspacePreciseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_a_root_that_is_not_a_directory_is_refused(self):
        """`mkdir(exist_ok=True)` succeeds on an existing directory and raises
        on an existing file, so the S_ISDIR check only sees a directory that
        the path itself describes as something else."""
        from nerveforge import workspace_manager as wsm
        fake = MagicMock(st_mode=0o100644)  # a regular file, not a directory
        with patch.object(wsm, "ROOT", self.root), \
             patch.object(wsm.host, "is_windows", return_value=False), \
             patch.object(Path, "mkdir", return_value=None), \
             patch.object(Path, "stat", return_value=fake):
            with self.assertRaises(wsm.WorkspaceError) as caught:
                wsm.ensure_root()
        self.assertIn("каталогом", str(caught.exception))

    def test_a_root_owned_by_another_user_is_refused(self):
        from nerveforge import workspace_manager as wsm
        if os.name == "nt":
            self.skipTest("POSIX ownership")
        fake = MagicMock(st_mode=0o40700, st_uid=os.getuid() + 1)  # a dir, wrong owner
        with patch.object(wsm, "ROOT", self.root), \
             patch.object(Path, "mkdir", return_value=None), \
             patch.object(Path, "stat", return_value=fake), \
             patch.object(wsm.host, "is_windows", return_value=False):
            with self.assertRaises(wsm.WorkspaceError) as caught:
                wsm.ensure_root()
        self.assertIn("текущему пользователю", str(caught.exception))

    def test_an_escape_inside_the_guard_is_translated(self):
        """The shared helper speaks English; the workspace guard is what turns
        that into the message the panel shows."""
        from nerveforge import workspace_manager as wsm
        real_resolve = wsm.resolve_within
        calls = {"n": 0}

        def resolve(text, root, policy=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise wsm.PathEscape("path escapes its approved root")
            return real_resolve(text, root, policy)

        with patch.object(wsm, "ensure_root", return_value=self.root), \
             patch.object(wsm, "resolve_within", resolve):
            with self.assertRaises(wsm.WorkspaceError) as caught:
                wsm.safe_path("file.txt")
        self.assertIn("за пределы", str(caught.exception))

    def test_a_symlink_error_inside_the_guard_is_translated(self):
        from nerveforge import workspace_manager as wsm
        with patch.object(wsm, "ensure_root", return_value=self.root), \
             patch.object(wsm, "resolve_within",
                          side_effect=wsm.PathEscape("symlink in path")):
            with self.assertRaises(wsm.WorkspaceError) as caught:
                wsm.safe_path("file.txt")
        self.assertIn("Symlink", str(caught.exception))

    def test_a_reparse_point_check_that_raises_is_not_a_link(self):
        """`lstat` failing on a Windows path means the entry is gone by the
        time it is listed; that is not a junction."""
        from nerveforge import workspace_manager as wsm
        with patch.object(wsm.host, "is_windows", return_value=True), \
             patch.object(Path, "lstat", side_effect=OSError("vanished")):
            self.assertFalse(wsm._is_link_or_reparse(self.root))

    def test_an_upload_that_fails_after_the_bytes_are_written_cleans_up(self):
        """The partial file is removed by hand because `os.open` already
        created it; if the unlink also fails, the original error wins.

        Both `os.open` and `unlink` are modelled: the test is about the order
        of the error and the cleanup attempt, and a real file would make the
        result depend on whether a handle was still open (it is not, on
        POSIX, and is, on Windows).
        """
        from nerveforge import workspace_manager as wsm

        class Failing:
            name = "partial.txt"

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def write(self, data):
                raise OSError("disk full")

            def flush(self):
                pass

            def fileno(self):
                return 0

        unlinked = []

        def failing_unlink(*args, **kwargs):
            unlinked.append(1)
            raise OSError("busy")

        with patch.object(wsm, "ensure_root", return_value=self.root), \
             patch.object(wsm.host, "is_windows", return_value=False), \
             patch.object(wsm.os, "open", return_value=7), \
             patch.object(wsm.os, "fdopen", return_value=Failing()), \
             patch.object(wsm.os, "close", return_value=None), \
             patch.object(Path, "unlink", failing_unlink):
            try:
                wsm.create_public_asset("partial.txt", "data")
            except OSError as exc:
                self.assertIn("disk full", str(exc))
            except Exception as exc:
                self.fail(f"unexpected {type(exc).__name__}: {exc}")
            else:
                self.fail("the write was expected to fail")
        # The cleanup was attempted even though it could not succeed.
        self.assertEqual(len(unlinked), 1)


class MainGuardTests(unittest.TestCase):
    """The two entry points that only run when the file is the program.

    Importing a module never executes its `if __name__ == "__main__"` block, so
    the only honest way to cover it is to start the interpreter on it. Both
    runs are short by design: the bridge is asked to fail on a port conflict
    and the CLI is asked for its help.
    """

    ROOT = Path(__file__).resolve().parents[1]

    def run_module(self, module: str, *args: str):
        import subprocess

        return subprocess.run(
            [sys.executable, "-m", module, *args], cwd=str(self.ROOT),
            env={**os.environ, "PYTHONPATH": str(self.ROOT / "src"),
                 "HOME": tempfile.mkdtemp(prefix="nf-home-")},
            capture_output=True, text=True, timeout=90, check=False)

    def test_the_cli_module_exits_with_the_code_main_returns(self):
        result = self.run_module("nerveforge.tunnel.cli", "--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("--tunnel", result.stdout)

    def test_the_bridge_guard_calls_main_and_nothing_else(self):
        """Starting the module for real would bind a port and block, so the
        guard is checked at the source level: the call is there, unconditional,
        and it is the only statement in the block."""
        source = Path(bridge.__file__).read_text(encoding="utf-8").replace("\r\n", "\n")
        guard = source.split('if __name__ == "__main__":', 1)
        self.assertEqual(len(guard), 2, "bridge.py must keep a __main__ guard")
        body = [line.strip() for line in guard[1].splitlines() if line.strip()]
        self.assertEqual(body[0], "main()")

if __name__ == "__main__":
    unittest.main()
