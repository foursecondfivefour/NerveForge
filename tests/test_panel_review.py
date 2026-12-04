"""Web panel review: backend and frontend defects found together.

Backend
* the panel page's own CSP blocked every call to the loopback admin listener;
* a tunnel failure outlived the next attempt and a working tunnel;
* ``--keep-funnel`` dropped a stop request without a word;
* one odd registry entry (stars, repository) broke the catalog or became a
  ``javascript:`` link.

Frontend logic runs in node through ``tests/panel_harness.mjs`` against a fake
transport, so the order of calls is checked, not only the presence of strings.
"""
import http.client
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge import bridge  # noqa: E402
from nerveforge.toolkit import catalog  # noqa: E402
from nerveforge.tunnel import cli  # noqa: E402
from nerveforge.tunnel import commands as tunnel_commands  # noqa: E402

STATIC = ROOT / "src" / "nerveforge" / "static"
NODE = shutil.which("node")


def csp(response) -> str:
    return response.getheader("Content-Security-Policy") or ""


class PanelPolicyTests(unittest.TestCase):
    """connect-src is enforced by the page, so index.html must list :8767."""

    def setUp(self):
        self.server = bridge.ReusableHTTPServer(("127.0.0.1", 0), bridge.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def get(self, path, host):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            conn.request("GET", path, headers={"Host": host})
            response = conn.getresponse()
            response.read()
            return response
        finally:
            conn.close()

    def test_the_panel_opened_on_this_machine_may_call_the_admin_listener(self):
        response = self.get("/", f"127.0.0.1:{self.server.server_port}")
        self.assertEqual(response.status, 200)
        policy = csp(response)
        self.assertIn(f"http://127.0.0.1:{bridge.LOCAL_ADMIN_PORT}", policy)
        self.assertIn(f"http://localhost:{bridge.LOCAL_ADMIN_PORT}", policy)
        # Only connect-src is widened; the rest of the policy is untouched.
        self.assertIn("script-src 'self';", policy)
        self.assertIn("frame-ancestors 'none'", policy)

    def test_a_page_served_through_a_tunnel_gets_the_strict_policy(self):
        response = self.get("/", "box.example.ts.net")
        policy = csp(response)
        self.assertIn("connect-src 'self';", policy)
        self.assertNotIn(str(bridge.LOCAL_ADMIN_PORT), policy)

    def test_a_look_alike_host_is_not_loopback(self):
        policy = csp(self.get("/", "localhost.example.com"))
        self.assertNotIn(str(bridge.LOCAL_ADMIN_PORT), policy)


class TunnelErrorLifetimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data_dir = Path(self.tmp.name)

    def test_a_new_request_forgets_the_previous_failure(self):
        tunnel_commands.record_error_file(self.data_dir, "funnel not enabled")
        self.assertIsNotNone(tunnel_commands.read_error_file(self.data_dir))
        owner = tunnel_commands.TunnelCommands(self.data_dir)
        owner.record_error("old")
        owner.request("tailscale")
        self.assertIsNone(tunnel_commands.read_error_file(self.data_dir))
        self.assertIsNone(owner._last_error)
        self.assertEqual(tunnel_commands.read_request(self.data_dir)["mode"], "tailscale")

    def test_a_successful_switch_clears_the_notice(self):
        tunnel_commands.record_error_file(self.data_dir, "earlier failure")
        manager = MagicMock(data_dir=self.data_dir, keep_funnel=False)
        manager.start.return_value = "https://x.trycloudflare.com"
        with patch.object(cli, "read_request", return_value={"mode": "cloudflared"}), \
             patch("sys.stdout"):
            cli.poll_requests(manager, 8766)
        self.assertIsNone(tunnel_commands.read_error_file(self.data_dir))

    def test_keep_funnel_explains_why_it_did_not_stop(self):
        manager = MagicMock(data_dir=self.data_dir, keep_funnel=True)
        with patch.object(cli, "read_request", return_value={"mode": "none"}):
            cli.poll_requests(manager, 8766)
        manager.start.assert_not_called()
        notice = tunnel_commands.read_error_file(self.data_dir)
        self.assertIsNotNone(notice)
        self.assertIn("--keep-funnel", json.dumps(notice, ensure_ascii=False))

    def test_clearing_a_missing_notice_is_harmless(self):
        tunnel_commands.clear_error_file(self.data_dir)
        tunnel_commands.clear_error_file(self.data_dir / "absent")


def entry(**official):
    official.setdefault("isLatest", True)
    return {"server": {"name": "acme/server", "version": "1.0.0",
                       "remotes": [{"type": "streamable-http", "url": "https://mcp.example.com/mcp"}]},
            "_meta": {"io.modelcontextprotocol.registry/official": official}}


class CatalogEntryTests(unittest.TestCase):
    def test_a_star_count_that_is_not_a_number_is_zero(self):
        for value in ("1.2k", "", None, [], {}, True, -5, float("inf")):
            with self.subTest(value=value):
                parsed = catalog.parse_server(entry(stars=value))
                self.assertIsNotNone(parsed)
                self.assertEqual(parsed.stars, 0)

    def test_a_real_star_count_is_kept(self):
        self.assertEqual(catalog.parse_server(entry(stars=42)).stars, 42)
        self.assertEqual(catalog.parse_server(entry(stars="17")).stars, 17)

    def test_only_a_web_address_is_kept_as_the_repository(self):
        cases = {
            "https://github.com/acme/server": "https://github.com/acme/server",
            "http://git.example.com/x": "http://git.example.com/x",
            "javascript:alert(1)": "",
            "JavaScript:alert(1)": "",
            "data:text/html,<b>x</b>": "",
            "git@github.com:acme/server.git": "",
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                record = entry()
                record["server"]["repository"] = {"url": url, "source": "github"}
                self.assertEqual(catalog.parse_server(record).repository, expected)


@unittest.skipUnless(NODE, "node is needed to run the panel modules")
class PanelLogicTests(unittest.TestCase):
    """Behaviour of controller/store/dom, run by node against a fake API."""

    @classmethod
    def setUpClass(cls):
        done = subprocess.run([NODE, str(ROOT / "tests" / "panel_harness.mjs"), str(ROOT)],
                              capture_output=True, text=True, timeout=60)
        if done.returncode != 0:
            raise AssertionError(done.stderr or done.stdout)
        cls.results = json.loads(done.stdout.strip().splitlines()[-1])

    def test_forget_turns_both_switches_off_while_the_token_still_works(self):
        forget = self.results["forget"]
        # Disarming without the token is a 401 the panel ignored: the machine
        # stayed open after "forget".
        self.assertTrue(forget["stopToken"], "full access was stopped without a token")
        self.assertTrue(forget["yoloToken"], "YOLO was switched off without a token")
        self.assertEqual(forget["tokenAfter"], "")
        self.assertFalse(forget["unlockedAfter"])

    def test_a_save_updates_the_reference_copy(self):
        self.assertEqual(self.results["save"], {"fileContent": "new", "fileDirty": False})

    def test_unlocked_follows_the_server_not_the_last_click(self):
        unlocked = self.results["unlocked"]
        self.assertTrue(unlocked["whileArmed"])
        self.assertFalse(unlocked["afterExpiry"], "an expired window still showed as unlocked")
        self.assertTrue(unlocked["yoloOn"])
        self.assertTrue(unlocked["afterDisarmWithYolo"], "YOLO still applies after a disarm")

    def test_the_phrase_is_compared_like_the_server_does(self):
        self.assertEqual(self.results["phrase"], {"error": "", "sent": True})

    def test_a_rotated_phrase_is_stored_trimmed(self):
        self.assertEqual(self.results["rotate"]["phrase"], "new phrase here")

    def test_every_boot_asks_the_loopback_listener(self):
        session = self.results["session"]
        self.assertEqual(session["rotated"], {"token": "N", "phrase": "the phrase", "saved": "N"})
        # Through a tunnel there is no listener; the saved token stays.
        self.assertEqual(session["awayToken"], "O")

    def test_storage_that_throws_does_not_stop_the_panel(self):
        self.assertEqual(self.results["storage"], {"error": "", "token": "C"})

    def test_a_tunnel_switch_still_completes(self):
        self.assertEqual(self.results["tunnel"]["outcome"], "https://x.ts.net")

    def test_an_equal_answer_does_not_repaint(self):
        self.assertEqual(self.results["store"]["notifications"], 2)

    def test_boolean_properties_take_the_attribute_meaning(self):
        dom = self.results["dom"]
        self.assertTrue(dom["hidden"])
        self.assertFalse(dom["noSpell"], "spellcheck: 'false' turned spellcheck on")
        self.assertTrue(dom["spell"])
        self.assertTrue(dom["disabled"])

    def test_only_web_addresses_become_links(self):
        self.assertEqual(self.results["dom"]["safe"],
                         ["https://github.com/a/b", "", "", "http://example.com/x"])


class PanelSourceTests(unittest.TestCase):
    """Guards that are about where something is used, not how it behaves."""

    def read(self, name):
        return (STATIC / "ui" / name).read_text(encoding="utf-8")

    def test_registry_links_go_through_safe_url(self):
        for view in ("views/mcp.js", "views/skills.js"):
            source = self.read(view)
            with self.subTest(view=view):
                self.assertIn("safeUrl", source)
                for line in source.splitlines():
                    if "href:" in line and "attrs" in line:
                        self.assertIn("safeUrl(", line, line.strip())

    def test_the_console_does_not_grow_without_bound(self):
        source = self.read("views/console.js")
        self.assertIn("MAX_BLOCKS", source)
        self.assertIn("firstElementChild.remove()", source)

    def test_a_downloaded_skill_is_deleted_only_after_a_confirmation(self):
        source = self.read("views/skills.js")
        block = source.split("removeButton.addEventListener", 1)[1][:400]
        self.assertIn("window.confirm", block)
        i18n = self.read("core/i18n.js")
        self.assertEqual(i18n.count("'skills.dlRemoveConfirm'"), 2)

    def test_a_sandbox_run_cannot_be_sent_twice(self):
        source = self.read("views/files.js")
        controls = source.split("function paintControls", 1)[1].split("\n  }\n", 1)[0]
        self.assertIn("if (sandboxBusy) sandboxRun.disabled = true;", controls)
        run = source.split("async function runInSandbox", 1)[1].split("\n    }\n", 1)[0]
        self.assertIn("sandboxBusy = true;", run)
        self.assertIn("sandboxBusy = false;", run)

    def test_the_view_cannot_claim_the_workspace_is_unlocked(self):
        # Only the server's answers (armed, yolo_enabled) set `unlocked`.
        self.assertNotIn("setUnlocked", self.read("core/controller.js"))

    def test_the_store_declares_every_key_the_views_read(self):
        store = self.read("core/store.js")
        for key in ("yoloEnabled", "jobStatus", "skillsBody", "toolsSummary", "fileContent"):
            with self.subTest(key=key):
                self.assertRegex(store, rf"\b{key}\s*:")


if __name__ == "__main__":
    unittest.main()
