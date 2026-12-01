"""The three modules extracted from duplicated logic.

`core/atomic.py`, `core/command.py` and `safe_path.resolve_under_roots` now sit
under four call paths that previously each had their own copy. Shared code that
is wrong breaks everything at once, so the properties are pinned here rather
than only at the call sites.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge.core.atomic import TEMP_PREFIX, atomic_write, atomic_write_text  # noqa: E402
from nerveforge.core.command import MAX_TIMEOUT, CommandError, check_command, check_cwd, check_timeout  # noqa: E402
from nerveforge.core.safe_path import PathEscape, resolve_under_roots  # noqa: E402


class AtomicWriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_new_file_is_written(self):
        target = self.dir / "new.conf"
        atomic_write(target, b"content")
        self.assertEqual(target.read_bytes(), b"content")

    def test_an_existing_file_is_replaced_not_appended(self):
        target = self.dir / "x.conf"
        target.write_bytes(b"old and long")
        atomic_write(target, b"new")
        self.assertEqual(target.read_bytes(), b"new")

    def test_the_mode_of_the_replaced_file_is_kept(self):
        if os.name == "nt":
            self.skipTest("POSIX permissions")
        target = self.dir / "secret.conf"
        target.write_bytes(b"a")
        os.chmod(target, 0o600)
        atomic_write(target, b"b")
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_no_temporary_file_survives(self):
        """A leftover `.nerveforge-*` in /etc is litter; in a watched directory
        it is also a false signal that a write is in progress."""
        target = self.dir / "x.conf"
        atomic_write(target, b"data")
        leftovers = [p.name for p in self.dir.iterdir() if p.name.startswith(TEMP_PREFIX)]
        self.assertEqual(leftovers, [])

    def test_a_failure_while_writing_leaves_the_target_untouched(self):
        target = self.dir / "keep.conf"
        target.write_bytes(b"original")
        with patch("os.fsync", side_effect=OSError("disk gone")):
            with self.assertRaises(OSError):
                atomic_write(target, b"replacement")
        self.assertEqual(target.read_bytes(), b"original")
        self.assertEqual([p.name for p in self.dir.iterdir()], ["keep.conf"])

    def test_the_parent_directory_is_created(self):
        target = self.dir / "deep" / "nested" / "x.conf"
        atomic_write(target, b"data")
        self.assertEqual(target.read_bytes(), b"data")

    def test_text_is_written_without_newline_translation(self):
        """A config compared by hash must be byte-identical to what was
        approved, whatever the platform's default newline is."""
        target = self.dir / "x.conf"
        atomic_write_text(target, "line1\nline2\n")
        self.assertEqual(target.read_bytes(), b"line1\nline2\n")

    def test_text_is_utf8(self):
        target = self.dir / "ru.conf"
        atomic_write_text(target, "привет\n")
        self.assertEqual(target.read_bytes(), "привет\n".encode())

    def test_an_explicit_mode_wins(self):
        if os.name == "nt":
            self.skipTest("POSIX permissions")
        target = self.dir / "x.conf"
        atomic_write(target, b"a", mode=0o640)
        self.assertEqual(target.stat().st_mode & 0o777, 0o640)


