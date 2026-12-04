"""Review follow-up 1: runner, root helper probe, sockets, port, atomic state files."""
import io
import json
import os
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge import admin_helper, paths, uzhas_manager  # noqa: E402
from nerveforge import config_manager as cm  # noqa: E402
from nerveforge.config.monitor import ConfigMonitor  # noqa: E402
from nerveforge.core import atomic, netserver  # noqa: E402
from nerveforge.service import state as state_module  # noqa: E402
from nerveforge.tunnel import commands  # noqa: E402


@unittest.skipIf(os.name == "nt", "process groups and sh are POSIX")
class EscapedChildTests(unittest.TestCase):
    """A grandchild that leaves the process group keeps the pipe open."""

    def test_a_timeout_is_still_a_timeout_with_the_output(self):
        spawn = (f"{sys.executable} -c \"import subprocess; "
                 "subprocess.Popen(['sleep', '6'], start_new_session=True)\"")
        command = f"echo before-timeout; {spawn}; sleep 30"
        started = time.monotonic()
        with mock.patch.object(uzhas_manager, "DRAIN_SECONDS", 0.5):
            result = uzhas_manager.run(command, 1, shell="sh", cwd=tempfile.gettempdir())
        self.assertEqual(result["status"], "timeout")
        self.assertEqual(result["return_code"], 124)
        self.assertIn("before-timeout", result["output"])
        self.assertLess(time.monotonic() - started, 5.0)


class AdminProbeTests(unittest.TestCase):
    def completed(self, code, out="", err=""):
        import subprocess
        return subprocess.CompletedProcess(["sudo"], code, out, err)

    def probe(self, answer):
        with mock.patch.object(cm.shutil, "which", return_value="/usr/bin/sudo"), \
                mock.patch.object(Path, "is_file", return_value=True), \
                mock.patch.object(cm.subprocess, "run", return_value=answer) as run:
            cm.ensure_admin()
        return run

    def test_a_rule_for_the_helper_only_is_enough(self):
        run = self.probe(self.completed(0, '{"ok": true, "pong": true}'))
        argv = run.call_args[0][0]
        self.assertNotIn("/usr/bin/true", argv)
        self.assertEqual(argv[-2:], ["/usr/bin/python3", str(cm.HELPER_PATH)])
        self.assertEqual(json.loads(run.call_args[1]["input"]), {"action": "ping"})

    def test_an_older_installed_helper_still_proves_sudo_works(self):
        self.probe(self.completed(1, '{"ok": false, "error": "unsupported action"}'))

    def test_the_helper_answers_ping(self):
        stdin = SimpleNamespace(buffer=io.BytesIO(b'{"action": "ping"}'))
        out = io.StringIO()
        with mock.patch.object(admin_helper.os, "geteuid", return_value=0, create=True), \
                mock.patch.object(admin_helper.sys, "stdin", stdin), \
                mock.patch.object(admin_helper.sys, "stdout", out):
            self.assertEqual(admin_helper.main(), 0)
        self.assertEqual(json.loads(out.getvalue()), {"ok": True, "pong": True})


class ExclusiveBindTests(unittest.TestCase):
    def test_the_servers_take_the_rule_from_one_place(self):
        from nerveforge import bridge
        self.assertTrue(issubclass(bridge.ReusableHTTPServer, netserver.ExclusiveBindMixin))
        self.assertNotIn("allow_reuse_address", vars(bridge.ReusableHTTPServer))
        source = (ROOT / "src/nerveforge/toolkit/mcpserver.py").read_text(encoding="utf-8")
        self.assertIn("ExclusiveBindMixin, socketserver.ThreadingMixIn", source)
        self.assertNotIn("allow_reuse_address = True", source)
        self.assertEqual(netserver.ExclusiveBindMixin.allow_reuse_address, os.name != "nt")

    def test_windows_asks_for_an_exclusive_port(self):
        class Base:
            def server_bind(self):
                self.bound = True

        class Server(netserver.ExclusiveBindMixin, Base):
            pass

        server = Server()
        server.socket = mock.MagicMock()
        with mock.patch.object(netserver, "os", SimpleNamespace(name="nt")), \
                mock.patch.object(netserver.socket, "SO_EXCLUSIVEADDRUSE", -5, create=True):
            server.server_bind()
        server.socket.setsockopt.assert_called_once_with(socket.SOL_SOCKET, -5, 1)
        self.assertTrue(server.bound)

    def test_a_second_bridge_cannot_share_the_port(self):
        from http.server import BaseHTTPRequestHandler

        from nerveforge import bridge
        first = bridge.ReusableHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        self.addCleanup(first.server_close)
        with self.assertRaises(OSError):
            bridge.ReusableHTTPServer(("127.0.0.1", first.server_address[1]),
                                      BaseHTTPRequestHandler)


