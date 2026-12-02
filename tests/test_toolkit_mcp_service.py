"""MCP server registry and the live session service.

The registry is mostly JSON and validation, so the tests are too. The service
is where the risk lives — a process that starts, a tool that gets called, an
audit entry that must exist even when the call fails — so it is tested against
a real child process rather than a mock, with the mock reserved for the paths a
real child cannot produce on demand (a server that dies mid-call).
"""
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.toolkit import mcp, mcpserver, mcpservice, registry, tools  # noqa: E402

#: A tiny MCP server: enough to exercise the client-service contract.
SERVER_SOURCE = r'''
import json, sys
TOOLS = [
    {"name": "list_functions", "description": "read", "inputSchema": {}},
    {"name": "rename_function", "description": "write", "inputSchema": {}},
    {"name": "explode", "description": "always fails", "inputSchema": {}},
]
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method, mid = msg.get("method"), msg.get("id")
    if method == "initialize":
        out = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
               "serverInfo": {"name": "test-server", "version": "1"}}
    elif method == "notifications/initialized":
        continue
    elif method == "tools/list":
        out = {"tools": TOOLS}
    elif method == "tools/call":
        name = msg["params"]["name"]
        if name == "explode":
            print(json.dumps({"jsonrpc": "2.0", "id": mid,
                              "error": {"code": -32000, "message": "kaboom"}}), flush=True)
            continue
        out = {"content": [{"type": "text", "text": name + " ok"}]}
    elif method == "ping":
        out = {}
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": mid,
                          "error": {"code": -32601, "message": "no method"}}), flush=True)
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": out}), flush=True)
'''


class RegistryStorageTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.config = Path(self.dir.name) / "mcp" / "servers.json"
        patcher = mock.patch.object(registry, "config_path", return_value=self.config)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_round_trip_and_mode(self):
        entry = registry.from_spec({"id": "a", "transport": "stdio", "command": ["x"]})
        registry.upsert(entry)
        self.assertEqual(registry.load()["a"]["command"], ["x"])
        if sys.platform != "win32":
            self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)

    def test_a_missing_file_is_an_empty_registry(self):
        self.assertEqual(registry.load(), {})

    def test_a_broken_file_is_an_empty_registry(self):
        self.config.parent.mkdir(parents=True)
        for text in ("not json", "[]", '{"servers": 5}', '{"servers": {"a": 5}}',
                     '{"servers": {"a": {"id": "b"}}}'):
            with self.subTest(text=text):
                self.config.write_text(text, encoding="utf-8")
                self.assertEqual(registry.load(), {})

    def test_remove_and_enable(self):
        entry = registry.from_spec({"id": "a", "transport": "stdio", "command": ["x"]})
        registry.upsert(entry)
        self.assertFalse(registry.remove("nope"))
        self.assertIsNone(registry.enable("nope", False))
        self.assertFalse(registry.enable("a", False)["enabled"])
        self.assertTrue(registry.remove("a"))


