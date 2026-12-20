"""Regression tests for problems found in live run A (all fixtures fictional).

1. Article slugs containing a type word were selected as About/Program pages.
2. A map truncated at a small limit hid the real About page, and the cache reused it.
3. Deterministic Firecrawl failures (SCRAPE_ALL_ENGINES_FAILED) were retried.
4. Parked domains, off-site redirects and placeholder pages were treated as evidence.
5. Missing research evidence lowered hybrid relevance instead of being reported separately.
6. A corrected website must keep the original URL and provenance; re-applying is a no-op.
"""

from __future__ import annotations

from datetime import date

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from dmvma_intel.budget import FIRECRAWL_CREDITS, OPENAI_CALLS, OPENAI_USD, BudgetGuard
from dmvma_intel.clients import FakeFirecrawl, FakeOpenAI, MapLink, ScrapedPage
from dmvma_intel.config import load_research_config
from dmvma_intel.corrections import (
    CorrectionError,
    Corrections,
    OrgCorrection,
    apply_corrections,
)
from dmvma_intel.db import session_scope
from dmvma_intel.firecrawl_client import FirecrawlClient
from dmvma_intel.models import Organization, RankingResult, SiteMap, SourcePage
from dmvma_intel.pages import select_pages
from dmvma_intel.research import (
    TargetError,
    evidence_exclusion,
    looks_parked,
    reassess_stored_pages,
    resolve_targets,
    store_map,
)
from dmvma_intel.retry import ProviderError, RetryPolicy, call_with_retries

from .test_research_db import (  # noqa: F401 - fixtures
    APP,
    PRESET,
    RCFG,
    Clock,
    _count,
    _embed,
    _fake,
    _hybrid,
    _runner,
    _targets,
    _text,
    world,
)

CFG = RCFG.page_selection
SITE = "https://gamma.example.org"


# --- 1. page selection ---------------------------------------------------------------------------


def _pick(urls: list[str], k: int = 2, verified: tuple[str, ...] = ()) -> list[str]:
    return [c.url for c in select_pages(SITE, [MapLink(u) for u in urls], k, CFG,
                                        verified=verified).selected]


def test_article_slug_containing_about_is_not_an_about_page() -> None:
    picks = _pick([f"{SITE}/sales/ten-tips-for-writing-about-your-band", f"{SITE}/about-us"])
    assert picks == [SITE, f"{SITE}/about-us"]
    article = f"{SITE}/sales/ten-tips-for-writing-about-your-band"
    only_article = select_pages(SITE, [MapLink(article), MapLink(f"{SITE}/programs")], 2,
                                CFG).selected
    assert only_article[1].url.endswith("/programs")


def test_pages_under_news_or_qa_sections_are_news_not_programs() -> None:
    from dmvma_intel.pages import classify

    assert classify(f"{SITE}/news/new-artist-programs-announced", None, CFG)[0] == "news"
    assert classify(f"{SITE}/home/ask-sam/how-do-i-find-singing-work", None, CFG)[0] == "news"
    sel = select_pages(SITE, [MapLink(f"{SITE}/news/new-artist-programs-announced"),
                              MapLink(f"{SITE}/home/ask-sam/how-do-i-find-singing-work"),
                              MapLink(f"{SITE}/events")], 4, CFG)
    assert [c.url for c in sel.selected] == [SITE, f"{SITE}/events"]  # news is below the floor
    assert sel.rejected["below_min_score"] == 2


def test_short_slugs_still_match_and_titles_cannot_rescue_articles() -> None:
    assert _pick([f"{SITE}/our-mission"])[1].endswith("/our-mission")
    sel = select_pages(SITE, [MapLink(f"{SITE}/blog-post-number-five-of-the-year",
                                      title="About us"), MapLink(f"{SITE}/contact")], 2, CFG)
    assert [c.url for c in sel.selected] == [SITE]  # article not rescued; contact below floor
    assert sel.rejected["below_min_score"] == 2