class PortSettingTests(unittest.TestCase):
    def test_nerveforge_port_is_read_and_wins(self):
        with mock.patch.dict(os.environ, {"NERVEFORGE_PORT": "9123", "MINT_BRIDGE_PORT": "9000"}):
            self.assertEqual(netserver.port_from_env(), 9123)
        with mock.patch.dict(os.environ, {"MINT_BRIDGE_PORT": "9000"}, clear=False):
            os.environ.pop("NERVEFORGE_PORT", None)
            self.assertEqual(netserver.port_from_env(), 9000)

    def test_a_bad_value_is_a_clear_message(self):
        for raw in ("80a", "0", "70000"):
            with self.subTest(raw=raw), mock.patch.dict(os.environ, {"NERVEFORGE_PORT": raw}):
                with self.assertRaises(SystemExit) as caught:
                    netserver.port_from_env()
                self.assertIn("NERVEFORGE_PORT", str(caught.exception))
                self.assertIn("65535", str(caught.exception))

    def test_the_tunnel_cli_passes_its_port_under_both_names(self):
        source = (ROOT / "src/nerveforge/tunnel/cli.py").read_text(encoding="utf-8")
        self.assertIn('env["NERVEFORGE_PORT"] = env["MINT_BRIDGE_PORT"] = str(port)', source)


class AtomicStateFileTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)

    def leftovers(self):
        return sorted(p.name for p in self.root.iterdir() if p.name.endswith(".tmp"))

    def test_concurrent_secret_writes_do_not_fail(self):
        target = self.root / "token"
        errors = []

        def write(tag):
            for index in range(40):
                try:
                    paths.write_secret(target, f"{tag}-{index}\n")
                except OSError as exc:      # pragma: no cover - the bug
                    errors.append(exc)

        threads = [threading.Thread(target=write, args=(n,)) for n in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(self.leftovers(), [])
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)

    def test_a_windows_replace_retries_a_busy_target(self):
        """MoveFileEx says "access denied" while another writer replaces it."""
        fake_os = SimpleNamespace(name="nt", replace=mock.Mock(
            side_effect=[PermissionError(13, "denied"), PermissionError(13, "denied"), None]))
        with mock.patch.object(atomic, "os", fake_os), mock.patch.object(atomic.time, "sleep"):
            atomic.replace("a", "b")
        self.assertEqual(fake_os.replace.call_count, 3)

    def test_a_posix_replace_does_not_hide_a_real_denial(self):
        fake_os = SimpleNamespace(name="posix", replace=mock.Mock(
            side_effect=PermissionError(13, "denied")))
        with mock.patch.object(atomic, "os", fake_os), self.assertRaises(PermissionError):
            atomic.replace("a", "b")
        self.assertEqual(fake_os.replace.call_count, 1)

    def test_secret_and_workspace_writes_use_the_retrying_replace(self):
        for name in ("paths.py", "workspace_manager.py"):
            source = (ROOT / "src" / "nerveforge" / name).read_text(encoding="utf-8")
            self.assertNotIn("os.replace(", source, name)

    def test_the_config_monitor_saves_0600_without_a_fixed_temp(self):
        monitor = ConfigMonitor(scan_fn=dict, state_path=self.root / "config-monitor.json")
        monitor.events = [{"path": "/etc/x", "kind": "changed"}]
        threads = [threading.Thread(target=monitor.save) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(self.leftovers(), [])
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(monitor.path.stat().st_mode), 0o600)
        self.assertEqual(json.loads(monitor.path.read_text(encoding="utf-8"))["events"][0]["path"],
                         "/etc/x")

    def test_tunnel_notices_are_written_atomically_and_privately(self):
        commands.write_request(self.root, "cloudflared")
        commands.record_error_file(self.root, "boom")
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(commands.read_error_file(self.root)["message"], "boom")
        if os.name != "nt":
            for name in (commands.REQUEST_NAME, commands.ERROR_NAME):
                self.assertEqual(stat.S_IMODE((self.root / name).stat().st_mode), 0o600)


class UploadSlotTests(unittest.TestCase):
    def test_the_upload_budget_follows_the_module_setting(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = state_module.ReceiverState(Path(tmp))
            with mock.patch.object(state_module, "UPLOAD_MAX_PER_MINUTE", 1):
                self.assertTrue(state.take_upload_slot())
                self.assertFalse(state.take_upload_slot())


if __name__ == "__main__":
    unittest.main()
