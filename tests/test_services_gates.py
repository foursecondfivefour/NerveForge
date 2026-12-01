"""The gates in front of config edits and the project workspace.

`configs.py` (23%) and `workspace.py` (37%) were the two other thin spots. Both
sit behind a switch: nothing here runs unless YOLO or full access is on. That is
exactly the code that must not be covered by the happy path alone, because a
gate with a hole does not look broken — it looks like it works.
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge import platform_support as host  # noqa: E402
from nerveforge import workspace_manager as ws  # noqa: E402
from nerveforge.core.errors import Forbidden, TooManyRequests  # noqa: E402
from nerveforge.service.state import ReceiverState  # noqa: E402
from nerveforge.services.configs import SYSTEM_ACTIONS, ConfigService  # noqa: E402
from nerveforge.services.workspace import WorkspaceService  # noqa: E402


class SyncExecutor:
    def submit(self, fn, *args, **kwargs):
        fn(*args, **kwargs)
        return MagicMock()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = ReceiverState(self.root / "data")
        self.state.executor = SyncExecutor()
        self.state.limiter_workspace.reset()
        self.state.limiter_yolo.reset()

    def tearDown(self):
        self.tmp.cleanup()


class ConfigEditTests(Base):
    def setUp(self):
        super().setUp()
        self.hook = MagicMock(side_effect=lambda item: {**item, "id": "abcd1234-queued",
                                                        "status": "pending"})
        self.service = ConfigService(self.state, MagicMock(), self.hook)

    def test_an_edit_is_queued_with_a_diff_and_validation(self):
        target = self.root / "app.ini"
        target.write_text("[main]\nvalue = old\n", encoding="utf-8")
        with patch("nerveforge.config_manager.allowed_config_path",
                   return_value=(target, "user", False)), \
             patch("nerveforge.config_manager.validate_text", return_value="ok"):
            result = self.service.queue_edit({"path": str(target),
                                              "content": "[main]\nvalue = new\n"})
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["kind"], "config_edit")
        self.assertEqual(result["id"], "abcd1234-queued")
        item = self.hook.call_args[0][0]
        self.assertIn("old_hash", item)
        self.assertIn("diff", item)
        self.assertIn("validation", item)

    def test_an_identical_edit_is_refused(self):
        """Nothing to approve, so nothing should reach the queue."""
        target = self.root / "same.ini"
        target.write_text("[main]\nvalue = same\n", encoding="utf-8")
        with patch("nerveforge.config_manager.allowed_config_path",
                   return_value=(target, "user", False)), \
             patch("nerveforge.config_manager.validate_text", return_value="ok"):
            with self.assertRaises(ValueError):
                self.service.queue_edit({"path": str(target),
                                         "content": "[main]\nvalue = same\n"})
        self.hook.assert_not_called()

    def test_a_crlf_file_equals_an_lf_edit(self):
        """Windows checkouts are CRLF; the browser sends LF. Without newline
        normalisation an unchanged file reads as edited, and the guard below is
        what stops a no-op edit from occupying the approval queue."""
        target = self.root / "crlf.ini"
        target.write_bytes(b"[main]\r\nvalue = same\r\n")
        with patch("nerveforge.config_manager.allowed_config_path",
                   return_value=(target, "user", False)), \
             patch("nerveforge.config_manager.validate_text", return_value="ok"):
            with self.assertRaises(ValueError):
                self.service.queue_edit({"path": str(target),
                                         "content": "[main]\nvalue = same\n"})
        self.hook.assert_not_called()

    def test_non_string_input_is_refused(self):
        for bad in ({"path": 1, "content": "x"}, {"path": "/x", "content": None}, {}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.service.queue_edit(bad)

    def test_a_system_edit_asks_for_admin_once(self):
        target = self.root / "etc.ini"
        with patch("nerveforge.config_manager.allowed_config_path",
                   return_value=(target, "system", True)), \
             patch("nerveforge.config_manager.ensure_admin") as ensure, \
             patch("nerveforge.config_manager.read_config", return_value=None), \
             patch("nerveforge.config_manager.validate_text", return_value={"ok": True}), \
             patch("nerveforge.config_manager.diff_text", return_value="@@ -0 +1 @@"):
            self.service.queue_edit({"path": str(target), "content": "[main]\nvalue = 1\n"})
        ensure.assert_called_once()

    def test_a_new_file_has_no_old_hash(self):
        target = self.root / "fresh.ini"
        with patch("nerveforge.config_manager.allowed_config_path",
                   return_value=(target, "user", False)), \
             patch("nerveforge.config_manager.validate_text", return_value="ok"):
            self.service.queue_edit({"path": str(target), "content": "[main]\nvalue = 1\n"})
        self.assertIsNone(self.hook.call_args[0][0]["old_hash"])


class SystemActionTests(Base):
    def setUp(self):
        super().setUp()
        self.hook = MagicMock(side_effect=lambda item: {**item, "id": "beef5678",
                                                        "status": "pending"})
        self.service = ConfigService(self.state, MagicMock(), self.hook)

    def test_each_allowlisted_action_is_queued(self):
        for action in SYSTEM_ACTIONS:
            with self.subTest(action=action):
                payload = {"action": action}
                if "restart" in action:
                    payload["unit"] = "nginx.service"
                with patch("nerveforge.config_manager.ensure_admin"):
                    result = self.service.queue_system_action(payload)
                self.assertEqual(result["kind"], "system_action")

    def test_an_unlisted_action_is_refused(self):
        for action in ("rm_rf", "stop_service", "", None, "restart_service; reboot"):
            with self.subTest(action=action):
                with self.assertRaises(ValueError):
                    self.service.queue_system_action({"action": action})
        self.hook.assert_not_called()

    def test_a_restart_needs_a_unit_name_without_a_path(self):
        bad_units = (None, "", "nginx", "/etc/systemd/system/x.service",
                     "../../evil.service", "a b.service", "x.service; rm -rf /")
        for unit in bad_units:
            with self.subTest(unit=unit):
                with self.assertRaises(ValueError):
                    self.service.queue_system_action({"action": "restart_service", "unit": unit})

    def test_a_valid_unit_name_is_accepted(self):
        for unit in ("nginx.service", "my-app@1.service", "db_pool.service", "a.b.service"):
            with self.subTest(unit=unit):
                with patch("nerveforge.config_manager.ensure_admin"):
                    self.service.queue_system_action({"action": "restart_service", "unit": unit})

    def test_user_actions_do_not_require_admin(self):
        for action in ("user_daemon_reload", "restart_user_service"):
            with self.subTest(action=action):
                payload = {"action": action}
                if "restart" in action:
                    payload["unit"] = "app.service"
                with patch("nerveforge.config_manager.ensure_admin") as ensure:
                    self.service.queue_system_action(payload)
                if action == "user_daemon_reload":
                    ensure.assert_not_called()


class YoloTests(Base):
    def setUp(self):
        super().setUp()
        self.service = ConfigService(self.state, MagicMock(), MagicMock())

    def test_a_disabled_switch_blocks_every_read(self):
        self.state.yolo_enabled = False
        with self.assertRaises(PermissionError):
            self.service.yolo_run({"action": "hardware_report"})

    def test_only_allowlisted_actions_run(self):
        self.state.yolo_enabled = True
        for action in ("hardware_report", "system_report", "config_scan",
                       "config_events", "service_status"):
            with self.subTest(action=action), \
                 patch("nerveforge.config_manager.hardware_report", return_value={}), \
                 patch("nerveforge.config_manager.system_report", return_value={}), \
                 patch("nerveforge.config_manager.service_status", return_value={}), \
                 patch.object(self.service.monitor, "scan", return_value={}), \
                 patch.object(self.service.monitor, "state", return_value={}):
                result = self.service.yolo_run({"action": action})
                self.assertTrue(result["ok"])
                self.assertEqual(result["action"], action)

    def test_an_unlisted_action_is_refused(self):
        self.state.yolo_enabled = True
        for action in ("run_command", "shell", "", None, "restart_service"):
            with self.subTest(action=action):
                with self.assertRaises(ValueError):
                    self.service.yolo_run({"action": action})

    def test_extra_parameters_are_refused(self):
        """A read-only allowlist that accepts extra keys is not read-only."""
        self.state.yolo_enabled = True
        for extra in ({"command": "rm -rf /"}, {"sudo": True}, {"unit": "x", "path": "/"}):
            with self.subTest(extra=extra):
                with self.assertRaises(ValueError):
                    self.service.yolo_run({"action": "hardware_report", **extra})

    def test_the_rate_limit_is_enforced(self):
        self.state.yolo_enabled = True
        for _ in range(10):
            self.service.yolo_run({"action": "hardware_report"})
        with self.assertRaises(TimeoutError):
            self.service.yolo_run({"action": "hardware_report"})

    def test_a_failed_action_is_still_logged(self):
        self.state.yolo_enabled = True
        with patch.object(self.service, "yolo_action", side_effect=RuntimeError("boom")), \
             patch.object(self.state, "log_yolo") as log:
            with self.assertRaises(RuntimeError):
                self.service.yolo_run({"action": "hardware_report"})
        log.assert_called_once()


class WorkspaceGateTests(Base):
    def setUp(self):
        super().setUp()
        self.service = WorkspaceService(self.state)
        self.sandbox = self.root / "project"
        self.sandbox.mkdir()
        # ws.ROOT is the real user's workspace; keep the tests out of it.
        self.p_root = patch.object(ws, "ROOT", self.sandbox)
        self.p_root.start()

    def tearDown(self):
        self.p_root.stop()
        super().tearDown()

    def test_both_switches_off_forbids_everything(self):
        self.state.yolo_enabled = False
        self.assertFalse(self.state.uzhas_state().get("armed"))
        with self.assertRaises(Forbidden):
            self.service.handle("/api/workspace/list", {})

    def test_yolo_alone_is_enough(self):
        self.state.yolo_enabled = True
        result = self.service.handle("/api/workspace/list", {"path": "."})
        self.assertTrue(result["ok"])

    def test_arming_full_access_alone_is_enough(self):
        self.state.yolo_enabled = False
        with patch.object(self.state, "uzhas_state", return_value={"armed": True}):
            self.assertTrue(self.service.handle("/api/workspace/list", {"path": "."})["ok"])

    def test_the_minute_budget_applies(self):
        self.state.yolo_enabled = True
        for _ in range(60):
            self.service.handle("/api/workspace/list", {})
        with self.assertRaises(TooManyRequests):
            self.service.handle("/api/workspace/list", {})

    def test_an_unknown_endpoint_is_404_not_an_error(self):
        self.state.yolo_enabled = True
        result = self.service.handle("/api/workspace/teleport", {})
        self.assertEqual(result["_status"], 404)

    def test_extra_fields_are_refused_per_endpoint(self):
        self.state.yolo_enabled = True
        cases = (("/api/workspace/list", {"path": ".", "recursive": True}),
                 ("/api/workspace/read", {"path": "x", "start": 0}),
                 ("/api/workspace/write", {"path": "x"}))
        for path, payload in cases:
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    self.service.handle(path, payload)

    def test_a_workspace_error_becomes_a_value_error(self):
        self.state.yolo_enabled = True
        with self.assertRaises(ValueError):
            self.service.handle("/api/workspace/read", {"path": "../../etc/passwd"})


class WorkspaceJobTests(Base):
    def setUp(self):
        super().setUp()
        self.service = WorkspaceService(self.state)
        self.sandbox = self.root / "project"
        self.sandbox.mkdir()

    def run_job(self, **overrides):
        payload = {"command": "printf hi", "timeout_seconds": 5}
        payload.update(overrides)
        return self.service.handle("/api/workspace/run", payload)

    def test_a_job_is_queued_then_settles_to_a_final_state(self):
        """Only the lifecycle is asserted, never a platform's exit code: the
        runner refuses on Windows before it reaches a shell, and that refusal
        is still a settled job."""
        self.state.yolo_enabled = True
        result = self.run_job()
        self.assertEqual(result["status"], "queued")
        job = self.service.get_job(result["id"])
        self.assertIsNotNone(job)
        self.assertIn(job["status"], ("done", "error"))
        self.assertIn("finished_at", job)
        self.assertIsInstance(job["return_code"], int)

    def test_without_a_sandbox_the_run_is_refused(self):
        if host.is_windows():
            self.skipTest("sandbox check is POSIX-specific")
        """`run_command` refuses to run unsandboxed. That is the important
        property here: no bubblewrap means no execution, not execution with a
        warning."""
        self.state.yolo_enabled = True
        with patch("nerveforge.workspace_manager.shutil.which", return_value=None):
            result = self.run_job(command="printf hi")
            job = self.service.get_job(result["id"])
        self.assertEqual(job["status"], "error")
        self.assertEqual(job["return_code"], 1)
        self.assertIn("bubblewrap", job["output"])

    def test_an_unsandboxed_platform_refuses_before_running(self):
        """On Windows the refusal comes earlier — there is no sandbox at all —
        but the outcome must be the same: the command never starts."""
        self.state.yolo_enabled = True
        with patch("nerveforge.platform_support.is_windows", return_value=True):
            result = self.run_job(command="printf hi")
            job = self.service.get_job(result["id"])
        self.assertEqual(job["status"], "error")
        self.assertEqual(job["return_code"], 1)
        self.assertIn("Windows", job["output"])

    def test_a_platform_refusal_is_captured_as_a_job_error(self):
        """Whatever the reason — sandbox, platform, missing tool — a refusal
        must land in the job rather than escape."""
        self.state.yolo_enabled = True
        with patch("nerveforge.workspace_manager.run_command",
                   side_effect=RuntimeError("Запуск закрыт")):
            result = self.run_job()
        job = self.service.get_job(result["id"])
        self.assertEqual(job["status"], "error")
        self.assertIn("Запуск закрыт", job["output"])

    def test_with_a_sandbox_the_output_is_captured(self):
        self.state.yolo_enabled = True
        fake = {"status": "ok", "return_code": 0, "output": "hi"}
        with patch("nerveforge.workspace_manager.run_command", return_value=fake) as run:
            result = self.run_job(command="printf hi")
        run.assert_called_once()
        job = self.service.get_job(result["id"])
        self.assertEqual(job["output"], "hi")
        self.assertEqual(job["status"], "ok")

    def test_the_executor_runs_jobs_inline_here(self):
        self.state.yolo_enabled = True
        self.run_job()
        self.assertEqual(len(self.state.workspace_jobs), 1)

    def test_a_job_queued_before_the_switch_went_off_refuses_to_run(self):
        """The switch is checked at execution time, not only at queue time."""
        self.state.yolo_enabled = True
        with patch.object(self.state.executor, "submit"):   # hold the job
            result = self.run_job()
        self.state.yolo_enabled = False
        self.service.execute_job(result["id"], "printf hi", 5)
        job = self.service.get_job(result["id"])
        self.assertEqual(job["status"], "error")
        self.assertEqual(job["return_code"], 403)

    def test_timeout_must_be_an_integer_in_range(self):
        self.state.yolo_enabled = True
        for bad in (0, -1, 3601, "5", 1.5, True):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.run_job(timeout_seconds=bad)

    def test_the_command_is_validated(self):
        self.state.yolo_enabled = True
        limit = self.state.limits.max_command
        for bad in ("", "   ", None, 12, "x" * (limit + 1)):
            with self.subTest(bad=type(bad).__name__):
                with self.assertRaises(ValueError):
                    self.run_job(command=bad)

    def test_missing_fields_are_refused(self):
        self.state.yolo_enabled = True
        with self.assertRaises(ValueError):
            self.service.handle("/api/workspace/run", {"command": "x"})

    def test_an_unknown_job_is_none(self):
        self.assertIsNone(self.service.get_job("nope"))

    def test_a_failing_command_lands_in_the_job(self):
        self.state.yolo_enabled = True
        fake = {"status": "error", "return_code": 7, "output": ""}
        with patch("nerveforge.workspace_manager.run_command", return_value=fake):
            result = self.run_job(command="exit 7")
        job = self.service.get_job(result["id"])
        self.assertEqual(job["return_code"], 7)

    def test_an_exception_from_the_runner_becomes_a_job_error(self):
        self.state.yolo_enabled = True
        with patch("nerveforge.workspace_manager.run_command",
                   side_effect=RuntimeError("bwrap vanished")):
            result = self.run_job()
        job = self.service.get_job(result["id"])
        self.assertEqual(job["return_code"], 1)
        self.assertIn("bwrap vanished", job["output"])

    def test_jobs_are_capped(self):
        self.state.yolo_enabled = True
        for index in range(90):
            with self.state.lock:
                self.state.workspace_jobs[f"j{index}"] = {
                    "id": f"j{index}", "status": "done", "created_at": float(index)}
        self.run_job()
        self.assertLessEqual(len(self.state.workspace_jobs), 81)


class PublicUploadTests(Base):
    def setUp(self):
        super().setUp()
        self.service = WorkspaceService(self.state)
        self.saved_root = None

    def test_the_budget_is_checked_before_the_payload(self):
        with patch.object(self.state, "take_public_slot", return_value=False):
            with self.assertRaises(TooManyRequests):
                self.service.public_upload("/api/public/assets", {})

    def test_both_fields_are_required(self):
        self.state.limiter_public_minute.reset()
        for payload in ({}, {"filename": "a.txt"}, {"content": "x"},
                        {"filename": "a.txt", "content": "x", "exec": True}):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    self.service.public_upload("/api/public/assets", payload)

    def test_a_valid_drop_is_written_and_audited(self):
        with tempfile.TemporaryDirectory() as assets, \
             patch("nerveforge.workspace_manager.ROOT", Path(assets)), \
             patch.object(self.state, "log_workspace") as log:
            result = self.service.public_upload("/api/public/assets",
                                                {"filename": "note.txt", "content": "hi"})
            self.assertEqual((Path(assets) / "note.txt").read_text(encoding="utf-8"), "hi")
        self.assertIn("ok", result)
        log.assert_called_once()


if __name__ == "__main__":
    unittest.main()
