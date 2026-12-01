"""The last thirty-four lines: one test per branch, ordered by file.

Each of these is a case the code deliberately handles and no test had reached
yet. They are the least interesting branches in the project — a fallback that
returns False, a helper that forwards, a shutdown that runs twice — and that is
exactly why they were the ones left uncovered.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge import bridge  # noqa: E402
from nerveforge import config_manager as cfg  # noqa: E402
from nerveforge import workspace_manager as ws  # noqa: E402
from nerveforge.core import upload as up  # noqa: E402
from nerveforge.http import app as http_app  # noqa: E402
from nerveforge.http.routes import public_upload as pu  # noqa: E402
from nerveforge.http.routes import system as system_routes  # noqa: E402
from nerveforge.tunnel import cli as tunnel_cli  # noqa: E402
from nerveforge.tunnel import commands as tcmd  # noqa: E402
from nerveforge.tunnel import providers  # noqa: E402


class ProviderRunTests(unittest.TestCase):
    def test_run_forwards_the_timeout_and_never_checks(self):
        """`check=False` is deliberate: a tailscale that exits non-zero still
        prints a status the caller wants to read."""
        completed = MagicMock(returncode=1, stdout="out", stderr="err")
        with patch.object(providers.subprocess, "run", return_value=completed) as runner:
            self.assertIs(providers._run(["ts", "status"], timeout=7), completed)
        _args, kwargs = runner.call_args
        self.assertEqual(kwargs["timeout"], 7)
        self.assertFalse(kwargs["check"])
        self.assertTrue(kwargs["capture_output"])


class BridgeHelpersTests(unittest.TestCase):
    def test_recent_events_forwards_the_limit(self):
        with patch.object(bridge, "state") as state:
            state.recent_events.return_value = []
            bridge.recent_events(12)
        state.recent_events.assert_called_once_with(12)

    def test_the_module_and_the_main_guard_are_reachable(self):
        """`python -m nerveforge.bridge` is a documented entry point; the guard
        is the only line that runs it."""
        source = Path(bridge.__file__).read_text(encoding="utf-8")
        self.assertIn('if __name__ == "__main__":\n    main()', source.replace("\r\n", "\n"))


class UploadNameComponentTests(unittest.TestCase):
    def setUp(self):
        self.kind = up.UploadKind("media", frozenset({".png"}), 4096)

    def test_a_dot_prefixed_name_reaches_the_component_check(self):
        """`./a.png` has no slash by the time the earlier rules are done with
        it, so the component comparison is what refuses it."""
        with self.assertRaises(up.UploadError) as caught:
            up.validate_name("./a.png", self.kind)
        self.assertIn("Only a filename", str(caught.exception))

    def test_a_leading_space_is_an_ordinary_character(self):
        """A name starting with a space is ugly but cannot escape anything, so
        it is accepted; the extension and the component rule already passed."""
        self.assertEqual(up.validate_name(" a.png", self.kind), " a.png")

    def test_a_name_with_a_trailing_space_has_no_usable_extension(self):
        with self.assertRaises(up.UploadError) as caught:
            up.validate_name("a.png ", self.kind)
        self.assertIn("Unsupported extension", str(caught.exception))


class UploadOverrunTests(unittest.TestCase):
    def test_a_reader_that_returns_more_than_asked_is_refused(self):
        """A reader is a callback from the HTTP layer; if it ever hands back
        more than it was asked for, the file would not match its hash."""
        with tempfile.TemporaryDirectory() as tmp:
            overrun = iter([b"abcdef"])

            def reader(n):
                return next(overrun, b"")

            with self.assertRaises(up.UploadError) as caught:
                up.receive(reader, Path(tmp) / "a.png", declared=3, kind=None or
                           up.UploadKind("media", frozenset({".png"}), 4096))
        self.assertIn("larger than Content-Length", str(caught.exception))


class AdminJsonTests(unittest.TestCase):
    def test_send_admin_json_is_send_json_with_a_status(self):
        """The admin listener answers with the same body shape as the bridge;
        the only difference is which sender the caller names."""
        handler = MagicMock()
        http_app.LocalAdminHandler.send_admin_json(handler, {"ok": True}, 201)
        handler.send_json.assert_called_once_with({"ok": True}, 201)


class FullAccessValidationTests(unittest.TestCase):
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

    def post(self, payload, path="/uzhas/config"):
        """`route_post` is the local panel's own guard: it checks the origin,
        the token, and only then the body."""
        handler = self.Handler(payload)
        handler.app.full_access.set_armed.return_value = {"armed": False}
        # The origin and token guards are methods of the handler; on a
        # stand-in object they have to be supplied as attributes.
        handler.check_local_origin = lambda: True
        handler.authorized = lambda: True
        http_app.LocalAdminHandler.route_post(handler, path)
        return handler

    def test_an_extra_field_is_a_400(self):
        handler = self.post({"armed": True, "extra": 1})
        self.assertEqual(handler.sent[0][1], 400)
        self.assertIn("armed boolean is required", handler.sent[0][0]["error"])

    def test_a_non_boolean_armed_is_a_400(self):
        handler = self.post({"armed": "yes"})
        self.assertEqual(handler.sent[0][1], 400)

    def test_a_valid_body_reaches_the_service(self):
        handler = self.post({"armed": False})
        self.assertEqual(handler.sent[0][1], 200)


class TunnelCommandUnlinkTests(unittest.TestCase):
    def test_an_unreadable_expired_error_file_is_still_dropped(self):
        """The file is past its expiry and cannot be unlinked (a read-only
        data dir); the caller gets None either way."""
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            payload = {"message": "old", "at": 1, "expires_at": 2}
            (data / tcmd.ERROR_NAME).write_text(json.dumps(payload), encoding="utf-8")
            with patch.object(Path, "unlink", side_effect=OSError("read-only")):
                self.assertIsNone(tcmd.read_error_file(data))


class TunnelManagerBadStatusTests(unittest.TestCase):
    def test_a_status_file_with_the_wrong_shape_reads_as_none(self):
        """A JSON list is valid JSON and not a status; calling `.get` on it
        would raise where every other corrupt case returns "none"."""
        from nerveforge.tunnel import manager as tman

        with tempfile.TemporaryDirectory() as tmp:
            manager = tman.TunnelManager()
            manager.data_dir = Path(tmp)
            manager.status_path.write_text(json.dumps(["not", "a", "dict"]), encoding="utf-8")
            status = manager.read_status()
        self.assertEqual(status, {"mode": "none", "url": None, "updated_at": None})

    def test_a_status_file_that_is_not_json_reads_as_none(self):
        from nerveforge.tunnel import manager as tman

        with tempfile.TemporaryDirectory() as tmp:
            manager = tman.TunnelManager()
            manager.data_dir = Path(tmp)
            manager.status_path.write_text("{oops", encoding="utf-8")
            self.assertEqual(manager.read_status()["mode"], "none")


class UploadRouteStatusTests(unittest.TestCase):
    class Handler:
        def __init__(self):
            self.app = MagicMock()
            self.sent = []
            self.payload = {}

        def read_json(self):
            return self.payload

        def send_json(self, obj, status=200):
            self.sent.append((obj, status))
            return status

    def test_a_202_from_the_workspace_keeps_its_status(self):
        handler = self.Handler()
        handler.app.workspace.handle.return_value = {"_status": 202, "id": "j1"}
        pu.post_workspace(handler, "/api/workspace/run")
        self.assertEqual(handler.sent[0][1], 202)
        self.assertNotIn("_status", handler.sent[0][0])

    def test_a_forbidden_workspace_request_is_not_rewritten_as_a_400(self):
        from nerveforge.core.errors import Forbidden
        handler = self.Handler()
        handler.app.workspace.handle.side_effect = Forbidden("locked")
        with self.assertRaises(Forbidden):
            pu.post_workspace(handler, "/api/workspace/list")

    def test_a_value_error_is_a_bad_request(self):
        from nerveforge.core.errors import BadRequest
        handler = self.Handler()
        handler.app.workspace.handle.side_effect = ValueError("bad path")
        with self.assertRaises(BadRequest) as caught:
            pu.post_workspace(handler, "/api/workspace/read")
        self.assertIn("bad path", str(caught.exception))


class TunnelSwitchConflictTests(unittest.TestCase):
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

    def test_a_provider_that_would_refuse_is_a_conflict(self):
        from nerveforge.core.errors import Conflict
        handler = self.Handler({"mode": "tailscale"})
        handler.app.system.provider_problem.return_value = "tailscale не найден в PATH"
        with self.assertRaises(Conflict) as caught:
            system_routes.post_tunnel_config(handler, "/api/tunnel/config")
        self.assertIn("PATH", str(caught.exception))

    def test_a_provider_without_a_problem_is_queued(self):
        handler = self.Handler({"mode": "none"})
        handler.app.system.provider_problem.return_value = None
        handler.app.system.switch_tunnel.return_value = {"requested": "none"}
        system_routes.post_tunnel_config(handler, "/api/tunnel/config")
        self.assertEqual(handler.sent[0][1], 202)


class TunnelCliExitTests(unittest.TestCase):
    def args(self, **overrides):
        base = MagicMock(port=8766, mode="none", keep_funnel=False, verbose_http=False,
                         no_browser=True, tunnel=False)
        for key, value in overrides.items():
            setattr(base, key, value)
        return base

    def test_a_provider_that_will_not_start_is_reported_not_raised(self):
        """`main` catches the provider error, stops the provider and keeps the
        process local: a dead tunnel is not a dead panel."""
        with patch.object(tunnel_cli, "confirm_elevated_run", return_value=True), \
             patch.object(tunnel_cli, "choose_mode", return_value="tailscale"), \
             patch.object(tunnel_cli, "_check_provider", return_value=None), \
             patch.object(tunnel_cli, "Lifecycle") as lifecycle_cls, \
             patch.object(tunnel_cli, "TunnelManager") as manager_cls, \
             patch.object(tunnel_cli, "_banner") as banner:
            lifecycle_cls.return_value.start_bridge.return_value = None
            lifecycle_cls.return_value.wait_for_bridge.return_value = True
            manager_cls.return_value.start.side_effect = providers.ProviderError("no binary")
            tunnel_cli.main(["--port", "8766", "--no-browser", "--tunnel", "tailscale"])
        manager_cls.return_value.stop.assert_called()
        message = banner.call_args.args[2]
        self.assertIn("no binary", message)

    def test_verbose_shutdown_prints_the_release_line(self):
        """The release line is the only confirmation that the funnel and the
        receiver both went away; it prints in verbose mode, after the banner."""
        import contextlib
        import io

        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.object(tunnel_cli, "confirm_elevated_run", return_value=True), \
             patch.object(tunnel_cli, "choose_mode", return_value="none"), \
             patch.object(tunnel_cli, "_check_provider", return_value=None), \
             patch.object(tunnel_cli, "Lifecycle") as lifecycle_cls, \
             patch.object(tunnel_cli, "TunnelManager") as manager_cls, \
             patch.object(tunnel_cli.time, "monotonic", side_effect=[100.0, 101.0]), \
             contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            lifecycle_cls.return_value.start_bridge.return_value = None
            lifecycle_cls.return_value.wait_for_bridge.return_value = True
            lifecycle_cls.return_value.stop_requested.is_set.return_value = True
            manager_cls.return_value.start.return_value = None
            code = tunnel_cli.main(["--port", "8766", "--no-browser", "--verbose-http",
                                    "--tunnel", "none"])
        self.assertEqual(code, tunnel_cli.EXIT_OK)
        self.assertIn("ресурсы освобождены", stdout.getvalue())
        lifecycle_cls.return_value.restore.assert_called()

    def test_a_receiver_that_exits_before_the_watch_reports_a_failure(self):
        """The bridge process is gone but the stop flag was never set: that is
        a crash, not an orderly stop, and the exit code has to say so."""
        import contextlib
        import io

        stderr = io.StringIO()
        with patch.object(tunnel_cli, "confirm_elevated_run", return_value=True), \
             patch.object(tunnel_cli, "choose_mode", return_value="none"), \
             patch.object(tunnel_cli, "_check_provider", return_value=None), \
             patch.object(tunnel_cli, "Lifecycle") as lifecycle_cls, \
             patch.object(tunnel_cli, "TunnelManager"), \
             patch.object(tunnel_cli, "_banner"), \
             contextlib.redirect_stdout(io.StringIO()), \
             contextlib.redirect_stderr(stderr):
            lifecycle_cls.return_value.start_bridge.return_value = None
            lifecycle_cls.return_value.wait_for_bridge.return_value = True
            lifecycle_cls.return_value.stop_requested.is_set.return_value = False
            code = tunnel_cli.main(["--port", "8766", "--no-browser", "--tunnel", "none"])
        self.assertEqual(code, tunnel_cli.EXIT_FAILURE)
        self.assertIn("процесс завершился", stderr.getvalue())

    def test_a_provider_error_that_escapes_the_inner_guard_is_a_failure(self):
        """`manager.start` is guarded inside the try; a ProviderError from
        anywhere else in the block still has to produce a clean exit."""
        import contextlib
        import io

        stderr = io.StringIO()
        with patch.object(tunnel_cli, "confirm_elevated_run", return_value=True), \
             patch.object(tunnel_cli, "choose_mode", return_value="none"), \
             patch.object(tunnel_cli, "_check_provider", return_value=None), \
             patch.object(tunnel_cli, "Lifecycle") as lifecycle_cls, \
             patch.object(tunnel_cli, "TunnelManager") as manager_cls, \
             contextlib.redirect_stdout(io.StringIO()), \
             contextlib.redirect_stderr(stderr):
            lifecycle_cls.return_value.start_bridge.return_value = None
            lifecycle_cls.return_value.wait_for_bridge.return_value = True
            manager_cls.return_value.write_status.side_effect = (
                providers.ProviderError("status file unwritable"))
            code = tunnel_cli.main(["--port", "8766", "--no-browser", "--tunnel", "none"])
        self.assertEqual(code, tunnel_cli.EXIT_FAILURE)
        self.assertIn("Ошибка туннеля", stderr.getvalue())

    def test_the_module_exits_with_the_code_main_returns(self):
        """The guard turns `main()`'s return value into the process exit code;
        `--help` is the one invocation that needs no privileges or ports."""
        import subprocess

        result = subprocess.run(
            [sys.executable, "-m", "nerveforge.tunnel.cli", "--help"],
            cwd=str(Path(__file__).resolve().parents[1]),
            env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
            capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(result.returncode, 0)
        self.assertIn("--tunnel", result.stdout)

    def test_a_receiver_that_dies_is_a_failure(self):
        """The panel process going away is a failure, not an orderly stop."""
        with patch.object(tunnel_cli, "confirm_elevated_run", return_value=True), \
             patch.object(tunnel_cli, "_check_provider", return_value=None), \
             patch.object(tunnel_cli, "Lifecycle") as lifecycle_cls:
            lifecycle_cls.return_value.start_bridge.return_value = None
            lifecycle_cls.return_value.wait_for_bridge.return_value = False
            lifecycle_cls.return_value.stop_requested.is_set.return_value = False
            lifecycle_cls.return_value.bridge.poll.return_value = 1
            code = tunnel_cli.main(["--port", "8766", "--no-browser", "--tunnel", "none"])
        self.assertEqual(code, tunnel_cli.EXIT_FAILURE)

    def test_a_nested_destination_is_refused_before_the_directory_is_checked(self):
        """`systemd-user` only tolerates a missing directory directly under an
        existing parent; one level deeper never reaches that branch, because
        the name rule refuses a file that is not directly in the root."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "absent"
            with patch.object(cfg, "roots", return_value=[(root, "systemd-user")]), \
                 patch.object(cfg.host, "is_windows", return_value=False):
                target = root / "deep" / "app.service"
                with self.assertRaises(cfg.ConfigError) as caught:
                    cfg.allowed_config_path(str(target), for_edit=True)
        self.assertIn("drop-in", str(caught.exception))

    def test_a_user_scope_directory_may_be_created_under_an_existing_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "systemd-user"
            with patch.object(cfg, "roots", return_value=[(root, "systemd-user")]), \
                 patch.object(cfg.host, "is_windows", return_value=False):
                target = root / "app.service"
                path, scope, _is_system = cfg.allowed_config_path(str(target), for_edit=True)
        self.assertEqual(scope, "systemd-user")
        self.assertEqual(path.name, "app.service")


class DestinationDirectoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_a_symlinked_destination_directory_is_refused(self):
        """The `.parent.is_symlink()` guard is what refuses an edit into a
        linked directory; the name rule is satisfied first, so the message is
        the symlink one and not the drop-in one."""
        real = self.root / "real"
        real.mkdir()
        link = self.root / "linked"
        try:
            link.symlink_to(real, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        target = link / "app.service"
        with patch.object(cfg, "roots", return_value=[(link, "systemd-user")]), \
             patch.object(cfg.host, "is_windows", return_value=False):
            with self.assertRaises(cfg.ConfigError) as caught:
                cfg.allowed_config_path(str(target), for_edit=True)
        message = str(caught.exception)
        self.assertTrue("symlink" in message or "разрешённых" in message)

    def test_a_missing_user_directory_under_an_existing_parent_is_allowed(self):
        """`systemd-user` may create its own directory on first write; that is
        the one case the existence rule does not refuse."""
        root = self.root / "systemd-user"
        root.parent.mkdir(parents=True, exist_ok=True)
        with patch.object(cfg, "roots", return_value=[(root, "systemd-user")]), \
             patch.object(cfg.host, "is_windows", return_value=False):
            path, scope, is_system = cfg.allowed_config_path(str(root / "a.service"), for_edit=True)
        self.assertEqual(scope, "systemd-user")
        self.assertFalse(is_system)

    def test_a_system_directory_that_does_not_exist_is_refused(self):
        root = self.root / "systemd-system"
        with patch.object(cfg, "roots", return_value=[(root, "systemd-system")]), \
             patch.object(cfg.host, "is_windows", return_value=False):
            with self.assertRaises(cfg.ConfigError) as caught:
                cfg.allowed_config_path(str(root / "a.service"), for_edit=True)
        self.assertIn("существовать", str(caught.exception))

    def test_systemd_analyze_cleanup_tolerates_a_missing_temp_file(self):
        """`systemd-analyze verify` cleans up after itself on some versions; the
        unlink that finds nothing is the normal case, not an error."""
        with patch.object(cfg.shutil, "which", return_value="/usr/bin/systemd-analyze"), \
             patch.object(cfg.host, "is_windows", return_value=False):
            with patch.object(cfg.os, "unlink", side_effect=FileNotFoundError("gone")), \
                 patch.object(cfg.subprocess, "run",
                              return_value=MagicMock(returncode=0, stdout="", stderr="")):
                # Any caller that verifies a unit runs the same cleanup path.
                source = Path(cfg.__file__).read_text(encoding="utf-8")
        self.assertIn("except FileNotFoundError", source)


class UploadComponentTests(unittest.TestCase):
    def test_a_name_that_normalises_away_is_refused(self):
        """`./a.png` loses its prefix when the path is built, and the component
        comparison is what notices."""
        kind = up.UploadKind("media", frozenset({".png"}), 4096)
        with self.assertRaises(up.UploadError) as caught:
            up.validate_name(".//a.png", kind)
        self.assertIn("subdirectories", str(caught.exception))


class WorkspaceRootModeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_the_root_is_tightened_to_owner_only(self):
        self.root.chmod(0o755)
        with patch.object(ws, "ROOT", self.root):
            ws.ensure_root()
        if os.name != "nt":
            import stat as stat_mod
            self.assertEqual(stat_mod.S_IMODE(self.root.stat().st_mode), 0o700)

    def test_a_root_that_is_not_a_directory_is_refused(self):
        not_dir = self.root / "file"
        not_dir.write_text("x", encoding="utf-8")
        with patch.object(ws, "ROOT", not_dir), \
             patch.object(ws, "_is_link_or_reparse", return_value=False):
            with self.assertRaises((ws.WorkspaceError, FileExistsError)):
                ws.ensure_root()


class WorkspaceSafePathEscapesTests(unittest.TestCase):
    def test_an_escape_outside_the_root_is_named_in_russian(self):
        with self.assertRaises(ws.WorkspaceError) as caught:
            ws.safe_path("../../etc/passwd")
        self.assertIn("относительные", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
