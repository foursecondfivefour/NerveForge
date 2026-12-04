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
STATIC = ROOT / "src" / "nerveforge" / "static"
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
            self.assertTrue((STATIC / asset[len("/static/"):]).is_file(), asset)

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
            list(call_sites), ["src/nerveforge/static/ui/core/api.js"],
            f"unexpected call sites {call_sites}; files={[str(p.relative_to(ROOT)) for p in js_files()]}",
        )
        self.assertEqual(call_sites["src/nerveforge/static/ui/core/api.js"], 1)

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
            "import('./src/nerveforge/static/ui/core/i18n.js').then(({ createI18n }) => {\n"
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
                    "local_admin_port", "local_admin_url", "capabilities"):
            self.assertIn(key, quick)
        # 8.9.0 removed it: the passphrase reaches the panel over loopback only.
        self.assertNotIn("phrase", quick)
        self.assertTrue(quick["local_admin_url"].startswith("http://127.0.0.1:"))
        self.assertEqual(quick["local_admin_url"].rsplit(":", 1)[-1], str(quick["local_admin_port"]))


class PassphraseRotationTests(unittest.TestCase):
    """8.11.0: the phrase is per installation and the panel can rotate it."""

    def setUp(self):
        self.overview = (STATIC / "ui" / "views" / "overview.js").read_text(encoding="utf-8")
        self.controller = (STATIC / "ui" / "core" / "controller.js").read_text(encoding="utf-8")
        self.i18n = (STATIC / "ui" / "core" / "i18n.js").read_text(encoding="utf-8")

    def test_the_card_offers_a_change_control(self):
        self.assertIn("faChangeBtn", self.overview)
        self.assertIn("faChangeCurrent", self.overview, "the current value must be asked for")
        self.assertIn("faChangeNew", self.overview)

    def test_the_controller_posts_to_the_route(self):
        self.assertIn("/api/full-access/passphrase", self.controller)
        self.assertIn("changePhrase", self.controller)

    def test_both_languages_explain_the_change(self):
        for key in ("access.change", "access.changeCurrent", "access.changeNew",
                    "access.changeHint", "access.changeDone"):
            self.assertEqual(self.i18n.count(f"'{key}'"), 2, f"{key} needs RU and EN")

    def test_the_old_value_is_not_kept_in_the_store_after_a_change(self):
        body = self.controller.split("async function changePhrase", 1)[1].split("async function", 1)[0]
        self.assertIn("store.update", body)
        self.assertRegex(body, r"phrase: (String\()?next")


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
        self.assertIn("now.phrase", self.overview, "it comes from the loopback bootstrap")
        self.assertNotIn("quick.phrase", self.controller,
                         "the public /api/quick answer must not carry the passphrase anymore")
        self.assertIn("bootstrapSession", self.controller)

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


class DownloadedSkillsPanelTests(unittest.TestCase):
    """The update flow has to be reachable, honest, and impossible to trigger
    by accident or by a timer.

    These read the modules rather than run a browser, because the properties
    that matter here are structural: which route a button calls, whether a
    check can write anything, and whether any code path reaches the network
    without a person pressing something.
    """

    def setUp(self):
        self.view = (UI / "views" / "skills.js").read_text(encoding="utf-8")
        self.controller = (UI / "core" / "controller.js").read_text(encoding="utf-8")
        self.store = (UI / "core" / "store.js").read_text(encoding="utf-8")

    def test_both_buttons_call_the_two_routes(self):
        self.assertIn("/check-updates", self.controller)
        self.assertIn("/update`", self.controller)
        self.assertIn("skillCheck", self.view)
        self.assertIn("skillUpdate", self.view)

    def test_update_is_offered_only_after_a_check_says_so(self):
        section = self.view.split("function paintDownloaded", 1)[1].split("/* Sources from GitHub", 1)[0]
        self.assertIn("check.state === 'update'", section,
                      "the update button must be gated on a check result")

    def test_checking_cannot_write(self):
        body = self.controller.split("async function skillCheck", 1)[1].split("async function skillUpdate", 1)[0]
        self.assertNotIn("method: 'POST'", body)
        self.assertNotIn("loadSkills", body)

    def test_the_panel_never_checks_on_its_own(self):
        """The controller polls the bridge for its own state; it must not poll GitHub.

        `setInterval` is legitimate for `/api/quick` and the queues. What is not
        legitimate is a timer that calls `skillCheck` or `skillSources`: those
        are the two calls that leave the machine, and they belong behind a
        button.
        """
        for path in (UI / "views" / "skills.js", UI / "core" / "controller.js"):
            text = path.read_text(encoding="utf-8")
            for timer in ("setInterval", "setTimeout"):
                for line in text.splitlines():
                    if timer in line:
                        self.assertNotIn("skillCheck", line, f"{path.name}: {line.strip()}")
                        self.assertNotIn("skillSources", line, f"{path.name}: {line.strip()}")
        # And the view must not check while it paints.
        view = (UI / "views" / "skills.js").read_text(encoding="utf-8")
        paint = view.split("function paintDownloaded", 1)[1].split("/* Sources from GitHub", 1)[0]
        self.assertNotIn("controller.skillCheck(", paint.split("addEventListener")[0])

    def test_the_state_words_are_translated_in_both_languages(self):
        i18n = (UI / "core" / "i18n.js").read_text(encoding="utf-8")
        keys = ("skills.dlTitle", "skills.dlIntro", "skills.dlCheck", "skills.dlUpdate",
                "skills.dlCurrent", "skills.dlAvailable", "skills.dlBroken",
                "skills.dlUnknown", "skills.dlBackup", "skills.dlRemove")
        for key in keys:
            with self.subTest(key=key):
                self.assertEqual(i18n.count(f"'{key}'"), 2,
                                 f"{key} must exist in Russian and English")

    def test_a_backup_and_a_missing_source_are_shown_not_hidden(self):
        self.assertIn("skills.dlBackup", self.view)
        self.assertIn("skills.dlNoSource", self.view)

    def test_the_new_state_is_declared_in_the_store(self):
        for key in ("downloadedSkills", "skillChecks", "openSkill", "skillState"):
            self.assertIn(f"{key}:", self.store, key)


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
        body = self.api.split("async bootstrapSession()", 1)[1].split("return { token: '', phrase: '' };", 1)[0]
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


