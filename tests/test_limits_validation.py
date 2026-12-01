import http.client
import json
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nerveforge import bridge
from nerveforge.core.limits import MAX_LIMIT_BYTES


class LimitsUnitTests(unittest.TestCase):
    def setUp(self):
        self.saved = (bridge.MAX_COMMAND, bridge.MAX_OUTPUT, bridge.MAX_BODY)

    def tearDown(self):
        bridge.set_limits(*self.saved)

    def test_rejects_non_integer_and_out_of_bounds(self):
        cases = (
            {"max_command": True},
            {"max_command": "10"},
            {"max_command": 0},
            {"max_command": -1},
            {"max_command": MAX_LIMIT_BYTES + 1},
            {"max_output": 65 * 1024 * 1024},
            {"max_body": False},
        )
        for kwargs in cases:
            with self.subTest(**kwargs), self.assertRaises(ValueError):
                bridge.set_limits(**kwargs)

    def test_accepts_upper_bound(self):
        result = bridge.set_limits(max_command=MAX_LIMIT_BYTES)
        self.assertEqual(result["max_command_mb"], 64.0)


class LimitsZeroValueTests(unittest.TestCase):
    """Explicit zero must be rejected (regression: falsy fallback returned 200)."""

    def setUp(self):
        import http.client
        import json
        import threading
        self.http = http.client
        self.json = json
        from nerveforge import bridge
        self.bridge = bridge
        self.server = bridge.ReusableHTTPServer(("127.0.0.1", 0), bridge.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def post(self, payload):
        conn = self.http.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        conn.request("POST", "/api/limits", body=self.json.dumps(payload),
                     headers={"Authorization": "Bearer " + self.bridge.TOKEN,
                              "Content-Type": "application/json"})
        response = conn.getresponse()
        body = self.json.loads(response.read() or b"{}")
        conn.close()
        return response.status, body

    def test_explicit_zero_is_rejected_for_every_limit(self):
        for key in ("max_command", "max_output", "max_body"):
            with self.subTest(key=key):
                status, body = self.post({key: 0})
                self.assertEqual(status, 400, body)

    def test_false_is_rejected(self):
        status, body = self.post({"max_body": False})
        self.assertEqual(status, 400, body)


class LimitsEndpointTests(unittest.TestCase):
    def setUp(self):
        self.server = bridge.ReusableHTTPServer(("127.0.0.1", 0), bridge.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.saved = (bridge.MAX_COMMAND, bridge.MAX_OUTPUT, bridge.MAX_BODY)

    def tearDown(self):
        bridge.set_limits(*self.saved)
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

    def test_invalid_mb_value_returns_400(self):
        status, body = self.call("POST", "/api/limits", {"max_command_mb": "big"})
        self.assertEqual(status, 400)
        self.assertIn("mebibytes", body["error"])

    def test_out_of_bounds_mb_returns_400(self):
        status, body = self.call("POST", "/api/limits", {"max_command_mb": 65})
        self.assertEqual(status, 400)
        self.assertIn("between", body["error"])

    def test_valid_mb_still_works(self):
        status, body = self.call("POST", "/api/limits", {"max_command_mb": 41})
        self.assertEqual(status, 200)
        self.assertEqual(body["max_command_mb"], 41.0)


if __name__ == "__main__":
    unittest.main()
