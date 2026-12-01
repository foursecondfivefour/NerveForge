"""Approval queue: what happens between "queue this" and "the box ran it".

At 8.1.0 this module sat at 25% coverage — the lowest in the project, and the
wrong place to leave a hole: everything that runs on the machine passes through
here. The tests below pin the arrow rather than the targets:

    queue -> pending -> approved -> executing -> done | error

plus the two properties that make the design worth having: only one request is
in flight at a time, and nothing runs without an explicit approval.
"""
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge.core.errors import Conflict, NotFound  # noqa: E402
from nerveforge.service.state import ReceiverState  # noqa: E402
from nerveforge.services.approval import ApprovalService, public_command  # noqa: E402


class SyncExecutor:
    """Runs submitted work inline, so a test can assert on the result."""

    def submit(self, fn, *args, **kwargs):
        fn(*args, **kwargs)
        return MagicMock()


class RecordingExecutor:
    """Collects submissions without running them."""

    def __init__(self):
        self.pending = []

    def submit(self, fn, *args, **kwargs):
        self.pending.append((fn, args, kwargs))
        return MagicMock()

    def run_all(self):
        while self.pending:
            fn, args, kwargs = self.pending.pop(0)
            fn(*args, **kwargs)


class ApprovalTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)
        self.screen_dir = self.data_dir / "screenshots"
        self.screen_dir.mkdir()
        self.state = ReceiverState(self.data_dir)
        self.state.executor = RecordingExecutor()
        self.service = ApprovalService(self.state, self.screen_dir, self.data_dir)

    def tearDown(self):
        self.tmp.cleanup()

    def queue(self, **overrides):
        payload = {"kind": "command", "command": "echo hi", "cwd": self.tmp.name}
        payload.update(overrides)
        payload = {k: v for k, v in payload.items() if v is not None}
        return self.service.queue_command(payload)

    def set_status(self, cid, status):
        with self.state.lock:
            self.state.commands[cid]["status"] = status

    @staticmethod
    def fake_run(code=0, output="hello"):
        """A stand-in for ``uzhas.run`` so these tests describe the queue and
        not the platform's shell."""
        return {"status": "ok" if code == 0 else "error",
                "return_code": code, "output": output}

    def run_pending(self):
        """Let the recorded executor finish everything it was handed."""
        self.state.executor.run_all()
        deadline = time.time() + 2
        while time.time() < deadline:
            if not any(c.get("status") == "executing" for c in self.state.commands.values()):
                return
            time.sleep(0.01)
        self.fail("execution did not settle")


class QueueingTests(ApprovalTestCase):
    def test_a_valid_command_becomes_pending(self):
        item = self.queue()
        self.assertEqual(item["status"], "pending")
        self.assertEqual(item["kind"], "command")
        self.assertEqual(item["command"], "echo hi")
        self.assertIsNone(item["output"])
        self.assertIsNone(item["return_code"])
        self.assertIn(item["id"], self.state.commands)

    def test_only_one_request_may_be_pending(self):
        """Two pending commands would mean approving one runs both."""
        self.queue()
        with self.assertRaises(Conflict):
            self.queue(command="echo second")

    def test_an_active_job_blocks_the_queue_too(self):
        self.state.active_id = "full-access-job"
        with self.assertRaises(Conflict):
            self.queue()

    def test_unknown_kind_is_refused(self):
        with self.assertRaises(ValueError):
            self.service.queue_command({"kind": "rm-rf", "command": "x"})

    def test_unexpected_fields_are_refused(self):
        """The allowlist is the point: extra fields are how a request smuggles
        behaviour the panel never showed the user."""
        for extra in ({"sudo": True}, {"env": {"PATH": "/evil"}}, {"timeout_seconds": 1}):
            with self.subTest(extra=extra):
                with self.assertRaises(ValueError):
                    self.queue(**extra)

    def test_command_text_is_validated(self):
        for bad in ("", "   ", "\n\t"):
            with self.subTest(command=bad):
                with self.assertRaises(ValueError):
                    self.queue(command=bad)

    def test_a_command_over_the_limit_is_refused(self):
        limit = self.state.limits.max_command
        with self.assertRaises(ValueError):
            self.queue(command="x" * (limit + 1))

    def test_a_command_at_the_limit_is_accepted(self):
        limit = self.state.limits.max_command
        item = self.queue(command="x" * limit)
        self.assertEqual(len(item["command"]), limit)

    def test_an_unsupported_shell_is_refused(self):
        with self.assertRaises(ValueError):
            self.queue(shell="ksh-1993")

    def test_cwd_must_exist(self):
        with self.assertRaises(ValueError):
            self.queue(cwd=str(self.data_dir / "does-not-exist"))

    def test_cwd_must_be_a_string_of_sane_length(self):
        with self.assertRaises(ValueError):
            self.queue(cwd="x" * 1001)
        with self.assertRaises(ValueError):
            self.queue(cwd=123)

    def test_a_screenshot_request_carries_no_command(self):
        item = self.service.queue_command({"kind": "screenshot", "cwd": self.tmp.name})
        self.assertEqual(item["kind"], "screenshot")
        self.assertEqual(item["command"], "")
        self.assertIsNone(item["shell"])

    def test_history_is_bounded(self):
        for index in range(120):
            cid = f"c{index}"
            with self.state.lock:
                self.state.commands[cid] = {"id": cid, "status": "done",
                                            "created_at": float(index)}
        self.queue()
        self.assertLessEqual(len(self.state.commands), 101)


