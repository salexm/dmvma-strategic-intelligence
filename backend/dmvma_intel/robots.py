"""robots.txt policy (RFC 9309 semantics, conservative on errors).

Firecrawl documents that it applies robots rules for its own ``FirecrawlAgent`` token when
crawling; we additionally check every configured agent token (and ``*`` through the
standard fallback) before mapping or scraping anything, and honour ``Crawl-delay``.

Status handling: 200 → parse; 401/403 → treat the site as disallowed (conservative, same
as Python's ``urllib.robotparser``); other 4xx → no robots.txt, allowed; 5xx or network
failure → unreachable, disallowed (RFC 9309 §2.3.1.4).

The fetcher is injected: tests use fakes, dry-runs never fetch, and only live runs use
``http_fetcher`` (a plain GET to the public site — not a billable API).
"""

from __future__ import annotations

import socket
import threading
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from dmvma_intel.pages import is_public_ip, unsafe_reason
from dmvma_intel.tls import ssl_context

# (status code or None for network failure, body text)
Fetcher = Callable[[str], tuple[int | None, str]]
MAX_ROBOTS_BYTES = 512_000


@dataclass(frozen=True)
class RobotsDecision:
    allowed: bool
    reason: str
    crawl_delay: float = 0.0


class RobotsPolicy:
    def __init__(self, fetch: Fetcher, agents: list[str], max_crawl_delay: float = 10.0):
        self._fetch = fetch
        self._agents = agents
        self._max_delay = max_crawl_delay
        self._cache: dict[str, tuple[RobotFileParser | None, str]] = {}
        self._lock = threading.Lock()

    def _parser_for(self, url: str) -> tuple[RobotFileParser | None, str]:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        with self._lock:
            if origin in self._cache:
                return self._cache[origin]
        status, body = self._fetch(origin + "/robots.txt")
        parser: RobotFileParser | None = RobotFileParser()
        if status == 200:
            parser.parse(body.splitlines())
            state = "parsed"
        elif status in (401, 403):
            parser.disallow_all = True
            state = f"robots.txt returned {status}: treated as disallowed"
        elif status is not None and 400 <= status < 500:
            parser.allow_all = True
            state = "no robots.txt: allowed"
        else:
            parser = None
            state = "robots.txt unreachable: treated as disallowed"
        if parser is not None:
            parser.modified()  # marks the parser as loaded (can_fetch is False otherwise)
        with self._lock:
            self._cache[origin] = (parser, state)
        return parser, state

    def check(self, url: str) -> RobotsDecision:
        parser, state = self._parser_for(url)
        if parser is None:
            return RobotsDecision(False, state)
        blocked = [a for a in self._agents if not parser.can_fetch(a, url)]
        if blocked:
            return RobotsDecision(False, f"disallowed for {', '.join(blocked)} ({state})")
        delays = [d for a in self._agents if (d := parser.crawl_delay(a)) is not None]
        delay = min(float(max(delays)), self._max_delay) if delays else 0.0
        return RobotsDecision(True, state, delay)


def allow_all_fetcher(_: str) -> tuple[int | None, str]:
    """For tests and dry-runs: behaves as if no site has a robots.txt."""
    return 404, ""


def http_fetcher(user_agent: str, timeout_seconds: float = 10.0) -> Fetcher:
    """Live robots.txt fetcher with public-destination checks (incl. DNS → private IP)."""

    def fetch(robots_url: str) -> tuple[int | None, str]:
        if unsafe_reason(robots_url):
            return None, ""
        host = urlsplit(robots_url).hostname or ""
        try:
            addresses = {info[4][0] for info in socket.getaddrinfo(host, 443)}
        except OSError:
            return None, ""
        if not addresses or not all(is_public_ip(a) for a in addresses):
            return None, ""
        try:
            with httpx.Client(timeout=timeout_seconds, follow_redirects=True,
                              max_redirects=5, headers={"User-Agent": user_agent},
                              verify=ssl_context()) as client:
                response = client.get(robots_url)
                if unsafe_reason(str(response.url)):
                    return None, ""
                return response.status_code, response.text[:MAX_ROBOTS_BYTES]
        except httpx.HTTPError:
            return None, ""

    return fetch
