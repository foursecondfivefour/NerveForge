"""Guards for the panel: structure, local-only assets and the no-hardcode rules.

The panel is a set of ES modules under ``static/ui/`` served from one entry
point. These tests do not run a browser; they pin the properties a browser
cannot tell you about in review — that nothing is loaded from the network, that
the server owns the port and the passphrase, and that both languages stay
complete.
"""
import json
import re
import shutil
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
UI = STATIC / "ui"


def js_files():
    return sorted(STATIC.rglob("*.js"))


def js_source():
    """Every panel module concatenated, for whole-panel assertions."""
    return "\n".join(path.read_text(encoding="utf-8") for path in js_files())


class PanelMarkup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.assets = []
        self.module_scripts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids.append(attrs["id"])
        for name in ("src", "href"):
            value = attrs.get(name, "")
            if tag in ("script", "link") and value:
                self.assets.append(value)
        if tag == "script" and attrs.get("type") == "module":
            self.module_scripts.append(attrs.get("src", ""))


class PanelStructureTests(unittest.TestCase):
    def setUp(self):
        self.parser = PanelMarkup()
        self.parser.feed((STATIC / "index.html").read_text(encoding="utf-8"))

    def test_entry_point_is_one_module_script(self):
        self.assertEqual(self.parser.module_scripts, ["/static/app.js"])

    def test_stylesheets_exist_and_load_in_order(self):
        css = [a for a in self.parser.assets if a.endswith(".css")]
        self.assertEqual(css, [
            "/static/ui/tokens.css", "/static/ui/base.css",
            "/static/ui/layout.css", "/static/ui/views.css",
        ])
        for asset in css:
            self.assertTrue((ROOT / asset.lstrip("/")).is_file(), asset)

    def test_panel_assets_are_local(self):
        external = [a for a in self.parser.assets if a.startswith(("http://", "https://", "//"))]
        self.assertEqual(external, [])
        self.assertIn("/assets/nerveforge-mark.png", self.parser.assets)

    def test_every_module_import_resolves(self):
        missing = []
        for path in js_files():
            text = path.read_text(encoding="utf-8")
            for spec in re.findall(r"from\s+'([^']+)'", text):
                if not spec.startswith("."):
                    continue
                target = (path.parent / spec).resolve()
                if not target.is_file():
                    missing.append(f"{path.relative_to(ROOT).as_posix()} -> {spec}")
        self.assertEqual(missing, [], missing)

    def test_javascript_passes_node_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        for path in js_files():
            with self.subTest(path=path.relative_to(ROOT).as_posix()):
                result = subprocess.run([node, "--check", str(path)], capture_output=True,
                                        text=True, encoding="utf-8", errors="replace")
                self.assertEqual(result.returncode, 0, result.stderr)


class PanelWarningsTests(unittest.TestCase):
    def test_panel_still_warns_about_anonymous_upload(self):
        markup = (STATIC / "index.html").read_text(encoding="utf-8")
        modules = js_source()
        # The warning moved from static markup into the overview view, which is
        # rendered by JavaScript: both languages must keep saying it.
        self.assertIn("Публичная загрузка текстовых файлов включена без токена", modules)
        self.assertIn("Anonymous text upload is enabled without a token", modules)
        self.assertIn("/api/public/scripts", modules)
        self.assertNotIn("Unity", markup)
        self.assertNotIn("Unity", modules)


