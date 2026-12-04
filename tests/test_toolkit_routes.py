"""The toolbox HTTP surface and its command line.

Two properties matter more than the individual answers: a GET never starts a
process or reaches the network, and every body carries a status code the panel
can branch on (400 for shape, 404 for unknown, 409 for "the server said no").
"""
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.core.errors import BadRequest, Conflict, NotFound, TooManyRequests  # noqa: E402
from nerveforge.http.routes import toolkit as routes  # noqa: E402
from nerveforge.toolkit import (  # noqa: E402
    catalog,  # noqa: E402
    cli,  # noqa: E402
    installer,
    mcpserver,
    mcpservice,
    registry,
    skillcatalog,
    skilldoc,
    skillrank,
    skillsource,
)


class FakeHandler:
    def __init__(self, body=None, path="/api/x", app=None):
        self.body = {} if body is None else body
        self.path = path
        self.status = None
        self.payload = None
        self._app = app

    @property
    def app(self):
        return self._app

    def read_json(self):
        return self.body

    def send_json(self, obj, status=200, extra_headers=None):
        self.status = status
        self.payload = obj
        return obj

    def send_bytes(self, data, content_type, status=200, extra_headers=None):
        # The skill export answers Markdown, so the double has to carry bytes
        # and a content type the way the real handler does.
        self.status = status
        self.raw = data
        self.content_type = content_type
        self.payload = data.decode("utf-8") if isinstance(data, bytes) else data
        return self.payload


class FakeService:
    def __init__(self):
        self.calls = []
        self.opened = []

    def always_on(self):
        return ["context7"]

    def ensure_always_on(self):
        self.opened.append("context7")
        return [{"id": "context7", "ok": True, "reused": False}]

    def status(self):
        return {"always_on": self.always_on(), "connected": [], "configured": [],
                "presets": [], "total_tools": 0}

    def docs(self, server_id="context7"):
        if server_id == "bad":
            raise mcpservice.McpServiceError("tools/list failed")
        return [{"name": "resolve-library-id"}, {"name": "get-library-docs"}]

    def connect(self, server_id, force=False):
        if server_id == "bad":
            raise mcpservice.McpServiceError("cannot reach it")
        session = mock.MagicMock()
        session.info.return_value = {"id": server_id, "connected": True, "tool_count": 2}
        return session

    def disconnect(self, server_id):
        return server_id == "ok"

    def tools(self, server_id, refresh=False):
        if server_id == "bad":
            raise mcpservice.McpServiceError("tools/list failed")
        return [{"name": "decompile"}]

    def call(self, server_id, tool, arguments, *, timeout=60, allow_mutating=False):
        self.calls.append((server_id, tool, arguments, float(timeout)))
        if tool == "rename" and not allow_mutating:
            # The real service refuses before it reaches the server; a double
            # that ignores the flag would test nothing.
            raise mcpservice.McpServiceError("rename changes state; pass allow_mutating")
        if tool == "slow":
            raise mcpservice.McpServiceError("no answer within 1s from x")
        if tool == "broken":
            raise mcpservice.McpServiceError("the server said no")
        if tool == "missing":
            raise mcpservice.McpServiceError(f"unknown MCP server: {server_id}")
        if tool == "offline":
            raise mcpservice.McpServiceError(f"cannot connect to {server_id}: no route")
        return {"text": "done", "server": server_id, "tool": tool}


def app_with(service=None):
    app = mock.MagicMock()
    app.mcp = service if service is not None else FakeService()
    return app


class SkillRouteWiringTests(unittest.TestCase):
    """The real route table, because a mocked one would have hidden the bug.

    `skills_one` is registered with the prefix `/api/skills/`, and a prefix
    cannot say where a path ends: before the router learned to prefer the more
    specific rule, `/api/skills/bundle` was answered by the handler for one
    skill, with `bundle` as its id.
    """

    def table(self):
        from nerveforge.http.app import build_routes_only

        return build_routes_only()

    def test_each_skill_path_reaches_its_own_handler(self):
        table = self.table()
        expected = {
            "/api/skills": "skills",
            "/api/skills/binary-triage": "skills_one",
            "/api/skills/binary-triage/SKILL.md": "skills_document",
            "/api/skills/binary-triage/skill.md": "skills_document",
            "/api/skills/bundle": "skills_bundle",
            "/api/skills/binary-triage/validate": "skills_validate",
        }
        for path, name in expected.items():
            with self.subTest(path=path):
                route = table.resolve(path, "GET")
                self.assertIsNotNone(route, path)
                self.assertEqual(route.name, name)

    def test_a_path_that_only_looks_like_a_skill_does_not_resolve_to_one(self):
        table = self.table()
        for path in ("/api/skills/a/b/SKILL.md", "/api/skills/a/b/c"):
            with self.subTest(path=path):
                # It falls through to `skills_one`, which refuses an id with a
                # slash in it: the route says "some skill", the handler says
                # "not this one".
                route = table.resolve(path, "GET")
                self.assertEqual(route.name, "skills_one", path)
                with self.assertRaises(NotFound):
                    routes.get_skill(FakeHandler(app=app_with(), path=path), path)

    def test_a_skill_document_route_never_matches_two_segments(self):
        self.assertIsNone(routes.SKILL_DOC_RE.match("/api/skills/a/b/SKILL.md"))
        self.assertIsNone(routes.SKILL_VALIDATE_RE.match("/api/skills/a/b/validate"))
        self.assertIsNotNone(routes.SKILL_DOC_RE.match("/api/skills/a/SKILL.md"))

    def test_check_and_update_are_their_own_two_routes(self):
        """GET checks, POST updates; neither is answered by removal or by skills_one."""
        table = self.table()
        expected = {
            ("/api/skills/downloaded/malware-triage/check-updates", "GET"):
                "skills_check_updates",
            ("/api/skills/downloaded/malware-triage/update", "POST"): "skills_update",
            ("/api/skills/downloaded", "GET"): "skills_downloaded",
            ("/api/skills/downloaded/malware-triage", "DELETE"):
                "skills_downloaded_remove",
        }
        for (path, method), name in expected.items():
            with self.subTest(path=path, method=method):
                route = table.resolve(path, method)
                self.assertIsNotNone(route, path)
                self.assertEqual(route.name, name)

    def test_a_name_that_is_not_a_skill_name_does_not_reach_the_route(self):
        table = self.table()
        for name in ("Bad Name", "a_b", "A" * 80):
            path = f"/api/skills/downloaded/{name}/update"
            with self.subTest(name=name):
                route = table.resolve(path, "POST")
                self.assertTrue(route is None or route.name != "skills_update")


