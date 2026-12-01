#!/usr/bin/env python3
"""Project-root entry point; makes the src-layout package runnable in place."""
from __future__ import annotations

import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

# Console output is Cyrillic; legacy code pages cannot encode it.
try:
    from nerveforge.core.console import configure_console
except ImportError:  # pragma: no cover - only if the tree is incomplete
    pass
else:
    configure_console()
runpy.run_module("nerveforge", run_name="__main__")
