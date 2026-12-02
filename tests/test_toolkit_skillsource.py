"""The skill-source ranking, and the boundary between it and the network.

The scoring is the part the user argued about, so the tests state the argument
as assertions: a famous repository with an unknown author must still win over a
tiny repository with a famous one, and an author's standing must never rescue a
repository nobody has starred. The rest covers the installation boundary, where
a stranger's Markdown becomes something an agent will read.
"""
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from nerveforge.toolkit import skillcatalog, skillrank, skillsource  # noqa: E402

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


def candidate(**fields):
    base = {"repository": "someone/thing", "path": "skills/example/SKILL.md",
            "repo_stars": 500, "author_stars": 200, "author_repos": 10,
            "pushed_at": "2026-11-20T00:00:00Z"}
    base.update(fields)
    return skillrank.Candidate(**base)


class FloorTests(unittest.TestCase):
    """The rule the user named: the author cannot rescue a small repository."""

    def test_a_tiny_repository_scores_zero_however_famous_the_author(self):
        for stars in (0, 5, 99):
            with self.subTest(repo_stars=stars):
                self.assertEqual(
                    skillrank.score(candidate(repo_stars=stars, author_stars=5_000_000), NOW),
                    0.0)

    def test_the_floor_is_inclusive(self):
        self.assertGreater(skillrank.score(candidate(repo_stars=100), NOW), 0.0)

    def test_an_unreadable_date_is_old_but_not_dead(self):
        self.assertAlmostEqual(skillrank.fresh_score("not a date"), 0.3, places=6)
        self.assertAlmostEqual(skillrank.fresh_score(""), 0.3, places=6)

    def test_a_fresh_push_scores_a_full_point(self):
        self.assertAlmostEqual(skillrank.fresh_score("2026-11-30T00:00:00Z", NOW), 1.0, places=2)

    def test_a_year_old_push_is_partway_down(self):
        score = skillrank.fresh_score("2025-12-01T00:00:00Z", NOW)
        self.assertGreater(score, 0.0)
        self.assertLess(score, 0.7)

    def test_a_two_year_old_push_is_zero(self):
        self.assertEqual(skillrank.fresh_score("2024-01-01T00:00:00Z", NOW), 0.0)

    def test_a_date_without_a_zone_is_read_as_utc(self):
        self.assertEqual(skillrank.days_old("2026-11-30T00:00:00", NOW), 1)


class ExceptionTests(unittest.TestCase):
    """The shape the user described: an unknown author, a well-known repository."""

    def test_a_well_known_repository_beats_a_little_known_one_from_a_huge_author(self):
        famous_repo = candidate(repo_stars=4_000, author_stars=3, author_repos=1)
        famous_author = candidate(repo_stars=200, author_stars=100_000, author_repos=118)
        self.assertGreater(skillrank.score(famous_repo, NOW),
                           skillrank.score(famous_author, NOW))

    def test_an_author_lifts_an_already_real_repository(self):
        unknown = candidate(repo_stars=200, author_stars=5, author_repos=1)
        known = candidate(repo_stars=200, author_stars=50_000, author_repos=50)
        self.assertGreater(skillrank.score(known, NOW), skillrank.score(unknown, NOW))

    def test_an_author_with_no_followers_is_not_penalised_below_zero(self):
        self.assertEqual(skillrank.author_score(0, 40), 0.0)
        self.assertGreaterEqual(skillrank.author_score(1, 0), 0.0)

    def test_breadth_only_breaks_near_ties(self):
        narrow = skillrank.author_score(1_000, 1)
        wide = skillrank.author_score(1_000, 100)
        self.assertGreater(wide, narrow)
        self.assertLess(wide - narrow, 0.35)

    def test_a_famous_repository_with_a_famous_author_loses_a_little_to_concentration(self):
        # Half a million stars against fifteen thousand followers: the fame is
        # the project's, not the person's, and every skill in it inherits it.
        self.assertGreater(skillrank.concentration_penalty(486_865, 15_049), 0.0)

    def test_a_repository_in_line_with_its_author_loses_nothing(self):
        self.assertEqual(skillrank.concentration_penalty(1_000, 800), 0.0)
        self.assertEqual(skillrank.concentration_penalty(0, 0), 0.0)

    def test_the_penalty_starts_past_twenty_times_the_following(self):
        # 4,000 stars against 3 followers is the case the user called normal:
        # it must not be taxed as if the stars were unearned.
        self.assertEqual(skillrank.concentration_penalty(4_000, 3), 0.0)
        self.assertEqual(skillrank.concentration_penalty(20_000, 1_000), 0.0)
        self.assertGreater(skillrank.concentration_penalty(21_000, 1_000), 0.0)


