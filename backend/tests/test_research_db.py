"""Integration: research pipeline, caches, recovery, embeddings and hybrid ranking against
the dedicated test Postgres. Fictional organizations on reserved example domains only."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from dmvma_intel import semantic
from dmvma_intel.budget import FIRECRAWL_CREDITS, OPENAI_CALLS, OPENAI_USD, BudgetGuard
from dmvma_intel.clients import FakeFirecrawl, FakeOpenAI, InternalDataBlocked
from dmvma_intel.config import RunPreset, load_app_config, load_research_config
from dmvma_intel.db import session_scope
from dmvma_intel.models import (
    ChunkEmbedding,
    ContentSnapshot,
    Organization,
    OrgEmbedding,
    RankingResult,
    SiteMap,
    SourcePage,
    UsageRecord,
)
from dmvma_intel.normalize import normalize_name
from dmvma_intel.ranking import load_ranking_config
from dmvma_intel.research import (
    Freshness,
    ResearchRunner,
    Target,
    TargetError,
    UsageRecorder,
    resolve_targets,
    spent_for_run,
    start_run,
    summarize,
)
from dmvma_intel.retry import ProviderError, RetryPolicy
from dmvma_intel.robots import RobotsPolicy, allow_all_fetcher
from dmvma_intel.semantic import MissingReference, embed_orgs, hybrid_rank

pytestmark = pytest.mark.integration
APP = load_app_config()
RCFG = load_research_config()
CAPS = {FIRECRAWL_CREDITS: 100.0, OPENAI_USD: 1.0, OPENAI_CALLS: 10.0}
INTERNAL_MARKER = "CONFIDENTIAL-INTERNAL-NOTE-7731"

R, L, D = ("https://riverbend.example.org", "https://lakeside.example.org",
           "https://reference.example.org")
SITES = {
    R: [f"{R}/about", f"{R}/programs", f"{R}/donate", f"{R}/login"],
    L: [f"{L}/about-us", f"{L}/events"],
    D: [f"{D}/about"],
}


def _text(topic: str) -> str:
    return (f"The {topic} page describes a fictional music organization in detail.\n"
            f"Volunteers organize {topic} activities for local musicians every month.\n"
            f"Footer text repeated on every page of this site for testing")


def _pages() -> dict[str, str]:
    pages = {}
    for home, links in SITES.items():
        for url in [home, *links]:
            pages[url] = _text(url.rsplit("/", 1)[-1].replace(".", " "))
    return pages


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 20, 12, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, days: float) -> None:
        self.now += timedelta(days=days)


@pytest.fixture
def world(db) -> dict[str, int]:
    def org(s, name: str, website: str, **kw) -> int:
        row = Organization(canonical_name=name, normalized_name=normalize_name(name),
                           website_url=website, geo_scope="dmv", **kw)
        s.add(row)
        s.flush()
        return row.id

    with session_scope(db) as s:
        return {
            "river": org(s, "Riverbend Music Alliance", R, is_shortlisted=True,
                         relevance_score=2.5, ranking_version="rules-v2",
                         mission=f"Nonprofit music alliance for artist careers {INTERNAL_MARKER}",
                         audience="musicians and music industry professionals",
                         org_type="nonprofit alliance", programs="showcases; workshops",
                         inventory_row={"notes": INTERNAL_MARKER}),
            "lake": org(s, "Lakeside Music Coalition", L, is_shortlisted=True,
                        relevance_score=2.0, ranking_version="rules-v2",
                        mission="Coalition of music businesses running advocacy campaigns",
                        audience="artists", org_type="music industry association"),
            "ref": org(s, "DMV Music Alliance", D, is_reference=True),
            "flagged": org(s, "Flagged Fund", "https://flagged.example.org",
                           data_conflicts=[{"field": "self_reference"}]),
        }


def _targets(world, *names: str) -> list[Target]:
    sites = {"river": R, "lake": L, "ref": D}
    return [Target(world[n], n, sites[n], is_reference=n == "ref") for n in names]


def _runner(db, fake, clock, *, pages: int = 3, credits: float = 100, refresh: bool = False,
            run_id: int | None = None, dry: bool = False, robots=None, workers: int = 2,
            guard: BudgetGuard | None = None, started: datetime | None = None) -> ResearchRunner:
    guard = guard or BudgetGuard(caps=CAPS | {FIRECRAWL_CREDITS: credits}, safety_margin=0.15,
                                 dry_run=dry,
                                 on_usage=UsageRecorder(db, run_id) if run_id else None)
    return ResearchRunner(
        db, fake, guard, RetryPolicy(sleep=lambda _: None, jitter=lambda: 0.0), RCFG, APP,
        run_id=run_id, pages_per_org=pages,
        freshness=Freshness.for_run(RCFG, clock(), refresh=refresh, run_started=started),
        refresh=refresh, robots=robots or RobotsPolicy(allow_all_fetcher, ["test-agent"]),
        max_workers=workers, sleep=lambda _: None, clock=clock)


def _fake(**kwargs) -> FakeFirecrawl:
    return FakeFirecrawl(_pages(), site_urls=dict(SITES), **kwargs)


def _count(db, model, *where) -> int:
    with session_scope(db) as s:
        return s.scalar(select(func.count()).select_from(model).where(*where))


def _run_id(db) -> int:
    return start_run(db, kind="research", dry_run=False, config={}, caps=CAPS)


# --- Research, caching and change detection ----------------------------------------------------


def test_first_run_stores_maps_selection_snapshots_and_usage(db, world) -> None:
    fake, clock, run_id = _fake(), Clock(), _run_id(db)
    runner = _runner(db, fake, clock, run_id=run_id)
    outcomes = runner.run(_targets(world, "river", "lake"))

    assert {o.status for o in outcomes} == {"ok"}
    scraped = [url for op, url in fake.calls if op == "scrape"]
    assert sorted(scraped) == sorted([R, f"{R}/about", f"{R}/programs",
                                      L, f"{L}/about-us", f"{L}/events"])
    assert f"{R}/login" not in scraped  # access-restricted pages are never requested
    assert _count(db, SiteMap) == 2 and _count(db, ContentSnapshot) == 6
    with session_scope(db) as s:
        ranks = s.execute(select(SourcePage.url, SourcePage.selection_rank,
                                 SourcePage.selection_reason, SourcePage.fetch_status)
                          .where(SourcePage.org_id == world["river"])
                          .order_by(SourcePage.selection_rank)).all()
        usage = s.scalars(select(UsageRecord).where(UsageRecord.run_id == run_id)).all()
    assert [(u, r) for u, r, _, _ in ranks] == [(R, 1), (f"{R}/about", 2), (f"{R}/programs", 3)]
    assert all(reason and status == "ok" for _, _, reason, status in ranks)
    assert len(usage) == 8 and sum(u.credits for u in usage) == 8
    assert all(u.org_id in (world["river"], world["lake"]) and u.target for u in usage)
    assert spent_for_run(db, run_id)[FIRECRAWL_CREDITS] == 8
    assert summarize(db, run_id, outcomes, runner.guard)["cache_hit_rate"] == 0


def test_second_run_is_served_from_cache_without_requests(db, world) -> None:
    clock = Clock()
    _runner(db, _fake(), clock).run(_targets(world, "river", "lake"))
    fake = _fake()
    runner = _runner(db, fake, clock)
    outcomes = runner.run(_targets(world, "river", "lake"))
    assert fake.calls == []
    assert {p.status for o in outcomes for p in o.pages} == {"cached"}
    assert summarize(db, None, outcomes, runner.guard)["cache_hit_rate"] == 1.0
    assert runner.guard.spent(FIRECRAWL_CREDITS) == 0


def test_expired_cache_detects_unchanged_and_changed_content(db, world) -> None:
    clock = Clock()
    _runner(db, _fake(), clock).run(_targets(world, "river"))
    clock.advance(RCFG.cache.page_ttl_days + 1)
    fake = _fake()
    fake.pages[f"{R}/about"] = _text("rewritten about")
    outcomes = _runner(db, fake, clock).run(_targets(world, "river"))

    statuses = {p.url: p.status for p in outcomes[0].pages}
    assert statuses == {R: "unchanged", f"{R}/about": "changed", f"{R}/programs": "unchanged"}
    assert ("map", R) in fake.calls
    assert _count(db, SiteMap) == 1          # same link set: refreshed, not duplicated
    assert _count(db, ContentSnapshot) == 4  # 3 originals kept + 1 new version
    with session_scope(db) as s:
        history = s.scalars(select(ContentSnapshot.last_seen_at).join(SourcePage).where(
            SourcePage.url == f"{R}/programs")).all()
    assert history == [clock.now]


def test_refresh_ignores_fresh_cache(db, world) -> None:
    clock = Clock()
    _runner(db, _fake(), clock).run(_targets(world, "river"))
    clock.advance(0.01)  # a refresh run starts after the content it ignores was stored
    fake = _fake()
    _runner(db, fake, clock, refresh=True).run(_targets(world, "river"))
    assert Counter(op for op, _ in fake.calls) == {"map": 1, "scrape": 3}
    assert _count(db, ContentSnapshot) == 3  # identical content is not stored twice


def test_partial_failures_do_not_stop_the_run(db, world) -> None:
    transient = [ProviderError("busy", status=503, retryable=True) for _ in range(3)]
    fake = _fake(errors={L: transient,  # map fails after retries → homepage only
                         f"{R}/about": [ProviderError("forbidden", status=403)]})
    del fake.pages[f"{R}/programs"]  # target page returns 404
    outcomes = {o.name: o for o in _runner(db, fake, Clock()).run(_targets(world, "river",
                                                                           "lake"))}
    river, lake = outcomes["river"], outcomes["lake"]
    assert river.status == "partial"
    assert {p.url: p.status for p in river.pages} == {
        R: "new", f"{R}/about": "error", f"{R}/programs": "not_found"}
    assert lake.map_source == "failed" and lake.status == "ok"
    assert [p.url for p in lake.pages] == [L]
    assert Counter(url for op, url in fake.calls if op == "map")[L] == 3  # 1 + 2 retries
    with session_scope(db) as s:
        status = dict(s.execute(select(SourcePage.url, SourcePage.fetch_status)).all())
    assert status[f"{R}/about"] == "error" and status[f"{R}/programs"] == "not_found"


def test_budget_cap_stops_before_overspending(db, world) -> None:
    fake = _fake()
    runner = _runner(db, fake, Clock(), credits=4, workers=1)
    outcomes = runner.run(_targets(world, "river", "lake"))
    assert runner.stop_reason and runner.stop_reason.startswith("budget")
    assert runner.guard.spent(FIRECRAWL_CREDITS) <= 4
    assert len(fake.calls) == runner.guard.spent(FIRECRAWL_CREDITS)
    assert {o.status for o in outcomes} & {"stopped_budget", "not_started"}


def test_fatal_provider_error_halts_the_run(db, world) -> None:
    fake = _fake(errors={R: [ProviderError("no credits", status=402, fatal=True)]})
    runner = _runner(db, fake, Clock(), workers=1)
    outcomes = runner.run(_targets(world, "river", "lake"))
    assert runner.stop_reason.startswith("fatal")
    assert [o.status for o in outcomes] == ["stopped_fatal", "not_started"]
    assert fake.calls == [("map", R)]


def test_interrupted_run_resumes_without_repeating_work(db, world) -> None:
    clock, run_id = Clock(), _run_id(db)
    first = _fake()
    stopped = _runner(db, first, clock, credits=4, run_id=run_id, workers=1)
    stopped.run(_targets(world, "river", "lake"))
    assert stopped.stop_reason

    spent = spent_for_run(db, run_id)
    assert spent[FIRECRAWL_CREDITS] == len(first.calls)
    guard = BudgetGuard(caps=CAPS, safety_margin=0.15, on_usage=UsageRecorder(db, run_id))
    guard.preload(spent)
    second = _fake()
    outcomes = _runner(db, second, clock, run_id=run_id, guard=guard, workers=1).run(
        _targets(world, "river", "lake"))

    assert {o.status for o in outcomes} == {"ok"}
    calls = Counter(first.calls + second.calls)
    assert all(n == 1 for n in calls.values())  # nothing was requested twice
    assert len(calls) == 8 and guard.spent(FIRECRAWL_CREDITS) == 8
    assert _count(db, ContentSnapshot) == 6


def test_robots_disallow_is_respected(db, world) -> None:
    def fetch(url: str) -> tuple[int | None, str]:
        if url.startswith(L):
            return 200, "User-agent: *\nDisallow: /\n"
        return 200, "User-agent: *\nDisallow: /programs\n"

    fake = _fake()
    outcomes = {o.name: o for o in _runner(db, fake, Clock(),
                                           robots=RobotsPolicy(fetch, ["test-agent"])).run(
        _targets(world, "river", "lake"))}
    assert outcomes["lake"].status == "robots_disallowed"
    assert not any(url.startswith(L) for _, url in fake.calls)
    assert ("scrape", f"{R}/programs") not in fake.calls
    assert {p.url: p.status for p in outcomes["river"].pages}[f"{R}/programs"] == \
        "robots_disallowed"


def test_dry_run_makes_no_requests_and_no_research_writes(db, world) -> None:
    runner = _runner(db, None, Clock(), dry=True)
    outcomes = runner.run(_targets(world, "river", "lake", "ref"))
    assert {o.status for o in outcomes} == {"planned"}
    assert runner.guard.spent(FIRECRAWL_CREDITS) == 3 * (1 + 3)  # map + 3 pages each
    assert _count(db, SiteMap) == _count(db, SourcePage) == _count(db, ContentSnapshot) == 0


def test_dry_run_after_a_run_plans_only_missing_pages(db, world) -> None:
    clock = Clock()
    _runner(db, _fake(), clock, pages=2).run(_targets(world, "river", "lake"))
    planner = _runner(db, None, clock, pages=3, dry=True)
    planner.run(_targets(world, "river", "lake"))
    assert planner.guard.spent(FIRECRAWL_CREDITS) == 2  # maps and first 2 pages cached


# --- Targets -----------------------------------------------------------------------------------

PRESET = RunPreset(kind="shortlist_validation", description="t", orgs="shortlist",
                   include_reference=True, pages_per_org=2, max_firecrawl_credits=1,
                   max_openai_usd=0, max_openai_calls=0, embeddings=False)


def test_shortlist_targets_include_reference_and_exclude_flagged_records(db, world) -> None:
    with session_scope(db) as s:
        targets = resolve_targets(s, PRESET, max_orgs=5)
    assert [t.name for t in targets] == ["Riverbend Music Alliance", "Lakeside Music Coalition",
                                         "DMV Music Alliance"]
    assert targets[-1].is_reference
    with session_scope(db) as s:
        s.get(Organization, world["flagged"]).is_shortlisted = True
    with session_scope(db) as s, pytest.raises(TargetError, match="Excluded"):
        resolve_targets(s, PRESET, max_orgs=5)


def test_pilot_targets_by_name_and_limits(db, world) -> None:
    pilot = PRESET.model_copy(update={"orgs": "pilot", "include_reference": False})
    with session_scope(db) as s:
        found = resolve_targets(s, pilot, pilot_names=["Lakeside Music Coalition Inc."],
                                max_orgs=5)
        assert [t.org_id for t in found] == [world["lake"]]
        with pytest.raises(TargetError, match="not found"):
            resolve_targets(s, pilot, pilot_names=["Nonexistent Org"], max_orgs=5)
        with pytest.raises(TargetError, match="Excluded"):
            resolve_targets(s, pilot, pilot_names=["Flagged Fund"], max_orgs=5)
        with pytest.raises(TargetError, match="limit"):
            resolve_targets(s, PRESET, max_orgs=2)


# --- Embeddings and hybrid ranking ---------------------------------------------------------


def _embed(db, openai, ids, *, dry: bool = False, settings=None) -> semantic.EmbedReport:
    from dmvma_intel.config import Settings

    guard = BudgetGuard(caps=CAPS, safety_margin=0.15, dry_run=dry)
    return embed_orgs(db, openai, guard, RetryPolicy(sleep=lambda _: None), settings or
                      Settings(_env_file=None), APP, RCFG.embedding, ids)


def test_embeddings_are_cached_by_content_hash(db, world, clean_env) -> None:
    clock = Clock()
    ids = [world["river"], world["lake"], world["ref"]]
    _runner(db, _fake(), clock, pages=2).run(_targets(world, "river", "lake", "ref"))
    openai = FakeOpenAI(dims=8)
    first = _embed(db, openai, ids)
    assert first.chunks_embedded == first.chunks_total > 0 and first.org_vectors_new == 3
    assert _count(db, OrgEmbedding) == 3

    second = _embed(db, openai, ids)
    assert len(openai.calls) == first.requests  # nothing new was sent
    assert second.chunks_cached == second.chunks_total and second.org_vectors_new == 0

    clock.advance(RCFG.cache.page_ttl_days + 1)
    fake = _fake()
    fake.pages[f"{L}/about-us"] = _text("completely new coalition story")
    _runner(db, fake, clock, pages=2).run(_targets(world, "lake"))
    third = _embed(db, openai, ids)
    assert 0 < third.chunks_embedded < third.chunks_total  # only the changed text
    assert third.org_vectors_new == 1 and _count(db, OrgEmbedding) == 4


def test_only_public_snapshot_text_is_sent_to_openai(db, world, clean_env) -> None:
    _runner(db, _fake(), Clock(), pages=2).run(_targets(world, "river", "ref"))
    openai = FakeOpenAI(dims=8)
    _embed(db, openai, [world["river"], world["ref"]])
    with session_scope(db) as s:
        snapshots = " ".join(s.scalars(select(ContentSnapshot.markdown)))
    assert openai.embedded_texts
    assert not any(INTERNAL_MARKER in t for t in openai.embedded_texts)
    assert all(line in snapshots for t in openai.embedded_texts for line in t.split("\n"))


def test_gate_is_checked_before_any_embedding_request(db, world, clean_env, monkeypatch) -> None:
    _runner(db, _fake(), Clock(), pages=2).run(_targets(world, "river"))

    def blocked(origin, settings) -> None:
        raise InternalDataBlocked("blocked for test")

    monkeypatch.setattr(semantic, "ensure_external_allowed", blocked)
    openai = FakeOpenAI(dims=8)
    with pytest.raises(InternalDataBlocked):
        _embed(db, openai, [world["river"]])
    assert openai.calls == []


def test_embedding_dry_run_plans_cost_without_requests(db, world, clean_env) -> None:
    _runner(db, _fake(), Clock(), pages=2).run(_targets(world, "river"))
    report = _embed(db, None, [world["river"]], dry=True)
    assert report.requests == 1 and report.chunks_planned > 0 and report.est_tokens_planned > 0
    assert _count(db, ChunkEmbedding) == 0


def _hybrid(db, ids):
    return hybrid_rank(db, load_ranking_config(), RCFG.hybrid, APP.models.embedding, ids,
                       RCFG.embedding, APP.models.max_input_chars_per_page)


def test_hybrid_ranking_requires_reference_and_separates_rule_only_rows(db, world,
                                                                       clean_env) -> None:
    ids = [world["river"], world["lake"]]
    with pytest.raises(MissingReference):
        _hybrid(db, ids)

    _runner(db, _fake(), Clock(), pages=2).run(_targets(world, "river", "ref"))  # lake: no text
    _embed(db, FakeOpenAI(dims=8), [world["river"], world["ref"]])
    with session_scope(db) as s:
        lake = s.get(Organization, world["lake"])
        lake.tier, lake.tier_source = "potential_partner", "manual"
    results = {r["org_id"]: r for r in _hybrid(db, ids)}
    _hybrid(db, ids)  # idempotent upsert

    river, lake = results[world["river"]], results[world["lake"]]
    assert river["method"] == "hybrid" and river["semantic_cosine"] is not None
    assert river["research_coverage"] == 1.0
    # Missing evidence: NULL similarity, NULL hybrid score, rules-v2 score kept unchanged.
    assert lake["method"] == "rule_only" and lake["semantic_cosine"] is None
    assert lake["score"] is None and lake["rule_score"] == 2.0
    assert lake["research_coverage"] == 0.0 and "no_pages_researched" in lake["flags"]
    assert lake["tier"] == "potential_partner"  # manual tier wins
    assert _count(db, RankingResult) == 2
    with session_scope(db) as s:
        row = s.scalar(select(RankingResult).where(RankingResult.org_id == world["lake"]))
    assert row.score is None and row.rule_score == 2.0
    assert row.explanation["provisional"] is True and row.explanation["method"] == "rule_only"
    assert row.explanation["stage_a"]["version"] == "rules-v2"
