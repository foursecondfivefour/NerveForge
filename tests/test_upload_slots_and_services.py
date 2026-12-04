"""Upload budgets, the audit hooks that must never fail a request, and the
last workspace and system-report branches.

The theme is failure containment: a rate limiter that refuses, an audit file
that cannot be written, a YOLO switch flipped after a job was queued. In each
case the request still has to end with a clear answer rather than a traceback.
"""
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge.http.routes import public_upload as pu  # noqa: E402
from nerveforge.services import system as system_service  # noqa: E402
from nerveforge.services import workspace as workspace_service  # noqa: E402


class FakeLimiter:
    """A limiter that answers from a script instead of from the clock."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = 0
        self.forgotten = 0
        self.limit = None

    def allow(self):
        self.calls += 1
        return self.answers.pop(0)

    def forget_last(self):
        self.forgotten += 1


class UploadSlotTests(unittest.TestCase):
    def state(self, minute, hour):
        """The real state object, with only the two limiters replaced."""
        from nerveforge.service.state import ReceiverState
        state = ReceiverState.__new__(ReceiverState)
        state.limiter_upload_minute = FakeLimiter(minute)
        state.limiter_upload_hour = FakeLimiter(hour)
        return state

    def test_a_slot_inside_both_windows_is_granted(self):
        self.assertTrue(self.state([True], [True]).take_upload_slot())

    def test_a_full_minute_window_refuses(self):
        state = self.state([False], [True])
        self.assertFalse(state.take_upload_slot())
        self.assertEqual(state.limiter_upload_hour.calls, 0)

    def test_a_full_hour_window_refuses_and_returns_the_minute_slot(self):
        """Otherwise one rejected upload would also spend the short window and
        a user who retries a minute later would still be blocked."""
        state = self.state([True], [False])
        self.assertFalse(state.take_upload_slot())
        self.assertEqual(state.limiter_upload_minute.forgotten, 1)

    def test_the_script_budget_returns_the_minute_slot_too(self):
        from nerveforge.service.state import ReceiverState
        state = ReceiverState.__new__(ReceiverState)
        state.limiter_public_minute = FakeLimiter([True])
        state.limiter_public_hour = FakeLimiter([False])
        self.assertFalse(state.take_public_slot())
        self.assertEqual(state.limiter_public_minute.forgotten, 1)

    def test_the_script_budget_refuses_on_the_minute_window(self):
        from nerveforge.service.state import ReceiverState
        state = ReceiverState.__new__(ReceiverState)
        state.limiter_public_minute = FakeLimiter([False])
        state.limiter_public_hour = FakeLimiter([True])
        self.assertFalse(state.take_public_slot())


class AuditHookTests(unittest.TestCase):
    def state(self, **loggers):
        from nerveforge.service.state import ReceiverState
        state = ReceiverState.__new__(ReceiverState)
        for name, value in loggers.items():
            setattr(state, name, value)
        return state

    def test_workspace_events_are_trimmed_to_a_thousand_characters(self):
        log = MagicMock()
        self.state(workspace_audit_log=log).log_workspace("write", "a" * 5000)
        self.assertEqual(len(log.write.call_args.kwargs["path"]), 1000)

    def test_a_workspace_audit_failure_is_swallowed(self):
        log = MagicMock()
        log.write.side_effect = OSError("disk full")
        self.state(workspace_audit_log=log).log_workspace("write", "a.txt")  # no raise

    def test_a_yolo_audit_failure_is_swallowed(self):
        log = MagicMock()
        log.write.side_effect = OSError("read-only")
        self.state(yolo_audit=log).log_yolo("armed")  # no raise

    def test_a_uzhas_audit_failure_is_swallowed(self):
        log = MagicMock()
        log.write.side_effect = OSError("read-only")
        self.state(uzhas_audit_log=log).log_uzhas("run", argv=["id"])  # no raise

    def test_the_uzhas_fields_are_forwarded(self):
        log = MagicMock()
        self.state(uzhas_audit_log=log).log_uzhas("run", argv=["id"], code=0)
        log.write.assert_called_once_with("run", argv=["id"], code=0)


class WorkspaceServiceTests(unittest.TestCase):
    class Service:
        """A stand-in with the service's own gate methods stubbed open."""

        def __init__(self):
            self.state = MagicMock()

        _require_unlock = workspace_service.WorkspaceService._require_unlock
        _require_slot = workspace_service.WorkspaceService._require_slot
        handle = workspace_service.WorkspaceService.handle
        execute_job = workspace_service.WorkspaceService.execute_job

        def unlocked(self, allowed=True, armed=False):
            self.state.workspace_allowed.return_value = allowed
            self.state.uzhas_state.return_value = {"armed": armed}
            self.state.take_workspace_slot.return_value = True
            return self

    def test_read_requires_exactly_the_path(self):
        service = self.Service().unlocked()
        with patch.object(workspace_service.ws, "read_file", return_value={"content": "x"}):
            body = service.handle("/api/workspace/read", {"path": "a.txt"})
        self.assertTrue(body["ok"])
        service.state.log_workspace.assert_called_with("read", "a.txt")

    def test_read_with_an_extra_field_is_refused(self):
        service = self.Service().unlocked()
        with self.assertRaises(ValueError) as caught:
            service.handle("/api/workspace/read", {"path": "a.txt", "extra": 1})
        self.assertIn("no other fields", str(caught.exception))

    def test_write_requires_path_and_content(self):
        service = self.Service().unlocked()
        with self.assertRaises(ValueError) as caught:
            service.handle("/api/workspace/write", {"path": "a.txt"})
        self.assertIn("content", str(caught.exception))

    def test_write_is_logged_and_returned(self):
        service = self.Service().unlocked()
        with patch.object(workspace_service.ws, "write_file", return_value={"bytes": 3}):
            body = service.handle("/api/workspace/write", {"path": "a.txt", "content": "abc"})
        self.assertEqual(body["result"], {"bytes": 3})
        service.state.log_workspace.assert_called_with("write", "a.txt")

    def test_an_unknown_endpoint_is_a_404_body(self):
        service = self.Service().unlocked()
        body = service.handle("/api/workspace/nope", {})
        self.assertEqual(body["_status"], 404)

    def test_a_workspace_error_is_logged_and_reported_as_a_value_error(self):
        """WorkspaceError subclasses ValueError, so the route layer turns it into
        a 400; the audit entry still records which endpoint failed."""
        service = self.Service().unlocked()
        with patch.object(workspace_service.ws, "read_file",
                          side_effect=workspace_service.ws.WorkspaceError("no such file")):
            with self.assertRaises(ValueError):
                service.handle("/api/workspace/read", {"path": "missing.txt"})
        service.state.log_workspace.assert_called_with("request-error", "read")

    def job_service(self, jobs, enabled):
        service = self.Service()
        service.state.lock = threading.RLock()
        service.state.workspace_jobs = jobs
        service.state.yolo_enabled = enabled
        service.state.uzhas_state.return_value = {"armed": False}
        return service

    def test_a_job_whose_yolo_was_turned_off_is_closed_with_403(self):
        """The queue outlives the switch: a job accepted while YOLO was on must
        not run after it was turned off."""
        job = {"id": "job-1"}
        service = self.job_service({"job-1": job}, enabled=False)
        service.execute_job("job-1", "id", 5)
        self.assertEqual(job["status"], "error")
        self.assertEqual(job["return_code"], 403)
        self.assertIn("выключен", job["output"])

    def test_a_job_that_vanished_is_ignored(self):
        service = self.job_service({}, enabled=True)
        service.execute_job("gone", "id", 5)  # no raise

    def test_a_running_job_receives_the_result(self):
        job = {"id": "job-2"}
        service = self.job_service({"job-2": job}, enabled=True)
        with patch.object(workspace_service.ws, "run_command",
                          return_value={"return_code": 0, "output": "hi"}):
            service.execute_job("job-2", "echo hi", 5)
        self.assertEqual(job["output"], "hi")
        self.assertIn("finished_at", job)

    def test_a_crashing_run_is_recorded_not_raised(self):
        job = {"id": "job-3"}
        service = self.job_service({"job-3": job}, enabled=True)
        with patch.object(workspace_service.ws, "run_command", side_effect=OSError("sandbox gone")):
            service.execute_job("job-3", "id", 5)
        self.assertEqual(job["return_code"], 1)
        self.assertIn("sandbox gone", job["output"])

    def test_a_locked_workspace_is_forbidden(self):
        from nerveforge.core.errors import Forbidden
        service = self.Service().unlocked(allowed=False, armed=False)
        with self.assertRaises(Forbidden):
            service.handle("/api/workspace/list", {})

    def test_armed_full_access_opens_the_workspace(self):
        service = self.Service().unlocked(allowed=False, armed=True)
        with patch.object(workspace_service.ws, "list_files", return_value=[]):
            body = service.handle("/api/workspace/list", {})
        self.assertTrue(body["ok"])

    def test_the_rate_limit_is_refused_with_429(self):
        from nerveforge.core.errors import TooManyRequests
        service = self.Service().unlocked()
        service.state.take_workspace_slot.return_value = False
        with self.assertRaises(TooManyRequests):
            service.handle("/api/workspace/list", {})


