"""Review stage 3 (services): approval queue, full access, passphrase, workspace."""
import os
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.core.errors import Conflict  # noqa: E402
from nerveforge.service.state import ReceiverState  # noqa: E402
from nerveforge.services import workspace as workspace_service  # noqa: E402
from nerveforge.services.approval import ApprovalService  # noqa: E402
from nerveforge.services.full_access import FullAccessService  # noqa: E402
from nerveforge.services.phrase import PhraseStore  # noqa: E402

PHRASE = "kernel-walnut-harbor99"


class FullAccessCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = ReceiverState()
        self.state.executor = MagicMock()
        self.service = FullAccessService(self.state, PhraseStore(Path(self.tmp.name)))
        self.service.phrase = PHRASE
        self.addCleanup(self.state.disarm_uzhas_locked)


class DisarmIsUnconditionalTests(FullAccessCase):
    """The stop switch must work whatever else the request carries."""

    def test_a_bad_duration_does_not_block_disarming(self):
        self.service.set_armed(True, 600, PHRASE)
        for bad in ("soon", -5, 10**9, True, 3.5):
            with self.subTest(duration=bad):
                self.state.arm_uzhas(True, 600)
                result = self.service.set_armed(False, bad, None)
                self.assertFalse(result["armed"])

    def test_arming_still_validates_the_duration(self):
        for bad in ("soon", 59, 10**9, True):
            with self.subTest(duration=bad), self.assertRaises(ValueError):
                self.service.set_armed(True, bad, PHRASE)
        self.assertFalse(self.service.state_state()["armed"])


class ConfirmationTypeTests(FullAccessCase):
    def test_a_non_string_confirmation_is_a_value_error(self):
        for bad in (5, ["x"], {"a": 1}, 1.5):
            with self.subTest(confirmation=bad), self.assertRaises(ValueError) as caught:
                self.service.set_armed(True, 600, bad)
            self.assertIn("string", str(caught.exception))

    def test_the_phrase_still_matches_trimmed_and_case_insensitively(self):
        self.assertTrue(self.service.set_armed(True, 600, "  KERNEL-walnut-HARBOR99 ")["armed"])

    def test_a_wrong_phrase_is_refused(self):
        with self.assertRaises(ValueError):
            self.service.set_armed(True, 600, "kernel-walnut-harbor98")
        with self.assertRaises(ValueError):
            self.service.set_armed(True, 600, None)


class ApproveWithDeadExecutorTests(unittest.TestCase):
    def test_a_refused_submit_does_not_wedge_the_queue(self):
        state = ReceiverState()
        state.executor = MagicMock()
        state.executor.submit.side_effect = RuntimeError("cannot schedule new futures after shutdown")
        service = ApprovalService(state, Path(tempfile.gettempdir()), Path(tempfile.gettempdir()))
        item = service.register({"kind": "command", "command": "true", "cwd": "/"})
        with self.assertRaises(Conflict):
            service.approve(item["id"])
        self.assertIsNone(state.active_id)
        self.assertEqual(state.commands.get(item["id"])["status"], "pending")
        # The queue is still usable: rejecting it frees the slot for the next one.
        service.reject(item["id"])
        service.register({"kind": "command", "command": "true", "cwd": "/"})


@unittest.skipIf(os.name == "nt", "POSIX permission bits")
class PhraseFileModeTests(unittest.TestCase):
    def test_the_file_is_never_wider_than_0600(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = PhraseStore(Path(tmp))
            seen = []
            real_replace = os.replace

            def spy(src, dst):
                seen.append(stat.S_IMODE(os.stat(src).st_mode))
                return real_replace(src, dst)

            old = os.umask(0o022)
            try:
                with patch("nerveforge.services.phrase.os.replace", side_effect=spy):
                    value = store.get()
            finally:
                os.umask(old)
            self.assertEqual(seen, [0o600])
            path = Path(tmp) / "phrase"
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(path.read_text(encoding="utf-8").strip(), value)

    def test_a_stale_temporary_file_does_not_block_a_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "phrase.tmp").write_text("junk", encoding="utf-8")
            store = PhraseStore(Path(tmp))
            value = store.get()
            self.assertEqual((Path(tmp) / "phrase").read_text(encoding="utf-8").strip(), value)
            self.assertFalse((Path(tmp) / "phrase.tmp").exists())


class WorkspaceJobUnderFullAccessTests(unittest.TestCase):
    """Full access unlocks the workspace at the door; the job must agree."""

    def service(self, yolo: bool, armed: bool):
        state = MagicMock()
        state.lock = threading.RLock()
        state.yolo_enabled = yolo
        state.uzhas_state.return_value = {"armed": armed}
        state.workspace_jobs = {"j": {"id": "j"}}
        return workspace_service.WorkspaceService(state)

    def test_a_job_runs_when_only_full_access_is_armed(self):
        service = self.service(yolo=False, armed=True)
        with patch.object(workspace_service.ws, "run_command",
                          return_value={"status": "done", "return_code": 0, "output": "ok"}) as run:
            service.execute_job("j", "true", 5)
        run.assert_called_once()
        self.assertEqual(service.state.workspace_jobs["j"]["status"], "done")

    def test_a_job_is_refused_when_both_are_off(self):
        service = self.service(yolo=False, armed=False)
        with patch.object(workspace_service.ws, "run_command") as run:
            service.execute_job("j", "true", 5)
        run.assert_not_called()
        self.assertEqual(service.state.workspace_jobs["j"]["return_code"], 403)


if __name__ == "__main__":
    unittest.main()
