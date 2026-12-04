#!/usr/bin/env python3
"""Synchronize the NerveForge version across every artifact.

Usage:
    python3 scripts/bump_version.py 8.0.0
    python3 scripts/bump_version.py 8.0.0 --check   # verify, change nothing

Artifacts that carry the version:

* ``src/nerveforge/_version.py`` — single source of truth (read at runtime);
* ``VERSION`` — the release marker the updater compares against, and the
  version the installer prints;
* ``pyproject.toml`` — dynamic version, no literal to bump;
* the ``Server`` header (built from ``__version__``), no literal;
* the README and ``SECURITY.md`` headings — in English and in the Russian
  mirror under ``docs/ru/``.
* ``nf_version`` — the release tag (``v`` + version) the Ansible role clones,
  its inventory example and the copy in ``docs/DEPLOY.md`` (both languages).

``CHANGELOG.md`` is deliberately untouched: release notes are written by a
human (or an agent) who knows what changed.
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
VERSION_RE = re.compile(r"\d+\.\d+\.\d+")

# (path, pattern, replacement, extract) — every entry must match exactly once.
TARGETS: tuple[tuple[str, str, str, str], ...] = (
    ("src/nerveforge/_version.py", r'__version__ = "[^"]+"', '__version__ = "{version}"',
     r'__version__ = "([^"]+)"'),
    ("README.md", r"^# NerveForge [0-9]+\.[0-9]+\.[0-9]+", "# NerveForge {version}",
     r"^# NerveForge ([0-9]+\.\d+\.\d+)"),
    ("SECURITY.md", r"^# Security policy — NerveForge [0-9]+\.[0-9]+\.[0-9]+",
     "# Security policy — NerveForge {version}",
     r"^# Security policy — NerveForge ([0-9]+\.\d+\.\d+)"),
    ("docs/ru/README.md", r"^# NerveForge [0-9]+\.[0-9]+\.[0-9]+", "# NerveForge {version}",
     r"^# NerveForge ([0-9]+\.\d+\.\d+)"),
    ("docs/ru/SECURITY.md", r"^# Security policy — NerveForge [0-9]+\.[0-9]+\.[0-9]+",
     "# Security policy — NerveForge {version}",
     r"^# Security policy — NerveForge ([0-9]+\.\d+\.\d+)"),
    # The tag Ansible's source mode clones. It was left at the previous release
    # because nothing bumped it, so a fresh deploy installed an older bridge
    # than the docs next to it described. Release tags are `v` + the version.
    ("ansible/roles/nerveforge/defaults/main.yml", r'^nf_version: "v[0-9]+\.[0-9]+\.[0-9]+"',
     'nf_version: "v{version}"', r'^nf_version: "v(\d+\.\d+\.\d+)"'),
    ("ansible/inventory.example.ini", r"^# nf_version=v[0-9]+\.[0-9]+\.[0-9]+",
     "# nf_version=v{version}", r"^# nf_version=v(\d+\.\d+\.\d+)"),
    ("docs/DEPLOY.md", r'^nf_version: "v[0-9]+\.[0-9]+\.[0-9]+"',
     'nf_version: "v{version}"', r'^nf_version: "v(\d+\.\d+\.\d+)"'),
    ("docs/ru/DEPLOY.md", r'^nf_version: "v[0-9]+\.[0-9]+\.[0-9]+"',
     'nf_version: "v{version}"', r'^nf_version: "v(\d+\.\d+\.\d+)"'),
)


def read_source_version() -> str:
    match = re.search(r'__version__ = "([^"]+)"', (ROOT / "src/nerveforge/_version.py").read_text(encoding="utf-8"))
    if not match:
        raise SystemExit("src/nerveforge/_version.py: __version__ not found")
    return match.group(1)


def _sub_once(path: Path, pattern: str, replacement: str, *, write: bool) -> bool:
    text = path.read_text(encoding="utf-8")
    updated, count = re.subn(pattern, replacement, text, count=1, flags=re.MULTILINE)
    if count != 1:
        raise SystemExit(f"{path.relative_to(ROOT)}: pattern {pattern!r} matched {count} times")
    if write and updated != text:
        path.write_text(updated, encoding="utf-8")
    return updated != text


def current_versions() -> dict[str, str]:
    """Report the version each artifact currently claims."""
    found: dict[str, str] = {"VERSION": (ROOT / "VERSION").read_text(encoding="utf-8").strip()}
    for rel, _pattern, _replacement, extract in TARGETS:
        text = (ROOT / rel).read_text(encoding="utf-8")
        match = re.search(extract, text, flags=re.MULTILINE)
        found[rel] = match.group(1) if match else "(не найдено)"
    return found


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Bump NerveForge version")
    parser.add_argument("version", nargs="?", help="new version, for example 8.0.0; "
                                                 "omit together with --check to compare VERSION with the artifacts")
    parser.add_argument("--check", action="store_true",
                        help="only verify that every artifact agrees (no changes)")
    args = parser.parse_args(argv)
    version = args.version or (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    if not args.check and args.version is None:
        parser.error("укажите версию или используйте --check")
    if not VERSION_RE.fullmatch(version):
        raise SystemExit(f"invalid version: {version!r} (expected MAJOR.MINOR.PATCH)")

    if args.check:
        found = current_versions()
        stale = {path: value for path, value in found.items() if value != version}
        for path, value in found.items():
            mark = "ok" if value == version else "ОТСТАЁТ"
            print(f"{mark:8} {path}: {value}")
        if stale:
            print(f"\nВерсия {version} указана не везде. Запустите: "
                  f"python3 scripts/bump_version.py {version}", file=sys.stderr)
            return 1
        return 0

    for rel, pattern, replacement, _extract in TARGETS:
        _sub_once(ROOT / rel, pattern, replacement.format(version=version), write=True)
    (ROOT / "VERSION").write_text(version + "\n", encoding="utf-8")

    print(f"Версия обновлена до {version}: VERSION, _version.py, README.md, SECURITY.md, "
          f"их русские копии в docs/ru/ и nf_version (Ansible, DEPLOY.md)")
    print("pyproject.toml и заголовок Server берут версию из _version.py — правок не требуют.")
    print("Напоминание: добавьте раздел в CHANGELOG.md и проверьте docs/.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
