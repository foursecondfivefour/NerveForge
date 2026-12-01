"""Shared process handling and structured logging.

`core/process.py` exists because two copies of "kill this tree" had drifted
apart; the tests pin the reconciled behaviour so they cannot drift again.
`logging_setup` is one JSON line per record, which is what makes the bridge's
stderr machine-readable.
"""
import io
import json
import logging
import signal
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge.core import logging_setup as logs  # noqa: E402
from nerveforge.core import process as proc_mod  # noqa: E402


class ProcessOptionsTests(unittest.TestCase):
    def test_a_posix_child_gets_its_own_session(self):
        with patch.object(proc_mod.host, "is_windows", return_value=False):
            self.assertEqual(proc_mod.process_options(), {"start_new_session": True})

    def test_a_windows_child_gets_a_new_process_group(self):
        with patch.object(proc_mod.host, "is_windows", return_value=True), \
             patch.object(proc_mod.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, create=True):
            self.assertEqual(proc_mod.process_options(), {"creationflags": 0x200})

    def test_a_platform_without_the_flag_still_starts(self):
        """An older Python or a stripped build must not raise here."""
        with patch.object(proc_mod.host, "is_windows", return_value=True):
            options = proc_mod.process_options()
        self.assertIn("creationflags", options)


class SignalTreeTests(unittest.TestCase):
    def test_a_finished_child_is_left_alone(self):
        proc = MagicMock()
        proc.poll.return_value = 0
        with patch.object(proc_mod, "_posix_signal") as send, \
             patch.object(proc_mod.host, "is_windows", return_value=False):
            proc_mod.signal_tree(proc)
        send.assert_not_called()

    def test_none_is_not_a_child(self):
        with patch.object(proc_mod, "_posix_signal") as send:
            proc_mod.signal_tree(None)
        send.assert_not_called()

    def test_a_live_posix_child_gets_sigterm(self):
        sigterm = getattr(signal, "SIGTERM", None)  # absent on Windows
        if sigterm is None:
            self.skipTest("POSIX signals only")
        proc = MagicMock()
        proc.poll.return_value = None
        with patch.object(proc_mod.host, "is_windows", return_value=False), \
             patch.object(proc_mod, "_posix_signal") as send:
            proc_mod.signal_tree(proc)
        send.assert_called_once_with(proc, sigterm)

    def test_a_hard_stop_gets_sigkill(self):
        sigkill = getattr(signal, "SIGKILL", None)  # absent on Windows
        if sigkill is None:
            self.skipTest("POSIX signals only")
        proc = MagicMock()
        proc.poll.return_value = None
        with patch.object(proc_mod.host, "is_windows", return_value=False), \
             patch.object(proc_mod, "_posix_signal") as send:
            proc_mod.signal_tree(proc, hard=True)
        send.assert_called_once_with(proc, sigkill)

    def test_windows_uses_taskkill(self):
        proc = MagicMock()
        proc.poll.return_value = None
        with patch.object(proc_mod.host, "is_windows", return_value=True), \
             patch.object(proc_mod, "_windows_kill") as kill:
            proc_mod.signal_tree(proc)
        kill.assert_called_once_with(proc)