def test_verified_candidates_fill_map_gaps_but_obey_url_rules() -> None:
    sel = select_pages(SITE, [MapLink(f"{SITE}/initiatives/career-program")], 2, CFG,
                       verified=(f"{SITE}/about-us", "https://elsewhere.example.net/about"))
    assert sel.selected[1].url == f"{SITE}/about-us"
    assert "owner-verified URL" in sel.selected[1].reason
    assert sel.rejected["off_site"] == 1


def test_lander_pages_are_never_selected_and_parking_is_detected() -> None:
    links = [MapLink(f"{SITE}/lander"), MapLink(SITE)]
    assert _pick([f"{SITE}/lander"]) == [SITE]
    assert looks_parked(links)
    assert not looks_parked([MapLink(SITE), MapLink(f"{SITE}/about")])


# --- 3. deterministic provider failures ----------------------------------------------------------


def test_scrape_all_engines_failed_is_not_retried() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"success": False, "error": "x",
                                         "code": "SCRAPE_ALL_ENGINES_FAILED"})

    client = FirecrawlClient(SecretStr("fc-" + "x" * 24), RCFG.firecrawl, timeout_seconds=5,
                             transport=httpx.MockTransport(handler))
    guard = BudgetGuard(caps={FIRECRAWL_CREDITS: 10, OPENAI_USD: 1, OPENAI_CALLS: 1})
    with pytest.raises(ProviderError) as err:
        call_with_retries(guard, RetryPolicy(sleep=lambda _: None), provider="firecrawl",
                          operation="scrape", estimate={FIRECRAWL_CREDITS: 1},
                          fn=lambda: client.scrape(SITE))
    assert not err.value.retryable and len(guard.events) == 1
    assert guard.spent(FIRECRAWL_CREDITS) == 0


# --- 4. evidence quality -------------------------------------------------------------------------


@pytest.mark.parametrize(("final", "markdown", "reason"), [
    ("https://consultancy.example.net/events", "x" * 900,
     "offsite_redirect:consultancy.example.net"),
    (f"{SITE}/", "This domain is for sale. Buy this domain today. " * 5, "parked_domain"),
    (f"{SITE}/programs/new", "Program details coming soon.", "placeholder_page"),
    ("https://www.gamma.example.org/", "A real page about our musicians. " * 30, None),
])
def test_evidence_exclusion_rules(final: str, markdown: str, reason: str | None) -> None:
    page = ScrapedPage(url=SITE, markdown=markdown, metadata={"url": final})
    assert evidence_exclusion(SITE, page, RCFG.detection) == reason


@pytest.mark.integration
def test_parked_site_is_flagged_and_not_scraped(db, world) -> None:
    fake = FakeFirecrawl({}, site_urls={"https://riverbend.example.org": [
        "https://riverbend.example.org/lander", "https://riverbend.example.org"]})
    (outcome,) = _runner(db, fake, Clock()).run(_targets(world, "river"))
    assert outcome.status == "parked_suspected"
    assert [op for op, _ in fake.calls] == ["map"]
    with session_scope(db) as s:
        flags = s.get(Organization, world["river"]).validation["research_flags"]
        assert "parked_domain_suspected" in flags
        assert s.get(Organization, world["river"]).operating_status == "unknown"  # not decided


@pytest.mark.integration
def test_offsite_redirect_is_stored_but_never_embedded(db, world, clean_env) -> None:
    fake = _fake()
    redirected = fake.scrape  # wrap: the homepage now resolves to another organization

    def scrape(url: str, *, fresh: bool = False) -> ScrapedPage:
        page = redirected(url, fresh=fresh)
        if url == "https://riverbend.example.org":
            return ScrapedPage(url=url, markdown=page.markdown, status_code=200,
                               metadata={"url": "https://consultancy.example.net/events"})
        return page

    fake.scrape = scrape  # type: ignore[method-assign]
    _runner(db, fake, Clock(), pages=2).run(_targets(world, "river", "ref"))
    with session_scope(db) as s:
        reasons = dict(s.execute(select(SourcePage.url, SourcePage.excluded_reason)
                                 .where(SourcePage.org_id == world["river"])).all())
    assert reasons["https://riverbend.example.org"].startswith("offsite_redirect")
    openai = FakeOpenAI(dims=8)
    _embed(db, openai, [world["river"], world["ref"]])
    assert not any("riverbend example org" in t.lower() for t in openai.embedded_texts)


