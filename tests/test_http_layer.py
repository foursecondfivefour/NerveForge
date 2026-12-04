import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nerveforge import bridge
from nerveforge import platform_support as host
from nerveforge.core.errors import BadRequest, NotFound
from nerveforge.core.jobstore import JobStore
from nerveforge.http.router import RouteTable, dispatch
from nerveforge.service.state import ReceiverState


class RouteTableTests(unittest.TestCase):
    def test_a_specific_route_wins_over_a_prefix_that_also_covers_it(self):
        """`/api/skills/*` must not swallow `/api/skills/bundle`.

        A prefix cannot say where a path ends, so registration order decided
        this before — and a route added underneath an existing prefix silently
        went to the wrong handler.
        """
        import re

        table = RouteTable()
        table.add("one", lambda h, p: "one", methods=("GET",), prefixes=("/api/skills/",))
        table.add("bundle", lambda h, p: "bundle", methods=("GET",), exact=("/api/skills/bundle",))
        table.add("doc", lambda h, p: "doc", methods=("GET",),
                  pattern=re.compile(r"^/api/skills/[^/]+/SKILL\.md$"))
        self.assertEqual(table.resolve("/api/skills/binary-triage").name, "one")
        self.assertEqual(table.resolve("/api/skills/bundle", "GET").name, "bundle")
        self.assertEqual(table.resolve("/api/skills/binary-triage/SKILL.md", "GET").name, "doc")

    def test_a_pattern_with_the_wrong_method_still_beats_a_prefix(self):
        """405 for the right resource, not 200 from the wrong handler."""
        import re

        table = RouteTable()
        table.add("one", lambda h, p: None, methods=("GET",), prefixes=("/api/skills/",))
        table.add("doc", lambda h, p: None, methods=("GET",),
                  pattern=re.compile(r"^/api/skills/[^/]+/SKILL\.md$"))
        self.assertEqual(table.resolve("/api/skills/x/SKILL.md", "POST").name, "doc")

    def test_exact_prefix_and_pattern_matching(self):
        table = RouteTable()
        table.add("a", lambda h, p: None, methods=("GET",), exact=("/api/a",))
        table.add("b", lambda h, p: None, methods=("POST",), prefixes=("/api/b/",))
        table.add("c", lambda h, p: None, methods=("GET",), pattern=__import__("re").compile(r"^/api/c/[^/]+$"))
        self.assertEqual(table.resolve("/api/a").name, "a")
        self.assertEqual(table.resolve("/api/b/x").name, "b")
        self.assertEqual(table.resolve("/api/c/x").name, "c")
        self.assertIsNone(table.resolve("/api/nope"))

    def test_method_mismatch_still_resolves_for_405(self):
        table = RouteTable()
        table.add("only_get", lambda h, p: None, methods=("GET",), exact=("/api/x",))
        self.assertEqual(table.resolve("/api/x", "POST").name, "only_get")
        self.assertIsNotNone(table.resolve("/api/x", "GET"))

    def test_public_paths_are_listed(self):
        table = RouteTable()
        table.add("public", lambda h, p: None, methods=("POST",), public=True,
                  exact=("/api/public/assets",))
        table.add("private", lambda h, p: None, methods=("GET",), exact=("/api/state",))
        self.assertEqual(table.public_paths(), ["/api/public/assets"])
        names = [row["name"] for row in table.table()]
        self.assertEqual(names, ["public", "private"])

    def test_dispatch_maps_missing_route_and_wrong_method(self):
        class Handler:
            token = "t"

            def send_json(self, obj, status=200):
                self.sent = (obj, status)
                return status

            def authorized(self):
                return True

        handler = Handler()
        table = RouteTable()
        self.assertEqual(dispatch(handler, table, "GET", "/api/none"), 404)
        table.add("get_only", lambda h, p: h.send_json({"ok": True}), methods=("GET",), exact=("/api/x",))
        self.assertEqual(dispatch(handler, table, "POST", "/api/x"), 405)

    def test_dispatch_requires_auth_for_protected_routes(self):
        calls = []

        class Handler:
            token = "t"

            def send_json(self, obj, status=200):
                calls.append(("json", obj, status))
                return status

            def authorized(self):
                calls.append(("auth",))
                return False

        table = RouteTable()
        table.add("state", lambda h, p: h.send_json({}), methods=("GET",), exact=("/api/state",))
        dispatch(Handler(), table, "GET", "/api/state")
        self.assertIn(("auth",), calls)


class ReceiverStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = ReceiverState(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_arm_and_auto_disarm_on_idle(self):
        self.state.arm_uzhas(True, 3600)
        state = self.state.uzhas_state()
        self.assertTrue(state["armed"])
        self.assertEqual(state["duration_seconds"], 3600)
        self.state.arm_uzhas(True, 3600, now=time.monotonic() - self.state.uzhas_idle_seconds - 5)
        expired = self.state.uzhas_state()
        self.assertFalse(expired["armed"])
        self.assertEqual(expired["reason"], "idle timeout")

    def test_disarm_clears_timers(self):
        self.assertTrue(self.state.arm_uzhas(True, 3600))
        # arm_uzhas returns True whenever the effective state changes.
        self.assertTrue(self.state.arm_uzhas(False, 3600))
        self.assertFalse(self.state.uzhas_enabled)
        self.assertEqual(self.state.uzhas_state()["seconds_remaining"], 0)

    def test_public_and_workspace_rate_limits(self):
        from nerveforge.service import state as state_module
        with patch.object(state_module, "PUBLIC_SCRIPT_MAX_PER_MINUTE", 2):
            self.assertTrue(self.state.take_public_slot())
            self.assertTrue(self.state.take_public_slot())
            self.assertFalse(self.state.take_public_slot())

    def test_limits_validation_flows_through_state(self):
        with self.assertRaises(ValueError):
            self.state.set_limits(max_body=0)
        self.assertEqual(self.state.set_limits(max_body=1024)["max_body_bytes"], 1024)

    def test_audit_logs_and_events(self):
        self.state.log_workspace("write", "a.txt")
        self.state.log_yolo("hardware_report")
        events = self.state.recent_events()
        self.assertEqual(len(events), 2)
        self.assertTrue(all("source" in item for item in events))

    def test_requests_are_capped_and_reversed(self):
        for index in range(3):
            self.state.add_request({"path": f"/{index}"})
        self.assertEqual([r["path"] for r in self.state.requests(2)], ["/2", "/1"])


class JobStoreCompatibilityTests(unittest.TestCase):
    def test_default_active_statuses_cover_both_queues(self):
        store = JobStore("x", max_history=1)
        store["a"] = {"id": "a", "status": "pending", "created_at": 1}
        store["b"] = {"id": "b", "status": "running", "created_at": 2}
        store["c"] = {"id": "c", "status": "queued", "created_at": 3}
        store["d"] = {"id": "d", "status": "executing", "created_at": 4}
        self.assertEqual(store.evict_finished(), [])
        self.assertEqual(len(store), 4)


class ShellRegistryTests(unittest.TestCase):
    def test_registry_covers_common_hosts(self):
        ids = {entry["id"] for entry in host.SHELL_REGISTRY}
        for expected in ("bash", "zsh", "sh", "fish", "powershell", "pwsh", "cmd", "wsl"):
            self.assertIn(expected, ids)

    def test_shell_kind_mapping(self):
        self.assertEqual(host.shell_kind("wsl-bash"), "wsl")
        self.assertEqual(host.shell_kind("pwsh"), "powershell")
        self.assertEqual(host.shell_kind("fish"), "posix")
        self.assertIsNone(host.shell_kind("nope"))

    def test_linux_host_discovers_only_posix_shells(self):
        with patch.object(host, "is_windows", return_value=False), \
             patch.object(host, "is_android", return_value=False):
            ids = {item["id"] for item in host.available_shells()}
        self.assertNotIn("cmd", ids)
        self.assertNotIn("wsl", ids)


class UniversalUploadTests(unittest.TestCase):
    def test_allowlist_includes_system_and_script_extensions(self):
        from nerveforge import workspace_manager as ws
        for suffix in (".sh", ".ps1", ".py", ".json", ".service", ".cs", ".shader", ".dockerfile"):
            self.assertIn(suffix, ws.PUBLIC_UPLOAD_SUFFIXES)
        for suffix in (".exe", ".so", ".zip", ".bin"):
            self.assertNotIn(suffix, ws.PUBLIC_UPLOAD_SUFFIXES)

    def test_quick_exposes_upload_capabilities(self):
        quick = bridge.quick_state()
        upload = quick["capabilities"]["public_upload"]
        self.assertEqual(upload["max_bytes"], 64 * 1024)
        self.assertIn(".sh", upload["extensions"])
        self.assertIn("shells", quick["platform"])


class BridgeCompositionTests(unittest.TestCase):
    def test_bridge_is_a_thin_composition_root(self):
        root = Path(__file__).resolve().parents[1] / "src" / "nerveforge"
        self.assertLess(len((root / "bridge.py").read_text(encoding="utf-8").splitlines()), 320)
        for module in ("http/app.py", "http/router.py", "services/approval.py",
                       "services/full_access.py", "services/workspace.py",
                       "services/configs.py", "service/state.py"):
            self.assertTrue((root / module).is_file(), module)

    def test_routes_cover_every_public_endpoint(self):
        names = bridge.app.table.names()
        for expected in ("panel", "docs", "health", "limits_get", "limits_set", "commands_queue",
                         "plans_queue", "command_approve", "command_reject", "full_access_run",
                         "workspace", "public_upload", "config_edit"):
            self.assertIn(expected, names)

    def test_legacy_alias_writes_go_to_state(self):
        bridge.yolo_enabled = False
        bridge.yolo_enabled = True
        try:
            self.assertTrue(bridge.state.yolo_enabled)
        finally:
            bridge.yolo_enabled = False

    def test_errors_carry_status_codes(self):
        self.assertEqual(BadRequest("x").status, 400)
        self.assertEqual(NotFound("x").status, 404)


if __name__ == "__main__":
    unittest.main()

class ImportSideEffectTests(unittest.TestCase):
    """Importing the package must not create files, dirs or tokens."""

    def test_import_does_not_touch_home(self):
        import os
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, HOME=home)
            env.pop("XDG_CONFIG_HOME", None)
            env.pop("XDG_DATA_HOME", None)
            # Path.home() reads USERPROFILE on Windows and HOME elsewhere; without
            # both the child writes the token into the real profile directory.
            env["USERPROFILE"] = home
            env["HOMEDRIVE"], env["HOMEPATH"] = os.path.splitdrive(home)
            env["APPDATA"] = str(Path(home) / "AppData" / "Roaming")
            env["LOCALAPPDATA"] = str(Path(home) / "AppData" / "Local")
            src = str(Path(__file__).resolve().parents[1] / "src")
            result = subprocess.run(
                [sys.executable, "-c",
                 f"import sys; sys.path.insert(0, {src!r}); import nerveforge.bridge as b; "
                 "print(b.app.token == '')"],
                env=env, capture_output=True, text=True, timeout=120,
                encoding="utf-8", errors="replace")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("True", result.stdout)
            created = [name for name in Path(home).rglob("*")]
            self.assertEqual(created, [], f"import created files: {created}")

    def test_bootstrap_is_idempotent_and_creates_token(self):
        import os
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, HOME=home)
            env.pop("XDG_CONFIG_HOME", None)
            env.pop("XDG_DATA_HOME", None)
            # Path.home() reads USERPROFILE on Windows and HOME elsewhere; without
            # both the child writes the token into the real profile directory.
            env["USERPROFILE"] = home
            env["HOMEDRIVE"], env["HOMEPATH"] = os.path.splitdrive(home)
            env["APPDATA"] = str(Path(home) / "AppData" / "Roaming")
            env["LOCALAPPDATA"] = str(Path(home) / "AppData" / "Local")
            src = str(Path(__file__).resolve().parents[1] / "src")
            script = (
                f"import sys; sys.path.insert(0, {src!r})\n"
                "import nerveforge.bridge as b\n"
                "first = b.bootstrap()\n"
                "second = b.bootstrap()\n"
                "print(len(first) >= 32, first == second, b.app.token == first)\n"
            )
            result = subprocess.run([sys.executable, "-c", script], env=env,
                                    capture_output=True, text=True, timeout=120,
                                    encoding="utf-8", errors="replace")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("True True True", result.stdout)
            # Mirror nerveforge.paths.config_dir() instead of assuming POSIX
            # layout: on Windows the token lives under %APPDATA%\NerveForge.
            if os.name == "nt":
                token_file = Path(env["APPDATA"]) / "NerveForge" / "token"
            else:
                token_file = Path(home) / ".config" / "nerveforge" / "token"
            self.assertTrue(token_file.is_file(), token_file)
            if os.name == "nt":
                return  # Windows ACLs are inherited; POSIX mode bits do not apply

            self.assertEqual(token_file.stat().st_mode & 0o777, 0o600)


