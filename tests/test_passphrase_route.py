"""POST /api/full-access/passphrase: the guard rails around rotating a credential.

The route needs the bearer token *and* the current value. The token alone is not
enough because it is the credential a plugin, a log line or a screenshot can
leak; rotating the second value is precisely the action a compromised token
should not be able to perform by itself.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge.core.errors import BadRequest  # noqa: E402
from nerveforge.http.routes import full_access as routes  # noqa: E402
from nerveforge.services.full_access import FullAccessService  # noqa: E402
from nerveforge.services.phrase import PhraseError, PhraseStore  # noqa: E402


class _Handler:
    def __init__(self, payload):
        self.payload = payload
        self.sent = []
        self.app = MagicMock()

    def read_json(self):
        return self.payload

    def send_json(self, obj, status=200):
        self.sent.append((obj, status))
        return status


class _State:
    uzhas_duration_seconds = 3600
    uzhas_max_arm_seconds = 86400

    def __init__(self):
        # disarm() takes the state lock before touching the armed flag; a fake
        # without it fails for a reason that has nothing to do with the phrase.
        import threading
        self.lock = threading.RLock()

    def log_uzhas(self, *a, **k):
        pass

    def uzhas_state(self):
        return {"armed": False}

    def disarm_uzhas_locked(self):
        return False


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.service = FullAccessService(_State(), PhraseStore(Path(self.tmp.name)))
        self.current = self.service.phrase

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, payload):
        handler = _Handler(payload)
        handler.app.full_access = self.service
        routes.post_phrase(handler, routes.PHRASE_PATH)
        return handler.sent[0][0]

    def test_the_right_current_value_rotates_it(self):
        body = self.call({"current": self.current, "new": "quartz-harbor-77"})
        self.assertTrue(body["ok"])
        self.assertEqual(self.service.phrase, "quartz-harbor-77")

    def test_the_wire_answer_carries_no_value(self):
        body = self.call({"current": self.current, "new": "quartz-harbor-78"})
        self.assertNotIn("new", body)
        self.assertNotIn("phrase", body)
        self.assertNotIn("quartz-harbor-78", str(body))

    def test_a_wrong_current_value_is_a_400(self):
        with self.assertRaises(BadRequest):
            self.call({"current": "wrong", "new": "quartz-harbor-79"})
        self.assertEqual(self.service.phrase, self.current)

    def test_extra_keys_are_refused(self):
        with self.assertRaises(BadRequest):
            self.call({"current": self.current, "new": "quartz-harbor-80", "force": True})

    def test_non_strings_are_refused(self):
        with self.assertRaises(BadRequest):
            self.call({"current": self.current, "new": 12345678})

    def test_a_weak_new_value_is_a_400_with_a_reason(self):
        with self.assertRaises(BadRequest) as caught:
            self.call({"current": self.current, "new": "short"})
        self.assertIn("8", str(caught.exception))

    def test_changing_the_phrase_disarms_full_access(self):
        """A running armed shell must not survive a credential rotation."""
        disarmed = []
        self.service.disarm = lambda reason="": disarmed.append(reason)
        self.call({"current": self.current, "new": "quartz-harbor-81"})
        self.assertTrue(disarmed, "rotation left a shell armed")


class ServiceTests(unittest.TestCase):
    def test_phrase_error_becomes_value_error_for_the_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = FullAccessService(_State(), PhraseStore(Path(tmp)))
            with self.assertRaises(ValueError):
                service.change_phrase("nope", "quartz-harbor-82")

            # And the route maps ValueError, not PhraseError, so the contract is
            # one layer. Check the class hierarchy stays that way.
            self.assertTrue(issubclass(PhraseError, ValueError))

    def test_the_setter_still_works_for_tests_that_pin_a_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = FullAccessService(_State(), PhraseStore(Path(tmp)))
            service.phrase = "pinned-value-99"
            self.assertEqual(service.phrase, "pinned-value-99")


if __name__ == "__main__":
    unittest.main()
