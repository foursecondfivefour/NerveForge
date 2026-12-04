import http.client
import json
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nerveforge import bridge
from nerveforge import uzhas_manager as uzhas
from nerveforge.tunnel import manager, providers


class V7BridgeTests(unittest.TestCase):
    def setUp(self):
        self.server = bridge.ReusableHTTPServer(("127.0.0.1", 0), bridge.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.saved = (bridge.uzhas_enabled, bridge.uzhas_last_activity,
                      bridge.uzhas_duration_seconds, bridge.uzhas_armed_until,
                      bridge.yolo_enabled, dict(bridge.uzhas_jobs))
        bridge.uzhas_enabled = False
        bridge.uzhas_last_activity = 0.0
        bridge.uzhas_armed_until = 0.0
        bridge.yolo_enabled = False
        bridge.uzhas_jobs.clear()

    def tearDown(self):
        (bridge.uzhas_enabled, bridge.uzhas_last_activity,
         bridge.uzhas_duration_seconds, bridge.uzhas_armed_until,
         bridge.yolo_enabled, jobs) = self.saved
        bridge.uzhas_jobs.clear()
        bridge.uzhas_jobs.update(jobs)
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def call(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        payload = None if body is None else json.dumps(body)
        headers = {"Authorization": "Bearer " + bridge.TOKEN}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        return response.status, json.loads(raw) if raw else {}

    def arm(self, confirmation=None, duration=3600):
        if confirmation is None:
            # Read from the running service: the value is per installation now.
            confirmation = bridge.app.full_access.phrase
        return self.call("POST", "/api/full-access/config",
                         {"armed": True, "duration_seconds": duration, "confirmation": confirmation})

    def test_full_access_requires_exact_phrase(self):
        status, body = self.arm("yes i know")
        self.assertEqual(status, 400)
        self.assertFalse(bridge.uzhas_enabled)
        # Refused without republishing the value in the error.
        self.assertNotIn("yesiknow", body["error"].lower())
        status, body = self.arm()
        self.assertEqual(status, 200)
        self.assertTrue(body["armed"])
        status, body = self.call("POST", "/api/full-access/stop", {})
        self.assertEqual(status, 200)
        self.assertFalse(body["armed"])

    def test_full_access_run_accepts_arbitrary_command_and_cwd(self):
        self.assertEqual(self.arm()[0], 200)
        with patch.object(uzhas, "run", return_value={
            "status": "done", "return_code": 0, "output": "ALLOWED"
        }) as runner:
            status, body = self.call("POST", "/api/full-access/run", {
                "command": "anything --goes", "timeout_seconds": 5,
                "shell": uzhas.default_shell(), "cwd": "."
            })
            self.assertEqual(status, 202)
            job_id = body["id"]
            deadline = time.monotonic() + 3
            job = {}
            while time.monotonic() < deadline:
                status, job = self.call("GET", "/api/full-access/jobs/" + job_id)
                if job.get("status") not in ("queued", "running"):
                    break
                time.sleep(0.05)
            self.assertEqual(job.get("status"), "done")
            self.assertEqual(job.get("output"), "ALLOWED")
            self.assertEqual(runner.call_args.kwargs.get("cwd"), ".")

    def test_workspace_file_ops_unlock_by_full_access(self):
        with patch.object(bridge.ws, "list_files", return_value={"entries": []}):
            status, _ = self.call("POST", "/api/workspace/list", {"path": "."})
            self.assertEqual(status, 403)
            self.assertEqual(self.arm()[0], 200)
            status, body = self.call("POST", "/api/workspace/list", {"path": "."})
            self.assertEqual(status, 200)
            self.assertEqual(body["result"], {"entries": []})

    def test_quick_and_tunnel_endpoints(self):
        status, body = self.call("GET", "/api/quick")
        self.assertEqual(status, 200)
        # The passphrase is loopback-only now: the panel reads it from
        # 127.0.0.1:8767/bootstrap together with the token.
        self.assertNotIn("phrase", body)
        self.assertIn("capabilities", body)
        status, body = self.call("GET", "/api/tunnel")
        self.assertEqual(status, 200)
        self.assertIn("mode", body)
        self.assertIn("url", body)

    def test_limits_endpoints_require_token_and_apply(self):
        # Regression: POST /api/limits used to crash (data read before
        # assignment) and sat before the Bearer check.
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        conn.request("POST", "/api/limits", body=json.dumps({"max_command_mb": 41}),
                     headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        response.read()
        conn.close()
        self.assertEqual(response.status, 401)

        saved = (bridge.MAX_COMMAND, bridge.MAX_OUTPUT, bridge.MAX_BODY)
        try:
            status, body = self.call("POST", "/api/limits", {"max_command_mb": 41})
            self.assertEqual(status, 200)
            self.assertEqual(body["max_command_mb"], 41.0)
            status, body = self.call("GET", "/api/limits")
            self.assertEqual(status, 200)
            self.assertEqual(body["max_command_mb"], 41.0)
        finally:
            bridge.set_limits(*saved)


class TunnelConfigRouteTests(unittest.TestCase):
    """POST /api/tunnel/config used to be documented but never routed."""

    def setUp(self):
        import tempfile
        self.dir = Path(tempfile.mkdtemp())

    def call(self, server_port, token, body):
        conn = http.client.HTTPConnection("127.0.0.1", server_port, timeout=3)
        headers = {"Content-Type": "application/json", "Authorization": "Bearer " + token}
        conn.request("POST", "/api/tunnel/config", body=json.dumps(body), headers=headers)
        response = conn.getresponse()
        payload = json.loads(response.read() or b"{}")
        conn.close()
        return response.status, payload

    def test_switch_is_queued_for_the_tunnel_process(self):
        from unittest.mock import patch

        from nerveforge.tunnel import commands
        server = bridge.ReusableHTTPServer(("127.0.0.1", 0), bridge.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            original = bridge.app.system.tunnel_commands
            # The provider check is separate behaviour (and is asserted below);
            # this test is about the queue, so it must not depend on whether the
            # runner happens to have a tunnel binary installed.
            with patch.object(type(original), "_dir", return_value=self.dir), \
                    patch.object(type(bridge.app.system), "provider_problem", return_value=None):
                status, body = self.call(server.server_port, bridge.TOKEN, {"mode": "tailscale"})
            self.assertEqual(status, 202)
            self.assertEqual(body["requested"], "tailscale")
            self.assertFalse(body["applied"])
            self.assertTrue((self.dir / commands.REQUEST_NAME).exists())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_missing_provider_is_refused_before_queueing(self):
        """A switch to an absent binary must fail now, not after a timeout.

        The panel used to queue the request, wait, and report nothing, which
        read as "the button does nothing". The reason travels in ``error``.
        """
        from unittest.mock import patch

        from nerveforge.tunnel import commands
        server = bridge.ReusableHTTPServer(("127.0.0.1", 0), bridge.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            original = bridge.app.system.tunnel_commands
            with patch.object(type(original), "_dir", return_value=self.dir), \
                    patch.object(type(bridge.app.system), "provider_problem",
                                 return_value="cloudflared не найден в PATH"):
                status, body = self.call(server.server_port, bridge.TOKEN, {"mode": "cloudflared"})
            self.assertEqual(status, 409)
            self.assertEqual(body["error"], "cloudflared не найден в PATH")
            self.assertFalse((self.dir / commands.REQUEST_NAME).exists(),
                             "a refused switch must not leave a request behind")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_provider_problem_names_the_missing_binary(self):
        """The check itself, with PATH controlled rather than inherited."""
        from unittest.mock import patch

        system = bridge.app.system
        with patch("nerveforge.services.system.shutil.which", return_value=None):
            self.assertIn("cloudflared", system.provider_problem("cloudflared"))
            self.assertIn("tailscale", system.provider_problem("tailscale"))
        with patch("nerveforge.services.system.shutil.which", return_value="/usr/bin/x"):
            self.assertIsNone(system.provider_problem("cloudflared"))
            self.assertIsNone(system.provider_problem("tailscale"))
            self.assertIsNone(system.provider_problem("none"))

    def test_invalid_mode_is_rejected(self):
        server = bridge.ReusableHTTPServer(("127.0.0.1", 0), bridge.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            status, body = self.call(server.server_port, bridge.TOKEN, {"mode": "wireguard"})
            self.assertEqual(status, 400)
            self.assertIn("cloudflared", body["error"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


class TunnelModeTests(unittest.TestCase):
    def test_ts_urls_are_extracted_from_funnel_status(self):
        payload = {"Web": [{"HTTPS": "https://work-PC.tailnet.ts.net/"}],
                   "Services": [{"URL": "https://other.ts.net"}]}
        urls = list(providers._iter_urls(payload))
        self.assertEqual(urls[0], "https://work-PC.tailnet.ts.net")
        self.assertIn("https://other.ts.net", urls)

    def test_mode_constants(self):
        self.assertEqual(manager.MODES, ("auto", "tailscale", "cloudflared", "none"))


class LogAndBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.public = bridge.ReusableHTTPServer(("127.0.0.1", 0), bridge.Handler)
        self.public_thread = threading.Thread(target=self.public.serve_forever, daemon=True)
        self.public_thread.start()
        self.admin = bridge.ReusableHTTPServer(("127.0.0.1", 0), bridge.LocalAdminHandler)
        self.admin_thread = threading.Thread(target=self.admin.serve_forever, daemon=True)
        self.admin_thread.start()
        self.origin = f"http://127.0.0.1:{self.admin.server_port}"
        self.patch_origin = patch.object(bridge, "LOCAL_ADMIN_ORIGINS",
                                         bridge.LOCAL_ADMIN_ORIGINS | {self.origin})
        self.patch_origin.start()

    def tearDown(self):
        self.patch_origin.stop()
        for server, thread in ((self.public, self.public_thread), (self.admin, self.admin_thread)):
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def _call(self, server, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        hdrs = dict(headers or {})
        payload = None if body is None else json.dumps(body)
        if payload is not None:
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=hdrs)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        return response.status, json.loads(raw) if raw else {}

    def test_public_bootstrap_is_closed_but_loopback_bootstrap_works(self):
        spoofed = {"Host": f"127.0.0.1:{bridge.PORT}", "Origin": f"http://127.0.0.1:{bridge.PORT}"}
        with patch.dict("os.environ", {"NERVEFORGE_PREVIEW_BOOTSTRAP": "0"}):
            status, body = self._call(self.public, "POST", "/api/local-bootstrap", {}, spoofed)
        self.assertEqual(status, 403)
        self.assertIn("8767", body["error"])
        status, body = self._call(self.admin, "GET", "/bootstrap",
                                  headers={"Origin": self.origin})
        self.assertEqual(status, 200)
        self.assertEqual(body["token"], bridge.TOKEN)
        status, _ = self._call(self.admin, "GET", "/bootstrap",
                               headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 403)

    def test_http_requests_are_exposed_in_panel(self):
        self._call(self.public, "GET", "/api/quick", headers={
            "Authorization": "Bearer " + bridge.TOKEN})
        status, body = self._call(self.public, "GET", "/api/requests?limit=5", headers={
            "Authorization": "Bearer " + bridge.TOKEN})
        self.assertEqual(status, 200)
        self.assertTrue(any(item["path"] == "/api/quick" for item in body["requests"]))


if __name__ == "__main__":
    unittest.main()
