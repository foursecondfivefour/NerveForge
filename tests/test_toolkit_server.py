"""NerveForge as an MCP server, and the tool installer's edge cases."""
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.toolkit import installer, mcp, mcpserver, tools  # noqa: E402
from nerveforge.tunnel import install as tunnel_install  # noqa: E402


class FakeWorkspace:
    """WorkspaceService's real surface: one `handle(path, data)` entry point."""

    def __init__(self):
        self.written = []

    def handle(self, path, payload):
        if path == "/api/workspace/list":
            return {"entries": [{"name": "a.txt", "type": "file"}], "cwd": payload.get("path")}
        if path == "/api/workspace/read":
            return {"path": payload["path"], "content": "hello"}
        if path == "/api/workspace/write":
            self.written.append(payload)
            return {"ok": True, "path": payload["path"]}
        raise AssertionError(path)


class FakeFullAccess:
    """FullAccessService's real surface: `queue` a job, then `get_job` it."""

    def __init__(self):
        self.runs = []

    def queue(self, payload):
        self.runs.append(payload)
        return {"ok": True, "id": "job-1", "status": "queued"}

    def get_job(self, job_id):
        return {"id": job_id, "status": "done", "output": "ok", "finished_at": 1.0}


class ToolboxTests(unittest.TestCase):
    def test_skills_and_tools_are_reported(self):
        box = mcpserver.Toolbox()
        rows = box.list_skills(state="ready")
        self.assertTrue(all(row["state"] == "ready" for row in rows))
        self.assertIn("yara", [row["id"] for row in box.list_tools(category="forensics")])

    def test_read_skill_accepts_the_schema_name(self):
        box = mcpserver.Toolbox()
        self.assertEqual(box.read_skill(id="binary-triage")["id"], "binary-triage")

    def test_read_skill_rejects_junk_arguments_and_unknown_ids(self):
        box = mcpserver.Toolbox()
        with self.assertRaises(ValueError):
            box.read_skill(**{"id": "x", "extra": 1})
        with self.assertRaises(ValueError):
            box.read_skill()
        with self.assertRaises(KeyError):
            box.read_skill(id="nope")

    def test_workspace_tools_need_a_service(self):
        box = mcpserver.Toolbox()
        for call in (lambda: box.workspace_list("."), lambda: box.workspace_read("a"),
                     lambda: box.workspace_write("a", "b")):
            with self.assertRaises(RuntimeError):
                call()

    def test_workspace_tools_delegate(self):
        workspace = FakeWorkspace()
        box = mcpserver.Toolbox(workspace=workspace)
        self.assertEqual(box.workspace_list(".")["cwd"], ".")
        self.assertEqual(box.workspace_read("a.txt")["content"], "hello")
        self.assertTrue(box.workspace_write("a.txt", "x")["ok"])
        self.assertEqual(workspace.written[0]["path"], "a.txt")

    def test_a_read_only_server_refuses_writes_and_commands(self):
        box = mcpserver.Toolbox(workspace=FakeWorkspace(), full_access=FakeFullAccess(),
                                allow_writes=False)
        with self.assertRaises(PermissionError):
            box.workspace_write("a", "b")
        with self.assertRaises(PermissionError):
            box.run_command("ls")

    def test_run_command_builds_the_payload_it_was_given(self):
        runner = FakeFullAccess()
        box = mcpserver.Toolbox(full_access=runner)
        box.run_command("ls -l", shell="bash", cwd="/tmp", timeout_seconds=5)
        self.assertEqual(runner.runs[0],
                         {"command": "ls -l", "shell": "bash", "cwd": "/tmp",
                          "timeout_seconds": 5})
        box.run_command("ls")
        self.assertEqual(runner.runs[1], {"command": "ls", "timeout_seconds": 60})

    def test_run_command_without_a_runner(self):
        with self.assertRaises(RuntimeError):
            mcpserver.Toolbox().run_command("ls")

    def test_mcp_servers_without_a_service(self):
        self.assertEqual(mcpserver.Toolbox().mcp_servers(),
                         {"connected": [], "configured": [], "presets": []})

    def test_mcp_servers_with_a_service(self):
        service = mock.MagicMock()
        service.status.return_value = {
            "connected": [{"id": "a"}],
            "configured": [{"id": "a", "title": "A", "transport": "stdio"}],
            "presets": [{"id": "p", "ready": True, "title": "P"}],
        }
        state = mcpserver.Toolbox(mcps=service).mcp_servers()
        self.assertEqual(state["configured"][0]["title"], "A")
        self.assertEqual(state["presets"][0]["id"], "p")


