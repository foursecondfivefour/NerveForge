"""The audit trail's failure modes, the path gate's last checks, and the
full-access routes.

The audit log is the record of what the panel did, so its two jobs — never
lose a line, never grow without bound — both matter when the filesystem is
unhappy. The path guard's remaining branches are the ones that only fire on an
unusual target (a directory where a file was expected).
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge.core import console as console_mod  # noqa: E402
from nerveforge.core import safe_path as sp  # noqa: E402
from nerveforge.core.audit import AuditLog  # noqa: E402
from nerveforge.http.routes import full_access as fa  # noqa: E402


class AuditCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "audit.log"


class AppendTests(AuditCase):
    def test_a_record_is_one_line(self):
        log = AuditLog(self.path)
        log.write("first", detail="a\nb")
        lines = self.path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)  # the newline inside the value is escaped
        self.assertEqual(json.loads(lines[0])["action"], "first")

    def test_the_file_is_owner_only_on_posix(self):
        import stat
        log = AuditLog(self.path)
        log.write("first")
        if os.name == "nt":
            self.skipTest("POSIX permission bits")
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_a_chmod_failure_does_not_lose_the_record(self):
        """The line is already written; a permission bit that could not be set
        is a warning, not a reason to raise at the caller."""
        log = AuditLog(self.path)
        with patch("nerveforge.core.audit.secure_chmod", side_effect=OSError("no")):
            log.write("still recorded")
        self.assertEqual(log.tail(1)[0]["action"], "still recorded")

    def test_the_parent_directory_is_created(self):
        log = AuditLog(Path(self.tmp.name) / "deep" / "deeper" / "audit.log")
        log.write("nested")
        self.assertTrue(log.path.exists())

    def test_the_timestamp_is_a_float_seconds_value(self):
        log = AuditLog(self.path)
        log.write("timed")
        record = log.tail(1)[0]
        self.assertIsInstance(record["time"], float)
        self.assertGreater(record["time"], 1_500_000_000)


class TailTests(AuditCase):
    def test_a_missing_file_reads_as_empty(self):
        self.assertEqual(AuditLog(self.path).tail(), [])

    def test_the_limit_takes_the_newest_lines(self):
        log = AuditLog(self.path)
        for index in range(5):
            log.write(f"a{index}")
        self.assertEqual([r["action"] for r in log.tail(2)], ["a3", "a4"])

    def test_a_corrupt_line_is_skipped_not_fatal(self):
        """A half-written line from a process that was killed must not take the
        whole view down with it."""
        log = AuditLog(self.path)
        log.write("good")
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write('{"time": 1, "action": \n')
        log.write("also good")
        actions = [r["action"] for r in log.tail()]
        self.assertEqual(actions, ["good", "also good"])

    def test_invalid_utf8_is_replaced_not_raised(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_bytes(b'{"time": 1, "action": "\xff\xfe"}\n')
        self.assertEqual(len(AuditLog(self.path).tail()), 1)


class RotationTests(AuditCase):
    def test_an_oversized_log_is_moved_aside(self):
        log = AuditLog(self.path, max_bytes=50)
        log.write("x" * 80)
        log.write("after rotation")
        self.assertTrue(log.path.with_suffix(".old").exists())
        self.assertEqual(log.tail(1)[0]["action"], "after rotation")

    def test_a_missing_file_is_not_rotated(self):
        log = AuditLog(self.path, max_bytes=1)
        log._rotate_if_needed()  # must not raise or create anything
        self.assertFalse(self.path.exists())

    def test_a_stat_failure_is_swallowed(self):
        """Rotation is housekeeping: it must never stop a record being written."""
        log = AuditLog(self.path, max_bytes=1)
        log.write("before")
        real_stat = Path.stat

        def stat(self, *args, **kwargs):
            if self.name == "audit.log":
                raise OSError("stale handle")
            return real_stat(self, *args, **kwargs)

        with patch.object(Path, "stat", stat):
            log.write("after")
        self.assertEqual(log.tail(1)[0]["action"], "after")


class ConsoleTests(unittest.TestCase):
    def test_a_stream_without_reconfigure_is_left_alone(self):
        class Plain:
            pass
        self.assertFalse(console_mod._reconfigure(Plain()))

    def test_a_stream_that_refuses_the_encoding_is_left_alone(self):
        class Refusing:
            def reconfigure(self, **kwargs):
                raise ValueError("not a text stream")
        self.assertFalse(console_mod._reconfigure(Refusing()))

    def test_a_cooperative_stream_is_reconfigured(self):
        seen = {}

        class Cooperative:
            def reconfigure(self, **kwargs):
                seen.update(kwargs)
        self.assertTrue(console_mod._reconfigure(Cooperative()))
        self.assertEqual(seen["encoding"], "utf-8")


class SafePathPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_an_existing_path_is_required_when_asked(self):
        policy = sp.PathPolicy(relative_only=True, require_exists=True)
        with self.assertRaises(sp.PathEscape) as caught:
            sp.resolve_within("missing.txt", self.root, policy)
        self.assertIn("does not exist", str(caught.exception))

    def test_a_directory_where_a_file_is_required_is_refused(self):
        (self.root / "dir").mkdir()
        policy = sp.PathPolicy(relative_only=True, must_be_file=True)
        with self.assertRaises(sp.PathEscape) as caught:
            sp.resolve_within("dir", self.root, policy)
        self.assertIn("regular file", str(caught.exception))

    def test_an_absolute_path_with_a_parent_segment_is_refused(self):
        """Containment is checked after resolution, but rejecting ``..`` early
        keeps the intent explicit and the message useful."""
        with self.assertRaises(sp.PathEscape) as caught:
            sp.resolve_within(str(self.root / ".." / "etc"), self.root, sp.PathPolicy())
        self.assertIn("..", str(caught.exception))

    def test_a_symlink_is_refused_even_when_it_points_inside(self):
        real = self.root / "real.txt"
        real.write_text("x", encoding="utf-8")
        link = self.root / "link.txt"
        try:
            link.symlink_to(real)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with self.assertRaises(sp.PathEscape):
            sp.resolve_within("link.txt", self.root, sp.PathPolicy(relative_only=True))

    def test_a_path_with_nul_is_refused(self):
        with self.assertRaises(sp.PathEscape):
            sp.resolve_within("a\x00b", self.root, sp.PathPolicy())

    def test_an_overlong_path_is_refused(self):
        with self.assertRaises(sp.PathEscape) as caught:
            sp.resolve_within("a" * 5000, self.root, sp.PathPolicy())
        self.assertIn("too long", str(caught.exception))

    def test_a_missing_target_and_root_report_the_same_device(self):
        """An edit of a file that does not exist yet must not be refused for a
        device mismatch it cannot show."""
        self.assertTrue(sp.same_device(self.root / "nope", self.root))


class SafePathHelperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_a_symlinked_parent_directory_is_refused(self):
        real = self.root / "real"
        real.mkdir()
        link = self.root / "via-link"
        try:
            link.symlink_to(real, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with self.assertRaises(sp.PathEscape) as caught:
            sp.resolve_within("via-link/file.txt", self.root, sp.PathPolicy(relative_only=True))
        self.assertIn("symlink", str(caught.exception))

    def test_a_path_inside_the_root_is_within(self):
        self.assertTrue(sp.is_within(self.root / "a" / "b", self.root))

    def test_a_sibling_with_the_same_prefix_is_not_within(self):
        """`/data-evil` shares a string prefix with `/data` and must not pass."""
        with tempfile.TemporaryDirectory() as other:
            sibling = Path(other) / "lookalike"
            sibling.mkdir()
            self.assertFalse(sp.is_within(sibling, self.root))

    def test_an_unresolvable_path_is_not_within(self):
        with patch.object(Path, "resolve", side_effect=OSError("gone")):
            self.assertFalse(sp.is_within(Path("/x/y"), Path("/x")))

    def test_a_containment_escape_is_refused(self):
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(outside, ignore_errors=True))
        with self.assertRaises(sp.PathEscape) as caught:
            sp.resolve_within(str(outside / "f.txt"), self.root, sp.PathPolicy())
        self.assertIn("escapes", str(caught.exception))


class RouterDispatchTests(unittest.TestCase):
    """One route that raises must not take the handler down: the client gets a
    named 500 and the traceback stays in the log."""

    class Handler:
        def __init__(self):
            self.sent = []
            self.allowed = True

        def authorized(self):
            return self.allowed

        def send_json(self, obj, status=200):
            self.sent.append((obj, status))
            return status

    def table(self, behaviour):
        from nerveforge.http.router import RouteTable

        table = RouteTable()
        table.add("boom", behaviour, methods=("GET",), exact=("/api/boom",))
        return table

    def test_an_unexpected_error_becomes_an_internal_error(self):
        from nerveforge.core.errors import InternalError
        from nerveforge.http.router import dispatch

        def boom(handler, path):
            raise RuntimeError("/home/user/secret")

        with self.assertRaises(InternalError) as caught:
            dispatch(self.Handler(), self.table(boom), "GET", "/api/boom")
        self.assertIn("boom", str(caught.exception))
        self.assertNotIn("secret", str(caught.exception))

    def test_an_api_error_is_kept_as_it_is(self):
        from nerveforge.core.errors import BadRequest
        from nerveforge.http.router import dispatch

        def bad(handler, path):
            raise BadRequest("the reason")

        with self.assertRaises(BadRequest) as caught:
            dispatch(self.Handler(), self.table(bad), "GET", "/api/boom")
        self.assertEqual(str(caught.exception), "the reason")

    def test_a_missing_route_is_a_404_body(self):
        from nerveforge.http.router import RouteTable, dispatch
        handler = self.Handler()
        dispatch(handler, RouteTable(), "GET", "/api/nope")
        self.assertEqual(handler.sent[0][1], 404)

    def test_a_wrong_method_is_a_405_body(self):
        from nerveforge.http.router import dispatch
        handler = self.Handler()
        dispatch(handler, self.table(lambda h, p: None), "POST", "/api/boom")
        self.assertEqual(handler.sent[0][1], 405)

    def test_an_unauthorized_call_is_left_to_the_handler(self):
        from nerveforge.http.router import dispatch
        handler = self.Handler()
        handler.allowed = False
        self.assertIsNone(dispatch(handler, self.table(lambda h, p: None), "GET", "/api/boom"))


class FullAccessRouteTests(unittest.TestCase):
    def test_every_route_is_registered_under_both_names(self):
        table = MagicMock()
        fa.register(table, MagicMock())
        names = [call.args[0] for call in table.add.call_args_list]
        self.assertEqual(sorted(names), sorted([
            "full_access_state", "full_access_config", "full_access_stop",
            "full_access_run", "full_access_job", "full_access_passphrase",
        ]))


    class Handler:
        def __init__(self, payload=None):
            self.app = MagicMock()
            self.payload = payload if payload is not None else {}
            self.sent = []

        def read_json(self):
            return self.payload

        def send_json(self, obj, status=200):
            self.sent.append((obj, status))
            return status

    def test_state_is_returned(self):
        handler = self.Handler()
        handler.app.full_access.state_state.return_value = {"armed": False}
        fa.get_state(handler, "/api/full-access/state")
        self.assertEqual(handler.sent[0][0], {"armed": False})

    def test_stop_all_is_returned(self):
        handler = self.Handler()
        handler.app.full_access.stop_all.return_value = {"stopped": 2}
        fa.post_stop(handler, "/api/full-access/stop")
        self.assertEqual(handler.sent[0][0], {"stopped": 2})

    def test_an_extra_field_is_refused(self):
        from nerveforge.core.errors import BadRequest
        handler = self.Handler({"armed": True, "sneaky": 1})
        with self.assertRaises(BadRequest) as caught:
            fa.post_config(handler, "/api/full-access/config")
        self.assertIn("armed", str(caught.exception))

    def test_a_non_boolean_armed_is_refused(self):
        from nerveforge.core.errors import BadRequest
        for value in (1, "true", None):
            with self.subTest(value=value):
                handler = self.Handler({"armed": value})
                with self.assertRaises(BadRequest) as caught:
                    fa.post_config(handler, "/api/full-access/config")
                self.assertIn("boolean", str(caught.exception))

    def test_a_service_value_error_is_a_bad_request(self):
        from nerveforge.core.errors import BadRequest
        handler = self.Handler({"armed": True, "confirmation": "no"})
        handler.app.full_access.set_armed.side_effect = ValueError("phrase mismatch")
        with self.assertRaises(BadRequest) as caught:
            fa.post_config(handler, "/api/full-access/config")
        self.assertIn("phrase mismatch", str(caught.exception))

    def test_a_valid_config_is_applied(self):
        handler = self.Handler({"armed": True, "duration_seconds": 60, "confirmation": "ok"})
        handler.app.full_access.set_armed.return_value = {"armed": True}
        fa.post_config(handler, "/api/full-access/config")
        handler.app.full_access.set_armed.assert_called_once_with(True, 60, "ok")

    def test_a_queued_command_is_202(self):
        handler = self.Handler({"argv": ["id"]})
        handler.app.full_access.queue.return_value = {"id": "1"}
        fa.post_run(handler, "/api/full-access/run")
        self.assertEqual(handler.sent[0][1], 202)

    def test_a_rejected_command_is_a_bad_request(self):
        from nerveforge.core.errors import BadRequest
        handler = self.Handler({"argv": []})
        handler.app.full_access.queue.side_effect = ValueError("argv is required")
        with self.assertRaises(BadRequest):
            fa.post_run(handler, "/api/full-access/run")

    def test_a_job_is_addressed_by_its_prefix(self):
        handler = self.Handler()
        handler.app.full_access.get_job.return_value = {"id": "abc"}
        prefix = fa.JOB_PREFIXES[0]
        fa.get_job(handler, f"{prefix}abc/")
        handler.app.full_access.get_job.assert_called_once_with("abc")

    def test_an_unmatched_job_path_is_not_found(self):
        from nerveforge.core.errors import NotFound
        handler = self.Handler()
        with self.assertRaises(NotFound):
            fa.get_job(handler, "/api/other/abc")


if __name__ == "__main__":
    unittest.main()
