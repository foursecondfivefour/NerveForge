"""Full access: the switch that lets the bridge run arbitrary commands.

Two properties carry the whole feature: nothing runs unless the switch is armed
*now* (not when the request was queued), and the arm window expires by itself.
Everything else here is argument validation, which is the second line — a bad
`cwd` or a non-boolean `sudo` must be refused before a job is queued.
"""
import sys
import threading
import time
import unittest
from pathlib import Path, PureWindowsPath
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge import uzhas_manager as uzhas  # noqa: E402
from nerveforge.core.errors import Forbidden, NotFound  # noqa: E402
from nerveforge.service.state import ReceiverState  # noqa: E402
from nerveforge.services import full_access as fa  # noqa: E402


class ServiceCase(unittest.TestCase):
    def setUp(self):
        self.state = ReceiverState()
        self.state.executor = MagicMock()
        self.state.arm_uzhas(True, 600)
        self.service = fa.FullAccessService(self.state)
        # Since 8.11.0 the phrase is per installation, outside any shared
        # constant, so a test that wants a known value pins one. The store is
        # covered separately in tests/test_phrase_store.py.
        self.service.phrase = "kernel-walnut-harbor99"

    def tearDown(self):
        self.state.disarm_uzhas_locked()


class ArmTests(ServiceCase):
    def test_the_phrase_is_required_when_asked_for(self):
        with self.assertRaises(ValueError) as caught:
            self.service.set_armed(True, confirmation="wrong")
        # The message must not repeat the value: that is how it reached a
        # response body once. It points at the two places the operator can read.
        message = str(caught.exception)
        self.assertNotIn("kernel-walnut-harbor99", message)
        self.assertIn("terminal", message)

    def test_the_phrase_is_case_and_space_insensitive(self):
        state = self.service.set_armed(True, confirmation="  KERNEL-WALNUT-HARBOR99 ")
        self.assertTrue(state["armed"])

    def test_disarming_needs_no_phrase(self):
        self.assertFalse(self.service.set_armed(False)["armed"])

    def test_a_short_duration_is_refused(self):
        for duration in (0, 59, -1, 86401, "600", 600.0, True):
            with self.subTest(duration=duration):
                with self.assertRaises(ValueError) as caught:
                    self.service.set_armed(True, duration, confirmation=self.service.phrase)
                self.assertIn("duration_seconds", str(caught.exception))

    def test_the_upper_bound_comes_from_the_state(self):
        limit = self.state.uzhas_max_arm_seconds
        self.assertTrue(self.service.set_armed(True, limit, confirmation=self.service.phrase)["armed"])
        with self.assertRaises(ValueError):
            self.service.set_armed(True, limit + 1, confirmation=self.service.phrase)

    def test_the_default_duration_is_the_configured_one(self):
        self.state.uzhas_duration_seconds = 900
        self.service.set_armed(True, confirmation=self.service.phrase)
        # The deadline is on the monotonic clock, so it must be compared against
        # the same clock — time.time() is a different epoch entirely.
        self.assertAlmostEqual(self.state.uzhas_armed_until - time.monotonic(), 900, delta=5)

    def test_every_change_is_logged(self):
        with patch.object(self.state, "log_uzhas") as log:
            self.service.set_armed(True, confirmation=self.service.phrase)
            self.service.set_armed(False)
        self.assertEqual([call.args[0] for call in log.call_args_list], ["armed", "disarmed"])

    def test_stop_all_disarms(self):
        self.assertFalse(self.service.stop_all()["armed"])

    def test_the_expiry_reason_is_reported_once_and_removed(self):
        """The reason is internal detail; the state exposed to the panel must
        not carry it, but it is worth printing."""
        with patch.object(self.state, "uzhas_state",
                          return_value={"armed": False, "reason": "idle timeout"}):
            with patch("builtins.print") as printed:
                result = self.service.state_state()
        self.assertEqual(result, {"armed": False})
        self.assertIn("idle timeout", printed.call_args[0][0])

    def test_a_plain_state_is_returned_unchanged(self):
        with patch.object(self.state, "uzhas_state", return_value={"armed": True}):
            self.assertEqual(self.service.state_state(), {"armed": True})

    def test_disarm_says_nothing_when_nothing_was_armed(self):
        self.state.disarm_uzhas_locked()
        with patch("builtins.print") as printed:
            self.service.disarm()
        self.assertFalse(printed.called)

    def test_disarm_reports_what_it_did(self):
        with patch("builtins.print") as printed:
            self.service.disarm("operator")
        self.assertIn("operator", printed.call_args[0][0])


