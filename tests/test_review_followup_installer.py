"""Review follow-up 4: downloader messages, layering, installer start and steps."""
import ast
import os
import stat
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.core import upload  # noqa: E402
from nerveforge.installer import actions, apps, detect  # noqa: E402
from nerveforge.installer.steps import Outcome, Step, StepContext  # noqa: E402
from nerveforge.tunnel import install as tunnel_install  # noqa: E402

JADX_URL = "https://github.com/skylot/jadx/releases/download/v1.5.0/jadx-1.5.0.zip"


class DownloaderMessageTests(unittest.TestCase):
    def test_a_failed_tool_download_names_the_tool(self):
        error = urllib.error.HTTPError(JADX_URL, 404, "Not Found", {}, None)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(tunnel_install.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(tunnel_install.InstallError) as caught:
                tunnel_install.download_to(JADX_URL, Path(tmp) / "a.zip", sha256="0" * 64)
        self.assertIn("jadx", str(caught.exception))
        self.assertNotIn("cloudflared", str(caught.exception))

    def test_labels(self):
        self.assertEqual(tunnel_install._label(JADX_URL), "jadx")
        self.assertEqual(tunnel_install._label(
            "https://api.github.com/repos/cloudflare/cloudflared/releases/latest"), "cloudflared")
        self.assertEqual(tunnel_install._label("https://example.test/x"), "файл")


class LayeringTests(unittest.TestCase):
    def test_lower_layers_do_not_import_the_http_package(self):
        offenders = []
        for layer in ("core", "services", "toolkit", "tunnel"):
            for path in (ROOT / "src" / "nerveforge" / layer).rglob("*.py"):
                for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                    if isinstance(node, ast.ImportFrom) and node.level and \
                            (node.module or "").split(".")[0] == "http":
                        offenders.append(f"{path.relative_to(ROOT)}: {node.module}")
        self.assertEqual(offenders, [])

    def test_public_kinds_is_still_served_from_the_route_module(self):
        from nerveforge.http.routes import public_upload
        self.assertIs(public_upload.public_kinds, upload.public_kinds)

    def test_a_limit_under_a_gibibyte_is_not_zero(self):
        small = {"text": upload.UploadKind("text", frozenset({".txt"}), 64 * 1024)}
        with mock.patch.dict(upload.KINDS, small, clear=True):
            self.assertEqual(upload.public_kinds()["text"]["limit_human"], "64 KiB")
        self.assertEqual(upload._human(5 * 1024 ** 3), "5 GiB")


class StartTests(unittest.TestCase):
    def test_a_checkout_without_run_py_starts_with_src_on_the_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / "src" / "nerveforge"
            package.mkdir(parents=True)
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "__main__.py").write_text(
                "import pathlib, sys\n"
                "pathlib.Path(sys.argv[0]).parents[2].joinpath('started').write_text('yes')\n",
                encoding="utf-8")
            info = detect.PythonInfo(sys.executable, tuple(sys.version_info[:3]))
            ctx = StepContext(answers={"tunnel": "auto"}, root=root, python=lambda: info)
            ctx.say = lambda *_: None
            env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
            with mock.patch.dict(os.environ, env, clear=True):
                step = apps.start_bridge(ctx, Step("start", "Start"))
            self.assertIs(step.outcome, Outcome.DONE, step.detail)
            self.assertEqual((root / "started").read_text(), "yes")


class StepTests(unittest.TestCase):
    def test_running_as_admin_is_a_warning_not_a_fatal_state(self):
        info = detect.PythonInfo(sys.executable, tuple(sys.version_info[:3]))
        ctx = StepContext(answers={"tunnel": "none"}, python=lambda: info)
        with mock.patch.object(detect, "admin", return_value=True):
            step = actions.check_elevation(ctx, Step("elevation", "Rights"))
        self.assertIs(step.outcome, Outcome.SKIP)
        self.assertFalse(step.fatal)

    def test_one_make_executable_that_keeps_the_mode(self):
        self.assertIs(actions.make_executable, apps.make_executable)
        if os.name == "nt":
            return
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "nerveforge"
            target.write_text("x", encoding="utf-8")
            target.chmod(0o600)
            apps.make_executable(target)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o711)

    def test_the_tunnel_step_reports_the_installed_version(self):
        info = detect.PythonInfo(sys.executable, tuple(sys.version_info[:3]))
        ctx = StepContext(answers={"tunnel": "cloudflared", "install_tunnel": True},
                          python=lambda: info)
        release = tunnel_install.Release(tag="resolved", name="cloudflared-linux-amd64",
                                         url="https://x", sha256="0" * 64, size=1)
        with mock.patch.object(detect, "tunnel_clients",
                               return_value={"cloudflared": None, "tailscale": None}), \
                mock.patch.object(tunnel_install, "resolve_release", return_value=release), \
                mock.patch.object(tunnel_install, "install",
                                  return_value={"version": "2024.12.2", "path": "/x"}):
            step = actions.install_tunnel(ctx, Step("tunnel-install", "Download"))
        self.assertIn("2024.12.2", step.detail)


if __name__ == "__main__":
    unittest.main()
