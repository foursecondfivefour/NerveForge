"""MCP store and skills store review: backend defects.

* the mutation gate let the common write verbs through (`update_issue`,
  `edit_file`, `merge_pull_request`, `push_files`);
* an offline machine paid a full connect timeout on every read of /api/mcp;
* one slow launch held the service lock, so status and other connects hung;
* a catalogue placeholder (`TOKEN=""`) overrode the token in the environment;
* adding a catalogue entry twice wiped what the operator had typed into it;
* deleting a preset that was only connected stopped it and then said 404;
* a package preset could not be stored through `POST /api/mcp/config`;
* a blocked package hid a usable remote of the same registry entry;
* a downloaded skill with a shipped name was written, hidden and undeletable;
* a reinstall from the finder replaced an edited skill with no copy.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.core.errors import Conflict, NotFound  # noqa: E402
from nerveforge.http.routes import toolkit as routes  # noqa: E402
from nerveforge.toolkit import (  # noqa: E402
    catalog,
    mcp,
    mcpservice,
    registry,
    skillcatalog,
    skillrank,
    skillsource,
)


class Handler:
    def __init__(self, body=None, path="/api/x", app=None):
        self.body = {} if body is None else body
        self.path = path
        self.app = app
        self.payload = None
        self.status = None

    def read_json(self):
        return self.body

    def send_json(self, obj, status=200, extra_headers=None):
        self.payload, self.status = obj, status
        return obj


class ConfigDir(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.data = Path(self.dir.name)
        patcher = mock.patch.object(registry, "config_path",
                                    return_value=self.data / "mcp" / "servers.json")
        patcher.start()
        self.addCleanup(patcher.stop)


def fake_client():
    client = mock.MagicMock()
    client.transport.alive = True
    client.list_tools.return_value = [{"name": "decompile"}]
    client.protocol, client.era, client.server_info = "2025-06-18", "classic", {}
    client.capabilities = {}
    return client


class MutationGateTests(unittest.TestCase):
    def test_the_common_write_verbs_are_gated(self):
        for name in ("update_issue", "edit_file", "move_file", "merge_pull_request",
                     "push_files", "fork_repository", "add_issue_comment", "add-label",
                     "insert_row", "drop_table", "kill_process", "send_message",
                     "upload_file", "install_package", "commit_changes", "replace_symbol_body",
                     "modify_record", "save_file", "apply_patch", "reset_state",
                     "terminate_session"):
            with self.subTest(tool=name):
                self.assertTrue(mcpservice._looks_mutating(name))

    def test_reads_stay_one_click(self):
        for name in ("decompile", "list_functions", "get_xrefs", "search", "read_bytes",
                     "resolve-library-id", "get-library-docs", "read_wiki_contents",
                     "ask_question", "get_address_info", "list_issues"):
            with self.subTest(tool=name):
                self.assertFalse(mcpservice._looks_mutating(name))


class AlwaysOnBackoffTests(ConfigDir):
    def setUp(self):
        super().setUp()
        self.service = mcpservice.McpService(self.data)
        self.addCleanup(self.service.shutdown)

    def test_an_offline_machine_does_not_retry_on_every_read(self):
        with mock.patch.object(mcpservice.McpService, "_launch",
                               side_effect=mcp.McpError("no route to host")) as launch:
            first = self.service.ensure_always_on()
            second = self.service.ensure_always_on()
        self.assertEqual(launch.call_count, 1)
        self.assertFalse(first[0]["ok"])
        self.assertFalse(second[0]["ok"])
        self.assertIn("no route to host", second[0]["error"])
        self.assertGreater(second[0]["retry_in"], 0)

    def test_it_tries_again_once_the_wait_is_over(self):
        clock = [1000.0]
        with mock.patch.object(mcpservice.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(mcpservice.McpService, "_launch",
                                  side_effect=[mcp.McpError("offline"), fake_client()]) as launch:
            self.service.ensure_always_on()
            clock[0] += mcpservice.ALWAYS_ON_RETRY_SECONDS + 1
            rows = self.service.ensure_always_on()
        self.assertEqual(launch.call_count, 2)
        self.assertTrue(rows[0]["ok"])

    def test_an_explicit_connect_is_not_held_back(self):
        with mock.patch.object(mcpservice.McpService, "_launch",
                               side_effect=[mcp.McpError("offline"), fake_client()]):
            self.service.ensure_always_on()
            session = self.service.connect("context7")
        self.assertEqual(session.server_id, "context7")
        self.assertTrue(self.service.ensure_always_on()[0]["reused"])


class SlowLaunchTests(ConfigDir):
    def test_status_answers_while_another_server_starts(self):
        service = mcpservice.McpService(self.data)
        self.addCleanup(service.shutdown)
        started, release = threading.Event(), threading.Event()

        def slow_launch(entry):
            started.set()
            release.wait(60)
            return fake_client()

        with mock.patch.object(mcpservice.McpService, "_launch", side_effect=slow_launch):
            worker = threading.Thread(target=service.connect, args=("radare2-mcp",))
            worker.start()
            self.assertTrue(started.wait(5))
            answered = []
            probe = threading.Thread(target=lambda: answered.append(service.status()))
            probe.start()
            # Generous: status() probes every preset on PATH, which is slow on
            # Windows runners. The launch is still blocked while it waits, so
            # an answer here can only come from a status() that did not queue
            # behind it.
            probe.join(30)
            release.set()
            worker.join(10)
        self.assertTrue(answered, "status() waited for an unrelated launch")
        self.assertIn("radare2-mcp", service.sessions)

    def test_two_connects_of_one_server_start_one_child(self):
        service = mcpservice.McpService(self.data)
        self.addCleanup(service.shutdown)
        gate = threading.Event()

        def slow_launch(entry):
            gate.wait(1)
            return fake_client()

        with mock.patch.object(mcpservice.McpService, "_launch", side_effect=slow_launch) as launch:
            threads = [threading.Thread(target=service.connect, args=("radare2-mcp",))
                       for _ in range(3)]
            for thread in threads:
                thread.start()
            gate.set()
            for thread in threads:
                thread.join(5)
        self.assertEqual(launch.call_count, 1)


class PlaceholderEnvTests(ConfigDir):
    def test_an_empty_value_does_not_hide_the_real_variable(self):
        service = mcpservice.McpService(self.data)
        seen = {}

        def make_client(entry, env=None, cwd=None):
            seen["env"] = env
            return fake_client()

        entry = {"id": "x", "transport": "stdio", "command": ["x"],
                 "env": {"NF_TEST_TOKEN": "", "NF_TEST_OTHER": "set"}}
        with mock.patch.dict(os.environ, {"NF_TEST_TOKEN": "from-the-shell"}), \
                mock.patch.object(mcp, "make_client", side_effect=make_client):
            service._launch(entry)
        self.assertEqual(seen["env"]["NF_TEST_TOKEN"], "from-the-shell")
        self.assertEqual(seen["env"]["NF_TEST_OTHER"], "set")

    def test_only_placeholders_means_the_plain_environment(self):
        service = mcpservice.McpService(self.data)
        with mock.patch.object(mcp, "make_client", return_value=fake_client()) as make:
            service._launch({"id": "x", "transport": "stdio", "command": ["x"],
                             "env": {"NF_TEST_TOKEN": ""}})
        self.assertIsNone(make.call_args.kwargs["env"])


class CatalogueAddTests(ConfigDir):
    def setUp(self):
        super().setUp()
        catalog.clear_cache()
        self.addCleanup(catalog.clear_cache)
        self.entry = catalog.parse_server({
            "server": {"name": "acme/one", "version": "1.0",
                       "packages": [{"registryType": "npm", "identifier": "acme-mcp",
                                     "environmentVariables": [{"name": "ACME_TOKEN"}]}]},
            "_meta": {"io.modelcontextprotocol.registry/official": {"isLatest": True}}})

    def test_adding_twice_keeps_what_the_operator_typed(self):
        with mock.patch.object(catalog, "search", return_value=([self.entry], "")):
            routes.post_mcp_catalogue_add(Handler(body={"name": "acme/one"}), "/x")
            registry.update("acme/one", {**registry.load()["acme/one"],
                                         "env": {"ACME_TOKEN": "typed-by-hand"}})
            with self.assertRaises(Conflict):
                routes.post_mcp_catalogue_add(Handler(body={"name": "acme/one"}), "/x")
        self.assertEqual(registry.load()["acme/one"]["env"], {"ACME_TOKEN": "typed-by-hand"})


class DeleteRouteTests(ConfigDir):
    def test_an_id_that_is_not_stored_is_left_alone(self):
        service = mock.MagicMock()
        handler = Handler(path="/api/mcp/delete?id=context7", app=mock.MagicMock(mcp=service))
        with self.assertRaises(NotFound):
            routes.delete_mcp_server(handler, "/api/mcp/delete")
        service.disconnect.assert_not_called()

    def test_a_stored_id_is_stopped_and_removed(self):
        registry.upsert(registry.from_spec({"id": "mine", "command": ["x"]}))
        service = mock.MagicMock()
        service.disconnect.return_value = True
        handler = Handler(path="/api/mcp/delete?id=mine", app=mock.MagicMock(mcp=service))
        routes.delete_mcp_server(handler, "/api/mcp/delete")
        service.disconnect.assert_called_once_with("mine")
        self.assertNotIn("mine", registry.load())


class PackagePresetConfigTests(ConfigDir):
    def test_a_package_preset_can_be_stored(self):
        found = registry.preset_for("serena-mcp")
        self.assertTrue(found["command"])
        self.assertEqual(found["command"][1:3], ["-m", "serena"])
        handler = Handler(body={"preset": "serena-mcp"})
        routes.post_mcp_config(handler, "/api/mcp/config")
        self.assertEqual(handler.status, 201)
        self.assertEqual(registry.load()["serena-mcp"]["command"], found["command"])


class CatalogueParseTests(unittest.TestCase):
    def record(self, packages, remotes):
        return {"server": {"name": "acme/both", "version": "1",
                           "packages": packages, "remotes": remotes},
                "_meta": {"io.modelcontextprotocol.registry/official": {"isLatest": True}}}

    def test_a_usable_remote_wins_over_a_package_that_cannot_run(self):
        entry = catalog.parse_server(self.record(
            [{"registryType": "npm", "identifier": "acme", "transport": "streamable-http"}],
            [{"type": "streamable-http", "url": "https://mcp.acme.example/mcp"}]))
        self.assertTrue(entry.startable)
        self.assertEqual(entry.transport, "http")
        self.assertEqual(entry.url, "https://mcp.acme.example/mcp")

    def test_a_runnable_package_still_comes_first(self):
        entry = catalog.parse_server(self.record(
            [{"registryType": "npm", "identifier": "acme"}],
            [{"type": "streamable-http", "url": "https://mcp.acme.example/mcp"}]))
        self.assertEqual(entry.transport, "stdio")
        self.assertTrue(entry.startable)

    def test_with_no_usable_remote_the_package_reason_is_kept(self):
        entry = catalog.parse_server(self.record(
            [{"registryType": "npm", "identifier": "acme", "transport": "sse"}],
            [{"type": "streamable-http", "url": "http://remote.example/mcp"}]))
        self.assertFalse(entry.startable)
        self.assertIn("sse", entry.blocked_by)


SHIPPED = next(iter(skillcatalog.BY_ID))


def skill_text(name):
    return f"---\nname: {name}\ndescription: What it does.\n---\n\nProcedure.\n"


class SkillStoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name) / "skills"
        for name, target in (("downloaded_dir", skillcatalog), ("skills_dir", skillsource)):
            patcher = mock.patch.object(target, name, return_value=self.root)
            patcher.start()
            self.addCleanup(patcher.stop)

    def candidate(self, name):
        return skillrank.Candidate(repository="owner/repo", path=f"skills/{name}/SKILL.md",
                                   repo_stars=900, author_stars=300, author_repos=10,
                                   pushed_at="2026-11-01T00:00:00Z")

    def test_a_shipped_name_is_refused_before_anything_is_written(self):
        with self.assertRaises(skillsource.SkillSourceError) as caught:
            skillsource.install(self.candidate(SHIPPED), skill_text(SHIPPED))
        self.assertIn("ships with NerveForge", str(caught.exception))
        self.assertFalse((self.root / SHIPPED).exists())

    def test_a_leftover_folder_with_a_shipped_name_can_be_removed(self):
        folder = self.root / SHIPPED
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(skill_text(SHIPPED), encoding="utf-8")
        rows = skillsource.installed()
        self.assertTrue(rows[0]["shadowed"])
        self.assertTrue(skillsource.remove(SHIPPED))
        self.assertFalse(folder.exists())
        # The shipped skill itself is untouched: it lives in the package.
        self.assertTrue(skillcatalog.skill_path(skillcatalog.BY_ID[SHIPPED]).is_file())

    def test_a_reinstall_keeps_the_edited_copy(self):
        skillsource.install(self.candidate("example"), skill_text("example"))
        target = self.root / "example" / "SKILL.md"
        target.write_text(skill_text("example") + "\nMy own notes.\n", encoding="utf-8")
        skillsource.install(self.candidate("example"), skill_text("example"))
        backup = self.root / "example" / "SKILL.md.bak"
        self.assertTrue(backup.is_file())
        self.assertIn("My own notes.", backup.read_text(encoding="utf-8"))
        self.assertNotIn("My own notes.", target.read_text(encoding="utf-8"))

    def test_an_identical_reinstall_leaves_no_backup(self):
        skillsource.install(self.candidate("example"), skill_text("example"))
        skillsource.install(self.candidate("example"), skill_text("example"))
        self.assertFalse((self.root / "example" / "SKILL.md.bak").exists())

    def test_the_finder_marks_a_shipped_name(self):
        handler = Handler(path=f"/api/skills/sources?q={SHIPPED}")
        candidate = self.candidate(SHIPPED)
        with mock.patch.object(skillsource, "discover", return_value=([candidate], "")), \
                mock.patch.object(skillsource, "read_texts", return_value=({}, "")):
            routes.get_skills_sources(handler, "/api/skills/sources")
        row = handler.payload["candidates"][0]
        self.assertTrue(row["shipped"])
        self.assertFalse(row["installed"])


STATIC = ROOT / "src" / "nerveforge" / "static" / "ui"
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "node is needed to run the panel modules")
class StoreFrontendLogicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        done = subprocess.run([NODE, str(ROOT / "tests" / "panel_harness.mjs"), str(ROOT)],
                              capture_output=True, text=True, timeout=60)
        if done.returncode != 0:
            raise AssertionError(done.stderr or done.stdout)
        cls.results = json.loads(done.stdout.strip().splitlines()[-1])

    def test_removing_or_rolling_back_closes_that_servers_tools(self):
        mcp_state = self.results["storeMcp"]
        self.assertEqual(mcp_state["afterDelete"], {"open": None, "tools": 0})
        self.assertEqual(mcp_state["otherKept"], "other")
        self.assertIsNone(mcp_state["afterRollback"])

    def test_the_finder_follows_install_and_remove(self):
        skills = self.results["storeSkills"]
        self.assertEqual(skills["installed"], [True, True, False])
        self.assertEqual(skills["afterRemove"], [False, False, False])
        self.assertEqual(skills["checks"], ["other"])
        self.assertIsNone(skills["openSkill"])


class StoreFrontendSourceTests(unittest.TestCase):
    def read(self, name):
        return (STATIC / name).read_text(encoding="utf-8")

    def test_only_a_gated_tool_asks_for_approval(self):
        source = self.read("views/mcp.js")
        self.assertIn("error.status === 409 && /changes state/i.test(error.message)", source)
        self.assertNotIn("error.status === 409 ||", source)

    def test_a_stored_catalogue_entry_is_not_offered_again(self):
        source = self.read("views/mcp.js")
        block = source.split("function paintCatalogue", 1)[1].split("async function searchCatalogue", 1)[0]
        self.assertIn("stored.has(row.name)", block)
        self.assertIn("touches(changed, ['mcp', 'mcpCatalogue', 'mcpCatalogueError'])", source)

    def test_a_schema_that_is_not_an_object_does_not_break_the_skeleton(self):
        block = self.read("views/mcp.js").split("function skeleton", 1)[1][:500]
        self.assertIn("typeof raw === 'object'", block)

    def test_shipped_and_shadowed_skills_are_explained(self):
        source = self.read("views/skills.js")
        self.assertIn("!row.shipped", source)
        self.assertIn("skills.findShipped", source)
        self.assertIn("skills.dlShadowed", source)
        i18n = self.read("core/i18n.js")
        for key in ("skills.findShipped", "skills.dlShadowed"):
            self.assertEqual(i18n.count(f"'{key}'"), 2, key)


class RefusedUploadDrainTests(unittest.TestCase):
    """Windows CI: a 400 sent before the body was read arrived as a reset."""

    def handler(self, length, body):
        import io
        handler = mock.MagicMock()
        handler.headers = {"Content-Length": str(length)}
        handler.rfile = io.BytesIO(body)
        handler.upload_body_started = False
        return handler

    def test_a_small_unread_body_is_read_before_the_refusal(self):
        from nerveforge.http.routes import public_upload
        handler = self.handler(5, b"hello")
        public_upload.discard_unread_body(handler)
        self.assertEqual(handler.rfile.tell(), 5)

    def test_a_large_declared_body_is_not_read(self):
        from nerveforge.http.routes import public_upload
        handler = self.handler(6 * 1024 ** 3, b"x" * 10)
        public_upload.discard_unread_body(handler)
        self.assertEqual(handler.rfile.tell(), 0)

    def test_a_body_already_being_read_is_left_alone(self):
        from nerveforge.http.routes import public_upload
        handler = self.handler(5, b"hello")
        handler.upload_body_started = True
        public_upload.discard_unread_body(handler)
        self.assertEqual(handler.rfile.tell(), 0)

    def test_the_stream_route_drains_on_a_refused_name(self):
        from nerveforge.http.routes import public_upload
        handler = self.handler(1, b"x")
        handler.path = "/api/public/archive?filename=run.exe"
        handler.headers = {"Content-Length": "1", "Content-Type": "application/octet-stream"}
        with mock.patch.object(public_upload, "filename_from_headers", return_value="run.exe"), \
                mock.patch.object(public_upload, "wants_legacy_json", return_value=False):
            public_upload.post_stream(handler, "/api/public/archive")
        self.assertEqual(handler.rfile.tell(), 1)
        self.assertEqual(handler.send_public_json.call_args[0][1], 400)


if __name__ == "__main__":
    unittest.main()
