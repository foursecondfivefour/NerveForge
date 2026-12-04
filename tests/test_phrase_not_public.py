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
    def test_the_legacy_value_is_named_in_one_place_only(self):
        """8.9.0 collapsed three copies into one constant. 8.11.0 goes further:
        the value is per installation, so the only occurrence left is the name of
        the old default, kept so an upgrade does not lock anyone out."""
        hits = []
        for path in SRC.rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            if "yesiknow" in path.read_text(encoding="utf-8"):
                hits.append(path.relative_to(SRC).as_posix())
        self.assertEqual(hits, ["services/phrase.py"],
                         "the old default may only appear where it is refused")

    def test_no_module_reaches_past_the_store_for_the_phrase(self):
        """A cached copy is how the value reached a public answer once. The
        service property is the only door."""
        for name, allowed in (("services/system.py", False),
                              ("http/routes/system.py", False),
                              ("services/full_access.py", True)):
            text = (SRC / name).read_text(encoding="utf-8")
            if allowed:
                continue
            self.assertNotIn("PhraseStore", text, name)
            self.assertNotIn(".phrase", text, name)


if __name__ == "__main__":
    unittest.main()
