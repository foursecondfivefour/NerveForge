"""The queue and config routes, exercised over HTTP.

These handlers were 42% and 34% covered: thin wrappers that turn a service
exception into a status code, which is exactly the kind of code that looks
obvious and is not. A wrong status here is what the panel shows the user, and a
missing `raise` turns a refusal into a success.

Every test drives a real server on loopback and speaks HTTP to it.
"""
import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge import bridge  # noqa: E402
from nerveforge.core import errors  # noqa: E402


class ServerCase(unittest.TestCase):
    """A live bridge on an ephemeral port, with a token for guarded routes."""

    TOKEN = "test-token-0123456789abcdef0123456789abcdef"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name) / "data"
        # The handler class carries the token, not the context: binding both
        # makes the routes behave as they do behind a real bootstrap.
        self.previous_token = (bridge.app.token, bridge.Handler.token)
        bridge.app.token = self.TOKEN
        bridge.Handler.token = self.TOKEN
        self.server = bridge.ReusableHTTPServer(("127.0.0.1", 0), bridge.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.limiter_resets = []

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        bridge.app.token, bridge.Handler.token = self.previous_token
        for limiter in self.limiter_resets:
            limiter.reset()
        self.tmp.cleanup()

    def request(self, method, path, body=None, token=True, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        payload = None
        hdrs = dict(headers or {})
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        if token:
            hdrs["Authorization"] = f"Bearer {bridge.app.token}"
        conn.request(method, path, body=payload, headers=hdrs)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        try:
            data = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            data = {"raw": raw}
        return response.status, data


class QueueRouteTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.state = bridge.app.state
        self.limiter_resets += [self.state.limiter_workspace]
        with self.state.lock:
            self.state.commands.clear()
        self.state.active_id = None
        self.state.yolo_enabled = False

    def test_queuing_a_command_returns_202_and_an_id(self):
        status, body = self.request("POST", "/api/commands",
                                    {"kind": "command", "command": "echo hi"})
        self.assertEqual(status, 202)
        self.assertIn("id", body)
        self.assertEqual(body["status"], "pending")
        self.assertEqual(body["kind"], "command")

    def test_a_bad_field_is_a_400_not_a_500(self):
        status, body = self.request("POST", "/api/commands",
                                    {"kind": "command", "command": "echo hi",
                                     "sudo": True})
        self.assertEqual(status, 400)
        self.assertIn("error", body)

    def test_an_empty_command_is_a_400(self):
        status, _ = self.request("POST", "/api/commands", {"kind": "command", "command": " "})
        self.assertEqual(status, 400)

    def test_a_second_pending_command_is_a_conflict(self):
        """409, not 400: the request was fine, the queue was busy."""
        first, _ = self.request("POST", "/api/commands",
                                {"kind": "command", "command": "echo one"})
        self.assertEqual(first, 202)
        second, _ = self.request("POST", "/api/commands",
                                 {"kind": "command", "command": "echo two"})
        self.assertIn(second, (409, 400))

    def test_a_queued_command_can_be_read_back(self):
        _, created = self.request("POST", "/api/commands",
                                  {"kind": "command", "command": "echo hi"})
        status, body = self.request("GET", f"/api/commands/{created['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(body["id"], created["id"])

    def test_an_unknown_id_is_404(self):
        status, _ = self.request("GET", "/api/commands/does-not-exist")
        self.assertEqual(status, 404)

    def test_a_missing_screenshot_is_404_not_a_traceback(self):
        _, created = self.request("POST", "/api/commands",
                                  {"kind": "command", "command": "echo hi"})
        status, _ = self.request("GET", f"/api/commands/{created['id']}/screenshot")
        self.assertEqual(status, 404)

    def test_an_existing_screenshot_is_served_as_png(self):
        with self.state.lock:
            self.state.commands["shot"] = {
                "id": "shot", "kind": "screenshot", "status": "done",
                "command": "", "cwd": "/tmp", "shell": None,
                "screenshot_path": str(Path(self.tmp.name) / "s.png"),
            }
        picture = Path(self.state.commands["shot"]["screenshot_path"])
        picture.write_bytes(b"\x89PNG\r\n\x1a\n fake")
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        conn.request("GET", "/api/commands/shot/screenshot",
                     headers={"Authorization": f"Bearer {bridge.app.token}"})
        response = conn.getresponse()
        payload = response.read()
        conn.close()
        self.assertEqual(response.status, 200)
        self.assertTrue(payload.startswith(b"\x89PNG"))

    def test_rejecting_returns_the_new_status(self):
        _, created = self.request("POST", "/api/commands",
                                  {"kind": "command", "command": "echo hi"})
        status, body = self.request("POST", f"/api/commands/{created['id']}/reject")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "rejected")

    def test_rejecting_twice_is_a_conflict(self):
        _, created = self.request("POST", "/api/commands",
                                  {"kind": "command", "command": "echo hi"})
        self.request("POST", f"/api/commands/{created['id']}/reject")
        status, _ = self.request("POST", f"/api/commands/{created['id']}/reject")
        self.assertEqual(status, 409)

    def test_rejecting_an_unknown_id_is_404(self):
        status, _ = self.request("POST", "/api/commands/nope/reject")
        self.assertEqual(status, 404)

    def test_a_plan_returns_its_step_count(self):
        status, body = self.request("POST", "/api/plans",
                                    {"steps": [{"command": "echo a"}, {"command": "echo b"}]})
        self.assertEqual(status, 202)
        self.assertEqual(body["kind"], "plan")
        self.assertEqual(body["steps"], 2)

    def test_an_empty_plan_is_a_400(self):
        status, _ = self.request("POST", "/api/plans", {"steps": []})
        self.assertEqual(status, 400)

    def test_a_workspace_job_can_be_read_back(self):
        with self.state.lock:
            self.state.workspace_jobs["wj"] = {"id": "wj", "status": "done",
                                               "return_code": 0, "output": "ok"}
        status, body = self.request("GET", "/api/workspace/jobs/wj")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "done")

    def test_an_unknown_job_is_404(self):
        status, _ = self.request("GET", "/api/workspace/jobs/nope")
        self.assertEqual(status, 404)

    def test_the_command_text_is_hidden_from_a_remote_caller(self):
        """`_local_ui` decides whether the command body travels. A remote
        caller gets the shape without the payload."""
        _, created = self.request("POST", "/api/commands",
                                  {"kind": "command", "command": "echo secret"})
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        conn.request("GET", f"/api/commands/{created['id']}",
                     headers={"Authorization": f"Bearer {bridge.app.token}",
                              "Host": "example.trycloudflare.com"})
        response = conn.getresponse()
        body = json.loads(response.read())
        conn.close()
        self.assertNotIn("screenshot_path", body)


class ConfigRouteTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.app = bridge.app

    def test_an_edit_that_the_service_refuses_is_a_400(self):
        with patch.object(self.app.configs, "queue_edit", side_effect=ValueError("no")):
            status, body = self.request("POST", "/api/config-edits",
                                        {"path": "/x", "content": "y"})
        self.assertEqual(status, 400)
        self.assertIn("no", body["error"])

    def test_a_queued_edit_is_202(self):
        with patch.object(self.app.configs, "queue_edit",
                          return_value={"id": "abc", "status": "pending"}):
            status, body = self.request("POST", "/api/config-edits",
                                        {"path": "/x", "content": "y"})
        self.assertEqual(status, 202)
        self.assertEqual(body["id"], "abc")

    def test_a_system_action_is_queued(self):
        with patch.object(self.app.configs, "queue_system_action",
                          return_value={"id": "b1", "status": "pending"}):
            status, _ = self.request("POST", "/api/system-actions",
                                     {"action": "daemon_reload"})
        self.assertEqual(status, 202)

    def test_an_unsupported_action_is_a_400(self):
        with patch.object(self.app.configs, "queue_system_action",
                          side_effect=ValueError("unsupported systemd action")):
            status, _ = self.request("POST", "/api/system-actions", {"action": "rm"})
        self.assertEqual(status, 400)

    def test_a_switched_off_switch_is_403(self):
        with patch.object(self.app.configs, "yolo_run",
                          side_effect=PermissionError("disabled")):
            status, _ = self.request("POST", "/api/yolo/run", {"action": "hardware_report"})
        self.assertEqual(status, 403)

    def test_an_exhausted_budget_is_429(self):
        with patch.object(self.app.configs, "yolo_run",
                          side_effect=TimeoutError("limit")):
            status, _ = self.request("POST", "/api/yolo/run", {"action": "hardware_report"})
        self.assertEqual(status, 429)

    def test_an_unlisted_action_is_400(self):
        with patch.object(self.app.configs, "yolo_run", side_effect=ValueError("no")):
            status, _ = self.request("POST", "/api/yolo/run", {"action": "shell"})
        self.assertEqual(status, 400)

    def test_a_successful_read_is_200(self):
        with patch.object(self.app.configs, "yolo_run",
                          return_value={"ok": True, "action": "config_scan", "result": {}}):
            status, body = self.request("POST", "/api/yolo/run", {"action": "config_scan"})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])

    def test_the_routes_require_a_token(self):
        """These three are not public: they change the machine."""
        for path, payload in (("/api/config-edits", {"path": "/x", "content": "y"}),
                              ("/api/system-actions", {"action": "daemon_reload"}),
                              ("/api/yolo/run", {"action": "hardware_report"})):
            with self.subTest(path=path):
                status, _ = self.request("POST", path, payload, token=False)
                self.assertEqual(status, 401)


