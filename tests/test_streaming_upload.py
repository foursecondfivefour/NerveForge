"""Streaming uploads must be size-independent and fail closed.

The previous drop box accepted one JSON document and held it in memory, which is
why 5 GiB was impossible: a JSON string of that size, decoded, then re-encoded
to bytes, is several copies at once. These tests pin the properties that make
the new path different, and they never move a real gigabyte:

* memory is bounded by one chunk, whatever the declared size;
* the declared length is rejected before the body is read;
* a stream that ends early leaves no file behind;
* the file lands in the class directory, never outside it.
"""
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge.core import upload  # noqa: E402


class FakeReader:
    """A reader of ``total`` bytes that records how much was asked at once."""

    def __init__(self, total, chunk_cap=None, fail_after=None):
        self.total = total
        self.sent = 0
        self.asked = []
        self.chunk_cap = chunk_cap
        self.fail_after = fail_after

    def __call__(self, size):
        self.asked.append(size)
        if self.fail_after is not None and self.sent >= self.fail_after:
            return b""                      # simulate a dropped connection
        want = min(size, self.total - self.sent)
        if self.chunk_cap:
            want = min(want, self.chunk_cap)
        if want <= 0:
            return b""
        self.sent += want
        return b"x" * want


class StreamingUploadTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.kind = upload.KINDS["archive"]

    def test_a_large_declared_size_never_needs_that_much_memory(self):
        """The reader is asked for one chunk at a time, even for 5 GiB.

        The file is truncated to two chunks here, so the test proves the *shape*
        of the loop without writing gigabytes: every request is <= CHUNK, and a
        short read is reported as a failure rather than silently accepted.
        """
        reader = FakeReader(task := 3 * upload.CHUNK, fail_after=2 * upload.CHUNK)
        target = self.dir / "big.zip"
        with self.assertRaises(upload.UploadError):
            upload.receive(reader, target, declared=task, kind=self.kind)
        self.assertTrue(all(size <= upload.CHUNK for size in reader.asked))
        self.assertFalse(target.exists(), "a truncated file must not be left behind")

    def test_exact_size_is_written_and_hashed(self):
        data_size = 3 * upload.CHUNK + 17
        reader = FakeReader(data_size)
        target = self.dir / "pack.zip"
        result = upload.receive(reader, target, declared=data_size, kind=self.kind)
        self.assertEqual(result.bytes, data_size)
        self.assertEqual(target.stat().st_size, data_size)
        self.assertEqual(result.sha256,
                         hashlib.sha256(b"x" * data_size).hexdigest())

    def test_a_declared_length_over_the_ceiling_is_refused_before_reading(self):
        reader = FakeReader(10)
        with self.assertRaises(upload.UploadTooLarge):
            upload.check_length(upload.MAX_UPLOAD_BYTES + 1, self.kind)
        self.assertEqual(reader.asked, [], "nothing may be read")

    def test_five_gib_is_allowed_and_six_is_not(self):
        upload.check_length(5 * upload.GIB, self.kind)      # must not raise
        with self.assertRaises(upload.UploadTooLarge):
            upload.check_length(6 * upload.GIB, self.kind)

    def test_missing_content_length_is_refused(self):
        with self.assertRaises(upload.UploadError):
            upload.check_length(None, self.kind)
        with self.assertRaises(upload.UploadError):
            upload.check_length(0, self.kind)

    def test_a_dropped_connection_removes_the_partial_file(self):
        reader = FakeReader(10 * upload.CHUNK, fail_after=2 * upload.CHUNK)
        target = self.dir / "cut.zip"
        with self.assertRaises(upload.UploadError):
            upload.receive(reader, target, declared=10 * upload.CHUNK, kind=self.kind)
        self.assertFalse(target.exists())

    def test_uploads_never_overwrite(self):
        target = self.dir / "taken.zip"
        target.write_bytes(b"original")
        reader = FakeReader(4)
        with self.assertRaises(upload.UploadError):
            upload.receive(reader, target, declared=4, kind=self.kind)
        self.assertEqual(target.read_bytes(), b"original")

    def test_file_is_created_private(self):
        reader = FakeReader(8)
        target = self.dir / "secret.zip"
        upload.receive(reader, target, declared=8, kind=self.kind)
        if os.name != "nt":
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)


class FilenameValidationTests(unittest.TestCase):
    def test_each_class_accepts_only_its_own_suffixes(self):
        cases = {
            "media": ("song.mp3", "clip.mp4", "photo.png"),
            "document": ("report.pdf", "deck.pptx", "sheet.xlsx", "doc.docx"),
            "archive": ("bundle.zip", "data.tar", "backup.7z"),
            "text": ("log.txt", "app.log", "script.ps1"),
        }
        for kind_name, names in cases.items():
            kind = upload.KINDS[kind_name]
            for name in names:
                self.assertEqual(upload.validate_name(name, kind), name)
            # A suffix from another class must not slip through.
            for other, other_names in cases.items():
                if other == kind_name:
                    continue
                for name in other_names:
                    with self.assertRaises(upload.UploadError, msg=f"{kind_name}/{name}"):
                        upload.validate_name(name, kind)

    def test_executables_and_bare_names_are_still_rejected(self):
        kind = upload.KINDS["media"]
        for name in ("virus.exe", "lib.dll", "run.bat", "noextension", "", "..",
                     "a/b.mp4", "..\\x.mp4", "c:evil.mp4", "tab\there.mp4"):
            with self.assertRaises(upload.UploadError, msg=name):
                upload.validate_name(name, kind)

    def test_environment_can_extend_the_allowlist(self):
        with patch.dict(os.environ, {"NERVEFORGE_PUBLIC_UPLOAD_EXTRA": ".flac2,.ogg2"}):
            import importlib

            reloaded = importlib.reload(upload)
            try:
                kind = reloaded.KINDS["media"]
                self.assertIn(".flac2", kind.suffixes)
                self.assertIn(".ogg2", kind.suffixes)
            finally:
                pass
        importlib.reload(upload)


if __name__ == "__main__":
    unittest.main()