class DecisionTests(ApprovalTestCase):
    def test_approve_marks_executing_and_hands_off(self):
        item = self.queue()
        result = self.service.approve(item["id"])
        self.assertEqual(result["status"], "executing")
        self.assertEqual(len(self.state.executor.pending), 1)
        self.assertEqual(self.state.active_id, item["id"])

    def test_approving_unknown_id_is_not_found(self):
        with self.assertRaises(NotFound):
            self.service.approve("nope")

    def test_a_request_cannot_be_approved_twice(self):
        item = self.queue()
        self.service.approve(item["id"])
        with self.assertRaises(Conflict):
            self.service.approve(item["id"])

    def test_reject_finishes_without_running(self):
        item = self.queue()
        result = self.service.reject(item["id"])
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(self.state.executor.pending, [])
        self.assertIsNone(self.state.active_id)
        self.assertIn("finished_at", self.state.commands[item["id"]])

    def test_rejecting_a_finished_request_is_a_conflict(self):
        item = self.queue()
        self.service.reject(item["id"])
        with self.assertRaises(Conflict):
            self.service.reject(item["id"])

    def test_rejecting_unknown_id_is_not_found(self):
        with self.assertRaises(NotFound):
            self.service.reject("nope")

    def test_a_pending_request_that_was_dropped_does_not_run(self):
        """execute() re-checks the status: a request cancelled between submit
        and pickup must not run."""
        item = self.queue()
        self.set_status(item["id"], "rejected")
        self.service.execute(item["id"])
        self.assertEqual(self.state.commands[item["id"]]["status"], "rejected")
        self.assertIsNone(self.state.active_id)


