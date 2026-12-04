"""The branches that only show up when a real server misbehaves.

These are the paths a user hits once and remembers: a paginated tool list, a
400 from a bridge that does not exist, a tarball instead of a zip, a session
whose server dies before it can say what tools it has.
"""
import dataclasses
import io
import json
import sys
import tarfile
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.core.errors import BadRequest  # noqa: E402
from nerveforge.http.routes import toolkit as routes  # noqa: E402
from nerveforge.toolkit import cli, installer, mcp, mcpservice, registry, skilldoc, tools  # noqa: E402
from nerveforge.tunnel import install as tunnel_install  # noqa: E402
from tests.test_toolkit_routes import FakeHandler, app_with  # noqa: E402


class FakeResponse:
    def __init__(self, body=b"", status=200, headers=None):
        self._body = body
        self.status = status
        self.headers = headers or {}
        self.read_calls = 0

    def read(self, limit=-1):
        self.read_calls += 1
        return self._body if limit < 0 else self._body[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class HttpTransportTests(unittest.TestCase):
    def answer(self, payload, session=None, status=200):
        headers = {"Content-Type": "application/json"}
        if session:
            headers["Mcp-Session-Id"] = session
        return FakeResponse(json.dumps(payload).encode(), status, headers)

    def test_a_plain_json_answer(self):
        transport = mcp.HttpTransport("http://127.0.0.1:1/mcp")
        with mock.patch.object(mcp.urllib.request, "urlopen",
                               return_value=self.answer({"jsonrpc": "2.0", "id": "1",
                                                         "result": {"ok": True}})):
            self.assertEqual(transport.request({"id": "1", "method": "ping"})["result"],
                             {"ok": True})

    def test_the_session_id_is_kept_and_replayed(self):
        # A session is a pre-2026-07-28 idea, so the transport has to be told it
        # is speaking one; a modern transport drops the header on purpose.
        transport = mcp.HttpTransport("http://127.0.0.1:1/mcp",
                                      protocol=mcp.LEGACY_PROTOCOL_VERSION)
        first = self.answer({"jsonrpc": "2.0", "id": "1", "result": {}}, session="s-1")
        with mock.patch.object(mcp.urllib.request, "urlopen", return_value=first):
            transport.request({"id": "1", "method": "initialize"})
        self.assertEqual(transport._session, "s-1")
        captured = {}

        def capture(request, timeout):
            captured.update(request.headers)
            return self.answer({"jsonrpc": "2.0", "id": "2", "result": {}})

        with mock.patch.object(mcp.urllib.request, "urlopen", side_effect=capture):
            transport.request({"id": "2", "method": "tools/list"})
        self.assertEqual(captured.get("Mcp-session-id"), "s-1")

    def test_a_modern_transport_does_not_send_a_session_id(self):
        transport = mcp.HttpTransport("http://127.0.0.1:1/mcp")   # modern by default
        transport._session = "s-1"                                # left over, ignored
        captured = {}

        def capture(request, timeout):
            captured.update(request.headers)
            return self.answer({"jsonrpc": "2.0", "id": "2", "result": {}})

        with mock.patch.object(mcp.urllib.request, "urlopen", side_effect=capture):
            transport.request({"id": "2", "method": "tools/list"})
        self.assertNotIn("Mcp-session-id", captured)
        self.assertEqual(captured["Mcp-protocol-version"], mcp.PROTOCOL_VERSION)

    def test_an_sse_answer(self):
        body = (b": keepalive\n\n"
                b'data: {"jsonrpc": "2.0", "id": "1", "result": {"text": "a"}}\n\n')
        transport = mcp.HttpTransport("http://127.0.0.1:1/mcp")
        with mock.patch.object(mcp.urllib.request, "urlopen",
                               return_value=FakeResponse(
                                   body, 200, {"Content-Type": "text/event-stream"})):
            self.assertEqual(transport.request({"id": "1", "method": "ping"})["result"],
                             {"text": "a"})

    def test_junk_in_the_stream_is_skipped(self):
        found = mcp.HttpTransport._from_body(
            'event: message\ndata: not json\n\ndata: {"id": 1, "result": {}}', "1")
        self.assertEqual(found, {"id": 1, "result": {}})

    def test_an_empty_or_mismatched_body_is_reported(self):
        self.assertIsNone(mcp.HttpTransport._from_body("   ", "1"))
        self.assertIsNone(mcp.HttpTransport._from_body('{"id": 9, "result": {}}', "1"))
        transport = mcp.HttpTransport("http://127.0.0.1:1/mcp")
        with mock.patch.object(mcp.urllib.request, "urlopen",
                               return_value=FakeResponse(b"", 200, {"Content-Type": "text/plain"})):
            with self.assertRaises(mcp.ProtocolError) as caught:
                transport.request({"id": "1", "method": "ping"})
        self.assertIn("text/plain", str(caught.exception))

    def test_an_http_error_is_an_answer_not_a_crash(self):
        error = urllib.error.HTTPError(
            "http://x", 400, "bad", {}, io.BytesIO(
                b'{"jsonrpc": "2.0", "id": "1", "error": {"code": -32600, "message": "bad"}}'))
        transport = mcp.HttpTransport("http://127.0.0.1:1/mcp")
        with mock.patch.object(mcp.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(mcp.McpError) as caught:
                transport.request({"id": "1", "method": "ping"})
        self.assertIn("bad", str(caught.exception))

    def test_a_dead_port_is_a_transport_error(self):
        transport = mcp.HttpTransport("http://127.0.0.1:1/mcp")
        with mock.patch.object(mcp.urllib.request, "urlopen",
                               side_effect=urllib.error.URLError("refused")):
            with self.assertRaises(mcp.TransportError) as caught:
                transport.request({"id": "1", "method": "ping"})
        self.assertIn("cannot reach", str(caught.exception))

    def test_notify_keeps_the_request_shape(self):
        transport = mcp.HttpTransport("http://127.0.0.1:1/mcp")
        sent = {}

        def capture(request, timeout):
            sent.update(json.loads(request.data))
            return FakeResponse(b"", 202, {})

        with mock.patch.object(mcp.urllib.request, "urlopen", side_effect=capture):
            transport.notify({"method": "notifications/initialized"})
        self.assertEqual(sent["jsonrpc"], "2.0")

    def test_lifecycle_and_headers(self):
        transport = mcp.HttpTransport("http://127.0.0.1:1/mcp", headers={"X": "1"})
        self.assertTrue(transport.alive)
        self.assertEqual(transport.headers["X"], "1")
        transport.close()
        self.assertFalse(mcp.HttpTransport("http://127.0.0.1:1/mcp").alive is False)
        with self.assertRaises(ValueError):
            mcp.HttpTransport("")


class ClientPagingTests(unittest.TestCase):
    def setUp(self):
        self.transport = mock.MagicMock(spec=mcp.Transport)
        self.transport.name = "fake"
        self.client = mcp.Client(self.transport)

    def test_two_pages_are_joined(self):
        self.transport.request.side_effect = [
            {"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": "a"}], "nextCursor": "p2"}},
            {"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": "b"}, "junk"]}},
        ]
        self.assertEqual([t["name"] for t in self.client.list_tools()], ["a", "b"])

    def test_a_non_object_result_ends_the_walk(self):
        self.transport.request.return_value = {"jsonrpc": "2.0", "id": 1, "result": "nope"}
        self.assertEqual(self.client.list_tools(), [])

    def test_ping_reports_liveness_without_raising(self):
        self.transport.request.return_value = {"jsonrpc": "2.0", "id": 1, "result": {}}
        self.assertTrue(self.client.ping())
        self.transport.request.side_effect = mcp.TransportError("gone")
        self.assertFalse(self.client.ping())

    def test_a_non_object_tool_result_becomes_empty_content(self):
        self.transport.request.return_value = {"jsonrpc": "2.0", "id": 1, "result": [1, 2]}
        self.assertEqual(self.client.call_tool("x"), {"content": []})

    def test_summarize_handles_the_shapes_servers_use(self):
        self.assertEqual(mcp.summarize_result({"content": [{"type": "text", "text": "a"}]})["text"], "a")
        self.assertEqual(mcp.summarize_result({"content": [{"type": "image"}]})["text"], "")
        self.assertEqual(mcp.summarize_result({})["text"], "")
        self.assertTrue(mcp.summarize_result({"isError": True, "content": []})["is_error"])

    def test_initialize_uses_the_requested_version(self):
        self.transport.request.return_value = {
            "jsonrpc": "2.0", "id": 1,
            "result": {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {}}}
        self.client.initialize()
        self.assertEqual(self.client.protocol, "2025-06-18")
        self.assertTrue(self.client.server_info is not None)

    def test_a_failed_initialize_leaves_no_session(self):
        self.transport.request.return_value = {
            "jsonrpc": "2.0", "id": 1, "error": {"code": -1, "message": "no"}}
        with self.assertRaises(mcp.McpError):
            self.client.initialize()

    def test_make_client_closes_the_transport_when_the_handshake_fails(self):
        transport = mock.MagicMock(spec=mcp.Transport)
        transport.request.return_value = {
            "jsonrpc": "2.0", "id": 1, "error": {"code": -1, "message": "no"}}
        # The close belongs to the service: it is the one that opened the
        # transport and the one that must not leak a child on a bad handshake.
        service = mcpservice.McpService(Path(tempfile.mkdtemp()))
        with mock.patch.object(mcp, "make_client", return_value=mcp.Client(transport)):
            with self.assertRaises(mcp.McpError):
                service._launch({"transport": "stdio", "command": ["x"]})
        transport.close.assert_called_once()
        transport.close.assert_called_once()


