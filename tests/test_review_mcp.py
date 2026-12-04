"""Review stage 6 (toolkit MCP): client, service, server half and registry."""
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.service.state import ReceiverState  # noqa: E402
from nerveforge.services import full_access as full_access_module  # noqa: E402
from nerveforge.services import workspace as workspace_module  # noqa: E402
from nerveforge.services.full_access import FullAccessService  # noqa: E402
from nerveforge.services.phrase import PhraseStore  # noqa: E402
from nerveforge.services.workspace import WorkspaceService  # noqa: E402
from nerveforge.toolkit import mcp, mcpserver, mcpservice, registry  # noqa: E402


def call_tool(box, name, arguments):
    answer = mcpserver.McpRequestHandler(box).handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": name, "arguments": arguments}})
    if "error" in answer:
        raise AssertionError(answer["error"])
    return json.loads(answer["result"]["content"][0]["text"])


class ToolboxAgainstTheRealServicesTests(unittest.TestCase):
    """The MCP tools must work with the services the receiver actually passes."""

    def setUp(self):
        self.state = ReceiverState()
        self.state.yolo_enabled = True

    def test_workspace_tools_go_through_the_workspace_service(self):
        service = WorkspaceService(self.state)
        box = mcpserver.Toolbox(workspace=service)
        ws = workspace_module.ws
        with mock.patch.object(ws, "list_files", return_value={"entries": ["a.txt"]}), \
             mock.patch.object(ws, "read_file", return_value={"content": "hi"}), \
             mock.patch.object(ws, "write_file", return_value={"bytes": 1}) as write:
            self.assertEqual(call_tool(box, "workspace_list", {"path": "."})["result"],
                             {"entries": ["a.txt"]})
            self.assertEqual(call_tool(box, "workspace_read", {"path": "a.txt"})["result"],
                             {"content": "hi"})
            self.assertTrue(call_tool(box, "workspace_write",
                                      {"path": "a.txt", "content": "x"})["ok"])
        write.assert_called_once_with("a.txt", "x")

    def test_the_workspace_gate_still_applies(self):
        self.state.yolo_enabled = False
        box = mcpserver.Toolbox(workspace=WorkspaceService(self.state))
        answer = mcpserver.McpRequestHandler(box).handle(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "workspace_list", "arguments": {"path": "."}}})
        self.assertIn("YOLO", answer["error"]["message"])

    def test_run_command_queues_and_returns_the_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.state.executor = ThreadPoolExecutor(max_workers=1)
            self.addCleanup(self.state.executor.shutdown)
            service = FullAccessService(self.state, PhraseStore(Path(tmp)))
            self.state.arm_uzhas(True, 600)
            self.addCleanup(self.state.disarm_uzhas_locked)
            box = mcpserver.Toolbox(full_access=service)
            done = {"status": "done", "return_code": 0, "output": "hello"}
            with mock.patch.object(full_access_module.uzhas, "run", return_value=done) as run:
                result = call_tool(box, "run_command", {"command": "echo hello", "shell": "sh",
                                                        "timeout_seconds": 5})
        self.assertEqual((result["status"], result["output"]), ("done", "hello"))
        self.assertEqual(run.call_args.args[:2], ("echo hello", 5))

    def test_run_command_refuses_a_bad_timeout(self):
        box = mcpserver.Toolbox(full_access=mock.MagicMock())
        for bad in (0, 121, "5", True, 1.5):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                box.run_command("ls", timeout_seconds=bad)


