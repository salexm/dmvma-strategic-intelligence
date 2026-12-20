"""URL safety checks and deterministic, explainable page selection.

Selection is a pure function of (homepage, map links, config): the same inputs always give
the same pages in the same order, each with a score and a human-readable reason.

Scoring = page-type weight − depth penalty (+ title bonus) − dated-path and article
penalties. Ties break on (shorter URL, URL string).

Matching rules (research-v2, after live run A showed articles chosen as "about" pages):
a type term matches a URL segment only when it IS the whole segment (``about-us``) or the
segment is a short slug of ≤ ``max_slug_tokens`` words (``our-mission``). A long slug such as
``ten-tips-for-writing-about-your-band`` is an article, not an About page. Anything under a
news/blog parent folder is a news page whatever its slug says.

Diversity: at most ``max_per_type`` pages of one type in the first pass; a second pass
fills the remaining slots by score. Because the order is fixed,
selecting k pages always returns the first k of a larger selection ("prefix-stable"): the 2
pages chosen for shortlist validation are exactly the top 2 of the 10-page pilot research,
so a later pilot run reuses them from the cache instead of paying again.
"""

from __future__ import annotations

import ipaddress
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from dmvma_intel.clients import MapLink
from dmvma_intel.config import PageSelectionConfig
from dmvma_intel.normalize import domain_of, is_social_url, normalize_url

HOME = "home"
OTHER = "other"
_BLOCKED_HOST_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".corp",
                          ".intranet", ".test", ".invalid", ".onion")
_DATED = re.compile(r"^(19|20)\d{2}$")
_TOKEN_SPLIT = re.compile(r"[-_.]+")
_PAGE_N = re.compile(r"^page-?\d+$")
_NUMBERED = re.compile(r"-\d{1,2}$")  # "partners-2", "events-1": numbered variants


def _variant_key(url: str) -> str:
    """Pages differing only by a small numeric suffix count as one page for diversity."""
    path = urlsplit(url).path.rstrip("/")
    head, _, last = path.rpartition("/")
    return f"{head}/{_NUMBERED.sub('', _stem(last))}"


# --- URL safety --------------------------------------------------------------------------------


def unsafe_reason(url: str | None) -> str | None:
    """Why a URL must not be requested, or None if it is a public web destination.

    Rejects non-HTTP(S) schemes, embedded credentials, non-standard ports, IP literals that
    are private/loopback/link-local/reserved, and internal hostnames. (Firecrawl fetches the
    pages, but the robots.txt fetch is ours, and Firecrawl should only see public targets.)
    """
    if not url:
        return "missing_url"
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return "malformed_url"
    if parts.scheme not in ("http", "https"):
        return "non_http_scheme"
    if parts.username or parts.password:
        return "credentials_in_url"
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return "missing_host"
    if port not in (None, 80, 443):
        return "non_standard_port"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        return None if ip.is_global else "non_public_ip"
    if host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES) or "." not in host:
        return "internal_hostname"
    return None