class PanelReviewRegressionTests(unittest.TestCase):
    """8.12.1: the panel review. Each test pins one bug that shipped.

    None of these needed a browser to find, only to notice: two screens were
    blank, two rail labels were raw keys, and the CSP silently dropped styles.
    """

    VIEWS = UI / "views"

    def setUp(self):
        self.shell = (UI / "shell.js").read_text(encoding="utf-8")
        self.i18n = (UI / "core" / "i18n.js").read_text(encoding="utf-8")

    def test_every_route_has_a_label_in_both_languages(self):
        routes = re.findall(r"\{ id: '([a-z]+)', group:", self.shell)
        self.assertIn("skills", routes)
        self.assertIn("mcp", routes)
        for route in routes:
            with self.subTest(route=route):
                self.assertEqual(self.i18n.count(f"'nav.{route}'"), 2,
                                 f"nav.{route} must exist in RU and EN, or the rail shows the key")

    def test_every_view_fills_the_container_it_is_given(self):
        """Skills ignored its section and MCP attached only the catalogue."""
        for path in sorted(self.VIEWS.glob("*.js")):
            text = path.read_text(encoding="utf-8")
            match = re.search(r"function mount\((\w+)\)", text)
            with self.subTest(view=path.name):
                self.assertIsNotNone(match, "mount must take the section the shell hands over")
                self.assertIn(f"fill({match.group(1)},", text,
                              "the view must put its markup into that section")

    def test_views_do_not_reach_the_server_while_mounting(self):
        """Mount runs at boot, before the token exists: requests there are 401s."""
        for path in sorted(self.VIEWS.glob("*.js")):
            text = path.read_text(encoding="utf-8")
            body = text.split("function mount(", 1)[1]
            body = body.split("\n  function ", 1)[0].split("\n  return {", 1)[0]
            # Event handlers defined inside mount are fine; direct calls are not.
            direct = [line.strip() for line in body.splitlines()
                      if re.match(r"\s{4}controller\.(load|refresh|mcp|skill)", line)]
            with self.subTest(view=path.name):
                self.assertEqual(direct, [], "load data in onShow, after the session is ready")

    def test_no_inline_style_attributes(self):
        """The CSP is style-src 'self': inline style attributes are dropped."""
        policy = (ROOT / "src" / "nerveforge" / "http" / "base_handler.py").read_text(encoding="utf-8")
        self.assertIn("style-src 'self';", policy)
        offenders = [f"{path.name}:{number}"
                     for path in js_files()
                     for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
                     if re.search(r"\bstyle:\s*'", line)]
        self.assertEqual(offenders, [], "use a class from the stylesheets instead")

    def test_css_only_uses_tokens_that_exist(self):
        """`var(--fg-dim)` resolved to nothing; every custom property must be defined."""
        sheets = {path.name: path.read_text(encoding="utf-8") for path in UI.glob("*.css")}
        defined = set()
        for text in sheets.values():
            defined.update(re.findall(r"(--[a-z0-9-]+)\s*:", text))
        missing = sorted({f"{name}: {token}" for name, text in sheets.items()
                          for token in re.findall(r"var\((--[a-z0-9-]+)", text)
                          if token not in defined})
        self.assertEqual(missing, [])

    def test_hidden_beats_component_display_rules(self):
        base = (UI / "base.css").read_text(encoding="utf-8")
        self.assertIn("[hidden] { display: none !important; }", base)

    def test_the_passphrase_is_never_a_placeholder(self):
        """A password field draws its placeholder in clear text."""
        overview = (self.VIEWS / "overview.js").read_text(encoding="utf-8")
        self.assertNotIn("placeholder = now.phrase", overview)
        self.assertIn("access.phrasePlaceholder", overview)

    def test_the_admin_url_getter_has_no_undeclared_fallback(self):
        api = (UI / "core" / "api.js").read_text(encoding="utf-8")
        self.assertNotIn("DEFAULT_ADMIN_URL", api)

    def test_settings_does_not_rebuild_itself_on_every_change(self):
        """The token field was wiped by the five-second request poll."""
        settings = (self.VIEWS / "settings.js").read_text(encoding="utf-8")
        paint = settings.split("function paint(", 1)[1].split("\n  }\n", 1)[0]
        self.assertNotIn("fill(", paint)
        self.assertNotIn("el(", paint)

    def test_a_rejected_token_is_told_apart_from_no_connection(self):
        controller = (UI / "core" / "controller.js").read_text(encoding="utf-8")
        self.assertIn("connectionStatus", controller)
        self.assertIn("connectionStatus === 401", self.shell)

    def test_the_mcp_screen_can_remove_and_restore(self):
        mcp = (self.VIEWS / "mcp.js").read_text(encoding="utf-8")
        self.assertNotIn("preset.configured", mcp, "presets carry no such flag")
        self.assertIn("configuredIds", mcp)
        self.assertIn("controller.mcpRollback", mcp)
        self.assertIn("mcp.undo", mcp)


if __name__ == "__main__":
    unittest.main()
