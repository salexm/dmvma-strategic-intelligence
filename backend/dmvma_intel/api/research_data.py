"""Organizations, overview and research operations: read-only queries."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, get_args

from sqlalchemy import Select, and_, case, func, select
from sqlalchemy.orm import Session

from dmvma_intel.api import schemas as out
from dmvma_intel.api.deps import Context
from dmvma_intel.api.errors import not_found
from dmvma_intel.api.evidence_data import published_findings
from dmvma_intel.api.recommendation_data import recommendation_views
from dmvma_intel.benchmark import PeerBenchmark, build_peer_benchmark
from dmvma_intel.config import load_research_config
from dmvma_intel.models import (
    TIERS,
    ContentSnapshot,
    Finding,
    Organization,
    ResearchRun,
    SourcePage,
    UsageRecord,
)
from dmvma_intel.report import safe_url

Counts = list[tuple[int, str, str, int]]
BENCHMARK_NOTES = [
    "\"Not known\" means there is no approved evidence. It does not mean the organization does "
    "nothing in that area.",
    "Breadth shows how many practices an organization describes, not how good they are.",
    "All sources are the organizations' own websites, so confidence is never high.",
    "Organizations are not ranked against each other.",
]


def visible_counts(session: Session) -> Counts:
    """Aggregates from a database function, so viewers get totals without seeing drafts."""
    counts = func.finding_counts().table_valued("org_id", "capability_area", "review_status", "n")
    return [tuple(r) for r in session.execute(select(counts))]


def peer_benchmark(ctx: Context, counts: Counts | None = None) -> PeerBenchmark:
    return build_peer_benchmark(ctx.session, ctx.evidence, ctx.config,
                                visible_counts(ctx.session) if counts is None else counts)


def benchmark(ctx: Context) -> out.Benchmark:
    bench = peer_benchmark(ctx)
    return out.Benchmark.model_validate(bench.model_dump() | {"notes": BENCHMARK_NOTES})


# --- Organizations ----------------------------------------------------------------------------

SortKey = Literal["rank", "name", "findings"]


def _organization_query() -> tuple[Select[Any], dict[str, Any]]:
    counts = func.finding_counts().table_valued("org_id", "capability_area", "review_status", "n")
    findings = (select(counts.c.org_id, func.sum(counts.c.n).label("total"),
                       func.sum(case((counts.c.review_status == "approved", counts.c.n),
                                     else_=0)).label("approved"))
                .group_by(counts.c.org_id).subquery())
    pages = (select(SourcePage.org_id, func.count(SourcePage.id.distinct()).label("n"),
                    func.max(ContentSnapshot.last_seen_at).label("last_seen"))
             .join(ContentSnapshot, ContentSnapshot.page_id == SourcePage.id)
             .where(SourcePage.excluded_reason.is_(None))
             .group_by(SourcePage.org_id).subquery())
    ranks = (select(Organization.id.label("id"),
                    func.rank().over(order_by=Organization.relevance_score.desc()).label("rank"))
             .where(Organization.is_reference.is_(False),
                    Organization.relevance_score.is_not(None),
                    Organization.tier.is_not(None)).subquery())
    total = func.coalesce(findings.c.total, 0)
    approved = func.coalesce(findings.c.approved, 0)
    collected = func.coalesce(pages.c.n, 0)
    status = case((approved > 0, "reviewed"), (total > 0, "awaiting_review"),
                  (collected > 0, "pages_collected"),
                  (Organization.research_mode == "manual", "manual_research"),
                  else_="not_researched")
    query = (select(Organization.id, Organization.canonical_name, Organization.website_url,
                    Organization.location_raw, Organization.geo_scope, Organization.org_type,
                    Organization.tier, ranks.c.rank, Organization.relevance_score,
                    Organization.relevance_coverage, Organization.is_shortlisted,
                    Organization.operating_status, status.label("research_status"),
                    collected.label("pages"), total.label("total"), approved.label("approved"),
                    pages.c.last_seen)
             .outerjoin(findings, findings.c.org_id == Organization.id)
             .outerjoin(pages, pages.c.org_id == Organization.id)
             .outerjoin(ranks, ranks.c.id == Organization.id)
             .where(Organization.is_reference.is_(False)))
    return query, {"status": status, "total": total, "rank": ranks.c.rank}


def _summary(r: Any) -> dict[str, Any]:
    return dict(
        id=r.id, name=r.canonical_name, website=safe_url(r.website_url), location=r.location_raw,
        geo_scope=r.geo_scope, org_type=r.org_type, tier=r.tier, rank=r.rank,
        relevance_score=r.relevance_score, relevance_coverage=r.relevance_coverage,
        shortlisted=r.is_shortlisted, operating_status=r.operating_status,
        research_status=r.research_status, pages_collected=r.pages, findings_collected=r.total,
        findings_approved=r.approved, last_seen=r.last_seen)


def organizations(ctx: Context, *, q: str | None, tiers: Sequence[str], geo: Sequence[str],
                  research: Sequence[str], shortlisted: bool | None, sort: SortKey,
                  page: int, page_size: int) -> out.Page[out.OrganizationSummary]:
    query, parts = _organization_query()
    if q:  # autoescape: % and _ in a search box are ordinary characters
        query = query.where(Organization.canonical_name.icontains(q, autoescape=True)
                            | func.array_to_string(Organization.aliases, "\n")
                            .icontains(q, autoescape=True))
    if tiers:
        query = query.where(func.coalesce(Organization.tier, "unclassified").in_(tiers))
    if geo:
        query = query.where(Organization.geo_scope.in_(geo))
    if research:
        query = query.where(parts["status"].in_(research))
    if shortlisted is not None:
        query = query.where(Organization.is_shortlisted.is_(shortlisted))
    total = ctx.session.scalar(select(func.count()).select_from(query.subquery())) or 0
    order = {"rank": parts["rank"].asc().nulls_last(), "findings": parts["total"].desc(),
             "name": Organization.canonical_name.asc()}[sort]
    rows = ctx.session.execute(query.order_by(order, Organization.canonical_name, Organization.id)
                               .limit(page_size).offset((page - 1) * page_size))
    return out.Page[out.OrganizationSummary](
        items=[out.OrganizationSummary(**_summary(r)) for r in rows],
        total=total, page=page, page_size=page_size)


def organization(ctx: Context, org_id: int) -> out.OrganizationProfile:
    query, _ = _organization_query()
    row = ctx.session.execute(query.where(Organization.id == org_id)).one_or_none()
    if row is None:
        raise not_found("Organization")
    extra = ctx.session.execute(select(
        Organization.aliases, Organization.mission, Organization.audience, Organization.programs,
        Organization.ranking_version, Organization.criterion_scores,
        Organization.relevance_explanation).where(Organization.id == org_id)).one()
    seen = (select(ContentSnapshot.page_id, func.max(ContentSnapshot.last_seen_at).label("at"))
            .group_by(ContentSnapshot.page_id).subquery())
    pages = ctx.session.execute(
        select(SourcePage.url, SourcePage.page_type, SourcePage.fetch_status,
               SourcePage.excluded_reason, seen.c.at)
        .outerjoin(seen, seen.c.page_id == SourcePage.id).where(SourcePage.org_id == org_id)
        .order_by(SourcePage.selection_rank.asc().nulls_last(), SourcePage.id))
    cells = [c for c in peer_benchmark(ctx).cells if c.org_id == org_id]
    notes = []
    if not cells:
        notes.append("No findings have been collected for this organization. That is a research "
                     "gap, not a sign of weakness.")
    if row.operating_status == "historical":
        notes.append("This organization is recorded as historical and is not compared as an "
                     "active peer.")
    criteria = [out.RankingCriterion(
        criterion=name, score=c.get("score"), weight=c.get("weight") or 0,
        evidence=[str(e) for e in c.get("evidence") or []], note=c.get("note") or None)
        for name, c in (extra.criterion_scores or {}).items() if c.get("weight")]
    return out.OrganizationProfile(
        **_summary(row), aliases=extra.aliases, mission=extra.mission, audience=extra.audience,
        programs=extra.programs, ranking_version=extra.ranking_version,
        tier_reason=(extra.relevance_explanation or {}).get("tier_reason"), criteria=criteria,
        capabilities=[out.CapabilityCell.model_validate(c.model_dump()) for c in cells],
        findings=published_findings(ctx, ctx.evidence.where(org_id=org_id)),
        pages=[out.SourcePageOut(url=safe_url(u), page_type=t, status=s, excluded_reason=x,
                                 last_seen=at) for u, t, s, x, at in pages], notes=notes)


# --- Overview ---------------------------------------------------------------------------------


def overview(ctx: Context) -> out.Overview:
    session, evidence = ctx.session, ctx.evidence
    counts = visible_counts(session)
    by_status: Counter[str] = Counter()
    for _, _, status, n in counts:
        by_status[status] += n
    peers = Organization.is_reference.is_(False)
    total, shortlisted = session.execute(select(
        func.count(), func.count().filter(Organization.is_shortlisted)).where(peers)).one()
    tiers = dict(session.execute(select(Organization.tier, func.count()).where(peers)
                                 .group_by(Organization.tier)).all())
    status = _organization_query()[0].subquery().c.research_status
    researched = dict(session.execute(select(status, func.count()).group_by(status)).all())
    with_pages, latest = session.execute(
        select(func.count(SourcePage.org_id.distinct()), func.max(ContentSnapshot.last_seen_at))
        .join(ContentSnapshot, ContentSnapshot.page_id == SourcePage.id)
        .join(Organization, Organization.id == SourcePage.org_id)
        .where(SourcePage.excluded_reason.is_(None), peers)).one()
    bench = peer_benchmark(ctx, counts)
    views = recommendation_views(ctx)
    published = [v for v in views if v.published]
    review = ctx.user.can("reviewer")
    unknown = sum(c.state == "unknown" for c in bench.cells)
    gaps = [a.label.lower() for a in bench.areas if not a.sufficient]
    limitations = [
        "Everything here describes what organizations say about themselves. No source shows "
        "independently checked results.",
        f"{by_status['pending']} collected findings have not been reviewed and are not used.",
    ]
    if bench.cells:
        limitations.append(f"{unknown} of {len(bench.cells)} organization and area combinations "
                           "are not known.")
    if gaps:
        limitations.append("Too little is known about: " + "; ".join(gaps) + ".")
    return out.Overview(
        organizations=out.OrganizationStats(
            total=total, shortlisted=shortlisted, with_pages=with_pages,
            with_findings=len({o for o, *_ in counts}),
            by_tier=[out.Count(value=t, count=tiers[t]) for t in TIERS if tiers.get(t)]
            + ([out.Count(value="unclassified", count=tiers[None])] if tiers.get(None) else []),
            by_research_status=[out.Count(value=v, count=researched.get(v, 0))
                                for v in get_args(out.ResearchStatus)]),
        evidence=out.EvidenceStats(
            collected=sum(by_status.values()), approved=by_status["approved"],
            rejected=by_status["rejected"], awaiting_review=by_status["pending"],
            usable=len(evidence.items), distinct_findings=len({i.unit for i in evidence.items})),
        areas=[out.AreaSummary.model_validate(a.model_dump()) for a in bench.areas],
        recommendations=out.RecommendationStats(
            published=len(published),
            published_by_priority=[out.Count(value=p, count=sum(v.rec.priority == p
                                                                for v in published))
                                   for p in ("high", "medium", "low")],
            awaiting_review=sum(v.rec.review_status == "pending" for v in views)
            if review else None,
            approved_but_stale=sum(v.rec.review_status == "approved" and not v.published
                                   for v in views) if review else None,
            rejected=sum(v.rec.review_status == "rejected" for v in views) if review else None),
        priorities=[v.summary() for v in published[:5]], latest_page_seen=latest,
        limitations=limitations)


# --- Research operations ----------------------------------------------------------------------


def _usage_columns() -> list[Any]:
    real = UsageRecord.dry_run.is_(False)
    sent = and_(real, UsageRecord.cache_hit.is_(False))
    openai = UsageRecord.provider == "openai"

    def total(column: Any, *where: Any) -> Any:
        return func.coalesce(func.sum(column).filter(*where), 0)

    return [func.count().filter(sent).label("requests"),
            func.count().filter(sent, UsageRecord.succeeded.is_(False)).label("failed"),
            func.count().filter(real, UsageRecord.cache_hit).label("cache_hits"),
            total(UsageRecord.credits, sent).label("firecrawl_credits"),
            total(UsageRecord.tokens_in, sent, openai).label("openai_tokens_in"),
            total(UsageRecord.tokens_out, sent, openai).label("openai_tokens_out"),
            total(UsageRecord.est_cost_usd, sent, openai).label("openai_estimated_usd")]


def _totals(row: Any) -> out.UsageTotals:
    return out.UsageTotals(**{k: getattr(row, k) for k in out.UsageTotals.model_fields})


_NO_USAGE = out.UsageTotals(requests=0, failed=0, cache_hits=0, firecrawl_credits=0,
                            openai_tokens_in=0, openai_tokens_out=0, openai_estimated_usd=0)


def _numbers(values: dict[str, Any] | None) -> dict[str, float]:
    """Only plain numbers: stored JSON can hold names and keys that do not belong here."""
    return {k: v for k, v in (values or {}).items()
            if isinstance(v, int | float) and not isinstance(v, bool)}


def runs(ctx: Context, *, dry_run: bool | None, page: int,
         page_size: int) -> out.Page[out.ResearchRun]:
    query = select(ResearchRun)
    if dry_run is not None:
        query = query.where(ResearchRun.dry_run.is_(dry_run))
    total = ctx.session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = list(ctx.session.scalars(query.order_by(ResearchRun.id.desc()).limit(page_size)
                                    .offset((page - 1) * page_size)))
    usage = {r.run_id: _totals(r) for r in ctx.session.execute(
        select(UsageRecord.run_id, *_usage_columns())
        .where(UsageRecord.run_id.in_([r.id for r in rows])).group_by(UsageRecord.run_id))}
    return out.Page[out.ResearchRun](items=[out.ResearchRun(
        id=r.id, kind=r.kind, status=r.status, dry_run=r.dry_run, started_at=r.started_at,
        finished_at=r.finished_at, error=r.error,
        caps={k: v for k, v in (r.caps or {}).items()
              if v is None or (isinstance(v, int | float) and not isinstance(v, bool))},
        counts=_numbers(r.counts), usage=usage.get(r.id, _NO_USAGE)) for r in rows],
        total=total, page=page, page_size=page_size)


def usage(ctx: Context) -> out.Usage:
    total = _totals(ctx.session.execute(select(*_usage_columns())).one())
    key = (UsageRecord.provider, UsageRecord.operation, UsageRecord.model)
    lines = [out.UsageLine(provider=r.provider, operation=r.operation, model=r.model,
                           usage=_totals(r))
             for r in ctx.session.execute(select(*key, *_usage_columns()).where(
                 UsageRecord.dry_run.is_(False)).group_by(*key).order_by(*key))]
    lookups = total.requests + total.cache_hits
    return out.Usage(total=total, lines=lines,
                     cache_hit_rate=round(total.cache_hits / lookups, 4) if lookups else None,
                     notes=["OpenAI cost is an estimate from recorded tokens and list prices.",
                            "Planned (dry-run) requests are not included."])


def freshness(ctx: Context, now: datetime | None = None) -> out.Freshness:
    days = load_research_config().cache.page_ttl_days
    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    seen = (select(ContentSnapshot.page_id, func.max(ContentSnapshot.last_seen_at).label("at"))
            .group_by(ContentSnapshot.page_id).subquery())
    rows = ctx.session.execute(
        select(Organization.id, Organization.canonical_name, func.count(), func.min(seen.c.at),
               func.max(seen.c.at))
        .join(SourcePage, SourcePage.org_id == Organization.id)
        .join(seen, seen.c.page_id == SourcePage.id)
        .where(Organization.is_reference.is_(False), SourcePage.excluded_reason.is_(None))
        .group_by(Organization.id, Organization.canonical_name)
        .order_by(func.min(seen.c.at), Organization.canonical_name))
    stale = ctx.session.scalar(select(func.count()).select_from(Finding).where(
        Finding.evidence_state == "stale")) or 0
    return out.Freshness(fresh_days=days, stale_findings=stale, organizations=[
        out.OrganizationFreshness(org_id=i, org_name=name, pages=n, oldest_seen=oldest,
                                  latest_seen=latest, fresh=oldest >= cutoff)
        for i, name, n, oldest, latest in rows])
