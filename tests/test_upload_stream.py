"""The streaming writer: the last checkpoint before bytes hit the disk.

Every rule here exists because the caller might be wrong: the name may be
rejected again, the declared length may not match the stream, and a partial
file must never be left behind looking complete.
"""
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge.core import upload as up  # noqa: E402


class UploadCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.kind = up.UploadKind("media", frozenset({".png", ".jpg"}), 1024)

    def reader(self, data, chunk_size=8):
        """A reader that hands out the payload in slices, like rfile.read."""
        remaining = [data]

        def read(n):
            if not remaining[0]:
                return b""
            piece = remaining[0][:min(n, chunk_size)]
            remaining[0] = remaining[0][len(piece):]
            return piece

        return read


class ValidateNameTests(UploadCase):
    def test_a_good_name_is_returned(self):
        self.assertEqual(up.validate_name("photo.png", self.kind), "photo.png")

    def test_a_missing_name_is_refused(self):
        for name in ("", None, 5):
            with self.subTest(name=name):
                with self.assertRaises(up.UploadError):
                    up.validate_name(name, self.kind)

    def test_an_overlong_name_is_refused(self):
        with self.assertRaises(up.UploadError) as caught:
            up.validate_name("a" * 118 + ".png", self.kind)
        self.assertIn("120", str(caught.exception))

    def test_path_separators_and_dots_are_refused(self):
        for name in ("../x.png", "sub/x.png", "sub\\x.png", "C:x.png", ".", ".."):
            with self.subTest(name=name):
                with self.assertRaises(up.UploadError):
                    up.validate_name(name, self.kind)

    def test_control_characters_are_refused(self):
        with self.assertRaises(up.UploadError) as caught:
            up.validate_name("bad\nname.png", self.kind)
        self.assertIn("Control", str(caught.exception))

    def test_the_reason_names_the_right_allowlist(self):
        with self.assertRaises(up.UploadError) as caught:
            up.validate_name("notes.txt", self.kind)
        message = str(caught.exception)
        self.assertIn("media", message)
        self.assertIn(".png", message)

    def test_a_file_without_an_extension_is_refused(self):
        with self.assertRaises(up.UploadError) as caught:
            up.validate_name("README", self.kind)
        self.assertIn("(none)", str(caught.exception))

    def test_the_extension_check_is_case_insensitive(self):
        self.assertEqual(up.validate_name("PHOTO.PNG", self.kind), "PHOTO.PNG")


class LengthTests(UploadCase):
    def test_a_missing_length_is_refused(self):
        with self.assertRaises(up.UploadError) as caught:
            up.check_length(None, self.kind)
        self.assertIn("Content-Length", str(caught.exception))

    def test_a_negative_length_is_refused(self):
        with self.assertRaises(up.UploadError) as caught:
            up.check_length(-1, self.kind)
        self.assertIn("negative", str(caught.exception))

    def test_an_empty_upload_is_refused(self):
        with self.assertRaises(up.UploadError) as caught:
            up.check_length(0, self.kind)
        self.assertIn("empty", str(caught.exception))

    def test_an_oversized_declaration_is_refused_before_the_body(self):
        with self.assertRaises(up.UploadTooLarge) as caught:
            up.check_length(self.kind.limit + 1, self.kind)
        self.assertIn("1 KiB", str(caught.exception))

    def test_the_ceiling_is_inclusive(self):
        up.check_length(self.kind.limit, self.kind)


class FormatTests(unittest.TestCase):
    def test_whole_units_are_named(self):
        self.assertEqual(up.format_bytes(5 * 1024 ** 3), "5 GiB")
        self.assertEqual(up.format_bytes(2 * 1024 ** 2), "2 MiB")
        self.assertEqual(up.format_bytes(4 * 1024), "4 KiB")

    def test_a_remainder_stays_in_bytes(self):
        """`1.5 KiB` would be a lie about a byte count; the unit has to be exact."""
        self.assertEqual(up.format_bytes(1025), "1025 bytes")

    def test_small_values_are_bytes(self):
        self.assertEqual(up.format_bytes(0), "0 bytes")
        self.assertEqual(up.format_bytes(7), "7 bytes")


