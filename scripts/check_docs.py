#!/usr/bin/env python3
"""Verify that the English and Russian documentation stay in sync.

English is the canonical language and lives at the normal paths; Russian mirrors
it under ``docs/ru/`` with identical file names. This checker enforces the
things a human review actually misses:

* every English document has a Russian counterpart and vice versa;
* each file carries a language switcher whose target exists;
* both versions have the same number of fenced code blocks (a missing example
  usually means a missing paragraph);
* version strings in the Russian copy match the English one;
* the test count in README/AGENTS matches the number of tests collected;
* every relative Markdown link resolves from the file that contains it.

Usage:
    python3 scripts/check_docs.py          # report and exit non-zero on errors
    python3 scripts/check_docs.py --list   # show the checked pairs
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
try:
    from nerveforge.core.console import configure_console
except ImportError:  # pragma: no cover - src tree missing
    pass
else:
    # This script prints Russian messages; a legacy Windows code page cannot
    # encode them and would fail the check with UnicodeEncodeError.
    configure_console()
RU_DIR = ROOT / "docs" / "ru"

# English document -> Russian counterpart. All are required.
PAIRS: tuple[tuple[str, str], ...] = (
    ("README.md", "docs/ru/README.md"),
    ("SECURITY.md", "docs/ru/SECURITY.md"),
    ("CONTRIBUTING.md", "docs/ru/CONTRIBUTING.md"),
    ("AGENTS.md", "docs/ru/AGENTS.md"),
    ("CHANGELOG.md", "docs/ru/CHANGELOG.md"),
    ("docs/API.md", "docs/ru/API.md"),
    ("docs/ARCHITECTURE.md", "docs/ru/ARCHITECTURE.md"),
    ("docs/DEPLOY.md", "docs/ru/DEPLOY.md"),
    ("docs/DEVELOPMENT.md", "docs/ru/DEVELOPMENT.md"),
    ("docs/PANEL.md", "docs/ru/PANEL.md"),
    ("docs/PUBLIC_UPLOAD.md", "docs/ru/PUBLIC_UPLOAD.md"),
    ("docs/TOOLKIT.md", "docs/ru/TOOLKIT.md"),
    ("docs/REFACTORING_PLAN.md", "docs/ru/REFACTORING_PLAN.md"),
    ("docs/ADR/README.md", "docs/ru/ADR/README.md"),
    ("docs/ADR/0001-loopback-bootstrap.md", "docs/ru/ADR/0001-loopback-bootstrap.md"),
    ("docs/ADR/0002-tunnel-ownership.md", "docs/ru/ADR/0002-tunnel-ownership.md"),
    ("docs/ADR/0003-universal-shells.md", "docs/ru/ADR/0003-universal-shells.md"),
    ("docs/ADR/0004-safe-path.md", "docs/ru/ADR/0004-safe-path.md"),
    ("docs/ADR/0005-public-upload.md", "docs/ru/ADR/0005-public-upload.md"),
    ("docs/ADR/0006-toolkit-safety.md", "docs/ru/ADR/0006-toolkit-safety.md"),
)

SWITCHER_EN = re.compile(r"^\*\*English\*\*\s*·\s*\[Русский\]\(([^)]+)\)", re.MULTILINE)
SWITCHER_RU = re.compile(r"^\[English\]\(([^)]+)\)\s*·\s*\*\*Русский\*\*", re.MULTILINE)
FENCE = re.compile(r"^```", re.MULTILINE)
VERSION = re.compile(r"\b\d+\.\d+\.\d+\b")
TEST_COUNT = re.compile(r"\*\*(\d+) automated unit tests\*\*|\*\*(\d+) автоматических unit-тестов\*\*")


def _fences(text: str) -> int:
    return len(FENCE.findall(text))


def _label(path: Path) -> str:
    """Repository-relative label, or the bare name for files outside it (tests)."""
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return path.name


def _resolve(base: Path, target: str) -> Path:
    return (base.parent / target).resolve()


def check_pair(en_rel: str, ru_rel: str, errors: list[str]) -> None:
    en_path, ru_path = ROOT / en_rel, ROOT / ru_rel
    for path in (en_path, ru_path):
        if not path.exists():
            errors.append(f"отсутствует файл: {path.relative_to(ROOT)}")
    if not (en_path.exists() and ru_path.exists()):
        return

    en_text = en_path.read_text(encoding="utf-8")
    ru_text = ru_path.read_text(encoding="utf-8")

    en_switch = SWITCHER_EN.search(en_text)  # patterns carry re.MULTILINE
    if not en_switch:
        errors.append(f"{en_rel}: нет строки-переключателя «**English** · [Русский](...)»")
    elif not _resolve(en_path, en_switch.group(1)).exists():
        errors.append(f"{en_rel}: переключатель ведёт на несуществующий {en_switch.group(1)}")

    ru_switch = SWITCHER_RU.search(ru_text)  # patterns carry re.MULTILINE
    if not ru_switch:
        errors.append(f"{ru_rel}: нет строки-переключателя «[English](...) · **Русский**»")
    elif not _resolve(ru_path, ru_switch.group(1)).exists():
        errors.append(f"{ru_rel}: переключатель ведёт на несуществующий {ru_switch.group(1)}")

    en_fences, ru_fences = _fences(en_text), _fences(ru_text)
    if en_fences != ru_fences:
        errors.append(f"{en_rel} vs {ru_rel}: разное число блоков кода "
                      f"({en_fences} против {ru_fences})")

    # Versions mentioned in the document must exist in both languages.
    en_versions = set(VERSION.findall(en_text))
    ru_versions = set(VERSION.findall(ru_text))
    only_en = sorted(en_versions - ru_versions)
    if only_en:
        errors.append(f"{ru_rel}: нет версий, упомянутых в английском: {', '.join(only_en)}")

    # A Russian document that is shorter than half of the English one lost content.
    en_lines, ru_lines = len(en_text.splitlines()), len(ru_text.splitlines())
    if en_lines > 20 and ru_lines < en_lines * 0.5:
        errors.append(f"{ru_rel}: подозрительно короче английского "
                      f"({ru_lines} против {en_lines} строк)")


LINK = re.compile(r"\[[^\]]+\]\(([^)#][^)#]*)\)")


def check_links(path: Path, errors: list[str]) -> None:
    """Relative Markdown links must resolve from the file that contains them.

    Moving the Russian README into ``docs/ru/`` silently broke every relative
    link in it; this check makes that class of mistake impossible.
    """
    text = path.read_text(encoding="utf-8")
    for match in LINK.finditer(text):
        target = match.group(1).strip()
        if target.startswith(("http://", "https://", "mailto:", "#")) or target == "…":
            continue
        target = target.split("#")[0].split("?")[0]
        if target and not (path.parent / target).resolve().exists():
            errors.append(f"{_label(path)}: битая ссылка {match.group(1)}")


def check_all_links(errors: list[str]) -> None:
    for path in list(ROOT.glob("*.md")) + list((ROOT / "docs").rglob("*.md")):
        check_links(path, errors)


def check_ru_only(errors: list[str]) -> None:
    """Every file under docs/ru must be paired; nothing may be left behind."""
    known = {ROOT / ru for _en, ru in PAIRS}
    for path in RU_DIR.rglob("*.md"):
        if path.resolve() not in {p.resolve() for p in known}:
            errors.append(f"лишний файл без английской пары: {path.relative_to(ROOT)}")


def check_en_only(errors: list[str]) -> None:
    """Every English document must be listed in PAIRS (a new doc cannot hide)."""
    known = {ROOT / en for en, _ru in PAIRS}
    candidates = [ROOT / "README.md", ROOT / "SECURITY.md", ROOT / "CONTRIBUTING.md",
                  ROOT / "AGENTS.md", ROOT / "CHANGELOG.md"]
    candidates += sorted((ROOT / "docs").rglob("*.md"))
    for path in candidates:
        if RU_DIR in path.parents:
            continue
        if path.resolve() not in {p.resolve() for p in known}:
            errors.append(f"{path.relative_to(ROOT)}: нет русской пары "
                          f"(добавьте её в docs/ru/ и в PAIRS)")


def count_tests() -> int:
    """Count `test_*` methods by parsing the suite statically.

    ``unittest discover --dry-run`` did not exist before Python 3.13, and a
    silent no-op check is worse than no check, so the count is derived from the
    source: every ``def test_*`` inside a ``TestCase`` class.
    """
    total = 0
    for path in (ROOT / "tests").glob("test_*.py"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.match(r"^\s+def test_\w+\(", line):
                total += 1
    return total


def check_test_count(errors: list[str]) -> None:
    """README claims a test count; it must match the suite."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    claimed = {int(a or b) for a, b in TEST_COUNT.findall(readme)}
    if not claimed:
        return
    actual = count_tests()
    if actual not in claimed:
        errors.append(f"README.md: заявлено {sorted(claimed)} тестов, а в tests/ найдено {actual}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Check English/Russian documentation parity")
    parser.add_argument("--list", action="store_true", help="only list the checked pairs")
    parser.add_argument("--no-tests", action="store_true", help="skip collecting the test count")
    args = parser.parse_args(argv)

    if args.list:
        for en, ru in PAIRS:
            print(f"{en}  <->  {ru}")
        return 0

    errors: list[str] = []
    for en, ru in PAIRS:
        check_pair(en, ru, errors)
    check_ru_only(errors)
    check_en_only(errors)
    check_all_links(errors)
    if not args.no_tests:
        check_test_count(errors)

    if errors:
        print(f"Найдено {len(errors)} проблем(ы) в двуязычной документации:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    print(f"Документация согласована: {len(PAIRS)} пар EN/RU")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