class PosixSignalTests(unittest.TestCase):
    def test_the_whole_group_is_signalled(self):
        sigterm = getattr(signal, "SIGTERM", None)
        if sigterm is None or not hasattr(proc_mod.os, "killpg"):
            self.skipTest("POSIX process groups only")
        proc = MagicMock(pid=4242)
        with patch.object(proc_mod.os, "killpg", create=True) as killpg:
            proc_mod._posix_signal(proc, sigterm)
        killpg.assert_called_once_with(4242, sigterm)

    def test_a_child_outside_the_group_still_gets_the_signal(self):
        """`setsid` in the child leaves it in another group; killpg raises then,
        and dropping the signal at that point would leave a stray process."""
        sigterm = getattr(signal, "SIGTERM", None)
        if sigterm is None or not hasattr(proc_mod.os, "killpg"):
            self.skipTest("POSIX process groups only")
        proc = MagicMock(pid=4242)
        with patch.object(proc_mod.os, "killpg", side_effect=ProcessLookupError, create=True):
            proc_mod._posix_signal(proc, sigterm)
        proc.send_signal.assert_called_once_with(sigterm)

    def test_a_child_that_vanished_is_not_an_error(self):
        sigterm = getattr(signal, "SIGTERM", None)
        if sigterm is None or not hasattr(proc_mod.os, "killpg"):
            self.skipTest("POSIX process groups only")
        proc = MagicMock(pid=4242)
        with patch.object(proc_mod.os, "killpg", side_effect=ProcessLookupError, create=True):
            proc.send_signal.side_effect = ProcessLookupError
            proc_mod._posix_signal(proc, sigterm)  # must not raise

    def test_permission_denied_falls_back_too(self):
        sigterm = getattr(signal, "SIGTERM", None)
        if sigterm is None or not hasattr(proc_mod.os, "killpg"):
            self.skipTest("POSIX process groups only")
        proc = MagicMock(pid=4242)
        with patch.object(proc_mod.os, "killpg", side_effect=PermissionError, create=True):
            proc_mod._posix_signal(proc, sigterm)
        proc.send_signal.assert_called_once()


class WindowsKillTests(unittest.TestCase):
    def test_taskkill_targets_the_tree(self):
        proc = MagicMock(pid=77)
        proc.poll.return_value = None
        with patch.object(proc_mod.shutil, "which", return_value="taskkill.exe"), \
             patch.object(proc_mod.subprocess, "run") as run:
            proc_mod._windows_kill(proc)
        argv = run.call_args[0][0]
        self.assertEqual(argv[1:5], ["/PID", "77", "/T", "/F"])

    def test_without_taskkill_the_process_is_killed_directly(self):
        proc = MagicMock(pid=77)
        proc.poll.return_value = None
        with patch.object(proc_mod.shutil, "which", return_value=None):
            proc_mod._windows_kill(proc)
        proc.kill.assert_called_once()

    def test_an_already_dead_child_is_not_killed_again(self):
        proc = MagicMock(pid=77)
        proc.poll.return_value = 0
        with patch.object(proc_mod.shutil, "which", return_value="taskkill.exe"):
            proc_mod._windows_kill(proc)
        proc.kill.assert_not_called()

    def test_a_failing_taskkill_falls_back_to_kill(self):
        proc = MagicMock(pid=77)
        proc.poll.return_value = None
        with patch.object(proc_mod.shutil, "which", return_value="taskkill.exe"), \
             patch.object(proc_mod.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 5)):
            proc_mod._windows_kill(proc)
        proc.kill.assert_called_once()

    def test_a_failing_kill_is_swallowed(self):
        proc = MagicMock(pid=77)
        proc.poll.return_value = None
        proc.kill.side_effect = OSError("gone")
        with patch.object(proc_mod.shutil, "which", return_value=None):
            proc_mod._windows_kill(proc)  # must not raise


class TerminateAllTests(unittest.TestCase):
    def test_none_entries_are_dropped(self):
        with patch.object(proc_mod, "signal_tree") as send:
            proc_mod.terminate_all([None, None])
        send.assert_not_called()

    def test_children_are_signalled_newest_first(self):
        """The last child started is the outermost; it goes down first."""
        first, second = MagicMock(), MagicMock()
        first.poll.return_value = 0
        second.poll.return_value = 0
        order = []
        with patch.object(proc_mod, "signal_tree", side_effect=lambda p: order.append(p)):
            proc_mod.terminate_all([first, second])
        self.assertEqual(order, [second, first])

    def test_a_child_that_ignores_sigterm_is_killed(self):
        proc = MagicMock()
        proc.poll.return_value = None
        proc.wait.side_effect = subprocess.TimeoutExpired("x", 3)
        with patch.object(proc_mod, "signal_tree") as send:
            proc_mod.terminate_all([proc], grace=0.0)
        self.assertEqual(send.call_count, 2)
        self.assertTrue(send.call_args_list[1].kwargs.get("hard"))

    def test_a_polite_child_is_not_killed(self):
        proc = MagicMock()
        proc.poll.return_value = None
        with patch.object(proc_mod, "signal_tree") as send:
            proc_mod.terminate_all([proc])
        self.assertEqual(send.call_count, 1)

    def test_the_grace_period_shrinks_as_time_passes(self):
        """Every child must share one deadline, not restart the clock."""
        procs = [MagicMock(), MagicMock()]
        for proc in procs:
            proc.poll.return_value = None
        with patch.object(proc_mod, "signal_tree"), \
             patch.object(proc_mod.time, "monotonic", side_effect=[0.0, 3.0, 3.1]):
            proc_mod.terminate_all(procs, grace=1.0)
        timeouts = [call.kwargs["timeout"] for call in (p.wait.call_args for p in procs)]
        self.assertTrue(all(timeout >= 0.05 for timeout in timeouts))

    def test_terminate_process_tree_uses_the_grace_value(self):
        proc = MagicMock()
        with patch.object(proc_mod, "terminate_all") as terminate:
            proc_mod.terminate_process_tree(proc, grace=1.5)
        terminate.assert_called_once_with([proc], grace=1.5)