@pytest.mark.integration
def test_historical_markers_flag_for_review_without_reclassifying(db, world) -> None:
    fake = _fake()
    fake.pages["https://riverbend.example.org"] = (
        "Archive page. The coalition was a nonprofit serving local musicians for decades.\n"
        "A partner group acquired the association and continues its awards programme.")
    _runner(db, fake, Clock(), pages=2).run(_targets(world, "river"))
    with session_scope(db) as s:
        org = s.get(Organization, world["river"])
        assert "possibly_historical" in org.validation["research_flags"]
        assert org.operating_status == "unknown"


# --- 2. map cache: truncation and corrected roots ---------------------------------------------


@pytest.mark.integration
def test_truncated_or_other_root_maps_are_not_reused(db, world) -> None:
    clock = Clock()
    root = "https://riverbend.example.org"
    with session_scope(db) as s:  # an old map that filled its 500-link limit
        store_map(s, world["river"], None, root, [MapLink(f"{root}/p{i}") for i in range(500)],
                  clock(), request_limit=500)
        store_map(s, world["lake"], None, "https://old-domain.example.org",
                  [MapLink("https://old-domain.example.org/about")], clock(), request_limit=5000)
    fake = _fake()
    _runner(db, fake, clock, pages=2).run(_targets(world, "river", "lake"))
    maps = [url for op, url in fake.calls if op == "map"]
    assert sorted(maps) == ["https://lakeside.example.org", root]  # both re-mapped
    with session_scope(db) as s:
        newest = s.scalars(select(SiteMap.request_limit).where(SiteMap.org_id == world["river"])
                           .order_by(SiteMap.id.desc())).first()
    assert newest == RCFG.firecrawl.map_limit


@pytest.mark.integration
def test_complete_maps_are_reused_under_a_larger_limit(db, world) -> None:
    clock = Clock()
    _runner(db, _fake(), clock, pages=2).run(_targets(world, "river"))
    with session_scope(db) as s:  # pretend it was mapped under the old 500 limit
        for m in s.scalars(select(SiteMap)):
            m.request_limit = 500
    fake = _fake()
    _runner(db, fake, clock, pages=2).run(_targets(world, "river"))
    assert fake.calls == []  # 5 links < 500: the result was complete, so it is reused


# --- 6. corrections and target eligibility --------------------------------------------------------


def _corrections(*orgs: OrgCorrection) -> Corrections:
    return Corrections(version="t1", recorded_by="owner", recorded_at=date(2026, 12, 20),
                       org=list(orgs))


@pytest.mark.integration
def test_website_correction_keeps_original_and_is_idempotent(db, world) -> None:
    fix = _corrections(OrgCorrection(
        name="Riverbend Music Alliance", source="owner research",
        source_url="https://registry.example.org/riverbend", website="https://www.riverbend.example.com/",
        candidate_urls=["https://www.riverbend.example.com/about-us"]))
    with session_scope(db) as s:
        first = apply_corrections(s, fix, Clock()())
    with session_scope(db) as s:
        second = apply_corrections(s, fix, Clock()())
        org = s.get(Organization, world["river"])
        org.website_url = "https://riverbend.example.org"  # what a re-ingest would restore
    with session_scope(db) as s:
        apply_corrections(s, fix, Clock()())
        org = s.get(Organization, world["river"])
        history = org.validation["website_history"]
        assert org.website_url == "https://www.riverbend.example.com"
        assert [h["url"] for h in history] == ["https://riverbend.example.org"]  # no duplicates
        assert history[0]["source"] == "owner research" and history[0]["recorded_by"] == "owner"
        assert org.validation["candidate_urls"] == ["https://www.riverbend.example.com/about-us"]
    assert "website" in first[0]["changed"] and second[0]["changed"] == []