class ExecutionTests(ApprovalTestCase):
    def test_a_successful_command_is_recorded_as_done(self):
        item = self.queue(command="printf hello")
        self.service.approve(item["id"])
        with patch("nerveforge.services.approval.uzhas.run", return_value=self.fake_run()):
            self.state.executor.run_all()
        stored = self.state.commands[item["id"]]
        self.assertEqual(stored["status"], "done")
        self.assertEqual(stored["return_code"], 0)
        self.assertIn("hello", stored["output"])
        self.assertIsNone(self.state.active_id)

    def test_a_failing_command_is_recorded_as_error(self):
        item = self.queue(command="exit 3")
        self.service.approve(item["id"])
        with patch("nerveforge.services.approval.uzhas.run",
                   return_value=self.fake_run(code=3, output="")):
            self.state.executor.run_all()
        stored = self.state.commands[item["id"]]
        self.assertEqual(stored["status"], "error")
        self.assertEqual(stored["return_code"], 3)

    def test_sudo_is_refused_before_the_shell(self):
        """The bridge is not a privilege-escalation path, whatever the user typed."""
        item = self.queue(command="sudo rm -rf /")
        self.service.approve(item["id"])
        self.state.executor.run_all()
        stored = self.state.commands[item["id"]]
        self.assertEqual(stored["return_code"], 126)
        self.assertIn("sudo", stored["output"])

    def test_a_vanished_cwd_is_reported_not_raised(self):
        item = self.queue()
        Path(self.tmp.name).rename(Path(self.tmp.name + "-gone"))
        try:
            self.service.approve(item["id"])
            self.state.executor.run_all()
            stored = self.state.commands[item["id"]]
            self.assertEqual(stored["return_code"], 126)
            self.assertIn("папка", stored["output"].lower())
        finally:
            Path(self.tmp.name + "-gone").rename(Path(self.tmp.name))

    def test_output_is_truncated_to_the_limit(self):
        self.state.set_limits(max_output=64)
        item = self.queue(command="printf x")
        self.service.approve(item["id"])
        with patch("nerveforge.services.approval.uzhas.run",
                   return_value=self.fake_run(output="x" * 500)):
            self.state.executor.run_all()
        output = self.state.commands[item["id"]]["output"]
        self.assertLessEqual(len(output), 64 + len("\n… вывод обрезан …"))
        self.assertIn("обрезан", output)

    def test_a_raising_kind_leaves_the_queue_usable(self):
        """An unexpected failure must still clear active_id, or nothing else
        can ever be queued."""
        item = self.queue()
        self.service.approve(item["id"])
        with patch.object(self.service, "run_shell", side_effect=RuntimeError("boom")):
            self.state.executor.run_all()
        stored = self.state.commands[item["id"]]
        self.assertEqual(stored["status"], "error")
        self.assertEqual(stored["return_code"], 1)
        self.assertIsNone(self.state.active_id)
        self.queue(command="echo next")   # the queue is not stuck

    def test_a_system_action_is_executed_through_config_manager(self):
        with self.state.lock:
            cid = "sys-1"
            self.state.commands[cid] = {
                "id": cid, "kind": "system_action", "action": "daemon_reload",
                "status": "executing", "created_at": 0.0, "shell": None,
                "command": "", "cwd": self.tmp.name, "screenshot_path": None,
            }
        self.state.active_id = cid
        with patch("nerveforge.services.approval.cfg.run_system_action",
                   return_value={"ok": True}) as action:
            self.service.execute(cid)
        action.assert_called_once_with("daemon_reload", None)
        self.assertEqual(self.state.commands[cid]["status"], "done")

    def test_a_config_edit_is_executed_and_records_the_backup(self):
        with self.state.lock:
            cid = "cfg-1"
            self.state.commands[cid] = {
                "id": cid, "kind": "config_edit", "path": "/tmp/x.conf",
                "content": "new", "old_hash": "abc", "status": "executing",
                "created_at": 0.0, "shell": None, "command": "",
                "cwd": self.tmp.name, "screenshot_path": None,
            }
        self.state.active_id = cid
        with patch("nerveforge.services.approval.cfg.apply_edit",
                   return_value={"backup": "/tmp/x.conf.bak"}) as edit:
            self.service.execute(cid)
        edit.assert_called_once_with("/tmp/x.conf", "new", "abc")
        stored = self.state.commands[cid]
        self.assertEqual(stored["status"], "done")
        self.assertEqual(stored["backup"], "/tmp/x.conf.bak")

    def test_an_unknown_kind_fails_closed(self):
        with self.state.lock:
            cid = "weird"
            self.state.commands[cid] = {
                "id": cid, "kind": "teleport", "status": "executing",
                "created_at": 0.0, "command": "", "shell": None,
                "cwd": self.tmp.name, "screenshot_path": None,
            }
        self.state.active_id = cid
        self.service.execute(cid)
        stored = self.state.commands[cid]
        self.assertEqual(stored["status"], "error")
        self.assertIn("unsupported", stored["output"])
        self.assertIsNone(self.state.active_id)


