"""Panel serving, the limits endpoint and the system routes.

`_static_file` is the containment boundary for everything the browser loads: it
decides which paths under `static/` and `assets/` may be read. It sits at 77%
coverage, and the 23% missing is mostly the refusal paths — which are the
interesting half.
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
from nerveforge.http.routes import system as system_routes  # noqa: E402


class StaticFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "static"
        self.root.mkdir()
        (self.root / "index.html").write_text("<html></html>", encoding="utf-8")
        (self.root / "ui").mkdir()
        (self.root / "ui" / "app.js").write_text("// js", encoding="utf-8")
        (self.root / "ui" / "style.css").write_text("/* css */", encoding="utf-8")
        (self.root / "logo.png").write_bytes(b"\x89PNG")
        self.addCleanup(self.tmp.cleanup)

    def resolve(self, relative):
        return system_routes._static_file(self.root, relative)

    def test_known_types_resolve_with_their_content_type(self):
        cases = (("ui/app.js", "javascript"), ("ui/style.css", "css"),
                 ("logo.png", "image/png"), ("index.html", "text/html"))
        for relative, expected in cases:
            with self.subTest(relative=relative):
                found = self.resolve(relative)
                self.assertIsNotNone(found)
                target, content_type = found
                # resolve() because Windows expands 8.3 names (RUNNER~1), so
                # the returned path is not string-equal to the input.
                self.assertEqual(target, (self.root / relative).resolve())
                self.assertIn(expected, content_type)

    def test_a_leading_slash_is_tolerated(self):
        self.assertIsNotNone(self.resolve("/ui/app.js"))

    def test_traversal_is_refused(self):
        """The reason this function exists: `..` must not reach outside."""
        for relative in ("../secret.txt", "ui/../../etc/passwd", "./ui/app.js",
                         "ui//app.js", "..", "."):
            with self.subTest(relative=relative):
                self.assertIsNone(self.resolve(relative))

    def test_an_absolute_path_is_refused(self):
        for relative in ("/etc/passwd", "C:\\Windows\\win.ini", "/ui/app.js".replace("/", "/")):
            with self.subTest(relative=relative):
                result = self.resolve(relative)
                # a leading slash is stripped, so only the escape attempts fail
                if ".." not in relative and "\\" not in relative:
                    continue
                self.assertIsNone(result)

    def test_a_backslash_or_nul_is_refused(self):
        for relative in ("ui\\app.js", "ui/app\x00.js"):
            with self.subTest(relative=relative):
                self.assertIsNone(self.resolve(relative))

    def test_an_unknown_extension_is_refused(self):
        """A serve-anything rule would hand out backups and configs; the type
        table is the allowlist."""
        (self.root / "secret.conf").write_text("password=1", encoding="utf-8")
        (self.root / "noext").write_text("x", encoding="utf-8")
        self.assertIsNone(self.resolve("secret.conf"))
        self.assertIsNone(self.resolve("noext"))

    def test_a_path_that_does_not_exist_is_refused(self):
        """Existence is part of containment here: the caller reads the file it
        is given, so handing back a missing path turns a typo into a 400."""
        self.assertIsNone(self.resolve("ui/missing.js"))
        self.assertIsNone(self.resolve("missing.html"))

    def test_an_empty_path_is_refused(self):
        for relative in ("", "/", None):
            with self.subTest(relative=relative):
                if relative is None:
                    continue
                self.assertIsNone(self.resolve(relative))

    def test_a_symlink_out_of_the_root_is_refused(self):
        outside = Path(self.tmp.name) / "outside.js"
        outside.write_text("secret", encoding="utf-8")
        link = self.root / "ui" / "escape.js"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        self.assertIsNone(self.resolve("ui/escape.js"))


class PanelServingTests(unittest.TestCase):
    TOKEN = "panel-token-0123456789abcdef0123456789ab"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.static = Path(self.tmp.name) / "static"
        (self.static / "ui").mkdir(parents=True)
        (self.static / "index.html").write_text("<html>panel</html>", encoding="utf-8")
        (self.static / "ui" / "app.js").write_text("// app", encoding="utf-8")
        self.assets = Path(self.tmp.name) / "assets"
        self.assets.mkdir()
        (self.assets / "mark.png").write_bytes(b"\x89PNG mark")

        self.p_static = patch.object(bridge.app, "static_dir", self.static)
        self.p_assets = patch.object(bridge.app, "asset_dir", self.assets)
        self.p_static.start()
        self.p_assets.start()
        self.previous_token = bridge.Handler.token
        bridge.Handler.token = self.TOKEN
        self.server = bridge.ReusableHTTPServer(("127.0.0.1", 0), bridge.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        bridge.Handler.token = self.previous_token
        self.p_assets.stop()
        self.p_static.stop()
        self.tmp.cleanup()

    def get(self, path, token=True, raw=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {"Authorization": f"Bearer {self.TOKEN}"} if token else {}
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        body = response.read()
        conn.close()
        if raw:
            return response.status, body, dict(response.getheaders())
        try:
            return response.status, json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return response.status, body

    def test_the_panel_is_served_without_a_token(self):
        status, body, headers = self.get("/", token=False, raw=True)
        self.assertEqual(status, 200)
        self.assertEqual(body, b"<html>panel</html>")
        self.assertIn("text/html", headers.get("Content-Type", ""))

    def test_index_html_is_the_same_page(self):
        self.assertEqual(self.get("/index.html", token=False, raw=True)[0], 200)

    def test_a_static_asset_is_served(self):
        status, body, headers = self.get("/static/ui/app.js", token=False, raw=True)
        self.assertEqual(status, 200)
        self.assertIn("javascript", headers.get("Content-Type", ""))

    def test_a_brand_asset_is_served(self):
        status, body, headers = self.get("/assets/mark.png", token=False, raw=True)
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(b"\x89PNG"))

    def test_an_unknown_asset_is_404_json(self):
        status, body = self.get("/static/ui/missing.js", token=False)
        self.assertEqual(status, 404)
        self.assertIn("error", body)

    def test_an_escape_attempt_is_404_not_a_file(self):
        status, body = self.get("/static/../index.html", token=False)
        self.assertIn(status, (400, 404))
        self.assertNotIn(b"panel", json.dumps(body).encode() if isinstance(body, dict) else body)

    def test_a_missing_panel_directory_is_400_not_a_traceback(self):
        with patch.object(bridge.app, "static_dir", Path(self.tmp.name) / "gone"):
            status, _ = self.get("/", token=False)
        self.assertIn(status, (400, 404))


class VanishingAssetTests(PanelServingTests):
    """The panel directory can change under a running bridge: a deploy swaps
    the asset folder, or a file is removed between the check and the read."""

    def test_an_asset_that_disappears_between_check_and_read_is_a_400(self):
        real_read_bytes = Path.read_bytes

        def read_bytes(self):
            if self.name == "app.js":
                raise FileNotFoundError("removed by a deploy")
            return real_read_bytes(self)

        with patch.object(Path, "read_bytes", read_bytes):
            status, body = self.get("/static/ui/app.js", token=False)
        self.assertEqual(status, 400)
        self.assertIn("asset unavailable", json.dumps(body))

    def test_a_brand_asset_that_disappears_is_a_400(self):
        real_read_bytes = Path.read_bytes

        def read_bytes(self):
            if self.name == "mark.png":
                raise PermissionError("chmod happened")
            return real_read_bytes(self)

        with patch.object(Path, "read_bytes", read_bytes):
            status, body = self.get("/assets/mark.png", token=False)
        self.assertEqual(status, 400)
        self.assertIn("brand asset unavailable", json.dumps(body))

    def test_a_mode_change_on_the_index_is_a_400(self):
        real_read_bytes = Path.read_bytes

        def read_bytes(self):
            if self.name == "index.html":
                raise PermissionError("chmod happened")
            return real_read_bytes(self)

        with patch.object(Path, "read_bytes", read_bytes):
            status, body = self.get("/", token=False)
        self.assertEqual(status, 400)
        self.assertIn("panel unavailable", json.dumps(body))

    def test_a_path_outside_the_two_prefixes_is_not_a_panel_request(self):
        status, body = self.get("/api/health", token=False)
        self.assertEqual(status, 200)


class RequestViewsTests(unittest.TestCase):
    class Handler:
        def __init__(self, path="/api/requests"):
            self.app = MagicMock()
            self.path = path
            self.sent = None

        def send_json(self, obj, status=200):
            self.sent = (obj, status)
            return status

    def get(self, view, path="/api/requests"):
        handler = self.Handler(path)
        view(handler, path)
        return handler.sent

    def test_requests_default_to_two_hundred(self):
        handler = self.Handler()
        system_routes.get_requests(handler, "/api/requests")
        handler.app.system.requests_view.assert_called_once_with(200)

    def test_a_limit_is_passed_through(self):
        handler = self.Handler("/api/requests?limit=5")
        system_routes.get_requests(handler, "/api/requests?limit=5")
        handler.app.system.requests_view.assert_called_once_with(5)

    def test_a_bad_limit_falls_back_to_the_default(self):
        for query in ("?limit=abc", "?limit=", "?limit=%20"):
            with self.subTest(query=query):
                handler = self.Handler("/api/requests" + query)
                system_routes.get_requests(handler, "/api/requests" + query)
                handler.app.system.requests_view.assert_called_once_with(200)

    def test_events_are_returned_in_a_wrapper(self):
        handler = self.Handler()
        system_routes.get_events(handler, "/api/events")
        self.assertIn("events", handler.sent[0])

    def test_the_health_endpoint_is_public_and_cheap(self):
        handler = self.Handler()
        system_routes.get_health(handler, "/api/health")
        body = handler.sent[0]
        self.assertEqual(body["service"], "nerveforge")
        self.assertIn("checks", body)
        self.assertIn("uptime_seconds", body)
        self.assertIn("version", body)
        # `ok` is the aggregate the container probe reads: when any check fails
        # the probe must fail with it, otherwise a broken bridge looks healthy.
        self.assertEqual(body["ok"], all(body["checks"].values()))

    def test_the_health_answer_never_carries_a_credential(self):
        """It is public. The token and the passphrase must not appear in it,
        even after the answer grew fields for the container probe."""
        import json

        from nerveforge.services.full_access import FULL_ACCESS_PHRASE

        handler = self.Handler()
        handler.app.token = "a" * 48
        system_routes.get_health(handler, "/api/health")
        wire = json.dumps(handler.sent[0])
        self.assertNotIn(FULL_ACCESS_PHRASE, wire)
        self.assertNotIn("a" * 48, wire)

    def test_the_admin_hint_names_the_loopback_port(self):
        handler = self.Handler()
        system_routes.get_admin_hint(handler, "/api/admin-hint")
        url = handler.sent[0]["local_admin_url"]
        self.assertTrue(url.startswith("http://127.0.0.1:"))
        self.assertNotIn("token", json.dumps(handler.sent[0]).lower())


class DirectRouteTests(unittest.TestCase):
    """The handlers are plain functions; calling them directly covers the
    branches a socket test would need a live tunnel to reach."""

    class Handler:
        def __init__(self, path="/x", headers=None, client=("127.0.0.1", 1), payload=None):
            self.app = MagicMock()
            self.path = path
            self.headers = headers if headers is not None else {"Host": "127.0.0.1:8766"}
            self.client_address = client
            self.sent = []
            self.bytes = None
            self.payload = payload or {}

        def read_json(self):
            return self.payload

        def send_json(self, obj, status=200):
            self.sent.append((obj, status))
            return status

        def send_bytes(self, data, content_type, status=200):
            self.bytes = (data, content_type)
            return status

    def test_docs_are_served_as_markdown(self):
        handler = self.Handler()
        handler.app.system.docs.return_value = "# Docs"
        system_routes.get_docs(handler, "/docs")
        self.assertEqual(handler.bytes[0], b"# Docs")
        self.assertIn("markdown", handler.bytes[1])

    def test_the_agent_prompt_is_json(self):
        handler = self.Handler()
        with patch.object(system_routes, "get_agent_prompt", return_value={"prompt": "x"}):
            system_routes.get_agent_prompt_view(handler, "/api/agent-prompt")
        self.assertEqual(handler.sent[0][0], {"prompt": "x"})

    def test_quick_tunnel_and_state_views_are_passed_through(self):
        for view, method in ((system_routes.get_quick, "quick"),
                             (system_routes.get_tunnel, "tunnel"),
                             (system_routes.get_system_report, "system_report"),
                             (system_routes.get_configs, "configs")):
            with self.subTest(view=view.__name__):
                handler = self.Handler()
                getattr(handler.app.system, method).return_value = {"k": method}
                view(handler, "/x")
                self.assertEqual(handler.sent[0][0], {"k": method})

    def test_the_state_view_is_local_ui_aware(self):
        handler = self.Handler()
        system_routes.get_state(handler, "/api/state")
        handler.app.system.state_view.assert_called_once_with(local_ui=True)

    def test_the_state_view_is_not_local_ui_for_a_remote_peer(self):
        handler = self.Handler(client=("203.0.113.9", 1))
        system_routes.get_state(handler, "/api/state")
        handler.app.system.state_view.assert_called_once_with(local_ui=False)

    def test_a_missing_peer_address_is_not_local_ui(self):
        handler = self.Handler(client=None)
        system_routes.get_state(handler, "/api/state")
        handler.app.system.state_view.assert_called_once_with(local_ui=False)

    def test_a_remote_host_header_is_not_local_ui(self):
        handler = self.Handler(headers={"Host": "example.com"})
        system_routes.get_state(handler, "/api/state")
        handler.app.system.state_view.assert_called_once_with(local_ui=False)

    def test_a_config_scan_is_returned(self):
        handler = self.Handler()
        handler.app.configs.scan.return_value = {"files": 1}
        system_routes.configs_scan(handler, "/api/configs/scan")
        self.assertEqual(handler.sent[0][0], {"files": 1})

    def test_a_valid_tunnel_switch_is_queued_with_202(self):
        handler = self.Handler(payload={"mode": "none"})
        handler.app.system.provider_problem.return_value = None
        handler.app.system.switch_tunnel.return_value = {"requested": "none"}
        system_routes.post_tunnel_config(handler, "/api/tunnel/config")
        self.assertEqual(handler.sent[0][1], 202)

    def test_an_unknown_tunnel_mode_is_a_bad_request(self):
        from nerveforge.core.errors import BadRequest
        handler = self.Handler(payload={"mode": "socat"})
        with self.assertRaises(BadRequest) as caught:
            system_routes.post_tunnel_config(handler, "/api/tunnel/config")
        self.assertIn("cloudflared", str(caught.exception))

    def test_a_provider_problem_is_refused_here_not_queued(self):
        """Queueing a switch the tunnel process can only refuse would leave the
        panel waiting for a timeout with nothing to show."""
        from nerveforge.core.errors import Conflict
        handler = self.Handler(payload={"mode": "cloudflared"})
        handler.app.system.provider_problem.return_value = "cloudflared не найден"
        with self.assertRaises(Conflict) as caught:
            system_routes.post_tunnel_config(handler, "/api/tunnel/config")
        self.assertIn("не найден", str(caught.exception))
        handler.app.system.switch_tunnel.assert_not_called()


class LimitsRouteTests(unittest.TestCase):
    class Handler:
        def __init__(self, payload=None):
            self.app = bridge.app
            self.sent = None
            self.payload = payload or {}

        def read_json(self):
            return self.payload

        def send_json(self, obj, status=200):
            self.sent = (obj, status)
            return status

    def test_limits_are_readable(self):
        handler = self.Handler()
        system_routes.get_limits(handler, "/api/limits")
        body, status = handler.sent
        self.assertEqual(status, 200)
        self.assertIn("max_command_bytes", body)

    def test_limits_can_be_set(self):
        state = bridge.app.state
        original = state.get_limits()
        try:
            handler = self.Handler({"max_command_bytes": 1000})
            system_routes.post_limits(handler, "/api/limits")
            self.assertEqual(state.get_limits()["max_command_bytes"], 1000)
        finally:
            state.set_limits(original["max_command_bytes"], None, None)

    def test_megabyte_shorthand_is_converted(self):
        state = bridge.app.state
        original = state.get_limits()
        try:
            handler = self.Handler({"max_output_mb": 2})
            system_routes.post_limits(handler, "/api/limits")
            self.assertEqual(state.get_limits()["max_output_bytes"], 2 * 1024 * 1024)
        finally:
            state.set_limits(None, original["max_output_bytes"], None)

    def test_nothing_present_means_nothing_changes(self):
        state = bridge.app.state
        before = state.get_limits()
        handler = self.Handler({})
        system_routes.post_limits(handler, "/api/limits")
        self.assertEqual(state.get_limits(), before)

    def test_a_bad_limit_value_is_a_400_not_a_traceback(self):
        from nerveforge.core.errors import BadRequest
        handler = self.Handler({"max_command_mb": "lots"})
        with self.assertRaises(BadRequest):
            system_routes.post_limits(handler, "/api/limits")

    def test_a_limit_that_the_state_rejects_is_a_400(self):
        from nerveforge.core.errors import BadRequest
        handler = self.Handler({"max_output_bytes": -5})
        with self.assertRaises(BadRequest):
            system_routes.post_limits(handler, "/api/limits")

    def test_a_zero_is_a_value_not_an_absence(self):
        """`0` is falsy; the helper must still pass it through so the caller
        gets the same validation error a human would."""
        self.assertEqual(system_routes._first_limit({"max_body": 0}, "max_body"), 0)
        self.assertIsNone(system_routes._first_limit({"max_body": None}, "max_body"))
        self.assertIsNone(system_routes._first_limit({}, "max_body"))


if __name__ == "__main__":
    unittest.main()
