"""The loopback admin listener: token delivery and the toggle switches.

This listener is the reason a tunnel cannot escalate: `/bootstrap` hands out
the token, so every path here checks the `Origin` header first. The tests are
mostly about that check — the happy paths are short and the refusals are the
whole point.
"""
import io
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge.http import app as http_app  # noqa: E402

PANEL = "http://127.0.0.1:8766"


class FakeAdmin(http_app.LocalAdminHandler):
    """`LocalAdminHandler` without a socket."""

    token = "t" * 40

    def __init__(self, headers=None, body=b"", outer_enabled=False):
        self.headers = headers or {}
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.sent = []
        self.command = "GET"
        self.path = "/"
        self.client_address = ("127.0.0.1", 1)
        self.app = MagicMock()
        self.app.state.yolo_enabled = outer_enabled
        self.app.state.lock = MagicMock()
        self.app.full_access.state_state.return_value = {"armed": False}
        self.app.full_access.set_armed.return_value = {"armed": True}
        # The bootstrap answer reads the phrase from the service, which owns the
        # per-installation store; a MagicMock would send a mock to the wire.
        self.app.full_access.phrase = "test-phrase-123"

    @property
    def status(self):
        for name, value in self.sent:
            if name == "status":
                return value
        return None

    @property
    def payload(self):
        raw = self.wfile.getvalue()
        return json.loads(raw) if raw else None

    # -- socket shims -----------------------------------------------------
    def send_response(self, status):
        self.sent.append(("status", status))

    def send_header(self, name, value):
        self.sent.append((name, value))

    def end_headers(self):
        pass


class OriginTests(unittest.TestCase):
    def test_a_panel_origin_is_allowed(self):
        handler = FakeAdmin(headers={"Origin": PANEL})
        with patch.object(FakeAdmin, "origins", {PANEL}):
            self.assertTrue(handler.check_local_origin())

    def test_a_foreign_origin_is_refused_with_403(self):
        handler = FakeAdmin(headers={"Origin": "https://evil.example"})
        with patch.object(FakeAdmin, "origins", {PANEL}):
            self.assertFalse(handler.check_local_origin())
        self.assertEqual(handler.status, 403)

    def test_a_missing_origin_is_refused(self):
        """curl sends no Origin; the token must not leak to a bare request."""
        handler = FakeAdmin()
        with patch.object(FakeAdmin, "origins", {PANEL}):
            self.assertFalse(handler.check_local_origin())

    def test_the_configured_origins_win_when_present(self):
        handler = FakeAdmin(headers={"Origin": "http://127.0.0.1:9000"})
        with patch.object(FakeAdmin, "origins", {"http://127.0.0.1:9000"}):
            self.assertTrue(handler.check_local_origin())

    def test_the_bridge_origins_are_the_default(self):
        handler = FakeAdmin(headers={"Origin": PANEL})
        with patch.object(FakeAdmin, "origins", set()):
            from nerveforge import bridge
            with patch.object(bridge, "LOCAL_ADMIN_ORIGINS", {PANEL}):
                self.assertTrue(handler.check_local_origin())


class BootstrapTests(unittest.TestCase):
    def test_the_token_is_handed_to_the_panel(self):
        handler = FakeAdmin(headers={"Origin": PANEL})
        with patch.object(FakeAdmin, "origins", {PANEL}):
            handler.route_get("/bootstrap")
        self.assertEqual(handler.payload["token"], "t" * 40)

    def test_a_foreign_origin_gets_no_token(self):
        handler = FakeAdmin(headers={"Origin": "https://evil.example"})
        with patch.object(FakeAdmin, "origins", {PANEL}):
            handler.route_get("/bootstrap")
        self.assertEqual(handler.status, 403)
        self.assertNotIn("token", handler.payload or {})

    def test_the_passphrase_rides_along_with_the_token(self):
        """The panel needs it to arm full access, and this listener is the only
        place outside the terminal banner where it exists. It is whatever the
        store holds — not a constant shared by every installation."""
        handler = FakeAdmin(headers={"Origin": PANEL})
        with patch.object(FakeAdmin, "origins", {PANEL}):
            handler.route_get("/bootstrap")
        self.assertEqual(handler.payload["phrase"], "test-phrase-123")

    def test_a_foreign_origin_gets_no_passphrase_either(self):
        handler = FakeAdmin(headers={"Origin": "https://evil.example"})
        with patch.object(FakeAdmin, "origins", {PANEL}):
            handler.route_get("/bootstrap")
        self.assertEqual(handler.status, 403)
        self.assertNotIn("phrase", handler.payload or {})

    def test_bootstrap_does_not_require_a_bearer_token(self):
        """It is how the panel gets one in the first place; requiring it would
        be a deadlock."""
        handler = FakeAdmin(headers={"Origin": PANEL, "Authorization": "Bearer wrong"})
        with patch.object(FakeAdmin, "origins", {PANEL}):
            handler.route_get("/bootstrap")
        self.assertEqual(handler.payload["token"], "t" * 40)

    def test_the_main_listener_refuses_to_hand_out_a_token(self):
        """The tunnel forwards Host/Origin, so the public port must never do
        this — including behind an environment flag."""
        handler = FakeAdmin(headers={"Origin": PANEL})
        handler.route_post = types.MethodType(http_app.LocalBridgeHandler.route_post, handler)
        with patch.object(FakeAdmin, "origins", {PANEL}):
            http_app.LocalBridgeHandler.route_post(handler, "/api/local-bootstrap")
        self.assertEqual(handler.status, 403)
        self.assertIn("8767", handler.payload["error"])


