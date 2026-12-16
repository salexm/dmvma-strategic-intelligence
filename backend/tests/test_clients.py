from __future__ import annotations

import math

import pytest
from pydantic import BaseModel

from dmvma_intel.clients import (
    DataOrigin,
    FakeFirecrawl,
    FakeOpenAI,
    InternalDataBlocked,
    ensure_external_allowed,
)
from dmvma_intel.config import Settings


def test_public_data_is_always_allowed(settings: Settings) -> None:
    ensure_external_allowed(DataOrigin.PUBLIC, settings)


def test_internal_data_is_blocked_by_default(settings: Settings) -> None:
    with pytest.raises(InternalDataBlocked):
        ensure_external_allowed(DataOrigin.INTERNAL, settings)


def test_internal_data_allowed_only_when_explicitly_authorized(clean_env) -> None:
    clean_env.setenv("ALLOW_INTERNAL_TEXT_TO_OPENAI", "true")
    ensure_external_allowed(DataOrigin.INTERNAL, Settings(_env_file=None))


def test_fake_embeddings_are_deterministic_unit_vectors() -> None:
    client = FakeOpenAI(dims=8)
    first = client.embed(["synthetic org text"], model="embed-model").vectors[0]
    second = client.embed(["synthetic org text"], model="embed-model").vectors[0]
    assert first == second
    assert math.isclose(sum(x * x for x in first), 1.0, rel_tol=1e-9)


class _Schema(BaseModel):
    answer: str


def test_fake_parse_returns_schema_instance_and_token_counts() -> None:
    client = FakeOpenAI(parse_handler=lambda user, schema: schema(answer=user.upper()))
    result = client.parse(model="m", system="sys", user="hello", schema=_Schema,
                          max_output_tokens=50)
    assert result.output == _Schema(answer="HELLO")
    assert result.tokens_in > 0 and result.tokens_out > 0


def test_fake_firecrawl_serves_known_pages_and_404s_unknown() -> None:
    fc = FakeFirecrawl({"https://example.org/about": "# About\nSynthetic text."})
    assert fc.scrape("https://example.org/about").status_code == 200
    assert fc.scrape("https://example.org/missing").status_code == 404
    assert fc.calls == [("scrape", "https://example.org/about"),
                        ("scrape", "https://example.org/missing")]
