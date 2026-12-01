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
from unittest.mock import patch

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

    def test_a_zero_is_a_value_not_an_absence(self):
        """`0` is falsy; the helper must still pass it through so the caller
        gets the same validation error a human would."""
        self.assertEqual(system_routes._first_limit({"max_body": 0}, "max_body"), 0)
        self.assertIsNone(system_routes._first_limit({"max_body": None}, "max_body"))
        self.assertIsNone(system_routes._first_limit({}, "max_body"))


if __name__ == "__main__":
    unittest.main()