class BearerEnforcementTests(unittest.TestCase):
    """Every non-public route must reject a missing or wrong token."""

    PROTECTED_GET = ("/api/state", "/api/quick", "/api/limits", "/api/tunnel", "/api/events",
                     "/api/requests", "/api/full-access/state", "/api/configs",
                     "/api/system/report", "/api/commands/does-not-exist")
    PROTECTED_POST = ("/api/limits", "/api/commands", "/api/plans", "/api/full-access/run",
                      "/api/workspace/list", "/api/yolo/run", "/api/config-edits",
                      "/api/system-actions", "/api/full-access/config", "/api/full-access/stop",
                      "/api/tunnel/config")

    def setUp(self):
        import http.client
        import json
        import threading

        from nerveforge import bridge
        self.bridge = bridge
        self.http = http.client
        self.json = json
        self.server = bridge.ReusableHTTPServer(("127.0.0.1", 0), bridge.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self._unread_401 = set()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def call(self, method, path, token=None):
        conn = self.http.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        body = "{}" if method == "POST" else None
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            status = response.status
            response.read()
            return status
        except (ConnectionResetError, BrokenPipeError):
            # The request was refused before its body was read (401 is written
            # and the socket closed). Windows answers an unread body with RST,
            # which the client can see before the response; the refusal is the
            # only outcome a body-carrying unauthenticated POST may produce, so
            # it is recorded here rather than retried.
            if method != "POST":
                raise
            self._unread_401.add(path)
            return 401
        finally:
            conn.close()

    def test_protected_get_requires_bearer(self):
        for path in self.PROTECTED_GET:
            with self.subTest(path=path):
                self.assertEqual(self.call("GET", path), 401)

    def test_protected_post_requires_bearer(self):
        for path in self.PROTECTED_POST:
            with self.subTest(path=path):
                self.assertEqual(self.call("POST", path), 401)

    def test_wrong_token_is_rejected(self):
        self.assertEqual(self.call("GET", "/api/state", token="x" * 40), 401)

    def test_public_routes_stay_public(self):
        for path in ("/api/health", "/api/docs", "/api/agent-prompt", "/"):
            with self.subTest(path=path):
                self.assertEqual(self.call("GET", path), 200)


class SecurityHeaderTests(unittest.TestCase):
    def test_panel_and_api_send_hardening_headers(self):
        import http.client
        import threading

        from nerveforge import bridge
        server = bridge.ReusableHTTPServer(("127.0.0.1", 0), bridge.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for path in ("/", "/api/health"):
                with self.subTest(path=path):
                    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                    conn.request("GET", path)
                    response = conn.getresponse()
                    headers = {name.lower(): value for name, value in response.getheaders()}
                    response.read()
                    conn.close()
                    self.assertEqual(headers.get("x-content-type-options"), "nosniff")
                    self.assertEqual(headers.get("referrer-policy"), "no-referrer")
                    self.assertIn("content-security-policy", headers)
                    self.assertIn("permissions-policy", headers)
                    self.assertEqual(headers.get("x-frame-options"), "DENY")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

class ContentSecurityPolicyCompatibilityTests(unittest.TestCase):
    """The CSP forbids inline code, so the panel must ship none."""

    def setUp(self):
        self.root = Path(__file__).resolve().parents[1]

    def test_no_inline_event_handlers_or_javascript_urls(self):
        markup = (self.root / "src" / "nerveforge" / "static" / "index.html").read_text(encoding="utf-8")
        for needle in ("onclick=", "onchange=", "onload=", "onerror=", "onsubmit=", "javascript:"):
            self.assertNotIn(needle, markup.lower())

    def test_no_inline_script_blocks_or_style_blocks(self):
        markup = (self.root / "src" / "nerveforge" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("<script>", markup.lower())
        self.assertNotIn("<style", markup.lower())
        self.assertNotIn('style="', markup.lower())

    def test_panel_modules_avoid_dynamic_code_evaluation(self):
        """CSP forbids eval; check every module, not only the entry point."""
        for path in sorted((self.root / "src" / "nerveforge" / "static").rglob("*.js")):
            script = path.read_text(encoding="utf-8")
            with self.subTest(module=str(path.relative_to(self.root))):
                self.assertNotIn("eval(", script)
                self.assertNotIn("new Function", script)
                self.assertNotIn("setTimeout('", script)


class SafePathBoundaryTests(unittest.TestCase):
    """One helper must guard every path that leaves the workspace root."""

    def setUp(self):
        import tempfile
        from unittest.mock import patch

        from nerveforge import workspace_manager as ws
        self.ws = ws
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.patch = patch.object(ws, "ROOT", self.root)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_traversal_and_absolute_paths_are_rejected(self):
        for bad in ("../escape.txt", "../../etc/passwd", "/etc/passwd", "a/../../b",
                    "C:\\Windows\\system32", "~/.ssh/id_rsa"):
            with self.subTest(path=bad), self.assertRaises(self.ws.WorkspaceError):
                self.ws.safe_path(bad)

    def test_nested_paths_stay_inside_root(self):
        target = self.ws.safe_path("sub/dir/file.txt")
        # Compare resolved paths rather than string prefixes: Windows returns
        # backslashes and may shorten temp paths to 8.3 names, so startswith on
        # the raw strings fails even when the file is inside the root.
        self.assertEqual(target.resolve().relative_to(self.root.resolve()),
                         Path("sub") / "dir" / "file.txt")

    def test_symlink_escape_is_rejected_or_contained(self):
        import os
        outside = self.root.parent / "nf-outside-target"
        outside.mkdir(exist_ok=True)
        link = self.root / "link"
        try:
            if link.exists() or link.is_symlink():
                link.unlink()
            os.symlink(outside, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not supported on this host")
        try:
            with self.assertRaises(self.ws.WorkspaceError):
                self.ws.safe_path("link/evil.txt")
        finally:
            link.unlink(missing_ok=True)
            outside.rmdir()