class SkillUpdateRouteTests(unittest.TestCase):
    """The two routes end to end, with GitHub mocked and a real skills folder."""

    VALID = "---\nname: example\ndescription: What it does.\n---\n\nProcedure.\n"
    NEWER = "---\nname: example\ndescription: What it does.\n---\n\nBetter.\n"

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name) / "skills"
        for target in (skillsource, skillcatalog):
            patcher = mock.patch.object(target, "skills_dir" if target is skillsource
                                        else "downloaded_dir", return_value=self.root)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.item = skillrank.Candidate(repository="someone/thing",
                                        path="skills/example/SKILL.md",
                                        repo_stars=500, author_stars=200,
                                        pushed_at="2026-11-20T00:00:00Z")
        skillsource.install(self.item, self.VALID)

    def get(self, name="example"):
        handler = FakeHandler(app=app_with())
        routes.get_skills_check_updates(
            handler, f"/api/skills/downloaded/{name}/check-updates")
        return handler

    def post(self, name="example"):
        handler = FakeHandler(app=app_with())
        routes.post_skills_update(handler, f"/api/skills/downloaded/{name}/update")
        return handler

    def test_a_check_answers_the_state_and_the_two_hashes(self):
        with mock.patch.object(skillsource, "fetch_document", return_value=self.NEWER):
            handler = self.get()
        self.assertEqual(handler.status, 200)
        self.assertEqual(handler.payload["state"], "update")
        self.assertEqual(len(handler.payload["local"]), 16)
        self.assertNotEqual(handler.payload["local"], handler.payload["remote"])

    def test_an_update_answers_the_new_skill_and_its_text(self):
        with mock.patch.object(skillsource, "fetch_document", return_value=self.NEWER):
            handler = self.post()
        self.assertEqual(handler.status, 200)
        self.assertTrue(handler.payload["changed"])
        self.assertEqual(handler.payload["id"], "example")
        self.assertIn("skill", handler.payload)

    def test_checking_a_skill_that_is_not_installed_is_a_404(self):
        with self.assertRaises(NotFound):
            self.get("nothing-here")

    def test_an_update_that_cannot_be_done_is_a_400_with_the_reason(self):
        with mock.patch.object(skillsource, "fetch_document",
                               side_effect=skillsource.SkillSourceError("rate limited")):
            with self.assertRaises(BadRequest) as caught:
                self.post()
        self.assertIn("rate limited", str(caught.exception))

    def test_a_body_never_decides_what_gets_installed(self):
        """The route reads GitHub, not the request.

        A body that names a different file is ignored: what is written comes
        from the source recorded when the skill was installed, so a caller
        cannot point an update at a file of its choosing.
        """
        handler = FakeHandler(app=app_with(), body={"path": "evil/SKILL.md",
                                                    "content": "---\nname: example\n---\n"})
        with mock.patch.object(skillsource, "fetch_document",
                               return_value=self.NEWER) as fetch:
            routes.post_skills_update(
                handler, "/api/skills/downloaded/example/update")
        self.assertEqual(fetch.call_count, 1)
        asked = fetch.call_args[0][0]
        self.assertEqual(asked.path, "skills/example/SKILL.md")
        self.assertIn("Better", (self.root / "example" / "SKILL.md").read_text(encoding="utf-8"))


class SkillDocumentTests(unittest.TestCase):
    """The portable `SKILL.md`: what another agent client would actually read."""

    def test_the_document_route_answers_markdown(self):
        handler = FakeHandler(app=app_with(), path="/api/skills/binary-triage/SKILL.md")
        routes.get_skill_document(handler, handler.path)
        self.assertEqual(handler.content_type, "text/markdown; charset=utf-8")
        self.assertTrue(handler.payload.startswith("---\nname: binary-triage\n"))
        self.assertIn("  version: ", handler.payload)

    def test_both_spellings_of_the_suffix_work(self):
        for suffix in ("SKILL.md", "skill.md"):
            with self.subTest(suffix=suffix):
                path = f"/api/skills/yara-authoring/{suffix}"
                handler = FakeHandler(app=app_with(), path=path)
                routes.get_skill_document(handler, path)
                self.assertIn("name: yara-authoring", handler.payload)

    def test_an_unknown_skill_is_a_404(self):
        for path in ("/api/skills/nope/SKILL.md", "/api/skills/a/b/SKILL.md",
                     "/api/skills//SKILL.md"):
            with self.subTest(path=path):
                with self.assertRaises(NotFound):
                    routes.get_skill_document(FakeHandler(app=app_with(), path=path), path)

    def test_the_bundle_carries_every_skill_once(self):
        handler = FakeHandler(app=app_with())
        routes.get_skills_bundle(handler, "/api/skills/bundle")
        rows = handler.payload["skills"]
        self.assertEqual(len(rows), 12)
        self.assertEqual(len({row["id"] for row in rows}), 12)
        for row in rows:
            self.assertTrue(row["path"].endswith("/SKILL.md"))
            self.assertTrue(row["content"].startswith("---\nname: "))

    def test_validation_names_the_problem_or_says_it_is_fine(self):
        ok = FakeHandler(app=app_with(), path="/api/skills/binary-triage/validate")
        routes.get_skill_validate(ok, ok.path)
        self.assertTrue(ok.payload["valid"])
        self.assertEqual(ok.payload["problems"], [])
        with self.assertRaises(NotFound):
            routes.get_skill_validate(FakeHandler(app=app_with(), path="/api/skills/x/validate"),
                                      "/api/skills/x/validate")

    def test_a_skill_body_does_not_repeat_its_metadata(self):
        handler = FakeHandler(app=app_with(), path="/api/skills/binary-triage")
        routes.get_skill(handler, handler.path)
        self.assertFalse(handler.payload["body"].lstrip().startswith("---"))
        self.assertEqual(handler.payload["name"], "binary-triage")