@pytest.mark.integration
def test_corrections_reject_unknown_orgs_and_offsite_candidates(db, world) -> None:
    with session_scope(db) as s, pytest.raises(CorrectionError, match="unknown"):
        apply_corrections(s, _corrections(OrgCorrection(name="Nobody", source="x")), Clock()())
    with session_scope(db) as s, pytest.raises(CorrectionError, match="own site"):
        apply_corrections(s, _corrections(OrgCorrection(
            name="Lakeside Music Coalition", source="x",
            candidate_urls=["https://elsewhere.example.net/about"])), Clock()())


@pytest.mark.integration
def test_owner_exclusion_survives_reassessment(db, world) -> None:
    _runner(db, _fake(), Clock(), pages=2).run(_targets(world, "lake"))
    with session_scope(db) as s:
        apply_corrections(s, _corrections(OrgCorrection(
            name="Lakeside Music Coalition", source="owner", exclude_pages="umbrella site")),
            Clock()())
        reassess_stored_pages(s, RCFG)
    with session_scope(db) as s:
        reasons = set(s.scalars(select(SourcePage.excluded_reason)
                                .where(SourcePage.org_id == world["lake"])))
    assert reasons == {"owner: umbrella site"}


@pytest.mark.integration
def test_manual_and_historical_records_are_not_automated_targets(db, world) -> None:
    with session_scope(db) as s:
        s.get(Organization, world["lake"]).research_mode = "manual"
    with session_scope(db) as s:
        targets = resolve_targets(s, PRESET, max_orgs=5)
        assert [t.name for t in targets] == ["Riverbend Music Alliance", "DMV Music Alliance"]
        named = PRESET.model_copy(update={"orgs": "list", "include_reference": False})
        with pytest.raises(TargetError, match="manual research"):
            resolve_targets(s, named, names=["Lakeside Music Coalition"], max_orgs=5)
        s.get(Organization, world["river"]).operating_status = "historical"
        s.flush()
        with pytest.raises(TargetError, match="historical"):
            resolve_targets(s, named, names=["Riverbend Music Alliance"], max_orgs=5)


# --- 5. hybrid v2 ----------------------------------------------------------------------------


@pytest.mark.integration
def test_stale_or_excluded_evidence_gives_rule_only_rows_and_keeps_old_versions(
        db, world, clean_env) -> None:
    clock = Clock()
    ids = [world["river"], world["lake"]]
    _runner(db, _fake(), clock, pages=2).run(_targets(world, "river", "lake", "ref"))
    _embed(db, FakeOpenAI(dims=8), [*ids, world["ref"]])
    with session_scope(db) as s:  # an earlier version's row must survive
        s.add(RankingResult(org_id=world["river"], version="hybrid-v1-provisional",
                            method="hybrid", score=1.5, coverage=1.0))
    assert {r["method"] for r in _hybrid(db, ids)} == {"hybrid"}

    with session_scope(db) as s:  # exclude lake's pages: its stored vector is now stale
        apply_corrections(s, _corrections(OrgCorrection(
            name="Lakeside Music Coalition", source="owner", exclude_pages="not representative")),
            clock())
        s.get(Organization, world["river"]).operating_status = "historical"
    results = {r["org_id"]: r for r in _hybrid(db, ids)}
    for org in ("river", "lake"):
        row = results[world[org]]
        assert row["method"] == "rule_only" and row["score"] is None
        assert row["semantic_cosine"] is None and row["rule_score"] is not None
    assert "operating_status_historical" in results[world["river"]]["flags"]
    assert any(f.startswith("excluded:owner") for f in results[world["lake"]]["flags"])
    assert _count(db, RankingResult) == 3  # v1 row kept beside two v2 rows


