"""The streaming routes as an HTTP client sees them.

``test_streaming_upload`` covers the receiver in isolation; this file covers the
wiring: that the routes are public, that the class decides the directory, that a
JSON body on ``/api/public/scripts`` still means the legacy document, and that an
oversized declaration is refused without a body being read.
"""
import hashlib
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
from nerveforge.http.routes import public_upload  # noqa: E402


class StreamingEndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "Assets"
        self.root.mkdir()
        self.p_root = patch.object(bridge.ws, "ROOT", self.root)
        self.p_root.start()
        self.p_audit = patch.object(bridge.state, "log_workspace")
        self.p_audit.start()
        self.previous_yolo = bridge.yolo_enabled
        bridge.yolo_enabled = False
        bridge.state.limiter_upload_minute.reset()
        bridge.state.limiter_upload_hour.reset()
        bridge.state.limiter_public_minute.reset()
        bridge.state.limiter_public_hour.reset()
        self.server = bridge.ReusableHTTPServer(("127.0.0.1", 0), bridge.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        bridge.yolo_enabled = self.previous_yolo
        for limiter in ("limiter_upload_minute", "limiter_upload_hour",
                        "limiter_public_minute", "limiter_public_hour"):
            getattr(bridge.state, limiter).reset()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.p_audit.stop()
        self.p_root.stop()
        self.tmp.cleanup()

    def post(self, path, payload=b"", headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        hdrs = {"Content-Type": "application/octet-stream"}
        hdrs.update(headers or {})
        conn.request("POST", path, body=payload, headers=hdrs)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        try:
            data = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            data = {"raw": raw.decode("utf-8", "replace")}
        return response.status, dict(response.getheaders()), data

    def test_each_class_lands_in_its_own_directory(self):
        cases = (("/api/public/media", "clip.mp4", "inbox/media"),
                 ("/api/public/docs", "deck.pptx", "inbox/docs"),
                 ("/api/public/archive", "bundle.zip", "inbox/archive"))
        for path, name, store in cases:
            with self.subTest(path=path):
                status, headers, body = self.post(f"{path}?filename={name}", b"payload")
                self.assertEqual(status, 201, body)
                self.assertEqual(body["store"], store)
                self.assertEqual(body["kind"], public_upload.STREAM_PATHS[path])
                self.assertEqual((self.root / store / name).read_bytes(), b"payload")
                # Public routes must stay usable cross-origin for a browser client.
                self.assertEqual(headers.get("Access-Control-Allow-Origin"), "*")

    def test_the_response_hash_matches_the_bytes_written(self):
        data = bytes(range(256)) * 400
        status, _, body = self.post("/api/public/archive?filename=h.zip", data)
        self.assertEqual(status, 201)
        self.assertEqual(body["bytes"], len(data))
        self.assertEqual(body["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual((self.root / "inbox/archive/h.zip").read_bytes(), data)

    def test_the_name_may_arrive_as_a_header(self):
        status, _, body = self.post("/api/public/media", b"abc",
                                    {"X-Filename": "song.mp3"})
        self.assertEqual(status, 201)
        self.assertEqual(body["path"], "song.mp3")
        self.assertTrue((self.root / "inbox/media/song.mp3").exists())

    def test_a_cyrillic_header_name_survives_the_round_trip(self):
        """http.server decodes headers as latin-1; UTF-8 bytes must be recovered.

        Without the re-decode the file lands as mojibake and the caller cannot
        tell which upload succeeded.
        """
        # http.client encodes header values as latin-1, so this string sends the
        # raw UTF-8 bytes that `curl -H 'X-Filename: отчёт.pdf'` puts on the wire.
        wire = "отчёт.pdf".encode().decode("latin-1")
        status, _, body = self.post("/api/public/docs", b"pdf", {"X-Filename": wire})
        self.assertEqual(status, 201, body)
        self.assertEqual(body["path"], "отчёт.pdf")
        self.assertTrue((self.root / "inbox/docs/отчёт.pdf").exists())

    def test_a_percent_encoded_query_name_is_decoded(self):
        status, _, body = self.post("/api/public/docs?filename=%D0%BE%D1%821.pdf", b"x")
        self.assertEqual(status, 201, body)
        self.assertEqual(body["path"], "от1.pdf")

    def test_an_unsupported_extension_is_refused(self):
        status, _, body = self.post("/api/public/archive?filename=run.exe", b"x")
        self.assertEqual(status, 400)
        self.assertIn("extension", body["error"])
        self.assertFalse((self.root / "inbox/archive/run.exe").exists())

    def test_a_traversing_name_never_escapes(self):
        for name in ("../escape.zip", "a/b.zip", "..%2Fescape.zip"):
            with self.subTest(name=name):
                status, _, _ = self.post(f"/api/public/archive?filename={name}", b"x")
                self.assertEqual(status, 400)
        self.assertFalse((Path(self.tmp.name) / "escape.zip").exists())

    def test_a_declared_oversize_is_refused_without_reading_the_body(self):
        """Send only the header: if the server read the body it would block."""
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        conn.putrequest("POST", "/api/public/media?filename=huge.mp4")
        conn.putheader("Content-Type", "application/octet-stream")
        conn.putheader("Content-Length", str(6 * 1024 ** 3))
        conn.endheaders()
        response = conn.getresponse()
        body = json.loads(response.read())
        conn.close()
        self.assertEqual(response.status, 413)
        self.assertIn("5 GiB", body["error"])
        self.assertFalse((self.root / "inbox/media/huge.mp4").exists())

    def test_uploading_the_same_name_twice_conflicts(self):
        first, _, _ = self.post("/api/public/archive?filename=same.zip", b"one")
        second, _, _ = self.post("/api/public/archive?filename=same.zip", b"two")
        self.assertEqual(first, 201)
        self.assertEqual(second, 409)
        self.assertEqual((self.root / "inbox/archive/same.zip").read_bytes(), b"one")

    def test_json_on_the_scripts_route_is_still_the_legacy_document(self):
        payload = json.dumps({"filename": "legacy.cs",
                              "content": "class Legacy {}\n"}).encode("utf-8")
        status, _, body = self.post("/api/public/scripts", payload,
                                    {"Content-Type": "application/json"})
        self.assertEqual(status, 201, body)
        self.assertEqual(body["result"]["path"], "legacy.cs")
        self.assertEqual((self.root / "legacy.cs").read_text(encoding="utf-8"),
                         "class Legacy {}\n")

    def test_both_shapes_can_share_the_scripts_route(self):
        raw_status, _, raw_body = self.post("/api/public/scripts?filename=raw.log", b"line\n")
        self.assertEqual(raw_status, 201)
        self.assertEqual(raw_body["kind"], "text")
        self.assertEqual((self.root / "raw.log").read_bytes(), b"line\n")

    def test_preflight_allows_the_filename_header(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        conn.request("OPTIONS", "/api/public/media")
        response = conn.getresponse()
        headers = dict(response.getheaders())
        response.read()
        conn.close()
        self.assertEqual(response.status, 204)
        self.assertIn("X-Filename", headers.get("Access-Control-Allow-Headers", ""))

    def test_the_large_upload_budget_is_separate_and_enforced(self):
        for index in range(3):
            status, _, _ = self.post(f"/api/public/archive?filename=b{index}.zip", b"x")
            self.assertEqual(status, 201)
        status, _, body = self.post("/api/public/archive?filename=b9.zip", b"x")
        self.assertEqual(status, 429)
        self.assertIn("limit", body["error"])

    def test_a_rejected_upload_does_not_consume_the_budget(self):
        """A 413 must leave the minute window untouched, or a typo costs a slot."""
        for _ in range(2):
            self.post("/api/public/media?filename=bad.exe", b"x")
        for index in range(3):
            status, _, _ = self.post(f"/api/public/media?filename=ok{index}.mp3", b"x")
            self.assertEqual(status, 201, f"slot {index} was consumed by a rejection")


if __name__ == "__main__":
    unittest.main()
