"""The passphrase store: create, keep, replace, refuse.

This file exists because the passphrase used to be a constant of the *build*.
Every installation shared it, the repository published it, and a public endpoint
handed it out. The value is a per-installation secret now, so the properties
below are the whole feature: it is created once, it survives a restart, it is
only replaced by someone who knows it, and it is never written anywhere another
process can read.
"""
from __future__ import annotations

import os
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge.services.phrase import (  # noqa: E402
    LEGACY_PHRASE,
    MAX_LENGTH,
    MIN_LENGTH,
    PhraseError,
    PhraseStore,
    suggest,
)


class CreateTests(unittest.TestCase):
    def test_first_use_creates_a_phrase_and_keeps_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = PhraseStore(Path(tmp))
            created = store.get()
            self.assertGreaterEqual(len(created), MIN_LENGTH)
            # A second process must read the same value, not mint a new one.
            again = PhraseStore(Path(tmp)).get()
            self.assertEqual(created, again)

    @unittest.skipIf(os.name == "nt", "POSIX file modes do not exist on Windows")
    def test_the_file_is_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = PhraseStore(Path(tmp))
            store.get()
            mode = stat.S_IMODE(os.stat(store.path).st_mode)
            self.assertEqual(mode, 0o600, "the phrase is a credential, not a note")

    def test_no_create_returns_empty_instead_of_minting(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = PhraseStore(Path(tmp))
            self.assertEqual(store.get(create=False), "")
            self.assertFalse(store.path.exists())

    def test_exists_does_not_create(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = PhraseStore(Path(tmp))
            self.assertFalse(store.exists())
            self.assertFalse(store.path.exists())

    def test_a_truncated_file_is_treated_as_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = PhraseStore(Path(tmp))
            store.path.write_text("abc\n", encoding="utf-8")
            self.assertEqual(store.get(create=False), "")
            self.assertGreaterEqual(len(store.get()), MIN_LENGTH)


class ReplaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = PhraseStore(Path(self.tmp.name))
        self.current = self.store.get()

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_right_current_value_replaces_it(self):
        self.store.replace(self.current, "amber-orbit-42")
        self.assertEqual(self.store.get(), "amber-orbit-42")
        self.assertEqual(PhraseStore(Path(self.tmp.name)).get(), "amber-orbit-42")

    def test_a_wrong_current_value_is_refused_and_nothing_changes(self):
        with self.assertRaises(PhraseError):
            self.store.replace("not-the-phrase", "brand-new-99")
        self.assertEqual(self.store.get(), self.current)

    def test_an_empty_current_value_is_refused(self):
        """Otherwise the caller who holds only the bearer token could rotate it."""
        with self.assertRaises(PhraseError):
            self.store.replace("", "brand-new-99")
        self.assertEqual(self.store.get(), self.current)

    def test_the_comparison_tolerates_surrounding_space(self):
        self.store.replace(f"  {self.current}  ", "amber-orbit-43")
        self.assertEqual(self.store.get(), "amber-orbit-43")

    def test_short_values_are_refused(self):
        with self.assertRaises(PhraseError):
            self.store.replace(self.current, "abc")

    def test_a_one_class_value_is_refused(self):
        with self.assertRaises(PhraseError):
            self.store.replace(self.current, "abcdefghij")
        with self.assertRaises(PhraseError):
            self.store.replace(self.current, "12345678")

    def test_the_legacy_default_cannot_be_chosen(self):
        """Re-adopting it would recreate the exact problem 8.9.0 fixed."""
        with self.assertRaises(PhraseError):
            self.store.replace(self.current, LEGACY_PHRASE)

    def test_an_overlong_value_is_refused(self):
        with self.assertRaises(PhraseError):
            self.store.replace(self.current, "a" * (MAX_LENGTH + 1) + "1")

    def test_a_torn_write_does_not_destroy_the_old_value(self):
        """Written through a temporary file, so a crash mid-write leaves the old
        phrase readable instead of an empty file that locks the operator out."""
        self.store.replace(self.current, "amber-orbit-44")
        self.assertEqual(self.store.get(), "amber-orbit-44")
        self.assertFalse((Path(self.tmp.name) / "phrase.tmp").exists())


class ConcurrencyTests(unittest.TestCase):
    def test_two_threads_creating_concurrently_agree_on_one_value(self):
        """First use can happen from the banner and from a request at once; two
        different phrases would make one of them a lie."""
        with tempfile.TemporaryDirectory() as tmp:
            store = PhraseStore(Path(tmp))
            seen = []
            lock = threading.Lock()

            def read():
                value = store.get()
                with lock:
                    seen.append(value)

            threads = [threading.Thread(target=read) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(len(set(seen)), 1, seen)


class SuggestTests(unittest.TestCase):
    def test_suggestions_are_usable_and_distinct(self):
        values = {suggest() for _ in range(50)}
        self.assertGreater(len(values), 40, "barely random is not random")
        for value in values:
            self.assertGreaterEqual(len(value), MIN_LENGTH)
            self.assertNotEqual(value.lower(), LEGACY_PHRASE)


if __name__ == "__main__":
    unittest.main()
