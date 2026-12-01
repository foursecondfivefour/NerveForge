"""Cyrillic console output must survive a legacy Windows code page.

Two directions, one contract. A bare ``print`` of a Russian progress line raised
``UnicodeEncodeError`` on a legacy console (the Windows runner's ``cp1252``), and
a parent reading a child's UTF-8 output without ``encoding=`` raised
``UnicodeDecodeError`` on a live ``cp1251`` Windows machine::

    UnicodeDecodeError: 'charmap' codec can't decode byte 0x98 in position 7

Both go through :mod:`nerveforge.core.console`; these tests pin both.
"""
import io
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nerveforge.core import console

CYRILLIC = "[limits] обновлены: command=1B"


class ConsoleEncodingTests(unittest.TestCase):
    def test_configure_console_makes_a_legacy_stream_accept_cyrillic(self):
        raw = io.BytesIO()
        legacy = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
        saved = sys.stdout, sys.stderr
        sys.stdout = legacy
        try:
            console.configure_console()
            self.assertEqual(sys.stdout.encoding, "utf-8")
            print(CYRILLIC)
            sys.stdout.flush()
        finally:
            sys.stdout, sys.stderr = saved
        self.assertIn(CYRILLIC, raw.getvalue().decode("utf-8"))

    def test_configure_console_never_raises_on_a_stream_without_reconfigure(self):
        class Bare:
            def write(self, text):  # pragma: no cover - not reached
                return len(text)

        saved = sys.stdout
        sys.stdout = Bare()
        try:
            console.configure_console()
        finally:
            sys.stdout = saved

    def test_bridge_module_configures_the_console_on_import(self):
        # The limit endpoints print progress; the fix must be active before any
        # handler runs, not only inside main().
        source = (Path(__file__).resolve().parents[1] / "src" / "nerveforge" / "bridge.py").read_text(encoding="utf-8")
        self.assertIn("configure_console()", source)
        self.assertIn("from .core.console import configure_console", source)


class ChildProcessEncodingTests(unittest.TestCase):
    """The parent side: reading a child that writes UTF-8."""

    def test_child_env_pins_utf8_for_children(self):
        env = console.child_env({})
        self.assertEqual(env["PYTHONIOENCODING"], "utf-8")
        self.assertEqual(env["PYTHONUTF8"], "1")

    def test_child_env_overrides_a_legacy_choice_the_parent_cannot_decode(self):
        # A host that pins cp866 would make the child write bytes CHILD_IO decodes
        # as UTF-8 — mojibake or replacement characters. The pair only works if
        # both halves agree, so the parent wins.
        env = console.child_env({"PYTHONIOENCODING": "cp866"})
        self.assertEqual(env["PYTHONIOENCODING"], "utf-8")

    def test_child_env_keeps_an_existing_utf8_choice(self):
        for value in ("utf-8", "UTF8", "utf-8:replace"):
            env = console.child_env({"PYTHONIOENCODING": value})
            self.assertEqual(env["PYTHONIOENCODING"], value)

    def test_child_env_does_not_mutate_the_caller_mapping(self):
        original = {}
        console.child_env(original)
        self.assertEqual(original, {})

    def test_child_env_does_not_mutate_the_process_environment(self):
        before = dict(os.environ)
        console.child_env()
        self.assertEqual(dict(os.environ), before)

    def test_child_io_decodes_utf8_and_replaces_bad_bytes(self):
        self.assertEqual(console.CHILD_IO["encoding"], "utf-8")
        self.assertEqual(console.CHILD_IO["errors"], "replace")
        self.assertTrue(console.CHILD_IO["text"])

    def test_the_legacy_parent_codec_cannot_decode_utf8_cyrillic(self):
        # The operator's byte, reproduced without a child process: decode UTF-8
        # Cyrillic as cp1251 and 0x98 is unmapped. This is exactly
        #   UnicodeDecodeError: 'charmap' codec can't decode byte 0x98 ...
        # which killed the thread mirroring the bridge output.
        #
        # Done in-process on purpose: a child interpreter's byte handling depends
        # on the host's -X utf8 / PYTHONUTF8 flags (set to 1 on the Windows
        # runner), which made a subprocess-based version of this test pass there
        # and fail here.
        utf8_bytes = bytes.fromhex("d092d09dd098d09cd090d09dd098d095")  # "ВНИМАНИЕ"
        with self.assertRaises(UnicodeDecodeError) as caught:
            utf8_bytes.decode("cp1251", "strict")
        self.assertEqual(caught.exception.encoding, "charmap")
        self.assertEqual(utf8_bytes[caught.exception.start], 0x98)

    def test_reading_a_child_utf8_stream_with_child_io_keeps_cyrillic(self):
        src = str(Path(__file__).resolve().parents[1] / "src")
        child = (
            f"import sys; sys.path.insert(0, {src!r});"
            "from nerveforge.core.console import configure_console;"
            "configure_console();"
            f"print({CYRILLIC!r}); print({'приёмник готов'!r})"
        )
        result = subprocess.run([sys.executable, "-c", child], capture_output=True,
                                env=console.child_env(), check=True, **console.CHILD_IO)
        self.assertIn(CYRILLIC, result.stdout)
        self.assertIn("приёмник готов", result.stdout)

    def test_undecodable_bytes_from_a_child_do_not_raise(self):
        # A tunnel provider or a tool may emit a stray non-UTF-8 byte. Losing one
        # character is acceptable; losing the log thread is not.
        child = ("import sys; sys.stdout.buffer.write(b'ok \\xff\\x98 tail'); sys.stdout.flush()")
        result = subprocess.run([sys.executable, "-c", child], capture_output=True,
                                env=console.child_env(), check=True, **console.CHILD_IO)
        self.assertIn("ok", result.stdout)
        self.assertIn("tail", result.stdout)
        self.assertIn("\ufffd", result.stdout)

    def test_the_bridge_and_cloudflared_are_started_with_child_io(self):
        # Guard the two call sites the live failure ran through, so the contract
        # cannot be dropped by a later edit.
        root = Path(__file__).resolve().parents[1] / "src" / "nerveforge" / "tunnel"
        for name in ("cli.py", "providers.py"):
            source = (root / name).read_text(encoding="utf-8")
            self.assertIn("**CHILD_IO", source, name)
            self.assertNotIn("text=True", source, name)


if __name__ == "__main__":
    unittest.main()