class SystemServiceTests(unittest.TestCase):
    def test_the_events_view_reads_recent_events(self):
        service = MagicMock(spec=system_service.SystemService)
        service.state = MagicMock()
        service.state.recent_events.return_value = [{"a": 1}]
        from nerveforge.services.system import SystemService
        self.assertEqual(SystemService.events(service), [{"a": 1}])

    def test_the_requests_view_forwards_the_limit(self):
        service = MagicMock(spec=system_service.SystemService)
        service.state = MagicMock()
        from nerveforge.services.system import SystemService
        SystemService.requests_view(service, 7)
        service.state.requests.assert_called_once_with(7)

    def test_the_system_report_comes_from_the_config_manager(self):
        service = MagicMock(spec=system_service.SystemService)
        from nerveforge.services.system import SystemService
        with patch("nerveforge.config_manager.system_report", return_value={"ok": True}):
            self.assertEqual(SystemService.system_report(service), {"ok": True})

    def test_the_configs_view_comes_from_the_monitor(self):
        service = MagicMock(spec=system_service.SystemService)
        service.monitor = MagicMock()
        service.monitor.state.return_value = {"drift": []}
        from nerveforge.services.system import SystemService
        self.assertEqual(SystemService.configs(service), {"drift": []})

    def test_tailscale_missing_is_reported(self):
        service = MagicMock(spec=system_service.SystemService)
        from nerveforge.services.system import SystemService
        with patch("shutil.which", return_value=None):
            problem = SystemService.provider_problem(service, "tailscale")
        self.assertIn("tailscale", problem)

    def test_a_known_provider_reports_no_problem(self):
        service = MagicMock(spec=system_service.SystemService)
        from nerveforge.services.system import SystemService
        with patch("shutil.which", return_value="/usr/bin/cloudflared"):
            self.assertIsNone(SystemService.provider_problem(service, "cloudflared"))


