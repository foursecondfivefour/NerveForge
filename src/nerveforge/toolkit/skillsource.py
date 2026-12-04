"""Finding skill sources on GitHub, and taking one into this machine.

The parts that touch the network, kept apart from the scoring in
:mod:`nerveforge.toolkit.skillrank` so the decision can be tested without it.

Three steps, each of which can say "no" for its own reason:

1. **discover** — ask GitHub for repositories that look like skill collections,
   read their trees for `SKILL.md`, and get the numbers the ranking needs.
2. **rank** — group the leads by skill name and keep the best one per name.
3. **install** — fetch that one file into `<data>/skills/<name>/SKILL.md`, with
   the front matter checked first.

A downloaded skill is *untrusted text an agent will read as instructions*. That
is a different risk from a downloaded binary, but the same kind: it is treated
as data here (bounded size, HTTPS only, name validated, front matter required)
and it is written outside the package directory so a `pip install --upgrade`
cannot overwrite it and an uninstall does not take the operator's skills with it.
"""
from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .. import paths
from ..core.atomic import TEMP_PREFIX, atomic_write, atomic_write_text
from . import skillrank

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
TIMEOUT = 20
MAX_SEARCH_RESULTS = 30
MAX_SKILL_BYTES = 256 * 1024
#: How many repositories are inspected per search. Each one costs two requests
#: (repo + tree), and the unauthenticated API allows 60 an hour.
MAX_INSPECTED = 8
#: How many skills one repository may contribute per search.
MAX_PER_REPOSITORY = 25


class SkillSourceError(RuntimeError):
    """A search or a download failed, with a message a person can act on."""


def _request(url: str, *, accept: str = "application/vnd.github+json") -> urllib.request.Request:
    token = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
    headers = {"Accept": accept, "User-Agent": "NerveForge"}
    if token:
        # Optional and only ever read from the environment: a token raises the
        # rate limits, and is never written to a config file by this module.
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.Request(url, headers=headers)


