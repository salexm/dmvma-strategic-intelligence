"""Firecrawl API v2 client (map + scrape) over plain HTTP.

Verified against docs.firecrawl.dev on 2026-12-20:
- ``POST /v2/map``  → ``{"success": true, "links": [{"url", "title", "description"}]}``;
  1 credit per call.
- ``POST /v2/scrape`` → ``{"success": true, "data": {"markdown", "metadata": {...}}}``;
  1 credit per page. Pages Firecrawl returns as blocked (target status 401/403/429) cost 0,
  and so do error responses that return no document.
- Errors: ``{"success": false, "error": "...", "code": "..."}``. 408/429/5xx are retryable
  (429 may carry ``Retry-After``); 401 = bad key and 402 = out of credits stop the run.

Why not the SDK: it retries internally, which would hide attempts from BudgetGuard. This
client makes exactly one HTTP request per call; ``retry.call_with_retries`` owns retries.

A process-wide semaphore caps in-flight requests (``max_concurrency``, 2 by default), no
matter how many worker threads call the client. The API key lives only in the request
header and is never logged or included in exception messages.
"""

from __future__ import annotations

import threading
from typing import Any

import httpx
from pydantic import SecretStr

from dmvma_intel.budget import FIRECRAWL_CREDITS, Measured
from dmvma_intel.clients import MapLink, ScrapedPage
from dmvma_intel.config import FirecrawlConfig
from dmvma_intel.retry import ProviderError, parse_retry_after
from dmvma_intel.tls import ssl_context

RETRYABLE_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
FATAL_STATUSES = frozenset({401, 402})
# Error codes that describe the target site, not a transient provider problem: retrying
# them only burns time (live run A: 12 identical failures on parked domains).
NON_RETRYABLE_CODES = frozenset({"SCRAPE_ALL_ENGINES_FAILED"})
# Target-site statuses Firecrawl reports as "blocked" and does not bill.
UNBILLED_PAGE_STATUSES = frozenset({401, 403, 429})
NOT_BILLED: dict[str, float] = {}


class FirecrawlClient:
    def __init__(
        self,
        api_key: SecretStr,
        cfg: FirecrawlConfig,
        *,
        timeout_seconds: float,
        max_concurrency: int = 2,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not api_key.get_secret_value():
            raise ValueError("FIRECRAWL_API_KEY is empty")
        self.cfg = cfg
        self.page_timeout_ms = int(timeout_seconds * 1000)
        self._slots = threading.BoundedSemaphore(max_concurrency)
        self._http = httpx.Client(
            base_url=cfg.base_url,
            # Client timeout exceeds Firecrawl's server-side page timeout, so a slow page
            # comes back as a clean 408 rather than a dropped connection.
            timeout=httpx.Timeout(timeout_seconds + 15, connect=10),
            headers={"Authorization": f"Bearer {api_key.get_secret_value()}",
                     "Content-Type": "application/json"},
            transport=transport,
            follow_redirects=False,
            verify=ssl_context(),
        )

    def close(self) -> None:
        self._http.close()

    # -- protocol methods ---------------------------------------------------------------

    def map_site(self, url: str, limit: int) -> list[MapLink]:
        body = {
            "url": url,
            "limit": min(limit, self.cfg.map_limit),
            "sitemap": "include",
            "includeSubdomains": False,
            "ignoreQueryParameters": True,
            "timeout": self.page_timeout_ms,
        }
        payload = self._post("/map", body)
        links = payload.get("links")
        if not isinstance(links, list):
            raise ProviderError("map response has no links list", code="bad_response")
        out = []
        for item in links:
            if isinstance(item, str):
                out.append(MapLink(url=item))
            elif isinstance(item, dict) and isinstance(item.get("url"), str):
                out.append(MapLink(url=item["url"], title=_short(item.get("title")),
                                   description=_short(item.get("description"))))
        return out

    def scrape(self, url: str, *, fresh: bool = False) -> ScrapedPage:
        body: dict[str, Any] = {
            "url": url,
            "formats": ["markdown"],
            "onlyMainContent": self.cfg.only_main_content,
            "timeout": self.page_timeout_ms,
            "maxAge": 0 if fresh else self.cfg.max_age_ms,
            "blockAds": True,
        }
        if self.cfg.disable_pdf_parsing:
            body["parsers"] = []
        payload = self._post("/scrape", body)
        data = payload.get("data")
        if not isinstance(data, dict):
            raise ProviderError("scrape response has no data object", code="bad_response")
        meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        markdown = data.get("markdown") if isinstance(data.get("markdown"), str) else ""
        status = meta.get("statusCode") if isinstance(meta.get("statusCode"), int) else None
        return ScrapedPage(
            url=url,
            markdown=markdown[: self.cfg.max_stored_chars],
            title=_short(meta.get("title")),
            status_code=status,
            metadata={k: meta[k] for k in ("url", "sourceURL", "language", "contentType",
                                           "cacheState", "description", "canonicalUrl")
                      if isinstance(meta.get(k), str | int | float | bool)},
        )

    # -- internals ------------------------------------------------------------------------

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        with self._slots:
            try:
                response = self._http.post(path, json=body)
            except httpx.TimeoutException as exc:
                # The server may still finish and bill the request: keep the estimate.
                raise ProviderError(f"timeout calling Firecrawl {path}", code="timeout",
                                    retryable=True) from exc
            except httpx.TransportError as exc:
                raise ProviderError(f"network error calling Firecrawl {path}",
                                    code="network", retryable=True) from exc
        return _parse(response, path)


def _parse(response: httpx.Response, path: str) -> dict[str, Any]:
    status = response.status_code
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if status == 200 and isinstance(payload, dict) and payload.get("success") is not False:
        return payload
    if status == 200:
        raise ProviderError(f"Firecrawl {path} returned an unsuccessful 200 response",
                            status=status, code="unsuccessful")
    code = payload.get("code") if isinstance(payload, dict) else None
    code = code if isinstance(code, str) else None
    raise ProviderError(
        f"Firecrawl {path} failed with HTTP {status}",
        status=status,
        code=code,
        retryable=status in RETRYABLE_STATUSES and code not in NON_RETRYABLE_CODES,
        fatal=status in FATAL_STATUSES,
        retry_after=parse_retry_after(response.headers.get("Retry-After")),
        charged_meters=NOT_BILLED,  # error responses return no document → not billed
    )


def _short(value: object, limit: int = 300) -> str | None:
    return value.strip()[:limit] if isinstance(value, str) and value.strip() else None


def scrape_credits(page: ScrapedPage | None) -> Measured:
    """Measured credits: blocked pages are free, every other returned document costs 1."""
    if page is not None and page.status_code in UNBILLED_PAGE_STATUSES:
        return Measured({FIRECRAWL_CREDITS: 0.0})
    return Measured({FIRECRAWL_CREDITS: 1.0})
