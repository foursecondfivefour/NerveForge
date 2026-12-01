"""Configuration subsystem: systemd/autostart reads, edits and monitoring."""

from .monitor import ConfigMonitor

__all__ = ["ConfigMonitor"]