class QueueValidationTests(ServiceCase):
    def queue(self, **data):
        return self.service.queue(data)

    def test_a_disarmed_switch_forbids_everything(self):
        self.service.set_armed(False)
        with self.assertRaises(Forbidden):
            self.queue(command="id", timeout_seconds=5)

    def test_unknown_keys_are_refused(self):
        with self.assertRaises(ValueError) as caught:
            self.queue(command="id", timeout_seconds=5, env={"A": "1"})
        self.assertIn("required", str(caught.exception))

    def test_the_command_and_the_timeout_are_both_required(self):
        for data in ({"command": "id"}, {"timeout_seconds": 5}, {}):
            with self.subTest(data=data):
                with self.assertRaises(ValueError):
                    self.service.queue(data)

    def test_sudo_must_be_a_boolean(self):
        """`"true"` is truthy; accepting it would turn a typo into a sudo run."""
        with self.assertRaises(ValueError) as caught:
            self.queue(command="id", timeout_seconds=5, sudo="true")
        self.assertIn("boolean", str(caught.exception))

    def test_the_shell_must_be_a_string(self):
        with self.assertRaises(ValueError) as caught:
            self.queue(command="id", timeout_seconds=5, shell=1)
        self.assertIn("shell", str(caught.exception))

    def test_a_missing_directory_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            self.queue(command="id", timeout_seconds=5, cwd="/definitely/not/here")
        self.assertIn("cwd", str(caught.exception))

    def test_an_overlong_cwd_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            self.queue(command="id", timeout_seconds=5, cwd="a" * 1001)
        self.assertIn("cwd", str(caught.exception))

    def test_a_non_string_cwd_is_refused(self):
        with self.assertRaises(ValueError):
            self.queue(command="id", timeout_seconds=5, cwd=5)

    def test_a_home_relative_cwd_is_expanded(self):
        with patch.object(uzhas, "build_argv"):
            body = self.queue(command="id", timeout_seconds=5, cwd="~")
        job = self.state.uzhas_jobs[body["id"]]
        self.assertEqual(job["cwd"], str(Path.home()))

    def test_a_shell_the_host_lacks_is_refused(self):
        with patch.object(uzhas, "build_argv", side_effect=uzhas.UzhasError("Не найден fish")):
            with self.assertRaises(ValueError) as caught:
                self.queue(command="id", timeout_seconds=5, shell="fish")
        self.assertIn("fish", str(caught.exception))

    def test_an_overlong_command_is_refused_before_queueing(self):
        from nerveforge.core.command import CommandError
        with patch.object(self.state.limits, "max_command", 10):
            with self.assertRaises(CommandError) as caught:
                self.queue(command="x" * 50, timeout_seconds=5)
        self.assertIn("1–10", str(caught.exception))

    def test_a_bad_timeout_is_refused(self):
        from nerveforge.core.command import CommandError
        with self.assertRaises(CommandError) as caught:
            self.queue(command="id", timeout_seconds=0)
        self.assertIn("timeout_seconds", str(caught.exception))


class QueueResultTests(ServiceCase):
    def test_a_queued_job_is_submitted_and_described(self):
        body = self.service.queue({"command": "id", "timeout_seconds": 30})
        self.assertTrue(body["ok"])
        self.assertEqual(body["status"], "queued")
        self.assertIn(body["id"], self.state.uzhas_jobs)
        self.state.executor.submit.assert_called_once()

    def test_the_job_records_what_was_asked_for(self):
        body = self.service.queue({"command": "id", "timeout_seconds": 30, "sudo": False})
        job = self.state.uzhas_jobs[body["id"]]
        self.assertEqual(job["timeout_seconds"], 30)
        self.assertFalse(job["sudo_requested"])

    def test_queueing_counts_as_activity(self):
        """An armed window that nobody uses expires; queueing is a use."""
        with patch.object(self.state, "mark_uzhas_activity") as activity:
            self.service.queue({"command": "id", "timeout_seconds": 30})
        activity.assert_called()

    def test_the_audit_line_hashes_the_command(self):
        with patch.object(self.state, "log_uzhas") as log:
            body = self.service.queue({"command": "echo secret", "timeout_seconds": 30})
        record = log.call_args.kwargs
        self.assertEqual(record["job_id"], body["id"])
        self.assertEqual(len(record["command_sha256"]), 64)
        self.assertNotIn("secret", str(record))

    def test_eviction_also_drops_the_cancel_handles(self):
        """A leaked Event per finished job is a slow leak in a long session."""
        stale = "old-job-id"
        self.state.uzhas_jobs[stale] = {"id": stale, "status": "done"}
        self.state.uzhas_job_cancel[stale] = threading.Event()
        with patch.object(self.state.uzhas_jobs, "evict_finished", return_value=[stale]):
            self.service.queue({"command": "id", "timeout_seconds": 30})
        self.assertNotIn(stale, self.state.uzhas_job_cancel)