def is_public_ip(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_global
    except ValueError:
        return False


def same_site(url: str, site_domain: str) -> bool:
    """Same host as the organization's site (``www.`` ignored); subdomains are other sites."""
    return domain_of(url) == site_domain


# --- Selection ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class PageChoice:
    url: str
    page_type: str
    score: float
    reason: str
    rank: int = 0


@dataclass
class Selection:
    selected: list[PageChoice]
    rejected: Counter[str] = field(default_factory=Counter)
    candidates: int = 0

    def explain(self) -> dict[str, object]:
        return {
            "candidates": self.candidates,
            "selected": [{"rank": c.rank, "url": c.url, "type": c.page_type,
                          "score": round(c.score, 1), "reason": c.reason}
                         for c in self.selected],
            "rejected": dict(sorted(self.rejected.items())),
        }


def _segments(path: str) -> list[str]:
    return [s for s in path.lower().split("/") if s]


def _stem(segment: str) -> str:
    return re.sub(r"\.(html?|php|aspx?)$", "", segment)


def _slug_words(segment: str) -> list[str]:
    return [t for t in _TOKEN_SPLIT.split(_stem(segment)) if t]


def _tokens(segment: str) -> set[str]:
    return {_stem(segment), *_slug_words(segment)}


def _match_tokens(segment: str, max_slug_tokens: int) -> set[str]:
    """Whole segment always; individual slug words only for short slugs."""
    words = _slug_words(segment)
    return {_stem(segment), *(words if len(words) <= max_slug_tokens else ())}


def is_article_slug(url: str, cfg: PageSelectionConfig) -> bool:
    segments = _segments(urlsplit(url).path)
    return bool(segments) and len(_slug_words(segments[-1])) >= cfg.article_slug_tokens


def classify(url: str, title: str | None, cfg: PageSelectionConfig) -> tuple[str, bool, bool]:
    """(page type, matched in path, also matched in title). Highest-weight type wins."""
    page_type, in_path, in_title, _, _ = _classify(url, title, cfg)
    return page_type, in_path, in_title


def _best_type(tokens: set[str], title_tokens: set[str],
               cfg: PageSelectionConfig) -> tuple[float, str, bool, bool, int] | None:
    best: tuple[float, str, bool, bool, int] | None = None
    for name, ptype in cfg.types.items():
        terms = [t.lower() for t in ptype.terms]
        path_hits = [i for i, t in enumerate(terms) if t in tokens]
        title_hits = [i for i, t in enumerate(terms) if "-" not in t and t in title_tokens]
        if (path_hits or title_hits) and (best is None or ptype.weight > best[0]):
            best = (ptype.weight, name, bool(path_hits), bool(title_hits),
                    min(path_hits or title_hits))
    return best


def _classify(url: str, title: str | None,
              cfg: PageSelectionConfig) -> tuple[str, bool, bool, int, bool]:
    """(type, in path, in title, term position, matched only via a parent folder).

    The page's OWN last segment decides its type (``/about-us/partners`` is a partnerships
    page, not an About page). Only if it says nothing does a parent folder decide, and then
    as a sub-page (penalised): ``/story/<a-person>`` is not the organization's own story.
    Term position breaks ties within a type (``about-us`` before ``history``)."""
    segments = _segments(urlsplit(url).path)
    if not segments:
        return HOME, True, False, 0, False
    if "news" in cfg.types:
        news_parents = {t.lower() for t in cfg.types["news"].terms} | set(cfg.news_parents)
        if any(_match_tokens(p, cfg.max_slug_tokens) & news_parents for p in segments[:-1]):
            return "news", True, False, 0, False
    # A title alone may classify an opaque URL (/p123), but never an article slug.
    title_tokens = (set() if is_article_slug(url, cfg)
                    else set(re.findall(r"[a-z0-9]+", (title or "").lower())))
    own = _best_type(_match_tokens(segments[-1], cfg.max_slug_tokens), title_tokens, cfg)
    if own is not None:
        return own[1], own[2], own[3], own[4], False
    parents = set().union(*(_match_tokens(p, cfg.max_slug_tokens) for p in segments[:-1]))
    via_parent = _best_type(parents, set(), cfg)
    if via_parent is None:
        return OTHER, False, False, 0, False
    return via_parent[1], True, False, via_parent[4], True


def rejection_reason(url: str, site_domain: str, cfg: PageSelectionConfig) -> str | None:
    if reason := unsafe_reason(url):
        return reason
    if is_social_url(url):
        return "social_media"
    if not same_site(url, site_domain):
        return "off_site"
    parts = urlsplit(url)
    if parts.query:
        return "query_string"
    segments = _segments(parts.path)
    last = segments[-1] if segments else ""
    extensions = [e for e in cfg.excluded_extensions if cfg.exclude_pdf or e != ".pdf"]
    if any(last.endswith(ext) for ext in extensions):
        return "pdf" if last.endswith(".pdf") else "non_html_file"
    if segments and segments[0] in cfg.translation_prefixes:
        return "translation"
    excluded = set(cfg.excluded_segments)
    if any(s in excluded or _match_tokens(s, cfg.max_slug_tokens) & {"login", "checkout", "cart"}
           for s in segments):
        return "excluded_section"
    if ("page" in segments and any(s.isdigit() for s in segments)) or any(
            _PAGE_N.match(s) for s in segments):
        return "pagination"
    return None


def score_page(url: str, title: str | None, cfg: PageSelectionConfig) -> tuple[str, float, str]:
    page_type, in_path, in_title, position, via_parent = _classify(url, title, cfg)
    segments = _segments(urlsplit(url).path)
    if page_type == HOME:
        return HOME, 1000.0, "homepage (always researched first)"
    weight = cfg.types[page_type].weight if page_type in cfg.types else 0.0
    # Term position is a small within-type preference (0.25 per place) that never crosses
    # a type boundary or a depth level.
    score = weight - cfg.depth_penalty * max(0, len(segments) - 1) - 0.25 * position
    reasons = [f"{page_type} page (weight {weight:g}, term #{position + 1})"
               if page_type != OTHER else "unclassified page"]
    if len(segments) > 1:
        reasons.append(f"depth {len(segments)}")
    if in_title and in_path:
        score += cfg.title_bonus
        reasons.append("type confirmed by title")
    elif in_title:
        reasons.append("type from title only")
    if any(_DATED.match(s) for s in segments):
        score -= cfg.dated_path_penalty
        reasons.append("dated path (likely a single post)")
    if is_article_slug(url, cfg):
        score -= cfg.article_penalty
        reasons.append("article-like slug")
    if via_parent:
        score -= cfg.parent_match_penalty
        reasons.append("type from parent folder only (sub-page)")
    if page_type == "news" and len(segments) > 1:
        reasons.append("under a news/blog section")
    return page_type, score, "; ".join(reasons)


def select_pages(
    homepage: str,
    links: list[MapLink],
    max_pages: int,
    cfg: PageSelectionConfig,
    verified: Sequence[str] = (),
    known_missing: Sequence[str] = (),
) -> Selection:
    """``verified``: owner-verified URLs (e.g. an About page the site map missed). They are
    added as candidates and scored by the same rules, so they never bypass URL checks."""
    home = normalize_url(homepage)
    if not home:
        return Selection([], Counter({"invalid_homepage": 1}))
    site_domain = domain_of(home) or ""
    parts = urlsplit(home)
    root = f"{parts.scheme}://{parts.netloc}"
    rejected: Counter[str] = Counter()
    # Keyed by path: on one site, http/https and www/non-www variants are the same page.
    seen: dict[str, MapLink] = {"": MapLink(url=root)}
    verified_urls = {u for u in (normalize_url(v) for v in verified) if u}
    # Pages that recently returned 404/410 are not candidates (no repeat of a known miss).
    missing_paths = {urlsplit(u).path for u in (normalize_url(m) for m in known_missing) if u}
    for link in [*links, *(MapLink(url=v) for v in sorted(verified_urls))]:
        url = normalize_url(link.url)
        if not url:
            rejected["invalid_url"] += 1
            continue
        reason = rejection_reason(url, site_domain, cfg)
        if reason:
            rejected[reason] += 1
            continue
        key = urlsplit(url).path
        if key and key in missing_paths:
            rejected["known_not_found"] += 1
            continue
        if key in seen:
            if key:
                rejected["duplicate"] += 1
            old = seen[key]
            titles = [t for t in (old.title, link.title) if t]
            # min(): the kept title must not depend on the order of the map results.
            seen[key] = MapLink(url=old.url, title=min(titles) if titles else None)
            continue
        # Canonical URL on the organization's own origin, whichever variant was listed.
        seen[key] = MapLink(url=root + key, title=link.title, description=link.description)

    scored = []
    for link in seen.values():
        url = link.url
        page_type, score, reason = score_page(url, link.title, cfg)
        if any(urlsplit(v).path == urlsplit(url).path for v in verified_urls):
            reason += "; owner-verified URL"
        scored.append((-score, len(url), url, page_type, score, reason))
    scored.sort()
    # "Relevant pages only": below min_score (news, contact, unclassified) is not worth a
    # credit. Dropping from a fixed order keeps the selection prefix-stable.
    low = [row for row in scored if row[3] != HOME and row[4] < cfg.min_score]
    if low:
        rejected["below_min_score"] += len(low)
        scored = [row for row in scored if row[3] == HOME or row[4] >= cfg.min_score]

    picked: list[tuple[str, str, float, str]] = []
    deferred = []
    per_type: Counter[str] = Counter()
    variants: set[str] = set()
    for _, _, url, page_type, score, reason in scored:
        key = _variant_key(url)
        if page_type != HOME and key in variants:
            rejected["numbered_variant"] += 1
            continue
        variants.add(key)
        if per_type[page_type] < (1 if page_type == HOME else cfg.max_per_type):
            picked.append((url, page_type, score, reason))
            per_type[page_type] += 1
        else:
            deferred.append((url, page_type, score, reason + "; added after diversity pass"))
    ordered = (picked + deferred)[:max_pages]
    if len(picked) + len(deferred) > max_pages:
        rejected["below_page_limit"] += len(picked) + len(deferred) - max_pages
    return Selection(
        [PageChoice(url, t, s, r, rank=i) for i, (url, t, s, r) in enumerate(ordered, 1)],
        rejected,
        candidates=len(seen),
    )
