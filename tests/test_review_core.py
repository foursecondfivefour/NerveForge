"""Review stage 1 (core primitives): regressions found while reading ``core/``."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.core import upload  # noqa: E402
from nerveforge.core.safe_path import PathEscape, PathPolicy, resolve_within  # noqa: E402


@unittest.skipIf(os.name == "nt", "symlinks need privileges on Windows runners")
class SymlinkedAncestorTests(unittest.TestCase):
    """A root under a symlinked directory used to reject every path.

    The walk looked for symlinks from the target up to the *resolved* root, but
    the target was built from the root as given, so the resolved form was never
    reached and the walk climbed to ``/``. On macOS (``/tmp``), Termux
    (``/sdcard``) and in bind-mounted containers that is every workspace.
    """

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "real" / "ws" / "sub").mkdir(parents=True)
        os.symlink(self.tmp / "real", self.tmp / "link", target_is_directory=True)
        self.root = self.tmp / "link" / "ws"

    def test_a_relative_path_under_a_symlinked_ancestor_is_accepted(self):
        target = resolve_within("sub/file.txt", self.root, PathPolicy(relative_only=True))
        self.assertEqual(target, self.root / "sub" / "file.txt")

    def test_an_absolute_path_spelled_either_way_is_accepted(self):
        for spelled in (self.root / "sub" / "f", self.tmp / "real" / "ws" / "sub" / "f"):
            with self.subTest(spelled=str(spelled)):
                self.assertEqual(resolve_within(str(spelled), self.root, PathPolicy()), spelled)

    def test_a_symlink_inside_the_root_is_still_refused(self):
        os.symlink(self.tmp, self.tmp / "real" / "ws" / "escape", target_is_directory=True)
        for raw in ("escape", "escape/secret"):
            with self.subTest(raw=raw), self.assertRaises(PathEscape):
                resolve_within(raw, self.root, PathPolicy(relative_only=True))

    def test_a_symlinked_root_itself_is_still_refused(self):
        with self.assertRaises(PathEscape):
            resolve_within("x", self.tmp / "link", PathPolicy(relative_only=True))


class UploadSuffixTests(unittest.TestCase):
    """Dotfiles and multi-part suffixes in the allowlist could never match."""

    def setUp(self):
        self.text = upload.KINDS["text"]

    def test_listed_dotfiles_and_compound_suffixes_are_accepted(self):
        for name in (".gitignore", ".editorconfig", "prod.env.example", "main.py", "x.dockerfile"):
            with self.subTest(name=name):
                self.assertEqual(upload.validate_name(name, self.text), name)
                self.assertTrue(self.text.matches(name))

    def test_nothing_broader_than_the_list_is_accepted(self):
        for name in (".env", ".bashrc", "evil.exe", "README", "notes.example", "gitignore"):
            with self.subTest(name=name), self.assertRaises(upload.UploadError):
                upload.validate_name(name, self.text)


if __name__ == "__main__":
    unittest.main()