class JobLookupTests(ServiceCase):
    def test_an_unknown_job_is_404(self):
        with self.assertRaises(NotFound):
            self.service.get_job("nope")

    def test_a_known_job_is_returned_as_a_copy(self):
        self.state.uzhas_jobs["a"] = {"id": "a", "status": "done"}
        job = self.service.get_job("a")
        job["status"] = "tampered"
        self.assertEqual(self.state.uzhas_jobs["a"]["status"], "done")


class ExecuteTests(ServiceCase):
    def make_job(self, job_id="j1"):
        self.state.uzhas_jobs[job_id] = {"id": job_id, "status": "queued"}
        event = threading.Event()
        self.state.uzhas_job_cancel[job_id] = event
        return event

    def test_a_job_disarmed_before_it_starts_never_runs(self):
        """The window can close between queueing and pickup; that is the point
        of checking the switch on the way in, not just at the door."""
        event = self.make_job()
        self.state.arm_uzhas(False, 600)
        with patch.object(uzhas, "run") as run:
            self.service.execute("j1", "id", 5, False, "bash", event)
        run.assert_not_called()
        self.assertEqual(self.state.uzhas_jobs["j1"]["status"], "error")
        self.assertEqual(self.state.uzhas_jobs["j1"]["return_code"], 403)

    def test_a_cancelled_job_never_runs(self):
        event = self.make_job()
        event.set()
        with patch.object(uzhas, "run") as run:
            self.service.execute("j1", "id", 5, False, "bash", event)
        run.assert_not_called()
        self.assertIn("403", str(self.state.uzhas_jobs["j1"]["return_code"]))

    def test_a_vanished_job_is_a_no_op(self):
        with patch.object(uzhas, "run") as run:
            self.service.execute("missing", "id", 5, False, "bash", threading.Event())
        run.assert_not_called()

    def test_a_started_job_is_marked_running_and_finished(self):
        event = self.make_job()
        with patch.object(uzhas, "run", return_value={"status": "done", "return_code": 0,
                                                      "output": "ok", "shell": "bash"}):
            self.service.execute("j1", "id", 5, False, "bash", event)
        job = self.state.uzhas_jobs["j1"]
        self.assertEqual(job["status"], "done")
        self.assertIn("started_at", job)
        self.assertIn("finished_at", job)

    def test_the_cancel_handle_is_released_when_the_job_finishes(self):
        event = self.make_job()
        with patch.object(uzhas, "run", return_value={"status": "done"}):
            self.service.execute("j1", "id", 5, False, "bash", event)
        self.assertNotIn("j1", self.state.uzhas_job_cancel)

    def test_a_runner_failure_is_recorded_as_an_error_result(self):
        """A crashed runner must not leave the job 'running' forever."""
        event = self.make_job()
        with patch.object(uzhas, "run", side_effect=RuntimeError("spawn failed")):
            self.service.execute("j1", "id", 5, False, "bash", event)
        job = self.state.uzhas_jobs["j1"]
        self.assertEqual(job["status"], "error")
        self.assertIn("spawn failed", job["output"])

    def test_finishing_an_armed_run_marks_activity(self):
        event = self.make_job()
        with patch.object(uzhas, "run", return_value={"status": "done"}), \
             patch.object(self.state, "mark_uzhas_activity") as activity:
            self.service.execute("j1", "id", 5, False, "bash", event)
        activity.assert_called()

    def test_the_audit_trail_has_a_line_at_both_ends(self):
        event = self.make_job()
        with patch.object(uzhas, "run", return_value={"status": "done"}), \
             patch.object(self.service, "_audit") as audit:
            self.service.execute("j1", "id", 5, False, "bash", event)
        self.assertEqual(audit.call_args[0][0], "run-finished")

    def test_a_cancelled_job_is_audited_as_such(self):
        event = self.make_job()
        event.set()
        with patch.object(self.service, "_audit") as audit:
            self.service.execute("j1", "id", 5, False, "bash", event)
        self.assertEqual(audit.call_args[0][0], "cancelled-before-start")

    def test_an_empty_command_has_no_hash(self):
        with patch.object(self.state, "log_uzhas") as log:
            self.service._audit("noop", "j1", "", False, "bash")
        self.assertIsNone(log.call_args.kwargs["command_sha256"])


