"""The guards that only fire on a broken host or a hostile caller.

Everything here is a refusal: a privileged helper that finds its approved root
missing, a socket that will not take SO_REUSEADDR, a tunnel that dies before
printing its URL, an upload whose extension arrives after the name was
accepted. None of these can happen on a healthy machine, which is why the
tests have to model the failure rather than wait for it.
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge import (
    admin_helper,  # noqa: E402
    bridge,  # noqa: E402
    uzhas_manager,  # noqa: E402
)
from nerveforge.core import atomic  # noqa: E402
from nerveforge.core import upload as up  # noqa: E402
from nerveforge.http.routes import public_upload as pu  # noqa: E402
from nerveforge.http.routes import system as system_routes  # noqa: E402
from nerveforge.services import approval as approval_mod  # noqa: E402
from nerveforge.tunnel import providers  # noqa: E402


class AdminHelperRootTests(unittest.TestCase):
    def test_a_missing_root_is_refused(self):
        with tempfile.TemporaryDirectory() as empty:
            with patch.object(admin_helper, "ROOTS", (Path(empty) / "gone",)):
                with self.assertRaises(ValueError) as caught:
                    admin_helper.safe_system_path(str(Path(empty) / "gone" / "x.service"))
        self.assertIn("approved root", str(caught.exception))

    def test_a_symlinked_root_is_refused(self):
        """Following the root would let a local user redirect a root-owned
        write anywhere; the root itself must be a real directory."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "real"
            root.mkdir()
            link = Path(tmp) / "link"
            try:
                link.symlink_to(root, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            # The shared resolver refuses the link before the explicit check:
            # a symlinked root never matches a root at all.
            with patch.object(admin_helper, "ROOTS", (link,)):
                with self.assertRaises(ValueError) as caught:
                    admin_helper.safe_system_path(str(link / "x.service"))
        self.assertIn("approved", str(caught.exception))


class AtomicWriteTests(unittest.TestCase):
    def test_an_ownership_change_is_attempted_when_asked(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "f"
            with patch.object(atomic.os, "chown", create=True) as chown:
                atomic.atomic_write(target, b"data", uid=0, gid=0, mode=0o600)
            chown.assert_called_once()
            self.assertEqual(target.read_bytes(), b"data")

    def test_ownership_is_not_requested_when_only_one_id_is_given(self):
        """`hasattr(os, "chown")` is a check on the module, not on the value, so
        the guard that matters is the `uid is not None and gid is not None`
        pair: a half-specified owner must not reach chown at all."""
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "f"
            with patch.object(atomic.os, "chown", create=True) as chown:
                atomic.atomic_write(target, b"data", uid=0)
            chown.assert_not_called()
            self.assertEqual(target.read_bytes(), b"data")

    def test_a_failed_rename_leaves_no_partial_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "f"
            with patch.object(atomic.os, "replace", side_effect=OSError("busy")):
                with self.assertRaises(OSError):
                    atomic.atomic_write(target, b"data")
            self.assertFalse(target.exists())


class UzhasFailureTests(unittest.TestCase):
    def failing_popen(self, spawn_error):
        """A Popen that returns a live child, then fails inside the wait loop."""
        proc = MagicMock()
        proc.poll.return_value = None
        proc.communicate.return_value = ("out", None)
        return proc, spawn_error

    def test_a_child_left_running_after_an_error_is_killed(self):
        """`run` spawns, then may raise while shaping the result. A child that
        is still alive would outlive the request that asked for it."""
        proc, _ = self.failing_popen(None)
        with patch.object(uzhas_manager.subprocess, "Popen", return_value=proc), \
             patch.object(uzhas_manager.time, "monotonic", side_effect=RuntimeError("clock died")), \
             patch.object(uzhas_manager, "terminate_process_tree") as killer:
            with self.assertRaises(uzhas_manager.UzhasError) as caught:
                uzhas_manager.run("id", 5)
        self.assertIn("Не удалось выполнить", str(caught.exception))
        killer.assert_called_once_with(proc)

    def test_an_already_dead_child_is_not_killed_again(self):
        proc, _ = self.failing_popen(None)
        proc.poll.return_value = 1  # died on its own
        with patch.object(uzhas_manager.subprocess, "Popen", return_value=proc), \
             patch.object(uzhas_manager.time, "monotonic", side_effect=RuntimeError("clock died")), \
             patch.object(uzhas_manager, "terminate_process_tree") as killer:
            with self.assertRaises(uzhas_manager.UzhasError):
                uzhas_manager.run("id", 5)
        killer.assert_not_called()

    def test_a_command_with_no_working_directory_is_refused(self):
        with patch.object(uzhas_manager.Path, "is_dir", return_value=False):
            with self.assertRaises(uzhas_manager.UzhasError) as caught:
                uzhas_manager.run("id", 5, cwd="/nonexistent")
        self.assertIn("Рабочая папка", str(caught.exception))


class UploadNameEdgeTests(unittest.TestCase):
    def setUp(self):
        self.kind = up.UploadKind("media", frozenset({".png"}), 4096)

    def test_a_dot_prefixed_name_is_refused(self):
        """`./a.png` passes the slash test only after `Path()` normalisation;
        the component comparison is what refuses it."""
        with self.assertRaises(up.UploadError):
            up.validate_name("./a.png", self.kind)

    def test_a_name_with_a_trailing_space_is_refused(self):
        with self.assertRaises(up.UploadError):
            up.validate_name("a.png ", self.kind)

    def test_a_declared_length_smaller_than_a_chunk_is_read_exactly(self):
        with tempfile.TemporaryDirectory() as tmp:
            seen = []

            def reader(n):
                seen.append(n)
                return b"x" * n

            result = up.receive(reader, Path(tmp) / "a.png", declared=3, kind=self.kind)
        self.assertEqual(seen, [3])
        self.assertEqual(result.bytes, 3)


class UploadRouteErrorTests(unittest.TestCase):
    class Handler:
        def __init__(self):
            self.app = MagicMock()
            self.headers = {"Content-Length": "10", "X-Filename": "a.png"}
            self.path = "/api/public/media"
            self.sent = []

        def send_public_json(self, obj, status=200):
            self.sent.append((obj, status))
            return status

    def test_a_missing_content_length_is_a_400(self):
        handler = self.Handler()
        handler.headers = {"X-Filename": "a.png"}
        pu.post_stream(handler, "/api/public/media")
        self.assertEqual(handler.sent[0][1], 400)

    def test_a_disk_error_is_a_500_with_the_reason(self):
        handler = self.Handler()
        handler.rfile = MagicMock()
        with patch.object(pu, "receive", side_effect=OSError(28, "No space left")):
            pu.post_stream(handler, "/api/public/media")
        self.assertEqual(handler.sent[0][1], 500)
        self.assertIn("No space left", handler.sent[0][0]["error"])


class ReusableServerTests(unittest.TestCase):
    def test_a_socket_that_refuses_reuseaddr_still_serves(self):
        """SO_REUSEADDR is a convenience for restarts; a platform that refuses
        it must not stop the panel from listening."""
        server = bridge.ReusableHTTPServer.__new__(bridge.ReusableHTTPServer)
        with patch.object(bridge.ThreadingHTTPServer, "server_bind"), \
             patch.object(bridge.ReusableHTTPServer, "socket", create=True,
                          new=MagicMock(**{"setsockopt.side_effect": OSError("nope")})):
            server.server_bind()  # must not raise

    def test_a_socket_that_refuses_nodelay_still_answers(self):
        server = bridge.ReusableHTTPServer.__new__(bridge.ReusableHTTPServer)
        sock = MagicMock()
        sock.setsockopt.side_effect = OSError("nope")
        with patch.object(bridge.ThreadingHTTPServer, "get_request",
                          return_value=(sock, ("127.0.0.1", 1))):
            returned, _addr = server.get_request()
        self.assertIs(returned, sock)


class ProviderAvailableTests(unittest.TestCase):
    def test_cloudflared_availability_follows_the_binary(self):
        with patch.object(providers.shutil, "which", return_value=None):
            self.assertFalse(providers.CloudflaredProvider.available())

    def test_tailscale_availability_follows_the_binary(self):
        with patch.object(providers, "tailscale_binary", return_value=None):
            self.assertFalse(providers.TailscaleProvider.available())
        with patch.object(providers, "tailscale_binary", return_value="/usr/bin/tailscale"):
            self.assertTrue(providers.TailscaleProvider.available())


class ApprovalScreenshotTests(unittest.TestCase):
    def service(self, kind):
        service = MagicMock()
        service.state.lock.__enter__ = lambda _self: None
        service.state.lock.__exit__ = lambda *_a: None
        service.state.commands = {"c1": {"kind": kind, "status": "executing"}}
        # execute() is a method on the class; the rest of the service is mocked.
        service.execute = approval_mod.ApprovalService.execute.__get__(service)
        return service

    def test_a_screenshot_execution_carries_its_path(self):
        service = self.service("screenshot")
        service.take_screenshot.return_value = (0, "saved", "/tmp/shot.png")
        service.execute("c1")
        saved = service.state.commands["c1"]
        self.assertEqual(saved["screenshot_path"], "/tmp/shot.png")

    def test_an_unknown_kind_is_recorded_as_an_error_not_raised(self):
        service = self.service("bogus")
        service.execute("c1")
        saved = service.state.commands["c1"]
        self.assertEqual(saved["status"], "error")
        self.assertIn("unsupported request kind", saved["output"])


class BrandAssetErrorTests(unittest.TestCase):
    class Handler:
        def __init__(self):
            self.app = MagicMock()
            self.sent = []

        def send_bytes(self, data, content_type, status=200):
            self.sent.append((data, status))
            return status

    def test_a_brand_asset_that_disappears_is_a_400(self):
        from nerveforge.core.errors import BadRequest
        handler = self.Handler()
        handler.send_bytes = MagicMock(side_effect=FileNotFoundError("gone"))
        handler.app = MagicMock()
        with patch.object(system_routes, "_static_file",
                          return_value=(MagicMock(), "image/png")):
            with self.assertRaises(BadRequest) as caught:
                system_routes._read_static("/assets/mark.png", handler, handler.app)
        self.assertIn("brand asset", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