class ReceiveTests(UploadCase):
    def test_a_complete_stream_is_written_and_hashed(self):
        payload = b"x" * 100
        target = self.dir / "out.png"
        result = up.receive(self.reader(payload), target, declared=len(payload), kind=self.kind)
        self.assertEqual(result.bytes, 100)
        self.assertEqual(result.path.read_bytes(), payload)
        self.assertEqual(result.sha256, hashlib.sha256(payload).hexdigest())

    def test_the_file_is_owner_only_on_posix(self):
        import stat
        target = self.dir / "out.png"
        up.receive(self.reader(b"1234"), target, declared=4, kind=self.kind)
        if os.name == "nt":
            self.skipTest("POSIX permission bits")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)

    def test_an_existing_file_is_never_overwritten(self):
        target = self.dir / "out.png"
        target.write_bytes(b"original")
        with self.assertRaises(up.UploadConflict):
            up.receive(self.reader(b"1234"), target, declared=4, kind=self.kind)
        self.assertEqual(target.read_bytes(), b"original")

    def test_the_parent_directory_is_created(self):
        target = self.dir / "nested" / "deeper" / "out.png"
        up.receive(self.reader(b"1234"), target, declared=4, kind=self.kind)
        self.assertTrue(target.exists())

    def test_an_early_end_removes_the_partial_file(self):
        """A short file that looks complete is the worst outcome: the panel
        would report success and the user would find a truncated copy."""
        target = self.dir / "out.png"
        with self.assertRaises(up.UploadError) as caught:
            up.receive(self.reader(b"1234"), target, declared=10, kind=self.kind)
        self.assertIn("ended early", str(caught.exception))
        self.assertFalse(target.exists())

    def test_no_more_than_the_declared_length_is_ever_read(self):
        """The loop reads exactly `declared` bytes and stops: whatever follows
        belongs to the next request on a keep-alive connection."""
        target = self.dir / "out.png"
        asked = []

        def reader(n):
            asked.append(n)
            return b"x" * n

        result = up.receive(reader, target, declared=10, kind=self.kind)
        self.assertEqual(result.bytes, 10)
        self.assertEqual(sum(asked), 10)
        self.assertEqual(target.read_bytes(), b"x" * 10)

    def test_a_reader_that_raises_leaves_nothing_behind(self):
        target = self.dir / "out.png"
        calls = {"n": 0}

        def reader(n):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("connection reset")
            return b"abc"

        with self.assertRaises(OSError):
            up.receive(reader, target, declared=10, kind=self.kind)
        self.assertFalse(target.exists())

    def test_an_unlink_failure_does_not_mask_the_real_error(self):
        """The cleanup is best-effort; the reason the upload failed matters more."""
        target = self.dir / "out.png"
        original_unlink = os.unlink
        os.unlink = lambda path: (_ for _ in ()).throw(OSError("busy"))
        try:
            with self.assertRaises(up.UploadError) as caught:
                up.receive(self.reader(b"12"), target, declared=10, kind=self.kind)
        finally:
            os.unlink = original_unlink
        self.assertIn("ended early", str(caught.exception))

    def test_a_large_stream_is_written_in_chunks(self):
        payload = b"z" * (up.CHUNK + 37)
        sizes = []

        def reader(n):
            sizes.append(n)
            return payload[:n] if not hasattr(reader, "done") else b""

        reader.done = False

        def real_reader(n):
            if reader.done:
                return b""
            piece = payload[:n]
            reader.done = len(piece) == len(payload)
            return piece

        target = self.dir / "big.png"
        kind = up.UploadKind("media", frozenset({".png"}), 10 * 1024 * 1024)
        result = up.receive(real_reader, target, declared=len(payload), kind=kind)
        self.assertEqual(result.bytes, len(payload))

    def test_the_result_describes_the_file(self):
        target = self.dir / "named.png"
        result = up.receive(self.reader(b"ab"), target, declared=2, kind=self.kind)
        self.assertEqual(result.name, "named.png")
        self.assertEqual(result.kind, "media")


class ReceivedFileTests(UploadCase):
    def test_the_dict_is_what_the_endpoint_returns(self):
        target = self.dir / "named.png"
        body = up.receive(self.reader(b"ab"), target, declared=2, kind=self.kind).to_dict()
        self.assertTrue(body["ok"])
        self.assertEqual(body["path"], "named.png")  # the name, not the disk location
        self.assertEqual(body["bytes"], 2)
        self.assertEqual(len(body["sha256"]), 64)
        self.assertNotIn(str(self.dir), str(body))

    def test_a_kind_matches_by_extension(self):
        self.assertTrue(self.kind.matches("a.PNG"))
        self.assertFalse(self.kind.matches("a.txt"))


class KindRegistryTests(unittest.TestCase):
    def test_every_kind_has_an_allowlist_and_a_limit(self):
        for name in ("media", "document", "archive", "text"):
            with self.subTest(name=name):
                kind = up.KINDS[name]
                self.assertTrue(kind.suffixes)
                self.assertGreater(kind.limit, 0)

    def test_the_upload_classes_do_not_overlap(self):
        """One route per class exists so a limit raised for video cannot widen
        what documents accept; overlapping allowlists would undo that."""
        seen = {}
        for name in ("media", "document", "archive"):
            for suffix in up.KINDS[name].suffixes:
                self.assertNotIn(suffix, seen, f"{suffix} is in {name} and {seen.get(suffix)}")
                seen[suffix] = name


if __name__ == "__main__":
    unittest.main()
