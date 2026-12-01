"""Validated data limits shared by the bridge and the shell runner."""
from __future__ import annotations

MIN_LIMIT_BYTES = 1
#: Ceiling for the operator-tunable limits (command text, output, JSON body).
#: Large file transfer does not go through these: it streams through
#: ``core.upload`` with a per-class check, so this stays where it was.
MAX_LIMIT_BYTES = 64 * 1024 * 1024


def coerce_limit(value, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer number of bytes")
    if not MIN_LIMIT_BYTES <= value <= MAX_LIMIT_BYTES:
        raise ValueError(f"{name} must be between {MIN_LIMIT_BYTES} and {MAX_LIMIT_BYTES} bytes")
    return value


def mb_to_bytes(value, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number of mebibytes")
    return int(value * 1024 * 1024)


class Limits:
    """Immutable-ish snapshot of the three data limits."""

    def __init__(self, max_command: int = 40 * 1024 * 1024,
                 max_output: int = 50 * 1024 * 1024,
                 max_body: int = 64 * 1024 * 1024):
        self.max_command = coerce_limit(max_command, "max_command")
        self.max_output = coerce_limit(max_output, "max_output")
        self.max_body = coerce_limit(max_body, "max_body")

    def update(self, max_command: int | None = None,
               max_output: int | None = None,
               max_body: int | None = None) -> Limits:
        if max_command is not None:
            self.max_command = coerce_limit(max_command, "max_command")
        if max_output is not None:
            self.max_output = coerce_limit(max_output, "max_output")
        if max_body is not None:
            self.max_body = coerce_limit(max_body, "max_body")
        return self

    def to_dict(self) -> dict:
        return {
            "max_command_bytes": self.max_command,
            "max_command_mb": round(self.max_command / (1024 * 1024), 2),
            "max_output_bytes": self.max_output,
            "max_output_mb": round(self.max_output / (1024 * 1024), 2),
            "max_body_bytes": self.max_body,
            "max_body_mb": round(self.max_body / (1024 * 1024), 2),
        }