class PlanTests(ApprovalTestCase):
    def test_a_plan_stops_at_the_first_failure(self):
        # Через queue_plan, а не register: именно он проставляет shell каждому шагу.
        plan = self.service.queue_plan({"steps": [{"command": "printf one"},
                                                 {"command": "exit 4"},
                                                 {"command": "printf three"}]})
        self.service.approve(plan["id"])
        replies = [self.fake_run(0, "one"), self.fake_run(4, ""), self.fake_run(0, "three")]
        with patch("nerveforge.services.approval.uzhas.run", side_effect=replies):
            self.state.executor.run_all()
        stored = self.state.commands[plan["id"]]
        self.assertEqual(stored["status"], "error")
        self.assertEqual(stored["return_code"], 4)
        # Два шага выполнено (второй упал), третий пропущен — не запущен.
        self.assertEqual(len(stored["step_results"]), 2)
        self.assertEqual([r["return_code"] for r in stored["step_results"]], [0, 4])
        self.assertIn("пропущены", stored["output"])

    def test_a_plan_records_every_step(self):
        plan = self.service.queue_plan({"steps": [{"command": "printf a"},
                                                 {"command": "printf b"}]})
        self.service.approve(plan["id"])
        with patch("nerveforge.services.approval.uzhas.run",
                   return_value=self.fake_run(0, "ok")):
            self.state.executor.run_all()
        stored = self.state.commands[plan["id"]]
        self.assertEqual(stored["status"], "done")
        self.assertEqual(len(stored["step_results"]), 2)
        self.assertEqual([r["return_code"] for r in stored["step_results"]], [0, 0])

    def test_plan_input_is_validated(self):
        for bad in ({"steps": []}, {"steps": "not-a-list"},
                    {"steps": [{"command": ""}]}, {"steps": [{"command": "x", "extra": 1}]},
                    {"steps": [{"command": "x"}] * 9}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.service.queue_plan(bad)

    def test_a_plan_step_with_a_bad_cwd_is_refused(self):
        with self.assertRaises(ValueError):
            self.service.queue_plan({"steps": [{"command": "x", "cwd": "/nope/nope"}]})


class ScreenshotTests(ApprovalTestCase):
    def test_a_screenshot_is_queued_with_its_own_kind(self):
        item = self.service.queue_command({"kind": "screenshot", "cwd": self.tmp.name})
        self.assertEqual(item["kind"], "screenshot")

    @unittest.skipIf(sys.platform == "win32", "uses a POSIX shell tool")
    def test_take_screenshot_reports_a_missing_tool(self):
        with patch("nerveforge.services.approval.shutil.which", return_value=None):
            code, output, path = self.service.take_screenshot("cid")
        self.assertEqual(code, 127)
        self.assertIsNone(path)
        self.assertIn("снимка", output.lower())


class PublicViewTests(unittest.TestCase):
    def test_the_public_shape_hides_where_the_files_are(self):
        """The queue is readable without a token, so it must not hand out the
        paths of files it wrote or the payload of a pending edit."""
        cmd = {"id": "1", "kind": "config_edit", "command": "echo hi",
               "path": "/etc/x.conf", "content": "SECRET", "old_hash": "abc",
               "diff": "@@ -1 +1 @@", "screenshot_path": "/home/u/.x/1.png",
               "cwd": "/tmp", "status": "pending"}
        view = public_command(cmd)
        for hidden in ("screenshot_path", "content", "old_hash", "diff"):
            self.assertNotIn(hidden, view)
        self.assertEqual(view["path"], "/etc/x.conf")
        self.assertEqual(view["command"], "echo hi")

    def test_the_local_view_keeps_the_diff(self):
        cmd = {"id": "1", "content": "x", "diff": "@@ -1 +1 @@"}
        self.assertEqual(public_command(cmd, local_ui=True)["diff"], "@@ -1 +1 @@")
        self.assertNotIn("content", public_command(cmd, local_ui=True))

    def test_an_unknown_field_is_passed_through(self):
        """The filter is a blocklist, not an allowlist: a new field shows up
        publicly unless it is added to `blocked`."""
        self.assertEqual(public_command({"future": "value"}), {"future": "value"})


if __name__ == "__main__":
    unittest.main()