class StateRoutesTests(unittest.TestCase):
    def route(self, path, headers=None, body=b""):
        handler = FakeAdmin(headers=headers or {"Origin": PANEL,
                                                "Authorization": "Bearer " + "t" * 40}, body=body)
        with patch.object(FakeAdmin, "origins", {PANEL}):
            handler.route_get(path)
        return handler

    def test_yolo_state_is_reported(self):
        handler = FakeAdmin(headers={"Origin": PANEL, "Authorization": "Bearer " + "t" * 40},
                            outer_enabled=True)
        with patch.object(FakeAdmin, "origins", {PANEL}):
            handler.route_get("/yolo/state")
        self.assertTrue(handler.payload["enabled"])

    def test_full_access_state_is_reported(self):
        handler = self.route("/full-access/state")
        self.assertEqual(handler.payload, {"armed": False})

    def test_an_unknown_get_is_404(self):
        handler = self.route("/nope")
        self.assertEqual(handler.status, 404)

    def test_state_reads_need_the_token(self):
        handler = FakeAdmin(headers={"Origin": PANEL})
        with patch.object(FakeAdmin, "origins", {PANEL}):
            handler.route_get("/yolo/state")
        self.assertEqual(handler.status, 401)

    def test_state_reads_need_a_panel_origin(self):
        handler = FakeAdmin(headers={"Authorization": "Bearer " + "t" * 40})
        with patch.object(FakeAdmin, "origins", {PANEL}):
            handler.route_get("/yolo/state")
        self.assertEqual(handler.status, 403)


class ConfigRoutesTests(unittest.TestCase):
    def post(self, path, payload, headers=None):
        body = json.dumps(payload).encode()
        handler = FakeAdmin(headers=headers or {
            "Origin": PANEL, "Authorization": "Bearer " + "t" * 40,
            "Content-Length": str(len(body)),
        }, body=body)
        with patch.object(FakeAdmin, "origins", {PANEL}):
            handler.route_post(path)
        return handler

    def test_yolo_can_be_enabled(self):
        handler = self.post("/yolo/config", {"enabled": True})
        self.assertTrue(handler.payload["enabled"])
        self.assertTrue(handler.app.state.yolo_enabled)

    def test_yolo_rejects_extra_keys(self):
        handler = self.post("/yolo/config", {"enabled": True, "mode": "root"})
        self.assertEqual(handler.status, 400)

    def test_yolo_rejects_a_non_boolean(self):
        handler = self.post("/yolo/config", {"enabled": "yes"})
        self.assertEqual(handler.status, 400)

    def test_a_body_that_is_not_json_is_400(self):
        handler = FakeAdmin(headers={"Origin": PANEL, "Authorization": "Bearer " + "t" * 40,
                                     "Content-Length": "5"}, body=b"{oops")
        with patch.object(FakeAdmin, "origins", {PANEL}):
            handler.route_post("/yolo/config")
        self.assertEqual(handler.status, 400)

    def test_full_access_requires_the_phrase_via_the_strict_route(self):
        handler = self.post("/full-access/config", {"armed": True})
        handler.app.full_access.set_armed.assert_called_once_with(True, None, None, require_phrase=True)

    def test_the_legacy_route_is_not_strict(self):
        handler = self.post("/uzhas/config", {"armed": True, "duration_seconds": 60})
        handler.app.full_access.set_armed.assert_called_once_with(True, 60, None, require_phrase=False)

    def test_a_rejected_arm_becomes_a_400(self):
        handler = FakeAdmin(headers={"Origin": PANEL, "Authorization": "Bearer " + "t" * 40},
                            body=b'{"armed": true}')
        handler.headers["Content-Length"] = str(len(handler.rfile.getvalue()))
        handler.app.full_access.set_armed.side_effect = ValueError("confirmation required")
        with patch.object(FakeAdmin, "origins", {PANEL}):
            handler.route_post("/full-access/config")
        self.assertEqual(handler.status, 400)
        self.assertIn("confirmation required", handler.payload["error"])

    def test_an_unknown_post_is_404(self):
        handler = self.post("/reboot", {})
        self.assertEqual(handler.status, 404)

    def test_posts_need_the_token(self):
        handler = self.post("/yolo/config", {"enabled": True},
                            headers={"Origin": PANEL, "Content-Length": "16"})
        self.assertEqual(handler.status, 401)