class CommandRuleTests(unittest.TestCase):
    def test_a_normal_command_passes_through(self):
        self.assertEqual(check_command("ls -la", 100), "ls -la")

    def test_a_command_at_the_limit_is_accepted(self):
        self.assertEqual(len(check_command("x" * 50, 50)), 50)

    def test_one_character_over_is_refused(self):
        with self.assertRaises(CommandError):
            check_command("x" * 51, 50)

    def test_blank_and_wrong_types_are_refused(self):
        for bad in ("", "   ", "\n\t ", None, 42, ["ls"], b"ls"):
            with self.subTest(bad=bad):
                with self.assertRaises(CommandError):
                    check_command(bad, 100)

    def test_the_error_names_the_limit(self):
        """The message is what the panel shows, so it must say what is allowed."""
        with self.assertRaises(CommandError) as caught:
            check_command("x" * 11, 10)
        self.assertIn("10", str(caught.exception))

    def test_a_timeout_in_range_passes(self):
        for good in (1, 30, MAX_TIMEOUT):
            self.assertEqual(check_timeout(good), good)

    def test_a_timeout_out_of_range_is_refused(self):
        for bad in (0, -1, MAX_TIMEOUT + 1):
            with self.subTest(bad=bad):
                with self.assertRaises(CommandError):
                    check_timeout(bad)

    def test_a_boolean_is_not_a_timeout(self):
        """`True == 1` in Python, so a bare isinstance check lets it through."""
        for bad in (True, False):
            with self.subTest(bad=bad):
                with self.assertRaises(CommandError):
                    check_timeout(bad)

    def test_a_float_or_string_is_refused(self):
        for bad in (1.5, 30.0, "30", None):
            with self.subTest(bad=bad):
                with self.assertRaises(CommandError):
                    check_timeout(bad)

    def test_cwd_is_only_type_and_length_checked(self):
        """Existence is the callers' business: they check it at different
        moments, and one of them must accept a path that is created later."""
        self.assertEqual(check_cwd("/does/not/exist"), "/does/not/exist")
        for bad in (None, 42, "x" * 1001):
            with self.subTest(bad=type(bad).__name__):
                with self.assertRaises(CommandError):
                    check_cwd(bad)


class ResolveUnderRootsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.other = self.root / "other"
        self.other.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def roots(self):
        return ((self.root, "main"), (self.other, "other"))

    def test_a_path_inside_a_root_is_found_with_its_label(self):
        target = self.root / "file.conf"
        target.write_text("x", encoding="utf-8")
        root, label, resolved = resolve_under_roots(str(target), self.roots())
        self.assertEqual(root, self.root)
        self.assertEqual(label, "main")
        self.assertEqual(resolved, target)

    def test_the_order_of_roots_decides_between_nested_ones(self):
        """First match wins, so a nested root is only reachable if it is listed
        before the root that contains it. The config editor relies on this: its
        scopes are ordered most-specific first."""
        target = self.other / "file.conf"
        target.write_text("x", encoding="utf-8")
        self.assertEqual(resolve_under_roots(str(target), self.roots())[1], "main")
        nested_first = ((self.other, "other"), (self.root, "main"))
        self.assertEqual(resolve_under_roots(str(target), nested_first)[1], "other")

    def test_a_path_outside_every_root_is_none(self):
        self.assertIsNone(resolve_under_roots("/etc/passwd", self.roots()))

    def test_traversal_is_refused_before_the_filesystem(self):
        for bad in (f"{self.root}/../escape", "..", {"a": 1}):
            with self.subTest(bad=bad):
                with self.assertRaises((PathEscape, TypeError)):
                    resolve_under_roots(bad, self.roots())

    def test_a_nul_byte_is_refused(self):
        with self.assertRaises(PathEscape):
            resolve_under_roots(f"{self.root}/a\x00b", self.roots())

    def test_empty_input_is_refused(self):
        for bad in ("", None, 42):
            with self.subTest(bad=bad):
                with self.assertRaises(PathEscape):
                    resolve_under_roots(bad, self.roots())

    @unittest.skipIf(os.name == "nt", "symlinks need privileges on Windows")
    def test_a_symlink_inside_a_root_is_not_followed(self):
        real = self.root / "real.conf"
        real.write_text("x", encoding="utf-8")
        link = self.root / "link.conf"
        link.symlink_to(real)
        self.assertIsNone(resolve_under_roots(str(link), self.roots()))

    @unittest.skipIf(os.name == "nt", "symlinks need privileges on Windows")
    def test_a_symlinked_root_can_be_skipped(self):
        link_root = self.root / "rootlink"
        link_root.symlink_to(self.other, target_is_directory=True)
        target = self.other / "file.conf"
        target.write_text("x", encoding="utf-8")
        found = resolve_under_roots(str(target), ((link_root, "linked"),),
                                    skip_symlink_roots=True)
        self.assertIsNone(found)


if __name__ == "__main__":
    unittest.main()
