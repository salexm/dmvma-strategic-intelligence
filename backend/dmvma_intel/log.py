"""Structured (JSON-lines) logging with secret redaction.

Redaction happens in a ``logging.Filter`` so it applies to every handler, including
messages built from exception text or third-party libraries.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable

REDACTED = "[REDACTED]"

# Generic patterns for credentials that might appear even if not known in advance.
_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),                 # OpenAI-style keys
    re.compile(r"fc-[A-Za-z0-9]{16,}"),                     # Firecrawl-style keys
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{16,}"),       # Authorization headers / JWTs
    re.compile(r"(?<=://)([^:/@\s]+):([^@\s]+)(?=@)"),      # user:password@ in URLs
]


def redact(text: str, known_secrets: Iterable[str] = ()) -> str:
    for secret in known_secrets:
        if secret:
            text = text.replace(secret, REDACTED)
    for pattern in _PATTERNS:
        text = pattern.sub(REDACTED, text)
    return text


class RedactingFilter(logging.Filter):
    def __init__(self, known_secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets = [s for s in known_secrets if s]

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if record.exc_info and record.exc_info[1] is not None:
            message = f"{message} | {type(record.exc_info[1]).__name__}: {record.exc_info[1]}"
            record.exc_info = None  # tracebacks can contain locals; keep only the summary
        record.msg = redact(message, self._secrets)
        record.args = None
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        extra = getattr(record, "data", None)
        if isinstance(extra, dict):
            payload["data"] = extra
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO", known_secrets: Iterable[str] = ()) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RedactingFilter(known_secrets))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
