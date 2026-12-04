"""The full-access passphrase must never travel in a public answer.

Regression for 8.9.0. `GET /api/agent-prompt` used to publish
``"full_access_phrase": "yesiknow"`` to anyone who knew the URL, which turned
the second step of arming full access into a published constant. The phrase is
a loopback credential: it is printed in the terminal that runs the bridge and
handed to the local panel by ``127.0.0.1:8767/bootstrap`` after an Origin
check. It is not part of ``/api/agent-prompt`` and no longer part of
``/api/quick`` either.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "nerveforge"


class AgentPromptTests(unittest.TestCase):
    def test_the_public_prompt_does_not_carry_the_phrase(self):
        import sys
        sys.path.insert(0, str(ROOT / "src"))
        from nerveforge.services import system
        prompt = system.get_agent_prompt()
        self.assertNotIn("full_access_phrase", prompt,
                         "a public answer must not publish the passphrase")
        for value in prompt.values():
            self.assertNotIn("yesiknow", str(value))

    def test_the_prompt_still_tells_the_agent_how_to_ask(self):
        """Removing the key must not remove the instruction: an agent that
        cannot find the phrase anywhere should know the operator has it."""
        import sys
        sys.path.insert(0, str(ROOT / "src"))
        from nerveforge.services import system
        prompt = system.get_agent_prompt()
        hint = prompt.get("full_access_phrase_hint", "")
        self.assertIn("operator", hint.lower())
        self.assertIn("never", hint.lower())


class QuickTests(unittest.TestCase):
    def test_quick_does_not_carry_the_phrase(self):
        import sys
        sys.path.insert(0, str(ROOT / "src"))
        from nerveforge import bridge
        self.assertNotIn("phrase", bridge.quick_state())


class SingleSourceTests(unittest.TestCase):
    def test_the_literal_lives_in_exactly_one_place(self):
        """Three copies of the same string is how the public one drifted away
        from the loopback one. One constant, imported everywhere."""
        hits = []
        for path in SRC.rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            if "yesiknow" in path.read_text(encoding="utf-8"):
                hits.append(path.relative_to(SRC).as_posix())
        self.assertEqual(hits, ["services/full_access.py"],
                         "the passphrase must be defined once, in full_access.py")

    def test_python_sources_import_the_constant_not_the_literal(self):
        pattern = re.compile(r"FULL_ACCESS_PHRASE")
        self.assertTrue((SRC / "services" / "system.py").read_text(
            encoding="utf-8").count(pattern.pattern) >= 1)
        self.assertTrue((SRC / "http" / "app.py").read_text(
            encoding="utf-8").count(pattern.pattern) >= 1)


if __name__ == "__main__":
    unittest.main()