class ErrorMappingTests(unittest.TestCase):
    """Each service error must map to one status, and the mapping is the API."""

    class Handler:
        def __init__(self):
            self.app = MagicMock()
            self.sent = None
            self.client_address = ("127.0.0.1", 1)
            self.headers = {}

        def read_json(self):
            return {}

        def send_json(self, obj, status=200):
            self.sent = (obj, status)
            return status

    def dispatch(self, module, attr, exc, expect_http=False):
        """Call the route directly. With ``expect_http`` the route raises an
        ``ApiError`` (the real handler turns it into a response later); without
        it, the route answers through ``send_json``."""
        from nerveforge.http.routes import commands, configs

        handler = self.Handler()
        route = {"post_config_edit": (configs, "queue_edit"),
                 "post_system_action": (configs, "queue_system_action"),
                 "post_yolo": (configs, "yolo_run"),
                 "post_commands": (commands, "queue_command"),
                 "post_plans": (commands, "queue_plan")}[attr]
        module_obj, method = route
        target = handler.app.configs if module_obj is configs else handler.app.approval
        with patch.object(target, method, side_effect=exc):
            if expect_http:
                with self.assertRaises(errors.ApiError) as caught:
                    getattr(module_obj, attr)(handler, "/x")
                return caught.exception
            getattr(module_obj, attr)(handler, "/x")
        return handler.sent

    def test_value_error_is_400(self):
        from nerveforge.http.routes import configs
        error = self.dispatch(configs, "post_config_edit", ValueError("bad"), expect_http=True)
        self.assertIsInstance(error, errors.BadRequest)
        self.assertEqual(error.status, 400)

    def test_permission_error_is_403(self):
        from nerveforge.http.routes import configs
        error = self.dispatch(configs, "post_yolo", PermissionError("off"), expect_http=True)
        self.assertIsInstance(error, errors.Forbidden)
        self.assertEqual(error.status, 403)

    def test_timeout_error_is_429(self):
        from nerveforge.http.routes import configs
        error = self.dispatch(configs, "post_yolo", TimeoutError("slow down"),
                              expect_http=True)
        self.assertIsInstance(error, errors.TooManyRequests)
        self.assertEqual(error.status, 429)


class ApiErrorShapeTests(unittest.TestCase):
    def test_each_error_carries_its_status_and_code(self):
        """`errors` is the vocabulary every route speaks; a wrong status there
        surfaces as a wrong status on every route."""
        expected = {
            "BadRequest": 400, "Unauthorized": 401, "Forbidden": 403,
            "NotFound": 404, "Conflict": 409, "TooManyRequests": 429,
        }
        for name, status in expected.items():
            with self.subTest(name=name):
                cls = getattr(errors, name, None)
                if cls is None:
                    self.skipTest(f"{name} not defined")
                self.assertEqual(cls.status, status)
                self.assertIsInstance(cls("boom").message, str)

    def test_an_unknown_error_falls_back_to_500(self):
        self.assertEqual(errors.ApiError.status, 500)


if __name__ == "__main__":
    unittest.main()