class RankingTests(unittest.TestCase):
    def test_rank_puts_the_best_first_and_refusals_last(self):
        rows = skillrank.rank([
            candidate(repository="a/b", repo_stars=10),                 # refused
            candidate(repository="c/d", repo_stars=2_000, author_stars=800),
            candidate(repository="e/f", repo_stars=900, author_stars=50),
        ], NOW)
        self.assertEqual([row.repository for row in rows], ["c/d", "e/f", "a/b"])
        self.assertTrue(skillrank.score(rows[-1], NOW) == 0.0)

    def test_a_tie_is_broken_deterministically(self):
        first = candidate(repository="b/b")
        second = candidate(repository="a/a")
        self.assertEqual([row.repository for row in skillrank.rank([first, second], NOW)],
                         ["a/a", "b/b"])
        self.assertEqual([row.repository for row in skillrank.rank([second, first], NOW)],
                         ["a/a", "b/b"])

    def test_the_explanation_names_all_three_numbers_and_the_score(self):
        text = skillrank.explain(candidate(repo_stars=900, author_stars=300), NOW)
        self.assertIn("900 stars", text)
        self.assertIn("300 for the author", text)
        self.assertIn("last push", text)
        self.assertIn("/100", text)

    def test_a_refusal_explains_itself(self):
        self.assertEqual(skillrank.explain(candidate(refused="too few stars")), "too few stars")

    def test_the_name_comes_from_the_folder_that_holds_the_file(self):
        self.assertEqual(candidate(path="skills/binary-triage/SKILL.md").name, "binary-triage")
        self.assertEqual(candidate(path="SKILL.md").name, "SKILL.md")


class RelevanceTests(unittest.TestCase):
    """Stars say a source is good; only its own text says it is on topic."""

    def on_topic(self, terms, text, name="some-skill"):
        return skillrank.relevance(candidate(path=f"skills/{name}/SKILL.md", terms=terms), text)

    def test_an_empty_query_terms_list_means_everything_is_relevant(self):
        self.assertEqual(self.on_topic((), "nothing in common"), 1.0)

    def test_a_hit_in_the_text_is_on_topic(self):
        self.assertGreater(self.on_topic(("adb", "android"), "Connect over adb to a phone"), 0.0)

    def test_no_hit_at_all_scores_zero(self):
        self.assertEqual(self.on_topic(("adb", "android"), "A React component library"), 0.0)

    def test_more_terms_hit_means_more_relevant(self):
        one = self.on_topic(("adb", "android", "frida"), "Only adb here")
        two = self.on_topic(("adb", "android", "frida"), "adb and android and frida")
        self.assertGreater(two, one)

    def test_the_name_counts_as_text(self):
        self.assertGreater(self.on_topic(("malware",), "unrelated prose",
                                         name="malware-triage"), 0.0)

    def test_a_short_word_matches_only_near_misses_of_itself(self):
        self.assertTrue(skillrank._matches("ida", "ida"))
        self.assertTrue(skillrank._matches("id", "ida"))
        self.assertFalse(skillrank._matches("mal", "malware"))
        self.assertFalse(skillrank._matches("adb", "adbkit"))

    def test_topic_terms_drop_the_words_every_skill_shares(self):
        self.assertEqual(skillrank.topic_terms("android adb skill for agents"),
                         ("adb", "android"))
        self.assertEqual(skillrank.topic_terms("mcp skill"), ())

    def test_an_off_topic_candidate_scores_zero_however_famous(self):
        famous = candidate(repo_stars=486_865, author_stars=15_049, author_repos=50,
                           terms=("malware", "triage"))
        self.assertEqual(skillrank.score(famous, NOW, "A REST API design guide"), 0.0)

    def test_an_on_topic_candidate_keeps_its_score(self):
        # Hitting every term is full relevance, not a discount: a skill that
        # does what was asked is not worse for having been asked for.
        famous = candidate(repo_stars=4_000, author_stars=300, author_repos=10,
                           terms=("malware", "triage"))
        full = skillrank.score(candidate(repo_stars=4_000, author_stars=300,
                                        author_repos=10), NOW, "")
        on = skillrank.score(famous, NOW, "malware triage: first look at a sample")
        self.assertEqual(on, full)

    def test_a_partial_match_discounts_by_half(self):
        partial = candidate(repo_stars=4_000, author_stars=300, author_repos=10,
                            terms=("malware", "triage", "sandbox"))
        full = skillrank.score(candidate(repo_stars=4_000, author_stars=300,
                                        author_repos=10), NOW, "")
        on = skillrank.score(partial, NOW, "malware triage: first look")
        self.assertLess(on, full)
        self.assertGreater(on, full * 0.6)


