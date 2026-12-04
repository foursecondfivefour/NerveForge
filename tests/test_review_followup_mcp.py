"""Review follow-up 2: MCP — standard legacy clients, stderr tail, summaries, stdio."""
import io
import json
import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.toolkit import mcp, mcpserver  # noqa: E402


def call(method, header=None, meta=None, ident=1):
    params = {"_meta": meta} if meta else {}
    headers = {"MCP-Protocol-Version": header} if header else {}
    return mcpserver.handle_http(mcpserver.Toolbox(),
                                 {"jsonrpc": "2.0", "id": ident, "method": method,
                                  "params": params}, headers=headers)


class LegacyHeaderTests(unittest.TestCase):
    def test_a_2025_client_sends_the_header_and_no_meta(self):
        for version in ("2025-06-18", "2025-11-25"):
            with self.subTest(version=version):
                status, answer = call("ping", header=version)
                self.assertEqual(status, 200, answer)
                self.assertEqual(answer["result"], {})

    def test_the_modern_header_still_needs_its_meta(self):
        status, answer = call("tools/list", header=mcp.PROTOCOL_VERSION)
        self.assertEqual(status, 400)
        self.assertEqual(answer["error"]["message"], "HeaderMismatch")
        status, _ = call("tools/list", header=mcp.PROTOCOL_VERSION,
                         meta={mcp.META_VERSION: mcp.PROTOCOL_VERSION})
        self.assertEqual(status, 200)

    def test_this_projects_legacy_client_talks_to_this_projects_server(self):
        ready = threading.Event()
        bound = {}

        def announce(host, port):
            bound["url"] = f"http://127.0.0.1:{port}/mcp"
            ready.set()

        threading.Thread(target=mcpserver.serve_http,
                         args=(mcpserver.Toolbox(), "127.0.0.1", 0),
                         kwargs={"ready": announce}, daemon=True).start()
        self.assertTrue(ready.wait(5))
        transport = mcp.HttpTransport(bound["url"], protocol=mcp.LEGACY_PROTOCOL_VERSION)
        client = mcp.Client(transport)
        client.initialize(timeout=5)
        self.assertEqual(client.era, "legacy")
        self.assertTrue(client.list_tools(timeout=5))


class StderrTailTests(unittest.TestCase):
    def test_the_tail_is_the_newest_lines(self):
        script = ("import sys, time\n"
                  "for i in range(300): print('line', i, file=sys.stderr)\n"
                  "sys.stderr.flush(); time.sleep(5)\n")
        transport = mcp.StdioTransport([sys.executable, "-c", script])
        self.addCleanup(transport.close)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and "line 299" not in transport.stderr_tail(1):
            time.sleep(0.05)
        tail = transport.stderr_tail(3)
        self.assertEqual(tail, ["line 297", "line 298", "line 299"])
        self.assertEqual(transport.stderr_tail(0), [])


class SummaryTests(unittest.TestCase):
    def test_an_error_with_an_image_says_something_was_dropped(self):
        summary = mcp.summarize_result({"isError": True,
                                        "content": [{"type": "text", "text": "bad"},
                                                    {"type": "image", "data": "..."}]})
        self.assertTrue(summary["is_error"])
        self.assertTrue(summary["truncated"])
        self.assertEqual(summary["non_text_items"], 1)


class StdioServerTests(unittest.TestCase):
    def test_a_line_that_is_not_utf8_does_not_end_the_server(self):
        stdin = io.BytesIO(b"\xff\xfe not utf-8\n"
                           + json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}).encode()
                           + b"\n")
        out = io.StringIO()
        self.assertEqual(mcpserver.serve_stdio(mcpserver.Toolbox(), stdin=stdin, stdout=out), 0)
        answers = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(answers[0]["error"]["code"], -32700)
        self.assertEqual(answers[1], {"jsonrpc": "2.0", "id": 7, "result": {}})


if __name__ == "__main__":
    unittest.main()
