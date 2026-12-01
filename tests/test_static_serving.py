"""The panel is served from a directory, so containment must be provable.

Before the panel refactor the server served exactly two hardcoded filenames.
That was safe but made every new asset a server change. Serving a directory
instead is only acceptable if traversal, absolute paths and unknown extensions
are rejected at the boundary — those are the cases pinned here.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nerveforge.http.routes import system as system_routes


class StaticContainmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "ui").mkdir()
        (self.root / "app.js").write_text("export const x = 1;\n", encoding="utf-8")
        (self.root / "ui" / "shell.js").write_text("export const y = 2;\n", encoding="utf-8")
        (self.root / "app.css").write_text(":root{}\n", encoding="utf-8")
        self.outside = Path(self.tmp.name).parent / "nf-outside-secret.js"
        self.outside.write_text("secret\n", encoding="utf-8")

    def tearDown(self):
        self.outside.unlink(missing_ok=True)
        self.tmp.cleanup()

    def test_nested_assets_are_served_with_the_right_type(self):
        target, content_type = system_routes._static_file(self.root, "ui/shell.js")
        self.assertEqual(target, (self.root / "ui" / "shell.js").resolve())
        self.assertEqual(content_type, "text/javascript; charset=utf-8")

    def test_traversal_and_absolute_paths_are_rejected(self):
        probes = ("../app.js", "../../etc/passwd", "ui/../../app.js", "/etc/passwd",
                  "app.js/../app.js", "..", ".")
        for probe in probes:
            with self.subTest(probe=probe):
                self.assertIsNone(system_routes._static_file(self.root, probe))

    def test_unknown_extensions_are_not_served(self):
        (self.root / "secrets.env").write_text("TOKEN=1\n", encoding="utf-8")
        (self.root / "run.py").write_text("print(1)\n", encoding="utf-8")
        for probe in ("secrets.env", "run.py", "app.js.txt"):
            with self.subTest(probe=probe):
                self.assertIsNone(system_routes._static_file(self.root, probe))

    def test_symlink_escaping_the_root_is_rejected(self):
        link = self.root / "escape.js"
        try:
            link.symlink_to(self.outside)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"symlinks unavailable: {error}")
        self.assertIsNone(system_routes._static_file(self.root, "escape.js"))

    def test_panel_route_is_public_and_covers_the_static_prefixes(self):
        from nerveforge.http.app import build_routes_only
        table = build_routes_only()
        route = next(item for item in table.routes if item.name == "panel")
        self.assertTrue(route.public)
        self.assertIn("/static/", route.prefixes)
        self.assertIn("/assets/", route.prefixes)
        self.assertTrue(route.matches("/static/ui/shell.js"))
        self.assertTrue(route.matches("/"))
        self.assertFalse(route.matches("/api/state"))


if __name__ == "__main__":
    unittest.main()
