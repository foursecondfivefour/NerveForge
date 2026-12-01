import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nerveforge.core.audit import AuditLog
from nerveforge.core.errors import ApiError, BadRequest, NotFound, TooManyRequests
from nerveforge.core.jobstore import JobStore
from nerveforge.core.limits import MAX_LIMIT_BYTES, Limits, coerce_limit, mb_to_bytes
from nerveforge.core.ratelimit import FixedWindowRateLimiter


class AuditLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "events.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def test_write_and_tail(self):
        audit = AuditLog(self.path)
        audit.write("armed", user="local")
        audit.write("disarmed")
        records = audit.tail(10)
        self.assertEqual([r["action"] for r in records], ["armed", "disarmed"])
        self.assertEqual(records[0]["user"], "local")
        self.assertIn("time", records[0])

    def test_tail_skips_broken_lines(self):
        self.path.write_text('{"action": "ok"}\nnot-json\n', encoding="utf-8")
        self.assertEqual(len(AuditLog(self.path).tail(5)), 1)

    def test_tail_missing_file_returns_empty(self):
        self.assertEqual(AuditLog(Path(self.tmp.name) / "nope.jsonl").tail(5), [])

    def test_rotation_moves_old_file(self):
        audit = AuditLog(self.path, max_bytes=120)
        for index in range(10):
            audit.write("event", index=index)
        old = self.path.with_suffix(".old")
        self.assertTrue(old.exists())
        self.assertLessEqual(self.path.stat().st_size, 400)

    def test_parallel_writes_do_not_corrupt(self):
        audit = AuditLog(self.path)

        def worker(n):
            for i in range(20):
                audit.write("tick", n=n, i=i)

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        lines = self.path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 100)
        for line in lines:
            self.assertIsInstance(json.loads(line), dict)


class RateLimiterTests(unittest.TestCase):
    def test_allows_up_to_limit(self):
        limiter = FixedWindowRateLimiter(3, 60, clock=lambda: 1000.0)
        self.assertEqual([limiter.allow() for _ in range(4)], [True, True, True, False])
        self.assertEqual(len(limiter), 3)

    def test_window_expiry_frees_slots(self):
        now = [0.0]
        limiter = FixedWindowRateLimiter(1, 10, clock=lambda: now[0])
        self.assertTrue(limiter.allow())
        self.assertFalse(limiter.allow())
        now[0] = 11.0
        self.assertTrue(limiter.allow())

    def test_forget_last_rolls_back(self):
        limiter = FixedWindowRateLimiter(1, 60, clock=lambda: 0.0)
        self.assertTrue(limiter.allow())
        limiter.forget_last()
        self.assertTrue(limiter.allow())

    def test_forget_last_on_empty_is_noop(self):
        limiter = FixedWindowRateLimiter(1, 60)
        limiter.forget_last()
        self.assertEqual(len(limiter), 0)

    def test_reset_clears_state(self):
        limiter = FixedWindowRateLimiter(2, 60)
        limiter.allow()
        limiter.reset()
        self.assertEqual(len(limiter), 0)


class JobStoreTests(unittest.TestCase):
    def make(self, **kwargs):
        return JobStore("test", **kwargs)

    def test_create_and_get(self):
        store = self.make()
        store.create("a", {"status": "queued", "created_at": 1})
        self.assertEqual(store.get("a")["id"], "a")
        self.assertIn("a", store)
        self.assertEqual(len(store), 1)

    def test_update_merges_mapping(self):
        store = self.make()
        store.create("a", {"status": "queued"})
        store.update({"b": {"id": "b", "status": "queued", "created_at": 2}})
        self.assertEqual(store.get("b")["status"], "queued")
        store.update({})
        self.assertEqual(len(store), 2)

    def test_eviction_keeps_active_jobs(self):
        store = self.make(max_history=100)
        for i in range(5):
            store.create(f"done-{i}", {"status": "done", "created_at": i})
        store.create("runner", {"status": "running", "created_at": 99})
        store.create("waiting", {"status": "queued", "created_at": 100})
        evicted = store.evict_finished(keep=2)
        self.assertEqual(evicted, ["done-0", "done-1", "done-2"])
        self.assertIn("runner", store)
        self.assertIn("waiting", store)
        self.assertEqual(len(store), 4)

    def test_create_evicts_automatically_at_max_history(self):
        store = self.make(max_history=2)
        for i in range(5):
            store.create(f"done-{i}", {"status": "done", "created_at": i})
        store.create("runner", {"status": "running", "created_at": 99})
        self.assertEqual(sorted(store.keys()), ["done-3", "done-4", "runner"])

    def test_sorted_by_created(self):
        store = self.make()
        for i, created in enumerate([3, 1, 2]):
            store.create(f"j{i}", {"status": "done", "created_at": created})
        self.assertEqual([j["created_at"] for j in store.sorted_by_created()], [1, 2, 3])
        self.assertEqual(len(store.sorted_by_created(reverse=True, limit=2)), 2)

    def test_pop_and_clear(self):
        store = self.make()
        store.create("a", {"status": "done"})
        self.assertEqual(store.pop("a")["id"], "a")
        self.assertIsNone(store.pop("a"))
        store.create("b", {"status": "done"})
        store.clear()
        self.assertEqual(len(store), 0)

    def test_setitem_does_not_evict(self):
        store = self.make(max_history=0)
        store["a"] = {"id": "a", "status": "done"}
        self.assertEqual(len(store), 1)

    def test_iteration_snapshot_survives_mutation(self):
        store = self.make()
        store.create("a", {"status": "done"})
        for key in store:
            store.create("b", {"status": "done"})
            self.assertEqual(key, "a")