class SkillsRouteTests(unittest.TestCase):
    def test_the_catalogue_and_one_skill(self):
        handler = FakeHandler(app=app_with())
        routes.get_skills(handler, "/api/skills")
        self.assertEqual(len(handler.payload["skills"]), 12)
        self.assertIn("by_state", handler.payload["summary"])

        routes.get_skill(FakeHandler(path="/api/skills/binary-triage"), "/api/skills/binary-triage")
        one = FakeHandler(path="/api/skills/binary-triage")
        routes.get_skill(one, "/api/skills/binary-triage")
        self.assertEqual(one.payload["id"], "binary-triage")
        self.assertIn("# Binary triage", one.payload["body"])

    def test_an_unknown_skill_is_a_404(self):
        with self.assertRaises(NotFound):
            routes.get_skill(FakeHandler(), "/api/skills/nope")
        with self.assertRaises(NotFound):
            routes.get_skill(FakeHandler(), "/api/skills/")
        with self.assertRaises(NotFound):
            routes.get_skill(FakeHandler(), "/api/skills/a/b")

    def test_filters_come_from_the_query_string_on_the_handler(self):
        handler = FakeHandler(path="/api/skills?state=ready&q=triage")
        routes.get_skills(handler, "/api/skills")
        self.assertEqual([row["id"] for row in handler.payload["skills"]], ["binary-triage"])

    def test_tools_filter_and_search(self):
        handler = FakeHandler(path="/api/tools?category=forensics")
        routes.get_tools(handler, "/api/tools")
        self.assertTrue(all(row["category"] == "forensics" for row in handler.payload["tools"]))
        search = FakeHandler(path="/api/tools?q=yara")
        routes.get_tools(search, "/api/tools")
        self.assertEqual([row["id"] for row in search.payload["tools"]], ["yara"])


class ToolInstallRouteTests(unittest.TestCase):
    def test_an_unknown_tool_is_a_404_and_a_bad_body_a_400(self):
        with self.assertRaises(NotFound):
            routes.post_tool_install(FakeHandler({"id": "nope"}), "/api/tools/install")
        with self.assertRaises(BadRequest):
            routes.post_tool_install(FakeHandler({"nope": 1}), "/api/tools/install")
        with self.assertRaises(NotFound):
            routes.post_tool_install(FakeHandler({}), "/api/tools/install")

    def test_a_python_package_is_refused_with_advice(self):
        with self.assertRaises(BadRequest) as caught:
            routes.post_tool_install(FakeHandler({"id": "volatility3"}), "/api/tools/install")
        self.assertIn("pip", str(caught.exception))

    def test_a_successful_install_is_a_201(self):
        report = {"ok": True, "id": "jadx", "path": "/data/tools/jadx", "version": "v1"}
        handler = FakeHandler({"id": "jadx"})
        with mock.patch.object(installer, "install", return_value=report):
            routes.post_tool_install(handler, "/api/tools/install")
        self.assertEqual((handler.status, handler.payload), (201, report))

    def test_a_failed_install_is_a_409(self):
        with mock.patch.object(installer, "install",
                               side_effect=installer.ToolInstallError("SHA-256 mismatch")):
            with self.assertRaises(Conflict) as caught:
                routes.post_tool_install(FakeHandler({"id": "jadx"}), "/api/tools/install")
        self.assertIn("SHA-256", str(caught.exception))

    def test_the_plan_is_readable_per_tool(self):
        handler = FakeHandler(path="/api/tools/plan?id=jadx")
        routes.get_tool_plan(handler, "/api/tools/plan")
        self.assertTrue(handler.payload["downloadable"])
        with self.assertRaises(NotFound):
            routes.get_tool_plan(FakeHandler(path="/api/tools/plan?id=nope"), "/api/tools/plan")


