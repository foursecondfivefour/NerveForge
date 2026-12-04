"""`bridge` is both a module and a compatibility shim; both halves matter.

The module-level name redirection (`bridge.uzhas_enabled` -> `bridge.state`) is
what keeps older scripts and tests working after state moved into an object.
Getting it wrong is silent: a write lands in the wrong place and the process
keeps a stale second copy of the truth.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge import bridge  # noqa: E402


class TokenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.token_file = Path(self.tmp.name) / "token"
        self.p_token = patch.object(bridge, "TOKEN_FILE", self.token_file)
        self.p_token.start()
        self.addCleanup(self.p_token.stop)

    def test_an_existing_token_is_returned(self):
        self.token_file.write_text("x" * 40 + "\n", encoding="utf-8")
        self.assertEqual(bridge.load_token(), "x" * 40)

    def test_a_missing_token_is_not_created_when_not_asked_for(self):
        """`load_token(create=False)` is the read-only path: the HTTP handler
        uses it and must not write a token as a side effect of a request."""
        self.assertEqual(bridge.load_token(create=False), "")
        self.assertFalse(self.token_file.exists())

    def test_a_short_token_is_treated_as_missing(self):
        self.token_file.write_text("short\n", encoding="utf-8")
        self.assertEqual(bridge.load_token(create=False), "")

    def test_a_missing_token_is_minted_and_printed(self):
        with patch("builtins.print") as printed:
            token = bridge.load_token()
        self.assertGreaterEqual(len(token), 32)
        self.assertEqual(self.token_file.read_text(encoding="utf-8").strip(), token)
        self.assertTrue(printed.called)
        self.assertIn(token, printed.call_args[0][0])

    def test_a_short_token_is_replaced_not_extended(self):
        self.token_file.write_text("short\n", encoding="utf-8")
        token = bridge.load_token()
        self.assertNotEqual(token, "short")
        self.assertEqual(len(token), len(bridge.load_token(create=False)))

    def test_an_unwritable_chmod_does_not_lose_the_token(self):
        with patch.object(bridge.paths, "secure_chmod", side_effect=OSError("cifs")):
            token = bridge.load_token()
        self.assertGreaterEqual(len(token), 32)

    def test_bootstrap_is_idempotent(self):
        with patch.object(bridge, "_bootstrapped", False), \
             patch.dict(bridge.__dict__, {"TOKEN": ""}), \
             patch.object(bridge, "CONFIG_DIR", Path(self.tmp.name) / "cfg"), \
             patch.object(bridge, "DATA_DIR", Path(self.tmp.name) / "data"), \
             patch.object(bridge, "SCREEN_DIR", Path(self.tmp.name) / "shots"):
            first = bridge.bootstrap()
            second = bridge.bootstrap()
        self.assertEqual(first, second)
        self.assertTrue((Path(self.tmp.name) / "data").is_dir())

    def test_bootstrap_publishes_the_token_on_the_app(self):
        with patch.object(bridge, "_bootstrapped", False), \
             patch.dict(bridge.__dict__, {"TOKEN": ""}), \
             patch.object(bridge, "CONFIG_DIR", Path(self.tmp.name) / "cfg"), \
             patch.object(bridge, "DATA_DIR", Path(self.tmp.name) / "data"), \
             patch.object(bridge, "SCREEN_DIR", Path(self.tmp.name) / "shots"):
            token = bridge.bootstrap()
        self.assertEqual(bridge.app.token, token)
        # The module-level alias must agree, or handlers built later disagree.
        self.assertEqual(bridge.TOKEN, token)


class LimitTests(unittest.TestCase):
    def test_limits_round_trip_through_the_state(self):
        before = bridge.get_limits()
        try:
            updated = bridge.set_limits(max_output=1234)
            self.assertEqual(updated["max_output_bytes"], 1234)
            self.assertEqual(bridge.get_limits()["max_output_bytes"], 1234)
        finally:
            bridge.set_limits(max_output=before["max_output_bytes"])

    def test_setting_limits_reaches_the_full_access_manager(self):
        before = bridge.get_limits()
        try:
            with patch("nerveforge.uzhas_manager.set_limits") as set_limits:
                bridge.set_limits(max_output=2222)
            set_limits.assert_called_once_with(2222)
        finally:
            bridge.set_limits(max_output=before["max_output_bytes"])


class PendingTests(unittest.TestCase):
    def test_a_registered_request_is_returned(self):
        with patch.object(bridge.app.approval, "register", return_value={"id": "a"}) as register:
            item, error = bridge.register_pending({"id": "a"})
        self.assertEqual(item, {"id": "a"})
        self.assertIsNone(error)
        register.assert_called_once()

    def test_a_conflict_becomes_a_message_not_an_exception(self):
        with patch.object(bridge.app.approval, "register",
                          side_effect=bridge.Conflict("уже есть заявка")):
            item, error = bridge.register_pending({"id": "a"})
        self.assertIsNone(item)
        self.assertEqual(error, "уже есть заявка")

    def test_a_bare_conflict_without_a_message_still_reads(self):
        with patch.object(bridge.app.approval, "register", side_effect=bridge.Conflict("busy")):
            _, error = bridge.register_pending({})
        self.assertIn("busy", error)


class AliasTests(unittest.TestCase):
    """The module-level names must be the same objects as the state fields."""

    def test_a_state_alias_reads_from_the_state(self):
        bridge.state.uzhas_duration_seconds = 777
        try:
            self.assertEqual(bridge.uzhas_duration_seconds, 777)
        finally:
            bridge.state.uzhas_duration_seconds = 600

    def test_a_state_alias_writes_to_the_state(self):
        original = bridge.state.uzhas_enabled
        try:
            bridge.uzhas_enabled = True
            self.assertTrue(bridge.state.uzhas_enabled)
            self.assertTrue(bridge.uzhas_enabled)
        finally:
            bridge.uzhas_enabled = original

    def test_a_limit_alias_reads_from_the_limits(self):
        original = bridge.state.limits.max_command
        try:
            bridge.state.limits.max_command = 4242
            self.assertEqual(bridge.MAX_COMMAND, 4242)
        finally:
            bridge.state.limits.max_command = original

    def test_a_limit_alias_writes_to_the_limits(self):
        original = bridge.state.limits.max_body
        try:
            bridge.MAX_BODY = 999
            self.assertEqual(bridge.state.limits.max_body, 999)
        finally:
            bridge.state.limits.max_body = original

    def test_reading_the_state_reports_the_switch_as_armed(self):
        """`armed` — not `enabled` — is the key the panel reads."""
        original = bridge.state.uzhas_enabled
        try:
            bridge.uzhas_enabled = False
            self.assertIn("armed", bridge.uzhas_state())
            self.assertFalse(bridge.uzhas_state()["armed"])
        finally:
            bridge.uzhas_enabled = original

    def test_an_expired_switch_is_off_after_one_read(self):
        """The decision is made when the state is READ, so a window that ran out
        while nobody was looking cannot still be in effect."""
        state = bridge.state
        original = (state.uzhas_enabled, state.uzhas_armed_until)
        try:
            state.uzhas_enabled = True
            state.uzhas_armed_until = 0  # in the past
            self.assertFalse(bridge.uzhas_state()["armed"])
            self.assertFalse(state.uzhas_enabled)
        finally:
            state.uzhas_enabled, state.uzhas_armed_until = original

    def test_disarming_is_idempotent(self):
        original = (bridge.state.uzhas_enabled, bridge.state.uzhas_armed_until)
        try:
            bridge.disarm_uzhas("test")
            bridge.disarm_uzhas("test")
            self.assertFalse(bridge.state.uzhas_enabled)
        finally:
            bridge.state.uzhas_enabled, bridge.state.uzhas_armed_until = original

    def test_an_unknown_name_is_a_normal_attribute(self):
        bridge.some_ordinary_name = "kept"
        try:
            self.assertEqual(bridge.some_ordinary_name, "kept")
        finally:
            del bridge.some_ordinary_name

    def test_an_unknown_missing_name_raises_attribute_error(self):
        missing = "definitely_not_here"
        with self.assertRaises(AttributeError):
            getattr(bridge, missing)


class HandlerTests(unittest.TestCase):
    def test_a_handler_is_bound_to_its_own_context(self):
        context = MagicMock()
        context.token = "t" * 40
        handler = bridge.make_handler(context)
        self.assertIs(handler.app, context)
        self.assertEqual(handler.token, context.token)
        self.assertIsNot(handler, bridge.Handler)

    def test_the_default_handler_is_the_shared_context(self):
        self.assertIs(bridge.make_handler().app, bridge.app)

    def test_the_admin_handler_takes_its_origins(self):
        context = MagicMock()
        context.token = "t" * 40
        handler = bridge.make_admin_handler(context, panel_origins=["http://a"])
        self.assertEqual(handler.connect_sources, ("http://a",))
        self.assertEqual(handler.token, "t" * 40)

    def test_the_admin_handler_defaults_to_the_loopback_origins(self):
        handler = bridge.make_admin_handler(MagicMock(token="x"))
        self.assertEqual(handler.connect_sources, tuple(bridge.LOCAL_ADMIN_ORIGINS))


class ServerTests(unittest.TestCase):
    def test_the_server_reuses_its_address(self):
        # On Windows SO_REUSEADDR lets a second process steal the port, so the
        # bind is exclusive there instead (see core.netserver).
        self.assertEqual(bridge.ReusableHTTPServer.allow_reuse_address, os.name != "nt")
        self.assertTrue(bridge.ReusableHTTPServer.daemon_threads)

    def test_a_bound_socket_sets_the_platform_reuse_option(self):
        import socket
        server = bridge.ReusableHTTPServer(("127.0.0.1", 0), bridge.Handler)
        try:
            if os.name == "nt":
                self.assertTrue(server.socket.getsockopt(
                    socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE))
            else:
                self.assertTrue(server.socket.getsockopt(
                    socket.SOL_SOCKET, socket.SO_REUSEADDR))
        finally:
            server.server_close()

    def test_an_unsupported_socket_option_is_not_fatal(self):
        server = bridge.ReusableHTTPServer.__new__(bridge.ReusableHTTPServer)
        fake_socket = MagicMock()
        fake_socket.setsockopt.side_effect = AttributeError("no TCP_NODELAY")
        with patch.object(bridge.ThreadingHTTPServer, "get_request",
                          return_value=(fake_socket, ("127.0.0.1", 1))):
            sock, addr = bridge.ReusableHTTPServer.get_request(server)
        self.assertIs(sock, fake_socket)
        self.assertEqual(addr, ("127.0.0.1", 1))


class IdleMonitorTests(unittest.TestCase):
    def test_the_monitor_grows_the_state_rather_than_idling(self):
        """It is an infinite loop; one tick must at least observe the state."""
        calls = {"n": 0}

        def sleep(seconds):
            calls["n"] += 1
            if calls["n"] >= 3:
                raise KeyboardInterrupt

        with patch.object(bridge.time, "sleep", side_effect=sleep), \
             patch.object(bridge.state, "uzhas_state") as uzhas_state, \
             self.assertRaises(KeyboardInterrupt):
            bridge.uzhas_idle_monitor()
        self.assertEqual(uzhas_state.call_count, 2)


class MainTests(unittest.TestCase):
    """`main` wires four servers/threads and must tear them down cleanly."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name in ("configure_console", "bootstrap"):
            patcher = patch.object(bridge, name, MagicMock())
            patcher.start()
            self.addCleanup(patcher.stop)
        self.main_server = MagicMock()
        self.admin_server = MagicMock()
        self.main_server.serve_forever.side_effect = KeyboardInterrupt

        def make_server(address, handler):
            return self.admin_server if address[1] == bridge.LOCAL_ADMIN_PORT else self.main_server

        patcher = patch.object(bridge, "ReusableHTTPServer", side_effect=make_server)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("make_handler", "make_admin_handler", "config_monitor"):
            patcher = patch.object(bridge, name, MagicMock())
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_main(self):
        with patch.object(bridge.threading, "Thread") as thread, \
             patch("builtins.print"):
            bridge.main()
        return thread

    def test_a_keyboard_interrupt_is_a_clean_stop(self):
        self.run_main()
        self.main_server.serve_forever.assert_called_once()

    def test_the_admin_listener_is_loopback_only(self):
        """This port mints tokens and flips the full-access switch: it must
        never be reachable through a tunnel, so it binds loopback explicitly
        even when the main receiver is told to bind everything."""
        bound = []
        real_server = bridge.ReusableHTTPServer

        def record(address, handler):
            bound.append(address)
            return real_server(address, handler)

        with patch.object(bridge, "ReusableHTTPServer", side_effect=record), \
             patch.object(bridge, "HOST", "0.0.0.0"), \
             patch.object(bridge.threading, "Thread"), \
             patch("builtins.print"):
            bridge.main()
        self.assertIn(("0.0.0.0", bridge.PORT), bound)
        self.assertIn(("127.0.0.1", bridge.LOCAL_ADMIN_PORT), bound)

    def test_shutdown_disarms_and_closes_both_servers(self):
        with patch.object(bridge.app.full_access, "disarm") as disarm:
            self.run_main()
        disarm.assert_called_once_with("receiver shutdown")
        self.admin_server.shutdown.assert_called_once()
        self.admin_server.server_close.assert_called_once()
        self.main_server.server_close.assert_called_once()

    def test_every_background_thread_is_a_daemon(self):
        thread = self.run_main()
        self.assertTrue(thread.call_args_list)
        for call in thread.call_args_list:
            self.assertTrue(call.kwargs.get("daemon"), f"thread not daemonised: {call}")

    def test_the_config_monitor_polls_once_a_minute(self):
        thread = self.run_main()
        loops = [c for c in thread.call_args_list
                 if c.kwargs.get("kwargs", {}).get("interval") == 60]
        self.assertEqual(len(loops), 1)


if __name__ == "__main__":
    unittest.main()
