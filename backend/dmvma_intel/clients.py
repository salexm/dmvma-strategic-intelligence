"""External API client interfaces, the external-processing gate, and test fakes.

Pipeline code depends on the small ``FirecrawlAPI`` / ``OpenAIAPI`` protocols, never on
vendor SDKs directly. That lets tests run the whole pipeline against deterministic
fakes, and isolates vendor changes to one place. The real HTTP implementations live in
``firecrawl_client`` and ``openai_client`` (embeddings in Phase 3; ``parse`` in Phase 4).
"""

from __future__ import annotations

import hashlib
import math
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

from pydantic import BaseModel

from dmvma_intel.config import Settings

# --- External-processing gate -------------------------------------------------------


class DataOrigin(StrEnum):
    PUBLIC = "public"      # org names, public URLs, scraped public web pages
    INTERNAL = "internal"  # inventory notes, baseline, anything from data/ or private/


class InternalDataBlocked(PermissionError):
    """Raised when internal text would be sent to an external AI service without authorization."""


def ensure_external_allowed(origin: DataOrigin, settings: Settings) -> None:
    if origin is DataOrigin.INTERNAL and not settings.allow_internal_text_to_openai:
        raise InternalDataBlocked(
            "Internal DMVMA text may not be sent to external services. "
            "Set ALLOW_INTERNAL_TEXT_TO_OPENAI=true only with written authorization."
        )


# --- Result types ---------------------------------------------------------------------


@dataclass(frozen=True)
class MapLink:
    url: str
    title: str | None = None
    description: str | None = None


@dataclass(frozen=True)
class ScrapedPage:
    url: str
    markdown: str
    title: str | None = None
    status_code: int | None = None
    published_date: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Embeddings:
    vectors: list[list[float]]
    tokens_in: int


@dataclass(frozen=True)
class Parsed[T: BaseModel]:
    output: T
    tokens_in: int
    tokens_out: int
    model: str


# --- Interfaces -----------------------------------------------------------------------


class FirecrawlAPI(Protocol):
    def map_site(self, url: str, limit: int) -> list[MapLink]: ...

    def scrape(self, url: str, *, fresh: bool = False) -> ScrapedPage: ...


class OpenAIAPI(Protocol):
    def embed(self, texts: list[str], model: str) -> Embeddings: ...

    def parse[T: BaseModel](
        self, *, model: str, system: str, user: str, schema: type[T], max_output_tokens: int
    ) -> Parsed[T]: ...


# --- Deterministic fakes (tests and local development) ----------------------------------


def _approx_tokens(text: str) -> int:
    return max(1, len(text) // 4)


class FakeFirecrawl:
    """Serves synthetic pages from memory and records every call.

    ``errors`` maps a URL to exceptions raised (in order) by successive calls for that URL,
    which lets tests script timeouts, rate limits and outages.
    """

    def __init__(
        self,
        pages: dict[str, str],
        site_urls: dict[str, list[str | MapLink]] | None = None,
        errors: dict[str, list[Exception]] | None = None,
        statuses: dict[str, int] | None = None,
    ):
        self.pages = pages
        self.site_urls = site_urls or {}
        self.errors = {k: list(v) for k, v in (errors or {}).items()}
        self.statuses = statuses or {}
        self.calls: list[tuple[str, str]] = []
        self._lock = threading.Lock()

    def _maybe_fail(self, url: str) -> None:
        with self._lock:
            queue = self.errors.get(url)
            if queue:
                raise queue.pop(0)

    def map_site(self, url: str, limit: int) -> list[MapLink]:
        with self._lock:
            self.calls.append(("map", url))
        self._maybe_fail(url)
        links = self.site_urls.get(url, list(self.pages))[:limit]
        return [link if isinstance(link, MapLink) else MapLink(url=link) for link in links]

    def scrape(self, url: str, *, fresh: bool = False) -> ScrapedPage:
        with self._lock:
            self.calls.append(("scrape", url))
        self._maybe_fail(url)
        if url not in self.pages:
            return ScrapedPage(url=url, markdown="", status_code=self.statuses.get(url, 404))
        return ScrapedPage(url=url, markdown=self.pages[url], title=url,
                           status_code=self.statuses.get(url, 200))


class FakeOpenAI:
    """Deterministic embeddings (hash-seeded) and canned structured outputs."""

    def __init__(
        self,
        parse_handler: Callable[[str, type[BaseModel]], BaseModel] | None = None,
        dims: int = 16,
    ):
        self.parse_handler = parse_handler
        self.dims = dims
        self.calls: list[tuple[str, str]] = []
        self.embedded_texts: list[str] = []  # everything that would have left the machine

    def embed(self, texts: list[str], model: str) -> Embeddings:
        self.calls.append(("embed", model))
        self.embedded_texts.extend(texts)
        vectors = []
        for text in texts:
            digest = hashlib.sha256(text.encode("utf-8")).digest()
            raw = [(digest[i % len(digest)] - 127.5) for i in range(self.dims)]
            norm = math.sqrt(sum(x * x for x in raw)) or 1.0
            vectors.append([x / norm for x in raw])
        return Embeddings(vectors=vectors, tokens_in=sum(_approx_tokens(t) for t in texts))

    def parse[T: BaseModel](
        self, *, model: str, system: str, user: str, schema: type[T], max_output_tokens: int
    ) -> Parsed[T]:
        self.calls.append(("parse", model))
        if self.parse_handler is None:
            raise RuntimeError("FakeOpenAI.parse called without a parse_handler")
        output = self.parse_handler(user, schema)
        if not isinstance(output, schema):
            raise TypeError(f"parse_handler returned {type(output).__name__}, expected {schema}")
        return Parsed(
            output=output,
            tokens_in=_approx_tokens(system + user),
            tokens_out=_approx_tokens(output.model_dump_json()),
            model=model,
        )
