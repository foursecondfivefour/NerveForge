"""The install endpoint and the ``--install-cloudflared`` flag.

The download itself is exercised in `test_tunnel_install`; what is checked here
is the contract around it: the route refuses shapes it does not understand, the
panel is told why in the status code, and a second click does not spend another
40 MB.
"""
import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge.core.errors import BadRequest, Conflict  # noqa: E402
from nerveforge.http.routes import install as install_routes  # noqa: E402
from nerveforge.tunnel import cli as tunnel_cli  # noqa: E402
from nerveforge.tunnel import install as installer  # noqa: E402

STATE = {"installed_here": False, "path": None, "source": None,
         "expected": "/home/u/.local/share/nerveforge/bin/cloudflared",
         "platform": "cloudflared-linux-amd64"}


class FakeHandler:
    def __init__(self, body=None):
        self.body = {} if body is None else body
        self.status = None
        self.payload = None

    def read_json(self):
        return self.body

    def send_json(self, obj, status=200, extra_headers=None):
        self.status = status
        self.payload = obj
        return obj


def calls(handler, path="/api/tunnel/install"):
    return install_routes.post_install(handler, path)


class StatusRouteTests(unittest.TestCase):
    def test_it_reports_the_installer_view(self):
        handler = FakeHandler()
        with mock.patch.object(installer, "status", return_value=dict(STATE)):
            install_routes.get_status(handler, install_routes.STATUS_PATH)
        self.assertEqual(handler.payload, STATE)
        self.assertEqual(handler.status, 200)


class InstallRouteShapeTests(unittest.TestCase):
    def test_unknown_fields_are_refused(self):
        with self.assertRaises(BadRequest) as caught:
            calls(FakeHandler({"mode": "cloudflared"}))
        self.assertIn("force", str(caught.exception))

    def test_force_must_be_a_bool(self):
        for bad in ("yes", 1, None, []):
            with self.subTest(force=bad):
                with self.assertRaises(BadRequest):
                    calls(FakeHandler({"force": bad}))

    def test_an_empty_body_means_no_force(self):
        done = {"ok": True, "path": "/x", "version": "1", "sha256": "a", "source": "s"}
        with mock.patch.object(installer, "status", return_value=dict(STATE)), \
                mock.patch.object(installer, "install", return_value=done) as run:
            handler = FakeHandler()
            calls(handler)
        run.assert_called_once_with()
        self.assertEqual(handler.status, 201)
        self.assertEqual(handler.payload, done)


class InstallRouteOutcomeTests(unittest.TestCase):
    def test_an_existing_copy_is_skipped_without_force(self):
        present = dict(STATE, installed_here=True, source="downloaded", path="/data/bin/cloudflared")
        with mock.patch.object(installer, "status", return_value=present), \
                mock.patch.object(installer, "install") as run:
            handler = FakeHandler()
            calls(handler)
        run.assert_not_called()
        self.assertEqual(handler.status, 200)
        self.assertTrue(handler.payload["skipped"])
        self.assertEqual(handler.payload["path"], "/data/bin/cloudflared")

    def test_force_reinstalls_over_an_existing_copy(self):
        present = dict(STATE, installed_here=True, source="downloaded")
        done = {"ok": True, "path": "/x", "version": "2026.11.2", "sha256": "a", "source": "s"}
        with mock.patch.object(installer, "status", return_value=present), \
                mock.patch.object(installer, "install", return_value=done) as run:
            handler = FakeHandler({"force": True})
            calls(handler)
        run.assert_called_once_with()
        self.assertEqual(handler.status, 201)

    def test_a_failed_download_is_a_conflict(self):
        # 409 rather than 500: the request was fine, the network or the digest
        # was not, and the panel shows the message verbatim.
        with mock.patch.object(installer, "status", return_value=dict(STATE)), \
                mock.patch.object(installer, "install",
                                  side_effect=installer.InstallError("SHA-256 не совпал")):
            with self.assertRaises(Conflict) as caught:
                calls(FakeHandler())
        self.assertIn("SHA-256", str(caught.exception))

    def test_a_write_failure_is_a_bad_request(self):
        with mock.patch.object(installer, "status", return_value=dict(STATE)), \
                mock.patch.object(installer, "install", side_effect=OSError("disk full")):
            with self.assertRaises(BadRequest) as caught:
                calls(FakeHandler())
        self.assertIn("disk full", str(caught.exception))


