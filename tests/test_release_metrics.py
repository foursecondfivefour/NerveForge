import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ApiDocTests(unittest.TestCase):
    """docs/API.md and docs/ru/API.md are generated from the route table."""

    def setUp(self):
        self.gen = load_script("gen_api_doc")

    def test_committed_doc_matches_the_route_table(self):
        for lang, rel in (("en", "docs/API.md"), ("ru", "docs/ru/API.md")):
            with self.subTest(lang=lang):
                expected = self.gen.build(lang)
                actual = (ROOT / rel).read_text(encoding="utf-8")
                self.assertEqual(actual, expected,
                                 f"{rel} устарел: запустите python3 scripts/gen_api_doc.py")

    def test_both_languages_cover_the_same_routes(self):
        en = self.gen.build("en")
        ru = self.gen.build("ru")
        self.assertEqual(en.count("\n| `"), ru.count("\n| `"))
        self.assertIn("Switch tunnel", en)
        self.assertIn("Переключить туннель", ru)

    def test_every_route_has_a_description(self):
        from nerveforge.http.app import build_routes_only

        missing = [route.name for route in build_routes_only().routes
                   if route.name not in self.gen.DESCRIPTIONS]
        self.assertEqual(missing, [], f"маршруты без описания: {missing}")

    def test_public_routes_are_marked_as_such(self):
        from nerveforge.http.app import build_routes_only

        public = {route.name for route in build_routes_only().routes if route.public}
        # admin_hint is public on purpose: it discloses the loopback port, which
        # the docs already print, and never the token.
        self.assertLessEqual(public, {"panel", "docs", "agent_prompt", "health", "public_asset",
                                      "public_upload", "public_media", "public_docs",
                                      "public_archive", "public_asset_preflight",
                                      "public_upload_preflight", "public_media_preflight",
                                      "public_docs_preflight", "public_archive_preflight",
                                      "admin_hint"})
        # The drop box is public, everything that can read or change state is not.
        self.assertNotIn("workspace", public)
        self.assertNotIn("full_access_run", public)
        self.assertNotIn("tunnel_config", public)

    def test_doc_lists_the_tunnel_switch(self):
        text = self.gen.build()
        self.assertIn("/api/tunnel/config", text)
        self.assertIn("202", text)


class VersionConsistencyTests(unittest.TestCase):
    def setUp(self):
        self.bump = load_script("bump_version")

    def test_every_artifact_agrees_with_the_source_of_truth(self):
        source = self.bump.read_source_version()
        versions = self.bump.current_versions()
        mismatched = {path: value for path, value in versions.items() if value != source}
        self.assertEqual(mismatched, {}, f"версии расходятся с {source}")

    def test_docstring_states_the_expected_artifacts(self):
        text = (ROOT / "scripts" / "bump_version.py").read_text(encoding="utf-8")
        self.assertIn("CHANGELOG.md", text)


if __name__ == "__main__":
    unittest.main()


class BilingualDocsTests(unittest.TestCase):
    """English is the default; Russian mirrors it under docs/ru/."""

    def setUp(self):
        self.docs = load_script("check_docs")

    def test_every_document_has_a_russian_counterpart(self):
        for en, ru in self.docs.PAIRS:
            with self.subTest(document=en):
                self.assertTrue((ROOT / en).exists(), f"нет {en}")
                self.assertTrue((ROOT / ru).exists(), f"нет {ru}")

    def test_nothing_is_left_without_a_pair(self):
        errors = []
        self.docs.check_ru_only(errors)
        self.docs.check_en_only(errors)
        self.assertEqual(errors, [])

    def test_switchers_links_and_code_blocks_agree(self):
        errors = []
        for en, ru in self.docs.PAIRS:
            self.docs.check_pair(en, ru, errors)
        self.assertEqual(errors, [])

    def test_relative_links_resolve(self):
        errors = []
        self.docs.check_all_links(errors)
        self.assertEqual(errors, [])

    def test_checker_reports_a_broken_link(self):
        from tempfile import mkdtemp

        broken = Path(mkdtemp()) / "README.md"
        broken.write_text("# T\n\n[a](does-not-exist.md)\n", encoding="utf-8")
        errors = []
        self.docs.check_links(broken, errors)
        self.assertTrue(any("битая ссылка" in error for error in errors))

    def test_test_count_claim_matches_the_suite(self):
        errors = []
        self.docs.check_test_count(errors)
        self.assertEqual(errors, [])

    def test_checker_reports_a_missing_translation(self):
        errors = []
        self.docs.check_pair("README.md", "docs/ru/DOES-NOT-EXIST.md", errors)
        self.assertTrue(any("отсутствует" in error for error in errors))

    def test_english_is_the_default_readme(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("**English** · [Русский](docs/ru/README.md)", text)
        # The canonical readme must not be the Russian one.
        self.assertNotIn("Руководство пользователя", text)

    def test_pyproject_points_at_the_english_readme(self):
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('readme = "README.md"', text)