class FrontendNoHardcodeTests(unittest.TestCase):
    """The panel must learn the admin port and passphrase from /api/quick."""

    def setUp(self):
        self.js = js_source()
        self.html = (STATIC / "index.html").read_text(encoding="utf-8")

    def test_phrase_is_not_hardcoded_in_the_client(self):
        self.assertNotIn("yesiknow", self.js)
        self.assertNotIn("yesiknow", self.html)

    def test_admin_port_comes_from_the_server(self):
        self.assertIn("local_admin_url", self.js)
        fallbacks = re.findall(r"127\.0\.0\.1:(\d+)", self.js)
        self.assertEqual(fallbacks, [], "the panel must not carry a port fallback")

    def test_client_only_calls_the_api_through_the_transport(self):
        """One call site, whatever the platform does to line endings.

        Splitting on lines made this Windows-only failure: the transport passes
        its options on continuation lines, so counting per-line matches depends
        on how the checkout represents newlines. Count occurrences in each file
        instead, which is what the rule actually means.
        """
        # as_posix(): str(Path) uses backslashes on Windows, which made the key
        # comparison below fail on that runner while passing on Linux.
        call_sites = {
            path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8").count("fetch(")
            for path in js_files()
        }
        call_sites = {name: count for name, count in call_sites.items() if count}
        self.assertEqual(
            list(call_sites), ["static/ui/core/api.js"],
            f"unexpected call sites {call_sites}; files={[str(p.relative_to(ROOT)) for p in js_files()]}",
        )
        self.assertEqual(call_sites["static/ui/core/api.js"], 1)

    def test_no_innerhtml_with_interpolated_values(self):
        offenders = []
        for path in js_files():
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if "innerHTML" in line and ("${" in line or "+" in line):
                    offenders.append(f"{path.relative_to(ROOT)}:{number}")
        self.assertEqual(offenders, [], "values must become text nodes, not markup")


class I18nTests(unittest.TestCase):
    """Both languages must stay complete; English is canonical."""

    @classmethod
    def setUpClass(cls):
        node = shutil.which("node")
        if not node:
            raise unittest.SkipTest("node is not installed")
        script = (
            "globalThis.document = { documentElement: {} };\n"
            "import('./static/ui/core/i18n.js').then(({ createI18n }) => {\n"
            "  const i18n = createI18n();\n"
            "  console.log(JSON.stringify({ keys: i18n.keys(), ru: i18n.missing('ru'),\n"
            "    en: i18n.missing('en'),\n"
            "    enText: i18n.t('access.title'), ruText: (i18n.setLocale('ru'), i18n.t('access.title')) }));\n"
            "});\n"
        )
        result = subprocess.run([node, "--input-type=module", "-e", script], cwd=ROOT,
                                capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode:
            raise AssertionError(result.stderr)
        cls.data = json.loads(result.stdout.strip().splitlines()[-1])

    def test_no_locale_is_missing_keys(self):
        self.assertEqual(self.data["ru"], [])
        self.assertEqual(self.data["en"], [])

    def test_english_is_the_default(self):
        self.assertEqual(self.data["enText"], "Full access")
        self.assertEqual(self.data["ruText"], "Полный доступ")

    def test_translation_catalogue_is_substantial(self):
        self.assertGreaterEqual(len(self.data["keys"]), 100)


class DesignTokenTests(unittest.TestCase):
    """No component may invent a colour: tokens.css is the only source."""

    def test_no_raw_colour_outside_tokens(self):
        offenders = []
        for path in sorted(UI.glob("*.css")):
            if path.name == "tokens.css":
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"(?<!#)#[0-9a-fA-F]{3,8}\b", line) and "--c-" not in line:
                    offenders.append(f"{path.name}:{number}: {line.strip()}")
        self.assertEqual(offenders, [], offenders)

    def test_both_themes_define_the_same_colour_tokens(self):
        """Every colour must exist in both themes.

        Geometry and type are theme-independent and live only in the base block,
        so they are deliberately not compared: only colours have to be restated
        for a light background, and a missing one is an invisible control.
        """
        css = (UI / "tokens.css").read_text(encoding="utf-8")
        blocks = css.split(':root[data-theme="light"]')
        self.assertEqual(len(blocks), 2, "tokens.css must define a dark and a light block")
        colours = lambda block: {  # noqa: E731 - a one-line extractor reads better
            name for name in re.findall(r"(--c-[a-z0-9-]+)\s*:", block)
        }
        dark, light = colours(blocks[0]), colours(blocks[1])
        self.assertEqual(sorted(dark - light), [], "light theme misses colours")
        self.assertEqual(sorted(light - dark), [], "light theme invents colours")
        self.assertGreaterEqual(len(dark), 20)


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


class TunnelAndPhraseUsabilityTests(unittest.TestCase):
    """Two failures that made the panel look broken to the operator.

    Both were invisibility, not absence: the reason a tunnel switch failed only
    reached a file on disk, and the passphrase only reached a password field's
    placeholder.
    """

    def setUp(self):
        self.js = js_source()
        self.overview = (STATIC / "ui" / "views" / "overview.js").read_text(encoding="utf-8")
        self.controller = (STATIC / "ui" / "core" / "controller.js").read_text(encoding="utf-8")

    def test_passphrase_is_rendered_as_text_not_only_as_a_placeholder(self):
        self.assertIn("faPhraseValue", self.overview,
                      "the phrase needs an element of its own; a placeholder is invisible")
        self.assertIn("paintPhrase", self.overview)
        self.assertNotIn("sentence.placeholder = now.phrase", self.overview.replace(
            "if (!sentence.value) sentence.placeholder = now.phrase", ""),
            "the phrase must not be the only use of the placeholder")

    def test_passphrase_is_still_never_hardcoded(self):
        self.assertNotIn("yesiknow", self.js)
        self.assertIn("now.phrase", self.overview, "it comes from /api/quick")

    def test_tunnel_error_is_rendered_and_kept_after_the_toast(self):
        self.assertIn("tunnelError", self.overview)
        self.assertIn("paintError", self.overview)
        # The persistent line is refreshed from state, not only from the click.
        paint = self.overview.split("function paint()", 1)[1]
        self.assertIn("paintError(tunnel.error", paint)

    def test_a_missing_provider_is_reported_before_any_request(self):
        section = self.overview.split("applyBtn.addEventListener", 1)[1].split("const tunnelError", 1)[0]
        self.assertIn("capabilities", section)
        self.assertIn("tunnel.missing", section)

    def test_switch_waits_fifteen_seconds_not_thirty_and_surfaces_the_error(self):
        body = self.controller.split("async function switchTunnel", 1)[1].split("/* --------------------------------------------------------------", 1)[0]
        self.assertIn("attempt < 15", body)
        self.assertIn("current.error", body, "a reported failure must end the wait")
        self.assertIn("tunnel.error", body)

    def test_i18n_carries_the_new_strings_in_both_languages(self):
        for key in ("tunnel.missing", "tunnel.error", "tunnel.timeout",
                    "access.phraseShow", "access.phraseHide", "access.phraseHint"):
            self.assertIn(f"'{key}'", self.js, key)


class BootstrapAndAdminAccessTests(unittest.TestCase):
    """A fresh browser must be able to obtain a token on its own.

    The panel used to bootstrap from a base URL that only /api/quick fills in,
    and /api/quick needs the token. The first attempt went to the empty base
    (same-origin :8766/bootstrap, a 404), and every request after it was
    ``unauthorized`` — which the operator saw as "my passphrase is rejected".
    """

    def setUp(self):
        self.api = (STATIC / "ui" / "core" / "api.js").read_text(encoding="utf-8")
        self.shell = (STATIC / "ui" / "shell.js").read_text(encoding="utf-8")
        self.controller = (STATIC / "ui" / "core" / "controller.js").read_text(encoding="utf-8")

    def test_bootstrap_uses_a_public_hint_route(self):
        self.assertIn("/api/admin-hint", self.api)
        self.assertIn("local_admin_url", self.api)

    def test_bootstrap_tries_more_than_one_route(self):
        body = self.api.split("async bootstrapToken()", 1)[1].split("return '';", 1)[0]
        self.assertGreaterEqual(body.count("attempts.push"), 2,
                                "one route is not enough: the listener may be unreachable")

    def test_panel_does_not_pick_a_port_itself(self):
        self.assertNotRegex(self.api, r"127\.0\.0\.1:\d+")
        self.assertIn("local_admin_url", self.api, "the server owns the address")

    def test_unauthorized_is_explained_and_points_at_settings(self):
        self.assertIn("describeUnauthorized", self.api)
        self.assertIn("auth.unauthorized", self.api)
        self.assertIn("auth.tokenMissing", self.shell)

    def test_arming_falls_back_when_the_admin_listener_is_unreachable(self):
        body = self.controller.split("async function postFullAccess", 1)[1].split("async function arm", 1)[0]
        self.assertIn("api.admin", body)
        self.assertIn("api.request", body, "same-origin route is the fallback")
        self.assertIn("error.status === 401", body,
                      "a rejected token must surface, not be retried elsewhere")

    def test_admin_listener_allows_the_panel_origin_in_csp(self):
        """connect-src 'self' blocked the panel's very first admin call."""
        import sys

        sys.path.insert(0, str(ROOT / "src"))
        from nerveforge.http import base_handler

        class Panel(base_handler.BaseJsonHandler):
            connect_sources = ("http://127.0.0.1:8766",)

        handler = Panel.__new__(Panel)
        policy = handler.security_headers()["Content-Security-Policy"]
        self.assertIn("connect-src 'self' http://127.0.0.1:8766;", policy)
        # Everything else in the policy must survive the edit.
        for directive in ("default-src 'self'", "script-src 'self'", "object-src 'none'",
                          "frame-ancestors 'none'", "form-action 'none'"):
            self.assertIn(directive, policy)

    def test_strict_policy_is_untouched_without_extra_sources(self):
        import sys

        sys.path.insert(0, str(ROOT / "src"))
        from nerveforge.http import base_handler

        class Plain(base_handler.BaseJsonHandler):
            pass

        handler = Plain.__new__(Plain)
        self.assertIn("connect-src 'self';",
                      handler.security_headers()["Content-Security-Policy"])


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.path = ROOT / "setup_windows.ps1"
        self.installer = self.path.read_text(encoding="utf-8-sig")

    def test_windows_installer_requires_explicit_dependency_opt_in(self):
        self.assertTrue(self.path.read_bytes().startswith(b"\xef\xbb\xbf"),
                        "Windows PowerShell requires a UTF-8 BOM for Russian text")
        self.assertIn("[switch]$InstallMissing", self.installer)
        self.assertIn("Введите Y для подтверждения", self.installer)
        self.assertIn("NERVEFORGE_WORKSPACE", self.installer)
        self.assertIn("Administrator", self.installer)
        self.assertIn("RUN AS ADMIN", self.installer)
        self.assertIn("chr(46)", self.installer,
                      "Avoid PowerShell native-argument quote stripping in the Python -c probe")

    def test_windows_installer_can_install_a_tunnel_client(self):
        """The old script told the operator to install cloudflared and stopped.

        That is the state the live machine was in, so the switch in the panel had
        nothing to talk to. The installer now offers the package, still only
        after an explicit answer.
        """
        self.assertIn("[switch]$InstallTunnel", self.installer)
        self.assertIn("Cloudflare.cloudflared", self.installer)
        self.assertIn("Tailscale.Tailscale", self.installer)
        # Nothing is installed without an answer from the operator.
        for marker in ("Установите cloudflared вручную или запустите с -InstallTunnel",
                       "Установите Tailscale вручную или запустите с -InstallTunnel"):
            self.assertIn(marker, self.installer)

    def test_windows_installer_reports_a_reason_for_every_stop(self):
        """No silent exits: each failure path names what is missing or wrong."""
        for message in ("Python 3.10+ не найден", "Нужен абсолютный путь",
                        "Рабочая папка не выбрана", "winget.exe не найден"):
            self.assertIn(message, self.installer, message)

    def test_windows_installer_blocks_are_balanced(self):
        """A cheap structural check: PowerShell is not available on CI."""
        lines = self.installer.splitlines()
        self.assertEqual(self.installer.count("<#"), self.installer.count("#>"))
        depth = 0
        for number, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            quote = None
            for ch in line:
                if quote:
                    if ch == quote:
                        quote = None
                elif ch in "\"'":
                    quote = ch
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    self.assertGreaterEqual(depth, 0, f"unbalanced '}}' on line {number}")
        self.assertEqual(depth, 0, "unbalanced braces in setup_windows.ps1")


if __name__ == "__main__":
    unittest.main()