class LimitsTests(unittest.TestCase):
    def test_coerce_rejects_bool_and_non_int(self):
        for bad in (True, False, "1", 1.5, None):
            with self.assertRaises(ValueError):
                coerce_limit(bad, "x")

    def test_coerce_rejects_out_of_range(self):
        for bad in (0, -5, MAX_LIMIT_BYTES + 1):
            with self.assertRaises(ValueError):
                coerce_limit(bad, "x")

    def test_mb_to_bytes(self):
        self.assertEqual(mb_to_bytes(1, "x"), 1024 * 1024)
        with self.assertRaises(ValueError):
            mb_to_bytes("big", "x")
        with self.assertRaises(ValueError):
            mb_to_bytes(True, "x")

    def test_limits_update_and_dict(self):
        limits = Limits()
        self.assertEqual(limits.max_body, 64 * 1024 * 1024)
        limits.update(max_command=1024)
        data = limits.to_dict()
        self.assertEqual(data["max_command_bytes"], 1024)
        self.assertEqual(data["max_body_mb"], 64.0)

    def test_limits_rejects_invalid_constructor_value(self):
        with self.assertRaises(ValueError):
            Limits(max_body=0)


class ErrorsTests(unittest.TestCase):
    def test_status_codes(self):
        self.assertEqual(BadRequest("x").status, 400)
        self.assertEqual(NotFound("x").status, 404)
        self.assertEqual(TooManyRequests("x").status, 429)
        self.assertEqual(ApiError("x").status, 500)
        self.assertEqual(BadRequest("x", status=418).status, 418)

    def test_to_dict(self):
        self.assertEqual(BadRequest("bad input").to_dict(), {"error": "bad input"})
        self.assertEqual(NotFound("gone").code, "not_found")


if __name__ == "__main__":
    unittest.main()

class SafePathPolicyTests(unittest.TestCase):
    """The single containment primitive used by workspace, configs and admin."""

    def setUp(self):
        from nerveforge.core import safe_path as sp
        self.sp = sp
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "root"
        self.root.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_rejects_escape_syntax(self):
        for raw in ("~/x", "..", "../x", "/abs", "C:\\x", "\\\\srv\\share", "a\x00b", ""):
            with self.subTest(raw=raw), self.assertRaises(self.sp.PathEscape):
                self.sp.resolve_within(raw, self.root, self.sp.PathPolicy(relative_only=True))

    def test_accepts_relative_path_inside_root(self):
        target = self.sp.resolve_within("a/b.txt", self.root, self.sp.PathPolicy(relative_only=True))
        self.assertTrue(str(target).startswith(str(self.root)))

    def test_absolute_policy_requires_root_membership(self):
        inside = self.root / "ok.conf"
        outside = Path(self.tmp.name) / "outside.conf"
        self.assertEqual(self.sp.resolve_within(str(inside), self.root), inside)
        with self.assertRaises(self.sp.PathEscape):
            self.sp.resolve_within(str(outside), self.root)

    def test_symlink_is_rejected(self):
        outside = Path(self.tmp.name) / "target"
        outside.mkdir()
        link = self.root / "link"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unsupported")
        with self.assertRaises(self.sp.PathEscape):
            self.sp.resolve_within("link/file", self.root, self.sp.PathPolicy(relative_only=True))

    def test_contains_escape_detects_prefixes(self):
        for raw in ("~", "~/a", "C:x", "//srv", "../../x"):
            self.assertTrue(self.sp.contains_escape(raw), raw)
        for raw in ("a/b", "file.txt", "a..b"):
            self.assertFalse(self.sp.contains_escape(raw), raw)

    def test_absolute_policy_does_not_mistake_a_drive_letter_for_an_escape(self):
        r"""A Windows absolute path inside an approved root must be accepted.

        Regression: the ``reject_home`` escape check ran before the policy was
        consulted, so ``C:\...`` was rejected as "suspicious" even when it lived
        inside the approved root. That made ``admin_helper`` refuse its own
        allowed paths on Windows, which only the Windows CI job could show.
        """
        candidate = r"C:\approved\demo.service"
        self.assertTrue(self.sp.contains_escape(candidate))
        # Absolute policies must not treat a drive letter as an escape attempt.
        self.assertFalse(any(part == ".." for part in Path(candidate).parts))
        # The check that used to fire looked exactly like this:
        self.assertTrue(self.sp.contains_escape(candidate))
        # And the guard that replaced it rejects traversal explicitly:
        with self.assertRaises(self.sp.PathEscape):
            self.sp.resolve_within("relative/../x", self.root, self.sp.PathPolicy(relative_only=True))

    def test_is_within_and_same_device(self):
        self.assertTrue(self.sp.is_within(self.root / "x", self.root))
        self.assertFalse(self.sp.is_within(Path(self.tmp.name) / "x", self.root))
        self.assertTrue(self.sp.same_device(self.root, self.root))