@pytest.mark.integration
def test_reference_vector_must_match_current_reference_text(db, world, clean_env) -> None:
    clock = Clock()
    _runner(db, _fake(), clock, pages=2).run(_targets(world, "river", "ref"))
    _embed(db, FakeOpenAI(dims=8), [world["river"], world["ref"]])
    clock.advance(RCFG.cache.page_ttl_days + 1)
    fake = _fake()
    fake.pages["https://reference.example.org/about"] = _text("corrected about page")
    _runner(db, fake, clock, pages=2).run(_targets(world, "ref"))
    from dmvma_intel.semantic import MissingReference

    with pytest.raises(MissingReference):  # old reference vector is stale until re-embedded
        _hybrid(db, [world["river"]])
    _embed(db, FakeOpenAI(dims=8), [world["river"], world["ref"]])
    assert _hybrid(db, [world["river"]])[0]["method"] == "hybrid"


def test_config_versions_bumped() -> None:
    cfg = load_research_config()
    assert cfg.version == "research-v2.1" and cfg.hybrid.version == "hybrid-v2-provisional"
    assert cfg.firecrawl.map_limit == 5000 and "lander" in cfg.page_selection.excluded_segments


# --- research-v2.1 (before run B) --------------------------------------------------------------


@pytest.mark.integration
def test_verified_urls_are_requested_exactly_as_given(db, world) -> None:
    with session_scope(db) as s:
        apply_corrections(s, _corrections(OrgCorrection(
            name="Lakeside Music Coalition", source="owner",
            candidate_urls=["https://lakeside.example.org/about-us/"])), Clock()())
        target = resolve_targets(s, PRESET.model_copy(update={"orgs": "list",
                                                              "include_reference": False}),
                                 names=["Lakeside Music Coalition"], max_orgs=5)
    fake = _fake()
    fake.pages["https://lakeside.example.org/about-us/"] = fake.pages.pop(
        "https://lakeside.example.org/about-us")
    fake.site_urls["https://lakeside.example.org"] = ["https://lakeside.example.org/events"]
    (outcome,) = _runner(db, fake, Clock(), pages=2).run(target)
    assert ("scrape", "https://lakeside.example.org/about-us/") in fake.calls
    assert [p.status for p in outcome.pages] == ["new", "new"]


@pytest.mark.integration
def test_recent_404_is_not_requested_again(db, world) -> None:
    clock = Clock()
    fake = _fake()
    del fake.pages["https://riverbend.example.org/about"]
    _runner(db, fake, clock, pages=2).run(_targets(world, "river"))
    assert ("scrape", "https://riverbend.example.org/about") in fake.calls
    clock.advance(0.01)
    again = _fake()
    (outcome,) = _runner(db, again, clock, pages=2).run(_targets(world, "river"))
    assert ("scrape", "https://riverbend.example.org/about") not in again.calls
    assert outcome.selection["rejected"]["known_not_found"] == 1
    assert [p.url for p in outcome.pages] == ["https://riverbend.example.org",
                                              "https://riverbend.example.org/programs"]


@pytest.mark.integration
def test_saturated_semantic_thresholds_are_flagged(db, world, clean_env) -> None:
    from dmvma_intel.ranking import load_ranking_config
    from dmvma_intel.semantic import hybrid_rank

    _runner(db, _fake(), Clock(), pages=2).run(_targets(world, "river", "lake", "ref"))
    _embed(db, FakeOpenAI(dims=8), [world["river"], world["lake"], world["ref"]])
    ids = [world["river"], world["lake"]]

    def run(thresholds: tuple[float, float, float]) -> list[RankingResult]:
        hcfg = RCFG.hybrid.model_copy(update={"cosine_thresholds": thresholds})
        hybrid_rank(db, load_ranking_config(), hcfg, APP.models.embedding, ids,
                    RCFG.embedding, APP.models.max_input_chars_per_page)
        with session_scope(db) as s:
            return list(s.scalars(select(RankingResult)))

    saturated = run((-1.0, -1.0, -1.0))  # every cosine clears every threshold -> all score 3
    assert {r.method for r in saturated} == {"hybrid"}
    assert all(r.explanation["thresholds_saturated"] is True for r in saturated)
    assert all(r.explanation["operational_ranking"].startswith("rules-v2") for r in saturated)
    assert all(r.semantic_cosine is not None for r in saturated)  # raw cosine preserved

    low, high = sorted(r.semantic_cosine for r in saturated)
    separated = run(((low + high) / 2, 2.0, 2.0))  # one org scores 1, the other 0
    assert {r.criterion_scores["semantic_similarity"]["score"] for r in separated} == {0, 1}
    assert all(r.explanation["thresholds_saturated"] is False for r in separated)