class McpRouteTests(unittest.TestCase):
    def test_status_and_presets(self):
        status = FakeHandler(app=app_with())
        routes.get_mcp(status, "/api/mcp")
        self.assertIn("connected", status.payload)
        presets = FakeHandler()
        routes.get_presets(presets, "/api/mcp/presets")
        self.assertTrue(presets.payload["presets"])

    def test_reading_status_opens_the_always_on_server(self):
        app = app_with()
        status = FakeHandler(app=app)
        routes.get_mcp(status, "/api/mcp")
        self.assertEqual(app.mcp.opened, ["context7"])
        self.assertEqual(status.payload["always_on"], ["context7"])

    def test_the_docs_route_lists_tools_and_connects(self):
        app = app_with()
        handler = FakeHandler(app=app)
        routes.get_mcp_docs(handler, "/api/mcp/docs")
        self.assertEqual(handler.payload["id"], "context7")
        self.assertEqual(app.mcp.opened, ["context7"])
        self.assertIn("/api/mcp/call", handler.payload["usage"])

    def test_a_docs_call_passes_the_arguments_through(self):
        app = app_with()
        handler = FakeHandler({"id": "context7", "tool": "get-library-docs",
                               "arguments": {"libraryName": "fastapi"}}, app=app)
        routes.post_mcp_docs_call(handler, "/api/mcp/docs/call")
        self.assertEqual(app.mcp.calls[-1], ("context7", "get-library-docs",
                                             {"libraryName": "fastapi"}, 60.0))

    def test_a_docs_call_requires_a_tool_and_a_build_without_the_service(self):
        app = app_with()
        with self.assertRaises(BadRequest):
            routes.post_mcp_docs_call(FakeHandler({"id": "context7"}, app=app),
                                      "/api/mcp/docs/call")
        with self.assertRaises(BadRequest):
            routes.post_mcp_docs_call(FakeHandler({"id": "x", "tool": "t",
                                                   "arguments": []}, app=app),
                                      "/api/mcp/docs/call")

    def test_a_build_without_the_service_answers_400(self):
        app = mock.MagicMock()
        app.mcp = None
        with self.assertRaises(BadRequest):
            routes.get_mcp(FakeHandler(app=app), "/api/mcp")

    def test_connect_and_disconnect(self):
        service = FakeService()
        handler = FakeHandler({"id": "ok"}, app=app_with(service))
        routes.post_mcp_connect(handler, "/api/mcp/connect")
        self.assertEqual(handler.status, 201)
        with self.assertRaises(Conflict):
            routes.post_mcp_connect(FakeHandler({"id": "bad"}, app=app_with(service)),
                                    "/api/mcp/connect")
        with self.assertRaises(BadRequest):
            routes.post_mcp_connect(FakeHandler({"id": ""}, app=app_with(service)),
                                    "/api/mcp/connect")
        with self.assertRaises(BadRequest):
            routes.post_mcp_connect(FakeHandler({"id": "ok", "extra": 1}, app=app_with(service)),
                                    "/api/mcp/connect")
        done = FakeHandler({"id": "ok"}, app=app_with(service))
        routes.post_mcp_disconnect(done, "/api/mcp/disconnect")
        self.assertEqual(done.payload["ok"], True)
        with self.assertRaises(NotFound):
            routes.post_mcp_disconnect(FakeHandler({"id": "bad"}, app=app_with(service)),
                                       "/api/mcp/disconnect")

    def test_listing_tools_needs_an_id_and_reports_failures(self):
        with self.assertRaises(BadRequest):
            routes.get_mcp_tools(FakeHandler(app=app_with()), "/api/mcp/tools")
        handler = FakeHandler(path="/api/mcp/tools?id=ok&refresh=1", app=app_with())
        routes.get_mcp_tools(handler, "/api/mcp/tools")
        self.assertEqual(handler.payload["tools"][0]["name"], "decompile")
        with self.assertRaises(Conflict):
            routes.get_mcp_tools(FakeHandler(path="/api/mcp/tools?id=bad", app=app_with()),
                                 "/api/mcp/tools")

    def test_calling_a_tool_validates_and_maps_errors(self):
        service = FakeService()
        app = app_with(service)
        ok = FakeHandler({"id": "s", "tool": "decompile", "arguments": {"address": "1"}}, app=app)
        routes.post_mcp_call(ok, "/api/mcp/call")
        self.assertEqual(ok.payload["text"], "done")
        self.assertEqual(service.calls[-1][:2], ("s", "decompile"))
        self.assertEqual(service.calls[-1][2], {"address": "1"})

        # The gate is the service's: without allow_mutating the call never
        # reaches the server, and that refusal is a 409 the panel turns into a
        # confirmation dialog.
        with self.assertRaises(Conflict):
            routes.post_mcp_call(FakeHandler({"id": "s", "tool": "rename", "arguments": {}},
                                             app=app), "/api/mcp/call")
        allowed = FakeHandler({"id": "s", "tool": "rename", "arguments": {},
                               "allow_mutating": True}, app=app)
        routes.post_mcp_call(allowed, "/api/mcp/call")
        self.assertEqual(service.calls[-1][:2], ("s", "rename"))
        with self.assertRaises(TooManyRequests):
            routes.post_mcp_call(FakeHandler({"id": "s", "tool": "slow", "arguments": {}}, app=app),
                                 "/api/mcp/call")
        with self.assertRaises(BadRequest):
            routes.post_mcp_call(FakeHandler({"id": "s", "tool": "broken", "arguments": {}}, app=app),
                                 "/api/mcp/call")

    def test_the_docs_call_maps_failures_like_any_other_call(self):
        app = app_with()
        with self.assertRaises(NotFound):
            routes.post_mcp_docs_call(FakeHandler({"id": "gone", "tool": "missing",
                                                   "arguments": {}}, app=app),
                                      "/api/mcp/docs/call")
        with self.assertRaises(Conflict):
            routes.post_mcp_docs_call(FakeHandler({"id": "context7", "tool": "offline",
                                                   "arguments": {}}, app=app),
                                      "/api/mcp/docs/call")
        with self.assertRaises(BadRequest):
            routes.post_mcp_docs_call(FakeHandler({"id": "context7", "tool": "broken",
                                                   "arguments": {}}, app=app),
                                      "/api/mcp/docs/call")
        with self.assertRaises(Conflict):
            routes.get_mcp_docs(FakeHandler(app=app, path="/api/mcp/docs?id=bad"),
                                "/api/mcp/docs")

    def test_an_unknown_server_is_a_404_and_a_dead_one_a_409(self):
        service = FakeService()

        def call(server_id):
            return mock.patch.object(service, "call",
                                     side_effect=mcpservice.McpServiceError(
                                         f"unknown MCP server: {server_id}"))

        app = app_with(service)
        with call("x"):
            with self.assertRaises(NotFound):
                routes.post_mcp_call(FakeHandler({"id": "x", "tool": "t", "arguments": {}},
                                                 app=app), "/api/mcp/call")
        with mock.patch.object(service, "call",
                               side_effect=mcpservice.McpServiceError("cannot connect to x: gone")):
            with self.assertRaises(Conflict):
                routes.post_mcp_call(FakeHandler({"id": "x", "tool": "t", "arguments": {}},
                                                 app=app), "/api/mcp/call")

    def test_call_shape_errors(self):
        app = app_with()
        cases = ({"id": "s"}, {"id": "s", "tool": "t", "arguments": []},
                 {"id": "s", "tool": "t", "timeout": 0},
                 {"id": "s", "tool": "t", "timeout": "x"},
                 {"id": "s", "tool": "t", "unknown": 1}, {"tool": "t"})
        for body in cases:
            with self.subTest(body=body):
                with self.assertRaises(BadRequest):
                    routes.post_mcp_call(FakeHandler(body, app=app), "/api/mcp/call")

    def test_config_round_trip_through_the_routes(self):
        with tempfile.TemporaryDirectory() as dir_:
            path = Path(dir_) / "servers.json"
            with mock.patch.object(registry, "config_path", return_value=path):
                added = FakeHandler({"id": "custom", "transport": "stdio",
                                     "command": "npx -y x", "title": "Custom"})
                routes.post_mcp_config(added, "/api/mcp/config")
                self.assertEqual(added.status, 201)
                from_preset = FakeHandler({"preset": "radare2-mcp"})
                routes.post_mcp_config(from_preset, "/api/mcp/config")
                self.assertEqual(from_preset.payload["id"], "radare2-mcp")
                listed = FakeHandler()
                routes.get_mcp_config(listed, "/api/mcp/config")
                self.assertEqual({row["id"] for row in listed.payload["servers"]},
                                 {"custom", "radare2-mcp"})
                with self.assertRaises(BadRequest):
                    routes.post_mcp_config(FakeHandler({"preset": "nope"}), "/api/mcp/config")
                with self.assertRaises(BadRequest):
                    routes.post_mcp_config(FakeHandler({"transport": "pigeon"}),
                                           "/api/mcp/config")

    def test_enable_and_delete(self):
        with tempfile.TemporaryDirectory() as dir_:
            path = Path(dir_) / "servers.json"
            with mock.patch.object(registry, "config_path", return_value=path):
                registry.upsert(registry.from_spec({"id": "a", "transport": "stdio",
                                                    "command": ["x"]}))
                service = FakeService()
                enabled = FakeHandler({"id": "a", "enabled": False}, app=app_with(service))
                routes.post_mcp_enable(enabled, "/api/mcp/enable")
                self.assertFalse(enabled.payload["enabled"])
                with self.assertRaises(NotFound):
                    routes.post_mcp_enable(FakeHandler({"id": "z", "enabled": True},
                                                       app=app_with(service)), "/api/mcp/enable")
                with self.assertRaises(BadRequest):
                    routes.post_mcp_enable(FakeHandler({"id": "a", "enabled": "yes"},
                                                       app=app_with(service)), "/api/mcp/enable")
                deleted = FakeHandler(path="/api/mcp/delete?id=a", app=app_with(service))
                routes.delete_mcp_server(deleted, "/api/mcp/delete")
                self.assertTrue(deleted.payload["ok"])
                with self.assertRaises(NotFound):
                    routes.delete_mcp_server(FakeHandler(path="/api/mcp/delete?id=a",
                                                         app=app_with(service)), "/api/mcp/delete")

    def test_the_own_server_surface(self):
        tools_route = FakeHandler(app=app_with())
        routes.get_mcp_server_tools(tools_route, "/api/mcp/server/tools")
        self.assertEqual(len(tools_route.payload["tools"]), len(mcpserver.TOOL_SPECS))

        called = FakeHandler({"tool": "list_skills", "arguments": {"state": "ready"}},
                             app=app_with())
        routes.post_mcp_server_call(called, "/api/mcp/server/call")
        self.assertIn("binary-triage", called.payload["content"][0]["text"])

        with self.assertRaises(BadRequest):
            routes.post_mcp_server_call(FakeHandler({"tool": "nope", "arguments": {}},
                                                    app=app_with()), "/api/mcp/server/call")
        with self.assertRaises(BadRequest):
            routes.post_mcp_server_call(FakeHandler({"tool": "list_skills", "arguments": []},
                                                    app=app_with()), "/api/mcp/server/call")