class JsonFormatterTests(unittest.TestCase):
    def record(self, level=logging.INFO, message="hello", name="nerveforge.test"):
        return logging.LogRecord(name=name, level=level, pathname=__file__, lineno=1,
                                 msg=message, args=(), exc_info=None)

    def test_a_record_is_one_json_line(self):
        text = logs.JsonFormatter().format(self.record())
        self.assertNotIn("\n", text)
        body = json.loads(text)
        self.assertEqual(body["level"], "INFO")
        self.assertEqual(body["logger"], "nerveforge.test")
        self.assertEqual(body["message"], "hello")

    def test_the_message_formatting_is_applied(self):
        record = self.record(message="count=%d")
        record.args = (5,)
        self.assertEqual(json.loads(logs.JsonFormatter().format(record))["message"], "count=5")

    def test_the_timestamp_is_iso_shaped(self):
        stamp = json.loads(logs.JsonFormatter().format(self.record()))["time"]
        self.assertRegex(stamp, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")

    def test_an_exception_is_included_as_text(self):
        try:
            raise ValueError("boom")
        except ValueError:
            record = logging.LogRecord(name="n", level=logging.ERROR, pathname="f",
                                       lineno=1, msg="failed", args=(),
                                       exc_info=sys.exc_info())
        body = json.loads(logs.JsonFormatter().format(record))
        self.assertIn("ValueError: boom", body["exception"])
        self.assertIn("Traceback", body["exception"])

    def test_a_plain_record_has_no_exception_key(self):
        self.assertNotIn("exception", json.loads(logs.JsonFormatter().format(self.record())))

    def test_non_ascii_survives(self):
        body = json.loads(logs.JsonFormatter().format(self.record(message="приёмник запущен")))
        self.assertEqual(body["message"], "приёмник запущен")


class GetLoggerTests(unittest.TestCase):
    def setUp(self):
        self.namespace = logging.getLogger(logs._LOGGER_NAMESPACE)
        self.saved_handlers = list(self.namespace.handlers)
        self.saved_level = self.namespace.level
        self.namespace.handlers.clear()

    def tearDown(self):
        self.namespace.handlers.clear()
        self.namespace.handlers.extend(self.saved_handlers)
        self.namespace.setLevel(self.saved_level)

    def test_a_logger_is_configured_once(self):
        logs.get_logger("a")
        first = list(self.namespace.handlers)
        logs.get_logger("b")
        self.assertEqual(self.namespace.handlers, first)
        self.assertEqual(len(first), 1)

    def test_the_handler_writes_json_to_stderr(self):
        logger = logs.get_logger("x")
        stream = io.StringIO()
        self.namespace.handlers[0].setStream(stream)
        logger.warning("привет %s", "мир")
        body = json.loads(stream.getvalue().strip())
        self.assertEqual(body["message"], "привет мир")
        self.assertEqual(body["level"], "WARNING")

    def test_the_child_logger_is_namespaced(self):
        self.assertEqual(logs.get_logger("tunnel").name, "nerveforge.tunnel")

    def test_the_level_is_info_so_the_line_is_emitted(self):
        logs.get_logger("x")
        self.assertEqual(self.namespace.level, logging.INFO)


if __name__ == "__main__":
    unittest.main()
