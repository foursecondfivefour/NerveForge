"""Which of several GitHub sources for one skill is the one to take.

The question is not "which repository has the most stars". It is "which of
these would I trust to hold a procedure my agent will read and follow" — and
that answer depends on three things that pull in different directions:

* **the repository's stars** — how many people found this particular thing
  worth a look;
* **the author's standing** — whether the person or organisation behind it has
  a record, not just one lucky repository;
* **freshness** — whether anyone still looks after it.

The user was explicit about the awkward case: *"sometimes there is an exception
when the author has few stars but the repository has many — that happens
often"*. That is the important one and it must not be a tie-breaker. A
first-time account that published one skill everyone uses (a vendor shipping
its own tool, a conference talk that went around) is a completely normal shape
in this ecosystem, and a rule that prefers authors over repositories would
throw it away. So the author term is **additive with a floor**: it lifts a
source that already has a real repository, and cannot rescue one that does not.

Everything here is pure: numbers in, a verdict out. The network lives in
:mod:`nerveforge.toolkit.skillsource`, which is only ever asked about sources
that pass this filter first.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone

#: A repository under this many stars is not "proven" however famous its author
#: is. A prolific account with a brand-new repository is a real pattern (and
#: sometimes a compromised account), and stars are the only evidence that
#: anyone other than the author has looked at it.
REPO_FLOOR = 100

#: Stars for the author term are squashed: the difference between 100 and 1,000
#: followers matters, the difference between 100,000 and 1,000,000 does not.
#: `log10(1 + stars)` puts 100 at 2.0 and 100,000 at 5.0.
AUTHOR_WEIGHT = 4.0
REPO_WEIGHT = 6.0
FRESH_WEIGHT = 3.0

#: Days after which a source is not "fresh". A skill is prose checked into git;
#: a year between commits means the tool it describes has moved on.
FRESH_DAYS = 400
STALE_DAYS = 730

#: How many times two dates that are days apart in the same week are worth.
_MAX_AGE_DAYS = 2000


#: The word a query has to contain before it is treated as a topic query at all.
#: Below this, the words are too generic to say whether a match is on topic.
MIN_TOPIC_TERMS = 1


@dataclass(frozen=True)
class Candidate:
    """One place a skill could be taken from."""

    repository: str                 # "owner/repo"
    path: str                       # "skills/<name>/SKILL.md" inside it
    repo_stars: int = 0
    author_stars: int = 0           # the owner's followers; the closest thing
    author_repos: int = 0           # how much else they have published
    pushed_at: str = ""             # ISO-8601 from the repository
    origin: str = "registry"        # where the lead came from
    #: The words the search was for. Stars say a source is good; this says it
    #: is on topic, and a famous repository that merely contains a hundred
    #: thousand files is good *and* irrelevant.
    terms: tuple[str, ...] = ()
    #: Why this candidate is not offered, if it is not.
    refused: str = ""

    @property
    def author(self) -> str:
        return self.repository.split("/", 1)[0]

    @property
    def name(self) -> str:
        """The skill name, from the folder that holds `SKILL.md`."""
        parts = self.path.split("/")
        return parts[-2] if len(parts) >= 2 else parts[0]


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def author_score(author_stars: int, author_repos: int) -> float:
    """0..1 for the account behind a repository.

    Followers are the closest thing GitHub has to "how much the community
    trusts this account", and the number of repositories barely matters — one
    good repository by an otherwise quiet account is normal (see the module
    docstring). `author_repos` only breaks near-ties: an account with a single
    public repository has less behind it than one with forty.
    """
    if author_stars <= 0:
        return 0.0
    stars = _clamp(math.log10(1 + author_stars) / 4.0, 0.0, 1.0)   # 10k followers ≈ 1.0
    breadth = _clamp(math.log10(1 + max(0, author_repos)) / 2.0, 0.0, 1.0)
    return stars * (0.7 + 0.3 * breadth)


def repo_score(repo_stars: int, author_stars: int = 0) -> float:
    """0..1 for the repository itself: 50 stars is a floor, 20k is a ceiling."""
    if repo_stars < REPO_FLOOR:
        return 0.0
    # A square root, not a log: a repository's next thousand stars are worth
    # less than its first hundred, but a log made 300 and 4,000 almost the same
    # answer, which is not how anyone reads a star count. The yardstick adapts
    # to the author: 4,000 stars is huge for an account nobody has heard of and
    # modest for the one that wrote the protocol, so a quiet author's
    # repository reaches its ceiling sooner rather than being taxed for it.
    # A repository 25 times the author's following has clearly outgrown any
    # personal reputation: for that one, 2k stars is already a lot.
    ceiling = max(2_000, min(100_000, max(0, author_stars) * 10))
    spread = max(0.0, repo_stars - REPO_FLOOR) / float(ceiling)
    return _clamp(0.2 + 0.8 * min(1.0, math.sqrt(min(1.0, spread))), 0.0, 1.0)


def days_old(pushed_at: str, now: datetime | None = None) -> int | None:
    """Whole days between `pushed_at` and now, or `None` if it is unreadable."""
    if not pushed_at:
        return None
    text = pushed_at.strip().replace("Z", "+00:00")
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return max(0, int((now - stamp).total_seconds() // 86400))


def fresh_score(pushed_at: str, now: datetime | None = None) -> float:
    """1.0 for something pushed this week, falling to 0 past :data:`STALE_DAYS`.

    An unreadable date scores as "old but not dead" (0.3) rather than zero: a
    source with no date is not evidence of neglect, only of missing evidence.
    """
    age = days_old(pushed_at, now)
    if age is None:
        return 0.3
    if age <= 7:
        return 1.0
    if age >= STALE_DAYS:
        return 0.0
    # Linear between "a week old" and "two years old".
    return _clamp(1.0 - (age - 7) / (STALE_DAYS - 7), 0.0, 1.0)


def concentration_penalty(repo_stars: int, author_stars: int) -> float:
    """How much of a repository's fame is really the author's, 0..0.6.

    A repository with half a million stars is not evidence about *this skill*:
    it is evidence that the project as a whole is famous, and every one of its
    hundred skills inherits the same number. When the repository's stars dwarf
    the author's following, the repository is the famous thing and the skill is
    a passenger — so the repository term is damped rather than trusted whole.
    The floor in :func:`repo_score` still applies, so this can never lift a
    repository that has too few stars; it only stops a giant from flattening
    every comparison into a pile of 100s.
    """
    if repo_stars <= 0:
        return 0.0
    # The penalty is about a repository being famous *as a project*, not about
    # its author being quiet. A quiet author with a well-known repository is the
    # case the user called out as normal, and it must not be taxed as if the
    # stars were unearned — so the ramp only starts once the repository has
    # outgrown what any personal reputation could explain (20x the following,
    # and never before 10k stars), and it tops out at a third.
    if repo_stars < 10_000:
        return 0.0
    ratio = repo_stars / max(1, author_stars)
    if ratio <= 20:
        return 0.0
    return _clamp(0.33 * math.log10(ratio / 20) / 2.0, 0.0, 0.33)


def _words(text: str) -> set[str]:
    """Lowercase alphanumeric words, which is all this needs to be."""
    out, current = set(), []
    for char in text.lower():
        if char.isalnum():
            current.append(char)
        elif current:
            out.add("".join(current))
            current = []
    if current:
        out.add("".join(current))
    return out


#: Words that appear in half the corpus and so cannot distinguish one skill
#: from another. Dropped from a query before relevance is judged.
TOPIC_NOISE = frozenset({"skill", "skills", "agent", "agents", "mcp", "claude",
                         "code", "for", "the", "and", "with", "using", "a", "an",
                         "to", "of", "in", "on", "use", "used", "this", "that"})


def topic_terms(query: str) -> tuple[str, ...]:
    """The subject of a query: its words minus the ones every skill shares."""
    return tuple(sorted(word for word in _words(query) - TOPIC_NOISE if len(word) > 2))


def _matches(term: str, word: str) -> bool:
    """`id` matches `ida`; `mal` does not match `malware` either.

    A short query word is treated as an abbreviation and matches a word that
    starts with it, but only if at least two thirds of that word is the query:
    this keeps "ida" and "adb" (short, real names) while refusing "mal" as a
    stand-in for every word beginning with it.
    """
    if term == word:
        return True
    return bool(word.startswith(term) and len(term) * 3 >= len(word) * 2)


def relevance(candidate: Candidate, text: str) -> float:
    """0..1 for "does this skill talk about what was asked for".

    `text` is the skill file's own front matter and first screenful, which is
    the only honest evidence available: a repository's name and description say
    what the collection is about, not what this particular procedure is for.
    A single generic word ("skill", "android") is not enough on its own; the
    caller decides how many terms to require by what it puts in `terms`.
    """
    terms = [term for term in candidate.terms if len(term) > 2]
    if not terms:
        return 1.0
    haystack = _words(candidate.name + " " + text[:4000])
    hits = sum(1 for term in terms if any(_matches(term, word) for word in haystack))
    # One hit is enough to be on topic, but more hits mean more of the query is
    # actually addressed, so the score keeps climbing.
    if hits == 0:
        return 0.0
    return min(1.0, 0.5 + 0.5 * hits / len(terms))


def score(candidate: Candidate, now: datetime | None = None,
          text: str = "") -> float:
    """The composite 0..100 score. Higher is a better source for one skill."""
    repo = repo_score(candidate.repo_stars, candidate.author_stars)
    if repo == 0.0:
        # The floor is absolute: a repository with almost no stars is not
        # rescued by its author. This is the one rule the user named directly.
        return 0.0
    author = author_score(candidate.author_stars, candidate.author_repos)
    fresh = fresh_score(candidate.pushed_at, now)
    damped = repo * (1.0 - concentration_penalty(candidate.repo_stars,
                                                 candidate.author_stars))
    total = (REPO_WEIGHT * damped + AUTHOR_WEIGHT * author + FRESH_WEIGHT * fresh)
    quality = 100.0 * total / (REPO_WEIGHT + AUTHOR_WEIGHT + FRESH_WEIGHT)
    if candidate.terms:
        # A source with no relation to the query is not a worse answer, it is
        # not an answer: an off-topic skill at 97/100 is exactly what made the
        # first live run useless.
        on_topic = relevance(candidate, text)
        if on_topic == 0.0:
            return 0.0
        quality *= on_topic
    return round(quality, 1)


def rank(candidates: list[Candidate], now: datetime | None = None,
         texts: dict[tuple[str, str], str] | None = None) -> list[Candidate]:
    """Best first, refusals last, ties broken by name so a run is repeatable.

    `texts` maps `(repository, path)` to the skill file, and is only needed when
    the query was specific enough to be a topic: without it relevance cannot be
    judged and the ranking falls back to reputation alone.
    """
    texts = texts or {}

    def key(item: Candidate):
        return (bool(item.refused), -score(item, now, texts.get((item.repository, item.path), "")),
                item.repository.lower(), item.path)

    return sorted(candidates, key=key)


def explain(candidate: Candidate, now: datetime | None = None) -> str:
    """One line a person can disagree with, which is the point of showing it."""
    if candidate.refused:
        return candidate.refused
    age = days_old(candidate.pushed_at, now)
    age_text = ("today" if age == 0 else "1 day ago" if age == 1
                else f"{age} days ago" if age is not None else "date unknown")
    damped = concentration_penalty(candidate.repo_stars, candidate.author_stars)
    caveat = (f" (the repository's fame is mostly its own: −{round(damped * 100)}%)"
              if round(damped * 100) >= 1 else "")
    line = (f"{score(candidate, now):.1f}/100 — {candidate.repo_stars} stars in the "
            f"repository{caveat}, {candidate.author_stars} for the author, "
            f"last push {age_text}")
    if candidate.terms and not relevance(candidate, ""):
        # The text is looked at by the caller; this only says why a famous
        # repository can still be offered at zero.
        line += ". Scored zero: nothing in the file is about the query."
    return line


def same_skill(a: Candidate, b: Candidate) -> bool:
    """Whether two candidates would fill the same slot on this machine."""
    return (a.name.lower() == b.name.lower()) or (a.repository.lower() == b.repository.lower()
                                                  and a.path == b.path)
