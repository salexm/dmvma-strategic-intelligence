"""Firecrawl and OpenAI HTTP clients against httpx.MockTransport (no network)."""

from __future__ import annotations

import json
import threading
import time

import httpx
import pytest
from pydantic import SecretStr

from dmvma_intel.budget import FIRECRAWL_CREDITS, OPENAI_CALLS
from dmvma_intel.clients import ScrapedPage
from dmvma_intel.config import load_research_config
from dmvma_intel.firecrawl_client import FirecrawlClient, scrape_credits
from dmvma_intel.openai_client import OpenAIClient
from dmvma_intel.retry import ProviderError

FAKE_KEY = "fc-" + "x" * 24  # synthetic placeholder, not a real credential


def _firecrawl(handler, **kwargs) -> FirecrawlClient:
    return FirecrawlClient(SecretStr(FAKE_KEY), load_research_config().firecrawl,
                           timeout_seconds=30, transport=httpx.MockTransport(handler), **kwargs)


def test_scrape_request_shape_and_response_parsing() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"success": True, "data": {
            "markdown": "# About\nSynthetic organization text.",
            "metadata": {"title": "About us", "statusCode": 200, "url": "https://a.example.org/about",
                         "sourceURL": "https://a.example.org/about", "cacheState": "miss",
                         "ogImage": {"nested": "ignored"}}}})

    page = _firecrawl(handler).scrape("https://a.example.org/about")
    request = seen[0]
    body = json.loads(request.content)
    assert request.url.path == "/v2/scrape"
    assert request.headers["Authorization"] == f"Bearer {FAKE_KEY}"
    assert body["formats"] == ["markdown"] and body["onlyMainContent"] is True
    assert body["parsers"] == []            # PDFs never billed per page
    assert body["timeout"] == 30_000        # milliseconds
    assert page.markdown.startswith("# About") and page.status_code == 200
    assert page.title == "About us"
    assert "ogImage" not in page.metadata   # only flat, whitelisted metadata is kept


def test_refresh_disables_firecrawl_cache() -> None:
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"success": True, "data": {"markdown": "x" * 60}})

    client = _firecrawl(handler)
    client.scrape("https://a.example.org")
    client.scrape("https://a.example.org", fresh=True)
    assert bodies[0]["maxAge"] > 0 and bodies[1]["maxAge"] == 0


def test_map_parses_link_objects_and_strings() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["includeSubdomains"] is False and body["sitemap"] == "include"
        return httpx.Response(200, json={"success": True, "links": [
            {"url": "https://a.example.org/about", "title": "About", "description": "Who we are"},
            "https://a.example.org/programs", {"no_url": True}]})

    links = _firecrawl(handler).map_site("https://a.example.org", limit=50)
    assert [link.url for link in links] == ["https://a.example.org/about",
                                            "https://a.example.org/programs"]
    assert links[0].title == "About"


@pytest.mark.parametrize(("status", "retryable", "fatal"), [
    (429, True, False), (500, True, False), (503, True, False), (408, True, False),
    (400, False, False), (403, False, False), (401, False, True), (402, False, True),
])
def test_error_classification(status: int, retryable: bool, fatal: bool) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers={"Retry-After": "7"},
                              json={"success": False, "error": "synthetic", "code": "X"})

    with pytest.raises(ProviderError) as err:
        _firecrawl(handler).scrape("https://a.example.org")
    exc = err.value
    assert (exc.status, exc.retryable, exc.fatal) == (status, retryable, fatal)
    assert exc.retry_after == 7.0
    assert exc.charged_meters == {}  # error responses return no document: not billed
    assert FAKE_KEY not in str(exc)


def test_timeout_is_retryable_and_conservatively_charged() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("synthetic timeout", request=request)

    with pytest.raises(ProviderError) as err:
        _firecrawl(handler).scrape("https://a.example.org")
    assert err.value.retryable and err.value.charged_meters is None


def test_blocked_pages_are_not_billed() -> None:
    blocked = ScrapedPage(url="u", markdown="", status_code=403)
    ok = ScrapedPage(url="u", markdown="text", status_code=200)
    missing = ScrapedPage(url="u", markdown="", status_code=404)
    assert scrape_credits(blocked).meters[FIRECRAWL_CREDITS] == 0
    assert scrape_credits(ok).meters[FIRECRAWL_CREDITS] == 1
    assert scrape_credits(missing).meters[FIRECRAWL_CREDITS] == 1  # documents are billed


def test_client_never_exceeds_two_requests_in_flight() -> None:
    lock, active, peak = threading.Lock(), [0], [0]

    def handler(request: httpx.Request) -> httpx.Response:
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(0.02)
        with lock:
            active[0] -= 1
        return httpx.Response(200, json={"success": True, "data": {"markdown": "x" * 60}})

    client = _firecrawl(handler, max_concurrency=2)
    threads = [threading.Thread(target=client.scrape, args=(f"https://a.example.org/{i}",))
               for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert peak[0] == 2


def test_tls_verification_uses_os_store_and_is_never_disabled() -> None:
    import ssl

    from dmvma_intel.tls import ssl_context

    ctx = ssl_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname is True
    assert type(ctx).__module__.startswith("truststore")


def test_empty_key_is_rejected() -> None:
    with pytest.raises(ValueError):
        FirecrawlClient(SecretStr(""), load_research_config().firecrawl, timeout_seconds=5)


# --- OpenAI -------------------------------------------------------------------------------------


def _openai(handler) -> OpenAIClient:
    return OpenAIClient(SecretStr("sk-" + "y" * 24), timeout_seconds=5,
                        transport=httpx.MockTransport(handler))


def test_embeddings_are_reordered_by_index_and_usage_is_measured() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert request.url.path == "/v1/embeddings" and body["input"] == ["a", "b"]
        return httpx.Response(200, json={"data": [
            {"index": 1, "embedding": [0.0, 1.0]}, {"index": 0, "embedding": [1.0, 0.0]}],
            "usage": {"prompt_tokens": 9, "total_tokens": 9}})

    result = _openai(handler).embed(["a", "b"], "text-embedding-3-small")
    assert result.vectors == [[1.0, 0.0], [0.0, 1.0]] and result.tokens_in == 9


@pytest.mark.parametrize(("payload", "retryable", "fatal"), [
    ({"error": {"type": "requests", "code": "rate_limit_exceeded"}}, True, False),
    ({"error": {"type": "insufficient_quota", "code": None}}, False, True),
    ({"error": {"type": "billing", "code": "credit_balance_exhausted"}}, False, True),
])
def test_openai_429_rate_limit_vs_quota(payload: dict, retryable: bool, fatal: bool) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "3"}, json=payload)

    with pytest.raises(ProviderError) as err:
        _openai(handler).embed(["a"], "m")
    assert (err.value.retryable, err.value.fatal) == (retryable, fatal)
    assert err.value.charged_meters == {OPENAI_CALLS: 1.0}  # not billed, but counts as a call


def test_openai_rejects_mismatched_response_and_empty_input() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}],
                                         "usage": {"prompt_tokens": 1}})

    client = _openai(handler)
    with pytest.raises(ProviderError):
        client.embed(["a", "b"], "m")
    with pytest.raises(ValueError):
        client.embed(["  "], "m")