class HandlerTests(unittest.TestCase):
    def setUp(self):
        self.handler = mcpserver.McpRequestHandler(mcpserver.Toolbox(
            workspace=FakeWorkspace(), full_access=FakeFullAccess()))

    def call(self, method, params=None, message_id=1):
        return self.handler.handle({"jsonrpc": "2.0", "id": message_id,
                                    "method": method, "params": params or {}})

    def test_initialize_answers_with_a_version_the_client_knows(self):
        result = self.call("initialize", {"protocolVersion": "2025-06-18"})["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(result["serverInfo"]["name"], "nerveforge")
        other = self.call("initialize", {"protocolVersion": "1999-01-01"})["result"]
        self.assertEqual(other["protocolVersion"], "2025-06-18")

    def test_tools_list_annotates_read_only(self):
        rows = {row["name"]: row for row in self.call("tools/list")["result"]["tools"]}
        self.assertTrue(rows["list_skills"]["annotations"]["readOnlyHint"])
        self.assertFalse(rows["workspace_write"]["annotations"]["readOnlyHint"])
        self.assertEqual(set(rows), set(mcpserver.TOOLS_BY_NAME))

    def test_every_advertised_tool_is_actually_callable(self):
        mcps = mock.MagicMock()
        mcps.docs.return_value = [{"name": "resolve-library-id"}]
        mcps.call.return_value = {"content": [{"type": "text", "text": "docs"}], "server": "context7"}
        # `mcp_servers` json.dumps its answer, so the status has to be real data.
        mcps.status.return_value = {"connected": [], "configured": [], "presets": []}
        toolbox = mcpserver.Toolbox(workspace=FakeWorkspace(), full_access=FakeFullAccess(),
                                    mcps=mcps)
        handle = mcpserver.McpRequestHandler(toolbox)
        arguments = {
            "list_skills": {}, "read_skill": {"id": "binary-triage"}, "list_tools": {},
            "docs": {"library": "fastapi"},
            "workspace_list": {"path": "."}, "workspace_read": {"path": "a"},
            "workspace_write": {"path": "a", "content": "b"}, "run_command": {"command": "ls"},
            "mcp_servers": {},
        }
        for name in mcpserver.TOOLS_BY_NAME:
            with self.subTest(tool=name):
                answer = handle.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                        "params": {"name": name, "arguments": arguments[name]}})
                self.assertNotIn("error", answer, answer.get("error"))

    def test_a_notification_gets_no_answer(self):
        self.assertIsNone(self.handler.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_bad_messages_are_rejected_with_codes(self):
        self.assertIsNone(self.handler.handle({"jsonrpc": "2.0", "id": 1}) if False else None)
        missing = self.handler.handle({"jsonrpc": "2.0", "id": 1})
        self.assertEqual(missing["error"]["code"], -32600)
        unknown = self.call("does/not/exist")
        self.assertEqual(unknown["error"]["code"], -32601)
        bad_tool = self.call("tools/call", {"name": "nope"})
        self.assertEqual(bad_tool["error"]["code"], -32602)
        arguments = self.call("tools/call", {"name": "list_skills", "arguments": []})
        self.assertEqual(arguments["error"]["code"], -32602)

    def test_a_tool_failure_is_an_error_not_a_crash(self):
        # read_skill raises KeyError; the loop must survive and report it.
        answer = self.call("tools/call", {"name": "read_skill", "arguments": {"id": "nope"}})
        self.assertIn("unknown skill", answer["error"]["message"])
        self.assertEqual(self.call("ping")["result"], {})

    def test_optional_capabilities_are_empty_not_missing(self):
        self.assertEqual(self.call("resources/list")["result"], {"resources": []})
        self.assertEqual(self.call("prompts/list")["result"], {"prompts": []})

    def test_non_object_messages(self):
        self.assertEqual(self.handler.handle("text")["error"]["code"], -32600)


class StdioTests(unittest.TestCase):
    def test_a_full_conversation_and_a_parse_error(self):
        lines = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {"protocolVersion": "2025-06-18"}}),
            "",
            "not json",
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
        ]) + "\n"
        out = io.StringIO()
        code = mcpserver.serve_stdio(mcpserver.Toolbox(), stdin=io.StringIO(lines), stdout=out)
        self.assertEqual(code, 0)
        answers = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(len(answers), 3)          # initialize, parse error, tools/list
        self.assertIn("parse error", answers[1]["error"]["message"])
        self.assertTrue(answers[2]["result"]["tools"])

    def test_http_shaped_entry_point(self):
        status, body = mcpserver.handle_http(mcpserver.Toolbox(),
                                             {"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual((status, body["result"]), (200, {}))
        status, body = mcpserver.handle_http(
            mcpserver.Toolbox(), {"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual((status, body), (202, {}))


def make_zip(members):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for name, body in members.items():
            bundle.writestr(name, body)
    return buffer.getvalue()


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.target = Path(self.dir.name) / "tools"
        patcher = mock.patch.object(installer, "install_dir", return_value=self.target)
        patcher.start()
        self.addCleanup(patcher.stop)

    def release(self, name, blob=None, sha=None):
        blob = blob if blob is not None else b"binary"
        import hashlib
        return tunnel_install.Release(tag="v1.0", name=name, url="https://x.test/a",
                                      sha256=sha or hashlib.sha256(blob).hexdigest(),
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
    def test_a_zip_with_a_directory_is_unpacked_by_basename(self, _host):
        blob = make_zip({"jadx-1.0/bin/jadx": b"#!sh", "jadx-1.0/lib/a.jar": b"PK"})
        with self.download(blob):
            report = installer.install(tools.BY_ID["jadx"], repo_release=self.release("jadx-1.0.zip", blob))
        self.assertEqual(Path(report["path"]).read_bytes(), b"#!sh")
        self.assertEqual(report["id"], "jadx")

    @mock.patch.object(tools, "_host_system", return_value="linux")  # jadx's launcher differs on Windows
    def test_a_zip_falls_back_to_the_spec_id(self, _host):
        blob = make_zip({"bin/jadx.bat": b"x", "bin/jadx": b"right"})
        with self.download(blob):
            report = installer.install(tools.BY_ID["jadx"], repo_release=self.release("jadx-1.0.zip", blob))
        self.assertEqual(Path(report["path"]).read_bytes(), b"right")

    def test_a_zip_without_the_member_is_refused_and_leaves_nothing(self):
        blob = make_zip({"bin/other": b"x"})
        with self.download(blob):
            with self.assertRaises(installer.ToolInstallError):
                installer.install(tools.BY_ID["jadx"], repo_release=self.release("jadx-1.0.zip", blob))
        self.assertEqual(list(self.target.iterdir()) if self.target.exists() else [], [])

    def test_a_bad_zip_is_reported(self):
        with self.assertRaises(installer.ToolInstallError):
            installer._extract_zip(Path("/nonexistent/x.zip"), "jadx", Path(self.dir.name) / "o")
        broken = Path(self.dir.name) / "broken.zip"
        broken.write_bytes(b"not a zip")
        with self.assertRaises(installer.ToolInstallError):
            installer._extract_zip(broken, "jadx", Path(self.dir.name) / "o")

    def test_a_plain_binary_asset(self):
        blob = b"#!/bin/sh\n"
        with self.download(blob):
            report = installer.install(tools.BY_ID["jadx"], repo_release=self.release("jadx-1.0.bin", blob))
        self.assertEqual(Path(report["path"]).read_bytes(), blob)

    def test_a_digest_mismatch_leaves_nothing_behind(self):
        blob = b"binary"
        with self.download(blob):
            with self.assertRaises(installer.ToolInstallError):
                installer.install(tools.BY_ID["jadx"],
                                  repo_release=self.release("jadx-1.0.zip", blob, sha="0" * 64))
        self.assertFalse(self.target.exists() and any(self.target.iterdir()))

    def test_a_tool_without_an_asset_is_refused_with_advice(self):
        with self.assertRaises(installer.ToolInstallError) as caught:
            installer.install(tools.BY_ID["ghidra"])
        self.assertIn("apt", str(caught.exception))

    def test_the_plan_says_what_would_be_downloaded(self):
        plan = installer.plan(tools.BY_ID["jadx"])
        self.assertTrue(plan["downloadable"])
        self.assertEqual(plan["repo"], "skylot/jadx")
        self.assertIn("jadx", plan["asset"])
        # A Python tool has no release asset, and used to be "not downloadable"
        # with a pointer at pip. Now the bridge runs that pip itself, so the
        # plan says which package and where it goes.
        python_tool = installer.plan(tools.BY_ID["volatility3"])
        self.assertTrue(python_tool["downloadable"])
        self.assertEqual(python_tool["via"], "pip")
        self.assertEqual(python_tool["package"], "volatility3")

        # A tool with neither an asset nor a package stays refused, and names
        # the package managers it does know about.
        from dataclasses import replace

        from nerveforge.toolkit import tools as _tools
        refused = installer.plan(replace(_tools.BY_ID["ghidra"], packages={}))
        self.assertFalse(refused["downloadable"])
        self.assertIn("package manager", refused["reason"])

    def test_resolve_picks_the_asset_from_a_live_shaped_payload(self):
        payload = {"tag_name": "v1.5.7",
                   "assets": [{"name": "jadx-1.5.7.zip", "browser_download_url": "https://x/z",
                               "digest": "sha256:" + "a" * 64, "size": 10}]}
        with mock.patch.object(tunnel_install, "fetch_json", return_value=payload):
            release = installer._resolve(tools.BY_ID["jadx"])
        self.assertEqual(release.tag, "v1.5.7")
        self.assertEqual(release.name, "jadx-1.5.7.zip")

    def test_resolve_reports_a_missing_asset_and_a_missing_platform(self):
        with mock.patch.object(tunnel_install, "fetch_json",
                               return_value={"tag_name": "v1", "assets": []}):
            with self.assertRaises(tunnel_install.InstallError):
                installer._resolve(tools.BY_ID["jadx"])
        with mock.patch.object(tools, "_host_system", return_value="linux"), \
                self.assertRaises(installer.ToolInstallError):
            installer._resolve(tools.BY_ID["yara"])   # no Linux asset

    def test_a_payload_without_assets_is_reported(self):
        with mock.patch.object(tunnel_install, "fetch_json", return_value={"tag_name": "v1"}):
            with self.assertRaises(tunnel_install.InstallError):
                installer._resolve(tools.BY_ID["jadx"])

    def test_extract_dispatches_on_the_suffix(self):
        work = Path(self.dir.name)
        plain = work / "asset.bin"
        plain.write_bytes(b"raw")
        out = work / "out"
        installer.extract(plain, "ignored", out)
        self.assertEqual(out.read_bytes(), b"raw")

    def test_binary_name_uses_the_archive_member_when_given(self):
        self.assertEqual(installer.binary_name(tools.BY_ID["radare2"]), "radare2.exe")
        self.assertEqual(installer.binary_name(tools.BY_ID["adb"]), "adb")
        self.assertEqual(installer.binary_name(tools.BY_ID["jadx"]),
                         "jadx.exe" if os.name == "nt" else "jadx")

    def test_status_attaches_a_plan_to_every_row(self):
        with mock.patch.object(tools, "_host_system", return_value="linux"):
            rows = installer.status()
        self.assertEqual({row["id"] for row in rows}, set(tools.BY_ID))
        self.assertTrue(all("install_plan" in row for row in rows))


class DualEraTests(unittest.TestCase):
    """One handler that answers both a 2026-07-28 client and an older one."""

    def setUp(self):
        self.handler = mcpserver.McpRequestHandler(mcpserver.Toolbox(allow_writes=False))

    def call(self, method, params=None, message_id=1):
        return self.handler.handle({"jsonrpc": "2.0", "id": message_id,
                                    "method": method, "params": params or {}})

    def test_discover_answers_versions_capabilities_and_identity(self):
        answer = self.call("server/discover", {"_meta": {mcp.META_VERSION: mcp.PROTOCOL_VERSION}})
        result = answer["result"]
        self.assertEqual(result["resultType"], "complete")
        self.assertEqual(result["supportedVersions"], list(mcp.SUPPORTED_PROTOCOL_VERSIONS))
        self.assertIn(mcp.PROTOCOL_VERSION, result["supportedVersions"])
        self.assertIn("tools", result["capabilities"])
        self.assertEqual(result["_meta"][mcp.META_SERVER_INFO]["name"], mcpserver.SERVER_NAME)
        self.assertIn("ttlMs", result)
        self.assertIn(result["cacheScope"], ("public", "private"))

    def test_a_version_we_do_not_speak_is_an_error_that_lists_ours(self):
        answer = self.call("server/discover", {"_meta": {mcp.META_VERSION: "1900-01-01"}})
        error = answer["error"]
        self.assertEqual(error["code"], mcp.CODE_UNSUPPORTED_VERSION)
        self.assertEqual(error["data"]["requested"], "1900-01-01")
        self.assertEqual(error["data"]["supported"], list(mcp.SUPPORTED_PROTOCOL_VERSIONS))

    def test_the_handshake_still_answers_in_a_legacy_revision(self):
        answer = self.call("initialize", {"protocolVersion": "1900-01-01"})
        self.assertEqual(answer["result"]["protocolVersion"], mcp.LEGACY_PROTOCOL_VERSION)
        self.assertNotIn("resultType", answer["result"])
        self.assertIn("serverInfo", answer["result"])

    def test_tool_lists_do_not_grow_a_result_type_for_a_legacy_client(self):
        legacy = self.call("tools/list", {"_meta": {}})["result"]
        self.assertNotIn("resultType", legacy)
        self.assertTrue(legacy["tools"])

    def test_handle_http_returns_the_status_the_revision_requires(self):
        body = {"jsonrpc": "2.0", "id": 1, "method": "server/discover",
                "params": {"_meta": {mcp.META_VERSION: "1900-01-01"}}}
        # The header agrees with the body here: both name a version we do not
        # speak, so the answer must be the version error, not a mismatch.
        status, answer = mcpserver.handle_http(
            self.handler.toolbox, body,
            headers={"mcp-protocol-version": "1900-01-01"})
        self.assertEqual(status, 400)
        self.assertEqual(answer["error"]["code"], mcp.CODE_UNSUPPORTED_VERSION)

    def test_handle_http_answers_404_for_a_missing_method_only_to_modern(self):
        body = {"jsonrpc": "2.0", "id": 1, "method": "no/such/method",
                "params": {"_meta": {mcp.META_VERSION: mcp.PROTOCOL_VERSION}}}
        status, answer = mcpserver.handle_http(self.handler.toolbox, body)
        self.assertEqual(status, 404)
        self.assertEqual(answer["error"]["code"], -32601)

        legacy = {"jsonrpc": "2.0", "id": 1, "method": "no/such/method", "params": {}}
        status, _ = mcpserver.handle_http(self.handler.toolbox, legacy)
        self.assertEqual(status, 200)

    def test_a_header_that_disagrees_with_the_body_is_a_400(self):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list",
                "params": {"_meta": {mcp.META_VERSION: mcp.PROTOCOL_VERSION}}}
        status, answer = mcpserver.handle_http(
            self.handler.toolbox, body, headers={"mcp-protocol-version": "2025-06-18"})
        self.assertEqual(status, 400)
        self.assertEqual(answer["error"]["message"], "HeaderMismatch")

    def test_a_notification_is_202(self):
        status, answer = mcpserver.handle_http(
            self.handler.toolbox, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual((status, answer), (202, {}))


if __name__ == "__main__":
    unittest.main()