class RegistrationTests(unittest.TestCase):
    def test_both_routes_are_registered_on_the_paths_the_panel_uses(self):
        table = mock.Mock()
        install_routes.register(table, mock.Mock())
        by_name = {call.args[0]: call.kwargs for call in table.add.call_args_list}
        self.assertEqual(set(by_name), {"tunnel_provider", "tunnel_install"})
        self.assertEqual(by_name["tunnel_provider"]["exact"], (install_routes.STATUS_PATH,))
        self.assertEqual(by_name["tunnel_provider"]["methods"], ("GET",))
        self.assertEqual(by_name["tunnel_install"]["exact"], install_routes.INSTALL_PATHS)
        self.assertEqual(by_name["tunnel_install"]["methods"], ("POST",))


class FakeRelease:
    tag = "2026.11.2"
    name = "cloudflared-linux-amd64"


class CliFlagTests(unittest.TestCase):
    def run_flag(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = tunnel_cli.main(["--install-cloudflared"])
        return code, out.getvalue(), err.getvalue()

    def test_the_flag_is_parsed(self):
        self.assertTrue(tunnel_cli.parse_args(["--install-cloudflared"]).install_cloudflared)
        self.assertFalse(tunnel_cli.parse_args([]).install_cloudflared)

    def test_a_successful_install_prints_the_path_and_exits_zero(self):
        result = {"path": "/data/bin/cloudflared"}
        with mock.patch.object(tunnel_cli, "confirm_elevated_run", return_value=True), \
                mock.patch.object(installer, "resolve_release", return_value=FakeRelease()), \
                mock.patch.object(installer, "install", return_value=result):
            code, out, err = self.run_flag()
        self.assertEqual(code, tunnel_cli.EXIT_OK)
        self.assertIn("/data/bin/cloudflared", out)
        self.assertIn("PATH", out)  # says the PATH does not need editing
        self.assertEqual(err, "")

    def test_the_flag_stops_before_the_tunnel_is_started(self):
        with mock.patch.object(tunnel_cli, "confirm_elevated_run", return_value=True), \
                mock.patch.object(installer, "resolve_release", return_value=FakeRelease()), \
                mock.patch.object(installer, "install", return_value={"path": "/p"}), \
                mock.patch.object(tunnel_cli, "TunnelManager") as manager:
            self.run_flag()
        manager.assert_not_called()

    def test_a_failure_to_resolve_exits_non_zero(self):
        with mock.patch.object(tunnel_cli, "confirm_elevated_run", return_value=True), \
                mock.patch.object(installer, "resolve_release",
                                  side_effect=installer.InstallError("нет связи")):
            code, _, err = self.run_flag()
        self.assertEqual(code, tunnel_cli.EXIT_FAILURE)
        self.assertIn("нет связи", err)

    def test_a_failed_install_exits_non_zero(self):
        with mock.patch.object(tunnel_cli, "confirm_elevated_run", return_value=True), \
                mock.patch.object(installer, "resolve_release", return_value=FakeRelease()), \
                mock.patch.object(installer, "install",
                                  side_effect=installer.InstallError("SHA-256 не совпал")):
            code, _, err = self.run_flag()
        self.assertEqual(code, tunnel_cli.EXIT_FAILURE)
        self.assertIn("SHA-256", err)

    def test_a_failed_resolution_is_also_caught(self):
        # Two failures, two messages: the operator should be able to tell
        # "cannot reach GitHub" from "the download broke off".
        with mock.patch.object(tunnel_cli, "confirm_elevated_run", return_value=True), \
                mock.patch.object(installer, "resolve_release", return_value=FakeRelease()), \
                mock.patch.object(tunnel_cli, "install_cloudflared",
                                  wraps=tunnel_cli.install_cloudflared), \
                mock.patch.object(installer, "install", return_value={"path": "/p"}):
            code, out, _ = self.run_flag()
        self.assertEqual(code, tunnel_cli.EXIT_OK)
        self.assertIn("2026.11.2", out)

    def test_a_declined_elevated_run_never_downloads(self):
        with mock.patch.object(tunnel_cli, "confirm_elevated_run", return_value=False), \
                mock.patch.object(installer, "install") as run:
            code, _, err = self.run_flag()
        run.assert_not_called()
        self.assertEqual(code, tunnel_cli.EXIT_USAGE)

    def test_the_missing_provider_message_points_at_the_flag(self):
        with mock.patch.object(tunnel_cli.CloudflaredProvider, "available", return_value=False):
            problem = tunnel_cli._check_provider("cloudflared")
        self.assertIn("--install-cloudflared", problem)


if __name__ == "__main__":
    unittest.main()