class HttpOriginTests(unittest.TestCase):
    allowed = {"127.0.0.1", "localhost", "::1"}

    def refusal(self, **headers):
        base = {"Host": "127.0.0.1:8765", "Content-Type": "application/json"}
        base.update(headers)
        return mcpserver.request_refusal({k: v for k, v in base.items() if v is not None},
                                         self.allowed)

    def test_a_cross_site_page_is_refused(self):
        self.assertEqual(self.refusal(Origin="https://evil.example"), "Origin")
        self.assertEqual(self.refusal(Origin="null"), "Origin")
        self.assertEqual(self.refusal(**{"Content-Type": "text/plain"}), "content type")
        self.assertEqual(self.refusal(Host="evil.example"), "Host")

    def test_local_callers_are_accepted(self):
        self.assertIsNone(self.refusal())
        self.assertIsNone(self.refusal(Origin="http://localhost:3000"))
        self.assertIsNone(self.refusal(**{"Content-Type": "application/json; charset=utf-8"}))
        self.assertIsNone(self.refusal(Host="[::1]:8765"))

    def test_a_real_server_refuses_a_simple_cross_site_post(self):
        bound = {}
        ready = threading.Event()

        def on_ready(host, port):
            bound["port"] = port
            ready.set()

        threading.Thread(target=mcpserver.serve_http,
                         args=(mcpserver.Toolbox(), "127.0.0.1", 0),
                         kwargs={"ready": on_ready}, daemon=True).start()
        self.assertTrue(ready.wait(5))
        self.assertNotEqual(bound["port"], 0)
        url = f"http://127.0.0.1:{bound['port']}/mcp"
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode()

        def post(headers):
            request = urllib.request.Request(url, data=body, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(request, timeout=5) as response:
                    return response.status
            except urllib.error.HTTPError as exc:
                return exc.code

        self.assertEqual(post({"Content-Type": "text/plain"}), 415)
        self.assertEqual(post({"Content-Type": "application/json",
                               "Origin": "https://evil.example"}), 403)
        self.assertEqual(post({"Content-Type": "application/json"}), 200)


class LaunchEnvironmentTests(unittest.TestCase):
    def test_env_and_cwd_reach_the_server_process(self):
        service = mcpservice.McpService(Path(tempfile.gettempdir()), audit=mock.MagicMock())
        entry = {"id": "x", "transport": "stdio", "command": ["srv"],
                 "env": {"API_KEY": "k"}, "cwd": "/work"}
        with mock.patch.object(mcp, "make_client") as make:
            service._launch(entry)
        env = make.call_args.kwargs["env"]
        self.assertEqual(env["API_KEY"], "k")
        self.assertEqual(env.get("PATH"), os.environ.get("PATH"))
        self.assertEqual(make.call_args.kwargs["cwd"], "/work")

    def test_no_env_means_the_inherited_environment(self):
        service = mcpservice.McpService(Path(tempfile.gettempdir()), audit=mock.MagicMock())
        with mock.patch.object(mcp, "make_client") as make:
            service._launch({"id": "x", "transport": "stdio", "command": ["srv"]})
        self.assertIsNone(make.call_args.kwargs["env"])
        self.assertIsNone(make.call_args.kwargs["cwd"])


class RedactionTests(unittest.TestCase):
    def test_secrets_inside_lists_are_redacted(self):
        clean = mcpservice._redact({"items": [{"token": "s3cret", "name": "a"}, "plain"],
                                    "nested": [[{"password": "p"}]]})
        self.assertEqual(clean["items"], [{"token": "***", "name": "a"}, "plain"])
        self.assertEqual(clean["nested"], [[{"password": "***"}]])
        self.assertNotIn("s3cret", json.dumps(clean))


class RegistryFileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name) / "mcp" / "servers.json"
        patcher = mock.patch.object(registry, "config_path", return_value=self.config)
        patcher.start()
        self.addCleanup(patcher.stop)

    def entry(self, server_id):
        return registry.from_spec({"id": server_id, "command": ["srv"]})

    def test_concurrent_writes_do_not_lose_entries(self):
        real_load = registry.load

        def slow_load():
            data = real_load()
            threading.Event().wait(0.01)   # widen the read-modify-write window
            return data

        with mock.patch.object(registry, "load", side_effect=slow_load):
            threads = [threading.Thread(target=registry.upsert, args=(self.entry(f"s{i}"),))
                       for i in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(sorted(registry.load()), [f"s{i}" for i in range(8)])

    @unittest.skipIf(os.name == "nt", "POSIX permission bits")
    def test_files_with_secrets_are_never_wider_than_0600(self):
        modes = []
        real = os.replace

        def spy(src, dst):
            modes.append(stat.S_IMODE(os.stat(src).st_mode))
            return real(src, dst)

        entry = registry.from_spec({"id": "a", "transport": "http", "url": "https://x/mcp",
                                    "headers": {"Authorization": "Bearer t"}})
        with mock.patch("os.replace", side_effect=spy):
            registry.upsert(entry)
            registry.update("a", {"transport": "http", "url": "https://y/mcp"})
        self.assertTrue(modes)
        self.assertEqual(set(modes), {0o600})
        self.assertEqual(stat.S_IMODE(registry.backup_path("a").stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
