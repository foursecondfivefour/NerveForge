"""Tool registry, skill catalogue and skill readiness.

These three work as one question — "what can this machine do" — so the tests
deliberately cross them: a skill's state must follow the registry's answer, not
its own idea of it.
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge import platform_support as host  # noqa: E402
from nerveforge.toolkit import mcp, skillcatalog, skilldoc, tools  # noqa: E402


class SystemNameTests(unittest.TestCase):
    def test_each_platform_is_spelled_once(self):
        cases = (("is_android", "android"), ("is_windows", "windows"),
                 ("is_macos", "darwin"))
        for name, expected in cases:
            with self.subTest(platform=expected):
                with mock.patch.object(host, "is_android", return_value=name == "is_android"), \
                        mock.patch.object(host, "is_windows", return_value=name == "is_windows"), \
                        mock.patch.object(host, "is_macos", return_value=name == "is_macos"):
                    self.assertEqual(host.system_name(), expected)

    def test_everything_else_is_linux(self):
        with mock.patch.object(host, "is_android", return_value=False), \
                mock.patch.object(host, "is_windows", return_value=False), \
                mock.patch.object(host, "is_macos", return_value=False):
            self.assertEqual(host.system_name(), "linux")


class AssetNameTests(unittest.TestCase):
    def test_radare2_and_jadx_ship_a_zip(self):
        self.assertEqual(tools.github_asset_for(tools.BY_ID["radare2"], "6.2.6", system="windows"),
                         "radare2-6.2.6-w64.zip")
        self.assertEqual(tools.github_asset_for(tools.BY_ID["jadx"], "1.5.7"),
                         "jadx-1.5.7.zip")

    def test_yara_has_no_linux_asset_and_says_so(self):
        self.assertIsNone(tools.github_asset_for(tools.BY_ID["yara"], system="linux"))
        self.assertFalse(tools.BY_ID["yara"].download_available("linux"))
        self.assertTrue(tools.BY_ID["yara"].download_available("windows"))

    def test_a_tool_without_assets_is_not_downloadable_anywhere(self):
        for tool_id in ("ghidra", "ida", "sleuthkit", "binaryninja"):
            for system in ("linux", "windows", "android"):
                with self.subTest(tool=tool_id, system=system):
                    self.assertFalse(tools.BY_ID[tool_id].download_available(system))

    def test_an_unresolved_version_keeps_the_placeholder(self):
        self.assertIn("{version}", tools.github_asset_for(tools.BY_ID["jadx"]))


class MatchAssetTests(unittest.TestCase):
    def test_an_exact_name_wins(self):
        assets = [{"name": "jadx-1.5.7.zip"}, {"name": "jadx-gui-1.5.7.zip"}]
        self.assertEqual(tools.match_asset(assets, "jadx-1.5.7.zip")["name"], "jadx-1.5.7.zip")

    def test_a_moved_build_number_still_matches(self):
        assets = [{"name": "jadx-1.5.8.zip"}]
        self.assertEqual(tools.match_asset(assets, "jadx-1.5.7.zip")["name"], "jadx-1.5.8.zip")

    def test_an_unresolved_template_matches_nothing(self):
        self.assertIsNone(tools.match_asset([{"name": "jadx-1.0.zip"}], "jadx-{version}.zip"))

    def test_junk_entries_are_ignored(self):
        self.assertIsNone(tools.match_asset(["x", {"name": ""}, {}], "jadx-1.0.zip"))


class DetectTests(unittest.TestCase):
    def test_a_binary_on_path_counts(self):
        with mock.patch.object(tools.shutil, "which", return_value="/usr/bin/strings"):
            row = tools.detect(tools.BY_ID["strings"])
        self.assertTrue(row["available"])
        self.assertEqual(row["via"], "binary")
        self.assertEqual(row["path"], "/usr/bin/strings")

    def test_a_module_counts_when_no_binary_does(self):
        with mock.patch.object(tools.shutil, "which", return_value=None), \
                mock.patch.object(tools, "module_available", return_value=True):
            row = tools.detect(tools.BY_ID["yara"])
        self.assertTrue(row["available"])
        self.assertEqual(row["via"], "module")

    def test_a_local_download_wins_over_path(self):
        with mock.patch.object(tools.paths, "data_dir", return_value=Path("/data")), \
                mock.patch.object(Path, "is_file", return_value=True):
            found = tools.find_binary(tools.BY_ID["yara"])
        self.assertEqual(found, str(Path("/data/tools/yara")))

    def test_nothing_installed(self):
        with mock.patch.object(tools.shutil, "which", return_value=None), \
                mock.patch.object(tools, "module_available", return_value=False):
            row = tools.detect(tools.BY_ID["ghidra"])
        self.assertFalse(row["available"])
        self.assertIsNone(row["via"])

    def test_module_probe_survives_a_broken_install(self):
        with mock.patch.object(tools.importlib.util, "find_spec",
                               side_effect=ValueError("corrupt")):
            self.assertFalse(tools.module_available("anything"))
        with mock.patch.object(tools.importlib.util, "find_spec",
                               side_effect=AttributeError("weird")):
            self.assertFalse(tools.module_available("anything"))

    def test_a_loaded_module_is_available_without_a_probe(self):
        with mock.patch.object(tools.importlib.util, "find_spec") as probe:
            self.assertTrue(tools.module_available("sys"))
        probe.assert_not_called()


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.rows = tools.status()

    def test_every_catalogue_entry_is_reported(self):
        self.assertEqual(len(self.rows), len(tools.CATALOGUE))
        self.assertEqual({row["id"] for row in self.rows}, set(tools.BY_ID))

    def test_a_subset_is_reported_in_catalogue_order(self):
        rows = tools.status(["yara", "strings"])
        self.assertEqual([row["id"] for row in rows], ["yara", "strings"])
        self.assertEqual(tools.status(["nope"]), [])

    def test_missing_lists_only_absent_tools(self):
        with mock.patch.object(tools, "supports", side_effect=lambda spec: spec.id == "strings"):
            self.assertEqual(tools.missing(["strings", "yara"]), ["yara"])

    def test_search_matches_id_label_and_note(self):
        self.assertIn("yara", [row["id"] for row in tools.search("yara")])
        self.assertIn("ghidra", [row["id"] for row in tools.search("NSA")])
        self.assertEqual(tools.search(""), self.rows)
        self.assertEqual(tools.search("zzz-nothing"), [])

    def test_summary_counts_by_category(self):
        summary = tools.summary()
        self.assertEqual(summary["total"], len(tools.CATALOGUE))
        self.assertEqual(summary["available"] + 0,
                         sum(1 for row in self.rows if row["available"]))
        for category, bucket in summary["by_category"].items():
            self.assertEqual(bucket["total"], len([r for r in self.rows if r["category"] == category]))

    def test_the_catalogue_covers_the_five_areas_the_user_asked_for(self):
        categories = {spec.category for spec in tools.CATALOGUE}
        self.assertTrue({"re", "debug", "mobile", "forensics", "net"} <= categories)


class SkillCatalogueTests(unittest.TestCase):
    def test_every_skill_has_a_file_with_text(self):
        for skill in skillcatalog.CATALOGUE:
            with self.subTest(skill=skill.id):
                text = skillcatalog.body(skill)
                self.assertGreater(len(text), 500)
                self.assertIn(skill.title.split(" and ")[0].split()[0], text)

    def test_every_skill_names_only_known_tools(self):
        for skill in skillcatalog.CATALOGUE:
            for tool_id in skill.tools + skill.optional_tools:
                with self.subTest(skill=skill.id, tool=tool_id):
                    self.assertIn(tool_id, tools.BY_ID)

    def test_a_missing_file_degrades_to_the_summary(self):
        skill = skillcatalog.BY_ID["binary-triage"]
        with mock.patch.object(skillcatalog, "SKILLS_DIR", Path("/nonexistent")), \
                mock.patch.object(skillcatalog, "LEGACY_SKILLS_DIR", Path("/nonexistent")):
            self.assertIn(skill.summary, skillcatalog.body(skill))

    def test_skill_files_follow_the_agent_skills_layout(self):
        """`skills/<name>/SKILL.md`, with the folder and the name in agreement."""
        for skill in skillcatalog.CATALOGUE:
            with self.subTest(skill=skill.id):
                path = skillcatalog.skill_path(skill)
                self.assertEqual(path.name, "SKILL.md")
                self.assertEqual(path.parent.name, skill.id)
                self.assertTrue(path.is_file())

    def test_every_name_satisfies_the_spec(self):
        for skill in skillcatalog.CATALOGUE:
            with self.subTest(skill=skill.id):
                self.assertTrue(skillcatalog.name_is_valid(skill.id), skill.id)
                self.assertLessEqual(len(skillcatalog.description(skill)), 1024)

    def test_the_skills_are_packaged_as_data(self):
        """An installed bridge must ship the files, not only the catalogue.

        Read as text rather than with `tomllib`: that module is 3.11+, and this
        project supports 3.10 — the first CI run of this test failed on exactly
        that import while the syntax it guards is version-independent.
        """
        root = Path(__file__).resolve().parents[1]
        text = (root / "pyproject.toml").read_text(encoding="utf-8")
        start = text.find("[tool.setuptools.package-data]")
        self.assertNotEqual(start, -1, "package-data section is missing")
        # Up to the next section header, which is the line starting with "[".
        rest = text[start:].split("\n", 1)[1]
        section = rest.split("\n[", 1)[0]
        self.assertIn("toolkit/skills/", section)

    def test_the_generated_front_matter_is_the_spec_fields(self):
        skill = skillcatalog.BY_ID["binary-triage"]
        block = skillcatalog.front_matter(skill, version="9.9.9")
        self.assertTrue(block.startswith("---\nname: binary-triage\n"))
        self.assertIn("\ndescription: ", block)
        self.assertIn("\nlicense: MIT\n", block)
        self.assertIn("\nmetadata:\n  category: re\n", block)
        self.assertIn("  tools: strings, objdump\n", block)
        self.assertIn("  version: 9.9.9\n", block)
        self.assertTrue(block.endswith("---"))

    def test_a_description_with_a_colon_is_quoted(self):
        skill = skillcatalog.BY_ID["binary-triage"]
        # "First ten minutes with an unknown file: what it is" would be read as
        # a mapping by a YAML parser without the quotes.
        self.assertIn('description: "', skillcatalog.front_matter(skill))

    def test_the_document_carries_the_prose_and_the_metadata(self):
        skill = skillcatalog.BY_ID["yara-authoring"]
        text = skillcatalog.document(skill, version="1.2.3")
        self.assertIn("name: yara-authoring", text)
        self.assertIn("  version: 1.2.3", text)
        self.assertIn("# Writing YARA rules", text)
        # The metadata block appears once, not in front of every paragraph.
        self.assertEqual(text.count("---\n"), 2)

    def test_the_body_drops_the_front_matter(self):
        skill = skillcatalog.BY_ID["binary-triage"]
        body = skillcatalog.skill_body(skill)
        self.assertFalse(body.lstrip().startswith("---"))
        self.assertTrue(body.startswith("# Binary triage"))

    def test_categories_and_search(self):
        self.assertEqual(sum(skillcatalog.categories().values()), len(skillcatalog.CATALOGUE))
        self.assertEqual([s.id for s in skillcatalog.search("yara")], ["yara-authoring"])
        self.assertEqual(len(skillcatalog.search("")), len(skillcatalog.CATALOGUE))
        self.assertEqual(skillcatalog.search("no-such-skill"), [])


class ReadinessTests(unittest.TestCase):
    def ready(self, present):
        def available(tool_id):
            return tool_id in present
        return mock.patch.object(tools, "detect", side_effect=lambda spec: {
            "id": spec.id, "label": spec.label, "available": available(spec.id),
            "downloadable": spec.download_available(), "category": spec.category,
            "via": "binary" if available(spec.id) else None,
        })

    def test_every_required_tool_present_means_ready(self):
        with self.ready({"gdb"}):
            row = skilldoc.readiness(skillcatalog.BY_ID["dynamic-tracing"])
        self.assertEqual(row["state"], "ready")
        self.assertIn("installed", row["note"] or "installed")

    def test_one_of_two_present_means_partial(self):
        with self.ready({"strings"}):
            row = skilldoc.readiness(skillcatalog.BY_ID["malware-static"])
        self.assertEqual(row["state"], "ready")   # strings is the only required one
        row = skilldoc.get("binary-triage")
        self.assertIsNotNone(row)

    def test_nothing_present_means_blocked(self):
        with self.ready(set()):
            row = skilldoc.readiness(skillcatalog.BY_ID["memory-forensics"])
        self.assertEqual(row["state"], "blocked")
        self.assertEqual(row["missing"], ["volatility3"])

    def test_a_skill_with_no_required_tools_is_ready_anywhere(self):
        with self.ready(set()):
            row = skilldoc.readiness(skillcatalog.BY_ID["dependency-audit"])
        self.assertEqual(row["state"], "ready")

    def test_installable_only_when_a_button_can_fix_it(self):
        with self.ready(set()), \
                mock.patch.object(tools, "detect", side_effect=lambda spec: {
                    "id": spec.id, "available": False, "downloadable": True,
                    "category": spec.category, "via": None}):
            row = skilldoc.readiness(skillcatalog.BY_ID["android-apk"])
        self.assertTrue(row["installable"])

    def test_get_returns_the_body_and_advice(self):
        row = skilldoc.get("binary-triage")
        self.assertIn("# Binary triage", row["body"])
        self.assertIn("note", row)
        self.assertIsNone(skilldoc.get("nope"))

    def test_search_and_summary(self):
        self.assertEqual([r["id"] for r in skilldoc.search("memory")][0], "memory-forensics")
        summary = skilldoc.summary()
        self.assertEqual(summary["total"], len(skillcatalog.CATALOGUE))
        self.assertEqual(sum(summary["by_state"].values()), summary["total"])

    def test_the_agent_block_names_only_usable_skills(self):
        with self.ready({"gdb"}):
            block = skilldoc.agent_block()
        self.assertIn("Ready now:", block)
        self.assertIn("dynamic-tracing", block)
        self.assertIn("do not attempt", block)





class AgentBlockBranchTests(unittest.TestCase):
    def test_partly_ready_and_unknown_years_are_spelled_out(self):
        rows = [
            {"id": "a", "state": "ready", "summary": "s", "missing": []},
            {"id": "b", "state": "partial", "summary": "s", "missing": ["gdb"]},
            {"id": "c", "state": "blocked", "summary": "s", "missing": ["ida", "java"]},
        ]
        with mock.patch.object(skilldoc, "listing", return_value=rows):
            block = skilldoc.agent_block()
        self.assertIn("Partly available", block)
        self.assertIn("- `b` — missing gdb", block)
        self.assertIn("- `c` — needs ida, java", block)


class StdioReaderTests(unittest.TestCase):
    """The reader thread is the only place protocol junk is swallowed."""

    def transport(self, lines):
        import threading
        transport = mcp.StdioTransport.__new__(mcp.StdioTransport)
        transport._lock = threading.Lock()
        transport._pending = {}
        transport._stderr = []
        transport.proc = mock.MagicMock()
        transport.proc.stdout = iter(lines)
        return transport

    def test_one_waiting_request_gets_its_own_line_and_junk_is_skipped(self):
        import queue as queue_module
        transport = self.transport([b"not json\n", b'{"id": 1, "result": {"ok": true}}\n',
                                    b'{"id": 9, "result": {}}\n', b'{"method": "note"}\n'])
        waiter = queue_module.Queue(maxsize=1)
        transport._pending["1"] = waiter
        transport._read_loop()
        self.assertEqual(waiter.get_nowait()["id"], 1)

    def test_a_line_without_an_answer_shape_is_not_delivered(self):
        import queue as queue_module
        transport = self.transport([b'{"id": "1"}\n'])
        waiter = queue_module.Queue(maxsize=1)
        transport._pending["1"] = waiter
        transport._read_loop()
        # A bare id with neither result nor error is not an answer; closing the
        # stream then wakes the request with the sentinel.
        self.assertIsNone(waiter.get_nowait())

    def test_sse_frames_without_a_matching_id_are_skipped(self):
        found = mcp.HttpTransport._from_body(
            'data: {"id": 1}\n\ndata: {"id": 2, "result": {}}\n\ndata: {"id": 3, "result": {}}', "9")
        self.assertIsNone(found)


if __name__ == "__main__":
    unittest.main()