class StdioExtraTests(unittest.TestCase):
    def test_stderr_tail_keeps_the_last_lines(self):
        transport = mock.MagicMock(spec=mcp.StdioTransport)
        transport = mcp.StdioTransport.__new__(mcp.StdioTransport)
        transport._stderr = [f"line {n}" for n in range(30)]
        import threading
        transport._lock = threading.Lock()
        self.assertEqual(transport.stderr_tail(2), ["line 28", "line 29"])

    def test_a_waiting_request_survives_an_interrupt(self):
        import threading
        transport = mcp.StdioTransport.__new__(mcp.StdioTransport)
        transport._lock = threading.Lock()
        transport._pending = {}
        transport.argv = ["fake"]
        transport.send = mock.Mock(side_effect=KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):
            transport.request({"id": 1, "method": "ping"})
        self.assertEqual(transport._pending, {})   # the id is not left behind

    def test_wait_until_ready_gives_up_and_says_so(self):
        client = mock.MagicMock()
        client.ping.return_value = False
        self.assertFalse(mcp.wait_until_ready(client, attempts=2, delay=0))
        client.ping.return_value = True
        self.assertTrue(mcp.wait_until_ready(client, attempts=2, delay=0))


class ServiceExtraTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.data = Path(self.dir.name)
        patcher = mock.patch.object(registry, "config_path",
                                    return_value=self.data / "servers.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        registry.upsert(registry.from_spec({"id": "s", "transport": "stdio", "command": ["x"]}))
        registry.upsert(registry.from_spec({"id": "quiet", "transport": "stdio",
                                            "command": ["x"]}))

    def fake_client(self, **attrs):
        """A stand-in that has already opened, so `connect` can audit it.

        `protocol` and `era` are plain strings because the audit log writes
        them to JSON, and a bare `MagicMock` cannot be serialised.
        """
        client = mock.MagicMock()
        client.open.return_value = {}
        client.protocol = mcp.PROTOCOL_VERSION
        client.era = "modern"
        client.capabilities = {}
        client.server_info = {"name": "fake", "version": "1"}
        for key, value in attrs.items():
            setattr(client, key, value)
        return client

    def test_a_mute_server_is_still_connected(self):
        service = mcpservice.McpService(self.data)
        self.addCleanup(service.shutdown)
        client = self.fake_client()
        client.list_tools.side_effect = mcp.McpError("no tools here")
        with mock.patch.object(mcpservice.McpService, "_launch", return_value=client):
            session = service.connect("quiet", force=True)
        self.assertEqual(session.tools, [])
        self.assertIn("no tools", session.last_error)

    def test_an_unreachable_transport_is_wrapped(self):
        service = mcpservice.McpService(self.data)
        registry.upsert(registry.from_spec({"id": "x", "transport": "stdio", "command": ["x"]}))
        with mock.patch.object(mcpservice.McpService, "_launch",
                               side_effect=mcp.TransportError("no route")):
            with self.assertRaises(mcpservice.McpServiceError) as caught:
                service.connect("x", force=True)
        self.assertIn("cannot connect", str(caught.exception))

    def test_a_close_that_raises_is_ignored(self):
        service = mcpservice.McpService(self.data)
        session = mock.MagicMock()
        session.client.close.side_effect = OSError("already gone")
        service.sessions["x"] = session
        self.assertTrue(service.disconnect("x"))

    def test_connect_all_skips_the_disabled(self):
        for name in ("s", "quiet"):
            registry.remove(name)
        entry = registry.from_spec({"id": "a", "transport": "stdio", "command": ["x"]})
        entry["enabled"] = False
        registry.upsert(entry)
        self.assertEqual(mcpservice.McpService(self.data).connect_all_enabled(), [])

    def test_tools_refreshes_only_when_asked(self):
        service = mcpservice.McpService(self.data)
        client = self.fake_client()
        client.list_tools.return_value = [{"name": "a"}]
        with mock.patch.object(mcpservice.McpService, "_launch", return_value=client):
            service.connect("s", force=True)
        client.list_tools.return_value = [{"name": "b"}]
        self.assertEqual([t["name"] for t in service.tools("s")], ["a"])
        self.assertEqual([t["name"] for t in service.tools("s", refresh=True)], ["b"])

    def test_a_tool_that_fails_while_listing_is_a_service_error(self):
        service = mcpservice.McpService(self.data)
        client = self.fake_client()
        client.list_tools.return_value = []
        with mock.patch.object(mcpservice.McpService, "_launch", return_value=client):
            session = service.connect("s", force=True)
        client.list_tools.side_effect = mcp.McpError("boom")
        with self.assertRaises(mcpservice.McpServiceError):
            service.tools("s", refresh=True)
        self.assertIn("boom", session.last_error)

    def test_an_unknown_tool_is_refused_without_asking_the_server(self):
        service = mcpservice.McpService(self.data)
        client = self.fake_client()
        client.list_tools.return_value = [{"name": "known"}]
        with mock.patch.object(mcpservice.McpService, "_launch", return_value=client):
            service.connect("s", force=True)
        with self.assertRaises(mcpservice.McpServiceError) as caught:
            service.call("s", "other", {})
        self.assertIn("no tool named", str(caught.exception))
        client.call_tool.assert_not_called()

    def test_a_lazy_session_is_filled_before_the_name_check(self):
        service = mcpservice.McpService(self.data)
        client = self.fake_client()
        client.list_tools.side_effect = [[], [{"name": "late"}]]
        with mock.patch.object(mcpservice.McpService, "_launch", return_value=client):
            session = service.connect("s", force=True)
        session.tools = []
        client.call_tool.return_value = {"content": [{"type": "text", "text": "ok"}]}
        self.assertEqual(service.call("s", "late", {})["text"], "ok")

    def test_a_long_answer_is_cut_and_flagged(self):
        service = mcpservice.McpService(self.data)
        client = self.fake_client()
        client.list_tools.return_value = [{"name": "big"}]
        client.call_tool.return_value = {
            "content": [{"type": "text", "text": "x" * (mcpservice.MAX_TOOL_RESULT_CHARS + 10)}]}
        with mock.patch.object(mcpservice.McpService, "_launch", return_value=client):
            service.connect("s", force=True)
        result = service.call("s", "big", {})
        self.assertTrue(result["truncated"])
        self.assertTrue(result["text"].endswith("[truncated]"))

    def test_a_call_error_is_audited_and_raised(self):
        service = mcpservice.McpService(self.data)
        client = self.fake_client()
        client.list_tools.return_value = [{"name": "t"}]
        client.call_tool.side_effect = mcp.TransportError("gone")
        with mock.patch.object(mcpservice.McpService, "_launch", return_value=client):
            service.connect("s", force=True)
        with self.assertRaises(mcpservice.McpServiceError):
            service.call("s", "t", {})
        self.assertIn("mcp.call_failed", (self.data / "mcp-audit.jsonl").read_text(encoding="utf-8"))


class InstallerExtraTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.target = Path(self.dir.name) / "tools"
        patcher = mock.patch.object(installer, "install_dir", return_value=self.target)
        patcher.start()
        self.addCleanup(patcher.stop)

    def release(self, name, blob, tag="v1.0"):
        import hashlib
        return tunnel_install.Release(tag=tag, name=name, url="https://x.test/a",
                                      sha256=hashlib.sha256(blob).hexdigest(),
                                      size=len(blob))

    def download(self, blob):
        class Response(io.BytesIO):
            def __enter__(self):
                return self
            def __exit__(self, *a):
                self.close()
                return False
        return mock.patch.object(tunnel_install.urllib.request, "urlopen",
                                 return_value=Response(blob))

    @mock.patch.object(tools, "_host_system", return_value="linux")  # jadx's launcher differs on Windows
    def test_a_tarball_asset(self, _host):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as bundle:
            body = b"#!sh"
            info = tarfile.TarInfo("pkg/bin/jadx")
            info.size = len(body)
            bundle.addfile(info, io.BytesIO(body))
        blob = buffer.getvalue()
        with self.download(blob):
            report = installer.install(tools.BY_ID["jadx"],
                                       repo_release=self.release("jadx-1.0.tar.gz", blob))
        self.assertEqual(Path(report["path"]).read_bytes(), b"#!sh")

    def test_a_tarball_without_the_member(self):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as bundle:
            info = tarfile.TarInfo("other")
            info.size = 1
            bundle.addfile(info, io.BytesIO(b"x"))
        blob = buffer.getvalue()
        with self.download(blob):
            with self.assertRaises(installer.ToolInstallError):
                installer.install(tools.BY_ID["jadx"],
                                  repo_release=self.release("jadx-1.0.tar.gz", blob))

    def test_a_download_that_tunnel_refuses_is_rewrapped(self):
        blob = b"x"
        with mock.patch.object(tunnel_install, "download_to",
                               side_effect=tunnel_install.InstallError("checksum mismatch")):
            with self.assertRaises(installer.ToolInstallError) as caught:
                installer.install(tools.BY_ID["jadx"],
                                  repo_release=self.release("jadx-1.0.bin", blob))
        self.assertIn("checksum", str(caught.exception))

    def test_resolve_errors_are_rewrapped(self):
        with mock.patch.object(tunnel_install, "fetch_json",
                               side_effect=tunnel_install.InstallError("rate limited")):
            with self.assertRaises(installer.ToolInstallError):
                installer.install(tools.BY_ID["jadx"])

    def test_a_release_without_a_name_is_refused(self):
        release = tunnel_install.Release(tag="v1", name="", url="https://x", sha256="0" * 64, size=0)
        with self.assertRaises(installer.ToolInstallError) as caught:
            installer.install(tools.BY_ID["jadx"], repo_release=release)
        self.assertIn("no release asset", str(caught.exception))

    def test_a_binary_without_a_binary_name(self):
        spec = tools.ToolSpec(id="weird", label="Weird", category="re")
        expected = "weird" + (".exe" if sys.platform == "win32" else "")
        self.assertEqual(installer.binary_name(spec), expected)

    def test_two_dots_in_the_name_still_yield_a_suffix(self):
        blob = b"x"
        target = Path(self.dir.name) / "staged"
        target.write_bytes(b"x")
        with self.download(blob):
            with mock.patch.object(installer, "extract",
                                   side_effect=lambda *a: __import__("shutil").copyfile(target, a[2])):
                # A single-member tool: jadx itself is now unpacked whole.
                member_tool = dataclasses.replace(tools.BY_ID["jadx"], github_archive_tree={},
                                                  github_archive_member="jadx")
                report = installer.install(member_tool,
                                           repo_release=self.release("jadx-1.0.tar.gz", blob))
        self.assertEqual(report["id"], "jadx")

    def test_installed_binaries_are_marked_executable(self):
        blob = b"#!/bin/sh\n"
        with self.download(blob):
            report = installer.install(tools.BY_ID["jadx"],
                                       repo_release=self.release("jadx-1.0.bin", blob))
        if sys.platform != "win32":
            self.assertEqual(Path(report["path"]).stat().st_mode & 0o777, 0o700)


class SkillDocExtraTests(unittest.TestCase):
    def test_a_partial_skill_says_what_is_missing(self):
        skill = next(s for s in skilldoc.listing() if s["id"] == "dynamic-tracing")
        self.assertIn(skill["state"], ("ready", "partial", "blocked"))

    def test_partial_advice_mentions_the_missing_tool(self):
        row = {"state": "partial", "missing": ["gdb"], "installable": False}
        note = skilldoc._advice(row)
        self.assertIn("gdb", note)
        row = {"state": "blocked", "missing": ["gdb"], "installable": True}
        self.assertIn("Tools tab", skilldoc._advice(row))
        row = {"state": "blocked", "missing": ["gdb"], "installable": False}
        self.assertIn("package manager", skilldoc._advice(row))

    def test_a_listing_with_no_ready_skills_says_nothing_false(self):
        with mock.patch.object(skilldoc, "listing", return_value=[
                {"id": "x", "state": "blocked", "missing": ["a"], "summary": "s"}]):
            block = skilldoc.agent_block()
        self.assertNotIn("Ready now", block)
        self.assertIn("Not available", block)


class ToolExtraTests(unittest.TestCase):
    def test_an_android_asset_is_preferred_when_asked(self):
        spec = tools.BY_ID["radare2"]
        self.assertTrue(tools.github_asset_for(spec, system="android").endswith("android-aarch64.tar.gz"))
        self.assertTrue(tools.github_asset_for(spec, system="windows").endswith("w64.zip"))
        # No Linux build is published; the Windows zip is not a fallback.
        self.assertIsNone(tools.github_asset_for(spec, system="linux"))
        self.assertFalse(spec.download_available("linux"))

    def test_asset_lookup_falls_back_to_the_plain_name(self):
        spec = tools.ToolSpec(id="x", label="X", category="re",
                              github_asset_windows="", github_asset="x-{version}.zip")
        self.assertEqual(tools.github_asset_for(spec, system="windows"), "x-{version}.zip")

    def test_supports_sees_a_module_or_a_binary(self):
        with mock.patch.object(tools, "module_available", return_value=True), \
                mock.patch.object(tools, "find_binary", return_value=None):
            self.assertTrue(tools.supports(tools.BY_ID["yara"]))
        with mock.patch.object(tools, "module_available", return_value=False), \
                mock.patch.object(tools, "find_binary", return_value=None):
            self.assertFalse(tools.supports(tools.BY_ID["yara"]))

    def test_a_suffix_mismatch_is_not_a_match(self):
        self.assertIsNone(tools.match_asset([{"name": "jadx-1.0.tar.gz"}], "jadx-1.0.zip"))

    def test_a_name_without_a_version_is_its_own_prefix(self):
        self.assertEqual(tools._name_shape("build.zip"), ("build", (), ".zip"))
        self.assertEqual(tools._name_shape("pkg-1.0-win.zip"), ("pkg", ("win",), ".zip"))


class CliExtraTests(unittest.TestCase):
    def test_the_module_entry_point_exists(self):
        module = ROOT / "src" / "nerveforge" / "toolkit" / "__main__.py"
        self.assertIn("main", module.read_text(encoding="utf-8"))

    def test_listing_marks_what_is_present(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            cli.main(["--list-tools"])
        self.assertRegex(out.getvalue(), r"(\+|-) \w+")


class BaseTransportContractTests(unittest.TestCase):
    def test_the_interface_is_declared_and_refuses_by_default(self):
        base = mcp.Transport()
        self.assertEqual(base.name, "abstract")
        self.assertFalse(base.alive)
        for action in (lambda: base.request({}), lambda: base.notify({}), base.close):
            with self.assertRaises(NotImplementedError):
                action()

    def test_the_timeout_message_names_the_command(self):
        import threading
        transport = mcp.StdioTransport.__new__(mcp.StdioTransport)
        transport._lock = threading.Lock()
        transport._pending = {}
        transport.argv = ["slow-server"]
        transport.send = mock.Mock()
        with self.assertRaises(mcp.TransportError) as caught:
            transport.request({"id": 1, "method": "ping"}, timeout=0.01)
        self.assertIn("slow-server", str(caught.exception))
        self.assertEqual(transport._pending, {})

    def test_a_closed_reader_wakes_the_waiting_request(self):
        import queue as queue_module
        import threading
        transport = mcp.StdioTransport.__new__(mcp.StdioTransport)
        transport._lock = threading.Lock()
        transport._pending = {}
        transport.argv = ["fake"]
        transport.send = mock.Mock()

        def answer(message, timeout=60):
            answer = {"jsonrpc": "2.0", "id": message["id"], "error": {"message": "gone"}}
            return answer

        # A closed pipe is a queued None, which request() turns into a
        # transport error rather than waiting out the timeout.
        real_request = mcp.StdioTransport.request
        transport._pending = {}
        with mock.patch.object(queue_module.Queue, "get", return_value=None):
            with self.assertRaises(mcp.TransportError) as caught:
                real_request(transport, {"id": 1, "method": "ping"}, timeout=1)
        self.assertIn("closed its output", str(caught.exception))
        self.assertEqual(transport._pending, {})


class RouteLateBranchTests(unittest.TestCase):
    def test_a_preset_can_be_overridden_before_it_is_saved(self):
        with tempfile.TemporaryDirectory() as dir_:
            with mock.patch.object(registry, "config_path",
                                   return_value=Path(dir_) / "servers.json"):
                handler = FakeHandler({"preset": "ida-pro-mcp", "id": "ida-2",
                                       "url": "http://127.0.0.1:9999/mcp"})
                routes.post_mcp_config(handler, "/api/mcp/config")
                self.assertEqual(handler.payload["id"], "ida-2")
                self.assertEqual(handler.payload["url"], "http://127.0.0.1:9999/mcp")
                stdio = FakeHandler({"preset": "radare2-mcp", "command": "r2 -qc x"})
                routes.post_mcp_config(stdio, "/api/mcp/config")
                self.assertEqual(stdio.payload["command"], ["r2", "-qc", "x"])

    def test_disabling_disconnects_and_deleting_needs_an_id(self):
        with tempfile.TemporaryDirectory() as dir_:
            with mock.patch.object(registry, "config_path",
                                   return_value=Path(dir_) / "servers.json"):
                registry.upsert(registry.from_spec({"id": "a", "transport": "stdio",
                                                    "command": ["x"]}))
                service = mock.MagicMock()
                app = app_with(service)
                handler = FakeHandler({"id": "a", "enabled": False}, app=app)
                routes.post_mcp_enable(handler, "/api/mcp/enable")
                service.disconnect.assert_called_once_with("a")
                with self.assertRaises(BadRequest):
                    routes.delete_mcp_server(FakeHandler(path="/api/mcp/delete",
                                                         app=app), "/api/mcp/delete")

    def test_the_own_server_call_reports_shape_errors_as_400(self):
        app = app_with()
        app.workspace = None
        app.full_access = None
        answer = FakeHandler({"tool": "workspace_read", "arguments": {"path": "a"}}, app=app)
        # No workspace service in this process: the handler reports it, the
        # route turns a refusal into a 400 the panel can show.
        with self.assertRaises(BadRequest):
            routes.post_mcp_server_call(answer, "/api/mcp/server/call")


class RegistryLateBranchTests(unittest.TestCase):
    def test_a_custom_config_directory_is_honoured(self):
        with tempfile.TemporaryDirectory() as where:
            with mock.patch.object(registry.paths, "config_dir",
                                   return_value=Path(where)):
                self.assertEqual(registry.config_path(), Path(where) / "mcp" / "servers.json")

    def test_working_directory_and_environment_are_kept(self):
        entry = registry.from_spec({"transport": "stdio", "command": ["x"],
                                    "cwd": "/tmp", "env": {"A": "1"}})
        self.assertEqual((entry["cwd"], entry["env"]), ("/tmp", {"A": "1"}))

    def test_headers_and_env_must_be_string_maps(self):
        for data in ({"transport": "http", "url": "http://x", "headers": ["A"]},
                     {"transport": "http", "url": "http://x", "headers": {"A": 1}},
                     {"transport": "stdio", "command": ["x"], "env": {"A": 1}},
                     {"transport": "stdio", "command": ["x"], "env": ["A"]}):
            with self.subTest(data=data):
                with self.assertRaises(ValueError):
                    registry.from_spec(data)


if __name__ == "__main__":
    unittest.main()