def _get(url: str, *, accept: str = "application/vnd.github+json") -> dict:
    try:
        with urllib.request.urlopen(_request(url, accept=accept), timeout=TIMEOUT) as answer:  # noqa: S310
            body = answer.read(4 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            raise SkillSourceError(
                "GitHub rate-limited the search; set GITHUB_TOKEN in the bridge's "
                "environment or try again later") from exc
        if exc.code == 404:
            raise SkillSourceError("GitHub has no such repository") from exc
        raise SkillSourceError(f"GitHub answered {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise SkillSourceError(f"no route to GitHub: {exc}") from exc
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise SkillSourceError("GitHub returned something that is not JSON; this is "
                               "usually a rate-limit page for an unauthenticated caller") from exc
    if not isinstance(payload, dict):
        raise SkillSourceError("GitHub returned a non-object")
    return payload


def search_repositories(query: str, *, limit: int = MAX_INSPECTED) -> list[dict]:
    """Repositories that might hold skills, most-starred first.

    GitHub's own ordering is only a starting point: the ranking here does not
    trust it, but the search API caps results and sorts by stars, which is the
    cheapest way to get the interesting end of the list.
    """
    words = " ".join(str(query or "").split())[:150]
    if not words:
        raise SkillSourceError("a search needs at least one word")
    url = (f"{API}/search/repositories?q={urllib.parse.quote(words + ' skill in:readme,topic')}"
           f"&sort=stars&order=desc&per_page={max(1, min(limit * 3, 100))}")
    payload = _get(url)
    items = payload.get("items")
    if not isinstance(items, list):
        raise SkillSourceError("GitHub returned no result list")
    return [item for item in items if isinstance(item, dict)][:MAX_INSPECTED]


def code_search(query: str, *, limit: int = 5) -> list[skillrank.Candidate]:
    """`SKILL.md` files whose text matches the words, as candidates.

    This is the precise half of discovery: GitHub matches the words inside the
    file, so a hit is a skill that actually talks about the topic, rather than a
    repository that mentions it in passing. Each hit costs one code-search call
    in total, but the numbers the ranking needs are only known per repository,
    so at most `limit` repositories are inspected.
    """
    words = " ".join(str(query or "").split())[:150]
    if not words:
        raise SkillSourceError("a search needs at least one word")
    url = (f"{API}/search/code?q={urllib.parse.quote('filename:SKILL.md ' + words)}"
           f"&per_page={max(1, min(limit * 3, 50))}")
    payload = _get(url)
    items = payload.get("items")
    if not isinstance(items, list):
        raise SkillSourceError("GitHub returned no code-search results")

    found: list[skillrank.Candidate] = []
    seen_repositories: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        repository = item.get("repository") if isinstance(item.get("repository"), dict) else {}
        full_name = str(repository.get("full_name") or "")
        path = str(item.get("path") or "")
        if not full_name or not path.endswith("SKILL.md"):
            continue
        if full_name in seen_repositories:
            continue
        seen_repositories.add(full_name)
        if len(seen_repositories) > limit:
            break
        try:
            found.extend(sources_for(full_name, paths=[path]))
        except SkillSourceError:
            # A repository that cannot be read is one lost lead, not a failed
            # search; the panel gets the rest.
            continue
    return found


def skill_paths(tree: dict) -> list[str]:
    """Every `SKILL.md` in a repository tree, as paths inside the repository."""
    entries = tree.get("tree")
    if not isinstance(entries, list):
        return []
    found = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        path = str(entry.get("path") or "")
        if path.endswith("/SKILL.md") or path == "SKILL.md":
            found.append(path)
    return found


def sources_for(repository: str, *, skill: str = "",
                paths: list[str] | None = None) -> list[skillrank.Candidate]:
    """Leads from one repository: its stars, its author, its `SKILL.md` files."""
    repo = _get(f"{API}/repos/{repository}")
    stars = int(repo.get("stargazers_count") or 0)
    pushed = str(repo.get("pushed_at") or "")
    default = str(repo.get("default_branch") or "main")
    owner = repo.get("owner") if isinstance(repo.get("owner"), dict) else {}
    login = str(owner.get("login") or repository.split("/")[0])

    author_stars, author_repos = 0, 0
    try:
        user = _get(f"{API}/users/{login}")
        author_stars = int(user.get("followers") or 0)
        author_repos = int(user.get("public_repos") or 0)
    except SkillSourceError:
        # The author is a nice-to-have; its absence must not lose the repo.
        pass

    if paths is None:
        tree = _get(f"{API}/repos/{repository}/git/trees/{urllib.parse.quote(default)}?recursive=1")
        paths = skill_paths(tree)
    wanted = skill.strip().lower()
    candidates = []
    for path in paths:
        candidate = skillrank.Candidate(repository=repository, path=path,
                                        repo_stars=stars, author_stars=author_stars,
                                        author_repos=author_repos, pushed_at=pushed)
        if wanted and candidate.name.lower() != wanted:
            continue
        candidates.append(candidate)
    return candidates


def discover(query: str, *, skill: str = "",
             limit: int = MAX_INSPECTED) -> tuple[list[skillrank.Candidate], str]:
    """`(ranked candidates, error)`. A partial answer is still an answer.

    One repository failing (deleted, rate-limited mid-walk, a tree too large)
    loses that repository and nothing else; the error accumulates so the panel
    can say what was not looked at.
    """
    errors: list[str] = []
    candidates: list[skillrank.Candidate] = []
    terms = tuple(_topic_terms(query))

    # The precise lead first: files that mention the words. A code-search
    # failure (rate limit, mostly) still leaves the repository search.
    try:
        for candidate in code_search(query, limit=max(2, limit // 2)):
            candidates.append(dataclasses.replace(candidate, origin="code", terms=terms))
    except SkillSourceError as exc:
        errors.append(f"code search: {exc}")

    try:
        repositories = search_repositories(query, limit=limit)
    except SkillSourceError as exc:
        errors.append(f"repository search: {exc}")
        repositories = []
    # The repository search is the imprecise lead: it matches a repository's
    # README, so it drags in "awesome" lists and popular projects that merely
    # mention a word. Only the top of its star-sorted list is inspected, and
    # only if the precise search has not already filled the budget.
    for repo in repositories[:max(0, limit // 2)]:
        full_name = str(repo.get("full_name") or "")
        if not full_name or any(c.repository == full_name for c in candidates):
            # Already covered by the code search, with its exact path.
            continue
        try:
            found = sources_for(full_name, skill=skill)
        except SkillSourceError as exc:
            errors.append(f"{full_name}: {exc}")
            continue
        # A giant collection is hundreds of skills, most of which have nothing
        # to do with the query; when the query has topic words, only files whose
        # name carries one of them are worth reading.
        if terms:
            named = [candidate for candidate in found
                     if any(term in candidate.name.lower() for term in terms)]
            # If no folder is named after the subject, the collection is not
            # organised that way; keep a handful rather than all 1,089 of them.
            found = (named or found)[:MAX_PER_REPOSITORY]
        candidates.extend(dataclasses.replace(candidate, terms=terms) for candidate in found)

    if skill.strip():
        candidates = [c for c in candidates if c.name.lower() == skill.strip().lower()]
    return candidates, "; ".join(errors)


def _topic_terms(query: str) -> list[str]:
    """The subject of a query, per `skillrank.topic_terms`."""
    return list(skillrank.topic_terms(query))


#: How many candidates get their text read for a ranking. Each read is one
#: GitHub call, and the unauthenticated limit is 60 an hour, so this is a
#: deliberate cap: the interesting end of the list, not all of it.
MAX_READS = 8


def read_texts(candidates: list[skillrank.Candidate],
               limit: int = MAX_READS) -> tuple[dict[tuple[str, str], str], str]:
    """`(texts, error)` for the first `limit` candidates.

    Reading is failure-tolerant on purpose: a file that cannot be fetched loses
    its relevance (and so drops in the ranking) without losing the search.
    """
    texts: dict[tuple[str, str], str] = {}
    errors: list[str] = []
    for candidate in candidates[:max(0, limit)]:
        try:
            texts[(candidate.repository, candidate.path)] = fetch_document(candidate)
        except SkillSourceError as exc:
            errors.append(f"{candidate.repository}: {exc}")
    return texts, "; ".join(errors)


def best_by_skill(candidates: list[skillrank.Candidate],
                  texts: dict[tuple[str, str], str] | None = None
                  ) -> list[skillrank.Candidate]:
    """One winner per skill name, plus the others for a person to disagree with.

    Kept as a flat list with the winner first, because "the same skill from four
    places" is exactly the comparison the user asked to be able to see.
    """
    groups: dict[str, list[skillrank.Candidate]] = {}
    for candidate in candidates:
        groups.setdefault(candidate.name.lower(), []).append(candidate)
    winners = []
    for name in groups:
        ordered = skillrank.rank(groups[name], texts=texts)
        if ordered:
            winners.append(ordered[0])
    return skillrank.rank(winners, texts=texts)


# -- install -----------------------------------------------------------------
def skills_dir() -> Path:
    """Where downloaded skills live: outside the package, inside the data dir."""
    return paths.data_dir() / "skills"


def fetch_document(candidate: skillrank.Candidate, *, branch: str = "HEAD") -> str:
    """The `SKILL.md` text of one candidate, bounded and HTTPS-only."""
    # The contents API is the primary route because it is the one that works
    # everywhere: `raw.githubusercontent.com` is blocked on some networks, and
    # an endpoint that fails on a corporate proxy is not a working feature.
    url = (f"{API}/repos/{candidate.repository}/contents/"
           f"{urllib.parse.quote(candidate.path)}")
    payload = _get(url)
    encoded = payload.get("content")
    if not isinstance(encoded, str) or not encoded.strip():
        raise SkillSourceError("GitHub returned no file content")
    if payload.get("encoding") != "base64":
        raise SkillSourceError(f"unexpected encoding {payload.get('encoding')!r}")
    try:
        body = base64.b64decode(encoded, validate=False)
    except (ValueError, TypeError) as exc:
        raise SkillSourceError("the file content is not valid base64") from exc
    if len(body) > MAX_SKILL_BYTES:
        raise SkillSourceError(f"the file is larger than {MAX_SKILL_BYTES // 1024} KB; "
                               "a skill is prose, not a repository")
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SkillSourceError("the file is not UTF-8 text") from exc


def parse_front_matter(text: str) -> dict[str, str]:
    """The flat `key: value` pairs of a `SKILL.md`, without a YAML parser.

    Deliberately flat: the spec requires `name` and `description` and permits a
    few scalars, and a full YAML loader would be a much larger surface for a
    file written by a stranger.
    """
    stripped = text.lstrip()
    if not stripped.startswith("---"):
        return {}
    end = stripped.find("\n---", 3)
    if end < 0:
        return {}
    fields: dict[str, str] = {}
    for line in stripped[3:end].splitlines():
        if not line.strip() or line.lstrip().startswith("#") or line[:1].isspace():
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and value and key not in fields:
            fields[key] = value
    return fields


def check_document(text: str, *, expected_name: str) -> tuple[str, str]:
    """`(clean_text, "")` for a skill worth keeping, else `("", why not)`.

    The two rules that matter are the spec's own: a `name` that matches the
    folder and a `description` that says what the skill is for. A file without
    them would be rejected by every other agent client too.
    """
    from . import skillcatalog

    fields = parse_front_matter(text)
    name = fields.get("name", "")
    if not name:
        return "", "no `name` in the front matter"
    if not skillcatalog.name_is_valid(name):
        return "", f"the name {name!r} breaks the Agent Skills rules"
    if name != expected_name:
        return "", f"the file names itself {name!r}, not {expected_name!r}"
    if not fields.get("description"):
        return "", "no `description` in the front matter"
    return text, ""


def document_digest(text: str) -> str:
    """A short, stable fingerprint of a skill file.

    SHA-256 of the bytes as written, so the same file gives the same answer
    whether it came from GitHub a second ago or from disk a month ago. Sixteen
    hex characters: long enough that two procedures colliding is not something
    to think about, short enough to read out loud.
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _read_origin(folder: Path) -> dict[str, str]:
    source = folder / "SOURCE"
    origin: dict[str, str] = {}
    if not source.is_file():
        return origin
    lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
    # The first two lines are the bare repository and path, written that way so
    # a person can read the file without knowing the format.
    if lines:
        origin["repository"] = lines[0].strip()
    if len(lines) > 1:
        origin["path"] = lines[1].strip()
    for line in lines[2:]:
        key, separator, value = line.partition("=")
        if separator:
            origin[key.strip()] = value.strip()
    return origin


def check_updates(name: str) -> dict:
    """Compare one installed skill with the file it came from. No writes.

    Nothing here changes the machine and nothing here is called on its own: the
    panel asks when a person presses the button. That is deliberate — a bridge
    that reaches GitHub on a timer is a bridge that phones home while the
    operator is asleep, and this one does not.

    The answer is one of four states, and each one says what to do next:

    * ``current`` — the same bytes as upstream; nothing to do;
    * ``update`` — upstream has a different, *valid* file; the panel can offer
      the update, and nothing is replaced until it is accepted;
    * ``broken`` — upstream changed but the new file would not install (a bad
      name, no description); staying on the old version is the right answer,
      and the reason is shown;
    * ``unknown`` — no `SOURCE`, or GitHub could not be reached.

    A file is compared by content, never by a version number: a skill has no
    version, and a commit date says when someone edited, not what changed.
    """
    from . import skillcatalog

    if not skillcatalog.name_is_valid(name):
        raise SkillSourceError(f"{name!r} is not a valid skill name")
    folder = skills_dir() / name
    local_file = folder / "SKILL.md"
    if not local_file.is_file():
        raise SkillSourceError(f"no installed skill named {name}")
    local_text = _read_exact(local_file)
    origin = _read_origin(folder)
    repository, path = origin.get("repository", ""), origin.get("path", "")
    result = {"id": name, "repository": repository, "path": path,
              "state": "unknown", "reason": "", "local": document_digest(local_text),
              "remote": "", "fetched_at": ""}
    if not repository or not path:
        result["reason"] = "no source recorded; reinstall it from the finder to start tracking"
        return result

    candidate = skillrank.Candidate(repository=repository, path=path,
                                    repo_stars=_int(origin.get("stars")),
                                    author_stars=_int(origin.get("author_stars")),
                                    pushed_at=origin.get("pushed_at", ""))
    try:
        remote_text = fetch_document(candidate)
    except SkillSourceError as exc:
        result["reason"] = f"GitHub could not be read: {exc}"
        return result
    result["remote"] = document_digest(remote_text)
    result["fetched_at"] = _now_iso()
    if result["remote"] == result["local"]:
        result["state"] = "current"
        return result

    clean, why = check_document(remote_text, expected_name=name)
    if why:
        result["state"] = "broken"
        result["reason"] = f"the newer file upstream is not installable: {why}"
        return result
    result["state"] = "update"
    result["reason"] = (f"{repository} has a different file now; "
                        "the local copy is unchanged until you update it")
    return result


def update(name: str) -> dict:
    """Replace one installed skill with the current upstream file.

    Fetched and validated again here, not reused from `check_updates`: the file
    on GitHub can change between the check and the click, and a check that
    authorises an update is exactly the kind of permission that is worth
    re-earning.

    The old file is kept as `SKILL.md.bak` — one generation, not a history —
    because a procedure is a thing a person may have edited by hand, and an
    update that silently discards that edit is a small, annoying data loss.
    """
    from . import skillcatalog

    if not skillcatalog.name_is_valid(name):
        raise SkillSourceError(f"{name!r} is not a valid skill name")
    folder = skills_dir() / name
    local_file = folder / "SKILL.md"
    if not local_file.is_file():
        raise SkillSourceError(f"no installed skill named {name}")
    origin = _read_origin(folder)
    repository, path = origin.get("repository", ""), origin.get("path", "")
    if not repository or not path:
        raise SkillSourceError(f"{name} has no recorded source to update from")

    candidate = skillrank.Candidate(repository=repository, path=path,
                                    repo_stars=_int(origin.get("stars")),
                                    author_stars=_int(origin.get("author_stars")),
                                    pushed_at=origin.get("pushed_at", ""))
    remote_text = fetch_document(candidate)
    before = document_digest(_read_exact(local_file))
    after = document_digest(remote_text)
    if before == after:
        return {"ok": True, "id": name, "changed": False,
                "reason": "already up to date", "digest": after}

    # install() validates the name and the front matter and writes atomically.
    backup = folder / "SKILL.md.bak"
    if backup.exists():
        backup.unlink()
    os.replace(local_file, backup)
    try:
        report = install(candidate, remote_text)
    except (SkillSourceError, OSError):
        # A full disk or a permission error is as much a refusal as a bad
        # front matter; only the latter used to put the old file back.
        # Put the working version back: a refused update must leave the skill
        # exactly as it was, not missing.
        os.replace(backup, local_file)
        raise
    return {"ok": True, "id": name, "changed": True, "digest": after,
            "before": before, "repository": repository, "path": path,
            "backup": str(backup), **report}


def _read_exact(path: Path) -> str:
    """The file as stored, line endings included.

    The digest compares this with the bytes GitHub sent. `read_text` turns
    CRLF into LF and `write_text` on Windows turns LF into CRLF, so a skill
    written with Windows line endings (or installed on Windows) never matched
    upstream and was reported as an update on every check.
    """
    return path.read_bytes().decode("utf-8", errors="replace")


def _int(value: str | None) -> int:
    try:
        return int(str(value or "").strip() or 0)
    except ValueError:
        return 0


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def install(candidate: skillrank.Candidate, text: str) -> dict:
    """Write one validated skill under `<data>/skills/<name>/`, atomically.

    A file is staged next to its target and renamed into place, so a failed
    write never leaves half a procedure behind; the previous version, if any, is
    kept as `SKILL.md.bak` for the one time someone wants it back.
    """
    name = candidate.name
    from . import skillcatalog

    if not skillcatalog.name_is_valid(name):
        raise SkillSourceError(f"{name!r} is not a valid skill name")
    if name in skillcatalog.BY_ID:
        # The catalogue never lets a download shadow a shipped skill, so such a
        # file was written, reported as installed, and then never shown — nor
        # removable, because removal refused shipped names.
        raise SkillSourceError(f"{name} is a skill that ships with NerveForge; "
                               "a download cannot replace it")
    clean, why = check_document(text, expected_name=name)
    if why:
        raise SkillSourceError(f"refusing to install {candidate.repository}: {why}")

    target_dir = skills_dir() / name
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "SKILL.md"
    # A reinstall from the finder replaced the file with no copy, although
    # this docstring promised one: a hand-edited procedure was simply lost.
    # (`update` moves the file aside itself, so then there is nothing here.)
    if target.is_file():
        previous = target.read_bytes()
        if previous != clean.encode("utf-8"):
            atomic_write(target_dir / "SKILL.md.bak", previous, mode=0o600)
    # Unique temp names (core.atomic): the fixed `.SKILL.md.tmp` was left
    # behind by a failed write, and two installs of one skill raced on it.
    # SOURCE goes the same way, so a crash cannot leave half an origin record.
    atomic_write(target, clean.encode("utf-8"), mode=0o600)
    atomic_write_text(target_dir / "SOURCE",
                      f"{candidate.repository}\n{candidate.path}\n"
                      f"stars={candidate.repo_stars}\n"
                      f"author_stars={candidate.author_stars}\n"
                      f"pushed_at={candidate.pushed_at}\n"
                      f"score={skillrank.score(candidate)}\n", mode=0o600)
    return {"id": name, "path": str(target), "repository": candidate.repository,
            "source_path": candidate.path, "score": skillrank.score(candidate)}


def installed() -> list[dict]:
    """Skills downloaded here, with the origin recorded at install time."""
    from . import skillcatalog

    root = skills_dir()
    rows = []
    if not root.is_dir():
        return rows
    for folder in sorted(root.iterdir()):
        file = folder / "SKILL.md"
        if not folder.is_dir() or not file.is_file():
            continue
        origin = _read_origin(folder)
        rows.append({"id": folder.name, "path": str(file),
                     # Hidden behind the shipped skill of the same name.
                     "shadowed": folder.name in skillcatalog.BY_ID,
                     "repository": origin.get("repository", ""),
                     "source_path": origin.get("path", ""),
                     "stars": origin.get("stars", ""),
                     "score": origin.get("score", ""),
                     "pushed_at": origin.get("pushed_at", ""),
                     "digest": document_digest(_read_exact(file)),
                     "edited": (folder / "SKILL.md.bak").is_file()})
    return rows


def remove(name: str) -> bool:
    """Delete a downloaded skill. Packaged skills are not removable here."""
    from . import skillcatalog

    # The route takes the last path segment as-is; on Windows a segment made of
    # `..` and backslashes is several path components, and this deletes by name.
    # A shipped name is allowed: this only ever touches the data directory, and
    # a folder there with a shipped name is a leftover nothing else can remove.
    if not skillcatalog.name_is_valid(name):
        return False
    folder = skills_dir() / name
    file = folder / "SKILL.md"
    if not file.is_file():
        return False
    file.unlink()
    for leftover in folder.iterdir():
        # Ours only: the origin record, the backup, and temp files a failed
        # write left (the old fixed `.SKILL.md.tmp`, `core.atomic`'s prefix).
        # Anything else was put there by someone else and keeps the folder.
        if leftover.is_file() and (leftover.name in ("SOURCE", "SKILL.md.bak", ".SKILL.md.tmp")
                                   or leftover.name.startswith(TEMP_PREFIX)):
            leftover.unlink()
    try:
        folder.rmdir()
    except OSError:
        pass
    return True