@pytest.mark.integration
def test_successor_and_supplementary_roles_are_recorded_with_dates(db, world) -> None:
    fix = Corrections(version="t2", recorded_by="owner", recorded_at=date(2026, 12, 20), org=[
        OrgCorrection(name="Riverbend Music Alliance", source="archive site",
                      operating_status="historical", successor="Lakeside Music Coalition",
                      verified_on=date(2026, 12, 19)),
        OrgCorrection(name="Lakeside Music Coalition", source="owner",
                      benchmark_role="supplementary", successor_of="Riverbend Music Alliance")])
    with session_scope(db) as s:
        apply_corrections(s, fix, Clock()())
    with session_scope(db) as s:
        river, lake = s.get(Organization, world["river"]), s.get(Organization, world["lake"])
        assert river.operating_status == "historical"
        assert river.validation["successor"] == "Lakeside Music Coalition"
        assert river.validation["corrections"][0]["verified_on"] == "2026-12-19"
        assert lake.validation["benchmark_role"] == "supplementary"
        assert lake.validation["corrections"][0]["verified_on"] == "2026-12-20"  # defaults
        assert lake.tier is None and lake.is_shortlisted  # classification/shortlist untouched


@pytest.mark.integration
def test_owner_exclusion_is_scoped_to_the_old_domain(db, world) -> None:
    _runner(db, _fake(), Clock(), pages=2).run(_targets(world, "lake"))
    fix = _corrections(OrgCorrection(
        name="Lakeside Music Coalition", source="owner", website="https://lakeside.example.com",
        exclude_pages="old site belongs to someone else", exclude_domain="lakeside.example.org"))
    with session_scope(db) as s:
        apply_corrections(s, fix, Clock()())
        s.add(SourcePage(org_id=world["lake"], url="https://lakeside.example.com/about",
                         normalized_url="https://lakeside.example.com/about",
                         discovered_via="map"))
    with session_scope(db) as s:
        apply_corrections(s, fix, Clock()())  # re-applying must not catch the new site's pages
        reasons = dict(s.execute(select(SourcePage.url, SourcePage.excluded_reason)
                                 .where(SourcePage.org_id == world["lake"])).all())
    assert reasons["https://lakeside.example.com/about"] is None
    assert reasons["https://lakeside.example.org"].startswith("owner:")


@pytest.mark.integration
def test_changed_text_marks_embedding_stale_and_excludes_it(db, world, clean_env) -> None:
    clock = Clock()
    _runner(db, _fake(), clock, pages=2).run(_targets(world, "river", "ref"))
    _embed(db, FakeOpenAI(dims=8), [world["river"], world["ref"]])
    assert _hybrid(db, [world["river"]])[0]["method"] == "hybrid"
    clock.advance(RCFG.cache.page_ttl_days + 1)
    fake = _fake()
    fake.pages["https://riverbend.example.org/about"] = _text("rewritten mission statement")
    _runner(db, fake, clock, pages=2).run(_targets(world, "river"))  # no re-embedding
    (row,) = _hybrid(db, [world["river"]])
    assert row["method"] == "rule_only" and row["score"] is None
    assert row["semantic_cosine"] is None and "embedding_stale" in row["flags"]
    with session_scope(db) as s:
        stored = s.scalar(select(RankingResult).where(RankingResult.org_id == world["river"]))
    assert "STALE" in stored.explanation["semantic"]["note"]
