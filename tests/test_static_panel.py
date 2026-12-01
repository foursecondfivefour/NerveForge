import re
import unittest
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PanelMarkup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.assets = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids.append(attrs["id"])
        for name in ("src", "href"):
            value = attrs.get(name, "")
            if tag in ("script", "link") and value:
                self.assets.append(value)


class StaticPanelTests(unittest.TestCase):
    def test_javascript_element_references_exist_and_ids_are_unique(self):
        parser = PanelMarkup()
        parser.feed((ROOT / "static" / "index.html").read_text(encoding="utf-8"))
        script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        referenced = set(re.findall(r"\$\('([^']+)'\)", script))
        counts = Counter(parser.ids)
        self.assertFalse(referenced - set(parser.ids), referenced - set(parser.ids))
        self.assertEqual([item for item, count in counts.items() if count > 1], [])

    def test_windows_installer_requires_explicit_dependency_opt_in(self):
        installer_path = ROOT / "setup_windows.ps1"
        self.assertTrue(installer_path.read_bytes().startswith(b"\xef\xbb\xbf"), "Windows PowerShell requires a UTF-8 BOM for Russian text")
        installer = installer_path.read_text(encoding="utf-8-sig")
        self.assertIn("[switch]$InstallMissing", installer)
        self.assertIn("Введите Y для подтверждения", installer)
        self.assertIn("NERVEFORGE_WORKSPACE", installer)
        self.assertIn("Administrator", installer)
        self.assertIn("RUN AS ADMIN", installer)
        self.assertIn("chr(46)", installer, "Avoid PowerShell native-argument quote stripping in the Python -c probe")

    def test_panel_warns_about_always_on_anonymous_upload(self):
        markup = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Публичная загрузка текстовых файлов включена без токена", markup)
        self.assertIn("см. GET /api/quick", markup)
        self.assertIn("/api/public/scripts", markup)
        self.assertNotIn("Unity", markup)

    def test_panel_assets_are_local(self):
        parser = PanelMarkup()
        parser.feed((ROOT / "static" / "index.html").read_text(encoding="utf-8"))
        external = [asset for asset in parser.assets if asset.startswith(("http://", "https://", "//"))]
        self.assertEqual(external, [])
        for asset in ("/static/app.css", "/static/app.js", "/assets/nerveforge-mark.png"):
            self.assertIn(asset, parser.assets)


if __name__ == "__main__":
    unittest.main()

class FrontendNoHardcodeTests(unittest.TestCase):
    """The panel must learn the admin port and phrase from /api/quick."""

    def setUp(self):
        self.js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")

    def test_phrase_is_not_hardcoded_in_the_client(self):
        self.assertNotIn("yesiknow", self.js)
        self.assertNotIn("yesiknow", self.html)

    def test_admin_port_comes_from_the_server(self):
        self.assertIn("quick.local_admin_url", self.js)
        self.assertEqual(self.js.count(":8767"), 1, "only the documented fallback may mention the port")

    def test_client_uses_only_same_origin_and_admin_loopback(self):
        for line in self.js.splitlines():
            if "fetch(" in line and "http" in line:
                self.assertIn("ADMIN_URL", line, line)

    def test_javascript_passes_node_check(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        result = subprocess.run([node, "--check", str(ROOT / "static" / "app.js")],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_every_dollar_id_exists_in_markup(self):
        import re
        ids = set(re.findall(r'id="([^"]+)"', self.html))
        used = set(re.findall(r"\$\('([^']+)'\)", self.js))
        missing = sorted(used - ids)
        self.assertEqual(missing, [], f"app.js references missing ids: {missing}")


class QuickShapeTests(unittest.TestCase):
    def test_quick_exposes_frontend_contract(self):
        import sys
        sys.path.insert(0, str(ROOT / "src"))
        from nerveforge import bridge
        quick = bridge.quick_state()
        for key in ("version", "platform", "tunnel", "full_access", "limits",
                    "local_admin_port", "local_admin_url", "phrase", "capabilities"):
            self.assertIn(key, quick)
        self.assertTrue(quick["local_admin_url"].startswith("http://127.0.0.1:"))
        self.assertEqual(quick["local_admin_url"].rsplit(":", 1)[-1], str(quick["local_admin_port"]))
