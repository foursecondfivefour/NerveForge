"""Review stage 2 (HTTP layer): router, listeners, route modules."""
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.core.errors import BadRequest  # noqa: E402
from nerveforge.http import base_handler  # noqa: E402
from nerveforge.http.app import LocalBridgeHandler, build_routes_only  # noqa: E402
from nerveforge.http.router import RouteTable  # noqa: E402
from nerveforge.http.routes import public_upload, toolkit  # noqa: E402


class Recorder:
    """The handler surface the router and the routes use, nothing more."""

    def __init__(self, path="/", headers=None, client=("127.0.0.1", 1), token_ok=False):
        self.path = path
        self.headers = headers or {}
        self.client_address = client
        self.command = "GET"
        self.sent = []
        self.token_ok = token_ok
        self.auth_asked = 0

    def send_json(self, obj, status=200, extra_headers=None):
        self.sent.append((status, obj))

    def authorized(self):
        self.auth_asked += 1
        if not self.token_ok:
            self.send_json({"error": "unauthorized"}, 401)
        return self.token_ok


class RouterPassTests(unittest.TestCase):
    def test_a_prefix_on_an_exact_route_does_not_beat_a_pattern(self):
        table = RouteTable()
        table.add("mixed", lambda h, p: "mixed", methods=("GET",), exact=("/x",), prefixes=("/x/",))
        table.add("specific", lambda h, p: "specific", methods=("GET",),
                  pattern=re.compile(r"^/x/special$"))
        self.assertEqual(table.resolve("/x/special", "GET").name, "specific")
        self.assertEqual(table.resolve("/x", "GET").name, "mixed")
        self.assertEqual(table.resolve("/x/other", "GET").name, "mixed")

    def test_the_panel_still_serves_its_exact_paths_and_prefixes(self):
        table = build_routes_only()
        for path in ("/", "/index.html", "/static/ui/shell.js", "/assets/logo.svg"):
            with self.subTest(path=path):
                self.assertEqual(table.resolve(path, "GET").name, "panel")

    def test_every_route_is_registered_once(self):
        table = build_routes_only()
        keys = [(r.name, r.methods, r.exact, r.prefixes, r.pattern and r.pattern.pattern)
                for r in table.routes]
        duplicates = sorted({k[0] for k in keys if keys.count(k) > 1})
        self.assertEqual(duplicates, [])


class GetAuthTests(unittest.TestCase):
    """GET auth follows the route's own `public` flag, not a list of prefixes."""

    def handler(self, table, path, token_ok=False):
        recorder = Recorder(path=path, token_ok=token_ok)
        recorder.app = SimpleNamespace(table=table)
        return recorder

    def test_a_non_public_get_route_anywhere_needs_the_token(self):
        table = RouteTable()
        table.add("secret", lambda h, p: h.send_json({"secret": 1}), methods=("GET",),
                  exact=("/api/brand-new",))
        handler = self.handler(table, "/api/brand-new")
        LocalBridgeHandler.route_get(handler, "/api/brand-new")
        self.assertEqual(handler.sent, [(401, {"error": "unauthorized"})])

    def test_a_public_get_route_does_not(self):
        table = RouteTable()
        table.add("open", lambda h, p: h.send_json({"ok": 1}), methods=("GET",), public=True,
                  exact=("/api/open",))
        handler = self.handler(table, "/api/open")
        LocalBridgeHandler.route_get(handler, "/api/open")
        self.assertEqual(handler.sent, [(200, {"ok": 1})])
        self.assertEqual(handler.auth_asked, 0)

    def test_every_registered_get_route_is_public_or_guarded(self):
        table = build_routes_only()
        open_gets = sorted(r.name for r in table.routes if "GET" in r.methods and r.public)
        self.assertEqual(open_gets, ["admin_hint", "agent_prompt", "docs", "health", "panel"])


