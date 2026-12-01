"""Minimal structured logging on top of the standard library."""
from __future__ import annotations

import json
import logging
import sys
import time

_LOGGER_NAMESPACE = "nerveforge"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "time": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(record.created)),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def get_logger(name: str) -> logging.Logger:
    """One JSON line per record on stderr, configured on first use.

    ``setup_logging`` used to exist for callers that wanted a different level,
    but nothing called it, so a logger obtained here arrived with no handler and
    no level of its own.
    """
    logger = logging.getLogger(_LOGGER_NAMESPACE)
    if not logger.handlers:
        logger.setLevel(logging.INFO)
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
    return logging.getLogger(f"{_LOGGER_NAMESPACE}.{name}")
