"""URL safety, deterministic page selection and robots.txt policy (synthetic sites only)."""

from __future__ import annotations

import pytest

from dmvma_intel.clients import MapLink
from dmvma_intel.config import load_research_config
from dmvma_intel.pages import classify, select_pages, unsafe_reason
from dmvma_intel.robots import RobotsPolicy, allow_all_fetcher

CFG = load_research_config().page_selection
HOME = "https://www.lakeside.example.org"
SITE = [
    "https://lakeside.example.org/news/2023/05/annual-gala-recap",
    "https://lakeside.example.org/contact",
    "https://lakeside.example.org/about-us",
    "https://lakeside.example.org/our-mission",
    "https://lakeside.example.org/history",
    "https://lakeside.example.org/programs",
    "https://lakeside.example.org/programs/artist-workshops",
    "https://lakeside.example.org/programs/showcase-series",
    "https://lakeside.example.org/donate",
    "https://lakeside.example.org/annual-report",
    "https://lakeside.example.org/partners",
    "https://lakeside.example.org/events",
    "https://lakeside.example.org/membership",
    "https://lakeside.example.org/board",
    "https://lakeside.example.org/fr/a-propos",          # translation
    "https://lakeside.example.org/login",                # access-restricted
    "https://lakeside.example.org/my-account/settings",  # access-restricted
    "https://lakeside.example.org/privacy-policy",       # boilerplate
    "https://lakeside.example.org/files/report.pdf",     # PDF (billed per page)
    "https://lakeside.example.org/events?month=5",       # filter/query page
    "https://other.example.net/about",                   # off-site
    "https://shop.lakeside.example.org/about",           # subdomain = another site
    "https://instagram.com/lakeside",                    # social
    "http://lakeside.example.org/about-us/",             # duplicate (http, trailing /)
    "https://lakeside.example.org/tag/page/2",
]


def _links(urls=SITE) -> list[MapLink]:
    return [MapLink(url=u) for u in urls]


@pytest.mark.parametrize(("url", "reason"), [
    ("https://lakeside.example.org/about", None),
    ("ftp://lakeside.example.org", "non_http_scheme"),
    ("https://user:pw@lakeside.example.org", "credentials_in_url"),
    ("https://lakeside.example.org:8443/x", "non_standard_port"),
    ("http://127.0.0.1/admin", "non_public_ip"),
    ("http://10.0.0.7", "non_public_ip"),
    ("http://169.254.169.254/latest/meta-data", "non_public_ip"),  # cloud metadata endpoint
    ("http://[::1]/", "non_public_ip"),
    ("http://localhost:80/", "internal_hostname"),
    ("https://intranet.corp", "internal_hostname"),
    ("https://printer.local", "internal_hostname"),
    (None, "missing_url"),
])
def test_unsafe_reason(url: str | None, reason: str | None) -> None:
    assert unsafe_reason(url) == reason


def test_selection_is_deterministic_explainable_and_prioritized() -> None:
    first = select_pages(HOME, _links(), 10, CFG)
    second = select_pages(HOME, list(reversed(_links())), 10, CFG)
    assert first.selected == second.selected  # input order does not matter
    urls = [c.url for c in first.selected]
    assert urls[0] == "https://www.lakeside.example.org" and first.selected[0].rank == 1
    assert len(urls) == 10 and len(set(urls)) == 10
    types = [c.page_type for c in first.selected]
    # Type weight first; depth penalises sub-pages (programs/x drops below impact);
    # at most 2 pages per type in the first pass.
    # programs/<x> is typed by its own name ("artist-workshops" = programs; a showcase series
    # = events, below the relevance floor); funding outranks a depth-2 programs page.
    assert types == ["home", "about", "about", "programs", "impact", "funding", "programs",
                     "partnerships", "membership", "events"]
    # Within a type the central page wins: run A's 2nd page is the about page, not history.
    assert urls[1].endswith("/about-us") and urls[2].endswith("/our-mission")
    assert all(c.reason for c in first.selected)
    assert not any(c.url.endswith((".pdf", "/login", "/fr/a-propos", "privacy-policy"))
                   for c in first.selected)
    rejected = first.rejected
    for reason in ("translation", "excluded_section", "pdf", "query_string", "off_site",
                   "social_media", "duplicate"):
        assert rejected[reason] >= 1, reason