class CliTests(unittest.TestCase):
    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_listing_skills_and_tools(self):
        code, out, _ = self.run_cli(["--list-skills"])
        self.assertEqual(code, 0)
        self.assertIn("binary-triage", out)
        code, out, _ = self.run_cli(["--list-tools"])
        self.assertEqual(code, 0)
        self.assertIn("ghidra", out)

    def test_no_arguments_explains_itself(self):
        code, _, err = self.run_cli([])
        self.assertEqual(code, 2)
        self.assertIn("--serve", err)

    def test_install_an_unknown_tool(self):
        code, _, err = self.run_cli(["--install", "nope"])
        self.assertEqual(code, 2)
        self.assertIn("unknown tool", err)

    def test_install_reports_success_and_failure(self):
        with mock.patch.object(installer, "install",
                               return_value={"version": "v1", "path": "/p"}):
            code, out, _ = self.run_cli(["--install", "jadx"])
        self.assertEqual(code, 0)
        self.assertIn("/p", out)
        with mock.patch.object(installer, "install",
                               side_effect=installer.ToolInstallError("no asset")):
            code, _, err = self.run_cli(["--install", "jadx"])
        self.assertEqual(code, 1)
        self.assertIn("no asset", err)
        self.assertIn("brew", err)       # the advice names the package managers

    def test_packages_are_formatted_or_say_none(self):
        self.assertEqual(cli.json_packages({}), "none known")
        self.assertIn("apt: x", cli.json_packages({"apt": "x"}))

    def test_serve_runs_the_stdio_loop(self):
        seen = {}

        def fake_serve(box):
            seen["allow_writes"] = box.allow_writes
            return 0

        with mock.patch.object(mcpserver, "serve_stdio", side_effect=fake_serve):
            code, _, err = self.run_cli(["--serve"])
        self.assertEqual(code, 0)
        self.assertFalse(seen["allow_writes"])
        self.assertIn("--allow-write", err)
        with mock.patch.object(mcpserver, "serve_stdio", return_value=0):
            code, _, err = self.run_cli(["--serve", "--allow-write"])
        self.assertEqual(code, 0)
        self.assertIn("full access", err)

    def test_the_flag_is_parsed(self):
        self.assertTrue(cli.parse_args(["--serve"]).serve)
        self.assertEqual(cli.parse_args(["--install", "jadx"]).install, "jadx")


