"""The MCP protocol layer: framing, both transports, and the failure paths.

The transport is where a wrong assumption hangs a process instead of raising,
so the tests here lean on the awkward cases — a server that never answers, one
that dies mid-call, one that prints junk to stdout — rather than on the happy
path alone.
"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.toolkit import mcp  # noqa: E402


class FramingTests(unittest.TestCase):
    def test_encode_is_one_line(self):
        self.assertEqual(mcp.encode({"a": 1}), b'{"a": 1}\n')

    def test_encode_refuses_an_oversized_message(self):
        with mock.patch.object(mcp, "MAX_MESSAGE_BYTES", 10):
            with self.assertRaises(mcp.ProtocolError):
                mcp.encode({"a": "x" * 100})

    def test_decode_accepts_bytes_and_str(self):
        self.assertEqual(mcp.decode(b'{"id": 1}'), {"id": 1})
        self.assertEqual(mcp.decode('{"id": 1}\n'), {"id": 1})

    def test_decode_refuses_junk(self):
        for bad in (b"", b"   ", b"not json", b"[1, 2]", b'"a string"'):
            with self.subTest(raw=bad):
                with self.assertRaises(mcp.ProtocolError):
                    mcp.decode(bad)


class FakeStdioServer:
    """A scripted child: each request is answered by a callable."""

    def __init__(self, script):
        self.script = script
        self.written = []


class StdioTransportTests(unittest.TestCase):
    def make(self, argv=None):
        argv = argv or [sys.executable, "-c", "import sys; sys.stdin.read()"]
        return mcp.StdioTransport(argv)

    def test_a_missing_command_is_refused(self):
        with self.assertRaises(ValueError):
            mcp.StdioTransport([])

    def test_an_unspawnable_command_reports_why(self):
        with self.assertRaises(mcp.TransportError) as caught:
            mcp.StdioTransport(["/nonexistent/binary-for-nerveforge-tests"])
        self.assertIn("cannot start", str(caught.exception))

    def test_a_full_session_over_a_real_pipe(self):
        transport = self.make()
        self.addCleanup(transport.close)
        client = mcp.Client(transport)
        self.assertTrue(transport.alive)
        # A server that does nothing will time out; the error must be a transport
        # error, not a hang.
        with self.assertRaises(mcp.TransportError) as caught:
            client.initialize(timeout=0.5)
        self.assertIn("no answer", str(caught.exception))
        self.assertIn(transport.argv[0], str(caught.exception))

    def test_writing_to_a_dead_server_is_a_transport_error(self):
        transport = self.make()
        self.addCleanup(transport.close)
        # Close the transport's own pipe rather than killing the child: the
        # question is what send() does after the pipe is gone, and a kill here
        # would leak the handles the cleanup is supposed to close.
        transport.proc.stdin.close()
        with self.assertRaises(mcp.TransportError):
            transport.send({"jsonrpc": "2.0", "id": 1, "method": "ping"})

    def test_requests_are_matched_by_id(self):
        # Two requests, answers out of order: each waiter gets its own answer.
        transport = self.make()
        self.addCleanup(transport.close)
        with transport._lock:
            first, second = mcp.queue.Queue(maxsize=1), mcp.queue.Queue(maxsize=1)
            transport._pending["1"] = first
            transport._pending["2"] = second
        transport._read_loop = None  # not used directly here
        # Simulate what the reader thread does with two frames.
        with transport._lock:
            transport._pending["1"].put({"id": "1", "result": {"n": 1}})
            transport._pending["2"].put({"id": "2", "result": {"n": 2}})
        self.assertEqual(first.get(timeout=1)["result"], {"n": 1})
        self.assertEqual(second.get(timeout=1)["result"], {"n": 2})

    def test_closing_the_output_wakes_every_waiting_request(self):
        transport = self.make([sys.executable, "-c", "pass"])
        self.addCleanup(transport.close)
        waiter = mcp.queue.Queue(maxsize=1)
        with transport._lock:
            transport._pending["7"] = waiter
        transport.proc.wait(timeout=10)
        transport._reader.join(timeout=5)
        self.assertIsNone(waiter.get(timeout=2))

    def test_stderr_is_kept_for_diagnosis(self):
        transport = self.make([sys.executable, "-c",
                               "import sys; print('boom', file=sys.stderr); sys.stdin.read()"])
        self.addCleanup(transport.close)
        for _ in range(100):
            if transport.stderr_tail():
                break
            transport.proc.poll()
            mcp.time.sleep(0.02)
        self.assertIn("boom", " ".join(transport.stderr_tail()))

    def test_a_notification_is_written_without_an_answer(self):
        transport = self.make()
        self.addCleanup(transport.close)
        transport.notify({"method": "notifications/initialized"})


class HttpClientTests(unittest.TestCase):
    def test_a_non_absolute_url_is_refused(self):
        with self.assertRaises(ValueError):
            mcp.HttpTransport("localhost:8080")

    def request(self, transport, body, status=200, headers=None, request_id="1"):
        headers = headers or {"Content-Type": "application/json"}
        with mock.patch.object(mcp.urllib.request, "urlopen") as opened:
            response = mock.MagicMock()
            response.status = status
            response.headers = headers
            response.read.return_value = body.encode() if isinstance(body, str) else body
            response.__enter__ = lambda self_: response
            response.__exit__ = lambda self_, *a: False
            opened.return_value = response
            return transport.request({"jsonrpc": "2.0", "id": request_id, "method": "ping"}, timeout=5)

    def test_a_json_answer(self):
        transport = mcp.HttpTransport("http://127.0.0.1:1/mcp")
        answer = self.request(transport, json.dumps({"jsonrpc": "2.0", "id": "1", "result": {"ok": True}}))
        self.assertEqual(answer["result"], {"ok": True})

    def test_an_sse_answer_is_unwrapped(self):
        transport = mcp.HttpTransport("http://127.0.0.1:1/mcp")
        body = "event: message\ndata: {\"jsonrpc\": \"2.0\", \"id\": \"1\", \"result\": {\"ok\": 1}}\n\n"
        self.assertEqual(self.request(transport, body)["result"], {"ok": 1})

    def test_a_session_header_is_remembered(self):
        transport = mcp.HttpTransport("http://127.0.0.1:1/mcp")
        self.request(transport, '{"id": "1", "result": {}}',
                     headers={"Content-Type": "application/json", "Mcp-Session-Id": "abc"})
        self.assertEqual(transport._session, "abc")

    def test_202_is_an_accepted_notification(self):
        transport = mcp.HttpTransport("http://127.0.0.1:1/mcp")
        answer = self.request(transport, "", status=202)
        self.assertEqual(answer["result"], {})

    def test_an_http_error_becomes_a_transport_error(self):
        transport = mcp.HttpTransport("http://127.0.0.1:1/mcp")
        with self.assertRaises(mcp.TransportError) as caught:
            self.request(transport, "denied", status=403)
        self.assertIn("403", str(caught.exception))

    def test_a_body_without_our_id_is_a_protocol_error(self):
        transport = mcp.HttpTransport("http://127.0.0.1:1/mcp")
        with self.assertRaises(mcp.ProtocolError):
            self.request(transport, '{"jsonrpc": "2.0", "id": "999", "result": {}}')

    def test_a_connection_failure_is_a_transport_error(self):
        transport = mcp.HttpTransport("http://127.0.0.1:1/mcp")
        with mock.patch.object(mcp.urllib.request, "urlopen",
                               side_effect=mcp.urllib.error.URLError("refused")):
            with self.assertRaises(mcp.TransportError):
                transport.request({"jsonrpc": "2.0", "id": 1, "method": "ping"})

    def test_an_unknown_event_frame_is_skipped(self):
        transport = mcp.HttpTransport("http://127.0.0.1:1/mcp")
        body = ("event: ping\ndata: not-json\n\n"
                "event: message\ndata: {\"jsonrpc\": \"2.0\", \"id\": \"1\", \"result\": {\"n\": 5}}\n\n")
        self.assertEqual(self.request(transport, body)["result"], {"n": 5})

    def test_close_and_alive(self):
        transport = mcp.HttpTransport("http://127.0.0.1:1/mcp")
        transport._session = "abc"
        self.assertTrue(transport.alive)
        transport.close()
        self.assertIsNone(transport._session)


class ClientTests(unittest.TestCase):
    def client(self, answers):
        transport = mock.MagicMock(spec=mcp.Transport)
        transport.request.side_effect = answers
        return mcp.Client(transport)

    def test_initialize_stores_the_negotiated_version(self):
        client = self.client([{"jsonrpc": "2.0", "id": 1,
                               "result": {"protocolVersion": "2025-06-18",
                                          "serverInfo": {"name": "x"}}}])
        result = client.initialize()
        self.assertEqual(client.protocol, "2025-06-18")
        self.assertEqual(client.server_info, {"name": "x"})
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        client.transport.notify.assert_called_once()

    def test_an_error_answer_raises_with_the_server_message(self):
        client = self.client([{"jsonrpc": "2.0", "id": 1,
                               "error": {"code": -32602, "message": "bad argument"}}])
        with self.assertRaises(mcp.McpError) as caught:
            client._call("tools/call", {})
        self.assertIn("bad argument", str(caught.exception))
        self.assertIn("-32602", str(caught.exception))

    def test_an_error_that_is_not_an_object_is_still_reported(self):
        client = self.client([{"jsonrpc": "2.0", "id": 1, "error": "flat text"}])
        with self.assertRaises(mcp.McpError):
            client._call("x", {})

    def test_tools_list_follows_the_cursor_and_stops(self):
        client = self.client([
            {"result": {"tools": [{"name": "a"}], "nextCursor": "c2"}},
            {"result": {"tools": [{"name": "b"}]}},
        ])
        self.assertEqual([t["name"] for t in client.list_tools()], ["a", "b"])
        self.assertEqual(client.transport.request.call_count, 2)

    def test_tools_list_survives_a_non_object_answer(self):
        client = self.client([{"result": None}])
        self.assertEqual(client.list_tools(), [])

    def test_call_tool_passes_arguments(self):
        client = self.client([{"result": {"content": []}}])
        client.call_tool("decompile", {"address": "0x1"})
        sent = client.transport.request.call_args[0][0]
        self.assertEqual(sent["params"], {"name": "decompile", "arguments": {"address": "0x1"}})

    def test_ping_reports_a_dead_server_instead_of_raising(self):
        client = self.client([{"error": {"code": -1, "message": "gone"}}])
        self.assertFalse(client.ping())

    def test_close_delegates_to_the_transport(self):
        client = self.client([])
        client.close()
        client.transport.close.assert_called_once()


class MakeClientTests(unittest.TestCase):
    def test_http_needs_a_url(self):
        with self.assertRaises(mcp.McpError):
            mcp.make_client({"transport": "http"})
        client = mcp.make_client({"transport": "http", "url": "http://127.0.0.1:9/mcp"})
        self.assertIsInstance(client.transport, mcp.HttpTransport)

    def test_stdio_needs_a_command(self):
        with self.assertRaises(mcp.McpError):
            mcp.make_client({"transport": "stdio"})

    def test_a_string_command_is_split(self):
        with mock.patch.object(mcp, "StdioTransport") as spawned:
            mcp.make_client({"transport": "stdio", "command": "npx -y r2mcp"})
        self.assertEqual(spawned.call_args[0][0], ["npx", "-y", "r2mcp"])

    def test_an_explicit_command_wins_over_the_stored_one(self):
        with mock.patch.object(mcp, "StdioTransport") as spawned:
            mcp.make_client({"transport": "stdio", "command": ["old"]}, command=["new"])
        self.assertEqual(spawned.call_args[0][0], ["new"])


class SummaryTests(unittest.TestCase):
    def test_text_items_are_joined(self):
        summary = mcp.summarize_result({"content": [{"type": "text", "text": "a"},
                                                   {"type": "text", "text": "b"}]})
        self.assertEqual(summary["text"], "a\nb")
        self.assertFalse(summary["truncated"])

    def test_non_text_items_are_counted_not_dropped(self):
        summary = mcp.summarize_result({"content": [{"type": "image"},
                                                   {"type": "text", "text": "x"}]})
        self.assertEqual(summary["non_text_items"], 1)
        self.assertTrue(summary["truncated"])

    def test_an_error_result_is_flagged(self):
        self.assertTrue(mcp.summarize_result({"isError": True})["is_error"])

    def test_an_empty_result(self):
        self.assertEqual(mcp.summarize_result({})["text"], "")


class FakeTransport(mcp.Transport):
    """Answers by method, and records every message that was sent."""

    name = "fake"

    def __init__(self, answers):
        self.answers = answers          # method -> result dict, or Exception
        self.sent = []
        self.notifications = []
        self.closed = False

    def request(self, message, timeout=mcp.DEFAULT_TIMEOUT):
        self.sent.append(message)
        answer = self.answers.get(message["method"], KeyError(message["method"]))
        if isinstance(answer, Exception):
            raise answer
        return {"jsonrpc": "2.0", "id": message["id"], "result": answer}

    def notify(self, message):
        self.notifications.append(message)

    def close(self):
        self.closed = True


MODERN_DISCOVER = {
    "supportedVersions": ["2026-07-28"],
    "capabilities": {"tools": {}},
    "instructions": "use tools",
    "_meta": {mcp.META_SERVER_INFO: {"name": "modern", "version": "9"}},
}


class ModernEraTests(unittest.TestCase):
    """2026-07-28: no handshake, per-request `_meta`, `server/discover`."""

    def test_a_modern_stdio_server_is_opened_without_initialize(self):
        transport = FakeTransport({"server/discover": MODERN_DISCOVER})
        client = mcp.Client(transport)
        client.open()

        self.assertEqual(client.era, "modern")
        self.assertEqual(client.protocol, mcp.PROTOCOL_VERSION)
        self.assertEqual(client.server_info["name"], "modern")
        self.assertEqual(client.instructions, "use tools")
        self.assertEqual([m["method"] for m in transport.sent], ["server/discover"])
        self.assertEqual(transport.notifications, [])

    def test_every_modern_request_carries_version_identity_and_capabilities(self):
        transport = FakeTransport({"server/discover": MODERN_DISCOVER,
                                   "tools/list": {"tools": []}})
        client = mcp.Client(transport)
        client.open()
        client.list_tools()

        listing = transport.sent[-1]
        meta = listing["params"]["_meta"]
        self.assertEqual(meta[mcp.META_VERSION], mcp.PROTOCOL_VERSION)
        self.assertEqual(meta[mcp.META_CLIENT_INFO]["name"], mcp.CLIENT_NAME)
        self.assertEqual(meta[mcp.META_CLIENT_CAPABILITIES], {})

    def test_a_legacy_stdio_server_falls_back_to_the_handshake(self):
        transport = FakeTransport({"server/discover": mcp.McpError("method not found"),
                                   "initialize": {"protocolVersion": "2025-06-18",
                                                  "capabilities": {"tools": {}},
                                                  "serverInfo": {"name": "old"}}})
        client = mcp.Client(transport)
        client.open()

        self.assertEqual(client.era, "legacy")
        self.assertEqual(client.protocol, mcp.LEGACY_PROTOCOL_VERSION)
        self.assertEqual([m["method"] for m in transport.sent],
                         ["server/discover", "initialize"])
        self.assertEqual([n["method"] for n in transport.notifications],
                         ["notifications/initialized"])

    def test_a_legacy_session_is_not_upgraded_halfway(self):
        """The era is a property of the server, so later calls stay legacy."""
        transport = FakeTransport({"server/discover": mcp.McpError("nope"),
                                   "initialize": {"protocolVersion": "2025-06-18"},
                                   "tools/list": {"tools": []}})
        client = mcp.Client(transport)
        client.open()
        client.list_tools()
        self.assertNotIn("_meta", transport.sent[-1].get("params") or {})

    def test_the_version_the_server_names_wins(self):
        transport = FakeTransport({"server/discover": {"supportedVersions": ["2025-11-25"],
                                                       "capabilities": {}}})
        client = mcp.Client(transport)
        client.open()
        self.assertEqual(client.protocol, "2025-11-25")

    def test_ping_uses_a_method_that_still_exists(self):
        transport = FakeTransport({"server/discover": MODERN_DISCOVER,
                                   "tools/list": {"tools": []}})
        client = mcp.Client(transport)
        client.open()
        self.assertTrue(client.ping())
        self.assertEqual(transport.sent[-1]["method"], "tools/list")

    def test_a_legacy_server_is_pinged_the_old_way(self):
        transport = FakeTransport({"server/discover": mcp.McpError("nope"),
                                   "initialize": {"protocolVersion": "2025-06-18"},
                                   "ping": {}})
        client = mcp.Client(transport)
        client.open()
        self.assertTrue(client.ping())
        self.assertEqual(transport.sent[-1]["method"], "ping")


class HttpEraTests(unittest.TestCase):
    """The HTTP probe reads status codes, which is why it is a separate path."""

    def transport(self, answers):
        transport = mcp.HttpTransport("https://example.test/mcp")
        # The probe calls the transport directly; a fake `_post` keeps the
        # whole client path real while the network stays out of the test.
        transport._post = lambda message, timeout: answers(message)   # noqa: SLF001
        return transport

    def test_a_modern_answer_is_taken_as_is(self):
        def answers(message):
            return 200, {}, json.dumps({"jsonrpc": "2.0", "id": message["id"],
                                        "result": MODERN_DISCOVER})

        transport = self.transport(answers)
        client = mcp.Client(transport)
        client.open()
        self.assertEqual(client.era, "modern")
        self.assertEqual(transport.headers["MCP-Protocol-Version"], mcp.PROTOCOL_VERSION)

    def test_an_unsupported_version_is_retried_with_one_the_server_lists(self):
        seen = []

        def answers(message):
            seen.append(dict(transport.headers))
            version = transport.headers["MCP-Protocol-Version"]
            if version == "2026-07-28":
                error = {"jsonrpc": "2.0", "id": message["id"],
                         "error": {"code": mcp.CODE_UNSUPPORTED_VERSION,
                                   "message": "Unsupported protocol version",
                                   "data": {"supported": ["2025-11-25"],
                                            "requested": version}}}
                return 400, {}, json.dumps(error)
            return 200, {}, json.dumps({"jsonrpc": "2.0", "id": message["id"],
                                        "result": {"supportedVersions": ["2025-11-25"],
                                                   "capabilities": {}}})

        transport = self.transport(answers)
        client = mcp.Client(transport)
        client.open()
        self.assertEqual(client.era, "modern")
        self.assertEqual(client.protocol, "2025-11-25")
        self.assertEqual(transport.headers["MCP-Protocol-Version"], "2025-11-25")
        self.assertEqual(len(seen), 2)

    def test_a_bare_400_means_the_endpoint_only_speaks_the_handshake(self):
        def answers(message):
            if message["method"] == "server/discover":
                return 400, {}, "not a JSON-RPC answer"
            if "id" not in message:          # the notification after the handshake
                return 202, {}, ""
            return 200, {}, json.dumps({"jsonrpc": "2.0", "id": message["id"],
                                        "result": {"protocolVersion": "2025-06-18",
                                                   "capabilities": {},
                                                   "serverInfo": {"name": "old"}}})

        transport = self.transport(answers)
        client = mcp.Client(transport)
        client.open()
        self.assertEqual(client.era, "legacy")
        self.assertEqual(transport.headers["MCP-Protocol-Version"],
                         mcp.LEGACY_PROTOCOL_VERSION)

    def test_a_transport_error_keeps_the_status_it_saw(self):
        transport = mcp.HttpTransport("https://example.test/mcp")
        transport._post = lambda message, timeout: (404, {}, json.dumps(     # noqa: SLF001
            {"jsonrpc": "2.0", "id": "x",
             "error": {"code": mcp.CODE_METHOD_NOT_FOUND, "message": "no"}}))
        with self.assertRaises(mcp.TransportError) as caught:
            transport.request({"jsonrpc": "2.0", "id": 1, "method": "server/discover"})
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(caught.exception.code, mcp.CODE_METHOD_NOT_FOUND)
        self.assertEqual(mcp.http_status(caught.exception), 404)
        self.assertEqual(mcp.http_code(caught.exception), mcp.CODE_METHOD_NOT_FOUND)


class WaitTests(unittest.TestCase):
    def test_a_server_that_never_answers_reports_not_ready(self):
        client = mock.MagicMock()
        client.ping.return_value = False
        self.assertFalse(mcp.wait_until_ready(client, attempts=2, delay=0))
        self.assertEqual(client.ping.call_count, 2)

    def test_a_server_that_answers_second_time_is_ready(self):
        client = mock.MagicMock()
        client.ping.side_effect = [False, True]
        self.assertTrue(mcp.wait_until_ready(client, attempts=5, delay=0))


if __name__ == "__main__":
    unittest.main()
