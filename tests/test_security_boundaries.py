import http.client
import json
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nerveforge import bridge


class LocalBootstrapBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.server = bridge.ReusableHTTPServer(("127.0.0.1", 0), bridge.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def call(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        payload = None if body is None else json.dumps(body)
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        conn.request(method, path, body=payload, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        return response.status, json.loads(raw) if raw else {}

    def test_env_flag_never_opens_token_bootstrap(self):
        for value in ("1", "true", "yes"):
            with self.subTest(env=value), \
                 patch.dict("os.environ", {"NERVEFORGE_PREVIEW_BOOTSTRAP": value}):
                status, body = self.call("POST", "/api/local-bootstrap", {})
            self.assertEqual(status, 403)
            self.assertNotIn("token", body)


if __name__ == "__main__":
    unittest.main()