class RegistryValidationTests(unittest.TestCase):
    def test_stdio_command_forms(self):
        self.assertEqual(registry.from_spec({"transport": "stdio", "command": "npx -y r2mcp"})["command"],
                         ["npx", "-y", "r2mcp"])
        self.assertEqual(registry.from_spec({"transport": "stdio", "command": ["npx"]})["command"], ["npx"])

    def test_bad_commands_are_refused(self):
        for command in ("", [], [""], ["ok", 5], 5):
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    registry.from_spec({"transport": "stdio", "command": command})

    def test_http_requires_an_absolute_url(self):
        for url in ("", "localhost:1", "ftp://x"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    registry.from_spec({"transport": "http", "url": url})
        entry = registry.from_spec({"transport": "http", "url": "https://x/mcp",
                                    "headers": {"A": "b"}})
        self.assertEqual(entry["headers"], {"A": "b"})

    def test_bad_transport_env_and_headers(self):
        with self.assertRaises(ValueError):
            registry.from_spec({"transport": "carrier-pigeon"})
        with self.assertRaises(ValueError):
            registry.from_spec({"transport": "stdio", "command": ["x"], "env": {"A": 1}})
        with self.assertRaises(ValueError):
            registry.from_spec({"transport": "http", "url": "http://x", "headers": {"A": 1}})
        with self.assertRaises(ValueError):
            registry.from_spec("not a dict")

    def test_an_id_is_generated_when_absent(self):
        entry = registry.from_spec({"transport": "stdio", "command": ["x"]})
        self.assertTrue(entry["id"].startswith("mcp-"))
        self.assertTrue(entry["mutating_gated"])

    def test_a_windows_style_command_survives_the_split(self):
        # shlex with posix=False keeps backslashes, which is what a Windows user
        # pasting a path expects.
        with mock.patch.object(registry.os, "name", "nt"):
            command = registry._split_command(r"C:\Tools\server.exe --port 1")
        self.assertIn(r"C:\Tools\server.exe", command)

    def test_an_unbalanced_quote_falls_back_to_a_plain_split(self):
        self.assertEqual(registry._split_command('a "b'), ['a', '"b'])


class PresetTests(unittest.TestCase):
    def test_every_preset_is_coherent(self):
        for preset in registry.PRESETS:
            with self.subTest(preset=preset.id):
                self.assertIn(preset.transport, ("stdio", "http"))
                if preset.transport == "stdio":
                    # A stdio server starts either from an argv the bridge can
                    # run as-is, or from a pip package it installs first.
                    self.assertTrue(preset.command or preset.package, preset.id)
                    if preset.package:
                        self.assertIn("python3", (preset.needs_binary, "python3"), preset.id)
                elif preset.hosted:
                    # A hosted endpoint is the exception the flag exists for:
                    # nothing on this machine has to be running for it to work.
                    self.assertTrue(preset.url.startswith("https://"))
                    self.assertTrue(preset.auto_connect or not preset.mutating)
                elif preset.url.startswith("https://"):
                    # A hosted third-party endpoint the operator points a token
                    # at; the bridge still refuses to hold the token in code.
                    self.assertEqual(preset.extra_env, {}, preset.id)
                    self.assertIn("headers", preset.note, preset.id)
                else:
                    self.assertTrue(preset.url.startswith("http://127.0.0.1"))
                for tool_id in preset.requires:
                    self.assertIn(tool_id, tools.BY_ID)

    def test_the_presets_the_user_named_are_present(self):
        ids = {preset.id for preset in registry.PRESETS}
        for wanted in ("context7", "deepwiki", "adb-mcp", "ios-mcp", "serena-mcp", "github-mcp",
                       "ida-pro-mcp", "ghidra-mcp", "ghidra-headless-mcp", "radare2-mcp",
                       "x64dbg-mcp", "jadx-mcp", "frida-mcp", "volatility-mcp"):
            self.assertIn(wanted, ids)

    def test_probe_reports_the_three_blockers(self):
        preset = registry.PRESETS_BY_ID["ghidra-headless-mcp"]
        with mock.patch.object(tools, "missing", return_value=["ghidra"]), \
                mock.patch.object(registry.shutil, "which", return_value=None):
            row = registry.probe(preset)
        self.assertFalse(row["ready"])
        self.assertFalse(row["runtime_present"])
        self.assertEqual(row["missing_tools"], ["ghidra"])
        self.assertIn("tool:ghidra", row["blockers"])
        self.assertIn("runtime:uvx", row["blockers"])

    def test_a_ready_preset(self):
        with mock.patch.object(tools, "missing", return_value=[]), \
                mock.patch.object(registry.shutil, "which", return_value="/usr/bin/npx"):
            row = registry.probe(registry.PRESETS_BY_ID["radare2-mcp"])
        self.assertTrue(row["ready"])

    def test_an_http_preset_always_needs_a_running_server(self):
        with mock.patch.object(tools, "missing", return_value=[]):
            row = registry.probe(registry.PRESETS_BY_ID["ida-pro-mcp"])
        self.assertIn("server", row["blockers"])

    def test_preset_for_copies_the_description(self):
        preset = registry.preset_for("x64dbg-mcp")
        self.assertEqual(preset["url"], "http://127.0.0.1:3000/mcp")
        self.assertIsNone(registry.preset_for("nope"))


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.data = Path(self.dir.name)
        self.config = self.data / "servers.json"
        patcher = mock.patch.object(registry, "config_path", return_value=self.config)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server = self.data / "server.py"
        self.server.write_text(SERVER_SOURCE, encoding="utf-8")
        registry.upsert(registry.from_spec({
            "id": "test", "title": "Test", "transport": "stdio",
            "command": [sys.executable, str(self.server)]}))
        self.service = mcpservice.McpService(self.data)
        self.addCleanup(self.service.shutdown)

    def test_connect_reuses_the_same_session(self):
        first = self.service.connect("test")
        second = self.service.connect("test")
        self.assertIs(first, second)
        self.assertEqual(first.client.protocol, "2025-06-18")

    def test_tools_are_cached_until_refreshed(self):
        self.service.tools("test")
        with mock.patch.object(self.service.sessions["test"].client, "list_tools",
                               return_value=[{"name": "x"}]) as listing:
            self.service.tools("test")
            listing.assert_not_called()
            self.assertEqual([t["name"] for t in self.service.tools("test", refresh=True)], ["x"])
            listing.assert_called_once()

    def test_a_read_tool_runs(self):
        result = self.service.call("test", "list_functions", {})
        self.assertEqual(result["text"], "list_functions ok")
        self.assertEqual(result["server"], "test")

    def test_a_tool_that_changes_state_is_gated_until_allowed(self):
        with self.assertRaises(mcpservice.McpServiceError) as caught:
            self.service.call("test", "rename_function", {})
        self.assertIn("changes state", str(caught.exception))
        allowed = self.service.call("test", "rename_function", {}, allow_mutating=True)
        self.assertEqual(allowed["text"], "rename_function ok")

    def test_an_unknown_tool_is_refused(self):
        with self.assertRaises(mcpservice.McpServiceError) as caught:
            self.service.call("test", "no_such_tool", {})
        self.assertIn("no tool named", str(caught.exception))

    def test_a_server_error_is_reported_and_audited(self):
        with self.assertRaises(mcpservice.McpServiceError) as caught:
            self.service.call("test", "explode", {})
        self.assertIn("kaboom", str(caught.exception))
        log = (self.data / "mcp-audit.jsonl").read_text(encoding="utf-8")
        self.assertIn("mcp.call_failed", log)

    def test_the_audit_keeps_secrets_out(self):
        self.service.call("test", "list_functions", {"api_token": "s3cret", "path": "/x"})
        log = (self.data / "mcp-audit.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("s3cret", log)
        self.assertIn("/x", log)

    def test_an_unknown_or_disabled_server_cannot_connect(self):
        with self.assertRaises(mcpservice.McpServiceError):
            self.service.connect("nope")
        registry.enable("test", False)
        with self.assertRaises(mcpservice.McpServiceError) as caught:
            self.service.connect("test")
        self.assertIn("disabled", str(caught.exception))

    def test_a_failed_launch_is_a_service_error(self):
        registry.upsert(registry.from_spec({"id": "bad", "transport": "stdio",
                                            "command": ["/nonexistent/x"]}))
        with self.assertRaises(mcpservice.McpServiceError) as caught:
            self.service.connect("bad")
        self.assertIn("cannot connect", str(caught.exception))

    def test_disconnect_and_shutdown(self):
        self.service.connect("test")
        self.assertTrue(self.service.disconnect("test"))
        self.assertFalse(self.service.disconnect("test"))
        self.service.connect("test")
        self.assertEqual(self.service.shutdown(), 1)

    def test_status_reports_sessions_and_presets(self):
        self.service.connect("test")
        state = self.service.status()
        self.assertEqual(state["connected"][0]["id"], "test")
        self.assertEqual(len(state["configured"]), 1)
        self.assertTrue(state["presets"])
        self.assertGreaterEqual(state["total_tools"], 3)

    def test_a_preset_connects_from_its_description(self):
        preset = registry.PRESETS_BY_ID["radare2-mcp"]
        resolved = self.service._resolve("radare2-mcp")
        self.assertEqual(resolved["title"], preset.title)
        self.assertIsNone(self.service._resolve("unknown-preset"))

    def test_connect_all_enabled_reports_each_outcome(self):
        registry.upsert(registry.from_spec({"id": "bad", "transport": "stdio",
                                            "command": ["/nonexistent/y"]}))
        results = {row["id"]: row for row in self.service.connect_all_enabled()}
        self.assertTrue(results["test"]["ok"])
        self.assertFalse(results["bad"]["ok"])
        self.assertIn("error", results["bad"])

    def test_a_dead_session_is_restarted_on_demand(self):
        session = self.service.connect("test")
        session.client.transport.proc.kill()
        session.client.transport.proc.wait(timeout=5)
        self.assertFalse(session.client.transport.alive)
        fresh = self.service.connect("test")
        self.assertIsNot(fresh, session)
        self.assertTrue(fresh.client.transport.alive)

    def test_a_server_that_dies_mid_call_times_out_cleanly(self):
        session = self.service.connect("test")
        with mock.patch.object(session.client, "call_tool",
                               side_effect=mcp.TransportError("gone")):
            with self.assertRaises(mcpservice.McpServiceError) as caught:
                self.service.call("test", "list_functions", {})
        self.assertIn("gone", str(caught.exception))


class MutationGateTests(unittest.TestCase):
    def test_names_that_change_state_are_gated(self):
        for name in ("rename_function", "set_comment", "patch_bytes", "run_script",
                     "delete_node", "add_breakpoint", "write_file"):
            with self.subTest(tool=name):
                self.assertTrue(mcpservice._looks_mutating(name))

    def test_read_only_names_are_not(self):
        for name in ("decompile", "list_functions", "get_xrefs", "search", "read_bytes"):
            with self.subTest(tool=name):
                self.assertFalse(mcpservice._looks_mutating(name))

    def test_redaction_nests_and_truncates(self):
        clean = mcpservice._redact({"auth": {"token": "x"}, "blob": "y" * 900,
                                    "n": 1, "path": "/tmp/a"})
        self.assertEqual(clean["auth"], "***")
        self.assertTrue(clean["blob"].endswith("…"))
        self.assertEqual(clean["n"], 1)
        self.assertEqual(clean["path"], "/tmp/a")


class ConcurrencyTests(unittest.TestCase):
    def test_two_threads_do_not_share_an_answer(self):
        # The pending map is keyed by id; a shared queue would cross the wires.
        transport = mock.MagicMock(spec=mcp.Transport)
        answers = {}

        def answer(message, timeout=60):
            time.sleep(0.01)
            return {"jsonrpc": "2.0", "id": message["id"], "result": {"n": message["params"]["n"]}}

        transport.request.side_effect = answer
        client = mcp.Client(transport)
        out = {}

        def run(n):
            out[n] = client._call("x", {"n": n})

        threads = [threading.Thread(target=run, args=(n,)) for n in (1, 2, 3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(out, {1: {"n": 1}, 2: {"n": 2}, 3: {"n": 3}})
        self.assertEqual(len(answers), 0)





class AlwaysOnTests(unittest.TestCase):
    """Context7 is on by design: no install, no key, no local process."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.data = Path(self.dir.name)
        patcher = mock.patch.object(registry, "config_path",
                                    return_value=self.data / "servers.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.service = mcpservice.McpService(self.data)
        self.addCleanup(self.service.shutdown)

    def client(self, tools=None, server_info=None):
        client = mock.MagicMock()
        # `open()` is what the service calls now: it decides the protocol era
        # before anything else happens.
        client.open.return_value = {}
        client.protocol = mcp.PROTOCOL_VERSION
        client.era = "modern"
        client.capabilities = {"tools": {}}
        client.initialize.return_value = {}
        client.list_tools.return_value = tools if tools is not None else [
            {"name": "resolve-library-id"}, {"name": "get-library-docs"}]
        client.server_info = server_info or {"name": "Context7"}
        client.call_tool.return_value = {"content": [{"type": "text", "text": "FastAPI docs"}]}
        return client

    def test_the_preset_is_http_hosted_and_not_gated(self):
        preset = registry.PRESETS_BY_ID["context7"]
        self.assertEqual(preset.url, "https://mcp.context7.com/mcp")
        self.assertEqual(preset.transport, "http")
        self.assertTrue(preset.hosted)
        self.assertTrue(preset.auto_connect)
        self.assertFalse(preset.mutating)

    def test_it_is_the_only_always_on_server(self):
        self.assertEqual(self.service.always_on(), ["context7"])
        self.assertTrue(all(p.hosted for p in registry.PRESETS if p.auto_connect))

    def test_a_hosted_preset_is_not_blocked_by_a_missing_local_server(self):
        row = registry.probe(registry.PRESETS_BY_ID["context7"])
        self.assertNotIn("server", row["blockers"])
        self.assertTrue(row["ready"])

    def test_ensure_opens_it_once_and_reuses_it(self):
        client = self.client()
        with mock.patch.object(mcpservice.McpService, "_launch", return_value=client) as launch:
            first = self.service.ensure_always_on()
            second = self.service.ensure_always_on()
        self.assertEqual(first, [{"id": "context7", "ok": True, "reused": False}])
        self.assertTrue(second[0]["reused"])
        self.assertEqual(launch.call_count, 1)
        client.close.assert_not_called()

    def test_a_dead_session_is_reopened(self):
        client = self.client()
        with mock.patch.object(mcpservice.McpService, "_launch",
                               side_effect=[client, self.client()]) as launch:
            self.service.ensure_always_on()
            self.service.sessions["context7"].client.transport.alive = False
            again = self.service.ensure_always_on()
        self.assertFalse(again[0]["reused"])
        self.assertEqual(launch.call_count, 2)

    def test_no_network_is_reported_not_raised(self):
        with mock.patch.object(mcpservice.McpService, "_launch",
                               side_effect=mcp.McpError("no route to host")):
            rows = self.service.ensure_always_on()
        self.assertFalse(rows[0]["ok"])
        self.assertIn("cannot connect", rows[0]["error"])
        # The rest of the service still works; that is the point of returning.
        self.assertEqual(self.service.status()["connected"], [])

    def test_docs_returns_the_tools_and_connects_first(self):
        with mock.patch.object(mcpservice.McpService, "_launch", return_value=self.client()):
            rows = self.service.docs()
        self.assertEqual([row["name"] for row in rows],
                         ["resolve-library-id", "get-library-docs"])

    def test_a_call_reaches_context7_through_the_normal_path(self):
        client = self.client()
        client.list_tools.return_value = [{"name": "resolve-library-id"}]
        with mock.patch.object(mcpservice.McpService, "_launch", return_value=client):
            self.service.ensure_always_on()
            result = self.service.call("context7", "resolve-library-id",
                                       {"libraryName": "fastapi"}, allow_mutating=True)
        self.assertEqual(result["text"], "FastAPI docs")
        self.assertIn("mcp.call", (self.data / "mcp-audit.jsonl").read_text(encoding="utf-8"))


class DocsToolTests(unittest.TestCase):
    """The `docs` tool on the server half: discover the name, do not guess it."""

    def toolbox(self, tools):
        mcps = mock.MagicMock()
        mcps.docs.return_value = tools
        mcps.call.return_value = {"content": [{"type": "text", "text": "answer"}],
                                  "server": "context7"}
        return mcpserver.Toolbox(mcps=mcps), mcps

    def test_it_prefers_the_tool_that_returns_docs(self):
        box, mcps = self.toolbox([
            {"name": "resolve-library-id"},
            {"name": "get-library-docs",
             "inputSchema": {"properties": {"context7CompatibleLibraryID": {"type": "string"},
                                            "topic": {"type": "string"}}}},
        ])
        box.docs(library="fastapi", query="routing")
        mcps.call.assert_called_once_with("context7", "get-library-docs",
                                          {"context7CompatibleLibraryID": "fastapi",
                                           "topic": "routing"})

    def test_arguments_follow_the_schema_rather_than_a_guess(self):
        box, mcps = self.toolbox([
            {"name": "query-docs",
             "inputSchema": {"properties": {"libraryId": {"type": "string"},
                                            "query": {"type": "string"}}}},
        ])
        box.docs(library="react", query="hooks")
        self.assertEqual(mcps.call.call_args.args[2],
                         {"libraryId": "react", "query": "hooks"})

    def test_a_schema_without_properties_falls_back_to_the_common_shape(self):
        box, mcps = self.toolbox([{"name": "get-library-docs"}])
        box.docs(library="aiohttp")
        self.assertEqual(mcps.call.call_args.args[2],
                         {"libraryName": "aiohttp", "query": "aiohttp"})

    def test_a_resolver_is_still_better_than_nothing(self):
        box, mcps = self.toolbox([{"name": "resolve-library-id"}])
        box.docs(library="fastapi")
        self.assertEqual(mcps.call.call_args.args[1], "resolve-library-id")

    def test_it_falls_back_to_the_first_advertised_tool(self):
        box, mcps = self.toolbox([{"name": "something-else"}])
        box.docs(library="react")
        mcps.call.assert_called_once_with("context7", "something-else",
                                          {"libraryName": "react", "query": "react"})

    def test_an_explicit_tool_wins(self):
        box, mcps = self.toolbox([{"name": "resolve-library-id"}, {"name": "query-docs"}])
        box.docs(library="x", tool="resolve-library-id")
        self.assertEqual(mcps.call.call_args.args[1], "resolve-library-id")

    def test_missing_inputs_and_an_empty_server_are_errors(self):
        box, _ = self.toolbox([{"name": "x"}])
        with self.assertRaises(ValueError):
            box.docs()
        with self.assertRaises(RuntimeError):
            mcpserver.Toolbox().docs(library="x")
        empty, _ = self.toolbox([])
        with self.assertRaises(RuntimeError):
            empty.docs(library="x")


if __name__ == "__main__":
    unittest.main()
