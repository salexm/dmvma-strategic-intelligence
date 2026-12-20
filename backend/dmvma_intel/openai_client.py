"""OpenAI embeddings client over plain HTTP (``POST /v1/embeddings``).

Verified against developers.openai.com on 2026-12-20: ``text-embedding-3-small`` is current
($0.02 per 1M input tokens, 1536 dimensions, ≤8192 tokens per input, ≤2048 inputs and
≤300,000 tokens per request). Response: ``data[].embedding``, ``data[].index``,
``usage.prompt_tokens``.

Error handling: 429 is retryable *only* for rate limiting. Billing/quota 429s
(``insufficient_quota`` type or a spend/credit code) are fatal — retrying cannot fix them.
Error responses are not billed; client timeouts keep the conservative estimate.

This client never decides *what* may be sent: callers must pass the external-processing
gate (``clients.ensure_external_allowed``) first. ``parse`` arrives in Phase 4.
"""

from __future__ import annotations

import threading
from typing import Any

import httpx
from pydantic import BaseModel, SecretStr

from dmvma_intel.budget import OPENAI_CALLS
from dmvma_intel.clients import Embeddings, Parsed
from dmvma_intel.retry import ProviderError, parse_retry_after
from dmvma_intel.tls import ssl_context

BASE_URL = "https://api.openai.com/v1"
RETRYABLE_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
FATAL_STATUSES = frozenset({401, 403})
QUOTA_CODES = frozenset({
    "insufficient_quota", "credit_balance_exhausted", "organization_spend_limit_exceeded",
    "project_spend_limit_exceeded", "api_key_spend_limit_exceeded",
    "organization_usage_limit_exceeded", "billing_hard_limit_reached",
})


class OpenAIClient:
    def __init__(
        self,
        api_key: SecretStr,
        *,
        timeout_seconds: float,
        max_concurrency: int = 2,
        transport: httpx.BaseTransport | None = None,
        base_url: str = BASE_URL,
    ) -> None:
        if not api_key.get_secret_value():
            raise ValueError("OPENAI_API_KEY is empty")
        self._slots = threading.BoundedSemaphore(max_concurrency)
        self._http = httpx.Client(
            base_url=base_url,
            timeout=httpx.Timeout(timeout_seconds, connect=10),
            headers={"Authorization": f"Bearer {api_key.get_secret_value()}"},
            transport=transport,
            verify=ssl_context(),
        )

    def close(self) -> None:
        self._http.close()

    def embed(self, texts: list[str], model: str) -> Embeddings:
        if not texts or any(not t.strip() for t in texts):
            raise ValueError("embedding inputs must be non-empty strings")
        with self._slots:
            try:
                response = self._http.post("/embeddings", json={
                    "model": model, "input": texts, "encoding_format": "float"})
            except httpx.TimeoutException as exc:
                raise ProviderError("timeout calling OpenAI embeddings", code="timeout",
                                    retryable=True) from exc
            except httpx.TransportError as exc:
                raise ProviderError("network error calling OpenAI embeddings",
                                    code="network", retryable=True) from exc
        payload = _parse(response)
        data = payload.get("data")
        if not isinstance(data, list) or len(data) != len(texts):
            raise ProviderError("embeddings response size mismatch", code="bad_response")
        ordered = sorted(data, key=lambda d: d.get("index", 0))
        vectors = [[float(x) for x in d["embedding"]] for d in ordered]
        if len({len(v) for v in vectors}) != 1:
            raise ProviderError("embeddings with inconsistent dimensions", code="bad_response")
        usage = payload.get("usage") or {}
        return Embeddings(vectors=vectors, tokens_in=int(usage.get("prompt_tokens") or 0))

    def parse[T: BaseModel](
        self, *, model: str, system: str, user: str, schema: type[T], max_output_tokens: int
    ) -> Parsed[T]:
        raise NotImplementedError("Structured extraction is implemented in Phase 4")


def _parse(response: httpx.Response) -> dict[str, Any]:
    status = response.status_code
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if status == 200 and isinstance(payload, dict):
        return payload
    error = payload.get("error") if isinstance(payload, dict) else None
    error = error if isinstance(error, dict) else {}
    code = error.get("code") if isinstance(error.get("code"), str) else None
    etype = error.get("type") if isinstance(error.get("type"), str) else None
    quota = bool({code, etype} & QUOTA_CODES)
    raise ProviderError(
        f"OpenAI embeddings failed with HTTP {status}",
        status=status,
        code=code or etype,
        retryable=status in RETRYABLE_STATUSES and not quota,
        fatal=status in FATAL_STATUSES or quota,
        retry_after=parse_retry_after(response.headers.get("retry-after")),
        # Error responses are not billed in USD, but the attempt still counts as a call.
        charged_meters={OPENAI_CALLS: 1.0},
    )
