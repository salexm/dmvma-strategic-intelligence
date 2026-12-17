"""Pure normalisation functions for inventory values, names, URLs, and geography.

Everything here is deterministic and side-effect free, so it is unit-tested in isolation.
Guiding rule: normalise for *matching*, but never silently resolve contradictions —
callers receive conflicts explicitly and keep them visible.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Placeholder strings the source workbook uses for "no information".
_UNKNOWN_TOKENS = {
    "unknown", "n/a", "na", "none", "not documented", "not specified", "unspecified",
    "tbd", "-", "—", "?",
}
_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})
_TRACKING_PARAM = re.compile(r"^(utm_[a-z]+|gclid|fbclid|mc_cid|mc_eid|ref|ref_src|locale)$", re.I)
_SOCIAL_HOSTS = (
    "facebook.com", "instagram.com", "linktr.ee", "linkedin.com", "twitter.com", "x.com",
    "tiktok.com", "youtube.com",
)
_LEGAL_SUFFIX = re.compile(r"\b(inc|llc|ltd|corp|co|incorporated|limited)\b\.?")


def clean_text(value: object) -> str | None:
    """Unicode-normalised, trimmed text; workbook placeholders become None (unknown)."""
    if value is None:
        return None
    text = unicodedata.normalize("NFKC", str(value)).translate(_QUOTES)
    text = re.sub(r"\s+", " ", text).strip()
    if not text or text.casefold() in _UNKNOWN_TOKENS:
        return None
    return text


def split_multi(value: object, sep: str = "|") -> list[str]:
    """Split a pipe-delimited cell into unique, cleaned parts (order preserved)."""
    text = clean_text(value)
    if text is None:
        return []
    seen: dict[str, None] = {}
    for part in text.split(sep):
        cleaned = clean_text(part)
        if cleaned and cleaned.casefold() not in {k.casefold() for k in seen}:
            seen[cleaned] = None
    return list(seen)


def normalize_name(name: str) -> str:
    """Matching key: casefolded, punctuation-free, '&'→'and', no parentheticals/legal suffix."""
    text = unicodedata.normalize("NFKC", name).translate(_QUOTES).casefold()
    text = re.sub(r"\([^)]*\)", " ", text)           # drop "(CMI)", "(VA chapters)"
    text = text.replace("&", " and ").replace("'", "")
    text = _LEGAL_SUFFIX.sub(" ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    text = re.sub(r"^the\s+", "", text.strip())
    return re.sub(r"\s+", " ", text).strip()


def parenthetical_aliases(name: str) -> list[str]:
    """Acronyms/alternate names written in parentheses, e.g. 'Example Music Coalition (EMC)'."""
    return [m.strip() for m in re.findall(r"\(([^)]+)\)", name) if m.strip()]


# --- URLs ---------------------------------------------------------------------------------


def normalize_url(url: str | None) -> str | None:
    """Canonical URL: https default, lowercase host, no tracking params/fragment/trailing '/'."""
    text = clean_text(url)
    if not text:
        return None
    if not re.match(r"^[a-z][a-z0-9+.-]*://", text, re.I):
        text = "https://" + text
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if not host or "." not in host or " " in host:
        return None
    port = f":{parts.port}" if parts.port and parts.port not in (80, 443) else ""
    query = urlencode(
        [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
         if not _TRACKING_PARAM.match(k)]
    )
    path = re.sub(r"/{2,}", "/", parts.path).rstrip("/")
    scheme = parts.scheme.lower() if parts.scheme.lower() in ("http", "https") else "https"
    return urlunsplit((scheme, host + port, path, query, ""))


def domain_of(url: str | None) -> str | None:
    if not url:
        return None
    host = urlsplit(url).hostname or ""
    return host.removeprefix("www.") or None


def had_tracking_params(url: str | None) -> bool:
    text = clean_text(url) or ""
    return any(_TRACKING_PARAM.match(k) for k, _ in parse_qsl(urlsplit(text).query))


def is_social_url(url: str | None) -> bool:
    domain = domain_of(url) or ""
    return any(domain == s or domain.endswith("." + s) for s in _SOCIAL_HOSTS)


@dataclass(frozen=True)
class WebsiteResolution:
    website_url: str | None
    domain: str | None
    all_urls: list[str] = field(default_factory=list)
    conflict: bool = False          # more than one distinct domain recorded
    tracking_stripped: bool = False
    social_only: bool = False


def resolve_website(raw: object) -> WebsiteResolution:
    """Choose the official-site URL from a (possibly multi-valued) cell.

    Same-domain deep links collapse to the site root. Different domains are a conflict:
    the first recorded URL is kept as primary *and* the conflict is reported.
    """
    raw_parts = split_multi(raw)
    urls = [u for u in (normalize_url(p) for p in raw_parts) if u]
    urls = list(dict.fromkeys(urls))
    if not urls:
        return WebsiteResolution(None, None)
    domains = list(dict.fromkeys(d for d in (domain_of(u) for u in urls) if d))
    first = urlsplit(urls[0])
    primary = urls[0] if len(domains) > 1 else urlunsplit((first.scheme, first.netloc, "", "", ""))
    non_social = [u for u in urls if not is_social_url(u)]
    return WebsiteResolution(
        website_url=primary,
        domain=domain_of(primary),
        all_urls=urls,
        conflict=len(domains) > 1,
        tracking_stripped=any(had_tracking_params(p) for p in raw_parts),
        social_only=not non_social,
    )


# --- Geography --------------------------------------------------------------------------------

GEO_SCOPES_ORDER = ("international", "dmv", "national", "us_regional")
_SCOPE_PRIORITY = ("dmv", "national", "us_regional", "international")


@dataclass(frozen=True)
class GeoResolution:
    scope: str                       # dmv | us_regional | national | international | unknown
    values: list[str] = field(default_factory=list)
    value_scopes: list[str] = field(default_factory=list)
    conflict: bool = False
    unrecognized: list[str] = field(default_factory=list)


def _term_regex(term: str) -> re.Pattern[str]:
    return re.compile(r"(?<![a-z0-9])" + re.escape(term.lower()) + r"(?![a-z0-9])")


class Gazetteer:
    def __init__(self, terms: dict[str, list[str]], qualifiers: list[str]):
        self._patterns = {
            scope: [(_term_regex(t), len(t)) for t in terms.get(scope, [])]
            for scope in GEO_SCOPES_ORDER
        }
        self._qualifiers = [_term_regex(q) for q in qualifiers]

    def scope_of(self, value: str) -> str:
        """Scope whose term appears earliest in the value (longest term breaks ties)."""
        text = value.lower()
        best: tuple[int, int, str] | None = None
        for scope, patterns in self._patterns.items():
            for pattern, length in patterns:
                match = pattern.search(text)
                if match and (best is None or (match.start(), -length) < (best[0], best[1])):
                    best = (match.start(), -length, scope)
        return best[2] if best else "unknown"

    def is_qualified(self, value: str) -> bool:
        return any(q.search(value.lower()) for q in self._qualifiers)

    def resolve(self, raw: object) -> GeoResolution:
        values = split_multi(raw)
        if not values:
            return GeoResolution("unknown")
        scopes = [self.scope_of(v) for v in values]
        unrecognized = [v for v, s in zip(values, scopes, strict=True) if s == "unknown"]
        # Prefer values without "planned/placeholder" qualifiers; fall back to any. Across
        # values, coverage that reaches DMV musicians wins over a distant HQ location:
        # dmv > national > us_regional > international (e.g. "Los Angeles | national").
        ranked = [s for v, s in zip(values, scopes, strict=True)
                  if s != "unknown" and not self.is_qualified(v)]
        ranked = ranked or [s for s in scopes if s != "unknown"]
        primary = min(ranked, key=_SCOPE_PRIORITY.index) if ranked else "unknown"
        known = {s for s in scopes if s != "unknown"}
        return GeoResolution(primary, values, scopes, conflict=len(known) > 1,
                             unrecognized=unrecognized)