class PublicUploadJsonTests(unittest.TestCase):
    """The legacy JSON drop box keeps its own error mapping."""

    class Handler:
        def __init__(self, payload=None):
            self.app = MagicMock()
            self.payload = payload or {}
            self.sent = []

        def read_json(self):
            return self.payload

        def send_public_json(self, obj, status=200):
            self.sent.append((obj, status))
            return status

    def test_a_conflict_is_a_409(self):
        handler = self.Handler({"name": "a", "content": "x"})
        handler.app.workspace.public_upload.side_effect = (
            workspace_service.ws.WorkspaceError("file already exists"))
        pu.post_public_json(handler, "/api/public/scripts")
        self.assertEqual(handler.sent[0][1], 409)

    def test_another_workspace_error_is_a_400(self):
        handler = self.Handler()
        handler.app.workspace.public_upload.side_effect = (
            workspace_service.ws.WorkspaceError("bad name"))
        pu.post_public_json(handler, "/api/public/scripts")
        self.assertEqual(handler.sent[0][1], 400)

    def test_a_value_error_is_a_400(self):
        handler = self.Handler()
        handler.app.workspace.public_upload.side_effect = ValueError("payload too large")
        pu.post_public_json(handler, "/api/public/scripts")
        self.assertEqual(handler.sent[0][1], 400)

    def test_an_unexpected_error_is_a_generic_500(self):
        """The reason must not leak: it could be a path or a host name."""
        handler = self.Handler()
        handler.app.workspace.public_upload.side_effect = RuntimeError("/secret/path")
        pu.post_public_json(handler, "/api/public/scripts")
        self.assertEqual(handler.sent[0][1], 500)
        self.assertEqual(handler.sent[0][0], {"error": "upload failed"})

    def test_success_is_a_201(self):
        handler = self.Handler()
        handler.app.workspace.public_upload.return_value = {"ok": True}
        pu.post_public_json(handler, "/api/public/scripts")
        self.assertEqual(handler.sent[0][1], 201)


if __name__ == "__main__":
    unittest.main()