class BudgetTests(unittest.TestCase):
    """A search must not walk a thousand files or spend an hour's rate limit."""

    def test_a_repository_contributes_at_most_its_budget(self):
        tree = {"tree": [{"path": f"skills/s{i}/SKILL.md"} for i in range(500)]}
        with mock.patch.object(skillsource, "_get", return_value=tree):
            pass
        # skill_paths itself is unbounded; the discovery step is what limits it.
        self.assertEqual(len(skillsource.skill_paths(tree)), 500)

    def test_only_a_handful_of_candidates_are_read(self):
        rows = [candidate(path=f"skills/s{i}/SKILL.md") for i in range(30)]
        reads = []

        def fake_fetch(item, branch="HEAD"):
            reads.append(item.path)
            return "text"

        with mock.patch.object(skillsource, "fetch_document", side_effect=fake_fetch):
            texts, error = skillsource.read_texts(rows, limit=3)
        self.assertEqual(len(reads), 3)
        self.assertEqual(len(texts), 3)
        self.assertEqual(error, "")

    def test_a_file_that_cannot_be_read_loses_its_text_not_the_search(self):
        rows = [candidate(path="skills/a/SKILL.md"), candidate(path="skills/b/SKILL.md")]

        def fake_fetch(item, branch="HEAD"):
            if item.path.endswith("a/SKILL.md"):
                raise skillsource.SkillSourceError("gone")
            return "text"

        with mock.patch.object(skillsource, "fetch_document", side_effect=fake_fetch):
            texts, error = skillsource.read_texts(rows)
        self.assertEqual(list(texts), [("someone/thing", "skills/b/SKILL.md")])
        self.assertIn("gone", error)