class WindowsPathStub:
    """`PureWindowsPath` plus a `home()`, so `paths.py` can run its nt branch
    on Linux without a Windows kernel."""

    def __init__(self, home):
        self._home = PureWindowsPath(home)

    def __call__(self, value):
        return PureWindowsPath(value)

    def home(self):
        return self._home


class PathTests(unittest.TestCase):
    """`os.name` is patched rather than skipped.

    Patching it makes bare `pathlib.Path` mean `WindowsPath`, which cannot be
    constructed on Linux — including inside `paths.py`. So the module's own
    `Path` name is replaced with `PureWindowsPath` for the duration, which
    keeps the branch reachable without a Windows kernel in the way."""
    def test_posix_config_dir(self):
        from nerveforge import paths
        home = Path("/home/u")
        with patch.object(paths.os, "name", "posix"), \
             patch.object(paths.Path, "home", return_value=home):
            self.assertEqual(paths.config_dir(), home / ".config" / "nerveforge")

    def test_windows_config_dir_uses_appdata(self):
        from nerveforge import paths
        with patch.object(paths.os, "name", "nt"), \
             patch.object(paths, "Path", WindowsPathStub("C:/Users/u")), \
             patch.dict("os.environ", {"APPDATA": "C:/appdata"}):
            result = paths.config_dir().as_posix()
        self.assertEqual(result, "C:/appdata/NerveForge")

    def test_windows_config_dir_without_appdata_falls_back(self):
        from nerveforge import paths
        with patch.object(paths.os, "name", "nt"), \
             patch.object(paths, "Path", WindowsPathStub("C:/Users/u")), \
             patch.dict("os.environ", {}, clear=True):
            result = paths.config_dir().as_posix()
        self.assertEqual(result, "C:/Users/u/AppData/Roaming/NerveForge")

    def test_windows_data_dir_uses_localappdata(self):
        from nerveforge import paths
        with patch.object(paths.os, "name", "nt"), \
             patch.object(paths, "Path", WindowsPathStub("C:/Users/u")), \
             patch.dict("os.environ", {"LOCALAPPDATA": "C:/local"}):
            result = paths.data_dir().as_posix()
        self.assertEqual(result, "C:/local/NerveForge/data")

    def test_windows_data_dir_without_localappdata_falls_back(self):
        from nerveforge import paths
        with patch.object(paths.os, "name", "nt"), \
             patch.object(paths, "Path", WindowsPathStub("C:/Users/u")), \
             patch.dict("os.environ", {}, clear=True):
            result = paths.data_dir().as_posix()
        self.assertEqual(result, "C:/Users/u/AppData/Local/NerveForge/data")

    def test_posix_data_dir(self):
        from nerveforge import paths
        home = Path("/home/u")
        with patch.object(paths.os, "name", "posix"), \
             patch.object(paths.Path, "home", return_value=home):
            self.assertEqual(paths.data_dir(), home / ".local" / "share" / "nerveforge")

    def test_an_explicit_workspace_wins(self):
        from nerveforge import paths
        with patch.dict("os.environ", {"NERVEFORGE_WORKSPACE": "/srv/ws"}):
            self.assertEqual(paths.workspace_dir(), Path("/srv/ws"))

    def test_the_workspace_default_is_under_home(self):
        from nerveforge import paths
        home = Path("/home/u")
        with patch.dict("os.environ", {}, clear=True), \
             patch.object(paths.Path, "home", return_value=home):
            self.assertEqual(paths.workspace_dir(), home / "NerveForgeProjects")

    def test_a_tilde_workspace_is_expanded(self):
        from nerveforge import paths
        expected = Path.home() / "projects"
        with patch.dict("os.environ", {"NERVEFORGE_WORKSPACE": "~/projects"}):
            self.assertEqual(paths.workspace_dir(), expected)

    def test_a_blank_workspace_is_ignored(self):
        from nerveforge import paths
        home = Path("/home/u")
        with patch.dict("os.environ", {"NERVEFORGE_WORKSPACE": "   "}), \
             patch.object(paths.Path, "home", return_value=home):
            self.assertEqual(paths.workspace_dir(), home / "NerveForgeProjects")

    def test_secure_chmod_is_a_no_op_on_windows(self):
        from nerveforge import paths
        target = MagicMock()
        with patch.object(paths.os, "name", "nt"):
            paths.secure_chmod(target, 0o600)
        target.chmod.assert_not_called()

    def test_secure_chmod_sets_the_mode_on_posix(self):
        from nerveforge import paths
        target = MagicMock()
        with patch.object(paths.os, "name", "posix"):
            paths.secure_chmod(target, 0o600)
        target.chmod.assert_called_once_with(0o600)


if __name__ == "__main__":
    unittest.main()
