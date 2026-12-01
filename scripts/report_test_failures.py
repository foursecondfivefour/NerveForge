#!/usr/bin/env python3
"""Turn unittest output into GitHub annotations so failures are visible.

CI logs are not always reachable (the log blob host may be blocked for a
reviewer or a tool), but job annotations always are. Without this the only
signal was "Process completed with exit code 1" and a file:line that pointed at
the failing test's module rather than at what broke.

Usage::

    python -m unittest discover -s tests -v > unit-tests.log 2>&1 || true
    python scripts/report_test_failures.py unit-tests.log
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

PATTERN = re.compile(r"^(FAIL|ERROR): (\S+) \(([^)]+)\)", re.M)


def main(argv: list[str]) -> int:
    log = Path(argv[1] if len(argv) > 1 else "unit-tests.log")
    if not log.exists():
        print(f"::error::{log} is missing; the test step did not start")
        return 1
    text = log.read_text(encoding="utf-8", errors="replace")
    hits = PATTERN.findall(text)
    for kind, name, dotted in hits:
        module = dotted.split(".")[0]
        print(f"::error file=tests/{module}.py,title={kind}: {name}::{dotted}")
    if not hits:
        summary = [line for line in text.splitlines() if line.startswith(("Ran ", "FAILED"))]
        detail = "; ".join(summary) or "no FAIL/ERROR lines and no summary"
        print(f"::error title=Unit tests::suite failed without FAIL/ERROR lines ({detail})")
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
