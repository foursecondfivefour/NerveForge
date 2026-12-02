#!/usr/bin/env python3
"""Start NerveForge from a checkout. Kept for older instructions and shortcuts.

`./nerveforge` is the same thing with the installer one word away. This file
exists because a shortcut, a README from an earlier version or a cron job may
still name `run.py`, and a rename should not break them.
"""
from __future__ import annotations

import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

try:
    from nerveforge.core.console import configure_console
except ImportError:  # pragma: no cover - only if the tree is incomplete
    pass
else:
    configure_console()

if __name__ == "__main__":
    runpy.run_module("nerveforge", run_name="__main__")