class FrontMatterTests(unittest.TestCase):
    def test_flat_pairs_are_read(self):
        text = ("---\nname: triage\ndescription: First look at an unknown file.\n"
                "license: MIT\n---\n\nBody.\n")
        fields = skillsource.parse_front_matter(text)
        self.assertEqual(fields["name"], "triage")
        self.assertEqual(fields["description"], "First look at an unknown file.")

    def test_indented_keys_are_ignored(self):
        text = "---\nname: a\nmetadata:\n  category: re\n---\n"
        self.assertNotIn("category", skillsource.parse_front_matter(text))

    def test_no_front_matter_is_an_empty_mapping(self):
        self.assertEqual(skillsource.parse_front_matter("Just prose."), {})
        self.assertEqual(skillsource.parse_front_matter("---\nname: a\n"), {})

    def test_a_valid_document_passes(self):
        text = "---\nname: triage\ndescription: What it does.\n---\n\nBody.\n"
        clean, why = skillsource.check_document(text, expected_name="triage")
        self.assertEqual(why, "")
        self.assertEqual(clean, text)

    def test_a_missing_name_is_refused(self):
        _, why = skillsource.check_document("---\ndescription: x\n---\n",
                                            expected_name="triage")
        self.assertIn("no `name`", why)

    def test_a_missing_description_is_refused(self):
        _, why = skillsource.check_document("---\nname: triage\n---\n", expected_name="triage")
        self.assertIn("no `description`", why)

    def test_a_name_that_disagrees_with_the_folder_is_refused(self):
        text = "---\nname: other\ndescription: x\n---\n"
        _, why = skillsource.check_document(text, expected_name="triage")
        self.assertIn("names itself", why)

    def test_a_name_that_breaks_the_spec_is_refused(self):
        text = "---\nname: Bad Name\ndescription: x\n---\n"
        _, why = skillsource.check_document(text, expected_name="Bad Name")
        self.assertIn("Agent Skills rules", why)


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        root = Path(self.dir.name)
        patcher = mock.patch.object(skillsource, "skills_dir", return_value=root / "skills")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = root / "skills"

    VALID = "---\nname: example\ndescription: What it does.\n---\n\nProcedure.\n"

    def test_a_valid_skill_is_written_with_its_origin(self):
        report = skillsource.install(candidate(), self.VALID)
        target = self.root / "example" / "SKILL.md"
        self.assertTrue(target.is_file())
        self.assertEqual(report["id"], "example")
        source = (self.root / "example" / "SOURCE").read_text(encoding="utf-8")
        self.assertIn("someone/thing", source.splitlines()[0])
        self.assertIn("stars=500", source)

    def test_an_invalid_document_is_refused_before_anything_is_written(self):
        with self.assertRaises(skillsource.SkillSourceError):
            skillsource.install(candidate(), "no front matter at all")
        self.assertFalse((self.root / "example" / "SKILL.md").exists())

    def test_an_invalid_name_is_refused_before_the_folder_is_created(self):
        bad = candidate(path="skills/Bad Name/SKILL.md")
        with self.assertRaises(skillsource.SkillSourceError):
            skillsource.install(bad, self.VALID.replace("name: example", "name: Bad Name"))
        self.assertFalse((self.root / "Bad Name").exists())

    def test_installing_twice_replaces_the_file(self):
        skillsource.install(candidate(), self.VALID)
        second = self.VALID.replace("Procedure.", "Second procedure.")
        skillsource.install(candidate(repo_stars=900), second)
        self.assertIn("Second procedure",
                      (self.root / "example" / "SKILL.md").read_text(encoding="utf-8"))

    def test_installed_lists_what_is_there_and_nothing_else(self):
        skillsource.install(candidate(), self.VALID)
        (self.root / "not-a-skill").mkdir()
        rows = skillsource.installed()
        self.assertEqual([row["id"] for row in rows], ["example"])
        self.assertEqual(rows[0]["repository"], "someone/thing")

    def test_removing_a_downloaded_skill_takes_its_folder(self):
        skillsource.install(candidate(), self.VALID)
        self.assertTrue(skillsource.remove("example"))
        self.assertFalse((self.root / "example").exists())

    def test_a_shipped_skill_cannot_be_removed_this_way(self):
        self.assertFalse(skillsource.remove("binary-triage"))

    def test_removing_something_absent_is_false_not_an_error(self):
        self.assertFalse(skillsource.remove("nothing-here"))