class DocumentationTests(unittest.TestCase):
    """docs/TOOLKIT.md names real skills, real presets and their real tools.

    A hand-written table is the first thing to go stale: it looks right while
    the code moves under it. This compares both languages against the code.
    """

    def table(self, text, header):
        lines = text.splitlines()
        for index, line in enumerate(lines):
            if line.startswith(header):
                rows = []
                for row in lines[index + 2:]:
                    if not row.startswith("|"):
                        break
                    rows.append(row)
                return rows
        self.fail(f"таблица не найдена: {header!r}")

    def test_every_skill_and_preset_is_named_and_matches_its_tools(self):
        from nerveforge.toolkit import registry, skillcatalog

        for path, skill_header, preset_header in (
                (ROOT / "docs" / "TOOLKIT.md", "| Skill |", "| Preset |"),
                (ROOT / "docs" / "ru" / "TOOLKIT.md", "| Скилл |", "| Пресет |")):
            with self.subTest(document=path.name):
                text = path.read_text(encoding="utf-8")
                skill_rows = self.table(text, skill_header)
                self.assertEqual({row.split("`")[1] for row in skill_rows},
                                 {spec.id for spec in skillcatalog.CATALOGUE})
                self.assertEqual({row.split("`")[1] for row in self.table(text, preset_header)},
                                 {preset.id for preset in registry.PRESETS})
                for row in skill_rows:
                    cells = [cell.strip() for cell in row.strip("|").split("|")]
                    spec = next(s for s in skillcatalog.CATALOGUE if s.id == cells[0].strip("`"))
                    stated = [name.strip() for name in cells[2].split(",")
                              if name.strip() not in ("", "—")]
                    self.assertEqual(stated, list(spec.tools), spec.id)

    def test_the_front_matter_example_matches_a_real_file(self):
        """The sample in the guide must be copyable, not a plausible invention."""
        from nerveforge.toolkit import skillcatalog

        head = skillcatalog.front_matter(skillcatalog.BY_ID["binary-triage"]).split("---", 2)[1].strip()
        for path in (ROOT / "docs" / "TOOLKIT.md", ROOT / "docs" / "ru" / "TOOLKIT.md"):
            with self.subTest(document=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertIn(head, text)

    def test_the_document_is_linked_from_both_readmes(self):
        for path, target in ((ROOT / "README.md", "docs/TOOLKIT.md"),
                             (ROOT / "docs" / "ru" / "README.md", "../../docs/TOOLKIT.md")):
            with self.subTest(readme=path.name):
                self.assertIn(target, path.read_text(encoding="utf-8"))


class RouteRegistrationTests(unittest.TestCase):
    def test_every_route_is_registered_with_its_methods(self):
        table = mock.Mock()
        routes.register(table, mock.Mock())
        names = {call.args[0] for call in table.add.call_args_list}
        self.assertTrue({"skills", "skills_one", "skills_document", "skills_bundle",
                         "skills_validate", "tools", "tool_install",
                         "mcp_status", "mcp_call", "mcp_server_call"} <= names)
        for call in table.add.call_args_list:
            self.assertTrue(call.kwargs.get("exact") or call.kwargs.get("prefixes")
                            or call.kwargs.get("pattern"), call.args[0])


class CatalogueRouteTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        from pathlib import Path as _Path
        patcher = mock.patch.object(registry, "config_path",
                                    return_value=_Path(self.dir.name) / "servers.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        catalog.clear_cache()
        self.addCleanup(catalog.clear_cache)
        self.entry = catalog.parse_server({
            "server": {"name": "acme/one", "title": "One", "version": "1.0",
                       "description": "line one\nline two",
                       "packages": [{"registryType": "npm", "identifier": "acme-mcp"}]},
            "_meta": {"io.modelcontextprotocol.registry/official": {"isLatest": True}}})

    def search(self, *args, **kwargs):
        return [self.entry], ""

    def test_the_get_is_a_search_and_says_when_the_registry_is_down(self):
        handler = FakeHandler(path="/api/mcp/catalogue?q=ghidra")
        with mock.patch.object(catalog, "_fetch", return_value=([], "", "registry unavailable: x")):
            routes.get_mcp_catalogue(handler, "/api/mcp/catalogue")
        self.assertEqual(handler.payload["servers"], [])
        self.assertIn("registry unavailable", handler.payload["error"])
        self.assertEqual(handler.payload["registry"], catalog.REGISTRY_URL)

    def test_a_result_is_ranked_and_flat(self):
        handler = FakeHandler(path="/api/mcp/catalogue?q=one")
        # The panel's search goes through `find`, which asks the registry page
        # by page; the page fetch is the network edge, so that is what is faked.
        with mock.patch.object(catalog, "_fetch", return_value=([self.entry], "", "")):
            routes.get_mcp_catalogue(handler, "/api/mcp/catalogue")
        row = handler.payload["servers"][0]
        self.assertEqual(row["name"], "acme/one")
        self.assertEqual(row["command"], ["npx", "-y", "acme-mcp"])
        self.assertTrue(row["startable"])
        self.assertNotIn("\n", row["description"])

    def test_a_bad_limit_is_a_400(self):
        handler = FakeHandler(path="/api/mcp/catalogue?limit=lots")
        with self.assertRaises(BadRequest):
            routes.get_mcp_catalogue(handler, "/api/mcp/catalogue")

    def test_adding_re_reads_the_registry_and_writes_a_server(self):
        handler = FakeHandler(body={"name": "acme/one"})
        with mock.patch.object(catalog, "search", side_effect=self.search):
            routes.post_mcp_catalogue_add(handler, "/api/mcp/catalogue/add")
        self.assertTrue(handler.payload["ok"])
        saved = registry.load()["acme/one"]
        self.assertEqual(saved["command"], ["npx", "-y", "acme-mcp"])

    def test_adding_something_the_registry_does_not_have_is_a_404(self):
        handler = FakeHandler(body={"name": "acme/missing"})
        with mock.patch.object(catalog, "search", return_value=([], "")):
            with self.assertRaises(NotFound):
                routes.post_mcp_catalogue_add(handler, "/api/mcp/catalogue/add")

    def test_adding_a_blocked_entry_is_refused_with_the_reason(self):
        blocked = catalog.parse_server({
            "server": {"name": "acme/bad", "version": "1",
                       "remotes": [{"type": "streamable-http", "url": "http://evil.test/mcp"}]},
            "_meta": {"io.modelcontextprotocol.registry/official": {"isLatest": True}}})
        handler = FakeHandler(body={"name": "acme/bad"})
        with mock.patch.object(catalog, "search", return_value=([blocked], "")):
            with self.assertRaises(BadRequest) as caught:
                routes.post_mcp_catalogue_add(handler, "/api/mcp/catalogue/add")
        self.assertIn("plain http", str(caught.exception))
        self.assertEqual(registry.load(), {})

    def test_an_empty_name_is_a_400_before_any_request(self):
        handler = FakeHandler(body={})
        with self.assertRaises(BadRequest):
            routes.post_mcp_catalogue_add(handler, "/api/mcp/catalogue/add")


class HttpBindTests(unittest.TestCase):
    def test_a_bare_port_is_not_a_bind_address(self):
        for value in ("8765", ":", ""):
            with self.subTest(value=value):
                with self.assertRaises(SystemExit):
                    cli._parse_bind(value)

    def test_a_non_numeric_port_is_named(self):
        with self.assertRaises(SystemExit) as caught:
            cli._parse_bind("127.0.0.1:http")
        self.assertIn("number", str(caught.exception))

    def test_an_out_of_range_port_is_refused(self):
        for value in ("127.0.0.1:0", "127.0.0.1:70000"):
            with self.subTest(value=value):
                with self.assertRaises(SystemExit):
                    cli._parse_bind(value)

    def test_a_host_and_port_survive(self):
        self.assertEqual(cli._parse_bind("0.0.0.0:8765"), ("0.0.0.0", 8765))
        self.assertEqual(cli._parse_bind("[::1]:9000"), ("[::1]", 9000))

    def test_serve_without_http_still_uses_stdio(self):
        box = mock.MagicMock()
        with mock.patch.object(mcpserver, "Toolbox", return_value=box), \
                mock.patch.object(mcpserver, "serve_stdio", return_value=0) as stdio, \
                mock.patch.object(mcpserver, "serve_http") as http:
            cli.serve(False)
        stdio.assert_called_once()
        http.assert_not_called()

    def test_serve_with_http_never_touches_stdin(self):
        box = mock.MagicMock()
        with mock.patch.object(mcpserver, "Toolbox", return_value=box), \
                mock.patch.object(mcpserver, "serve_stdio") as stdio, \
                mock.patch.object(mcpserver, "serve_http", return_value=0) as http:
            cli.serve(False, "127.0.0.1:8765")
        http.assert_called_once()
        self.assertEqual(http.call_args.args[1:3], ("127.0.0.1", 8765))
        stdio.assert_not_called()


class PipInstallTests(unittest.TestCase):
    """A Python tool installs through pip, and says so before it is pressed."""

    def spec(self, **changes):
        from dataclasses import replace

        from nerveforge.toolkit import tools
        base = tools.BY_ID["volatility3"]
        return replace(base, **changes)

    def test_a_pip_tool_is_offered_as_downloadable(self):
        plan = installer.plan(self.spec())
        self.assertTrue(plan["downloadable"])
        self.assertEqual(plan["via"], "pip")
        self.assertEqual(plan["package"], "volatility3")

    def test_install_runs_pip_with_the_interpreter_that_runs_the_bridge(self):
        done = mock.MagicMock(returncode=0, stdout="Successfully installed volatility3\n",
                              stderr="")
        with mock.patch.object(installer.subprocess, "run", return_value=done) as run, \
                mock.patch.object(installer, "install_dir",
                                  return_value=Path(self._tmp())):
            report = installer.install(self.spec())
        argv = run.call_args.args[0]
        self.assertEqual(argv[1:3], ["-m", "pip"])
        self.assertIn("--user", argv)
        self.assertEqual(report["via"], "pip")

    def test_a_pip_failure_is_a_tool_error_with_the_last_words(self):
        done = mock.MagicMock(returncode=1, stdout="", stderr="error: no matching distribution")
        with mock.patch.object(installer.subprocess, "run", return_value=done), \
                mock.patch.object(installer, "install_dir",
                                  return_value=Path(self._tmp())):
            with self.assertRaises(installer.ToolInstallError) as caught:
                installer.install(self.spec())
        self.assertIn("no matching distribution", str(caught.exception))

    def test_a_binary_tool_is_not_sent_to_pip(self):
        self.assertFalse(installer.pip_available(self.spec(id="jadx", module=None,
                                                           packages={"brew": "jadx"})))

    def _tmp(self):
        if not hasattr(self, "_dir"):
            self._dir = tempfile.TemporaryDirectory()
            self.addCleanup(self._dir.cleanup)
        return self._dir.name


class SkillSourceRouteTests(unittest.TestCase):
    """The route that turns a GitHub file into a skill on this machine."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        root = Path(self.dir.name)
        for name, target in (("downloaded_dir", skillcatalog), ("skills_dir", skillsource)):
            patcher = mock.patch.object(target, name, return_value=root / "skills")
            patcher.start()
            self.addCleanup(patcher.stop)
        self.root = root / "skills"
        self.text = "---\nname: triage\ndescription: First look.\n---\n\nBody.\n"

    def candidate(self, **fields):
        base = {"repository": "owner/repo", "path": "skills/triage/SKILL.md",
                "repo_stars": 900, "author_stars": 300, "author_repos": 10,
                "pushed_at": "2026-11-01T00:00:00Z"}
        base.update(fields)
        return skillrank.Candidate(**base)

    def test_a_search_returns_scores_reasons_and_the_files_own_verdict(self):
        handler = FakeHandler(path="/api/skills/sources?q=malware+triage")
        with mock.patch.object(skillsource, "discover",
                               return_value=([self.candidate(terms=("malware", "triage"))], "")), \
                mock.patch.object(skillsource, "read_texts",
                                  return_value=({("owner/repo", "skills/triage/SKILL.md"):
                                                 "malware triage"}, "")):
            routes.get_skills_sources(handler, "/api/skills/sources")
        row = handler.payload["candidates"][0]
        self.assertEqual(row["name"], "triage")
        self.assertGreater(row["score"], 0)
        self.assertIn("stars", row["explanation"])
        self.assertTrue(row["best"])

    def test_a_search_without_words_is_a_400(self):
        with self.assertRaises(BadRequest):
            routes.get_skills_sources(FakeHandler(path="/api/skills/sources"), "/api/skills/sources")

    def test_a_search_reports_what_it_could_not_reach(self):
        handler = FakeHandler(path="/api/skills/sources?q=x")
        with mock.patch.object(skillsource, "discover", return_value=([], "rate limited")), \
                mock.patch.object(skillsource, "read_texts", return_value=({}, "")):
            routes.get_skills_sources(handler, "/api/skills/sources")
        self.assertIn("rate limited", handler.payload["error"])

    def test_installing_re_reads_the_file_and_writes_it(self):
        handler = FakeHandler(body={"repository": "owner/repo", "path": "skills/triage/SKILL.md"})
        with mock.patch.object(skillsource, "sources_for",
                               return_value=[self.candidate()]), \
                mock.patch.object(skillsource, "fetch_document", return_value=self.text):
            routes.post_skills_download(handler, "/api/skills/downloaded")
        self.assertTrue(handler.payload["ok"])
        self.assertTrue((self.root / "triage" / "SKILL.md").is_file())
        self.assertIn("triage", [row["id"] for row in skilldoc.listing()])

    def test_a_body_that_names_no_such_file_is_a_404(self):
        handler = FakeHandler(body={"repository": "owner/repo", "path": "skills/ghost/SKILL.md"})
        with mock.patch.object(skillsource, "sources_for", return_value=[]):
            with self.assertRaises(NotFound):
                routes.post_skills_download(handler, "/api/skills/downloaded")

    def test_a_repository_that_is_not_owner_name_is_refused_before_any_request(self):
        for repository in ("just-a-name", "a/b/c", "", "../../etc", "a b/c"):
            with self.subTest(repository=repository):
                handler = FakeHandler(body={"repository": repository,
                                            "path": "skills/x/SKILL.md"})
                with mock.patch.object(skillsource, "sources_for") as called:
                    with self.assertRaises(BadRequest):
                        routes.post_skills_download(handler, "/api/skills/downloaded")
                called.assert_not_called()

    def test_a_file_without_front_matter_is_refused_and_nothing_is_written(self):
        handler = FakeHandler(body={"repository": "owner/repo", "path": "skills/triage/SKILL.md"})
        with mock.patch.object(skillsource, "sources_for", return_value=[self.candidate()]), \
                mock.patch.object(skillsource, "fetch_document", return_value="just prose"):
            with self.assertRaises(BadRequest):
                routes.post_skills_download(handler, "/api/skills/downloaded")
        self.assertFalse((self.root / "triage").exists())

    def test_removing_a_downloaded_skill_works_and_a_shipped_one_does_not(self):
        with mock.patch.object(skillsource, "fetch_document", return_value=self.text), \
                mock.patch.object(skillsource, "sources_for", return_value=[self.candidate()]):
            routes.post_skills_download(
                FakeHandler(body={"repository": "owner/repo", "path": "skills/triage/SKILL.md"}),
                "/api/skills/downloaded")
        answer = routes.delete_skills_downloaded(FakeHandler(), "/api/skills/downloaded/triage")
        self.assertTrue(answer["ok"])
        with self.assertRaises(NotFound):
            routes.delete_skills_downloaded(FakeHandler(), "/api/skills/downloaded/binary-triage")


if __name__ == "__main__":
    unittest.main()
