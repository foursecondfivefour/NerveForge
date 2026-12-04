"""Review stage 5 (runtime): bridge, shared state, limits, monitor, platform."""
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge import bridge, paths, platform_support, uzhas_manager  # noqa: E402
from nerveforge.config.monitor import ConfigMonitor  # noqa: E402
from nerveforge.core.limits import Limits  # noqa: E402
from nerveforge.http.base_handler import BaseJsonHandler  # noqa: E402
from nerveforge.service.state import ReceiverState  # noqa: E402
from nerveforge.services.full_access import FullAccessService  # noqa: E402
from nerveforge.services.phrase import PhraseStore  # noqa: E402


class RunnerLimitTests(unittest.TestCase):
    """A limit set through the API must reach the full-access runner."""

    def test_the_service_passes_its_current_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = ReceiverState()
            state.executor = MagicMock()
            service = FullAccessService(state, PhraseStore(Path(tmp)))
            state.set_limits(max_output=1234, max_command=5678)
            state.arm_uzhas(True, 600)
            self.addCleanup(state.disarm_uzhas_locked)
            state.uzhas_jobs["j"] = {"id": "j", "status": "queued", "created_at": 0}
            with patch.object(uzhas_manager, "run", return_value={"status": "done"}) as run:
                service.execute("j", "echo hi", 5, False, "sh", MagicMock(is_set=lambda: False))
        self.assertEqual(run.call_args.kwargs["max_output"], 1234)
        self.assertEqual(run.call_args.kwargs["max_command"], 5678)

    def test_shorten_honours_the_given_limit(self):
        self.assertEqual(uzhas_manager._shorten("abcdef", 3), "abc\n… вывод обрезан …")
        self.assertEqual(uzhas_manager._shorten("abc", 3), "abc")

    @unittest.skipIf(os.name == "nt", "POSIX shell")
    def test_a_real_run_is_cut_at_the_callers_limit(self):
        shell = platform_support.default_shell()
        if not shell:
            self.skipTest("no shell")
        result = uzhas_manager.run("printf 'x%.0s' $(seq 1 200)", 10, shell=shell,
                                   cwd=tempfile.gettempdir(), max_output=50)
        self.assertTrue(result["output"].startswith("x" * 50))
        self.assertIn("обрезан", result["output"])
        self.assertNotIn("x" * 51, result["output"])

    def test_a_long_command_within_the_callers_limit_is_not_refused_by_the_backstop(self):
        with patch.object(uzhas_manager, "MAX_COMMAND", 10), \
             patch.object(uzhas_manager, "build_argv", side_effect=uzhas_manager.UzhasError("stop")):
            # Past the length check (which would say "1–10 characters"), the
            # patched build_argv stops the run: the caller's limit was used.
            with self.assertRaises(uzhas_manager.UzhasError) as caught:
                uzhas_manager.run("x" * 50, 5, shell="sh", max_command=100)
        self.assertEqual(str(caught.exception), "stop")


class BodyLimitTests(unittest.TestCase):
    def handler(self, body: bytes, max_body=None):
        handler = object.__new__(BaseJsonHandler)
        handler.headers = {"Content-Length": str(len(body))}
        handler.rfile = io.BytesIO(body)
        if max_body is not None:
            limits = Limits()
            limits.max_body = max_body
            handler.app = SimpleNamespace(state=SimpleNamespace(limits=limits))
        return handler

    def test_the_operators_max_body_is_enforced(self):
        body = json.dumps({"content": "x" * 100}).encode()
        with self.assertRaises(ValueError) as caught:
            self.handler(body, max_body=50).read_json()
        self.assertIn("too large", str(caught.exception))
        self.assertEqual(self.handler(body, max_body=1000).read_json()["content"], "x" * 100)

    def test_without_an_app_the_class_ceiling_applies(self):
        self.assertEqual(self.handler(b"{}").body_limit, BaseJsonHandler.request_limit)


@unittest.skipIf(os.name == "nt", "POSIX permission bits")
class SecretFileTests(unittest.TestCase):
    def test_write_secret_is_0600_before_it_becomes_visible(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "token"
            target.write_text("old\n", encoding="utf-8")
            target.chmod(0o644)
            modes = []
            real = os.replace

            def spy(src, dst):
                modes.append(stat.S_IMODE(os.stat(src).st_mode))
                return real(src, dst)

            with patch("os.replace", side_effect=spy):
                paths.write_secret(target, "new\n")
            self.assertEqual(modes, [0o600])
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
            self.assertEqual(target.read_text(encoding="utf-8"), "new\n")
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["token"])

    def test_a_minted_token_is_0600(self):
        with tempfile.TemporaryDirectory() as tmp:
            token_file = Path(tmp) / "token"
            with patch.object(bridge, "CONFIG_DIR", Path(tmp)), \
                 patch.object(bridge, "TOKEN_FILE", token_file), \
                 patch("builtins.print"):
                token = bridge.load_token(create=True)
            self.assertGreaterEqual(len(token), 32)
            self.assertEqual(stat.S_IMODE(token_file.stat().st_mode), 0o600)
            self.assertEqual(token_file.read_text(encoding="utf-8").strip(), token)


class MonitorStateFileTests(unittest.TestCase):
    def monitor(self, text: str, scan=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "config-monitor.json"
        path.write_text(text, encoding="utf-8")
        return ConfigMonitor(scan_fn=scan or (lambda: {}), state_path=path)

    def test_a_wrong_shape_does_not_stop_the_bridge(self):
        for text in ("[]", "42", '"x"', "null", '{"snapshot": [], "events": {}, "last_scan": "x"}'):
            with self.subTest(text=text):
                monitor = self.monitor(text)
                self.assertEqual((monitor.snapshot, monitor.events, monitor.last_scan), ({}, [], None))

    def test_bad_entries_are_dropped_and_scanning_works(self):
        text = json.dumps({"snapshot": {"/a": {"hash": "1", "scope": "s"}, "/b": "junk"},
                           "events": [{"path": "/a"}, "junk"], "last_scan": 5})
        fresh = {"/a": {"hash": "2", "scope": "s"}}
        monitor = self.monitor(text, scan=lambda: fresh)
        self.assertEqual(list(monitor.snapshot), ["/a"])
        self.assertEqual(monitor.events, [{"path": "/a"}])
        result = monitor.scan()
        self.assertEqual([e["change"] for e in result["events"]], ["changed"])


class WslDedupeTests(unittest.TestCase):
    def test_wsl_bash_is_dropped_only_when_wsl_is_offered(self):
        both = [{"id": "wsl"}, {"id": "wsl-bash"}]
        self.assertEqual([s["id"] for s in platform_support._dedupe_wsl(both)], ["wsl"])
        self.assertEqual([s["id"] for s in platform_support._dedupe_wsl([{"id": "wsl-bash"}])],
                         ["wsl-bash"])


if __name__ == "__main__":
    unittest.main()