def test_selection_is_prefix_stable_so_run_a_pages_are_reused_by_run_b() -> None:
    small = select_pages(HOME, _links(), 2, CFG)
    large = select_pages(HOME, _links(), 10, CFG)
    assert small.selected == large.selected[:2]


def test_diversity_cap_limits_pages_of_one_type() -> None:
    about_pages = [f"https://lakeside.example.org/{p}" for p in
                   ("about-us", "our-mission", "history", "vision", "values", "our-story")]
    picks = select_pages(HOME, _links(about_pages + ["https://lakeside.example.org/donate"]),
                         4, CFG).selected
    assert [c.page_type for c in picks] == ["home", "about", "about", "funding"]


def test_own_segment_decides_type_and_numbered_variants_collapse() -> None:
    base = "https://lakeside.example.org"
    sel = select_pages(HOME, _links([f"{base}/about-us/partners", f"{base}/about-us/partners-2",
                                     f"{base}/about-us/partners-3",
                                     f"{base}/story/jane-doe-songwriter",
                                     f"{base}/events/page-2"]), 10, CFG)
    by_url = {c.url.removeprefix("https://www.lakeside.example.org"): c for c in sel.selected}
    assert by_url["/about-us/partners"].page_type == "partnerships"
    assert sel.rejected["numbered_variant"] == 2 and sel.rejected["pagination"] == 1
    # /story/<person> is typed only via its parent folder: penalised as a sub-page.
    assert "parent folder only" in by_url["/story/jane-doe-songwriter"].reason


def test_dated_posts_rank_below_section_pages() -> None:
    no_floor = CFG.model_copy(update={"min_score": float("-inf")})  # ordering only
    links = _links(["https://lakeside.example.org/news/2024/01/x",
                    "https://lakeside.example.org/news"])
    picks = select_pages(HOME, links, 3, no_floor).selected
    assert [c.url.rsplit("/", 1)[-1] for c in picks[1:]] == ["news", "x"]
    # With the default relevance floor, news pages are not worth a credit at all.
    default = select_pages(HOME, links, 3, CFG)
    assert len(default.selected) == 1 and default.rejected["below_min_score"] == 2


def test_title_can_classify_an_opaque_url() -> None:
    page_type, in_path, in_title = classify("https://lakeside.example.org/p123", "Our Mission",
                                            CFG)
    assert (page_type, in_path, in_title) == ("about", False, True)


def test_homepage_only_when_map_is_empty() -> None:
    picks = select_pages("lakeside.example.org", [], 10, CFG).selected
    assert [c.url for c in picks] == ["https://lakeside.example.org"]


# --- robots.txt ----------------------------------------------------------------------------------

AGENTS = ["FirecrawlAgent", "dmvma-intel-research"]


def _policy(status: int | None, body: str = "") -> tuple[RobotsPolicy, list[str]]:
    fetched: list[str] = []

    def fetch(url: str) -> tuple[int | None, str]:
        fetched.append(url)
        return status, body

    return RobotsPolicy(fetch, AGENTS, max_crawl_delay=10), fetched


def test_robots_rules_for_star_and_named_agents() -> None:
    body = ("User-agent: *\nDisallow: /members/\nCrawl-delay: 30\n\n"
            "User-agent: FirecrawlAgent\nDisallow: /private/\n")
    policy, fetched = _policy(200, body)
    assert policy.check("https://lakeside.example.org/about").allowed
    assert not policy.check("https://lakeside.example.org/private/x").allowed
    assert not policy.check("https://lakeside.example.org/members/list").allowed
    assert policy.check("https://lakeside.example.org/about").crawl_delay == 10  # capped
    assert fetched == ["https://lakeside.example.org/robots.txt"]  # cached per origin


@pytest.mark.parametrize(("status", "allowed"), [(404, True), (410, True), (403, False),
                                                 (401, False), (500, False), (None, False)])
def test_robots_status_semantics(status: int | None, allowed: bool) -> None:
    policy, _ = _policy(status)
    assert policy.check("https://lakeside.example.org/").allowed is allowed


def test_disallow_all() -> None:
    policy, _ = _policy(200, "User-agent: *\nDisallow: /\n")
    assert not policy.check("https://lakeside.example.org/").allowed


def test_allow_all_fetcher_for_offline_runs() -> None:
    policy = RobotsPolicy(allow_all_fetcher, AGENTS)
    assert policy.check("https://lakeside.example.org/anything").allowed