class PreflightTests(unittest.TestCase):
    def test_a_panel_preflight_is_answered_with_204(self):
        handler = FakeAdmin(headers={"Origin": PANEL})
        with patch.object(FakeAdmin, "origins", {PANEL}):
            handler.route_options("/yolo/config")
        self.assertEqual(handler.status, 204)
        headers = dict(handler.sent)
        self.assertEqual(headers["Access-Control-Allow-Origin"], PANEL)
        self.assertIn("Authorization", headers["Access-Control-Allow-Headers"])

    def test_a_foreign_preflight_is_403(self):
        handler = FakeAdmin(headers={"Origin": "https://evil.example"})
        with patch.object(FakeAdmin, "origins", {PANEL}):
            handler.route_options("/yolo/config")
        self.assertEqual(handler.status, 403)

    def test_cors_headers_are_only_added_for_an_allowed_origin(self):
        handler = FakeAdmin(headers={"Origin": PANEL})
        with patch.object(FakeAdmin, "origins", {PANEL}):
            handler.send_json({"ok": True})
        self.assertEqual(dict(handler.sent)["Access-Control-Allow-Origin"], PANEL)
        self.assertEqual(dict(handler.sent)["Vary"], "Origin")

    def test_an_unlisted_origin_gets_no_cors_headers(self):
        handler = FakeAdmin(headers={"Origin": "https://evil.example"})
        with patch.object(FakeAdmin, "origins", {PANEL}):
            handler.send_json({"ok": True})
        self.assertNotIn("Access-Control-Allow-Origin", dict(handler.sent))


class ContextTests(unittest.TestCase):
    """`build_context` is the composition root: services wired by hand."""

    def state(self):
        import tempfile
        from concurrent.futures import ThreadPoolExecutor

        from nerveforge.service.state import ReceiverState
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = ReceiverState(data_dir=Path(tmp.name))
        state.executor = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(state.executor.shutdown)
        return state

    def build(self, state=None):
        monitor = types.SimpleNamespace(state=lambda: {}, scan=lambda: {})
        return http_app.build_context(state or self.state(), token="x" * 40,
                                      static_dir=Path("static"), asset_dir=Path("static"),
                                      config_monitor=monitor)

    def test_every_service_is_wired(self):
        ctx = self.build()
        for name in ("approval", "full_access", "workspace", "configs", "system"):
            self.assertIsNotNone(getattr(ctx, name), name)

    def test_the_token_and_directories_are_kept(self):
        ctx = self.build()
        self.assertEqual(ctx.token, "x" * 40)
        self.assertEqual(ctx.static_dir, Path("static"))

    def test_a_missing_executor_is_a_programming_error(self):
        """Without an executor every queued command would silently never run."""
        state = self.state()
        state.executor = None
        with self.assertRaises(RuntimeError) as caught:
            self.build(state)
        self.assertIn("executor", str(caught.exception))

    def test_the_route_table_is_built_eagerly(self):
        ctx = self.build()
        self.assertIsNotNone(ctx.table)
        self.assertIs(ctx.build_routes(), ctx.table)

    def test_the_doc_generator_context_needs_no_bridge(self):
        table = http_app.build_routes_only()
        self.assertIsNotNone(table.resolve("/api/health", "GET"))


class FakePublic(http_app.LocalBridgeHandler):
    """`LocalBridgeHandler` without a socket: it owns the request log."""

    token = "t" * 40

    def __init__(self):
        self.headers = {}
        self.wfile = io.BytesIO()
        self.sent = []
        self.command = "GET"
        self.path = "/"
        self.client_address = ("127.0.0.1", 1)
        self.app = MagicMock()

    def send_response(self, status):
        self.sent.append(("status", status))

    def send_header(self, name, value):
        self.sent.append((name, value))

    def end_headers(self):
        pass


class RequestLogTests(unittest.TestCase):
    def setUp(self):
        self.handler = FakePublic()
        self.handler.path = "/api/health?x=1"

    def test_the_request_is_recorded_without_its_query(self):
        self.handler.log_message("%s", "GET", "200")
        entry = self.handler.app.state.add_request.call_args[0][0]
        self.assertEqual(entry["path"], "/api/health")
        self.assertEqual(entry["status"], "200")
        self.assertEqual(entry["method"], "GET")

    def test_a_handler_without_an_app_still_logs(self):
        self.handler.app = None
        self.handler.log_message("%s", "GET", "200")  # must not raise

    def test_verbose_mode_prints_the_line(self):
        self.handler.verbose = True
        with patch("builtins.print") as printed:
            self.handler.log_message("%s", "GET", "200")
        self.assertIn("[http]", printed.call_args[0][0])

    def test_a_public_response_is_cors_open(self):
        self.handler.send_public_json({"ok": True})
        self.assertEqual(dict(self.handler.sent)["Access-Control-Allow-Origin"], "*")


class IdentityTests(unittest.TestCase):
    def test_the_server_version_names_the_listener(self):
        handler = FakeAdmin()
        self.assertTrue(handler.server_version.startswith("NerveForgeLocalAdmin/"))

    def test_the_log_line_carries_the_path_only(self):
        handler = FakeAdmin()
        handler.path = "/bootstrap?token=leak"
        with patch("builtins.print") as printed:
            handler.log_message("%s", "x")
        line = printed.call_args[0][0]
        self.assertIn("/bootstrap", line)
        self.assertNotIn("leak", line)


if __name__ == "__main__":
    unittest.main()
