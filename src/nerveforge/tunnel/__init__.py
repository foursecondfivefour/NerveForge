"""Outbound tunnel management for the NerveForge receiver.

Public surface kept stable for callers (``nerveforge.tunnel:main`` is the
console script and ``python -m nerveforge`` entry point):

* :class:`TunnelManager` — one active provider, switching, status file;
* :class:`CloudflaredProvider` / :class:`TailscaleProvider` — providers;
* ``main`` / ``parse_args`` — CLI used by ``python -m nerveforge``.
"""
from __future__ import annotations

from .cli import EXIT_FAILURE, EXIT_INTERRUPTED, EXIT_OK, EXIT_USAGE, confirm_elevated_run, is_elevated, main, parse_args
from .manager import MODES, SWITCHABLE, TunnelManager, choose_mode
from .providers import (
    CloudflaredProvider,
    ProviderError,
    TailscaleProvider,
    tailscale_binary,
    tailscale_funnel_url,
    tailscale_self,
)

__all__ = [
    "EXIT_OK", "EXIT_FAILURE", "EXIT_USAGE", "EXIT_INTERRUPTED",
    "MODES", "SWITCHABLE", "TunnelManager", "choose_mode",
    "CloudflaredProvider", "TailscaleProvider", "ProviderError",
    "tailscale_binary", "tailscale_self", "tailscale_funnel_url",
    "is_elevated", "confirm_elevated_run", "parse_args", "main",
]
