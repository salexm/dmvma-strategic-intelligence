from __future__ import annotations

import io
import json
import logging

from dmvma_intel.log import REDACTED, JsonFormatter, RedactingFilter, redact

KNOWN = "my-very-secret-value-123"


def test_redacts_known_secret_values() -> None:
    assert redact(f"key={KNOWN}", [KNOWN]) == f"key={REDACTED}"


def test_redacts_secret_patterns_even_when_unknown() -> None:
    samples = [
        "sk-abcdefghijklmnopqrstuvwxyz123456",
        "fc-abcdefghijklmnopqrstuvwx",
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.signature",
    ]
    for sample in samples:
        out = redact(f"value {sample} end")
        assert REDACTED in out
        assert sample.split()[-1] not in out


def test_redacts_password_in_database_url() -> None:
    out = redact("connecting to postgresql://user:hunter2@db.example.com:5432/app")
    assert "hunter2" not in out
    assert "db.example.com" in out  # host stays visible for debugging


def _capture_logger() -> tuple[logging.Logger, io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RedactingFilter([KNOWN]))
    logger = logging.getLogger("test.redaction")
    logger.handlers[:] = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)
    return logger, stream


def test_filter_redacts_messages_args_and_exceptions() -> None:
    logger, stream = _capture_logger()
    logger.info("calling api with %s", KNOWN)
    try:
        raise ValueError(f"request failed for key {KNOWN}")
    except ValueError:
        logger.exception("boom")

    output = stream.getvalue()
    assert KNOWN not in output
    lines = [json.loads(line) for line in output.strip().splitlines()]
    assert lines[0]["msg"] == f"calling api with {REDACTED}"
    assert "ValueError" in lines[1]["msg"]