class LocalUiTests(unittest.TestCase):
    def check(self, host, client=("127.0.0.1", 5)):
        return base_handler.local_ui(Recorder(headers={"Host": host}, client=client))

    def test_loopback_hosts_with_and_without_a_port(self):
        for host in ("127.0.0.1", "127.0.0.1:8766", "localhost", "LOCALHOST:8766", "[::1]:8766", "::1"):
            with self.subTest(host=host):
                self.assertTrue(self.check(host))

    def test_lookalike_hosts_are_not_local(self):
        for host in ("localhost.example.com", "127.0.0.1.nip.io", "127.0.0.1.nip.io:80",
                     "localhostx", "", "[::1", "example.trycloudflare.com"):
            with self.subTest(host=host):
                self.assertFalse(self.check(host))

    def test_a_remote_peer_is_never_local(self):
        self.assertFalse(self.check("127.0.0.1:8766", client=("203.0.113.9", 1)))
        self.assertFalse(self.check("127.0.0.1:8766", client=None))


class LegacyJsonUploadTests(unittest.TestCase):
    def wants(self, path, headers, target=None):
        return public_upload.wants_legacy_json(Recorder(path=target or path, headers=headers), path)

    def test_the_old_document_is_still_recognised(self):
        self.assertTrue(self.wants("/api/public/scripts", {"Content-Type": "application/json"}))
        self.assertTrue(self.wants("/api/public/assets", {"Content-Type": "application/json; charset=utf-8"}))

    def test_a_named_json_file_is_streamed(self):
        headers = {"Content-Type": "application/json", "X-Filename": "config.json"}
        self.assertFalse(self.wants("/api/public/scripts", headers))
        self.assertFalse(self.wants("/api/public/scripts", {"Content-Type": "application/json"},
                                    target="/api/public/scripts?filename=config.json"))

    def test_endpoints_without_a_json_form_never_take_it(self):
        for path in ("/api/public/media", "/api/public/docs", "/api/public/archive"):
            with self.subTest(path=path):
                self.assertFalse(self.wants(path, {"Content-Type": "application/json"}))


class TimeoutFieldTests(unittest.TestCase):
    def test_valid_timeouts(self):
        self.assertEqual(toolkit._timeout({}), 60.0)
        self.assertEqual(toolkit._timeout({"timeout": 1}), 1.0)
        self.assertEqual(toolkit._timeout({"timeout": 600.0}), 600.0)

    def test_invalid_timeouts_are_a_400(self):
        for value in ("abc", "30", -1, 0, 1e9, True, None, float("nan"), [5]):
            with self.subTest(value=value), self.assertRaises(BadRequest):
                toolkit._timeout({"timeout": value})

    def test_the_docs_call_route_validates_before_calling(self):
        handler = Recorder()
        handler.read_json = lambda: {"id": "context7", "tool": "x", "timeout": "soon"}
        called = []
        handler.app = SimpleNamespace(mcp=SimpleNamespace(
            always_on=lambda: (), call=lambda *a, **k: called.append(a)))
        with self.assertRaises(BadRequest):
            toolkit.post_mcp_docs_call(handler, "/api/mcp/docs/call")
        self.assertEqual(called, [])


class DispatchSafetyNetTests(unittest.TestCase):
    def test_an_unexpected_exception_is_a_json_500(self):
        handler = object.__new__(base_handler.BaseJsonHandler)
        handler.command, handler.path = "GET", "/yolo/state"
        sent = []
        handler.send_json = lambda obj, status=200, extra_headers=None: sent.append((status, obj))

        def boom(path):
            raise RuntimeError("state lock broken")

        from contextlib import redirect_stderr
        from io import StringIO
        err = StringIO()
        with redirect_stderr(err):
            handler._dispatch(boom)
        self.assertEqual(sent, [(500, {"error": "internal error", "code": "internal"})])
        self.assertIn("state lock broken", err.getvalue())
        self.assertNotIn("state lock broken", str(sent))


if __name__ == "__main__":
    unittest.main()
