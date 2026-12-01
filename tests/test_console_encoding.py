"""Cyrillic console output must survive a legacy Windows code page.

Windows consoles and redirected pipes default to a legacy encoding (``cp1252`` on
the CI runner), which cannot represent Cyrillic. A bare ``print`` of a Russian
progress line then raised ``UnicodeEncodeError`` and aborted the operation that
was reporting progress — this is what failed the data-limit tests on the Windows
runner while Linux stayed green.
"""
import io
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


if __name__ == "__main__":
    unittest.main()