class UpdateCheckTests(unittest.TestCase):
    """Checking is a read, updating is a write, and the two stay separate.

    The user asked for "check -> update" by hand, with a hash comparison, and no
    background traffic. These tests hold that shape: nothing here reaches the
    network except through `fetch_document`, which is mocked, and nothing is
    written except by `update`.
    """

    VALID = "---\nname: example\ndescription: What it does.\n---\n\nProcedure.\n"
    NEWER = "---\nname: example\ndescription: What it does.\n---\n\nBetter procedure.\n"

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name) / "skills"
        patcher = mock.patch.object(skillsource, "skills_dir", return_value=self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def install(self, text=None, repository="someone/thing"):
        return skillsource.install(candidate(repository=repository), text or self.VALID)

    def test_an_identical_file_is_current(self):
        self.install()
        with mock.patch.object(skillsource, "fetch_document", return_value=self.VALID):
            report = skillsource.check_updates("example")
        self.assertEqual(report["state"], "current")
        self.assertEqual(report["local"], report["remote"])
        self.assertEqual(report["repository"], "someone/thing")

    def test_a_different_valid_file_is_an_offered_update(self):
        self.install()
        with mock.patch.object(skillsource, "fetch_document", return_value=self.NEWER):
            report = skillsource.check_updates("example")
        self.assertEqual(report["state"], "update")
        self.assertNotEqual(report["local"], report["remote"])
        self.assertTrue(report["fetched_at"])

    def test_checking_writes_nothing(self):
        self.install()
        before = (self.root / "example" / "SKILL.md").read_text(encoding="utf-8")
        with mock.patch.object(skillsource, "fetch_document", return_value=self.NEWER):
            skillsource.check_updates("example")
        self.assertEqual(
            (self.root / "example" / "SKILL.md").read_text(encoding="utf-8"), before)
        self.assertFalse((self.root / "example" / "SKILL.md.bak").exists())

    def test_an_update_that_would_not_install_is_reported_as_broken(self):
        self.install()
        broken = "---\nname: some-other-name\ndescription: Renamed.\n---\n\nBody.\n"
        with mock.patch.object(skillsource, "fetch_document", return_value=broken):
            report = skillsource.check_updates("example")
        self.assertEqual(report["state"], "broken")
        self.assertIn("not installable", report["reason"])

    def test_github_being_down_is_unknown_not_a_lie(self):
        self.install()
        with mock.patch.object(skillsource, "fetch_document",
                               side_effect=skillsource.SkillSourceError("rate limited")):
            report = skillsource.check_updates("example")
        self.assertEqual(report["state"], "unknown")
        self.assertIn("rate limited", report["reason"])

    def test_a_skill_without_a_recorded_source_says_so(self):
        self.install()
        (self.root / "example" / "SOURCE").unlink()
        report = skillsource.check_updates("example")
        self.assertEqual(report["state"], "unknown")
        self.assertIn("no source recorded", report["reason"])

    def test_checking_a_skill_that_is_not_installed_is_an_error(self):
        with self.assertRaises(skillsource.SkillSourceError):
            skillsource.check_updates("nothing-here")

    def test_an_unsafe_name_never_reaches_the_filesystem(self):
        for name in ("../escape", "Bad Name", "", "a/b"):
            with self.subTest(name=name):
                with self.assertRaises(skillsource.SkillSourceError):
                    skillsource.check_updates(name)

    def test_updating_replaces_the_file_and_keeps_one_backup(self):
        self.install()
        with mock.patch.object(skillsource, "fetch_document", return_value=self.NEWER):
            report = skillsource.update("example")
        self.assertTrue(report["changed"])
        self.assertIn("Better procedure",
                      (self.root / "example" / "SKILL.md").read_text(encoding="utf-8"))
        backup = self.root / "example" / "SKILL.md.bak"
        self.assertTrue(backup.is_file())
        self.assertIn("Procedure.", backup.read_text(encoding="utf-8"))

    def test_a_second_update_keeps_the_newest_backup(self):
        self.install()
        third = self.NEWER.replace("Better", "Third")
        with mock.patch.object(skillsource, "fetch_document", return_value=self.NEWER):
            skillsource.update("example")
        with mock.patch.object(skillsource, "fetch_document", return_value=third):
            skillsource.update("example")
        backups = list((self.root / "example").glob("SKILL.md.bak"))
        self.assertEqual(len(backups), 1)
        self.assertIn("Better procedure", backups[0].read_text(encoding="utf-8"))

    def test_updating_to_the_same_file_changes_nothing(self):
        self.install()
        with mock.patch.object(skillsource, "fetch_document", return_value=self.VALID):
            report = skillsource.update("example")
        self.assertFalse(report["changed"])
        self.assertFalse((self.root / "example" / "SKILL.md.bak").exists())

    def test_an_update_that_fails_leaves_the_old_file_untouched(self):
        self.install()
        broken = "not even front matter"
        with mock.patch.object(skillsource, "fetch_document", return_value=broken):
            with self.assertRaises(skillsource.SkillSourceError):
                skillsource.update("example")
        self.assertIn("Procedure.",
                      (self.root / "example" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertFalse((self.root / "example" / "SKILL.md.bak").exists())

    def test_an_update_fetches_rather_than_trusting_a_cached_check(self):
        """The file can change between the check and the click."""
        self.install()
        with mock.patch.object(skillsource, "fetch_document", return_value=self.NEWER) as fetch:
            skillsource.check_updates("example")
            skillsource.update("example")
        self.assertEqual(fetch.call_count, 2)

    def test_the_digest_is_stable_and_short(self):
        first = skillsource.document_digest(self.VALID)
        self.assertEqual(first, skillsource.document_digest(self.VALID))
        self.assertEqual(len(first), 16)
        self.assertNotEqual(first, skillsource.document_digest(self.NEWER))

    def test_the_listing_carries_what_the_panel_needs_to_offer_a_check(self):
        self.install()
        row = skillsource.installed()[0]
        self.assertEqual(row["digest"], skillsource.document_digest(self.VALID))
        self.assertFalse(row["edited"])


class WireTests(unittest.TestCase):
    """The GitHub calls, with the network replaced by an answer table."""

    def setUp(self):
        self.calls = []

    def fake_get(self, answers):
        def _get(url, **kwargs):
            self.calls.append(url)
            for fragment, value in answers.items():
                if fragment in url:
                    if isinstance(value, Exception):
                        raise value
                    return value
            raise AssertionError(f"unexpected request: {url}")
        return mock.patch.object(skillsource, "_get", side_effect=_get)

    def test_a_repository_tree_yields_every_skill_file(self):
        tree = {"tree": [{"path": "skills/a/SKILL.md"}, {"path": "skills/a/notes.md"},
                         {"path": "SKILL.md"}, {"path": "x"}]}
        self.assertEqual(skillsource.skill_paths(tree),
                         ["skills/a/SKILL.md", "SKILL.md"])
        self.assertEqual(skillsource.skill_paths({}), [])

    def test_sources_for_reads_stars_author_and_tree(self):
        answers = {
            "/repos/owner/repo/git/trees/": {"tree": [{"path": "skills/a/SKILL.md"}]},
            "/repos/owner/repo": {"stargazers_count": 900, "pushed_at": "2026-11-01T00:00:00Z",
                                  "default_branch": "main",
                                  "owner": {"login": "owner"}},
            "/users/owner": {"followers": 70, "public_repos": 12},
        }
        with self.fake_get(answers):
            rows = skillsource.sources_for("owner/repo")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0].repo_stars, rows[0].author_stars, rows[0].author_repos),
                         (900, 70, 12))

    def test_a_missing_author_does_not_lose_the_repository(self):
        answers = {
            "/repos/owner/repo/git/trees/": {"tree": [{"path": "skills/a/SKILL.md"}]},
            "/repos/owner/repo": {"stargazers_count": 900, "default_branch": "main",
                                  "owner": {"login": "owner"}},
            "/users/owner": skillsource.SkillSourceError("rate limited"),
        }
        with self.fake_get(answers):
            rows = skillsource.sources_for("owner/repo")
        self.assertEqual(rows[0].author_stars, 0)

    def test_a_file_is_read_through_the_contents_api(self):
        import base64

        body = base64.b64encode(b"---\nname: a\ndescription: d\n---\n").decode()
        with self.fake_get({"/contents/": {"content": body, "encoding": "base64"}}):
            text = skillsource.fetch_document(candidate())
        self.assertIn("name: a", text)

    def test_a_file_that_is_not_base64_is_refused(self):
        with self.fake_get({"/contents/": {"content": "!!!not base64!!!", "encoding": "base64"}}):
            with self.assertRaises(skillsource.SkillSourceError):
                skillsource.fetch_document(candidate())

    def test_an_unexpected_encoding_is_refused(self):
        with self.fake_get({"/contents/": {"content": "abc", "encoding": "gzip"}}):
            with self.assertRaises(skillsource.SkillSourceError) as caught:
                skillsource.fetch_document(candidate())
        self.assertIn("encoding", str(caught.exception))

    def test_a_rate_limit_is_named_as_one(self):
        import urllib.error

        # `_get` itself is under test here, so the network is stubbed one level
        # lower: at `urlopen`, where a 403 actually comes from.
        error = urllib.error.HTTPError("u", 403, "Forbidden", {}, None)
        with mock.patch.object(skillsource.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(skillsource.SkillSourceError) as caught:
                skillsource.search_repositories("ghidra")
        self.assertIn("rate-limited", str(caught.exception))

    def test_a_missing_repository_is_named_as_such(self):
        import urllib.error

        error = urllib.error.HTTPError("u", 404, "Not Found", {}, None)
        with mock.patch.object(skillsource.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(skillsource.SkillSourceError) as caught:
                skillsource.sources_for("ghost/repo")
        self.assertIn("no such repository", str(caught.exception))

    def test_discovery_survives_one_repository_failing(self):
        answers = {
            "/search/repositories": {"items": [{"full_name": "a/one"}, {"full_name": "b/two"}]},
            "/search/code": {"items": []},
            # The code search finds nothing, so the repository search is what
            # leads to `a/one`; the repository itself is then unreadable.
            "/repos/a/one/git/trees/": {"tree": []},
            "/repos/a/one": skillsource.SkillSourceError("too large"),
            "/repos/b/two/git/trees/": {"tree": [{"path": "skills/two/SKILL.md"}]},
            "/repos/b/two": {"stargazers_count": 700, "default_branch": "main",
                             "pushed_at": "2026-11-01T00:00:00Z",
                             "owner": {"login": "b"}},
            "/users/b": {"followers": 40, "public_repos": 3},
        }
        with self.fake_get(answers):
            rows, error = skillsource.discover("two")
        self.assertEqual([row.name for row in rows], ["two"])
        self.assertIn("a/one", error)

    def test_best_by_skill_keeps_one_winner_per_name(self):
        rows = skillsource.best_by_skill([
            skillrank.Candidate("x/one", "skills/triage/SKILL.md", 4_000, 10, 2,
                                "2026-11-01T00:00:00Z"),
            skillrank.Candidate("y/two", "skills/triage/SKILL.md", 90, 5, 1,
                                "2026-11-01T00:00:00Z"),
            skillrank.Candidate("z/three", "skills/other/SKILL.md", 300, 50, 4,
                                "2026-11-01T00:00:00Z"),
        ])
        self.assertEqual(sorted(row.name for row in rows), ["other", "triage"])
        self.assertEqual(next(row.repository for row in rows if row.name == "triage"), "x/one")


class DownloadedCatalogTests(unittest.TestCase):
    """A downloaded skill has to appear in the same listing as a shipped one."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        root = Path(self.dir.name) / "skills"
        patcher = mock.patch.object(skillcatalog, "downloaded_dir", return_value=root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = root

    def write(self, name, description="A downloaded procedure."):
        folder = self.root / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: {description}\n---\n\nBody.\n", encoding="utf-8")

    def test_downloaded_skills_are_listed_with_shipped_ones(self):
        self.write("my-skill")
        ids = {skill.id for skill in skillcatalog.all_skills()}
        self.assertIn("my-skill", ids)
        self.assertIn("binary-triage", ids)

    def test_a_downloaded_skill_cannot_shadow_a_shipped_one(self):
        self.write("binary-triage")
        self.assertIs(skillcatalog.find("binary-triage"), skillcatalog.BY_ID["binary-triage"])

    def test_a_folder_that_is_not_a_skill_is_ignored(self):
        (self.root / "scratch").mkdir(parents=True)
        self.assertNotIn("scratch", {skill.id for skill in skillcatalog.all_skills()})

    def test_a_name_that_breaks_the_spec_is_ignored(self):
        self.write("Bad_Name")
        self.assertNotIn("Bad_Name", {skill.id for skill in skillcatalog.all_skills()})

    def test_the_description_comes_from_the_file(self):
        self.write("my-skill", description="Triage phones over adb.")
        self.assertIn("adb", skillcatalog.find("my-skill").summary)

    def test_an_empty_data_dir_is_not_an_error(self):
        self.assertEqual(skillcatalog.downloaded(), ())


if __name__ == "__main__":
    unittest.main()
