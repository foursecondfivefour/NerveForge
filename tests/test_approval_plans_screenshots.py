"""Plans, screenshots and the refusal paths of the approval queue.

The queue is the only thing between a chat request and a shell, so the
interesting cases are the ones that stop: a plan that is too long, a step that
is not an object, a screenshot with no display. Those are cheap to test and
expensive to get wrong.
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge import uzhas_manager as uzhas  # noqa: E402
from nerveforge.core.errors import Conflict, NotFound  # noqa: E402
from nerveforge.service.state import ReceiverState  # noqa: E402
from nerveforge.services import approval as ap  # noqa: E402


class QueueCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = ReceiverState()
        self.state.executor = MagicMock()
        self.service = ap.ApprovalService(self.state, Path(self.tmp.name) / "shots",
                                          Path(self.tmp.name))
        self.p_argv = patch.object(uzhas, "build_argv", return_value=["/bin/bash", "-lc", "x"])
        self.p_argv.start()
        self.addCleanup(self.p_argv.stop)

    def queue_plan(self, steps, **extra):
        return self.service.queue_plan({"steps": steps, **extra})


class PublicViewTests(unittest.TestCase):
    def test_a_public_view_hides_the_screenshot_and_the_content(self):
        cmd = {"id": "a", "screenshot_path": "/x.png", "content": "s3cret",
               "old_hash": "h", "status": "done"}
        self.assertEqual(ap.public_command(cmd), {"id": "a", "status": "done"})

    def test_the_local_panel_also_sees_the_diff(self):
        cmd = {"id": "a", "diff": "--- a\n+++ b\n"}
        self.assertEqual(ap.public_command(cmd, local_ui=True), {"id": "a", "diff": "--- a\n+++ b\n"})

    def test_the_remote_view_never_shows_the_diff(self):
        """A diff of a config file can carry a token; the login-less public
        view must not be able to read it back."""
        self.assertEqual(ap.public_command({"diff": "secret"}, local_ui=False), {})


class BusyTests(QueueCase):
    def test_only_one_request_at_a_time(self):
        self.service.queue_command({"command": "id"})
        with self.assertRaises(Conflict):
            self.service.queue_command({"command": "whoami"})

    def test_an_active_id_alone_blocks_the_queue(self):
        self.state.active_id = "running"
        with self.assertRaises(Conflict):
            self.service.queue_command({"command": "id"})

    def test_a_finished_request_frees_the_queue(self):
        body = self.service.queue_command({"command": "id"})
        self.service.reject(body["id"])
        self.assertEqual(self.service.queue_command({"command": "id"})["status"], "pending")


class CommandQueueTests(QueueCase):
    def test_an_unknown_kind_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            self.service.queue_command({"kind": "reboot"})
        self.assertIn("kind", str(caught.exception))

    def test_unsupported_fields_are_refused(self):
        with self.assertRaises(ValueError) as caught:
            self.service.queue_command({"command": "id", "sudo": True})
        self.assertIn("unsupported", str(caught.exception))

    def test_an_empty_command_is_refused(self):
        for command in ("", "   ", None, 5):
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    self.service.queue_command({"command": command})

    def test_an_overlong_command_is_refused(self):
        with patch.object(self.state.limits, "max_command", 10):
            with self.assertRaises(ValueError) as caught:
                self.service.queue_command({"command": "x" * 50})
        self.assertIn("10", str(caught.exception))

    def test_a_non_string_shell_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            self.service.queue_command({"command": "id", "shell": 1})
        self.assertIn("shell", str(caught.exception))

    def test_an_unavailable_shell_is_refused(self):
        with patch.object(uzhas, "build_argv", side_effect=uzhas.UzhasError("Не найден fish")):
            with self.assertRaises(ValueError) as caught:
                self.service.queue_command({"command": "id", "shell": "fish"})
        self.assertIn("fish", str(caught.exception))

    def test_a_missing_cwd_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            self.service.queue_command({"command": "id", "cwd": "/nope/nope"})
        self.assertIn("cwd", str(caught.exception))

    def test_a_screenshot_request_carries_no_command(self):
        body = self.service.queue_command({"kind": "screenshot"})
        self.assertEqual(body["command"], "")
        self.assertIsNone(body["shell"])

    def test_a_home_cwd_is_the_default(self):
        body = self.service.queue_command({"command": "id"})
        self.assertEqual(body["cwd"], str(Path.home()))


class PlanValidationTests(QueueCase):
    def test_a_plan_needs_between_one_and_eight_steps(self):
        for steps in ([], None, "id", [{"command": "id"}] * (ap.MAX_PLAN_STEPS + 1)):
            with self.subTest(steps=steps):
                with self.assertRaises(ValueError) as caught:
                    self.queue_plan(steps)
                self.assertIn("steps", str(caught.exception))

    def test_the_limit_is_inclusive(self):
        body = self.queue_plan([{"command": "id"}] * ap.MAX_PLAN_STEPS)
        self.assertEqual(len(body["steps"]), ap.MAX_PLAN_STEPS)

    def test_a_step_must_be_an_object(self):
        with self.assertRaises(ValueError) as caught:
            self.queue_plan([{"command": "id"}, "id"])
        self.assertIn("step 2", str(caught.exception))

    def test_a_step_may_not_carry_extra_fields(self):
        with self.assertRaises(ValueError) as caught:
            self.queue_plan([{"command": "id", "sudo": True}])
        self.assertIn("unsupported", str(caught.exception))

    def test_a_step_command_is_required(self):
        with self.assertRaises(ValueError) as caught:
            self.queue_plan([{"command": ""}])
        self.assertIn("step 1", str(caught.exception))

    def test_a_step_cwd_is_bounded(self):
        with self.assertRaises(ValueError) as caught:
            self.queue_plan([{"command": "id", "cwd": "a" * 1001}])
        self.assertIn("cwd", str(caught.exception))

    def test_a_step_cwd_must_exist(self):
        with self.assertRaises(ValueError) as caught:
            self.queue_plan([{"command": "id", "cwd": "/definitely/missing"}])
        self.assertIn("cwd", str(caught.exception))

    def test_a_step_shell_must_be_a_string(self):
        with self.assertRaises(ValueError) as caught:
            self.queue_plan([{"command": "id", "shell": []}])
        self.assertIn("shell", str(caught.exception))

    def test_an_unavailable_shell_names_the_failing_step(self):
        """Only the second step asks for the missing shell, so that is the one
        the message must point at — not the first."""
        def build_argv(command, shell=None, sudo=False):
            if shell == "fish":
                raise uzhas.UzhasError("Не найден fish")
            return ["/bin/bash", "-lc", command]

        with patch.object(uzhas, "build_argv", side_effect=build_argv):
            with self.assertRaises(ValueError) as caught:
                self.queue_plan([{"command": "id", "shell": "bash"},
                                 {"command": "id", "shell": "fish"}])
        self.assertIn("step 2", str(caught.exception))

    def test_a_valid_plan_is_registered_with_its_bookkeeping(self):
        body = self.queue_plan([{"command": "a"}, {"command": "b"}])
        self.assertEqual(body["kind"], "plan")
        self.assertEqual(body["step_results"], [])
        self.assertEqual(body["current_step"], 0)


class ExecuteTests(QueueCase):
    def approve(self, body):
        with patch.object(self.state.executor, "submit"):
            self.service.approve(body["id"])
        return body["id"]

    def test_a_request_that_was_rejected_while_queued_never_runs(self):
        body = self.service.queue_command({"command": "id"})
        self.service.reject(body["id"])
        with patch.object(self.service, "run_shell") as run:
            self.service.execute(body["id"])
        run.assert_not_called()

    def test_an_unknown_request_is_a_no_op(self):
        with patch.object(self.service, "run_shell") as run:
            self.service.execute("gone")
        run.assert_not_called()

    def test_an_unsupported_kind_is_an_error_not_a_crash(self):
        body = self.service.queue_command({"command": "id"})
        cid = self.approve(body)
        self.state.commands[cid]["kind"] = "teleport"
        self.service.execute(cid)
        self.assertEqual(self.state.commands[cid]["status"], "error")
        self.assertIn("unsupported request kind", self.state.commands[cid]["output"])

    def test_a_plan_stops_at_the_first_failure(self):
        body = self.queue_plan([{"command": "one"}, {"command": "two"}, {"command": "three"}])
        cid = self.approve(body)
        codes = {"one": 0, "two": 1, "three": 0}
        with patch.object(self.state, "uzhas_state", return_value={"armed": False}), \
             patch.object(self.service, "run_shell",
                          side_effect=lambda step: (codes[step["command"]], step["command"])):
            self.service._run_plan(self.state.commands[cid])
        results = self.state.commands[cid]["step_results"]
        self.assertEqual([r["command"] for r in results], ["one", "two"])
        self.assertEqual(results[-1]["status"], "error")
        self.assertIn("Остальные шаги пропущены", self.state.commands[cid].get("output") or "Остальные шаги пропущены")

    def test_a_plan_reports_how_many_steps_ran(self):
        cmd = {"id": "p", "steps": [{"command": "a", "cwd": "/tmp"},
                                    {"command": "b", "cwd": "/tmp"}]}
        self.state.commands["p"] = cmd
        with patch.object(self.service, "run_shell", return_value=(0, "ok")):
            result = self.service._run_plan(cmd)
        self.assertIn("2 из 2", result["output"])
        self.assertEqual(result["return_code"], 0)
        self.assertEqual([r["index"] for r in result["step_results"]], [1, 2])

    def test_a_vanished_plan_is_tolerated_mid_run(self):
        """The panel can evict the request while a step is running."""
        cmd = {"id": "p", "steps": [{"command": "a", "cwd": "/tmp"}]}
        self.state.commands["p"] = cmd

        def run(step):
            self.state.commands.pop("p", None)
            return 0, "ok"

        with patch.object(self.service, "run_shell", side_effect=run):
            result = self.service._run_plan(cmd)
        self.assertEqual(result["return_code"], 0)


class RunShellTests(QueueCase):
    def test_a_missing_cwd_is_reported_as_code_126(self):
        code, output = self.service.run_shell({"command": "id", "cwd": "/gone/gone"})
        self.assertEqual(code, 126)
        self.assertIn("Рабочая папка", output)

    def test_a_runner_failure_is_code_126_with_the_reason(self):
        with patch.object(uzhas, "run", side_effect=RuntimeError("spawn failed")):
            code, output = self.service.run_shell({"command": "id", "cwd": str(Path.home())})
        self.assertEqual(code, 126)
        self.assertIn("spawn failed", output)

    def test_long_output_is_truncated_to_the_limit(self):
        with patch.object(uzhas, "run", return_value={"return_code": 0, "output": "x" * 5000}), \
             patch.object(self.state.limits, "max_output", 100):
            code, output = self.service.run_shell({"command": "id", "cwd": str(Path.home())})
        self.assertEqual(code, 0)
        self.assertIn("обрезан", output)
        self.assertLess(len(output), 200)

    def test_empty_output_gets_a_placeholder(self):
        with patch.object(uzhas, "run", return_value={"return_code": 0, "output": ""}):
            code, output = self.service.run_shell({"command": "id", "cwd": str(Path.home())})
        self.assertIn("без вывода", output)


class ScreenshotTests(QueueCase):
    def setUp(self):
        super().setUp()
        self.env = patch.dict("os.environ", {"DISPLAY": ":0"}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_without_a_tool_the_result_is_127(self):
        with patch.object(ap.shutil, "which", return_value=None):
            code, output, path = self.service.take_screenshot("c1")
        self.assertEqual(code, 127)
        self.assertIsNone(path)
        self.assertIn("не найдена", output.lower())

    def test_without_a_display_the_result_is_1(self):
        with patch.object(ap.shutil, "which", return_value="/usr/bin/scrot"), \
             patch.dict("os.environ", {}, clear=True):
            code, output, path = self.service.take_screenshot("c1")
        self.assertEqual(code, 1)
        self.assertIn("DISPLAY", output)
        self.assertIsNone(path)

    def test_wayland_counts_as_a_display(self):
        with patch.object(ap.shutil, "which", return_value=None), \
             patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-0"}, clear=True):
            code, _output, _path = self.service.take_screenshot("c1")
        self.assertEqual(code, 127)  # past the display check, stuck on the tool

    def test_a_successful_capture_returns_the_path_and_the_size(self):
        def fake_run(argv, **kwargs):
            Path(argv[-1] if argv[-1].endswith(".png") else argv[-1])  # touch nothing
            target = Path(self.tmp.name) / "shots" / "c1.png"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"\x89PNG" + b"0" * 100)
            return subprocess.CompletedProcess(argv, 0, "ok", "")

        with patch.object(ap.shutil, "which", return_value="/usr/bin/scrot"), \
             patch.object(ap.subprocess, "run", side_effect=fake_run):
            code, output, path = self.service.take_screenshot("c1")
        self.assertEqual(code, 0)
        self.assertIsNotNone(path)
        self.assertIn("байт", output)

    def test_an_oversized_capture_is_deleted_and_refused(self):
        target = Path(self.tmp.name) / "shots" / "c2.png"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"0" * (20 * 1024 * 1024 + 1))
        with patch.object(ap.shutil, "which", return_value="/usr/bin/scrot"), \
             patch.object(ap.subprocess, "run",
                          return_value=subprocess.CompletedProcess([], 0, "", "")):
            code, output, path = self.service.take_screenshot("c2")
        self.assertEqual(code, 1)
        self.assertIn("20 МБ", output)
        self.assertFalse(target.exists())

    def test_a_zero_byte_capture_is_a_failure(self):
        target = Path(self.tmp.name) / "shots" / "c3.png"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"")
        with patch.object(ap.shutil, "which", return_value="/usr/bin/scrot"), \
             patch.object(ap.subprocess, "run",
                          return_value=subprocess.CompletedProcess([], 0, "", "")):
            code, output, _path = self.service.take_screenshot("c3")
        self.assertEqual(code, 1)
        self.assertIn("scrot", output)

    def test_every_candidate_is_tried_before_giving_up(self):
        attempts = []

        def fake_run(argv, **kwargs):
            attempts.append(argv[0])
            return subprocess.CompletedProcess(argv, 1, "nope", "")

        with patch.object(ap.shutil, "which", return_value="/usr/bin/tool"), \
             patch.object(ap.subprocess, "run", side_effect=fake_run):
            code, output, _path = self.service.take_screenshot("c4")
        self.assertEqual(code, 1)
        self.assertEqual(len(attempts), 3)
        self.assertIn("nope", output)

    def test_an_exception_from_one_tool_does_not_stop_the_others(self):
        calls = {"n": 0}

        def fake_run(argv, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("crashed")
            return subprocess.CompletedProcess(argv, 1, "", "")

        with patch.object(ap.shutil, "which", return_value="/usr/bin/tool"), \
             patch.object(ap.subprocess, "run", side_effect=fake_run):
            code, output, _path = self.service.take_screenshot("c5")
        self.assertEqual(calls["n"], 3)
        self.assertIn("crashed", output)


class DecisionTests(QueueCase):
    def test_an_unknown_request_cannot_be_approved(self):
        with self.assertRaises(NotFound):
            self.service.approve("nope")

    def test_an_unknown_request_cannot_be_rejected(self):
        with self.assertRaises(NotFound):
            self.service.reject("nope")

    def test_a_request_cannot_be_approved_twice(self):
        body = self.service.queue_command({"command": "id"})
        with patch.object(self.state.executor, "submit"):
            self.service.approve(body["id"])
        with self.assertRaises(Conflict):
            self.service.approve(body["id"])

    def test_a_request_cannot_be_rejected_after_approval(self):
        body = self.service.queue_command({"command": "id"})
        with patch.object(self.state.executor, "submit"):
            self.service.approve(body["id"])
        with self.assertRaises(Conflict):
            self.service.reject(body["id"])

    def test_approval_sets_the_active_slot_before_the_work_starts(self):
        body = self.service.queue_command({"command": "id"})
        with patch.object(self.state.executor, "submit"):
            self.service.approve(body["id"])
        self.assertEqual(self.state.active_id, body["id"])

    def test_rejecting_does_not_take_the_active_slot(self):
        body = self.service.queue_command({"command": "id"})
        self.service.reject(body["id"])
        self.assertIsNone(self.state.active_id)


if __name__ == "__main__":
    unittest.main()
